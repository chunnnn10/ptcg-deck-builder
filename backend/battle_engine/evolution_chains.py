"""Deterministic two-tier Pokémon evolution chain resolver (pure stdlib).

Resolves missing ``evolves_from_name`` for Stage 1 / Stage 2 Pokémon (especially
Trainer's Pokémon such as ``<瑪俐的>詐唬魔``, ``<瑪俐的>長毛巨魔ex``,
``<小霞的>寶石海星``, ``<小霞的>暴鯉龍``, ``<青木的>土龍節節ex``) and resolves
Stage 2 -> Basic ancestry for Rare Candy even when the Stage 1 card is omitted
from the loaded catalog or deck.

Enforces strict Trainer's Pokémon isolation: Trainer-owned evolutions ONLY evolve
from the same Trainer's pre-evolution, and generic Pokémon NEVER evolve from a
Trainer's Pokémon. Never backfills Basic Pokémon (including Basic Mega ex).
"""
from __future__ import annotations

from collections.abc import Mapping, MutableMapping
import re
from typing import Any, NamedTuple
import unicodedata

# Stages eligible for evolution-parent backfill (Basic / Mega Basic are NEVER included).
_EVOLUTION_STAGES = frozenset({'Stage 1', 'Stage 2', '1階進化', '2階進化', 'stage1', 'stage2'})
_STAGE2_LABELS = frozenset({'Stage 2', '2階進化', 'stage2'})


def normalize_card_name(name: str) -> str:
    """Canonical comparison key matching ``catalog.normalized()``."""
    return re.sub(r"[\s'’【】<>＜＞]", '', unicodedata.normalize('NFKC', name or '')).casefold()


class ParsedPokemonName(NamedTuple):
    trainer_prefix: str
    is_mega: bool
    regional_prefix: str
    base_species: str


# Known unbracketed PTCG Trainer's Pokémon prefixes in Traditional Chinese & Japanese
# (sorted longest-first at match time). Bracketed forms such as <瑪俐的>, ＜瑪俐的＞,
# 【火箭隊的】 are ALSO matched generically via _BRACKETED_TRAINER_RE.
_TW_TRAINER_PREFIXES: tuple[str, ...] = (
    '火箭隊的', '千里先生的', '格拉吉歐的', '阿塞蘿拉的', '阿克羅瑪的', '嘉德麗雅的',
    '弗拉達利的', '露莎米奈的',
    '瑪俐的', '小霞的', '奇樹的', '莉莉艾的', 'N的', '赫普的', '竹蘭的', '阿響的',
    '小響的', '大吾的', '青木的', '派帕的', '小剛的', '小智的', '坂木的', '阿渡的',
    '希羅娜的', '娜姿的', '馬志士的', '莉佳的', '阿桔的', '夏伯的', '小茂的',
    '小藍的', '小赤的', '丹帝的', '卡露妮的', '阿蜜的', '妮莫的', '牡丹的', '聶梓的',
    '露璃娜的', '奇巴納的', '彩豆的', '彼特的', '歐尼奧的', '亞洛的', '卡蕪的',
    '可爾妮的', '松葉的', '霍米加的', '阿杏的', '阿速的', '阿筆的', '小茜的',
    '阿四的', '柳伯的', '小椿的', '米可利的', '杜娟的', '藤樹的', '鐵旋的', '亞莎的',
    '千里的', '娜琪的', 'AZ的', '鳴依的', '芽衣的', '共平的', '黑連的', '白露的',
    '小菊兒的', '艾莉絲的', '越橘的', '婉龍的', '連武的', '馬克思的', '水梧桐的',
    '赤日的', '魁奇思的', '古茲馬的', '洛茲的', '奧琳的', '弗圖的', '也慈的',
    '烏栗的', '丹瑜的', '杜若的', '紫竽的', '納莉的', '赤松的', '辛俐的', '波琵的',
    '八朔的', '米莫莎的', '賽吉的', '吉尼亞的', '凰檗的', '蕾荷的', '泰姆的',
)

_JP_TRAINER_PREFIXES: tuple[str, ...] = (
    'ロケット団の', 'ナンジャモの', 'アセロラの', 'グラジオの', 'リーリエの',
    'マリィの', 'カスミの', 'ホップの', 'シロナの', 'ヒビキの', 'ダイゴの',
    'アオキの', 'ペパーの', 'タケシの', 'サトシの', 'サカキの', 'ワタルの',
    'ナツメの', 'マチスの', 'エリカの', 'キョウの', 'カツラの', 'コルニの',
    'ホミカの', 'マツバの', 'ミカンの', 'アンズの', 'メイの', 'AZの', 'Nの',
)

_ALL_CJK_TRAINER_PREFIXES: tuple[str, ...] = tuple(
    sorted(_TW_TRAINER_PREFIXES + _JP_TRAINER_PREFIXES, key=len, reverse=True)
)

_BRACKETED_TRAINER_RE = re.compile(
    r"^\s*[<＜【]\s*([^>＞】]+?(?:的|の|['’]s))\s*[>＞】]\s*(.+?)\s*$"
)
_EN_TRAINER_RE = re.compile(r"^([A-Za-z][A-Za-z0-9 .'-]*'s)\s+(.+)$")

_REGIONAL_PREFIXES: tuple[str, ...] = (
    '阿羅拉', '伽勒爾', '洗翠', '帕底亞',
    'アローラ', 'ガラル', 'ヒスイ', 'パルデア',
    'Alolan', 'Galarian', 'Hisuian', 'Paldean',
)
_REGIONAL_RE = re.compile(
    r'^(阿羅拉|伽勒爾|洗翠|帕底亞|アローラ|ガラル|ヒスイ|パルデア)(?:[\s・·]+)?(.+)$'
)
_EN_REGIONAL_RE = re.compile(r'^(Alolan|Galarian|Hisuian|Paldean)\s+(.+)$', re.I)

# Classic XY Mega prefix 'M' ONLY when followed by whitespace or CJK/Katakana
# (never matches regular species like Morgrem, Metang, Muk, Machamp).
_MEGA_M_PREFIX_RE = re.compile(r'^M(?:\s+|(?=[\u4e00-\u9fff\u3040-\u30ff]))')

# Trailing rule-box suffix patterns (never strip 'ex' from Latin words like Toxapex/Calyrex).
_RULE_SUFFIX_RE = re.compile(
    r'(?:'
    r'(?:[\s\-]+|(?<=[^\x00-\x7f]))(?:V-UNION|VMAX|VSTAR|BREAK|LV\.?X|LEGEND|GX|EX|ex|V)'
    r'|[\s]*[◇★☆δ]'
    r')$'
)
_MEGA_XYZ_EX_RE = re.compile(
    r'(?:[\s\-]+|(?<=[^\x00-\x7f]))[XYZ]\s*(?:ex|EX)$'
)
_MEGA_TRAILING_XYZ_RE = re.compile(
    r'(?:[\s\-]+|(?<=[^\x00-\x7f]))[XYZ]$'
)


def _clean_unicode(text: str) -> str:
    """Normalize width/punctuation while preserving case and species characters."""
    s = (text or '').replace('\u3000', ' ').replace('’', "'").strip()
    # Normalize full-width ASCII letters/digits/brackets (e.g. ＜Ｎ的＞ -> <N的>)
    out: list[str] = []
    for ch in s:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return ''.join(out).strip()


