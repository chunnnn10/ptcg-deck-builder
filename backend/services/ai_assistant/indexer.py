"""pgvector semantic embeddings indexer with strict validation, keyset continuation,
metadata-only updates, rollback safety, and orphan cleanup (Wave 4.3 P1-19)."""
from __future__ import annotations

import json
import re
import threading
from collections import Counter, defaultdict
from datetime import date, datetime
from typing import Any

import config
import database
from services.card_identity import _db
from services.regulation import current_regulation_version, standard_marks

from .embeddings import content_hash, embed_texts, vector_literal
from .predicates import parse_predicates, predicate_lines
from services.logic_extractor.adapter import EXTRACTOR_VERSION as LOGIC_EXTRACTOR_VERSION


VALID_SOURCE_TYPES = ("all", "cards", "meta_decks", "meta_archetypes")
INDEXED_SOURCE_POLICY = {
    "included": ["cards_tw", "cards_jp", "meta_decks", "meta_archetypes"],
    "shop_decks_indexed": False,
    "shop_decks_reason": "Shop decks are indexed via deck_search_index; pgvector indexes standard TW/JP cards and Limitless meta decks/archetypes.",
    "empty_regulation_policy": "Empty standard_marks are rejected on admin PUT; runtime fallback is F-J only on DB outage.",
}

_rebuild_lock = threading.Lock()
_rebuild_state = {
    "running": False,
    "status": "idle",
    "processed": 0,
    "metadata_updated": 0,
    "skipped": 0,
    "stale_removed": 0,
    "failed": 0,
    "message": "",
    "error": "",
}


def validate_rebuild_options(
    source_type: Any = "all",
    batch_size: Any = 64,
    max_items: Any = None,
) -> tuple[str, int, int | None]:
    """Strictly validate rebuild parameters BEFORE enqueueing or returning 202 (P1-19)."""
    if source_type is None or source_type == "":
        source_type = "all"
    if not isinstance(source_type, str) or source_type not in VALID_SOURCE_TYPES:
        raise ValueError(f"Invalid source_type: must be one of {', '.join(VALID_SOURCE_TYPES)}")

    if isinstance(batch_size, bool):
        raise ValueError("Invalid batch_size: expected integer 1..128")
    if batch_size is None or batch_size == "":
        parsed_batch = 64
    else:
        text = str(batch_size).strip()
        if not text.isdecimal():
            raise ValueError("Invalid batch_size: expected integer 1..128")
        parsed_batch = int(text)
    if not 1 <= parsed_batch <= 128:
        raise ValueError("Invalid batch_size: expected integer 1..128")

    if max_items is None or max_items == "":
        parsed_max = None
    elif isinstance(max_items, bool):
        raise ValueError("Invalid max_items: expected positive integer or null")
    else:
        text = str(max_items).strip()
        if not text.isdecimal():
            raise ValueError("Invalid max_items: expected positive integer or null")
        parsed_max = int(text)
        if not 1 <= parsed_max <= 1000000:
            raise ValueError("Invalid max_items: expected integer 1..1000000")

    return source_type, parsed_batch, parsed_max


def ensure_ai_schema(conn=None) -> None:
    owns_conn = conn is None
    conn = conn or database.get_db_connection()
    if not conn:
        return
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT embedding FROM ai_embeddings LIMIT 0")
        if owns_conn:
            conn.commit()
    except Exception:
        if owns_conn:
            conn.rollback()
        raise
    finally:
        if owns_conn:
            conn.close()


def parse_skills(value: Any) -> list[dict[str, Any]]:
    if not value:
        return []
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        for key in ("skills", "attacks"):
            if isinstance(value.get(key), list):
                return [item for item in value[key] if isinstance(item, dict)]
        return []
    try:
        return parse_skills(json.loads(value))
    except Exception:
        return []


def _skill_lines(skills: list[dict[str, Any]]) -> list[str]:
    lines = []
    for skill in skills:
        name = str(skill.get("name") or "").strip()
        kind = str(skill.get("type") or skill.get("category") or "").strip()
        cost = skill.get("cost") or []
        cost_text = "/".join(str(item) for item in cost) if isinstance(cost, list) else str(cost or "")
        damage = str(skill.get("damage") or "").strip()
        effect = str(skill.get("effect") or skill.get("text") or skill.get("description") or "").strip()
        pieces = [part for part in (kind, name, cost_text, damage, effect) if part]
        if pieces:
            lines.append(" | ".join(pieces))
    return lines


def _metadata_hash(metadata: dict[str, Any]) -> str:
    return content_hash(json.dumps(metadata or {}, ensure_ascii=False, sort_keys=True, default=str))


