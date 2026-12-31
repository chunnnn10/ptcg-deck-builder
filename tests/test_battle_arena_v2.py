"""Battle Arena v2 verification tests:
- Real TW card artwork URLs + remote official fallback + full inspection metadata
- Real-time damage preview (weakness, resistance, tools, scaling, KO detection, purity)
- Structured Traditional Chinese battle events & secret isolation
- Solo practice mode & builder deck card_id->name graceful fallback
- GET /api/battle/workspace-decks & /api/battle/public-decks (offline + real PG16)
- Pure stdlib python3 -S import & py_compile guarantees
- Frontend hygiene, Battle Bridge Node VM behavioral test & HTML container checks
"""
from __future__ import annotations

from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from backend import battle_api as api
from backend.battle_engine import (
    BattleEngine,
    CardCatalog,
    CardInstance,
    MatchState,
    Phase,
    PlayerState,
    PokemonInPlay,
    PromptType,
    build_demo_decks,
    estimate_attack_damage,
    resolve_image_urls,
    state_hash,
)

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / 'backend'
FRONT = ROOT / 'frontend'
FIXTURE = ROOT / 'backend/eval/fixtures/real_cards.json'
ZARD = 'pokemon::噴火龍ex::hp330::3798a47c7f91baaf'
PIKA_TERA = 'pokemon::皮卡丘ex::hp200::703825386275a20a'


def setUpModule():
    # The PG tests import the real database and its service graph lazily. Do
    # not let them (including attributes cached on the services package) leak
    # into later offline suites that supply their own Flask/DB boundaries.
    unittest.enterModuleContext(patch.dict(sys.modules))
    for key in tuple(sys.modules):
        if key == 'services' or key.startswith('services.'):
            del sys.modules[key]


def _find_pg_bin() -> Path | None:
    for candidate in (shutil.which('initdb'), '/usr/lib/postgresql/16/bin/initdb'):
        if candidate and Path(candidate).is_file():
            return Path(candidate).parent
    return None


