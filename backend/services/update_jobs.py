"""Short database claims, renewable write leases and fenced, durable results.

All clocks persisted here are database UTC. The advisory locks serialize only
claim decisions. A job's connection checks the durable lease *in the transaction
being committed*, including on pool threads. Never hold a claim across HTTP.
"""
from __future__ import annotations

import hashlib
import json
import logging
import random
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from services.card_identity import _db

log = logging.getLogger(__name__)
ACTIVE = ('queued', 'running')
SUCCESS = ('succeeded', 'no_change')
COUNTERS = ('committed_inserted', 'committed_updated', 'verified_unchanged',
            'quarantined_count', 'failed_count', 'pending_count')
MAX_ATTEMPTS = 3
_current = ContextVar('update_lease', default=None)
_sqlite_lock = threading.RLock()
shutdown = threading.Event()
_live = {}
_live_lock = threading.RLock()


class Conflict(RuntimeError):
    def __init__(self, holder, message='Update already in progress'):
        super().__init__(message)
        self.holder = {k: str(holder[k]) for k in ('scope', 'pipeline', 'owner_id', 'run_id', 'epoch',
                                                  'lease_until', 'status') if holder.get(k) is not None}


class Fenced(RuntimeError):
    """The transaction must not be committed, even if some SQL already ran."""


def integer(value, name, minimum=1, maximum=32):
    if isinstance(value, bool) or not str(value).isdecimal() or not minimum <= int(value) <= maximum:
        raise ValueError(f'{name}: expected integer {minimum}..{maximum}')
    return int(value)


def result(*, inserted=0, updated=0, unchanged=0, quarantined=0, failed=0, pending=0,
           planned=None, message='', **details):
    counts = [inserted, updated, unchanged, quarantined, failed, pending]
    if any(type(n) is not int or n < 0 for n in counts):
        raise ValueError('Invalid job counters')
    planned = sum(counts) if planned is None else planned
    if type(planned) is not int or not sum(counts) <= planned <= 2147483647:
        raise ValueError('Invalid plan or more outcomes than planned items')
    counts[-1] += planned - sum(counts)
    if any(counts[3:]):
        status = 'partial' if any(counts[:3]) else 'failed'
    else:
        status = 'succeeded' if inserted or updated else 'no_change'
    return {**details, **dict(zip(COUNTERS, counts)), 'planned_count': planned,
            'message': str(message).replace('\x00', ''),
            'running': False, 'status': status, 'success': status in SUCCESS}


def _json(value):
    return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)


def _snapshot(stats):
    """Validate/detach the stage output before opening the terminal transaction."""
    if not isinstance(stats, dict) or stats.get('status') not in (*SUCCESS, 'partial', 'failed', 'cancelled'):
        raise ValueError('Stage did not return a confirmed result')
    counts = [stats.get(key) for key in COUNTERS]
    if (any(type(n) is not int or n < 0 for n in counts) or type(stats.get('planned_count')) is not int
            or stats['planned_count'] != sum(counts) or sum(counts) > 2147483647):
        raise ValueError('Unreconciled job counters')
    if any(not isinstance(value, str) or '\x00' in value for value in (stats.get('message'), stats.get('mode', ''))):
        raise ValueError('Invalid stage message or mode')
    cursors = stats.get('cursors', {})
    if not isinstance(cursors, dict) or any(not isinstance(key, str) or '\x00' in key or type(page) is not int
            or not 1 <= page <= 2147483647 for key, page in cursors.items()):
        raise ValueError('Invalid stage cursors')
    if stats['status'] in SUCCESS and stats.get('success') is not True:
        raise ValueError('Stage did not confirm success')
    return json.loads(_json(stats))


def _domains(scope):
    # Single writer per domain, including siblings sharing the same tables.
    if scope in ('admin:clear', 'admin:reset', 'admin:all'):
        return (1, 2)
    domain, sep, child = scope.partition(':')
    if not sep or not child or domain not in ('cards', 'decks'):
        raise ValueError('Unknown resource scope')
    return (1,) if domain == 'cards' else (2,)


