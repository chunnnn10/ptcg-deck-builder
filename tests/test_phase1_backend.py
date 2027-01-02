"""Offline regression tests for the Phase 1 backend chains (stdlib + requests)."""
import json
import os
import py_compile
import queue
import re
import sqlite3
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

import requests

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / 'backend'


class Tag:
    """Only the BS4 subset needed by the small HTML fixtures below."""
    def __init__(self, name='', attrs=(), parent=None):
        self.name, self.attrs, self.parent = name, dict(attrs), parent
        self.children = []

    def __getitem__(self, key):
        return self.attrs[key]

    def get(self, key, default=None):
        return self.attrs.get(key, default)

    def get_text(self, strip=False):
        text = ''.join(c if isinstance(c, str) else c.get_text() for c in self.children)
        return text.strip() if strip else text

    def matches(self, part):
        for attr in re.findall(r'\[([a-z-]+)\]', part):
            if attr not in self.attrs:
                return False
        tag, *classes = part.split('[')[0].split('.')
        return (not tag or tag == self.name) and set(classes) <= set(self.get('class', '').split())

    def descendants(self):
        for child in self.children:
            if isinstance(child, Tag):
                yield child
                yield from child.descendants()

    def select(self, css):
        result = []
        for path in css.split(','):
            nodes = [self]
            for part in path.split():
                nodes = [n for node in nodes for n in node.descendants() if n.matches(part)]
            result.extend(nodes)
        return list(dict.fromkeys(result))

    def select_one(self, css):
        return next(iter(self.select(css)), None)

    def find_all(self, name, class_=None):
        return self.select(name + ('.' + class_ if class_ else ''))

    def find(self, name, class_=None):
        return self.select_one(name + ('.' + class_ if class_ else ''))

    def find_parent(self, name='', class_=None):
        node = self.parent
        while node and not node.matches(name + ('.' + class_ if class_ else '')):
            node = node.parent
        return node


class Soup(HTMLParser, Tag):
    def __init__(self, html, parser):
        HTMLParser.__init__(self)
        Tag.__init__(self)
        self.current = self
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        child = Tag(tag, attrs, self.current)
        self.current.children.append(child)
        if tag not in ('input', 'img', 'br', 'meta', 'link', 'hr'):
            self.current = child

    def handle_endtag(self, tag):
        if self.current.name == tag:
            self.current = self.current.parent

    def handle_data(self, data):
        self.current.children.append(data)


def setUpModule():
    global database, routes, crawler, jp, ljp, auto, data_health, provisional, regulation
    global rematcher, repository, meta_field, overrides, resolver, search_index, persistence
    global assistant, tools, embeddings, indexer, rebuild
    modules = {name: ModuleType(name) for name in (
        'psycopg2', 'psycopg2.extras', 'pgvector', 'bs4', 'flask', 'flask_login', 'dotenv',
        'werkzeug', 'werkzeug.utils', 'werkzeug.security', 'itsdangerous',
    )}
    modules['dotenv'].load_dotenv = Mock()
    modules['bs4'].BeautifulSoup = Soup
    modules['bs4'].Tag = Tag
    modules['psycopg2'].extras = modules['psycopg2.extras']
    modules['psycopg2'].connect = Mock(side_effect=AssertionError('unexpected DB access'))
    modules['flask'].Blueprint = lambda *a: SimpleNamespace(before_request=lambda f: f, route=lambda *a, **k: lambda f: f)
    modules['flask'].jsonify = lambda obj: obj
    modules['flask'].request = Mock(args={}, host_url='https://local/')
    modules['flask_login'].login_required = lambda f: f
    modules['flask_login'].UserMixin = object
    modules['flask_login'].current_user = SimpleNamespace(is_authenticated=True, is_admin=True, id='tester')
    for mod, names in [('flask', 'render_template send_from_directory url_for'),
                       ('flask_login', 'login_user logout_user'), ('werkzeug.utils', 'secure_filename'),
                       ('werkzeug.security', 'generate_password_hash check_password_hash'),
                       ('itsdangerous', 'URLSafeTimedSerializer')]:
        for name in names.split():
            setattr(modules[mod], name, Mock())
    unittest.enterModuleContext(patch.dict(sys.modules, modules))
    unittest.enterModuleContext(patch.object(sys, 'path', [str(BACKEND), *sys.path]))
    unittest.enterModuleContext(patch.dict(os.environ, SECRET_KEY="test-ABCDEFGHIJKLMNOPQRSTUVWXYZ-" + os.urandom(16).hex(),
                                          SECURITY_PASSWORD_SALT="test-ABCDEFGHIJKLMNOPQRSTUVWXYZ-" + os.urandom(16).hex()))
    unittest.enterModuleContext(patch.object(requests.Session, 'request', side_effect=AssertionError('network')))
    import database, routes
    from services import card_db_auto_update as auto, data_health, provisional_cards as provisional, regulation
    from services import card_name_overrides as overrides, deck_persistence as persistence
    from services.crawler import crawler, jp_crawler as jp, limitless_jp_crawler as ljp
    from services.limitless_decks import rematcher, repository, meta_field
    from services.deck_importer import card_resolver as resolver, search_index, rebuild_search_index as rebuild
    from services.ai_assistant import assistant, tools, embeddings, indexer


