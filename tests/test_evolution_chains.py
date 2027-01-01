"""Regression tests for evolution chain backfill, Trainer isolation, Rare Candy, export, and crawler."""
from __future__ import annotations

from copy import deepcopy
import itertools
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from backend.battle_engine import (
    BattleEngine, CardCatalog, CardInstance, MatchState, Phase, PlayerState,
    PokemonInPlay, PromptType as Q,
)
from backend.battle_engine.effects import can_evolve
from backend.battle_engine.evolution_chains import (
    backfill_catalog_evolutions, build_catalog_parent_index, normalize_card_name,
    parse_pokemon_name, resolve_basic_for_stage2, resolve_evolves_from,
)
from backend.services.card_identity.battle_export import (
    export_contract_from_cards, export_contract_from_real_cards_json,
)

ROOT = Path(__file__).resolve().parents[1]
REAL_CARDS = ROOT / 'backend/eval/fixtures/real_cards.json'
P1, P2 = 'P1', 'P2'


class EvolutionChainUnitTests(unittest.TestCase):
    def test_pure_stdlib_isolated_import(self):
        subprocess.run(
            [sys.executable, '-E', '-S', '-c',
             "import sys; sys.path.insert(0, 'backend'); "
             "import battle_engine.evolution_chains, battle_engine.catalog, battle_engine.effects"],
            cwd=ROOT, check=True,
        )

    def test_parse_pokemon_name_prefixes_mega_regional_and_suffixes(self):
        cases = [
            ('<瑪俐的>詐唬魔', ('瑪俐的', False, '', '詐唬魔')),
            ('＜瑪俐的＞長毛巨魔ex', ('瑪俐的', False, '', '長毛巨魔')),
            ('【火箭隊的】叉字蝠ex', ('火箭隊的', False, '', '叉字蝠')),
            ('瑪俐的頭巾混混', ('瑪俐的', False, '', '頭巾混混')),
            ('N的索羅亞克ex', ('N的', False, '', '索羅亞克')),
            ('Ｎ的索羅亞克ex', ('N的', False, '', '索羅亞克')),
            ("Marnie's Grimmsnarl ex", ("Marnie's", False, '', 'Grimmsnarl')),
            ("Team Rocket's Crobat ex", ("Team Rocket's", False, '', 'Crobat')),
            ("N's Zoroark ex", ("N's", False, '', 'Zoroark')),
            ('マリィのギモー', ('マリィの', False, '', 'ギモー')),
            ('超級噴火龍Xex', ('', True, '', '噴火龍')),
            ('超級噴火龍Yex', ('', True, '', '噴火龍')),
            ('超級烈咬陸鯊Zex', ('', True, '', '烈咬陸鯊')),
            ('超級路卡利歐Zex', ('', True, '', '路卡利歐')),
            ('超級沙奈朵ex', ('', True, '', '沙奈朵')),
            ('M沙奈朵EX', ('', True, '', '沙奈朵')),
            ('Mega Charizard X ex', ('', True, '', 'Charizard')),
            ('Mega Lucario Z ex', ('', True, '', 'Lucario')),
            ('阿羅拉 椰蛋樹ex', ('', False, '阿羅拉', '椰蛋樹')),
            ('伽勒爾 堵攔熊', ('', False, '伽勒爾', '堵攔熊')),
            ('帕底亞 土王ex', ('', False, '帕底亞', '土王')),
            ('洗翠 索羅亞克', ('', False, '洗翠', '索羅亞克')),
            ('Alolan Exeggutor ex', ('', False, 'Alolan', 'Exeggutor')),
            ('Paldean Clodsire ex', ('', False, 'Paldean', 'Clodsire')),
            # Must NOT strip trailing 'Z' from Porygon-Z or 'ex' from Toxapex/Calyrex
            ('火箭隊的多邊獸Z', ('火箭隊的', False, '', '多邊獸Z')),
            ("Team Rocket's Porygon-Z", ("Team Rocket's", False, '', 'Porygon-Z')),
            ('Toxapex', ('', False, '', 'Toxapex')),
            ('Toxapex ex', ('', False, '', 'Toxapex')),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(tuple(parse_pokemon_name(raw)), expected)

    def test_trainer_mega_and_regional_resolution(self):
        stage1_cases = [
            ('<瑪俐的>詐唬魔', '瑪俐的搗蛋小妖'),
            ('<瑪俐的>酷豹', '瑪俐的扒手貓'),
            ('<瑪俐的>頭巾混混', '瑪俐的滑滑小子'),
            ('<小霞的>寶石海星', '小霞的海星星'),
            ('<小霞的>暴鯉龍', '小霞的鯉魚王'),
            ('<青木的>土龍節節ex', '青木的土龍弟弟'),
            ('<奇樹的>電肚蛙ex', '奇樹的光蚪仔'),
            ('N的索羅亞克ex', 'N的索羅亞'),
            ('超級路卡利歐ex', '利歐路'),
            ('超級路卡利歐Zex', '利歐路'),
            ('超級雪妖女ex', '雪童子'),
            ('阿羅拉 椰蛋樹ex', '蛋蛋'),
            ('帕底亞 土王ex', '帕底亞 烏波'),
            ('伽勒爾 直衝熊', '伽勒爾 蛇紋熊'),
            ('洗翠 索羅亞克', '洗翠 索羅亞'),
            ("Marnie's Morgrem", "Marnie's Impidimp"),
            ("Misty's Gyarados", "Misty's Magikarp"),
            ("Larry's Dudunsparce ex", "Larry's Dunsparce"),
            ('Alolan Exeggutor ex', 'Exeggcute'),
            ('Paldean Clodsire ex', 'Paldean Wooper'),
        ]
        for name, expected in stage1_cases:
            with self.subTest(stage1=name):
                self.assertEqual(resolve_evolves_from(name, 'Stage 1'), expected)

        stage2_cases = [
            ('<瑪俐的>長毛巨魔ex', '瑪俐的詐唬魔', '瑪俐的搗蛋小妖'),
            ('竹蘭的烈咬陸鯊ex', '竹蘭的尖牙陸鯊', '竹蘭的圓陸鯊'),
            ('阿響的火爆獸', '阿響的火岩鼠', '阿響的火球鼠'),
            ('火箭隊的叉字蝠ex', '火箭隊的大嘴蝠', '火箭隊的超音蝠'),
            ('大吾的巨金怪ex', '大吾的金屬怪', '大吾的鐵啞鈴'),
            ('超級噴火龍Xex', '火恐龍', '小火龍'),
            ('超級噴火龍Yex', '火恐龍', '小火龍'),
            ('超級沙奈朵ex', '奇魯莉安', '拉魯拉絲'),
            ('超級耿鬼ex', '鬼斯通', '鬼斯'),
            ('伽勒爾 堵攔熊', '伽勒爾 直衝熊', '伽勒爾 蛇紋熊'),
            ('阿羅拉 隆隆岩', '阿羅拉 隆隆石', '阿羅拉 小拳石'),
            ('洗翠 黏美龍', '洗翠 黏美兒', '黏黏寶'),
            ("Marnie's Grimmsnarl ex", "Marnie's Morgrem", "Marnie's Impidimp"),
            ('Mega Charizard X ex', 'Charmeleon', 'Charmander'),
        ]
        for name, want_s1, want_basic in stage2_cases:
            with self.subTest(stage2=name):
                s1 = resolve_evolves_from(name, 'Stage 2')
                self.assertEqual(s1, want_s1)
                self.assertEqual(resolve_basic_for_stage2(name, s1), want_basic)
                self.assertEqual(resolve_basic_for_stage2(name, ''), want_basic)

    def test_basic_and_mega_basic_never_resolve(self):
        for name in ('超級袋獸ex', '超級拉帝亞斯ex', '超級阿勃梭魯ex', '超級花葉蒂ex',
                     'Mega Kangaskhan ex', 'Mega Latias ex', 'Mega Floette ex', '<瑪俐的>搗蛋小妖'):
            self.assertEqual(resolve_evolves_from(name, 'Basic'), '')
            self.assertEqual(resolve_evolves_from(name, '基礎'), '')

    def test_tier1_dynamic_catalog_inference_and_non_overwrite(self):
        core = {
            'reg_s1': {'supertype': 'pokemon', 'stage': 'Stage 1', 'evolves_from_name': '虛構小怪'},
            'tr_s1': {'supertype': 'pokemon', 'stage': 'Stage 1', 'evolves_from_name': ''},
            'custom_keep': {'supertype': 'pokemon', 'stage': 'Stage 1', 'evolves_from_name': '已指定前階'},
        }
        locale = {
            'reg_s1': {'name': '虛構中怪'},
            'tr_s1': {'name': '<瑪俐的>虛構中怪ex'},
            'custom_keep': {'name': '詐唬魔'},
        }
        idx = build_catalog_parent_index(core, locale)
        self.assertEqual(resolve_evolves_from('<瑪俐的>虛構中怪ex', 'Stage 1', idx), '瑪俐的虛構小怪')
        updated = backfill_catalog_evolutions(core, locale, populate_basic_name=True)
        self.assertEqual(updated, 1)
        self.assertEqual(core['tr_s1']['evolves_from_name'], '瑪俐的虛構小怪')
        # Existing non-empty evolves_from_name must NEVER be overwritten.
        self.assertEqual(core['custom_keep']['evolves_from_name'], '已指定前階')

    def test_full_width_angle_brackets_normalize_equivalently(self):
        self.assertEqual(normalize_card_name('<瑪俐的>搗蛋小妖'), normalize_card_name('＜瑪俐的＞搗蛋小妖'))
        self.assertEqual(normalize_card_name('<瑪俐的>搗蛋小妖'), normalize_card_name('瑪俐的搗蛋小妖'))
        self.assertEqual(normalize_card_name('<瑪俐的>搗蛋小妖'), normalize_card_name('【瑪俐的】搗蛋小妖'))


class RealCardsAndExportTests(unittest.TestCase):
    def test_zero_missing_evolves_from_in_real_cards_export_and_catalog(self):
        docs = export_contract_from_real_cards_json(REAL_CARDS)
        core = docs['cards-core.json']['cards']
        locale = docs['cards-locale-zh-tw.json']['cards']
        missing = [
            (k, locale[k]['name'], r['stage'])
            for k, r in core.items()
            if r['supertype'] == 'pokemon' and r['stage'] in ('Stage 1', 'Stage 2')
            and not r['evolves_from_name']
        ]
        self.assertEqual(missing, [])

        cat = CardCatalog.from_real_cards_json(REAL_CARDS)
        missing_in_cat = [
            (k, cat.name(k), r['stage'])
            for k, r in cat.core.items()
            if r['supertype'] == 'pokemon' and r['stage'] in ('Stage 1', 'Stage 2')
            and not r['evolves_from_name']
        ]
        self.assertEqual(missing_in_cat, [])

        missing_basic_on_s2 = [
            (k, cat.name(k))
            for k, r in cat.core.items()
            if r['supertype'] == 'pokemon' and r['stage'] == 'Stage 2'
            and not r.get('basic_name')
        ]
        self.assertEqual(missing_basic_on_s2, [])

        # Spot-check all reported Trainer's Pokémon in real_cards.json
        expected = {
            '<瑪俐的>詐唬魔': '瑪俐的搗蛋小妖',
            '<瑪俐的>長毛巨魔ex': '瑪俐的詐唬魔',
            '<瑪俐的>酷豹': '瑪俐的扒手貓',
            '<瑪俐的>頭巾混混': '瑪俐的滑滑小子',
            '<小霞的>寶石海星': '小霞的海星星',
            '<小霞的>暴鯉龍': '小霞的鯉魚王',
            '<青木的>土龍節節ex': '青木的土龍弟弟',
            '<奇樹的>電肚蛙ex': '奇樹的光蚪仔',
        }
        for name, want_parent in expected.items():
            key = cat.resolve_by_name(name)
            self.assertEqual(cat.get_core(key)['evolves_from_name'], want_parent, msg=name)
        grimm_key = cat.resolve_by_name('<瑪俐的>長毛巨魔ex')
        self.assertEqual(cat.get_core(grimm_key)['basic_name'], '瑪俐的搗蛋小妖')

    def test_contract_dir_sha256_and_order_independence(self):
        raw_cards = json.loads(REAL_CARDS.read_text(encoding='utf-8'))
        with tempfile.TemporaryDirectory() as tmp:
            docs = export_contract_from_real_cards_json(REAL_CARDS, tmp)
            cat_dir = CardCatalog.from_contract_dir(tmp)
            cat_raw = CardCatalog.from_real_cards_json(REAL_CARDS)
            self.assertEqual((cat_dir.core, cat_dir.printings, cat_dir.locale_zh_tw),
                             (cat_raw.core, cat_raw.printings, cat_raw.locale_zh_tw))
            rev_docs = export_contract_from_cards(reversed(raw_cards))
            self.assertEqual(rev_docs['cards-manifest.json'], docs['cards-manifest.json'])

    def test_lcex_not_misclassified_as_mega_in_battle_export(self):
        cards = [
            {'card_id': 'lc1', 'name': 'Mimikyu ex', 'card_type': 'Pokémon', 'sub_type': '基礎',
             'hp': 190, 'element_type': 'Psychic', 'special': 'lcex', 'tags': ['lcex'], 'skills_json': []},
            {'card_id': 'mg1', 'name': '超級沙奈朵ex', 'card_type': 'Pokémon', 'sub_type': '2階進化',
             'hp': 360, 'element_type': 'Psychic', 'skills_json': []},
        ]
        docs = export_contract_from_cards(cards)
        core = docs['cards-core.json']['cards']
        locale = docs['cards-locale-zh-tw.json']['cards']
        by_name = {locale[k]['name']: v for k, v in core.items()}
        self.assertNotIn('mega', by_name['Mimikyu ex']['rule_boxes'])
        self.assertIn('mega', by_name['超級沙奈朵ex']['rule_boxes'])
        self.assertEqual(by_name['超級沙奈朵ex']['evolves_from_name'], '奇魯莉安')


class EvolutionEngineGameplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = CardCatalog.from_real_cards_json(REAL_CARDS)
        cls.eng = BattleEngine(cls.cat)

    def setUp(self):
        self.counter = itertools.count()

    def card(self, name: str, pid: str = P1, cat: CardCatalog | None = None) -> CardInstance:
        catalog = cat or self.cat
        key = name if name in catalog.core else catalog.resolve_by_name(name)
        return CardInstance(f'evo-{next(self.counter):04d}', key, catalog.default_printing_id(key), pid)

    def mon(self, name: str, *, pid: str = P1, turn_played: int = 1, cat: CardCatalog | None = None) -> PokemonInPlay:
        c = self.card(name, pid, cat=cat)
        return PokemonInPlay(c.instance_id, [c], [], turn_played=turn_played)

    def make_state(self, *, active: PokemonInPlay, bench: list[PokemonInPlay], hand: list[CardInstance],
                   turn: int = 3, cat: CardCatalog | None = None) -> MatchState:
        catalog = cat or self.cat
        opp_active = self.mon('咕咕', pid=P2, turn_played=1, cat=catalog) if catalog.keys_named('咕咕') else PokemonInPlay(
            active.instance_id + '-opp', [CardInstance('opp-1', active.top.logical_card_key, active.top.printing_id, P2)], [], turn_played=1)
        filler_key = next(iter(catalog.core))
        filler_pid = catalog.default_printing_id(filler_key)
        p1 = PlayerState(
            P1, 'P1',
            deck=[CardInstance(f'd1-{i}', filler_key, filler_pid, P1) for i in range(10)],
            hand=list(hand),
            prizes=[CardInstance(f'pr1-{i}', filler_key, filler_pid, P1) for i in range(6)],
            active=active,
            bench=list(bench),
        )
        p2 = PlayerState(
            P2, 'P2',
            deck=[CardInstance(f'd2-{i}', filler_key, filler_pid, P2) for i in range(10)],
            hand=[],
            prizes=[CardInstance(f'pr2-{i}', filler_key, filler_pid, P2) for i in range(6)],
            active=opp_active,
            bench=[],
        )
        return MatchState('evo-test', 1, 1, turn, P1, P1, Phase.MAIN, {P1: p1, P2: p2})

    def test_user_reported_marnie_morgrem_evolve_and_rare_candy_turn3(self):
        """Exact live bug scenario: Turn 3, T1 bench <瑪俐的>搗蛋小妖 + hand <瑪俐的>詐唬魔, 神奇糖果, <瑪俐的>長毛巨魔ex."""
        impidimp = self.mon('<瑪俐的>搗蛋小妖', turn_played=1)
        morgrem = self.card('<瑪俐的>詐唬魔')
        candy = self.card('神奇糖果')
        grimmsnarl = self.card('<瑪俐的>長毛巨魔ex')
        state = self.make_state(
            active=self.mon('咕咕', turn_played=1),
            bench=[impidimp],
            hand=[morgrem, candy, grimmsnarl],
            turn=3,
        )

        legal = self.eng.get_legal_actions(state, P1)
        evolve_acts = [a for a in legal if a['type'] == 'EVOLVE' and a['card_id'] == morgrem.instance_id]
        candy_acts = [a for a in legal if a['type'] == 'PLAY_TRAINER' and a['card_id'] == candy.instance_id]
        self.assertEqual([a['target_id'] for a in evolve_acts], [impidimp.instance_id])
        self.assertEqual(len(candy_acts), 1)

        # Path A: Direct EVOLVE (<瑪俐的>搗蛋小妖 -> <瑪俐的>詐唬魔)
        s_evo = self.eng.apply_command(deepcopy(state), P1, evolve_acts[0])
        self.assertEqual(s_evo.players[P1].bench[0].top.logical_card_key, morgrem.logical_card_key)
        self.assertEqual(s_evo.players[P1].bench[0].turn_evolved, 3)

        # Path B: Rare Candy (<瑪俐的>搗蛋小妖 -> <瑪俐的>長毛巨魔ex)
        s_candy = self.eng.apply_command(deepcopy(state), P1, candy_acts[0])
        self.assertEqual(s_candy.pending_prompt.prompt_type, Q.CHOOSE_POKEMON_TARGET)
        self.assertEqual([o['id'] for o in s_candy.pending_prompt.options], [impidimp.instance_id])
        s_candy = self.eng.apply_command(s_candy, P1, {
            'type': 'RESPOND_PROMPT',
            'prompt_id': s_candy.pending_prompt.prompt_id,
            'selection': [impidimp.instance_id],
        })
        self.assertEqual(s_candy.pending_prompt.prompt_type, Q.CHOOSE_CARDS)
        self.assertEqual([o['id'] for o in s_candy.pending_prompt.options], [grimmsnarl.instance_id])
        s_candy = self.eng.apply_command(s_candy, P1, {
            'type': 'RESPOND_PROMPT',
            'prompt_id': s_candy.pending_prompt.prompt_id,
            'selection': [grimmsnarl.instance_id],
        })
        self.assertEqual(s_candy.players[P1].bench[0].top.logical_card_key, grimmsnarl.logical_card_key)
        self.assertEqual(s_candy.players[P1].bench[0].turn_evolved, 3)

    def test_same_turn_and_turn1_restrictions(self):
        old_imp = self.mon('<瑪俐的>搗蛋小妖', turn_played=1)
        new_imp = self.mon('<瑪俐的>搗蛋小妖', turn_played=3)
        morgrem = self.card('<瑪俐的>詐唬魔')
        candy = self.card('神奇糖果')
        grimmsnarl = self.card('<瑪俐的>長毛巨魔ex')

        state_t3 = self.make_state(
            active=self.mon('咕咕', turn_played=1),
            bench=[old_imp, new_imp],
            hand=[morgrem, candy, grimmsnarl],
            turn=3,
        )
        evolve_targets = [
            a['target_id'] for a in self.eng.get_legal_actions(state_t3, P1)
            if a['type'] == 'EVOLVE' and a['card_id'] == morgrem.instance_id
        ]
        self.assertEqual(evolve_targets, [old_imp.instance_id])
        self.assertTrue(can_evolve(state_t3, self.cat, old_imp, grimmsnarl, candy=True))
        self.assertFalse(can_evolve(state_t3, self.cat, new_imp, grimmsnarl, candy=True))

        # Turn 1 and Turn 2: no evolution or Rare Candy allowed
        for turn in (1, 2):
            s_early = self.make_state(
                active=self.mon('咕咕', turn_played=1),
                bench=[self.mon('<瑪俐的>搗蛋小妖', turn_played=0)],
                hand=[morgrem, candy, grimmsnarl],
                turn=turn,
            )
            self.assertFalse([a for a in self.eng.get_legal_actions(s_early, P1) if a['type'] == 'EVOLVE'])
            self.assertFalse([
                a for a in self.eng.get_legal_actions(s_early, P1)
                if a['type'] == 'PLAY_TRAINER' and a['card_id'] == candy.instance_id
            ])

    def test_rare_candy_works_without_stage1_in_catalog(self):
        """4 Basic + 4 Rare Candy + 3 Stage 2 deck with ZERO Stage 1 in catalog."""
        mini = CardCatalog.from_dicts({}, {}, {}).with_supplemental_cards({
            'm_imp': {'name': '<瑪俐的>搗蛋小妖', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 70, 'types': ['D']},
            'm_grimm': {'name': '<瑪俐的>長毛巨魔ex', 'supertype': 'pokemon', 'stage': 'Stage 2', 'hp': 320, 'types': ['D']},
            'c_gible': {'name': '竹蘭的圓陸鯊', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 70, 'types': ['F']},
            'c_chomp': {'name': '竹蘭的烈咬陸鯊ex', 'supertype': 'pokemon', 'stage': 'Stage 2', 'hp': 330, 'types': ['F']},
            'candy': {'name': '神奇糖果', 'supertype': 'trainer', 'subtype': 'Item'},
        })
        eng = BattleEngine(mini)
        self.assertEqual(mini.keys_named('瑪俐的詐唬魔'), [])  # Stage 1 truly absent!
        imp = self.mon('m_imp', turn_played=1, cat=mini)
        gible = self.mon('c_gible', turn_played=1, cat=mini)
        grimm = self.card('m_grimm', cat=mini)
        chomp = self.card('c_chomp', cat=mini)
        candy = self.card('candy', cat=mini)
        state = self.make_state(active=imp, bench=[gible], hand=[candy, grimm, chomp], turn=3, cat=mini)

        self.assertTrue(can_evolve(state, mini, imp, grimm, candy=True))
        self.assertTrue(can_evolve(state, mini, gible, chomp, candy=True))
        self.assertFalse(can_evolve(state, mini, imp, chomp, candy=True))
        self.assertFalse(can_evolve(state, mini, gible, grimm, candy=True))

        candy_acts = [a for a in eng.get_legal_actions(state, P1) if a['type'] == 'PLAY_TRAINER']
        self.assertEqual(len(candy_acts), 1)
        s = eng.apply_command(state, P1, candy_acts[0])
        s = eng.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [imp.instance_id],
        })
        s = eng.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [grimm.instance_id],
        })
        self.assertEqual(s.players[P1].active.top.logical_card_key, 'm_grimm')

    def test_strict_trainer_prefix_isolation(self):
        cat = CardCatalog.from_dicts({}, {}, {}).with_supplemental_cards({
            'gen_imp': {'name': '搗蛋小妖', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 70, 'types': ['D']},
            'gen_morg': {'name': '詐唬魔', 'supertype': 'pokemon', 'stage': 'Stage 1', 'hp': 100, 'types': ['D']},
            'gen_grimm': {'name': '長毛巨魔', 'supertype': 'pokemon', 'stage': 'Stage 2', 'hp': 170, 'types': ['D']},
            'm_imp': {'name': '<瑪俐的>搗蛋小妖', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 70, 'types': ['D']},
            'm_morg': {'name': '<瑪俐的>詐唬魔', 'supertype': 'pokemon', 'stage': 'Stage 1', 'hp': 100, 'types': ['D']},
            'm_grimm': {'name': '<瑪俐的>長毛巨魔ex', 'supertype': 'pokemon', 'stage': 'Stage 2', 'hp': 320, 'types': ['D']},
            'fullwidth_morg': {'name': '＜瑪俐的＞詐唬魔', 'supertype': 'pokemon', 'stage': 'Stage 1', 'hp': 100, 'types': ['D']},
        })
        gen_imp = self.mon('gen_imp', turn_played=1, cat=cat)
        m_imp = self.mon('m_imp', turn_played=1, cat=cat)
        state = self.make_state(active=gen_imp, bench=[m_imp], hand=[], turn=3, cat=cat)

        # Generic -> Generic OK; Marnie -> Marnie OK (including full-width brackets)
        self.assertTrue(can_evolve(state, cat, gen_imp, self.card('gen_morg', cat=cat)))
        self.assertTrue(can_evolve(state, cat, gen_imp, self.card('gen_grimm', cat=cat), candy=True))
        self.assertTrue(can_evolve(state, cat, m_imp, self.card('m_morg', cat=cat)))
        self.assertTrue(can_evolve(state, cat, m_imp, self.card('fullwidth_morg', cat=cat)))
        self.assertTrue(can_evolve(state, cat, m_imp, self.card('m_grimm', cat=cat), candy=True))

        # Cross-boundary MUST BE REJECTED
        self.assertFalse(can_evolve(state, cat, gen_imp, self.card('m_morg', cat=cat)))
        self.assertFalse(can_evolve(state, cat, gen_imp, self.card('m_grimm', cat=cat), candy=True))
        self.assertFalse(can_evolve(state, cat, m_imp, self.card('gen_morg', cat=cat)))
        self.assertFalse(can_evolve(state, cat, m_imp, self.card('gen_grimm', cat=cat), candy=True))

    def test_other_reported_trainer_and_mega_lines_evolve_in_engine(self):
        extra = self.cat.with_supplemental_cards({
            'larry_dun': {'name': '<青木的>土龍弟弟', 'supertype': 'pokemon', 'stage': 'Basic', 'hp': 70, 'types': ['C']},
            'charmeleon_s': {'name': '火恐龍', 'supertype': 'pokemon', 'stage': 'Stage 1', 'hp': 90, 'types': ['R']},
        })
        pairs = [
            ('<小霞的>海星星', '<小霞的>寶石海星'),
            ('<小霞的>鯉魚王', '<小霞的>暴鯉龍'),
            ('larry_dun', '<青木的>土龍節節ex'),
            ('奇樹的光蚪仔', '<奇樹的>電肚蛙ex'),
            ('<瑪俐的>扒手貓', '<瑪俐的>酷豹'),
            ('<瑪俐的>滑滑小子', '<瑪俐的>頭巾混混'),
            ('charmeleon_s', '超級噴火龍Xex'),
            ('奇魯莉安', '超級沙奈朵ex'),
        ]
        for base_name, evo_name in pairs:
            with self.subTest(base=base_name, evo=evo_name):
                mon = self.mon(base_name, turn_played=1, cat=extra)
                evo_card = self.card(evo_name, cat=extra)
                state = self.make_state(active=mon, bench=[], hand=[evo_card], turn=3, cat=extra)
                self.assertTrue(can_evolve(state, extra, mon, evo_card))

    def test_evolve_from_deck_works_for_marnie_chain(self):
        cat = self.cat.with_supplemental_cards({
            'tm_evo': {
                'name': '進化測試卡', 'supertype': 'trainer', 'subtype': 'Item',
                'actionRuleFacts': {'op': 'EVOLVE_FROM_DECK', 'filter': 'stage1', 'chain': True},
            },
        })
        eng = BattleEngine(cat)
        imp = self.mon('<瑪俐的>搗蛋小妖', turn_played=1, cat=cat)
        morg = self.card('<瑪俐的>詐唬魔', cat=cat)
        grimm = self.card('<瑪俐的>長毛巨魔ex', cat=cat)
        tm = self.card('tm_evo', cat=cat)
        state = self.make_state(active=imp, bench=[], hand=[tm], turn=3, cat=cat)
        state.players[P1].deck.extend([morg, grimm])

        s = eng.apply_command(state, P1, {'type': 'PLAY_TRAINER', 'card_id': tm.instance_id})
        s = eng.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [imp.instance_id],
        })
        self.assertEqual([o['id'] for o in s.pending_prompt.options], [morg.instance_id])
        s = eng.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [morg.instance_id],
        })
        self.assertEqual([o['id'] for o in s.pending_prompt.options], [grimm.instance_id])
        s = eng.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [grimm.instance_id],
        })
        self.assertEqual(s.players[P1].active.top.logical_card_key, grimm.logical_card_key)

    def test_marnie_rare_candy_triggers_punk_up_end_to_end(self):
        """Combined integration: Rare Candy into <瑪俐的>長毛巨魔ex (real_cards) triggers 龐克練肌 and allows 暗影子彈."""
        cat = deepcopy(self.cat)
        cat.add_supplemental_cards({
            'e_dark': {'name': '基本惡能量', 'supertype': 'energy', 'subtype': 'Basic Energy', 'types': ['Darkness']},
        })
        eng = BattleEngine(cat)
        imp = self.mon('<瑪俐的>搗蛋小妖', turn_played=1, cat=cat)
        grimm = self.card('<瑪俐的>長毛巨魔ex', cat=cat)
        candy = self.card('神奇糖果', cat=cat)
        dark1 = self.card('e_dark', cat=cat)
        dark2 = self.card('e_dark', cat=cat)

        rules = cat.rules(grimm.logical_card_key)
        self.assertEqual(rules.support['status'], 'full')
        self.assertFalse(rules.mega)
        self.assertEqual(rules.prize_value, 2)

        state = self.make_state(active=imp, bench=[], hand=[candy, grimm], turn=3, cat=cat)
        state.players[P1].deck.extend([dark1, dark2])

        s = eng.apply_command(state, P1, {'type': 'PLAY_TRAINER', 'card_id': candy.instance_id})
        s = eng.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [imp.instance_id],
        })
        s = eng.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [grimm.instance_id],
        })
        self.assertEqual(s.players[P1].active.top.logical_card_key, grimm.logical_card_key)
        self.assertIsNotNone(s.pending_prompt)
        self.assertIn('龐克練肌', s.pending_prompt.title_zh)

        # Accept 龐克練肌 -> pick 2 Basic Darkness Energy -> attach both to Active Grimmsnarl ex
        s = eng.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': ['yes'],
        })
        picked = [o['id'] for o in s.pending_prompt.options[:2]]
        self.assertEqual(len(picked), 2)
        s = eng.apply_command(s, P1, {
            'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': picked,
        })
        while s.pending_prompt is not None:
            s = eng.apply_command(s, P1, {
                'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [imp.instance_id],
            })
        self.assertEqual(len(s.players[P1].active.attached_energy), 2)
        actions = eng.get_legal_actions(s, P1)
        self.assertTrue(any(a['type'] == 'DECLARE_ATTACK' for a in actions))