def sqlite_schema(conn):
    """Test adapter: consume the portable part of the real migration."""
    path = Path(__file__).resolve().parents[1] / 'migrations/007_update_jobs_and_locks.sql'
    conn.executescript(path.read_text(encoding='utf8').split('-- PostgreSQL upgrades')[0] + '''
        CREATE TABLE IF NOT EXISTS auto_update_runs (
            id INTEGER PRIMARY KEY, service TEXT, kind TEXT, started_at TIMESTAMP, finished_at TIMESTAMP,
            success BOOLEAN, message TEXT, stats_json TEXT, failure_count INTEGER,
            run_id TEXT, attempt INTEGER, UNIQUE(run_id,attempt));
        COMMIT;''')


@dataclass(frozen=True)
class Lease:
    coordinator: Coordinator
    scope: str
    owner_id: str
    run_id: str
    epoch: int
    seconds: int
    deadline: float
    stopped: threading.Event = field(default_factory=threading.Event, compare=False)

    def check(self, conn):
        row = self.coordinator._locked(conn, self)
        if (row['cancel_requested_at'] or self.stopped.is_set() or
                time.monotonic() >= self.deadline or shutdown.is_set()):
            raise Fenced('Cancelled or timed out')

    def commit(self, conn):
        try:
            self.check(conn)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


class _GuardedConnection:
    """Keep native psycopg cursors/savepoints. Capture the token at open, not commit."""
    def __init__(self, conn, lease):
        self.conn, self.lease = conn, lease

    def __getattr__(self, key):
        return getattr(self.conn, key)

    def commit(self):
        self.lease.commit(self.conn)

    def __enter__(self):
        return self

    def __exit__(self, typ, value, tb):
        self.rollback() if typ else self.commit()


def guard_connection(conn):
    lease = _current.get()
    return _GuardedConnection(conn, lease) if lease else conn


def current():
    return _current.get()


def checkpoint():
    lease = current()
    if lease and (lease.stopped.is_set() or shutdown.is_set() or time.monotonic() >= lease.deadline):
        raise Fenced('Update deadline or shutdown')


def submit(pool, fn, *args, **kwargs):
    return pool.submit(copy_context().run, fn, *args, **kwargs)


