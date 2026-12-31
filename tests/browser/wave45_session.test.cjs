'use strict';
// Full page (pinned Vue, Tailwind and production JS). No HTTP requests leave the browser.
// NODE_PATH=... VUE_JS=... CHROME=... node --test tests/browser/wave45_session.test.cjs
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { chromium } = require('playwright-core');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const read = file => fs.readFileSync(path.join(__dirname, '../../frontend', file), 'utf8');
const html = read('html/index.html').replace(/{% include '([^']+)' %}/g, (_, file) => read('html/' + file));
const vue = fs.readFileSync(process.env.VUE_JS);
assert.ok(html.includes('sha384-' + createHash('sha384').update(vue).digest('base64')), 'Need the Vue version pinned by index.html');
const origin = 'http://127.0.0.1:17913'; // all paths fulfilled/aborted by Playwright, no listener required
const W = '/api/workspace/item';
const doc = (id, n = 1) => ({ schemaVersion: 2, title: id, format: 'standard', lines: [{ printingId: id, qty: n }], unresolved: [] });
const count = d => [...d.lines, ...(d.unresolved || [])].reduce((n, c) => n + c.qty, 0);
const report = d => ({ ok: count(d) === 60, structure_ok: true, total_cards: count(d),
    violations: count(d) === 60 ? [] : [{ code: 'deck_size', total: count(d), expected: 60 }], warnings: [], unverified_cards: [] });
let browser;
before(async () => { browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME || '/usr/bin/google-chrome', args: ['--no-sandbox'] }); });
after(async () => { await browser?.close(); });