class BattleEngineV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cat = CardCatalog.from_real_cards_json(FIXTURE)
        cls.demos = build_demo_decks(cls.cat)
        cls.cat = cls.cat.with_supplemental_cards({
            'v2_fire': {
                'name': '測試炎龍', 'supertype': 'pokemon', 'hp': 220, 'retreat_cost': 2, 'types': ['Fire'],
                'attacks': [
                    {'name': '烈焰衝擊', 'cost': ['Fire', 'Colorless'], 'damage': 100},
                    {'name': '硬幣連擊', 'cost': ['Colorless'], 'damage': '40+',
                     'effect': '擲1次硬幣若為正面，則增加40點傷害。'},
                ],
            },
            'v2_grass': {
                'name': '測試草獸', 'supertype': 'pokemon', 'hp': 190, 'types': ['Grass'],
                'weaknesses': [{'type': 'Fire', 'value': '×2'}],
            },
            'v2_water': {
                'name': '測試水盾', 'supertype': 'pokemon', 'hp': 210, 'types': ['Water'],
                'resistances': [{'type': 'Fire', 'value': '-30'}],
            },
            'v2_ex_target': {
                'name': '測試對手ex', 'supertype': 'pokemon', 'hp': 150, 'types': ['Colorless'],
                'rule_boxes': ['ex'],
            },
        })
        cls.engine = BattleEngine(cls.cat)

    def _card(self, key_or_name: str, owner: str = 'P1', seq: int = 1) -> CardInstance:
        key = key_or_name if key_or_name in self.cat.core else self.cat.resolve_by_name(key_or_name)
        return CardInstance(f'v2-{owner}-{seq}', key, self.cat.default_printing_id(key), owner)

    def _mon(self, key_or_name: str, owner: str = 'P1', seq: int = 1, energies=(), tools=()) -> PokemonInPlay:
        c = self._card(key_or_name, owner, seq)
        return PokemonInPlay(
            c.instance_id,
            [c],
            [self._card(e, owner, seq * 100 + i) for i, e in enumerate(energies, 1)],
            [self._card(t, owner, seq * 200 + i) for i, t in enumerate(tools, 1)],
        )

    def _board(self, p1_active: str, p2_active: str, p1_energies=(), p1_tools=()) -> MatchState:
        p1 = PlayerState(
            'P1', '玩家 1',
            deck=[self._card('基本火能量', 'P1', 50 + i) for i in range(10)],
            active=self._mon(p1_active, 'P1', 1, p1_energies, p1_tools),
            bench=[self._mon('小火龍', 'P1', 2)],
            prizes=[self._card('基本火能量', 'P1', 80 + i) for i in range(6)],
        )
        p2 = PlayerState(
            'P2', '電腦 2',
            deck=[self._card('基本水能量', 'P2', 50 + i) for i in range(10)],
            active=self._mon(p2_active, 'P2', 3),
            bench=[self._mon('波波', 'P2', 4)],
            prizes=[self._card('基本水能量', 'P2', 80 + i) for i in range(6)],
        )
        return MatchState('v2-match', 7, 7, 3, 'P1', 'P1', Phase.MAIN, {'P1': p1, 'P2': p2})

    def test_catalog_and_projected_cards_include_image_urls_and_full_metadata(self):
        local_url, remote_url = self.cat.image_urls('tw:10064')
        self.assertEqual(local_url, '/images/tw00010064.png')
        self.assertEqual(remote_url, 'https://asia.pokemon-card.com/tw/card-img/tw00010064.png')
        self.assertEqual(resolve_image_urls({'legacy_card_id': '10732', 'region': 'tw'}),
                         ('/images/tw00010732.png', 'https://asia.pokemon-card.com/tw/card-img/tw00010732.png'))
        self.assertEqual(resolve_image_urls({'image_url': 'https://asia.pokemon-card.com/tw/card-img/tw00019323.png'}),
                         ('https://asia.pokemon-card.com/tw/card-img/tw00019323.png',
                          'https://asia.pokemon-card.com/tw/card-img/tw00019323.png'))

        state = self._board(ZARD, 'v2_grass', p1_energies=('基本火能量', '基本火能量'))
        state.players['P1'].hand = [self._card('高級球', 'P1', 901), self._card('基本火能量', 'P1', 902)]
        view = self.engine.project_view(state, 'P1')

        zard_card = view['players']['P1']['active']['card']
        self.assertEqual(zard_card['name'], '噴火龍ex')
        self.assertEqual(zard_card['image_url'], '/images/tw00010732.png')
        self.assertEqual(zard_card['remote_image_url'], 'https://asia.pokemon-card.com/tw/card-img/tw00010732.png')
        self.assertEqual(zard_card['hp'], 330)
        self.assertEqual(zard_card['stage'], 'Stage 2')
        self.assertEqual(zard_card['evolves_from_name'], '火恐龍')
        self.assertTrue(zard_card['weaknesses'])
        self.assertEqual(zard_card['set_code'], 'SVTL')
        self.assertEqual(zard_card['set_number'], '006/021')
        self.assertEqual(zard_card['prize_value'], 2)
        self.assertEqual(zard_card['abilities'][0]['name'], '煉獄支配')
        self.assertTrue(zard_card['abilities'][0]['effect'])
        self.assertEqual(zard_card['attacks'][0]['name'], '燃燒黑暗')
        self.assertEqual(zard_card['attacks'][0]['energy_cost'], ['Fire', 'Fire'])
        self.assertFalse(zard_card['is_synthetic'])

        hand_by_name = {c['name']: c for c in view['players']['P1']['hand']}
        self.assertEqual(hand_by_name['高級球']['remote_image_url'], 'https://asia.pokemon-card.com/tw/card-img/tw00010064.png')
        self.assertTrue(hand_by_name['基本火能量']['is_basic_energy'])
        self.assertEqual(hand_by_name['基本火能量']['energy_types'], ['Fire'])
        self.assertTrue(hand_by_name['基本火能量']['is_synthetic'])

    def test_damage_preview_weakness_resistance_tools_ko_and_purity(self):
        # 1. Weakness x2 + KO (100 * 2 = 200 >= 190 HP)
        s_weak = self._board('v2_fire', 'v2_grass', p1_energies=('基本火能量', '基本火能量'))
        before = state_hash(s_weak)
        view_weak = self.engine.project_view(s_weak, 'P1')
        self.assertEqual(state_hash(s_weak), before)  # pure projection never touches RNG/state
        dp_weak = view_weak['players']['P1']['active']['card']['attacks'][0]['damage_preview']
        self.assertEqual(dp_weak['base_damage'], 100)
        self.assertEqual(dp_weak['estimated_damage'], 200)
        self.assertEqual(dp_weak['weakness_applied'], '×2')
        self.assertEqual(dp_weak['resistance_applied'], '')
        self.assertTrue(dp_weak['will_ko'])
        self.assertTrue(dp_weak['energy_ready'])
        self.assertTrue(dp_weak['can_use'])

        # Coin-flip attack stays variable & does not mutate RNG
        dp_coin = view_weak['players']['P1']['active']['card']['attacks'][1]['damage_preview']
        self.assertTrue(dp_coin['is_variable'])
        self.assertIn('擲硬幣', dp_coin['modifier_text'])
        self.assertEqual(state_hash(s_weak), before)

        # 2. Resistance -30 (100 - 30 = 70 < 210 HP, no KO)
        s_res = self._board('v2_fire', 'v2_water', p1_energies=('基本火能量', '基本火能量'))
        dp_res = estimate_attack_damage(s_res, self.cat, 'P1', 0)
        self.assertEqual(dp_res['estimated_damage'], 70)
        self.assertEqual(dp_res['resistance_applied'], '-30')
        self.assertEqual(dp_res['weakness_applied'], '')
        self.assertFalse(dp_res['will_ko'])

        # 3. Maximum Belt (+50 vs ex) -> 100 + 50 = 150 >= 150 HP -> will_ko!
        s_belt = self._board('v2_fire', 'v2_ex_target', p1_energies=('基本火能量', '基本火能量'), p1_tools=('極限腰帶',))
        dp_belt = estimate_attack_damage(s_belt, self.cat, 'P1', 0)
        self.assertEqual(dp_belt['estimated_damage'], 150)
        self.assertIn('極限腰帶', dp_belt['modifier_text'])
        self.assertTrue(dp_belt['will_ko'])

        # 4. Charizard ex Burning Darkness prize scaling (180 + 30*2 = 240)
        s_zard = self._board(ZARD, 'v2_water', p1_energies=('基本火能量', '基本火能量'))
        s_zard.players['P2'].prizes_taken = 2
        dp_zard = estimate_attack_damage(s_zard, self.cat, 'P1', 0)
        self.assertEqual(dp_zard['base_damage'], 180)
        self.assertEqual(dp_zard['bonus_damage'], 60)
        self.assertEqual(dp_zard['estimated_damage'], 240)
        self.assertTrue(dp_zard['will_ko'])

        # 5. Pikachu ex Resolute Heart at full HP prevents OHKO
        s_pika = self._board(ZARD, PIKA_TERA, p1_energies=('基本火能量', '基本火能量'))
        s_pika.players['P2'].prizes_taken = 2
        dp_pika = estimate_attack_damage(s_pika, self.cat, 'P1', 0)
        self.assertEqual(dp_pika['estimated_damage'], 190)
        self.assertFalse(dp_pika['will_ko'])
        self.assertIn('勤奮之心', dp_pika['modifier_text'])

    def test_rich_events_and_solo_practice_mode(self):
        service = api.BattleMatchService()
        data = service.create_match({'mode': 'solo_practice', 'seed': 3, 'auto_step_bot': True})
        self.assertEqual(data['mode'], 'solo_practice')
        self.assertEqual(data['view']['players']['P2']['name'], '訓練假人')

        # Complete setup prompts for P1
        for _ in range(3):
            if data['view']['phase'] == 'MAIN':
                break
            prompt = data['legal_actions'][0]
            data = service.apply_action(data['match_id'], {
                'player_id': 'P1',
                'command': {
                    'type': 'RESPOND_PROMPT',
                    'prompt_id': prompt['prompt_id'],
                    'selection': [o['id'] for o in prompt['options'][:prompt['min_select']]],
                },
            })
        self.assertEqual(data['view']['phase'], 'MAIN')
        self.assertEqual(data['status']['waiting_for'], 'P1')

        # Attach energy and pass turn -> P2 dummy passes straight back to P1
        attach = next(a for a in data['legal_actions'] if a['type'] == 'ATTACH_ENERGY')
        data = service.apply_action(data['match_id'], {'player_id': 'P1', 'command': attach})
        ev0 = data['events'][0]
        self.assertEqual(ev0['category'], 'attach_energy')
        self.assertTrue(ev0['card_name'])
        self.assertTrue(ev0['target_name'])
        self.assertRegex(ev0['text_zh'], r'附於')
        self.assertIn('recent_events', data['view'])

        data = service.apply_action(data['match_id'], {'player_id': 'P1', 'command': {'type': 'PASS_TURN'}})
        self.assertEqual(data['view']['turn_number'], 3)
        self.assertEqual(data['status']['waiting_for'], 'P1')
        # Solo practice allows replay export before game over
        replay = service.get_replay(data['match_id'])
        self.assertIn('replay', replay)

    def test_demo_decks_include_cover_art_and_key_cards(self):
        service = api.BattleMatchService()
        res = service.demo_decks()
        self.assertEqual(len(res['decks']), 2)
        with patch.dict(os.environ, PTCG_BATTLE_REMOTE_ART='0'):
            offline = service.demo_decks()
        self.assertEqual(offline['art_sources'], {'local': (ROOT / 'data/images').is_dir(), 'remote': False})
        self.assertEqual(offline['decks'], res['decks'])
        for d in res['decks']:
            self.assertTrue(d['description'])
            self.assertTrue(d['cover_image_url'])
            self.assertTrue(d['cover_remote_image_url'].startswith('https://asia.pokemon-card.com/tw/card-img/'))
            self.assertGreaterEqual(len(d['key_cards']), 3)

    def test_builder_payload_unknown_card_id_falls_back_to_known_name(self):
        service = api.BattleMatchService()
        # Unknown card_id with known Traditional Chinese name should gracefully resolve by name
        deck = [
            {'card_id': '999999', 'name': '小火龍', 'count': 4},
            {'card_id': '999998', 'name': '基本火能量', 'count': 56},
        ]
        res = service.create_match({'mode': 'hotseat', 'deck1': {'cards': deck}, 'seed': 1})
        self.assertEqual(res['view']['phase'], 'SETUP_ACTIVE')


