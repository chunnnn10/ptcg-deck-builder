'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules VUE_JS=/tmp/vue.global.prod.js CHROME=/usr/bin/google-chrome \
//   flock -w 3300 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_journey.cjs
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { chromium } = require('playwright-core');

const root = join(__dirname, '../../frontend');
const render = file => readFileSync(join(root, 'html', file), 'utf8')
    .replace(/{%\s*include\s+['"]([^'"]+)['"]\s*%}/g, (_, name) => render(name));
const html = render('index.html');
const origin = 'https://studio-journey.example.invalid';
const W = '/api/workspace/item', itemPath = W + '/sheet', validate = '/api/deck/validate';
let browser;
before(async () => {
    browser = await chromium.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome',
        args: ['--no-sandbox', '--disable-dev-shm-usage', '--disable-background-networking'] });
});
after(() => browser?.close());

// 搜尋只供應 slim payload；補面及發佈才有 printingId。兩款同名異畫刻意以 A/B/A 排列。
const [A, B, E, L] = ['H01', 'H02', 'H03', 'H04'];
const cards = [A, B, E, L].map((id, i) => ({ id, card_id: id, language: 'tw', regulation_mark: 'J',
    name: ['霧港鰩', '霧港鰩', '基本水能量', '潮位針'][i], set_code: 'BAY', set_number: `00${i+1}`,
    card_type: ['Pokémon', 'Pokémon', 'Energy', 'Trainer'][i], sub_type: ['Basic', 'Basic', 'Basic Energy', 'Item'][i],
    image_url: `/images/${id}.svg` }));
const faces = Object.fromEntries(cards.map(c => [c.id, { ...c, printingId: c.id }]));
const originalArt = i => `<svg xmlns="http://www.w3.org/2000/svg" width="240" height="336">
    <rect width="240" height="336" rx="16" fill="hsl(${150+i*39},48%,32%)"/>
    <circle cx="${40+i*36}" cy="108" r="35" fill="#ffe79a"/><path d="M0 180Q70 102 120 172T240 168V277H0" fill="#8fe6e5"/>
    <path d="M0 197L120 238L240 180V282H0" fill="#182f56"/><text x="20" y="312" fill="white" font-size="20">BAY / 00${i}</text></svg>`;
const pending = [{ name: '潮位針', code: 'BAY 004', reason: '待核對原圖', qty: 2 }];
const backup = { schemaVersion: 2, title: '潮汐來稿', format: 'standard', sourceRef: { source: 'backup' },
    lines: [{ printingId: A, qty: 1 }, { printingId: B, qty: 2 }, { printingId: A, qty: 1 }], unresolved: pending };
const order = [A, B, B, A];
const expand = lines => lines.flatMap(row => Array(row.qty).fill(row.printingId));
const sum = rows => rows.reduce((n, row) => n + row.qty, 0);
function report({ lines, unresolved = [] }) {
    const total = sum(lines) + sum(unresolved), violations = [];
    if (total !== 60) violations.push({ code: 'deck_size', total, expected: 60 });
    const basics = sum(lines.filter(row => [A, B].includes(row.printingId)));
    if (!basics) violations.push({ code: 'no_basic_pokemon' });
    if (basics > 4) violations.push({ code: 'max_copies', count: basics, limit: 4 });
    return { structure_ok: true, total_cards: total, ok: !violations.length && !unresolved.length,
        format: 'standard', rules_version: 'offline:standard:J', violations, warnings: [],
        unverified_cards: unresolved.map(({ name, qty }) => ({ name, qty, reason: 'unresolved_card' })) };
}

