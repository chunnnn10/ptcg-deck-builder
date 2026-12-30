"""
重啟／手動資料健康檢查（Wave 4.3 P1-17）。

- 逐探針明確回傳 status='ok' | 'missing' | 'unknown'（查詢或遠端錯誤絕不偽裝為 0 / []）。
- 遠端探測與本機查詢嚴格分段，不持 DB 連線探測外部網站。
- JP 本地計數嚴格篩選 jp/DJ，絕不在為 0 時混用含 DE 的總數。
- repair 綁定使用者所檢視的 report_id 與 data_generation，只執行該報告實際缺口對應的子任務
  （只缺 Limitless 絕不跑 shop full），驗證提交並回報修前修後差額。
- scan 錯誤與 ack 失敗真實回傳狀態，不以 success=True 掩蓋。
"""
from __future__ import annotations

import hashlib
import json
import time
import traceback

import database
from services import update_jobs as jobs
from services.card_identity import _db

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
    if status["phase"] == "scanning" and not status["repairing"]:
        return status
    status = jobs.progress(status, "data_health.repair", "data_health.scan")
    status["repairing"] = bool(status["running"] and status.get("mode") != "scan")
    return status


def _probe_count(cursor, sql: str, params=None) -> dict:
    try:
        cursor.execute(sql, params or ())
        row = cursor.fetchone()
        if not row:
            val = 0
        elif isinstance(row, dict):
            val = int(next(iter(row.values())) or 0)
        else:
            val = int(row[0] or 0)
        return {"status": "missing" if val > 0 else "ok", "value": val, "error": None}
    except Exception as exc:
        try:
            cursor.connection.rollback()
        except Exception:
            pass
        return {"status": "unknown", "value": None, "error": str(exc)}


def _probe_total(cursor, sql: str, params=None) -> dict:
    """Count total rows (informational metric: 0 is ok, error is unknown)."""
    try:
        cursor.execute(sql, params or ())
        row = cursor.fetchone()
        if not row:
            val = 0
        elif isinstance(row, dict):
            val = int(next(iter(row.values())) or 0)
        else:
            val = int(row[0] or 0)
        return {"status": "ok", "value": val, "error": None}
    except Exception as exc:
        try:
            cursor.connection.rollback()
        except Exception:
            pass
        return {"status": "unknown", "value": None, "error": str(exc)}


def _probe_rows(cursor, sql: str, params=None) -> dict:
    try:
        cursor.execute(sql, params or ())
        rows = [dict(row) for row in cursor.fetchall()]
        return {"status": "missing" if rows else "ok", "value": rows, "count": len(rows), "error": None}
    except Exception as exc:
        try:
            cursor.connection.rollback()
        except Exception:
            pass
        return {"status": "unknown", "value": None, "count": None, "error": str(exc)}


def build_jp_empty_sets_sql() -> str:
    return f"""
            SELECT s.set_code, s.set_name
            FROM jp_expansion_sets s
            WHERE NOT EXISTS (
                SELECT 1 FROM jp_cards c WHERE {database.JP_EXPANSION_CARD_MATCH_SQL}
            )
            ORDER BY s.last_updated DESC NULLS LAST
            LIMIT 50
            """


def compute_data_generation(cursor) -> str:
    """Deterministic fingerprint of current local deck/card state for report binding."""
    parts = []
    for label, sql in (
        ("cards", "SELECT COUNT(*) AS n FROM cards"),
        ("jp_cards", "SELECT COUNT(*) AS n FROM jp_cards"),
        ("shop", "SELECT COUNT(*) AS n, MAX(updated_at) AS ts FROM imported_decks"),
        ("ll_decks", "SELECT COUNT(*) AS n, MAX(fetched_at) AS ts FROM limitless_decks"),
        ("ll_cards", "SELECT COUNT(*) AS n FROM limitless_deck_cards"),
    ):
        try:
            with _db.savepoint(cursor.connection):
                cursor.execute(sql)
                row = cursor.fetchone() or {}
                parts.append(f"{label}:{row.get('n', 0)}:{row.get('ts', '')}")
        except Exception:
            parts.append(f"{label}:err")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:20]


