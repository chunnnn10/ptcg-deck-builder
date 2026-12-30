"""Standard format shared by the crawler, AI indexing and live retrieval."""
import logging
import threading
import time

import database

FALLBACK_STANDARD_MARKS = ("F", "G", "H", "I", "J")
_lock = threading.Lock()
_marks = ()
_expires = 0.0


def invalidate_standard_marks():
    global _expires
    with _lock:
        _expires = 0.0


def standard_marks() -> list[str]:
    """Return a copy. Cache successes briefly; don't cache a transient DB failure."""
    global _marks, _expires
    with _lock:
        if time.monotonic() < _expires:
            return list(_marks)
        conn = None
        try:
            conn = database.get_db_connection()
            if conn:
                cursor = conn.cursor()
                cursor.execute("SELECT mark FROM regulation_settings WHERE is_standard = TRUE ORDER BY mark")
                marks = [str(row.get("mark") or "").strip().upper() for row in cursor.fetchall()]
                _marks = tuple(dict.fromkeys(filter(None, marks))) or FALLBACK_STANDARD_MARKS
                _expires = time.monotonic() + 60
                return list(_marks)
        except Exception as exc:
            logging.getLogger(__name__).warning("Cannot load regulation_settings: %s", exc)
        finally:
            if conn:
                conn.close()
    return list(FALLBACK_STANDARD_MARKS)
