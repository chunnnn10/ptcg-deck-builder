"""Allow-list projection. Never send snapshots, command logs or queue data to clients."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict

from .catalog import CardCatalog
from .models import CardInstance, Json, MatchState, PlayerState, PokemonInPlay


def card_view(card: CardInstance, catalog: CardCatalog) -> Json:
    key = card.logical_card_key
    row, loc = catalog.get_core(key), catalog.get_locale(key)
    view = {**asdict(card), 'image_url': catalog.get_printing(card.printing_id).get('image_url', '')}
    for key in ('name', 'subtype_label', 'effect_text', 'rule_text'):
        view[key] = loc.get(key, '')
    for key in ('hp', 'stage', 'types', 'supertype', 'subtypes', 'evolves_from_name', 'weaknesses',
                'resistances', 'retreat_cost', 'rule_boxes'):
        view[key] = deepcopy(row.get(key))
    if row['supertype'] == 'trainer':
        view['trainer_type'] = catalog.rules(card.logical_card_key).trainer_type
    for group in ('abilities', 'attacks'):
        texts = {item['name_key']: item for item in loc[group]}
        view[group] = []
        for skill in row[group]:
            text = texts.get(skill['name_key'], {})
            item = {k: deepcopy(skill[k]) for k in ('name_key', 'energy_cost', 'damage_base', 'damage_modifier') if k in skill}
            view[group].append({**item, 'name': text.get('name', ''), 'effect': text.get('effect', '')})
    return view


def _pokemon(mon: PokemonInPlay, catalog: CardCatalog) -> Json:
    stack = [card_view(c, catalog) for c in mon.evolution_stack]
    if catalog.rules(mon.top.logical_card_key).trainer.get('op') == 'PLAY_DOLL':
        stack[-1]['hp'] = 30
    return {'instance_id': mon.instance_id, 'card': stack[-1], 'evolution_stack': stack,
            'attached_energy': [card_view(c, catalog) for c in mon.attached_energy],
            'attached_tools': [card_view(c, catalog) for c in mon.attached_tools],
            'damage_counters': mon.damage_counters, 'total_damage': mon.total_damage,
            'remaining_hp': max(0, stack[-1]['hp'] - mon.total_damage),
            'special_conditions': mon.special_conditions.copy(), 'turn_played': mon.turn_played,
            'turn_evolved': mon.turn_evolved, 'ability_used_this_turn': mon.ability_used_this_turn}


def _player(p: PlayerState, catalog: CardCatalog, own: bool) -> Json:
    view = {k: getattr(p, k) for k in ('player_id', 'name', 'mulligan_count', 'prizes_taken',
            'energy_attached_this_turn', 'supporter_played_this_turn', 'retreated_this_turn',
            'stadium_played_this_turn', 'max_bench_size')}
    view.update(hand_count=len(p.hand), deck_count=len(p.deck), prize_count=len(p.prizes),
                active=_pokemon(p.active, catalog) if p.active else None,
                bench=[_pokemon(mon, catalog) for mon in p.bench],
                discard=[card_view(c, catalog) for c in p.discard])
    if own:
        view['hand'] = [card_view(c, catalog) for c in p.hand]
    return view


def prompt_view(state: MatchState, catalog: CardCatalog, viewer: str | None) -> Json | None:
    q = state.pending_prompt
    if not q:
        return None
    if viewer != q.player_id:
        return {'player_id': q.player_id, 'prompt_type': q.prompt_type}
    result = asdict(q)
    zone = q.metadata.get('zone')
    if zone in ('deck', 'hand', 'discard', 'prizes'):
        cards = {c.instance_id: c for c in getattr(state.players[viewer], zone)}
        for option in result['options']:
            if option['id'] in cards:
                option['card'] = card_view(cards[option['id']], catalog)
    return result


def project_view(state: MatchState, catalog: CardCatalog, viewer_player_id: str | None = None) -> Json:
    """Return a detached JSON-ready view. Missing/unknown identity means spectator."""
    public = ('type', 'turn', 'player_id', 'amount', 'heads', 'reason', 'winner', 'prizes', 'condition')
    return {'match_id': state.match_id, 'version': len(state.command_log), 'turn_number': state.turn_number,
            'active_player': state.active_player, 'first_player': state.first_player, 'phase': state.phase,
            'players': {key: _player(p, catalog, key == viewer_player_id) for key, p in state.players.items()},
            'stadium': card_view(state.stadium, catalog) if state.stadium else None,
            'pending_prompt': prompt_view(state, catalog, viewer_player_id),
            'event_log': [{k: e[k] for k in public if k in e} for e in state.event_log],
            'winner': state.winner, 'win_reason': state.win_reason}