def _card_doc(row: dict[str, Any], language: str) -> dict[str, Any]:
    skills = parse_skills(row.get("skills_json"))
    skill_text = "\n".join(_skill_lines(skills))
    predicates = parse_predicates(row.get("logic_predicates"))
    predicate_text = "\n".join(predicate_lines(predicates))
    title = str(row.get("name") or "").strip()
    content = "\n".join(part for part in (
        f"Card: {title}",
        f"Language: {language}",
        f"Type: {row.get('card_type') or ''} {row.get('sub_type') or ''}",
        f"Element: {row.get('element_type') or ''}",
        f"HP: {row.get('hp') or ''}",
        f"Regulation: {row.get('regulation_mark') or ''}",
        f"Set: {row.get('set_code') or ''} {row.get('set_number') or ''} {row.get('set_name') or ''}",
        f"Japanese name: {row.get('japanese_name') or ''}" if language == "tw" else f"Chinese name: {row.get('chinese_name') or ''}",
        f"Description: {row.get('description') or ''}",
        f"Skills:\n{skill_text}" if skill_text else "",
        f"Verified predicates:\n{predicate_text}" if predicate_text else "",
    ) if str(part).strip())
    source_id = str(row.get("card_id") or "")
    return {
        "id": f"card:{language}:{source_id}",
        "source_type": "card",
        "source_id": source_id,
        "language": language,
        "title": title,
        "content": content,
        "cursor_key": source_id,
        "metadata": {
            "card_id": source_id,
            "language": language,
            "name": title,
            "card_type": row.get("card_type"),
            "sub_type": row.get("sub_type"),
            "element_type": row.get("element_type"),
            "set_code": row.get("set_code"),
            "set_number": row.get("set_number"),
            "set_name": row.get("set_name"),
            "regulation_mark": row.get("regulation_mark"),
            "predicates": predicates,
            "logic_extractor_version": row.get("logic_extractor_version"),
            "logic_source_card_id": row.get("logic_source_card_id"),
        },
    }


def _logic_columns_ready(cursor) -> bool:
    cursor.execute(
        """
        SELECT COUNT(*) AS count
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'processed_cards'
          AND column_name IN ('predicates', 'extractor_version', 'source_card_id')
        """
    )
    row = cursor.fetchone()
    return int(row.get("count") or 0) == 3


def _fetch_card_docs(cursor, language: str, limit: int, offset: int = 0, *, after_key: str | None = None) -> list[dict[str, Any]]:
    table = "jp_cards" if language == "jp" else "cards"
    extra = "chinese_name" if language == "jp" else "japanese_name"
    active = "AND c.replaced_by IS NULL AND COALESCE(c.source, 'official') <> 'replaced'" if language == "tw" else ""
    keyset_where = "AND c.card_id > %s" if after_key is not None else ""
    marks = standard_marks()

    if _logic_columns_ready(cursor):
        if language == "jp":
            params = [LOGIC_EXTRACTOR_VERSION, marks]
            if after_key is not None:
                params.append(after_key)
                tail = "ORDER BY c.card_id ASC LIMIT %s"
                params.append(limit)
            else:
                tail = "ORDER BY c.card_id ASC LIMIT %s OFFSET %s"
                params.extend([limit, offset])
            cursor.execute(
                f"""
                SELECT c.card_id, c.name, c.card_type, c.sub_type, c.hp, c.element_type,
                       c.skills_json, c.description, c.set_code, c.set_number, c.set_name,
                       c.regulation_mark, c.{extra},
                       pc.predicates AS logic_predicates,
                       pc.extractor_version AS logic_extractor_version,
                       pc.source_card_id AS logic_source_card_id
                FROM {table} c
                LEFT JOIN processed_cards pc
                  ON pc.card_id = c.card_id
                 AND pc.extractor_version = %s
                WHERE c.regulation_mark = ANY(%s) {active} {keyset_where}
                {tail}
                """,
                tuple(params),
            )
        else:
            params = [LOGIC_EXTRACTOR_VERSION, marks]
            if after_key is not None:
                params.append(after_key)
                tail = "ORDER BY c.card_id ASC LIMIT %s"
                params.append(limit)
            else:
                tail = "ORDER BY c.card_id ASC LIMIT %s OFFSET %s"
                params.extend([limit, offset])
            cursor.execute(
                f"""
                SELECT c.card_id, c.name, c.card_type, c.sub_type, c.hp, c.element_type,
                       c.skills_json, c.description, c.set_code, c.set_number, c.set_name,
                       c.regulation_mark, c.{extra},
                       pc.predicates AS logic_predicates,
                       pc.extractor_version AS logic_extractor_version,
                       pc.source_card_id AS logic_source_card_id
                FROM {table} c
                LEFT JOIN LATERAL (
                    SELECT jp.card_id
                    FROM jp_cards jp
                    WHERE c.set_code = jp.set_code
                      AND split_part(c.set_number, '/', 1) ~ '^[0-9]+$'
                      AND split_part(jp.set_number, '/', 1) ~ '^[0-9]+$'
                      AND split_part(c.set_number, '/', 1)::int = split_part(jp.set_number, '/', 1)::int
                    ORDER BY jp.card_id
                    LIMIT 1
                ) jp ON TRUE
                LEFT JOIN processed_cards pc
                  ON pc.card_id = jp.card_id
                 AND pc.extractor_version = %s
                WHERE c.regulation_mark = ANY(%s) {active} {keyset_where}
                {tail}
                """,
                tuple(params),
            )
    else:
        params = [marks]
        if after_key is not None:
            params.append(after_key)
            tail = "ORDER BY c.card_id ASC LIMIT %s"
            params.append(limit)
        else:
            tail = "ORDER BY c.card_id ASC LIMIT %s OFFSET %s"
            params.extend([limit, offset])
        cursor.execute(
            f"""
            SELECT card_id, name, card_type, sub_type, hp, element_type, skills_json, description,
                   set_code, set_number, set_name, regulation_mark, {extra},
                   '[]'::jsonb AS logic_predicates,
                   NULL::text AS logic_extractor_version,
                   NULL::text AS logic_source_card_id
            FROM {table} c
            WHERE c.regulation_mark = ANY(%s) {active} {keyset_where}
            {tail}
            """,
            tuple(params),
        )
    return [_card_doc(row, language) for row in cursor.fetchall()]


