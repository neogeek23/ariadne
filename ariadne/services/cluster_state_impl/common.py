
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx

from ...db.storage import Storage
from ...k8s.client import get_json
from ...metrics.metrics import set_cluster_state_metrics
from ...settings import settings
from ...utils.logging import get_logger
from .inventory import *


logger = get_logger(__name__)

_VALUE_PAIR_LEN = 2
_RATE_WINDOW = "5m"
_RESTARTS_WINDOW = "1h"
_BASELINE_WINDOW = "24h"
_TREND_WINDOWS = ("1h", "6h", "24h")
_TREND_NODE_LIMIT = 30
_TREND_NAMESPACE_LIMIT = 20
_TREND_PVC_LIMIT = 10
_TREND_JOB_LIMIT = 10
_TREND_POD_LIMIT = 15
_NODE_DISK_ALERT = 80.0
_NODE_CPU_ALERT = 80.0
_NODE_RAM_ALERT = 80.0
_NET_SPIKE_MULTIPLIER = 2.0
_IO_SPIKE_MULTIPLIER = 2.0
_NODE_UNAME_LABEL = 'node_uname_info{nodename!=""}'
_WORKLOAD_LABEL_KEYS = (
    "app.kubernetes.io/name",
    "app",
    "k8s-app",
    "app.kubernetes.io/instance",
    "release",
)
_SYSTEM_NAMESPACES = {
    "kube-system",
    "kube-public",
    "kube-node-lease",
    "flux-system",
    "monitoring",
    "logging",
    "traefik",
    "cert-manager",
    "maintenance",
    "postgres",
    "vault",
}
_WORKLOAD_ALLOWED_NAMESPACES = {
    "maintenance",
}
_BASELINE_DELTA_WARN = 50.0
_BASELINE_DELTA_CRIT = 100.0
_SIGNAL_LIMIT = 15
_PROFILE_LIMIT = 6
_WORKLOAD_INDEX_LIMIT = 20
_NODE_WORKLOAD_LIMIT = 12
_NODE_WORKLOAD_TOP = 3
_EVENTS_SUMMARY_LIMIT = 5
_PVC_CRITICAL_THRESHOLD = 90.0
_CAPACITY_KEYS = {
    "cpu",
    "memory",
    "pods",
    "ephemeral-storage",
}
_PRESSURE_TYPES = {
    "MemoryPressure",
    "DiskPressure",
    "PIDPressure",
    "NetworkUnavailable",
}
_EVENTS_MAX = 20
_EVENT_WARNING = "Warning"
_PHASE_SEVERITY = {
    "Failed": 3,
    "Pending": 2,
    "Unknown": 1,
}
_PENDING_15M_HOURS = 0.25
_LOAD_TOP_COUNT = 5
_NAMESPACE_TOP_COUNT = 5
_PVC_PRESSURE_THRESHOLD = 80.0
_ALERT_TOP_LIMIT = 10
_POD_REASON_LIMIT = 10
_POD_REASON_TREND_LIMIT = 10
_NAMESPACE_ISSUE_LIMIT = 8
_CROSS_NODE_TOP = 3
_CROSS_NAMESPACE_TOP = 3
_CROSS_PVC_TOP = 3
_POD_TERMINATED_REASONS = {
    "oom_killed": "OOMKilled",
    "error": "Error",
}
_POD_WAITING_REASONS = {
    "crash_loop": "CrashLoopBackOff",
    "image_pull_backoff": "ImagePullBackOff",
    "err_image_pull": "ErrImagePull",
    "create_config_error": "CreateContainerConfigError",
}
_DELTA_TOP_LIMIT = 6
_REASON_TOP_LIMIT = 5


