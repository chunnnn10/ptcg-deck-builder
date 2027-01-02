"""Offline Phase 2B integration tests: real SQL/commits, fake HTTP and Flask boundaries."""
from __future__ import annotations

import json
import py_compile
import queue
import re
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / 'backend'
with patch.object(sys, 'path', [str(BACKEND), str(ROOT / 'tests'), *sys.path]):
    from test_phase2_identity_hub import ALT, ENERGY, FIRE, JP, LEGACY, OTHER, TOOL, insert_legacy
    from services.card_identity import CardIdentityHub, ensure_identity_schema
    from services.card_locale_bindings import get_binding
    from services.limitless_decks.schema import LIMITLESS_SCHEMA_SQL


# Record the real decorated handlers, not their __wrapped__ implementations.
HANDLERS = {}


def route(path, methods=('GET',), **kwargs):
    def register(fn):
        for method in methods:
            HANDLERS[method, path] = fn
        return fn
    return register


def setUpModule():
    global routes, repository, updater, rematcher, crawler, provisional, resolver, deck_updater, database
    database = SimpleNamespace(get_card_logic_batch=Mock(return_value={}), get_card_logic=Mock(return_value=None))
    blueprint = SimpleNamespace(route=route, before_request=lambda f: f)
    user = SimpleNamespace(is_authenticated=True, is_admin=True)
    http = SimpleNamespace(get=Mock(), post=Mock(), Session=Mock())
    stubs = {
        'requests': http, 'bs4': SimpleNamespace(BeautifulSoup=object, Tag=object), 'psycopg2': SimpleNamespace(),
        'flask': SimpleNamespace(Blueprint=lambda *a: blueprint, request=SimpleNamespace(), jsonify=lambda v: v,
                                 render_template=None, send_from_directory=None, url_for=None),
        'flask_login': SimpleNamespace(current_user=user, login_required=lambda f: f, login_user=None, logout_user=None),
        'werkzeug.utils': SimpleNamespace(secure_filename=None), 'security': SimpleNamespace(),
        # No local mirrors in this fixture: still exercise the actual image URL fallback.
        'config': SimpleNamespace(ROOT_DIR=str(ROOT), IMAGE_FOLDER='', JP_IMAGE_FOLDER='',
                                  local_image_name=lambda filename: ''), 'database': database,
        'models': SimpleNamespace(User=None), 'ai_settings': SimpleNamespace(),
        'services.ai_assistant.assistant': SimpleNamespace(get_assistant_job=None, run_assistant=None,
                                                           start_assistant_job=None),
        'services.logic_extractor.adapter': SimpleNamespace(EXTRACTOR_VERSION='test', backfill_gap_a_threshold_only=None, upsert_gap_a_for_jp_card=None),
    }
    unittest.enterModuleContext(patch.dict(sys.modules, stubs))
    unittest.enterModuleContext(patch.object(sys, 'path', [str(BACKEND), *sys.path]))
    import routes
    # Other suites use separate module sandboxes; don't reuse cached package attributes.
    provisional = import_module('services.provisional_cards')
    from services.crawler import crawler
    from services.deck_importer import card_resolver as resolver, deck_updater
    from services.limitless_decks import repository, updater, rematcher


class MissingTable(Exception):
    pgcode = '42P01'


class Cursor(sqlite3.Cursor):
    """Only translate PostgreSQL syntax in existing legacy queries. No mocked Hub rows."""
    def execute(self, sql, args=()):
        if 'DELETE FROM card_role_tags' in sql or 'DELETE FROM ai_embeddings' in sql:
            raise MissingTable()  # optional PostgreSQL-only tables intentionally absent
        if 'FROM information_schema.columns' in sql:
            sql = "SELECT name AS column_name FROM pragma_table_info('processed_cards')"
        sql = sql.replace("(now() AT TIME ZONE 'UTC')", 'CURRENT_TIMESTAMP').replace('FOR UPDATE', '')
        sql = re.sub(r'::(text\[\]|text|integer|int|jsonb)', '', sql).replace(' ~ ', ' REGEXP ')
        sql = sql.replace('%%', '%').replace('%s', '?').replace(' ILIKE ', ' LIKE ')
        params = []
        for arg in args:
            if isinstance(arg, list):
                ph = ','.join('?' for _ in arg)
                sql = re.sub(r'= ANY\(\?\)', f'IN ({ph})', sql, count=1)
                sql = sql.replace('LIKE ANY(?)', 'LIKE ?', 1)
                params.extend(arg)
            else:
                params.append(arg)
        return super().execute(sql, params)


def row_dict(cur, values):
    row = dict(zip((col[0] for col in cur.description), values))
    if row.get('fetched_at'):
        row['fetched_at'] = datetime.fromisoformat(row['fetched_at'])
    return row


class Connection(sqlite3.Connection):
    def cursor(self):
        cur = super().cursor(Cursor)
        cur.row_factory = row_dict
        return cur


