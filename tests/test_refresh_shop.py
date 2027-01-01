"""Synthetic ptcgtw responses, no network. PG tests use a private Unix socket cluster."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

if __package__:
    from . import test_phase4_1_jobs_and_locks as base
else:
    import test_phase4_1_jobs_and_locks as base


def setUpModule():
    global shop, jobs
    base.setUpModule()
    shop, jobs = base.shop, base.jobs


def article(code, stamp='2026-12-31'):
    return f'''<article class="deck-card"><div class="deck-image-wrap" data-ptcgtw="{code}"
        data-images='["test.jpg"]'></div><div class="deck-body">
        <div class="deck-meta"><span>名次 4</span><span>{stamp}</span></div>
        <h2 class="deck-title"><a href="/?page=9000">Test {code}</a></h2>
        <p class="deck-event">Test Cup</p><div class="deck-tags"><a href="?search=a&amp;page=99">A</a></div>
        </div></article>'''


def listing(path, page, pages, *items):
    mode = {'DJ': 'JP', 'DE': 'EN'}[path]
    # Two pagers, a search link and unrelated title URL, as on a real index.
    nav = f'''<nav class="deck-pagination"><span class="current">{page}</span>
        <a href="?path={path}&amp;mode={mode}&amp;page={pages}">end</a></nav>'''
    return nav + ''.join(items or [article(path + str(page))]) + nav


def line(vid=101, count='3', number='002/077'):
    return {'variant_id': vid, '張數': count, 'set_name': 'QA', 'set_no': number, 'name_tw': '測試卡'}


class ShopFormat(unittest.TestCase):
    def test_date_is_calendar_value_not_rank_or_title(self):
        data = shop.parse_deck_articles(''.join([article('invalid', '2026-02-29'), article('old', '2024/2/29'),
            article('new'), article('rank', '第1名'), article('time', '<time datetime="2026-12-09">x</time>')]))
        self.assertEqual([(d['code'], d['date']) for d in data], [
            ('new', '2026-12-31'), ('time', '2026-12-09'), ('old', '2024-02-29'), ('invalid', ''), ('rank', '')])
        self.assertEqual((data[0]['tags'], data[0]['image_url'], data[0]['event_name']), (['A'], 'test.jpg', 'Test Cup'))

    def test_clean_home_and_scoped_pager(self):
        for path, mode, end in [('DJ', 'JP', 2675), ('DE', 'EN', 135)]:
            text = listing(path, 1, end) + f'<div class="deck-count">共 {end: ,} 筆</div>'
            with patch.object(shop, '_fetch_with_retry', return_value=SimpleNamespace(text=text)) as fetch:
                self.assertEqual(shop._read_list(path, 1)[1:], (end, end, 0))
                fetch.assert_called_once_with('GET', f'{shop.BASE_URL}/{path}')
                with self.assertRaisesRegex(ValueError, 'Wrong page'):
                    shop._read_list(path, 2)
                self.assertEqual(fetch.call_args.args[1], f'{shop.BASE_URL}/{path}?path={path}&mode={mode}&page=2')
        with patch.object(shop.config, 'JP_DECK_AUTHORIZED_PAGINATION', False, create=True), \
             patch.object(shop.update_http, 'request') as network, self.assertRaises(RuntimeError):
            shop._read_list('DJ', 2)
        network.assert_not_called()

    def test_reject_wrong_region_and_do_not_verify_incomplete_page(self):
        wrong = listing('DJ', 1, 3).replace('deck-card', 'deck-card deck-source-en')
        with patch.object(shop, '_fetch_with_retry', return_value=SimpleNamespace(text=wrong)):
            with self.assertRaisesRegex(ValueError, 'Wrong region'):
                shop._read_list('DJ', 1)
        cut = listing('DE', 1, 135) + '<div class="deck-count">共 2,684 筆</div>'
        with patch.object(shop, '_fetch_with_retry', return_value=SimpleNamespace(text=cut)):
            self.assertEqual(shop._read_list('DE', 1)[-1], 1)

    def test_detail_contract_and_claim(self):
        with patch.object(shop, '_fetch_with_retry') as fetch:
            fetch.return_value.json.return_value = {'success': 'false', 'deck': [line()]}
            self.assertIsNone(shop.fetch_deck_from_api('X'))
            fetch.return_value.json.return_value = {'success': True, 'deck': [line()]}
            self.assertEqual(shop.fetch_deck_from_api('X'), [line()])
            fetch.assert_called_with('POST', shop.DETAIL_API_URL, payload={'code': 'X'})
        for bad in ([dict(line(), count=1)], [line(count=59), line(vid=102, count=2)]):
            with self.assertRaises(ValueError):
                shop.validate_raw_deck_detail(bad)
        for value in (True, -1, 1.5):
            with self.assertRaises(ValueError):
                shop.run_history_batch(pages_per_run=value)
        with patch.object(jobs, 'run', return_value='job') as run:
            self.assertEqual(shop.run_history_batch(slot_key='slot'), 'job')
            self.assertEqual(run.call_args.args[:2], ('jp_decks.history', 'decks:shop'))
            self.assertEqual(run.call_args.kwargs, dict(slot_key='slot', background=True,
                params=dict(workers=3, pages_per_run=10, max_decks=100)))


class ShopPG(unittest.TestCase):
    sql = base.PostgreSQL16Tests.sql

    @classmethod
    def setUpClass(cls):
        dsn = cls.enterClassContext(base.pg16_cluster())
        cls.enterClassContext(patch.object(base.config, 'DATABASE_URL', dsn))
        base.database.init_db()

    def setUp(self):
        base.PostgreSQL16Tests.setUp(self)
        self.sql('''TRUNCATE imported_decks, cards, id_mapping, shop_detail_queue, shop_source_bounds,
            crawler_items, crawler_retries, crawler_manifests, crawler_pages, mapping_decisions, logical_cards,
            identity_outbox, external_card_aliases RESTART IDENTITY CASCADE''')
        self.pages, self.details, self.urls = [], [], []
        self.bounds = {'DJ': 4, 'DE': 2}
        self.responses = {}
        self.payloads = {}
        self.enterContext(patch.object(shop.config, 'JP_DECK_AUTHORIZED_PAGINATION', True, create=True))
        self.enterContext(patch.object(shop.update_http, 'request', side_effect=self.respond))

    def respond(self, url, *, method='GET', **kwargs):
        self.urls.append(url)
        if method == 'POST' and url == shop.DETAIL_API_URL:
            code = kwargs['json']['code']
            self.details.append(code)
            deck = self.payloads.get(code, [line()])
            return SimpleNamespace(status_code=200, json=lambda: dict(success=deck is not None, deck=deck))
        parts = urlsplit(url)
        path = parts.path[1:]
        page = int(parse_qs(parts.query).get('page', ['1'])[0])
        self.pages.append((path, page))
        text = self.responses.get((path, page), listing(path, page, self.bounds[path]))
        return SimpleNamespace(status_code=200 if text is not None else 503, text=text)

    def seed(self):
        self.sql("""INSERT INTO cards(card_id,card_type,name,set_code,set_number)
            VALUES ('888','Pokémon','測試卡','qa','2')""")

    def batch(self, n, limit=1):
        out = shop.run_history_batch(1, n, limit, background=False)
        self.assertEqual(out['planned_count'], sum(out[k] for k in jobs.COUNTERS))
        self.assertEqual(out['success'], out['status'] in jobs.SUCCESS)
        return out

    def test_new_database_daily_dates_duplicate_and_replay_without_card_http(self):
        self.sql("""INSERT INTO imported_decks(deck_code,deck_date,card_list) VALUES
            ('rank','名次 7','[]'),('missing',NULL,'[]'),('old','2026/12/5','[]'),('bad','2026-02-30','[]')""")
        self.responses['DJ', 1] = listing('DJ', 1, 4, article('CT'), article('CT', '2026-01-01'))
        self.responses['DE', 1] = listing('DE', 1, 2, article('LL', '2026-12-03'))
        out = shop.run_daily_update(1, {'DJ': 1, 'DE': 1}, background=False)
        self.assertEqual((out['status'], out['committed_inserted'], out['quarantined_count']), ('partial', 2, 2), out)
        self.assertEqual(out['dates_repaired'], 4)
        self.assertEqual(len(self.urls), 4)
        self.assertEqual(self.sql('SELECT deck_date FROM imported_decks ORDER BY deck_date DESC'),
                         [dict(deck_date=d) for d in ('2026-12-31', '2026-12-05', '2026-12-03', '', '', '')])
        self.assertFalse(self.sql('SELECT * FROM cards'))
        self.assertFalse(self.sql('SELECT * FROM deck_cards'))
        self.assertFalse(self.sql('SELECT * FROM id_mapping'))
        self.assertEqual([r['source'] for r in self.sql('SELECT * FROM shop_detail_queue ORDER BY deck_code')], ['jp', 'en'])
        for r in self.sql("SELECT * FROM imported_decks WHERE detail_status='quarantined'"):
            self.assertEqual(json.loads(r['raw_detail_json']), [line()])
            self.assertEqual(r['card_list'], '[]')
            self.assertIsNone(r['detail_updated_at'])
        self.seed()
        self.sql('UPDATE shop_detail_queue SET retry_at=NULL')
        out = shop.run_detail_backfill(1, 2, background=False)
        self.assertEqual(out['committed_updated'], 2, out)
        self.assertEqual(len(self.urls), 4)
        self.assertEqual(len(self.sql('SELECT * FROM deck_cards')), 2)
        self.assertEqual(self.sql('SELECT local_card_id,confidence FROM id_mapping'),
                         [dict(local_card_id='888', confidence='HIGH')])
        self.assertFalse(self.sql('SELECT * FROM shop_detail_queue'))
        self.sql("UPDATE imported_decks SET deck_date='名次 1' WHERE deck_code='CT'")
        out = shop.run_daily_update(1, {'DJ': 1, 'DE': 1}, background=False)
        self.assertTrue(out['success'], out)
        self.assertEqual(self.sql("SELECT deck_date FROM imported_decks WHERE deck_code='CT'")[0]['deck_date'], '2026-12-31')
        self.assertEqual(len(self.details), 2)

    def test_incomplete_page_keeps_rows_not_frontier_and_older_event_cannot_regress(self):
        self.seed()
        self.responses['DJ', 1] = listing('DJ', 1, 4, article('A'), article(''))
        out = self.batch(1)
        self.assertEqual((out['status'], out['history_next']['DJ']), ('partial', 1))
        self.assertEqual(self.details, ['A'])
        self.responses['DJ', 1] = listing('DJ', 1, 4, article('A'), article('B'))
        self.responses['DJ', 2] = listing('DJ', 2, 4, article('A', '2025-01-01'), article('C'))
        out = self.batch(4, 5)
        self.assertEqual(self.pages, [('DJ', 1), ('DE', 1), ('DJ', 1), ('DE', 2), ('DJ', 2)])
        self.assertTrue(out['success'], out)
        self.assertEqual(self.details.count('A'), 1)
        self.assertEqual(self.sql("SELECT deck_date FROM imported_decks WHERE deck_code='A'"),
                         [dict(deck_date='2026-12-31')])

    def test_rejected_or_late_detail_does_not_replace_publication(self):
        self.seed()
        self.payloads['X'] = [line(count='60')]
        self.assertEqual(shop.process_deck_detail('X', fetch_seq=10), 'new')
        read = 'SELECT card_list,detail_generation,updated_at,detail_updated_at FROM imported_decks'
        before = self.sql(read)
        for bad in (None, [line(count=0)]):
            self.payloads['X'] = bad
            self.assertEqual(shop.process_deck_detail('X', fetch_seq=9), 'stale')
            self.assertFalse(self.sql('SELECT * FROM shop_detail_queue'))
        for bad in ([line(count=2)], [line(vid='bad')], [line(vid=333, count=60, number='003')],
                    [line(vid=102, count=30), line(vid=102, number='001', count=30)]):
            self.payloads['X'] = bad
            self.assertEqual(shop.process_deck_detail('X', fetch_seq=11), 'quarantined', bad)
            self.assertEqual(self.sql(read), before)
            self.assertEqual(self.sql('SELECT quantity FROM deck_cards'), [dict(quantity=60)])
            self.assertEqual(self.sql('SELECT count FROM deck_search_index'), [dict(count=60)])
        self.assertEqual(shop._backfill_codes(20, 1), [])
        self.assertEqual(self.sql('SELECT attempts FROM shop_detail_queue'), [dict(attempts=4)])
        self.assertEqual(self.sql('SELECT external_variant_id FROM id_mapping'), [dict(external_variant_id=101)])

    def test_paginated_then_tail_backlog_and_hole_no_repeated_short_region(self):
        self.seed()
        self.sql("INSERT INTO update_cursors VALUES ('DJ',45),('DE',90),('shop:source',2)")
        with patch.object(shop, 'detect_total_pages', side_effect=AssertionError('no probing')):
            a = self.batch(3)
            self.assertEqual(a['history_next'], {'DJ': 3, 'DE': 2}, a)
            self.assertEqual(a['backlog_remaining'], 2)
            self.assertEqual(self.pages, [('DJ', 1), ('DE', 1), ('DJ', 2)])
            b = self.batch(10)
            self.assertEqual(b['history_next'], {'DJ': 5, 'DE': 3}, b)
            self.assertEqual(self.pages[3:], [('DE', 2), ('DJ', 3), ('DJ', 4)])
            self.assertEqual(self.batch(8, 5)['backlog_remaining'], 0)
            self.assertEqual(self.batch(8)['status'], 'no_change')
            self.assertEqual((len(self.pages), len(set(self.details))), (6, 6))
            self.sql("DELETE FROM imported_decks WHERE deck_code='DJ2'")
            self.assertEqual(self.batch(10)['committed_inserted'], 1)
            self.assertEqual(self.pages[6:], [('DJ', 2)])
        cursors = {r['source']: r['next_page'] for r in self.sql('SELECT * FROM update_cursors')}
        self.assertEqual((cursors['DJ'], cursors['DE'], cursors['shop:source']), (45, 90, 2))
        self.assertEqual((cursors['shop:history:DJ'], cursors['shop:history:DE']), (5, 3))

    def test_walk_across_partial_runs_without_catalogue_or_boundary_probes(self):
        self.bounds = {'DJ': 2675, 'DE': 135}
        for _ in range(4):
            out = self.batch(1)
            self.assertEqual((out['status'], out['quarantined_count']), ('partial', 1), out)
        self.assertEqual(self.pages, [('DJ', 1), ('DE', 1), ('DJ', 2), ('DE', 2)])
        self.assertEqual(out['history_pages'], self.bounds)
        self.assertEqual(out['history_next'], {'DJ': 3, 'DE': 3})
        self.assertFalse(self.sql('SELECT * FROM update_cursors'))
        self.assertEqual(len(self.sql('SELECT * FROM shop_detail_queue WHERE raw_payload IS NOT NULL')), 4)
        self.sql('UPDATE shop_detail_queue SET retry_at=NULL')
        self.assertEqual(shop._backfill_codes(4, None), [])
        self.seed()
        self.assertEqual(self.batch(1, 2)['committed_updated'], 2)
        self.assertEqual(len(self.details), 4)  # re-resolve cached payloads, no refetch

    def test_shifted_tail_and_growth_do_not_restart_the_whole_walk(self):
        self.seed()
        self.batch(6, 10)
        self.sql("DELETE FROM imported_decks WHERE deck_code='DJ4'")
        self.bounds['DJ'] = 5
        self.responses['DJ', 4] = listing('DJ', 4, 5, article('shifted'))
        self.responses['DJ', 5] = listing('DJ', 5, 5, article('DJ4'))
        self.assertEqual(self.batch(1)['history_next']['DJ'], 5)
        self.assertEqual(self.batch(1)['history_next']['DJ'], 6)
        self.assertEqual(self.pages[6:], [('DJ', 4), ('DJ', 5)])
        self.assertEqual(self.batch(3)['status'], 'no_change')
        self.assertEqual(len(self.pages), 8)

    def test_gap_fill_verifies_endpoints_and_keeps_its_own_cursors(self):
        self.seed()
        self.sql("INSERT INTO update_cursors VALUES ('shop:history:DJ',12)")
        out = shop.run_gap_fill_update(1, 2, background=False)
        self.assertTrue(out['success'], out)
        self.assertEqual(self.pages, [('DJ', 1), ('DJ', 4), ('DE', 1), ('DE', 2), ('DJ', 1), ('DE', 1)])
        self.assertEqual(out['cursors'], {'DJ': 2, 'DE': 2, 'shop:source': 1})
        self.assertEqual(shop.get_source_bounds('DJ')['known_total'], 4)
        self.responses['DJ', 4] = listing('DJ', 1, 4)
        self.assertFalse(shop.run_gap_fill_update(1, 2, background=False)['success'])
        saved = {r['source']: r['next_page'] for r in self.sql('SELECT * FROM update_cursors')}
        self.assertEqual(saved, {**out['cursors'], 'shop:history:DJ': 12})
        bounds = shop.get_source_bounds('DJ')
        self.assertEqual((bounds['known_pages'], bounds['probe_status']), (4, 'unknown'))

    def test_partial_one_page_resume_retries_and_broken_region(self):
        self.seed()
        self.responses['DJ', 1] = None
        self.payloads['DE1'] = None
        self.assertEqual(self.batch(1)['status'], 'failed')
        b = self.batch(1)
        self.assertEqual((b['status'], b['failed_count']), ('partial', 1), b)
        self.assertFalse(self.sql('SELECT * FROM update_cursors'))
        self.assertEqual(self.batch(4)['history_next'], {'DJ': 1, 'DE': 3})
        self.assertEqual(self.pages, [('DJ', 1), ('DE', 1), ('DJ', 1), ('DE', 2)])
        self.sql("UPDATE crawler_retries SET updated_at='2025-01-01'; UPDATE shop_detail_queue SET retry_at=NULL")
        self.responses.clear()
        self.payloads.clear()
        result = self.batch(2)
        self.assertEqual(self.pages[-2:], [('DJ', 1), ('DJ', 2)])
        self.assertEqual(self.details, ['DE1', 'DE2', 'DE1'])
        self.assertTrue(result['success'], result)
        self.assertEqual(result['history_next'], {'DJ': 3, 'DE': 3})

    def test_home_only_no_pagination_or_cursor_mutation_even_on_error(self):
        self.seed()
        self.batch(3, 3)
        self.sql("""INSERT INTO imported_decks(deck_code,deck_date) VALUES ('old',''), ('legacy','');
            INSERT INTO shop_detail_queue(deck_code,state,updated_at) VALUES ('old','failed','2020-01-01')""")
        cursors = 'SELECT * FROM update_cursors ORDER BY source'
        manifests = 'SELECT * FROM crawler_manifests ORDER BY set_code'
        snapshots = 'SELECT * FROM crawler_pages ORDER BY set_code,page'
        expected = self.sql(cursors), self.sql(manifests), self.sql(snapshots)
        self.urls.clear()
        with patch.object(shop.config, 'JP_DECK_AUTHORIZED_PAGINATION', False):
            out = self.batch(0, 3)
            self.assertEqual(out['history_scope'], 'home_only', out)
            self.assertIn('不含歷史分頁', out['message'])
            self.assertTrue(out['success'], out)
            self.assertNotIn('history_next', out)
            self.assertEqual(out['cursors'], {})
            self.assertEqual(self.urls, [shop.BASE_URL + '/DJ', shop.BASE_URL + '/DE'] + [shop.DETAIL_API_URL] * 2)
            self.assertEqual(set(self.details[-2:]), {'old', 'legacy'})
            self.responses['DE', 1] = None
            self.assertFalse(self.batch(0)['success'])
        self.assertEqual((self.sql(cursors), self.sql(manifests), self.sql(snapshots)), expected)

    def test_home_only_drains_overflow_without_repeating_fresh_or_cooling_details(self):
        self.seed()
        self.responses['DJ', 1] = listing('DJ', 1, 4, article('A'), article('B'))
        self.payloads['A'] = None
        with patch.object(shop, 'DETAIL_FETCH_CAP', 1), patch.object(shop.config, 'JP_DECK_AUTHORIZED_PAGINATION', False):
            daily = shop.run_daily_update(1, background=False)
            self.assertEqual(self.pages, [('DJ', 1), ('DE', 1)])
            self.assertEqual((daily['failed_count'], daily['pending_count']), (1, 2), daily)
        self.assertEqual(self.batch(0, 1)['backlog_remaining'], 2)
        self.assertEqual(self.batch(0, 1)['backlog_remaining'], 1)
        self.assertEqual(self.details, ['A', 'B', 'DE1'])
        self.assertFalse(self.batch(0, 1)['success'])
        self.assertEqual(len(self.details), 3)
        self.sql('UPDATE shop_detail_queue SET retry_at=NULL')
        self.payloads.clear()
        self.assertEqual(self.batch(0)['backlog_remaining'], 0)
        self.assertEqual(self.details[-1], 'A')
        self.assertEqual(self.batch(0)['status'], 'no_change')
        self.assertFalse(self.sql('SELECT * FROM update_cursors'))

    def test_worker_exception_cannot_pin_oldest_item_or_list_progress(self):
        self.seed()
        with patch.object(shop, 'process_deck_detail', side_effect=RuntimeError('worker error')):
            out = self.batch(2)
        self.assertEqual((out['status'], out['failed_count']), ('partial', 1), out)
        self.assertEqual(self.sql("SELECT deck_code FROM shop_detail_queue WHERE state='failed' AND retry_at>now()"),
                         [dict(deck_code='DJ1')])
        self.assertEqual(self.batch(1)['history_next'], {'DJ': 3, 'DE': 2})
        self.assertEqual(self.details, ['DE1'])

    def test_cancelled_worker_cannot_publish_late_response_or_move_cursor(self):
        self.seed()

        def cancel_after_fetch(code):
            self.coord.cancel(jobs.current().run_id)
            return [line()]

        with patch.object(shop, 'fetch_deck_from_api', side_effect=cancel_after_fetch), self.assertLogs(jobs.log):
            self.assertEqual(self.batch(1)['status'], 'cancelled')
        self.assertFalse(self.sql('SELECT * FROM update_cursors'))
        self.assertFalse(self.sql('SELECT * FROM deck_cards'))
        self.assertFalse(self.sql('SELECT * FROM id_mapping'))
        self.assertEqual(self.sql('SELECT deck_code,state FROM shop_detail_queue'),
                         [dict(deck_code='DJ1', state='pending')])
        out = self.batch(1, 2)
        self.assertTrue(out['success'], out)
        self.assertEqual(self.pages, [('DJ', 1), ('DE', 1)])
        self.assertFalse(self.sql('SELECT * FROM shop_detail_queue'))

    def test_failed_article_commit_blocks_only_that_frontier(self):
        self.seed()
        self.sql("""CREATE FUNCTION stop_page() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF new.deck_code='DJ2' THEN RAISE EXCEPTION 'stop'; END IF; RETURN new; END $$;
            CREATE CONSTRAINT TRIGGER stop_page AFTER INSERT ON shop_detail_queue
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION stop_page()""")
        try:
            out = self.batch(6, 10)
        finally:
            self.sql('DROP TRIGGER stop_page ON shop_detail_queue; DROP FUNCTION stop_page()')
        self.assertEqual(out['history_next'], {'DJ': 2, 'DE': 3}, out)
        self.assertEqual(out['status'], 'partial')
        self.assertNotIn('DJ2', self.details)
        self.assertFalse(self.sql("SELECT id FROM imported_decks WHERE deck_code='DJ2'"))
        self.assertEqual(self.batch(1)['history_next']['DJ'], 3)
        self.assertEqual(self.pages[-1], ('DJ', 2))
