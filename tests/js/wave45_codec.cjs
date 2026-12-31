'use strict';
const assert = require('node:assert/strict');
const { test } = require('node:test');
require('../../frontend/js/deck_codec.js');
const codec = globalThis.DeckCodec;
const line = (printingId, qty) => ({ printingId, qty });
const raw = { schemaVersion: 2, title: '甲', format: 'standard', lines: [line('jp:jp87',4), line('prov_X',1), line('jp:jp87',1)],
    rulesVersion: 'v1', sourceRef: {entry: 'B'}, unresolved: [{ name: '原字', qty: 2 }] };

test('ordered DeckV2 round trip incl. unresolved, no reweighting, no mutation', () => {
    const { cards, meta, title } = codec.decode(raw);
    assert.equal(new Set(cards.map(c => c.uniqueId)).size, 6);
    assert.ok(cards.every(c => !('qty' in c || 'count' in c)));
    const options = { ...meta, title };
    assert.deepEqual(codec.encode(cards, options), raw);
    assert.throws(() => codec.expand(raw), /未解/);
    const snapshot = codec.encode(cards, options);
    meta.sourceRef.entry = 'C'; meta.unresolved[0].name = '其他'; cards.shift();
    assert.deepEqual(snapshot, raw);
    assert.deepEqual(codec.encode(cards, options).lines[0], line('jp:jp87',3));
});
test('unknown weights fail closed, explicit lines vs one-copy instances', () => {
    const rows = [{card_id:'x', count: '4'}, {card_id:'x', count: '4'}];
    assert.throws(() => codec.expand(rows), /重複/);
    assert.equal(codec.expand(rows, {lines:true}).length, 8);
    const legacy = Array.from({length:4}, (_,i) => ({...rows[0], uniqueId: i}));
    assert.equal(codec.expand(legacy).length, 4);
    assert.equal(codec.decode(legacy).warnings.length, 4);
    assert.throws(() => codec.encode(rows));
    for (const qty of [true, 0, '4', -1, 1.1, null, 10001]) assert.throws(() => codec.decode([line('x',qty)]));
    assert.throws(() => codec.decode({ ...raw, lines: [{ id:'x', qty:1 }] }));
    assert.throws(() => codec.decode({ ...raw, unresolved: [{ id:'x', qty:1 }] }));
    assert.throws(() => codec.decode([{ ...line('x',4), count:3 }]));
    assert.throws(() => codec.decode([{card_id: 'x', card: null}]));
    assert.equal(codec.printingId({image_file:'abc/abc.jpg'}), 'abc');
});
test('hints distinguish basic/special energy, match printed aliases', () => {
    assert.equal(codec.copyKey({name:'リザードンex'}),codec.copyKey({name:'噴火龍 ｅｘ'}));
    assert.equal(codec.copyKey({name:'博士的研究（A）'}),codec.copyKey({name:'博士的研究'}));
    for (const name of ['基本水能量','基本炎エネルギー','Basic Grass Energy','{P} Energy']) assert.ok(codec.isBasicEnergy({name}));
    assert.ok(!codec.isBasicEnergy({card_type:'Energy', sub_type:'Basic', name:'燃火能量'}));
    assert.ok(!codec.isBasicEnergy({card_type:'Energy', sub_type:'Special Energy', name:'基本水能量'}));
});
test('hydrate requests only unique IDs, respects exact print and keeps instance identity', async t => {
    const {cards} = codec.decode(raw);
    const before = JSON.stringify(cards);
    t.mock.method(globalThis, 'fetch', async (url, opts) => {
        assert.equal(url, '/api/deck/validate');
        assert.deepEqual(JSON.parse(opts.body), {include_faces:true, content:[line('jp:jp87',1), line('prov_X',1)]});
        return {ok:true, json:async () => ({success:true, validation:{ok:false}, faces:{
            'jp:jp87': {printingId:'jp:jp87', name:'水', uniqueId:'duplicate', count:4},
            prov_X:{printingId:'wrong',name:'other'}
        }})};
    });
    const found = await codec.hydrate(cards);
    assert.equal(JSON.stringify(cards), before);
    assert.deepEqual(found.map(c => c.uniqueId), cards.map(c => c.uniqueId));
    assert.equal(found[0].name,'水'); assert.equal(found[4].catalogMissing,true);
    assert.equal(codec.encode(found).lines[0].qty,4);
});
