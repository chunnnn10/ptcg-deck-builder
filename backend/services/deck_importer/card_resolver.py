import json
import re
import unicodedata
from difflib import SequenceMatcher

import requests
from services.card_identity import _db
from services.card_identity.hooks import local_identity, try_hub

from services import update_http

PTCGTW_CARD_API = "https://ptcgtw.shop/index_function/api/mysqli_api_2.php"
PTCGTW_API_PARAMS = "?type=%E5%96%AE%E5%8D%A1%E8%B3%87%E6%96%99&lan=0&format=json&variant_id="
DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
}
SIMILARITY_THRESHOLD = 0.85

# JP/EN → 繁中卡名覆寫表統一由 services.card_name_overrides 提供（單一真相源）。
# 保留同名 module 屬性，向後相容任何 `from card_resolver import JP_TW_NAME_MAP` 嘅呼叫者。
from services.card_name_overrides import (  # noqa: E402
    ENERGY_NAME_MAP,
    JP_TW_NAME_MAP,
    tw_name_candidates,
)

# Kept as a compatibility attribute only; no runtime schema decisions.
_MAPPING_COLUMNS_READY = True


def normalize_text(value):
    value = unicodedata.normalize("NFKC", str(value or "")).lower()
    return re.sub(r"[\s\W_]+", "", value, flags=re.UNICODE)


def normalize_name(value):
    name = normalize_text(value)
    return re.sub(r"(vmax|vstar|ex|gx|v)$", "", name)


def _ratio(left, right):
    left = normalize_text(left)
    right = normalize_text(right)
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, left, right).ratio()


def _safe_json(value):
    if value is None:
        return None
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return None


def _ptcgtw_skills(card):
    skills = []
    ability_name = card.get("ability_name")
    ability_text = card.get("ability_text")
    if ability_name or ability_text:
        skills.append({
            "type": "ability",
            "name": ability_name or "",
            "cost": "",
            "damage": "",
            "effect": ability_text or "",
        })
    attacks = card.get("attacks") or []
    if isinstance(attacks, str):
        attacks = _safe_json(attacks) or []
    for attack in attacks:
        if not isinstance(attack, dict):
            continue
        name = attack.get("name") or attack.get("n") or ""
        effect = attack.get("effect") or attack.get("t") or ""
        damage = attack.get("damage") or attack.get("d") or ""
        cost = attack.get("cost") or attack.get("c") or ""
        if name or effect or damage or cost:
            skills.append({
                "type": "attack",
                "name": name,
                "cost": cost,
                "damage": str(damage or ""),
                "effect": effect,
            })
    return skills


def _local_skills(row):
    skills = _safe_json(row.get("skills_json")) or []
    if isinstance(skills, dict):
        skills = skills.get("skills") or skills.get("attacks") or []
    normalized = []
    for skill in skills:
        if not isinstance(skill, dict):
            continue
        normalized.append({
            "type": skill.get("type") or skill.get("category") or "",
            "name": skill.get("name") or skill.get("ability_name") or "",
            "cost": skill.get("cost") or "",
            "damage": str(skill.get("damage") or ""),
            "effect": skill.get("effect") or skill.get("text") or skill.get("description") or "",
        })
    return normalized


def _skills_signature(skills):
    parts = []
    for skill in skills or []:
        cost = skill.get("cost", "")
        if isinstance(cost, list):
            cost = "".join(str(c) for c in cost)
        parts.append("|".join([
            str(skill.get("type", "")),
            str(skill.get("name", "")),
            str(cost or ""),
            str(skill.get("damage", "")),
            str(skill.get("effect", "")),
        ]))
    return "||".join(parts)


def _set_number_prefix(value):
    return str(value or "").strip().split("/")[0]


def _set_number_candidates(value):
    raw = str(value or "").strip()
    if not raw:
        return []
    prefix = _set_number_prefix(raw)
    values = {raw, prefix}
    if prefix.isdigit():
        values.add(str(int(prefix)))
        values.add(prefix.zfill(3))
    return [v for v in values if v]


def fetch_ptcgtw_card(variant_id, session=None):
    close_session = False
    if session is None:
        session = requests.Session()
        session.headers.update(DEFAULT_HEADERS)
        close_session = True
    try:
        url = f"{PTCGTW_CARD_API}{PTCGTW_API_PARAMS}{variant_id}"
        resp = update_http.request(url, session=session, timeout=10, headers=DEFAULT_HEADERS)
        if resp.status_code != 200:
            return None
        data = resp.json()
        if not data.get("success") or not data.get("data"):
            return None
        card = data["data"]
        card["variant_id"] = card.get("variant_id") or variant_id
        return card
    except Exception:
        return None
    finally:
        if close_session:
            session.close()


