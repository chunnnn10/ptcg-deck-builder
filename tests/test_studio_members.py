"""Admin member API contracts. No configured database, SMTP or HTTP service."""
import io
import os
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import patch

import test_phase4_1_jobs_and_locks as base


def setUpModule():
    global app, routes
    if any(find_spec(name) is None for name in ('flask', 'flask_login', 'dotenv', 'psycopg2')):
        raise unittest.SkipTest('requires the local Flask and PostgreSQL client dependencies')
    # Do not inherit libpq service, host, user or password overrides.
    unittest.enterModuleContext(patch.dict(os.environ, {k: v for k, v in os.environ.items()
                                                       if not k.startswith('PG')}, clear=True))
    # Use the existing isolated imports and the disposable PG16 fixture, not
    # the job tests' fake operator or a configured application server.
    with patch('dotenv.load_dotenv'), patch('os.makedirs'):
        base.setUpModule()
    sys.modules.pop('models', None)
    for name in ('smtplib.SMTP', 'smtplib.SMTP_SSL'):
        unittest.enterModuleContext(patch(name, side_effect=AssertionError('live SMTP')))
    from flask import Flask
    from flask_login import LoginManager
    import routes
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY='synthetic-only', MAX_CONTENT_LENGTH=4096)
    LoginManager(app).user_loader(routes.User.get)
    app.register_blueprint(routes.main_bp)


USERS = '/api/admin/users/'
WRITES = [('role', {'user_id': 'm', 'role': 'admin'}), ('verify', {'user_id': 'm'}),
          ('m', {'username': 'new', 'ai_enabled': False})]


def call(endpoint, body, actor='a'):
    client = app.test_client()
    if actor is not None:
        with client.session_transaction() as session:
            session['_user_id'] = actor
            session['_fresh'] = True
    method = 'POST' if endpoint in ('role', 'verify', 'delete') else 'PUT'
    return client.open(USERS + endpoint, method=method, json=body)


class MemberTests(unittest.TestCase):
    def check(self, response, status):
        self.assertEqual(response.status_code, status, response.data[:200])
        self.assertTrue(response.is_json)
        key = 'message' if status == 200 else 'error'
        self.assertEqual(set(response.json), {'success', key})
        self.assertIs(response.json['success'], status == 200)
        self.assertTrue(response.json[key])
        return response.json[key]


class ValidationTests(MemberTests):
    def setUp(self):
        actor = SimpleNamespace(id='a', is_authenticated=True, is_admin=True)
        self.enterContext(patch.object(routes, 'current_user', actor))
        self.db = self.enterContext(patch.object(routes.User, '_get_db', side_effect=AssertionError('DB')))

    def test_reject_non_objects_broken_json_duplicate_keys_and_extra_fields(self):
        client = app.test_client()
        for endpoint, valid in WRITES:
            for body in (None, [], 0, 'text', {}, dict(valid, extra=1)):
                self.check(call(endpoint, body), 400)
        for data in ('{', 'null', '{"ai_enabled":true,"ai_enabled":false}', '{"username":"\\ud800"}'):
            self.check(client.put(USERS+'m', data=data, content_type='application/json'), 400)
        self.check(client.put(USERS+'m', data='{"ai_enabled":true}', content_type='text/plain'), 400)
        self.check(client.put(USERS+'m', data=' ' * 4097, content_type='application/json'), 413)
        self.db.assert_not_called()

    def test_reject_invalid_ids_roles_and_self(self):
        for uid in (None, 1, False, [], {}, '', '  ', ' m', 'm\0', 'a'):
            self.check(call('verify', {'user_id': uid}), 400)
            self.check(call('role', {'user_id': uid, 'role': 'user'}), 400)
        for role in (None, True, [], 'Admin', 'admin ', 'owner', ''):
            self.check(call('role', {'user_id': 'm', 'role': role}), 400)
        self.check(call('role', {'user_id': 'm'}), 400)
        self.check(call('verify', {'id': 'm'}), 400)
        for path in ('a', '%20', 'm%00'):
            self.check(call(path, {'ai_enabled': True}), 400)
        self.db.assert_not_called()

    def test_reject_entire_update_for_any_invalid_field(self):
        for key in ('role', 'is_verified', 'user_id', 'id', 'password_hash'):
            self.check(call('m', {'username': 'valid', key: 'unexpected'}), 400)
        for key in ('username', 'email', 'password'):
            for value in ('', ' \t\n', 'bad\0text', None, 0, False, [], {}):
                self.check(call('m', {key: value, 'ai_enabled': True}), 400)
        for email in ('missing', '@invalid', 'invalid@', 'two@@invalid', 'a b@test.invalid'):
            self.check(call('m', {'email': email}), 400)
        for flag in ('false', 'true', '0', '', 0, 1, 1.0, None, [], {}):
            self.check(call('m', {'username': 'valid', 'ai_enabled': flag}), 400)
        self.db.assert_not_called()

    def test_database_error_has_no_sensitive_text(self):
        self.db.side_effect = RuntimeError('SENSITIVE-DB-DATA')
        with self.assertLogs(level='ERROR') as logs, redirect_stdout(io.StringIO()) as output:
            for endpoint, body in WRITES:
                self.assertNotIn('SENSITIVE', self.check(call(endpoint, body), 500))
        self.assertNotIn('SENSITIVE', str(logs.output) + output.getvalue())


