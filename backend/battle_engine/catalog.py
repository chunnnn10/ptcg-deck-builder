"""Offline Phase 2 contract reader. Supplementary definitions live in memory only."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING

from .evolution_chains import backfill_catalog_evolutions
from .models import Json

if TYPE_CHECKING:
    from .facts import CardRuleFacts

VERSION = 'ptcg-hub-v1'
FILES = ('cards-core.json', 'cards-printings.json', 'cards-locale-zh-tw.json')
ELEMENTS = ('Grass', 'Fire', 'Water', 'Lightning', 'Psychic', 'Fighting', 'Darkness', 'Metal',
            'Dragon', 'Colorless', 'Fairy')
BASIC_TYPES = frozenset(ELEMENTS[:8])
ENERGY_NAMES = {alias.casefold(): element for element, code, zh, jp in
                zip(ELEMENTS, 'GRWLPFDMNCY', '草火水雷超鬥惡鋼龍無妖', '草炎水雷超闘悪鋼竜無妖')
                for alias in (element, code, zh, jp)}
LABELS = {'Basic': '基礎', 'Stage 1': '1階進化', 'Stage 2': '2階進化', 'Item': '物品',
          'Supporter': '支援者', 'Stadium': '競技場', 'Pokémon Tool': '寶可夢道具',
          'Basic Energy': '基本能量', 'Special Energy': '特殊能量'}
OFFICIAL_TW_CARD_IMG_BASE = 'https://asia.pokemon-card.com/tw/card-img/'
_TW_IMAGE_FILE_RE = re.compile(r'^tw\d+\.(?:png|jpg|jpeg|webp)$', re.I)


def resolve_image_urls(printing: Mapping[str, object] | None) -> tuple[str, str]:
    """Return (image_url, remote_image_url) for a printing without mutating it."""
    if not isinstance(printing, Mapping):
        return '', ''
    raw = str(printing.get('image_url') or '').strip()
    remote = str(printing.get('remote_image_url') or '').strip()
    legacy = str(printing.get('legacy_card_id') or '').strip()
    region = str(printing.get('region') or 'tw').strip().casefold()
    if raw.startswith(('http://', 'https://')):
        return raw, remote or raw
    if raw.startswith('/images/'):
        filename = Path(raw).name
        if not remote and _TW_IMAGE_FILE_RE.fullmatch(filename):
            remote = OFFICIAL_TW_CARD_IMG_BASE + filename
        return raw, remote
    if not raw and legacy.isdigit() and region == 'tw':
        filename = f'tw{int(legacy):08d}.png'
        return f'/images/{filename}', remote or (OFFICIAL_TW_CARD_IMG_BASE + filename)
    return raw, remote


def normalize_energy_type(value: str) -> str:
    token = value.strip().strip('【】{}[]').casefold()
    if token not in ENERGY_NAMES:
        raise ValueError(f'Unknown energy type: {value}')
    return ENERGY_NAMES[token]


def normalized(name: str) -> str:
    return re.sub(r"[\s'’【】<>＜＞]", '', unicodedata.normalize('NFKC', name)).casefold()


def _document(doc: Json, field: str, *, wrapped: bool = False) -> Json:
    if not isinstance(doc, dict):
        raise ValueError('Expected a JSON object')
    if wrapped or 'schema_version' in doc:
        if doc.get('schema_version') != VERSION or not isinstance(doc.get(field), dict):
            raise ValueError(f'Invalid {VERSION} document: {field}')
        return doc[field]
    return doc


class CardCatalog:
    def __init__(self) -> None:
        self.core: dict[str, Json] = {}
        self.printings: dict[str, Json] = {}
        self.locale_zh_tw: dict[str, Json] = {}
        self._legacy: dict[str, str] = {}
        self._preferred: dict[str, str] = {}
        self._names: dict[str, list[str]] = {}
        self._rules: dict[str, CardRuleFacts] = {}

    @classmethod
    def from_contract_dir(cls, path: str | Path, *, verify_sha256: bool = True) -> CardCatalog:
        root = Path(path)
        manifest = json.loads((root / 'cards-manifest.json').read_bytes())
        if (not isinstance(manifest, dict) or manifest.get('schema_version') != VERSION
                or not isinstance(manifest.get('files'), list)
                or not all(isinstance(s, str) for s in manifest['files'])
                or sorted(manifest['files']) != sorted(FILES)):
            raise ValueError('Invalid card manifest')
        docs = []
        for name in FILES:
            raw = (root / name).read_bytes()
            if verify_sha256 and 'sha256' in manifest:
                hashes = manifest['sha256']
                if not isinstance(hashes, dict) or hashes.get(name) != hashlib.sha256(raw).hexdigest():
                    raise ValueError(f'SHA-256 mismatch: {name}')
            doc = json.loads(raw)
            _document(doc, 'printings' if name == FILES[1] else 'cards', wrapped=True)
            docs.append(doc)
        catalog = cls.from_dicts(*docs)
        if manifest.get('counts') != {'logical_cards': len(catalog.core), 'printings': len(catalog.printings),
                                      'locale_zh_tw': len(catalog.locale_zh_tw)}:
            raise ValueError('Manifest counts do not match contract')
        return catalog

    @classmethod
    def from_real_cards_json(cls, path: str | Path) -> CardCatalog:
        # The optional exporter is not loaded by the normal engine import path.
        if '.' in __package__:
            from ..services.card_identity.battle_export import export_contract_from_real_cards_json
        else:  # running from backend/ as in the application
            from services.card_identity.battle_export import export_contract_from_real_cards_json
        docs = export_contract_from_real_cards_json(path)
        return cls.from_dicts(*(docs[name] for name in FILES))

    @classmethod
    def from_dicts(cls, core: Json, printings: Json, locale_zh_tw: Json) -> CardCatalog:
        """Accept either three complete documents or their three inner mappings."""
        obj = cls()
        obj.core = deepcopy(_document(core, 'cards'))
        obj.printings = deepcopy(_document(printings, 'printings'))
        obj.locale_zh_tw = deepcopy(_document(locale_zh_tw, 'cards'))
        if ('schema_version' in locale_zh_tw and locale_zh_tw.get('locale') != 'zh-TW'
                or obj.core.keys() != obj.locale_zh_tw.keys()):
            raise ValueError('Missing or inconsistent zh-TW locale')
        for key, row in obj.core.items():
            loc = obj.locale_zh_tw[key]
            if (not isinstance(row, dict) or row.get('logical_card_key') != key
                    or row.get('supertype') not in ('pokemon', 'trainer', 'energy')
                    or not isinstance(loc, dict) or not isinstance(loc.get('name'), str)
                    or not isinstance(row.get('stage'), str) or not isinstance(row.get('evolves_from_name'), str)
                    or not all(isinstance(row.get(f), list) for f in ('types', 'subtypes', 'attacks', 'abilities'))
                    or not all(isinstance(loc.get(f), list) for f in ('attacks', 'abilities'))
                    or not all(type(row.get(f)) is int and row[f] >= 0 for f in ('hp', 'retreat_cost'))):
                raise ValueError(f'Invalid logical card: {key}')
            for group in ('abilities', 'attacks'):
                for skills in (row[group], loc[group]):
                    if not all(isinstance(x, dict) and isinstance(x.get('name_key'), str) for x in skills):
                        raise ValueError(f'Invalid {group}: {key}')
            for symbol in row['types']:
                normalize_energy_type(symbol)
            for attack in row['attacks']:
                if (not isinstance(attack.get('energy_cost'), list)
                        or type(attack.get('damage_base')) is not int):
                    raise ValueError(f'Invalid attack: {key}')
                for symbol in attack['energy_cost']:
                    normalize_energy_type(symbol)
        for pid, row in obj.printings.items():
            if (not isinstance(row, dict) or row.get('logical_card_key') not in obj.core
                    or row.get('printing_id') != pid):
                raise ValueError(f'Invalid printing: {pid}')
        backfill_catalog_evolutions(obj.core, obj.locale_zh_tw, populate_basic_name=True)
        obj._index()
        if obj._preferred.keys() != obj.core.keys():
            raise ValueError('Every card needs a printing')
        return obj

    def _index(self) -> None:
        from .facts import SIGNATURES, TRAINER_ALIASES
        self._names.clear()
        self._preferred.clear()
        self._legacy.clear()
        # Name-only imports prefer valid Pokémon, Supporter over the mislabelled
        # 奇樹 tool, signature variants, then the most recent mark. IDs always win.
        def rank(k: str) -> tuple:
            c = self.core[k]
            return (bool(c['hp']), 'Supporter' in c['subtypes'], k in SIGNATURES,
                    max(c.get('regulation_marks') or ['']), k)

        for key in sorted(self.core, key=rank, reverse=True):
            for text in [self.name(key), *self.core[key].get('aliases', [])]:
                self._names.setdefault(normalized(text), []).append(key)
        for names in TRAINER_ALIASES:
            # Preserve exact local-name matches if two languages both occur.
            keys = next((self._names[normalized(n)] for n in names if normalized(n) in self._names), [])
            if keys:
                for name in names:
                    self._names.setdefault(normalized(name), keys)
        for pid in sorted(self.printings, key=lambda x: (self.printings[x].get('region') != 'tw', x)):
            row = self.printings[pid]
            self._preferred.setdefault(row['logical_card_key'], pid)
            if row.get('legacy_card_id') not in ('', None):
                self._legacy.setdefault(str(row['legacy_card_id']), pid)
        for pid, row in self.printings.items():
            if stem := Path(row.get('image_url') or '').stem:
                self._legacy.setdefault(stem, pid)

    def get_core(self, logical_card_key: str) -> Json:
        return self.core[logical_card_key]

    def get_printing(self, printing_id: str) -> Json:
        return self.printings[printing_id]

    def get_locale(self, logical_card_key: str) -> Json:
        return self.locale_zh_tw[logical_card_key]

    def name(self, key: str) -> str:
        return self.locale_zh_tw[key]['name']

    def default_printing_id(self, key: str) -> str:
        return self._preferred[key]

    def image_urls(self, printing_id: str) -> tuple[str, str]:
        return resolve_image_urls(self.printings.get(printing_id))

    def remote_image_url(self, printing_id: str) -> str:
        return self.image_urls(printing_id)[1]

    def printing_for_legacy(self, card_id: str | int) -> str:
        ref = str(card_id)
        return ref if ref in self.printings else self._legacy[ref]

    def resolve_legacy_card_id(self, card_id: str | int) -> str:
        return self.printings[self.printing_for_legacy(card_id)]['logical_card_key']

    def keys_named(self, name: str) -> list[str]:
        return list(self._names.get(normalized(name), []))

    def resolve_by_name(self, name: str) -> str:
        return self._names[normalized(name)][0]

    def rules(self, key: str) -> CardRuleFacts:
        from .facts import compile_rules
        if key not in self._rules:
            self._rules[key] = compile_rules(key, self.core[key], self.locale_zh_tw[key])
        return self._rules[key]

    def with_supplemental_cards(self, extra_cards: Iterable[Json] | Mapping[str, Json]) -> CardCatalog:
        """Return a new catalog. Each record may combine core/locale/printing fields.

        Example: {'logical_card_key':'test:r','name':'基本火能量','supertype':'energy',
                  'subtype':'Basic Energy','types':['R']}.
        """
        other = deepcopy(self)
        other.add_supplemental_cards(extra_cards)
        return other

    def add_supplemental_cards(self, extra_cards: Iterable[Json] | Mapping[str, Json]) -> None:
        """Explicit in-memory registration, used by build_demo_decks before play."""
        if isinstance(extra_cards, Mapping):
            extra_cards = [dict(row, logical_card_key=k) for k, row in extra_cards.items()]
        layers = [self._supplement(deepcopy(row)) for row in extra_cards]
        keys, ids = set(self.core), set(self.printings)
        for core, loc, printing in layers:
            key, pid = core['logical_card_key'], printing['printing_id']
            if key in keys or pid in ids:
                raise ValueError(f'Duplicate supplemental card: {key}')
            keys.add(key)
            ids.add(pid)
        for core, loc, printing in layers:
            key = core['logical_card_key']
            self.core[key], self.locale_zh_tw[key] = core, loc
            self.printings[printing['printing_id']] = printing
        backfill_catalog_evolutions(self.core, self.locale_zh_tw, populate_basic_name=True)
        self._index()

    @staticmethod
    def _supplement(row: Json) -> tuple[Json, Json, Json]:
        row.update(row.pop('core', {}))
        loc = row.pop('locale', {})
        printing = row.pop('printing', {})
        name = loc.get('name') or row.pop('name', '')
        kind = row.get('supertype', '').casefold().replace('é', 'e')
        if not name or kind not in ('pokemon', 'trainer', 'energy'):
            raise ValueError('A supplemental card needs a name and supertype')
        key = row.get('logical_card_key') or f'{kind}::demo::{normalized(name)}'
        defaults = {'pokemon': 'Basic', 'trainer': 'Item', 'energy': 'Special Energy'}
        subtype = row.get('stage') or row.get('subtype') or (row.get('subtypes') or [defaults[kind]])[0]
        row.update(logical_card_key=key, supertype=kind, subtypes=row.get('subtypes') or [subtype],
                   stage=subtype if kind == 'pokemon' else '',
                   evolves_from_name=row.get('evolves_from_name') or row.get('evolves_from', ''),
                   types=[normalize_energy_type(t) for t in row.get('types', [])])
        for field in ('hp', 'retreat_cost'):
            row[field] = int(row.get(field, 0))
        for field in ('weaknesses', 'resistances', 'rule_boxes', 'regulation_marks'):
            row.setdefault(field, [])
        loc['name'] = name
        loc.setdefault('subtype_label', row.pop('subtype_label', LABELS.get(subtype, subtype)))
        for field in ('effect_text', 'rule_text'):
            loc.setdefault(field, row.pop(field, ''))
        for group in ('attacks', 'abilities'):
            texts = []
            for i, skill in enumerate(row.setdefault(group, [])):
                ref = skill.setdefault('name_key', f'{group}.{i}')
                texts.append({'name_key': ref, 'name': skill.pop('name', ''), 'effect': skill.pop('effect', '')})
                if group == 'attacks':
                    raw = str(skill.get('damage_raw', skill.get('damage', skill.get('damage_base', 0))))
                    number = re.search(r'\d+', raw)
                    skill['damage_base'] = int(number[0]) if number else 0
                    skill.setdefault('damage_modifier', raw[-1:] if raw.endswith(('+', '×', '-')) else '')
                    skill['energy_cost'] = [normalize_energy_type(t) for t in skill.get('energy_cost', skill.get('cost', []))]
            loc.setdefault(group, texts)
        printing.update(logical_card_key=key)
        printing.setdefault('printing_id', row.pop('printing_id', f'demo:{key}'))
        printing.setdefault('legacy_card_id', row.pop('card_id', ''))
        printing.setdefault('image_url', row.pop('image_url', ''))
        printing.setdefault('remote_image_url', row.pop('remote_image_url', ''))
        printing.setdefault('set_code', row.pop('set_code', ''))
        printing.setdefault('set_number', row.pop('set_number', ''))
        printing.setdefault('regulation_mark', row.pop('regulation_mark', ''))
        printing.setdefault('rarity', row.pop('rarity', ''))
        return row, loc, printing
