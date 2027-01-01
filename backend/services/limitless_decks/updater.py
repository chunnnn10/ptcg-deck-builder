from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import traceback
from collections.abc import Callable
from contextlib import closing
from itertools import zip_longest

import database
from services import update_jobs as jobs
from services.card_identity import _db
from services.deck_persistence import parse_bool_flag

from .client import LimitlessClient
from . import parser
from .repository import (
    create_mappings_for_deck,
    deck_needs_fetch as deck_needs_fetch,  # existing public import
    deck_work,
    log_event,
    prefetch_tcgdex,
    publish_deck_mode,
    recent_logs,
    save_decklist,
    stage_decklist_gap,
    sync_tournament_entries,
    upsert_deck_metadata,
    upsert_tournament,
)


class UpdateState:
    def __init__(self):
        self.running = False
        self.mode = ""
        self.message = "idle"
        self.tournaments_found = 0
        self.tournaments_done = 0
        self.decks_found = 0
        self.decks_fetched = 0
        self.decks_skipped = 0
        self.decks_failed = 0
        self.progress = 0
        self.started_at = None
        self.finished_at = None
        self._lock = threading.Lock()

    def reset(self, mode: str):
        with self._lock:
            self.running = True
            self.mode = mode
            self.message = "Starting"
            self.tournaments_found = 0
            self.tournaments_done = 0
            self.decks_found = 0
            self.decks_fetched = 0
            self.decks_skipped = 0
            self.decks_failed = 0
            self.progress = 0
            self.started_at = time.time()
            self.finished_at = None

    def update(self, **kwargs):
        with self._lock:
            for key, value in kwargs.items():
                if hasattr(self, key):
                    setattr(self, key, value)
            if self.decks_found:
                done = self.decks_fetched + self.decks_skipped + self.decks_failed
                self.progress = min(100, round(done / self.decks_found * 100, 1))

    def increment(self, **kwargs):
        with self._lock:
            for key, value in kwargs.items():
                if hasattr(self, key):
                    setattr(self, key, getattr(self, key) + value)
            if self.decks_found:
                done = self.decks_fetched + self.decks_skipped + self.decks_failed
                self.progress = min(100, round(done / self.decks_found * 100, 1))

    def finish(self, message: str = "Finished"):
        with self._lock:
            self.running = False
            self.message = message
            self.finished_at = time.time()

    def to_dict(self):
        with self._lock:
            elapsed = int(time.time() - self.started_at) if self.started_at else 0
            return {
                "running": self.running,
                "mode": self.mode,
                "message": self.message,
                "tournaments_found": self.tournaments_found,
                "tournaments_done": self.tournaments_done,
                "decks_found": self.decks_found,
                "decks_fetched": self.decks_fetched,
                "decks_skipped": self.decks_skipped,
                "decks_failed": self.decks_failed,
                "progress": self.progress,
                "elapsed": f"{elapsed // 60}m {elapsed % 60}s",
            }


update_state = UpdateState()
_INDEX_PAGE_SIZE = 25  # the advertised default on both /tournaments and /tournaments/jp
_SOURCES = {'global': '/tournaments', 'jp': '/tournaments/jp'}
_HISTORY = 'limitless.history'


def _index_page(client, path, parse_func, page):
    jobs.checkpoint()
    # The site's `show` selector offers 25/50/100, NOT 'all'. Use the same
    # pagination as the public index and never follow arbitrary hrefs.
    html = client.get_text(path, params={'page': page} if page > 1 else {})
    rows = parse_func(html)
    ids = {t.get('tournament_id') for t in rows}
    if not rows or not all(ids) or len(ids) != len(rows):
        raise RuntimeError(f'Unexpected empty or repeated index {path} page {page}')
    has_next, last = parser.index_pagination(html, page)
    if has_next is None:
        has_next = len(rows) >= _INDEX_PAGE_SIZE
    return rows, page + 1 if has_next else 1, last


