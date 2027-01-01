"""One blocking decision, with a data-only continuation at the head of the queue."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable

from .catalog import CardCatalog
from .energy import validate_energy_discard_selection
from .models import Command, Json, MatchState, RuleError


class PromptType(str, Enum):
    CHOOSE_INITIAL_ACTIVE = 'CHOOSE_INITIAL_ACTIVE'
    CHOOSE_INITIAL_BENCH = 'CHOOSE_INITIAL_BENCH'
    CHOOSE_MULLIGAN_DRAW = 'CHOOSE_MULLIGAN_DRAW'
    CHOOSE_PROMOTION = 'CHOOSE_PROMOTION'
    CHOOSE_CARDS = 'CHOOSE_CARDS'
    CHOOSE_POKEMON_TARGET = 'CHOOSE_POKEMON_TARGET'
    CHOOSE_ENERGY_DISCARD = 'CHOOSE_ENERGY_DISCARD'
    CHOOSE_OPTION = 'CHOOSE_OPTION'


@dataclass
class Prompt:
    prompt_id: str
    prompt_type: PromptType
    player_id: str
    title_zh: str
    min_select: int
    max_select: int
    options: list[Json]
    allow_pass: bool = False
    metadata: Json = field(default_factory=dict)


def ask(state: MatchState, kind: PromptType, player_id: str, title: str,
        options: Iterable[str | Json], then: Json, minimum: int = 1, maximum: int = 1,
        **metadata: object) -> None:
    choices = [{'id': opt} if isinstance(opt, str) else opt for opt in options]
    if not metadata.get('distribution'):
        maximum = min(maximum, len(choices))
    if minimum > maximum or state.pending_prompt or (metadata.get('distribution') and not choices):
        raise RuntimeError(f'Unresolvable prompt: {kind}')
    state.prompt_serial += 1
    state.pending_prompt = Prompt(f'q{state.prompt_serial}', kind, player_id, title, minimum, maximum,
                                  choices, minimum == 0, metadata)
    state.enqueue(then)


def respond(state: MatchState, catalog: CardCatalog, player_id: str, command: Command) -> None:
    q = state.pending_prompt
    if not q or q.player_id != player_id or command.get('prompt_id') != q.prompt_id:
        raise RuleError('Not your prompt or stale prompt ID')
    selected = command.get('selection')
    allow_dup = bool(q.metadata.get('distribution'))
    if (set(command) != {'type', 'prompt_id', 'selection'} or not isinstance(selected, list)
            or not q.min_select <= len(selected) <= q.max_select
            or not all(isinstance(s, str) for s in selected)
            or (not allow_dup and len(set(selected)) != len(selected))
            or not set(selected).issubset({o['id'] for o in q.options})):
        raise RuleError('Invalid selection')
    if 'required_units' in q.metadata:
        mon = state.players[player_id].active
        if not mon or not validate_energy_discard_selection(mon, selected, q.metadata['required_units'], catalog, state):
            raise RuleError('Incorrect energy payment')
    if q.metadata.get('different_types'):
        types = {o['element'] for o in q.options if o['id'] in selected}
        if len(types) != len(selected):
            raise RuleError('Select different types')
    if q.metadata.get('different_names'):
        names = {o['name'] for o in q.options if o['id'] in selected}
        if len(names) != len(selected):
            raise RuleError('Select different names')
    state.pending_prompt = None
    state.effect_queue[0] = {**state.effect_queue[0], 'selection': selected.copy()}
