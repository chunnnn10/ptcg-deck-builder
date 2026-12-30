"""Small DB-API boundary. SQL uses psycopg2 placeholders and never commits here."""
from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any, Protocol


class Connection(Protocol):
    def cursor(self) -> Any: ...


def execute(cursor: Any, sql: str, args: tuple = ()) -> Any:
    if isinstance(cursor, sqlite3.Cursor):
        sql = sql.replace('%s', '?')
    cursor.execute(sql, args)
    return cursor


def as_dict(cursor: Any, row: Any) -> dict:
    if isinstance(row, (Mapping, sqlite3.Row)):
        return dict(row)
    return dict(zip((col[0] for col in cursor.description), row))


def rows(conn: Connection, sql: str, *args: Any) -> Iterator[dict]:
    cur = execute(conn.cursor(), sql, args)
    try:
        for row in cur:
            yield as_dict(cur, row)
    finally:
        cur.close()


def one(conn: Connection, sql: str, *args: Any) -> dict | None:
    cur = execute(conn.cursor(), sql, args)
    try:
        row = cur.fetchone()
        return as_dict(cur, row) if row is not None else None
    finally:
        cur.close()


def has_table(conn: Connection, name: str) -> bool:
    if isinstance(conn, sqlite3.Connection):
        return bool(one(conn, "SELECT 1 FROM sqlite_master WHERE type='table' AND name=%s", name))
    return bool(one(conn, 'SELECT 1 WHERE to_regclass(%s) IS NOT NULL', name))


def columns(conn: Connection, table: str) -> set[str]:
    if isinstance(conn, sqlite3.Connection):
        return {r['name'] for r in rows(conn, 'SELECT name FROM pragma_table_info(%s)', table)}
    return {r['column_name'] for r in rows(conn, '''SELECT column_name FROM information_schema.columns
            WHERE table_schema=current_schema() AND table_name=%s''', table)}


@contextmanager
def savepoint(conn: Connection) -> Iterator[None]:
    """Isolate failures (including Postgres aborted transactions) in caller-owned batches."""
    cur = conn.cursor()
    if isinstance(conn, sqlite3.Connection) and not conn.in_transaction:
        cur.execute('BEGIN')  # releasing the outermost SQLite savepoint would commit
    cur.execute('SAVEPOINT identity_write')
    try:
        yield
    except Exception:
        cur.execute('ROLLBACK TO SAVEPOINT identity_write')
        raise
    finally:
        cur.execute('RELEASE SAVEPOINT identity_write')
        cur.close()
