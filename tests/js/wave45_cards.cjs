'use strict';
const assert = require('node:assert/strict');
const { test: it } = require('node:test');
const fs = require('node:fs');
const vm = require('node:vm');

function env(fetchImpl = async () => ({ ok: true, json: async () => ({ success: true, validation: { structure_ok: true, violations: [], unverified_cards: [], warnings: [] }, faces: {} }) })) {
    const sandbox = {
        console, Date, Math, JSON, Set, Map, Array, Object, String, Number, Error,
        Promise, URLSearchParams, encodeURIComponent, parseInt, parseFloat,
        alert: message => sandbox.alerts.push(String(message)), confirm: () => true,
        prompt: () => '2', alerts: [], fetch: fetchImpl,
        window: { innerWidth: 1200, innerHeight: 900, setTimeout, clearTimeout, addEventListener() {}, removeEventListener() {} },
        navigator: {}, document: { getElementById: () => null },
        crypto: { randomUUID: (() => { let n = 0; return () => `uuid-${++n}`; })() },
    };
    sandbox.globalThis = sandbox;
    const computed = fn => typeof fn === 'function'
        ? { get value() { return fn(); } }
        : { get value() { return fn.get(); }, set value(value) { return fn.set(value); } };
    sandbox.Vue = {
        ref: value => ({ value }), reactive: value => value, computed,
        watch: () => {}, nextTick: fn => fn && fn(), onMounted: () => {}, onUnmounted: () => {},
    };
    vm.createContext(sandbox);
    vm.runInContext(fs.readFileSync('frontend/js/deck_codec.js', 'utf8'), sandbox);
    vm.runInContext(fs.readFileSync('frontend/js/deck_manager.js', 'utf8'), sandbox);
    vm.runInContext(fs.readFileSync('frontend/js/ai_assistant.js', 'utf8'), sandbox);
    return sandbox;
}

const card = (printingId, name = printingId, type = 'Pokémon', subType = 'Basic') => ({
    printingId, card_id: printingId, name, card_type: type, sub_type: subType,
});

it('同名跨印刷共用四張上限，但基本能量不受四張上限', () => {
    const s = env();
    const dm = s.useDeckManager();
    assert.equal(dm.addToDeck(card('tw:a', '同名')), true);
    assert.equal(dm.addToDeck(card('tw:b', '同名')), true);
    assert.equal(dm.addToDeck(card('tw:c', '同名')), true);
    assert.equal(dm.addToDeck(card('tw:d', '同名')), true);
    assert.equal(dm.addToDeck(card('tw:e', '同名')), false);
    assert.equal(dm.deck.value.length, 4);

    const energy = card('tw:e1', '基本水能量', 'Energy', 'Basic Energy');
    for (let i = 0; i < 6; i++) assert.equal(dm.addToDeck(energy), true);
    const special = card('tw:s1', '雙重渦輪能量', 'Energy', 'Special Energy');
    for (let i = 0; i < 4; i++) assert.equal(dm.addToDeck(special), true);
    assert.equal(dm.addToDeck(special), false);
    assert.equal(dm.deck.value.length, 14);
});

it('右鍵多張插入先算最終順序，一次 Undo／Redo', () => {
    const s = env();
    let ask = '2'; s.prompt = () => ask;
    const dm = s.useDeckManager();
    dm.isStandardMode.value = false;
    dm.addToDeck(card('x', 'X'));
    dm.addToDeck(card('y', 'Y'));
    dm.addToDeck(card('z', 'Z'));
    const before = dm.activeDeckTab.value.history.length;
    const target = dm.deck.value[0];
    dm.openDeckContextMenu({ clientX: 10, clientY: 10, stopPropagation() {} }, target, 0);
    assert.equal(dm.handleDeckContextAction('addMultiple'), true);
    assert.equal(JSON.stringify(dm.deck.value.map(c => c.name)), JSON.stringify(['X', 'X', 'X', 'Y', 'Z']));
    assert.equal(dm.activeDeckTab.value.history.length, before + 1);
    dm.undo();
    assert.equal(JSON.stringify(dm.deck.value.map(c => c.name)), JSON.stringify(['X', 'Y', 'Z']));
    dm.redo();
    assert.equal(JSON.stringify(dm.deck.value.map(c => c.name)), JSON.stringify(['X', 'X', 'X', 'Y', 'Z']));
});

