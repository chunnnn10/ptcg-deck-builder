"""Same JSON through DeckCodec, the server contract and the isolated PG16 editor API."""
import json
import subprocess
import unittest

import test_phase4_1_jobs_and_locks as base
import test_phase4_4b_documents as docs


def setUpModule():
    docs.setUpModule()


def browser_codec(*inputs):
    result = subprocess.run(['node', '-e', '''
        require('./frontend/js/deck_codec.js');
        const inputs = JSON.parse(require('fs').readFileSync(0, 'utf8'));
        console.log(JSON.stringify(inputs.map(raw => {
            try {
                const {cards, title, meta, warnings} = DeckCodec.decode(raw);
                return {doc: DeckCodec.encode(cards, {...meta, title}), warnings};
            } catch (error) { return {error: error.message}; }
        })));
    '''], input=json.dumps(inputs), text=True, cwd=base.ROOT, check=True, capture_output=True)
    return json.loads(result.stdout)


# A joined Limitless row can repeat its own count inside card. Only the line is a weight.
MIXED = [dict(card=dict(id=19, card_id='starter', count='2'), qty=2),
         dict(printing_id='jp:jp87', instanceId=0, quantity='4'),
         dict(printingId='tw:starter', qty=3, card=dict(card_id='starter')),
         dict(id='rotated'), dict(name='原文', qty=2, note={'line': 5})]
V2 = dict(schemaVersion=2, title='同名異圖', format='free', rulesVersion='r1',
          sourceRef=dict(code='JP', other=[123]),
          lines=[dict(printingId=pid, qty=n) for pid, n in [('tw:starter', 2), ('jp:jp87', 1), ('tw:starter', 1)]],
          unresolved=[dict(name='未解', set_code='甲', qty=2, note=dict(source='原文'))])
UNSAFE = [dict(V2, **{key: [dict(id='lost')]}) for key in ('instances', 'cards', 'deck')] + [
    [dict(card=dict(card_id='starter', count=4))],
    [dict(card=dict(card_id='starter', count=2), qty=3)],
    [dict(card=dict(card_id='starter', uniqueId='copy'), count=3)],
    [dict(card=dict(id=False, name='甲'), qty=1)],
    [dict(card=dict(printingId='old'), printing_id='new', qty=1)],
    dict(V2, lines=[dict(printingId='new', qty=1, card=dict(printingId='old'))]),
    [dict(id=912, name='未對應的牌表行', missing=True, count=3)],
    [dict(card_id=2**53 + 1)],
    dict(V2, lines=[dict(printingId='x', qty=3, card=dict(count=3))]),
    dict(V2, unresolved=[dict(name='甲', qty=2, card=dict(instance_id=0))]),
    dict(V2, unresolved=[dict(name='甲', qty=2, image_file='a.png')]),
    dict(V2, lines=[dict(printingId='x', qty='2')]),
    dict(V2, lines=[dict(printingId='x', qty=2, quantity=2)]),
    dict(V2, lines=[dict(printingId='x', qty=2, instanceId='')]),
    [dict(name='A', canonical_tw_name='甲', count=4), dict(name='B', canonical_tw_name='甲', count=4)],
]


class ContractTests(unittest.TestCase):
    def test_same_print_order_pending_counts_and_instance_warnings(self):
        cases = [[], V2, MIXED, [dict(jp_name='甲', count='3'), dict(jp_name='乙', quantity='4')],
                 [dict(image_file=r'old\alt.1.png', count='2'), dict(image_file='archive/alt.2.png')],
                 [dict(printingId='a', qty=1), dict(printingId='a', qty=2), dict(printingId='a', uniqueId=0, count=4)]]
        for raw, js in zip(cases, browser_codec(*cases), strict=True):
            with self.subTest(raw=raw):
                info = docs.workspace.inspect_content(docs.workspace.encode(raw), legacy=False)
                self.assertFalse(info['read_only'])
                self.assertIn('doc', js)
                doc = js['doc']
                py = docs.contract.to_deck_v2(raw, rules_version='test')
                self.assertEqual(doc['lines'], py['lines'])
                self.assertEqual(js['warnings'], info['warnings'])
                self.assertEqual(sum(r['qty'] for r in doc['lines'] + doc['unresolved']), info['card_count'])
                self.assertEqual(docs.contract.total_cards(doc), info['card_count'])
                self.assertEqual([r['qty'] for r in doc['unresolved']], [r['qty'] for r in py['unresolved']])
        self.assertEqual(docs.contract.printing_id_of({'image_file': 'old/alt.1.png'}), 'alt.1')
        self.assertTrue(docs.workspace.inspect_content(docs.workspace.encode(MIXED))['read_only'])
        self.assertEqual(docs.contract.total_cards(MIXED), 9)
        with self.assertRaises(docs.contract.DeckContractError):
            docs.contract.expand_instances(docs.contract.normalize_deck_entries([dict(card_id='a', count=4)] * 2))

    def test_ambiguous_or_malformed_input_never_becomes_a_smaller_valid_document(self):
        for raw, js in zip(UNSAFE, browser_codec(*UNSAFE), strict=True):
            with self.subTest(raw=raw):
                self.assertIn('error', js)
                self.assertTrue(docs.workspace.inspect_content(docs.workspace.encode(raw), legacy=False)['read_only'])
                with self.assertRaises(docs.contract.DeckContractError):
                    docs.contract.to_deck_v2(raw)

    def test_metadata_is_a_snapshot_and_legacy_wrappers_do_not_choose_the_first_list(self):
        for raw in [dict(instances=[], cards=[dict(id='a')]), dict(deck=[], unresolved=[dict(name='待查', qty=1)])]:
            with self.assertRaises(docs.contract.DeckContractError):
                docs.contract.to_deck_v2(raw)
        raw = json.loads(json.dumps(V2))
        doc = docs.contract.to_deck_v2(raw)
        raw['unresolved'][0]['note'].clear()
        raw['sourceRef']['other'].clear()
        self.assertEqual(doc, V2)