def _fetch_mapping(cursor, variant_id):
    cursor.execute("""
        SELECT m.local_card_id, c.*
        FROM id_mapping m
        LEFT JOIN cards c ON c.card_id = m.local_card_id
        WHERE m.external_variant_id = %s
    """, (variant_id,))
    row = cursor.fetchone()
    if row and row.get("card_id"):
        return row
    return None


def _find_by_set_number(cursor, set_code, set_no):
    if not set_no:
        return None
    candidates = _set_number_candidates(set_no)
    if not candidates:
        return None
    set_codes = [code for code in {
        str(set_code or "").strip(),
        str(set_code or "").strip().upper(),
        str(set_no or "").split("/")[-1].strip() if "/" in str(set_no or "") else "",
    } if code]
    if set_codes:
        cursor.execute("""
            SELECT *
            FROM cards
            WHERE UPPER(set_code) = ANY(%s)
              AND (
                  set_number = ANY(%s)
                  OR split_part(set_number, '/', 1) = ANY(%s)
              )
            ORDER BY
              CASE WHEN image_file IS NULL OR image_file = '' THEN 1 ELSE 0 END,
              CASE WHEN skills_json IS NULL THEN 1 ELSE 0 END,
              card_id DESC
            LIMIT 1
        """, ([code.upper() for code in set_codes], candidates, candidates))
        row = cursor.fetchone()
        if row:
            return row
    return None


def _candidate_names(ptcgtw_card):
    names = [
        ptcgtw_card.get("name_tw"),
        ptcgtw_card.get("name_jp"),
        ptcgtw_card.get("name"),
        JP_TW_NAME_MAP.get(ptcgtw_card.get("name_jp") or ""),
        JP_TW_NAME_MAP.get(ptcgtw_card.get("name_tw") or ""),
        ENERGY_NAME_MAP.get(ptcgtw_card.get("name_jp") or ""),
        ENERGY_NAME_MAP.get(ptcgtw_card.get("name_tw") or ""),
    ]
    seen = []
    for name in names:
        text = str(name or "").strip()
        if text and text not in seen:
            seen.append(text)
    # 加入正名嘅歷史寫法（例如「寶可夢中心的大姐姐」↔「寶可夢中心的姐姐」）
    for text in tw_name_candidates(*seen):
        if text not in seen:
            seen.append(text)
    return seen


def _find_energy_by_name(cursor, ptcgtw_card):
    names = _candidate_names(ptcgtw_card)
    raw = " ".join(names)
    if "エネルギー" not in raw and "能量" not in raw:
        return None
    cursor.execute(
        """
        SELECT *
        FROM cards
        WHERE card_type = 'Energy'
          AND (
                name = ANY(%s)
             OR japanese_name = ANY(%s)
          )
        ORDER BY
          CASE WHEN name = ANY(%s) THEN 0 ELSE 1 END,
          CASE WHEN image_file IS NULL OR image_file = '' THEN 1 ELSE 0 END,
          card_id DESC
        LIMIT 1
        """,
        (names, names, names),
    )
    row = cursor.fetchone()
    if row:
        return row
    for name in names:
        if "能量" in name or "エネルギー" in name:
            cursor.execute(
                """
                SELECT *
                FROM cards
                WHERE card_type = 'Energy'
                  AND (name LIKE %s OR japanese_name LIKE %s)
                ORDER BY CASE WHEN image_file IS NULL OR image_file = '' THEN 1 ELSE 0 END
                LIMIT 1
                """,
                (f"%{name}%", f"%{name}%"),
            )
            row = cursor.fetchone()
            if row:
                return row
    return None


def _find_exact_name(cursor, ptcgtw_card):
    names = _candidate_names(ptcgtw_card)
    if not names:
        return None
    cursor.execute(
        """
        SELECT *
        FROM cards
        WHERE name = ANY(%s)
           OR japanese_name = ANY(%s)
        ORDER BY
          CASE WHEN image_file IS NULL OR image_file = '' THEN 1 ELSE 0 END,
          CASE WHEN skills_json IS NULL THEN 1 ELSE 0 END,
          card_id DESC
        LIMIT 1
        """,
        (names, names),
    )
    return cursor.fetchone()