def current_data_generation() -> str | None:
    conn = database.get_db_connection()
    if not conn:
        return None
    try:
        return compute_data_generation(conn.cursor())
    finally:
        conn.close()


def _probe_remote_shop() -> dict:
    """Remote DJ source probe strictly outside any open DB connection."""
    try:
        from services.deck_importer.deck_updater import (
            BASE_URL,
            _fetch_with_retry,
            count_source_decks,
            parse_deck_articles,
        )
        snapshot = count_source_decks("DJ")
        page1_html = _fetch_with_retry("GET", f"{BASE_URL}/DJ?path=DJ&page=1")
        if not page1_html:
            raise RuntimeError("Failed to fetch DJ page 1")
        page1_decks = parse_deck_articles(page1_html.text)
        newest_codes = [item.get("code") for item in page1_decks if item.get("code")]
        return {
            "status": "ok",
            "pages": int(snapshot.get("pages") or 0),
            "per_page": int(snapshot.get("per_page") or 0),
            "last_page_count": int(snapshot.get("last_page_count") or 0),
            "total": int(snapshot.get("total") or 0),
            "newest_codes": newest_codes,
            "error": None,
        }
    except Exception as exc:
        _log(f"讀取日文牌組來源頁數失敗：{exc}")
        return {
            "status": "unknown",
            "pages": None,
            "per_page": None,
            "last_page_count": None,
            "total": None,
            "newest_codes": [],
            "error": str(exc),
        }


