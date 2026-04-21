from __future__ import annotations

from datetime import datetime
from typing import Any

from .cluster_state_contract import *
from .cluster_state_nodes import *

def _summarize_kustomizations(payload: dict[str, Any]) -> dict[str, Any]:
    not_ready: list[dict[str, Any]] = []
    for item in _items(payload):
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        spec = item.get("spec") if isinstance(item.get("spec"), dict) else {}
        status = item.get("status") if isinstance(item.get("status"), dict) else {}
        name = metadata.get("name") if isinstance(metadata.get("name"), str) else ""
        namespace = metadata.get("namespace") if isinstance(metadata.get("namespace"), str) else ""
        conditions = status.get("conditions")
        ready, reason, message = _condition_status(conditions, "Ready")
        suspended = bool(spec.get("suspend"))
        if ready is True and not suspended:
            continue
        not_ready.append(
            {
                "name": name,
                "namespace": namespace,
                "ready": ready,
                "suspended": suspended,
                "reason": reason,
                "message": message,
            }
        )
    not_ready.sort(key=lambda item: (item.get("namespace") or "", item.get("name") or ""))
    return {
        "total": len(_items(payload)),
        "not_ready": len(not_ready),
        "items": not_ready,
    }


def _namespace_allowed(namespace: str) -> bool:
    if not namespace:
        return False
    if namespace in _WORKLOAD_ALLOWED_NAMESPACES:
        return True
    return namespace not in _SYSTEM_NAMESPACES


def _event_timestamp(event: dict[str, Any]) -> str:
    for key in ("eventTime", "lastTimestamp", "firstTimestamp"):
        value = event.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _event_sort_key(timestamp: str) -> float:
    if not timestamp:
        return 0.0
    try:
        return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _summarize_events(payload: dict[str, Any]) -> dict[str, Any]:
    warnings: list[dict[str, Any]] = []
    by_reason: dict[str, int] = {}
    by_namespace: dict[str, int] = {}
    for event in _items(payload):
        metadata = event.get("metadata") if isinstance(event.get("metadata"), dict) else {}
        namespace = metadata.get("namespace") if isinstance(metadata.get("namespace"), str) else ""
        if not _namespace_allowed(namespace):
            continue
        event_type = event.get("type") if isinstance(event.get("type"), str) else ""
        if event_type != _EVENT_WARNING:
            continue
        reason = event.get("reason") if isinstance(event.get("reason"), str) else ""
        message = event.get("message") if isinstance(event.get("message"), str) else ""
        count = event.get("count") if isinstance(event.get("count"), int) else 1
        involved = (
            event.get("involvedObject") if isinstance(event.get("involvedObject"), dict) else {}
        )
        timestamp = _event_timestamp(event)
        warnings.append(
            {
                "namespace": namespace,
                "reason": reason,
                "message": message,
                "count": count,
                "last_seen": timestamp,
                "object_kind": involved.get("kind") or "",
                "object_name": involved.get("name") or "",
            }
        )
        if reason:
            by_reason[reason] = by_reason.get(reason, 0) + count
        if namespace:
            by_namespace[namespace] = by_namespace.get(namespace, 0) + count
    warnings.sort(key=lambda item: _event_sort_key(item.get("last_seen") or ""), reverse=True)
    top = warnings[:_EVENTS_MAX]
    top_reason = ""
    top_reason_count = 0
    if by_reason:
        top_reason, top_reason_count = sorted(
            by_reason.items(), key=lambda item: (-item[1], item[0])
        )[0]
    latest_warning = top[0] if top else None
    return {
        "warnings_total": len(warnings),
        "warnings_by_reason": by_reason,
        "warnings_by_namespace": by_namespace,
        "warnings_recent": top,
        "warnings_top_reason": {"reason": top_reason, "count": top_reason_count},
        "warnings_latest": latest_warning,
    }

__all__ = [name for name in globals() if (name.startswith("_") and not name.startswith("__")) or name in {"ClusterStateSummary", "SignalContext"}]
