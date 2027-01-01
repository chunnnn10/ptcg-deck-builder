"""Deterministic, offline battle contract. Only the locale carries translated skill text."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from . import _db
from .hub import basic_live_code, live_from_alias
from .keys import (basic_for_card, compute_logical_card_key, make_jp_pivot_key, make_printing_id,
                   normalize_set_code)
from .rules import (Card, card_types, clean, decoded, energy_types, integer, many, marks,
                    split_skills, subtype, supertype, text, token)

try:
    from battle_engine.evolution_chains import backfill_catalog_evolutions
except ImportError:
    from backend.battle_engine.evolution_chains import backfill_catalog_evolutions

VERSION = 'ptcg-hub-v1'
_ZH_SUBTYPES = {
    'Basic': '基礎', 'Stage 1': '1階進化', 'Stage 2': '2階進化', 'Item': '物品', 'Supporter': '支援者',
    'Stadium': '競技場', 'Pokémon Tool': '寶可夢道具', 'Basic Energy': '基本能量', 'Special Energy': '特殊能量',
}
Contract = dict[str, dict[str, Any]]
_DEFAULT_SOURCE = {'tw': 'official_tw', 'jp': 'official_jp', 'en': 'limitless_en', 'prov': 'provisional'}


def _affinities(card: Card, field: str) -> list[dict]:
    values = card.get(field) or card.get('weaknesses' if field == 'weakness' else 'resistances')
    if not values and card.get(field + '_type'):
        values = [{'type': card[field + '_type'], 'value': card.get(field + '_value')}]
    result = []
    for value in many(values):
        if isinstance(value, Mapping):
            kind, amount = value.get('type') or value.get('attribute'), text(value.get('value'))
        else:
            kind = clean(value)
            match = re.search(r'[xX×+−-]?\s*\d+', kind)
            amount = match[0] if match else ''
        for element in energy_types(kind):
            result.append({'type': element, 'value': amount})
    return result


def _logic(record: Any) -> Any:
    record = decoded(record)
    if isinstance(record, Mapping):
        predicates = decoded(record.get('predicates'))
        if predicates:
            return predicates
        if 'logic_json' in record:
            return _logic(record['logic_json'])
        if 'predicates' in record:
            return []
    return record if isinstance(record, (dict, list)) else []


def _facts(card: Card, pivot: str, jp: Mapping, processed: Mapping) -> Any:
    foreign = jp.get(pivot) or jp.get((card.get('set_code'), card.get('set_number'))) or {}
    jp_id = foreign.get('card_id') if isinstance(foreign, Mapping) else foreign
    for raw in (card.get('processed_card_id'), jp_id, card.get('card_id'), card.get('legacy_card_id')):
        if raw and (facts := _logic(processed.get(raw))):
            return facts
    return _logic(card.get('logic_facts') or card.get('logic'))


def _code(aliases: Mapping, pid: str, raw: str, pivot: str, key: str) -> str:
    basic = basic_live_code(key)
    if basic:
        return basic['ptcgl_code']
    for ref in (pid, raw, pivot, key):
        if not ref:
            continue
        for alias in many(aliases.get(ref)):
            if isinstance(alias, str):
                alias = {'external_key': alias}
            if isinstance(alias, Mapping):
                code = live_from_alias({**alias, 'external_key': alias.get('ptcgl_code') or alias.get('external_key')}, 'export')
                if code:
                    return code['ptcgl_code']
    return ''


def _printing(card: Card, aliases: Mapping) -> dict:
    raw = text(card.get('legacy_card_id') or card.get('card_id') or card.get('id'))
    region = card.get('region') or ('prov' if raw.startswith('prov_') else 'tw')
    source = card.get('source_system') or _DEFAULT_SOURCE[region]
    code, number = normalize_set_code(card.get('set_code')), text(card.get('set_number'))
    pivot = make_jp_pivot_key(code, number) if region in ('tw', 'jp') else ''
    key = card.get('logical_card_key') or compute_logical_card_key(card)
    pid = card.get('printing_id') or make_printing_id(region, source, raw, code, number)
    image = text(card.get('image_url'))
    path = text(card.get('local_image_path') or card.get('image_file'))
    if path and not image:
        folder = 'images_jp' if region == 'jp' else 'images'
        image = path if path.startswith(('http://', 'https://', '/')) else f'/{folder}/{path}'
    return {'printing_id': pid, 'logical_card_key': key, 'region': region, 'source_system': source,
            'set_code': code, 'set_number': number, 'jp_pivot_key': pivot,
            'regulation_mark': text(card.get('regulation_mark')), 'rarity': text(card.get('rarity')),
            'image_url': image, 'legacy_card_id': raw,
            'ptcgl_code': card.get('ptcgl_code') or _code(aliases, pid, raw, pivot, key)}


_MEGA_M_PREFIX_RE = re.compile(r'^M(?:\s+|[A-Z\u30a0-\u30ff\u4e00-\u9fff])')


def _box_key(label: str) -> str:
    name = token(label).replace('寶可夢', '').replace('的規則', '').replace('規則', '')
    return {'太晶': 'tera', 'テラスタル': 'tera', 'tera': 'tera',
            '超級進化ex': 'mega', '超級進化': 'mega', 'メガシンカex': 'mega',
            'megaevolutionex': 'mega', 'mega': 'mega',
            '支援者': 'supporter', '物品': 'item', '物品卡': 'item',
            '光輝': 'radiant', 'v-union放置方法': 'v_union_setup'}.get(name, name or 'rule')


def _is_mega_ex(card: Card, boxes: list[dict]) -> bool:
    tags = {token(t) for t in many(card.get('tags')) + many(card.get('subtypes')) + many(card.get('rule_boxes'))}
    if 'mega' in tags:
        return True
    for box in boxes:
        if _box_key(box.get('name', '')) == 'mega':
            return True
        eff = text(box.get('effect'))
        if ('超級進化' in eff and '3' in eff) or ('mega evolution' in eff.casefold() and '3' in eff):
            return True
    for field in ('name', 'canonical_tw_name', 'japanese_name', 'canonical_jp_name', 'enName', 'en_name', 'canonical_en_name'):
        raw = text(card.get(field))
        if not raw:
            continue
        compact = re.sub(r'[\s\-]+', '', raw).casefold()
        if not compact.endswith('ex'):
            continue
        if raw.startswith(('超級', 'メガ')) or raw.casefold().startswith('mega ') or _MEGA_M_PREFIX_RE.match(raw):
            return True
    return False


def _card_layers(card: Card, key: str, tw: bool) -> tuple[dict, dict]:
    kind = key.split('::', 1)[0] if '::' in key else supertype(card)
    basic = basic_for_card(card)
    label = ('Basic Energy' if basic else 'Special Energy') if kind == 'energy' else subtype(card)
    attacks, abilities, boxes, effect = split_skills(card)
    retreat = card.get('retreat_cost') if card.get('retreat_cost') is not None else card.get('retreat')
    rule_boxes = {_box_key(b['name']) for b in boxes}
    if kind == 'pokemon' and _is_mega_ex(card, boxes):
        rule_boxes.add('mega')
    core = {
        'logical_card_key': key, 'supertype': kind, 'subtypes': [label] if label else [],
        'hp': integer(card.get('hp')) if kind == 'pokemon' else 0,
        'types': [basic.element.title()] if basic else card_types(card) if kind == 'pokemon' else [],
        'stage': label if kind == 'pokemon' else '',
        'evolves_from_name': text(card.get('evolves_from') or card.get('evolveFrom')),
        'retreat_cost': len(retreat) if isinstance(retreat, list) else integer(retreat),
        'weaknesses': _affinities(card, 'weakness'), 'resistances': _affinities(card, 'resistance'),
        'abilities': [], 'attacks': [], 'rule_boxes': sorted(rule_boxes),
        'regulation_marks': marks(card), 'logic_facts': [],
    }
    locale = {'name': text(card.get('name') if tw else card.get('canonical_tw_name')),
              'subtype_label': _ZH_SUBTYPES.get(label, label) if tw else '',
              'abilities': [], 'attacks': [], 'effect_text': effect if tw else '',
              'rule_text': '\n'.join(dict.fromkeys(' '.join(filter(None, (b['name'], b['effect']))) for b in boxes)) if tw else ''}
    for field, skills in (('attacks', attacks), ('abilities', abilities)):
        for index, skill in enumerate(skills):
            # Index is scoped to the logical key. No translated name belongs in core.
            name_key = f'{field}.{index}'
            data = {k: v for k, v in skill.items() if k not in ('name', 'effect')}
            core[field].append({**data, 'name_key': name_key, 'has_effect': bool(skill['effect'])})
            if tw:
                locale[field].append({'name_key': name_key, 'name': skill['name'], 'effect': skill['effect']})
    return core, locale


def _bytes(payload: dict) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')


def export_contract_from_cards(cards_iterable: Iterable[Card], jp_cards_map: Mapping | None = None,
                               processed_cards_map: Mapping | None = None, aliases_map: Mapping | None = None) -> Contract:
    """Return four documents keyed by filename, without I/O.

    JP rows/IDs are indexed by normalized pivot, processed rows by legacy ID, and
    Live codes/alias rows by printing ID, legacy ID, pivot or logical key (in order).
    Input defaults to TW. Explicit hub keys always win over recomputed identity.
    """
    core, printings, locale = {}, {}, {}
    jp, processed, aliases = jp_cards_map or {}, processed_cards_map or {}, aliases_map or {}
    prepared = [(_printing(card, aliases), card) for card in cards_iterable]
    # Prefer official TW text, then JP rules. Use the same representative regardless of SQL row order.
    prepared.sort(key=lambda pair: (('tw', 'jp', 'prov', 'en').index(pair[0]['region']),
                                    not pair[0]['source_system'].startswith('official_'), pair[0]['printing_id']))
    for printing, card in prepared:
        key, pid = printing['logical_card_key'], printing['printing_id']
        printings[pid] = printing
        tw = printing['region'] in ('tw', 'prov')
        if key not in core:
            core[key], locale[key] = _card_layers(card, key, tw)
        else:
            core[key]['regulation_marks'] = sorted(set(core[key]['regulation_marks']).union(marks(card)))
            if tw:
                other, translated = _card_layers(card, key, tw)
                core[key]['rule_boxes'] = sorted(set(core[key]['rule_boxes']).union(other['rule_boxes']))
                for field in ('effect_text', 'rule_text'):
                    if len(translated[field]) > len(locale[key][field]):
                        locale[key][field] = translated[field]
        if not core[key]['logic_facts']:
            core[key]['logic_facts'] = _facts(card, printing['jp_pivot_key'], jp, processed)
    # Standalone callers may have supplied a Live alias for only one alt-art.
    sibling_codes = {}
    for printing in printings.values():
        if printing['ptcgl_code']:
            sibling_codes.setdefault(printing['logical_card_key'], printing['ptcgl_code'])
    for printing in printings.values():
        if not printing['ptcgl_code']:
            printing['ptcgl_code'] = sibling_codes.get(printing['logical_card_key'], '')
    backfill_catalog_evolutions(core, locale, populate_basic_name=False)
    docs = {
        'cards-core.json': {'schema_version': VERSION, 'cards': core},
        'cards-printings.json': {'schema_version': VERSION, 'printings': printings},
        'cards-locale-zh-tw.json': {'schema_version': VERSION, 'locale': 'zh-TW', 'cards': locale},
    }
    docs['cards-manifest.json'] = {
        'schema_version': VERSION, 'files': list(docs),
        'counts': {'logical_cards': len(core), 'printings': len(printings), 'locale_zh_tw': len(locale)},
        'sha256': {filename: hashlib.sha256(_bytes(doc)).hexdigest() for filename, doc in docs.items()},
    }
    return docs


def save_contract(docs: Contract, output_dir: str | Path) -> Contract:
    """Atomically write contract files, replacing cards-manifest.json last."""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    ordered = [name for name in docs if name != 'cards-manifest.json']
    if 'cards-manifest.json' in docs:
        ordered.append('cards-manifest.json')
    for filename in ordered:
        raw = _bytes(docs[filename])
        fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=f'.{filename}.', suffix='.tmp')
        try:
            with os.fdopen(fd, 'wb') as handle:
                handle.write(raw)
            try:
                os.chmod(tmp_name, 0o644)
            except OSError:
                pass
            os.replace(tmp_name, directory / filename)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    return docs


def _save(docs: Contract, output_dir: str | Path | None) -> Contract:
    if output_dir is not None:
        save_contract(docs, output_dir)
    return docs


def export_contract_from_real_cards_json(input_path: str | Path, output_dir: str | Path | None = None) -> Contract:
    """Read the TW JSON list offline. An omitted output_dir means no files are written."""
    cards = json.loads(Path(input_path).read_text(encoding='utf-8'))
    return _save(export_contract_from_cards(cards), output_dir)


def export_contract_from_db(conn: _db.Connection, output_dir: str | Path | None = None) -> Contract:
    """Bulk read the hub plus TW/JP rule rows, including unbackfilled TW cards. No writes to DB."""
    def by_id(table: str) -> dict:
        if not _db.has_table(conn, table):
            return {}
        return {text(row['card_id']): row for row in _db.rows(conn, f'SELECT * FROM {table}')}

    tw, jp, processed = by_id('cards'), by_id('jp_cards'), by_id('processed_cards')
    pivots = {make_jp_pivot_key(c.get('set_code'), c.get('set_number')): c for c in jp.values()
              if c.get('source_system', 'official_jp') == 'official_jp' and c.get('set_code') and c.get('set_number')}
    aliases = {}
    for alias in _db.rows(conn, '''SELECT a.*,p.jp_pivot_key,l.canonical_en_name FROM external_card_aliases a
             JOIN logical_cards l ON l.logical_card_key=a.logical_card_key
             LEFT JOIN card_printings p ON p.printing_id=a.printing_id
             WHERE a.source IN ('ptcgl_code','limitless_en')
             ORDER BY CASE WHEN a.source='ptcgl_code' THEN 0 ELSE 1 END, a.confidence DESC, a.external_key'''):
        if live := live_from_alias(alias, 'export'):
            for ref in (alias['printing_id'], alias['jp_pivot_key'], alias['logical_card_key']):
                if ref:
                    aliases.setdefault(ref, live['ptcgl_code'])
    cards = []
    for p in _db.rows(conn, 'SELECT l.*,p.* FROM card_printings p JOIN logical_cards l USING(logical_card_key)'):
        raw = p['legacy_card_id']
        if p['region'] in ('tw', 'prov'):
            row = tw.pop(raw, {})
        elif p['region'] == 'jp':
            row = jp.get(raw, {})
        else:
            row = {}
        cards.append({**p, **row, 'name': row.get('name') or p['canonical_tw_name'], 'logical_card_key': p['logical_card_key']})
    cards.extend(row for row in tw.values() if not row.get('replaced_by') and row.get('source') != 'replaced')
    return _save(export_contract_from_cards(cards, pivots, processed, aliases), output_dir)
