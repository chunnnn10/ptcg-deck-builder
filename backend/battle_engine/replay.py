"""Private persistence format. Replays and snapshots contain both players' secrets."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass
import hashlib
import json

from .catalog import CardCatalog
from .engine import BattleEngine
from .models import CardInstance, DeckEntry, Json, MatchState, Phase, PlayerState, PokemonInPlay
from .prompts import Prompt, PromptType


def serialize_state(state: MatchState) -> Json:
    return asdict(state)


def _pokemon(data: Json) -> PokemonInPlay:
    for key in ('evolution_stack', 'attached_energy', 'attached_tools'):
        data[key] = [CardInstance(**card) for card in data[key]]
    return PokemonInPlay(**data)


def deserialize_state(data: Json | str) -> MatchState:
    obj = json.loads(data) if isinstance(data, str) else deepcopy(data)
    obj['phase'] = Phase(obj['phase'])
    for pid, row in obj['players'].items():
        for key in ('deck', 'hand', 'prizes', 'discard'):
            row[key] = [CardInstance(**card) for card in row[key]]
        if row['active']:
            row['active'] = _pokemon(row['active'])
        row['bench'] = [_pokemon(mon) for mon in row['bench']]
        obj['players'][pid] = PlayerState(**row)
    if obj['stadium']:
        obj['stadium'] = CardInstance(**obj['stadium'])
    if prompt := obj['pending_prompt']:
        prompt['prompt_type'] = PromptType(prompt['prompt_type'])
        obj['pending_prompt'] = Prompt(**prompt)
    obj['initial_decks'] = {pid: [DeckEntry(**e) for e in deck] for pid, deck in obj['initial_decks'].items()}
    return MatchState(**obj)


def state_hash(state: MatchState) -> str:
    obj = serialize_state(state)
    for player in obj['players'].values():
        del player['name']
    if prompt := obj['pending_prompt']:
        del prompt['title_zh']
        for option in prompt['options']:
            option.pop('label', None)
    canonical = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


@dataclass(frozen=True)
class ReplayLog:
    match_id: str
    seed: int
    first_player: str
    names: dict[str, str]
    decks: dict[str, list[Json]]
    commands: list[Json]
    expected_hash: str

    @classmethod
    def from_state(cls, state: MatchState) -> ReplayLog:
        decks = {pid: [asdict(e) for e in entries] for pid, entries in state.initial_decks.items()}
        return cls(state.match_id, state.seed, state.first_player, {k: p.name for k, p in state.players.items()},
                   decks, deepcopy(state.command_log), state_hash(state))

    def to_dict(self) -> Json:
        return asdict(self)


def replay_match(replay_log: ReplayLog | Json, catalog: CardCatalog) -> MatchState:
    log = ReplayLog(**replay_log) if isinstance(replay_log, dict) else replay_log
    engine = BattleEngine(catalog)
    a, b = log.decks
    state = engine.create_match([DeckEntry(**e) for e in log.decks[a]], [DeckEntry(**e) for e in log.decks[b]],
                                match_id=log.match_id, seed=log.seed, player_ids=(a, b),
                                player_names=(log.names[a], log.names[b]), first_player=log.first_player)
    for entry in log.commands:
        state = engine.apply_command(state, entry['player_id'], entry['command'])
    if state_hash(state) != log.expected_hash:
        raise ValueError('Replay state hash mismatch')
    return state
