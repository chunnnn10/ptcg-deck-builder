"""Small synthetic Limitless pages only. No live network or developer database."""
from contextlib import closing
import sqlite3
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

if __package__:
    from . import test_phase4_1_jobs_and_locks as base
else:
    import test_phase4_1_jobs_and_locks as base


def setUpModule():
    global ll, jobs, parser
    base.setUpModule()  # replaces the DSN, blocks requests and provides a private PG16 cluster
    ll, jobs, parser = base.ll, base.jobs, base.ll.parser


def index(region, page, last, ids):
    rows = []
    for tid in ids:
        if region == 'jp':
            attrs = 'data-date="2026-12-30" data-shop="Test shop" data-city="Test"'
            href = f'https://limitlesstcg.com/tournaments/jp/{tid}'
        else:
            attrs = 'data-date="2026-12-03" data-name="Cup" data-players="1,234"'
            href = f'/tournaments/{tid}'
        rows.append(f'<tr {attrs}><td><a href="{href}">X</a></td></tr>')
    return ('<table class="data-table completed-tournaments">' + ''.join(rows) + '</table>'
            f'<ul class="pagination" data-current="{page}" data-max="{last}"></ul>')


def event(tid, ids):
    jp = tid.startswith('jp-')
    date = '30th December 2026' if jp else '3rd December 2026'
    rows = []
    for rank, did in enumerate(ids, 1):
        attr = '' if jp else f'data-rank="{rank}" data-name="A"'
        href = f'https://limitlesstcg.com/decks/list/jp/{did}' if jp else f'/decks/list/{did}'
        rows.append(f'<tr {attr}><td>{rank}</td><td>A</td><td><a href="{href}">list</a></td></tr>')
    return ('<div class="infobox-heading">Test</div>'
            f'<div class="infobox-line">{date} • 42 Players</div>'
            '<table class="data-table">' + ''.join(rows) + '</table>')


def deck(lang, qty=2, mode='regular'):
    return f'''<div class="decklist" data-lang="{lang}">
        <select data-query="mode"><option value="{mode}" selected>Test</option></select>
        <div class="decklist-column"><div class="decklist-column-heading">Trainer ({qty})</div>
        <div class="decklist-card" data-lang="{lang}"><a href="/cards/{lang}/T/7" class="card-link">
        <span class="card-count">{qty}</span><span class="card-name">Test {lang}</span>
        </a></div></div></div>'''


class Source:
    def __init__(self, **pages):
        self.pages = pages
        self.events = {}
        self.overrides = {}
        self.indexes, self.details, self.decks = [], [], []

    def get_text(self, url, params=None):
        path = urlsplit(url).path
        if path in ('/tournaments', '/tournaments/jp'):
            region = 'jp' if path.endswith('/jp') else 'global'
            page = (params or {}).get('page', 1)
            self.indexes.append((region, page))
            if (params or {}).get('show') == 'all':
                raise ValueError('unsupported page size')
            pages = self.pages[region]
            data = pages[page - 1]
            return index(region, page, len(pages), data) if isinstance(data, list) else data
        if path.startswith('/tournaments/'):
            tid = parser.tournament_id_from_url(url)
            self.details.append(tid)
            data = self.events.get(tid, [int(tid.split('-')[-1]) * 10])
            return event(tid, data) if isinstance(data, list) else data
        did = parser.deck_id_from_url(url)
        lang = params['lang']
        self.decks.append((did, lang))
        return self.overrides.get((did, lang), deck(lang, mode=params.get('mode', 'regular')))

    def close(self):
        pass


