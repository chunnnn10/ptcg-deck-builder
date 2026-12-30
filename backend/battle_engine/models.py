"""Server-only state. No catalog, callbacks, wall clock or global random generator."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Literal, TypedDict, TYPE_CHECKING

if TYPE_CHECKING:
    from .prompts import Prompt

Json = dict[str, Any]


class _CommandType(TypedDict):
    type: Literal['PLAY_BASIC', 'EVOLVE', 'ATTACH_ENERGY', 'PLAY_TRAINER', 'USE_ABILITY',
                  'USE_STADIUM', 'RETURN_DOLL', 'RETREAT', 'DECLARE_ATTACK', 'PASS_TURN',
                  'RESPOND_PROMPT', 'CONCEDE']


class Command(_CommandType, total=False):
    """JSON command, not a card definition. All references are instance IDs."""
    card_id: str
    target_id: str
    pokemon_id: str
    ability_index: int
    attack_index: int
    prompt_id: str
    selection: list[str]


class RuleError(ValueError):
    """Rejected command. The input state has not changed."""


class Phase(str, Enum):
    SETUP_ACTIVE = 'SETUP_ACTIVE'
    SETUP_BENCH = 'SETUP_BENCH'
    SETUP_MULLIGAN_DRAW = 'SETUP_MULLIGAN_DRAW'
    MAIN = 'MAIN'
    BETWEEN_TURNS = 'BETWEEN_TURNS'
    GAME_OVER = 'GAME_OVER'


@dataclass(frozen=True)
class DeckEntry:
    logical_card_key: str
    printing_id: str = ''
    count: int = 1

    def to_dict(self) -> Json:
        return asdict(self)


@dataclass(frozen=True)
class CardInstance:
    instance_id: str
    logical_card_key: str
    printing_id: str
    owner_id: str


@dataclass
class PokemonInPlay:
    instance_id: str  # stable across evolution; the top card has its own ID
    evolution_stack: list[CardInstance]
    attached_energy: list[CardInstance] = field(default_factory=list)
    attached_tools: list[CardInstance] = field(default_factory=list)
    damage_counters: int = 0
    special_conditions: list[str] = field(default_factory=list)
    turn_played: int = 0
    turn_evolved: int | None = None
    ability_used_this_turn: bool = False
    effect_markers: Json = field(default_factory=dict)

    @property
    def top(self) -> CardInstance:
        return self.evolution_stack[-1]

    @property
    def total_damage(self) -> int:
        return self.damage_counters * 10

    def clear_effects(self) -> None:
        self.special_conditions.clear()
        self.effect_markers.clear()


@dataclass
class PlayerState:
    player_id: str
    name: str
    deck: list[CardInstance] = field(default_factory=list)  # index 0 is the top
    hand: list[CardInstance] = field(default_factory=list)
    active: PokemonInPlay | None = None
    bench: list[PokemonInPlay] = field(default_factory=list)
    prizes: list[CardInstance] = field(default_factory=list)
    discard: list[CardInstance] = field(default_factory=list)
    mulligan_count: int = 0
    prizes_taken: int = 0
    energy_attached_this_turn: bool = False
    supporter_played_this_turn: bool = False
    retreated_this_turn: bool = False
    stadium_played_this_turn: bool = False
    max_bench_size: int = 5
    powers_used: list[str] = field(default_factory=list)

    @property
    def board(self) -> list[PokemonInPlay]:
        return ([self.active] if self.active else []) + self.bench

    def pokemon(self, instance_id: str) -> PokemonInPlay:
        return next(mon for mon in self.board if mon.instance_id == instance_id)

    def draw(self, count: int) -> None:
        self.hand.extend(self.deck[:count])
        del self.deck[:count]

    def play_basic(self, card: CardInstance, turn: int) -> None:
        self.bench.append(PokemonInPlay(card.instance_id, [card], turn_played=turn))

    def promote(self, target_id: str) -> None:
        incoming = self.pokemon(target_id)
        index = self.bench.index(incoming)
        if self.active:
            self.active.clear_effects()
            self.bench[index] = self.active
        else:
            self.bench.pop(index)
        self.active = incoming


@dataclass
class MatchState:
    match_id: str
    seed: int
    rng_state: int
    turn_number: int
    active_player: str
    first_player: str
    phase: Phase
    players: dict[str, PlayerState]
    stadium: CardInstance | None = None
    pending_prompt: Prompt | None = None
    effect_queue: list[Json] = field(default_factory=list)
    turn_flags: Json = field(default_factory=dict)
    event_log: list[Json] = field(default_factory=list)
    command_log: list[Json] = field(default_factory=list)
    winner: str | None = None
    win_reason: str | None = None
    prompt_serial: int = 0
    initial_decks: dict[str, list[DeckEntry]] = field(default_factory=dict)

    def opponent(self, player_id: str) -> PlayerState:
        return next(p for pid, p in self.players.items() if pid != player_id)

    @property
    def current(self) -> PlayerState:
        return self.players[self.active_player]

    def enqueue(self, *steps: Json) -> None:
        """Run these steps, in order, before resuming the interrupted effect."""
        self.effect_queue[:0] = steps

    def event(self, kind: str, **data: Any) -> None:
        self.event_log.append({'type': kind, 'turn': self.turn_number, **data})

    def finish(self, winner: str | None, reason: str) -> None:
        self.phase, self.winner, self.win_reason = Phase.GAME_OVER, winner, reason
        self.pending_prompt = None
        self.effect_queue.clear()
        self.event('GAME_OVER', winner=winner, reason=reason)

    def randbelow(self, n: int) -> int:
        """Mulberry32 with rejection sampling. Only one 32-bit word to snapshot."""
        if not 0 < n <= 2**32:
            raise ValueError('invalid range')
        mask = 0xffffffff
        while True:
            self.rng_state = z = (self.rng_state + 0x6d2b79f5) & mask
            z = ((z ^ (z >> 15)) * (z | 1)) & mask
            z ^= (z + ((z ^ (z >> 7)) * (z | 61))) & mask
            value = z ^ (z >> 14)
            if value < 2**32 - (2**32 % n):
                return value % n

    def shuffle(self, cards: list) -> None:
        for i in range(len(cards) - 1, 0, -1):
            j = self.randbelow(i + 1)
            cards[i], cards[j] = cards[j], cards[i]

    def flip(self) -> bool:
        heads = bool(self.randbelow(2))
        self.event('COIN_FLIP', heads=heads)
        return heads
