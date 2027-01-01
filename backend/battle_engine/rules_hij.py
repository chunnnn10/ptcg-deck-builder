"""H/I/J rules catalog + strict template compilers (pure stdlib, no engine I/O).

This module is read-only rule data: it never executes card text, never mutates
engine state and never imports Flask/psycopg2/third-party packages.  It is the
authoritative source for the H/I/J expansion names, ops and passive steps until
the engine-core worktree wires ``facts.compile_rules`` into it.
"""
from __future__ import annotations

import re
from typing import Any

from .catalog import normalize_energy_type, normalized
from .models import Json

# --------------------------------------------------------------------------
# Shared closed vocabularies (kept in sync with shared-op-contract.md)
# --------------------------------------------------------------------------

LEGAL_OPS = frozenset({
    # Executable effect ops (existing + extended + new H/I/J core ops)
    'DRAW', 'DRAW_UNTIL', 'DRAW_PER', 'DISCARD_HAND_DRAW', 'SHUFFLE_DRAW',
    'IONO_SHUFFLE_DRAW', 'SEARCH_DECK', 'SEARCH_DECK_MULTI', 'RECOVER_DISCARD',
    'ATTACH_ENERGY_FROM_DECK', 'LOOK_TOP', 'LOOK_BOTTOM',
    'DISCARD_COST_THEN_SEARCH', 'DISCARD_DRAW', 'RARE_CANDY_EVOLVE',
    'EVOLVE_FROM_DECK', 'DEVOLVE', 'SWITCH_OWN_ACTIVE', 'SWITCH_OPPONENT_ACTIVE',
    'OPP_SELF_SWITCH', 'SWAP_SELF_ACTIVE', 'MOVE_ENERGY', 'SWITCH_AND_MOVE_ENERGY',
    'HEAL', 'HEAL_SELF', 'PLAY_DOLL', 'SEQUENCE', 'END_TURN', 'SHUFFLE',
    'MOVE_COUNTERS', 'SELF_KO_PLACE_COUNTERS', 'PLACE_COUNTERS',
    'RETURN_SELF_ALL', 'SCOOP_UP', 'ITEM_LOCK', 'SUPPORTER_LOCK', 'STADIUM_LOCK',
    'HAND_TRIM', 'OPP_HAND_TO_BOTTOM', 'DISCARD_OPP_HAND', 'DISCARD_OPP_ENERGY',
    'DISCARD_TOOL', 'DISCARD_OPP_TOOL_SPECIAL_OR_STADIUM', 'PUT_HAND_ON_TOP',
    'HAND_TO_BOTTOM_DRAW', 'MILL', 'PRIZE_SHUFFLE_RESET', 'TURN_DAMAGE_BOOST',
    'NEXT_TURN_DAMAGE_REDUCTION', 'PREVENT_DAMAGE_FROM_EX', 'EXTRA_PRIZE_ON_KO',
    'SWITCH_SELF_AFTER_ATTACK', 'DISCARD_STADIUM', 'RECOIL', 'RETREAT_LOCK',
    'ATTACK_LOCK', 'APPLY_CONDITION', 'ENERGY_DISCARD', 'DISCARD_ALL_ENERGY',
    'BENCH_DAMAGE', 'DISCARD_SELF_ENERGY', 'BENCH_FROM_OPP_HAND',
    'KO_OPP_ACTIVE', 'REVEAL_OPP_HAND', 'SELF_TO_TOP_DECK',
    'PIERCE_EFFECTS', 'BONUS', 'SELF_ENERGY_DISCARD_DAMAGE',
    'UNSUPPORTED',
    # Passive ops (Pokémon abilities / tools / stadiums / energies)
    'MAX_HP', 'RETREAT_COST', 'DAMAGE_BOOST', 'DAMAGE_REDUCTION',
    'ATTACK_COST_REDUCTION', 'ATTACK_COST_INCREASE', 'SURVIVE_FULL_HP',
    'PROTECT_BENCH', 'SELF_BENCH_SAFE', 'PREVENT_EX_DAMAGE', 'FREE_BASIC_RETREAT',
    'PRIZE_COST_REDUCTION', 'PRIZE_MOD', 'TOOL_JAM', 'BENCH_LIMIT',
    'ITEM_LOCK_PASSIVE', 'SUPPORTER_LOCK_PASSIVE', 'STADIUM_LOCK_PASSIVE',
    'CONDITION_IMMUNITY', 'EFFECT_IMMUNITY_AURA', 'POISON_COUNTERS',
    'ON_DAMAGED_COUNTERS', 'ON_DAMAGED_DRAW', 'ON_KO_SEARCH', 'ON_KO_MOVE_ENERGY',
    'END_OF_TURN_ATTACH_ENERGY', 'WEAKNESS_OVERRIDE', 'ATTACK_GUARD',
    'CHECKUP_COUNTERS',
})

LEGAL_FILTERS = frozenset({
    'any', 'pokemon', 'trainer', 'energy', 'basic', 'stage1', 'stage2',
    'evolution', 'basic70', 'plain_pokemon', 'plain_basic', 'no_rule_box',
    'has_rule_box', 'ex', 'mega_ex', 'tera', 'future', 'ancient',
    'item', 'tool', 'stadium', 'supporter', 'basic_energy', 'special_energy',
    'water_pokemon', 'lightning_basic', 'pokemon_or_basic_energy', 'type',
    'basic_type', 'hp_max', 'hp_min', 'remaining_hp_max', 'name', 'prefix',
    'name_contains',
})

_TYPE_ZH = {'草': 'Grass', '火': 'Fire', '水': 'Water', '雷': 'Lightning',
            '超': 'Psychic', '鬥': 'Fighting', '惡': 'Darkness', '鋼': 'Metal',
            '龍': 'Dragon', '無': 'Colorless', '妖': 'Fairy'}
_STATUS_ZH = {'中毒': 'Poisoned', '灼傷': 'Burned', '燒傷': 'Burned',
              '睡眠': 'Asleep', '麻痺': 'Paralyzed', '混亂': 'Confused'}
_CONDITION_EN = {'Poisoned': 'Poisoned', 'Burned': 'Burned', 'Asleep': 'Asleep',
                 'Paralyzed': 'Paralyzed', 'Confused': 'Confused'}

_FULLWIDTH_TRAINER = str.maketrans({
    '０': '0', '１': '1', '２': '2', '３': '3', '４': '4', '５': '5',
    '６': '6', '７': '7', '８': '8', '９': '9',
    '，': ',', '（': '(', '）': ')', '：': ':', '；': ';',
    '！': '!', '？': '?', '　': ' ', '＋': '+', '－': '-', '＝': '=',
    '×': 'x', '「': '"', '」': '"', '『': '"', '』': '"',
    '“': '"', '”': '"',
})

_PUNCT = [('，', ','), ('（', '('), ('）', ')'), ('：', ':'), ('；', ';'),
          ('　', ' '), ('－', '-')]
_REMINDER = re.compile(r'\[[^\]]*\]')


def _op(op: str, **params: Any) -> Json:
    return {'op': op, **params}


def _search(kind: str, count: Any = 1, destination: str = 'hand', **kw: Any) -> Json:
    return _op('SEARCH_DECK', filter=kind, count=count, destination=destination, **kw)


def _seq(*steps: Json, **kw: Any) -> Json:
    flat: list[Json] = []
    for step in steps:
        if step.get('op') == 'SEQUENCE' and isinstance(step.get('steps'), list):
            flat.extend(step['steps'])
        else:
            flat.append(step)
    return _op('SEQUENCE', steps=flat, **kw)


def _clause(source: str, index: int, label: str, text: str, reason: str = 'no_template') -> Json:
    return {'source': source, 'index': int(index), 'label': label, 'text': text, 'reason': reason}


def _has_op(step: Json | None) -> bool:
    return bool(step and step.get('op') and step.get('op') != 'UNSUPPORTED')


# --------------------------------------------------------------------------
# Text normalisation (trainer contract uses NFKC-style halfwidth; Pokémon
# contract intentionally does NOT, so fullwidth parentheses survive).
# --------------------------------------------------------------------------

def _split_outside_parens(text: str, *, split_ascii_dot: bool = False,
                          split_semicolon: bool = False) -> list[str]:
    """Split ``text`` into clauses only outside ``(...)`` groups."""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    n = len(text)
    for i, ch in enumerate(text):
        if ch == '(':
            depth += 1
            buf.append(ch)
        elif ch == ')':
            if depth > 0:
                depth -= 1
            buf.append(ch)
        elif depth == 0 and (
            ch == '。'
            or (split_semicolon and ch == ';')
            or (split_ascii_dot and ch == '.' and not (
                i > 0 and i + 1 < n and text[i - 1].isdigit() and text[i + 1].isdigit()
            ))
        ):
            seg = ''.join(buf).strip()
            if seg:
                parts.append(seg)
            buf = []
        else:
            buf.append(ch)
    tail = ''.join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _normalize_trainer_text(text: str) -> str:
    t = (text or '').translate(_FULLWIDTH_TRAINER)
    t = re.sub(r'\s+', '', t)
    t = t.replace('【', '[').replace('】', ']')
    # Strip parenthetical reminder sentences that contain sentence-ending 。
    # (keeps inline exceptions like ("擁有規則的寶可夢"除外) intact).
    t = re.sub(r'\([^()]*。[^()]*\)', '', t)
    return t


def _normalize_card_text(text: str) -> str:
    t = (text or '').replace('\u200c', '').replace('\u200b', '').replace('\ufeff', '')
    for a, b in _PUNCT:
        t = t.replace(a, b)
    t = _REMINDER.sub('', t)
    return re.sub(r'\s+', ' ', t).strip()


def _split_trainer_sentences(text: str) -> list[str]:
    return _split_outside_parens(text, split_ascii_dot=True)


def _split_card_clauses(text: str) -> tuple[list[str], list[str]]:
    """Split an ability/attack text into clauses; returns (clauses, sources)."""
    out: list[str] = []
    src: list[str] = []
    for i, part in enumerate(_split_outside_parens(text, split_semicolon=True), 1):
        part = part.strip()
        if part:
            out.append(part)
            src.append(f'c{i}')
    return out, src


_TRAINER_BOILERPLATE = frozenset({
    '在自己的回合時物品卡可不限張數使用',
    '在自己的回合時支援者卡只可使用1張',
    '寶可夢道具卡附於自己的寶可夢使用',
    '1隻寶可夢只可附上1張寶可夢道具卡並且保持附加狀態',
    '在自己的回合時可將不限張數的寶可夢道具卡附於自己的寶可夢身上',
    '在自己的回合時只可將1張競技場卡放置於戰鬥場旁邊',
    '若其他名稱的競技場卡被放置則將這張卡丟到棄牌區',
    '並且重洗牌庫',
    '並重洗牌庫',
    '重洗牌庫',
    '重洗自己的牌庫',
    '在自己的回合時可將不限張數的寶可夢道具卡附於自己的寶可夢身上1隻寶可夢只可附上1張寶可夢道具卡並且保持附加狀態',
    '在自己的回合時只可將1張競技場卡放置於戰鬥場旁邊若其他名稱的競技場卡被放置則將這張卡丟到棄牌區',
    '寶可夢道具卡附於自己的寶可夢使用1隻寶可夢只可附上1張寶可夢道具卡並且保持附加狀態',
})


def _iter_ops(obj: Any) -> Any:
    if isinstance(obj, dict):
        if 'op' in obj:
            yield obj
        for value in obj.values():
            yield from _iter_ops(value)
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            yield from _iter_ops(value)


# --------------------------------------------------------------------------
# Trainer text template compiler (T01-T32 + G1/G3 guards + merge rules)
# --------------------------------------------------------------------------

def _trainer_guard(sentence: str) -> Json | None:
    sentence = sentence.replace(',', '')
    if (m := re.fullmatch(r'這張卡必須將自己的(\d+)張手牌丟棄才可使用', sentence)):
        return {'guard': 'discard_cost', 'discard_count': int(m.group(1))}
    if (m := re.fullmatch(r'這張卡只有在將自己的(\d+)張手牌丟到棄牌區才可使用', sentence)):
        return {'guard': 'discard_cost', 'discard_count': int(m.group(1))}
    if (m := re.fullmatch(r'這張卡必須從手牌選擇(\d+)張卡丟棄才可使用', sentence)):
        return {'guard': 'discard_cost', 'discard_count': int(m.group(1))}
    if re.fullmatch(r'這張卡只有在自己的手牌只有這1張時才可使用', sentence):
        return {'guard': 'only_card_in_hand'}
    if re.fullmatch(r'這張卡(?:必須|只有在)在上個對手的回合自己的(?:寶可夢|"?超級進化寶可夢\[ex\]"?)\[昏厥\]了?時?才可使用', sentence):
        return {'guard': 'own_ko_last_turn'}
    if re.fullmatch(r'這張卡只有在自己剩餘獎賞卡的?張數比對手剩餘獎賞卡的?張數多時才可使用', sentence):
        return {'guard': 'behind'}
    if (m := re.fullmatch(r'若自己的場上有"([^"]+)"', sentence)):
        return {'guard': 'board_name_contains', 'board_name': m.group(1)}
    if (m := re.fullmatch(r'這張卡只有在自己的場上有"([^"]+)"時才可使用', sentence)):
        return {'guard': 'board_name_contains', 'board_name': m.group(1)}
    if (m := re.fullmatch(r'這張卡只有在自己的場上有\[(\w+)\]寶可夢時才可使用', sentence)):
        return {'guard': 'board_type', 'board_type': _TYPE_ZH.get(m.group(1), 'any')}
    return None


def _map_discard_draw_filter(kind: str) -> str:
    if '擁有規則的寶可夢' in kind:
        return 'plain_pokemon'
    return {
        '寶可夢卡': 'pokemon',
        '基本能量卡': 'basic_energy',
        '能量卡': 'energy',
        '訓練家卡': 'trainer',
        '卡': 'any',
    }.get(kind, 'any')


def _trainer_template(sentence: str) -> Json | None:
    """Return one executable step for a regularised official zh-TW sentence."""
    sentence = sentence.replace(',', '')
    if (m := re.fullmatch(
        r'(?:然後)?從自己的手牌將最多(\d+)張'
        r'(寶可夢卡\("?擁有規則的寶可夢"?除外\)|寶可夢卡|基本能量卡|能量卡|訓練家卡|卡)'
        r'丟棄從(?:自己的)?牌庫抽出與其張數[x×](\d+)張相同數量的卡?',
        sentence,
    )):
        return _op('DISCARD_DRAW', filter=_map_discard_draw_filter(m.group(2)),
                   min_discard=1, max_discard=int(m.group(1)),
                   draw_per_discard=int(m.group(3)))
    if (m := re.fullmatch(
        r'(?:然後)?(?:若希望(?:從自己的手牌選擇任意數量的卡丟棄|將自己的手牌任意丟棄)(?:然後)?)?'
        r'從(?:自己的)?牌庫抽卡直到自己的手牌滿(\d+)張為止',
        sentence,
    )):
        kw = {'may_discard_first': True} if '丟棄' in sentence else {}
        return _op('DRAW_UNTIL', count=int(m.group(1)), **kw)
    if re.fullmatch(r'若希望(?:從自己的手牌選擇任意數量的卡丟棄|將自己的手牌任意丟棄)', sentence):
        return _op('__MAY_DISCARD_FIRST__')
    if (m := re.fullmatch(r'(?:然後)?從自己的牌庫(?:選擇|抽出)(?:最多)?(\d+)張寶可夢卡\("?擁有規則的寶可夢"?除外\)在給對手看過後加入手牌(?:並重洗牌庫|並且重洗牌庫)?', sentence)):
        return _search('plain_pokemon', int(m.group(1)), reveal=True, shuffle=True)
    if (m := re.fullmatch(r'(?:然後)?從自己的牌庫(?:選擇|抽出)(?:最多)?(\d+)張\[?基礎\]?寶可夢卡\("?擁有規則的寶可夢"?除外\)(?:在給對手看過後)?放置於備戰區(?:並重洗牌庫|並且重洗牌庫)?', sentence)):
        return _search('plain_basic', int(m.group(1)), destination='bench', reveal=True, shuffle=True)
    if (m := re.fullmatch(r'(?:然後)?從自己的牌庫(?:選擇|抽出)(?:最多)?(\d+)張"?太晶"?的?寶可夢卡?在給對手看過後加入手牌(?:並重洗牌庫|並且重洗牌庫)?', sentence)):
        return _search('tera', int(m.group(1)), reveal=True, shuffle=True)
    if (m := re.fullmatch(r'(?:然後)?從自己的牌庫(?:選擇|抽出)(?:最多)?(\d+)張"?超級進化寶可夢\[ex\]"?卡?在給對手看過後加入手牌(?:並重洗牌庫|並且重洗牌庫)?', sentence)):
        return _search('mega_ex', int(m.group(1)), reveal=True, shuffle=True)
    if (m := re.fullmatch(r'(?:然後)?從自己的牌庫(?:選擇|抽出)(?:最多)?(\d+)張"?寶可夢\[ex\]"?卡?在給對手看過後加入手牌(?:並重洗牌庫|並且重洗牌庫)?', sentence)):
        return _search('ex', int(m.group(1)), reveal=True, shuffle=True)
    if (m := re.fullmatch(r'(?:然後)?從自己的牌庫(?:選擇|抽出)(?:最多)?(\d+)張寶可夢卡?在給對手看過後加入手牌(?:並重洗牌庫|並且重洗牌庫)?', sentence)):
        return _search('pokemon', int(m.group(1)), reveal=True, shuffle=True)
    if (m := re.fullmatch(r'(?:然後)?從自己的牌庫(?:選擇|抽出)(?:最多)?(\d+)張\[(\w+)\]寶可夢卡?在給對手看過後加入手牌(?:並重洗牌庫|並且重洗牌庫)?', sentence)):
        kind = {'太晶': 'tera'}.get(m.group(2), f'type:{_TYPE_ZH.get(m.group(2), m.group(2))}')
        return _search(kind, int(m.group(1)), reveal=True, shuffle=True)
    if (m := re.fullmatch(r'(?:然後)?從自己的牌庫(?:選擇|抽出)(?:最多)?(\d+)張寶可夢卡?(?:在給對手看過後)?放置於備戰區(?:並重洗牌庫|並且重洗牌庫)?', sentence)):
        return _search('pokemon', int(m.group(1)), destination='bench', shuffle=True, reveal=True)
    if (m := re.fullmatch(r'(?:然後)?從自己的牌庫選擇最多(\d+)張HP為"?(\d+)"?以下的\[基礎\]寶可夢卡放置於備戰區(?:並重洗牌庫|並且重洗牌庫)?', sentence)):
        return _op('SEARCH_DECK', filter=f'basic,hp_max:{m.group(2)}', count=int(m.group(1)),
                   destination='bench', optional=True, reveal=True, shuffle=True)
    if (m := re.fullmatch(r'(?:然後)?從自己的牌庫(?:選擇|抽出)(?:最多)?(\d+)張基本能量卡在給對手看過後加入手牌(?:並重洗牌庫|並且重洗牌庫)?', sentence)):
        return _search('basic_energy', int(m.group(1)), reveal=True, shuffle=True)
    if (m := re.fullmatch(r'(?:然後)?從自己的牌庫(?:選擇|抽出)(?:最多)?(\d+)張(支援者|物品|寶可夢道具|競技場|訓練家)卡在給對手看過後加入手牌(?:並重洗牌庫|並且重洗牌庫)?', sentence)):
        kind = {'支援者': 'supporter', '物品': 'item', '寶可夢道具': 'tool',
                '競技場': 'stadium', '訓練家': 'trainer'}[m.group(2)]
        return _search(kind, int(m.group(1)), reveal=True, shuffle=True)
    if re.fullmatch(r'(?:然後)?將對手的戰鬥寶可夢與備戰寶可夢互換', sentence):
        return _op('SWITCH_OPPONENT_ACTIVE')
    if re.fullmatch(r'(?:然後)?選擇(?:對手的1隻|1隻對手的|對手的)備戰寶可夢與戰鬥寶可夢互換', sentence):
        return _op('SWITCH_OPPONENT_ACTIVE')
    if re.fullmatch(r'(?:然後)?將自己的戰鬥寶可夢與備戰寶可夢互換', sentence):
        return _op('SWITCH_OWN_ACTIVE')
    if re.fullmatch(r'(?:然後)?從自己的牌庫選擇任意數量的各不同屬性的基本能量卡各1張在給對手看過後加入手牌(?:並重洗牌庫|並且重洗牌庫)?', sentence):
        return _op('SEARCH_DECK_MULTI',
                   parts=[{'filter': 'basic_energy', 'count': 8, 'different_types': True}],
                   destination='hand', reveal=True, shuffle=True)
    if (m := re.fullmatch(r'(?:然後)?從(?:自己的)?牌庫抽出(\d+)張卡?', sentence)):
        return _op('DRAW', count=int(m.group(1)))
    if (m := re.fullmatch(r'(?:然後)?將自己的手牌全部丟棄從(?:自己的)?牌庫抽出(\d+)張卡?', sentence)):
        return _op('DISCARD_HAND_DRAW', count=int(m.group(1)))
    if re.fullmatch(r'(?:然後)?將自己的手牌全部放回牌庫(?:並重洗)?', sentence):
        return _op('SHUFFLE')
    if re.fullmatch(r'雙方玩家各將自己的手牌全部翻回反面並重洗放回牌庫下方', sentence):
        return _op('BOTH_HAND_TO_BOTTOM')
    if (m := re.fullmatch(r'(?:然後)?從牌庫抽卡自己抽出(\d+)張卡?對手抽出(\d+)張卡?', sentence)):
        return _op('IONO_SHUFFLE_DRAW', own=int(m.group(1)), other=int(m.group(2)))
    if re.fullmatch(r'(?:然後)?各從牌庫抽出與自己剩餘獎賞卡的張數相同數量的卡', sentence):
        return _op('IONO_SHUFFLE_DRAW')
    if (m := re.fullmatch(r'(?:然後)?從自己的棄牌區選擇(?:最多)?(\d+)張"([^"]+)"在給對手看過後加入手牌', sentence)):
        return _op('RECOVER_DISCARD', filter=f'name_contains:{m.group(2)}',
                   count=int(m.group(1)), destination='hand', reveal=True)
    if (m := re.fullmatch(r'(?:然後)?從自己的棄牌區選擇(\d+)張基本能量卡附於備戰寶可夢身上', sentence)):
        return _op('ATTACH_ENERGY_FROM_DECK', zone='discard', filter='basic_energy',
                   count=int(m.group(1)), bench=True)
    if (m := re.fullmatch(r'(?:然後)?從自己的棄牌區選擇(\d+)張\[(\w+)\]寶可夢卡與\[基本(\w+)能量\]卡最多各(\d+)張在給對手看過後放回牌庫(?:並重洗)?', sentence)):
        t = _TYPE_ZH.get(m.group(2), m.group(2))
        e = _TYPE_ZH.get(m.group(3), m.group(3))
        return _seq(_op('RECOVER_DISCARD', filter=f'type:{t}', count=int(m.group(4)),
                        destination='deck', optional=True),
                    _op('RECOVER_DISCARD', filter=f'basic_energy:{e}', count=int(m.group(4)),
                        destination='deck', optional=True))
    if (m := re.fullmatch(r'(?:然後)?查看自己的牌庫上方(\d+)張卡從其中選擇(\d+)張卡?加入手牌', sentence)):
        return _op('LOOK_TOP', count=int(m.group(1)), take=int(m.group(2)), rest='bottom',
                   reveal=True)
    if (m := re.fullmatch(r'(?:然後)?從自己的牌庫上方抽出(\d+)張並查看將其中的(\d+)張任意卡加入手牌', sentence)):
        return _op('LOOK_TOP', count=int(m.group(1)), take=int(m.group(2)), rest='shuffle',
                   reveal=True)
    if (m := re.fullmatch(r'(?:然後)?從自己的牌庫選擇最多(\d+)張"?基本\[(\w+)\]能量"?卡附於自己的1隻寶可夢身上', sentence)):
        e = _TYPE_ZH.get(m.group(2), m.group(2))
        return _op('ATTACH_ENERGY_FROM_DECK', zone='deck', filter=f'basic_energy:{e}',
                   count=int(m.group(1)), together=True, optional=True)
    if (m := re.fullmatch(r'(?:然後)?選擇自己的場上寶可夢身上所附加的任意數量的\[(\w+)\]能量以任意方式改附於(?:自己的)?(.+?)身上', sentence)):
        e = _TYPE_ZH.get(m.group(1), m.group(1))
        return _op('MOVE_ENERGY', filter=f'type:{e}', count=0, any_amount=True)
    if (m := re.fullmatch(r'(?:然後)?將自己的(戰鬥|1隻|所有)寶可夢(?:各)?恢復"?(\d+)"?HP(?:並將特殊狀態全部恢復)?', sentence)):
        target = {'戰鬥': 'own_active', '1隻': 'own_any', '所有': 'own_board'}[m.group(1)]
        kw: Json = {'cure': True} if '特殊狀態' in sentence else {}
        return _op('HEAL', amount=int(m.group(2)), target=target, **kw)
    if (m := re.fullmatch(r'(?:然後)?在這個回合.*?造成的傷害"?\+(\d+)"?點', sentence)):
        kw = {}
        if '超級進化寶可夢[ex]' in sentence:
            kw['target_filter'] = 'mega_ex'
        elif '寶可夢[ex]' in sentence:
            kw['target_filter'] = 'ex'
        elif (tm := re.search(r'自己的\[(\w+)\]寶可夢', sentence)) and tm.group(1) in _TYPE_ZH:
            kw['target_filter'] = f'type:{_TYPE_ZH[tm.group(1)]}'
        return _op('TURN_DAMAGE_BOOST', amount=int(m.group(1)), **kw)
    if (m := re.fullmatch(r'(?:然後)?在下個對手的回合.*?受到對手的寶可夢招式的傷害"?-(\d+)"?點', sentence)):
        kw = {}
        if (tm := re.search(r'自己的\[(\w+)\]寶可夢', sentence)) and tm.group(1) in _TYPE_ZH:
            kw['element'] = _TYPE_ZH[tm.group(1)]
        return _op('NEXT_TURN_DAMAGE_REDUCTION', amount=int(m.group(1)), target='own_board', **kw)
    if (m := re.fullmatch(r'(?:然後)?將(自己|對手)的牌庫上方(\d+)張卡丟棄', sentence)):
        return _op('MILL', count=int(m.group(2)),
                   target='self' if m.group(1) == '自己' else 'opponent')
    if (m := re.fullmatch(r'(?:然後)?選擇(\d+)個對手的場上寶可夢身上附加的(特殊)?能量(?:卡)?將其丟棄', sentence)):
        return _op('DISCARD_OPP_ENERGY', count=int(m.group(1)),
                   filter='special_energy' if m.group(2) else 'energy', to='discard')
    if re.fullmatch(r'若使用了這張卡則自己的回合結束', sentence):
        return _op('END_TURN')
    if re.fullmatch(r'將剩餘卡放回牌庫(?:並重洗)?', sentence) or re.fullmatch(
            r'將剩餘卡全部翻回反面並重洗放回牌庫下方', sentence):
        return _op('__LOOK_REST__', rest='shuffle' if '放回牌庫' in sentence and '下方' not in sentence else 'bottom')
    return None


