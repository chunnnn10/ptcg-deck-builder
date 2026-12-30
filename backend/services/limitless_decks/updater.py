from __future__ import annotations

from contextlib import closing
import hashlib
import sqlite3
import threading
import time
import traceback
from collections.abc import Callable

import database
from services import update_jobs as jobs
from services.card_identity import _db
from services.deck_persistence import parse_bool_flag

from .client import LimitlessClient
from . import parser
from .repository import (
    create_mappings_for_deck,
    deck_needs_fetch,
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
    start_page: int = 1,
) -> tuple[list[dict], int]:
    tournaments = []
    seen_ids = set()
    next_cursor_page = 1
    for offset in range(max_pages):
        page = start_page + offset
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
            if page == 1 or start_page == 1:
                raise RuntimeError(f'Unexpected empty or repeated index {path} page {page}')
            # Wrapped past the last page when resuming from a cursor: reset cursor to page 1.
            next_cursor_page = 1
            break
        has_next = parser.has_next_index_page(html, page)
        if has_next is False:
            next_cursor_page = 1
            break
        if has_next is None and len(page_tournaments) < _INDEX_PAGE_SIZE:
            next_cursor_page = 1
            break
        next_cursor_page = page + 1
    else:
        log_event(
            "warning",
            path,
            f"Stopped Limitless index scan at {max_pages} pages",
            "Increase _MAX_INDEX_PAGES_PER_REGION if Limitless adds more pages.",
        )
    return tournaments, next_cursor_page


def _limit_region_tournaments(tournaments: list[dict], max_tournaments: int | None) -> list[dict]:
    if not max_tournaments:
        return tournaments
    return tournaments[:max_tournaments]


def _interleave_regions(by_region: dict[str, list[dict]], regions: list[str], start_offset: int = 0) -> list[dict]:
    """Round-robin interleave regions so JP is never starved by global when max_tournaments is set."""
    ordered_regions = regions[start_offset % len(regions):] + regions[:start_offset % len(regions)] if regions else []
    queues = {region: list(by_region.get(region) or []) for region in ordered_regions}
    result = []
    idx = 0
    while any(queues.values()):
        region = ordered_regions[idx % len(ordered_regions)]
        if queues[region]:
            result.append(queues[region].pop(0))
        idx += 1
    return result


def _read_region_cursors(regions: list[str]) -> dict[str, int]:
    cursors = {f'limitless:{r}': 1 for r in regions}
    cursors['limitless:region_turn'] = 1
    conn = None
    try:
        conn = database.get_db_connection()
        if not conn or not _db.has_table(conn, 'update_cursors'):
            return cursors
        cur = conn.cursor()
        cur.execute("SELECT source, next_page FROM update_cursors WHERE source LIKE 'limitless:%'")
        for row in cur.fetchall():
            cursors[row['source']] = max(1, int(row['next_page'] or 1))
    except Exception:
        pass
    finally:
        if conn:
            conn.close()
    return cursors


def _fetch_indexes(
    client: LimitlessClient,
    regions: list[str],
    max_pages_per_region: int | None = None,
    max_tournaments_per_region: int | None = None,
    *,
    cursors_out: dict[str, int] | None = None,
) -> list[dict]:
    max_pages = _positive_int(max_pages_per_region, _MAX_INDEX_PAGES_PER_REGION)
    max_tournaments = _positive_int(max_tournaments_per_region)
    saved_cursors = _read_region_cursors(regions)
    by_region: dict[str, list[dict]] = {}
    new_cursors: dict[str, int] = {}

    if "global" in regions:
        region_tournaments, next_page = _fetch_index_pages(
            client,
            "/tournaments",
            parser.parse_global_tournament_index,
            max_pages=max_pages,
        )
        if not region_tournaments:
            raise RuntimeError("Unexpected empty Limitless tournament index")
        by_region["global"] = _limit_region_tournaments(region_tournaments, max_tournaments)
        new_cursors["limitless:global"] = next_page
    if "jp" in regions:
        region_tournaments, next_page = _fetch_index_pages(
            client,
            "/tournaments/jp",
            parser.parse_jp_tournament_index,
            max_pages=max_pages,
        )
        if not region_tournaments:
            raise RuntimeError("Unexpected empty Limitless tournament index")
        by_region["jp"] = _limit_region_tournaments(region_tournaments, max_tournaments)
        new_cursors["limitless:jp"] = next_page

    turn = max(0, saved_cursors.get('limitless:region_turn', 1) - 1)
    if len(regions) > 1:
        new_cursors['limitless:region_turn'] = (turn + 1) % len(regions) + 1
    if cursors_out is not None:
        cursors_out.update(new_cursors)
    return _interleave_regions(by_region, regions, start_offset=turn)


