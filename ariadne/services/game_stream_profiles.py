from __future__ import annotations

import re
from typing import Any

from ..settings import settings


_SLUG_RE = re.compile(r"[^a-z0-9_-]+")


def _slug(value: str, fallback: str) -> str:
    normalized = _SLUG_RE.sub("-", value.strip().lower()).strip("-")
    return normalized[:64] or fallback


def _group_values(groups: list[str]) -> set[str]:
    values: set[str] = set()
    for group in groups:
        stripped = group.strip()
        if not stripped:
            continue
        values.add(stripped)
        values.add(stripped.lstrip("/"))
    return values


class GameStreamProfileService:
    """Map Keycloak users and groups into Wolf profile policy."""

    def profile_for(self, username: str, groups: list[str]) -> dict[str, Any]:
        clean_username = _slug(username, "user")
        group_values = _group_values(groups)
        user_group = settings.game_stream_user_group
        admin_group = settings.game_stream_admin_group
        prefix = settings.game_stream_profile_group_prefix
        allowed = user_group in group_values or admin_group in group_values

        profile_group = ""
        profile_id = f"user-{clean_username}"
        for group in sorted(group_values):
            if not group.startswith(prefix):
                continue
            suffix = group[len(prefix) :]
            if not suffix:
                continue
            profile_group = group
            profile_id = _slug(suffix, profile_id)
            allowed = True
            break

        return {
            "username": username,
            "allowed": allowed,
            "profile_id": profile_id,
            "profile_group": profile_group,
            "user_group": user_group,
            "admin_group": admin_group,
            "profile_group_prefix": prefix,
        }


game_stream_profiles = GameStreamProfileService()
