"""Standard format shared by the crawler, AI indexing and live retrieval.

Wave 4.3 (P1-19):
- Uses a DB-backed version stamp (regulation_state.version) so all web/background workers
  immediately observe regulation changes without 60-second cross-worker cache drift.
- Falls back cleanly to TTL caching when running against minimal offline mocks without
  the regulation_state table.
"""
import logging
import threading
import time

import database

FALLBACK_STANDARD_MARKS = ("F", "G", "H", "I", "J")
_lock = threading.Lock()
_marks = ()
_expires = 0.0
_cached_version = None


def invalidate_standard_marks():
    global _expires, _cached_version
    with _lock:
        _expires = 0.0
        _cached_version = None


def _read_db_version(cursor):
    """Return int regulation_state.version if available, else None."""
    try:
        conn = getattr(cursor, "connection", None)
        if conn is not None and not isinstance(getattr(conn, "server_version", None), int):
            return None
        cursor.execute("SELECT version FROM regulation_state WHERE id = 1")
        row = cursor.fetchone()
        if isinstance(row, dict) and isinstance(row.get("version"), int) and not isinstance(row.get("version"), bool):
            return int(row["version"])
    except Exception:
        try:
            cursor.connection.rollback()
        except Exception:
            pass
    return None


def current_regulation_version(conn=None) -> int:
    owns = conn is None
    if owns:
        conn = database.get_db_connection()
    if not conn:
        return 0
    try:
        ver = _read_db_version(conn.cursor())
        return int(ver or 0)
    finally:
        if owns:
            conn.close()


def standard_marks() -> list[str]:
    """Return a copy. Immediately reflects cross-worker DB regulation_state version bumps."""
    global _marks, _expires, _cached_version
    with _lock:
        conn = None
        try:
            conn = database.get_db_connection()
            if conn:
                cursor = conn.cursor()
                db_ver = _read_db_version(cursor)
                if db_ver is not None:
                    if _cached_version == db_ver and _marks:
                        return list(_marks)
                elif time.monotonic() < _expires and _marks:
                    return list(_marks)
                cursor.execute("SELECT mark FROM regulation_settings WHERE is_standard = TRUE ORDER BY mark")
                marks = [str(row.get("mark") or "").strip().upper() for row in cursor.fetchall()]
                _marks = tuple(dict.fromkeys(filter(None, marks))) or FALLBACK_STANDARD_MARKS
                _cached_version = db_ver
                _expires = time.monotonic() + 60
                return list(_marks)
        except Exception as exc:
            logging.getLogger(__name__).warning("Cannot load regulation_settings: %s", exc)
        finally:
            if conn:
                conn.close()
    return list(FALLBACK_STANDARD_MARKS)
