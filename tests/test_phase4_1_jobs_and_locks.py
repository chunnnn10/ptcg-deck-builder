"""Wave 4.1: no live upstream and never use a developer/production database.

The Postgres class discovers a local v16 installation on PATH or in the Debian
location. Its temporary, Unix-socket-only cluster is stopped even on test failure.
"""
import importlib.util
import json
import os
import queue
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / 'backend'
UTC = timezone.utc


def setUpModule():
    global config, database, jobs, http, scheduler, daily, shop, ll, resolver, bundle
    unittest.enterModuleContext(patch.object(sys, 'path', [str(BACKEND), *sys.path]))
    unittest.enterModuleContext(patch.dict(os.environ, DATABASE_URL='', FLASK_DEBUG='true',
        SECRET_KEY='test_ONLY_0123456789_ABCDEFGHIJKLMNOPQRSTUVWXYZ',
        SECURITY_PASSWORD_SALT='test_ONLY_0123456789_ABCDEFGHIJKLMNOPQRSTUVWXYZ'))
    stubs = {}
    if not importlib.util.find_spec('dotenv'):
        stubs['dotenv'] = SimpleNamespace(load_dotenv=Mock())
    if not importlib.util.find_spec('bs4'):
        stubs['bs4'] = SimpleNamespace(BeautifulSoup=Mock(), Tag=object)
    if not importlib.util.find_spec('psycopg2'):
        stubs['psycopg2.extras'] = SimpleNamespace()
        stubs['psycopg2'] = SimpleNamespace(extras=stubs['psycopg2.extras'])
    unittest.enterModuleContext(patch.dict(sys.modules, stubs))
    # Phase 1/2 sandbox modules patch sys.modules, but an imported parent package
    # can still point at an earlier fake client/coordinator. Use one fresh tree.
    for module in list(sys.modules):
        if module.split('.')[0] in ('services', 'database', 'routes', 'config', 'app', 'init_db', 'ai_settings'):
            sys.modules.pop(module)
    import config, database, migration_bundle as bundle
    from services import update_jobs as jobs, update_http as http, update_scheduler as scheduler
    from services import card_db_auto_update as daily
    from services.deck_importer import deck_updater as shop, card_resolver as resolver
    from services.limitless_decks import updater as ll
    unittest.enterModuleContext(patch.object(requests.Session, 'request', side_effect=AssertionError('live HTTP')))


