from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..db.storage import Storage
from ..k8s.client import get_json
from ..metrics.metrics import set_cluster_state_metrics
from ..settings import settings
from ..utils.logging import get_logger
from .cluster_state_attention import *
from .cluster_state_contract import *
from .cluster_state_fetchers import *
from .cluster_state_flux_events import *
from .cluster_state_health import *
from .cluster_state_metric_collectors import *
from .cluster_state_nodes import *
from .cluster_state_pods import *
from .cluster_state_profiles import *
from .cluster_state_relationships import *
from .cluster_state_signals import *
from .cluster_state_vm_client import *
from .cluster_state_vm_trends import *
from .cluster_state_vm_usage import *
from .cluster_state_workloads import *


logger = get_logger(__name__)

def collect_cluster_state() -> tuple[dict[str, Any], ClusterStateSummary]:
    """Collect Kubernetes, Flux, Longhorn, and metric context into one snapshot."""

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
    """Collect cluster state, persist it, and prune old stored snapshots."""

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
