"""Attack pipeline, simultaneous knock-outs and between-turn checkup."""
from __future__ import annotations

from collections import Counter

from .catalog import CardCatalog, normalize_energy_type, normalized
from .effects import (check_when_guard, ids, matches, run_effect, sync_bench_limits, take,
                      _track_post_attack_energy)
from .energy import (can_pay_energy_cost, compute_energy_damage_modifier, energy_kind,
                     extract_energy_units, has_bench_safe_energy, has_condition_immunity_energy,
                     has_effect_immunity_energy, has_retreat_zero_energy)
from .facts import AttackFacts, rule
from .hp_rules import hp_view, max_hp, tools_jammed
from .models import Json, MatchState, Phase, PlayerState, PokemonInPlay
from .prompts import PromptType as Q, ask

LOCK_KIND = {'Item': 'item', 'Supporter': 'supporter', 'Stadium': 'stadium'}
LOCK_PASSIVE = {
    'item': 'ITEM_LOCK_PASSIVE',
    'supporter': 'SUPPORTER_LOCK_PASSIVE',
    'stadium': 'STADIUM_LOCK_PASSIVE',
}


def passive(mon: PokemonInPlay, catalog: CardCatalog, op: str) -> bool:
    return any(s.get('op') == op for s in catalog.rules(mon.top.logical_card_key).abilities)


def _rule_passives(catalog: CardCatalog, key: str) -> list[Json]:
    r = catalog.rules(key)
    return list(r.abilities or r.passives)


def _norm_type(value: str) -> str:
    try:
        return normalize_energy_type(value)
    except ValueError:
        return normalized(value)


def _lock_info(state: MatchState, catalog: CardCatalog, player_id: str, kind: str) -> Json | None:
    lock = state.turn_flags.get(f'lock:{kind}')
    if lock and lock.get('owner') == player_id and state.turn_number <= int(lock.get('expiry', 0)):
        src_key = lock.get('source', '')
        src_name = catalog.name(src_key) if src_key and src_key in catalog.core else src_key
        return {
            'active': True,
            'source_name': src_name,
            'expiry_turn': int(lock['expiry']),
            'kind': 'attack',
        }
    opp = state.opponent(player_id)
    passive_op = LOCK_PASSIVE[kind]
    if opp.active is not None:
        akey = opp.active.top.logical_card_key
        for ab in catalog.rules(akey).abilities:
            if ab.get('op') == passive_op and ab.get('while', 'active') == 'active' and ab.get('while_active', True):
                return {
                    'active': True,
                    'source_name': catalog.name(akey),
                    'expiry_turn': state.turn_number,
                    'kind': 'passive',
                }
    for m in opp.board:
        mkey = m.top.logical_card_key
        for ab in catalog.rules(mkey).abilities:
            if ab.get('op') == passive_op and (ab.get('while') == 'board' or ab.get('while_active') is False):
                return {
                    'active': True,
                    'source_name': catalog.name(mkey),
                    'expiry_turn': state.turn_number,
                    'kind': 'passive',
                }
    return None


def locked(state: MatchState, catalog: CardCatalog, player_id: str, kind: str) -> bool:
    return _lock_info(state, catalog, player_id, kind) is not None


def active_locks(state: MatchState, catalog: CardCatalog, player_id: str) -> Json:
    """Projected lock banner map per shared-op-contract.md §4."""
    return {kind: _lock_info(state, catalog, player_id, kind) for kind in ('item', 'supporter', 'stadium')}


def has_condition_immunity(mon: PokemonInPlay, state: MatchState | None, catalog: CardCatalog,
                           condition: str | None = None) -> bool:
    if has_condition_immunity_energy(mon, catalog, state):
        return True
    for a in catalog.rules(mon.top.logical_card_key).abilities:
        if a.get('op') == 'CONDITION_IMMUNITY':
            cond_filter = a.get('condition')
            if not cond_filter or (condition is not None and str(cond_filter).casefold() == condition.casefold()):
                return True
    if state and state.stadium:
        for st in _rule_passives(catalog, state.stadium.logical_card_key):
            if st.get('op') == 'CONDITION_IMMUNITY':
                # Festival Grounds applies to Pokémon with energy attached (or all if no condition).
                when = st.get('when')
                if not when:
                    return bool(mon.attached_energy)
                if check_when_guard(state, catalog, st, mon=mon, owner=state.players[mon.top.owner_id]):
                    return True
    return False


def has_effect_immunity(mon: PokemonInPlay, state: MatchState | None, catalog: CardCatalog) -> bool:
    if has_effect_immunity_energy(mon, catalog, state):
        return True
    if state is not None:
        owner = state.players.get(mon.top.owner_id)
        if owner is not None:
            if mon is not owner.active and passive(mon, catalog, 'SELF_BENCH_SAFE'):
                return True
            for m in owner.board:
                for ab in catalog.rules(m.top.logical_card_key).abilities:
                    if ab.get('op') == 'EFFECT_IMMUNITY_AURA':
                        if not ab.get('filter') or matches(mon.top, ab['filter'], catalog, mon=mon, state=state):
                            return True
    return False


def retreat_cost(p: PlayerState, catalog: CardCatalog, state: MatchState | None = None) -> int:
    if not p.active:
        return 0
    mon = p.active
    top = catalog.get_core(mon.top.logical_card_key)
    cost = int(top['retreat_cost'])
    if top['stage'] == 'Basic' and any(passive(m, catalog, 'FREE_BASIC_RETREAT') for m in p.board):
        return 0
    if has_retreat_zero_energy(mon, catalog, state):
        return 0

    jammed = tools_jammed(state, catalog)
    if not jammed:
        for card in mon.attached_tools:
            steps = _rule_passives(catalog, card.logical_card_key)
            handled = False
            for st in steps:
                if st.get('op') != 'RETREAT_COST':
                    continue
                if st.get('filter') and not matches(mon.top, st['filter'], catalog, mon=mon, state=state):
                    continue
                handled = True
                if st.get('when_remaining_hp_max') is not None:
                    rem = hp_view(state, catalog, mon)['remaining_hp'] if state else max(0, top['hp'] - mon.total_damage)
                    if rem <= int(st['when_remaining_hp_max']):
                        return 0
                if st.get('absolute') is not None:
                    return max(0, int(st['absolute']))
                cost += int(st.get('delta', 0))
            if not handled:
                name = catalog.name(card.logical_card_key)
                if name == '氣球':
                    cost -= 2
                elif name == '大氣球' and top['stage'] == 'Stage 2':
                    return 0

        # Gravity Gemstone on opponent's active increases both actives' retreat cost.
        if state is not None:
            opp = state.opponent(p.player_id)
            if opp.active is not None:
                for card in opp.active.attached_tools:
                    for st in _rule_passives(catalog, card.logical_card_key):
                        if st.get('op') == 'RETREAT_COST' and st.get('scope') == 'both_board':
                            if not st.get('filter') or matches(mon.top, st['filter'], catalog, mon=mon, state=state):
                                cost += int(st.get('delta', 0))

    if state is not None:
        opp = state.opponent(p.player_id)
        for m in opp.board:
            for ab in catalog.rules(m.top.logical_card_key).abilities:
                if ab.get('op') == 'RETREAT_COST' and ab.get('scope') == 'opponent_active':
                    if not ab.get('filter') or matches(mon.top, ab['filter'], catalog, mon=mon, state=state):
                        cost += int(ab.get('delta', 0))

    if state is not None and state.stadium:
        for st in _rule_passives(catalog, state.stadium.logical_card_key):
            if st.get('op') != 'RETREAT_COST':
                continue
            if st.get('filter') and not matches(mon.top, st['filter'], catalog, mon=mon, state=state):
                continue
            if st.get('absolute') is not None:
                return max(0, int(st['absolute']))
            cost += int(st.get('delta', 0))

    return max(0, cost)


def afflicted(mon: PokemonInPlay, *conditions: str) -> bool:
    return any(value.casefold() in conditions for value in mon.special_conditions)


