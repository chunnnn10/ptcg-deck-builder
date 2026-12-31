"""Run from repo root: NODE_PATH=... VUE_JS=... python3 tests/browser/wave45_gate.py

Start the real application on loopback, with the same disposable PG16 fixture
as the API tests. No existing database/preview URL or external HTTP is used.
"""
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT/'tests')]
import test_phase4_4b_documents as docs
import test_phase4_1_jobs_and_locks as base


def setUpModule():
    docs.setUpModule()


class Gate(unittest.TestCase):
    sql = base.PostgreSQL16Tests.sql
    client = docs.DocumentTests.client

    @classmethod
    def setUpClass(cls):
        docs.DocumentTests.setUpClass.__func__(cls)

    def setUp(self):
        docs.DocumentTests.setUp(self)
        self.sql("UPDATE users SET password_hash=%s WHERE id IN ('a','b')", (generate_password_hash('editor-fixture'),))
        self.sql("""INSERT INTO cards(card_id,card_type,name,sub_type,regulation_mark,image_file)
                         VALUES ('art2','Pokémon','起步','Basic','H','second.jpg');""")

    def test_browser(self):
        self.assertTrue(self.dsn.startswith('host=/tmp/') or self.dsn.startswith('host=/var/tmp/'))
        self.enterContext(patch.dict(base.app.app.config, SESSION_COOKIE_SECURE=False, SERVER_NAME=None,
                                     PREFERRED_URL_SCHEME='http', TESTING=True, DEBUG=False))
        logging.getLogger('werkzeug').setLevel(logging.ERROR)
        server = make_server('127.0.0.1', 0, base.app.app, threaded=True)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(server.shutdown)
        env = dict(os.environ, GATE_URL=f'http://127.0.0.1:{server.server_port}')
        subprocess.run(['node', 'tests/browser/wave45_gate.cjs'], cwd=ROOT, env=env, check=True, timeout=210)
        # Assert outcomes in SQL as well as over HTTP. Browser hooks must never stand in for storage.
        rows = self.sql('SELECT name,card_count,revision,user_id FROM user_workspace ORDER BY name')
        self.assertEqual([(r['name'], r['card_count'], r['user_id']) for r in rows],
                         [('A', 60, 'a'), ('B', 1, 'a'), ('C', 3, 'a')])
        self.assertEqual(rows[1]['revision'], 1)
        self.assertEqual(rows[2]['revision'], 3)
        self.assertEqual([r['n'] for r in self.sql("""SELECT (document#>>'{lines,0,qty}')::int AS n
                           FROM deck_releases ORDER BY share_revision""")], [4, 3])
        self.assertTrue(self.sql('SELECT revoked_at FROM decks')[0]['revoked_at'])
        print('SQL: editor revisions, release counts and revocation verified', flush=True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
