"""
Limitless 缺卡與異常綁定重新對卡（Wave 4.3 P1-16）。

設計要點：
- 與 updater 共用 decks:limitless 寫入租約（雙向互斥）。
- 取消旗標持久化於 update_job_runs.cancel_requested_at，絕不被 start/count 重置覆蓋。
- 支援可設定語言（JP / EN），納入 NULL、空字串、已替換/失效卡與低可信錯綁。
- 整批 rollback 時絕不推進 last_id；以 RETURNING 與真正 commit 確認 matched 計數，
  絕不為已被刪或他人搶填的行虛報 matched。
"""
from __future__ import annotations

import re
import threading
import time
import traceback

import database
from services import update_jobs as jobs
from services.card_identity import _db
from services.deck_persistence import parse_bool_flag

from . import repository

BATCH_SIZE = 200
MAX_BATCH_RETRIES = 3


def _normalize_languages(languages) -> list[str]:
    if isinstance(languages, str):
        languages = [languages]
    result = []
    for item in (languages or []):
        lang = str(item).strip().lower()
        if lang in ("jp", "en") and lang not in result:
            result.append(lang)
    return result or ["jp"]


def _normalize_deck_ids(deck_ids) -> list[str] | None:
    if not deck_ids:
        return None
    if isinstance(deck_ids, str):
        parts = re.split(r"[,\s]+", deck_ids.strip())
    else:
        parts = [str(item).strip() for item in deck_ids]
    ids = [part for part in parts if part]
    return ids or None


class RematchState:
    def __init__(self):
        self._lock = threading.Lock()
        self.running = False
        self.total = 0
        self.processed = 0
        self.matched = 0
        self.conflicts = 0
        self.tcgdex_only = 0
        self.still_missing = 0
        self.errors = 0
        self.languages = ["jp"]
        self.last_id = 0
        self.message = "idle"
        self.use_tcgdex = False
        self.started_at = None
        self.finished_at = None

    def reset(self, total: int, use_tcgdex: bool, languages: list[str] | None = None):
        with self._lock:
            self.running = True
            self.total = total
            self.processed = 0
            self.matched = 0
            self.conflicts = 0
            self.tcgdex_only = 0
            self.still_missing = 0
            self.errors = 0
            self.languages = list(languages or ["jp"])
            self.last_id = 0
            self.message = "Starting"
            self.use_tcgdex = use_tcgdex
            self.started_at = time.time()
            self.finished_at = None

    def update(self, **kwargs):
        with self._lock:
            for key, value in kwargs.items():
                if hasattr(self, key):
                    setattr(self, key, value)

    def finish(self, message: str):
        with self._lock:
            self.running = False
            self.message = message
            self.finished_at = time.time()

    def to_dict(self) -> dict:
        with self._lock:
            if self.started_at:
                end = self.finished_at or time.time()
                seconds = max(0, int(end - self.started_at))
                elapsed = f"{seconds // 60}m {seconds % 60}s"
            else:
                elapsed = ""
            if self.total:
                progress = min(100.0, round(self.processed / self.total * 100, 1))
            else:
                progress = 100.0 if not self.running else 0.0
            return {
                "running": self.running,
                "message": self.message,
                "total": self.total,
                "processed": self.processed,
                "matched": self.matched,
                "conflicts": self.conflicts,
                "tcgdex_only": self.tcgdex_only,
                "still_missing": self.still_missing,
                "errors": self.errors,
                "languages": list(self.languages),
                "last_id": self.last_id,
                "progress": progress,
                "elapsed": elapsed,
                "use_tcgdex": self.use_tcgdex,
            }


rematch_state = RematchState()


def _is_cancel_requested() -> bool:
    lease = jobs.current()
    if lease is None:
        return False
    if lease.stopped.is_set() or jobs.shutdown.is_set():
        return True
    try:
        row = jobs.coordinator().get(lease.run_id)
        return bool(row and row.get("cancel_requested_at"))
    except Exception:
        return False


