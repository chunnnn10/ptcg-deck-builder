"""Read-only admin view. Never use an event date as proof a job succeeded."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import config
from services import update_jobs as jobs
from services.card_identity import _db
from services.update_scheduler import _deck_tasks, history_slot, latest_slot, slot_time


def _local(value, zone):
    if not value:
        return None
    instant = datetime.fromisoformat(str(value))
    return instant.replace(tzinfo=timezone.utc).astimezone(zone).strftime('%Y-%m-%d %H:%M')


def _job(conn, pipeline, enabled, slot, zone):
    last = _db.one(conn, '''SELECT run_id,planned_count,status,slot_key,created_at,started_at,finished_at,attempt,retry_at,
            committed_inserted,committed_updated,verified_unchanged,failed_count,quarantined_count,
            pending_count,error_message,cancel_requested_at FROM update_job_runs
            WHERE pipeline=%s AND trigger_source='scheduled' ORDER BY created_at DESC LIMIT 1''', pipeline)
    success = _db.one(conn, '''SELECT finished_at FROM update_job_runs WHERE pipeline=%s AND
            trigger_source='scheduled' AND status IN ('succeeded','no_change') ORDER BY finished_at DESC LIMIT 1''', pipeline)
    job = dict(pipeline=pipeline, enabled=enabled, due=slot, status='waiting' if enabled else 'disabled',
               last_success=_local(success and success['finished_at'], zone))
    if not last:
        return job
    active = last['status'] in jobs.ACTIVE
    if enabled and (active or last['slot_key'] == slot):
        job['status'] = 'cancelling' if active and last['cancel_requested_at'] else last['status']
    job.update(run_id=last['run_id'], planned_count=None if active else last['planned_count'],
               last_status=last['status'], last_attempt=_local(last['started_at'] or last['created_at'], zone),
               attempt=last['attempt'], changed=last['committed_inserted'] + last['committed_updated'],
               unchanged=last['verified_unchanged'], failed=last['failed_count'] + last['quarantined_count'],
               pending=last['pending_count'], error=(last['error_message'] or '')[:240],
               retry_at=_local(last['retry_at'], zone) if enabled and last['slot_key'] == slot else None)
    return job


def overview():
    coord = jobs.coordinator()
    zone = ZoneInfo(config.AUTO_UPDATE_TIMEZONE)
    hour, minute = config.AUTO_UPDATE_SCHEDULE_HOUR, config.AUTO_UPDATE_SCHEDULE_MINUTE
    with coord.transaction(read_only=True) as conn:
        now = coord.now(conn).replace(tzinfo=timezone.utc)
        slot = latest_slot(now, zone, hour, minute)
        window = history_slot(now)
        next_daily = slot_time(date.fromisoformat(slot) + timedelta(days=1), zone, hour, minute)
        enabled = {p for _, p, *_ in _deck_tasks(slot, window)}
        if config.ENABLE_CARD_DB_AUTO_UPDATE:
            enabled.add('card_db')
        pipelines = ('card_db', 'jp_decks.daily', 'jp_decks.history', 'limitless', 'limitless.history')
        runs = [_job(conn, p, p in enabled, window if p.endswith('.history') else slot, zone) for p in pipelines]
        # Deck dates used to be arbitrary strings. Validate before casting;
        # bad or future dates must not mask a stale feed. PostgreSQL 16.
        shop = list(_db.rows(conn, '''SELECT source, max(CASE WHEN deck_date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
                    AND pg_input_is_valid(deck_date, 'date') THEN CASE WHEN deck_date <= %s THEN deck_date END END) AS newest,
                    count(*) AS total FROM imported_decks WHERE source IN ('jp','en') GROUP BY source''',
                    now.astimezone(zone).date().isoformat()))
        ll = list(_db.rows(conn, '''SELECT source_region AS source, MAX(date) FILTER (WHERE date<=%s) AS newest,
                     count(*) AS total FROM limitless_tournaments GROUP BY source_region''', now.astimezone(zone).date()))
        shop_backlog = _db.one(conn, 'SELECT count(*) AS n FROM shop_detail_queue')['n']
        ll_gaps = _db.one(conn, '''SELECT count(DISTINCT deck_id) AS n FROM limitless_deck_snapshots
                           WHERE status IN ('failed','partial')''')['n']
        cursors = [r for r in _db.rows(conn, '''SELECT source,next_page FROM update_cursors
                                ORDER BY source''') if r['source'].startswith(('shop:history:', 'limitless.history:'))]
    dates = {}
    for key, sources in [('shop', shop), ('limitless', ll)]:
        for entry in sources:
            dates[key + '_' + entry['source']] = str(entry['newest']) if entry['newest'] else None
    return dict(zone=str(zone), as_of=_local(now, zone), next_daily=_local(next_daily, zone),
                interval=config.DECK_HISTORY_INTERVAL_MINUTES, paged_shop=config.JP_DECK_AUTHORIZED_PAGINATION,
                jobs=runs, dates=dates, shop_backlog=shop_backlog, limitless_snapshot_gaps=ll_gaps, cursors=cursors)