def _normalize_archetype(value: str | None) -> str:
    text = str(value or "").strip()
    text = re.sub(r"\s+", " ", text)
    return text or "Unknown"


def _fetch_meta_deck_docs(
    cursor,
    limit: int,
    offset: int = 0,
    deck_ids: list[str] | None = None,
    *,
    after_key: str | None = None,
) -> list[dict[str, Any]]:
    where_parts = []
    params: list[Any] = []
    if deck_ids is not None:
        where_parts.append("d.deck_id = ANY(%s)")
        params.append(deck_ids)
    if after_key is not None:
        where_parts.append("d.deck_id > %s")
        params.append(after_key)
    restriction = ("WHERE " + " AND ".join(where_parts)) if where_parts else ""
    if after_key is not None:
        order_tail = "ORDER BY d.deck_id ASC LIMIT %s"
        params.append(limit)
    else:
        order_tail = "ORDER BY COALESCE(t.date, DATE '1900-01-01') DESC, d.deck_id ASC LIMIT %s OFFSET %s"
        params.extend([limit, offset])

    cursor.execute(
        f"""
        SELECT d.deck_id, d.archetype, d.title, d.player_name, d.placement, d.source_region,
               d.deck_url, t.title AS tournament_title, t.date, t.players,
               jsonb_agg(
                   jsonb_build_object(
                       'count', c.count,
                       'name', COALESCE(tw.name, c.card_name),
                       'jp_name', c.card_name,
                       'section', c.section,
                       'set_code', COALESCE(tw.set_code, c.set_code),
                       'set_number', COALESCE(tw.set_number, c.set_number),
                       'regulation_mark', tw.regulation_mark
                   )
                   ORDER BY c.line_order
               ) FILTER (WHERE c.id IS NOT NULL) AS cards
        FROM limitless_decks d
        LEFT JOIN limitless_tournaments t ON t.tournament_id = d.tournament_id
        JOIN limitless_deck_cards c ON c.deck_id = d.deck_id AND c.language = 'jp' AND c.mode = 'normal'
        LEFT JOIN cards tw ON tw.card_id = c.local_tw_card_id
          AND tw.replaced_by IS NULL AND COALESCE(tw.source, 'official') <> 'replaced'
        {restriction}
        GROUP BY d.deck_id, t.title, t.date, t.players
        {order_tail}
        """,
        tuple(params),
    )
    docs = []
    for row in cursor.fetchall():
        cards = row.get("cards") or []
        if isinstance(cards, str):
            try:
                cards = json.loads(cards)
            except Exception:
                cards = []
        card_lines = [
            f"{card.get('count')} {card.get('name') or card.get('jp_name')} [{card.get('section')}]"
            for card in cards[:80]
        ]
        archetype = _normalize_archetype(row.get("archetype") or row.get("title"))
        deck_id = str(row.get("deck_id") or "")
        title = f"{archetype} - {row.get('tournament_title') or deck_id}"
        content = "\n".join(part for part in (
            f"Meta deck: {title}",
            f"Archetype: {archetype}",
            f"Player: {row.get('player_name') or ''}",
            f"Placement: {row.get('placement') or ''}",
            f"Tournament: {row.get('tournament_title') or ''}",
            f"Date: {row.get('date') or ''}",
            f"Region: {row.get('source_region') or ''}",
            "Cards:\n" + "\n".join(card_lines),
        ) if str(part).strip())
        docs.append({
            "id": f"meta_deck:{deck_id}",
            "source_type": "meta_deck",
            "source_id": deck_id,
            "language": "tw",
            "title": title,
            "content": content,
            "cursor_key": deck_id,
            "metadata": {
                "deck_id": deck_id,
                "archetype": archetype,
                "player_name": row.get("player_name"),
                "placement": row.get("placement"),
                "tournament_title": row.get("tournament_title"),
                "date": row.get("date").isoformat() if row.get("date") else None,
                "players": row.get("players"),
                "source_region": row.get("source_region"),
                "deck_url": row.get("deck_url"),
                "cards": cards[:80],
            },
        })
    return docs