def _attack_cost_adjustments(state: MatchState, catalog: CardCatalog, p: PlayerState,
                             mon: PokemonInPlay, attack: AttackFacts) -> tuple[list[str], int]:
    """Return (adjusted_cost_list, any_color_reduction_count)."""
    opp = state.opponent(p.player_id)
    cost = attack.cost.copy()
    any_color_red = 0

    if passive(mon, catalog, 'PRIZE_COST_REDUCTION'):
        for _ in range(min(cost.count('Colorless'), opp.prizes_taken)):
            cost.remove('Colorless')

    # Cost increases (Stadiums like Nighttime Mine / Pokémon League HQ, or abilities).
    inc_sources: list[Json] = []
    if state.stadium:
        inc_sources.extend(_rule_passives(catalog, state.stadium.logical_card_key))
    for m in opp.board + p.board:
        inc_sources.extend(a for a in catalog.rules(m.top.logical_card_key).abilities
                           if a.get('op') == 'ATTACK_COST_INCREASE')
    for st in inc_sources:
        if st.get('op') != 'ATTACK_COST_INCREASE':
            continue
        if st.get('filter') and not matches(mon.top, st['filter'], catalog, mon=mon, state=state):
            continue
        cost.extend(['Colorless'] * int(st.get('amount', 1)))

    # Cost reductions (Pokémon abilities + attached Tools when not jammed).
    red_sources: list[Json] = list(catalog.rules(mon.top.logical_card_key).abilities)
    if not tools_jammed(state, catalog):
        for tool in mon.attached_tools:
            red_sources.extend(_rule_passives(catalog, tool.logical_card_key))
    for st in red_sources:
        if st.get('op') != 'ATTACK_COST_REDUCTION':
            continue
        if st.get('filter') and not matches(mon.top, st['filter'], catalog, mon=mon, state=state):
            continue
        if not check_when_guard(state, catalog, st, mon=mon, owner=p):
            continue
        amt = int(st.get('amount', 1))
        if st.get('any_color'):
            any_color_red += amt
        else:
            color = _norm_type(st.get('color', 'Colorless'))
            for _ in range(min(amt, cost.count(color))):
                cost.remove(color)
    return cost, any_color_red


def can_pay_effective_attack_cost(state: MatchState, catalog: CardCatalog, p: PlayerState,
                                  mon: PokemonInPlay, attack: AttackFacts) -> bool:
    cost, any_color_red = _attack_cost_adjustments(state, catalog, p, mon, attack)
    if any_color_red <= 0:
        return can_pay_energy_cost(mon, cost, catalog, state)
    if any_color_red >= len(cost):
        return True
    if any_color_red == 1:
        return any(can_pay_energy_cost(mon, cost[:i] + cost[i + 1:], catalog, state) for i in range(len(cost)))
    # General fallback for >= 2 any_color reductions: remove colored slots greedily or try combinations.
    from itertools import combinations
    keep = len(cost) - any_color_red
    for idxs in combinations(range(len(cost)), keep):
        if can_pay_energy_cost(mon, [cost[i] for i in idxs], catalog, state):
            return True
    return False


def can_attack(state: MatchState, catalog: CardCatalog, index: int, attack: AttackFacts) -> bool:
    p = state.current
    mon = p.active
    if not mon or (state.turn_number == 1 and p.player_id == state.first_player):
        return False
    if afflicted(mon, 'asleep', 'paralyzed') or attack.power in p.powers_used:
        return False
    lock = mon.effect_markers.get('attack_lock')
    if lock and lock['turn'] == state.turn_number and lock['index'] in (-1, index):
        return False
    opp = state.opponent(p.player_id)
    for ab in catalog.rules(mon.top.logical_card_key).abilities:
        if ab.get('op') == 'ATTACK_GUARD':
            board = opp.board if ab.get('scope') == 'opponent_board' else p.board
            filt = ab.get('filter', 'any')
            min_n = int(ab.get('min_board_match', 1))
            if sum(1 for m in board if matches(m.top, filt, catalog, mon=m, state=state)) < min_n:
                return False
    return can_pay_effective_attack_cost(state, catalog, p, mon, attack)


def _bonus(state: MatchState, catalog: CardCatalog, mod: Json) -> int:
    p, opp = state.current, state.opponent(state.active_player)
    op, n = mod['op'], mod['amount']
    if op == 'PRIZE_SCALING_DAMAGE':
        return n * opp.prizes_taken
    if op == 'BENCH_SCALING':
        return n * ((len(p.bench) if mod['scope'] != 'opponent' else 0)
                    + (len(opp.bench) if mod['scope'] != 'own' else 0))
    if op == 'RETREAT_SCALING':
        return n * retreat_cost(opp, catalog, state)
    if op == 'EX_SCALING':
        return n * sum(matches(m.top, 'ex', catalog) for m in opp.board)
    if op == 'FUSION_SCALING':
        return n * sum('fusion' in catalog.get_core(m.top.logical_card_key).get('tags', [])
                       or m.top.logical_card_key == 'pokemon::多龍巴魯托::hp150::d756ec355693d442' for m in p.board)
    if op == 'MILL_SCALING':
        cards = p.deck[:mod['count']]
        del p.deck[:mod['count']]
        p.discard.extend(cards)
        return n * sum(catalog.get_core(c.logical_card_key)['supertype'] == 'pokemon' and
                       normalized(catalog.name(c.logical_card_key)).startswith(mod['prefix']) for c in cards)
    if op == 'HAND_SCALING':
        return n * len(opp.hand)
    if op == 'COUNTER_SCALING':
        return n * p.active.damage_counters
    if op == 'ENERGY_SCALING':
        pool = {'both': [p.active, opp.active], 'opponent': [opp.active],
                'board': p.board, 'active': [p.active]}[mod['scope']]
        if mod['basic']:
            return n * sum(energy_kind(c, catalog) == 'basic' for m in pool for c in m.attached_energy)
        return n * sum(not mod['element'] or mod['element'] in unit.provides
                       for m in pool for unit in extract_energy_units(m, catalog, state))
    if op == 'COIN_FLIP_BONUS_DAMAGE':
        if mod.get('until_tails'):
            hits = 0
            while state.flip():
                hits += 1
            return hits * n
        times = mod.get('count', 1) or len(extract_energy_units(p.active, catalog, state))
        return n * sum(state.flip() for _ in range(times))
    if op == 'PIERCE_EFFECTS':
        return 0
    if op == 'BONUS':
        if mod['when'] == 'heads':
            return n if state.flip() else 0
        if mod['when'] == 'board_energy_min':
            elem = _norm_type(mod['element']) if mod.get('element') else None
            cnt = sum(1 for m in p.board for unit in extract_energy_units(m, catalog, state)
                      if not elem or elem in unit.provides)
            return n if cnt >= int(mod.get('min_count', 1)) else 0
        guard = {'opponent_damaged': opp.active.damage_counters, 'damaged': p.active.damage_counters,
                 'behind': len(p.prizes) > len(opp.prizes), 'last_three': len(opp.prizes) <= 3,
                 'ex': matches(opp.active.top, 'ex', catalog),
                 'stadium': state.stadium and state.stadium.owner_id == p.player_id,
                 'evolved': p.active.turn_evolved == state.turn_number}
        return n if guard[mod['when']] else 0
    raise ValueError(f'Unsupported attack modifier: {op}')


def _turn_boost_matches(state: MatchState, catalog: CardCatalog, boost: Json,
                        attacker_mon: PokemonInPlay, defender_mon: PokemonInPlay) -> bool:
    if boost.get('prefix'):
        if not normalized(catalog.name(attacker_mon.top.logical_card_key)).startswith(normalized(boost['prefix'])):
            return False
    if boost.get('filter'):
        if not matches(attacker_mon.top, boost['filter'], catalog, mon=attacker_mon, state=state):
            return False
    tf = boost.get('target_filter')
    if tf:
        is_attacker_scope = (boost.get('scope') == 'attacker'
                             or (boost.get('per_opp_prizes_taken') is not None
                                 and not boost.get('filter')
                                 and boost.get('scope') != 'defender'))
        if not is_attacker_scope and (boost.get('filter') or tf in ('ex', 'mega_ex', 'has_rule_box', 'tera') or boost.get('scope') == 'defender'):
            if not matches(defender_mon.top, tf, catalog, mon=defender_mon, state=state):
                return False
        else:
            if not matches(attacker_mon.top, tf, catalog, mon=attacker_mon, state=state):
                return False
    return True


def _name_matches_exclude(mon: PokemonInPlay, catalog: CardCatalog, exclude_name: str) -> bool:
    excl = normalized(exclude_name)
    key = mon.top.logical_card_key
    if normalized(catalog.name(key)) == excl:
        return True
    row = catalog.get_core(key)
    for field in ('enName', 'en_name', 'english_name'):
        val = row.get(field)
        if isinstance(val, str) and normalized(val) == excl:
            return True
    return False


