"""Card-zone operations, trigger guards and resumable non-combat effects."""
from __future__ import annotations

from collections import Counter
from typing import Iterable

from .catalog import CardCatalog, normalized
from .energy import extract_energy_units
from .facts import rule
from .models import CardInstance, Json, MatchState, PlayerState, PokemonInPlay
from .prompts import PromptType as Q, ask


def take(zone: list[CardInstance], instance_id: str) -> CardInstance:
    index = next(i for i, card in enumerate(zone) if card.instance_id == instance_id)
    return zone.pop(index)


def ids(items: Iterable[CardInstance | PokemonInPlay]) -> list[str]:
    return [item.instance_id for item in items]


def matches(card: CardInstance, kind: str, catalog: CardCatalog) -> bool:
    key = card.logical_card_key
    row = catalog.get_core(key)
    basic = row['supertype'] == 'pokemon' and row['stage'] == 'Basic'
    energy = 'Basic Energy' in row['subtypes']
    if kind.startswith('energy:'):
        return energy and kind.split(':')[1] in row['types']
    if kind.startswith('name:'):
        return catalog.name(key) == kind.split(':')[1]
    if kind == 'plain_basic':
        return basic and not catalog.rules(key).rule_box
    return kind in ('any', row['supertype']) or {
        'basic': basic, 'basic70': basic and row['hp'] <= 70,
        'lightning_basic': basic and 'Lightning' in row['types'], 'basic_energy': energy,
        'pokemon_or_basic_energy': row['supertype'] == 'pokemon' or energy,
        'water_pokemon': row['supertype'] == 'pokemon' and 'Water' in row['types'],
        'tera': 'tera' in row.get('rule_boxes', []), 'supporter': 'Supporter' in row['subtypes'],
        'stadium': 'Stadium' in row['subtypes'],
    }.get(kind, False)


def can_evolve(state: MatchState, catalog: CardCatalog, mon: PokemonInPlay, card: CardInstance,
               *, candy: bool = False) -> bool:
    # Neither player may evolve during their own first turn.
    if state.turn_number <= 2 or mon.turn_played == state.turn_number or mon.turn_evolved == state.turn_number:
        return False
    top, new = catalog.get_core(mon.top.logical_card_key), catalog.get_core(card.logical_card_key)
    if new['supertype'] != 'pokemon' or not new['evolves_from_name']:
        return False
    old_name = normalized(catalog.name(mon.top.logical_card_key))
    previous = new['evolves_from_name']
    if candy:
        if top['stage'] != 'Basic' or new['stage'] != 'Stage 2':
            return False
        if new.get('basic_name'):
            return normalized(new['basic_name']) == old_name
        return any(stage['stage'] == 'Stage 1' and normalized(stage['evolves_from_name']) == old_name
                   for stage in map(catalog.get_core, catalog.keys_named(previous)))
    if normalized(previous) != old_name:
        return False
    return (top['stage'], new['stage']) in {('Basic', 'Stage 1'), ('Stage 1', 'Stage 2'), ('Basic', '其他')}


def evolve(state: MatchState, catalog: CardCatalog, mon: PokemonInPlay, card: CardInstance) -> None:
    mon.evolution_stack.append(card)
    mon.turn_evolved = state.turn_number
    mon.clear_effects()
    mon.ability_used_this_turn = False
    for step in catalog.rules(card.logical_card_key).abilities:
        if step.get('trigger') == 'evolve' and ready(state, catalog, step):
            mon.ability_used_this_turn = True
            state.enqueue(step)


def _candy_targets(state: MatchState, catalog: CardCatalog) -> list[PokemonInPlay]:
    return [mon for mon in state.current.board
            if any(can_evolve(state, catalog, mon, c, candy=True) for c in state.current.hand)]


