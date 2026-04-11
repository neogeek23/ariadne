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
from .profiles import *
from .analysis import *

def _health_bullets(
    metrics: dict[str, Any],
    nodes_summary: dict[str, Any],
    workloads_health: dict[str, Any],
    anomalies: list[dict[str, Any]],
) -> list[str]:
    bullets: list[str] = []
    nodes_total = metrics.get("nodes_total")
    nodes_ready = metrics.get("nodes_ready")
    if nodes_total is not None and nodes_ready is not None:
        bullets.append(f"Nodes ready: {int(nodes_ready)}/{int(nodes_total)}")
    pods_running = metrics.get("pods_running") or 0
    pods_pending = metrics.get("pods_pending") or 0
    pods_failed = metrics.get("pods_failed") or 0
    bullets.append(f"Pods: {int(pods_running)} running, {int(pods_pending)} pending, {int(pods_failed)} failed")
    not_ready = 0
    for key in ("deployments", "statefulsets", "daemonsets"):
        entry = workloads_health.get(key) if isinstance(workloads_health.get(key), dict) else {}
        not_ready += int(entry.get("not_ready") or 0)
    if not_ready:
        bullets.append(f"Workloads not ready: {not_ready}")
    else:
        bullets.append("Workloads: all ready")
    if anomalies:
        top = anomalies[0].get("summary") if isinstance(anomalies[0], dict) else None
        if isinstance(top, str) and top:
            bullets.append(f"Top concern: {top}")
    return bullets[:4]


