from __future__ import annotations

from typing import Any

from .cluster_state_anomalies import *
from .cluster_state_contract import *
from .cluster_state_flux_events import *
from .cluster_state_health import *
from .cluster_state_vm_client import *
from .cluster_state_vm_trends import *
from .cluster_state_vm_usage import *

def _collect_vm_core(metrics: dict[str, Any], errors: list[str]) -> None:
    try:
        metrics["nodes_total"] = _vm_scalar("count(kube_node_info)")
        metrics["nodes_ready"] = _vm_scalar(
            "count(kube_node_status_condition{condition=\"Ready\",status=\"true\"})"
        )
        metrics["capacity_cpu"] = _vm_scalar("sum(kube_node_status_capacity_cpu_cores)")
        metrics["allocatable_cpu"] = _vm_scalar("sum(kube_node_status_allocatable_cpu_cores)")
        metrics["capacity_mem_bytes"] = _vm_scalar("sum(kube_node_status_capacity_memory_bytes)")
        metrics["allocatable_mem_bytes"] = _vm_scalar("sum(kube_node_status_allocatable_memory_bytes)")
        metrics["capacity_pods"] = _vm_scalar("sum(kube_node_status_capacity_pods)")
        metrics["allocatable_pods"] = _vm_scalar("sum(kube_node_status_allocatable_pods)")
        metrics["pods_running"] = _vm_scalar("sum(kube_pod_status_phase{phase=\"Running\"})")
        metrics["pods_pending"] = _vm_scalar("sum(kube_pod_status_phase{phase=\"Pending\"})")
        metrics["pods_failed"] = _vm_scalar("sum(kube_pod_status_phase{phase=\"Failed\"})")
        metrics["pods_succeeded"] = _vm_scalar("sum(kube_pod_status_phase{phase=\"Succeeded\"})")
        metrics["top_restarts_1h"] = _vm_vector(
            f"topk(5, sum by (namespace,pod) (increase(kube_pod_container_status_restarts_total[{_RESTARTS_WINDOW}])))"
        )
        metrics["restart_namespace_top"] = _filter_namespace_vector(
            _vm_vector(
                f"topk(5, sum by (namespace) (increase(kube_pod_container_status_restarts_total[{_RESTARTS_WINDOW}])))"
            )
        )
        metrics["pod_cpu_top"] = _filter_namespace_vector(
            _vm_vector(
                f'topk(5, sum by (namespace,pod) (rate(container_cpu_usage_seconds_total{{namespace!=""}}[{_RATE_WINDOW}])))'
            )
        )
        metrics["pod_cpu_top_node"] = _filter_namespace_vector(
            _vm_vector(
                f'topk(5, sum by (node,namespace,pod) (rate(container_cpu_usage_seconds_total{{namespace!=""}}[{_RATE_WINDOW}]) * on (namespace,pod) group_left(node) kube_pod_info))'
            )
        )
        metrics["pod_mem_top"] = _filter_namespace_vector(
            _vm_vector(
                "topk(5, sum by (namespace,pod) (container_memory_working_set_bytes{namespace!=\"\"}))"
            )
        )
        metrics["pod_mem_top_node"] = _filter_namespace_vector(
            _vm_vector(
                "topk(5, sum by (node,namespace,pod) (container_memory_working_set_bytes{namespace!=\"\"} * on (namespace,pod) group_left(node) kube_pod_info))"
            )
        )
        metrics["job_failures_24h"] = _vm_vector(
            "topk(5, sum by (namespace,job_name) (increase(kube_job_status_failed[24h])))"
        )
    except Exception as exc:
        errors.append(f"vm: {exc}")


def _collect_node_metrics(metrics: dict[str, Any], errors: list[str]) -> None:
    metrics["postgres_connections"] = _postgres_connections(errors)
    metrics["hottest_nodes"] = _hottest_nodes(errors)
    metrics["node_usage"] = _node_usage(errors)
    metrics["node_usage_stats"] = {
        "cpu": _usage_stats(metrics.get("node_usage", {}).get("cpu", [])),
        "ram": _usage_stats(metrics.get("node_usage", {}).get("ram", [])),
        "net": _usage_stats(metrics.get("node_usage", {}).get("net", [])),
        "io": _usage_stats(metrics.get("node_usage", {}).get("io", [])),
        "disk": _usage_stats(metrics.get("node_usage", {}).get("disk", [])),
    }
    try:
        node_exprs = _node_usage_exprs()
        node_baseline_map: dict[str, dict[str, dict[str, float]]] = {}
        for key, expr in node_exprs.items():
            baseline = _vm_baseline_map(expr, "node", _BASELINE_WINDOW)
            metrics.setdefault("node_baseline", {})[key] = _baseline_map_to_list(baseline, "node")
            for name, stats in baseline.items():
                node_baseline_map.setdefault(name, {})[key] = stats
        metrics["node_baseline_map"] = node_baseline_map
    except Exception as exc:
        errors.append(f"baseline: {exc}")


