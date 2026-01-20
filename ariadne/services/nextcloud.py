from __future__ import annotations

from typing import Any

from ..k8s.jobs import JobSpawner
from ..k8s.manifests import load_cronjob_manifest
from ..settings import settings


class NextcloudService:
    def __init__(self) -> None:
        self._spawner = JobSpawner(
            settings.nextcloud_namespace,
            settings.nextcloud_mail_sync_cronjob,
            load_cronjob_manifest("nextcloud-mail-sync/cronjob.yaml"),
        )

    def sync_mail(self, username: str | None = None, wait: bool = True) -> dict[str, Any]:
        if not settings.nextcloud_namespace or not settings.nextcloud_mail_sync_cronjob:
            raise RuntimeError("nextcloud mail sync not configured")

        env_overrides = None
        label_suffix = "all"
        if username:
            cleaned = (username or "").strip()
            if not cleaned:
                raise RuntimeError("missing username")
            env_overrides = [{"name": "ONLY_USERNAME", "value": cleaned}]
            label_suffix = cleaned

        ttl = settings.nextcloud_mail_sync_job_ttl_sec
        if wait:
            return self._spawner.trigger_and_wait(
                label_suffix,
                env_overrides,
                settings.nextcloud_mail_sync_wait_timeout_sec,
                job_ttl_seconds=ttl,
            )
        return self._spawner.trigger(label_suffix, env_overrides, job_ttl_seconds=ttl)


nextcloud = NextcloudService()
