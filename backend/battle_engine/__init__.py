"""Pure Python PTCG battle engine. Typical server usage::

    catalog = CardCatalog.from_contract_dir(path)
    decks = build_demo_decks(catalog)  # registers missing definitions in memory
    engine = BattleEngine(catalog)
    state = engine.create_match(*decks, seed=42, match_id='table-1')
    view = engine.project_view(state, 'P1')  # None for spectators
    state = engine.apply_command(state, 'P1', {
        'type': 'RESPOND_PROMPT', 'prompt_id': view['pending_prompt']['prompt_id'],
        'selection': [view['pending_prompt']['options'][0]['id']],
    })

Normal legal_actions are executable commands. RESPOND_PROMPT is a descriptor:
send only type, prompt_id and selection. Authenticate the player separately and
serialize writes per match. Never expose serialize_state or ReplayLog to clients.
"""
from .bot import choose_bot_command
from .catalog import CardCatalog, normalize_energy_type, resolve_image_urls
from .combat import estimate_attack_damage
from .deck_adapter import (DEMO_DECK_NAMES, DeckValidationError, adapt_deck_builder_payload,
                           build_demo_decks, validate_deck)
from .energy import (EnergyUnit, can_pay_energy_cost, can_pay_retreat_cost, compute_energy_damage_modifier,
                     extract_energy_units, solve_energy_payment, validate_energy_discard_selection)
from .engine import BattleEngine
from .facts import AttackFacts, CardRuleFacts
from .models import CardInstance, Command, DeckEntry, MatchState, Phase, PlayerState, PokemonInPlay, RuleError
from .prompts import Prompt, PromptType
from .replay import ReplayLog, deserialize_state, replay_match, serialize_state, state_hash
from .state import project_view

__all__ = [
    'BattleEngine', 'Command', 'RuleError', 'CardCatalog', 'CardRuleFacts', 'AttackFacts', 'normalize_energy_type',
    'resolve_image_urls', 'estimate_attack_damage',
    'DeckEntry', 'DeckValidationError', 'validate_deck', 'adapt_deck_builder_payload', 'build_demo_decks',
    'DEMO_DECK_NAMES', 'CardInstance', 'PokemonInPlay', 'PlayerState', 'MatchState', 'Phase', 'Prompt',
    'PromptType', 'project_view', 'choose_bot_command', 'EnergyUnit', 'extract_energy_units',
    'solve_energy_payment', 'can_pay_energy_cost', 'compute_energy_damage_modifier', 'can_pay_retreat_cost',
    'validate_energy_discard_selection', 'ReplayLog', 'replay_match', 'state_hash', 'serialize_state',
    'deserialize_state',
]