def _tournament_needs_work(cursor, tournament_id: str, stale_hours: int, include_bling: bool) -> bool:
    conn = getattr(cursor, "connection", None)
    if not isinstance(getattr(conn, "server_version", None), int) and not isinstance(conn, sqlite3.Connection):
        return True
    cursor.execute(
        "SELECT raw_html FROM limitless_tournaments WHERE tournament_id = %s",
        (tournament_id,),
    )
    row = cursor.fetchone()
    if not isinstance(row, dict) or not row.get("raw_html"):
        return True
    try:
        has_active = 'is_active' in _db.columns(conn, 'limitless_tournament_deck_entries')
    except Exception:
        has_active = False
    active_sql = "AND is_active = TRUE" if has_active else ""
    cursor.execute(
        f"SELECT DISTINCT deck_id FROM limitless_tournament_deck_entries WHERE tournament_id = %s {active_sql}",
        (tournament_id,),
    )
    deck_ids = [r["deck_id"] for r in cursor.fetchall() if isinstance(r, dict) and r.get("deck_id")]
    if not deck_ids:
        cursor.execute("SELECT deck_id FROM limitless_decks WHERE tournament_id = %s", (tournament_id,))
        deck_ids = [r["deck_id"] for r in cursor.fetchall() if isinstance(r, dict) and r.get("deck_id")]
    if not deck_ids:
        return True
    for deck_id in deck_ids:
        if deck_needs_fetch(cursor, deck_id, stale_hours=stale_hours, include_bling=include_bling):
            return True
    return False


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
    for card in cards:
        if not isinstance(card, dict):
            raise ValueError("Malformed card row")
        count = card.get("count", 1)
        if isinstance(count, bool):
            raise ValueError("Invalid card count")
        try:
            qty = int(count)
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid card count") from exc
        if qty <= 0:
            raise ValueError(f"Non-positive card count: {qty}")
        name = str(card.get("card_name") or "").strip()
        if not name:
            raise ValueError("Missing card name")
        total_cards += qty
    raw_text = parsed.get("raw_text") or parser.build_raw_text(cards)
    raw_hash = parsed.get("raw_hash") or hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    result = dict(parsed)
    result["language"] = expected_lang
    result["mode"] = expected_mode
    result["total_cards"] = total_cards
    result["raw_text"] = raw_text
    result["raw_hash"] = raw_hash
    return result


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
        for deck in decks:
            upsert_deck_metadata(cursor, deck)
        entry_summary = sync_tournament_entries(cursor, tournament_id, decks)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    unique_decks = {}
    for deck in decks:
        unique_decks.setdefault(deck["deck_id"], deck)
    all_unique = list(unique_decks.values())

    # P1-15: Filter by freshness/missingness FIRST, then apply max_decks budget to stale/missing decks!
    stale_decks = []
    skipped = 0
    with closing(database.get_db_connection()) as conn:
        cursor = conn.cursor()
        for deck in all_unique:
            if deck_needs_fetch(cursor, deck["deck_id"], stale_hours=stale_hours, include_bling=include_bling):
                stale_decks.append(deck)
            else:
                skipped += 1

    budget = max_decks if max_decks is not None else len(stale_decks)
    to_fetch = stale_decks[:budget]
    pending = max(0, len(stale_decks) - len(to_fetch))

    fetched = failed = 0
    for deck in to_fetch:
        jobs.checkpoint()
        try:
            detail = update_deck(deck["deck_id"], include_bling=include_bling, client=client, use_tcgdex=use_tcgdex)
            if not detail.get('success') or not detail.get('cards'):
                raise RuntimeError(detail.get('message') or 'Incomplete decklist')
            fetched += 1
        except jobs.Fenced:
            raise
        except Exception:
            failed += 1
            log_event("error", deck["deck_id"], "Deck update failed", traceback.format_exc())

    return dict(
        jobs.result(
            updated=fetched,
            unchanged=skipped,
            failed=failed,
            pending=pending,
            planned=len(all_unique),
            message='Tournament incomplete' if failed or pending else 'Tournament committed',
        ),
        tournament=tournament,
        entries=len(decks),
        retired_entries=entry_summary.get("retired", 0),
        decks=len(all_unique),
        fetched=fetched,
        skipped=skipped,
        failed=failed,
        pending=pending,
    )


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

    conn = database.get_db_connection()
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
    update_state = state
    pending = 0
    cursors = {}
    message = 'Limitless update failed'
    try:
        with closing(LimitlessClient()) as client:
            all_tournaments = _fetch_indexes(
                client,
                options['regions'],
                options.get('max_index_pages_per_region'),
                options.get('max_tournaments_per_region'),
                cursors_out=cursors,
            )
            if not all_tournaments:
                raise RuntimeError('Unexpected empty Limitless index')

            with closing(database.get_db_connection()) as conn:
                cursor = conn.cursor()
                for tournament in all_tournaments:
                    upsert_tournament(cursor, tournament)
                conn.commit()
                # P1-15: Filter tournaments needing work BEFORE applying max_tournaments budget!
                needing = [
                    t for t in all_tournaments
                    if _tournament_needs_work(cursor, t['tournament_id'], options['stale_hours'], options['include_bling'])
                ]

            budget = options.get('max_tournaments')
            tournaments = needing[:budget] if budget else needing
            state.update(tournaments_found=len(tournaments))

            for tournament in tournaments:
                jobs.checkpoint()
                try:
                    detail = update_tournament(
                        tournament['tournament_id'],
                        options['include_bling'],
                        options['stale_hours'],
                        options.get('max_decks'),
                        client,
                        use_tcgdex=options['use_tcgdex'],
                    )
                    missed = detail['decks'] - detail['fetched'] - detail['skipped'] - detail['failed']
                    if (not detail['decks'] or missed < 0 or
                            (detail.get('success') is False and not (missed or detail['failed']))):
                        raise ValueError('Invalid deck counts')
                    pending += missed
                    state.increment(
                        tournaments_done=1,
                        decks_found=detail['decks'],
                        decks_fetched=detail['fetched'],
                        decks_skipped=detail['skipped'],
                        decks_failed=detail['failed'],
                    )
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
    res = jobs.result(
        updated=state.decks_fetched,
        unchanged=state.decks_skipped,
        failed=state.decks_failed,
        pending=pending,
        planned=state.decks_found,
        message=message,
    )
    return {**state.to_dict(), **res, 'cursors': cursors if res['success'] else {}}


def start_update(options=None, *, background=True, **claim):
    options = validated_options({} if options is None else options)
    return jobs.run('limitless', 'decks:limitless', lambda: _run_update(options),
                    background=background, params=options, **claim)


def get_status() -> dict:
    return dict(update_state.to_dict(), logs=recent_logs(20))
