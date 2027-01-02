"""Battle Arena server-authoritative API. Only the adapter at the end needs Flask.

When PostgreSQL (DATABASE_URL) is configured, match state persists in the shared
``battle_matches`` table with row-level + optimistic version locking so requests
can safely land on any Gunicorn worker and survive restarts. Without a database
(local tests / pure-stdlib sandbox), matches fall back to an in-memory store.
The unguessable match ID is the capability to play a local table, not a login.
Hotseat and bot exhibitions intentionally allow inspecting unfinished replays.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import wraps
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time

if __package__:
    from . import battle_engine as core
    from .battle_engine.catalog import OFFICIAL_TW_CARD_IMG_BASE, VERSION, resolve_image_urls
    from .services import deck_contract
else:  # gunicorn --chdir backend app:app
    import battle_engine as core
    from battle_engine.catalog import OFFICIAL_TW_CARD_IMG_BASE, VERSION, resolve_image_urls
    from services import deck_contract


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONTRACT_DIR = ROOT / 'data' / 'battle-contract' / VERSION
CONTRACT_DIRS = (
    DEFAULT_CONTRACT_DIR,
    *(base / 'outputs' / VERSION for base in (ROOT, ROOT.parent, ROOT.parent.parent)),
)
FIXTURE = ROOT / 'backend/eval/fixtures/real_cards.json'
DEMO_IDS = ('fire', 'water')
DEMO_DESCRIPTIONS = {
    'fire': '以「噴火龍ex」特性【煉獄支配】快速加速火能量，搭配「大比鳥ex」每回合音速搜索關鍵牌。',
    'water': '以「水君V」與「起源帕路奇亞VSTAR」展開水系節奏，搭配「密勒頓ex」與「皮卡丘ex」爆發輸出。',
}
DEMO_COVER_NAMES = {
    'fire': '噴火龍ex',
    'water': '水君V',
}
BOTS = {'pve': ('P2',), 'hotseat': (), 'bot_vs_bot': ('P1', 'P2'), 'solo_practice': ('P2',)}
MAX_STEPS = 200
MAX_COMMANDS = 1000
DEFAULT_MATCH_TTL_SECONDS = 21600  # 6 hours for active matches
DEFAULT_FINISHED_MATCH_TTL_SECONDS = 3600  # 1 hour after GAME_OVER (for replay export/verify)
_TW_IMG_RE = re.compile(r'tw\d+\.(?:png|jpg|jpeg|webp)$', re.I)


class BattleError(ValueError):
    """Domain error safe to display, with field-level details for deck imports."""

    def __init__(self, code: str, message: str, errors: list[dict] | None = None):
        super().__init__(message)
        self.code = code
        self.errors = errors or [{'code': code, 'message': message}]


def _manifest_signature(path: Path) -> tuple[int, int, int] | None:
    try:
        st = (path / 'cards-manifest.json').stat()
        return (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _contract_search_paths() -> list[Path]:
    configured = (os.environ.get('PTCG_BATTLE_CONTRACT_DIR') or '').strip()
    paths = ([Path(configured)] if configured else []) + list(CONTRACT_DIRS)
    return list(dict.fromkeys(paths))


def _load_contract_dir(path: Path) -> tuple[core.CardCatalog, tuple[list[core.DeckEntry], ...], dict]:
    sig = _manifest_signature(path)
    catalog = core.CardCatalog.from_contract_dir(path)
    decks = core.build_demo_decks(catalog)
    meta = {
        'source': 'contract',
        'is_fallback_fixture': False,
        'contract_path': path,
        'contract_sig': sig,
    }
    return catalog, decks, meta


def _load_cards() -> tuple[core.CardCatalog, tuple[list[core.DeckEntry], ...], dict, dict[Path, tuple[int, int, int]]]:
    logger = logging.getLogger(__name__)
    paths = _contract_search_paths()
    failed_sigs: dict[Path, tuple[int, int, int]] = {}
    for path in paths:
        if not path.is_dir():
            continue
        sig = _manifest_signature(path)
        try:
            catalog, decks, meta = _load_contract_dir(path)
            return catalog, decks, meta, failed_sigs
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            if sig is not None:
                failed_sigs[path] = sig
            logger.warning('Invalid battle contract: %s', path, exc_info=True)
    try:
        catalog = core.CardCatalog.from_real_cards_json(FIXTURE)
        decks = core.build_demo_decks(catalog)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BattleError('catalog_unavailable', '無法載入離線卡牌資料。') from exc
    checked = ', '.join(str(p) for p in paths) or '(none)'
    logger.warning(
        'No valid battle contract found (checked: %s); falling back to dev fixture %s '
        '(%d logical cards, %d printings). Decks with cards outside the fixture will fail '
        'with unknown_card. Run scripts/export_battle_contract.py or set PTCG_BATTLE_CONTRACT_DIR.',
        checked, FIXTURE, len(catalog.core), len(catalog.printings),
    )
    meta = {
        'source': 'dev_fixture',
        'is_fallback_fixture': True,
        'contract_path': None,
        'contract_sig': None,
    }
    return catalog, decks, meta, failed_sigs


# Phase 3A raises a fail-fast DeckValidationError. Report a localized error for
# each invalid side without forwarding untrusted text or internal exceptions.
_DECK_ERRORS = {
    'Expected exactly 60': ('deck_size', '牌組必須剛好有 60 張卡。'),
    'Maximum 4 copies': ('copy_limit', '除基本能量外，同名卡最多可放 4 張。'),
    'Maximum 1 ACE SPEC': ('ace_spec_limit', '每副牌組最多可放 1 張 ACE SPEC。'),
    'Deck needs a Basic': ('missing_basic', '至少要有 1 隻基礎寶可夢。'),
    'Invalid card count': ('invalid_count', '卡牌數量必須是 1 至 60 的整數。'),
    'Cannot parse deck line': ('invalid_line', '未能辨識牌組文字，請每行輸入「卡名 數量張」。'),
    'Expected a cards array': ('invalid_cards', 'cards 必須是卡牌物件陣列。'),
    'Printing does not match': ('printing_mismatch', '印刷版本與卡牌不符。'),
    'Conflicting card IDs': ('printing_mismatch', '卡牌編號與印刷版本不符。'),
    'Unresolved builder deck': ('unresolved_deck', '牌組有待核對的印刷或數量，請先在組牌器核對。'),
    'Unknown demo': ('unknown_demo', '找不到指定的示範牌組。'),
    'Invalid deck': ('invalid_deck', '請選擇一副示範牌組，或提供卡牌陣列或牌組文字。'),
}


def _steps(value) -> int:
    if type(value) is not int or not 1 <= value <= MAX_STEPS:
        raise BattleError('invalid_steps', f'AI 步數必須是 1 至 {MAX_STEPS} 的整數。')
    return value


def _auto_steps(data: dict, default: bool) -> int:
    auto = data.get('auto_step_bot', default)
    if type(auto) is not bool:
        raise BattleError('invalid_auto_step', '請以布林值指定是否自動執行 AI。')
    limit = _steps(data.get('max_bot_steps', 32))
    return limit if auto else 0


def _actor(state: core.MatchState) -> str | None:
    if state.phase == core.Phase.GAME_OVER:
        return None
    # Setup, promotion and attack effects can ask the non-turn player to act.
    return state.pending_prompt.player_id if state.pending_prompt else state.active_player


@dataclass
class _Match:
    mode: str
    state: core.MatchState
    auto_step_bot: bool
    engine: core.BattleEngine
    lock: threading.Lock = field(default_factory=threading.Lock)
    users: int = 0  # includes queued requests; don't evict a table in use


def _positive_int_env(name: str, default: int) -> int:
    raw = (os.environ.get(name) or '').strip()
    if not raw:
        return default
    try:
        value = int(raw)
        return value if value > 0 else default
    except ValueError:
        return default


def _is_db_configured() -> bool:
    """Check whether PostgreSQL is configured without eagerly importing psycopg2/database."""
    cfg_mod = sys.modules.get('config') or sys.modules.get('backend.config')
    if cfg_mod is not None:
        val = getattr(cfg_mod, 'DATABASE_URL', None)
        return isinstance(val, str) and bool(val.strip())
    return bool((os.environ.get('DATABASE_URL') or '').strip())


def _serialize_stored_state(state: core.MatchState) -> str:
    return json.dumps(core.serialize_state(state), ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _deserialize_stored_state(raw) -> core.MatchState:
    try:
        return core.deserialize_state(raw)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BattleError('not_found', '對局資料已失效或格式不相容，請開始新對局。') from exc


def _is_db_transient_error(exc: BaseException) -> bool:
    return type(exc).__name__ in ('OperationalError', 'InterfaceError')


class InMemoryMatchStore:
    """Process-local bounded LRU store for tests and database-free sandboxes."""

    kind = 'memory'

    def __init__(self, max_matches: int = 128):
        if type(max_matches) is not int or max_matches < 1:
            raise ValueError('max_matches must be positive')
        self.max_matches = max_matches
        self._matches: OrderedDict[str, _Match] = OrderedDict()
        self._lock = threading.Lock()

    def create(self, match: _Match) -> None:
        with self._lock:
            if len(self._matches) >= self.max_matches:
                # OrderedDict breaks ties by least recent access.
                idle = (key for key, m in self._matches.items() if not m.users)
                victim = min(idle, key=lambda k: self._matches[k].state.phase != core.Phase.GAME_OVER,
                             default=None)
                if victim is None:
                    raise BattleError('busy', '目前所有對局都在處理操作，請稍後再試。')
                del self._matches[victim]
            self._matches[match.state.match_id] = match

    @contextmanager
    def session(self, match_id: str, *, mutate: bool, engine_factory):
        del mutate, engine_factory
        with self._lock:
            match = self._matches.get(match_id)
            if not match:
                raise BattleError('not_found', '對局不存在或已過期，請開始新對局。')
            self._matches.move_to_end(match_id)
            match.users += 1
        try:
            with match.lock:
                orig_state = match.state
                try:
                    yield match
                except BaseException:
                    match.state = orig_state
                    raise
        finally:
            with self._lock:
                match.users -= 1


class PostgresMatchStore:
    """Cross-worker persistent match store backed by PostgreSQL ``battle_matches``."""

    kind = 'postgres'

    def __init__(self, conn_factory=None, *, ttl_seconds: int | None = None,
                 finished_ttl_seconds: int | None = None, sweep_interval_seconds: float = 60.0):
        self._conn_factory = conn_factory or _get_db_connection
        self._ttl_seconds = ttl_seconds
        self._finished_ttl_seconds = finished_ttl_seconds
        self._sweep_interval = max(0.0, float(sweep_interval_seconds))
        self._last_sweep = 0.0
        self._sweep_lock = threading.Lock()

    def _ttl_for(self, phase: core.Phase) -> int:
        if phase == core.Phase.GAME_OVER:
            return (self._finished_ttl_seconds if self._finished_ttl_seconds is not None
                    else _positive_int_env('PTCG_BATTLE_MATCH_FINISHED_TTL_SECONDS', DEFAULT_FINISHED_MATCH_TTL_SECONDS))
        return (self._ttl_seconds if self._ttl_seconds is not None
                else _positive_int_env('PTCG_BATTLE_MATCH_TTL_SECONDS', DEFAULT_MATCH_TTL_SECONDS))

    def _connect(self):
        conn = self._conn_factory()
        if not conn:
            raise BattleError('store_unavailable', '對局儲存服務暫時不可用，請稍後再試。')
        return conn

    def _maybe_sweep(self, cur) -> None:
        now = time.monotonic()
        with self._sweep_lock:
            if self._last_sweep and (now - self._last_sweep) < self._sweep_interval:
                return
            self._last_sweep = now
        cur.execute('DELETE FROM battle_matches WHERE expires_at <= CURRENT_TIMESTAMP')

    def create(self, match: _Match) -> None:
        payload = _serialize_stored_state(match.state)
        ttl = self._ttl_for(match.state.phase)
        version = len(match.state.command_log)
        conn = self._connect()
        try:
            cur = conn.cursor()
            self._maybe_sweep(cur)
            cur.execute(
                """
                INSERT INTO battle_matches (match_id, mode, auto_step_bot, version, phase, state_json, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, CURRENT_TIMESTAMP + (%s * INTERVAL '1 second'))
                """,
                (match.state.match_id, match.mode, bool(match.auto_step_bot), version,
                 match.state.phase.value, payload, ttl),
            )
            conn.commit()
        except BattleError:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            if _is_db_transient_error(exc):
                raise BattleError('store_unavailable', '對局儲存服務暫時不可用，請稍後再試。') from exc
            raise
        finally:
            try:
                conn.close()
            except Exception:
                pass

    @contextmanager
    def session(self, match_id: str, *, mutate: bool, engine_factory):
        conn = self._connect()
        if not mutate:
            try:
                cur = conn.cursor()
                cur.execute(
                    """
                    SELECT mode, auto_step_bot, version, phase, state_json,
                           EXTRACT(EPOCH FROM (expires_at - CURRENT_TIMESTAMP)) AS remaining_seconds
                    FROM battle_matches
                    WHERE match_id = %s AND expires_at > CURRENT_TIMESTAMP
                    """,
                    (match_id,),
                )
                row = cur.fetchone()
                if not row:
                    conn.rollback()
                    raise BattleError('not_found', '對局不存在或已過期，請開始新對局。')
                state = _deserialize_stored_state(row['state_json'])
                ttl = self._ttl_for(state.phase)
                remaining = row.get('remaining_seconds')
                if remaining is not None and float(remaining) < ttl * 0.5:
                    cur.execute(
                        """
                        UPDATE battle_matches
                        SET expires_at = CURRENT_TIMESTAMP + (%s * INTERVAL '1 second')
                        WHERE match_id = %s AND expires_at > CURRENT_TIMESTAMP
                        """,
                        (ttl, match_id),
                    )
                    conn.commit()
                else:
                    conn.rollback()
                match = _Match(str(row['mode']), state, bool(row['auto_step_bot']), engine_factory())
            except BattleError:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            except Exception as exc:
                try:
                    conn.rollback()
                except Exception:
                    pass
                if _is_db_transient_error(exc):
                    raise BattleError('store_unavailable', '對局儲存服務暫時不可用，請稍後再試。') from exc
                raise
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
            yield match
            return

        try:
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    SELECT mode, auto_step_bot, version, phase, state_json
                    FROM battle_matches
                    WHERE match_id = %s AND expires_at > CURRENT_TIMESTAMP
                    FOR UPDATE
                    """,
                    (match_id,),
                )
            except Exception as exc:
                if getattr(exc, 'pgcode', None) == '55P03':
                    raise BattleError('busy', '目前對局正在處理操作，請稍後再試。') from exc
                raise
            row = cur.fetchone()
            if not row:
                raise BattleError('not_found', '對局不存在或已過期，請開始新對局。')
            state = _deserialize_stored_state(row['state_json'])
            expected_version = int(row['version'])
            match = _Match(str(row['mode']), state, bool(row['auto_step_bot']), engine_factory())
            yield match
            new_version = len(match.state.command_log)
            ttl = self._ttl_for(match.state.phase)
            if new_version != expected_version or match.state is not state:
                payload = _serialize_stored_state(match.state)
                cur.execute(
                    """
                    UPDATE battle_matches
                    SET version = %s,
                        phase = %s,
                        state_json = %s::jsonb,
                        updated_at = CURRENT_TIMESTAMP,
                        expires_at = CURRENT_TIMESTAMP + (%s * INTERVAL '1 second')
                    WHERE match_id = %s AND version = %s
                    """,
                    (new_version, match.state.phase.value, payload, ttl, match_id, expected_version),
                )
                if cur.rowcount != 1:
                    raise BattleError('stale_version', '對局已更新，請重新整理牌桌。')
            else:
                cur.execute(
                    """
                    UPDATE battle_matches
                    SET updated_at = CURRENT_TIMESTAMP,
                        expires_at = CURRENT_TIMESTAMP + (%s * INTERVAL '1 second')
                    WHERE match_id = %s AND version = %s
                    """,
                    (ttl, match_id, expected_version),
                )
            conn.commit()
        except BattleError:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            if _is_db_transient_error(exc):
                raise BattleError('store_unavailable', '對局儲存服務暫時不可用，請稍後再試。') from exc
            raise
        finally:
            try:
                conn.close()
            except Exception:
                pass


