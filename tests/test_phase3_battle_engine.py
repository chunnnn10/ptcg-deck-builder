"""Phase 3B: real service and blueprint, with no DB, application startup or pip required."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import py_compile
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qsl, urlsplit

from backend import battle_api as api
from backend.battle_engine import CardCatalog, DEMO_DECK_NAMES, PromptType, adapt_deck_builder_payload

ROOT = Path(__file__).resolve().parents[1]
FRONT = ROOT / 'frontend'
BASE = '/api/battle'
MATCHES = BASE + '/matches'
VERIFY = BASE + '/replays/verify'


class StubBlueprint:
    """Record actual decorators; match method, path parameter, query and JSON body."""

    def __init__(self, name, module, **kwargs):
        self.name = name
        self.routes = {}

    def route(self, path, methods=('GET',)):
        def register(handler):
            for method in methods:
                assert (method, path) not in self.routes
                self.routes[method, path] = handler
            return handler
        return register

    def dispatch(self, method, url, body):
        parsed = urlsplit(url)
        self.request.args = dict(parse_qsl(parsed.query, keep_blank_values=True))
        self.request.data = b'' if body is None else json.dumps(body).encode()
        self.request.get_json = lambda silent: body
        for (verb, path), handler in self.routes.items():
            pattern = path.replace('<match_id>', r'(?P<match_id>[^/]+)').replace('<path:filename>', r'(?P<filename>.+)')
            if method == verb and (match := re.fullmatch(pattern, parsed.path)):
                result = handler(**match.groupdict())
                if isinstance(result, str):
                    return result, 200, {}
                data, code, headers = result
                return json.loads(json.dumps(data)), code, headers
        raise AssertionError(f'Blueprint has no {method} {url}')


def client(service):
    try:
        from flask import Flask
    except ModuleNotFoundError:
        request = SimpleNamespace()
        flask = SimpleNamespace(Blueprint=StubBlueprint, jsonify=lambda data: data, request=request,
                                render_template=lambda file: (FRONT / 'html' / file).read_text(),
                                send_from_directory=lambda directory, file: (Path(directory) / file).read_text())
        with patch.dict(sys.modules, flask=flask):
            bp = api.create_battle_blueprint(service)
        bp.request = request
        return bp.dispatch

    app = Flask(__name__)
    app.testing = True
    app.register_blueprint(api.create_battle_blueprint(service))
    http = app.test_client()

    def dispatch(method, path, body):
        with http.open(path, method=method, json=body) as response:
            data = response.get_json() if response.is_json else response.get_data(as_text=True)
            return data, response.status_code, response.headers
    return dispatch


def reply(data):
    prompt, = data['legal_actions']
    return {'type': 'RESPOND_PROMPT', 'prompt_id': prompt['prompt_id'],
            'selection': [o['id'] for o in prompt['options'][:prompt['min_select']]]}


class ServiceTests(unittest.TestCase):
    def test_lazy_offline_loader_and_shared_cache(self):
        with patch.dict(os.environ, PTCG_BATTLE_CONTRACT_DIR=''), patch.object(api, 'CONTRACT_DIRS', ()), \
                patch.object(CardCatalog, 'from_real_cards_json', wraps=CardCatalog.from_real_cards_json) as load:
            service = api.BattleMatchService()
            load.assert_not_called()
            with self.assertLogs(api.__name__, level='WARNING') as logs, ThreadPoolExecutor(max_workers=4) as pool:
                decks = list(pool.map(lambda _: service.demo_decks(), range(8)))
            load.assert_called_once_with(api.FIXTURE)
            self.assertTrue(any('dev fixture' in line for line in logs.output))
            self.assertEqual(decks[0]['catalog']['source'], 'dev_fixture')
            self.assertTrue(decks[0]['catalog']['is_fallback_fixture'])
            decks[0]['decks'][0]['cards'].clear()
            self.assertTrue(decks[1]['decks'][0]['cards'])
            self.assertEqual(service.create_match({'seed': 5})['view']['phase'], 'SETUP_ACTIVE')

    def test_fixture_fallback_status_and_manifest_hot_reload(self):
        from backend.services.card_identity.battle_export import export_contract_from_cards, save_contract

        fixture_rows = json.loads(api.FIXTURE.read_text(encoding='utf-8'))
        extra_v1 = {
            'card_id': '98001', 'name': '測試幻龍ex', 'card_type': 'Pokémon', 'sub_type': '基礎',
            'evolution_stage': '基礎', 'hp': 250, 'element_type': 'Water', 'retreat_cost': 1,
            'set_code': 'TST', 'set_number': '001/010', 'regulation_mark': 'I',
            'skills_json': [{'type': 'attack', 'name': '冰晶衝擊', 'cost': ['Water'], 'damage': '110', 'effect': ''}],
            'source': 'official',
        }
        extra_v2 = {
            'card_id': '98002', 'name': '測試烈炎ex', 'card_type': 'Pokémon', 'sub_type': '基礎',
            'evolution_stage': '基礎', 'hp': 270, 'element_type': 'Fire', 'retreat_cost': 2,
            'set_code': 'TST', 'set_number': '002/010', 'regulation_mark': 'I',
            'skills_json': [{'type': 'attack', 'name': '烈焰爆破', 'cost': ['Fire'], 'damage': '130', 'effect': ''}],
            'source': 'official',
        }

        with tempfile.TemporaryDirectory() as tmp:
            contract_dir = Path(tmp) / 'ptcg-hub-v1'
            with patch.dict(os.environ, PTCG_BATTLE_CONTRACT_DIR=str(contract_dir)), \
                    patch.object(api, 'CONTRACT_DIRS', ()):
                service = api.BattleMatchService()
                with self.assertLogs(api.__name__, level='WARNING') as logs:
                    fb = service.demo_decks()
                self.assertTrue(any('dev fixture' in line for line in logs.output))
                self.assertEqual(fb['catalog']['source'], 'dev_fixture')
                self.assertTrue(fb['catalog']['is_fallback_fixture'])
                with self.assertRaises(api.BattleError) as err:
                    service.create_match({'mode': 'hotseat', 'deck1': {'cards': [
                        {'card_id': '98001', 'name': '測試幻龍ex', 'count': 4},
                        {'name': '基本水能量', 'count': 56},
                    ]}, 'seed': 1})
                self.assertEqual(err.exception.errors[0]['code'], 'unknown_card')
                self.assertIn('開發測試卡池', err.exception.errors[0]['message'])

                # Write contract v1 -> existing service upgrades automatically from dev_fixture
                save_contract(export_contract_from_cards(fixture_rows + [extra_v1]), contract_dir)
                v1_demo = service.demo_decks()
                self.assertEqual(v1_demo['catalog']['source'], 'contract')
                self.assertFalse(v1_demo['catalog']['is_fallback_fixture'])
                self.assertEqual(v1_demo['catalog']['logical_card_count'], fb['catalog']['logical_card_count'] + 1)

                # Start an active match on v1 before reloading v2
                m1 = service.create_match({'mode': 'hotseat', 'deck1': {'cards': [
                    {'card_id': '98001', 'name': '測試幻龍ex', 'count': 4},
                    {'name': '基本水能量', 'count': 56},
                ]}, 'seed': 2})
                self.assertEqual(m1['view']['phase'], 'SETUP_ACTIVE')

                # Write contract v2 -> existing service hot-reloads manifest atomically
                save_contract(export_contract_from_cards(fixture_rows + [extra_v1, extra_v2]), contract_dir)
                v2_demo = service.demo_decks()
                self.assertEqual(v2_demo['catalog']['source'], 'contract')
                self.assertEqual(v2_demo['catalog']['logical_card_count'], v1_demo['catalog']['logical_card_count'] + 1)
                m2 = service.create_match({'mode': 'hotseat', 'deck1': {'cards': [
                    {'card_id': '98002', 'name': '測試烈炎ex', 'count': 4},
                    {'name': '基本火能量', 'count': 56},
                ]}, 'seed': 3})
                self.assertEqual(m2['view']['phase'], 'SETUP_ACTIVE')

                # In-progress match from v1 continues cleanly with its snapshot engine
                m1_next = service.apply_action(m1['match_id'], {'player_id': 'P1', 'command': reply(m1)})
                self.assertEqual(m1_next['view']['version'], 1)

                # Corrupt manifest -> keeps valid v2 catalog and logs warning once
                (contract_dir / 'cards-manifest.json').write_text('{bad json', encoding='utf-8')
                with self.assertLogs(api.__name__, level='WARNING'):
                    after_bad = service.demo_decks()
                self.assertEqual(after_bad['catalog']['source'], 'contract')
                self.assertEqual(after_bad['catalog']['logical_card_count'], v2_demo['catalog']['logical_card_count'])

    def test_configured_contract_precedes_workspace_and_bad_contract_falls_back(self):
        catalog = CardCatalog.from_real_cards_json(api.FIXTURE)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, PTCG_BATTLE_CONTRACT_DIR=tmp), \
                patch.object(api, 'CONTRACT_DIRS', (ROOT,)):
            with patch.object(CardCatalog, 'from_contract_dir', return_value=catalog) as load:
                self.assertIs(api.BattleMatchService().engine.catalog, catalog)
                load.assert_called_once_with(Path(tmp))
            with patch.object(CardCatalog, 'from_contract_dir', side_effect=[ValueError('bad manifest'), catalog]) as load, \
                    self.assertLogs(api.__name__, level='WARNING'):
                self.assertIs(api.BattleMatchService().engine.catalog, catalog)
                self.assertEqual([call.args[0] for call in load.call_args_list], [Path(tmp), ROOT])

    def test_bounded_store_prefers_finished_then_least_recently_used(self):
        service = api.BattleMatchService(max_matches=2)
        first, finished = [service.create_match({})['match_id'] for _ in range(2)]
        service.apply_action(finished, {'player_id': 'P1', 'command': {'type': 'CONCEDE'}})
        third = service.create_match({})['match_id']
        self.assertEqual(service.get_match(first)['match_id'], first)
        service.create_match({})
        for removed in (finished, third):
            with self.assertRaises(api.BattleError) as err:
                service.get_match(removed)
            self.assertEqual(err.exception.code, 'not_found')
        self.assertEqual(service.get_match(first)['view']['version'], 0)

    def test_concurrent_duplicate_actions_commit_only_one_transition(self):
        service = api.BattleMatchService()
        state = service.create_match({'seed': 3})
        body = {'player_id': 'P1', 'command': reply(state), 'version': 0}

        def submit(_):
            try:
                return service.apply_action(state['match_id'], body)['view']['version']
            except api.BattleError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(submit, range(6)))
        self.assertCountEqual(results, [2] + ['stale_version'] * 5)
        self.assertEqual(service.get_match(state['match_id'])['view']['version'], 2)

    def test_no_framework_or_database_import_required(self):
        subprocess.run([sys.executable, '-E', '-S', '-c',
                        'import sys; from backend.battle_api import BattleMatchService; '
                        'assert BattleMatchService().create_match({})["mode"] == "pve"; '
                        'assert not {"flask", "psycopg2", "database", "backend.database"} & sys.modules.keys()'],
                       cwd=ROOT, check=True)


class BlueprintTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = api.BattleMatchService()
        cls.dispatch = staticmethod(client(cls.service))

    def call(self, method, url, body=None, status=200):
        data, code, headers = self.dispatch(method, url, body)
        self.assertEqual(code, status, data)
        if url.startswith(BASE):
            self.assertEqual(headers['Cache-Control'], 'no-store')
        if status >= 400:
            self.assertFalse(data['ok'])
            self.assertRegex(data['error'], r'[\u4e00-\u9fff]')
            self.assertTrue(data['errors'])
            self.assertNotIn('view', data)
        return data

    def create(self, **body):
        data = self.call('POST', MATCHES, {'seed': 3, **body})
        self.path = MATCHES + '/' + data['match_id']
        self.assertTrue({'mode', 'viewer_player_id', 'view', 'legal_actions', 'events', 'bot_steps', 'status'} <= data.keys())
        return data

    def act(self, command, player='P1', status=200, **extra):
        return self.call('POST', self.path + '/actions', {'player_id': player, 'command': command, **extra}, status)

    def check_secrets(self, data, viewer):
        self.assertEqual(data['viewer_player_id'], viewer)
        view = data['view']
        private = {'command_log', 'seed', 'rng_state', 'effect_queue', 'turn_flags', 'initial_decks', 'replay'}
        self.assertFalse(private.intersection(view.keys() | data.keys()))
        raw = json.dumps(data)
        # Compare actual instance IDs against the *entire* response, including
        # legal_actions, prompt options, bot_steps and the public event delta.
        state = self.service._matches[data['match_id']].state
        for pid, player in state.players.items():
            public = view['players'][pid]
            self.assertNotIn('deck', public)
            self.assertNotIn('prizes', public)
            self.assertEqual('hand' in public, pid == viewer)
            self.assertEqual(public['hand_count'], len(player.hand))
            if pid != viewer:
                for card in player.hand + player.deck + player.prizes:
                    self.assertNotIn(f'"{card.instance_id}"', raw)
        if state.pending_prompt and state.pending_prompt.player_id != viewer:
            self.assertEqual(set(view['pending_prompt']), {'prompt_type', 'player_id'})
            self.assertEqual(data['legal_actions'], [])
        if viewer is None:
            self.assertFalse(data['legal_actions'])

    def test_demo_decks_are_legal_builder_inputs_with_catalog_stats(self):
        result = self.call('GET', BASE + '/demo-decks')
        catalog = self.service.engine.catalog
        meta = self.service.catalog_meta
        self.assertEqual(result['catalog'], {
            'logical_card_count': len(catalog.core),
            'printing_count': len(catalog.printings),
            'schema_version': 'ptcg-hub-v1',
            'source': meta['source'],
            'is_fallback_fixture': meta['is_fallback_fixture'],
        })
        self.assertEqual([d['name'] for d in result['decks']], list(DEMO_DECK_NAMES))
        for deck in result['decks']:
            self.assertRegex(deck['name'], r'[\u4e00-\u9fff]')
            self.assertEqual(deck['card_count'], 60)
            self.assertEqual(sum(e.count for e in adapt_deck_builder_payload(deck, catalog)), 60)
        a, b = result['decks']
        self.create(mode='hotseat', deck1={'demo_id': b['demo_id']}, deck2={'demo_id': a['demo_id']})
        replay = self.call('GET', self.path + '/replay')['replay']
        for pid, deck in [('P1', b), ('P2', a)]:
            self.assertEqual(replay['decks'][pid], [e.to_dict() for e in adapt_deck_builder_payload(deck, catalog)])

    def test_import_builder_array_and_text_with_image_stem(self):
        catalog = self.service.engine.catalog
        pid = catalog.default_printing_id('pokemon::皮卡丘ex::hp190::286da2f7fd8a3726')
        printing = catalog.get_printing(pid)
        rows = [{'card_id': int(printing['legacy_card_id']), 'uniqueId': i} for i in range(4)]
        rows += [{'name': '基本水能量'}] * 56
        text = f"皮卡丘ex ({Path(printing['image_url']).stem}) 4張\n基本水能量 56張"
        self.create(mode='hotseat', deck1={'cards': rows}, deck2={'deck_text': text})
        decks = self.call('GET', self.path + '/replay')['replay']['decks']
        self.assertEqual(decks['P1'], decks['P2'])
        self.assertEqual(decks['P1'][0]['printing_id'], pid)
        self.assertEqual([e['count'] for e in decks['P1']], [4, 56])

    def test_both_invalid_decks_report_localized_machine_readable_errors(self):
        data = self.call('POST', MATCHES, {'deck1': {'cards': [{'name': '波波', 'count': 4}]},
                         'deck2': {'deck_text': '小火龍 5張\n基本火能量 55張'}}, 400)
        self.assertEqual(data['code'], 'deck_validation')
        self.assertEqual([(e['field'], e['code']) for e in data['errors']],
                         [('deck1', 'deck_size'), ('deck2', 'copy_limit')])
        for e in data['errors']:
            self.assertRegex(e['message'], r'[\u4e00-\u9fff]')
        for spec in ({'demo_id': 'missing'}, {'cards': None}, {'cards': [{'card_id': 'missing'}]},
                     {'deck_text': '基本火能量 60張'}, {'deck_text': '無法辨識'}, {}, None):
            with self.subTest(spec=spec):
                self.call('POST', MATCHES, {'deck1': spec}, 400)

    def test_pve_human_setup_main_actions_auto_bot_and_private_views(self):
        data = self.create(mode='pve')
        self.assertEqual(data['bot_steps'], 0)
        self.call('GET', self.path + '?viewer=P2', status=403)
        self.act({'type': 'CONCEDE'}, 'P2', 403)
        self.act({'type': 'PASS_TURN'}, status=400)
        self.act({**reply(data), 'selection': []}, status=400)
        self.assertEqual(self.call('GET', self.path)['view']['version'], 0)
        for kind in ('CHOOSE_INITIAL_ACTIVE', 'CHOOSE_INITIAL_BENCH'):
            self.check_secrets(data, 'P1')
            self.check_secrets(self.call('GET', self.path + '?viewer=spectator'), None)
            self.assertEqual(data['view']['pending_prompt']['prompt_type'], kind)
            data = self.act(reply(data))
            self.assertGreater(data['bot_steps'], 0)
        self.assertEqual(data['view']['phase'], 'MAIN')
        self.assertEqual(data['view']['players']['P2']['prize_count'], 6)
        self.check_secrets(data, 'P1')
        for kind in ('ATTACH_ENERGY', 'PASS_TURN'):
            command = next(a for a in data['legal_actions'] if a['type'] == kind)
            data = self.act(command, auto_step_bot=True)
            self.assertEqual(data['events'][0]['type'], kind)
            self.check_secrets(data, 'P1')
        self.assertGreater(data['bot_steps'], 0)
        self.assertEqual(data['view']['turn_number'], 3)
        self.assertEqual(data['status']['waiting_for'], 'P1')
        self.check_secrets(self.call('GET', self.path + '?viewer=spectator'), None)
        self.call('GET', self.path + '?viewer=P2', status=403)

    def test_private_hand_cost_and_deck_search_never_leak_to_spectator(self):
        data = self.create()
        for _ in range(2):
            data = self.act(reply(data))
        card = next(c for c in data['view']['players']['P1']['hand'] if c['name'] == '高級球')
        data = self.act(next(a for a in data['legal_actions'] if a.get('card_id') == card['instance_id']))
        for zone in ('hand', 'deck'):
            prompt = data['view']['pending_prompt']
            self.assertEqual(prompt['prompt_type'], 'CHOOSE_CARDS')
            self.assertEqual(prompt['metadata']['zone'], zone)
            self.assertTrue(prompt['options'][0]['card']['name'])
            self.check_secrets(data, 'P1')
            self.check_secrets(self.call('GET', self.path + '?viewer=spectator'), None)
            data = self.act(reply(data))
        public = self.call('GET', self.path + '?viewer=spectator')['view']
        self.assertIn('高級球', [c['name'] for c in public['players']['P1']['discard']])

    def test_bot_first_and_manual_step_stop_at_human_prompt(self):
        auto = self.create(first_player='P2')
        self.assertEqual((auto['bot_steps'], auto['status']['waiting_for']), (1, 'P1'))
        data = self.create(first_player='P2', auto_step_bot=False)
        self.assertTrue(data['status']['bot_pending'])
        self.check_secrets(data, 'P1')
        data = self.call('POST', self.path + '/bot-step', {'max_steps': 200})
        self.assertEqual(data['bot_steps'], 1)
        self.check_secrets(data, 'P1')
        self.assertEqual(self.call('POST', self.path + '/bot-step')['bot_steps'], 0)
        data = self.act(reply(data), auto_step_bot=False)
        self.assertEqual((data['bot_steps'], data['status']['waiting_for']), (0, 'P2'))
        self.check_secrets(data, 'P1')

    def test_pve_replay_requires_game_over(self):
        self.create()
        for suffix in ('', '?viewer=P2', '?viewer=spectator'):
            self.call('GET', self.path + '/replay' + suffix, status=403)
        data = self.act({'type': 'CONCEDE'})
        self.assertEqual((data['view']['phase'], data['view']['winner']), ('GAME_OVER', 'P2'))
        self.check_secrets(data, 'P1')
        self.call('GET', self.path + '?viewer=P2', status=403)
        export = self.call('GET', self.path + '/replay')
        self.assertEqual(export['state_hash'], export['replay']['expected_hash'])
        self.assertTrue(self.call('POST', VERIFY, {'replay': export['replay']})['verified_hash_match'])

    def test_hotseat_perspectives_isolate_hand_and_prompts(self):
        data = self.create(mode='hotseat')
        for viewer in ('P1', 'P2', 'spectator'):
            self.check_secrets(self.call('GET', self.path + '?viewer=' + viewer), None if viewer == 'spectator' else viewer)
        data = self.act(reply(data))
        self.assertEqual(data['bot_steps'], 0)
        self.check_secrets(data, 'P1')
        p2 = self.call('GET', self.path + '?viewer=P2')
        self.check_secrets(p2, 'P2')
        self.check_secrets(self.act(reply(p2), 'P2'), 'P2')
        self.check_secrets(self.call('GET', self.path + '?viewer=spectator'), None)
        self.call('GET', self.path + '?viewer=other', status=400)
        self.call('POST', self.path + '/bot-step', {}, 400)

    def test_bot_exhibition_to_game_over_export_verify_and_detect_tampering(self):
        data = self.create(mode='bot_vs_bot')
        self.check_secrets(data, None)
        for player in ('P1', 'P2'):
            self.act({'type': 'CONCEDE'}, player, 403)
        self.assertEqual(self.call('GET', self.path + '/replay')['replay']['commands'], [])
        data = self.call('POST', self.path + '/bot-step', {})
        self.assertEqual(data['bot_steps'], 1)
        steps = 1
        for _ in range(30):
            data = self.call('POST', self.path + '/bot-step', {'max_steps': 16})
            self.check_secrets(data, None)
            self.assertTrue(1 <= data['bot_steps'] <= 16)
            steps += data['bot_steps']
            if data['view']['phase'] == 'GAME_OVER':
                break
        self.assertEqual(data['view']['phase'], 'GAME_OVER')
        self.assertIn(data['view']['winner'], ('P1', 'P2'))
        export = self.call('GET', self.path + '/replay')
        replay = export['replay']
        body = {'replay': replay, 'expected_state_hash': export['state_hash']}
        verified = self.call('POST', VERIFY, body)
        self.assertTrue(verified['ok'] and verified['verified_hash_match'])
        self.assertEqual(verified['command_count'], steps)
        self.assertEqual(verified['state_hash'], export['state_hash'])
        for key in ('turn_number', 'phase', 'winner', 'win_reason'):
            self.assertEqual(verified[key], data['view'][key])
        replay['commands'][0]['command']['selection'] = ['not-an-option']
        self.call('POST', VERIFY, body, 400)

    def test_malformed_requests_bounds_and_hash_mismatch(self):
        for body in ([], {'mode': ['bad']}, {'seed': True}, {'max_bot_steps': '2'}, {'auto_step_bot': 1}):
            self.call('POST', MATCHES, body, 400)
        self.call('GET', MATCHES + '/missing', status=404)
        self.create(mode='bot_vs_bot')
        for count in (0, -1, 201, True, 2.5, None):
            self.call('POST', self.path + '/bot-step', {'max_steps': count}, 400)
        replay = self.call('GET', self.path + '/replay')['replay']
        result = self.call('POST', VERIFY, {'replay': replay, 'expected_state_hash': '0' * 64})
        self.assertFalse(result['ok'] or result['verified_hash_match'])
        for bad in ([], None, {}, {**replay, 'commands': [None]}, {**replay, 'expected_hash': 'bad'}):
            self.call('POST', VERIFY, {'replay': bad}, 400)

    def test_page_navigation_local_assets_and_all_prompt_types(self):
        html = self.call('GET', '/battle')
        self.assertIn('對戰沙盒', html)
        self.assertNotRegex(html, r'(?:src|href)=["\'](?:https?:)?//')
        for asset in ('/js/vendor/tailwind-3.4.17.js', '/js/tailwind-config.js', '/css/style.css',
                      '/css/battle.css', '/js/battle_client.js'):
            self.assertIn(f'"{asset}"', html)
            self.assertTrue(self.call('GET', asset))
        header = (FRONT / 'html/partials/header.html').read_text()
        self.assertIn('href="/battle"', header)
        self.assertIn('對戰沙盒', header)
        js = (FRONT / 'js/battle_client.js').read_text()
        for prompt in PromptType:
            self.assertIn(prompt.value, js)
        self.assertNotIn('innerHTML', js)
        self.assertNotIn('https://', js)
        subprocess.run(['node', '--check', 'frontend/js/battle_client.js'], cwd=ROOT, check=True)


class AppWiringTests(unittest.TestCase):
    def test_app_registers_one_battle_blueprint_and_python_compiles(self):
        app = Mock()
        bp, main = object(), object()
        stubs = {'flask': SimpleNamespace(Flask=lambda *a, **k: app, request=None,
                                               Response=Mock(), abort=Mock(), send_file=Mock()),
                 'flask_login': SimpleNamespace(LoginManager=Mock()),
                 'routes': SimpleNamespace(main_bp=main), 'models': SimpleNamespace(User=None),
                 'battle_api': SimpleNamespace(battle_bp=bp), 'database': Mock(), 'config': Mock(FLASK_DEBUG=True)}
        with patch.dict(sys.modules, stubs), patch.object(sys, 'path', sys.path.copy()), \
                patch.dict(os.environ, WERKZEUG_RUN_MAIN='false'):
            app.config = {}
            spec = spec_from_file_location('sandbox_app', ROOT / 'backend/app.py')
            spec.loader.exec_module(module_from_spec(spec))
        self.assertEqual([call.args[0] for call in app.register_blueprint.call_args_list], [main, bp])
        self.assertNotIn("@main_bp.route('/battle')", (ROOT / 'backend/routes.py').read_text())
        with tempfile.TemporaryDirectory() as tmp:
            for filename in ('battle_api.py', 'app.py', 'routes.py'):
                py_compile.compile(str(ROOT / 'backend' / filename), cfile=str(Path(tmp) / (filename + 'c')), doraise=True)


if __name__ == '__main__':
    unittest.main()