def _compute_damage_pipeline(state: MatchState, catalog: CardCatalog,
                             p: PlayerState, opp: PlayerState,
                             attacker_mon: PokemonInPlay, target: PokemonInPlay,
                             amount: int, *, pierce_effects: bool = False,
                             pierce_wr: bool = False) -> tuple[int, Json]:
    """Pure, unified damage pipeline shared by _damage() and estimate_attack_damage()."""
    attacker = catalog.get_core(attacker_mon.top.logical_card_key)
    defender = catalog.get_core(target.top.logical_card_key)
    jammed = tools_jammed(state, catalog)
    if passive(attacker_mon, catalog, 'PIERCE_EFFECTS'):
        pierce_effects = True
    notes: list[str] = []
    weakness_applied = ''
    resistance_applied = ''
    survive_tool_id: str | None = None

    if target is opp.active:
        # 1. Turn-limited boosts (only during attacker's turn).
        if p.player_id == state.active_player:
            boost = state.turn_flags.get('attack_boost')
            if boost and normalized(catalog.name(attacker_mon.top.logical_card_key)).startswith(normalized(boost['prefix'])):
                amount += int(boost['amount'])
                notes.append(f'招式增傷 +{boost["amount"]}')
            for tb in state.turn_flags.get('turn_damage_boosts', []):
                if _turn_boost_matches(state, catalog, tb, attacker_mon, target):
                    delta = int(tb.get('amount', 0))
                    if tb.get('per_opp_prizes_taken'):
                        delta += int(tb['per_opp_prizes_taken']) * opp.prizes_taken
                    if delta:
                        amount += delta
                        notes.append(f'本回合增傷 +{delta}')

        # 2. Permanent DAMAGE_BOOST passives (abilities, tools, board auras, stadium).
        boost_sources: list[tuple[Json, str, str]] = []
        atk_name = catalog.name(attacker_mon.top.logical_card_key)
        for ab in catalog.rules(attacker_mon.top.logical_card_key).abilities:
            if ab.get('op') == 'DAMAGE_BOOST' and ab.get('scope') in (None, 'attached', 'self'):
                boost_sources.append((ab, atk_name, atk_name))
            elif ab.get('op') == 'MAX_HP' and ab.get('damage_boost'):
                boost_sources.append(({**ab, 'amount': ab['damage_boost']}, atk_name, atk_name))
        for m in p.board:
            mname = catalog.name(m.top.logical_card_key)
            for ab in catalog.rules(m.top.logical_card_key).abilities:
                if ab.get('op') == 'DAMAGE_BOOST' and ab.get('scope') in ('own_board', 'both_board'):
                    boost_sources.append((ab, mname, mname))
        if not jammed:
            for tool in attacker_mon.attached_tools:
                tname = catalog.name(tool.logical_card_key)
                tsteps = [s for s in _rule_passives(catalog, tool.logical_card_key) if s.get('op') == 'DAMAGE_BOOST']
                for st in tsteps:
                    boost_sources.append((st, tname, tname))
        if state.stadium:
            sname = catalog.name(state.stadium.logical_card_key)
            for st in _rule_passives(catalog, state.stadium.logical_card_key):
                if st.get('op') == 'DAMAGE_BOOST':
                    boost_sources.append((st, sname, sname))

        seen_non_stackable_boost: set[tuple] = set()
        for st, label, src_name in boost_sources:
            if st.get('exclude_name') and _name_matches_exclude(attacker_mon, catalog, str(st['exclude_name'])):
                continue
            if st.get('filter') and not matches(attacker_mon.top, st['filter'], catalog, mon=attacker_mon, state=state):
                continue
            if st.get('target_filter') and not matches(target.top, st['target_filter'], catalog, mon=target, state=state):
                continue
            if not check_when_guard(state, catalog, st, mon=attacker_mon, owner=p):
                continue
            delta = int(st.get('amount', 0))
            if not st.get('stackable', True):
                sig = (normalized(src_name), st.get('filter'), delta)
                if sig in seen_non_stackable_boost:
                    continue
                seen_non_stackable_boost.add(sig)
            if delta:
                amount += delta
                notes.append(f'{label} +{delta}')

        # 3. Weakness & Resistance (with WEAKNESS_OVERRIDE passive support, e.g. Fairy Zone).
        if not pierce_wr:
            attacker_types = {_norm_type(t) for t in attacker.get('types', [])}
            defender_types = {_norm_type(t) for t in defender.get('types', [])}
            weakness_override: Json | None = None
            wo_sources: list[Json] = [
                ab for m in p.board for ab in catalog.rules(m.top.logical_card_key).abilities
                if ab.get('op') == 'WEAKNESS_OVERRIDE' and ab.get('scope', 'opponent_board') in ('opponent_board', 'both_board')
            ]
            wo_sources.extend(
                ab for m in opp.board for ab in catalog.rules(m.top.logical_card_key).abilities
                if ab.get('op') == 'WEAKNESS_OVERRIDE' and ab.get('scope') == 'both_board'
            )
            if state.stadium:
                wo_sources.extend(
                    st for st in _rule_passives(catalog, state.stadium.logical_card_key)
                    if st.get('op') == 'WEAKNESS_OVERRIDE'
                )
            for wo in wo_sources:
                tt = wo.get('target_type')
                if not tt or _norm_type(tt) in defender_types:
                    weakness_override = wo
                    break

            if weakness_override is not None:
                nw = _norm_type(weakness_override['new_weakness'])
                mult = int(weakness_override.get('multiplier', 2))
                if nw in attacker_types:
                    amount = amount * mult
                    weakness_applied = f'×{mult}'
                    notes.append(f'弱點覆寫 {weakness_applied}')
            else:
                for affinity in defender.get('weaknesses', []):
                    symbol = affinity['type'] if isinstance(affinity, dict) else affinity
                    if _norm_type(symbol) in attacker_types:
                        amount = amount * 2
                        weakness_applied = '×2'
                        break

            for affinity in defender.get('resistances', []):
                symbol = affinity['type'] if isinstance(affinity, dict) else affinity
                if _norm_type(symbol) in attacker_types:
                    amount = amount - 30
                    resistance_applied = '-30'
                    break
    else:
        # Bench protections: Tera, Shadowy Darkness Energy, SELF_BENCH_SAFE, PROTECT_BENCH (all vs no_rule vs attached).
        protected = ('tera' in defender.get('rule_boxes', [])
                     or has_bench_safe_energy(target, catalog, state)
                     or passive(target, catalog, 'SELF_BENCH_SAFE'))
        if not protected:
            pb_sources: list[tuple[Json, PokemonInPlay | None]] = [
                (ab, m) for m in opp.board for ab in catalog.rules(m.top.logical_card_key).abilities
                if ab.get('op') == 'PROTECT_BENCH'
            ]
            if not jammed:
                for tool in target.attached_tools:
                    pb_sources.extend(
                        (st, target) for st in _rule_passives(catalog, tool.logical_card_key)
                        if st.get('op') == 'PROTECT_BENCH'
                    )
            for en in target.attached_energy:
                pb_sources.extend(
                    (st, target) for st in _rule_passives(catalog, en.logical_card_key)
                    if st.get('op') == 'PROTECT_BENCH'
                )
            if state.stadium:
                pb_sources.extend(
                    (st, None) for st in _rule_passives(catalog, state.stadium.logical_card_key)
                    if st.get('op') == 'PROTECT_BENCH'
                )
            target_rule_box = catalog.rules(target.top.logical_card_key).rule_box
            for st, src_mon in pb_sources:
                scope = st.get('scope', 'all')
                if st.get('filter') and not matches(target.top, st['filter'], catalog, mon=target, state=state):
                    continue
                if scope == 'all':
                    protected = True
                    break
                if scope == 'no_rule' and not target_rule_box:
                    protected = True
                    break
                if scope == 'attached' and src_mon is target:
                    protected = True
                    break
        if protected:
            amount = 0

    # 4. Damage reductions (defender abilities, tools, board auras, stadium, next_turn_dr).
    if amount > 0 and not pierce_effects:
        dr_sources: list[tuple[Json, str]] = [
            (ab, '對手減傷特性')
            for ab in catalog.rules(target.top.logical_card_key).abilities
            if ab.get('op') == 'DAMAGE_REDUCTION' and ab.get('scope') in (None, 'attached', 'self')
        ]
        for m in opp.board:
            for ab in catalog.rules(m.top.logical_card_key).abilities:
                if ab.get('op') == 'DAMAGE_REDUCTION' and ab.get('scope') in ('own_board', 'both_board'):
                    dr_sources.append((ab, catalog.name(m.top.logical_card_key)))
        if not jammed:
            for tool in target.attached_tools:
                tname = catalog.name(tool.logical_card_key)
                for st in _rule_passives(catalog, tool.logical_card_key):
                    if st.get('op') == 'DAMAGE_REDUCTION':
                        dr_sources.append((st, tname))
        if state.stadium:
            sname = catalog.name(state.stadium.logical_card_key)
            for st in _rule_passives(catalog, state.stadium.logical_card_key):
                if st.get('op') == 'DAMAGE_REDUCTION':
                    dr_sources.append((st, sname))

        seen_non_stackable_dr: set[tuple] = set()
        for st, label in dr_sources:
            if st.get('while_active') and target is not opp.active:
                continue
            if st.get('filter') and not matches(target.top, st['filter'], catalog, mon=target, state=state):
                continue
            if st.get('from_filter') and not matches(attacker_mon.top, st['from_filter'], catalog, mon=attacker_mon, state=state):
                continue
            if st.get('attacker_filter') and not matches(attacker_mon.top, st['attacker_filter'], catalog, mon=attacker_mon, state=state):
                continue
            if not check_when_guard(state, catalog, st, mon=target, owner=opp):
                continue
            amt = int(st.get('amount', 0))
            if not st.get('stackable', True):
                sig = (normalized(label), st.get('filter'), amt)
                if sig in seen_non_stackable_dr:
                    continue
                seen_non_stackable_dr.add(sig)
            if amt:
                amount -= amt
                notes.append(f'{label} -{amt}')

        for dr in state.turn_flags.get('next_turn_dr', []):
            if dr.get('owner') != opp.player_id or state.turn_number > int(dr.get('expiry', 0)):
                continue
            if dr.get('target') == 'own_active' and target is not opp.active:
                continue
            if dr.get('element') and _norm_type(dr['element']) not in [_norm_type(t) for t in defender.get('types', [])]:
                continue
            amt = int(dr.get('amount', 0))
            if amt:
                amount -= amt
                notes.append(f'減傷效果 -{amt}')

    # 5. PREVENT_EX_DAMAGE (abilities, Neutralization Zone stadium, Acerola's Mischief turn flag).
    if amount > 0 and not pierce_effects and matches(attacker_mon.top, 'ex', catalog, mon=attacker_mon, state=state):
        blocked_ex = False
        for ab in catalog.rules(target.top.logical_card_key).abilities:
            if ab.get('op') == 'PREVENT_EX_DAMAGE':
                stage = ab.get('stage', 'all')
                if stage == 'all' or attacker.get('stage') == stage:
                    blocked_ex = True
                    notes.append('對手特性免疫 ex 傷害')
                    break
        if not blocked_ex and state.stadium:
            for st in _rule_passives(catalog, state.stadium.logical_card_key):
                if st.get('op') == 'PREVENT_EX_DAMAGE':
                    stage = st.get('stage', 'all')
                    tfilt = st.get('filter')
                    target_ok = (matches(target.top, tfilt, catalog, mon=target, state=state)
                                 if tfilt else not catalog.rules(target.top.logical_card_key).rule_box)
                    if target_ok and (stage == 'all' or attacker.get('stage') == stage):
                        blocked_ex = True
                        notes.append(f'{catalog.name(state.stadium.logical_card_key)}免疫 ex 傷害')
                        break
        if not blocked_ex:
            for pe in state.turn_flags.get('prevent_ex_damage', []):
                if pe.get('owner') != opp.player_id or state.turn_number > int(pe.get('expiry', 0)):
                    continue
                if pe.get('target') == 'own_active' and pe.get('mon_id') and target.instance_id != pe['mon_id']:
                    continue
                blocked_ex = True
                notes.append('本回合免疫 ex 傷害')
                break
        if blocked_ex:
            amount = 0

    amount = max(0, amount)

    # 6. SURVIVE_FULL_HP (Pikachu ex / Survival Brace) using unified max_hp (R4).
    target_max = max_hp(state, catalog, target)
    if not pierce_effects and not target.total_damage and amount >= target_max:
        has_survive = passive(target, catalog, 'SURVIVE_FULL_HP')
        survive_label = '對手勤奮之心（滿血保留 10 HP）'
        if not has_survive and not jammed:
            for tool in target.attached_tools:
                for st in _rule_passives(catalog, tool.logical_card_key):
                    if st.get('op') == 'SURVIVE_FULL_HP':
                        has_survive = True
                        survive_label = f'{catalog.name(tool.logical_card_key)}（滿血保留 10 HP）'
                        if st.get('discard_self'):
                            survive_tool_id = tool.instance_id
                        break
                if has_survive:
                    break
        if has_survive:
            amount = max(0, target_max - 10)
            notes.append(survive_label)

    return amount, {
        'weakness_applied': weakness_applied,
        'resistance_applied': resistance_applied,
        'notes': notes,
        'survive_tool_id': survive_tool_id,
    }