class BattleMatchService:
    """JSON-in, JSON-out service. Each human + AI transition runs under a table lock."""

    def __init__(self, max_matches: int = 128, *, store=None):
        if type(max_matches) is not int or max_matches < 1:
            raise ValueError('max_matches must be positive')
        self.max_matches = max_matches
        self._explicit_store = store
        self._memory_store = store if isinstance(store, InMemoryMatchStore) else InMemoryMatchStore(max_matches)
        self._postgres_store = store if isinstance(store, PostgresMatchStore) else PostgresMatchStore()
        self._matches: OrderedDict[str, _Match] = self._memory_store._matches
        self._lock = self._memory_store._lock
        self._catalog_lock = threading.Lock()
        self._engine: core.BattleEngine | None = None
        self._demos: dict[str, list[core.DeckEntry]] = {}
        self._catalog_meta: dict = {}
        self._failed_reload_sigs: dict[Path, tuple[int, int, int]] = {}
        self.art_files: dict[str, Path] = {}

    def _active_store(self):
        if self._explicit_store is not None:
            return self._explicit_store
        mode = (os.environ.get('PTCG_BATTLE_MATCH_STORE') or 'auto').strip().casefold()
        if mode == 'memory':
            return self._memory_store
        if mode == 'postgres':
            return self._postgres_store
        return self._postgres_store if _is_db_configured() else self._memory_store

    @property
    def store_kind(self) -> str:
        return getattr(self._active_store(), 'kind', 'custom')

    def _mount_scans(self, catalog: core.CardCatalog) -> None:
        """Optional read-only library: trusted operator JSON {printing_id: absolute_path}.

        Only opt-in demo decks choose a mounted reprint with an identical logical
        key. Never substitute by name, or change a builder deck or replay's IDs.
        """
        raw = os.environ.get('PTCG_BATTLE_ART_FILES')
        if not raw:
            return
        try:
            library = json.loads(raw)
        except ValueError:
            library = None
        if not isinstance(library, dict):
            logging.getLogger(__name__).warning('Ignoring invalid PTCG_BATTLE_ART_FILES')
            return

        def local_scan(url: str) -> bool:
            return url.startswith('/images/') and (ROOT / 'data/images' / Path(url).name).is_file()

        preferred = {}
        for pid, filename in library.items():
            if not isinstance(filename, str) or pid not in catalog.printings:
                continue
            # Supplementary cards keep their catalog IDs, never invented set numbers.
            if re.fullmatch(r'tw:\d+', pid):
                stem = pid.replace(':', '')
            elif pid.startswith('demo:'):
                stem = 'supplement-' + pid.encode().hex()
            else:
                continue
            path = Path(filename)
            if (not path.is_absolute() or '\0' in filename or path.suffix.lower() not in ('.png', '.webp', '.jpg', '.jpeg')
                    or not path.is_file()):
                continue
            printing = catalog.get_printing(pid)
            local, remote = catalog.image_urls(pid)
            if local_scan(local):
                continue
            ref = stem + path.suffix.lower()
            self.art_files[ref] = path
            printing.update(image_url='/images/battle/' + ref, remote_image_url=remote)
            preferred.setdefault(printing['logical_card_key'], pid)
        for deck_id, deck in self._demos.items():
            entries = []
            for c in deck:
                local, _ = catalog.image_urls(c.printing_id)
                if local.startswith('/images/battle/') or local_scan(local):
                    entries.append(c)
                else:
                    pid = preferred.get(c.logical_card_key, c.printing_id)
                    entries.append(core.DeckEntry(c.logical_card_key, pid, c.count))
            self._demos[deck_id] = core.validate_deck(entries, catalog)

    def _apply_loaded(self, catalog: core.CardCatalog, decks: tuple[list[core.DeckEntry], ...], meta: dict) -> None:
        self._demos = dict(zip(DEMO_IDS, decks))
        self.art_files = {}
        self._mount_scans(catalog)
        self._catalog_meta = meta
        self._engine = core.BattleEngine(catalog)

    def _maybe_reload_catalog_locked(self) -> None:
        logger = logging.getLogger(__name__)
        meta = self._catalog_meta
        if meta.get('source') == 'contract':
            path = meta.get('contract_path')
            if path is None:
                return
            current_sig = _manifest_signature(path)
            if current_sig is None or current_sig == meta.get('contract_sig'):
                return
            if self._failed_reload_sigs.get(path) == current_sig:
                return
            try:
                catalog, decks, new_meta = _load_contract_dir(path)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                self._failed_reload_sigs[path] = current_sig
                logger.warning('Failed to reload updated battle contract at %s; keeping previous catalog',
                               path, exc_info=True)
                return
            self._failed_reload_sigs.pop(path, None)
            self._apply_loaded(catalog, decks, new_meta)
            logger.info('Reloaded battle contract from %s (%d logical cards, %d printings)',
                        path, len(catalog.core), len(catalog.printings))
            return

        # Currently on dev_fixture: upgrade automatically if a valid contract appears on disk.
        for path in _contract_search_paths():
            if not path.is_dir():
                continue
            current_sig = _manifest_signature(path)
            if current_sig is None or self._failed_reload_sigs.get(path) == current_sig:
                continue
            try:
                catalog, decks, new_meta = _load_contract_dir(path)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                self._failed_reload_sigs[path] = current_sig
                logger.warning('Invalid battle contract at %s; remaining on dev fixture',
                               path, exc_info=True)
                continue
            self._failed_reload_sigs.pop(path, None)
            self._apply_loaded(catalog, decks, new_meta)
            logger.info('Upgraded battle catalog from dev fixture to contract %s (%d logical cards, %d printings)',
                        path, len(catalog.core), len(catalog.printings))
            return

    def _ensure_engine_locked(self) -> core.BattleEngine:
        if self._engine is None:
            catalog, decks, meta, failed_sigs = _load_cards()
            self._failed_reload_sigs = failed_sigs
            self._apply_loaded(catalog, decks, meta)
        else:
            self._maybe_reload_catalog_locked()
        return self._engine

    def _snapshot_catalog(self) -> tuple[core.BattleEngine, dict[str, list[core.DeckEntry]], dict]:
        with self._catalog_lock:
            engine = self._ensure_engine_locked()
            return engine, dict(self._demos), dict(self._catalog_meta)

    @property
    def engine(self) -> core.BattleEngine:
        with self._catalog_lock:
            return self._ensure_engine_locked()

    @property
    def catalog_meta(self) -> dict:
        with self._catalog_lock:
            self._ensure_engine_locked()
            return dict(self._catalog_meta)

    def reload_catalog(self) -> dict:
        """Force reload of the battle catalog from disk (contract or dev fixture)."""
        with self._catalog_lock:
            catalog, decks, meta, failed_sigs = _load_cards()
            self._failed_reload_sigs = failed_sigs
            self._apply_loaded(catalog, decks, meta)
            return dict(self._catalog_meta)

    def _store(self, match: _Match) -> None:
        self._active_store().create(match)

    @contextmanager
    def _table(self, match_id: str, *, mutate: bool = True):
        with self._active_store().session(match_id, mutate=mutate,
                                          engine_factory=lambda: self._snapshot_catalog()[0]) as match:
            yield match

    def demo_decks(self) -> dict:
        engine, demos, meta = self._snapshot_catalog()
        catalog = engine.catalog
        decks = []
        for key, name in zip(DEMO_IDS, core.DEMO_DECK_NAMES):
            cards = []
            for entry in demos[key]:
                row = catalog.get_core(entry.logical_card_key)
                loc = catalog.get_locale(entry.logical_card_key)
                printing = catalog.get_printing(entry.printing_id)
                local_url, remote_url = catalog.image_urls(entry.printing_id)
                cards.append({
                    **entry.to_dict(),
                    'name': loc['name'],
                    'supertype': row['supertype'],
                    'subtype_label': loc.get('subtype_label', ''),
                    'types': list(row.get('types') or []),
                    'hp': row.get('hp', 0),
                    'image_url': local_url,
                    'remote_image_url': remote_url,
                    'set_code': printing.get('set_code') or '',
                    'set_number': printing.get('set_number') or '',
                    'is_synthetic': entry.printing_id.startswith('demo:') or not (local_url or remote_url),
                })
            cover_name = DEMO_COVER_NAMES.get(key, '')
            cover = next((c for c in cards if c['name'] == cover_name), None) or next(
                (c for c in cards if c['supertype'] == 'pokemon' and (c['image_url'] or c['remote_image_url'])),
                cards[0] if cards else {},
            )
            key_cards = sorted(
                (c for c in cards if c['supertype'] == 'pokemon'),
                key=lambda c: (bool(c['image_url'] or c['remote_image_url']), c['hp'], c['count']),
                reverse=True,
            )[:4]
            decks.append({
                'demo_id': key,
                'name': name,
                'description': DEMO_DESCRIPTIONS.get(key, ''),
                'cover_image_url': cover.get('image_url', ''),
                'cover_remote_image_url': cover.get('remote_image_url', ''),
                'key_cards': [
                    {
                        'name': c['name'], 'count': c['count'], 'hp': c['hp'], 'types': c['types'],
                        'image_url': c['image_url'], 'remote_image_url': c['remote_image_url'],
                    }
                    for c in key_cards
                ],
                'cards': cards,
                'card_count': sum(card['count'] for card in cards),
            })
        # Contract-only previews have no local card scans. Let the browser skip
        # known-missing sources without changing card IDs or replay data.
        art = {'local': (ROOT / 'data/images').is_dir(),
               'remote': os.environ.get('PTCG_BATTLE_REMOTE_ART', '1') != '0'}
        return {'decks': decks, 'art_sources': art, 'match_store': self.store_kind, 'catalog': {
            'schema_version': VERSION,
            'logical_card_count': len(catalog.core),
            'printing_count': len(catalog.printings),
            'source': meta.get('source', 'dev_fixture'),
            'is_fallback_fixture': bool(meta.get('is_fallback_fixture', False)),
        }}

    def _deck(self, spec: dict, catalog: core.CardCatalog, *,
              demos: dict[str, list[core.DeckEntry]] | None = None) -> list[core.DeckEntry]:
        if not isinstance(spec, dict) or len(spec.keys() & {'demo_id', 'cards', 'deck_text'}) != 1:
            raise core.DeckValidationError('Invalid deck')
        if 'demo_id' in spec:
            if spec['demo_id'] not in DEMO_IDS:
                raise core.DeckValidationError('Unknown demo')
            source_demos = self._demos if demos is None else demos
            return source_demos[spec['demo_id']]
        if 'deck_text' in spec:
            text = spec['deck_text']
            if not isinstance(text, str) or len(text) > 32768 or any(len(s) > 512 for s in text.splitlines()):
                raise core.DeckValidationError('Invalid deck')
            return core.adapt_deck_builder_payload(text, catalog)
        raw = spec['cards']
        if not isinstance(raw, (list, dict)) or spec.get('unresolved'):
            raise core.DeckValidationError('Invalid deck')
        if isinstance(raw, list) and len(raw) > 60:
            raise core.DeckValidationError('Expected exactly 60 cards')
        payload, _, invalid = _builder_payload(raw, catalog)
        if invalid:
            raise core.DeckValidationError('Unresolved builder deck')
        if isinstance(payload, list):
            cleaned = []
            for row in payload:
                # Only the legacy card_id-only format allowed a known name to
                # rescue an obsolete local ID. Never drop an explicit printing.
                if (row.get('card_id') not in (None, '') and not row.get('printingId')
                        and not row.get('printing_id') and not row.get('card') and row.get('name')):
                    try:
                        catalog.printing_for_legacy(row['card_id'])
                    except KeyError:
                        if catalog.keys_named(row['name']):
                            row = dict(row)
                            row.pop('card_id')
                cleaned.append(row)
            payload = {'cards': cleaned}
        return core.adapt_deck_builder_payload(payload, catalog)

    def _decks(self, data: dict, catalog: core.CardCatalog, *,
               demos: dict[str, list[core.DeckEntry]] | None = None,
               is_fallback_fixture: bool = False) -> list[list[core.DeckEntry]]:
        decks, errors = [], []
        for i, default in enumerate(DEMO_IDS, 1):
            field_name = f'deck{i}'
            try:
                decks.append(self._deck(data.get(field_name, {'demo_id': default}), catalog, demos=demos))
            except ValueError as exc:
                unknown_msg = (
                    '找不到卡牌，請檢查卡名、編號及離線卡池（目前僅載入開發測試卡池，尚未匯出完整資料庫卡池）。'
                    if is_fallback_fixture else '找不到卡牌，請檢查卡名、編號及離線卡池。'
                )
                code, message = next((detail for prefix, detail in _DECK_ERRORS.items()
                                      if str(exc).startswith(prefix)),
                                     ('unknown_card', unknown_msg))
                if code == 'copy_limit':
                    message = f'「{str(exc).partition(": ")[2]}」超過同名卡 4 張上限。'
                errors.append({'field': field_name, 'code': code, 'message': message})
        if errors:
            raise BattleError('deck_validation', '牌組驗證失敗。', errors)
        return decks

    def _response(self, match: _Match, viewer=None, *, event_start=None, steps=0) -> dict:
        mode, state = match.mode, match.state
        if viewer is None:
            viewer = 'spectator' if mode == 'bot_vs_bot' else 'P1'
        if viewer not in ('P1', 'P2', 'spectator'):
            raise BattleError('invalid_viewer', '請選擇 P1、P2 或觀戰視角。')
        if mode in ('pve', 'solo_practice') and viewer == 'P2':
            raise BattleError('forbidden', '對戰 AI 時不可查看對手視角。')
        player_id = None if viewer == 'spectator' else viewer
        view = match.engine.project_view(state, player_id)
        actions = view.pop('legal_actions')
        actor = _actor(state)
        result = {'match_id': state.match_id, 'mode': mode, 'viewer_player_id': player_id,
                  'view': view, 'legal_actions': [] if player_id in BOTS[mode] else actions,
                  'status': {'phase': view['phase'], 'turn_number': view['turn_number'],
                             'waiting_for': actor, 'bot_pending': actor in BOTS[mode],
                             'winner': view['winner'], 'win_reason': view['win_reason']}}
        if event_start is not None:
            # Never return a raw event, bot command, or another player's prompt.
            result.update(events=view['event_log'][event_start:], bot_steps=steps)
        return result

    def _advance(self, match: _Match, state: core.MatchState, limit: int, viewer=None) -> dict:
        start = len(match.state.event_log)
        steps = 0
        engine = match.engine
        while steps < limit and (pid := _actor(state)) in BOTS[match.mode]:
            if match.mode == 'solo_practice' and not state.pending_prompt and state.phase == core.Phase.MAIN:
                command = {'type': 'PASS_TURN'}
            else:
                command = core.choose_bot_command(engine, state, pid)
            if command is None:
                break
            if len(state.command_log) >= MAX_COMMANDS:
                raise BattleError('command_limit', '對局已達操作上限，請開始新對局。')
            state = engine.apply_command(state, pid, command)
            steps += 1
        match.state = state
        return self._response(match, viewer, event_start=start, steps=steps)

    def create_match(self, data: dict) -> dict:
        """deck1 / deck2 each take one of demo_id, cards or deck_text."""
        mode = data.get('mode', 'pve')
        if not isinstance(mode, str) or mode not in BOTS:
            raise BattleError('invalid_mode', '不支援這個對戰模式。')
        first = data.get('first_player', 'P1')
        if first not in ('P1', 'P2'):
            raise BattleError('invalid_player', '先攻玩家必須是 P1 或 P2。')
        seed = data.get('seed', secrets.randbits(32))
        if type(seed) is not int or abs(seed) >= 2**53:
            raise BattleError('invalid_seed', '隨機種子必須是 JavaScript 可準確表示的整數。')
        limit = _auto_steps(data, True)
        engine, demos, meta = self._snapshot_catalog()
        decks = self._decks(
            data, engine.catalog, demos=demos,
            is_fallback_fixture=bool(meta.get('is_fallback_fixture', False)),
        )
        if mode == 'solo_practice':
            names = ('玩家 1', '訓練假人')
        else:
            names = tuple(f'電腦 {i}' if f'P{i}' in BOTS[mode] else f'玩家 {i}' for i in (1, 2))
        state = engine.create_match(*decks, seed=seed, match_id=secrets.token_urlsafe(18),
                                    first_player=first, player_names=names)
        match = _Match(mode, state, bool(limit), engine)
        result = self._advance(match, state, limit if mode in ('pve', 'solo_practice') else 0)
        self._store(match)
        return result

    def get_match(self, match_id: str, viewer=None) -> dict:
        with self._table(match_id, mutate=False) as match:
            return self._response(match, viewer)

    def apply_action(self, match_id: str, data: dict) -> dict:
        with self._table(match_id, mutate=True) as match:
            player = data.get('player_id')
            if player not in ('P1', 'P2'):
                raise BattleError('invalid_player', '請指定行動玩家 P1 或 P2。')
            if player in BOTS[match.mode]:
                raise BattleError('forbidden', '不能代替 AI 行動。')
            limit = _auto_steps(data, match.auto_step_bot)
            if 'version' in data and (type(data['version']) is not int or data['version'] != len(match.state.command_log)):
                raise BattleError('stale_version', '對局已更新，請重新整理牌桌。')
            if len(match.state.command_log) >= MAX_COMMANDS:
                raise BattleError('command_limit', '對局已達操作上限，請開始新對局。')
            try:
                state = match.engine.apply_command(match.state, player, data.get('command'))
            except core.RuleError as exc:
                raise BattleError('illegal_action', '不合法的操作，請檢查行動、選項或所需能量。') from exc
            return self._advance(match, state, limit if match.mode in ('pve', 'solo_practice') else 0, player)

    def bot_step(self, match_id: str, data: dict) -> dict:
        with self._table(match_id, mutate=True) as match:
            if not BOTS[match.mode]:
                raise BattleError('no_bot', '雙人熱座沒有 AI 玩家。')
            return self._advance(match, match.state, _steps(data.get('max_steps', 1)))

    def get_replay(self, match_id: str) -> dict:
        with self._table(match_id, mutate=False) as match:
            if match.mode == 'pve' and match.state.phase != core.Phase.GAME_OVER:
                raise BattleError('forbidden', '對戰 AI 時，對局結束後才可匯出重播。')
            log = core.ReplayLog.from_state(match.state)
            return {'match_id': match_id, 'replay': log.to_dict(), 'state_hash': log.expected_hash}

    def verify_replay(self, data: dict) -> dict:
        replay = data.get('replay')
        try:
            log = core.ReplayLog(**replay)
            if (not isinstance(log.commands, list) or len(log.commands) > MAX_COMMANDS
                    or not isinstance(log.decks, dict) or len(log.decks) != 2
                    or any(not isinstance(deck, list) or len(deck) > 60 for deck in log.decks.values())):
                raise ValueError('Invalid replay size')
            state = core.replay_match(log, self.engine.catalog)
            digest = core.state_hash(state)
        except BattleError:
            raise
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError) as exc:
            raise BattleError('invalid_replay', '重播資料不正確，或重播結果與原始記錄不符。') from exc
        matches = digest == data.get('expected_state_hash', log.expected_hash)
        return {'ok': matches, 'verified_hash_match': matches, 'state_hash': digest,
                'turn_number': state.turn_number, 'phase': state.phase, 'winner': state.winner,
                'win_reason': state.win_reason, 'command_count': len(state.command_log)}


