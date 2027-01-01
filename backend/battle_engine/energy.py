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
    # New additive metadata (all defaulted for backwards compatibility).
    kind: str = ''
    effect_immune: bool = False
    bench_safe: bool = False
    retreat_zero: bool = False
    flag: str = ''

    def __post_init__(self) -> None:
        object.__setattr__(self, 'provides', frozenset(normalize_energy_type(t) for t in self.provides))


_NAMES = {
    'luminous': ('夜光能量', 'ルミナスエネルギー', 'Luminous Energy'),
    'rainbow': ('彩虹能量', 'レインボーエネルギー', 'Rainbow Energy'),
    'prism': ('稜柱能量', 'プリズムエネルギー', 'Prism Energy'),
    'reversal': ('逆轉能量', '反轉能量', 'リバーサルエネルギー', 'Reversal Energy'),
    'legacy': ('古舊能量', '遺產能量', '傳承能量', 'レガシーエネルギー', 'Legacy Energy'),
    'double_turbo': ('雙重渦輪能量', 'ダブルターボエネルギー', 'Double Turbo Energy'),
    'jet': ('噴射能量', 'ジェットエネルギー', 'Jet Energy'),
    'ignition': ('燃火能量', 'イグニッションエネルギー', 'Ignition Energy'),
    # H / I / J special energy identities (§5.2). cards-core.json has no energy
    # metadata, so this name table is the only reliable identity signal.
    'mist': ('薄霧能量', 'ミストエネルギー', 'Mist Energy'),
    'neo_upper': ('新上級能量', 'ネオアッパーエネルギー', 'Neo Upper Energy'),
    'boomerang': ('回力鏢能量', 'ブーメランエネルギー', 'Boomerang Energy'),
    'enriching': ('富裕能量', 'リッチエネルギー', 'Enriching Energy'),
    'spiky': ('扣殺能量', 'スパイクエネルギー', 'Spiky Energy'),
    'tr_energy': ('火箭隊能量', 'ロケット団エネルギー', "Team Rocket's Energy"),
    'growing_grass': ('生長草能量', 'グロウ草エネルギー', 'Growing Grass Energy'),
    'telepathic': ('心靈感應超能量', 'テレパス超エネルギー', 'Telepathic Psychic Energy'),
    'rocky_fighting': ('岩石鬥能量', 'ロック闘エネルギー', 'Rocky Fighting Energy'),
    'nitro_fire': ('硝基炎能量', 'ニトロ炎エネルギー', 'Nitro Fire Energy'),
    'bubbly_water': ('泡沫水能量', 'バブル水エネルギー', 'Bubbly Water Energy'),
    'magnetic_metal': ('磁力鋼能量', 'マグネット鋼エネルギー', 'Magnetic Metal Energy'),
    'voltaic_lightning': ('伏特雷能量', 'ボルト雷エネルギー', 'Voltaic Lightning Energy'),
    'shadowy_darkness': ('暗影惡能量', 'シャドー悪エネルギー', 'Shadowy Darkness Energy'),
}
_KINDS = {normalized(n): k for k, names in _NAMES.items() for n in names}

# Fixed metadata keyed by special-energy kind. Type-restricted J-series bonuses
# specify `requires_type` so they only apply when attached to a matching Pokémon.
_KIND_META = {
    'mist': {'provides': ['Colorless'], 'count': 1, 'effect_immune': True},
    'neo_upper': {'provides': BASIC_TYPES, 'count': 2},  # count only when Stage 2
    'boomerang': {'provides': ['Colorless'], 'count': 1, 'flag': 'return_attach'},
    'enriching': {'provides': ['Colorless'], 'count': 1, 'flag': 'draw4'},
    'spiky': {'provides': ['Colorless'], 'count': 1, 'flag': 'spiky'},
    'tr_energy': {'provides': {'Psychic', 'Darkness'}, 'count': 2, 'flag': 'tr_illegal'},
    'growing_grass': {'provides': ['Grass'], 'count': 1, 'flag': 'growing_grass', 'requires_type': 'Grass'},
    'telepathic': {'provides': ['Psychic'], 'count': 1, 'flag': 'telepathic', 'requires_type': 'Psychic'},
    'rocky_fighting': {'provides': ['Fighting'], 'count': 1, 'effect_immune': True, 'requires_type': 'Fighting'},
    'nitro_fire': {'provides': ['Fire'], 'count': 1, 'flag': 'return_hand', 'requires_type': 'Fire'},
    'bubbly_water': {'provides': ['Water'], 'count': 1, 'flag': 'condition_immune', 'requires_type': 'Water'},
    'magnetic_metal': {'provides': ['Metal'], 'count': 1, 'retreat_zero': True, 'requires_type': 'Metal'},
    'voltaic_lightning': {'provides': ['Lightning'], 'count': 1, 'damage_modifier': 20, 'requires_type': 'Lightning'},
    'shadowy_darkness': {'provides': ['Darkness'], 'count': 1, 'bench_safe': True, 'requires_type': 'Darkness'},
    'legacy': {'provides': BASIC_TYPES, 'count': 1, 'flag': 'legacy'},
}