function mock() {
    const store = { owner: 'alice', items: {}, calls: [], errors: [], actions: [], links: [], history: {}, acks: new Map() };
    const { items, links, history } = store;
    const create = (id, content, parent_id = null, name = id) => items[id] = {
        id, name, parent_id, type: content ? 'deck' : 'folder', content, card_count: content ? count(content) : 0, revision: 1
    };
    create('A', doc('a')); create('B', doc('b')); create('S', doc('energy', 60));
    create('group', null); create('nested', null, 'group'); create('child', doc('child'), 'nested');
    create('raw', doc('oops'));
    Object.assign(items.raw, { read_only: true, raw_content: '{broken', classification: 'damaged_json', content: null, card_count: null });
    create('pending', { ...doc('c'), unresolved: [{ name: '未配對卡', qty: 3 }] });
    const children = parent => Object.values(items).filter(item => item.parent_id === parent);
    const tree = parent => children(parent).map(({ content, raw_content, ...row }) => ({ ...row, children: tree(row.id) }));
    const descendants = id => children(id).flatMap(r => [r, ...descendants(r.id)]);
    const entry = item => ({ id: `snapshot-${item.id}`, item_id: item.id, revision: item.revision, action: '測試版本' });
    store.callsFor = (method, url) => store.calls.filter(c => c.method === method && (!url || c.url === url));
    store.next = (method, url, action) => store.actions.push({ method, url, ...action });
    store.hold = (method, url) => {
        const gate = Promise.withResolvers(), arrived = Promise.withResolvers();
        store.next(method, url, { gate, arrived });
        return { arrived: arrived.promise, release: gate.resolve };
    };
    store.api = async (route, url) => {
        const req = route.request(), method = req.method(), body = req.postDataJSON();
        store.calls.push({ method, url, body });
        const reply = (json, status = 200) => route.fulfill({ status, json });
        const fail = (status, fields) => reply({ success: false, ...fields }, status);
        if (url === '/api/auth/user') return reply({ is_authenticated: !!store.owner, user: { id: store.owner, username: store.owner } });
        if (url === '/api/auth/login') { store.owner = body.username; return reply({ success: true, user: { id: store.owner, username: store.owner } }); }
        if (url === '/api/auth/logout') {
            if (store.logoutFailed) return fail(500);
            store.owner = null; return reply({ success: true });
        }
        if (url === '/api/regulation-settings') return reply({ standard_marks: ['J'] });
        if (url === '/api/decks/public') return reply(links.filter(x => x.is_public && !x.revoked));
        if (/^\/api\/deck\/[A-Za-z0-9]{6}$/.test(url)) return reply({ success: true, id: url.split('/').at(-1), name: 'A', document: doc('public'), card_count: 1 });
        if (url !== '/api/deck/validate') {
            if (!store.owner || decodeURIComponent(req.headers()['x-workspace-account']) !== store.owner) return fail(401, { error: 'account_changed' });
            if (method !== 'GET') assert.ok(body.request_id && !('owner' in body));
        }
        const match = store.actions.findIndex(a => a.method === method && a.url === url);
        const control = match === -1 ? {} : store.actions.splice(match, 1)[0];
        if (control.status) return fail(control.status, control.error);
        if (control.abort) return route.abort();
        if (control.html) return route.fulfill({ contentType: 'text/html', body: 'not json' });
        const send = async data => {
            const result = structuredClone({ success: true, ...data });
            if (body?.request_id) {
                result.request_id = body.request_id;
                store.acks.set(body.request_id, { url, body, result });
            }
            if (control.gate) { control.arrived.resolve(); await control.gate.promise; }
            return control.lost ? route.abort() : reply(result);
        };
        if (body?.request_id && store.acks.has(body.request_id)) {
            const original = store.acks.get(body.request_id);
            assert.deepEqual([url, body], [original.url, original.body]);
            return reply(original.result);
        }
        if (url === '/api/deck/validate') {
            const faces = {};
            if (body.include_faces) for (const { printingId } of body.content) {
                faces[printingId] = { printingId, name: printingId, card_type: 'Basic Energy', image_url: `/stub/${printingId}` };
            }
            return send({ faces, validation: body.include_faces ? {} : report(body.content) });
        }
        if (url === '/api/workspace') return send({ workspace: store.owner === 'alice' ? tree(null) : [] });
        const write = item => send({ item, revision: item.revision, timeline: entry(item), validation: item.content ? report(item.content) : undefined });
        if (url === W && method === 'POST') return write(create('copy' + Object.keys(items).length, body.content, body.parent_id, body.name));
        if (url.startsWith('/api/deck/')) {
            const [, , , code, op] = url.split('/');
            const row = links.find(x => x.share_id === code);
            if (!row) return fail(404);
            if (op === 'releases') return send({ ...row, releases: history[code] || [], legacy: !history[code] });
            if (op === 'revoke') {
                assert.equal(body.base_revision, row.share_revision);
                row.revoked = true; row.is_public = false; row.share_revision++;
                return send(row);
            }
        }
        const [id, op, tid, restore] = url.slice(W.length + 1).split('/');
        const item = items[id];
        if (!item) return fail(404);
        if (method === 'GET') {
            if (!op) return send({ item });
            if (op === 'timeline') return send({ timeline: [entry(item)] });
            if (op === 'shares') return send({ shares: links.filter(link => link.item_id === id) });
            if (op === 'delete-preview') return send({ base_revision: item.revision,
                descendant_revisions: Object.fromEntries(descendants(id).map(r => [r.id, r.revision])),
                active_shares: links.filter(row => !row.revoked && row.item_id === id) });
        }
        if (body.base_revision !== item.revision) return fail(409, { error: 'revision_conflict', current_revision: item.revision });
        if (method === 'PUT' || op === 'move') {
            if (body.name) item.name = body.name;
            if ('parent_id' in body) { item.parent_id = body.parent_id; delete item.invalid_parent; }
            if (body.content) { item.content = body.content; item.card_count = count(body.content); }
            item.revision++;
            return write(item);
        }
        if (op === 'timeline' && restore === 'restore') {
            assert.equal(tid, entry(item).id);
            item.revision++; item.content = doc('restored', 4); item.card_count = 4;
            return send({ item, restored_from: tid, content: item.content, revision: item.revision, timeline: entry(item), validation: report(item.content) });
        }
        if (method === 'DELETE') {
            const deleted_ids = [id, ...descendants(id).map(r => r.id)];
            deleted_ids.forEach(key => delete items[key]);
            return send({ deleted_ids, revision: item.revision + 1 });
        }
        if (op === 'publish') {
            assert.equal(typeof body.is_public, 'boolean');
            if (item.card_count !== 60) return fail(422, { error: 'standard_validation_failed', validation: report(item.content) });
            let link;
            if (body.mode === 'update') {
                link = links.find(row => row.share_id === body.share_id);
                assert.equal(body.base_share_revision, link.share_revision);
            } else {
                assert.equal(body.mode, links.length ? 'new' : 'create');
                link = { item_id: id, share_id: 'T' + String(links.length).padStart(5, '0'), share_revision: 0, revoked: false };
                links.push(link);
                history[link.share_id] = [];
            }
            link.share_revision++; link.source_revision = item.revision; link.is_public = body.is_public;
            link.release_id = `${link.share_id}-${link.share_revision}`;
            history[link.share_id].push({ ...link, name: item.name, document: item.content });
            return send(link);
        }
        throw Error(`Unexpected request: ${method} ${url}`);
    };
    return store;
}