def _get_db_connection():
    """Lazy DB connection helper. Never imports psycopg2/database at module load."""
    try:
        db_mod = sys.modules.get('database') or sys.modules.get('backend.database')
        cfg_mod = sys.modules.get('config') or sys.modules.get('backend.config')
        if cfg_mod is None or db_mod is None:
            if __package__:
                from . import config as cfg_mod, database as db_mod
            else:
                import config as cfg_mod, database as db_mod
        if not getattr(cfg_mod, 'DATABASE_URL', ''):
            return None
        return db_mod.get_db_connection()
    except Exception:
        return None


def _card_image_pair(card: dict, catalog: core.CardCatalog | None) -> tuple[str, str]:
    raw_url = str(card.get('image_url') or '').strip()
    img_file = str(card.get('image_file') or '').strip()
    card_id = str(card.get('card_id') or card.get('cardId') or '').strip()
    pid = str(card.get('printing_id') or card.get('printingId') or '').strip()
    lkey = str(card.get('logical_card_key') or card.get('logicalCardKey') or '').strip()

    if catalog is not None:
        try:
            for ref in (pid, card_id):
                if not ref:
                    continue
                try:
                    resolved_pid = ref if ref in catalog.printings else catalog.printing_for_legacy(ref)
                    local_u, remote_u = catalog.image_urls(resolved_pid)
                    if local_u or remote_u:
                        return local_u, remote_u
                except KeyError:
                    continue
            if lkey and lkey in catalog.core:
                local_u, remote_u = catalog.image_urls(catalog.default_printing_id(lkey))
                if local_u or remote_u:
                    return local_u, remote_u
            if card.get('name') and catalog.keys_named(str(card['name'])):
                key = catalog.resolve_by_name(str(card['name']))
                local_u, remote_u = catalog.image_urls(catalog.default_printing_id(key))
                if local_u or remote_u:
                    return local_u, remote_u
        except (KeyError, ValueError, TypeError):
            pass

    if raw_url:
        local_u, remote_u = resolve_image_urls({'image_url': raw_url, 'legacy_card_id': card_id or pid})
        return local_u, remote_u
    if img_file:
        if img_file.startswith(('http://', 'https://')):
            return img_file, img_file
        local_u = img_file if img_file.startswith('/') else f'/images/{img_file}'
        remote_u = OFFICIAL_TW_CARD_IMG_BASE + Path(img_file).name if _TW_IMG_RE.search(img_file) else ''
        return local_u, remote_u
    numeric_id = card_id if card_id.isdigit() else (pid if pid.isdigit() else '')
    if numeric_id:
        fname = f'tw{int(numeric_id):08d}.png'
        return f'/images/{fname}', OFFICIAL_TW_CARD_IMG_BASE + fname
    return '', ''