it('原位換印刷保留實例、牌序及張數，已滿牌組不需先刪卡', () => {
    const s = env();
    const dm = s.useDeckManager();
    const energy = card('tw:e', '基本水能量', 'Energy', 'Basic Energy');
    dm.addCopies(energy, 17);
    dm.addCopies(card('tw:17', '同名'), 4);
    dm.addCopies(energy, 39);
    assert.equal(dm.isStandardMode.value, true);
    assert.equal(dm.addToDeck(energy), false);
    const target = dm.deck.value[17];
    const targetId = target.uniqueId;
    const original = dm.deck.value.map(c => c.uniqueId);
    assert.equal(dm.replacePrinting(dm.activeDeckTab.value.id, targetId, 'tw:reprint', card('tw:reprint', target.name)), true);
    assert.deepEqual(dm.deck.value.map(c => c.uniqueId), original);
    assert.equal(dm.getCardLimitLabel(target), '本印刷 3 · 同名 4 / 4');
    assert.equal(dm.deck.value[17].uniqueId, targetId);
    assert.equal(dm.deck.value[17].printingId, 'tw:reprint');
    dm.undo();
    assert.equal(dm.deck.value[17].uniqueId, targetId);
    assert.equal(dm.deck.value[17].printingId, 'tw:17');
});

it('appendInstances 只接受目前目標並保持原子性', () => {
    const s = env();
    const dm = s.useDeckManager();
    const initial = dm.activeDeckTab.value;
    const log = [];
    dm.onEdit(tab => log.push([tab.editSeq, tab.dirty, tab.deck.length]));
    const meta = { sourceRef: { source: 'ai' }, unresolved: [{ name: '原未解', qty: 1 }] };
    const tab = dm.openImportedDeckTab({ title: '目標', source: 'ai', cards: [card('tw:a')], meta });
    const target = dm.captureTarget();
    assert.equal(dm.appendInstances(tab.id, [card('tw:b')], { sourceRef: { source: 'text' }, unresolved: [{ name: '未解', qty: 1 }] }), true);
    assert.equal(tab.deck.length, 2);
    assert.deepEqual(tab.meta.sourceRef, meta.sourceRef);
    assert.deepEqual(Array.from(tab.meta.unresolved), [...meta.unresolved, { name: '未解', qty: 1 }]);
    dm.undo();
    assert.deepEqual(tab.meta, meta);
    dm.redo();
    assert.equal(tab.meta.unresolved.length, 2);
    assert.equal(dm.appendInstances(tab.id, [card('a'), { ...card('b'), count: 2 }]), false);
    assert.equal(dm.appendInstances(tab.id, [card('a')], { unresolved: [{ name: '超額', qty: 56 }] }), false);
    assert.equal(dm.appendInstances(tab.id, [card('a')], { unresolved: [{ name: '未解', qty: 1, image_file: 'x.jpg' }] }), false);
    assert.equal(dm.activateDeckTab(initial.id), true);
    assert.equal(dm.appendInstances(tab.id, [card('tw:c')]), false);
    assert.deepEqual(log, [[1,true,1], [2,true,2], [3,true,1], [4,true,2]]);
    assert.equal(initial.editSeq, 0);
    assert.equal(tab.history.length, 2);
    assert.equal(tab.deck.length, 2);
    assert.equal(dm.matchesTarget(target), false);
});