async function fixture(t, url = '/', owner = 'alice', layout = false) {
    // Skip the runtime CSS compiler in queue-only cases. The layout case uses it.
    const markup = layout ? html : html.replace(/<script src="[^"\n]+tailwind[^>]+><\/script>/g, '');
    const store = mock(); store.owner = owner;
    const page = await browser.newPage();
    page.setDefaultTimeout(15000);
    if (process.env.TRACE_SESSION) {
        page.on("requestfinished", req => console.log(req.url()));
        page.on("console", msg => console.log(msg.text().slice(0, 200)));
        page.on("pageerror", e => console.log(e));
    }
    page.on('dialog', d => store.cancel && d.type() === 'confirm' ? d.dismiss() : d.accept());
    page.on('pageerror', e => store.errors.push(e.stack || e.message));
    t.after(async () => { await page.close(); assert.deepEqual(store.errors, []); });
    await page.route('**/*', async route => {
        try {
            const request = route.request(), u = new URL(request.url());
            if (request.resourceType() === 'image') return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg"/>' });
            if (u.hostname === 'unpkg.com' && u.pathname.endsWith('/vue.global.prod.js')) {
                return route.fulfill({ body: vue, contentType: 'text/javascript', headers: { 'Access-Control-Allow-Origin': '*' } });
            }
            if (u.origin !== origin) return route.abort();
            if (request.resourceType() === 'document') return route.fulfill({ contentType: 'text/html', body: markup });
            if (/^\/static\/(js|css)\/[a-zA-Z0-9_./-]+\.(js|css)$/.test(u.pathname)) return route.fulfill({
                contentType: u.pathname.endsWith('.css') ? 'text/css' : 'text/javascript', body: read(u.pathname.slice('/static/'.length)) });
            if (u.pathname.startsWith('/api/')) return await store.api(route, u.pathname);
            return route.abort();
        } catch (e) { if (!page.isClosed()) store.errors.push(String(e)); await route.abort().catch(() => {}); }
    });
    const mount = async () => {
        await page.evaluate(() => { window.vm = document.querySelector('#app').__vue_app__._container._vnode.component.proxy; });
        await page.waitForFunction(() => vm.authGeneration && !vm.workspaceLoading);
    };
    await page.goto(origin + url, { waitUntil: 'domcontentloaded' }); await mount();
    const reload = async () => { await page.reload({ waitUntil: 'domcontentloaded' }); await mount(); };
    const open = async id => {
        await page.evaluate(async id => { await vm.openDeck({ id, type: 'deck' }); }, id);
        await page.waitForFunction(id => vm.activeDeckTab.workspaceItemId === id && !vm.activeDeckTab.hydrating && !vm.timelineLoading, id);
    };
    const state = (id = null) => page.evaluate(id => {
        const t = id ? vm.deckTabs.find(t => t.workspaceItemId === id) : vm.activeDeckTab;
        return t && [t.title, t.deck.length, t.baseRevision, t.dirty, t.syncError?.status ?? null];
    }, id);
    return { page, store, open, state, reload };
}
const scenario = (name, fn) => test(name, { timeout: 45000 }, fn);

scenario('Vue: double opening reads detail once, hydration + clean focus zero PUT; late ACK 2→3 and actual reload', async t => {
    const { page, store, open, state, reload } = await fixture(t);
    await page.evaluate(async () => { const a = vm.workspaceTree.find(r => r.id === 'A'); await Promise.all([vm.openDeck(a), vm.openDeck(a)]); });
    assert.equal(store.callsFor('GET', W + '/A').length, 1);
    await open('B'); await open('A');
    assert.equal(store.callsFor('PUT').length, 0);
    const hold = store.hold('PUT', W + '/A');
    await page.evaluate(() => { vm.addToDeck(vm.deck[0]); window.saved = vm.saveCurrentDeck(); });
    await hold.arrived;
    await page.evaluate(() => { vm.addToDeck(vm.deck[0]); });
    await open('B'); hold.release();
    assert.equal(await page.evaluate(() => saved), true);
    assert.deepEqual(await state(), ['B', 1, 1, false, null]);
    assert.deepEqual(await state('A'), ['A', 3, 3, false, null]);
    assert.deepEqual(store.callsFor('PUT').map(c => [c.url, c.body.base_revision, count(c.body.content)]), [[W + '/A', 1, 2], [W + '/A', 2, 3]]);
    await reload(); await open('A');
    assert.deepEqual(await state(), ['A', 3, 3, false, null]);
    assert.equal(store.callsFor('PUT').length, 2);
});

scenario('Vue: lost commit, new local edit, reload paused, exact replay then catch-up', async t => {
    const { page, store, open, state, reload } = await fixture(t);
    await open('A');
    store.next('PUT', W + '/A', { lost: true });
    assert.equal(await page.evaluate(async () => { vm.addToDeck(vm.deck[0]); return vm.saveCurrentDeck(); }), false);
    await page.evaluate(() => vm.addToDeck(vm.deck[0]));
    assert.deepEqual(await state(), ['A', 3, 1, true, 0]);
    await reload();
    assert.deepEqual(await state(), ['A', 3, 1, true, 0]);
    assert.equal(await page.evaluate(() => vm.activeDeckTab.paused), true);
    assert.equal(store.callsFor('PUT').length, 1);
    assert.equal(await page.evaluate(() => vm.saveCurrentDeck()), true);
    assert.deepEqual(await state(), ['A', 3, 3, false, null]);
    const writes = store.callsFor('PUT');
    assert.equal(writes.length, 3);
    assert.deepEqual(writes[0].body, writes[1].body);
    assert.equal(count(writes[2].body.content), 3);
});

