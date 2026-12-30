"""Wave 4.2 — no production DSN, no real card host. Inject faults into real PG transactions."""
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_phase4_1_jobs_and_locks as base


def setUpModule():
    global tw, jp, ljp, ledger, hooks, provisional, adapter, bindings, repo, mapping, Hub
    base.setUpModule()
    from services.crawler import crawler as tw, jp_crawler as jp, limitless_jp_crawler as ljp, ledger
    from services.card_identity import hooks, CardIdentityHub as Hub
    from services import provisional_cards as provisional, card_locale_bindings as bindings
    from services.logic_extractor import adapter
    from services.limitless_decks import repository as repo
    from services.deck_importer import card_mapping as mapping


RULE = '自分の山札から、HPが「70」以下のたねポケモンを2枚まで選び、ベンチに出す。'


def jp_card(key, **kwargs):
    fields = dict(card_id=key, name='グッズ'+str(key), card_type='Trainer', sub_type='Item',
                  set_code='SV8', set_number=str(key), description='山札を切る。')
    return jp.JPCardData(**{**fields, **kwargs})


def tw_card(key='1', **kwargs):
    return dict(dict(card_id=str(key), name='小火龍', card_type='Pokémon', sub_type='Basic', hp=70,
                     element_type='Fire', skills=[dict(type='attack', name='火花', damage='30')],
                     set_number=str(key), set_code='SV8', set_name='測試', source='official', image_file='good.png'), **kwargs)


def page(keys, last=1, current=1):
    html = ''.join(f'<img data-src="/card_images/large/SV8/{k:06d}_P.jpg">' for k in keys)
    return jp.BeautifulSoup(f'<div class="result-tag">{last}ページ中{current}ページ目</div>'
                            f'<div id="SearchResultListArea">{html}</div>', 'html.parser')


class OfflineTests(unittest.TestCase):
    def test_jp_energy_and_dry_run(self):
        sample = jp.BeautifulSoup('<h1 class="Heading1">特殊エネルギー</h1>', 'html.parser')
        with patch.object(jp, '_fetch', return_value=sample), patch.object(jp, 'save_card_to_db') as write, \
             patch.object(jp, '_download_image') as image, patch.object(base.database, 'get_db_connection') as connect:
            self.assertEqual(jp.parse_detail_page(1).card_type, 'Energy')
            stats = jp.test_crawl(2, 1)
            self.assertTrue(stats['dry_run'])
            self.assertEqual(stats['parsed'], 2)
            for operation in (write, image, connect):
                operation.assert_not_called()

    def test_repeated_truncated_missing_and_explicit_empty_are_distinct(self):
        empty = jp.BeautifulSoup('<div id="SearchResultListArea">0件</div>', 'html.parser')
        for responses, expected in (([page([1],2),page([1],2,2)], 'interrupted'),
                                    ([page([1],2),None], 'interrupted'), ([page([1],2)], 'truncated'),
                                    ([empty], 'empty')):
            scan = ledger.Scan('jp','954')
            with patch.object(jp, '_fetch', side_effect=responses):
                jp.crawl_expansion_card_ids('954', max_pages=len(responses), scan=scan)
            self.assertEqual(scan.state, expected, scan)

    def test_only_pg_and_only_chosen_ljp_numbers(self):
        html = '[{"name":"type","value":"3","label":"not a set"},{"name":"pg","value":"7","label":"correct"}]'
        with patch.object(base.http, 'request', return_value=Mock(status_code=200, text=html)):
            self.assertEqual([x['code'] for x in jp.fetch_jp_expansion_meta(False)], ['7'])
        links = ''.join(f'<a href="/cards/jp/{path}"></a>' for path in ('SV8/3','SV8/3','SV8/137a','SV9/2'))
        with patch.object(ljp, '_fetch', return_value=links):
            self.assertEqual(ljp.enumerate_cards('SV8'), ['3', '137a'])

    def test_tw_maintenance_or_mismatched_print_no_writes(self):
        bad = '<h1 class="pageHeader cardDetail">網站維護</h1>'
        with patch.object(base.http, 'request', return_value=Mock(status_code=200, text=bad)):
            self.assertIsNone(tw.parse_detail_page('1'))
        for wrong in (dict(name='Unknown'),dict(skills=[]),dict(set_number=''),dict(source='variant'),
                      dict(image_url_source='https://asia.pokemon-card.com/tw/card-img/tw000002.png')):
            with self.assertRaises(ValueError):
                tw.save_card_with_context(tw_card(**wrong), dict(id='1',set_code='SV8',set_name='測試',skip_images=True))
        self.assertIsNone(tw._ptcgsp_match([dict(uid='1', set_code='A', set_number='01')], 'B', '03'))


