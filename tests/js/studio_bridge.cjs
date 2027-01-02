'use strict';
const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const root = path.join(__dirname, '../..');
const source = ['deck_codec.js', 'battle_bridge.js'].map(name => fs.readFileSync(path.join(root, 'frontend/js', name), 'utf8')).join('\n');
const key = 'ptcg_battle_bridge_deck_v1';
const doc = lines => ({ schemaVersion: 2, title: '甲', lines, unresolved: [] });
function bridge(raw, flags = {}) {
    const tab = { deck: raw, id: 'deck-id', meta: {}, sessionId: 'session', ...flags };
    const app = { authGeneration: 2, activeDeckTabId: tab.id, activeDeckTab: tab, deckTabs: [tab],
        deck: [{ printingId: 'stale' }], getSessionId: () => 'session' };
    const store = new Map([[key, 'old-deck'], ['not-ours', 'ignore']]);
    const document = { querySelector() { return null; }, getElementById() {}, addEventListener() {},
        createElement() { return { setAttribute() {}, addEventListener() {}, append() {}, remove() {} }; },
        body: { append() {} } };
    const window = { app, open() { throw Error('no popup expected'); },
        localStorage: { removeItem: k => store.delete(k), setItem: (k, v) => store.set(k, v), getItem: k => store.get(k) ?? null } };
    vm.runInNewContext(source, { window, document, AbortController });
    return { ...window.ptcgBattleBridge, window, app, tab, store };
}
const plain = v => JSON.parse(JSON.stringify(v));

test('v1 精簡 DeckV2 保留完整印刷；同名同規則異畫及地區不合併，輸出可直接交給現有 BattleMatchService', () => {
    const deck = doc([
        { printingId: 'tw:1008', qty: 1 },
        { printingId: 'tw:10064', qty: 2, card: { name: '高級球', logical_card_key: 'trainer::item::高級球' } },
        { printingId: 'tw:10088', qty: 1, card: { name: '高級球', logical_card_key: 'trainer::item::高級球', card_id: '10064' } },
        { printingId: 'tw:10064', qty: 1 }, { printingId: 'demo:energy::basic::fire', qty: 55 },
    ]);
    const before = JSON.stringify(deck);
    const b = bridge(deck);
    assert.equal(b.STORAGE_KEY, key);
    const payload = plain(b.readCurrentDeck());
    assert.equal(payload.title, '甲');
    assert.equal(payload.cardCount, 60);
    assert.equal(payload.previewCards.length, 4);
    assert.deepEqual(payload.cards.map(c => [c.printing_id, c.count]),
        [['tw:1008', 1], ['tw:10064', 3], ['tw:10088', 1], ['demo:energy::basic::fire', 55]]);
    assert.equal(JSON.stringify(deck), before);
    // Pure offline fixture in the project, no database or running service.
    const check = spawnSync('python3', ['-B', '-S', '-c', `
import json, sys
from backend.battle_engine import CardCatalog, build_demo_decks
from backend.battle_api import BattleMatchService
catalog = CardCatalog.from_real_cards_json('backend/eval/fixtures/real_cards.json')
build_demo_decks(catalog)
rows = BattleMatchService._deck(None, json.load(sys.stdin), catalog)
print(json.dumps([(c.printing_id, c.count) for c in rows]))`], {
        input: JSON.stringify({ cards: payload.cards }), encoding: 'utf8', cwd: root,
    });
    assert.equal(check.status, 0, check.stderr);
    assert.deepEqual(JSON.parse(check.stdout), payload.cards.map(c => [c.printing_id, c.count]));
});