def _workload_not_ready_items(workloads_health: dict[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for key in ("deployments", "statefulsets", "daemonsets"):
        entry = workloads_health.get(key) if isinstance(workloads_health.get(key), dict) else {}
        for item in entry.get("items") or []:
            if not isinstance(item, dict):
                continue
            output.append(
                {
                    "kind": key[:-1],
                    "namespace": item.get("namespace") or "",
                    "name": item.get("name") or "",
                    "desired": item.get("desired"),
                    "ready": item.get("ready"),
                }
            )
    output.sort(key=lambda item: (item.get("namespace") or "", item.get("name") or ""))
    return output


def _pod_restarts_top(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for item in metrics.get("top_restarts_1h") or []:
        if not isinstance(item, dict):
            continue
        metric = item.get("metric") if isinstance(item.get("metric"), dict) else {}
        namespace = metric.get("namespace")
        pod = metric.get("pod")
        if not isinstance(namespace, str) or not isinstance(pod, str):
            continue
        output.append(
            {
                "namespace": namespace,
                "pod": pod,
                "value": item.get("value"),
            }
        )
    output.sort(key=lambda item: (-(item.get("value") or 0), item.get("namespace") or ""))
    return output[:5]


def _node_attention_score(node: dict[str, Any]) -> tuple[float, list[str]]:
    score = 0.0
    reasons: list[str] = []
    disk = node.get("disk")
    if isinstance(disk, (int, float)) and disk >= _NODE_DISK_ALERT:
        score += 3 + (disk - _NODE_DISK_ALERT) / 10
        reasons.append(f"disk {disk:.1f}%")
    cpu = node.get("cpu")
    if isinstance(cpu, (int, float)) and cpu >= _NODE_CPU_ALERT:
        score += 2 + (cpu - _NODE_CPU_ALERT) / 20
        reasons.append(f"cpu {cpu:.1f}%")
    ram = node.get("ram")
    if isinstance(ram, (int, float)) and ram >= _NODE_RAM_ALERT:
        score += 2 + (ram - _NODE_RAM_ALERT) / 20
        reasons.append(f"ram {ram:.1f}%")
    baseline = node.get("baseline") if isinstance(node.get("baseline"), dict) else {}
    for key, label, multiplier in (("net", "net", _NET_SPIKE_MULTIPLIER), ("io", "io", _IO_SPIKE_MULTIPLIER)):
        current = node.get(key)
        base = baseline.get(key) if isinstance(baseline.get(key), dict) else {}
        base_max = base.get("max")
        if isinstance(current, (int, float)) and isinstance(base_max, (int, float)) and base_max > 0:
            if current > base_max * multiplier:
                score += 1.5
                reasons.append(f"{label} {current:.2f} > {multiplier:.1f}x baseline")
    pressure = node.get("pressure_flags") if isinstance(node.get("pressure_flags"), list) else []
    if pressure:
        score += 2
        reasons.append("pressure flags")
    return score, reasons


def _node_attention_entries(node_context: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for node in node_context:
        if not isinstance(node, dict):
            continue
        name = node.get("node")
        if not isinstance(name, str) or not name:
            continue
        score, reasons = _node_attention_score(node)
        if score > 0:
            entries.append(
                {
                    "kind": "node",
                    "target": name,
                    "score": round(score, 2),
                    "reasons": reasons,
                }
            )
    return entries


def _pvc_attention_entries(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for item in _pvc_pressure_entries(metrics):
        if not isinstance(item, dict):
            continue
        used = float(item.get("used_percent") or 0)
        entries.append(
            {
                "kind": "pvc",
                "target": f"{item.get('namespace')}/{item.get('pvc')}",
                "score": round(1 + (used - _PVC_PRESSURE_THRESHOLD) / 10, 2),
                "reasons": [f"usage {used:.1f}%"],
            }
        )
    return entries


def _pod_attention_entries(pod_issues: dict[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    pending = pod_issues.get("pending_over_15m") or 0
    if pending:
        entries.append(
            {
                "kind": "pods",
                "target": "pending",
                "score": float(pending),
                "reasons": [f"{int(pending)} pending >15m"],
            }
        )
    return entries


def _workload_attention_entries(workloads_health: dict[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for item in _workload_not_ready_items(workloads_health)[:5]:
        entries.append(
            {
                "kind": "workload",
                "target": f"{item.get('namespace')}/{item.get('name')}",
                "score": 2.0,
                "reasons": [f"{item.get('ready')}/{item.get('desired')} ready"],
            }
        )
    return entries


def _build_attention_ranked(
    metrics: dict[str, Any],
    node_context: list[dict[str, Any]],
    pod_issues: dict[str, Any],
    workloads_health: dict[str, Any],
) -> list[dict[str, Any]]:
    entries = (
        _node_attention_entries(node_context)
        + _pvc_attention_entries(metrics)
        + _pod_attention_entries(pod_issues)
        + _workload_attention_entries(workloads_health)
    )
    entries.sort(key=lambda item: (-(item.get("score") or 0), item.get("kind") or "", item.get("target") or ""))
    return entries[:5]


def collect_cluster_state() -> tuple[dict[str, Any], ClusterStateSummary]:
    errors: list[str] = []
    collected_at = datetime.now(timezone.utc)

    nodes, node_details, node_summary = _fetch_nodes(errors)
    kustomizations = _fetch_flux(errors)
    workloads, namespace_pods, namespace_nodes, node_pods, pod_issues = _fetch_pods(errors)
    jobs = _fetch_jobs(errors)
    longhorn = _fetch_longhorn(errors)
    workload_health = _fetch_workload_health(errors)
    events = _fetch_events(errors)

    metrics = _summarize_metrics(errors)
    metrics["node_pods_top"] = _node_pods_top(node_pods)
    metrics["node_load"] = _node_usage_profile(
        metrics.get("node_usage", {}),
        node_details,
        node_pods,
    )
    metrics["node_load_summary"] = _node_load_summary(metrics.get("node_load", []))
    metrics["node_load_by_hardware"] = _node_usage_by_hardware(metrics.get("node_load", []), node_details)
    metrics["namespace_top"] = {
        "cpu": _vector_to_named(metrics.get("namespace_cpu_top", []), "namespace", "namespace"),
        "mem": _vector_to_named(metrics.get("namespace_mem_top", []), "namespace", "namespace"),
        "net": _vector_to_named(metrics.get("namespace_net_top", []), "namespace", "namespace"),
        "io": _vector_to_named(metrics.get("namespace_io_top", []), "namespace", "namespace"),
        "restarts": _vector_to_named(metrics.get("restart_namespace_top", []), "namespace", "namespace"),
    }

    hardware_groups = _hardware_groups(node_details)
    pressure_summary = _pressure_summary(node_summary)

    anomalies = _build_anomalies(metrics, node_summary, workload_health, kustomizations, events)
    namespace_context = _namespace_context(
        namespace_pods,
        namespace_nodes,
        metrics.get("namespace_capacity", []),
        metrics.get("namespace_baseline_map", {}),
    )
    node_workloads = _node_workload_map(workloads)
    node_context = _node_context(
        node_details,
        metrics.get("node_load", []),
        metrics.get("node_baseline_map", {}),
        node_workloads,
    )
    signals = _build_signals(
        SignalContext(
            metrics=metrics,
            node_context=node_context,
            namespace_context=namespace_context,
            workloads_health=workload_health,
            pod_issues=pod_issues,
            kustomizations=kustomizations,
        )
    )
    profiles = _build_profiles(node_context, namespace_context, node_pods, workloads, node_workloads)
    summary = {
        "generated_at": collected_at.isoformat(),
        "windows": metrics.get("windows", {}),
        "baseline_window": _BASELINE_WINDOW,
        "inventory": {
            **(node_summary or {}),
            "hardware_groups": hardware_groups,
        },
        "counts": {
            "nodes_total": metrics.get("nodes_total"),
            "nodes_ready": metrics.get("nodes_ready"),
            "pods_running": metrics.get("pods_running"),
            "pods_pending": metrics.get("pods_pending"),
            "pods_failed": metrics.get("pods_failed"),
            "pods_succeeded": metrics.get("pods_succeeded"),
        },
        "pressure_summary": pressure_summary,
        "trend_summary": metrics.get("trend_summary"),
        "trend_requests": metrics.get("namespace_request_trends"),
        "time_series": metrics.get("cluster_trends"),
        "node_condition_trends": metrics.get("node_condition_trends"),
        "pod_waiting_trends": metrics.get("pod_waiting_trends"),
        "pod_terminated_trends": metrics.get("pod_terminated_trends"),
        "pod_reason_totals": metrics.get("pod_reason_totals"),
        "pod_issue_summary": _pod_issue_summary(pod_issues, metrics),
        "offenders": _build_offenders(metrics),
        "alerts": metrics.get("alerts", {}),
        "top": {
            "namespace_cpu": (metrics.get("namespace_totals", {}) or {}).get("cpu", [])[:5],
            "namespace_mem": (metrics.get("namespace_totals", {}) or {}).get("mem", [])[:5],
            "namespace_pods": namespace_pods[:5],
            "node_pods": metrics.get("node_pods_top", []),
            "node_load": metrics.get("node_load_summary", {}).get("top", []),
            "node_hottest": metrics.get("hottest_nodes", {}),
            "postgres": metrics.get("postgres_connections", {}),
            "pvc_usage": _pvc_top(metrics.get("pvc_usage_top", [])),
            "workload_not_ready": _workload_not_ready_items(workload_health)[:5],
            "pod_restarts": _pod_restarts_top(metrics),
        },
        "relationships": {
            "namespace_nodes": _namespace_nodes_top(namespace_context, 5),
            "node_namespaces": metrics.get("node_pods_top", []),
            "workload_nodes": _workload_nodes_top(workloads, 5),
        },
        "topology": {
            "nodes": _node_workloads_top(node_workloads),
            "workloads": _workload_index(workloads),
            "namespaces": _namespace_nodes_top(namespace_context, 12),
        },
        "baseline_deltas": {
            "nodes": {
                "cpu": _delta_top(node_context, "cpu"),
                "ram": _delta_top(node_context, "ram"),
                "net": _delta_top(node_context, "net"),
                "io": _delta_top(node_context, "io"),
                "disk": _delta_top(node_context, "disk"),
            },
            "namespaces": {
                "cpu": _delta_top(namespace_context, "cpu"),
                "mem": _delta_top(namespace_context, "mem"),
            },
        },
        "attention_ranked": _build_attention_ranked(metrics, node_context, pod_issues, workload_health),
        "signals": signals,
        "profiles": profiles,
        "anomalies": anomalies,
        "health_bullets": _health_bullets(metrics, node_summary, workload_health, anomalies),
        "events": _events_summary(events),
        "lexicon": _build_lexicon(),
        "cross_stats": _build_cross_stats(metrics, node_context, namespace_context, workloads),
        "unknowns": errors,
    }

    snapshot = {
        "collected_at": collected_at.isoformat(),
        "snapshot_version": "v2",
        "summary": summary,
        "context": {
            "nodes": node_context,
            "namespaces": namespace_context,
        },
        "nodes": nodes,
        "nodes_summary": node_summary,
        "nodes_detail": node_details,
        "flux": kustomizations,
        "workloads": workloads,
        "namespace_pods": namespace_pods,
        "namespace_nodes": namespace_nodes,
        "node_pods": node_pods,
        "pod_issues": pod_issues,
        "jobs": jobs,
        "longhorn": longhorn,
        "workloads_health": workload_health,
        "events": events,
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

__all__ = [name for name in globals() if not name.startswith("__")]