def _tool_template(sentence: str) -> Json | None:
    """Passive tool/template step from official zh-TW tool text."""
    sentence = sentence.replace(',', '')
    if (m := re.fullmatch(r'附有這張卡的寶可夢使用的招式對對手的戰鬥場的"?寶可夢\[ex\]"?造成的傷害"?\+(\d+)"?點', sentence)):
        return _op('DAMAGE_BOOST', amount=int(m.group(1)), target_filter='ex', scope='attached')
    if (m := re.fullmatch(r'附有這張卡的寶可夢使用的招式對對手的戰鬥場的\[(\w+)\]寶可夢造成的傷害"?\+(\d+)"?點', sentence)):
        return _op('DAMAGE_BOOST', amount=int(m.group(2)),
                   target_filter=f'type:{_TYPE_ZH.get(m.group(1), m.group(1))}',
                   scope='attached')
    if (m := re.fullmatch(r'附有這張卡的"([^"]+)"使用的招式對對手的戰鬥場的"?寶可夢\[ex\]"?造成的傷害"?\+(\d+)"?點', sentence)):
        return _op('DAMAGE_BOOST', amount=int(m.group(2)), scope='attached',
                   filter=f'name_contains:{m.group(1)}', target_filter='ex')
    if (m := re.fullmatch(r'附有這張卡的寶可夢\[撤退\]所需的能量減少(\d+)個', sentence)):
        return _op('RETREAT_COST', delta=-int(m.group(1)), scope='attached')
    if re.fullmatch(r'附有這張卡的\[2階進化\]寶可夢\[撤退\]所需的能量全部消除', sentence):
        return _op('RETREAT_COST', absolute=0, scope='attached', filter='stage2')
    if (m := re.fullmatch(r'附有這張卡的寶可夢最大HP"?\+?(\d+)"?(?:點)?', sentence)):
        return _op('MAX_HP', delta=int(m.group(1)), scope='attached')
    if (m := re.fullmatch(r'附有這張卡的"([^"]+)"受到對手的寶可夢招式的傷害而\[昏厥\]時被獲得的獎賞卡減少(\d+)張', sentence)):
        return _op('PRIZE_MOD', delta=-int(m.group(2)), filter=f'name_contains:{m.group(1)}')
    if (m := re.fullmatch(
        r'附有這張卡的(?:\[(\w+)\]寶可夢|寶可夢\("?超級進化寶可夢\[ex\]"?除外\)|"?超級進化寶可夢\[ex\]"?|"?寶可夢\[ex\]"?|寶可夢)'
        r'受到對手的(?:(\[\w+\])寶可夢|("?超級進化寶可夢\[ex\]"?)|("?寶可夢\[ex\]"?)|寶可夢)?招式的傷害"?-(\d+)"?點',
        sentence,
    )):
        kw: Json = {}
        if m.group(1) and m.group(1) in _TYPE_ZH:
            kw['filter'] = f'type:{_TYPE_ZH[m.group(1)]}'
        elif '超級進化寶可夢[ex]' in sentence and '除外' in sentence:
            kw['filter'] = '!mega_ex'
        if m.group(3):
            kw['attacker_filter'] = 'mega_ex'
        elif m.group(4):
            kw['attacker_filter'] = 'ex'
        return _op('DAMAGE_REDUCTION', amount=int(m.group(5)), scope='attached', **kw)
    if (m := re.fullmatch(
        r'當?附有這張卡的寶可夢(?:在戰鬥場上)?受到對手的寶可夢招式的傷害而\[昏厥\]時'
        r'從自己的牌庫(?:任意)?選擇(?:最多)?(\d+)張'
        r'("?超級進化寶可夢\[ex\]"?|"?寶可夢\[ex\]"?|寶可夢|訓練家|基本能量)?卡?'
        r'(?:在給對手看過後)?加入手牌(?:並重洗牌庫|並且重洗牌庫)?',
        sentence,
    )):
        kw = {}
        raw_kind = (m.group(2) or '').replace('"', '')
        if raw_kind == '超級進化寶可夢[ex]':
            kw['filter'] = 'mega_ex'
        elif raw_kind == '寶可夢[ex]':
            kw['filter'] = 'ex'
        elif raw_kind == '寶可夢':
            kw['filter'] = 'pokemon'
        elif raw_kind == '訓練家':
            kw['filter'] = 'trainer'
        elif raw_kind == '基本能量':
            kw['filter'] = 'basic_energy'
        return _op('ON_KO_SEARCH', count=int(m.group(1)), **kw)
    return None


def _merge_trainer_ops(ops: list[Json]) -> list[Json]:
    merged: list[Json] = []
    for op in ops:
        if op.get('op') == '__LOOK_REST__' and merged and merged[-1].get('op') == 'LOOK_TOP':
            merged[-1]['rest'] = op.get('rest')
            continue
        merged.append(op)
    out: list[Json] = []
    for op in merged:
        if not out:
            out.append(op)
            continue
        prev = out[-1]
        if prev.get('op') == '__MAY_DISCARD_FIRST__' and op.get('op') == 'DRAW_UNTIL':
            merged_op = dict(op)
            merged_op['may_discard_first'] = True
            out[-1] = merged_op
            continue
        if prev.get('op') == 'SHUFFLE' and op.get('op') in ('DRAW', 'DRAW_UNTIL'):
            prev['op'] = 'SHUFFLE_DRAW'
            prev['count'] = op.get('count', prev.get('count'))
            prev.pop('steps', None)
            continue
        if prev.get('op') == 'BOTH_HAND_TO_BOTTOM' and op.get('op') == 'IONO_SHUFFLE_DRAW':
            out[-1] = op
            continue
        if prev.get('op') == 'SHUFFLE' and op.get('op') == 'SHUFFLE_DRAW':
            out[-1] = op
            continue
        out.append(op)
    return [o for o in out if not str(o.get('op', '')).startswith('__') and o.get('op') != 'BOTH_HAND_TO_BOTTOM']


def _apply_trainer_guards(ops: list[Json], guards: list[Json]) -> list[Json]:
    if not ops or not guards:
        return ops
    # Wrap with discard_cost first so precondition guards sit on the outer step.
    discard_guards = [g for g in guards if g.get('guard') == 'discard_cost']
    other_guards = [g for g in guards if g.get('guard') != 'discard_cost']
    result = list(ops)
    for g in discard_guards:
        main = _single_or_sequence(result)
        result = [_op('DISCARD_COST_THEN_SEARCH',
                      count=int(g['discard_count']), filter='any', then=main)]
    if other_guards:
        step = dict(result[0])
        for g in other_guards:
            kind = g.get('guard')
            if kind == 'behind':
                step['behind'] = True
            elif kind == 'own_ko_last_turn':
                step['guard'] = 'own_ko_last_turn'
            elif kind == 'only_card_in_hand':
                when = dict(step.get('when') or {})
                when['only_card_in_hand'] = True
                step['when'] = when
            elif kind == 'board_name_contains':
                when = dict(step.get('when') or {})
                when['board_name_contains'] = g['board_name']
                step['when'] = when
            elif kind == 'board_type':
                when = dict(step.get('when') or {})
                when['board_type'] = g['board_type']
                step['when'] = when
        result[0] = step
    return result


# --------------------------------------------------------------------------
# Ability / attack template compilers (strict: unmatched non-empty clause is
# always reported, never silently dropped).
# --------------------------------------------------------------------------

FAMILY_ALIASES: dict[str, tuple[str, ...]] = {
    'okunote': ('okunote', '殺手鐧', '殺手鐧捕捉', 'おくのて', 'おくのてキャッチ'),
    'fan_call': ('fan_call', '風扇呼喚', '粉絲呼喚', 'Fan Call', 'ファンコール'),
    'dominate_chain': ('dominate_chain', '支配鎖鏈', 'Subjugating Chains',
                       'しはいのくさり', 'ドミネートチェイン'),
    'reversal': ('reversal', '扭轉乾坤', 'Flip the Script', 'さかてにとる'),
    'mach_search': ('mach_search', '音速搜索', '音速搜尋', 'マッハサーチ', 'quick_search'),
    'run_errand': ('run_errand', '使者衝刺', '跑腿衝刺', 'おつかいダッシュ', 'Run Errand'),
}


def _family_canonical(value: str) -> str:
    v = normalized(value)
    if not v:
        return ''
    for canon, aliases in FAMILY_ALIASES.items():
        if v in {normalized(a) for a in aliases}:
            return canon
    return v


def _extract_energy(text: str) -> str | None:
    m = re.search(r'【([^】】]{1,2})】能量', text)
    if not m:
        return None
    token = m.group(1).strip()
    try:
        return normalize_energy_type(_TYPE_ZH.get(token, token))
    except ValueError:
        return None


_PASSIVE_ABILITY_OPS = frozenset({
    'MAX_HP', 'RETREAT_COST', 'DAMAGE_BOOST', 'DAMAGE_REDUCTION',
    'ATTACK_COST_REDUCTION', 'ATTACK_COST_INCREASE', 'SURVIVE_FULL_HP',
    'PROTECT_BENCH', 'SELF_BENCH_SAFE', 'PREVENT_EX_DAMAGE', 'FREE_BASIC_RETREAT',
    'PRIZE_COST_REDUCTION', 'PRIZE_MOD', 'TOOL_JAM', 'BENCH_LIMIT',
    'ITEM_LOCK_PASSIVE', 'SUPPORTER_LOCK_PASSIVE', 'STADIUM_LOCK_PASSIVE',
    'CONDITION_IMMUNITY', 'EFFECT_IMMUNITY_AURA', 'POISON_COUNTERS',
    'ON_DAMAGED_COUNTERS', 'ON_DAMAGED_DRAW', 'ON_KO_SEARCH', 'ON_KO_MOVE_ENERGY',
    'END_OF_TURN_ATTACH_ENERGY', 'WEAKNESS_OVERRIDE', 'ATTACK_GUARD',
    'CHECKUP_COUNTERS', 'PIERCE_EFFECTS',
})


def _strip_prefix_possessive(raw: str) -> str:
    s = raw.strip()
    if s.endswith('的'):
        s = s[:-1]
    return s


def _attach_target_kwargs(self_only: bool, bench_only: bool, pref: str | None,
                          ttype_zh: str | None, one_mon: bool) -> Json:
    kw: Json = {}
    if self_only:
        kw['self_only'] = True
    elif bench_only:
        kw['bench'] = True
    else:
        kw['any_board'] = True
    if pref:
        kw['target_filter'] = f'prefix:{_strip_prefix_possessive(pref)}'
    if ttype_zh and ttype_zh in _TYPE_ZH:
        kw['target_type'] = _TYPE_ZH[ttype_zh]
    if one_mon:
        kw['together'] = True
    return kw


_QUOTE_CAP = r'[「『"“【]([^」』"”】]+)[」』"”】]'
_ONCE_FAMILY_RE_1 = re.compile(
    rf'若(?:已經|已)(?:使出|使用)了(?:名稱中有?{_QUOTE_CAP}的|其他的?{_QUOTE_CAP}|{_QUOTE_CAP})'
)
_ONCE_FAMILY_RE_2 = re.compile(
    rf'在使用了(?:名稱中有?{_QUOTE_CAP}的特性|其他的?{_QUOTE_CAP}|{_QUOTE_CAP})的回合'
)
_ONCE_FAMILY_RE_3 = re.compile(
    r'(?:這個特性在自己的回合中?只可使用1次|在自己的回合中?,?這個特性只可使用1次'
    r'|(?:無論有多少隻|就算有複數隻|即使有複數隻)[^。]*?只可使用1次)'
)
_ABILITY_META_CLAUSE_RE = re.compile(
    r'^(?:'
    r'(?:然後,?)?(?:並且)?重洗(?:自己的)?牌庫'
    r'|(?:無論有多少隻擁有這個特性的寶可夢|就算有複數隻[^。]*?|即使有複數隻[^。]*?),?(?:這個效果也)?不會重複'
    r'|(?:在這個回合,?)?(?:若)?(?:已經|已)(?:使出|使用)了.+?(?:則)?這個特性無法使用'
    r'|在使用了.+?的回合,?這個特性無法使用'
    r'|這個特性在自己的回合中?只可使用1次'
    r'|在自己的回合中?,?這個特性只可使用1次'
    r'|(?:無論有多少隻|就算有複數隻|即使有複數隻)[^。]*?只可使用1次'
    r'|(?:(?:若這隻寶可夢(?:在戰鬥場上?|在備戰區|身上附有【.】能量卡?)'
    r'|在自己的最初回合(?:時)?'
    r'|若自己的場上有[「『"“【]太晶[」』"”】]寶可夢'
    r'|在上個對手的回合(?:,?(?:若)?自己的寶可夢【昏厥】了?)?'
    r'|在自己的回合時?'
    r'|(?:當)?從手牌(?:將這張卡|使出這張卡)(?:放置[於到]備戰區|並完成進化)時'
    r'|從備戰區將這隻寶可夢放置於戰鬥場時'
    r')[,，]?(?:且)?(?:則)?)+?(?:可不限次數使用|可使用1次)'
    r')$'
)