SCHEMA = LEGACY.split('CREATE TABLE limitless_card_mapping')[0] + '''
    ALTER TABLE cards ADD COLUMN jp_id TEXT;
    ALTER TABLE cards ADD COLUMN rarity TEXT;
    ALTER TABLE cards ADD COLUMN set_name TEXT;
    ALTER TABLE jp_cards ADD COLUMN rarity TEXT;
    ALTER TABLE jp_cards ADD COLUMN set_name TEXT;
    ALTER TABLE provisional_cards ADD COLUMN japanese_name TEXT;
    ALTER TABLE provisional_cards ADD COLUMN english_name TEXT;
    ALTER TABLE provisional_cards ADD COLUMN id INTEGER;
    ALTER TABLE provisional_cards ADD COLUMN hp INTEGER;
    ALTER TABLE provisional_cards ADD COLUMN element_type TEXT;
    ALTER TABLE provisional_cards ADD COLUMN sub_type TEXT;
    ALTER TABLE provisional_cards ADD COLUMN skills_json TEXT;
    ALTER TABLE provisional_cards ADD COLUMN rarity TEXT;
    ALTER TABLE provisional_cards ADD COLUMN description TEXT;
    ALTER TABLE provisional_cards ADD COLUMN image_file TEXT;
    ALTER TABLE provisional_cards ADD COLUMN raw_ai_json TEXT;
    ALTER TABLE provisional_cards ADD COLUMN created_by TEXT;
    ALTER TABLE id_mapping ADD COLUMN score INTEGER;
    ALTER TABLE id_mapping ADD COLUMN matched_at TIMESTAMP;
    ALTER TABLE id_mapping ADD COLUMN match_detail TEXT;
    ALTER TABLE id_mapping ADD COLUMN source TEXT;
    CREATE TABLE imported_decks(id INTEGER PRIMARY KEY, deck_code TEXT UNIQUE, card_list TEXT, updated_at TEXT,
        title TEXT, deck_date TEXT, image_url TEXT, tags TEXT);
    CREATE TABLE deck_cards(deck_id INTEGER, local_card_id TEXT, quantity INTEGER);
    CREATE TABLE deck_search_index(deck_id INTEGER, card_name TEXT, count INTEGER, UNIQUE(deck_id, card_name));
    CREATE TABLE user_workspace(id TEXT, content TEXT);
    CREATE TABLE user_workspace_timeline(id TEXT, content_json TEXT);
    CREATE TABLE decks(id TEXT, content TEXT);
''' + LIMITLESS_SCHEMA_SQL.split('ALTER TABLE')[0].replace('SERIAL', 'INTEGER').replace('::jsonb', '')
SCHEMA += ''.join(f'ALTER TABLE cards ADD COLUMN {col} TEXT;\n' for col in '''weakness_type weakness_value
    resistance_type resistance_value retreat_cost processing_status evolution_stage evolves_from regulation_flags
    description flavor_text pokedex_number pokedex_category height weight'''.split())

DEX = {'id': 'SV3-066', 'name': 'リザードンex', 'localId': '066', 'set': {'id': 'SV3'}, 'category': 'Pokemon',
       'image': 'https://example.invalid/card', 'attacks': [{'name': 'テスト', 'damage': 10}]}
LIVE = '/api/tools/convert-live'
BACKFILL = '/api/admin/card-identity/backfill'
CONTRACT = '/api/admin/card-identity/battle-contract'


