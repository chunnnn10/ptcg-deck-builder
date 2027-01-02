"""Per-question boundaries for the Studio assistant. No editor or settings writes."""
from contextlib import closing
from contextvars import ContextVar
import time
from urllib.parse import unquote, urlsplit

from . import job_store

# This context exists only during an explicit assistant turn, not indexing or admin tasks.
turn = ContextVar('studio_coach_turn', default=None)


def http_request():
    # The synchronous route and the SSE wrapper both invoke the plain service API.
    # Offline evaluators also call those functions without a Flask request.
    from flask import has_request_context
    return has_request_context()


def destination(config):
    return dict(provider=config.get('provider') or '', model=config.get('model') or '',
                host=urlsplit(config.get('base_url') or '').hostname or '')


def approved(consent, config):
    return (isinstance(consent, dict) and consent.get('consent') is True
            and all(consent.get(k) == v for k, v in destination(config).items()))


def _short(value, size=160):
    if not isinstance(value, str) or not value.strip() or len(value) > size:
        raise ValueError('invalid_text')
    return value.strip()


def _card(row):
    return {'printingId': _short(row['printingId']), 'name': _short(row.get('name') or row['printingId'])}


def _deck(raw):
    if not isinstance(raw, dict) or raw.get('schemaVersion') != 2 or raw.get('format') not in ('standard', 'expanded', 'free'):
        raise ValueError('invalid_deck')
    lines, pending = raw['lines'], raw['unresolved']
    if not isinstance(lines, list) or not isinstance(pending, list) or len(lines) + len(pending) > 80:
        raise ValueError('invalid_rows')
    quantities = [r['qty'] for r in lines + pending]
    if not all(type(q) is int and q > 0 for q in quantities) or sum(quantities) > 10000:
        raise ValueError('invalid_quantity')
    return {'schemaVersion': 2, 'format': raw['format'],
            'lines': [{**_card(r), 'qty': r['qty']} for r in lines],
            'unresolved': [{'name': f'未配對 {i+1}', 'qty': r['qty']} for i, r in enumerate(pending)]}


def question(messages, context, config):
    """Reproject rather than forwarding arbitrary context, job IDs or prior messages."""
    if http_request():
        # Bind consent to the account visible in the editor, even if another
        # window changes the login cookie before this POST reaches the server.
        from flask import request
        from flask_login import current_user
        expected = unquote(request.headers.get('X-Workspace-Account', ''))
        if not expected or expected != str(current_user.id):
            raise ValueError('stale_account')
    if not approved(context.get('coach'), config):
        raise ValueError('consent_required')
    if len(messages) != 1 or messages[0]['role'] != 'user':
        raise ValueError('invalid_question')
    text = _short(messages[0]['content'], 20000)
    tabs, cards = context.get('referenced_tabs', []), context.get('referenced_cards', [])
    if not isinstance(tabs, list) or len(tabs) > 1 or not isinstance(cards, list) or len(cards) > 6:
        raise ValueError('invalid_references')
    clean = {
        'language': 'jp' if context.get('language') == 'jp' else 'tw',
        'deep_think': context.get('deep_think') is True, 'max_agent_steps': 6,
        'referenced_tabs': [{'title': '參考副', 'deck': _deck(t['deck'])} for t in tabs],
        'referenced_cards': [_card(r) for r in cards],
        'coach': {**destination(config), 'consent': True},
    }
    if 'deck' in context:
        clean['deck'] = _deck(context['deck'])
    return [{'role': 'user', 'content': text}], clean


def cancel(owner, job_id):
    if not owner or not isinstance(job_id, str) or not job_id or len(job_id) > 64:
        return False
    return job_store._update(job_id, """
        UPDATE ai_assistant_jobs SET status='cancelled', result=NULL, message='', error='', updated_at=CURRENT_TIMESTAMP
        WHERE id=%s AND user_id=%s AND kind='coach' AND status IN ('pending','running','cancelled')
    """, (job_id, str(owner)))


def start(context):
    return turn.set((context['coach'], context.get('job_id'), context.get('user_id'), time.monotonic() + 180))


def check(config=None):
    state = turn.get()
    if not state:
        return
    consent, job_id, owner, deadline = state
    if time.monotonic() >= deadline or (config is not None and not approved(consent, config)):
        raise RuntimeError('expired')
    if job_id:
        job = job_store.get_job(job_id, owner)
        if not job or job['status'] != 'running':
            raise RuntimeError('cancelled')


