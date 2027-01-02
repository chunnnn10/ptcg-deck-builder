"""Synthetic HTTP fixtures: no account, DB, worker, SMTP or model calls."""
import io
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import test_phase4_1_jobs_and_locks as base


def setUpModule():
    global routes, app, meta_field
    base.setUpModule()
    import routes
    from flask import Flask
    from services.limitless_decks import meta_field
    app = Flask(__name__, template_folder=str(base.ROOT / 'frontend/html'))
    app.config.update(TESTING=True)
    app.register_blueprint(routes.main_bp)


class ReadBoundaries(unittest.TestCase):
    def setUp(self):
        self.actor = SimpleNamespace(is_authenticated=True, is_admin=True)
        self.enterContext(patch.object(routes, 'current_user', self.actor))
        self.client = app.test_client()

    def test_public_list_and_detail_exclude_unpublished_material(self):
        row = {'combo_key': 'hare', 'analysis': {'gameplan': 'published', 'reply': 'PRIVATE',
               'quirks': [{'rule': 'r', 'prompt': 'PRIVATE'}]}, 'pending_proposal': {'gameplan': 'PRIVATE'},
               'actor': 'PRIVATE', 'profile': {'internal': 'PRIVATE'}}
        self.enterContext(patch.object(meta_field, 'list_briefs', return_value={'success': True, 'briefs': [row]}))
        self.enterContext(patch.object(meta_field, 'get_brief', return_value={'success': True, 'brief': row}))
        for path in ('/api/limitless-meta/briefs', '/api/limitless-meta/briefs/hare'):
            for authenticated, admin in ((False, False), (True, False), (False, True), (True, True)):
                self.actor.is_authenticated, self.actor.is_admin = authenticated, admin
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b'published', response.data)
                self.assertEqual(b'PRIVATE' in response.data, authenticated and admin)
                content = response.json['briefs'][0] if 'briefs' in response.json else response.json['brief']
                self.assertEqual(content['analysis']['quirks'][0]['rule'], 'r')

    def test_settings_skip_credentials_and_catalog_read_does_not_request_sync(self):
        def value(key):
            self.assertNotIn('_API_KEY', key)
            return 'configured'
        with patch.object(routes.ai_settings, 'get_ai_setting', side_effect=value):
            settings = self.client.get('/api/admin/ai-settings').json['settings']
            self.assertEqual(settings['AI_MODEL'], 'configured')
            self.assertFalse(any('KEY' in key for key in settings))
        with patch.object(routes, '_expansion_snapshot', return_value=([], None)), patch.object(routes.jobs, 'run') as run:
            result = self.client.get('/api/crawler/expansions?snapshot=1&force_sync=1')
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json['expansions'], [])
            run.assert_not_called()

    def test_expired_links_use_accessible_no_store_page_and_mail_does_not_log_identifiers(self):
        for prefix, method in [('reset-password', 'verify_password_reset_token'), ('verify', 'verify_token')]:
            with patch.object(routes.User, method, return_value=None):
                resp = self.client.get('/'+prefix+'/PRIVATE')
                self.assertEqual(resp.status_code, 400)
                self.assertIn('no-store', resp.headers['Cache-Control'])
                self.assertEqual(resp.headers['Referrer-Policy'], 'no-referrer')
                self.assertNotIn(b'PRIVATE', resp.data)
                self.assertIn('返回工作台', resp.text)
        with app.test_request_context('/'), patch.object(routes.config, 'MAIL_SERVER', ''), redirect_stdout(io.StringIO()) as stdout:
            for send in (routes.send_verification_email, routes.send_password_reset_email):
                self.assertEqual(send('PRIVATE@example.invalid', 'PRIVATE'), (False, None))
            self.assertNotIn('PRIVATE', stdout.getvalue())