class Coordinator:
    def __init__(self, connect=None, *, sqlite=False):
        self.connect = connect
        self.sqlite = sqlite or isinstance(connect, sqlite3.Connection)
        self.lock = '' if self.sqlite else ' FOR UPDATE'
        self.clock = "strftime('%Y-%m-%d %H:%M:%f','now')" if self.sqlite else "(clock_timestamp() AT TIME ZONE 'UTC')"

    @contextmanager
    def transaction(self, *, read_only=False):
        # Control-plane transactions are deliberately not business connections.
        #
        # Read polling is a special case: a normal psycopg2 connection remains
        # ``idle in transaction`` between the SELECT and the context-manager
        # cleanup.  That tiny window is enough for a crawler HTTP callback (or a
        # lock-sensitive health check) to observe a control-plane transaction as
        # if it were holding a business transaction open.  Use driver
        # autocommit for read-only control-plane calls so PostgreSQL ends the
        # statement transaction before the caller can perform any I/O.  Writes
        # continue to use the explicit transaction below.
        token = _current.set(None)
        try:
            with _sqlite_lock if self.sqlite else nullcontext():
                shared = isinstance(self.connect, sqlite3.Connection)
                if self.connect is None:
                    import database
                    conn = database.get_db_connection()
                else:
                    conn = self.connect if shared else self.connect()
                if not conn:
                    raise RuntimeError('Job database unavailable')
                try:
                    raw = getattr(conn, 'conn', conn)
                    if read_only and not self.sqlite:
                        raw.autocommit = True
                    elif self.sqlite and not read_only:
                        conn.execute('BEGIN IMMEDIATE')
                    yield conn
                    if not read_only:
                        conn.commit()
                except BaseException:
                    if not read_only:
                        conn.rollback()
                    raise
                finally:
                    if not shared:
                        conn.close()
        finally:
            _current.reset(token)

    def now(self, conn):
        value = _db.one(conn, 'SELECT ' + self.clock + ' AS stamp')['stamp']
        return datetime.fromisoformat(value) if isinstance(value, str) else value

    def _stamp(self, value):
        # Avoid sqlite3's deprecated implicit datetime adapter on Python 3.12.
        return value.isoformat(' ') if self.sqlite and value is not None else value

    def _locked(self, conn, lease):
        # Everywhere: lease first, job second. Clock is re-read after lock waits.
        row = _db.one(conn, 'SELECT * FROM update_resource_leases WHERE scope=%s' + self.lock, lease.scope)
        if not row or (row['owner_id'], row['epoch'], row['run_id']) != (lease.owner_id, lease.epoch, lease.run_id):
            raise Fenced('Lease superseded')
        job = _db.one(conn, 'SELECT * FROM update_job_runs WHERE run_id=%s' + self.lock, lease.run_id)
        if (not job or job['epoch'] != lease.epoch or job['status'] not in ACTIVE or
                not _db.one(conn, f'SELECT 1 FROM update_resource_leases WHERE scope=%s AND lease_until>{self.clock}', lease.scope)):
            raise Fenced('Lease expired or run finished')
        return job

    def renew(self, lease):
        with self.transaction() as conn:
            lease.check(conn)
            now = self.now(conn)
            _db.execute(conn.cursor(), 'UPDATE update_resource_leases SET heartbeat_at=%s, lease_until=%s WHERE scope=%s',
                        (self._stamp(now), self._stamp(now + timedelta(seconds=lease.seconds)), lease.scope))

    def _recover(self, conn, *, claiming=False):
        # During a claim, use one DB-clock snapshot *after* taking the row locks.
        # Do not let a heartbeat slip between the expiry and conflict checks.
        where = '' if claiming else f' AND lease_until<={self.clock}'
        leases = list(_db.rows(conn, 'SELECT * FROM update_resource_leases WHERE run_id IS NOT NULL'
                               + where + ' ORDER BY scope' + self.lock))
        now = self.now(conn)
        for lease in leases:
            if datetime.fromisoformat(str(lease['lease_until'])) > now:
                continue
            row = _db.one(conn, 'SELECT * FROM update_job_runs WHERE run_id=%s' + self.lock, lease['run_id'])
            if row and row['status'] in ACTIVE and row['epoch'] == lease['epoch']:
                self._terminal(conn, row, result(failed=1, message='Worker lease expired'))
        return now

    def recover(self):
        with self.transaction() as conn:
            self._recover(conn)

    def get(self, run_id):
        with self.transaction(read_only=True) as conn:
            return _db.one(conn, 'SELECT * FROM update_job_runs WHERE run_id=%s', run_id)

    def slot(self, pipeline, scope, slot_key):
        with self.transaction(read_only=True) as conn:
            return _db.one(conn, 'SELECT * FROM update_job_runs WHERE pipeline=%s AND scope=%s AND slot_key=%s',
                           pipeline, scope, slot_key)

    def active(self, scope):
        with self.transaction(read_only=True) as conn:
            return self._holder(conn, scope)

    def _holder(self, conn, scope, now=None):
        stamp = self._stamp(now or self.now(conn))
        for row in _db.rows(conn, '''SELECT l.*,j.pipeline,j.status FROM update_resource_leases l
                JOIN update_job_runs j ON l.run_id=j.run_id WHERE l.lease_until>%s ORDER BY l.scope''', stamp):
            if set(_domains(scope)).intersection(_domains(row['scope'])):
                return row

    def claim(self, pipeline, scope, *, slot_key=None, actor='', idempotency_key=None,
              trigger_source='manual', params=None, seconds=90, timeout=7200, retry=False):
        domains = _domains(scope)
        if shutdown.is_set():
            raise Fenced('Shutting down')
        if not pipeline or seconds <= 0 or timeout <= 0:
            raise ValueError('Invalid claim')
        params_hash = hashlib.sha256(_json(params or {}).encode()).hexdigest()
        owner_id = uuid.uuid4().hex
        with self.transaction() as conn:
            if not self.sqlite:
                for domain in sorted(domains):
                    for attempt in range(6):
                        if _db.one(conn, 'SELECT pg_try_advisory_xact_lock(41001,%s) AS ok', domain)['ok']:
                            break
                        if attempt == 5:
                            raise Conflict(self._holder(conn, scope) or {'scope': scope}, 'Concurrent claim')
                        time.sleep(random.uniform(.005, .02))
            now = self._recover(conn, claiming=True)
            previous = None
            if slot_key is not None:
                previous = _db.one(conn, '''SELECT * FROM update_job_runs WHERE pipeline=%s AND scope=%s
                                          AND slot_key=%s''', pipeline, scope, slot_key)
            elif idempotency_key is not None:
                previous = _db.one(conn, '''SELECT * FROM update_job_runs WHERE pipeline=%s AND scope=%s
                    AND actor=%s AND idempotency_key=%s''', pipeline, scope, actor, idempotency_key)
                if previous and params_hash != previous['params_hash']:
                    raise Conflict(previous, 'Idempotency key reused with different parameters')
            if previous:
                if not (slot_key and retry and previous['status'] in ('failed', 'partial') and
                        previous['attempt'] < MAX_ATTEMPTS and previous['retry_at'] and
                        str(previous['retry_at']) <= str(now)):
                    # The expiry sweep must survive a duplicate submission,
                    # otherwise an orphan could stay running until the next tick.
                    conn.commit()
                    raise Conflict(previous, 'Duplicate run')
            holder = self._holder(conn, scope, now)
            if holder:
                raise Conflict(holder)
            run_id = previous['run_id'] if previous else uuid.uuid4().hex
            until = self._stamp(now + timedelta(seconds=seconds))
            now = self._stamp(now)
            cur = conn.cursor()
            _db.execute(cur, '''INSERT INTO update_resource_leases
                (scope,owner_id,run_id,epoch,acquired_at,heartbeat_at,lease_until,metadata_json)
                VALUES (%s,%s,%s,1,%s,%s,%s,%s) ON CONFLICT(scope) DO UPDATE SET
                owner_id=excluded.owner_id,run_id=excluded.run_id,epoch=update_resource_leases.epoch+1,
                acquired_at=excluded.acquired_at,heartbeat_at=excluded.heartbeat_at,
                lease_until=excluded.lease_until,metadata_json=excluded.metadata_json''',
                (scope, owner_id, run_id, now, now, until, _json({'pipeline': pipeline})))
            epoch = _db.one(conn, 'SELECT epoch FROM update_resource_leases WHERE scope=%s', scope)['epoch']
            if previous:
                _db.execute(cur, '''UPDATE update_job_runs SET status='queued',epoch=%s,attempt=attempt+1,
                    started_at=NULL,finished_at=NULL,retry_at=NULL,error_message=NULL,summary_json='{}',
                    planned_count=0,committed_inserted=0,committed_updated=0,verified_unchanged=0,
                    quarantined_count=0,failed_count=0,pending_count=0,updated_at=%s,params_hash=%s WHERE run_id=%s''',
                    (epoch, now, params_hash, run_id))
            else:
                _db.execute(cur, '''INSERT INTO update_job_runs(run_id,pipeline,scope,slot_key,idempotency_key,
                    params_hash,trigger_source,actor,status,epoch,created_at,updated_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'queued',%s,%s,%s)''',
                    (run_id, pipeline, scope, slot_key, idempotency_key, params_hash, trigger_source, actor, epoch, now, now))
        return Lease(self, scope, owner_id, run_id, epoch, seconds, time.monotonic() + timeout)

    def start(self, lease):
        with self.transaction() as conn:
            lease.check(conn)
            cur = _db.execute(conn.cursor(), f'''UPDATE update_job_runs SET status='running',started_at={self.clock},
                updated_at={self.clock} WHERE run_id=%s AND status='queued' ''', (lease.run_id,))
            if cur.rowcount != 1:
                raise Fenced('Job already started')

    def cancel(self, run_id):
        with self.transaction() as conn:
            return _db.execute(conn.cursor(), f'''UPDATE update_job_runs SET cancel_requested_at={self.clock}
                WHERE run_id=%s AND status IN ('queued','running')''', (run_id,)).rowcount == 1

    def _terminal(self, conn, row, stats):
        from services.auto_update_runs import project
        stats = dict(stats, run_id=row['run_id'], attempt=row['attempt'], running=False)
        counts = tuple(stats[k] for k in COUNTERS)
        if stats['planned_count'] != sum(counts) or any(n < 0 for n in counts):
            raise ValueError('Unreconciled job counters')
        status = stats['status']
        if any(counts[3:]) and status in SUCCESS:
            status = 'partial' if any(counts[:3]) else 'failed'
        if row['cancel_requested_at']:
            status = 'cancelled'
            stats['message'] = 'Cancelled'
        stats.update(status=status, success=status in SUCCESS)
        now = self.now(conn)
        retry_at = None
        # A backfill is already a recurring bounded retry. Replaying a partly
        # committed batch every 30s would starve daily work and overrun budgets.
        if (row['slot_key'] and row['pipeline'] not in ('jp_decks.history', 'limitless.history')
                and status in ('failed', 'partial') and row['attempt'] < MAX_ATTEMPTS):
            retry_at = now + timedelta(seconds=30 * 2 ** (row['attempt'] - 1) + random.uniform(0, 15))
        now, retry_at = self._stamp(now), self._stamp(retry_at)
        summary = _json(stats)
        cur = conn.cursor()
        _db.execute(cur, '''UPDATE update_job_runs SET status=%s,finished_at=%s,updated_at=%s,retry_at=%s,
            planned_count=%s,committed_inserted=%s,committed_updated=%s,verified_unchanged=%s,quarantined_count=%s,
            failed_count=%s,pending_count=%s,summary_json=%s,error_message=%s WHERE run_id=%s''',
            (status, now, now, retry_at, sum(counts), *counts, summary,
             None if stats['success'] else stats['message'], row['run_id']))
        _db.execute(cur, '''INSERT INTO update_job_attempts (run_id,attempt,epoch,status,finished_at,summary_json)
            VALUES (%s,%s,%s,%s,%s,%s)''', (row['run_id'], row['attempt'], row['epoch'], status, now, summary))
        project(cur, row, now, stats, summary)
        if stats['success']:
            for source, page in stats.get('cursors', {}).items():
                _db.execute(cur, '''INSERT INTO update_cursors(source,next_page) VALUES (%s,%s)
                    ON CONFLICT(source) DO UPDATE SET next_page=excluded.next_page''', (source, page))
        _db.execute(cur, '''UPDATE update_resource_leases SET lease_until=%s,run_id=NULL
            WHERE scope=%s AND run_id=%s AND epoch=%s''', (now, row['scope'], row['run_id'], row['epoch']))
        return json.loads(summary)

    def finish(self, lease, stats):
        with self.transaction() as conn:
            row = self._locked(conn, lease)
            if time.monotonic() >= lease.deadline or shutdown.is_set():
                row['cancel_requested_at'] = self._stamp(self.now(conn))
                _db.execute(conn.cursor(), 'UPDATE update_job_runs SET cancel_requested_at=%s WHERE run_id=%s',
                            (row['cancel_requested_at'], lease.run_id))
            return self._terminal(conn, row, stats)


