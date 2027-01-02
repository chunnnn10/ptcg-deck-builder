"""Offline tests. No site config, account, database, provider or network needed."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch, MagicMock

from flask import Flask
import flask_login


CONFIG = {'provider': 'test', 'base_url': 'https://synthetic.invalid/private-path',
          'api_key': 'fixture', 'model': 'local-fixture', 'timeout': 45}
CONSENT = {'provider': 'test', 'model': CONFIG['model'], 'host': 'synthetic.invalid', 'consent': True}
QUESTION = [{'role': 'user', 'content': '比較牌組', 'private': 'excluded'}]
DECK = {'schemaVersion': 2, 'format': 'standard', 'title': 'excluded', 'sourceRef': {'id': 'excluded'},
        'lines': [{'printingId': 'D104', 'qty': 2, 'name': '潮汐鯨', 'image_url': 'excluded'},
                  {'printingId': 'D105', 'qty': 2}, {'printingId': 'D104', 'qty': 1}],
        'unresolved': [{'name': 'excluded', 'qty': 3}]}


def setUpModule():
    global assistant, coach, client, tools, indexer
    here = str(Path(__file__).resolve().parents[1] / 'backend')
    sys.path.insert(0, here)
    unittest.addModuleCleanup(sys.path.remove, here)
    modules = patch.dict(sys.modules, {k: MagicMock() for k in ('config', 'database', 'ai_settings')})
    modules.start()
    unittest.addModuleCleanup(modules.stop)
    from services.ai_assistant import assistant, coach, client, tools, indexer


class CoachTest(unittest.TestCase):
    def use(self, ctx):
        item = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        return item

    def setUp(self):
        app = Flask('studio-coach')
        self.use(app.test_request_context('/api/ai/chat', headers={'X-Workspace-Account': 'user-test'}))
        self.login = self.use(patch.object(flask_login, 'current_user', SimpleNamespace(id='user-test')))
        self.use(patch.object(client, 'get_ai_config', return_value=CONFIG))
        self.use(patch.object(assistant, '_normalize_marks', return_value=['I']))
        self.use(patch.object(tools, '_standard_marks', return_value=['I']))
        self.post = self.use(patch.object(client.requests, 'post'))
        self.fetch = self.use(patch.object(client.update_http, 'request'))
        self.use(patch.object(coach.job_store, '_connect', side_effect=AssertionError('no database')))
        self.addCleanup(lambda: self.assertIsNone(coach.turn.get()))

    def test_health_is_local_and_only_exposes_hostname(self):
        with patch.object(assistant, 'get_ai_config', return_value=CONFIG), patch.object(indexer, 'index_health', return_value={}):
            health = assistant.assistant_health()
        self.assertTrue(health['configured'])
        self.assertEqual(health['chat_host'], 'synthetic.invalid')
        self.assertNotIn('api_key', health)
        self.assertNotIn('private-path', str(health))
        self.post.assert_not_called()
        self.fetch.assert_not_called()

    def test_consent_and_account_required_on_all_http_paths(self):
        for bad in [None, {**CONSENT, 'consent': 1}, {**CONSENT, 'model': 'changed'},
                    {**CONSENT, 'host': 'other.invalid'}, {**CONSENT, 'provider': 'other'}, CONSENT]:
            if bad is CONSENT:
                self.login.id = 'different'
            ctx = {'coach': bad} if bad else {}
            self.assertFalse(assistant.run_assistant(QUESTION, ctx)['success'])
            self.assertFalse(assistant.start_assistant_job(QUESTION, ctx, 'user-test')['success'])
            with self.assertRaises(client.AIClientError):
                list(client.stream_chat_message([{**QUESTION[0], **ctx}]))
        self.post.assert_not_called()
        self.fetch.assert_not_called()

    def test_model_missing_or_unresponsive_never_fabricates_a_reply(self):
        with patch.object(client, 'get_ai_config', return_value={**CONFIG, 'api_key': ''}):
            self.assertEqual(assistant.run_assistant(QUESTION, {'coach': CONSENT})['error'], 'not_configured')
            with self.assertRaises(client.AIConfigError):
                list(client.stream_chat_message([{**QUESTION[0], 'coach': CONSENT}]))
        self.post.assert_not_called()
        self.fetch.assert_not_called()
        for reply in [{'content': ''}, {'content': '{"deck_actions":[{"name":"fake"}]}'}, client.AIClientError('excluded')]:
            with patch.object(assistant, 'chat_message', side_effect=[reply]), patch.object(assistant, '_deterministic_fallback') as fallback:
                result = assistant.run_assistant(QUESTION, {'coach': CONSENT})
                self.assertFalse(result['success'])
                self.assertNotIn('excluded', str(result))
                self.assertNotIn('answer', result)
                fallback.assert_not_called()

    def test_server_reprojects_and_rejects_history_bad_quantities_and_extra_tabs(self):
        ctx = {'coach': CONSENT, 'deck': DECK, 'workspace_item_id': 'excluded', 'user_id': 'excluded',
               'referenced_tabs': [{'title': 'excluded', 'deck': DECK}],
               'referenced_cards': [{'name': '潮汐鯨', 'printingId': 'D104', 'image_url': 'excluded'}]}
        question, clean = coach.question(QUESTION, ctx, CONFIG)
        self.assertNotIn('excluded', str((question, clean)))
        self.assertEqual(assistant.contract.total_cards(clean['deck']), 8)
        self.assertEqual([r['qty'] for r in clean['deck']['lines']], [2, 2, 1])
        for qty in [True, 0, -1, 1.5, 10001]:
            with self.assertRaises(ValueError):
                coach.question(QUESTION, {**ctx, 'deck': {**DECK, 'lines': [{'printingId': 'D', 'qty': qty}]}}, CONFIG)
        with self.assertRaises(ValueError):
            coach.question(QUESTION * 2, ctx, CONFIG)
        with self.assertRaises(ValueError):
            coach.question(QUESTION, {**ctx, 'referenced_tabs': ctx['referenced_tabs'] * 2}, CONFIG)

    def test_actual_agent_prompt_only_contains_consented_scope_and_no_user_identifiers(self):
        self.fetch.return_value.status_code = 200
        self.fetch.return_value.json.return_value = {'choices': [{'message': {'content': '{"answer":"請比對卡文。"}'}}]}
        ctx = {'coach': CONSENT, 'referenced_tabs': [{'deck': DECK, 'title': 'excluded'}]}
        result = assistant.run_assistant(QUESTION, ctx)
        self.assertTrue(result['success'], result)
        self.assertNotIn('tool_trace', result)
        self.assertFalse(self.fetch.call_args.kwargs['allow_redirects'])
        sent = self.fetch.call_args.kwargs['json']['messages']
        self.assertNotIn('excluded', str(sent))
        self.assertNotIn('user-test', str(sent))
        self.assertEqual(len(sent), 2)
        data = json.loads(sent[-1]['content'])
        self.assertNotIn('current_deck', data)
        self.assertEqual(data['referenced_tabs'][0]['count'], 8)
        self.assertEqual(data['referenced_tabs'][0]['cards'][0]['count'], 3)

    def test_deck_tools_cannot_substitute_model_deck_or_guess_printing(self):
        ctx = {'coach': CONSENT, 'deck': {**DECK, 'unresolved': []}}
        fake = {'deck': [{'printingId': 'X', 'count': 20}], 'retrieved_context': {'fake': True}}
        report = assistant._run_tool('analyze_current_deck', fake, ctx)
        self.assertEqual(report['total'], 5)
        self.assertNotIn('legality', report)
        self.assertIn('error', assistant._run_tool('analyze_current_deck', fake, {'coach': CONSENT}))
        with patch.object(assistant, 'propose_deck_patch', return_value={'legality': {'ok': True}}) as proposal:
            result = assistant._run_tool('propose_deck_patch', fake, ctx)
            self.assertNotIn('legality', result)
            self.assertEqual(proposal.call_args.args[1:3], (ctx['deck'], {}))
        with patch.object(assistant, 'semantic_search_cards') as search:
            assistant._normalize_final({'answer': '未核實', 'deck_actions': [{'type': 'add', 'name': '潮汐鯨', 'count': 1}]}, ctx, [])
            search.assert_not_called()

    def test_no_second_embedding_provider(self):
        token = coach.start({'coach': CONSENT})
        try:
            with patch.object(tools, '_expanded_keyword_card_search', return_value=[]), patch.object(tools, 'embed_texts') as embed:
                self.assertEqual(tools.semantic_search_cards('潮汐鯨'), [])
                self.assertEqual(tools._meta_from_embedding('潮汐鯨', [], 1), [])
                embed.assert_not_called()
        finally:
            coach.turn.reset(token)

    def test_stream_strips_envelope_handles_utf8_disconnect_and_private_error(self):
        msg = [{**QUESTION[0], 'coach': CONSENT}]
        delta = 'data: {"choices":[{"delta":{"content":"潮汐鯨"}}]}'
        resp = self.post.return_value
        resp.status_code = 200
        resp.iter_lines.return_value = [delta, 'data: [DONE]']
        self.assertEqual(list(client.stream_chat_message(msg)), ['潮汐鯨'])
        self.assertEqual(resp.encoding, 'utf-8')
        self.assertFalse(self.post.call_args.kwargs['allow_redirects'])
        sent = self.post.call_args.kwargs['json']['messages']
        self.assertEqual(sent[-1], {'role': 'user', 'content': '比較牌組'})
        self.assertNotIn('user-test', str(sent))
        for end in [[], ['data: {"error":"excluded"}'], ['data: {"choices":[{"finish_reason":"length"}]}'], ['data: broken']]:
            resp.iter_lines.return_value = [delta, *end]
            with self.assertRaises(client.AIClientError) as failure:
                list(client.stream_chat_message(msg))
            self.assertNotIn('excluded', str(failure.exception))
        self.assertEqual(resp.close.call_count, 5)

    def test_owner_bound_cancel_and_late_finish_is_guarded(self):
        with patch.object(coach.job_store, '_update', return_value=True) as write:
            answer = assistant.start_assistant_job([{'role': 'control'}], {'coach_cancel': 'job'}, 'owner')
            self.assertEqual(answer['status'], 'cancelled')
            self.assertIn('user_id=%s', write.call_args.args[1])
            self.assertEqual(write.call_args.args[2], ('job', 'owner'))
            assistant._set_job('job', status='finished', result={'answer': 'late'})
            self.assertIn("status IN ('pending','running')", write.call_args.args[1])
        ctx = {'coach': CONSENT, 'job_id': 'job', 'user_id': 'owner'}
        with patch.object(coach.job_store, 'get_job', return_value={'status': 'cancelled'}) as get:
            self.assertFalse(assistant._coach_answer(QUESTION, ctx)['success'])
            get.assert_called_with('job', 'owner')
        self.fetch.assert_not_called()

    def test_no_unowned_or_untracked_background_job(self):
        with patch.object(coach.job_store, 'create_job', return_value='') as create, patch.object(assistant.threading, 'Thread') as thread:
            self.assertFalse(assistant.start_assistant_job(QUESTION, {'coach': CONSENT})['success'])
            result = assistant.start_assistant_job(QUESTION, {'coach': CONSENT, 'user_id': 'other'}, 'user-test')
            self.assertEqual(result['error'], 'job_unavailable')
            self.assertEqual(create.call_args.args[0], 'user-test')
            self.assertNotIn('比較牌組', create.call_args.args[1])
            thread.assert_not_called()

    def test_schema_and_execution_forbid_deck_substitution_and_out_of_range_calls(self):
        tools_without_deck = coach.tool_schemas(assistant.TOOL_SCHEMAS, None)
        for name in ['propose_deck_patch', 'analyze_current_deck']:
            with self.assertRaises(ValueError):
                coach.validate_call(tools_without_deck, name, {})
        approved = coach.tool_schemas(assistant.TOOL_SCHEMAS, {**DECK, 'unresolved': []})
        coach.validate_call(approved, 'analyze_current_deck', {})
        for name, args in [('propose_deck_patch', {'intent': '改牌', 'deck': []}),
                           ('analyze_current_deck', {'deck': []}), ('other', {}),
                           ('semantic_search_cards', {'query': '卡', 'limit': True}),
                           ('semantic_search_cards', {'query': '卡', 'limit': 2000})]:
            with self.assertRaises(ValueError):
                coach.validate_call(approved, name, args)

    def test_cancel_during_provider_blocks_next_tool_and_completion(self):
        ctx = {'coach': CONSENT, 'job_id': 'job', 'user_id': 'owner'}
        job = {'status': 'running'}
        def complete(*args, **kwargs):
            job['status'] = 'cancelled'
            return {'tool_calls': [{'function': {'name': 'list_skills', 'arguments': '{}'}}]}
        with patch.object(coach.job_store, 'get_job', return_value=job), patch.object(assistant, '_append_job_step'), \
                patch.object(assistant, 'chat_message', side_effect=complete) as model, patch.object(assistant, '_run_tool') as tool:
            self.assertFalse(assistant._coach_answer(QUESTION, ctx)['success'])
            self.assertEqual(model.call_count, 1)
            tool.assert_not_called()

    def test_tool_scope_and_results_exclude_player_and_image_data(self):
        schemas = coach.tool_schemas(assistant.TOOL_SCHEMAS, None)
        coach.validate_call(schemas, 'semantic_search_cards', {'query': '潮汐鯨', 'filters': {'language': 'tw'}})
        with self.assertRaises(ValueError):
            coach.validate_call(schemas, 'semantic_search_cards', {'query': '查卡', 'filters': {'standard_marks': ['A']}})
        with self.assertRaises(ValueError):
            coach.validate_call(schemas, 'search_card_roles', {'params': {'unexpected': 'x'}})
        meta = [{'deck_id': 'test', 'player_name': 'excluded', 'placement': 2, 'deck_url': 'excluded',
                 'tournament_title': '地區賽', 'date': '2020-08-15', 'cards': [{'name': '潮汐鯨', 'image_url': 'excluded'}]}]
        messages = [{'tool_calls': [{'id': 't', 'function': {'name': 'search_meta_decks', 'arguments': '{"archetype_or_query":"潮汐鯨"}'}}]},
                    {'content': '{"answer":"請參考例子。"}'}]
        with patch.object(assistant, 'chat_message', side_effect=messages) as model, patch.object(assistant, '_run_tool', return_value=meta):
            assistant.run_assistant(QUESTION, {'coach': CONSENT})
            next_request = model.call_args.args[0][-1]['content']
            self.assertIn('地區賽', next_request)
            self.assertNotIn('excluded', next_request)

    def test_worker_launch_failure_marks_job_terminal(self):
        with patch.object(coach.job_store, 'create_job', return_value='job'), patch.object(coach.job_store, '_update') as write, \
                patch.object(assistant.threading, 'Thread') as thread:
            thread.return_value.start.side_effect = RuntimeError('excluded')
            result = assistant.start_assistant_job(QUESTION, {'coach': CONSENT}, 'user-test')
            self.assertFalse(result['success'])
            self.assertIn('failed', write.call_args.args[2])
            self.assertNotIn('excluded', str(result))
        self.fetch.assert_not_called()

    def test_incomplete_anthropic_turn_does_not_become_an_action(self):
        cfg = {**CONFIG, 'provider': 'anthropic'}
        with patch.object(client, 'get_ai_config', return_value=cfg):
            self.fetch.return_value.status_code = 200
            self.fetch.return_value.json.return_value = {'stop_reason': 'max_tokens',
                'content': [{'type': 'text', 'text': '{"answer":"不完整","deck_actions":[{}]}'}]}
            result = assistant.run_assistant(QUESTION, {'coach': {**CONSENT, 'provider': 'anthropic'}})
            self.assertFalse(result['success'])
            self.assertNotIn('deck_actions', result)

    def _local_api(self):
        self.use(patch.dict(sys.modules, {'security': MagicMock(), 'models': MagicMock()}))
        self.use(patch.object(client.requests.Session, 'request', side_effect=AssertionError('unexpected network')))
        import routes
        self.login.is_authenticated = True
        self.login.ai_enabled = True
        self.login.is_admin = False
        self.use(patch.object(routes, 'current_user', self.login))
        app = Flask('studio-coach-api')
        app.register_blueprint(routes.main_bp)
        return app.test_client(), routes

    def test_real_http_routes_check_access_and_read_consent_before_streaming(self):
        api, _ = self._local_api()
        stream = '/api/ai/chat/stream'
        body = {'messages': [{**QUESTION[0], 'coach': CONSENT}]}
        headers = {'X-Workspace-Account': 'user-test'}
        self.login.is_authenticated = False
        self.assertEqual(api.post(stream, json=body, headers=headers).status_code, 401)
        self.login.is_authenticated = True
        self.login.ai_enabled = False
        self.assertEqual(api.post(stream, json=body, headers=headers).status_code, 403)
        self.login.ai_enabled = True
        for bad in ({'messages': QUESTION}, body):
            response = api.post(stream, json=bad, headers=headers if bad is not body else {})
            self.assertIn('event: error', response.text)
            self.assertNotIn('event: done', response.text)
        self.post.assert_not_called()
        self.post.return_value.status_code = 200
        self.post.return_value.iter_lines.return_value = ['data: {"choices":[{"delta":{"content":"合成回覆"}}]}', 'data: [DONE]']
        result = api.post(stream, json=body, headers=headers)
        self.assertEqual(result.mimetype, 'text/event-stream')
        self.assertIn('event: delta', result.text)
        self.assertIn('合成回覆', result.text)
        self.assertIn('event: done', result.text)
        self.assertEqual(self.post.call_count, 1)
        jobs = '/api/ai/chat/jobs'
        payload = {'messages': QUESTION, 'context': {'coach': CONSENT, 'deck': DECK, 'user_id': 'excluded'}}
        with patch.object(assistant, '_start_job', return_value={'success': True, 'job_id': 'job'}) as launch:
            self.assertFalse(api.post(jobs, json=payload).json['success'])
            launch.assert_not_called()
            self.assertEqual(api.post(jobs, headers=headers, json=payload).json['job_id'], 'job')
            self.assertEqual(launch.call_args.kwargs['user_id'], 'user-test')
            self.assertNotIn('excluded', str(launch.call_args))
        with patch.object(coach.job_store, '_update', return_value=True) as write:
            result = api.post(jobs, json={'messages': [{'role': 'control', 'content': 'cancel'}], 'context': {'coach_cancel': 'job'}})
            self.assertEqual(result.json['status'], 'cancelled')
            self.assertEqual(write.call_args.args[2], ('job', 'user-test'))

    def test_actual_guest_validator_with_redacted_pending_row(self):
        api, routes = self._local_api()
        self.login.is_authenticated = False
        self.use(patch.object(routes.security, 'check_anon_quota', return_value=False))
        self.use(patch.object(routes.database, 'get_db_connection', return_value=MagicMock()))
        deck = {'schemaVersion': 2, 'format': 'standard', 'lines': [
            {'printingId': 'a', 'qty': 1}, {'printingId': 'b', 'qty': 57}],
            'unresolved': [{'name': '未配對 1', 'qty': 2}]}
        rows = [{'pid': 'a', 'name': '潮汐鯨', 'card_type': 'Pokémon', 'sub_type': 'Basic',
                 'regulation_marks': ['I'], 'standard_marks': ['I']},
                {'pid': 'b', 'name': '基本水能量', 'card_type': 'Energy', 'sub_type': 'Basic Energy',
                 'regulation_marks': [], 'standard_marks': ['I']}]
        with patch.object(routes._db, 'rows', return_value=rows):
            result = api.post('/api/deck/validate', json={'content': deck, 'include_faces': False})
        self.assertEqual(result.status_code, 200, result.json)
        report = result.json['validation']
        self.assertEqual(report['total_cards'], 60)
        self.assertFalse(report['ok'])
        self.assertEqual(report['violations'], [])
        self.assertEqual(report['unverified_cards'][0]['reason'], 'unresolved_card')
        self.assertEqual([(r['printingId'], r['qty']) for r in report['lines'] if r['printingId']], [('a', 1), ('b', 57)])
        self.assertTrue(report['rules_version'])
        self.post.assert_not_called()
        self.fetch.assert_not_called()

    def test_report_projects_exact_v2_actions_not_model_totals(self):
        ctx = {'coach': CONSENT, 'deck': {**DECK, 'unresolved': []}}
        raw = {'answer': '核對張數', 'deck_diff': {'current_total': 1234, 'projected_total': 0},
               'deck_actions': [{'printingId': 'D104', 'qty': 2, 'type': 'remove'},
                                {'printingId': 'D105', 'qty': 1, 'type': 'add'}]}
        diff = assistant._normalize_final(raw, ctx, [])['deck_diff']
        self.assertEqual((diff['current_total'], diff['projected_total']), (5, 4))
        self.assertEqual(diff['removals'][0]['available'], 3)
        self.assertIsNone(assistant._normalize_final(raw, {'coach': CONSENT}, [])['deck_diff'])

    def test_provider_error_or_malformed_completion_never_becomes_an_answer(self):
        self.fetch.return_value.status_code = 200
        reply = {'content': '{"answer":"半截回覆", "deck_actions":[{}]}'}
        for body in ({'error': 'excluded', 'choices': [{'message': reply}]},
                     {'choices': [{'message': {'content': {'answer': 'excluded'}}}]},
                     {'choices': [{'message': {'content': '{"answer":"excluded"'}}]}):
            with self.subTest(body=body):
                self.fetch.return_value.json.return_value = body
                result = assistant.run_assistant(QUESTION, {'coach': CONSENT})
                self.assertFalse(result['success'])
                self.assertNotIn('answer', result)
                self.assertNotIn('deck_actions', result)
                self.assertNotIn('excluded', str(result))

    def test_stream_rejects_empty_or_nontext_deltas_even_with_done(self):
        msg = [{**QUESTION[0], 'coach': CONSENT}]
        self.post.return_value.status_code = 200
        for value in ('', '   ', {'answer': 'excluded'}):
            delta = {'choices': [{'delta': {'content': value}}]}
            self.post.return_value.iter_lines.return_value = ['data: ' + json.dumps(delta), 'data: [DONE]']
            with self.subTest(delta=value), self.assertRaises(client.AIClientError):
                list(client.stream_chat_message(msg))

    def test_studio_limits_billable_steps_even_with_client_overrides(self):
        call = {'id': 'local', 'type': 'function', 'function': {'name': 'list_skills', 'arguments': '{}'}}
        self.fetch.return_value.status_code = 200
        self.fetch.return_value.json.return_value = {'choices': [{'message': {'tool_calls': [call]}}]}
        ctx = {'coach': CONSENT, 'deep_think': True, 'force_prefetch': True, 'max_agent_steps': 999}
        with patch.object(assistant, '_prefetch_context') as prefetch, patch.object(assistant, '_run_tool', return_value=[]):
            result = assistant.run_assistant(QUESTION, ctx)
        self.assertEqual(result, {'success': False, 'error': 'step_limit'})
        prefetch.assert_not_called()
        self.assertEqual(self.fetch.call_count, 6)
        for request in self.fetch.call_args_list:
            opts = request.kwargs
            self.assertEqual((opts['attempts'], opts['timeout'], opts['json']['max_tokens']), (1, 30, 1800))

    def test_studio_preserves_text_and_complete_fences_but_rejects_broken_json(self):
        self.fetch.return_value.status_code = 200
        text = '[建議] 可先核對卡文。'
        body = json.dumps({'answer': text})
        for content, valid in ((text, True), ('```json\n' + body + '\n```', True),
                               ('```JSON\n' + body, False), ('```json\n' + body, False),
                               ([{'type': 'text', 'text': 123}], False)):
            with self.subTest(content=content):
                self.fetch.return_value.json.return_value = {'choices': [{'message': {'content': content}}]}
                result = assistant.run_assistant(QUESTION, {'coach': CONSENT})
                self.assertEqual(result['success'], valid)
                self.assertEqual(result.get('answer'), text if valid else None)

    def test_studio_rejects_corrupt_utf8_in_a_completed_stream(self):
        self.post.return_value.status_code = 200
        self.post.return_value.iter_lines.return_value = [b'data: {"choices":[{"delta":{"content":"\xff"}}]}', b'data: [DONE]']
        with self.assertRaises(client.AIClientError):
            list(client.stream_chat_message([{**QUESTION[0], 'coach': CONSENT}]))
        self.post.return_value.close.assert_called_once()

    def test_bad_quantity_cannot_disappear_to_make_a_recommendation_look_complete(self):
        rows = [dict(printingId=f'p{i}', qty=1) for i in range(9)] + [dict(printingId='water', qty=51)]
        for cards, valid in ((rows, True), (rows + [dict(printingId='bad', qty=-1)], False)):
            raw = {'answer': '請核對牌表。', 'decklists': [{'name': '整副推薦', 'cards': cards}]}
            with self.subTest(valid=valid):
                with patch.object(assistant, 'chat_message', return_value={'content': json.dumps(raw)}):
                    result = assistant.run_assistant(QUESTION, {'coach': CONSENT})
                self.assertEqual(bool(result['decklists']), valid)
                self.assertTrue(result['success'])

    def test_anthropic_studio_text_required_and_provider_error_wins(self):
        cfg = {**CONFIG, 'provider': 'anthropic'}
        part = dict(type='text', text='{"answer":"合成回覆。"}')
        self.fetch.return_value.status_code = 200
        with patch.object(client, 'get_ai_config', return_value=cfg):
            for extra, valid in (({'content': [part]}, True), ({'content': [dict(part, text=123)]}, False),
                                 ({'content': [part], 'error': 'excluded'}, False)):
                with self.subTest(valid=valid):
                    self.fetch.return_value.json.return_value = {'stop_reason': 'end_turn', **extra}
                    result = assistant.run_assistant(QUESTION, {'coach': {**CONSENT, 'provider': 'anthropic'}})
                    self.assertEqual(result['success'], valid)
                    self.assertEqual(result.get('answer'), '合成回覆。' if valid else None)
                    self.assertNotIn('excluded', str(result))
