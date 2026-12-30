"""Deck-builder boundary. Resolve a printing once, before instantiating the match."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
import re

if '.' in __package__:
    from ..services import deck_contract as contract
else:
    from services import deck_contract as contract

from .catalog import CardCatalog
from .models import DeckEntry, Json


class DeckValidationError(ValueError):
    pass


def validate_deck(deck: Iterable[DeckEntry], catalog: CardCatalog, *, format: str = 'free',
                  standard_marks: Iterable[str] | None = None) -> list[DeckEntry]:
    """Resolve trusted catalog facts once. Phase 3 demo decks use free play."""
    result, lines, facts = [], [], {}
    for entry in deck:
        if not isinstance(entry, DeckEntry) or type(entry.count) is not int or entry.count <= 0:
            raise DeckValidationError('Expected positive integer card counts')
        key = entry.logical_card_key
        if key not in catalog.core:
            raise DeckValidationError(f'Unknown logical card: {key}')
        pid = entry.printing_id or catalog.default_printing_id(key)
        if pid not in catalog.printings or catalog.get_printing(pid)['logical_card_key'] != key:
            raise DeckValidationError('Printing does not match logical card')
        facts[pid] = {**catalog.get_core(key), **catalog.get_printing(pid), 'name': catalog.name(key),
                      'ace_spec': catalog.rules(key).ace_spec}
        result.append(DeckEntry(key, pid, entry.count))
        lines.append({'printingId': pid, 'qty': entry.count})
    report = contract.validate_deck(lines, fmt=format, card_lookup=facts, standard_marks=standard_marks)
    if not report['ok']:
        messages = {'max_copies': 'Maximum 4 copies per name', 'ace_spec_limit': 'Maximum 1 ACE SPEC per deck',
                    'radiant_limit': 'Maximum 1 Radiant Pokémon per deck', 'no_basic_pokemon': 'Deck needs a Basic Pokémon',
                    'deck_size': f"Expected exactly 60 cards, got {report['total_cards']}",
                    'rotation': 'Card outside Standard rotation'}
        issues = [messages.get(v['code'], v['code']) for v in report['violations']]
        if report['unverified_cards']:
            issues.append('Unverified card legality')
        raise DeckValidationError('; '.join(issues))
    return result


def _lines(text: str) -> Iterable[Json]:
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or re.fullmatch(r'(?:寶可夢|訓練家|能量|總計|Pokémon|Trainer|Energy|Total Cards)[:：]\s*\d*', line, re.I):
            continue
        # frontend/js/io_manager.js emits 名稱 (image_file stem) 4張.
        if match := re.fullmatch(r'(.+?)\s+(?:[xX×]\s*)?(\d+)\s*張?', line):
            ref, count = match.groups()
        elif match := re.fullmatch(r'(\d+)\s*[xX×]?\s+(.+)', line):
            count, ref = match.groups()
        else:
            raise DeckValidationError(f'Cannot parse deck line: {line}')
        if match := re.fullmatch(r'(.+?)\s*\(([^()]*)\)', ref):
            yield {'name': match[1], 'card_id': match[2], 'count': int(count)}
        elif '::' in ref:
            yield {'logical_card_key': ref, 'count': int(count)}
        else:
            yield {'name': ref, 'count': int(count)}


def adapt_deck_builder_payload(payload: Json | str | list[Json], catalog: CardCatalog, *,
                               format: str = 'free', standard_marks: Iterable[str] | None = None) -> list[DeckEntry]:
    norm = (contract.normalize_deck_entries(list(_lines(payload)), source_hint='lines') if isinstance(payload, str)
            else contract.normalize_deck_entries(payload))
    if norm['errors']:
        raise DeckValidationError(f"Invalid deck: {norm['errors'][0]['code']}")
    entries: Counter[tuple[str, str]] = Counter()
    for line in norm['entries']:
        row = line['card']
        try:
            pid = catalog.printing_for_legacy(line['printingId']) if line['printingId'] else ''
            for field in ('printing_id', 'card_id'):
                if row.get(field) not in (None, '') and catalog.printing_for_legacy(row[field]) != pid:
                    raise DeckValidationError('Conflicting card IDs')
            key = row.get('logical_card_key') or (catalog.get_printing(pid)['logical_card_key'] if pid
                                                  else catalog.resolve_by_name(row['name']))
            entries[key, pid or catalog.default_printing_id(key)] += line['qty']
        except (KeyError, AttributeError, TypeError) as exc:
            raise DeckValidationError('Unknown card reference') from exc
    deck = (DeckEntry(key, pid, n) for (key, pid), n in entries.items())
    return validate_deck(deck, catalog, format=format, standard_marks=standard_marks)


DEMO_DECK_NAMES = ('噴火龍ex・音速搜索', '水君V・水雷快攻')


def _supplements() -> Iterable[Json]:
    for zh, element in zip('草火水雷超鬥惡鋼', 'Grass Fire Water Lightning Psychic Fighting Darkness Metal'.split()):
        yield {'name': f'基本{zh}能量', 'logical_card_key': f'energy::basic::{element.lower()}',
               'supertype': 'energy', 'subtype': 'Basic Energy', 'types': [element],
               'aliases': [f'Basic {element} Energy', f'{element} Energy']}
    for name, effect in [('噴射能量', '從手牌附於備戰寶可夢時，與戰鬥寶可夢互換。'),
                         ('雙重渦輪能量', '提供2個無色能量，對對手寶可夢的招式傷害減少20點。'),
                         ('夜光能量', '沒有其他特殊能量時提供任意1個基本屬性能量。'),
                         ('逆轉能量', '獎賞卡落後時，附於無規則進化寶可夢可提供3個任意基本屬性能量。')]:
        yield {'name': name, 'supertype': 'energy', 'effect_text': effect}
    for name, subtype, text in [
        ('巢穴球', 'Item', '從牌庫選擇1隻基礎寶可夢放到備戰區，重洗牌庫。'),
        ('寶可夢交替', 'Item', '將自己的戰鬥寶可夢與備戰寶可夢互換。'),
        ('厲害釣竿', 'Item', '將棄牌區最多3張寶可夢或基本能量放回牌庫並重洗。'),
        ('夜晚擔架', 'Item', '從棄牌區取回1張寶可夢或基本能量。'),
        ('能量回收', 'Item', '從棄牌區取回最多2張基本能量。'),
        ('傷藥', 'Item', '將自己的1隻寶可夢恢復30HP。'),
        ('寶可夢中心姐姐', 'Supporter', '將自己的1隻寶可夢恢復60HP並解除特殊狀態。'),
        ('桌台市', 'Stadium', '雙方在各自回合可使用1次，從牌庫選擇1隻無規則的基礎寶可夢放到備戰區。'),
    ]:
        yield {'name': name, 'supertype': 'trainer', 'subtype': subtype, 'effect_text': text}
    for name, hp, element, weakness, parent, attack, cost, damage in [
        ('小火龍', 70, 'Fire', 'Water', '', '火花', ['R'], 20),
        ('火恐龍', 100, 'Fire', 'Water', '小火龍', '火焰爪', ['R', 'C'], 60),
        ('波波', 60, 'Colorless', 'Lightning', '', '起風', ['C'], 20),
        ('密勒頓ex', 220, 'Lightning', 'Fighting', '', '光子引爆', ['L', 'L', 'C'], 220),
    ]:
        miraidon = name == '密勒頓ex'
        yield {'name': name, 'supertype': 'pokemon', 'hp': hp, 'types': [element],
               'weaknesses': [{'type': weakness, 'value': '×2'}], 'retreat_cost': 1,
               'stage': 'Stage 1' if parent else 'Basic', 'evolves_from': parent,
               'attacks': [{'name': attack, 'cost': cost, 'damage': damage,
                            'effect': '在下個自己的回合，這隻寶可夢無法使用招式。' if miraidon else ''}],
               'abilities': [{'name': '串聯單元', 'effect': '每回合1次，從牌庫將最多2隻基礎雷寶可夢放到備戰區。'}] if miraidon else [],
               'rule_boxes': ['ex'] if miraidon else []}


def build_demo_decks(catalog: CardCatalog) -> tuple[list[DeckEntry], list[DeckEntry]]:
    """Register missing demo definitions once on this catalog, then return two validated decks."""
    catalog.add_supplemental_cards(c for c in _supplements() if not catalog.keys_named(c['name']))
    common = {'博士的研究': 3, '奇樹': 3, '老大的指令': 2, '寶可夢交替': 2, '厲害釣竿': 1,
              '夜晚擔架': 1, '光輝甲賀忍蛙': 1, '噴射能量': 2}
    fire = {**common, '小火龍': 4, '火恐龍': 1, 'pokemon::噴火龍ex::hp330::3798a47c7f91baaf': 3,
            '波波': 2, 'pokemon::比比鳥::hp80::546c4899b567d0d4': 1, '大比鳥ex': 2,
            'pokemon::噴火龍v::hp220::6f146640fca3aa99': 2, '高級球': 4, '好友寶芬': 3,
            '巢穴球': 2, '神奇糖果': 4, '桌台市': 1, '氣球': 1, '能量輸送': 1, '基本火能量': 14}
    water = {**common, '水君V': 3, '起源帕路奇亞V': 3, '起源帕路奇亞VSTAR': 2,
             'pokemon::皮卡丘ex::hp190::286da2f7fd8a3726': 3, '密勒頓ex': 2,
             'pokemon::瑪納霏::hp70::db68397c70078080': 1, '高級球': 3, '巢穴球': 4,
             '能量輸送': 2, '能量回收': 1, '氣球': 2, '反擊捕捉器': 1, '衝浪海灘': 1,
             '基本水能量': 9, '基本雷能量': 8}

    def entries(deck: dict[str, int]) -> list[DeckEntry]:
        return validate_deck((DeckEntry(k if k in catalog.core else catalog.resolve_by_name(k), count=n)
                              for k, n in deck.items()), catalog)
    return entries(fire), entries(water)
