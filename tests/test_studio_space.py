"""Socket-only disposable PG16 + Flask, sharing the existing editor test fixture."""
import unittest

import test_phase4_4b_documents as docs


def setUpModule():
    docs.setUpModule()


class StudioSpaceTests(unittest.TestCase):
    sql = docs.DocumentTests.sql
    client = docs.DocumentTests.client
    call = docs.DocumentTests.call
    setUp = docs.DocumentTests.setUp

    @classmethod
    def setUpClass(cls):
        docs.DocumentTests.setUpClass.__func__(cls)

    def test_reopen_before_tree_marks_legacy_orphan_and_allows_explicit_repair(self):
        self.sql("""INSERT INTO user_workspace(id,user_id,name,item_type,parent_id,content) VALUES
            ('private','b','other','folder',null,'[]'), ('old','a','legacy','deck','private','[]'),
            ('cycle','a','loop','folder','cycle','[]'), ('nested','a','nested','deck','cycle','[]')""")
        for name in ['old', 'cycle', 'nested']:
            item = self.call('GET', docs.W + '/' + name)['item']
            self.assertTrue(item['invalid_parent'])
            self.assertIsNone(item['parent_id'])
        repaired = self.call('POST', docs.W + '/old/move',
                             dict(parent_id=None, base_revision=1, request_id='repair'))
        self.assertEqual(repaired['revision'], 2)
        self.assertFalse(self.call('GET', docs.W + '/old')['item'].get('invalid_parent'))

    def test_drift_cannot_masquerade_as_a_valid_empty_document(self):
        self.sql("""INSERT INTO user_workspace(id,user_id,name,item_type,content,card_count) VALUES
             ('drift','a','d','deck',' [ ] ',12), ('empty','a','e','deck','[]',0)""")
        item = self.call('GET', docs.W + '/drift')['item']
        self.assertTrue(item['read_only'])
        self.assertEqual(item['raw_content'], ' [ ] ')
        self.assertEqual(item['classification'], 'revision_integrity')
        self.assertFalse(self.call('GET', docs.W + '/empty')['item']['read_only'])
        self.call('PUT', docs.W + '/drift', dict(request_id='x', base_revision=1, content=[]), status=409)
        self.assertEqual(self.sql("SELECT content FROM user_workspace WHERE id='drift'")[0]['content'], ' [ ] ')

    def test_snapshot_count_drift_is_not_an_empty_restorable_revision(self):
        ack = self.call('POST', docs.W, dict(request_id='new', name='甲', content=[dict(card_id='starter')]))
        path = docs.W + '/' + ack['item']['id']
        self.sql('''INSERT INTO user_workspace_timeline(id,item_id,user_id,revision,item_type,content_json,card_count)
                   VALUES ('drift',%s,'a',2,'deck',' [ ] ',12)''', (ack['item']['id'],))
        snapshot = path + '/timeline/drift'
        self.call('POST', snapshot + '/restore', dict(request_id='no-drift', base_revision=1), 409)
        self.assertEqual(self.call('GET', path)['item']['content'], [dict(card_id='starter')])
        entry = self.call('GET', snapshot)['timeline']
        self.assertTrue(entry['read_only'])
        self.assertEqual(entry['raw_content'], ' [ ] ')
        self.assertEqual(entry['classification'], 'revision_integrity')
        self.assertIsNone(entry['card_count'])