def parse_pokemon_name(name: str) -> ParsedPokemonName:
    """Extract ``(trainer_prefix, is_mega, regional_prefix, base_species)``."""
    raw = _clean_unicode(name)
    if not raw:
        return ParsedPokemonName('', False, '', '')

    trainer_prefix = ''
    rest = raw

    # 1. Bracketed trainer prefix: <瑪俐的>詐唬魔, ＜小霞的＞暴鯉龍, 【火箭隊的】叉字蝠ex
    m = _BRACKETED_TRAINER_RE.match(rest)
    if m:
        trainer_prefix = m.group(1).strip()
        rest = m.group(2).strip()
    else:
        # 2. Unbracketed known TW/JP trainer prefix (longest-first)
        for pref in _ALL_CJK_TRAINER_PREFIXES:
            if rest.startswith(pref) and len(rest) > len(pref):
                trainer_prefix = pref
                rest = rest[len(pref):].strip()
                break
        else:
            # 3. English possessive trainer prefix: Marnie's Morgrem, Team Rocket's Crobat ex, N's Zoroark ex
            m_en = _EN_TRAINER_RE.match(rest)
            if m_en:
                trainer_prefix = m_en.group(1).strip()
                rest = m_en.group(2).strip()

    # 4. Mega prefix (TW 超級 / JP メガ / EN Mega / classic XY M-EX)
    is_mega = False
    if rest.startswith('超級') and len(rest) > 2:
        is_mega = True
        rest = rest[2:].strip()
    elif rest.startswith('メガ') and len(rest) > 2:
        is_mega = True
        rest = rest[2:].strip()
    elif rest.casefold().startswith('mega ') and len(rest) > 5:
        is_mega = True
        rest = rest[5:].strip()
    elif _MEGA_M_PREFIX_RE.match(rest) and re.search(r'(?:EX|ex)$', rest):
        is_mega = True
        rest = _MEGA_M_PREFIX_RE.sub('', rest, count=1).strip()

    # 5. Regional form prefix (阿羅拉 / 伽勒爾 / 洗翠 / 帕底亞 / Alolan / Galarian / Hisuian / Paldean)
    regional_prefix = ''
    m_reg = _REGIONAL_RE.match(rest)
    if m_reg:
        regional_prefix = m_reg.group(1)
        rest = m_reg.group(2).strip()
    else:
        m_en_reg = _EN_REGIONAL_RE.match(rest)
        if m_en_reg:
            regional_prefix = m_en_reg.group(1).title()
            rest = m_en_reg.group(2).strip()

    # 6. Strip trailing rule-box suffixes (ex, EX, GX, V, VMAX, VSTAR, V-UNION, BREAK, X/Y/Z on Mega)
    species = rest
    if is_mega:
        species = _MEGA_XYZ_EX_RE.sub('', species).strip()
    for _ in range(3):
        updated = _RULE_SUFFIX_RE.sub('', species).strip()
        if updated == species:
            break
        species = updated
    if is_mega:
        species = _MEGA_TRAILING_XYZ_RE.sub('', species).strip()

    return ParsedPokemonName(trainer_prefix, is_mega, regional_prefix, species)


def _join_trainer_prefix(trainer_prefix: str, target: str) -> str:
    if not trainer_prefix:
        return target
    if trainer_prefix.endswith(('的', 'の')):
        return f'{trainer_prefix}{target}'
    return f'{trainer_prefix} {target}'


def _join_regional_prefix(regional_prefix: str, species: str) -> str:
    if not regional_prefix:
        return species
    return f'{regional_prefix} {species}'


# =============================================================================
# Tier 2: Comprehensive Static Evolution Parent Maps (TW + EN)
# =============================================================================

# Explicit Regional Form evolution parents (TW).
# Distinguishes regional-parent lines (e.g. 伽勒爾 堵攔熊 -> 伽勒爾 直衝熊, 帕底亞 土王 -> 帕底亞 烏波)
# from non-regional-parent lines (e.g. 阿羅拉 椰蛋樹 -> 蛋蛋, 阿羅拉 嘎啦嘎啦 -> 卡拉卡拉).
STATIC_REGIONAL_EVOLVES_FROM_TW: dict[str, str] = {
    # Alolan (阿羅拉)
    '阿羅拉 三地鼠': '阿羅拉 地鼠',
    '阿羅拉 椰蛋樹': '蛋蛋',
    '阿羅拉 隆隆石': '阿羅拉 小拳石',
    '阿羅拉 隆隆岩': '阿羅拉 隆隆石',
    '阿羅拉 嘎啦嘎啦': '卡拉卡拉',
    '阿羅拉 臭臭泥': '阿羅拉 臭泥',
    '阿羅拉 九尾': '阿羅拉 六尾',
    '阿羅拉 貓老大': '阿羅拉 喵喵',
    '阿羅拉 雷丘': '皮卡丘',
    '阿羅拉 拉達': '阿羅拉 小拉達',
    '阿羅拉 穿山王': '阿羅拉 穿山鼠',
    # Galarian (伽勒爾)
    '伽勒爾 魔靈珊瑚': '伽勒爾 太陽珊瑚',
    '伽勒爾 達摩狒狒': '伽勒爾 火紅不倒翁',
    '伽勒爾 直衝熊': '伽勒爾 蛇紋熊',
    '伽勒爾 堵攔熊': '伽勒爾 直衝熊',
    '伽勒爾 踏冰人偶': '伽勒爾 魔牆人偶',
    '伽勒爾 喵頭目': '伽勒爾 喵喵',
    '伽勒爾 烈焰馬': '伽勒爾 小火馬',
    '伽勒爾 死神板': '伽勒爾 哭哭面具',
    '伽勒爾 蔥遊兵': '伽勒爾 大蔥鴨',
    '伽勒爾 呆殼獸': '伽勒爾 呆呆獸',
    '伽勒爾 呆呆王': '伽勒爾 呆呆獸',
    '伽勒爾 雙彈瓦斯': '瓦斯彈',
    # Hisuian (洗翠)
    '洗翠 風速狗': '洗翠 卡蒂狗',
    '洗翠 冰岩怪': '冰寶',
    '洗翠 幽尾玄魚': '洗翠 野蠻鱸魚',
    '洗翠 勇士雄鷹': '毛頭小鷹',
    '洗翠 狙射樹梟': '投羽梟',
    '洗翠 頑皮雷彈': '洗翠 霹靂電球',
    '洗翠 黏美兒': '黏黏寶',
    '洗翠 黏美龍': '洗翠 黏美兒',
    '洗翠 裙兒小姐': '百合根娃娃',
    '洗翠 萬針魚': '洗翠 千針魚',
    '洗翠 大劍鬼': '雙刃丸',
    '洗翠 大狃拉': '洗翠 狃拉',
    '洗翠 火爆獸': '火岩鼠',
    '洗翠 索羅亞克': '洗翠 索羅亞',
    # Paldean (帕底亞)
    '帕底亞 土王': '帕底亞 烏波',
}

# Explicit Regional Form evolution parents (EN, cross-checked against work/cards-core.json).
STATIC_REGIONAL_EVOLVES_FROM_EN: dict[str, str] = {
    'Alolan Dugtrio': 'Alolan Diglett',
    'Alolan Exeggutor': 'Exeggcute',
    'Alolan Golem': 'Alolan Graveler',
    'Alolan Graveler': 'Alolan Geodude',
    'Alolan Marowak': 'Cubone',
    'Alolan Muk': 'Alolan Grimer',
    'Alolan Ninetales': 'Alolan Vulpix',
    'Alolan Persian': 'Alolan Meowth',
    'Alolan Raichu': 'Pikachu',
    'Alolan Raticate': 'Alolan Rattata',
    'Alolan Sandslash': 'Alolan Sandshrew',
    'Galarian Cursola': 'Galarian Corsola',
    'Galarian Darmanitan': 'Galarian Darumaka',
    'Galarian Linoone': 'Galarian Zigzagoon',
    'Galarian Mr. Rime': 'Galarian Mr. Mime',
    'Galarian Obstagoon': 'Galarian Linoone',
    'Galarian Perrserker': 'Galarian Meowth',
    'Galarian Rapidash': 'Galarian Ponyta',
    'Galarian Runerigus': 'Galarian Yamask',
    "Galarian Sirfetch'd": "Galarian Farfetch'd",
    'Galarian Slowbro': 'Galarian Slowpoke',
    'Galarian Slowking': 'Galarian Slowpoke',
    'Galarian Weezing': 'Koffing',
    'Hisuian Arcanine': 'Hisuian Growlithe',
    'Hisuian Avalugg': 'Bergmite',
    'Hisuian Basculegion': 'Hisuian Basculin',
    'Hisuian Braviary': 'Rufflet',
    'Hisuian Decidueye': 'Dartrix',
    'Hisuian Electrode': 'Hisuian Voltorb',
    'Hisuian Goodra': 'Hisuian Sliggoo',
    'Hisuian Lilligant': 'Petilil',
    'Hisuian Overqwil': 'Hisuian Qwilfish',
    'Hisuian Samurott': 'Dewott',
    'Hisuian Sliggoo': 'Goomy',
    'Hisuian Sneasler': 'Hisuian Sneasel',
    'Hisuian Typhlosion': 'Quilava',
    'Hisuian Zoroark': 'Hisuian Zorua',
    'Paldean Clodsire': 'Paldean Wooper',
}

