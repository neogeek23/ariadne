from __future__ import annotations

from contextlib import contextmanager
import logging
from typing import Any, Iterable

import psycopg
from psycopg_pool import ConnectionPool

from .schema import ARIADNE_ACCESS_REQUEST_ALTER, ARIADNE_TABLES_SQL

logger = logging.getLogger(__name__)


class Database:
    def __init__(self, dsn: str, pool_size: int = 5) -> None:
        if not dsn:
            raise RuntimeError("database URL is required")
        self._pool = ConnectionPool(conninfo=dsn, max_size=pool_size)

    @contextmanager
    def connection(self):
        with self._pool.connection() as conn:
            conn.row_factory = psycopg.rows.dict_row
            yield conn

    def ensure_schema(
        self,
        lock_timeout_sec: int = 5,
        statement_timeout_sec: int = 30,
        *,
        include_ariadne_tables: bool = True,
        include_access_requests: bool = True,
    ) -> None:
        with self.connection() as conn:
            try:
                conn.execute(f"SET lock_timeout = '{lock_timeout_sec}s'")
                conn.execute(f"SET statement_timeout = '{statement_timeout_sec}s'")
            except Exception:
                pass
            if include_ariadne_tables:
                for stmt in ARIADNE_TABLES_SQL:
                    try:
                        conn.execute(stmt)
                    except (psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled) as exc:
                        logger.warning("schema ensure skipped due to lock timeout: %s", exc)
                        return
            if include_access_requests:
                for stmt in ARIADNE_ACCESS_REQUEST_ALTER:
                    try:
                        conn.execute(stmt)
                    except psycopg.errors.UndefinedTable:
                        logger.info("access_requests table missing; skipping alter")
                        continue
                    except (psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled) as exc:
                        logger.warning("schema ensure skipped due to lock timeout: %s", exc)
                        return

    def fetchone(self, query: str, params: Iterable[Any] | None = None) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(query, params or ()).fetchone()
            return dict(row) if row else None

    def fetchall(self, query: str, params: Iterable[Any] | None = None) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(query, params or ()).fetchall()
            return [dict(row) for row in rows]

    def execute(self, query: str, params: Iterable[Any] | None = None) -> None:
        with self.connection() as conn:
            conn.execute(query, params or ())

    def close(self) -> None:
        self._pool.close()
