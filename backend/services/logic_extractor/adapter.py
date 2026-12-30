"""Database adapter for Gap A structured-logic extraction.

The functions in this module are inert until called by server runtime code.
They assume ``backend/migrations/001_logic_layer.sql`` has already been applied
before any write path is used.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Iterable

from services.logic_extractor.extractor import extract_card_logic, extract_card_logic_with_report
from services.logic_extractor.schema import OPERATOR_TOKENS, Predicate, THRESHOLD_TYPES


SCOPE = "gap_a_threshold_only"
EXTRACTOR_VERSION = "gap_a_threshold_only:v2"
SOURCE_LANGUAGE = "jp"


def _psycopg_json(value: Any) -> Any:
    from psycopg2.extras import Json

    return Json(value)


def _real_dict_cursor() -> Any:
    from psycopg2.extras import RealDictCursor

    return RealDictCursor


def normalize_source_text(source_text: str) -> str:
    """Normalize JP source text for dedupe before extraction."""

    return re.sub(r"\s+", " ", (source_text or "").strip())


def source_text_hash(source_text: str) -> str:
    normalized = normalize_source_text(source_text)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def build_jp_source_text(row: dict[str, Any]) -> str:
    """Build the extractor input from a jp_cards row.

    Trainer/effect cards usually store text in ``description``. Pokemon effects
    live under ``skills_json`` as ability/attack text or effect fields.
    """

    parts: list[str] = []
    description = (row.get("description") or "").strip()
    if description:
        parts.append(description)

    for text in _skill_effect_texts(row.get("skills_json")):
        if text and text not in parts:
            parts.append(text)

    return normalize_source_text(" ".join(parts))


def _skill_effect_texts(skills_json: Any) -> Iterable[str]:
    if not skills_json:
        return []
    skills = skills_json
    if isinstance(skills_json, str):
        try:
            skills = json.loads(skills_json)
        except json.JSONDecodeError:
            return []
    if not isinstance(skills, list):
        return []

    texts: list[str] = []
    for skill in skills:
        if not isinstance(skill, dict):
            continue
        for key in ("effect", "text"):
            value = (skill.get(key) or "").strip()
            if value and value not in texts:
                texts.append(value)
    return texts


def extract_gap_a_predicates(source_text: str) -> list[Predicate]:
    """Extract only predicates safe for the Gap A threshold ambiguity.

    This intentionally drops partial Gap B action predicates. Missing action
    predicates must not be interpreted as "the card has no such effect".
    """

    predicates = extract_card_logic(source_text)
    return filter_gap_a_predicates(predicates)


def filter_gap_a_predicates(predicates: list[dict[str, Any]]) -> list[Predicate]:
    threshold_spans = [
        str(predicate.get("jp_source_span") or "")
        for predicate in predicates
        if predicate.get("type") in THRESHOLD_TYPES
    ]

    filtered: list[Predicate] = []
    for predicate in predicates:
        predicate_type = predicate.get("type")
        if predicate_type in THRESHOLD_TYPES:
            filtered.append(dict(predicate))  # type: ignore[arg-type]
            continue
        if predicate_type == "search_deck" and _is_hp_threshold_search(predicate, threshold_spans):
            filtered.append(dict(predicate))  # type: ignore[arg-type]
    return filtered


def _is_hp_threshold_search(predicate: dict[str, Any], threshold_spans: list[str]) -> bool:
    span = str(predicate.get("jp_source_span") or "")
    if "HPが" not in span:
        return False
    if not any(token in span for token in OPERATOR_TOKENS):
        return False
    return any(threshold_span and threshold_span in span for threshold_span in threshold_spans)


def logic_json_payload(predicates: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "version": EXTRACTOR_VERSION,
        "scope": "gap_a_threshold_only",
        "source_language": SOURCE_LANGUAGE,
        "predicates": predicates,
        "note": "Action predicates are intentionally incomplete in this version.",
    }


def _extract(row):
    text = ''
    try:
        skills = row.get('skills_json')
        if isinstance(skills, str):
            skills = json.loads(skills)
        if skills is not None and (not isinstance(skills, list) or not all(isinstance(s, dict) for s in skills)):
            raise ValueError('Invalid skills_json')
        text = build_jp_source_text(row)
        if row.get('source_system') != 'official_jp':
            return text, 'unsupported', [], [{'code': 'not_official_jp'}]
        report = extract_card_logic_with_report(text)
        errors = report['validation_errors']
        predicates = filter_gap_a_predicates(report['predicates'])
        if errors:
            return text, 'parse_failed', [], errors
        return text, 'matched' if predicates else 'valid_empty', predicates, errors
    except Exception as exc:
        text = text or json.dumps([row.get('description'), row.get('skills_json')], sort_keys=True)
        return text, 'parse_failed', [], [{'code': 'parse_failed', 'message': str(exc)}]


def invalidate(conn, card_id):
    """Archive pre-008 Gap A payloads too. Never overwrite another rules owner's payload."""
    cur = conn.cursor()
    cur.execute('''SELECT * FROM processed_cards WHERE card_id=%s FOR UPDATE''', (card_id,))
    old = cur.fetchone()
    if old and old['extractor_version'] not in (SCOPE, EXTRACTOR_VERSION):
        return False
    if old:
        cur.execute('''INSERT INTO card_logic_versions(card_id,source_hash,extractor_version,scope,status,
            original_text,predicates,diagnostics) VALUES(%s,%s,%s,%s,'matched',%s,%s,%s)
            ON CONFLICT DO NOTHING''', (card_id, old['source_text_hash'] or source_text_hash(old['original_text']),
            old['extractor_version'], SCOPE, old['original_text'] or '', _psycopg_json(old['predicates']),
            _psycopg_json(old['validation_errors'])))
        cur.execute('DELETE FROM processed_cards WHERE card_id=%s', (card_id,))
    cur.execute('''UPDATE card_logic_versions SET superseded_at=CURRENT_TIMESTAMP,status='stale'
        WHERE card_id=%s AND scope=%s AND superseded_at IS NULL''', (card_id, SCOPE))
    cur.execute('UPDATE logical_cards SET processed_card_id=NULL WHERE processed_card_id=%s', (card_id,))
    return True


