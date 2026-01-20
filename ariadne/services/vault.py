from __future__ import annotations

from typing import Any

from ..k8s.jobs import JobSpawner
from ..k8s.manifests import load_cronjob_manifest
from ..settings import settings


class VaultService:
    def __init__(self) -> None:
        self._k8s_auth_spawner = JobSpawner(
            settings.vault_namespace,
            settings.vault_k8s_auth_cronjob,
            load_cronjob_manifest("vault/k8s-auth-config-cronjob.yaml"),
        )
        self._oidc_spawner = JobSpawner(
            settings.vault_namespace,
            settings.vault_oidc_cronjob,
            load_cronjob_manifest("vault/oidc-config-cronjob.yaml"),
        )

    def sync_k8s_auth(self, wait: bool = True) -> dict[str, Any]:
        if not settings.vault_namespace or not settings.vault_k8s_auth_cronjob:
            raise RuntimeError("vault k8s auth sync not configured")
        if wait:
            return self._k8s_auth_spawner.trigger_and_wait(
                "k8s-auth",
                None,
                settings.vault_job_wait_timeout_sec,
            )
        return self._k8s_auth_spawner.trigger("k8s-auth", None)

    def sync_oidc(self, wait: bool = True) -> dict[str, Any]:
        if not settings.vault_namespace or not settings.vault_oidc_cronjob:
            raise RuntimeError("vault oidc sync not configured")
        if wait:
            return self._oidc_spawner.trigger_and_wait(
                "oidc",
                None,
                settings.vault_job_wait_timeout_sec,
            )
        return self._oidc_spawner.trigger("oidc", None)


vault = VaultService()