test('實例的舊數量只計一次；合併區域別名，嚴格限制圖像路徑及可轉交欄位', () => {
    const raw = [
        { printingId: 'tw:111', uniqueId: 0, count: 9, image_url: '/images/a.png', name: '甲', hp: 200 },
        { card_id: '111', instanceId: 'b', quantity: '9', name: '甲（日）' },
        { printing_id: 'tw:111', instance_id: 'c', qty: 9 },
        { printing_id: 'jp:111', card_id: '111', quantity: '4', name: '甲', support_status: 'unimplemented', image_file: 'j.webp' },
        { printingId: 'tw:112', qty: 3, card: { name: '甲', card_type: 'Trainer', image_url: '//bad.invalid/private', image_file: '../private.png' } },
        { card_id: 12, count: '5', image_url: '/api/auth/user', secret: 'private', image_file: 'a.png?private', remote_image_url: 'private' },
        { id: 'prov_A', name: '乙', image_url: 'data:image/png;base64,private' },
    ];
    const before = JSON.stringify(raw);
    const b = bridge(raw, { title: '  小測  ', source: 'private', meta: { sourceRef: 'private' } });
    const deck = plain(b.exportDeckPayload());
    assert.equal(deck.title, '小測');
    assert.equal(deck.cardCount, 16);
    assert.equal(deck.coverImageUrl, '/images/a.png');
    assert.equal(deck.cards[1].image_url, '/images_jp/j.webp');
    assert.equal(deck.cards[1].support_status, 'unimplemented');
    assert.deepEqual(deck.cards.map(c => [c.printing_id, c.count]),
        [['tw:111', 3], ['jp:111', 4], ['tw:112', 3], ['12', 5], ['prov_A', 1]]);
    assert.equal(deck.cards[3].card_id, '12');
    assert.doesNotMatch(JSON.stringify(deck), /private|\/api\/auth|bad\.invalid|secret|sourceRef|data:|uniqueId|instanceId|instance_id|qty|sessionId|deck-id/);
    assert.equal(JSON.stringify(raw), before);
    assert.deepEqual([...b.store], [['not-ours', 'ignore']]);
});

test('缺牌、待核對、載入及權限錯誤都不會轉交一副不完整牌組', () => {
    const cards = [{ printingId: 'a', qty: 2 }];
    for (const [raw, flags, reason, pending = 0] of [
        [cards, { hydrating: true }, 'loading'], [cards, { locked: true }, 'loading'],
        [cards, { readOnly: true }, 'readonly'], [cards, { syncError: { status: 403 } }, 'permission'],
        [cards, { sessionId: 'old' }, 'stale'], [cards, { hydrateIssue: 'failed' }, 'hydrate'],
        [cards, { meta: { unresolved: [{ name: 'private', qty: 5 }] } }, 'unresolved', 5],
        [{ ...doc(cards), unresolved: [{ name: 'private', qty: 4 }] }, {}, 'unresolved', 4],
        [[...cards, { name: 'private', count: 3 }], {}, 'unresolved', 3],
        [[...cards, { printingId: 'b', qty: 2, catalogMissing: true }], {}, 'unresolved', 2],
        [[...cards, { printingId: 'b', qty: 5, missing: true }], {}, 'unresolved', 5],
        [[...cards, { printingId: 'b', qty: 2, count: 3 }], {}, 'invalid'],
        [[{ card_id: 'a', count: 2 }, { card_id: 'a', count: 2 }], {}, 'invalid'],
        ...[null, '2', true, -1, 0, 2.5, 10001].map(qty => [doc([{ printingId: 'a', qty }]), {}, 'invalid']),
    ]) {
        const b = bridge(raw, flags);
        const payload = b.exportDeckPayload();
        assert.equal(payload.reason, reason);
        assert.equal(payload.pending, pending);
        assert.equal(payload.cards.length, 0);
        assert.equal(b.launchCurrentDeck().reason, reason);
        assert.equal(b.store.has(key), false);
    }
});