def upsert_gap_a_for_jp_card(conn, row, *, skip_empty=True):
    """008 is mandatory. An empty result is a version, not permission to serve the previous one."""
    from services.card_identity import _db
    key = row['card_id']
    text, status, predicates, errors = _extract(row)
    sha = source_text_hash(text)
    cur = conn.cursor()
    current = _db.one(conn, '''SELECT * FROM card_logic_versions WHERE card_id=%s AND scope=%s
        AND superseded_at IS NULL FOR UPDATE''', key, SCOPE)
    same = current and (current['source_hash'], current['extractor_version'], current['status'],
                         current['diagnostics']) == (sha, EXTRACTOR_VERSION, status, errors)
    if not same:
        invalidate(conn, key)
        cur.execute('''UPDATE card_logic_versions SET superseded_at=CURRENT_TIMESTAMP WHERE card_id=%s
            AND scope=%s AND superseded_at IS NULL''', (key, SCOPE))
        cur.execute('''INSERT INTO card_logic_versions(card_id,source_hash,extractor_version,scope,status,
            original_text,predicates,diagnostics) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)''',
            (key, sha, EXTRACTOR_VERSION, SCOPE, status, text, _psycopg_json(predicates), _psycopg_json(errors)))
    written = 0
    if status == 'matched':
        cur.execute('''INSERT INTO processed_cards(card_id,card_name,original_text,logic_json,status,
            predicates,confidence,extractor_version,source_language,source_card_id,source_text_hash,
            validation_errors,last_verified_at) VALUES (%s,%s,%s,%s,'matched',%s,1,%s,'jp',%s,%s,%s,CURRENT_TIMESTAMP)
            ON CONFLICT(card_id) DO NOTHING RETURNING card_id''', (key, row.get('name'), text,
            json.dumps(logic_json_payload(predicates)), _psycopg_json(predicates), EXTRACTOR_VERSION, key, sha,
            _psycopg_json(errors)))
        written = int(bool(cur.fetchone()))
    linked = _db.one(conn, 'SELECT card_id FROM processed_cards WHERE card_id=%s', key)
    return dict(schema_ready=True, scanned=1, status=status, scope=SCOPE, source_hash=sha,
                extractor_version=EXTRACTOR_VERSION, with_gap_a_predicates=int(bool(predicates)),
                written=written, skipped_empty=int(status == 'valid_empty'), diagnostics=errors,
                processed_card_id=key if linked else None)


def fetch_jp_card_sources(conn, *, limit=None, offset=0):
    cur = conn.cursor(cursor_factory=_real_dict_cursor())
    cur.execute("""SELECT * FROM jp_cards WHERE source_system='official_jp'
                   ORDER BY card_id LIMIT %s OFFSET %s""", (limit, offset))
    return list(cur.fetchall())


def backfill_gap_a_threshold_only(conn, *, limit=None, offset=0, dry_run=True, skip_empty=True):
    from services.crawler.jp_crawler import sync_official
    from services.card_identity import _db
    rows = fetch_jp_card_sources(conn, limit=limit, offset=offset)
    summary = dict(dry_run=dry_run, extractor_version=EXTRACTOR_VERSION, scanned=len(rows),
                   with_gap_a_predicates=0, skipped_empty=0, written=0, failed_ids=[])
    for row in rows:
        if dry_run:
            _, status, predicates, _ = _extract(row)
            summary['with_gap_a_predicates'] += bool(predicates)
            summary['skipped_empty'] += status == 'valid_empty'
            if status == 'parse_failed':
                summary['failed_ids'].append(row['card_id'])
        else:
            # Never publish an old OFFSET snapshot over a concurrent official write.
            fresh = _db.one(conn, "SELECT * FROM jp_cards WHERE card_id=%s AND source_system='official_jp' FOR UPDATE",
                            row['card_id'])
            if not fresh or not sync_official(conn, fresh, summary=summary):
                summary['failed_ids'].append(row['card_id'])
    summary['success'] = not summary['failed_ids']
    return summary