def _missing_where(deck_ids: list[str] | None, languages: list[str], *, has_confidence: bool = True) -> tuple[str, list]:
    broken_clauses = [
        "ldc.local_tw_card_id IS NULL",
        "BTRIM(ldc.local_tw_card_id) = ''",
        "NOT EXISTS (SELECT 1 FROM cards c WHERE c.card_id = ldc.local_tw_card_id AND c.replaced_by IS NULL AND COALESCE(c.source, 'official') <> 'replaced')",
    ]
    if has_confidence:
        broken_clauses.append("COALESCE(ldc.binding_confidence, 1.0) < 0.8")
    where = [
        "(" + " OR ".join(broken_clauses) + ")",
        "COALESCE(ldc.card_name, '') <> ''",
        "ldc.language = ANY(%s::text[])",
    ]
    params: list = [languages]
    if deck_ids:
        where.append("ldc.deck_id = ANY(%s::text[])")
        params.append(deck_ids)
    return " AND ".join(where), params


def _has_confidence_column(conn) -> bool:
    try:
        return 'binding_confidence' in _db.columns(conn, 'limitless_deck_cards')
    except Exception:
        return False


def count_missing(deck_ids=None, languages=None) -> int:
    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError("Database unavailable")
    try:
        cursor = conn.cursor()
        where, params = _missing_where(
            _normalize_deck_ids(deck_ids),
            _normalize_languages(languages),
            has_confidence=_has_confidence_column(conn),
        )
        cursor.execute(f"SELECT COUNT(*) AS cnt FROM limitless_deck_cards ldc WHERE {where}", params)
        return int(cursor.fetchone()["cnt"] or 0)
    finally:
        conn.close()


def missing_stats(languages=None) -> dict:
    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError("Database unavailable")
    try:
        cursor = conn.cursor()
        langs = _normalize_languages(languages) if languages else ["jp", "en"]
        has_conf = _has_confidence_column(conn)
        base_where, params = _missing_where(None, langs, has_confidence=has_conf)
        cursor.execute(
            f"SELECT COUNT(*) AS cnt, COUNT(DISTINCT ldc.deck_id) AS decks "
            f"FROM limitless_deck_cards ldc WHERE {base_where}",
            params,
        )
        row = cursor.fetchone()
        cursor.execute(
            f"SELECT ldc.language, ldc.mode, COUNT(*) AS cnt FROM limitless_deck_cards ldc "
            f"WHERE {base_where} GROUP BY ldc.language, ldc.mode ORDER BY cnt DESC",
            params,
        )
        by_language_mode = [
            {"language": r["language"], "mode": r["mode"], "cnt": int(r["cnt"] or 0)}
            for r in cursor.fetchall()
        ]
        cursor.execute(
            f"SELECT COALESCE(NULLIF(ldc.set_code, ''), '(no set)') AS set_code, COUNT(*) AS cnt "
            f"FROM limitless_deck_cards ldc WHERE {base_where} GROUP BY 1 ORDER BY cnt DESC LIMIT 20",
            params,
        )
        top_sets = [{"set_code": r["set_code"], "cnt": int(r["cnt"] or 0)} for r in cursor.fetchall()]
        cursor.execute(
            f"""
            SELECT COALESCE(NULLIF(ldc.set_code, ''), '(no set)') AS set_code,
                   COALESCE(NULLIF(ldc.set_number, ''), '-') AS set_number,
                   ldc.card_name,
                   COALESCE(ldc.section, '-') AS section,
                   COUNT(*) AS cnt
            FROM limitless_deck_cards ldc
            WHERE {base_where}
            GROUP BY 1, 2, 3, 4
            ORDER BY cnt DESC
            LIMIT 50
            """,
            params,
        )
        top_missing_cards = [
            {
                "set_code": r["set_code"],
                "set_number": r["set_number"],
                "card_name": r["card_name"],
                "section": r["section"],
                "cnt": int(r["cnt"] or 0),
            }
            for r in cursor.fetchall()
        ]
        return {
            "languages": langs,
            "total_missing": int(row["cnt"] or 0),
            "affected_decks": int(row["decks"] or 0),
            "by_language_mode": by_language_mode,
            "top_sets": top_sets,
            "top_missing_cards": top_missing_cards,
        }
    finally:
        conn.close()


