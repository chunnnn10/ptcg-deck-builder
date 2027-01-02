'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules flock -w 600 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_bridge.cjs
// Set BRIDGE_SHOTS to save offline acceptance screenshots. No network or user profile.
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright-core');
const root = path.join(__dirname, '../../frontend');
const html = name => fs.readFileSync(path.join(root, 'html', name), 'utf8');
const index = html('index.html').replace(/{% include '([^']+)' %}/g, (_, file) => html(file));
const origin = 'https://bridge.test';
const key = 'ptcg_battle_bridge_deck_v1';
const demo = { art_sources: { remote: false }, catalog: { logical_card_count: 0, printing_count: 0 }, decks: [] };
const lines = [{ printingId: 'tw:1008', qty: 1 }, { printingId: 'tw:10064', qty: 2 },
    { printingId: 'tw:10088', qty: 1 }, { printingId: 'tw:10064', qty: 1 }, { printingId: 'demo:energy::basic::fire', qty: 55 }];
const dialog = p => p.locator('.bridge-layer [role=dialog]');
const launch = p => p.locator('#btn-send-to-battle');
const proceed = p => dialog(p).locator('.btn.primary');
const waitReady = p => p.locator('#start:enabled').waitFor();
async function shot(p, name) {
    if (!process.env.BRIDGE_SHOTS) return;
    await p.evaluate(() => document.fonts.ready);
    await p.screenshot({ path: path.join(process.env.BRIDGE_SHOTS, `${name}.png`), animations: 'disabled' });
}
let browser;
before(async () => {
    browser = await chromium.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome',
        args: ['--no-sandbox', '--disable-dev-shm-usage', '--disable-background-networking'] });
});
after(() => browser?.close());