def _builder_payload(raw, catalog):
    """The list preview and the submit endpoint must reject the same lossy documents."""
    payload = raw
    if (isinstance(raw, dict) and isinstance(raw.get('entries'), list)
            and not any(k in raw for k in ('lines', 'cards', 'deck', 'instances'))
            and raw.get('schemaVersion', 2) == 2):
        # The historical entries envelope permits name-only nested card facts.
        payload = raw['entries']
    norm = deck_contract.normalize_deck_entries(payload)
    invalid = bool(norm['errors'] or norm['ambiguous'])
    if isinstance(raw, dict):
        invalid = invalid or bool(raw.get('unresolved')) or ('lines' in raw and bool(norm['unresolved']))
    for entry in norm['entries']:
        card = entry['card']
        if any(card.get(k) for k in ('missing', 'catalogMissing', 'unresolved')):
            invalid = True
        pid = card.get('printingId') or card.get('printing_id')
        if not pid or catalog is None:
            continue
        # Never let preview hydration overwrite a contradicting secondary ID.
        # Leave an unknown primary ID intact for the normal unknown_card error.
        try:
            printing = catalog.printing_for_legacy(str(pid).strip())
        except KeyError:
            continue
        key = catalog.get_printing(printing).get('logical_card_key')
        try:
            for alias in ('card_id', 'cardId'):
                if card.get(alias) not in ('', None) and catalog.printing_for_legacy(card[alias]) != printing:
                    invalid = True
        except KeyError:
            invalid = True
        if any(card.get(alias) not in (None, '', key) for alias in ('logical_card_key', 'logicalCardKey')):
            invalid = True
    return payload, norm, invalid