def check_access():
    """Recheck the job and the live access flag, not the login snapshot at enqueue time."""
    check()
    state = turn.get()
    if not state:
        return
    owner = state[2]
    if not owner and http_request():  # synchronous /api/ai/chat
        from flask_login import current_user
        owner = current_user.id
    if owner:
        conn = job_store._connect()
        if not conn:
            raise RuntimeError('access_unavailable')
        with closing(conn), conn.cursor() as cur:
            cur.execute("SELECT 1 FROM users WHERE id=%s AND (role='admin' OR ai_enabled=1)", (str(owner),))
            if not cur.fetchone():
                raise RuntimeError('access_revoked')


def tool_schemas(schemas, deck):
    """Only the server supplies a deck. Do not ask the model to repeat it."""
    tools = []
    for schema in schemas:
        fn = schema['function']
        name = fn['name']
        if name == 'semantic_search_cards':
            # Only a local keyword search is approved. Preserve a language
            # preference, but never let the agent override the format evidence.
            params = fn['parameters']
            props = {**params['properties'], 'filters': {'type': 'object', 'properties': {
                'language': {'type': 'string', 'enum': ['tw', 'jp']}}}}
            tools.append({**schema, 'function': {**fn, 'description': 'Find local cards by keyword.',
                                                  'parameters': {**params, 'properties': props}}})
            continue
        if name not in ('analyze_current_deck', 'propose_deck_patch'):
            if name in ('get_card_detail', 'search_meta_decks', 'search_card_roles',
                        'search_japanese_decks_by_card', 'get_meta_deck_cards', 'summarize_meta_archetype',
                        'list_skills', 'get_skill', 'list_format_snapshot', 'get_format_brief', 'get_matchup_sheet'):
                tools.append(schema)
            continue
        if not deck or not deck.get('lines') or deck.get('unresolved'):
            continue
        desc = ('Count the selected deck, without attesting to legality.' if name == 'analyze_current_deck'
                else 'Parse the requested change to the selected deck. This is a draft, not a legality check.')
        params = fn['parameters']
        props = {k: v for k, v in params['properties'].items() if k not in ('deck', 'retrieved_context')}
        parameters = {**params, 'properties': props, 'required': [k for k in params['required'] if k in props]}
        tools.append({**schema, 'function': {**fn, 'description': desc, 'parameters': parameters}})
    return tools


def validate_call(tools, name, args):
    schema = next((s['function']['parameters'] for s in tools if s['function']['name'] == name), None)
    if not schema or not isinstance(args, dict) or not set(schema.get('required', ())) <= args.keys():
        raise ValueError('invalid_tool')
    for key, value in args.items():
        spec = schema['properties'].get(key)
        if not spec or ('enum' in spec and value not in spec['enum']):
            raise ValueError('invalid_argument')
        if spec.get('type') == 'integer':
            if type(value) is not int or not spec.get('minimum', 1) <= value <= spec.get('maximum', 365):
                raise ValueError('invalid_number')
        if spec.get('type') == 'string':
            _short(value, 3000 if key == 'intent' else 300)
        if spec.get('type') == 'object':
            if not isinstance(value, dict):
                raise ValueError('invalid_object')
            if key == 'filters' and (value.keys() - {'language'} or value.get('language', 'tw') not in ('tw', 'jp')):
                raise ValueError('invalid_filter')
            if key == 'params':
                keys = {'source', 'old_hand', 'reshuffle', 'target', 'count', 'max_count', 'destination',
                        'from', 'to', 'target_type', 'type', 'condition'}
                if value.keys() - keys or any(type(v) not in (bool, str, int) or len(str(v)) > 120 for v in value.values()):
                    raise ValueError('invalid_params')


def tool_evidence(value):
    """Keep tournament/card facts, not player identities, images or diagnostics."""
    if isinstance(value, dict):
        skip = {'player', 'player_name', 'player_id', 'username', 'user_id', 'email', 'url',
                'image', 'image_file', 'error', 'detail', 'debug', 'author', 'updated_by'}
        return {k: tool_evidence(v) for k, v in value.items() if k not in skip and not str(k).endswith('_url')}
    if isinstance(value, (list, tuple)):
        return [tool_evidence(v) for v in value]
    return value
