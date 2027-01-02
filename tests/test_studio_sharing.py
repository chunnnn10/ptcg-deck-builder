"""Sharing HTTP contracts on a disposable, Unix-socket-only PostgreSQL 16."""
import unittest
from unittest.mock import patch

import test_phase4_4b_documents as docs


setUpModule = docs.setUpModule


class StudioSharingTests(unittest.TestCase):
    sql = docs.DocumentTests.sql
    client = docs.DocumentTests.client
    setUp = docs.DocumentTests.setUp
    call = docs.DocumentTests.call
    create = docs.DocumentTests.create
    publish = docs.DocumentTests.publish

    @classmethod
    def setUpClass(cls):
        docs.DocumentTests.setUpClass.__func__(cls)

    def test_private_snapshot_cannot_be_reached_from_a_later_public_link(self):
        path = self.create(name='私人初稿')
        first = self.publish(path, public=False)
        url = docs.D + first['share_id']
        self.call('GET', url, status=404, client=self.guest)
        self.call('PUT', path, dict(request_id='name', name='公開定稿', base_revision=1))
        second = self.publish(path, key='update', rev=2, mode='update', share_id=first['share_id'], base_share_revision=1)
        # Replay acknowledges the first command, not the live link.
        self.assertEqual(first, self.publish(path, public=False))
        h = self.call('GET', url + '/releases')
        self.assertTrue(h['is_public'])
        self.assertFalse(h['legacy'])
        self.assertEqual(h['release_id'], second['release_id'])
        self.assertEqual([r['name'] for r in h['releases']], ['公開定稿', '私人初稿'])
        self.assertNotIn('PRIVATE', str(h))
        self.assertNotIn('冒充', str(h))
        for client in (self.bob, self.admin):
            self.call('GET', url + '/releases', status=404, client=client)
        self.assertEqual(self.alice.get(url + '/releases', headers={'X-Workspace-Account':'b'}).status_code, 401)
        public = self.call('GET', url, client=self.guest)
        self.assertEqual(public['name'], '公開定稿')
        self.assertNotIn('私人初稿', str(public))
        self.assertNotIn('releases', public)
        # Public search must also use the immutable release, not stale text.
        self.sql("UPDATE decks SET name='私人初稿', content='[]' WHERE id=%s", (first['share_id'],))
        self.assertEqual(self.call('GET', docs.PUBLIC+'?q=私人初稿', client=self.guest), [])
        self.assertEqual(self.call('GET', docs.PUBLIC+'?q=公開定稿', client=self.guest)[0]['name'], '公開定稿')
        # FKs alone don't prevent an older release of the same code being selected.
        self.sql('UPDATE decks SET current_release_id=%s WHERE id=%s', (first['release_id'], first['share_id']))
        self.call('GET', url, status=404, client=self.bob)
        self.assertEqual(self.call('GET', docs.PUBLIC, client=self.guest), [])

    def test_legacy_lookup_is_verbatim_owner_only_and_still_revocable_if_damaged(self):
        self.sql('''INSERT INTO decks(id,user_id,name,is_public,content) VALUES
            ('Long-Old-Code','a','舊文件',0,'[{"card_id":"starter","name":"起步","qty":3,"note":"PRIVATE"}]'),
            ('broken-id','a','損壞文件',1,'broken')''')
        url = docs.D + 'Long-Old-Code'
        self.call('GET', url.lower()+'/releases', status=404)
        self.call('GET', url+'/releases', status=404, client=self.bob)
        h = self.call('GET', url+'/releases')
        self.assertFalse(h['is_public'])
        self.assertTrue(h['legacy'])
        self.assertEqual(h['releases'], [])
        self.assertEqual(h['legacy_deck'], [dict(name='起步', printingId='starter', qty=3)])
        self.assertNotIn('PRIVATE', str(h))
        url = docs.D + 'broken-id'
        h = self.call('GET', url+'/releases')
        self.assertTrue(h['is_public'])
        self.assertNotIn('legacy_deck', h)
        cmd = dict(request_id='withdraw', base_revision=h['share_revision'])
        self.assertEqual(self.call('POST', url+'/revoke', cmd), self.call('POST', url+'/revoke', cmd))
        h = self.call('GET', url+'/releases')
        self.assertTrue(h['revoked'])
        self.assertFalse(h['is_public'])
        self.assertEqual(h['share_revision'], 2)

    def test_exact_old_code_cannot_update_a_different_source_bound_code(self):
        path = self.create()
        with patch.object(docs.publications, '_code', return_value='ABC123'):
            head = self.publish(path, public=False)
        self.sql("INSERT INTO decks(id,user_id,name,is_public,content) VALUES ('abc123','b','同名',1,'[]')")
        for code in ['abc123', 'Abc123']:
            self.call('POST', path+'/publish', dict(request_id=code, base_revision=1, mode='update',
                      share_id=code, base_share_revision=1, is_public=True), 404)
        row, = self.call('GET', path+'/shares')['shares']
        self.assertEqual(row['release_id'], head['release_id'])
        self.assertFalse(row['is_public'])
        self.assertEqual(row['share_revision'], 1)