def _fetch_missing_batch(cursor, last_id: int, deck_ids, languages, batch_size: int) -> list[dict]:
    has_conf = _has_confidence_column(cursor.connection)
    where, params = _missing_where(deck_ids, languages, has_confidence=has_conf)
    params.append(last_id)
    params.append(batch_size)
    conf_col = ", ldc.binding_confidence" if has_conf else ""
    cursor.execute(
        f"""
        SELECT ldc.id, ldc.deck_id, ldc.language, ldc.mode, ldc.section,
               ldc.card_name, ldc.set_code, ldc.set_number, ldc.local_tw_card_id{conf_col}
        FROM limitless_deck_cards ldc
        WHERE {where} AND ldc.id > %s
        ORDER BY ldc.id
        LIMIT %s
        """,
        params,
    )
    return [dict(row) for row in cursor.fetchall()]


def _rematch_single_row(cursor, row: dict, use_tcgdex: bool) -> str:
    """對一行缺卡/異常綁定，回傳 'matched' | 'conflict' | 'tcgdex_only' | 'missing'。"""
    if repository.rejected(cursor, row):
        return "missing"
    tw_row, confidence = repository.resolve_local_tw_card_row_with_confidence(
        cursor, row, use_tcgdex=False
    )
    if use_tcgdex and not tw_row:
        tw_row = repository.prefetched_match(cursor, row)
        if tw_row:
            confidence = 0.75
    if tw_row and tw_row.get("card_id"):
        wrote = repository.persist_local_tw_binding(
            cursor, row, tw_row["card_id"], confidence=confidence, allow_replace_broken=True
        )
        return "matched" if wrote else "conflict"
    if not use_tcgdex:
        return "missing"
    tw_card = row.get('_tw_remote')
    card_id = str((tw_card or {}).get("card_id") or "")
    if not card_id:
        return "missing"
    cursor.execute(
        "SELECT 1 FROM cards WHERE card_id = %s AND replaced_by IS NULL AND COALESCE(source, 'official') <> 'replaced'",
        (card_id,),
    )
    if not cursor.fetchone():
        return "tcgdex_only"
    wrote = repository.persist_local_tw_binding(
        cursor, row, card_id, confidence=0.85, allow_replace_broken=True
    )
    return "matched" if wrote else "conflict"