class WiringCase(unittest.TestCase):
    migrated = True

    def connect(self):
        conn = sqlite3.connect(f'file:{self.path}?mode=memory&cache=shared', uri=True, factory=Connection)
        conn.execute('PRAGMA foreign_keys=ON')
        conn.create_function('split_part', 3, lambda s, sep, i: (s or '').split(sep)[i-1])
        conn.create_function('regexp', 2, lambda pattern, s: bool(re.search(pattern, s or '')))
        return conn

    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'wiring.db'
        self.db = self.connect()
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        if self.migrated:
            ensure_identity_schema(self.db)
        self.db.commit()
        self.hub = CardIdentityHub(self.db)
        self.enterContext(patch.object(database, 'get_db_connection', self.connect, create=True))
        self.enterContext(patch.object(repository, '_schema_ready', True))
        self.enterContext(patch.object(resolver, '_MAPPING_COLUMNS_READY', True))
        self.tcgdex = self.enterContext(patch.object(repository, 'get_tcgdex_client', side_effect=AssertionError('HTTP')))
        # The route now goes through the shared HTTP budget. The stdlib-only
        # requests stub cannot prepare URLs, stream bytes or maintain a Session.
        self.direct_post = self.enterContext(patch.object(routes.requests, 'post', side_effect=AssertionError('HTTP')))
        self.post = self.enterContext(patch.object(routes.update_http, 'request', side_effect=AssertionError('HTTP')))
        self.get = self.enterContext(patch.object(routes.requests, 'get', side_effect=AssertionError('HTTP')))
        self.session = self.enterContext(patch.object(routes.requests, 'Session')).return_value
        self.session.get.side_effect = AssertionError('HTTP')
        routes._dex_cache.clear()
        routes.request.args, routes.request.json = {}, {}

    def seed(self, *cards, hub=False):
        for card in cards:
            region = 'jp' if card['card_id'].startswith('jp') else 'tw'
            insert_legacy(self.db, 'jp_cards' if region == 'jp' else 'cards', card)
            if hub:
                self.hub.upsert_card_record(card, region=region)
        self.db.commit()

    def sql(self, sql, *args):
        self.db.execute(sql, args)
        self.db.commit()

    def scalar(self, sql, *args):
        return self.db.execute(sql, args).fetchone()[0]

    def live(self, deck):
        routes.request.json = {'deck': deck}
        result = HANDLERS['POST', LIVE]()
        self.direct_post.assert_not_called()
        for sent in self.post.call_args_list:
            self.assertEqual(sent.kwargs['method'], 'post')
            self.assertIs(sent.kwargs['session'], routes.requests)
            self.assertEqual(sent.kwargs['attempts'], 1)
        return result

    def remote(self, text='', missing=(), status=200):
        response = Mock(status_code=status)
        response.json.return_value = {'deck_string': text, 'not_found': missing, 'debug_log': ['PHP']}
        self.post.side_effect = None
        self.post.return_value = response

    def sync(self, *, bling=False, wrong_count=False):
        def parse(html, language, mode):
            name, code, number = ('リザードンex', 'sv3', '66') if language == 'jp' else (
                'Charizard ex', 'OBF', '223' if mode == 'bling' else '125')
            count = 3 if language == 'en' and wrong_count else 2
            return {'language': language, 'mode': mode, 'title': 'Deck', 'raw_text': name, 'cards': [
                dict(line_order=1, section='pokemon', count=count, card_name=name, set_code=code, set_number=number)]}
        client = Mock()
        with patch.object(updater.parser, 'parse_decklist', side_effect=parse):
            result = updater.update_deck('jp-42', include_bling=bling, client=client, use_tcgdex=False)
        self.assertEqual(result['cards'], 4 if bling else 2)
        self.assertEqual(client.get_text.call_count, result['cards'])
        self.tcgdex.assert_not_called()

    def promote(self):
        self.seed(FIRE)
        self.sql("INSERT INTO provisional_cards(temp_card_id,name,status) VALUES ('prov_x',?,'approved')", FIRE['name'])
        self.sql("INSERT INTO cards(card_id,name,source) VALUES ('prov_x',?,'provisional')", FIRE['name'])
        self.sql('INSERT INTO decks VALUES (?,?)', 'saved', '[{"card_id":"prov_x"}]')
        result = provisional.replace_if_official_match(FIRE['name'], '201')
        self.assertEqual(result, {'replaced': 0, 'remapped': 0})
        self.assertEqual(json.loads(self.scalar('SELECT content FROM decks')), [{'card_id': 'prov_x'}])
        self.assertIsNone(self.scalar("SELECT replaced_by FROM cards WHERE card_id='prov_x'"))

    def crawl(self):
        data = dict.fromkeys('weakness_type weakness_value resistance_type resistance_value image_url_source '
                             'evolution_stage evolves_from'.split(), '')
        data.update(FIRE, retreat_cost=2, rarity='RR', artist='initial')
        context = {'set_code': FIRE['set_code'], 'set_name': 'test', 'skip_images': True}
        with patch.object(crawler, '_standard_marks', return_value=['G']):
            crawler.save_card_with_context(data, context)
            crawler.save_card_with_context({**data, 'rarity': '', 'artist': 'updated'}, context)
        tasks = Mock()
        tasks.get.side_effect = [('201', FIRE['name'], 'SV3', '066/108'), queue.Empty()]
        with patch.object(crawler, 'fetch_japanese_data', return_value=(JP['name'], '777')):
            crawler.jp_worker_robot(1, tasks)
        self.assertEqual(self.db.execute('SELECT rarity,japanese_name,jp_id FROM cards').fetchall(),
                         [('RR', JP['name'], '777')])