test('沒有目前分頁不可回退舊資料；帳戶、彈窗及 storage 存取例外可恢復', () => {
    const raw = [{ printingId: 'a', qty: 1 }];
    for (const [flag, value, reason] of [['activeDeckTab', null, 'loading'], ['activeDeckTabId', 'new', 'stale'],
        ['authGeneration', 0, 'loading'], ['authError', 'failed', 'permission'], ['sessionExpired', true, 'permission']]) {
        const b = bridge(raw);
        b.app[flag] = value;
        assert.equal(b.launchCurrentDeck().reason, reason);
    }
    for (const reason of ['storage_error', 'popup_blocked']) {
        const b = bridge(raw);
        if (reason === 'storage_error') Object.defineProperty(b.window, 'localStorage', { get() { throw Error('private'); } });
        assert.equal(b.launchCurrentDeck().reason, reason);
        assert.equal(b.store.has(key), false);
    }
});

test('寫入無效、回讀失敗、接收失敗、無法移除或逾時，都不可宣稱成功或留下牌表', async () => {
    for (const expected of ['silent', 'unreadable', 'lobby', 'cleanup', 'timeout', 'network', 'permission']) {
        const b = bridge([{ printingId: 'tw:10064', qty: 2 }], { title: '不可保留' });
        let abort;
        const storage = b.window.localStorage;
        const target = {
            location: { href: 'https://bridge.test/battle?from=builder', origin: 'https://bridge.test', pathname: '/battle', search: '?from=builder' },
            localStorage: {
                setItem(k, v) { if (expected !== 'silent') storage.setItem(k, v); },
                getItem(k) {
                    if (k === key && expected === 'unreadable' && b.store.has(k)) throw Error();
                    return storage.getItem(k);
                },
                removeItem(k) {
                    if (expected === 'cleanup' && b.store.has(k)) throw Error();
                    storage.removeItem(k);
                },
            },
            document: {
                getElementById(id) { return id === 'bridge-banner' ? { hidden: true } : null; },
                querySelector() { return true; },
            },
            StorageEvent: class {}, dispatchEvent() {},
        };
        Object.assign(b.window, {
            location: { origin: target.location.origin },
            open: () => target, clearTimeout() {}, setTimeout(fn) { abort = fn; },
            fetch: async () => {
                if (expected === 'network') throw Error('unavailable');
                if (expected === 'permission') return { status: 403 };
                return { ok: true, json: async () => ({ is_authenticated: false }) };
            },
        });
        const result = b.launchCurrentDeck();
        assert.equal(result.pending, true);
        if (expected === 'timeout') abort();
        const outcome = await result.completion;
        assert.equal(outcome.ok, false);
        assert.equal(outcome.reason, ['silent', 'unreadable'].includes(expected) ? 'storage_error' : expected);
        assert.equal(JSON.parse(b.store.get(key) ?? 'null'), null);
    }
});

test('舊嵌入組牌器：不重複乘算別名或送出帶 ID 的未解行，保留逐張及明確 qty',()=>{
    const old=fs.readFileSync(path.join(root,'frontend/js/battle_bridge.js'),'utf8');
    const app={deck:[]};
    const window={app,localStorage:{removeItem(){}}};
    const document={querySelector(){},getElementById(){},addEventListener(){}};
    vm.runInNewContext(old,{window,document});
    const read=deck=>{app.deck=deck;return window.ptcgBattleBridge.readCurrentDeck();};
    const rows=[{card_id:'1008',count:4},{printing_id:'tw:1008',count:4}];
    assert.equal(read(rows).reason,'invalid');
    assert.equal(read(rows.map((c,i)=>({...c,uniqueId:i}))).cardCount,2);
    assert.equal(read([{printingId:'1008',qty:4},{printingId:'tw:1008',qty:4}]).cardCount,8);
    assert.equal(read([{name:'原文'},{name:'原文'}]).cardCount,2);
    const pending=[{printingId:'1008',unresolved:true,count:4}];
    for (const result of [read(pending),bridge(pending).readCurrentDeck()]) {
        assert.deepEqual([result.reason,result.pending,result.cards.length],['unresolved',4,0]);
    }
});