def _ability_from_text(key: str, index: int, label: str, text: str) -> tuple[Json | None, list[Json]]:
    norm = _normalize_card_text(text)
    if not norm:
        return None, []
    clauses, sources = _split_card_clauses(norm)
    unsupported: list[Json] = []
    trigger: str | None = None
    optional = False
    unlimited = False
    active_only = False
    stackable = True
    once: str | None = None
    once_family: str | None = None
    when: Json | None = None
    effect_ops: list[Json] = []

    for clause in clauses:
        if re.search(r'從手牌(?:將這張卡|使出這張卡)放置(?:於|到)備戰區時|從手牌使出這張卡並完成進化時', clause):
            if '完成進化時' in clause:
                trigger = 'evolve'
            else:
                trigger = 'bench'
        elif re.search(r'從備戰區將這隻寶可夢放置於戰鬥場時', clause):
            trigger = 'promote'
        if '可不限次數使用' in clause:
            unlimited = True
        elif '可使用1次' in clause or '若希望' in clause:
            optional = True
        if '不會重複' in clause:
            stackable = False
        if re.search(r'若這隻寶可夢在戰鬥場', clause):
            active_only = True
        if (m := _ONCE_FAMILY_RE_1.search(clause)):
            fam = m.group(1) or m.group(2) or m.group(3)
            if fam:
                once_family = _family_canonical(fam)
        elif (m := _ONCE_FAMILY_RE_2.search(clause)):
            fam = m.group(1) or m.group(2) or m.group(3)
            if fam:
                once_family = _family_canonical(fam)
        elif _ONCE_FAMILY_RE_3.search(clause):
            if not once_family:
                once_family = _family_canonical(label)
        if (em := re.search(r'若這隻寶可夢身上附有【(.)】能量卡?', clause)):
            when = {'attached_energy': _TYPE_ZH.get(em.group(1), 'Darkness')}
        elif '在上個對手的回合' in clause or '若自己的寶可夢【昏厥】' in clause:
            when = {'own_ko_last_turn': True}
        elif '在自己的最初回合' in clause:
            when = {'first_turn': True}
        elif re.search(r'若自己的場上有[「『"“【]太晶[」』"”】]寶可夢', clause):
            when = {'tera_in_play': True}
        elif re.search(r'若這隻寶可夢在備戰區', clause):
            when = {'bench_only': True}

    pending_self_ko = False
    pending_discard_self_energy: tuple[int, str] | None = None
    pending_discard_hand: tuple[int, str] | None = None
    pending_mill_bottom: int | None = None

    for clause in clauses:
        matched = False
        # Exact high-priority effects (order matters; most specific first)
        if (m := re.search(r'對手的場上的所有【(.)】寶可夢的弱點全部改[為爲]【(.)】屬性', clause)):
            t1 = _TYPE_ZH.get(m.group(1), m.group(1))
            t2 = _TYPE_ZH.get(m.group(2), m.group(2))
            effect_ops.append(_op('WEAKNESS_OVERRIDE', target_type=t1, new_weakness=t2,
                                  multiplier=2, scope='opponent_board'))
            matched = True
        elif (m := re.search(r'只有在自己的場上的「(.+?)寶可夢」數量[為爲](\d+)隻以上時,這隻寶可夢才可使用招式', clause)):
            pref = _strip_prefix_possessive(m.group(1))
            effect_ops.append(_op('ATTACK_GUARD', min_board_match=int(m.group(2)),
                                  filter=f'prefix:{pref}', scope='own_board'))
            matched = True
        elif re.search(r'若對手的場上沒有「寶可夢【ex】(?:[・.]【V】)?」,則這隻寶可夢無法使用招式', clause):
            effect_ops.append(_op('ATTACK_GUARD', min_board_match=1, filter='ex', scope='opponent_board'))
            matched = True
        elif (m := re.search(
            r'從自己的牌庫選擇(最多)?(\d+)張「?(?:基本【(.)】能量|【(.)】能量|基本能量)」?卡,?'
            r'(?:以任意方式)?附於(?:(這隻)寶可夢|(?:自己的)?(備戰區的)?(?:(1隻))?'
            r'(?:「(.+?)寶可夢」|【(.)】寶可夢|寶可夢))身上',
            clause,
        )):
            elem_zh = m.group(3) or m.group(4)
            elem = _TYPE_ZH.get(elem_zh) if elem_zh else None
            filt = f'basic_energy:{elem}' if elem else 'basic_energy'
            kw = _attach_target_kwargs(bool(m.group(5)), bool(m.group(6)), m.group(8), m.group(9), bool(m.group(7)))
            effect_ops.append(_op('ATTACH_ENERGY_FROM_DECK', zone='deck', filter=filt,
                                  count=int(m.group(2)), **kw))
            matched = True
        elif (m := re.search(
            r'從自己的手牌選擇(最多)?(\d+)張「?(?:基本【(.)】能量|【(.)】能量|基本能量)」?卡,?'
            r'(?:以任意方式)?附於(?:(這隻)寶可夢|(?:自己的)?(備戰區的)?(?:(1隻))?'
            r'(?:「(.+?)寶可夢」|【(.)】寶可夢|寶可夢))身上',
            clause,
        )):
            elem_zh = m.group(3) or m.group(4)
            elem = _TYPE_ZH.get(elem_zh) if elem_zh else None
            filt = f'basic_energy:{elem}' if elem else 'basic_energy'
            kw = _attach_target_kwargs(bool(m.group(5)), bool(m.group(6)), m.group(8), m.group(9), bool(m.group(7)))
            if unlimited and not m.group(1):
                kw['required'] = True
            if hm := re.search(r'恢復「(\d+)」HP', clause):
                kw['heal_target'] = int(hm.group(1))
            attach_op = _op('ATTACH_ENERGY_FROM_DECK', zone='hand', filter=filt,
                            count=int(m.group(2)), **kw)
            if dm := re.search(r'從自己的牌庫抽出(\d+)張卡', clause):
                effect_ops.append(_seq(attach_op, _op('DRAW', count=int(dm.group(1)))))
            else:
                effect_ops.append(attach_op)
            matched = True
        elif (m := re.search(
            r'從自己的棄牌區選擇(最多)?(\d+)張「?(?:基本【(.)】能量|【(.)】能量|基本能量|能量)」?卡?,?'
            r'(?:以任意方式)?附於(?:(這隻)寶可夢|(?:自己的)?(備戰區的)?(?:(1隻))?'
            r'(?:「(.+?)寶可夢」|【(.)】寶可夢|寶可夢))身上',
            clause,
        )):
            elem_zh = m.group(3) or m.group(4)
            elem = _TYPE_ZH.get(elem_zh) if elem_zh else None
            filt = f'basic_energy:{elem}' if elem else 'basic_energy'
            kw = _attach_target_kwargs(bool(m.group(5)), bool(m.group(6)), m.group(8), m.group(9), bool(m.group(7)))
            if unlimited and not m.group(1):
                kw['required'] = True
            if cm := re.search(r'放置(\d+)個傷害指示物', clause):
                kw['damage_counters_on_target'] = int(cm.group(1))
                if '昏厥' in clause:
                    kw['prevent_ko_target'] = True
            effect_ops.append(_op('ATTACH_ENERGY_FROM_DECK', zone='discard', filter=filt,
                                  count=int(m.group(2)), **kw))
            matched = True
        elif effect_ops and effect_ops[-1].get('op') == 'ATTACH_ENERGY_FROM_DECK' and (
                cm := re.search(r'在附上那張卡的寶可夢身上放置(\d+)個傷害指示物', clause)):
            effect_ops[-1]['damage_counters_on_target'] = int(cm.group(1))
            matched = True
        elif effect_ops and effect_ops[-1].get('op') == 'ATTACH_ENERGY_FROM_DECK' and re.fullmatch(
                r'\([^)]*無法對會【昏厥】的寶可夢使用[。.]?\)', clause):
            effect_ops[-1]['prevent_ko_target'] = True
            matched = True
        elif (m := re.search(
            r'若將(\d+)個這隻寶可夢身上附加的「?(?:基本【(.)】能量|【(.)】能量|基本能量|能量)」?卡?丟棄',
            clause,
        )):
            elem_zh = m.group(2) or m.group(3)
            elem = _TYPE_ZH.get(elem_zh) if elem_zh else None
            filt = f'basic_energy:{elem}' if elem else ('basic_energy' if '基本' in m.group(0) else 'energy')
            then_op: Json | None = None
            if dm := re.search(r'抽卡直到自己的手牌滿(\d+)張為止', clause):
                then_op = _op('DRAW_UNTIL', count=int(dm.group(1)))
            elif dm := re.search(r'從自己的牌庫抽出(\d+)張卡', clause):
                then_op = _op('DRAW', count=int(dm.group(1)))
            if then_op is not None:
                effect_ops.append(_op('DISCARD_SELF_ENERGY', count=int(m.group(1)),
                                      filter=filt, then=then_op))
            else:
                pending_discard_self_energy = (int(m.group(1)), filt)
            matched = True
        elif (m := re.search(
            r'從自己的手牌將(\d+)張「?(?:基本【(.)】能量|【(.)】能量|基本能量|能量)」?卡丟棄',
            clause,
        )):
            elem_zh = m.group(2) or m.group(3)
            elem = _TYPE_ZH.get(elem_zh) if elem_zh else None
            filt = f'basic_energy:{elem}' if elem else ('basic_energy' if '基本' in m.group(0) else 'energy')
            if (cm := re.search(r'在對手的(\d+)隻寶可夢身上(?:各)?放置(\d+)個傷害指示物', clause)):
                effect_ops.append(_op('DISCARD_COST_THEN_SEARCH', count=int(m.group(1)), filter=filt,
                                      then=_op('PLACE_COUNTERS', count=int(cm.group(2)),
                                               targets=int(cm.group(1)), target='opponent_any')))
            elif (dm := re.search(r'從自己的牌庫抽出(\d+)張卡', clause)):
                effect_ops.append(_op('DISCARD_DRAW', filter=filt,
                                      discard_count=int(m.group(1)), count=int(dm.group(1))))
            else:
                pending_discard_hand = (int(m.group(1)), filt)
            matched = True
        elif (m := re.search(
            r'若將自己的(\d+)張(?:手牌|「?(?:基本【(.)】能量|能量)」?卡)丟棄',
            clause,
        )):
            elem_zh = m.group(2)
            filt = f'basic_energy:{_TYPE_ZH[elem_zh]}' if elem_zh in _TYPE_ZH else (
                'energy' if '能量' in m.group(0) else 'any')
            if (dm := re.search(r'從自己的牌庫抽出(\d+)張卡', clause)):
                effect_ops.append(_op('DISCARD_DRAW', filter=filt,
                                      discard_count=int(m.group(1)), count=int(dm.group(1))))
            else:
                pending_discard_hand = (int(m.group(1)), filt)
            matched = True
        elif re.search(r'查看對手的手牌,從其中選擇任意數量的【基礎】寶可夢卡,放置於對手的備戰區', clause):
            effect_ops.append(_op('BENCH_FROM_OPP_HAND', filter='basic'))
            matched = True
        elif (m := re.search(
            r'每次寶可夢檢查時,在雙方的擁有特性的所有寶可夢(?:\(「([^」]+)」除外\))?身上各放置(\d+)個傷害指示物',
            clause,
        )):
            kw = {'exclude_name': m.group(1)} if m.group(1) else {}
            effect_ops.append(_op('CHECKUP_COUNTERS', count=int(m.group(2)),
                                  scope='both_board', requires_ability=True, **kw))
            matched = True
        elif (m := re.search(
            r'每次寶可夢檢查時,在對手的所有【基礎】寶可夢身上各放置(\d+)個傷害指示物',
            clause,
        )):
            effect_ops.append(_op('CHECKUP_COUNTERS', count=int(m.group(1)),
                                  scope='opponent_board', filter='basic',
                                  while_active='戰鬥場上' in clause))
            matched = True
        elif (m := re.search(
            r'只要這隻寶可夢在場上,自己的「(.+?)寶可夢」(?:[^。.]{0,20})使用的招式,'
            r'對對手的戰鬥寶可夢造成的傷害「\+(\d+)」點',
            clause,
        )):
            pref = _strip_prefix_possessive(m.group(1))
            kw = {'stackable': False} if not stackable else {}
            effect_ops.append(_op('DAMAGE_BOOST', amount=int(m.group(2)),
                                  scope='own_board', filter=f'prefix:{pref}', **kw))
            matched = True
        elif (m := re.search(
            r'只要這隻寶可夢在場上,自己的場上所有【基礎】寶可夢的「(.+?)寶可夢」,?'
            r'不會受到對手的寶可夢使用招式的效果的影響',
            clause,
        )):
            pref = _strip_prefix_possessive(m.group(1))
            effect_ops.append(_op('EFFECT_IMMUNITY_AURA', scope='own_board',
                                  filter=f'basic,prefix:{pref}'))
            matched = True
        elif re.search(r'只要這隻寶可夢在備戰區,不會受到對手的寶可夢招式的傷害', clause):
            effect_ops.append(_op('SELF_BENCH_SAFE'))
            matched = True
        elif (m := re.search(r'只要這隻寶可夢在戰鬥場上,對手的戰鬥寶可夢使用的招式的傷害「-(\d+)」點', clause)):
            effect_ops.append(_op('DAMAGE_REDUCTION', amount=int(m.group(1)),
                                  scope='attached', while_active=True))
            matched = True
        elif (m := re.search(r'只要這隻寶可夢在場上,對手的戰鬥寶可夢【撤退】所需的能量增加(\d+)個', clause)):
            effect_ops.append(_op('RETREAT_COST', delta=int(m.group(1)), scope='opponent_active'))
            matched = True
        elif re.search(r'這隻寶可夢使用招式的傷害,不計算對手的戰鬥寶可夢身上的附加效果', clause):
            effect_ops.append(_op('PIERCE_EFFECTS'))
            matched = True
        elif (m := re.search(r'將自己的牌庫下方(\d+)張卡丟棄.*將這隻寶可夢放回牌庫上方', clause)):
            effect_ops.append(_op('SELF_TO_TOP_DECK', mill_bottom=int(m.group(1))))
            matched = True
        elif (m := re.search(r'將自己的牌庫下方(\d+)張卡丟棄', clause)):
            pending_mill_bottom = int(m.group(1))
            matched = True
        elif pending_mill_bottom is not None and re.search(r'將這隻寶可夢放回牌庫上方', clause):
            effect_ops.append(_op('SELF_TO_TOP_DECK', mill_bottom=pending_mill_bottom))
            pending_mill_bottom = None
            matched = True
        elif re.search(r'選擇1隻對手的備戰寶可夢.*與戰鬥寶可夢互換', clause):
            effect_ops.append(_op('SWITCH_OPPONENT_ACTIVE'))
            matched = True
        elif re.search(r'將自己的戰鬥寶可夢與備戰寶可夢互換', clause):
            effect_ops.append(_op('SWITCH_OWN_ACTIVE'))
            matched = True
        elif (m := re.search(r'從自己的牌庫選擇1張支援者卡,?在給對手看過後加入手牌', clause)):
            effect_ops.append(_search('supporter', count=1, reveal=True, shuffle=True))
            matched = True
        elif (m := re.search(r'從自己的牌庫任意選擇(?:最多)?(\d+)張卡加入手牌', clause)):
            effect_ops.append(_search('any', count=int(m.group(1)), destination='hand',
                                      optional='最多' in clause, shuffle=True))
            matched = True
        elif (m := re.search(r'選擇最多(\d+)個自己的1隻場上寶可夢身上放置的傷害指示物,?改放於對手的1隻場上寶可夢身上', clause)):
            effect_ops.append(_op('MOVE_COUNTERS', limit=int(m.group(1)) if m else 3,
                                  from_scope='own_board', to_scope='opponent_any'))
            matched = True
        elif re.search(r'將這隻寶可夢【昏厥】', clause):
            if (m := re.search(r'在對手的1隻寶可夢身上放置(\d+)個傷害指示物', clause)):
                effect_ops.append(_op('SELF_KO_PLACE_COUNTERS', count=int(m.group(1)),
                                      target='opponent_any'))
            else:
                pending_self_ko = True
            matched = True
        elif (m := re.search(r'在對手的(\d+)隻寶可夢身上(?:各)?放置(\d+)個傷害指示物', clause)):
            if pending_self_ko and int(m.group(1)) == 1:
                effect_ops.append(_op('SELF_KO_PLACE_COUNTERS', count=int(m.group(2)),
                                      target='opponent_any'))
                pending_self_ko = False
            else:
                place_op = _op('PLACE_COUNTERS', count=int(m.group(2)),
                               targets=int(m.group(1)), target='opponent_any')
                if pending_discard_hand is not None:
                    cnt, filt = pending_discard_hand
                    effect_ops.append(_op('DISCARD_COST_THEN_SEARCH', count=cnt, filter=filt,
                                          then=place_op))
                    pending_discard_hand = None
                else:
                    effect_ops.append(place_op)
            matched = True
        elif re.search(r'自己的所有備戰寶可夢（「擁有規則的寶可夢」除外）', clause) or \
                re.search(r'自己的所有備戰寶可夢\(「擁有規則的寶可夢」除外\)', clause):
            effect_ops.append(_op('PROTECT_BENCH', scope='no_rule'))
            matched = True
        elif re.search(r'自己的所有備戰寶可夢', clause) and '不會受到' in clause:
            effect_ops.append(_op('PROTECT_BENCH', scope='all'))
            matched = True
        elif re.search(r'不會受到對手的【基礎】寶可夢的「寶可夢【ex】」招式的傷害', clause):
            effect_ops.append(_op('PREVENT_EX_DAMAGE', stage='Basic'))
            matched = True
        elif re.search(r'不會受到對手的「寶可夢【ex】」招式的傷害', clause):
            effect_ops.append(_op('PREVENT_EX_DAMAGE', stage='all'))
            matched = True
        elif re.search(r'【撤退】所需的能量全部消除', clause):
            effect_ops.append(_op('FREE_BASIC_RETREAT'))
            matched = True
        elif (m := re.search(r'從自己的牌庫選擇(?:最多)?(\d+)張「(.+?)寶可夢」,?在給對手看過後加入手牌', clause)):
            pref = _strip_prefix_possessive(m.group(2))
            effect_ops.append(_search(f'pokemon,prefix:{pref}', count=int(m.group(1)),
                                      reveal=True, shuffle=True))
            matched = True
        elif (m := re.search(r'從自己的牌庫選擇(?:最多)?(\d+)張「([^」]+)」,?在給對手看過後加入手牌', clause)):
            effect_ops.append(_search(f'name_contains:{m.group(2)}', count=int(m.group(1)),
                                      reveal=True, shuffle=True))
            matched = True
        elif (m := re.search(r'從自己的棄牌區選擇最多(\d+)張「([^」]+)」,?在給對手看過後加入手牌', clause)):
            effect_ops.append(_op('RECOVER_DISCARD', filter=f'name_contains:{m.group(2)}',
                                  count=int(m.group(1)), destination='hand', optional=True))
            matched = True
        elif (m := re.search(r'查看自己的牌庫上方(\d+)張卡(?:,)?(?:從其中)?選擇(?:其中)?(\d+)張(?:卡)?(?:,?在給對手看過後)?加入手牌', clause)):
            effect_ops.append(_op('LOOK_TOP', count=int(m.group(1)), take=int(m.group(2)),
                                  reveal=True, rest='bottom'))
            matched = True
        elif (m := re.search(r'查看自己的牌庫上方(\d+)張卡', clause)):
            effect_ops.append(_op('LOOK_TOP', count=int(m.group(1)), take=1, rest='shuffle',
                                  reveal=True))
            matched = True
        elif effect_ops and effect_ops[-1].get('op') == 'LOOK_TOP' and re.fullmatch(
                r'將剩餘卡(?:全部翻回反面並重洗)?放回牌庫(?:並重洗|下方)', clause):
            effect_ops[-1]['rest'] = 'bottom' if '下方' in clause else 'shuffle'
            matched = True
        elif (m := re.search(r'從自己的牌庫選擇最多(\d+)張(?:訓練家卡|寶可夢卡|基本能量卡)', clause)):
            kind = 'trainer' if '訓練家' in clause else 'pokemon' if '寶可夢' in clause else 'basic_energy'
            effect_ops.append(_search(kind, int(m.group(1)), optional=True, reveal=True, shuffle=True))
            matched = True
        elif (m := re.search(r'從自己的牌庫選擇(\d+)張寶可夢卡,?在給對手看過後加入手牌', clause)):
            effect_ops.append(_search('pokemon', int(m.group(1)), reveal=True, shuffle=True))
            matched = True
        elif (m := re.search(r'(?:從自己的牌庫|從牌庫)?抽卡直到自己的手牌滿(\d+)張為止', clause)):
            draw_op = _op('DRAW_UNTIL', count=int(m.group(1)))
            if pending_discard_self_energy is not None:
                cnt, filt = pending_discard_self_energy
                effect_ops.append(_op('DISCARD_SELF_ENERGY', count=cnt, filter=filt, then=draw_op))
                pending_discard_self_energy = None
            elif pending_discard_hand is not None:
                cnt, filt = pending_discard_hand
                effect_ops.append(_op('DISCARD_COST_THEN_SEARCH', count=cnt, filter=filt, then=draw_op))
                pending_discard_hand = None
            else:
                effect_ops.append(draw_op)
            matched = True
        elif (m := re.search(r'從(?:自己的)?牌庫(?:抽出|選擇)(\d+)張卡', clause)):
            draw_cnt = int(m.group(1))
            if pending_discard_self_energy is not None:
                cnt, filt = pending_discard_self_energy
                effect_ops.append(_op('DISCARD_SELF_ENERGY', count=cnt, filter=filt,
                                      then=_op('DRAW', count=draw_cnt)))
                pending_discard_self_energy = None
            elif pending_discard_hand is not None:
                cnt, filt = pending_discard_hand
                effect_ops.append(_op('DISCARD_DRAW', filter=filt, discard_count=cnt, count=draw_cnt))
                pending_discard_hand = None
            else:
                effect_ops.append(_op('DRAW', count=draw_cnt))
            matched = True
        elif (m := re.search(r'將自己的所有寶可夢各恢復「(\d+)」HP', clause)):
            effect_ops.append(_op('HEAL', amount=int(m.group(1)), target='own_all'))
            matched = True
        elif (m := re.search(r'將自己的戰鬥寶可夢恢復「(\d+)」HP', clause)):
            effect_ops.append(_op('HEAL_SELF', amount=int(m.group(1))))
            matched = True
        elif (m := re.search(r'恢復「(\d+)」HP', clause)):
            effect_ops.append(_op('HEAL', amount=int(m.group(1))))
            matched = True
        elif (m := re.search(r'這隻寶可夢受到招式的傷害「-(\d+)」點', clause)):
            effect_ops.append(_op('DAMAGE_REDUCTION', amount=int(m.group(1)), scope='attached'))
            matched = True
        elif (m := re.search(r'最大HP(?:各)?「\+(\d+)」', clause)):
            kw = {}
            if dm := re.search(r'造成的傷害「\+(\d+)」點', clause):
                kw['damage_boost'] = int(dm.group(1))
            effect_ops.append(_op('MAX_HP', delta=int(m.group(1)), **kw))
            matched = True
        elif (m := re.search(r'造成的傷害「\+(\d+)」點', clause)):
            effect_ops.append(_op('DAMAGE_BOOST', amount=int(m.group(1))))
            matched = True
        elif re.search(r'對手無法從手牌使出物品卡', clause):
            effect_ops.append(_op('ITEM_LOCK_PASSIVE', while_active=True))
            matched = True
        elif re.search(r'對手無法從手牌使出支援者卡', clause):
            effect_ops.append(_op('SUPPORTER_LOCK_PASSIVE', while_active=True))
            matched = True
        elif re.search(r'對手無法從手牌使出競技場卡', clause):
            effect_ops.append(_op('STADIUM_LOCK_PASSIVE', while_active=True))
            matched = True
        elif (m := re.search(r'不會【(中毒|灼傷|燒傷|睡眠|麻痺|混亂)】', clause)):
            effect_ops.append(_op('CONDITION_IMMUNITY', condition=_STATUS_ZH[m.group(1)]))
            matched = True
        elif re.search(r'不受特殊狀態|不會陷入特殊狀態', clause):
            effect_ops.append(_op('CONDITION_IMMUNITY'))
            matched = True
        elif _ABILITY_META_CLAUSE_RE.fullmatch(clause) or clause in {
                '若使用了這張卡則自己的回合結束', '這張卡只可依據', ''}:
            matched = True
        if not matched:
            unsupported.append(_clause('ability', index, label, clause, 'no_template'))

    if pending_mill_bottom is not None:
        effect_ops.append(_op('MILL', count=pending_mill_bottom, target='self'))

    if not effect_ops and not unsupported:
        return None, []
    if not effect_ops:
        # All clauses unresolved: represent as explicit UNSUPPORTED, no silent {}.
        return _op('UNSUPPORTED', clause=(text or ''), reason='no_template',
                   source='ability', index=index), unsupported

    step: Json = effect_ops[0] if len(effect_ops) == 1 else _seq(*effect_ops)
    is_passive = step.get('op') in _PASSIVE_ABILITY_OPS or (
        step.get('op') == 'SEQUENCE'
        and bool(step.get('steps'))
        and all(isinstance(s, dict) and s.get('op') in _PASSIVE_ABILITY_OPS
                for s in step['steps'])
    )
    if not stackable:
        if step.get('op') in _PASSIVE_ABILITY_OPS:
            step['stackable'] = False
        elif step.get('op') == 'SEQUENCE':
            for sub in step.get('steps') or []:
                if isinstance(sub, dict) and sub.get('op') in _PASSIVE_ABILITY_OPS:
                    sub['stackable'] = False
    if trigger and not is_passive:
        step['trigger'] = trigger
    if unlimited and not is_passive:
        step['unlimited'] = True
    elif optional and not is_passive:
        step['optional'] = True
    if active_only and not is_passive:
        step['active_only'] = True
    if once_family and not is_passive:
        step['once_family'] = once_family
    elif once and not is_passive:
        step['once'] = once
    if when:
        step['when'] = when
    step.setdefault('support', 'full' if not unsupported else 'partial')
    return step, unsupported


