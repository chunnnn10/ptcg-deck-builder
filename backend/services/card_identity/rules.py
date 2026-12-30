"""Normalize the two crawlers' skills and TCGDex fields once for identity and battle."""
from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from typing import Any

Card = Mapping[str, Any]


def text(value: Any) -> str:
    return '' if value is None else str(value).strip()


def clean(value: Any) -> str:
    return re.sub('[\u200b-\u200f\ufeff]', '', unicodedata.normalize('NFKC', text(value))).strip()


def token(value: Any) -> str:
    return re.sub(r'[\s<>]+', '', clean(value)).casefold().replace('’', "'")


def integer(value: Any) -> int:
    match = re.search(r'\d+', clean(value))
    return int(match[0]) if match else 0


def decoded(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def many(value: Any) -> list:
    if not value:
        return []
    return list(value) if isinstance(value, (tuple, list)) else [value]


ELEMENTS = {
    'G': 'Grass', 'R': 'Fire', 'W': 'Water', 'L': 'Lightning', 'P': 'Psychic',
    'F': 'Fighting', 'D': 'Darkness', 'M': 'Metal', 'Y': 'Fairy', 'C': 'Colorless', 'N': 'Dragon',
}
_SYMBOLS = {**ELEMENTS, **dict(zip('草火水雷超鬥惡鋼妖無龍', ELEMENTS.values())),
            '炎': 'Fire', '闘': 'Fighting', '悪': 'Darkness', '竜': 'Dragon', '無色': 'Colorless'}


def energy_types(raw: Any) -> list[str]:
    """Handle JSON arrays, compact PTCG tokens, Chinese/Japanese icons and plain names."""
    result = []
    for value in many(raw):
        if isinstance(value, Mapping):
            result.extend(energy_types(value.get('type') or value.get('name')) * integer(value.get('count', 1)))
            continue
        for part in re.findall(r'[A-Za-z]+|[\u3400-\u9fff]+', clean(value)):
            if part.title() in ELEMENTS.values():
                result.append(part.title())
            elif part in _SYMBOLS:
                result.append(_SYMBOLS[part])
            elif all(ch in _SYMBOLS for ch in part.upper()):
                result.extend(_SYMBOLS[ch] for ch in part.upper())
    return result


def card_types(card: Card) -> list[str]:
    return energy_types(card.get('element_type') or card.get('attribute') or card.get('types'))


def supertype(card: Card) -> str:
    kind = token(card.get('card_type') or card.get('card_supertype') or card.get('supertype') or card.get('category'))
    if kind in ('trainer', 'trainers', '訓練家', '訓練家卡', 'トレーナーズ', 'item', 'supporter', 'stadium', 'pokémontool', 'pokemontool'):
        return 'trainer'
    if kind in ('energy', 'basicenergy', 'specialenergy', '能量', '能量卡', '基本能量', '特殊能量', 'エネルギー'):
        return 'energy'
    return 'pokemon'


_SUBTYPES = {
    'Basic': ('基礎', '基礎寶可夢', 'たね'), 'Stage 1': ('1階進化', '1進化', '一階進化'),
    'Stage 2': ('2階進化', '2進化', '二階進化'), 'Item': ('グッズ', '物品', '物品卡'),
    'Supporter': ('サポート', '支援者', '支援者卡'), 'Stadium': ('スタジアム', '競技場', '競技場卡'),
    'Pokémon Tool': ('pokemontool', 'tool', '寶可夢道具', 'ポケモンのどうぐ', 'ポケモンの道具'),
}
_LABELS = {token(alias): name for name, aliases in _SUBTYPES.items() for alias in (name, *aliases)}


def subtype(card: Card) -> str:
    value = (card.get('sub_type') or card.get('card_subtype') or card.get('subtype') or
             card.get('trainerType') or card.get('energyType'))
    if supertype(card) == 'pokemon':
        value = card.get('evolution_stage') or card.get('stage') or value
    elif not value and token(card.get('card_type')) in _LABELS:
        value = card.get('card_type')
    return _LABELS.get(token(value), clean(value))


def marks(card: Card) -> list[str]:
    values = many(decoded(card.get('regulation_marks'))) + [card.get('regulation_mark') or card.get('regulationMark')]
    return sorted({clean(v).upper() for v in values if clean(v).upper() not in ('', 'N/A', '-')})


# A prefix of bracketed icons (or a space-delimited compact cost), then name, damage, effect.
_PREFIX = re.compile(r'^((?:[【\[{(][^】\]})]+[】\]})]\s*)+|(?:[GRWLPFDMYCN草火炎水雷超鬥闘悪惡鋼妖無]+\s+)+)')
_ABILITY = re.compile(r'^(?:\[VSTAR力量\]\s*)?(?:[【\[]?(?:特性|寶可力量|Ability)[】\]:： ]+)\s*', re.I)
_RULE = re.compile(r'規則|ルール|放置方法|^\[?(?:太晶|テラスタル|Tera)\]?$', re.I)


def _string_skill(value: str) -> dict:
    name, _, effect = clean(value).partition('\n')
    cost = []
    match = _PREFIX.match(name)
    if match and (cost := energy_types(match[1])):
        name = name[match.end():].strip()
    damage = ''
    match = re.search(r'\s+(\d+\s*[+×xX-]?)(?:\s*:\s*|\s+|$)', name)
    if match:
        damage = match[1].strip()
        effect = (name[match.end():] + '\n' + effect).strip()
        name = name[:match.start()]
    return {'name': name, 'cost': cost, 'damage': damage, 'effect': effect}


def split_skills(card: Card) -> tuple[list[dict], list[dict], list[dict], str]:
    """Return attacks, abilities, rule boxes and standalone effect (not attack) text.

    Older TW snapshots mark [特性], [太晶], [ex規則] and even the entire text
    of Special Energy as attacks. Do not hash that boilerplate into variant keys.
    """
    attacks, abilities, boxes = [], [], []
    effects = [text(card.get('effect_text') or card.get('description') or card.get('effect'))]
    skills = many(decoded(card.get('skills')) or decoded(card.get('skills_json')))
    entries = [(s, 'attack') for s in skills]
    # Mixed parser payloads can put attacks in skills but abilities in a separate field.
    for field, role in (('attacks', 'attack'), ('abilities', 'ability')):
        for entry in many(decoded(card.get(field))):
            if entry not in skills:
                entries.append((entry, role))
    for value, default in entries:
        skill = value if isinstance(value, Mapping) else _string_skill(text(value))
        kind = token(skill.get('type') or default)
        name = clean(skill.get('name') or skill.get('title'))
        effect = text(skill.get('effect') or skill.get('text') or skill.get('description'))
        if kind in ('rule', 'rulebox') or _RULE.search(name):
            boxes.append({'name': name.strip('[]【】'), 'effect': effect})
        elif kind in ('ability', '特性', 'power') or _ABILITY.match(name):
            abilities.append({'name': _ABILITY.sub('', name), 'effect': effect})
        elif not name or name == '0':
            effects.append(effect)
        else:
            damage = clean(skill.get('damage') if skill.get('damage') is not None else skill.get('damage_raw'))
            modifier = re.search(r'[+×xX*−-]', damage)
            mod = modifier[0] if modifier else ''
            attacks.append({'name': name, 'effect': effect,
                            'energy_cost': energy_types(skill.get('cost') or skill.get('energy_cost') or skill.get('energy')),
                            'damage_raw': damage, 'damage_base': integer(damage),
                            'damage_modifier': '×' if mod in ('x', 'X', '*') else mod.replace('−', '-')})
    for rule in many(card.get('rule_boxes') or card.get('rule_text') or card.get('rule') or card.get('rules')):
        if isinstance(rule, Mapping):
            boxes.append({'name': text(rule.get('name')), 'effect': text(rule.get('effect') or rule.get('text'))})
        else:
            boxes.append({'name': '', 'effect': text(rule)})
    return attacks, abilities, boxes, '\n'.join(dict.fromkeys(e for e in effects if e))
