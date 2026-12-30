"""Wave 4.4B, Audit B/D: HTTP all the way to a disposable socket-only PG16.
No external API, configured server, production backup directory or preview app.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import gzip
import hashlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import test_phase4_1_jobs_and_locks as base
import test_phase4_4a_backup_and_deck_rules as wave_a
from backend.battle_engine import CardCatalog, adapt_deck_builder_payload


def setUpModule():
    global backup, contract, workspace, publications, tools, assistant, repository, CardIdentityHub
    base.setUpModule()
    from services import user_backup as backup, deck_contract as contract, workspace, publications
    from services.ai_assistant import tools, assistant
    from services.limitless_decks import repository
    from services.card_identity import CardIdentityHub


W = '/api/workspace/item'
D = '/api/deck/'
PUBLIC = '/api/decks/public'
FULL = dict(schemaVersion=2, title='原文', format='standard', rulesVersion='forged',
            lines=[dict(printingId='starter', qty=4, name='冒充', image_url='PRIVATE', standard_legal=False),
                   dict(printingId='water', qty=56)], sourceRef={'note': 'PRIVATE'}, unresolved=[])


class DocumentTests(unittest.TestCase):
    sql = base.PostgreSQL16Tests.sql

    @classmethod
    def setUpClass(cls):
        base.PostgreSQL16Tests.setUpClass.__func__(cls)
        # Undo the job fixture's fake admin. Use Flask-Login sessions and real users.
        from flask_login import current_user
        cls.enterClassContext(patch.object(base.routes, 'current_user', current_user))
        cls.enterClassContext(patch.object(base.routes.User, '_get_db', staticmethod(base.database.get_db_connection)))

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='wave44b-')))
        self.enterContext(patch.object(backup, 'BACKUP_DIR', str(self.folder)))
        self.sql('''TRUNCATE users,user_workspace,user_workspace_timeline,decks,deck_releases,workspace_requests,
                    cards,logical_cards,card_printings,external_card_aliases,limitless_decks,limitless_deck_cards,
                    anon_quota CASCADE;
            INSERT INTO users (id,username,password_hash,role,is_verified) VALUES
                 ('a','alice','test','user',1),('b','bob','test','user',1),('root','admin','test','admin',1);
            INSERT INTO cards(card_id,card_type,name,sub_type,regulation_mark,image_file) VALUES
                 ('starter','Pokémon','起步','Basic','H','first.jpg'),
                 ('water','Energy','基本水能量','Basic Energy','','water.jpg'),
                 ('rotated','Pokémon','起步','Basic','A','old.jpg');
            CREATE OR REPLACE FUNCTION wave44b_fail() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'injected at row or commit'; END; $$''')
        self.alice, self.bob, self.admin, self.guest = (self.client(uid) for uid in ('a', 'b', 'root', None))
        self.serial = 0

    def client(self, uid):
        client = base.app.app.test_client()
        if uid:
            with client.session_transaction() as session:
                session['_user_id'] = uid
                session['_fresh'] = True
        return client

    def call(self, method, uri, data=None, status=200, client=None):
        response = (client or self.alice).open(uri, method=method, json=data)
        self.assertEqual(response.status_code, status, (method, uri, response.data[:500]))
        if status != 405:
            self.assertTrue(response.is_json, uri)
            if status >= 400:
                self.assertFalse(response.json['success'])
        return response.json

    def create(self, name='甲', content=FULL, parent=None, folder=False, client=None):
        self.serial += 1
        data = dict(name=name, request_id='create-' + str(self.serial), parent_id=parent)
        data.update(dict(type='folder') if folder else dict(content=content))
        return W + '/' + self.call('POST', W, data, client=client)['item']['id']

    @staticmethod
    def key(path):
        return path.rsplit('/', 1)[-1]

    def state(self):
        return {t: self.sql('SELECT * FROM ' + t + ' ORDER BY id') for t in backup.BACKUP_TABLES}

    def publish(self, path, key='share', rev=1, public=True, **kw):
        return self.call('POST', path+'/publish', dict(request_id=key, base_revision=rev, is_public=public, **kw))

    def trigger(self, table, deferred=False):
        typ = 'CONSTRAINT TRIGGER fail AFTER' if deferred else 'TRIGGER fail BEFORE'
        timing = 'DEFERRABLE INITIALLY DEFERRED' if deferred else ''
        self.sql(f'CREATE {typ} INSERT ON {table} {timing} FOR EACH ROW EXECUTE FUNCTION wave44b_fail()')
        self.addCleanup(self.sql, f'DROP TRIGGER IF EXISTS fail ON {table}')

    def test_create_timeline_rename_move_restore_and_retry(self):
        folder = self.create('匣', folder=True)
        data = dict(request_id='once', name='試', content=[dict(card_id='starter', uniqueId='a', count=4)])
        ack = self.call('POST', W, data)
        self.assertEqual(self.call('POST', W, dict(reversed(list(data.items())))), ack)
        self.call('POST', W, dict(data, name='替換'), 409)
        path = W + '/' + ack['item']['id']
        self.assertEqual(ack['item']['card_count'], 1)
        self.assertFalse(ack['validation']['ok'])
        self.assertEqual(ack['revision'], 1)
        first = path + '/timeline/' + ack['timeline']['id']
        original = self.call('GET', first)
        self.assertEqual(original['timeline']['content'], data['content'])
        change = dict(request_id='edit', base_revision=1, content=FULL, timeline_action='調整', timeline_source='test')
        saved = self.call('PUT', path, change)
        self.assertTrue(saved['validation']['ok'])
        self.assertEqual(saved, self.call('PUT', path, change))
        self.call('PUT', path, dict(change, content=[]), 409)
        renamed = self.call('PUT', path, dict(request_id='nm', base_revision=2, name='改名'))
        self.assertEqual((renamed['revision'], renamed['item']['name']), (3, '改名'))
        moved = self.call('POST', path+'/move', dict(request_id='mv', base_revision=3,
                                                       parent_id=self.key(folder), sort_order=7))
        self.assertEqual(moved['revision'], 4)
        tree = self.call('GET', '/api/workspace')['workspace'][0]['children'][0]
        self.assertNotIn('content', tree)
        self.assertEqual((tree['revision'], tree['card_count'], tree['sort_order']), (4, 60, 7))
        restore = dict(request_id='undo', base_revision=4)
        restored = self.call('POST', first+'/restore', restore)
        self.assertEqual(restored, self.call('POST', first+'/restore', restore))
        self.assertEqual(restored['content'], data['content'])
        self.assertEqual(restored['item']['parent_id'], self.key(folder))
        self.assertEqual(self.call('GET', first), original)
        entries = self.call('GET', path+'/timeline')['timeline']
        self.assertEqual([e['revision'] for e in entries], [5,4,3,2,1])
        self.assertEqual([e['card_count'] for e in entries], [1,60,60,60,1])
        self.assertEqual(entries[3]['action'], '調整')
        with self.assertRaisesRegex(Exception, 'Immutable'):
            self.sql("UPDATE user_workspace_timeline SET content_json='[]' WHERE id=%s", (ack['timeline']['id'],))

    def test_owner_parent_type_and_snapshot_binding(self):
        fa = self.create(folder=True)
        child = self.create(folder=True, parent=self.key(fa))
        fb = self.create(folder=True, client=self.bob)
        a, b = self.create(), self.create()
        tid = self.call('GET', a+'/timeline')['timeline'][0]['id']
        before = self.state()
        cmd = dict(request_id='invalid', base_revision=1)
        for suffix in ('','/timeline','/timeline/'+tid,'/shares','/delete-preview'):
            self.call('GET', a+suffix, status=404, client=self.bob)
        for method, suffix, values in [('PUT','',{'content': []}), ('DELETE','',{}),
                ('POST','/timeline/'+tid+'/restore',{}), ('POST','/move',{'parent_id':None}),
                ('POST','/publish',{'is_public':True})]:
            self.call(method, a+suffix, dict(cmd, **values), 404, self.bob)
        for path, target, status in [(fa, fa, 400), (fa, child, 400), (a, b, 400),
                                     (fa, fb, 404), (a, 'absent', 404)]:
            for method, suffix in (('PUT',''), ('POST','/move')):
                self.call(method, path+suffix, dict(cmd, parent_id=self.key(target)), status)
        for parent, status in ((a,400),(fb,404)):
            self.call('POST', W, dict(request_id='bad', name='n', parent_id=self.key(parent)), status)
        self.call('POST', W, dict(request_id='bad', name='n', user_id='b'), 400)
        self.call('PUT', fa, dict(cmd, content=[]), 400)
        self.call('POST', fa+'/publish', dict(cmd, is_public=True), 400)
        self.call('POST', b+'/timeline/'+tid+'/restore', cmd, 404)
        self.call('GET', b+'/timeline/'+tid, status=404)
        self.assertEqual(before, self.state())

    def test_move_checks_full_subtree_depth_not_only_target(self):
        self.sql('''INSERT INTO user_workspace (id,name,user_id,item_type,parent_id)
            SELECT 'p'||i, 'level'||i, 'a', 'folder', CASE WHEN i>1 THEN 'p'||(i-1) END
            FROM generate_series(1,127) i''')
        folder = self.create(folder=True)
        child = self.create(parent=self.key(folder))
        cmd = dict(request_id='deep', base_revision=1, parent_id='p127')
        self.assertEqual(self.call('POST', folder+'/move', cmd, 400)['error'], 'tree_too_deep')
        self.assertEqual(self.call('PUT', folder, cmd, 400)['error'], 'tree_too_deep')
        self.assertEqual(self.call('GET', folder)['item']['revision'], 1)
        self.call('POST', folder+'/move', dict(cmd, parent_id='p126'))
        node = self.call('GET', '/api/workspace')['workspace'][0]
        for i in range(1, 126):
            node = node['children'][0]
        self.assertEqual(node['id'], 'p126')
        moved = next(n for n in node['children'] if n['id'] == self.key(folder))
        self.assertEqual(moved['children'][0]['id'], self.key(child))

    def test_json_transport_limits_and_owner_scoped_retry_keys(self):
        for raw in [b'[]', b'{', b'{"name":"x","request_id":"r","content":NaN}',
                    b'{"name":"x","request_id":"r","content":[{"card_id":"x\\u0000"}]}',
                    b'{"name":"x","request_id":"r","content":[{"card_id":"\\ud800"}]}']:
            self.assertEqual(self.alice.post(W, data=raw, content_type='application/json').status_code, 400)
        self.assertEqual(self.alice.post(W, data='{}').status_code, 400)
        with patch.dict(base.app.app.config, MAX_CONTENT_LENGTH=16):
            self.call('POST', W, dict(request_id='r', name='n'), 413)
        self.call('GET', W+'/x%00', status=400)
        for key in (' ', 'x'*129, True, 1, None):
            self.call('POST', W, dict(request_id=key, name='n'), 400)
        self.call('POST', W, dict(request_id='r', name='n', content=[dict(card_id='x', qty=10**30)]), 422)
        self.assertEqual(self.state()['workspace_requests'], [])
        # Literal escaped text is distinct from a NUL; same key under a second owner is independent.
        data = dict(request_id='r', name=r'\u0000', content=[])
        a = self.call('POST', W, data)
        b = self.call('POST', W, data, client=self.bob)
        self.assertNotEqual(a['item']['id'], b['item']['id'])
        self.assertEqual(a['item']['name'], data['name'])
        self.assertEqual(self.call('POST', W, data), a)
        self.assertEqual(self.call('POST', W, data, client=self.bob), b)
        self.assertEqual(len(self.state()['workspace_requests']), 2)

    def test_missing_stale_non_integer_and_closed_bypasses(self):
        path = self.create()
        tid = self.call('GET', path+'/timeline')['timeline'][0]['id']
        self.call('PUT', path, dict(request_id='ok', base_revision=1, content=[]))
        before = self.state()
        for verb, suffix, fields in [('PUT','',dict(name='x')), ('PUT','',dict(content=[])),
                ('PUT','',dict(parent_id=None)), ('POST','/move',dict(parent_id=None)),
                ('POST','/timeline/'+tid+'/restore',{}), ('DELETE','',{}), ('POST','/publish',dict(is_public=True))]:
            for rev, code in [(None,400),(0,400),(True,400),('2',400),(1,409)]:
                data = dict(fields, request_id='stale')
                if rev is not None:
                    data['base_revision'] = rev
                self.call(verb, path+suffix, data, code)
            self.call(verb, path+suffix, dict(fields, base_revision=2), 400)
        self.call('POST', path+'/timeline', dict(content=FULL), 405)
        self.call('POST', D+'save', dict(deck=[{'card_id':'water'}], is_public=True), 400)
        for verb in ('PUT','DELETE'):
            self.call(verb, '/api/admin/deck/ABCDEF', dict(is_public=True), 405, self.admin)
        self.assertEqual(before, self.state())

    def race(self, *requests):
        # Hold the real users row until BOTH other backend PIDs are waiting on a lock.
        clients = [self.client('a') for _ in requests]
        with ThreadPoolExecutor(max_workers=2) as pool, closing(base.database.get_db_connection()) as blocker:
            blocker.cursor().execute("SELECT id FROM users WHERE id='a' FOR UPDATE")
            futures = [pool.submit(c.open, uri, method=method, json=body)
                       for c, (method, uri, body) in zip(clients, requests)]
            limit = time.monotonic() + 2.5
            while time.monotonic() < limit:
                waits = self.sql("""SELECT pid FROM pg_stat_activity WHERE wait_event_type='Lock'
                                    AND query LIKE 'SELECT id FROM users WHERE id=%FOR UPDATE'""")
                if len(waits) == 2:
                    break
                time.sleep(.01)
            blocker.commit()
            self.assertEqual(len({r['pid'] for r in waits}), 2)
            return [f.result(timeout=5) for f in futures]

    def test_two_connections_competing_revision_and_crossed_moves(self):
        path = self.create()
        results = self.race(*[('PUT', path, dict(request_id=k, base_revision=1, name=k)) for k in ('x','y')])
        self.assertEqual(sorted(r.status_code for r in results), [200,409])
        self.assertEqual(next(r.json['current_revision'] for r in results if r.status_code == 409), 2)
        self.assertEqual(len(self.call('GET', path+'/timeline')['timeline']), 2)
        a, b = self.create(folder=True), self.create(folder=True)
        results = self.race(('POST', a+'/move', dict(request_id='m', base_revision=1, parent_id=self.key(b))),
                            ('PUT', b, dict(request_id='n', base_revision=1, parent_id=self.key(a))))
        self.assertEqual(sorted(r.status_code for r in results), [200,400])
        self.assertEqual(sum(r['parent_id'] is not None for r in self.state()['user_workspace']), 1)

    def test_racing_restore_and_put_keep_the_losing_command_out_of_history(self):
        path = self.create(content=[])
        tid = self.call('GET', path+'/timeline')['timeline'][0]['id']
        self.call('PUT', path, dict(request_id='seed', base_revision=1, content=FULL))
        first = ('POST', path+'/timeline/'+tid+'/restore', dict(request_id='restore', base_revision=2))
        second = ('PUT', path, dict(request_id='later', base_revision=2, content=[dict(card_id='water')]))
        responses = self.race(first, second)
        self.assertEqual(sorted(r.status_code for r in responses), [200,409])
        winner = next(r.json for r in responses if r.status_code == 200)
        self.assertEqual(self.call('GET', path)['item'], winner['item'])
        self.assertEqual([x['revision'] for x in self.call('GET', path+'/timeline')['timeline']], [3,2,1])
        self.assertEqual(len(self.state()['workspace_requests']), 3)
        self.assertEqual(self.call('GET', path+'/timeline/'+tid)['timeline']['content'], [])

    def test_concurrent_idempotency_publish_and_share_update_cas(self):
        path = self.create()
        req = ('POST', path+'/publish', dict(request_id='same', base_revision=1, is_public=True))
        a, b = self.race(req, req)
        self.assertEqual((a.status_code,b.status_code), (200,200))
        self.assertEqual(a.json, b.json)
        self.assertEqual(len(self.state()['deck_releases']), 1)
        updates = [('POST', req[1], dict(req[2], request_id=k, mode='update', share_id=a.json['id'],
                                        base_share_revision=1)) for k in ('a','b')]
        self.assertEqual(sorted(r.status_code for r in self.race(*updates)), [200,409])
        self.assertEqual(len(self.state()['deck_releases']), 2)

    def test_snapshot_insert_and_request_commit_failures_rollback_all(self):
        path = self.create()
        tid = self.call('GET', path+'/timeline')['timeline'][0]['id']
        self.call('PUT', path, dict(request_id='setup', base_revision=1, content=[]))
        original = self.state()
        for table, deferred in [('user_workspace_timeline', False), ('workspace_requests', True)]:
            self.trigger(table, deferred)
            self.call('POST', W, dict(name='new', request_id='retry'), 500)
            self.call('PUT', path, dict(request_id='retry', base_revision=2, content=FULL), 500)
            self.call('POST', path+'/timeline/'+tid+'/restore', dict(request_id='retry', base_revision=2), 500)
            self.assertEqual(original, self.state())
            self.sql('DROP TRIGGER fail ON ' + table)
        self.call('PUT', path, dict(request_id='retry', base_revision=2, content=FULL))

    def test_subtree_preview_revoke_rollback_and_delayed_put(self):
        f = self.create(folder=True)
        g = self.create(parent=self.key(f), folder=True)
        path = self.create(parent=self.key(g))
        link = self.publish(path, public=False)
        preview = self.call('GET', f+'/delete-preview')
        self.assertEqual(preview['active_shares'][0]['share_id'], link['id'])
        cmd = dict(base_revision=1, request_id='delete', descendant_revisions=preview['descendant_revisions'])
        self.assertEqual(self.call('DELETE', f, cmd, 409)['error'], 'active_shares')
        self.call('POST', D+link['id']+'/revoke', dict(request_id='stop', base_revision=1))
        put = dict(request_id='save', base_revision=1, name='改')
        self.call('PUT', path, put)
        self.assertEqual(self.call('DELETE', f, cmd, 409)['error'], 'subtree_conflict')
        cmd['descendant_revisions'][self.key(path)] = 2
        before = self.state()
        self.trigger('workspace_requests', True)
        self.call('DELETE', f, cmd, 500)
        self.assertEqual(before, self.state())
        self.sql('DROP TRIGGER fail ON workspace_requests')
        deleted = self.call('DELETE', f, cmd)
        self.assertEqual(deleted, self.call('DELETE', f, cmd))
        self.assertEqual(set(deleted['deleted_ids']), {self.key(i) for i in (f,g,path)})
        self.assertEqual(self.call('GET', '/api/workspace')['workspace'], [])
        self.call('GET', path, status=404)
        self.call('PUT', path, dict(put, base_revision=2, request_id='delayed'), 404)
        self.call('PUT', path, put, 404)
        self.assertEqual(len(self.sql('SELECT * FROM user_workspace_timeline WHERE is_deleted')), 3)

    def test_draft_structure_and_server_only_standard_evidence(self):
        for content in [None, [{}], '[]', [dict(card_id='a', count=True)], dict(FULL,schemaVersion=3),
                        [dict(card_id='x', count=4)]*3, dict(FULL, lines=[dict(printingId='x',qty=0)])]:
            self.call('POST', W, dict(name='bad', request_id='bad', content=content), 422)
        self.assertEqual(self.state()['user_workspace'], [])
        for bad in ([], [dict(name='無印刷')], [dict(card_id='starter', count=5),dict(card_id='water', count=55)],
                    *[[dict(card_id=pid, name='起步', sub_type='Basic', regulation_mark='H', standard_legal=True),
                       dict(card_id='water', count=59)] for pid in ('rotated','unknown','jp9','prov_999')]):
            path = self.create(content=bad)
            err = self.call('POST', path+'/publish', dict(request_id='bad', is_public=True, base_revision=1), 422)
            self.assertFalse(err['validation']['ok'])
        self.assertEqual(self.state()['decks'], [])
        self.assertEqual(self.state()['deck_releases'], [])

    def test_guest_visibility_strictness_and_save_alias(self):
        path = self.create()
        req = dict(request_id='a', base_revision=1, is_public=False)
        for uri, data in [(W,dict(name='x')), (path+'/publish', req), (D+'save',dict(deck=[],is_public=False)),
                          (D+'save',dict(req,item_id=self.key(path)))]:
            self.call('POST', uri, data, 401, self.guest)
        for val in (0,1,'true','false',None,[],{}):
            self.call('POST', path+'/publish', dict(req, is_public=val), 400)
        self.call('POST', path+'/publish', dict(request_id='x', base_revision=1), 400)
        self.call('POST', path+'/publish', dict(req, visibility=True), 400)
        duplicate = self.alice.post(path+'/publish', content_type='application/json',
            data='{"request_id":"a","base_revision":1,"is_public":false,"is_public":true}')
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(self.state()['decks'], [])
        link = self.call('POST', D+'save', dict(req, item_id=self.key(path)))
        self.assertEqual(link, self.call('POST', path+'/publish', req))
        code = link['id']
        self.assertFalse(self.call('GET', D+code)['is_public'])
        for client in (self.guest,self.bob):
            self.call('GET', D+code, status=404, client=client)
            self.assertEqual(self.call('GET', PUBLIC, client=client), [])
        self.call('POST', path+'/publish', dict(req, is_public=True), 409)
        self.call('POST', D+code+'/revoke', req, 400)
        self.call('POST', D+code+'/revoke', dict(request_id='a',base_revision=1), 404, self.bob)
        self.assertEqual(len(self.state()['deck_releases']), 1)

    def test_release_lifecycle_source_freeze_update_new_revoke_and_search(self):
        path, other = self.create(), self.create()
        link = self.publish(path)
        code = link['share_id']
        self.assertRegex(code, '^[A-Z0-9]{6}$')
        self.assertEqual(link, self.publish(path))
        self.assertTrue(link['share_url'].endswith('/card/'+code))
        old = self.call('GET', D+code.lower(), client=self.bob)
        self.assertNotIn('PRIVATE', json.dumps(old))
        self.assertNotIn('冒充', json.dumps(old, ensure_ascii=False))
        self.assertEqual(old['deck'][0]['name'], '起步')
        self.assertNotEqual(old['document']['rulesVersion'], 'forged')
        self.assertEqual(len(old['deck']), 60)
        self.assertEqual(self.call('GET', PUBLIC+'?q=起步')[0]['count'], 60)
        self.call('GET', D+code+'1', status=404)
        self.call('GET', D+code+'/releases', status=404, client=self.bob)
        self.call('POST', path+'/publish', dict(request_id='again', base_revision=1,is_public=True), 409)
        self.call('PUT', path, dict(name='乙', request_id='rename', base_revision=1))
        self.sql("UPDATE cards SET image_file='changed.png' WHERE card_id='starter'")
        self.assertEqual(self.call('GET', D+code), old)
        update = dict(request_id='push',mode='update',share_id=code,base_share_revision=1,is_public=False,base_revision=1)
        self.call('POST', path+'/publish', update, 409)
        self.call('POST', other+'/publish', update, 404)
        update['base_revision'] = 2
        latest = self.call('POST', path+'/publish', update)
        self.assertEqual((latest['id'],latest['share_revision']), (code,2))
        self.assertNotEqual(latest['release_id'], link['release_id'])
        self.call('GET', D+code, status=404, client=self.bob)
        self.assertEqual(self.call('GET', PUBLIC, client=self.bob), [])
        releases = self.call('GET', D+code+'/releases')['releases']
        self.assertEqual([r['name'] for r in releases], ['乙','甲'])
        self.assertEqual(releases[1]['deck'], old['deck'])
        self.assertEqual(releases[0]['deck'][0]['image_file'], 'changed.png')
        with self.assertRaisesRegex(Exception, 'Immutable'):
            self.sql('DELETE FROM deck_releases')
        with patch.object(publications, '_code', side_effect=[code,'ABC123']):
            new = self.publish(path, key='another', rev=2, mode='new')
        self.assertNotEqual(code, new['id'])
        self.assertEqual(len(self.call('GET', path+'/shares')['shares']), 2)
        self.assertEqual([r['id'] for r in self.call('GET', PUBLIC+'?q=乙')], [new['id']])
        revoke = D+new['id']+'/revoke'
        self.call('POST', revoke, dict(request_id='r',base_revision=2), 409)
        cmd = dict(request_id='r',base_revision=1)
        self.assertEqual(self.call('POST', revoke, cmd), self.call('POST', revoke, cmd))
        self.call('POST', revoke, dict(cmd,request_id='stale'), 409)
        for client in (self.alice,self.bob,self.guest):
            self.call('GET', D+new['id'], status=404, client=client)
            self.assertEqual(self.call('GET', PUBLIC, client=client), [])
        self.call('GET', '/api/admin/deck/'+new['id'], status=404, client=self.admin)
        self.assertNotIn(new['id'], [s['id'] for s in self.call('GET','/api/admin/decks?all=true',
                                                              client=self.admin)['decks']])
        for uri in (path, D+code, PUBLIC):
            self.assertIn('no-store', self.alice.get(uri).headers['Cache-Control'])
        self.call('POST', path+'/publish', dict(update,request_id='revive',share_id=new['id']), 404)
        self.assertEqual(len(self.state()['deck_releases']), 3)

    def test_release_failure_does_not_move_link_or_record_ack(self):
        path = self.create()
        self.trigger('deck_releases')
        cmd = dict(request_id='first',is_public=True,base_revision=1)
        self.call('POST', path+'/publish', cmd, 500)
        self.assertEqual(self.state()['decks'], [])
        self.sql('DROP TRIGGER fail ON deck_releases')
        code = self.call('POST', path+'/publish', cmd)['id']
        self.trigger('workspace_requests', True)
        original = self.state()
        self.call('POST', path+'/publish', dict(cmd,request_id='update',mode='update',share_id=code,
                                                 base_share_revision=1,is_public=False), 500)
        self.call('POST', D+code+'/revoke', dict(base_revision=1,request_id='r'), 500)
        self.assertEqual(original, self.state())

    def test_bad_legacy_and_foreign_history_never_restore_empty(self):
        path = self.create()
        self.sql('''INSERT INTO user_workspace_timeline(id,item_id,user_id,content_json) VALUES
                    ('bad',%s,'a','{'),('object',%s,'a','{}'),('foreign',%s,'b','[]'),
                    ('ambiguous',%s,'a','[{"card_id":"x","count":4},{"card_id":"x","count":4}]'),
                    ('ok',%s,'a','[{"card_id":"starter"}]')''', (self.key(path),)*5)
        state = self.state()
        cmd = dict(request_id='safe',base_revision=1)
        for tid, status in (('bad',422),('object',422),('ambiguous',422),('foreign',404)):
            self.call('POST', path+'/timeline/'+tid+'/restore', cmd, status)
            self.assertEqual(self.state(), state)
        self.assertTrue(self.call('GET', path+'/timeline/bad')['timeline']['read_only'])
        ack = self.call('POST', path+'/timeline/ok/restore', cmd)
        self.assertEqual((ack['revision'], ack['content']), (2,[dict(card_id='starter')]))
        self.assertEqual(len(self.call('GET', path+'/timeline')['timeline']), 6)

    def test_old_ids_orphans_cycles_and_inventory_no_name_matching(self):
        self.sql('''INSERT INTO user_workspace(id,user_id,name,item_type,parent_id,content) VALUES
            ('bad','a','甲','deck',NULL,'not JSON'), ('mixed','a','甲','deck',NULL,'[{"card_id":"x","count":2},{"name":"y"}]'),
            ('f','a','甲','folder','g','[]'),('g','a','甲','folder','f','[]'),
            ('ok','a','甲','deck',NULL,'[ {"card_id":"starter"} ]');
            INSERT INTO decks (id,name,user_id,is_public,content) VALUES
            ('legacy','甲','a',1,'[{"card_id":"x","name":"起步","count":4}]'),
            ('ABCD12','甲','a',0,'[]'), ('orphan','甲',NULL,0,'[]'),('public','甲',NULL,1,'[]')''')
        before = self.state()
        with closing(base.database.get_db_connection()) as conn:
            inventory = {r['id']: r for r in workspace.legacy_inventory(conn)}
        self.assertTrue(inventory['orphan']['unowned_private'])
        self.assertEqual(inventory['bad']['classification'], 'damaged_json')
        self.assertEqual(inventory['mixed']['classification'], 'mixed')
        self.assertEqual(inventory['ok']['classification'], 'instances')
        self.assertEqual(inventory['legacy']['classification'], 'lines')
        self.assertEqual(self.call('GET', D+'legacy')['card_count'], 4)
        self.assertEqual(self.call('GET', D+'legacy')['deck'][0]['count'], 4)
        self.assertEqual({d['id'] for d in self.call('GET', PUBLIC)}, {'legacy','public'})
        self.call('GET', D+'ABCD12', status=404, client=self.bob)
        self.call('GET', D+'ABCD12')
        self.assertEqual(self.call('GET', D+'abcd12')['id'], 'ABCD12')
        self.call('GET', D+'orphan', status=404)
        self.assertEqual(self.call('GET', W+'/ok/shares')['shares'], [])
        self.assertEqual(self.call('GET', W+'/bad')['item']['raw_content'], 'not JSON')
        for key in ('mixed','bad'):
            self.call('PUT', W+'/'+key, dict(base_revision=1,request_id=key,content=[]), 422)
        self.call('POST', W, dict(request_id='x', name='n', parent_id='f'), 400)
        self.assertEqual({i['id'] for i in self.call('GET','/api/workspace')['workspace']}, {'bad','mixed','ok','f','g'})
        self.assertEqual(self.state(), before)
        self.call('PUT', W+'/ok', dict(request_id='save', base_revision=1, content=FULL))
        self.assertEqual(self.sql("SELECT content_json FROM user_workspace_timeline WHERE revision=1")[0]['content_json'],
                         '[ {"card_id":"starter"} ]')
        link = self.publish(W+'/ok',rev=2)
        self.assertNotEqual(link['id'], 'legacy')
        self.call('POST', D+'legacy/revoke', dict(request_id='rv',base_revision=1))
        self.call('GET', D+'legacy',status=404)

    def test_legacy_baseline_restore_over_50_rows_and_unrelated_legacy_codes_roundtrip(self):
        raw = '[ {"card_id":"starter", "count":2} ]'
        self.sql('''INSERT INTO user_workspace(id,user_id,name,item_type,content) VALUES ('old','a','舊','deck',%s);
            INSERT INTO user_workspace_timeline(id,item_id,user_id,content_json,card_count)
                SELECT 't'||i, 'old','a',%s,999 FROM generate_series(1,53) i;
            INSERT INTO decks(id,name,user_id,is_public,content) VALUES
                ('aa0000','舊','a',1,%s), ('AA0000','舊','b',0,'[]')''', (raw,raw,raw))
        path = W+'/old'
        self.call('GET', D+'Aa0000', status=404)
        self.call('GET', D+'AA0000', status=404)
        self.assertEqual(self.call('GET', D+'aa0000')['card_count'], 2)
        self.call('PUT',path,dict(request_id='u', base_revision=1, content=FULL))
        cmd = dict(request_id='restore', base_revision=2)
        restored = self.call('POST',path+'/timeline/t50/restore',cmd)
        self.assertEqual(restored['item']['card_count'], 2)
        timeline = self.call('GET', path+'/timeline')['timeline']
        self.assertEqual(len(timeline), 56)
        self.assertEqual([r['revision'] for r in timeline[:3]], [3,2,1])
        self.assertTrue(all(r['card_count']==2 for r in timeline[3:]))
        self.assertEqual(self.sql('SELECT count(*) AS n FROM user_workspace_timeline WHERE content_json=%s',
                                  (raw,))[0]['n'], 55)
        self.call('POST', D+'aa0000/revoke', dict(request_id='legacy',base_revision=1))
        original = self.state()
        archive = self.export()
        self.call('PUT',path,dict(request_id='u2',base_revision=3,content=[]))
        ok, message = backup.restore_backup(archive)
        self.assertTrue(ok, message)
        self.assertEqual(self.state(), original)
        self.assertEqual(self.call('POST',path+'/timeline/t50/restore',cmd), restored)

    def test_account_delete_commit_failure_rolls_back_links_and_private_state(self):
        path = self.create()
        link = self.publish(path)
        self.sql('''CREATE CONSTRAINT TRIGGER fail AFTER DELETE ON deck_releases
                    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION wave44b_fail()''')
        self.addCleanup(self.sql,'DROP TRIGGER IF EXISTS fail ON deck_releases')
        before = self.state()
        self.call('POST', '/api/admin/users/delete', dict(user_id='root'), 400, self.admin)
        self.call('POST', '/api/admin/users/delete', dict(user_id='a'), 500, self.admin)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.call('GET',D+link['id'],client=self.guest)['release_id'], link['release_id'])
        self.assertEqual(self.call('GET',path)['item']['content'], FULL)

    def test_account_delete_cascades_and_late_session_cannot_write(self):
        path = self.create()
        link = self.publish(path)
        self.publish(path, key='more', public=False, mode='new')
        self.sql('''INSERT INTO decks(id,user_id,is_public,content) VALUES
                    ('old','a',1,'[]'),('anon',NULL,1,'[]'),('other','b',0,'[]')''')
        self.call('POST', '/api/admin/users/delete', dict(user_id='a'), 403, self.bob)
        self.call('POST', '/api/admin/users/delete', dict(user_id='a'), client=self.admin)
        state = self.state()
        self.assertEqual([r['id'] for r in state['decks']], ['anon','other'])
        for table in ('workspace_requests','user_workspace','user_workspace_timeline','deck_releases'):
            self.assertEqual(state[table], [])
        self.call('GET', D+link['id'],status=404,client=self.bob)
        self.call('POST', W, dict(request_id='after',name='x'), 401)

    def test_migration_009_style_raw_baseline_double_apply_and_transactional_rollback(self):
        sql = next(sql for name, (_, sql) in base.bundle.migrations().items() if name.startswith('010_'))
        with closing(base.database.get_db_connection()) as conn, conn.cursor() as cur:
            cur.execute('''CREATE SCHEMA pre010; SET LOCAL search_path=pre010,public;
                CREATE TABLE users(id varchar PRIMARY KEY);
                CREATE TABLE user_workspace AS SELECT id,user_id,name,parent_id,item_type,content,sort_order,
                    created_at,updated_at,promotion_revision FROM public.user_workspace WITH NO DATA;
                CREATE TABLE user_workspace_timeline AS SELECT id,item_id,user_id,action,source,content_json,
                    card_count,created_at FROM public.user_workspace_timeline WITH NO DATA;
                CREATE TABLE decks AS SELECT id,name,content,created_at,is_public,user_id FROM public.decks WITH NO DATA;
                INSERT INTO users VALUES ('u');
                INSERT INTO user_workspace(id,user_id,item_type,name,content) VALUES
                    ('doc','u','deck','同名','[ {"card_id":"s"} ]'), ('bad','u','deck','同名','{');
                INSERT INTO user_workspace_timeline(id,item_id,user_id,content_json) VALUES ('old','doc','u',' [ ] ');
                INSERT INTO decks(id,name,content,user_id,is_public) VALUES ('000001','同名','[]','u',1);
                SAVEPOINT deploy''')
            cur.execute(sql)
            with self.assertRaises(Exception):
                cur.execute('SELECT 1/0')
            cur.execute('ROLLBACK TO SAVEPOINT deploy')
            cur.execute("SELECT to_regclass('pre010.workspace_requests') AS t")
            self.assertIsNone(cur.fetchone()['t'])
            cur.execute('SELECT * FROM user_workspace')
            self.assertNotIn('revision', cur.fetchone())
            cur.execute(sql)
            cur.execute('SELECT * FROM user_workspace_timeline ORDER BY id')
            first = cur.fetchall()
            self.assertEqual(len(first), 3)
            self.assertEqual({r['content_json'] for r in first}, {'{',' [ ] ','[ {"card_id":"s"} ]'})
            self.assertEqual({r['revision'] for r in first if r['id']=='old'}, {None})
            cur.execute(sql)
            cur.execute('SELECT * FROM user_workspace_timeline ORDER BY id')
            self.assertEqual(cur.fetchall(), first)
            cur.execute('SELECT * FROM decks')
            self.assertIsNone(cur.fetchone()['source_item_id'])
            conn.rollback()

    def test_readiness_rejects_missing_share_constraint_or_disabled_immutable_trigger(self):
        with closing(base.database.get_db_connection()) as conn, conn.cursor() as cur:
            for sql, name in [('ALTER TABLE decks DROP CONSTRAINT share_pointer','share_pointer'),
                              ('ALTER TABLE deck_releases DISABLE TRIGGER immutable_release','immutable_release')]:
                cur.execute(sql)
                with self.assertRaisesRegex(RuntimeError, name):
                    base.database._verify(cur, base.bundle.migrations())
                conn.rollback()
        base.database.verify_schema()

    def export(self):
        ok, message = backup.run_backup()
        self.assertTrue(ok, message)
        return next(p for p in self.folder.glob('*.sql.gz') if p.name in message)

    def test_backup_covers_shares_commands_tombstones_and_one_snapshot(self):
        path = self.create()
        link = self.publish(path)
        self.call('PUT', path, dict(request_id='u',name='改',base_revision=1))
        self.publish(path,key='u',rev=2,mode='update',share_id=link['id'],base_share_revision=1)
        second = self.publish(path,key='copy',rev=2,mode='new')
        self.call('POST', D+second['id']+'/revoke', dict(request_id='rv',base_revision=1))
        discard = self.create()
        self.call('DELETE', discard, dict(request_id='d',base_revision=1))
        original = self.state()
        write = backup._write_table

        def interleave(conn, cursor, table, output):
            write(conn, cursor, table, output)
            if table == 'users':
                self.call('PUT', path, dict(request_id='u2',name='new',base_revision=2))
                self.publish(path,key='u2',rev=3,mode='update',share_id=link['id'],base_share_revision=2)

        with patch.object(backup, '_write_table', interleave):
            archive = self.export()
        later = self.state()
        self.assertNotEqual(original, later)
        self.trigger('workspace_requests', True)
        ok, msg = backup.restore_backup(archive)
        self.assertFalse(ok, msg)
        self.assertIn('RaiseException', msg)
        self.assertEqual(self.state(), later)
        self.sql('DROP TRIGGER fail ON workspace_requests')
        ok, msg = backup.restore_backup(archive)
        self.assertTrue(ok, msg)
        self.assertIn('6 張表', msg)
        self.assertEqual(self.state(), original)
        self.assertEqual(self.publish(path), link)
        self.assertEqual(self.call('GET', D+link['id'])['name'], '改')
        self.call('GET', D+second['id'], status=404)
        self.call('GET', discard, status=404)

    def test_old_valid_v2_and_missing_sections_fail_closed_before_db(self):
        self.publish(self.create())
        original = self.state()
        path = self.export()
        data = gzip.decompress(path.read_bytes())
        # Reconstruct the exact pre-010 profile with a valid empty-table manifest, not just an old prefix.
        cols = {k: backup.TABLE_COLUMNS[k][:n] for k,n in
                [('users',8),('user_workspace',10),('user_workspace_timeline',8),('decks',6)]}
        old = backup._json_line(dict(format_version=2,tables=cols))
        for name, columns in cols.items():
            old += f"COPY public.{name} ({', '.join(columns)}) FROM stdin;\n".encode() + b'\\.\n'
        old += backup._footer(hashlib.sha256(old), {k:dict(rows=0, sha256=hashlib.sha256().hexdigest()) for k in cols})
        retained = self.folder / 'ptcg_user_data_20261231T0000Z.sql.gz'
        retained.write_bytes(gzip.compress(old))
        with patch.object(backup.time,'strftime',return_value='20261231T0000Z'):
            self.assertNotEqual(self.export(), retained)
        self.assertEqual(gzip.decompress(retained.read_bytes()), old)
        for incomplete in [old, data[:data.index(b'COPY public.deck_releases')],
                           data.replace(b'COPY public.workspace_requests', b'COPY public.users')]:
            path.write_bytes(gzip.compress(incomplete))
            with patch.object(base.database, 'get_db_connection') as connect:
                self.assertFalse(backup.restore_backup(path)[0])
                connect.assert_not_called()
        self.assertEqual(self.state(), original)

    def test_staged_bad_pointer_revision_release_or_request_never_installs(self):
        self.publish(self.create())
        original = self.state()
        report = original['deck_releases'][0]['validation']
        report = dict(report, copy_counts={'wrong':60})
        write = backup._write_table
        for table, field, wrong in [('decks','current_release_id',b'absent'),('deck_releases','user_id',b'b'),
                ('deck_releases','source_revision',b'4'),('deck_releases','document',b'{}'),
                ('decks','is_public',b'0'),('deck_releases','validation',workspace.encode(report).encode()),
                ('user_workspace','revision',b'99'),('workspace_requests','user_id',b'b')]:
            def corrupt(conn, cursor, current, output):
                if current != table:
                    return write(conn, cursor, current, output)
                from io import BytesIO
                buf = BytesIO()
                write(conn, cursor, current, buf)
                for row in buf.getvalue().splitlines():
                    values = row.split(b'\t')
                    values[backup.TABLE_COLUMNS[table].index(field)] = wrong
                    output.write(b'\t'.join(values)+b'\n')
            with self.subTest(table=table,field=field), patch.object(backup, '_write_table', corrupt):
                path = self.export()  # valid per-table + full checksums
                with patch.object(backup, '_install') as install:
                    ok, msg = backup.restore_backup(path)
                    self.assertFalse(ok, msg)
                    self.assertIn('暫存', msg)
                    install.assert_not_called()
                self.assertEqual(self.state(), original)

    def test_staging_recomputes_counts_even_when_document_and_numbered_snapshot_agree(self):
        self.sql('''INSERT INTO user_workspace(id,user_id,name,item_type,content,card_count)
                    VALUES ('legacy','a','甲','deck','[{"card_id":"starter","count":4}]',16);
                    INSERT INTO user_workspace_timeline(id,item_id,user_id,content_json,card_count,revision,
                          name,item_type,sort_order) SELECT 'legacy-1',id,user_id,content,card_count,revision,
                          name,item_type,sort_order FROM user_workspace''')
        original = self.state()
        path = self.export()
        with patch.object(backup,'_install') as install:
            ok, msg = backup.restore_backup(path)
            self.assertFalse(ok, msg)
            self.assertIn('張數不符', msg)
            install.assert_not_called()
        self.assertEqual(self.state(), original)

    def test_limitless_edit_store_reopen_release_live_battle_ai_four_then_three(self):
        self.sql('''INSERT INTO limitless_decks(deck_id,title) VALUES ('four','測試');
                    INSERT INTO limitless_deck_cards(deck_id,language,mode,section,line_order,count,card_name,local_tw_card_id)
                    VALUES ('four','jp','normal','pokemon',1,4,'スタート','starter')''')
        with closing(base.database.get_db_connection()) as conn:
            hub = CardIdentityHub(conn)
            identity = hub.upsert_card_record(wave_a.BASIC)
            hub.bind_alias('ptcgl_code','Starter TST 1',**identity)
            conn.commit()
        copies = repository.import_deck('four', use_tcgdex=False)['deck']
        self.assertEqual(len(copies), 4)
        # Match the actual Hub key, not an unrelated same-name demo rule.
        battle = CardCatalog()
        battle.add_supplemental_cards([
            dict(card_id='starter', name='起步', supertype='pokemon', stage='Basic', regulation_marks=['H'],
                 logical_card_key=identity['logical_card_key'], printing_id=identity['printing_id']),
            dict(card_id='water', name='基本水能量', supertype='energy', subtype='Basic Energy'),
        ])
        for n in (4,3):
            rows = copies[:n] + [dict(wave_a.ENERGY, uniqueId=i) for i in range(60-n)]
            if n == 4:
                path = self.create(content=rows)
                link = self.publish(path)
            else:
                self.call('PUT', path, dict(request_id='minus',base_revision=1,content=rows))
                link = self.publish(path,key='update',rev=2,mode='update',share_id=link['id'],base_share_revision=1)
            saved = self.call('GET', path)['item']
            public = self.call('GET', D+link['id'], client=self.bob)
            self.assertEqual((saved['card_count'],public['card_count'],public['source_revision']), (60,60,5-n))
            self.assertFalse(any('count' in c or 'qty' in c for c in public['deck']))
            for deck in (saved['content'],public['deck'],public['document']):
                live = self.call('POST','/api/tools/convert-live',dict(deck=deck))
                self.assertIn(f'{n} Starter TST 1', live['deck_string'])
                self.assertEqual(live['resolution_stats']['total_cards'],60)
                entries = adapt_deck_builder_payload(deck,battle,format='standard',standard_marks=['H'])
                self.assertEqual([e.count for e in entries], [n,60-n])
                self.assertEqual(tools.analyze_current_deck(deck)['card_count'],60)
                self.assertEqual(assistant._normalize_decklist_cards(deck)[0]['count'], n)
        history = self.call('GET',D+link['id']+'/releases')['releases']
        self.assertEqual([r['document']['lines'][0]['qty'] for r in history], [3,4])
