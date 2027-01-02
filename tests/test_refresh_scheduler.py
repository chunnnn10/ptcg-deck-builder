"""Exercise the real scheduler/claim/lease path with offline feeds only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import sqlite3
import threading
import unittest
from unittest.mock import Mock, patch

if __package__:
    from . import test_phase4_1_jobs_and_locks as fixture
else:
    import test_phase4_1_jobs_and_locks as fixture

NOW = datetime(2027, 1, 1, 21, 0, tzinfo=timezone.utc)  # Jan 2 in Hong Kong
DAY = '2027-01-02'
FEEDS = {'_shop': ('jp_decks.daily', 'decks:shop'), '_limitless': ('limitless', 'decks:limitless'),
         '_shop_history': ('jp_decks.history', 'decks:shop'), '_ll_history': ('limitless.history', 'decks:limitless')}


def setUpModule():
    fixture.setUpModule()
    global scheduler, jobs, config, database
    scheduler, jobs, config, database = fixture.scheduler, fixture.jobs, fixture.config, fixture.database


class Feeds:
    def prepare(self):
        self.enterContext(patch.object(jobs, '_default', self.coord))
        self.enterContext(patch.object(jobs, 'shutdown', threading.Event()))
        self.enterContext(patch.multiple(config, ENABLE_CARD_DB_AUTO_UPDATE=True, ENABLE_JP_DECK_AUTO_UPDATE=True,
            ENABLE_JP_DECK_GAP_FILL=True, JP_DECK_AUTHORIZED_PAGINATION=False, ENABLE_LIMITLESS_AUTO_UPDATE=True,
            ENABLE_LIMITLESS_HISTORY=True, DECK_HISTORY_INTERVAL_MINUTES=60,
            AUTO_UPDATE_TIMEZONE='Asia/Hong_Kong', AUTO_UPDATE_SCHEDULE_HOUR=4, AUTO_UPDATE_SCHEDULE_MINUTE=0))
        self.seen = []
        self.failures = set()
        for key, (pipeline, scope) in FEEDS.items():
            def submit(*, pipeline=pipeline, scope=scope, **claim):
                self.assertEqual((claim.pop('background'), claim['trigger_source']), (True, 'scheduled'))
                def stage():
                    self.seen.append((pipeline, claim['slot_key']))
                    return jobs.result(inserted=1, failed=int(pipeline in self.failures), message='fixture')
                return jobs.run(pipeline, scope, stage, **claim)
            self.enterContext(patch.object(scheduler, key, submit))

    def run_ticks(self, n=5, now=NOW):
        for _ in range(n):
            scheduler.tick(now)


class Scheduling(Feeds, unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(sqlite3.connect(':memory:', check_same_thread=False)))
        jobs.sqlite_schema(self.db)
        self.coord = jobs.Coordinator(self.db)
        self.prepare()

    def test_official_failure_partial_and_exhaustion_are_not_prerequisites(self):
        for partial in (0, 1):
            with self.subTest(partial=partial):
                now = NOW + timedelta(days=partial)
                day = '2027-01-0' + str(2 + partial)
                for _ in range(3):
                    stats = jobs.run('card_db', 'cards:all', lambda: jobs.result(inserted=partial, failed=1),
                                     slot_key=day, retry=True)
                    self.assertEqual(stats['status'], 'partial' if partial else 'failed')
                    self.run_ticks(2, now)
                    self.db.execute("UPDATE update_job_runs SET retry_at='2000-01-01' WHERE retry_at IS NOT NULL")
                    self.db.commit()
                self.assertEqual([p for p, _ in self.seen], [p for p, _ in FEEDS.values()])
                self.seen.clear()

    def test_long_running_official_job_only_waits_for_queued_handoff(self):
        token = self.coord.claim('card_db', 'cards:all', slot_key=DAY)
        self.assertEqual(scheduler.tick(NOW)['decks'], 'blocked')
        self.coord.start(token)
        self.run_ticks()
        self.assertEqual(len(self.seen), 4)
        self.coord.finish(token, jobs.result())

    def test_preclaim_exception_persisted_once_and_siblings_run(self):
        with patch.object(scheduler, '_cards', side_effect=ImportError('no crawler')) as bad, \
             patch.object(scheduler, '_shop', side_effect=ValueError('bad worker value')) as other, \
             self.assertLogs(scheduler.log, 'ERROR'):
            self.run_ticks()
        self.assertEqual((bad.call_count, other.call_count), (1, 1))
        self.assertEqual(self.seen[0], ('limitless', DAY))
        for pipeline, scope in (('card_db', 'cards:all'), FEEDS['_shop']):
            row = self.coord.slot(pipeline, scope, DAY)
            self.assertEqual(row['status'], 'failed')
            self.assertTrue(row['retry_at'])
            self.assertNotIn('worker value', row['error_message'])

    def test_restart_downtime_window_fairness_and_daily_priority(self):
        config.ENABLE_CARD_DB_AUTO_UPDATE = False
        self.run_ticks(3)
        self.assertEqual([p for p, _ in self.seen], ['jp_decks.daily', 'limitless', 'jp_decks.history'])
        for delta, expected in ((3, 'limitless.history'), (4, 'jp_decks.history'), (5, 'limitless.history')):
            with patch.object(jobs, '_default', jobs.Coordinator(self.db)):
                scheduler.tick(NOW + timedelta(hours=delta))
            self.assertEqual(self.seen[-1][0], expected)
        self.run_ticks(8, NOW + timedelta(days=15))
        self.assertEqual(len(self.seen), 10)
        self.assertEqual(set(self.seen[-4:-2]), {('jp_decks.daily', '2027-01-17'), ('limitless', '2027-01-17')})
        self.assertEqual(len(set(self.seen)), len(self.seen))

    def test_partial_history_once_per_window_not_tight_retry(self):
        config.ENABLE_CARD_DB_AUTO_UPDATE = False
        self.failures = {'jp_decks.daily', 'limitless.history'}
        self.run_ticks()
        self.assertEqual(len(self.seen), 4)
        self.assertTrue(self.coord.slot(*FEEDS['_shop'], DAY)['retry_at'])
        self.assertIsNone(self.coord.slot(*FEEDS['_ll_history'], scheduler.history_slot(NOW))['retry_at'])
        self.db.execute("UPDATE update_job_runs SET retry_at='2000-01-01' WHERE retry_at IS NOT NULL")
        self.db.commit()
        self.run_ticks(3)
        self.assertEqual(len(self.seen), 5)
        self.assertEqual(self.seen[-1], ('jp_decks.daily', DAY))
        self.run_ticks(4, NOW + timedelta(hours=1))
        self.assertEqual(len(self.seen), 7)

    def test_shared_lock_disable_flags_and_no_side_door(self):
        config.ENABLE_CARD_DB_AUTO_UPDATE = config.ENABLE_JP_DECK_AUTO_UPDATE = False
        config.ENABLE_LIMITLESS_HISTORY = False
        manual = self.coord.claim('manual', 'decks:shop')
        self.assertEqual(scheduler.tick(NOW)['decks'], 'busy')
        self.assertFalse(self.seen)
        self.coord.finish(manual, jobs.result())
        self.run_ticks()
        self.assertEqual(self.seen, [('limitless', DAY)])
        config.ENABLE_LIMITLESS_AUTO_UPDATE = False
        config.ENABLE_LIMITLESS_HISTORY = True
        self.run_ticks(now=NOW + timedelta(days=1))
        self.assertEqual(len(self.seen), 1)

    def test_history_window_is_utc_and_bounded(self):
        self.assertEqual(scheduler.history_slot(NOW), 'history:2027-01-01T21:00Z')
        self.assertEqual(scheduler.history_slot(NOW + timedelta(minutes=59)), scheduler.history_slot(NOW))
        self.assertNotEqual(scheduler.history_slot(NOW + timedelta(minutes=60)), scheduler.history_slot(NOW))
        with self.assertRaises(ValueError):
            scheduler.history_slot(NOW.replace(tzinfo=None))

    def test_shop_restricted_url_blocked_before_network(self):
        import requests
        session = Mock()
        for query in ('?page=2', '?path=DJ&mode=JP&page=1', '?search=card'):
            with self.assertRaises(requests.RequestException):
                fixture.http.request('https://ptcgtw.shop/DJ'+query, session=session)
        for params in ({'page': 2}, [('page', '1')], 'lang=jp&search=', 'p%61ge=2', b'Search=test'):
            with self.subTest(params=params), self.assertRaises(requests.RequestException):
                fixture.http.request('https://ptcgtw.shop/DE', params=params, session=session)
        with requests.Session() as real_session:
            real_session.params.update({'page': 2})
            with self.assertRaises(requests.RequestException):
                fixture.http.request('https://ptcgtw.shop/DJ', session=real_session)
        session.get.assert_not_called()


class PostgresDispatch(Feeds, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = cls.enterClassContext(fixture.pg16_cluster())
        cls.enterClassContext(patch.object(config, 'DATABASE_URL', cls.dsn))
        import init_db
        init_db.main()

    def setUp(self):
        self.coord = jobs.Coordinator()
        self.prepare()
        with self.coord.transaction() as conn:
            conn.cursor().execute('TRUNCATE update_resource_leases,update_job_runs,update_job_attempts,auto_update_runs,update_cursors')

    def test_fresh_start_worker_races_and_restart(self):
        config.ENABLE_CARD_DB_AUTO_UPDATE = False
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(scheduler.tick, [NOW] * 8))
        self.run_ticks()
        with patch.object(jobs, '_default', jobs.Coordinator()):
            self.run_ticks(2)
        self.assertEqual(len(self.seen), 4)
        self.assertEqual({p for p, _ in self.seen}, {p for p, _ in FEEDS.values()})
        self.assertEqual({p for p,_ in self.seen[:2]}, {'jp_decks.daily', 'limitless'})
        with self.coord.transaction(read_only=True) as conn:
            cur = conn.cursor()
            cur.execute('SELECT * FROM auto_update_runs')
            self.assertEqual(len(cur.fetchall()), 4)

    def test_release_admin_overview_distinguishes_empty_and_verified_batches(self):
        from services.update_overview import overview

        def scheduled():
            return {job['pipeline']: job for job in overview()['jobs']}

        initial = scheduled()
        for pipeline, scope, count in [('limitless', 'decks:limitless', 0), ('card_db', 'cards:all', 1)]:
            with self.subTest(pipeline=pipeline):
                result = jobs.run(pipeline, scope, lambda: jobs.result(unchanged=count),
                                  trigger_source='scheduled', slot_key=initial[pipeline]['due'])
                job = scheduled()[pipeline]
                self.assertEqual(job['status'], 'no_change')
                self.assertEqual(job['run_id'], result['run_id'])
                self.assertEqual(job['planned_count'], count)
                self.assertTrue(job['last_success'])  # task timestamp, not a count of verified items

        lease = self.coord.claim('jp_decks.daily', 'decks:shop', trigger_source='scheduled',
                                 slot_key=initial['jp_decks.daily']['due'])
        try:
            job = scheduled()['jp_decks.daily']
            self.assertEqual(job['run_id'], lease.run_id)
            self.assertIsNone(job['planned_count'])  # not yet known, not an empty batch
        finally:
            self.coord.finish(lease, jobs.result(unchanged=1))

    def test_overview_persisted_status_separate_from_event_dates(self):
        from services.update_overview import overview
        self.assertEqual(len(overview()['jobs']), 5)
        with self.coord.transaction() as conn:
            conn.cursor().execute("""INSERT INTO imported_decks(deck_code,source,deck_date) VALUES
                ('a','jp','2021-12-31'),('b','en','2021-12-03'),('c','jp','9999-12-31'),
                ('d','jp','2022-02-30'),('e','en','名次 2');
                INSERT INTO limitless_tournaments(tournament_id,source_region,date) VALUES ('1','jp','2021-12-30');
                INSERT INTO update_cursors VALUES ('shop:history:DJ',7), ('limitless.history:jp', 3), ('other',123);""")
        self.failures.add('jp_decks.daily')
        with patch.object(scheduler,'_cards', side_effect=ImportError('test')), self.assertLogs(scheduler.log,'ERROR'):
            for _ in range(6):
                scheduler.tick()
        report = overview()
        self.assertEqual(report['dates'], dict(shop_jp='2021-12-31',shop_en='2021-12-03',limitless_jp='2021-12-30'))
        self.assertEqual(len(report['cursors']), 2)
        self.assertFalse(report['paged_shop'])
        runs = {job['pipeline']: job for job in report['jobs']}
        self.assertEqual(runs['jp_decks.daily']['status'], 'partial')
        self.assertIsNone(runs['jp_decks.daily']['last_success'])
        self.assertTrue(runs['jp_decks.daily']['retry_at'])
        self.assertEqual(runs['card_db']['status'], 'failed')
        self.assertEqual(runs['limitless']['status'], 'succeeded')
        self.assertTrue(runs['limitless']['last_success'])