def _find_by_name_skill(cursor, ptcgtw_card):
    name_tw = (ptcgtw_card.get("name_tw") or "").strip()
    if not name_tw:
        return None, 0.0, "missing_name"
    cursor.execute("""
        SELECT *
        FROM cards
        WHERE name = %s
           OR replace(replace(replace(replace(replace(name, 'ex', ''), 'GX', ''), 'VSTAR', ''), 'VMAX', ''), 'V', '')
              = replace(replace(replace(replace(replace(%s, 'ex', ''), 'GX', ''), 'VSTAR', ''), 'VMAX', ''), 'V', '')
        LIMIT 80
    """, (name_tw, name_tw))
    rows = cursor.fetchall()
    if not rows:
        return None, 0.0, "name_not_found"

    source_name = normalize_name(name_tw)
    source_skills = _skills_signature(_ptcgtw_skills(ptcgtw_card))
    source_desc = ptcgtw_card.get("description") or ptcgtw_card.get("card_text") or ""
    best = None
    best_score = 0.0
    best_reason = "low_similarity"

    for row in rows:
        local_name = normalize_name(row.get("name"))
        if local_name != source_name and normalize_text(row.get("name")) != normalize_text(name_tw):
            continue
        local_skills = _skills_signature(_local_skills(row))
        if source_skills and local_skills:
            score = _ratio(source_skills, local_skills)
            reason = "skill_similarity"
        else:
            local_desc = row.get("description") or row.get("flavor_text") or ""
            score = _ratio(source_desc, local_desc)
            reason = "description_similarity"
        if score > best_score:
            best = row
            best_score = score
            best_reason = reason

    if best and best_score >= SIMILARITY_THRESHOLD:
        return best, best_score, best_reason
    return None, best_score, best_reason


def upsert_mapping(cursor, variant_id, local_card_id, confidence="FALLBACK", score=100, source="name_skill_fallback", detail=None):
    detail_json = json.dumps(detail or {}, ensure_ascii=False)
    cursor.execute("""
        INSERT INTO id_mapping (external_variant_id, local_card_id, confidence, score, match_detail, matched_at, source)
        VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP, %s)
        ON CONFLICT (external_variant_id) DO UPDATE SET
            local_card_id = EXCLUDED.local_card_id,
            confidence = EXCLUDED.confidence,
            score = EXCLUDED.score,
            match_detail = EXCLUDED.match_detail,
            matched_at = CURRENT_TIMESTAMP,
            source = EXCLUDED.source
    """, (variant_id, local_card_id, confidence, int(score), detail_json, source))


def normalized_id(value):
    value = str(value).removeprefix('v_')
    return int(value) if value.isdecimal() and 0 < int(value) <= 2147483647 else None


def prefetch_variants(values):
    """Snapshot local misses, close the read transaction, then do all external IO.

    resolve_variant rechecks the Hub and legacy mapping in the write transaction.
    It must never fetch over HTTP using a caller-owned cursor.
    """
    import database
    ids = sorted({v for value in values if (v := normalized_id(value)) is not None})
    if not ids:
        return {}
    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError('Mapping DB unavailable')
    try:
        cur = conn.cursor()
        placeholders = ','.join(['(%s)'] * len(ids))
        cur.execute(f"""WITH wanted(vid) AS (VALUES {placeholders})
            SELECT vid FROM wanted WHERE NOT EXISTS (
              SELECT 1 FROM id_mapping m JOIN cards c ON c.card_id=m.local_card_id
              WHERE m.external_variant_id=wanted.vid) ORDER BY vid""", tuple(ids))
        missing = [r['vid'] for r in cur.fetchall() if not try_hub(conn, _hub_card, r['vid'])]
    finally:
        conn.close()
    if not missing:
        return {}
    session = requests.Session()
    try:
        return {vid: fetch_ptcgtw_card(vid, session) for vid in missing}
    finally:
        session.close()


def _missing_info(variant_id, ptcgtw_card=None, reason="not_found"):
    ptcgtw_card = ptcgtw_card or {}
    return {
        "variant_id": variant_id,
        "name_tw": ptcgtw_card.get("name_tw") or "",
        "name_jp": ptcgtw_card.get("name_jp") or "",
        "set_name": ptcgtw_card.get("set_name") or "",
        "set_no": ptcgtw_card.get("set_no") or "",
        "reason": reason,
        "image_url": ptcgtw_card.get("image_url") or ptcgtw_card.get("image_normal") or "",
    }


def _hub_card(hub, variant_id):
    printing = hub.resolve_to_tw_printing(external_source='ptcgtw_variant', external_key=variant_id)
    if not printing:
        return None
    # Deck consumers need all legacy fields (skills, images, etc.), not a printing DTO.
    row = _db.one(hub.conn, 'SELECT * FROM cards WHERE card_id=%s', printing['card_id'])
    if row and row.get('source') != 'replaced' and not row.get('replaced_by'):
        return row
    return None


def resolve_variant(cursor, variant_id, session=None, write_mapping=True, *, prefetched=None):
    conn = getattr(cursor, 'connection', None)
    variant_id = normalized_id(variant_id)
    if variant_id is None:
        return {'local_card_id': None, 'missing': _missing_info(None, reason='invalid_variant')}
    card = try_hub(conn, _hub_card, variant_id)
    if card:
        return {'local_card_id': card['card_id'], 'card_row': card, 'source': 'identity_hub',
                'ptcgtw_card': None, 'missing': None}

    result = _resolve_legacy_variant(cursor, variant_id, prefetched, write_mapping)
    if write_mapping and result['local_card_id']:
        def remember(hub):
            identity = local_identity(hub, result['local_card_id'])
            if identity:
                hub.bind_alias('ptcgtw_variant', variant_id, **identity, locale='zh-TW',
                               confidence=0.4 if result['source'] == 'name_skill_fallback' else 1.0)
        try_hub(conn, remember)
    return result


