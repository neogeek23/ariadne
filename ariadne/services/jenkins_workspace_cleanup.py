from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from ..k8s.client import delete_json, get_json
from ..settings import settings
from ..utils.logging import get_logger


logger = get_logger(__name__)


@dataclass(frozen=True)
class JenkinsWorkspaceCleanupSummary:
    """Summarize one Jenkins workspace-storage cleanup pass.

    Inputs: Kubernetes PV/PVC/Longhorn objects fetched from the API server.
    Outputs: deterministic counters for operator logs and metrics.
    """

    pvs_deleted: int
    pvcs_deleted: int
    volumes_deleted: int
    skipped: int
    failures: int


def _parse_timestamp(raw: str) -> datetime | None:
    """Parse Kubernetes RFC3339 timestamps into timezone-aware datetimes."""

    normalized = raw.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        return None


def _is_old_enough(metadata: dict[str, Any]) -> bool:
    """Return true when an object age exceeds the configured cleanup threshold."""

    raw = metadata.get("creationTimestamp")
    if not isinstance(raw, str) or not raw:
        return True
    created_at = _parse_timestamp(raw)
    if created_at is None:
        return True
    min_age = timedelta(hours=settings.jenkins_workspace_cleanup_min_age_hours)
    return datetime.now(timezone.utc) - created_at >= min_age


def _active_workspace_claims() -> set[str]:
    """Collect currently referenced Jenkins workspace PVC names from pods."""

    namespace = settings.jenkins_workspace_namespace
    prefix = settings.jenkins_workspace_pvc_prefix
    payload = get_json(f"/api/v1/namespaces/{namespace}/pods")
    items = payload.get("items") if isinstance(payload.get("items"), list) else []
    active: set[str] = set()
    for pod in items:
        if not isinstance(pod, dict):
            continue
        spec = pod.get("spec") if isinstance(pod.get("spec"), dict) else {}
        volumes = spec.get("volumes") if isinstance(spec.get("volumes"), list) else []
        for volume in volumes:
            if not isinstance(volume, dict):
                continue
            claim = volume.get("persistentVolumeClaim")
            if not isinstance(claim, dict):
                continue
            claim_name = claim.get("claimName")
            if isinstance(claim_name, str) and claim_name.startswith(prefix):
                active.add(claim_name)
    return active


def _workspace_pv_candidates(active_claims: set[str]) -> tuple[list[dict[str, Any]], set[str]]:
    """Find releasable Jenkins workspace PVs and keep a set of all PV names."""

    namespace = settings.jenkins_workspace_namespace
    prefix = settings.jenkins_workspace_pvc_prefix
    payload = get_json("/api/v1/persistentvolumes")
    items = payload.get("items") if isinstance(payload.get("items"), list) else []
    candidates: list[dict[str, Any]] = []
    all_pv_names: set[str] = set()

    for pv in items:
        if not isinstance(pv, dict):
            continue
        metadata = pv.get("metadata") if isinstance(pv.get("metadata"), dict) else {}
        status = pv.get("status") if isinstance(pv.get("status"), dict) else {}
        spec = pv.get("spec") if isinstance(pv.get("spec"), dict) else {}
        name = metadata.get("name")
        if isinstance(name, str) and name:
            all_pv_names.add(name)

        claim_ref = spec.get("claimRef") if isinstance(spec.get("claimRef"), dict) else {}
        claim_namespace = claim_ref.get("namespace")
        claim_name = claim_ref.get("name")
        phase = status.get("phase")
        if claim_namespace != namespace:
            continue
        if not isinstance(claim_name, str) or not claim_name.startswith(prefix):
            continue
        if claim_name in active_claims:
            continue
        if phase not in {"Released", "Failed"}:
            continue
        if not _is_old_enough(metadata):
            continue
        candidates.append(pv)
    return candidates, all_pv_names


def _workspace_pvc_candidates(active_claims: set[str]) -> list[dict[str, Any]]:
    """Find stale Jenkins workspace PVCs that are not actively referenced."""

    namespace = settings.jenkins_workspace_namespace
    prefix = settings.jenkins_workspace_pvc_prefix
    payload = get_json(f"/api/v1/namespaces/{namespace}/persistentvolumeclaims")
    items = payload.get("items") if isinstance(payload.get("items"), list) else []
    candidates: list[dict[str, Any]] = []

    for pvc in items:
        if not isinstance(pvc, dict):
            continue
        metadata = pvc.get("metadata") if isinstance(pvc.get("metadata"), dict) else {}
        status = pvc.get("status") if isinstance(pvc.get("status"), dict) else {}
        claim_name = metadata.get("name")
        phase = status.get("phase")
        if not isinstance(claim_name, str) or not claim_name.startswith(prefix):
            continue
        if claim_name in active_claims:
            continue
        if phase == "Bound":
            continue
        if not _is_old_enough(metadata):
            continue
        candidates.append(pvc)
    return candidates