def _fetch_index_pages(
    client: LimitlessClient,
    path: str,
    parse_func: Callable[[str], list[dict]],
    max_pages: int = 1,
    start_page: int = 1,
    *, errors: list | None = None, enough=None,
) -> tuple[list[dict], int]:
    tournaments, seen = [], set()
    page = start_page
    for _ in range(max_pages):
        try:
            rows, after, _last = _index_page(client, path, parse_func, page)
            new = [t for t in rows if t['tournament_id'] not in seen]
            if not new:
                raise RuntimeError(f'Repeated index {path} page {page}')
        except jobs.Fenced:
            raise
        except Exception as exc:
            if errors is None:
                raise
            errors.append(f'{path} page {page}: {exc}')
            break
        tournaments.extend(new)
        seen.update(t['tournament_id'] for t in new)
        page = after
        if page == 1 or (enough and enough(tournaments)):
            break
    return tournaments, page


def _interleave_regions(by_region: dict[str, list[dict]], regions: list[str], start_offset: int = 0) -> list[dict]:
    ordered = regions[start_offset % len(regions):] + regions[:start_offset % len(regions)] if regions else []
    return [t for group in zip_longest(*(by_region.get(r, []) for r in ordered)) for t in group if t]


def _read_scan(namespace: str) -> tuple[dict, dict]:
    """Read only terminal, coordinator-owned state, including retries of the same slot.

    update_cursors advances on SUCCESS only. The immutable attempt summary is
    written in that *same* fenced transaction even for failed/partial batches.
    Keep the traversal bookmark separate from the success watermark: bad work
    remains failed and is retried on rotation, without pinning every later run.
    Never read a cancelled attempt or write the control tables here.
    """
    with jobs.coordinator().transaction(read_only=True) as conn:
        saved = {r['source']: r['next_page'] for r in _db.rows(conn,
            'SELECT source, next_page FROM update_cursors WHERE source LIKE %s', namespace + ':%')}
        row = _db.one(conn, '''SELECT a.summary_json, a.status FROM update_job_attempts a
            JOIN update_job_runs j ON j.run_id=a.run_id
            WHERE j.pipeline=%s AND j.scope='decks:limitless'
              AND a.status IN ('succeeded','no_change','partial','failed') AND a.summary_json LIKE %s
            ORDER BY a.finished_at DESC, a.epoch DESC LIMIT 1''', namespace, '%"limitless_scan":%')
    summary = json.loads(row['summary_json']) if row else {}
    scan = summary.get('limitless_scan', {})
    if any(not 1 <= page <= 2147483647 for page in saved.values()):
        raise ValueError('Invalid Limitless page cursor')
    if row and row['status'] in jobs.SUCCESS:
        # A missing/reset success cursor invalidates the corresponding page cache.
        for region in _SOURCES:
            key = f'{namespace}:{region}'
            if region in scan and key in summary['cursors'] and scan[region]['page'] != saved.get(key):
                del scan[region]
        if f'{namespace}:region_turn' in summary['cursors']:
            scan.pop('turn', None)
    scan.setdefault('turn', saved.get(f'{namespace}:region_turn', 1))
    return saved, scan


def _index_parser(region):
    return parser.parse_jp_tournament_index if region == 'jp' else parser.parse_global_tournament_index


def _fetch_indexes(client, regions, max_pages_per_region=None, *, cursors_out=None, errors=None,
                   enough=None) -> list[dict]:
    by_region = {}
    for region in regions:
        rows, after = _fetch_index_pages(client, _SOURCES[region], _index_parser(region),
                                        max_pages=max_pages_per_region or 1, errors=errors, enough=enough)
        by_region[region] = rows
        if cursors_out is not None and rows:
            cursors_out[f'limitless:{region}'] = after
    return _interleave_regions(by_region, regions)


def _tournament_needs_work(cursor, tournament_id: str, stale_hours: int, include_bling: bool) -> int:
    """New details outrank holes, which outrank an ordinary TTL refresh."""
    conn = getattr(cursor, 'connection', None)
    if not isinstance(getattr(conn, 'server_version', None), int) and not isinstance(conn, sqlite3.Connection):
        return 4
    cursor.execute("SELECT raw_html IS NOT NULL AND raw_html<>'' AS synced FROM limitless_tournaments "
                   "WHERE tournament_id=%s", (tournament_id,))
    if not (cursor.fetchone() or {}).get('synced'):
        return 4
    cursor.execute('''SELECT DISTINCT deck_id FROM limitless_tournament_deck_entries
                      WHERE tournament_id=%s AND is_active''', (tournament_id,))
    ids = [r['deck_id'] for r in cursor.fetchall() if r['deck_id']]
    return max(deck_work(cursor, ids, stale_hours, include_bling).values(), default=4)