it('建立分頁不自行開啟；重開不覆蓋；唯讀、鎖定及批次失敗均不發編輯通知', () => {
    const dm = env().useDeckManager();
    const a = dm.createDeckTab({ title: 'A', dirty: true });
    assert.equal(a.editSeq, 1);
    assert.equal(a.ackedSeq, 0);
    assert.equal(dm.deckTabs.value.length, 1);
    const item = { type: 'deck', id: 8, revision: 3, name: 'B' };
    const b = dm.openWorkspaceTab(item, [card('x')]);
    const events = [];
    dm.onEdit(tab => events.push(tab.editSeq));
    const id = b.deck[0].uniqueId;
    for (const lock of ['readOnly', 'locked']) {
        b[lock] = true;
        dm.currentDeckName.value = '不應改名';
        assert.equal(dm.appendInstances(b.id, [card('z')]), false);
        assert.equal(dm.removeCardInstance(id), false);
        assert.equal(dm.addToDeck(card('y')), false);
        assert.equal(dm.replacePrinting(b.id, id, 'z', card('z')), false);
        b[lock] = false;
    }
    assert.equal(dm.withTimelineBatch('錯誤', () => {
        dm.removeCardInstance(id);
        dm.addCopies(card('y'), 5);
    }), false);
    assert.equal(b.deck[0].uniqueId, id);
    assert.deepEqual(events, []);
    assert.equal(b.history.length, 1);
    assert.equal(b.dirty, false);
    dm.withTimelineBatch('批次', () => { dm.addToDeck(card('y')); dm.addToDeck(card('z')); });
    assert.deepEqual(events, [1]);
    assert.equal(dm.openWorkspaceTab({ ...item, revision: 5, name: 'C' }, []), b);
    assert.equal(b.baseRevision, 3);
    assert.equal(b.title, 'B');
    assert.equal(b.deck.length, 3);
    const target = dm.captureTarget();
    dm.resetHistory(b);
    assert.equal(dm.matchesTarget(target), false);
    assert.equal(dm.undo(), false);
    assert.deepEqual(events, [1]);
});

it('跨語別名、特殊能量及過期右鍵索引按當下實例判斷', () => {
    const dm = env().useDeckManager();
    dm.addCopies({ ...card('tw:a', '同名'), japanese_name: 'テスト' }, 4);
    assert.equal(dm.addToDeck(card('jp:a', 'テスト')), false);
    assert.equal(dm.getSameNameCount(card('jp:a', 'テスト')), 4);
    const target = dm.deck.value[2];
    dm.openDeckContextMenu({ clientX: 0, clientY: 0, stopPropagation() {} }, target, 2);
    dm.removeCardInstance(dm.deck.value[0].uniqueId);
    const remaining = dm.deck.value.filter(c => c.uniqueId !== target.uniqueId);
    assert.equal(dm.handleDeckContextAction('delete'), true);
    assert.deepEqual(dm.deck.value, remaining);
});

it('AI 用實例／精確印刷規劃，失敗不改牌；成功才一次提交', async () => {
    let validateCalls = 0;
    const s = env(async (url, options) => {
        const body = JSON.parse(options.body);
        if (url === '/api/deck/validate' && body.include_faces) {
            return { ok: true, json: async () => ({ success: true, validation: {}, faces: {
                'tw:y': { printingId: 'tw:y', card_id: 'tw:y', name: 'Y', card_type: 'Pokémon', sub_type: 'Basic' },
            } }) };
        }
        if (url === '/api/deck/validate') {
            validateCalls++;
            return { ok: true, json: async () => ({ success: true, validation: {
                structure_ok: true, violations: [], unverified_cards: [], warnings: [],
            } }) };
        }
        throw new Error(`unexpected ${url}`);
    });
    const dm = s.useDeckManager();
    dm.isStandardMode.value = false;
    dm.addToDeck(card('tw:x', 'X'));
    dm.addToDeck(card('tw:x', 'X'));
    const ids = dm.deck.value.map(c => c.uniqueId);
    const ai = s.useAIAssistant(() => {}, { deckSession: dm });
    const message = {
        deck_actions: [
            { type: 'remove_card', count: 1, instanceId: ids[1], card_id: 'tw:x', card_name: 'X' },
            { type: 'add_card', count: 1, card_id: 'tw:y', card: card('tw:y', 'Y') },
        ],
        target: dm.captureTarget(), chatGeneration: 0, applied: false,
    };
    assert.equal(await ai.applyAIMessageActions(message), true);
    assert.equal(validateCalls, 1);
    assert.equal(dm.deck.value.length, 2);
    assert.equal(dm.deck.value.some(c => c.uniqueId === ids[1]), false);
    assert.equal(dm.deck.value.some(c => c.printingId === 'tw:y'), true);

    const bad = { deck_actions: [{ type: 'remove_card', count: 2, instanceId: ids[0], card_id: 'tw:x' }],
        target: dm.captureTarget(), chatGeneration: 0, applied: false };
    assert.equal(await ai.applyAIMessageActions(bad), false);
    assert.equal(dm.deck.value.length, 2);
    assert.equal(bad.applied, false);
});

