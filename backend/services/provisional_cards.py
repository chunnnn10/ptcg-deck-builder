"""
未發售卡：admin 上傳圖片 → AI 結構化 → 臨時入 cards。
正式版爬蟲寫入同名卡時，取代臨時卡並 remap 牌組。
"""
from __future__ import annotations

import json
import os
import re
import uuid
from contextlib import contextmanager
from typing import Any

import config
import database
from services.card_identity import _db
from services.card_identity.hooks import local_identity, try_hub


def normalize_card_name(value: str | None) -> str:
    text = re.sub(r"\s+", "", str(value or ""))
    text = text.replace("（", "(").replace("）", ")")
    return text.lower()


def _parse_json_object(text: str) -> dict:
    raw = str(text or "").strip()
    if not raw:
        return {}
    raw = raw.replace("```json", "```").strip()
    if "```" in raw:
        parts = raw.split("```")
        raw = parts[1] if len(parts) > 1 else raw
    match = re.search(r"\{.*\}", raw, re.S)
    if match:
        raw = match.group(0)
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def extract_from_image(image_bytes: bytes, mime: str = "image/jpeg") -> dict:
    import base64
    from services.ai_assistant.client import chat_completion

    encoded = base64.b64encode(image_bytes).decode("ascii")
    prompt = (
        "這是一張尚未正式收錄資料庫的寶可夢 TCG 卡片圖。"
        "請只輸出 JSON，不要解釋。欄位："
        '{"name":"中文名或圖上主標題","japanese_name":"日文名若有",'
        '"english_name":"英文名若有","card_type":"Pokémon|Trainer|Energy",'
        '"sub_type":"Basic|Stage 1|Stage 2|Item|Supporter|Stadium|Tool|Special|Basic Energy",'
        '"hp":0,"element_type":"Grass|Fire|Water|Lightning|Psychic|Fighting|Darkness|Metal|Fairy|Dragon|Colorless",'
        '"rarity":"","set_code":"","set_number":"","description":"訓練家或能量效果",'
        '"skills":[{"type":"ability|attack","name":"","cost":["Fire"],"damage":"","effect":""}]}'
        "cost 用英文屬性。看不到的欄位用空字串或 0。"
    )
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}},
        ],
    }]
    content = chat_completion(messages, temperature=0.1, role="vision")
    parsed = _parse_json_object(content)
    if not parsed:
        raise ValueError("AI 未能從圖片抽出卡牌資料")
    parsed["raw_ai_text"] = content
    return parsed


def _next_temp_id(cursor) -> str:
    token = uuid.uuid4().hex[:10]
    return f"prov_{token}"


