from __future__ import annotations

import json
import os
import re
from contextlib import closing

import config
import database
from services.deck_contract import expand_instances, parse_qty
from services.card_identity import _db
from services.card_identity.backfill import link_limitless_pair
from services.card_identity.hooks import local_identity, try_hub
from services.card_identity.keys import make_jp_pivot_key
from services.tcgdex.client import get_client as get_tcgdex_client

# Legacy tools inspect this flag. Only the pre-web migrator owns DDL now.
_schema_ready = True


def normalize_set_number(set_number: str | None) -> str:
    value = str(set_number or "").strip()
    if "/" in value:
        value = value.split("/", 1)[0].strip()
    return value


def set_number_candidates(set_number: str | None) -> list[str]:
    value = normalize_set_number(set_number)
    if not value:
        return []
    candidates = [value]
    if value.isdigit():
        for candidate in (str(int(value)), value.zfill(3)):
            if candidate not in candidates:
                candidates.append(candidate)
    return candidates


def parse_skills(skills_data) -> list[dict]:
    if not skills_data:
        return []
    if isinstance(skills_data, list):
        return skills_data
    try:
        return json.loads(skills_data)
    except Exception:
        return []


def _json_value(value) -> str:
    return json.dumps(value or [], ensure_ascii=False)


ARCHETYPE_PHRASE_TRANSLATIONS = {
    "Festival Lead": "祭典主角",
    "Tera Box": "太晶盒",
    "Future Box": "未來盒",
    "Poison Box": "中毒盒",
    "Snorlax Stall": "卡比獸封鎖",
    "Great Tusk Mill": "雄偉牙棄牌",
}

ARCHETYPE_WORD_TRANSLATIONS = {
    "Box": "盒子",
    "Control": "控制",
    "Stall": "封鎖",
    "Mill": "棄牌",
    "Combo": "組合",
    "Donk": "速攻",
    "Future": "未來",
    "Poison": "中毒",
    "Tera": "太晶",
    "Mega": "超級",
    "Festival": "祭典",
    "Lead": "主角",
}


def _normalize_archetype_key(value: str | None) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(value or "").lower()))


def _strip_variant_suffix(tw_name: str, source_segment: str) -> str:
    source_key = _normalize_archetype_key(source_segment)
    if any(token in source_key.split() for token in ("ex", "gx", "v", "vmax", "vstar")):
        return tw_name
    return re.sub(r"(?:ex|GX|VSTAR|VMAX|V)$", "", str(tw_name or "")).strip()


def _candidate_keys(en_name: str) -> list[str]:
    key = _normalize_archetype_key(en_name)
    if not key:
        return []
    keys = [key]
    tokens = key.split()
    while tokens and tokens[-1] in ("ex", "gx", "v", "vmax", "vstar"):
        tokens = tokens[:-1]
        shorter = " ".join(tokens)
        if shorter and shorter not in keys:
            keys.append(shorter)
    if key.startswith("team "):
        without_team = key.removeprefix("team ").strip()
        if without_team and without_team not in keys:
            keys.append(without_team)
    return keys


def _build_translation_candidates(card_pairs: list[dict]) -> list[dict]:
    candidates = []
    seen = set()
    for pair in card_pairs:
        en_name = str(pair.get("en_name") or "").strip()
        tw_name = str(pair.get("tw_name") or "").strip()
        if not en_name or not tw_name:
            continue
        for key in _candidate_keys(en_name):
            marker = (key, tw_name)
            if marker in seen:
                continue
            seen.add(marker)
            candidates.append({"key": key, "en_name": en_name, "tw_name": tw_name})
    candidates.sort(key=lambda item: len(item["key"]), reverse=True)
    return candidates


def _match_archetype_segment(segment: str, candidates: list[dict]) -> str | None:
    segment_key = _normalize_archetype_key(segment)
    if not segment_key:
        return None
    for candidate in candidates:
        key = candidate["key"]
        if segment_key == key or key.startswith(segment_key) or segment_key in key:
            return _strip_variant_suffix(candidate["tw_name"], segment)
    return None


def _translate_archetype_text(value: str | None, card_pairs: list[dict] | None = None) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if text in ARCHETYPE_PHRASE_TRANSLATIONS:
        return ARCHETYPE_PHRASE_TRANSLATIONS[text]

    tokens = text.split()
    candidates = _build_translation_candidates(card_pairs or [])
    translated = []
    index = 0
    while index < len(tokens):
        matched = None
        matched_len = 0
        max_window = min(4, len(tokens) - index)
        for window in range(max_window, 0, -1):
            segment = " ".join(tokens[index:index + window])
            if segment in ARCHETYPE_PHRASE_TRANSLATIONS:
                matched = ARCHETYPE_PHRASE_TRANSLATIONS[segment]
                matched_len = window
                break
            matched = _match_archetype_segment(segment, candidates)
            if matched:
                matched_len = window
                break
            if window == 1 and segment in ARCHETYPE_WORD_TRANSLATIONS:
                matched = ARCHETYPE_WORD_TRANSLATIONS[segment]
                matched_len = 1
                break
        if matched:
            translated.append(matched)
            index += matched_len
        else:
            translated.append(tokens[index])
            index += 1

    result = " ".join(part for part in translated if part).strip()
    return "" if result == text else result


def _apply_deck_localization(cursor, decks: list[dict]) -> None:
    deck_ids = [str(deck.get("deck_id") or "").strip() for deck in decks if deck.get("deck_id")]
    pairs_by_deck = {deck_id: [] for deck_id in deck_ids}
    if deck_ids:
        cursor.execute(
            """
            SELECT jp.deck_id, en.card_name AS en_name, tw.name AS tw_name
            FROM limitless_deck_cards jp
            JOIN limitless_deck_cards en
              ON en.deck_id = jp.deck_id
             AND en.language = 'en'
             AND en.mode = jp.mode
             AND en.section = jp.section
             AND en.line_order = jp.line_order
             AND en.count = jp.count
            JOIN cards tw ON tw.card_id = jp.local_tw_card_id
            WHERE jp.deck_id = ANY(%s::text[])
              AND jp.language = 'jp'
              AND jp.mode = 'normal'
              AND jp.section = 'pokemon'
            """,
            (deck_ids,),
        )
        for row in cursor.fetchall():
            pairs_by_deck.setdefault(row["deck_id"], []).append(dict(row))

    for deck in decks:
        pairs = pairs_by_deck.get(deck.get("deck_id"), [])
        deck["archetype_zh"] = _translate_archetype_text(deck.get("archetype"), pairs)
        deck["title_zh"] = _translate_archetype_text(deck.get("title"), pairs)
        tags = deck.get("tags") if isinstance(deck.get("tags"), list) else []
        deck["tags_zh"] = [_translate_archetype_text(tag, pairs) or tag for tag in tags]


def _matching_tournament_ids_for_card_query(cursor, like: str, limit: int = 5000) -> list[str]:
    cursor.execute(
        """
        SELECT DISTINCT d.tournament_id
        FROM limitless_decks d
        JOIN limitless_deck_cards c ON c.deck_id = d.deck_id
        LEFT JOIN cards tw ON tw.card_id = c.local_tw_card_id AND tw.replaced_by IS NULL AND COALESCE(tw.source,'official')<>'replaced'
        WHERE d.tournament_id IS NOT NULL
          AND (
            c.card_name ILIKE %s OR c.set_code ILIKE %s
            OR c.set_number ILIKE %s OR tw.name ILIKE %s
          )
        LIMIT %s
        """,
        (like, like, like, like, limit),
    )
    return [row["tournament_id"] for row in cursor.fetchall()]


def _image_url_for(row: dict | None, folder: str) -> str:
    if not row:
        return ""
    image_file = str(row.get("image_file") or "").strip()
    if not image_file:
        return ""
    if image_file.startswith(("http://", "https://")):
        return image_file
    if folder == "images_jp":
        path = os.path.join(config.JP_IMAGE_FOLDER, image_file)
        if os.path.exists(path):
            return f"/images_jp/{image_file}"
        return f"/images_jp/{image_file}"
    path = os.path.join(config.IMAGE_FOLDER, image_file)
    if os.path.exists(path):
        return f"/images/{image_file}"
    return f"https://asia.pokemon-card.com/tw/card-img/{image_file}"


def _card_payload_from_row(row: dict | None, folder: str) -> dict | None:
    if not row:
        return None
    card = dict(row)
    if "skills_json" in card:
        card["skills"] = parse_skills(card.get("skills_json"))
    card["image_url"] = _image_url_for(card, folder)
    card["id"] = card.get("card_id")
    return card


def _skill_signature_from_list(skills: list[dict]) -> list[dict]:
    signature = []
    for skill in skills or []:
        signature.append({
            "name": str(skill.get("name") or "").strip(),
            "cost": [str(c).strip() for c in (skill.get("cost") or [])],
            "damage": str(skill.get("damage") or "").strip(),
            "effect": str(skill.get("effect") or skill.get("text") or "").strip(),
        })
    return signature


def _tcgdex_skills(card: dict) -> list[dict]:
    skills = []
    for ability in card.get("abilities") or []:
        skills.append({
            "name": ability.get("name", ""),
            "cost": [],
            "damage": "",
            "effect": ability.get("effect", "") or "",
        })
    for attack in card.get("attacks") or []:
        damage = attack.get("damage", "")
        skills.append({
            "name": attack.get("name", ""),
            "cost": attack.get("cost") or [],
            "damage": "" if damage is None else str(damage),
            "effect": attack.get("effect", "") or "",
        })
    return skills


def _tcgdex_image_url(image_value: str | None) -> str:
    image_value = str(image_value or "").strip()
    if not image_value:
        return ""
    if image_value.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
        return image_value
    return f"{image_value.rstrip('/')}/high.webp"


# JP/EN → 繁中卡名覆寫表（ENERGY_NAME_MAP / JP_TW_NAME_MAP）統一由
# services.card_name_overrides 提供（單一真相源，同 deck_importer/card_resolver.py 共用）。
# 保留同名 module 屬性以維持向後相容。
from services.card_name_overrides import (  # noqa: E402
    ENERGY_NAME_MAP,
    JP_TW_NAME_MAP,
    tw_name_candidates,
)

_SECTION_TO_CARD_TYPE = {
    "pokemon": "Pokémon",
    "trainer": "Trainer",
    "energy": "Energy",
}

_TW_CARD_ORDER_SQL = """
            CASE WHEN COALESCE(image_file, '') <> '' THEN 0 ELSE 1 END,
            CASE WHEN COALESCE(skills_json::text, '') NOT IN ('', '[]') THEN 0 ELSE 1 END,
            CASE WHEN card_id ~ '^[0-9]+$' THEN card_id::integer ELSE 0 END DESC,
            card_id DESC
"""