def _region_target(total, per_region):
    return min((cap for cap in (total, per_region) if cap), default=None)


def refresh_indexes(regions: list[str] | None = None, max_tournaments: int | None = None,
                    client: LimitlessClient | None = None,
                    max_pages_per_region: int | None = None,
                    max_tournaments_per_region: int | None = None) -> dict:
    if client is None:
        with closing(LimitlessClient()) as owned:
            return refresh_indexes(regions, max_tournaments, owned, max_pages_per_region, max_tournaments_per_region)
    errors = []
    regions = regions or list(_SOURCES)
    target = _region_target(max_tournaments, max_tournaments_per_region)
    rows = _fetch_indexes(client, regions, max_pages_per_region, errors=errors,
                          enough=lambda rows: target and len(rows) >= target)
    grouped = {r: [t for t in rows if t['source_region'] == r][:target] for r in regions}
    tournaments = _interleave_regions(grouped, regions)[:max_tournaments]
    if tournaments:
        with closing(database.get_db_connection()) as conn:
            cursor = conn.cursor()
            for tournament in tournaments:
                upsert_tournament(cursor, tournament)
            conn.commit()
    # The index-only route wraps the return value in jobs.result itself.
    if errors:
        raise RuntimeError('; '.join(errors))
    return {'tournaments': len(tournaments)}


def _validate_parsed_decklist(parsed: dict, expected_lang: str, expected_mode: str) -> dict:
    if not isinstance(parsed, dict):
        raise ValueError("Invalid parsed decklist")
    cards = parsed.get("cards")
    if not isinstance(cards, list) or not cards:
        raise ValueError("Empty decklist")
    lang = parsed.get("language", expected_lang)
    mode = parsed.get("mode", expected_mode)
    if lang != expected_lang or mode != expected_mode:
        raise ValueError(f"Mismatched decklist metadata: got {lang}/{mode}, expected {expected_lang}/{expected_mode}")
    total_cards = 0
    for order, card in enumerate(cards, 1):
        if not isinstance(card, dict):
            raise ValueError("Malformed card row")
        if (card.get('language', lang) != lang or card.get('mode', mode) != mode
                or card.get('line_order', order) != order):
            raise ValueError('Invalid card metadata or line order')
        count = card.get("count", 1)
        if not str(count).isdecimal():
            raise ValueError("Invalid card count")
        qty = int(count)
        if qty <= 0:
            raise ValueError(f"Non-positive card count: {qty}")
        name = str(card.get("card_name") or "").strip()
        if not name:
            raise ValueError("Missing card name")
        total_cards += qty
    if parsed.get('total_cards', total_cards) != total_cards:
        raise ValueError('Inconsistent parsed total')
    raw_text = parsed.get("raw_text") or parser.build_raw_text(cards)
    raw_hash = parsed.get("raw_hash") or hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    result = dict(parsed)
    result["language"] = expected_lang
    result["mode"] = expected_mode
    result["total_cards"] = total_cards
    result["raw_text"] = raw_text
    result["raw_hash"] = raw_hash
    return result


def _tournament_decks(client, tournament_id, index_entry):
    url = parser.tournament_url_from_id(tournament_id)
    html = client.get_text(url)
    parsed = parser.parse_tournament_detail(html, url)
    tournament, decks = parsed['tournament'], parsed['decks']
    if not decks or tournament.get('tournament_id') != tournament_id:
        raise RuntimeError('Unexpected empty or mismatched tournament')
    if index_entry:
        if tournament.get('date') and index_entry.get('date') and tournament['date'] != index_entry['date']:
            raise ValueError('Tournament date differs from index')
        for key in ('date', 'title', 'location', 'format', 'players'):
            if not tournament.get(key):
                tournament[key] = index_entry.get(key)
    if not all(d.get('deck_id') and d.get('tournament_id') == tournament_id for d in decks):
        raise ValueError('Malformed tournament entries')
    jobs.checkpoint()
    with closing(database.get_db_connection()) as conn:
        cursor = conn.cursor()
        upsert_tournament(cursor, tournament, raw_html=html)
        for deck in decks:
            upsert_deck_metadata(cursor, deck)
        summary = sync_tournament_entries(cursor, tournament_id, decks)
        conn.commit()
    return tournament, [d['deck_id'] for d in decks], summary['retired']


