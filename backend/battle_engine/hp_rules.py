"""Single source of truth for max HP. Derived, never stored (state_hash safe)."""
from __future__ import annotations

from .catalog import CardCatalog, normalize_energy_type, normalized
from .energy import energy_kind, extract_energy_units
from .models import Json, MatchState, PlayerState, PokemonInPlay

MIN_HP = 10


def _owner(state: MatchState, mon: PokemonInPlay) -> PlayerState | None:
    found = next((p for p in state.players.values() if any(m is mon for m in p.board)), None)
    return found or state.players.get(mon.top.owner_id)


def _norm_type(value: str) -> str:
    try:
        return normalize_energy_type(value)
    except ValueError:
        return normalized(value)


def tools_jammed(state: MatchState | None, catalog: CardCatalog) -> bool:
    """True when the active Stadium disables Pokémon Tools (e.g. Jamming Tower)."""
    if not state or not state.stadium:
        return False
    srules = catalog.rules(state.stadium.logical_card_key)
    steps = srules.abilities or srules.passives
    return any(s.get('op') == 'TOOL_JAM' for s in steps)


def _has_energy(mon: PokemonInPlay, catalog: CardCatalog, element: str | None,
                state: MatchState | None = None) -> bool:
    if element is None:
        return bool(mon.attached_energy)
    want = _norm_type(element)
    return any(want in u.provides for u in extract_energy_units(mon, catalog, state))


def _mon_matches(mon: PokemonInPlay, filt: str | None, catalog: CardCatalog,
                 state: MatchState | None = None) -> bool:
    if not filt:
        return True
    from .effects import matches
    return matches(mon.top, filt, catalog, mon=mon, state=state)


def _cond(state: MatchState, catalog: CardCatalog, mon: PokemonInPlay, step: Json) -> bool:
    when = step.get('when')
    if not when:
        return True
    owner = _owner(state, mon)
    opp = state.opponent(owner.player_id) if owner else None
    if isinstance(when, str):
        if when == 'attached_energy':
            return _has_energy(mon, catalog, step.get('energy'), state)
        if when == 'behind':
            return bool(owner and opp and len(owner.prizes) > len(opp.prizes))
        if when == 'active_only':
            return bool(owner and mon is owner.active)
        if when == 'poisoned':
            return any(c.casefold() == 'poisoned' for c in mon.special_conditions)
        if when == 'tera_in_play':
            return bool(owner and any('tera' in catalog.get_core(m.top.logical_card_key).get('rule_boxes', [])
                                      for m in owner.board))
        return True
    if isinstance(when, dict):
        if 'attached_energy' in when:
            elem = when.get('attached_energy')
            if not _has_energy(mon, catalog, None if elem is True else elem, state):
                return False
        if 'behind' in when:
            is_behind = bool(owner and opp and len(owner.prizes) > len(opp.prizes))
            if is_behind != bool(when['behind']):
                return False
        if 'active_only' in when:
            is_active = bool(owner and mon is owner.active)
            if is_active != bool(when['active_only']):
                return False
        if 'poisoned' in when:
            is_p = any(c.casefold() == 'poisoned' for c in mon.special_conditions)
            if is_p != bool(when['poisoned']):
                return False
        if 'tera_in_play' in when:
            has_tera = bool(owner and any('tera' in catalog.get_core(m.top.logical_card_key).get('rule_boxes', [])
                                          for m in owner.board))
            if has_tera != bool(when['tera_in_play']):
                return False
        if 'board_name_contains' in when:
            needle = normalized(str(when['board_name_contains']))
            if not (owner and any(needle in normalized(catalog.name(m.top.logical_card_key)) for m in owner.board)):
                return False
    return True


def _passive_steps(rules) -> list[Json]:
    return list(rules.abilities or rules.passives)


