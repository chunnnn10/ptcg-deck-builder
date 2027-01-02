"""Studio print evidence on a disposable socket-only PG16; synthetic catalogues only."""
import unittest
from unittest.mock import patch

import test_phase4_1_jobs_and_locks as base
import test_phase4_4b_documents as docs


def setUpModule():
    docs.setUpModule()


class PrintingMarksTests(unittest.TestCase):
    sql = base.PostgreSQL16Tests.sql
    client = docs.DocumentTests.client

    @classmethod
    def setUpClass(cls):
        docs.DocumentTests.setUpClass.__func__(cls)

    def setUp(self):
        docs.DocumentTests.setUp(self)
        self.enterContext(patch.dict(base.routes._dex_cache, clear=True))
        for name in ('find_chinese_card', 'find_japanese_card', 'fetch_tcgdex_card_by_set', 'get_bridge'):
            self.enterContext(patch.object(base.routes, name, side_effect=AssertionError('unexpected fallback')))
        self.sql("""
            TRUNCATE jp_cards, card_locale_bindings CASCADE;
            INSERT INTO cards(card_id, name, card_type, regulation_mark, source) VALUES
                ('early','起步','Pokémon','D','official'), ('legacy','起步','Pokémon','A','official'),
                ('prov_one','起步','Pokémon','C','provisional'), ('blank','起步','Pokémon','','official');
            INSERT INTO jp_cards(card_id, name, card_type, regulation_mark, set_code, set_number) VALUES
                ('jp01','スタート','Pokémon','C','T1','01'), ('jp02','スタート','Pokémon','A','T1','02'),
                ('legacy','スタート','Pokémon','H','T1','03');
            INSERT INTO logical_cards(logical_card_key, card_supertype, canonical_tw_name, regulation_marks) VALUES
                ('renewed','pokemon','起步','["Z"]'), ('older','pokemon','起步','["H"]'),
                ('unconfirmed','pokemon','起步','["H"]');
            INSERT INTO card_printings(printing_id, logical_card_key, region, source_system, legacy_card_id,
                                       regulation_mark, is_provisional) VALUES
                ('tw:early','renewed','tw','official_tw','early','D',false),
                ('tw:starter','renewed','tw','official_tw','starter','H',false),
                ('tw:extra','renewed','tw','official_tw','extra','H',false),
                ('jp:jp01','renewed','jp','official_jp','jp01','C',false),
                ('tw:rotated','older','tw','official_tw','rotated','A',false),
                ('jp:legacy','older','jp','official_jp','legacy','H',false),
                ('tw:blank','unconfirmed','tw','official_tw','blank','',false),
                ('jp:jp02','unconfirmed','jp','official_jp','jp02','A',false),
                ('prov:prov_one','unconfirmed','prov','provisional','prov_one','C',true),
                ('tw:draft','unconfirmed','tw','official_tw','draft','H',true),
                ('tw:tcgdex:T1-02','unconfirmed','tw','tcgdex','T1-02','H',false);
        """)

    def assertEvidence(self, card, native, marks):
        self.assertEqual(card['regulation_mark'], native)
        self.assertEqual(card['regulation_marks'], marks)
        self.assertIs(card['legality_verified'], bool(marks))

    def test_search_and_batch_match_validation_by_print_not_name_or_legacy_id(self):
        tw = {'starter': ('H', ['D', 'H']), 'early': ('D', ['D', 'H']), 'rotated': ('A', ['A']),
              'legacy': ('A', []), 'blank': ('', []), 'prov_one': ('C', [])}
        jp = {'jp01': ('C', ['D', 'H']), 'jp02': ('A', []), 'legacy': ('H', ['A'])}
        for prefix, query, expected in [('/api', '起步', tw), ('/api/jp', 'スタート', jp)]:
            for response in (self.alice.get(prefix + '/search', query_string={'q': query}),
                             self.alice.get(prefix + '/search', query_string={'q': query, 'full': 1}),
                             self.alice.post(prefix + '/cards/batch', json={'ids': list(expected)})):
                self.assertEqual(response.status_code, 200)
                self.assertCountEqual([r['card_id'] for r in response.json], expected)
                for card in response.json:
                    self.assertEvidence(card, *expected[card['card_id']])

        # Same-rule reprints inform the editor but do not change the native-mark search filter.
        self.assertEqual([r['card_id'] for r in self.alice.get('/api/search?q=起步&regulation=standard').json],
                         ['starter'])
        expected = {**tw, 'jp01': jp['jp01'], 'jp02': jp['jp02'], 'jp:legacy': jp['legacy']}
        deck = [{'printingId': pid, 'qty': 1} for pid in expected]
        check = self.alice.post('/api/deck/validate', json={'content': deck, 'include_faces': True}).json
        for pid, (native, marks) in expected.items():
            face = check['faces'][pid]
            self.assertEqual(face['regulation_mark'], native)
            self.assertEqual(set(face['regulation_marks']), set(marks))
            self.assertIs(face['legality_verified'], bool(marks))
        report = check['validation']
        self.assertEqual({r['printingId'] for r in report['violations'] if r['code'] == 'rotation'},
                         {'rotated', 'legacy', 'jp:legacy'})
        self.assertEqual({r['printingId'] for r in report['unverified_cards']}, {'prov_one', 'jp02', 'blank'})

    def test_provisional_needs_exact_print_and_official_sibling_not_a_display_mark(self):
        self.sql("""UPDATE card_printings SET logical_card_key='renewed' WHERE printing_id='prov:prov_one';
                    INSERT INTO cards(card_id,name,card_type,source,regulation_mark)
                        VALUES ('manual','暫定','Pokémon','provisional','D')""")
        linked = self.alice.get('/api/search?q=prov_one').json[0]
        self.assertEvidence(linked, 'C', ['D', 'H'])
        # Custom IDs do not always carry a prov_ prefix. Keep provenance on the slim path too.
        for card in (self.alice.get('/api/search?q=manual').json[0],
                     self.alice.get('/api/card/variants/manual?language=tw').json['tw'],
                     self.alice.post('/api/cards/batch', json={'ids': ['manual']}).json[0]):
            self.assertEqual(card['source'], 'provisional')
            self.assertEvidence(card, 'D', [])

    def test_variant_switch_and_exact_batch_preserve_native_and_reprint_marks(self):
        for cid, lang in [('early', 'tw'), ('jp01', 'jp')]:
            data = self.alice.get('/api/card/variants/' + cid, query_string={'language': lang}).json
            for row in [data['tw'], data['jp'], *data['variants']]:
                native = {'early': 'D', 'starter': 'H', 'jp01': 'C'}[row['card_id']]
                self.assertEvidence(row, native, ['D', 'H'])
            self.assertEqual({r['printingId'] for r in data['variants']}, {'early', 'starter', 'jp01'})
        detail = self.alice.post('/api/cards/batch', json={'ids': ['first.jpg']}).json
        self.assertEvidence(detail[0], 'H', ['D', 'H'])
        legacy = self.alice.get('/api/card/variants/early').json
        self.assertEqual(set(legacy['jp']), {'card_id', 'name', 'image_url'})

    def test_set_match_cannot_transfer_evidence_and_rejection_still_hides_other_language(self):
        self.sql("""DELETE FROM card_printings WHERE printing_id='jp:legacy';
                    UPDATE cards SET set_code='T1', set_number='02' WHERE card_id='rotated'""")
        # Same set number, two different rules: jp02 must not inherit rotated's A.
        data = self.alice.get('/api/card/variants/rotated?language=tw').json
        self.assertEvidence(data['tw'], 'A', ['A'])
        self.assertEvidence(data['jp'], 'A', [])
        other = next(r for r in data['variants'] if r['language'] == 'jp')
        self.assertFalse(other['same_rules'])
        self.assertEvidence(other, 'A', [])
        self.sql("INSERT INTO card_locale_bindings(source_key,status) VALUES ('jp|T1|1','rejected')")
        rejected = self.alice.get('/api/card/variants/jp01?language=jp').json
        self.assertIsNone(rejected['tw'])
        self.assertEqual([r['printingId'] for r in rejected['variants']], ['jp01'])
        self.assertEvidence(rejected['jp'], 'C', ['D', 'H'])

    def test_tcgdex_search_cache_and_variant_never_attest_a_native_mark(self):
        dex = dict(id='T1-02', name='Test', regulationMark='D', set={'id': 'T1'}, localId='02')
        with patch.object(base.routes, 'get_bridge') as bridge:
            bridge.return_value.search_and_get_target_only.return_value = [dex]
            for path, query, cid in [('/api', 'サンプル', 'T1-02'), ('/api/jp', '虛構', 'jpT1-02')]:
                search = self.alice.get(path + '/search', query_string={'q': query}).json
                self.assertEvidence(search[0], 'D', [])
                cached = self.alice.post(path + '/cards/batch', json={'ids': [cid]}).json
                self.assertEvidence(cached[0], 'D', [])
        # The suggested Hub group has an official reprint, but the raw Dex ID
        # used to add the card is not the Hub's namespaced printing ID.
        self.sql("UPDATE card_printings SET logical_card_key='renewed' WHERE source_system='tcgdex'")
        data = self.alice.get('/api/card/variants/jp01?language=jp').json
        self.assertEvidence(next(v for v in data['variants'] if v['card_id'] == 'T1-02'), 'D', [])
        # The other-language face may also arrive after the read connection closes.
        self.sql("DELETE FROM card_printings WHERE logical_card_key='unconfirmed' AND region='tw'")
        with patch.object(base.routes, 'find_chinese_card', return_value=dex) as fallback:
            data = self.alice.get('/api/card/variants/jp02?language=jp').json
            fallback.assert_called_once_with('T1', '02')
            self.assertEvidence(data['tw'], 'D', [])

    def test_connection_and_sql_count_do_not_grow_per_print(self):
        import psycopg2.extras
        real = base.database.get_db_connection
        queries = []

        class Cursor(psycopg2.extras.RealDictCursor):
            def execute(self, query, vars=None):
                queries.append(query)
                return super().execute(query, vars)

        def connect():
            conn = real()
            conn.set_session(readonly=True)
            conn.cursor_factory = Cursor
            return conn

        def cost(path, view, ids=None):
            queries.clear()
            body = {'ids': ids} if ids else None
            with base.app.app.test_request_context(path, method='POST' if ids else 'GET', json=body), \
                    patch.object(base.database, 'get_db_connection', side_effect=connect) as opened:
                self.assertEqual(view().status_code, 200)
                opened.assert_called_once_with()
            return len(queries)

        r = base.routes
        self.assertEqual(cost('/api/search?q=early', r.search_cards), cost('/api/search?q=起步', r.search_cards))
        self.assertEqual(cost('/api/jp/search?q=jp01', r.search_jp_cards),
                         cost('/api/jp/search?q=スタート', r.search_jp_cards))
        self.assertEqual(cost('/api/cards/batch', r.get_cards_batch, ['early']),
                         cost('/api/cards/batch', r.get_cards_batch, ['early', 'starter', 'rotated']))
        self.assertEqual(cost('/api/jp/cards/batch', r.get_jp_cards_batch, ['jp01']),
                         cost('/api/jp/cards/batch', r.get_jp_cards_batch, ['jp01', 'jp02']))
        path = '/api/card/variants/early?language=tw'
        before = cost(path, lambda: r.get_card_variants('early'))
        self.sql("""INSERT INTO card_printings(printing_id,logical_card_key,region,source_system,legacy_card_id)
                    SELECT 'tw:missing'||n,'renewed','tw','official_tw','missing'||n FROM generate_series(1,20) n""")
        self.assertEqual(cost(path, lambda: r.get_card_variants('early')), before)
