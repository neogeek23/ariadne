from __future__ import annotations

from typing import Any

from .cluster_state_contract import *

HealthRows = list[dict[str, Any]]


def _health_bullets(metrics: dict[str, Any], nodes_summary: dict[str, Any], workloads_health: dict[str, Any], anomalies: HealthRows) -> list[str]:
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

__all__ = [name for name in globals() if (name.startswith("_") and not name.startswith("__")) or name in {"ClusterStateSummary", "SignalContext"}]