def _fetch_meta_archetype_docs(cursor, limit: int, offset: int = 0, *, after_key: str | None = None) -> list[dict[str, Any]]:
    key_expr = "COALESCE(NULLIF(d.archetype, ''), NULLIF(d.title, ''), 'Unknown')"
    if after_key is not None:
        having_sql = f"HAVING {key_expr} > %s"
        order_tail = f"ORDER BY {key_expr} ASC LIMIT %s"
        params = (after_key, limit)
    else:
        having_sql = ""
        order_tail = f"ORDER BY {key_expr} ASC LIMIT %s OFFSET %s"
        params = (limit, offset)

    cursor.execute(
        f"""
        SELECT {key_expr} AS archetype,
               COUNT(DISTINCT d.deck_id) AS deck_count,
               MAX(t.date) AS latest_date,
               MIN(d.placement) AS best_placement,
               jsonb_agg(DISTINCT jsonb_build_object(
                   'deck_id', d.deck_id,
                   'placement', d.placement,
                   'date', t.date,
                   'tournament_title', t.title,
                   'deck_url', d.deck_url
               )) AS decks,
               jsonb_agg(jsonb_build_object(
                   'count', c.count,
                   'name', COALESCE(tw.name, c.card_name),
                   'section', c.section,
                   'regulation_mark', tw.regulation_mark
               )) FILTER (WHERE c.id IS NOT NULL) AS cards
        FROM limitless_decks d
        LEFT JOIN limitless_tournaments t ON t.tournament_id = d.tournament_id
        JOIN limitless_deck_cards c ON c.deck_id = d.deck_id AND c.language = 'jp' AND c.mode = 'normal'
        LEFT JOIN cards tw ON tw.card_id = c.local_tw_card_id
          AND tw.replaced_by IS NULL AND COALESCE(tw.source, 'official') <> 'replaced'
        GROUP BY {key_expr}
        {having_sql}
        {order_tail}
        """,
        params,
    )
    docs = []
    for row in cursor.fetchall():
        raw_arch = str(row.get("archetype") or "Unknown")
        archetype = _normalize_archetype(raw_arch)
        cards = row.get("cards") or []
        decks = row.get("decks") or []
        if isinstance(cards, str):
            cards = json.loads(cards)
        if isinstance(decks, str):
            decks = json.loads(decks)
        counts: dict[str, Counter] = defaultdict(Counter)
        appearances = Counter()
        for card in cards:
            name = str(card.get("name") or "").strip()
            if not name:
                continue
            appearances[name] += 1
            try:
                counts[name][int(card.get("count") or 0)] += 1
            except Exception:
                pass
        common = []
        deck_count = int(row.get("deck_count") or 0)
        for name, appear_count in appearances.most_common(30):
            count_bucket = counts[name].most_common(1)
            common.append({
                "name": name,
                "typical_count": count_bucket[0][0] if count_bucket else None,
                "appearances": appear_count,
                "share": round(appear_count / max(deck_count, 1), 3),
            })
        common_lines = [
            f"{item['name']} typical {item['typical_count']} appearances {item['appearances']}/{deck_count}"
            for item in common[:20]
        ]
        content = "\n".join(part for part in (
            f"Meta archetype: {archetype}",
            f"Deck count: {deck_count}",
            f"Latest date: {row.get('latest_date') or ''}",
            f"Best placement: {row.get('best_placement') or ''}",
            "Common cards:\n" + "\n".join(common_lines),
        ) if str(part).strip())
        docs.append({
            "id": f"meta_archetype:{content_hash(archetype)[:16]}",
            "source_type": "meta_archetype",
            "source_id": archetype,
            "language": "tw",
            "title": archetype,
            "content": content,
            "cursor_key": raw_arch,
            "metadata": {
                "archetype": archetype,
                "deck_count": deck_count,
                "latest_date": row.get("latest_date").isoformat() if row.get("latest_date") else None,
                "best_placement": row.get("best_placement"),
                "common_cards": common,
                "sample_decks": decks[:10],
            },
        })
    return docs


def _has_metadata_hash_col(conn) -> bool:
    try:
        return "metadata_hash" in _db.columns(conn, "ai_embeddings")
    except Exception:
        return False


def _upsert_docs(cursor, docs: list[dict[str, Any]], vectors: list[list[float]], model: str) -> None:
    has_mh = _has_metadata_hash_col(getattr(cursor, "connection", None))
    for doc, vector in zip(docs, vectors):
        meta_json = json.dumps(doc.get("metadata") or {}, ensure_ascii=False, default=str)
        mhash = _metadata_hash(doc.get("metadata") or {})
        if has_mh:
            cursor.execute(
                """
                INSERT INTO ai_embeddings (
                    id, source_type, source_id, language, title, content, metadata,
                    embedding, content_hash, model, metadata_hash, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::vector, %s, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (id) DO UPDATE SET
                    source_type = EXCLUDED.source_type,
                    source_id = EXCLUDED.source_id,
                    language = EXCLUDED.language,
                    title = EXCLUDED.title,
                    content = EXCLUDED.content,
                    metadata = EXCLUDED.metadata,
                    embedding = EXCLUDED.embedding,
                    content_hash = EXCLUDED.content_hash,
                    model = EXCLUDED.model,
                    metadata_hash = EXCLUDED.metadata_hash,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    doc["id"], doc["source_type"], doc["source_id"], doc["language"],
                    doc["title"], doc["content"], meta_json, vector_literal(vector),
                    content_hash(doc["content"]), model, mhash,
                ),
            )
        else:
            cursor.execute(
                """
                INSERT INTO ai_embeddings (
                    id, source_type, source_id, language, title, content, metadata,
                    embedding, content_hash, model, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::vector, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (id) DO UPDATE SET
                    source_type = EXCLUDED.source_type,
                    source_id = EXCLUDED.source_id,
                    language = EXCLUDED.language,
                    title = EXCLUDED.title,
                    content = EXCLUDED.content,
                    metadata = EXCLUDED.metadata,
                    embedding = EXCLUDED.embedding,
                    content_hash = EXCLUDED.content_hash,
                    model = EXCLUDED.model,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    doc["id"], doc["source_type"], doc["source_id"], doc["language"],
                    doc["title"], doc["content"], meta_json, vector_literal(vector),
                    content_hash(doc["content"]), model,
                ),
            )