scenario('Vue: restore waits for save, save-as freezes A even after switching to B; close blocked in-flight, cancel before sending', async t => {
    const { page, store, open, state } = await fixture(t);
    await open('B'); await open('A');
    store.cancel = true;
    assert.equal(await page.evaluate(() => vm.restoreTimeline(vm.timelineEntries[0])), false);
    store.cancel = false;
    const restore = store.hold('POST', W + '/A/timeline/snapshot-A/restore');
    await page.evaluate(() => { vm.addToDeck(vm.deck[0]); window.job = vm.restoreTimeline(vm.timelineEntries[0]); });
    await restore.arrived;
    assert.equal(store.callsFor('POST', W + '/A/timeline/snapshot-A/restore')[0].body.base_revision, 2);
    assert.equal(await page.evaluate(() => vm.closeCurrent()), false);
    await open('B'); restore.release();
    assert.equal(await page.evaluate(() => job), true);
    assert.deepEqual(await state(), ['B', 1, 1, false, null]);
    assert.deepEqual(await state('A'), ['A', 4, 3, false, null]);
    await open('A');
    await page.evaluate(() => { vm.closeSidePanel(); vm.saveAsNewDeck(null); vm.cancelWsModal(); });
    assert.equal(store.callsFor('POST', W).length, 0);
    await page.evaluate(() => { vm.saveAsNewDeck(null); vm.wsModal.name = 'copy of A'; });
    assert.equal(await page.getByRole('dialog').count(), 1, 'dialog mounted outside sidebar');
    await open('B');
    const create = store.hold('POST', W);
    await page.evaluate(() => { window.task = vm.submitWsModal(); });
    await create.arrived; create.release();
    assert.equal(await page.evaluate(() => task), true);
    assert.deepEqual(await state(), ['B', 1, 1, false, null]);
    assert.deepEqual(await state('A'), ['A', 4, 3, false, null]);
    assert.equal(store.callsFor('POST', W)[0].body.content.lines[0].printingId, 'restored');
    assert.equal(store.callsFor('PUT', W + '/B').length, 0);
});

scenario('Vue: 409 shows both revisions; cancel reload, save a separate copy, reload only with confirmation', async t => {
    const { page, store, open, state } = await fixture(t);
    await open('A');
    Object.assign(store.items.A, { revision: 4, content: doc('remote', 3), card_count: 3 });
    await page.evaluate(async () => { vm.addToDeck(vm.deck[0]); await vm.saveCurrentDeck(); });
    assert.deepEqual(await state(), ['A', 2, 1, true, 409]);
    assert.match(await page.locator('main').innerText(), /伺服器 v4/);
    assert.equal(await page.evaluate(() => vm.saveCurrentDeck()), false);
    store.cancel = true;
    assert.equal(await page.evaluate(() => vm.reloadDeck(vm.activeDeckTab)), false);
    assert.deepEqual(await state(), ['A', 2, 1, true, 409]);
    store.cancel = false;
    assert.equal(await page.evaluate(() => { vm.saveAsNewDeck(null); vm.wsModal.name = '獨立副本'; return vm.submitWsModal(); }), true);
    assert.deepEqual(await state(), ['獨立副本', 2, 1, false, null]);
    assert.deepEqual(await state('A'), ['A', 2, 1, true, 409]);
    await open('A');
    assert.equal(await page.evaluate(() => vm.reloadDeck(vm.activeDeckTab)), true);
    assert.deepEqual(await state(), ['A', 3, 4, false, null]);
    assert.equal(store.callsFor('PUT').length, 1);
});

scenario('Vue: failed PUTs keep dirty, closing asks before retaining offline, no silent replay, 401 pauses session', async t => {
    const { page, store, open, state } = await fixture(t);
    await open('A');
    await page.evaluate(() => vm.addToDeck(vm.deck[0]));
    for (const failure of [{ abort: true }, { html: true }, { status: 429 }, { status: 500 }, { status: 403 }]) {
        store.next('PUT', W + '/A', failure);
        assert.equal(await page.evaluate(() => vm.saveCurrentDeck()), false);
        assert.deepEqual(await state(), ['A', 2, 1, true, failure.status || 0]);
    }
    assert.equal(new Set(store.callsFor('PUT').map(c => c.body.request_id)).size, 1);
    store.cancel = true;
    assert.equal(await page.evaluate(() => vm.closeCurrent()), false);
    store.cancel = false;
    assert.equal(await page.evaluate(() => vm.closeCurrent()), true);
    await page.evaluate(() => { vm.recoverLocalDraft(vm.localDrafts[0]); });
    assert.deepEqual(await state(), ['A', 2, 1, true, 403]);
    await open('B');
    store.next('PUT', W + '/B', { status: 401 });
    await page.evaluate(async () => { vm.addToDeck(vm.deck[0]); await vm.saveCurrentDeck(); });
    assert.deepEqual(await state(), ['B', 2, 1, true, 401]);
    assert.equal(await page.evaluate(() => vm.sessionExpired), true);
    assert.equal(store.callsFor('PUT', W + '/A').length, 5);
});

