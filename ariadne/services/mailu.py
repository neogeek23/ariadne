from __future__ import annotations

import time
from typing import Any

import httpx
import psycopg

from ..settings import settings


class MailuService:
    def __init__(self) -> None:
        self._db_config = {
            "host": settings.mailu_db_host,
            "port": settings.mailu_db_port,
            "dbname": settings.mailu_db_name,
            "user": settings.mailu_db_user,
            "password": settings.mailu_db_password,
        }

    def mailbox_exists(self, email: str) -> bool:
        email = (email or "").strip()
        if not email:
            return False
        try:
            with psycopg.connect(**self._db_config) as conn:
                with conn.cursor() as cur:
                    cur.execute('SELECT 1 FROM "user" WHERE email = %s LIMIT 1', (email,))
                    return cur.fetchone() is not None
        except Exception:
            return False

    def wait_for_mailbox(self, email: str, timeout_sec: float = 60.0) -> bool:
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            if self.mailbox_exists(email):
                return True
            time.sleep(2)
        return False

    def sync(self, reason: str, force: bool = False) -> None:
        if not settings.mailu_sync_url:
            return
        with httpx.Client(timeout=settings.mailu_sync_wait_timeout_sec) as client:
            resp = client.post(
                settings.mailu_sync_url,
                json={"ts": int(time.time()), "wait": True, "reason": reason, "force": force},
            )
            if resp.status_code != 200:
                raise RuntimeError(f"mailu sync failed status={resp.status_code}")

    @staticmethod
    def resolve_mailu_email(username: str, attributes: dict[str, Any] | None) -> str:
        attrs = attributes or {}
        raw = attrs.get("mailu_email") if isinstance(attrs, dict) else None
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, str) and item.strip():
                    return item.strip()
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
        return f"{username}@{settings.mailu_domain}"


mailu = MailuService()