class WorkspaceDecksApiOfflineTests(unittest.TestCase):
    def test_workspace_and_public_decks_safe_when_unauthenticated_and_offline(self):
        from flask import Flask
        app = Flask(__name__)
        app.testing = True
        app.register_blueprint(api.create_battle_blueprint(api.BattleMatchService()))
        client = app.test_client()

        ws_resp = client.get('/api/battle/workspace-decks')
        self.assertEqual(ws_resp.status_code, 200)
        self.assertEqual(ws_resp.headers['Cache-Control'], 'no-store')
        self.assertEqual(ws_resp.get_json(), {'authenticated': False, 'username': None, 'decks': []})

        pub_resp = client.get('/api/battle/public-decks')
        self.assertEqual(pub_resp.status_code, 200)
        self.assertIn('decks', pub_resp.get_json())
        self.assertIsInstance(pub_resp.get_json()['decks'], list)


@unittest.skipUnless(_find_pg_bin() and importlib.util.find_spec('psycopg2'), 'PostgreSQL 16 + psycopg2 required')
class WorkspaceDecksPostgres16Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pg_bin = _find_pg_bin()
        cls.tmpdir = tempfile.TemporaryDirectory(prefix='ptcg-battle-v2-pg-')
        cls.data_dir = Path(cls.tmpdir.name) / 'data'
        cls.sock_dir = Path(cls.tmpdir.name) / 'sock'
        cls.sock_dir.mkdir()
        subprocess.run([str(pg_bin / 'initdb'), '-D', str(cls.data_dir), '-A', 'trust', '-U', 'postgres'],
                       check=True, capture_output=True)
        subprocess.run(
            [str(pg_bin / 'pg_ctl'), '-D', str(cls.data_dir), '-l', str(Path(cls.tmpdir.name) / 'pg.log'),
             '-o', f"-k {cls.sock_dir} -h ''", 'start'],
            check=True, capture_output=True,
        )
        cls.pg_bin = pg_bin
        cls.dsn = f'dbname=postgres user=postgres host={cls.sock_dir}'

        cls._orig_path = sys.path.copy()
        if str(BACKEND) not in sys.path:
            sys.path.insert(0, str(BACKEND))
        cls._env_patch = patch.dict(os.environ, DATABASE_URL=cls.dsn,
                                    SECRET_KEY='test_v2_secret_key_0123456789_ABCDEFGHIJ',
                                    SECURITY_PASSWORD_SALT='test_v2_salt_0123456789_ABCDEFGHIJKLMNO')
        cls._env_patch.start()

        import config, database
        cls._cfg_patch = patch.object(config, 'DATABASE_URL', cls.dsn)
        cls._cfg_patch.start()
        cls.config = config
        cls.database = database
        database.init_db()

    @classmethod
    def tearDownClass(cls):
        cls._cfg_patch.stop()
        cls._env_patch.stop()
        sys.path[:] = cls._orig_path
        subprocess.run([str(cls.pg_bin / 'pg_ctl'), '-D', str(cls.data_dir), '-m', 'immediate', 'stop'],
                       capture_output=True)
        cls.tmpdir.cleanup()

    def test_authenticated_workspace_decks_reads_real_pg16_and_starts_match(self):
        from flask import Flask
        from flask_login import LoginManager, login_user
        from models import User

        user = User.create('v2trainer', 'StrongPass123!', 'v2trainer@example.com')
        self.assertIsNotNone(user)

        # Build a valid 60-card deck stored in expanded Deck Builder format (60 objects)
        ws_cards = (
            [{'card_id': '10732', 'name': '噴火龍ex', 'image_file': 'tw00010732.png', 'card_type': 'Pokémon'}] * 3
            + [{'card_id': '10064', 'name': '高級球', 'image_file': 'tw00010064.png', 'card_type': 'Trainer'}] * 4
            + [{'name': '小火龍', 'card_type': 'Pokémon'}] * 4
            + [{'name': '火恐龍', 'card_type': 'Pokémon'}] * 1
            + [{'card_id': '10522', 'name': '神奇糖果', 'image_file': 'tw00010522.png', 'card_type': 'Trainer'}] * 4
            + [{'card_id': '10072', 'name': '博士的研究', 'image_file': 'tw00010072.png', 'card_type': 'Trainer'}] * 4
            + [{'name': '基本火能量', 'card_type': 'Energy'}] * 40
        )
        ws_v2_doc = {
            'schemaVersion': 2,
            'entries': [
                {'printingId': 'tw:10732', 'qty': 3, 'card': {'card_id': '10732', 'name': '噴火龍ex', 'image_file': 'tw00010732.png', 'card_type': 'Pokémon'}},
                {'printingId': 'tw:10064', 'qty': 4, 'card': {'card_id': '10064', 'name': '高級球', 'image_file': 'tw00010064.png', 'card_type': 'Trainer'}},
                {'qty': 4, 'card': {'name': '小火龍', 'card_type': 'Pokémon'}},
                {'qty': 1, 'card': {'name': '火恐龍', 'card_type': 'Pokémon'}},
                {'printingId': 'tw:10522', 'qty': 4, 'card': {'card_id': '10522', 'name': '神奇糖果', 'image_file': 'tw00010522.png', 'card_type': 'Trainer'}},
                {'printingId': 'tw:10072', 'qty': 4, 'card': {'card_id': '10072', 'name': '博士的研究', 'image_file': 'tw00010072.png', 'card_type': 'Trainer'}},
                {'qty': 40, 'card': {'name': '基本火能量', 'card_type': 'Energy'}},
            ],
        }

        # Seed active legacy deck, active DeckV2 deck, soft-deleted workspace deck,
        # plus active and revoked public decks in PG16.
        with closing(self.database.get_db_connection()) as conn:
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO user_workspace (id, user_id, name, item_type, content, revision, card_count, deleted_at)
                VALUES
                    ('ws-active-1', %s, 'PG16 噴火龍實戰組', 'deck', %s, 1, 60, NULL),
                    ('ws-v2-1', %s, 'PG16 DeckV2 噴火龍組', 'deck', %s, 1, 60, NULL),
                    ('ws-deleted-1', %s, '已刪除牌組', 'deck', %s, 2, 60, NOW())
                """,
                (
                    user.id, json.dumps(ws_cards, ensure_ascii=False),
                    user.id, json.dumps(ws_v2_doc, ensure_ascii=False),
                    user.id, json.dumps(ws_cards, ensure_ascii=False),
                ),
            )
            cur.execute(
                """
                INSERT INTO decks (id, name, content, is_public, user_id, revoked_at)
                VALUES
                    ('PUBV21', '公開測試水雷組', %s, 1, %s, NULL),
                    ('PUBREV', '已撤銷公開組', %s, 1, %s, NOW())
                """,
                (
                    json.dumps(ws_cards, ensure_ascii=False), user.id,
                    json.dumps(ws_cards, ensure_ascii=False), user.id,
                ),
            )
            conn.commit()

        app = Flask(__name__)
        app.secret_key = 'test_v2_secret_key_0123456789_ABCDEF'
        app.testing = True
        lm = LoginManager()
        lm.init_app(app)

        @lm.user_loader
        def load_user(uid):
            return User.get(uid)

        @app.route('/_test_login')
        def _test_login():
            login_user(user)
            return {'ok': True}

        app.register_blueprint(api.create_battle_blueprint(api.BattleMatchService()))
        http = app.test_client()

        # Before login -> authenticated: False
        anon = http.get('/api/battle/workspace-decks').get_json()
        self.assertFalse(anon['authenticated'])
        self.assertEqual(anon['decks'], [])

        # Login -> reads real PG16 user_workspace and saved decks (excluding soft-deleted/revoked)
        self.assertEqual(http.get('/_test_login').status_code, 200)
        ws = http.get('/api/battle/workspace-decks').get_json()
        self.assertTrue(ws['authenticated'])
        self.assertEqual(ws['username'], 'v2trainer')
        ws_decks = {d['id']: d for d in ws['decks'] if d['source'] == 'workspace'}
        self.assertEqual(set(ws_decks.keys()), {'ws-active-1', 'ws-v2-1'})
        saved_ids = {d['id'] for d in ws['decks'] if d['source'] == 'saved_deck'}
        self.assertEqual(saved_ids, {'PUBV21'})

        deck = ws_decks['ws-active-1']
        self.assertEqual(deck['name'], 'PG16 噴火龍實戰組')
        self.assertEqual(deck['card_count'], 60)
        self.assertTrue(deck['playable'])
        self.assertEqual(deck['cover_image_url'], '/images/tw00010732.png')
        self.assertEqual(deck['cover_remote_image_url'], 'https://asia.pokemon-card.com/tw/card-img/tw00010732.png')

        v2_deck = ws_decks['ws-v2-1']
        self.assertEqual(v2_deck['name'], 'PG16 DeckV2 噴火龍組')
        self.assertEqual(v2_deck['card_count'], 60)
        self.assertTrue(v2_deck['playable'])
        self.assertEqual(v2_deck['cover_image_url'], '/images/tw00010732.png')
        self.assertEqual(v2_deck['cover_remote_image_url'], 'https://asia.pokemon-card.com/tw/card-img/tw00010732.png')

        # Public decks endpoint returns active seeded public deck only (excludes revoked)
        pub = http.get('/api/battle/public-decks').get_json()
        pub_ids = {d['id'] for d in pub['decks']}
        self.assertIn('PUBV21', pub_ids)
        self.assertNotIn('PUBREV', pub_ids)
        self.assertTrue(any(d['id'] == 'PUBV21' and d['card_count'] == 60 for d in pub['decks']))

        # Start real battles using both legacy and DeckV2 cloud deck cards directly!
        for chosen in (deck, v2_deck):
            match_resp = http.post('/api/battle/matches', json={
                'mode': 'pve',
                'deck1': {'cards': chosen['cards']},
                'deck2': {'demo_id': 'water'},
                'seed': 11,
            })
            self.assertEqual(match_resp.status_code, 200, match_resp.get_json())
            self.assertEqual(match_resp.get_json()['view']['phase'], 'SETUP_ACTIVE')


class HygieneAndBridgeTests(unittest.TestCase):
    def test_pure_stdlib_python_S_and_py_compile(self):
        subprocess.run(
            [sys.executable, '-S', '-c',
             "import sys; import backend.battle_engine; "
             "assert not {'flask', 'flask_login', 'psycopg2', 'database', 'backend.database', 'sqlite3'} & sys.modules.keys()"],
            cwd=ROOT, check=True,
        )
        subprocess.run(
            [sys.executable, '-E', '-S', '-c',
             "import sys; from backend.battle_api import BattleMatchService; "
             "assert BattleMatchService().demo_decks()['decks'][0]['cover_remote_image_url'].startswith('https://'); "
             "assert not {'flask', 'flask_login', 'psycopg2', 'database', 'backend.database'} & sys.modules.keys()"],
            cwd=ROOT, check=True,
        )
        with tempfile.TemporaryDirectory() as tmp:
            for p in [BACKEND / 'battle_api.py', *(BACKEND / 'battle_engine').glob('*.py')]:
                py_compile.compile(str(p), cfile=str(Path(tmp) / (p.name + 'c')), doraise=True)

    def test_frontend_static_integrity_and_bridge_markup(self):
        node = shutil.which('node')
        self.assertIsNotNone(node)
        subprocess.run([node, '--check', 'frontend/js/battle_client.js', 'frontend/js/battle_bridge.js'],
                       cwd=ROOT, check=True)

        battle_html = (FRONT / 'html/battle.html').read_text(encoding='utf-8')
        self.assertNotRegex(battle_html, r'(?:src|href)=["\'](?:https?:)?//')
        for marker in ('id="bridge-banner"', 'id="source-tabs-1"', 'id="source-tabs-2"',
                       'id="action-dock"', 'id="inspector-content"', 'id="turn-banner"',
                       'id="ai-bubble"', 'id="speed-control"', 'value="solo_practice"',
                       'id="card-back-motif"'):
            self.assertIn(marker, battle_html)

        client_js = (FRONT / 'js/battle_client.js').read_text(encoding='utf-8')
        self.assertNotIn('innerHTML', client_js)
        self.assertNotIn('https://', client_js)
        for p in PromptType:
            self.assertIn(p.value, client_js)

        header_html = (FRONT / 'html/partials/header.html').read_text(encoding='utf-8')
        self.assertIn('id="btn-send-to-battle"', header_html)
        self.assertIn('用此牌組對戰', header_html)
        self.assertIn('href="/battle"', header_html)
        self.assertIn('對戰沙盒', header_html)
        # Ensure CSP compliance: no inline onclick attribute on the battle bridge button
        self.assertNotRegex(header_html, r'btn-send-to-battle[^>]*onclick=')

        index_html = (FRONT / 'html/index.html').read_text(encoding='utf-8')
        self.assertIn('battle_bridge.js', index_html)

        bridge_js = (FRONT / 'js/battle_bridge.js').read_text(encoding='utf-8')
        self.assertNotIn('innerHTML', bridge_js)

    def test_battle_bridge_behavior_in_node(self):
        node = shutil.which('node')
        self.assertIsNotNone(node)
        script = r"""
