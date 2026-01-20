from __future__ import annotations

from typing import Any

from ..k8s.jobs import JobSpawner
from ..k8s.manifests import load_cronjob_manifest
from ..settings import settings


class CommsService:
    def __init__(self) -> None:
        self._guest_name_spawner = JobSpawner(
            settings.comms_namespace,
            settings.comms_guest_name_cronjob,
            load_cronjob_manifest("comms/guest-name-job.yaml"),
        )
        self._pin_invite_spawner = JobSpawner(
            settings.comms_namespace,
            settings.comms_pin_invite_cronjob,
            load_cronjob_manifest("comms/pin-othrys-job.yaml"),
        )
        self._reset_room_spawner = JobSpawner(
            settings.comms_namespace,
            settings.comms_reset_room_cronjob,
            load_cronjob_manifest("comms/reset-othrys-room-job.yaml"),
        )
        self._seed_room_spawner = JobSpawner(
            settings.comms_namespace,
            settings.comms_seed_room_cronjob,
            load_cronjob_manifest("comms/seed-othrys-room.yaml"),
        )

    def _trigger(self, spawner: JobSpawner, label_suffix: str, wait: bool) -> dict[str, Any]:
        if wait:
            return spawner.trigger_and_wait(label_suffix, None, settings.comms_job_wait_timeout_sec)
        return spawner.trigger(label_suffix, None)

    def run_guest_name_randomizer(self, wait: bool = True) -> dict[str, Any]:
        if not settings.comms_namespace or not settings.comms_guest_name_cronjob:
            raise RuntimeError("comms guest name job not configured")
        return self._trigger(self._guest_name_spawner, "guest-name", wait)

    def run_pin_invite(self, wait: bool = True) -> dict[str, Any]:
        if not settings.comms_namespace or not settings.comms_pin_invite_cronjob:
            raise RuntimeError("comms pin invite job not configured")
        return self._trigger(self._pin_invite_spawner, "pin-invite", wait)

    def run_reset_room(self, wait: bool = True) -> dict[str, Any]:
        if not settings.comms_namespace or not settings.comms_reset_room_cronjob:
            raise RuntimeError("comms reset room job not configured")
        return self._trigger(self._reset_room_spawner, "reset-room", wait)

    def run_seed_room(self, wait: bool = True) -> dict[str, Any]:
        if not settings.comms_namespace or not settings.comms_seed_room_cronjob:
            raise RuntimeError("comms seed room job not configured")
        return self._trigger(self._seed_room_spawner, "seed-room", wait)


comms = CommsService()