scenario('Vue: guest local save/reload, opt-in copy after login, logout with pending ACK and different account isolation', async t => {
    const { store, page, open, state, reload } = await fixture(t, '/', null);
    const login = name => page.evaluate(async name => { vm.authForm.username = name; vm.authForm.password = 'fixture'; return vm.login(); }, name);
    await page.evaluate(() => { vm.addToDeck({ printingId: 'guestCard' }); vm.saveCurrentDeck(); vm.wsModal.name = '訪客作品'; });
    assert.equal(await page.evaluate(() => vm.submitWsModal()), true);
    assert.equal(await page.evaluate(() => vm.openSaveModal()), false);
    await reload();
    assert.deepEqual(await state(), ['訪客作品', 1, 0, true, null]);
    assert.equal(store.calls.filter(c => c.url.startsWith('/api/workspace')).length, 0);
    const guest = await page.evaluate(() => vm.getSessionId());
    assert.equal(await login('alice'), true);
    await page.waitForFunction(() => vm.workspaceTree.length);
    assert.notEqual(await page.evaluate(() => vm.getSessionId()), guest);
    assert.equal(await page.evaluate(() => vm.guestDrafts.length), 1);
    assert.equal(store.callsFor('POST', W).length, 0);
    await page.evaluate(() => { vm.recoverLocalDraft(vm.guestDrafts[0], true); });
    assert.deepEqual(await state(), ['訪客作品', 1, 0, true, null]);
    await open('A');
    const hold = store.hold('PUT', W + '/A');
    await page.evaluate(() => {
        vm.aiInput = 'private'; vm.importText = 'private'; vm.publicDecks = [{ name: 'private' }];
        vm.addToDeck(vm.deck[0]); window.saveA = vm.saveCurrentDeck();
    });
    await hold.arrived;
    assert.equal(await page.evaluate(() => vm.logout()), true);
    assert.equal(await login('bob'), true);
    hold.release();
    assert.equal(await page.evaluate(() => saveA), false);
    await page.waitForFunction(() => !vm.workspaceLoading);
    assert.deepEqual(await page.evaluate(() => [vm.user.username, vm.localDrafts.length, vm.deckTabs.length, vm.deck.length,
        vm.aiInput, vm.importText, vm.publicDecks.length, vm.workspaceTree.length]), ['bob', 0, 1, 0, '', '', 0, 0]);
    assert.equal(await page.evaluate(() => vm.logout()), true);
    assert.equal(await login('alice'), true);
    await page.waitForFunction(() => !vm.workspaceLoading);
    assert.deepEqual(await state('A'), ['A', 2, 1, true, null]);
    assert.equal(store.callsFor('PUT').length, 1);
});

scenario('Vue: freeze publication until ACK, double submit, lost response, clipboard, update/new/revoke and legacy management', async t => {
    const { page, store, open, state } = await fixture(t);
    await open('B'); await open('S');
    const path = W + '/S/publish', hold = store.hold('PUT', W + '/S');
    await page.evaluate(async () => {
        vm.removeCardInstance(vm.deck[0].uniqueId); vm.addToDeck(vm.deck[0]);
        await vm.openSaveModal(); vm.saveIsPublic = 'false';
    });
    assert.equal(await page.evaluate(() => vm.submitSaveDeck()), false, 'reject string boolean');
    store.next('POST', path, { lost: true });
    await page.evaluate(() => { vm.saveIsPublic = true; window.double = Promise.all([vm.submitSaveDeck(), vm.submitSaveDeck()]); });
    await hold.arrived;
    assert.equal(store.callsFor('POST', path).length, 0);
    await open('B'); hold.release();
    assert.deepEqual(await page.evaluate(() => double), [false, false]);
    assert.equal(store.callsFor('POST', path).length, 1);
    assert.equal(store.callsFor('POST', path)[0].body.base_revision, 2);
    assert.equal(await page.evaluate(() => !!vm.share.retry), true);
    assert.equal(await page.evaluate(() => { vm.publicDecks = [{ id: 'stale' }]; return vm.submitSaveDeck(); }), true);
    const code = await page.evaluate(() => vm.savedDeckId);
    assert.equal(await page.evaluate(() => vm.publicDecks.length), 0, 'public cache invalidated');
    assert.deepEqual(store.callsFor('POST', path)[0].body, store.callsFor('POST', path)[1].body);
    assert.equal(store.links.length, 1);
    assert.deepEqual(await state(), ['B', 1, 1, false, null]);
    assert.equal(await page.evaluate(() => {
        Object.defineProperty(navigator, 'clipboard', { value: { writeText() { throw Error('permission'); } } });
        return vm.copyShareLink();
    }), false);
    assert.match(await page.evaluate(() => vm.share.copyStatus), /毋須再次發佈/);
    assert.equal(await page.evaluate(() => vm.submitSaveDeck()), false);
    assert.equal(store.callsFor('POST', path).length, 2);
    await page.evaluate(() => vm.closeSharing()); await open('S');
    await page.evaluate(async () => { await vm.openSaveModal(); });
    assert.deepEqual(await page.evaluate(() => [vm.share.choice, vm.saveIsPublic]), ['', false]);
    assert.equal(await page.evaluate(() => vm.submitSaveDeck()), false);
    assert.deepEqual(await page.evaluate(id => { vm.share.choice = 'update:' + id;
        return Promise.all([vm.submitSaveDeck(), vm.submitSaveDeck()]); }, code), [true, false]);
    assert.deepEqual(store.history[code].map(r => r.is_public), [true, false]);
    assert.equal(await page.evaluate(async () => { vm.closeSharing(); await vm.openSaveModal(); vm.share.choice = 'new'; return vm.submitSaveDeck(); }), true);
    assert.equal(store.links.length, 2);
    store.cancel = true;
    assert.equal(await page.evaluate(() => vm.revokeShare(vm.share.shares[0])), false);
    store.cancel = false;
    assert.equal(await page.evaluate(() => vm.revokeShare(vm.share.shares[0])), true);
    assert.deepEqual(await page.evaluate(() => [vm.share.history.revoked, vm.share.history.releases.length, vm.savedDeckId]), [true, 2, '']);
    assert.equal(store.callsFor('POST', `/api/deck/${code}/revoke`)[0].body.base_revision, 2);
    assert.equal(store.links[1].revoked, false);
    store.links.push({ share_id: 'old-id', share_revision: 1, revoked: false });
    await page.evaluate(async () => { vm.closeSharing(); vm.openShareManagement(); await vm.readReleases('old-id'); });
    assert.match(await page.getByRole('dialog').innerText(), /舊分享碼/);
    assert.equal(await page.evaluate(() => vm.revokeShare(vm.share.history)), true);
    assert.equal(store.links.at(-1).revoked, true);
    assert.equal(store.callsFor('PUT', W + '/B').length, 0);
});