// 每個 context 只有甲的一份雲端文件。分享實體來自當時已儲存的版本，不從測試期望值或 Vue 倒填。
function backend() {
    const db = { owner: 'alpha', writes: [], timeline: [], shares: [], checks: [] };
    db.api = async (route, path) => {
        const req = route.request(), method = req.method(), body = req.postDataJSON();
        const reply = (json, status = 200) => route.fulfill({ json, status });
        const ok = data => reply({ success: true, ...data });
        const fail = (status, error) => reply({ success: false, error }, status);
        if (path === '/api/auth/user') return reply({ is_authenticated: true, user: { id: db.owner, username: db.owner } });
        if (path === '/api/regulation-settings') return reply({ standard_marks: ['J'] });
        if (path === '/api/search') {
            const q = new URL(req.url()).searchParams.get('q');
            return reply(cards.filter(c => q && c.name.includes(q)));
        }
        if (path === validate && method === 'POST') {
            db.checks.push(body);
            if (!body.include_faces) return ok({ validation: report(body.content) });
            const rows = body.content;
            const found = Object.fromEntries(rows.map(({ printingId: id }) => [id, faces[id]]));
            if (db.holdFaces && found[L] && found[A]) await db.holdFaces.promise;
            return ok({ faces: found, validation: report({ lines: rows }) });
        }
        if (path === '/api/deck/Q6V9X2') { // 甲的私人舊碼，只有逐張 deck，沒有 DeckV2 document
            if (db.owner !== 'alpha') return fail(404, 'not_found');
            return ok({ id: 'Q6V9X2', owner_id: 'alpha', is_public: false, name: '私人試排', release_id: null,
                share_revision: 1, card_count: 2, read_only: false, deck: [faces[L], faces[A]] });
        }
        const release = db.release;
        if (path === '/api/decks/public') return reply(release?.is_public ? [{ id: release.id, name: release.name,
            count: release.card_count, release_id: release.release_id, read_only: false, created_at: '2026-11-02T00:00:00Z',
            preview_images: release.deck.slice(0, 4).map(c => c.image_url) }] : []);
        if (release && path === '/api/deck/' + release.id) return ok(release);

        assert.equal(req.headers()['x-workspace-account'], db.owner, path);
        const item = db.owner === 'alpha' ? db.item : null;
        if (path === '/api/workspace' && method === 'GET') {
            const { content, ...summary } = item || {};
            return ok({ workspace: item ? [{ ...summary, children: [] }] : [] });
        }
        if (item && method === 'GET') {
            if (path === itemPath) return ok({ item });
            if (path === itemPath + '/timeline') return ok({ revision: item.revision, timeline: db.timeline });
            if (path === itemPath + '/shares') return ok({ shares: db.shares });
        }
        assert.equal(db.owner, 'alpha');
        assert.ok(body?.request_id && !('owner' in body), `${method} ${path}`);
        db.writes.push({ method, path, body });
        const ack = data => ok({ request_id: body.request_id, ...data });
        if (path !== W && item?.revision !== body.base_revision) return fail(409, 'revision_conflict');
        if (path === itemPath + '/publish' && method === 'POST') {
            const validation = report(item.content);
            if (!validation.ok) return fail(422, 'standard_validation_failed');
            assert.equal(body.mode, 'create');
            const link = { share_id: 'M4D7P2', share_revision: 1, release_id: 'release-1',
                source_revision: item.revision, is_public: body.is_public };
            db.shares.push({ ...link, revoked: false });
            const lines = item.content.lines.map(({ printingId, qty }) => ({ printingId, qty }));
            const document = { schemaVersion: 2, title: item.name, lines, unresolved: [], format: 'standard',
                rulesVersion: validation.rules_version, sourceRef: null };
            db.release = { ...link, id: link.share_id, name: item.name, owner_id: 'alpha', card_count: item.card_count,
                document, validation, deck: expand(lines).map(id => faces[id]), read_only: false };
            return ack({ ...link, id: link.share_id, item_id: item.id, card_count: item.card_count, rules_version: validation.rules_version });
        }
        if (path === W && method === 'POST') assert.ok(!item && body.type === 'deck' && body.parent_id === null);
        else if (item && path === itemPath && method === 'PUT') {
            if (db.failPut) { db.failPut = false; return fail(500, 'document_operation_failed'); }
        } else throw Error(`未預期的請求：${method} ${path}`);
        const validation = report(body.content), revision = (item?.revision || 0) + 1;
        db.item = { id: 'sheet', type: 'deck', name: body.name ?? item.name, parent_id: null, content: body.content,
            card_count: validation.total_cards, revision };
        const timeline = { id: `v${revision}`, item_id: 'sheet', revision, card_count: db.item.card_count,
            action: body.timeline_action || '建立', created_at: '2026-11-02T00:00:00Z' };
        db.timeline.unshift(timeline);
        return ack({ item: db.item, revision, timeline, validation });
    };
    return db;
}

