"""Allow-list projection. Never send snapshots, command logs or queue data to clients."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict

from .catalog import CardCatalog
from .combat import active_locks, estimate_attack_damage, retreat_cost
from .facts import PASSIVE_OPS
from .hp_rules import hp_view
from .models import CardInstance, Json, MatchState, PlayerState, PokemonInPlay

_ALLOWED_ONCE_FLAGS = frozenset({'quick_search', 'adrena_brain'})
_INTERNAL_TURN_FLAGS = frozenset({
    'stadium_used', 'attack_boost', 'turn_damage_boosts', 'next_turn_dr',
    'prevent_ex_damage', 'boomerang_return', 'nitro_return', 'end_hand_limit',
    'extra_prize_on_ko', 'ko_by_turn',
})

_EVENT_CATEGORY = {
    'START_TURN': 'turn_start',
    'DRAW': 'draw',
    'PLAY_BASIC': 'play_pokemon',
    'EVOLVE': 'evolve',
    'ATTACH_ENERGY': 'attach_energy',
    'PLAY_TRAINER': 'play_trainer',
    'USE_STADIUM': 'play_trainer',
    'USE_ABILITY': 'use_ability',
    'ABILITY': 'use_ability',
    'DECLARE_ATTACK': 'attack',
    'DAMAGE': 'damage',
    'CONFUSION_DAMAGE': 'damage',
    'CHECKUP_DAMAGE': 'damage',
    'CONDITION': 'damage',
    'COUNTERS_MOVED': 'damage',
    'COUNTERS_PLACED': 'damage',
    'LOCK': 'damage',
    'KNOCK_OUT': 'knockout',
    'PRIZE': 'prize',
    'RETREAT': 'retreat',
    'PROMOTE': 'retreat',
    'RETURN_DOLL': 'retreat',
    'RETURN_SELF': 'retreat',
    'HEAL': 'heal',
    'GAME_OVER': 'victory',
    'CONCEDE': 'victory',
    'PASS_TURN': 'turn_end',
    'COIN_FLIP': 'coin',
}
_COND_ZH = {'poisoned': '中毒', 'burned': '灼傷', 'asleep': '睡眠', 'paralyzed': '麻痺', 'confused': '混亂'}
_LOCK_ZH = {'item': '物品卡', 'supporter': '支援者卡', 'stadium': '競技場卡'}
_REASON_ZH = {
    'PRIZES': '取完所有獎賞卡',
    'NO_POKEMON': '對手場上沒有剩餘寶可夢',
    'DECK_OUT': '對手牌庫抽乾無法抽牌',
    'CONCEDE': '對手選擇認輸',
    'SIMULTANEOUS_KO': '雙方同時氣絕',
}


def card_view(card: CardInstance, catalog: CardCatalog) -> Json:
    key = card.logical_card_key
    row, loc = catalog.get_core(key), catalog.get_locale(key)
    printing = catalog.get_printing(card.printing_id)
    local_url, remote_url = catalog.image_urls(card.printing_id)
    rules = catalog.rules(key)
    marks = row.get('regulation_marks') or []
    support = rules.support or {'status': 'not_applicable', 'unsupported_clauses': []}
    support_status = support.get('status', 'not_applicable')
    unsupported_clauses = deepcopy(support.get('unsupported_clauses', []))
    view = {
        **asdict(card),
        'image_url': local_url,
        'remote_image_url': remote_url,
        'set_code': printing.get('set_code') or '',
        'set_number': printing.get('set_number') or '',
        'regulation_mark': printing.get('regulation_mark') or (marks[-1] if marks else ''),
        'rarity': printing.get('rarity') or '',
        'is_basic_energy': 'Basic Energy' in (row.get('subtypes') or []),
        'is_synthetic': card.printing_id.startswith('demo:') or not (local_url or remote_url),
        'prize_value': rules.prize_value,
        'ace_spec': rules.ace_spec,
        'mega': bool(rules.mega),
        'effect_supported': support_status in ('full', 'not_applicable'),
        'support_status': support_status,
        'unsupported_clauses': unsupported_clauses,
        'energy_types': deepcopy(row.get('types') or []),
    }
    for field in ('name', 'subtype_label', 'effect_text', 'rule_text'):
        view[field] = loc.get(field, '')
    for field in ('hp', 'stage', 'types', 'supertype', 'subtypes', 'evolves_from_name', 'weaknesses',
                  'resistances', 'retreat_cost', 'rule_boxes'):
        view[field] = deepcopy(row.get(field))
    if row['supertype'] == 'trainer':
        view['trainer_type'] = rules.trainer_type
    for group in ('abilities', 'attacks'):
        texts = {item['name_key']: item for item in loc[group]}
        view[group] = []
        for idx, skill in enumerate(row[group]):
            text = texts.get(skill['name_key'], {})
            item = {k: deepcopy(skill[k]) for k in ('name_key', 'energy_cost', 'damage_base', 'damage_modifier') if k in skill}
            extra: Json = {}
            if group == 'abilities':
                step = rules.abilities[idx] if idx < len(rules.abilities) else {}
                eff = str(text.get('effect') or '').strip()
                op = step.get('op') if isinstance(step, dict) else None
                supported = True if not eff else bool(op and op != 'UNSUPPORTED')
                if supported and op and op != 'UNSUPPORTED':
                    fam = step.get('once_family') or step.get('once') or ''
                    if not fam and op == 'SEQUENCE':
                        for ch in step.get('steps', []):
                            if isinstance(ch, dict) and (ch.get('once_family') or ch.get('once')):
                                fam = ch.get('once_family') or ch.get('once')
                                break
                    if op in PASSIVE_OPS:
                        extra['limit_scope'] = 'passive'
                    elif step.get('unlimited'):
                        extra['limit_scope'] = 'unlimited'
                    elif fam:
                        extra['limit_scope'] = 'player_wide'
                    else:
                        extra['limit_scope'] = 'per_copy'
                    extra['once_family'] = str(fam) if fam else ''
            else:
                atk = rules.attacks[idx] if idx < len(rules.attacks) else None
                supported = bool(atk.supported) if atk is not None else True
            view[group].append({**item, 'name': text.get('name', ''), 'effect': text.get('effect', ''),
                                'supported': supported, **extra})
    return view


def _pokemon(mon: PokemonInPlay, catalog: CardCatalog, *, state: MatchState | None = None,
             player_id: str | None = None, is_active: bool = False) -> Json:
    stack = [card_view(c, catalog) for c in mon.evolution_stack]
    top_rules = catalog.rules(mon.top.logical_card_key)
    if top_rules.trainer.get('op') == 'PLAY_DOLL':
        stack[-1]['hp'] = int(top_rules.trainer.get('hp', 30))
    if is_active and state is not None and player_id is not None:
        for idx, atk in enumerate(stack[-1]['attacks']):
            atk['damage_preview'] = estimate_attack_damage(state, catalog, player_id, idx)
    hv = hp_view(state, catalog, mon) if state is not None else None
    eff_max_hp = hv['max_hp'] if hv is not None else int(stack[-1]['hp'])
    hp_bonus = hv['bonus'] if hv is not None else 0
    hp_mods = hv['modifiers'] if hv is not None else []
    rem_hp = hv['remaining_hp'] if hv is not None else max(0, eff_max_hp - mon.total_damage)
    result = {'instance_id': mon.instance_id, 'card': stack[-1], 'evolution_stack': stack,
              'attached_energy': [card_view(c, catalog) for c in mon.attached_energy],
              'attached_tools': [card_view(c, catalog) for c in mon.attached_tools],
              'damage_counters': mon.damage_counters, 'total_damage': mon.total_damage,
              'max_hp': eff_max_hp, 'hp_bonus': hp_bonus, 'hp_modifiers': hp_mods,
              'remaining_hp': rem_hp,
              'special_conditions': mon.special_conditions.copy(), 'turn_played': mon.turn_played,
              'turn_evolved': mon.turn_evolved, 'ability_used_this_turn': mon.ability_used_this_turn}
    if is_active and state is not None and player_id is not None:
        result['effective_retreat_cost'] = retreat_cost(state.players[player_id], catalog, state)
    return result


def _player(state: MatchState, p: PlayerState, catalog: CardCatalog, own: bool) -> Json:
    view = {k: getattr(p, k) for k in ('player_id', 'name', 'mulligan_count', 'prizes_taken',
            'energy_attached_this_turn', 'supporter_played_this_turn', 'retreated_this_turn',
            'stadium_played_this_turn', 'max_bench_size')}
    view.update(powers_used=p.powers_used.copy(),
                hand_count=len(p.hand), deck_count=len(p.deck), prize_count=len(p.prizes),
                active=_pokemon(p.active, catalog, state=state, player_id=p.player_id, is_active=True) if p.active else None,
                bench=[_pokemon(mon, catalog, state=state, player_id=p.player_id) for mon in p.bench],
                discard=[card_view(c, catalog) for c in p.discard])
    if own:
        view['hand'] = [card_view(c, catalog) for c in p.hand]
    return view


def _event_view(event: Json, state: MatchState, catalog: CardCatalog, live_board_ids: set[str]) -> Json:
    public = ('type', 'turn', 'player_id', 'amount', 'heads', 'reason', 'winner', 'prizes', 'condition', 'count',
              'lock', 'expiry_turn', 'accepted', 'trigger')
    out: Json = {k: event[k] for k in public if k in event}
    kind = event.get('type', '')
    pid = event.get('player_id')
    pname = state.players[pid].name if pid in state.players else (pid or '')
    out['category'] = _EVENT_CATEGORY.get(kind, 'action')
    if pname:
        out['player_name'] = pname

    card_name = ''
    if key := event.get('card_key'):
        if key in catalog.core:
            card_name = catalog.name(key)
            out['card_name'] = card_name
            pid_ref = event.get('printing_id') or catalog.default_printing_id(key)
            local_url, remote_url = catalog.image_urls(pid_ref)
            if local_url:
                out['image_url'] = local_url
            if remote_url:
                out['remote_image_url'] = remote_url
            loc = catalog.get_locale(key)
            if 'attack_index' in event and 0 <= event['attack_index'] < len(loc.get('attacks', [])):
                out['attack_name'] = loc['attacks'][event['attack_index']].get('name', '')
            if 'ability_index' in event and 0 <= event['ability_index'] < len(loc.get('abilities', [])):
                out['ability_name'] = loc['abilities'][event['ability_index']].get('name', '')

    from_name = ''
    if fkey := event.get('from_key'):
        if fkey in catalog.core:
            from_name = catalog.name(fkey)
            out['from_name'] = from_name

    target_name = ''
    if tkey := event.get('target_key'):
        if tkey in catalog.core:
            target_name = catalog.name(tkey)
            out['target_name'] = target_name
            if tpid := event.get('target_printing_id'):
                t_local, t_remote = catalog.image_urls(tpid)
                if t_local:
                    out['target_image_url'] = t_local
                if t_remote:
                    out['target_remote_image_url'] = t_remote

    if tz := event.get('target_zone'):
        out['target_zone'] = tz
    # Only expose board instance_ids for Pokémon currently on the public board.
    if (tid := event.get('target_id')) and tid in live_board_ids:
        out['target_instance_id'] = tid

    out['text_zh'] = _format_event_zh(out, kind, pname, card_name, from_name, target_name, event)
    return out


def _format_event_zh(out: Json, kind: str, pname: str, card_name: str, from_name: str, target_name: str, raw: Json) -> str:
    cond = _COND_ZH.get(str(out.get('condition', '')).casefold(), out.get('condition', ''))
    if kind == 'START_TURN':
        return f'{pname} 開始第 {out.get("turn", "")} 回合並抽了 {out.get("count", 1)} 張卡'
    if kind == 'DRAW':
        return f'{pname} 從牌庫抽了 {out.get("count", 1)} 張卡'
    if kind == 'PLAY_BASIC':
        return f'{pname} 將「{card_name}」放上備戰區' if card_name else f'{pname} 派出基礎寶可夢'
    if kind == 'EVOLVE':
        if from_name and card_name:
            return f'{pname} 將「{from_name}」進化為「{card_name}」'
        return f'{pname} 進化為「{card_name}」' if card_name else f'{pname} 進行進化'
    if kind == 'ATTACH_ENERGY':
        if card_name and target_name:
            return f'{pname} 將「{card_name}」附於「{target_name}」'
        return f'{pname} 附加了能量卡'
    if kind == 'PLAY_TRAINER':
        ttype = raw.get('trainer_type', '')
        if ttype == 'Pokémon Tool' and card_name and target_name:
            return f'{pname} 將道具「{card_name}」裝備於「{target_name}」'
        if ttype == 'Stadium' and card_name:
            return f'{pname} 放置競技場「{card_name}」'
        return f'{pname} 使用了「{card_name}」' if card_name else f'{pname} 使用訓練家卡'
    if kind == 'USE_STADIUM':
        return f'{pname} 發動競技場「{card_name}」效果' if card_name else f'{pname} 使用競技場'
    if kind in ('USE_ABILITY', 'ABILITY'):
        aname = out.get('ability_name', '')
        if kind == 'ABILITY' and not out.get('accepted', True):
            return f'{pname} 略過發動特性'
        if card_name and aname:
            return f'{pname} 發動「{card_name}」特性【{aname}】'
        return f'{pname} 發動特性'
    if kind == 'DECLARE_ATTACK':
        atk = out.get('attack_name', '')
        if card_name and atk:
            return f'{pname} 的「{card_name}」使出【{atk}】！'
        return f'{pname} 宣告攻擊！'
    if kind == 'DAMAGE':
        who = f'「{target_name}」' if target_name else f'{pname} 的寶可夢'
        return f'{who}受到 {out.get("amount", 0)} 點傷害'
    if kind == 'CONFUSION_DAMAGE':
        who = f'「{target_name}」' if target_name else f'{pname} 的戰鬥寶可夢'
        return f'{who}因混亂受到 {out.get("amount", 0)} 點傷害'
    if kind == 'CHECKUP_DAMAGE':
        who = f'「{target_name}」' if target_name else f'{pname} 的寶可夢'
        return f'{who}因{cond}受到 {out.get("amount", 0)} 點傷害'
    if kind == 'CONDITION':
        who = f'「{target_name}」' if target_name else f'{pname} 的戰鬥寶可夢'
        return f'{who}陷入【{cond}】狀態'
    if kind == 'COUNTERS_MOVED':
        return f'{pname} 改放了 {out.get("count", 0)} 個傷害指示物'
    if kind == 'COUNTERS_PLACED':
        who = f'「{target_name}」' if target_name else f'{pname} 的寶可夢'
        return f'在{who}身上放置了 {out.get("count", 0)} 個傷害指示物'
    if kind == 'LOCK':
        lkind = _LOCK_ZH.get(str(out.get('lock', '')), str(out.get('lock', '')))
        return f'{pname} 下回合無法從手牌使出{lkind}'
    if kind == 'KNOCK_OUT':
        who = f'「{card_name}」' if card_name else f'{pname} 的寶可夢'
        prizes = out.get('prizes', 0)
        return f'{who}氣絕！對手取得 {prizes} 張獎賞卡' if prizes else f'{who}氣絕！'
    if kind == 'PRIZE':
        return f'{pname} 獲得了 {out.get("count", out.get("prizes", 1))} 張獎賞卡'
    if kind == 'RETREAT':
        return f'{pname} 的「{card_name}」撤退' if card_name else f'{pname} 進行撤退'
    if kind == 'PROMOTE':
        return f'{pname} 派出「{card_name}」進入戰鬥區' if card_name else f'{pname} 派出新的戰鬥寶可夢'
    if kind == 'RETURN_DOLL':
        return f'{pname} 收回「{card_name}」' if card_name else f'{pname} 收回人偶'
    if kind == 'RETURN_SELF':
        return f'{pname} 將「{card_name}」與附加卡放回手牌' if card_name else f'{pname} 將寶可夢放回手牌'
    if kind == 'HEAL':
        who = f'「{target_name}」' if target_name else f'{pname} 的寶可夢'
        return f'{who}恢復了 {out.get("amount", 0)} 點 HP'
    if kind == 'PASS_TURN':
        return f'{pname} 結束回合'
    if kind == 'COIN_FLIP':
        return f'擲硬幣：{"正面" if out.get("heads") else "反面"}'
    if kind == 'GAME_OVER':
        winner = out.get('winner')
        reason = _REASON_ZH.get(out.get('reason', ''), out.get('reason', ''))
        return f'對局結束！{winner + " 獲勝" if winner else "雙方平手"}（{reason}）'
    return f'{pname} 完成操作'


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
    elif zone == 'opp_hand':
        cards = {c.instance_id: c for c in state.opponent(viewer).hand}
        for option in result['options']:
            if option['id'] in cards:
                option['card'] = card_view(cards[option['id']], catalog)
    elif zone in ('attached_energy', 'opp_attached_energy', 'tools'):
        if zone == 'opp_attached_energy':
            pool = [c for m in state.opponent(viewer).board for c in m.attached_energy]
        elif zone == 'attached_energy':
            pool = [c for m in state.players[viewer].board for c in m.attached_energy]
        else:
            pool = [c for pl in state.players.values() for m in pl.board for c in m.attached_tools]
        cards = {c.instance_id: c for c in pool}
        for option in result['options']:
            if option['id'] in cards:
                option['card'] = card_view(cards[option['id']], catalog)
    return result


def _once_family_used(state: MatchState, catalog: CardCatalog) -> dict[str, bool]:
    used: dict[str, bool] = {}
    for k, v in state.turn_flags.items():
        if k.startswith('family:') and v:
            used[k.removeprefix('family:')] = True
    allowed_once = set(_ALLOWED_ONCE_FLAGS)
    for p in state.players.values():
        for mon in p.board:
            for ab in catalog.rules(mon.top.logical_card_key).abilities:
                if isinstance(ab, dict) and isinstance(ab.get('once'), str) and ab['once']:
                    allowed_once.add(ab['once'])
    for key in allowed_once:
        if key not in _INTERNAL_TURN_FLAGS and not key.startswith('lock:') and state.turn_flags.get(key) is True:
            used[key] = True
    return used


def project_view(state: MatchState, catalog: CardCatalog, viewer_player_id: str | None = None) -> Json:
    """Return a detached JSON-ready view. Missing/unknown identity means spectator."""
    live_board_ids = {m.instance_id for p in state.players.values() for m in p.board}
    projected_events = [_event_view(e, state, catalog, live_board_ids) for e in state.event_log]
    lock_target = viewer_player_id if viewer_player_id in state.players else state.active_player
    return {'match_id': state.match_id, 'version': len(state.command_log), 'turn_number': state.turn_number,
            'active_player': state.active_player, 'first_player': state.first_player, 'phase': state.phase,
            'players': {key: _player(state, p, catalog, key == viewer_player_id) for key, p in state.players.items()},
            'stadium': card_view(state.stadium, catalog) if state.stadium else None,
            'locks': active_locks(state, catalog, lock_target),
            'once_family_used': _once_family_used(state, catalog),
            'pending_prompt': prompt_view(state, catalog, viewer_player_id),
            'event_log': projected_events,
            'recent_events': projected_events[-24:],
            'winner': state.winner, 'win_reason': state.win_reason}
