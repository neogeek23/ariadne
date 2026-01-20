from __future__ import annotations

import re
import time
from typing import Any

from .client import get_json, post_json
from ..utils.logging import get_logger


class JobSpawner:
    def __init__(self, namespace: str, cronjob_name: str, manifest: dict[str, Any] | None = None) -> None:
        self._namespace = namespace
        self._cronjob_name = cronjob_name
        self._manifest = manifest
        self._logger = get_logger(__name__)

    @staticmethod
    def _safe_name_fragment(value: str, max_len: int = 24) -> str:
        cleaned = re.sub(r"[^a-z0-9-]+", "-", (value or "").lower()).strip("-")
        if not cleaned:
            cleaned = "job"
        return cleaned[:max_len].rstrip("-") or "job"

    def _job_from_cronjob(
        self,
        cronjob: dict[str, Any],
        label_suffix: str,
        env_overrides: list[dict[str, str]] | None = None,
        job_ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        spec = cronjob.get("spec") if isinstance(cronjob.get("spec"), dict) else {}
        jt = spec.get("jobTemplate") if isinstance(spec.get("jobTemplate"), dict) else {}
        job_spec = jt.get("spec") if isinstance(jt.get("spec"), dict) else {}

        now = int(time.time())
        safe_label = self._safe_name_fragment(label_suffix)
        job_name = f"{self._cronjob_name}-{safe_label}-{now}"

        job: dict[str, Any] = {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {
                "name": job_name,
                "namespace": self._namespace,
                "labels": {
                    "app": self._cronjob_name,
                    "atlas.bstein.dev/trigger": "ariadne",
                    "atlas.bstein.dev/label": safe_label,
                },
            },
            "spec": job_spec,
        }

        if isinstance(job_ttl_seconds, int) and job_ttl_seconds > 0:
            job.setdefault("spec", {})
            job["spec"]["ttlSecondsAfterFinished"] = job_ttl_seconds

        tpl = job.get("spec", {}).get("template", {})
        pod_spec = tpl.get("spec") if isinstance(tpl.get("spec"), dict) else {}
        containers = pod_spec.get("containers") if isinstance(pod_spec.get("containers"), list) else []
        if containers and isinstance(containers[0], dict) and env_overrides:
            env = containers[0].get("env")
            if not isinstance(env, list):
                env = []
            env = [e for e in env if not (isinstance(e, dict) and e.get("name") in {item["name"] for item in env_overrides})]
            env.extend(env_overrides)
            containers[0]["env"] = env
            pod_spec["containers"] = containers
            tpl["spec"] = pod_spec
            job["spec"]["template"] = tpl

        return job

    def trigger(
        self,
        label_suffix: str,
        env_overrides: list[dict[str, str]] | None = None,
        job_ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        cronjob = self._manifest or get_json(
            f"/apis/batch/v1/namespaces/{self._namespace}/cronjobs/{self._cronjob_name}"
        )
        job_payload = self._job_from_cronjob(cronjob, label_suffix, env_overrides, job_ttl_seconds)
        created = post_json(f"/apis/batch/v1/namespaces/{self._namespace}/jobs", job_payload)
        job_name = (
            created.get("metadata", {}).get("name")
            if isinstance(created.get("metadata"), dict)
            else job_payload.get("metadata", {}).get("name")
        )
        if not isinstance(job_name, str) or not job_name:
            raise RuntimeError("job name missing")
        self._logger.info(
            "job triggered",
            extra={
                "event": "job_trigger",
                "namespace": self._namespace,
                "cronjob": self._cronjob_name,
                "job": job_name,
            },
        )
        return {"job": job_name, "status": "queued"}

    def wait_for_completion(self, job_name: str, timeout_sec: float) -> dict[str, Any]:
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            job = get_json(f"/apis/batch/v1/namespaces/{self._namespace}/jobs/{job_name}")
            status = job.get("status") if isinstance(job.get("status"), dict) else {}
            if int(status.get("succeeded") or 0) > 0:
                self._logger.info(
                    "job completed",
                    extra={
                        "event": "job_complete",
                        "namespace": self._namespace,
                        "cronjob": self._cronjob_name,
                        "job": job_name,
                        "status": "ok",
                    },
                )
                return {"job": job_name, "status": "ok"}
            if int(status.get("failed") or 0) > 0:
                self._logger.info(
                    "job completed",
                    extra={
                        "event": "job_complete",
                        "namespace": self._namespace,
                        "cronjob": self._cronjob_name,
                        "job": job_name,
                        "status": "error",
                    },
                )
                return {"job": job_name, "status": "error"}
            conditions = status.get("conditions") if isinstance(status.get("conditions"), list) else []
            for cond in conditions:
                if not isinstance(cond, dict):
                    continue
                if cond.get("type") == "Complete" and cond.get("status") == "True":
                    self._logger.info(
                        "job completed",
                        extra={
                            "event": "job_complete",
                            "namespace": self._namespace,
                            "cronjob": self._cronjob_name,
                            "job": job_name,
                            "status": "ok",
                        },
                    )
                    return {"job": job_name, "status": "ok"}
                if cond.get("type") == "Failed" and cond.get("status") == "True":
                    self._logger.info(
                        "job completed",
                        extra={
                            "event": "job_complete",
                            "namespace": self._namespace,
                            "cronjob": self._cronjob_name,
                            "job": job_name,
                            "status": "error",
                        },
                    )
                    return {"job": job_name, "status": "error"}
            time.sleep(2)
        self._logger.info(
            "job wait timeout",
            extra={
                "event": "job_timeout",
                "namespace": self._namespace,
                "cronjob": self._cronjob_name,
                "job": job_name,
            },
        )
        return {"job": job_name, "status": "running"}

    def trigger_and_wait(
        self,
        label_suffix: str,
        env_overrides: list[dict[str, str]] | None,
        timeout_sec: float,
        job_ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        created = self.trigger(label_suffix, env_overrides, job_ttl_seconds)
        job_name = created.get("job")
        if not isinstance(job_name, str) or not job_name:
            raise RuntimeError("job name missing")
        return self.wait_for_completion(job_name, timeout_sec)
