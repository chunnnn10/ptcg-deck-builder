"""No network: Flask + migrated temporary PostgreSQL 16 (Unix socket only)."""
import unittest
from unittest.mock import patch

import test_phase4_1_jobs_and_locks as base
import test_phase4_4b_documents as docs


def setUpModule():
    global service
    docs.setUpModule()
    from services import studio_search as service


class StudioSearchTests(unittest.TestCase):
    sql = base.PostgreSQL16Tests.sql
    client = docs.DocumentTests.client

    @classmethod
    def setUpClass(cls):
        docs.DocumentTests.setUpClass.__func__(cls)

    def setUp(self):
        docs.DocumentTests.setUp(self)
        self.sql("""
            TRUNCATE jp_cards, card_locale_bindings CASCADE;
            INSERT INTO cards(card_id,name,card_type,sub_type,element_type,set_code,set_number,
                              regulation_mark,image_file,japanese_name,skills_json) VALUES
                ('c_71','潮汐鯨','Pokémon','Stage 1','Water','O3','071/180','H','whale.jpg','シオクジラ','[{"name":"潮湧"}]'),
                ('c_72','潮汐鯨','Pokémon','Stage 1','Water','O3','072','H','whale2.jpg','シオクジラ','[]'),
                ('placeholder::c_73','潮汐鯨','Pokémon','Stage 1','Water','O3','073','H',NULL,NULL,'[]'),
                ('cX71','船長的羅盤','Trainer','Pokémon Tool',NULL,'O3','091','D',NULL,'海時計','[]');
            INSERT INTO jp_cards(card_id,name,card_type,sub_type,element_type,set_code,set_number,
                                 regulation_mark,image_file,chinese_name,skills_json) VALUES
                ('jp91','シオクジラ','Pokémon','Stage 1','Water','O3','71','H','shio.jpg','潮汐鯨','[{"name":"シオ"}]'),
                ('jp99','マリンベル','Trainer','Item',NULL,'O8','99','D','bell.jpg','貝殼鈴','[]');
            INSERT INTO logical_cards(logical_card_key,card_supertype,card_subtype,canonical_tw_name,canonical_jp_name)
                VALUES ('whale','pokemon','Stage 1','潮汐鯨','シオクジラ');
            INSERT INTO card_printings(printing_id,logical_card_key,region,source_system,legacy_card_id,jp_pivot_key,set_code,set_number)
                VALUES ('tw:c_71','whale','tw','official_tw','c_71','O3:71','O3','71'),
                       ('tw:c_72','whale','tw','official_tw','c_72','O3:72','O3','72'),
                       ('jp:jp91','whale','jp','official_jp','jp91','O3:71','O3','71');
        """)
        self.enterContext(patch.object(base.routes, '_tcgdex_search_cross_lang', side_effect=AssertionError('remote')))

    def test_bidirectional_search_to_variant_to_exact_batch_and_deckv2(self):
        for lang, query, expected in [('tw', 'シオクジラ', {'c_71', 'c_72'}), ('jp', '潮汐鯨', {'jp91'})]:
            path = '/api/jp' if lang == 'jp' else '/api'
            res = self.alice.get(path + '/search', query_string=dict(q=query, type='Pokémon', element='Water',
                                                                    stage='Stage 1', regulation='standard'))
            self.assertEqual(res.status_code, 200)
            self.assertEqual({c['card_id'] for c in res.json}, expected)
            for card in res.json:
                self.assertEqual(card['language'], lang)
                self.assertNotIn('skills', card)
                details = self.alice.post(path + '/cards/batch', json={'ids': [card['card_id']]}).json
                self.assertEqual([d['card_id'] for d in details], [card['card_id']])
                self.assertTrue(details[0]['skills'] or card['card_id'] == 'c_72')
                variants = self.alice.get('/api/card/variants/' + card['card_id'], query_string={'language': lang}).json
                self.assertEqual({v['printingId'] for v in variants['variants'] if v['same_rules']}, {'c_71','c_72','jp91'})
        deck = {'schemaVersion': 2, 'lines': [{'printingId': k, 'qty': 1} for k in ('tw:c_71', 'jp:jp91', 'c_72')]}
        check = self.guest.post('/api/deck/validate', json={'content': deck, 'include_faces': True})
        self.assertEqual(check.json['faces']['jp:jp91']['image_url'], '/images_jp/shio.jpg')
        self.assertEqual(self.sql('SELECT id FROM user_workspace'), [])

    def test_permissions_apply_to_all_reads_including_variant_list(self):
        with patch.object(base.routes.security, 'check_anon_quota', return_value=True):
            for path in ('/api/search?q=1', '/api/jp/search?q=2', '/api/card/variants/c_71?language=tw',
                         '/api/cards/batch', '/api/jp/cards/batch'):
                res = self.guest.post(path, json={'ids': ['c_71']}) if path.endswith('/batch') else self.guest.get(path)
                self.assertEqual((res.status_code, res.headers.get('X-Need-Login')), (429, '1'))

    def local(self, lang, query, **f):
        rows, _, _ = service.search_local(base.database.get_db_connection, base.routes._cross_language_filter,
            lang, query, False, f.get('type'), f.get('element'), f.get('stage'), f.get('regulation'))
        return [row['card_id'] for row in rows]

    def test_read_only_local_alias_number_literals_and_filters(self):
        self.assertEqual(self.local('tw', 'シオクジラ', element='Water', stage='Stage 1'), ['c_71','c_72'])
        self.assertEqual(self.local('tw', '海時計', type='Pokémon Tool', regulation='expanded'), ['cX71'])
        self.assertEqual(self.local('jp', '貝殼鈴', type='Item'), ['jp99'])
        self.assertEqual(self.local('jp', 'ﾏﾘﾝﾍﾞﾙ', regulation='standard'), [])
        self.assertEqual(self.local('jp', 'ﾏﾘﾝﾍﾞﾙ'), ['jp99'])
        self.assertEqual(self.local('tw', 'o3　０７１'), ['c_71'])
        self.assertEqual(self.local('jp', 'O3-071'), ['jp91'])
        self.assertEqual(self.local('tw', 'c_71'), ['c_71'])
        self.assertEqual(self.local('tw', '%'), [])
        self.assertEqual(self.local('tw', ''), [])

    def test_rank_before_limit_and_fail_closed_when_catalog_or_marks_unavailable(self):
        self.sql("INSERT INTO cards(card_id,name,card_type) SELECT 'prefix-' || n, 'c_71', 'Pokémon' FROM generate_series(1,70) n")
        rows = self.local('tw', 'c_71')
        self.assertEqual((len(rows), rows[0]), (50, 'c_71'))
        self.assertEqual(self.local('tw', 'Ｃ_７１')[0], 'c_71')
        with patch.object(base.database, 'get_db_connection', return_value=None), self.assertRaises(service.CatalogUnavailable):
            self.local('tw', 'c_71')
        before = self.sql('SELECT mark FROM regulation_settings WHERE is_standard')
        try:
            self.sql('UPDATE regulation_settings SET is_standard=FALSE')
            with self.assertRaises(service.CatalogUnavailable):
                self.local('tw', '', regulation='standard')
        finally:
            self.sql('UPDATE regulation_settings SET is_standard=TRUE WHERE mark=ANY(%s)', ([r['mark'] for r in before],))