def _resolve_catalog_identity(
    catalog: core.CardCatalog | None,
    *,
    pid: str,
    card_id: str,
    lkey: str,
    name: str,
) -> tuple[str, str]:
    """Return (resolved_printing_id, resolved_logical_card_key) or ('', '')."""
    if catalog is None:
        return '', ''
    for ref in (pid, card_id):
        if not ref:
            continue
        try:
            resolved_pid = ref if ref in catalog.printings else catalog.printing_for_legacy(ref)
            key = str(catalog.get_printing(resolved_pid).get('logical_card_key') or '')
            return resolved_pid, key
        except (KeyError, ValueError, TypeError):
            if pid:
                return '', ''
    if lkey and lkey in catalog.core:
        try:
            return catalog.default_printing_id(lkey), lkey
        except (KeyError, ValueError, TypeError):
            return '', lkey
    if name:
        try:
            if catalog.keys_named(name):
                resolved_lkey = catalog.resolve_by_name(name)
                return catalog.default_printing_id(resolved_lkey), resolved_lkey
        except (KeyError, ValueError, TypeError):
            pass
    return '', ''


def _normalize_builder_deck(row: dict, source: str, service: BattleMatchService) -> dict:
    raw_content = row.get('content')
    if isinstance(raw_content, str):
        try:
            parsed = json.loads(raw_content) if raw_content.strip() else []
        except ValueError:
            parsed = []
    elif isinstance(raw_content, (list, dict)):
        parsed = raw_content
    else:
        parsed = []

    catalog = None
    is_fallback_fixture = False
    try:
        engine, _, meta = service._snapshot_catalog()
        catalog = engine.catalog
        is_fallback_fixture = bool(meta.get('is_fallback_fixture', False))
    except Exception:
        catalog = None

    _, norm, invalid = _builder_payload(parsed, catalog)
    # Keep the count for the user; never offer a shortened set of valid rows
    # as a different playable deck, nor guess an unresolved line by name.
    raw_cards = [] if invalid else norm['entries']

    grouped: OrderedDict[tuple[str, str, str], dict] = OrderedDict()
    total_count = norm['total']
    for line in raw_cards:
        item, cnt = line['card'], line['qty']
        name = str(
            item.get('name') or item.get('card_name') or item.get('chinese_name') or item.get('tw_name') or ''
        ).strip()
        card_id = str(item.get('card_id') or item.get('cardId') or '').strip()
        lkey = str(item.get('logical_card_key') or item.get('logicalCardKey') or '').strip()
        pid = str(item.get('printing_id') or item.get('printingId') or '').strip()
        if not (pid or card_id):
            pid = line['printingId'] or ''
        if not (name or card_id or lkey or pid):
            invalid = True
            break

        resolved_pid, resolved_lkey = _resolve_catalog_identity(
            catalog, pid=pid, card_id=card_id, lkey=lkey, name=name
        )
        card_type = str(item.get('card_type') or item.get('supertype') or '')
        sub_type = str(item.get('sub_type') or item.get('stage') or '')
        element_type = str(item.get('element_type') or '')
        support_status = str(item.get('support_status') or '')
        local_u, remote_u = '', ''

        if catalog is not None and resolved_lkey:
            core_row = catalog.get_core(resolved_lkey)
            printing_row = catalog.get_printing(resolved_pid) if resolved_pid in catalog.printings else {}
            if not name:
                name = catalog.name(resolved_lkey)
            pid = resolved_pid or pid
            lkey = resolved_lkey
            # Align card_id with the resolved printing so deck_adapter never rejects mismatched legacy IDs.
            legacy_id = str(printing_row.get('legacy_card_id') or '').strip()
            card_id = legacy_id if legacy_id else ('' if resolved_pid else card_id)
            if not card_type:
                card_type = str(core_row.get('supertype') or '')
            if not sub_type:
                subtypes = core_row.get('subtypes') or []
                sub_type = str(core_row.get('stage') or (subtypes[0] if subtypes else ''))
            if not element_type:
                types = core_row.get('types') or []
                element_type = str(types[0] if types else '')
            if not support_status:
                try:
                    support_status = str((catalog.rules(resolved_lkey).support or {}).get('status') or '')
                except Exception:
                    support_status = ''
            if resolved_pid:
                local_u, remote_u = catalog.image_urls(resolved_pid)
        elif not card_id and pid.isdigit():
            card_id = pid

        if not (local_u or remote_u):
            item_for_img = {**item, 'printing_id': pid, 'card_id': card_id, 'logical_card_key': lkey, 'name': name}
            local_u, remote_u = _card_image_pair(item_for_img, None if pid else catalog)

        gkey = (pid or card_id or lkey, name, local_u)
        if gkey in grouped:
            grouped[gkey]['count'] += cnt
        else:
            entry = {
                'name': name,
                'count': cnt,
                'image_url': local_u,
                'remote_image_url': remote_u,
                'card_type': card_type,
                'sub_type': sub_type,
                'element_type': element_type,
            }
            if support_status:
                entry['support_status'] = support_status
            if card_id:
                entry['card_id'] = card_id
            if lkey:
                entry['logical_card_key'] = lkey
            if pid:
                entry['printing_id'] = pid
            grouped[gkey] = entry

    cards = [] if invalid else list(grouped.values())

    def cover_rank(c: dict) -> tuple:
        ctype = c.get('card_type', '').casefold()
        cname = c.get('name', '').casefold()
        is_poke = 'pok' in ctype or '寶可夢' in ctype
        is_ace = any(cname.endswith(s) for s in ('ex', 'vstar', 'vmax', 'gx', 'v'))
        has_img = bool(c.get('image_url') or c.get('remote_image_url'))
        return (has_img, is_poke, is_ace, c.get('count', 0))

    cover = max(cards, key=cover_rank, default={}) if cards else {}
    preview_cards = [
        {
            'name': c['name'],
            'count': c['count'],
            'image_url': c['image_url'],
            'remote_image_url': c['remote_image_url'],
        }
        for c in sorted(cards, key=cover_rank, reverse=True)[:4]
    ]

    playable = False
    validation_note = ''
    if invalid:
        validation_note = _DECK_ERRORS['Unresolved builder deck'][1]
    elif catalog is not None and cards:
        try:
            service._deck({'cards': cards}, catalog)
            playable = True
        except ValueError as exc:
            unknown_note = (
                '目前僅載入開發測試卡池，部分卡牌尚未收錄（需匯出完整對戰卡池）'
                if is_fallback_fixture else '部分卡牌尚未收錄於離線對戰卡池'
            )
            _, validation_note = next(
                (detail for prefix, detail in _DECK_ERRORS.items() if str(exc).startswith(prefix)),
                ('unknown_card', unknown_note),
            )
    elif not cards:
        validation_note = '空牌組'

    updated = row.get('updated_at') or row.get('created_at')
    return {
        'source': source,
        'id': str(row.get('id') or ''),
        'name': str(row.get('name') or '未命名牌組'),
        'card_count': total_count,
        'updated_at': str(updated) if updated else '',
        'cover_image_url': cover.get('image_url', ''),
        'cover_remote_image_url': cover.get('remote_image_url', ''),
        'preview_cards': preview_cards,
        'playable': playable,
        'validation_note': validation_note,
        'cards': cards,
    }


