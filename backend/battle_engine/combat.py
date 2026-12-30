"""Attack pipeline, simultaneous knock-outs and between-turn checkup."""
from __future__ import annotations

from .catalog import CardCatalog, normalize_energy_type, normalized
from .effects import ids, run_effect, take
from .energy import (can_pay_energy_cost, compute_energy_damage_modifier, energy_kind,
                     extract_energy_units)
from .facts import AttackFacts, rule
from .models import Json, MatchState, Phase, PlayerState, PokemonInPlay
from .prompts import PromptType as Q, ask


def passive(mon: PokemonInPlay, catalog: CardCatalog, op: str) -> bool:
    return any(s.get('op') == op for s in catalog.rules(mon.top.logical_card_key).abilities)


def retreat_cost(p: PlayerState, catalog: CardCatalog) -> int:
    top = catalog.get_core(p.active.top.logical_card_key)
    cost = top['retreat_cost']
    if top['stage'] == 'Basic' and any(passive(m, catalog, 'FREE_BASIC_RETREAT') for m in p.board):
        return 0
    for card in p.active.attached_tools:
        name = catalog.name(card.logical_card_key)
        if name == '氣球':
            cost -= 2
        if name == '大氣球' and top['stage'] == 'Stage 2':
            return 0
    return max(0, cost)


def afflicted(mon: PokemonInPlay, *conditions: str) -> bool:
    return any(value.casefold() in conditions for value in mon.special_conditions)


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
    cost = attack.cost.copy()
    if passive(mon, catalog, 'PRIZE_COST_REDUCTION'):
        for _ in range(min(cost.count('Colorless'), state.opponent(p.player_id).prizes_taken)):
            cost.remove('Colorless')
    return can_pay_energy_cost(mon, cost, catalog, state)


def _bonus(state: MatchState, catalog: CardCatalog, mod: Json) -> int:
    p, opp = state.current, state.opponent(state.active_player)
    op, n = mod['op'], mod['amount']
    if op == 'PRIZE_SCALING_DAMAGE':
        return n * opp.prizes_taken
    if op == 'BENCH_SCALING':
        return n * ((len(p.bench) if mod['scope'] != 'opponent' else 0)
                    + (len(opp.bench) if mod['scope'] != 'own' else 0))
    if op == 'RETREAT_SCALING':
        return n * retreat_cost(opp, catalog)
    if op == 'EX_SCALING':
        return n * sum(normalized(catalog.name(m.top.logical_card_key)).endswith('ex') for m in opp.board)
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
    if op == 'BONUS':
        if mod['when'] == 'heads':
            return n if state.flip() else 0
        guard = {'opponent_damaged': opp.active.damage_counters, 'damaged': p.active.damage_counters,
                 'behind': len(p.prizes) > len(opp.prizes), 'last_three': len(opp.prizes) <= 3,
                 'ex': normalized(catalog.name(opp.active.top.logical_card_key)).endswith('ex'),
                 'stadium': state.stadium and state.stadium.owner_id == p.player_id,
                 'evolved': p.active.turn_evolved == state.turn_number}
        return n if guard[mod['when']] else 0
    raise ValueError(f'Unsupported attack modifier: {op}')