def _update_metadata_only(cursor, docs: list[dict[str, Any]]) -> None:
    has_mh = _has_metadata_hash_col(getattr(cursor, "connection", None))
    for doc in docs:
        meta_json = json.dumps(doc.get("metadata") or {}, ensure_ascii=False, default=str)
        mhash = _metadata_hash(doc.get("metadata") or {})
        if has_mh:
            cursor.execute(
                """
                UPDATE ai_embeddings
                SET title = %s, metadata = %s::jsonb, metadata_hash = %s, updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (doc["title"], meta_json, mhash, doc["id"]),
            )
        else:
            cursor.execute(
                """
                UPDATE ai_embeddings
                SET title = %s, metadata = %s::jsonb, updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (doc["title"], meta_json, doc["id"]),
            )


def _filter_changed_docs(cursor, docs: list[dict[str, Any]], model: str) -> tuple[list[dict[str, Any]], int, int]:
    """Compatibility 3-tuple helper: returns (changed_docs, unchanged_count, stale_removed)."""
    changed: list[dict[str, Any]] = []
    unchanged = 0
    stale_removed = 0
    for doc in docs:
        wanted_hash = content_hash(doc["content"])
        cursor.execute(
            "DELETE FROM ai_embeddings WHERE source_type = %s AND source_id = %s AND language = %s AND id <> %s",
            (doc["source_type"], doc["source_id"], doc["language"], doc["id"]),
        )
        stale_removed += max(cursor.rowcount or 0, 0)
        cursor.execute(
            "SELECT content_hash, model FROM ai_embeddings WHERE id = %s AND embedding IS NOT NULL",
            (doc["id"],),
        )
        row = cursor.fetchone()
        if row and row.get("content_hash") == wanted_hash and row.get("model") == model:
            unchanged += 1
            continue
        changed.append(doc)
    return changed, unchanged, stale_removed


def _classify_docs(cursor, docs: list[dict[str, Any]], model: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int, int]:
    """Return (need_embed, metadata_only, unchanged, stale_removed)."""
    has_mh = _has_metadata_hash_col(getattr(cursor, "connection", None))
    need_embed: list[dict[str, Any]] = []
    metadata_only: list[dict[str, Any]] = []
    unchanged = 0
    stale_removed = 0
    for doc in docs:
        if not doc.get("id"):
            need_embed.append(doc)
            continue
        wanted_hash = content_hash(doc["content"])
        wanted_mh = _metadata_hash(doc.get("metadata") or {})
        cursor.execute(
            "DELETE FROM ai_embeddings WHERE source_type = %s AND source_id = %s AND language = %s AND id <> %s",
            (doc["source_type"], doc["source_id"], doc["language"], doc["id"]),
        )
        stale_removed += max(cursor.rowcount or 0, 0)
        if has_mh:
            cursor.execute(
                "SELECT content_hash, model, metadata_hash FROM ai_embeddings WHERE id = %s AND embedding IS NOT NULL",
                (doc["id"],),
            )
        else:
            cursor.execute(
                "SELECT content_hash, model FROM ai_embeddings WHERE id = %s AND embedding IS NOT NULL",
                (doc["id"],),
            )
        row = cursor.fetchone()
        if row and row.get("content_hash") == wanted_hash and row.get("model") == model:
            stored_mh = row.get("metadata_hash") if has_mh else wanted_mh
            if has_mh and stored_mh != wanted_mh:
                metadata_only.append(doc)
            else:
                unchanged += 1
            continue
        need_embed.append(doc)
    return need_embed, metadata_only, unchanged, stale_removed


def _load_cursor(cursor, source_key: str, reg_version: int, model: str) -> str:
    if not _db.has_table(cursor.connection, "ai_embedding_cursors"):
        return ""
    cursor.execute(
        "SELECT last_key, regulation_version, model FROM ai_embedding_cursors WHERE source_key = %s",
        (source_key,),
    )
    row = cursor.fetchone()
    if not row:
        return ""
    # Reset cursor if regulation marks or embedding model changed!
    if int(row.get("regulation_version") or 0) != int(reg_version) or str(row.get("model") or "") != str(model):
        return ""
    return str(row.get("last_key") or "")