def _workspace_decks(service: BattleMatchService) -> dict:
    try:
        from flask_login import current_user
        is_auth = bool(getattr(current_user, 'is_authenticated', False))
    except Exception:
        current_user = None
        is_auth = False

    if not is_auth:
        return {'authenticated': False, 'username': None, 'decks': []}

    user_id = getattr(current_user, 'id', None)
    username = getattr(current_user, 'username', None) or ''
    if not user_id:
        return {'authenticated': False, 'username': None, 'decks': []}

    conn = _get_db_connection()
    if not conn:
        return {'authenticated': True, 'username': username, 'decks': []}

    decks = []
    workspace_ids: set[str] = set()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, name, content, created_at, updated_at
            FROM user_workspace
            WHERE user_id = %s AND item_type = 'deck' AND deleted_at IS NULL
            ORDER BY updated_at DESC NULLS LAST, created_at DESC NULLS LAST
            LIMIT 50
            """,
            (str(user_id),),
        )
        for row in cur.fetchall():
            row_dict = dict(row)
            ws_id = str(row_dict.get('id') or '').strip()
            if ws_id:
                workspace_ids.add(ws_id)
            decks.append(_normalize_builder_deck(row_dict, 'workspace', service))

        try:
            cur.execute(
                """
                SELECT d.id, d.source_item_id,
                       COALESCE(r.name, d.name) AS name,
                       COALESCE(r.content, d.content) AS content,
                       COALESCE(r.created_at, d.created_at) AS created_at
                FROM decks d
                LEFT JOIN deck_releases r
                  ON r.id = d.current_release_id AND r.share_id = d.id AND r.user_id = d.user_id
                WHERE d.user_id = %s AND d.revoked_at IS NULL
                  AND (d.current_release_id IS NULL OR r.id IS NOT NULL)
                ORDER BY COALESCE(r.created_at, d.created_at) DESC NULLS LAST
                LIMIT 30
                """,
                (str(user_id),),
            )
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id, name, content, created_at
                FROM decks
                WHERE user_id = %s AND revoked_at IS NULL
                ORDER BY created_at DESC NULLS LAST
                LIMIT 30
                """,
                (str(user_id),),
            )
        for row in cur.fetchall():
            row_dict = dict(row)
            src_id = str(row_dict.get('source_item_id') or '').strip()
            if src_id and src_id in workspace_ids:
                continue
            decks.append(_normalize_builder_deck(row_dict, 'saved_deck', service))
    except Exception:
        logging.getLogger(__name__).warning('Failed loading workspace decks for battle arena', exc_info=True)
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return {'authenticated': True, 'username': username, 'decks': decks}


