"""Compatibility facade for cluster state collection."""

from __future__ import annotations

from .cluster_state_impl.common import *
from .cluster_state_impl.nodes import *
from .cluster_state_impl.k8s import *
from .cluster_state_impl.pods import *
from .cluster_state_impl.vm import *
from .cluster_state_impl.trends import *
from .cluster_state_impl.metrics import *
from .cluster_state_impl.metrics_extra import *
from .cluster_state_impl.context import *
from .cluster_state_impl.profiles import *
from .cluster_state_impl.analysis import *
from .cluster_state_impl.attention import collect_cluster_state as _collect_cluster_state_impl
from .cluster_state_impl import (
    analysis as _analysis,
    attention as _attention,
    common as _common,
    context as _context,
    k8s as _k8s,
    metrics as _metrics,
    metrics_extra as _metrics_extra,
    nodes as _nodes,
    pods as _pods,
    profiles as _profiles,
    trends as _trends,
    vm as _vm,
)


def _sync_impl() -> None:
    """Mirror monkeypatched hooks into the implementation modules."""
    for module in (_common, _nodes, _k8s, _pods, _vm, _trends, _metrics, _metrics_extra, _context, _profiles, _analysis, _attention):
        module.get_json = get_json
        module._vm_scalar = _vm_scalar
        module._vm_vector = _vm_vector


def collect_cluster_state() -> tuple[dict[str, Any], ClusterStateSummary]:
    """Collect the current cluster state snapshot and summary."""
    _sync_impl()
    return _collect_cluster_state_impl()


def run_cluster_state(storage: Storage) -> ClusterStateSummary:
    """Collect cluster state and persist it to storage."""
    _sync_impl()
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