const fs = require('fs');
const vm = require('vm');

const code = fs.readFileSync('frontend/js/battle_bridge.js', 'utf8');
const storage = new Map();
const openedUrls = [];
const appended = [];

function makeMockEl(tag) {
    return {
        tagName: tag,
        id: '',
        className: '',
        textContent: '',
        children: [],
        parentNode: null,
        setAttribute() {},
        addEventListener() {},
        append(...nodes) { this.children.push(...nodes); },
        remove() { this.parentNode = null; },
    };
}

let mockDeck = [
    { card_id: '10732', name: '噴火龍ex', image_url: '/images/tw00010732.png', card_type: 'Pokémon', hp: 330 },
    { card_id: '10732', name: '噴火龍ex', image_url: '/images/tw00010732.png', card_type: 'Pokémon', hp: 330 },
    { name: '基本火能量', card_type: 'Energy' },
];

const mockRoot = {
    __vue_app__: {
        _instance: {
            proxy: {
                get deck() { return mockDeck; },
                currentDeckName: '我的測試噴火龍',
                activeDeckTab: { title: '我的測試噴火龍', source: 'workspace' },
            }
        }
    }
};

const document = {
    querySelector: (sel) => (sel === '#app' ? mockRoot : null),
    getElementById: () => null,
    createElement: makeMockEl,
    body: { append(el) { el.parentNode = this; appended.push(el); } },
    addEventListener() {},
};

