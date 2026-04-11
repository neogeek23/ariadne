"""Shared types and helpers for Matrix comms services."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
import urllib.parse


@dataclass(frozen=True)
class CommsSummary:
    """Summarize a comms workflow.

    WHY: the API returns compact JSON status objects that callers and tests
    inspect directly.
    """

    processed: int
    renamed: int
    pruned: int
    skipped: int
    detail: str = ""


@dataclass(frozen=True)
class MasGuestResult:
    """Result for the MAS guest rename pass."""

    renamed: int
    skipped: int
    usernames: set[str]


@dataclass(frozen=True)
class SynapseGuestResult:
    """Result for the Synapse guest rename pass."""

    renamed: int
    pruned: int


@dataclass(frozen=True)
class DisplayNameTarget:
    """Describe where a display name update should land."""

    room_id: str
    user_id: str
    name: str
    in_room: bool


@dataclass(frozen=True)
class SynapseUserRef:
    """Reference to a Synapse user entry and its normalized localpart."""

    entry: dict[str, Any]
    user_id: str
    localpart: str


class CommsServiceBase:
    """Common client/settings plumbing shared by the comms helpers."""

    def __init__(self, client_factory: type[httpx.Client], settings: Any) -> None:
        self._client_factory = client_factory
        self._settings = settings

    def _client(self) -> httpx.Client:
        """Create an HTTP client with the configured timeout."""
        return self._client_factory(timeout=self._settings.comms_timeout_sec)

    def _admin_token(self, fallback: str) -> str:
        """Return the Synapse admin token, falling back to the user token."""
        token = getattr(self._settings, "comms_synapse_admin_token", "")
        return token if token else fallback

    def _resolve_alias(self, client: httpx.Client, token: str, alias: str) -> str:
        """Resolve a Matrix room alias to a room id."""
        resp = client.get(
            f"{self._settings.comms_synapse_base}/_matrix/client/v3/directory/room/{urllib.parse.quote(alias)}",
            headers=_auth(token),
        )
        resp.raise_for_status()
        return resp.json()["room_id"]

    def _room_members(self, client: httpx.Client, token: str, room_id: str) -> tuple[set[str], set[str]]:
        """Load joined members and display-name inventory for a room."""
        resp = client.get(
            f"{self._settings.comms_synapse_base}/_matrix/client/v3/rooms/{urllib.parse.quote(room_id)}/members",
            headers=_auth(token),
        )
        resp.raise_for_status()
        payload = resp.json()
        members: set[str] = set()
        existing: set[str] = set()
        for ev in payload.get("chunk", []) or []:
            user_id = ev.get("state_key")
            if isinstance(user_id, str) and user_id:
                members.add(user_id)
            display = (ev.get("content") or {}).get("displayname")
            if isinstance(display, str) and display:
                existing.add(display)
        return members, existing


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
