"""Local TW → JP pivot → PTCG Live export. There is deliberately no HTTP client here."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from typing import TypedDict

from ._db import Connection
from .hub import CardIdentityHub, LiveCode, live_from_alias
from .keys import classify_basic_energy, parse_ptcgl_line
from .rules import Card, supertype, text

RemoteFallback = Callable[[dict], str | Card | None]


class LiveExport(TypedDict):
    live_text: str
    resolved_local: list[dict]
    resolved_remote: list[dict]
    unresolved: list[dict]
    stats: dict[str, int]
    warnings: list[str]


def _remote_code(value: str | Card | None) -> LiveCode | None:
    if isinstance(value, Mapping):
        return live_from_alias({'external_key': value.get('ptcgl_code'),
                                'display_name': value.get('en_name') or value.get('name'),
                                'set_code': value.get('ptcgl_set') or value.get('set_code'),
                                'set_number': value.get('ptcgl_num') or value.get('set_number')}, 'remote')
    if value and '\n' not in value and '\r' not in value:
        line = parse_ptcgl_line(value)
        return live_from_alias({'external_key': value.strip().split(maxsplit=1)[1] if line else value}, 'remote')
    return None


def export_tw_deck_to_ptcgl(deck_items: Iterable[Card], hub: CardIdentityHub | None = None, *,
                             conn: Connection | None = None, allow_remote_fallback: bool = False,
                             remote_fallback_fn: RemoteFallback | None = None) -> LiveExport:
    """Export using an existing hub or conn. Never call the callback unless explicitly enabled.

    The callback receives a copy of one unresolved item and returns a LiveCode, a
    quantity-free code, a single Live line or None. Input quantity always wins.
    Section headers count distinct lines; Total Cards counts only exported copies.
    Resolution lists contain one entry per input row, before identical lines merge.
    """
    if hub is None:
        if conn is None:
            raise ValueError('Supply hub or conn')
        hub = CardIdentityHub(conn)
    sections: dict[str, Counter[str]] = {k: Counter() for k in ('pokemon', 'trainer', 'energy')}
    local, remote, missing, warnings = [], [], [], []
    total = 0
    for item in deck_items:
        raw = text(item.get('card_id'))
        name = text(item.get('name'))
        count = int(item.get('count', 1))
        if count <= 0:
            raise ValueError('Deck counts must be positive')
        total += count
        logical = item.get('logical_card_key')
        if not (logical or item.get('set_code')) and item.get('japanese_name'):
            logical = hub.resolve_to_logical(card_id=raw, jp_name=item['japanese_name'])
        live = hub.resolve_to_ptcgl(tw_card_id=raw, logical_card_key=logical,
                                    jp_set_code=item.get('set_code'), jp_set_number=item.get('set_number'),
                                    tw_name=name, card_type=item.get('card_type'))
        bucket = local
        if not live and allow_remote_fallback and remote_fallback_fn is not None:
            bucket = remote
            try:
                live = _remote_code(remote_fallback_fn(dict(item)))
            except Exception as exc:
                warnings.append(f'{raw or name}: remote fallback failed ({type(exc).__name__})')
        if not live:
            missing.append(dict(item))
            continue
        bucket.append({**item, 'count': count, **live})
        section = 'energy' if classify_basic_energy(live['en_name']) else supertype(item)
        sections[section][live['ptcgl_code']] += count

    blocks = []
    for key, label in (('pokemon', 'Pokémon'), ('trainer', 'Trainer'), ('energy', 'Energy')):
        lines = [f'{count} {code}' for code, count in sections[key].items()]
        blocks.append('\n'.join([f'{label}: {len(lines)}', *lines]))
    exported = sum(sum(group.values()) for group in sections.values())
    blocks.append(f'Total Cards: {exported}')
    if missing:
        warnings.append(f'Incomplete deck: {total - exported} of {total} cards have no Live code.')
    return {'live_text': '\n\n'.join(blocks), 'resolved_local': local, 'resolved_remote': remote,
            'unresolved': missing, 'warnings': warnings,
            'stats': {'total_cards': total, 'exported_cards': exported, 'resolved_local': len(local),
                      'resolved_remote': len(remote), 'unresolved': len(missing)}}
