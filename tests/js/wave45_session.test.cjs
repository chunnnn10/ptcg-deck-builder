'use strict';
// No server. Exercise the actual codec and document queues with controllable replies.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const script = file => fs.readFileSync(path.join(__dirname, '../../frontend/js', file), 'utf8');
const source = `${script('deck_codec.js')}\n${script('editor_session.js')}\nglobalThis.Scope = WorkspaceSession;`;
function storage() {
    const map = new Map();
    return { get length() { return map.size; }, key: i => [...map.keys()][i], getItem: k => map.get(k) ?? null,
        setItem: (k, v) => map.set(k, v), removeItem: k => map.delete(k) };
}
function setup(fetch, owner = 'user:甲', localStorage = storage(), sessionStorage = storage()) {
    const env = { setTimeout, clearTimeout, AbortController, localStorage, sessionStorage, fetch };
    vm.runInNewContext(source, env);
    const tabs = [], applied = [];
    const s = new env.Scope(owner, { deckTabs: { value: tabs } }, {
        expired() {}, remember() {}, storageWarning() {},
        applyACK(tab, data) { applied.push([tab.id, data.revision]); tab.workspaceItem = data.item; },
        saveFailed(tab, error) { tab.syncError = error; }
    });
    function open(id) {
        const tab = { id, title: id, deck: [{ printingId: 'a' }, { printingId: 'b' }], meta: {},
            baseRevision: 1, editSeq: 1, ackedSeq: 0, dirty: true, workspaceItemId: id,
            workspaceItem: { id, type: 'deck', name: id, revision: 1 } };
        tabs.push(tab);
        s.register(tab);
        return tab;
    }
    return { s, a: open('A'), open, applied, localStorage, sessionStorage };
}
const response = (data, status = 200) => ({ ok: status === 200, status, json: async () => data });
function ack(url, init) {
    const body = JSON.parse(init.body), revision = body.base_revision + 1, id = url.split('/').at(-1);
    const card_count = [...body.content.lines, ...body.content.unresolved].reduce((n, row) => n + row.qty, 0);
    return { success: true, revision, request_id: body.request_id,
        item: { id, type: 'deck', name: body.name || id, revision, card_count },
        timeline: { item_id: id, revision }, validation: { structure_ok: true, ok: false } };
}
function add(tab) { tab.deck.push({ printingId: 'c' }); tab.editSeq++; tab.dirty = true; }

test('delayed old ACK advances only the matching edit and drains the next; other items proceed independently', async () => {
    const calls = [], held = Promise.withResolvers(), sent = Promise.withResolvers();
    const { s, a, open, applied } = setup(async (url, init) => {
        calls.push(JSON.parse(init.body));
        if (calls.length === 1) { sent.resolve(); await held.promise; }
        return response(ack(url, init));
    });
    const writing = s.save(a);
    await sent.promise;
    add(a);
    const again = s.save(a);
    const b = open('B');
    assert.equal(await s.save(b), true);
    assert.equal(calls.length, 2);
    held.resolve();
    assert.deepEqual(await Promise.all([writing, again]), [true, true]);
    assert.deepEqual(calls.map(c => [c.content.title, c.base_revision, c.content.lines.length]), [['A', 1, 2], ['B', 1, 2], ['A', 2, 3]]);
    assert.deepEqual(applied, [['B', 2], ['A', 2], ['A', 3]]);
    assert.deepEqual([a.dirty, a.ackedSeq, a.baseRevision], [false, 2, 3]);
    assert.equal(new Set(calls.map(c => c.request_id)).size, 3);
    assert.equal(await s.save(a), true);
    assert.equal(calls.length, 3, 'clean manual save has no PUT');
});

test('window/account disposed before ACK: no writeback, old local draft isolated', async () => {
    const gate = Promise.withResolvers(), sent = Promise.withResolvers();
    const { s, a, applied, localStorage } = setup(async (url, init) => {
        sent.resolve(); await gate.promise; return response(ack(url, init));
    });
    const work = s.save(a);
    await sent.promise;
    s.dispose(); gate.resolve();
    assert.equal(await work, false);
    assert.equal(a.dirty, true);
    assert.deepEqual(applied, []);
    assert.equal(s.journal.list().length, 1);
    for (const id of ['user:乙', 'guest']) assert.equal(setup(null, id, localStorage).s.journal.list().length, 0);
});

for (const [name, corrupt] of Object.entries({
    key: d => d.request_id += 'x', item: d => d.item.id = 'B', version: d => d.revision++,
    count: d => d.item.card_count++, timeline: d => d.timeline.item_id = 'B', structure: d => d.validation.structure_ok = false
})) test(`mismatched ACK (${name}) cannot clear dirty`, async () => {
    const { s, a, applied } = setup(async (url, init) => { const data = ack(url, init); corrupt(data); return response(data); });
    assert.equal(await s.save(a), false);
    assert.deepEqual([a.dirty, a.ackedSeq, a.baseRevision, a.syncError.retryable], [true, 0, 1, true]);
    assert.deepEqual(applied, []);
    assert.ok(s.journal.list()[0].pending.key);
});

