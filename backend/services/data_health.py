"""
重啟／手動資料健康檢查。

只做唯讀對帳，唔會喺 startup 自動開爬蟲。
發現缺漏後寫入 data_health_reports，等 admin 確認先背景修復。
"""
from __future__ import annotations

import json
import time
import traceback

import database
from services import update_jobs as jobs

SERVICE_NAME = "data_health"

HEALTH_STATE = {
    "running": False,
    "phase": "idle",
    "progress": 0.0,
    "message": "就緒",
    "repairing": False,
    "report": None,
    "logs": [],
}


def _log(message: str) -> None:
    HEALTH_STATE["message"] = message
    logs = HEALTH_STATE.get("logs") or []
    logs.append({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "message": message})
    HEALTH_STATE["logs"] = logs[-80:]
    print(f">>> [Data Health] {message}", flush=True)


def get_status() -> dict:
    status = dict(HEALTH_STATE)
    if status['phase'] == 'scanning' and not status['repairing']:
        return status
    status = jobs.progress(status, 'data_health.repair')
    status['repairing'] = status['running']
    return status


def _safe_count(cursor, sql: str, params=None) -> int:
    try:
        cursor.execute(sql, params or ())
        row = cursor.fetchone()
        if not row:
            return 0
        if isinstance(row, dict):
            return int(next(iter(row.values())) or 0)
        return int(row[0] or 0)
    except Exception:
        try:
            cursor.connection.rollback()
        except Exception:
            pass
        return 0


def _safe_rows(cursor, sql: str, params=None) -> list[dict]:
    try:
        cursor.execute(sql, params or ())
        return [dict(row) for row in cursor.fetchall()]
    except Exception:
        try:
            cursor.connection.rollback()
        except Exception:
            pass
        return []


def build_jp_empty_sets_sql() -> str:
    """列出「官方 JP 系列表有、但 jp_cards 完全未收錄」嘅系列。

    jp_expansion_sets.set_code 係官方 pg 數字（如 954），jp_cards.set_code 係網址 slug（如 M5），
    直接 JOIN set_code 永遠對唔上 → 健康檢查永遠報警。改用 database.JP_EXPANSION_CARD_MATCH_SQL
    （card_set_code slug / 舊 slug set_code / set_name 三重比對）。
    """
    return f"""
            SELECT s.set_code, s.set_name
            FROM jp_expansion_sets s
            WHERE NOT EXISTS (
                SELECT 1 FROM jp_cards c WHERE {database.JP_EXPANSION_CARD_MATCH_SQL}
            )
            ORDER BY s.last_updated DESC NULLS LAST
            LIMIT 50
            """


