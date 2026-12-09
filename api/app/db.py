"""Sync psycopg 3 pool with small helpers. Handlers are sync `def` and run in the threadpool."""

import base64
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.config import get_settings

_pool: ConnectionPool | None = None
_lock = threading.Lock()


def get_pool() -> ConnectionPool:
    global _pool
    with _lock:
        if _pool is None:
            s = get_settings()
            if not s.database_url:
                raise RuntimeError("DATABASE_URL is not set")
            _pool = ConnectionPool(
                s.database_url,
                min_size=1,
                max_size=s.pool_max,
                open=True,
                kwargs={"row_factory": dict_row, "autocommit": False},
                timeout=15,
            )
        return _pool


def close_pool() -> None:
    global _pool
    with _lock:
        if _pool is not None:
            _pool.close()
            _pool = None


@contextmanager
def tx() -> Iterator[psycopg.Connection]:
    """One transaction; commits on success, rolls back on error."""
    with get_pool().connection() as conn:
        yield conn


def J(value: Any) -> Jsonb:
    return Jsonb(value)


def fetchall(sql: str, params: Any = None, conn: psycopg.Connection | None = None) -> list[dict]:
    if conn is not None:
        return conn.execute(sql, params).fetchall()
    with tx() as c:
        return c.execute(sql, params).fetchall()


def fetchone(sql: str, params: Any = None, conn: psycopg.Connection | None = None) -> dict | None:
    if conn is not None:
        return conn.execute(sql, params).fetchone()
    with tx() as c:
        return c.execute(sql, params).fetchone()


def execute(sql: str, params: Any = None, conn: psycopg.Connection | None = None) -> int:
    if conn is not None:
        return conn.execute(sql, params).rowcount
    with tx() as c:
        return c.execute(sql, params).rowcount


def ping() -> bool:
    return fetchone("SELECT 1 AS ok")["ok"] == 1


# ---- cursor pagination (created_at DESC, id DESC) ----


def encode_cursor(row: dict) -> str:
    return base64.urlsafe_b64encode(
        json.dumps([row["created_at"].isoformat(), str(row["id"])]).encode()
    ).decode()


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    from app.errors import ApiError

    try:
        ts, rid = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        return datetime.fromisoformat(ts), rid
    except Exception as exc:
        raise ApiError(400, "invalid_cursor", "Cursor is malformed") from exc


def list_page(
    select: str,
    where: list[str],
    params: list,
    limit: int,
    cursor: str | None,
    alias: str = "t",
    conn: psycopg.Connection | None = None,
    asc: bool = False,
) -> dict:
    """`select` is e.g. 'SELECT t.* FROM traces t'; `where` clauses use %s placeholders."""
    where = list(where)
    params = list(params)
    if cursor:
        ts, rid = decode_cursor(cursor)
        op = ">" if asc else "<"
        where.append(f"({alias}.created_at, {alias}.id) {op} (%s, %s::uuid)")
        params += [ts, rid]
    order = "ASC" if asc else "DESC"
    sql = (
        f"{select} WHERE {' AND '.join(where) if where else 'TRUE'} "
        f"ORDER BY {alias}.created_at {order}, {alias}.id {order} LIMIT %s"
    )
    rows = fetchall(sql, params + [limit + 1], conn)
    nxt = encode_cursor(rows[limit - 1]) if len(rows) > limit else None
    return {"data": rows[:limit], "next_cursor": nxt}
