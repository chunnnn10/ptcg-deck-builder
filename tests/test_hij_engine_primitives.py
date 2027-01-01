"""Comprehensive unit tests for H/I/J battle engine core primitives (Worktree 1)."""
from __future__ import annotations

from copy import deepcopy
import itertools
import json
import unittest

from backend.battle_engine import (
    BattleEngine, CardCatalog, CardInstance, MatchState, Phase, PlayerState,
    PokemonInPlay, PromptType as Q, RuleError, can_pay_energy_cost,
    choose_bot_command, compute_energy_damage_modifier, deserialize_state,
    estimate_attack_damage, extract_energy_units, project_view, serialize_state,
    state_hash,
)
from backend.battle_engine.combat import active_locks, locked, retreat_cost
from backend.battle_engine.effects import matches, ready
from backend.battle_engine.hp_rules import hp_view, max_hp
from backend.services.card_identity.battle_export import export_contract_from_cards

P1, P2 = 'P1', 'P2'


def _build_catalog() -> CardCatalog:
    cat = CardCatalog.from_dicts({}, {}, {})
    cat.add_supplemental_cards({
        # Basic Energies
        'e_fire': {'name': '基本火能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Fire']},
        'e_water': {'name': '基本水能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Water']},
        'e_grass': {'name': '基本草能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Grass']},
        'e_light': {'name': '基本雷能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Lightning']},
        'e_psychic': {'name': '基本超能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Psychic']},
        'e_fight': {'name': '基本鬥能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Fighting']},
        'e_dark': {'name': '基本惡能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Darkness']},
        'e_metal': {'name': '基本鋼能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Metal']},

        # 17 H/I/J Special Energies
        'se_mist': {'name': '薄霧能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_neo': {'name': '新上級能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_boom': {'name': '回力鏢能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_legacy': {'name': '古舊能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_enrich': {'name': '富裕能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_spiky': {'name': '扣殺能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_tr': {'name': '火箭隊能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_ign': {'name': '燃火能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_prism': {'name': '稜柱能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_grass': {'name': '生長草能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_tele': {'name': '心靈感應超能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_rocky': {'name': '岩石鬥能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_nitro': {'name': '硝基炎能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_bubbly': {'name': '泡沫水能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_metal': {'name': '磁力鋼能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_volt': {'name': '伏特雷能量', 'supertype': 'energy', 'subtype': 'Special Energy'},
        'se_shadow': {'name': '暗影惡能量', 'supertype': 'energy', 'subtype': 'Special Energy'},

        # Core Pokémon
        'basic60': {'name': '普通小怪', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 60, 'retreat_cost': 1, 'types': ['Colorless'],
                    'attacks': [{'name': '輕撞', 'cost': ['C'], 'damage': 20}]},
        'basic_heavy': {'name': '巨岩獸', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 150, 'retreat_cost': 4, 'types': ['Fighting'],
                        'attacks': [{'name': '重壓', 'cost': ['F'], 'damage': 80}]},
        'basic_fire': {'name': '火小龍', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 70, 'retreat_cost': 1, 'types': ['Fire'],
                       'attacks': [{'name': '噴火', 'cost': ['R'], 'damage': 50,
                                    'actionRuleFacts': [{'op': 'ENERGY_DISCARD', 'count': 1}]}]},
        'stage1_fire': {'name': '火中龍', 'supertype': 'pokemon', 'stage': 'Stage 1', 'evolves_from': '火小龍',
                        'hp': 110, 'retreat_cost': 2, 'types': ['Fire'],
                        'attacks': [{'name': '火爪', 'cost': ['R', 'C'], 'damage': 80}]},
        'stage2_fire': {'name': '火大龍', 'supertype': 'pokemon', 'stage': 'Stage 2', 'evolves_from': '火中龍',
                        'hp': 180, 'retreat_cost': 2, 'types': ['Fire'],
                        'attacks': [{'name': '大字爆', 'cost': ['R', 'R'], 'damage': 150}]},
        'basic_grass': {'name': '草葉獸', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 100, 'retreat_cost': 1, 'types': ['Grass']},
        'basic_psychic': {'name': '超能童', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 70, 'retreat_cost': 1, 'types': ['Psychic']},
        'basic_water': {'name': '水波怪', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 90, 'retreat_cost': 1, 'types': ['Water']},
        'basic_metal': {'name': '鋼鐵獸', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 110, 'retreat_cost': 3, 'types': ['Metal']},
        'basic_light': {'name': '雷電鼠', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 90, 'retreat_cost': 1, 'types': ['Lightning'],
                        'attacks': [{'name': '電閃', 'cost': ['L'], 'damage': 60},
                                    {'name': '狙擊電', 'cost': ['L'], 'damage': 0,
                                     'actionRuleFacts': [{'op': 'BENCH_DAMAGE', 'count': 1, 'bench': True, 'amount': 40}]}]},
        'basic_dark': {'name': '暗影貓', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 90, 'retreat_cost': 1, 'types': ['Darkness']},
        'tr_mon': {'name': '火箭隊的超夢ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 280, 'retreat_cost': 2, 'types': ['Psychic'],
                   'rule_boxes': ['ex'], 'attacks': [{'name': '超念', 'cost': ['P', 'D'], 'damage': 120}]},
        'cynthia_mon': {'name': '竹蘭的圓陸鯊', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 70, 'retreat_cost': 1, 'types': ['Fighting']},
        'lillie_mon': {'name': '莉莉艾的皮皮ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 190, 'retreat_cost': 1, 'types': ['Psychic'],
                       'rule_boxes': ['ex']},
        'ex_basic': {'name': '基礎雷龍ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 220, 'retreat_cost': 2, 'types': ['Lightning'],
                     'rule_boxes': ['ex'],
                     'attacks': [{'name': '基礎衝擊', 'cost': ['C'], 'damage': 100},
                                 {'name': '硬幣連擊', 'cost': ['C'], 'damage': 0,
                                  'actionRuleFacts': [{'op': 'COIN_FLIP_BONUS_DAMAGE', 'amount': 50, 'count': 2}]},
                                 {'name': '磨牌突擊', 'cost': ['C'], 'damage': 0,
                                  'actionRuleFacts': [{'op': 'MILL_SCALING', 'count': 3, 'prefix': '火', 'amount': 40}]}]},
        'tera_ex': {'name': '多龍巴魯托ex', 'supertype': 'pokemon', 'stage': 'Stage 2', 'evolves_from': '火中龍',
                    'hp': 320, 'retreat_cost': 1, 'types': ['Dragon'], 'rule_boxes': ['tera', 'ex'],
                    'attacks': [{'name': '幻影奇襲', 'cost': ['R', 'P'], 'damage': 200,
                                 'actionRuleFacts': [{'op': 'PLACE_COUNTERS', 'count': 6, 'bench': True, 'distribute': True}]}]},
        'mega_ex': {'name': '超級沙奈朵ex', 'supertype': 'pokemon', 'stage': 'Stage 2', 'evolves_from': '火中龍',
                    'hp': 360, 'retreat_cost': 2, 'types': ['Psychic'], 'rule_boxes': ['mega'],
                    'attacks': [{'name': '超級光束', 'cost': ['P'], 'damage': 120}]},
        'meowth_ex': {'name': '喵喵ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 170, 'retreat_cost': 1, 'types': ['Colorless'],
                      'rule_boxes': ['ex'],
                      'abilities': [{'name': '殺手鐧捕捉', 'effect': 'bench search supporter',
                                     'actionRuleFacts': {'op': 'SEARCH_DECK', 'filter': 'supporter', 'count': 1,
                                                         'destination': 'hand', 'trigger': 'bench', 'optional': True,
                                                         'once_family': 'okunote', 'reveal': True, 'shuffle': True}}],
                      'attacks': [{'name': '夾尾巴逃跑', 'cost': ['C'], 'damage': 60,
                                   'actionRuleFacts': [{'op': 'RETURN_SELF_ALL'}]}]},
        'meowth_cousin': {'name': '殺手鐧夥伴', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 70, 'retreat_cost': 1, 'types': ['Colorless'],
                          'abilities': [{'name': '殺手鐧抽牌', 'effect': 'bench draw',
                                         'actionRuleFacts': {'op': 'DRAW', 'count': 1, 'trigger': 'bench',
                                                             'optional': True, 'once_family': 'okunote'}}]},
        'munkidori': {'name': '願增猿', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 110, 'retreat_cost': 1, 'types': ['Psychic'],
                      'abilities': [{'name': '腎上腺腦力', 'effect': 'move counters',
                                     'actionRuleFacts': {'op': 'MOVE_COUNTERS', 'limit': 3, 'from_scope': 'own_board',
                                                         'to_scope': 'opponent_any', 'once': 'adrena_brain',
                                                         'when': {'attached_energy': 'Darkness'}}}]},
        'dusknoir': {'name': '黑夜魔靈', 'supertype': 'pokemon', 'stage': 'Stage 2', 'hp': 160, 'retreat_cost': 3, 'types': ['Psychic'],
                     'abilities': [{'name': '咒詛炸彈', 'effect': 'self ko 13 counters',
                                    'actionRuleFacts': {'op': 'SELF_KO_PLACE_COUNTERS', 'count': 13, 'target': 'opponent_any'}}]},
        'budew': {'name': '含羞苞', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 30, 'retreat_cost': 0, 'types': ['Grass'],
                  'attacks': [{'name': '癢癢花粉', 'cost': [], 'damage': 10,
                               'actionRuleFacts': [{'op': 'ITEM_LOCK', 'expires': 'opponent_next_turn'}]},
                              {'name': '絕叫測試', 'cost': [], 'damage': 10,
                               'actionRuleFacts': [{'op': 'SUPPORTER_LOCK', 'expires': 'opponent_next_turn'}]},
                              {'name': '場鎖測試', 'cost': [], 'damage': 10,
                               'actionRuleFacts': [{'op': 'STADIUM_LOCK', 'expires': 'opponent_next_turn'}]},
                              {'name': '中毒測試', 'cost': [], 'damage': 0,
                               'actionRuleFacts': [{'op': 'APPLY_CONDITION', 'condition': 'Poisoned'}]},
                              {'name': '打帶跑', 'cost': [], 'damage': 30,
                               'actionRuleFacts': [{'op': 'SWITCH_SELF_AFTER_ATTACK'}]}]},
        'tyranitar_lock': {'name': '班基拉斯', 'supertype': 'pokemon', 'stage': 'Stage 2', 'hp': 190, 'retreat_cost': 3, 'types': ['Darkness'],
                           'abilities': [{'name': '威迫目光', 'effect': 'passive item lock',
                                          'actionRuleFacts': {'op': 'ITEM_LOCK_PASSIVE', 'while_active': True}}]},
        'shaymin': {'name': '謝米', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 80, 'retreat_cost': 1, 'types': ['Grass'],
                    'abilities': [{'name': '花之帷幔', 'effect': 'protect non rule bench',
                                   'actionRuleFacts': {'op': 'PROTECT_BENCH', 'scope': 'no_rule'}}]},
        'manaphy': {'name': '瑪納霏', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 70, 'retreat_cost': 1, 'types': ['Water'],
                    'abilities': [{'name': '浪之幕', 'effect': 'protect all bench',
                                   'actionRuleFacts': {'op': 'PROTECT_BENCH', 'scope': 'all'}}]},
        'farigiraf_ex': {'name': '奇麒麟ex', 'supertype': 'pokemon', 'stage': 'Stage 1', 'hp': 260, 'retreat_cost': 2, 'types': ['Psychic'],
                         'rule_boxes': ['ex'],
                         'abilities': [{'name': '尾甲', 'effect': 'block basic ex',
                                        'actionRuleFacts': {'op': 'PREVENT_EX_DAMAGE', 'stage': 'Basic'}}]},
        'cornerstone': {'name': '礎石面具厄鬼椪ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 210, 'retreat_cost': 1, 'types': ['Fighting'],
                        'rule_boxes': ['tera', 'ex'],
                        'abilities': [{'name': '礎石之勢', 'effect': 'block all ex',
                                       'actionRuleFacts': {'op': 'PREVENT_EX_DAMAGE', 'stage': 'all'}}]},
        'ludicolo': {'name': '樂天河童', 'supertype': 'pokemon', 'stage': 'Stage 2', 'hp': 140, 'retreat_cost': 2, 'types': ['Grass'],
                     'abilities': [{'name': '生機森巴', 'effect': '+40 HP non-stackable',
                                    'actionRuleFacts': {'op': 'MAX_HP', 'delta': 40, 'scope': 'own_board', 'stackable': False, 'label': '生機森巴'}}]},
        'okidogi': {'name': '夠讚狗', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 130, 'retreat_cost': 2, 'types': ['Fighting'],
                    'abilities': [{'name': '腎上腺力量', 'effect': '+100 HP when Darkness',
                                   'actionRuleFacts': {'op': 'MAX_HP', 'delta': 100, 'when': {'attached_energy': 'Darkness'}, 'label': '腎上腺力量'}}]},
        'bramble': {'name': '怖納噬草', 'supertype': 'pokemon', 'stage': 'Stage 1', 'hp': 100, 'retreat_cost': 2, 'types': ['Grass'],
                    'abilities': [{'name': '雜草魂', 'effect': '+50 per prize',
                                   'actionRuleFacts': {'op': 'MAX_HP', 'delta': 50, 'per_prize': True, 'label': '雜草魂'}}]},
        'iron_leaves': {'name': '鐵斑葉ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 220, 'retreat_cost': 1, 'types': ['Grass'],
                        'rule_boxes': ['ex'],
                        'abilities': [{'name': '迅速游標', 'effect': 'swap self active',
                                       'actionRuleFacts': {'op': 'SWAP_SELF_ACTIVE', 'trigger': 'bench', 'optional': True}}]},
        'noctowl_opt': {'name': '貓頭夜鷹', 'supertype': 'pokemon', 'stage': 'Stage 1', 'evolves_from': '普通小怪',
                        'hp': 100, 'retreat_cost': 1, 'types': ['Colorless'],
                        'abilities': [{'name': '搜尋寶石', 'effect': 'evolve search trainer',
                                       'actionRuleFacts': {'op': 'SEARCH_DECK', 'filter': 'trainer', 'count': 2,
                                                           'destination': 'hand', 'trigger': 'evolve', 'optional': True}}]},
        'unsup_mon': {'name': '未實裝怪', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 100, 'retreat_cost': 1, 'types': ['Colorless'],
                      'abilities': [{'name': '奇異能力', 'effect': '完全未實裝的神秘文字。',
                                     'actionRuleFacts': {'op': 'UNSUPPORTED', 'clause': '完全未實裝的神秘文字',
                                                         'reason': 'needs_op', 'source': 'ability', 'index': 0}}],
                      'attacks': [{'name': '未知一擊', 'cost': ['C'], 'damage': 50,
                                   'effect': '這是一段尚未編譯的招式文字。'}]},

        # Trainers (Items / Supporters / Tools / Stadiums)
        'item_potion': {'name': '傷藥', 'supertype': 'trainer', 'subtype': 'Item',
                        'actionRuleFacts': {'op': 'HEAL', 'amount': 30}},
        'item_doll': {'name': '莉莉艾的皮皮玩偶', 'supertype': 'trainer', 'subtype': 'Item',
                      'actionRuleFacts': {'op': 'PLAY_DOLL'}},
        'item_fossil': {'name': '陳舊的根狀化石', 'supertype': 'trainer', 'subtype': 'Item',
                        'actionRuleFacts': {'op': 'PLAY_DOLL', 'hp': 60}},
        'item_prime': {'name': '頂尖捕捉器', 'supertype': 'trainer', 'subtype': 'Item',
                       'actionRuleFacts': {'op': 'SWITCH_OPPONENT_ACTIVE', 'also_switch_self': True}},
        'item_repel': {'name': '驅蟲噴霧', 'supertype': 'trainer', 'subtype': 'Item',
                       'actionRuleFacts': {'op': 'OPP_SELF_SWITCH'}},
        'item_scoop': {'name': '寶可夢旋風回收機', 'supertype': 'trainer', 'subtype': 'Item',
                       'actionRuleFacts': {'op': 'SCOOP_UP', 'target_filter': 'pokemon', 'keep_attached': True}},
        'item_turo': {'name': '弗圖博士的劇本', 'supertype': 'trainer', 'subtype': 'Supporter',
                      'actionRuleFacts': {'op': 'SCOOP_UP', 'target_filter': 'pokemon', 'keep_attached': False}},
        'item_unfair': {'name': '不公印章', 'supertype': 'trainer', 'subtype': 'Item',
                        'actionRuleFacts': {'op': 'SEQUENCE', 'steps': [
                            {'op': 'OPP_HAND_TO_BOTTOM', 'draw': 0, 'guard': 'own_ko_last_turn'},
                            {'op': 'DRAW', 'count': 5, 'player': 'self'},
                            {'op': 'DRAW', 'count': 2, 'player': 'opp'},
                        ]}},
        'item_trim': {'name': '手部修剪器', 'supertype': 'trainer', 'subtype': 'Item',
                      'actionRuleFacts': {'op': 'HAND_TRIM', 'limit': 2, 'scope': 'both'}},
        'item_eri': {'name': '枇琶', 'supertype': 'trainer', 'subtype': 'Supporter',
                     'actionRuleFacts': {'op': 'DISCARD_OPP_HAND', 'filter': 'item', 'count': 2, 'reveal': True}},
        'item_ehammer': {'name': '改造之錘', 'supertype': 'trainer', 'subtype': 'Item',
                         'actionRuleFacts': {'op': 'DISCARD_OPP_ENERGY', 'count': 1, 'filter': 'special_energy', 'to': 'discard'}},
        'item_scrapper': {'name': '道具拆除器', 'supertype': 'trainer', 'subtype': 'Item',
                          'actionRuleFacts': {'op': 'DISCARD_TOOL', 'count': 2, 'scope': 'both'}},
        'item_blower': {'name': '百萬噸吹風機', 'supertype': 'trainer', 'subtype': 'Item',
                        'actionRuleFacts': {'op': 'DISCARD_OPP_TOOL_SPECIAL_OR_STADIUM', 'all': True}},
        'item_devolve': {'name': '奇妙時鐘', 'supertype': 'trainer', 'subtype': 'Item',
                         'actionRuleFacts': {'op': 'DEVOLVE', 'scope': 'opponent_board', 'count': 1, 'to': 'hand'}},
        'item_move_e': {'name': '能量轉移', 'supertype': 'trainer', 'subtype': 'Item',
                        'actionRuleFacts': {'op': 'MOVE_ENERGY', 'count': 1, 'filter': 'basic_energy'}},
        'item_scramble': {'name': '急進開關', 'supertype': 'trainer', 'subtype': 'Item',
                          'actionRuleFacts': {'op': 'SWITCH_AND_MOVE_ENERGY', 'max_energy': 1}},
        'item_ticket': {'name': '調換票', 'supertype': 'trainer', 'subtype': 'Item',
                        'actionRuleFacts': {'op': 'PRIZE_SHUFFLE_RESET'}},
        'item_shovel': {'name': '挖洞鏟', 'supertype': 'trainer', 'subtype': 'Item',
                        'actionRuleFacts': {'op': 'MILL', 'count': 2, 'target': 'self'}},
        'item_duskball': {'name': '黑暗球', 'supertype': 'trainer', 'subtype': 'Item',
                          'actionRuleFacts': {'op': 'LOOK_BOTTOM', 'count': 3, 'take': 1, 'filter': 'pokemon', 'rest': 'shuffle'}},
        'item_protein': {'name': '高級蛋白質', 'supertype': 'trainer', 'subtype': 'Item',
                         'actionRuleFacts': {'op': 'TURN_DAMAGE_BOOST', 'amount': 30, 'target_filter': 'type:Fighting'}},
        'item_irondef': {'name': '鐵之防禦', 'supertype': 'trainer', 'subtype': 'Item',
                         'actionRuleFacts': {'op': 'NEXT_TURN_DAMAGE_REDUCTION', 'amount': 30, 'target': 'own_board', 'element': 'Metal'}},
        'item_ballguy': {'name': '阿球', 'supertype': 'trainer', 'subtype': 'Supporter',
                         'actionRuleFacts': {'op': 'SEARCH_DECK', 'filter': 'item,name_contains:球', 'count': 2,
                                             'destination': 'hand', 'different_names': True}},
        'item_nestball': {'name': '巢穴球', 'supertype': 'trainer', 'subtype': 'Item',
                          'actionRuleFacts': {'op': 'SEARCH_DECK', 'filter': 'basic', 'count': 1, 'destination': 'bench'}},
        'item_ultraball': {'name': '高級球', 'supertype': 'trainer', 'subtype': 'Item',
                           'actionRuleFacts': {'op': 'DISCARD_COST_THEN_SEARCH', 'count': 2, 'filter': 'any',
                                               'then': {'op': 'SEARCH_DECK', 'filter': 'pokemon', 'count': 1, 'destination': 'hand'}}},
        'supp_carmine': {'name': '丹瑜', 'supertype': 'trainer', 'subtype': 'Supporter',
                         'actionRuleFacts': {'op': 'DISCARD_HAND_DRAW', 'count': 5, 'first_turn_allowed': True}},
        'supp_cipher': {'name': '暗碼迷的解讀', 'supertype': 'trainer', 'subtype': 'Supporter',
                        'actionRuleFacts': {'op': 'SEARCH_DECK', 'filter': 'any', 'count': 2, 'destination': 'top_deck'}},
        'supp_kofu': {'name': '海岱', 'supertype': 'trainer', 'subtype': 'Supporter',
                      'actionRuleFacts': {'op': 'HAND_TO_BOTTOM_DRAW', 'count': 2, 'draw': 4}},
        'supp_briar': {'name': '白蕾雅', 'supertype': 'trainer', 'subtype': 'Supporter',
                       'actionRuleFacts': {'op': 'EXTRA_PRIZE_ON_KO', 'amount': 1, 'when': {'min_prizes': 2, 'max_prizes': 2}}},
        'supp_acerola': {'name': '阿塞蘿拉的惡作劇', 'supertype': 'trainer', 'subtype': 'Supporter',
                         'actionRuleFacts': {'op': 'PREVENT_DAMAGE_FROM_EX', 'target': 'own_board', 'turns': 1}},
        'supp_blackbelt': {'name': '空手道王的修行', 'supertype': 'trainer', 'subtype': 'Supporter',
                           'actionRuleFacts': {'op': 'TURN_DAMAGE_BOOST', 'amount': 40, 'target_filter': 'ex'}},
        'supp_explorer': {'name': '探險家的嚮導', 'supertype': 'trainer', 'subtype': 'Supporter',
                          'actionRuleFacts': {'op': 'LOOK_TOP', 'count': 4, 'take': 2, 'rest': 'discard'}},
        'supp_secret': {'name': '秘密箱', 'supertype': 'trainer', 'subtype': 'Item',
                        'actionRuleFacts': {'op': 'SEARCH_DECK_MULTI',
                                            'parts': [{'filter': 'item', 'count': 1}, {'filter': 'supporter', 'count': 1}],
                                            'destination': 'hand', 'shuffle': True}},
        'supp_partial': {'name': '小楓與小南的修行', 'supertype': 'trainer', 'subtype': 'Supporter',
                         'actionRuleFacts': {'op': 'SEQUENCE', 'steps': [
                             {'op': 'DRAW', 'count': 2},
                             {'op': 'UNSUPPORTED', 'clause': 'return under stadium', 'reason': 'needs_op',
                              'source': 'trainer', 'index': 1},
                         ]}},
        'supp_unsup': {'name': '未實裝支援者', 'supertype': 'trainer', 'subtype': 'Supporter',
                       'actionRuleFacts': {'op': 'UNSUPPORTED', 'clause': 'minigame', 'reason': 'needs_op',
                                           'source': 'trainer', 'index': 0}},
        'supp_draw_per': {'name': '傑特', 'supertype': 'trainer', 'subtype': 'Supporter',
                          'actionRuleFacts': {'op': 'DRAW_PER', 'metric': 'opp_mega_ex'}},

        # Tools
        'tool_cape': {'name': '英雄斗篷', 'supertype': 'trainer', 'subtype': 'Pokémon Tool',
                      'passives': [{'op': 'MAX_HP', 'delta': 100, 'scope': 'attached'}]},
        'tool_charm': {'name': '勇氣護符', 'supertype': 'trainer', 'subtype': 'Pokémon Tool',
                       'passives': [{'op': 'MAX_HP', 'delta': 50, 'scope': 'attached', 'filter': 'basic'}]},
        'tool_cynthia': {'name': '竹蘭的力量負重', 'supertype': 'trainer', 'subtype': 'Pokémon Tool',
                         'passives': [{'op': 'MAX_HP', 'delta': 70, 'scope': 'attached', 'filter': 'prefix:竹蘭'}]},
        'tool_belt': {'name': '極限腰帶', 'supertype': 'trainer', 'subtype': 'Pokémon Tool',
                      'passives': [{'op': 'DAMAGE_BOOST', 'amount': 50, 'scope': 'attached', 'target_filter': 'ex'}]},
        'tool_brace': {'name': '倖存鍛鍊器', 'supertype': 'trainer', 'subtype': 'Pokémon Tool',
                       'passives': [{'op': 'SURVIVE_FULL_HP', 'discard_self': True}]},
        'tool_bomb': {'name': '奢華炸彈', 'supertype': 'trainer', 'subtype': 'Pokémon Tool',
                      'passives': [{'op': 'ON_DAMAGED_COUNTERS', 'count': 12, 'discard_self': True}]},
        'tool_lucky': {'name': '幸運頭盔', 'supertype': 'trainer', 'subtype': 'Pokémon Tool',
                       'passives': [{'op': 'ON_DAMAGED_DRAW', 'count': 2}]},
        'tool_amulet': {'name': '希望護身符', 'supertype': 'trainer', 'subtype': 'Pokémon Tool',
                        'passives': [{'op': 'ON_KO_SEARCH', 'count': 3}]},
        'tool_baton': {'name': '沉重接力棒', 'supertype': 'trainer', 'subtype': 'Pokémon Tool',
                       'passives': [{'op': 'ON_KO_MOVE_ENERGY', 'count': 3, 'filter': 'basic_energy', 'min_retreat': 4}]},
        'tool_pglass': {'name': '力之沙漏', 'supertype': 'trainer', 'subtype': 'Pokémon Tool',
                        'passives': [{'op': 'END_OF_TURN_ATTACH_ENERGY', 'zone': 'discard', 'filter': 'basic_energy', 'count': 1}]},
        'tool_crystal': {'name': '璀璨結晶', 'supertype': 'trainer', 'subtype': 'Pokémon Tool',
                         'passives': [{'op': 'ATTACK_COST_REDUCTION', 'amount': 1, 'any_color': True, 'when': {'tera_in_play': True}}]},
        'tool_cgain': {'name': '反擊增幅器', 'supertype': 'trainer', 'subtype': 'Pokémon Tool',
                       'passives': [{'op': 'ATTACK_COST_REDUCTION', 'amount': 1, 'color': 'Colorless', 'when': {'behind': True}}]},
        'tool_pearl': {'name': '莉莉艾的珍珠', 'supertype': 'trainer', 'subtype': 'Pokémon Tool',
                       'passives': [{'op': 'PRIZE_MOD', 'delta': -1, 'filter': 'prefix:莉莉艾'}]},

        # Stadiums
        'stad_jam': {'name': '阻礙之塔', 'supertype': 'trainer', 'subtype': 'Stadium',
                     'passives': [{'op': 'TOOL_JAM'}]},
        'stad_az': {'name': '零之大空洞', 'supertype': 'trainer', 'subtype': 'Stadium',
                    'passives': [{'op': 'BENCH_LIMIT', 'limit': 8, 'requires': 'tera'}]},
        'stad_lively': {'name': '激動競技場', 'supertype': 'trainer', 'subtype': 'Stadium',
                        'passives': [{'op': 'MAX_HP', 'delta': 30, 'scope': 'both_board', 'filter': 'basic'}]},
        'stad_gravity': {'name': '引力山岳', 'supertype': 'trainer', 'subtype': 'Stadium',
                         'passives': [{'op': 'MAX_HP', 'delta': -30, 'scope': 'both_board', 'filter': 'stage2'}]},
        'stad_jungle': {'name': '危險密林', 'supertype': 'trainer', 'subtype': 'Stadium',
                        'passives': [{'op': 'POISON_COUNTERS', 'delta': 2, 'filter': '!type:Darkness'}]},
        'stad_festival': {'name': '祭典會場', 'supertype': 'trainer', 'subtype': 'Stadium',
                          'passives': [{'op': 'CONDITION_IMMUNITY'}]},
        'stad_mine': {'name': '夜間礦山', 'supertype': 'trainer', 'subtype': 'Stadium',
                      'passives': [{'op': 'ATTACK_COST_INCREASE', 'amount': 1, 'scope': 'both_board', 'filter': 'tera'}]},
        'stad_night': {'name': '夜間學院', 'supertype': 'trainer', 'subtype': 'Stadium',
                       'actionRuleFacts': {'op': 'PUT_HAND_ON_TOP', 'count': 1}},
        'stad_tree': {'name': '壯偉碩木', 'supertype': 'trainer', 'subtype': 'Stadium',
                      'actionRuleFacts': {'op': 'EVOLVE_FROM_DECK', 'filter': 'stage1', 'chain': True}},
    })
    return cat


class HijPrimitivesBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = _build_catalog()
        cls.eng = BattleEngine(cls.cat)

    def setUp(self):
        self.seq = itertools.count()

    def card(self, key: str, pid: str = P1) -> CardInstance:
        return CardInstance(f'h{next(self.seq):04d}', key, self.cat.default_printing_id(key), pid)

    def mon(self, key: str, *energies: str, tools: tuple[str, ...] = (), pid: str = P1) -> PokemonInPlay:
        c = self.card(key, pid)
        return PokemonInPlay(
            c.instance_id, [c],
            [self.card(e, pid) for e in energies],
            [self.card(t, pid) for t in tools],
        )

    def board(self, p1_active='basic60', p2_active='basic60', turn=3) -> MatchState:
        p1 = PlayerState(
            P1, P1,
            deck=[self.card('e_fire', P1) for _ in range(10)],
            active=self.mon(p1_active, pid=P1),
            bench=[self.mon('basic60', pid=P1)],
            prizes=[self.card('e_fire', P1) for _ in range(6)],
        )
        p2 = PlayerState(
            P2, P2,
            deck=[self.card('e_water', P2) for _ in range(10)],
            active=self.mon(p2_active, pid=P2),
            bench=[self.mon('basic60', pid=P2)],
            prizes=[self.card('e_water', P2) for _ in range(6)],
        )
        return MatchState('hij-test', 1, 1, turn, P1, P1, Phase.MAIN, {P1: p1, P2: p2})

    def apply(self, s: MatchState, kind: str, **params) -> MatchState:
        return self.eng.apply_command(s, s.active_player, {'type': kind, **params})

    def respond(self, s: MatchState, *refs: str) -> MatchState:
        q = s.pending_prompt
        self.assertIsNotNone(q)
        return self.eng.apply_command(s, q.player_id, {
            'type': 'RESPOND_PROMPT', 'prompt_id': q.prompt_id, 'selection': list(refs),
        })

    def play(self, s: MatchState, key: str, **params) -> MatchState:
        c = self.card(key, s.active_player)
        s.current.hand.append(c)
        return self.apply(s, 'PLAY_TRAINER', card_id=c.instance_id, **params)

    def actions(self, s: MatchState, kind: str) -> list[dict]:
        return [a for a in self.eng.get_legal_actions(s, s.active_player) if a['type'] == kind]


class TestR1MegaAndExport(HijPrimitivesBase):
    def test_battle_export_emits_mega_without_breaking_tera(self):
        cards = [
            {'card_id': 'm1', 'name': '超級沙奈朵ex', 'card_type': 'Pokémon', 'sub_type': '2階進化',
             'hp': 360, 'element_type': 'Psychic', 'skills_json': []},
            {'card_id': 'm2', 'name': 'Mega Lucario ex', 'card_type': 'Pokémon', 'sub_type': '1階進化',
             'hp': 340, 'element_type': 'Fighting', 'skills_json': []},
            {'card_id': 't1', 'name': '太晶皮卡丘ex', 'card_type': 'Pokémon', 'sub_type': '基礎',
             'hp': 200, 'element_type': 'Lightning',
             'skills_json': [{'type': 'rule', 'name': '太晶', 'effect': '在備戰區不受傷害'}]},
            {'card_id': 'e1', 'name': 'Mew ex', 'card_type': 'Pokémon', 'sub_type': '基礎',
             'hp': 180, 'element_type': 'Psychic', 'skills_json': []},
        ]
        docs = export_contract_from_cards(cards)
        core = docs['cards-core.json']['cards']
        by_name = {docs['cards-locale-zh-tw.json']['cards'][k]['name']: v for k, v in core.items()}
        self.assertIn('mega', by_name['超級沙奈朵ex']['rule_boxes'])
        self.assertNotIn('tera', by_name['超級沙奈朵ex']['rule_boxes'])
        self.assertIn('mega', by_name['Mega Lucario ex']['rule_boxes'])
        self.assertEqual(by_name['太晶皮卡丘ex']['rule_boxes'], ['tera'])
        self.assertNotIn('mega', by_name['Mew ex']['rule_boxes'])

    def test_mega_ex_3_prizes_and_view_flag(self):
        rules = self.cat.rules('mega_ex')
        self.assertEqual((rules.prize_value, rules.rule_box, rules.mega), (3, True, True))
        self.assertEqual((self.cat.rules('ex_basic').prize_value, self.cat.rules('ex_basic').mega), (2, False))
        s = self.board('ex_basic', 'mega_ex')
        s.players[P1].prizes = s.players[P1].prizes[:3]
        s.players[P1].active.attached_energy = [self.card('e_light')]
        s.players[P2].active.damage_counters = 30
        view = project_view(s, self.cat, P1)
        self.assertTrue(view['players'][P2]['active']['card']['mega'])
        self.assertEqual(view['players'][P2]['active']['card']['prize_value'], 3)
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual((s.phase, s.winner, s.win_reason), (Phase.GAME_OVER, P1, 'PRIZES'))
        self.assertEqual(s.players[P1].prizes_taken, 3)


class TestR2TriggersAndOnceFamily(HijPrimitivesBase):
    def test_meowth_ex_bench_trigger_optional_decline_and_once_family(self):
        s = self.board()
        p = s.current
        supp = self.card('supp_kofu')
        p.deck.append(supp)
        m1, m2, cousin = self.card('meowth_ex'), self.card('meowth_ex'), self.card('meowth_cousin')
        p.hand = [m1, m2, cousin]

        # Playing first Meowth ex prompts TRIGGER_ACCEPT (allow_pass=True)
        s = self.apply(s, 'PLAY_BASIC', card_id=m1.instance_id)
        q = s.pending_prompt
        self.assertEqual((q.prompt_type, q.min_select, q.max_select, q.allow_pass), (Q.CHOOSE_OPTION, 0, 1, True))
        self.assertIn('殺手鐧捕捉', q.title_zh)

        # Decline -> does NOT mark once_family; playing second Meowth ex still prompts!
        s = self.respond(s)
        self.assertNotIn('family:okunote', s.turn_flags)
        self.assertFalse(self.actions(s, 'USE_ABILITY'))  # trigger abilities never in USE_ABILITY

        s = self.apply(s, 'PLAY_BASIC', card_id=m2.instance_id)
        self.assertIsNotNone(s.pending_prompt)
        s = self.respond(s, 'yes')
        self.assertEqual(s.pending_prompt.prompt_type, Q.CHOOSE_CARDS)
        s = self.respond(s, supp.instance_id)
        self.assertIn(supp, s.current.hand)
        self.assertTrue(s.turn_flags.get('family:okunote'))

        # Playing cousin sharing once_family='okunote' in same turn does NOT prompt!
        s = self.apply(s, 'PLAY_BASIC', card_id=cousin.instance_id)
        self.assertIsNone(s.pending_prompt)

        # Next own turn resets once_family -> works again!
        s = self.apply(s, 'PASS_TURN')
        s = self.apply(s, 'PASS_TURN')
        m3 = self.card('meowth_ex')
        s.current.hand.append(m3)
        s = self.apply(s, 'PLAY_BASIC', card_id=m3.instance_id)
        self.assertIsNotNone(s.pending_prompt)

    def test_optional_evolve_trigger_and_swap_self_active(self):
        s = self.board('basic60', 'basic60', turn=3)
        s.current.active.turn_played = 1
        noct = self.card('noctowl_opt')
        s.current.hand = [noct]
        s.current.deck.append(self.card('item_potion'))
        s = self.apply(s, 'EVOLVE', card_id=noct.instance_id, target_id=s.current.active.instance_id)
        self.assertEqual(s.pending_prompt.prompt_type, Q.CHOOSE_OPTION)
        s = self.respond(s, 'yes')
        self.assertEqual(s.pending_prompt.prompt_type, Q.CHOOSE_CARDS)
        s = self.respond(s, s.pending_prompt.options[0]['id'])
        self.assertEqual(len(s.current.hand), 1)

        # Iron Leaves ex Rapid Vernier (SWAP_SELF_ACTIVE)
        leaves = self.card('iron_leaves')
        s.current.hand.append(leaves)
        s = self.apply(s, 'PLAY_BASIC', card_id=leaves.instance_id)
        s = self.respond(s, 'yes')
        self.assertEqual(s.current.active.instance_id, leaves.instance_id)


class TestR3Locks(HijPrimitivesBase):
    def test_item_supporter_stadium_attack_locks_and_passive_locks(self):
        # 1. Budew ITEM_LOCK blocks opponent Items on T+1, not Tools/Supporters/Stadiums, expires T+2.
        s = self.board('budew', 'basic60', turn=3)
        s.players[P2].hand = [self.card('item_shovel', P2), self.card('tool_cape', P2),
                              self.card('supp_kofu', P2), self.card('stad_lively', P2)]
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=0)  # Itchy Pollen -> now P2's turn 4
        self.assertEqual((s.active_player, s.turn_number), (P2, 4))
        self.assertTrue(locked(s, self.cat, P2, 'item'))
        self.assertFalse(locked(s, self.cat, P1, 'item'))
        view_p2 = project_view(s, self.cat, P2)
        self.assertTrue(view_p2['locks']['item']['active'])
        self.assertEqual(view_p2['locks']['item']['expiry_turn'], 4)
        self.assertIsNone(view_p2['locks']['supporter'])
        playable_ids = {a['card_id'] for a in self.actions(s, 'PLAY_TRAINER')}
        self.assertNotIn(s.players[P2].hand[0].instance_id, playable_ids)  # Item blocked!
        self.assertIn(s.players[P2].hand[1].instance_id, playable_ids)     # Tool allowed!
        self.assertIn(s.players[P2].hand[3].instance_id, playable_ids)     # Stadium allowed!

        # Pass to P1 (turn 5): lock expired & cleaned up
        s = self.apply(s, 'PASS_TURN')
        self.assertFalse(locked(s, self.cat, P2, 'item'))
        self.assertNotIn('lock:item', s.turn_flags)

        # 2. SUPPORTER_LOCK & STADIUM_LOCK
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=1)
        self.assertTrue(locked(s, self.cat, P2, 'supporter'))
        s = self.apply(s, 'PASS_TURN')
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=2)
        self.assertTrue(locked(s, self.cat, P2, 'stadium'))

        # 3. Passive lock (Tyranitar active) applies immediately and lifts when benched
        s2 = self.board('basic60', 'tyranitar_lock', turn=3)
        self.assertTrue(locked(s2, self.cat, P1, 'item'))
        self.assertEqual(active_locks(s2, self.cat, P1)['item']['kind'], 'passive')
        s2.players[P2].promote(s2.players[P2].bench[0].instance_id)
        self.assertFalse(locked(s2, self.cat, P1, 'item'))


class TestR4HpRules(HijPrimitivesBase):
    def test_tools_stadiums_auras_energies_doll_jamming_and_bench_view(self):
        s = self.board('cynthia_mon', 'stage2_fire', turn=3)
        p1, p2 = s.players[P1], s.players[P2]
        p1.active.attached_tools = [self.card('tool_cynthia', P1)]
        p1.bench = [self.mon('ludicolo'), self.mon('ludicolo'), self.mon('okidogi', 'e_dark'), self.mon('bramble')]
        p2.prizes_taken = 2

        # Cynthia's Power Weight (+70) + Ludicolo non-stackable (+40 once, NOT +80!) = 70 + 70 + 40 = 180
        self.assertEqual(max_hp(s, self.cat, p1.active), 180)
        # Okidogi: 130 + 100 (Darkness attached) + 40 (Ludicolo) = 270
        self.assertEqual(max_hp(s, self.cat, p1.bench[2]), 270)
        # Brambleghast: 100 + 50*2 (prizes_taken) + 40 = 240
        self.assertEqual(max_hp(s, self.cat, p1.bench[3]), 240)

        # Bench Pokémon view MUST expose max_hp, hp_bonus, hp_modifiers, remaining_hp
        p1.bench[2].damage_counters = 5
        view = project_view(s, self.cat, P1)
        oki_view = view['players'][P1]['bench'][2]
        self.assertEqual((oki_view['max_hp'], oki_view['hp_bonus'], oki_view['remaining_hp']), (270, 140, 220))

        # Jamming Tower disables tool (+70 gone -> 70 + 40 = 110), abilities remain
        s.stadium = self.card('stad_jam', P2)
        self.assertEqual(max_hp(s, self.cat, p1.active), 110)

        # Lively Stadium (+30 Basic) and Gravity Mountain (-30 Stage 2)
        s.stadium = self.card('stad_lively', P1)
        self.assertEqual(max_hp(s, self.cat, p1.active), 210)
        s.stadium = self.card('stad_gravity', P1)
        self.assertEqual(max_hp(s, self.cat, p2.active), 150)

        # Playing Gravity Mountain KOs a Stage 2 whose damage now >= max_hp
        s2 = self.board('basic60', 'stage2_fire', turn=3)
        s2.players[P2].active.damage_counters = 16  # 160 < 180, but >= 150 after Gravity Mountain!
        s2 = self.play(s2, 'stad_gravity')
        self.assertEqual(s2.players[P1].prizes_taken, 1)

        # Growing Grass Energy +20 only on Grass Pokémon
        gmon = self.mon('basic_grass', 'se_grass')
        fmon = self.mon('basic_fire', 'se_grass')
        s2.players[P1].bench = [gmon, fmon]
        self.assertEqual(max_hp(s2, self.cat, gmon), 120)
        self.assertEqual(max_hp(s2, self.cat, fmon), 70)

        # Doll (30 HP) and Fossil (60 HP) have bonus=0
        s3 = self.board()
        s3 = self.play(s3, 'item_doll')
        s3 = self.play(s3, 'item_fossil')
        self.assertEqual(hp_view(s3, self.cat, s3.players[P1].bench[-2])['max_hp'], 30)
        self.assertEqual(hp_view(s3, self.cat, s3.players[P1].bench[-2])['bonus'], 0)
        self.assertEqual(hp_view(s3, self.cat, s3.players[P1].bench[-1])['max_hp'], 60)
        self.assertEqual(hp_view(s3, self.cat, s3.players[P1].bench[-1])['bonus'], 0)


class TestR5SupportTransparency(HijPrimitivesBase):
    def test_unsupported_not_ready_and_exposed_in_card_view(self):
        s = self.board('unsup_mon', 'basic60', turn=3)
        s.current.active.attached_energy = [self.card('e_fire')]
        s.current.hand = [self.card('supp_unsup'), self.card('supp_partial')]
        self.assertFalse(self.actions(s, 'USE_ABILITY'))
        # Pure unsupported trainer not playable; partial sequence trainer IS playable!
        playable = {a['card_id'] for a in self.actions(s, 'PLAY_TRAINER')}
        self.assertNotIn(s.current.hand[0].instance_id, playable)
        self.assertIn(s.current.hand[1].instance_id, playable)
        # Attack with unsupported clause remains playable with printed damage
        self.assertEqual(len(self.actions(s, 'DECLARE_ATTACK')), 1)

        view = project_view(s, self.cat, P1)
        um = view['players'][P1]['active']['card']
        self.assertFalse(um['effect_supported'])
        self.assertEqual(um['support_status'], 'unimplemented')
        self.assertGreaterEqual(len(um['unsupported_clauses']), 2)
        self.assertFalse(um['abilities'][0]['supported'])
        self.assertFalse(um['attacks'][0]['supported'])

        # Partial trainer executes its supported DRAW(2) without crashing
        before_hand = len(s.current.hand)
        s = self.apply(s, 'PLAY_TRAINER', card_id=s.current.hand[1].instance_id)
        self.assertEqual(len(s.current.hand), before_hand - 1 + 2)


class TestComposableFilters(HijPrimitivesBase):
    def test_and_or_not_and_all_atoms(self):
        c = self.card
        self.assertTrue(matches(c('basic60'), 'basic,hp_max:70,!ex', self.cat))
        self.assertFalse(matches(c('basic_heavy'), 'basic,hp_max:70', self.cat))
        self.assertTrue(matches(c('basic_heavy'), 'basic,hp_min:150,basic_type:鬥', self.cat))
        self.assertTrue(matches(c('stage1_fire'), 'evolution,!stage2', self.cat))
        self.assertTrue(matches(c('stage2_fire'), 'evolution,stage2', self.cat))
        self.assertTrue(matches(c('basic60'), '(plain_pokemon|basic_energy)', self.cat))
        self.assertTrue(matches(c('e_water'), '(plain_pokemon|basic_energy)', self.cat))
        self.assertFalse(matches(c('ex_basic'), '(plain_pokemon|basic_energy)', self.cat))
        self.assertTrue(matches(c('e_water'), 'basic_energy:水', self.cat))
        self.assertTrue(matches(c('se_mist'), 'special_energy,!basic_energy', self.cat))
        self.assertTrue(matches(c('mega_ex'), 'mega_ex,ex,has_rule_box,!tera', self.cat))
        self.assertTrue(matches(c('tera_ex'), 'tera,ex,has_rule_box,!mega_ex', self.cat))
        self.assertTrue(matches(c('item_nestball'), 'item,name_contains:球', self.cat))
        self.assertTrue(matches(c('tool_cape'), 'tool,trainer', self.cat))
        self.assertTrue(matches(c('stad_jam'), 'stadium,trainer', self.cat))
        self.assertTrue(matches(c('supp_kofu'), 'supporter,name:海岱', self.cat))
        self.assertTrue(matches(c('cynthia_mon'), 'prefix:竹蘭,basic_type:Fighting', self.cat))
        self.assertTrue(matches(c('basic_dark'), '!type:Fire,type:惡', self.cat))
        self.assertFalse(matches(c('basic_dark'), '!type:Darkness', self.cat))
        damaged = self.mon('basic60')
        damaged.damage_counters = 3  # remaining HP = 30
        self.assertTrue(matches(damaged.top, 'remaining_hp_max:30', self.cat, mon=damaged))
        damaged.damage_counters = 2  # remaining HP = 40
        self.assertFalse(matches(damaged.top, 'remaining_hp_max:30', self.cat, mon=damaged))


class TestCoreHijOps(HijPrimitivesBase):
    def test_munkidori_move_counters_and_ko(self):
        s = self.board('basic60', 'basic60', turn=3)
        munki = self.mon('munkidori')
        s.current.bench.append(munki)
        s.current.active.damage_counters = 4
        # Without Darkness energy -> not ready
        self.assertFalse(self.actions(s, 'USE_ABILITY'))
        # Attach Darkness energy -> ready!
        munki.attached_energy.append(self.card('e_dark'))
        ab = self.actions(s, 'USE_ABILITY')
        self.assertEqual(len(ab), 1)
        s.players[P2].active.damage_counters = 3
        s = self.eng.apply_command(s, P1, ab[0])
        s = self.respond(s, s.current.active.instance_id)  # source
        s = self.respond(s, '3')                           # move 3 counters
        s = self.respond(s, s.players[P2].active.instance_id)  # target -> 60 dmg KO!
        self.assertEqual(s.players[P1].active.damage_counters, 1)
        self.assertEqual(s.players[P1].prizes_taken, 1)
        self.assertEqual(s.pending_prompt.prompt_type, Q.CHOOSE_PROMOTION)

    def test_dusknoir_self_ko_places_counters_first(self):
        s = self.board('basic60', 'basic_metal', turn=3)
        dusk = self.mon('dusknoir')
        s.current.bench.append(dusk)
        s.players[P1].prizes = s.players[P1].prizes[:1]  # P1 needs 1 prize to win!
        ab = self.actions(s, 'USE_ABILITY')[0]
        s = self.eng.apply_command(s, P1, ab)
        s = self.respond(s, s.players[P2].active.instance_id)  # 130 dmg >= 110 HP -> KOs P2 active + KOs Dusknoir
        self.assertEqual(s.players[P1].prizes_taken, 1)
        self.assertEqual(s.players[P2].prizes_taken, 1)
        self.assertEqual((s.phase, s.winner, s.win_reason), (Phase.GAME_OVER, P1, 'PRIZES'))

    def test_dragapult_distribute_6_counters_in_one_prompt(self):
        s = self.board('tera_ex', 'ex_basic', turn=3)
        s.current.active.attached_energy = [self.card('e_fire'), self.card('e_psychic')]
        b1, b2 = self.mon('basic_heavy', pid=P2), self.mon('basic_heavy', pid=P2)
        s.players[P2].bench = [b1, b2]
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=0)
        q = s.pending_prompt
        self.assertEqual((q.prompt_type, q.max_select, q.metadata.get('distribution')), (Q.CHOOSE_POKEMON_TARGET, 6, True))
        s = self.respond(s, b1.instance_id, b1.instance_id, b1.instance_id, b1.instance_id, b2.instance_id, b2.instance_id)
        self.assertEqual(s.players[P2].pokemon(b1.instance_id).damage_counters, 4)
        self.assertEqual(s.players[P2].pokemon(b2.instance_id).damage_counters, 2)

    def test_meowth_return_self_all_and_scoop_up_modes(self):
        s = self.board('meowth_ex', 'ex_basic', turn=3)
        e1 = self.card('e_fire')
        t1 = self.card('tool_cape')
        s.current.active.attached_energy = [e1]
        s.current.active.attached_tools = [t1]
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual(s.pending_prompt.prompt_type, Q.CHOOSE_PROMOTION)
        self.assertEqual(s.pending_prompt.player_id, P1)
        s = self.respond(s, s.players[P1].bench[0].instance_id)
        hand_ids = {c.instance_id for c in s.players[P1].hand}
        self.assertTrue({e1.instance_id, t1.instance_id}.issubset(hand_ids))

        # Scoop Up Cyclone (keep_attached=True) vs Turo (keep_attached=False)
        s2 = self.board('basic60', 'basic60', turn=3)
        e2, t2 = self.card('e_fire'), self.card('tool_cape')
        s2.current.bench[0].attached_energy = [e2]
        s2.current.bench[0].attached_tools = [t2]
        s2 = self.play(s2, 'item_scoop')
        s2 = self.respond(s2, s2.current.bench[0].instance_id)
        self.assertIn(e2, s2.current.hand)
        self.assertIn(t2, s2.current.hand)

        s3 = self.board('basic60', 'basic60', turn=3)
        e3 = self.card('e_fire')
        s3.current.bench[0].attached_energy = [e3]
        s3 = self.play(s3, 'item_turo')
        s3 = self.respond(s3, s3.current.bench[0].instance_id)
        self.assertIn(e3, s3.current.discard)

    def test_prime_catcher_repel_ciphermaniac_ballguy_grandtree_devolve(self):
        # Prime Catcher switches opp active THEN own active
        s = self.board('basic60', 'basic60', turn=3)
        opp_b, own_b = s.players[P2].bench[0].instance_id, s.players[P1].bench[0].instance_id
        s = self.play(s, 'item_prime')
        s = self.respond(s, opp_b)
        self.assertEqual(s.players[P2].active.instance_id, opp_b)
        s = self.respond(s, own_b)
        self.assertEqual(s.players[P1].active.instance_id, own_b)

        # Repel lets opponent choose own promotion
        s = self.play(s, 'item_repel')
        self.assertEqual(s.pending_prompt.player_id, P2)
        s = self.respond(s, s.players[P2].bench[0].instance_id)

        # Ciphermaniac's Codebreaking puts chosen cards on TOP after shuffling
        s2 = self.board()
        c_a, c_b = self.card('supp_kofu'), self.card('item_potion')
        s2.current.deck.extend([c_a, c_b])
        s2 = self.play(s2, 'supp_cipher')
        s2 = self.respond(s2, c_a.instance_id, c_b.instance_id)
        self.assertEqual([c.instance_id for c in s2.current.deck[:2]], [c_a.instance_id, c_b.instance_id])

        # Ball Guy enforces different_names=True
        s3 = self.board()
        nb1, nb2, ub1 = self.card('item_nestball'), self.card('item_nestball'), self.card('item_ultraball')
        s3.current.deck = [nb1, nb2, ub1]
        s3 = self.play(s3, 'item_ballguy')
        with self.assertRaises(RuleError):
            self.respond(s3, nb1.instance_id, nb2.instance_id)
        s3 = self.respond(s3, nb1.instance_id, ub1.instance_id)
        self.assertEqual(len(s3.current.hand), 2)

        # Grand Tree chain evolves Basic -> Stage 1 -> Stage 2 from deck
        s4 = self.board('basic_fire', 'basic60', turn=3)
        st1, st2 = self.card('stage1_fire'), self.card('stage2_fire')
        s4.current.deck.extend([st1, st2])
        s4 = self.play(s4, 'stad_tree')
        s4 = self.apply(s4, 'USE_STADIUM')
        s4 = self.respond(s4, s4.current.active.instance_id)
        s4 = self.respond(s4, st1.instance_id)
        s4 = self.respond(s4, st2.instance_id)
        self.assertEqual(s4.current.active.top.logical_card_key, 'stage2_fire')

        # Devolve triggers KO when damage >= devolved HP
        s5 = self.board('basic60', 'basic_fire', turn=3)
        s5.players[P2].active.evolution_stack.append(self.card('stage1_fire', P2))
        s5.players[P2].active.damage_counters = 8  # 80 < 110 (Stage 1), >= 70 (Basic)!
        s5 = self.play(s5, 'item_devolve')
        s5 = self.respond(s5, s5.players[P2].active.instance_id)
        self.assertEqual(s5.players[P1].prizes_taken, 1)

    def test_hand_disruption_unfair_stamp_kofu_academy_ticket_mill_duskball(self):
        # Unfair Stamp blocked without own_ko_last_turn, playable after opponent KO!
        s = self.board('basic60', 'basic60', turn=3)
        stamp = self.card('item_unfair')
        s.current.hand = [stamp]
        self.assertFalse(self.actions(s, 'PLAY_TRAINER'))
        s.turn_flags['ko_by_turn'] = {P1: 2}
        self.assertTrue(self.actions(s, 'PLAY_TRAINER'))
        s = self.apply(s, 'PLAY_TRAINER', card_id=stamp.instance_id)
        self.assertEqual((len(s.players[P1].hand), len(s.players[P2].hand)), (5, 2))

        # Carmine allowed on Turn 1 going first!
        s1 = self.board(turn=1)
        carmine = self.card('supp_carmine')
        s1.current.hand = [carmine, self.card('item_potion')]
        self.assertTrue(self.actions(s1, 'PLAY_TRAINER'))
        s1 = self.apply(s1, 'PLAY_TRAINER', card_id=carmine.instance_id)
        self.assertEqual(len(s1.current.hand), 5)

        # Hand Trimmer trims opponent first, then self
        s2 = self.board()
        s2.players[P1].hand = [self.card('e_fire') for _ in range(4)]
        s2.players[P2].hand = [self.card('e_water', P2) for _ in range(4)]
        s2 = self.play(s2, 'item_trim')
        self.assertEqual(s2.pending_prompt.player_id, P2)
        s2 = self.respond(s2, s2.players[P2].hand[0].instance_id, s2.players[P2].hand[1].instance_id)
        self.assertEqual(s2.pending_prompt.player_id, P1)
        s2 = self.respond(s2, s2.players[P1].hand[0].instance_id, s2.players[P1].hand[1].instance_id)
        self.assertEqual((len(s2.players[P1].hand), len(s2.players[P2].hand)), (2, 2))

        # Eri discards opponent Items; Enhanced Hammer discards Special Energy; Tool Scrapper discards Tools
        s3 = self.board()
        opp_item = self.card('item_potion', P2)
        s3.players[P2].hand = [opp_item, self.card('e_water', P2)]
        s3 = self.play(s3, 'item_eri')
        s3 = self.respond(s3, opp_item.instance_id)
        self.assertIn(opp_item, s3.players[P2].discard)

        opp_se = self.card('se_mist', P2)
        s3.players[P2].active.attached_energy = [opp_se]
        s3 = self.play(s3, 'item_ehammer')
        s3 = self.respond(s3, opp_se.instance_id)
        self.assertIn(opp_se, s3.players[P2].discard)

        # Tool Scrapper + Megaton Blower
        t_opp = self.card('tool_cape', P2)
        s3.players[P2].active.attached_tools = [t_opp]
        s3 = self.play(s3, 'item_scrapper')
        s3 = self.respond(s3, t_opp.instance_id)
        self.assertFalse(s3.players[P2].active.attached_tools)

        s3.players[P2].active.attached_tools = [self.card('tool_cape', P2)]
        s3.players[P2].active.attached_energy = [self.card('se_mist', P2)]
        s3.stadium = self.card('stad_lively', P2)
        s3 = self.play(s3, 'item_blower')
        self.assertIsNone(s3.stadium)
        self.assertFalse(s3.players[P2].active.attached_tools)
        self.assertFalse(s3.players[P2].active.attached_energy)

        # Academy at Night, Kofu, Mill, Prize Reset, Dusk Ball, Explorer's Guidance, Secret Box, Draw Per
        s4 = self.board('basic60', 'mega_ex', turn=3)
        h1, h2 = self.card('e_fire'), self.card('e_water')
        s4.current.hand = [h1, h2]
        s4 = self.play(s4, 'stad_night')
        s4 = self.apply(s4, 'USE_STADIUM')
        s4 = self.respond(s4, h1.instance_id)
        self.assertEqual(s4.current.deck[0].instance_id, h1.instance_id)

        s4.current.hand.append(self.card('e_grass'))
        s4 = self.play(s4, 'supp_kofu')
        s4 = self.respond(s4, s4.current.hand[0].instance_id, s4.current.hand[1].instance_id)
        self.assertEqual(len(s4.current.hand), 4)

        before_deck = len(s4.current.deck)
        s4 = self.play(s4, 'item_shovel')
        self.assertEqual(len(s4.current.deck), before_deck - 2)

        old_prizes = [c.instance_id for c in s4.current.prizes]
        s4 = self.play(s4, 'item_ticket')
        self.assertEqual(len(s4.current.prizes), len(old_prizes))

        # Dusk Ball looks at bottom
        bot_mon = self.card('basic_grass')
        s4.current.deck.append(bot_mon)
        s4 = self.play(s4, 'item_duskball')
        s4 = self.respond(s4, bot_mon.instance_id)
        self.assertIn(bot_mon, s4.current.hand)

        # Explorer's Guidance discards unselected cards
        s5 = self.board()
        s5 = self.play(s5, 'supp_explorer')
        opts = [o['id'] for o in s5.pending_prompt.options[:2]]
        s5 = self.respond(s5, *opts)
        self.assertEqual(len(s5.current.discard), 3)  # supporter + 2 discarded

        # Secret Box multi-search + Draw Per opp_mega_ex
        s6 = self.board('basic60', 'mega_ex')
        it_c, su_c = self.card('item_potion'), self.card('supp_kofu')
        s6.current.deck.extend([it_c, su_c])
        s6 = self.play(s6, 'supp_secret')
        s6 = self.respond(s6, it_c.instance_id)
        s6 = self.respond(s6, su_c.instance_id)
        self.assertTrue({it_c, su_c}.issubset(set(s6.current.hand)))
        s6 = self.play(s6, 'supp_draw_per')
        self.assertEqual(len(s6.current.hand), 3)

    def test_move_energy_and_scramble_switch(self):
        s = self.board('basic60', 'basic60', turn=3)
        e1 = self.card('e_fire')
        s.current.active.attached_energy = [e1]
        s = self.play(s, 'item_move_e')
        s = self.respond(s, e1.instance_id)
        s = self.respond(s, s.current.bench[0].instance_id)
        self.assertIn(e1, s.current.bench[0].attached_energy)

        s = self.play(s, 'item_scramble')
        old_bench = s.current.bench[0].instance_id
        s.current.active.attached_energy = [self.card('e_water')]
        e2 = s.current.active.attached_energy[0]
        s = self.respond(s, old_bench)
        s = self.respond(s, e2.instance_id)
        self.assertEqual(s.current.active.instance_id, old_bench)
        self.assertIn(e2, s.current.active.attached_energy)


class TestPassivesAreaZeroAndCombat(HijPrimitivesBase):
    def test_area_zero_underdepths_expand_and_auto_trim_on_leave(self):
        s = self.board('tera_ex', 'basic60', turn=3)
        s = self.play(s, 'stad_az')
        self.assertEqual(s.players[P1].max_bench_size, 8)
        self.assertEqual(s.players[P2].max_bench_size, 5)  # P2 has no Tera!
        # Fill P1 bench to 7 Pokémon
        for _ in range(6):
            b = self.card('basic60')
            s.current.hand.append(b)
            s = self.apply(s, 'PLAY_BASIC', card_id=b.instance_id)
        self.assertEqual(len(s.current.bench), 7)

        # Replacing Area Zero Underdepths with Lively Stadium forces P1 to trim 2 benched Pokémon!
        s = self.apply(s, 'PASS_TURN')
        s = self.play(s, 'stad_lively')
        q = s.pending_prompt
        self.assertEqual((q.prompt_type, q.player_id, q.min_select, q.max_select), (Q.CHOOSE_POKEMON_TARGET, P1, 2, 2))
        s = self.respond(s, q.options[0]['id'], q.options[1]['id'])
        self.assertEqual(len(s.players[P1].bench), 5)

    def test_shaymin_no_rule_bench_protect_and_farigiraf_basic_ex_block(self):
        s = self.board('basic_light', 'basic60', turn=3)
        s.current.active.attached_energy = [self.card('e_light')]
        plain_b = self.mon('basic60', pid=P2)
        ex_b = self.mon('ex_basic', pid=P2)
        s.players[P2].bench = [self.mon('shaymin', pid=P2), plain_b, ex_b]
        # Attack 1 deals 40 bench damage: blocked on plain_b, NOT blocked on ex_b!
        s_plain = self.apply(deepcopy(s), 'DECLARE_ATTACK', attack_index=1)
        s_plain = self.respond(s_plain, plain_b.instance_id)
        self.assertEqual(s_plain.players[P2].pokemon(plain_b.instance_id).total_damage, 0)

        s_ex = self.apply(deepcopy(s), 'DECLARE_ATTACK', attack_index=1)
        s_ex = self.respond(s_ex, ex_b.instance_id)
        self.assertEqual(s_ex.players[P2].pokemon(ex_b.instance_id).total_damage, 40)

        # Farigiraf ex blocks Basic ex, does NOT block Stage 2 Mega ex!
        s2 = self.board('ex_basic', 'farigiraf_ex', turn=3)
        s2.current.active.attached_energy = [self.card('e_light')]
        self.assertEqual(estimate_attack_damage(s2, self.cat, P1, 0)['estimated_damage'], 0)
        s2 = self.apply(s2, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual(s2.players[P2].active.total_damage, 0)

        s3 = self.board('mega_ex', 'farigiraf_ex', turn=3)
        s3.current.active.attached_energy = [self.card('e_psychic')]
        s3 = self.apply(s3, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual(s3.players[P2].active.total_damage, 120)

        # Cornerstone Ogerpon blocks ALL ex
        s4 = self.board('mega_ex', 'cornerstone', turn=3)
        s4.current.active.attached_energy = [self.card('e_psychic')]
        s4 = self.apply(s4, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual(s4.players[P2].active.total_damage, 0)

    def test_turn_boost_next_turn_dr_acerola_briar_and_pearl(self):
        # Black Belt +40 vs ex & Premium Power Pro +30 for Fighting attacker
        s = self.board('basic_heavy', 'ex_basic', turn=3)
        s.current.active.attached_energy = [self.card('e_fight')]
        s = self.play(s, 'supp_blackbelt')
        s = self.play(s, 'item_protein')
        self.assertEqual(estimate_attack_damage(s, self.cat, P1, 0)['estimated_damage'], 150)

        # Iron Defender (-30 for Metal next turn) & Acerola's Mischief (prevent ex damage next turn)
        s2 = self.board('basic_metal', 'ex_basic', turn=3)
        s2.players[P2].active.attached_energy = [self.card('e_light')]
        s2 = self.play(s2, 'item_irondef')
        s2 = self.apply(s2, 'PASS_TURN')
        self.assertEqual(estimate_attack_damage(s2, self.cat, P2, 0)['estimated_damage'], 70)

        s3 = self.board('basic_metal', 'ex_basic', turn=3)
        s3.players[P2].active.attached_energy = [self.card('e_light')]
        s3 = self.play(s3, 'supp_acerola')
        s3 = self.apply(s3, 'PASS_TURN')
        self.assertEqual(estimate_attack_damage(s3, self.cat, P2, 0)['estimated_damage'], 0)

        # Briar (+1 prize when opp has exactly 2 prizes) & Lillie's Pearl (-1 prize on Lillie's Pokémon)
        s4 = self.board('ex_basic', 'lillie_mon', turn=3)
        s4.current.active.attached_energy = [self.card('e_light')]
        s4.players[P2].active.attached_tools = [self.card('tool_pearl', P2)]
        s4.players[P2].active.damage_counters = 15
        s4.players[P2].prizes = s4.players[P2].prizes[:2]
        s4 = self.play(s4, 'supp_briar')
        s4 = self.apply(s4, 'DECLARE_ATTACK', attack_index=0)
        # Base 2 - 1 (Pearl) + 1 (Briar) = 2 prizes taken!
        self.assertEqual(s4.players[P1].prizes_taken, 2)

    def test_on_damaged_on_ko_powerglass_poison_festival_and_cost_mods(self):
        # Deluxe Bomb (12 counters + discard_self) & Lucky Helmet (draw 2)
        s = self.board('ex_basic', 'ex_basic', turn=3)
        s.current.active.attached_energy = [self.card('e_light')]
        s.players[P2].active.attached_tools = [self.card('tool_bomb', P2)]
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual(s.players[P1].active.damage_counters, 12)
        self.assertFalse(s.players[P2].active.attached_tools)

        # Survival Brace (survive at 10 HP + discard_self)
        s2 = self.board('tera_ex', 'basic60', turn=3)
        s2.current.active.attached_energy = [self.card('e_fire'), self.card('e_psychic')]
        s2.players[P2].active.attached_tools = [self.card('tool_brace', P2)]
        s2 = self.apply(s2, 'DECLARE_ATTACK', attack_index=0)
        s2 = self.respond(s2)  # 0 bench counters
        self.assertEqual(s2.players[P2].active.total_damage, 50)
        self.assertFalse(s2.players[P2].active.attached_tools)

        # Heavy Baton moves basic energy to bench BEFORE promote (even with 1 bench Pokémon!)
        s3 = self.board('ex_basic', 'basic_heavy', turn=3)
        s3.current.active.attached_energy = [self.card('e_light')]
        be1, be2 = self.card('e_fight', P2), self.card('e_fight', P2)
        s3.players[P2].active.attached_energy = [be1, be2]
        s3.players[P2].active.attached_tools = [self.card('tool_baton', P2)]
        s3.players[P2].active.damage_counters = 10
        only_bench = s3.players[P2].bench[0].instance_id
        s3 = self.apply(s3, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual((s3.pending_prompt.prompt_type, s3.pending_prompt.player_id), (Q.CHOOSE_CARDS, P2))
        s3 = self.respond(s3, be1.instance_id, be2.instance_id)
        s3 = self.respond(s3, only_bench)
        s3 = self.respond(s3, only_bench)
        s3 = self.respond(s3, only_bench)  # promote
        self.assertEqual(len(s3.players[P2].active.attached_energy), 2)

        # Amulet of Hope (ON_KO_SEARCH 3)
        s4 = self.board('ex_basic', 'basic60', turn=3)
        s4.current.active.attached_energy = [self.card('e_light')]
        s4.players[P2].active.attached_tools = [self.card('tool_amulet', P2)]
        s4 = self.apply(s4, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual((s4.pending_prompt.prompt_type, s4.pending_prompt.max_select), (Q.CHOOSE_CARDS, 3))

        # Powerglass attaches basic energy from discard at end of turn
        s5 = self.board('basic60', 'basic60', turn=3)
        s5.current.active.attached_tools = [self.card('tool_pglass')]
        de = self.card('e_fire')
        s5.current.discard = [de]
        s5 = self.apply(s5, 'PASS_TURN')
        self.assertEqual(s5.pending_prompt.prompt_type, Q.CHOOSE_CARDS)
        s5 = self.respond(s5, de.instance_id)
        self.assertIn(de, s5.players[P1].active.attached_energy)

        # Perilous Jungle (+2 poison counters to non-Darkness, +0 to Darkness)
        s6 = self.board('basic60', 'basic_dark', turn=3)
        s6.stadium = self.card('stad_jungle')
        s6.players[P1].active.special_conditions = ['Poisoned']
        s6.players[P2].active.special_conditions = ['Poisoned']
        s6 = self.apply(s6, 'PASS_TURN')
        self.assertEqual(s6.players[P1].active.damage_counters, 3)  # 1 + 2
        self.assertEqual(s6.players[P2].active.damage_counters, 1)  # Darkness unaffected

        # Festival Grounds clears conditions on Pokémon with attached energy
        s7 = self.board('basic60', 'basic60', turn=3)
        s7.current.active.attached_energy = [self.card('e_fire')]
        s7.current.active.special_conditions = ['Poisoned']
        s7 = self.play(s7, 'stad_festival')
        self.assertFalse(s7.current.active.special_conditions)

        # Sparkling Crystal (any_color=True) lets Dragapult ex [R, P] attack with just 1 Fire!
        # Nighttime Mine increases Tera attack cost by +1 Colorless!
        s8 = self.board('tera_ex', 'basic60', turn=3)
        s8.current.active.attached_energy = [self.card('e_fire')]
        self.assertFalse(self.actions(s8, 'DECLARE_ATTACK'))
        s8.current.active.attached_tools = [self.card('tool_crystal')]
        self.assertTrue(self.actions(s8, 'DECLARE_ATTACK'))
        s8.stadium = self.card('stad_mine')
        self.assertFalse(self.actions(s8, 'DECLARE_ATTACK'))  # needs 1 more energy now


class TestAll17SpecialEnergies(HijPrimitivesBase):
    def test_mist_and_rocky_block_attack_effects_not_damage(self):
        for se, defender in [('se_mist', 'basic60'), ('se_rocky', 'basic_heavy')]:
            s = self.board('budew', defender, turn=3)
            s.players[P2].active.attached_energy = [self.card(se, P2)]
            # Poison attack blocked
            s = self.apply(s, 'DECLARE_ATTACK', attack_index=3)
            self.assertFalse(s.players[P2].active.special_conditions)
            # Damage attack NOT blocked
            s = self.apply(s, 'PASS_TURN')
            s = self.apply(s, 'DECLARE_ATTACK', attack_index=0)
            self.assertEqual(s.players[P2].active.total_damage, 10)

    def test_neo_upper_tr_energy_ignition_prism_and_attach_hooks(self):
        # Neo Upper: 2 wild on Stage 2, 1 C on Basic
        self.assertTrue(can_pay_energy_cost(self.mon('stage2_fire', 'se_neo'), ['R', 'W'], self.cat))
        self.assertFalse(can_pay_energy_cost(self.mon('basic_fire', 'se_neo'), ['R'], self.cat))
        self.assertTrue(can_pay_energy_cost(self.mon('basic_fire', 'se_neo'), ['C'], self.cat))

        # Prism: 1 wild on Basic, 1 C on Stage 1
        self.assertTrue(can_pay_energy_cost(self.mon('basic_fire', 'se_prism'), ['W'], self.cat))
        self.assertFalse(can_pay_energy_cost(self.mon('stage1_fire', 'se_prism'), ['W'], self.cat))

        # Team Rocket's Energy: 2 P/D on TR mon; discarded immediately if attached to non-TR mon!
        self.assertTrue(can_pay_energy_cost(self.mon('tr_mon', 'se_tr'), ['P', 'D'], self.cat))
        s = self.board('basic60', 'basic60', turn=3)
        tr_e = self.card('se_tr')
        s.current.hand = [tr_e]
        s = self.apply(s, 'ATTACH_ENERGY', card_id=tr_e.instance_id, target_id=s.current.active.instance_id)
        self.assertIn(tr_e, s.current.discard)
        self.assertFalse(s.current.active.attached_energy)

        # Enriching Energy draws 4 on attach
        s2 = self.board('basic60', 'basic60', turn=3)
        en_e = self.card('se_enrich')
        s2.current.hand = [en_e]
        s2 = self.apply(s2, 'ATTACH_ENERGY', card_id=en_e.instance_id, target_id=s2.current.active.instance_id)
        self.assertEqual(len(s2.current.hand), 4)

        # Telepathic Psychic Energy searches up to 2 Basic Psychic to bench on attach
        s3 = self.board('basic_psychic', 'basic60', turn=3)
        tp_e = self.card('se_tele')
        bp1, bp2 = self.card('basic_psychic'), self.card('basic_psychic')
        s3.current.hand = [tp_e]
        s3.current.deck.extend([bp1, bp2])
        s3 = self.apply(s3, 'ATTACH_ENERGY', card_id=tp_e.instance_id, target_id=s3.current.active.instance_id)
        self.assertEqual(s3.pending_prompt.prompt_type, Q.CHOOSE_CARDS)
        s3 = self.respond(s3, bp1.instance_id, bp2.instance_id)
        self.assertEqual(len(s3.current.bench), 3)

        # Ignition Energy provides 3 C on evolved & discards at end of turn
        self.assertTrue(can_pay_energy_cost(self.mon('stage1_fire', 'se_ign'), ['C', 'C', 'C'], self.cat))
        s4 = self.board('stage1_fire', 'basic60', turn=3)
        ign = self.card('se_ign')
        s4.current.active.attached_energy = [ign]
        s4 = self.apply(s4, 'PASS_TURN')
        self.assertIn(ign, s4.players[P1].discard)

    def test_boomerang_nitro_legacy_spiky_bubbly_magnetic_voltaic_shadowy(self):
        # Boomerang re-attaches after attack discard; Nitro Fire returns to hand on Fire Pokémon
        s = self.board('basic_fire', 'basic_heavy', turn=3)
        boom, nitro = self.card('se_boom'), self.card('se_nitro')
        s.current.active.attached_energy = [boom, nitro]
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=0)  # discards 1 energy
        s_boom = self.respond(deepcopy(s), boom.instance_id)
        self.assertIn(boom, s_boom.players[P1].active.attached_energy)
        s_nitro = self.respond(deepcopy(s), nitro.instance_id)
        self.assertIn(nitro, s_nitro.players[P1].hand)

        # Legacy Energy reduces prizes by 1 ONCE PER GAME
        s2 = self.board('ex_basic', 'ex_basic', turn=3)
        s2.current.active.attached_energy = [self.card('e_light')]
        s2.players[P2].active.attached_energy = [self.card('se_legacy', P2)]
        s2.players[P2].active.damage_counters = 20
        s2.players[P2].bench = [self.mon('ex_basic', 'se_legacy', pid=P2)]
        s2.players[P2].bench[0].damage_counters = 20
        s2 = self.apply(s2, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual(s2.players[P1].prizes_taken, 1)  # 2 - 1 = 1!
        s2 = self.respond(s2, s2.players[P2].bench[0].instance_id)
        s2 = self.apply(s2, 'PASS_TURN')
        s2 = self.apply(s2, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual(s2.players[P1].prizes_taken, 3)  # 2nd Legacy Energy gives full 2 prizes!

        # Spiky Energy reflects 2 counters even under Jamming Tower!
        s3 = self.board('ex_basic', 'basic60', turn=3)
        s3.stadium = self.card('stad_jam')
        s3.current.active.attached_energy = [self.card('e_light')]
        s3.players[P2].active.attached_energy = [self.card('se_spiky', P2)]
        s3 = self.apply(s3, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual(s3.players[P1].active.damage_counters, 2)

        # Bubbly Water clears & blocks conditions on Water Pokémon
        s4 = self.board('basic_water', 'basic60', turn=3)
        s4.current.active.special_conditions = ['Burned']
        bw = self.card('se_bubbly')
        s4.current.hand = [bw]
        s4 = self.apply(s4, 'ATTACH_ENERGY', card_id=bw.instance_id, target_id=s4.current.active.instance_id)
        self.assertFalse(s4.current.active.special_conditions)

        # Magnetic Metal gives 0 retreat on Metal Pokémon only
        s5 = self.board('basic_metal', 'basic60', turn=3)
        s5.current.active.attached_energy = [self.card('se_metal')]
        self.assertEqual(retreat_cost(s5.current, self.cat, s5), 0)

        # Voltaic Lightning: +20 active damage on Lightning, 0 on Fire, 0 on bench
        self.assertEqual(compute_energy_damage_modifier(self.mon('basic_light', 'se_volt'), self.cat), 20)
        self.assertEqual(compute_energy_damage_modifier(self.mon('basic_fire', 'se_volt'), self.cat), 0)
        self.assertEqual(compute_energy_damage_modifier(self.mon('basic_light', 'se_volt'), self.cat, active_target=False), 0)

        # Shadowy Darkness prevents bench damage on Darkness Pokémon
        s6 = self.board('basic_light', 'basic60', turn=3)
        s6.current.active.attached_energy = [self.card('e_light')]
        sd_b = self.mon('basic_dark', 'se_shadow', pid=P2)
        s6.players[P2].bench = [sd_b]
        s6 = self.apply(s6, 'DECLARE_ATTACK', attack_index=1)
        s6 = self.respond(s6, sd_b.instance_id)
        self.assertEqual(s6.players[P2].pokemon(sd_b.instance_id).total_damage, 0)


class TestPurePreviewAndSerialization(HijPrimitivesBase):
    def test_estimate_attack_damage_is_100_percent_pure(self):
        s = self.board('ex_basic', 'mega_ex', turn=3)
        s.current.active.attached_energy = [self.card('e_light')]
        before_json = json.dumps(serialize_state(s), sort_keys=True)
        before_hash = state_hash(s)
        for idx in (0, 1, 2):  # normal, coin flip, mill scaling
            dp = estimate_attack_damage(s, self.cat, P1, idx)
            self.assertIn('estimated_damage', dp)
            if idx in (1, 2):
                self.assertTrue(dp['is_variable'])
        self.assertEqual(json.dumps(serialize_state(s), sort_keys=True), before_json)
        self.assertEqual(state_hash(s), before_hash)

    def test_roundtrip_state_hash_with_cross_turn_locks_and_flags(self):
        s = self.board('budew', 'mega_ex', turn=3)
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=0)
        raw = json.dumps(serialize_state(s), sort_keys=True)
        loaded = deserialize_state(raw)
        self.assertEqual(state_hash(loaded), state_hash(s))
        self.assertTrue(locked(loaded, self.cat, P2, 'item'))


if __name__ == '__main__':
    unittest.main()
