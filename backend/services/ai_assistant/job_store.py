"""DB-backed job store for the AI assistant (Phase 2).

Why: the previous registry lived in a process-local dict in assistant.py and was
polled by a separate HTTP request. Under gunicorn with multiple workers behind
round-robin load balancing, roughly half of the polls landed on the wrong worker
and returned "AI job not found", and jobs had no owner binding. This module keeps
job state in Postgres so any worker can serve a poll for any job, and so a job is
only visible to the user that created it.

Interface is intentionally frozen: later rounds (assistant.py / routes.py) consume
these functions verbatim.

  create_job(user_id, message, context=None, kind='chat') -> str
  get_job(job_id, user_id=None) -> dict | None
  set_running(job_id) -> bool
  set_done(job_id, result) -> bool
  set_failed(job_id, error) -> bool
  get_recent_jobs(user_id, limit=20) -> list[dict]
  cleanup_old_jobs(days=7) -> int

Contract notes:
- No function raises. DB problems are logged and reported as None / False / 0.
- The startup migrator owns the table and indexes.
- ``context`` is accepted for interface compatibility. The row shape is fixed by
  the Phase 2 spec (no context column), so it is not persisted; consumers use the
  context in-process when they start the job.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

_COLUMNS = "id, user_id, kind, status, message, result, error, created_at, updated_at"

def _connect():
    """Open a connection using the project database helper (imported lazily to
    avoid an import cycle: database -> ai_assistant.schema, not job_store)."""
    try:
        import database

        return database.get_db_connection()
    except Exception as exc:  # pragma: no cover - defensive
        print(f"[job_store] database connection failed: {exc}")
        return None


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    if not row:
        return None
    data = dict(row)
    result = data.get("result")
    if isinstance(result, (str, bytes, bytearray)):
        try:
            result = json.loads(result)
        except Exception:
            result = None
    data["result"] = result
    data["error"] = data.get("error") or ""
    for key in ("created_at", "updated_at"):
        value = data.get(key)
        if value is not None and hasattr(value, "isoformat"):
            data[key] = value.isoformat()
    return {
        "id": data.get("id"),
        "user_id": data.get("user_id"),
        "kind": data.get("kind"),
        "status": data.get("status"),
        "message": data.get("message"),
        "result": data.get("result"),
        "error": data.get("error"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }


def _coach_prefix() -> str:
    """Tag only Studio jobs with an opaque login scope, across web workers.

    A login has its own random nonce. For old signed sessions use the presented
    cookie without refreshing it: an AI POST must not reissue a logged-out cookie.
    Neither value is persisted in the job or passed to the provider.
    """
    from flask import current_app, has_request_context, request, session
    if not has_request_context():
        return ''
    import hmac
    key = current_app.secret_key
    key = key.encode() if isinstance(key, str) else key
    nonce = session.get('_coach_login')
    if not nonce:
        old = request.cookies.get(current_app.config['SESSION_COOKIE_NAME'])
        if not old:
            return ''
        nonce = hmac.digest(key, b'coach-legacy:' + old.encode(), 'sha256').hex()
        # Flask-Login may already have invalidated _fresh (e.g. network change).
        # Carry the same scope through that cookie rotation, but never trigger a
        # Set-Cookie on an otherwise unmodified background request.
        if session.modified and session.get('_user_id'):
            session['_coach_login'] = nonce
    return hmac.digest(key, b'coach-login:' + nonce.encode(), 'sha256').hex()[:24] + '-'


def cancel_login_jobs(user_id: str) -> None:
    """Close this login's in-flight coach jobs, not other devices or saved results."""
    scope = _coach_prefix()
    if user_id and scope:
        _update('', """
            UPDATE ai_assistant_jobs SET status='cancelled', result=NULL, message='', error='',
                                         updated_at=CURRENT_TIMESTAMP
            WHERE user_id=%s AND kind='coach' AND status IN ('pending','running') AND id LIKE %s
        """, (str(user_id), scope + '%'))


