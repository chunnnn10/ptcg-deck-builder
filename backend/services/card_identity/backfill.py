"""Offline, repeatable legacy imports. Apply 006 first, then commit run_full_backfill(conn).

Counts are accepted input records (not new rows). No table is dropped, cleared or
rewritten. Missing optional legacy tables count as zero. SQL errors are not swallowed.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator

from . import _db
from .hub import CardIdentityHub
from .keys import make_jp_pivot_key
from .rules import text


def _legacy(conn: _db.Connection, table: str) -> Iterator[dict]:
    if _db.has_table(conn, table):
        yield from _db.rows(conn, f'SELECT * FROM {table}')


def backfill_tw_cards(conn: _db.Connection, hub: CardIdentityHub) -> int:
    """Only expose a name-bridge jp_id when every observed print agrees on its rules."""
    count = 0
    jp_ids = defaultdict(set)
    for card in _legacy(conn, 'cards'):
        raw = text(card['card_id'])
        if card.get('replaced_by') or card.get('source') == 'replaced':
            continue
        provisional = raw.startswith('prov_') or card.get('source') == 'provisional'
        if card.get('source') == 'variant':
            hub.upsert_card_record(card, source_system='admin_variant')
            count += 1
            continue
        identity = hub.upsert_card_record(card, region='prov' if provisional else 'tw')
        if card.get('jp_id') and not provisional:
            jp_ids[text(card['jp_id'])].add(identity['logical_card_key'])
        count += 1
    # Remove obsolete auto-claims as well as collisions, in this same transaction.
    _db.execute(conn.cursor(), "DELETE FROM external_card_aliases WHERE source='ptcgsp' AND confidence<=0.5").close()
    for jp_id, keys in jp_ids.items():
        if len(keys) > 1:
            _db.execute(conn.cursor(), "DELETE FROM external_card_aliases WHERE source='ptcgsp' AND external_key=%s",
                        (jp_id,)).close()
        if len(keys) == 1:
            hub.bind_alias('ptcgsp', jp_id, next(iter(keys)), locale='ja', confidence=0.5)
    hub.link_reviewed_bindings()
    return count


def backfill_jp_cards(conn: _db.Connection, hub: CardIdentityHub) -> int:
    processed = set()
    if _db.has_table(conn, 'processed_cards'):
        processed = {text(row['card_id']) for row in _db.rows(conn, 'SELECT card_id FROM processed_cards')}
    count = 0
    redirected = {r['source_id'] for r in _legacy(conn, 'card_redirects') if r['reason'] == 'official_jp'}
    for card in _legacy(conn, 'jp_cards'):
        raw = text(card['card_id'])
        source = card.get('source_system') or ('limitless_jp' if raw.startswith('jp_') else 'official_jp')
        if raw in redirected:
            continue
        if source == 'official_jp':
            card['processed_card_id'] = raw if raw in processed else None
        result = hub.upsert_card_record(card, region='jp', source_system=source)
        if source == 'tcgdex' and raw.startswith('jp'):
            hub.bind_alias('tcgdex', raw[2:], **result, locale='ja', display_name=card['name'],
                           set_code=card.get('set_code'), set_number=card.get('set_number'))
        count += 1
    return count


def link_limitless_pair(hub: CardIdentityHub, row: dict) -> bool:
    """Shared by offline backfill and the live updater after slot alignment."""
    pivot = make_jp_pivot_key(row.get('jp_set_code'), row.get('jp_set_number'))
    en_key = make_jp_pivot_key(row.get('en_set_code'), row.get('en_set_number'))
    if not pivot or not en_key or not text(row.get('en_name')):
        return False
    tw_id = row.get('local_tw_card_id')
    # Deck section is enough to store a missing foreign printing, but never
    # manufacture Pokémon rules from a name-only mapping of unknown category.
    if row.get('section') in ('pokemon', 'trainer', 'energy') and not tw_id and row.get('jp_name'):
        if not hub.resolve_to_logical(set_code=row['jp_set_code'], set_number=row['jp_set_number']):
            hub.upsert_card_record({'card_id': 'deck:' + pivot, 'name': row['en_name'],
                                    'card_type': row['section'], 'japanese_name': row['jp_name'],
                                    'set_code': row['jp_set_code'], 'set_number': row['jp_set_number']},
                                   region='jp', source_system='limitless_jp')
    return bool(hub.link_english_printing(jp_set_code=row['jp_set_code'], jp_set_number=row['jp_set_number'],
                                         en_set_code=row['en_set_code'], en_set_number=row['en_set_number'],
                                         jp_name=row.get('jp_name') or '', en_name=row['en_name'], tw_card_id=tw_id,
                                         confidence=float(row.get('confidence') if row.get('confidence') is not None else .4)))


def backfill_limitless_mappings(conn: _db.Connection, hub: CardIdentityHub) -> int:
    """Link known JP pivots; leave unanchored legacy rows available for lookup/retry."""
    return sum(link_limitless_pair(hub, row) for row in _legacy(conn, 'limitless_card_mapping'))


def backfill_limitless_deck_pairs(conn: _db.Connection, hub: CardIdentityHub) -> int:
    """Harvest only same-generation aligned slots. Never cross-join generations or trust ambiguous equal-count order."""
    cols = _db.columns(conn, 'limitless_deck_cards')
    if not cols:
        return 0
    local = 'jp.local_tw_card_id' if 'local_tw_card_id' in cols else 'NULL'
    has_gen = 'generation' in cols
    gen_join = 'AND en.generation = jp.generation' if has_gen else ''
    gen_col = 'jp.generation' if has_gen else '1'
    raw_pairs = list(_db.rows(conn, f'''SELECT jp.deck_id, jp.mode, {gen_col} AS generation,
                            jp.section, jp.count, jp.line_order,
                            jp.set_code AS jp_set_code, jp.set_number AS jp_set_number,
                            jp.card_name AS jp_name, en.set_code AS en_set_code, en.set_number AS en_set_number,
                            en.card_name AS en_name, {local} AS local_tw_card_id
        FROM limitless_deck_cards jp JOIN limitless_deck_cards en
          ON en.deck_id=jp.deck_id AND en.mode=jp.mode {gen_join}
         AND en.section=jp.section AND en.line_order=jp.line_order AND en.count=jp.count
        WHERE jp.language='jp' AND en.language='en' AND jp.count>0
        ORDER BY jp.deck_id, jp.mode, {gen_col}, jp.section, jp.line_order'''))
    bucket_counts = defaultdict(int)
    for row in raw_pairs:
        bucket_counts[(row['deck_id'], row['mode'], row['generation'], row['section'], row['count'])] += 1
    seen = set()
    linked = 0
    for pair in raw_pairs:
        key = (pair['jp_set_code'], pair['jp_set_number'], pair['en_set_code'], pair['en_set_number'])
        if key in seen:
            continue
        ambiguous = bucket_counts[(pair['deck_id'], pair['mode'], pair['generation'], pair['section'], pair['count'])] > 1
        jp_logical = hub.resolve_to_logical(set_code=pair['jp_set_code'], set_number=pair['jp_set_number'])
        en_logical = hub.resolve_to_logical(source='limitless_en',
                                            external_key=make_jp_pivot_key(pair['en_set_code'], pair['en_set_number']))
        if jp_logical and en_logical and jp_logical != en_logical:
            continue
        if ambiguous and not (jp_logical and en_logical and jp_logical == en_logical):
            continue
        seen.add(key)
        linked += int(link_limitless_pair(hub, pair))
    return linked


def backfill_id_mapping(conn: _db.Connection, hub: CardIdentityHub) -> int:
    count = 0
    decisions = {r['external_key']: r for r in _legacy(conn, 'mapping_decisions') if r['source']=='ptcgtw_variant'}
    for row in _legacy(conn, 'id_mapping'):
        raw = text(row.get('local_card_id'))
        variant = text(row.get('external_variant_id')).removeprefix('v_')
        if not raw or not variant:
            continue
        decision = decisions.get(variant)
        if decision and (decision['target_id'] != raw or decision['status'] != 'approved'):
            continue
        if not _db.one(conn, "SELECT 1 FROM cards WHERE card_id=%s AND COALESCE(source,'official')<>'replaced' AND replaced_by IS NULL", raw):
            continue
        tw = hub.get_printing_for_card_id(raw)
        if not tw and raw.startswith('prov_'):
            tw = hub.resolve_to_tw_printing(external_source='provisional', external_key=raw)
        if tw:
            confidence = {'HIGH': 1.0, 'MEDIUM': 0.75, 'LOW': 0.5, 'FALLBACK': 0.4}.get(row.get('confidence'), .4)
            if row.get('source') in ('energy_name','exact_name','name_skill_fallback'):
                confidence = .4
            if confidence < .95 and _db.one(conn, "SELECT 1 FROM external_card_aliases WHERE source='ptcgtw_variant' AND external_key=%s AND confidence>=.95", variant):
                continue
            hub.bind_alias('ptcgtw_variant', variant, tw['logical_card_key'], tw['printing_id'],
                           locale='zh-TW', confidence=confidence)
            count += 1
    return count


def backfill_provisional_cards(conn: _db.Connection, hub: CardIdentityHub) -> int:
    count = 0
    for card in _legacy(conn, 'provisional_cards'):
        raw = text(card.get('temp_card_id') or card.get('card_id'))
        if card.get('replaced_by'):
            count += hub.replace_provisional_identity(raw, text(card['replaced_by']))
        elif raw and card.get('status') not in ('rejected', 'replaced'):
            hub.upsert_card_record({**card, 'card_id': raw}, region='prov')
            count += 1
    return count


def run_full_backfill(conn: _db.Connection) -> dict[str, int]:
    """Import all bridges atomically. Caller owns commit, rollback and schema migration."""
    hub = CardIdentityHub(conn)
    with _db.savepoint(conn):
        return {
            'cards': backfill_tw_cards(conn, hub),
            'jp_cards': backfill_jp_cards(conn, hub),
            'provisional_cards': backfill_provisional_cards(conn, hub),
            'limitless_deck_cards': backfill_limitless_deck_pairs(conn, hub),
            'limitless_card_mapping': backfill_limitless_mappings(conn, hub),
            'id_mapping': backfill_id_mapping(conn, hub),
        }