def _damage(state: MatchState, catalog: CardCatalog, target: PokemonInPlay, amount: int) -> None:
    p, opp = state.current, state.opponent(state.active_player)
    attacker = catalog.get_core(p.active.top.logical_card_key)
    defender = catalog.get_core(target.top.logical_card_key)
    if target is opp.active:
        boost = state.turn_flags.get('attack_boost')
        if boost and normalized(catalog.name(p.active.top.logical_card_key)).startswith(boost['prefix']):
            amount += boost['amount']
        for tool in p.active.attached_tools:
            name = catalog.name(tool.logical_card_key)
            if (name == '奇魯莉安' and 'Grass' in defender['types'] or
                    name == '沙奈朵' and 'Darkness' in defender['types']):
                amount += 30
            if normalized(catalog.name(target.top.logical_card_key)).endswith('ex') and (
                    name == '極限腰帶' or name == '電氣球' and catalog.name(p.active.top.logical_card_key) == '皮卡丘ex'):
                amount += 50
        for field in ('weaknesses', 'resistances'):
            for affinity in defender.get(field, []):
                symbol = affinity['type'] if isinstance(affinity, dict) else affinity
                if normalize_energy_type(symbol) in attacker['types']:
                    amount = amount * 2 if field == 'weaknesses' else amount - 30
                    break
    elif 'tera' in defender.get('rule_boxes', []) or any(passive(m, catalog, 'PROTECT_BENCH') for m in opp.board):
        amount = 0
    for ability in catalog.rules(target.top.logical_card_key).abilities:
        if ability.get('op') == 'DAMAGE_REDUCTION':
            amount -= ability['amount']
    amount = max(0, amount)
    if not target.total_damage and amount >= defender['hp'] and passive(target, catalog, 'SURVIVE_FULL_HP'):
        amount = max(0, defender['hp'] - 10)
    target.damage_counters += amount // 10
    state.event('DAMAGE', player_id=opp.player_id, amount=amount)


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
    then = rule('VARIABLE_HIT', zone=zone, hit=hit, amount=mod['amount'], recycle=mod.get('recycle'))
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
        state.event('CONFUSION_DAMAGE', player_id=p.player_id, amount=30)
        return
    if a.power:
        p.powers_used.append(a.power)
    modifier = compute_energy_damage_modifier(p.active, catalog)
    base, variable = a.damage, None
    for mod in a.modifiers:
        if mod['op'] in ('SELF_ENERGY_DISCARD_DAMAGE', 'SELF_COUNTER_DAMAGE'):
            variable = mod
        else:
            base += _bonus(state, catalog, mod)
    # Compute energy modifiers before any attack discards, including for bench hits.
    state.enqueue(*[{**e, 'energy_modifier': modifier, 'attack_index': index} for e in a.effects])
    hit = rule('ACTIVE_HIT', base=base, modifier=modifier)
    if variable and variable['op'] == 'SELF_COUNTER_DAMAGE':
        ask(state, Q.CHOOSE_OPTION, p.player_id, '選擇放置的傷害指示物數量',
            [str(n) for n in range(variable['limit'] + 1)],
            rule('SELF_COUNTER_HIT', hit=hit, amount=variable['amount']))
    elif variable:
        _variable_attack(state, catalog, variable, hit)
    else:
        state.enqueue(hit)


def _apply_condition(mon: PokemonInPlay, condition: str) -> None:
    exclusive = {'asleep', 'paralyzed', 'confused'}
    remove = exclusive if condition.casefold() in exclusive else {condition.casefold()}
    mon.special_conditions[:] = [v for v in mon.special_conditions if v.casefold() not in remove]
    mon.special_conditions.append(condition)