def create_job(user_id: str, message: str, context: dict | None = None, kind: str = "chat") -> str:
    """Create a pending job. Returns the opaque job_id, or '' on failure."""
    job_id = (_coach_prefix() if kind == "coach" else "") + str(uuid.uuid4())
    conn = _connect()
    if not conn:
        return ""
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO ai_assistant_jobs (id, user_id, kind, status, message, result, error, updated_at)
            VALUES (%s, %s, %s, 'pending', %s, NULL, '', CURRENT_TIMESTAMP)
            """,
            (job_id, str(user_id or ""), str(kind or "chat"), str(message or "")),
        )
        conn.commit()
        return job_id
    except Exception as exc:
        print(f"[job_store] create_job failed: {exc}")
        try:
            conn.rollback()
        except Exception:
            pass
        return ""
    finally:
        try:
            conn.close()
        except Exception:
            pass


def get_job(job_id: str, user_id: str | None = None) -> dict | None:
    """Fetch one job. When user_id is given it must match, otherwise None."""
    conn = _connect()
    if not conn:
        return None
    try:
        cursor = conn.cursor()
        if user_id is None:
            cursor.execute(f"SELECT {_COLUMNS} FROM ai_assistant_jobs WHERE id = %s", (str(job_id or ""),))
        else:
            cursor.execute(
                f"SELECT {_COLUMNS} FROM ai_assistant_jobs WHERE id = %s AND user_id = %s",
                (str(job_id or ""), str(user_id)),
            )
        row = cursor.fetchone()
        conn.commit()
        return _row_to_dict(row)
    except Exception as exc:
        print(f"[job_store] get_job failed: {exc}")
        try:
            conn.rollback()
        except Exception:
            pass
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _update(job_id: str, sql: str, params: tuple) -> bool:
    conn = _connect()
    if not conn:
        return False
    try:
        cursor = conn.cursor()
        cursor.execute(sql, params)
        updated = cursor.rowcount > 0
        conn.commit()
        return bool(updated)
    except Exception as exc:
        print(f"[job_store] update failed: {exc}")
        try:
            conn.rollback()
        except Exception:
            pass
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


def set_running(job_id: str) -> bool:
    return _update(
        job_id,
        "UPDATE ai_assistant_jobs SET status = 'running', updated_at = CURRENT_TIMESTAMP WHERE id = %s",
        (str(job_id or ""),),
    )


def set_done(job_id: str, result: dict) -> bool:
    payload = json.dumps(result if result is not None else {}, ensure_ascii=False, default=str)
    return _update(
        job_id,
        """
        UPDATE ai_assistant_jobs
        SET status = 'done', result = %s::jsonb, error = '', updated_at = CURRENT_TIMESTAMP
        WHERE id = %s
        """,
        (payload, str(job_id or "")),
    )


def set_failed(job_id: str, error: str) -> bool:
    return _update(
        job_id,
        """
        UPDATE ai_assistant_jobs
        SET status = 'failed', error = %s, updated_at = CURRENT_TIMESTAMP
        WHERE id = %s
        """,
        (str(error or ""), str(job_id or "")),
    )


def get_recent_jobs(user_id: str, limit: int = 20) -> list[dict]:
    conn = _connect()
    if not conn:
        return []
    try:
        limit = max(1, min(int(limit or 20), 200))
        cursor = conn.cursor()
        cursor.execute(
            f"SELECT {_COLUMNS} FROM ai_assistant_jobs WHERE user_id = %s ORDER BY created_at DESC, id DESC LIMIT %s",
            (str(user_id or ""), limit),
        )
        rows = cursor.fetchall() or []
        conn.commit()
        return [item for item in (_row_to_dict(row) for row in rows) if item]
    except Exception as exc:
        print(f"[job_store] get_recent_jobs failed: {exc}")
        try:
            conn.rollback()
        except Exception:
            pass
        return []
    finally:
        try:
            conn.close()
        except Exception:
            pass


def cleanup_old_jobs(days: int = 7) -> int:
    """Delete jobs not touched for N days. Returns the number of rows removed."""
    conn = _connect()
    if not conn:
        return 0
    try:
        days = 7 if days is None else max(0, int(days))
        cursor = conn.cursor()
        cursor.execute(
            "DELETE FROM ai_assistant_jobs WHERE updated_at < (CURRENT_TIMESTAMP - (%s::int * INTERVAL '1 day'))",
            (days,),
        )
        deleted = cursor.rowcount or 0
        conn.commit()
        return int(deleted)
    except Exception as exc:
        print(f"[job_store] cleanup_old_jobs failed: {exc}")
        try:
            conn.rollback()
        except Exception:
            pass
        return 0
    finally:
        try:
            conn.close()
        except Exception:
            pass
