"""Independent daily feeds and resumable, fair backfill. Only SQL grants a slot."""
import logging
import random
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import config
from services import update_jobs as jobs
from services.card_identity import _db

log = logging.getLogger(__name__)
UTC = timezone.utc


def slot_time(day, zone, hour, minute):
    """Use the first occurrence of a fold; advance a gap to its first valid minute."""
    wall = datetime.combine(day, time(hour, minute))
    for _ in range(24 * 60 + 1):
        instant = wall.replace(tzinfo=zone, fold=0).astimezone(UTC)
        if instant.astimezone(zone).replace(tzinfo=None) == wall:
            return instant
        wall += timedelta(minutes=1)
    raise ValueError('No valid local schedule time')


def latest_slot(now, zone, hour, minute):
    # Bounded catch-up: only the most recent due business day, never a backlog
    # of historical daily crawls. The independent gap cursors survive downtime.
    if now.tzinfo is None:
        raise ValueError('Scheduler needs an aware instant')
    day = now.astimezone(zone).date()
    if now.astimezone(UTC) < slot_time(day, zone, hour, minute):
        day -= timedelta(days=1)
    return day.isoformat()


def history_slot(now):
    """One UTC window across restarts and DST. Never replay missed windows."""
    if now.tzinfo is None:
        raise ValueError('Scheduler needs an aware instant')
    seconds = config.DECK_HISTORY_INTERVAL_MINUTES * 60
    start = int(now.timestamp()) // seconds * seconds
    return datetime.fromtimestamp(start, UTC).strftime('history:%Y-%m-%dT%H:%MZ')


def _dispatch(pipeline, scope, slot, submit):
    coord = jobs.coordinator()
    previous = coord.slot(pipeline, scope, slot)
    if previous:
        if not previous['retry_at']:
            return previous['status']
        with coord.transaction(read_only=True) as conn:
            if datetime.fromisoformat(str(previous['retry_at'])) > coord.now(conn):
                return previous['status']
    claim = dict(slot_key=slot, trigger_source='scheduled', background=True, retry=True,
                 timeout=config.AUTO_UPDATE_MAX_WAIT_SECONDS)
    try:
        submit(**claim)
        return 'queued'
    except jobs.Conflict as exc:
        return (exc.holder.get('status', 'busy') if exc.holder.get('pipeline') == pipeline else 'busy')
    except jobs.Fenced:
        raise
    except Exception as exc:
        # A validation/import error *before* the normal claim must neither abort
        # sibling feeds nor retry every tick forever. Record it under the same
        # key; a claim that already exists cannot be overwritten here.
        log.exception('Cannot submit %s', pipeline)
        failure = jobs.result(failed=1, message=f'{pipeline} could not start: {type(exc).__name__}')
        try:
            jobs.run(pipeline, scope, lambda: failure, **{**claim, 'background': False})
        except jobs.Conflict:
            return 'busy'
        return 'failed'


def _cards(**claim):
    from services.card_db_auto_update import run_daily_sync
    return run_daily_sync(skip_images=config.CARD_DB_AUTO_UPDATE_SKIP_IMAGES, **claim)


def _shop(**claim):
    from services.deck_importer.deck_updater import run_daily_update
    pages = None if config.JP_DECK_AUTHORIZED_PAGINATION else {'DJ': 1, 'DE': 1}
    return run_daily_update(config.JP_DECK_AUTO_UPDATE_WORKERS, pages_per_source=pages, **claim)


def _shop_history(**claim):
    from services.deck_importer.deck_updater import run_history_batch
    pages = config.JP_DECK_GAP_FILL_PAGES if config.JP_DECK_AUTHORIZED_PAGINATION else 0
    return run_history_batch(config.JP_DECK_AUTO_UPDATE_WORKERS, pages_per_run=pages,
                             max_decks=config.JP_DECK_HISTORY_MAX_DECKS, **claim)


def _ll_options():
    return dict(regions=config.LIMITLESS_AUTO_UPDATE_REGIONS,
                stale_hours=config.LIMITLESS_AUTO_UPDATE_STALE_HOURS,
                max_index_pages_per_region=config.LIMITLESS_AUTO_UPDATE_MAX_INDEX_PAGES_PER_REGION,
                max_tournaments_per_region=config.LIMITLESS_AUTO_UPDATE_MAX_TOURNAMENTS_PER_REGION,
                max_decks=config.LIMITLESS_AUTO_UPDATE_MAX_DECKS,
                include_bling=config.LIMITLESS_AUTO_UPDATE_INCLUDE_BLING)