class PostgreSQL16Tests(unittest.TestCase):
    sql = base.PostgreSQL16Tests.sql
    api = base.PostgreSQL16Tests.api
    wait_terminal = base.PostgreSQL16Tests.wait_terminal

    @classmethod
    def setUpClass(cls):
        base.PostgreSQL16Tests.setUpClass.__func__(cls)

    def setUp(self):
        base.PostgreSQL16Tests.setUp(self)
        self.routes = base.routes
        self.routes._dex_cache.clear()
        self.sql('''TRUNCATE cards,jp_cards,expansion_sets,jp_expansion_sets,crawler_sources,crawler_items,
            crawler_retries,crawler_pages,crawler_manifests,identity_outbox,card_promotions,card_redirects,
            user_workspace,user_workspace_timeline,users,decks,provisional_cards,card_role_tags,card_role_label_progress,
            card_logic_versions,processed_cards,logical_cards,card_printings,external_card_aliases,card_locale_bindings,
            imported_decks,deck_cards,deck_search_index,limitless_decks,limitless_deck_cards,mapping_decisions,
            mapping_scan,id_mapping RESTART IDENTITY CASCADE''')
        self.sql('''CREATE OR REPLACE FUNCTION wave42_fault() RETURNS trigger LANGUAGE plpgsql AS $$
                       BEGIN RAISE EXCEPTION 'injected commit/row fault'; END; $$''')

    def one(self, sql, *args):
        return self.sql(sql,args)[0]

    def n(self, table, condition='true'):
        return self.one(f'SELECT count(*) AS n FROM {table} WHERE {condition}')['n']

    def fault(self, table, condition, deferred=False):
        spec = 'CONSTRAINT TRIGGER wave42 AFTER' if deferred else 'TRIGGER wave42 BEFORE'
        when = 'DEFERRABLE INITIALLY DEFERRED' if deferred else ''
        self.sql(f'''CREATE {spec} INSERT OR UPDATE ON {table} {when} FOR EACH ROW
                     WHEN ({condition}) EXECUTE FUNCTION wave42_fault()''')
        self.addCleanup(self.unfault, table)

    def unfault(self, table):
        self.sql(f'DROP TRIGGER IF EXISTS wave42 ON {table}')

    def save_tw(self, **kw):
        with ledger.connection(write=True) as conn:
            return tw.write_card(conn, tw_card(**kw), official=True)[0]

    def test_vector_and_jp_50th_row_tail_commit_then_retry_missing_only(self):
        vector = self.one("SELECT extversion FROM pg_extension WHERE extname='vector'")
        print('pgvector', vector['extversion'], flush=True)
        self.fault('jp_cards', "new.card_id='jp000050'")
        with patch.object(jp, 'parse_detail_page', side_effect=lambda i, **kw: jp_card(i)) as read:
            result = jp.crawl_card_range(1,51,1,True)
            self.assertEqual(result['failed_ids'], [50], result)
            self.assertEqual(self.n('jp_cards'), result['parsed'])
            self.assertEqual(self.n('jp_cards'), 50)
            self.unfault('jp_cards')
            self.fault('jp_cards', "new.card_id='jp000052'", True)
            read.reset_mock()
            result = jp.crawl_card_range(1,52,1,True)
            self.assertEqual([c.args[0] for c in read.call_args_list], [50,52])
            self.assertEqual((self.n('jp_cards'),result['parsed'],result['failed_ids']), (51,1,[52]))
            self.assertEqual(self.n('crawler_retries'),1)
            self.unfault('jp_cards')
            result = jp.crawl_card_range(1,52,1,True)
            self.assertTrue(result['success'], result)
            self.assertEqual((result['parsed'], self.n('jp_cards'),self.n('crawler_retries')), (1,52,0))

    def test_tw_meta_independent_sources_50th_commit_failure_and_timestamps(self):
        rows = [dict(code=f'X{i:02}', name='測試') for i in range(1,52)]
        self.fault('expansion_sets', "new.set_code='X50'")
        with patch.object(base.http,'request',side_effect=lambda url,**kw: Mock(status_code=200,text='<mark/>' if '/hk/' in url else 'ok')), \
             patch.object(tw,'_parse_expansion_modal',side_effect=lambda soup: rows[:1] if soup.mark else rows):
            first = tw.fetch_expansion_meta(live_only=True)
            self.assertEqual((len(first), self.n('expansion_sets'),first.failed_ids), (50,50,['X50']))
            self.unfault('expansion_sets')
            second = tw.fetch_expansion_meta(live_only=True)
            self.assertEqual((len(second), self.n('expansion_sets'),self.n('crawler_retries')), (51,51,0))
            before = self.one("SELECT * FROM crawler_sources WHERE source='tw'")
            tw.fetch_expansion_meta(live_only=True)
            after = self.one("SELECT * FROM crawler_sources WHERE source='tw'")
            self.assertGreater(after['checked_at'],before['checked_at'])
            self.assertEqual(after['changed_at'],before['changed_at'])
            self.assertEqual(after['last_complete_at'],after['checked_at'])
            rows.append(dict(code='X52',name='測試'))
            self.fault('expansion_sets', "new.set_code='X52'", True)
            with self.assertRaisesRegex(Exception,'injected'):
                tw.fetch_expansion_meta(live_only=True)
            self.assertEqual(self.n('expansion_sets'),51)
            self.assertEqual(self.n('crawler_retries',"item_id='X52'"),1)

    def test_shop_middle_and_deferred_commit_do_not_escape_to_collector(self):
        shop = base.shop
        rows = [dict(code=f'D{i:02}',title='test', date='', image_url='',tags=[],source_url='',deck_name='',
                     event_name='',report_text='',images=[]) for i in range(1,52)]
        with patch.object(shop,'_fetch_with_retry',return_value=Mock()),patch.object(shop,'parse_deck_articles',return_value=rows):
            self.fault('imported_decks', "new.deck_code='D50'")
            state, codes = shop.UpdateState(), []
            self.assertEqual(shop.crawl_list_page('DJ',1,codes,state=state),(51,50,1))
            self.assertEqual(len(codes), self.n('imported_decks'))
            self.assertNotIn('D50', codes)
            self.assertEqual(self.n('crawler_retries'),2)
            self.unfault('imported_decks')
            with patch.object(shop,'upsert_deck_from_list',wraps=shop.upsert_deck_from_list) as write:
                self.assertEqual(shop.crawl_list_page('DJ',1,[],state=state), (51,1,0))
                self.assertEqual(write.call_count,1)
            self.assertEqual(self.n('crawler_retries'),0)
            self.fault('imported_decks', "new.deck_code='D51'",True)
            codes = []
            rows[-1]['title'] = 'updated'
            self.assertEqual(shop.crawl_list_page('DJ',2,codes,state=state),(51,0,51))
            self.assertEqual(codes,[])
            self.assertEqual(self.n('imported_decks',"title='updated'"),0)

    def test_tw_main_quarantine_and_deferred_failure(self):
        self.save_tw()
        self.fault('cards',"new.card_id='3'",True)
        def parse(key):
            return None if key == '2' else tw_card(key)
        with patch.object(tw,'fetch_expansion_meta',return_value={'SV8':{'name':'test'}}), \
             patch.object(tw,'_detect_total_pages',return_value=1), \
             patch.object(tw,'_extract_list_ids',return_value=['1','2','3','4']), \
             patch.object(tw,'parse_detail_page',side_effect=parse) as read:
            result = tw.run_update_process(['SV8'],update_japanese=False,skip_images=True)
            self.assertEqual(result['committed_inserted'],1, result)
            self.assertEqual(self.n('cards'),2)
            self.assertEqual(set(result['failed_ids']),{'2','3'})
            self.unfault('cards')
            read.reset_mock()
            read.side_effect = tw_card
            result = tw.run_update_process(['SV8'],update_japanese=False,skip_images=True)
            self.assertEqual({c.args[0] for c in read.call_args_list},{'2','3'})
            self.assertTrue(result['success'], result)
            self.assertEqual(self.n('cards'),4)

    def test_api_refresh_and_variant_json_image_rollback(self):
        from PIL import Image
        self.save_tw()
        refresh = lambda key: self.api(lambda: self.routes.refresh_card_detail(key))
        with patch.object(tw,'parse_detail_page',return_value=tw_card()) as fetch:
            self.assertEqual(refresh('42')[0],404)
            fetch.assert_not_called()
            self.fault('cards',"new.card_id='1'",True)
            status, body = refresh('1')
            self.assertEqual(status,500,body)
            self.assertFalse(body['success'])
            self.assertNotIn('card',body)
            self.unfault('cards')
            self.assertTrue(refresh('1')[1]['success'])
        with patch.object(base.http,'request',return_value=Mock(status_code=200,text='<h1>Maintenance</h1>')):
            self.assertFalse(refresh('1')[1]['success'])
        self.assertEqual(self.one('SELECT image_file FROM cards')['image_file'],'good.png')
        with tempfile.TemporaryDirectory() as folder, patch.object(base.config,'IMAGE_FOLDER',folder):
            original = Path(folder)/'alt.png'
            original.write_bytes(b'old')
            def submit():
                raw = io.BytesIO()
                Image.new('RGB',(3,5),'red').save(raw,format='PNG')
                raw.seek(0)
                data = dict(mode='variant',card_id='alt',source_card_id='1',image=(raw,'alt.png'))
                with base.app.app.test_request_context('/api/card/add',method='POST',data=data):
                    return base.app.app.make_response(self.routes.add_card())
            self.fault('cards',"new.card_id='alt'",True)
            self.assertEqual(submit().status_code,500)
            self.assertEqual(list(Path(folder).iterdir()),[original])
            self.assertEqual(original.read_bytes(),b'old')
            self.unfault('cards')
            response = submit()
            self.assertTrue(response.get_json()['success'], response.get_json())
            row = self.one("SELECT * FROM cards WHERE card_id='alt'")
            self.assertEqual((row['set_code'],row['source'],row['skills_json']),('SV8','variant',tw_card()['skills']))
            self.assertNotEqual(row['image_file'],'alt.png')
            with Image.open(Path(folder)/row['image_file']) as im:
                im.verify()

    def test_rotation_resume_gaps_ljp_then_official_and_image_fence(self):
        jp._persist_jp_expansion_sets([dict(code=str(i),name='set'+str(i)) for i in range(1,6)])
        for code in ('1','2','3'):
            scan = ledger.Scan('jp',code)
            scan.finish()
            scan.save(set())
        jp.save_card_to_db(jp_card(1),True)
        self.assertTrue(ljp.save_to_jp_cards(dict(set_code='SV8',set_number='2',name='Fallback',card_type='Trainer')))
        self.sql("INSERT INTO limitless_decks(deck_id) VALUES('d'); INSERT INTO limitless_deck_cards(deck_id,language,mode,section,line_order,count,local_jp_card_id) VALUES('d','jp','normal','trainer',1,1,'jp_SV8_2')")
        self.assertEqual(jp.detect_new_jp_expansion_codes(),['4','5'])
        self.sql('UPDATE crawler_manifests SET retry_at=NULL')
        self.assertEqual(jp.detect_new_jp_expansion_codes()[:2],['4','5'])
        with patch.object(jp,'_fetch',side_effect=[page([1],2),None]):
            stats = jp.crawl_by_expansions(['4'],1,True)
            self.assertEqual(stats['failed_pages']['4']['page'],2)
        with patch.object(jp,'_fetch',return_value=page([2],2,2)) as fetch, \
             patch.object(jp,'parse_detail_page',side_effect=lambda i,**kw: jp_card(i)) as parse:
            result = jp.crawl_by_expansions(['4'],1,True)
            self.assertTrue(result['success'],result)
            self.assertIn('page=2',fetch.call_args.args[0])
            self.assertEqual([c.args[0] for c in parse.call_args_list],[2])
        self.assertNotIn('4',jp.detect_new_jp_expansion_codes(10))
        self.assertEqual(self.one('SELECT local_jp_card_id FROM limitless_deck_cards')['local_jp_card_id'],'jp000002')
        self.assertEqual(self.one('SELECT target_id FROM card_redirects')['target_id'],'jp000002')
        with ledger.connection() as conn:
            self.assertEqual(repo.find_local_jp_card(conn.cursor(),'SV8','2'),'jp000002')
        self.sql("UPDATE jp_cards SET image_file='local.png' WHERE card_id='jp000002'")
        card = jp_card(2,image_url='/remote/2.png')
        with patch.object(jp,'_download_image',return_value=False) as download:
            jp.save_card_to_db(card,True)
            download.assert_not_called()
            jp.save_card_to_db(card,False)
            download.assert_called_once()
        self.assertEqual(self.one("SELECT image_file,image_status FROM jp_cards WHERE card_id='jp000002'"),
                         {'image_file':'local.png','image_status':'failed'})
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(ledger.existing('jp',['2'],folder=directory),set())
        with patch.object(base.database,'get_db_connection',return_value=None):
            with self.assertRaises(RuntimeError):
                ledger.existing('tw',['1'])

    def test_ljp_exact_set_api_and_parent_owns_progress(self):
        plan = dict(mode='sets', targets=['SV8'], card_counts={'SV8':137},workers=1,delay=0)
        with patch.object(ljp,'crawl_all',side_effect=AssertionError('all')) as all_sets, \
             patch.object(ljp,'crawl_sets',return_value=base.jobs.result(updated=1)) as selected:
            status, body = self.api(self.routes.limitless_jp_start,body=plan)
            self.assertEqual(status,202,body)
            self.assertEqual(self.wait_terminal(body['run_id'])['status'],'succeeded')
            self.assertEqual(body['plan']['sets'],[dict(code='SV8',card_count=137)])
            selected.assert_called_once_with(body['plan']['sets'],1,0)
            all_sets.assert_not_called()
        with patch.object(base.jobs,'run') as enqueue:
            for change in (dict(workers=0),dict(delay=-1),dict(mode='all'),dict(target='all'),dict(targets=[])):
                self.assertEqual(self.api(self.routes.limitless_jp_start,body=dict(plan,**change))[0],400)
            for bad in (dict(mode='sets',targets=['954'],start_id=1), dict(workers=0),dict(mode='range',targets=['SV8'])):
                self.assertEqual(self.api(self.routes.start_jp_update,body=bad)[0],400)
            enqueue.assert_not_called()
        def nested(code, count, *args, **kw):
            self.assertTrue(kw['nested'])
            self.assertTrue(ljp.UPDATE_STATE['running'])
            self.assertEqual(ljp.UPDATE_STATE['total_sets'],2)
            return {'ok':1,'404':0,'error':0}
        with patch.object(ljp,'crawl_set',side_effect=nested):
            ljp.crawl_sets([dict(code=code,card_count=1) for code in ['A','B']])
        self.assertFalse(ljp.UPDATE_STATE['running'])

    def test_promotion_outbox_full_draft_history_projections_replay_reverse(self):
        parsed = tw_card()
        temp = provisional.save_provisional(parsed,'temp.png')['temp_card_id']
        old = json.dumps([dict(card_id=temp, image_file='temp.png',hp=1,skills=['stale'],uniqueId='preserve')])
        self.sql("""INSERT INTO users(id,username,password_hash,email) VALUES('u','u','test','test@example.invalid');
            INSERT INTO user_workspace(id,user_id,item_type,name,content) VALUES('w','u','deck','draft',%s);
            INSERT INTO user_workspace_timeline(id,item_id,user_id,content_json) VALUES('h','w','u',%s);
            INSERT INTO decks(id,content,is_public) VALUES('pub',%s,1);
            INSERT INTO imported_decks(deck_code) VALUES('shop');
            INSERT INTO deck_cards(deck_id,local_card_id,quantity) VALUES(1,%s,3);
            INSERT INTO id_mapping(external_variant_id,local_card_id) VALUES(42,%s);
            INSERT INTO card_role_tags(card_id,role,evidence_span) VALUES (%s,'test','test');
            INSERT INTO card_role_label_progress(card_id) VALUES (%s);
            INSERT INTO ai_embeddings(id,source_type,source_id,title,content,model,content_hash) VALUES('v','card',%s,'','','m','');
            INSERT INTO limitless_deck_cards(language,mode,section,line_order,count,local_tw_card_id) VALUES('jp','normal','pokemon',1,2,%s)""",
            (old,old,old,temp,temp,temp,temp,temp,temp))
        self.save_tw()
        self.assertEqual(self.n('identity_outbox',"stage='promotion' AND done_at IS NULL"),1)
        self.fault('card_promotions', 'true')
        self.assertFalse(hooks.reconcile()['success'])
        self.assertEqual(self.one('SELECT content FROM user_workspace')['content'],old)
        self.assertEqual(self.n('card_redirects'),0)
        self.unfault('card_promotions')
        self.assertTrue(hooks.reconcile()['success'])
        self.sql("UPDATE identity_outbox SET done_at=NULL WHERE stage='promotion'")
        self.assertTrue(hooks.reconcile()['success'])
        self.assertEqual(self.n('card_promotions'),1)
        draft = self.one('SELECT * FROM user_workspace')
        current = json.loads(draft['content'])[0]
        self.assertEqual((current['card_id'],current['image_file'],current['hp'],current['skills'],current['uniqueId']),
                         ('1','good.png',70,parsed['skills'],'preserve'))
        self.assertEqual(draft['promotion_revision'],1)
        self.assertEqual(self.one('SELECT content_json FROM user_workspace_timeline')['content_json'],old)
        self.assertEqual(draft['revision'],2)
        self.assertEqual([r['content_json'] for r in self.sql('''SELECT content_json FROM user_workspace_timeline
            WHERE revision IS NOT NULL ORDER BY revision''')], [old, draft['content']])
        ledger_row = self.one('SELECT before_state,after_state FROM card_promotions')
        self.assertNotIn('content', ledger_row['before_state']['drafts']['w'])
        self.assertEqual(ledger_row['after_state']['drafts']['w']['timeline_id'],
                         self.one('SELECT id FROM user_workspace_timeline WHERE revision=2')['id'])
        self.assertEqual(self.one('SELECT content FROM decks')['content'],old)
        self.assertEqual(self.api(lambda: self.routes.get_deck('pub'), '/?redirect_policy=current',method='GET')[1]['deck'][0]['card_id'],'1')
        for table,field in (('deck_cards','local_card_id'),('id_mapping','local_card_id'),('card_role_tags','card_id'),
                            ('limitless_deck_cards','local_tw_card_id')):
            self.assertEqual(self.one(f'SELECT {field} FROM {table}')[field],'1')
        self.assertEqual(self.n('deck_search_index', 'count=3'),1)
        self.assertEqual(self.n('ai_embeddings'),0)
        self.assertEqual(self.n('card_role_label_progress'),0)
        promotion_id = self.one('SELECT id FROM card_promotions')['id']
        self.assertGreater(promotion_id, 1)  # rolled-back faulted INSERT advanced the PG bigserial sequence
        with ledger.connection() as conn:
            conn.cursor().execute("UPDATE user_workspace SET content='[]' WHERE id='w'")
            with self.assertRaisesRegex(ValueError, 'Draft edited'):
                provisional.reverse_promotion(conn, promotion_id, 'operator')
            conn.rollback()
        with ledger.connection(write=True) as conn:
            self.assertEqual(Hub(conn).resolve_to_tw_printing(external_source='provisional',external_key=temp)['card_id'],'1')
            self.assertFalse(provisional.reverse_promotion(conn,1,'operator'))
            self.assertTrue(provisional.reverse_promotion(conn,promotion_id,'operator'))
            self.assertFalse(provisional.reverse_promotion(conn,promotion_id,'operator'))
        self.assertEqual(self.one('SELECT content FROM user_workspace')['content'],old)
        self.assertEqual(self.one('SELECT promotion_revision FROM user_workspace')['promotion_revision'],2)
        self.assertEqual(self.one('SELECT revision FROM user_workspace')['revision'],3)
        self.assertEqual(self.one('SELECT content_json FROM user_workspace_timeline WHERE revision=3')['content_json'],old)
        self.assertEqual(self.n('card_redirects'),0)
        self.assertEqual(self.one('SELECT local_card_id FROM deck_cards')['local_card_id'],temp)
        self.assertEqual(self.one('SELECT reversed_by FROM card_promotions')['reversed_by'],'operator')
        self.assertEqual(self.one('SELECT status,replaced_by FROM provisional_cards'),dict(status='review_required',replaced_by=None))
        self.assertEqual(self.one("SELECT source,replaced_by FROM cards WHERE card_id=%s", temp),dict(source='provisional',replaced_by=None))

    def test_reprints_same_name_different_rules_and_no_print_go_to_review(self):
        for fields in (dict(set_number='4'),dict(skills=[{'name':'火花','damage':'50'}]),dict(set_code='')):
            provisional.save_provisional(tw_card(**fields),'temp.png')
        self.save_tw()
        self.assertTrue(hooks.reconcile()['success'])
        self.assertEqual(self.n('card_promotions'),0)
        self.assertEqual(self.n('provisional_cards',"status='review_required'"),3)

    def test_logic_version_empty_failed_hook_manual_and_backfill(self):
        jp.save_card_to_db(jp_card(1, description=RULE),True)
        self.assertEqual(self.n('processed_cards'),1)
        self.assertEqual(self.n('logical_cards',"processed_card_id='jp000001'"),1)
        self.fault('card_printings','true')
        jp.save_card_to_db(jp_card(1, description=''),True)
        self.assertEqual(self.n('processed_cards'),0)
        self.assertEqual(self.n('card_logic_versions',"status='stale'"),1)
        self.assertEqual(self.n('card_logic_versions',"status='valid_empty'"),1)
        self.assertEqual(self.n('logical_cards','processed_card_id IS NOT NULL'),0)
        self.assertEqual(self.n('identity_outbox','done_at IS NULL'),1)
        self.unfault('card_printings')
        self.assertTrue(hooks.reconcile()['success'])
        with patch.object(adapter,'extract_card_logic_with_report',side_effect=ValueError('bad grammar')):
            jp.save_card_to_db(jp_card(1, description=RULE),True)
        self.assertEqual(self.n('card_logic_versions',"status='parse_failed'"),1)
        self.assertEqual(self.n('processed_cards'),0)
        ljp.save_to_jp_cards(dict(set_code='SV8',set_number='2',name='Fallback',description=RULE,card_type='Trainer'))
        with ledger.connection(write=True) as conn:
            result = adapter.backfill_gap_a_threshold_only(conn,dry_run=False)
        self.assertEqual((result['scanned'],result['written']), (1,1),result)
        self.assertEqual(self.n('logical_cards',"processed_card_id='jp000001'"),1)
        self.assertEqual(self.n('identity_outbox','done_at IS NULL'),0)
        self.sql("UPDATE processed_cards SET extractor_version='manual',logic_json='manual'")
        jp.save_card_to_db(jp_card(1,description=''),True)
        self.assertEqual(self.one('SELECT logic_json FROM processed_cards')['logic_json'],'manual')

    def test_ptcgsp_mismatch_missing_id_and_ambiguous_alias_revocation(self):
        from services.card_identity.backfill import backfill_tw_cards
        self.save_tw(set_code='B',set_number='03',japanese_name='ヒトカゲ')
        self.sql("INSERT INTO cards(card_id,card_type,name,source) VALUES('2','Pokémon','x','replaced')")
        wrong = Mock(status_code=200)
        wrong.json.return_value = {'data':{'cards':[dict(uid='A1',set_code='A',set_number='01')]}}
        with patch.object(base.http,'request',return_value=wrong) as fetch:
            stats = tw.supplement_japanese()
            self.assertEqual(stats['quarantined_count'],1)
            fetch.assert_called_once()
        self.assertIsNone(self.one("SELECT jp_id FROM cards WHERE card_id='1'")['jp_id'])
        with patch.object(tw,'fetch_japanese_data',return_value=('ヒトカゲ','x')):
            self.assertTrue(tw.supplement_japanese()['success'])
        self.assertEqual(self.n('external_card_aliases',"source='ptcgsp'"),1)
        self.save_tw(key='3',jp_id='x',skills=[dict(name='火花',damage='90')])
        self.assertEqual(self.n('external_card_aliases',"source='ptcgsp'"),0)
        with ledger.connection(write=True) as conn:
            hub = Hub(conn)
            identity = hub.get_printing_for_card_id('1')
            hub.bind_alias('ptcgsp','x',identity['logical_card_key'],identity['printing_id'])
            backfill_tw_cards(conn,hub)
        self.assertEqual(self.n('external_card_aliases',"source='ptcgsp'"),0)

    def test_resolver_low_stays_low_until_official_evidence_scan_and_reverse_reindex(self):
        self.save_tw()
        self.sql("""INSERT INTO imported_decks(deck_code,card_list) VALUES('s','[{"id":9,"c":3}]')""")
        with ledger.connection(write=True) as conn:
            cur = conn.cursor()
            hit = base.resolver.resolve_variant(cur,9,prefetched={9:dict(name_tw='小火龍')})
            self.assertEqual(hit['source'],'exact_name')
            self.assertEqual(base.resolver.resolve_variant(cur,9)['confidence'],'LOW')
        self.assertEqual(self.n('external_card_aliases',"source='ptcgtw_variant'"),0)
        self.save_tw(key='2',skills=[dict(name='火花',damage='50')])
        with ledger.connection(write=True) as conn:
            miss = base.resolver.resolve_variant(conn.cursor(),10,prefetched={10:dict(name_tw='小火龍')})
            self.assertIsNone(miss['local_card_id'])
        reply = Mock(status_code=200)
        reply.json.return_value = dict(success=True,data=dict(variant_id=9,set_code='SV8',set_no='002/100'))
        with patch.object(mapping,'BATCH_DELAY',0), patch.object(mapping,'MIN_VARIANT_ID',9), \
             patch.object(mapping,'MAX_VARIANT_ID',11), patch.object(base.http,'request',side_effect=[
                 reply,Mock(status_code=404),TimeoutError('network')]) as fetch:
            stage = mapping.mapping_stage(1)
            self.assertEqual((stage['committed_updated'],stage['failed_count'],stage['quarantined_count']), (1,1,1), stage)
            self.assertEqual(self.n('mapping_scan',"state='no_data'"),1)
            self.assertEqual(self.n('mapping_scan',"state='failed'"),1)
            mapping.mapping_stage(1)
            self.assertEqual(fetch.call_count,3)
        self.assertEqual(self.one('SELECT local_card_id FROM id_mapping')['local_card_id'],'2')
        self.assertTrue(hooks.reconcile(stages=['mapping'])['success'])
        self.assertEqual(self.one('SELECT local_card_id,quantity FROM deck_cards'),{'local_card_id':'2','quantity':3})
        self.assertEqual(self.n('deck_search_index','count=3'),1)
        with ledger.connection(write=True) as conn:
            self.assertFalse(base.resolver.upsert_mapping(conn.cursor(),9,'1',source='exact_name'))
            self.assertEqual(base.resolver.resolve_variant(conn.cursor(),9)['local_card_id'],'2')

    def test_review_action_scope_and_retraction(self):
        self.save_tw()
        key = self.one("SELECT id FROM card_locale_bindings WHERE source_key='jp|SV8|1'")['id']
        self.sql("""INSERT INTO limitless_deck_cards(language,mode,section,line_order,count,local_tw_card_id,
            set_code,set_number,binding_source) VALUES
            ('jp','normal','pokemon',1,1,'bad','sv8','001/137','limitless'),
            ('en','normal','pokemon',2,1,'bad','sv8','001/137','limitless'),
            ('jp','normal','pokemon',3,1,'bad','sv8','001/137','other')""")
        def review(**kwargs):
            return self.api(self.routes.review_card_binding,body=dict(id=key,**kwargs))
        for bad in ({},dict(action='oops'),dict(action='approve',tw_card_id='999')):
            self.assertEqual(review(**bad)[0],400)
        self.assertEqual(self.n('mapping_decisions'),0)
        self.assertEqual(review(action='approve',tw_card_id='1')[0],200)
        self.assertEqual(self.n('limitless_deck_cards',"local_tw_card_id='1'"),1)
        self.assertEqual(review(action='reject')[0],200)
        self.assertEqual(review(action='reject')[0],200)
        self.assertEqual(self.one('SELECT version,status FROM mapping_decisions'),dict(version=2,status='rejected'))
        self.assertTrue(hooks.reconcile(stages=['mapping'])['success'])
        self.assertEqual(self.n('limitless_deck_cards',"local_tw_card_id='bad'"),2)
        self.assertEqual(self.n('limitless_deck_cards','local_tw_card_id IS NULL'),1)
        with ledger.connection() as conn:
            self.assertIsNone(repo.resolve_local_tw_card_row(conn.cursor(),dict(language='jp',set_code='SV8',
                              set_number='1',local_tw_card_id='1'),use_tcgdex=False))
            self.assertIsNone(Hub(conn).resolve_to_tw_printing(jp_set_code='SV8',jp_set_number='1'))

    def test_public_read_paths_reject_every_write_or_commit(self):
        import psycopg2.extras
        self.save_tw()
        self.sql('''INSERT INTO imported_decks(deck_code,card_list) VALUES('a','[{"id":101,"c":1}]');
            INSERT INTO limitless_decks(deck_id,title) VALUES('d','test');
            INSERT INTO limitless_deck_cards(deck_id,language,mode,section,line_order,count,set_code,set_number,card_name)
            VALUES('d','jp','normal','pokemon',1,1,'SV8','1','ヒトカゲ')''')
        real = base.database.get_db_connection
        writes = []
        class ReadonlyCursor(psycopg2.extras.RealDictCursor):
            def execute(self, query, vars=None):
                if query.lstrip().split()[0].upper() not in ('SELECT','WITH','SAVEPOINT','ROLLBACK','RELEASE'):
                    writes.append(query)
                return super().execute(query, vars)
        def read_only():
            native = real()
            native.set_session(readonly=True)
            native.cursor_factory = ReadonlyCursor
            proxy = Mock(wraps=native)
            proxy.commit.side_effect = lambda: writes.append('COMMIT')
            return proxy
        dex = dict(id='SV8-001',name='ヒトカゲ',localId='001',set={'id':'SV8'},category='Pokemon')
        bridge = Mock()
        bridge.search_and_get_target_only.return_value = [dex]
        r = self.routes
        with patch.object(base.database,'get_db_connection',side_effect=read_only), \
             patch.object(r,'find_japanese_card',return_value=dex), patch.object(r,'get_bridge',return_value=bridge), \
             patch.object(r,'prefetch_variants',return_value={101:{'set_code':'SV8','set_no':'1'}}):
            for call, url in [(r.search_cards,'/api/search?q=モック'),(r.search_jp_cards,'/api/jp/search?q=中文'),
                              (lambda: r.get_card_variants('1'),'/api/card/variants/1'),
                              (lambda: r.get_japanese_deck_content('a'),'/api/decks/japanese/a'),
                              (r.get_japanese_decks,'/api/decks/japanese/list'),
                              (lambda: r.get_limitless_deck('d'),'/api/limitless-decks/d?full=1&use_tcgdex=0'),
                              (lambda: r.get_limitless_deck_cards('d'),'/api/limitless-decks/d/cards?include_debug=1&use_tcgdex=0')]:
                status, response = self.api(call,url,method='GET')
                self.assertEqual(status,200,(url,response))
        self.assertEqual(writes,[])
        self.assertEqual(self.n('id_mapping'),0)
        self.assertEqual(self.n('card_printings'),1)
        self.assertEqual(self.n('limitless_deck_cards','local_tw_card_id IS NOT NULL'),0)