def log_event(level: str, context: str, message: str, detail: str | None = None, conn=None) -> None:
    owns_conn = conn is None
    conn = conn or database.get_db_connection()
    if not conn:
        return
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO limitless_update_logs (level, context, message, detail)
            VALUES (%s, %s, %s, %s)
            """,
            (level, context, message, detail),
        )
        conn.commit()
    except Exception:
        conn.rollback()
    finally:
        if owns_conn:
            conn.close()


def _has_limitless_009(conn) -> bool:
    if conn is None:
        return False
    return (
        isinstance(getattr(conn, 'server_version', None), int)
        and _db.has_table(conn, 'limitless_deck_snapshots')
        and 'generation' in _db.columns(conn, 'limitless_deck_cards')
    )


def _has_entry_active_col(conn) -> bool:
    if conn is None:
        return False
    try:
        return 'is_active' in _db.columns(conn, 'limitless_tournament_deck_entries')
    except Exception:
        return False


def upsert_tournament(cursor, tournament: dict, raw_html: str | None = None) -> None:
    cursor.execute(
        """
        INSERT INTO limitless_tournaments (
            tournament_id, source_region, title, date, location, format, players, url,
            last_seen_at, raw_html
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP, %s)
        ON CONFLICT (tournament_id) DO UPDATE SET
            source_region = COALESCE(NULLIF(EXCLUDED.source_region, ''), limitless_tournaments.source_region),
            title = COALESCE(NULLIF(EXCLUDED.title, ''), limitless_tournaments.title),
            date = COALESCE(EXCLUDED.date, limitless_tournaments.date),
            location = COALESCE(NULLIF(EXCLUDED.location, ''), limitless_tournaments.location),
            format = COALESCE(NULLIF(EXCLUDED.format, ''), limitless_tournaments.format),
            players = COALESCE(EXCLUDED.players, limitless_tournaments.players),
            url = COALESCE(NULLIF(EXCLUDED.url, ''), limitless_tournaments.url),
            last_seen_at = CURRENT_TIMESTAMP,
            raw_html = COALESCE(NULLIF(EXCLUDED.raw_html, ''), limitless_tournaments.raw_html)
        """,
        (
            tournament.get("tournament_id"),
            tournament.get("source_region"),
            tournament.get("title"),
            tournament.get("date"),
            tournament.get("location"),
            tournament.get("format"),
            tournament.get("players"),
            tournament.get("url"),
            raw_html,
        ),
    )


def upsert_deck_metadata(cursor, deck: dict) -> None:
    cursor.execute(
        """
        INSERT INTO limitless_decks (
            deck_id, tournament_id, player_name, placement, archetype, title, tags,
            deck_url, source_region
        ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
        ON CONFLICT (deck_id) DO UPDATE SET
            tournament_id = COALESCE(NULLIF(limitless_decks.tournament_id, ''), EXCLUDED.tournament_id),
            player_name = COALESCE(NULLIF(EXCLUDED.player_name, ''), limitless_decks.player_name),
            placement = COALESCE(EXCLUDED.placement, limitless_decks.placement),
            archetype = COALESCE(NULLIF(EXCLUDED.archetype, ''), limitless_decks.archetype),
            title = COALESCE(NULLIF(EXCLUDED.title, ''), limitless_decks.title),
            tags = CASE WHEN EXCLUDED.tags IS NOT NULL AND EXCLUDED.tags::text <> '[]'
                        THEN EXCLUDED.tags ELSE limitless_decks.tags END,
            deck_url = COALESCE(NULLIF(EXCLUDED.deck_url, ''), limitless_decks.deck_url),
            source_region = COALESCE(NULLIF(EXCLUDED.source_region, ''), limitless_decks.source_region)
        """,
        (
            deck.get("deck_id"),
            deck.get("tournament_id"),
            deck.get("player_name"),
            deck.get("placement"),
            deck.get("archetype"),
            deck.get("title"),
            _json_value(deck.get("tags")),
            deck.get("deck_url"),
            deck.get("source_region"),
        ),
    )


def stable_entry_id(tournament_id: str, deck_id: str, occurrence: int = 1) -> str:
    base = f"{tournament_id}:{deck_id}"
    return base if occurrence <= 1 else f"{base}:{occurrence}"


def upsert_tournament_deck_entry(
    cursor,
    deck: dict,
    entry_order: int | None = None,
    *,
    entry_id: str | None = None,
    snapshot_generation: int | None = None,
    has_active: bool | None = None,
) -> str | None:
    tournament_id = deck.get("tournament_id")
    deck_id = deck.get("deck_id")
    if not tournament_id or not deck_id:
        return None
    placement = deck.get("placement")
    player_name = deck.get("player_name") or ""
    resolved_entry_id = entry_id or stable_entry_id(str(tournament_id), str(deck_id))
    if has_active is None:
        has_active = _has_entry_active_col(getattr(cursor, 'connection', None))
    if has_active:
        gen = int(snapshot_generation or 1)
        cursor.execute(
            """
            INSERT INTO limitless_tournament_deck_entries (
                entry_id, tournament_id, deck_id, player_name, placement, archetype, title,
                tags, deck_url, source_region, entry_order, last_seen_at,
                is_active, retired_at, snapshot_generation
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, CURRENT_TIMESTAMP, TRUE, NULL, %s)
            ON CONFLICT (entry_id) DO UPDATE SET
                tournament_id = EXCLUDED.tournament_id,
                deck_id = EXCLUDED.deck_id,
                player_name = COALESCE(NULLIF(EXCLUDED.player_name, ''), limitless_tournament_deck_entries.player_name),
                placement = COALESCE(EXCLUDED.placement, limitless_tournament_deck_entries.placement),
                archetype = COALESCE(NULLIF(EXCLUDED.archetype, ''), limitless_tournament_deck_entries.archetype),
                title = COALESCE(NULLIF(EXCLUDED.title, ''), limitless_tournament_deck_entries.title),
                tags = CASE WHEN EXCLUDED.tags IS NOT NULL AND EXCLUDED.tags::text <> '[]'
                            THEN EXCLUDED.tags ELSE limitless_tournament_deck_entries.tags END,
                deck_url = COALESCE(NULLIF(EXCLUDED.deck_url, ''), limitless_tournament_deck_entries.deck_url),
                source_region = COALESCE(NULLIF(EXCLUDED.source_region, ''), limitless_tournament_deck_entries.source_region),
                entry_order = COALESCE(EXCLUDED.entry_order, limitless_tournament_deck_entries.entry_order),
                last_seen_at = CURRENT_TIMESTAMP,
                is_active = TRUE,
                retired_at = NULL,
                snapshot_generation = EXCLUDED.snapshot_generation
            """,
            (
                resolved_entry_id,
                tournament_id,
                deck_id,
                player_name,
                placement,
                deck.get("archetype"),
                deck.get("title"),
                _json_value(deck.get("tags")),
                deck.get("deck_url"),
                deck.get("source_region"),
                entry_order,
                gen,
            ),
        )
    else:
        cursor.execute(
            """
            INSERT INTO limitless_tournament_deck_entries (
                entry_id, tournament_id, deck_id, player_name, placement, archetype, title,
                tags, deck_url, source_region, entry_order, last_seen_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (entry_id) DO UPDATE SET
                tournament_id = EXCLUDED.tournament_id,
                deck_id = EXCLUDED.deck_id,
                player_name = COALESCE(NULLIF(EXCLUDED.player_name, ''), limitless_tournament_deck_entries.player_name),
                placement = COALESCE(EXCLUDED.placement, limitless_tournament_deck_entries.placement),
                archetype = COALESCE(NULLIF(EXCLUDED.archetype, ''), limitless_tournament_deck_entries.archetype),
                title = COALESCE(NULLIF(EXCLUDED.title, ''), limitless_tournament_deck_entries.title),
                tags = CASE WHEN EXCLUDED.tags IS NOT NULL AND EXCLUDED.tags::text <> '[]'
                            THEN EXCLUDED.tags ELSE limitless_tournament_deck_entries.tags END,
                deck_url = COALESCE(NULLIF(EXCLUDED.deck_url, ''), limitless_tournament_deck_entries.deck_url),
                source_region = COALESCE(NULLIF(EXCLUDED.source_region, ''), limitless_tournament_deck_entries.source_region),
                entry_order = COALESCE(EXCLUDED.entry_order, limitless_tournament_deck_entries.entry_order),
                last_seen_at = CURRENT_TIMESTAMP
            """,
            (
                resolved_entry_id,
                tournament_id,
                deck_id,
                player_name,
                placement,
                deck.get("archetype"),
                deck.get("title"),
                _json_value(deck.get("tags")),
                deck.get("deck_url"),
                deck.get("source_region"),
                entry_order,
            ),
        )
    return resolved_entry_id


def sync_tournament_entries(cursor, tournament_id: str, decks: list[dict]) -> dict:
    """Upsert verified complete tournament snapshot entries using stable keys and retire vanished entries."""
    has_active = _has_entry_active_col(getattr(cursor, 'connection', None))
    next_gen = 1
    if has_active:
        cursor.execute(
            "SELECT COALESCE(MAX(snapshot_generation), 0) AS max_gen "
            "FROM limitless_tournament_deck_entries WHERE tournament_id = %s",
            (tournament_id,),
        )
        row = cursor.fetchone()
        next_gen = int((row or {}).get("max_gen") or 0) + 1

    occurrences: dict[str, int] = {}
    active_ids: list[str] = []
    for entry_order, deck in enumerate(decks, start=1):
        did = str(deck.get("deck_id") or "")
        if not did:
            continue
        occ = occurrences.get(did, 0) + 1
        occurrences[did] = occ
        eid = stable_entry_id(str(tournament_id), did, occ)
        deck_copy = dict(deck, tournament_id=tournament_id)
        upsert_tournament_deck_entry(
            cursor, deck_copy, entry_order, entry_id=eid, snapshot_generation=next_gen, has_active=has_active
        )
        active_ids.append(eid)

    retired = 0
    if active_ids and has_active:
        cursor.execute(
            """
            UPDATE limitless_tournament_deck_entries
            SET is_active = FALSE, retired_at = CURRENT_TIMESTAMP
            WHERE tournament_id = %s
              AND is_active = TRUE
              AND NOT (entry_id = ANY(%s::text[]))
            """,
            (tournament_id, active_ids),
        )
        retired = max(0, cursor.rowcount or 0)
    return {"active": len(active_ids), "retired": retired, "generation": next_gen}


def _preferred_card_type(section: str | None, card_name: str | None = None) -> str | None:
    mapped = _SECTION_TO_CARD_TYPE.get(str(section or "").strip().lower())
    if mapped:
        return mapped
    tw_energy = ENERGY_NAME_MAP.get(str(card_name or "").strip())
    if tw_energy:
        return "Energy"
    return None


def _unique_names(*values) -> list[str]:
    names = []
    seen = set()
    for value in values:
        name = str(value or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def _tw_names_from_limitless_mapping(cursor, jp_or_en_name: str) -> list[str]:
    name = str(jp_or_en_name or "").strip()
    if not name:
        return []
    try:
        cursor.execute(
            """
            SELECT jp_name, en_name
            FROM limitless_card_mapping
            WHERE jp_name = %s OR en_name = %s
            LIMIT 20
            """,
            (name, name),
        )
        mapped = []
        for row in cursor.fetchall():
            item = dict(row)
            mapped.extend([
                JP_TW_NAME_MAP.get(item.get("jp_name") or ""),
                JP_TW_NAME_MAP.get(item.get("en_name") or ""),
                item.get("en_name"),
            ])
        return _unique_names(*mapped)
    except Exception:
        return []


def _fetch_tw_names(card_name):
    name = str(card_name or "").strip()
    if not name:
        return None
    try:
        client = get_tcgdex_client()
        source_cards = client.search_cards_full("ja", name) or []
    except Exception:
        source_cards = []
    tw_names = []
    for source in source_cards[:8]:
        source_name = str(source.get("name") or "").strip()
        if source_name:
            tw_names.append(JP_TW_NAME_MAP.get(source_name) or "")
        try:
            target = client.get_card("zh-tw", source.get("id", ""))
        except Exception:
            target = None
        if target and target.get("name"):
            tw_names.append(target.get("name"))
    return _unique_names(*tw_names)


def _find_tw_row_via_tcgdex_name(cursor, card_name: str, card_type: str | None = None) -> dict | None:
    return _lookup_tw_names(cursor, _fetch_tw_names(card_name), card_type)


def _lookup_tw_names(cursor, tw_names, card_type):
    if not tw_names:
        return None
    params = [tw_names]
    extra = ""
    if card_type:
        extra = "AND card_type = %s"
        params.append(card_type)
    cursor.execute(
        f"""
        SELECT *
        FROM cards
        WHERE COALESCE(source,'official')='official' AND replaced_by IS NULL AND name = ANY(%s)
          {extra}
        ORDER BY
            {_TW_CARD_ORDER_SQL}
        LIMIT 1
        """,
        params,
    )
    return cursor.fetchone()


def find_local_jp_card(cursor, set_code: str | None, set_number: str | None, card_name: str | None = None) -> str | None:
    import sqlite3
    priority = "CASE WHEN source_system='official_jp' THEN 0 ELSE 1 END,"
    if isinstance(cursor.connection, sqlite3.Connection) and 'source_system' not in _db.columns(cursor.connection, 'jp_cards'):
        priority = ''
    candidates = set_number_candidates(set_number)
    if set_code and candidates:
        placeholders = ",".join(["%s"] * len(candidates))
        cursor.execute(
            f"""
            SELECT card_id FROM jp_cards
            WHERE LOWER(set_code) = LOWER(%s)
              AND (
                set_number IN ({placeholders})
                OR split_part(set_number, '/', 1) IN ({placeholders})
              )
            ORDER BY {priority} card_id DESC
            LIMIT 1
            """,
            [set_code] + candidates + candidates,
        )
        row = cursor.fetchone()
        if row:
            return row["card_id"]
    name = str(card_name or "").strip()
    if name:
        cursor.execute(
            f"""
            SELECT card_id FROM jp_cards
            WHERE name = %s
            ORDER BY {priority}
                CASE WHEN COALESCE(image_file, '') <> '' THEN 0 ELSE 1 END,
                card_id DESC
            LIMIT 1
            """,
            (name,),
        )
        row = cursor.fetchone()
        if row:
            return row["card_id"]
    return None


def find_local_tw_card(cursor, set_code: str | None, set_number: str | None, card_name: str | None = None,
                       section: str | None = None, *, language='jp', use_tcgdex=True) -> str | None:
    row = resolve_local_tw_card_row(cursor, {
        "language": language,
        "set_code": set_code,
        "set_number": set_number,
        "card_name": card_name,
        "section": section,
    }, use_tcgdex=use_tcgdex)
    return row["card_id"] if row else None


def find_local_tw_card_row(cursor, set_code: str | None, set_number: str | None) -> dict | None:
    candidates = set_number_candidates(set_number)
    if not set_code or not candidates:
        return None
    placeholders = ",".join(["%s"] * len(candidates))
    cursor.execute(
        f"""
        SELECT *
        FROM cards
        WHERE COALESCE(source,'official')='official' AND replaced_by IS NULL AND LOWER(set_code) = LOWER(%s)
          AND (
            set_number IN ({placeholders})
            OR split_part(set_number, '/', 1) IN ({placeholders})
          )
        ORDER BY
            {_TW_CARD_ORDER_SQL}
        LIMIT 1
        """,
        [set_code] + candidates + candidates,
    )
    return cursor.fetchone()


def find_local_tw_card_row_by_name(cursor, card_name: str | None, section: str | None = None,
                                   use_tcgdex: bool = True) -> dict | None:
    """Match a Traditional Chinese card when JP/EN set codes do not line up.

    Order:
    1. basic energy aliases (超エネルギー / 超能量 / Psychic Energy)
    2. cards.japanese_name or cards.name exact
    3. jp_cards.name -> jp_cards.chinese_name -> cards.name
    4. (use_tcgdex=True only) api.tcgdex.net name search fallback

    use_tcgdex=False guarantees ZERO network calls (pure local SQL), e.g. rematcher
    with tcgdex disabled. Default True preserves the previous behaviour for callers.
    """
    raw_name = str(card_name or "").strip()
    if not raw_name:
        return None

    card_type = _preferred_card_type(section, raw_name)
    mapped_tw = JP_TW_NAME_MAP.get(raw_name) or ENERGY_NAME_MAP.get(raw_name)
    names = _unique_names(raw_name, mapped_tw, ENERGY_NAME_MAP.get(raw_name))
    mapping_names = _tw_names_from_limitless_mapping(cursor, raw_name)
    # 正名嘅歷史寫法（例如「寶可夢中心的姐姐」↔「寶可夢中心的大姐姐」）一併納入
    names = tw_name_candidates(*names, *mapping_names)

    energy_name = ENERGY_NAME_MAP.get(raw_name)
    if energy_name or card_type == "Energy":
        target = energy_name or raw_name
        cursor.execute(
            f"""
            SELECT *
            FROM cards
            WHERE COALESCE(source,'official')='official' AND replaced_by IS NULL AND card_type = 'Energy'
              AND (
                    name = %s
                 OR name LIKE %s
                 OR japanese_name = ANY(%s)
              )
            ORDER BY
                {_TW_CARD_ORDER_SQL}
            LIMIT 1
            """,
            (target, f"{target}%", names),
        )
        row = cursor.fetchone()
        if row:
            return row

    type_filter = "AND card_type = %s" if card_type else ""
    params = [names, names]
    if card_type:
        params.append(card_type)
    cursor.execute(
        f"""
        SELECT *
        FROM cards
        WHERE COALESCE(source,'official')='official' AND replaced_by IS NULL AND (japanese_name = ANY(%s) OR name = ANY(%s))
          {type_filter}
        ORDER BY
            {_TW_CARD_ORDER_SQL}
        LIMIT 1
        """,
        params,
    )
    row = cursor.fetchone()
    if row:
        return row

    chinese_names = []
    if _db.has_table(cursor.connection, 'jp_cards'):
        cursor.execute(
            """
            SELECT chinese_name
            FROM jp_cards
            WHERE name = ANY(%s)
              AND COALESCE(chinese_name, '') <> ''
            ORDER BY
                CASE WHEN COALESCE(image_file, '') <> '' THEN 0 ELSE 1 END,
                card_id DESC
            LIMIT 5
            """,
            (names,),
        )
        chinese_names = _unique_names(*[r.get("chinese_name") for r in cursor.fetchall()])
    lookup_names = tw_name_candidates(*chinese_names, mapped_tw)
    if lookup_names:
        params = [lookup_names]
        extra = ""
        if card_type:
            extra = "AND card_type = %s"
            params.append(card_type)
        cursor.execute(
            f"""
            SELECT *
            FROM cards
            WHERE COALESCE(source,'official')='official' AND replaced_by IS NULL AND name = ANY(%s)
              {extra}
            ORDER BY
                {_TW_CARD_ORDER_SQL}
            LIMIT 1
            """,
            params,
        )
        row = cursor.fetchone()
        if row:
            return row
    if not use_tcgdex:
        return None
    return _find_tw_row_via_tcgdex_name(cursor, raw_name, card_type)


def _hub_tw_row(cursor, card: dict) -> dict | None:
    """Resolve merged sets and alt-arts locally. Never persist an unjoinable Hub ID."""
    def lookup(hub):
        code = card.get('set_code') or card.get('jp_set_code')
        number = card.get('set_number') or card.get('jp_set_number')
        name = card.get('card_name') or card.get('jp_card_name') or card.get('jp_name')
        pivot = make_jp_pivot_key(code, number)
        if card.get('language') == 'en':
            printing = hub.resolve_to_tw_printing(external_source='limitless_en', external_key=pivot, en_name=name)
        else:
            printing = hub.resolve_to_tw_printing(jp_set_code=code, jp_set_number=number, jp_name=name,
                                                  external_source='limitless_jp', external_key=pivot)
        if printing:
            row = _db.one(hub.conn, 'SELECT * FROM cards WHERE card_id=%s', printing['card_id'])
            if row and row.get('source') != 'replaced' and not row.get('replaced_by'):
                return row
        return None

    return try_hub(getattr(cursor, 'connection', None), lookup)


def _review(cursor, card):
    from services.card_locale_bindings import source_key, get_binding
    if card.get('binding_source', 'limitless') != 'limitless':
        return None
    key = source_key(card.get('language'), card.get('set_code') or card.get('jp_set_code'),
                     card.get('set_number') or card.get('jp_set_number'))
    return get_binding(cursor, key) if key else None


def rejected(cursor, card):
    return (_review(cursor, card) or {}).get('status') == 'rejected'


def resolve_local_tw_card_row_with_confidence(cursor, card: dict | None, use_tcgdex: bool = True) -> tuple[dict | None, float]:
    """Reviewed decisions supersede both the old denormalised ID and automatic matches; returns (row, confidence)."""
    card = card or {}
    decision = _review(cursor, card) or {}
    if decision.get('status') == 'rejected':
        return None, 0.0
    if decision.get('status') == 'approved':
        row = _db.one(cursor.connection, """SELECT * FROM cards WHERE card_id=%s AND replaced_by IS NULL
                       AND COALESCE(source,'official')='official'""", decision['tw_card_id'])
        return row, (1.0 if row else 0.0)
    row = _hub_tw_row(cursor, card)
    if row:
        return row, 1.0
    row = find_local_tw_card_row(cursor, card.get('set_code') or card.get('jp_set_code'),
                                 card.get('set_number') or card.get('jp_set_number'))
    if row:
        return row, 0.95
    tw_id = card.get('local_tw_card_id') or card.get('tw_card_id')
    if tw_id and float(card.get('binding_confidence', 1.0) or 1.0) >= 0.8:
        cursor.execute("SELECT * FROM cards WHERE card_id=%s AND replaced_by IS NULL AND COALESCE(source,'official')<>'replaced'", (tw_id,))
        row = cursor.fetchone()
        if row:
            return row, float(card.get('binding_confidence', 1.0) or 1.0)
    row = find_local_tw_card_row_by_name(
        cursor,
        card.get("card_name") or card.get("jp_card_name") or card.get("jp_name"),
        card.get("section"),
        use_tcgdex=use_tcgdex,
    )
    return row, (0.5 if row else 0.0)


def resolve_local_tw_card_row(cursor, card: dict | None, use_tcgdex: bool = True) -> dict | None:
    row, _ = resolve_local_tw_card_row_with_confidence(cursor, card, use_tcgdex=use_tcgdex)
    return row


def persist_local_tw_binding(
    cursor,
    card: dict | None,
    tw_card_id: str | None,
    *,
    confidence: float = 1.0,
    allow_replace_broken: bool = True,
) -> bool:
    """Persist TW card binding and return True ONLY when a row was actually updated (verified via RETURNING)."""
    card = card or {}
    row_id = card.get("id")
    if not row_id or not tw_card_id or rejected(cursor, card):
        return False
    conn = getattr(cursor, 'connection', None)
    has_009 = _has_limitless_009(conn)
    if has_009:
        if allow_replace_broken:
            cursor.execute(
                """
                UPDATE limitless_deck_cards ldc
                SET local_tw_card_id = %s,
                    binding_confidence = %s
                WHERE ldc.id = %s
                  AND (
                      ldc.local_tw_card_id IS NULL
                      OR BTRIM(ldc.local_tw_card_id) = ''
                      OR NOT EXISTS (
                          SELECT 1 FROM cards c
                          WHERE c.card_id = ldc.local_tw_card_id
                            AND c.replaced_by IS NULL
                            AND COALESCE(c.source, 'official') <> 'replaced'
                      )
                      OR COALESCE(ldc.binding_confidence, 1.0) < %s
                  )
                RETURNING ldc.id
                """,
                (tw_card_id, float(confidence), row_id, float(confidence)),
            )
        else:
            cursor.execute(
                """
                UPDATE limitless_deck_cards
                SET local_tw_card_id = %s, binding_confidence = %s
                WHERE id = %s AND (local_tw_card_id IS NULL OR BTRIM(local_tw_card_id) = '')
                RETURNING id
                """,
                (tw_card_id, float(confidence), row_id),
            )
        updated = bool(cursor.fetchone())
    else:
        if card.get("local_tw_card_id") == tw_card_id:
            return False
        cursor.execute(
            """
            UPDATE limitless_deck_cards
            SET local_tw_card_id = %s
            WHERE id = %s
              AND (local_tw_card_id IS NULL OR local_tw_card_id = '')
            """,
            (tw_card_id, row_id),
        )
        updated = bool(cursor.rowcount and cursor.rowcount > 0)
    if updated:
        card["local_tw_card_id"] = tw_card_id
        card["binding_confidence"] = float(confidence)
    return updated


def find_local_tw_candidates(cursor, set_code: str | None, set_number: str | None, limit: int = 5, card_name: str | None = None, section: str | None = None, use_tcgdex: bool = True) -> list[dict]:
    candidates = set_number_candidates(set_number)
    rows = []
    if set_code and candidates:
        placeholders = ",".join(["%s"] * len(candidates))
        cursor.execute(
            f"""
            SELECT card_id, name, image_file, set_code, set_number
            FROM cards
            WHERE COALESCE(source,'official')='official' AND replaced_by IS NULL AND LOWER(set_code) = LOWER(%s)
              AND (
                set_number IN ({placeholders})
                OR split_part(set_number, '/', 1) IN ({placeholders})
              )
            ORDER BY
                {_TW_CARD_ORDER_SQL}
            LIMIT %s
            """,
            [set_code] + candidates + candidates + [limit],
        )
        rows = [dict(row) for row in cursor.fetchall()]
    if len(rows) < limit and card_name:
        row = find_local_tw_card_row_by_name(cursor, card_name, section, use_tcgdex=use_tcgdex)
        if row and not any(item.get("card_id") == row.get("card_id") for item in rows):
            rows.append({
                "card_id": row.get("card_id"),
                "name": row.get("name"),
                "image_file": row.get("image_file"),
                "set_code": row.get("set_code"),
                "set_number": row.get("set_number"),
            })
    return rows[:limit]


def prefetch_tcgdex(cards, *, by_id=False):
    """Find misses locally, then fetch hints without holding a connection across HTTP."""
    if not cards:
        return
    with closing(database.get_db_connection()) as conn:
        cur = conn.cursor()
        if not _db.has_table(conn, 'cards'):
            return
        misses = [card for card in cards if not resolve_local_tw_card_row(cur, card, use_tcgdex=False)]
        if by_id:
            for card in misses:
                energy = _find_basic_energy_tw_row(cur, card.get('card_name'))
                if energy:
                    card['_tw_remote'] = _card_payload_from_row(energy, 'images')
    names = {}
    for card in misses:
        name = card.get('card_name')
        if name not in names:
            names[name] = _fetch_tw_names(name)
        card['_tw_names'] = names[name]
        if by_id and not card.get('_tw_remote'):
            card['_tw_remote'] = _find_tw_by_tcgdex(card)


def prefetched_match(cursor, card):
    if rejected(cursor, card):
        return None
    return _lookup_tw_names(cursor, card.get('_tw_names'),
                            _preferred_card_type(card.get('section'), card.get('card_name') or ''))


def _catalog_available(cursor, table: str) -> bool:
    # A source deck is independent of the optional local card catalogues.
    # Do not open a failed PostgreSQL transaction by querying a missing table.
    conn = cursor.connection
    return _db.has_table(conn, table) and bool(_db.one(conn, f'SELECT 1 FROM {table} LIMIT 1'))


def save_decklist(cursor, deck_id: str, parsed: dict, *, generation: int | None = None, stamp_fetched_at: bool = False) -> None:
    language = parsed["language"]
    mode = parsed["mode"]
    if language == "jp" and mode == "normal":
        raw_column = "raw_jp_text"
    elif language == "en" and mode == "normal":
        raw_column = "raw_en_text"
    elif language == "jp":
        raw_column = "raw_jp_bling_text"
    else:
        raw_column = "raw_en_bling_text"

    fetched_clause = ", fetched_at = CURRENT_TIMESTAMP" if stamp_fetched_at else ""
    cursor.execute(
        f"""
        UPDATE limitless_decks
        SET title = COALESCE(NULLIF(%s, ''), title){fetched_clause},
            {raw_column} = %s
        WHERE deck_id = %s
        """,
        (parsed.get("title"), parsed.get("raw_text"), deck_id),
    )

    cursor.execute(
        """
        DELETE FROM limitless_deck_cards
        WHERE deck_id = %s AND language = %s AND mode = %s
        """,
        (deck_id, language, mode),
    )

    has_009 = _has_limitless_009(getattr(cursor, 'connection', None))
    check_jp = language == 'jp' and _catalog_available(cursor, 'jp_cards')
    check_tw = _catalog_available(cursor, 'cards')
    gen = int(generation or 1)
    for idx, card in enumerate(parsed.get("cards", []), start=1):
        line_order = card.get("line_order") if card.get("line_order") is not None else idx
        card_count = card.get("count") if card.get("count") is not None else 1
        local_jp_card_id = None
        if check_jp:
            local_jp_card_id = find_local_jp_card(
                cursor, card.get("set_code"), card.get("set_number"), card.get("card_name"),
            )
        local_tw_card_id, conf = None, 0.0
        if check_tw:
            source = {k: card.get(k) for k in ('set_code', 'set_number', 'card_name', 'section')}
            source['language'] = language
            tw_row, conf = resolve_local_tw_card_row_with_confidence(cursor, source, use_tcgdex=False)
            if not tw_row:
                tw_row = prefetched_match(cursor, dict(source, _tw_names=card.get('_tw_names')))
                conf = 0.75
            if tw_row:
                local_tw_card_id = tw_row.get('card_id')
        if has_009:
            cursor.execute(
                """
                INSERT INTO limitless_deck_cards (
                    deck_id, language, mode, section, line_order, count, card_name,
                    set_code, set_number, local_jp_card_id, local_tw_card_id,
                    limitless_card_url, limitless_image_url, generation, binding_confidence
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (deck_id, language, mode, line_order) DO UPDATE SET
                    section = EXCLUDED.section,
                    count = EXCLUDED.count,
                    card_name = EXCLUDED.card_name,
                    set_code = EXCLUDED.set_code,
                    set_number = EXCLUDED.set_number,
                    local_jp_card_id = EXCLUDED.local_jp_card_id,
                    local_tw_card_id = EXCLUDED.local_tw_card_id,
                    limitless_card_url = EXCLUDED.limitless_card_url,
                    limitless_image_url = EXCLUDED.limitless_image_url,
                    generation = EXCLUDED.generation,
                    binding_confidence = EXCLUDED.binding_confidence
                """,
                (
                    deck_id,
                    language,
                    mode,
                    card.get("section", "unknown"),
                    line_order,
                    card_count,
                    card.get("card_name"),
                    card.get("set_code"),
                    card.get("set_number"),
                    local_jp_card_id,
                    local_tw_card_id,
                    card.get("limitless_card_url"),
                    card.get("limitless_image_url"),
                    gen,
                    float(conf if local_tw_card_id else 0.0),
                ),
            )
        else:
            cursor.execute(
                """
                INSERT INTO limitless_deck_cards (
                    deck_id, language, mode, section, line_order, count, card_name,
                    set_code, set_number, local_jp_card_id, local_tw_card_id,
                    limitless_card_url, limitless_image_url
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (deck_id, language, mode, line_order) DO UPDATE SET
                    section = EXCLUDED.section,
                    count = EXCLUDED.count,
                    card_name = EXCLUDED.card_name,
                    set_code = EXCLUDED.set_code,
                    set_number = EXCLUDED.set_number,
                    local_jp_card_id = EXCLUDED.local_jp_card_id,
                    local_tw_card_id = EXCLUDED.local_tw_card_id,
                    limitless_card_url = EXCLUDED.limitless_card_url,
                    limitless_image_url = EXCLUDED.limitless_image_url
                """,
                (
                    deck_id,
                    language,
                    mode,
                    card.get("section", "unknown"),
                    line_order,
                    card_count,
                    card.get("card_name"),
                    card.get("set_code"),
                    card.get("set_number"),
                    local_jp_card_id,
                    local_tw_card_id,
                    card.get("limitless_card_url"),
                    card.get("limitless_image_url"),
                ),
            )


def _next_deck_mode_generation(cursor, deck_id: str, mode: str) -> int:
    if not _has_limitless_009(getattr(cursor, 'connection', None)):
        return 1
    cursor.execute(
        """
        SELECT GREATEST(
            COALESCE((SELECT MAX(generation) FROM limitless_deck_cards WHERE deck_id = %s AND mode = %s), 0),
            COALESCE((SELECT MAX(generation) FROM limitless_deck_snapshots WHERE deck_id = %s AND mode = %s), 0)
        ) AS max_gen
        """,
        (deck_id, mode, deck_id, mode),
    )
    row = cursor.fetchone()
    return int((row or {}).get("max_gen") or 0) + 1


def publish_deck_mode(
    cursor,
    deck_id: str,
    mode: str,
    jp_parsed: dict,
    en_parsed: dict,
    *,
    save_fn=None,
    map_fn=None,
) -> tuple[int, list[str]]:
    """Atomically publish a validated (jp, en) pair for (deck_id, mode) under one shared generation."""
    gen = _next_deck_mode_generation(cursor, deck_id, mode)
    saver = save_fn or save_decklist
    mapper = map_fn or create_mappings_for_deck
    saver(cursor, deck_id, jp_parsed, generation=gen, stamp_fetched_at=False)
    saver(cursor, deck_id, en_parsed, generation=gen, stamp_fetched_at=False)

    if _has_limitless_009(getattr(cursor, 'connection', None)):
        for lang, parsed in (("jp", jp_parsed), ("en", en_parsed)):
            cards = parsed.get("cards") or []
            total = sum(int(c.get("count") or 0) for c in cards)
            cursor.execute(
                """
                INSERT INTO limitless_deck_snapshots (
                    deck_id, mode, language, generation, raw_hash,
                    card_count, line_count, status, gap_reason, fetched_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'published', '', CURRENT_TIMESTAMP)
                ON CONFLICT (deck_id, mode, language) DO UPDATE SET
                    generation = EXCLUDED.generation,
                    raw_hash = EXCLUDED.raw_hash,
                    card_count = EXCLUDED.card_count,
                    line_count = EXCLUDED.line_count,
                    status = 'published',
                    gap_reason = '',
                    fetched_at = CURRENT_TIMESTAMP
                """,
                (deck_id, mode, lang, gen, parsed.get("raw_hash") or "", total, len(cards)),
            )
        cursor.execute(
            "DELETE FROM limitless_deck_staging WHERE deck_id = %s AND mode = %s",
            (deck_id, mode),
        )

    warnings = []
    try:
        with _db.savepoint(cursor.connection):
            mapper(cursor, deck_id, mode, generation=gen)
    except Exception as exc:
        warnings.append(str(exc))
    return gen, warnings


def stage_decklist_gap(
    cursor,
    deck_id: str,
    mode: str,
    jp_parsed: dict | None,
    en_parsed: dict | None,
    gap_reason: str,
) -> None:
    """Stage partial language output and record gap WITHOUT touching existing published deck cards."""
    if not _has_limitless_009(getattr(cursor, 'connection', None)):
        return
    next_gen = _next_deck_mode_generation(cursor, deck_id, mode)
    for lang, parsed in (("jp", jp_parsed), ("en", en_parsed)):
        if parsed and parsed.get("cards"):
            cursor.execute(
                """
                INSERT INTO limitless_deck_staging (
                    deck_id, mode, language, generation, raw_hash, title, raw_text, cards_json, staged_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, CURRENT_TIMESTAMP)
                ON CONFLICT (deck_id, mode, language) DO UPDATE SET
                    generation = EXCLUDED.generation,
                    raw_hash = EXCLUDED.raw_hash,
                    title = EXCLUDED.title,
                    raw_text = EXCLUDED.raw_text,
                    cards_json = EXCLUDED.cards_json,
                    staged_at = CURRENT_TIMESTAMP
                """,
                (
                    deck_id,
                    mode,
                    lang,
                    next_gen,
                    parsed.get("raw_hash") or "",
                    parsed.get("title") or "",
                    parsed.get("raw_text") or "",
                    json.dumps(parsed.get("cards") or [], ensure_ascii=False),
                ),
            )
        cursor.execute(
            """
            INSERT INTO limitless_deck_snapshots (
                deck_id, mode, language, generation, raw_hash,
                card_count, line_count, status, gap_reason, fetched_at
            ) VALUES (%s, %s, %s, 0, '', 0, 0, 'partial', %s, CURRENT_TIMESTAMP)
            ON CONFLICT (deck_id, mode, language) DO UPDATE SET
                status = 'partial',
                gap_reason = EXCLUDED.gap_reason
            """,
            (deck_id, mode, lang, str(gap_reason or "incomplete")[:250]),
        )


def _verify_jp_en_pair_identity(cursor, row: dict) -> tuple[bool, bool]:
    """Return (verified_match, contradicted). Guards equal-count swapped-order pairs."""
    jp_set = row.get("jp_set_code")
    jp_num = row.get("jp_set_number")
    en_set = row.get("en_set_code")
    en_num = row.get("en_set_number")
    jp_name = str(row.get("jp_name") or "").strip()
    en_name = str(row.get("en_name") or "").strip()

    def hub_check(hub):
        jp_key = hub.resolve_to_logical(set_code=jp_set, set_number=jp_num)
        en_pivot = make_jp_pivot_key(en_set, en_num)
        en_key = hub.resolve_to_logical(source='limitless_en', external_key=en_pivot) if en_pivot else None
        if not en_key and en_name:
            en_key = hub.resolve_to_logical(en_name=en_name)
        return jp_key, en_key

    jp_key, en_key = try_hub(getattr(cursor, 'connection', None), hub_check) or (None, None)
    if jp_key and en_key:
        if jp_key == en_key:
            return True, False
        return False, True

    jp_energy = ENERGY_NAME_MAP.get(jp_name)
    en_energy = ENERGY_NAME_MAP.get(en_name)
    if jp_energy and en_energy:
        return (jp_energy == en_energy), (jp_energy != en_energy)

    jp_tw = JP_TW_NAME_MAP.get(jp_name)
    en_tw = JP_TW_NAME_MAP.get(en_name)
    if jp_tw and en_tw:
        return (jp_tw == en_tw), (jp_tw != en_tw)

    if jp_set and jp_num and en_set and en_num:
        cursor.execute(
            """
            SELECT en_set_code, en_set_number, confidence
            FROM limitless_card_mapping
            WHERE jp_set_code = %s AND jp_set_number = %s AND confidence >= 0.95
            """,
            (jp_set, jp_num),
        )
        known = cursor.fetchall()
        if known:
            if any(k.get("en_set_code") == en_set and k.get("en_set_number") == en_num for k in known):
                return True, False
            return False, True

    return False, False


def create_mappings_for_deck(cursor, deck_id: str, mode: str, *, generation: int | None = None) -> int:
    has_009 = _has_limitless_009(getattr(cursor, 'connection', None))
    gen_join = "AND en.generation = jp.generation" if has_009 else ""
    gen_filter = "AND jp.generation = %s" if (has_009 and generation is not None) else ""
    params: list = [deck_id, mode]
    if has_009 and generation is not None:
        params.append(int(generation))
    cursor.execute(
        f"""
        SELECT
            jp.section, jp.count, jp.line_order, jp.local_tw_card_id,
            jp.set_code AS jp_set_code, jp.set_number AS jp_set_number, jp.card_name AS jp_name,
            en.set_code AS en_set_code, en.set_number AS en_set_number, en.card_name AS en_name
        FROM limitless_deck_cards jp
        JOIN limitless_deck_cards en
          ON en.deck_id = jp.deck_id
         AND en.mode = jp.mode
         {gen_join}
         AND en.line_order = jp.line_order
         AND en.section = jp.section
         AND en.count = jp.count
        WHERE jp.deck_id = %s
          AND jp.language = 'jp'
          AND en.language = 'en'
          AND jp.mode = %s
          {gen_filter}
          AND jp.count > 0
          AND COALESCE(jp.set_code, '') <> ''
          AND COALESCE(jp.set_number, '') <> ''
          AND COALESCE(en.set_code, '') <> ''
          AND COALESCE(en.set_number, '') <> ''
        ORDER BY jp.section, jp.line_order
        """,
        tuple(params),
    )
    rows = [dict(r) for r in cursor.fetchall()]

    bucket_sizes: dict[tuple[str, int], int] = {}
    for row in rows:
        bucket = (str(row.get("section") or ""), int(row.get("count") or 0))
        bucket_sizes[bucket] = bucket_sizes.get(bucket, 0) + 1

    accepted_rows = []
    for row in rows:
        bucket = (str(row.get("section") or ""), int(row.get("count") or 0))
        ambiguous = bucket_sizes[bucket] > 1
        verified, contradicted = _verify_jp_en_pair_identity(cursor, row)
        if contradicted:
            continue
        if ambiguous and not verified:
            continue
        confidence = 1.0 if mode == "normal" else 0.9
        row["confidence"] = confidence
        accepted_rows.append(row)

    for row in accepted_rows:
        cursor.execute(
            """
            INSERT INTO limitless_card_mapping (
                jp_set_code, jp_set_number, jp_name,
                en_set_code, en_set_number, en_name,
                mode, confidence, source_deck_id
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (jp_set_code, jp_set_number, en_set_code, en_set_number, mode)
            DO UPDATE SET
                jp_name = COALESCE(NULLIF(EXCLUDED.jp_name, ''), limitless_card_mapping.jp_name),
                en_name = COALESCE(NULLIF(EXCLUDED.en_name, ''), limitless_card_mapping.en_name),
                confidence = CASE
                    WHEN EXCLUDED.confidence > limitless_card_mapping.confidence THEN EXCLUDED.confidence
                    ELSE limitless_card_mapping.confidence
                END,
                source_deck_id = COALESCE(limitless_card_mapping.source_deck_id, EXCLUDED.source_deck_id)
            """,
            (
                row["jp_set_code"],
                row["jp_set_number"],
                row["jp_name"],
                row["en_set_code"],
                row["en_set_number"],
                row["en_name"],
                mode,
                row["confidence"],
                deck_id,
            ),
        )

    def harvest(hub, row):
        if row.get('local_tw_card_id'):
            local_identity(hub, row['local_tw_card_id'])
        link_limitless_pair(hub, row)

    for row in accepted_rows:
        try_hub(getattr(cursor, 'connection', None), harvest, row)
    return len(accepted_rows)


def deck_work(cursor, deck_ids, stale_hours: int, include_bling: bool) -> dict[str, int]:
    """Rank missing (3), gapped (2), stale (1) and verified fresh (0) in one read.

    A pair of snapshot headers alone is not proof of publication. A deleted,
    truncated or mixed-generation card list must go through both languages again.
    """
    ids = list(dict.fromkeys(deck_ids))
    if not ids:
        return {}
    modes = ['normal', 'bling'] if include_bling else ['normal']
    cursor.execute(
        """
        SELECT s.deck_id, s.mode, s.language, s.generation, s.card_count,
               s.status='published' AND s.gap_reason='' AND s.generation>0
                 AND s.raw_hash<>'' AND s.line_count>0 AND s.card_count>0
                 AND count(c.id)=s.line_count AND sum(c.count)=s.card_count
                 AND min(c.line_order)=1 AND max(c.line_order)=s.line_count
                 AND bool_and(c.generation=s.generation AND c.count>0
                     AND btrim(coalesce(c.card_name,''))<>'') AS valid,
               s.fetched_at > CURRENT_TIMESTAMP - %s * interval '1 hour' AS fresh
        FROM limitless_deck_snapshots s
        LEFT JOIN limitless_deck_cards c USING (deck_id, mode, language)
        WHERE s.deck_id=ANY(%s::text[]) AND s.mode=ANY(%s::text[])
        GROUP BY s.deck_id, s.mode, s.language
        """, (int(stale_hours or 0), ids, modes),
    )
    snaps = {(r['deck_id'], r['mode'], r['language']): r for r in cursor.fetchall()}
    work = dict.fromkeys(ids, 0)
    for did in ids:
        for mode in modes:
            jp, en = (snaps.get((did, mode, lang)) for lang in ('jp', 'en'))
            if not jp or not en:
                work[did] = 3
            elif (not jp['valid'] or not en['valid'] or jp['generation'] != en['generation']
                  or jp['card_count'] != en['card_count']):
                work[did] = max(work[did], 2)
            elif not jp['fresh'] or not en['fresh'] or not stale_hours:
                work[did] = max(work[did], 1)
    return work


def deck_needs_fetch(cursor, deck_id: str, stale_hours: int = 24, *, include_bling=False) -> bool:
    return bool(deck_work(cursor, [deck_id], stale_hours, include_bling)[deck_id])


def list_tournaments(q: str = "", page: int = 1, region: str = "", fmt: str = "") -> dict:
    page = max(1, int(page or 1))
    per_page = 20

    conn = database.get_db_connection()
    if not conn:
        return {"success": False, "error": "Database unavailable"}
    try:
        cursor = conn.cursor()
        params = []
        where = ["1=1"]
        if region:
            where.append("t.source_region = %s")
            params.append(region)
        if fmt:
            where.append("COALESCE(t.format, '') = %s")
            params.append(fmt)
        if q:
            for term in [t for t in re.split(r"[\s\u3000]+", q) if t]:
                like = f"%{term.replace('%', '').replace('_', '')}%"
                card_tournament_ids = _matching_tournament_ids_for_card_query(cursor, like)
                where.append(
                    """
                    (
                        t.title ILIKE %s OR t.location ILIKE %s
                        OR EXISTS (
                            SELECT 1
                            FROM limitless_decks d
                            WHERE d.tournament_id = t.tournament_id
                              AND (
                                d.player_name ILIKE %s OR d.archetype ILIKE %s
                                OR d.title ILIKE %s OR d.tags::text ILIKE %s
                              )
                        )
                        OR t.tournament_id = ANY(%s::text[])
                    )
                    """
                )
                params.extend([like] * 6 + [card_tournament_ids])
        where_sql = " AND ".join(where)
        cursor.execute(
            f"""
            SELECT COUNT(*) AS cnt
            FROM limitless_tournaments t
            WHERE {where_sql}
            """,
            params,
        )
        total = cursor.fetchone()["cnt"]
        cursor.execute(
            f"""
            SELECT t.tournament_id, t.source_region, t.title, t.date, t.location,
                   t.format, t.players, t.url, t.last_seen_at,
                   (t.raw_html IS NOT NULL) AS detail_synced
            FROM limitless_tournaments t
            WHERE {where_sql}
            ORDER BY COALESCE(t.date, DATE '1900-01-01') DESC, t.last_seen_at DESC
            LIMIT %s OFFSET %s
            """,
            params + [per_page, (page - 1) * per_page],
        )
        tournaments = [dict(row) for row in cursor.fetchall()]
        tournament_ids = [t["tournament_id"] for t in tournaments]
        stats_by_id = {}
        if tournament_ids:
            cursor.execute(
                """
                WITH ids AS (
                    SELECT unnest(%s::text[]) AS tournament_id
                ),
                entry_stats AS (
                    SELECT e.tournament_id,
                           COUNT(*) AS entry_count,
                           MIN(e.placement) AS best_entry_placement
                    FROM limitless_tournament_deck_entries e
                    JOIN ids ON ids.tournament_id = e.tournament_id
                    WHERE COALESCE(e.is_active, TRUE) = TRUE
                    GROUP BY e.tournament_id
                ),
                deck_stats AS (
                    SELECT d.tournament_id,
                           COUNT(DISTINCT d.deck_id) AS unique_deck_count,
                           COUNT(DISTINCT d.deck_id) FILTER (WHERE d.fetched_at IS NOT NULL) AS fetched_deck_count,
                           MIN(d.placement) AS best_deck_placement
                    FROM limitless_decks d
                    JOIN ids ON ids.tournament_id = d.tournament_id
                    GROUP BY d.tournament_id
                )
                SELECT ids.tournament_id,
                       COALESCE(NULLIF(entry_stats.entry_count, 0), deck_stats.unique_deck_count, 0) AS deck_count,
                       COALESCE(deck_stats.unique_deck_count, 0) AS unique_deck_count,
                       COALESCE(deck_stats.fetched_deck_count, 0) AS fetched_deck_count,
                       COALESCE(entry_stats.best_entry_placement, deck_stats.best_deck_placement) AS best_placement
                FROM ids
                LEFT JOIN entry_stats ON entry_stats.tournament_id = ids.tournament_id
                LEFT JOIN deck_stats ON deck_stats.tournament_id = ids.tournament_id
                """,
                (tournament_ids,),
            )
            stats_by_id = {row["tournament_id"]: dict(row) for row in cursor.fetchall()}

        for row in tournaments:
            item = dict(row)
            item.update(stats_by_id.get(item["tournament_id"], {
                "deck_count": 0,
                "unique_deck_count": 0,
                "fetched_deck_count": 0,
                "best_placement": None,
            }))
            for key in ("date", "last_seen_at"):
                if item.get(key) is not None:
                    item[key] = item[key].isoformat()
            row.clear()
            row.update(item)
        _apply_deck_localization(cursor, tournaments)
        return {
            "success": True,
            "tournaments": tournaments,
            "total": total,
            "page": page,
            "pages": max(1, (total + per_page - 1) // per_page),
        }
    finally:
        conn.close()


def list_tournament_decks(tournament_id: str, q: str = "") -> dict:
    conn = database.get_db_connection()
    if not conn:
        return {"success": False, "error": "Database unavailable"}
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT tournament_id, source_region, title, date, location, format, players, url
                   , (raw_html IS NOT NULL) AS detail_synced
            FROM limitless_tournaments
            WHERE tournament_id = %s
            """,
            (tournament_id,),
        )
        tournament = cursor.fetchone()
        if not tournament:
            return {"success": False, "error": "Tournament not found"}
        active_filter = " AND COALESCE(e.is_active, TRUE) = TRUE" if _has_entry_active_col(conn) else ""
        cursor.execute(
            f"SELECT COUNT(*) AS cnt FROM limitless_tournament_deck_entries e WHERE e.tournament_id = %s{active_filter}",
            (tournament_id,),
        )
        has_entries = cursor.fetchone()["cnt"] > 0
        if has_entries:
            cursor.execute(
                f"""
                SELECT * FROM (
                    SELECT DISTINCT ON (e.entry_id)
                           e.entry_id, e.deck_id, e.tournament_id, e.player_name, e.placement,
                           e.archetype, e.title, e.tags, e.deck_url, e.source_region,
                           e.entry_order, d.fetched_at
                    FROM limitless_tournament_deck_entries e
                    LEFT JOIN limitless_decks d ON d.deck_id = e.deck_id
                    WHERE e.tournament_id = %s{active_filter}
                    ORDER BY e.entry_id, e.last_seen_at DESC
                ) sub
                ORDER BY sub.placement NULLS LAST, sub.entry_order NULLS LAST, sub.player_name ASC NULLS LAST
                """,
                (tournament_id,),
            )
        else:
            cursor.execute(
                """
                SELECT deck_id, tournament_id, player_name, placement, archetype, title,
                       tags, deck_url, source_region, fetched_at
                FROM limitless_decks
                WHERE tournament_id = %s
                ORDER BY placement NULLS LAST, player_name ASC NULLS LAST
                """,
                (tournament_id,),
            )
        decks = []
        for row in cursor.fetchall():
            item = dict(row)
            if item.get("fetched_at") is not None:
                item["fetched_at"] = item["fetched_at"].isoformat()
            if isinstance(item.get("tags"), str):
                try:
                    item["tags"] = json.loads(item["tags"])
                except Exception:
                    item["tags"] = []
            decks.append(item)
        _apply_deck_localization(cursor, decks)
        if q:
            terms = [term for term in re.split(r"[\s\u3000]+", q) if term]
            if terms:
                deck_ids = [deck["deck_id"] for deck in decks if deck.get("deck_id")]
                matches_by_deck = {deck_id: set() for deck_id in deck_ids}
                if deck_ids:
                    for term in terms:
                        like = f"%{term.replace('%', '').replace('_', '')}%"
                        cursor.execute(
                            """
                            SELECT DISTINCT c.deck_id
                            FROM limitless_deck_cards c
                            LEFT JOIN cards tw ON tw.card_id = c.local_tw_card_id AND tw.replaced_by IS NULL AND COALESCE(tw.source,'official')<>'replaced'
                            WHERE c.deck_id = ANY(%s::text[])
                              AND (
                                c.card_name ILIKE %s OR c.set_code ILIKE %s
                                OR c.set_number ILIKE %s OR tw.name ILIKE %s
                              )
                            """,
                            (deck_ids, like, like, like, like),
                        )
                        for row in cursor.fetchall():
                            matches_by_deck.setdefault(row["deck_id"], set()).add(term)

                def deck_matches(deck: dict) -> bool:
                    haystack = " ".join(str(value or "") for value in (
                        deck.get("player_name"), deck.get("archetype"), deck.get("title"),
                        deck.get("archetype_zh"), deck.get("title_zh"),
                        " ".join(deck.get("tags") or []),
                        " ".join(deck.get("tags_zh") or []),
                    )).lower()
                    for term in terms:
                        if term.lower() in haystack:
                            continue
                        if term in matches_by_deck.get(deck.get("deck_id"), set()):
                            continue
                        return False
                    return True

                decks = [deck for deck in decks if deck_matches(deck)]
        tournament = dict(tournament)
        if tournament.get("date") is not None:
            tournament["date"] = tournament["date"].isoformat()
        return {"success": True, "tournament": tournament, "decks": decks}
    finally:
        conn.close()


def list_decks(q: str = "", page: int = 1, sort: str = "date", region: str = "", fmt: str = "") -> dict:
    page = max(1, int(page or 1))
    per_page = 20
    params = []
    where = ["1=1"]
    if region:
        where.append("d.source_region = %s")
        params.append(region)
    if fmt:
        where.append("COALESCE(t.format, '') = %s")
        params.append(fmt)
    if q:
        terms = [t for t in re.split(r"[\s\u3000]+", q) if t]
        for term in terms:
            like = f"%{term.replace('%', '').replace('_', '')}%"
            where.append(
                """
                (
                    d.player_name ILIKE %s OR d.archetype ILIKE %s OR d.title ILIKE %s
                    OR t.title ILIKE %s OR d.tags::text ILIKE %s
                    OR EXISTS (
                        SELECT 1 FROM limitless_deck_cards c
                        LEFT JOIN cards tw ON tw.card_id = c.local_tw_card_id AND tw.replaced_by IS NULL AND COALESCE(tw.source,'official')<>'replaced'
                        WHERE c.deck_id = d.deck_id
                          AND (
                            c.card_name ILIKE %s OR c.set_code ILIKE %s
                            OR c.set_number ILIKE %s OR tw.name ILIKE %s
                          )
                    )
                )
                """
            )
            params.extend([like] * 9)

    order = "COALESCE(t.date, DATE '1900-01-01') DESC, d.placement NULLS LAST"
    if sort == "placement":
        order = "d.placement NULLS LAST, COALESCE(t.date, DATE '1900-01-01') DESC"
    elif sort == "fetched":
        order = "d.fetched_at DESC NULLS LAST"
    elif sort == "player":
        order = "d.player_name ASC NULLS LAST"

    conn = database.get_db_connection()
    if not conn:
        return {"success": False, "error": "Database unavailable"}
    try:
        cursor = conn.cursor()
        where_sql = " AND ".join(where)
        cursor.execute(
            f"""
            SELECT COUNT(*) AS cnt
            FROM limitless_decks d
            LEFT JOIN limitless_tournaments t ON t.tournament_id = d.tournament_id
            WHERE {where_sql}
            """,
            params,
        )
        total = cursor.fetchone()["cnt"]
        cursor.execute(
            f"""
            SELECT d.deck_id, d.player_name, d.placement, d.archetype, d.title,
                   d.tags, d.deck_url, d.source_region, d.fetched_at,
                   t.title AS tournament_title, t.date, t.location, t.format, t.players
            FROM limitless_decks d
            LEFT JOIN limitless_tournaments t ON t.tournament_id = d.tournament_id
            WHERE {where_sql}
            ORDER BY {order}
            LIMIT %s OFFSET %s
            """,
            params + [per_page, (page - 1) * per_page],
        )
        decks = []
        for row in cursor.fetchall():
            item = dict(row)
            if item.get("date") is not None:
                item["date"] = item["date"].isoformat()
            if item.get("fetched_at") is not None:
                item["fetched_at"] = item["fetched_at"].isoformat()
            if isinstance(item.get("tags"), str):
                try:
                    item["tags"] = json.loads(item["tags"])
                except Exception:
                    item["tags"] = []
            decks.append(item)
        _apply_deck_localization(cursor, decks)
        return {
            "success": True,
            "decks": decks,
            "total": total,
            "page": page,
            "pages": max(1, (total + per_page - 1) // per_page),
        }
    finally:
        conn.close()


def _tw_card_from_limitless_card(cursor, card: dict, use_tcgdex: bool = True) -> tuple[dict | None, list[dict]]:
    row = resolve_local_tw_card_row(cursor, card, use_tcgdex=False)
    if not row and use_tcgdex:
        row = prefetched_match(cursor, card)
    candidates = find_local_tw_candidates(
        cursor,
        card.get("set_code") or card.get("jp_set_code"),
        card.get("set_number") or card.get("jp_set_number"),
        card_name=card.get("card_name") or card.get("jp_card_name"),
        section=card.get("section"),
        use_tcgdex=False,  # resolution already tried the permitted fallbacks
    )
    if row and not any(c['card_id'] == row['card_id'] for c in candidates):
        candidates.insert(0, {k: row.get(k) for k in ('card_id', 'name', 'image_file', 'set_code', 'set_number')})
        candidates = candidates[:5]
    return (_card_payload_from_row(row, "images") if row else None), candidates


def _find_basic_energy_tw_row(cursor, jp_name: str | None) -> dict | None:
    return find_local_tw_card_row_by_name(cursor, jp_name, "energy", use_tcgdex=False)


def _copy_limitless_base(card: dict) -> dict:
    base = dict(card)
    base["limitless_image_url"] = base.get("limitless_image_url") or ""
    base["limitless_card_url"] = base.get("limitless_card_url") or ""
    return base


def _tw_detail_card(cursor, jp_card: dict, use_tcgdex: bool = True) -> dict:
    tw_card, candidates = _tw_card_from_limitless_card(cursor, jp_card, use_tcgdex=use_tcgdex)
    if not tw_card and use_tcgdex:
        energy_row = _find_basic_energy_tw_row(cursor, jp_card.get("card_name"))
        tw_card = _card_payload_from_row(energy_row, "images") if energy_row else None
    result = {
        "id": jp_card.get("id"),
        "deck_id": jp_card.get("deck_id"),
        "language": "tw",
        "mode": jp_card.get("mode"),
        "section": jp_card.get("section"),
        "line_order": jp_card.get("line_order"),
        "count": jp_card.get("count"),
        "jp_card_name": jp_card.get("card_name"),
        "jp_set_code": jp_card.get("set_code"),
        "jp_set_number": jp_card.get("set_number"),
        "limitless_card_url": jp_card.get("limitless_card_url") or "",
        "limitless_image_url": jp_card.get("limitless_image_url") or "",
        "tw_candidates": candidates,
        "missing": tw_card is None,
    }
    if tw_card:
        result.update({
            "card_id": tw_card.get("card_id"),
            "local_tw_card_id": tw_card.get("card_id"),
            "card_name": tw_card.get("name"),
            "name": tw_card.get("name"),
            "card_type": tw_card.get("card_type"),
            "set_code": tw_card.get("set_code"),
            "set_number": tw_card.get("set_number"),
            "image_url": tw_card.get("image_url") or jp_card.get("limitless_image_url") or "",
            "skills": tw_card.get("skills", []),
            "skills_json": tw_card.get("skills_json"),
            "element_type": tw_card.get("element_type"),
            "sub_type": tw_card.get("sub_type"),
            "hp": tw_card.get("hp"),
            "rarity": tw_card.get("rarity"),
            "logic": database.get_card_logic(tw_card.get("card_id")),
        })
    else:
        result.update({
            "card_id": None,
            "local_tw_card_id": None,
            "card_name": jp_card.get("card_name"),
            "name": jp_card.get("card_name"),
            "set_code": jp_card.get("set_code"),
            "set_number": jp_card.get("set_number"),
            "image_url": jp_card.get("limitless_image_url") or "",
            "skills": [],
        })
    return result


def _tw_card_from_joined_row(jp_card: dict, include_debug: bool = False) -> dict:
    tw_card_id = jp_card.get("tw_card_id") or jp_card.get("local_tw_card_id")
    image_url = _image_url_for({"image_file": jp_card.get("tw_image_file")}, "images") if tw_card_id else ""
    result = {
        "id": jp_card.get("id"),
        "deck_id": jp_card.get("deck_id"),
        "language": "tw",
        "mode": jp_card.get("mode"),
        "section": jp_card.get("section"),
        "line_order": jp_card.get("line_order"),
        "count": jp_card.get("count"),
        "jp_card_name": jp_card.get("card_name"),
        "jp_set_code": jp_card.get("set_code"),
        "jp_set_number": jp_card.get("set_number"),
        "limitless_card_url": jp_card.get("limitless_card_url") or "",
        "limitless_image_url": jp_card.get("limitless_image_url") or "",
        "missing": not bool(tw_card_id),
    }
    if tw_card_id:
        result.update({
            "card_id": tw_card_id,
            "local_tw_card_id": tw_card_id,
            "card_name": jp_card.get("tw_name"),
            "name": jp_card.get("tw_name"),
            "card_type": jp_card.get("tw_card_type"),
            "set_code": jp_card.get("tw_set_code"),
            "set_number": jp_card.get("tw_set_number"),
            "image_url": image_url or jp_card.get("limitless_image_url") or "",
            "element_type": jp_card.get("tw_element_type"),
            "sub_type": jp_card.get("tw_sub_type"),
            "hp": jp_card.get("tw_hp"),
            "rarity": jp_card.get("tw_rarity"),
        })
        if include_debug:
            result["skills_json"] = jp_card.get("tw_skills_json")
            result["skills"] = parse_skills(jp_card.get("tw_skills_json"))
    else:
        result.update({
            "card_id": None,
            "local_tw_card_id": None,
            "card_name": jp_card.get("card_name"),
            "name": jp_card.get("card_name"),
            "set_code": jp_card.get("set_code"),
            "set_number": jp_card.get("set_number"),
            "image_url": jp_card.get("limitless_image_url") or "",
            "skills": [] if include_debug else None,
        })
    if not include_debug:
        result.pop("skills", None)
    return result


def _same_set_number(card: dict, set_code: str | None, set_number: str | None) -> bool:
    set_info = card.get("set") or {}
    if str(set_info.get("id") or "") != str(set_code or ""):
        return False
    local_id = str(card.get("localId") or "").strip()
    return local_id in set_number_candidates(set_number)


def _tcgdex_direct_ids(set_code: str | None, set_number: str | None) -> list[str]:
    """由 set_code + set_number 組 tcgdex 卡 ID（例如 SV2a-025），命中就免晒 search fan-out。"""
    code = str(set_code or "").strip()
    if not code or not re.fullmatch(r"[A-Za-z0-9]+", code):
        return []
    ids = []
    for candidate in set_number_candidates(set_number):
        if re.fullmatch(r"[0-9A-Za-z]+", candidate):
            ids.append(f"{code}-{candidate}")
    return ids


def _find_tw_by_tcgdex(jp_card: dict) -> dict | None:
    name = str(jp_card.get("card_name") or "").strip()
    if not name:
        return None
    client = get_tcgdex_client()
    source_cards = []
    direct_ids = _tcgdex_direct_ids(jp_card.get("set_code"), jp_card.get("set_number"))
    for direct_id in direct_ids:
        direct = client.get_card("ja", direct_id)
        if direct:
            source_cards = [direct]
            break
        zh_direct = client.get_card("zh-tw", direct_id)
        if zh_direct:
            source_cards = [zh_direct]
            break
    if not source_cards:
        try:
            source_cards = client.search_cards_full("ja", name)
        except Exception:
            source_cards = []
    matched_ids = []
    for source in source_cards:
        if _same_set_number(source, jp_card.get("set_code"), jp_card.get("set_number")):
            matched_ids.append(source.get("id"))
            continue
        target = client.get_card("zh-tw", source.get("id", ""))
        if not target:
            continue
        source_sig = _skill_signature_from_list(_tcgdex_skills(source))
        target_sig = _skill_signature_from_list(_tcgdex_skills(target))
        source_desc = str(source.get("description") or source.get("effect") or "").strip()
        target_desc = str(target.get("description") or target.get("effect") or "").strip()
        if source_sig and source_sig == target_sig:
            matched_ids.append(source.get("id"))
        elif source_desc and source_desc == target_desc:
            matched_ids.append(source.get("id"))
    for card_id in matched_ids:
        with closing(database.get_db_connection()) as conn:
            row = _db.one(conn, 'SELECT * FROM cards WHERE card_id=%s', card_id)
        if row:
            return _card_payload_from_row(row, "images")
        target = client.get_card("zh-tw", card_id)
        if target:
            payload = {
                "card_id": target.get("id", ""),
                "id": target.get("id", ""),
                "name": target.get("name", ""),
                "card_name": target.get("name", ""),
                "card_type": target.get("category", ""),
                "sub_type": target.get("stage") or target.get("trainerType") or target.get("energyType") or "",
                "hp": int(target.get("hp") or 0),
                "element_type": (target.get("types") or [""])[0],
                "set_code": (target.get("set") or {}).get("id", ""),
                "set_number": str(target.get("localId") or ""),
                "image_url": _tcgdex_image_url(target.get("image", "")),
                "image_file": _tcgdex_image_url(target.get("image", "")),
                "skills": _tcgdex_skills(target),
                "source": "tcgdex",
            }
            return payload
    return None


def _tw_import_card(cursor, joined_row: dict, use_tcgdex: bool = True) -> dict | None:
    """匯入用嘅對卡：joined query 已對到就直接用，缺先走完整匹配鏈 + tcgdex fallback。"""
    if rejected(cursor, joined_row):
        return None
    if joined_row.get("tw_card_id"):
        # LEFT JOIN 已帶齊 cards 欄位，唔使再逐張 SELECT
        return _tw_card_from_joined_row(joined_row, include_debug=True)
    row = resolve_local_tw_card_row(cursor, joined_row, use_tcgdex=False)
    if not row and use_tcgdex:
        row = prefetched_match(cursor, joined_row)
    if not row:
        return None
    persist_local_tw_binding(cursor, joined_row, row.get("card_id"))
    return _card_payload_from_row(row, "images")


def _import_entry(conn, cursor, deck_id: str, entry_id: str):
    # The list is shared, but player and placement belong to one live result.
    active = ' AND COALESCE(is_active, TRUE)' if _has_entry_active_col(conn) else ''
    cursor.execute(
        'SELECT tournament_id, player_name, placement FROM limitless_tournament_deck_entries '
        'WHERE entry_id = %s AND deck_id = %s' + active, (entry_id, deck_id),
    )
    entry = cursor.fetchone()
    return dict(entry) if entry else None


def import_deck(deck_id: str, language: str = "tw", mode: str = "normal", *, use_tcgdex: bool = True,
                entry_id: str | None = None) -> dict:
    if entry_id is not None and (not isinstance(entry_id, str) or not entry_id.strip() or len(entry_id) > 512 or '\0' in entry_id):
        return {"success": False, "error": "無效的賽事排名編號。", "code": "invalid_entry"}
    changed = {"success": False, "error": "賽事排名已更新，請重新選擇選手。", "code": "entry_changed"}
    if language != "tw":
        return {"success": False, "error": "Only Traditional Chinese import is supported"}
    mode = mode if mode in ("normal", "bling") else "normal"
    try:
        conn = database.get_db_connection()
        if not conn:
            return {"success": False, "error": "Database unavailable"}
        try:
            cursor = conn.cursor()
            if entry_id is not None:
                entry = _import_entry(conn, cursor, deck_id, entry_id)
                if not entry:
                    return changed
            deck = _fetch_deck_row(cursor, deck_id)
            if not deck:
                return {"success": False, "error": "Deck not found"}

            # 一條 joined query 攞指定 mode 嘅 jp 卡線同 tw 對應欄位，唔使撈晒四份語言×mode
            cursor.execute(
                """
                SELECT c.*,
                       tw.card_id AS tw_card_id,
                       tw.name AS tw_name,
                       tw.card_type AS tw_card_type,
                       tw.sub_type AS tw_sub_type,
                       tw.regulation_mark AS tw_regulation_mark,
                       tw.hp AS tw_hp,
                       tw.element_type AS tw_element_type,
                       tw.image_file AS tw_image_file,
                       tw.rarity AS tw_rarity,
                       tw.set_code AS tw_set_code,
                       tw.set_number AS tw_set_number,
                       tw.skills_json AS tw_skills_json
                FROM limitless_deck_cards c
                LEFT JOIN cards tw ON tw.card_id = c.local_tw_card_id AND tw.replaced_by IS NULL AND COALESCE(tw.source,'official')<>'replaced'
                WHERE c.deck_id = %s AND c.language = 'jp' AND c.mode = %s
                ORDER BY c.line_order
                """,
                (deck_id, mode),
            )
            joined_rows = [dict(row) for row in cursor.fetchall()]
            if not joined_rows:
                return {
                    "success": False,
                    "error": f"此牌組在 {mode} 模式尚無日文牌表，無法匯入",
                    "code": "empty_source",
                }
            missing_rows = [row for row in joined_rows if not row.get('tw_card_id')]
            if use_tcgdex and missing_rows:
                conn.close()
                prefetch_tcgdex(missing_rows, by_id=True)
                conn = database.get_db_connection()
                cursor = conn.cursor()

            # 逐行對卡（先 local_tw_card_id → Hub → set/number → 按名 → tcgdex），結果同 logic 都 batch 化
            resolved = {}
            logic_ids = []
            seen_logic_ids = set()
            for row in joined_rows:
                tw_card = _tw_import_card(cursor, row, use_tcgdex=use_tcgdex)
                if use_tcgdex and not (tw_card and tw_card.get("card_id")) and not rejected(cursor, row):
                    tw_card = row.get('_tw_remote')
                    # tcgdex 對到而 cards 表真係有呢張卡，先寫入綁定；
                    # 純 tcgdex payload（cards 表冇）唔寫，避免 JOIN 唔到的死綁定
                    if tw_card and tw_card.get("card_id") and tw_card.get("source") == "tcgdex":
                        cursor.execute("SELECT 1 FROM cards WHERE card_id = %s", (str(tw_card["card_id"]),))
                        if cursor.fetchone():
                            persist_local_tw_binding(cursor, row, tw_card["card_id"])
                if tw_card and tw_card.get("card_id"):
                    resolved[row.get("id")] = tw_card
                    logic_id = str(tw_card.get("card_id"))
                    if logic_id not in seen_logic_ids:
                        seen_logic_ids.add(logic_id)
                        logic_ids.append(logic_id)

            logic_map = database.get_card_logic_batch(logic_ids)

            imported = []
            missing = []
            for row in joined_rows:
                tw_card = resolved.get(row.get("id"))
                count = parse_qty(row.get("count"))
                if count is None or count > 60:
                    return {"success": False, "error": "牌表張數無效", "code": "invalid_qty"}
                if tw_card:
                    item = dict(tw_card)
                    item["name"] = item.get("name") or row.get("tw_name") or row.get("card_name")
                    item["card_name"] = item.get("card_name") or item.get("name")
                    item["logic"] = logic_map.get(str(item.get("card_id")))
                    # The joined id identifies the Limitless line, never the printing.
                    item["id"] = item["card_id"]
                    if row.get("tw_card_id"):
                        item["regulation_mark"] = row.get("tw_regulation_mark")
                        item["image_file"] = row.get("tw_image_file")
                    imported.extend(expand_instances([{"card": item, "qty": count}]))
                else:
                    missing.append({
                        "count": row.get("count"),
                        "jp_name": row.get("card_name"),
                        "jp_code": f"{row.get('set_code')} {row.get('set_number')}".strip(),
                        "section": row.get("section"),
                        "limitless_image_url": row.get("limitless_image_url") or row.get("image_url") or "",
                    })

            # Resolving missing cards can release the connection for a remote
            # lookup. Do not acknowledge a retired or reassigned result.
            if entry_id is not None and _import_entry(conn, cursor, deck_id, entry_id) != entry:
                conn.rollback()
                return changed
            conn.commit()
            deck_payload = _localized_deck(cursor, deck)
            total_count = sum(parse_qty(r.get("count")) or 0 for r in joined_rows)
            return {
                "success": True,
                "deck_id": deck_id,
                **({"entry_id": entry_id, "entry": entry} if entry_id is not None else {}),
                "language": language,
                "mode": mode,
                "name": deck_payload.get("archetype_zh") or deck_payload.get("title_zh") or deck_payload.get("archetype") or deck_payload.get("title") or deck_id,
                "deck": imported,
                "missing": missing,
                "imported_count": len(imported),
                "total_count": total_count,
            }
        finally:
            conn.close()
    except Exception:
        return {"success": False, "error": "讀取牌表失敗，請稍後再試。"}


def _serialize_deck_row(deck: dict) -> dict:
    result = dict(deck)
    for key in ("date", "fetched_at"):
        if result.get(key) is not None:
            result[key] = result[key].isoformat()
    if isinstance(result.get("tags"), str):
        try:
            result["tags"] = json.loads(result["tags"])
        except Exception:
            result["tags"] = []
    return result


def _fetch_deck_row(cursor, deck_id: str) -> dict | None:
    cursor.execute(
        """
        SELECT d.*, t.title AS tournament_title, t.date, t.location, t.format, t.players
        FROM limitless_decks d
        LEFT JOIN limitless_tournaments t ON t.tournament_id = d.tournament_id
        WHERE d.deck_id = %s
        """,
        (deck_id,),
    )
    return cursor.fetchone()


def _localized_deck(cursor, deck: dict) -> dict:
    item = _serialize_deck_row(deck)
    _apply_deck_localization(cursor, [item])
    return item


def get_deck_metadata(deck_id: str) -> dict:
    conn = database.get_db_connection()
    if not conn:
        return {"success": False, "error": "Database unavailable"}
    try:
        cursor = conn.cursor()
        deck = _fetch_deck_row(cursor, deck_id)
        if not deck:
            return {"success": False, "error": "Deck not found"}

        cursor.execute(
            """
            SELECT language, mode, COUNT(*) AS card_kinds, COALESCE(SUM(count), 0) AS card_count
            FROM limitless_deck_cards
            WHERE deck_id = %s
            GROUP BY language, mode
            """,
            (deck_id,),
        )
        counts = {"jp": {}, "en": {}, "tw": {}}
        available = {"jp": {}, "en": {}, "tw": {}}
        for row in cursor.fetchall():
            language = row["language"]
            mode = row["mode"]
            info = {"card_kinds": row["card_kinds"], "card_count": int(row["card_count"] or 0)}
            counts[language][mode] = info
            available[language][mode] = row["card_kinds"] > 0
            if language == "jp":
                counts["tw"][mode] = info
                available["tw"][mode] = row["card_kinds"] > 0

        return {
            "success": True,
            "deck": _localized_deck(cursor, deck),
            "available": available,
            "counts": counts,
            "cards": {"jp": {}, "en": {}, "tw": {}},
        }
    finally:
        conn.close()


def _slim_limitless_card(card: dict, include_debug: bool = False) -> dict:
    keep = {
        "id", "deck_id", "language", "mode", "section", "line_order", "count",
        "card_name", "name", "set_code", "set_number", "image_url",
        "limitless_card_url", "limitless_image_url", "card_id", "local_tw_card_id",
        "jp_card_name", "jp_set_code", "jp_set_number", "missing",
    }
    result = {key: card.get(key) for key in keep if key in card}
    if include_debug:
        for key in ("local_jp_card_id", "tw_candidates", "skills", "skills_json", "logic"):
            if key in card:
                result[key] = card.get(key)
    return result


def get_deck_cards(deck_id: str, language: str = "tw", mode: str = "normal", include_debug: bool = False,
                   *, use_tcgdex: bool = True) -> dict:
    language = language if language in ("tw", "jp", "en") else "tw"
    mode = mode if mode in ("normal", "bling") else "normal"
    conn = database.get_db_connection()
    if not conn:
        return {"success": False, "error": "Database unavailable"}
    try:
        cursor = conn.cursor()
        deck = _fetch_deck_row(cursor, deck_id)
        if not deck:
            return {"success": False, "error": "Deck not found"}

        source_language = "jp" if language == "tw" else language
        cursor.execute(
            """
            SELECT c.*,
                   jp.image_file AS jp_image_file,
                   tw.card_id AS tw_card_id,
                   tw.name AS tw_name,
                   tw.card_type AS tw_card_type,
                   tw.sub_type AS tw_sub_type,
                   tw.hp AS tw_hp,
                   tw.element_type AS tw_element_type,
                   tw.image_file AS tw_image_file,
                   tw.rarity AS tw_rarity,
                   tw.set_code AS tw_set_code,
                   tw.set_number AS tw_set_number,
                   tw.skills_json AS tw_skills_json
            FROM limitless_deck_cards c
            LEFT JOIN jp_cards jp ON jp.card_id = c.local_jp_card_id
            LEFT JOIN cards tw ON tw.card_id = c.local_tw_card_id AND tw.replaced_by IS NULL AND COALESCE(tw.source,'official')<>'replaced'
            WHERE c.deck_id = %s AND c.language = %s AND c.mode = %s
            ORDER BY c.line_order
            """,
            (deck_id, source_language, mode),
        )
        cards = []
        rows = [dict(row) for row in cursor.fetchall()]
        if language == 'tw' and include_debug and use_tcgdex and rows:
            conn.close()
            prefetch_tcgdex(rows)
            conn = database.get_db_connection()
            cursor = conn.cursor()
        for card in rows:
            jp_row = {"image_file": card.pop("jp_image_file", None)}
            if language == "tw":
                if include_debug:
                    for key in (
                        "tw_card_id", "tw_name", "tw_card_type", "tw_sub_type", "tw_hp",
                        "tw_element_type", "tw_image_file", "tw_rarity", "tw_set_code",
                        "tw_set_number", "tw_skills_json",
                    ):
                        card.pop(key, None)
                    tw_card = _tw_detail_card(cursor, card, use_tcgdex=use_tcgdex)
                else:
                    # Unified read-only TW projection shared by slim/debug/full (zero DB writes).
                    if rejected(cursor, card):
                        card['tw_card_id'] = card['local_tw_card_id'] = None
                    elif not card.get('tw_card_id'):
                        local = resolve_local_tw_card_row(cursor, card, use_tcgdex=False)
                        if local:
                            card.update({'tw_' + key: local.get(key) for key in (
                                'card_id', 'name', 'card_type', 'sub_type', 'hp', 'element_type',
                                'image_file', 'rarity', 'set_code', 'set_number', 'skills_json')})
                    tw_card = _tw_card_from_joined_row(card, include_debug=False)
                cards.append(_slim_limitless_card(tw_card, include_debug=include_debug))
            else:
                tw_row = {"image_file": card.pop("tw_image_file", None)}
                for key in (
                    "tw_card_id", "tw_name", "tw_card_type", "tw_sub_type", "tw_hp",
                    "tw_element_type", "tw_rarity", "tw_set_code", "tw_set_number",
                    "tw_skills_json",
                ):
                    card.pop(key, None)
                if language == "jp":
                    card["image_url"] = _image_url_for(jp_row, "images_jp") or card.get("limitless_image_url") or ""
                else:
                    card["image_url"] = card.get("limitless_image_url") or _image_url_for(tw_row, "images")
                cards.append(_slim_limitless_card(card, include_debug=include_debug))

        return {
            "success": True,
            "deck": _localized_deck(cursor, deck),
            "language": language,
            "mode": mode,
            "cards": cards,
        }
    finally:
        conn.close()


def get_deck_detail(deck_id: str, *, use_tcgdex: bool = True) -> dict:
    conn = database.get_db_connection()
    if not conn:
        return {"success": False, "error": "Database unavailable"}
    try:
        cursor = conn.cursor()
        deck = _fetch_deck_row(cursor, deck_id)
        if not deck:
            return {"success": False, "error": "Deck not found"}

        cursor.execute(
            """
            SELECT c.*,
                   jp.image_file AS jp_image_file,
                   tw.image_file AS tw_image_file
            FROM limitless_deck_cards c
            LEFT JOIN jp_cards jp ON jp.card_id = c.local_jp_card_id
            LEFT JOIN cards tw ON tw.card_id = c.local_tw_card_id AND tw.replaced_by IS NULL AND COALESCE(tw.source,'official')<>'replaced'
            WHERE c.deck_id = %s
            ORDER BY c.language, c.mode, c.line_order
            """,
            (deck_id,),
        )
        cards = {"jp": {"normal": [], "bling": []}, "en": {"normal": [], "bling": []}, "tw": {"normal": [], "bling": []}}
        jp_rows = []
        for row in cursor.fetchall():
            card = dict(row)
            jp_row = {"image_file": card.pop("jp_image_file", None)}
            tw_row = {"image_file": card.pop("tw_image_file", None)}
            if card["language"] == "jp":
                card["image_url"] = _image_url_for(jp_row, "images_jp") or card.get("limitless_image_url") or ""
            elif card["language"] == "en":
                card["image_url"] = card.get("limitless_image_url") or _image_url_for(tw_row, "images")
            else:
                card["image_url"] = _image_url_for(tw_row, "images") or card.get("limitless_image_url") or ""
            cards[card["language"]][card["mode"]].append(card)
            if card["language"] == "jp":
                jp_rows.append(card)

        if use_tcgdex and jp_rows:
            conn.close()
            prefetch_tcgdex(jp_rows)
            conn = database.get_db_connection()
            cursor = conn.cursor()
        for jp_card in jp_rows:
            cards["tw"][jp_card["mode"]].append(_tw_detail_card(cursor, jp_card, use_tcgdex=use_tcgdex))
            jp_card.pop('_tw_names', None)
        cursor.execute(
            """
            SELECT * FROM limitless_card_mapping
            WHERE source_deck_id = %s
            ORDER BY mode, id
            """,
            (deck_id,),
        )
        mappings = [dict(row) for row in cursor.fetchall()]

        return {"success": True, "deck": _localized_deck(cursor, deck), "cards": cards, "mappings": mappings}
    finally:
        conn.close()


def recent_logs(limit: int = 20) -> list[dict]:
    conn = database.get_db_connection()
    if not conn:
        return []
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT created_at, level, context, message, detail
            FROM limitless_update_logs
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (limit,),
        )
        logs = []
        for row in cursor.fetchall():
            item = dict(row)
            if item.get("created_at"):
                item["created_at"] = item["created_at"].isoformat()
            logs.append(item)
        return logs
    finally:
        conn.close()