async function shot(p, name) {
    if (process.env.JOURNEY_SHOTS) await p.screenshot({ path: join(process.env.JOURNEY_SHOTS, name + '.png'), animations: 'disabled' });
}
async function ready(p) {
    await p.waitForFunction(() => {
        window.vm = document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return vm?.authGeneration && vm.activeDeckTab && !vm.workspaceLoading;
    });
    assert.equal(await p.evaluate(() => vm.user?.id), 'alpha');
    assert.deepEqual(await p.evaluate(() => [...document.querySelectorAll('link[rel=stylesheet]')]
        .filter(el => !el.sheet).map(el => el.href)), []);
}
async function mount(t) {
    const db = backend(), errors = [];
    const p = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
    p.setDefaultTimeout(20000);
    p.on('pageerror', e => errors.push(e.stack || e.message));
    p.on('console', msg => {
        if (msg.type() === 'error' && !msg.text().startsWith('Failed to load resource:')) errors.push(msg.text());
    });
    p.on('dialog', d => { errors.push(d.message()); return d.dismiss(); });
    t.after(async () => {
        db.holdFaces?.resolve();
        if (!t.passed || errors.length) {
            t.diagnostic(await p.evaluate(() => document.body.innerText.slice(0, 800)));
            await shot(p, 'failure-' + t.name.slice(0, 2));
        }
        await p.close();
        assert.deepEqual(errors, []);
    });
    await p.context().route('**/*', async route => {
        const url = new URL(route.request().url()), path = url.pathname;
        try {
            if (url.origin !== origin) throw Error('攔截外站：' + url.origin);
            if (path === '/') return await route.fulfill({ body: html, contentType: 'text/html; charset=utf-8' });
            if (path === '/favicon.ico') return await route.fulfill({ status: 204 });
            const art = cards.findIndex(c => c.image_url === path);
            if (art >= 0) return await route.fulfill({ body: originalArt(art + 1), contentType: 'image/svg+xml' });
            if (path.startsWith('/static/')) {
                const file = join(root, path.slice(8));
                if (process.env.VUE_JS && path.includes('/vendor/vue-')) {
                    assert.ok(readFileSync(file).equals(readFileSync(process.env.VUE_JS)), 'Vue 必須與 index 釘選版本相同');
                    return await route.fulfill({ path: process.env.VUE_JS });
                }
                return await route.fulfill({ path: file });
            }
            return await db.api(route, path);
        } catch (e) {
            if (!p.isClosed()) errors.push(e.stack);
            await route.abort().catch(() => {});
        }
    });
    await p.goto(origin);
    await ready(p);
    return { p, db };
}

const button = (loc, name) => loc.getByRole('button', { name, exact: true });
const transfer = p => p.locator('[data-layer="匯入牌組"]');
const tab = (p, title) => p.locator(`.tab-open[title="${title}"]`);
const undo = p => p.getByTitle('復原', { exact: true }).click();
// 畫布按類型及張數排列；文件順序看實例及實際送出的 DeckV2，不以畫面排序代替。
const state = p => p.evaluate(() => vm.deckTabs.map(t => ({ id: t.id, item: t.workspaceItemId, title: t.title,
    revision: t.baseRevision, seq: t.editSeq, dirty: t.dirty, ids: t.deck.map(c => c.printingId),
    instances: t.deck.map(c => c.uniqueId), unresolved: t.meta.unresolved || [], sourceRef: t.meta.sourceRef })));
