"""Compile contract rows to a small, closed vocabulary. Never execute card text.

Only trusted server catalog data is compiled. Unsupported clauses leave the
printed cost and base damage intact; no generic active ability for passive text.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from .catalog import normalize_energy_type, normalized
from .models import Json


@dataclass(frozen=True)
class AttackFacts:
    cost: list[str]
    damage: int
    modifiers: list[Json]
    effects: list[Json]
    power: str = ''


@dataclass(frozen=True)
class CardRuleFacts:
    trainer: Json
    trainer_type: str
    abilities: list[Json]
    attacks: list[AttackFacts]
    prize_value: int
    rule_box: bool
    ace_spec: bool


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
    (('夜晚擔架', 'Night Stretcher', '夜のタンカ'),
     rule('RECOVER_DISCARD', filter='pokemon_or_basic_energy', count=1)),
    (('能量輸送', '能量搜尋', 'Energy Search', 'エネルギー転送'), search('basic_energy')),
    (('能量輸送PRO', 'Energy Search Pro', 'エネルギー転送PRO'), search('basic_energy', 8, different_types=True)),
    (('能量回收', 'Energy Retrieval', 'エネルギー回収'), rule('RECOVER_DISCARD', filter='basic_energy', count=2)),
    (('傷藥', 'Potion', 'きずぐすり'), rule('HEAL', amount=30)),
    (('寶可夢中心姐姐', '寶可夢中心的姐姐', 'Pokémon Center Lady', 'ポケモンセンターのお姉さん'),
     rule('HEAL', amount=60, cure=True)),
    (('反擊捕捉器', 'Counter Catcher', 'カウンターキャッチャー'), rule('SWITCH_OPPONENT_ACTIVE', behind=True)),
    (('桌台市', '深缽鎮', 'Artazon', 'ボウルタウン'), search('plain_basic', destination='bench')),
    (('衝浪海灘',), rule('SWITCH_OWN_ACTIVE', element='Water')),
    (('太晶珠', 'Tera Orb'), search('tera')),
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
    (('莉莉艾的決意',), rule('SHUFFLE_DRAW', count=6, six_prizes=8)),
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

_ABILITIES = [
    (('煉獄支配', 'Infernal Reign', 'れんごくしはい'),
     rule('ATTACH_ENERGY_FROM_DECK', filter='energy:Fire', count=3, trigger='evolve')),
    (('音速搜索', '音速搜尋', 'Quick Search', 'マッハサーチ'), search('any', once='quick_search', required=True)),
    (('隱藏牌', 'Concealed Cards', 'かくしふだ'), rule('DISCARD_DRAW', filter='energy', count=2)),
    (('洗鍊', '洗練', 'Refinement'), rule('DISCARD_DRAW', filter='any', count=2)),
    (('瞬步', 'Fleet-Footed'), rule('DRAW', count=1, active_only=True)),
    (('偵查指令', '空氣郵件'), rule('LOOK_TOP', count=2, take=1)),
    (('串聯單元', '雙重渦輪', 'Tandem Unit', 'タンデムユニット'), search('lightning_basic', 2, 'bench')),
    (('星星入口', 'Star Portal'), rule('ATTACH_ENERGY_FROM_DECK', filter='energy:Water', zone='discard',
                                     count=3, target_type='Water', power='VSTAR')),
    (('搜尋寶石',), search('trainer', 2, trigger='evolve', tera=True)),
    (('勤奮之心', 'Resolute Heart'), rule('SURVIVE_FULL_HP')),
    (('浪之幕', 'Wave Veil'), rule('PROTECT_BENCH')),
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


def _attack(key: str, data: Json, locale: Json) -> AttackFacts:
    name, text = locale.get('name', ''), locale.get('effect', '')
    cost = [normalize_energy_type(t) for t in data['energy_cost']]
    base, mods, effects = data.get('damage_base', 0), [], []
    power = 'VSTAR' if 'VSTAR' in name else 'GX' if name.endswith('GX') else ''
    if data.get('damage_modifier') == '×':
        base = 0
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
        effects.append(rule('PLACE_COUNTERS', count=int(m[1])))
    if '丟' in text and '這隻寶可夢身上' in text and '能量' in text and '×' not in text:
        if m := re.search(r'(\d+)個(?:這隻寶可夢身上(?:所)?附加的)?能量', text):
            effects.insert(0, rule('ENERGY_DISCARD', count=int(m[1])))
        elif '能量全部' in text or '能量卡全部' in text:
            effects.append(rule('DISCARD_ALL_ENERGY', tails='反面' in text, element='Fire' if '【火】' in text else None))
    if '下個對手的回合' in text and '無法撤退' in text:
        effects.append(rule('RETREAT_LOCK'))
    if ('下個自己的回合' in text and '無法使用' in text) or normalized(name) in ('光子引爆', 'photonblaster'):
        effects.append(rule('ATTACK_LOCK', all='無法使用招式' in text or normalized(name) in ('光子引爆', 'photonblaster')))
    if '若希望，將場上的競技場卡丟棄' in text:
        effects.append(rule('DISCARD_STADIUM'))
    if name == '領域支配':
        effects.append(search('stadium'))
    if m := re.search(r'從自己的(牌庫|棄牌區)(?:抽出|選擇)(?:最多)?(\d+)張(?:【(.)】|基本)能量卡，.*附於', text):
        effects.append(rule('ATTACH_ENERGY_FROM_DECK', count=int(m[2]), zone='deck' if m[1] == '牌庫' else 'discard',
                            filter='energy:' + normalize_energy_type(m[3]) if m[3] else 'basic_energy',
                            self_only='附於這隻' in text, together='附於自己的1隻' in text))
    for step in data.get('actionRuleFacts', []):
        (mods if step['op'] in ('PRIZE_SCALING_DAMAGE', 'COIN_FLIP_BONUS_DAMAGE', 'SELF_ENERGY_DISCARD_DAMAGE')
         else effects).append(step)
    return AttackFacts(cost, base, mods, effects, power)


def compile_rules(key: str, row: Json, loc: Json) -> CardRuleFacts:
    name = normalized(loc['name'])
    boxes = {normalized(b).replace('-', '') for b in row.get('rule_boxes', [])}
    tags = boxes | {normalized(t) for t in row['subtypes']}
    prizes = 1
    if boxes & {'vmax', 'vunion', 'tagteam'} or name.endswith(('vmax', 'v-union', 'vunion')):
        prizes = 3
    elif boxes & {'ex', 'gx', 'v', 'vstar'} or name.endswith(('ex', 'gx', 'v', 'vstar')):
        prizes = 2
    ace = bool(row.get('ace_spec') or row.get('is_ace_spec') or 'acespec' in tags
               or 'acespec' in normalized(loc.get('rule_text', ''))
               or name in ('極限腰帶', '能量輸送pro', '遺產能量', 'legacyenergy', 'energysearchpro', 'maximumbelt'))
    trainer = {}
    trainer_type = ''
    if row['supertype'] == 'trainer':
        # Three known misclassifications in the TW source: preserve the printing
        # and its raw locale, but never let the Iono printing bypass Supporter guards.
        trainer_type = {'trainer::pokemon_tool::奇樹': 'Supporter', 'trainer::item::奇魯莉安': 'Pokémon Tool',
                        'trainer::item::沙奈朵': 'Pokémon Tool'}.get(key, next(
                            (t for t in row['subtypes'] if t in ('Pokémon Tool', 'Supporter', 'Stadium')), 'Item'))
        trainer = row.get('actionRuleFacts') or TRAINERS.get(name, {})
        if not trainer and (m := re.match(r'從自己的牌庫抽出(\d+)張卡', loc.get('effect_text', ''))):
            trainer = rule('DRAW', count=int(m[1]))
    actions = []
    texts = {x['name_key']: x for x in loc['abilities']}
    for skill in row['abilities']:
        text = texts.get(skill['name_key'], {})
        label = SIGNATURES.get(key) or text.get('name', '')
        ability = skill.get('actionRuleFacts') or ABILITIES.get(normalized(label), {})
        if not ability and '可使用1次' in text.get('effect', ''):
            if m := re.search(r'從自己的牌庫抽出(\d+)張卡', text['effect']):
                ability = rule('DRAW', count=int(m[1]))
        actions.append(ability)
    texts = {x['name_key']: x for x in loc['attacks']}
    attacks = [_attack(key, skill, texts.get(skill['name_key'], {})) for skill in row['attacks']]
    return CardRuleFacts(trainer, trainer_type, actions, attacks, prizes, bool(boxes or prizes > 1), ace)