it('AI 不接受同名猜測、衝突 ID、不足張數、未知印刷、規則失敗或過期版本', async () => {
    let validate = { structure_ok: true, violations: [{ code: 'ace_spec_limit' }] };
    const s = env(async (url, opts) => {
        assert.equal(url, '/api/deck/validate');
        if (validate instanceof Error) throw validate;
        return { ok: true, json: async () => ({ success: true, validation: validate,
            faces: JSON.parse(opts.body).include_faces ? { y: card('y', 'Y') } : {} }) };
    });
    const dm = s.useDeckManager();
    const tab = dm.openWorkspaceTab({ type: 'deck', id: 8, name: 'A', revision: 5 }, [card('x1','X'), card('x2','X')]);
    const ai = s.useAIAssistant(null, { deckSession: dm });
    const message = { target: dm.captureTarget(), chatGeneration: 0, applied: false };
    const remove = { type: 'remove', card_id: 'x2', count: 1 };
    const add = { type: 'add', card: { id: 'y' }, count: 1 };
    const before = JSON.stringify(tab.deck);
    async function fail(actions, pattern) {
        message.deck_actions = actions;
        assert.equal(await ai.applyAIMessageActions(message), false);
        assert.match(message.applyError, pattern);
        assert.equal(message.applied, false);
        assert.equal(tab.editSeq, 0);
        assert.equal(tab.dirty, false);
        assert.equal(tab.history.length, 1);
        assert.equal(JSON.stringify(tab.deck), before);
    }
    await fail([{ type: 'remove', card_name: 'X', count: 1 }], /印刷 ID/);
    await fail([{ ...remove, card: { id: 'x1' } }], /不符/);
    await fail([{ ...remove, instanceId: tab.deck[1].uniqueId, uniqueId: tab.deck[0].uniqueId }], /矛盾/);
    await fail([{ ...remove, count: 2 }], /不足/);
    await fail([remove, { ...add, card: { id: 'other' } }], /未能核實/);
    await fail([remove, add], /ace_spec_limit/);
    validate = { structure_ok: true, violations: [], unverified_cards: [{ printingId: 'y', reason: 'unknown_printing' }] };
    await fail([remove, add], /unknown_printing/);
    validate = { structure_ok: true, violations: [], ok: false };
    await fail([remove, add], /不完整/);
    validate = { structure_ok: true, violations: [], total_cards: 3 };
    await fail([remove, add], /張數/);
    validate = new Error('斷線');
    await fail([remove, add], /斷線/);
    tab.baseRevision++;
    await fail([remove, add], /版本已變更/);
});

it('AI 牌表單加 1 張不保留 count；展開整副與未解行分開，取消不開頁', () => {
    const s = env();
    const dm = s.useDeckManager();
    const ai = s.useAIAssistant(null, { deckSession: dm });
    const row = { ...card('a'), count: 4 };
    assert.equal(ai.addAIDecklistCard(row), true);
    assert.equal(dm.deck.value.length, 1);
    assert.equal('count' in dm.deck.value[0], false);
    const list = { name: 'AI 草稿', cards: [row, { name: '欠印刷', count: 2, missing: true, image_file: 'unknown.png' }] };
    assert.equal(ai.importAIDecklist(list), false);
    ai.cancelAIDeckImport();
    assert.equal(dm.deckTabs.value.length, 1);
    assert.equal(ai.confirmAIDeckPartialImport(), false);
    ai.importAIDecklist(list);
    assert.equal(ai.confirmAIDeckPartialImport(), true);
    assert.equal(new Set(dm.deck.value.map(c => c.uniqueId)).size, 4);
    assert.equal(dm.deck.value.every(c => !('count' in c)), true);
    assert.deepEqual(dm.activeDeckTab.value.meta.unresolved, [{ name: '欠印刷', qty: 2 }]);
    assert.equal(ai.decklistTotal({ cards: ['格式錯誤'] }), 0);
    assert.equal(ai.importAIDecklist({ cards: [{ ...row, qty: 1 }] }), false);
    assert.equal(dm.deckTabs.value.length, 2);
});
