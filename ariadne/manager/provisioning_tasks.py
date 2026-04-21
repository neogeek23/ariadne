from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re

from ..db.storage import TaskRunRecord
from .provisioning_protocol import _RETRYABLE_HTTP_CODES, _RETRYABLE_TOKENS


class _ProvisioningTaskMixin:
    def _ensure_task_rows(self, conn, request_code: str, tasks: list[str]) -> None:
        if not tasks:
            return
        conn.execute(
            """
            INSERT INTO access_request_tasks (request_code, task, status, detail, updated_at)
            SELECT %s, task, 'pending', NULL, NOW()
            FROM UNNEST(%s::text[]) AS task
            ON CONFLICT (request_code, task) DO NOTHING
            """,
            (request_code, tasks),
        )

    def _upsert_task(self, conn, request_code: str, task: str, status: str, detail: str | None = None) -> None:
        conn.execute(
            """
            INSERT INTO access_request_tasks (request_code, task, status, detail, updated_at)
            VALUES (%s, %s, %s, %s, NOW())
            ON CONFLICT (request_code, task)
            DO UPDATE SET status = EXCLUDED.status, detail = EXCLUDED.detail, updated_at = NOW()
            """,
            (request_code, task, status, detail),
        )

    def _task_statuses(self, conn, request_code: str) -> dict[str, str]:
        rows = conn.execute(
            "SELECT task, status FROM access_request_tasks WHERE request_code = %s",
            (request_code,),
        ).fetchall()
        output: dict[str, str] = {}
        for row in rows:
            task = row.get("task") if isinstance(row, dict) else None
            status = row.get("status") if isinstance(row, dict) else None
            if isinstance(task, str) and isinstance(status, str):
                output[task] = status
        return output

    def _all_tasks_ok(self, conn, request_code: str, tasks: list[str]) -> bool:
        statuses = self._task_statuses(conn, request_code)
        for task in tasks:
            if statuses.get(task) != "ok":
                return False
        return True

    def _record_task(self, request_code: str, task: str, status: str, detail: str | None, started: datetime) -> None:
        finished = datetime.now(timezone.utc)
        duration_sec = (finished - started).total_seconds()
        self._record_task_run_metric(task, status, duration_sec)
        self._logger.info(
            "task run",
            extra={
                "event": "task_run",
                "request_code": request_code,
                "task": task,
                "status": status,
                "duration_sec": round(duration_sec, 3),
                "detail": detail or "",
            },
        )
        try:
            self._storage.record_event(
                "provision_task",
                {
                    "request_code": request_code,
                    "task": task,
                    "status": status,
                    "duration_sec": round(duration_sec, 3),
                    "detail": detail or "",
                },
            )
        except Exception:
            pass
        try:
            self._storage.record_task_run(
                TaskRunRecord(
                    request_code=request_code,
                    task=task,
                    status=status,
                    detail=detail,
                    started_at=started,
                    finished_at=finished,
                    duration_ms=int(duration_sec * 1000),
                )
            )
        except Exception:
            pass

    def _task_ok(self, conn, request_code: str, task: str, detail: str | None, started: datetime) -> None:
        self._upsert_task(conn, request_code, task, "ok", detail)
        self._record_task(request_code, task, "ok", detail, started)

    def _task_error(self, conn, request_code: str, task: str, detail: str, started: datetime) -> None:
        self._upsert_task(conn, request_code, task, "error", detail)
        self._record_task(request_code, task, "error", detail, started)

    def _task_pending(self, conn, request_code: str, task: str, detail: str, started: datetime) -> None:
        self._upsert_task(conn, request_code, task, "pending", detail)
        self._record_task(request_code, task, "pending", detail, started)

    def _is_retryable_detail(self, detail: str) -> bool:
        if not detail:
            return False
        detail_lower = detail.lower()
        match = re.match(r"^http\s+(\d{3})", detail_lower)
        if match:
            try:
                code = int(match.group(1))
            except ValueError:
                code = 0
            if code in _RETRYABLE_HTTP_CODES:
                return True
        return any(token in detail_lower for token in _RETRYABLE_TOKENS)

    def _retryable_detail(self, detail: str) -> str:
        cleaned = detail.strip() if isinstance(detail, str) else ""
        if not cleaned:
            return "retryable: temporary failure"
        return f"retryable: {cleaned}"

    def _task_fail(self, conn, request_code: str, task: str, detail: str, started: datetime) -> None:
        detail_lower = detail.lower()
        if "missing verified email address" in detail_lower or "email not verified" in detail_lower:
            self._task_pending(conn, request_code, task, "blocked: email not verified", started)
            return
        if self._is_retryable_detail(detail):
            self._task_pending(conn, request_code, task, self._retryable_detail(detail), started)
            return
        self._task_error(conn, request_code, task, detail, started)

    def _vaultwarden_rate_limit_detail(self) -> tuple[str, datetime]:
        retry_at = datetime.now(timezone.utc) + timedelta(
            seconds=float(self._settings.vaultwarden_admin_rate_limit_backoff_sec)
        )
        retry_iso = retry_at.strftime("%Y-%m-%dT%H:%M:%SZ")
        return f"rate limited until {retry_iso}", retry_at

    @staticmethod
    def _parse_retry_at(detail: str) -> datetime | None:
        prefix = "rate limited until "
        if not isinstance(detail, str) or not detail.startswith(prefix):
            return None
        ts = detail[len(prefix) :].strip()
        for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z"):
            try:
                parsed = datetime.strptime(ts, fmt)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed
            except ValueError:
                continue
        return None

    def _vaultwarden_retry_due(self, conn, request_code: str) -> bool:
        row = conn.execute(
            """
            SELECT status, detail
            FROM access_request_tasks
            WHERE request_code = %s AND task = 'vaultwarden_invite'
            """,
            (request_code,),
        ).fetchone()
        if not isinstance(row, dict):
            return True
        if row.get("status") != "pending":
            return True
        retry_at = self._parse_retry_at(row.get("detail") or "")
        if not retry_at:
            return True
        return datetime.now(timezone.utc) >= retry_at