def resolve_combat(state: MatchState, catalog: CardCatalog, step: Json) -> None:
    """Resolve one attack or generic effect; no turn transition until all prompts finish."""
    op, p, opp = step['op'], state.current, state.opponent(state.active_player)
    if op == 'ACTIVE_HIT':
        if step['base'] > 0:
            _damage(state, catalog, opp.active, step['base'] + step['modifier'])
    elif op == 'SELF_COUNTER_HIT':
        count = int(step['selection'][0])
        p.active.damage_counters += count
        state.enqueue({**step['hit'], 'base': count * step['amount']})
    elif op == 'VARIABLE_HIT':
        chosen = step['selection']
        zones = [p.hand] if step['zone'] == 'hand' else [m.attached_energy for m in p.board]
        for zone in zones:
            for ref in ids(zone):
                if ref in chosen:
                    destination = p.deck if step['recycle'] else p.discard
                    destination.append(take(zone, ref))
        if step['recycle']:
            state.shuffle(p.deck)
        hit = step['hit']
        state.enqueue({**hit, 'base': hit['base'] + len(chosen) * step['amount']})
    elif op == 'RECOIL':
        p.active.damage_counters += step['amount'] // 10
    elif op == 'RETREAT_LOCK':
        opp.active.effect_markers['retreat_lock'] = state.turn_number + 1
    elif op == 'ATTACK_LOCK':
        p.active.effect_markers['attack_lock'] = {'turn': state.turn_number + 2,
                                                  'index': -1 if step['all'] else step['attack_index']}
    elif op == 'APPLY_CONDITION':
        if not step.get('heads') or state.flip():
            _apply_condition(opp.active, step['condition'])
            state.event('CONDITION', player_id=opp.player_id, condition=step['condition'])
    elif op == 'DISCARD_ALL_ENERGY':
        if not step.get('tails') or not state.flip():
            refs = {u.source_instance_id for u in extract_energy_units(p.active, catalog, state)
                    if not step.get('element') or step['element'] in u.provides}
            for ref in ids(p.active.attached_energy):
                if ref in refs:
                    p.discard.append(take(p.active.attached_energy, ref))
    elif op in ('BENCH_DAMAGE', 'PLACE_COUNTERS'):
        pool = opp.bench if step.get('bench', True) else opp.board
        if pool:
            if op == 'PLACE_COUNTERS' and step['count'] > 1:
                state.enqueue({**step, 'count': step['count'] - 1})
            n = 1 if op == 'PLACE_COUNTERS' else min(len(pool), step.get('count', 1))
            ask(state, Q.CHOOSE_POKEMON_TARGET, p.player_id, '選擇對手的寶可夢', ids(pool),
                rule('TARGET_HIT', counters=op == 'PLACE_COUNTERS',
                     amount=step.get('amount', 0) + step.get('energy_modifier', 0)), n, n, side='opponent')
    elif op == 'TARGET_HIT':
        for target in step['selection']:
            if step['counters']:
                opp.pokemon(target).damage_counters += 1
            else:
                _damage(state, catalog, opp.pokemon(target), step['amount'])
    else:
        run_effect(state, catalog, step)


def checkup(state: MatchState, catalog: CardCatalog) -> None:
    state.phase = Phase.BETWEEN_TURNS
    limit = state.turn_flags.pop('end_hand_limit', None)
    if limit is not None and len(state.current.hand) > limit:
        state.current.deck.extend(state.current.hand)
        state.current.hand.clear()
        state.shuffle(state.current.deck)
        state.current.draw(limit)
    for mon in state.current.board:
        for card in mon.attached_energy.copy():
            if energy_kind(card, catalog) == 'ignition':
                state.current.discard.append(take(mon.attached_energy, card.instance_id))
    for p in (state.current, state.opponent(state.active_player)):
        mon = p.active
        for condition in ('poisoned', 'burned', 'asleep', 'paralyzed'):
            if not afflicted(mon, condition):
                continue
            damage = {'poisoned': 1, 'burned': 2}.get(condition, 0)
            if damage:
                mon.damage_counters += damage
                state.event('CHECKUP_DAMAGE', player_id=p.player_id, condition=condition, amount=damage * 10)
            if ((condition in ('burned', 'asleep') and state.flip())
                    or (condition == 'paralyzed' and p is state.current)):
                mon.special_conditions[:] = [v for v in mon.special_conditions if v.casefold() != condition]
    state.enqueue(rule('KNOCK_OUT'), rule('NEXT_TURN'))


def knock_out(state: MatchState, catalog: CardCatalog) -> None:
    """Remove all defeated Pokémon before checking wins or asking for replacements."""
    order = [state.opponent(state.active_player), state.current]
    awards: dict[str, int] = {}
    for p in order:
        for mon in p.board:
            key = mon.top.logical_card_key
            doll = catalog.rules(key).trainer.get('op') == 'PLAY_DOLL'
            if mon.total_damage < (30 if doll else catalog.get_core(key)['hp']):
                continue
            if mon is p.active:
                p.active = None
            else:
                p.bench.remove(mon)
            p.discard.extend(mon.evolution_stack + mon.attached_energy + mon.attached_tools)
            recipient = state.opponent(p.player_id)
            n = 0 if doll else min(len(recipient.prizes), catalog.rules(key).prize_value)
            recipient.hand.extend(recipient.prizes[:n])
            del recipient.prizes[:n]
            recipient.prizes_taken += n
            awards[recipient.player_id] = awards.get(recipient.player_id, 0) + n
            state.event('KNOCK_OUT', player_id=p.player_id, prizes=n)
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
        state.enqueue(*(rule('PROMOTE', player_id=p.player_id) for p in order if not p.active))