async function checkDeck(p, ids, unresolved = []) {
    const n = ids.length + sum(unresolved);
    assert.deepEqual(await p.evaluate(() => [vm.deck.map(c => c.printingId), vm.activeDeckTab.meta.unresolved || [], vm.canvasTotal]),
        [ids, unresolved, n]);
    assert.equal(await p.locator('.count-display strong').innerText(), String(n));
    assert.equal(await p.locator('.tab-open[aria-current] .tab-number').innerText(), String(n));
    assert.deepEqual(await p.locator('.pending-line b').allInnerTexts(), unresolved.map(row => `${row.name} × ${row.qty}`));
}
async function search(p, query, ...ids) {
    await p.keyboard.press('/');
    const input = p.locator('#card-search');
    await input.fill(query); await input.press('Enter');
    for (const id of ids) {
        const row = p.locator('.result-tile').filter({ hasText: 'BAY ' + faces[id].set_number });
        await button(row, '加入一張 ' + faces[id].name).click();
    }
}
async function importBackup(p) {
    await p.locator('header [title="匯入牌組"]').click();
    const layer = transfer(p);
    await layer.getByRole('combobox').selectOption('json');
    await layer.getByLabel('牌表內容').fill(JSON.stringify(backup));
    await button(layer, '預覽匯入').click();
    await button(layer, '確認匯入並保留未解行').click();
    await checkDeck(p, order, pending);
}
async function saveAs(p, name) {
    await p.locator('.save-btn').click();
    const form = p.locator('.ws-file-layer');
    await form.getByLabel('名稱', { exact: true }).fill(name);
    await button(form, '儲存至雲端').click();
    await p.waitForFunction(() => !vm.wsModal.visible && !vm.workspaceLoading && vm.activeDeckTab.workspaceItemId === 'sheet');
    assert.equal(await p.locator('.deck-title h2').innerText(), name);
}

