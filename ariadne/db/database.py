from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterable

import psycopg
from psycopg_pool import ConnectionPool

from .schema import ARIADNE_ACCESS_REQUEST_ALTER, ARIADNE_TABLES_SQL


class Database:
    def __init__(self, dsn: str, pool_size: int = 5) -> None:
        if not dsn:
            raise RuntimeError("PORTAL_DATABASE_URL is required")
        self._pool = ConnectionPool(conninfo=dsn, max_size=pool_size)

    @contextmanager
    def connection(self):
        with self._pool.connection() as conn:
            conn.row_factory = psycopg.rows.dict_row
            yield conn

    def ensure_schema(self) -> None:
        with self.connection() as conn:
            for stmt in ARIADNE_TABLES_SQL:
                conn.execute(stmt)
            for stmt in ARIADNE_ACCESS_REQUEST_ALTER:
                conn.execute(stmt)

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
