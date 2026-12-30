"""Deterministic, single-command bot. It never inspects either deck or prize pile."""
from __future__ import annotations

from typing import cast

from .engine import BattleEngine
from .models import Command, Json, MatchState
from .prompts import PromptType as Q


def _answer(engine: BattleEngine, state: MatchState, pid: str, action: Json) -> Command:
    options, meta, kind = action['options'], action['metadata'], action['prompt_type']
    p = state.players[pid]
    own = {m.instance_id: m for m in p.board}
    other = {m.instance_id: m for m in state.opponent(pid).board}

    def priority(opt: Json) -> int:
        ref = opt['id']
        if kind == Q.CHOOSE_MULLIGAN_DRAW:
            return int(ref)
        if 'units' in opt:
            return opt['units']
        if 'card' in opt:
            c = opt['card']
            value = c['hp'] + (100 if c['stage'] == 'Stage 2' else 0)
            if c['name'] == '神奇糖果' and any(engine.catalog.name(m.top.logical_card_key) in ('小火龍', '波波') for m in p.board):
                value += 200
            if c['supertype'] == 'energy':
                value = 40
            return -value if meta.get('destination') == 'discard' else value
        if ref in own:
            m = own[ref]
            hp = engine.catalog.get_core(m.top.logical_card_key)['hp'] - m.total_damage
            if kind == Q.CHOOSE_PROMOTION:
                return hp + 90 * len(m.attached_energy)
            return hp + (200 if m is p.active else 0) - 80 * len(m.attached_energy)
        if ref in other:
            m = other[ref]
            return m.total_damage - engine.catalog.get_core(m.top.logical_card_key)['hp']
        return 0

    chosen, elements, total = [], set(), 0
    for opt in sorted(options, key=priority, reverse=True):
        if len(chosen) == action['max_select']:
            break
        if meta.get('different_types') and opt['element'] in elements:
            continue
        elements.add(opt.get('element'))
        chosen.append(opt['id'])
        total += opt.get('units', 0)
        if 'required_units' in meta and total >= meta['required_units']:
            break
    return {'type': 'RESPOND_PROMPT', 'prompt_id': action['prompt_id'], 'selection': chosen}


def choose_bot_command(engine: BattleEngine, state: MatchState, player_id: str,
                       seed: int | None = None) -> Command | None:
    """Return None when waiting. Tie-breaking uses only the optional seed, not match RNG."""
    actions = engine.get_legal_actions(state, player_id)
    if not actions:
        return None
    if state.pending_prompt:
        return _answer(engine, state, player_id, actions[0])
    p, cat = state.players[player_id], engine.catalog
    hand = {c.instance_id: c.logical_card_key for c in p.hand}
    active = p.active
    attacks = cat.rules(active.top.logical_card_key).attacks
    can_hit = any(a['type'] == 'DECLARE_ATTACK' for a in actions)

    def score(cmd: Json) -> int:
        kind = cmd['type']
        if kind == 'PLAY_BASIC':
            return 110
        if kind == 'EVOLVE':
            return 130
        if kind == 'USE_ABILITY':
            ability = cat.rules(p.pokemon(cmd['pokemon_id']).top.logical_card_key).abilities[cmd['ability_index']]
            if ability['op'] in ('DISCARD_DRAW', 'DRAW') and len(p.deck) <= 5:
                return -1
            return 92
        if kind == 'USE_STADIUM':
            return 75 if cat.rules(state.stadium.logical_card_key).trainer.get('op') == 'SEARCH_DECK' else -1
        if kind == 'ATTACH_ENERGY':
            m = p.pokemon(cmd['target_id'])
            key = hand[cmd['card_id']]
            jet = cat.name(key) == '噴射能量'
            if jet and can_hit and m is not active:
                return -1
            costs = [t for a in cat.rules(m.top.logical_card_key).attacks for t in a.cost]
            fit = any(t in costs for t in cat.get_core(key)['types'])
            return 68 + 12 * fit + (12 if m is active and not can_hit else 0) - 3 * len(m.attached_energy)
        if kind == 'PLAY_TRAINER':
            key = hand[cmd['card_id']]
            op = cat.rules(key).trainer.get('op')
            if 'Stadium' in cat.get_core(key)['subtypes']:
                return 78
            if 'target_id' in cmd:
                return 70 if cmd['target_id'] == active.instance_id else 51
            if op in ('DISCARD_HAND_DRAW', 'IONO_SHUFFLE_DRAW', 'DRAW', 'SHUFFLE_DRAW'):
                return 55 if len(p.hand) <= 4 and len(p.deck) > 10 else -1
            if op == 'SWITCH_OWN_ACTIVE':
                return 57 if not can_hit and any(m.attached_energy for m in p.bench) else -1
            if op == 'SWITCH_OPPONENT_ACTIVE':
                return 56 if can_hit else -1
            return {'RARE_CANDY_EVOLVE': 125, 'SEARCH_DECK': 95, 'DISCARD_COST_THEN_SEARCH': 62}.get(op, 58)
        if kind == 'DECLARE_ATTACK':
            return 30 + min(20, attacks[cmd['attack_index']].damage // 15)
        if kind == 'RETREAT':
            return 10 if not can_hit and any(m.attached_energy for m in p.bench) else -1
        return 0 if kind == 'PASS_TURN' else -1

    scores = [score(cmd) for cmd in actions]
    best = max(scores)
    tied = [cmd for cmd, value in zip(actions, scores) if value == best]
    return cast(Command, tied[(seed or 0) % len(tied)])