def update_tournament(tournament_id: str, include_bling: bool = False, stale_hours: int = 24,
                      max_decks: int | None = None, client: LimitlessClient | None = None,
                      *, use_tcgdex: bool = True, index_entry: dict | None = None,
                      continuation: dict | None = None) -> dict:
    if client is None:
        with closing(LimitlessClient()) as owned:
            return update_tournament(tournament_id, include_bling, stale_hours, max_decks, owned,
                                     use_tcgdex=use_tcgdex, index_entry=index_entry, continuation=continuation)
    # History resumes in the committed, ordered entry snapshot, not the shrinking
    # list of stale decks. This also works with stale_hours=0 and a broken first deck.
    offset = (continuation or {}).get('offset', 0)
    if offset:
        with closing(database.get_db_connection()) as conn:
            entries = [r['deck_id'] for r in _db.rows(conn, '''SELECT deck_id FROM limitless_tournament_deck_entries
                WHERE tournament_id=%s AND is_active ORDER BY entry_order''', tournament_id)]
        ids = list(dict.fromkeys(entries))
        if not 0 < offset < len(ids) or _digest(ids) != continuation['snapshot']:
            offset = 0  # changed underneath us: rescan safely instead of skipping rows
    if not offset:
        tournament, entries, retired = _tournament_decks(client, tournament_id, index_entry)
        ids = list(dict.fromkeys(entries))
    else:
        tournament, retired = index_entry, 0

    with closing(database.get_db_connection()) as conn:
        work = deck_work(conn.cursor(), ids[offset:], int(stale_hours or 0), include_bling)
    candidates = [i for i in range(offset, len(ids)) if work[ids[i]]]
    if continuation is None:
        candidates.sort(key=lambda i: -work[ids[i]])
    budget = int(max_decks) if max_decks else len(candidates)
    to_fetch = candidates[:budget]
    pending = len(candidates) - len(to_fetch)
    skipped = len(ids) - offset - len(candidates)
    fetched = failed = 0
    for i in to_fetch:
        jobs.checkpoint()
        try:
            detail = update_deck(ids[i], include_bling=include_bling, client=client, use_tcgdex=use_tcgdex)
            if not detail.get('success') or not detail.get('cards'):
                raise RuntimeError(detail.get('message') or 'Incomplete decklist')
            fetched += 1
        except jobs.Fenced:
            raise
        except Exception:
            failed += 1
            log_event('error', ids[i], 'Deck update failed', traceback.format_exc())

    # Unlike a manual tournament refresh, history plans exactly one bounded
    # slice. Only unattempted decks with a concrete continuation are deferred.
    resume, deferred = None, 0
    if continuation is not None and pending:
        resume = {'offset': candidates[budget], 'snapshot': _digest(ids)}
        skipped = resume['offset'] - offset - len(to_fetch)
        deferred, pending = pending, 0
    message = 'Tournament slice committed' if deferred else 'Tournament committed'
    result = jobs.result(
        updated=fetched, unchanged=skipped, failed=failed, pending=pending,
        message='Tournament incomplete' if failed or pending else message,
        tournament=tournament, entries=len(entries), retired_entries=retired,
        decks=len(to_fetch) + skipped + pending, fetched=fetched, skipped=skipped,
        resume=resume, deferred_decks=deferred,
    )
    return dict(result, failed=failed, pending=pending)


def _digest(ids):
    return hashlib.sha256(','.join(ids).encode()).hexdigest()


