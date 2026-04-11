from __future__ import annotations
from .common import *
from .nodes import *
from .k8s import *
from .pods import *
from .vm import *
from .trends import *
from .metrics import *
from .metrics_extra import *
from .context import *

def _node_context(
    node_details: list[dict[str, Any]],
    node_load: list[dict[str, Any]],
    node_baseline: dict[str, dict[str, dict[str, float]]],
    node_workloads: dict[str, dict[str, int]],
) -> list[dict[str, Any]]:
    load_map = {entry.get("node"): entry for entry in node_load if isinstance(entry, dict)}
    output: list[dict[str, Any]] = []
    for entry in node_details:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            continue
        load_entry = load_map.get(name, {})
        baseline = node_baseline.get(name, {}) if isinstance(node_baseline, dict) else {}
        deltas: dict[str, float] = {}
        for key in ("cpu", "ram", "net", "io", "disk"):
            current = load_entry.get(key)
            stats = baseline.get(key, {}) if isinstance(baseline, dict) else {}
            delta = _baseline_delta(current, stats)
            if delta is not None:
                deltas[key] = delta
        workloads = node_workloads.get(name, {}) if isinstance(node_workloads, dict) else {}
        workloads_top = sorted(workloads.items(), key=lambda item: (-item[1], item[0]))[:_NODE_WORKLOAD_TOP]
        output.append(
            {
                "node": name,
                "ready": entry.get("ready"),
                "roles": entry.get("roles"),
                "is_worker": entry.get("is_worker"),
                "hardware": entry.get("hardware"),
                "arch": entry.get("arch"),
                "os": entry.get("os"),
                "taints": entry.get("taints"),
                "unschedulable": entry.get("unschedulable"),
                "pressure_flags": entry.get("pressure"),
                "pods_total": load_entry.get("pods_total"),
                "cpu": load_entry.get("cpu"),
                "ram": load_entry.get("ram"),
                "disk": load_entry.get("disk"),
                "net": load_entry.get("net"),
                "io": load_entry.get("io"),
                "load_index": load_entry.get("load_index"),
                "baseline": baseline,
                "baseline_delta": deltas,
                "workloads_top": workloads_top,
            }
        )
    output.sort(key=lambda item: (-(item.get("load_index") or 0), item.get("node") or ""))
    return output


def _baseline_delta(current: Any, stats: dict[str, Any]) -> float | None:
    if not isinstance(current, (int, float)):
        return None
    avg = stats.get("avg")
    if not isinstance(avg, (int, float)) or avg == 0:
        return None
    return round(((float(current) - float(avg)) / float(avg)) * 100, 2)


def _delta_severity(delta: float) -> str:
    magnitude = abs(delta)
    if magnitude >= _BASELINE_DELTA_CRIT:
        return "critical"
    if magnitude >= _BASELINE_DELTA_WARN:
        return "warning"
    return "info"


def _delta_entry_label(entry: dict[str, Any]) -> tuple[str, str]:
    if "node" in entry:
        return ("node", str(entry.get("node") or ""))
    return ("namespace", str(entry.get("namespace") or ""))


def _delta_top(entries: list[dict[str, Any]], key: str, limit: int = _DELTA_TOP_LIMIT) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        deltas = entry.get("baseline_delta") if isinstance(entry.get("baseline_delta"), dict) else {}
        delta = deltas.get(key)
        if not isinstance(delta, (int, float)):
            continue
        label_key, label_value = _delta_entry_label(entry)
        output.append(
            {
                label_key: label_value,
                "metric": key,
                "delta": delta,
                "severity": _delta_severity(float(delta)),
            }
        )
    output.sort(key=lambda item: (-(abs(item.get("delta") or 0)), item.get("metric") or ""))
    return output[:limit]


def _reason_top(counts: dict[str, Any], limit: int = _REASON_TOP_LIMIT) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for reason, value in counts.items() if isinstance(counts, dict) else []:
        if isinstance(reason, str) and reason and isinstance(value, (int, float)):
            output.append({"reason": reason, "count": int(value)})
    output.sort(key=lambda item: (-item.get("count", 0), item.get("reason") or ""))
    return output[:limit]


def _pod_issue_summary(pod_issues: dict[str, Any], metrics: dict[str, Any]) -> dict[str, Any]:
    waiting = pod_issues.get("waiting_reasons") if isinstance(pod_issues, dict) else {}
    phase = pod_issues.get("phase_reasons") if isinstance(pod_issues, dict) else {}
    return {
        "waiting_reasons_top": _reason_top(waiting),
        "phase_reasons_top": _reason_top(phase),
        "namespace_issue_top": metrics.get("namespace_issue_top") or {},
    }


