"""Read-only editor preflight on an isolated Unix-socket Postgres cluster."""
import unittest
from unittest.mock import patch

import test_phase4_1_jobs_and_locks as base
import test_phase4_4b_documents as docs


def setUpModule():
    docs.setUpModule()


class EditorValidationTests(unittest.TestCase):
    sql = base.PostgreSQL16Tests.sql
    client = docs.DocumentTests.client

    @classmethod
    def setUpClass(cls):
        docs.DocumentTests.setUpClass.__func__(cls)

    def setUp(self):
        docs.DocumentTests.setUp(self)
        self.sql("""TRUNCATE jp_cards;
            INSERT INTO jp_cards(card_id,card_type,name,sub_type,chinese_name,image_file)
                VALUES ('jp87','Pokémon','テスト','Basic','起步','jp.jpg');
            INSERT INTO cards(card_id,card_type,name,sub_type,image_file,source)
                VALUES ('prov_X','Pokémon','新卡','Basic','local.jpg','provisional')""")

    def preflight(self, content, status=200, client=None, **options):
        response = (client or self.alice).post('/api/deck/validate', json=dict(content=content, **options))
        self.assertEqual(response.status_code, status, response.data[:300])
        self.assertTrue(response.cache_control.no_store)
        self.assertEqual(response.json['success'], status == 200)
        return response.json

    def test_other_window_changed_account_before_create_or_tree(self):
        headers = {'X-Workspace-Account': 'a'}
        body = dict(request_id='same', name='A 的私人文件')
        for response in (self.bob.post(docs.W, json=body, headers=headers),
                         self.bob.get('/api/workspace', headers=headers)):
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.json['error'], 'account_changed')
        self.assertEqual(self.sql('SELECT id FROM user_workspace'), [])
        self.assertTrue(self.alice.get('/api/auth/user').cache_control.no_store)
        self.assertTrue(self.alice.post(docs.W, json=body, headers=headers).json['success'])
        self.assertEqual(self.sql('SELECT user_id FROM user_workspace'), [{'user_id': 'a'}])

    def test_guest_validation_uses_authoritative_catalog_writes_no_documents(self):
        response = self.preflight(docs.FULL, client=self.guest, include_faces=True)
        self.assertTrue(response['validation']['ok'])
        self.assertEqual(response['validation']['total_cards'], 60)
        self.assertNotIn('PRIVATE', str(response))
        self.assertEqual(response['faces']['starter']['name'], '起步')
        for table in ('user_workspace', 'user_workspace_timeline', 'decks', 'deck_releases', 'workspace_requests'):
            self.assertEqual(self.sql('SELECT * FROM ' + table), [])

    def test_display_print_is_not_legality_evidence(self):
        ids = ['tw:starter', 'jp:jp87', 'prov:prov_X', 'missing', 'prov_X', 'jp87']
        body = [{'printingId': pid, 'qty': 1, 'name': '冒充', 'standard_legal': True} for pid in ids]
        response = self.preflight(body, include_faces=True)
        self.assertFalse(response['validation']['ok'])
        self.assertEqual(set(response['faces']), set(ids) - {'missing'})
        self.assertEqual(response['faces']['jp:jp87']['image_url'], '/images_jp/jp.jpg')
        self.assertEqual(response['faces']['prov_X']['name'], '新卡')
        unverified = {row['printingId'] for row in response['validation']['unverified_cards']}
        self.assertEqual(unverified, set(ids) - {'tw:starter'})
        self.assertNotIn('faces', self.preflight(body))

    def test_validation_contract_errors_and_query_cap(self):
        self.preflight({'schemaVersion': 2, 'lines': [{'printingId': 'x', 'qty': False}]}, 422)
        self.preflight([], 400, include_faces='false')
        self.preflight([], 400, owner_id='b')
        self.preflight([{'id': str(n)} for n in range(257)], 413, include_faces=True)
        self.preflight([{'printingId': 'starter', 'qty': 10001}], 422)
        with patch.object(base.routes.security, 'check_anon_quota', return_value=True):
            self.preflight([], 429, client=self.guest)

    def test_legacy_counts_and_unresolved_remain_visible(self):
        old = [{'card_id': 'starter', 'uniqueId': str(n), 'count': 4} for n in range(4)]
        self.assertEqual(self.preflight(old)['validation']['total_cards'], 4)
        self.preflight([{'id': 'starter', 'count': 4}] * 2, 422)
        pending = dict(docs.FULL, unresolved=[{'name': '未解', 'qty': 2}])
        report = self.preflight(pending)['validation']
        self.assertEqual(report['total_cards'], 62)
        self.assertEqual(report['unverified_cards'][0]['reason'], 'unresolved_card')

    def test_public_regulation_settings_and_regulation_only_search(self):
        self.sql("UPDATE jp_cards SET regulation_mark='H' WHERE card_id='jp87'")
        reg = self.guest.get('/api/regulation-settings')
        self.assertEqual(reg.status_code, 200)
        self.assertIn('H', reg.json['standard_marks'])
        self.assertNotIn('D', reg.json['standard_marks'])

        tw = self.guest.get('/api/search?regulation=standard')
        self.assertEqual(tw.status_code, 200)
        self.assertIn('starter', {c['card_id'] for c in tw.json})

        jp = self.guest.get('/api/jp/search?regulation=standard')
        self.assertEqual(jp.status_code, 200)
        jp_rows = {c['card_id']: c for c in jp.json}
        self.assertIn('jp87', jp_rows)
        self.assertEqual(jp_rows['jp87'].get('chinese_name'), '起步')

        dex = [
            {'card_id': 'dex_ok', 'name': '測試A', 'card_type': 'Pokémon', 'sub_type': 'Basic', 'regulation_mark': 'H', 'source': 'tcgdex'},
            {'card_id': 'dex_old', 'name': '測試B', 'card_type': 'Pokémon', 'sub_type': 'Basic', 'regulation_mark': 'D', 'source': 'tcgdex'},
        ]
        with patch.object(base.routes, '_tcgdex_search_cross_lang', return_value=dex):
            filtered = self.guest.get('/api/search?q=ピカ&regulation=standard')
        self.assertEqual([c['card_id'] for c in filtered.json], ['dex_ok'])

    def _seed_same_rule_hub(self):
        self.sql("""
            INSERT INTO cards(card_id,card_type,name,sub_type,regulation_mark,image_file,set_code,set_number)
                VALUES ('art2','Pokémon','起步','Basic','H','second.jpg','SV3','67');
            INSERT INTO logical_cards(logical_card_key, card_supertype, card_subtype, canonical_tw_name)
                VALUES ('pokemon::starter::v1', 'pokemon', 'Basic', '起步');
            INSERT INTO card_printings(printing_id, logical_card_key, region, source_system, legacy_card_id, jp_pivot_key, set_code, set_number)
                VALUES ('tw:starter', 'pokemon::starter::v1', 'tw', 'official_tw', 'starter', 'SV3:66', 'SV3', '66'),
                       ('tw:art2',    'pokemon::starter::v1', 'tw', 'official_tw', 'art2',    'SV3:67', 'SV3', '67'),
                       ('jp:jp87',    'pokemon::starter::v1', 'jp', 'official_jp', 'jp87',    'SV3:66', 'SV3', '66')
        """)

    def test_variants_api_returns_complete_same_rule_printings_by_language(self):
        self._seed_same_rule_hub()
        res = self.guest.get('/api/card/variants/starter?language=tw')
        self.assertEqual(res.status_code, 200)
        data = res.json
        self.assertEqual(data.get('logical_card_key'), 'pokemon::starter::v1')
        by_id = {v['printingId']: v for v in data.get('variants', [])}
        self.assertTrue({'starter', 'art2', 'jp87'}.issubset(by_id))
        self.assertTrue(by_id['art2']['same_rules'])
        self.assertEqual(by_id['art2']['language'], 'tw')
        self.assertEqual(by_id['jp87']['language'], 'jp')
        self.assertEqual(by_id['art2']['logical_card_key'], 'pokemon::starter::v1')
        self.assertEqual(data['tw']['card_id'], 'starter')

        jp = self.guest.get('/api/card/variants/jp87?language=jp')
        self.assertEqual(jp.status_code, 200)
        self.assertEqual(jp.json['jp']['card_id'], 'jp87')
        self.assertIn('art2', {v['printingId'] for v in jp.json.get('variants', [])})

    def test_convert_live_structured_resolutions_and_no_name_fallback(self):
        self._seed_same_rule_hub()
        self.sql("""INSERT INTO external_card_aliases(source, external_key, logical_card_key, printing_id, confidence)
                    VALUES ('ptcgl_code', 'Starter TST 1', 'pokemon::starter::v1', 'tw:starter', 1.0)""")
        deck = {'schemaVersion': 2, 'lines': [{'printingId': 'tw:starter', 'qty': 2}, {'printingId': 'mystery_no_pivot', 'qty': 1}]}
        self.sql("INSERT INTO cards(card_id,card_type,name,sub_type,image_file,source) VALUES ('mystery_no_pivot','Pokémon','起步','Basic','m.jpg','provisional')")
        with patch.object(base.routes.update_http, 'request', side_effect=AssertionError('unexpected HTTP')):
            res = self.alice.post('/api/tools/convert-live', json={'deck': deck})
        self.assertEqual(res.status_code, 200, res.json)
        data = res.json
        self.assertEqual(data['resolution_stats']['total_cards'], 3)
        self.assertEqual(data['resolution_stats']['exported_cards'], 2)
        self.assertEqual(data['unresolved_cards'], 1)
        self.assertEqual(len(data['resolved_local']), 1)
        self.assertEqual(data['resolved_local'][0]['printingId'], 'tw:starter')
        self.assertEqual(data['resolved_local'][0]['qty'], 2)
        self.assertEqual(data['resolved_local'][0]['ptcgl_code'], 'Starter TST 1')
        self.assertEqual(data['resolved_local'][0]['method'], 'printing')
        self.assertEqual(len(data['unresolved']), 1)
        self.assertEqual(data['unresolved'][0]['printingId'], 'mystery_no_pivot')
        self.assertEqual(data['unresolved'][0]['qty'], 1)
        self.assertTrue(data['warnings'])

    def test_live_fallback_uses_the_shared_transport_for_only_the_missing_print(self):
        import requests
        self._seed_same_rule_hub()
        self.sql("""INSERT INTO external_card_aliases(source, external_key, logical_card_key, printing_id, confidence)
                    VALUES ('ptcgtw_variant','v_37','pokemon::starter::v1','tw:starter',1.0)""")
        deck = {'schemaVersion': 2, 'lines': [{'printingId': 'tw:starter', 'qty': 2},
                                               {'printingId': 'tw:water', 'qty': 3}]}
        remote = requests.Response()
        remote.status_code = 200
        remote._content = b'{"deck_string":"2 Starter TST 1"}'
        remote._content_consumed = True
        # Leave URL preparation, the PG rate limiter and decoded-body handling
        # intact; intercept only the actual wire call.
        with patch.object(base.routes.requests, 'post', return_value=remote) as post:
            res = self.alice.post('/api/tools/convert-live', json={'deck': deck})
        post.assert_called_once()
        self.assertEqual(post.call_args.kwargs['json'], [{'variant_id': 'v_37', 'copies': 2, 'debug_name': '起步'}])
        self.assertFalse(post.call_args.kwargs['allow_redirects'])
        self.assertTrue(post.call_args.kwargs['stream'])
        self.assertEqual(res.status_code, 200, res.json)
        # The compatibility counts are numbers of mappings, not copies.
        self.assertEqual((res.json['resolved_remote_count'], res.json['resolved_local_count']), (1, 1))
        self.assertEqual([r['qty'] for r in res.json['resolved_remote']], [2])
        self.assertEqual([r['qty'] for r in res.json['resolved_local']], [3])
        self.assertEqual(res.json['resolution_stats']['exported_cards'], 5)
        self.assertIn('2 Starter TST 1', res.json['deck_string'])
        self.assertEqual(res.json['unresolved_cards'], 0)

    def test_provisional_add_with_image_persists_multilingual_names(self):
        import io, tempfile
        from PIL import Image
        from services import provisional_cards
        buf = io.BytesIO()
        Image.new('RGB', (8, 8), (20, 40, 60)).save(buf, format='PNG')
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch.object(provisional_cards.config, 'IMAGE_FOLDER', tmpdir):
            provisional_cards.add_with_image(
                {'mode': 'new', 'card_id': 'prov_multi_1', 'name': '皮卡丘', 'japanese_name': 'ピカチュウ',
                 'english_name': 'Pikachu', 'card_type': 'Pokémon', 'sub_type': 'Basic',
                 'element_type': 'Lightning', 'hp': '70',
                 'skills_data': '[{"name":"電擊","damage":"20","cost":["Lightning"]}]'},
                buf.getvalue(), 'admin',
            )
        row = self.sql("SELECT name, japanese_name, english_name FROM provisional_cards WHERE temp_card_id='prov_multi_1'")[0]
        self.assertEqual(row, {'name': '皮卡丘', 'japanese_name': 'ピカチュウ', 'english_name': 'Pikachu'})

    def test_ai_normalize_final_refuses_ambiguous_first_match(self):
        from services.ai_assistant import assistant
        same_name = [
            {'card_id': '101', 'name': '噴火龍ex'},
            {'card_id': '102', 'name': '噴火龍ex'},
        ]
        with patch.object(assistant, 'semantic_search_cards', return_value=same_name):
            out = assistant._normalize_final({'answer': '建議', 'deck_actions': [{'type': 'add_card', 'card_name': '噴火龍ex'}]}, {}, [])
        self.assertNotIn('card', out['deck_actions'][0])
        self.assertTrue(out['deck_actions'][0].get('ambiguous'))

        fuzzy_only = [{'card_id': '201', 'name': '小火龍'}]
        with patch.object(assistant, 'semantic_search_cards', return_value=fuzzy_only):
            out2 = assistant._normalize_final({'answer': '建議', 'deck_actions': [{'type': 'add_card', 'card_name': '噴火龍ex'}]}, {}, [])
        self.assertNotIn('card', out2['deck_actions'][0])
        self.assertTrue(out2['deck_actions'][0].get('ambiguous'))

        single_exact = [{'card_id': '301', 'name': '奇樹'}]
        with patch.object(assistant, 'semantic_search_cards', return_value=single_exact):
            out3 = assistant._normalize_final({'answer': '建議', 'deck_actions': [{'type': 'add_card', 'card_name': '奇樹'}]}, {}, [])
        self.assertEqual(out3['deck_actions'][0]['card']['card_id'], '301')
