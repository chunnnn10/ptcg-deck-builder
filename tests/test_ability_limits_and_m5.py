"""Regression tests for ability usage limits (per-copy vs player-wide vs unlimited),
M5 沐淨 (variable discard × multiplier draw), official TW H/I/J card names/effects,
and TW template compiler fixes.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from battle_engine import (
    BattleEngine,
    CardCatalog,
    CardInstance,
    MatchState,
    Phase,
    PlayerState,
    PokemonInPlay,
)
from battle_engine.catalog import normalized
from battle_engine.combat import estimate_attack_damage
from battle_engine.facts import compile_rules
from battle_engine.rules_hij import (
    HIJ_ABILITIES,
    HIJ_STADIUMS,
    HIJ_TOOLS,
    HIJ_TRAINERS,
    _HIJ_ENERGY_BUILT,
    compile_ability_text,
    compile_trainer_text,
)


def _build_catalog(specs: dict[str, dict]) -> CardCatalog:
    core: dict[str, dict] = {}
    printings: dict[str, dict] = {}
    locale: dict[str, dict] = {}
    for key, spec in specs.items():
        st = spec.get('supertype', 'pokemon')
        subtypes = list(spec.get('subtypes', []))
        if spec.get('is_basic_energy') and 'Basic Energy' not in subtypes:
            subtypes.append('Basic Energy')
        core_row = {
            'logical_card_key': key,
            'supertype': st,
            'subtypes': subtypes,
            'stage': spec.get('stage', 'Basic' if st == 'pokemon' else ''),
            'hp': int(spec.get('hp', 100 if st == 'pokemon' else 0)),
            'types': list(spec.get('types', ['Colorless'] if st == 'pokemon' else [])),
            'retreat_cost': int(spec.get('retreat_cost', 1 if st == 'pokemon' else 0)),
            'weaknesses': list(spec.get('weaknesses', [])),
            'resistances': list(spec.get('resistances', [])),
            'rule_boxes': list(spec.get('rule_boxes', [])),
            'tags': list(spec.get('tags', [])),
            'evolves_from_name': spec.get('evolves_from_name', ''),
            'is_basic_energy': bool(spec.get('is_basic_energy', False)),
            'abilities': [
                {'name_key': f'{key}:ab:{i}'}
                for i, _ in enumerate(spec.get('abilities', []))
            ],
            'attacks': [
                {
                    'name_key': f'{key}:atk:{i}',
                    'energy_cost': list(a.get('cost', [])),
                    'damage_base': int(a.get('damage', 0)),
                    'damage_modifier': a.get('damage_modifier', ''),
                }
                for i, a in enumerate(spec.get('attacks', []))
            ],
        }
        core[key] = core_row
        printings[f'p:{key}'] = {
            'printing_id': f'p:{key}',
            'logical_card_key': key,
            'set_code': spec.get('set_code', 'M5'),
            'card_number': spec.get('card_number', '001'),
        }
        locale[key] = {
            'name': spec['name'],
            'subtype_label': spec.get('subtype_label', ''),
            'effect_text': spec.get('effect_text', ''),
            'rule_text': spec.get('rule_text', ''),
            'abilities': [
                {'name_key': f'{key}:ab:{i}', 'name': ab['name'], 'effect': ab.get('effect', '')}
                for i, ab in enumerate(spec.get('abilities', []))
            ],
            'attacks': [
                {'name_key': f'{key}:atk:{i}', 'name': a['name'], 'effect': a.get('effect', '')}
                for i, a in enumerate(spec.get('attacks', []))
            ],
        }
    return CardCatalog.from_dicts(core, printings, locale)


def _synth_specs() -> dict[str, dict]:
    return {
        'e_dark': {'name': '基本【惡】能量', 'supertype': 'energy', 'types': ['Darkness'], 'is_basic_energy': True},
        'e_grass': {'name': '基本【草】能量', 'supertype': 'energy', 'types': ['Grass'], 'is_basic_energy': True},
        'e_fight': {'name': '基本【鬥】能量', 'supertype': 'energy', 'types': ['Fighting'], 'is_basic_energy': True},
        'e_water': {'name': '基本【水】能量', 'supertype': 'energy', 'types': ['Water'], 'is_basic_energy': True},
        'e_psychic': {'name': '基本【超】能量', 'supertype': 'energy', 'types': ['Psychic'], 'is_basic_energy': True},
        'e_shadow_dark': {'name': '暗影【惡】能量', 'supertype': 'energy', 'types': ['Darkness'], 'is_basic_energy': False},
        'basic_c': {'name': '一般小怪', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 120, 'types': ['Colorless'],
                    'attacks': [{'name': '撞擊', 'cost': [], 'damage': 40}]},
        'basic_d': {'name': '惡系基礎', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 120, 'types': ['Darkness'],
                    'attacks': [{'name': '暗擊', 'cost': [], 'damage': 40}]},
        'basic_f': {'name': '鬥系基礎', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 90, 'types': ['Fighting']},
        'basic_w': {'name': '水系基礎', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 100, 'types': ['Water']},
        'basic_p': {'name': '超系基礎', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 90, 'types': ['Psychic']},
        'basic_ex': {'name': '測試寶可夢ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 220,
                     'types': ['Colorless'], 'rule_boxes': ['ex'],
                     'attacks': [{'name': '強襲', 'cost': [], 'damage': 100}]},
        'mega_darkrai': {'name': '超級達克萊伊ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 320,
                         'types': ['Darkness'], 'rule_boxes': ['ex', 'mega'],
                         'attacks': [{'name': '深淵爆發', 'cost': [], 'damage': 150}]},
        'munkidori': {'name': '願增猿', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 110, 'types': ['Psychic'],
                      'abilities': [{'name': '腎上腺腦力',
                                     'effect': '若這隻寶可夢身上附有【惡】能量卡，則在自己的回合時可使用1次。'
                                               '選擇最多3個自己的1隻場上寶可夢身上放置的傷害指示物，'
                                               '改放於對手的1隻場上寶可夢身上。'}]},
        'pecharunt_ex': {'name': '桃歹郎ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 190,
                         'types': ['Darkness'], 'rule_boxes': ['ex'],
                         'abilities': [{'name': '支配鎖鏈',
                                        'effect': '在自己的回合時可使用1次。選擇1隻自己的備戰區的【惡】寶可夢'
                                                  '（「桃歹郎【ex】」除外），與戰鬥寶可夢互換。然後，將新的戰鬥寶可夢【中毒】。'
                                                  '在這個回合，若已經使出了其他的「支配鎖鏈」，則這個特性無法使用。'}]},
        'fez_ex': {'name': '吉雉雞ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 210,
                   'types': ['Darkness'], 'rule_boxes': ['ex'],
                   'abilities': [{'name': '扭轉乾坤',
                                  'effect': '在上個對手的回合，若自己的寶可夢【昏厥】了，則在自己的回合時可使用1次。'
                                            '從自己的牌庫抽出3張卡。在這個回合，若已經使出了其他的「扭轉乾坤」，則這個特性無法使用。'}]},
        'mega_kanga': {'name': '超級袋獸ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 300,
                       'types': ['Colorless'], 'rule_boxes': ['ex', 'mega'],
                       'abilities': [{'name': '使者衝刺',
                                      'effect': '若這隻寶可夢在戰鬥場上，則在自己的回合時可使用1次。'
                                                '從自己的牌庫抽出2張卡。在使用了其他的「使者衝刺」的回合，這個特性無法使用。'}]},
        'mega_venu': {'name': '超級妙蛙花ex', 'supertype': 'pokemon', 'stage': 'Stage 2', 'hp': 380,
                      'types': ['Grass'], 'rule_boxes': ['ex', 'mega'],
                      'abilities': [{'name': '日光轉移',
                                     'effect': '在自己的回合時，可不限次數使用。選擇1個自己的場上寶可夢身上附加的【草】能量，'
                                               '改附於自己的其他寶可夢身上。'}]},
        'mew_ex': {'name': '夢幻ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 180,
                   'types': ['Psychic'], 'rule_boxes': ['ex'],
                   'abilities': [{'name': '重啟', 'effect': '在自己的回合時可使用1次。從牌庫抽卡，直到自己的手牌滿3張為止。'}]},
        'dusclops': {'name': '彷徨夜靈', 'supertype': 'pokemon', 'stage': 'Stage 1', 'hp': 90, 'types': ['Psychic'],
                     'abilities': [{'name': '咒詛炸彈',
                                    'effect': '在自己的回合時可使用1次，若使用，則將這隻寶可夢【昏厥】。'
                                              '在對手的1隻寶可夢身上放置5個傷害指示物。'}]},
        'dusknoir': {'name': '黑夜魔靈', 'supertype': 'pokemon', 'stage': 'Stage 2', 'hp': 160, 'types': ['Psychic'],
                     'abilities': [{'name': '咒詛炸彈',
                                    'effect': '在自己的回合時可使用1次，若使用，則將這隻寶可夢【昏厥】。'
                                              '在對手的1隻寶可夢身上放置13個傷害指示物。'}]},
        'fan_rotom': {'name': '旋轉洛托姆', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 70, 'types': ['Colorless'],
                      'abilities': [{'name': '風扇呼喚',
                                     'effect': '只有在自己的最初回合可使用1次。從自己的牌庫選擇最多3張HP為「100」以下的【無】寶可夢卡，'
                                               '在給對手看過後加入手牌。並且重洗牌庫。'
                                               '在這個回合，若已經使出了其他的「風扇呼喚」，則這個特性無法使用。'}]},
        'noctowl': {'name': '貓頭夜鷹', 'supertype': 'pokemon', 'stage': 'Stage 1', 'hp': 100, 'types': ['Colorless'],
                    'evolves_from_name': '咕咕',
                    'abilities': [{'name': '搜尋寶石', 'effect': '完成進化時若場上有太晶寶可夢可檢索2張訓練家'}]},
        'iron_crown': {'name': '鐵頭殼ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 220,
                       'types': ['Psychic'], 'rule_boxes': ['ex'], 'tags': ['future'],
                       'abilities': [{'name': '鈷藍指令', 'effect': '未來寶可夢（「鐵頭殼ex」除外）招式傷害+20'}],
                       'attacks': [{'name': '雙子射線', 'cost': [], 'damage': 50}]},
        'future_mon': {'name': '鐵臂膀ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 230,
                       'types': ['Lightning'], 'rule_boxes': ['ex'], 'tags': ['future'],
                       'attacks': [{'name': '電擊', 'cost': [], 'damage': 50}]},
        'gwynn': {'name': '沐淨', 'supertype': 'trainer', 'subtypes': ['Supporter'],
                  'effect_text': '從自己的手牌將最多2張寶可夢卡（「擁有規則的寶可夢」除外）丟棄，'
                                 '從牌庫抽出與其張數×3張相同數量的卡。'},
        'gwynn_unregistered': {
            'name': '未登錄同名濾牌師', 'supertype': 'trainer', 'subtypes': ['Supporter'],
            'effect_text': '從自己的手牌將最多2張寶可夢卡（「擁有規則的寶可夢」除外）丟棄，'
                           '從牌庫抽出與其張數×3張相同數量的卡。在自己的回合時，支援者卡只可使用1張。',
        },
        'fighting_gong': {'name': '戰鬥鑼', 'supertype': 'trainer', 'subtypes': ['Item'], 'effect_text': ''},
        'special_red': {'name': '特殊紅牌', 'supertype': 'trainer', 'subtypes': ['Item'], 'effect_text': ''},
        'gladion_final': {'name': '格拉吉歐的決戰', 'supertype': 'trainer', 'subtypes': ['Supporter'], 'effect_text': ''},
        'korrina_grit': {'name': '可爾妮的全力', 'supertype': 'trainer', 'subtypes': ['Supporter'], 'effect_text': ''},
        'wake_passion': {'name': '吉憲的熱血', 'supertype': 'trainer', 'subtypes': ['Supporter'], 'effect_text': ''},
        'dark_bell': {'name': '暗黑鈴', 'supertype': 'trainer', 'subtypes': ['Item'], 'effect_text': ''},
        'rice_ball': {'name': '美味飯糰', 'supertype': 'trainer', 'subtypes': ['Item'], 'effect_text': ''},
        'custom_vest': {'name': '訂製背心', 'supertype': 'trainer', 'subtypes': ['Pokémon Tool'], 'effect_text': ''},
        'mystery_garden': {'name': '神秘花園', 'supertype': 'trainer', 'subtypes': ['Stadium'], 'effect_text': ''},
        'jumbo_ice': {'name': '超大冰淇淋', 'supertype': 'trainer', 'subtypes': ['Item'], 'effect_text': ''},
    }


class AbilityLimitsAndM5Tests(unittest.TestCase):
    def setUp(self):
        self.cat = _build_catalog(_synth_specs())
        self.eng = BattleEngine(self.cat)
        self._seq = 0

    def _card(self, key: str, owner: str = 'p1') -> CardInstance:
        self._seq += 1
        return CardInstance(instance_id=f'{owner}:{key}:{self._seq}',
                            logical_card_key=key, printing_id=f'p:{key}', owner_id=owner)

    def _mon(self, key: str, owner: str = 'p1', turn_played: int = 1) -> PokemonInPlay:
        c = self._card(key, owner)
        return PokemonInPlay(instance_id=f'mon:{c.instance_id}', evolution_stack=[c], turn_played=turn_played)

    def _state(self, p1_active: str = 'basic_c', p2_active: str = 'basic_c', turn: int = 3) -> MatchState:
        p1 = PlayerState('p1', 'P1', active=self._mon(p1_active, 'p1'),
                         deck=[self._card('basic_c', 'p1') for _ in range(12)],
                         prizes=[self._card('basic_c', 'p1') for _ in range(6)])
        p2 = PlayerState('p2', 'P2', active=self._mon(p2_active, 'p2'),
                         deck=[self._card('basic_c', 'p2') for _ in range(12)],
                         prizes=[self._card('basic_c', 'p2') for _ in range(6)])
        return MatchState(match_id='t', seed=7, rng_state=7, phase=Phase.MAIN,
                          turn_number=turn, first_player='p1', active_player='p1',
                          players={'p1': p1, 'p2': p2})

    def _use_ability(self, state: MatchState, mon_id: str, ability_index: int = 0) -> MatchState:
        return self.eng.apply_command(state, state.active_player, {
            'type': 'USE_ABILITY', 'pokemon_id': mon_id, 'ability_index': ability_index,
        })

    def _reply(self, state: MatchState, values: list[str]) -> MatchState:
        prompt = state.pending_prompt
        self.assertIsNotNone(prompt)
        return self.eng.apply_command(state, prompt.player_id, {
            'type': 'RESPOND_PROMPT', 'prompt_id': prompt.prompt_id, 'selection': values,
        })

    # ------------------------------------------------------------------
    # 1. Ability usage limits: per-copy vs player-wide vs unlimited
    # ------------------------------------------------------------------
    def test_two_munkidori_can_each_use_adrena_brain_once_per_turn(self):
        s = self._state(p1_active='basic_ex', p2_active='basic_ex')
        m1 = self._mon('munkidori', 'p1')
        m2 = self._mon('munkidori', 'p1')
        m1.attached_energy.append(self._card('e_dark', 'p1'))
        m2.attached_energy.append(self._card('e_dark', 'p1'))
        s.current.bench.extend([m1, m2])
        s.current.active.damage_counters = 6

        # Both Munkidori are listed as legal USE_ABILITY targets and expose limit_scope='per_copy'
        view = self.eng.project_view(s, 'p1')
        self.assertEqual(view['players']['p1']['bench'][0]['card']['abilities'][0]['limit_scope'], 'per_copy')
        ab_actions = [a for a in view['legal_actions'] if a['type'] == 'USE_ABILITY']
        self.assertEqual({a['pokemon_id'] for a in ab_actions}, {m1.instance_id, m2.instance_id})

        # Use 1st Munkidori (move 3 counters)
        s = self._use_ability(s, m1.instance_id)
        s = self._reply(s, [s.current.active.instance_id])
        s = self._reply(s, ['3'])
        s = self._reply(s, [s.players['p2'].active.instance_id])
        self.assertEqual(s.current.active.damage_counters, 3)
        self.assertEqual(s.players['p2'].active.damage_counters, 3)

        # 2nd Munkidori MUST STILL BE USABLE on the SAME turn! 1st is blocked!
        ab_after_1 = [a for a in self.eng.get_legal_actions(s, 'p1') if a['type'] == 'USE_ABILITY']
        self.assertEqual([a['pokemon_id'] for a in ab_after_1], [m2.instance_id])

        # Use 2nd Munkidori (move remaining 3 counters)
        s = self._use_ability(s, m2.instance_id)
        s = self._reply(s, [s.current.active.instance_id])
        s = self._reply(s, ['3'])
        s = self._reply(s, [s.players['p2'].active.instance_id])
        self.assertEqual(s.current.active.damage_counters, 0)
        self.assertEqual(s.players['p2'].active.damage_counters, 6)

        # Neither Munkidori can be used a second time on the same turn
        s.current.active.damage_counters = 3
        self.assertEqual([a for a in self.eng.get_legal_actions(s, 'p1') if a['type'] == 'USE_ABILITY'], [])

    def test_pecharunt_ex_subjugating_chains_is_player_wide_and_filters_darkness_non_pecharunt(self):
        s = self._state(p1_active='basic_c', p2_active='basic_ex')
        p_ex1 = self._mon('pecharunt_ex', 'p1')
        p_ex2 = self._mon('pecharunt_ex', 'p1')
        dark_b1 = self._mon('basic_d', 'p1')
        dark_b2 = self._mon('basic_d', 'p1')
        other_b = self._mon('basic_c', 'p1')
        s.current.bench.extend([p_ex1, p_ex2, dark_b1, dark_b2, other_b])

        view = self.eng.project_view(s, 'p1')
        ab_meta = view['players']['p1']['bench'][0]['card']['abilities'][0]
        self.assertEqual(ab_meta['limit_scope'], 'player_wide')
        self.assertEqual(ab_meta['once_family'], 'dominate_chain')

        # Use 1st Pecharunt ex -> prompt must ONLY allow dark_b1/dark_b2 (NOT basic_c, NOT Pecharunt ex!)
        s = self._use_ability(s, p_ex1.instance_id)
        self.assertIsNotNone(s.pending_prompt)
        opts = [o['id'] for o in s.pending_prompt.options]
        self.assertEqual(set(opts), {dark_b1.instance_id, dark_b2.instance_id})

        s = self._reply(s, [dark_b1.instance_id])
        self.assertEqual(s.current.active.instance_id, dark_b1.instance_id)
        self.assertIn('Poisoned', s.current.active.special_conditions)

        # 2nd Pecharunt ex MUST be blocked on the same turn (player-wide once_family!)
        view2 = self.eng.project_view(s, 'p1')
        self.assertTrue(view2['once_family_used'].get('dominate_chain'))
        ab_left = [a for a in view2['legal_actions'] if a['type'] == 'USE_ABILITY']
        self.assertEqual(ab_left, [])

    def test_fezandipiti_ex_and_mega_kangaskhan_ex_are_player_wide(self):
        # 2 Fezandipiti ex: only 1st can use 扭轉乾坤 per turn
        s = self._state(p1_active='basic_c', p2_active='basic_c', turn=4)
        s.turn_flags['ko_by_turn'] = {'p1': 3}
        f1, f2 = self._mon('fez_ex', 'p1'), self._mon('fez_ex', 'p1')
        s.current.bench.extend([f1, f2])
        self.assertEqual(len([a for a in self.eng.get_legal_actions(s, 'p1') if a['type'] == 'USE_ABILITY']), 2)
        s = self._use_ability(s, f1.instance_id)
        self.assertEqual([a for a in self.eng.get_legal_actions(s, 'p1') if a['type'] == 'USE_ABILITY'], [])
        self.assertTrue(self.eng.project_view(s, 'p1')['once_family_used'].get('reversal'))

        # Mega Kangaskhan ex official TW name 使者衝刺 compiles & sets once_family='run_errand'
        s2 = self._state(p1_active='mega_kanga', p2_active='basic_c', turn=3)
        k2 = self._mon('mega_kanga', 'p1')
        s2.current.bench.append(k2)
        s2 = self._use_ability(s2, s2.current.active.instance_id)
        self.assertTrue(self.eng.project_view(s2, 'p1')['once_family_used'].get('run_errand'))
        # Even if swapped to 2nd Mega Kangaskhan ex on same turn, once_family blocks it
        s2.current.active, s2.current.bench[0] = s2.current.bench[0], s2.current.active
        self.assertEqual([a for a in self.eng.get_legal_actions(s2, 'p1') if a['type'] == 'USE_ABILITY'], [])

    def test_mega_venusaur_solar_transfer_is_unlimited(self):
        s = self._state(p1_active='mega_venu', p2_active='basic_c', turn=3)
        b = self._mon('basic_c', 'p1')
        e1 = self._card('e_grass', 'p1')
        s.current.active.attached_energy.append(e1)
        s.current.bench.append(b)

        view = self.eng.project_view(s, 'p1')
        self.assertEqual(view['players']['p1']['active']['card']['abilities'][0]['limit_scope'], 'unlimited')

        # Move energy once -> still usable a second time in the same turn!
        s = self._use_ability(s, s.current.active.instance_id)
        s = self._reply(s, [e1.instance_id])
        s = self._reply(s, [b.instance_id])
        self.assertEqual(len(b.attached_energy) if b in s.current.board else len(s.current.bench[0].attached_energy), 1)
        self.assertEqual(len([a for a in self.eng.get_legal_actions(s, 'p1') if a['type'] == 'USE_ABILITY']), 1)

    def test_dusclops_vs_dusknoir_cursed_blast_and_mew_ex_restart(self):
        r_clops = compile_rules('dusclops', self.cat.get_core('dusclops'), self.cat.get_locale('dusclops'))
        r_noir = compile_rules('dusknoir', self.cat.get_core('dusknoir'), self.cat.get_locale('dusknoir'))
        self.assertEqual(r_clops.abilities[0]['count'], 5)
        self.assertEqual(r_noir.abilities[0]['count'], 13)

        # Mew ex 重啟 is per-copy DRAW_UNTIL 3
        s = self._state(p1_active='basic_c', p2_active='basic_c', turn=3)
        m1, m2 = self._mon('mew_ex', 'p1'), self._mon('mew_ex', 'p1')
        s.current.bench.extend([m1, m2])
        s.current.hand = [self._card('e_psychic', 'p1')]
        s = self._use_ability(s, m1.instance_id)
        self.assertEqual(len(s.current.hand), 3)

    def test_fan_rotom_searches_stage1_noctowl_and_iron_crown_excludes_self(self):
        s = self._state(p1_active='fan_rotom', p2_active='basic_c', turn=1)
        owl = self._card('noctowl', 'p1')
        s.current.deck = [owl, self._card('basic_ex', 'p1')]
        s = self._use_ability(s, s.current.active.instance_id)
        self.assertIsNotNone(s.pending_prompt)
        self.assertEqual([o['id'] for o in s.pending_prompt.options], [owl.instance_id])

        # Iron Crown ex boosts Future Pokémon (+20) EXCEPT Iron Crown ex itself
        s2 = self._state(p1_active='iron_crown', p2_active='basic_c', turn=3)
        s2.current.bench.append(self._mon('future_mon', 'p1'))
        self.assertEqual(estimate_attack_damage(s2, self.cat, 'p1', 0)['estimated_damage'], 50)
        s2.current.active, s2.current.bench[0] = s2.current.bench[0], s2.current.active
        self.assertEqual(estimate_attack_damage(s2, self.cat, 'p1', 0)['estimated_damage'], 70)

    # ------------------------------------------------------------------
    # 2. M5 沐淨 (by name AND by raw TW template) — discard up to 2 plain Pokémon, draw 3×
    # ------------------------------------------------------------------
    def test_gwynn_m5_by_name_and_by_raw_tw_text_template(self):
        for key in ('gwynn', 'gwynn_unregistered'):
            rules = compile_rules(key, self.cat.get_core(key), self.cat.get_locale(key))
            self.assertEqual(rules.support.get('status'), 'full', f'{key} should be fully supported')
            self.assertEqual(rules.trainer['op'], 'DISCARD_DRAW')
            self.assertEqual(rules.trainer['filter'], 'plain_pokemon')
            self.assertEqual(rules.trainer['max_discard'], 2)
            self.assertEqual(rules.trainer['draw_per_discard'], 3)

        # Cannot play 沐淨 when hand only has ex Pokémon (擁有規則的寶可夢除外)
        s = self._state(turn=3)
        gw = self._card('gwynn', 'p1')
        s.current.hand = [gw, self._card('basic_ex', 'p1'), self._card('e_dark', 'p1')]
        self.assertFalse(any(a['type'] == 'PLAY_TRAINER' and a['card_id'] == gw.instance_id
                             for a in self.eng.get_legal_actions(s, 'p1')))

        # Discard 1 plain Pokémon -> draw 3
        p_mon1 = self._card('basic_c', 'p1')
        p_mon2 = self._card('basic_d', 'p1')
        s.current.hand.extend([p_mon1, p_mon2])
        self.assertTrue(any(a['type'] == 'PLAY_TRAINER' and a['card_id'] == gw.instance_id
                            for a in self.eng.get_legal_actions(s, 'p1')))
        s1 = self.eng.apply_command(s, 'p1', {'type': 'PLAY_TRAINER', 'card_id': gw.instance_id})
        self.assertIsNotNone(s1.pending_prompt)
        self.assertEqual(s1.pending_prompt.min_select, 1)
        self.assertEqual(s1.pending_prompt.max_select, 2)
        self.assertEqual({o['id'] for o in s1.pending_prompt.options}, {p_mon1.instance_id, p_mon2.instance_id})
        s1_done = self._reply(s1, [p_mon1.instance_id])
        # Started with 5 cards - 1 gwynn - 1 discarded + 3 drawn = 6
        self.assertEqual(len(s1_done.current.hand), 6)

        # Discard 2 plain Pokémon -> draw 6
        s2_done = self._reply(s1, [p_mon1.instance_id, p_mon2.instance_id])
        # Started with 5 cards - 1 gwynn - 2 discarded + 6 drawn = 8
        self.assertEqual(len(s2_done.current.hand), 8)

    # ------------------------------------------------------------------
    # 3. Official TW aliases, M5/M7 card effects, & TW compiler quote/clause fixes
    # ------------------------------------------------------------------
    def test_official_tw_aliases_and_fixed_effects(self):
        # Verify official TW aliases resolve cleanly
        for name in ('沐淨', '鏽蝕組手下', '玳蘿', '捷朵', '基利', 'AZ的平和', '霍米加的演奏',
                     '瑪琪艾兒', '塔拉剛', '琵魯', '鳴依的勉勵', '由紫', '戰鬥鑼', '力量蛋白飲',
                     '奇跡修正檔', '高溫燃燒器', '開洞之鏟', '能量撢子', '豐收漁網', '貴重手推車',
                     '完全體攪拌器', '祕密箱', '夜晚擔架', '可爾妮的全力', '吉憲的熱血', '記者'):
            self.assertIn(normalized(name), HIJ_TRAINERS, f'Trainer {name} missing')
        for name in ('豪邁炸彈', '訂製背心', '渾厚鱗片', '猛攻手鐲', '牽絆披帶', '霹霹果'):
            self.assertIn(normalized(name), HIJ_TOOLS, f'Tool {name} missing')
        for name in ('樂園度假地', '石之洞窟', '對戰圓形競技場', '昂主花葉蒂', '戰鬥體育場'):
            self.assertIn(normalized(name), HIJ_STADIUMS, f'Stadium {name} missing')
        for name in ('新衝天能量', '稜鏡能量', '增強【草】能量', '感應【超】能量', '暗影【惡】能量'):
            self.assertIn(normalized(name), _HIJ_ENERGY_BUILT, f'Energy {name} missing')
        for name in ('使者衝刺', '沸騰鬥志', '極低溫', '挑戰角擊', '動人香氣', '戰慄寒氣',
                     '紅利硬幣', '天空搬運', '影藏', '鑽石膜', '咒縛火焰', '重啟'):
            self.assertIn(normalized(name), HIJ_ABILITIES, f'Ability {name} missing')

        # 戰鬥鑼 searches 1 card (Basic Fighting OR Basic Fighting Energy)
        s = self._state(turn=3)
        gong = self._card('fighting_gong', 'p1')
        s.current.hand = [gong]
        bf, ef = self._card('basic_f', 'p1'), self._card('e_fight', 'p1')
        s.current.deck = [bf, ef, self._card('basic_c', 'p1')]
        s = self.eng.apply_command(s, 'p1', {'type': 'PLAY_TRAINER', 'card_id': gong.instance_id})
        self.assertEqual(s.pending_prompt.max_select, 1)
        self.assertEqual({o['id'] for o in s.pending_prompt.options}, {bf.instance_id, ef.instance_id})

        # 訂製背心: -60 on non-Mega ex from Mega ex, NOT on Mega ex itself
        s_v = self._state(p1_active='mega_darkrai', p2_active='basic_ex', turn=3)
        s_v.players['p2'].active.attached_tools.append(self._card('custom_vest', 'p2'))
        self.assertEqual(estimate_attack_damage(s_v, self.cat, 'p1', 0)['estimated_damage'], 90)
        s_v2 = self._state(p1_active='mega_darkrai', p2_active='mega_darkrai', turn=3)
        s_v2.players['p2'].active.attached_tools.append(self._card('custom_vest', 'p2'))
        self.assertEqual(estimate_attack_damage(s_v2, self.cat, 'p1', 0)['estimated_damage'], 150)

        # 可爾妮的全力: Mega ex deals +20 per prize opponent has taken
        s_k = self._state(p1_active='mega_darkrai', p2_active='basic_ex', turn=3)
        s_k.players['p2'].prizes_taken = 3
        k_card = self._card('korrina_grit', 'p1')
        s_k.current.hand = [k_card]
        s_k = self.eng.apply_command(s_k, 'p1', {'type': 'PLAY_TRAINER', 'card_id': k_card.instance_id})
        self.assertEqual(estimate_attack_damage(s_k, self.cat, 'p1', 0)['estimated_damage'], 210)

        # 格拉吉歐的決戰: only playable when it is the ONLY card in hand
        s_g = self._state(turn=3)
        gl = self._card('gladion_final', 'p1')
        s_g.current.hand = [gl, self._card('e_dark', 'p1')]
        self.assertFalse(any(a['type'] == 'PLAY_TRAINER' and a['card_id'] == gl.instance_id
                             for a in self.eng.get_legal_actions(s_g, 'p1')))
        s_g.current.hand = [gl]
        self.assertTrue(any(a['type'] == 'PLAY_TRAINER' and a['card_id'] == gl.instance_id
                            for a in self.eng.get_legal_actions(s_g, 'p1')))

        # 暗黑鈴: Confuses non-Darkness active, skips Darkness active
        s_b = self._state(p1_active='basic_d', p2_active='basic_c', turn=3)
        bell = self._card('dark_bell', 'p1')
        s_b.current.hand = [bell]
        s_b = self.eng.apply_command(s_b, 'p1', {'type': 'PLAY_TRAINER', 'card_id': bell.instance_id})
        self.assertNotIn('Confused', s_b.players['p1'].active.special_conditions)
        self.assertIn('Confused', s_b.players['p2'].active.special_conditions)

        # 美味飯糰: heals 30 + 30 × copies already in discard
        s_r = self._state(p1_active='basic_ex', turn=3)
        s_r.current.active.damage_counters = 10
        s_r.current.discard = [self._card('rice_ball', 'p1'), self._card('rice_ball', 'p1')]
        rb = self._card('rice_ball', 'p1')
        s_r.current.hand = [rb]
        s_r = self.eng.apply_command(s_r, 'p1', {'type': 'PLAY_TRAINER', 'card_id': rb.instance_id})
        # Heals 30 + 60 = 90 (9 counters) -> 1 counter remaining
        self.assertEqual(s_r.current.active.damage_counters, 1)

        # 特殊紅牌: playable only when opp has <= 3 prizes
        s_sr = self._state(turn=3)
        sr = self._card('special_red', 'p1')
        s_sr.current.hand = [sr]
        s_sr.players['p2'].hand = [self._card('basic_c', 'p2') for _ in range(5)]
        self.assertFalse(any(a['type'] == 'PLAY_TRAINER' and a['card_id'] == sr.instance_id
                             for a in self.eng.get_legal_actions(s_sr, 'p1')))
        s_sr.players['p2'].prizes = s_sr.players['p2'].prizes[:3]
        self.assertTrue(any(a['type'] == 'PLAY_TRAINER' and a['card_id'] == sr.instance_id
                            for a in self.eng.get_legal_actions(s_sr, 'p1')))

    def test_tw_template_compiler_fixes_quotes_and_mega_era_once_family(self):
        # Tool text with fullwidth 「」 & commas compiles with zero unsupported clauses
        active_step, passives, unsup = compile_trainer_text(
            'tool-test-belt', {'name': '測試腰帶', 'subtype': 'Pokémon Tool'},
            {'name': '測試腰帶',
             'effect_text': '附有這張卡的寶可夢使用的招式，對對手的戰鬥場的「寶可夢【ex】」造成的傷害「+50」點。'
                            '寶可夢道具卡，附於自己的寶可夢使用。1隻寶可夢只可附上1張寶可夢道具卡，並且保持附加狀態。'},
            'Pokémon Tool')
        self.assertEqual(unsup, [])
        self.assertEqual(active_step, {})
        self.assertEqual(len(passives), 1)
        self.assertEqual(passives[0]['op'], 'DAMAGE_BOOST')
        self.assertEqual(passives[0]['amount'], 50)

        # Multi-sentence Mega-era TW ability text detects player-wide once_family
        ab_step, ab_unsup = compile_ability_text(
            'poke-mega-test', {'name': '測試怪'}, 0, '星光指引',
            '在自己的回合時可使用1次。從自己的牌庫抽出2張卡。在使用了其他的「星光指引」的回合，這個特性無法使用。')
        self.assertEqual(ab_unsup, [])
        self.assertEqual(ab_step['op'], 'DRAW')
        self.assertEqual(ab_step['count'], 2)
        self.assertTrue(ab_step.get('once_family'))


if __name__ == '__main__':
    unittest.main()
