from __future__ import annotations
from .common import *

def _node_capacity(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    output: dict[str, str] = {}
    for key in _CAPACITY_KEYS:
        value = raw.get(key)
        if isinstance(value, (str, int, float)) and value != "":
            output[key] = str(value)
    return output


def _node_pressure_conditions(conditions: Any) -> dict[str, bool]:
    if not isinstance(conditions, list):
        return {}
    pressure: dict[str, bool] = {}
    for condition in conditions:
        if not isinstance(condition, dict):
            continue
        cond_type = condition.get("type")
        if cond_type in _PRESSURE_TYPES:
            pressure[cond_type] = condition.get("status") == "True"
    return pressure


def _node_roles(labels: dict[str, Any]) -> list[str]:
    roles: list[str] = []
    for key in labels.keys():
        if key.startswith("node-role.kubernetes.io/"):
            role = key.split("/", 1)[-1]
            if role:
                roles.append(role)
    return sorted(set(roles))


def _node_is_worker(labels: dict[str, Any]) -> bool:
    if "node-role.kubernetes.io/control-plane" in labels:
        return False
    if "node-role.kubernetes.io/master" in labels:
        return False
    if "node-role.kubernetes.io/worker" in labels:
        return True
    return True


def _hardware_hint(labels: dict[str, Any], node_info: dict[str, Any]) -> str:
    result = "unknown"
    if str(labels.get("jetson") or "").lower() == "true":
        result = "jetson"
    else:
        hardware = (labels.get("hardware") or "").strip().lower()
        if hardware:
            result = hardware
        else:
            kernel = str(node_info.get("kernelVersion") or "").lower()
            os_image = str(node_info.get("osImage") or "").lower()
            if "tegra" in kernel or "jetson" in os_image:
                result = "jetson"
            elif "raspi" in kernel or "bcm2711" in kernel:
                result = "rpi"
            else:
                arch = str(node_info.get("architecture") or "").lower()
                if arch == "amd64":
                    result = "amd64"
                elif arch == "arm64":
                    result = "arm64-unknown"
    return result


def _condition_status(conditions: Any, cond_type: str) -> tuple[bool | None, str, str]:
    if not isinstance(conditions, list):
        return None, "", ""
    for condition in conditions:
        if not isinstance(condition, dict):
            continue
        if condition.get("type") != cond_type:
            continue
        status = condition.get("status")
        if status == "True":
            return True, condition.get("reason") or "", condition.get("message") or ""
        if status == "False":
            return False, condition.get("reason") or "", condition.get("message") or ""
        return None, condition.get("reason") or "", condition.get("message") or ""
    return None, "", ""



__all__ = [name for name in globals() if not name.startswith("__")]