def save_provisional(parsed: dict, image_filename: str, created_by: str | None = None, approve: bool = True) -> dict:
    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError("Database unavailable")
    try:
        cursor = conn.cursor()
        temp_id = _next_temp_id(cursor)
        name = str(parsed.get("name") or "").strip() or temp_id
        card_type = parsed.get("card_type") or "Trainer"
        if card_type not in ("Pokémon", "Trainer", "Energy"):
            card_type = "Trainer"
        skills = parsed.get("skills") or []
        if isinstance(skills, str):
            try:
                skills = json.loads(skills)
            except Exception:
                skills = []
        status = "approved" if approve else "pending"
        cursor.execute(
            """
            INSERT INTO provisional_cards (
                temp_card_id, name, japanese_name, english_name, card_type, sub_type,
                hp, element_type, skills_json, rarity, set_code, set_number,
                description, image_file, raw_ai_json, status, created_by
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING id
            """,
            (
                temp_id,
                name,
                parsed.get("japanese_name") or "",
                parsed.get("english_name") or "",
                card_type,
                parsed.get("sub_type") or "",
                int(parsed.get("hp") or 0) or None,
                parsed.get("element_type") or "",
                json.dumps(skills, ensure_ascii=False),
                parsed.get("rarity") or "",
                parsed.get("set_code") or "",
                str(parsed.get("set_number") or ""),
                parsed.get("description") or "",
                image_filename,
                json.dumps(parsed, ensure_ascii=False),
                status,
                created_by or "",
            ),
        )
        if approve:
            cursor.execute(
                """
                INSERT INTO cards (
                    card_id, image_file, card_type, name, sub_type, hp, element_type,
                    skills_json, rarity, set_code, set_number, japanese_name, description,
                    source
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'provisional')
                ON CONFLICT (card_id) DO UPDATE SET
                    name = EXCLUDED.name,
                    image_file = EXCLUDED.image_file,
                    card_type = EXCLUDED.card_type,
                    sub_type = EXCLUDED.sub_type,
                    hp = EXCLUDED.hp,
                    element_type = EXCLUDED.element_type,
                    skills_json = EXCLUDED.skills_json,
                    source = 'provisional'
                """,
                (
                    temp_id,
                    image_filename,
                    card_type,
                    name,
                    parsed.get("sub_type") or "",
                    int(parsed.get("hp") or 0) or None,
                    parsed.get("element_type") or "",
                    json.dumps(skills, ensure_ascii=False),
                    parsed.get("rarity") or "",
                    parsed.get("set_code") or "",
                    str(parsed.get("set_number") or ""),
                    parsed.get("japanese_name") or "",
                    parsed.get("description") or "",
                ),
            )

        def record(hub):
            # Use only persisted fields, not arbitrary IDs or keys from the AI payload.
            row = _db.one(conn, 'SELECT * FROM provisional_cards WHERE temp_card_id=%s', temp_id)
            if row:
                hub.upsert_card_record({**row, 'card_id': temp_id}, region='prov')

        try_hub(conn, record)
        conn.commit()
        return {
            "temp_card_id": temp_id,
            "name": name,
            "card_type": card_type,
            "status": status,
            "image_file": image_filename,
            "parsed": parsed,
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_provisional(limit: int = 100) -> list[dict]:
    conn = database.get_db_connection()
    if not conn:
        return []
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT * FROM provisional_cards
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (limit,),
        )
        rows = []
        for row in cursor.fetchall():
            item = dict(row)
            if item.get("created_at"):
                item["created_at"] = str(item["created_at"])
            rows.append(item)
        return rows
    except Exception as exc:
        # 唔可以靜默吞錯：壞 query 同「冇資料」必須分得開。
        print(f">>> [Provisional] list_provisional failed: {exc}", flush=True)
        return []
    finally:
        conn.close()


def _remap_json_card_ids(payload: Any, mapping: dict[str, str]) -> tuple[Any, int]:
    changed = 0
    if isinstance(payload, list):
        out = []
        for item in payload:
            new_item, delta = _remap_json_card_ids(item, mapping)
            changed += delta
            out.append(new_item)
        return out, changed
    if isinstance(payload, dict):
        out = dict(payload)
        for key in ("card_id", "id", "local_card_id", "local_tw_card_id"):
            value = str(out.get(key) or "")
            if value in mapping:
                out[key] = mapping[value]
                changed += 1
        for key, value in payload.items():
            if isinstance(value, (list, dict)) or (
                key in ("content", "content_json", "deck", "cards") and isinstance(value, str)
            ):
                nested, delta = _remap_json_card_ids(value, mapping)
                if delta:
                    out[key] = nested
                    changed += delta
        return out, changed
    if isinstance(payload, str):
        try:
            parsed = json.loads(payload)
        except Exception:
            return payload, 0
        if not isinstance(parsed, (list, dict)):
            return payload, 0
        nested, changed = _remap_json_card_ids(parsed, mapping)
        return json.dumps(nested, ensure_ascii=False), changed
    return payload, 0


@contextmanager
def _optional_table(cursor):
    """Older deployments may lack a table (notably pgvector). Never undo other remaps."""
    cursor.execute("SAVEPOINT provisional_optional")
    try:
        yield
    except Exception as exc:
        cursor.execute("ROLLBACK TO SAVEPOINT provisional_optional")
        if getattr(exc, "pgcode", None) != "42P01":  # undefined_table
            raise
    finally:
        cursor.execute("RELEASE SAVEPOINT provisional_optional")


