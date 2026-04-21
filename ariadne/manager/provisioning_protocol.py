from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
from typing import Any

MAILU_EMAIL_ATTR = "mailu_email"
MAILU_APP_PASSWORD_ATTR = "mailu_app_password"
MAILU_ENABLED_ATTR = "mailu_enabled"
WGER_PASSWORD_ATTR = "wger_password"
WGER_PASSWORD_UPDATED_ATTR = "wger_password_updated_at"
FIREFLY_PASSWORD_ATTR = "firefly_password"
FIREFLY_PASSWORD_UPDATED_ATTR = "firefly_password_updated_at"
VAULTWARDEN_GRANDFATHERED_FLAG = "vaultwarden_grandfathered"

_RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}
_RETRYABLE_TOKENS = (
    "timeout",
    "temporar",
    "rate limited",
    "mailbox not ready",
    "connection refused",
    "connection reset",
    "network is unreachable",
    "dns",
    "name resolution",
    "service unavailable",
    "bad gateway",
    "gateway timeout",
)


@dataclass(frozen=True)
class ProvisionOutcome:
    ok: bool
    status: str


@dataclass
class RequestContext:
    request_code: str
    username: str
    first_name: str
    last_name: str
    contact_email: str
    email_verified_at: datetime | None
    status: str
    initial_password: str | None
    revealed_at: datetime | None
    attempted_at: datetime | None
    approval_flags: list[str]
    user_id: str = ""
    mailu_email: str = ""


def _advisory_lock_id(request_code: str) -> int:
    digest = hashlib.sha256(request_code.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _extract_attr(attrs: Any, key: str) -> str:
    if not isinstance(attrs, dict):
        return ""
    raw = attrs.get(key)
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and item.strip():
                return item.strip()
        return ""
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return ""