class OfflineTests(unittest.TestCase):
    def test_advertised_pagination_and_real_shapes(self):
        for region, fn, last, date in [('global', parser.parse_global_tournament_index, 22, '2026-12-03'),
                                       ('jp', parser.parse_jp_tournament_index, 226, '2026-12-30')]:
            html = index(region, 1, last, [9, 8])
            self.assertEqual([r['date'] for r in fn(html)], [date, date])
            self.assertTrue(parser.has_next_index_page(html, 1))
            self.assertFalse(parser.has_next_index_page(index(region, last, last, [1]), last))
            with self.assertRaises(ValueError):
                parser.has_next_index_page(html, 2)
            for bad in (html.replace(date, '2026-02-30', 1), html.replace('/9"', '/9junk"', 1),
                        html.replace(date, '9999-12-31', 1)):
                with self.assertRaises(ValueError):
                    fn(bad)
        with self.assertRaises(ValueError):
            parser.parse_global_tournament_index(index('jp', 1, 2, [1]))
        self.assertTrue(parser.has_next_index_page('<a href="?page=101">more</a>', 100))

    def test_mixed_or_inconsistent_rows_are_not_publishable(self):
        html = deck('en')
        for invalid in (html.replace('cards/en/T/7', 'cards/jp/T/7?translate=en'),
                        html.replace('Trainer (2)', 'Trainer (3)'), html.replace('>2<', '>-2<'),
                        html.replace('regular', 'bling'), html.replace('data-lang="en"', 'data-lang="jp"'),
                        html.replace('class="card-link"', 'class="lost"')):
            with self.assertRaises(ValueError):
                parser.parse_decklist(invalid, 'en', 'normal')

    def test_same_claim_contract_and_strict_options(self):
        with patch.object(jobs, 'run', return_value='job') as run:
            self.assertEqual(ll.start_history_batch({'max_decks': '3'}, slot_key='s'), 'job')
            self.assertEqual(run.call_args.args[:2], ('limitless.history', 'decks:limitless'))
            self.assertTrue(run.call_args.kwargs['background'])
            self.assertEqual(run.call_args.kwargs['params']['max_decks'], 3)
            self.assertEqual(run.call_args.kwargs['slot_key'], 's')
            for bad in ([], {'regions': ['tw']}, {'max_index_pages_per_region': 0}, {'max_decks': True}):
                with self.assertRaises(ValueError):
                    ll.start_history_batch(bad)
            self.assertEqual(run.call_count, 1)

    def test_jp_sweep_past_100_under_page_budget_and_shared_lock(self):
        db = self.enterContext(closing(sqlite3.connect(':memory:', check_same_thread=False)))
        jobs.sqlite_schema(db)
        src = Source(jp=[[i] for i in range(226, 0, -1)])
        coord = jobs.Coordinator(db)
        self.enterContext(patch.object(jobs, '_default', coord))
        self.enterContext(patch.object(ll, 'LimitlessClient', return_value=src))
        self.enterContext(patch.object(ll.database, 'get_db_connection', return_value=Mock()))
        process = self.enterContext(patch.object(ll, 'update_tournament',
            return_value=dict(decks=1, fetched=1, failed=0, skipped=0)))
        opts = dict(regions=['jp'], max_index_pages_per_region=100, max_tournaments_per_region=100)
        owner = coord.claim('limitless', 'decks:limitless')
        with self.assertRaises(jobs.Conflict):
            ll.start_history_batch(opts, background=False)
        coord.finish(owner, jobs.result())
        for i, expected in enumerate((101, 201, 1)):
            result = ll.start_history_batch(opts, background=False, idempotency_key=str(i))
            self.assertEqual(result['cursors'], {'limitless.history:jp': expected})
        with self.assertRaises(jobs.Conflict):
            ll.start_history_batch(opts, background=False, idempotency_key='2')
        self.assertEqual([p for _, p in src.indexes], list(range(1, 227)))
        self.assertEqual([c.args[0] for c in process.call_args_list], [f'jp-{i}' for i in range(226, 0, -1)])

    def test_history_restart_uses_attempt_journal_for_failed_pages_not_success_watermark(self):
        db = self.enterContext(closing(sqlite3.connect(':memory:', check_same_thread=False)))
        jobs.sqlite_schema(db)
        src = Source(jp=[[3], 'bad', [1]])
        visited = []

        def process(tid, *args, **kwargs):
            visited.append(tid)
            return dict(decks=1, fetched=1, failed=0, skipped=0)

        with patch.object(ll, 'LimitlessClient', return_value=src), \
                patch.object(ll.database, 'get_db_connection', return_value=Mock()), \
                patch.object(ll, 'update_tournament', side_effect=process):
            for status in ('succeeded', 'failed', 'succeeded', 'succeeded', 'succeeded'):
                if len(src.indexes) == 4:
                    src.pages['jp'][1] = [2]
                with patch.object(jobs, '_default', jobs.Coordinator(db)):
                    result = ll.start_history_batch({'regions': ['jp']}, background=False)
                self.assertEqual(result['status'], status, result)
                if status == 'failed':
                    self.assertFalse(result['cursors'])
                    self.assertEqual(db.execute('SELECT next_page FROM update_cursors').fetchall(), [(2,)])
        self.assertEqual(visited, ['jp-3', 'jp-1', 'jp-3', 'jp-2'])
        self.assertEqual([p for _, p in src.indexes], [1, 2, 3, 1, 2])


