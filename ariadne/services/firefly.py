from __future__ import annotations

from typing import Any

from ..k8s.jobs import JobSpawner
from ..k8s.manifests import load_cronjob_manifest
from ..settings import settings


class FireflyService:
    def __init__(self) -> None:
        self._spawner = JobSpawner(
            settings.firefly_namespace,
            settings.firefly_user_sync_cronjob,
            load_cronjob_manifest("finance/firefly-user-sync-cronjob.yaml"),
        )

    def sync_user(self, email: str, password: str, wait: bool = True) -> dict[str, Any]:
        email = (email or "").strip()
        if not email:
            raise RuntimeError("missing email")
        if not password:
            raise RuntimeError("missing password")
        if not settings.firefly_namespace or not settings.firefly_user_sync_cronjob:
            raise RuntimeError("firefly sync not configured")

        env_overrides = [
            {"name": "FIREFLY_USER_EMAIL", "value": email},
            {"name": "FIREFLY_USER_PASSWORD", "value": password},
        ]

        label_suffix = email.split("@", 1)[0] if "@" in email else email
        if wait:
            return self._spawner.trigger_and_wait(
                label_suffix,
                env_overrides,
                settings.firefly_user_sync_wait_timeout_sec,
            )
        return self._spawner.trigger(label_suffix, env_overrides)


firefly = FireflyService()