def _targets(p: PlayerState, catalog: CardCatalog, step: Json) -> list[PokemonInPlay]:
    if step['op'] == 'HEAL':
        return [m for m in p.board if (m.damage_counters or (step.get('cure') and m.special_conditions))
                and (not step.get('energy') or any(step['energy'] in u.provides for u in extract_energy_units(m, catalog)))]
    pool = p.bench if step.get('bench') else p.board
    if step.get('self_only'):
        pool = [p.active] if p.active else []
    return [m for m in pool if not step.get('target_type')
            or step['target_type'] in catalog.get_core(m.top.logical_card_key)['types']]


def _switch_targets(p: PlayerState, catalog: CardCatalog, step: Json) -> list[PokemonInPlay]:
    if not step.get('element'):
        return p.bench
    eligible = [m for m in p.board if step['element'] in catalog.get_core(m.top.logical_card_key)['types']]
    return [m for m in eligible if m is not p.active] if p.active in eligible else []


def _water_moves(p: PlayerState, catalog: CardCatalog) -> dict[str, list[str]]:
    names = ('可達鴨', '墨海馬', '海星星', '寶石海星GX', '鯉魚王', '暴鯉龍', '拉普拉斯')
    targets = [m for m in p.board if catalog.name(m.top.logical_card_key).endswith(names)]
    return {u.source_instance_id: ids(t for t in targets if t is not m)
            for m in p.board if any(t is not m for t in targets)
            for u in extract_energy_units(m, catalog) if 'Water' in u.provides}


def ready(state: MatchState, catalog: CardCatalog, step: Json, *, from_hand: bool = False) -> bool:
    """Authoritative preconditions. Never test for specific hits in a hidden deck."""
    p, opp = state.current, state.opponent(state.active_player)
    op = step.get('op')
    if step.get('behind') and len(p.prizes) <= len(opp.prizes):
        return False
    if step.get('once') in state.turn_flags or step.get('power') in p.powers_used:
        return False
    if step.get('tera') and not any(matches(m.top, 'tera', catalog) for m in p.board):
        return False
    if op == 'SEQUENCE':
        return any(ready(state, catalog, child) for child in step['steps'])
    if op == 'PLAY_DOLL':
        return len(p.bench) < p.max_bench_size
    if op == 'MOVE_WATER':
        return bool(_water_moves(p, catalog))
    if op == 'ATTACK_BOOST':
        return any(normalized(catalog.name(m.top.logical_card_key)).startswith(step['prefix']) for m in p.board)
    if op == 'SWITCH_OPPONENT_ACTIVE':
        return bool(opp.bench)
    if op == 'SWITCH_OWN_ACTIVE':
        return bool(_switch_targets(p, catalog, step))
    if op == 'RARE_CANDY_EVOLVE':
        return bool(_candy_targets(state, catalog))
    if op == 'HEAL':
        return bool(_targets(p, catalog, step))
    if op == 'DISCARD_COST_THEN_SEARCH':
        return len(p.hand) - int(from_hand) >= step['count'] and ready(state, catalog, step['then'])
    if op == 'DISCARD_DRAW':
        return bool(p.deck) and any(matches(c, step['filter'], catalog) for c in p.hand)
    if op == 'SEARCH_DECK':
        return bool(p.deck) and (step['destination'] != 'bench' or len(p.bench) < p.max_bench_size)
    if op == 'ATTACH_ENERGY_FROM_DECK' and not _targets(p, catalog, step):
        return False
    if op == 'RECOVER_DISCARD' or step.get('zone') == 'discard':
        return any(matches(c, step['filter'], catalog) for c in p.discard)
    if op == 'DRAW_UNTIL':
        return bool(p.deck) and len(p.hand) - int(from_hand) < _draw_limit(state, step)
    if op in ('DRAW', 'DISCARD_HAND_DRAW', 'LOOK_TOP', 'ATTACH_ENERGY_FROM_DECK'):
        return bool(p.deck)
    return op in ('IONO_SHUFFLE_DRAW', 'SHUFFLE_DRAW')