def update_deck(deck_id: str, include_bling: bool = False, client: LimitlessClient | None = None,
                *, use_tcgdex: bool = True) -> dict:
    """Atomic per-(deck, mode, language, generation) publisher (P0-12).

    - Fetches & validates JP and EN for each requested mode outside DB transactions.
    - Publishes a mode ONLY when both JP and EN succeed and have consistent card totals.
    - When one language fails or totals mismatch, keeps any existing published good version
      untouched, stages the partial payload, records the gap, does NOT advance fetched_at,
      and reports status='partial'.
    """
    if client is None:
        with closing(LimitlessClient()) as owned:
            return update_deck(deck_id, include_bling, owned, use_tcgdex=use_tcgdex)
    base_url = parser.deck_url_from_id(deck_id)
    modes = ('normal', 'bling') if include_bling else ('normal',)
    payloads = {}
    errors = {}
    for mode in modes:
        for language in ('jp', 'en'):
            jobs.checkpoint()
            params = {'lang': language}
            if mode == 'bling':
                params['mode'] = mode
            try:
                html = client.get_text(base_url, params=params)
                parsed = _validate_parsed_decklist(
                    parser.parse_decklist(html, language=language, mode=mode),
                    expected_lang=language,
                    expected_mode=mode,
                )
                payloads[(mode, language)] = parsed
            except jobs.Fenced:
                raise
            except Exception as exc:
                errors[(mode, language)] = str(exc)
                log_event('error', deck_id, f'Parse failed {language} {mode}', str(exc))
    if not payloads:
        raise RuntimeError('No cards parsed for ' + deck_id)

    if use_tcgdex:
        cards = []
        for (_, lang), parsed in payloads.items():
            for card in parsed['cards']:
                card['language'] = lang
                cards.append(card)
        prefetch_tcgdex(cards)

    # Determine per-mode publishability before touching published rows.
    publishable_modes = []
    partial_modes = {}
    for mode in modes:
        jp_data = payloads.get((mode, 'jp'))
        en_data = payloads.get((mode, 'en'))
        if jp_data and en_data:
            if jp_data['total_cards'] != en_data['total_cards']:
                partial_modes[mode] = (
                    f"count_mismatch:jp={jp_data['total_cards']},en={en_data['total_cards']}"
                )
            else:
                publishable_modes.append(mode)
        elif jp_data:
            partial_modes[mode] = f"missing_en:{errors.get((mode, 'en'), 'unavailable')}"
        elif en_data:
            partial_modes[mode] = f"missing_jp:{errors.get((mode, 'jp'), 'unavailable')}"
        else:
            partial_modes[mode] = 'missing_both'

    jobs.checkpoint()
    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError('Database unavailable')
    warnings = []
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO limitless_decks (deck_id, deck_url, source_region)
            VALUES (%s, %s, %s)
            ON CONFLICT (deck_id) DO UPDATE SET
                deck_url = COALESCE(NULLIF(limitless_decks.deck_url, ''), EXCLUDED.deck_url),
                source_region = COALESCE(NULLIF(limitless_decks.source_region, ''), EXCLUDED.source_region)
            """,
            (deck_id, base_url, 'jp' if str(deck_id).startswith('jp-') else 'global'),
        )

        for mode in publishable_modes:
            gen, map_warnings = publish_deck_mode(
                cursor,
                deck_id,
                mode,
                payloads[(mode, 'jp')],
                payloads[(mode, 'en')],
                save_fn=save_decklist,
                map_fn=create_mappings_for_deck,
            )
            warnings.extend(map_warnings)

        for mode, gap_reason in partial_modes.items():
            stage_decklist_gap(
                cursor,
                deck_id,
                mode,
                payloads.get((mode, 'jp')),
                payloads.get((mode, 'en')),
                gap_reason,
            )

        if len(publishable_modes) == len(modes):
            cursor.execute(
                "UPDATE limitless_decks SET fetched_at = CURRENT_TIMESTAMP WHERE deck_id = %s",
                (deck_id,),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        if conn:
            conn.close()

    for warning in warnings:
        log_event('warning', deck_id, 'Mapping skipped', warning)

    published_halves = 2 * len(publishable_modes)
    failed_halves = 2 * len(modes) - published_halves
    parsed_cards_total = sum(len(p['cards']) for p in payloads.values())
    if failed_halves:
        # Even if 0 modes published (e.g. only 1 language parsed), report 'partial' when at least one half parsed.
        updated_count = published_halves or len(payloads)
        missing_count = max(1, failed_halves) if published_halves else max(1, 2 * len(modes) - len(payloads))
        return jobs.result(
            updated=updated_count,
            failed=missing_count,
            deck_id=deck_id,
            cards=parsed_cards_total,
            published_modes=publishable_modes,
            gaps=partial_modes,
            message='Missing or inconsistent deck language/mode',
        )
    return jobs.result(
        updated=published_halves,
        failed=0,
        deck_id=deck_id,
        cards=parsed_cards_total,
        published_modes=publishable_modes,
        gaps={},
        message='Deck committed',
    )


def validated_options(options, *, batch=False):
    if not isinstance(options, dict):
        raise ValueError('Expected JSON object')
    opts = dict(options)
    opts['stale_hours'] = jobs.integer(opts.get('stale_hours', 24), 'stale_hours', 0, 87600)
    for key in ('max_decks', 'max_tournaments', 'max_index_pages_per_region', 'max_tournaments_per_region'):
        if opts.get(key) is not None:
            opts[key] = jobs.integer(opts[key], key, 1, 100 if key == 'max_index_pages_per_region' else 50000)
    regions = opts.get('regions', ['global', 'jp'])
    if not isinstance(regions, list) or not regions or any(r not in ('global', 'jp') for r in regions):
        raise ValueError('Invalid regions')
    opts['regions'] = list(dict.fromkeys(regions))
    opts['include_bling'] = parse_bool_flag(opts.get('include_bling'))
    # Name expansion may fan out to dozens of HTTP calls per card. Keep it
    # opt-in on bulk jobs; individual/manual deck lookups retain their default.
    opts['use_tcgdex'] = parse_bool_flag(opts.get('use_tcgdex'), default=not batch)
    mode = opts.setdefault('mode', 'daily')
    if not isinstance(mode, str) or not mode.isprintable() or not 1 <= len(mode) <= 32:
        raise ValueError('Invalid mode')
    return opts


class _Batch:
    def __init__(self, client, state, options):
        self.client = client
        self.state = state
        self.options = options
        self.errors = []
        self.failed_tournaments = []
        self.latest = {}
        self.pending = 0
        self.deferred = 0
        self.pages = {}

    def observe(self, region, rows):
        dates = [t['date'] for t in rows if t.get('date')]
        if dates:
            self.latest[region] = max(self.latest.get(region, ''), *dates)

    def tournament(self, entry, continuation=None):
        jobs.checkpoint()
        tid = entry['tournament_id']
        opts = self.options
        self.state.increment(tournaments_found=1)
        try:
            detail = update_tournament(tid, opts['include_bling'], opts['stale_hours'],
                                       opts.get('max_decks'), self.client, use_tcgdex=opts['use_tcgdex'],
                                       index_entry=entry, continuation=continuation)
            total, fetched, skipped, failed = (detail[k] for k in ('decks', 'fetched', 'skipped', 'failed'))
            if any(type(n) is not int or n < 0 for n in (total, fetched, skipped, failed)):
                raise ValueError('Invalid deck counts')
            missed = total - fetched - skipped - failed
            if (not total or missed < 0 or missed != detail.get('pending', missed) or
                    (detail.get('success') is False and not (missed or failed))):
                raise ValueError('Unreconciled tournament')
            resume, deferred = detail.get('resume'), detail.get('deferred_decks', 0)
            if resume or deferred:
                if (continuation is None or not resume or type(deferred) is not int or deferred < 1
                        or not 0 < resume['offset'] < detail['entries'] or not resume['snapshot']):
                    raise ValueError('Invalid deck continuation')
                self.deferred += deferred
            self.pending += missed
            if failed:
                self.failed_tournaments.append(tid)
            self.state.increment(tournaments_done=1, decks_found=total, decks_fetched=fetched,
                                 decks_skipped=skipped, decks_failed=failed)
            return resume
        except jobs.Fenced:
            raise
        except Exception as exc:
            self.failed_tournaments.append(tid)
            self.state.increment(tournaments_done=1, decks_found=1, decks_failed=1)
            log_event('error', tid, 'Tournament update failed', traceback.format_exc())
            self.state.update(message=f'{tid}: {exc}')
            return None

    def ranks(self, rows):
        # Close the read transaction before the next HTTP request, even when
        # searching past a fully fresh page for one remaining budget slot.
        if not rows:
            return {}
        with closing(database.get_db_connection()) as conn:
            cursor = conn.cursor()
            ranks = {}
            for row in rows:
                jobs.checkpoint()
                tid = row['tournament_id']
                ranks[tid] = _tournament_needs_work(cursor, tid, self.options['stale_hours'], self.options['include_bling'])
            return ranks

    def daily(self, regions, cursors, scan):
        opts = self.options
        target = _region_target(opts.get('max_tournaments'), opts.get('max_tournaments_per_region'))
        ranks = {}
        visited = set(scan.get('visited', []))

        def enough(rows):
            if not target:
                return False
            ranks.update(self.ranks([t for t in rows if t['tournament_id'] not in ranks]))
            return sum(bool(ranks[t['tournament_id']]) for t in rows if t['tournament_id'] not in visited) >= target

        rows = _fetch_indexes(self.client, regions, opts.get('max_index_pages_per_region'),
                              cursors_out=cursors, errors=self.errors, enough=enough)
        if not rows and not self.errors:
            raise RuntimeError('Unexpected empty Limitless index')
        ranks.update(self.ranks([t for t in rows if t['tournament_id'] not in ranks]))
        ranked = {r: [] for r in regions}
        for t in rows:
            region = t.get('source_region', regions[0])
            self.observe(region, [t])
            tid = t['tournament_id']
            if ranks[tid]:
                ranked[region].append((ranks[tid], t))
        # Under a shared cap, even a permanently broken newest event must let
        # the other events through before taking the first slot again.
        if all(tid in visited for tid, rank in ranks.items() if rank):
            visited.clear()
        for region, items in ranked.items():
            ranked[region] = [(-1 if t['tournament_id'] in visited else rank, t) for rank, t in items]
        # Keep source order within priorities. Neither cap can consume fresh rows.
        per_region = opts.get('max_tournaments_per_region')
        queues = {r: sorted(items, key=lambda x: (x[0], x[1].get('date') or ''), reverse=True)[:per_region]
                  for r, items in ranked.items()}
        ordered = _interleave_regions(queues, regions)
        # Do not spend a shared last slot refreshing old decks ahead of an
        # unseen event in the other region. Equal priorities retain round robin.
        ordered.sort(key=lambda item: (item[0] == 4, item[0] > 0), reverse=True)
        for _, t in ordered[:opts.get('max_tournaments')]:
            self.tournament(t)
            visited.add(t['tournament_id'])
        scan['visited'] = sorted(visited.intersection(ranks))

    def _history_page(self, region, current):
        path, page = _SOURCES[region], current['page']
        self.pages.setdefault(region, []).append(page)
        if page == 1:
            current.pop('fingerprint', None)  # never compare across two sweeps
        try:
            rows, after, last = _index_page(self.client, path, _index_parser(region), page)
            fingerprint = _digest(sorted(t['tournament_id'] for t in rows))
            if page > 1 and current.get('fingerprint') == fingerprint:
                raise ValueError('Repeated previous index page')
            if page > 1 and after == 1 and last is None and page < (current.get('last') or 1):
                raise ValueError('Pagination ended before the advertised last page')
        except jobs.Fenced:
            raise
        except Exception as exc:
            self.errors.append(f'{path} page {page}: {exc}')
            # A failed page is not EOF. Visit its successor and retry the hole
            # on the next sweep. Without a known bound probe just one page ahead.
            last = current.get('last')
            wrap = page > 1 and (page >= last if last else current.get('probe'))
            current.update(page=1 if wrap else page + 1, probe=not wrap)
            return False
        if page == 1:
            self.observe(region, rows)
        # Freeze only a single page of public IDs and index metadata per region.
        # New rows on page one cannot shift an unprocessed tail out of the batch.
        fields = ('tournament_id', 'date', 'format', 'title', 'location', 'players')
        current.update(after=after, last=last, fingerprint=fingerprint, probe=False,
                       queue=[{k: row[k] for k in fields if k in row} for row in rows])
        return True

    def _history_region(self, region, current):
        """Yield after each paid tournament or page. One slice per event per batch."""
        opts = self.options
        remaining = opts.get('max_tournaments_per_region') or opts.get('max_tournaments') or 2
        seen = set()
        for _ in range(opts.get('max_index_pages_per_region') or 1):
            jobs.checkpoint()
            if not current.get('queue') and not self._history_page(region, current):
                return
            queue = current['queue']
            ranks = self.ranks([t for t in queue if 'resume' not in t])
            queue[:] = [t for t in queue if t['tournament_id'] not in seen and
                        ('resume' in t or ranks[t['tournament_id']])]
            for _ in range(len(queue)):
                entry = queue[0]
                tid = entry['tournament_id']
                seen.add(tid)
                resume = self.tournament(entry, entry.get('resume', {}))
                queue.pop(0)
                if resume:
                    # Let smaller events through while a large event drains.
                    queue.append(dict(entry, resume=resume))
                if not queue:
                    current['page'] = current['after']
                remaining -= 1
                yield tid
                if not remaining:
                    return
            if queue:
                return
            current['page'] = current['after']
            if current['page'] == 1:
                return
            # Even a fully fresh page should give the other region a turn.
            yield current['page']

    def history(self, regions, saved, scan, cursors):
        streams = []
        for region in regions:
            key = f'{_HISTORY}:{region}'
            current = scan.setdefault(region, {'page': saved.get(key, 1)})
            streams.append(self._history_region(region, current))
        budget = self.options.get('max_tournaments')
        while streams and (budget is None or self.state.tournaments_done < budget):
            stream = streams.pop(0)
            if next(stream, None) is not None:
                streams.append(stream)
        for region in regions:
            cursors[f'{_HISTORY}:{region}'] = scan[region]['page']


def _run_update(options: dict, *, history=False):
    global update_state
    state = UpdateState()
    state.reset(options['mode'])
    if not history:
        update_state = state
    message = 'Limitless update failed'
    namespace = _HISTORY if history else 'limitless'
    try:
        saved, scan = _read_scan(namespace)
        regions = options['regions']
        turn = (scan['turn'] - 1) % len(regions)
        regions = regions[turn:] + regions[:turn]
        cursors = {}
        if len(regions) > 1:
            scan['turn'] = (turn + 1) % len(regions) + 1
            cursors[f'{namespace}:region_turn'] = scan['turn']
        with closing(LimitlessClient()) as client:
            batch = _Batch(client, state, options)
            if history:
                batch.history(regions, saved, scan, cursors)
            else:
                batch.daily(regions, cursors, scan)
        jobs.checkpoint()
        failed = state.decks_failed + len(batch.errors)
        if failed or batch.pending:
            message = 'Limitless incomplete' + (': ' + '; '.join(batch.errors) if batch.errors else '')
        elif history:
            message = f'Limitless history batch finished; {batch.deferred} decks deferred'
        else:
            message = 'Limitless update finished'
    finally:
        state.finish(message)
    res = jobs.result(updated=state.decks_fetched, unchanged=state.decks_skipped,
                      failed=failed, pending=batch.pending, message=message)
    return {**state.to_dict(), **res, 'cursors': cursors if res['success'] else {},
            'limitless_scan': scan, 'index_errors': batch.errors, 'index_latest_dates': batch.latest,
            'history_pages': batch.pages, 'deferred_decks': batch.deferred,
            'failed_tournaments': batch.failed_tournaments}


def start_update(options=None, *, background=True, **claim):
    options = validated_options({} if options is None else options, batch=True)
    return jobs.run('limitless', 'decks:limitless', lambda: _run_update(options),
                    background=background, params=options, **claim)


def start_history_batch(options=None, *, background=True, **claim):
    """One restartable history slice; no separate worker, lock or scheduler."""
    opts = validated_options({} if options is None else options, batch=True)
    if not options or 'mode' not in options:
        opts['mode'] = 'history'
    if not opts.get('max_decks'):
        opts['max_decks'] = 10
    return jobs.run('limitless.history', 'decks:limitless', lambda: _run_update(opts, history=True),
                    background=background, params=opts, **claim)


def get_status() -> dict:
    return dict(update_state.to_dict(), logs=recent_logs(20))