class CoordinationTests(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(sqlite3.connect(':memory:', check_same_thread=False)))
        jobs.sqlite_schema(self.db)
        self.coord = jobs.Coordinator(self.db)
        self.enterContext(patch.object(jobs, '_default', self.coord))
        self.enterContext(patch.object(jobs, 'shutdown', threading.Event()))

    def assertReconciled(self, stats):
        self.assertEqual(stats['planned_count'], sum(stats[key] for key in jobs.COUNTERS))
        self.assertEqual(stats['success'], stats['status'] in jobs.SUCCESS)
        self.assertFalse(stats['running'])

    def test_bundle_and_sync_use_all_versions_not_filename_lists(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            for version in reversed(range(1, 12)):
                (path / f'{version:03d}_example.sql').write_text('BEGIN; SELECT 1; COMMIT;')
            ordered = bundle.migrations(path)
            self.assertEqual(list(ordered), sorted(ordered))
            self.assertEqual(len(ordered), 11)
            (path / '011_example.sql').unlink()
            with self.assertRaisesRegex(RuntimeError, 'Incomplete'):
                bundle.migrations(path)
            (path / '011_example.sql').write_text('BEGIN; SELECT 1; COMMIT;')
            (path / '012_example.sql').write_text('BEGIN; SELECT 1; COMMIT;')
            (path / '006_example.sql').unlink()
            with self.assertRaisesRegex(RuntimeError, '006'):
                bundle.migrations(path)
        # The actual deployer now pulls the complete git tree, verifies the
        # container and only then records a successful deployment.
        pull = (ROOT / 'deploy/auto-deploy.sh').read_text()
        self.assertIn('git fetch', pull)
        self.assertIn('/api/ready', pull)
        self.assertLess(pull.index('pg_dump'), pull.index('git reset --hard'))
        self.assertLess(pull.index('docker compose'), pull.index('curl --max-time'))
        self.assertLess(pull.index('curl --max-time'), pull.index('mv -f "$DEPLOYED_FILE.tmp.$$" "$DEPLOYED_FILE"'))
        for file in ('deploy/sync-code-to-vps.ps1',):
            script = (ROOT / file).read_text().replace("'", "")
            self.assertLess(script.index('/backend/migrations/*.sql'), script.index("--exclude=*.sql"))
            self.assertIn('/api/ready', script)
        for file in ('Dockerfile', 'Dockerfile.prod'):
            docker = (ROOT / file).read_text()
            self.assertIn('migration_bundle.py', docker)
            self.assertIn('backend/start.sh', docker)
        self.assertIn('!backend/migrations/*.sql', (ROOT / '.dockerignore').read_text())

    @unittest.skipUnless(shutil.which('rsync'), 'needs local rsync')
    def test_real_sync_filters_ship_backend_and_exclude_unrelated_sql(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'src'
            shutil.copytree(BACKEND, src / 'backend', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            html = Path('參考資料/HK/擴充包彈窗完整HTML路徑.html')
            (src / html).parent.mkdir(parents=True)
            shutil.copy(ROOT / html, src / html)
            (src / 'backup.sql').write_text('must not ship')
            for index, file in enumerate(('deploy/sync-code-to-vps.ps1',)):
                dest = Path(tmp) / str(index)
                filters = re.findall(r'--(?:include|exclude)=\S+', (ROOT / file).read_text().replace("'", ""))
                subprocess.run(['rsync', '-a', '--checksum', *filters, str(src) + '/', str(dest) + '/'],
                               check=True, timeout=30)
                self.assertFalse((dest / 'backup.sql').exists())
                self.assertTrue((dest / html).is_file())
                self.assertEqual(bundle.migrations(dest / 'backend/migrations'), bundle.migrations())
                for module in (src / 'backend').rglob('*.py'):
                    self.assertTrue((dest / module.relative_to(src)).is_file(), module)
                self.assertTrue((dest / 'backend/start.sh').is_file())

    def test_sqlite_actor_scope_idempotency_and_projection(self):
        opts = dict(actor='admin', idempotency_key='same', params={'x': 1})
        result = jobs.run('shop', 'decks:shop', lambda: jobs.result(updated=2, mode='daily'), **opts)
        with self.assertRaisesRegex(jobs.Conflict, 'Duplicate') as duplicate:
            self.coord.claim('shop', 'decks:shop', **opts)
        self.assertEqual(duplicate.exception.holder['run_id'], result['run_id'])
        with self.assertRaisesRegex(jobs.Conflict, 'different'):
            self.coord.claim('shop', 'decks:shop', **dict(opts, params={'x': 2}))
        result['mode'] = 'another'
        self.assertEqual(json.loads(self.coord.get(result['run_id'])['summary_json'])['mode'], 'daily')
        projected = self.db.execute('SELECT stats_json FROM auto_update_runs').fetchone()[0]
        self.assertEqual(projected, self.coord.get(result['run_id'])['summary_json'])

    def test_conflicts_in_both_directions_and_cancellation(self):
        child = self.coord.claim('jp', 'cards:jp')
        for scope in ('cards:tw', 'cards:all', 'admin:clear', 'admin:reset'):
            with self.assertRaises(jobs.Conflict):
                self.coord.claim('other', scope)
        self.coord.cancel(child.run_id)
        self.assertEqual(self.coord.finish(child, jobs.result(updated=1))['status'], 'cancelled')
        parent = self.coord.claim('repair', 'decks:all')
        with self.assertRaises(jobs.Conflict):
            self.coord.claim('ll', 'decks:limitless')
        self.coord.finish(parent, jobs.result())
        self.assertFalse(self.coord.active('admin:clear'))

    def test_progress_does_not_inherit_stale_counters_or_unconfirmed_output(self):
        stale = {'running': False, 'decks_found': 101, 'mode': 'full', 'logs': ['old']}
        pipeline = 'jp_decks.daily'
        lease = self.coord.claim(pipeline, 'decks:shop')
        queued = jobs.progress(stale, pipeline)
        self.assertEqual((queued['running'], queued['mode'], queued['decks_found']), (True, 'daily', 0))
        with self.assertLogs(jobs.log, 'ERROR'):
            stats = jobs.execute(lease, lambda: dict(jobs.result(updated=1), planned_count=7))
        self.assertEqual(stats['status'], 'failed')
        self.assertFalse(self.coord.active('decks:all'))
        final = jobs.progress(stale, pipeline)
        self.assertEqual((final['running'], final['logs'], final['decks_found']), (False, [], 0))
        self.assertEqual(final['run_id'], stats['run_id'])
        self.assertReconciled(final)

    def test_gap_cursors_advance_only_with_successful_terminal_transaction(self):
        for page, failed, updated in [(3, 0, 1), (6, 1, 0), (9, 1, 1)]:
            stats = jobs.run('jp_decks.gap_fill', 'decks:shop',
                             lambda: jobs.result(updated=updated, failed=failed, cursors={'DJ': page}))
            self.assertReconciled(stats)
            self.assertEqual(self.db.execute('SELECT next_page FROM update_cursors').fetchall(), [(3,)])

    def test_stale_epoch_cannot_commit_in_sqlite(self):
        old = self.coord.claim('sync', 'cards:tw')
        self.coord.start(old)
        self.db.execute("UPDATE update_resource_leases SET lease_until='2001-01-01'")
        self.db.commit()
        new = self.coord.claim('sync', old.scope)
        self.assertGreater(new.epoch, old.epoch)
        self.assertEqual(self.coord.get(old.run_id)['status'], 'failed')
        self.db.execute("INSERT INTO update_cursors VALUES ('example',3)")
        with self.assertRaises(jobs.Fenced):
            old.commit(self.db)
        self.assertFalse(self.db.execute('SELECT * FROM update_cursors').fetchall())
        self.coord.finish(new, jobs.result())

    def test_scheduled_retry_limit_jitter_and_attempt_history(self):
        opts = dict(slot_key='2026-03-08', trigger_source='scheduled', retry=True)
        for attempt in range(1, jobs.MAX_ATTEMPTS + 1):
            result = jobs.run('retry', 'cards:all', lambda: jobs.result(failed=1), **opts)
            row = self.coord.get(result['run_id'])
            self.assertEqual(row['attempt'], attempt)
            with self.assertRaises(jobs.Conflict):
                self.coord.claim('retry', 'cards:all', **opts)
            if attempt < jobs.MAX_ATTEMPTS:
                dt = datetime.fromisoformat(row['retry_at']) - datetime.fromisoformat(row['finished_at'])
                base = 30 * 2 ** (attempt - 1)
                self.assertTrue(base <= dt.total_seconds() <= base + 15)
                self.db.execute("UPDATE update_job_runs SET retry_at='2001-01-01'")
                self.db.commit()
            else:
                self.assertIsNone(row['retry_at'])
        for table, count in [('update_job_runs', 1), ('auto_update_runs', 3), ('update_job_attempts', 3)]:
            self.assertEqual(self.db.execute('SELECT count(*) FROM ' + table).fetchone()[0], count)

    def test_dst_gap_fold_catchup_and_midnight(self):
        ny = ZoneInfo('America/New_York')
        self.assertEqual(scheduler.slot_time(date(2026, 3, 8), ny, 2, 30), datetime(2026, 3, 8, 7, tzinfo=UTC))
        for hour in (5, 6):
            self.assertEqual(scheduler.latest_slot(datetime(2026, 11, 1, hour, 40, tzinfo=UTC), ny, 1, 30),
                             '2026-11-01')
        hk = ZoneInfo('Asia/Hong_Kong')
        self.assertEqual(scheduler.latest_slot(datetime(2026, 1, 1, 19, 59, tzinfo=UTC), hk, 4, 0), '2026-01-01')
        self.assertEqual(scheduler.latest_slot(datetime(2026, 1, 1, 20, tzinfo=UTC), hk, 4, 0), '2026-01-02')

    def test_restart_no_duplicate_and_no_limitless_via_shop(self):
        now = datetime(2026, 6, 20, 6, tzinfo=UTC)
        with patch.multiple(config, ENABLE_JP_DECK_AUTO_UPDATE=True, ENABLE_JP_DECK_GAP_FILL=False,
                            ENABLE_LIMITLESS_AUTO_UPDATE=False, ENABLE_CARD_DB_AUTO_UPDATE=True), \
             patch.object(shop, 'run_daily_update') as decks, patch.object(ll, 'start_update') as limitless:
            previous = self.coord.claim('card_db', 'cards:all', slot_key='2026-06-20')
            self.assertEqual(scheduler.tick(now)['decks'], 'blocked')
            decks.assert_not_called()
            self.coord.finish(previous, jobs.result())
            scheduler.tick(now)
            decks.assert_called_once()
            self.assertEqual(decks.call_args.kwargs['slot_key'], '2026-06-20')
            jobs.run('jp_decks.daily', 'decks:shop', lambda: jobs.result(), slot_key='2026-06-20')
            with patch.object(jobs, '_default', jobs.Coordinator(self.db)):
                scheduler.tick(now)
            decks.assert_called_once()
            limitless.assert_not_called()

    def test_parent_waits_for_tw_failure_and_skips_jp(self):
        entered, release = threading.Event(), threading.Event()
        def stage(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(3))
            return jobs.result(failed=1)
        with patch.object(daily, 'sync_expansion_meta', return_value=(2, 2)), \
             patch.object(daily, 'detect_new_tw_expansion_codes', return_value=['X']), \
             patch.object(daily.jp_crawler, 'detect_new_jp_expansion_codes', return_value=['123']), \
             patch.object(daily.crawler, 'run_update_process', side_effect=stage), \
             patch.object(daily.jp_crawler, 'crawl_by_expansions') as jp, ThreadPoolExecutor(1) as pool:
            future = pool.submit(daily.run_daily_sync)
            try:
                self.assertTrue(entered.wait(2))
                self.assertFalse(future.done())
                self.assertEqual(self.coord.active('cards:jp')['status'], 'running')
                self.assertFalse(self.db.execute('SELECT 1 FROM auto_update_runs').fetchall())
            finally:
                release.set()
            stats = future.result(timeout=3)
            self.assertEqual(stats['status'], 'failed')
            self.assertEqual(stats['pending_count'], 1)
            self.assertReconciled(stats)
            jp.assert_not_called()

    def test_detection_errors_are_not_no_new_sets(self):
        with patch.object(daily, 'sync_expansion_meta', side_effect=OSError('unavailable')), \
             self.assertLogs(jobs.log, 'ERROR'):
            stats = daily.run_daily_sync()
        self.assertEqual(stats['status'], 'failed')
        self.assertNotEqual(stats.get('skip_reason'), 'no_new_sets')
        with patch.object(daily.crawler, 'fetch_expansion_meta', return_value={}), \
             patch.object(daily.jp_crawler, 'fetch_jp_expansion_meta', return_value=[{}]), \
             self.assertLogs(jobs.log, 'ERROR'):
            self.assertFalse(daily.run_daily_sync()['success'])

    def test_invalid_params_rejected_before_claim(self):
        for options in ({'stale_hours': 'none'}, {'regions': []}, {'max_decks': -1},
                        {'max_index_pages_per_region': 0}, {'mode': 'bad\x00mode'}):
            with self.assertRaises(ValueError):
                ll.start_update(options)
        self.assertEqual(ll.validated_options({'stale_hours': 0})['stale_hours'], 0)
        for workers in (0, 1000000, True, 1.5, 'bad'):
            with self.assertRaises(ValueError):
                shop.run_gap_fill_update(workers)
        self.assertFalse(self.db.execute('SELECT 1 FROM update_job_runs').fetchall())
        self.assertFalse(self.coord.active('admin:clear'))

    def test_thread_start_failure_does_not_leave_queued(self):
        with patch.object(threading.Thread, 'start', side_effect=RuntimeError('out of threads')):
            with self.assertRaises(RuntimeError):
                jobs.run('start', 'cards:all', lambda: jobs.result(), background=True)
        self.assertFalse(self.coord.active('cards:jp'))
        self.assertEqual(self.db.execute('SELECT status FROM update_job_runs').fetchone()[0], 'failed')

    def test_queue_error_no_hang_and_bounded_tail(self):
        tasks = queue.Queue(maxsize=1)
        tasks.put(1)
        with self.assertRaisesRegex(RuntimeError, 'dead'):
            jobs.drain(tasks, Mock(side_effect=RuntimeError('dead')), 1, timeout=.5)
        wait = threading.Event()
        try:
            with self.assertRaises(TimeoutError):
                jobs.drain(queue.Queue(), lambda *_: wait.wait(2), 1, timeout=.03)
        finally:
            wait.set()
        with patch.object(daily.crawler, 'parse_detail_page', side_effect=ValueError('bad')):
            q = queue.Queue(maxsize=1)
            q.put({'id': '123'})
            self.assertEqual(jobs.drain(q, daily.crawler.worker_robot, 1), [['failed']])
            self.assertEqual(q.unfinished_tasks, 0)

    def test_jp_last_commit_failure_stays_in_parent_result(self):
        entered, release = threading.Event(), threading.Event()
        def save(*args, **kwargs):
            entered.set()
            release.wait(3)
            return False
        jp = daily.jp_crawler
        with patch.object(jp, 'parse_detail_page', return_value=object()), \
             patch.object(jp, 'save_card_to_db', side_effect=save), ThreadPoolExecutor(1) as pool:
            future = pool.submit(jp.crawl_card_range, 20, 20, 1)
            try:
                self.assertTrue(entered.wait(1))
                self.assertFalse(future.done())
                self.assertTrue(jp.JP_UPDATE_STATE['running'])
            finally:
                release.set()
            self.assertFalse(future.result(timeout=2)['success'])
            self.assertFalse(jp.JP_UPDATE_STATE['running'])

    def test_limitless_empty_total_failure_and_unaccounted_decks(self):
        with patch.object(ll, '_fetch_indexes', return_value=[]):
            self.assertEqual(ll.start_update(background=False)['status'], 'failed')
        with patch.object(ll, '_fetch_indexes', return_value=[{'tournament_id': 'a'}]), \
             patch.object(database, 'get_db_connection', return_value=Mock()), \
             patch.object(ll, 'log_event'), patch.object(ll, 'upsert_tournament'), \
             patch.object(ll, 'update_tournament', side_effect=[RuntimeError('down'),
                  dict(decks=2, fetched=0, failed=2, skipped=0), dict(decks=3, fetched=1, skipped=1, failed=0)]):
            for status in ('failed', 'failed', 'partial'):
                stats = ll.start_update(background=False)
                self.assertReconciled(stats)
                self.assertEqual(stats['status'], status)
            self.assertEqual(stats['pending_count'], 1)
        self.assertFalse(self.db.execute('SELECT 1 FROM auto_update_runs WHERE success').fetchall())
        self.assertFalse(ll.update_state.running)

    def test_limitless_repeated_and_empty_second_page_are_not_a_success(self):
        page = [{'tournament_id': 'jp-1'}]
        with patch.object(ll, '_INDEX_PAGE_SIZE', 1):
            for other in (page, []):
                parse = Mock(side_effect=[page, other])
                with self.assertRaisesRegex(RuntimeError, 'page 2'):
                    ll._fetch_index_pages(Mock(), '/tournaments/jp', parse, max_pages=2)

    def test_shop_duplicate_list_code_is_one_key_and_one_detail(self):
        def fake(path, page, codes, *, state):
            codes.append('same')
            return 1, int(page == 1), 0
        with patch.object(shop, 'crawl_list_page', fake), patch.object(database, 'get_db_connection', return_value=Mock()), \
             patch.object(shop, '_collect_detail_codes', return_value=[]):
            stats = shop._execute([('DJ', 1), ('DJ', 2)], 2, shop.UpdateState())
        self.assertReconciled(stats)
        self.assertEqual((stats['planned_count'], stats['committed_inserted'], stats['verified_unchanged']), (2, 1, 1))

    def test_shop_all_pages_empty_detail_failure_and_immutable_mode(self):
        with patch.object(shop, '_fetch_with_retry', return_value=SimpleNamespace(text='')), \
             patch.object(shop, 'parse_deck_articles', return_value=[]):
            first = shop.run_daily_update(background=False)
        with patch.object(shop, '_backfill_codes', return_value=['A', 'B']), \
             patch.object(shop, 'process_deck_detail', return_value='failed'):
            second = shop.run_detail_backfill(background=False)
        for stats in (first, second):
            self.assertReconciled(stats)
            self.assertEqual(stats['status'], 'failed')
        self.assertEqual(second['failed_count'], 2)
        self.assertEqual(json.loads(self.coord.get(first['run_id'])['summary_json'])['mode'], 'daily')
        self.assertEqual(second['mode'], 'detail_backfill')

    def test_http_retry_after_transient_deadline_and_permanent_response(self):
        session = Mock()
        session.get.side_effect = [Mock(status_code=429, headers={'Retry-After': '2'}),
                                   Mock(status_code=503, headers={}), Mock(status_code=200)]
        with patch.object(http.time, 'sleep') as sleep:
            self.assertEqual(http.request('https://one.invalid/a', session=session).status_code, 200)
            self.assertIn(2, [c.args[0] for c in sleep.call_args_list])
            session.get.side_effect = requests.Timeout('no data')
            with self.assertRaises(requests.Timeout):
                http.request('https://two.invalid', session=session)
            self.assertEqual(session.get.call_count, 6)
            session.get.side_effect = [Mock(status_code=429, headers={'Retry-After': '100'})]
            with self.assertRaises(requests.Timeout):
                http.request('https://three.invalid', session=session, budget=3)
            session.get.side_effect = [Mock(status_code=404)]
            self.assertEqual(http.request('https://four.invalid', session=session).status_code, 404)
            self.assertEqual(session.get.call_count, 8)

    def test_cancellation_shutdown_and_no_new_claims(self):
        started, release = threading.Event(), threading.Event()
        def pause():
            started.set()
            release.wait(3)
            return jobs.result(updated=1)
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(jobs.run, 'paused', 'decks:shop', pause)
            try:
                self.assertTrue(started.wait(1))
                jobs.stop()
                with self.assertRaises(jobs.Fenced):
                    self.coord.claim('next', 'cards:tw')
            finally:
                release.set()
            self.assertEqual(future.result(timeout=2)['status'], 'cancelled')
        self.assertFalse(self.coord.active('admin:clear'))


def pg16_bin():
    for binary in (shutil.which('postgres'), '/usr/lib/postgresql/16/bin/postgres'):
        if binary and Path(binary).exists() and ' 16.' in subprocess.check_output([binary, '--version'], text=True):
            return Path(binary).parent
    return None


@contextmanager
def pg16_cluster():
    binaries = pg16_bin()
    if not binaries or os.geteuid() == 0 or not hasattr(sys.modules['psycopg2'], 'connect'):
        raise unittest.SkipTest('needs a local PostgreSQL 16, psycopg2 and non-root execution')
    with tempfile.TemporaryDirectory(prefix='wave41-') as tmp:
        data = Path(tmp) / 'data'
        ctl = [binaries / 'pg_ctl', '-D', data, '-w']
        subprocess.run([binaries / 'initdb', '-D', data, '-A', 'trust', '--no-locale', '-E', 'UTF8'],
                       check=True, stdout=subprocess.DEVNULL)
        subprocess.run(ctl + ['-o', f"-k {tmp} -c listen_addresses='' -c jit=off", '-l', tmp + '/server.log', 'start'],
                       check=True, stdout=subprocess.DEVNULL)
        try:
            yield f'host={tmp} dbname=postgres'
        finally:
            subprocess.run(ctl + ['-m', 'immediate', 'stop'], check=True, stdout=subprocess.DEVNULL)


class PostgreSQL16Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global routes, app, init_db
        cls.dsn = cls.enterClassContext(pg16_cluster())
        cls.enterClassContext(patch.object(config, 'DATABASE_URL', cls.dsn))
        cls.enterClassContext(patch.dict(os.environ, PTCG_SCHEMA_MIGRATED='1', WERKZEUG_RUN_MAIN='false'))
        import init_db
        init_db.main()
        import routes, app
        cls.enterClassContext(patch.object(routes, 'current_user',
                              SimpleNamespace(is_admin=True, is_authenticated=True, id='tester')))
        with closing(database.get_db_connection()) as conn:
            if not 160000 <= conn.server_version < 170000:
                raise AssertionError('not PostgreSQL 16')
            print('Temporary PostgreSQL', conn.server_version, flush=True)

    def setUp(self):
        self.coord = jobs.Coordinator()
        self.enterContext(patch.object(jobs, '_default', self.coord))
        self.sql('TRUNCATE update_resource_leases,update_job_runs,update_job_attempts,auto_update_runs,update_cursors')

    def sql(self, sql, args=None):
        with closing(database.get_db_connection()) as conn:
            cur = conn.cursor()
            cur.execute(sql, args)
            rows = cur.fetchall() if cur.description else []
            conn.commit()
            return rows

    def api(self, fn, path='/', body=None, headers=None, method='POST'):
        with app.app.test_request_context(path, method=method, json=body, headers=headers):
            response = app.app.make_response(fn())
            return response.status_code, response.get_json()

    def wait_terminal(self, run_id):
        limit = time.monotonic() + 6
        while time.monotonic() < limit:
            row = self.coord.get(run_id)
            if row['status'] not in jobs.ACTIVE:
                return row
            time.sleep(.025)
        self.fail(f'stuck job {run_id}')

    def schema(self):
        return self.sql("""SELECT table_name, column_name, data_type, is_nullable, column_default
                       FROM information_schema.columns WHERE table_schema='public' ORDER BY 1,2"""), self.sql("""
            SELECT conrelid::regclass::text AS name, conname, pg_get_constraintdef(oid) AS definition
            FROM pg_constraint WHERE connamespace='public'::regnamespace ORDER BY 1,2"""), self.sql("""
            SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY 1""")

    @contextmanager
    def reject_business_ddl(self):
        self.sql("""CREATE FUNCTION no_ddl() RETURNS event_trigger LANGUAGE plpgsql AS $$
                       BEGIN RAISE EXCEPTION 'Business DDL'; END $$;
                    CREATE EVENT TRIGGER no_ddl ON ddl_command_start
                        WHEN TAG IN ('CREATE TABLE','ALTER TABLE','CREATE INDEX') EXECUTE FUNCTION no_ddl()""")
        try:
            yield
        finally:
            self.sql('DROP EVENT TRIGGER no_ddl; DROP FUNCTION no_ddl()')

    def test_clean_and_legacy_double_apply_same_columns_constraints_indexes(self):
        clean = self.schema()
        database.init_db()
        self.assertEqual(self.schema(), clean)
        self.assertEqual([r['name'] for r in self.sql('SELECT name FROM schema_migrations ORDER BY name')],
                         list(bundle.migrations()))
        self.assertTrue(any(name.startswith('007_') for name in bundle.migrations()))
        with closing(database.get_db_connection()) as conn:
            conn.autocommit = True
            conn.cursor().execute('CREATE DATABASE legacy')
        with patch.object(config, 'DATABASE_URL', self.dsn.replace('dbname=postgres', 'dbname=legacy')):
            self.sql("""CREATE TABLE expansion_sets(set_code TEXT, set_name TEXT, last_updated timestamp);
                INSERT INTO expansion_sets VALUES ('X','old','2020-01-01'),('X','new','2021-01-01');
                CREATE TABLE jp_expansion_sets(set_code VARCHAR PRIMARY KEY, set_name VARCHAR);
                INSERT INTO jp_expansion_sets VALUES ('SV-P','demo');
                CREATE TABLE id_mapping(external_variant_id integer PRIMARY KEY, local_card_id varchar);
                CREATE TABLE imported_decks(id SERIAL PRIMARY KEY, deck_code varchar unique,name varchar,
                    imported_at timestamp DEFAULT CURRENT_TIMESTAMP,deck_date varchar,title varchar,image_url text,tags text);
                CREATE TABLE deck_cards(id serial primary key,deck_id int REFERENCES imported_decks(id),
                                        local_card_id varchar,quantity int);
                CREATE TABLE deck_search_index(deck_id int REFERENCES imported_decks(id) ON DELETE CASCADE,
                    card_name TEXT NOT NULL,count int DEFAULT 1)""")
            init_db.main()
            init_db.main()
            self.assertEqual(self.sql('SELECT set_name FROM expansion_sets'), [{'set_name': 'new'}])
            self.assertEqual(self.sql('SELECT pg_id,card_set_code FROM jp_expansion_sets'),
                             [{'pg_id': 'SV-P', 'card_set_code': 'SV-P'}])
            self.assertEqual(self.schema(), clean)

    def test_missing_migration_modified_bundle_and_dropped_column_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            for path in bundle.DIRECTORY.glob('*.sql'):
                if not path.name.startswith('006_'):
                    shutil.copy(path, target)
            with patch.object(bundle, 'DIRECTORY', target):
                with self.assertRaises(RuntimeError):
                    database.init_db()
                with self.assertLogs(app.app.logger, 'ERROR'):
                    self.assertEqual(app.app.test_client().get('/api/ready').status_code, 503)
                shutil.copy(next((BACKEND / 'migrations').glob('006_*.sql')), target)
                modified = next(target.glob('007_*.sql'))
                modified.write_text(modified.read_text().replace('COMMIT;', 'SELECT 2; COMMIT;'))
                with self.assertRaisesRegex(RuntimeError, 'Modified'):
                    database.init_db()
        self.sql('ALTER TABLE update_resource_leases RENAME COLUMN owner_id TO broken_owner')
        try:
            with self.assertLogs(app.app.logger, 'ERROR'):
                self.assertEqual(app.app.test_client().get('/api/ready').status_code, 503)
            with self.assertRaises(Exception) as failed:
                database.init_db()
            self.assertEqual(failed.exception.pgcode, '42703')
        finally:
            self.sql('ALTER TABLE update_resource_leases RENAME COLUMN broken_owner TO owner_id')
        self.assertEqual(app.app.test_client().get('/api/ready').status_code, 200)

    def test_failure_after_ddl_rolls_back_whole_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            for path in bundle.DIRECTORY.glob('*.sql'):
                shutil.copy(path, target)
            (target / f'{len(bundle.migrations())+1:03d}_invalid.sql').write_text(
                'BEGIN; CREATE TABLE should_not_exist(id INT); SELECT 1/0; COMMIT;')
            with patch.object(bundle, 'DIRECTORY', target), self.assertRaises(Exception) as raised:
                database.init_db()
            self.assertEqual(raised.exception.pgcode, '22012')
        self.assertIsNone(self.sql("SELECT to_regclass('should_not_exist') AS t")[0]['t'])
        database.verify_schema()

    def test_parallel_slot_claim_and_expired_owner_commit_fence(self):
        barrier = threading.Barrier(2)
        def claim():
            coord = jobs.Coordinator()
            barrier.wait(timeout=3)
            try:
                return coord.claim('daily', 'cards:all', slot_key='2026-03-08')
            except jobs.Conflict as exc:
                return exc
        with ThreadPoolExecutor(2) as pool:
            claims = [f.result(timeout=5) for f in [pool.submit(claim), pool.submit(claim)]]
        self.assertEqual(sum(isinstance(item, jobs.Conflict) for item in claims), 1)
        old = next(item for item in claims if isinstance(item, jobs.Lease))
        self.coord.start(old)
        self.coord.renew(old)
        self.sql("UPDATE update_resource_leases SET lease_until=clock_timestamp()-interval '1 second'")
        new = self.coord.claim('manual', 'cards:all')
        self.assertGreater(new.epoch, old.epoch)
        with closing(database.get_db_connection()) as conn:
            conn.cursor().execute("INSERT INTO update_cursors VALUES ('zombie',99)")
            with self.assertRaises(jobs.Fenced):
                old.commit(conn)
        self.assertFalse(self.sql("SELECT * FROM update_cursors WHERE source='zombie'"))
        self.assertEqual(self.coord.get(old.run_id)['status'], 'failed')
        self.coord.finish(new, jobs.result())

    def test_two_independent_processes_schedule_one_publication(self):
        script = """
import database
from services import update_jobs as jobs
def work():
    conn = database.get_db_connection()
    try:
        conn.cursor().execute("INSERT INTO update_cursors VALUES ('publish',1)")
        conn.commit()
    finally:
        conn.close()
    return jobs.result(inserted=1)
input()
try:
    print('published', jobs.run('slot', 'cards:all', work, slot_key='today')['run_id'])
except jobs.Conflict as exc:
    print('duplicate', exc.holder['run_id'])
"""
        children = [self.enterContext(subprocess.Popen([sys.executable, '-c', script], cwd=BACKEND,
                        env=dict(os.environ, DATABASE_URL=self.dsn), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        text=True)) for _ in range(2)]
        for child in children:
            child.stdin.write('\n')
            child.stdin.flush()
        outputs = [child.communicate(timeout=15)[0].strip().split() for child in children]
        self.assertEqual([child.returncode for child in children], [0, 0])
        self.assertCountEqual([row[0] for row in outputs], ['duplicate', 'published'])
        self.assertEqual(outputs[0][1], outputs[1][1])
        self.assertEqual(self.coord.get(outputs[0][1])['status'], 'succeeded')
        self.assertEqual(len(self.sql('SELECT * FROM auto_update_runs')), 1)
        self.assertEqual(len(self.sql('SELECT * FROM update_cursors')), 1)

    def test_real_api_repair_clear_shop_and_manual_conflicts(self):
        for scope, endpoints in (
                ('decks:shop', (routes.start_daily_update, routes.start_data_health_repair,
                                routes.start_limitless_update, routes.start_deck_mapping,
                                routes.clear_all_imported_decks, routes.reset_limitless_meta_data)),
                ('admin:clear', (routes.start_full_update, routes.start_jp_update,
                                 routes.start_deck_gap_fill, routes.start_deck_detail_backfill))):
            lease = self.coord.claim('holder', scope)
            try:
                for endpoint in endpoints:
                    plan = {'mode':'range','start_id':1,'end_id':2} if endpoint is routes.start_jp_update else {}
                    status, payload = self.api(endpoint, body=plan)
                    self.assertEqual(status, 409, (endpoint.__name__, payload))
                    self.assertEqual(payload['holder']['run_id'], lease.run_id)
            finally:
                self.coord.finish(lease, jobs.result())
        for fn, body in [(routes.start_limitless_update, {'stale_hours': 'bad'}),
                         (routes.start_deck_gap_fill, {'bot_count': 0}), (routes.start_jp_update, {'workers': -1}),
                         (routes.limitless_jp_start, {'target': 'all', 'delay': 'NaN'})]:
            self.assertEqual(self.api(fn, body=body)[0], 400)
        self.assertIsNone(self.coord.active('admin:clear'))

    def test_api_resubmit_returns_original_id_but_rejects_changed_params(self):
        headers = {'Idempotency-Key': 'abc'}
        with patch.object(shop, 'shop_stage', return_value=jobs.result(updated=1)) as work:
            code, first = self.api(routes.start_daily_update, body={'bot_count': 1}, headers=headers)
            self.assertEqual(code, 202)
            self.wait_terminal(first['run_id'])
            code, again = self.api(routes.start_daily_update, body={'bot_count': 1}, headers=headers)
            self.assertEqual(code, 200)
            self.assertEqual(first['run_id'], again['run_id'])
            self.assertEqual(self.api(routes.start_daily_update, body={'bot_count': 2}, headers=headers)[0], 409)
            work.assert_called_once()

    def test_real_guard_on_pool_thread_blocks_cancelled_batch(self):
        def work():
            lease = jobs.current()
            def batch():
                with closing(database.get_db_connection()) as conn:
                    conn.cursor().execute("INSERT INTO update_cursors VALUES ('blocked',1)")
                    self.coord.cancel(lease.run_id)
                    conn.commit()
            with ThreadPoolExecutor(1) as pool, self.assertRaises(jobs.Fenced):
                jobs.submit(pool, batch).result(timeout=3)
            return jobs.result(updated=1)
        result = jobs.run('pool', 'decks:shop', work)
        self.assertEqual(result['status'], 'cancelled')
        self.assertFalse(self.sql('SELECT * FROM update_cursors'))

    def idle(self, except_pid=-1):
        return self.sql("""SELECT query FROM pg_stat_activity WHERE datname=current_database()
            AND pid <> %s AND state LIKE 'idle in transaction%%'""", (except_pid,))

    def test_modal_empty_forced_stale_no_ddl_or_idle_transaction(self):
        self.sql('DELETE FROM expansion_sets')
        seen = []
        with closing(database.get_db_connection()) as reader, self.reject_business_ddl():
            reader.cursor().execute('SELECT * FROM expansion_sets')  # AccessShareLock remains held
            def get(*args, **kwargs):
                seen.extend(self.idle(reader.get_backend_pid()))
                return SimpleNamespace(status_code=200, text='<html></html>')
            with patch.object(http, 'request', side_effect=get) as fetch, patch.object(
                    daily.crawler, '_parse_expansion_modal', return_value=[dict(code='M4', name='Test')]):
                start = time.monotonic()
                for index, path in enumerate(('/', '/?force_sync=1', '/')):
                    code, response = self.api(routes.get_expansions, path, method='GET')
                    self.assertEqual(code, 200, response)
                    self.assertEqual(response['expansions'][0]['code'], 'M4')
                    self.assertTrue(response['success'])
                    if index == 1:
                        self.sql("UPDATE expansion_sets SET checked_at='2000-01-01'")
                self.assertEqual(self.wait_terminal(response['run_id'])['status'], 'succeeded')
                self.assertEqual(fetch.call_count, 6)  # 3 checks, both HK & TW
                self.assertLess(time.monotonic() - start, 5)
        self.assertFalse(seen)

    def test_external_lock_timeout_releases_modal_reader(self):
        with closing(database.get_db_connection()) as blocker:
            blocker.cursor().execute('LOCK TABLE expansion_sets IN ACCESS EXCLUSIVE MODE')
            start = time.monotonic()
            with self.assertLogs(level='ERROR'):
                code, _ = self.api(routes.get_expansions, method='GET')
            self.assertEqual(code, 503)
            self.assertLess(time.monotonic() - start, 6)
            self.assertFalse(self.idle(blocker.get_backend_pid()))

    def test_two_simultaneous_first_variant_misses_no_ddl_or_deadlock(self):
        self.sql("""INSERT INTO cards(card_id,card_type,name,set_code,set_number)
            VALUES ('123','Pokémon','Test','SV8','012') ON CONFLICT DO NOTHING""")
        self.sql('DELETE FROM id_mapping WHERE external_variant_id=999')
        barrier = threading.Barrier(2)
        original = resolver._fetch_mapping
        def both_miss(cursor, vid):
            value = original(cursor, vid)
            self.assertIsNone(value)
            barrier.wait(timeout=3)
            return value
        def resolve():
            hints = resolver.prefetch_variants(['v_999', 999])
            with closing(database.get_db_connection()) as conn:
                row = resolver.resolve_variant(conn.cursor(), 'v_999', prefetched=hints)
                conn.commit()
                return row['local_card_id']
        calls = []
        def remote(*args):
            calls.append(threading.get_ident())
            return {'set_code': 'SV8', 'set_no': '012'}
        with self.reject_business_ddl(), patch.object(resolver, '_fetch_mapping', both_miss), \
             patch.object(resolver, 'fetch_ptcgtw_card', remote), ThreadPoolExecutor(2) as pool:
            start = time.monotonic()
            futures = [pool.submit(resolve) for _ in range(2)]
            self.assertEqual([f.result(timeout=5) for f in futures], ['123', '123'])
            self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(self.sql('SELECT * FROM id_mapping WHERE external_variant_id=999')), 1)

    def test_shop_detail_and_limitless_fetch_before_business_transaction(self):
        observed = []
        def remote(*args, **kwargs):
            observed.extend(self.idle())
            return {'set_code': 'M5', 'set_no': '3'}
        self.sql("""INSERT INTO cards(card_id,card_type,name,set_code,set_number)
            VALUES ('789','Pokémon','sample','M5','3') ON CONFLICT DO NOTHING""")
        with patch.object(shop, 'fetch_deck_from_api', return_value=[{'variant_id': 'v_456', '張數': 2}]), \
             patch.object(resolver, 'fetch_ptcgtw_card', side_effect=remote):
            self.assertEqual(shop.process_deck_detail('DK1'), 'new')
        client = Mock()
        client.get_text.side_effect = remote
        parsed = [dict(language=lang, mode='normal', cards=[{'card_name': 'sample'}]) for lang in ('jp', 'en')]
        with patch.object(ll.parser, 'parse_decklist', side_effect=parsed), patch.object(ll, 'save_decklist'), \
             patch.object(ll, 'create_mappings_for_deck'):
            stats = ll.update_deck('jp-42', client=client, use_tcgdex=False)
        self.assertTrue(stats['success'])
        self.assertEqual(client.get_text.call_count, 2)
        self.assertFalse(observed)

    def test_limitless_missing_language_not_fresh_and_tcgdex_outside_transaction(self):
        from services.limitless_decks import repository
        observed = []
        def remote(name):
            observed.extend(self.idle())
            return []
        card = dict(line_order=1, count=1, section='pokemon', card_name='unmatched-41')
        parsed = dict(language='jp', mode='normal', cards=[card])
        with self.reject_business_ddl(), patch.object(ll.parser, 'parse_decklist', side_effect=[parsed, {'cards': []}]), \
             patch.object(repository, '_fetch_tw_names', side_effect=remote) as fetch:
            stats = ll.update_deck('jp-12341', client=Mock(), use_tcgdex=True)
        fetch.assert_called_once()
        self.assertFalse(observed)
        self.assertEqual(stats['status'], 'partial')
        self.assertIsNone(self.sql("SELECT fetched_at FROM limitless_decks WHERE deck_id='jp-12341'")[0]['fetched_at'])
        with closing(database.get_db_connection()) as conn:
            self.assertTrue(ll.deck_needs_fetch(conn.cursor(), 'jp-12341'))

    def test_jp_download_and_model_call_have_no_idle_transaction(self):
        observed = []
        def external(*args):
            observed.extend(self.idle())
            return True
        jp = daily.jp_crawler
        card = jp.JPCardData(card_id=5541, name='test-41', image_url='https://invalid/test.jpg',
                             set_code='SV1', set_number='041')
        with self.reject_business_ddl(), patch.object(jp, '_download_image', side_effect=external) as download:
            self.assertTrue(jp.save_card_to_db(card))
        download.assert_called_once()
        if self.sql("SELECT to_regclass('ai_embeddings') AS t")[0]['t']:
            from services.ai_assistant import embeddings, indexer
            docs = [{'content': 'sample'}]
            def read(cursor, *args):
                cursor.execute('SELECT 1')
                return docs
            with self.reject_business_ddl(), patch.object(embeddings, 'get_embedding_config', return_value={'embedding_model': 'test'}), \
                 patch.object(indexer, '_fetch_card_docs', side_effect=read), patch.object(indexer, '_upsert_docs'), \
                 patch.object(indexer, '_filter_changed_docs', return_value=(docs, 0, 0)), \
                 patch.object(indexer, 'embed_texts', side_effect=external) as model:
                self.assertTrue(indexer.rebuild_embeddings('cards', max_items=1)['success'])
            model.assert_called_once()

            from services.ai_assistant import tools
            def embed(*args):
                observed.extend(self.idle())
                return [[1.0] * config.AI_EMBEDDING_DIMENSIONS]
            with self.reject_business_ddl(), patch.object(tools, 'embed_texts', side_effect=embed) as query_model, \
                 patch.object(tools, 'get_embedding_config', return_value={'embedding_model': 'test'}), \
                 patch.object(tools, '_expanded_keyword_card_search', return_value=[]), \
                 patch.object(tools, '_normalize_marks', return_value=['I']):
                self.assertEqual(tools._meta_from_embedding('test', ['meta_deck'], 1), [])
                tools.semantic_search_cards('test')
            self.assertEqual(query_model.call_count, 2)
        self.assertFalse(observed)

    def test_host_permits_shared_across_processes_with_expiry_and_cooldown(self):
        # A separate worker exits without releasing its requests.
        script = """
import time
from services import update_http as http, update_jobs as jobs
for _ in range(http.MAX_IN_FLIGHT):
    http._reserve(jobs.coordinator(), http.Host(), 'shared.invalid', 0, time.monotonic() + 60)
"""
        subprocess.run([sys.executable, '-c', script], cwd=BACKEND, check=True, timeout=12,
                       env=dict(os.environ, DATABASE_URL=self.dsn))
        session = Mock()
        def fetch(url, **kwargs):
            self.assertFalse(self.idle())
            return Mock(status_code=429, headers={'Retry-After': '60'})
        session.get.side_effect = fetch
        def attempt():
            return http.request('https://shared.invalid/card', session=session, attempts=1, budget=.5)
        with self.reject_business_ddl():
            with self.assertRaises(requests.Timeout):
                attempt()
            session.get.assert_not_called()
            self.sql("""UPDATE update_host_limits SET permits=(SELECT jsonb_object_agg(k,'2000-01-01'::text)
                     FROM jsonb_object_keys(permits) k) WHERE host='shared.invalid'""")
            self.assertEqual(attempt().status_code, 429)
            self.assertEqual(self.sql("SELECT permits FROM update_host_limits WHERE host='shared.invalid'"),
                             [{'permits': {}}])
            with self.assertRaises(requests.Timeout):
                attempt()
            session.get.assert_called_once()

    def test_sigkill_either_side_of_commit_recovers_without_duplicate_rows(self):
        for commit in (False, True):
            name = 'kill-' + str(commit)
            script = f"""
import os, signal, database
from services import update_jobs as jobs
lease = jobs.coordinator().claim('crash', 'decks:all', slot_key={name!r})
jobs.coordinator().start(lease)
conn = database.get_db_connection()
conn.cursor().execute("INSERT INTO id_mapping(external_variant_id,local_card_id) VALUES ({700+int(commit)},'test')")
if {commit!r}:
    lease.commit(conn)
os.kill(os.getpid(), signal.SIGKILL)
"""
            child = subprocess.run([sys.executable, '-c', script], cwd=BACKEND,
                                   env=dict(os.environ, DATABASE_URL=self.dsn), timeout=12)
            self.assertEqual(child.returncode, -signal.SIGKILL)
            old = self.coord.slot('crash', 'decks:all', name)
            self.assertEqual(old['status'], 'running')
            self.sql("UPDATE update_resource_leases SET lease_until=clock_timestamp()-interval '1 minute'")
            self.coord.recover()
            self.sql('UPDATE update_job_runs SET retry_at=CURRENT_TIMESTAMP WHERE run_id=%s', (old['run_id'],))
            vid = 700 + int(commit)
            self.assertEqual(len(self.sql('SELECT 1 FROM id_mapping WHERE external_variant_id=%s', (vid,))), int(commit))
            def replay():
                with closing(database.get_db_connection()) as conn:
                    resolver.upsert_mapping(conn.cursor(), vid, 'test')
                    conn.commit()
                return jobs.result(updated=1)
            result = jobs.run('crash', 'decks:all', replay, slot_key=name, retry=True)
            self.assertEqual(result['attempt'], 2)
            self.assertEqual(len(self.sql('SELECT 1 FROM id_mapping WHERE external_variant_id=%s', (vid,))), 1)
            self.assertEqual(len(self.sql('SELECT 1 FROM update_job_attempts WHERE run_id=%s', (old['run_id'],))), 2)

    def test_sigterm_persists_cancellation(self):
        script = """
import os, signal, threading, app
from services import update_jobs as jobs
started = threading.Event()
def worker():
    started.set()
    threading.Event().wait(40)
jobs.run('shutdown', 'cards:all', worker, background=True)
assert started.wait(5)
os.kill(os.getpid(), signal.SIGTERM)
"""
        env = dict(os.environ, DATABASE_URL=self.dsn, FLASK_DEBUG='false', ENABLE_JP_DECK_AUTO_UPDATE='false',
                   ENABLE_CARD_DB_AUTO_UPDATE='false', ENABLE_LIMITLESS_AUTO_UPDATE='false', ENABLE_USER_BACKUP='false',
                   PTCG_SERVICE_LOCK=str(Path(self.dsn.split()[0].split('=')[1]) / 'service.lock'))
        child = subprocess.run([sys.executable, '-c', script], cwd=BACKEND, env=env, timeout=15)
        self.assertEqual(child.returncode, 0)
        row = self.sql("SELECT * FROM update_job_runs WHERE pipeline='shutdown'")[0]
        self.assertEqual(row['status'], 'cancelled')
        self.assertIsNotNone(row['cancel_requested_at'])
        self.assertFalse(self.coord.active('cards:all'))


if __name__ == '__main__':
    unittest.main()