const windowObj = {
    localStorage: {
        setItem(k, v) { storage.set(k, v); },
        getItem(k) { return storage.get(k) || null; },
    },
    open(url) { openedUrls.push(url); return {}; },
    setTimeout() {},
};

const sandbox = { window: windowObj, document, console, Date, Map, Array, Object, String, Number, JSON, Set };
vm.createContext(sandbox);
vm.runInContext(code, sandbox);

const res1 = windowObj.ptcgBattleBridge.launchCurrentDeck();
const saved = JSON.parse(storage.get('ptcg_battle_bridge_deck_v1'));

mockDeck = [];
const resEmpty = windowObj.ptcgBattleBridge.launchCurrentDeck();

console.log(JSON.stringify({
    ok1: res1.ok,
    openedUrls,
    savedTitle: saved.title,
    savedCount: saved.cardCount,
    savedSource: saved.source,
    groupedLen: saved.cards.length,
    zardCount: saved.cards[0].count,
    emptyOk: resEmpty.ok,
    emptyReason: resEmpty.reason,
    toastCount: appended.length,
}));
"""
        proc = subprocess.run([node, '-e', script], cwd=ROOT, capture_output=True, text=True, check=True)
        out = json.loads(proc.stdout.strip())
        self.assertTrue(out['ok1'])
        self.assertEqual(out['openedUrls'], ['/battle?from=builder'])
        self.assertEqual(out['savedTitle'], '我的測試噴火龍')
        self.assertEqual(out['savedCount'], 3)
        self.assertEqual(out['savedSource'], 'deck-builder')
        self.assertEqual(out['groupedLen'], 2)
        self.assertEqual(out['zardCount'], 2)
        self.assertFalse(out['emptyOk'])
        self.assertEqual(out['emptyReason'], 'empty')
        self.assertGreaterEqual(out['toastCount'], 2)


if __name__ == '__main__':
    unittest.main()
