"""Offline contract, adversarial reducer, card semantics and reproducible battle tests."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import itertools
import json
from pathlib import Path
import py_compile
import shutil
import subprocess
import sys
import tempfile
import unittest

from backend.battle_engine import (
    BattleEngine, CardCatalog, CardInstance, DeckEntry, DeckValidationError, EnergyUnit,
    MatchState, Phase, PlayerState, PokemonInPlay, PromptType as Q, ReplayLog, RuleError,
    adapt_deck_builder_payload, build_demo_decks, can_pay_energy_cost, can_pay_retreat_cost,
    choose_bot_command, compute_energy_damage_modifier, deserialize_state, extract_energy_units,
    normalize_energy_type, project_view, replay_match, serialize_state, solve_energy_payment,
    state_hash, validate_deck, validate_energy_discard_selection,
)

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT.parents[1] / 'outputs/ptcg-hub-v1'
REAL = ROOT / 'backend/eval/fixtures/real_cards.json'
ZARD = 'pokemon::噴火龍ex::hp330::3798a47c7f91baaf'
PIKA = 'pokemon::皮卡丘ex::hp190::286da2f7fd8a3726'
PIKA_TERA = 'pokemon::皮卡丘ex::hp200::703825386275a20a'
P1, P2 = 'P1', 'P2'


def contract_path(case: unittest.TestCase) -> Path:
    if CONTRACT.is_dir():
        return CONTRACT
    # The coordinator's export lives outside git. On a fresh clone use the same
    # exporter on the versioned fixture, without writing into the repository.
    from backend.services.card_identity.battle_export import export_contract_from_real_cards_json
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    export_contract_from_real_cards_json(REAL, tmp.name)
    return Path(tmp.name)


class ContractTests(unittest.TestCase):
    def test_real_contract_and_lazy_export_agree(self):
        path = contract_path(self)
        c = CardCatalog.from_contract_dir(path)
        self.assertEqual((len(c.core), len(c.printings), len(c.locale_zh_tw)), (280, 946, 280))
        raw = CardCatalog.from_real_cards_json(REAL)
        self.assertEqual((c.core, c.printings, c.locale_zh_tw), (raw.core, raw.printings, raw.locale_zh_tw))
        self.assertEqual(c.get_locale(ZARD)['abilities'][0]['name'], '煉獄支配')
        self.assertEqual(c.get_core(ZARD)['attacks'][0]['energy_cost'], ['Fire', 'Fire'])
        self.assertEqual(c.resolve_by_name('奇樹'), 'trainer::supporter::奇樹')
        self.assertEqual(c.resolve_legacy_card_id(10064), c.resolve_by_name('高級球'))
        self.assertEqual(c.get_printing('tw:10064')['image_url'], '/images/tw00010064.png')
        self.assertEqual(sum(len(c.rules(k).attacks) for k in c.core), 359)

    def test_integrity_schema_and_foreign_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'contract'
            shutil.copytree(contract_path(self), path)
            file = path / 'cards-core.json'
            file.write_bytes(file.read_bytes() + b' ')
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                CardCatalog.from_contract_dir(path)
            self.assertEqual(len(CardCatalog.from_contract_dir(path, verify_sha256=False).core), 280)
            manifest = path / 'cards-manifest.json'
            data = json.loads(manifest.read_text())
            del data['sha256']
            manifest.write_text(json.dumps(data))
            CardCatalog.from_contract_dir(path)
            data['counts']['printings'] = 1
            manifest.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, 'counts'):
                CardCatalog.from_contract_dir(path)
            file.write_text(file.read_text().replace('ptcg-hub-v1', 'v0'))
            with self.assertRaisesRegex(ValueError, 'Invalid'):
                CardCatalog.from_contract_dir(path)
        with self.assertRaisesRegex(ValueError, 'printing'):
            CardCatalog.from_dicts({}, {'p': {'printing_id': 'p', 'logical_card_key': 'bad'}}, {})

    def test_normalization_and_isolated_supplements(self):
        for en, code, zh in zip('Fire Water Grass Lightning Psychic Fighting Darkness Metal Dragon Colorless'.split(),
                                'RWGLPFDMNC', '火水草雷超鬥惡鋼龍無'):
            for symbol in (code, zh, en.casefold(), f'【{zh}】'):
                self.assertEqual(normalize_energy_type(symbol), en)
        with self.assertRaises(ValueError):
            normalize_energy_type('invalid')
        original = CardCatalog.from_dicts({}, {}, {})
        c = original.with_supplemental_cards({'m': {'name': '試驗', 'supertype': 'pokemon', 'hp': 90,
                                                      'types': ['G'], 'attacks': [{'name': '打', 'cost': ['草'], 'damage': 10}]}})
        self.assertFalse(original.core)
        self.assertEqual(c.rules('m').attacks[0].cost, ['Grass'])
        self.assertEqual(c.get_locale('m')['attacks'][0]['name'], '打')

    def test_compile_and_no_application_imports(self):
        with tempfile.TemporaryDirectory() as tmp:
            for path in [Path(__file__), *(ROOT / 'backend/battle_engine').glob('*.py')]:
                py_compile.compile(str(path), cfile=str(Path(tmp) / (path.name + 'c')), doraise=True)
        subprocess.run([sys.executable, '-S', '-c',
                        "import sys; import backend.battle_engine; "
                        "assert not {'flask','psycopg2','backend.database','sqlite3'} & sys.modules.keys()"],
                       cwd=ROOT, check=True)


class BattleCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = (CardCatalog.from_contract_dir(CONTRACT) if CONTRACT.is_dir()
                   else CardCatalog.from_real_cards_json(REAL))
        cls.decks = build_demo_decks(cls.cat)
        cls.cat = cls.cat.with_supplemental_cards({
            'striker': {'name': '試驗火', 'supertype': 'pokemon', 'hp': 200, 'retreat_cost': 2, 'types': ['R'],
                        'attacks': [{'name': '衝擊', 'cost': ['C', 'C'], 'damage': 100},
                                    {'name': '碰撞', 'cost': [], 'damage': 10}]},
            'weak': {'name': '試驗草', 'supertype': 'pokemon', 'hp': 250, 'weaknesses': [{'type': '火'}]},
            'resist': {'name': '試驗水', 'supertype': 'pokemon', 'hp': 250, 'resistances': [{'type': 'R'}]},
            'ace': {'name': '王牌', 'supertype': 'trainer', 'subtypes': ['Item', 'ACE SPEC']},
            'wild': {'name': '多色', 'supertype': 'energy', 'energy': {'provides': ['R', 'W'], 'units': 2}},
            'all': {'name': '測試全屬性', 'supertype': 'energy', 'energy': {'units': 6, 'provides': list('GRWLPFDMNY')}},
            'other': {'name': '其他能量', 'supertype': 'energy'},
        })
        cls.e = BattleEngine(cls.cat)

    def setUp(self):
        self.counter = itertools.count()

    def key(self, name):
        return name if name in self.cat.core else self.cat.resolve_by_name(name)

    def card(self, name, pid=P1):
        key = self.key(name)
        return CardInstance(f'test-{next(self.counter):04d}', key, self.cat.default_printing_id(key), pid)

    def mon(self, name, *energies, pid=P1):
        card = self.card(name, pid)
        return PokemonInPlay(card.instance_id, [card], [self.card(n, pid) for n in energies])

    def board(self, active='striker', opposing='weak', turn=3):
        players = {}
        for pid, name in [(P1, active), (P2, opposing)]:
            players[pid] = PlayerState(pid, pid, deck=[self.card('基本水能量', pid) for _ in range(12)],
                                       active=self.mon(name, pid=pid), bench=[self.mon('波波', pid=pid)],
                                       prizes=[self.card('基本火能量', pid) for _ in range(6)])
        return MatchState('test', 1, 1, turn, P1, P1, Phase.MAIN, players)

    def apply(self, s, kind, **params):
        return self.e.apply_command(s, s.active_player, {'type': kind, **params})

    def respond(self, s, *refs):
        q = s.pending_prompt
        return self.e.apply_command(s, q.player_id, {'type': 'RESPOND_PROMPT', 'prompt_id': q.prompt_id,
                                                     'selection': list(refs)})

    def actions(self, s, kind):
        return [a for a in self.e.get_legal_actions(s, s.active_player) if a['type'] == kind]

    def play(self, s, name, **params):
        c = self.card(name)
        s.current.hand.append(c)
        return self.apply(s, 'PLAY_TRAINER', card_id=c.instance_id, **params)

    def auto(self, s):
        pid = s.pending_prompt.player_id if s.pending_prompt else s.active_player
        return self.e.apply_command(s, pid, choose_bot_command(self.e, s, pid))


class DeckAndSetupTests(BattleCase):
    def test_validation_copy_limits_and_legality(self):
        self.assertEqual(self.decks, build_demo_decks(self.cat))
        for deck in self.decks:
            self.assertEqual(sum(e.count for e in validate_deck(deck, self.cat)), 60)
        self.assertNotEqual(*self.decks)
        basic = DeckEntry(PIKA, count=1)
        water = self.key('基本水能量')
        validate_deck([basic, DeckEntry(water, count=59)], self.cat)
        for count in (58, 60):
            with self.assertRaisesRegex(DeckValidationError, '60'):
                validate_deck([basic, DeckEntry(water, count=count)], self.cat)
        with self.assertRaisesRegex(DeckValidationError, '4 copies'):
            validate_deck([basic, DeckEntry(PIKA_TERA, count=4), DeckEntry(water, count=55)], self.cat)
        with self.assertRaisesRegex(DeckValidationError, 'ACE SPEC'):
            validate_deck([basic, DeckEntry('ace'), DeckEntry(self.key('能量輸送PRO')), DeckEntry(water, count=57)], self.cat)
        with self.assertRaisesRegex(DeckValidationError, 'Basic'):
            validate_deck([DeckEntry(water, count=60)], self.cat)
        with self.assertRaisesRegex(DeckValidationError, 'Printing'):
            validate_deck([DeckEntry(PIKA, 'tw:10064')], self.cat)

    def test_builder_ids_and_actual_text_export(self):
        pid = self.cat.default_printing_id(PIKA)
        printing = self.cat.get_printing(pid)
        water = self.key('基本水能量')
        payload = {'cards': [{'card_id': int(printing['legacy_card_id']), 'count': 2},
                             {'logical_card_key': PIKA, 'printing_id': pid, 'count': '2'},
                             {'name': '基本水能量', 'count': 56}]}
        want = [DeckEntry(PIKA, pid, 4), DeckEntry(water, self.cat.default_printing_id(water), 56)]
        self.assertEqual(adapt_deck_builder_payload(payload, self.cat), want)
        text = f"皮卡丘ex ({Path(printing['image_url']).stem}) 4張\n基本水能量 56張"
        self.assertEqual(adapt_deck_builder_payload(text, self.cat), want)
        self.assertEqual(adapt_deck_builder_payload(f'4 {PIKA}\n56 基本水能量', self.cat), want)
        for bad in (None, '', {'cards': [{}]}, {'cards': [{'card_id': 'missing'}]}, {'cards': [{'count': -1}]}):
            with self.assertRaises(DeckValidationError):
                adapt_deck_builder_payload(bad, self.cat)

    def test_setup_net_mulligan_choice_and_initial_draw(self):
        s = self.e.create_match(*self.decks, seed=3)
        self.assertEqual(state_hash(s), state_hash(self.e.create_match(*self.decks, seed=3)))
        self.assertEqual([p.mulligan_count for p in s.players.values()], [2, 1])
        for kind, player in itertools.product([Q.CHOOSE_INITIAL_ACTIVE, Q.CHOOSE_INITIAL_BENCH], [P1, P2]):
            q = s.pending_prompt
            self.assertEqual((q.prompt_type, q.player_id), (kind, player))
            self.assertEqual(self.e.get_legal_actions(s, s.opponent(player).player_id), [])
            self.assertFalse(s.current.prizes)
            s = self.respond(s, q.options[0]['id']) if kind == Q.CHOOSE_INITIAL_ACTIVE else self.respond(s)
        self.assertEqual(s.phase, 'SETUP_MULLIGAN_DRAW')
        self.assertEqual(s.pending_prompt.player_id, P2)
        self.assertEqual(s.pending_prompt.metadata['bonus'], 1)
        self.assertEqual(len(self.respond(s, '0').players[P2].hand), 6)
        s = self.respond(s, '1')
        self.assertEqual((s.phase, s.turn_number, s.active_player), ('MAIN', 1, P1))
        for p in s.players.values():
            self.assertEqual((len(p.deck), len(p.hand), len(p.prizes)), (46, 7, 6))
            self.assertEqual(self.cat.get_core(p.active.top.logical_card_key)['stage'], 'Basic')

    def test_reject_stale_forged_and_out_of_turn_without_mutation(self):
        s = self.e.create_match(*self.decks, seed=1)
        before = state_hash(s)
        ref = s.pending_prompt.options[0]['id']
        cmd = {'type': 'RESPOND_PROMPT', 'prompt_id': s.pending_prompt.prompt_id, 'selection': [ref]}
        for who, wrong in [(P2, cmd), (P1, dict(cmd, prompt_id='stale')), (P1, dict(cmd, selection=['bad'])),
                           (P1, dict(cmd, selection=[ref, ref])), (P1, {'type': 'PASS_TURN'})]:
            with self.assertRaises(RuleError):
                self.e.apply_command(s, who, wrong)
        self.assertEqual(state_hash(s), before)
        new = self.e.apply_command(s, P1, cmd)
        cmd['selection'].clear()
        self.assertEqual(new.command_log[-1]['command']['selection'], [ref])
        self.assertEqual(state_hash(s), before)
        self.assertEqual(self.e.apply_command(s, P2, {'type': 'CONCEDE'}).winner, P1)
        s = self.board()
        for wrong in [{'type': 'DECLARE_ATTACK', 'attack_index': True}, {'type': 'PASS_TURN', 'damage': 500}]:
            with self.assertRaises(RuleError):
                self.e.apply_command(s, P1, wrong)
        self.assertIsNone(choose_bot_command(self.e, s, P2))


class EnergyTests(BattleCase):
    def test_kuhn_augmenting_paths_and_exhaustive_small_graphs(self):
        units = [EnergyUnit(str(i), 0, frozenset(types)) for i, types in enumerate(('RW', 'RG', 'RG', 'C'))]
        paid = solve_energy_payment(units, ['C', 'R', 'G', 'W'])
        self.assertEqual(paid[-1], units[0])
        self.assertEqual(len(set(paid)), 4)
        self.assertIsNone(solve_energy_payment(units, ['W', 'W']))
        self.assertEqual(solve_energy_payment([], []), [])
        for cost in itertools.product('RWGC', repeat=3):
            possible = any(all(t == 'C' or normalize_energy_type(t) in u.provides for t, u in zip(cost, perm))
                           for perm in itertools.permutations(units, 3))
            self.assertEqual(solve_energy_payment(units, list(cost)) is not None, possible)

    def test_luminous_multi_type_and_reversal(self):
        mon = self.mon('striker', '夜光能量', '基本火能量')
        self.assertTrue(can_pay_energy_cost(mon, ['R', '水'], self.cat))
        mon.attached_energy.append(self.card('other'))
        self.assertFalse(can_pay_energy_cost(mon, ['R', 'W'], self.cat))
        self.assertTrue(can_pay_energy_cost(mon, ['R', 'C', 'C'], self.cat))
        self.assertTrue(can_pay_energy_cost(self.mon('striker', 'wild'), ['W', 'R'], self.cat))
        s = self.board()
        s.players[P2].prizes.pop()
        for name, result in [('火恐龍', True), ('小火龍', False), (ZARD, False)]:
            mon = self.mon(name, '逆轉能量')
            self.assertEqual(can_pay_energy_cost(mon, ['R', 'W', '草'], self.cat, s), result)
            self.assertFalse(can_pay_energy_cost(mon, ['W'], self.cat))

    def test_double_turbo_retreat_and_overpayment_rejected(self):
        s = self.board()
        p = s.current
        p.active = self.mon('striker', '雙重渦輪能量', '基本火能量')
        p.active.special_conditions = ['Confused', 'Poisoned']
        dte, fire = [c.instance_id for c in p.active.attached_energy]
        self.assertTrue(can_pay_retreat_cost(p.active, 3, self.cat))
        self.assertEqual(compute_energy_damage_modifier(p.active, self.cat), -20)
        for refs in ([fire], [fire, dte], [fire, fire], ['bad']):
            self.assertFalse(validate_energy_discard_selection(p.active, refs, 2, self.cat))
        s = self.apply(s, 'RETREAT')
        self.assertEqual(s.pending_prompt.prompt_type, Q.CHOOSE_ENERGY_DISCARD)
        with self.assertRaises(RuleError):
            self.respond(s, fire)
        s = self.respond(s, dte)
        self.assertEqual(s.pending_prompt.prompt_type, Q.CHOOSE_PROMOTION)
        s = self.respond(s, p.bench[0].instance_id)
        self.assertTrue(s.current.retreated_this_turn)
        self.assertFalse(s.current.bench[0].special_conditions)
        self.assertEqual(s.current.discard[-1].instance_id, dte)
        self.assertFalse(self.actions(s, 'RETREAT'))


class ActionTests(BattleCase):
    def test_opening_restrictions_bench_limit_and_evolution_timing(self):
        s = self.board('小火龍', turn=1)
        p = s.current
        p.active.attached_energy.append(self.card('基本火能量'))
        p.hand = [self.card(n) for n in ('博士的研究', '火恐龍', '小火龍', '神奇糖果', ZARD)]
        for kind in ('PLAY_TRAINER', 'DECLARE_ATTACK', 'EVOLVE'):
            self.assertFalse(self.actions(s, kind))
        p.max_bench_size = 1
        self.assertFalse(self.actions(s, 'PLAY_BASIC'))
        p.max_bench_size = 2
        s.turn_number = 3
        s = self.apply(s, 'PLAY_BASIC', card_id=p.hand[2].instance_id)
        self.assertEqual([a['target_id'] for a in self.actions(s, 'EVOLVE')], [p.active.instance_id])
        s.current.active.special_conditions = ['Paralyzed']
        s.current.active.effect_markers['attack_lock'] = {'turn': 3, 'index': -1}
        s.current.active.damage_counters = 2
        s = self.e.apply_command(s, P1, self.actions(s, 'EVOLVE')[0])
        m = s.current.active
        self.assertEqual((m.top.logical_card_key, m.turn_evolved, m.damage_counters), (self.key('火恐龍'), 3, 2))
        self.assertFalse(m.special_conditions or m.effect_markers or self.actions(s, 'EVOLVE'))
        self.assertEqual(len(m.attached_energy), 1)
        self.assertFalse(self.actions(s, 'DECLARE_ATTACK'))  # second energy missing
        s.turn_number = 5
        self.assertEqual(len(self.actions(s, 'EVOLVE')), 1)

    def test_rare_candy_then_infernal_reign_split_and_quick_search(self):
        s = self.board('小火龍')
        p = s.current
        p.active.special_conditions = ['Asleep']
        p.hand = [self.card(ZARD), self.card('大比鳥ex')]
        p.deck.extend(self.card('基本火能量') for _ in range(4))
        s = self.play(s, '神奇糖果')
        self.assertEqual(s.pending_prompt.prompt_type, Q.CHOOSE_POKEMON_TARGET)
        s = self.respond(s, p.active.instance_id)
        self.assertEqual(s.pending_prompt.options, [{'id': p.hand[0].instance_id}])
        s = self.respond(s, p.hand[0].instance_id)
        self.assertFalse(s.current.active.special_conditions)
        self.assertEqual(s.current.active.top.logical_card_key, ZARD)
        self.assertEqual((s.pending_prompt.max_select, len(s.pending_prompt.options)), (3, 4))
        s = self.respond(s, *(o['id'] for o in s.pending_prompt.options[:3]))
        for m in (p.active, p.active, p.bench[0]):
            s = self.respond(s, m.instance_id)
        self.assertFalse(s.pending_prompt or s.effect_queue or s.current.energy_attached_this_turn)
        self.assertTrue(self.actions(s, 'DECLARE_ATTACK'))
        s.current.bench.extend([self.mon('大比鳥ex'), self.mon('大比鳥ex')])
        self.assertEqual(len(self.actions(s, 'USE_ABILITY')), 2)
        s = self.e.apply_command(s, P1, self.actions(s, 'USE_ABILITY')[0])
        self.assertEqual(len(s.pending_prompt.options), len(s.current.deck))
        self.assertEqual(s.pending_prompt.min_select, 1)
        s = self.auto(s)
        self.assertFalse(self.actions(s, 'USE_ABILITY'))

    def test_ultra_ball_duplicate_cost_search_and_nest_ball(self):
        s = self.board()
        p = s.current
        p.hand = [self.card('傷藥'), self.card('基本火能量')]
        target = self.card(ZARD)
        basic = self.card('小火龍')
        p.deck.extend([target, basic])
        s = self.play(s, '高級球')
        self.assertEqual((s.pending_prompt.metadata['zone'], s.pending_prompt.min_select), ('hand', 2))
        with self.assertRaises(RuleError):
            self.respond(s, p.hand[0].instance_id, p.hand[0].instance_id)
        s = self.respond(s, *(c.instance_id for c in p.hand[:2]))
        self.assertEqual(len(s.current.discard), 3)
        self.assertEqual(s.pending_prompt.metadata['filter'], 'pokemon')
        self.assertEqual(len(s.pending_prompt.options), 2)
        with self.assertRaises(RuleError):
            self.respond(s, s.current.deck[0].instance_id)
        mid = deserialize_state(json.dumps(serialize_state(s)))
        s = self.respond(s, target.instance_id)
        self.assertEqual(state_hash(self.respond(mid, target.instance_id)), state_hash(s))
        self.assertEqual(s.current.hand, [target])
        self.assertFalse(s.pending_prompt or s.effect_queue)
        s = self.play(s, '巢穴球')
        s = self.respond(s, basic.instance_id)
        self.assertEqual(s.current.bench[-1].top, basic)
        self.assertEqual(s.current.bench[-1].turn_played, s.turn_number)

    def test_poffin_boss_counter_catcher_switch_and_super_rod(self):
        s = self.board()
        p, opp = s.current, s.players[P2]
        p.deck += [self.card(n) for n in ['波波', '小火龍', PIKA, '火恐龍']]
        s = self.play(s, '好友寶芬')
        self.assertEqual((len(s.pending_prompt.options), s.pending_prompt.max_select), (2, 2))
        s = self.auto(s)
        self.assertEqual(len(s.current.bench), 3)
        s.current.hand.append(self.card('反擊捕捉器'))
        self.assertFalse(self.actions(s, 'PLAY_TRAINER'))
        s.players[P2].prizes.pop()
        self.assertTrue(self.actions(s, 'PLAY_TRAINER'))
        s = self.play(s, '老大的指令')
        self.assertEqual((s.pending_prompt.player_id, s.pending_prompt.metadata['side']), (P1, 'opponent'))
        s = self.respond(s, opp.bench[0].instance_id)
        self.assertEqual(s.players[P2].active, opp.bench[0])
        s.current.active.special_conditions = ['Asleep']
        s = self.auto(self.play(s, '寶可夢交替'))
        self.assertFalse(s.current.retreated_this_turn)
        self.assertFalse(any(m.special_conditions for m in s.current.board))
        s.current.discard.extend(self.card(n) for n in ['小火龍', ZARD, '基本水能量', '夜光能量'])
        deck_count = len(s.current.deck)
        s = self.play(s, '厲害釣竿')
        self.assertEqual(len(s.pending_prompt.options), 3)
        s = self.auto(s)
        self.assertEqual(len(s.current.deck), deck_count + 3)
        self.assertEqual(self.cat.name(s.current.discard[-2].logical_card_key), '夜光能量')

    def test_iono_bottoms_hands_supporter_limit_and_research(self):
        s = self.board()
        s.players[P2].prizes.pop()
        for p in s.players.values():
            p.hand = [self.card(n, p.player_id) for n in ['波波', '傷藥', '火恐龍']]
        before = deepcopy(s.players)
        s = self.play(s, '奇樹')
        for pid, p in s.players.items():
            self.assertCountEqual(p.deck[-3:], before[pid].hand)
            self.assertEqual(p.hand, before[pid].deck[:len(p.prizes)])
        s.current.hand.append(self.card('博士的研究'))
        self.assertFalse(self.actions(s, 'PLAY_TRAINER'))
        s = self.apply(s, 'PASS_TURN')
        s = self.apply(s, 'PASS_TURN')
        s = self.e.apply_command(s, P1, self.actions(s, 'PLAY_TRAINER')[0])
        self.assertEqual(len(s.current.hand), 7)
        self.assertEqual(len(s.current.discard), 9)

    def test_jet_manual_attachment_tools_and_stadium_ownership(self):
        s = self.board()
        p = s.current
        p.hand = [self.card('噴射能量'), self.card('基本火能量')]
        s = self.apply(s, 'ATTACH_ENERGY', card_id=p.hand[0].instance_id, target_id=p.bench[0].instance_id)
        self.assertEqual(s.current.active.instance_id, p.bench[0].instance_id)
        self.assertFalse(self.actions(s, 'ATTACH_ENERGY'))
        s = self.play(s, '氣球', target_id=s.current.active.instance_id)
        s.current.hand.append(self.card('氣球'))
        self.assertEqual([a['target_id'] for a in self.actions(s, 'PLAY_TRAINER')], [p.active.instance_id])
        self.assertTrue(self.actions(s, 'RETREAT'))
        s = self.apply(s, 'RETREAT')
        self.assertEqual(s.pending_prompt.prompt_type, Q.CHOOSE_PROMOTION)
        s = self.auto(s)
        s.current.deck.extend([self.card(PIKA), self.card('波波')])
        s = self.play(s, '桌台市')
        old = s.stadium
        s = self.apply(s, 'USE_STADIUM')
        self.assertEqual(len(s.pending_prompt.options), 1)
        s = self.auto(s)
        self.assertFalse(self.actions(s, 'USE_STADIUM'))
        s = self.apply(s, 'PASS_TURN')
        same = self.card('桌台市', P2)
        other = self.card('衝浪海灘', P2)
        s.current.hand += [same, other]
        with self.assertRaises(RuleError):
            self.apply(s, 'PLAY_TRAINER', card_id=same.instance_id)
        s = self.apply(s, 'PLAY_TRAINER', card_id=other.instance_id)
        self.assertIn(old, s.players[P1].discard)
        self.assertFalse(self.actions(s, 'PLAY_TRAINER'))


    def test_energy_recovery_search_heal_and_chinese_aliases(self):
        s = self.board()
        p = s.current
        p.discard = [self.card(n) for n in ('夜光能量', '基本火能量', '基本雷能量', '小火龍')]
        expected = p.discard[1:3]
        s = self.play(s, 'Energy Retrieval')
        self.assertEqual(s.pending_prompt.max_select, 2)
        s = self.auto(s)
        self.assertCountEqual(s.current.hand, expected)
        s = self.play(s, '夜晚擔架')
        self.assertEqual(len(s.pending_prompt.options), 1)
        s = self.auto(s)
        self.assertEqual(s.current.hand[-1], p.discard[-1])
        s = self.auto(self.play(s, 'エネルギー転送'))
        self.assertEqual(self.cat.name(s.current.hand[-1].logical_card_key), '基本水能量')
        s.current.active.damage_counters = 8
        s.current.active.special_conditions = ['Poisoned']
        s = self.auto(self.play(s, '傷藥'))
        self.assertEqual(s.current.active.damage_counters, 5)
        s = self.auto(self.play(s, '寶可夢中心姐姐'))
        self.assertEqual(s.current.active.damage_counters, 0)
        self.assertFalse(s.current.active.special_conditions)
        self.assertEqual(self.key('頭目指令'), self.key('老大的指令'))
        self.assertEqual(self.key('ボスの指令'), self.key("Boss's Orders"))
        self.assertEqual(self.key('噴火龍 ex'), ZARD)

    def test_all_38_real_trainers_have_playable_paths(self):
        total = 0
        for key in self.cat.core:
            if not key.startswith('trainer::') or key.startswith('trainer::demo::'):
                continue
            with self.subTest(key=key):
                s = self.board('小火龍')
                p = s.current
                s.players[P2].prizes.pop()
                p.bench.append(self.mon('小霞的可達鴨'))
                p.active.attached_energy = [self.card('基本水能量')]
                p.deck += [self.card(n) for n in ('基本火能量', '小火龍', PIKA_TERA, '博士的研究')]
                p.discard = [self.card(n) for n in ('基本水能量', '水君V', '妮莫')]
                p.hand = [self.card(n) for n in (ZARD, '基本水能量', '基本雷能量', key)]
                options = self.actions(s, 'PLAY_TRAINER')
                self.assertTrue(options)
                s = self.e.apply_command(s, P1, options[0])
                for _ in range(12):
                    if not s.pending_prompt:
                        break
                    s = self.auto(s)
                self.assertFalse(s.pending_prompt or s.effect_queue)
                total += 1
        self.assertEqual(total, 38)

    def test_different_energy_types_and_stadium_decision(self):
        s = self.board('大比鳥ex')
        s.current.active.attached_energy.append(self.card('雙重渦輪能量'))
        s.current.deck.append(self.card('基本火能量'))
        s = self.play(s, '赤松')
        with self.assertRaises(RuleError):
            self.respond(s, s.current.deck[0].instance_id, s.current.deck[1].instance_id)
        s = self.auto(self.auto(s))
        self.assertEqual(len(s.current.hand), 1)
        s.stadium = self.card('桌台市', P2)
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual(s.pending_prompt.prompt_type, Q.CHOOSE_OPTION)
        self.assertIsNotNone(self.respond(s, 'no').stadium)
        s = self.respond(s, 'yes')
        self.assertIsNone(s.stadium)
        self.assertEqual(s.current.discard[-1].logical_card_key, self.key('桌台市'))


class CombatTests(BattleCase):
    def test_pre_weakness_modifier_resistance_and_prize_scaling(self):
        for name, result in [('weak', 160), ('resist', 50), ('striker', 80)]:
            s = self.board(opposing=name)
            self.assertEqual(len(self.actions(s, 'DECLARE_ATTACK')), 1)
            s.current.active.attached_energy.append(self.card('雙重渦輪能量'))
            s = self.apply(s, 'DECLARE_ATTACK', attack_index=0)
            self.assertEqual(s.current.active.total_damage, result)
            self.assertEqual(s.active_player, P2)
        s = self.board(ZARD, 'weak')
        s.players[P2].prizes_taken = 2
        s.current.active.attached_energy = [self.card('基本火能量'), self.card('基本火能量')]
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual(s.current.active.total_damage, 240)

    def test_checkup_coin_flips_and_owner_only_paralysis(self):
        s = self.board()
        s.current.active.special_conditions = ['Poisoned', 'Burned', 'Asleep']
        s.players[P2].active.special_conditions = ['Paralyzed']
        self.assertFalse(self.actions(s, 'RETREAT') or self.actions(s, 'DECLARE_ATTACK'))
        fail = deepcopy(s)
        fail.rng_state = 4  # tails, tails
        fail = self.apply(fail, 'PASS_TURN')
        self.assertEqual(len(fail.players[P1].active.special_conditions), 3)
        s = self.apply(s, 'PASS_TURN')  # heads, heads
        self.assertEqual(s.players[P1].active.damage_counters, 3)
        self.assertEqual(s.players[P1].active.special_conditions, ['Poisoned'])
        self.assertEqual(s.current.active.special_conditions, ['Paralyzed'])
        self.assertFalse(self.actions(s, 'RETREAT') or self.actions(s, 'DECLARE_ATTACK'))
        s = self.apply(s, 'PASS_TURN')
        self.assertFalse(s.players[P2].active.special_conditions)
        self.assertEqual(s.current.active.damage_counters, 4)

    def test_confusion_tails_and_checkup_knockout(self):
        s = self.board()
        s.rng_state = 0
        s.current.active.special_conditions = ['Confused']
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=1)
        self.assertEqual(s.players[P1].active.damage_counters, 3)
        self.assertEqual(s.players[P2].active.damage_counters, 0)
        s.current.active.damage_counters = 24
        s.current.active.special_conditions = ['Poisoned']
        s = self.apply(s, 'PASS_TURN')
        self.assertEqual((s.phase, s.pending_prompt.player_id), ('BETWEEN_TURNS', P2))
        self.assertEqual(s.players[P1].prizes_taken, 1)
        s = self.auto(s)
        self.assertEqual((s.phase, s.active_player), ('MAIN', P1))

    def test_knockout_stack_ex_promotion_prizes_and_deck_out(self):
        s = self.board(opposing=PIKA)
        opp = s.players[P2]
        prizes = s.current.prizes[:2]
        opp.active.damage_counters = 18
        opp.active.attached_tools = [self.card('氣球', P2)]
        opp.active.attached_energy = [self.card('基本火能量', P2)]
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=1)
        self.assertEqual((s.pending_prompt.prompt_type, s.pending_prompt.player_id), (Q.CHOOSE_PROMOTION, P2))
        self.assertEqual(s.players[P1].prizes_taken, 2)
        self.assertEqual(len(s.players[P2].discard), 3)
        self.assertEqual(s.players[P1].hand, prizes)
        self.assertEqual(self.e.get_legal_actions(s, P1), [])
        s = self.auto(s)
        self.assertEqual(s.current.active.instance_id, opp.bench[0].instance_id)
        self.assertEqual(s.active_player, P2)
        for reason in ('NO_POKEMON', 'PRIZES', 'DECK_OUT'):
            s = self.board(opposing=PIKA)
            if reason == 'NO_POKEMON':
                s.players[P2].bench.clear()
            if reason == 'PRIZES':
                s.current.prizes = s.current.prizes[:1]
            if reason == 'DECK_OUT':
                s.players[P2].deck.clear()
                s = self.apply(s, 'PASS_TURN')
            else:
                s.players[P2].active.damage_counters = 18
                s = self.apply(s, 'DECLARE_ATTACK', attack_index=1)
            self.assertEqual((s.phase, s.winner, s.win_reason), ('GAME_OVER', P1, reason))
            self.assertFalse(s.pending_prompt or s.effect_queue or self.actions(s, 'PASS_TURN'))
            with self.assertRaises(RuleError):
                self.apply(s, 'CONCEDE')

    def test_radiant_greninja_draw_and_multi_target_attack(self):
        s = self.board('光輝甲賀忍蛙')
        p = s.current
        p.hand = [self.card('基本火能量')]
        p.active.attached_energy = [self.card('基本水能量') for _ in range(3)]
        s = self.auto(self.e.apply_command(s, P1, self.actions(s, 'USE_ABILITY')[0]))
        self.assertEqual((len(s.current.hand), len(s.current.discard)), (2, 1))
        self.assertFalse(self.actions(s, 'USE_ABILITY'))
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual(s.pending_prompt.prompt_type, Q.CHOOSE_ENERGY_DISCARD)
        s = self.auto(s)
        self.assertEqual((s.pending_prompt.prompt_type, s.pending_prompt.min_select), (Q.CHOOSE_POKEMON_TARGET, 2))
        s = self.auto(s)
        self.assertEqual(s.current.active.damage_counters, 9)
        self.assertEqual(len(s.players[P1].active.attached_energy), 1)
        self.assertEqual(s.players[P1].prizes_taken, 1)

    def test_miraidon_lock_pikachu_survival_and_prize_tags(self):
        s = self.board('密勒頓ex', PIKA_TERA)
        s.current.active.attached_energy = [self.card('基本雷能量') for _ in range(3)]
        s.current.deck.extend([self.card(PIKA), self.card('密勒頓ex'), self.card('小火龍')])
        s = self.e.apply_command(s, P1, self.actions(s, 'USE_ABILITY')[0])
        self.assertEqual((len(s.pending_prompt.options), s.pending_prompt.max_select), (2, 2))
        s = self.auto(s)
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual(s.current.active.total_damage, 190)
        s = self.apply(s, 'PASS_TURN')
        self.assertFalse(self.actions(s, 'DECLARE_ATTACK'))
        for name, value in [('噴火龍V', 2), ('噴火龍VMAX', 3), ('皮卡丘V-UNION', 3), ('波波', 1)]:
            self.assertEqual(self.cat.rules(self.key(name)).prize_value, value)

    def test_real_paralysis_parser_and_attack_release(self):
        key = next(k for k in self.cat.keys_named('皮卡丘')
                   if self.cat.get_locale(k)['attacks'][0]['name'] == '電擊')
        s = self.board(key)
        s.current.active.attached_energy = [self.card('基本雷能量'), self.card('基本水能量')]
        s = self.apply(s, 'DECLARE_ATTACK', attack_index=0)
        self.assertEqual(s.current.active.special_conditions, ['Paralyzed'])
        self.assertFalse(self.actions(s, 'RETREAT'))
        s = self.apply(s, 'PASS_TURN')
        self.assertFalse(s.players[P2].active.special_conditions)

    def test_all_real_attacks_execute_and_resolve_prompts(self):
        # Every printed attack goes through the actual command guard and continuation loop.
        total = 0
        for key in self.cat.core:
            if not key.startswith('pokemon::') or key.startswith('pokemon::demo::'):
                continue
            for i, attack in enumerate(self.cat.rules(key).attacks):
                with self.subTest(key=key, attack=i):
                    s = self.board(key)
                    for ab in self.cat.rules(key).abilities:
                        if ab.get('op') == 'ATTACK_GUARD':
                            need = int(ab.get('min_board_match', 1))
                            if ab.get('scope') == 'opponent_board':
                                s.players[P2].bench.append(self.mon(ZARD, pid=P2))
                            else:
                                s.current.bench = [self.mon(key, pid=P1) for _ in range(max(0, need - 1))]
                    s.current.active.attached_energy = [self.card('all')]
                    s.current.hand.append(self.card('基本水能量'))
                    s = self.apply(s, 'DECLARE_ATTACK', attack_index=i)
                    for _ in range(20):
                        if not s.pending_prompt:
                            break
                        s = self.auto(s)
                    self.assertFalse(s.pending_prompt or s.effect_queue)
                    self.assertTrue(s.active_player == P2 or s.phase == 'GAME_OVER')
                    total += 1
        self.assertEqual(total, 359)


class ProjectionAndReplayTests(BattleCase):
    def test_private_zones_views_search_and_detachment(self):
        s = self.board()
        for pid, p in s.players.items():
            p.hand = [self.card('傷藥' if pid == P1 else '厲害釣竿', pid)]
        s.current.deck += [self.card(PIKA)]
        s.players[P2].deck += [self.card(ZARD, P2)]
        s.players[P2].prizes += [self.card('能量回收', P2)]
        s.players[P2].discard.append(self.card('光輝甲賀忍蛙', P2))
        s.current.active.attached_energy.append(self.card('夜光能量'))
        for viewer in (P1, P2, None, 'outsider'):
            view = self.e.project_view(s, viewer)
            raw = json.dumps(view, ensure_ascii=False)
            for private in ['command_log', 'seed', 'rng_state', 'effect_queue', 'initial_decks']:
                self.assertNotIn(private, view)
            for pid, p in s.players.items():
                side = view['players'][pid]
                self.assertNotIn('deck', side)
                self.assertNotIn('prizes', side)
                self.assertEqual(side['hand_count'], 1)
                self.assertEqual('hand' in side, pid == viewer)
                for c in p.deck + p.prizes + ([] if pid == viewer else p.hand):
                    for field in (c.instance_id, c.logical_card_key, c.printing_id):
                        self.assertNotIn(f'"{field}"', raw)
            visible = view['players'][P2]['discard'][0]
            for field in ['logical_card_key', 'printing_id', 'image_url', 'name', 'subtype_label', 'effect_text']:
                self.assertIn(field, visible)
            self.assertEqual(visible['attacks'][0]['name'], '月光手裏劍')
            self.assertEqual(visible['abilities'][0]['name'], '隱藏牌')
            visible['attacks'][0]['energy_cost'].clear()
            self.assertEqual(len(self.cat.rules(visible['logical_card_key']).attacks[0].cost), 3)
        s = self.play(s, '巢穴球')
        option = project_view(s, self.cat, P1)['pending_prompt']['options'][0]
        self.assertEqual(option['card']['logical_card_key'], PIKA)
        for viewer in (P2, None):
            view = self.e.project_view(s, viewer)
            self.assertNotIn('options', view['pending_prompt'])
            self.assertEqual(view['legal_actions'], [])
            raw = json.dumps(view, ensure_ascii=False)
            self.assertNotIn(PIKA, raw)
            self.assertNotIn(option['id'], raw)
        self.assertNotIn(ZARD, json.dumps(self.e.project_view(s, P1), ensure_ascii=False))

    def test_full_bot_game_roundtrip_and_tamper_detection(self):
        s = self.e.create_match(*self.decks, seed=3, match_id='match-X')
        initial = Counter(c.instance_id for p in s.players.values() for c in p.deck + p.hand)
        self.assertEqual(len(initial), 120)
        for i in range(450):
            if s.phase == 'GAME_OVER':
                break
            if i % 17 == 0:
                loaded = deserialize_state(json.dumps(serialize_state(s), sort_keys=True))
                self.assertEqual(state_hash(loaded), state_hash(s))
                s = loaded
            s = self.auto(s)
        self.assertEqual(s.phase, 'GAME_OVER')
        self.assertIn(s.winner, (P1, P2))
        self.assertIn(s.win_reason, ('PRIZES', 'NO_POKEMON', 'DECK_OUT'))
        cards = [s.stadium] if s.stadium else []
        for p in s.players.values():
            cards += p.deck + p.hand + p.prizes + p.discard
            for mon in p.board:
                cards += mon.evolution_stack + mon.attached_energy + mon.attached_tools
        self.assertEqual(Counter(c.instance_id for c in cards), initial)
        log = json.loads(json.dumps(ReplayLog.from_state(s).to_dict()))
        replayed = replay_match(log, self.cat)
        self.assertEqual(state_hash(s), state_hash(replayed))
        self.assertEqual(state_hash(deserialize_state(serialize_state(s))), state_hash(s))
        log['expected_hash'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            replay_match(log, self.cat)

    def test_display_not_hashed_and_sorted_json_with_custom_player_order(self):
        s = self.e.create_match(*self.decks, player_ids=('z', 'a'), first_player='z', seed=987)
        h = state_hash(s)
        s.pending_prompt.title_zh = '另一個標題'
        s.current.name = '改名'
        self.assertEqual(state_hash(s), h)
        s = self.auto(s)
        log = json.loads(json.dumps(ReplayLog.from_state(s).to_dict(), sort_keys=True))
        self.assertEqual(state_hash(replay_match(log, self.cat)), state_hash(s))


if __name__ == '__main__':
    unittest.main()
