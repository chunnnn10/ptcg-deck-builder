from __future__ import annotations

from contextlib import closing
import threading
from services import update_jobs as jobs
import time
import traceback
from collections.abc import Callable

import database
from services.card_identity import _db
from services.deck_persistence import parse_bool_flag

from .client import LimitlessClient
from . import parser
from .repository import (
    create_mappings_for_deck,
    deck_needs_fetch,
    log_event,
    recent_logs,
    prefetch_tcgdex,
    save_decklist,
    upsert_deck_metadata,
    upsert_tournament_deck_entry,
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
            self.progress = 100 if self.decks_found else self.progress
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
_INDEX_PAGE_SIZE = 500
_MAX_INDEX_PAGES_PER_REGION = 100


def _positive_int(value, default: int | None = None) -> int | None:
    if value in (None, ""):
        return default
    try:
        parsed = int(value)
        return parsed if parsed > 0 else default
    except (TypeError, ValueError):
        return default


def _fetch_index_pages(
    client: LimitlessClient,
    path: str,
    parse_func: Callable[[str], list[dict]],
    max_pages: int = _MAX_INDEX_PAGES_PER_REGION,
) -> list[dict]:
    tournaments = []
    seen_ids = set()
    for page in range(1, max_pages + 1):
        params = {"show": "all"}
        if page > 1:
            params["page"] = page
        html = client.get_text(path, params=params)
        page_tournaments = parse_func(html)
        new_count = 0
        for tournament in page_tournaments:
            tournament_id = tournament.get("tournament_id")
            if not tournament_id or tournament_id in seen_ids:
                continue
            seen_ids.add(tournament_id)
            tournaments.append(tournament)
            new_count += 1
        if not page_tournaments or not new_count:
            raise RuntimeError(f'Unexpected empty or repeated index {path} page {page}')
        if len(page_tournaments) < _INDEX_PAGE_SIZE:
            break
    else:
        log_event(
            "warning",
            path,
            f"Stopped Limitless index scan at {max_pages} pages",
            "Increase _MAX_INDEX_PAGES_PER_REGION if Limitless adds more pages.",
        )
    return tournaments


def _limit_region_tournaments(tournaments: list[dict], max_tournaments: int | None) -> list[dict]:
    if not max_tournaments:
        return tournaments
    return tournaments[:max_tournaments]


def _fetch_indexes(
    client: LimitlessClient,
    regions: list[str],
    max_pages_per_region: int | None = None,
    max_tournaments_per_region: int | None = None,
) -> list[dict]:
    tournaments = []
    max_pages = _positive_int(max_pages_per_region, _MAX_INDEX_PAGES_PER_REGION)
    max_tournaments = _positive_int(max_tournaments_per_region)
    if "global" in regions:
        region_tournaments = _fetch_index_pages(
            client,
            "/tournaments",
            parser.parse_global_tournament_index,
            max_pages=max_pages,
        )
        if not region_tournaments:
            raise RuntimeError("Unexpected empty Limitless tournament index")
        tournaments.extend(_limit_region_tournaments(region_tournaments, max_tournaments))
    if "jp" in regions:
        region_tournaments = _fetch_index_pages(
            client,
            "/tournaments/jp",
            parser.parse_jp_tournament_index,
            max_pages=max_pages,
        )
        if not region_tournaments:
            raise RuntimeError("Unexpected empty Limitless tournament index")
        tournaments.extend(_limit_region_tournaments(region_tournaments, max_tournaments))
    return tournaments


def refresh_indexes(regions: list[str] | None = None, max_tournaments: int | None = None,
                    client: LimitlessClient | None = None,
                    max_pages_per_region: int | None = None,
                    max_tournaments_per_region: int | None = None) -> dict:
    if client is None:
        with closing(LimitlessClient()) as owned:
            return refresh_indexes(regions, max_tournaments, owned, max_pages_per_region, max_tournaments_per_region)
    regions = regions or ["global", "jp"]
    tournaments = _fetch_indexes(
        client,
        regions,
        max_pages_per_region=max_pages_per_region,
        max_tournaments_per_region=max_tournaments_per_region,
    )
    if max_tournaments:
        tournaments = tournaments[:int(max_tournaments)]
    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError("Database unavailable")
    try:
        cursor = conn.cursor()
        for tournament in tournaments:
            upsert_tournament(cursor, tournament)
        conn.commit()
        return {"tournaments": len(tournaments)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def update_tournament(tournament_id: str, include_bling: bool = False, stale_hours: int = 24,
                      max_decks: int | None = None, client: LimitlessClient | None = None,
                      *, use_tcgdex: bool = True) -> dict:
    if client is None:
        with closing(LimitlessClient()) as owned:
            return update_tournament(tournament_id, include_bling, stale_hours, max_decks, owned, use_tcgdex=use_tcgdex)
    stale_hours = int(stale_hours or 0)
    max_decks = int(max_decks) if max_decks else None
    url = parser.tournament_url_from_id(tournament_id)
    html = client.get_text(url)
    parsed = parser.parse_tournament_detail(html, url)
    tournament = parsed["tournament"]
    decks = parsed["decks"]
    if not decks:
        raise RuntimeError("Unexpected empty tournament")
    if tournament.get("tournament_id") and tournament["tournament_id"] != tournament_id:
        tournament_id = tournament["tournament_id"]

    conn = database.get_db_connection()
    if not conn:
        raise RuntimeError("Database unavailable")
    try:
        cursor = conn.cursor()
        upsert_tournament(cursor, tournament, raw_html=html)
        for entry_order, deck in enumerate(decks, start=1):
            upsert_deck_metadata(cursor, deck)
            upsert_tournament_deck_entry(cursor, deck, entry_order)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    unique_decks = {}
    for deck in decks:
        unique_decks.setdefault(deck["deck_id"], deck)
    decks_to_fetch = list(unique_decks.values())

    fetched = skipped = failed = 0
    for deck in decks_to_fetch[:max_decks or len(decks_to_fetch)]:
        jobs.checkpoint()
        try:
            with closing(database.get_db_connection()) as conn:
                if not deck_needs_fetch(conn.cursor(), deck["deck_id"], stale_hours=stale_hours,
                                        include_bling=include_bling):
                    skipped += 1
                    continue
            detail = update_deck(deck["deck_id"], include_bling=include_bling, client=client, use_tcgdex=use_tcgdex)
            if not detail.get('success') or not detail.get('cards'):
                raise RuntimeError('Incomplete decklist')
            fetched += 1
        except jobs.Fenced:
            raise
        except Exception:
            failed += 1
            log_event("error", deck["deck_id"], "Deck update failed", traceback.format_exc())
    pending = len(decks_to_fetch) - fetched - skipped - failed
    return dict(jobs.result(updated=fetched, unchanged=skipped, failed=failed, pending=pending,
                            message='Tournament incomplete' if failed or pending else 'Tournament committed'),
                tournament=tournament, entries=len(decks), decks=len(decks_to_fetch),
                fetched=fetched, skipped=skipped, failed=failed, pending=pending)


def update_deck(deck_id: str, include_bling: bool = False, client: LimitlessClient | None = None,
                *, use_tcgdex: bool = True) -> dict:
    if client is None:
        with closing(LimitlessClient()) as owned:
            return update_deck(deck_id, include_bling, owned, use_tcgdex=use_tcgdex)
    base_url = parser.deck_url_from_id(deck_id)
    modes = ('normal', 'bling') if include_bling else ('normal',)
    payloads = {}
    for mode in modes:
        for language in ('jp', 'en'):
            params = {'lang': language}
            if mode == 'bling':
                params['mode'] = mode
            try:
                html = client.get_text(base_url, params=params)
                parsed = parser.parse_decklist(html, language=language, mode=mode)
                if not parsed.get('cards'):
                    raise RuntimeError('Empty decklist')
                payloads[mode, language] = parsed
            except jobs.Fenced:
                raise
            except Exception as exc:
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
    conn = database.get_db_connection()
    warnings = []
    try:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO limitless_decks (deck_id, deck_url, source_region)
            VALUES (%s, %s, %s)
            ON CONFLICT (deck_id) DO UPDATE SET
                deck_url = COALESCE(limitless_decks.deck_url, EXCLUDED.deck_url),
                source_region = COALESCE(limitless_decks.source_region, EXCLUDED.source_region)
            """, (deck_id, base_url, 'jp' if str(deck_id).startswith('jp-') else 'global'))
        for parsed in payloads.values():
            save_decklist(cursor, deck_id, parsed)
        for mode in modes:
            if (mode, 'jp') in payloads and (mode, 'en') in payloads:
                try:
                    with _db.savepoint(conn):
                        create_mappings_for_deck(cursor, deck_id, mode)
                except Exception as exc:
                    warnings.append(str(exc))
        if len(payloads) != 2 * len(modes):
            # Never stamp a partial update as fresh: a retry must still fetch missing details.
            cursor.execute('UPDATE limitless_decks SET fetched_at=NULL WHERE deck_id=%s', (deck_id,))
        conn.commit()
    finally:
        if conn:
            conn.close()
    for warning in warnings:
        log_event('warning', deck_id, 'Mapping skipped', warning)
    missing = 2 * len(modes) - len(payloads)
    return jobs.result(updated=len(payloads), failed=missing, deck_id=deck_id,
                       cards=sum(len(p['cards']) for p in payloads.values()),
                       message='Missing deck language or mode' if missing else 'Deck committed')


def validated_options(options):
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
    opts['use_tcgdex'] = parse_bool_flag(opts.get('use_tcgdex'), default=True)
    mode = opts.setdefault('mode', 'daily')
    if not isinstance(mode, str) or not mode.isprintable() or not 1 <= len(mode) <= 32:
        raise ValueError('Invalid mode')
    return opts


def _run_update(options: dict):
    global update_state
    state = UpdateState()
    state.reset(options['mode'])
    update_state = state  # legacy progress only; no result ever read from the global
    pending = 0
    message = 'Limitless update failed'
    try:
        with closing(LimitlessClient()) as client:
            tournaments = _fetch_indexes(client, options['regions'], options.get('max_index_pages_per_region'),
                                         options.get('max_tournaments_per_region'))[:options.get('max_tournaments')]
            if not tournaments:
                raise RuntimeError('Unexpected empty Limitless index')
            state.update(tournaments_found=len(tournaments))
            with closing(database.get_db_connection()) as conn:
                cursor = conn.cursor()
                for tournament in tournaments:
                    upsert_tournament(cursor, tournament)
                conn.commit()
            for tournament in tournaments:
                jobs.checkpoint()
                try:
                    detail = update_tournament(tournament['tournament_id'], options['include_bling'],
                                               options['stale_hours'], options.get('max_decks'), client,
                                               use_tcgdex=options['use_tcgdex'])
                    missed = detail['decks'] - detail['fetched'] - detail['skipped'] - detail['failed']
                    if (not detail['decks'] or missed < 0 or
                            (detail.get('success') is False and not (missed or detail['failed']))):
                        raise ValueError('Invalid deck counts')
                    pending += missed
                    state.increment(tournaments_done=1, decks_found=detail['decks'], decks_fetched=detail['fetched'],
                                    decks_skipped=detail['skipped'], decks_failed=detail['failed'])
                except jobs.Fenced:
                    raise
                except Exception:
                    state.increment(tournaments_done=1, decks_found=1, decks_failed=1)
                    log_event('error', tournament.get('tournament_id'), 'Tournament update failed', traceback.format_exc())
        message = 'Limitless incomplete' if state.decks_failed or pending else 'Limitless update finished'
    except Exception as exc:
        state.increment(decks_found=1, decks_failed=1)
        message = str(exc)
    finally:
        state.finish(message)
    return {**state.to_dict(), **jobs.result(updated=state.decks_fetched, unchanged=state.decks_skipped,
            failed=state.decks_failed, pending=pending, planned=state.decks_found, message=message)}


def start_update(options=None, *, background=True, **claim):
    options = validated_options({} if options is None else options)
    return jobs.run('limitless', 'decks:limitless', lambda: _run_update(options),
                    background=background, params=options, **claim)


def get_status() -> dict:
    return dict(update_state.to_dict(), logs=recent_logs(20))