class CrawlerEvolutionFallbackTests(unittest.TestCase):
    def test_crawler_evolution_missing_active_plain_text_and_missing_block_fallback(self):
        from types import SimpleNamespace
        import importlib

        backend_dir = str(ROOT / 'backend')
        stubs = {
            'config': SimpleNamespace(ROOT_DIR=str(ROOT), HEADERS={}, IMAGE_FOLDER=str(ROOT), DEFAULT_LIST_URL=''),
            'database': SimpleNamespace(get_db_connection=Mock(return_value=None)),
        }
        with patch.object(sys, 'path', [backend_dir, *sys.path]), \
             patch.dict(sys.modules, stubs):
            crawler = importlib.import_module('services.crawler.crawler')

            # 1. .evolution present, but official site omitted .active class on Trainer's Pokémon
            html_no_active = '''<h1 class="pageHeader cardDetail"><span class="evolveMarker">1階進化</span><瑪俐的>詐唬魔</h1>
            <div class="cardImage"><img src="/tw/card-img/tw012609.png"></div>
            <span class="number">100</span><span class="collectorNumber">006/019</span>
            <div class="skillInformation"><div class="skill"><span class="skillName">暗影抓</span></div></div>
            <div class="evolution"><ul class="evolutionStep first"><li class="step"><a>瑪俐的搗蛋小妖</a></li>
            <li><ul class="evolutionStep second"><li class="step"><a>瑪俐的詐唬魔</a></li></ul></li></ul></div>'''
            with patch.object(crawler.update_http, 'request', return_value=Mock(status_code=200, text=html_no_active)):
                parsed = crawler.parse_detail_page('12609')
            self.assertEqual(parsed['evolves_from'], '瑪俐的搗蛋小妖')

            # 2. .evolution parent step has plain text (no <a> tag)
            html_plain_step = '''<h1 class="pageHeader cardDetail"><span class="evolveMarker">1階進化</span><小霞的>暴鯉龍</h1>
            <div class="cardImage"><img src="/tw/card-img/tw012684.png"></div>
            <span class="number">180</span><span class="collectorNumber">026/063</span>
            <div class="skillInformation"><div class="skill"><span class="skillName">水濺衝擊</span></div></div>
            <div class="evolution"><ul class="evolutionStep first"><li class="step"><span>小霞的鯉魚王</span></li>
            <li><ul class="evolutionStep second"><li class="step active"><span>小霞的暴鯉龍</span></li></ul></li></ul></div>'''
            with patch.object(crawler.update_http, 'request', return_value=Mock(status_code=200, text=html_plain_step)):
                parsed_plain = crawler.parse_detail_page('12684')
            self.assertEqual(parsed_plain['evolves_from'], '小霞的鯉魚王')

            # 3. .evolution block absent completely on Stage 2 Trainer's Pokémon -> static fallback
            html_no_evo = '''<h1 class="pageHeader cardDetail"><span class="evolveMarker">2階進化</span><瑪俐的>長毛巨魔ex</h1>
            <div class="cardImage"><img src="/tw/card-img/tw012610.png"></div>
            <span class="number">320</span><span class="collectorNumber">007/019</span>
            <div class="skillInformation"><div class="skill"><span class="skillName">暗影子彈</span></div></div>'''
            with patch.object(crawler.update_http, 'request', return_value=Mock(status_code=200, text=html_no_evo)):
                parsed2 = crawler.parse_detail_page('12610')
            self.assertEqual(parsed2['evolves_from'], '瑪俐的詐唬魔')

            # 4. Basic Pokémon stays evolves_from=None
            html_basic = '''<h1 class="pageHeader cardDetail"><span class="evolveMarker">基礎</span><瑪俐的>搗蛋小妖</h1>
            <div class="cardImage"><img src="/tw/card-img/tw012608.png"></div>
            <span class="number">70</span><span class="collectorNumber">005/019</span>
            <div class="skillInformation"><div class="skill"><span class="skillName">偷襲</span></div></div>'''
            with patch.object(crawler.update_http, 'request', return_value=Mock(status_code=200, text=html_basic)):
                parsed3 = crawler.parse_detail_page('12608')
            self.assertIsNone(parsed3['evolves_from'])


if __name__ == '__main__':
    unittest.main()