# Comprehensive Traditional Chinese (TW official PTCG) base-species evolution parents
# covering all Standard H/I/J + G + classic/Expanded Stage 1 & Stage 2 lines,
# Trainer's Pokémon lines, and Mega Evolution ex lines.
STATIC_EVOLVES_FROM_TW: dict[str, str] = {
    # Gen 1 (Kanto)
    '妙蛙草': '妙蛙種子', '妙蛙花': '妙蛙草',
    '火恐龍': '小火龍', '噴火龍': '火恐龍',
    '卡咪龜': '傑尼龜', '水箭龜': '卡咪龜',
    '鐵甲蛹': '綠毛蟲', '巴大蝶': '鐵甲蛹',
    '鐵殼蛹': '獨角蟲', '大針蜂': '鐵殼蛹',
    '比比鳥': '波波', '大比鳥': '比比鳥',
    '拉達': '小拉達',
    '大嘴雀': '烈雀',
    '阿柏怪': '阿柏蛇',
    '雷丘': '皮卡丘',
    '穿山王': '穿山鼠',
    '尼多娜': '尼多蘭', '尼多后': '尼多娜',
    '尼多力諾': '尼多朗', '尼多王': '尼多力諾',
    '皮可西': '皮皮',
    '九尾': '六尾',
    '胖可丁': '胖丁',
    '大嘴蝠': '超音蝠', '叉字蝠': '大嘴蝠',
    '臭臭花': '走路草', '霸王花': '臭臭花', '美麗花': '臭臭花',
    '派拉斯特': '派拉斯',
    '摩魯蛾': '毛球',
    '三地鼠': '地鼠',
    '貓老大': '喵喵',
    '哥達鴨': '可達鴨',
    '火爆猴': '猴怪', '棄世猴': '火爆猴',
    '風速狗': '卡蒂狗',
    '蚊香君': '蚊香蝌蚪', '蚊香泳士': '蚊香君', '蚊香蛙皇': '蚊香君',
    '勇基拉': '凱西', '胡地': '勇基拉',
    '豪力': '腕力', '怪力': '豪力',
    '口呆花': '喇叭芽', '大食花': '口呆花',
    '毒刺水母': '瑪瑙水母',
    '隆隆石': '小拳石', '隆隆岩': '隆隆石',
    '烈焰馬': '小火馬',
    '呆殼獸': '呆呆獸', '呆呆王': '呆呆獸',
    '三合一磁怪': '小磁怪', '自爆磁怪': '三合一磁怪',
    '嘟嘟利': '嘟嘟',
    '白海獅': '小海獅',
    '臭臭泥': '臭泥',
    '刺甲貝': '大舌貝',
    '鬼斯通': '鬼斯', '耿鬼': '鬼斯通',
    '大鋼蛇': '大岩蛇',
    '引夢貘人': '催眠貘',
    '巨鉗蟹': '大鉗蟹',
    '頑皮雷彈': '霹靂電球',
    '椰蛋樹': '蛋蛋',
    '嘎啦嘎啦': '卡拉卡拉',
    '大舌舔': '大舌頭',
    '雙彈瓦斯': '瓦斯彈',
    '鑽角犀獸': '獨角犀牛', '超甲狂犀': '鑽角犀獸',
    '幸福蛋': '吉利蛋',
    '巨蔓藤': '蔓藤怪',
    '海刺龍': '墨海馬', '刺龍王': '海刺龍',
    '金魚王': '角金魚',
    '寶石海星': '海星星',
    '巨鉗螳螂': '飛天螳螂', '劈斧螳螂': '飛天螳螂',
    '電擊魔獸': '電擊獸',
    '鴨嘴炎獸': '鴨嘴火獸',
    '暴鯉龍': '鯉魚王',
    '水伊布': '伊布', '雷伊布': '伊布', '火伊布': '伊布',
    '太陽伊布': '伊布', '月亮伊布': '伊布', '葉伊布': '伊布',
    '冰伊布': '伊布', '仙子伊布': '伊布',
    '多邊獸Ⅱ': '多邊獸', '多邊獸2': '多邊獸', '多邊獸II': '多邊獸',
    '多邊獸Z': '多邊獸Ⅱ',
    '菊石獸': '古舊的貝殼化石', '多刺菊石獸': '菊石獸',
    '化石盔': '古舊的甲殼化石', '鐮刀盔': '化石盔',
    '化石翼龍': '古舊的秘密琥珀',
    '哈克龍': '迷你龍', '快龍': '哈克龍',

    # Gen 2 (Johto)
    '月桂葉': '菊草葉', '大竺葵': '月桂葉',
    '火岩鼠': '火球鼠', '火爆獸': '火岩鼠',
    '藍鱷': '小鋸鱷', '大力鱷': '藍鱷',
    '大尾立': '尾立',
    '貓頭夜鷹': '咕咕',
    '安瓢蟲': '芭瓢蟲',
    '阿利多斯': '圓絲蛛',
    '電燈怪': '燈籠魚',
    '波克基古': '波克比', '波克基斯': '波克基古',
    '天然鳥': '天然雀',
    '茸茸羊': '咩利羊', '電龍': '茸茸羊',
    '瑪力露麗': '瑪力露',
    '毽子花': '毽子草', '毽子棉': '毽子花',
    '雙尾怪手': '長尾怪手',
    '向日花怪': '向日種子',
    '遠古巨蜓': '蜻蜻蜓',
    '沼王': '烏波',
    '烏鴉頭頭': '黑暗鴉',
    '夢妖魔': '夢妖',
    '奇麒麟': '麒麟奇',
    '佛烈托斯': '榛果球',
    '土龍節節': '土龍弟弟',
    '天蠍王': '天蠍',
    '布魯皇': '布魯',
    '瑪狃拉': '狃拉',
    '圈圈熊': '熊寶寶', '月月熊': '圈圈熊',
    '熔岩蝸牛': '熔岩蟲',
    '長毛豬': '小山豬', '象牙豬': '長毛豬',
    '章魚桶': '鐵炮魚',
    '黑魯加': '戴魯比',
    '頓甲': '小小象',
    '詭角鹿': '驚角鹿',
    '沙基拉斯': '幼基拉斯', '班基拉斯': '沙基拉斯',

    # Gen 3 (Hoenn)
    '森林蜥蜴': '木守宮', '蜥蜴王': '森林蜥蜴',
    '力壯雞': '火稚雞', '火焰雞': '力壯雞',
    '沼躍魚': '水躍魚', '巨沼怪': '沼躍魚',
    '大狼犬': '土狼犬',
    '直衝熊': '蛇紋熊',
    '甲殼繭': '刺尾蟲', '狩獵鳳蝶': '甲殼繭',
    '盾甲繭': '刺尾蟲', '毒粉蛾': '盾甲繭',
    '蓮帽小童': '蓮葉童子', '樂天河童': '蓮帽小童',
    '長鼻葉': '橡實果', '狡猾天狗': '長鼻葉',
    '大王燕': '傲骨燕',
    '大嘴鷗': '長翅鷗',
    '奇魯莉安': '拉魯拉絲', '沙奈朵': '奇魯莉安', '艾路雷朵': '奇魯莉安',
    '雨翅蛾': '溜溜糖球',
    '斗笠菇': '蘑蘑菇',
    '過動猿': '懶人獺', '請假王': '過動猿',
    '鐵面忍者': '土居忍士', '脫殼忍者': '土居忍士',
    '吼爆彈': '咕妞妞', '爆音怪': '吼爆彈',
    '鐵掌力士': '幕下力士',
    '大朝北鼻': '朝北鼻',
    '優雅貓': '向尾喵',
    '可多拉': '可可多拉', '波士可多拉': '可多拉',
    '恰雷姆': '瑪沙那',
    '雷電獸': '落雷獸',
    '羅絲雷朵': '毒薔薇',
    '吞食獸': '溶食獸',
    '巨牙鯊': '利牙魚',
    '吼鯨王': '吼吼鯨',
    '噴火駝': '呆火駝',
    '噗噗豬': '跳跳豬',
    '超音波幼蟲': '大顎蟻', '沙漠蜻蜓': '超音波幼蟲',
    '夢歌仙人掌': '刺球仙人掌',
    '七夕青鳥': '青綿鳥',
    '鯰魚王': '泥泥鰍',
    '鐵螯龍蝦': '龍蝦小兵',
    '念力土偶': '天秤偶',
    '觸手百合': '古舊的根狀化石', '搖籃百合': '觸手百合',
    '太古羽蟲': '謎之化石', '太古盔甲': '太古羽蟲',
    '美納斯': '醜醜魚',
    '詛咒娃娃': '怨影娃娃',
    '彷徨夜靈': '夜巡靈', '徬徨夜靈': '夜巡靈', '黑夜魔靈': '彷徨夜靈',
    '冰鬼護': '雪童子', '雪妖女': '雪童子',
    '海魔獅': '海豹球', '帝牙海獅': '海魔獅',
    '獵斑魚': '珍珠貝', '櫻花魚': '珍珠貝',
    '甲殼龍': '寶貝龍', '暴飛龍': '甲殼龍',
    '金屬怪': '鐵啞鈴', '巨金怪': '金屬怪',

    # Gen 4 (Sinnoh)
    '樹林龜': '草苗龜', '土台龜': '樹林龜',
    '猛火猴': '小火焰猴', '烈焰猴': '猛火猴',
    '波皇子': '波加曼', '帝王拿波': '波皇子',
    '姆克鳥': '姆克兒', '姆克鷹': '姆克鳥',
    '大尾狸': '大牙狸',
    '音箱蟀': '圓法師',
    '勒克貓': '小貓怪', '倫琴貓': '勒克貓',
    '頭蓋龍': '古舊的頭蓋化石', '戰槌龍': '頭蓋龍',
    '盾甲龍': '古舊的盾牌化石', '護城龍': '盾甲龍',
    '結草貴婦': '結草兒', '紳士蛾': '結草兒',
    '蜂女王': '三蜜蜂',
    '浮潛鼬': '泳圈鼬',
    '櫻花兒': '櫻花寶',
    '海兔獸': '無殼海兔',
    '隨風球': '飄飄球',
    '長耳兔': '捲捲耳',
    '東施喵': '魅力喵',
    '坦克臭鼬': '臭鼬噗',
    '青銅鐘': '銅鏡怪',
    '尖牙陸鯊': '圓陸鯊', '烈咬陸鯊': '尖牙陸鯊',
    '路卡利歐': '利歐路',
    '河馬獸': '沙河馬',
    '龍王蠍': '鉗尾蠍',
    '毒骷蛙': '不良蛙',
    '霓虹魚': '螢光魚',
    '暴雪王': '雪笠怪',

    # Gen 5 (Unova)
    '青藤蛇': '藤藤蛇', '君主蛇': '青藤蛇',
    '炒炒豬': '暖暖豬', '炎武王': '炒炒豬',
    '雙刃丸': '水水獺', '大劍鬼': '雙刃丸',
    '步哨鼠': '探探鼠',
    '哈約克': '小約克', '長毛狗': '哈約克',
    '酷豹': '扒手貓',
    '花椰猿': '花椰猴', '爆香猿': '爆香猴', '冷水猿': '冷水猴',
    '夢夢蝕': '食夢夢',
    '咕咕鴿': '豆豆鴿', '高傲雉雞': '咕咕鴿',
    '雷電斑馬': '斑斑馬',
    '地幔岩': '石丸子', '龐岩怪': '地幔岩',
    '心蝙蝠': '滾滾蝙蝠',
    '龍頭地鼠': '螺釘地鼠',
    '鐵骨土人': '搬運小匠', '修建老匠': '鐵骨土人',
    '藍蟾蜍': '圓蝌蚪', '蟾蜍王': '藍蟾蜍',
    '寶包繭': '蟲寶包', '保姆蟲': '寶包繭',
    '車輪毬': '百足蜈蚣', '蜈蚣王': '車輪毬',
    '風妖精': '木棉球',
    '裙兒小姐': '百合根娃娃',
    '混混鱷': '黑眼鱷', '流氓鱷': '混混鱷',
    '達摩狒狒': '火紅不倒翁',
    '岩殿居蟹': '石居蟹',
    '頭巾混混': '滑滑小子',
    '死神棺': '哭哭面具',
    '原蓋海龜': '古舊的背蓋化石', '肋骨海龜': '原蓋海龜',
    '始祖小鳥': '古舊的羽毛化石', '始祖大鳥': '始祖小鳥',
    '灰塵山': '破破袋',
    '索羅亞克': '索羅亞',
    '奇諾栗鼠': '泡沫栗鼠',
    '哥德小童': '哥德寶寶', '哥德小姐': '哥德小童',
    '雙卵細胞球': '單卵細胞球', '人造細胞卵': '雙卵細胞球',
    '舞天鵝': '鴨寶寶',
    '多多冰': '迷你冰', '雙倍多多冰': '多多冰',
    '萌芽鹿': '四季鹿',
    '騎士蝸牛': '蓋蓋蟲',
    '敗露球菇': '哎呀球菇',
    '胖嘟嘟': '輕飄飄',
    '電蜘蛛': '電電蟲',
    '堅果啞鈴': '種子鐵球',
    '齒輪組': '齒輪兒', '齒輪怪': '齒輪組',
    '麻麻鰻': '麻麻小魚', '麻麻鰻魚王': '麻麻鰻',
    '大宇怪': '小灰怪',
    '燈火幽靈': '燭光靈', '水晶燈火靈': '燈火幽靈',
    '斧牙龍': '牙牙', '雙斧戰龍': '斧牙龍',
    '凍原熊': '噴嚏熊',
    '敏捷蟲': '小嘴蝸',
    '師父鼬': '功夫鼬',
    '泥偶巨人': '泥偶小人',
    '劈斬司令': '駒刀小兵', '仆斬將軍': '劈斬司令',
    '勇士雄鷹': '毛頭小鷹',
    '禿鷹娜': '禿鷹丫頭',
    '雙首暴龍': '單首龍', '三首惡龍': '雙首暴龍',
    '火神蛾': '燃燒蟲',

    # Gen 6 (Kalos)
    '胖胖哈力': '哈力栗', '布里卡隆': '胖胖哈力',
    '長尾火狐': '火狐狸', '妖火紅狐': '長尾火狐',
    '呱頭蛙': '呱呱泡蛙', '甲賀忍蛙': '呱頭蛙',
    '掘地兔': '掘掘兔',
    '火箭雀': '小箭雀', '烈箭鷹': '火箭雀',
    '粉蝶蛹': '粉蝶蟲', '彩粉蝶': '粉蝶蛹',
    '火炎獅': '小獅獅',
    '花葉蒂': '花蓓蓓', '花潔夫人': '花葉蒂',
    '坐騎山羊': '坐騎小羊',
    '霸道熊貓': '頑皮熊貓',
    '超能妙喵': '妙喵',
    '雙劍鞘': '獨劍鞘', '堅盾劍怪': '雙劍鞘',
    '芳香精': '粉香香',
    '胖甜妮': '綿綿泡芙',
    '烏賊王': '好啦魷',
    '龜足巨鎧': '龜腳腳',
    '毒藻龍': '垃垃藻',
    '鋼炮臂蝦': '鐵臂槍蝦',
    '光電傘蜥': '傘電蜥',
    '寶寶暴龍': '古舊的顎之化石', '怪顎龍': '寶寶暴龍',
    '冰雪龍': '古舊的鰭之化石', '冰雪巨龍': '冰雪龍',
    '黏美兒': '黏黏寶', '黏美龍': '黏美兒',
    '朽木妖': '小木靈',
    '南瓜怪人': '南瓜精',
    '冰岩怪': '冰寶',
    '音波龍': '嗡蝠',

    # Gen 7 (Alola)
    '投羽梟': '木木梟', '狙射樹梟': '投羽梟',
    '炎熱喵': '火斑喵', '熾焰咆哮虎': '炎熱喵',
    '花漾海獅': '球球海獅', '西獅海壬': '花漾海獅',
    '喇叭啄鳥': '小篤兒', '銃嘴大鳥': '喇叭啄鳥',
    '貓鼬探長': '貓鼬少',
    '蟲電寶': '強顎雞母蟲', '鍬農炮蟲': '蟲電寶',
    '好勝毛蟹': '好勝蟹',
    '蝶結萌虻': '萌虻',
    '鬃岩狼人': '岩狗狗',
    '超壞星': '好壞星',
    '重泥挽馬': '泥驢仔',
    '滴蛛霸': '滴蛛',
    '蘭螳花': '偽螳草',
    '燈罩夜菇': '睡睡菇',
    '焰后蜥': '夜盜火蜥',
    '穿著熊': '童偶熊',
    '甜舞妮': '甜竹竹', '甜冷美后': '甜舞妮',
    '具甲武者': '膽小蟲',
    '噬沙堡爺': '沙丘娃',
    '銀伴戰獸': '屬性：空',
    '鱗甲龍': '心鱗寶', '杖尾鱗甲龍': '鱗甲龍',
    '科斯莫姆': '科斯莫古', '索爾迦雷歐': '科斯莫姆', '露奈雅拉': '科斯莫姆',
    '四顎針龍': '毒貝比',
    '美錄梅塔': '美錄坦',

    # Gen 8 (Galar / Hisui)
    '啪咚猴': '敲音猴', '轟擂金剛猩': '啪咚猴',
    '騰蹴小將': '炎兔兒', '閃焰王牌': '騰蹴小將',
    '變澀蜥': '淚眼蜥', '千面避役': '變澀蜥',
    '藏飽栗鼠': '貪心栗鼠',
    '藍鴉': '稚山雀', '鋼鎧鴉': '藍鴉',
    '天罩蟲': '索偵蟲', '以歐路普': '天罩蟲',
    '狐大盜': '偷兒狐',
    '白蓬蓬': '幼棉棉',
    '毛毛角羊': '毛辮羊',
    '暴噬龜': '咬咬龜',
    '逐電犬': '來電汪',
    '大炭車': '小炭仔', '巨炭山': '大炭車',
    '蘋裹龍': '啃果蟲', '豐蜜龍': '啃果蟲', '裹蜜蟲': '啃果蟲', '蜜集大蛇': '裹蜜蟲',
    '沙螺蟒': '沙包蛇',
    '戽斗尖梭': '刺梭魚',
    '顫弦蠑螈': '毒電嬰',
    '焚焰蚣': '燒火蚣',
    '八爪武師': '拳拳蛸',
    '怖思壺': '來悲茶',
    '提布莉姆': '迷布莉姆', '布莉姆溫': '提布莉姆',
    '詐唬魔': '搗蛋小妖', '長毛巨魔': '詐唬魔',
    '霜奶仙': '小仙奶',
    '雪絨蛾': '雪吞蟲',
    '大王銅象': '銅象',
    '雷鳥龍': '珍貴化石', '雷鳥海獸': '珍貴化石', '鰓魚龍': '珍貴化石', '鰓魚海獸': '珍貴化石',
    '鋁鋼橋龍': '鋁鋼龍',
    '多龍奇': '多龍梅西亞', '多龍巴魯托': '多龍奇',
    '一擊武道熊師': '熊徒弟', '連擊武道熊師': '熊徒弟', '武道熊師': '熊徒弟',
    # Unprefixed regional-exclusive species aliases (some sources omit region prefix)
    '堵攔熊': '伽勒爾 直衝熊',
    '喵頭目': '伽勒爾 喵喵',
    '魔靈珊瑚': '伽勒爾 太陽珊瑚',
    '蔥遊兵': '伽勒爾 大蔥鴨',
    '踏冰人偶': '伽勒爾 魔牆人偶',
    '死神板': '伽勒爾 哭哭面具',
    '幽尾玄魚': '洗翠 野蠻鱸魚',
    '萬針魚': '洗翠 千針魚',
    '大狃拉': '洗翠 狃拉',
    '土王': '帕底亞 烏波',

    # Gen 9 (Paldea)
    '蒂蕾喵': '新葉喵', '魔幻假面喵': '蒂蕾喵',
    '炙燙鱷': '呆火鱷', '骨紋巨聲鱷': '炙燙鱷',
    '湧躍鴨': '潤水鴨', '狂歡浪舞鴨': '湧躍鴨',
    '飄香豚': '愛吃豚',
    '操陷蛛': '團珠蛛',
    '烈腿蝗': '豆蟋蟀',
    '布土撥': '布撥', '巴布土撥': '布土撥',
    '一家鼠': '一對鼠',
    '麻花犬': '狗仔包',
    '奧利紐': '迷你芙', '奧利瓦': '奧利紐',
    '鹽石壘': '鹽石寶', '鹽石巨靈': '鹽石壘',
    '紅蓮鎧騎': '炭小侍', '蒼炎刃鬼': '炭小侍',
    '電肚蛙': '光蚪仔',
    '大電海燕': '電海燕',
    '獒教父': '偶叫獒',
    '塗標客': '滋汁鼴',
    '怖納噬草': '納噬草',
    '陸地水母': '原野水母',
    '狠辣椒': '熱辣娃',
    '蟲甲聖': '蟲滾泥',
    '超能豔鴕': '飄飄雛',
    '巧鍛匠': '小鍛匠', '巨鍛匠': '巧鍛匠',
    '三海地鼠': '海地鼠',
    '海豚俠': '波普海豚',
    '普隆隆姆': '噗隆隆',
    '晶光花': '晶光芽',
    '墓揚犬': '墓仔狗',
    '浩大鯨': '走鯨',
    '凍脊龍': '涼脊龍', '戟脊龍': '凍脊龍',
    '賽富豪': '索財靈',
    '來悲粗茶': '斯魔茶',
}