test('01 搜尋異畫 → 畫布復原重做 → 儲存、切頁及公開 → 複製發佈版再回到不同版本的原稿', async t => {
    const { p, db } = await mount(t);
    const title = '霧港潮汐線', deck = n => [A, B, A, ...Array(n).fill(E)];
    await search(p, '霧港鰩', A, B, A);
    await search(p, '基本水能量', E);
    await button(p, '緊湊清單').click();
    await p.getByRole('button', { name: /^調整 基本水能量/ }).click();
    const input = p.getByLabel('本印刷張數');
    await input.fill('57'); await input.press('Enter');
    await checkDeck(p, deck(57));
    await undo(p); await checkDeck(p, deck(1));
    await p.getByTitle('重做', { exact: true }).click();
    await checkDeck(p, deck(57));
    await saveAs(p, title);
    assert.deepEqual(db.item.content.lines.map(r => [r.printingId, r.qty]), [[A, 1], [B, 1], [A, 1], [E, 57]]);
    await importBackup(p);
    assert.equal(await p.locator('#card-search').inputValue(), '');
    await tab(p, title).click();
    assert.equal(await p.locator('#card-search').inputValue(), '基本水能量');
    await p.locator('header [title="分享牌組"]').click();
    const share = p.locator('#sharing-panel');
    await share.getByRole('radio', { name: '公開', exact: true }).check();
    await button(share, '建立公開分享碼').click();
    const code = await share.locator('[data-live-code] code').innerText();
    assert.match(code, /^[A-Z0-9]{6}$/);
    assert.equal(await share.getByLabel('現有連結').inputValue(), `${origin}/card/${code}`);
    assert.equal(db.writes[1].body.base_revision, 1);
    await button(share, '關閉').click();

    // 修改來源後切頁觸發同步。副本應為 v1 的 60 張，不是 v2 的 59 張，亦不可覆蓋目前的未解稿。
    await button(p.locator('#deck-main'), '移除一張 基本水能量').click();
    await tab(p, backup.title).click();
    await p.waitForFunction(() => vm.deckTabs.some(t => t.workspaceItemId === 'sheet' && t.baseRevision === 2 && !t.dirty));
    const beforeCopy = await state(p);
    await button(p.locator('header'), '公開牌組').click();
    const row = p.locator('.sl-row').filter({ hasText: code });
    await button(row, '預覽 ' + title).click();
    await button(p, '核對並匯入').click();
    const layer = transfer(p);
    await button(layer, '確認匯入').waitFor();
    assert.deepEqual(await layer.locator('.transfer-lines .transfer-id').allTextContents(), [A, B, A, E]);
    assert.deepEqual(await state(p), beforeCopy);
    await shot(p, '01-public-review');
    await button(layer, '確認匯入').click();
    await checkDeck(p, deck(57));
    const tabs = await state(p), copy = tabs.at(-1);
    assert.deepEqual(tabs.slice(0, -1), beforeCopy);
    assert.deepEqual([copy.item, copy.dirty, copy.sourceRef], [null, true, { source: 'public', deck_id: code,
        release_id: db.release.release_id, share_revision: 1, source_revision: 1 }]);
    assert.equal(new Set(tabs.flatMap(t => t.instances)).size, 59 + order.length + 60);
    await tab(p, backup.title).click(); await checkDeck(p, order, pending);
    await tab(p, title).first().click(); // 發佈版同名，必須返回原來的分頁實例
    assert.equal(await p.evaluate(() => vm.activeDeckTab.id), beforeCopy[0].id);
    await checkDeck(p, deck(56));
    assert.deepEqual(await state(p), tabs);
    assert.deepEqual(expand(db.item.content.lines), deck(56));
    assert.deepEqual(db.writes.map(w => [w.method, w.path]), [['POST', W], ['POST', itemPath + '/publish'], ['PUT', itemPath]]);
});

test('02 匯入未解行 → 加卡並命名儲存 → 配對 → 兩次復原跨過首次儲存，不應連文件名也改掉', async t => {
    const { p, db } = await mount(t);
    const title = '潮汐校樣';
    await importBackup(p);
    await search(p, '基本水能量', E);
    await saveAs(p, title);
    assert.deepEqual([db.item.name, db.item.content.title, db.item.card_count], [title, title, 7]);
    assert.deepEqual(db.item.content.unresolved, pending);
    await shot(p, '02-first-save');
    await button(p.locator('.pending-line'), '配對').click();
    const id = p.getByLabel('印刷編號', { exact: true });
    await id.fill(L); await id.press('Enter');
    await button(p, '確認配對 2 張').click();
    await checkDeck(p, [...order, E, L, L]);
    await undo(p); await checkDeck(p, [...order, E], pending);
    assert.equal(await p.locator('.deck-title h2').innerText(), title);
    await undo(p); await checkDeck(p, order, pending);
    const afterUndo = await p.locator('.deck-title h2').innerText();
    t.diagnostic(`首次儲存：${title}；第二次復原後、切頁前：${afterUndo}`);
    await tab(p, '新牌組').click();
    await p.waitForFunction(() => vm.deckTabs.some(t => t.workspaceItemId === 'sheet' && !t.dirty && !t.saving));
    const put = db.writes.at(-1);
    assert.equal(put.method, 'PUT');
    t.diagnostic(JSON.stringify({ action: put.body.timeline_action, name: put.body.name, title: put.body.content.title }));
    assert.deepEqual([expand(put.body.content.lines), put.body.content.unresolved], [order, pending]);
    await p.locator('.tab-open:not([aria-current])').click();
    await p.waitForFunction(() => vm.activeDeckTab.workspaceItemId === 'sheet' && !vm.activeDeckTab.timelineLoading);
    await p.reload(); await ready(p);
    await p.waitForFunction(() => vm.activeDeckTab.workspaceItemId === 'sheet' && !vm.activeDeckTab.hydrating);
    await checkDeck(p, order, pending);
    await shot(p, '02-reopened');
    assert.deepEqual({ afterUndo, sentName: put.body.name, sentTitle: put.body.content.title,
        reopened: await p.locator('.deck-title h2').innerText() }, { afterUndo: title, sentName: undefined, sentTitle: title, reopened: title });
});