def _attack_from_text(key: str, index: int, name: str, text: str,
                      base_damage: int, cost: list[str]) -> tuple[list[Json], list[Json], list[Json]]:
    norm = _normalize_card_text(text)
    mods: list[Json] = []
    effects: list[Json] = []
    unsupported: list[Json] = []
    if not norm:
        return mods, effects, unsupported
    clauses, sources = _split_card_clauses(norm)

    for clause in clauses:
        matched = False
        if (m := re.search(r'從牌庫附給自己的所有備戰寶可夢各(\d+)張「基本【(.)】能量」卡', clause)):
            elem = _TYPE_ZH.get(m.group(2), m.group(2))
            effects.append(_op('ATTACH_ENERGY_FROM_DECK', zone='deck',
                               filter=f'basic_energy:{elem}', count=int(m.group(1)),
                               bench=True, each_bench=True))
            matched = True
        elif (m := re.search(r'將(\d+)個傷害指示物以任意方式放置於對手的備戰寶可夢身上', clause)):
            effects.append(_op('PLACE_COUNTERS', count=int(m.group(1)), bench=True, distribute=True))
            matched = True
        elif (m := re.search(r'將與自己的手牌的張數×(\d+)個的相同數量的傷害指示物,?放置於對手的戰鬥寶可夢身上', clause)):
            effects.append(_op('PLACE_COUNTERS', target='opponent_active', per_own_hand=int(m.group(1))))
            matched = True
        elif (m := re.search(r'在對手的1隻寶可夢身上放置(\d+)個傷害指示物', clause)):
            effects.append(_op('PLACE_COUNTERS', count=int(m.group(1)), target='opponent_any'))
            matched = True
        elif (m := re.search(r'對手的(備戰區的)?(?:(\d+)隻|所有)「寶可夢【ex】(?:[・.]【V】)?」(?:也)?(?:各)?受到(\d+)點傷害', clause)):
            effects.append(_op('BENCH_DAMAGE',
                               count=int(m.group(2)) if m.group(2) else 60,
                               bench=bool(m.group(1)),
                               all=not bool(m.group(2)),
                               target_filter='ex',
                               amount=int(m.group(3))))
            matched = True
        elif (m := re.search(r'對手的(?:(\d+)隻|所有)備戰寶可夢(?:也)?各?受到(\d+)點傷害', clause)):
            effects.append(_op('BENCH_DAMAGE',
                               count=int(m.group(1)) if m.group(1) else 60,
                               bench=True,
                               all=not bool(m.group(1)),
                               amount=int(m.group(2))))
            matched = True
        elif (m := re.search(r'對手的備戰寶可夢也受到(\d+)點傷害', clause)):
            effects.append(_op('BENCH_DAMAGE', count=1, bench=True, amount=int(m.group(1))))
            matched = True
        elif re.search(r'這個招式的傷害不計算(?:弱點[・.]抵抗力與)?對手的戰鬥寶可夢身上的附加效果', clause):
            mods.append(_op('PIERCE_EFFECTS', pierce_wr='弱點' in clause))
            matched = True
        elif (m := re.search(r'若自己的場上的【(.)】能量有(\d+)個以上,?則增加(\d+)點傷害', clause)):
            mods.append(_op('BONUS', when='board_energy_min',
                            element=_TYPE_ZH.get(m.group(1), m.group(1)),
                            min_count=int(m.group(2)), amount=int(m.group(3))))
            matched = True
        elif (m := re.search(r'將(\d+)個這隻寶可夢身上附加的【(.)】能量放回手牌,?增加(\d+)點傷害', clause)):
            mods.append(_op('SELF_ENERGY_DISCARD_DAMAGE', amount=int(m.group(3)),
                            element=_TYPE_ZH.get(m.group(2), m.group(2)),
                            zone='active', limit=int(m.group(1)), to_hand=True))
            matched = True
        elif (rm := re.search(r'這隻寶可夢受到(\d+)點傷害', clause)) and re.search(
                r'擲1次硬幣若為正面,?則將對手的戰鬥寶可夢【昏厥】', clause):
            effects.append(_op('RECOIL', amount=int(rm.group(1))))
            effects.append(_op('KO_OPP_ACTIVE', coin=True))
            matched = True
        elif re.search(r'在下個對手的回合,?對手無法從手牌使出物品卡', clause):
            effects.append(_op('ITEM_LOCK', expires='opponent_next_turn'))
            matched = True
        elif re.search(r'在下個對手的回合,?對手無法從手牌使出支援者卡', clause):
            effects.append(_op('SUPPORTER_LOCK', expires='opponent_next_turn'))
            matched = True
        elif re.search(r'在下個對手的回合,?對手無法從手牌使出競技場卡', clause):
            effects.append(_op('STADIUM_LOCK', expires='opponent_next_turn'))
            matched = True
        elif (m := re.search(r'將這隻寶可夢與附加的卡(?:,)?全部放回(?:手牌|自己的牌庫)', clause)):
            effects.append(_op('RETURN_SELF_ALL', optional='若希望' in clause))
            matched = True
        elif (m := re.search(r'選擇(\d+)個這隻寶可夢身上附加的能量,?改附於(?:1隻)?備戰寶可夢身上', clause)):
            effects.append(_op('MOVE_ENERGY', count=int(m.group(1)), filter='energy',
                               from_zone='own_active', to_zone='own_bench'))
            matched = True
        elif (m := re.search(r'選擇(\d+)個對手的戰鬥寶可夢身上附加的(特殊)?能量(?:卡)?,?將其丟棄', clause)):
            effects.append(_op('DISCARD_OPP_ENERGY', count=int(m.group(1)),
                               filter='special_energy' if m.group(2) else 'energy',
                               active_only=True, to='discard'))
            matched = True
        elif (m := re.search(r'從自己的牌庫任意選擇(?:最多)?(\d+)張卡加入手牌', clause)):
            effects.append(_search('any', count=int(m.group(1)), destination='hand',
                                   optional='若希望' in clause, shuffle=True))
            matched = True
        elif (m := re.search(
            r'從自己的牌庫選擇(任意數量|最多\d+張|\d+張)的?(【基礎】寶可夢的)?「(.+?)寶可夢」'
            r'(?:,?在給對手看過後)?,?(加入手牌|放置於備戰區)',
            clause,
        )):
            qty_s = m.group(1)
            cnt = 8 if qty_s == '任意數量' else int(re.search(r'\d+', qty_s).group(0))
            pref = _strip_prefix_possessive(m.group(3))
            filt = f'basic,prefix:{pref}' if m.group(2) else f'pokemon,prefix:{pref}'
            dest = 'bench' if m.group(4) == '放置於備戰區' else 'hand'
            effects.append(_search(filt, count=cnt, destination=dest, optional=True,
                                   reveal=True, shuffle=True))
            matched = True
        elif (m := re.search(
            r'從自己的牌庫選擇(?:最多)?(\d+)張寶可夢卡(?:,?在給對手看過後)?(加入手牌|放置於備戰區)',
            clause,
        )):
            dest = 'bench' if m.group(2) == '放置於備戰區' else 'hand'
            effects.append(_search('pokemon', count=int(m.group(1)), destination=dest,
                                   optional='最多' in clause, reveal=True, shuffle=True))
            matched = True
        elif (m := re.search(
            r'從自己的牌庫選擇(?:最多)?(\d+)張(?:「?基本【(.)】能量」?|【(.)】能量|基本能量|能量)卡?,?'
            r'附於(備戰區的)?(?:【(.)】)?(?:自己的1隻)?寶可夢身上',
            clause,
        )):
            elem_zh = m.group(2) or m.group(3)
            elem = _TYPE_ZH.get(elem_zh) if elem_zh else None
            filt = f'basic_energy:{elem}' if elem else ('basic_energy' if '基本' in m.group(0) else 'energy')
            kw: Json = {}
            if m.group(4):
                kw['bench'] = True
            if m.group(5) and m.group(5) in _TYPE_ZH:
                kw['target_type'] = _TYPE_ZH[m.group(5)]
            if '自己的1隻' in clause:
                kw['together'] = True
            effects.append(_op('ATTACH_ENERGY_FROM_DECK', zone='deck', filter=filt,
                               count=int(m.group(1)), **kw))
            matched = True
        elif (m := re.search(r'從自己的棄牌區選擇(?:最多)?(\d+)張(?:基本)?能量卡?,?附於(?:自己的1隻寶可夢|這隻寶可夢)', clause)):
            effects.append(_op('ATTACH_ENERGY_FROM_DECK', zone='discard',
                               filter='basic_energy', count=int(m.group(1))))
            matched = True
        elif (m := re.search(r'從自己的牌庫選擇最多(\d+)張基本能量卡,?附於自己的1隻寶可夢身上', clause)):
            effects.append(_op('ATTACH_ENERGY_FROM_DECK', zone='deck', filter='basic_energy',
                               count=int(m.group(1)), together=True))
            matched = True
        elif (m := re.search(r'從自己的棄牌區選擇(\d+)張基本能量卡,?附於自己的所有備戰寶可夢', clause)):
            effects.append(_op('ATTACH_ENERGY_FROM_DECK', zone='discard', filter='basic_energy',
                               count=int(m.group(1)), bench=True))
            matched = True
        elif re.fullmatch(r'查看對手的手牌[。.]?', clause):
            effects.append(_op('REVEAL_OPP_HAND'))
            matched = True
        elif re.search(r'將這隻寶可夢的特殊狀態全部恢復', clause):
            effects.append(_op('HEAL_SELF', amount=0, cure=True))
            matched = True
        elif (m := re.search(r'從自己的牌庫抽出(\d+)張卡', clause)):
            effects.append(_op('DRAW', count=int(m.group(1))))
            matched = True
        elif re.search(r'抽卡直到自己的手牌滿(\d+)張為止', clause):
            effects.append(_op('DRAW_UNTIL', count=int(re.search(
                r'抽卡直到自己的手牌滿(\d+)張為止', clause).group(1))))
            matched = True
        elif re.search(r'將自己的手牌全部丟棄', clause) and (
                m := re.search(r'從牌庫抽出(\d+)張卡', clause)):
            effects.append(_op('DISCARD_HAND_DRAW', count=int(m.group(1))))
            matched = True
        elif re.search(r'將自己的手牌全部放回牌庫並重洗', clause):
            effects.append(_op('SHUFFLE'))
            matched = True
        elif (m := re.search(r'將自己的1隻備戰寶可夢也受到(\d+)點傷害', clause)):
            effects.append(_op('BENCH_DAMAGE', count=1, bench=True, amount=int(m.group(1))))
            matched = True
        elif (m := re.search(r'將這隻寶可夢恢復「(\d+)」HP', clause)):
            effects.append(_op('HEAL_SELF', amount=int(m.group(1)), cure='特殊狀態' in clause))
            matched = True
        elif (m := re.search(r'將自己的所有寶可夢各恢復「(\d+)」HP', clause)):
            effects.append(_op('HEAL', amount=int(m.group(1)), target='own_all'))
            matched = True
        elif (m := re.search(r'選擇(\d+)個這隻寶可夢身上附加的能量(?:，)?將其丟棄', clause)):
            effects.append(_op('ENERGY_DISCARD', count=int(m.group(1))))
            matched = True
        elif re.search(r'將這隻寶可夢身上附加的能量卡?全部丟棄', clause):
            effects.append(_op('DISCARD_ALL_ENERGY'))
            matched = True
        elif (m := re.search(r'這隻寶可夢也受到(\d+)點傷害', clause)):
            if '受到招式的傷害' not in clause and '時' not in clause:
                effects.append(_op('RECOIL', amount=int(m.group(1))))
                matched = True
        elif re.search(r'在下個對手的回合受到這個招式的寶可夢無法撤退', clause):
            effects.append(_op('RETREAT_LOCK'))
            matched = True
        elif re.search(r'在下個自己的回合這隻寶可夢無法使用', clause):
            effects.append(_op('ATTACK_LOCK', all='無法使用招式' in clause))
            matched = True
        elif (m := re.search(r'將對手的戰鬥寶可夢【(中毒|灼傷|燒傷|睡眠|麻痺|混亂)】', clause)):
            effects.append(_op('APPLY_CONDITION',
                               condition=_STATUS_ZH[m.group(1)]))
            matched = True
        elif re.search(r'將這隻寶可夢【(中毒|灼傷|燒傷|睡眠|麻痺|混亂)】', clause):
            m = re.search(r'將這隻寶可夢【(中毒|灼傷|燒傷|睡眠|麻痺|混亂)】', clause)
            effects.append(_op('APPLY_CONDITION', condition=_STATUS_ZH[m.group(1)]))
            matched = True
        elif re.search(r'將這隻寶可夢與備戰寶可夢互換', clause):
            effects.append(_op('SWITCH_SELF_AFTER_ATTACK'))
            matched = True
        elif re.search(r'在下個對手的回合這隻寶可夢不受|不會受到', clause):
            # self-protection next turn is a whitelisted passive only when on a
            # Pokémon; bare damage immunity from an attack's own clause is not
            # expressible with the current closed vocabulary.
            unsupported.append(_clause('attack', index, name, clause, 'needs_op'))
            matched = True
        elif re.search(r'若希望[,，]?將場上的競技場卡丟棄', clause):
            effects.append(_op('DISCARD_STADIUM'))
            matched = True
        elif re.fullmatch(r'(?:然後,?)?(?:並且)?重洗(?:自己的)?牌庫', clause):
            matched = True
        if not matched:
            unsupported.append(_clause('attack', index, name, clause, 'no_template'))
    return mods, effects, unsupported


# --------------------------------------------------------------------------
# H/I/J data tables (names are registered under every alias; en/zh/ja all map
# to the same step so lookups never depend on a single language).
# --------------------------------------------------------------------------

_HIJ_TRAINER_ROWS: list[tuple[str, int, tuple[str, ...], Json]] = []
_HIJ_TOOL_ROWS: list[tuple[str, int, tuple[str, ...], list[Json]]] = []
_HIJ_STADIUM_ROWS: list[tuple[str, int, tuple[str, ...], Json]] = []
_HIJ_ENERGY_ROWS: list[tuple[str, int, tuple[str, ...], Json]] = []


def _i(key: str, tier: int, names: tuple[str, ...], step: Json) -> None:
    _HIJ_TRAINER_ROWS.append((key, tier, names, step))


def _t(key: str, tier: int, names: tuple[str, ...], *steps: Json) -> None:
    _HIJ_TOOL_ROWS.append((key, tier, names, list(steps)))


def _s(key: str, tier: int, names: tuple[str, ...], active: Json | None,
       *passives: Json) -> None:
    _HIJ_STADIUM_ROWS.append((key, tier, names,
                              {'active': active, 'passives': list(passives)}))


def _e(key: str, tier: int, names: tuple[str, ...], step: Json) -> None:
    _HIJ_ENERGY_ROWS.append((key, tier, names, step))

# --- 3.1 Items (87) ------------------------------------------------------
_i('item-00009', 1, ('高級球', 'Ultra Ball', 'ハイパーボール'),
   _op('DISCARD_COST_THEN_SEARCH', count=2, filter='any', then=_search('pokemon')))
_i('item-00010', 1, ('神奇糖果', 'Rare Candy', 'ふしぎなアメ'),
   _op('RARE_CANDY_EVOLVE'))
_i('item-00011', 1, ('能量回收', 'Energy Retrieval', 'エネルギー回収'),
   _op('RECOVER_DISCARD', filter='basic_energy', count=2, destination='hand'))
_i('item-00012', 1, ('能量轉移', '能量轉換器', 'Energy Switch', 'エネルギーつけかえ'),
   _op('MOVE_ENERGY', count=1, filter='basic_energy', from_zone='own_board', to_zone='own_board'))
_i('item-00014', 2, ('傷藥', 'Potion', 'きずぐすり'), _op('HEAL', amount=30))
_i('item-00015', 2, ('粉碎之錘', 'Crushing Hammer', 'クラッシュハンマー'),
   _op('DISCARD_OPP_ENERGY', count=1, filter='energy', coin=True, to='discard'))
_i('item-00018', 1, ('寶可夢交替', 'Switch', 'ポケモンいれかえ'),
   _op('SWITCH_OWN_ACTIVE'))
_i('item-00019', 2, ('寶可夢捕捉器', 'Pokémon Catcher', 'ポケモンキャッチャー'),
   _op('SWITCH_OPPONENT_ACTIVE', coin=True))
_i('item-00020', 2, ('除蟲噴霧', '驅蟲噴霧', 'Repel', 'むしよけスプレー'),
   _op('OPP_SELF_SWITCH'))
_i('item-00021', 2, ('精靈球', 'Poké Ball', 'モンスターボール'),
   _search('pokemon', count=1, coin=True))
_i('item-00023', 2, ('能量回收器', 'Energy Recycler', 'エネルギーリサイクル'),
   _op('RECOVER_DISCARD', filter='basic_energy', count=5, destination='deck'))
_i('item-00024', 2, ('改造之錘', 'Enhanced Hammer', '改造ハンマー'),
   _op('DISCARD_OPP_ENERGY', count=1, filter='special_energy', to='discard'))
_i('item-00077', 1, ('寶可裝置3', '寶可裝置3.0', '寶可齒輪3.0', 'Pokégear 3.0', 'ポケギア3.0'),
   _op('LOOK_TOP', count=7, take=1, filter='supporter', rest='shuffle', reveal=True))
_i('item-00091', 2, ('能量輸送', '能量搜尋', 'Energy Search', 'エネルギー転送'),
   _search('basic_energy'))
_i('item-00101', 2, ('道具拆除器', 'Tool Scrapper', 'ツールスクラッパー'),
   _op('DISCARD_TOOL', count=2, scope='both'))
_i('item-00170', 2, ('洛拍棒', '洛托棒', 'Roto-Stick', 'ロトりぼう'),
   _op('LOOK_TOP', count=4, take=4, filter='supporter', rest='shuffle', reveal=True))
_i('item-00173', 1, ('大師球', 'Master Ball', 'マスターボール'),
   _search('pokemon', count=1, reveal=True, shuffle=True))
_i('item-00174', 2, ('手部修剪器', 'Hand Trimmer', 'ハンドトリマー'),
   _op('HAND_TRIM', limit=5, scope='both'))
_i('item-00175', 1, ('頂尖捕捉器', '首席捕捉器', 'Prime Catcher', 'プライムキャッチャー'),
   _op('SWITCH_OPPONENT_ACTIVE', also_switch_self=True))
