from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..services.mailer import MailerError
from ..utils.errors import safe_error_detail
from .provisioning_protocol import (
    FIREFLY_PASSWORD_ATTR,
    FIREFLY_PASSWORD_UPDATED_ATTR,
    MAILU_APP_PASSWORD_ATTR,
    MAILU_EMAIL_ATTR,
    MAILU_ENABLED_ATTR,
    VAULTWARDEN_GRANDFATHERED_FLAG,
    WGER_PASSWORD_ATTR,
    WGER_PASSWORD_UPDATED_ATTR,
    RequestContext,
    _extract_attr,
)


class _ProvisioningAccountsMixin:
    def _set_vaultwarden_attrs(self, username: str, email: str, status: str) -> None:
        if not username or not email or not status:
            return
        try:
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            self._keycloak_admin.set_user_attribute(username, "vaultwarden_email", email)
            self._keycloak_admin.set_user_attribute(username, "vaultwarden_status", status)
            self._keycloak_admin.set_user_attribute(username, "vaultwarden_synced_at", now_iso)
        except Exception:
            return

    def _ready_for_retry(self, ctx: RequestContext) -> bool:
        if ctx.status != "accounts_building":
            return True
        attempted_at = ctx.attempted_at
        if not isinstance(attempted_at, datetime):
            return True
        if attempted_at.tzinfo is None:
            attempted_at = attempted_at.replace(tzinfo=timezone.utc)
        age_sec = (datetime.now(timezone.utc) - attempted_at).total_seconds()
        return age_sec >= self._settings.provision_retry_cooldown_sec

    def _require_verified_email(self, ctx: RequestContext) -> str:
        if not isinstance(ctx.email_verified_at, datetime):
            raise RuntimeError("missing verified email address")
        email = ctx.contact_email.strip()
        if not email:
            raise RuntimeError("missing verified email address")
        return email

    def _ensure_email_unused(self, email: str, username: str) -> None:
        existing_email_user = self._keycloak_admin.find_user_by_email(email)
        if existing_email_user and (existing_email_user.get("username") or "") != username:
            raise RuntimeError("email is already associated with an existing Atlas account")

    def _new_user_payload(
        self,
        username: str,
        email: str,
        mailu_email: str,
        first_name: str,
        last_name: str,
    ) -> dict[str, Any]:
        payload = {
            "username": username,
            "enabled": True,
            "email": email,
            "emailVerified": True,
            "requiredActions": [],
            "attributes": {
                MAILU_EMAIL_ATTR: [mailu_email],
                MAILU_ENABLED_ATTR: ["true"],
            },
        }
        if first_name:
            payload["firstName"] = first_name
        if last_name:
            payload["lastName"] = last_name
        else:
            payload["lastName"] = username
        return payload

    def _create_or_fetch_user(self, ctx: RequestContext) -> dict[str, Any]:
        user = self._keycloak_admin.find_user(ctx.username)
        if user:
            return user
        email = self._require_verified_email(ctx)
        self._ensure_email_unused(email, ctx.username)
        payload = self._new_user_payload(ctx.username, email, ctx.mailu_email, ctx.first_name, ctx.last_name)
        try:
            created_id = self._keycloak_admin.create_user(payload)
            return self._keycloak_admin.get_user(created_id)
        except Exception as exc:
            detail = safe_error_detail(exc, "create user failed")
            self._logger.warning(
                "keycloak create user failed, checking for existing user",
                extra={"event": "keycloak_user_fallback", "username": ctx.username, "detail": detail},
            )
            user = self._keycloak_admin.find_user(ctx.username)
            if user:
                return user
            user = self._keycloak_admin.find_user_by_email(email)
            if user:
                return user
            raise

    def _fetch_full_user(self, user_id: str, fallback: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._keycloak_admin.get_user(user_id)
        except Exception:
            return fallback

    def _strip_totp_action(self, user_id: str, full_user: dict[str, Any]) -> None:
        actions = full_user.get("requiredActions")
        if not isinstance(actions, list) or "CONFIGURE_TOTP" not in actions:
            return
        new_actions = [action for action in actions if action != "CONFIGURE_TOTP"]
        self._keycloak_admin.update_user_safe(user_id, {"requiredActions": new_actions})

    def _ensure_contact_email(self, ctx: RequestContext, full_user: dict[str, Any]) -> None:
        email_value = full_user.get("email")
        if isinstance(email_value, str) and email_value.strip():
            return
        if isinstance(ctx.email_verified_at, datetime) and ctx.contact_email.strip():
            self._keycloak_admin.update_user_safe(
                ctx.user_id,
                {"email": ctx.contact_email.strip(), "emailVerified": True},
            )

    def _ensure_mailu_attrs(self, ctx: RequestContext, full_user: dict[str, Any]) -> None:
        attrs = full_user.get("attributes") or {}
        if not isinstance(attrs, dict):
            return
        existing = _extract_attr(attrs, MAILU_EMAIL_ATTR)
        if existing:
            ctx.mailu_email = existing
        else:
            ctx.mailu_email = f"{ctx.username}@{self._settings.mailu_domain}"
            self._keycloak_admin.set_user_attribute(ctx.username, MAILU_EMAIL_ATTR, ctx.mailu_email)
        enabled_value = _extract_attr(attrs, MAILU_ENABLED_ATTR)
        if enabled_value.lower() not in {"1", "true", "yes", "y", "on"}:
            self._keycloak_admin.set_user_attribute(ctx.username, MAILU_ENABLED_ATTR, "true")

    def _sync_user_profile(self, ctx: RequestContext, user: dict[str, Any]) -> None:
        try:
            full_user = self._fetch_full_user(ctx.user_id, user)
            self._strip_totp_action(ctx.user_id, full_user)
            self._ensure_contact_email(ctx, full_user)
            self._ensure_mailu_attrs(ctx, full_user)
        except Exception:
            ctx.mailu_email = f"{ctx.username}@{self._settings.mailu_domain}"

    def _ensure_keycloak_user(self, conn, ctx: RequestContext) -> bool:
        start = datetime.now(timezone.utc)
        try:
            user = self._create_or_fetch_user(ctx)
            ctx.user_id = str((user or {}).get("id") or "")
            if not ctx.user_id:
                raise RuntimeError("user id missing")
            self._sync_user_profile(ctx, user)
            self._task_ok(conn, ctx.request_code, "keycloak_user", None, start)
            return True
        except Exception as exc:
            detail = safe_error_detail(exc, "failed to ensure user")
            self._task_fail(conn, ctx.request_code, "keycloak_user", detail, start)
            return False

    def _ensure_keycloak_password(self, conn, ctx: RequestContext) -> None:
        start = datetime.now(timezone.utc)
        try:
            should_reset = ctx.status == "accounts_building" and ctx.revealed_at is None
            password_value: str | None = None

            if should_reset:
                if isinstance(ctx.initial_password, str) and ctx.initial_password:
                    password_value = ctx.initial_password
                elif ctx.initial_password is None:
                    password_value = self._random_password(20)
                    conn.execute(
                        """
                        UPDATE access_requests
                        SET initial_password = %s
                        WHERE request_code = %s AND initial_password IS NULL
                        """,
                        (password_value, ctx.request_code),
                    )
                    ctx.initial_password = password_value

            if password_value:
                self._keycloak_admin.reset_password(ctx.user_id, password_value, temporary=False)

            if isinstance(ctx.initial_password, str) and ctx.initial_password:
                self._task_ok(conn, ctx.request_code, "keycloak_password", None, start)
            elif ctx.revealed_at is not None:
                detail = "initial password already revealed"
                self._task_ok(conn, ctx.request_code, "keycloak_password", detail, start)
            else:
                raise RuntimeError("initial password missing")
        except Exception as exc:
            detail = safe_error_detail(exc, "failed to set password")
            self._task_fail(conn, ctx.request_code, "keycloak_password", detail, start)

    def _ensure_keycloak_groups(self, conn, ctx: RequestContext) -> None:
        start = datetime.now(timezone.utc)
        try:
            approved_flags = [flag for flag in ctx.approval_flags if flag in self._settings.allowed_flag_groups]
            groups = list(dict.fromkeys(self._settings.default_user_groups + approved_flags))
            for group_name in groups:
                gid = self._keycloak_admin.get_group_id(group_name)
                if not gid:
                    raise RuntimeError(f"group missing: {group_name}")
                self._keycloak_admin.add_user_to_group(ctx.user_id, gid)
            self._task_ok(conn, ctx.request_code, "keycloak_groups", None, start)
        except Exception as exc:
            detail = safe_error_detail(exc, "failed to add groups")
            self._task_fail(conn, ctx.request_code, "keycloak_groups", detail, start)

    def _ensure_mailu_app_password(self, conn, ctx: RequestContext) -> None:
        start = datetime.now(timezone.utc)
        try:
            full = self._keycloak_admin.get_user(ctx.user_id)
            attrs = full.get("attributes") or {}
            existing = _extract_attr(attrs, MAILU_APP_PASSWORD_ATTR)
            if not existing:
                self._keycloak_admin.set_user_attribute(ctx.username, MAILU_APP_PASSWORD_ATTR, self._random_password())
            self._task_ok(conn, ctx.request_code, "mailu_app_password", None, start)
        except Exception as exc:
            detail = safe_error_detail(exc, "failed to set mail password")
            self._task_fail(conn, ctx.request_code, "mailu_app_password", detail, start)

    def _sync_mailu(self, conn, ctx: RequestContext) -> bool:
        start = datetime.now(timezone.utc)
        try:
            if not self._mailu.ready():
                detail = "mailu not configured"
                self._task_ok(conn, ctx.request_code, "mailu_sync", detail, start)
                return True
            self._mailu.sync(reason="ariadne_access_approve", force=True)
            mailbox_ready = self._mailu.wait_for_mailbox(
                ctx.mailu_email,
                self._settings.mailu_mailbox_wait_timeout_sec,
            )
            if not mailbox_ready:
                raise RuntimeError("mailbox not ready")
            self._task_ok(conn, ctx.request_code, "mailu_sync", None, start)
            return True
        except Exception as exc:
            detail = safe_error_detail(exc, "failed to sync mailu")
            self._task_fail(conn, ctx.request_code, "mailu_sync", detail, start)
            return False

    def _sync_nextcloud_mail(self, conn, ctx: RequestContext) -> None:
        start = datetime.now(timezone.utc)
        try:
            if not self._settings.nextcloud_namespace:
                detail = "sync disabled"
                self._task_ok(conn, ctx.request_code, "nextcloud_mail_sync", detail, start)
                return
            result = self._nextcloud.sync_mail(ctx.username, wait=True)
            if isinstance(result, dict) and result.get("status") == "ok":
                self._task_ok(conn, ctx.request_code, "nextcloud_mail_sync", None, start)
                return
            status_val = result.get("status") if isinstance(result, dict) else "error"
            summary = result.get("summary") if isinstance(result, dict) else None
            detail = ""
            if summary is not None:
                detail = getattr(summary, "detail", "") or ""
            if not detail and isinstance(result, dict):
                detail = str(result.get("detail") or "")
            detail = detail or str(status_val)
            self._task_fail(conn, ctx.request_code, "nextcloud_mail_sync", detail, start)
        except Exception as exc:
            detail = safe_error_detail(exc, "failed to sync nextcloud")
            self._task_fail(conn, ctx.request_code, "nextcloud_mail_sync", detail, start)

    def _ensure_wger_account(self, conn, ctx: RequestContext) -> None:
        start = datetime.now(timezone.utc)
        try:
            full = self._keycloak_admin.get_user(ctx.user_id)
            attrs = full.get("attributes") or {}
            wger_password = _extract_attr(attrs, WGER_PASSWORD_ATTR)
            wger_password_updated_at = _extract_attr(attrs, WGER_PASSWORD_UPDATED_ATTR)

            if not wger_password:
                wger_password = self._random_password(20)
                self._keycloak_admin.set_user_attribute(ctx.username, WGER_PASSWORD_ATTR, wger_password)

            if not wger_password_updated_at:
                result = self._wger.sync_user(ctx.username, ctx.mailu_email, wger_password, wait=True)
                status_val = result.get("status") if isinstance(result, dict) else "error"
                if status_val != "ok":
                    detail = result.get("detail") if isinstance(result, dict) else ""
                    detail = detail or f"wger sync {status_val}"
                    raise RuntimeError(detail)
                now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                self._keycloak_admin.set_user_attribute(ctx.username, WGER_PASSWORD_UPDATED_ATTR, now_iso)

            self._task_ok(conn, ctx.request_code, "wger_account", None, start)
        except Exception as exc:
            detail = safe_error_detail(exc, "failed to provision wger")
            self._task_fail(conn, ctx.request_code, "wger_account", detail, start)

    def _ensure_firefly_account(self, conn, ctx: RequestContext) -> None:
        start = datetime.now(timezone.utc)
        try:
            full = self._keycloak_admin.get_user(ctx.user_id)
            attrs = full.get("attributes") or {}
            firefly_password = _extract_attr(attrs, FIREFLY_PASSWORD_ATTR)
            firefly_password_updated_at = _extract_attr(attrs, FIREFLY_PASSWORD_UPDATED_ATTR)

            if not firefly_password:
                firefly_password = self._random_password(24)
                self._keycloak_admin.set_user_attribute(ctx.username, FIREFLY_PASSWORD_ATTR, firefly_password)

            if not firefly_password_updated_at:
                result = self._firefly.sync_user(ctx.mailu_email, firefly_password, wait=True)
                status_val = result.get("status") if isinstance(result, dict) else "error"
                if status_val != "ok":
                    raise RuntimeError(f"firefly sync {status_val}")
                now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                self._keycloak_admin.set_user_attribute(ctx.username, FIREFLY_PASSWORD_UPDATED_ATTR, now_iso)

            self._task_ok(conn, ctx.request_code, "firefly_account", None, start)
        except Exception as exc:
            detail = safe_error_detail(exc, "failed to provision firefly")
            self._task_fail(conn, ctx.request_code, "firefly_account", detail, start)

    def _handle_vaultwarden_grandfathered(self, conn, ctx: RequestContext, start: datetime) -> None:
        lookup = self._vaultwarden.find_user_by_email(ctx.contact_email)
        if lookup.status == "rate_limited":
            detail, _ = self._vaultwarden_rate_limit_detail()
            self._task_pending(conn, ctx.request_code, "vaultwarden_invite", detail, start)
            self._set_vaultwarden_attrs(ctx.username, ctx.contact_email, "rate_limited")
            return
        if lookup.ok and lookup.status == "present":
            self._task_ok(conn, ctx.request_code, "vaultwarden_invite", "grandfathered", start)
            self._set_vaultwarden_attrs(ctx.username, ctx.contact_email, "grandfathered")
            return
        if lookup.ok and lookup.status == "missing":
            self._task_error(
                conn,
                ctx.request_code,
                "vaultwarden_invite",
                "vaultwarden account not found for recovery email",
                start,
            )
            return
        detail = lookup.detail or lookup.status
        self._task_fail(conn, ctx.request_code, "vaultwarden_invite", detail, start)

    def _ensure_vaultwarden_invite(self, conn, ctx: RequestContext) -> None:
        start = datetime.now(timezone.utc)
        try:
            if not self._vaultwarden_retry_due(conn, ctx.request_code):
                return
            if VAULTWARDEN_GRANDFATHERED_FLAG in ctx.approval_flags:
                self._handle_vaultwarden_grandfathered(conn, ctx, start)
                return
            if not self._mailu.wait_for_mailbox(ctx.mailu_email, self._settings.mailu_mailbox_wait_timeout_sec):
                try:
                    self._mailu.sync(reason="ariadne_vaultwarden_retry", force=True)
                except Exception:
                    pass
                if not self._mailu.wait_for_mailbox(ctx.mailu_email, self._settings.mailu_mailbox_wait_timeout_sec):
                    raise RuntimeError("mailbox not ready")

            result = self._vaultwarden.invite_user(ctx.mailu_email)
            if result.ok:
                self._task_ok(conn, ctx.request_code, "vaultwarden_invite", result.status, start)
            elif result.status == "rate_limited":
                detail, _ = self._vaultwarden_rate_limit_detail()
                self._task_pending(conn, ctx.request_code, "vaultwarden_invite", detail, start)
            else:
                detail = result.detail or result.status
                self._task_error(conn, ctx.request_code, "vaultwarden_invite", detail, start)

            status = result.status if result.status != "rate_limited" else "rate_limited"
            self._set_vaultwarden_attrs(ctx.username, ctx.mailu_email, status)
        except Exception as exc:
            detail = safe_error_detail(exc, "failed to provision vaultwarden")
            self._task_fail(conn, ctx.request_code, "vaultwarden_invite", detail, start)

    def _send_welcome_email(self, request_code: str, username: str, contact_email: str) -> None:
        if not self._settings.welcome_email_enabled:
            return
        if not contact_email:
            return
        try:
            row = self._db.fetchone(
                "SELECT welcome_email_sent_at FROM access_requests WHERE request_code = %s",
                (request_code,),
            )
            if row and row.get("welcome_email_sent_at"):
                return
            onboarding_url = f"{self._settings.portal_public_base_url}/onboarding?code={request_code}"
            self._mailer.send_welcome(contact_email, request_code, onboarding_url, username=username)
            self._storage.mark_welcome_sent(request_code)
        except MailerError:
            return