class LiveAndLimitlessTests(WiringCase):
    def test_updater_harvest_live_alt_art_sve_and_frontend_counts(self):
        self.seed(FIRE, ALT, hub=True)
        self.sync(bling=True)
        for source, key in [('limitless_jp', 'SV3:66'), ('limitless_en', 'OBF:125'), ('ptcgl_code', 'OBF:223')]:
            self.assertEqual(self.hub.resolve_to_logical(source=source, external_key=key),
                             self.hub.resolve_to_logical(card_id='201'))
        self.assertEqual(get_binding(self.db.cursor(), 'en|OBF|125')['tw_card_id'], '201')
        # Prove this is the learned alias and not an accidental legacy mapping hit.
        self.sql('DELETE FROM limitless_card_mapping')
        self.sql("INSERT INTO id_mapping(external_variant_id,local_card_id) VALUES (7,'101'),(8,'201'),(9,'water')")
        self.assertEqual(self.hub.resolve_to_ptcgl('101')['method'], 'sibling')
        result = self.live([{'card_id': '201', 'uniqueId': i, 'count': 2} for i in (1, 2)] +
                           [{'image_file': '101.png'}, ENERGY])
        self.assertTrue(result['success'])
        self.assertEqual(result['not_found'], [])
        self.assertEqual(result['deck_string'], 'Pokémon: 1\n3 Charizard ex OBF 125\n\nTrainer: 0\n\n'
                                                'Energy: 1\n8 Basic {W} Energy SVE 3\n\nTotal Cards: 11')
        self.assertEqual((result['resolved_local_count'], result['resolved_remote_count']), (3, 0))
        self.post.assert_not_called()
        self.get.assert_not_called()
        self.session.get.assert_not_called()

    def test_one_php_miss_only_full_response_and_unmapped_notice(self):
        self.seed(FIRE, ALT, TOOL, hub=True)
        self.sync()
        self.sql("INSERT INTO id_mapping(external_variant_id,local_card_id) VALUES (1,'201'),(2,'101'),(3,'301')")
        self.remote('Pokémon: 0\r\n\r\nTrainer: 1\r\n2 Crushing Hammer SVI 168\r\nEnergy: 0\r\nTotal Cards: 2')
        result = self.live([FIRE, ALT, ENERGY, {'id': '301', 'count': 2}, {'card_id': '0', 'name': '未收錄'}])
        self.post.assert_called_once()
        self.assertTrue(self.post.call_args.args[0].endswith('/19_ptcgtw_to_live_api.php'))
        self.assertEqual(self.post.call_args.kwargs['json'],
                         [{'variant_id': 'v_3', 'copies': 2, 'debug_name': TOOL['name']}])
        self.assertEqual(result['not_found'], ['未收錄 (0)'])
        self.assertEqual(result['debug_log'], ['PHP'])
        self.assertIn('Trainer: 1\n2 Crushing Hammer SVI 168', result['deck_string'])
        self.assertIn('Total Cards: 12', result['deck_string'])
        self.assertEqual(result['resolution_stats'], {'total_cards': 13, 'exported_cards': 12,
                         'resolved_local': 3, 'resolved_remote': 1, 'unresolved': 1})

    def test_missing_english_and_remote_failure_keep_local_cards(self):
        self.seed(TOOL, hub=True)
        self.hub.bind_alias('ptcgtw_variant', 'v_31', self.hub.resolve_to_logical(card_id='301'), 'tw:301')
        self.db.commit()
        self.remote(missing=[{'name_tw': TOOL['name']}])
        result = self.live([TOOL, ENERGY])
        self.assertEqual(result['not_found'], ['粉碎之錘 (無英文版)'])
        self.assertEqual(self.post.call_args.kwargs['json'][0]['variant_id'], 'v_31')
        self.remote(status=503)
        self.assertIn('Total Cards: 8', self.live([TOOL, ENERGY])['deck_string'])
        self.assertEqual(self.live([TOOL])[1], 502)
        self.assertEqual(self.live([])[1], 400)
        self.assertEqual(self.live([OTHER])['deck_string'], '')

    def test_one_failed_lookup_never_replays_locally_resolved_cards_to_php(self):
        self.seed(FIRE, ALT, TOOL, hub=True)
        self.sync()
        self.sql("INSERT INTO id_mapping(external_variant_id,local_card_id) VALUES (1,'201'),(2,'101'),(3,'301')")
        self.remote('1 Crushing Hammer SVI 168')
        resolve = CardIdentityHub.resolve_to_ptcgl

        def partial_failure(hub, **kwargs):
            if kwargs['tw_card_id'] == '301':
                # Actually abort the transaction on PostgreSQL, not just a Python exception.
                hub.conn.cursor().execute('SELECT * FROM missing_identity_table')
            return resolve(hub, **kwargs)

        with patch.object(CardIdentityHub, 'resolve_to_ptcgl', partial_failure), \
             self.assertLogs('services.card_identity.hooks', 'WARNING'):
            result = self.live([FIRE, TOOL, ALT, ENERGY])
        self.post.assert_called_once()
        self.assertEqual(self.post.call_args.kwargs['json'][0]['variant_id'], 'v_3')
        self.assertEqual(result['resolved_local_count'], 3)
        self.assertIn('2 Charizard ex OBF 125', result['deck_string'])
        self.assertIn('Total Cards: 11', result['deck_string'])

    def test_php_can_borrow_a_sibling_mapping_but_not_another_rule_set(self):
        self.seed(FIRE, ALT, OTHER, hub=True)
        self.sql("INSERT INTO id_mapping(external_variant_id,local_card_id) VALUES (71,'201')")
        self.remote('1 Charizard ex OBF 125')
        result = self.live([OTHER, ALT, FIRE])
        self.post.assert_called_once()
        self.assertIn('2 Charizard ex OBF 125', result['deck_string'])
        self.assertEqual(result['not_found'], ['噴火龍ex (202)'])

    def test_pairs_require_aligned_slots_and_seed_unbackfilled_tw_card(self):
        self.seed(FIRE)
        self.sync(wrong_count=True)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM external_card_aliases'), 0)
        self.sync()
        self.assertEqual(self.hub.resolve_to_ptcgl('201')['ptcgl_code'], 'Charizard ex OBF 125')
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM card_printings WHERE region=\'tw\''), 1)

    def test_partial_backfill_exact_jp_number_beats_a_unique_but_wrong_name(self):
        self.seed(OTHER, hub=True)
        self.seed(FIRE)
        self.sync()
        self.assertEqual(self.scalar("SELECT local_tw_card_id FROM limitless_deck_cards WHERE language='jp'"), '201')
        self.assertEqual(self.hub.resolve_to_ptcgl('201')['ptcgl_code'], 'Charizard ex OBF 125')
        self.assertIsNone(self.hub.resolve_to_ptcgl('202'))

    def test_failed_language_refresh_does_not_harvest_stale_translation(self):
        self.seed(FIRE, OTHER, hub=True)
        self.sync()
        jp = {'language': 'jp', 'mode': 'normal', 'raw_text': 'updated', 'cards': [
            dict(line_order=1, section='pokemon', count=2, card_name=JP['name'], set_code='sv3', set_number='67')]}
        with patch.object(updater.parser, 'parse_decklist', side_effect=[jp, ValueError('bad EN')]), \
             patch.object(updater, 'log_event'):
            result = updater.update_deck('jp-42', client=Mock(), use_tcgdex=False)
        self.assertEqual(result['cards'], 1)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM limitless_card_mapping'), 1)
        self.assertIsNone(self.hub.resolve_to_ptcgl('202'))
        self.tcgdex.assert_not_called()

    def test_optional_pair_write_failure_does_not_undo_legacy_sync(self):
        self.seed(FIRE)
        self.sql("""CREATE TRIGGER reject_link BEFORE INSERT ON external_card_aliases
                    WHEN NEW.source='ptcgl_code' BEGIN SELECT RAISE(ABORT, 'no'); END""")
        with self.assertLogs('services.card_identity.hooks', 'WARNING'):
            self.sync()
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM limitless_deck_cards'), 2)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM limitless_card_mapping'), 1)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM card_printings'), 0)

    def test_merged_jp_alias_beats_same_name_and_offline_read_import_rematch(self):
        self.seed(FIRE, ALT, OTHER, hub=True)
        self.hub.bind_alias('limitless_jp', 'MIX:211', self.hub.resolve_to_logical(card_id='101'), 'tw:101')
        self.sql("INSERT INTO limitless_decks(deck_id, title) VALUES ('merged','Test')")
        self.sql("""INSERT INTO limitless_deck_cards(deck_id,language,mode,section,line_order,count,card_name,set_code,set_number)
                  VALUES ('merged','jp','normal','pokemon',1,2,'異圖','mix','0211/300')""")
        for debug in (False, True):
            result = repository.get_deck_cards('merged', include_debug=debug, use_tcgdex=False)
            self.assertEqual(result['cards'][0]['card_id'], '101')
            self.assertFalse(result['cards'][0]['missing'])
        result = repository.import_deck('merged', use_tcgdex=False)
        self.assertTrue(result['success'], result)
        self.assertEqual([c['card_id'] for c in result['deck']], ['101', '101'])
        self.assertEqual(self.scalar('SELECT local_tw_card_id FROM limitless_deck_cards'), '101')
        self.assertEqual(rematcher._rematch_single_row(self.db.cursor(), {'card_name': 'ナシ', 'set_code': 'NA',
                         'set_number': '3'}, use_tcgdex=False), 'missing')
        self.tcgdex.assert_not_called()

    def test_limitless_routes_with_tcgdex_disabled_keep_unmatched_lines_offline(self):
        self.sql("INSERT INTO limitless_decks(deck_id, title) VALUES ('unknown','Test')")
        self.sql("""INSERT INTO limitless_deck_cards(deck_id,language,mode,section,line_order,count,card_name,set_code,set_number)
                  VALUES ('unknown','jp','normal','pokemon',1,2,'未登録','UNK','01')""")
        routes.request.args = {'full': 'true', 'include_debug': '1', 'use_tcgdex': 'false'}
        routes.request.json = {'use_tcgdex': False}
        for handler in (routes.get_limitless_deck, routes.get_limitless_deck_cards, routes.import_limitless_deck):
            payload, status = handler('unknown')
            self.assertEqual(status, 200, payload)
            self.assertTrue(payload['success'])
        self.assertEqual(payload['missing'][0]['jp_name'], '未登録')
        self.tcgdex.assert_not_called()


