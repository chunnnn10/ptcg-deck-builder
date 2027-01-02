"""Studio chat against the real Flask routes and a new, socket-only PG16.

Replace only the provider transport. The shared fixture denies live HTTP, and
no configured server, external scheduler or existing user database is needed.
"""
import importlib.util
import json
import os
import sys
import threading
import unittest
from unittest.mock import patch

import requests

import test_phase4_1_jobs_and_locks as base

CHAT = '/api/ai/chat'
JOBS = CHAT + '/jobs'
CONSENT = dict(provider='openai', model='local-fixture', host='coach.invalid', consent=True)
HEADERS = {'X-Workspace-Account': 'owner'}
QUESTION = [dict(role='user', content='合成提問', private='excluded')]
DECK = dict(schemaVersion=2, format='standard', title='excluded', unresolved=[],
            lines=[dict(printingId='starter', qty=1), dict(printingId='water', qty=59)])
BODY = dict(messages=QUESTION, context=dict(coach=CONSENT, deck=DECK, user_id='excluded'))
TOOL = {'tool_calls': [{'id': 'check', 'type': 'function', 'function': {
    'name': 'analyze_current_deck', 'arguments': '{}'}}]}
ANSWER = {'content': json.dumps({'answer': '合成建議。', 'deck_actions': [
    dict(type='remove', printingId='water', qty=1), dict(type='add', printingId='starter', qty=1)]})}


def setUpModule():
    unittest.enterModuleContext(patch.dict(os.environ, SESSION_COOKIE_SECURE='1',
        ENABLE_USER_BACKUP='0', ENABLE_JP_DECK_AUTO_UPDATE='0', ENABLE_CARD_DB_AUTO_UPDATE='0',
        ENABLE_LIMITLESS_AUTO_UPDATE='0', ENABLE_LIMITLESS_HISTORY='0', ENABLE_JP_DECK_GAP_FILL='0',
        AI_CHAT_BASE_URL='https://coach.invalid/v1', AI_CHAT_PROVIDER='openai',
        AI_CHAT_MODEL=CONSENT['model'], AI_CHAT_API_KEY='fixture-only'))
    # Do not read local dotenv files or create the unused export folder.
    if importlib.util.find_spec('dotenv'):
        unittest.enterModuleContext(patch('dotenv.load_dotenv'))
    make = os.makedirs
    export_dir = str(base.ROOT / 'data' / 'deck_json_exports')
    with patch('os.makedirs', lambda path, *a, **kw: None if path == export_dir else make(path, *a, **kw)):
        base.setUpModule()
    for name in ('models', 'security'):
        sys.modules.pop(name, None)


def response(message):
    r = requests.Response()
    r.status_code = 200
    r._content_consumed = True
    if isinstance(message, dict):
        r._content = json.dumps({'choices': [{'message': message}]}).encode()
    else:
        r._content = message
    return r