def _public_decks(service: BattleMatchService) -> dict:
    conn = _get_db_connection()
    if not conn:
        return {'decks': []}
    decks = []
    try:
        cur = conn.cursor()
        try:
            cur.execute(
                """
                SELECT d.id, d.source_item_id,
                       COALESCE(r.name, d.name) AS name,
                       COALESCE(r.content, d.content) AS content,
                       COALESCE(r.created_at, d.created_at) AS created_at
                FROM decks d
                LEFT JOIN deck_releases r
                  ON r.id = d.current_release_id AND r.share_id = d.id AND r.user_id = d.user_id
                WHERE d.is_public = 1 AND d.revoked_at IS NULL
                  AND (d.current_release_id IS NULL OR r.id IS NOT NULL)
                ORDER BY COALESCE(r.created_at, d.created_at) DESC NULLS LAST
                LIMIT 20
                """
            )
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id, name, content, created_at
                FROM decks
                WHERE is_public = 1 AND revoked_at IS NULL
                ORDER BY created_at DESC NULLS LAST
                LIMIT 20
                """
            )
        for row in cur.fetchall():
            row_dict = dict(row)
            entry = _normalize_builder_deck(row_dict, 'public_deck', service)
            src_id = str(row_dict.get('source_item_id') or '').strip()
            if src_id:
                entry['source_item_id'] = src_id
            decks.append(entry)
    except Exception:
        logging.getLogger(__name__).warning('Failed loading public decks for battle arena', exc_info=True)
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return {'decks': decks}


def create_battle_blueprint(service: BattleMatchService):
    from flask import Blueprint, jsonify, render_template, request, send_from_directory

    bp = Blueprint('battle', __name__, template_folder='../frontend/html')

    @bp.route('/battle')
    def battle():
        return render_template('battle.html')

    # The builder uses /static/{js,css}; the sandbox also works with short URLs.
    @bp.route('/js/<path:filename>')
    def javascript(filename):
        return send_from_directory(ROOT / 'frontend/js', filename)

    @bp.route('/assets/pctgweb/<path:filename>')
    def pctgweb_asset(filename):
        return send_from_directory(ROOT / 'frontend/assets/pctgweb', filename)

    @bp.route('/images/battle/<filename>')
    def mounted_scan(filename):
        from flask import abort, send_file

        # Never treat a request parameter as a filesystem path.
        if os.environ.get('PTCG_BATTLE_ART_FILES'):
            _ = service.engine  # Lazy load on a cold worker, even before the lobby request.
        with service._catalog_lock:
            path = service.art_files.get(filename)
        if not path or not path.is_file():
            abort(404)
        return send_file(path, download_name=filename)

    @bp.route('/css/<path:filename>')
    def stylesheet(filename):
        return send_from_directory(ROOT / 'frontend/css', filename)

    def register(path, handler, method='GET', *, allow_empty=False):
        @bp.route(path, methods=[method])
        @wraps(handler)
        def endpoint(**params):
            try:
                if method == 'POST':
                    body = request.get_json(silent=True)
                    if body is None and allow_empty and not request.data:
                        body = {}
                    if not isinstance(body, dict):
                        raise BattleError('invalid_json', '請提供 JSON 物件。')
                    params['data'] = body
                result, status = handler(**params), 200
            except BattleError as exc:
                status = {'forbidden': 403, 'not_found': 404, 'stale_version': 409,
                          'catalog_unavailable': 503, 'store_unavailable': 503, 'busy': 503}.get(exc.code, 400)
                result = {'ok': False, 'code': exc.code, 'error': str(exc), 'errors': exc.errors}
            return jsonify(result), status, {'Cache-Control': 'no-store'}

    def get_match(match_id):
        return service.get_match(match_id, request.args.get('viewer'))

    def get_workspace_decks():
        return _workspace_decks(service)

    def get_public_decks():
        return _public_decks(service)

    register('/api/battle/demo-decks', service.demo_decks)
    register('/api/battle/workspace-decks', get_workspace_decks)
    register('/api/battle/public-decks', get_public_decks)
    register('/api/battle/matches', service.create_match, 'POST')
    register('/api/battle/matches/<match_id>', get_match)
    register('/api/battle/matches/<match_id>/actions', service.apply_action, 'POST')
    register('/api/battle/matches/<match_id>/bot-step', service.bot_step, 'POST', allow_empty=True)
    register('/api/battle/matches/<match_id>/replay', service.get_replay)
    register('/api/battle/replays/verify', service.verify_replay, 'POST')
    return bp


try:
    battle_bp = create_battle_blueprint(BattleMatchService())
except ModuleNotFoundError as exc:  # service-only use, including python -S
    if exc.name != 'flask':
        raise
    battle_bp = None
