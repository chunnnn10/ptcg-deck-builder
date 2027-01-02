"""Standalone icon metadata, worker retirement and the private HTTP policy."""
import json
import logging
from pathlib import Path
import struct
import sys
import unittest

from flask import Flask, render_template, request, send_from_directory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend import studio_pwa


def fixture():
    app = Flask(__name__, static_folder=None, template_folder=str(ROOT / 'frontend/html'))
    studio_pwa.register(app)
    legacy = False

    @app.get('/')
    def index():
        return render_template('index.html')

    @app.get('/static/<kind>/<path:filename>')
    def shared(kind, filename):
        if kind not in ('js', 'css', 'fonts'):
            return '', 404
        return send_from_directory(ROOT / 'frontend' / kind, filename)

    @app.get('/favicon.ico')
    def favicon():
        return send_from_directory(ROOT / 'frontend', 'favicon.ico')

    @app.get('/api/auth/user')
    def auth():
        return {'is_authenticated': False}

    @app.route('/api/<path:name>', methods=['GET', 'POST'])
    def api(name):
        return {'success': True, 'workspace': [], 'validation': {}, 'faces': {}}

    @app.post('/__fixture')
    def control():
        nonlocal legacy
        legacy = request.get_json()['legacy']
        return {'legacy': legacy}

    @app.after_request
    def release(response):
        # Simulate a previous deployment on the same localhost, without
        # forcing a service worker into the production entry point.
        if request.path == '/sw.js' and legacy:
            response.set_data("self.addEventListener('install', e=>e.waitUntil(self.skipWaiting()));")
        return response

    return app


class StudioPwaTests(unittest.TestCase):
    def setUp(self):
        self.client = fixture().test_client()

    def test_worker_only_retires_existing_installations(self):
        sw = self.client.get('/sw.js')
        self.assertTrue(sw.cache_control.no_store)
        self.assertEqual(sw.mimetype, 'text/javascript')
        self.assertEqual(sw.headers['Service-Worker-Allowed'], '/')
        self.assertIn('registration.unregister()', sw.text)
        self.assertNotIn('fetch(', sw.text)
        for name in ('sw.js', 'index.html', 'offline.html', 'offline.js', 'pwa.css', 'auth.js',
                     'workspace.js', 'deck_manager.js', '../js/app.js', 'nested/offline.html'):
            self.assertEqual(self.client.get('/static/pwa/' + name).status_code, 404, name)
        self.assertNotRegex(self.client.get('/').text, r'studio_pwa|安裝與離線|離線編輯')

    def test_manifest_icons_and_private_http(self):
        with self.client.get('/static/pwa/manifest.webmanifest') as response:
            self.assertEqual(response.mimetype, 'application/manifest+json')
            manifest = json.loads(response.data)
        self.assertNotIn('離線', manifest['description'])
        self.assertEqual(manifest['name'], 'Chun Deck Builder')
        self.assertEqual([manifest[k] for k in ('id', 'scope', 'start_url', 'display')], ['/', '/', '/', 'standalone'])
        for icon in manifest['icons'] + [{'src': '/static/pwa/hub-180.png', 'sizes': '180x180'}]:
            with self.client.get(icon['src']) as response:
                self.assertEqual(response.mimetype, 'image/png')
                width, height = struct.unpack('>II', response.data[16:24])
                self.assertEqual(f'{width}x{height}', icon['sizes'])
                self.assertNotIn('Set-Cookie', response.headers)
        for path in ('/', '/?token=test', '/api/auth/user', '/api/admin/hello', '/api/ai/hello', '/api/battle/hello'):
            self.assertTrue(self.client.get(path).cache_control.no_store)


if __name__ == '__main__' and '--localhost' in sys.argv:
    from werkzeug.serving import make_server
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    with make_server('127.0.0.1', 0, fixture(), threaded=True) as server:
        print(f'http://localhost:{server.server_port}', flush=True)
        server.serve_forever()
elif __name__ == '__main__':
    unittest.main()