def _trigger_on_damaged(state: MatchState, catalog: CardCatalog,
                        p: PlayerState, opp: PlayerState, target: PokemonInPlay) -> None:
    """Apply ON_DAMAGED triggers (Spiky Energy, Deluxe Bomb, Punk Helmet, Lucky Helmet, etc.)."""
    if target is not opp.active or not p.active:
        return
    # 1. Spiky Energy (not blocked by TOOL_JAM).
    spiky_cnt = sum(1 for e in target.attached_energy if energy_kind(e, catalog) == 'spiky')
    if spiky_cnt:
        p.active.damage_counters += 2 * spiky_cnt
        state.event('COUNTERS_PLACED', player_id=p.player_id, count=2 * spiky_cnt,
                    target_key=p.active.top.logical_card_key, target_id=p.active.instance_id)
    # 2. Defender Pokémon abilities.
    for ab in catalog.rules(target.top.logical_card_key).abilities:
        if ab.get('op') == 'ON_DAMAGED_COUNTERS':
            cnt = int(ab.get('count', 0))
            if cnt:
                p.active.damage_counters += cnt
                state.event('COUNTERS_PLACED', player_id=p.player_id, count=cnt,
                            target_key=p.active.top.logical_card_key, target_id=p.active.instance_id)
        elif ab.get('op') == 'ON_DAMAGED_DRAW':
            cnt = int(ab.get('count', 0))
            drawn = min(cnt, len(opp.deck))
            opp.draw(cnt)
            if drawn:
                state.event('DRAW', player_id=opp.player_id, count=drawn)
    # 3. Defender attached Tools (blocked by Jamming Tower TOOL_JAM).
    if not tools_jammed(state, catalog):
        for tool in target.attached_tools.copy():
            discard_tool = False
            for st in _rule_passives(catalog, tool.logical_card_key):
                if st.get('op') == 'ON_DAMAGED_COUNTERS':
                    cnt = int(st.get('count', 0))
                    if cnt:
                        p.active.damage_counters += cnt
                        state.event('COUNTERS_PLACED', player_id=p.player_id, count=cnt,
                                    target_key=p.active.top.logical_card_key, target_id=p.active.instance_id)
                    if st.get('discard_self'):
                        discard_tool = True
                elif st.get('op') == 'ON_DAMAGED_DRAW':
                    cnt = int(st.get('count', 0))
                    drawn = min(cnt, len(opp.deck))
                    opp.draw(cnt)
                    if drawn:
                        state.event('DRAW', player_id=opp.player_id, count=drawn)
            if discard_tool:
                opp.discard.append(take(target.attached_tools, tool.instance_id))