def _collect_trend_metrics(metrics: dict[str, Any], errors: list[str]) -> None:
    try:
        metrics["node_trends"] = _build_metric_trends(
            _node_usage_exprs(),
            "node",
            "node",
            _TREND_WINDOWS,
            _TREND_NODE_LIMIT,
        )
        metrics["namespace_trends"] = _build_metric_trends(
            _namespace_usage_exprs(),
            "namespace",
            "namespace",
            _TREND_WINDOWS,
            _TREND_NAMESPACE_LIMIT,
        )
        metrics["namespace_request_trends"] = _build_metric_trends(
            _namespace_request_exprs(),
            "namespace",
            "namespace",
            _TREND_WINDOWS,
            _TREND_NAMESPACE_LIMIT,
        )
        metrics["restart_trends"] = {
            window: _restart_namespace_trend(window) for window in _TREND_WINDOWS
        }
        metrics["job_failure_trends"] = {
            window: _job_failure_trend(window) for window in _TREND_WINDOWS
        }
        metrics["pods_phase_trends"] = _pods_phase_trends()
        metrics["pvc_usage_trends"] = _pvc_usage_trends()
        metrics["pod_waiting_now"] = _pod_waiting_now()
        metrics["pod_waiting_trends"] = _pod_waiting_trends()
        metrics["pod_terminated_now"] = _pod_terminated_now()
        metrics["pod_terminated_trends"] = _pod_terminated_trends()
        metrics["cluster_trends"] = _cluster_trends()
        metrics["node_condition_trends"] = _node_condition_trends()
        metrics["pod_reason_totals"] = {
            "waiting": _pod_reason_totals(
                _POD_WAITING_REASONS,
                "kube_pod_container_status_waiting_reason",
            ),
            "terminated": _pod_reason_totals(
                _POD_TERMINATED_REASONS,
                "kube_pod_container_status_terminated_reason",
            ),
        }
    except Exception as exc:
        errors.append(f"trends: {exc}")


def _collect_issue_metrics(metrics: dict[str, Any], errors: list[str]) -> None:
    try:
        waiting_series = "kube_pod_container_status_waiting_reason"
        terminated_series = "kube_pod_container_status_terminated_reason"
        metrics["namespace_issue_top"] = {
            "crash_loop": _namespace_reason_entries(
                f'{waiting_series}{{reason="CrashLoopBackOff"}}',
                _NAMESPACE_ISSUE_LIMIT,
            ),
            "image_pull": _namespace_reason_entries(
                f'{waiting_series}{{reason="ImagePullBackOff"}}',
                _NAMESPACE_ISSUE_LIMIT,
            ),
            "err_image_pull": _namespace_reason_entries(
                f'{waiting_series}{{reason="ErrImagePull"}}',
                _NAMESPACE_ISSUE_LIMIT,
            ),
            "config_error": _namespace_reason_entries(
                f'{waiting_series}{{reason="CreateContainerConfigError"}}',
                _NAMESPACE_ISSUE_LIMIT,
            ),
            "oom_killed": _namespace_reason_entries(
                f'{terminated_series}{{reason="OOMKilled"}}',
                _NAMESPACE_ISSUE_LIMIT,
            ),
            "terminated_error": _namespace_reason_entries(
                f'{terminated_series}{{reason="Error"}}',
                _NAMESPACE_ISSUE_LIMIT,
            ),
        }
    except Exception as exc:
        errors.append(f"issues: {exc}")


