from __future__ import annotations

from datetime import datetime
import threading
import time

from ..db.database import Database
from ..db.storage import REQUIRED_TASKS, Storage
from ..metrics.metrics import record_task_run, set_access_request_counts
from ..services.firefly import firefly
from ..services.keycloak_admin import keycloak_admin
from ..services.mailer import MailerError, mailer
from ..services.mailu import mailu
from ..services.nextcloud import nextcloud
from ..services.vaultwarden import vaultwarden
from ..services.wger import wger
from ..settings import settings
from ..utils.logging import get_logger
from ..utils.passwords import random_password
from .provisioning_accounts import _ProvisioningAccountsMixin
from .provisioning_protocol import (
    FIREFLY_PASSWORD_ATTR,
    FIREFLY_PASSWORD_UPDATED_ATTR,
    MAILU_APP_PASSWORD_ATTR,
    MAILU_EMAIL_ATTR,
    MAILU_ENABLED_ATTR,
    VAULTWARDEN_GRANDFATHERED_FLAG,
    WGER_PASSWORD_ATTR,
    WGER_PASSWORD_UPDATED_ATTR,
    ProvisionOutcome,
    RequestContext,
    _advisory_lock_id,
    _extract_attr,
)
from .provisioning_tasks import _ProvisioningTaskMixin


logger = get_logger(__name__)


