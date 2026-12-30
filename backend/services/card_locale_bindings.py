"""JP/EN 來源卡 → 繁中卡 的本地綁定。

第一次可以打 TCGDex；結果寫入 card_locale_bindings。
之後同一 source_key（系列+編號，不是純卡名）只讀本地。
Admin 可批准、否決或手動改綁。
"""
from __future__ import annotations

from datetime import datetime

from .card_identity._db import as_dict, execute, has_table
from .card_identity.keys import normalize_set_code, normalize_set_number


def source_key(lang: str | None, set_code: str | None, set_number: str | None) -> str | None:
    lang = (lang or "jp").strip().lower() or "jp"
    code, number = normalize_set_code(set_code), normalize_set_number(set_number)
    if not code or number in ("", "0"):
        return None
    return f"{lang}|{code}|{number}"


def _row_to_dict(row) -> dict | None:
    if not row:
        return None
    item = dict(row)
    for key in ("created_at", "reviewed_at"):
        if item.get(key):
            item[key] = str(item[key])
    return item


def get_binding(cursor, key: str | None) -> dict | None:
    if not key:
        return None
    if not has_table(cursor.connection, 'card_locale_bindings'):
        return None
    execute(cursor, "SELECT * FROM card_locale_bindings WHERE source_key = %s", (key,))
    row = cursor.fetchone()
    return _row_to_dict(as_dict(cursor, row)) if row else None


def upsert_binding(
    cursor,
    *,
    key: str,
    source_lang: str = "jp",
    source_set_code: str = "",
    source_set_number: str = "",
    source_name: str = "",
    tw_card_id: str | None = None,
    tw_name: str = "",
    tw_set_code: str = "",
    tw_set_number: str = "",
    status: str = "pending",
    method: str = "auto",
    context: str = "",
    logical_card_key: str | None = None,
    printing_id: str | None = None,
) -> None:
    """Keep pre-006 calls valid and never undo a reviewed decision on an automatic refresh."""
    fields = ['source_key', 'source_lang', 'source_set_code', 'source_set_number', 'source_name',
              'tw_card_id', 'tw_name', 'tw_set_code', 'tw_set_number', 'status', 'method', 'context']
    values = [key, source_lang, source_set_code, source_set_number, source_name,
              tw_card_id, tw_name, tw_set_code, tw_set_number, status, method, context]
    if logical_card_key or printing_id:
        fields.extend(['logical_card_key', 'printing_id'])
        values.extend([logical_card_key, printing_id])
    updates = ', '.join(f"{col} = COALESCE(NULLIF(excluded.{col}, ''), card_locale_bindings.{col})"
                        for col in fields[4:])
    execute(cursor, f"""
        INSERT INTO card_locale_bindings ({', '.join(fields)})
        VALUES ({', '.join(['%s'] * len(fields))})
        ON CONFLICT (source_key) DO UPDATE SET {updates}, updated_at = CURRENT_TIMESTAMP
        WHERE COALESCE(card_locale_bindings.status, '') NOT IN ('approved', 'rejected')
    """, tuple(values))


def list_bindings(status: str | None = None, limit: int = 100) -> list[dict]:
    import database
    conn = database.get_db_connection()
    if not conn:
        return []
    try:
        cursor = conn.cursor()
        if status:
            cursor.execute(
                """
                SELECT * FROM card_locale_bindings
                WHERE status = %s
                ORDER BY updated_at DESC NULLS LAST, id DESC
                LIMIT %s
                """,
                (status, limit),
            )
        else:
            cursor.execute(
                """
                SELECT * FROM card_locale_bindings
                ORDER BY
                    CASE status WHEN 'pending' THEN 0 WHEN 'unresolved' THEN 1 ELSE 2 END,
                    updated_at DESC NULLS LAST
                LIMIT %s
                """,
                (limit,),
            )
        rows = [_row_to_dict(row) for row in cursor.fetchall()]
        for item in rows:
            tw_file = ""
            jp_file = ""
            if item.get("tw_card_id"):
                cursor.execute("SELECT image_file FROM cards WHERE card_id = %s", (item["tw_card_id"],))
                found = cursor.fetchone()
                if found:
                    tw_file = found.get("image_file") or ""
            cursor.execute(
                """
                SELECT image_file FROM jp_cards
                WHERE name = %s
                   OR (
                        LOWER(COALESCE(set_code,'')) = LOWER(%s)
                    AND split_part(COALESCE(set_number,''), '/', 1) = split_part(%s, '/', 1)
                   )
                ORDER BY CASE WHEN COALESCE(image_file,'') <> '' THEN 0 ELSE 1 END
                LIMIT 1
                """,
                (item.get("source_name") or "", item.get("source_set_code") or "", item.get("source_set_number") or ""),
            )
            found = cursor.fetchone()
            if found:
                jp_file = found.get("image_file") or ""
            item["tw_image_url"] = f"/images/{tw_file}" if tw_file else ""
            item["jp_image_url"] = (jp_file if jp_file.startswith(("http://", "https://"))
                                    else f"/images_jp/{jp_file}" if jp_file else "")
        return rows
    except Exception:
        return []
    finally:
        conn.close()


def review_binding(binding_id: int, *, action: str, tw_card_id: str | None = None, reviewer: str = "") -> tuple[bool, str]:
    import database
    conn = database.get_db_connection()
    if not conn:
        return False, "Database unavailable"
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM card_locale_bindings WHERE id = %s", (binding_id,))
        row = cursor.fetchone()
        if not row:
            return False, "找不到這筆綁定"
        status = "approved" if action == "approve" else "rejected" if action == "reject" else "approved"
        new_tw = tw_card_id or row.get("tw_card_id")
        tw_meta = {"name": row.get("tw_name"), "set_code": row.get("tw_set_code"), "set_number": row.get("tw_set_number")}
        if new_tw:
            cursor.execute(
                "SELECT name, set_code, set_number FROM cards WHERE card_id = %s",
                (new_tw,),
            )
            found = cursor.fetchone()
            if found:
                tw_meta = dict(found)
        cursor.execute(
            """
            UPDATE card_locale_bindings
            SET status = %s,
                tw_card_id = %s,
                tw_name = %s,
                tw_set_code = %s,
                tw_set_number = %s,
                method = 'admin',
                reviewed_at = %s,
                reviewed_by = %s,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (
                status,
                new_tw,
                tw_meta.get("name") or "",
                tw_meta.get("set_code") or "",
                tw_meta.get("set_number") or "",
                datetime.utcnow(),
                reviewer,
                binding_id,
            ),
        )
        if status == "approved" and new_tw:
            if 'printing_id' in row and has_table(conn, 'card_printings'):
                cursor.execute("""
                    UPDATE card_locale_bindings SET (logical_card_key, printing_id) = (
                        SELECT logical_card_key, printing_id FROM card_printings
                        WHERE region = 'tw' AND legacy_card_id = %s LIMIT 1
                    ) WHERE id = %s
                """, (new_tw, binding_id))
            cursor.execute(
                """
                UPDATE limitless_deck_cards
                SET local_tw_card_id = %s
                WHERE LOWER(COALESCE(set_code,'')) = LOWER(%s)
                  AND split_part(COALESCE(set_number,''), '/', 1) = split_part(%s, '/', 1)
                """,
                (new_tw, row.get("source_set_code") or "", row.get("source_set_number") or "0"),
            )
        conn.commit()
        return True, "已更新"
    except Exception as exc:
        conn.rollback()
        return False, str(exc)
    finally:
        conn.close()