def _delete_stale_pvcs(stale_pvcs: list[dict[str, Any]], namespace: str) -> tuple[int, int, int]:
    """Delete stale workspace PVCs and return deleted/skipped/failure counters."""

    deleted = 0
    skipped = 0
    failures = 0
    for pvc in stale_pvcs:
        metadata = pvc.get("metadata") if isinstance(pvc.get("metadata"), dict) else {}
        claim_name = metadata.get("name")
        if not isinstance(claim_name, str) or not claim_name:
            skipped += 1
            continue
        try:
            delete_json(f"/api/v1/namespaces/{namespace}/persistentvolumeclaims/{claim_name}")
            deleted += 1
        except Exception as exc:
            failures += 1
            logger.info(
                "jenkins workspace pvc delete failed",
                extra={"event": "jenkins_workspace_cleanup", "claim": claim_name, "detail": str(exc)},
            )
    return deleted, skipped, failures


def _delete_stale_pvs(stale_pvs: list[dict[str, Any]]) -> tuple[int, int, int, set[str]]:
    """Delete stale workspace PVs and return counters plus removed PV names."""

    deleted = 0
    skipped = 0
    failures = 0
    removed_pv_names: set[str] = set()
    for pv in stale_pvs:
        metadata = pv.get("metadata") if isinstance(pv.get("metadata"), dict) else {}
        pv_name = metadata.get("name")
        if not isinstance(pv_name, str) or not pv_name:
            skipped += 1
            continue
        try:
            delete_json(f"/api/v1/persistentvolumes/{pv_name}")
            removed_pv_names.add(pv_name)
            deleted += 1
        except Exception as exc:
            failures += 1
            logger.info(
                "jenkins workspace pv delete failed",
                extra={"event": "jenkins_workspace_cleanup", "pv": pv_name, "detail": str(exc)},
            )
    return deleted, skipped, failures, removed_pv_names


def _volume_should_delete(
    metadata: dict[str, Any],
    removed_pv_names: set[str],
    all_pv_names: set[str],
    prefix: str,
) -> bool:
    """Return true when a Longhorn volume belongs to stale Jenkins workspace storage."""

    name = metadata.get("name")
    if not isinstance(name, str) or not name:
        return False
    if name in removed_pv_names:
        return True
    labels = metadata.get("labels") if isinstance(metadata.get("labels"), dict) else {}
    pvc_name = labels.get("kubernetes.io/created-for/pvc/name")
    return isinstance(pvc_name, str) and pvc_name.startswith(prefix) and name not in all_pv_names


def _delete_stale_longhorn_volumes(
    removed_pv_names: set[str],
    all_pv_names: set[str],
    prefix: str,
) -> tuple[int, int, int]:
    """Delete stale Longhorn volumes tied to Jenkins workspace PVCs."""

    deleted = 0
    skipped = 0
    failures = 0
    payload = get_json("/apis/longhorn.io/v1beta2/namespaces/longhorn-system/volumes")
    items = payload.get("items") if isinstance(payload.get("items"), list) else []
    for volume in items:
        if not isinstance(volume, dict):
            continue
        metadata = volume.get("metadata") if isinstance(volume.get("metadata"), dict) else {}
        name = metadata.get("name")
        if not isinstance(name, str) or not name:
            skipped += 1
            continue
        if not _volume_should_delete(metadata, removed_pv_names, all_pv_names, prefix):
            continue
        if not _is_old_enough(metadata):
            continue
        try:
            delete_json(f"/apis/longhorn.io/v1beta2/namespaces/longhorn-system/volumes/{name}")
            deleted += 1
        except Exception as exc:
            failures += 1
            logger.info(
                "jenkins workspace longhorn volume delete failed",
                extra={"event": "jenkins_workspace_cleanup", "volume": name, "detail": str(exc)},
            )
    return deleted, skipped, failures


def cleanup_jenkins_workspace_storage() -> JenkinsWorkspaceCleanupSummary:
    """Delete stale Jenkins workspace PVC/PV artifacts and orphan Longhorn volumes."""

    namespace = settings.jenkins_workspace_namespace
    prefix = settings.jenkins_workspace_pvc_prefix
    active_claims = _active_workspace_claims()
    stale_pvs, all_pv_names = _workspace_pv_candidates(active_claims)
    stale_pvcs = _workspace_pvc_candidates(active_claims)
    pvcs_deleted, pvc_skipped, pvc_failures = _delete_stale_pvcs(stale_pvcs, namespace)
    pvs_deleted, pv_skipped, pv_failures, removed_pv_names = _delete_stale_pvs(stale_pvs)
    volumes_deleted, volume_skipped, volume_failures = _delete_stale_longhorn_volumes(
        removed_pv_names, all_pv_names, prefix
    )
    skipped = pvc_skipped + pv_skipped + volume_skipped
    failures = pvc_failures + pv_failures + volume_failures

    return JenkinsWorkspaceCleanupSummary(
        pvs_deleted=pvs_deleted,
        pvcs_deleted=pvcs_deleted,
        volumes_deleted=volumes_deleted,
        skipped=skipped,
        failures=failures,
    )