def _delta_hit(delta: Any) -> bool:
    if not isinstance(delta, (int, float)):
        return False
    return abs(float(delta)) >= _BASELINE_DELTA_WARN


def _node_delta_signals(node_context: list[dict[str, Any]]) -> list[dict[str, Any]]:
    signals: list[dict[str, Any]] = []
    for entry in node_context:
        if not isinstance(entry, dict):
            continue
        node = entry.get("node")
        deltas = entry.get("baseline_delta") if isinstance(entry.get("baseline_delta"), dict) else {}
        baseline = entry.get("baseline") if isinstance(entry.get("baseline"), dict) else {}
        if not isinstance(node, str) or not node:
            continue
        for metric in ("cpu", "ram", "net", "io", "disk"):
            delta = deltas.get(metric)
            if not _delta_hit(delta):
                continue
            avg = baseline.get(metric, {}).get("avg") if isinstance(baseline.get(metric), dict) else None
            signals.append(
                {
                    "scope": "node",
                    "target": node,
                    "metric": metric,
                    "current": entry.get(metric),
                    "baseline_avg": avg,
                    "delta_pct": delta,
                    "severity": _delta_severity(float(delta)),
                }
            )
    return signals


def _namespace_delta_signals(namespace_context: list[dict[str, Any]]) -> list[dict[str, Any]]:
    signals: list[dict[str, Any]] = []
    for entry in namespace_context:
        if not isinstance(entry, dict):
            continue
        namespace = entry.get("namespace")
        deltas = entry.get("baseline_delta") if isinstance(entry.get("baseline_delta"), dict) else {}
        baseline = entry.get("baseline") if isinstance(entry.get("baseline"), dict) else {}
        if not isinstance(namespace, str) or not namespace:
            continue
        for metric, current_key in (("cpu", "cpu_usage"), ("mem", "mem_usage")):
            delta = deltas.get(metric)
            if not _delta_hit(delta):
                continue
            avg = baseline.get(metric, {}).get("avg") if isinstance(baseline.get(metric), dict) else None
            signals.append(
                {
                    "scope": "namespace",
                    "target": namespace,
                    "metric": metric,
                    "current": entry.get(current_key),
                    "baseline_avg": avg,
                    "delta_pct": delta,
                    "severity": _delta_severity(float(delta)),
                }
            )
    return signals


def _kustomization_signals(kustomizations: dict[str, Any]) -> list[dict[str, Any]]:
    count = int(kustomizations.get("not_ready") or 0) if isinstance(kustomizations, dict) else 0
    if count <= 0:
        return []
    return [
        {
            "scope": "flux",
            "target": "kustomizations",
            "metric": "not_ready",
            "current": count,
            "severity": "warning",
        }
    ]


