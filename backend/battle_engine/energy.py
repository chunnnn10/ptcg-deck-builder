"""Physical cards produce units. A wildcard unit still pays just one cost slot."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .catalog import BASIC_TYPES, CardCatalog, normalize_energy_type, normalized
from .models import CardInstance, MatchState, PokemonInPlay


@dataclass(frozen=True)
class EnergyUnit:
    source_instance_id: str
    unit_index: int
    provides: frozenset[str]
    damage_modifier: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, 'provides', frozenset(normalize_energy_type(t) for t in self.provides))


_NAMES = {
    'luminous': ('夜光能量', 'ルミナスエネルギー', 'Luminous Energy'),
    'rainbow': ('彩虹能量', 'レインボーエネルギー', 'Rainbow Energy'),
    'prism': ('稜柱能量', 'プリズムエネルギー', 'Prism Energy'),
    'reversal': ('逆轉能量', '反轉能量', 'リバーサルエネルギー', 'Reversal Energy'),
    'legacy': ('遺產能量', '傳承能量', 'レガシーエネルギー', 'Legacy Energy'),
    'double_turbo': ('雙重渦輪能量', 'ダブルターボエネルギー', 'Double Turbo Energy'),
    'jet': ('噴射能量', 'ジェットエネルギー', 'Jet Energy'),
    'ignition': ('燃火能量', 'イグニッションエネルギー', 'Ignition Energy'),
}
_KINDS = {normalized(n): k for k, names in _NAMES.items() for n in names}


def energy_kind(card: CardInstance, catalog: CardCatalog) -> str:
    row = catalog.get_core(card.logical_card_key)
    if 'Basic Energy' in row['subtypes']:
        return 'basic'
    kind = row.get('energy', {}).get('kind') or row.get('energy_kind')
    return kind or _KINDS.get(normalized(catalog.name(card.logical_card_key)), 'special')


def extract_energy_units(pokemon_in_play: PokemonInPlay, catalog: CardCatalog,
                         state: MatchState | None = None) -> list[EnergyUnit]:
    """Optional core.energy metadata: kind, units, provides, damage_modifier.

    `provides` can be a list of element names or 'any'. Attach modifiers only
    to unit zero: two Double Turbo units give one -20, even if not spent.
    """
    mon = pokemon_in_play
    core = catalog.get_core(mon.top.logical_card_key)
    evolved = core['stage'] != 'Basic'
    kinds = [energy_kind(card, catalog) for card in mon.attached_energy]
    specials = sum(k != 'basic' for k in kinds)
    result = []
    for card, kind in zip(mon.attached_energy, kinds):
        data = catalog.get_core(card.logical_card_key)
        meta = data.get('energy', data)
        provides = meta.get('provides', ['Colorless'])
        count, modifier = int(meta.get('units', 1)), int(meta.get('damage_modifier', 0))
        if kind == 'basic':
            provides, count = data['types'], 1
        elif kind == 'double_turbo':
            provides, count, modifier = ['Colorless'], 2, -20
        elif kind == 'luminous':
            provides = BASIC_TYPES if specials == 1 else ['Colorless']
        elif kind == 'reversal':
            owner = mon.top.owner_id
            behind = state and len(state.players[owner].prizes) > len(state.opponent(owner).prizes)
            if behind and evolved and not catalog.rules(mon.top.logical_card_key).rule_box:
                provides, count = BASIC_TYPES, 3
            else:
                provides, count = ['Colorless'], 1
        elif kind == 'ignition':
            count = 3 if evolved else 1
        elif kind == 'prism' and evolved:
            provides = ['Colorless']
        elif kind in ('rainbow', 'legacy', 'prism'):
            provides = meta.get('provides', BASIC_TYPES)
        if isinstance(provides, str):
            provides = BASIC_TYPES if provides.casefold() == 'any' else [provides]
        for i in range(count):
            result.append(EnergyUnit(card.instance_id, i, frozenset(provides), modifier if i == 0 else 0))
    return result


def solve_energy_payment(attached_units: list[EnergyUnit], cost: list[str]) -> list[EnergyUnit] | None:
    """Kuhn augmenting paths. Return one matched unit per slot, in original cost order."""
    slots = [normalize_energy_type(t) for t in cost]
    if len(slots) > len(attached_units):
        return None
    edges = [[j for j, unit in enumerate(attached_units) if t == 'Colorless' or t in unit.provides]
             for t in slots]
    matched: dict[int, int] = {}

    def assign(slot: int, seen: set[int]) -> bool:
        for j in edges[slot]:
            if j in seen:
                continue
            seen.add(j)
            if j not in matched or assign(matched[j], seen):
                matched[j] = slot
                return True
        return False

    for slot in sorted(range(len(slots)), key=lambda i: (slots[i] == 'Colorless', len(edges[i]))):
        if not assign(slot, set()):
            return None
    return [attached_units[j] for j in sorted(matched, key=matched.get)]


def can_pay_energy_cost(pokemon_in_play: PokemonInPlay, cost: list[str], catalog: CardCatalog,
                        state: MatchState | None = None) -> bool:
    units = extract_energy_units(pokemon_in_play, catalog, state)
    return solve_energy_payment(units, cost) is not None


def compute_energy_damage_modifier(pokemon_in_play: PokemonInPlay, catalog: CardCatalog) -> int:
    return sum(u.damage_modifier for u in extract_energy_units(pokemon_in_play, catalog))


def can_pay_retreat_cost(pokemon_in_play: PokemonInPlay, retreat_cost: int, catalog: CardCatalog,
                         state: MatchState | None = None) -> bool:
    return len(extract_energy_units(pokemon_in_play, catalog, state)) >= retreat_cost


def validate_energy_discard_selection(pokemon_in_play: PokemonInPlay, selected_instance_ids: list[str],
                                      required_units: int, catalog: CardCatalog,
                                      state: MatchState | None = None) -> bool:
    """Uncoloured discard: cover the cost without throwing in redundant cards."""
    counts = Counter(u.source_instance_id for u in extract_energy_units(pokemon_in_play, catalog, state))
    selected = set(selected_instance_ids)
    if len(selected) != len(selected_instance_ids) or not selected.issubset(counts):
        return False
    total = sum(counts[i] for i in selected)
    return total >= required_units and all(total - counts[i] < required_units for i in selected)
