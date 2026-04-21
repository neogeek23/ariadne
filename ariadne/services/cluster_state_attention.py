from __future__ import annotations

from typing import Any

from .cluster_state_anomalies import *
from .cluster_state_contract import *
from .cluster_state_health import *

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

__all__ = [name for name in globals() if (name.startswith("_") and not name.startswith("__")) or name in {"ClusterStateSummary", "SignalContext"}]