_default = None


def coordinator():
    global _default
    with _sqlite_lock:
        if _default is None:
            import config
            if getattr(config, 'DATABASE_URL', None):
                _default = Coordinator()
            else:
                # Offline service unit tests only. app.py refuses readiness without a DSN.
                conn = sqlite3.connect(':memory:', check_same_thread=False)
                sqlite_schema(conn)
                _default = Coordinator(conn)
        return _default


def progress(local, *pipelines):
    """Overlay canonical state on legacy status responses, including on other workers."""
    placeholders = ','.join('%s' for _ in pipelines)
    with coordinator().transaction(read_only=True) as conn:
        row = _db.one(conn, f"""SELECT run_id,pipeline,status,summary_json,cancel_requested_at
                FROM update_job_runs WHERE pipeline IN ({placeholders})
                ORDER BY updated_at DESC,created_at DESC LIMIT 1""", *pipelines)
    snapshot = dict(local)
    if not row:
        return snapshot
    running = row['status'] in ACTIVE
    with _live_lock:
        local_owner = row['run_id'] in _live
    if not (running and local_owner and local.get('running')):
        # A terminal failure may not have any legacy counters. Never fall back
        # to a different attempt's values (including when polling another worker).
        snapshot = {k: type(v)() if isinstance(v, (int, float, list, dict, str)) else None
                    for k, v in snapshot.items()}
        snapshot.update(message=row['status'], mode=row['pipeline'].partition('.')[2])
    if not running:
        summary = json.loads(row['summary_json'])
        if 'progress' in snapshot and row['status'] in SUCCESS:
            snapshot['progress'] = 100
        snapshot.update(summary.get('report') or {})
        snapshot.update(summary)
    snapshot.update(running=running, run_id=row['run_id'], job_status=row['status'],
                    cancel_requested=bool(row['cancel_requested_at']))
    return snapshot