def scan_database(trigger: str = "manual") -> dict:
    started = time.time()
    HEALTH_STATE.update({
        "running": True,
        "phase": "scanning",
        "progress": 5,
        "repairing": False,
        "logs": HEALTH_STATE.get("logs") or [],
    })
    _log(f"開始資料健康檢查 ({trigger})")

    report = {
        "trigger": trigger,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(started)),
        "issues": [],
        "counts": {},
        "needs_repair": False,
        "issue_count": 0,
    }

    conn = database.get_db_connection()
    if not conn:
        report["error"] = "Database unavailable"
        HEALTH_STATE.update({"running": False, "phase": "error", "progress": 0, "report": report})
        return report

    try:
        cursor = conn.cursor()
        HEALTH_STATE["progress"] = 20

        tw_empty_sets = _safe_rows(
            cursor,
            """
            SELECT s.set_code, s.set_name
            FROM expansion_sets s
            LEFT JOIN cards c ON c.set_code = s.set_code
            WHERE c.card_id IS NULL
            ORDER BY s.last_updated DESC NULLS LAST
            LIMIT 50
            """,
        )
        tw_incomplete = _safe_count(
            cursor,
            """
            SELECT COUNT(*) FROM cards
            WHERE COALESCE(name, '') = ''
               OR COALESCE(image_file, '') = ''
               OR COALESCE(set_code, '') = ''
            """,
        )
        jp_empty_sets = _safe_rows(cursor, build_jp_empty_sets_sql())
        jp_incomplete = _safe_count(
            cursor,
            """
            SELECT COUNT(*) FROM jp_cards
            WHERE COALESCE(name, '') = ''
               OR COALESCE(image_file, '') = ''
               OR COALESCE(set_code, '') = ''
            """,
        )
        conn.close()
        newest_codes = []
        jp_pages = 0
        jp_source_est = 0
        jp_missing_newest = []
        jp_page1_count = 0
        jp_last_count = 0
        try:
            from services.deck_importer.deck_updater import count_source_decks, BASE_URL, _fetch_with_retry, parse_deck_articles
            snapshot = count_source_decks("DJ")
            jp_pages = int(snapshot.get("pages") or 0)
            jp_page1_count = int(snapshot.get("per_page") or 0)
            jp_last_count = int(snapshot.get("last_page_count") or 0)
            jp_source_est = int(snapshot.get("total") or 0)
            page1_html = _fetch_with_retry("GET", f"{BASE_URL}/DJ?path=DJ&page=1")
            page1_decks = parse_deck_articles(page1_html.text) if page1_html else []
            newest_codes = [item.get("code") for item in page1_decks if item.get("code")]
        except Exception as exc:
            _log(f"讀取日文牌組來源頁數失敗：{exc}")

        conn = database.get_db_connection()
        cursor = conn.cursor()
        if newest_codes:
            cursor.execute(
                "SELECT deck_code FROM imported_decks WHERE deck_code = ANY(%s)",
                (newest_codes,),
            )
            have = {
                row["deck_code"] if isinstance(row, dict) else row[0]
                for row in cursor.fetchall()
            }
            jp_missing_newest = [code for code in newest_codes if code not in have]

        HEALTH_STATE["progress"] = 55
        empty_decks = _safe_count(
            cursor,
            """
            SELECT COUNT(*) FROM imported_decks
            WHERE card_list IS NULL
               OR card_list = ''
               OR card_list = '[]'
            """,
        )
        jp_deck_total = _safe_count(cursor, "SELECT COUNT(*) FROM imported_decks")
        jp_deck_local = _safe_count(cursor, "SELECT COUNT(*) FROM imported_decks WHERE COALESCE(source,'jp') IN ('jp','DJ','dj')")
        if not jp_deck_local:
            jp_deck_local = jp_deck_total
        limitless_deck_total = _safe_count(cursor, "SELECT COUNT(*) FROM limitless_decks")
        limitless_tournament_total = _safe_count(cursor, "SELECT COUNT(*) FROM limitless_tournaments")
        limitless_empty_decks = _safe_count(
            cursor,
            """
            SELECT COUNT(*) FROM limitless_decks d
            WHERE NOT EXISTS (
                SELECT 1 FROM limitless_deck_cards c WHERE c.deck_id = d.deck_id
            )
            """,
        )
        limitless_unmapped_decks = _safe_count(
            cursor,
            """
            SELECT COUNT(*) FROM (
                SELECT c.deck_id
                FROM limitless_deck_cards c
                WHERE c.language = 'jp'
                GROUP BY c.deck_id
                HAVING COUNT(*) FILTER (
                    WHERE c.local_tw_card_id IS NULL OR c.local_tw_card_id = ''
                ) >= 3
            ) missing_decks
            """,
        )
        limitless_unmapped = _safe_count(
            cursor,
            """
            SELECT COUNT(*) FROM limitless_deck_cards
            WHERE language = 'jp'
              AND (local_tw_card_id IS NULL OR local_tw_card_id = '')
            """,
        )
        pending_bindings = _safe_count(
            cursor,
            "SELECT COUNT(*) FROM card_locale_bindings WHERE status = 'pending'",
        )
        provisional_open = _safe_count(
            cursor,
            """
            SELECT COUNT(*) FROM provisional_cards
            WHERE status IN ('pending', 'approved')
            """,
        )

        counts = {
            "tw_empty_sets": len(tw_empty_sets),
            "tw_incomplete_cards": tw_incomplete,
            "jp_empty_sets": len(jp_empty_sets),
            "jp_incomplete_cards": jp_incomplete,
            "jp_deck_total": jp_deck_total,
            "jp_deck_local": jp_deck_local,
            "jp_source_pages": jp_pages,
            "jp_source_est": jp_source_est,
            "jp_page1_count": jp_page1_count,
            "jp_last_count": jp_last_count,
            "jp_missing_newest": len(jp_missing_newest),
            "empty_imported_decks": empty_decks,
            "limitless_deck_total": limitless_deck_total,
            "limitless_tournament_total": limitless_tournament_total,
            "limitless_empty_decks": limitless_empty_decks,
            "limitless_unmapped_decks": limitless_unmapped_decks,
            "limitless_unmapped": limitless_unmapped,
            "pending_bindings": pending_bindings,
            "provisional_open": provisional_open,
        }
        report["counts"] = counts
        report["samples"] = {
            "tw_empty_sets": tw_empty_sets[:12],
            "jp_empty_sets": jp_empty_sets[:12],
        }

        issues = []
        jp_lag = max(0, (jp_source_est - jp_deck_local) if jp_source_est else 0)
        if jp_missing_newest:
            issues.append(
                f"日文來源最新頁有 {len(jp_missing_newest)} 副未入庫（例如 {', '.join(jp_missing_newest[:5])}）"
            )
        if jp_source_est and jp_deck_local < jp_source_est:
            issues.append(
                f"日文牌組庫少於來源：本地 {jp_deck_local} 副，來源 {jp_source_est} 副（{jp_pages} 頁 × 首頁 {jp_page1_count} + 末頁 {jp_last_count}）"
            )
        if empty_decks:
            issues.append(f"日文牌組缺詳情／空牌表：{empty_decks} / {jp_deck_total} 副")
        if limitless_empty_decks:
            issues.append(f"Limitless 牌組沒有牌表：{limitless_empty_decks} / {limitless_deck_total} 副")
        if pending_bindings:
            issues.append(f"自動對卡待批准：{pending_bindings} 筆")
        if tw_empty_sets:
            issues.append(f"中文系列未收錄卡牌：{len(tw_empty_sets)} 個（參考，唔會單靠呢項觸發狂爬）")
        if jp_empty_sets:
            issues.append(f"日文系列未收錄卡牌：{len(jp_empty_sets)} 個（參考，唔會單靠呢項觸發狂爬）")
        if provisional_open:
            issues.append(f"未發售臨時卡待處理：{provisional_open} 張")

        report["issues"] = issues
        report["issue_count"] = len(issues)
        report["needs_repair"] = bool(jp_lag or empty_decks or limitless_empty_decks)
        report["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())

        cursor.execute(
            """
            INSERT INTO data_health_reports
                (trigger, started_at, finished_at, summary_json, needs_repair, acknowledged, repair_started)
            VALUES (%s, %s, %s, %s, %s, FALSE, FALSE)
            RETURNING id
            """,
            (
                trigger,
                report["started_at"],
                report["finished_at"],
                json.dumps(report, ensure_ascii=False),
                report["needs_repair"],
            ),
        )
        row = cursor.fetchone()
        report["id"] = row["id"] if isinstance(row, dict) else row[0]
        conn.commit()
        _log(f"檢查完成：{report['issue_count']} 類缺漏" if issues else "檢查完成：未發現缺漏")
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        report["error"] = str(exc)
        _log(f"檢查失敗：{exc}")
        traceback.print_exc()
    finally:
        if conn:
            conn.close()

    HEALTH_STATE.update({
        "running": False,
        "phase": "ready",
        "progress": 100,
        "report": report,
    })
    return report


def latest_report() -> dict | None:
    if HEALTH_STATE.get("report"):
        return HEALTH_STATE["report"]
    conn = database.get_db_connection()
    if not conn:
        return None
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT * FROM data_health_reports
            ORDER BY started_at DESC NULLS LAST
            LIMIT 1
            """
        )
        row = cursor.fetchone()
        if not row:
            return None
        data = dict(row)
        try:
            summary = json.loads(data.get("summary_json") or "{}")
        except Exception:
            summary = {}
        summary["id"] = data.get("id")
        summary["acknowledged"] = bool(data.get("acknowledged"))
        summary["repair_started"] = bool(data.get("repair_started"))
        HEALTH_STATE["report"] = summary
        return summary
    except Exception:
        return None
    finally:
        conn.close()


def acknowledge(report_id: int | None = None) -> None:
    conn = database.get_db_connection()
    if not conn:
        return
    try:
        cursor = conn.cursor()
        if report_id:
            cursor.execute(
                "UPDATE data_health_reports SET acknowledged = TRUE WHERE id = %s",
                (report_id,),
            )
        else:
            cursor.execute(
                """
                UPDATE data_health_reports
                SET acknowledged = TRUE
                WHERE id = (
                    SELECT id FROM data_health_reports
                    ORDER BY started_at DESC NULLS LAST LIMIT 1
                )
                """
            )
        conn.commit()
    except Exception:
        conn.rollback()
    finally:
        conn.close()
    report = HEALTH_STATE.get("report") or {}
    report["acknowledged"] = True
    HEALTH_STATE["report"] = report


def _mark_repair_started(report_id: int | None) -> None:
    conn = database.get_db_connection()
    if not conn:
        return
    try:
        cursor = conn.cursor()
        if report_id:
            cursor.execute(
                "UPDATE data_health_reports SET repair_started = TRUE WHERE id = %s",
                (report_id,),
            )
        else:
            cursor.execute(
                """
                UPDATE data_health_reports
                SET repair_started = TRUE
                WHERE id = (
                    SELECT id FROM data_health_reports
                    ORDER BY started_at DESC NULLS LAST LIMIT 1
                )
                """
            )
        conn.commit()
    except Exception:
        conn.rollback()
    finally:
        conn.close()


def _fill_limitless_empty_decks(limit: int = 80) -> tuple[int, int]:
    conn = database.get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""SELECT d.deck_id FROM limitless_decks d WHERE NOT EXISTS (
            SELECT 1 FROM limitless_deck_cards c WHERE c.deck_id = d.deck_id
        ) ORDER BY d.deck_id LIMIT %s""", (limit,))
        rows = cursor.fetchall()
    finally:
        if conn:
            conn.close()

    if not rows:
        return 0, 0
    from services.limitless_decks.updater import update_deck
    filled = 0
    failed = 0
    for index, row in enumerate(rows, start=1):
        jobs.checkpoint()
        deck_id = row.get("deck_id")
        HEALTH_STATE["progress"] = 55 + min(20, index)
        _log(f"補 Limitless 牌表 {index}/{len(rows)}：{deck_id}")
        try:
            if update_deck(deck_id)['success']:
                filled += 1
            else:
                failed += 1
        except Exception as exc:
            failed += 1
            _log(f"{deck_id} 失敗：{exc}")
    return filled, failed


