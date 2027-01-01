"""Stateless command reducer. Callers store the returned MatchState, not a client patch."""
from __future__ import annotations

from collections.abc import Iterable
from copy import deepcopy

from .catalog import CardCatalog, normalize_energy_type, normalized
from .combat import (LOCK_KIND, LOCK_PASSIVE, active_locks, afflicted, attack, can_attack, checkup,
                     has_condition_immunity, knock_out, locked, resolve_combat, retreat_cost)
from .deck_adapter import validate_deck
from .effects import (can_evolve, discard_stadium, effective_max_bench, evolve, ids, matches,
                      queue_trigger, ready, sync_bench_limits, take)
from .energy import can_pay_retreat_cost, energy_kind, is_team_rocket_pokemon
from .facts import rule
from .hp_rules import max_hp
from .models import (CardInstance, Command, DeckEntry, Json, MatchState, Phase, PlayerState,
                     PokemonInPlay, RuleError)
from .prompts import PromptType as Q, ask, respond
from .state import project_view, prompt_view


class BattleEngine:
    def __init__(self, catalog: CardCatalog) -> None:
        self.catalog = catalog

    def create_match(self, deck1: Iterable[DeckEntry], deck2: Iterable[DeckEntry], *, seed: int = 1,
                     match_id: str = 'match', player_ids: tuple[str, str] = ('P1', 'P2'),
                     player_names: tuple[str, str] = ('玩家一', '玩家二'),
                     first_player: str | None = None) -> MatchState:
        if (len(player_ids) != 2 or not all(isinstance(s, str) and s for s in player_ids)
                or len(set(player_ids)) != 2 or len(player_names) != 2
                or not all(isinstance(name, str) for name in player_names)
                or type(seed) is not int or not isinstance(match_id, str)):
            raise ValueError('Invalid players, match ID or seed')
        first = player_ids[0] if first_player is None else first_player
        if first not in player_ids:
            raise ValueError('Unknown first player')
        players = {pid: PlayerState(pid, name) for pid, name in zip(player_ids, player_names)}
        state = MatchState(match_id, seed, seed & 0xffffffff, 0, first, first, Phase.SETUP_ACTIVE, players)
        state.initial_decks = {pid: validate_deck(deck, self.catalog) for pid, deck in zip(player_ids, (deck1, deck2))}
        order = [first, state.opponent(first).player_id]
        # Randomize identities independently of both list order and the actual shuffle.
        refs = [f'c{i:03}' for i in range(120)]
        state.shuffle(refs)
        for pid in order:
            p = players[pid]
            p.deck = [CardInstance(refs.pop(), entry.logical_card_key, entry.printing_id, pid)
                      for entry in state.initial_decks[pid] for _ in range(entry.count)]
            while True:
                state.shuffle(p.deck)
                p.draw(7)
                if any(matches(c, 'basic', self.catalog) for c in p.hand):
                    break
                p.mulligan_count += 1
                p.deck.extend(p.hand)
                p.hand.clear()
        for op in ('INITIAL_ACTIVE', 'INITIAL_BENCH', 'MULLIGAN_BONUS'):
            state.effect_queue.extend(rule(op, player_id=pid) for pid in order)
        state.effect_queue.append(rule('DEAL_PRIZES'))
        self._advance(state)
        return state

    def _setup(self, state: MatchState, step: Json) -> None:
        pid, op = step['player_id'], step['op']
        p = state.players[pid]
        selected = step.get('selection')
        if op == 'INITIAL_ACTIVE':
            if selected is None:
                ask(state, Q.CHOOSE_INITIAL_ACTIVE, pid, '選擇戰鬥寶可夢',
                    ids(c for c in p.hand if matches(c, 'basic', self.catalog)), step, zone='hand', filter='basic')
            else:
                p.active = PokemonInPlay(selected[0], [take(p.hand, selected[0])])
        elif op == 'INITIAL_BENCH':
            state.phase = Phase.SETUP_BENCH
            if selected is None:
                ask(state, Q.CHOOSE_INITIAL_BENCH, pid, '選擇備戰寶可夢',
                    ids(c for c in p.hand if matches(c, 'basic', self.catalog)), step, 0, p.max_bench_size,
                    zone='hand', filter='basic')
            else:
                for ref in selected:
                    p.play_basic(take(p.hand, ref), 0)
        elif op == 'MULLIGAN_BONUS':
            extra = min(len(p.deck) - 6, state.opponent(pid).mulligan_count - p.mulligan_count)
            if extra > 0 and selected is None:
                state.phase = Phase.SETUP_MULLIGAN_DRAW
                ask(state, Q.CHOOSE_MULLIGAN_DRAW, pid, '選擇額外抽牌張數',
                    [{'id': str(n), 'label': f'{n}張'} for n in range(extra + 1)], step, bonus=extra)
            elif selected:
                p.draw(int(selected[0]))

    @staticmethod
    def _start(state: MatchState) -> None:
        p = state.current
        state.phase = Phase.MAIN
        state.turn_number += 1
        # Preserve unexpired cross-turn keys (locks, KO tracking, next-turn DR/EX immunity).
        kept: Json = {}
        for k, v in state.turn_flags.items():
            if k.startswith('lock:') and isinstance(v, dict) and int(v.get('expiry', 0)) >= state.turn_number:
                kept[k] = v
            elif k == 'ko_by_turn' and isinstance(v, dict):
                recent = {pid: t for pid, t in v.items() if int(t) >= state.turn_number - 1}
                if recent:
                    kept[k] = recent
            elif k in ('next_turn_dr', 'prevent_ex_damage') and isinstance(v, list):
                live = [e for e in v if isinstance(e, dict) and int(e.get('expiry', 0)) >= state.turn_number]
                if live:
                    kept[k] = live
        state.turn_flags = kept
        p.energy_attached_this_turn = p.supporter_played_this_turn = False
        p.retreated_this_turn = p.stadium_played_this_turn = False
        for m in p.board:
            m.ability_used_this_turn = False
            if m.effect_markers.get('attack_lock', {}).get('turn', 0) < state.turn_number:
                m.effect_markers.pop('attack_lock', None)
        if not p.deck:
            state.finish(state.opponent(p.player_id).player_id, 'DECK_OUT')
        else:
            p.draw(1)
            state.event('START_TURN', player_id=p.player_id, count=1)

    def _advance(self, state: MatchState) -> None:
        while state.effect_queue and not state.pending_prompt and state.phase != Phase.GAME_OVER:
            step = state.effect_queue.pop(0)
            op = step['op']
            if op in ('INITIAL_ACTIVE', 'INITIAL_BENCH', 'MULLIGAN_BONUS'):
                self._setup(state, step)
            elif op == 'DEAL_PRIZES':
                for p in state.players.values():
                    p.prizes = p.deck[:6]
                    del p.deck[:6]
                self._start(state)
            elif op == 'NEXT_TURN':
                state.active_player = state.opponent(state.active_player).player_id
                self._start(state)
            elif op == 'KNOCK_OUT':
                knock_out(state, self.catalog)
            elif op == 'END_TURN':
                checkup(state, self.catalog)
            else:
                resolve_combat(state, self.catalog, step)

    def _trainer_actions(self, state: MatchState, card: CardInstance) -> Iterable[Json]:
        p, key = state.current, card.logical_card_key
        rules = self.catalog.rules(key)
        trainer_type = rules.trainer_type
        lock_kind = LOCK_KIND.get(trainer_type)
        if lock_kind and locked(state, self.catalog, p.player_id, lock_kind):
            return
        base = {'type': 'PLAY_TRAINER', 'card_id': card.instance_id}
        if trainer_type == 'Pokémon Tool':
            for m in p.board:
                if not m.attached_tools:
                    yield {**base, 'target_id': m.instance_id}
        elif trainer_type == 'Stadium':
            if not p.stadium_played_this_turn and (not state.stadium or normalized(self.catalog.name(key)) !=
                                                  normalized(self.catalog.name(state.stadium.logical_card_key))):
                yield base
        elif trainer_type == 'Supporter' and (
                p.supporter_played_this_turn
                or (state.turn_number == 1 and p.player_id == state.first_player
                    and not rules.trainer.get('first_turn_allowed'))):
            return
        elif ready(state, self.catalog, rules.trainer, from_hand=True):
            yield base

    def get_legal_actions(self, state: MatchState, player_id: str) -> list[Json]:
        """Concrete commands, or a single prompt descriptor to answer with selection: list[str]."""
        if state.phase == Phase.GAME_OVER or player_id not in state.players:
            return []
        if state.pending_prompt:
            if state.pending_prompt.player_id != player_id:
                return []
            return [{'type': 'RESPOND_PROMPT', **prompt_view(state, self.catalog, player_id)}]
        if player_id != state.active_player or state.phase != Phase.MAIN:
            return []
        p = state.current
        bench_cap = effective_max_bench(state, self.catalog, p)
        actions = []
        for card in p.hand:
            data = self.catalog.get_core(card.logical_card_key)
            ref = card.instance_id
            if data['supertype'] == 'pokemon':
                if data['stage'] == 'Basic' and len(p.bench) < bench_cap:
                    actions.append({'type': 'PLAY_BASIC', 'card_id': ref})
                elif data['stage'] != 'Basic':
                    for m in p.board:
                        if can_evolve(state, self.catalog, m, card):
                            actions.append({'type': 'EVOLVE', 'card_id': ref, 'target_id': m.instance_id})
            elif data['supertype'] == 'energy' and not p.energy_attached_this_turn:
                actions.extend({'type': 'ATTACH_ENERGY', 'card_id': ref, 'target_id': m.instance_id} for m in p.board)
            elif data['supertype'] == 'trainer':
                actions.extend(self._trainer_actions(state, card))
        for m in p.board:
            for index, ability in enumerate(self.catalog.rules(m.top.logical_card_key).abilities):
                if m.ability_used_this_turn and not ability.get('unlimited'):
                    continue
                if (not ability.get('trigger') and (not ability.get('active_only') or m is p.active)
                        and ready(state, self.catalog, ability, mon=m)):
                    actions.append({'type': 'USE_ABILITY', 'pokemon_id': m.instance_id, 'ability_index': index})
        if state.stadium and not state.turn_flags.get('stadium_used'):
            if ready(state, self.catalog, self.catalog.rules(state.stadium.logical_card_key).trainer):
                actions.append({'type': 'USE_STADIUM'})
        if p.active:
            rcost = retreat_cost(p, self.catalog, state)
            if (not p.retreated_this_turn and p.bench
                    and p.active.effect_markers.get('retreat_lock') != state.turn_number
                    and self.catalog.rules(p.active.top.logical_card_key).trainer.get('op') != 'PLAY_DOLL'
                    and not afflicted(p.active, 'asleep', 'paralyzed')
                    and can_pay_retreat_cost(p.active, rcost, self.catalog, state)):
                actions.append({'type': 'RETREAT'})
            if self.catalog.rules(p.active.top.logical_card_key).trainer.get('op') == 'PLAY_DOLL' and p.bench:
                actions.append({'type': 'RETURN_DOLL'})
            for index, a in enumerate(self.catalog.rules(p.active.top.logical_card_key).attacks):
                if can_attack(state, self.catalog, index, a):
                    actions.append({'type': 'DECLARE_ATTACK', 'attack_index': index})
        return actions + [{'type': 'PASS_TURN'}, {'type': 'CONCEDE'}]

    def project_view(self, state: MatchState, viewer_player_id: str | None = None) -> Json:
        view = project_view(state, self.catalog, viewer_player_id)
        view['legal_actions'] = self.get_legal_actions(state, viewer_player_id) if viewer_player_id else []
        return view

    def apply_command(self, state: MatchState, player_id: str, command: Command) -> MatchState:
        """Pure transition. player_id must be assigned by the authenticated server.

        Only exact server-listed actions (or a validated response) are accepted.
        Concession is also allowed out of turn, including during setup.
        """
        if (not isinstance(player_id, str) or player_id not in state.players or state.phase == Phase.GAME_OVER
                or not isinstance(command, dict) or not isinstance(command.get('type'), str)):
            raise RuleError('Invalid player, command or match phase')
        kind = command['type']
        if kind != 'RESPOND_PROMPT' and command != {'type': 'CONCEDE'}:
            if (not all(type(v) in (str, int) for v in command.values())
                    or command not in self.get_legal_actions(state, player_id)):
                raise RuleError('Illegal action')
        result = deepcopy(state)
        if kind == 'CONCEDE':
            result.finish(result.opponent(player_id).player_id, 'CONCEDE')
        elif kind == 'RESPOND_PROMPT':
            respond(result, self.catalog, player_id, command)
        else:
            self._apply_main(result, command)
        result.command_log.append({'player_id': player_id, 'command': deepcopy(command)})
        self._advance(result)
        return result

    def _apply_main(self, state: MatchState, cmd: Command) -> None:
        p, kind = state.current, cmd['type']
        if kind == 'PASS_TURN':
            state.event(kind, player_id=p.player_id)
            state.enqueue(rule('END_TURN'))
        elif kind == 'DECLARE_ATTACK':
            state.event(kind, player_id=p.player_id,
                        card_key=p.active.top.logical_card_key,
                        printing_id=p.active.top.printing_id,
                        target_id=p.active.instance_id,
                        attack_index=cmd['attack_index'])
            attack(state, self.catalog, cmd['attack_index'])
        elif kind == 'RETREAT':
            state.event(kind, player_id=p.player_id,
                        card_key=p.active.top.logical_card_key,
                        printing_id=p.active.top.printing_id,
                        target_id=p.active.instance_id)
            p.retreated_this_turn = True
            state.enqueue(rule('ENERGY_DISCARD', count=retreat_cost(p, self.catalog, state), reason='retreat'),
                          rule('PROMOTE', player_id=p.player_id))
        elif kind == 'RETURN_DOLL':
            state.event(kind, player_id=p.player_id,
                        card_key=p.active.top.logical_card_key,
                        printing_id=p.active.top.printing_id)
            p.deck.append(p.active.top)
            p.discard.extend(p.active.attached_energy + p.active.attached_tools)
            p.active = None
            state.enqueue(rule('PROMOTE', player_id=p.player_id))
        elif kind == 'USE_ABILITY':
            mon = p.pokemon(cmd['pokemon_id'])
            state.event(kind, player_id=p.player_id,
                        card_key=mon.top.logical_card_key,
                        printing_id=mon.top.printing_id,
                        target_id=mon.instance_id,
                        ability_index=cmd['ability_index'])
            step = self.catalog.rules(mon.top.logical_card_key).abilities[cmd['ability_index']]
            if not step.get('unlimited'):
                mon.ability_used_this_turn = True
            if step.get('once'):
                state.turn_flags[step['once']] = True
            if step.get('once_family'):
                state.turn_flags[f'family:{step["once_family"]}'] = True
            if step.get('power'):
                p.powers_used.append(step['power'])
            inner = {k: v for k, v in step.items() if k != 'once_family'}
            inner['_source_mon_id'] = mon.instance_id
            state.enqueue(inner)
        elif kind == 'USE_STADIUM':
            state.event(kind, player_id=p.player_id,
                        card_key=state.stadium.logical_card_key,
                        printing_id=state.stadium.printing_id)
            state.turn_flags['stadium_used'] = True
            state.enqueue(self.catalog.rules(state.stadium.logical_card_key).trainer)
        else:
            card = take(p.hand, cmd['card_id'])
            if kind == 'PLAY_BASIC':
                p.play_basic(card, state.turn_number)
                state.event(kind, player_id=p.player_id,
                            card_key=card.logical_card_key,
                            printing_id=card.printing_id,
                            target_id=card.instance_id, target_zone='bench')
                sync_bench_limits(state, self.catalog)
                queue_trigger(state, self.catalog, p.bench[-1], 'bench')
            elif kind == 'EVOLVE':
                mon = p.pokemon(cmd['target_id'])
                from_key = mon.top.logical_card_key
                evolve(state, self.catalog, mon, card)
                sync_bench_limits(state, self.catalog)
                state.event(kind, player_id=p.player_id,
                            card_key=card.logical_card_key,
                            printing_id=card.printing_id,
                            from_key=from_key,
                            target_id=mon.instance_id,
                            target_zone='active' if mon is p.active else 'bench')
            elif kind == 'ATTACH_ENERGY':
                mon = p.pokemon(cmd['target_id'])
                mon.attached_energy.append(card)
                p.energy_attached_this_turn = True
                state.event(kind, player_id=p.player_id,
                            card_key=card.logical_card_key,
                            printing_id=card.printing_id,
                            target_key=mon.top.logical_card_key,
                            target_id=mon.instance_id,
                            target_zone='active' if mon is p.active else 'bench')
                ekind = energy_kind(card, self.catalog)
                mon_types = {normalize_energy_type(t) for t in self.catalog.get_core(mon.top.logical_card_key).get('types', [])}
                if ekind == 'tr_energy' and not is_team_rocket_pokemon(mon, self.catalog):
                    p.discard.append(take(mon.attached_energy, card.instance_id))
                elif ekind == 'jet' and mon is not p.active:
                    p.promote(mon.instance_id)
                elif ekind == 'enriching':
                    drawn = min(4, len(p.deck))
                    p.draw(4)
                    if drawn:
                        state.event('DRAW', player_id=p.player_id, count=drawn)
                elif ekind == 'telepathic' and 'Psychic' in mon_types:
                    if p.deck and len(p.bench) < effective_max_bench(state, self.catalog, p):
                        state.enqueue(rule('SEARCH_DECK', filter='basic,type:Psychic', count=2,
                                           destination='bench', optional=True, reveal=True, shuffle=True))
                elif ekind == 'bubbly_water' and 'Water' in mon_types:
                    mon.special_conditions.clear()
                elif has_condition_immunity(mon, state, self.catalog):
                    mon.special_conditions.clear()
            elif kind == 'PLAY_TRAINER':
                rules = self.catalog.rules(card.logical_card_key)
                trainer_type = rules.trainer_type
                lock_kind = LOCK_KIND.get(trainer_type)
                if lock_kind and locked(state, self.catalog, p.player_id, lock_kind):
                    raise RuleError('Locked')
                if trainer_type == 'Pokémon Tool':
                    mon = p.pokemon(cmd['target_id'])
                    mon.attached_tools.append(card)
                    state.event(kind, player_id=p.player_id,
                                card_key=card.logical_card_key,
                                printing_id=card.printing_id,
                                trainer_type=trainer_type,
                                target_key=mon.top.logical_card_key,
                                target_id=mon.instance_id,
                                target_zone='active' if mon is p.active else 'bench')
                elif trainer_type == 'Stadium':
                    discard_stadium(state)
                    state.stadium = card
                    p.stadium_played_this_turn = True
                    state.turn_flags.pop('stadium_used', None)
                    state.event(kind, player_id=p.player_id,
                                card_key=card.logical_card_key,
                                printing_id=card.printing_id,
                                trainer_type=trainer_type)
                    # Clear special conditions immediately if Stadium grants CONDITION_IMMUNITY.
                    for pl in state.players.values():
                        for m in pl.board:
                            if has_condition_immunity(m, state, self.catalog):
                                m.special_conditions.clear()
                    sync_bench_limits(state, self.catalog)
                    # If a stadium (e.g. Gravity Mountain) dropped max HP below damage, trigger KO.
                    if any(m.total_damage >= max_hp(state, self.catalog, m)
                           for pl in state.players.values() for m in pl.board):
                        state.enqueue(rule('KNOCK_OUT'))
                else:
                    state.event(kind, player_id=p.player_id,
                                card_key=card.logical_card_key,
                                printing_id=card.printing_id,
                                trainer_type=trainer_type)
                    if rules.trainer.get('op') == 'PLAY_DOLL':
                        p.play_basic(card, state.turn_number)
                        return
                    p.discard.append(card)
                    if trainer_type == 'Supporter':
                        p.supporter_played_this_turn = True
                    state.enqueue(rules.trainer)