def _run_rematch(options: dict):
    global rematch_state
    state = RematchState()
    rematch_state = state
    deck_ids = options.get("deck_ids")
    limit = options.get("limit")
    use_tcgdex = parse_bool_flag(options.get("use_tcgdex"))
    languages = options.get("languages") or ["jp"]
    last_error = ""
    try:
        if _is_cancel_requested():
            state.finish("已停止（啟動前取消）")
            return jobs.result(message="Cancelled before start", report=state.to_dict())

        total = count_missing(deck_ids=deck_ids, languages=languages)
        state.reset(total=total, use_tcgdex=use_tcgdex, languages=languages)
        if _is_cancel_requested():
            state.finish("已停止（計數後取消）")
            return jobs.result(
                pending=min(total, limit or total),
                planned=min(total, limit or total),
                message="Cancelled after count",
                report=state.to_dict(),
            )

        repository.log_event(
            "info", "limitless-rematch",
            f"Rematch started (total={total}, languages={'+'.join(languages)}, "
            f"tcgdex={'on' if use_tcgdex else 'off'}, limit={limit or 'all'})",
        )
        processed = matched = conflicts = tcgdex_only = still_missing = errors = 0
        last_id = 0
        consecutive_failures = 0
        stopped = False

        while True:
            if _is_cancel_requested():
                stopped = True
                break
            jobs.checkpoint()
            if limit and processed >= limit:
                break
            conn = database.get_db_connection()
            if not conn:
                raise RuntimeError("Database unavailable")
            rows = None
            outcomes: list[str] = []
            try:
                cursor = conn.cursor()
                remaining = (limit - processed) if limit else BATCH_SIZE
                rows = _fetch_missing_batch(
                    cursor, last_id, deck_ids, languages, min(BATCH_SIZE, max(1, remaining)),
                )
                if not rows:
                    break
                if use_tcgdex:
                    conn.close()
                    conn = None
                    repository.prefetch_tcgdex(rows, by_id=True)
                    if _is_cancel_requested():
                        stopped = True
                        break
                    conn = database.get_db_connection()
                    if not conn:
                        raise RuntimeError("Database unavailable")
                    cursor = conn.cursor()
                for row in rows:
                    if _is_cancel_requested():
                        raise jobs.Fenced("Cancelled mid-batch")
                    outcome = "error"
                    try:
                        cursor.execute("SAVEPOINT rematch_row")
                        outcome = _rematch_single_row(cursor, row, use_tcgdex)
                        cursor.execute("RELEASE SAVEPOINT rematch_row")
                    except Exception:
                        outcome = "error"
                        try:
                            cursor.execute("ROLLBACK TO SAVEPOINT rematch_row")
                        except Exception:
                            pass
                    outcomes.append(outcome)
                # Commit FIRST — only advance last_id and counts after real commit succeeds!
                conn.commit()
                processed += len(rows)
                matched += outcomes.count("matched")
                conflicts += outcomes.count("conflict")
                tcgdex_only += outcomes.count("tcgdex_only")
                still_missing += outcomes.count("missing")
                errors += outcomes.count("error")
                last_id = rows[-1]["id"]
                consecutive_failures = 0
                state.update(
                    processed=processed,
                    matched=matched,
                    conflicts=conflicts,
                    tcgdex_only=tcgdex_only,
                    still_missing=still_missing,
                    errors=errors,
                    last_id=last_id,
                    message=f"處理中：{processed}/{total}（修好 {matched}，衝突 {conflicts}，仍缺 {still_missing}）",
                )
            except jobs.Fenced:
                if conn:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                stopped = True
                # Never advance last_id or counts on cancelled/rolled-back batch!
                break
            except Exception:
                if conn:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                # P1-16: NEVER advance last_id on rollback — keep cursor before the failed batch!
                consecutive_failures += 1
                last_error = traceback.format_exc()
                repository.log_event(
                    "error",
                    "limitless-rematch",
                    f"Batch rollback at last_id={last_id} (attempt {consecutive_failures}/{MAX_BATCH_RETRIES})",
                    last_error[:2000],
                )
                if consecutive_failures >= MAX_BATCH_RETRIES:
                    errors += len(rows) if rows else 1
                    break
            finally:
                if conn:
                    conn.close()

        summary = (
            f"Rematch finished: processed={processed} matched={matched} conflicts={conflicts} "
            f"tcgdex_only={tcgdex_only} still_missing={still_missing} errors={errors} last_id={last_id}"
            + (" (stopped)" if stopped else "")
        )
        prefix = "已停止" if stopped else "完成"
        state.finish(
            f"{prefix}：處理 {processed}，修好 {matched}，衝突 {conflicts}，仍缺 {still_missing}，錯誤 {errors}"
        )
        repository.log_event(
            "info" if errors == 0 else "warning",
            "limitless-rematch", summary,
            last_error[:2000] if last_error else None,
        )
        planned = max(
            min(total, limit or total),
            matched + conflicts + tcgdex_only + still_missing + errors,
        )
        return jobs.result(
            updated=matched,
            unchanged=conflicts,
            quarantined=tcgdex_only + still_missing,
            failed=errors,
            planned=planned,
            last_id=last_id,
            message=summary,
            report=state.to_dict(),
        )
    except Exception as exc:
        state.finish(f"重新對卡失敗：{exc}")
        raise


def start_rematch(deck_ids=None, limit=None, use_tcgdex=False, languages=None, *, background=True, **claim):
    options = {
        'deck_ids': _normalize_deck_ids(deck_ids),
        'limit': jobs.integer(limit, 'limit', 1, 1000000) if limit is not None else None,
        'use_tcgdex': parse_bool_flag(use_tcgdex),
        'languages': _normalize_languages(languages),
    }
    return jobs.run('limitless.rematch', 'decks:limitless', lambda: _run_rematch(options),
                    background=background, params=options, **claim)


def stop_rematch():
    active = jobs.coordinator().active('decks:limitless')
    if active and active['pipeline'] == 'limitless.rematch' and jobs.coordinator().cancel(active['run_id']):
        return True, '已要求停止'
    return False, '冇執行中的重新對卡'


def is_running() -> bool:
    active = jobs.coordinator().active('decks:limitless')
    return bool(active and active.get('pipeline') == 'limitless.rematch') or rematch_state.running


def get_status() -> dict:
    return rematch_state.to_dict()