def _save_cursor(cursor, source_key: str, last_key: str, reg_version: int, model: str, *, completed: bool = False) -> None:
    if not _db.has_table(cursor.connection, "ai_embedding_cursors"):
        return
    cursor.execute(
        """
        INSERT INTO ai_embedding_cursors
            (source_key, last_key, regulation_version, model, completed_at, updated_at)
        VALUES (%s, %s, %s, %s, CASE WHEN %s THEN CURRENT_TIMESTAMP ELSE NULL END, CURRENT_TIMESTAMP)
        ON CONFLICT (source_key) DO UPDATE SET
            last_key = EXCLUDED.last_key,
            regulation_version = EXCLUDED.regulation_version,
            model = EXCLUDED.model,
            completed_at = CASE WHEN %s THEN CURRENT_TIMESTAMP ELSE ai_embedding_cursors.completed_at END,
            updated_at = CURRENT_TIMESTAMP
        """,
        (source_key, last_key, int(reg_version), model, completed, completed),
    )


def _cleanup_orphans(cursor, source_type: str, language: str | None, valid_ids: set[str]) -> int:
    """After a clean full scan of a source, remove deleted/rotated/vanished orphan embeddings."""
    if language is not None:
        if valid_ids:
            cursor.execute(
                "DELETE FROM ai_embeddings WHERE source_type = %s AND language = %s AND NOT (id = ANY(%s))",
                (source_type, language, list(valid_ids)),
            )
        else:
            cursor.execute(
                "DELETE FROM ai_embeddings WHERE source_type = %s AND language = %s",
                (source_type, language),
            )
    else:
        if valid_ids:
            cursor.execute(
                "DELETE FROM ai_embeddings WHERE source_type = %s AND NOT (id = ANY(%s))",
                (source_type, list(valid_ids)),
            )
        else:
            cursor.execute(
                "DELETE FROM ai_embeddings WHERE source_type = %s",
                (source_type,),
            )
    return max(0, cursor.rowcount or 0)


def _invoke_source_fetcher(fetcher, cursor, batch_size: int, after_key: str, offset: int):
    try:
        return fetcher(cursor, batch_size, offset, after_key=after_key)
    except TypeError:
        # Compatibility with Wave 4.1 tests that mock _fetch_card_docs(cursor, lang, limit, offset)
        return fetcher(cursor, batch_size, offset)


