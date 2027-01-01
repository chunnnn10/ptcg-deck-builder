"""Unit and integration tests for H/I/J top-meta Pokémon abilities, attacks & TW templates."""
from __future__ import annotations

import itertools
from pathlib import Path
import unittest

from backend.battle_engine import (
    BattleEngine, CardCatalog, CardInstance, MatchState, Phase, PlayerState,
    PokemonInPlay, choose_bot_command, estimate_attack_damage, project_view,
)
from backend.battle_engine.combat import can_attack, retreat_cost
from backend.battle_engine.hp_rules import max_hp
from backend.battle_engine import rules_hij as rh

P1, P2 = 'P1', 'P2'
REAL_CARDS = Path(__file__).resolve().parents[1] / 'backend' / 'eval' / 'fixtures' / 'real_cards.json'


def _build_meta_catalog() -> CardCatalog:
    """Pure TW card definitions (ZERO manual actionRuleFacts) testing real compilation."""
    cat = CardCatalog.from_dicts({}, {}, {})
    cat.add_supplemental_cards({
        # Basic Energies
        'e_dark': {'name': '基本惡能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Darkness']},
        'e_light': {'name': '基本雷能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Lightning']},
        'e_psychic': {'name': '基本超能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Psychic']},
        'e_fire': {'name': '基本火能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Fire']},
        'e_water': {'name': '基本水能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Water']},
        'e_grass': {'name': '基本草能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Grass']},
        'e_fight': {'name': '基本鬥能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Fighting']},
        'rare_candy': {'name': '神奇糖果', 'supertype': 'trainer', 'subtype': 'Item'},

        # Marnie's Grimmsnarl ex line
        'marnie_impidimp': {
            'name': '<瑪俐的>搗蛋小妖', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 70, 'retreat_cost': 1, 'types': ['Darkness'],
            'attacks': [{'name': '咬住', 'cost': ['D'], 'damage': 20}],
        },
        'marnie_morgrem': {
            'name': '<瑪俐的>詐唬魔', 'supertype': 'pokemon', 'stage': 'Stage 1',
            'evolves_from': '<瑪俐的>搗蛋小妖', 'hp': 100, 'retreat_cost': 1, 'types': ['Darkness'],
            'attacks': [{'name': '暗影爪', 'cost': ['D', 'D'], 'damage': 60}],
        },
        'marnie_grimmsnarl_ex': {
            'name': '<瑪俐的>長毛巨魔ex', 'supertype': 'pokemon', 'stage': 'Stage 2',
            'evolves_from': '<瑪俐的>詐唬魔', 'basic_name': '<瑪俐的>搗蛋小妖',
            'hp': 320, 'retreat_cost': 2, 'types': ['Darkness'], 'rule_boxes': ['ex'],
            'abilities': [{
                'name': '龐克練肌',
                'effect': '在自己的回合，從手牌使出這張卡並完成進化時，可使用1次。從自己的牌庫選擇最多5張「基本【惡】能量」卡，以任意方式附於自己的「瑪俐的寶可夢」身上。並且重洗牌庫。',
            }],
            'attacks': [{
                'name': '暗影子彈', 'cost': ['D', 'D'], 'damage': 180,
                'effect': '對手的1隻備戰寶可夢也受到30點傷害。[在備戰區不計算弱點・抵抗力。]',
            }],
        },

        # Iono's Bellibolt ex & Kilowattrel
        'iono_bellibolt_ex': {
            'name': '奇樹的電肚蛙ex', 'supertype': 'pokemon', 'stage': 'Stage 1',
            'evolves_from': '奇樹的光蚪仔', 'hp': 280, 'retreat_cost': 2,
            'types': ['Lightning'], 'rule_boxes': ['ex'],
            'abilities': [{
                'name': '電氣流',
                'effect': '在自己的回合時，可不限次數使用。從自己的手牌選擇1張「基本【雷】能量」卡，附於自己的「奇樹的寶可夢」身上。',
            }],
            'attacks': [{
                'name': '閃電伏特', 'cost': ['L', 'L', 'L', 'C'], 'damage': 230,
                'effect': '在下個自己的回合，這隻寶可夢無法使用招式。',
            }],
        },
        'iono_electrode': {
            'name': '奇樹的頑皮雷彈', 'supertype': 'pokemon', 'stage': 'Stage 1',
            'hp': 100, 'retreat_cost': 0, 'types': ['Lightning'],
            'attacks': [{'name': '雷電球', 'cost': ['L', 'L', 'C'], 'damage': 100}],
        },
        'iono_kilowattrel': {
            'name': '奇樹的大電海燕', 'supertype': 'pokemon', 'stage': 'Stage 1',
            'hp': 120, 'retreat_cost': 1, 'types': ['Lightning'],
            'abilities': [{
                'name': '閃光抽出',
                'effect': '在自己的回合，若將1個這隻寶可夢身上附加的「基本【雷】能量」丟棄，則可使用1次。從牌庫抽卡直到自己的手牌滿6張為止。',
            }],
            'attacks': [{'name': '音速俯衝', 'cost': ['L', 'C', 'C'], 'damage': 70}],
        },

        # Lillie's Clefairy ex & Ribombee
        'lillie_clefairy_ex': {
            'name': '莉莉艾的皮皮ex', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 190, 'retreat_cost': 1, 'types': ['Psychic'], 'rule_boxes': ['ex'],
            'abilities': [{
                'name': '妖精領域',
                'effect': '只要這隻寶可夢在場上，對手的場上的所有【龍】寶可夢的弱點全部改爲【超】屬性。[弱點以「×2」計算傷害。]',
            }],
            'attacks': [{
                'name': '滿月輪舞', 'cost': ['P', 'C'], 'damage': 20,
                'effect': '增加雙方的備戰寶可夢的數量×20點傷害。',
            }],
        },
        'lillie_cutiefly': {
            'name': '莉莉艾的萌虻', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 30, 'retreat_cost': 0, 'types': ['Psychic'],
            'attacks': [{'name': '撞擊', 'cost': ['C'], 'damage': 10}],
        },
        'lillie_ribombee': {
            'name': '莉莉艾的蝶結萌虻', 'supertype': 'pokemon', 'stage': 'Stage 1',
            'evolves_from': '莉莉艾的萌虻', 'hp': 70, 'retreat_cost': 0, 'types': ['Psychic'],
            'abilities': [{
                'name': '邀請眨眼',
                'effect': '在自己的回合，從手牌使出這張卡並完成進化時，可使用1次。查看對手的手牌，從其中選擇任意數量的【基礎】寶可夢卡，放置於對手的備戰區。',
            }],
            'attacks': [{'name': '魔法射擊', 'cost': ['P'], 'damage': 50}],
        },

        # Team Rocket's Mewtwo ex, Crobat ex, basic grunt mons
        'tr_mewtwo_ex': {
            'name': '<火箭隊的>超夢ex', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 280, 'retreat_cost': 2, 'types': ['Psychic'], 'rule_boxes': ['ex'],
            'abilities': [{
                'name': '力量抑制者',
                'effect': '只有在自己的場上的「火箭隊的寶可夢」數量為4隻以上時，這隻寶可夢才可使用招式。',
            }],
            'attacks': [{
                'name': '擦除球', 'cost': ['P', 'P', 'C'], 'damage': 160,
                'effect': '若希望，將最多2張自己的備戰寶可夢身上附加的能量卡丟棄，增加其張數×60點傷害。',
            }],
        },
        'tr_zubat': {
            'name': '<火箭隊的>超音蝠', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 50, 'retreat_cost': 1, 'types': ['Darkness'],
            'attacks': [{'name': '咬住', 'cost': ['D'], 'damage': 10}],
        },
        'tr_golbat': {
            'name': '<火箭隊的>大嘴蝠', 'supertype': 'pokemon', 'stage': 'Stage 1',
            'evolves_from': '<火箭隊的>超音蝠', 'hp': 80, 'retreat_cost': 1, 'types': ['Darkness'],
            'attacks': [{'name': '咬住', 'cost': ['D'], 'damage': 30}],
        },
        'tr_crobat_ex': {
            'name': '<火箭隊的>叉字蝠ex', 'supertype': 'pokemon', 'stage': 'Stage 2',
            'evolves_from': '<火箭隊的>大嘴蝠', 'hp': 310, 'retreat_cost': 1,
            'types': ['Darkness'], 'rule_boxes': ['ex'],
            'abilities': [{
                'name': '亂咬',
                'effect': '在自己的回合，從手牌使出這張卡並完成進化時，可使用1次。在對手的2隻寶可夢身上各放置2個傷害指示物。',
            }],
            'attacks': [{'name': '暗影襲擊', 'cost': ['D', 'D'], 'damage': 120}],
        },

        # Froslass, Dragapult ex, Budew, Shaymin, Meowth ex
        'froslass': {
            'name': '雪妖女', 'supertype': 'pokemon', 'stage': 'Stage 1',
            'hp': 90, 'retreat_cost': 1, 'types': ['Water'],
            'abilities': [{
                'name': '冰冷之帳',
                'effect': '只要這隻寶可夢在場上，每次寶可夢檢查時，在雙方的擁有特性的所有寶可夢（「雪妖女」除外）身上各放置1個傷害指示物。',
            }],
            'attacks': [{'name': '冰霜粉碎', 'cost': ['W', 'C'], 'damage': 60}],
        },
        'dragapult_ex': {
            'name': '多龍巴魯托ex', 'supertype': 'pokemon', 'stage': 'Stage 2',
            'hp': 320, 'retreat_cost': 1, 'types': ['Dragon'], 'rule_boxes': ['ex', 'tera'],
            'attacks': [{'name': '噴射頭擊', 'cost': ['C'], 'damage': 70}],
        },
        'psychic_striker': {
            'name': '超能測試員', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 120, 'retreat_cost': 1, 'types': ['Psychic'],
            'attacks': [{'name': '念力擊', 'cost': ['P'], 'damage': 100}],
        },
        'fire_striker': {
            'name': '火焰測試員', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 120, 'retreat_cost': 1, 'types': ['Fire'],
            'attacks': [{'name': '火花擊', 'cost': ['R'], 'damage': 100}],
        },
        'budew': {
            'name': '含羞苞', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 30, 'retreat_cost': 0, 'types': ['Grass'],
            'attacks': [{'name': '癢癢花粉', 'cost': [], 'damage': 10}],
        },
        'shaymin': {
            'name': '謝米', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 80, 'retreat_cost': 1, 'types': ['Grass'],
            'abilities': [{
                'name': '花之帷幕',
                'effect': '只要這隻寶可夢在場上，自己的所有備戰寶可夢（「擁有規則的寶可夢」除外）不會受到對手的招式的傷害。',
            }],
            'attacks': [{'name': '踢飛', 'cost': ['C', 'C'], 'damage': 30}],
        },
        'meowth_ex': {
            'name': '喵喵ex', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 170, 'retreat_cost': 1, 'types': ['Colorless'], 'rule_boxes': ['ex'],
            'attacks': [{'name': '抓', 'cost': ['C'], 'damage': 30}],
        },

        # Hop's Snorlax, Hop's Dubwool, Hop's Zacian ex, Cynthia's Roserade & Garchomp ex
        'hop_snorlax': {
            'name': '赫普的卡比獸', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 150, 'retreat_cost': 4, 'types': ['Colorless'],
            'abilities': [{
                'name': '大方',
                'effect': '只要這隻寶可夢在場上，自己的「赫普的寶可夢」使用的招式，對對手的戰鬥寶可夢造成的傷害「+30」點。無論有多少隻擁有這個特性的寶可夢，這個效果也不會重複。',
            }],
            'attacks': [{'name': '重壓', 'cost': ['C', 'C', 'C'], 'damage': 100}],
        },
        'hop_zacian_ex': {
            'name': '赫普的蒼響ex', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 230, 'retreat_cost': 2, 'types': ['Metal'], 'rule_boxes': ['ex'],
            'attacks': [{'name': '金屬斬', 'cost': ['C'], 'damage': 50}],
        },
        'hop_wooloo': {
            'name': '赫普的毛辮羊', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 70, 'retreat_cost': 1, 'types': ['Colorless'],
            'attacks': [{'name': '撞擊', 'cost': ['C'], 'damage': 20}],
        },
        'hop_dubwool': {
            'name': '赫普的毛毛角羊', 'supertype': 'pokemon', 'stage': 'Stage 1',
            'evolves_from': '赫普的毛辮羊', 'hp': 120, 'retreat_cost': 2, 'types': ['Colorless'],
            'abilities': [{
                'name': '瞬擊',
                'effect': '在自己的回合，從手牌使出這張卡並完成進化時，可使用1次。選擇1隻對手的備戰寶可夢，與戰鬥寶可夢互換。',
            }],
            'attacks': [{'name': '頭錘', 'cost': ['C', 'C'], 'damage': 70}],
        },
        'cynthia_roserade': {
            'name': '<竹蘭的>羅絲雷朵', 'supertype': 'pokemon', 'stage': 'Stage 1',
            'hp': 130, 'retreat_cost': 1, 'types': ['Grass'],
            'abilities': [{
                'name': '輝煌聲援',
                'effect': '只要這隻寶可夢在場上，自己的「竹蘭的寶可夢」使用的招式，對對手的戰鬥寶可夢造成的傷害「+30」點。',
            }],
            'attacks': [{'name': '綠葉舞步', 'cost': ['G', 'C', 'C'], 'damage': 80}],
        },
        'cynthia_garchomp_ex': {
            'name': '<竹蘭的>烈咬陸鯊ex', 'supertype': 'pokemon', 'stage': 'Stage 2',
            'hp': 330, 'retreat_cost': 0, 'types': ['Fighting'], 'rule_boxes': ['ex'],
            'attacks': [{'name': '螺旋俯衝', 'cost': ['F'], 'damage': 100}],
        },

        # N's Zoroark ex, Ethan's Ho-Oh ex, Gardevoir ex, Mega Gardevoir ex, Mega Greninja ex
        'n_zoroark_ex': {
            'name': 'N的索羅亞克ex', 'supertype': 'pokemon', 'stage': 'Stage 1',
            'hp': 280, 'retreat_cost': 2, 'types': ['Darkness'], 'rule_boxes': ['ex'],
            'abilities': [{
                'name': '交易',
                'effect': '在自己的回合，若將自己的1張手牌丟棄，則可使用1次。從自己的牌庫抽出2張卡。',
            }],
            'attacks': [{'name': '暗爪', 'cost': ['D', 'D'], 'damage': 120}],
        },
        'ethan_hooh_ex': {
            'name': '<阿響的>鳳王ex', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 230, 'retreat_cost': 2, 'types': ['Fire'], 'rule_boxes': ['ex'],
            'abilities': [{
                'name': '金色火焰',
                'effect': '在自己的回合時可使用1次。從自己的手牌選擇最多2張「基本【火】能量」卡，附於備戰區的1隻「阿響的寶可夢」身上。',
            }],
            'attacks': [{'name': '閃耀羽毛', 'cost': ['R', 'R', 'R', 'R'], 'damage': 160}],
        },
        'ethan_cyndaquil': {
            'name': '<阿響的>火球鼠', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 70, 'retreat_cost': 1, 'types': ['Fire'],
            'attacks': [{'name': '火花', 'cost': ['R'], 'damage': 20}],
        },
        'gardevoir_ex': {
            'name': '沙奈朵ex', 'supertype': 'pokemon', 'stage': 'Stage 2',
            'hp': 310, 'retreat_cost': 2, 'types': ['Psychic'], 'rule_boxes': ['ex'],
            'abilities': [{
                'name': '精神擁抱',
                'effect': '在自己的回合時，可不限次數使用。從自己的棄牌區選擇1張「基本【超】能量」卡，附於自己的【超】寶可夢身上。然後，在附上那張卡的寶可夢身上放置2個傷害指示物。（這個特性無法對會【昏厥】的寶可夢使用。）',
            }],
            'attacks': [{
                'name': '奇跡之力', 'cost': ['P', 'P', 'C'], 'damage': 190,
                'effect': '將這隻寶可夢的特殊狀態全部恢復。',
            }],
        },
        'mega_gardevoir_ex': {
            'name': '超級沙奈朵ex', 'supertype': 'pokemon', 'stage': 'Stage 2',
            'hp': 360, 'retreat_cost': 2, 'types': ['Psychic'], 'rule_boxes': ['mega', 'ex'],
            'attacks': [{
                'name': '盈溢祈願', 'cost': ['P'], 'damage': 0,
                'effect': '從牌庫附給自己的所有備戰寶可夢各1張「基本【超】能量」卡。並且重洗牌庫。',
            }],
        },
        'mega_greninja_ex': {
            'name': '超級甲賀忍蛙ex', 'supertype': 'pokemon', 'stage': 'Stage 2',
            'hp': 350, 'retreat_cost': 1, 'types': ['Water'], 'rule_boxes': ['mega', 'ex'],
            'abilities': [{
                'name': '必殺手裡劍',
                'effect': '若這隻寶可夢在戰鬥場，且在自己的回合，從自己的手牌將1張「基本【水】能量」卡丟棄，則可使用1次。在對手的1隻寶可夢身上放置6個傷害指示物。',
            }],
            'attacks': [{
                'name': '忍者飛旋', 'cost': ['W', 'W'], 'damage': 120,
                'effect': '若希望，將1個這隻寶可夢身上附加的【水】能量放回手牌，增加80點傷害。',
            }],
        },

        # Slaking ex, Dudunsparce ex, Cornerstone Ogerpon ex, Misty's Magikarp, Hoothoot, Okidogi, Gholdengo ex, Mega Gengar ex, Mega Chandelure ex
        'slaking_ex': {
            'name': '請假王ex', 'supertype': 'pokemon', 'stage': 'Stage 2',
            'hp': 340, 'retreat_cost': 4, 'types': ['Colorless'], 'rule_boxes': ['ex'],
            'abilities': [{
                'name': '懶怠個性',
                'effect': '若對手的場上沒有「寶可夢【ex】・【V】」，則這隻寶可夢無法使用招式。',
            }],
            'attacks': [{'name': '偉大橫掃', 'cost': ['C', 'C'], 'damage': 280}],
        },
        'dudunsparce_ex': {
            'name': '土龍節節ex', 'supertype': 'pokemon', 'stage': 'Stage 1',
            'hp': 270, 'retreat_cost': 3, 'types': ['Colorless'], 'rule_boxes': ['ex'],
            'attacks': [{
                'name': '鑽破壞', 'cost': ['C', 'C', 'C'], 'damage': 150,
                'effect': '這個招式的傷害不計算對手的戰鬥寶可夢身上的附加效果。',
            }],
        },
        'cornerstone_ex': {
            'name': '厄鬼椪 礎石面具ex', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 210, 'retreat_cost': 1, 'types': ['Fighting'], 'rule_boxes': ['ex', 'tera'],
            'abilities': [{
                'name': '礎石之勢',
                'effect': '這隻寶可夢不會受到對手的擁有特性的寶可夢招式的傷害。',
            }],
            'attacks': [{'name': '打爆', 'cost': ['F', 'C', 'C'], 'damage': 140}],
        },
        'misty_magikarp': {
            'name': '<小霞的>鯉魚王', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 30, 'retreat_cost': 1, 'types': ['Water'],
            'abilities': [{
                'name': '深度下潛',
                'effect': '只要這隻寶可夢在備戰區，不會受到對手的寶可夢招式的傷害與效果的影響。',
            }],
            'attacks': [{'name': '躍起', 'cost': ['W'], 'damage': 10}],
        },
        'hoothoot_insomnia': {
            'name': '咕咕', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 80, 'retreat_cost': 1, 'types': ['Colorless'],
            'abilities': [{'name': '不眠', 'effect': '這隻寶可夢不會【睡眠】。'}],
            'attacks': [{'name': '啄', 'cost': ['C'], 'damage': 10}],
        },
        'sleep_attacker': {
            'name': '催眠測試員', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 100, 'retreat_cost': 1, 'types': ['Psychic'],
            'attacks': [{
                'name': '催眠波', 'cost': ['P'], 'damage': 10,
                'effect': '將對手的戰鬥寶可夢【睡眠】。',
            }, {
                'name': '毒粉', 'cost': ['P'], 'damage': 10,
                'effect': '將對手的戰鬥寶可夢【中毒】。',
            }],
        },
        'okidogi': {
            'name': '夠讚狗', 'supertype': 'pokemon', 'stage': 'Basic',
            'hp': 130, 'retreat_cost': 2, 'types': ['Fighting'],
            'abilities': [{
                'name': '腎上腺力量',
                'effect': '若這隻寶可夢身上附有【惡】能量卡，則這隻寶可夢的最大HP「+100」，這隻寶可夢使用的招式，對對手的戰鬥寶可夢造成的傷害「+100」點。',
            }],
            'attacks': [{'name': '好拳', 'cost': ['F', 'F'], 'damage': 70}],
        },
        'gholdengo_ex': {
            'name': '賽富豪ex', 'supertype': 'pokemon', 'stage': 'Stage 1',
            'hp': 260, 'retreat_cost': 2, 'types': ['Metal'], 'rule_boxes': ['ex'],
            'abilities': [{'name': '硬幣獎勵', 'effect': '在自己的回合時可使用1次。從自己的牌庫抽出1張卡。'}],
            'attacks': [{'name': '黃金衝擊', 'cost': ['M'], 'damage': 50}],
        },
        'mega_gengar_ex': {
            'name': '超級耿鬼ex', 'supertype': 'pokemon', 'stage': 'Stage 2',
            'hp': 350, 'retreat_cost': 2, 'types': ['Darkness'], 'rule_boxes': ['mega', 'ex'],
            'abilities': [{'name': '隱影', 'effect': '這隻寶可夢在場上時，自己的惡寶可夢被對手ex昏厥減少1張獎賞。'}],
            'attacks': [{'name': '虛空強風', 'cost': ['D', 'D'], 'damage': 230}],
        },
        'mega_chandelure_ex': {
            'name': '超級水晶燈火靈ex', 'supertype': 'pokemon', 'stage': 'Stage 2',
            'hp': 350, 'retreat_cost': 2, 'types': ['Psychic'], 'rule_boxes': ['mega', 'ex'],
            'abilities': [{
                'name': '咒縛之炎',
                'effect': '只要這隻寶可夢在場上，對手的戰鬥寶可夢【撤退】所需的能量增加1個。',
            }],
            'attacks': [{'name': '幻影迷宮', 'cost': ['P', 'P'], 'damage': 130}],
        },
    })
    return cat