class EditorAPITests(unittest.TestCase):
    sql = base.PostgreSQL16Tests.sql
    client = docs.DocumentTests.client
    call = docs.DocumentTests.call
    setUp = docs.DocumentTests.setUp

    @classmethod
    def setUpClass(cls):
        docs.DocumentTests.setUpClass.__func__(cls)

    def test_real_create_reject_invalid_update_restore_and_copy(self):
        initial = self.call('POST', docs.W, dict(request_id='create', name='甲', content=MIXED))
        path = docs.W + '/' + initial['item']['id']
        self.assertEqual(initial['item']['card_count'], 9)
        self.assertEqual(initial['item']['classification'], 'mixed')
        for i, raw in enumerate(UNSAFE):
            with self.subTest(raw=raw):
                self.call('POST', '/api/deck/validate', dict(content=raw), 422)
                self.call('PUT', path, dict(request_id=f'bad-{i}', base_revision=1, content=raw), 422)
        self.assertEqual(self.call('GET', path)['item']['revision'], 1)
        self.call('PUT', path, dict(request_id='edit', base_revision=1, content=V2))
        tid = initial['timeline']['id']
        restore = self.call('POST', f'{path}/timeline/{tid}/restore', dict(request_id='restore', base_revision=2))
        self.assertEqual(restore['content'], restore['item']['content'])
        self.assertEqual(restore['content'], MIXED)
        doc = browser_codec(restore['content'])[0]['doc']
        copy = self.call('POST', docs.W, dict(request_id='copy', name='乙', content=doc))
        self.assertNotEqual(copy['item']['id'], initial['item']['id'])
        self.assertEqual(copy['item']['card_count'], 9)
        self.assertEqual(copy['item']['content']['unresolved'], [MIXED[-1]])
        self.assertEqual([r['printingId'] for r in copy['item']['content']['lines']],
                         ['starter', 'jp:jp87', 'tw:starter', 'rotated'])
        self.assertEqual(self.call('GET', path)['item']['revision'], 3)
        self.call('GET', path, status=404, client=self.bob)

    def test_typed_aggregate_compatibility_is_limited_to_api_envelopes(self):
        plain = dict(card_id='starter', count=2)
        grouped = dict(logical_card_key='start', printing_id='tw:starter', count='2')
        payload = [plain, grouped]
        norm = docs.contract.normalize_deck_entries({'cards': payload})
        self.assertFalse(norm['errors'] or norm['ambiguous'])
        self.assertEqual(norm['total'], 4)
        # A saved array has no API grouping guarantee. It still needs review.
        self.assertTrue(docs.contract.normalize_deck_entries(payload)['ambiguous'])
        self.assertIn('error', browser_codec(payload)[0])
        for rows in ([plain, dict(printing_id='tw:starter', count=2)], [grouped, grouped],
                     [plain, dict(grouped, uniqueId='original')]):
            self.assertTrue(docs.contract.normalize_deck_entries({'cards': rows})['ambiguous'])

    def test_legacy_aliases_do_not_multiply_or_replace_unresolved_rows(self):
        aliases = [('starter', 'tw:starter'), ('jp87', 'jp:jp87'), ('prov_X', 'prov:prov_X')]
        unsafe = [[dict(card_id=short, count=4), dict(printing_id=full, count=4)] for short, full in aliases]
        unsafe += [[dict(printingId='starter', printing_id='tw:water', count=2)],
                   [dict(id=9, unresolved=True, name='待查原文', count=2)]]
        for i, (raw, js) in enumerate(zip(unsafe, browser_codec(*unsafe), strict=True)):
            with self.subTest(raw=raw):
                original = json.dumps(raw, ensure_ascii=False)
                self.sql('INSERT INTO user_workspace(id,user_id,name,item_type,content) VALUES (%s,\'a\',\'舊檔\',\'deck\',%s)',
                         (str(i), original))
                path = docs.W + '/' + str(i)
                item = self.call('GET', path)['item']
                self.assertTrue(item['read_only'])
                self.assertEqual(item['raw_content'], original)
                self.assertIn('error', js)
                self.call('PUT', path, dict(request_id='deny-'+str(i), base_revision=1, content=[]), 422)
                self.assertEqual(self.call('GET', path)['item']['raw_content'], original)
        # Explicit quantity lines retain order/IDs; legacy instance counts are stale, even for ID 0.
        instances = [dict(card_id=pid, uniqueId=i, count=4) for i, pid in enumerate(['starter','tw:starter'] * 2)]
        explicit = [dict(printingId=pid, qty=2) for pid in ('starter', 'tw:starter', 'jp:starter')]
        same = [dict(printingId='starter', printing_id='tw:starter', count=2)]
        empty_alias = [dict(card_id='starter', printing_id='', count=3)]
        for raw, expected in [(instances, 4), (explicit, 6), (same, 2), (empty_alias, 3)]:
            doc = browser_codec(raw)[0]['doc']
            self.assertEqual(docs.contract.total_cards(doc), expected)
            self.assertEqual(docs.contract.to_deck_v2(raw)['lines'], doc['lines'])
            saved = self.call('POST', docs.W, dict(request_id='allow-'+str(expected), name='舊檔', content=raw))
            self.assertEqual(saved['item']['card_count'], expected)