_i('item-00176', 1, ('重新啟動箱', 'Reboot Pod', 'リブートポッド'),
   _op('ATTACH_ENERGY_FROM_DECK', zone='discard', filter='basic_energy', count=1, target_filter='basic'))
_i('item-00177', 2, ('訂購盒', '訂購箱', 'Boxed Order', 'おとりよせボックス'),
   _seq(_search('item', 2), _op('END_TURN')))
_i('item-00178', 1, ('覺醒戰鼓', '覺醒之鼓', 'Awakening Drum', '覚醒のドラム'),
   _op('DRAW_PER', metric='own_bench', cap=8, bonus_name='ancient'))
_i('item-00179', 1, ('好友寶芬', 'Buddy-Buddy Poffin', 'なかよしポフィン'),
   _op('SEARCH_DECK', filter='basic,hp_max:70', count=2, destination='bench',
       optional=True, reveal=True, shuffle=True))
_i('item-00180', 1, ('不公印章', 'Unfair Stamp', 'アンフェアスタンプ'),
   _op('IONO_SHUFFLE_DRAW', own=5, other=2, guard='own_ko_last_turn'))
_i('item-00181', 1, ('高級香氛', 'Hyper Aroma', 'ハイパーアロマ'),
   _search('stage1', 3, reveal=True))
_i('item-00182', 2, ('甜蜜球', 'Love Ball', 'ラブラブボール'),
   _search('pokemon', count=1, reveal=True))
_i('item-00183', 2, ('鬼之假面', "Ogre's Mask", '鬼の仮面'),
   _op('UNSUPPORTED', clause='swap with discard', reason='needs_op', source='trainer', index=0))
_i('item-00184', 2, ('配樂之笛', 'Accompanying Flute', 'おはやし笛'),
   _op('UNSUPPORTED', clause='opponent look top to bench', reason='needs_op', source='trainer', index=0))
_i('item-00185', 1, ('祕密箱', '秘密箱', '秘辛之盒', 'Secret Box', 'シークレットボックス'),
   _op('DISCARD_COST_THEN_SEARCH', count=3, then=_op('SEARCH_DECK_MULTI',
       parts=[{'filter': 'item', 'count': 1}, {'filter': 'tool', 'count': 1},
              {'filter': 'supporter', 'count': 1}, {'filter': 'stadium', 'count': 1}],
       destination='hand', reveal=True, shuffle=True)))
_i('item-00186', 1, ('寶可夢旋風回收機', 'Scoop Up Cyclone', 'ポケモン回収サイクロン'),
   _op('SCOOP_UP', target_filter='pokemon', keep_attached=True))
_i('item-00187', 2, ('捕蟲組合', 'Bug Catching Set', 'むしとりセット'),
   _op('LOOK_TOP', count=7, take=2, filter='(type:Grass|basic_energy:Grass)',
       rest='shuffle', reveal=True))
_i('item-00188', 1, ('危險光線', 'Dangerous Laser', 'デンジャラス光線'),
   _seq(_op('APPLY_CONDITION', condition='Burned', target='opponent_active'),
        _op('APPLY_CONDITION', condition='Confused', target='opponent_active')))
_i('item-00189', 1, ('寶可生機劑A', 'Poké Vital A', 'ポケバイタルA'),
   _op('HEAL', amount=150, target='own_active'))
_i('item-00190', 1, ('夜晚擔架', '夜間擔架', 'Night Stretcher', '夜のタンカ'),
   _op('RECOVER_DISCARD', filter='pokemon_or_basic_energy', count=1, destination='hand'))
_i('item-00191', 1, ('玻璃喇叭', 'Glass Trumpet', 'ガラスのラッパ'),
   _op('ATTACH_ENERGY_FROM_DECK', zone='discard', filter='basic_energy', count=2,
       target_filter='basic', when={'tera_in_play': True}, optional=True))
_i('item-00192', 3, ('陳舊的根狀化石', 'Antique Root Fossil', '古びたねっこの化石'),
   _op('PLAY_DOLL', hp=60))
_i('item-00193', 3, ('陳舊的背蓋化石', 'Antique Cover Fossil', '古びたふたの化石'),
   _op('PLAY_DOLL', hp=60))
_i('item-00194', 1, ('太晶珠', 'Tera Orb', 'テラスタルオーブ'),
   _search('tera'))
_i('item-00195', 1, ('完全體攪拌器', '璀璨攪拌機', 'Brilliant Blender', 'ブリリアントブレンダー'),
   _op('SEARCH_DECK', filter='any', count=5, destination='discard', optional=True))
_i('item-00196', 1, ('貴重手推車', '貴重推車', '珍貴推車', 'Precious Trolley', 'プレシャスキャリー'),
   _search('basic', destination='bench', optional=True, count=6))
_i('item-00197', 1, ('能量輸送PRO', 'Energy Search Pro', 'エネルギー転送PRO'),
   _op('SEARCH_DECK_MULTI', parts=[{'filter': 'basic_energy', 'count': 8, 'different_types': True}],
       destination='hand', reveal=True, shuffle=True))
_i('item-00198', 2, ('幫忙鈴', 'Call Bell', 'おたすけベル'),
   _search('supporter', count=1, when={'turn_le': 2}))
_i('item-00199', 2, ('黑暗球', 'Dusk Ball', 'ダークボール'),
   _op('LOOK_BOTTOM', count=7, take=1, filter='pokemon', rest='shuffle'))
_i('item-00200', 2, ('妨害信函', 'Meddling Memo', 'ぼうがいレター'),
   _op('OPP_HAND_TO_BOTTOM', draw=1))
_i('item-00201', 1, ('百萬噸吹風機', 'Megaton Blower', 'メガトンブロアー'),
   _op('DISCARD_OPP_TOOL_SPECIAL_OR_STADIUM'))
_i('item-00202', 2, ('龍之秘藥', 'Dragon Elixir', '竜の秘薬'),
   _op('HEAL', amount=60, target='own_active', filter='type:Dragon'))
_i('item-00203', 2, ('推理組合', 'Deduction Kit', '推理セット'),
   _op('LOOK_TOP', count=3, take=3, rest='bottom', optional=True))
_i('item-00204', 2, ('悠哉尾草棒', 'Chill Teaser Toy', 'のんびりじゃらし'),
   _op('DISCARD_OPP_ENERGY', count=1, filter='energy', to='hand', when={'turn_le': 2}))
_i('item-00205', 1, ('奇蹟耳麥', '奇跡耳麥', 'Miracle Headset', 'ミラクルインカム'),
   _op('RECOVER_DISCARD', filter='supporter', count=2, destination='hand'))
_i('item-00206', 1, ('釣竿MAX', 'Max Rod', 'つりざおMAX'),
   _op('RECOVER_DISCARD', filter='pokemon_or_basic_energy', count=5, destination='hand'))
_i('item-00207', 1, ('珍寶配件', 'Treasure Tracker', 'トレジャーガジェット'),
   _search('tool', 5))
_i('item-00208', 1, ('急進開關', 'Scramble Switch', 'スクランブルスイッチ'),
   _op('SWITCH_AND_MOVE_ENERGY', max_energy=1))
_i('item-00209', 2, ('招式學習器機', '招式學習器機器', 'TM Machine', 'わざマシンマシン'),
   _search('tool', 3, name_contains='招式學習器'))
_i('item-00210', 2, ('好傷藥', 'Super Potion', 'いいきずぐすり'),
   _seq(_op('HEAL', amount=60, target='own_any'),
        _op('ENERGY_DISCARD', count=1)))
_i('item-00211', 2, ('N的PP提升劑', "N's PP Up", 'Nのポイントアップ'),
   _op('ATTACH_ENERGY_FROM_DECK', zone='discard', filter='basic_energy', count=1,
       target_filter='prefix:N', bench=True))
_i('item-00212', 3, ('調換票', 'Redeemable Ticket', 'とりかえチケット'),
   _op('PRIZE_SHUFFLE_RESET'))
_i('item-00213', 2, ('赫普的包包', "Hop's Bag", 'ホップのバッグ'),
   _op('SEARCH_DECK', filter='basic,prefix:赫普', count=2, destination='bench',
       optional=True, shuffle=True))
_i('item-00214', 2, ('聖灰', 'Sacred Ash', 'せいなるはい'),
   _op('RECOVER_DISCARD', filter='pokemon', count=5, destination='deck'))
_i('item-00215', 2, ('派帕的三明治', "Arven's Sandwich", 'ペパーのサンドウィッチ'),
   _op('HEAL', amount=30, target='own_active'))
_i('item-00216', 2, ('火箭隊的妨礙機器人', "Team Rocket's Bother-Bot", 'ロケット団のおじゃまロボ'),
   _op('UNSUPPORTED', clause='reveal opp hand', reason='needs_op', source='trainer', index=0))
_i('item-00217', 2, ('火箭隊的超級球', "Team Rocket's Great Ball", 'ロケット団のスーパーボール'),
   _op('UNSUPPORTED', clause='coin split search', reason='needs_op', source='trainer', index=0))
_i('item-00218', 2, ('火箭隊的驚嚇炸彈', "Team Rocket's Venture Bomb", 'ロケット団のびっくりボム'),
   _op('PLACE_COUNTERS', count=2, target='opponent_any', distribute=True))
_i('item-00219', 1, ('火箭隊的接收器', "Team Rocket's Transceiver", 'ロケット団のレシーバー'),
   _search('supporter', 1, name_contains='火箭隊'))
_i('item-00220', 3, ('陳舊的羽毛化石', '陳舊的羽之化石', 'Antique Plume Fossil', '古びたはねの化石'),
   _op('PLAY_DOLL', hp=60))
_i('item-00221', 2, ('能量硬幣', 'Energy Coin', 'エネルギーコイン'),
   _op('ATTACH_ENERGY_FROM_DECK', zone='deck', filter='basic_energy', count=1, coin=True))
_i('item-00222', 2, ('超級信號', 'Mega Signal', 'メガシグナル'),
   _search('mega_ex'))
_i('item-00223', 3, ('奇異時鐘', '奇妙時鐘', 'Strange Timepiece', 'あやしい時計'),
   _op('DEVOLVE', scope='own_board', count=1, to='hand'))
_i('item-00224', 2, ('鐵之防禦強化', '鐵之防禦', 'Iron Defender', 'アイアンディフェンダー'),
   _op('NEXT_TURN_DAMAGE_REDUCTION', amount=30, target='own_board', element='Metal'))
_i('item-00225', 2, ('力量蛋白飲', '高級蛋白質', 'Premium Power Pro', 'パワープロテイン'),
   _op('TURN_DAMAGE_BOOST', amount=30, target_filter='type:Fighting'))
_i('item-00226', 2, ('戰鬥鑼', '格鬥之鑼', 'Fighting Gong', 'ファイトゴング'),
   _search('(basic_type:Fighting|basic_energy:Fighting)', count=1, reveal=True, shuffle=True))
_i('item-00227', 2, ('奇跡修正檔', '奇蹟貼布', 'Wondrous Patch', 'ワンダーパッチ'),
   _op('ATTACH_ENERGY_FROM_DECK', zone='discard', filter='basic_energy:Psychic',
       count=1, target_type='Psychic', bench=True))
_i('item-00228', 3, ('超大冰淇淋', '特大冰淇淋', 'Jumbo Ice Cream', 'ジャンボアイス'),
   _op('HEAL', amount=80, target='own_active', when={'active_min_energy': 3}))
_i('item-00229', 2, ('高溫燃燒器', '噴火槍', 'Blowtorch', 'ヒートバーナー'),
   _op('DISCARD_COST_THEN_SEARCH', count=1, filter='basic_energy:Fire',
       then=_op('DISCARD_OPP_TOOL_SPECIAL_OR_STADIUM')))
_i('item-00230', 2, ('開洞之鏟', '挖洞鏟', 'Hole-Digging Shovel', 'あなあけスコップ'),
   _op('MILL', count=2, target='self'))
_i('item-00231', 1, ('寶可平板', 'Poké Pad', 'ポケパッド'),
   _search('plain_pokemon', count=1, reveal=True))
_i('item-00232', 2, ('能量撢子', '能量拍', 'Energy Swatter', 'エネはたき'),
   _op('DISCARD_OPP_ENERGY', count=1, filter='energy', to='hand'))
_i('item-00233', 3, ('陳舊的顎之化石', '陳舊的下顎化石', 'Antique Jaw Fossil', '古びたアゴの化石'),
   _op('PLAY_DOLL', hp=60))
_i('item-00234', 3, ('陳舊的鰭之化石', '陳舊的鰭化石', 'Antique Sail Fossil', '古びたヒレの化石'),
   _op('PLAY_DOLL', hp=60))
_i('item-00235', 2, ('密阿雷格雷派餅', 'Lumiose Galette', 'ミアレガレット'),
   _op('HEAL', amount=20, target='own_active', cure=True))
_i('item-00236', 2, ('特殊紅牌', 'Special Red Card', 'スペシャルレッドカード'),
   _op('OPP_HAND_TO_BOTTOM', draw=3, when={'opp_prizes_max': 3}))
_i('item-00237', 2, ('豐收漁網', '大漁網', 'Great Haul Net', '大漁ネット'),
   _seq(_op('RECOVER_DISCARD', filter='water_pokemon', count=3, destination='deck', optional=True),
        _op('RECOVER_DISCARD', filter='basic_energy:Water', count=3, destination='deck', optional=True)))
_i('item-00238', 3, ('變化之書', 'Transformation Tome', '変化の書'),
   _op('UNSUPPORTED', clause='swap with discard pair', reason='needs_op', source='trainer', index=0))
_i('item-00239', 2, ('暗黑鈴', 'Dark Bell', 'ダークベル'),
   _op('APPLY_CONDITION', condition='Confused', target='both_active',
       exclude_filter='type:Darkness'))
_i('item-00240', 3, ('陳舊的頭蓋化石', '陳舊的頭骨化石', 'Antique Skull Fossil', '古びたずがいの化石'),
   _op('PLAY_DOLL', hp=60))
_i('item-00241', 3, ('陳舊的盾甲化石', '陳舊的鎧甲化石', 'Antique Armor Fossil', '古びたたての化石'),
   _op('PLAY_DOLL', hp=60))
_i('item-00242', 3, ('美味飯糰', 'Tasty Rice Ball', 'おいしいおむすび'),
   _op('HEAL', amount=30, target='own_active', bonus_per_discard_name='美味飯糰', bonus_amount=30))
_i('item-00243', 2, ('冒險提燈', '探險提燈', 'Adventure Lantern', 'ぼうけんのランタン'),
   _op('SEARCH_DECK_MULTI', parts=[{'filter': 'basic_energy:Fire', 'count': 1},
                                   {'filter': 'basic_energy:Lightning', 'count': 1}],
       destination='hand', reveal=True, shuffle=True))

# --- 3.2 Supporters (87) -------------------------------------------------
_i('supporter-00040', 1, ('裁判', 'Judge', 'ジャッジ'),
   _op('IONO_SHUFFLE_DRAW', own=4, other=4))
_i('supporter-00056', 2, ('觀光客', 'Sightseer', 'かんこうきゃく'),
   _op('DRAW_UNTIL', count=5, may_discard_first=True))
_i('supporter-00082', 1, ('寶可夢中心姐姐', '寶可夢中心的姐姐', 'Pokémon Center Lady', 'ポケモンセンターのお姉さん'),
   _op('HEAL', amount=60, target='own_any', cure=True))
_i('supporter-00129', 1, ('老大的指令', "Boss's Orders", 'ボスの指令'),
   _op('SWITCH_OPPONENT_ACTIVE'))
_i('supporter-00142', 2, ('阿球', 'Ball Guy', 'ボールガイ'),
   _op('SEARCH_DECK', filter='item,name_contains:球', count=3, destination='hand',
       different_names=True, reveal=True, shuffle=True))
_i('supporter-00168', 2, ('西餐廚師', '廚師', 'Cook', 'コック'), _op('HEAL', amount=70, target='own_active'))
_i('supporter-00260', 1, ('暗碼迷的解讀', "Ciphermaniac's Codebreaking", '暗号マニアの解読'),
   _op('SEARCH_DECK', filter='any', count=2, destination='top_deck', reveal=True))
_i('supporter-00261', 1, ('賽吉', 'Salvatore', 'セイジ'),
   _op('EVOLVE_FROM_DECK', filter='evolution'))
_i('supporter-00262', 2, ('白露的真心', "Bianca's Devotion", 'ベルのまごころ'),
   _op('HEAL', amount=60, target='own_board', override_filter='remaining_hp_max:30', override_amount=999))
_i('supporter-00263', 1, ('探險家的嚮導', "Explorer's Guidance", '探検家の先導'),
   _op('LOOK_TOP', count=6, take=2, rest='discard', reveal=True))
_i('supporter-00264', 1, ('枇琶', 'Eri', 'ビワ'),
   _op('DISCARD_OPP_HAND', filter='item', count=2, reveal=True))
_i('supporter-00265', 1, ('松葉的信心', '松葉的執著', "Morty's Conviction", 'マツバの確信'),
   _op('DISCARD_COST_THEN_SEARCH', count=1, then=_op('DRAW_PER', metric='opp_bench')))
_i('supporter-00266', 2, ('野餐女孩', '野餐少女', 'Picnicker', 'ピクニックガール'),
   _op('DRAW', count=4, coin_heads=4, coin_tails=2))
_i('supporter-00267', 2, ('管理員', 'Caretaker', '管理人'),
   _op('DRAW', count=2))
_i('supporter-00268', 2, ('悟松', 'Lucian', 'ゴヨウ'),
   _op('OPP_HAND_TO_BOTTOM', draw=0))
_i('supporter-00269', 1, ('沙儷', 'Perrin', 'サザレ'),
   _op('UNSUPPORTED', clause='shuffle hand pokemon search same', reason='needs_op',
       source='trainer', index=0))
_i('supporter-00270', 1, ('水蓮的照顧', "Lana's Aid", 'スイレンのお世話'),
   _op('RECOVER_DISCARD', filter='(plain_pokemon|basic_energy)', count=3, destination='hand', optional=True))
_i('supporter-00271', 1, ('烏栗', 'Kieran', 'スグリ'),
   _op('TURN_DAMAGE_BOOST', amount=30, target_filter='ex'))
_i('supporter-00272', 1, ('丹瑜', 'Carmine', 'ゼイユ'),
   _op('DISCARD_HAND_DRAW', count=5, first_turn_allowed=True))
_i('supporter-00273', 1, ('八朔', 'Hassel', 'ハッサク'),
   _op('LOOK_TOP', count=8, take=3, rest='shuffle', guard='own_ko_last_turn'))
_i('supporter-00274', 1, ('阿克羅瑪的執著', "Colress's Tenacity", 'アクロマの執念'),
   _op('SEARCH_DECK_MULTI', parts=[{'filter': 'stadium', 'count': 1},
                                   {'filter': 'energy', 'count': 1}],
       destination='hand', reveal=True, shuffle=True))
_i('supporter-00275', 1, ('阿杏的祕招', '阿杏的秘招', "Janine's Secret Art", 'アンズの秘技'),
   _op('ATTACH_ENERGY_FROM_DECK', zone='deck', filter='basic_energy:Darkness', count=2,
       target_type='Darkness', together=True, optional=True))
_i('supporter-00276', 1, ('仙后', 'Cassiopeia', 'カシオペア'),
   _op('SEARCH_DECK', filter='any', count=2, destination='hand', optional=True,
       required=False, when={'only_card_in_hand': True}))
_i('supporter-00277', 1, ('庫瑟洛斯奇的企圖', "Xerosic's Machinations", 'クセロシキのたくらみ'),
   _op('HAND_TRIM', limit=3, scope='opponent'))
_i('supporter-00278', 1, ('赤松', 'Crispin', 'アカマツ'),
   _op('SEARCH_DECK_MULTI', parts=[{'filter': 'basic_energy', 'count': 2, 'different_types': True}],
       destination='split', split={'hand': 1, 'attach': 1, 'target': 'own_any'},
       reveal=True, shuffle=True))
_i('supporter-00279', 1, ('紫竽', 'Lacey', 'タロ'),
   _op('SHUFFLE_DRAW', count=4, low_prizes=3, six_prizes=8))
_i('supporter-00280', 1, ('海岱', 'Kofu', 'ハイダイ'),
   _op('HAND_TO_BOTTOM_DRAW', count=2, draw=4))
_i('supporter-00281', 1, ('白蕾雅', 'Briar', 'ブライア'),
   _op('EXTRA_PRIZE_ON_KO', amount=1, when={'min_prizes': 2, 'max_prizes': 2}))
_i('supporter-00282', 1, ('杜若', 'Drayton', 'カキツバタ'),
   _op('SEARCH_DECK_MULTI', parts=[{'filter': 'pokemon', 'count': 1},
                                   {'filter': 'trainer', 'count': 1}],
       destination='hand', reveal=True, shuffle=True))
_i('supporter-00283', 2, ('衝浪手', 'Surfer', 'サーファー'),
   _seq(_op('SWITCH_OWN_ACTIVE'), _op('DRAW_UNTIL', count=5)))
_i('supporter-00284', 2, ('朵拉塞娜', 'Drasna', 'ドラセナ'),
   _op('SHUFFLE_DRAW', count=8))
