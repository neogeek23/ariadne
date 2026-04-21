"""Mail synchronization helpers for Nextcloud account management."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from ..settings import settings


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


def _resolve_mailu_email(username: str, user: dict[str, Any]) -> str:
    attrs = user.get("attributes")
    mailu_email = _extract_attr(attrs, "mailu_email")
    if mailu_email:
        return mailu_email
    email = user.get("email")
    if isinstance(email, str) and email.strip():
        email = email.strip()
        if email.lower().endswith(f"@{settings.mailu_domain.lower()}"):
            return email
    return f"{username}@{settings.mailu_domain}"


def _parse_mail_export(output: str) -> list[tuple[str, str]]:
    accounts: list[tuple[str, str]] = []
    account_id = ""
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        match = re.match(r"^Account\s+(\d+):", line, flags=re.IGNORECASE)
        if match:
            account_id = match.group(1)
            continue
        match = re.match(r"^-\s*E-?mail:\s*(\S+)", line, flags=re.IGNORECASE)
        if match and account_id:
            accounts.append((account_id, match.group(1)))
    return accounts


def display_name(user: dict[str, Any]) -> str:
    """Return a human display name from Keycloak first/last name fields."""

    first = user.get("firstName") if isinstance(user.get("firstName"), str) else ""
    last = user.get("lastName") if isinstance(user.get("lastName"), str) else ""
    first = first.strip()
    last = last.strip()
    if first and last:
        return f"{first} {last}"
    return last or first


@dataclass(frozen=True)
class NextcloudMailSyncSummary:
    processed: int
    created: int
    updated: int
    deleted: int
    skipped: int
    failures: int
    detail: str = ""


@dataclass
class MailSyncCounters:
    processed: int = 0
    created: int = 0
    updated: int = 0
    deleted: int = 0
    skipped: int = 0
    failures: int = 0
    last_error: str = ""

    def summary(self) -> NextcloudMailSyncSummary:
        return NextcloudMailSyncSummary(
            processed=self.processed,
            created=self.created,
            updated=self.updated,
            deleted=self.deleted,
            skipped=self.skipped,
            failures=self.failures,
            detail=self.last_error,
        )

    def status(self) -> str:
        return "ok" if self.failures == 0 else "error"

    def record_failure(self, detail: str) -> None:
        self.failures += 1
        if detail and not self.last_error:
            self.last_error = detail
