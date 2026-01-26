from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx

from ..db.storage import Storage
from ..k8s.client import get_json
from ..metrics.metrics import set_cluster_state_metrics
from ..settings import settings
from ..utils.logging import get_logger


logger = get_logger(__name__)

_VALUE_PAIR_LEN = 2


@dataclass(frozen=True)
class ClusterStateSummary:
    nodes_total: int | None
    nodes_ready: int | None
    pods_running: int | None
    kustomizations_not_ready: int | None
    errors: int


def _items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    items = payload.get("items") if isinstance(payload.get("items"), list) else []
    return [item for item in items if isinstance(item, dict)]


def _node_ready(conditions: Any) -> bool:
    if not isinstance(conditions, list):
        return False
    for condition in conditions:
        if not isinstance(condition, dict):
            continue
        if condition.get("type") == "Ready":
            return condition.get("status") == "True"
    return False


def _summarize_nodes(payload: dict[str, Any]) -> dict[str, Any]:
    names: list[str] = []
    not_ready: list[str] = []
    for node in _items(payload):
        metadata = node.get("metadata") if isinstance(node.get("metadata"), dict) else {}
        status = node.get("status") if isinstance(node.get("status"), dict) else {}
        name = metadata.get("name") if isinstance(metadata.get("name"), str) else ""
        if not name:
            continue
        names.append(name)
        if not _node_ready(status.get("conditions")):
            not_ready.append(name)
    names.sort()
    not_ready.sort()
    total = len(names)
    ready = total - len(not_ready)
    return {
        "total": total,
        "ready": ready,
        "not_ready": len(not_ready),
        "names": names,
        "not_ready_names": not_ready,
    }


def _condition_status(conditions: Any, cond_type: str) -> tuple[bool | None, str, str]:
    if not isinstance(conditions, list):
        return None, "", ""
    for condition in conditions:
        if not isinstance(condition, dict):
            continue
        if condition.get("type") != cond_type:
            continue
        status = condition.get("status")
        if status == "True":
            return True, condition.get("reason") or "", condition.get("message") or ""
        if status == "False":
            return False, condition.get("reason") or "", condition.get("message") or ""
        return None, condition.get("reason") or "", condition.get("message") or ""
    return None, "", ""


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


def _vm_query(expr: str) -> list[dict[str, Any]] | None:
    base = settings.vm_url
    if not base:
        return None
    url = f"{base.rstrip('/')}/api/v1/query"
    params = {"query": expr}
    with httpx.Client(timeout=settings.cluster_state_vm_timeout_sec) as client:
        resp = client.get(url, params=params)
        resp.raise_for_status()
        payload = resp.json()
    if payload.get("status") != "success":
        return None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    result = data.get("result")
    return result if isinstance(result, list) else None


def _vm_scalar(expr: str) -> float | None:
    result = _vm_query(expr)
    if not result:
        return None
    value = result[0].get("value") if isinstance(result[0], dict) else None
    if not isinstance(value, list) or len(value) < _VALUE_PAIR_LEN:
        return None
    try:
        return float(value[1])
    except (TypeError, ValueError):
        return None


def _vm_vector(expr: str) -> list[dict[str, Any]]:
    result = _vm_query(expr) or []
    output: list[dict[str, Any]] = []
    for item in result:
        if not isinstance(item, dict):
            continue
        metric = item.get("metric") if isinstance(item.get("metric"), dict) else {}
        value = item.get("value") if isinstance(item.get("value"), list) else []
        if len(value) < _VALUE_PAIR_LEN:
            continue
        try:
            numeric = float(value[1])
        except (TypeError, ValueError):
            continue
        output.append({"metric": metric, "value": numeric})
    return output


def _summarize_metrics(errors: list[str]) -> dict[str, Any]:
    metrics: dict[str, Any] = {}
    try:
        metrics["nodes_total"] = _vm_scalar("count(kube_node_info)")
        metrics["nodes_ready"] = _vm_scalar(
            "count(kube_node_status_condition{condition=\"Ready\",status=\"true\"})"
        )
        metrics["pods_running"] = _vm_scalar("sum(kube_pod_status_phase{phase=\"Running\"})")
        metrics["pods_pending"] = _vm_scalar("sum(kube_pod_status_phase{phase=\"Pending\"})")
        metrics["pods_failed"] = _vm_scalar("sum(kube_pod_status_phase{phase=\"Failed\"})")
        metrics["pods_succeeded"] = _vm_scalar("sum(kube_pod_status_phase{phase=\"Succeeded\"})")
        metrics["top_restarts_1h"] = _vm_vector(
            "topk(5, sum by (namespace,pod) (increase(kube_pod_container_status_restarts_total[1h])))"
        )
    except Exception as exc:
        errors.append(f"vm: {exc}")
    return metrics


def collect_cluster_state() -> tuple[dict[str, Any], ClusterStateSummary]:
    errors: list[str] = []
    collected_at = datetime.now(timezone.utc)

    nodes: dict[str, Any] | None = None
    try:
        payload = get_json("/api/v1/nodes")
        nodes = _summarize_nodes(payload)
    except Exception as exc:
        errors.append(f"nodes: {exc}")

    kustomizations: dict[str, Any] | None = None
    try:
        payload = get_json(
            "/apis/kustomize.toolkit.fluxcd.io/v1/namespaces/flux-system/kustomizations"
        )
        kustomizations = _summarize_kustomizations(payload)
    except Exception as exc:
        errors.append(f"flux: {exc}")

    metrics = _summarize_metrics(errors)

    snapshot = {
        "collected_at": collected_at.isoformat(),
        "nodes": nodes or {},
        "flux": kustomizations or {},
        "metrics": metrics,
        "errors": errors,
    }

    summary = ClusterStateSummary(
        nodes_total=(nodes or {}).get("total"),
        nodes_ready=(nodes or {}).get("ready"),
        pods_running=metrics.get("pods_running"),
        kustomizations_not_ready=(kustomizations or {}).get("not_ready"),
        errors=len(errors),
    )
    set_cluster_state_metrics(
        collected_at,
        summary.nodes_total,
        summary.nodes_ready,
        summary.pods_running,
        summary.kustomizations_not_ready,
    )
    return snapshot, summary


def run_cluster_state(storage: Storage) -> ClusterStateSummary:
    snapshot, summary = collect_cluster_state()
    try:
        storage.record_cluster_state(snapshot)
        storage.prune_cluster_state(settings.cluster_state_keep)
    except Exception as exc:
        logger.info(
            "cluster state storage failed",
            extra={"event": "cluster_state", "status": "error", "detail": str(exc)},
        )
    return summary