def _heartbeat(lease, done):
    while not done.wait(min(5, lease.seconds / 3)):
        try:
            lease.coordinator.renew(lease)
        except Fenced:
            lease.stopped.set()
            # Let the worker acknowledge cancellation at a safe point first.
            # Hung I/O cannot keep a lease or commit after the grace period.
            if done.wait(min(3, lease.seconds / 3)):
                return
            try:
                lease.coordinator.finish(lease, result(failed=1, message='Cancelled or timed out'))
            except Fenced:
                pass
            return
        except Exception:
            log.exception('Heartbeat failed for %s', lease.run_id)


def execute(lease, work):
    """Run synchronous stages. Never poll a process-local UI flag for completion."""
    done = threading.Event()
    token = _current.set(lease)
    try:
        lease.coordinator.start(lease)
        heartbeat = threading.Thread(target=_heartbeat, args=(lease, done), daemon=True)
        heartbeat.start()
        stats = _snapshot(work())
    except BaseException as exc:
        log.exception('Update %s failed', lease.run_id)
        stats = result(failed=1, message=str(exc) or type(exc).__name__)
    finally:
        done.set()
        lease.stopped.set()
        _current.reset(token)
    try:
        return lease.coordinator.finish(lease, stats)
    except Fenced:
        lease.coordinator.recover()
        row = lease.coordinator.get(lease.run_id)
        if row and row['epoch'] == lease.epoch and row['status'] not in ACTIVE:
            return json.loads(row['summary_json'])
        return result(failed=1, message='Lease lost or cancelled', run_id=lease.run_id)
    finally:
        with _live_lock:
            if _live.get(lease.run_id) is lease:
                _live.pop(lease.run_id, None)