_i('supporter-00285', 2, ('琉琪亞的展示', "Lisia's Appeal", 'ルチアのアピール'),
   _seq(_op('SWITCH_OPPONENT_ACTIVE', basic_only=True),
        _op('APPLY_CONDITION', condition='Confused', target='opponent_active')))
_i('supporter-00286', 1, ('席藍', 'Cyrano', 'シアノ'),
   _search('ex', 3))
_i('supporter-00287', 2, ('希特隆的機智', "Clemont's Quick Wit", 'シトロンの機転'),
   _op('HEAL', amount=60, target='own_board', filter='type:Lightning'))
_i('supporter-00288', 2, ('阿蜜的目光', "Jasmine's Gaze", 'ミカンのまなざし'),
   _op('NEXT_TURN_DAMAGE_REDUCTION', amount=30, target='own_board'))
_i('supporter-00289', 1, ('空手道王的演練', '空手道王的修行', "Black Belt's Training", 'からておうの稽古'),
   _op('TURN_DAMAGE_BOOST', amount=40, target_filter='ex'))
_i('supporter-00290', 2, ('青木的手法', "Larry's Skill", 'アオキの手際'),
   _op('DISCARD_COST_THEN_SEARCH', count=5, filter='any', then=_op('SEARCH_DECK_MULTI',
       parts=[{'filter': 'pokemon', 'count': 1}, {'filter': 'supporter', 'count': 1},
              {'filter': 'basic_energy', 'count': 1}], destination='hand', shuffle=True)))
_i('supporter-00291', 1, ('納莉', 'Amarys', 'ネリネ'),
   _op('DRAW', count=4))
_i('supporter-00292', 2, ('帕底亞的夥伴', 'Friends in Paldea', 'パルデアの仲間たち'),
   _op('DRAW', count=3))
_i('supporter-00293', 3, ('泰姆', 'Tyme', 'タイム'),
   _op('UNSUPPORTED', clause='minigame', reason='needs_op', source='trainer', index=0))
_i('supporter-00294', 2, ('毅萬與馥好', '比利與妮亞', "Billy & O'Nare", 'ビリオとネア'),
   _op('DRAW', count=2, bonus_if_hand_ge=10, bonus_draw=2))
_i('supporter-00295', 1, ('艾莉絲的鬥志', "Iris's Fighting Spirit", 'アイリスの闘志'),
   _op('DISCARD_COST_THEN_SEARCH', count=1, then=_op('DRAW_UNTIL', count=6)))
_i('supporter-00296', 1, ('可怕的哥哥', 'Ruffian', '怖いお兄さん'),
   _op('DISCARD_OPP_TOOL_SPECIAL_OR_STADIUM'))
_i('supporter-00297', 1, ('小剛的發掘', "Brock's Scouting", 'タケシのスカウト'),
   _op('SEARCH_DECK_MULTI', parts=[{'filter': 'basic', 'count': 2},
                                   {'filter': 'evolution', 'count': 1}],
       destination='hand', reveal=True, shuffle=True))
_i('supporter-00298', 2, ('主持人的帶動', "Emcee's Hype", 'MCの盛り上げ'),
   _op('DRAW', count=2, bonus_if_opp_prizes_le=3, bonus_draw=2))
_i('supporter-00299', 2, ('阿響的冒險', "Ethan's Adventure", 'ヒビキの冒険'),
   _op('SEARCH_DECK', filter='(prefix:阿響|basic_energy:Fire)', count=3, destination='hand',
       reveal=True, shuffle=True))
_i('supporter-00300', 1, ('火箭隊的雅典娜', "Team Rocket's Ariana", 'ロケット団のアテナ'),
   _op('DRAW_UNTIL', count=5))
_i('supporter-00301', 1, ('火箭隊的阿波羅', "Team Rocket's Archer", 'ロケット団のアポロ'),
   _op('IONO_SHUFFLE_DRAW', own=5, other=3, guard='own_ko_last_turn'))
_i('supporter-00302', 2, ('火箭隊的坂木', "Team Rocket's Giovanni", 'ロケット団のサカキ'),
   _seq(_op('SWITCH_OWN_ACTIVE'), _op('SWITCH_OPPONENT_ACTIVE')))
_i('supporter-00303', 1, ('火箭隊的拉姆達', "Team Rocket's Petrel", 'ロケット団のラムダ'),
   _search('trainer'))
_i('supporter-00304', 1, ('火箭隊的蘭斯', "Team Rocket's Proton", 'ロケット団のランス'),
   _op('SEARCH_DECK', filter='basic,prefix:火箭隊', count=3, destination='hand',
       first_turn_allowed=True, reveal=True, shuffle=True))
_i('supporter-00305', 2, ('滑稽演員', '小丑', 'Harlequin', 'クラウン'),
   _op('IONO_SHUFFLE_DRAW', own=5, other=3, coin=True))
_i('supporter-00306', 2, ('黑連', 'Cheren', 'チェレン'), _op('DRAW', count=3))
_i('supporter-00307', 1, ('鬥子', '透子', 'Hilda', 'トウコ'),
   _op('SEARCH_DECK_MULTI', parts=[{'filter': 'evolution', 'count': 1},
                                   {'filter': 'energy', 'count': 1}],
       destination='hand', reveal=True, shuffle=True))
_i('supporter-00308', 2, ('N的謀劃', 'N的計策', "N's Plan", 'Nの筋書き'),
   _op('MOVE_ENERGY', count=2, from_zone='own_board', to_zone='own_active'))
_i('supporter-00309', 2, ('真菰', '瑪可莫', 'Fennel', 'マコモ'),
   _op('HEAL', amount=40, target='own_board'))
_i('supporter-00310', 3, ('滿充的體貼', '滿充的關懷', "Wally's Compassion", 'ミツルの思いやり'),
   _op('UNSUPPORTED', clause='heal mega ex return energy', reason='needs_op',
       source='trainer', index=0))
_i('supporter-00311', 1, ('莉莉艾的決心', '莉莉艾的決意', "Lillie's Determination", 'リーリエの決心'),
   _op('SHUFFLE_DRAW', count=6, six_prizes=8))
_i('supporter-00312', 1, ('阿塞蘿拉的惡作劇', "Acerola's Mischief", 'アセロラのいたずら'),
   _op('PREVENT_DAMAGE_FROM_EX', target='own_board', turns=1, when={'opp_prizes_max': 2}))
_i('supporter-00313', 2, ('馬志士的交易', "Lt. Surge's Bargain", 'マチスの取引'),
   _op('UNSUPPORTED', clause='prize take both', reason='needs_op', source='trainer', index=0))
_i('supporter-00314', 2, ('越橘的一步棋', '越橘的一手', "Grimsley's Move", 'ギーマの一手'),
   _op('LOOK_TOP', count=7, take=1, filter='pokemon,type:Darkness', destination='bench',
       rest='bottom', when={'not_first_turn': True}, reveal=True))
_i('supporter-00315', 1, ('小光', 'Dawn', 'ヒカリ'),
   _op('SEARCH_DECK_MULTI', parts=[{'filter': 'basic', 'count': 1},
                                   {'filter': 'stage1', 'count': 1},
                                   {'filter': 'stage2', 'count': 1}],
       destination='hand', reveal=True, shuffle=True))
_i('supporter-00316', 2, ('吹火人', '噴火男', 'Firebreather', 'ひふきやろう'),
   _search('basic_energy:Fire', 7))
_i('supporter-00317', 1, ('卡娜莉', 'Canari', 'カナリィ'),
   _op('DISCARD_COST_THEN_SEARCH', count=1, then=_search('type:Lightning', 4)))
_i('supporter-00318', 3, ('巴貝娜與荷蓮娜', '芭貝娜與海蕾娜', 'Anthea & Concordia', 'バーベナとヘレナ'),
   _op('EXTRA_PRIZE_ON_KO', amount=3, when={'all_own_board_filter': 'prefix:N'}))
_i('supporter-00320', 2, ('女服務生', 'Waitress', 'ウエートレス'),
   _op('LOOK_TOP', count=6, take=1, filter='basic_energy', destination='attach',
       rest='shuffle', reveal=True))
_i('supporter-00321', 2, ('蓋伊', 'Urbain', 'ガイ'), _op('DRAW', count=3))
_i('supporter-00322', 2, ('塔拉剛', '塔拉岡', 'Tarragon', 'タラゴン'),
   _op('RECOVER_DISCARD', filter='(type:Fighting|basic_energy:Fighting)', count=4,
       destination='hand', optional=True))
_i('supporter-00323', 2, ('琵魯', '皮耶爾', 'Naveen', 'ピュール'),
   _op('DRAW_UNTIL', count=5, may_discard_first=True))
_i('supporter-00324', 2, ('鳴依的勉勵', '梅伊的鼓勵', "Rosa's Encouragement", 'メイのはげまし'),
   _op('ATTACH_ENERGY_FROM_DECK', zone='discard', filter='basic_energy', count=2,
       target_filter='stage2', guard='behind'))
_i('supporter-00325', 2, ('由紫', '尤卡莉', 'Jacinthe', 'ユカリ'),
   _op('HEAL', amount=150, target='own_board', filter='type:Psychic'))
_i('supporter-00326', 2, ('AZ的平和', 'AZ的安寧', "AZ's Tranquility", 'AZの安らぎ'),
   _seq(_op('SWITCH_OWN_ACTIVE'), _op('HEAL', amount=80, target='own_active')))
_i('supporter-00327', 2, ('吉普索', 'Philippe', 'ジプソ'),
   _op('ATTACH_ENERGY_FROM_DECK', zone='discard', filter='basic_energy:Metal', count=2,
       target_type='Metal'))
_i('supporter-00328', 2, ('霍米加的演奏', '霍米卡的演奏', "Roxie's Performance", 'ホミカの演奏'),
   _op('RETREAT_LOCK'))
_i('supporter-00329', 3, ('瑪琪艾兒', '瑪蒂耶爾', 'Emma', 'マチエール'),
   _op('DRAW_PER', metric='opp_hand_pokemon'))
_i('supporter-00330', 2, ('小霞的朝氣', '小霞的活力', "Misty's Vitality", 'カスミの元気'),
   _op('ATTACH_ENERGY_FROM_DECK', zone='deck', filter='basic_energy:Water', count=4,
       end=True, optional=True))
_i('supporter-00331', 2, ('格拉吉歐的決戰', "Gladion's Final Battle", 'グラジオの決戦'),
   _op('TURN_DAMAGE_BOOST', amount=80, target_filter='plain_pokemon',
       when={'only_card_in_hand': True}))
_i('supporter-00332', 2, ('鏽蝕組手下', '鐵銹幫手下', 'Rust Syndicate Grunt', 'サビ組のしたっぱ'),
   _op('DISCARD_OPP_ENERGY', count=1, guard='own_ko_last_turn'))
_i('supporter-00333', 2, ('沐淨', '穆克', 'Gwynn', 'ムク'),
   _op('DISCARD_DRAW', filter='plain_pokemon', min_discard=1, max_discard=2, draw_per_discard=3))
_i('supporter-00334', 2, ('玳蘿', '德烏洛', 'Aarune', 'デウロ'),
   _op('ATTACH_ENERGY_FROM_DECK', zone='deck', filter='basic_energy', count=2,
       target_filter='mega_ex', guard='own_ko_last_turn'))
_i('supporter-00335', 2, ('希嘉娜的信賴', "Zinnia's Trust", 'ヒガナの信頼'),
   _op('SWITCH_AND_MOVE_ENERGY', max_energy=1))
_i('supporter-00336', 2, ('小楓與小南的修行', "Tate & Liza's Training", 'フウとランの修行'),
   _seq(_op('DRAW', count=2),
        _op('UNSUPPORTED', clause='conditional self-return under Legendary stadium',
            reason='needs_op', source='trainer', index=1)))
_i('supporter-00337', 3, ('可爾妮的全力', '可爾妮的毅力', "Korrina's Grit"),
   _op('TURN_DAMAGE_BOOST', per_opp_prizes_taken=20, target_filter='mega_ex'))
_i('supporter-00338', 3, ('吉憲的熱血', '極限假面的熱情', "Crasher Wake's Passion"),
   _op('SCOOP_UP', target_filter='type:Water', keep_attached=True, to='deck'))
_i('supporter-00339', 3, ('記者', 'Reporter'),
   _seq(_op('DRAW', count=2), _op('REVEAL_OPP_HAND')))
_i('supporter-00340', 2, ('捷朵', '傑特', 'Jett', 'ジェット'),
   _op('DRAW_PER', metric='opp_mega_ex'))
_i('supporter-00341', 2, ('基利', '吉利', 'Grisham', 'ギリー'),
   _op('SEARCH_DECK', filter='(supporter|stadium)', count=3, destination='hand',
       optional=True, reveal=True, shuffle=True))

# --- 3.3 Pokémon Tools (38) ----------------------------------------------
_t('tool-00019', 1, ('反擊增幅器', '反擊增益', 'Counter Gain', 'カウンターゲイン'),
   _op('ATTACK_COST_REDUCTION', amount=1, color='Colorless', when={'behind': True}))
_t('tool-00050', 1, ('氣球', 'Air Balloon', 'ふうせん'),
   _op('RETREAT_COST', delta=-2, scope='attached'))
_t('tool-00121', 1, ('英雄斗篷', '英雄披風', "Hero's Cape", 'ヒーローマント'),
   _op('MAX_HP', delta=100, scope='attached'))
_t('tool-00122', 1, ('沉重接力棒', 'Heavy Baton', 'ヘビーバトン'),
   _op('ON_KO_MOVE_ENERGY', count=3, filter='basic_energy', min_retreat=4))
_t('tool-00123', 1, ('緊急滑板', 'Rescue Board', '緊急ボード'),
   _op('RETREAT_COST', delta=-1, scope='attached', when_remaining_hp_max=30))
_t('tool-00124', 1, ('極限腰帶', 'Maximum Belt', 'マキシマムベルト'),
   _op('DAMAGE_BOOST', amount=50, scope='attached', target_filter='ex'))
_t('tool-00125', 1, ('倖存鍛鍊器', '生存石膏', 'Survival Brace', 'サバイブギプス'),
   _op('SURVIVE_FULL_HP', discard_self=True))
_t('tool-00126', 1, ('幸運頭盔', 'Lucky Helmet', 'ラッキーメット'),
   _op('ON_DAMAGED_DRAW', count=2))
_t('tool-00127', 1, ('手持循環扇', 'Handheld Fan', 'ハンディサーキュレーター'),
   _op('UNSUPPORTED', clause='on damaged move energy', reason='needs_op', source='trainer', index=0))
_t('tool-00128', 1, ('鎖鏈糬', 'Binding Mochi', 'くさりもち'),
   _op('DAMAGE_BOOST', amount=40, scope='attached', when={'poisoned': True}))
_t('tool-00129', 1, ('力之沙漏', '力量沙漏', 'Powerglass', '力の砂時計'),
   _op('END_OF_TURN_ATTACH_ENERGY', zone='discard', filter='basic_energy', count=1, active_only=True))
_t('tool-00130', 2, ('福祿果', 'Payapa Berry', 'ウタンのみ'),
   _op('DAMAGE_REDUCTION', amount=60, scope='attached'))
_t('tool-00131', 2, ('巧可果', 'Occa Berry', 'オッカのみ'),
   _op('DAMAGE_REDUCTION', amount=60, scope='attached'))
_t('tool-00132', 1, ('璀璨結晶', '璀璨水晶', '煌煌水晶', 'Sparkling Crystal', 'きらめく結晶'),
   _op('ATTACK_COST_REDUCTION', amount=1, any_color=True, when={'tera_in_play': True}))
_t('tool-00133', 2, ('重力之玉', 'Gravity Gemstone', '重力玉'),
   _op('RETREAT_COST', delta=1, scope='both_board'))
_t('tool-00134', 1, ('奢華炸彈', 'Deluxe Bomb', 'デラックスボム'),
   _op('ON_DAMAGED_COUNTERS', count=12, discard_self=True))
_t('tool-00135', 2, ('千香果', 'Passho Berry', 'イトケのみ'),
   _op('DAMAGE_REDUCTION', amount=60, scope='attached'))
_t('tool-00136', 1, ('希望護身符', 'Amulet of Hope', '希望のアミュレット'),
   _op('ON_KO_SEARCH', count=3))
_t('tool-00137', 2, ('刺耳果', 'Colbur Berry', 'ナモのみ'),
   _op('DAMAGE_REDUCTION', amount=60, scope='attached'))
_t('tool-00138', 2, ('霹霹果', '霹靂果', 'Babiri Berry', 'リリバのみ'),
   _op('DAMAGE_REDUCTION', amount=60, scope='attached'))
_t('tool-00139', 1, ('招式學習器 螢石', 'Technical Machine: Fluorite', 'ワザマシン フローライト'),
   _op('UNSUPPORTED', clause='tail attack', reason='needs_op', source='trainer', index=0))
_t('tool-00140', 2, ('莓榴果', 'Haban Berry', 'ハバンのみ'),
   _op('DAMAGE_REDUCTION', amount=60, scope='attached'))
_t('tool-00141', 1, ('赫普的講究頭帶', "Hop's Choice Band", 'ホップのこだわりハチマキ'),
   _op('ATTACK_COST_REDUCTION', amount=1, color='Colorless', filter='prefix:赫普'),
   _op('DAMAGE_BOOST', amount=30, scope='attached', filter='prefix:赫普'))
_t('tool-00142', 1, ('莉莉艾的珍珠', "Lillie's Pearl", 'リーリエのしんじゅ'),
   _op('PRIZE_MOD', delta=-1, filter='prefix:莉莉艾'))
_t('tool-00143', 1, ('竹蘭的力量負重', "Cynthia's Power Weight", 'シロナのパワーウエイト'),
   _op('MAX_HP', delta=70, scope='attached', filter='prefix:竹蘭'))
_t('tool-00144', 1, ('猛攻手鐲', '勇敢臂環', 'Brave Bangle', 'ブレイブバングル'),
   _op('DAMAGE_BOOST', amount=30, scope='attached', target_filter='ex',
       filter='no_rule_box'))
_t('tool-00145', 2, ('龐克頭盔', 'Punk Helmet', 'パンクメット'),
   _op('ON_DAMAGED_COUNTERS', count=4))
_t('tool-00146', 2, ('神聖護符', 'Sacred Charm', 'せいなるおまもり'),
   _op('DAMAGE_REDUCTION', amount=30, scope='attached'))
_t('tool-00147', 1, ('電氣球', 'Light Ball', 'でんきだま'),
   _op('DAMAGE_BOOST', amount=50, scope='attached', filter='name_contains:皮卡丘',
       target_filter='ex'))
_t('tool-00148', 2, ('渾厚鱗片', '厚鱗片', 'Thick Scale', 'ぶあついうろこ'),
   _op('DAMAGE_REDUCTION', amount=50, scope='attached', filter='type:Dragon'))
_t('tool-00149', 2, ('火箭隊的催眠裝置', "Team Rocket's Hypnotizer", 'ロケット団のさいみん装置'),
   _op('UNSUPPORTED', clause='on damaged condition', reason='needs_op', source='trainer', index=0))
_t('tool-00150', 2, ('逆境保險', 'Adversity Policy', '逆境ほけん'),
   _op('ON_DAMAGED_DRAW', count=3))
_t('tool-00151', 2, ('核心記憶碟', '核心記憶體', 'Core Memory', 'コアメモリ'),
   _op('UNSUPPORTED', clause='tail attack', reason='needs_op', source='trainer', index=0))
_t('tool-00152', 2, ('豪邁炸彈', '豪快炸彈', 'Tremendous Bomb', 'ごうかいボム'),
   _op('ON_DAMAGED_COUNTERS', count=12, discard_self=True))
_t('tool-00153', 2, ('重試徽章', 'Backtrack Badge', 'リトライバッジ'),
   _op('UNSUPPORTED', clause='reroll coins', reason='needs_op', source='trainer', index=0))
_t('tool-00154', 2, ('訂製背心', '特製背心', 'Custom Vest', 'とくちゅうチョッキ'),
   _op('DAMAGE_REDUCTION', amount=60, scope='attached', filter='!mega_ex',
       attacker_filter='mega_ex'))
_t('tool-00155', 2, ('超級烈空坐帽子', '超級烈空坐帽', 'Mega Rayquaza Cap', 'メガレックウザキャップ'),
   _op('UNSUPPORTED', clause='tail attack', reason='needs_op', source='trainer', index=0))
_t('tool-00156', 3, ('牽絆披帶', '牽絆腰帶', 'Bond Sash'),
   _op('ON_KO_SEARCH', count=1, filter='mega_ex'))

# --- 3.4 Stadiums (37) ---------------------------------------------------
_s('stadium-00078', 2, ('樂園度假地', '天堂度假村', 'Paradise Resort', 'パラダイスリゾート'), None,
   _op('RETREAT_COST', delta=-1, scope='both_board', filter='name:可達鴨'))
_s('stadium-00079', 1, ('全金屬實驗室', 'Full Metal Lab', 'フルメタルラボ'), None,
   _op('DAMAGE_REDUCTION', amount=30, scope='both_board', filter='type:Metal'))
_s('stadium-00080', 2, ('危險密林', 'Perilous Jungle', '危険な密林'), None,
   _op('POISON_COUNTERS', delta=2, filter='!type:Darkness'))
