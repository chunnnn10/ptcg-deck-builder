"""Local battle sandbox. Only the adapter at the end of this file needs Flask.

Matches live in one process (use one worker with threads, or worker affinity).
The unguessable match ID is the capability to play a local table, not a login.
Hotseat and bot exhibitions intentionally allow inspecting unfinished replays.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import wraps
import logging
import os
from pathlib import Path
import secrets
import threading

if __package__:
    from . import battle_engine as core
    from .battle_engine.catalog import VERSION
else:  # gunicorn --chdir backend app:app
    import battle_engine as core
    from battle_engine.catalog import VERSION


ROOT = Path(__file__).resolve().parents[1]
CONTRACT_DIRS = tuple(base / 'outputs' / VERSION for base in (ROOT, ROOT.parent, ROOT.parent.parent))
FIXTURE = ROOT / 'backend/eval/fixtures/real_cards.json'
DEMO_IDS = ('fire', 'water')
BOTS = {'pve': ('P2',), 'hotseat': (), 'bot_vs_bot': ('P1', 'P2')}
MAX_STEPS = 200
MAX_COMMANDS = 1000


class BattleError(ValueError):
    """Domain error safe to display, with field-level details for deck imports."""

    def __init__(self, code: str, message: str, errors: list[dict] | None = None):
        super().__init__(message)
        self.code = code
        self.errors = errors or [{'code': code, 'message': message}]


def _load_cards() -> tuple[core.CardCatalog, tuple[list[core.DeckEntry], ...]]:
    configured = os.environ.get('PTCG_BATTLE_CONTRACT_DIR')
    paths = ([Path(configured)] if configured else []) + list(CONTRACT_DIRS)
    for path in dict.fromkeys(paths):
        if not path.is_dir():
            continue
        try:
            catalog = core.CardCatalog.from_contract_dir(path)
            return catalog, core.build_demo_decks(catalog)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            logging.getLogger(__name__).warning('Invalid battle contract: %s', path, exc_info=True)
    try:
        catalog = core.CardCatalog.from_real_cards_json(FIXTURE)
        return catalog, core.build_demo_decks(catalog)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BattleError('catalog_unavailable', '無法載入離線卡牌資料。') from exc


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
    lock: threading.Lock = field(default_factory=threading.Lock)
    users: int = 0  # includes queued requests; don't evict a table in use


class BattleMatchService:
    """JSON-in, JSON-out service. A table lock covers each human + AI transaction."""

    def __init__(self, max_matches: int = 128):
        if type(max_matches) is not int or max_matches < 1:
            raise ValueError('max_matches must be positive')
        self.max_matches = max_matches
        self._matches: OrderedDict[str, _Match] = OrderedDict()
        self._lock = threading.Lock()
        self._engine: core.BattleEngine | None = None
        self._demos: dict[str, list[core.DeckEntry]] = {}

    @property
    def engine(self) -> core.BattleEngine:
        with self._lock:
            if self._engine is None:
                catalog, decks = _load_cards()
                self._demos = dict(zip(DEMO_IDS, decks))
                self._engine = core.BattleEngine(catalog)
            return self._engine

    def _store(self, match: _Match) -> None:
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
    def _table(self, match_id: str):
        with self._lock:
            match = self._matches.get(match_id)
            if not match:
                raise BattleError('not_found', '對局不存在或已過期，請開始新對局。')
            self._matches.move_to_end(match_id)
            match.users += 1
        try:
            with match.lock:
                yield match
        finally:
            with self._lock:
                match.users -= 1

    def demo_decks(self) -> dict:
        catalog = self.engine.catalog
        decks = []
        for key, name in zip(DEMO_IDS, core.DEMO_DECK_NAMES):
            cards = [{**entry.to_dict(), 'name': catalog.name(entry.logical_card_key)}
                     for entry in self._demos[key]]
            decks.append({'demo_id': key, 'name': name, 'cards': cards,
                          'card_count': sum(card['count'] for card in cards)})
        return {'decks': decks, 'catalog': {'schema_version': VERSION,
                'logical_card_count': len(catalog.core), 'printing_count': len(catalog.printings)}}

    def _deck(self, spec: dict, catalog: core.CardCatalog) -> list[core.DeckEntry]:
        if not isinstance(spec, dict) or len(spec.keys() & {'demo_id', 'cards', 'deck_text'}) != 1:
            raise core.DeckValidationError('Invalid deck')
        if 'demo_id' in spec:
            if spec['demo_id'] not in DEMO_IDS:
                raise core.DeckValidationError('Unknown demo')
            return self._demos[spec['demo_id']]
        if 'deck_text' in spec:
            text = spec['deck_text']
            if not isinstance(text, str) or len(text) > 32768 or any(len(s) > 512 for s in text.splitlines()):
                raise core.DeckValidationError('Invalid deck')
            return core.adapt_deck_builder_payload(text, catalog)
        if isinstance(spec['cards'], list) and len(spec['cards']) > 60:
            raise core.DeckValidationError('Expected exactly 60 cards')
        return core.adapt_deck_builder_payload(spec, catalog)

    def _decks(self, data: dict, catalog: core.CardCatalog) -> list[list[core.DeckEntry]]:
        decks, errors = [], []
        for i, default in enumerate(DEMO_IDS, 1):
            field_name = f'deck{i}'
            try:
                decks.append(self._deck(data.get(field_name, {'demo_id': default}), catalog))
            except ValueError as exc:
                code, message = next((detail for prefix, detail in _DECK_ERRORS.items()
                                      if str(exc).startswith(prefix)),
                                     ('unknown_card', '找不到卡牌，請檢查卡名、編號及離線卡池。'))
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
        if mode == 'pve' and viewer == 'P2':
            raise BattleError('forbidden', '對戰 AI 時不可查看對手視角。')
        player_id = None if viewer == 'spectator' else viewer
        view = self.engine.project_view(state, player_id)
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
        engine = self.engine
        while steps < limit and (pid := _actor(state)) in BOTS[match.mode]:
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
        engine = self.engine
        decks = self._decks(data, engine.catalog)
        names = tuple(f'電腦 {i}' if f'P{i}' in BOTS[mode] else f'玩家 {i}' for i in (1, 2))
        state = engine.create_match(*decks, seed=seed, match_id=secrets.token_urlsafe(18),
                                    first_player=first, player_names=names)
        match = _Match(mode, state, bool(limit))
        result = self._advance(match, state, limit if mode == 'pve' else 0)
        self._store(match)
        return result

    def get_match(self, match_id: str, viewer=None) -> dict:
        with self._table(match_id) as match:
            return self._response(match, viewer)

    def apply_action(self, match_id: str, data: dict) -> dict:
        with self._table(match_id) as match:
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
                state = self.engine.apply_command(match.state, player, data.get('command'))
            except core.RuleError as exc:
                raise BattleError('illegal_action', '不合法的操作，請檢查行動、選項或所需能量。') from exc
            return self._advance(match, state, limit if match.mode == 'pve' else 0, player)

    def bot_step(self, match_id: str, data: dict) -> dict:
        with self._table(match_id) as match:
            if not BOTS[match.mode]:
                raise BattleError('no_bot', '雙人熱座沒有 AI 玩家。')
            return self._advance(match, match.state, _steps(data.get('max_steps', 1)))

    def get_replay(self, match_id: str) -> dict:
        with self._table(match_id) as match:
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
                          'catalog_unavailable': 503, 'busy': 503}.get(exc.code, 400)
                result = {'ok': False, 'code': exc.code, 'error': str(exc), 'errors': exc.errors}
            return jsonify(result), status, {'Cache-Control': 'no-store'}

    def get_match(match_id):
        return service.get_match(match_id, request.args.get('viewer'))

    register('/api/battle/demo-decks', service.demo_decks)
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