def _damage(state: MatchState, catalog: CardCatalog, target: PokemonInPlay, amount: int, *,
            pierce_effects: bool = False, pierce_wr: bool = False) -> None:
    p, opp = state.current, state.opponent(state.active_player)
    final_amount, details = _compute_damage_pipeline(
        state, catalog, p, opp, p.active, target, amount,
        pierce_effects=pierce_effects, pierce_wr=pierce_wr)
    if details.get('survive_tool_id'):
        if any(t.instance_id == details['survive_tool_id'] for t in target.attached_tools):
            opp.discard.append(take(target.attached_tools, details['survive_tool_id']))
    target.damage_counters += final_amount // 10
    zone = 'active' if target is opp.active else 'bench'
    state.event('DAMAGE', player_id=opp.player_id, amount=final_amount,
                target_key=target.top.logical_card_key,
                target_printing_id=target.top.printing_id,
                target_id=target.instance_id, target_zone=zone)
    if final_amount > 0:
        _trigger_on_damaged(state, catalog, p, opp, target)


def estimate_attack_damage(state: MatchState, catalog: CardCatalog, player_id: str, attack_index: int) -> Json:
    """Pure, side-effect-free damage preview for an active Pokémon's attack."""
    p = state.players.get(player_id)
    mon = p.active if p else None
    if not p or not mon:
        return {
            'base_damage': 0, 'bonus_damage': 0, 'energy_modifier': 0,
            'estimated_damage': 0, 'weakness_applied': '', 'resistance_applied': '',
            'modifier_notes': [], 'modifier_text': '', 'is_variable': False,
            'will_ko': False, 'defender_remaining_hp': None, 'energy_ready': False,
            'can_use': False,
        }
    attacks = catalog.rules(mon.top.logical_card_key).attacks
    if not 0 <= attack_index < len(attacks):
        return {
            'base_damage': 0, 'bonus_damage': 0, 'energy_modifier': 0,
            'estimated_damage': 0, 'weakness_applied': '', 'resistance_applied': '',
            'modifier_notes': [], 'modifier_text': '', 'is_variable': False,
            'will_ko': False, 'defender_remaining_hp': None, 'energy_ready': False,
            'can_use': False,
        }
    opp = state.opponent(player_id)
    target = opp.active
    a = attacks[attack_index]
    base_damage = a.damage
    bonus_damage = 0
    notes: list[str] = []
    is_variable = False
    pierce_effects = False
    pierce_wr = False

    for mod in a.modifiers:
        op, n = mod['op'], mod.get('amount', 0)
        if op == 'PIERCE_EFFECTS':
            pierce_effects = True
            if mod.get('pierce_wr'):
                pierce_wr = True
            notes.append('無視附加效果')
            continue
        if op == 'PRIZE_SCALING_DAMAGE':
            delta = n * opp.prizes_taken
            bonus_damage += delta
            if delta:
                notes.append(f'對手已取 {opp.prizes_taken} 張獎賞 +{delta}')
        elif op == 'BENCH_SCALING':
            cnt = ((len(p.bench) if mod['scope'] != 'opponent' else 0)
                   + (len(opp.bench) if mod['scope'] != 'own' else 0))
            delta = n * cnt
            bonus_damage += delta
            if delta:
                notes.append(f'備戰區 {cnt} 隻 +{delta}')
        elif op == 'RETREAT_SCALING':
            cnt = retreat_cost(opp, catalog, state) if target else 0
            delta = n * cnt
            bonus_damage += delta
            if delta:
                notes.append(f'對手撤退費 +{delta}')
        elif op == 'EX_SCALING':
            cnt = sum(matches(m.top, 'ex', catalog) for m in opp.board)
            delta = n * cnt
            bonus_damage += delta
            if delta:
                notes.append(f'對手 ex 數量 +{delta}')
        elif op == 'FUSION_SCALING':
            cnt = sum('fusion' in catalog.get_core(m.top.logical_card_key).get('tags', [])
                      or m.top.logical_card_key == 'pokemon::多龍巴魯托::hp150::d756ec355693d442' for m in p.board)
            delta = n * cnt
            bonus_damage += delta
            if delta:
                notes.append(f'匯流寶可夢 +{delta}')
        elif op == 'HAND_SCALING':
            cnt = len(opp.hand)
            delta = n * cnt
            bonus_damage += delta
            if delta:
                notes.append(f'對手手牌 {cnt} 張 +{delta}')
        elif op == 'COUNTER_SCALING':
            cnt = mon.damage_counters
            delta = n * cnt
            bonus_damage += delta
            if delta:
                notes.append(f'自身傷害指示物 +{delta}')
        elif op == 'ENERGY_SCALING':
            pool = {'both': [m for m in (mon, target) if m], 'opponent': [target] if target else [],
                    'board': p.board, 'active': [mon]}[mod['scope']]
            if mod['basic']:
                cnt = sum(energy_kind(c, catalog) == 'basic' for m in pool for c in m.attached_energy)
            else:
                cnt = sum(not mod['element'] or mod['element'] in unit.provides
                          for m in pool for unit in extract_energy_units(m, catalog, state))
            delta = n * cnt
            bonus_damage += delta
            if delta:
                notes.append(f'能量加成 +{delta}')
        elif op == 'BONUS':
            when = mod['when']
            if when == 'heads':
                is_variable = True
                notes.append(f'擲硬幣正面 +{n}')
            elif when == 'board_energy_min':
                elem = _norm_type(mod['element']) if mod.get('element') else None
                cnt = sum(1 for m in p.board for unit in extract_energy_units(m, catalog, state)
                          if not elem or elem in unit.provides)
                if cnt >= int(mod.get('min_count', 1)):
                    bonus_damage += n
                    notes.append(f'場上能量達標 +{n}')
            else:
                checks = {
                    'opponent_damaged': (bool(target and target.damage_counters), '對手已受傷'),
                    'damaged': (bool(mon.damage_counters), '自身已受傷'),
                    'behind': (len(p.prizes) > len(opp.prizes), '獎賞卡落後'),
                    'last_three': (len(opp.prizes) <= 3, '對手剩餘獎賞 ≤3'),
                    'ex': (bool(target and matches(target.top, 'ex', catalog)), '對 ex 加成'),
                    'stadium': (bool(state.stadium and state.stadium.owner_id == p.player_id), '己方競技場'),
                    'evolved': (mon.turn_evolved == state.turn_number, '本回合進化'),
                }
                active_cond, label = checks.get(when, (False, '條件加成'))
                if active_cond:
                    bonus_damage += n
                    notes.append(f'{label} +{n}')
        elif op == 'COIN_FLIP_BONUS_DAMAGE':
            is_variable = True
            notes.append(f'擲硬幣決定（正面 ×{n}）')
        elif op == 'MILL_SCALING':
            is_variable = True
            notes.append(f'棄牌庫頂決定（每張 ×{n}）')
        elif op == 'SELF_ENERGY_DISCARD_DAMAGE':
            is_variable = True
            notes.append(f'丟棄能量增傷（每張 +{n}）')
        elif op == 'SELF_COUNTER_DAMAGE':
            is_variable = True
            notes.append(f'自放指示物增傷（每個 ×{n}）')

    energy_mod = compute_energy_damage_modifier(mon, catalog, active_target=True)
    raw_base = base_damage + bonus_damage
    weakness_applied = ''
    resistance_applied = ''
    defender_remaining_hp = None
    estimated = 0

    if target:
        defender_remaining_hp = hp_view(state, catalog, target)['remaining_hp']

    if raw_base > 0:
        amount = raw_base + energy_mod
        if energy_mod:
            notes.append(f'特殊能量 ({energy_mod:+d})')
        if target:
            estimated, details = _compute_damage_pipeline(
                state, catalog, p, opp, mon, target, amount,
                pierce_effects=pierce_effects, pierce_wr=pierce_wr)
            weakness_applied = details['weakness_applied']
            resistance_applied = details['resistance_applied']
            notes.extend(details['notes'])
        else:
            estimated = max(0, amount)

    if afflicted(mon, 'confused'):
        notes.append('自身混亂（攻擊前需擲硬幣）')
    elif afflicted(mon, 'asleep'):
        notes.append('睡眠中無法攻擊')
    elif afflicted(mon, 'paralyzed'):
        notes.append('麻痺中無法攻擊')

    energy_ready = can_pay_effective_attack_cost(state, catalog, p, mon, a)
    can_use = (player_id == state.active_player and state.phase == Phase.MAIN
               and not state.pending_prompt and can_attack(state, catalog, attack_index, a))
    will_ko = bool(target and estimated > 0 and defender_remaining_hp is not None and estimated >= defender_remaining_hp)

    return {
        'base_damage': base_damage,
        'bonus_damage': bonus_damage,
        'energy_modifier': energy_mod,
        'estimated_damage': estimated,
        'weakness_applied': weakness_applied,
        'resistance_applied': resistance_applied,
        'modifier_notes': notes,
        'modifier_text': ' · '.join(notes),
        'is_variable': is_variable,
        'will_ko': will_ko,
        'defender_remaining_hp': defender_remaining_hp,
        'energy_ready': energy_ready,
        'can_use': can_use,
    }