def run(pipeline, scope, work, *, background=False, **options):
    with _live_lock:
        lease = coordinator().claim(pipeline, scope, **options)
        _live[lease.run_id] = lease
    if not background:
        return execute(lease, work)
    try:
        threading.Thread(target=execute, args=(lease, work), daemon=True, name=pipeline).start()
    except BaseException as exc:
        with _live_lock:
            if _live.get(lease.run_id) is lease:
                _live.pop(lease.run_id, None)
        lease.coordinator.finish(lease, result(failed=1, message=f'Worker startup: {exc}'))
        raise
    return lease.run_id


def stop():
    shutdown.set()
    with _live_lock:
        leases = list(_live.values())
    for lease in leases:
        try:
            lease.coordinator.finish(lease, result(failed=1, message='Shutdown'))
        except Fenced:
            pass
        except Exception:
            log.exception('Could not acknowledge shutdown for %s', lease.run_id)


def drain(tasks, worker, count, timeout=None):
    """Finite queue: sentinel per worker and a deadline on *worker exit*, not join()."""
    import queue
    count = integer(count, 'workers')
    deadline = time.monotonic() + (timeout if timeout is not None else 7200)
    if current():
        deadline = min(deadline, current().deadline)
    outcomes = queue.Queue()

    def invoke(i):
        try:
            outcomes.put(worker(i, tasks))
        except BaseException as exc:
            outcomes.put(exc)

    workers = []
    for i in range(count):
        thread = threading.Thread(target=copy_context().run, args=(invoke, i + 1), daemon=True)
        thread.start()
        workers.append(thread)
    # A full bounded input queue must not block the caller before a consumer
    # has started. Also stop trying to enqueue if all consumers have died.
    for _ in workers:
        while any(thread.is_alive() for thread in workers):
            checkpoint()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Queue sentinel deadline')
            try:
                tasks.put(None, timeout=min(.2, remaining))
                break
            except queue.Full:
                continue
    for thread in workers:
        while thread.is_alive():
            checkpoint()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Queue worker did not finish before deadline')
            thread.join(min(.2, remaining))
    values = [outcomes.get_nowait() for _ in workers]
    for value in values:
        if isinstance(value, BaseException):
            raise value
    if tasks.unfinished_tasks:
        raise RuntimeError('Workers stopped with unacknowledged tasks')
    return values