def hp_modifiers(state: MatchState, catalog: CardCatalog, mon: PokemonInPlay) -> list[Json]:
    """All HP-shaping sources affecting `mon`, in display order."""
    key = mon.top.logical_card_key
    rules = catalog.rules(key)
    if rules.trainer.get('op') == 'PLAY_DOLL':
        doll_hp = int(rules.trainer.get('hp', 30))
        return [{'kind': 'base', 'source': key, 'label': catalog.name(key), 'base': doll_hp}]

    owner = _owner(state, mon)
    opp = state.opponent(owner.player_id) if owner else None
    core = catalog.get_core(key)
    out: list[Json] = []

    # 1. Self Pokémon abilities (self-scoped MAX_HP / MAX_HP_PLUS / MAX_HP_PER_PRIZE).
    for ab in rules.abilities:
        op = ab.get('op')
        scope = ab.get('scope')
        if op == 'MAX_HP' and scope in (None, 'attached', 'self'):
            if _cond(state, catalog, mon, ab) and _mon_matches(mon, ab.get('filter'), catalog, state):
                step_delta = int(ab.get('delta', ab.get('amount', 0)))
                delta = step_delta * (opp.prizes_taken if (ab.get('per_prize') and opp) else 1)
                out.append({'kind': 'delta', 'source': key, 'label': ab.get('label', ''), 'delta': delta})
        elif op == 'MAX_HP_PLUS' and _cond(state, catalog, mon, ab) and _mon_matches(mon, ab.get('filter'), catalog, state):
            out.append({'kind': 'delta', 'source': key, 'label': ab.get('label', ''),
                        'delta': int(ab.get('amount', ab.get('delta', 0)))})
        elif op == 'MAX_HP_PER_PRIZE' and _cond(state, catalog, mon, ab):
            out.append({'kind': 'delta', 'source': key, 'label': ab.get('label', ''),
                        'delta': int(ab.get('amount', ab.get('delta', 0))) * (opp.prizes_taken if opp else 0)})

    # 2. Board aura Pokémon abilities (own_board / both_board / MAX_HP_AURA), respecting stackable=False.
    seen_non_stackable: set[tuple] = set()
    aura_boards: list[tuple[PlayerState, tuple[str, ...]]] = []
    if owner:
        aura_boards.append((owner, ('own_board', 'both_board')))
    if opp:
        aura_boards.append((opp, ('both_board',)))
    for board_player, allowed_scopes in aura_boards:
        for m in board_player.board:
            mkey = m.top.logical_card_key
            for ab in catalog.rules(mkey).abilities:
                op = ab.get('op')
                scope = ab.get('scope')
                is_aura = (op == 'MAX_HP' and scope in allowed_scopes) or (op == 'MAX_HP_AURA' and board_player is owner)
                if not is_aura:
                    continue
                if not (_cond(state, catalog, m, ab) and _mon_matches(mon, ab.get('filter'), catalog, state)):
                    continue
                step_delta = int(ab.get('delta', ab.get('amount', 0)))
                delta = step_delta * (opp.prizes_taken if (ab.get('per_prize') and opp) else 1)
                if not ab.get('stackable', True):
                    sig = (normalized(catalog.name(mkey)), ab.get('label', ''), op, delta)
                    if sig in seen_non_stackable:
                        continue
                    seen_non_stackable.add(sig)
                out.append({'kind': 'delta', 'source': mkey, 'label': ab.get('label', '') or catalog.name(mkey),
                            'delta': delta})

    # 3. Attached Pokémon Tools (skipped when Jamming Tower TOOL_JAM is active!).
    if not tools_jammed(state, catalog):
        for tool in mon.attached_tools:
            tool_rules = catalog.rules(tool.logical_card_key)
            steps = _passive_steps(tool_rules) + list(tool_rules.trainer.get('hp', []))
            for step in steps:
                if (step.get('op') == 'MAX_HP'
                        and _cond(state, catalog, mon, step)
                        and _mon_matches(mon, step.get('filter'), catalog, state)):
                    out.append({'kind': 'delta', 'source': tool.logical_card_key,
                                'label': catalog.name(tool.logical_card_key),
                                'delta': int(step.get('delta', step.get('amount', 0)))})

    # 4. Stadium (both boards).
    if state.stadium:
        stadium_rules = catalog.rules(state.stadium.logical_card_key)
        steps = _passive_steps(stadium_rules) + list(stadium_rules.trainer.get('hp', []))
        for step in steps:
            if (step.get('op') == 'MAX_HP'
                    and _cond(state, catalog, mon, step)
                    and _mon_matches(mon, step.get('filter'), catalog, state)):
                out.append({'kind': 'delta', 'source': state.stadium.logical_card_key,
                            'label': catalog.name(state.stadium.logical_card_key),
                            'delta': int(step.get('delta', step.get('amount', 0)))})

    # 5. Attached special energy (Growing Grass Energy +20 for Grass Pokémon only).
    mon_types = [_norm_type(t) for t in core.get('types', [])]
    if 'Grass' in mon_types:
        for energy in mon.attached_energy:
            if energy_kind(energy, catalog) == 'growing_grass':
                out.append({'kind': 'delta', 'source': energy.logical_card_key,
                            'label': catalog.name(energy.logical_card_key), 'delta': 20})

    return out


def hp_view(state: MatchState, catalog: CardCatalog, mon: PokemonInPlay) -> Json:
    core = catalog.get_core(mon.top.logical_card_key)
    mods = hp_modifiers(state, catalog, mon)
    base = next((m['base'] for m in mods if m['kind'] == 'base'), int(core['hp']))
    total = max(MIN_HP, base + sum(int(m.get('delta', 0)) for m in mods))
    return {'base': base, 'max_hp': total, 'bonus': total - base,
            'modifiers': mods, 'remaining_hp': max(0, total - mon.total_damage)}


def max_hp(state: MatchState, catalog: CardCatalog, mon: PokemonInPlay) -> int:
    return hp_view(state, catalog, mon)['max_hp']