def is_team_rocket_pokemon(mon: PokemonInPlay, catalog: CardCatalog) -> bool:
    name = normalized(catalog.name(mon.top.logical_card_key))
    return any(tag in name for tag in ('火箭隊', 'teamrocket', 'ロケット団'))


def energy_kind(card: CardInstance, catalog: CardCatalog) -> str:
    row = catalog.get_core(card.logical_card_key)
    if 'Basic Energy' in row['subtypes']:
        return 'basic'
    kind = row.get('energy', {}).get('kind') or row.get('energy_kind')
    return kind or _KINDS.get(normalized(catalog.name(card.logical_card_key)), 'special')


def _unit_meta(kind: str) -> dict:
    if kind in _KIND_META:
        return _KIND_META[kind]
    return {'provides': ['Colorless'], 'count': 1}


def extract_energy_units(pokemon_in_play: PokemonInPlay, catalog: CardCatalog,
                         state: MatchState | None = None) -> list[EnergyUnit]:
    """Optional core.energy metadata: kind, units, provides, damage_modifier.

    `provides` can be a list of element names or 'any'. Attach modifiers only
    to unit zero: two Double Turbo units give one -20, even if not spent.
    """
    mon = pokemon_in_play
    core = catalog.get_core(mon.top.logical_card_key)
    evolved = core['stage'] != 'Basic'
    stage2 = core['stage'] == 'Stage 2'
    mon_types = {normalize_energy_type(t) for t in core.get('types', [])}
    kinds = [energy_kind(card, catalog) for card in mon.attached_energy]
    specials = sum(k != 'basic' for k in kinds)
    result = []
    for card, kind in zip(mon.attached_energy, kinds):
        data = catalog.get_core(card.logical_card_key)
        meta = data.get('energy', data)
        provides = meta.get('provides', ['Colorless'])
        count, modifier = int(meta.get('units', 1)), int(meta.get('damage_modifier', 0))
        unit_meta = _unit_meta(kind) if kind in _KIND_META else {}
        req_type = unit_meta.get('requires_type')
        bonus_active = not req_type or req_type in mon_types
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
        elif kind == 'neo_upper':
            if stage2:
                provides, count = BASIC_TYPES, 2
            else:
                provides, count = ['Colorless'], 1
        elif kind in ('rainbow', 'legacy', 'prism'):
            provides = meta.get('provides', BASIC_TYPES)
        elif kind in _KIND_META:
            provides = unit_meta.get('provides', ['Colorless'])
            count = unit_meta.get('count', 1)
            modifier = unit_meta.get('damage_modifier', modifier) if bonus_active else 0
        if isinstance(provides, str):
            provides = BASIC_TYPES if provides.casefold() == 'any' else [provides]
        if isinstance(provides, (set, frozenset)):
            provides = list(provides)
        flags = unit_meta if bonus_active else {}
        for i in range(count):
            result.append(EnergyUnit(
                card.instance_id, i, frozenset(provides), modifier if i == 0 else 0,
                kind=kind,
                effect_immune=bool(flags.get('effect_immune')),
                bench_safe=bool(flags.get('bench_safe')),
                retreat_zero=bool(flags.get('retreat_zero')),
                flag=str(flags.get('flag', '')),
            ))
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


def compute_energy_damage_modifier(pokemon_in_play: PokemonInPlay, catalog: CardCatalog, *,
                                   active_target: bool = True) -> int:
    units = extract_energy_units(pokemon_in_play, catalog)
    if active_target:
        return sum(u.damage_modifier for u in units)
    return sum(u.damage_modifier for u in units if u.kind != 'voltaic_lightning')


def has_effect_immunity_energy(mon: PokemonInPlay, catalog: CardCatalog,
                               state: MatchState | None = None) -> bool:
    return any(u.effect_immune for u in extract_energy_units(mon, catalog, state))


def has_bench_safe_energy(mon: PokemonInPlay, catalog: CardCatalog,
                          state: MatchState | None = None) -> bool:
    return any(u.bench_safe for u in extract_energy_units(mon, catalog, state))


def has_retreat_zero_energy(mon: PokemonInPlay, catalog: CardCatalog,
                            state: MatchState | None = None) -> bool:
    return any(u.retreat_zero for u in extract_energy_units(mon, catalog, state))


def has_condition_immunity_energy(mon: PokemonInPlay, catalog: CardCatalog,
                                  state: MatchState | None = None) -> bool:
    return any(u.flag == 'condition_immune' for u in extract_energy_units(mon, catalog, state))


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