class HIJMetaPokemonTests(unittest.TestCase):
    def setUp(self):
        self.cat = _build_meta_catalog()
        self.engine = BattleEngine(self.cat)
        self._serial = itertools.count(1)

    def _inst(self, key: str, owner: str = P1) -> CardInstance:
        return CardInstance(f'm{next(self._serial)}', key, f'demo:{key}', owner)

    def _mon(self, key: str, owner: str = P1, *, energy: list[str] | None = None,
             damage_counters: int = 0, turn_played: int = 1) -> PokemonInPlay:
        top = self._inst(key, owner)
        return PokemonInPlay(
            instance_id=top.instance_id,
            evolution_stack=[top],
            attached_energy=[self._inst(e, owner) for e in (energy or [])],
            damage_counters=damage_counters,
            turn_played=turn_played,
        )

    def _state(self, p1: PlayerState, p2: PlayerState, *, turn: int = 3, active: str = P1) -> MatchState:
        return MatchState(
            match_id='hij-meta', seed=7, rng_state=7, turn_number=turn,
            active_player=active, first_player=P1, phase=Phase.MAIN,
            players={P1: p1, P2: p2},
        )

    # ------------------------------------------------------------------
    # 1. Real fixture support status checks (ZERO 未實裝 on flagship H/I/J!)
    # ------------------------------------------------------------------

    def test_real_cards_fixture_flagship_hij_pokemon_are_full(self):
        cat = CardCatalog.from_real_cards_json(REAL_CARDS)
        expected_full_keys = [
            'pokemon::瑪俐的長毛巨魔ex::hp320::ed6bf66fcda1385c',
            'pokemon::奇樹的電肚蛙ex::hp280::03aca0acb449f6f5',
            'pokemon::莉莉艾的皮皮ex::hp190::d3e573e1f4b41bff',
            'pokemon::火箭隊的超夢ex::hp280::cc227e114b56a9f1',
            'pokemon::奇樹的大電海燕::hp120::461aed8dffc39136',
            'pokemon::莉莉艾的蝶結萌虻::hp70::9380a9111fbe2158',
            'pokemon::雪妖女::hp90::79a9274735702089',
            'pokemon::超級沙奈朵ex::hp360::ec49087d30a10cc5',
            'pokemon::超級甲賀忍蛙ex::hp350::899f3bdaf7e84fb4',
            'pokemon::沙奈朵ex::hp310::d13fe56d1e8fc829',
            'pokemon::甲賀忍蛙ex::hp310::5a75d51a82f495aa',
            'pokemon::土龍節節ex::hp270::1ecb350023167f19',
            'pokemon::胡地::hp140::f4ccae44100422a6',
            'pokemon::小霞的鯉魚王::hp30::63298a5b5e5024f6',
            'pokemon::莉莉艾的花療環環::hp70::8c04cba56fa2e6f3',
        ]
        for key in expected_full_keys:
            with self.subTest(key=key):
                rules = cat.rules(key)
                self.assertEqual(rules.support.get('status'), 'full',
                                 f'{key} support={rules.support}')
                self.assertEqual(rules.support.get('unsupported_clauses'), [])
                for atk in rules.attacks:
                    self.assertTrue(atk.supported, f'{key} attack unsupported')

    # ------------------------------------------------------------------
    # 2. <瑪俐的>長毛巨魔ex — 龐克練肌 (Punk Up) + 暗影子彈 (Shadow Bullet)
    # ------------------------------------------------------------------

    def test_marnie_grimmsnarl_ex_punk_up_arbitrary_distribution_and_shadow_bullet(self):
        morgrem = self._mon('marnie_morgrem', P1)
        marnie_bench = self._mon('marnie_impidimp', P1)
        budew_bench = self._mon('budew', P1)
        grimmsnarl_card = self._inst('marnie_grimmsnarl_ex', P1)
        dark_e = [self._inst('e_dark', P1) for _ in range(6)]
        fire_e = self._inst('e_fire', P1)

        p1 = PlayerState(
            P1, '玩家 1', active=morgrem, bench=[marnie_bench, budew_bench],
            hand=[grimmsnarl_card], deck=dark_e + [fire_e],
            prizes=[self._inst('e_dark', P1) for _ in range(6)],
        )
        opp_active = self._mon('dragapult_ex', P2)
        opp_budew = self._mon('budew', P2)
        opp_meowth = self._mon('meowth_ex', P2)
        opp_shaymin = self._mon('shaymin', P2)
        p2 = PlayerState(
            P2, '電腦 2', active=opp_active, bench=[opp_budew, opp_meowth, opp_shaymin],
            deck=[self._inst('e_fire', P2) for _ in range(5)],
            prizes=[self._inst('e_fire', P2) for _ in range(6)],
        )
        s = self._state(p1, p2)

        # Card view reports full support (ZERO 未實裝 badge)
        view = project_view(s, self.cat, P1)
        self.assertEqual(view['players'][P1]['hand'][0]['support_status'], 'full')
        self.assertTrue(view['players'][P1]['hand'][0]['effect_supported'])

        # Evolve Morgrem -> Marnie's Grimmsnarl ex -> optional Punk Up prompt!
        s = self.engine.apply_command(s, P1, {
            'type': 'EVOLVE', 'card_id': grimmsnarl_card.instance_id, 'target_id': morgrem.instance_id,
        })
        self.assertIsNotNone(s.pending_prompt)
        self.assertIn('龐克練肌', s.pending_prompt.title_zh)
        self.assertEqual(s.pending_prompt.min_select, 0)

        # Accept Punk Up -> select up to 5 Basic Darkness Energies (Fire Energy excluded!)
        rng_before = s.rng_state
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': ['yes'],
        })
        self.assertIsNotNone(s.pending_prompt)
        self.assertEqual(s.pending_prompt.min_select, 0)
        self.assertEqual(s.pending_prompt.max_select, 5)
        offered_ids = {o['id'] for o in s.pending_prompt.options}
        self.assertEqual(offered_ids, {e.instance_id for e in dark_e})
        self.assertNotIn(fire_e.instance_id, offered_ids)

        # Choose 3 Darkness Energies (fewer than 5!) and distribute across active + bench Marnie's Pokémon
        chosen3 = [dark_e[0].instance_id, dark_e[1].instance_id, dark_e[2].instance_id]
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': chosen3,
        })
        # Target prompt 1: ONLY Marnie's Pokémon offered (both active & bench; Budew rejected!)
        self.assertIsNotNone(s.pending_prompt)
        target_ids = {o['id'] for o in s.pending_prompt.options}
        self.assertEqual(target_ids, {morgrem.instance_id, marnie_bench.instance_id})
        self.assertNotIn(budew_bench.instance_id, target_ids)

        # Attach 2 to active Grimmsnarl ex, 1 to bench Marnie's Impidimp
        for target_id in (morgrem.instance_id, morgrem.instance_id, marnie_bench.instance_id):
            s = self.engine.apply_command(s, P1, {
                'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [target_id],
            })
        self.assertIsNone(s.pending_prompt)
        self.assertEqual(len(s.players[P1].active.attached_energy), 2)
        self.assertEqual(len(s.players[P1].pokemon(marnie_bench.instance_id).attached_energy), 1)
        self.assertEqual(len(s.players[P1].deck), 4)  # 7 - 3 attached
        self.assertNotEqual(s.rng_state, rng_before)  # deck was shuffled!

        # Attack with 暗影子彈 (180 active + 30 bench) while opponent has Shaymin 花之帷幕:
        # 1) Pick Budew (no rule box) -> protected by Shaymin (0 bench dmg)
        s_budew = self.engine.apply_command(s, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 0})
        self.assertIsNotNone(s_budew.pending_prompt)
        s_budew = self.engine.apply_command(s_budew, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s_budew.pending_prompt.prompt_id,
            'selection': [opp_budew.instance_id],
        })
        self.assertEqual(s_budew.players[P2].active.total_damage, 180)
        self.assertEqual(s_budew.players[P2].pokemon(opp_budew.instance_id).total_damage, 0)

        # 2) Pick Meowth ex (has rule box) -> NOT protected by Shaymin (30 bench dmg!)
        s_meowth = self.engine.apply_command(s, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 0})
        s_meowth = self.engine.apply_command(s_meowth, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s_meowth.pending_prompt.prompt_id,
            'selection': [opp_meowth.instance_id],
        })
        self.assertEqual(s_meowth.players[P2].active.total_damage, 180)
        self.assertEqual(s_meowth.players[P2].pokemon(opp_meowth.instance_id).total_damage, 30)

    def test_marnie_grimmsnarl_ex_punk_up_early_stop_and_rare_candy(self):
        impidimp = self._mon('marnie_impidimp', P1)
        candy = self._inst('rare_candy', P1)
        grimm = self._inst('marnie_grimmsnarl_ex', P1)
        deck_e = [self._inst('e_dark', P1) for _ in range(3)]
        p1 = PlayerState(
            P1, '玩家 1', active=impidimp, hand=[candy, grimm], deck=deck_e,
            prizes=[self._inst('e_dark', P1) for _ in range(6)],
        )
        p2 = PlayerState(
            P2, '電腦 2', active=self._mon('budew', P2),
            deck=[self._inst('e_fire', P2) for _ in range(5)],
            prizes=[self._inst('e_fire', P2) for _ in range(6)],
        )
        s = self._state(p1, p2)
        s = self.engine.apply_command(s, P1, {'type': 'PLAY_TRAINER', 'card_id': candy.instance_id})
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id,
            'selection': [impidimp.instance_id],
        })
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id,
            'selection': [grimm.instance_id],
        })
        # Rare Candy evolve triggers Punk Up!
        self.assertIsNotNone(s.pending_prompt)
        self.assertIn('龐克練肌', s.pending_prompt.title_zh)
        # Accept then pick 0 energies (early stop) -> still shuffles cleanly!
        rng_before = s.rng_state
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': ['yes'],
        })
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [],
        })
        self.assertIsNone(s.pending_prompt)
        self.assertEqual(len(s.players[P1].active.attached_energy), 0)
        self.assertNotEqual(s.rng_state, rng_before)

    # ------------------------------------------------------------------
    # 3. 奇樹的電肚蛙ex — 電氣流 (Electric Streamer, unlimited per turn)
    # ------------------------------------------------------------------

    def test_iono_bellibolt_ex_electric_streamer_unlimited_and_terminates(self):
        bellibolt = self._mon('iono_bellibolt_ex', P1)
        electrode = self._mon('iono_electrode', P1)
        budew = self._mon('budew', P1)
        l_energies = [self._inst('e_light', P1) for _ in range(3)]
        dark_e = self._inst('e_dark', P1)
        p1 = PlayerState(
            P1, '玩家 1', active=bellibolt, bench=[electrode, budew],
            hand=l_energies + [dark_e],
            deck=[self._inst('e_light', P1) for _ in range(5)],
            prizes=[self._inst('e_light', P1) for _ in range(6)],
        )
        p2 = PlayerState(
            P2, '電腦 2', active=self._mon('budew', P2),
            deck=[self._inst('e_fire', P2) for _ in range(5)],
            prizes=[self._inst('e_fire', P2) for _ in range(6)],
        )
        s = self._state(p1, p2)
        use_cmd = {'type': 'USE_ABILITY', 'pokemon_id': bellibolt.instance_id, 'ability_index': 0}

        # Use Electric Streamer 3 times in the same turn!
        for i, target_id in enumerate((bellibolt.instance_id, electrode.instance_id, bellibolt.instance_id)):
            self.assertIn(use_cmd, self.engine.get_legal_actions(s, P1))
            s = self.engine.apply_command(s, P1, use_cmd)
            self.assertIsNotNone(s.pending_prompt)
            # Only Basic Lightning Energy offered (Darkness Energy excluded)
            self.assertNotIn(dark_e.instance_id, {o['id'] for o in s.pending_prompt.options})
            s = self.engine.apply_command(s, P1, {
                'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id,
                'selection': [l_energies[i].instance_id],
            })
            # Only Iono's Pokémon offered (Budew excluded!)
            target_opts = {o['id'] for o in s.pending_prompt.options}
            self.assertEqual(target_opts, {bellibolt.instance_id, electrode.instance_id})
            self.assertNotIn(budew.instance_id, target_opts)
            s = self.engine.apply_command(s, P1, {
                'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id,
                'selection': [target_id],
            })

        self.assertEqual(len(s.players[P1].active.attached_energy), 2)
        self.assertEqual(len(s.players[P1].pokemon(electrode.instance_id).attached_energy), 1)
        # No Basic Lightning Energy left in hand -> ability no longer legal!
        self.assertNotIn(use_cmd, self.engine.get_legal_actions(s, P1))

        # Verify Bot does NOT infinite-loop with unlimited Electric Streamer
        s_bot = self._state(p1, p2)
        steps = 0
        while s_bot.active_player == P1 and s_bot.phase == Phase.MAIN and steps < 25:
            cmd = choose_bot_command(self.engine, s_bot, P1, seed=1)
            self.assertIsNotNone(cmd)
            s_bot = self.engine.apply_command(s_bot, P1, cmd)
            steps += 1
        self.assertLess(steps, 25, 'Bot must terminate cleanly without looping on unlimited ability')

    # ------------------------------------------------------------------
    # 4. 莉莉艾的皮皮ex — 妖精領域 (Fairy Zone, WEAKNESS_OVERRIDE)
    # ------------------------------------------------------------------

    def test_lillie_clefairy_ex_fairy_zone_weakness_override_and_removal(self):
        psychic_atk = self._mon('psychic_striker', P1, energy=['e_psychic'])
        fire_atk = self._mon('fire_striker', P1, energy=['e_fire'])
        clefairy = self._mon('lillie_clefairy_ex', P1)
        dragapult = self._mon('dragapult_ex', P2)

        p1 = PlayerState(
            P1, '玩家 1', active=psychic_atk, bench=[clefairy, fire_atk],
            deck=[self._inst('e_psychic', P1) for _ in range(5)],
            prizes=[self._inst('e_psychic', P1) for _ in range(6)],
        )
        p2 = PlayerState(
            P2, '電腦 2', active=dragapult,
            deck=[self._inst('e_fire', P2) for _ in range(5)],
            prizes=[self._inst('e_fire', P2) for _ in range(6)],
        )
        s = self._state(p1, p2)

        # With Clefairy ex on bench: Dragapult ex (Dragon) gets ×2 Psychic weakness!
        est = estimate_attack_damage(s, self.cat, P1, 0)
        self.assertEqual(est['estimated_damage'], 200)
        self.assertEqual(est['weakness_applied'], '×2')

        s_hit = self.engine.apply_command(s, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 0})
        self.assertEqual(s_hit.players[P2].active.total_damage, 200)

        # Non-Psychic attacker (Fire) does NOT trigger Psychic weakness!
        s_fire = self._state(
            PlayerState(P1, '玩家 1', active=fire_atk, bench=[clefairy],
                        deck=[self._inst('e_fire', P1) for _ in range(5)],
                        prizes=[self._inst('e_fire', P1) for _ in range(6)]),
            p2,
        )
        self.assertEqual(estimate_attack_damage(s_fire, self.cat, P1, 0)['estimated_damage'], 100)
        self.assertEqual(estimate_attack_damage(s_fire, self.cat, P1, 0)['weakness_applied'], '')

        # When Clefairy ex leaves play, Dragapult ex loses Psychic weakness immediately!
        s.players[P1].bench.remove(clefairy)
        est_after = estimate_attack_damage(s, self.cat, P1, 0)
        self.assertEqual(est_after['estimated_damage'], 100)
        self.assertEqual(est_after['weakness_applied'], '')
        s_hit2 = self.engine.apply_command(s, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 0})
        self.assertEqual(s_hit2.players[P2].active.total_damage, 100)

    # ------------------------------------------------------------------
    # 5. <火箭隊的>超夢ex — 力量抑制者 (Power Saver, ATTACK_GUARD) + 請假王ex
    # ------------------------------------------------------------------

    def test_team_rockets_mewtwo_ex_power_saver_and_slaking_ex_guard(self):
        mewtwo = self._mon('tr_mewtwo_ex', P1, energy=['e_psychic', 'e_psychic', 'e_psychic'])
        z1 = self._mon('tr_zubat', P1, energy=['e_dark'])
        z2 = self._mon('tr_zubat', P1)
        budew = self._mon('budew', P1)
        z3_card = self._inst('tr_zubat', P1)

        # 3 Team Rocket's Pokémon (+ 1 non-Rocket Budew = 4 total) -> BLOCKED!
        p1 = PlayerState(
            P1, '玩家 1', active=mewtwo, bench=[z1, z2, budew], hand=[z3_card],
            deck=[self._inst('e_psychic', P1) for _ in range(5)],
            prizes=[self._inst('e_psychic', P1) for _ in range(6)],
        )
        p2 = PlayerState(
            P2, '電腦 2', active=self._mon('dragapult_ex', P2),
            deck=[self._inst('e_fire', P2) for _ in range(5)],
            prizes=[self._inst('e_fire', P2) for _ in range(6)],
        )
        s = self._state(p1, p2)
        atk0 = self.cat.rules('tr_mewtwo_ex').attacks[0]
        self.assertFalse(can_attack(s, self.cat, 0, atk0))
        self.assertNotIn({'type': 'DECLARE_ATTACK', 'attack_index': 0}, self.engine.get_legal_actions(s, P1))

        # Play 4th Team Rocket's Pokémon to bench -> UNLOCKED!
        s = self.engine.apply_command(s, P1, {'type': 'PLAY_BASIC', 'card_id': z3_card.instance_id})
        self.assertTrue(can_attack(s, self.cat, 0, atk0))
        self.assertIn({'type': 'DECLARE_ATTACK', 'attack_index': 0}, self.engine.get_legal_actions(s, P1))

        # Attack with 擦除球 (discarding 1 bench energy -> 160 + 60 = 220 dmg)
        s = self.engine.apply_command(s, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 0})
        self.assertIsNotNone(s.pending_prompt)
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id,
            'selection': [z1.attached_energy[0].instance_id],
        })
        self.assertEqual(s.players[P2].active.total_damage, 220)

        # Slaking ex 懶怠個性: blocked vs non-ex board, unlocked when opponent has an ex
        slaking = self._mon('slaking_ex', P1, energy=['e_fire', 'e_fire'])
        p1_sl = PlayerState(P1, 'P1', active=slaking, deck=[self._inst('e_fire', P1) for _ in range(5)],
                            prizes=[self._inst('e_fire', P1) for _ in range(6)])
        p2_plain = PlayerState(P2, 'P2', active=self._mon('budew', P2),
                               deck=[self._inst('e_fire', P2) for _ in range(5)],
                               prizes=[self._inst('e_fire', P2) for _ in range(6)])
        s_sl = self._state(p1_sl, p2_plain)
        self.assertFalse(can_attack(s_sl, self.cat, 0, self.cat.rules('slaking_ex').attacks[0]))
        s_sl.players[P2].bench.append(self._mon('meowth_ex', P2))
        self.assertTrue(can_attack(s_sl, self.cat, 0, self.cat.rules('slaking_ex').attacks[0]))

    # ------------------------------------------------------------------
    # 6. Other Flagship H/I/J Meta Pokémon Abilities & Attacks
    # ------------------------------------------------------------------

    def test_froslass_freezing_shroud_checkup_counters(self):
        froslass = self._mon('froslass', P1)
        marnie_ex = self._mon('marnie_grimmsnarl_ex', P1)  # has ability -> +1 counter
        budew_p1 = self._mon('budew', P1)                  # no ability -> 0 counters
        clefairy_p2 = self._mon('lillie_clefairy_ex', P2)  # has ability -> +1 counter
        dragapult_p2 = self._mon('dragapult_ex', P2)       # no ability -> 0 counters

        p1 = PlayerState(P1, 'P1', active=marnie_ex, bench=[froslass, budew_p1],
                         deck=[self._inst('e_dark', P1) for _ in range(5)],
                         prizes=[self._inst('e_dark', P1) for _ in range(6)])
        p2 = PlayerState(P2, 'P2', active=dragapult_p2, bench=[clefairy_p2],
                         deck=[self._inst('e_fire', P2) for _ in range(5)],
                         prizes=[self._inst('e_fire', P2) for _ in range(6)])
        s = self._state(p1, p2)
        s = self.engine.apply_command(s, P1, {'type': 'PASS_TURN'})
        self.assertEqual(s.players[P1].pokemon(froslass.instance_id).damage_counters, 0)
        self.assertEqual(s.players[P1].active.damage_counters, 1)
        self.assertEqual(s.players[P1].pokemon(budew_p1.instance_id).damage_counters, 0)
        self.assertEqual(s.players[P2].active.damage_counters, 0)
        self.assertEqual(s.players[P2].pokemon(clefairy_p2.instance_id).damage_counters, 1)

    def test_iono_kilowattrel_flashing_draw_and_lillie_ribombee_inviting_wink(self):
        # 1) Kilowattrel 閃光抽出: discard 1 attached Basic Lightning Energy -> draw until 6
        kilo = self._mon('iono_kilowattrel', P1, energy=['e_light'])
        p1 = PlayerState(P1, 'P1', active=kilo, hand=[self._inst('e_dark', P1)],
                         deck=[self._inst('e_light', P1) for _ in range(8)],
                         prizes=[self._inst('e_light', P1) for _ in range(6)])
        p2 = PlayerState(P2, 'P2', active=self._mon('budew', P2),
                         deck=[self._inst('e_fire', P2) for _ in range(5)],
                         prizes=[self._inst('e_fire', P2) for _ in range(6)])
        s = self._state(p1, p2)
        use_kilo = {'type': 'USE_ABILITY', 'pokemon_id': kilo.instance_id, 'ability_index': 0}
        self.assertIn(use_kilo, self.engine.get_legal_actions(s, P1))
        s = self.engine.apply_command(s, P1, use_kilo)
        self.assertEqual(len(s.players[P1].active.attached_energy), 0)
        self.assertEqual(len(s.players[P1].discard), 1)
        self.assertEqual(len(s.players[P1].hand), 6)

        # 2) Ribombee 邀請眨眼: evolve -> put Basic Pokémon from opp hand onto opp bench
        cutiefly = self._mon('lillie_cutiefly', P1)
        ribombee_card = self._inst('lillie_ribombee', P1)
        opp_basic = self._inst('meowth_ex', P2)
        opp_energy = self._inst('e_fire', P2)
        p1r = PlayerState(P1, 'P1', active=cutiefly, hand=[ribombee_card],
                          deck=[self._inst('e_psychic', P1) for _ in range(5)],
                          prizes=[self._inst('e_psychic', P1) for _ in range(6)])
        p2r = PlayerState(P2, 'P2', active=self._mon('budew', P2), hand=[opp_basic, opp_energy],
                          deck=[self._inst('e_fire', P2) for _ in range(5)],
                          prizes=[self._inst('e_fire', P2) for _ in range(6)])
        sr = self._state(p1r, p2r)
        sr = self.engine.apply_command(sr, P1, {
            'type': 'EVOLVE', 'card_id': ribombee_card.instance_id, 'target_id': cutiefly.instance_id,
        })
        self.assertIn('邀請眨眼', sr.pending_prompt.title_zh)
        sr = self.engine.apply_command(sr, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': sr.pending_prompt.prompt_id, 'selection': ['yes'],
        })
        self.assertEqual([o['id'] for o in sr.pending_prompt.options], [opp_basic.instance_id])
        sr = self.engine.apply_command(sr, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': sr.pending_prompt.prompt_id,
            'selection': [opp_basic.instance_id],
        })
        self.assertEqual(len(sr.players[P2].bench), 1)
        self.assertEqual(sr.players[P2].bench[0].top.instance_id, opp_basic.instance_id)

    def test_hop_snorlax_non_stacking_vs_cynthia_roserade_stacking_and_dubwool_switch(self):
        # 2 Hop's Snorlax -> +30 ONLY (stackable=False) to Hop's Zacian ex (50 + 30 = 80)
        zacian = self._mon('hop_zacian_ex', P1, energy=['e_fire'])
        p1h = PlayerState(P1, 'P1', active=zacian,
                          bench=[self._mon('hop_snorlax', P1), self._mon('hop_snorlax', P1)],
                          deck=[self._inst('e_fire', P1) for _ in range(5)],
                          prizes=[self._inst('e_fire', P1) for _ in range(6)])
        p2 = PlayerState(P2, 'P2', active=self._mon('dragapult_ex', P2),
                         bench=[self._mon('budew', P2)],
                         deck=[self._inst('e_fire', P2) for _ in range(5)],
                         prizes=[self._inst('e_fire', P2) for _ in range(6)])
        sh = self._state(p1h, p2)
        self.assertEqual(estimate_attack_damage(sh, self.cat, P1, 0)['estimated_damage'], 80)

        # 2 Cynthia's Roserade -> +60 (stackable=True) to Cynthia's Garchomp ex (100 + 60 = 160)
        garchomp = self._mon('cynthia_garchomp_ex', P1, energy=['e_fight'])
        p1c = PlayerState(P1, 'P1', active=garchomp,
                          bench=[self._mon('cynthia_roserade', P1), self._mon('cynthia_roserade', P1)],
                          deck=[self._inst('e_fight', P1) for _ in range(5)],
                          prizes=[self._inst('e_fight', P1) for _ in range(6)])
        sc = self._state(p1c, p2)
        self.assertEqual(estimate_attack_damage(sc, self.cat, P1, 0)['estimated_damage'], 160)

        # Hop's Dubwool 瞬擊: evolve -> switch opponent's active
        wooloo = self._mon('hop_wooloo', P1)
        dubwool_card = self._inst('hop_dubwool', P1)
        p1d = PlayerState(P1, 'P1', active=wooloo, hand=[dubwool_card],
                          deck=[self._inst('e_fire', P1) for _ in range(5)],
                          prizes=[self._inst('e_fire', P1) for _ in range(6)])
        sd = self._state(p1d, p2)
        sd = self.engine.apply_command(sd, P1, {
            'type': 'EVOLVE', 'card_id': dubwool_card.instance_id, 'target_id': wooloo.instance_id,
        })
        sd = self.engine.apply_command(sd, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': sd.pending_prompt.prompt_id, 'selection': ['yes'],
        })
        sd = self.engine.apply_command(sd, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': sd.pending_prompt.prompt_id,
            'selection': [p2.bench[0].instance_id],
        })
        self.assertEqual(sd.players[P2].active.top.logical_card_key, 'budew')

    def test_n_zoroark_trade_ethan_hooh_golden_flame_and_rocket_crobat_biting_spree(self):
        # 1) N's Zoroark ex 交易: discard 1 -> draw 2
        zoro = self._mon('n_zoroark_ex', P1)
        trash = self._inst('e_dark', P1)
        p1 = PlayerState(P1, 'P1', active=zoro, hand=[trash],
                         deck=[self._inst('e_dark', P1) for _ in range(5)],
                         prizes=[self._inst('e_dark', P1) for _ in range(6)])
        p2 = PlayerState(P2, 'P2', active=self._mon('dragapult_ex', P2),
                         bench=[self._mon('budew', P2)],
                         deck=[self._inst('e_fire', P2) for _ in range(5)],
                         prizes=[self._inst('e_fire', P2) for _ in range(6)])
        s = self._state(p1, p2)
        s = self.engine.apply_command(s, P1, {'type': 'USE_ABILITY', 'pokemon_id': zoro.instance_id, 'ability_index': 0})
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [trash.instance_id],
        })
        self.assertEqual(len(s.players[P1].hand), 2)
        self.assertEqual(len(s.players[P1].discard), 1)

        # 2) Ethan's Ho-Oh ex 金色火焰: attach up to 2 Fire Energies from hand to 1 benched Ethan's Pokémon
        hooh = self._mon('ethan_hooh_ex', P1)
        cynda = self._mon('ethan_cyndaquil', P1)
        f1, f2 = self._inst('e_fire', P1), self._inst('e_fire', P1)
        p1e = PlayerState(P1, 'P1', active=hooh, bench=[cynda, self._mon('budew', P1)],
                          hand=[f1, f2], deck=[self._inst('e_fire', P1) for _ in range(5)],
                          prizes=[self._inst('e_fire', P1) for _ in range(6)])
        se = self._state(p1e, p2)
        se = self.engine.apply_command(se, P1, {'type': 'USE_ABILITY', 'pokemon_id': hooh.instance_id, 'ability_index': 0})
        se = self.engine.apply_command(se, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': se.pending_prompt.prompt_id,
            'selection': [f1.instance_id, f2.instance_id],
        })
        # Target prompt ONLY offers benched Ethan's Pokémon (NOT active Ho-Oh, NOT Budew)
        self.assertEqual([o['id'] for o in se.pending_prompt.options], [cynda.instance_id])
        se = self.engine.apply_command(se, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': se.pending_prompt.prompt_id,
            'selection': [cynda.instance_id],
        })
        self.assertEqual(len(se.players[P1].pokemon(cynda.instance_id).attached_energy), 2)

        # 3) Team Rocket's Crobat ex 亂咬: evolve -> 2 counters on 2 opponent Pokémon
        golbat = self._mon('tr_golbat', P1)
        crobat_card = self._inst('tr_crobat_ex', P1)
        p1c = PlayerState(P1, 'P1', active=golbat, hand=[crobat_card],
                          deck=[self._inst('e_dark', P1) for _ in range(5)],
                          prizes=[self._inst('e_dark', P1) for _ in range(6)])
        sc = self._state(p1c, p2)
        sc = self.engine.apply_command(sc, P1, {
            'type': 'EVOLVE', 'card_id': crobat_card.instance_id, 'target_id': golbat.instance_id,
        })
        sc = self.engine.apply_command(sc, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': sc.pending_prompt.prompt_id, 'selection': ['yes'],
        })
        sc = self.engine.apply_command(sc, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': sc.pending_prompt.prompt_id,
            'selection': [p2.active.instance_id, p2.bench[0].instance_id],
        })
        self.assertEqual(sc.players[P2].active.damage_counters, 2)
        self.assertEqual(sc.players[P2].bench[0].damage_counters, 2)

    def test_gardevoir_ex_psychic_embrace_prevent_ko_and_mega_gardevoir_overflowing_wishes(self):
        # 1) Gardevoir ex 精神擁抱: unlimited discard attach, skips targets that would KO (rem HP <= 20)
        gard = self._mon('gardevoir_ex', P1)
        fragile = self._mon('psychic_striker', P1, damage_counters=10)  # 120 - 100 = 20 HP left -> blocked!
        healthy = self._mon('psychic_striker', P1)
        p1 = PlayerState(P1, 'P1', active=gard, bench=[fragile, healthy],
                         discard=[self._inst('e_psychic', P1), self._inst('e_psychic', P1)],
                         deck=[self._inst('e_psychic', P1) for _ in range(5)],
                         prizes=[self._inst('e_psychic', P1) for _ in range(6)])
        p2 = PlayerState(P2, 'P2', active=self._mon('dragapult_ex', P2),
                         deck=[self._inst('e_fire', P2) for _ in range(5)],
                         prizes=[self._inst('e_fire', P2) for _ in range(6)])
        s = self._state(p1, p2)
        s = self.engine.apply_command(s, P1, {'type': 'USE_ABILITY', 'pokemon_id': gard.instance_id, 'ability_index': 0})
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id,
            'selection': [p1.discard[0].instance_id],
        })
        # Fragile (20 HP left) is excluded!
        target_ids = {o['id'] for o in s.pending_prompt.options}
        self.assertNotIn(fragile.instance_id, target_ids)
        self.assertIn(healthy.instance_id, target_ids)
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id,
            'selection': [healthy.instance_id],
        })
        self.assertEqual(s.players[P1].pokemon(healthy.instance_id).damage_counters, 2)
        self.assertEqual(len(s.players[P1].pokemon(healthy.instance_id).attached_energy), 1)
        # Still usable a 2nd time in the same turn (unlimited=True)!
        self.assertIn({'type': 'USE_ABILITY', 'pokemon_id': gard.instance_id, 'ability_index': 0},
                      self.engine.get_legal_actions(s, P1))

        # 2) Mega Gardevoir ex 盈溢祈願: attaches 1 Basic Psychic Energy from deck to EACH benched Pokémon
        mgard = self._mon('mega_gardevoir_ex', P1, energy=['e_psychic'])
        b1, b2 = self._mon('budew', P1), self._mon('psychic_striker', P1)
        p1m = PlayerState(P1, 'P1', active=mgard, bench=[b1, b2],
                          deck=[self._inst('e_psychic', P1), self._inst('e_psychic', P1), self._inst('e_fire', P1)],
                          prizes=[self._inst('e_psychic', P1) for _ in range(6)])
        sm = self._state(p1m, p2)
        sm = self.engine.apply_command(sm, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 0})
        self.assertEqual(len(sm.players[P1].pokemon(b1.instance_id).attached_energy), 1)
        self.assertEqual(len(sm.players[P1].pokemon(b2.instance_id).attached_energy), 1)
        self.assertEqual(len(sm.players[P1].deck), 1)

    def test_mega_greninja_ex_dudunsparce_pierce_okidogi_gholdengo_magikarp_insomnia_and_megas(self):
        # 1) Mega Greninja ex 必殺手裡劍 (active-only + discard 1 Basic Water Energy -> 6 counters) + 忍者飛旋 (return Water Energy to hand +80)
        mgren = self._mon('mega_greninja_ex', P1, energy=['e_water', 'e_water'])
        w_hand = self._inst('e_water', P1)
        p1 = PlayerState(P1, 'P1', active=mgren, hand=[w_hand],
                         deck=[self._inst('e_water', P1) for _ in range(5)],
                         prizes=[self._inst('e_water', P1) for _ in range(6)])
        p2 = PlayerState(P2, 'P2', active=self._mon('dragapult_ex', P2),
                         deck=[self._inst('e_fire', P2) for _ in range(5)],
                         prizes=[self._inst('e_fire', P2) for _ in range(6)])
        s = self._state(p1, p2)
        s = self.engine.apply_command(s, P1, {'type': 'USE_ABILITY', 'pokemon_id': mgren.instance_id, 'ability_index': 0})
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [w_hand.instance_id],
        })
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [p2.active.instance_id],
        })
        self.assertEqual(s.players[P2].active.damage_counters, 6)
        # Attack with 忍者飛旋: return 1 attached Water Energy to hand -> 120 + 80 = 200 dmg!
        s = self.engine.apply_command(s, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 0})
        w_attached = s.players[P1].active.attached_energy[0].instance_id
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [w_attached],
        })
        self.assertEqual(s.players[P2].active.total_damage, 260)  # 60 from shuriken + 200 from attack
        self.assertIn(w_attached, {c.instance_id for c in s.players[P1].hand})

        # 2) Dudunsparce ex 鑽破壞 pierces Cornerstone Mask Ogerpon ex's PREVENT_EX_DAMAGE!
        dudu = self._mon('dudunsparce_ex', P1, energy=['e_fire', 'e_fire', 'e_fire'])
        s_p = self._state(
            PlayerState(P1, 'P1', active=dudu, deck=[self._inst('e_fire', P1) for _ in range(5)],
                        prizes=[self._inst('e_fire', P1) for _ in range(6)]),
            PlayerState(P2, 'P2', active=self._mon('cornerstone_ex', P2),
                        deck=[self._inst('e_fire', P2) for _ in range(5)],
                        prizes=[self._inst('e_fire', P2) for _ in range(6)]),
        )
        self.assertEqual(estimate_attack_damage(s_p, self.cat, P1, 0)['estimated_damage'], 150)

        # 3) Okidogi 腎上腺力量 (+100 HP AND +100 damage when Darkness Energy attached)
        oki = self._mon('okidogi', P1, energy=['e_fight', 'e_fight', 'e_dark'])
        s_o = self._state(
            PlayerState(P1, 'P1', active=oki, deck=[self._inst('e_fight', P1) for _ in range(5)],
                        prizes=[self._inst('e_fight', P1) for _ in range(6)]),
            p2,
        )
        self.assertEqual(max_hp(s_o, self.cat, oki), 230)
        self.assertEqual(estimate_attack_damage(s_o, self.cat, P1, 0)['estimated_damage'], 170)

        # 4) Gholdengo ex 硬幣獎勵: draw 2 when active
        ghold = self._mon('gholdengo_ex', P1)
        s_g = self._state(
            PlayerState(P1, 'P1', active=ghold, deck=[self._inst('e_fire', P1) for _ in range(5)],
                        prizes=[self._inst('e_fire', P1) for _ in range(6)]),
            p2,
        )
        s_g = self.engine.apply_command(s_g, P1, {'type': 'USE_ABILITY', 'pokemon_id': ghold.instance_id, 'ability_index': 0})
        self.assertEqual(len(s_g.players[P1].hand), 2)

        # 5) Mega Chandelure ex 咒縛之炎 increases opponent active retreat cost by +1
        s_mc = self._state(
            PlayerState(P1, 'P1', active=self._mon('mega_chandelure_ex', P1),
                        deck=[self._inst('e_psychic', P1) for _ in range(5)],
                        prizes=[self._inst('e_psychic', P1) for _ in range(6)]),
            PlayerState(P2, 'P2', active=self._mon('dragapult_ex', P2),
                        deck=[self._inst('e_fire', P2) for _ in range(5)],
                        prizes=[self._inst('e_fire', P2) for _ in range(6)]),
        )
        self.assertEqual(retreat_cost(s_mc.players[P2], self.cat, s_mc), 2)  # base 1 + 1

        # 6) Hoothoot 不眠: immune to Asleep, NOT immune to Poisoned
        s_ins = self._state(
            PlayerState(P1, 'P1', active=self._mon('sleep_attacker', P1, energy=['e_psychic']),
                        deck=[self._inst('e_psychic', P1) for _ in range(5)],
                        prizes=[self._inst('e_psychic', P1) for _ in range(6)]),
            PlayerState(P2, 'P2', active=self._mon('hoothoot_insomnia', P2),
                        deck=[self._inst('e_fire', P2) for _ in range(5)],
                        prizes=[self._inst('e_fire', P2) for _ in range(6)]),
        )
        s_slp = self.engine.apply_command(s_ins, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 0})
        self.assertEqual(s_slp.players[P2].active.special_conditions, [])
        s_psn = self.engine.apply_command(s_ins, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 1})
        self.assertEqual(s_psn.players[P2].active.special_conditions, ['Poisoned'])

        # 7) Misty's Magikarp 深度下潛: immune to bench damage
        grimm_atk = self._mon('marnie_grimmsnarl_ex', P1, energy=['e_dark', 'e_dark'])
        karp = self._mon('misty_magikarp', P2)
        s_k = self._state(
            PlayerState(P1, 'P1', active=grimm_atk, deck=[self._inst('e_dark', P1) for _ in range(5)],
                        prizes=[self._inst('e_dark', P1) for _ in range(6)]),
            PlayerState(P2, 'P2', active=self._mon('dragapult_ex', P2), bench=[karp],
                        deck=[self._inst('e_fire', P2) for _ in range(5)],
                        prizes=[self._inst('e_fire', P2) for _ in range(6)]),
        )
        s_k = self.engine.apply_command(s_k, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 0})
        s_k = self.engine.apply_command(s_k, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s_k.pending_prompt.prompt_id,
            'selection': [karp.instance_id],
        })
        self.assertEqual(s_k.players[P2].pokemon(karp.instance_id).total_damage, 0)

        # 8) Mega Gengar ex 隱影: own Darkness Pokémon KO'd by opponent's ex awards 1 fewer prize!
        s_mg = self._state(
            PlayerState(P1, 'P1', active=self._mon('marnie_grimmsnarl_ex', P1, energy=['e_dark', 'e_dark']),
                        deck=[self._inst('e_dark', P1) for _ in range(5)],
                        prizes=[self._inst('e_dark', P1) for _ in range(6)]),
            PlayerState(P2, 'P2', active=self._mon('marnie_impidimp', P2),
                        bench=[self._mon('mega_gengar_ex', P2)],
                        deck=[self._inst('e_dark', P2) for _ in range(5)],
                        prizes=[self._inst('e_dark', P2) for _ in range(6)]),
        )
        s_mg = self.engine.apply_command(s_mg, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 0})
        s_mg = self.engine.apply_command(s_mg, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s_mg.pending_prompt.prompt_id,
            'selection': [s_mg.players[P2].bench[0].instance_id],
        })
        self.assertEqual(s_mg.players[P1].prizes_taken, 0)  # 1 base - 1 Shadow Hiding = 0!

    # ------------------------------------------------------------------
    # 7. Unseen J-mark TW template compiler tests (no override name!)
    # ------------------------------------------------------------------

    def test_unseen_tw_ability_templates_compile_cleanly(self):
        cases = [
            (
                '未收錄進化貼能',
                '在自己的回合，從手牌使出這張卡並完成進化時，可使用1次。從自己的牌庫選擇最多4張「基本【水】能量」卡，以任意方式附於自己的「小霞的寶可夢」身上。並且重洗牌庫。',
                'ATTACH_ENERGY_FROM_DECK',
                {'trigger': 'evolve', 'optional': True, 'zone': 'deck', 'filter': 'basic_energy:Water',
                 'count': 4, 'target_filter': 'prefix:小霞', 'any_board': True},
            ),
            (
                '未收錄無限手貼',
                '在自己的回合時，可不限次數使用。從自己的手牌選擇1張「基本【火】能量」卡，附於自己的寶可夢身上。',
                'ATTACH_ENERGY_FROM_DECK',
                {'zone': 'hand', 'filter': 'basic_energy:Fire', 'count': 1, 'any_board': True,
                 'unlimited': True, 'required': True},
            ),
            (
                '未收錄弱點改寫',
                '只要這隻寶可夢在場上，對手的場上的所有【鋼】寶可夢的弱點全部改為【雷】屬性。[弱點以「×2」計算傷害。]',
                'WEAKNESS_OVERRIDE',
                {'target_type': 'Metal', 'new_weakness': 'Lightning', 'multiplier': 2, 'scope': 'opponent_board'},
            ),
            (
                '未收錄攻擊限制',
                '只有在自己的場上的「派帕的寶可夢」數量為3隻以上時，這隻寶可夢才可使用招式。',
                'ATTACK_GUARD',
                {'min_board_match': 3, 'filter': 'prefix:派帕', 'scope': 'own_board'},
            ),
            (
                '未收錄棄一抽二',
                '在自己的回合，若將自己的1張手牌丟棄，則可使用1次。從自己的牌庫抽出2張卡。',
                'DISCARD_DRAW',
                {'filter': 'any', 'discard_count': 1, 'count': 2},
            ),
            (
                '未收錄前綴增傷',
                '只要這隻寶可夢在場上，自己的「大吾的寶可夢」使用的招式，對對手的戰鬥寶可夢造成的傷害「+20」點。無論有多少隻擁有這個特性的寶可夢，這個效果也不會重複。',
                'DAMAGE_BOOST',
                {'amount': 20, 'scope': 'own_board', 'filter': 'prefix:大吾', 'stackable': False},
            ),
        ]
        for label, text, expected_op, expected_kv in cases:
            with self.subTest(label=label):
                step, unsup = rh.compile_ability_text(f'unseen::{label}', {'enName': label}, 0, label, text)
                self.assertEqual(unsup, [], f'{label} had unsupported: {unsup}')
                self.assertEqual(step.get('op'), expected_op)
                self.assertIn(step['op'], rh.LEGAL_OPS)
                for k, v in expected_kv.items():
                    self.assertEqual(step.get(k), v, f'{label}: key={k} got={step.get(k)!r}')


if __name__ == '__main__':
    unittest.main(verbosity=2)