async function editor(t, width = 1440, opts = {}) {
    const mobile = width < 768;
    const ctx = await browser.newContext({ viewport: { width, height: mobile ? 720 : 900 },
        hasTouch: mobile, isMobile: mobile, serviceWorkers: 'block' });
    ctx.setDefaultTimeout(45000);
    const errors = [];
    ctx.on('page', p => p.on('pageerror', e => errors.push(e.message)));
    t.after(async () => { await ctx.close(); assert.deepEqual(errors, []); });
    await ctx.route('**/*', async route => {
        const req = route.request(), url = new URL(req.url()), file = url.pathname;
        if (url.origin === origin) {
            if (file === '/') return route.fulfill({ body: index, contentType: 'text/html; charset=utf-8' });
            if (file === '/battle') return route.fulfill({ body: html('battle.html'), contentType: 'text/html; charset=utf-8' });
            if (file.startsWith('/static/') || /^\/(js|css|assets)\//.test(file)) {
                const local = path.join(root, file.replace(/^\/static\//, ''));
                if (fs.existsSync(local)) return route.fulfill({ path: local });
            }
            if (file === '/favicon.ico') return route.fulfill({ status: 204 });
            if (file === '/api/auth/user') {
                const user = opts.user;
                if (opts.authWait) await opts.authWait;
                return route.fulfill({ json: { is_authenticated: !!user, user } });
            }
            if (file === '/api/workspace') return route.fulfill({ json: { success: true, workspace: [] } });
            if (file === '/api/battle/demo-decks') {
                if (opts.lobbyWait) await opts.lobbyWait;
                return route.fulfill({ json: demo });
            }
            if (['/api/battle/workspace-decks', '/api/battle/public-decks'].includes(file)) return route.fulfill({ json: { decks: [] } });
            if (file === '/api/battle/matches') {
                opts.spec = req.postDataJSON().deck1;
                return route.fulfill({ status: 422, json: { error: '只驗證轉交內容' } });
            }
        }
        errors.push(`${req.method()} ${req.url()}`);
        return route.abort();
    });
    const p = await ctx.newPage();
    await p.goto(origin);
    await p.waitForFunction(() => {
        window.v = document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return v?.authGeneration && v.activeDeckTab;
    });
    return p;
}
async function load(p, title = '星海航線', rows = lines) {
    return p.evaluate(({ title, lines }) => {
        const { cards, meta } = DeckCodec.decode({ schemaVersion: 2, title, lines, sourceRef: { token: 'not-for-transfer' } });
        v.openImportedDeckTab({ title, cards, meta });
        return [v.activeDeckTab.editSeq, v.activeDeckTab.historyIndex, v.deck.map(c => c.uniqueId)];
    }, { title, lines: rows });
}
async function open(p) {
    const [lobby] = await Promise.all([p.waitForEvent('popup'), proceed(p).click()]);
    await waitReady(lobby);
    return lobby;
}
async function clean(p) {
    assert.equal(await p.evaluate(k => localStorage.getItem(k), key), null);
}
async function readSpec(lobby) {
    return lobby.evaluate(async () => (await import('/js/pctgweb/lobby.js')).buildDeckSpec(1));
}

test('桌面：精簡 DeckV2 → 真實 lobby.js 選擇玩家 1 → 牌表及 /matches 的 cards 一致；不留暫存', async t => {
    const opts = { user: { id: 441, username: '測試甲' } };
    const p = await editor(t, 1440, opts);
    const state = await load(p);
    await p.evaluate(() => { sessionStorage.setItem('ptcg.editor.v1.test.requests', 'not-for-transfer'); });
    await launch(p).click();
    assert.match(await dialog(p).innerText(), /星海航線[\s\S]*60 張/);
    await clean(p);
    for (const w of [280, 520, 344]) {
        await p.evaluate(w => { v.sidePanelWidth = w; }, w);
        const box = await dialog(p).boundingBox();
        assert.ok(box.width <= 440 && box.x >= 0 && box.x + box.width <= 1440);
    }
    await shot(p, 'desktop-1440-confirm');
    const lobby = await open(p);
    await lobby.locator('#bridge-banner:not([hidden])').waitFor();
    assert.equal(lobby.url(), origin + '/battle?from=builder');
    assert.equal(await lobby.evaluate(() => window.opener === null), true);
    assert.deepEqual(await lobby.evaluate(() => Object.keys(sessionStorage).filter(k => k.startsWith('ptcg.editor.'))), []);
    assert.equal(await p.evaluate(() => sessionStorage.getItem('ptcg.editor.v1.test.requests')), 'not-for-transfer');
    const spec = await readSpec(lobby);
    assert.deepEqual(spec.cards.map(c => [c.printing_id, c.count]), [['tw:1008', 1], ['tw:10064', 3], ['tw:10088', 1], ['demo:energy::basic::fire', 55]]);
    assert.doesNotMatch(JSON.stringify(spec), /not-for-transfer|uniqueId|instanceId|sourceRef|sessionId|測試甲/);
    await clean(lobby);
    await clean(p);
    await dialog(p).waitFor({ state: 'hidden' });
    assert.deepEqual(await p.evaluate(() => [v.activeDeckTab.editSeq, v.activeDeckTab.historyIndex, v.deck.map(c => c.uniqueId)]), state);
    await lobby.locator('#seat-body-1 .deck-list-btn').click();
    assert.match(await lobby.locator('#zone').innerText(), /60 張/);
    assert.equal(await lobby.locator('#choices button').count(), 4);
    await lobby.locator('#close').click();
    await Promise.all([lobby.waitForResponse('**/api/battle/matches'), lobby.locator('#start').click()]);
    assert.deepEqual(opts.spec, spec);
    await lobby.getByRole('button', { name: '清除暫存' }).click();
    await lobby.locator('#bridge-banner').waitFor({ state: 'hidden' });
});

for (const width of [360, 390]) test(`${width} 觸控與鍵盤：空牌組、工具選單、長標題、焦點及張數警告`, async t => {
    const p = await editor(t, width);
    await launch(p).tap();
    assert.equal(await dialog(p).getByRole('link').getAttribute('href'), '/battle');
    await p.keyboard.press('Escape');
    assert.equal(await p.evaluate(() => document.activeElement.id), 'btn-send-to-battle');
    const title = width === 360 ? '星海航線 · 主力未定' : '星海航線' + 'ABC123'.repeat(80);
    await load(p, title, [{ printingId: 'tw:10064', qty: width === 360 ? 59 : 61 }]);
    await p.locator('#show-tools').tap();
    await p.locator('#find-tool').fill('用此牌組對戰');
    await p.keyboard.press('Enter');
    await dialog(p).waitFor();
    assert.match(await dialog(p).innerText(), width === 360 ? /還欠 1 張/ : /多了 1 張/);
    assert.equal(await dialog(p).evaluate(d => d.contains(document.activeElement)), true);
    assert.ok(await launch(p).evaluate(el => el.offsetWidth >= 44 && el.offsetHeight >= 44));
    await p.keyboard.press('Shift+Tab');
    assert.equal(await proceed(p).evaluate(el => el === document.activeElement), true);
    await p.keyboard.press('Tab');
    assert.equal(await dialog(p).locator('[data-dismiss]').evaluate(el => el === document.activeElement), true);
    await shot(p, `mobile-${width}-review`);
    for (const height of [720, 336]) {
        await p.setViewportSize({ width, height });
        assert.ok(await dialog(p).evaluate(d => d.scrollWidth <= d.clientWidth && [...d.querySelectorAll('button')].every(b => {
            const box = b.getBoundingClientRect();
            return box.width >= 44 && box.height >= 44 && box.left >= 0 && box.right <= innerWidth && box.top >= 0 && box.bottom <= innerHeight;
        })));
    }
    await p.keyboard.press('Escape');
    await dialog(p).waitFor({ state: 'hidden' });
    assert.equal(await p.evaluate(() => document.activeElement.id), 'show-tools');
    await clean(p);
    await p.setViewportSize({ width, height: 720 });
    await launch(p).tap();
    await dialog(p).getByRole('button', { name: '返回組牌器' }).tap();
    await clean(p);
    assert.equal(p.context().pages().length, 1);
    if (width === 360) {
        await launch(p).tap();
        const [child] = await Promise.all([p.waitForEvent('popup'), proceed(p).tap()]);
        await child.locator('#bridge-banner:not([hidden])').waitFor();
        assert.match(await child.locator('#bridge-banner').innerText(), /59 張/);
        assert.equal((await readSpec(child)).cards[0].count, 59);
        await clean(p);
    }
});

test('讀取中、未解行及唯讀均不開分頁，彈窗被擋、寫入失敗可再試', async t => {
    const p = await editor(t, 390);
    await load(p);
    await p.evaluate(() => { v.activeDeckTab.hydrating = true; });
    await launch(p).tap();
    assert.match(await dialog(p).innerText(), /正在讀取牌組/);
    await p.evaluate(() => { v.activeDeckTab.hydrating = false; v.activeDeckTab.meta.unresolved = [{ name: '待核', qty: 4 }]; });
    await proceed(p).tap();
    assert.match(await dialog(p).innerText(), /尚有 4 張待核對/);
    await shot(p, 'mobile-390-unresolved');
    await p.keyboard.press('Escape');
    await p.evaluate(() => { v.activeDeckTab.meta.unresolved = []; v.activeDeckTab.readOnly = true; });
    await launch(p).tap();
    assert.match(await dialog(p).innerText(), /只供檢視/);
    await p.keyboard.press('Escape');
    await p.evaluate(() => { v.activeDeckTab.readOnly = false; window.realOpen = window.open; window.open = () => null; });
    await launch(p).tap();
    await proceed(p).tap();
    assert.match(await dialog(p).innerText(), /未能開啟新分頁/);
    assert.equal(p.context().pages().length, 1);
    await clean(p);
    await p.evaluate(() => {
        window.open = realOpen;
        // Fill only this disposable offline context. Exercise Chrome's native
        // QuotaExceededError rather than substituting a storage implementation.
        for (let size = 8388608; size >= 32; size /= 2) {
            try { localStorage.setItem(`quota-${size}`, 'x'.repeat(size)); }
            catch (e) { if (e.name !== 'QuotaExceededError') throw e; }
        }
        try { localStorage.setItem('quota-probe', 'x'.repeat(256)); }
        catch (e) { if (e.name === 'QuotaExceededError') return; throw e; }
        throw Error('The offline browser did not reach its storage quota');
    });
    await proceed(p).tap();
    assert.match(await dialog(p).innerText(), /帶入對戰大廳/);
    const [child] = await Promise.all([p.waitForEvent('popup'), proceed(p).tap()]);
    await waitReady(child);
    await p.waitForFunction(() => !document.querySelector('.bridge-layer')?.innerText.includes('正在開啟對戰大廳'));
    assert.match(await p.locator('body').evaluate(body => body.querySelector('.bridge-layer')?.innerText || 'missing feedback'), /未能使用本機儲存/);
    assert.equal(await child.locator('#bridge-banner').isVisible(), false);
    await p.evaluate(() => Object.keys(localStorage).filter(k => k.startsWith('quota-')).forEach(k => localStorage.removeItem(k)));
    await clean(p);
    await shot(p, 'mobile-390-storage');
    await proceed(p).tap();
    assert.match(await dialog(p).innerText(), /星海航線/);
});

test('慢大廳及換分頁再切回，待交資料不得延遲寫入', async t => {
    const pause = Promise.withResolvers();
    const p = await editor(t, 1440, { lobbyWait: pause.promise });
    await load(p);
    await launch(p).click();
    const [child] = await Promise.all([p.waitForEvent('popup'), proceed(p).click()]);
    await dialog(p).filter({ hasText: '正在開啟對戰大廳' }).waitFor();
    await clean(p);
    await p.evaluate(() => {
        const first = v.activeDeckTabId;
        v.activateDeckTab(v.deckTabs[0].id);
        v.activateDeckTab(first);
    });
    pause.resolve();
    await dialog(p).waitFor({ state: 'hidden' });
    await waitReady(child);
    await clean(p);
    assert.equal(await child.locator('#bridge-banner').isVisible(), false);
    assert.notEqual(await child.locator('#seat-summary-1').textContent(), '星海航線');
});

test('已交付後由另一分頁換帳：上一帳戶牌表不再可選，重新開大廳亦沒有舊牌組', async t => {
    const opts = { user: { id: 100, username: '甲' } };
    const p = await editor(t, 1440, opts);
    await load(p, '只屬甲的牌表');
    await launch(p).click();
    const lobby = await open(p);
    await lobby.locator('#bridge-banner:not([hidden])').waitFor();
    const other = await p.context().newPage();
    opts.user = { id: 101, username: '乙' };
    await other.goto(origin);
    await other.evaluate(() => localStorage.setItem('ptcg.identity.changed', 'test-change'));
    await p.waitForFunction(() => v.user?.id === 101);
    await lobby.locator('#bridge-banner').waitFor({ state: 'hidden' });
    await assert.rejects(readSpec(lobby), /尚未帶入/);
    assert.doesNotMatch(await lobby.locator('#lobby').innerText(), /只屬甲/);
    await clean(p);
    await other.goto(origin + '/battle?from=builder');
    await waitReady(other);
    assert.equal(await other.locator('#bridge-banner').isVisible(), false);
    assert.doesNotMatch(await other.locator('#lobby').innerText(), /只屬甲/);
});

test('只有 cookie 改變、未收到登出事件亦不可交付；重試前切換帳戶會清除確認', async t => {
    const opts = { user: { id: 100, username: '甲' } };
    const p = await editor(t, 1440, opts);
    await load(p, '只屬甲的牌表');
    await launch(p).click();
    opts.user = { id: 101, username: '乙' };
    const child = await open(p);
    await dialog(p).filter({ hasText: '未能確認存取權限' }).waitFor();
    await clean(p);
    assert.equal(await child.locator('#bridge-banner').isVisible(), false);
    await p.keyboard.press('Escape');
    await launch(p).click();
    await p.evaluate(() => v.checkAuth());
    await dialog(p).waitFor({ state: 'hidden' });
    assert.equal(await p.evaluate(() => v.deck.length), 0);
    assert.doesNotMatch(await p.locator('body').innerText(), /只屬甲/);
});

test('自訂入口、慢核對期間取消，以及編輯後舊確認都不會交出新內容', async t => {
    const opts = {};
    const p = await editor(t, 360, opts);
    await load(p, '修改前');
    await p.evaluate(() => {
        const trigger = document.createElement('button');
        trigger.dataset.battleBridgeLaunch = '1';
        trigger.id = 'alternate';
        trigger.textContent = '另一入口';
        document.querySelector('#app').append(trigger);
        trigger.click();
    });
    await dialog(p).waitFor();
    await p.evaluate(() => { v.currentDeckName = '修改後'; });
    await proceed(p).tap();
    assert.match(await dialog(p).innerText(), /目前牌組已變更/);
    assert.equal(p.context().pages().length, 1);
    await proceed(p).tap();
    assert.match(await dialog(p).innerText(), /修改後/);
    const hold = Promise.withResolvers();
    opts.authWait = hold.promise;
    const [lobby] = await Promise.all([open(p), p.waitForRequest('**/api/auth/user')]);
    assert.equal(await p.evaluate(() => ptcgBattleBridge.launchCurrentDeck().reason), 'busy');
    await dialog(p).getByRole('button', { name: '取消轉交' }).tap();
    hold.resolve();
    await clean(p);
    assert.equal(await lobby.locator('#bridge-banner').isVisible(), false);
});
