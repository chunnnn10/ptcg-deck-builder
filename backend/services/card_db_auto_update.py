"""Card sync is a synchronous barrier inside one cards:all job."""
import config
import database
from services import auto_update_runs, update_jobs as jobs
from services.crawler import crawler, jp_crawler, ledger
from services.card_identity import hooks


def sync_expansion_meta():
    # A bundled HTML snapshot can populate a selector, not prove upstream freshness.
    tw = crawler.fetch_expansion_meta(live_only=True)
    jp = jp_crawler.fetch_jp_expansion_meta(persist=True)
    if getattr(tw, 'errors', None):
        raise RuntimeError(f'Incomplete expansion metadata: {tw.errors}')
    if not tw or not jp:
        raise RuntimeError('Missing or incomplete official expansion list')
    return len(tw), len(jp)


def detect_new_tw_expansion_codes(max_new):
    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError('TW detection database unavailable')
    try:
        cursor = conn.cursor()
        cursor.execute(ledger.due_sql('tw'), (max_new,))
        return [row['set_code'] for row in cursor.fetchall() if row.get('set_code')]
    finally:
        conn.close()


def daily_stages(max_new_tw=None, max_new_jp=None, update_japanese=True, skip_images=None, jp_workers=6):
    if max_new_tw is None:
        max_new_tw = getattr(config, 'CARD_DB_AUTO_UPDATE_MAX_NEW_SETS', 3)
    if max_new_jp is None:
        max_new_jp = getattr(config, 'CARD_DB_AUTO_UPDATE_MAX_NEW_JP_SETS', 3)
    if skip_images is None:
        skip_images = getattr(config, 'CARD_DB_AUTO_UPDATE_SKIP_IMAGES', True)
    tw_n, jp_n = sync_expansion_meta()
    if not (tw_n or jp_n):
        raise RuntimeError('Expansion detection unavailable')
    tw = detect_new_tw_expansion_codes(max_new_tw)
    jp = jp_crawler.detect_new_jp_expansion_codes(max_new_jp)
    if tw is None or jp is None:
        raise RuntimeError('Expansion detection failed')
    info = dict(tw_meta_count=tw_n, jp_meta_count=jp_n, tw_new_codes=tw, jp_new_codes=jp,
                tw_started=False, jp_started=False, skip_reason=None, stages={})
    if not tw and not jp:
        info['skip_reason'] = 'no_new_sets'
    totals = [0] * 6
    for name, codes, fn in (
        ('tw', tw, lambda: crawler.run_update_process(tw, [1, 2], update_japanese=False,
                                                       skip_images=skip_images)),
        ('jp', jp, lambda: jp_crawler.crawl_by_expansions(jp, num_workers=jp_workers, skip_images=skip_images)),
    ):
        if not codes:
            continue
        jobs.checkpoint()
        info[name + '_started'] = True
        try:
            stage = fn()
            if not isinstance(stage, dict) or 'planned_count' not in stage:
                raise RuntimeError(f'{name} stage returned no commit confirmation')
        except Exception as exc:
            stage = jobs.result(failed=1, message=str(exc))
        info['stages'][name] = stage
        for index, key in enumerate(jobs.COUNTERS):
            totals[index] += stage[key]
        if not stage.get('success') or stage.get('errors'):
            if not sum(totals[3:]):
                totals[4] += 1
            if name == 'tw' and jp:
                totals[5] += len(jp)
            break
    if not sum(totals[3:]):
        post = info['stages']['postprocess'] = hooks.reconcile()
        for index, key in enumerate(jobs.COUNTERS):
            totals[index] += post[key]
        if totals[0] or totals[1]:
            if __package__ and __package__.startswith('backend.'):
                from ..export_battle_contract import refresh_contract_best_effort
            else:
                from export_battle_contract import refresh_contract_best_effort
            info['stages']['battle_contract'] = refresh_contract_best_effort()
        if update_japanese:
            # Optional enrichment: unmatched candidates must not block official card publication.
            info['stages']['ptcgsp'] = crawler.supplement_japanese()
    return jobs.result(inserted=totals[0], updated=totals[1], unchanged=totals[2], quarantined=totals[3],
                       failed=totals[4], pending=totals[5], message='Card stages incomplete' if sum(totals[3:])
                       else 'Card stages committed', **info)


def run_daily_sync(max_new_tw=None, max_new_jp=None, update_japanese=True, skip_images=None, jp_workers=6,
                   **claim):
    jp_workers = jobs.integer(jp_workers, 'jp_workers')
    for limit in (max_new_tw, max_new_jp):
        if limit is not None:
            jobs.integer(limit, 'max_new', 1, 500)
    return jobs.run('card_db', 'cards:all', lambda: daily_stages(max_new_tw, max_new_jp, update_japanese,
                    skip_images, jp_workers), **claim)