_s('stadium-00081', 1, ('居民會館', 'Community Center', '公民館'),
   _op('HEAL', amount=10, target='own_board', when={'played_supporter': True}), )
_s('stadium-00082', 1, ('祭典會場', 'Festival Grounds', 'お祭り会場'), None,
   _op('CONDITION_IMMUNITY'))
_s('stadium-00083', 1, ('阻礙之塔', '阻塞塔', 'Jamming Tower', 'ジャミングタワー'), None,
   _op('TOOL_JAM'))
_s('stadium-00084', 1, ('中立中心', 'Neutralization Zone', 'ニュートラルセンター'), None,
   _op('PREVENT_EX_DAMAGE', stage='all'))
_s('stadium-00085', 1, ('夜間學院', 'Academy at Night', 'Night Academy', '夜のアカデミー'),
   _op('PUT_HAND_ON_TOP', count=1), )
_s('stadium-00086', 1, ('壯偉碩木', '偉大之樹', 'Grand Tree', '偉大な大樹'),
   _op('EVOLVE_FROM_DECK', filter='stage1', chain=True), )
_s('stadium-00087', 1, ('零之大空洞', 'Area Zero Underdepths', 'ゼロの大空洞'), None,
   _op('BENCH_LIMIT', limit=8, requires='tera'))
_s('stadium-00088', 1, ('激動競技場', 'Lively Stadium', 'エキサイトスタジアム'), None,
   _op('MAX_HP', delta=30, scope='both_board', filter='basic'))
_s('stadium-00089', 1, ('引力山岳', '重力山', 'Gravity Mountain', 'グラビティーマウンテン'), None,
   _op('MAX_HP', delta=-30, scope='both_board', filter='stage2'))
_s('stadium-00090', 1, ('N的城堡', "N's Castle", 'Nの城'), None,
   _op('RETREAT_COST', absolute=0, scope='both_board', filter='prefix:N'))
_s('stadium-00091', 1, ('釀光市', 'Levincia', 'ハッコウシティ'),
   _op('RECOVER_DISCARD', filter='basic_energy:Lightning', count=2, destination='hand'), )
_s('stadium-00092', 1, ('化朗鎮', 'Postwick', 'ハロンタウン'), None,
   _op('DAMAGE_BOOST', amount=30, scope='both_board', filter='prefix:赫普'))
_s('stadium-00093', 1, ('尖釘鎮道館', 'Spikemuth Gym'),
   _search('prefix:瑪俐'), )
_s('stadium-00094', 1, ('石之洞窟', '花崗岩洞窟', 'Granite Cave'), None,
   _op('DAMAGE_REDUCTION', amount=30, scope='both_board', filter='prefix:大吾'))
_s('stadium-00095', 1, ('火箭隊的監視塔', "Team Rocket's Watchtower", 'ロケット団の監視塔'), None,
   _op('UNSUPPORTED', clause='ability jam', reason='needs_op', source='trainer', index=0))
_s('stadium-00096', 1, ('火箭隊的工廠', "Team Rocket's Factory", 'ロケット団のファクトリー'),
   _op('DRAW', count=2), )
_s('stadium-00097', 1, ('活力森林', '活力之森', 'Forest of Vitality', '活力の森'), None,
   _op('UNSUPPORTED', clause='evolve turn one', reason='needs_op', source='trainer', index=0))
_s('stadium-00098', 1, ('衝浪海灘', 'Surfing Beach', 'なみのりビーチ'),
   _op('SWITCH_OWN_ACTIVE', element='Water'), )
_s('stadium-00099', 1, ('神秘花園', 'Mystery Garden', 'ミステリーガーデン'),
   _op('DISCARD_COST_THEN_SEARCH', count=1, filter='energy',
       then=_op('DRAW_UNTIL', count_by_board_filter='type:Psychic')), )
_s('stadium-00100', 2, ('險惡廢墟', '危險廢墟', 'Risky Ruins', '危ない廃墟'), None,
   _op('UNSUPPORTED', clause='on play basic counters', reason='needs_op', source='trainer', index=0))
_s('stadium-00101', 2, ('對戰圓形競技場', '對戰競技場', 'Battle Cage', 'バトルコロシアム'), None,
   _op('PROTECT_BENCH', scope='all'))
_s('stadium-00102', 3, ('暈眩山谷', '眩暈山谷', 'Dizzying Valley', 'めまいの谷'), None,
   _op('UNSUPPORTED', clause='confusion persists', reason='needs_op', source='trainer', index=0))
_s('stadium-00103', 2, ('夜間礦山', 'Nighttime Mine', '夜の鉱山'), None,
   _op('ATTACK_COST_INCREASE', amount=1, scope='both_board', filter='tera'))
_s('stadium-00104', 2, ('密阿雷市', 'Lumiose City', 'ミアレシティ'),
   _seq(_search('basic', destination='bench', count=1), _op('END_TURN')), )
_s('stadium-00105', 2, ('昂主花葉蒂', '安潔花葉蒂', 'Ange Floette', 'アンジュフラエッテ'), None,
   _op('MAX_HP', delta=150, scope='both_board', filter='name:超級花葉蒂ex'))
_s('stadium-00106', 2, ('稜鏡塔', 'Prism Tower', 'プリズムタワー'),
   _op('DISCARD_COST_THEN_SEARCH', count=2, filter='any', then=_op('DRAW', count=1)), )
_s('stadium-00107', 2, ('化石採掘場', 'Fossil Quarry', '化石採掘場'),
   _op('SEARCH_DECK', filter='item,name_contains:陳舊的', count=2, destination='bench'), )
_s('stadium-00108-l', 2, ('傳說的海溝', '傳說海溝', 'Legendary Trench'),
   None, _op('UNSUPPORTED', clause='heal doubled', reason='needs_op', source='trainer', index=0))
_s('stadium-00108-r', 2, ('傳說的海溝', '傳說海溝', 'Legendary Trench'),
   None, _op('UNSUPPORTED', clause='heal doubled', reason='needs_op', source='trainer', index=0))
_s('stadium-00109-l', 2, ('傳說的山頂', '傳說山頂', 'Legendary Summit'),
   None, _op('PRIZE_MOD', delta=-1, filter='type:Colorless'))
_s('stadium-00109-r', 2, ('傳說的山頂', '傳說山頂', 'Legendary Summit'),
   None, _op('PRIZE_MOD', delta=-1, filter='type:Colorless'))
_s('stadium-00110-l', 2, ('傳說的熔岩洞', '傳說熔岩洞', 'Legendary Pyroduct'),
   None, _op('UNSUPPORTED', clause='ability jam', reason='needs_op', source='trainer', index=0))
_s('stadium-00110-r', 2, ('傳說的熔岩洞', '傳說熔岩洞', 'Legendary Pyroduct'),
   None, _op('UNSUPPORTED', clause='ability jam', reason='needs_op', source='trainer', index=0))
_s('stadium-00111', 3, ('戰鬥體育場', '戰鬥競技場', 'Fight Arena'),
   _op('HEAL', amount=20, target='own_board', filter='plain_pokemon'), )

# --- 3.5 Special Energy (17, engine `energy.py` integration) -------------
_e('energy-00053', 1, ('薄霧能量', 'Mist Energy', 'ミストエネルギー'),
   {'kind': 'mist', 'provides': 'Colorless', 'passives': [_op('CONDITION_IMMUNITY')]})
_e('energy-00054', 1, ('新衝天能量', '新上級能量', 'Neo Upper Energy', 'ネオアッパーエネルギー'),
   {'kind': 'neo_upper', 'provides': 'Colorless'})
_e('energy-00055', 1, ('回力鏢能量', 'Boomerang Energy', 'ブーメランエネルギー'),
   {'kind': 'boomerang', 'provides': 'Colorless'})
_e('energy-00056', 1, ('古舊能量', 'Legacy Energy', 'レガシーエネルギー'),
   {'kind': 'legacy', 'provides': 'BASIC_TYPES',
    'passives': [_op('PRIZE_MOD', delta=-1)]})
_e('energy-00057', 1, ('富裕能量', 'Enriching Energy', 'リッチエネルギー'),
   {'kind': 'enriching', 'provides': 'Colorless', 'passives': [_op('DRAW', count=4)]})
_e('energy-00058', 1, ('扣殺能量', 'Spiky Energy', 'スパイクエネルギー'),
   {'kind': 'spiky', 'provides': 'Colorless',
    'passives': [_op('ON_DAMAGED_COUNTERS', count=2)]})
_e('energy-00059', 1, ('火箭隊能量', "Team Rocket's Energy", 'ロケット団エネルギー'),
   {'kind': 'tr_energy', 'provides': {'Psychic', 'Darkness'}})
_e('energy-00060', 1, ('燃火能量', 'Ignition Energy', 'イグニッションエネルギー'),
   {'kind': 'ignition', 'provides': 'Colorless'})
_e('energy-00061', 1, ('稜鏡能量', '稜柱能量', 'Prism Energy', 'プリズムエネルギー'),
   {'kind': 'prism', 'provides': 'BASIC_TYPES'})
_e('energy-00062', 2, ('增強【草】能量', '生長草能量', 'Growing Grass Energy', 'グロウ草エネルギー'),
   {'kind': 'growing_grass', 'provides': 'Grass',
    'passives': [_op('MAX_HP', delta=20, filter='type:Grass')]})
_e('energy-00063', 2, ('感應【超】能量', '心靈感應超能量', 'Telepathic Psychic Energy', 'テレパス超エネルギー'),
   {'kind': 'telepathic', 'provides': 'Psychic',
    'passives': [_op('SEARCH_DECK', filter='basic,type:Psychic', count=2, destination='bench')]})
_e('energy-00064', 2, ('硬岩【鬥】能量', '岩石鬥能量', 'Rocky Fighting Energy', 'ロック闘エネルギー'),
   {'kind': 'rocky_fighting', 'provides': 'Fighting'})
_e('energy-00065', 2, ('燃料【火】能量', '硝基炎能量', 'Nitro Fire Energy', 'ニトロ炎エネルギー'),
   {'kind': 'nitro_fire', 'provides': 'Fire'})
_e('energy-00066', 2, ('泡沫【水】能量', '泡沫水能量', 'Bubbly Water Energy', 'バブル水エネルギー'),
   {'kind': 'bubbly_water', 'provides': 'Water',
    'passives': [_op('CONDITION_IMMUNITY', filter='type:Water')]})
_e('energy-00067', 2, ('磁鐵【鋼】能量', '磁力鋼能量', 'Magnetic Metal Energy', 'マグネット鋼エネルギー'),
   {'kind': 'magnetic_metal', 'provides': 'Metal',
    'passives': [_op('RETREAT_COST', absolute=0, filter='type:Metal')]})
_e('energy-00068', 2, ('伏特【雷】能量', '伏特雷能量', 'Voltaic Lightning Energy', 'ボルト雷エネルギー'),
   {'kind': 'voltaic_lightning', 'provides': 'Lightning',
    'passives': [_op('DAMAGE_BOOST', amount=20, filter='type:Lightning')]})
_e('energy-00069', 2, ('暗影【惡】能量', '暗影惡能量', 'Shadowy Darkness Energy', 'シャドー悪エネルギー'),
   {'kind': 'shadowy_darkness', 'provides': 'Darkness',
    'passives': [_op('PROTECT_BENCH', scope='attached', filter='type:Darkness')]})

# --------------------------------------------------------------------------
# Ability / attack name overrides (highest priority, language-independent)
# --------------------------------------------------------------------------

_HIJ_ABILITY_ROWS: list[tuple[tuple[str, ...], Json]] = []
_HIJ_ATTACK_ROWS: list[tuple[tuple[str, ...], Json]] = []


def _ab(names: tuple[str, ...], step: Json) -> None:
    _HIJ_ABILITY_ROWS.append((names, step))


def _atk(names: tuple[str, ...], modifiers: list[Json], effects: list[Json]) -> None:
    _HIJ_ATTACK_ROWS.append((names, {'modifiers': list(modifiers), 'effects': list(effects)}))


# Exact user-battle abilities.
_ab(('殺手鐧捕捉', 'おくのてキャッチ', 'おくのて'),
    _op('SEARCH_DECK', filter='supporter', count=1, destination='hand',
        trigger='bench', optional=True, once_family='okunote', reveal=True, shuffle=True))
_ab(('腎上腺腦力', 'Adrena-Brain', 'アドレナブレイン'),
    _op('MOVE_COUNTERS', limit=3, from_scope='own_board', to_scope='opponent_any',
        when={'attached_energy': 'Darkness'}))
_ab(('重啟', 'Restart', 'リスタート'),
    _op('DRAW_UNTIL', count=3))
_ab(('花之帷幕', '花之帷幔', 'Flower Curtain', 'フラワーカーテン'),
    _op('PROTECT_BENCH', scope='no_rule'))
_ab(('咒詛炸彈', 'Cursed Blast', 'Curse Bomb', 'カースドボム', 'のろいのボム'),
    _op('SELF_KO_PLACE_COUNTERS', count=13, target='opponent_any'))
_ab(('偵查指令', '偵察指令', 'Recon Directive', 'Radar', 'ていさつしれい', '空気メール', '空氣郵件'),
    _op('LOOK_TOP', count=2, take=1, rest='bottom'))
_ab(('沸騰鬥志', 'Seething Spirit', '爆熱傳導', 'たぎるとうし', 'シージングスピリット'),
    _op('ATTACH_ENERGY_FROM_DECK', zone='discard', filter='basic_energy', count=1))
_ab(('搜尋寶石', 'Jewel Seeker', 'Gem Search', 'ジュエルサーチ'),
    _op('SEARCH_DECK', filter='trainer', count=2, destination='hand', trigger='evolve',
        optional=True, when={'tera_in_play': True}, reveal=True, shuffle=True))
_ab(('風扇呼喚', '粉絲呼喚', 'Fan Call', 'ファンコール'),
    _op('SEARCH_DECK', filter='pokemon,hp_max:100,type:Colorless', count=3, destination='hand',
        optional=True, once_family='fan_call', when={'first_turn': True}, reveal=True, shuffle=True))
_ab(('集客', '吸引顧客', 'Attract Customers', 'Hospitality', 'きゃくよせ', 'ハピネス'),
    _op('LOOK_TOP', count=6, take=1, filter='supporter', rest='shuffle',
        active_only=True, reveal=True))
_ab(('精神擁抱', 'Psychic Embrace', 'サイコエンブレイス'),
    _op('ATTACH_ENERGY_FROM_DECK', zone='discard', filter='basic_energy:Psychic',
        count=1, target_type='Psychic', any_board=True, unlimited=True, required=True,
        damage_counters_on_target=2, prevent_ko_target=True))
_ab(('碧綠之舞', 'Teal Dance', 'みどりのまい'),
    _seq(_op('ATTACH_ENERGY_FROM_DECK', zone='hand', filter='basic_energy:Grass',
              count=1, self_only=True),
         _op('DRAW', count=1)))
_ab(('礎石之勢', 'Cornerstone Stance'),
    _op('PREVENT_EX_DAMAGE', stage='all'))
_ab(('尾甲', 'Tail Armor'), _op('PREVENT_EX_DAMAGE', stage='Basic'))
_ab(('天空徑線', 'Skyliner'), _op('FREE_BASIC_RETREAT'))
_ab(('勤奮之心', 'Resolute Heart'), _op('SURVIVE_FULL_HP'))
_ab(('合金建造', 'Assemble Alloy', 'ごうきんビルド'),
    _op('ATTACH_ENERGY_FROM_DECK', zone='discard', filter='basic_energy:Metal',
        count=2, target_type='Metal', any_board=True, trigger='evolve', optional=True))
_ab(('咒詛炸彈小',), _op('SELF_KO_PLACE_COUNTERS', count=5, target='opponent_any'))
_ab(('扭轉乾坤', 'Flip the Script', 'Reversal', 'さかてにとる', 'ぎゃくてん'),
    _op('DRAW', count=3, once_family='reversal', when={'own_ko_last_turn': True}))
_ab(('鬆口氣', 'Relax', 'いきぬき'),
    _op('PRIZE_MOD', delta=-1, when={'board_name_contains': '桃歹郎ex'}))
_ab(('支配鎖鏈', 'Subjugating Chains', 'Dominating Chain', 'しはいのくさり', 'ドミネートチェイン'),
    _op('SWITCH_OWN_ACTIVE', filter='type:Darkness', exclude_name='桃歹郎ex',
        once_family='dominate_chain',
        then=_op('APPLY_CONDITION', condition='Poisoned', target='self_active')))
_ab(('毛象搬運', 'Mammoth Haul'),
    _search('pokemon', count=1, reveal=True, shuffle=True))
_ab(('幸福切換', 'Blissful Switch'),
    _op('MOVE_ENERGY', count=1, filter='basic_energy', from_zone='own_board', to_zone='own_board'))
_ab(('老練招式', 'Seasoned Skill'),
    _op('PRIZE_COST_REDUCTION'))
_ab(('虹色DNA', 'Rainbow DNA'), _op('UNSUPPORTED', clause='evo leap', reason='needs_op',
      source='ability', index=0))
_ab(('璀璨鱗片', 'Brilliant Scales'), _op('PREVENT_EX_DAMAGE', stage='all'))
_ab(('藏青浪濤', 'Navy Wave'), _op('PIERCE_EFFECTS'))
_ab(('懶怠個性', 'Lazy Personality', 'Born to Slack'),
    _op('ATTACK_GUARD', min_board_match=1, filter='ex', scope='opponent_board'))
_ab(('侵蝕詛咒', 'Eroding Curse'), _op('UNSUPPORTED', clause='attach event counters',
      reason='needs_op', source='ability', index=0))
_ab(('融合為雪', 'Snowwish'), _op('UNSUPPORTED', clause='supporter effect immune',
      reason='needs_op', source='ability', index=0))
_ab(('必殺手裡劍', 'Deadly Shuriken'),
    _op('DISCARD_COST_THEN_SEARCH', count=1, filter='basic_energy:Water', active_only=True,
        then=_op('PLACE_COUNTERS', count=6, target='opponent_any')))
_ab(('經驗法則', 'Fieldwork'), _op('ATTACH_ENERGY_FROM_DECK', zone='hand', filter='basic_energy:Fighting',
      count=2, self_only=True, trigger='bench', optional=True))
_ab(('沉雪', 'Snow Dweller'), _op('DISCARD_STADIUM', trigger='bench', optional=True))
_ab(('悉心治癒', 'Tender Heal'), _op('HEAL', amount=30, target='own_active', trigger='bench',
      optional=True, cure=True))
_ab(('臨場背負', 'Scavenge'), _op('SEARCH_DECK', filter='tool', count=1, destination='hand',
      trigger='bench', optional=True, reveal=True, shuffle=True))
_ab(('狂挖', 'Digging Frenzy'), _op('MILL', count=3, target='self', trigger='bench', optional=True))
_ab(('突然削退', 'Sudden Loss'), _op('MILL', count=1, target='opponent', trigger='bench',
      optional=True))
_ab(('迅速游標', 'Rapid Vernier'), _op('SWAP_SELF_ACTIVE', trigger='bench', optional=True))
_ab(('威迫目光', 'Glare'), _op('ITEM_LOCK_PASSIVE', while_active=True))
_ab(('爆大身軀', 'Big Body'), _op('STADIUM_LOCK_PASSIVE', while_active=True))

# Flagship H/I/J Trainer's Pokémon, Mega ex & top-meta abilities.
_ab(('龐克練肌', 'Punk Up', 'パンクアップ'),
    _op('ATTACH_ENERGY_FROM_DECK', zone='deck', filter='basic_energy:Darkness', count=5,
        target_filter='prefix:瑪俐', any_board=True, trigger='evolve', optional=True))
_ab(('電氣流', 'Electric Streamer', 'エレキストリーマー'),
    _op('ATTACH_ENERGY_FROM_DECK', zone='hand', filter='basic_energy:Lightning', count=1,
        target_filter='prefix:奇樹', any_board=True, unlimited=True, required=True))
_ab(('極低溫', '極寒冷', 'Super Cold', 'きょくていおん'),
    _op('ATTACH_ENERGY_FROM_DECK', zone='hand', filter='basic_energy:Water', count=1,
        any_board=True, unlimited=True, required=True))
_ab(('閃光抽出', 'Flashing Draw', 'フラッシュドロー'),
    _op('DISCARD_SELF_ENERGY', count=1, filter='basic_energy:Lightning',
        then=_op('DRAW_UNTIL', count=6)))
_ab(('妖精領域', 'Fairy Zone', 'フェアリーゾーン'),
    _op('WEAKNESS_OVERRIDE', target_type='Dragon', new_weakness='Psychic',
        multiplier=2, scope='opponent_board'))
_ab(('邀請眨眼', 'Inviting Wink', 'おさそいウインク'),
    _op('BENCH_FROM_OPP_HAND', filter='basic', trigger='evolve', optional=True))
_ab(('力量抑制者', 'Power Saver', 'パワーセーバー'),
    _op('ATTACK_GUARD', min_board_match=4, filter='prefix:火箭隊', scope='own_board'))
_ab(('亂咬', 'Biting Spree', 'Kamikaze Bite', 'かみつきまわる'),
    _op('PLACE_COUNTERS', count=2, targets=2, target='opponent_any', trigger='evolve', optional=True))