def _remap_stored_decks(cursor, mapping: dict[str, str]) -> int:
    """只載入／更新真正引用被取代臨時 id 嘅行，避免全表掃描。

    SQL LIKE 只做粗篩（臨時 id 內嘅 `_` 係 LIKE 通配符，會多撈少量無關行），
    權威判斷仍然交由 _remap_json_card_ids 做，唔會改變儲存格式或結果。
    """
    changed_total = 0
    temp_ids = [str(tid) for tid in mapping if str(tid)]
    if not temp_ids:
        return 0
    like_patterns = [f"%{tid}%" for tid in temp_ids]
    for table, column, id_col in (
        ("user_workspace", "content", "id"),
        ("decks", "content", "id"),
        ("user_workspace_timeline", "content_json", "id"),
    ):
        with _optional_table(cursor):
            cursor.execute(
                f"SELECT {id_col}, {column} FROM {table} WHERE {column}::text LIKE ANY(%s) FOR UPDATE",
                (like_patterns,),
            )
            for row in cursor.fetchall():
                new_content, changed = _remap_json_card_ids(row.get(column), mapping)
                if changed:
                    cursor.execute(
                        f"UPDATE {table} SET {column} = %s WHERE {id_col} = %s",
                        (new_content if isinstance(new_content, str) else json.dumps(new_content, ensure_ascii=False), row[id_col]),
                    )
                    changed_total += changed
    return changed_total


def replace_if_official_match(official_name: str | None, official_card_id: str | None) -> dict:
    """當正式卡寫入時，用名稱取代仍生效嘅臨時卡。"""
    name = str(official_name or "").strip()
    official_id = str(official_card_id or "").strip()
    result = {"replaced": 0, "remapped": 0}
    if not name or not official_id or official_id.startswith("prov_"):
        return result

    conn = database.get_db_connection()
    if not conn:
        return result
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT temp_card_id, name, japanese_name, english_name
            FROM provisional_cards
            WHERE status IN ('pending', 'approved')
            FOR UPDATE
            """
        )
        mapping = {}
        target_norm = normalize_card_name(name)
        for row in cursor.fetchall():
            item = dict(row)
            names = [
                item.get("name"),
                item.get("japanese_name"),
                item.get("english_name"),
            ]
            if any(normalize_card_name(candidate) == target_norm and target_norm for candidate in names):
                mapping[item["temp_card_id"]] = official_id
        if not mapping:
            return result

        remapped = _remap_stored_decks(cursor, mapping)
        for temp_id, new_id in mapping.items():
            cursor.execute(
                """
                UPDATE provisional_cards
                SET status = 'replaced', replaced_by = %s
                WHERE temp_card_id = %s
                """,
                (new_id, temp_id),
            )
            cursor.execute(
                """
                UPDATE cards
                SET source = 'replaced', replaced_by = %s
                WHERE card_id = %s
                """,
                (new_id, temp_id),
            )
            with _optional_table(cursor):
                # Preserve the official review if both cards already have the same tag.
                cursor.execute(
                    """DELETE FROM card_role_tags p USING card_role_tags official
                       WHERE p.card_id = %s AND official.card_id = %s
                         AND p.role = official.role AND p.params IS NOT DISTINCT FROM official.params""",
                    (temp_id, new_id),
                )
                cursor.execute("UPDATE card_role_tags SET card_id = %s WHERE card_id = %s", (new_id, temp_id))

            affected_decks = []
            with _optional_table(cursor):
                cursor.execute(
                    """UPDATE limitless_deck_cards SET local_tw_card_id = %s
                       WHERE local_tw_card_id = %s RETURNING deck_id""",
                    (new_id, temp_id),
                )
                affected_decks = [row["deck_id"] for row in cursor.fetchall()]
            with _optional_table(cursor):
                # Embeddings encode text, so renaming their IDs would keep stale vectors.
                # Deck metadata can contain names only; also use the affected deck IDs.
                cursor.execute(
                    """DELETE FROM ai_embeddings
                       WHERE (source_type = 'card' AND language = 'tw' AND source_id IN (%s, %s))
                          OR (source_type = 'meta_deck' AND source_id = ANY(%s))
                          OR strpos(metadata::text, %s) > 0""",
                    (temp_id, new_id, affected_decks, temp_id),
                )

        def promote(hub):
            # The official row may predate 006, even if the temporary card doesn't.
            local_identity(hub, official_id)
            for temp_id in mapping:
                hub.replace_provisional_identity(temp_id, official_id)

        try_hub(conn, promote)
        conn.commit()
        result["replaced"] = len(mapping)
        result["remapped"] = remapped
        if mapping:
            print(f">>> [Provisional] replaced {mapping} with {official_id}", flush=True)
        return result
    except Exception as exc:
        conn.rollback()
        print(f">>> [Provisional] replace failed: {exc}", flush=True)
        return result
    finally:
        conn.close()