class BackendTest(unittest.TestCase):
    def setUp(self):
        regulation.invalidate_standard_marks()
        self.conn = Mock(closed=0)
        self.cur = self.conn.cursor.return_value
        self.cur.connection = self.conn
        self.cur.fetchone.return_value = None
        self.cur.fetchall.return_value = []
        self.db = self.enterContext(patch.object(database, 'get_db_connection', return_value=self.conn))

    def statements(self, prefix):
        return [call.args for call in self.cur.execute.call_args_list if call.args[0].strip().startswith(prefix)]

    def sqlite(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = lambda cur, row: dict(zip((col[0] for col in cur.description), row))
        cursor = db.cursor()
        self.cur.execute.side_effect = lambda sql, params=(): cursor.execute(sql.replace('%s', '?'), params)
        self.cur.fetchall.side_effect = cursor.fetchall
        self.cur.fetchone.side_effect = cursor.fetchone
        return db

    def test_jp_migration_and_startup_agree_on_keys(self):
        migration = (BACKEND / 'migrations/005_phase1_stability_fixes.sql').read_text(encoding='utf-8')
        startup = ' '.join(database.JP_EXPANSION_PHASE1_DDL)
        for sql in (startup, migration):
            for field in ('pg_id', 'card_set_code'):
                self.assertIn(f'ADD COLUMN IF NOT EXISTS {field} VARCHAR', sql)
            self.assertIn('SET pg_id = set_code', sql)
            self.assertIn('m.set_name = s.set_name', sql)
            self.assertIn('ORDER BY c.set_name, COUNT(*) DESC', sql)

    def test_jp_metadata_pg_and_crawl_slug(self):
        self.cur.fetchone.return_value = {'set_code':'954'}
        html = (ROOT / '參考資料/JP/card-search-page-all.html').read_text(encoding='utf-8')
        with patch.object(requests, 'get', return_value=Mock(status_code=200, text=html)):
            sets = jp.fetch_jp_expansion_meta(persist=True)
        self.assertIn('954', [s['code'] for s in sets])
        inserts = {args[1][0]: args[1] for args in self.statements('INSERT INTO jp_expansion_sets')}
        self.assertEqual(inserts['954'][-2:], ('954', ''))
        self.assertEqual(inserts['SV-P'][-2:], ('SV-P', 'SV-P'))
        page = Soup('<span class="AllNum">1</span><div class="SearchResultList-box">' + ''.join(f'<img data-src="/card_images/large/{slug}/{num}_P.jpg">'
                            for slug, num in [('M5', '050220'), ('m5', '050221'), ('M-P', '050222')])+'</div>', 'html.parser')
        with patch.object(jp, '_fetch', side_effect=[page, None]) as fetch, \
             patch.object(jp, '_crawl_id_list', return_value={'parsed': 3}) as crawl, patch.object(jp.time, 'sleep'):
            jp.crawl_by_expansions(['954'])
        self.assertIn('&pg=954&', fetch.call_args_list[0].args[0])
        self.assertEqual(crawl.call_args.args[0], [50220, 50221, 50222])
        self.assertEqual(self.statements('UPDATE jp_expansion_sets')[-1][1], ('M5', '954', 'M5'))
        self.assertFalse(jp.JP_UPDATE_STATE['running'])

    def test_jp_health_detection_and_daily_no_loop(self):
        db = self.sqlite()
        db.executescript('''
            CREATE TABLE jp_expansion_sets(set_code, pg_id, card_set_code, set_name, sort_order, last_updated);
            CREATE TABLE jp_cards(set_code, set_name);
            INSERT INTO jp_expansion_sets VALUES ('954','954','M5','different',1,NULL),
              ('SV-P',NULL,NULL,'',2,NULL), ('951','951',NULL,'same',3,NULL), ('legacy','950',NULL,'',4,NULL);
            INSERT INTO jp_cards VALUES ('m5',''), ('sv-p','promos'), ('OTHER','same');
        ''')
        # The health view remains a coarse legacy indicator. The scheduler requires a PG manifest.
        sql = jp.build_detect_new_jp_expansions_sql()
        self.assertIn('crawler_manifests', sql)
        self.assertIn('official_jp', sql)
        self.assertEqual([r['set_code'] for r in db.execute(data_health.build_jp_empty_sets_sql())], ['legacy'])
        jp._persist_jp_card_set_code('950', 'M4')
        db.execute("INSERT INTO jp_cards VALUES ('m4','')")
        self.assertEqual(db.execute(data_health.build_jp_empty_sets_sql()).fetchall(), [])
        with patch.object(auto, 'sync_expansion_meta', return_value=(0, 4)), \
             patch.object(auto, 'detect_new_tw_expansion_codes', return_value=[]), \
             patch.object(jp, 'detect_new_jp_expansion_codes', return_value=[]), \
             patch.object(auto.hooks, 'reconcile', return_value=auto.jobs.result()), \
             patch.object(crawler, 'supplement_japanese') as enrich, patch.object(jp, 'crawl_by_expansions') as crawl:
            self.assertEqual(auto.daily_stages()['skip_reason'], 'no_new_sets')
            enrich.assert_called_once()
            crawl.assert_not_called()

    def test_limitless_owns_only_its_own_connections(self):
        self.cur.execute.side_effect = RuntimeError('write failure')
        with self.assertLogs(ljp.logger, level='ERROR'):
            self.assertFalse(ljp.save_to_jp_cards({'name': 'test'}))
            self.assertFalse(ljp.save_to_jp_cards({}, conn=self.conn))
        self.conn.rollback.assert_called_once()  # never roll back a caller-owned connection
        self.conn.close.assert_called_once()
        self.db.assert_called_once()

    def test_limitless_worker_reuses_and_closes_even_after_failure(self):
        session = Mock()
        session.get.return_value.status_code = 200
        with patch.object(requests, 'Session', return_value=session), \
             patch.object(ljp, 'enumerate_cards', return_value=['1','3']), patch.object(crawler.ledger, 'failures'), \
             patch.object(ljp, 'parse_jp_card', side_effect=[{'name': 'one'}, {'name': 'two'}]), \
             patch.object(ljp, 'save_to_jp_cards', side_effect=[True, RuntimeError('failed')]) as save:
            stats = ljp.crawl_set('sv8', 2, num_workers=1, delay=0)
        self.assertEqual((stats['ok'], stats['error']), (1, 1))
        self.db.assert_called_once()
        self.assertEqual([c.kwargs['conn'] for c in save.call_args_list], [self.conn, self.conn])
        self.conn.close.assert_called_once()
        session.close.assert_called_once()

    def test_admin_clear_preserves_mapping_unless_opted_in(self):
        db = self.sqlite()
        for table in ('id_mapping', 'deck_cards', 'deck_search_index', 'imported_decks'):
            db.executescript(f'CREATE TABLE {table}(id); INSERT INTO {table} VALUES (1);')
        for value in (None, 'false', True):
            routes.request.get_json.return_value = {} if value is None else {'clear_id_mapping': value}
            self.assertEqual(routes.clear_all_imported_decks()['id_mapping_cleared'], value is True)
            self.assertEqual(len(db.execute('SELECT * FROM id_mapping').fetchall()), int(value is not True))
        for table in ('deck_cards', 'deck_search_index', 'imported_decks'):
            self.assertEqual(db.execute(f'SELECT * FROM {table}').fetchall(), [])

    def test_save_and_publish_chinese_json(self):
        # Both URLs now take a saved revision, not an untrusted, unversioned deck.
        # Exercise the real validation + serialization, with catalog/DB rows as fixtures.
        def catalog(*args):
            return [dict(pid=key, card_id=key, name=name, card_type=kind, sub_type=sub, region='tw',
                         regulation_marks=['H'], standard_marks=['H'], image_file=key + '.png')
                    for key, name, kind, sub in [('1', '厄鬼椪', 'Pokémon', 'Basic'),
                                                 ('2', '基本水能量', 'Energy', 'Basic Energy')]]
        faces = [dict(id=r['pid'], printingId=r['pid'], legality_verified=True,
                      image_url=routes.card_image_url_for(r, 'images'),
                      **{k: v for k, v in r.items() if k not in ('pid', 'standard_marks')}) for r in catalog()]
        cards = faces[:1] + faces[1:] * 59
        body = dict(request_id='save', base_revision=1, is_public=True)
        row = dict(id='abc', user_id='tester', item_type='deck', name='甲', content=json.dumps(cards),
                   parent_id=None, revision=1, sort_order=0, card_count=60)
        link = dict(id='ABC123', share_revision=1)
        self.cur.fetchone.side_effect = [dict(id='tester'), None, row, None,
                                         dict(row, content_json=row['content']), link] * 2
        with patch.object(routes._db, 'rows', side_effect=catalog), \
                patch.object(routes, 'url_for', return_value='/card/ABC123') as link_path:
            routes.request.get_data.return_value = json.dumps(dict(body, item_id='abc'))
            self.assertTrue(routes.save_deck()['success'])
            routes.request.get_data.return_value = json.dumps(dict(body, request_id='publish'))
            self.assertTrue(routes.publish_workspace_deck('abc')['success'])
            link_path.assert_called_with('main.view_deck', deck_id='ABC123', _external=False)
        self.assertEqual(len(self.statements('INSERT INTO deck_releases')), 2)
        writes = self.statements('INSERT INTO decks')
        self.assertEqual(len(writes), 2)
        for _, params in writes:
            self.assertIn('厄鬼椪', params[2])
            self.assertEqual(json.loads(params[2]), cards)
        self.assertEqual(persistence.build_public_deck_search_params('火'), ('%火%', '%火%', r'%\\u706b%'))

    def test_variant_search_index_rebuild_and_cross_batch(self):
        db = self.sqlite()
        db.executescript('''CREATE TABLE deck_search_index(deck_id, card_name, count, UNIQUE(deck_id, card_name));
            CREATE TABLE cards(card_id, name); INSERT INTO cards VALUES ('a','小火龍'),('b','小火龍');
            CREATE TABLE imported_decks(id,card_list);''')
        db.execute('INSERT INTO imported_decks VALUES (?,?)', (7, json.dumps([{'id': 'a', 'c': 2}, {'id': 'b', 'c': '2'}])))
        with patch.object(rebuild, 'resolve_variant', side_effect=lambda cur, v, **k: {'local_card_id': v}):
            rebuild.rebuild()
        self.assertEqual(db.execute('SELECT count FROM deck_search_index').fetchone()['count'], 4)
        search_index.write_search_index_rows(self.cur, [(7, '小火龍', 1), (8, '小火龍', 2)])
        self.assertEqual([r['count'] for r in db.execute('SELECT count FROM deck_search_index ORDER BY deck_id')], [5, 2])

    def test_incremental_deck_update_aggregates_variants(self):
        from services.deck_importer import deck_updater
        cards = [{'variant_id': 1, '張數': 1}, {'variant_id': 2, '張数': 3}]
        self.cur.fetchone.side_effect = [
            {'id': 42}, {'local_card_id': 'a'}, {'name': '皮卡丘'},
            {'local_card_id': 'b'}, {'name': '皮卡丘'},
        ]
        with patch.object(deck_updater, 'fetch_deck_from_api', return_value=cards), \
             patch.object(deck_updater, 'resolve_variant', side_effect=[{'local_card_id': 'a'}, {'local_card_id': 'b'}]):
            self.assertEqual(deck_updater.process_deck_detail('code'), 'new')
        self.assertEqual(self.statements('DELETE FROM deck_search_index')[0][1], (42,))
        inserts = self.statements('INSERT INTO deck_search_index')
        self.assertEqual([args[1] for args in inserts], [(42, '皮卡丘', 4)])

    def test_rematch_disabled_never_calls_tcgdex(self):
        row = dict(id=11, card_name='unknown', set_code='SV8', set_number='42', section='pokemon')
        with patch.object(repository, '_find_tw_row_via_tcgdex_name') as by_name, \
             patch.object(repository, '_find_tw_by_tcgdex') as by_id, \
             patch.object(repository, 'get_tcgdex_client') as client:
            self.assertEqual(rematcher._rematch_single_row(self.cur, row, use_tcgdex=False), 'missing')
            self.assertGreater(self.cur.execute.call_count, 1)
            for fn in (by_name, by_id, client):
                fn.assert_not_called()
            by_name.return_value = None
            repository.resolve_local_tw_card_row(self.cur, row)
            by_name.assert_called_once()

    def test_shared_overrides_and_legacy_alias(self):
        for module in (resolver, repository):
            self.assertIs(module.JP_TW_NAME_MAP, overrides.JP_TW_NAME_MAP)
            self.assertIs(module.ENERGY_NAME_MAP, overrides.ENERGY_NAME_MAP)
        name = 'ポケモンセンターのお姉さん'
        self.assertEqual(overrides.lookup_tw_name(name), '寶可夢中心的姐姐')
        self.assertIn('寶可夢中心的大姐姐', resolver._candidate_names({'name_jp': name}))
        self.assertEqual(overrides.lookup_energy_name('Basic Fire Energy'), '基本火能量')

    def test_energy_lookup_does_not_match_an_arbitrary_other_energy(self):
        self.assertIsNone(resolver._find_energy_by_name(self.cur, {'name_jp': '基本炎エネルギー'}))
        sql, params = self.cur.execute.call_args_list[0].args
        self.assertIn('基本火能量', params[0])
        self.assertNotIn('基本水能量', params[0])
        self.assertNotIn("LIKE '基本", sql)
        self.assertEqual(sql.count('%s'), len(params))

    def test_meta_names_and_staples(self):
        for en, zh in [('Ogerpon ex', '厄鬼椪'), ('Garganacl', '鹽石巨靈'), ('Nacli', '鹽石巨靈'),
                       ('Joltik', '電電蟲'), ('Wellspring Mask Ogerpon ex', '水井面具')]:
            self.assertEqual(meta_field._family_of(en)[2], zh)
            self.assertEqual(meta_field._family_of(zh)[2], zh)
        pairs = [('fezandipiti', '吉雉雞'), ('shaymin', '謝米'), ('oranguru', '智揮猩'), ('gholdengo', '賽富豪'),
                 ('munkidori', '願增猿'), ('okidogi', '夠讚狗'), ('bloodmoon', '赫月'), ('pecharunt', '桃歹郎'), ('budew', '含羞苞')]
        self.assertEqual(meta_field.STAPLE_FAMILIES, {token for pair in pairs for token in pair})
        for token in meta_field.STAPLE_FAMILIES:
            self.assertTrue(meta_field.classify_pokemon_lines([{'name': token}])['primary']['staple'], token)
        self.assertFalse(meta_field._is_staple('meowth', '喵喵'))
        result = meta_field.classify_pokemon_lines([{'name': '含羞苞'}, {'name': 'Roserade'}])
        self.assertEqual((result['combo_key'], result['primary']['count']), ('roserade', 2))

    def test_provisional_name_only_keeps_snapshots_roles_and_vectors(self):
        self.cur.fetchall.return_value = [{'temp_card_id': 'prov_x', 'name': '皮 卡 丘'}]
        result = provisional.replace_if_official_match('皮卡丘', '123')
        self.assertEqual(result, {'replaced': 0, 'remapped': 0})
        self.assertFalse(self.statements('UPDATE') + self.statements('DELETE'))
        old = {'cards': [{'card_id': 'prov_x', 'name': '皮卡丘'}], 'note': 'prov_x'}
        projected, count = provisional._refresh(old, {'prov_x': {'card_id': '123', 'name': '皮卡丘'}})
        self.assertEqual((count, projected['cards'][0]['card_id'], projected['note']), (1, '123', 'prov_x'))
        self.assertEqual(old['cards'][0]['card_id'], 'prov_x')
        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_not_called()

    def test_provisional_optional_tables_missing_or_empty(self):
        class UndefinedTable(Exception):
            pgcode = '42P01'

        def execute(sql, params=None):
            if 'ai_embeddings' in sql or 'user_workspace_timeline' in sql:
                raise UndefinedTable()
        self.cur.execute.side_effect = execute
        self.cur.fetchall.side_effect = [[{'name': '甲', 'temp_card_id': 'prov_a'}],
                                         [{'id': 'w', 'content': '[{"id":"prov_a"}]'}], [], []]
        result = provisional.replace_if_official_match('甲', '1')
        self.assertEqual(result, {'replaced': 0, 'remapped': 0})
        self.assertFalse(self.statements('UPDATE user_workspace_timeline'))
        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_not_called()

    def test_provisional_unexpected_error_is_atomic(self):
        with patch.object(provisional._db, 'has_table', return_value=True), \
             patch.object(provisional, 'promote', side_effect=RuntimeError('unexpected write error')):
            with self.assertRaises(RuntimeError):
                provisional.replace_if_official_match('甲', '1')
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()
        self.conn.close.assert_called_once()

    def test_dynamic_marks_indexer_assistant_and_admin_invalidation(self):
        self.cur.fetchall.return_value = [{'mark': ' g '}, {'mark': 'K'}]
        self.assertEqual(tools._normalize_marks({'standard_marks': ['H', 'K']}), ['K'])
        self.assertEqual(crawler._regulation_flag_for_mark(None, 'H'), 'Expanded')
        self.cur.fetchall.return_value = []
        self.cur.fetchone.return_value = {'count': 0}
        for lang in ('tw', 'jp'):
            indexer._fetch_card_docs(self.cur, lang, 10, 0)
            self.assertEqual(self.cur.execute.call_args.args[1], (['G', 'K'], 10, 0))
        with patch.object(assistant, 'semantic_search_cards') as search:
            assistant._run_tool('semantic_search_cards', {'query': '測試'}, {})
            self.assertEqual(search.call_args.args[2]['standard_marks'], ['G', 'K'])
        routes.request.json = {'standard_marks': ['L']}
        self.assertTrue(routes.update_regulation_settings()['success'])
        self.cur.fetchall.return_value = [{'mark': 'L'}]
        self.assertEqual(tools._standard_marks(), ['L'])

    def test_regulation_fallback_on_failure_or_empty(self):
        self.db.side_effect = RuntimeError('offline')
        with self.assertLogs('services.regulation', level='WARNING'):
            self.assertEqual(regulation.standard_marks(), list('FGHIJ'))
        self.db.side_effect = None
        self.assertEqual(regulation.standard_marks(), list('FGHIJ'))
        self.conn.close.assert_called_once()

    def test_detail_and_meta_keep_energy_and_legal_reprints_not_rotated_cards(self):
        db = self.sqlite()
        db.execute('CREATE TABLE cards(' + tools._select_columns('cards') + ')')
        db.executemany('INSERT INTO cards(card_id,name,card_type,regulation_mark,hp,element_type,skills_json) '
                       'VALUES(?,?,?,?,?,?,?)', [
                           ('a', '基本草能量', 'Energy', '', None, None, None),
                           ('b', '基本水能量', 'Energy', 'C', None, None, None),
                           ('c', '高級球', 'Trainer', 'D', None, None, None),
                           ('d', '高級球', 'Trainer', 'K', None, None, None),
                           ('e', '特殊能量', 'Energy', 'D', None, None, None),
                           ('f', '皮卡丘', 'Pokémon', 'D', 60, 'Lightning', '[{"name":"舊招"}]'),
                           ('g', '皮卡丘', 'Pokémon', 'K', 60, 'Lightning', '[{"name":"新招"}]'),
                           ('h', '皮卡丘', 'Pokémon', 'C', 60, 'Lightning', '[{"name":"新招"}]'),
                       ])
        cursor = db.cursor()
        def execute(sql, params):
            sql = sql.replace('::jsonb', '').replace('::text', '').replace('= ANY(%s)', 'IN (%s)')
            cursor.execute(sql.replace('%s', '?'), [p[0] if isinstance(p, list) else p for p in params])
        self.cur.execute.side_effect = execute
        self.cur.fetchone.side_effect = cursor.fetchone
        with patch.object(tools, '_logic_columns_ready', return_value=False), \
             patch.object(tools, '_standard_marks', return_value=['K']):
            for cid in 'abcdh':
                self.assertEqual(tools.get_card_detail(cid)['card_id'], cid)
            for cid in 'ef':
                self.assertIsNone(tools.get_card_detail(cid))
            card = tools._normalize_limitless_deck_card({'local_tw_card_id': 'c', 'count': 3}, 'tw')
            self.assertEqual((card['name'], card['card_id'], card['count']), ('高級球', 'c', 3))

    def test_index_changed_content_and_model(self):
        doc = indexer._card_doc({'card_id': 'a', 'name': '皮卡丘'}, 'tw')
        self.cur.rowcount = 0
        self.cur.fetchone.return_value = {'content_hash': embeddings.content_hash(doc['content']), 'model': 'v1'}
        self.assertEqual(indexer._filter_changed_docs(self.cur, [doc], 'v1'), ([], 1, 0))
        self.assertEqual(indexer._filter_changed_docs(self.cur, [doc], 'v2')[0], [doc])
        doc['content'] += ' new text'
        self.assertEqual(indexer._filter_changed_docs(self.cur, [doc], 'v1')[0], [doc])
        self.assertIn('embedding IS NOT NULL', self.cur.execute.call_args.args[0])

    def stub_vector_provider(self):
        self.enterContext(patch.object(tools, 'get_embedding_config', return_value={'embedding_model': 'v1'}))
        self.enterContext(patch.object(tools, 'embed_texts', return_value=[[0.5, 0.5]]))

    def test_stale_card_vector_not_ranked(self):
        self.stub_vector_provider()
        row = {'card_id': 'a', 'name': '皮卡丘', 'regulation_mark': 'K'}
        hit = {'source_id': 'a', 'score': 0.99, 'content_hash': embeddings.content_hash(indexer._card_doc(row, 'tw')['content'])}
        self.cur.fetchall.side_effect = [[hit], [dict(row, description='changed')], [hit], [row]]
        with patch.object(tools, '_expanded_keyword_card_search', return_value=[]), \
             patch.object(tools, '_logic_columns_ready', return_value=False), \
             patch.object(tools, '_standard_marks', return_value=['K']):
            self.assertEqual(tools._split_diagnostics(tools.semantic_search_cards('皮卡丘'))[0], [])
            self.assertEqual(tools.semantic_search_cards('皮卡丘')[0]['card_id'], 'a')

    def test_meta_merges_live_decks_and_rejects_stale_deleted_and_empty_vectors(self):
        self.stub_vector_provider()
        deck = {'deck_id': 'art', 'archetype': 'test', 'cards': [{'name': '皮卡丘', 'count': 2}]}
        self.cur.fetchall.return_value = [deck]
        doc = indexer._fetch_meta_deck_docs(self.cur, 1, 0)[0]
        hit = {'source_type': 'meta_deck', 'source_id': 'art', 'score': 0.9,
               'metadata': {'cards': [{'name': 'old'}]}, 'content_hash': embeddings.content_hash(doc['content'])}
        new = {'deck_id': 'new', 'archetype': 'test'}
        self.cur.fetchall.side_effect = [
            [new], [hit], [deck],
            [new], [hit], [dict(deck, cards=[{'name': 'changed'}])],
            [new], [hit], [],
            [new], [],
            [new, deck], [hit], [deck],
        ]
        results = tools.search_meta_decks('test')
        self.assertEqual([r['deck_id'] for r in results], ['new', 'art'])
        self.assertEqual(results[1]['cards'], deck['cards'])
        for _ in range(3):
            self.assertEqual([r['deck_id'] for r in tools.search_meta_decks('test')], ['new'])
        self.assertEqual([r['deck_id'] for r in tools.search_meta_decks('test')], ['new', 'art'])

    def test_meta_provider_error_still_returns_live_data(self):
        self.cur.fetchall.return_value = [{'deck_id': 'today'}]
        with patch.object(tools, 'embed_texts', side_effect=RuntimeError('offline')):
            decks, notes = tools._split_diagnostics(tools.search_meta_decks('test'))
        self.assertEqual(decks[0]['deck_id'], 'today')
        self.assertTrue(notes)

    def test_offline_modal_real_hk_fixture(self):
        self.assertEqual(Path(crawler._REFERENCE_HTML_PATH).resolve().parent, ROOT / '參考資料/HK')
        with patch.object(requests, 'get', side_effect=requests.ConnectionError('offline')) as get:
            expansions = crawler.fetch_expansion_meta()
        self.assertEqual(get.call_count, 2)  # HK and TW independently
        self.assertEqual(expansions['M4']['name'], '擴充包「忍者飛旋」')
        self.assertGreater(len(expansions), 100)

    def test_ptcgsp_exact_print_and_legacy_fallback(self):
        cards = [{'uid': 'first', 'set_f': {'code': 'sv9'}, 'img_url_f': '/SV9_F_010.jpg'},
                 {'uid': 'wrong', 'set_f': {'code': 'SV2a'}, 'img_url_f': '/SV2a_F_011.jpg'},
                 {'uid': 'exact', 'set_f': {'code': 'SV2a'}, 'img_url_f': '/SV2a_F_010.jpg?rev=3'}]
        for args, uid in [(('sv2A', '10/165'), 'exact'), (('sv2a', '012'), None), ((), None)]:
            summary, detail = Mock(status_code=200), Mock(status_code=200)
            summary.json.return_value = {'data': {'cards': cards}}
            detail.json.return_value = {'data': {'name_j': 'ピカチュウ'}}
            with patch.object(requests, 'get', side_effect=[summary, detail]) as get:
                self.assertEqual(crawler.fetch_japanese_data('皮卡丘', *args), ('ピカチュウ', uid) if uid else (None,None))
                if uid:
                    self.assertEqual(get.call_args.args[0], crawler.JP_API_DETAIL_URL + uid)
                else:
                    get.assert_called_once()

    def test_japanese_worker_passes_printing_and_supports_old_tasks(self):
        tasks = Mock()
        tasks.get.side_effect = [('1', '甲', 'M5', '002/100'), ('2', '乙'), queue.Empty()]
        with patch.object(crawler, 'fetch_japanese_data', return_value=(None, None)) as lookup:
            crawler.jp_worker_robot(1, tasks)
        self.assertEqual([call.args for call in lookup.call_args_list], [('甲', 'M5', '002/100'), ('乙',)])
        self.assertEqual(tasks.task_done.call_count, 2)

    def test_hk_final_evolution_fixture_excludes_siblings(self):
        html = (ROOT / '參考資料/HK/pokemon-asia-pokemon(Pokemon).html').read_text(encoding='utf-8')
        with patch.object(requests, 'get', return_value=Mock(status_code=200, text=html)):
            card = crawler.parse_detail_page('18963')
        self.assertEqual(card['artist'], 'takuyoa')
        self.assertEqual(card['evolves_from'], '呱頭蛙')
        self.assertEqual(card['evolves_to'], '')

    def test_detail_html_fields_and_defaults(self):
        html = '''<h1 class="pageHeader cardDetail">小火龍</h1>
        <div class="cardImage"><img src="/tw/card-img/tw000001.png"></div>
        <span class="number">60</span><span class="collectorNumber">01/50</span>
        <div class="skillInformation"><div class="skill"><span class="skillName">火花</span></div></div>
        <div class="illustrator"><a> Artist One </a></div><div class="rarity"><img alt="SAR"></div>
        <div class="evolution"><ul class="evolutionStep first"><li class="step active"><a>小火龍</a></li>
        <li><ul class="evolutionStep second"><li class="step"><a>火恐龍</a></li></ul></li></ul></div>'''
        with patch.object(requests, 'get', return_value=Mock(status_code=200, text=html)) as get:
            result = crawler.parse_detail_page('1')
            self.assertEqual((result['rarity'], result['artist'], result['evolves_to']), ('SAR', 'Artist One', '火恐龍'))
            get.return_value.text = '<h1 class="pageHeader cardDetail">甲</h1>'
            empty = crawler.parse_detail_page('2')
            self.assertIsNone(empty)  # a header alone is not proof of an official page
        self.assertEqual(crawler._detail_rarity(Soup('<span data-rarity="15"></span>', 'html.parser')), 'SAR')
        option = '<div class="rarityOption"><input name="rarity[]" value="14" checked><label>AR</label></div>'
        self.assertEqual(crawler._detail_rarity(Soup(option, 'html.parser')), 'AR')
        self.assertEqual(crawler._detail_rarity(Soup(option.replace(' checked', ''), 'html.parser')), '')

    def test_py_compile_backend(self):
        # Compile the whole backend, including untracked helpers and standalone scripts.
        with tempfile.TemporaryDirectory() as output:
            for i, path in enumerate(sorted(BACKEND.rglob('*.py'))):
                with self.subTest(file=path.relative_to(ROOT)):
                    py_compile.compile(str(path), cfile=str(Path(output)/f'{i}.pyc'), doraise=True)


if __name__ == '__main__':
    unittest.main()