def _draw_limit(state: MatchState, step: Json) -> int:
    return step.get('first', step['count']) if state.turn_number <= 2 else step['count']


def energy_prompt(state: MatchState, catalog: CardCatalog, count: int, reason: str) -> None:
    p = state.current
    units = Counter(u.source_instance_id for u in extract_energy_units(p.active, catalog, state))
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
        [{'id': key, 'units': value} for key, value in units.items()], rule('PAY_ENERGY'),
        minimum, count, required_units=count, reason=reason, zone='attached_energy')


def _choose_cards(state: MatchState, catalog: CardCatalog, step: Json) -> None:
    p, op = state.current, step['op']
    zone = step.get('zone', 'discard' if op == 'RECOVER_DISCARD' else 'deck')
    cards = [c for c in getattr(p, zone) if matches(c, step['filter'], catalog)]
    # Deck search never exposes the original draw order. Even a failed search shuffles.
    if zone == 'deck':
        cards.sort(key=lambda c: c.instance_id)
    count = step['count']
    dest = step.get('destination', 'hand')
    if dest == 'bench':
        count = min(count, p.max_bench_size - len(p.bench))
    if step.get('end'):
        state.enqueue(rule('END_TURN'))
    if zone == 'deck' or dest == 'deck':
        state.enqueue(rule('SHUFFLE'))
    if not cards or not count:
        return
    different = bool(step.get('different_types'))
    options = [{'id': c.instance_id} for c in cards]
    if different:
        for opt, card in zip(options, cards):
            opt['element'] = catalog.get_core(card.logical_card_key)['types'][0]
    attach = op == 'ATTACH_ENERGY_FROM_DECK'
    then = rule('ATTACH_SELECTED', step=step, zone=zone) if attach else rule('MOVE_CARDS', zone=zone, dest=dest)
    title = '選擇要附加的能量' if attach else '從牌庫選牌' if zone == 'deck' else '從棄牌區選牌'
    if dest == 'split':
        title = '選擇不同屬性的基本能量（第一張加入手牌，第二張附加）'
        then = rule('SPLIT_ENERGY')
    minimum = int(bool(step.get('required') or op == 'RECOVER_DISCARD' and not step.get('optional')))
    ask(state, Q.CHOOSE_CARDS, p.player_id, title, options, then, minimum, count, zone=zone,
        filter=step['filter'], destination='attach' if attach else dest, different_types=different)


def _attach_selected(state: MatchState, catalog: CardCatalog, step: Json) -> None:
    cards, spec, p = step['selection'], step['step'], state.current
    targets = _targets(p, catalog, spec)
    if not cards or not targets:
        return
    batch = cards if spec.get('together') else cards[:1]
    if len(batch) < len(cards):
        state.enqueue({**step, 'selection': cards[1:]})
    then = rule('ATTACH_TO_TARGET', cards=batch, zone=step['zone'])
    if spec.get('self_only'):
        state.enqueue({**then, 'selection': ids(targets)})
    else:
        ask(state, Q.CHOOSE_POKEMON_TARGET, p.player_id, '選擇要附加能量的寶可夢', ids(targets), then, side='own')