def _variable_attack(state: MatchState, catalog: CardCatalog, mod: Json, hit: Json) -> None:
    p, element = state.current, mod.get('element')
    zone = mod.get('zone', 'active')
    if zone == 'hand':
        options = [c.instance_id for c in p.hand if energy_kind(c, catalog) == 'basic'
                   and (not element or element in catalog.get_core(c.logical_card_key)['types'])]
    else:
        pool = p.board if zone == 'board' else p.bench if zone == 'bench' else [p.active]
        options = list(dict.fromkeys(u.source_instance_id for mon in pool
                                    for u in extract_energy_units(mon, catalog, state)
                                    if not element or element in u.provides))
    then = rule('VARIABLE_HIT', zone=zone, hit=hit, amount=mod['amount'],
                recycle=mod.get('recycle'), to_hand=mod.get('to_hand'))
    if not options or mod.get('all'):
        state.enqueue({**then, 'selection': options})
    else:
        ask(state, Q.CHOOSE_CARDS if zone == 'hand' else Q.CHOOSE_ENERGY_DISCARD, p.player_id,
            '選擇要丟棄的能量', options, then, 0, mod.get('limit', len(options)), zone=zone, filter='energy')


def attack(state: MatchState, catalog: CardCatalog, index: int) -> None:
    p = state.current
    a = catalog.rules(p.active.top.logical_card_key).attacks[index]
    state.enqueue(rule('KNOCK_OUT'), rule('END_TURN'))
    if afflicted(p.active, 'confused') and not state.flip():
        p.active.damage_counters += 3
        state.event('CONFUSION_DAMAGE', player_id=p.player_id, amount=30,
                    target_key=p.active.top.logical_card_key,
                    target_printing_id=p.active.top.printing_id,
                    target_id=p.active.instance_id, target_zone='active')
        return
    if a.power:
        p.powers_used.append(a.power)
    active_modifier = compute_energy_damage_modifier(p.active, catalog, active_target=True)
    bench_modifier = compute_energy_damage_modifier(p.active, catalog, active_target=False)
    base, variable = a.damage, None
    pierce_effects = False
    pierce_wr = False
    for mod in a.modifiers:
        if mod['op'] in ('SELF_ENERGY_DISCARD_DAMAGE', 'SELF_COUNTER_DAMAGE'):
            variable = mod
        elif mod['op'] == 'PIERCE_EFFECTS':
            pierce_effects = True
            if mod.get('pierce_wr'):
                pierce_wr = True
        else:
            base += _bonus(state, catalog, mod)
    # Compute energy modifiers before any attack discards, including for bench hits.
    state.enqueue(*[{**e, 'energy_modifier': bench_modifier, 'attack_index': index} for e in a.effects])
    hit = rule('ACTIVE_HIT', base=base, modifier=active_modifier,
               pierce_effects=pierce_effects, pierce_wr=pierce_wr)
    if variable and variable['op'] == 'SELF_COUNTER_DAMAGE':
        ask(state, Q.CHOOSE_OPTION, p.player_id, '選擇放置的傷害指示物數量',
            [str(n) for n in range(variable['limit'] + 1)],
            rule('SELF_COUNTER_HIT', hit=hit, amount=variable['amount']))
    elif variable:
        _variable_attack(state, catalog, variable, hit)
    else:
        state.enqueue(hit)


def _apply_condition(mon: PokemonInPlay, condition: str, state: MatchState | None = None,
                     catalog: CardCatalog | None = None) -> bool:
    if catalog is not None and has_condition_immunity(mon, state, catalog, condition=condition):
        return False
    exclusive = {'asleep', 'paralyzed', 'confused'}
    remove = exclusive if condition.casefold() in exclusive else {condition.casefold()}
    mon.special_conditions[:] = [v for v in mon.special_conditions if v.casefold() not in remove]
    mon.special_conditions.append(condition)
    return True


def _apply_post_attack_energy_returns(state: MatchState) -> None:
    """Return Boomerang Energy (re-attach) and Nitro Fire Energy (to hand) after attack."""
    for entry in state.turn_flags.pop('boomerang_return', []):
        pl = state.players.get(entry['player_id'])
        if not pl:
            continue
        mon = next((m for m in pl.board if m.instance_id == entry['mon_id']), None)
        if mon and any(c.instance_id == entry['card_id'] for c in pl.discard):
            mon.attached_energy.append(take(pl.discard, entry['card_id']))
    for entry in state.turn_flags.pop('nitro_return', []):
        pl = state.players.get(entry['player_id'])
        if pl and any(c.instance_id == entry['card_id'] for c in pl.discard):
            pl.hand.append(take(pl.discard, entry['card_id']))


