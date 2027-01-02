"""Shared, framework-free deck contract (Wave 4.4A — Audit B P0-07, P0-08, P1-07).

One place defines how a deck is *counted* and *judged*; every exit (Live export,
Battle adapter, AI assistant, Limitless import, future save/publish gates) reuses it.

Representations
---------------
* **Quantity line** – ``{"printingId": str, "qty": int, ...}`` (DeckV2) or a legacy
  card dict whose ``count``/``qty`` is the number of copies.
* **Instance** – one physical copy as the editor holds it (``uniqueId`` per copy).
  An instance never carries ``count``/``qty``; :func:`expand_instances` strips them.

The P0-07 bug was a legacy instance still carrying the source line's ``count=4``:
4 expanded rows × 4 = 16.  :func:`normalize_deck_entries` resolves that by explicit
rules and reports ambiguity instead of multiplying.

Identity keys are kept apart:
``printingId`` (region/language/art) ≠ ``logical_card_key`` (same rules: HP/attacks,
see ``card_identity/keys.py``) ≠ ``copyLimitKey`` (same *name* across languages; the
4-copy rule).  Only rule-confirmed **Basic Energy** is exempt from the 4-copy rule.

This module imports only the standard library (plus the pure name-override table),
so it can be loaded by ``battle_engine`` without Flask, psycopg2 or a database.
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections import Counter
from copy import deepcopy
from typing import Any, Callable, Iterable, Mapping

from .card_name_overrides import ENERGY_NAME_MAP, TRAINER_NAME_MAP

SCHEMA_VERSION = 2
FORMATS = ('standard', 'expanded', 'free')
DECK_SIZE = 60
MAX_COPIES = 4
RULES_REVISION = 'ptcg-rules-v1'
FALLBACK_STANDARD_MARKS = ('F', 'G', 'H', 'I', 'J')  # mirrors services.regulation

QTY_FIELDS = ('qty', 'count', 'quantity')
INSTANCE_ID_FIELDS = ('uniqueId', 'instanceId', 'instance_id')
_TW_NAME_FIELDS = ('canonical_tw_name', 'chinese_name', 'tw_name', 'name_tw', 'zh_name', 'name_zh')
_LOCAL_NAME_FIELDS = ('name', 'card_name')
_OTHER_NAME_FIELDS = ('japanese_name', 'canonical_jp_name', 'jp_card_name', 'jp_name',
                      'english_name', 'canonical_en_name', 'en_name', 'name_en')
_ALL_NAME_FIELDS = _TW_NAME_FIELDS + _LOCAL_NAME_FIELDS + _OTHER_NAME_FIELDS


class DeckContractError(ValueError):
    """Raised by strict helpers; ``errors`` holds structured entries."""

    def __init__(self, message: str, errors: list[dict] | None = None):
        super().__init__(message)
        self.errors = list(errors or [])


def normalize_card_name(name: Any) -> str:
    """NFKC, casefold, drop whitespace/brackets/apostrophes; strip portrait suffixes."""
    text = unicodedata.normalize('NFKC', str(name or ''))
    text = re.sub(r"[\s'’`【】\[\]<>「」・·]", '', text).casefold()
    return re.sub(r'^(老大的指令|頭目指令|博士的研究|妮莫|professorsresearch|bosssorders|博士の研究|ボスの指令)'
                  r'\([^()]*\)$', r'\1', text)


_ELEMENT_TW = {'grass': '草', 'fire': '火', 'water': '水', 'lightning': '雷', 'psychic': '超',
               'fighting': '鬥', 'darkness': '惡', 'metal': '鋼', 'fairy': '妖'}
_SYMBOL_TW = dict(zip('GRWLPFDMY', '草火水雷超鬥惡鋼妖'))
_BASIC_ENERGY_LOOKUP = {normalize_card_name(alias): tw for alias, tw in ENERGY_NAME_MAP.items()}
_NAME_LOOKUP = {normalize_card_name(alias): normalize_card_name(tw) for alias, tw in TRAINER_NAME_MAP.items()}

# Fallbacks for legacy, single-language rows. Catalog aliases take care of other names.
_NAME_LOOKUP.update({'リザードンex': '噴火龍ex', 'charizardex': '噴火龍ex',
                     '博士の研究': '博士的研究', 'professorsresearch': '博士的研究',
                     'ボスの指令': '老大的指令', 'bosssorders': '老大的指令'})

# Known ACE SPEC names (TW / JP / EN). A trusted lookup may also set ``ace_spec``.
_ACE_SPEC_NAMES = frozenset(normalize_card_name(n) for n in (
    '極限腰帶', '能量輸送PRO', '遺產能量', '不公印章', '新衝天能量', '大師球', '頂尖捕捉器', '英雄斗篷',
    'マキシマムベルト', 'エネルギー転送PRO', 'レガシーエネルギー', 'アンフェアスタンプ', 'マスターボール',
    'プライムキャッチャー', 'ヒーローマント', 'ネオアッパーエネルギー', 'シークレットボックス',
    'サバイバルブレス', 'すいとるサイクロン', '覚醒のドラム', 'リブートポッド', 'ハイパーアロマ',
    'きらめく結晶', 'デンジャラスレーザー', 'デラックスボム',
    'Maximum Belt', 'Energy Search Pro', 'Legacy Energy', 'Unfair Stamp', 'Master Ball', 'Prime Catcher',
    "Hero's Cape", 'Neo Upper Energy', 'Secret Box', 'Survival Brace', 'Scoop Up Cyclone',
    'Awakening Drum', 'Reboot Pod', 'Hyper Aroma', 'Sparkling Crystal', 'Dangerous Laser',
    'Deluxe Bomb', 'Grand Tree', 'Megaton Blower', 'Precious Trolley', 'Poké Vital A',
    'Treasure Tracker', 'Brilliant Blender', 'Amulet of Hope', 'Neutralization Zone', 'Max Rod',
    'Ace Spec Red Card', 'Miracle Headset',
))
_RADIANT_PREFIXES = ('光輝', '輝耀', 'かがやく', 'radiant')


def _token(value: Any) -> str:
    return re.sub(r'[\s_\-]', '', unicodedata.normalize('NFKC', str(value or ''))).casefold().replace('é', 'e')


def _listify(value: Any) -> list:
    if value in (None, ''):
        return []
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith('['):
            try:
                parsed = json.loads(stripped)
                return parsed if isinstance(parsed, list) else [parsed]
            except ValueError:
                pass
        return [value]
    if isinstance(value, (list, tuple, set, frozenset)):
        return list(value)
    return [value]


def card_supertype(card: Mapping) -> str | None:
    """'pokemon' | 'trainer' | 'energy' | None (type not stated)."""
    for field in ('supertype', 'card_type', 'card_supertype', 'category'):
        kind = _token(card.get(field))
        if not kind:
            continue
        if kind in ('pokemon', 'pokemoncard', '寶可夢', '寶可夢卡', 'ポケモン'):
            return 'pokemon'
        if kind in ('trainer', 'trainers', '訓練家', '訓練家卡', 'トレーナーズ', 'item', 'supporter',
                    'stadium', 'pokemontool', 'tool'):
            return 'trainer'
        if kind in ('energy', 'basicenergy', 'specialenergy', '能量', '能量卡', '基本能量', '特殊能量',
                    'エネルギー'):
            return 'energy'
    lk = str(card.get('logical_card_key') or '')
    if '::' in lk and lk.split('::', 1)[0] in ('pokemon', 'trainer', 'energy'):
        return lk.split('::', 1)[0]
    return None


def _subtype_tokens(card: Mapping) -> list[str]:
    values: list = []
    for field in ('sub_type', 'subtype', 'subtypes', 'card_subtype', 'energyType', 'trainerType',
                  'stage', 'evolution_stage', 'rule_boxes', 'tags'):
        values.extend(_listify(card.get(field)))
    return [_token(v) for v in values if v not in (None, '')]


def _logical_name(card: Mapping) -> str | None:
    parts = str(card.get('logical_card_key') or '').split('::')
    if len(parts) >= 2 and parts[0] == 'pokemon' and parts[1] != 'demo':
        return parts[1]
    if len(parts) >= 3 and parts[0] in ('trainer', 'energy') and parts[1] != 'basic':
        return parts[2]
    return None


def _names(card: Mapping, fields: Iterable[str]) -> list[str]:
    return [str(card[f]).strip() for f in fields if isinstance(card.get(f), str) and card[f].strip()]


def basic_energy_name(card: Mapping) -> str | None:
    """Canonical TW basic-energy name, or None. Exact aliases only — never ``'Energy' in name``.

    A stated ``Special Energy`` subtype or a non-energy type always wins; a bare
    ``sub_type='Basic'`` is *not* sufficient (TW data labels 燃火能量 'Basic').
    """
    if not isinstance(card, Mapping):
        return None
    kind = card_supertype(card)
    if kind not in (None, 'energy'):
        return None
    labels = _subtype_tokens(card) + [_token(card.get(f)) for f in ('card_type', 'supertype', 'card_supertype',
                                                                   'category', 'name', 'card_name')]
    if any(t in ('special', 'specialenergy', '特殊', '特殊能量', '特殊エネルギー') for t in labels):
        return None
    lk = str(card.get('logical_card_key') or '')
    if lk.startswith('energy::special::'):
        return None
    if lk.startswith('energy::basic::'):
        element = lk.rsplit('::', 1)[-1]
        if element in _ELEMENT_TW:
            return f'基本{_ELEMENT_TW[element]}能量'
    for name in _names(card, _ALL_NAME_FIELDS):
        key = normalize_card_name(name)
        if key in _BASIC_ENERGY_LOOKUP:
            return _BASIC_ENERGY_LOOKUP[key]
        symbol = re.fullmatch(r'(?:basic)?\{([grwlpfdmy])\}energy', key)
        if symbol:
            return f'基本{_SYMBOL_TW[symbol[1].upper()]}能量'
    if any(t in ('basicenergy', '基本能量', '基本エネルギー') for t in labels):
        return '基本能量'
    return None


def is_basic_energy(card: Mapping) -> bool:
    return basic_energy_name(card) is not None


def is_special_energy(card: Mapping) -> bool:
    return card_supertype(card) == 'energy' and not is_basic_energy(card)


def is_basic_pokemon(card: Mapping) -> bool:
    if card_supertype(card) != 'pokemon':
        return False
    return any(t in ('basic', '基礎', '基礎寶可夢', 'たね', 'basicpokemon') for t in _subtype_tokens(card))


def is_ace_spec(card: Mapping) -> bool:
    if any(card.get(f) is True for f in ('ace_spec', 'is_ace_spec', 'aceSpec')):
        return True
    if _token(card.get('rarity')) == 'ace':
        return True
    texts = _subtype_tokens(card) + [_token(card.get(f)) for f in ('card_type', 'rule_text', 'rarity')]
    if any('acespec' in t or 'エーススペック' in t or 'ace規格' in t for t in texts):
        return True
    return any(normalize_card_name(n) in _ACE_SPEC_NAMES for n in _names(card, _ALL_NAME_FIELDS))


def is_radiant(card: Mapping) -> bool:
    if card_supertype(card) not in (None, 'pokemon'):
        return False
    if card.get('radiant') is True or card.get('is_radiant') is True:
        return True
    if any(t in (*_RADIANT_PREFIXES, 'radiantpokemon', '光輝寶可夢', '輝耀寶可夢') for t in _subtype_tokens(card)):
        return True
    return any(normalize_card_name(n).startswith(_RADIANT_PREFIXES) for n in _names(card, _ALL_NAME_FIELDS))


def regulation_marks(card: Mapping) -> set[str]:
    values = _listify(card.get('regulation_marks')) + [card.get('regulation_mark'), card.get('regulationMark')]
    return {str(v).strip().upper() for v in values
            if v not in (None, '') and str(v).strip().upper() not in ('N/A', '-', '')}


# --------------------------------------------------------------------------- #
# copyLimitKey (P1-07)
# --------------------------------------------------------------------------- #
def _canonical_name(name: str) -> str:
    key = normalize_card_name(name)
    return _NAME_LOOKUP.get(key, key)


def _primary_name(card: Mapping) -> str:
    tw = _names(card, _TW_NAME_FIELDS)
    if tw:
        return _canonical_name(tw[0])
    if logical := _logical_name(card):
        return _canonical_name(logical)
    names = _names(card, _LOCAL_NAME_FIELDS + _OTHER_NAME_FIELDS)
    return _canonical_name(names[0]) if names else ''


class CopyLimitResolver:
    """Maps a foreign-language name onto the copy-limit key of its translated sibling.

    Built from trusted aliases plus every card that carries both a primary and a
    secondary (JP/EN) name — e.g. a TW 噴火龍ex row with ``japanese_name=リザードンex``
    makes a JP-only リザードンex printing count against the same four copies.
    Conflicting aliases are dropped (never merge on ambiguous evidence).
    """

    def __init__(self, aliases: Mapping[str, str] | None = None):
        self.aliases: dict[str, str] = {}
        self.conflicts: set[str] = set()
        for alias, canonical in (aliases or {}).items():
            self.add(alias, canonical)

    def add(self, alias: str, canonical: str) -> None:
        a, c = _canonical_name(alias), _canonical_name(canonical)
        if not a or not c or a == c or a in self.conflicts:
            return
        if self.aliases.get(a, c) != c:
            self.aliases.pop(a, None)
            self.conflicts.add(a)
            return
        self.aliases[a] = c

    @classmethod
    def from_cards(cls, cards: Iterable[Mapping], aliases: Mapping[str, str] | None = None) -> 'CopyLimitResolver':
        resolver = cls(aliases)
        for card in cards:
            if not isinstance(card, Mapping) or basic_energy_name(card):
                continue
            primary = _primary_name(card)
            for name in _names(card, _ALL_NAME_FIELDS) + _listify(card.get('aliases')):
                if _canonical_name(name) != primary:
                    resolver.add(name, primary)
        return resolver

    def __call__(self, card: Mapping) -> str | None:
        primary = _primary_name(card)
        if primary in self.aliases:
            return 'name::' + self.aliases[primary]
        return None


def copy_limit_key(card: Mapping, resolver: Callable[[Mapping], str | None] | None = None) -> str:
    """Cross-language 4-copy bucket. Never the printing ID, never the rules fingerprint."""
    basic = basic_energy_name(card)
    if basic:
        return 'basic-energy::' + normalize_card_name(basic)
    if resolver is not None:
        resolved = resolver(card)
        if resolved:
            return resolved
    primary = _primary_name(card)
    if primary:
        return 'name::' + primary
    return 'printing::' + printing_id_of(card)


# --------------------------------------------------------------------------- #
# Quantity normalization (P0-07)
# --------------------------------------------------------------------------- #
def parse_qty(value: Any) -> int | None:
    """Legacy counts may be decimal strings. Never coerce bool, floats or null."""
    if isinstance(value, str) and value.strip().isdecimal():
        try:
            value = int(value)
        except ValueError:
            return None
    return value if type(value) is int and value > 0 else None


def printing_id_of(card: Mapping) -> str:
    for field in ('printingId', 'printing_id', 'card_id', 'id'):
        value = card.get(field)
        if type(value) in (str, int) and str(value).strip():
            return str(value).strip()
    image = card.get('image_file')
    return image.replace('\\', '/').rsplit('/', 1)[-1].rsplit('.', 1)[0].strip() if isinstance(image, str) else ''


def _print_key(pid):
    """Catalog lookup identity only. Keep original IDs in the document."""
    if not pid or ':' in pid:
        return pid
    return ('jp:' if pid.startswith('jp') else 'prov:' if pid.startswith('prov_') else 'tw:') + pid


def _unwrap(raw, hint, errors):
    """Return rows, source hint, number of resolved lines and strict V2 flag."""
    if isinstance(raw, Mapping):
        strict = 'schemaVersion' in raw
        wrappers = [key for key in ('instances', 'cards', 'deck', 'entries') if isinstance(raw.get(key), list)]
        if len(wrappers) > 1 or (wrappers and ('lines' in raw or raw.get('unresolved'))):
            errors.append({'code': 'not_a_deck', 'message': '不可同時提供多份牌表'})
            return [], hint, 0, strict
        if strict or 'lines' in raw:
            lines, pending = raw.get('lines'), raw.get('unresolved', [])
            if not isinstance(lines, list) or not isinstance(pending, list):
                errors.append({'code': 'not_a_deck', 'message': 'lines 及 unresolved 必須為陣列'})
                return [], hint, 0, strict
            if strict and (type(raw['schemaVersion']) is not int or raw['schemaVersion'] != SCHEMA_VERSION
                           or not isinstance(raw.get('title', ''), str)
                           or raw.get('format', 'standard') not in FORMATS
                           or not isinstance(raw.get('rulesVersion', ''), str)
                           or not isinstance(raw.get('sourceRef'), (Mapping, type(None)))):
                errors.append({'code': 'not_a_deck', 'message': 'DeckV2 版本或欄位無效'})
            return lines + pending, 'lines', len(lines), strict
        for field in ('instances', 'cards', 'deck'):
            if isinstance(raw.get(field), list):
                return raw[field], 'instances' if field == 'instances' else hint, 0, False
    if isinstance(raw, (list, tuple)):
        return raw, hint, 0, False
    errors.append({'code': 'not_a_deck', 'message': '牌組必須是陣列或 DeckV2 物件'})
    return [], hint, 0, False


def _card_fields(row):
    # Inner card facts are optional (e.g. normalized lines). The line owns the ID.
    return {k: v for k, v in {**row.get('card', {}), **row}.items()
            if k not in QTY_FIELDS and k not in INSTANCE_ID_FIELDS and k != 'card'}


def _valid_reference(card, row):
    for field in ('card_id', 'id', 'printing_id', *INSTANCE_ID_FIELDS):
        value = (row if field in INSTANCE_ID_FIELDS else card).get(field)
        if value is not None and not (isinstance(value, str) or type(value) is int and abs(value) < 2**53):
            return False
    for field in ('name', 'card_name', 'logical_card_key', 'image_file'):
        if card.get(field) is not None and not isinstance(card[field], str):
            return False
    if 'card' in row or card.get('printing_id') is not None:
        ids = {_print_key(str(part[k]).strip()) for part in (row, row.get('card', {}))
               for k in ('printingId', 'printing_id') if part.get(k) is not None and str(part[k]).strip()}
        if len(ids) > 1:
            return False
    if 'printingId' in card:
        return isinstance(card['printingId'], str) and bool(card['printingId'].strip())
    return True


def _valid_facts(row, strict):
    """Nested facts cannot change which line or how many copies are read."""
    inner = row['card']
    if not isinstance(inner, Mapping) or 'card' in inner or any(k in inner for k in INSTANCE_ID_FIELDS):
        return False
    if ((row.get('printingId') or row.get('printing_id') is not None)
            and (inner.get('printingId') or inner.get('printing_id') is not None)
            and printing_id_of(row) != printing_id_of(inner)):
        return False
    # The Limitless join repeats count on the card as well as qty on the line.
    if any(k in inner for k in QTY_FIELDS):
        if strict or not any(k in row for k in QTY_FIELDS) or ('qty' in inner and type(inner['qty']) is not int):
            return False
        values = {parse_qty(part[k]) for part in (row, inner) for k in QTY_FIELDS if k in part}
        if None in values or len(values) != 1:
            return False
    return True


def normalize_deck_entries(raw_cards: Any, *, source_hint: str | None = None) -> dict:
    """One pass to check rows and identify repeats, one to resolve legacy ambiguity.

    Explicit lines (including printingId + qty) sum; instances count once. Repeated
    legacy count rows without IDs are ambiguous: count each once and warn. Only
    adjacent equal printings coalesce, preserving A/B/A and unresolved positions.
    """
    if source_hint not in (None, 'lines', 'instances'):
        raise ValueError(f'Unknown source_hint: {source_hint}')
    errors, warnings, ambiguous = [], [], []
    rows, hint, resolved, strict = _unwrap(raw_cards, source_hint, errors)
    parsed, occurrences, legacy_prints = [], Counter(), Counter()
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping) or ('card' in row and not _valid_facts(row, strict)):
            errors.append({'code': 'malformed_entry', 'index': index})
            continue
        card = _card_fields(row)
        pid = printing_id_of(card)
        names = _names(card, _ALL_NAME_FIELDS + ('logical_card_key',))
        instance_id = any(row.get(f) not in (None, '') for f in INSTANCE_ID_FIELDS)
        if (not _valid_reference(card, row) or (not pid and (not names or (card.get('image_file') or '').strip()))
                or (pid and (card.get('missing') or card.get('unresolved') is True))
                or strict and (any(k in row for k in INSTANCE_ID_FIELDS) or (index < resolved) != bool(pid)
                               or (index < resolved and 'printingId' not in row))):
            errors.append({'code': 'malformed_entry', 'index': index})
            continue
        values = [parse_qty(row[f]) for f in QTY_FIELDS if f in row]
        if (strict and 'qty' not in row) or (hint == 'lines' and not values):
            errors.append({'code': 'missing_qty', 'index': index})
            continue
        if (None in values or len(set(values)) > 1 or ('qty' in row and type(row['qty']) is not int)
                or strict and len(values) != 1):
            errors.append({'code': 'invalid_qty', 'index': index, 'message': '張數必須為正整數'})
            continue
        identity = (pid,) if pid else (names[0], *(str(v) if v is not None else None
                                                   for v in (card.get('set_code'), card.get('set_number'))))
        occurrences[identity] += 1
        explicit = hint == 'lines' or ('printingId' in row and 'qty' in row)
        # Alias detection applies to legacy rows only; joined imports can
        # coexist with explicit qty lines. Exact-ID checks still apply below.
        # The original API's {cards: [...]} also accepts a typed aggregate
        # (logical key + printing + count) alongside a legacy line. Unlike a
        # saved array, its adapter checks the pair against the catalogue.
        # Do not mistake those *different* row types for old counted copies.
        # Literal duplicate IDs, instance IDs and raw saved arrays stay strict.
        aggregate = (isinstance(raw_cards, Mapping) and 'cards' in raw_cards and not instance_id
                     and row.get('logical_card_key') and row.get('printing_id') and 'count' in row)
        if pid and not explicit and not aggregate:
            legacy_prints[_print_key(pid)] += 1
        parsed.append((index, card, pid, identity, values[0] if values else 1, instance_id, explicit))

    entries, lines, pending = [], [], []
    warned, kinds = set(), set()
    for index, card, pid, identity, qty, instance_id, explicit in parsed:
        repeats = max(occurrences[identity], legacy_prints[_print_key(pid)])
        repeated = not explicit and repeats > 1
        instance = hint == 'instances' or instance_id or repeated
        kinds.add('instances' if instance else 'lines')
        if instance and qty != 1:
            key = _print_key(pid) if pid else identity
            if repeated and not instance_id and hint is None and key not in warned:
                ambiguous.append({'code': 'repeated_rows_with_count', 'printingId': pid,
                                  'rows': repeats, 'resolved_qty': repeats})
                warned.add(key)
            warnings.append({'code': 'stale_count_on_instance', 'index': index, 'stale_count': qty})
            qty = 1
        if pid and entries and entries[-1]['card'] == card:
            entries[-1]['qty'] += qty
            continue
        entry = {'printingId': pid, 'qty': qty, 'card': card}
        entries.append(entry)
        (lines if pid else pending).append(entry)
    return {'lines': lines, 'unresolved': pending, 'entries': entries, 'total': sum(e['qty'] for e in entries),
            'errors': errors, 'warnings': warnings, 'ambiguous': ambiguous,
            'representation': 'mixed' if len(kinds) > 1 else next(iter(kinds), 'empty')}


def total_cards(raw_cards: Any, *, source_hint: str | None = None) -> int:
    return normalize_deck_entries(raw_cards, source_hint=source_hint)['total']


def _default_standard_marks():
    # The application loads regulation with its database. A standalone engine
    # must not bootstrap database/config (or require server secrets) to play.
    regulation = sys.modules.get('services.regulation') or sys.modules.get(__package__ + '.regulation')
    if regulation is not None:
        return regulation.standard_marks()
    if 'database' in sys.modules:
        from services.regulation import standard_marks
        return standard_marks()
    return FALLBACK_STANDARD_MARKS


def rules_version_for(fmt: str, marks: Iterable[str] | None = None) -> str:
    if fmt == 'standard':
        marks = _default_standard_marks() if marks is None else marks
        return f"{RULES_REVISION}:standard:{''.join(sorted(set(marks)))}"
    return f'{RULES_REVISION}:{fmt}'


def to_deck_v2(raw_cards: Any, *, title: str | None = None, fmt: str | None = None,
               rules_version: str | None = None, source_ref: Mapping | None = None,
               source_hint: str | None = None, keep_fields: Iterable[str] = ('name',)) -> dict:
    """Produce a compact document without instance IDs or presentation-only counts."""
    norm = normalize_deck_entries(raw_cards, source_hint=source_hint)
    doc = raw_cards if isinstance(raw_cards, Mapping) else {}
    fmt = doc.get('format', 'standard') if fmt is None else fmt
    if fmt not in FORMATS:
        norm['errors'].append({'code': 'unknown_format'})
    if norm['errors'] or norm['ambiguous']:
        raise DeckContractError('Invalid deck structure', norm['errors'] + norm['ambiguous'])
    keep = set(keep_fields) - set(QTY_FIELDS + INSTANCE_ID_FIELDS)
    lines = []
    previous = None
    for entry in norm['entries']:
        if not entry['printingId']:
            previous = None
            continue
        if previous == entry['printingId']:
            lines[-1]['qty'] += entry['qty']
        else:
            fields = {k: v for k, v in entry['card'].items() if k in keep}
            lines.append({**fields, 'printingId': entry['printingId'], 'qty': entry['qty']})
        previous = entry['printingId']
    source = doc.get('sourceRef') if source_ref is None else source_ref
    if fmt == doc.get('format'):
        rules_version = rules_version or doc.get('rulesVersion')
    return {'schemaVersion': SCHEMA_VERSION, 'title': str(doc.get('title', '') if title is None else title),
            'format': fmt, 'rulesVersion': str(rules_version or rules_version_for(fmt)), 'lines': lines,
            'sourceRef': deepcopy(dict(source)) if isinstance(source, Mapping) else None,
            'unresolved': [{**deepcopy(e['card']), 'qty': e['qty']} for e in norm['unresolved']]}


def expand_instances(lines: Any, *, instance_id_factory: Callable[[], str] | None = None) -> list[dict]:
    """Expand checked quantity lines, never carrying a previous instance ID or weight."""
    if isinstance(lines, Mapping) and 'entries' in lines and 'errors' in lines:
        if lines['errors'] or lines.get('ambiguous'):
            raise DeckContractError('Invalid quantity lines', lines['errors'] + lines.get('ambiguous', []))
        lines = [{'card': e['card'], 'qty': e['qty']} for e in lines['entries']]
    norm = normalize_deck_entries(lines, source_hint='lines')
    if norm['errors']:
        raise DeckContractError('Invalid quantity lines', norm['errors'])
    if norm['total'] > 10000:  # Do not allocate unbounded lists from a submitted count.
        raise DeckContractError('Too many instances', [{'code': 'expansion_limit'}])
    result = []
    for line in norm['entries']:
        for _ in range(line['qty']):
            card = dict(line['card'])
            if line['printingId'] and not card.get('card_id'):
                card['card_id'] = line['printingId']
            if instance_id_factory:
                card['uniqueId'] = instance_id_factory()
            result.append(card)
    return result


# --------------------------------------------------------------------------- #
# Validation (P0-08)
# --------------------------------------------------------------------------- #
def validate_deck(raw_cards: Any, *, fmt: str = 'standard', card_lookup: Any = None,
                  standard_marks: Iterable[str] | None = None, name_aliases: Mapping[str, str] | None = None,
                  source_hint: str | None = None) -> dict:
    """Drafts may use structure_ok. Standard publication must require ok.

    For server-side decisions pass a trusted printingId -> facts mapping or
    callable. Never overlay submitted rule flags, aliases or marks onto it.
    Without a lookup the rows themselves are the (offline/preview) catalog.
    The caller chooses the format, not a potentially untrusted deck document.
    """
    norm = normalize_deck_entries(raw_cards, source_hint=source_hint)
    violations = list(norm['errors'])
    warnings = norm['warnings'] + norm['ambiguous']
    if fmt not in FORMATS:
        violations.append({'code': 'unknown_format'})
    structure_ok = not violations
    marks = set()
    if fmt == 'standard':
        marks = {str(m).strip().upper() for m in
                 (_default_standard_marks() if standard_marks is None else standard_marks)}

    entries, unverified = [], []
    for line in norm['entries']:
        pid = line['printingId']
        if card_lookup is None:
            card = line['card']
        else:
            facts = (card_lookup(pid) if callable(card_lookup) else card_lookup.get(pid)) if pid else None
            card = dict(facts) if facts else {}
        entries.append((pid, line['qty'], card))

    resolver = CopyLimitResolver.from_cards([card for _, _, card in entries], name_aliases)
    copy_counts, limited = Counter(), Counter()
    copy_names, summary = {}, []
    basic_pokemon = ace = radiant = 0
    for pid, qty, card in entries:
        name = str(card.get('name') or card.get('card_name') or _primary_name(card) or pid)
        trusted = card if card_lookup is not None else {}
        key = trusted.get('copy_limit_key') or trusted.get('copyLimitKey') or copy_limit_key(
            card if card else {'printingId': pid}, resolver)
        basic = is_basic_energy(card)
        copy_counts[key] += qty
        if not basic:
            limited[key] += qty
        copy_names.setdefault(key, {})[name] = pid
        summary.append({'printingId': pid, 'qty': qty, 'name': name, 'copyLimitKey': key, 'basicEnergy': basic})
        if is_basic_pokemon(card):
            basic_pokemon += qty
        if is_ace_spec(card):
            ace += qty
        if is_radiant(card):
            radiant += qty

        reason = None
        if not pid:
            reason = 'unresolved_card'
        elif not card:
            reason = 'unknown_printing'
        elif (any(str(ref).lower().startswith(('jp', 'prov_', 'prov:'))
                  for ref in (pid, card.get('legacy_card_id'), card.get('card_id')))
              and trusted.get('legality_verified') is not True and trusted.get('standard_legal') is not True):
            reason = 'no_official_legality_evidence'
        elif fmt == 'standard' and not basic and trusted.get('standard_legal') is not True:
            # Hub regulation_marks covers same-rule reprints, not just same-name cards.
            evidence = regulation_marks(card)
            if not evidence:
                reason = 'missing_regulation_mark'
            elif not evidence & marks:
                violations.append({'code': 'rotation', 'printingId': pid, 'name': name, 'marks': sorted(evidence)})
        if reason:
            unverified.append({'printingId': pid, 'name': name, 'qty': qty, 'reason': reason})

    if norm['total'] != DECK_SIZE:
        violations.append({'code': 'deck_size', 'total': norm['total'], 'expected': DECK_SIZE})
    if not basic_pokemon:
        violations.append({'code': 'no_basic_pokemon'})
    for key, count in limited.items():
        if count > MAX_COPIES:
            violations.append({'code': 'max_copies', 'copy_limit_key': key, 'count': count, 'limit': MAX_COPIES,
                               'names': list(copy_names[key]), 'printingId': next(iter(copy_names[key].values()))})
    if ace > 1:
        violations.append({'code': 'ace_spec_limit', 'count': ace, 'limit': 1})
    if radiant > 1:
        violations.append({'code': 'radiant_limit', 'count': radiant, 'limit': 1})
    if fmt == 'expanded':
        warnings.append({'code': 'expanded_not_verified', 'message': '開放賽制只檢查通用規則'})
    ok = not violations and not any(fmt == 'standard' or c['reason'] in ('unresolved_card', 'unknown_printing')
                                    for c in unverified)
    return {'ok': ok, 'playable': ok, 'structure_ok': structure_ok, 'format': fmt,
            'rules_version': rules_version_for(fmt, marks), 'total_cards': norm['total'],
            'copy_counts': dict(copy_counts), 'violations': violations, 'warnings': warnings,
            'unverified_cards': unverified, 'lines': summary}