class LegacyHooksTests(WiringCase):
    def test_hub_only_japanese_snapshot_search_tags_and_detail_agree(self):
        self.seed(FIRE, hub=True)
        self.hub.bind_alias('ptcgtw_variant', 'v_81', self.hub.resolve_to_logical(card_id='201'), 'tw:201')
        self.sql('INSERT INTO imported_decks(deck_code,card_list) VALUES (?,?)', 'jp', '[{"id": 81, "c": 2}]')
        routes.request.args = {'q': FIRE['name']}
        listing = routes.get_japanese_decks()
        self.assertEqual(listing['total'], 1)
        self.assertEqual(listing['decks'][0]['tags'], [FIRE['name'] + ':2'])
        detail = routes.get_japanese_deck_content('jp')
        self.assertEqual([card['card_id'] for card in detail['deck']], ['201', '201'])
        self.assertEqual(detail['fallback_count'], 0)
        self.session.get.assert_not_called()

    def test_variant_alias_wins_over_stale_mapping_and_index_uses_hub_name(self):
        self.seed(FIRE, TOOL, hub=True)
        self.hub.bind_alias('ptcgtw_variant', 'v_81', self.hub.resolve_to_logical(card_id='201'), 'tw:201')
        self.sql("INSERT INTO id_mapping(external_variant_id,local_card_id) VALUES (81,'301')")
        with patch.object(resolver, '_fetch_mapping', side_effect=AssertionError('legacy mapping')):
            hit = resolver.resolve_variant(self.db.cursor(), 'v_81')
            self.assertEqual(hit['card_row']['name'], FIRE['name'])
            self.assertTrue(hit['card_row']['skills_json'])
            self.db.commit()
            with patch.object(deck_updater, 'fetch_deck_from_api', return_value=[{'variant_id': 'v_81', '張數': 2}]):
                self.assertEqual(deck_updater.process_deck_detail('deck'), 'new')
        self.assertEqual(self.db.execute('SELECT local_card_id,quantity FROM deck_cards').fetchall(), [('201', 2)])
        self.assertEqual(self.db.execute('SELECT card_name,count FROM deck_search_index').fetchall(), [(FIRE['name'], 2)])
        self.session.get.assert_not_called()

    def test_legacy_and_network_matches_bind_exact_printings_through_deck_updater(self):
        self.seed(FIRE, ALT)
        self.sql("INSERT INTO id_mapping(external_variant_id,local_card_id) VALUES (11,'201')")
        # Bind the budget stub at the resolver's import site. Other test
        # modules may have loaded a separate copy of the transport.
        get = self.enterContext(patch.object(resolver.update_http, 'request'))
        get.return_value.status_code = 200
        get.return_value.json.return_value = {'success': True, 'data': {
            'name_tw': ALT['name'], 'set_code': 'sv4a', 'set_no': '349'}}
        with patch.object(deck_updater, 'fetch_deck_from_api', return_value=[
                {'variant_id': 11, '張數': 1}, {'variant_id': 12, '張数': 3}]):
            self.assertEqual(deck_updater.process_deck_detail('art'), 'new')
        self.session.get.assert_not_called()
        get.assert_called_once_with(resolver.PTCGTW_CARD_API + resolver.PTCGTW_API_PARAMS + '12',
                                    session=self.session, timeout=10, headers=resolver.DEFAULT_HEADERS)
        self.assertEqual(self.scalar('SELECT count FROM deck_search_index'), 4)
        self.sql('DELETE FROM id_mapping')
        self.assertIsNone(resolver.resolve_variant(self.db.cursor(), 11)['local_card_id'])
        for variant, expected in [(12, '101')]:
            hit = resolver.resolve_variant(self.db.cursor(), variant)
            self.assertEqual((hit['source'], hit['local_card_id']), ('identity_hub', expected))
        get.assert_called_once()
        self.session.get.assert_not_called()

    def test_provisional_promotion_relinks_alias_locale_and_logical(self):
        ident = self.hub.upsert_card_record({'card_id': 'prov_x', 'name': '暫名', 'set_code': 'NEW',
                                              'set_number': '4'}, region='prov')
        self.hub.bind_alias('ptcgtw_variant', 123, **ident)
        self.promote()
        self.hub.upsert_card_record(FIRE)
        self.assertTrue(self.hub.replace_provisional_identity('prov_x','201'))
        self.assertEqual(self.hub.resolve_to_logical(card_id='prov_x'), self.hub.resolve_to_logical(card_id='201'))
        self.assertEqual(self.hub.resolve_to_tw_printing(external_source='ptcgtw_variant', external_key=123)['card_id'],
                         '201')
        self.assertEqual(get_binding(self.db.cursor(), 'prov|NEW|4')['printing_id'], 'tw:201')
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM card_printings WHERE region='prov'"), 0)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM logical_cards'), 1)

    def test_provisional_save_and_crawler_promotion_use_only_persisted_card_fields(self):
        parsed = {**FIRE, 'logical_card_key': 'untrusted', 'source_system': 'official_jp'}
        temp_id = provisional.save_provisional(parsed, 'example.png')['temp_card_id']
        pending = self.hub.get_printing_for_card_id(temp_id)
        self.assertNotEqual(pending['logical_card_key'], 'untrusted')
        self.assertEqual(pending['source_system'], 'provisional')
        self.sql('INSERT INTO decks VALUES (?,?)', 'saved', json.dumps([{'card_id': temp_id}]))
        data = dict.fromkeys('weakness_type weakness_value resistance_type resistance_value image_url_source '
                             'evolution_stage evolves_from'.split(), '')
        data.update(FIRE, retreat_cost=2, rarity='RR')
        with patch.object(crawler, '_standard_marks', return_value=['G']):
            crawler.save_card_with_context(data, {'set_code': FIRE['set_code'], 'set_name': 'test', 'skip_images': True})
        self.assertEqual(self.hub.resolve_to_logical(card_id=temp_id), self.hub.resolve_to_logical(card_id='201'))
        self.assertEqual(self.hub.get_printing_for_card_id(temp_id)['source_system'], 'provisional')
        self.assertEqual(json.loads(self.scalar('SELECT content FROM decks')), [{'card_id': temp_id}])

    def test_tw_crawler_upsert_and_ptcgsp_worker(self):
        self.crawl()
        self.assertEqual(self.hub.get_printing_for_card_id('201')['artist'], 'updated')
        self.assertEqual(self.hub.resolve_to_tw_printing(external_source='ptcgsp', external_key=777)['card_id'], '201')
        self.assertEqual(get_binding(self.db.cursor(), 'jp|SV3|66')['source_name'], JP['name'])
        self.assertEqual(self.scalar('SELECT canonical_jp_name FROM logical_cards'), JP['name'])
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM card_printings'), 1)

    def test_ptcgsp_name_collision_does_not_assign_the_wrong_rules(self):
        self.crawl()
        self.seed(OTHER)
        tasks = Mock()
        tasks.get.side_effect = [('202', OTHER['name'], 'SV3', '067/108'), queue.Empty()]
        with patch.object(crawler, 'fetch_japanese_data', return_value=(JP['name'], '777')):
            crawler.jp_worker_robot(1, tasks)
        self.assertIsNone(self.hub.resolve_to_logical(source='ptcgsp', external_key='777'))
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM logical_cards'), 2)

    def test_partial_006_does_not_poison_tw_crawl_or_legacy_resolution(self):
        self.sql('DROP TABLE external_card_aliases')
        with self.assertLogs('services.card_identity.hooks', 'WARNING'):
            self.crawl()
            self.sql("INSERT INTO id_mapping(external_variant_id,local_card_id) VALUES (11,'201')")
            self.assertEqual(resolver.resolve_variant(self.db.cursor(), 11)['local_card_id'], '201')
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM logical_cards'), 0)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM cards'), 1)
        self.session.get.assert_not_called()