def _build_repair_plan(probes: dict, counts: dict) -> list[dict]:
    """Derive exact minimal repair tasks ONLY from confirmed missing probes."""
    plan = []
    jp_lag = counts.get("jp_lag")
    jp_missing_newest = counts.get("jp_missing_newest")
    empty_decks = counts.get("empty_imported_decks")
    ll_empty = counts.get("limitless_empty_decks")
    ll_partial = counts.get("limitless_partial_snapshots")

    if isinstance(jp_lag, int) and jp_lag > 0:
        plan.append({"task": "shop_full", "reason": f"shop DJ lag ({jp_lag})"})
    elif isinstance(jp_missing_newest, int) and jp_missing_newest > 0:
        plan.append({"task": "shop_daily", "reason": f"shop newest missing ({jp_missing_newest})"})

    if isinstance(empty_decks, int) and empty_decks > 0 and not any(t["task"] == "shop_full" for t in plan):
        plan.append({"task": "shop_detail_backfill", "reason": f"shop empty details ({empty_decks})"})

    if (isinstance(ll_empty, int) and ll_empty > 0) or (isinstance(ll_partial, int) and ll_partial > 0):
        plan.append({
            "task": "limitless_fill",
            "reason": f"limitless empty={ll_empty or 0}, partial={ll_partial or 0}",
        })
    return plan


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
        "status": "unknown",
        "issues": [],
        "counts": {},
        "probes": {},
        "unknown_probes": [],
        "repair_plan": [],
        "data_generation": "",
        "needs_repair": False,
        "issue_count": 0,
    }

    # Segment 1: Card & set DB probes, then CLOSE connection before remote HTTP probe!
    conn = database.get_db_connection()
    if not conn:
        report["error"] = "Database unavailable"
        HEALTH_STATE.update({"running": False, "phase": "error", "progress": 0, "report": report})
        return report

    try:
        cursor = conn.cursor()
        HEALTH_STATE["progress"] = 20
        tw_empty_probe = _probe_rows(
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
        tw_incomplete_probe = _probe_count(
            cursor,
            """
            SELECT COUNT(*) FROM cards
            WHERE COALESCE(name, '') = ''
               OR COALESCE(image_file, '') = ''
               OR COALESCE(set_code, '') = ''
            """,
        )
        jp_empty_probe = _probe_rows(cursor, build_jp_empty_sets_sql())
        jp_incomplete_probe = _probe_count(
            cursor,
            """
            SELECT COUNT(*) FROM jp_cards
            WHERE COALESCE(name, '') = ''
               OR COALESCE(image_file, '') = ''
               OR COALESCE(set_code, '') = ''
            """,
        )
    finally:
        conn.close()
        conn = None

    # Segment 2: Remote DJ probe with NO DB connection held!
    remote_probe = _probe_remote_shop()

    # Segment 3: Local deck & Limitless probes + persist report
    conn = database.get_db_connection()
    if not conn:
        report["error"] = "Database unavailable"
        HEALTH_STATE.update({"running": False, "phase": "error", "progress": 0, "report": report})
        return report

    try:
        cursor = conn.cursor()
        HEALTH_STATE["progress"] = 55

        if remote_probe["status"] == "ok":
            newest_codes = remote_probe["newest_codes"]
            if newest_codes:
                try:
                    cursor.execute(
                        "SELECT deck_code FROM imported_decks WHERE deck_code = ANY(%s)",
                        (newest_codes,),
                    )
                    have = {
                        row["deck_code"] if isinstance(row, dict) else row[0]
                        for row in cursor.fetchall()
                    }
                    missing_newest_list = [code for code in newest_codes if code not in have]
                    jp_missing_newest_probe = {
                        "status": "missing" if missing_newest_list else "ok",
                        "value": len(missing_newest_list),
                        "codes": missing_newest_list[:10],
                        "error": None,
                    }
                except Exception as exc:
                    conn.rollback()
                    jp_missing_newest_probe = {"status": "unknown", "value": None, "codes": [], "error": str(exc)}
            else:
                jp_missing_newest_probe = {"status": "ok", "value": 0, "codes": [], "error": None}
        else:
            jp_missing_newest_probe = {
                "status": "unknown",
                "value": None,
                "codes": [],
                "error": remote_probe.get("error"),
            }

        empty_decks_probe = _probe_count(
            cursor,
            """
            SELECT COUNT(*) FROM imported_decks
            WHERE card_list IS NULL OR card_list = '' OR card_list = '[]'
            """,
        )
        jp_deck_total_probe = _probe_total(cursor, "SELECT COUNT(*) FROM imported_decks")
        # P1-17: Strictly count JP/DJ decks; NEVER substitute jp_deck_total (which mixes DE) when 0!
        jp_deck_local_probe = _probe_total(
            cursor,
            "SELECT COUNT(*) FROM imported_decks WHERE COALESCE(source, 'jp') IN ('jp', 'DJ', 'dj')",
        )
        ll_deck_total_probe = _probe_total(cursor, "SELECT COUNT(*) FROM limitless_decks")
        ll_tournament_total_probe = _probe_total(cursor, "SELECT COUNT(*) FROM limitless_tournaments")
        ll_empty_decks_probe = _probe_count(
            cursor,
            """
            SELECT COUNT(*) FROM limitless_decks d
            WHERE NOT EXISTS (
                SELECT 1 FROM limitless_deck_cards c WHERE c.deck_id = d.deck_id
            )
            """,
        )
        if _db.has_table(conn, "limitless_deck_snapshots"):
            ll_partial_probe = _probe_count(
                cursor,
                """
                SELECT COUNT(DISTINCT deck_id) FROM limitless_deck_snapshots
                WHERE status <> 'published' OR COALESCE(gap_reason, '') <> ''
                """,
            )
        else:
            ll_partial_probe = {"status": "ok", "value": 0, "error": None}

        ll_unmapped_decks_probe = _probe_count(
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
        ll_unmapped_probe = _probe_count(
            cursor,
            """
            SELECT COUNT(*) FROM limitless_deck_cards
            WHERE language = 'jp'
              AND (local_tw_card_id IS NULL OR local_tw_card_id = '')
            """,
        )
        pending_bindings_probe = _probe_count(
            cursor,
            "SELECT COUNT(*) FROM card_locale_bindings WHERE status = 'pending'",
        )
        provisional_open_probe = _probe_count(
            cursor,
            "SELECT COUNT(*) FROM provisional_cards WHERE status IN ('pending', 'approved')",
        )

        # Compute shop lag only when BOTH remote source count and local JP count succeeded.
        if remote_probe["status"] == "ok" and jp_deck_local_probe["status"] == "ok":
            jp_lag_val = max(0, int(remote_probe["total"] or 0) - int(jp_deck_local_probe["value"] or 0))
            shop_lag_probe = {"status": "missing" if jp_lag_val > 0 else "ok", "value": jp_lag_val, "error": None}
        else:
            jp_lag_val = None
            shop_lag_probe = {
                "status": "unknown",
                "value": None,
                "error": remote_probe.get("error") or jp_deck_local_probe.get("error"),
            }

        probes = {
            "tw_empty_sets": {"status": tw_empty_probe["status"], "value": tw_empty_probe["count"], "error": tw_empty_probe["error"]},
            "tw_incomplete_cards": tw_incomplete_probe,
            "jp_empty_sets": {"status": jp_empty_probe["status"], "value": jp_empty_probe["count"], "error": jp_empty_probe["error"]},
            "jp_incomplete_cards": jp_incomplete_probe,
            "shop_remote": {k: v for k, v in remote_probe.items() if k != "newest_codes"},
            "jp_missing_newest": jp_missing_newest_probe,
            "shop_lag": shop_lag_probe,
            "empty_imported_decks": empty_decks_probe,
            "jp_deck_total": jp_deck_total_probe,
            "jp_deck_local": jp_deck_local_probe,
            "limitless_deck_total": ll_deck_total_probe,
            "limitless_tournament_total": ll_tournament_total_probe,
            "limitless_empty_decks": ll_empty_decks_probe,
            "limitless_partial_snapshots": ll_partial_probe,
            "limitless_unmapped_decks": ll_unmapped_decks_probe,
            "limitless_unmapped": ll_unmapped_probe,
            "pending_bindings": pending_bindings_probe,
            "provisional_open": provisional_open_probe,
        }
        unknown_probes = [name for name, p in probes.items() if p.get("status") == "unknown"]

        counts = {
            "tw_empty_sets": tw_empty_probe["count"],
            "tw_incomplete_cards": tw_incomplete_probe["value"],
            "jp_empty_sets": jp_empty_probe["count"],
            "jp_incomplete_cards": jp_incomplete_probe["value"],
            "jp_deck_total": jp_deck_total_probe["value"],
            "jp_deck_local": jp_deck_local_probe["value"],
            "jp_source_pages": remote_probe.get("pages"),
            "jp_source_est": remote_probe.get("total"),
            "jp_page1_count": remote_probe.get("per_page"),
            "jp_last_count": remote_probe.get("last_page_count"),
            "jp_lag": jp_lag_val,
            "jp_missing_newest": jp_missing_newest_probe["value"],
            "empty_imported_decks": empty_decks_probe["value"],
            "limitless_deck_total": ll_deck_total_probe["value"],
            "limitless_tournament_total": ll_tournament_total_probe["value"],
            "limitless_empty_decks": ll_empty_decks_probe["value"],
            "limitless_partial_snapshots": ll_partial_probe["value"],
            "limitless_unmapped_decks": ll_unmapped_decks_probe["value"],
            "limitless_unmapped": ll_unmapped_probe["value"],
            "pending_bindings": pending_bindings_probe["value"],
            "provisional_open": provisional_open_probe["value"],
        }

        issues = []
        if unknown_probes:
            issues.append(f"部分探針狀態未知（無法確認是否缺漏）：{', '.join(unknown_probes)}")
        if jp_missing_newest_probe["status"] == "missing":
            codes_sample = ", ".join(jp_missing_newest_probe.get("codes", [])[:5])
            issues.append(f"日文來源最新頁有 {jp_missing_newest_probe['value']} 副未入庫（例如 {codes_sample}）")
        if shop_lag_probe["status"] == "missing":
            issues.append(
                f"日文牌組庫少於來源：本地 {jp_deck_local_probe['value']} 副，來源 {remote_probe['total']} 副"
                f"（{remote_probe['pages']} 頁 × 首頁 {remote_probe['per_page']} + 末頁 {remote_probe['last_page_count']}）"
            )
        if empty_decks_probe["status"] == "missing":
            issues.append(f"日文牌組缺詳情／空牌表：{empty_decks_probe['value']} / {jp_deck_total_probe['value']} 副")
        if ll_empty_decks_probe["status"] == "missing":
            issues.append(f"Limitless 牌組沒有牌表：{ll_empty_decks_probe['value']} / {ll_deck_total_probe['value']} 副")
        if ll_partial_probe["status"] == "missing":
            issues.append(f"Limitless 牌組單語／模式缺口：{ll_partial_probe['value']} 副")
        if pending_bindings_probe["status"] == "missing":
            issues.append(f"自動對卡待批准：{pending_bindings_probe['value']} 筆")
        if tw_empty_probe["status"] == "missing":
            issues.append(f"中文系列未收錄卡牌：{tw_empty_probe['count']} 個（參考，唔會單靠呢項觸發狂爬）")
        if jp_empty_probe["status"] == "missing":
            issues.append(f"日文系列未收錄卡牌：{jp_empty_probe['count']} 個（參考，唔會單靠呢項觸發狂爬）")
        if provisional_open_probe["status"] == "missing":
            issues.append(f"未發售臨時卡待處理：{provisional_open_probe['value']} 張")

        repair_plan = _build_repair_plan(probes, counts)
        data_gen = compute_data_generation(cursor)

        report["counts"] = counts
        report["probes"] = probes
        report["unknown_probes"] = unknown_probes
        report["repair_plan"] = repair_plan
        report["data_generation"] = data_gen
        report["samples"] = {
            "tw_empty_sets": (tw_empty_probe["value"] or [])[:12],
            "jp_empty_sets": (jp_empty_probe["value"] or [])[:12],
        }
        report["issues"] = issues
        report["issue_count"] = len(issues)
        report["needs_repair"] = bool(repair_plan)
        report["status"] = "unknown" if unknown_probes else ("missing" if repair_plan or issues else "ok")
        report["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())

        has_009 = "data_generation" in _db.columns(conn, "data_health_reports")
        if has_009:
            cursor.execute(
                """
                INSERT INTO data_health_reports
                    (trigger, started_at, finished_at, summary_json, needs_repair,
                     acknowledged, repair_started, data_generation, probes_json, repair_plan_json)
                VALUES (%s, %s, %s, %s, %s, FALSE, FALSE, %s, %s::jsonb, %s::jsonb)
                RETURNING id
                """,
                (
                    trigger,
                    report["started_at"],
                    report["finished_at"],
                    json.dumps(report, ensure_ascii=False, default=str),
                    report["needs_repair"],
                    data_gen,
                    json.dumps(probes, ensure_ascii=False, default=str),
                    json.dumps(repair_plan, ensure_ascii=False, default=str),
                ),
            )
        else:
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
                    json.dumps(report, ensure_ascii=False, default=str),
                    report["needs_repair"],
                ),
            )
        row = cursor.fetchone()
        report["id"] = row["id"] if isinstance(row, dict) else row[0]
        conn.commit()
        _log(f"檢查完成：{report['issue_count']} 類缺漏（status={report['status']}）" if issues else "檢查完成：未發現缺漏")
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        report["error"] = str(exc)
        report["status"] = "unknown"
        _log(f"檢查失敗：{exc}")
        traceback.print_exc()
    finally:
        if conn:
            conn.close()

    HEALTH_STATE.update({
        "running": False,
        "phase": "error" if report.get("error") else "ready",
        "progress": 100 if not report.get("error") else 0,
        "report": report,
    })
    return report


def _row_to_report(row: dict) -> dict:
    data = dict(row)
    try:
        summary = json.loads(data.get("summary_json") or "{}")
    except Exception:
        summary = {}
    summary["id"] = data.get("id")
    summary["acknowledged"] = bool(data.get("acknowledged"))
    summary["repair_started"] = bool(data.get("repair_started"))
    if data.get("data_generation"):
        summary["data_generation"] = data["data_generation"]
    if data.get("probes_json"):
        summary.setdefault("probes", data["probes_json"])
    if data.get("repair_plan_json") is not None:
        summary["repair_plan"] = data["repair_plan_json"]
    return summary


def load_report(report_id: int) -> dict | None:
    conn = database.get_db_connection()
    if not conn:
        return None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM data_health_reports WHERE id = %s", (int(report_id),))
        row = cursor.fetchone()
        return _row_to_report(row) if row else None
    except Exception:
        return None
    finally:
        conn.close()


def latest_report() -> dict | None:
    conn = database.get_db_connection()
    if not conn:
        return HEALTH_STATE.get("report")
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT * FROM data_health_reports
            ORDER BY id DESC
            LIMIT 1
            """
        )
        row = cursor.fetchone()
        if not row:
            return None
        summary = _row_to_report(row)
        HEALTH_STATE["report"] = summary
        return summary
    except Exception:
        return None
    finally:
        conn.close()


def acknowledge(report_id: int | None = None) -> tuple[bool, dict | str]:
    """Mark report acknowledged; returns (False, error) if DB error or report not found."""
    conn = database.get_db_connection()
    if not conn:
        return False, "Database unavailable"
    try:
        cursor = conn.cursor()
        if report_id is not None:
            cursor.execute(
                "UPDATE data_health_reports SET acknowledged = TRUE WHERE id = %s RETURNING *",
                (int(report_id),),
            )
        else:
            cursor.execute(
                """
                UPDATE data_health_reports
                SET acknowledged = TRUE
                WHERE id = (
                    SELECT id FROM data_health_reports
                    ORDER BY id DESC LIMIT 1
                )
                RETURNING *
                """
            )
        row = cursor.fetchone()
        if not row:
            conn.rollback()
            return False, "Report not found"
        conn.commit()
        updated = _row_to_report(row)
        if HEALTH_STATE.get("report") and HEALTH_STATE["report"].get("id") == updated.get("id"):
            HEALTH_STATE["report"] = updated
        return True, updated
    except Exception as exc:
        conn.rollback()
        return False, str(exc)
    finally:
        conn.close()


def _mark_repair_started(report_id: int | None) -> None:
    if not report_id:
        return
    conn = database.get_db_connection()
    if not conn:
        return
    try:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE data_health_reports SET repair_started = TRUE WHERE id = %s",
            (int(report_id),),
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
        has_snaps = _db.has_table(conn, "limitless_deck_snapshots")
        if has_snaps:
            cursor.execute(
                """
                SELECT deck_id FROM (
                    SELECT d.deck_id FROM limitless_decks d
                    WHERE NOT EXISTS (SELECT 1 FROM limitless_deck_cards c WHERE c.deck_id = d.deck_id)
                    UNION
                    SELECT s.deck_id FROM limitless_deck_snapshots s
                    WHERE s.status <> 'published' OR COALESCE(s.gap_reason, '') <> ''
                ) todo
                ORDER BY deck_id
                LIMIT %s
                """,
                (limit,),
            )
        else:
            cursor.execute(
                """
                SELECT d.deck_id FROM limitless_decks d
                WHERE NOT EXISTS (SELECT 1 FROM limitless_deck_cards c WHERE c.deck_id = d.deck_id)
                ORDER BY d.deck_id
                LIMIT %s
                """,
                (limit,),
            )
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
            if update_deck(deck_id)["success"]:
                filled += 1
            else:
                failed += 1
        except jobs.Fenced:
            raise
        except Exception as exc:
            failed += 1
            _log(f"{deck_id} 失敗：{exc}")
    return filled, failed


def start_scan_job(*, trigger: str = "manual", background: bool = True, **claim):
    def work():
        report = scan_database(trigger=trigger)
        if report.get("error"):
            return jobs.result(failed=1, report=report, message=report["error"])
        return jobs.result(
            updated=1,
            report=report,
            report_id=report.get("id"),
            message=f"健康檢查完成（status={report.get('status')}）",
        )
    return jobs.run("data_health.scan", "decks:all", work, background=background,
                    trigger_source=trigger, params={"trigger": trigger}, **claim)


def start_repair(report=None, *, report_id: int | None = None, expected_generation: str | None = None,
                 background: bool = True, **claim):
    """Bind repair to exact report_id & data_generation, executing ONLY its missing-gap subtasks."""
    target = report
    if report_id is not None:
        if isinstance(report_id, bool) or not str(report_id).isdecimal():
            raise ValueError("Invalid report_id")
        target = load_report(int(report_id))
        if not target:
            raise ValueError(f"Unknown report_id: {report_id}")
    if target and expected_generation:
        cur_gen = current_data_generation()
        if target.get("data_generation") and target["data_generation"] != expected_generation:
            raise ValueError("Report data_generation mismatch; please re-scan")
        if cur_gen and cur_gen != expected_generation:
            raise ValueError("Stale report: database changed since scan; please re-scan")

    params = {
        "report_id": (target or {}).get("id") if target else report_id,
        "data_generation": expected_generation or ((target or {}).get("data_generation") if target else ""),
    }
    return jobs.run(
        "data_health.repair",
        "decks:all",
        lambda: _run_repair(target or latest_report() or {}),
        background=background,
        trigger_source="repair",
        params=params,
        **claim,
    )


def _run_repair(report: dict):
    from services.deck_importer.deck_updater import shop_stage

    HEALTH_STATE.update(running=True, repairing=True, phase="repairing", progress=1)
    try:
        report_id = report.get("id")
        _mark_repair_started(report_id)

        # Verify report data_generation still matches if present.
        expected_gen = report.get("data_generation")
        if expected_gen:
            cur_gen = current_data_generation()
            if cur_gen and cur_gen != expected_gen:
                raise RuntimeError("Stale health report: data_generation changed; re-scan required")

        before_counts = dict(report.get("counts") or {})
        plan = list(report.get("repair_plan") or [])
        # Legacy reports without repair_plan_json: derive conservatively from counts.
        if not plan and report.get("needs_repair") and "repair_plan" not in report:
            plan = _build_repair_plan(report.get("probes") or {}, before_counts)

        executed_tasks = []
        inserted = updated = unchanged = quarantined = failed = pending = 0
        messages = []

        for step in plan:
            jobs.checkpoint()
            task = step.get("task") if isinstance(step, dict) else str(step)
            if task == "shop_full":
                res = shop_stage("full", 4)
                executed_tasks.append("shop_full")
                inserted += res["committed_inserted"]
                updated += res["committed_updated"]
                unchanged += res["verified_unchanged"]
                quarantined += res["quarantined_count"]
                failed += res["failed_count"]
                pending += res["pending_count"]
                messages.append(f"shop_full: {res['message']}")
            elif task == "shop_daily":
                res = shop_stage("daily", 3)
                executed_tasks.append("shop_daily")
                inserted += res["committed_inserted"]
                updated += res["committed_updated"]
                unchanged += res["verified_unchanged"]
                quarantined += res["quarantined_count"]
                failed += res["failed_count"]
                pending += res["pending_count"]
                messages.append(f"shop_daily: {res['message']}")
            elif task == "shop_detail_backfill":
                res = shop_stage("detail_backfill", 3)
                executed_tasks.append("shop_detail_backfill")
                inserted += res["committed_inserted"]
                updated += res["committed_updated"]
                unchanged += res["verified_unchanged"]
                quarantined += res["quarantined_count"]
                failed += res["failed_count"]
                pending += res["pending_count"]
                messages.append(f"shop_detail_backfill: {res['message']}")
            elif task == "limitless_fill":
                filled, ll_failed = _fill_limitless_empty_decks(limit=80)
                executed_tasks.append("limitless_fill")
                updated += filled
                failed += ll_failed
                messages.append(f"Limitless 補回 {filled}，失敗 {ll_failed}")

        HEALTH_STATE["progress"] = 85
        verification = scan_database(trigger="post_repair")
        after_counts = dict(verification.get("counts") or {})
        delta = {}
        for key in set(before_counts) | set(after_counts):
            b, a = before_counts.get(key), after_counts.get(key)
            if isinstance(b, int) and isinstance(a, int) and a != b:
                delta[key] = a - b

        return jobs.result(
            inserted=inserted,
            updated=updated,
            unchanged=unchanged,
            quarantined=quarantined,
            failed=failed + int(bool(verification.get("error"))),
            pending=pending,
            source_report_id=report_id,
            report_id=verification.get("id"),
            executed_tasks=executed_tasks,
            before_counts=before_counts,
            after_counts=after_counts,
            delta=delta,
            message="；".join(messages) if messages else "無需修復項目",
        )
    except Exception:
        HEALTH_STATE["phase"] = "error"
        raise
    finally:
        HEALTH_STATE.update(running=False, repairing=False, progress=100)
        if HEALTH_STATE.get("phase") != "error":
            HEALTH_STATE["phase"] = "ready"


def run_startup_scan() -> None:
    time.sleep(8)
    try:
        scan_database(trigger="startup")
    except Exception as exc:
        print(f">>> [Data Health] startup scan failed: {exc}", flush=True)
        traceback.print_exc()
