"""Shared Studio/legacy entry points, on a disposable socket-only PostgreSQL 16."""
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

import test_phase4_1_jobs_and_locks as base
import test_phase4_4b_documents as docs
import test_studio_printing_marks as marks


def setUpModule():
    docs.setUpModule()


class Wiring(unittest.TestCase):
    sql = base.PostgreSQL16Tests.sql
    client = docs.DocumentTests.client
    create = docs.DocumentTests.create
    publish = docs.DocumentTests.publish
    call = docs.DocumentTests.call

    @classmethod
    def setUpClass(cls):
        docs.DocumentTests.setUpClass.__func__(cls)

    def setUp(self):
        marks.PrintingMarksTests.setUp(self)
        self.sql('TRUNCATE id_mapping')

    def test_regional_identity_beats_a_colliding_legacy_id(self):
        self.sql("""INSERT INTO card_printings(printing_id,logical_card_key,region,source_system,legacy_card_id,
                                          regulation_mark,is_provisional)
                 VALUES ('tw:legacy','renewed','tw','official_tw','legacy','A',false)""")
        for language, rule, sibling, opposite in [('jp','older','rotated','tw'), ('tw','renewed','jp01','jp')]:
            data = self.alice.get('/api/card/variants/legacy?language='+language).get_json()
            self.assertEqual(data['logical_card_key'], rule)
            self.assertEqual(data[opposite]['card_id'], sibling)
            same = [(r['language'],r['card_id']) for r in data['variants'] if r['same_rules']]
            self.assertIn((language,'legacy'), same)
            self.assertNotIn((opposite,'legacy'), same)
        self.sql("DELETE FROM card_printings WHERE printing_id='tw:legacy'")
        tw = self.alice.get('/api/card/variants/legacy?language=tw').get_json()
        self.assertIsNone(tw['logical_card_key'])
        self.assertIsNone(tw['jp'])

    def test_live_only_exports_a_proven_print_or_sibling_never_a_name_guess(self):
        self.sql("INSERT INTO id_mapping(external_variant_id,local_card_id) VALUES (37,'rotated')")
        with patch.object(base.routes.update_http, 'request') as send:
            send.return_value.status_code = 200
            send.return_value.json.return_value = {'deck_string':'2 Example TST 1'}
            def convert(pid):
                return self.alice.post('/api/tools/convert-live', json={'deck':{
                    'schemaVersion':2, 'lines':[{'printingId':pid, 'qty':2}]}}).get_json()
            for pid in ('starter', 'legacy'):
                res = convert(pid)
                self.assertEqual(res['unresolved_cards'], 2)
                self.assertFalse(res['deck_string'])
                self.assertEqual(res['unresolved'][0]['printingId'], pid)
            send.assert_not_called()
            self.assertEqual(convert('rotated')['resolved_remote'][0]['qty'], 2)
            send.assert_called_once()
            self.assertEqual(send.call_args.kwargs['json'][0]['variant_id'], 'v_37')

    def test_public_origin_used_behind_proxy_in_account_mail_and_sharing(self):
        with patch.multiple(base.config, APP_BASE_URL='https://public.invalid/', SERVER_NAME=None,
                            FLASK_DEBUG=False, MAIL_SERVER='test.invalid', MAIL_PORT=465), \
                patch.object(base.routes.smtplib, 'SMTP_SSL') as mail:
            with base.app.app.test_request_context('/', base_url='http://internal.invalid/',
                                                    headers={'X-Forwarded-Host':'other.invalid'}):
                for path, send in [('verify',base.routes.send_verification_email),
                                   ('reset-password',base.routes.send_password_reset_email)]:
                    self.assertEqual(send('member@test.invalid', 'sample'), (True,None))
                    msg = mail.return_value.__enter__.return_value.send_message.call_args.args[0]
                    body = msg.get_payload(decode=True).decode()
                    self.assertIn('href="https://public.invalid/'+path+'/sample"', body)
                    self.assertNotIn('internal.invalid',body)
                    self.assertNotIn('other.invalid',body)
            link = self.publish(self.create())
            self.assertEqual(link['share_url'], 'https://public.invalid/card/'+link['share_id'])

    def test_no_account_tokens_to_unknown_or_insecure_hosts(self):
        with patch.multiple(base.config, SERVER_NAME=None, FLASK_DEBUG=False,
                            MAIL_SERVER='test.invalid', MAIL_PORT=465), \
                base.app.app.test_request_context('/', base_url='https://internal.invalid/'), \
                patch.object(base.routes.smtplib, 'SMTP_SSL') as mail:
            for origin in (None,'http://public.invalid','https://test@other.invalid', 'https://x.invalid/?next='):
                with patch.object(base.config, 'APP_BASE_URL', origin):
                    for send in (base.routes.send_verification_email, base.routes.send_password_reset_email):
                        self.assertEqual(send('member@test.invalid', 'sample'), (False,None))
            mail.assert_not_called()
            with patch.multiple(base.config, SERVER_NAME='legacy.invalid:8443', PREFERRED_URL_SCHEME='https'):
                self.assertEqual(base.routes.send_verification_email('member@test.invalid','sample'), (True,None))
                msg = mail.return_value.__enter__.return_value.send_message.call_args.args[0]
                self.assertIn(b'https://legacy.invalid:8443/verify/sample', msg.get_payload(decode=True))

    def test_first_registration_requires_explicit_local_bootstrap_and_is_serialized(self):
        def signup(uid):
            return base.routes.User.create(uid, 'synthetic-only', uid+'@test.invalid').role
        self.sql('TRUNCATE users CASCADE')
        with patch.object(base.config, 'ALLOW_FIRST_ADMIN', False, create=True):
            self.assertEqual(signup('first'), 'user')
        self.sql('TRUNCATE users CASCADE')
        with patch.object(base.config, 'ALLOW_FIRST_ADMIN', True, create=True), ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(signup, ['first','second'])), ['admin','user'])
            self.assertEqual(signup('third'), 'user')

    def test_login_switch_and_logout_cancel_only_active_work_of_this_session(self):
        from services.ai_assistant import job_store
        from werkzeug.security import generate_password_hash
        self.sql('UPDATE users SET password_hash=%s', (generate_password_hash('synthetic-only'),))
        self.sql('TRUNCATE ai_assistant_jobs')

        def login(client, name):
            response = client.post('/api/auth/login', json={'username':name,'password':'synthetic-only'})
            self.assertEqual(response.status_code, 200)

        def create(client, kind='coach'):
            cookie = client.get_cookie('session')
            with base.app.app.test_request_context('/', headers={'Cookie':'session='+cookie.value}):
                job = job_store.create_job('a', 'queued', kind=kind)
                self.assertTrue(job and len(job)<=64)
                return job

        # Exercise both an existing pre-upgrade cookie and freshly issued ones.
        login(self.guest, 'alice')
        old = create(self.alice)
        active = create(self.guest)
        job_store.set_running(active)
        saved = create(self.guest)
        job_store.set_done(saved, {'answer':'existing'})
        plain = create(self.guest, 'chat')
        self.assertEqual(self.alice.post('/api/auth/logout').status_code, 200)
        self.assertEqual(job_store.get_job(old)['status'], 'cancelled')
        self.assertEqual(job_store.get_job(active)['status'], 'running')
        login(self.guest, 'bob')
        self.assertEqual(job_store.get_job(active)['status'], 'cancelled')
        self.assertIsNone(job_store.get_job(active)['result'])
        self.assertEqual(job_store.get_job(saved)['result']['answer'], 'existing')
        self.assertEqual(job_store.get_job(plain)['status'], 'pending')

    def test_live_pivot_collision_does_not_change_known_rules_or_borrow_legacy_mapping(self):
        self.sql("""UPDATE card_printings SET jp_pivot_key='T1:1' WHERE printing_id IN ('tw:rotated','tw:starter');
                 INSERT INTO external_card_aliases(source,external_key,logical_card_key,printing_id,confidence)
                    VALUES ('ptcgl_code','Starter TST 1','renewed','tw:starter',1.0);
                 INSERT INTO limitless_card_mapping(jp_set_code,jp_set_number,en_set_code,en_set_number,en_name,mode)
                    VALUES ('T1','01','TST','1','Starter','normal')""")
        with patch.object(base.routes.update_http, 'request', side_effect=AssertionError('HTTP')) as http:
            for pid,method in [('rotated',None),('starter','printing'),('early','sibling')]:
                data = self.alice.post('/api/tools/convert-live',json={'deck':{'schemaVersion':2,
                    'lines':[{'printingId':pid,'qty':2}]}}).get_json()
                self.assertEqual([r['method'] for r in data['resolved_local']], [method] if method else [])
                self.assertEqual(data['unresolved_cards'], 0 if method else 2)
            http.assert_not_called()

    def test_set_only_suggestion_is_not_same_rules_evidence(self):
        self.sql("""INSERT INTO cards(card_id,name,card_type,source,regulation_mark,set_code,set_number)
                      VALUES ('lonely','另一張','Pokémon','official','A','T1','01');
                    UPDATE card_printings SET jp_pivot_key='T1:1' WHERE printing_id='jp:jp01'""")
        data = self.alice.get('/api/card/variants/lonely?language=tw').get_json()
        self.assertIsNone(data['logical_card_key'])
        self.assertEqual(data['jp']['card_id'],'jp01')
        self.assertFalse(any(v.get('same_rules') for v in data.get('variants', [])))
