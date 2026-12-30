"""Shared, column-whitelisted legacy JP write path for the two crawlers only."""
from __future__ import annotations

import json
import sqlite3

from . import _db
from .keys import make_jp_pivot_key
from .rules import Card

_FIELDS = '''card_id image_file image_url image_status artist card_type name sub_type hp element_type weakness_type weakness_value
             resistance_type resistance_value retreat_cost skills_json rarity chinese_name evolution_stage
             evolves_from set_code set_number set_total set_name regulation_flags regulation_mark description
             flavor_text pokedex_number pokedex_category height weight source_system'''.split()


def lock_jp_pivot(conn: _db.Connection, card: Card) -> None:
    """Serialize concurrent official/Limitless claims without making a pivot globally unique."""
    pivot = make_jp_pivot_key(card.get('set_code'), card.get('set_number'))
    if pivot and not isinstance(conn, sqlite3.Connection):
        conn.cursor().execute('SELECT pg_advisory_xact_lock(hashtext(%s))', ('jp_cards:' + pivot,))


def write_jp_row(conn: _db.Connection, card: Card, *, source_system: str) -> None:
    """Pre-006 official writes still work. Only tagged fallbacks may update another fallback."""
    available = _db.columns(conn, 'jp_cards')
    fallback = source_system == 'limitless_jp'
    if fallback and 'source_system' not in available:
        raise RuntimeError('Apply migration 006 before importing Limitless cards')
    data = {**card, 'source_system': source_system, 'evolution_stage': card.get('sub_type', ''),
            'skills_json': json.dumps(card.get('skills') or [], ensure_ascii=False)}
    if data.get('card_type') == 'Pokemon':
        data['card_type'] = 'Pokémon'
    fields = [f for f in _FIELDS if f in available and f in data]
    assignments = []
    for field in fields:
        if field == 'card_id':
            continue
        value = f'excluded.{field}'
        if field in ('chinese_name', 'evolves_from', 'image_file', 'image_url', 'artist'):
            value = f"COALESCE(NULLIF({value},''),jp_cards.{field})"
        assignments.append(f'{field}={value}')
    guard = "WHERE jp_cards.source_system='limitless_jp'" if fallback else ''
    saved = _db.execute(conn.cursor(), f'''INSERT INTO jp_cards ({', '.join(fields)})
                    VALUES ({', '.join(['%s'] * len(fields))})
                    ON CONFLICT (card_id) DO UPDATE SET {', '.join(assignments)} {guard} RETURNING card_id''',
                tuple(data[f] for f in fields)).fetchone()
    if not saved:
        raise RuntimeError('No JP row returned')