def run_effect(state: MatchState, catalog: CardCatalog, step: Json) -> None:
    op, p = step['op'], state.current
    pid, opp = p.player_id, state.opponent(p.player_id)
    selected = step.get('selection', [])
    if op == 'SEQUENCE':
        state.enqueue(*step['steps'])
    elif op == 'ATTACK_BOOST':
        state.turn_flags['attack_boost'] = step
    elif op == 'MOVE_WATER':
        moves = _water_moves(p, catalog)
        ask(state, Q.CHOOSE_CARDS, pid, '選擇要改附的水能量', moves, rule('MOVE_WATER_TARGETS', moves=moves),
            0, len(moves), zone='attached_energy', filter='Water')
    elif op == 'MOVE_WATER_TARGETS':
        state.enqueue(*(rule('MOVE_ONE', ref=ref, targets=step['moves'][ref]) for ref in selected))
    elif op == 'MOVE_ONE':
        ask(state, Q.CHOOSE_POKEMON_TARGET, pid, '選擇要改附的寶可夢', step['targets'],
            rule('MOVE_FINISH', ref=step['ref']), side='own')
    elif op == 'MOVE_FINISH':
        source = next(m for m in p.board if step['ref'] in ids(m.attached_energy))
        p.pokemon(selected[0]).attached_energy.append(take(source.attached_energy, step['ref']))
    elif op == 'SPLIT_ENERGY':
        if selected:
            p.hand.append(take(p.deck, selected[0]))
        if len(selected) > 1:
            state.enqueue(rule('ATTACH_SELECTED', selection=selected[1:], zone='deck', step=rule('ATTACH_ENERGY_FROM_DECK')))
    elif op == 'DRAW':
        if 'end_hand_limit' in step:
            state.turn_flags['end_hand_limit'] = step['end_hand_limit']
        count = step['count']
        if 'bonus_name' in step:
            count += 2 * sum(catalog.name(c.logical_card_key) == step['bonus_name'] for c in p.discard[:-1])
        drawn = min(count, len(p.deck))
        p.draw(count)
        if drawn:
            state.event('DRAW', player_id=pid, count=drawn)
    elif op == 'DRAW_UNTIL':
        needed = max(0, _draw_limit(state, step) - len(p.hand))
        drawn = min(needed, len(p.deck))
        p.draw(needed)
        if drawn:
            state.event('DRAW', player_id=pid, count=drawn)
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
        target_draw = step.get('six_prizes', step['count']) if len(p.prizes) == 6 else step['count']
        drawn = min(target_draw, len(p.deck))
        p.draw(target_draw)
        if drawn:
            state.event('DRAW', player_id=pid, count=drawn)
    elif op == 'IONO_SHUFFLE_DRAW':
        for player, side in [(p, 'own'), (opp, 'other')]:
            state.shuffle(player.hand)
            player.deck.extend(player.hand)
            player.hand.clear()
            target_draw = step.get(side, len(player.prizes))
            drawn = min(target_draw, len(player.deck))
            player.draw(target_draw)
            if drawn:
                state.event('DRAW', player_id=player.player_id, count=drawn)
    elif op == 'SHUFFLE':
        state.shuffle(p.deck)
    elif op in ('SEARCH_DECK', 'RECOVER_DISCARD', 'ATTACH_ENERGY_FROM_DECK'):
        _choose_cards(state, catalog, step)
    elif op == 'LOOK_TOP':
        top = ids(p.deck[:step['count']])
        n = min(len(top), step['take'])
        ask(state, Q.CHOOSE_CARDS, pid, '選牌加入手牌', top, rule('TAKE_TOP', top=top, shuffle=step.get('shuffle')),
            n, n, zone='deck', filter='top')
    elif op == 'TAKE_TOP':
        p.hand.extend(take(p.deck, ref) for ref in selected)
        rest = [take(p.deck, ref) for ref in step['top'] if ref not in selected]
        state.shuffle(rest)
        p.deck.extend(rest)
        if step['shuffle']:
            state.shuffle(p.deck)
    elif op == 'MOVE_CARDS':
        for ref in selected:
            card = take(getattr(p, step['zone']), ref)
            if step['dest'] == 'bench':
                p.play_basic(card, state.turn_number)
            else:
                getattr(p, step['dest']).append(card)
    elif op in ('DISCARD_COST_THEN_SEARCH', 'DISCARD_DRAW'):
        kind = step.get('filter', 'any')
        n = step['count'] if op == 'DISCARD_COST_THEN_SEARCH' else 1
        state.enqueue(step.get('then') or rule('DRAW', count=step['count']))
        ask(state, Q.CHOOSE_CARDS, pid, f'丟棄{n}張手牌', ids(c for c in p.hand if matches(c, kind, catalog)),
            rule('MOVE_CARDS', zone='hand', dest='discard'), n, n, zone='hand', filter=kind, destination='discard')
    elif op == 'RARE_CANDY_EVOLVE':
        ask(state, Q.CHOOSE_POKEMON_TARGET, pid, '選擇可進化的基礎寶可夢', ids(_candy_targets(state, catalog)),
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
        state.event('EVOLVE', player_id=pid,
                    card_key=card.logical_card_key,
                    printing_id=card.printing_id,
                    from_key=from_key,
                    target_id=mon.instance_id,
                    target_zone='active' if mon is p.active else 'bench')
    elif op == 'ATTACH_SELECTED':
        _attach_selected(state, catalog, step)
    elif op == 'ATTACH_TO_TARGET':
        mon = p.pokemon(selected[0])
        mon.attached_energy.extend(take(getattr(p, step['zone']), ref) for ref in step['cards'])
    elif op in ('SWITCH_OWN_ACTIVE', 'SWITCH_OPPONENT_ACTIVE', 'PROMOTE'):
        owner = opp if op == 'SWITCH_OPPONENT_ACTIVE' else state.players[step.get('player_id', pid)]
        chooser = pid if op == 'SWITCH_OPPONENT_ACTIVE' else owner.player_id
        kind = Q.CHOOSE_POKEMON_TARGET if owner.player_id != chooser else Q.CHOOSE_PROMOTION
        ask(state, kind, chooser, '選擇新的戰鬥寶可夢', ids(_switch_targets(owner, catalog, step)),
            rule('SWAP', owner=owner.player_id), side='own' if owner.player_id == chooser else 'opponent')
    elif op == 'SWAP':
        owner = state.players[step['owner']]
        owner.promote(selected[0])
        if owner.active:
            state.event('PROMOTE', player_id=owner.player_id,
                        card_key=owner.active.top.logical_card_key,
                        printing_id=owner.active.top.printing_id,
                        target_id=owner.active.instance_id, target_zone='active')
    elif op == 'ENERGY_DISCARD':
        energy_prompt(state, catalog, step['count'], step.get('reason', 'attack'))
    elif op == 'PAY_ENERGY':
        p.discard.extend(take(p.active.attached_energy, ref) for ref in selected)
    elif op == 'HEAL':
        ask(state, Q.CHOOSE_POKEMON_TARGET, pid, '選擇要恢復的寶可夢', ids(_targets(p, catalog, step)),
            {**step, 'op': 'HEAL_TARGET'}, side='own')
    elif op in ('HEAL_TARGET', 'HEAL_SELF'):
        mon = p.pokemon(selected[0]) if selected else p.active
        healed = min(mon.total_damage, step['amount'])
        mon.damage_counters = max(0, mon.damage_counters - step['amount'] // 10)
        if step.get('cure'):
            mon.special_conditions.clear()
        if healed > 0:
            state.event('HEAL', player_id=pid, amount=healed,
                        target_key=mon.top.logical_card_key,
                        target_id=mon.instance_id,
                        target_zone='active' if mon is p.active else 'bench')
    elif op == 'DISCARD_STADIUM':
        if state.stadium:
            ask(state, Q.CHOOSE_OPTION, pid, '丟棄競技場嗎？', [{'id': 'yes', 'label': '是'}, {'id': 'no', 'label': '否'}],
                rule('STADIUM_DECISION'))
    elif op == 'STADIUM_DECISION':
        if selected == ['yes']:
            discard_stadium(state)
    else:
        raise ValueError(f'Unsupported server effect: {op}')


def discard_stadium(state: MatchState) -> None:
    if state.stadium:
        state.players[state.stadium.owner_id].discard.append(state.stadium)
        state.stadium = None