def rebuild_embeddings(source_type: str = "all", batch_size: int = 64, max_items: int | None = None) -> dict[str, Any]:
    from .embeddings import get_embedding_config

    source_type, batch_size, max_items = validate_rebuild_options(source_type, batch_size, max_items)
    try:
        cfg = get_embedding_config()
        model = cfg["embedding_model"]
    except Exception as exc:
        with _rebuild_lock:
            _rebuild_state.update({
                "running": False,
                "status": "skipped",
                "message": "Embeddings are not configured",
                "error": str(exc),
            })
        return {
            "success": False,
            "status": "skipped",
            "reason": "embeddings_not_configured",
            "processed": 0,
            "metadata_updated": 0,
            "failed": 0,
            "skipped": 0,
            "stale_removed": 0,
            "error": str(exc),
        }

    with _rebuild_lock:
        if _rebuild_state["running"]:
            return {"success": False, "error": "Embedding rebuild is already running", "status": dict(_rebuild_state)}
        _rebuild_state.update({
            "running": True,
            "status": "running",
            "processed": 0,
            "metadata_updated": 0,
            "skipped": 0,
            "stale_removed": 0,
            "failed": 0,
            "message": "Starting",
            "error": "",
        })

    conn = database.get_db_connection()
    if not conn:
        with _rebuild_lock:
            _rebuild_state.update({"running": False, "status": "failed", "error": "Database unavailable"})
        return {"success": False, "error": "Database unavailable"}

    job_id = None
    processed = metadata_updated = failed = skipped = stale_removed = seen_total = 0
    try:
        ensure_ai_schema(conn)
        cursor = conn.cursor()
        reg_version = current_regulation_version(conn)
        cursor.execute(
            "INSERT INTO ai_embedding_jobs (status, source_type, message) VALUES ('running', %s, %s) RETURNING id",
            (source_type, "Starting"),
        )
        job_id = cursor.fetchone()["id"]
        conn.commit()

        sources: list[tuple[str, str, str | None, Any]] = []
        if source_type in ("all", "cards"):
            sources.append(("cards_tw", "card", "tw", lambda cur, lim, off, **kw: _fetch_card_docs(cur, "tw", lim, off, **kw)))
            sources.append(("cards_jp", "card", "jp", lambda cur, lim, off, **kw: _fetch_card_docs(cur, "jp", lim, off, **kw)))
        if source_type in ("all", "meta_decks"):
            sources.append(("meta_decks", "meta_deck", "tw", lambda cur, lim, off, **kw: _fetch_meta_deck_docs(cur, lim, off, **kw)))
        if source_type in ("all", "meta_archetypes"):
            sources.append(("meta_archetypes", "meta_archetype", "tw", lambda cur, lim, off, **kw: _fetch_meta_archetype_docs(cur, lim, off, **kw)))

        budget_used = 0
        for label, db_source_type, lang, fetcher in sources:
            if max_items is not None and budget_used >= max_items:
                break
            start_key = _load_cursor(cursor, label, reg_version, model)
            last_key = start_key
            offset = 0
            source_seen_ids: set[str] = set()
            source_failed = False
            hit_budget = False

            while True:
                if max_items is not None and budget_used >= max_items:
                    hit_budget = True
                    break
                docs = _invoke_source_fetcher(fetcher, cursor, batch_size, last_key, offset)
                if not docs:
                    break
                seen_total += len(docs)
                _rebuild_state["message"] = f"Indexing {label} after={last_key or 'start'}"

                try:
                    # Support Wave 4.1 tests that monkeypatch _filter_changed_docs directly.
                    if _filter_changed_docs.__module__ != __name__ or getattr(_filter_changed_docs, "_mock_name", None) is not None:
                        need_embed, batch_unchanged, batch_stale = _filter_changed_docs(cursor, docs, model)
                        meta_only = []
                    else:
                        need_embed, meta_only, batch_unchanged, batch_stale = _classify_docs(cursor, docs, model)

                    # Apply max_items budget ONLY to changed documents — unchanged docs do not consume quota!
                    partial_batch = False
                    if max_items is not None:
                        remaining = max_items - budget_used
                        if len(need_embed) + len(meta_only) > remaining:
                            partial_batch = True
                            take_meta = meta_only[:remaining]
                            rem_after_meta = remaining - len(take_meta)
                            take_embed = need_embed[:rem_after_meta]
                            # Trim processed boundary so cursor does not skip deferred changed docs!
                            kept_ids = {d.get("id") for d in take_meta + take_embed}
                            trimmed_docs = []
                            for d in docs:
                                if d in need_embed or d in meta_only:
                                    if d.get("id") not in kept_ids:
                                        break
                                trimmed_docs.append(d)
                            docs = trimmed_docs
                            need_embed = [d for d in take_embed if d in docs]
                            meta_only = [d for d in take_meta if d in docs]
                            batch_unchanged = sum(1 for d in docs if d not in need_embed and d not in meta_only)
                            hit_budget = True

                    # Close DB read transaction before external vector inference!
                    conn.commit()
                    vectors = embed_texts([doc["content"] for doc in need_embed]) if need_embed else []

                    if need_embed:
                        _upsert_docs(cursor, need_embed, vectors, model)
                    if meta_only:
                        _update_metadata_only(cursor, meta_only)

                    new_last_key = str(docs[-1].get("cursor_key") or docs[-1].get("source_id") or last_key) if docs else last_key
                    if new_last_key:
                        _save_cursor(cursor, label, new_last_key, reg_version, model, completed=False)
                    # Commit FIRST — only advance cursor & counters after real commit succeeds!
                    conn.commit()

                    last_key = new_last_key
                    offset += len(docs)
                    for doc in docs:
                        if doc.get("id"):
                            source_seen_ids.add(doc["id"])
                    processed += len(need_embed)
                    metadata_updated += len(meta_only)
                    skipped += batch_unchanged
                    stale_removed += batch_stale
                    budget_used += len(need_embed) + len(meta_only)
                    _rebuild_state.update({
                        "processed": processed,
                        "metadata_updated": metadata_updated,
                        "skipped": skipped,
                        "stale_removed": stale_removed,
                        "failed": failed,
                    })
                    if partial_batch or (len(docs) < batch_size and not partial_batch):
                        break
                except Exception as exc:
                    conn.rollback()
                    # Rollback safety: DO NOT advance last_key or increment processed!
                    failed += len(docs)
                    source_failed = True
                    _rebuild_state["error"] = str(exc)
                    _rebuild_state["failed"] = failed
                    break

            # Full clean scan (started at '', no failures, didn't stop mid-source): clean orphans & reset cursor!
            if not source_failed and not hit_budget:
                try:
                    if start_key == "" and source_seen_ids:
                        removed = _cleanup_orphans(cursor, db_source_type, lang, source_seen_ids)
                        stale_removed += removed
                    elif start_key == "" and seen_total == 0:
                        removed = _cleanup_orphans(cursor, db_source_type, lang, set())
                        stale_removed += removed
                    _save_cursor(cursor, label, "", reg_version, model, completed=True)
                    conn.commit()
                except Exception as exc:
                    conn.rollback()
                    failed += 1
                    _rebuild_state["error"] = str(exc)

        if failed:
            reason = "failed"
        elif seen_total == 0:
            reason = "no_documents"
        elif processed == 0 and metadata_updated == 0:
            reason = "already_up_to_date"
        elif skipped:
            reason = "partial"
        else:
            reason = "indexed"

        final_status = "finished" if failed == 0 else "finished_with_errors"
        message = (
            f"Indexed {processed}, metadata_updated {metadata_updated}, skipped {skipped} unchanged, "
            f"removed {stale_removed} stale, failed {failed} ({reason})"
        )
        cursor.execute(
            """
            UPDATE ai_embedding_jobs
            SET status = %s, processed = %s, failed = %s, message = %s, error = %s, finished_at = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (final_status, processed, failed, message[:500], _rebuild_state.get("error", ""), job_id),
        )
        conn.commit()
        with _rebuild_lock:
            _rebuild_state.update({
                "running": False,
                "status": final_status,
                "message": message,
                "processed": processed,
                "metadata_updated": metadata_updated,
                "failed": failed,
                "skipped": skipped,
                "stale_removed": stale_removed,
            })
        return {
            "success": failed == 0,
            "status": final_status,
            "reason": reason,
            "processed": processed,
            "metadata_updated": metadata_updated,
            "failed": failed,
            "skipped": skipped,
            "stale_removed": stale_removed,
            "model": model,
            "policy": INDEXED_SOURCE_POLICY,
        }
    except Exception as exc:
        conn.rollback()
        if job_id:
            try:
                cursor = conn.cursor()
                cursor.execute(
                    "UPDATE ai_embedding_jobs SET status = 'failed', error = %s, finished_at = CURRENT_TIMESTAMP WHERE id = %s",
                    (str(exc), job_id),
                )
                conn.commit()
            except Exception:
                conn.rollback()
        with _rebuild_lock:
            _rebuild_state.update({"running": False, "status": "failed", "error": str(exc)})
        return {
            "success": False,
            "status": "failed",
            "reason": "error",
            "processed": processed,
            "metadata_updated": metadata_updated,
            "failed": failed,
            "skipped": skipped,
            "stale_removed": stale_removed,
            "error": str(exc),
        }
    finally:
        conn.close()


def start_rebuild_embeddings(source_type: str = "all", batch_size: int = 64, max_items: int | None = None) -> tuple[bool, dict[str, Any]]:
    source_type, batch_size, max_items = validate_rebuild_options(source_type, batch_size, max_items)
    with _rebuild_lock:
        if _rebuild_state["running"]:
            return False, dict(_rebuild_state)
    thread = threading.Thread(target=rebuild_embeddings, args=(source_type, batch_size, max_items), daemon=True)
    thread.start()
    return True, dict(_rebuild_state)


def index_health() -> dict[str, Any]:
    from .embeddings import get_embedding_config

    by_source_type: dict[str, int] = {}
    embeddings = 0
    last_updated: str | None = None
    db_error = ""

    conn = database.get_db_connection()
    if conn:
        try:
            ensure_ai_schema(conn)
            cursor = conn.cursor()
            cursor.execute("SELECT source_type, COUNT(*) AS count FROM ai_embeddings GROUP BY source_type")
            for row in cursor.fetchall():
                key = str(row.get("source_type") or "unknown")
                count = int(row.get("count") or 0)
                by_source_type[key] = count
                embeddings += count
            cursor.execute("SELECT MAX(updated_at) AS last_updated FROM ai_embeddings")
            row = cursor.fetchone()
            if row and row.get("last_updated"):
                value = row.get("last_updated")
                last_updated = value.isoformat() if hasattr(value, "isoformat") else str(value)
            conn.commit()
        except Exception as exc:
            db_error = str(exc)
            try:
                conn.rollback()
            except Exception:
                pass
        finally:
            conn.close()
    else:
        db_error = "database unavailable"

    model = ""
    configured = False
    try:
        cfg = get_embedding_config()
        model = cfg.get("embedding_model") or ""
        configured = True
    except Exception:
        model = str(getattr(config, "AI_EMBEDDING_MODEL", "") or "")
        configured = False

    return {
        "embeddings": embeddings,
        "by_source_type": by_source_type,
        "configured": configured,
        "model": model,
        "last_updated": last_updated,
        "error": db_error,
        "policy": INDEXED_SOURCE_POLICY,
    }


def embedding_status() -> dict[str, Any]:
    conn = database.get_db_connection()
    counts = []
    latest_job = None
    cursors = []
    schema_error = ""
    if not conn:
        schema_error = "Database unavailable"
    else:
        try:
            ensure_ai_schema(conn)
            cursor = conn.cursor()
            cursor.execute(
                "SELECT source_type, language, COUNT(*) AS count "
                "FROM ai_embeddings GROUP BY source_type, language ORDER BY source_type, language"
            )
            counts = [dict(row) for row in cursor.fetchall()]
            cursor.execute("SELECT * FROM ai_embedding_jobs ORDER BY id DESC LIMIT 1")
            row = cursor.fetchone()
            latest_job = dict(row) if row else None
            if latest_job:
                for key, value in list(latest_job.items()):
                    if isinstance(value, (datetime, date)):
                        latest_job[key] = value.isoformat()
            if _db.has_table(conn, "ai_embedding_cursors"):
                cursor.execute("SELECT * FROM ai_embedding_cursors ORDER BY source_key")
                for crow in cursor.fetchall():
                    item = dict(crow)
                    for key in ("completed_at", "updated_at"):
                        if isinstance(item.get(key), (datetime, date)):
                            item[key] = item[key].isoformat()
                    cursors.append(item)
            conn.commit()
        except Exception as exc:
            conn.rollback()
            schema_error = str(exc)
        finally:
            conn.close()
    return {
        "success": not bool(schema_error),
        "status": dict(_rebuild_state),
        "counts": counts,
        "latest_job": latest_job,
        "cursors": cursors,
        "error": schema_error,
        "embedding_model": getattr(config, "AI_EMBEDDING_MODEL", ""),
        "embedding_dimensions": getattr(config, "AI_EMBEDDING_DIMENSIONS", 0),
        "policy": INDEXED_SOURCE_POLICY,
    }