# Complete English evolution parents extracted from Battle Subway cards-core.json (472 base species).
STATIC_EVOLVES_FROM_EN: dict[str, str] = {
    'Abomasnow': 'Snover', 'Accelgor': 'Shelmet', 'Aegislash': 'Doublade', 'Aerodactyl': 'Antique Old Amber',
    'Aggron': 'Lairon', 'Alakazam': 'Kadabra', 'Alcremie': 'Milcery', 'Altaria': 'Swablu',
    'Amaura': 'Antique Sail Fossil', 'Ambipom': 'Aipom', 'Amoonguss': 'Foongus', 'Ampharos': 'Flaaffy',
    'Annihilape': 'Primeape', 'Anorith': 'Unidentified Fossil', 'Appletun': 'Applin', 'Araquanid': 'Dewpider',
    'Arbok': 'Ekans', 'Arboliva': 'Dolliv', 'Arcanine': 'Growlithe', 'Archaludon': 'Duraludon',
    'Archen': 'Antique Plume Fossil', 'Archeops': 'Archen', 'Arctibax': 'Frigibax', 'Arctovish': 'Rare Fossil',
    'Arctozolt': 'Rare Fossil', 'Ariados': 'Spinarak', 'Armaldo': 'Anorith', 'Armarouge': 'Charcadet',
    'Aromatisse': 'Spritzee', 'Aurorus': 'Amaura', 'Avalugg': 'Bergmite', 'Azumarill': 'Marill',
    'Banette': 'Shuppet', 'Barbaracle': 'Binacle', 'Barraskewda': 'Arrokuda', 'Bastiodon': 'Shieldon',
    'Baxcalibur': 'Arctibax', 'Bayleef': 'Chikorita', 'Beartic': 'Cubchoo', 'Beautifly': 'Silcoon',
    'Beedrill': 'Kakuna', 'Beheeyem': 'Elgyem', 'Bellibolt': 'Tadbulb', 'Bellossom': 'Gloom',
    'Bewear': 'Stufful', 'Bibarel': 'Bidoof', 'Bisharp': 'Pawniard', 'Blastoise': 'Wartortle',
    'Blaziken': 'Combusken', 'Blissey': 'Chansey', 'Boldore': 'Roggenrola', 'Boltund': 'Yamper',
    'Braixen': 'Fennekin', 'Brambleghast': 'Bramblin', 'Braviary': 'Rufflet', 'Breloom': 'Shroomish',
    'Brionne': 'Popplio', 'Bronzong': 'Bronzor', 'Butterfree': 'Metapod', 'Cacturne': 'Cacnea',
    'Camerupt': 'Numel', 'Carkol': 'Rolycoly', 'Carracosta': 'Tirtouga', 'Cascoon': 'Wurmple',
    'Centiskorch': 'Sizzlipede', 'Ceruledge': 'Charcadet', 'Cetitan': 'Cetoddle', 'Chandelure': 'Lampent',
    'Charizard': 'Charmeleon', 'Charjabug': 'Grubbin', 'Charmeleon': 'Charmander', 'Cherrim': 'Cherubi',
    'Chesnaught': 'Quilladin', 'Cinccino': 'Minccino', 'Cinderace': 'Raboot', 'Clawitzer': 'Clauncher',
    'Claydol': 'Baltoy', 'Clefable': 'Clefairy', 'Cloyster': 'Shellder', 'Coalossal': 'Carkol',
    'Cofagrigus': 'Yamask', 'Combusken': 'Torchic', 'Conkeldurr': 'Gurdurr', 'Copperajah': 'Cufant',
    'Corviknight': 'Corvisquire', 'Corvisquire': 'Rookidee', 'Cosmoem': 'Cosmog', 'Crabominable': 'Crabrawler',
    'Cradily': 'Lileep', 'Cranidos': 'Antique Skull Fossil', 'Crawdaunt': 'Corphish', 'Crobat': 'Golbat',
    'Crocalor': 'Fuecoco', 'Croconaw': 'Totodile', 'Crustle': 'Dwebble', 'Dachsbun': 'Fidough',
    'Darmanitan': 'Darumaka', 'Dartrix': 'Rowlet', 'Decidueye': 'Dartrix', 'Delcatty': 'Skitty',
    'Delphox': 'Braixen', 'Dewgong': 'Seel', 'Dewott': 'Oshawott', 'Diggersby': 'Bunnelby',
    'Dipplin': 'Applin', 'Dodrio': 'Doduo', 'Dolliv': 'Smoliv', 'Donphan': 'Phanpy',
    'Dottler': 'Blipbug', 'Doublade': 'Honedge', 'Dracovish': 'Rare Fossil', 'Dracozolt': 'Rare Fossil',
    'Dragalge': 'Skrelp', 'Dragapult': 'Drakloak', 'Dragonair': 'Dratini', 'Dragonite': 'Dragonair',
    'Drakloak': 'Dreepy', 'Drapion': 'Skorupi', 'Drednaw': 'Chewtle', 'Drifblim': 'Drifloon',
    'Drizzile': 'Sobble', 'Dubwool': 'Wooloo', 'Dudunsparce': 'Dunsparce', 'Dugtrio': 'Diglett',
    'Duosion': 'Solosis', 'Dusclops': 'Duskull', 'Dusknoir': 'Dusclops', 'Dustox': 'Cascoon',
    'Eelektrik': 'Tynamo', 'Eelektross': 'Eelektrik', 'Eldegoss': 'Gossifleur', 'Electivire': 'Electabuzz',
    'Electrode': 'Voltorb', 'Emboar': 'Pignite', 'Empoleon': 'Prinplup', 'Escavalier': 'Karrablast',
    'Espathra': 'Flittle', 'Espeon': 'Eevee', 'Excadrill': 'Drilbur', 'Exeggutor': 'Exeggcute',
    'Exploud': 'Loudred', 'Farigiraf': 'Girafarig', 'Fearow': 'Spearow', 'Feraligatr': 'Croconaw',
    'Ferrothorn': 'Ferroseed', 'Flaaffy': 'Mareep', 'Flapple': 'Applin', 'Flareon': 'Eevee',
    'Fletchinder': 'Fletchling', 'Floatzel': 'Buizel', 'Floette': 'Flabébé', 'Floragato': 'Sprigatito',
    'Florges': 'Floette', 'Flygon': 'Vibrava', 'Forretress': 'Pineco', 'Fraxure': 'Axew',
    'Frogadier': 'Froakie', 'Froslass': 'Snorunt', 'Frosmoth': 'Snom', 'Furret': 'Sentret',
    'Gabite': 'Gible', 'Gallade': 'Kirlia', 'Galvantula': 'Joltik', 'Garbodor': 'Trubbish',
    'Garchomp': 'Gabite', 'Gardevoir': 'Kirlia', 'Garganacl': 'Naclstack', 'Gastrodon': 'Shellos',
    'Gengar': 'Haunter', 'Gholdengo': 'Gimmighoul', 'Gigalith': 'Boldore', 'Glaceon': 'Eevee',
    'Glalie': 'Snorunt', 'Glimmora': 'Glimmet', 'Gliscor': 'Gligar', 'Gloom': 'Oddish',
    'Gogoat': 'Skiddo', 'Golbat': 'Zubat', 'Golduck': 'Psyduck', 'Golem': 'Graveler',
    'Golisopod': 'Wimpod', 'Golurk': 'Golett', 'Goodra': 'Sliggoo', 'Gorebyss': 'Clamperl',
    'Gothitelle': 'Gothorita', 'Gothorita': 'Gothita', 'Gourgeist': 'Pumpkaboo', 'Grafaiai': 'Shroodle',
    'Granbull': 'Snubbull', 'Grapploct': 'Clobbopus', 'Graveler': 'Geodude', 'Greedent': 'Skwovet',
    'Greninja': 'Frogadier', 'Grimmsnarl': 'Morgrem', 'Grotle': 'Turtwig', 'Grovyle': 'Treecko',
    'Grumpig': 'Spoink', 'Gumshoos': 'Yungoos', 'Gurdurr': 'Timburr', 'Gyarados': 'Magikarp',
    'Hakamo-o': 'Jangmo-o', 'Hariyama': 'Makuhita', 'Hatterene': 'Hattrem', 'Hattrem': 'Hatenna',
    'Haunter': 'Gastly', 'Haxorus': 'Fraxure', 'Heliolisk': 'Helioptile', 'Herdier': 'Lillipup',
    'Hippowdon': 'Hippopotas', 'Honchkrow': 'Murkrow', 'Houndoom': 'Houndour', 'Houndstone': 'Greavard',
    'Huntail': 'Clamperl', 'Hydrapple': 'Dipplin', 'Hydreigon': 'Zweilous', 'Hypno': 'Drowzee',
    'Incineroar': 'Torracat', 'Infernape': 'Monferno', 'Inteleon': 'Drizzile', 'Ivysaur': 'Bulbasaur',
    'Jellicent': 'Frillish', 'Jolteon': 'Eevee', 'Jumpluff': 'Skiploom', 'Kabuto': 'Antique Dome Fossil',
    'Kabutops': 'Kabuto', 'Kadabra': 'Abra', 'Kakuna': 'Weedle', 'Kilowattrel': 'Wattrel',
    'Kingambit': 'Bisharp', 'Kingdra': 'Seadra', 'Kingler': 'Krabby', 'Kirlia': 'Ralts',
    'Klang': 'Klink', 'Kleavor': 'Scyther', 'Klinklang': 'Klang', 'Kommo-o': 'Hakamo-o',
    'Kricketune': 'Kricketot', 'Krokorok': 'Sandile', 'Krookodile': 'Krokorok', 'Lairon': 'Aron',
    'Lampent': 'Litwick', 'Lanturn': 'Chinchou', 'Leafeon': 'Eevee', 'Leavanny': 'Swadloon',
    'Ledian': 'Ledyba', 'Lickilicky': 'Lickitung', 'Liepard': 'Purrloin', 'Lileep': 'Antique Root Fossil',
    'Lilligant': 'Petilil', 'Linoone': 'Zigzagoon', 'Lokix': 'Nymble', 'Lombre': 'Lotad',
    'Lopunny': 'Buneary', 'Loudred': 'Whismur', 'Lucario': 'Riolu', 'Ludicolo': 'Lombre',
    'Lumineon': 'Finneon', 'Lunala': 'Cosmoem', 'Lurantis': 'Fomantis', 'Luxio': 'Shinx',
    'Luxray': 'Luxio', 'Lycanroc': 'Rockruff', 'Mabosstiff': 'Maschiff', 'Machamp': 'Machoke',
    'Machoke': 'Machop', 'Magcargo': 'Slugma', 'Magmortar': 'Magmar', 'Magneton': 'Magnemite',
    'Magnezone': 'Magneton', 'Malamar': 'Inkay', 'Mamoswine': 'Piloswine', 'Mandibuzz': 'Vullaby',
    'Manectric': 'Electrike', 'Marowak': 'Cubone', 'Marshtomp': 'Mudkip', 'Masquerain': 'Surskit',
    'Maushold': 'Tandemaus', 'Medicham': 'Meditite', 'Meganium': 'Bayleef', 'Melmetal': 'Meltan',
    'Meowscarada': 'Floragato', 'Meowstic': 'Espurr', 'Metagross': 'Metang', 'Metang': 'Beldum',
    'Metapod': 'Caterpie', 'Mienshao': 'Mienfoo', 'Mightyena': 'Poochyena', 'Milotic': 'Feebas',
    'Mismagius': 'Misdreavus', 'Monferno': 'Chimchar', 'Morgrem': 'Impidimp', 'Mothim': 'Burmy',
    'Mudsdale': 'Mudbray', 'Muk': 'Grimer', 'Musharna': 'Munna', 'Naclstack': 'Nacli',
    'Naganadel': 'Poipole', 'Nidoking': 'Nidorino', 'Nidoqueen': 'Nidorina', 'Nidorina': 'Nidoran♀',
    'Nidorino': 'Nidoran♂', 'Ninetales': 'Vulpix', 'Ninjask': 'Nincada', 'Noctowl': 'Hoothoot',
    'Noivern': 'Noibat', 'Nuzleaf': 'Seedot', 'Octillery': 'Remoraid', 'Oinkologne': 'Lechonk',
    'Omanyte': 'Antique Helix Fossil', 'Omastar': 'Omanyte', 'Orbeetle': 'Dottler', 'Palafin': 'Finizen',
    'Palossand': 'Sandygast', 'Palpitoad': 'Tympole', 'Pangoro': 'Pancham', 'Parasect': 'Paras',
    'Pawmo': 'Pawmi', 'Pawmot': 'Pawmo', 'Pelipper': 'Wingull', 'Persian': 'Meowth',
    'Pidgeot': 'Pidgeotto', 'Pidgeotto': 'Pidgey', 'Pignite': 'Tepig', 'Piloswine': 'Swinub',
    'Politoed': 'Poliwhirl', 'Poliwhirl': 'Poliwag', 'Poliwrath': 'Poliwhirl', 'Polteageist': 'Sinistea',
    'Porygon-Z': 'Porygon2', 'Porygon2': 'Porygon', 'Primarina': 'Brionne', 'Primeape': 'Mankey',
    'Prinplup': 'Piplup', 'Probopass': 'Nosepass', 'Pupitar': 'Larvitar', 'Purugly': 'Glameow',
    'Pyroar': 'Litleo', 'Quagsire': 'Wooper', 'Quaquaval': 'Quaxwell', 'Quaxwell': 'Quaxly',
    'Quilava': 'Cyndaquil', 'Quilladin': 'Chespin', 'Raboot': 'Scorbunny', 'Rabsca': 'Rellor',
    'Raichu': 'Pikachu', 'Rampardos': 'Cranidos', 'Rapid Strike Urshifu': 'Kubfu', 'Rapidash': 'Ponyta',
    'Raticate': 'Rattata', 'Reuniclus': 'Duosion', 'Revavroom': 'Varoom', 'Rhydon': 'Rhyhorn',
    'Rhyperior': 'Rhydon', 'Ribombee': 'Cutiefly', 'Rillaboom': 'Thwackey', 'Roserade': 'Roselia',
    'Salamence': 'Shelgon', 'Salazzle': 'Salandit', 'Samurott': 'Dewott', 'Sandaconda': 'Silicobra',
    'Sandslash': 'Sandshrew', 'Sawsbuck': 'Deerling', 'Sceptile': 'Grovyle', 'Scizor': 'Scyther',
    'Scolipede': 'Whirlipede', 'Scovillain': 'Capsakid', 'Scrafty': 'Scraggy', 'Seadra': 'Horsea',
    'Seaking': 'Goldeen', 'Sealeo': 'Spheal', 'Seismitoad': 'Palpitoad', 'Serperior': 'Servine',
    'Servine': 'Snivy', 'Sharpedo': 'Carvanha', 'Shedinja': 'Nincada', 'Shelgon': 'Bagon',
    'Shieldon': 'Antique Armor Fossil', 'Shiftry': 'Nuzleaf', 'Shiinotic': 'Morelull', 'Silcoon': 'Wurmple',
    'Silvally': 'Type: Null', 'Simipour': 'Panpour', 'Simisage': 'Pansage', 'Simisear': 'Pansear',
    'Single Strike Urshifu': 'Kubfu', 'Sinistcha': 'Poltchageist', 'Skeledirge': 'Crocalor', 'Skiploom': 'Hoppip',
    'Skuntank': 'Stunky', 'Slaking': 'Vigoroth', 'Sliggoo': 'Goomy', 'Slowbro': 'Slowpoke',
    'Slowking': 'Slowpoke', 'Slurpuff': 'Swirlix', 'Solgaleo': 'Cosmoem', 'Spewpa': 'Scatterbug',
    'Spidops': 'Tarountula', 'Staraptor': 'Staravia', 'Staravia': 'Starly', 'Starmie': 'Staryu',
    'Steelix': 'Onix', 'Steenee': 'Bounsweet', 'Stoutland': 'Herdier', 'Sunflora': 'Sunkern',
    'Swadloon': 'Sewaddle', 'Swalot': 'Gulpin', 'Swampert': 'Marshtomp', 'Swanna': 'Ducklett',
    'Swellow': 'Taillow', 'Swoobat': 'Woobat', 'Sylveon': 'Eevee', 'Talonflame': 'Fletchinder',
    'Tangrowth': 'Tangela', 'Tentacruel': 'Tentacool', 'Thievul': 'Nickit', 'Thwackey': 'Grookey',
    'Tinkaton': 'Tinkatuff', 'Tinkatuff': 'Tinkatink', 'Tirtouga': 'Antique Cover Fossil', 'Toedscruel': 'Toedscool',
    'Togekiss': 'Togetic', 'Togetic': 'Togepi', 'Torracat': 'Litten', 'Torterra': 'Grotle',
    'Toucannon': 'Trumbeak', 'Toxapex': 'Mareanie', 'Toxicroak': 'Croagunk', 'Toxtricity': 'Toxel',
    'Tranquill': 'Pidove', 'Trevenant': 'Phantump', 'Trumbeak': 'Pikipek', 'Tsareena': 'Steenee',
    'Typhlosion': 'Quilava', 'Tyranitar': 'Pupitar', 'Tyrantrum': 'Tyrunt', 'Tyrunt': 'Antique Jaw Fossil',
    'Umbreon': 'Eevee', 'Unfezant': 'Tranquill', 'Ursaluna': 'Ursaring', 'Ursaring': 'Teddiursa',
    'Vanillish': 'Vanillite', 'Vanilluxe': 'Vanillish', 'Vaporeon': 'Eevee', 'Venomoth': 'Venonat',
    'Venusaur': 'Ivysaur', 'Vespiquen': 'Combee', 'Vibrava': 'Trapinch', 'Victreebel': 'Weepinbell',
    'Vigoroth': 'Slakoth', 'Vikavolt': 'Charjabug', 'Vileplume': 'Gloom', 'Vivillon': 'Spewpa',
    'Volcarona': 'Larvesta', 'Wailord': 'Wailmer', 'Walrein': 'Sealeo', 'Wartortle': 'Squirtle',
    'Watchog': 'Patrat', 'Weavile': 'Sneasel', 'Weepinbell': 'Bellsprout', 'Weezing': 'Koffing',
    'Whimsicott': 'Cottonee', 'Whirlipede': 'Venipede', 'Whiscash': 'Barboach', 'Wigglytuff': 'Jigglypuff',
    'Wormadam': 'Burmy', 'Wugtrio': 'Wiglett', 'Wyrdeer': 'Stantler', 'Xatu': 'Natu',
    'Yanmega': 'Yanma', 'Zebstrika': 'Blitzle', 'Zoroark': 'Zorua', 'Zweilous': 'Deino',
}

