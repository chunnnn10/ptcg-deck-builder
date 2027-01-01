"""End-to-end H/I/J integration tests: pure TW card definitions -> facts + rules_hij -> BattleEngine."""
from __future__ import annotations

import itertools
import unittest

from backend.battle_engine import (
    BattleEngine, CardCatalog, CardInstance, MatchState, Phase, PlayerState,
    PokemonInPlay, project_view,
)

P1, P2 = 'P1', 'P2'


def _build_real_tw_hij_catalog() -> CardCatalog:
    """Cards defined ONLY with official TW names/subtypes/texts (ZERO manual actionRuleFacts!)."""
    cat = CardCatalog.from_dicts({}, {}, {})
    cat.add_supplemental_cards({
        'e_fire': {'name': '基本火能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Fire']},
        'e_psychic': {'name': '基本超能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Psychic']},
        'e_dark': {'name': '基本惡能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Darkness']},

        # User's real screenshot deck cards
        'poke_pad': {
            'name': '寶可平板', 'supertype': 'trainer', 'subtype': 'Item',
            'effect': '從自己的牌庫選擇1張寶可夢卡（「擁有規則的寶可夢」除外），在給對手看過後加入手牌。並且重洗牌庫。',
        },
        'meowth_ex': {
            'name': '喵喵ex', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 170,
            'retreat_cost': 1, 'types': ['Colorless'], 'rule_boxes': ['ex'],
            'abilities': [{
                'name': '殺手鐧捕捉',
                'effect': '在自己的回合，從手牌將這張卡放置於備戰區時，可使用1次。從自己的牌庫選擇1張支援者卡，在給對手看過後加入手牌。並且重洗牌庫。在這個回合，若已經使出了名稱中有「殺手鐧」的特性，則這個特性無法使用。',
            }],
            'attacks': [{
                'name': '夾尾巴逃跑', 'cost': ['C', 'C', 'C'], 'damage': 60,
                'effect': '將這隻寶可夢與附加的卡，全部放回手牌。',
            }],
        },
        'munkidori': {
            'name': '願增猿', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 110,
            'retreat_cost': 1, 'types': ['Psychic'],
            'abilities': [{
                'name': '腎上腺腦力',
                'effect': '若這隻寶可夢身上附有【惡】能量，則在自己的回合時可使用1次。選擇最多3個自己的場上寶可夢身上放置的傷害指示物，改放於對手的場上寶可夢身上。',
            }],
            'attacks': [{'name': '精神歪曲', 'cost': ['P', 'C'], 'damage': 60}],
        },
        'budew': {
            'name': '含羞苞', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 30,
            'retreat_cost': 0, 'types': ['Grass'],
            'attacks': [{
                'name': '瘙癢花粉', 'cost': [], 'damage': 10,
                'effect': '在下個對手的回合，對手無法從手牌使出物品卡。',
            }],
        },
        'shaymin': {
            'name': '謝米', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 80,
            'retreat_cost': 1, 'types': ['Grass'],
            'abilities': [{
                'name': '花之帷幕',
                'effect': '只要這隻寶可夢在場上，自己的所有備戰寶可夢（「擁有規則的寶可夢」除外）不會受到對手的招式的傷害。',
            }],
            'attacks': [{'name': '踢飛', 'cost': ['C', 'C'], 'damage': 30}],
        },
        'dusknoir': {
            'name': '黑夜魔靈', 'supertype': 'pokemon', 'stage': 'Stage 2', 'evolves_from': '彷徨夜靈',
            'hp': 160, 'retreat_cost': 3, 'types': ['Psychic'],
            'abilities': [{
                'name': '咒詛炸彈',
                'effect': '在自己的回合時可使用1次，若使用，則將這隻寶可夢【昏厥】。在對手的1隻寶可夢身上放置13個傷害指示物。',
            }],
            'attacks': [{'name': '暗影束縛', 'cost': ['P', 'P', 'C'], 'damage': 150}],
        },
        'torchic': {
            'name': '火稚雞', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 70,
            'retreat_cost': 1, 'types': ['Fire'],
            'attacks': [{'name': '烈焰', 'cost': ['R'], 'damage': 10}],
        },
        'drakloak': {
            'name': '多龍奇', 'supertype': 'pokemon', 'stage': 'Stage 1', 'evolves_from': '多龍梅西亞',
            'hp': 90, 'retreat_cost': 1, 'types': ['Dragon'],
            'abilities': [{'name': '偵查指令', 'effect': '在自己的回合時可使用1次。查看自己的牌庫上方2張卡，選擇其中1張加入手牌。將剩餘卡放回牌庫下方。'}],
            'attacks': [{'name': '龍之頭擊', 'cost': ['R', 'P'], 'damage': 70}],
        },
        'dragapult_ex': {
            'name': '多龍巴魯托ex', 'supertype': 'pokemon', 'stage': 'Stage 2', 'evolves_from': '多龍奇',
            'hp': 320, 'retreat_cost': 1, 'types': ['Dragon'], 'rule_boxes': ['ex', 'tera'],
            'attacks': [{
                'name': '幻影奇襲', 'cost': ['R', 'P'], 'damage': 200,
                'effect': '將6個傷害指示物以任意方式放置於對手的備戰寶可夢身上。',
            }],
        },
        'mega_charizard_ex': {
            'name': '超級噴火龍ex', 'supertype': 'pokemon', 'stage': 'Stage 2', 'evolves_from': '火恐龍',
            'hp': 360, 'retreat_cost': 2, 'types': ['Fire'], 'rule_boxes': ['mega', 'ex'],
            'attacks': [{'name': '熾焰爆破', 'cost': ['R', 'R'], 'damage': 200}],
        },
        'bench_sniper': {
            'name': '水箭狙擊手', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 120,
            'retreat_cost': 1, 'types': ['Water'],
            'attacks': [{
                'name': '雙點狙擊', 'cost': ['C'], 'damage': 20,
                'effect': '對手的1隻備戰寶可夢也受到40點傷害。',
            }],
        },
        'crispin': {
            'name': '赤松', 'supertype': 'trainer', 'subtype': 'Supporter',
            'effect': '從自己的牌庫選擇最多2張各不同屬性的基本能量卡，在給對手看過後，將其中1張加入手牌，其餘附於自己的寶可夢身上。並且重洗牌庫。',
        },
        'hero_cape': {
            'name': '英雄斗篷', 'supertype': 'trainer', 'subtype': 'Pokémon Tool',
            'effect': '附有這張卡的寶可夢的最大HP「+100」。',
        },
        'jamming_tower': {
            'name': '阻礙之塔', 'supertype': 'trainer', 'subtype': 'Stadium',
            'effect': '雙方場上的寶可夢身上附加的所有「寶可夢道具」的效果全部消除。',
        },
        'area_zero': {
            'name': '零之大空洞', 'supertype': 'trainer', 'subtype': 'Stadium',
            'effect': '只要雙方場上有「太晶」寶可夢，雙方可放置於備戰區的寶可夢的數量變為8隻。',
        },
        'fictional_j_item': {
            'name': '未來測試球J', 'supertype': 'trainer', 'subtype': 'Item',
            'effect': '從自己的牌庫選擇1張寶可夢卡（「擁有規則的寶可夢」除外），在給對手看過後加入手牌。並且重洗牌庫。',
        },
        'unimpl_item': {
            'name': '未知神秘裝置', 'supertype': 'trainer', 'subtype': 'Item',
            'effect': '將場上所有卡牌順時針旋轉90度並交換玩家座位。',
        },
    })
    return cat


class HIJFullIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.cat = _build_real_tw_hij_catalog()
        self.engine = BattleEngine(self.cat)
        self._serial = itertools.count(1)

    def _inst(self, key: str, owner: str = P1) -> CardInstance:
        return CardInstance(f'i{next(self._serial)}', key, f'demo:{key}', owner)

    def _mon(self, key: str, owner: str = P1, *, energy: list[str] | None = None,
             tools: list[str] | None = None, damage_counters: int = 0) -> PokemonInPlay:
        top = self._inst(key, owner)
        return PokemonInPlay(
            instance_id=top.instance_id,
            evolution_stack=[top],
            attached_energy=[self._inst(e, owner) for e in (energy or [])],
            attached_tools=[self._inst(t, owner) for t in (tools or [])],
            damage_counters=damage_counters,
            turn_played=1,
        )

    def _state(self, p1: PlayerState, p2: PlayerState, *, turn: int = 3, active: str = P1) -> MatchState:
        return MatchState(
            match_id='hij-int', seed=42, rng_state=42, turn_number=turn,
            active_player=active, first_player=P1, phase=Phase.MAIN,
            players={P1: p1, P2: p2},
        )

    def test_poke_pad_compiles_via_rules_hij_and_filters_non_rule_box_pokemon(self):
        pad = self._inst('poke_pad', P1)
        torchic = self._inst('torchic', P1)
        drakloak = self._inst('drakloak', P1)
        meowth = self._inst('meowth_ex', P1)
        dragapult = self._inst('dragapult_ex', P1)
        p1 = PlayerState(P1, '玩家 1', active=self._mon('torchic', P1), hand=[pad],
                         deck=[torchic, drakloak, meowth, dragapult],
                         prizes=[self._inst('e_fire', P1) for _ in range(6)])
        p2 = PlayerState(P2, '電腦 2', active=self._mon('torchic', P2),
                         deck=[self._inst('e_fire', P2) for _ in range(10)],
                         prizes=[self._inst('e_fire', P2) for _ in range(6)])
        s = self._state(p1, p2)

        # Card view reports full support
        view = project_view(s, self.cat, P1)
        self.assertEqual(view['players'][P1]['hand'][0]['support_status'], 'full')
        self.assertTrue(view['players'][P1]['hand'][0]['effect_supported'])

        # Play Poké Pad -> only non-rule-box Pokémon (torchic, drakloak) offered; ex excluded
        s = self.engine.apply_command(s, P1, {'type': 'PLAY_TRAINER', 'card_id': pad.instance_id})
        self.assertIsNotNone(s.pending_prompt)
        opt_ids = {o['id'] for o in s.pending_prompt.options}
        self.assertEqual(opt_ids, {torchic.instance_id, drakloak.instance_id})
        self.assertNotIn(meowth.instance_id, opt_ids)
        self.assertNotIn(dragapult.instance_id, opt_ids)

        # Pick Drakloak -> enters hand
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id,
            'selection': [drakloak.instance_id],
        })
        self.assertIn(drakloak.instance_id, {c.instance_id for c in s.players[P1].hand})

    def test_meowth_ex_bench_trigger_once_family_and_run_away_attack(self):
        m1 = self._inst('meowth_ex', P1)
        m2 = self._inst('meowth_ex', P1)
        crispin = self._inst('crispin', P1)
        p1 = PlayerState(P1, '玩家 1', active=self._mon('torchic', P1), hand=[m1, m2],
                         deck=[crispin, self._inst('e_fire', P1)],
                         prizes=[self._inst('e_fire', P1) for _ in range(6)])
        p2 = PlayerState(P2, '電腦 2', active=self._mon('torchic', P2),
                         bench=[self._mon('torchic', P2)],
                         deck=[self._inst('e_fire', P2) for _ in range(10)],
                         prizes=[self._inst('e_fire', P2) for _ in range(6)])
        s = self._state(p1, p2)

        # 1. Play first Meowth ex -> optional bench trigger prompt for 殺手鐧捕捉
        s = self.engine.apply_command(s, P1, {'type': 'PLAY_BASIC', 'card_id': m1.instance_id})
        self.assertIsNotNone(s.pending_prompt)
        self.assertIn('殺手鐧捕捉', s.pending_prompt.title_zh)
        # Accept -> searches Supporter (Crispin)
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': ['yes'],
        })
        self.assertIsNotNone(s.pending_prompt)
        self.assertEqual([o['id'] for o in s.pending_prompt.options], [crispin.instance_id])
        s = self.engine.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id,
            'selection': [crispin.instance_id],
        })
        self.assertIn(crispin.instance_id, {c.instance_id for c in s.players[P1].hand})

        # 2. Play second Meowth ex same turn -> blocked by once_family='okunote' (no prompt!)
        s = self.engine.apply_command(s, P1, {'type': 'PLAY_BASIC', 'card_id': m2.instance_id})
        self.assertIsNone(s.pending_prompt)

        # 3. Attack with Meowth ex 夾尾巴逃跑 -> 60 dmg + returns Meowth ex + energy + tool to hand!
        active_meowth = self._mon('meowth_ex', P1, energy=['e_fire', 'e_fire', 'e_fire'], tools=['hero_cape'])
        p1_atk = PlayerState(P1, '玩家 1', active=active_meowth, bench=[self._mon('torchic', P1)],
                             deck=[self._inst('e_fire', P1) for _ in range(5)],
                             prizes=[self._inst('e_fire', P1) for _ in range(6)])
        p2_def = PlayerState(P2, '電腦 2', active=self._mon('munkidori', P2),
                             deck=[self._inst('e_fire', P2) for _ in range(5)],
                             prizes=[self._inst('e_fire', P2) for _ in range(6)])
        s2 = self._state(p1_atk, p2_def)
        s2 = self.engine.apply_command(s2, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 0})
        self.assertEqual(s2.players[P2].active.total_damage, 60)
        # Meowth + 3 energies + 1 tool = 5 cards returned to hand!
        self.assertEqual(len(s2.players[P1].hand), 5)
        self.assertIsNotNone(s2.pending_prompt)  # promote new active from bench

    def test_munkidori_budew_dusknoir_shaymin_and_mega_3_prizes(self):
        # 1. Munkidori Adrena-Brain moves 3 counters from own damaged mon to opp
        munki = self._mon('munkidori', P1, energy=['e_dark'])
        hurt = self._mon('torchic', P1, damage_counters=4)
        opp_active = self._mon('munkidori', P2)
        p1 = PlayerState(P1, '玩家 1', active=hurt, bench=[munki],
                         deck=[self._inst('e_fire', P1) for _ in range(5)],
                         prizes=[self._inst('e_fire', P1) for _ in range(6)])
        p2 = PlayerState(P2, '電腦 2', active=opp_active,
                         deck=[self._inst('e_fire', P2) for _ in range(5)],
                         prizes=[self._inst('e_fire', P2) for _ in range(6)])
        s = self._state(p1, p2)
        legal = self.engine.get_legal_actions(s, P1)
        use_munki = {'type': 'USE_ABILITY', 'pokemon_id': munki.instance_id, 'ability_index': 0}
        self.assertIn(use_munki, legal)

        # 2. Budew 瘙癢花粉 locks P2 Items next turn and exposes view['locks']['item']
        budew = self._mon('budew', P1)
        p2_pad = self._inst('poke_pad', P2)
        p1b = PlayerState(P1, '玩家 1', active=budew, deck=[self._inst('e_fire', P1) for _ in range(5)],
                          prizes=[self._inst('e_fire', P1) for _ in range(6)])
        p2b = PlayerState(P2, '電腦 2', active=self._mon('munkidori', P2), hand=[p2_pad],
                          deck=[self._inst('torchic', P2) for _ in range(5)],
                          prizes=[self._inst('e_fire', P2) for _ in range(6)])
        sb = self._state(p1b, p2b)
        sb = self.engine.apply_command(sb, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 0})
        self.assertEqual(sb.active_player, P2)
        view_p2 = project_view(sb, self.cat, P2)
        self.assertTrue(view_p2['locks']['item']['active'])
        p2_legal = self.engine.get_legal_actions(sb, P2)
        self.assertNotIn({'type': 'PLAY_TRAINER', 'card_id': p2_pad.instance_id}, p2_legal)

        # 3. Dusknoir 咒詛炸彈 places 13 counters then KOs self (awards 1 prize to P2)
        dusk = self._mon('dusknoir', P1)
        opp_mega = self._mon('mega_charizard_ex', P2)
        p1d = PlayerState(P1, '玩家 1', active=self._mon('torchic', P1), bench=[dusk],
                          deck=[self._inst('e_fire', P1) for _ in range(5)],
                          prizes=[self._inst('e_fire', P1) for _ in range(6)])
        p2d = PlayerState(P2, '電腦 2', active=opp_mega,
                          deck=[self._inst('e_fire', P2) for _ in range(5)],
                          prizes=[self._inst('e_fire', P2) for _ in range(6)])
        sd = self._state(p1d, p2d)
        sd = self.engine.apply_command(sd, P1, {'type': 'USE_ABILITY', 'pokemon_id': dusk.instance_id, 'ability_index': 0})
        self.assertIsNotNone(sd.pending_prompt)
        sd = self.engine.apply_command(sd, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': sd.pending_prompt.prompt_id,
            'selection': [opp_mega.instance_id],
        })
        self.assertEqual(sd.players[P2].active.damage_counters, 13)
        self.assertEqual(len(sd.players[P1].bench), 0)  # Dusknoir KO'd itself
        self.assertEqual(sd.players[P2].prizes_taken, 1)

        # 4. Mega ex card_view exposes mega=True & prize_value=3
        view_mega = project_view(sd, self.cat, P2)
        self.assertTrue(view_mega['players'][P2]['active']['card']['mega'])
        self.assertEqual(view_mega['players'][P2]['active']['card']['prize_value'], 3)

        # 5. Shaymin 花之帷幕 protects non-rule-box bench (torchic), not ex bench (meowth_ex)
        sniper = self._mon('bench_sniper', P1, energy=['e_fire'])
        b_plain = self._mon('torchic', P2)
        b_ex = self._mon('meowth_ex', P2)
        b_shaymin = self._mon('shaymin', P2)
        p1s = PlayerState(P1, '玩家 1', active=sniper, deck=[self._inst('e_fire', P1) for _ in range(5)],
                          prizes=[self._inst('e_fire', P1) for _ in range(6)])
        p2s = PlayerState(P2, '電腦 2', active=self._mon('munkidori', P2),
                          bench=[b_plain, b_ex, b_shaymin],
                          deck=[self._inst('e_fire', P2) for _ in range(5)],
                          prizes=[self._inst('e_fire', P2) for _ in range(6)])
        ss = self._state(p1s, p2s)
        ss_plain = self.engine.apply_command(ss, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 0})
        ss_plain = self.engine.apply_command(ss_plain, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': ss_plain.pending_prompt.prompt_id,
            'selection': [b_plain.instance_id],
        })
        self.assertEqual(ss_plain.players[P2].pokemon(b_plain.instance_id).total_damage, 0)

        ss_ex = self.engine.apply_command(ss, P1, {'type': 'DECLARE_ATTACK', 'attack_index': 0})
        ss_ex = self.engine.apply_command(ss_ex, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': ss_ex.pending_prompt.prompt_id,
            'selection': [b_ex.instance_id],
        })
        self.assertEqual(ss_ex.players[P2].pokemon(b_ex.instance_id).total_damage, 40)

    def test_fictional_tw_template_and_unimplemented_support_transparency(self):
        fic = self._inst('fictional_j_item', P1)
        unimpl = self._inst('unimpl_item', P1)
        p1 = PlayerState(P1, '玩家 1', active=self._mon('torchic', P1), hand=[fic, unimpl],
                         deck=[self._inst('drakloak', P1), self._inst('meowth_ex', P1)],
                         prizes=[self._inst('e_fire', P1) for _ in range(6)])
        p2 = PlayerState(P2, '電腦 2', active=self._mon('torchic', P2),
                         deck=[self._inst('e_fire', P2) for _ in range(5)],
                         prizes=[self._inst('e_fire', P2) for _ in range(6)])
        s = self._state(p1, p2)
        view = project_view(s, self.cat, P1)
        hand_by_id = {c['instance_id']: c for c in view['players'][P1]['hand']}

        # Fictional unseen card compiled purely via TW template!
        self.assertTrue(hand_by_id[fic.instance_id]['effect_supported'])
        self.assertEqual(hand_by_id[fic.instance_id]['support_status'], 'full')
        # Unrecognized weird card clearly flagged as unimplemented & not playable!
        self.assertFalse(hand_by_id[unimpl.instance_id]['effect_supported'])
        self.assertEqual(hand_by_id[unimpl.instance_id]['support_status'], 'unimplemented')
        self.assertTrue(hand_by_id[unimpl.instance_id]['unsupported_clauses'])
        legal = self.engine.get_legal_actions(s, P1)
        self.assertIn({'type': 'PLAY_TRAINER', 'card_id': fic.instance_id}, legal)
        self.assertNotIn({'type': 'PLAY_TRAINER', 'card_id': unimpl.instance_id}, legal)