def start_repair(report=None, **claim):
    report = report or {}
    return jobs.run('data_health.repair', 'decks:all', lambda: _run_repair(report or latest_report() or {}),
                    background=True, trigger_source='repair', params={'report_id': report.get('id')}, **claim)


def _run_repair(report):
    from services.deck_importer.deck_updater import shop_stage
    HEALTH_STATE.update(running=True, repairing=True, phase='repairing', progress=1)
    try:
        _mark_repair_started(report.get('id'))
        shop = shop_stage('full', 4)
        jobs.checkpoint()
        HEALTH_STATE['progress'] = 70
        filled, failed = _fill_limitless_empty_decks(limit=80)
        verification = scan_database(trigger='post_repair')
        return jobs.result(inserted=shop['committed_inserted'], updated=shop['committed_updated'] + filled,
                           unchanged=shop['verified_unchanged'], quarantined=shop['quarantined_count'],
                           failed=shop['failed_count'] + failed + int(bool(verification.get('error'))),
                           pending=shop['pending_count'], shop=shop, report_id=verification.get('id'),
                           message=f"{shop['message']}；Limitless 補回 {filled}，失敗 {failed}")
    except Exception:
        HEALTH_STATE['phase'] = 'error'
        raise
    finally:
        HEALTH_STATE.update(running=False, repairing=False, progress=100)
        if HEALTH_STATE.get('phase') != 'error':
            HEALTH_STATE['phase'] = 'ready'


def run_startup_scan() -> None:
    time.sleep(8)
    try:
        scan_database(trigger="startup")
    except Exception as exc:
        print(f">>> [Data Health] startup scan failed: {exc}", flush=True)
        traceback.print_exc()
