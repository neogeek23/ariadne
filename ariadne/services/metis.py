from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import time
from pathlib import Path
from typing import Any

from ..settings import settings
from ..utils.logging import get_logger


logger = get_logger(__name__)

_SNAPSHOT_KEYS = ("hostname", "kernel", "os_image", "k3s_version", "containerd", "package_sample")
_TIMESTAMP_KEYS = ("collected_at", "timestamp", "generated_at", "created_at")


@dataclass(frozen=True)
class MetisSentinelWatchSummary:
    status: str
    source: str
    snapshots: int
    hosts: int
    hostnames: list[str] = field(default_factory=list)
    latest_snapshot_at: str = ""
    latest_snapshot_age_sec: float | None = None
    detail: str = ""


def _parse_timestamp(raw: Any) -> datetime | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _normalize_snapshots(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("snapshots", "items", "data"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    if any(key in payload for key in _SNAPSHOT_KEYS):
        return [payload]
    return []


def _snapshot_hostname(snapshot: dict[str, Any], fallback: str) -> str:
    for key in ("hostname", "host", "name"):
        value = snapshot.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return fallback


def _snapshot_timestamp(snapshot: dict[str, Any], fallback_mtime: float) -> datetime:
    for key in _TIMESTAMP_KEYS:
        ts = _parse_timestamp(snapshot.get(key))
        if ts is not None:
            return ts.astimezone(timezone.utc)
    return datetime.fromtimestamp(fallback_mtime, tz=timezone.utc)


class MetisService:
    def ready(self) -> bool:
        return bool(settings.metis_sentinel_dir)

    def _finish(
        self,
        status: str,
        source: str,
        snapshots: list[dict[str, Any]],
        detail: str,
        latest_ts: datetime | None = None,
    ) -> MetisSentinelWatchSummary:
        hostnames = sorted(
            {
                hostname
                for idx, snapshot in enumerate(snapshots)
                if (hostname := _snapshot_hostname(snapshot, f"snapshot-{idx + 1}"))
            }
        )
        summary = MetisSentinelWatchSummary(
            status=status,
            source=source,
            snapshots=len(snapshots),
            hosts=len(hostnames),
            hostnames=hostnames,
            latest_snapshot_at=latest_ts.isoformat() if latest_ts is not None else "",
            latest_snapshot_age_sec=(
                max(0.0, (datetime.now(timezone.utc) - latest_ts).total_seconds()) if latest_ts is not None else None
            ),
            detail=detail,
        )
        logger.info(
            "metis sentinel watch finished",
            extra={
                "event": "metis_sentinel_watch",
                "status": summary.status,
                "source": summary.source,
                "snapshots": summary.snapshots,
                "hosts": summary.hosts,
                "detail": summary.detail,
            },
        )
        return summary

    def watch_sentinel(self) -> MetisSentinelWatchSummary:
        if not settings.metis_sentinel_dir:
            return self._finish("skipped", "", [], "metis sentinel dir not configured")

        source = Path(settings.metis_sentinel_dir)
        if not source.exists():
            return self._finish("error", str(source), [], "metis sentinel dir does not exist")
        if not source.is_dir():
            return self._finish("error", str(source), [], "metis sentinel path is not a directory")

        snapshots: list[dict[str, Any]] = []
        latest_ts: datetime | None = None
        detail_parts: list[str] = []
        newest_mtime = 0.0

        files = sorted(path for path in source.rglob("*.json") if path.is_file())
        if not files:
            return self._finish("error", str(source), [], "metis sentinel dir does not contain snapshots")

        for file_path in files:
            try:
                payload = json.loads(file_path.read_text())
            except Exception as exc:  # noqa: BLE001
                detail_parts.append(f"{file_path.name}: {exc}")
                continue
            normalized = _normalize_snapshots(payload)
            if not normalized:
                detail_parts.append(f"{file_path.name}: empty snapshot payload")
                continue
            snapshots.extend(normalized)
            try:
                mtime = file_path.stat().st_mtime
            except OSError:
                mtime = time.time()
            newest_mtime = max(newest_mtime, mtime)
            for snapshot in normalized:
                ts = _snapshot_timestamp(snapshot, mtime)
                if latest_ts is None or ts > latest_ts:
                    latest_ts = ts

        if not snapshots:
            detail = "; ".join(detail_parts) if detail_parts else "metis sentinel snapshots were empty"
            return self._finish("error", str(source), [], detail)

        if newest_mtime > 0.0:
            latest_file_ts = datetime.fromtimestamp(newest_mtime, tz=timezone.utc)
            if latest_ts is None or latest_file_ts > latest_ts:
                latest_ts = latest_file_ts

        detail = f"loaded {len(files)} file(s) and {len(snapshots)} snapshot(s)"
        if detail_parts:
            detail = f"{detail}; {'; '.join(detail_parts)}"

        status = "ok"
        if settings.metis_sentinel_stale_after_sec > 0 and latest_ts is not None:
            age_sec = max(0.0, (datetime.now(timezone.utc) - latest_ts).total_seconds())
            if age_sec > settings.metis_sentinel_stale_after_sec:
                status = "error"
                detail = (
                    f"latest sentinel snapshot is stale by {round(age_sec, 1)}s "
                    f"(limit {settings.metis_sentinel_stale_after_sec:.0f}s)"
                )
                if detail_parts:
                    detail = f"{detail}; {'; '.join(detail_parts)}"

        if detail_parts and status == "ok":
            status = "error"

        return self._finish(status, str(source), snapshots, detail, latest_ts=latest_ts)


metis = MetisService()
