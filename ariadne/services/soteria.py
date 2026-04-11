from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

from ..settings import settings
from ..utils.logging import get_logger


logger = get_logger(__name__)


@dataclass(frozen=True)
class SoteriaRunSummary:
    action: str
    status: str
    endpoint: str
    attempted: int
    succeeded: int
    failed: int
    skipped: int
    detail: str = ""
    results: list[dict[str, Any]] = field(default_factory=list)


def _parse_backup_target(raw: str) -> tuple[str, str] | None:
    value = raw.strip()
    if not value:
        return None
    namespace, sep, pvc = value.partition("/")
    namespace = namespace.strip()
    pvc = pvc.strip()
    if sep != "/" or not namespace or not pvc:
        return None
    return namespace, pvc


def _parse_restore_target(raw: str) -> tuple[str, str, str] | None:
    value = raw.strip()
    if not value:
        return None
    source, sep, target_pvc = value.partition("=")
    source = source.strip()
    target_pvc = target_pvc.strip()
    if sep != "=" or not source or not target_pvc:
        return None
    parsed = _parse_backup_target(source)
    if parsed is None:
        return None
    namespace, pvc = parsed
    return namespace, pvc, target_pvc


class SoteriaService:
    def _backup_url(self) -> str:
        if settings.soteria_backup_url:
            return settings.soteria_backup_url
        if settings.soteria_base_url:
            return f"{settings.soteria_base_url}/v1/backup"
        return ""

    def _restore_url(self) -> str:
        if settings.soteria_restore_test_url:
            return settings.soteria_restore_test_url
        if settings.soteria_base_url:
            return f"{settings.soteria_base_url}/v1/restore-test"
        return ""

    def ready_for_backup(self) -> bool:
        return bool(self._backup_url() and settings.soteria_backup_targets)

    def ready_for_restore_tests(self) -> bool:
        return bool(self._restore_url() and settings.soteria_restore_test_targets)

    def _finish(
        self,
        action: str,
        status: str,
        endpoint: str,
        attempted: int,
        succeeded: int,
        failed: int,
        skipped: int,
        detail: str,
        results: list[dict[str, Any]],
    ) -> SoteriaRunSummary:
        summary = SoteriaRunSummary(
            action=action,
            status=status,
            endpoint=endpoint,
            attempted=attempted,
            succeeded=succeeded,
            failed=failed,
            skipped=skipped,
            detail=detail,
            results=results,
        )
        logger.info(
            "soteria schedule finished",
            extra={
                "event": f"soteria_{action}",
                "status": summary.status,
                "attempted": summary.attempted,
                "succeeded": summary.succeeded,
                "failed": summary.failed,
                "skipped": summary.skipped,
                "detail": summary.detail,
            },
        )
        return summary

    def run_scheduled_backups(self) -> SoteriaRunSummary:
        endpoint = self._backup_url()
        if not endpoint:
            return self._finish("backup", "skipped", "", 0, 0, 0, 0, "soteria backup url not configured", [])
        if not settings.soteria_backup_targets:
            return self._finish("backup", "skipped", endpoint, 0, 0, 0, 0, "no soteria backup targets configured", [])

        attempted = 0
        succeeded = 0
        failed = 0
        skipped = 0
        results: list[dict[str, Any]] = []

        for target in settings.soteria_backup_targets:
            parsed = _parse_backup_target(target)
            if parsed is None:
                skipped += 1
                results.append({"target": target, "status": "skipped", "detail": "invalid target format"})
                continue
            namespace, pvc = parsed
            payload = {
                "namespace": namespace,
                "pvc": pvc,
                "tags": ["trigger=ariadne", "reason=schedule_backup"],
                "dry_run": False,
            }
            attempted += 1
            try:
                with httpx.Client(timeout=settings.soteria_timeout_sec, follow_redirects=True) as client:
                    response = client.post(endpoint, json=payload)
                    response.raise_for_status()
                    body = response.json()
                succeeded += 1
                results.append(
                    {
                        "target": target,
                        "status": "ok",
                        "backup": body.get("backup", ""),
                        "volume": body.get("volume", ""),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                failed += 1
                results.append({"target": target, "status": "error", "detail": str(exc).strip() or "backup failed"})

        status = "ok"
        detail = ""
        if failed > 0:
            status = "error"
            detail = f"{failed} backup target(s) failed"
        elif succeeded == 0:
            status = "skipped"
            detail = "no valid backup targets processed"

        return self._finish("backup", status, endpoint, attempted, succeeded, failed, skipped, detail, results)

    def run_scheduled_restore_tests(self) -> SoteriaRunSummary:
        endpoint = self._restore_url()
        if not endpoint:
            return self._finish(
                "restore_test", "skipped", "", 0, 0, 0, 0, "soteria restore-test url not configured", []
            )
        if not settings.soteria_restore_test_targets:
            return self._finish(
                "restore_test", "skipped", endpoint, 0, 0, 0, 0, "no soteria restore-test targets configured", []
            )

        attempted = 0
        succeeded = 0
        failed = 0
        skipped = 0
        results: list[dict[str, Any]] = []

        for target in settings.soteria_restore_test_targets:
            parsed = _parse_restore_target(target)
            if parsed is None:
                skipped += 1
                results.append({"target": target, "status": "skipped", "detail": "invalid target format"})
                continue
            namespace, pvc, target_pvc = parsed
            payload = {
                "namespace": namespace,
                "pvc": pvc,
                "target_pvc": target_pvc,
                "snapshot": "latest",
                "dry_run": False,
            }
            attempted += 1
            try:
                with httpx.Client(timeout=settings.soteria_timeout_sec, follow_redirects=True) as client:
                    response = client.post(endpoint, json=payload)
                    response.raise_for_status()
                    body = response.json()
                succeeded += 1
                results.append(
                    {
                        "target": target,
                        "status": "ok",
                        "volume": body.get("volume", ""),
                        "backup_url": body.get("backup_url", ""),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                failed += 1
                results.append({"target": target, "status": "error", "detail": str(exc).strip() or "restore test failed"})

        status = "ok"
        detail = ""
        if failed > 0:
            status = "error"
            detail = f"{failed} restore target(s) failed"
        elif succeeded == 0:
            status = "skipped"
            detail = "no valid restore targets processed"

        return self._finish("restore_test", status, endpoint, attempted, succeeded, failed, skipped, detail, results)


soteria = SoteriaService()