class ProvisioningManager(_ProvisioningTaskMixin, _ProvisioningAccountsMixin):
    """Coordinate approved access requests across identity and app services."""

    def __init__(self, db: Database, storage: Storage) -> None:
        self._db = db
        self._storage = storage
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    @property
    def _settings(self):
        return settings

    @property
    def _logger(self):
        return logger

    @property
    def _keycloak_admin(self):
        return keycloak_admin

    @property
    def _mailu(self):
        return mailu

    @property
    def _nextcloud(self):
        return nextcloud

    @property
    def _wger(self):
        return wger

    @property
    def _firefly(self):
        return firefly

    @property
    def _vaultwarden(self):
        return vaultwarden

    @property
    def _mailer(self):
        return mailer

    def _random_password(self, length: int = 32) -> str:
        return random_password(length)

    def _record_task_run_metric(self, task: str, status: str, duration_sec: float) -> None:
        record_task_run(task, status, duration_sec)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="ariadne-provision", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._sync_status_metrics()
            except Exception:
                pass
            if not keycloak_admin.ready():
                time.sleep(settings.provision_poll_interval_sec)
                continue
            candidates = self._storage.list_provision_candidates()
            for request in candidates:
                try:
                    self.provision_access_request(request.request_code)
                except Exception:
                    logger.exception(
                        "provisioning loop error",
                        extra={"event": "provision_loop_error", "request_code": request.request_code},
                    )
            time.sleep(settings.provision_poll_interval_sec)

    def _sync_status_metrics(self) -> None:
        counts = self._db.fetchall(
            "SELECT status, COUNT(*) AS count FROM access_requests GROUP BY status"
        )
        payload: dict[str, int] = {}
        for row in counts:
            status = row.get("status")
            count = row.get("count")
            if isinstance(status, str) and isinstance(count, int):
                payload[status] = count
        set_access_request_counts(payload)

    def _load_request(self, conn, request_code: str) -> RequestContext | None:
        row = conn.execute(
            """
            SELECT username,
                   first_name,
                   last_name,
                   contact_email,
                   email_verified_at,
                   status,
                   initial_password,
                   initial_password_revealed_at,
                   provision_attempted_at,
                   approval_flags
            FROM access_requests
            WHERE request_code = %s
            """,
            (request_code,),
        ).fetchone()
        if not row:
            return None

        username = str(row.get("username") or "")
        return RequestContext(
            request_code=request_code,
            username=username,
            first_name=str(row.get("first_name") or ""),
            last_name=str(row.get("last_name") or ""),
            contact_email=str(row.get("contact_email") or ""),
            email_verified_at=row.get("email_verified_at"),
            status=str(row.get("status") or ""),
            initial_password=row.get("initial_password"),
            revealed_at=row.get("initial_password_revealed_at"),
            attempted_at=row.get("provision_attempted_at"),
            approval_flags=row.get("approval_flags") if isinstance(row.get("approval_flags"), list) else [],
            mailu_email=f"{username}@{settings.mailu_domain}",
        )

    def provision_access_request(self, request_code: str) -> ProvisionOutcome:
        if not request_code:
            return ProvisionOutcome(ok=False, status="unknown")
        if not keycloak_admin.ready():
            return ProvisionOutcome(ok=False, status="accounts_building")

        required_tasks = list(REQUIRED_TASKS)
        self._log_provision_start(request_code)

        with self._db.connection() as conn:
            conn.autocommit = True
            lock_id = _advisory_lock_id(request_code)
            locked_row = conn.execute("SELECT pg_try_advisory_lock(%s) AS locked", (lock_id,)).fetchone()
            if not locked_row or not locked_row.get("locked"):
                return ProvisionOutcome(ok=False, status="accounts_building")
            try:
                return self._provision_locked(conn, request_code, required_tasks)
            finally:
                try:
                    conn.execute("SELECT pg_advisory_unlock(%s)", (lock_id,))
                except Exception:
                    logger.warning(
                        "failed to release advisory lock",
                        extra={"event": "provision_unlock_error", "request_code": request_code},
                    )

    def _provision_locked(self, conn, request_code: str, required_tasks: list[str]) -> ProvisionOutcome:
        ctx = self._load_request(conn, request_code)
        if not ctx:
            return ProvisionOutcome(ok=False, status="unknown")

        self._transition_to_building(conn, ctx)
        if not self._status_allowed(ctx):
            return ProvisionOutcome(ok=False, status=ctx.status or "unknown")

        self._ensure_task_rows(conn, ctx.request_code, required_tasks)
        if not self._mark_attempt(conn, ctx):
            return ProvisionOutcome(ok=False, status="accounts_building")

        return self._run_task_pipeline(conn, ctx, required_tasks)

    def _run_task_pipeline(self, conn, ctx: RequestContext, required_tasks: list[str]) -> ProvisionOutcome:
        if not self._ensure_keycloak_user(conn, ctx):
            return ProvisionOutcome(ok=False, status="accounts_building")
        if not self._run_account_tasks(conn, ctx):
            return ProvisionOutcome(ok=False, status="accounts_building")
        if self._all_tasks_ok(conn, ctx.request_code, required_tasks):
            return self._complete_provisioning(conn, ctx)

        pending_status = "accounts_building" if ctx.status == "accounts_building" else ctx.status
        return self._pending_provisioning(ctx, pending_status)

    def _log_provision_start(self, request_code: str) -> None:
        logger.info(
            "provisioning started",
            extra={"event": "provision_start", "request_code": request_code},
        )
        try:
            self._storage.record_event(
                "provision_start",
                {"request_code": request_code},
            )
        except Exception:
            pass

    def _transition_to_building(self, conn, ctx: RequestContext) -> None:
        if ctx.status != "approved":
            return
        conn.execute(
            """
            UPDATE access_requests
            SET status = 'accounts_building'
            WHERE request_code = %s AND status = 'approved'
            """,
            (ctx.request_code,),
        )
        ctx.status = "accounts_building"

    def _status_allowed(self, ctx: RequestContext) -> bool:
        return ctx.status in {"accounts_building", "awaiting_onboarding", "ready"}

    def _mark_attempt(self, conn, ctx: RequestContext) -> bool:
        if ctx.status != "accounts_building":
            return True
        if not self._ready_for_retry(ctx):
            return False
        conn.execute(
            "UPDATE access_requests SET provision_attempted_at = NOW() WHERE request_code = %s",
            (ctx.request_code,),
        )
        return True

    def _run_account_tasks(self, conn, ctx: RequestContext) -> bool:
        self._ensure_keycloak_password(conn, ctx)
        self._ensure_keycloak_groups(conn, ctx)
        self._ensure_mailu_app_password(conn, ctx)
        if not self._sync_mailu(conn, ctx):
            logger.info(
                "mailbox not ready after sync",
                extra={"event": "mailu_mailbox_wait", "request_code": ctx.request_code, "status": "retry"},
            )
            return False

        self._sync_nextcloud_mail(conn, ctx)
        self._ensure_wger_account(conn, ctx)
        self._ensure_firefly_account(conn, ctx)
        self._ensure_vaultwarden_invite(conn, ctx)
        return True

    def _complete_provisioning(self, conn, ctx: RequestContext) -> ProvisionOutcome:
        conn.execute(
            """
            UPDATE access_requests
            SET status = 'awaiting_onboarding'
            WHERE request_code = %s AND status = 'accounts_building'
            """,
            (ctx.request_code,),
        )
        self._send_welcome_email(ctx.request_code, ctx.username, ctx.contact_email)
        logger.info(
            "provisioning complete",
            extra={
                "event": "provision_complete",
                "request_code": ctx.request_code,
                "username": ctx.username,
                "status": "awaiting_onboarding",
            },
        )
        try:
            self._storage.record_event(
                "provision_complete",
                {
                    "request_code": ctx.request_code,
                    "username": ctx.username,
                    "status": "awaiting_onboarding",
                },
            )
        except Exception:
            pass
        return ProvisionOutcome(ok=True, status="awaiting_onboarding")

    def _pending_provisioning(self, ctx: RequestContext, pending_status: str) -> ProvisionOutcome:
        logger.info(
            "provisioning pending",
            extra={
                "event": "provision_pending",
                "request_code": ctx.request_code,
                "status": pending_status,
            },
        )
        try:
            self._storage.record_event(
                "provision_pending",
                {
                    "request_code": ctx.request_code,
                    "status": pending_status,
                },
            )
        except Exception:
            pass
        return ProvisionOutcome(ok=False, status=pending_status)


__all__ = [
    "FIREFLY_PASSWORD_ATTR",
    "FIREFLY_PASSWORD_UPDATED_ATTR",
    "MAILU_APP_PASSWORD_ATTR",
    "MAILU_EMAIL_ATTR",
    "MAILU_ENABLED_ATTR",
    "MailerError",
    "ProvisionOutcome",
    "ProvisioningManager",
    "RequestContext",
    "VAULTWARDEN_GRANDFATHERED_FLAG",
    "WGER_PASSWORD_ATTR",
    "WGER_PASSWORD_UPDATED_ATTR",
    "_extract_attr",
]
