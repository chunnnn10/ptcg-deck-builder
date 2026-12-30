"""One business-date DAG. Every worker may dispatch; only SQL can grant a slot."""
import logging
import random
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import config
from services import update_jobs as jobs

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


def _dispatch(pipeline, scope, slot, submit):
    coord = jobs.coordinator()
    previous = coord.slot(pipeline, scope, slot)
    if previous and not previous['retry_at']:
        return previous['status']
    try:
        submit(slot_key=slot, trigger_source='scheduled', background=True, retry=True,
               timeout=config.AUTO_UPDATE_MAX_WAIT_SECONDS)
        return 'queued'
    except jobs.Conflict as exc:
        return exc.holder.get('status') or 'busy'


def tick(now=None):
    from services.card_db_auto_update import run_daily_sync
    from services.deck_importer.deck_updater import run_daily_update, run_gap_fill_update
    from services.limitless_decks.updater import start_update

    coord = jobs.coordinator()
    coord.recover()
    if now is None:
        with coord.transaction() as conn:
            now = coord.now(conn).replace(tzinfo=UTC)
    slot = latest_slot(now, ZoneInfo(config.AUTO_UPDATE_TIMEZONE), config.AUTO_UPDATE_SCHEDULE_HOUR,
                       config.AUTO_UPDATE_SCHEDULE_MINUTE)
    status = {'slot': slot}
    if config.ENABLE_CARD_DB_AUTO_UPDATE:
        status['card_db'] = _dispatch('card_db', 'cards:all', slot, lambda **kw: run_daily_sync(
            skip_images=config.CARD_DB_AUTO_UPDATE_SKIP_IMAGES, **kw))
        if status['card_db'] not in jobs.SUCCESS:
            status['decks'] = 'blocked'
            if status['card_db'] not in jobs.ACTIVE:
                log.warning('Deck dispatch blocked: %s', status)
            return status
    if config.ENABLE_JP_DECK_AUTO_UPDATE:
        workers = config.JP_DECK_AUTO_UPDATE_WORKERS
        status['shop'] = _dispatch('jp_decks.daily', 'decks:shop', slot,
                                   lambda **kw: run_daily_update(workers, **kw))
        if config.ENABLE_JP_DECK_GAP_FILL:
            status['gap_fill'] = _dispatch('jp_decks.gap_fill', 'decks:shop', slot,
                lambda **kw: run_gap_fill_update(workers, config.JP_DECK_GAP_FILL_PAGES, **kw))
    if config.ENABLE_LIMITLESS_AUTO_UPDATE:
        opts = dict(regions=config.LIMITLESS_AUTO_UPDATE_REGIONS,
                    stale_hours=config.LIMITLESS_AUTO_UPDATE_STALE_HOURS,
                    max_index_pages_per_region=config.LIMITLESS_AUTO_UPDATE_MAX_INDEX_PAGES_PER_REGION,
                    max_tournaments_per_region=config.LIMITLESS_AUTO_UPDATE_MAX_TOURNAMENTS_PER_REGION,
                    max_decks=config.LIMITLESS_AUTO_UPDATE_MAX_DECKS,
                    include_bling=config.LIMITLESS_AUTO_UPDATE_INCLUDE_BLING)
        status['limitless'] = _dispatch('limitless', 'decks:limitless', slot,
                                        lambda **kw: start_update(opts, **kw))
    return status


def run():
    while not jobs.shutdown.is_set():
        try:
            tick()
        except Exception:
            log.exception('Scheduler tick failed; will retry')
        jobs.shutdown.wait(15 + random.uniform(0, 5))