def _pod_issue_signals(pod_issues: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(pod_issues, dict):
        return []
    signals: list[dict[str, Any]] = []
    pending_over = int(pod_issues.get("pending_over_15m") or 0)
    if pending_over > 0:
        signals.append(
            {
                "scope": "pods",
                "target": "pending_over_15m",
                "metric": "count",
                "current": pending_over,
                "severity": "warning",
            }
        )
    counts = pod_issues.get("counts") if isinstance(pod_issues.get("counts"), dict) else {}
    failed = int(counts.get("Failed") or 0) if isinstance(counts, dict) else 0
    if failed > 0:
        signals.append(
            {
                "scope": "pods",
                "target": "failed",
                "metric": "count",
                "current": failed,
                "severity": "critical",
            }
        )
    return signals


def _workload_health_signals(workloads_health: dict[str, Any]) -> list[dict[str, Any]]:
    not_ready = _workload_not_ready_items(workloads_health)
    if not not_ready:
        return []
    output: list[dict[str, Any]] = []
    for entry in not_ready[:5]:
        output.append(
            {
                "scope": "workload",
                "target": f"{entry.get('namespace')}/{entry.get('workload')}",
                "metric": "not_ready",
                "current": entry.get("ready") or 0,
                "desired": entry.get("desired") or 0,
                "severity": "warning",
            }
        )
    return output


def _severity_rank(value: Any) -> int:
    if value == "critical":
        return 0
    if value == "warning":
        return 1
    return 2


def _pvc_pressure_signals(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    pvc_top = _pvc_top(metrics.get("pvc_usage_top", []))
    if not pvc_top:
        return []
    output: list[dict[str, Any]] = []
    for entry in pvc_top:
        used = entry.get("used_percent")
        if not isinstance(used, (int, float)) or used < _PVC_PRESSURE_THRESHOLD:
            continue
        output.append(
            {
                "scope": "pvc",
                "target": f"{entry.get('namespace')}/{entry.get('pvc')}",
                "metric": "used_percent",
                "current": used,
                "severity": "warning" if used < _PVC_CRITICAL_THRESHOLD else "critical",
            }
        )
    return output


def _build_signals(context: SignalContext) -> list[dict[str, Any]]:
    signals = (
        _node_delta_signals(context.node_context)
        + _namespace_delta_signals(context.namespace_context)
        + _workload_health_signals(context.workloads_health)
        + _pod_issue_signals(context.pod_issues)
        + _kustomization_signals(context.kustomizations)
        + _pvc_pressure_signals(context.metrics)
    )
    signals.sort(key=lambda item: (_severity_rank(item.get("severity")), item.get("scope") or ""))
    return signals[:_SIGNAL_LIMIT]


def _node_profiles(
    node_context: list[dict[str, Any]],
    node_pods: list[dict[str, Any]],
    node_workloads: dict[str, dict[str, int]],
) -> list[dict[str, Any]]:
    pod_map = {entry.get("node"): entry for entry in node_pods if isinstance(entry, dict)}
    workload_map = node_workloads or {}
    profiles: list[dict[str, Any]] = []
    for entry in node_context:
        if not isinstance(entry, dict):
            continue
        node = entry.get("node")
        if not isinstance(node, str) or not node:
            continue
        pods = pod_map.get(node, {})
        workloads = workload_map.get(node, {})
        workloads_top = sorted(workloads.items(), key=lambda item: (-item[1], item[0]))[:_NODE_WORKLOAD_TOP]
        profiles.append(
            {
                "node": node,
                "ready": entry.get("ready"),
                "hardware": entry.get("hardware"),
                "arch": entry.get("arch"),
                "roles": entry.get("roles"),
                "pods_total": pods.get("pods_total"),
                "pods_running": pods.get("pods_running"),
                "namespaces_top": pods.get("namespaces_top") or [],
                "workloads_top": workloads_top,
                "load_index": entry.get("load_index"),
                "cpu": entry.get("cpu"),
                "ram": entry.get("ram"),
                "net": entry.get("net"),
                "io": entry.get("io"),
                "disk": entry.get("disk"),
                "baseline_delta": entry.get("baseline_delta") or {},
            }
        )
    profiles.sort(key=lambda item: (-(item.get("load_index") or 0), item.get("node") or ""))
    return profiles[:_PROFILE_LIMIT]


def _namespace_profiles(namespace_context: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries = [entry for entry in namespace_context if isinstance(entry, dict)]
    entries.sort(key=lambda item: (-(item.get("pods_total") or 0), item.get("namespace") or ""))
    output: list[dict[str, Any]] = []
    for entry in entries[:_PROFILE_LIMIT]:
        output.append(
            {
                "namespace": entry.get("namespace"),
                "pods_total": entry.get("pods_total"),
                "pods_running": entry.get("pods_running"),
                "primary_node": entry.get("primary_node"),
                "nodes_top": entry.get("nodes_top") or [],
                "cpu_usage": entry.get("cpu_usage"),
                "mem_usage": entry.get("mem_usage"),
                "cpu_ratio": entry.get("cpu_ratio"),
                "mem_ratio": entry.get("mem_ratio"),
                "baseline_delta": entry.get("baseline_delta") or {},
            }
        )
    return output


def _workload_profiles(workloads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries = [entry for entry in workloads if isinstance(entry, dict)]
    entries.sort(
        key=lambda item: (-(item.get("pods_total") or 0), item.get("namespace") or "", item.get("workload") or ""),
    )
    output: list[dict[str, Any]] = []
    for entry in entries[:_PROFILE_LIMIT]:
        nodes = entry.get("nodes") if isinstance(entry.get("nodes"), dict) else {}
        nodes_top = (
            sorted(nodes.items(), key=lambda item: (-item[1], item[0]))[:3]
            if isinstance(nodes, dict)
            else []
        )
        output.append(
            {
                "namespace": entry.get("namespace"),
                "workload": entry.get("workload"),
                "source": entry.get("source"),
                "pods_total": entry.get("pods_total"),
                "pods_running": entry.get("pods_running"),
                "primary_node": entry.get("primary_node"),
                "nodes_top": nodes_top,
            }
        )
    return output



__all__ = [name for name in globals() if not name.startswith("__")]
