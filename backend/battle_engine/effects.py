"""Card-zone operations, trigger guards and resumable non-combat effects."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from typing import Iterable

from .catalog import CardCatalog, normalize_energy_type, normalized
from .energy import energy_kind, extract_energy_units
from .evolution_chains import resolve_basic_for_stage2, resolve_evolves_from
from .facts import rule
from .hp_rules import hp_view, max_hp
from .models import CardInstance, Json, MatchState, PlayerState, PokemonInPlay
from .prompts import PromptType as Q, ask


def take(zone: list[CardInstance], instance_id: str) -> CardInstance:
    index = next(i for i, card in enumerate(zone) if card.instance_id == instance_id)
    return zone.pop(index)


def ids(items: Iterable[CardInstance | PokemonInPlay]) -> list[str]:
    return [item.instance_id for item in items]


def _norm_type(value: str) -> str:
    try:
        return normalize_energy_type(value)
    except ValueError:
        return normalized(value)


def _match_atom(card: CardInstance, atom: str, catalog: CardCatalog,
                mon: PokemonInPlay | None = None, state: MatchState | None = None) -> bool:
    atom = atom.strip()
    if not atom or atom == 'any':
        return True
    key = card.logical_card_key
    row = catalog.get_core(key)
    rules = catalog.rules(key)
    supertype = row['supertype']
    stage = row.get('stage', '')
    basic = supertype == 'pokemon' and stage == 'Basic'
    is_basic_energy = 'Basic Energy' in row.get('subtypes', [])
    boxes = {normalized(b).replace('-', '') for b in row.get('rule_boxes', [])}
    norm_types = {_norm_type(t) for t in row.get('types', [])}
    raw_name = catalog.name(key)
    norm_name = normalized(raw_name)

    if ':' in atom:
        head, arg = atom.split(':', 1)
        head = head.strip().casefold()
        arg = arg.strip()
        if head == 'energy':
            return supertype == 'energy' and _norm_type(arg) in norm_types
        if head == 'basic_energy':
            return is_basic_energy and _norm_type(arg) in norm_types
        if head == 'type':
            return _norm_type(arg) in norm_types
        if head == 'basic_type':
            return basic and _norm_type(arg) in norm_types
        if head == 'hp_max':
            return supertype == 'pokemon' and int(row.get('hp', 0)) <= int(arg)
        if head == 'hp_min':
            return supertype == 'pokemon' and int(row.get('hp', 0)) >= int(arg)
        if head == 'remaining_hp_max':
            if mon is None:
                return False
            rem = hp_view(state, catalog, mon)['remaining_hp'] if state is not None else max(0, int(row.get('hp', 0)) - mon.total_damage)
            return rem <= int(arg)
        if head == 'name':
            return norm_name == normalized(arg)
        if head == 'prefix':
            return norm_name.startswith(normalized(arg))
        if head == 'name_contains':
            return normalized(arg) in norm_name
        return False

    tok = atom.casefold()
    if tok in ('pokemon', 'trainer', 'energy'):
        return supertype == tok
    if tok == 'basic':
        return basic
    if tok == 'stage1':
        return supertype == 'pokemon' and stage == 'Stage 1'
    if tok == 'stage2':
        return supertype == 'pokemon' and stage == 'Stage 2'
    if tok == 'evolution':
        return supertype == 'pokemon' and stage in ('Stage 1', 'Stage 2')
    if tok == 'basic70':
        return basic and int(row.get('hp', 0)) <= 70
    if tok == 'plain_pokemon':
        return supertype == 'pokemon' and not rules.rule_box
    if tok == 'plain_basic':
        return basic and not rules.rule_box
    if tok == 'no_rule_box':
        return not rules.rule_box
    if tok == 'has_rule_box':
        return bool(rules.rule_box)
    if tok == 'ex':
        return supertype == 'pokemon' and (norm_name.endswith('ex') or 'ex' in boxes or rules.mega)
    if tok == 'mega_ex':
        return supertype == 'pokemon' and (rules.mega or 'mega' in boxes)
    if tok == 'tera':
        return 'tera' in boxes
    if tok in ('future', 'ancient'):
        tags_all = boxes | {normalized(t) for t in row.get('subtypes', [])} | {normalized(t) for t in row.get('tags', [])}
        zh_tok = '未來' if tok == 'future' else '古代'
        return tok in tags_all or zh_tok in tags_all
    if tok == 'item':
        return supertype == 'trainer' and rules.trainer_type == 'Item'
    if tok == 'tool':
        return supertype == 'trainer' and rules.trainer_type == 'Pokémon Tool'
    if tok == 'stadium':
        return supertype == 'trainer' and rules.trainer_type == 'Stadium'
    if tok == 'supporter':
        return supertype == 'trainer' and rules.trainer_type == 'Supporter'
    if tok == 'basic_energy':
        return is_basic_energy
    if tok == 'special_energy':
        return supertype == 'energy' and not is_basic_energy
    if tok == 'water_pokemon':
        return supertype == 'pokemon' and 'Water' in norm_types
    if tok == 'lightning_basic':
        return basic and 'Lightning' in norm_types
    if tok == 'pokemon_or_basic_energy':
        return supertype == 'pokemon' or is_basic_energy
    return False


def _split_top_level(expr: str, sep: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    for i, ch in enumerate(expr):
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth = max(0, depth - 1)
        elif ch == sep and depth == 0:
            parts.append(expr[start:i])
            start = i + 1
    parts.append(expr[start:])
    return parts


def matches(card: CardInstance, kind: str | None, catalog: CardCatalog, *,
            mon: PokemonInPlay | None = None, state: MatchState | None = None) -> bool:
    """Composable filter matcher supporting ',' (AND), '|' (OR), '!' (NOT), and '(...)'."""
    if not kind:
        return True
    expr = kind.strip()
    if not expr or expr == 'any':
        return True
    # Strip matching outer parentheses when they wrap the whole expression.
    while expr.startswith('(') and expr.endswith(')'):
        depth = 0
        wraps = True
        for i, ch in enumerate(expr):
            if ch == '(':
                depth += 1
            elif ch == ')':
                depth -= 1
                if depth == 0 and i < len(expr) - 1:
                    wraps = False
                    break
        if wraps:
            expr = expr[1:-1].strip()
        else:
            break
    # Top-level OR
    or_parts = _split_top_level(expr, '|')
    if len(or_parts) > 1:
        return any(matches(card, part, catalog, mon=mon, state=state) for part in or_parts)
    # Top-level AND
    and_parts = _split_top_level(expr, ',')
    if len(and_parts) > 1:
        return all(matches(card, part, catalog, mon=mon, state=state) for part in and_parts)
    # Prefix NOT
    if expr.startswith('!'):
        return not matches(card, expr[1:], catalog, mon=mon, state=state)
    return _match_atom(card, expr, catalog, mon=mon, state=state)


def effective_max_bench(state: MatchState, catalog: CardCatalog, p: PlayerState) -> int:
    """Compute effective bench limit, supporting BENCH_LIMIT stadiums like Area Zero Underdepths."""
    if state.stadium:
        srules = catalog.rules(state.stadium.logical_card_key)
        for st in (srules.abilities or srules.passives):
            if st.get('op') == 'BENCH_LIMIT':
                req = st.get('requires')
                if not req or any(matches(m.top, req, catalog, mon=m, state=state) for m in p.board):
                    return max(p.max_bench_size, int(st.get('limit', 8)))
                return min(p.max_bench_size, 5)
    return p.max_bench_size


def sync_bench_limits(state: MatchState, catalog: CardCatalog) -> None:
    """Recompute bench limits for both players and enqueue TRIM_BENCH when over cap."""
    has_stadium_bench_limit = False
    limit_val = 5
    requires = None
    if state.stadium:
        srules = catalog.rules(state.stadium.logical_card_key)
        for st in (srules.abilities or srules.passives):
            if st.get('op') == 'BENCH_LIMIT':
                has_stadium_bench_limit = True
                limit_val = int(st.get('limit', 8))
                requires = st.get('requires')
                break
    order = [state.current, state.opponent(state.active_player)]
    trims: list[Json] = []
    for p in order:
        if has_stadium_bench_limit and (not requires or any(matches(m.top, requires, catalog, mon=m, state=state) for m in p.board)):
            if p.max_bench_size < limit_val:
                p.max_bench_size = limit_val
        elif p.max_bench_size > 5:
            p.max_bench_size = 5
        if len(p.bench) > p.max_bench_size:
            trims.append(rule('TRIM_BENCH', player_id=p.player_id, limit=p.max_bench_size))
    if trims:
        state.enqueue(*trims)


def can_evolve(state: MatchState, catalog: CardCatalog, mon: PokemonInPlay, card: CardInstance,
               *, candy: bool = False) -> bool:
    # Neither player may evolve during their own first turn.
    if state.turn_number <= 2 or mon.turn_played == state.turn_number or mon.turn_evolved == state.turn_number:
        return False
    top, new = catalog.get_core(mon.top.logical_card_key), catalog.get_core(card.logical_card_key)
    if new['supertype'] != 'pokemon':
        return False
    previous = new.get('evolves_from_name') or resolve_evolves_from(
        catalog.name(card.logical_card_key), new.get('stage', ''))
    if not previous:
        return False
    old_name = normalized(catalog.name(mon.top.logical_card_key))
    if candy:
        if top['stage'] != 'Basic' or new['stage'] != 'Stage 2':
            return False
        if new.get('basic_name'):
            return normalized(new['basic_name']) == old_name
        if any(stage['stage'] == 'Stage 1' and normalized(stage['evolves_from_name']) == old_name
               for stage in map(catalog.get_core, catalog.keys_named(previous))):
            return True
        basic = resolve_basic_for_stage2(catalog.name(card.logical_card_key), previous)
        return bool(basic and normalized(basic) == old_name)
    if normalized(previous) != old_name:
        return False
    return (top['stage'], new['stage']) in {('Basic', 'Stage 1'), ('Stage 1', 'Stage 2'), ('Basic', '其他')}


def queue_trigger(state: MatchState, catalog: CardCatalog, mon: PokemonInPlay, when: str) -> None:
    """Trigger 'bench', 'evolve', or 'promote' abilities on `mon`."""
    p = state.current
    key = mon.top.logical_card_key
    loc_abilities = catalog.get_locale(key).get('abilities', [])
    for index, step in enumerate(catalog.rules(key).abilities):
        if step.get('trigger') != when or not ready(state, catalog, step, mon=mon):
            continue
        if step.get('optional'):
            label = (step.get('label')
                     or (loc_abilities[index].get('name', '') if index < len(loc_abilities) else '')
                     or '特性')
            ask(state, Q.CHOOSE_OPTION, p.player_id,
                f'是否使用特性「{label}」？',
                [{'id': 'yes', 'label': '使用'}],
                rule('TRIGGER_ACCEPT', mon_id=mon.instance_id, ability_index=index,
                     trigger_when=when, step=deepcopy(step)),
                0, 1, trigger=when, source_key=key, public=True)
        else:
            mon.ability_used_this_turn = True
            if step.get('once'):
                state.turn_flags[step['once']] = True
            if step.get('once_family'):
                state.turn_flags[f'family:{step["once_family"]}'] = True
            inner = {k: v for k, v in step.items() if k not in ('once', 'once_family', 'trigger')}
            inner['_source_mon_id'] = mon.instance_id
            state.enqueue(inner)


def evolve(state: MatchState, catalog: CardCatalog, mon: PokemonInPlay, card: CardInstance) -> None:
    mon.evolution_stack.append(card)
    mon.turn_evolved = state.turn_number
    mon.clear_effects()
    mon.ability_used_this_turn = False
    queue_trigger(state, catalog, mon, 'evolve')


def check_when_guard(state: MatchState, catalog: CardCatalog, step: Json,
                     mon: PokemonInPlay | None = None, *, owner: PlayerState | None = None,
                     from_hand: bool = False) -> bool:
    """Evaluate universal once/once_family/power/guard/when preconditions."""
    p = owner or state.current
    opp = state.opponent(p.player_id)
    if step.get('behind') and len(p.prizes) <= len(opp.prizes):
        return False
    if step.get('once') and step['once'] in state.turn_flags:
        return False
    if step.get('once_family') and state.turn_flags.get(f'family:{step["once_family"]}'):
        return False
    if step.get('power') and step['power'] in p.powers_used:
        return False
    if step.get('tera') and not any(matches(m.top, 'tera', catalog, mon=m, state=state) for m in p.board):
        return False

    def _check_flag(flag: str) -> bool:
        if flag == 'behind':
            return len(p.prizes) > len(opp.prizes)
        if flag == 'own_ko_last_turn':
            return state.turn_flags.get('ko_by_turn', {}).get(p.player_id) == state.turn_number - 1
        if flag == 'first_turn':
            return state.turn_number <= 2
        if flag == 'not_first_turn':
            return state.turn_number > 2
        if flag == 'second_player_first_turn':
            return state.turn_number == 2 and p.player_id != state.first_player
        if flag == 'only_card_in_hand':
            return len(p.hand) == (1 if from_hand else 0)
        if flag == 'played_supporter':
            return bool(p.supporter_played_this_turn)
        if flag == 'tera_in_play':
            return any(matches(m.top, 'tera', catalog, mon=m, state=state) for m in p.board)
        if flag == 'active_only':
            return mon is None or mon is p.active
        if flag == 'bench_only':
            return mon is not None and mon in p.bench
        if flag == 'poisoned':
            return mon is not None and any(c.casefold() == 'poisoned' for c in mon.special_conditions)
        return True

    guard = step.get('guard')
    if isinstance(guard, str) and not _check_flag(guard):
        return False

    when = step.get('when')
    if isinstance(when, str):
        if not _check_flag(when):
            return False
    elif isinstance(when, dict):
        if 'attached_energy' in when:
            if mon is None:
                return False
            want = when['attached_energy']
            if want is True or want is None:
                if not mon.attached_energy:
                    return False
            else:
                elem = _norm_type(str(want))
                if not any(elem in u.provides for u in extract_energy_units(mon, catalog, state)):
                    return False
        if 'behind' in when:
            if (len(p.prizes) > len(opp.prizes)) != bool(when['behind']):
                return False
        if 'own_ko_last_turn' in when:
            ko_last = state.turn_flags.get('ko_by_turn', {}).get(p.player_id) == state.turn_number - 1
            if ko_last != bool(when['own_ko_last_turn']):
                return False
        if 'first_turn' in when:
            if (state.turn_number <= 2) != bool(when['first_turn']):
                return False
        if 'not_first_turn' in when:
            if (state.turn_number > 2) != bool(when['not_first_turn']):
                return False
        if 'second_player_first_turn' in when:
            if (state.turn_number == 2 and p.player_id != state.first_player) != bool(when['second_player_first_turn']):
                return False
        if 'only_card_in_hand' in when:
            if (len(p.hand) == (1 if from_hand else 0)) != bool(when['only_card_in_hand']):
                return False
        if 'turn_le' in when:
            if state.turn_number > int(when['turn_le']):
                return False
        if 'active_only' in when:
            is_act = mon is None or mon is p.active
            if is_act != bool(when['active_only']):
                return False
        if 'bench_only' in when:
            is_bench = mon is not None and mon in p.bench
            if is_bench != bool(when['bench_only']):
                return False
        if 'tera_in_play' in when:
            has_tera = any(matches(m.top, 'tera', catalog, mon=m, state=state) for m in p.board)
            if has_tera != bool(when['tera_in_play']):
                return False
        if 'min_prizes' in when:
            if len(opp.prizes) < int(when['min_prizes']):
                return False
        if 'max_prizes' in when:
            if len(opp.prizes) > int(when['max_prizes']):
                return False
        if 'opp_prizes_max' in when:
            if len(opp.prizes) > int(when['opp_prizes_max']):
                return False
        if 'active_min_energy' in when:
            if p.active is None or len(extract_energy_units(p.active, catalog, state)) < int(when['active_min_energy']):
                return False
        if 'all_own_board_filter' in when:
            filt = str(when['all_own_board_filter'])
            if not (bool(p.board) and all(matches(m.top, filt, catalog, mon=m, state=state) for m in p.board)):
                return False
        if 'played_supporter' in when:
            if bool(p.supporter_played_this_turn) != bool(when['played_supporter']):
                return False
        if 'poisoned' in when:
            is_p = mon is not None and any(c.casefold() == 'poisoned' for c in mon.special_conditions)
            if is_p != bool(when['poisoned']):
                return False
        if 'board_name_contains' in when:
            needle = normalized(str(when['board_name_contains']))
            if not any(needle in normalized(catalog.name(m.top.logical_card_key)) for m in p.board):
                return False
    return True


def _candy_targets(state: MatchState, catalog: CardCatalog) -> list[PokemonInPlay]:
    return [mon for mon in state.current.board
            if any(can_evolve(state, catalog, mon, c, candy=True) for c in state.current.hand)]


def _targets(p: PlayerState, catalog: CardCatalog, step: Json, *,
             state: MatchState | None = None, mon: PokemonInPlay | None = None) -> list[PokemonInPlay]:
    if step.get('op') == 'HEAL':
        target_mode = step.get('target')
        pool = [p.active] if (target_mode == 'own_active' and p.active) else p.board
        tfilt = step.get('target_filter') or step.get('filter')
        out = []
        for m in pool:
            if not (m.damage_counters or (step.get('cure') and m.special_conditions)):
                continue
            if step.get('energy') and not any(step['energy'] in u.provides for u in extract_energy_units(m, catalog, state)):
                continue
            if tfilt and not matches(m.top, tfilt, catalog, mon=m, state=state):
                continue
            out.append(m)
        return out
    pool = p.bench if (step.get('bench') and not step.get('any_board')) else p.board
    if step.get('self_only'):
        pool = [mon] if mon is not None else ([p.active] if p.active else [])
    tfilt = step.get('target_filter')
    ttype = step.get('target_type')
    prevent_ko_dmg = int(step.get('damage_counters_on_target', 0)) * 10 if step.get('prevent_ko_target') else 0
    out_targets = []
    for m in pool:
        if ttype and _norm_type(ttype) not in [_norm_type(t) for t in catalog.get_core(m.top.logical_card_key)['types']]:
            continue
        if tfilt and not matches(m.top, tfilt, catalog, mon=m, state=state):
            continue
        if prevent_ko_dmg:
            rem = (hp_view(state, catalog, m)['remaining_hp']
                   if state is not None
                   else max(0, int(catalog.get_core(m.top.logical_card_key)['hp']) - m.total_damage))
            if rem <= prevent_ko_dmg:
                continue
        out_targets.append(m)
    return out_targets


def _switch_targets(p: PlayerState, catalog: CardCatalog, step: Json, *,
                    state: MatchState | None = None) -> list[PokemonInPlay]:
    pool = list(p.bench)
    if step.get('basic_only'):
        pool = [m for m in pool if matches(m.top, 'basic', catalog, mon=m, state=state)]
    if step.get('filter'):
        pool = [m for m in pool if matches(m.top, step['filter'], catalog, mon=m, state=state)]
    if step.get('exclude_name'):
        excl = normalized(str(step['exclude_name']))
        pool = [m for m in pool if normalized(catalog.name(m.top.logical_card_key)) != excl]
    if not step.get('element'):
        return pool
    elem = _norm_type(step['element'])
    eligible = [m for m in p.board if elem in [_norm_type(t) for t in catalog.get_core(m.top.logical_card_key)['types']]]
    return [m for m in pool if m in eligible] if p.active in eligible else []


def _opp_switch_targets(opp: PlayerState, catalog: CardCatalog, step: Json) -> list[PokemonInPlay]:
    if step.get('basic_only'):
        return [m for m in opp.bench if matches(m.top, 'basic', catalog)]
    return list(opp.bench)


def _water_moves(p: PlayerState, catalog: CardCatalog) -> dict[str, list[str]]:
    names = ('可達鴨', '墨海馬', '海星星', '寶石海星GX', '鯉魚王', '暴鯉龍', '拉普拉斯')
    targets = [m for m in p.board if catalog.name(m.top.logical_card_key).endswith(names)]
    return {u.source_instance_id: ids(t for t in targets if t is not m)
            for m in p.board if any(t is not m for t in targets)
            for u in extract_energy_units(m, catalog) if 'Water' in u.provides}


def _move_energy_sources(p: PlayerState, catalog: CardCatalog, step: Json,
                         mon: PokemonInPlay | None = None) -> list[str]:
    if len(p.board) < 2:
        return []
    from_zone = step.get('from_zone', 'own_board')
    to_zone = step.get('to_zone', 'own_board')
    to_self = bool(step.get('to_self'))
    if from_zone == 'own_active':
        if not p.active or not p.bench:
            return []
        src_mons = [p.active]
    elif to_zone == 'own_active':
        if not p.active:
            return []
        src_mons = p.bench
    elif to_self and mon is not None:
        src_mons = [m for m in p.board if m is not mon]
    else:
        src_mons = p.board
    filt = step.get('filter', 'energy')
    return [e.instance_id for m in src_mons for e in m.attached_energy if matches(e, filt, catalog)]


def _draw_per_count(state: MatchState, catalog: CardCatalog, step: Json) -> int:
    p, opp = state.current, state.opponent(state.active_player)
    metric = step.get('metric', 'opp_bench')
    if metric == 'opp_bench':
        n = len(opp.bench)
    elif metric == 'own_bench':
        n = len(p.bench)
    elif metric == 'opp_hand_pokemon':
        n = sum(1 for c in opp.hand if catalog.get_core(c.logical_card_key)['supertype'] == 'pokemon')
    elif metric == 'opp_ex':
        n = sum(1 for m in opp.board if matches(m.top, 'ex', catalog))
    elif metric == 'opp_mega_ex':
        n = sum(1 for m in opp.board if matches(m.top, 'mega_ex', catalog))
    elif metric == 'opp_prizes_taken':
        n = opp.prizes_taken
    else:
        n = 0
    if step.get('cap') is not None:
        n = min(n, int(step['cap']))
    return n


def _effective_filter(step: Json) -> str:
    filt = step.get('filter', 'any') or 'any'
    if step.get('name_contains'):
        return f"{filt},name_contains:{step['name_contains']}"
    return filt


def ready(state: MatchState, catalog: CardCatalog, step: Json, *,
          from_hand: bool = False, mon: PokemonInPlay | None = None) -> bool:
    """Authoritative preconditions. Never test for specific hits in a hidden deck."""
    if not step or not step.get('op') or step.get('op') == 'UNSUPPORTED':
        return False
    p, opp = state.current, state.opponent(state.active_player)
    op = step['op']
    if not check_when_guard(state, catalog, step, mon=mon, from_hand=from_hand):
        return False
    if op == 'SEQUENCE':
        steps = step.get('steps', [])
        if not steps:
            return False
        if not all(check_when_guard(state, catalog, child, mon=mon, from_hand=from_hand) for child in steps):
            return False
        non_terminal = [c for c in steps if c.get('op') not in ('END_TURN', 'UNSUPPORTED')]
        return any(ready(state, catalog, child, from_hand=from_hand, mon=mon) for child in (non_terminal or steps))
    if op == 'PLAY_DOLL':
        return len(p.bench) < effective_max_bench(state, catalog, p)
    if op == 'MOVE_WATER':
        return bool(_water_moves(p, catalog))
    if op == 'ATTACK_BOOST':
        return any(normalized(catalog.name(m.top.logical_card_key)).startswith(normalized(step['prefix'])) for m in p.board)
    if op in ('TURN_DAMAGE_BOOST', 'NEXT_TURN_DAMAGE_REDUCTION', 'EXTRA_PRIZE_ON_KO'):
        return True
    if op == 'PREVENT_DAMAGE_FROM_EX':
        return bool(p.board)
    if op == 'SWITCH_OPPONENT_ACTIVE':
        return bool(_opp_switch_targets(opp, catalog, step))
    if op == 'OPP_SELF_SWITCH':
        return bool(opp.bench)
    if op == 'SWITCH_OWN_ACTIVE':
        return bool(_switch_targets(p, catalog, step, state=state))
    if op == 'SWAP_SELF_ACTIVE':
        return mon is not None and mon in p.bench and p.active is not None
    if op == 'SWITCH_AND_MOVE_ENERGY':
        return bool(p.bench)
    if op == 'MOVE_ENERGY':
        return bool(_move_energy_sources(p, catalog, step, mon=mon))
    if op == 'RARE_CANDY_EVOLVE':
        return bool(_candy_targets(state, catalog))
    if op == 'EVOLVE_FROM_DECK':
        tfilt = step.get('target_filter')
        return bool(p.deck) and any(not tfilt or matches(m.top, tfilt, catalog, mon=m, state=state) for m in p.board)
    if op == 'DEVOLVE':
        board = opp.board if step.get('scope') == 'opponent_board' else p.board
        return any(len(m.evolution_stack) > 1 for m in board)
    if op == 'HEAL':
        return bool(_targets(p, catalog, step, state=state, mon=mon))
    if op == 'HEAL_SELF':
        target_m = mon or p.active
        return bool(target_m and (target_m.damage_counters or (step.get('cure') and target_m.special_conditions)))
    if op == 'DISCARD_COST_THEN_SEARCH':
        kind = step.get('filter', 'any')
        avail = sum(1 for c in p.hand if matches(c, kind, catalog)) - int(from_hand and kind == 'any')
        if kind != 'any':
            avail = min(avail, len(p.hand) - int(from_hand))
        if avail < step['count']:
            return False
        then_step = step.get('then')
        if not then_step:
            return True
        if then_step.get('op') == 'DRAW_UNTIL':
            return (check_when_guard(state, catalog, then_step, mon=mon)
                    and bool(p.deck)
                    and (bool(then_step.get('may_discard_first'))
                         or len(p.hand) - int(from_hand) - int(step['count']) < _draw_limit(state, then_step, catalog=catalog, p=p)))
        return ready(state, catalog, then_step, mon=mon)
    if op == 'DISCARD_SELF_ENERGY':
        if mon is None:
            return False
        filt = step.get('filter', 'energy')
        cnt = int(step.get('count', 1))
        if sum(1 for e in mon.attached_energy if matches(e, filt, catalog)) < cnt:
            return False
        return not step.get('then') or ready(state, catalog, step['then'], mon=mon)
    if op == 'BENCH_FROM_OPP_HAND':
        return bool(opp.hand) and len(opp.bench) < effective_max_bench(state, catalog, opp)
    if op == 'SELF_TO_TOP_DECK':
        return mon is not None and (not step.get('mill_bottom') or bool(p.deck))
    if op == 'REVEAL_OPP_HAND':
        return bool(opp.hand)
    if op == 'DISCARD_FROM_HAND':
        kind = step.get('filter', 'any')
        min_n = int(step.get('min', 0))
        avail = sum(1 for c in p.hand if matches(c, kind, catalog)) - int(from_hand and kind == 'any')
        return avail >= min_n
    if op == 'DISCARD_DRAW':
        kind = step.get('filter', 'any')
        min_n = int(step.get('min_discard', step.get('discard_count', 1)))
        self_sub = int(from_hand and kind in ('any', 'trainer', 'supporter', 'item', 'tool', 'stadium'))
        avail = sum(1 for c in p.hand if matches(c, kind, catalog)) - self_sub
        avail = min(avail, len(p.hand) - int(from_hand))
        return bool(p.deck) and avail >= min_n
    if op == 'SEARCH_DECK':
        dest = step.get('destination', 'hand')
        return bool(p.deck) and (dest != 'bench' or len(p.bench) < effective_max_bench(state, catalog, p))
    if op == 'SEARCH_DECK_MULTI':
        dest = step.get('destination', 'hand')
        return bool(p.deck) and (dest != 'bench' or len(p.bench) < effective_max_bench(state, catalog, p))
    if op == 'ATTACH_ENERGY_FROM_DECK':
        if not _targets(p, catalog, step, state=state, mon=mon):
            return False
        zone = step.get('zone', 'deck')
        if zone == 'discard':
            return any(matches(c, step.get('filter', 'energy'), catalog) for c in p.discard)
        if zone == 'hand':
            return any(matches(c, step.get('filter', 'energy'), catalog) for c in p.hand)
        return bool(p.deck)
    if op == 'RECOVER_DISCARD':
        return any(matches(c, _effective_filter(step), catalog) for c in p.discard)
    if op == 'DRAW_UNTIL':
        return bool(p.deck) and (bool(step.get('may_discard_first'))
                                 or len(p.hand) - int(from_hand) < _draw_limit(state, step, catalog=catalog, p=p))
    if op == 'DRAW':
        who = step.get('player', 'self')
        if who == 'opp':
            return bool(opp.deck)
        if who == 'both':
            return bool(p.deck or opp.deck)
        return bool(p.deck)
    if op == 'DRAW_PER':
        return bool(p.deck) and _draw_per_count(state, catalog, step) > 0
    if op == 'DISCARD_HAND_DRAW':
        return bool(p.deck)
    if op in ('LOOK_TOP', 'LOOK_BOTTOM'):
        if not p.deck:
            return False
        dest = step.get('destination', 'hand')
        if dest == 'bench':
            return len(p.bench) < effective_max_bench(state, catalog, p)
        if dest == 'attach':
            return bool(_targets(p, catalog, step, state=state, mon=mon))
        return True
    if op in ('IONO_SHUFFLE_DRAW', 'SHUFFLE_DRAW', 'BOTH_HAND_TO_BOTTOM'):
        return True
    if op == 'MOVE_COUNTERS':
        return any(m.damage_counters > 0 for m in p.board) and bool(opp.board)
    if op == 'SELF_KO_PLACE_COUNTERS':
        pool = opp.bench if step.get('target') == 'opponent_bench' else opp.board
        return bool(pool) and (mon is not None or bool(p.board))
    if op == 'PLACE_COUNTERS':
        use_bench = step.get('bench') and step.get('target') != 'opponent_any'
        pool = opp.bench if use_bench else opp.board
        return bool(pool)
    if op == 'RETURN_SELF_ALL':
        return bool(p.active)
    if op == 'SCOOP_UP':
        tfilt = step.get('target_filter', 'pokemon')
        return any(matches(m.top, tfilt, catalog, mon=m, state=state) for m in p.board)
    if op == 'HAND_TRIM':
        lim = int(step.get('limit', 5))
        return len(opp.hand) > lim or (step.get('scope', 'both') == 'both' and len(p.hand) - int(from_hand) > lim)
    if op == 'OPP_HAND_TO_BOTTOM':
        return bool(opp.hand) or bool(opp.deck)
    if op == 'DISCARD_OPP_HAND':
        return bool(opp.hand)
    if op == 'DISCARD_OPP_ENERGY':
        filt = step.get('filter', 'energy')
        mons = [opp.active] if (step.get('active_only') and opp.active) else ([] if step.get('active_only') else opp.board)
        return any(matches(e, filt, catalog) for m in mons for e in m.attached_energy)
    if op == 'DISCARD_TOOL':
        mons = opp.board if step.get('scope') == 'opponent' else p.board + opp.board
        return any(m.attached_tools for m in mons)
    if op == 'DISCARD_OPP_TOOL_SPECIAL_OR_STADIUM':
        return (bool(state.stadium)
                or any(m.attached_tools for m in opp.board)
                or any(matches(e, 'special_energy', catalog) for m in opp.board for e in m.attached_energy))
    if op == 'PUT_HAND_ON_TOP':
        return len(p.hand) - int(from_hand) >= int(step.get('count', 1))
    if op == 'HAND_TO_BOTTOM_DRAW':
        return len(p.hand) - int(from_hand) >= int(step.get('count', 1)) and bool(p.deck)
    if op == 'MILL':
        target_p = opp if step.get('target') == 'opponent' else p
        return bool(target_p.deck)
    if op == 'PRIZE_SHUFFLE_RESET':
        return bool(p.prizes)
    if op == 'DISCARD_STADIUM':
        return state.stadium is not None
    if op == 'APPLY_CONDITION':
        tgt = step.get('target', 'opponent_active')
        excl = step.get('exclude_filter')
        def _cond_ok(m: PokemonInPlay | None) -> bool:
            return m is not None and (not excl or not matches(m.top, excl, catalog, mon=m, state=state))
        if tgt == 'self_active':
            return _cond_ok(p.active)
        if tgt == 'both_active':
            return _cond_ok(p.active) or _cond_ok(opp.active)
        return _cond_ok(opp.active)
    if op == 'RETREAT_LOCK':
        return bool(opp.active)
    if op == 'ENERGY_DISCARD':
        return bool(p.active and p.active.attached_energy)
    if op in ('END_TURN', 'SHUFFLE', 'SWITCH_SELF_AFTER_ATTACK'):
        return op != 'SWITCH_SELF_AFTER_ATTACK' or bool(p.bench)
    return False


def _draw_limit(state: MatchState, step: Json, *, catalog: CardCatalog | None = None,
                p: PlayerState | None = None) -> int:
    if step.get('count_by_board_filter') and catalog is not None:
        owner = p or state.current
        filt = str(step['count_by_board_filter'])
        return sum(1 for m in owner.board if matches(m.top, filt, catalog, mon=m, state=state))
    return step.get('first', step['count']) if state.turn_number <= 2 else step['count']


def energy_prompt(state: MatchState, catalog: CardCatalog, count: int, reason: str, *,
                  element: str | None = None) -> None:
    p = state.current
    if not p.active:
        return
    units = Counter(u.source_instance_id for u in extract_energy_units(p.active, catalog, state)
                    if not element or _norm_type(element) in u.provides)
    count = min(count, sum(units.values()))
    if not count:
        return
    total = minimum = 0
    for n in sorted(units.values(), reverse=True):
        total += n
        minimum += 1
        if total >= count:
            break
    ask(state, Q.CHOOSE_ENERGY_DISCARD, p.player_id, f'選擇要丟棄的能量（需要{count}個）',
        [{'id': key, 'units': value} for key, value in units.items()], rule('PAY_ENERGY', reason=reason),
        minimum, count, required_units=count, reason=reason, zone='attached_energy')


def _choose_cards(state: MatchState, catalog: CardCatalog, step: Json) -> None:
    owner_id = step.get('player_id', state.active_player)
    p, op = state.players[owner_id], step['op']
    zone = step.get('zone', 'discard' if op == 'RECOVER_DISCARD' else 'deck')
    filt = _effective_filter(step)
    cards = [c for c in getattr(p, zone) if matches(c, filt, catalog)]
    # Deck search never exposes the original draw order. Even a failed search shuffles.
    if zone == 'deck':
        cards.sort(key=lambda c: c.instance_id)
    count = int(step.get('count', 1))
    dest = step.get('destination', 'hand')
    if dest == 'bench':
        count = min(count, effective_max_bench(state, catalog, p) - len(p.bench))
    if step.get('end'):
        state.enqueue(rule('END_TURN'))
    do_shuffle = step.get('shuffle', True)
    # top_deck shuffles BEFORE putting chosen cards on top (handled inside MOVE_CARDS).
    if do_shuffle and dest != 'top_deck' and (zone == 'deck' or dest == 'deck'):
        state.enqueue(rule('SHUFFLE', player_id=owner_id))
    if not cards or count <= 0:
        if do_shuffle and dest == 'top_deck' and zone == 'deck':
            state.enqueue(rule('SHUFFLE', player_id=owner_id))
        return
    different_types = bool(step.get('different_types'))
    different_names = bool(step.get('different_names'))
    options = [{'id': c.instance_id} for c in cards]
    if different_types:
        for opt, card in zip(options, cards):
            types = catalog.get_core(card.logical_card_key).get('types') or ['Colorless']
            opt['element'] = types[0]
    if different_names:
        for opt, card in zip(options, cards):
            opt['name'] = normalized(catalog.name(card.logical_card_key))
    attach = op == 'ATTACH_ENERGY_FROM_DECK'
    then = (rule('ATTACH_SELECTED', step=step, zone=zone, player_id=owner_id)
            if attach else rule('MOVE_CARDS', zone=zone, dest=dest, player_id=owner_id))
    title = '選擇要附加的能量' if attach else '從牌庫選牌' if zone == 'deck' else '從棄牌區選牌'
    if dest == 'split':
        title = '選擇不同屬性的基本能量（第一張加入手牌，第二張附加）'
        then = rule('SPLIT_ENERGY', player_id=owner_id)
    minimum = int(bool(step.get('required') or (op == 'RECOVER_DISCARD' and not step.get('optional'))))
    ask(state, Q.CHOOSE_CARDS, owner_id, title, options, then, minimum, count, zone=zone,
        filter=filt, destination='attach' if attach else dest,
        different_types=different_types, different_names=different_names)


def _attach_selected(state: MatchState, catalog: CardCatalog, step: Json) -> None:
    cards, spec = step['selection'], step['step']
    owner_id = step.get('player_id', state.active_player)
    p = state.players[owner_id]
    src_mon = next((m for m in p.board if m.instance_id == spec.get('_source_mon_id')), None)
    targets = _targets(p, catalog, spec, state=state, mon=src_mon)
    if not cards or not targets:
        return
    batch = cards if spec.get('together') else cards[:1]
    if len(batch) < len(cards):
        state.enqueue({**step, 'selection': cards[1:]})
    then = rule('ATTACH_TO_TARGET', cards=batch, zone=step['zone'], player_id=owner_id,
                damage_counters_on_target=int(spec.get('damage_counters_on_target', 0)),
                heal_target=int(spec.get('heal_target', 0)))
    if spec.get('self_only') or len(targets) == 1 and spec.get('auto_single'):
        state.enqueue({**then, 'selection': [targets[0].instance_id]})
    else:
        ask(state, Q.CHOOSE_POKEMON_TARGET, owner_id, '選擇要附加能量的寶可夢', ids(targets), then, side='own')


def _card_name_matches(card: CardInstance, target_name: str, catalog: CardCatalog) -> bool:
    want = normalized(target_name)
    if normalized(catalog.name(card.logical_card_key)) == want:
        return True
    row = catalog.get_core(card.logical_card_key)
    for field in ('enName', 'en_name', 'english_name'):
        val = row.get(field)
        if isinstance(val, str) and normalized(val) == want:
            return True
    return False


def _apply_heal(state: MatchState, catalog: CardCatalog, pid: str, mon: PokemonInPlay, step: Json) -> None:
    amount = int(step.get('amount', 0))
    if step.get('override_filter') and matches(mon.top, step['override_filter'], catalog, mon=mon, state=state):
        amount = int(step.get('override_amount', amount))
    if step.get('bonus_per_discard_name'):
        owner_p = state.players[pid]
        discard_pool = owner_p.discard
        if (discard_pool and state.event_log
                and state.event_log[-1].get('type') == 'PLAY_TRAINER'
                and state.event_log[-1].get('player_id') == pid
                and state.event_log[-1].get('card_key') == discard_pool[-1].logical_card_key):
            discard_pool = discard_pool[:-1]
        want_name = str(step['bonus_per_discard_name'])
        bonus_cnt = sum(1 for c in discard_pool if _card_name_matches(c, want_name, catalog))
        amount += int(step.get('bonus_amount', 0)) * bonus_cnt
    healed = min(mon.total_damage, amount)
    mon.damage_counters = max(0, mon.damage_counters - amount // 10)
    if step.get('cure'):
        mon.special_conditions.clear()
    if healed > 0:
        owner = state.players[mon.top.owner_id]
        state.event('HEAL', player_id=pid, amount=healed,
                    target_key=mon.top.logical_card_key,
                    target_id=mon.instance_id,
                    target_zone='active' if mon is owner.active else 'bench')


def run_effect(state: MatchState, catalog: CardCatalog, step: Json) -> None:
    op, p = step['op'], state.current
    pid, opp = p.player_id, state.opponent(p.player_id)
    selected = step.get('selection', [])

    if op == 'UNSUPPORTED':
        return
    elif op == 'SEQUENCE':
        src_id = step.get('_source_mon_id')
        children = step.get('steps', [])
        if src_id:
            children = [{**c, '_source_mon_id': src_id} if '_source_mon_id' not in c else c for c in children]
        state.enqueue(*children)
    elif op == 'TRIGGER_ACCEPT':
        if selected:
            mon = next((m for m in p.board if m.instance_id == step['mon_id']), None)
            st = deepcopy(step['step'])
            if mon is not None and ready(state, catalog, st, mon=mon):
                mon.ability_used_this_turn = True
                if st.get('once'):
                    state.turn_flags[st['once']] = True
                if st.get('once_family'):
                    state.turn_flags[f'family:{st["once_family"]}'] = True
                state.event('ABILITY', player_id=pid, card_key=mon.top.logical_card_key,
                            target_id=mon.instance_id, ability_index=step['ability_index'],
                            trigger=step['trigger_when'], accepted=True)
                inner = {k: v for k, v in st.items() if k not in ('once', 'once_family', 'trigger')}
                if inner.get('op') == 'DISCARD_STADIUM':
                    inner['optional'] = False
                inner['_source_mon_id'] = mon.instance_id
                state.enqueue(inner)
            else:
                state.event('ABILITY', player_id=pid, target_id=step['mon_id'],
                            trigger=step['trigger_when'], accepted=False, reason='not_ready')
        else:
            state.event('ABILITY', player_id=pid, target_id=step['mon_id'],
                        trigger=step['trigger_when'], accepted=False, reason='declined')
    elif op == 'ATTACK_BOOST':
        state.turn_flags['attack_boost'] = step
    elif op == 'TURN_DAMAGE_BOOST':
        state.turn_flags.setdefault('turn_damage_boosts', []).append(dict(step))
    elif op == 'NEXT_TURN_DAMAGE_REDUCTION':
        state.turn_flags.setdefault('next_turn_dr', []).append({
            'owner': pid,
            'expiry': state.turn_number + 1,
            'amount': int(step.get('amount', 0)),
            'target': step.get('target', 'own_board'),
            'element': step.get('element'),
        })
    elif op == 'PREVENT_DAMAGE_FROM_EX':
        state.turn_flags.setdefault('prevent_ex_damage', []).append({
            'owner': pid,
            'expiry': state.turn_number + int(step.get('turns', 1)),
            'target': step.get('target', 'own_active'),
            'mon_id': p.active.instance_id if (p.active and step.get('target') == 'own_active') else None,
        })
    elif op == 'EXTRA_PRIZE_ON_KO':
        state.turn_flags.setdefault('extra_prize_on_ko', []).append({
            'owner': pid,
            'amount': int(step.get('amount', 1)),
            'when': step.get('when'),
        })
    elif op == 'MOVE_WATER':
        moves = _water_moves(p, catalog)
        ask(state, Q.CHOOSE_CARDS, pid, '選擇要改附的水能量', moves, rule('MOVE_WATER_TARGETS', moves=moves),
            0, len(moves), zone='attached_energy', filter='Water')
    elif op == 'MOVE_WATER_TARGETS':
        state.enqueue(*(rule('MOVE_ONE', ref=ref, targets=step['moves'][ref]) for ref in selected))
    elif op == 'MOVE_ENERGY':
        src_mon = next((m for m in p.board if m.instance_id == step.get('_source_mon_id')), None)
        eligible = _move_energy_sources(p, catalog, step, mon=src_mon)
        if not eligible:
            return
        any_amt = bool(step.get('any_amount') or step.get('count', 1) == 0)
        max_n = len(eligible) if any_amt else min(int(step.get('count', 1)), len(eligible))
        min_n = 0 if (any_amt or step.get('optional')) else 1
        ask(state, Q.CHOOSE_CARDS, pid, '選擇要移動的能量', eligible,
            rule('MOVE_ENERGY_SELECTED', to_zone=step.get('to_zone', 'own_board'),
                 to_self=bool(step.get('to_self')), source_mon_id=step.get('_source_mon_id')),
            min_n, max_n, zone='attached_energy', filter=step.get('filter', 'energy'))
    elif op == 'MOVE_ENERGY_SELECTED':
        to_zone = step.get('to_zone', 'own_board')
        to_self = bool(step.get('to_self'))
        followups: list[Json] = []
        for ref in selected:
            source = next((m for m in p.board if ref in ids(m.attached_energy)), None)
            if source is None:
                continue
            if to_zone == 'own_active' and p.active and source is not p.active:
                p.active.attached_energy.append(take(source.attached_energy, ref))
            elif to_self and step.get('source_mon_id'):
                dst = next((m for m in p.board if m.instance_id == step['source_mon_id']), None)
                if dst and dst is not source:
                    dst.attached_energy.append(take(source.attached_energy, ref))
            else:
                targets = ids(m for m in p.board if m is not source)
                if targets:
                    followups.append(rule('MOVE_ONE', ref=ref, targets=targets))
        if followups:
            state.enqueue(*followups)
    elif op == 'MOVE_ONE':
        ask(state, Q.CHOOSE_POKEMON_TARGET, pid, '選擇要改附的寶可夢', step['targets'],
            rule('MOVE_FINISH', ref=step['ref']), side='own')
    elif op == 'MOVE_FINISH':
        source = next(m for m in p.board if step['ref'] in ids(m.attached_energy))
        p.pokemon(selected[0]).attached_energy.append(take(source.attached_energy, step['ref']))
    elif op == 'SWITCH_AND_MOVE_ENERGY':
        if not p.bench:
            return
        old_id = p.active.instance_id if p.active else ''
        ask(state, Q.CHOOSE_PROMOTION, pid, '選擇要交換上場的備戰寶可夢', ids(p.bench),
            rule('SWITCH_AND_MOVE_ENERGY_STEP2', old_active_id=old_id, max_energy=int(step.get('max_energy', 1))),
            side='own')
    elif op == 'SWITCH_AND_MOVE_ENERGY_STEP2':
        p.promote(selected[0])
        if p.active:
            state.event('PROMOTE', player_id=pid,
                        card_key=p.active.top.logical_card_key,
                        printing_id=p.active.top.printing_id,
                        target_id=p.active.instance_id, target_zone='active')
        old_mon = next((m for m in p.board if m.instance_id == step.get('old_active_id')), None)
        if old_mon and old_mon is not p.active and old_mon.attached_energy:
            ask(state, Q.CHOOSE_CARDS, pid, '選擇要移動到新戰鬥寶可夢的能量', ids(old_mon.attached_energy),
                rule('MOVE_TO_ACTIVE', from_mon_id=old_mon.instance_id),
                0, min(step['max_energy'], len(old_mon.attached_energy)), zone='attached_energy')
    elif op == 'MOVE_TO_ACTIVE':
        src = next((m for m in p.board if m.instance_id == step['from_mon_id']), None)
        if src and p.active:
            for ref in selected:
                p.active.attached_energy.append(take(src.attached_energy, ref))
    elif op == 'SPLIT_ENERGY':
        owner = state.players[step.get('player_id', pid)]
        if selected:
            owner.hand.append(take(owner.deck, selected[0]))
        if len(selected) > 1:
            state.enqueue(rule('ATTACH_SELECTED', selection=selected[1:], zone='deck',
                               player_id=owner.player_id, step=rule('ATTACH_ENERGY_FROM_DECK')))
    elif op == 'DRAW':
        if 'end_hand_limit' in step:
            state.turn_flags['end_hand_limit'] = step['end_hand_limit']
        who = step.get('player', 'self')
        targets = [p] if who == 'self' else [opp] if who == 'opp' else [p, opp]
        for pl in targets:
            if 'coin_heads' in step or 'coin_tails' in step:
                count = (int(step.get('coin_heads', step.get('count', 0))) if state.flip()
                         else int(step.get('coin_tails', step.get('count', 0))))
            else:
                count = int(step.get('count', 0))
            if step.get('active_bonus') and pl is p:
                src_mon = next((m for m in p.board if m.instance_id == step.get('_source_mon_id')), None)
                if src_mon is p.active:
                    count += int(step['active_bonus'])
            if 'bonus_name' in step and pl is p:
                count += 2 * sum(catalog.name(c.logical_card_key) == step['bonus_name'] for c in pl.discard[:-1])
            if pl is p and step.get('bonus_draw'):
                if 'bonus_if_hand_ge' in step and len(p.hand) >= int(step['bonus_if_hand_ge']):
                    count += int(step['bonus_draw'])
                if 'bonus_if_opp_prizes_le' in step and len(opp.prizes) <= int(step['bonus_if_opp_prizes_le']):
                    count += int(step['bonus_draw'])
            drawn = min(count, len(pl.deck))
            pl.draw(count)
            if drawn:
                state.event('DRAW', player_id=pl.player_id, count=drawn)
    elif op == 'DRAW_PER':
        count = _draw_per_count(state, catalog, step)
        drawn = min(count, len(p.deck))
        p.draw(count)
        if drawn:
            state.event('DRAW', player_id=pid, count=drawn)
    elif op == 'DRAW_UNTIL':
        if step.get('may_discard_first') and p.hand and not step.get('_discarded'):
            extra = ({'count_by_board_filter': step['count_by_board_filter']}
                     if step.get('count_by_board_filter') else {})
            ask(state, Q.CHOOSE_CARDS, pid, '可選擇丟棄任意張手牌再抽牌', ids(p.hand),
                rule('DRAW_UNTIL_AFTER_DISCARD', count=step.get('count', 0), first=step.get('first'), **extra),
                0, len(p.hand), zone='hand', destination='discard')
            return
        needed = max(0, _draw_limit(state, step, catalog=catalog, p=p) - len(p.hand))
        drawn = min(needed, len(p.deck))
        p.draw(needed)
        if drawn:
            state.event('DRAW', player_id=pid, count=drawn)
    elif op == 'DRAW_UNTIL_AFTER_DISCARD':
        for ref in selected:
            p.discard.append(take(p.hand, ref))
        extra = ({'count_by_board_filter': step['count_by_board_filter']}
                 if step.get('count_by_board_filter') else {})
        state.enqueue(rule('DRAW_UNTIL', count=step.get('count', 0), first=step.get('first'),
                           _discarded=True, **extra))
    elif op == 'DISCARD_HAND_DRAW':
        p.discard.extend(p.hand)
        p.hand.clear()
        drawn = min(step['count'], len(p.deck))
        p.draw(step['count'])
        if drawn:
            state.event('DRAW', player_id=pid, count=drawn)
    elif op == 'SHUFFLE_DRAW':
        p.deck.extend(p.hand)
        p.hand.clear()
        state.shuffle(p.deck)
        if 'coin_heads' in step or 'coin_tails' in step:
            target_draw = int(step.get('coin_heads', step['count'])) if state.flip() else int(step.get('coin_tails', step['count']))
        elif 'low_prizes' in step:
            threshold = int(step.get('low_threshold', step['low_prizes']))
            target_draw = int(step.get('six_prizes', 8)) if len(opp.prizes) <= threshold else int(step['count'])
        elif len(p.prizes) == 6 and 'six_prizes' in step:
            target_draw = int(step['six_prizes'])
        else:
            target_draw = int(step['count'])
        drawn = min(target_draw, len(p.deck))
        p.draw(target_draw)
        if drawn:
            state.event('DRAW', player_id=pid, count=drawn)
    elif op == 'IONO_SHUFFLE_DRAW':
        own_draw = step.get('own')
        other_draw = step.get('other')
        if step.get('coin') and own_draw is not None and other_draw is not None:
            if not state.flip():
                own_draw, other_draw = other_draw, own_draw
        for player, target_override in [(p, own_draw), (opp, other_draw)]:
            state.shuffle(player.hand)
            player.deck.extend(player.hand)
            player.hand.clear()
            target_draw = len(player.prizes) if target_override is None else int(target_override)
            drawn = min(target_draw, len(player.deck))
            player.draw(target_draw)
            if drawn:
                state.event('DRAW', player_id=player.player_id, count=drawn)
    elif op == 'BOTH_HAND_TO_BOTTOM':
        for player in (p, opp):
            state.shuffle(player.hand)
            player.deck.extend(player.hand)
            player.hand.clear()
    elif op == 'OPP_HAND_TO_BOTTOM':
        state.shuffle(opp.hand)
        opp.deck.extend(opp.hand)
        opp.hand.clear()
        draw_n = int(step.get('draw', 0))
        if draw_n > 0:
            drawn = min(draw_n, len(opp.deck))
            opp.draw(draw_n)
            if drawn:
                state.event('DRAW', player_id=opp.player_id, count=drawn)
    elif op == 'SHUFFLE':
        owner = state.players[step.get('player_id', pid)]
        state.shuffle(owner.deck)
    elif op in ('SEARCH_DECK', 'RECOVER_DISCARD', 'ATTACH_ENERGY_FROM_DECK'):
        if step.get('coin') and not state.flip():
            return
        if op == 'ATTACH_ENERGY_FROM_DECK' and step.get('each_bench'):
            owner_id = step.get('player_id', pid)
            owner = state.players[owner_id]
            zone = step.get('zone', 'deck')
            filt = _effective_filter(step)
            per_mon = max(1, int(step.get('count', 1)))
            targets = _targets(owner, catalog, {**step, 'bench': True}, state=state)
            if step.get('shuffle', True) and zone == 'deck':
                state.enqueue(rule('SHUFFLE', player_id=owner_id))
            avail = [c for c in getattr(owner, zone) if matches(c, filt, catalog)]
            if not targets or not avail:
                return
            if len(avail) >= len(targets) * per_mon:
                for m in targets:
                    for _ in range(per_mon):
                        card = next(c for c in getattr(owner, zone) if matches(c, filt, catalog))
                        m.attached_energy.append(take(getattr(owner, zone), card.instance_id))
            else:
                can_fill = min(len(targets), len(avail) // per_mon)
                if can_fill > 0:
                    ask(state, Q.CHOOSE_POKEMON_TARGET, owner_id, '選擇要附加能量的備戰寶可夢',
                        ids(targets), rule('ATTACH_EACH_BENCH_FINISH', player_id=owner_id,
                                           zone=zone, filter=filt, per_mon=per_mon),
                        can_fill, can_fill, side='own')
            return
        _choose_cards(state, catalog, step)
    elif op == 'ATTACH_EACH_BENCH_FINISH':
        owner = state.players[step.get('player_id', pid)]
        zone = step.get('zone', 'deck')
        filt = step.get('filter', 'basic_energy')
        per_mon = max(1, int(step.get('per_mon', 1)))
        for mon_id in selected:
            mon = owner.pokemon(mon_id)
            for _ in range(per_mon):
                card = next((c for c in getattr(owner, zone) if matches(c, filt, catalog)), None)
                if card is None:
                    break
                mon.attached_energy.append(take(getattr(owner, zone), card.instance_id))
    elif op == 'SEARCH_DECK_MULTI':
        parts = step.get('parts') or []
        dest = step.get('destination', 'hand')
        if dest == 'split' and len(parts) == 1:
            part = parts[0]
            _choose_cards(state, catalog, {
                'op': 'SEARCH_DECK',
                'filter': part['filter'],
                'count': part.get('count', 2),
                'destination': 'split',
                'different_types': bool(part.get('different_types')),
                'reveal': step.get('reveal'),
                'shuffle': step.get('shuffle', True),
                'end': step.get('end'),
            })
            return
        if step.get('end'):
            state.enqueue(rule('END_TURN'))
        if step.get('shuffle', True):
            state.enqueue(rule('SHUFFLE'))
        sub_steps = [
            rule('SEARCH_DECK', filter=part['filter'], count=part.get('count', 1),
                 destination=dest, different_types=bool(part.get('different_types')),
                 reveal=bool(step.get('reveal')), optional=True, shuffle=False)
            for part in parts
        ]
        if sub_steps:
            state.enqueue(*sub_steps)
    elif op in ('LOOK_TOP', 'LOOK_BOTTOM'):
        count = int(step.get('count', 1))
        chunk = p.deck[:count] if op == 'LOOK_TOP' else p.deck[-count:]
        if not chunk:
            return
        top_ids = ids(chunk)
        filt = step.get('filter', 'any')
        dest = step.get('destination', 'hand')
        rest_mode = step.get('rest') or ('shuffle' if step.get('shuffle') else 'bottom')
        max_cap = int(step.get('take', 1))
        if dest == 'bench':
            max_cap = min(max_cap, max(0, effective_max_bench(state, catalog, p) - len(p.bench)))
        if filt and filt != 'any':
            eligible = [c for c in chunk if matches(c, filt, catalog)]
            if not eligible or max_cap <= 0:
                rest_cards = [take(p.deck, ref) for ref in top_ids]
                if rest_mode == 'discard':
                    p.discard.extend(rest_cards)
                else:
                    state.shuffle(rest_cards)
                    p.deck.extend(rest_cards)
                    if rest_mode == 'shuffle':
                        state.shuffle(p.deck)
                return
            options = ids(eligible)
            max_take = min(len(eligible), max_cap)
            min_take = 0
        else:
            if max_cap <= 0:
                return
            options = top_ids
            max_take = min(len(chunk), max_cap)
            min_take = 0 if step.get('optional') else max_take
        title = ('選牌放置於備戰區' if dest == 'bench'
                 else '選擇要附加的能量' if dest in ('attach', 'attach_self')
                 else '選牌加入手牌')
        take_extra: Json = {}
        if dest == 'attach':
            take_extra['attach_spec'] = {
                k: v for k, v in step.items()
                if k in ('bench', 'any_board', 'self_only', 'target_filter',
                         'target_type', 'together', 'auto_single', '_source_mon_id')
            }
        ask(state, Q.CHOOSE_CARDS, pid, title, options,
            rule('TAKE_TOP', top=top_ids, rest=rest_mode, shuffle=(rest_mode == 'shuffle'),
                 destination=dest,
                 source_mon_id=step.get('_source_mon_id'), **take_extra),
            min_take, max_take, zone='deck', filter='top')
    elif op == 'TAKE_TOP':
        dest = step.get('destination', 'hand')
        rest_mode = step.get('rest') or ('shuffle' if step.get('shuffle') else 'bottom')
        if dest == 'attach' and selected:
            rest = [take(p.deck, ref) for ref in step['top'] if ref not in selected]
            if rest_mode == 'discard':
                p.discard.extend(rest)
            else:
                state.shuffle(rest)
                p.deck.extend(rest)
            if rest_mode == 'shuffle':
                state.enqueue(rule('SHUFFLE', player_id=pid))
            spec = {'op': 'ATTACH_ENERGY_FROM_DECK', **(step.get('attach_spec') or {})}
            state.enqueue(rule('ATTACH_SELECTED', selection=list(selected), zone='deck',
                               player_id=pid, step=spec))
            return
        taken_ids: set[str] = set()
        if dest == 'attach_self' and step.get('source_mon_id'):
            src_mon = next((m for m in p.board if m.instance_id == step['source_mon_id']), None)
            if src_mon is not None:
                src_mon.attached_energy.extend(take(p.deck, ref) for ref in selected)
            else:
                p.hand.extend(take(p.deck, ref) for ref in selected)
            taken_ids.update(selected)
        elif dest == 'bench':
            space = max(0, effective_max_bench(state, catalog, p) - len(p.bench))
            for ref in selected[:space]:
                p.play_basic(take(p.deck, ref), state.turn_number)
                taken_ids.add(ref)
            if taken_ids:
                sync_bench_limits(state, catalog)
        else:
            p.hand.extend(take(p.deck, ref) for ref in selected)
            taken_ids.update(selected)
        rest = [take(p.deck, ref) for ref in step['top'] if ref not in taken_ids]
        if rest_mode == 'discard':
            p.discard.extend(rest)
        else:
            state.shuffle(rest)
            p.deck.extend(rest)
            if rest_mode == 'shuffle':
                state.shuffle(p.deck)
    elif op == 'MOVE_CARDS':
        owner = state.players[step.get('player_id', pid)]
        dest = step['dest']
        moved = [take(getattr(owner, step['zone']), ref) for ref in selected]
        if dest == 'bench':
            for card in moved:
                owner.play_basic(card, state.turn_number)
            sync_bench_limits(state, catalog)
        elif dest == 'top_deck':
            state.shuffle(owner.deck)
            owner.deck[:0] = moved
        else:
            getattr(owner, dest).extend(moved)
    elif op in ('DISCARD_COST_THEN_SEARCH', 'DISCARD_DRAW', 'DISCARD_FROM_HAND'):
        kind = step.get('filter', 'any')
        if op == 'DISCARD_DRAW' and step.get('draw_per_discard'):
            eligible = ids(c for c in p.hand if matches(c, kind, catalog))
            min_n = int(step.get('min_discard', 1))
            max_n = min(int(step.get('max_discard', step.get('discard_count', 1))), len(eligible))
            per = int(step['draw_per_discard'])
            if len(eligible) < min_n or max_n <= 0:
                return
            ask(state, Q.CHOOSE_CARDS, pid, f'選擇最多{max_n}張要丟棄的手牌（每丟棄1張抽{per}張）', eligible,
                rule('DISCARD_THEN_DRAW_MULT', per=per), min_n, max_n,
                zone='hand', filter=kind, destination='discard')
            return
        if op == 'DISCARD_FROM_HAND':
            min_n = int(step.get('min', 0))
            max_n = int(step.get('max', len(p.hand)))
            then_steps = step.get('then')
            if isinstance(then_steps, list):
                state.enqueue(*then_steps)
            elif isinstance(then_steps, dict):
                state.enqueue(then_steps)
        else:
            min_n = max_n = int(step['count']) if op == 'DISCARD_COST_THEN_SEARCH' else int(step.get('discard_count', 1))
            if step.get('then'):
                state.enqueue(step['then'])
            elif op == 'DISCARD_DRAW':
                state.enqueue(rule('DRAW', count=step['count']))
        eligible = ids(c for c in p.hand if matches(c, kind, catalog))
        if len(eligible) < min_n or (max_n == 0 and min_n == 0):
            return
        ask(state, Q.CHOOSE_CARDS, pid, f'丟棄{max_n}張手牌', eligible,
            rule('MOVE_CARDS', zone='hand', dest='discard'), min_n, min(max_n, len(eligible)),
            zone='hand', filter=kind, destination='discard')
    elif op == 'DISCARD_THEN_DRAW_MULT':
        for ref in selected:
            p.discard.append(take(p.hand, ref))
        if selected:
            state.enqueue(rule('DRAW', count=len(selected) * int(step.get('per', 1))))
    elif op == 'RARE_CANDY_EVOLVE':
        targets = _candy_targets(state, catalog)
        if not targets:
            return
        ask(state, Q.CHOOSE_POKEMON_TARGET, pid, '選擇可進化的基礎寶可夢', ids(targets),
            rule('CANDY_CARD'), side='own')
    elif op == 'CANDY_CARD':
        mon = p.pokemon(selected[0])
        cards = ids(c for c in p.hand if can_evolve(state, catalog, mon, c, candy=True))
        ask(state, Q.CHOOSE_CARDS, pid, '選擇2階進化寶可夢', cards, rule('CANDY_FINISH', target=mon.instance_id),
            zone='hand', filter='stage2')
    elif op == 'CANDY_FINISH':
        mon = p.pokemon(step['target'])
        from_key = mon.top.logical_card_key
        card = take(p.hand, selected[0])
        evolve(state, catalog, mon, card)
        sync_bench_limits(state, catalog)
        state.event('EVOLVE', player_id=pid,
                    card_key=card.logical_card_key,
                    printing_id=card.printing_id,
                    from_key=from_key,
                    target_id=mon.instance_id,
                    target_zone='active' if mon is p.active else 'bench')
    elif op == 'EVOLVE_FROM_DECK':
        tfilt = step.get('target_filter')
        candidates = [m for m in p.board if not tfilt or matches(m.top, tfilt, catalog, mon=m, state=state)]
        if not candidates or not p.deck:
            return
        ask(state, Q.CHOOSE_POKEMON_TARGET, pid, '選擇要從牌庫進化的寶可夢', ids(candidates),
            rule('EVOLVE_FROM_DECK_CARD', filter=step.get('filter', 'stage1'), chain=bool(step.get('chain'))),
            side='own')
    elif op == 'EVOLVE_FROM_DECK_CARD':
        mon = p.pokemon(selected[0])
        top_name = normalized(catalog.name(mon.top.logical_card_key))
        top_stage = catalog.get_core(mon.top.logical_card_key)['stage']
        evos = [c for c in p.deck
                if matches(c, step['filter'], catalog)
                and normalized(catalog.get_core(c.logical_card_key).get('evolves_from_name', '')) == top_name
                and (top_stage, catalog.get_core(c.logical_card_key)['stage']) in {('Basic', 'Stage 1'), ('Stage 1', 'Stage 2')}]
        evos.sort(key=lambda c: c.instance_id)
        state.enqueue(rule('SHUFFLE'))
        if evos:
            ask(state, Q.CHOOSE_CARDS, pid, '從牌庫選擇進化卡', ids(evos),
                rule('EVOLVE_FROM_DECK_FINISH', target=mon.instance_id, chain=step['chain']),
                0, 1, zone='deck', filter=step['filter'])
    elif op == 'EVOLVE_FROM_DECK_FINISH':
        if not selected:
            return
        mon = p.pokemon(step['target'])
        from_key = mon.top.logical_card_key
        card = take(p.deck, selected[0])
        evolve(state, catalog, mon, card)
        sync_bench_limits(state, catalog)
        state.event('EVOLVE', player_id=pid,
                    card_key=card.logical_card_key,
                    printing_id=card.printing_id,
                    from_key=from_key,
                    target_id=mon.instance_id,
                    target_zone='active' if mon is p.active else 'bench')
        if step.get('chain'):
            new_name = normalized(catalog.name(mon.top.logical_card_key))
            stage2s = [c for c in p.deck
                       if matches(c, 'stage2', catalog)
                       and normalized(catalog.get_core(c.logical_card_key).get('evolves_from_name', '')) == new_name]
            stage2s.sort(key=lambda c: c.instance_id)
            if stage2s:
                ask(state, Q.CHOOSE_CARDS, pid, '可繼續從牌庫選擇2階進化卡', ids(stage2s),
                    rule('EVOLVE_FROM_DECK_FINISH', target=mon.instance_id, chain=False),
                    0, 1, zone='deck', filter='stage2')
    elif op == 'DEVOLVE':
        owner = opp if step.get('scope') == 'opponent_board' else p
        evolved = [m for m in owner.board if len(m.evolution_stack) > 1]
        if not evolved:
            return
        count = min(int(step.get('count', 1)), len(evolved))
        side = 'opponent' if owner is opp else 'own'
        ask(state, Q.CHOOSE_POKEMON_TARGET, pid, '選擇要退化的寶可夢', ids(evolved),
            rule('DEVOLVE_FINISH', owner=owner.player_id, to=step.get('to', 'hand')),
            1, count, side=side)
    elif op == 'DEVOLVE_FINISH':
        owner = state.players[step['owner']]
        for ref in selected:
            mon = owner.pokemon(ref)
            if len(mon.evolution_stack) > 1:
                top_card = mon.evolution_stack.pop()
                mon.clear_effects()
                if step.get('to') == 'deck':
                    owner.deck.append(top_card)
                    state.shuffle(owner.deck)
                else:
                    owner.hand.append(top_card)
        state.enqueue(rule('KNOCK_OUT'))
    elif op == 'DISCARD_SELF_ENERGY':
        src_mon = next((m for m in p.board if m.instance_id == step.get('_source_mon_id')), None)
        if src_mon is None:
            return
        filt = step.get('filter', 'energy')
        cnt = int(step.get('count', 1))
        eligible = [e for e in src_mon.attached_energy if matches(e, filt, catalog)]
        if len(eligible) < cnt:
            return
        if step.get('then'):
            state.enqueue(step['then'])
        if len(eligible) == cnt:
            for e in eligible:
                p.discard.append(take(src_mon.attached_energy, e.instance_id))
        else:
            ask(state, Q.CHOOSE_CARDS, pid, f'選擇丟棄 {cnt} 個附加的能量', ids(eligible),
                rule('DISCARD_SELF_ENERGY_FINISH', mon_id=src_mon.instance_id),
                cnt, cnt, zone='attached_energy', filter=filt)
    elif op == 'DISCARD_SELF_ENERGY_FINISH':
        src_mon = next((m for m in p.board if m.instance_id == step.get('mon_id')), None)
        if src_mon is not None:
            for ref in selected:
                p.discard.append(take(src_mon.attached_energy, ref))
    elif op == 'BENCH_FROM_OPP_HAND':
        filt = step.get('filter', 'basic')
        state.event('REVEAL_OPP_HAND', player_id=pid, cards=[c.logical_card_key for c in opp.hand])
        space = effective_max_bench(state, catalog, opp) - len(opp.bench)
        eligible = [c for c in opp.hand if matches(c, filt, catalog)]
        if not eligible or space <= 0:
            return
        ask(state, Q.CHOOSE_CARDS, pid, '選擇要放置於對手備戰區的基礎寶可夢', ids(eligible),
            rule('BENCH_FROM_OPP_HAND_FINISH'), 0, min(len(eligible), space),
            zone='opp_hand', filter=filt)
    elif op == 'BENCH_FROM_OPP_HAND_FINISH':
        for ref in selected:
            opp.play_basic(take(opp.hand, ref), state.turn_number)
        sync_bench_limits(state, catalog)
    elif op == 'SELF_TO_TOP_DECK':
        src_mon = next((m for m in p.board if m.instance_id == step.get('_source_mon_id')), None)
        if src_mon is None:
            return
        mill_n = int(step.get('mill_bottom', 0))
        if mill_n > 0 and p.deck:
            k = min(mill_n, len(p.deck))
            p.discard.extend(p.deck[-k:])
            del p.deck[-k:]
        was_active = src_mon is p.active
        if was_active:
            p.active = None
        else:
            p.bench.remove(src_mon)
        p.discard.extend(src_mon.evolution_stack[:-1] + src_mon.attached_energy + src_mon.attached_tools)
        p.deck.insert(0, src_mon.top)
        sync_bench_limits(state, catalog)
        if not p.board:
            state.finish(opp.player_id, 'NO_POKEMON')
        elif was_active and p.bench:
            state.enqueue(rule('PROMOTE', player_id=pid))
    elif op == 'REVEAL_OPP_HAND':
        state.event('REVEAL_OPP_HAND', player_id=pid, cards=[c.logical_card_key for c in opp.hand])
    elif op == 'ATTACH_SELECTED':
        _attach_selected(state, catalog, step)
    elif op == 'ATTACH_TO_TARGET':
        owner = state.players[step.get('player_id', pid)]
        mon = owner.pokemon(selected[0])
        mon.attached_energy.extend(take(getattr(owner, step['zone']), ref) for ref in step['cards'])
        if step.get('heal_target'):
            _apply_heal(state, catalog, pid, mon, {'amount': int(step['heal_target'])})
        if step.get('damage_counters_on_target'):
            mon.damage_counters += int(step['damage_counters_on_target']) * len(step['cards'])
            state.enqueue(rule('KNOCK_OUT'))
    elif op == 'SWAP_SELF_ACTIVE':
        src_mon = next((m for m in p.bench if m.instance_id == step.get('_source_mon_id')), None)
        if src_mon and p.active:
            p.promote(src_mon.instance_id)
            state.event('PROMOTE', player_id=pid,
                        card_key=src_mon.top.logical_card_key,
                        printing_id=src_mon.top.printing_id,
                        target_id=src_mon.instance_id, target_zone='active')
            if step.get('then'):
                state.enqueue(step['then'])
    elif op == 'OPP_SELF_SWITCH':
        if opp.bench:
            ask(state, Q.CHOOSE_PROMOTION, opp.player_id, '選擇新的戰鬥寶可夢', ids(opp.bench),
                rule('SWAP', owner=opp.player_id), side='own')
    elif op == 'SWITCH_SELF_AFTER_ATTACK':
        if p.bench:
            state.enqueue(rule('SWITCH_OWN_ACTIVE'))
    elif op in ('SWITCH_OWN_ACTIVE', 'SWITCH_OPPONENT_ACTIVE', 'PROMOTE'):
        if op == 'SWITCH_OPPONENT_ACTIVE' and step.get('coin') and not state.flip():
            return
        owner = opp if op == 'SWITCH_OPPONENT_ACTIVE' else state.players[step.get('player_id', pid)]
        chooser = pid if op == 'SWITCH_OPPONENT_ACTIVE' else owner.player_id
        targets = (_opp_switch_targets(owner, catalog, step) if op == 'SWITCH_OPPONENT_ACTIVE'
                   else _switch_targets(owner, catalog, step, state=state))
        if not targets:
            return
        if op == 'SWITCH_OPPONENT_ACTIVE':
            if step.get('confuse'):
                state.enqueue(rule('APPLY_CONDITION', condition='Confused', target='opponent_active'))
            if step.get('also_switch_self') and p.bench:
                state.enqueue(rule('SWITCH_OWN_ACTIVE'))
        elif op == 'SWITCH_OWN_ACTIVE' and step.get('then'):
            state.enqueue(step['then'])
        kind = Q.CHOOSE_POKEMON_TARGET if owner.player_id != chooser else Q.CHOOSE_PROMOTION
        ask(state, kind, chooser, '選擇新的戰鬥寶可夢', ids(targets),
            rule('SWAP', owner=owner.player_id), side='own' if owner.player_id == chooser else 'opponent')
    elif op == 'SWAP':
        owner = state.players[step['owner']]
        owner.promote(selected[0])
        if owner.active:
            state.event('PROMOTE', player_id=owner.player_id,
                        card_key=owner.active.top.logical_card_key,
                        printing_id=owner.active.top.printing_id,
                        target_id=owner.active.instance_id, target_zone='active')
            if owner.player_id == state.active_player:
                queue_trigger(state, catalog, owner.active, 'promote')
    elif op == 'RETURN_SELF_ALL':
        if step.get('optional'):
            ask(state, Q.CHOOSE_OPTION, pid, '是否將這隻寶可夢與附加的卡放回手牌？',
                [{'id': 'yes', 'label': '放回手牌'}], rule('RETURN_SELF_ALL_DECISION'), 0, 1)
            return
        if p.active:
            mon = p.active
            p.active = None
            returned = mon.evolution_stack + mon.attached_energy + mon.attached_tools
            p.hand.extend(returned)
            state.event('RETURN_SELF', player_id=pid, card_key=mon.top.logical_card_key, count=len(returned))
            sync_bench_limits(state, catalog)
            if p.bench:
                state.enqueue(rule('PROMOTE', player_id=pid))
    elif op == 'RETURN_SELF_ALL_DECISION':
        if selected:
            state.enqueue(rule('RETURN_SELF_ALL', optional=False))
    elif op == 'SCOOP_UP':
        tfilt = step.get('target_filter', 'pokemon')
        targets = [m for m in p.board if matches(m.top, tfilt, catalog, mon=m, state=state)]
        if not targets:
            return
        to_zone = step.get('to', 'hand')
        title = '選擇要放回牌庫的寶可夢' if to_zone == 'deck' else '選擇要收回手牌的寶可夢'
        extra = {'to': to_zone} if to_zone != 'hand' else {}
        ask(state, Q.CHOOSE_POKEMON_TARGET, pid, title, ids(targets),
            rule('SCOOP_UP_FINISH', keep_attached=bool(step.get('keep_attached', True)), **extra), side='own')
    elif op == 'SCOOP_UP_FINISH':
        mon = p.pokemon(selected[0])
        was_active = mon is p.active
        if was_active:
            p.active = None
        else:
            p.bench.remove(mon)
        to_zone = step.get('to', 'hand')
        keep = step.get('keep_attached', True)
        if to_zone == 'deck':
            returned = list(mon.evolution_stack)
            if keep:
                returned.extend(mon.attached_energy + mon.attached_tools)
            else:
                p.discard.extend(mon.attached_energy + mon.attached_tools)
            p.deck.extend(returned)
            state.shuffle(p.deck)
            state.event('RETURN_SELF', player_id=pid, card_key=mon.top.logical_card_key, count=len(returned))
        else:
            p.hand.extend(mon.evolution_stack)
            if keep:
                p.hand.extend(mon.attached_energy + mon.attached_tools)
            else:
                p.discard.extend(mon.attached_energy + mon.attached_tools)
            state.event('RETURN_SELF', player_id=pid, card_key=mon.top.logical_card_key,
                        count=len(mon.evolution_stack) + (len(mon.attached_energy) + len(mon.attached_tools) if keep else 0))
        sync_bench_limits(state, catalog)
        if not p.board:
            state.finish(opp.player_id, 'NO_POKEMON')
        elif was_active and p.bench:
            state.enqueue(rule('PROMOTE', player_id=pid))
    elif op == 'MOVE_COUNTERS':
        sources = [m for m in p.board if m.damage_counters > 0]
        to_scope = step.get('to_scope', 'opponent_any')
        targets = opp.bench if to_scope == 'opponent_bench' else opp.board
        if not sources or not targets:
            return
        ask(state, Q.CHOOSE_POKEMON_TARGET, pid, '選擇要移出傷害指示物的己方寶可夢', ids(sources),
            rule('MOVE_COUNTERS_COUNT', limit=int(step.get('limit', 3)), to_scope=to_scope), side='own')
    elif op == 'MOVE_COUNTERS_COUNT':
        src = p.pokemon(selected[0])
        max_n = min(int(step['limit']), src.damage_counters)
        if max_n <= 0:
            return
        ask(state, Q.CHOOSE_OPTION, pid, '選擇要移動的傷害指示物數量',
            [{'id': str(k), 'label': f'{k}個'} for k in range(1, max_n + 1)],
            rule('MOVE_COUNTERS_TARGET', source_id=src.instance_id, to_scope=step['to_scope']))
    elif op == 'MOVE_COUNTERS_TARGET':
        count = int(selected[0])
        pool = opp.bench if step['to_scope'] == 'opponent_bench' else opp.board
        if not pool:
            return
        ask(state, Q.CHOOSE_POKEMON_TARGET, pid, f'選擇放置 {count} 個傷害指示物的對手寶可夢', ids(pool),
            rule('MOVE_COUNTERS_FINISH', source_id=step['source_id'], count=count), side='opponent')
    elif op == 'MOVE_COUNTERS_FINISH':
        src = p.pokemon(step['source_id'])
        dst = opp.pokemon(selected[0])
        n = min(int(step['count']), src.damage_counters)
        src.damage_counters -= n
        dst.damage_counters += n
        state.event('COUNTERS_MOVED', player_id=pid, from_id=src.instance_id, to_id=dst.instance_id,
                    count=n, target_key=dst.top.logical_card_key, target_id=dst.instance_id)
        state.enqueue(rule('KNOCK_OUT'))
    elif op == 'SELF_KO_PLACE_COUNTERS':
        pool = opp.bench if step.get('target') == 'opponent_bench' else opp.board
        if not pool:
            return
        ask(state, Q.CHOOSE_POKEMON_TARGET, pid, f'選擇放置 {step["count"]} 個傷害指示物的對手寶可夢', ids(pool),
            rule('SELF_KO_PLACE_COUNTERS_FINISH', count=int(step['count']),
                 source_id=step.get('_source_mon_id')), side='opponent')
    elif op == 'SELF_KO_PLACE_COUNTERS_FINISH':
        # Order is strict: place counters on opponent FIRST, then KO self!
        dst = opp.pokemon(selected[0])
        count = int(step['count'])
        dst.damage_counters += count
        state.event('COUNTERS_PLACED', player_id=opp.player_id, count=count,
                    target_key=dst.top.logical_card_key, target_id=dst.instance_id)
        src = next((m for m in p.board if m.instance_id == step.get('source_id')), None)
        if src is not None:
            src.effect_markers['self_ko'] = True
            needed = (max_hp(state, catalog, src) + 9) // 10
            src.damage_counters = max(src.damage_counters, needed)
        state.enqueue(rule('KNOCK_OUT'))
    elif op == 'HAND_TRIM':
        lim = int(step.get('limit', 5))
        if step.get('scope', 'both') == 'both':
            state.enqueue(rule('HAND_TRIM_ONE', player_id=pid, limit=lim))
        state.enqueue(rule('HAND_TRIM_ONE', player_id=opp.player_id, limit=lim))
    elif op == 'HAND_TRIM_ONE':
        target_p = state.players[step['player_id']]
        excess = len(target_p.hand) - int(step['limit'])
        if excess > 0:
            ask(state, Q.CHOOSE_CARDS, target_p.player_id, f'請丟棄 {excess} 張手牌至剩餘 {step["limit"]} 張',
                ids(target_p.hand), rule('MOVE_CARDS', player_id=target_p.player_id, zone='hand', dest='discard'),
                excess, excess, zone='hand', destination='discard')
    elif op == 'DISCARD_OPP_HAND':
        filt = step.get('filter', 'any')
        eligible = [c for c in opp.hand if matches(c, filt, catalog)]
        if not eligible:
            return
        max_n = min(int(step.get('count', 1)), len(eligible))
        ask(state, Q.CHOOSE_CARDS, pid, '選擇要丟棄的對手手牌', ids(eligible),
            rule('DISCARD_OPP_HAND_FINISH'), 0, max_n, zone='opp_hand', filter=filt)
    elif op == 'DISCARD_OPP_HAND_FINISH':
        for ref in selected:
            opp.discard.append(take(opp.hand, ref))
    elif op == 'DISCARD_OPP_ENERGY':
        if step.get('coin') and not state.flip():
            return
        filt = step.get('filter', 'energy')
        mons = [opp.active] if (step.get('active_only') and opp.active) else ([] if step.get('active_only') else opp.board)
        eligible = [e.instance_id for m in mons for e in m.attached_energy if matches(e, filt, catalog)]
        if not eligible:
            return
        max_n = min(int(step.get('count', 1)), len(eligible))
        ask(state, Q.CHOOSE_CARDS, pid, '選擇對手的能量卡', eligible,
            rule('DISCARD_OPP_ENERGY_FINISH', to=step.get('to', 'discard')),
            1, max_n, zone='opp_attached_energy', filter=filt)
    elif op == 'DISCARD_OPP_ENERGY_FINISH':
        dest = opp.hand if step.get('to') == 'hand' else opp.discard
        for ref in selected:
            for m in opp.board:
                if any(e.instance_id == ref for e in m.attached_energy):
                    dest.append(take(m.attached_energy, ref))
                    break
    elif op == 'DISCARD_TOOL':
        mons = opp.board if step.get('scope') == 'opponent' else p.board + opp.board
        eligible = [t.instance_id for m in mons for t in m.attached_tools]
        if not eligible:
            return
        max_n = min(int(step.get('count', 1)), len(eligible))
        ask(state, Q.CHOOSE_CARDS, pid, '選擇要丟棄的寶可夢道具', eligible,
            rule('DISCARD_TOOL_FINISH'), 0, max_n, zone='tools')
    elif op == 'DISCARD_TOOL_FINISH':
        for ref in selected:
            for pl in state.players.values():
                for m in pl.board:
                    if any(t.instance_id == ref for t in m.attached_tools):
                        pl.discard.append(take(m.attached_tools, ref))
                        break
        state.enqueue(rule('KNOCK_OUT'))
    elif op == 'DISCARD_OPP_TOOL_SPECIAL_OR_STADIUM':
        if step.get('all'):
            for m in opp.board:
                opp.discard.extend(m.attached_tools)
                m.attached_tools.clear()
                for e in m.attached_energy.copy():
                    if matches(e, 'special_energy', catalog):
                        opp.discard.append(take(m.attached_energy, e.instance_id))
            discard_stadium(state, catalog)
            state.enqueue(rule('KNOCK_OUT'))
            return
        options: list[Json] = []
        for m in opp.board:
            for t in m.attached_tools:
                options.append({'id': f'tool:{t.instance_id}', 'label': f'道具：{catalog.name(t.logical_card_key)}'})
            for e in m.attached_energy:
                if matches(e, 'special_energy', catalog):
                    options.append({'id': f'energy:{e.instance_id}', 'label': f'特能：{catalog.name(e.logical_card_key)}'})
        if state.stadium:
            options.append({'id': f'stadium:{state.stadium.instance_id}', 'label': f'競技場：{catalog.name(state.stadium.logical_card_key)}'})
        if not options:
            return
        ask(state, Q.CHOOSE_OPTION, pid, '選擇要丟棄的對手道具、特殊能量或競技場', options,
            rule('DISCARD_OPP_TOOL_SPECIAL_OR_STADIUM_FINISH'))
    elif op == 'DISCARD_OPP_TOOL_SPECIAL_OR_STADIUM_FINISH':
        if not selected:
            return
        kind, ref = selected[0].split(':', 1)
        if kind == 'stadium':
            discard_stadium(state, catalog)
        elif kind == 'tool':
            for m in opp.board:
                if any(t.instance_id == ref for t in m.attached_tools):
                    opp.discard.append(take(m.attached_tools, ref))
                    break
        elif kind == 'energy':
            for m in opp.board:
                if any(e.instance_id == ref for e in m.attached_energy):
                    opp.discard.append(take(m.attached_energy, ref))
                    break
        state.enqueue(rule('KNOCK_OUT'))
    elif op == 'PUT_HAND_ON_TOP':
        n = min(int(step.get('count', 1)), len(p.hand))
        if n <= 0:
            return
        ask(state, Q.CHOOSE_CARDS, pid, f'選擇 {n} 張手牌放回牌庫上方', ids(p.hand),
            rule('PUT_HAND_ON_TOP_FINISH'), n, n, zone='hand')
    elif op == 'PUT_HAND_ON_TOP_FINISH':
        cards = [take(p.hand, ref) for ref in selected]
        p.deck[:0] = cards
    elif op == 'HAND_TO_BOTTOM_DRAW':
        n = min(int(step.get('count', 1)), len(p.hand))
        if n <= 0:
            return
        ask(state, Q.CHOOSE_CARDS, pid, f'選擇 {n} 張手牌放回牌庫下方', ids(p.hand),
            rule('HAND_TO_BOTTOM_DRAW_FINISH', draw=int(step.get('draw', 4))), n, n, zone='hand')
    elif op == 'HAND_TO_BOTTOM_DRAW_FINISH':
        cards = [take(p.hand, ref) for ref in selected]
        p.deck.extend(cards)
        draw_n = int(step.get('draw', 4))
        drawn = min(draw_n, len(p.deck))
        p.draw(draw_n)
        if drawn:
            state.event('DRAW', player_id=pid, count=drawn)
    elif op == 'MILL':
        target_p = opp if step.get('target') == 'opponent' else p
        n = int(step.get('count', 1))
        milled = target_p.deck[:n]
        del target_p.deck[:n]
        target_p.discard.extend(milled)
    elif op == 'PRIZE_SHUFFLE_RESET':
        count = len(p.prizes)
        if count <= 0:
            return
        state.shuffle(p.prizes)
        p.deck.extend(p.prizes)
        p.prizes.clear()
        new_count = min(count, len(p.deck))
        p.prizes = p.deck[:new_count]
        del p.deck[:new_count]
    elif op == 'TRIM_BENCH':
        owner = state.players[step['player_id']]
        excess = len(owner.bench) - int(step['limit'])
        if excess > 0:
            ask(state, Q.CHOOSE_POKEMON_TARGET, owner.player_id,
                f'備戰區超出上限，選擇 {excess} 隻丟棄', ids(owner.bench),
                rule('TRIM_BENCH_FINISH', player_id=owner.player_id), excess, excess, side='own')
    elif op == 'TRIM_BENCH_FINISH':
        owner = state.players[step['player_id']]
        for ref in selected:
            mon = next((m for m in owner.bench if m.instance_id == ref), None)
            if mon is not None:
                owner.bench.remove(mon)
                owner.discard.extend(mon.evolution_stack + mon.attached_energy + mon.attached_tools)
    elif op == 'ENERGY_DISCARD':
        if step.get('tails') and state.flip():
            return
        if step.get('all') and p.active:
            elem = step.get('element')
            for e in p.active.attached_energy.copy():
                if not elem or _norm_type(elem) in [_norm_type(t) for t in catalog.get_core(e.logical_card_key).get('types', [])]:
                    card = take(p.active.attached_energy, e.instance_id)
                    p.discard.append(card)
                    _track_post_attack_energy(state, catalog, p.active, card, step.get('reason', 'attack'))
            return
        energy_prompt(state, catalog, int(step['count']), step.get('reason', 'attack'), element=step.get('element'))
    elif op == 'PAY_ENERGY':
        reason = step.get('reason', 'attack')
        for ref in selected:
            card = take(p.active.attached_energy, ref)
            p.discard.append(card)
            _track_post_attack_energy(state, catalog, p.active, card, reason)
    elif op == 'HEAL':
        target_mode = step.get('target')
        targets = _targets(p, catalog, step, state=state)
        if not targets:
            return
        if target_mode == 'own_active':
            _apply_heal(state, catalog, pid, targets[0], step)
        elif target_mode == 'own_all':
            for mon in targets:
                _apply_heal(state, catalog, pid, mon, step)
        else:
            ask(state, Q.CHOOSE_POKEMON_TARGET, pid, '選擇要恢復的寶可夢', ids(targets),
                {**step, 'op': 'HEAL_TARGET'}, side='own')
        if step.get('discard_energy'):
            state.enqueue(rule('ENERGY_DISCARD', count=int(step['discard_energy'])))
    elif op in ('HEAL_TARGET', 'HEAL_SELF'):
        mon = p.pokemon(selected[0]) if selected else p.active
        if mon:
            _apply_heal(state, catalog, pid, mon, step)
    elif op == 'DISCARD_STADIUM':
        if state.stadium:
            if step.get('optional', True) is False:
                discard_stadium(state, catalog)
            else:
                ask(state, Q.CHOOSE_OPTION, pid, '丟棄競技場嗎？',
                    [{'id': 'yes', 'label': '是'}, {'id': 'no', 'label': '否'}],
                    rule('STADIUM_DECISION'))
    elif op == 'STADIUM_DECISION':
        if selected == ['yes']:
            discard_stadium(state, catalog)
    else:
        raise ValueError(f'Unsupported server effect: {op}')


def _track_post_attack_energy(state: MatchState, catalog: CardCatalog, mon: PokemonInPlay,
                              card: CardInstance, reason: str) -> None:
    if reason != 'attack':
        return
    kind = energy_kind(card, catalog)
    if kind == 'boomerang':
        state.turn_flags.setdefault('boomerang_return', []).append({
            'player_id': mon.top.owner_id, 'mon_id': mon.instance_id, 'card_id': card.instance_id,
        })
    elif kind == 'nitro_fire':
        mon_types = {_norm_type(t) for t in catalog.get_core(mon.top.logical_card_key).get('types', [])}
        if 'Fire' in mon_types:
            state.turn_flags.setdefault('nitro_return', []).append({
                'player_id': mon.top.owner_id, 'card_id': card.instance_id,
            })


def discard_stadium(state: MatchState, catalog: CardCatalog | None = None) -> None:
    if state.stadium:
        state.players[state.stadium.owner_id].discard.append(state.stadium)
        state.stadium = None
        if catalog is not None:
            sync_bench_limits(state, catalog)