def _limitless(**claim):
    from services.limitless_decks.updater import start_update
    return start_update(_ll_options(), **claim)


def _ll_history(**claim):
    from services.limitless_decks.updater import start_history_batch
    options = _ll_options()
    options.update(max_index_pages_per_region=1,
                   max_tournaments_per_region=config.LIMITLESS_HISTORY_MAX_TOURNAMENTS,
                   max_tournaments=config.LIMITLESS_HISTORY_MAX_TOURNAMENTS,
                   max_decks=config.LIMITLESS_HISTORY_MAX_DECKS,
                   stale_hours=24 * 30)
    return start_history_batch(options, **claim)


def _deck_tasks(slot, window):
    if config.ENABLE_JP_DECK_AUTO_UPDATE:
        yield 'shop', 'jp_decks.daily', 'decks:shop', slot, _shop
        if config.ENABLE_JP_DECK_GAP_FILL:
            yield 'shop_history', 'jp_decks.history', 'decks:shop', window, _shop_history
    if config.ENABLE_LIMITLESS_AUTO_UPDATE:
        yield 'limitless', 'limitless', 'decks:limitless', slot, _limitless
        if config.ENABLE_LIMITLESS_HISTORY:
            yield 'limitless_history', 'limitless.history', 'decks:limitless', window, _ll_history


def _pending(coord, tasks, status):
    # Advisory planning only. The atomic claim rechecks slot, retry time and
    # shared writer lease even if two workers read different snapshots.
    candidates = []
    with coord.transaction(read_only=True) as conn:
        for key, pipeline, scope, slot, submit in tasks:
            row = _db.one(conn, f'''SELECT status,attempt,(retry_at <= {coord.clock}) AS due
                FROM update_job_runs WHERE pipeline=%s AND scope=%s AND slot_key=%s''', pipeline, scope, slot)
            if row:
                status[key] = row['status']
                if not row['due']:
                    continue
            else:
                status[key] = 'waiting'
            last = _db.one(conn, '''SELECT created_at FROM update_job_runs
                WHERE pipeline=%s AND scope=%s AND slot_key IS NOT NULL ORDER BY created_at DESC LIMIT 1''',
                pipeline, scope)
            # First attempt for each daily feed before retries. After the
            # latest data, run the least recently served history cursor first,
            # even if a long-running sibling occupied several whole windows.
            priority = (slot.startswith('history:'), row['attempt'] if row else 0,
                        str(last['created_at']) if last else '')
            candidates.append((priority, key, pipeline, scope, slot, submit))
    return sorted(candidates, key=lambda entry: entry[0])


def tick(now=None):
    coord = jobs.coordinator()
    coord.recover()
    if now is None:
        with coord.transaction(read_only=True) as conn:
            now = coord.now(conn).replace(tzinfo=UTC)
    slot = latest_slot(now, ZoneInfo(config.AUTO_UPDATE_TIMEZONE), config.AUTO_UPDATE_SCHEDULE_HOUR,
                       config.AUTO_UPDATE_SCHEDULE_MINUTE)
    window = history_slot(now)
    status = {'slot': slot, 'history_slot': window}
    if config.ENABLE_CARD_DB_AUTO_UPDATE:
        status['card_db'] = _dispatch('card_db', 'cards:all', slot, _cards)
        # Only allow the initial handoff; a running, failed, missing or partial
        # official catalogue is NOT a prerequisite for storing tournament data.
        if status['card_db'] == 'queued':
            status['decks'] = 'blocked'
            return status
    tasks = list(_deck_tasks(slot, window))
    if not tasks:
        return status
    if coord.active('decks:all'):
        status['decks'] = 'busy'
        return status
    for _, key, pipeline, scope, due, submit in _pending(coord, tasks, status):
        status[key] = _dispatch(pipeline, scope, due, submit)
        if status[key] in (*jobs.ACTIVE, 'busy'):
            break
    return status


def run():
    while not jobs.shutdown.is_set():
        try:
            tick()
        except Exception:
            log.exception('Scheduler tick failed; will retry')
        jobs.shutdown.wait(15 + random.uniform(0, 5))
