from __future__ import annotations

from functools import lru_cache
from importlib import resources
from typing import Any

import yaml


@lru_cache(maxsize=64)
def load_cronjob_manifest(path: str) -> dict[str, Any]:
    resource = resources.files("ariadne.job_manifests").joinpath(path)
    if not resource.is_file():
        raise FileNotFoundError(f"manifest not found: {path}")
    payload = yaml.safe_load(resource.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("manifest payload is not a mapping")
    if payload.get("kind") != "CronJob":
        raise ValueError("manifest is not a CronJob")
    return payload