class RouteTests(WiringCase):
    def test_tcgdex_save_preserves_official_rows_and_chinese_name(self):
        self.seed(FIRE, JP, {**JP, 'card_id': 'jpSV3-066', 'chinese_name': '舊名'})
        before = self.db.execute('SELECT * FROM jp_cards ORDER BY card_id').fetchall()
        with patch.object(routes, 'record_tcgdex_card_to_hub', wraps=routes.record_tcgdex_card_to_hub) as record:
            returned = routes.save_tcgdex_jp_card({**DEX, 'name': 'バックアップ'})
        record.assert_called_once()
        self.assertEqual((returned['card_id'], returned['chinese_name']), ('jpSV3-066', '舊名'))
        self.assertEqual(returned['image_file'], 'https://example.invalid/card/high.webp')
        self.assertEqual(before, self.db.execute('SELECT * FROM jp_cards ORDER BY card_id').fetchall())
        self.assertEqual(self.hub.resolve_to_tw_printing(external_source='tcgdex', external_key=DEX['id'])['card_id'], '201')
        self.assertEqual(get_binding(self.db.cursor(), 'jp|SV3|66')['tw_card_id'], '201')
        self.assertIsNone(routes.save_tcgdex_jp_card({}))

    def test_tcgdex_variant_roundtrip_without_jp_cards_writes(self):
        self.seed(FIRE)
        with patch.object(routes, 'find_japanese_card', return_value=DEX) as find:
            result = routes.get_card_variants('201')
            self.assertEqual(result['jp']['card_id'], 'jpSV3-066')
            self.assertEqual(routes.get_card_variants('201'), result)
            self.assertEqual(routes.get_card_variants('jpSV3-066')['tw'], result['tw'])
            find.assert_called_once()
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM jp_cards'), 0)
        routes.request.json = {'ids': ['jpSV3-066']}
        detail = routes.get_jp_cards_batch()[0]
        self.assertEqual((detail['language'], detail['skills'][0]['name']), ('jp', 'テスト'))

    def test_tcgdex_search_records_both_locales_and_prefixed_batch_id(self):
        bridge = Mock()
        bridge.search_and_get_target_only.side_effect = [[DEX], [{**DEX, 'name': FIRE['name']}]]
        with patch.object(routes, 'get_bridge', return_value=bridge):
            routes.request.args = {'q': FIRE['name']}
            self.assertEqual(routes.search_jp_cards()[0]['card_id'], 'jpSV3-066')
            routes.request.args = {'q': JP['name']}
            self.assertEqual(routes.search_cards()[0]['card_id'], DEX['id'])
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM card_printings WHERE source_system='tcgdex'"), 0)
        routes.request.json = {'ids': ['jpSV3-066']}
        self.assertEqual(routes.get_jp_cards_batch()[0]['name'], JP['name'])
        routes.request.json = {'ids': [DEX['id']]}
        self.assertEqual(routes.get_cards_batch()[0]['name'], FIRE['name'])

    def test_sibling_switch_and_bidirectional_search_and_rule_detail(self):
        self.seed(ALT, JP, hub=False)
        tw = self.hub.upsert_card_record(ALT)
        self.hub.upsert_card_record(JP, region='jp', logical_card_key=tw['logical_card_key'])
        self.sql('INSERT INTO processed_cards(card_id,predicates) VALUES (?,?)', JP['card_id'], '[{"kind":"test"}]')
        with patch.object(routes, 'fetch_variant_by_set', side_effect=AssertionError('set fallback')), \
             patch.object(routes, '_tcgdex_search_cross_lang', side_effect=AssertionError('remote')):
            for source in (ALT, JP):
                result = routes.get_card_variants(source['card_id'])
                self.assertEqual(set(result), {'jp', 'tw'})
                self.assertEqual(result['tw']['card_id'], ALT['card_id'])
                self.assertEqual(result['jp']['card_id'], JP['card_id'])
                self.assertEqual(set(result['jp']), {'card_id', 'name', 'image_url'})
            routes.request.args = {'q': JP['name']}
            self.assertEqual(routes.search_cards()[0]['card_id'], ALT['card_id'])
            routes.request.args = {'q': ALT['name']}
            self.assertEqual(routes.search_jp_cards()[0]['card_id'], JP['card_id'])
        routes.request.json = {'ids': [ALT['card_id']]}
        self.assertEqual(routes.get_cards_batch()[0]['logic']['predicates'], [{'kind': 'test'}])

    def test_reviewed_jp_variant_wins_over_exact_set_and_number(self):
        self.seed(FIRE, ALT, JP, hub=True)
        self.sql("UPDATE card_locale_bindings SET tw_card_id='101', status='approved' WHERE source_key='jp|SV3|66'")
        self.assertEqual(routes.get_card_variants(JP['card_id'])['tw']['card_id'], '101')
        self.assertEqual(repository.find_local_tw_card(self.db.cursor(), 'sv3', '66', use_tcgdex=False), '101')

    def test_admin_auth_backfill_and_manifest_or_full_contract(self):
        self.seed(FIRE, ALT, JP)
        for handler in (HANDLERS['POST', BACKFILL], HANDLERS['GET', CONTRACT]):
            with patch.object(routes.current_user, 'is_authenticated', False):
                self.assertEqual(handler()[1], 401)
            with patch.object(routes.current_user, 'is_admin', False):
                self.assertEqual(handler()[1], 403)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM logical_cards'), 0)
        result = HANDLERS['POST', BACKFILL]()
        self.assertTrue(result['success'])
        self.assertEqual((result['counts']['cards'], result['counts']['jp_cards']), (2, 1))
        summary = HANDLERS['GET', CONTRACT]()
        self.assertNotIn('contract', summary)
        self.assertEqual(summary['manifest']['counts']['printings'], 3)
        routes.request.args = {'full': 'true'}
        full = HANDLERS['GET', CONTRACT]()
        self.assertEqual(full['contract']['cards-manifest.json'], summary['manifest'])
        self.assertEqual(len(full['contract']), 4)
        json.dumps(full)

    def test_compile_wired_modules(self):
        paths = [Path(__file__), BACKEND / 'routes.py']
        for module in ('card_identity/hooks', 'card_identity/_db', 'card_identity/backfill', 'card_identity/hub',
                       'card_identity/live_exporter', 'limitless_decks/repository', 'limitless_decks/updater',
                       'crawler/crawler', 'deck_importer/deck_updater', 'deck_importer/card_resolver', 'provisional_cards'):
            paths.append(BACKEND / 'services' / (module + '.py'))
        for i, path in enumerate(paths):
            py_compile.compile(str(path), cfile=str(self.path.with_suffix(f'.{i}.pyc')), doraise=True)