_STATIC_REGIONAL_INDEX: dict[str, str] = {
    normalize_card_name(k): v
    for mapping in (STATIC_REGIONAL_EVOLVES_FROM_TW, STATIC_REGIONAL_EVOLVES_FROM_EN)
    for k, v in mapping.items()
}

_STATIC_SPECIES_INDEX: dict[str, str] = {
    normalize_card_name(k): v
    for mapping in (STATIC_EVOLVES_FROM_TW, STATIC_EVOLVES_FROM_EN)
    for k, v in mapping.items()
}


# =============================================================================
# Tier 1 + Tier 2 Resolution API
# =============================================================================

CatalogParentIndex = Mapping[str, str] | tuple[Mapping[str, str], Mapping[str, str]]


def build_catalog_parent_index(
    core: Mapping[str, Mapping[str, Any]],
    locale_zh_tw: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, str], dict[str, str]]:
    """Build deterministic Tier-1 lookup tables from cards that already have ``evolves_from_name``.

    Returns ``(regional_parents, species_parents)`` keyed by ``normalize_card_name(...)``
    with trainer prefixes stripped so the parent species can be re-prefixed cleanly for
    any Trainer's Pokémon sharing the same species.
    """
    regional_parents: dict[str, str] = {}
    species_parents: dict[str, str] = {}
    for key in sorted(core):
        row = core[key]
        if row.get('supertype') != 'pokemon':
            continue
        if row.get('stage') not in _EVOLUTION_STAGES:
            continue
        raw_parent = str(row.get('evolves_from_name') or '').strip()
        if not raw_parent:
            continue
        loc = locale_zh_tw.get(key) or {}
        raw_name = str(loc.get('name') or '').strip()
        if not raw_name:
            continue
        parsed_child = parse_pokemon_name(raw_name)
        parsed_parent = parse_pokemon_name(raw_parent)
        if not parsed_child.base_species or not parsed_parent.base_species:
            continue
        parent_value = _join_regional_prefix(parsed_parent.regional_prefix, parsed_parent.base_species)
        if parsed_child.regional_prefix:
            reg_key = normalize_card_name(
                _join_regional_prefix(parsed_child.regional_prefix, parsed_child.base_species)
            )
            regional_parents.setdefault(reg_key, parent_value)
        else:
            sp_key = normalize_card_name(parsed_child.base_species)
            species_parents.setdefault(sp_key, parent_value)
    return regional_parents, species_parents


