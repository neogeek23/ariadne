from __future__ import annotations
from .common import *
from .nodes import *
from .k8s import *
from .pods import *

def _fetch_nodes(errors: list[str]) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    nodes: dict[str, Any] = {}
    details: list[dict[str, Any]] = []
    summary: dict[str, Any] = {}
    try:
        payload = get_json("/api/v1/nodes")
        nodes = _summarize_nodes(payload)
        details = _node_details(payload)
        summary = _summarize_inventory(details)
    except Exception as exc:
        errors.append(f"nodes: {exc}")
    return nodes, details, summary


def _fetch_flux(errors: list[str]) -> dict[str, Any]:
    try:
        payload = get_json(
            "/apis/kustomize.toolkit.fluxcd.io/v1/namespaces/flux-system/kustomizations"
        )
        return _summarize_kustomizations(payload)
    except Exception as exc:
        errors.append(f"flux: {exc}")
    return {}


def _fetch_pods(
    errors: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    workloads: list[dict[str, Any]] = []
    namespace_pods: list[dict[str, Any]] = []
    namespace_nodes: list[dict[str, Any]] = []
    node_pods: list[dict[str, Any]] = []
    pod_issues: dict[str, Any] = {}
    try:
        pods_payload = get_json("/api/v1/pods?limit=5000")
        workloads = _summarize_workloads(pods_payload)
        namespace_pods = _summarize_namespace_pods(pods_payload)
        namespace_nodes = _summarize_namespace_nodes(pods_payload)
        node_pods = _summarize_node_pods(pods_payload)
        pod_issues = _summarize_pod_issues(pods_payload)
    except Exception as exc:
        errors.append(f"pods: {exc}")
    return workloads, namespace_pods, namespace_nodes, node_pods, pod_issues


def _fetch_jobs(errors: list[str]) -> dict[str, Any]:
    try:
        jobs_payload = get_json("/apis/batch/v1/jobs?limit=2000")
        return _summarize_jobs(jobs_payload)
    except Exception as exc:
        errors.append(f"jobs: {exc}")
    return {}


def _summarize_longhorn_volumes(payload: dict[str, Any]) -> dict[str, Any]:
    items = _items(payload)
    if not items:
        return {}
    by_state: dict[str, int] = {}
    by_robustness: dict[str, int] = {}
    degraded: list[dict[str, Any]] = []
    attached_count = 0
    detached_count = 0
    degraded_count = 0
    for volume in items:
        metadata = volume.get("metadata") if isinstance(volume.get("metadata"), dict) else {}
        status = volume.get("status") if isinstance(volume.get("status"), dict) else {}
        spec = volume.get("spec") if isinstance(volume.get("spec"), dict) else {}
        name = metadata.get("name") if isinstance(metadata.get("name"), str) else ""
        if not name:
            continue
        state = status.get("state") if isinstance(status.get("state"), str) else "unknown"
        robustness = (
            status.get("robustness") if isinstance(status.get("robustness"), str) else "unknown"
        )
        state_lower = state.lower()
        robustness_lower = robustness.lower()
        by_state[state] = by_state.get(state, 0) + 1
        by_robustness[robustness] = by_robustness.get(robustness, 0) + 1
        if state_lower == "attached":
            attached_count += 1
        elif state_lower == "detached":
            detached_count += 1
        if robustness_lower in {"degraded", "faulted"}:
            degraded_count += 1
            degraded.append(
                {
                    "name": name,
                    "state": state,
                    "robustness": robustness,
                    "size": spec.get("size"),
                    "actual_size": status.get("actualSize"),
                }
            )
    degraded.sort(key=lambda item: item.get("name") or "")
    return {
        "total": len(items),
        "by_state": by_state,
        "by_robustness": by_robustness,
        "attached_count": attached_count,
        "detached_count": detached_count,
        "degraded": degraded,
        "degraded_count": degraded_count,
    }


def _fetch_longhorn(errors: list[str]) -> dict[str, Any]:
    try:
        payload = get_json(
            "/apis/longhorn.io/v1beta2/namespaces/longhorn-system/volumes"
        )
        return _summarize_longhorn_volumes(payload)
    except Exception as exc:
        errors.append(f"longhorn: {exc}")
    return {}


def _fetch_workload_health(errors: list[str]) -> dict[str, Any]:
    try:
        deployments_payload = get_json("/apis/apps/v1/deployments?limit=2000")
        statefulsets_payload = get_json("/apis/apps/v1/statefulsets?limit=2000")
        daemonsets_payload = get_json("/apis/apps/v1/daemonsets?limit=2000")
        deployments = _summarize_deployments(deployments_payload)
        statefulsets = _summarize_statefulsets(statefulsets_payload)
        daemonsets = _summarize_daemonsets(daemonsets_payload)
        return _summarize_workload_health(deployments, statefulsets, daemonsets)
    except Exception as exc:
        errors.append(f"workloads_health: {exc}")
    return {}


def _fetch_events(errors: list[str]) -> dict[str, Any]:
    try:
        events_payload = get_json("/api/v1/events?limit=2000")
        return _summarize_events(events_payload)
    except Exception as exc:
        errors.append(f"events: {exc}")
    return {}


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


def _alert_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        metric = item.get("metric") if isinstance(item.get("metric"), dict) else {}
        value = item.get("value")
        name = metric.get("alertname")
        if not isinstance(name, str) or not name:
            continue
        severity = metric.get("severity") if isinstance(metric.get("severity"), str) else ""
        output.append(
            {
                "alert": name,
                "severity": severity,
                "value": value,
            }
        )
    output.sort(key=lambda item: (-(item.get("value") or 0), item.get("alert") or ""))
    return output


def _vm_alerts_now() -> list[dict[str, Any]]:
    entries = _vm_vector('sum by (alertname,severity) (ALERTS{alertstate="firing"})')
    return _alert_entries(entries)[:_ALERT_TOP_LIMIT]


def _vm_alerts_trend(window: str) -> list[dict[str, Any]]:
    entries = _vm_vector(
        f"topk({_ALERT_TOP_LIMIT}, sum by (alertname,severity) (count_over_time(ALERTS{{alertstate=\"firing\"}}[{window}])))"
    )
    return _alert_entries(entries)


def _alertmanager_alerts(errors: list[str]) -> list[dict[str, Any]]:
    base = settings.alertmanager_url
    if not base:
        return []
    url = f"{base.rstrip('/')}/api/v2/alerts"
    try:
        with httpx.Client(timeout=settings.cluster_state_vm_timeout_sec) as client:
            resp = client.get(url)
            resp.raise_for_status()
            payload = resp.json()
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
    except Exception as exc:
        errors.append(f"alertmanager: {exc}")
    return []


def _summarize_alerts(alerts: list[dict[str, Any]]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    by_severity: dict[str, int] = {}
    for alert in alerts:
        labels = alert.get("labels") if isinstance(alert.get("labels"), dict) else {}
        alertname = labels.get("alertname")
        if not isinstance(alertname, str) or not alertname:
            continue
        severity = labels.get("severity") if isinstance(labels.get("severity"), str) else ""
        items.append({"alert": alertname, "severity": severity})
        if severity:
            by_severity[severity] = by_severity.get(severity, 0) + 1
    items.sort(key=lambda item: (item.get("severity") or "", item.get("alert") or ""))
    return {
        "total": len(items),
        "by_severity": by_severity,
        "items": items[:_ALERT_TOP_LIMIT],
    }


def _filter_namespace_vector(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        metric = item.get("metric") if isinstance(item.get("metric"), dict) else {}
        namespace = metric.get("namespace")
        if not isinstance(namespace, str) or not namespace:
            continue
        if namespace in _SYSTEM_NAMESPACES:
            continue
        output.append(item)
    return output


def _vm_topk(expr: str, label_key: str) -> dict[str, Any] | None:
    result = _vm_vector(expr)
    if not result:
        return None
    metric = result[0].get("metric") if isinstance(result[0], dict) else {}
    value = result[0].get("value")
    label = metric.get(label_key) if isinstance(metric, dict) else None
    return {"label": label or "", "value": value, "metric": metric}



__all__ = [name for name in globals() if not name.startswith("__")]