class BeforeMigrationTests(WiringCase):
    migrated = False

    def test_pre006_crawl_and_provisional_promotion(self):
        self.crawl()
        self.sql('DELETE FROM cards')
        self.promote()
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM sqlite_master WHERE name='card_printings'"), 0)

    def test_pre006_resolver_limitless_and_live_legacy_fallback(self):
        self.seed(FIRE)
        self.sql("INSERT INTO id_mapping(external_variant_id,local_card_id) VALUES (15,'201')")
        result = resolver.resolve_variant(self.db.cursor(), 'v_15')
        self.assertEqual(result['source'], 'id_mapping')
        self.db.commit()
        self.sync()
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM limitless_card_mapping'), 1)
        self.assertEqual(repository.get_deck_cards('jp-42')['cards'][0]['card_id'], '201')
        self.remote('2 Charizard ex OBF 125')
        result = self.live([FIRE, FIRE, ENERGY])
        self.assertTrue(result['success'])
        self.assertIn('2 Charizard ex OBF 125', result['deck_string'])
        self.assertIn('8 Basic {W} Energy SVE 3', result['deck_string'])
        self.post.assert_called_once()

    def test_pre006_admin_unavailable_variant_sql_and_tcgdex_return_shape(self):
        self.seed(FIRE, {**JP, 'set_code': FIRE['set_code']})
        self.assertEqual(routes.get_card_variants('201')['jp']['card_id'], JP['card_id'])
        self.assertEqual(routes.save_tcgdex_jp_card(DEX), routes.tcgdex_card_to_jp_row(DEX))
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM jp_cards'), 1)
        for handler in (HANDLERS['POST', BACKFILL], HANDLERS['GET', CONTRACT]):
            body, status = handler()
            self.assertEqual(status, 503)
            self.assertIn('006', body['error'])


if __name__ == '__main__':
    unittest.main()