def _resolve_legacy_variant(cursor, variant_id, prefetched, write_mapping):
    mapped = _fetch_mapping(cursor, variant_id)
    if mapped:
        return {
            "local_card_id": mapped["card_id"],
            "card_row": mapped,
            "source": "id_mapping",
            "ptcgtw_card": None,
            "missing": None,
        }

    ptcgtw_card = (prefetched or {}).get(variant_id)
    if not ptcgtw_card:
        return {
            "local_card_id": None,
            "card_row": None,
            "source": "missing",
            "ptcgtw_card": None,
            "missing": _missing_info(variant_id, None, "ptcgtw_card_not_found"),
        }

    set_match = _find_by_set_number(
        cursor,
        (ptcgtw_card.get("set_code") or ptcgtw_card.get("set_name") or "").strip(),
        (ptcgtw_card.get("set_no") or "").strip(),
    )
    if set_match:
        if write_mapping:
            upsert_mapping(
                cursor,
                variant_id,
                set_match["card_id"],
                confidence="HIGH",
                score=100,
                source="set_number_fallback",
                detail={
                    "set_name": ptcgtw_card.get("set_name"),
                    "set_no": ptcgtw_card.get("set_no"),
                    "name_tw": ptcgtw_card.get("name_tw"),
                },
            )
        return {
            "local_card_id": set_match["card_id"],
            "card_row": set_match,
            "source": "set_number_fallback",
            "ptcgtw_card": ptcgtw_card,
            "missing": None,
        }

    energy_match = _find_energy_by_name(cursor, ptcgtw_card)
    if energy_match:
        if write_mapping:
            upsert_mapping(
                cursor,
                variant_id,
                energy_match["card_id"],
                confidence="HIGH",
                score=100,
                source="energy_name",
                detail={"name_jp": ptcgtw_card.get("name_jp"), "name_tw": ptcgtw_card.get("name_tw")},
            )
        return {
            "local_card_id": energy_match["card_id"],
            "card_row": energy_match,
            "source": "energy_name",
            "ptcgtw_card": ptcgtw_card,
            "missing": None,
        }

    exact_match = _find_exact_name(cursor, ptcgtw_card)
    if exact_match:
        if write_mapping:
            upsert_mapping(
                cursor,
                variant_id,
                exact_match["card_id"],
                confidence="HIGH",
                score=100,
                source="exact_name",
                detail={"name_jp": ptcgtw_card.get("name_jp"), "name_tw": ptcgtw_card.get("name_tw")},
            )
        return {
            "local_card_id": exact_match["card_id"],
            "card_row": exact_match,
            "source": "exact_name",
            "ptcgtw_card": ptcgtw_card,
            "missing": None,
        }

    name_match, score, reason = _find_by_name_skill(cursor, ptcgtw_card)
    if name_match:
        if write_mapping:
            upsert_mapping(
                cursor,
                variant_id,
                name_match["card_id"],
                confidence="FALLBACK",
                score=round(score * 100),
                source="name_skill_fallback",
                detail={
                    "reason": reason,
                    "similarity": score,
                    "set_name": ptcgtw_card.get("set_name"),
                    "set_no": ptcgtw_card.get("set_no"),
                    "name_tw": ptcgtw_card.get("name_tw"),
                },
            )
        return {
            "local_card_id": name_match["card_id"],
            "card_row": name_match,
            "source": "name_skill_fallback",
            "ptcgtw_card": ptcgtw_card,
            "missing": None,
        }

    return {
        "local_card_id": None,
        "card_row": None,
        "source": "missing",
        "ptcgtw_card": ptcgtw_card,
        "missing": _missing_info(variant_id, ptcgtw_card, reason),
    }


def card_row_to_payload(row, count=1, include_logic=False, logic_loader=None):
    import random
    import time

    cards = []
    base = dict(row)
    try:
        base["skills"] = json.loads(base["skills_json"]) if base.get("skills_json") else []
    except Exception:
        base["skills"] = []
    if base.get("image_file"):
        base["image_url"] = f"/images/{base['image_file']}"
    if include_logic and logic_loader:
        base["logic"] = logic_loader(base.get("card_id"))
    for _ in range(int(count or 1)):
        card = dict(base)
        card["uniqueId"] = f"{int(time.time() * 1000)}{random.randint(100000, 999999)}"
        cards.append(card)
    return cards