def resolve_combat(state: MatchState, catalog: CardCatalog, step: Json) -> None:
    """Resolve one attack or generic effect; no turn transition until all prompts finish."""
    op, p, opp = step['op'], state.current, state.opponent(state.active_player)
    is_attack_effect = step.get('attack_index') is not None
    if op == 'ACTIVE_HIT':
        if step['base'] > 0 and opp.active is not None:
            _damage(state, catalog, opp.active, step['base'] + step['modifier'],
                    pierce_effects=bool(step.get('pierce_effects')),
                    pierce_wr=bool(step.get('pierce_wr')))
    elif op == 'SELF_COUNTER_HIT':
        count = int(step['selection'][0])
        p.active.damage_counters += count
        state.enqueue({**step['hit'], 'base': count * step['amount']})
    elif op == 'VARIABLE_HIT':
        chosen = step['selection']
        zones = [(None, p.hand)] if step['zone'] == 'hand' else [(m, m.attached_energy) for m in p.board]
        for owner_mon, zone in zones:
            for ref in ids(zone):
                if ref in chosen:
                    card = take(zone, ref)
                    if step.get('to_hand'):
                        p.hand.append(card)
                    elif step['recycle']:
                        p.deck.append(card)
                    else:
                        p.discard.append(card)
                        if owner_mon is not None:
                            _track_post_attack_energy(state, catalog, owner_mon, card, 'attack')
        if step['recycle']:
            state.shuffle(p.deck)
        hit = step['hit']
        state.enqueue({**hit, 'base': hit['base'] + len(chosen) * step['amount']})
    elif op == 'RECOIL':
        if p.active:
            p.active.damage_counters += step['amount'] // 10
    elif op == 'RETREAT_LOCK':
        if opp.active and not (is_attack_effect and has_effect_immunity(opp.active, state, catalog)):
            opp.active.effect_markers['retreat_lock'] = state.turn_number + 1
    elif op == 'ATTACK_LOCK':
        if p.active:
            p.active.effect_markers['attack_lock'] = {'turn': state.turn_number + 2,
                                                      'index': -1 if step.get('all') else step.get('attack_index', -1)}
    elif op in ('ITEM_LOCK', 'SUPPORTER_LOCK', 'STADIUM_LOCK'):
        kind = op.split('_')[0].casefold()
        victim = opp.player_id
        src_key = p.active.top.logical_card_key if p.active else ''
        state.turn_flags[f'lock:{kind}'] = {
            'owner': victim, 'scope': 'hand', 'expiry': state.turn_number + 1, 'source': src_key,
        }
        state.event('LOCK', player_id=victim, lock=kind, expiry_turn=state.turn_number + 1, source_key=src_key)
    elif op == 'APPLY_CONDITION':
        if not step.get('heads') or state.flip():
            target_mode = step.get('target', 'opponent_active')
            targets: list[tuple[PlayerState, PokemonInPlay]] = []
            if target_mode == 'self_active':
                if p.active:
                    targets.append((p, p.active))
            elif target_mode == 'both_active':
                if p.active:
                    targets.append((p, p.active))
                if opp.active:
                    targets.append((opp, opp.active))
            else:
                if opp.active:
                    targets.append((opp, opp.active))
            excl = step.get('exclude_filter')
            for owner_pl, tmon in targets:
                if excl and matches(tmon.top, excl, catalog, mon=tmon, state=state):
                    continue
                if owner_pl is opp and is_attack_effect and has_effect_immunity(tmon, state, catalog):
                    continue
                if _apply_condition(tmon, step['condition'], state, catalog):
                    state.event('CONDITION', player_id=owner_pl.player_id, condition=step['condition'],
                                target_key=tmon.top.logical_card_key,
                                target_printing_id=tmon.top.printing_id,
                                target_id=tmon.instance_id, target_zone='active')
    elif op == 'DISCARD_ALL_ENERGY':
        if p.active and (not step.get('tails') or not state.flip()):
            refs = {u.source_instance_id for u in extract_energy_units(p.active, catalog, state)
                    if not step.get('element') or step['element'] in u.provides}
            for ref in ids(p.active.attached_energy):
                if ref in refs:
                    card = take(p.active.attached_energy, ref)
                    p.discard.append(card)
                    _track_post_attack_energy(state, catalog, p.active, card, 'attack')
    elif op == 'KO_OPP_ACTIVE':
        if (not step.get('coin') or state.flip()) and opp.active:
            if not (is_attack_effect and has_effect_immunity(opp.active, state, catalog)):
                needed = (max_hp(state, catalog, opp.active) + 9) // 10
                opp.active.damage_counters = max(opp.active.damage_counters, needed)
    elif op == 'PLACE_COUNTERS':
        target_mode = step.get('target')
        count = int(step.get('count', 1))
        if target_mode == 'own_active':
            if p.active:
                p.active.damage_counters += count
                state.event('COUNTERS_PLACED', player_id=p.player_id, count=count,
                            target_key=p.active.top.logical_card_key, target_id=p.active.instance_id)
            return
        if target_mode == 'opponent_active':
            if step.get('per_own_hand'):
                count = len(p.hand) * int(step['per_own_hand'])
            if opp.active and count > 0 and not (is_attack_effect and has_effect_immunity(opp.active, state, catalog)):
                opp.active.damage_counters += count
                state.event('COUNTERS_PLACED', player_id=opp.player_id, count=count,
                            target_key=opp.active.top.logical_card_key, target_id=opp.active.instance_id)
            return
        use_bench = (target_mode == 'opponent_bench') or (target_mode is None and step.get('bench', True))
        pool = opp.bench if use_bench else opp.board
        if not pool:
            return
        if step.get('distribute'):
            ask(state, Q.CHOOSE_POKEMON_TARGET, p.player_id, f'分配 {count} 個傷害指示物', ids(pool),
                rule('COUNTERS_ASSIGN', attack_index=step.get('attack_index')),
                0, count, side='opponent', distribution=True, total=count)
        else:
            num_targets = min(len(pool), int(step.get('targets', 1)))
            ask(state, Q.CHOOSE_POKEMON_TARGET, p.player_id, f'選擇放置 {count} 個傷害指示物的對手寶可夢', ids(pool),
                rule('TARGET_HIT', counters=True, count=count, attack_index=step.get('attack_index')),
                num_targets, num_targets, side='opponent')
    elif op == 'COUNTERS_ASSIGN':
        total_placed = 0
        for mon_id, n in Counter(step.get('selection', [])).items():
            tmon = opp.pokemon(mon_id)
            if is_attack_effect and has_effect_immunity(tmon, state, catalog):
                continue
            tmon.damage_counters += n
            total_placed += n
        if total_placed:
            state.event('COUNTERS_PLACED', player_id=opp.player_id, count=total_placed)
    elif op == 'BENCH_DAMAGE':
        pool = opp.bench if step.get('bench', True) else opp.board
        tfilt = step.get('target_filter')
        if tfilt:
            pool = [m for m in pool if matches(m.top, tfilt, catalog, mon=m, state=state)]
        if pool:
            dmg = step.get('amount', 0) + step.get('energy_modifier', 0)
            if step.get('all'):
                for tmon in pool:
                    _damage(state, catalog, tmon, dmg)
            else:
                n = min(len(pool), int(step.get('count', 1)))
                ask(state, Q.CHOOSE_POKEMON_TARGET, p.player_id, '選擇對手的寶可夢', ids(pool),
                    rule('TARGET_HIT', counters=False, amount=dmg), n, n, side='opponent')
    elif op == 'TARGET_HIT':
        for target_id in step['selection']:
            tmon = opp.pokemon(target_id)
            if step['counters']:
                if is_attack_effect and has_effect_immunity(tmon, state, catalog):
                    continue
                cnt = int(step.get('count', 1))
                tmon.damage_counters += cnt
                state.event('COUNTERS_PLACED', player_id=opp.player_id, count=cnt,
                            target_key=tmon.top.logical_card_key, target_id=tmon.instance_id)
            else:
                _damage(state, catalog, tmon, step['amount'])
    elif op == 'HEAVY_BATON_MOVE':
        owner = state.players[step['player_id']]
        avail = [cid for cid in step['card_ids'] if any(c.instance_id == cid for c in owner.discard)]
        if not avail or not owner.bench:
            return
        max_n = min(int(step.get('count', 3)), len(avail))
        ask(state, Q.CHOOSE_CARDS, owner.player_id, '沉重接力棒：選擇最多3張基本能量移往備戰區', avail,
            rule('ATTACH_SELECTED', zone='discard', player_id=owner.player_id,
                 step=rule('ATTACH_ENERGY_FROM_DECK', bench=True, zone='discard', filter='basic_energy')),
            0, max_n, zone='discard', filter='basic_energy', destination='attach')
    else:
        run_effect(state, catalog, step)


def checkup(state: MatchState, catalog: CardCatalog) -> None:
    state.phase = Phase.BETWEEN_TURNS
    _apply_post_attack_energy_returns(state)
    limit = state.turn_flags.pop('end_hand_limit', None)
    if limit is not None and len(state.current.hand) > limit:
        state.current.deck.extend(state.current.hand)
        state.current.hand.clear()
        state.shuffle(state.current.deck)
        state.current.draw(limit)

    # END_OF_TURN_ATTACH_ENERGY (e.g. Powerglass) on current player's active Pokémon.
    eot_steps: list[Json] = []
    if state.current.active and not tools_jammed(state, catalog):
        for tool in state.current.active.attached_tools:
            for st in _rule_passives(catalog, tool.logical_card_key):
                if st.get('op') == 'END_OF_TURN_ATTACH_ENERGY':
                    zone = st.get('zone', 'discard')
                    filt = st.get('filter', 'basic_energy')
                    cards = [c for c in getattr(state.current, zone) if matches(c, filt, catalog)]
                    if cards:
                        eot_steps.append(rule(
                            'ATTACH_ENERGY_FROM_DECK',
                            zone=zone, filter=filt, count=int(st.get('count', 1)),
                            self_only=True, optional=True,
                        ))

    for mon in state.current.board:
        for card in mon.attached_energy.copy():
            if energy_kind(card, catalog) == 'ignition':
                state.current.discard.append(take(mon.attached_energy, card.instance_id))

    poison_bonus_steps = []
    if state.stadium:
        poison_bonus_steps = [st for st in _rule_passives(catalog, state.stadium.logical_card_key)
                              if st.get('op') == 'POISON_COUNTERS']

    for p in (state.current, state.opponent(state.active_player)):
        mon = p.active
        if not mon:
            continue
        if has_condition_immunity(mon, state, catalog):
            mon.special_conditions.clear()
            continue
        for condition in ('poisoned', 'burned', 'asleep', 'paralyzed'):
            if not afflicted(mon, condition):
                continue
            if has_condition_immunity(mon, state, catalog, condition=condition):
                mon.special_conditions[:] = [v for v in mon.special_conditions if v.casefold() != condition]
                continue
            damage = {'poisoned': 1, 'burned': 2}.get(condition, 0)
            if condition == 'poisoned':
                for pst in poison_bonus_steps:
                    if not pst.get('filter') or matches(mon.top, pst['filter'], catalog, mon=mon, state=state):
                        damage += int(pst.get('delta', 0))
            if damage > 0:
                mon.damage_counters += damage
                state.event('CHECKUP_DAMAGE', player_id=p.player_id, condition=condition, amount=damage * 10,
                            target_key=mon.top.logical_card_key,
                            target_printing_id=mon.top.printing_id,
                            target_id=mon.instance_id, target_zone='active')
            if ((condition in ('burned', 'asleep') and state.flip())
                    or (condition == 'paralyzed' and p is state.current)):
                mon.special_conditions[:] = [v for v in mon.special_conditions if v.casefold() != condition]

    # CHECKUP_COUNTERS abilities (e.g. Froslass 冰冷之帳, Team Rocket's Tyranitar 揚沙).
    for src_pl in (state.current, state.opponent(state.active_player)):
        for src_mon in src_pl.board:
            for ab in catalog.rules(src_mon.top.logical_card_key).abilities:
                if ab.get('op') != 'CHECKUP_COUNTERS':
                    continue
                if ab.get('while_active') and src_mon is not src_pl.active:
                    continue
                cnt = int(ab.get('count', 1))
                if cnt <= 0:
                    continue
                scope = ab.get('scope', 'both_board')
                if scope == 'opponent_board':
                    tpls = [state.opponent(src_pl.player_id)]
                elif scope == 'own_board':
                    tpls = [src_pl]
                else:
                    tpls = [src_pl, state.opponent(src_pl.player_id)]
                excl = normalized(ab['exclude_name']) if ab.get('exclude_name') else ''
                for tpl in tpls:
                    for tmon in tpl.board:
                        if excl and normalized(catalog.name(tmon.top.logical_card_key)) == excl:
                            continue
                        if ab.get('requires_ability') and not catalog.get_core(tmon.top.logical_card_key).get('abilities'):
                            continue
                        if ab.get('filter') and not matches(tmon.top, ab['filter'], catalog, mon=tmon, state=state):
                            continue
                        tmon.damage_counters += cnt
                        state.event('COUNTERS_PLACED', player_id=tpl.player_id, count=cnt,
                                    target_key=tmon.top.logical_card_key, target_id=tmon.instance_id)

    state.enqueue(*eot_steps, rule('KNOCK_OUT'), rule('NEXT_TURN'))