def _node_usage_by_hardware(node_load: list[dict[str, Any]], node_details: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not node_load or not node_details:
        return []
    hardware_by_node = _hardware_map(node_details)
    buckets: dict[str, dict[str, list[float]]] = {}
    for entry in node_load:
        if not isinstance(entry, dict):
            continue
        node = entry.get("node")
        if not isinstance(node, str) or not node:
            continue
        hardware = hardware_by_node.get(node, "unknown")
        _append_hardware_usage(buckets, str(hardware), entry)
    return _finalize_hardware_usage(buckets)


def _hardware_map(node_details: list[dict[str, Any]]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for node in node_details:
        if not isinstance(node, dict):
            continue
        name = node.get("name")
        if isinstance(name, str) and name:
            mapping[name] = str(node.get("hardware") or "unknown")
    return mapping


def _append_hardware_usage(buckets: dict[str, dict[str, list[float]]], hardware: str, entry: dict[str, Any]) -> None:
    bucket = buckets.setdefault(hardware, {"load_index": [], "cpu": [], "ram": [], "net": [], "io": []})
    for key in ("load_index", "cpu", "ram", "net", "io"):
        value = entry.get(key)
        if isinstance(value, (int, float)):
            bucket[key].append(float(value))


def _finalize_hardware_usage(buckets: dict[str, dict[str, list[float]]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for hardware, metrics in buckets.items():
        row: dict[str, Any] = {"hardware": hardware}
        for key, values in metrics.items():
            if values:
                row[key] = sum(values) / len(values)
        output.append(row)
    output.sort(key=lambda item: (-(item.get("load_index") or 0), item.get("hardware") or ""))
    return output


@dataclass(frozen=True)
class ClusterStateSummary:
    nodes_total: int | None
    nodes_ready: int | None
    pods_running: int | None
    kustomizations_not_ready: int | None
    errors: int


@dataclass(frozen=True)
class SignalContext:
    metrics: dict[str, Any]
    node_context: list[dict[str, Any]]
    namespace_context: list[dict[str, Any]]
    workloads_health: dict[str, Any]
    pod_issues: dict[str, Any]
    kustomizations: dict[str, Any]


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


def _hardware_groups(details: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[str]] = {}
    for node in details:
        if not isinstance(node, dict):
            continue
        name = node.get("name")
        if not isinstance(name, str) or not name:
            continue
        hardware = str(node.get("hardware") or "unknown")
        groups.setdefault(hardware, []).append(name)
    output: list[dict[str, Any]] = []
    for hardware, nodes in groups.items():
        nodes.sort()
        output.append({"hardware": hardware, "count": len(nodes), "nodes": nodes})
    output.sort(key=lambda item: (-(item.get("count") or 0), item.get("hardware") or ""))
    return output


def _pressure_summary(nodes_summary: dict[str, Any]) -> dict[str, Any]:
    pressure_nodes = nodes_summary.get("pressure_nodes") if isinstance(nodes_summary, dict) else {}
    summary: dict[str, Any] = {"by_type": {}, "total": 0}
    if isinstance(pressure_nodes, dict):
        for cond, names in pressure_nodes.items():
            count = len(names) if isinstance(names, list) else 0
            summary["by_type"][cond] = count
            summary["total"] += count
    unschedulable = nodes_summary.get("unschedulable_nodes") or []
    summary["unschedulable"] = len(unschedulable) if isinstance(unschedulable, list) else 0
    return summary


def _apply_node_summary(summary: dict[str, Any], node: dict[str, Any]) -> str:
    name = node.get("name") if isinstance(node, dict) else ""
    if not isinstance(name, str) or not name:
        return ""
    summary["total"] += 1
    ready = bool(node.get("ready"))
    if ready:
        summary["ready"] += 1
    if node.get("is_worker"):
        summary["workers"]["total"] += 1
        if ready:
            summary["workers"]["ready"] += 1
    hardware = node.get("hardware") or "unknown"
    arch = node.get("arch") or "unknown"
    summary["by_hardware"][hardware] = summary["by_hardware"].get(hardware, 0) + 1
    summary["by_arch"][arch] = summary["by_arch"].get(arch, 0) + 1
    for role in node.get("roles") or []:
        summary["by_role"][role] = summary["by_role"].get(role, 0) + 1
    _apply_pressure(summary, node, name)
    return name


def _apply_pressure(summary: dict[str, Any], node: dict[str, Any], name: str) -> None:
    pressure = node.get("pressure") or {}
    if not isinstance(pressure, dict):
        return
    for cond_type, active in pressure.items():
        if active and cond_type in summary["pressure_nodes"]:
            summary["pressure_nodes"][cond_type].append(name)


def _baseline_delta(current: Any, stats: dict[str, Any]) -> float | None:
    if not isinstance(current, (int, float)):
        return None
    avg = stats.get("avg")
    if not isinstance(avg, (int, float)) or avg == 0:
        return None
    return round(((float(current) - float(avg)) / float(avg)) * 100, 2)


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


def _pvc_pressure_entries(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    pvc_top = _pvc_top(metrics.get("pvc_usage_top") or [])
    return [
        entry
        for entry in pvc_top
        if isinstance(entry, dict)
        and isinstance(entry.get("used_percent"), (int, float))
        and float(entry.get("used_percent") or 0) >= _PVC_PRESSURE_THRESHOLD
    ]


def _pvc_top(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for item in entries:
        metric = item.get("metric") if isinstance(item.get("metric"), dict) else {}
        namespace = metric.get("namespace")
        pvc = metric.get("persistentvolumeclaim")
        if not isinstance(namespace, str) or not isinstance(pvc, str):
            continue
        output.append(
            {
                "namespace": namespace,
                "pvc": pvc,
                "used_percent": item.get("value"),
            }
        )
    output.sort(key=lambda item: (-(item.get("used_percent") or 0), item.get("namespace") or ""))
    return output


def _vector_to_named(entries: list[dict[str, Any]], label_key: str, name_key: str) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        metric = item.get("metric") if isinstance(item.get("metric"), dict) else {}
        value = item.get("value")
        label = metric.get(label_key) if isinstance(metric, dict) else None
        if not isinstance(label, str) or not label:
            continue
        output.append({name_key: label, "value": value, "metric": metric})
    output.sort(key=lambda item: (-(item.get("value") or 0), item.get(name_key) or ""))
    return output

__all__ = [name for name in globals() if not name.startswith("__")]
