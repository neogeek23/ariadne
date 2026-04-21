from __future__ import annotations

from dataclasses import dataclass
from typing import Any

HTTP_OK = 200
HTTP_CREATED = 201
HTTP_ACCEPTED = 202
HTTP_NO_CONTENT = 204
HTTP_NOT_FOUND = 404
HTTP_CONFLICT = 409


@dataclass(frozen=True)
class CommsSummary:
    processed: int
    renamed: int
    pruned: int
    skipped: int
    detail: str = ""


@dataclass(frozen=True)
class MasGuestResult:
    renamed: int
    skipped: int
    usernames: set[str]


@dataclass(frozen=True)
class SynapseGuestResult:
    renamed: int
    pruned: int


@dataclass(frozen=True)
class DisplayNameTarget:
    room_id: str
    user_id: str
    name: str
    in_room: bool


@dataclass(frozen=True)
class SynapseUserRef:
    entry: dict[str, Any]
    user_id: str
    localpart: str


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _canon_user(user: str, server_name: str) -> str:
    user = (user or "").strip()
    if user.startswith("@") and ":" in user:
        return user
    user = user.lstrip("@")
    if ":" in user:
        return f"@{user}"
    return f"@{user}:{server_name}"


def _needs_rename_username(username: str) -> bool:
    return username.isdigit() or username.startswith("guest-")


def _needs_rename_display(display: str | None) -> bool:
    if not display:
        return True
    return display.isdigit() or display.startswith("guest-")