def _collect_alert_metrics(metrics: dict[str, Any], errors: list[str]) -> None:
    try:
        vm_now = _vm_alerts_now()
        vm_trends = {window: _vm_alerts_trend(window) for window in _TREND_WINDOWS}
        alertmanager_alerts = _alertmanager_alerts(errors)
        metrics["alerts"] = {
            "vm": {
                "active": vm_now,
                "active_total": len(vm_now),
            },
            "alertmanager": _summarize_alerts(alertmanager_alerts) if alertmanager_alerts else {},
            "trends": vm_trends,
        }
    except Exception as exc:
        errors.append(f"alerts: {exc}")


def _collect_namespace_metrics(metrics: dict[str, Any], errors: list[str]) -> None:
    try:
        metrics["namespace_cpu_top"] = _filter_namespace_vector(
            _vm_vector(
                f'topk(5, sum by (namespace) (rate(container_cpu_usage_seconds_total{{namespace!=""}}[{_RATE_WINDOW}])))'
            )
        )
        metrics["namespace_mem_top"] = _filter_namespace_vector(
            _vm_vector(
                "topk(5, sum by (namespace) (container_memory_working_set_bytes{namespace!=\"\"}))"
            )
        )
        metrics["namespace_cpu_requests_top"] = _filter_namespace_vector(
            _vm_vector(
                "topk(5, sum by (namespace) (kube_pod_container_resource_requests_cpu_cores))"
            )
        )
        metrics["namespace_mem_requests_top"] = _filter_namespace_vector(
            _vm_vector(
                "topk(5, sum by (namespace) (kube_pod_container_resource_requests_memory_bytes))"
            )
        )
        metrics["namespace_net_top"] = _filter_namespace_vector(
            _vm_vector(
                f"topk(5, sum by (namespace) (rate(container_network_receive_bytes_total{{namespace!=\"\"}}[{_RATE_WINDOW}]) + rate(container_network_transmit_bytes_total{{namespace!=\"\"}}[{_RATE_WINDOW}])))"
            )
        )
        metrics["namespace_io_top"] = _filter_namespace_vector(
            _vm_vector(
                f"topk(5, sum by (namespace) (rate(container_fs_reads_bytes_total{{namespace!=\"\"}}[{_RATE_WINDOW}]) + rate(container_fs_writes_bytes_total{{namespace!=\"\"}}[{_RATE_WINDOW}])))"
            )
        )
        namespace_cpu_usage = _vm_namespace_totals(
            f'sum by (namespace) (rate(container_cpu_usage_seconds_total{{namespace!=""}}[{_RATE_WINDOW}]))'
        )
        namespace_cpu_requests = _vm_namespace_totals(
            "sum by (namespace) (kube_pod_container_resource_requests_cpu_cores)"
        )
        namespace_mem_usage = _vm_namespace_totals(
            'sum by (namespace) (container_memory_working_set_bytes{namespace!=""})'
        )
        namespace_mem_requests = _vm_namespace_totals(
            "sum by (namespace) (kube_pod_container_resource_requests_memory_bytes)"
        )
        metrics["namespace_capacity"] = _build_namespace_capacity(
            namespace_cpu_usage,
            namespace_cpu_requests,
            namespace_mem_usage,
            namespace_mem_requests,
        )
        metrics["namespace_totals"] = {
            "cpu": _namespace_totals_list(namespace_cpu_usage),
            "mem": _namespace_totals_list(namespace_mem_usage),
            "cpu_requests": _namespace_totals_list(namespace_cpu_requests),
            "mem_requests": _namespace_totals_list(namespace_mem_requests),
        }
    except Exception as exc:
        errors.append(f"namespace_usage: {exc}")
    try:
        namespace_exprs = _namespace_usage_exprs()
        namespace_baseline_map: dict[str, dict[str, dict[str, float]]] = {}
        for key, expr in namespace_exprs.items():
            baseline = _vm_baseline_map(expr, "namespace", _BASELINE_WINDOW)
            metrics.setdefault("namespace_baseline", {})[key] = _baseline_map_to_list(baseline, "namespace")
            for name, stats in baseline.items():
                namespace_baseline_map.setdefault(name, {})[key] = stats
        metrics["namespace_baseline_map"] = namespace_baseline_map
    except Exception as exc:
        errors.append(f"baseline: {exc}")
    metrics["namespace_capacity_summary"] = _namespace_capacity_summary(
        metrics.get("namespace_capacity", []),
    )