for (const status of [400, 401, 403, 404, 409, 413, 422, 429, 500]) test(`HTTP ${status} keeps the local draft and blocks implicit retries`, async () => {
    let n = 0;
    const { s, a } = setup(async () => { n++; return response({ success: false, current_revision: 5 }, status); });
    assert.equal(await s.save(a), false);
    assert.deepEqual([a.dirty, a.syncError.status, a.baseRevision, a.ackedSeq], [true, status, 1, 0]);
    assert.equal(s.journal.list()[0].document.lines.length, 2);
    assert.equal(await s.save(a), false);
    if (!a.syncError.retryable || status === 401) assert.equal(await s.save(a, true), false);
    assert.equal(n, 1);
});

test('lost ACK followed by new edit: exact body replay then new id, unresolved included', async () => {
    const calls = [];
    const { s, a } = setup(async (url, init) => {
        calls.push(init.body);
        if (calls.length === 1) throw Error('offline');
        return response(ack(url, init));
    });
    a.meta.unresolved = [{ name: '待核', qty: 3 }];
    assert.equal(await s.save(a), false);
    add(a);
    assert.equal(await s.save(a, true), true);
    assert.equal(calls[0], calls[1]);
    assert.notEqual(JSON.parse(calls[0]).request_id, JSON.parse(calls[2]).request_id);
    assert.equal(a.workspaceItem.card_count, 6);
});

test('invalid JSON from command: exact key survives reload, owner header applies to GET and POST', async () => {
    const calls = [], session = storage();
    const fetch = async (url, init) => {
        calls.push(init);
        if (calls.length === 1) return { ok: true, status: 200, json() { throw Error('html'); } };
        return response({ success: true, request_id: init.body && JSON.parse(init.body).request_id });
    };
    const invoke = s => s.command('POST', '/api/workspace/item', { name: '甲' }, () => {});
    await assert.rejects(invoke(setup(fetch, 'user:甲', storage(), session).s));
    const { s } = setup(fetch, 'user:甲', storage(), session);
    await invoke(s); await invoke(s); await s.request('/api/workspace');
    assert.equal(calls[0].body, calls[1].body);
    assert.notEqual(calls[1].body, calls[2].body);
    assert.ok(calls.every(init => init.headers['X-Workspace-Account'] === encodeURIComponent('甲')));
});

test('a duplicated window forks a changed backup but keeps the frozen editor identity', () => {
    const { s, a, localStorage } = setup();
    s.journal.persist(a);
    const id = a.draftId;
    localStorage.setItem(s.journal.prefix + id, JSON.stringify({ owner: s.owner, draftId: id, title: 'other' }));
    add(a); s.journal.persist(a);
    assert.notEqual(a.localId, id); assert.equal(a.draftId, id);
    assert.equal(s.journal.list().length, 2);
    a.dirty = false; s.journal.persist(a);
    assert.equal(s.journal.list()[0].title, 'other');
});

test('quota error is explicit, not presented as a successful local save', () => {
    const { s, a, localStorage } = setup();
    localStorage.setItem = () => { throw Error('full'); };
    assert.equal(s.journal.persist(a), false);
    assert.match(a.localIssue, /請勿關閉/);
    assert.equal(a.dirty, true);
});

test('a later pagehide of a clean tab cannot erase a second window’s updated backup', async () => {
    const gate = Promise.withResolvers(), sent = Promise.withResolvers();
    const { s, a, localStorage } = setup(async (url, init) => { sent.resolve(); await gate.promise; return response(ack(url, init)); });
    const work = s.save(a);
    await sent.promise;
    const key = s.journal.prefix + a.localId;
    const other = JSON.stringify({ ...JSON.parse(localStorage.getItem(key)), title: 'other window' });
    localStorage.setItem(key, other);
    gate.resolve();
    assert.equal(await work, true);
    s.journal.list();
    s.journal.persist(a);
    assert.equal(localStorage.getItem(key), other);
});

test('422 for an earlier sequence keeps later edits available for explicit save with a fresh key', async () => {
    const gate = Promise.withResolvers(), sent = Promise.withResolvers(), keys = [];
    const { s, a } = setup(async (url, init) => {
        keys.push(JSON.parse(init.body).request_id);
        if (keys.length === 1) { sent.resolve(); await gate.promise; return response({ success: false }, 422); }
        return response(ack(url, init));
    });
    const work = s.save(a);
    await sent.promise;
    add(a); gate.resolve();
    assert.equal(await work, false);
    assert.equal(await s.save(a), false);
    assert.equal(await s.save(a, true), true);
    assert.notEqual(keys[0], keys[1]);
    assert.equal(a.workspaceItem.card_count, 3);
});
