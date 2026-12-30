"""Deterministic, offline identity keys. A JP pivot identifies a *printing*, not a rule."""
from __future__ import annotations

import hashlib
import json
import re
from typing import NamedTuple, TypedDict

from ..card_name_overrides import ENERGY_NAME_MAP, TRAINER_NAME_MAP
from .rules import Card, ELEMENTS, card_types, clean, integer, split_skills, subtype, supertype, text, token


def normalize_set_code(code: str | None) -> str:
    return clean(code).upper()


def normalize_set_number(num: str | int | None) -> str:
    """066/108 → 66, SV-P 123 → 123; keep meaningful IDs like WAT and TG01."""
    number = clean(num).upper().split('/', 1)[0].strip().lstrip('#').strip()
    number = re.sub(r'^[A-Z][A-Z0-9-]*\s+#?(?=\d)', '', number)
    return re.sub(r'^0+(?=\d)', '', number)


def make_jp_pivot_key(set_code: str | None, set_number: str | int | None) -> str:
    code, num = normalize_set_code(set_code), normalize_set_number(set_number)
    return f'{code}:{num}' if code and num else ''


def make_printing_id(region: str, source_system: str, raw_id: str | int | None = None,
                     set_code: str | None = None, set_number: str | int | None = None) -> str:
    """Legacy IDs stay opaque. EN uses Live's set/number namespace, never the JP pivot."""
    region = region.lower()
    pivot = make_jp_pivot_key(set_code, set_number)
    identifier = pivot if region == 'en' and pivot else text(raw_id) or pivot
    if region not in ('tw', 'jp', 'en', 'prov') or not identifier:
        raise ValueError('A printing needs a region and an ID or set/number')
    if source_system == 'tcgdex' and region != 'en':
        # The old route prepended 'jp' to a TCGDex card ID. Its raw and converted
        # representations describe the same printing, never an official JP ID.
        if region == 'jp':
            identifier = identifier.removeprefix('jp')
        identifier = 'tcgdex:' + identifier
    return f'{region}:{identifier}'


class BasicEnergy(NamedTuple):
    element: str
    ptcgl_code: str | None  # Fairy has no SVE printing


# Scarlet & Violet Energies, first eight printings (G R W L P F D M).
BASIC_ENERGIES = {
    ELEMENTS[symbol].lower(): BasicEnergy(ELEMENTS[symbol].lower(), f'Basic {{{symbol}}} Energy SVE {num}')
    for num, symbol in enumerate('GRWLPFDM', 1)
}
BASIC_ENERGIES['fairy'] = BasicEnergy('fairy', None)
_BASIC_NAMES = {f'基本{ch}能量': element for ch, element in zip('草火水雷超鬥惡鋼妖', BASIC_ENERGIES)}
_ENERGY_LOOKUP = {token(alias): _BASIC_NAMES[tw] for alias, tw in ENERGY_NAME_MAP.items()}
_TRAINER_LOOKUP = {token(alias): token(tw) for alias, tw in TRAINER_NAME_MAP.items()}


def classify_basic_energy(name: str | None, card_type: str | None = None) -> BasicEnergy | None:
    """Exact aliases only: e.g. 燃火能量 is Special, despite the fixture's Basic subtype."""
    if card_type and supertype({'card_type': card_type}) != 'energy' and token(card_type) != 'basic':
        return None
    key = token(name).translate(str.maketrans('', '', '【】[]'))
    symbol = re.fullmatch(r'(?:basic)?\{([grwlpfdmy])\}energy', key)
    if symbol:
        return BASIC_ENERGIES[ELEMENTS[symbol[1].upper()].lower()]
    return BASIC_ENERGIES.get(_ENERGY_LOOKUP.get(key, ''))


def basic_for_card(card: Card) -> BasicEnergy | None:
    for field in ('name', 'canonical_tw_name', 'japanese_name', 'english_name', 'canonical_jp_name', 'canonical_en_name'):
        basic = classify_basic_energy(card.get(field), card.get('card_type') or card.get('supertype'))
        if basic:
            return basic
    return None


def canonical_name(card: Card) -> str:
    """Prefer TW; normalize known translation aliases without trusting name-only JP IDs."""
    names = [token(card.get(k)) for k in ('canonical_tw_name', 'chinese_name', 'name', 'japanese_name',
                                         'canonical_jp_name', 'english_name', 'canonical_en_name') if card.get(k)]
    if supertype(card) == 'trainer':
        for name in names:
            if name in _TRAINER_LOOKUP:
                return _TRAINER_LOOKUP[name]
        # Flavor portraits/era tags aren't part of these supporters' rules names.
        if names:
            return re.sub(r'^(老大的指令|博士的研究|妮莫)\([^()]+\)$', r'\1', names[0])
    return names[0] if names else token(card.get('card_id') or card.get('id'))


def rules_fingerprint(card: Card) -> str:
    """Ignore art, language typography, regulation, reminder boxes and reworded effect text."""
    attacks, abilities, _, _ = split_skills(card)
    facts = {
        'stage': token(subtype(card)), 'types': sorted(card_types(card)),
        'attacks': [(token(a['name']), sorted(a['energy_cost']), a['damage_base'], a['damage_modifier'])
                    for a in attacks],
        'abilities': [token(a['name']) for a in abilities],
    }
    if not attacks and not abilities:
        # Don't infer identical gameplay for two unprocessed, name-only placeholders.
        facts['unknown'] = (make_jp_pivot_key(card.get('set_code'), card.get('set_number')) or
                            text(card.get('card_id') or card.get('id')))
    return hashlib.sha256(json.dumps(facts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def compute_logical_card_key(card_dict: Card) -> str:
    """Content key for a local card. The hub links translations via exact printing evidence."""
    card = card_dict
    basic = basic_for_card(card)
    if basic:
        return 'energy::basic::' + basic.element
    name = canonical_name(card)
    if not name:
        raise ValueError('A logical card needs a name or stable ID')
    kind = supertype(card)
    if kind == 'trainer':
        label = subtype(card).casefold().replace('é', 'e').replace(' ', '_') or 'unknown'
        return f'trainer::{label}::{name}'
    if kind == 'energy':
        return f'energy::special::{name}'
    return f'pokemon::{name}::hp{integer(card.get("hp"))}::{rules_fingerprint(card)[:16]}'


class LiveLine(TypedDict):
    count: int
    en_name: str
    ptcgl_set: str
    ptcgl_num: str


def format_ptcgl_line(count: int, en_name: str, ptcgl_set: str, ptcgl_num: str | int) -> str:
    """Serialize one Live line (never a section header)."""
    line = f'{int(count)} {text(en_name)} {normalize_set_code(ptcgl_set)} {normalize_set_number(ptcgl_num)}'
    if not parse_ptcgl_line(line):
        raise ValueError('Invalid PTCG Live line')
    return line


def parse_ptcgl_line(line: str) -> LiveLine | None:
    """Return keyword arguments for format_ptcgl_line, or None for a header/invalid line."""
    match = re.fullmatch(r'([1-9]\d*)\s+([^\r\n]+?)\s+([A-Za-z0-9-]+)\s+([A-Za-z0-9-]*\d[A-Za-z0-9-]*)', text(line))
    if not match or not match[2].strip():
        return None
    return {'count': int(match[1]), 'en_name': match[2].strip(), 'ptcgl_set': normalize_set_code(match[3]),
            'ptcgl_num': normalize_set_number(match[4])}