scenario('Vue: stale share dialog cannot publish after reload; 422 validation and 409 share conflict re-read', async t => {
    const { page, store, open } = await fixture(t);
    await open('A');
    await page.evaluate(async () => { await vm.openSaveModal(); await vm.reloadDeck(vm.activeDeckTab); });
    assert.equal(await page.evaluate(() => vm.submitSaveDeck()), false);
    assert.equal(store.callsFor('POST', W + '/A/publish').length, 0);
    assert.equal(await page.evaluate(async () => { vm.closeSharing(); await vm.openSaveModal(); return vm.submitSaveDeck(); }), false);
    assert.match(await page.getByRole('dialog').innerText(), /deck_size/);
    await page.evaluate(() => vm.closeSharing()); await open('S');
    store.next('POST', W + '/S/publish', { status: 409, error: { error: 'share_conflict', current_share_revision: 5 } });
    assert.equal(await page.evaluate(async () => { await vm.openSaveModal(); return vm.submitSaveDeck(); }), false);
    assert.match(await page.evaluate(() => vm.share.error), /v5/);
    assert.equal(store.callsFor('GET', W + '/S/shares').length, 2);
});

scenario('Vue: guest URL six-code preserves case and opens unbound copy via G, longer and slash paths never truncated', async t => {
    const { page, store } = await fixture(t, '/card/aB12Cd', null);
    await page.waitForFunction(() => vm.importMissingNotice?.pendingConfirm);
    assert.equal(await page.evaluate(() => vm.confirmImport()), true);
    assert.deepEqual(await page.evaluate(() => [vm.activeDeckTab.title, vm.activeDeckTab.workspaceItemId, vm.deck[0].printingId,
        vm.activeDeckTab.dirty, vm.saveIsPublic]), ['A', null, 'public', true, false]);
    for (const path of ['/card/aB12Cd7', '/card/aB12Cd/']) {
        await page.goto(origin + path, { waitUntil: 'domcontentloaded' });
        await page.waitForFunction(() => document.querySelector('#app').__vue_app__._container._vnode.component.proxy.authGeneration);
    }
    assert.deepEqual(store.callsFor('GET').filter(c => c.url.startsWith('/api/deck/')).map(c => c.url), ['/api/deck/aB12Cd']);
});

scenario('Vue: text append cancelled while awaiting hydrate, importing a new tab flushes the previous document once', async t => {
    const { page, store, open, state } = await fixture(t);
    await open('B'); await open('A');
    const hold = store.hold('POST', '/api/deck/validate');
    await page.evaluate(() => {
        vm.openImportModal(); vm.importIntoNewTab = false; vm.importText = '水能量 [TW|water] 1'; window.imported = vm.startImport();
    });
    await hold.arrived; await open('B');
    await page.evaluate(() => vm.cancelImport()); hold.release();
    await page.evaluate(() => imported);
    assert.equal(await page.evaluate(() => vm.confirmImport()), false);
    assert.deepEqual(await state(), ['B', 1, 1, false, null]);
    assert.deepEqual(await state('A'), ['A', 1, 1, false, null]);
    await open('A');
    await page.evaluate(() => { vm.addToDeck(vm.deck[0]); vm.openImportedDeckTab({ title: '匯入副本', cards: vm.deck }); });
    await page.waitForFunction(() => vm.deckTabs.find(t => t.title === 'A').ackedSeq === 1);
    assert.deepEqual(await state(), ['匯入副本', 2, 0, true, null]);
    assert.deepEqual(store.callsFor('PUT').map(c => c.url), [W + '/A']);
});