_ab(('充能', '充電', '蓄能', 'Charging Up', 'Charge Up', 'チャージアップ'),
    _op('ATTACH_ENERGY_FROM_DECK', zone='discard', filter='basic_energy', count=1,
        self_only=True))
_ab(('揚沙', 'Sand Stream', 'すなおこし'),
    _op('CHECKUP_COUNTERS', count=2, scope='opponent_board', filter='basic', while_active=True))
_ab(('抵抗之幕', 'Resilient Veil', 'レジストヴェール'),
    _op('EFFECT_IMMUNITY_AURA', scope='own_board', filter='basic,prefix:火箭隊'))
_ab(('交易', 'Trade', 'とりひき'),
    _op('DISCARD_DRAW', filter='any', count=2))
_ab(('大方', '大胃王', 'Extra Helping', 'ふとっぱら'),
    _op('DAMAGE_BOOST', amount=30, scope='own_board', filter='prefix:赫普', stackable=False))
_ab(('挑戰角擊', '瞬擊', 'Defiant Horn', 'Instant Charge', 'チャレンジホーン', 'しゅんげき'),
    _op('SWITCH_OPPONENT_ACTIVE', trigger='evolve', optional=True))
_ab(('輝煌聲援', '光榮聲援', 'Glory Cheer', 'グローリーエール'),
    _op('DAMAGE_BOOST', amount=30, scope='own_board', filter='prefix:竹蘭'))
_ab(('王者呼聲', "Champion's Call", 'おうじゃのよびごえ'),
    _search('pokemon,prefix:竹蘭', count=1, destination='hand', reveal=True, shuffle=True))
_ab(('金色火焰', 'Golden Flame', 'こんじきのほのお'),
    _op('ATTACH_ENERGY_FROM_DECK', zone='hand', filter='basic_energy:Fire', count=2,
        target_filter='prefix:阿響', bench=True, together=True, optional=True))
_ab(('旅途牽絆', 'Bond of Adventure', 'たびのきずな'),
    _search('name_contains:阿響的冒險', count=1, destination='hand', reveal=True, shuffle=True))
_ab(('エクスブート', 'X-Boot', 'X啟動', '超極啟動'),
    _seq(_op('ATTACH_ENERGY_FROM_DECK', zone='deck', filter='basic_energy:Psychic', count=1,
             target_filter='type:Psychic|type:Metal', any_board=True, optional=True, shuffle=False),
         _op('ATTACH_ENERGY_FROM_DECK', zone='deck', filter='basic_energy:Metal', count=1,
             target_filter='type:Psychic|type:Metal', any_board=True, optional=True, shuffle=True)))
_ab(('貪慾點餐', 'Greedy Order', 'よくばりオーダー'),
    _op('RECOVER_DISCARD', filter='name_contains:派帕的三明治', count=2, destination='hand',
        trigger='evolve', optional=True))
_ab(('動人香氣', '麗質清香', 'Lovely Fragrance', 'うるわしのかおり'),
    _op('HEAL', amount=30, target='own_all'))
_ab(('冰冷之帳', 'Freezing Shroud', 'いてつくとばり'),
    _op('CHECKUP_COUNTERS', count=1, scope='both_board', requires_ability=True, exclude_name='雪妖女'))
_ab(('深度下潛', 'Dive Down', 'ふかくもぐる'),
    _op('SELF_BENCH_SAFE'))
_ab(('重步跳躍', 'Patter-Step', 'バタあしジャンプ'),
    _op('SELF_TO_TOP_DECK', mill_bottom=1, when={'bench_only': True}))
_ab(('不眠', 'Insomnia', 'ふみん'),
    _op('CONDITION_IMMUNITY', condition='Asleep'))
_ab(('寂寞眼神', 'Lonely Eyes'),
    _op('DAMAGE_REDUCTION', amount=20, scope='attached', while_active=True))
_ab(('戰慄寒氣', '戰慄寒冷', 'Shivery Chill', 'わななくれいき'),
    _search('basic_energy:Water', count=2, destination='hand', active_only=True,
            optional=True, reveal=True, shuffle=True))
_ab(('紅利硬幣', '硬幣獎勵', 'Coin Bonus', 'ボーナスコイン'),
    _op('DRAW', count=1, active_bonus=1))
_ab(('腎上腺力量', 'Adrena-Power', 'アドレナパワー'),
    _op('MAX_HP', delta=100, damage_boost=100, when={'attached_energy': 'Darkness'}))
_ab(('熟成充能', 'Ripening Charge', 'じゅくせいチャージ'),
    _op('ATTACH_ENERGY_FROM_DECK', zone='hand', filter='basic_energy:Grass', count=1,
        any_board=True, heal_target=30))
_ab(('振翅高飛', 'Buzzing Boost', 'Buzz Boost', 'はばたく'),
    _op('ATTACH_ENERGY_FROM_DECK', zone='deck', filter='basic_energy:Grass', count=3,
        self_only=True, trigger='promote', optional=True))
_ab(('鈷藍指令', 'Cobalt Command', 'コバルトコマンド'),
    _op('DAMAGE_BOOST', amount=20, scope='own_board', filter='future',
        exclude_name='鐵頭殼ex'))
_ab(('使者衝刺', '跑腿衝刺', 'Run Errand', 'おつかいダッシュ'),
    _op('DRAW', count=2, active_only=True, once_family='run_errand'))
_ab(('天空搬運', '天空運送', 'Sky Carry', 'スカイキャリー'),
    _op('SWITCH_OWN_ACTIVE'))
_ab(('影藏', '隱影', 'Shadow Hiding', 'かげかくし'),
    _op('PRIZE_MOD', delta=-1, scope='own_board', filter='type:Darkness',
        from_ex=True, stackable=False))
_ab(('日光轉移', 'Solar Transfer', 'ソーラートランス'),
    _op('MOVE_ENERGY', filter='basic_energy:Grass', count=0, any_amount=True,
        from_zone='own_board', to_zone='own_board', unlimited=True))
_ab(('鑽石膜', '鑽石塗層', 'Diamond Coat', 'ダイヤコート'),
    _op('DAMAGE_REDUCTION', amount=30, scope='attached'))
_ab(('咒縛火焰', '咒縛之炎', 'Cursed Flame', 'じゅばくのほのお'),
    _op('RETREAT_COST', delta=1, scope='opponent_active'))
_ab(('霸者咆哮', 'Sovereign Roar', 'はしゃのほうこう'),
    _op('LOOK_TOP', count=4, take=1, filter='basic_energy', rest='bottom',
        destination='attach_self', trigger='bench', optional=True))
_ab(('神秘石居', 'Mysterious Rock Inn'),
    _op('PREVENT_EX_DAMAGE', stage='all'))
_ab(('密林之軀', 'Thicket Body'),
    _op('DAMAGE_REDUCTION', amount=30, scope='attached'))

# Exact user-battle attacks.
_atk(('夾尾巴逃跑', 'しっぽをまく', 'Tail Slap'),
     [], [_op('RETURN_SELF_ALL')])
_atk(('精神歪曲', 'Psychic Displacement', 'サイコシフト'),
     [], [_op('APPLY_CONDITION', condition='Confused', target='opponent_active')])
_atk(('癢癢花粉', '瘙痒花粉', 'Itchy Pollen', 'むずむずかふん'),
     [], [_op('ITEM_LOCK', expires='opponent_next_turn')])
_atk(('幻影奇襲', 'Phantom Dive', 'ファントムダイブ'),
     [], [_op('PLACE_COUNTERS', count=6, bench=True, distribute=True)])
_atk(('噴射頭擊', 'Draco Headbutt'), [], [])
_atk(('龍之頭擊', 'Drakloak Headbutt'), [], [])
_atk(('Smolder-sault', 'スマッシュサルト'),
     [], [_op('ATTACK_LOCK', all=True)])
_atk(('踢飛', 'Kick Away'), [], [])
_atk(('影子束縛', 'Shadow Bind'), [], [_op('RETREAT_LOCK')])
_atk(('尾鞭',), [], [])
_atk(('咒怨一下',), [], [])
_atk(('咬住',), [], [])
_atk(('萬葉陣雨', 'Raz Leaf'), [], [])
_atk(('惡劣光束', 'Dirge Beam'), [], [_op('BENCH_DAMAGE', count=1, bench=True, amount=30)])
_atk(('雷擊石', 'Shocking Stone'), [], [_op('DISCARD_ALL_ENERGY'),
      _op('ITEM_LOCK', expires='opponent_next_turn')])
_atk(('絕叫', 'Scream'), [], [_op('SUPPORTER_LOCK', expires='opponent_next_turn')])
_atk(('黃玉伏特', 'Topaz Bolt'), [], [_op('ENERGY_DISCARD', count=3)])
_atk(('血月', 'Blood Moon'), [], [_op('ATTACK_LOCK', all=True)])
_atk(('報恩', 'Return'), [], [_op('DRAW_UNTIL', count=6)])
_atk(('三重冰霜', 'Triple Frost'), [], [_op('ENERGY_DISCARD', count=2)])
_atk(('萬花扯幕',), [], [])


# --------------------------------------------------------------------------
# Public exports: exact §3 interface of shared-op-contract.md.
# All dict keys are `catalog.normalized()` names so lookups are language and
# punctuation independent.  Energy metadata is kept in a private table because
# special-energy integration lives in the engine-core worktree (`energy.py`).
# --------------------------------------------------------------------------

def _walk_steps(node: Any) -> Any:
    """Yield every nested dict that carries an ``op`` key (depth-first)."""
    if isinstance(node, dict):
        if 'op' in node:
            yield node
        for value in node.values():
            yield from _walk_steps(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _walk_steps(value)
    elif hasattr(node, 'modifiers') and hasattr(node, 'effects'):
        yield from _walk_steps(node.modifiers)
        yield from _walk_steps(node.effects)


def _supported_in_tree(node: Any) -> bool:
    return any(isinstance(step, dict) and step.get('op')
               and step.get('op') != 'UNSUPPORTED'
               for step in _walk_steps(node))


def _unsupported_from_steps(node: Any, source: str, key: str, name: str) -> list[Json]:
    """Convert ``UNSUPPORTED`` op markers into observable clause objects."""
    out: list[Json] = []
    for step in _walk_steps(node):
        if isinstance(step, dict) and step.get('op') == 'UNSUPPORTED':
            out.append(_clause(
                source,
                int(step.get('index', 0)),
                step.get('label') or name or str(key or ''),
                step.get('clause') or step.get('text') or step.get('reason') or '',
                step.get('reason') or 'needs_op'))
    return out


def _json_safe_energy(meta: Json) -> Json:
    out = dict(meta)
    if isinstance(out.get('provides'), (set, frozenset, list, tuple)):
        out['provides'] = sorted(str(p) for p in out['provides'])
    return out


_HIJ_TRAINERS_BUILT: dict[str, Json] = {}
_HIJ_TRAINER_BY_KEY: dict[str, Json] = {}
for _key, _tier, _names, _step in _HIJ_TRAINER_ROWS:
    for _name in _names:
        _HIJ_TRAINERS_BUILT[normalized(_name)] = _step
    _HIJ_TRAINER_BY_KEY[normalized(_key)] = _step
HIJ_TRAINERS: dict[str, Json] = _HIJ_TRAINERS_BUILT

_HIJ_TOOLS_BUILT: dict[str, list[Json]] = {}
_HIJ_TOOL_BY_KEY: dict[str, list[Json]] = {}
for _key, _tier, _names, _steps in _HIJ_TOOL_ROWS:
    _tool_steps = list(_steps)
    for _name in _names:
        _HIJ_TOOLS_BUILT[normalized(_name)] = _tool_steps
    _HIJ_TOOL_BY_KEY[normalized(_key)] = _tool_steps
HIJ_TOOLS: dict[str, list[Json]] = _HIJ_TOOLS_BUILT

_HIJ_STADIUMS_BUILT: dict[str, dict[str, Any]] = {}
_HIJ_STADIUM_BY_KEY: dict[str, dict[str, Any]] = {}
for _key, _tier, _names, _meta in _HIJ_STADIUM_ROWS:
    _stadium_meta = {'active': _meta.get('active'),
                     'passives': list(_meta.get('passives') or [])}
    for _name in _names:
        _HIJ_STADIUMS_BUILT[normalized(_name)] = _stadium_meta
    _HIJ_STADIUM_BY_KEY[normalized(_key)] = _stadium_meta
HIJ_STADIUMS: dict[str, dict[str, Any]] = _HIJ_STADIUMS_BUILT

_HIJ_ENERGY_BUILT: dict[str, Json] = {}
_HIJ_ENERGY_BY_KEY: dict[str, Json] = {}
for _key, _tier, _names, _meta in _HIJ_ENERGY_ROWS:
    _energy_meta = _json_safe_energy(_meta)
    for _name in _names:
        _HIJ_ENERGY_BUILT[normalized(_name)] = _energy_meta
    _HIJ_ENERGY_BY_KEY[normalized(_key)] = _energy_meta

_HIJ_ABILITIES_BUILT: dict[str, Json] = {}
for _names, _step in _HIJ_ABILITY_ROWS:
    for _name in _names:
        _HIJ_ABILITIES_BUILT[normalized(_name)] = _step
HIJ_ABILITIES: dict[str, Json] = _HIJ_ABILITIES_BUILT

_HIJ_ATTACK_OVERRIDES_BUILT: dict[str, dict[str, list[Json]]] = {}
for _names, _payload in _HIJ_ATTACK_ROWS:
    _attack_payload = {'modifiers': list(_payload.get('modifiers') or []),
                       'effects': list(_payload.get('effects') or [])}
    for _name in _names:
        _HIJ_ATTACK_OVERRIDES_BUILT[normalized(_name)] = _attack_payload
HIJ_ATTACK_OVERRIDES: dict[str, dict[str, list[Json]]] = _HIJ_ATTACK_OVERRIDES_BUILT


def _card_name(row: Json, loc: Json) -> str:
    for doc in (loc, row):
        if isinstance(doc, dict):
            for field in ('name', 'zh_name', 'tw_name', 'enName', 'name_en'):
                value = doc.get(field)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return ''


def _card_text(row: Json, loc: Json) -> str:
    for doc in (loc, row):
        if isinstance(doc, dict):
            for field in ('effect_text', 'effectText', 'effect', 'text',
                          'description', 'desc'):
                value = doc.get(field)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return ''


def _lookup(nname: str, key: str, by_name: dict[str, Any],
            by_key: dict[str, Any]) -> Any:
    if nname and nname in by_name:
        return by_name[nname]
    nkey = normalized(str(key or ''))
    if nkey and nkey in by_key:
        return by_key[nkey]
    return None


def _single_or_sequence(ops: list[Json]) -> Json:
    if not ops:
        return {}
    if len(ops) == 1:
        return ops[0]
    return _op('SEQUENCE', steps=ops)


def _compile_trainer_clauses(key: str, row: Json, loc: Json,
                             label: str) -> tuple[list[Json], list[Json]]:
    """Strict zh-TW trainer-text fallback: compile every sentence or report it."""
    text = _card_text(row, loc)
    if not text:
        return [], []
    norm = _normalize_trainer_text(text)
    if not norm:
        return [], []
    guards: list[Json] = []
    ops: list[Json] = []
    unsupported: list[Json] = []
    for index, sentence in enumerate(_split_trainer_sentences(norm)):
        clause = _normalize_trainer_text(sentence)
        if not clause or clause.replace(',', '') in _TRAINER_BOILERPLATE:
            continue
        guard = _trainer_guard(clause)
        if guard is not None:
            guards.append(guard)
            continue
        step = _trainer_template(clause)
        if step is None:
            step = _tool_template(clause)
        if step is None:
            unsupported.append(_clause('trainer', index, label, clause, 'no_template'))
        else:
            ops.append(step)
    merged = _merge_trainer_ops(ops)
    if guards and merged:
        merged = _apply_trainer_guards(merged, guards)
    return merged, unsupported


def compile_trainer_text(key: str, row: Json, loc: Json,
                         trainer_type: str) -> tuple[Json, list[Json], list[Json]]:
    """Return ``(active_step, passive_steps, unsupported_clauses)``."""
    ttype = (trainer_type or '').strip().casefold()
    if ttype in ('pokémon tool', 'pokemon tool'):
        ttype = 'tool'
    elif ttype in ('special energy', 'special energy', 'specialenergy'):
        ttype = 'energy'
    name = _card_name(row, loc)
    nname = normalized(name)
    label = name or str(key or '')

    if ttype == 'tool':
        steps = _lookup(nname, key, HIJ_TOOLS, _HIJ_TOOL_BY_KEY)
        if steps is None:
            ops, unsupported = _compile_trainer_clauses(key, row, loc, label)
            return {}, [o for o in ops if _has_op(o)], unsupported
        passive_steps = list(steps)
        return {}, passive_steps, _unsupported_from_steps(
            passive_steps, 'trainer', key, label)

    if ttype == 'stadium':
        meta = _lookup(nname, key, HIJ_STADIUMS, _HIJ_STADIUM_BY_KEY)
        if meta is None:
            ops, unsupported = _compile_trainer_clauses(key, row, loc, label)
            return _single_or_sequence(ops), [], unsupported
        active = meta.get('active') or {}
        passives = list(meta.get('passives') or [])
        return active, passives, _unsupported_from_steps(
            [active] + passives, 'trainer', key, label)

    if ttype in ('energy', 'special_energy', 'specialenergy'):
        meta = _lookup(nname, key, _HIJ_ENERGY_BUILT, _HIJ_ENERGY_BY_KEY)
        if meta is None:
            return {}, [], []
        passives = list(meta.get('passives') or [])
        return {}, passives, _unsupported_from_steps(passives, 'energy', key, label)

    step = _lookup(nname, key, HIJ_TRAINERS, _HIJ_TRAINER_BY_KEY)
    if step is None:
        ops, unsupported = _compile_trainer_clauses(key, row, loc, label)
        return _single_or_sequence(ops), [], unsupported
    return step, [], _unsupported_from_steps(step, 'trainer', key, label)


def _strip_support(step: Json) -> Json:
    if isinstance(step, dict):
        step = dict(step)
        step.pop('support', None)
    return step


def _ability_prefers_text(override: Json, text_step: Json) -> bool:
    """Disambiguate same-name abilities whose numeric count varies by card."""
    def counts(node: Json) -> dict[str, set[Any]]:
        found: dict[str, set[Any]] = {}
        for step in _walk_steps(node):
            op = step.get('op') if isinstance(step, dict) else None
            if op and 'count' in step:
                found.setdefault(op, set()).add(step['count'])
        return found
    left, right = counts(override), counts(text_step)
    for op in set(left) & set(right):
        if left[op] != right[op]:
            return True
    return False


def compile_ability_text(key: str, row: Json, index: int, label: str,
                         text: str) -> tuple[Json, list[Json]]:
    """Return ``(step, unsupported_clauses)``.

    The name override always has priority, except for same-name abilities whose
    numeric count is printed on the card (e.g. Dusknoir/Dusclops 「咒詛炸彈」
    13 vs 5): the card text wins so both cards compile exactly.
    """
    nlabel = normalized(str(label or ''))
    override = HIJ_ABILITIES.get(nlabel) if nlabel else None

    if text:
        text_step, text_unsupported = _ability_from_text(key, index, label, text)
    else:
        text_step, text_unsupported = None, []

    if override is not None and text_step is not None and _ability_prefers_text(override, text_step):
        return _strip_support(text_step), text_unsupported
    if override is not None:
        return _strip_support(override), _unsupported_from_steps(
            override, 'ability', key, label)
    if text_step is not None:
        return _strip_support(text_step), text_unsupported
    return {}, []


def compile_attack_text(key: str, row: Json, index: int, name: str, text: str,
                        base_damage: int, cost: list[str]) -> tuple[list[Json], list[Json], list[Json]]:
    """Return ``(modifiers, effects, unsupported_clauses)``."""
    nname = normalized(str(name or ''))
    override = HIJ_ATTACK_OVERRIDES.get(nname) if nname else None
    if override is not None:
        modifiers = list(override.get('modifiers') or [])
        effects = list(override.get('effects') or [])
        label = name or str(key or '')
        return modifiers, effects, _unsupported_from_steps(
            modifiers + effects, 'attack', key, label)
    return _attack_from_text(key, index, name, text, base_damage, cost)


def build_support_summary(row: Json, loc: Json, trainer: Json,
                          trainer_passives: list[Json], abilities: list[Json],
                          attacks: list[Any],
                          unsupported: list[Json]) -> Json:
    """Derive the additive transparency view for one card."""
    seen: set[tuple[Any, ...]] = set()
    deduped: list[Json] = []
    for clause in (unsupported or []):
        if isinstance(clause, dict):
            sig = (clause.get('source'), clause.get('index'),
                   clause.get('label'), clause.get('text'), clause.get('reason'))
            if sig in seen:
                continue
            seen.add(sig)
        deduped.append(clause)

    supported = (_supported_in_tree(trainer)
                 or _supported_in_tree(trainer_passives)
                 or _supported_in_tree(abilities)
                 or _supported_in_tree(attacks))
    if supported:
        status = 'partial' if deduped else 'full'
    elif deduped:
        status = 'unimplemented'
    else:
        status = 'not_applicable'
    return {'status': status, 'unsupported_clauses': deduped}