def _unpack_catalog_parents(
    catalog_parents: CatalogParentIndex | None,
) -> tuple[Mapping[str, str], Mapping[str, str]]:
    if catalog_parents is None:
        return {}, {}
    if isinstance(catalog_parents, tuple) and len(catalog_parents) == 2:
        return catalog_parents[0], catalog_parents[1]
    if isinstance(catalog_parents, Mapping):
        return catalog_parents, catalog_parents
    return {}, {}


def resolve_evolves_from(
    name: str,
    stage: str,
    catalog_parents: CatalogParentIndex | None = None,
) -> str:
    """Resolve the direct pre-evolution name for a Stage 1 or Stage 2 Pokémon.

    Returns ``''`` for Basic Pokémon (including Basic Mega ex) or unknown species.
    Preserves Trainer's Pokémon prefixes strictly (e.g. ``<瑪俐的>詐唬魔`` -> ``瑪俐的搗蛋小妖``).
    """
    if stage not in _EVOLUTION_STAGES:
        return ''
    parsed = parse_pokemon_name(name)
    if not parsed.base_species:
        return ''

    cat_reg, cat_sp = _unpack_catalog_parents(catalog_parents)
    parent = ''

    # 1. Regional form lookup (exact regional key first to handle non-regional Basics like 蛋蛋 -> 阿羅拉 椰蛋樹)
    if parsed.regional_prefix:
        reg_key = normalize_card_name(_join_regional_prefix(parsed.regional_prefix, parsed.base_species))
        parent = cat_reg.get(reg_key) or _STATIC_REGIONAL_INDEX.get(reg_key) or ''
        if not parent:
            sp_key = normalize_card_name(parsed.base_species)
            base_parent = cat_sp.get(sp_key) or _STATIC_SPECIES_INDEX.get(sp_key) or ''
            if base_parent:
                parent = _join_regional_prefix(parsed.regional_prefix, base_parent)
    else:
        # 2. Standard species lookup: Tier 1 (catalog) -> Tier 2 (static table)
        sp_key = normalize_card_name(parsed.base_species)
        parent = cat_sp.get(sp_key) or _STATIC_SPECIES_INDEX.get(sp_key) or ''

    if not parent:
        return ''
    return _join_trainer_prefix(parsed.trainer_prefix, parent)