def _prize_delta(state: MatchState, catalog: CardCatalog, owner: PlayerState,
                 recipient: PlayerState, mon: PokemonInPlay) -> int:
    """Compute net prize modification from PRIZE_MOD, Legacy Energy, and EXTRA_PRIZE_ON_KO."""
    delta = 0
    is_opp_attack_ko = (owner.player_id != state.active_player
                        and not mon.effect_markers.get('self_ko')
                        and state.phase == Phase.MAIN)
    mod_sources: list[tuple[Json, str]] = [
        (ab, catalog.name(mon.top.logical_card_key))
        for ab in catalog.rules(mon.top.logical_card_key).abilities
        if ab.get('scope') in (None, 'attached', 'self')
    ]
    for bm in owner.board:
        bname = catalog.name(bm.top.logical_card_key)
        for ab in catalog.rules(bm.top.logical_card_key).abilities:
            if ab.get('op') == 'PRIZE_MOD' and ab.get('scope') == 'own_board':
                mod_sources.append((ab, bname))
    if not tools_jammed(state, catalog):
        for tool in mon.attached_tools:
            tname = catalog.name(tool.logical_card_key)
            mod_sources.extend((st, tname) for st in _rule_passives(catalog, tool.logical_card_key))
    if state.stadium:
        sname = catalog.name(state.stadium.logical_card_key)
        mod_sources.extend((st, sname) for st in _rule_passives(catalog, state.stadium.logical_card_key))

    seen_non_stackable_pm: set[tuple] = set()
    attacker_is_ex = bool(is_opp_attack_ko and state.current.active
                          and matches(state.current.active.top, 'ex', catalog, mon=state.current.active, state=state))
    for st, src_name in mod_sources:
        if st.get('op') != 'PRIZE_MOD':
            continue
        if st.get('from_ex') and not attacker_is_ex:
            continue
        if st.get('filter') and not matches(mon.top, st['filter'], catalog, mon=mon, state=state):
            continue
        if not check_when_guard(state, catalog, st, mon=mon, owner=owner):
            continue
        d = int(st.get('delta', 0))
        if not st.get('stackable', True):
            sig = (normalized(src_name), st.get('filter'), d)
            if sig in seen_non_stackable_pm:
                continue
            seen_non_stackable_pm.add(sig)
        delta += d

    if is_opp_attack_ko:
        if (any(energy_kind(e, catalog) == 'legacy' for e in mon.attached_energy)
                and 'LEGACY_ENERGY' not in owner.powers_used):
            delta -= 1
            owner.powers_used.append('LEGACY_ENERGY')
        for entry in state.turn_flags.get('extra_prize_on_ko', []):
            if entry.get('owner') == recipient.player_id:
                delta += int(entry.get('amount', 1))
    return delta


def knock_out(state: MatchState, catalog: CardCatalog) -> None:
    """Remove all defeated Pokémon before checking wins or asking for replacements."""
    _apply_post_attack_energy_returns(state)
    order = [state.opponent(state.active_player), state.current]
    awards: dict[str, int] = {}
    on_ko_steps: list[Json] = []
    jammed = tools_jammed(state, catalog)

    for p in order:
        for mon in list(p.board):
            key = mon.top.logical_card_key
            rules = catalog.rules(key)
            doll = rules.trainer.get('op') == 'PLAY_DOLL'
            if mon.total_damage < max_hp(state, catalog, mon):
                continue
            was_active = mon is p.active
            zone = 'active' if was_active else 'bench'
            is_self_ko = bool(mon.effect_markers.get('self_ko'))
            is_opp_ko = (p.player_id != state.active_player and not is_self_ko)
            recipient = state.opponent(p.player_id)

            # Collect ON_KO tool triggers before discarding attachments.
            if is_opp_ko and state.phase == Phase.MAIN and not jammed:
                for tool in mon.attached_tools:
                    for st in _rule_passives(catalog, tool.logical_card_key):
                        if st.get('op') == 'ON_KO_SEARCH' and p.deck:
                            on_ko_steps.append(rule(
                                'SEARCH_DECK', filter='any', count=int(st.get('count', 3)),
                                destination='hand', optional=True, player_id=p.player_id,
                            ))
                        elif st.get('op') == 'ON_KO_MOVE_ENERGY' and was_active:
                            base_retreat = int(catalog.get_core(key).get('retreat_cost', 0))
                            if base_retreat >= int(st.get('min_retreat', 4)):
                                filt = st.get('filter', 'basic_energy')
                                matched_ids = [e.instance_id for e in mon.attached_energy if matches(e, filt, catalog)]
                                if matched_ids:
                                    on_ko_steps.append(rule(
                                        'HEAVY_BATON_MOVE', player_id=p.player_id,
                                        card_ids=matched_ids, count=int(st.get('count', 3)),
                                    ))

            base_prizes = 0 if doll else rules.prize_value
            prize_mod = 0 if doll else _prize_delta(state, catalog, p, recipient, mon)
            n = max(0, min(len(recipient.prizes), base_prizes + prize_mod))

            if was_active:
                p.active = None
            else:
                p.bench.remove(mon)
            p.discard.extend(mon.evolution_stack + mon.attached_energy + mon.attached_tools)

            if is_opp_ko:
                state.turn_flags.setdefault('ko_by_turn', {})[p.player_id] = state.turn_number

            recipient.hand.extend(recipient.prizes[:n])
            del recipient.prizes[:n]
            recipient.prizes_taken += n
            awards[recipient.player_id] = awards.get(recipient.player_id, 0) + n
            state.event('KNOCK_OUT', player_id=p.player_id, prizes=n,
                        card_key=key, printing_id=mon.top.printing_id,
                        target_zone=zone, winner_id=recipient.player_id)
            if n > 0:
                state.event('PRIZE', player_id=recipient.player_id, count=n, prizes=n)

    wins = {}
    for pid in awards:
        reasons = []
        if not state.players[pid].prizes:
            reasons.append('PRIZES')
        if not state.opponent(pid).board:
            reasons.append('NO_POKEMON')
        if reasons:
            wins[pid] = reasons
    if wins:
        best = [pid for pid in wins if len(wins[pid]) == max(map(len, wins.values()))]
        if len(best) == 1:
            state.finish(best[0], wins[best[0]][0])
        else:
            state.finish(None, 'SIMULTANEOUS_KO')
    else:
        followups = list(on_ko_steps)
        followups.extend(rule('PROMOTE', player_id=p.player_id) for p in order if not p.active and p.bench)
        if followups:
            state.enqueue(*followups)
        sync_bench_limits(state, catalog)