test('03 儲存失敗後查私人六碼，補面遲於切帳戶；乙看不到甲稿，甲回來才可重試原要求', async t => {
    const { p, db } = await mount(t);
    const changeAccount = async owner => {
        db.owner = owner;
        // 模擬另一個視窗變更登入狀態的通知；仍經 auth.js 重讀身分及 workspace 的真實復原路徑。
        await p.evaluate(() => window.dispatchEvent(new StorageEvent('storage', { key: 'ptcg.identity.changed' })));
        await p.waitForFunction(id => vm.user?.id === id && !vm.workspaceLoading && !vm.activeDeckTab?.hydrating, owner);
    };
    await importBackup(p);
    await saveAs(p, '只屬甲的原稿');
    db.failPut = true;
    await search(p, '基本水能量', E);
    // 等候應用本身的自動儲存，避免手動儲存與計時器同時送出兩次要求。
    await p.waitForFunction(() => vm.activeDeckTab.syncError?.status === 500 && !vm.activeDeckTab.saving);
    await checkDeck(p, [...order, E], pending);
    const failed = await state(p);
    assert.deepEqual([db.item.revision, db.item.card_count, failed.at(-1).dirty], [1, 6, true]);
    await p.locator('header [title="匯入牌組"]').click();
    await transfer(p).getByRole('combobox').selectOption('share');
    const code = transfer(p).getByLabel('分享碼', { exact: true });
    await code.fill('Q6V9X2');
    db.holdFaces = Promise.withResolvers();
    const arrival = p.waitForRequest(req => req.url() === origin + validate && req.postDataJSON().include_faces);
    await code.press('Enter');
    const lookup = await arrival;
    assert.deepEqual(lookup.postDataJSON().content.map(c => c.printingId), [L, A]);
    assert.deepEqual(await state(p), failed);
    await changeAccount('beta');
    await checkDeck(p, []);
    await search(p, '霧港鰩', B);
    const other = await state(p), checks = db.checks.length;
    db.holdFaces.resolve();
    const response = await lookup.response();
    assert.equal(response.status(), 200);
    assert.deepEqual(Object.keys((await response.json()).faces).sort(), [A, L]);
    await p.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    assert.equal(db.checks.length, checks, '過期工作不應借乙的身分再驗證甲的牌表');
    assert.deepEqual(await state(p), other);
    assert.deepEqual(await p.evaluate(() => [vm.deckTabs.length, vm.workspaceTree.length, vm.localDrafts.length,
        vm.showImportModal, vm.importText, vm.importMissingNotice]), [1, 0, 0, false, '', null]);
    await checkDeck(p, [B]);
    await changeAccount('alpha');
    await checkDeck(p, [...order, E], pending);
    assert.deepEqual(await p.evaluate(() => [vm.activeDeckTab.title, vm.activeDeckTab.paused, vm.activeDeckTab.dirty]),
        ['只屬甲的原稿', true, true]);
    assert.equal(db.writes.length, 2);
    await shot(p, '03-paused');
    await button(p, '原要求重試，再補送餘下變更').click();
    await p.waitForFunction(() => vm.activeDeckTab.baseRevision === 2 && !vm.activeDeckTab.dirty);
    assert.deepEqual(db.writes.slice(1), [db.writes[1], db.writes[1]]);
    assert.deepEqual([expand(db.item.content.lines), db.item.content.unresolved], [[...order, E], pending]);
});
