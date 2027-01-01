"""Compile contract rows to a small, closed vocabulary. Never execute card text.

Only trusted server catalog data is compiled. Unsupported clauses leave the
printed cost and base damage intact; no generic active ability for passive text.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from .catalog import normalize_energy_type, normalized
from .models import Json

try:
    from . import rules_hij as _hij
except ImportError:  # rules_hij lives on feat/hij-rules-catalog until branch merge
    _hij = None


PASSIVE_OPS = frozenset({
    'MAX_HP', 'MAX_HP_PLUS', 'MAX_HP_PER_PRIZE', 'MAX_HP_AURA',
    'RETREAT_COST', 'DAMAGE_BOOST', 'DAMAGE_REDUCTION',
    'ATTACK_COST_REDUCTION', 'ATTACK_COST_INCREASE', 'SURVIVE_FULL_HP',
    'PROTECT_BENCH', 'SELF_BENCH_SAFE', 'PREVENT_EX_DAMAGE', 'FREE_BASIC_RETREAT',
    'PRIZE_COST_REDUCTION', 'PRIZE_MOD', 'TOOL_JAM', 'BENCH_LIMIT',
    'ITEM_LOCK_PASSIVE', 'SUPPORTER_LOCK_PASSIVE', 'STADIUM_LOCK_PASSIVE',
    'CONDITION_IMMUNITY', 'EFFECT_IMMUNITY_AURA', 'POISON_COUNTERS',
    'ON_DAMAGED_COUNTERS', 'ON_DAMAGED_DRAW', 'ON_KO_SEARCH', 'ON_KO_MOVE_ENERGY',
    'END_OF_TURN_ATTACH_ENERGY', 'WEAKNESS_OVERRIDE', 'ATTACK_GUARD',
    'CHECKUP_COUNTERS', 'PIERCE_EFFECTS',
})

_MEGA_M_PREFIX_RE = re.compile(r'^M(?:\s+|[A-Z\u30a0-\u30ff\u4e00-\u9fff])')
_REMINDER_RE = re.compile(r'\[[^\]]*\]')
_MODIFIER_OPS = frozenset({
    'PRIZE_SCALING_DAMAGE', 'COIN_FLIP_BONUS_DAMAGE', 'SELF_ENERGY_DISCARD_DAMAGE',
    'SELF_COUNTER_DAMAGE', 'MILL_SCALING', 'BENCH_SCALING', 'EX_SCALING',
    'FUSION_SCALING', 'HAND_SCALING', 'COUNTER_SCALING', 'RETREAT_SCALING',
    'ENERGY_SCALING', 'BONUS', 'PIERCE_EFFECTS',
})


@dataclass(frozen=True)
class AttackFacts:
    cost: list[str]
    damage: int
    modifiers: list[Json]
    effects: list[Json]
    power: str = ''
    supported: bool = True


@dataclass(frozen=True)
class CardRuleFacts:
    trainer: Json
    trainer_type: str
    abilities: list[Json]
    attacks: list[AttackFacts]
    prize_value: int
    rule_box: bool
    ace_spec: bool
    passives: list[Json] = field(default_factory=list)
    support: Json = field(default_factory=dict)
    mega: bool = False


def rule(op: str, **params: object) -> Json:
    return {'op': op, **params}


def search(kind: str, count: int = 1, destination: str = 'hand', **kw: object) -> Json:
    return rule('SEARCH_DECK', filter=kind, count=count, destination=destination, **kw)


# Alias groups keep language- and punctuation-specific spellings out of the reducer.
_TRAINERS = [
    (('博士的研究', "Professor's Research", '博士の研究'), rule('DISCARD_HAND_DRAW', count=7)),
    (('奇樹', 'Iono', 'ナンジャモ'), rule('IONO_SHUFFLE_DRAW')),
    (('瑪俐', 'Marnie', 'マリィ'), rule('IONO_SHUFFLE_DRAW', own=5, other=4)),
    (('頭目指令', '老大的指令', "Boss's Orders", 'ボスの指令'), rule('SWITCH_OPPONENT_ACTIVE')),
    (('巢穴球', 'Nest Ball', 'ネストボール'), search('basic', destination='bench')),
    (('高級球', 'Ultra Ball', 'ハイパーボール'), rule('DISCARD_COST_THEN_SEARCH', count=2, then=search('pokemon'))),
    (('好友寶芬', 'Buddy-Buddy Poffin', 'なかよしポフィン'), search('basic70', 2, 'bench')),
    (('神奇糖果', 'Rare Candy', 'ふしぎなアメ'), rule('RARE_CANDY_EVOLVE')),
    (('寶可夢交替', 'Switch', 'ポケモンいれかえ'), rule('SWITCH_OWN_ACTIVE')),
    (('厲害釣竿', 'Super Rod', 'すごいつりざお'),
     rule('RECOVER_DISCARD', filter='pokemon_or_basic_energy', count=3, destination='deck')),
    (('夜晚擔架', '夜間擔架', 'Night Stretcher', '夜のタンカ'),
     rule('RECOVER_DISCARD', filter='pokemon_or_basic_energy', count=1)),
    (('能量輸送', '能量搜尋', 'Energy Search', 'エネルギー転送'), search('basic_energy')),
    (('能量輸送PRO', 'Energy Search Pro', 'エネルギー転送PRO'), search('basic_energy', 8, different_types=True)),
    (('能量回收', 'Energy Retrieval', 'エネルギー回収'), rule('RECOVER_DISCARD', filter='basic_energy', count=2)),
    (('傷藥', 'Potion', 'きずぐすり'), rule('HEAL', amount=30)),
    (('寶可夢中心姐姐', '寶可夢中心的姐姐', 'Pokémon Center Lady', 'ポケモンセンターのお姉さん'),
     rule('HEAL', amount=60, cure=True)),
    (('反擊捕捉器', 'Counter Catcher', 'カウンターキャッチャー'), rule('SWITCH_OPPONENT_ACTIVE', behind=True)),
    (('桌台市', '深缽鎮', 'Artazon', 'ボウルタウン'), search('plain_basic', destination='bench')),
    (('衝浪海灘', 'Surfing Beach', 'なみのりビーチ'), rule('SWITCH_OWN_ACTIVE', element='Water')),
    (('太晶珠', 'Tera Orb', 'テラスタルオーブ'), search('tera')),
    (('妮莫', 'Nemona', 'ネモ'), rule('DRAW', count=3)),
    (('莉莉艾的全力',), rule('DRAW', count=4, end_hand_limit=2)),
    (('小霞',), rule('DISCARD_COST_THEN_SEARCH', count=2, then=rule('ATTACK_BOOST', prefix='小霞的', amount=20))),
    (('豐收漁網',), rule('SEQUENCE', steps=[
        rule('RECOVER_DISCARD', filter='water_pokemon', count=3, destination='deck', optional=True),
        rule('RECOVER_DISCARD', filter='energy:Water', count=3, destination='deck', optional=True)])),
    (('赤松', 'Crispin', 'アカマツ'), search('basic_energy', 2, 'split', different_types=True)),
    (('小霞的御水技',), rule('MOVE_WATER')),
    (('莉莉艾的皮皮玩偶',), rule('PLAY_DOLL')),
    (('妮莫的背包',), rule('RECOVER_DISCARD', filter='name:妮莫', count=2)),
    (('莉莉艾', 'Lillie'), rule('DRAW_UNTIL', count=6, first=8)),
    (('莉莉艾的決意', '莉莉艾的決心', "Lillie's Determination", 'リーリエの決心'),
     rule('SHUFFLE_DRAW', count=6, six_prizes=8)),
    (('小霞的請求',), search('supporter', 3)),
    (('小霞的朝氣',), rule('ATTACH_ENERGY_FROM_DECK', filter='energy:Water', count=4, together=True, end=True)),
    (('小霞&科拿',), search('energy:Water', 3)),
    (('小茜',), rule('DRAW', count=1, bonus_name='小茜')),
    (('瑪俐的驕傲',), rule('ATTACH_ENERGY_FROM_DECK', zone='discard', filter='basic_energy', count=1, bench=True)),
    (('辛俐',), rule('LOOK_TOP', count=4, take=2)),
    (('小霞的幹勁',), rule('DISCARD_COST_THEN_SEARCH', count=1, then=rule('LOOK_TOP', count=8, take=1, shuffle=True))),
]
TRAINER_ALIASES = [names for names, _ in _TRAINERS]
TRAINERS = {normalized(n): step for aliases, step in _TRAINERS for n in aliases}

_BUILTIN_TOOL_ROWS = [
    (('氣球', 'Air Balloon', 'ふうせん'), [rule('RETREAT_COST', delta=-2, scope='attached')]),
    (('大氣球',), [rule('RETREAT_COST', absolute=0, scope='attached', filter='stage2')]),
    (('極限腰帶', 'Maximum Belt', 'マキシマムベルト'),
     [rule('DAMAGE_BOOST', amount=50, scope='attached', target_filter='ex')]),
    (('電氣球', 'Light Ball', 'でんきだま'),
     [rule('DAMAGE_BOOST', amount=50, scope='attached', filter='name_contains:皮卡丘', target_filter='ex')]),
    (('奇魯莉安',), [rule('DAMAGE_BOOST', amount=30, scope='attached', target_filter='type:Grass')]),
    (('沙奈朵',), [rule('DAMAGE_BOOST', amount=30, scope='attached', target_filter='type:Darkness')]),
    (('英雄斗篷', '英雄披風', "Hero's Cape", 'ヒーローマント'),
     [rule('MAX_HP', delta=100, scope='attached')]),
    (('勇氣護符', 'Bravery Charm', '勇気のおまもり'),
     [rule('MAX_HP', delta=50, scope='attached', filter='basic')]),
    (('竹蘭的力量負重', "Cynthia's Power Weight", 'シロナのパワーウエイト'),
     [rule('MAX_HP', delta=70, scope='attached', filter='prefix:竹蘭')]),
    (('莉莉艾的珍珠', "Lillie's Pearl", 'リーリエのしんじゅ'),
     [rule('PRIZE_MOD', delta=-1, filter='prefix:莉莉艾')]),
]
BUILTIN_TOOLS = {normalized(n): steps for aliases, steps in _BUILTIN_TOOL_ROWS for n in aliases}

_BUILTIN_STADIUM_ROWS = [
    (('阻礙之塔', '阻塞塔', 'Jamming Tower', 'ジャミングタワー'), {'active': {}, 'passives': [rule('TOOL_JAM')]}),
    (('零之大空洞', 'Area Zero Underdepths', 'ゼロの大空洞'),
     {'active': {}, 'passives': [rule('BENCH_LIMIT', limit=8, requires='tera')]}),
    (('激動競技場', 'Lively Stadium', 'エキサイトスタジアム'),
     {'active': {}, 'passives': [rule('MAX_HP', delta=30, scope='both_board', filter='basic')]}),
    (('引力山岳', '重力山', 'Gravity Mountain', 'グラビティーマウンテン'),
     {'active': {}, 'passives': [rule('MAX_HP', delta=-30, scope='both_board', filter='stage2')]}),
]
BUILTIN_STADIUMS = {normalized(n): meta for aliases, meta in _BUILTIN_STADIUM_ROWS for n in aliases}

_ABILITIES = [
    (('煉獄支配', 'Infernal Reign', 'れんごくしはい'),
     rule('ATTACH_ENERGY_FROM_DECK', filter='energy:Fire', count=3, trigger='evolve')),
    (('音速搜索', '音速搜尋', 'Quick Search', 'マッハサーチ'),
     search('any', once='quick_search', once_family='mach_search', required=True)),
    (('隱藏牌', 'Concealed Cards', 'かくしふだ'), rule('DISCARD_DRAW', filter='energy', count=2)),
    (('洗鍊', '洗練', 'Refinement'), rule('DISCARD_DRAW', filter='any', count=2)),
    (('瞬步', 'Fleet-Footed'), rule('DRAW', count=1, active_only=True)),
    (('偵查指令', '偵察指令', '空氣郵件', '空気メール'), rule('LOOK_TOP', count=2, take=1)),
    (('串聯單元', '串聯裝置', 'Tandem Unit', 'タンデムユニット'), search('lightning_basic', 2, 'bench')),
    (('重啟', 'Restart', 'リスタート'), rule('DRAW_UNTIL', count=3)),
    (('咒詛炸彈', 'Cursed Blast', 'Curse Bomb', 'カースドボム', 'のろいのボム'),
     rule('SELF_KO_PLACE_COUNTERS', count=13, target='opponent_any')),
    (('星星入口', 'Star Portal'), rule('ATTACH_ENERGY_FROM_DECK', filter='energy:Water', zone='discard',
                                     count=3, target_type='Water', power='VSTAR')),
    (('搜尋寶石',), search('trainer', 2, trigger='evolve', tera=True)),
    (('勤奮之心', 'Resolute Heart'), rule('SURVIVE_FULL_HP')),
    (('浪之幕', 'Wave Veil'), rule('PROTECT_BENCH', scope='all')),
    (('花之帷幕', '花之帷幔', 'Flower Curtain', 'フラワーカーテン'), rule('PROTECT_BENCH', scope='no_rule')),
    (('天空徑線', 'Skyliner'), rule('FREE_BASIC_RETREAT')),
    (('深海恩澤',), rule('HEAL', amount=20, energy='Water')),
    (('堅硬甲殼',), rule('DAMAGE_REDUCTION', amount=30)),
    (('激動之心', 'Excited Heart'), rule('PRIZE_COST_REDUCTION')),
]
ABILITIES = {normalized(n): step for aliases, step in _ABILITIES for n in aliases}
# Exact IDs distinguish variants with identical translated names and HP.
SIGNATURES = {
    'pokemon::噴火龍ex::hp330::3798a47c7f91baaf': '煉獄支配',
    'pokemon::大比鳥ex::hp280::62bee459931c6a4f': '音速搜索',
    'pokemon::光輝甲賀忍蛙::hp130::ab678e0ba72caee3': '隱藏牌',
    'pokemon::皮卡丘ex::hp200::703825386275a20a': '勤奮之心',
    'pokemon::水君v::hp210::9c568b49fd2963b2': '瞬步',
    'pokemon::起源帕路奇亞vstar::hp280::44da1a7e1a1c6109': '星星入口',
}
CONDITIONS = {'中毒': 'Poisoned', '灼傷': 'Burned', '燒傷': 'Burned', '睡眠': 'Asleep',
              '麻痺': 'Paralyzed', '混亂': 'Confused'}
_CURSED_BLAST_NAMES = frozenset(normalized(n) for n in (
    '咒詛炸彈', 'Cursed Blast', 'Curse Bomb', 'カースドボム', 'のろいのボム',
))
_DUSCLOPS_NAMES = frozenset(normalized(n) for n in ('彷徨夜靈', 'Dusclops', 'サマヨール'))


def _cursed_blast_count(eff_text: str, raw_name: str, row: Json) -> int:
    if re.search(r'(?<!\d)5\s*(?:個|damage\s+counters?)', eff_text, re.I):
        return 5
    if re.search(r'(?<!\d)13\s*(?:個|damage\s+counters?)', eff_text, re.I):
        return 13
    if normalized(raw_name) in _DUSCLOPS_NAMES:
        return 5
    for field_name in ('enName', 'en_name', 'english_name', 'jp_name', 'japanese_name'):
        if normalized(str(row.get(field_name) or '')) in _DUSCLOPS_NAMES:
            return 5
    hp = int(row.get('hp') or 0)
    if 0 < hp <= 100:
        return 5
    return 13


def _walk_steps(node: Any):
    if isinstance(node, dict):
        if 'op' in node:
            yield node
        for value in node.values():
            yield from _walk_steps(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _walk_steps(value)
    elif isinstance(node, AttackFacts):
        yield from _walk_steps(node.modifiers)
        yield from _walk_steps(node.effects)


def _has_supported_op(node: Any) -> bool:
    return any(isinstance(s, dict) and s.get('op') and s.get('op') != 'UNSUPPORTED'
               for s in _walk_steps(node))


def _is_mega(row: Json, raw_name: str, norm_name: str, boxes: set[str], tags: set[str]) -> bool:
    if row.get('supertype') != 'pokemon':
        return False
    if 'mega' in (boxes | tags):
        return True
    if norm_name.endswith('ex'):
        if raw_name.startswith(('超級', 'メガ')) or raw_name.casefold().startswith('mega '):
            return True
        if _MEGA_M_PREFIX_RE.match(raw_name.strip()):
            return True
    for field_name in ('enName', 'en_name', 'english_name'):
        en = str(row.get(field_name) or '').strip()
        if en and en.casefold().startswith('mega ') and normalized(en).endswith('ex'):
            return True
    return False


def _scaling(text: str, amount: int) -> Json | None:
    if '正面出現' in text:
        times = re.search(r'擲(\d+)次', text)
        return rule('COIN_FLIP_BONUS_DAMAGE', amount=amount, count=int(times[1]) if times else 0,
                    until_tails='直到' in text)
    if '已經獲得的獎賞卡' in text:
        return rule('PRIZE_SCALING_DAMAGE', amount=amount)
    if '場上的「寶可夢【ex】」的數量' in text:
        return rule('EX_SCALING', amount=amount)
    if '場上「匯流」' in text:
        return rule('FUSION_SCALING', amount=amount)
    if '牌庫上方7張卡丟棄' in text:
        return rule('MILL_SCALING', count=7, prefix='小霞的', amount=amount)
    if '放置最多7個傷害指示物' in text:
        return rule('SELF_COUNTER_DAMAGE', limit=7, amount=amount)
    if '備戰寶可夢的數量' in text:
        scope = 'both' if '雙方' in text else 'opponent' if '對手' in text else 'own'
        return rule('BENCH_SCALING', amount=amount, scope=scope)
    if '對手的手牌' in text:
        return rule('HAND_SCALING', amount=amount)
    if '傷害指示物的數量' in text:
        return rule('COUNTER_SCALING', amount=amount)
    if '能量' in text:
        element = re.search(r'【(.)】能量', text)
        energy = normalize_energy_type(element[1]) if element else None
        if '【撤退】所需' in text:
            return rule('RETREAT_SCALING', amount=amount)
        if '丟棄' in text or '丟到棄牌區' in text or '任意數量' in text and '放回牌庫' in text:
            limit = re.search(r'最多(\d+)張', text)
            zone = 'hand' if '手牌' in text else 'bench' if '備戰' in text else 'board' if '場上' in text else 'active'
            return rule('SELF_ENERGY_DISCARD_DAMAGE', amount=amount, element=energy, zone=zone,
                        limit=int(limit[1]) if limit else 60, all='所有' in text, recycle='放回牌庫' in text)
        scope = ('opponent' if '對手' in text else 'both' if '雙方' in text else
                 'board' if '場上' in text or '所有' in text else 'active')
        return rule('ENERGY_SCALING', amount=amount, scope=scope, element=energy, basic='基本' in text)
    return None


def _attack(key: str, data: Json, locale: Json, index: int = 0) -> tuple[AttackFacts, list[Json]]:
    name, text = locale.get('name', ''), locale.get('effect', '')
    cost = [normalize_energy_type(t) for t in data['energy_cost']]
    base, mods, effects = data.get('damage_base', 0), [], []
    unsupported: list[Json] = []
    power = 'VSTAR' if 'VSTAR' in name else 'GX' if name.endswith('GX') else ''
    if data.get('damage_modifier') == '×':
        base = 0
    if _hij is not None and normalized(name) in _hij.HIJ_ATTACK_OVERRIDES:
        h_mods, h_effects, h_unsup = _hij.compile_attack_text(key, data, index, name, text, base, cost)
        mods.extend(h_mods)
        effects.extend(h_effects)
        unsupported.extend(h_unsup)
        for step in data.get('actionRuleFacts', []):
            (mods if step['op'] in _MODIFIER_OPS else effects).append(step)
        return AttackFacts(cost, base, mods, effects, power, supported=not unsupported), unsupported

    if key == 'pokemon::噴火龍ex::hp330::3798a47c7f91baaf' or normalized(name) in ('燃燒黑暗', 'burningdarkness', 'バーニングダーク'):
        mods.append(rule('PRIZE_SCALING_DAMAGE', amount=30))
    elif product := re.search(r'×(\d+)點傷害', text):
        scale = _scaling(text, int(product[1]))
        if scale:
            mods.append(scale)
    elif bonus := re.search(r'增加(\d+)點傷害', text):
        for phrase, test in [('正面', 'heads'), ('對手的戰鬥寶可夢身上放置', 'opponent_damaged'),
                             ('放置有傷害指示物', 'damaged'), ('比對手剩餘獎賞卡', 'behind'),
                             ('對手剩餘獎賞卡的張數為3張以下', 'last_three'), ('為「寶可夢【ex】」', 'ex'),
                             ('場上有自己的競技場', 'stadium'), ('進化', 'evolved')]:
            if phrase in text:
                mods.append(rule('BONUS', when=test, amount=int(bonus[1])))
                break
    # An attack may have several independent effects; a coin-gated status is
    # not an unconditional status just because its name appears in the text.
    for zh, condition in CONDITIONS.items():
        if f'戰鬥寶可夢【{zh}】' in text and '小菘' not in text:
            effects.append(rule('APPLY_CONDITION', condition=condition, heads='若為正面' in text))
    if m := re.search(r'這隻寶可夢也受到(\d+)點傷害', text):
        effects.append(rule('RECOIL', amount=int(m[1])))
    if m := re.search(r'這隻寶可夢恢復「(\d+)」HP', text):
        effects.append(rule('HEAL_SELF', amount=int(m[1]), cure='特殊狀態全部恢復' in text))
    if m := re.search(r'從自己的牌庫抽出(\d+)張卡', text):
        effects.append(rule('DRAW', count=int(m[1])))
    if m := re.search(r'對手的(?:(\d+)隻|所有)(備戰)?寶可夢也?各?受到(\d+)點傷害', text):
        if '額外附有' not in text:
            effects.append(rule('BENCH_DAMAGE', count=int(m[1] or 60), bench=bool(m[2]), amount=int(m[3])))
    if m := re.search(r'將(\d+)個傷害指示物以任意方式放置於對手的備戰', text):
        effects.append(rule('PLACE_COUNTERS', count=int(m[1]), bench=True, distribute=True))
    if '丟' in text and '這隻寶可夢身上' in text and '能量' in text and '×' not in text:
        if m := re.search(r'(\d+)個(?:這隻寶可夢身上(?:所)?附加的)?能量', text):
            effects.insert(0, rule('ENERGY_DISCARD', count=int(m[1])))
        elif '能量全部' in text or '能量卡全部' in text:
            effects.append(rule('DISCARD_ALL_ENERGY', tails='反面' in text, element='Fire' if '【火】' in text else None))
    if '下個對手的回合' in text:
        if '無法撤退' in text:
            effects.append(rule('RETREAT_LOCK'))
        if '無法從手牌使出物品卡' in text:
            effects.append(rule('ITEM_LOCK', expires='opponent_next_turn'))
        if '無法從手牌使出支援者卡' in text:
            effects.append(rule('SUPPORTER_LOCK', expires='opponent_next_turn'))
        if '無法從手牌使出競技場卡' in text:
            effects.append(rule('STADIUM_LOCK', expires='opponent_next_turn'))
    if ('下個自己的回合' in text and '無法使用' in text) or normalized(name) in ('光子引爆', 'photonblaster'):
        effects.append(rule('ATTACK_LOCK', all='無法使用招式' in text or normalized(name) in ('光子引爆', 'photonblaster')))
    if '若希望，將場上的競技場卡丟棄' in text:
        effects.append(rule('DISCARD_STADIUM'))
    if '將這隻寶可夢與附加的卡' in text and '放回手牌' in text:
        effects.append(rule('RETURN_SELF_ALL', optional='若希望' in text))
    if '將這隻寶可夢與備戰寶可夢互換' in text and '對手的' not in text:
        effects.append(rule('SWITCH_SELF_AFTER_ATTACK'))
    if name == '領域支配':
        effects.append(search('stadium'))
    if m := re.search(r'從自己的(牌庫|棄牌區)(?:抽出|選擇)(?:最多)?(\d+)張(?:【(.)】|基本)能量卡，.*附於', text):
        effects.append(rule('ATTACH_ENERGY_FROM_DECK', count=int(m[2]), zone='deck' if m[1] == '牌庫' else 'discard',
                            filter='energy:' + normalize_energy_type(m[3]) if m[3] else 'basic_energy',
                            self_only='附於這隻' in text, together='附於自己的1隻' in text))
    for step in data.get('actionRuleFacts', []):
        (mods if step['op'] in _MODIFIER_OPS else effects).append(step)

    if _hij is not None and text.strip() and not mods and not effects:
        h_mods, h_effects, h_unsup = _hij.compile_attack_text(key, data, index, name, text, base, cost)
        mods.extend(h_mods)
        effects.extend(h_effects)
        unsupported.extend(h_unsup)
    elif text.strip() and not mods and not effects:
        cleaned = _REMINDER_RE.sub('', text).strip()
        if cleaned:
            unsupported.append({'source': 'attack', 'index': index, 'label': name or key,
                                'text': cleaned, 'reason': 'no_template'})

    # Collect explicit UNSUPPORTED ops inside actionRuleFacts if any.
    for step in mods + effects:
        if isinstance(step, dict) and step.get('op') == 'UNSUPPORTED':
            unsupported.append({
                'source': step.get('source', 'attack'),
                'index': int(step.get('index', index)),
                'label': step.get('label') or name or key,
                'text': step.get('clause') or step.get('text') or text,
                'reason': step.get('reason', 'needs_op'),
            })
    atk_supported = not unsupported
    return AttackFacts(cost, base, mods, effects, power, supported=atk_supported), unsupported


def _build_support_summary(row: Json, loc: Json, trainer: Json, trainer_passives: list[Json],
                           abilities: list[Json], attacks: list[AttackFacts],
                           unsupported: list[Json]) -> Json:
    if _hij is not None:
        return _hij.build_support_summary(row, loc, trainer, trainer_passives, abilities, attacks, unsupported)
    seen: set[tuple[Any, ...]] = set()
    deduped: list[Json] = []
    for clause in unsupported:
        if isinstance(clause, dict):
            sig = (clause.get('source'), clause.get('index'),
                   clause.get('label'), clause.get('text'), clause.get('reason'))
            if sig in seen:
                continue
            seen.add(sig)
        deduped.append(clause)
    supported = (_has_supported_op(trainer) or _has_supported_op(trainer_passives)
                 or _has_supported_op(abilities) or _has_supported_op(attacks))
    if supported:
        status = 'partial' if deduped else 'full'
    elif deduped:
        status = 'unimplemented'
    else:
        status = 'not_applicable'
    return {'status': status, 'unsupported_clauses': deduped}


def compile_rules(key: str, row: Json, loc: Json) -> CardRuleFacts:
    raw_name = str(loc.get('name') or '')
    name = normalized(raw_name)
    boxes = {normalized(b).replace('-', '') for b in row.get('rule_boxes', [])}
    tags = boxes | {normalized(t) for t in row.get('subtypes', [])} | {normalized(t) for t in row.get('tags', [])}
    mega = _is_mega(row, raw_name, name, boxes, tags)
    prizes = 1
    if mega or boxes & {'vmax', 'vunion', 'tagteam'} or name.endswith(('vmax', 'v-union', 'vunion')):
        prizes = 3
    elif boxes & {'ex', 'gx', 'v', 'vstar'} or name.endswith(('ex', 'gx', 'v', 'vstar')):
        prizes = 2
    ace = bool(row.get('ace_spec') or row.get('is_ace_spec') or 'acespec' in tags
               or 'acespec' in normalized(loc.get('rule_text', ''))
               or name in ('極限腰帶', '能量輸送pro', '遺產能量', '古舊能量', 'legacyenergy',
                           'energysearchpro', 'maximumbelt', '英雄斗篷', '英雄披風', 'heroscape',
                           '頂尖捕捉器', '首席捕捉器', 'primecatcher', '不公印章', 'unfairstamp',
                           '秘密箱', '秘辛之盒', 'secretbox', '璀璨結晶', '璀璨水晶', '煌煌水晶',
                           'sparklingcrystal', '寶可夢旋風回收機', 'scoopupcyclone', '珍貴推車',
                           'precioustrolley', '璀璨攪拌機', 'brilliantblender', '新上級能量',
                           'neoupperenergy', '富裕能量', 'enrichingenergy', '倖存鍛鍊器', '生存石膏',
                           'survivalbrace', '希望護身符', 'amuletofhope', '奢華炸彈', 'deluxebomb',
                           '急進開關', 'scrambleswitch', '釣竿max', 'maxrod', '奇跡耳麥', 'miracleheadset',
                           '珍寶配件', 'treasuretracker', '百萬噸吹風機', 'megatonblower', '寶可生機劑a',
                           'pokevitala', '危險光線', 'dangerouslaser', '大師球', 'masterball', '高級香氛',
                           'hyperaroma', '重新啟動箱', 'rebootpod', '覺醒之鼓', 'awakeningdrum', '中立中心',
                           'neutralizationzone', '壯偉碩木', '偉大之樹', 'grandtree'))
    trainer: Json = {}
    trainer_type = ''
    trainer_passives: list[Json] = []
    unsupported: list[Json] = []

    if row['supertype'] == 'trainer':
        # Three known misclassifications in the TW source: preserve the printing
        # and its raw locale, but never let the Iono printing bypass Supporter guards.
        trainer_type = {'trainer::pokemon_tool::奇樹': 'Supporter', 'trainer::item::奇魯莉安': 'Pokémon Tool',
                        'trainer::item::沙奈朵': 'Pokémon Tool'}.get(key, next(
                            (t for t in row['subtypes'] if t in ('Pokémon Tool', 'Supporter', 'Stadium')), 'Item'))
        explicit = row.get('actionRuleFacts')
        explicit_passives = row.get('passives')
        if explicit:
            if isinstance(explicit, list):
                trainer_passives = list(explicit)
            else:
                trainer = dict(explicit)
        if explicit_passives:
            trainer_passives = list(explicit_passives)

        if not trainer and not trainer_passives:
            if trainer_type == 'Pokémon Tool':
                if _hij is not None and name in _hij.HIJ_TOOLS:
                    trainer, trainer_passives, u = _hij.compile_trainer_text(key, row, loc, trainer_type)
                    unsupported.extend(u)
                elif name in BUILTIN_TOOLS:
                    trainer_passives = list(BUILTIN_TOOLS[name])
                elif _hij is not None:
                    trainer, trainer_passives, u = _hij.compile_trainer_text(key, row, loc, trainer_type)
                    unsupported.extend(u)
            elif trainer_type == 'Stadium':
                if _hij is not None and name in _hij.HIJ_STADIUMS:
                    trainer, trainer_passives, u = _hij.compile_trainer_text(key, row, loc, trainer_type)
                    unsupported.extend(u)
                elif name in BUILTIN_STADIUMS:
                    trainer = dict(BUILTIN_STADIUMS[name].get('active') or {})
                    trainer_passives = list(BUILTIN_STADIUMS[name].get('passives') or [])
                elif name in TRAINERS:
                    trainer = TRAINERS[name]
                elif _hij is not None:
                    trainer, trainer_passives, u = _hij.compile_trainer_text(key, row, loc, trainer_type)
                    unsupported.extend(u)
            else:
                if _hij is not None and name in _hij.HIJ_TRAINERS:
                    trainer, trainer_passives, u = _hij.compile_trainer_text(key, row, loc, trainer_type)
                    unsupported.extend(u)
                elif name in TRAINERS:
                    trainer = TRAINERS[name]
                elif _hij is not None:
                    trainer, trainer_passives, u = _hij.compile_trainer_text(key, row, loc, trainer_type)
                    unsupported.extend(u)
                elif (m := re.match(r'從自己的牌庫抽出(\d+)張卡', loc.get('effect_text', ''))):
                    trainer = rule('DRAW', count=int(m[1]))
        if not trainer and not trainer_passives and loc.get('effect_text', '').strip() and not unsupported:
            unsupported.append({'source': 'trainer', 'index': 0, 'label': raw_name or key,
                                'text': loc.get('effect_text', '').strip(), 'reason': 'no_template'})
        if trainer and trainer.get('op') == 'UNSUPPORTED' and not unsupported:
            unsupported.append({'source': trainer.get('source', 'trainer'),
                                'index': int(trainer.get('index', 0)),
                                'label': raw_name or key,
                                'text': trainer.get('clause') or loc.get('effect_text', ''),
                                'reason': trainer.get('reason', 'needs_op')})
    elif row['supertype'] == 'energy' and 'Basic Energy' not in row.get('subtypes', []):
        if row.get('passives'):
            trainer_passives = list(row['passives'])
        elif _hij is not None:
            _, trainer_passives, u = _hij.compile_trainer_text(key, row, loc, 'Special Energy')
            unsupported.extend(u)

    actions: list[Json] = []
    texts = {x['name_key']: x for x in loc.get('abilities', [])}
    for idx, skill in enumerate(row.get('abilities', [])):
        text_row = texts.get(skill['name_key'], {})
        label = SIGNATURES.get(key) or text_row.get('name', '')
        eff_text = text_row.get('effect', '')
        explicit_ab = skill.get('actionRuleFacts')
        if explicit_ab:
            ability = dict(explicit_ab)
            if ability.get('op') == 'UNSUPPORTED':
                unsupported.append({'source': ability.get('source', 'ability'),
                                    'index': int(ability.get('index', idx)),
                                    'label': label or key,
                                    'text': ability.get('clause') or eff_text,
                                    'reason': ability.get('reason', 'needs_op')})
        elif _hij is not None and normalized(label) in _hij.HIJ_ABILITIES:
            ability, u = _hij.compile_ability_text(key, row, idx, label, eff_text)
            unsupported.extend(u)
        elif normalized(label) in ABILITIES:
            ability = dict(ABILITIES[normalized(label)])
        elif _hij is not None:
            ability, u = _hij.compile_ability_text(key, row, idx, label, eff_text)
            unsupported.extend(u)
        else:
            ability = {}
            if '可使用1次' in eff_text:
                if m := re.search(r'從自己的牌庫抽出(\d+)張卡', eff_text):
                    ability = rule('DRAW', count=int(m[1]))
            if not ability and eff_text.strip():
                cleaned = _REMINDER_RE.sub('', eff_text).strip()
                if cleaned:
                    ability = rule('UNSUPPORTED', clause=cleaned, reason='no_template', source='ability', index=idx)
                    unsupported.append({'source': 'ability', 'index': idx, 'label': label or key,
                                        'text': cleaned, 'reason': 'no_template'})
        if not explicit_ab and normalized(label) in _CURSED_BLAST_NAMES:
            cb_count = _cursed_blast_count(eff_text, raw_name, row)
            if isinstance(ability, dict) and ability.get('op') == 'SELF_KO_PLACE_COUNTERS':
                ability = {**ability, 'count': cb_count}
            else:
                ability = rule('SELF_KO_PLACE_COUNTERS', count=cb_count, target='opponent_any')
        actions.append(ability)

    # Per shared-op-contract.md §2, Tool & Stadium passives live in abilities (and passives).
    if row['supertype'] == 'trainer' and trainer_passives:
        actions = list(trainer_passives)
        passives = list(trainer_passives)
    else:
        passives = list(trainer_passives) + [a for a in actions if a.get('op') in PASSIVE_OPS]

    atk_texts = {x['name_key']: x for x in loc.get('attacks', [])}
    attacks: list[AttackFacts] = []
    for idx, skill in enumerate(row.get('attacks', [])):
        atk_facts, atk_unsup = _attack(key, skill, atk_texts.get(skill['name_key'], {}), index=idx)
        attacks.append(atk_facts)
        unsupported.extend(atk_unsup)

    support = _build_support_summary(row, loc, trainer, trainer_passives, actions, attacks, unsupported)
    return CardRuleFacts(
        trainer, trainer_type, actions, attacks, prizes,
        bool(boxes or prizes > 1 or mega), ace,
        passives=passives, support=support, mega=mega,
    )
