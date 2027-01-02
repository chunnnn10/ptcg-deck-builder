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

    def test_exported_db_contract_resolves_non_fixture_workspace_deck_and_auto_reloads(self):
        from flask import Flask
        from flask_login import LoginManager, login_user
        from export_battle_contract import export_battle_contract
        from models import User
        from services.card_identity import run_full_backfill

        fixture_rows = json.loads(FIXTURE.read_text(encoding='utf-8'))
        extra_backfilled = [
            {
                'card_id': '99001', 'image_file': 'tw00099001.png', 'card_type': 'Pokémon',
                'name': '測試極光龍ex', 'sub_type': '基礎', 'hp': 260, 'element_type': 'Water',
                'weakness_type': 'Lightning', 'weakness_value': '×2', 'resistance_type': '',
                'resistance_value': '', 'retreat_cost': 2,
                'skills_json': [{'type': 'attack', 'name': '極光波', 'cost': ['Water', 'Water'], 'damage': '120', 'effect': ''}],
                'rarity': 'RR', 'japanese_name': 'テストオーロラex', 'evolution_stage': '基礎',
                'evolves_from': None, 'set_code': 'SV99', 'set_number': '001/100', 'set_name': '測試擴充包',
                'jp_id': '', 'regulation_flags': 'Standard', 'regulation_mark': 'I', 'description': '',
                'source': 'official', 'replaced_by': None,
            },
            {
                'card_id': '99002', 'image_file': 'tw00099002.png', 'card_type': 'Trainer',
                'name': '測試補給箱', 'sub_type': 'Item', 'hp': 0, 'element_type': 'Colorless',
                'weakness_type': '', 'weakness_value': '', 'resistance_type': '',
                'resistance_value': '', 'retreat_cost': 0, 'skills_json': [],
                'rarity': 'U', 'japanese_name': 'テストボックス', 'evolution_stage': 'Basic',
                'evolves_from': None, 'set_code': 'SV99', 'set_number': '050/100', 'set_name': '測試擴充包',
                'jp_id': '', 'regulation_flags': 'Standard', 'regulation_mark': 'I',
                'description': '從牌庫抽1張卡。', 'source': 'official', 'replaced_by': None,
            },
        ]
        extra_unbackfilled = {
            'card_id': '99003', 'image_file': 'tw00099003.png', 'card_type': 'Pokémon',
            'name': '測試未回填鳥', 'sub_type': '基礎', 'hp': 70, 'element_type': 'Colorless',
            'weakness_type': 'Lightning', 'weakness_value': '×2', 'resistance_type': '',
            'resistance_value': '', 'retreat_cost': 1,
            'skills_json': [{'type': 'attack', 'name': '輕啄', 'cost': ['Colorless'], 'damage': '20', 'effect': ''}],
            'rarity': 'C', 'japanese_name': 'テストトリ', 'evolution_stage': '基礎',
            'evolves_from': None, 'set_code': 'SV99', 'set_number': '002/100', 'set_name': '測試擴充包',
            'jp_id': '', 'regulation_flags': 'Standard', 'regulation_mark': 'I', 'description': '',
            'source': 'official', 'replaced_by': None,
        }
        extra_after_update = {
            'card_id': '99004', 'image_file': 'tw00099004.png', 'card_type': 'Pokémon',
            'name': '測試更新龍ex', 'sub_type': '基礎', 'hp': 290, 'element_type': 'Fire',
            'weakness_type': 'Water', 'weakness_value': '×2', 'resistance_type': '',
            'resistance_value': '', 'retreat_cost': 2,
            'skills_json': [{'type': 'attack', 'name': '新火炎', 'cost': ['Fire', 'Fire'], 'damage': '150', 'effect': ''}],
            'rarity': 'RR', 'japanese_name': 'テストアップデートex', 'evolution_stage': '基礎',
            'evolves_from': None, 'set_code': 'SV99', 'set_number': '003/100', 'set_name': '測試擴充包',
            'jp_id': '', 'regulation_flags': 'Standard', 'regulation_mark': 'I', 'description': '',
            'source': 'official', 'replaced_by': None,
        }

        def insert_cards(cur, rows):
            for r in rows:
                cur.execute(
                    """
                    INSERT INTO cards (
                        card_id, image_file, card_type, name, sub_type, hp, element_type,
                        weakness_type, weakness_value, resistance_type, resistance_value,
                        retreat_cost, skills_json, rarity, japanese_name, evolution_stage,
                        evolves_from, set_code, set_number, set_name, jp_id,
                        regulation_flags, regulation_mark, description, source, replaced_by
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                    ) ON CONFLICT (card_id) DO NOTHING
                    """,
                    (
                        str(r['card_id']), r.get('image_file') or '', r['card_type'], r['name'],
                        r.get('sub_type') or '', int(r.get('hp') or 0), r.get('element_type') or '',
                        r.get('weakness_type') or '', r.get('weakness_value') or '',
                        r.get('resistance_type') or '', r.get('resistance_value') or '',
                        int(r.get('retreat_cost') or 0),
                        json.dumps(r.get('skills_json') or r.get('skills') or [], ensure_ascii=False),
                        r.get('rarity') or '', r.get('japanese_name') or '',
                        r.get('evolution_stage') or '', r.get('evolves_from'),
                        r.get('set_code') or '', r.get('set_number') or '', r.get('set_name') or '',
                        r.get('jp_id') or '', r.get('regulation_flags') or '',
                        r.get('regulation_mark') or '', r.get('description') or '',
                        r.get('source') or 'official', r.get('replaced_by'),
                    ),
                )

        # Verify empty-DB protection before seeding any cards.
        with tempfile.TemporaryDirectory() as tmp:
            contract_dir = Path(tmp) / 'ptcg-hub-v1'
            empty_res = export_battle_contract(output_dir=contract_dir, skip_if_empty=True)
            self.assertEqual(empty_res['reason'], 'empty_db')
            self.assertFalse(contract_dir.exists())

            with closing(self.database.get_db_connection()) as conn:
                cur = conn.cursor()
                insert_cards(cur, fixture_rows + extra_backfilled)
                conn.commit()
                run_full_backfill(conn)
                # Also test an unbackfilled TW row present only in cards.
                insert_cards(cur, [extra_unbackfilled])
                conn.commit()

            user = User.create('contract_trainer', 'StrongPass123!', 'contract_trainer@example.com')
            self.assertIsNotNone(user)

            legacy_deck = (
                [{'card_id': '99001', 'name': '測試極光龍ex', 'image_file': 'tw00099001.png', 'card_type': 'Pokémon'}] * 4
                + [{'card_id': '99002', 'name': '測試補給箱', 'image_file': 'tw00099002.png', 'card_type': 'Trainer'}] * 4
                + [{'card_id': '99003', 'name': '測試未回填鳥', 'image_file': 'tw00099003.png', 'card_type': 'Pokémon'}] * 2
                + [{'card_id': '10064', 'name': '高級球', 'image_file': 'tw00010064.png', 'card_type': 'Trainer'}] * 4
                + [{'name': '基本水能量', 'card_type': 'Energy'}] * 46
            )
            v2_deck = {
                'schemaVersion': 2,
                'entries': [
                    {'printingId': 'tw:99001', 'qty': 4, 'card': {'card_id': '99001', 'name': '測試極光龍ex', 'image_file': 'tw00099001.png', 'card_type': 'Pokémon'}},
                    {'printingId': 'tw:99002', 'qty': 4, 'card': {'card_id': '99002', 'name': '測試補給箱', 'image_file': 'tw00099002.png', 'card_type': 'Trainer'}},
                    {'printingId': 'tw:99003', 'qty': 2, 'card': {'card_id': '99003', 'name': '測試未回填鳥', 'image_file': 'tw00099003.png', 'card_type': 'Pokémon'}},
                    {'printingId': 'tw:10064', 'qty': 4, 'card': {'card_id': '10064', 'name': '高級球', 'image_file': 'tw00010064.png', 'card_type': 'Trainer'}},
                    {'qty': 46, 'card': {'name': '基本水能量', 'card_type': 'Energy'}},
                ],
            }
            with closing(self.database.get_db_connection()) as conn:
                cur = conn.cursor()
                cur.execute(
                    """
                    INSERT INTO user_workspace (id, user_id, name, item_type, content, revision, card_count, deleted_at)
                    VALUES
                        ('ws-contract-legacy', %s, '極光龍舊格式組', 'deck', %s, 1, 60, NULL),
                        ('ws-contract-v2', %s, '極光龍 DeckV2 組', 'deck', %s, 1, 60, NULL)
                    """,
                    (
                        user.id, json.dumps(legacy_deck, ensure_ascii=False),
                        user.id, json.dumps(v2_deck, ensure_ascii=False),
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

            @app.route('/_test_login_contract')
            def _test_login_contract():
                login_user(user)
                return {'ok': True}

            service = api.BattleMatchService()
            app.register_blueprint(api.create_battle_blueprint(service))
            http = app.test_client()
            self.assertEqual(http.get('/_test_login_contract').status_code, 200)

            with patch.dict(os.environ, PTCG_BATTLE_CONTRACT_DIR=str(contract_dir)), \
                    patch.object(api, 'CONTRACT_DIRS', ()):
                # 1. Before export: fixture fallback logs warning & rejects non-fixture DB cards
                with self.assertLogs(api.__name__, level='WARNING'):
                    fb_demo = http.get('/api/battle/demo-decks').get_json()
                self.assertEqual(fb_demo['catalog']['source'], 'dev_fixture')
                self.assertTrue(fb_demo['catalog']['is_fallback_fixture'])

                ws_before = {d['id']: d for d in http.get('/api/battle/workspace-decks').get_json()['decks']}
                self.assertFalse(ws_before['ws-contract-legacy']['playable'])
                self.assertIn('開發測試卡池', ws_before['ws-contract-legacy']['validation_note'])
                self.assertFalse(ws_before['ws-contract-v2']['playable'])

                fail_resp = http.post('/api/battle/matches', json={
                    'mode': 'pve', 'deck1': {'cards': ws_before['ws-contract-v2']['cards']},
                    'deck2': {'demo_id': 'water'}, 'seed': 21,
                })
                self.assertEqual(fail_resp.status_code, 400)
                self.assertEqual(fail_resp.get_json()['errors'][0]['code'], 'unknown_card')

                # 2. Export contract from real PG16 (idempotent on second run)
                fixture_logical_count = len(CardCatalog.from_real_cards_json(FIXTURE).core)
                exp1 = export_battle_contract(output_dir=contract_dir)
                self.assertTrue(exp1['exported'] and exp1['changed'])
                self.assertEqual(exp1['counts']['logical_cards'], fixture_logical_count + 3)
                exp2 = export_battle_contract(output_dir=contract_dir)
                self.assertEqual(exp2['reason'], 'up_to_date')
                self.assertFalse(exp2['changed'])

                # 3. Same service auto-upgrades from dev_fixture -> contract and resolves every card
                ok_demo = http.get('/api/battle/demo-decks').get_json()
                self.assertEqual(ok_demo['catalog']['source'], 'contract')
                self.assertFalse(ok_demo['catalog']['is_fallback_fixture'])
                self.assertEqual(ok_demo['catalog']['logical_card_count'], fb_demo['catalog']['logical_card_count'] + 3)

                ws_after = {d['id']: d for d in http.get('/api/battle/workspace-decks').get_json()['decks']}
                for deck_id in ('ws-contract-legacy', 'ws-contract-v2'):
                    chosen = ws_after[deck_id]
                    self.assertTrue(chosen['playable'], f'{deck_id}: {chosen["validation_note"]}')
                    self.assertEqual(chosen['validation_note'], '')
                    resp = http.post('/api/battle/matches', json={
                        'mode': 'pve', 'deck1': {'cards': chosen['cards']},
                        'deck2': {'demo_id': 'water'}, 'seed': 22,
                    })
                    self.assertEqual(resp.status_code, 200, resp.get_json())
                    self.assertEqual(resp.get_json()['view']['phase'], 'SETUP_ACTIVE')

                # 4. Card DB update + CLI scripts/export_battle_contract.py -> auto-reloads live worker
                with closing(self.database.get_db_connection()) as conn:
                    cur = conn.cursor()
                    insert_cards(cur, [extra_after_update])
                    conn.commit()

                env = os.environ.copy()
                env['DATABASE_URL'] = self.dsn
                env['SECRET_KEY'] = 'test_v2_secret_key_0123456789_ABCDEFGHIJ'
                env['SECURITY_PASSWORD_SALT'] = 'test_v2_salt_0123456789_ABCDEFGHIJKLMNO'
                cli = subprocess.run(
                    [sys.executable, 'scripts/export_battle_contract.py', '--output-dir', str(contract_dir)],
                    cwd=ROOT, env=env, capture_output=True, text=True, check=True,
                )
                self.assertIn('Exported battle contract', cli.stdout)

                reloaded_resp = http.post('/api/battle/matches', json={
                    'mode': 'hotseat',
                    'deck1': {'cards': [
                        {'card_id': '99004', 'name': '測試更新龍ex', 'count': 4},
                        {'name': '基本火能量', 'count': 56},
                    ]},
                    'deck2': {'demo_id': 'water'},
                    'seed': 23,
                })
                self.assertEqual(reloaded_resp.status_code, 200, reloaded_resp.get_json())
                self.assertEqual(reloaded_resp.get_json()['view']['phase'], 'SETUP_ACTIVE')

    def test_postgres_match_store_cross_worker_persistence_concurrency_and_ttl(self):
        from concurrent.futures import ThreadPoolExecutor

        worker_a = api.BattleMatchService()
        worker_b = api.BattleMatchService()
        self.assertEqual(worker_a.store_kind, 'postgres')
        self.assertEqual(worker_b.store_kind, 'postgres')
        self.assertEqual(worker_a.demo_decks()['match_store'], 'postgres')

        # 1. Worker A creates a match; Worker B (fresh process state) reads & advances it.
        created = worker_a.create_match({'mode': 'pve', 'seed': 7, 'auto_step_bot': False})
        mid = created['match_id']
        self.assertEqual(created['view']['phase'], 'SETUP_ACTIVE')
        self.assertNotIn(mid, worker_a._matches)
        self.assertNotIn(mid, worker_b._matches)

        fetched = worker_b.get_match(mid, 'P1')
        self.assertEqual(fetched['match_id'], mid)
        self.assertEqual(fetched['view']['version'], created['view']['version'])

        prompt = next(a for a in fetched['legal_actions'] if a['type'] == 'RESPOND_PROMPT')
        pick_active = {'type': 'RESPOND_PROMPT', 'prompt_id': prompt['prompt_id'],
                       'selection': [prompt['options'][0]['id']]}
        after_pick = worker_b.apply_action(mid, {
            'player_id': 'P1', 'version': fetched['view']['version'],
            'command': pick_active, 'auto_step_bot': False,
        })
        self.assertGreater(after_pick['view']['version'], fetched['view']['version'])

        # 2. Worker A continues the same match (bot_step + concurrent stale-version guard).
        if after_pick['status']['bot_pending']:
            after_pick = worker_a.bot_step(mid, {'max_steps': 5})
        cur_version = after_pick['view']['version']

        # Concurrent duplicate concede/action across both workers: exactly 1 succeeds, others get stale_version.
        concede_body = {'player_id': 'P1', 'version': cur_version, 'command': {'type': 'CONCEDE'}}

        def race(i):
            svc = worker_a if i % 2 == 0 else worker_b
            try:
                res = svc.apply_action(mid, concede_body)
                return ('ok', res['view']['phase'])
            except api.BattleError as exc:
                return ('err', exc.code)

        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(race, range(6)))
        self.assertEqual(outcomes.count(('ok', 'GAME_OVER')), 1, outcomes)
        self.assertEqual(outcomes.count(('err', 'stale_version')), 5, outcomes)

        # 3. Replay exported from Worker B verifies cleanly on Worker A.
        replay_data = worker_b.get_replay(mid)
        verified = worker_a.verify_replay({
            'replay': replay_data['replay'],
            'expected_state_hash': replay_data['state_hash'],
        })
        self.assertTrue(verified['ok'] and verified['verified_hash_match'])

        # 4. Expired matches return 404 not_found and are swept on subsequent create_match.
        with closing(self.database.get_db_connection()) as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE battle_matches SET expires_at = CURRENT_TIMESTAMP - INTERVAL '5 seconds' WHERE match_id = %s",
                (mid,),
            )
            conn.commit()
        with self.assertRaises(api.BattleError) as err:
            worker_a.get_match(mid, 'P1')
        self.assertEqual(err.exception.code, 'not_found')

        worker_a._postgres_store._last_sweep = 0.0
        fresh = worker_a.create_match({'mode': 'pve', 'seed': 8, 'auto_step_bot': False})
        self.assertEqual(fresh['view']['phase'], 'SETUP_ACTIVE')
        with closing(self.database.get_db_connection()) as conn:
            cur = conn.cursor()
            cur.execute('SELECT match_id FROM battle_matches WHERE match_id = %s', (mid,))
            self.assertIsNone(cur.fetchone())

        # 5. Explicit memory override works even when DATABASE_URL is configured.
        with patch.dict(os.environ, PTCG_BATTLE_MATCH_STORE='memory'):
            mem_svc = api.BattleMatchService(max_matches=2)
            self.assertEqual(mem_svc.store_kind, 'memory')
            mem_match = mem_svc.create_match({'seed': 9})
            self.assertIn(mem_match['match_id'], mem_svc._matches)

    def test_gunicorn_two_workers_zero_cross_worker_404(self):
        import importlib.util
        import socket
        import time
        import urllib.error
        import urllib.request

        gunicorn_bin = shutil.which('gunicorn')
        if gunicorn_bin:
            cmd_prefix = [gunicorn_bin]
        elif importlib.util.find_spec('gunicorn') is not None:
            cmd_prefix = [sys.executable, '-m', 'gunicorn']
        else:
            self.skipTest('gunicorn not installed')

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]

        with tempfile.TemporaryDirectory() as tmp:
            wsgi = Path(tmp) / 'wsgi_repro.py'
            wsgi.write_text(
                "import os, sys\n"
                f"sys.path.insert(0, {str(BACKEND)!r})\n"
                "from flask import Flask\n"
                "import battle_api\n"
                "app = Flask(__name__)\n"
                "app.register_blueprint(battle_api.battle_bp)\n"
                "@app.after_request\n"
                "def _pid(resp):\n"
                "    resp.headers['X-Worker-Pid'] = str(os.getpid())\n"
                "    return resp\n",
                encoding='utf-8',
            )
            env = os.environ.copy()
            env['DATABASE_URL'] = self.dsn
            env['SECRET_KEY'] = 'test_v2_secret_key_0123456789_ABCDEFGHIJ'
            env['SECURITY_PASSWORD_SALT'] = 'test_v2_salt_0123456789_ABCDEFGHIJKLMNO'
            env['PTCG_BATTLE_REMOTE_ART'] = '0'
            proc = subprocess.Popen(
                [*cmd_prefix, '--chdir', tmp, '--bind', f'127.0.0.1:{port}',
                 '--workers', '2', '--threads', '8', '--timeout', '60', 'wsgi_repro:app'],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                base = f'http://127.0.0.1:{port}'
                for _ in range(60):
                    if proc.poll() is not None:
                        _, err = proc.communicate(timeout=5)
                        self.fail(f'gunicorn exited early: {err}')
                    try:
                        with urllib.request.urlopen(f'{base}/api/battle/demo-decks', timeout=2) as r:
                            if r.status == 200:
                                demo = json.loads(r.read().decode())
                                self.assertEqual(demo['match_store'], 'postgres')
                                break
                    except Exception:
                        time.sleep(0.2)
                else:
                    self.fail('gunicorn did not become ready in time')

                def post(path, payload):
                    req = urllib.request.Request(
                        base + path,
                        data=json.dumps(payload).encode('utf-8'),
                        headers={'Content-Type': 'application/json', 'Connection': 'close'},
                        method='POST',
                    )
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return resp.status, resp.headers.get('X-Worker-Pid'), json.loads(resp.read().decode())

                worker_pids = set()
                cross_worker_hits = 0
                for seed in range(1, 21):
                    st1, pid1, created = post('/api/battle/matches', {
                        'mode': 'pve', 'seed': seed, 'auto_step_bot': False,
                    })
                    self.assertEqual(st1, 200)
                    worker_pids.add(pid1)
                    prompt = next(a for a in created['legal_actions'] if a['type'] == 'RESPOND_PROMPT')
                    st2, pid2, acted = post(f"/api/battle/matches/{created['match_id']}/actions", {
                        'player_id': 'P1',
                        'version': created['view']['version'],
                        'command': {
                            'type': 'RESPOND_PROMPT',
                            'prompt_id': prompt['prompt_id'],
                            'selection': [prompt['options'][0]['id']],
                        },
                        'auto_step_bot': False,
                    })
                    self.assertEqual(st2, 200)
                    worker_pids.add(pid2)
                    if pid1 != pid2:
                        cross_worker_hits += 1
                    self.assertGreater(acted['view']['version'], created['view']['version'])

                self.assertGreaterEqual(len(worker_pids), 2, f'Expected both workers active, saw {worker_pids}')
                # Unknown match still yields clean 404 not_found
                req = urllib.request.Request(f'{base}/api/battle/matches/does-not-exist',
                                             headers={'Connection': 'close'})
                with self.assertRaises(urllib.error.HTTPError) as http_err:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(http_err.exception.code, 404)
                body = json.loads(http_err.exception.read().decode())
                self.assertEqual(body['code'], 'not_found')
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()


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


class DeckV2CloudDeckNormalizationTests(unittest.TestCase):
    """Regression tests for Wave 4.4/4.5 DeckV2 (`lines`) cloud decks not showing as 0 張 / 空牌組."""

    def test_invalid_cloud_and_direct_payloads_never_submit_a_repaired_or_shortened_deck(self):
        service = api.BattleMatchService(store=api.InMemoryMatchStore())
        cat = service.engine.catalog
        base = [dict(printingId='tw:1008', qty=1), dict(printingId='demo:energy::basic::fire', qty=58)]
        complete = base + [dict(printingId='tw:10064', qty=1)]
        valid = dict(schemaVersion=2, lines=complete, unresolved=[])
        self.assertEqual(sum(e.count for e in service._deck({'cards': valid}, cat)), 60)
        invalid = [
            dict(valid, lines=base, unresolved=[dict(name='高級球', qty=1)]),
            dict(valid, lines=base + [dict(printingId='expired', name='高級球', qty=1)]),
            dict(valid, lines=complete + [dict(printingId='bad', qty=-1)]),
            dict(valid, lines=complete + [dict(printingId='tw:10064', qty=1, unresolved=True)]),
            dict(valid, lines=base + [dict(printingId='10064', card_id='1008', qty=1)]),
            dict(valid, lines=base + [dict(printingId='tw:10064', logicalCardKey='other', qty=1)]),
            dict(valid, lines=base + [dict(printingId='tw:10064', qty=1, catalogMissing=True)]),
            base + [dict(printing_id='expired', name='高級球', count=1)],
            base + [dict(printingId='expired', card_id='10064', name='高級球', count=1)],
        ]
        for data in invalid:
            with self.subTest(data=data):
                for source in ('workspace', 'public_deck'):
                    item = api._normalize_builder_deck({'content': data, 'name': '待核對'}, source, service)
                    self.assertEqual(item['card_count'], 60)
                    self.assertFalse(item['playable'])
                    self.assertTrue(item['validation_note'])
                    self.assertFalse(any(c.get('printing_id') == 'tw:10064' for c in item['cards']))
                    with self.assertRaises(ValueError):
                        service._deck({'cards': item['cards']}, cat)
                with self.assertRaises(api.BattleError) as error:
                    service.create_match({'mode': 'hotseat', 'deck1': {'cards': data}})
                self.assertEqual(error.exception.code, 'deck_validation')

    def test_deck_v2_lines_with_minimal_printing_ids_hydrates_and_starts_match(self):
        from backend.battle_api import BattleMatchService, InMemoryMatchStore, _normalize_builder_deck

        service = BattleMatchService(store=InMemoryMatchStore())
        # Ensure catalog has basic energy supplement (same as runtime demo init)
        cat = service.engine.catalog
        imp_pid = cat.printing_for_legacy('12608')  # <瑪俐的>搗蛋小妖
        morg_pid = cat.printing_for_legacy('12609')  # <瑪俐的>詐唬魔
        grimm_pid = cat.printing_for_legacy('12610')  # <瑪俐的>長毛巨魔ex
        dark_pid = cat.default_printing_id(cat.resolve_by_name('基本惡能量'))
        ultra_pid = cat.printing_for_legacy('10064')  # 高級球 (or fallback by name) if present
        _ = (imp_pid, morg_pid, grimm_pid, ultra_pid)

        # Case 1: Minimal DeckV2 `lines` with numeric legacy printingId + qty only (no name/card_type/image_url)
        deck_v2_minimal = {
            'schemaVersion': 2,
            'title': '【ポケカ】2026/12/02 ジムバトル優勝・注目デッキまとめ【ハドウシーカー環境】',
            'format': 'standard',
            'rulesVersion': 'ptcg-rules-v1:standard:HIJ',
            'lines': [
                {'printingId': '12608', 'qty': 4},
                {'printingId': '12609', 'qty': 2},
                {'printingId': '12610', 'qty': 3},
                {'printingId': '10064', 'qty': 4},
                {'printingId': dark_pid, 'qty': 47},
            ],
            'sourceRef': None,
            'unresolved': [],
        }
        norm = _normalize_builder_deck(
            {'id': 'ws-jp-1', 'name': deck_v2_minimal['title'], 'content': json.dumps(deck_v2_minimal)},
            'workspace',
            service,
        )
        self.assertEqual(norm['card_count'], 60)
        self.assertTrue(norm['playable'], norm)
        self.assertEqual(norm['validation_note'], '')
        self.assertTrue(norm['cover_image_url'] or norm['cover_remote_image_url'])
        self.assertGreaterEqual(len(norm['preview_cards']), 4)
        by_name = {c['name']: c for c in norm['cards']}
        self.assertIn('<瑪俐的>長毛巨魔ex', by_name)
        self.assertEqual(by_name['<瑪俐的>長毛巨魔ex']['count'], 3)
        self.assertEqual(by_name['<瑪俐的>長毛巨魔ex']['card_type'], 'pokemon')
        self.assertEqual(by_name['<瑪俐的>長毛巨魔ex']['support_status'], 'full')
        self.assertIn('<瑪俐的>詐唬魔', by_name)
        self.assertEqual(by_name['<瑪俐的>詐唬魔']['count'], 2)
        # Ace Pokémon ex should win deck cover art over basic energy / items
        self.assertEqual(norm['preview_cards'][0]['name'], '<瑪俐的>長毛巨魔ex')

        # Match creation succeeds with BOTH normalized cards AND direct DeckV2 dict (自訂 tab paste)
        created1 = service.create_match({'mode': 'pve', 'deck1': {'cards': norm['cards']}, 'deck2': {'demo_id': 'water'}})
        self.assertTrue(created1['match_id'])
        created2 = service.create_match({'mode': 'pve', 'deck1': {'cards': deck_v2_minimal}, 'deck2': {'demo_id': 'water'}})
        self.assertTrue(created2['match_id'])

        # Case 2: DeckV2 with `name` + `printingId` (exact deck_codec.js output) & legacy `entries` still works
        deck_v2_named = {
            **deck_v2_minimal,
            'lines': [
                {'printingId': '12608', 'qty': 4, 'name': '<瑪俐的>搗蛋小妖'},
                {'printingId': '12609', 'qty': 2, 'name': '<瑪俐的>詐唬魔'},
                {'printingId': '12610', 'qty': 3, 'name': '<瑪俐的>長毛巨魔ex'},
                {'printingId': '10064', 'qty': 4, 'name': '高級球'},
                {'printingId': dark_pid, 'qty': 47, 'name': '基本惡能量'},
            ],
        }
        norm_named = _normalize_builder_deck(
            {'id': 'ws-jp-2', 'name': '瑪俐 DeckV2', 'content': json.dumps(deck_v2_named)},
            'workspace',
            service,
        )
        self.assertEqual(norm_named['card_count'], 60)
        self.assertTrue(norm_named['playable'], norm_named)

        # Case 3: Legacy instance list with stale count=4 (P0-07) counts 60, not 240
        stale_instances = (
            [{'uniqueId': f'u-{i}', 'card_id': '12608', 'name': '<瑪俐的>搗蛋小妖', 'count': 4} for i in range(4)]
            + [{'uniqueId': f'e-{i}', 'printingId': dark_pid, 'name': '基本惡能量', 'count': 4} for i in range(56)]
        )
        norm_legacy = _normalize_builder_deck(
            {'id': 'ws-legacy', 'name': '舊實例清單', 'content': json.dumps(stale_instances)},
            'workspace',
            service,
        )
        self.assertEqual(norm_legacy['card_count'], 60)
        self.assertTrue(norm_legacy['playable'], norm_legacy)

    def test_workspace_decks_deduplicates_published_workspace_items_and_reads_releases(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from backend.battle_api import BattleMatchService, InMemoryMatchStore, _workspace_decks

        service = BattleMatchService(store=InMemoryMatchStore())
        cat = service.engine.catalog
        dark_pid = cat.default_printing_id(cat.resolve_by_name('基本惡能量'))
        v2_json = json.dumps({
            'schemaVersion': 2,
            'title': '工作區原檔',
            'format': 'standard',
            'lines': [{'printingId': '12608', 'qty': 4}, {'printingId': dark_pid, 'qty': 56}],
            'unresolved': [],
        })

        seen_sql = []

        class FakeCursor:
            def __init__(self):
                self._rows = []

            def execute(self, sql, params=None):
                seen_sql.append(sql)
                if 'FROM user_workspace' in sql:
                    self._rows = [{'id': 'ws-1', 'name': '工作區原檔', 'content': v2_json,
                                   'created_at': '2026-12-30', 'updated_at': '2026-12-30'}]
                elif 'FROM decks' in sql:
                    self._rows = [
                        # Duplicate of ws-1 -> must be deduplicated
                        {'id': 'SHR001', 'source_item_id': 'ws-1', 'name': '工作區原檔',
                         'content': v2_json, 'created_at': '2026-12-30'},
                        # Standalone legacy share -> must be kept
                        {'id': 'SHR002', 'source_item_id': None, 'name': '獨立分享牌組',
                         'content': v2_json, 'created_at': '2026-12-29'},
                    ]

            def fetchall(self):
                return self._rows

        class FakeConn:
            def cursor(self):
                return FakeCursor()

            def close(self):
                pass

        fake_user = SimpleNamespace(is_authenticated=True, id='user-1', username='tester')
        with patch.dict(sys.modules, {'flask_login': SimpleNamespace(current_user=fake_user)}), \
             patch('backend.battle_api._get_db_connection', return_value=FakeConn()):
            res = _workspace_decks(service)

        self.assertTrue(any('deck_releases' in s for s in seen_sql))

        self.assertTrue(res['authenticated'])
        self.assertEqual([d['id'] for d in res['decks']], ['ws-1', 'SHR002'])
        self.assertEqual([d['card_count'] for d in res['decks']], [60, 60])
        self.assertTrue(all(d['playable'] for d in res['decks']))


if __name__ == '__main__':
    unittest.main()