def resolve_basic_for_stage2(
    name: str,
    evolves_from_name: str = '',
    catalog_parents: CatalogParentIndex | None = None,
) -> str:
    """Resolve the Basic ancestor of a Stage 2 Pokémon (for Rare Candy).

    Respects any explicit ``evolves_from_name`` on the Stage 2 card first, then
    resolves Stage 1 -> Basic via Tier 1 (catalog) and Tier 2 (static map).
    Preserves Trainer's Pokémon isolation strictly.
    """
    stage1_name = (evolves_from_name or '').strip()
    if not stage1_name:
        stage1_name = resolve_evolves_from(name, 'Stage 2', catalog_parents)
    if not stage1_name:
        return ''
    return resolve_evolves_from(stage1_name, 'Stage 1', catalog_parents)


def backfill_catalog_evolutions(
    core: MutableMapping[str, MutableMapping[str, Any]],
    locale_zh_tw: Mapping[str, Mapping[str, Any]],
    *,
    populate_basic_name: bool = False,
) -> int:
    """Fill missing ``evolves_from_name`` (and optionally Stage 2 ``basic_name``) in place.

    Never overwrites an existing non-empty ``evolves_from_name`` or ``basic_name``.
    Deterministic regardless of dict insertion order. Returns the number of cards updated.
    """
    catalog_parents = build_catalog_parent_index(core, locale_zh_tw)
    updated = 0
    for key in sorted(core):
        row = core[key]
        if row.get('supertype') != 'pokemon':
            continue
        stage = str(row.get('stage') or '')
        if stage not in _EVOLUTION_STAGES:
            continue
        loc = locale_zh_tw.get(key) or {}
        name = str(loc.get('name') or '')
        changed = False
        if not str(row.get('evolves_from_name') or '').strip():
            inferred = resolve_evolves_from(name, stage, catalog_parents)
            if inferred:
                row['evolves_from_name'] = inferred
                changed = True
        if populate_basic_name and stage in _STAGE2_LABELS and not str(row.get('basic_name') or '').strip():
            basic = resolve_basic_for_stage2(name, str(row.get('evolves_from_name') or ''), catalog_parents)
            if basic:
                row['basic_name'] = basic
                changed = True
        if changed:
            updated += 1
    return updated