class MemberPG16Tests(MemberTests):
    sql = base.PostgreSQL16Tests.sql

    @classmethod
    def setUpClass(cls):
        dsn = cls.enterClassContext(base.pg16_cluster())
        cls.enterClassContext(patch.object(base.config, 'DATABASE_URL', dsn))
        with closing(routes.User._get_db()) as conn, conn.cursor() as cur:
            cur.execute("SELECT inet_server_addr() IS NULL AS local, current_setting('listen_addresses') AS listen")
            if not 160000 <= conn.server_version < 170000 or cur.fetchone() != {'local': True, 'listen': ''}:
                raise AssertionError('requires a temporary socket-only PostgreSQL 16')
            print('Temporary socket-only PostgreSQL', conn.server_version, flush=True)
        base.database.init_db()

    def setUp(self):
        self.sql('''TRUNCATE users CASCADE;
            INSERT INTO users (id,username,email,role,password_hash,is_verified,ai_enabled) VALUES
                ('a','alpha','a@test.invalid','admin','test',1,1),
                ('b','beta','b@test.invalid','admin','test',1,1),
                ('m','member','m@test.invalid','user','test',0,1)''')

    def state(self):
        return self.sql('SELECT *,xmin::text AS version FROM users ORDER BY id')

    def test_existing_auth_guards_and_missing_targets(self):
        before = self.state()
        for endpoint, body in WRITES:
            self.check(call(endpoint, body, None), 401)
            self.check(call(endpoint, body, 'm'), 403)
            if endpoint == 'm':
                self.check(call('missing', body), 404)
            else:
                self.check(call(endpoint, dict(body, user_id='missing')), 404)
        self.assertEqual(self.state(), before)

    def test_success_messages_role_round_trip_and_idempotent_writes(self):
        for (endpoint, body), message in zip(WRITES, ('用戶角色已更新為 admin', '用戶已驗證', '更新成功')):
            self.assertEqual(self.check(call(endpoint, body), 200), message)
            state = self.state()
            self.check(call(endpoint, body), 200)
            self.assertEqual(self.state(), state)  # not even a new row version
        member = routes.User.get('m')
        self.assertEqual((member.role, member.is_verified, member.username, member.ai_enabled),
                         ('admin', True, 'new', False))
        self.check(call('role', {'user_id': 'm', 'role': 'user'}), 200)
        self.check(call('m', {'ai_enabled': True}), 200)
        member = routes.User.get('m')
        self.assertEqual((member.role, member.is_verified, member.ai_enabled), ('user', True, True))

    def test_admin_profile_trim_hash_and_untouched_fields(self):
        self.check(call('m', {'username': '  新用戶 ', 'email': ' new@test.invalid ',
                              'password': '  synthetic test  '}), 200)
        member = routes.User.get('m')
        self.assertTrue(member.verify_password('synthetic test'))
        self.assertEqual((member.username, member.email), ('新用戶', 'new@test.invalid'))
        self.assertEqual((member.role, member.ai_enabled, member.is_verified), ('user', True, False))
        self.check(call('m', {'ai_enabled': False}), 200)
        self.assertEqual(routes.User.get('m').password_hash, member.password_hash)

    def test_duplicate_login_identifier_never_partially_applies(self):
        before = self.state()
        for field in ({'username': 'alpha'}, {'email': 'b@test.invalid'}, {'username': 'a@test.invalid'}):
            self.check(call('m', dict(field, ai_enabled=False)), 400)
        self.assertEqual(self.state(), before)

    def test_suppressed_update_cannot_report_success(self):
        self.sql('''CREATE FUNCTION skip_write() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN RETURN NULL; END; $$;
                    CREATE TRIGGER skip_write BEFORE UPDATE ON users FOR EACH ROW EXECUTE FUNCTION skip_write()''')
        self.addCleanup(self.sql, 'DROP FUNCTION skip_write() CASCADE')
        before = self.state()
        for endpoint, body in WRITES:
            self.check(call(endpoint, body), 404)
        self.assertEqual(self.state(), before)

    def test_deferred_failure_rolls_back_without_leaking_database_detail(self):
        self.sql('''CREATE FUNCTION fail_write() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN RAISE EXCEPTION 'PRIVATE: %', NEW.email; END; $$;
                    CREATE CONSTRAINT TRIGGER fail_write AFTER UPDATE ON users DEFERRABLE INITIALLY
                    DEFERRED FOR EACH ROW EXECUTE FUNCTION fail_write()''')
        self.addCleanup(self.sql, 'DROP FUNCTION fail_write() CASCADE')
        before = self.state()
        with self.assertLogs(level='ERROR') as logs, redirect_stdout(io.StringIO()) as output:
            for endpoint, body in WRITES:
                self.assertNotRegex(self.check(call(endpoint, body), 500), 'PRIVATE|test.invalid')
        self.assertNotRegex(str(logs.output) + output.getvalue(), 'PRIVATE|test.invalid')
        self.assertEqual(self.state(), before)

    def race(self, blocker, *operations):
        # Let each request pass the actual Flask-Login check. Release the barrier
        # only after PG reports every writer waiting for a lock, not after a sleep.
        with ThreadPoolExecutor(len(operations)) as pool, closing(routes.User._get_db()) as conn:
            with conn.cursor() as cur:
                cur.execute(blocker)
            futures = [pool.submit(call, *op) for op in operations]
            try:
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    waiting = self.sql("SELECT count(*) AS n FROM pg_stat_activity WHERE wait_event_type='Lock'")
                    if waiting[0]['n'] == len(operations):
                        break
                    time.sleep(.01)
                else:
                    self.fail('requests did not reach the PG lock barrier')
            finally:
                conn.commit()
            return [future.result(timeout=5) for future in futures]

    def test_concurrent_mutual_demotions_leave_one_admin(self):
        replies = self.race("SELECT id FROM users WHERE id='a' FOR UPDATE",
                            ('role', {'user_id': 'b', 'role': 'user'}, 'a'),
                            ('role', {'user_id': 'a', 'role': 'user'}, 'b'))
        self.assertCountEqual([r.status_code for r in replies], [200, 400])
        refused = next(r for r in replies if r.status_code == 400)
        self.assertEqual(self.check(refused, 400), '無法移除最後一位管理員')
        self.assertEqual([row['role'] for row in self.state()].count('admin'), 1)

    def test_demotion_and_existing_delete_share_lock_order(self):
        replies = self.race("SELECT id FROM users WHERE id='a' FOR UPDATE",
                            ('role', {'user_id': 'b', 'role': 'user'}, 'a'),
                            ('delete', {'user_id': 'a'}, 'b'))
        self.assertCountEqual([r.status_code for r in replies], [200, 400])
        self.assertEqual([row['role'] for row in self.state()].count('admin'), 1)

    def test_independent_profile_and_ai_changes_do_not_overwrite_one_another(self):
        replies = self.race("SELECT id FROM users WHERE id='m' FOR UPDATE",
                            ('m', {'username': 'new'}, 'a'), ('m', {'ai_enabled': False}, 'b'))
        for response in replies:
            self.check(response, 200)
        member = routes.User.get('m')
        self.assertEqual((member.username, member.ai_enabled), ('new', False))

    def test_lock_timeout_preserves_state_and_allows_retry(self):
        before = self.state()
        with closing(routes.User._get_db()) as conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM users WHERE id='m' FOR UPDATE")
            self.check(call('m', {'ai_enabled': False}), 503)
        self.assertEqual(self.state(), before)
        self.check(call('m', {'ai_enabled': False}), 200)
        self.assertFalse(routes.User.get('m').ai_enabled)

    def test_recheck_demoted_or_deleted_operator_after_wait(self):
        before = self.state()[-1]
        for blocker in ("UPDATE users SET role='user' WHERE id='a'", "DELETE FROM users WHERE id='a'"):
            self.sql("UPDATE users SET role='admin' WHERE id='a'")
            for response in self.race(blocker, *WRITES):
                self.check(response, 403)
            self.assertEqual(self.state()[-1], before)

    def test_target_deleted_while_waiting(self):
        for response in self.race("DELETE FROM users WHERE id='m'", *WRITES):
            self.check(response, 404)

    def test_duplicate_identifier_committed_during_update(self):
        response, = self.race("UPDATE users SET username='collision' WHERE id='b'",
                              ('m', {'username': 'collision', 'ai_enabled': False}))
        self.check(response, 400)
        self.assertTrue(routes.User.get('m').ai_enabled)
