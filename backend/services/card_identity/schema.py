"""Single DDL source for startup, the standalone installer and SQLite tests."""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from ._db import Connection, columns

_MIGRATION = Path(__file__).resolve().parents[2] / 'migrations/006_unified_card_identity_hub.sql'


def ensure_identity_schema(conn: Connection) -> None:
    """Apply 006 within the caller's transaction; legacy jp_cards may be absent in tests."""
    sql = _MIGRATION.read_text(encoding='utf-8').split('BEGIN;', 1)[1].rsplit('COMMIT;', 1)[0]
    if not isinstance(conn, sqlite3.Connection):
        conn.cursor().execute(sql)
        return
    # 006 contains plain DDL/DML only. Avoid executescript's implicit COMMIT.
    sql = re.sub(r'(?m)^--.*$', '', sql).replace('SERIAL PRIMARY KEY', 'INTEGER PRIMARY KEY')
    jp_columns = columns(conn, 'jp_cards')
    for stmt in sql.split(';'):
        stmt = stmt.strip()
        if not stmt or ('jp_cards' in stmt and not jp_columns):
            continue
        if 'image_file' in stmt and 'image_file' not in jp_columns:
            continue
        alter = re.match(r'ALTER TABLE (\w+) ADD COLUMN IF NOT EXISTS (\w+)', stmt)
        if alter:
            if alter[2] in columns(conn, alter[1]):
                continue
            stmt = stmt.replace('ADD COLUMN IF NOT EXISTS', 'ADD COLUMN')
        conn.execute(stmt)