class PostgresRefreshTests(unittest.TestCase):
    sql = base.PostgreSQL16Tests.sql

    @classmethod
    def setUpClass(cls):
        base.PostgreSQL16Tests.setUpClass.__func__(cls)

    def setUp(self):
        base.PostgreSQL16Tests.setUp(self)
        self.sql('TRUNCATE cards, jp_cards, limitless_tournaments, limitless_decks, limitless_update_logs CASCADE')
        self.src = Source(jp=[[3, 2, 1]], **{'global': [[3, 2, 1]]})
        self.enterContext(patch.object(ll, 'LimitlessClient', return_value=self.src))
        self.hints = self.enterContext(patch.object(ll, 'prefetch_tcgdex'))

    def batch(self, history=True, **extra):
        # New coordinator per batch: no in-memory paging or fairness state.
        fn = ll.start_history_batch if history else ll.start_update
        opts = dict(max_tournaments_per_region=1, max_decks=1, max_index_pages_per_region=1)
        with patch.object(jobs, '_default', jobs.Coordinator()):
            result = fn({**opts, **extra}, background=False)
        self.assertEqual(result['planned_count'], sum(result[k] for k in jobs.COUNTERS))
        self.assertEqual(result['success'], result['status'] in jobs.SUCCESS)
        self.hints.assert_not_called()
        return result

    def test_release_admin_missing_jp_catalogue_only_skips_translation(self):
        from services.limitless_decks import repository
        lookup = repository.find_local_tw_card_row_by_name
        with closing(base.database.get_db_connection()) as conn, conn.cursor() as cur:
            cur.execute("""SET LOCAL search_path = pg_temp;
                CREATE TEMP TABLE cards (LIKE public.cards INCLUDING DEFAULTS);
                CREATE TEMP TABLE limitless_card_mapping (jp_name text, en_name text);
                INSERT INTO cards(card_id,card_type,name) VALUES ('101','Trainer','合成測試卡')""")
            self.assertFalse(repository._db.has_table(conn, 'jp_cards'))
            with patch.object(repository, '_fetch_tw_names', return_value=['合成測試卡']) as hints:
                self.assertIsNone(lookup(cur, 'unmapped', 'trainer', use_tcgdex=False))
                self.assertEqual(lookup(cur, '合成測試卡', 'trainer', use_tcgdex=True)['card_id'], '101')
                hints.assert_not_called()
                hit = lookup(cur, 'unmapped', 'trainer', use_tcgdex=True)
                hints.assert_called_once_with('unmapped')
                self.assertEqual(hit['card_id'], '101')

                cur.execute("""CREATE TEMP TABLE jp_cards (LIKE public.jp_cards INCLUDING DEFAULTS);
                    INSERT INTO jp_cards(card_id,card_type,name,chinese_name)
                    VALUES ('jp101','Trainer','翻訳テスト','合成測試卡')""")
                self.assertEqual(lookup(cur, '翻訳テスト', 'trainer', use_tcgdex=False)['card_id'], '101')
                hints.assert_called_once_with('unmapped')

    def test_daily_after_filter_both_regions_new_before_stale_and_missing_catalogues(self):
        first = self.batch(False)
        self.assertTrue(first['success'], first)
        self.assertEqual(first['index_latest_dates'], {'jp': '2026-12-30', 'global': '2026-12-03'})
        self.assertEqual(self.src.details, ['3', 'jp-3'])
        self.assertEqual(self.sql('SELECT count(*) n FROM limitless_deck_cards WHERE local_tw_card_id IS NULL '
                                  'AND local_jp_card_id IS NULL')[0]['n'], 4)
        self.assertEqual(self.sql('SELECT count(*) n FROM limitless_tournaments')[0]['n'], 2)
        self.batch(False)
        self.assertEqual(self.src.details[-2:], ['jp-2', '2'])
        self.batch(False, stale_hours=0)
        self.assertEqual(self.src.details[-2:], ['1', 'jp-1'])
        self.assertEqual(self.batch(False)['status'], 'no_change')
        self.sql("DELETE FROM limitless_deck_cards WHERE deck_id='20' AND language='en'")
        self.assertEqual(self.batch(False)['committed_updated'], 1)
        self.assertEqual(self.src.details[-1], '2')

    def test_daily_one_region_or_later_page_bad_still_commits_healthy_details(self):
        self.src.pages = {'jp': ['denied'], 'global': [[4], '<html/>']}
        result = self.batch(False, max_index_pages_per_region=2, max_tournaments_per_region=2)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['failed_count'], 2)
        self.assertEqual(result['index_latest_dates'], {'global': '2026-12-03'})
        self.assertEqual(self.src.details, ['4'])
        self.src.pages = {'global': ['bad'], 'jp': [[5]]}
        self.assertEqual(self.batch(False)['status'], 'partial')
        self.assertEqual(self.src.details, ['4', 'jp-5'])
        self.src.pages = {'jp': ['bad'], 'global': ['bad']}
        self.assertEqual(self.batch(False)['status'], 'failed')
        self.assertFalse(self.sql('SELECT * FROM update_cursors'))

    def test_history_large_event_bad_first_language_page_tail_and_wrap_without_refetch(self):
        self.src.pages['jp'] = [[4, 3, 2], [1]]
        self.src.events['jp-4'] = [40, 41, 41, 42]
        self.src.overrides['jp-40', 'en'] = deck('en').replace('cards/en/T/7', 'cards/jp/T/7?translate=en')
        opts = dict(regions=['jp'], stale_hours=0)
        first = self.batch(**opts)
        self.assertFalse(first['success'], first)
        self.assertEqual(first['deferred_decks'], 2)
        self.assertEqual(self.sql('SELECT language FROM limitless_deck_staging')[0]['language'], 'jp')
        self.assertFalse(self.sql('SELECT * FROM limitless_deck_cards'))
        self.assertFalse(self.sql('SELECT * FROM update_cursors'))
        self.src.pages['jp'][0] = [5, 4, 3]  # do not lose queued 2 as the index shifts
        for _ in range(5):
            result = self.batch(**opts)
            self.assertTrue(result['success'], result)
            self.assertEqual(result['committed_updated'], 1)
        self.assertEqual([did for did, lang in self.src.decks if lang == 'jp'],
                         ['jp-40', 'jp-30', 'jp-20', 'jp-41', 'jp-42', 'jp-10'])
        self.assertEqual(self.src.details, ['jp-4', 'jp-3', 'jp-2', 'jp-1'])
        self.assertEqual(self.src.indexes, [('jp', 1), ('jp', 2)])
        self.assertEqual(result['cursors']['limitless.history:jp'], 1)
        self.src.overrides.clear()
        self.src.pages['jp'][0] = [4, 3, 2]
        self.batch(regions=['jp'])
        self.assertEqual(self.src.decks[-1], ('jp-40', 'en'))
        self.assertFalse(self.sql('SELECT * FROM limitless_deck_staging'))
        self.assertEqual(self.sql('SELECT count(*) n FROM limitless_deck_cards')[0]['n'], 12)

    def test_healthy_and_broken_regions_take_turns_under_one_shared_slot(self):
        self.src.events['3'] = 'broken event'
        for _ in range(4):
            self.batch(max_tournaments=1)
        self.assertEqual(self.src.details, ['3', 'jp-3', '2', 'jp-2'])
        self.assertEqual(self.src.indexes, [('global', 1), ('jp', 1)])
        self.assertFalse(self.sql("SELECT * FROM limitless_tournaments WHERE tournament_id='3'"))
        self.batch(False, max_tournaments=1)
        self.assertEqual(self.src.indexes[-2:], [('global', 1), ('jp', 1)])
        self.batch(max_tournaments=1)
        self.assertEqual(self.src.details[-1], '1')

    def test_index_budget_stops_after_enough_and_continues_past_fresh_pages(self):
        self.src.pages['global'] = [[3], [2], [1]]
        opts = dict(regions=['global'], max_index_pages_per_region=3)
        self.assertTrue(self.batch(False, **opts)['success'])
        self.assertEqual(self.src.indexes, [('global', 1)])
        self.assertTrue(self.batch(False, **opts)['success'])
        self.assertEqual(self.src.indexes[-2:], [('global', 1), ('global', 2)])
        self.assertEqual(self.src.details, ['3', '2'])
        result = self.batch(regions=['global'], max_index_pages_per_region=2)
        self.assertEqual(result['status'], 'no_change')
        self.assertEqual(result['cursors'], {'limitless.history:global': 3})
        self.assertEqual(self.batch(**opts)['history_pages'], {'global': [3]})
        self.assertEqual(self.src.details, ['3', '2', '1'])

    def test_previous_pair_survives_corruption_and_recovers(self):
        opts = dict(regions=['global'], stale_hours=0)
        self.assertTrue(self.batch(False, **opts)['success'])
        old = self.sql("SELECT fetched_at, raw_jp_text, raw_en_text FROM limitless_decks WHERE deck_id='30'")
        self.src.pages['global'] = [[3]]
        self.src.overrides['30', 'en'] = deck('en', qty=4)
        self.assertFalse(self.batch(False, **opts)['success'])
        self.assertEqual(self.sql("SELECT fetched_at, raw_jp_text, raw_en_text FROM limitless_decks WHERE deck_id='30'"), old)
        self.assertEqual(self.sql('SELECT DISTINCT generation FROM limitless_deck_cards'), [{'generation': 1}])
        self.src.overrides.clear()
        self.assertTrue(self.batch(regions=['global'])['success'])
        self.assertEqual(self.sql('SELECT DISTINCT generation FROM limitless_deck_cards'), [{'generation': 2}])

    def test_fence_cannot_publish_or_move_history(self):
        original = self.src.get_text

        def cancel(url, params=None):
            if params and params.get('lang') == 'en':
                jobs.coordinator().cancel(jobs.current().run_id)
            return original(url, params)

        with patch.object(self.src, 'get_text', side_effect=cancel):
            self.assertEqual(self.batch(regions=['global'])['status'], 'cancelled')
        self.assertFalse(self.sql('SELECT * FROM limitless_deck_cards'))
        self.assertFalse(self.sql('SELECT * FROM update_cursors'))
        self.assertTrue(self.batch(regions=['global'])['success'])
        self.assertEqual(self.src.details, ['3', '3'])