def _finalize_metrics(metrics: dict[str, Any]) -> None:
    metrics["units"] = {
        "cpu": "percent",
        "ram": "percent",
        "net": "bytes_per_sec",
        "io": "bytes_per_sec",
        "disk": "percent",
        "restarts": "count",
        "pod_cpu": "cores",
        "pod_mem": "bytes",
        "pod_cpu_top_node": "cores",
        "pod_mem_top_node": "bytes",
        "job_failures_24h": "count",
        "namespace_cpu": "cores",
        "namespace_mem": "bytes",
        "namespace_cpu_requests": "cores",
        "namespace_mem_requests": "bytes",
        "namespace_net": "bytes_per_sec",
        "namespace_io": "bytes_per_sec",
        "pvc_used_percent": "percent",
        "capacity_cpu": "cores",
        "allocatable_cpu": "cores",
        "capacity_mem_bytes": "bytes",
        "allocatable_mem_bytes": "bytes",
        "capacity_pods": "count",
        "allocatable_pods": "count",
    }
    metrics["windows"] = {
        "rates": _RATE_WINDOW,
        "restarts": _RESTARTS_WINDOW,
        "trend": _TREND_WINDOWS,
    }


def _summarize_metrics(errors: list[str]) -> dict[str, Any]:
    metrics: dict[str, Any] = {}
    _collect_vm_core(metrics, errors)
    _collect_node_metrics(metrics, errors)
    _collect_trend_metrics(metrics, errors)
    _collect_alert_metrics(metrics, errors)
    _collect_namespace_metrics(metrics, errors)
    _collect_issue_metrics(metrics, errors)
    metrics["pvc_usage_top"] = _pvc_usage(errors)
    metrics["trend_summary"] = _trend_summary(metrics)
    _finalize_metrics(metrics)
    return metrics


def _trend_summary(metrics: dict[str, Any]) -> dict[str, Any]:
    node_trends = metrics.get("node_trends", {}) if isinstance(metrics.get("node_trends"), dict) else {}
    namespace_trends = (
        metrics.get("namespace_trends", {}) if isinstance(metrics.get("namespace_trends"), dict) else {}
    )
    restarts = metrics.get("restart_trends", {}) if isinstance(metrics.get("restart_trends"), dict) else {}
    job_failures = (
        metrics.get("job_failure_trends", {}) if isinstance(metrics.get("job_failure_trends"), dict) else {}
    )
    summary: dict[str, Any] = {}
    for metric_key, target in (("cpu", "node_cpu"), ("ram", "node_ram")):
        metric_block = node_trends.get(metric_key, {}) if isinstance(node_trends.get(metric_key), dict) else {}
        summary[target] = {
            window: _limit_entries((metric_block.get(window) or {}).get("avg", []), 5)
            for window in _TREND_WINDOWS
        }
    for metric_key, target in (("cpu", "namespace_cpu"), ("mem", "namespace_mem")):
        metric_block = namespace_trends.get(metric_key, {}) if isinstance(namespace_trends.get(metric_key), dict) else {}
        summary[target] = {
            window: _limit_entries((metric_block.get(window) or {}).get("avg", []), 5)
            for window in _TREND_WINDOWS
        }
    summary["restarts"] = {window: _limit_entries(entries or [], 5) for window, entries in restarts.items()}
    summary["job_failures"] = {
        window: _limit_entries(entries or [], 5) for window, entries in job_failures.items()
    }
    return summary


def _build_offenders(metrics: dict[str, Any]) -> dict[str, Any]:
    offenders: dict[str, Any] = {}
    offenders["pod_restarts_1h"] = _pod_restarts_top(metrics)
    offenders["pod_waiting_now"] = metrics.get("pod_waiting_now") or {}
    offenders["pod_terminated_now"] = metrics.get("pod_terminated_now") or {}
    offenders["job_failures_24h"] = metrics.get("job_failures_24h") or []
    offenders["pvc_pressure"] = _pvc_pressure_entries(metrics)
    offenders["namespace_issues"] = metrics.get("namespace_issue_top") or {}
    return offenders


def _namespace_totals_list(totals: dict[str, float]) -> list[dict[str, Any]]:
    entries = [
        {"namespace": name, "value": value}
        for name, value in totals.items()
        if isinstance(name, str) and name
    ]
    entries.sort(key=lambda item: (-(item.get("value") or 0), item.get("namespace") or ""))
    return entries

__all__ = [name for name in globals() if (name.startswith("_") and not name.startswith("__")) or name in {"ClusterStateSummary", "SignalContext"}]