scenario('Vue: read-only raw damage, unresolved quantities, hydrate retry and validation leave storage unchanged', async t => {
    const { store, page, open } = await fixture(t);
    await open('raw');
    const text = await page.locator('main').innerText();
    assert.match(text, /\{broken/); assert.doesNotMatch(text, /尚未有卡片/);
    assert.equal(await page.evaluate(() => vm.addToDeck({ printingId: 'x' })), false);
    assert.equal(await page.evaluate(() => vm.saveAsNewDeck(null)), false);
    store.next('POST', '/api/deck/validate', { abort: true });
    await open('pending');
    assert.match(await page.locator('main').innerText(), /未配對卡 × 3/);
    assert.deepEqual(await page.evaluate(() => [vm.tabCount(vm.activeDeckTab), !!vm.activeDeckTab.hydrateIssue]), [4, true]);
    await page.evaluate(async () => { await vm.hydrate(vm.activeDeckTab); await vm.validateTab(vm.activeDeckTab); });
    assert.deepEqual(await page.evaluate(() => [vm.activeDeckTab.validation.total_cards, vm.activeDeckTab.editSeq]), [4, 0]);
    assert.equal(store.callsFor('PUT').length, 0);
    await page.evaluate(() => { vm.addToDeck(vm.deck[0]); return vm.saveCurrentDeck(); });
    assert.equal(store.items.pending.card_count, 5);
    assert.deepEqual(store.items.pending.content.unresolved, [{ name: '未配對卡', qty: 3 }]);
});

scenario('Vue + Tailwind: nested DOM drop once, prevent unsafe subtree delete, close only deleted_ids, mobile width', async t => {
    const { page, store, open, state } = await fixture(t, '/', 'alice', true);
    const item = id => page.locator('.workspace-item').filter({ has: page.locator(`[title="${id}"]`) });
    await item('group').click(); await item('nested').click();
    await page.evaluate(() => {
        const dataTransfer = new DataTransfer();
        const drag = (id, event) => document.querySelector(`.workspace-item [title="${id}"]`).closest('.workspace-item')
            .dispatchEvent(new DragEvent(event, { bubbles: true, cancelable: true, dataTransfer }));
        drag('A', 'dragstart'); drag('nested', 'dragover'); drag('nested', 'drop');
    });
    await page.waitForFunction(() => vm.workspaceTree.find(n => n.id === 'group').children[0].children.length === 2);
    assert.deepEqual(store.callsFor('POST', W + '/A/move').map(c => c.body.parent_id), ['nested']);
    await open('B'); await open('child'); await open('A');
    const remove = () => page.evaluate(() => vm.deleteItem(vm.workspaceTree.find(r => r.id === 'group')));
    await page.evaluate(() => vm.addToDeck(vm.deck[0]));
    assert.equal(await remove(), false);
    assert.match(await page.evaluate(() => vm.workspaceError), /草稿/);
    await page.evaluate(() => vm.saveCurrentDeck());
    store.links.push({ item_id: 'group', share_id: 'PRIVATE', revoked: false, is_public: false });
    assert.equal(await remove(), false);
    assert.match(await page.evaluate(() => vm.workspaceError), /PRIVATE/);
    store.links[0].revoked = true;
    store.cancel = true; assert.equal(await remove(), false);
    assert.equal(store.callsFor('DELETE').length, 0);
    store.cancel = false;
    assert.equal(await remove(), true);
    assert.deepEqual(store.callsFor('DELETE')[0].body.descendant_revisions, { nested: 1, child: 1, A: 3 });
    assert.deepEqual(await page.evaluate(() => vm.deckTabs.map(t => t.workspaceItemId).filter(Boolean)), ['B']);
    assert.deepEqual(await state('B'), ['B', 1, 1, false, null]);
    await page.setViewportSize({ width: 360, height: 690 });
    await page.waitForFunction(() => !vm.isDesktop);
    await page.evaluate(() => { vm.closeSidePanel(); vm.openSaveModal(); });
    await page.getByRole('dialog').waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
});

scenario('Vue: background timer persists once, manual close flushes the next edit and rename stays on the original item', async t => {
    const { store, page, open, state } = await fixture(t);
    await open('B'); await open('A');
    await page.evaluate(() => vm.addToDeck(vm.deck[0]));
    await page.waitForFunction(() => !vm.activeDeckTab.dirty && vm.activeDeckTab.baseRevision === 2);
    assert.equal(store.callsFor('PUT', W + '/A').length, 1);
    await page.evaluate(() => { vm.openRenameModal(vm.workspaceTree.find(r => r.id === 'A')); vm.wsModal.name = 'Renamed'; });
    await open('B');
    assert.equal(await page.evaluate(() => vm.submitWsModal()), true);
    assert.deepEqual(await state('A'), ['Renamed', 2, 3, false, null]);
    assert.deepEqual(await state(), ['B', 1, 1, false, null]);
    await open('A');
    assert.equal(await page.evaluate(() => { vm.addToDeck(vm.deck[0]); return vm.closeCurrent(); }), true);
    assert.equal(store.items.A.card_count, 3);
    assert.deepEqual(store.callsFor('PUT', W + '/A').map(c => c.body.base_revision), [1, 2, 3]);
    assert.equal(await state('A'), undefined);
    assert.equal(store.callsFor('PUT', W + '/B').length, 0);
});

scenario('Vue: first save lost response retries same create key; active B never rebound, sharing asks again', async t => {
    const { store, page, open, state } = await fixture(t);
    await open('B');
    await page.evaluate(() => { vm.openImportedDeckTab({ title: 'My draft', cards: vm.deck }); vm.openSaveModal(); });
    await open('B');
    store.next('POST', W, { lost: true });
    assert.equal(await page.evaluate(() => vm.submitWsModal()), false);
    assert.equal(await page.evaluate(() => vm.wsModal.uncertain), true);
    assert.equal(await page.evaluate(() => vm.submitWsModal()), true);
    assert.deepEqual(store.callsFor('POST', W)[0].body, store.callsFor('POST', W)[1].body);
    assert.deepEqual(await state(), ['B', 1, 1, false, null]);
    assert.deepEqual(await page.evaluate(() => [vm.share.title, vm.saveIsPublic, vm.shareSource.dirty]), ['My draft', false, false]);
    assert.equal(store.calls.filter(c => c.url.endsWith('/publish')).length, 0);
    assert.equal(Object.values(store.items).filter(r => r.name === 'My draft').length, 1);
});

scenario('Vue: tree refresh does not overwrite dirty, late detail cannot steal focus, invalid parent requires explicit repair', async t => {
    const { store, page, open, state } = await fixture(t);
    await open('B');
    const prior = await page.evaluate(() => vm.workspaceTree.length);
    store.next('GET', '/api/workspace', { html: true });
    assert.equal(await page.evaluate(() => vm.loadWorkspace()), false);
    assert.deepEqual(await page.evaluate(() => [vm.workspaceTree.length, !!vm.treeIssue]), [prior, true]);
    const held = store.hold('GET', W + '/A');
    await page.evaluate(() => { window.oldRead = vm.openDeck(vm.workspaceTree.find(r => r.id === 'A')); });
    await held.arrived;
    await open('B'); held.release();
    assert.equal(await page.evaluate(() => oldRead), null);
    assert.deepEqual(await state(), ['B', 1, 1, false, null]);
    store.items.B.content = doc('updated', 2); store.items.B.card_count = 2; store.items.B.revision++;
    await page.evaluate(() => vm.loadWorkspace());
    await page.waitForFunction(() => vm.activeDeckTab.baseRevision === 2 && !vm.activeDeckTab.locked);
    assert.deepEqual(await state(), ['B', 2, 2, false, null]);
    await page.evaluate(() => vm.addToDeck(vm.deck[0]));
    store.items.B.revision++; store.items.A.invalid_parent = true;
    await page.evaluate(() => vm.loadWorkspace());
    assert.deepEqual(await state(), ['B', 3, 2, true, 409]);
    await open('A');
    assert.equal(await page.evaluate(() => { vm.addToDeck(vm.deck[0]); return vm.saveCurrentDeck(); }), false);
    assert.equal(store.callsFor('PUT').length, 0);
    assert.equal(await page.evaluate(() => vm.moveItem('A', null)), true);
    assert.deepEqual(await state(), ['A', 2, 2, true, null]);
    assert.equal(await page.evaluate(() => vm.activeDeckTab.paused), true);
    assert.equal(await page.evaluate(() => vm.saveCurrentDeck()), true);
    assert.deepEqual(await state(), ['A', 2, 3, false, null]);
    assert.equal(store.callsFor('PUT', W + '/B').length, 0);
});

scenario('Vue: cancelled or failed logout retains the draft; another window changing the login clears private caches', async t => {
    const { page, store, open } = await fixture(t);
    await open('A');
    await page.evaluate(() => { vm.openImportedDeckTab({ title: 'private local draft', cards: vm.deck }); });
    store.cancel = true;
    assert.equal(await page.evaluate(() => vm.logout()), false);
    assert.equal(store.callsFor('POST', '/api/auth/logout').length, 0);
    store.cancel = false; store.logoutFailed = true;
    assert.equal(await page.evaluate(() => vm.logout()), false);
    assert.equal(await page.evaluate(() => vm.activeDeckTab.title), 'private local draft');
    store.owner = 'bob';
    await page.evaluate(() => { window.dispatchEvent(new StorageEvent('storage', { key: 'ptcg.identity.changed' })); });
    await page.waitForFunction(() => vm.user?.id === 'bob' && !vm.workspaceLoading);
    assert.deepEqual(await page.evaluate(() => [vm.localDrafts.length, vm.guestDrafts.length, vm.workspaceTree.length,
        vm.deck.length, vm.deckTabs.length]), [0, 0, 0, 0, 1]);
    assert.equal(store.callsFor('POST', W).length, 0);
    assert.equal(store.callsFor('PUT').length, 0);
});