class ReleaseCoach(unittest.TestCase):
    sql = classmethod(base.PostgreSQL16Tests.sql)

    @classmethod
    def setUpClass(cls):
        dsn = cls.enterClassContext(base.pg16_cluster())
        cls.enterClassContext(patch.object(base.config, 'DATABASE_URL', dsn))
        cls.enterClassContext(patch.dict(os.environ, WERKZEUG_RUN_MAIN='false', PTCG_SCHEMA_MIGRATED='1'))
        base.database.init_db()
        import app, routes
        if app._should_start_background_workers():
            raise AssertionError('external schedules must remain disabled')
        cls.app, cls.routes = app.app, routes
        cls.sql("""INSERT INTO users(id,username,password_hash,role,is_verified,ai_enabled) VALUES
            ('owner','owner','test','user',1,1), ('other','other','test','user',1,1),
            ('disabled','disabled','test','user',1,0), ('admin','admin','test','admin',1,0);
            INSERT INTO cards(card_id,card_type,name,sub_type,regulation_mark,image_file) VALUES
            ('starter','Pokémon','起步','Basic','I','start.jpg'),
            ('water','Energy','基本水能量','Basic Energy','','water.jpg')""")

    def client(self, owner):
        api = self.app.test_client()
        with api.session_transaction() as session:
            session['_user_id'] = owner
            session['_fresh'] = True
        return api

    def setUp(self):
        self.api = self.client('owner')
        self.post = self.enterContext(patch.object(requests, 'post'))

    def launch(self, first):
        self.entered, self.release = threading.Event(), threading.Event()

        def provider(*args, **kwargs):
            if not self.entered.is_set():
                self.worker = threading.current_thread()
                self.entered.set()
                if not self.release.wait(10):
                    raise AssertionError('provider gate timeout')
                return response(first)
            return response(ANSWER)

        self.post.side_effect = provider
        r = self.api.post(JOBS, headers=HEADERS, json=BODY)
        self.assertTrue(r.json['success'], r.json)
        self.addCleanup(self.finish)
        self.assertTrue(self.entered.wait(10))
        return r.json['job_id']

    def finish(self):
        self.release.set()
        if hasattr(self, 'worker'):
            self.worker.join(12)
            self.assertFalse(self.worker.is_alive())

    def test_permission_consent_and_stream(self):
        stream = dict(messages=[dict(QUESTION[0], coach=CONSENT)])
        for api, status in ((self.app.test_client(), 401), (self.client('disabled'), 403)):
            for path, body in ((CHAT, BODY), (JOBS, BODY), (CHAT+'/stream', stream)):
                self.assertEqual(api.post(path, headers=HEADERS, json=body).status_code, status)
            for path in ('/api/ai/health', JOBS+'/none'):
                self.assertEqual(api.get(path).status_code, status)
        for api in (self.api, self.client('admin')):
            health = api.get('/api/ai/health')
            self.assertTrue(health.cache_control.no_store)
            self.assertEqual(health.json['chat_host'], CONSENT['host'])
        for headers, consent in ((HEADERS, None), (HEADERS, dict(CONSENT, model='different')),
                                 ({'X-Workspace-Account': 'other'}, CONSENT)):
            body = dict(messages=QUESTION, context=dict(coach=consent))
            for path in (CHAT, JOBS):
                self.assertFalse(self.api.post(path, json=body, headers=headers).json['success'])
            r = self.api.post(CHAT+'/stream', headers=headers, json=dict(messages=[dict(QUESTION[0], coach=consent)]))
            self.assertIn('event: error', r.text)
            self.assertNotIn('event: done', r.text)
        self.post.assert_not_called()
        delta = 'data: {"choices":[{"delta":{"content":"合成回覆。"}}]}\r\n\r\n'
        self.post.return_value = response((delta + 'data: [DONE]\r\n\r\n').encode())
        r = self.api.post(CHAT+'/stream', headers=HEADERS, json=stream)
        self.assertIn('合成回覆。', r.text)
        self.assertIn('event: done', r.text)
        self.assertNotIn('excluded', str(self.post.call_args))
        self.assertFalse(self.post.call_args.kwargs['allow_redirects'])
        self.assertEqual(self.post.call_count, 1)

    def test_legacy_sync_accepts_admin_even_when_individual_flag_is_off(self):
        self.post.return_value = response(ANSWER)
        r = self.client('admin').post(CHAT, headers={'X-Workspace-Account': 'admin'}, json=BODY)
        self.assertTrue(r.json['success'], r.json)
        self.assertEqual(r.json['answer'], '合成建議。')
        self.assertEqual(self.post.call_count, 1)
        self.assertNotIn('excluded', str(self.post.call_args))

    def test_payment_or_rate_limit_never_resubmits_or_discloses_diagnostics(self):
        stream = dict(messages=[dict(QUESTION[0], coach=CONSENT)])
        for status in (402, 429):
            for path, body in ((CHAT, BODY), (CHAT + '/stream', stream)):
                with self.subTest(status=status, path=path):
                    self.post.reset_mock()
                    self.post.return_value = response(b'{"error":"excluded"}')
                    self.post.return_value.status_code = status
                    r = self.api.post(path, headers=HEADERS, json=body)
                    if path == CHAT:
                        self.assertFalse(r.json['success'])
                        self.assertNotIn('answer', r.json)
                    else:
                        self.assertIn('event: error', r.text)
                        self.assertNotIn('event: done', r.text)
                    self.assertNotIn('excluded', r.text)
                    self.assertEqual(self.post.call_count, 1)
                    self.assertEqual(self.post.call_args.kwargs['json']['max_tokens'], 1800)

    def test_logout_during_tool_call_with_legacy_session_refresh(self):
        # This pre-upgrade login lacks _id: Flask-Login re-signs the cookie on
        # first use. A later logout must still find the running job.
        job = self.launch(TOOL)
        self.assertEqual(self.api.post('/api/auth/logout').status_code, 200)
        self.finish()
        record, = self.sql('SELECT status, result FROM ai_assistant_jobs WHERE id=%s', (job,))
        self.assertEqual(record['status'], 'cancelled')
        self.assertIsNone(record['result'])
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(self.client('other').get(JOBS + '/' + job).status_code, 404)

    def test_job_provider_validation_and_ownership(self):
        job = self.launch(TOOL)
        url = JOBS + '/' + job
        other = self.client('other')
        self.assertEqual(other.get(url).status_code, 404)
        control = dict(messages=[dict(role='control', content='cancel')], context=dict(coach_cancel=job))
        self.assertFalse(other.post(JOBS, json=control).json['success'])
        self.assertEqual(self.api.get(url).json['status'], 'running')
        self.finish()
        r = self.api.get(url)
        self.assertTrue(r.cache_control.no_store)
        self.assertEqual(r.json['status'], 'finished', r.json)
        self.assertEqual(other.get(url).status_code, 404)
        result = r.json['result']
        self.assertEqual(result['deck_diff']['projected_total'], 60)
        self.assertEqual(result['deck_actions'], json.loads(ANSWER['content'])['deck_actions'])
        self.assertNotIn('excluded', str(self.post.call_args_list))
        self.assertNotIn('合成提問', str(result))
        self.assertEqual(self.post.call_count, 2)
        self.assertTrue(all(c.kwargs['json']['max_tokens'] == 1800 for c in self.post.call_args_list))
        self.assertEqual(self.post.call_args.kwargs['json']['messages'][-1]['role'], 'tool')
        after = dict(DECK, lines=[dict(printingId='starter', qty=2), dict(printingId='water', qty=58)])
        report = self.api.post('/api/deck/validate', json=dict(content=after, include_faces=True)).json
        self.assertTrue(report['validation']['ok'], report)
        self.assertEqual(report['faces']['starter']['name'], '起步')
        self.assertEqual(self.sql('SELECT id FROM user_workspace'), [])

    def test_cancel_in_flight_suppresses_further_calls_and_storage(self):
        job = self.launch(TOOL)
        control = dict(messages=[dict(role='control', content='cancel')], context=dict(coach_cancel=job))
        self.assertTrue(self.api.post(JOBS, json=control).json['success'])
        self.finish()
        data = self.api.get(JOBS+'/'+job).json
        self.assertEqual((data['status'], data['result'], self.post.call_count), ('cancelled', None, 1))

    def test_revocation_during_first_call_blocks_next_billable_step(self):
        for first in (TOOL, ANSWER):
            with self.subTest(first=first):
                self.post.reset_mock()
                job = self.launch(first)
                self.sql("UPDATE users SET ai_enabled=0 WHERE id='owner'")
                try:
                    self.assertEqual(self.api.get(JOBS+'/'+job).status_code, 403)
                    self.finish()
                    self.assertEqual(self.post.call_count, 1)
                    row, = self.sql('SELECT status,result FROM ai_assistant_jobs WHERE id=%s', (job,))
                    self.assertIn(row['status'], ('failed', 'cancelled'))
                    self.assertNotIn('answer', row['result'] or {})
                finally:
                    self.sql("UPDATE users SET ai_enabled=1 WHERE id='owner'")

    def test_search_normalizes_halfwidth_before_external_fallback(self):
        with patch.object(self.routes, '_tcgdex_search_cross_lang', return_value=[]) as remote:
            r = self.api.get('/api/search', query_string={'q': 'ﾃｽﾄ', 'full': 1})
            self.assertEqual(r.status_code, 200)
            remote.assert_called_once_with('ﾃｽﾄ', 'ja', 'zh-tw')
        self.post.assert_not_called()

    def test_cancel_while_waiting_for_host_permit_never_contacts_provider(self):
        entered, release = threading.Event(), threading.Event()
        reserve = base.http._reserve

        def wait(*args):
            self.worker = threading.current_thread()
            entered.set()
            if not release.wait(10):
                raise AssertionError('host gate timeout')
            return reserve(*args)

        self.post.return_value = response(ANSWER)
        with patch.object(base.http, '_reserve', side_effect=wait):
            job = self.api.post(JOBS, json=BODY, headers=HEADERS).json['job_id']
            try:
                self.assertTrue(entered.wait(10))
                control = dict(messages=[dict(role='control', content='cancel')], context=dict(coach_cancel=job))
                self.assertTrue(self.api.post(JOBS, json=control).json['success'])
            finally:
                release.set()
                self.worker.join(12)
                self.assertFalse(self.worker.is_alive())
        self.post.assert_not_called()
