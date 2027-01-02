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

test('兩次帶入 60 張互不影響；大廳重讀不沿用暫存，手機重讀原稿仍是 60 張', async t => {
    const p = await editor(t,390);
    await p.route('**/api/deck/validate', route => route.fulfill({json:{success:true,validation:{},faces:
        Object.fromEntries(lines.map(({printingId}) => [printingId,{printingId,name:printingId}]))}}));
    await load(p,'第一副');await launch(p).tap();
    const first = await open(p);
    await first.locator('#bridge-banner:not([hidden])').waitFor();
    const before = await readSpec(first);
    await load(p,'第二副',[{printingId:'tw:1008',qty:1},{printingId:'demo:energy::basic::fire',qty:59}]);
    await launch(p).tap();const second = await open(p);
    await second.locator('#bridge-banner:not([hidden])').waitFor();
    assert.equal((await readSpec(second)).cards.at(-1).count,59);
    await clean(p);
    await second.reload();await waitReady(second);
    assert.equal(await second.locator('#bridge-banner').isVisible(),false);
    assert.deepEqual(await readSpec(first),before);
    await p.reload();
    await p.waitForFunction(() => {
        window.v = document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return v?.authGeneration && v.activeDeckTab && !v.activeDeckTab.hydrating;
    });
    assert.deepEqual(await p.evaluate(() => [v.currentDeckName,v.canvasTotal,v.deckTabs.filter(t=>t.dirty).map(t=>t.deck.length)]),
        ['第二副',60,[60,60]]);
    assert.deepEqual(await readSpec(first),before);
});

test('帶入後組牌器已關閉：換戶清除已選、預覽及私人雲端牌組', async t => {
    const p = await editor(t,1440,{user:{id:42,username:'私人帳戶'}});
    await p.context().route('**/api/battle/workspace-decks',route=>route.fulfill({json:{authenticated:true,username:'私人帳戶',
        decks:[{name:'私人雲端',source:'workspace',id:'A',cards:[{name:'卡',count:60}],card_count:60}]}}));
    const other = await p.context().newPage();
    await load(p,'私人轉交');await launch(p).click();const lobby = await open(p);
    await lobby.locator('#bridge-banner:not([hidden])').waitFor();
    await lobby.locator('#source-tabs-2 [data-source="workspace"]').click();
    assert.equal(await lobby.locator('#seat-summary-2').textContent(),'私人雲端');
    await lobby.locator('#seat-body-1 .deck-list-btn').click();
    await p.close();
    await lobby.evaluate(() => window.addEventListener('storage',e=>{if(e.key==='ptcg.identity.changed')window.received=true;}));
    // Only the lobby is listening when another tab broadcasts the account change.
    await other.goto(origin + '/battle');await waitReady(other);
    await other.evaluate(()=>localStorage.setItem('ptcg.identity.changed','changed'));
    await lobby.waitForFunction(()=>window.received);
    assert.equal(await lobby.locator('#bridge-banner').isVisible(),false);
    assert.doesNotMatch(await lobby.locator('body').innerText(),/私人轉交|私人雲端|私人帳戶/);
    await assert.rejects(readSpec(lobby), /尚未帶入/);
});

test('舊分享碼原樣查詢，慢回應、唯讀或未配對牌表都不可覆寫後來輸入', async t => {
    const p = await editor(t);const ctx = p.context();
    const gate = Promise.withResolvers(), arrived = Promise.withResolvers();
    let result = {success:true,id:'abc123',deck:{schemaVersion:2,lines},card_count:60};
    await ctx.route('**/api/deck/*', async route => {
        arrived.resolve(new URL(route.request().url()).pathname);await gate.promise;
        await route.fulfill({json:result});
    });
    const lobby = await ctx.newPage();await lobby.goto(origin+'/battle');await waitReady(lobby);
    await lobby.locator('#source-tabs-1 [data-source="custom"]').click();
    const body=lobby.locator('#seat-body-1'), area=body.locator('textarea');
    const loadCode=()=>body.getByRole('button',{name:'載入分享碼'}).click();
    await body.locator('input').fill('abc123');await loadCode();
    const path = await arrived.promise;
    await area.fill('剛輸入的牌表');gate.resolve();
    await lobby.locator('body:not([aria-busy])').waitFor();
    assert.equal(await area.inputValue(),'剛輸入的牌表');assert.equal(path,'/api/deck/abc123');
    for (const extra of [{read_only:true,deck:[]},{id:'DEF456'},{success:false},{card_count:61},
        {document:{schemaVersion:2,lines:[...lines].reverse()}},
        {deck:{schemaVersion:2,lines,unresolved:[{name:'待查',qty:2}]}}]) {
        const original = result;result = {...original,...extra};
        await loadCode();await lobby.locator('body:not([aria-busy])').waitFor();
        assert.equal(await area.inputValue(),'剛輸入的牌表');assert.equal(await lobby.locator('#notice').isVisible(),true);
        result=original;
    }
    await area.fill('');await loadCode();await lobby.locator('body:not([aria-busy])').waitFor();
    assert.deepEqual(JSON.parse(await area.inputValue()),result.deck);
    const legacy=[{card_id:'1008',count:1},{printing_id:'demo:energy::basic::fire',count:59}];
    for (const raw of [{cards:legacy,unresolved:[{name:'待查',qty:1}]},{deck:legacy,cards:legacy},
        {schemaVersion:2,lines,unresolved:[{name:'待查',qty:1}]}]) {
        await area.fill(JSON.stringify(raw));await assert.rejects(readSpec(lobby),/待核對/);
    }
    await area.fill(JSON.stringify({entries:legacy}));assert.deepEqual((await readSpec(lobby)).cards,legacy);
    lobby.once('dialog',d=>d.dismiss());await loadCode();await lobby.locator('body:not([aria-busy])').waitFor();
    assert.deepEqual(JSON.parse(await area.inputValue()),{entries:legacy});
    result={...result,document:result.deck,deck:lines.flatMap(({printingId,qty})=>Array(qty).fill({printingId}))};
    lobby.once('dialog',d=>d.accept());await loadCode();await lobby.locator('body:not([aria-busy])').waitFor();
    assert.deepEqual((await readSpec(lobby)).cards,result.document);
});

test('舊版 v1 僅限組牌器新開大廳接收一次；直接進入及重讀不可撿回私人牌表',async t=>{
    const p=await editor(t);
    const store=()=>p.evaluate(k=>localStorage.setItem(k,JSON.stringify({source:'deck-builder',title:'legacy',
        exportedAt:new Date().toISOString(),cardCount:60,cards:[{card_id:'1008',count:60}]})),key);
    await store();
    const direct=await p.context().newPage();await direct.goto(origin+'/battle');await waitReady(direct);
    assert.equal(await direct.locator('#bridge-banner').isVisible(),false);
    const [lobby]=await Promise.all([p.context().waitForEvent('page'),
        p.evaluate(()=>{window.open('/battle?from=builder','_blank','noopener');})]);
    await waitReady(lobby);assert.equal((await readSpec(lobby)).cards[0].count,60);await clean(lobby);
    await store();await lobby.reload();await waitReady(lobby);
    assert.equal(await lobby.locator('#bridge-banner').isVisible(),false);
});

test('大廳初始化中已換戶，不可再套用舊的雲端清單',async t=>{
    const p=await editor(t), ctx=p.context(),gate=Promise.withResolvers(),arrived=Promise.withResolvers();
    await ctx.route('**/api/battle/workspace-decks',async route=>{
        arrived.resolve();await gate.promise;
        await route.fulfill({json:{authenticated:true,username:'會員甲',decks:[{source:'workspace',name:'私藏甲',
            id:'A',cards:[{name:'卡',count:60}],card_count:60}]}});
    });
    const lobby=await ctx.newPage();await lobby.goto(origin+'/battle');await arrived.promise;
    await lobby.evaluate(()=>window.addEventListener('storage',e=>{if(e.key==='ptcg.identity.changed')window.received=true;}));
    await p.evaluate(()=>localStorage.setItem('ptcg.identity.changed','changed'));await lobby.waitForFunction(()=>window.received);
    gate.resolve();await waitReady(lobby);await lobby.locator('#source-tabs-1 [data-source="workspace"]').click();
    await assert.rejects(readSpec(lobby), /選擇一副雲端牌組/);
    assert.doesNotMatch(await lobby.locator('body').innerText(),/會員甲|私藏甲/);
});

test('接收後無法移除暫存，不可把失敗的轉交當作已選牌組',async t=>{
    const p=await editor(t);await load(p);
    await p.context().addInitScript(k=>{
        const remove=Storage.prototype.removeItem;
        Storage.prototype.removeItem=function(name){
            if(name===k && this.getItem(k)) throw Error('storage unavailable');
            return remove.call(this,name);
        };
    },key);
    await launch(p).click();const lobby=await open(p);
    await dialog(p).filter({hasText:'未能清除對戰暫存'}).waitFor();
    assert.equal(await lobby.locator('#bridge-banner').isVisible(),false);
    await assert.rejects(readSpec(lobby),/尚未帶入/);
    assert.equal(await p.evaluate(k=>JSON.parse(localStorage.getItem(k)),key),null);
    assert.equal(await p.evaluate(()=>v.deck.length),60);
});

test('換戶清除舊牌表、手牌及重抽設定；同戶正常重抽的遲到回應不會重開舊局', async t => {
    const {execFileSync} = require('node:child_process');
    const cards = [{printing_id: 'tw:1008', count: 4}, {printing_id: 'demo:energy::basic::fire', count: 56}];
    const sample = JSON.parse(execFileSync('python3', ['-B', '-S', '-c', `
import json, sys
from backend.battle_engine import CardCatalog, build_demo_decks
from backend.battle_api import BattleMatchService, InMemoryMatchStore
cat = CardCatalog.from_real_cards_json('backend/eval/fixtures/real_cards.json')
service = BattleMatchService(store=InMemoryMatchStore())
service._apply_loaded(cat, build_demo_decks(cat), {'source':'fixture'})
print(json.dumps(service.create_match(dict(mode='solo_practice', deck1=dict(cards=json.load(sys.stdin)), seed=1))))
`], {cwd: path.dirname(root), input: JSON.stringify(cards), encoding:'utf8'}));
    const p = await editor(t), ctx = p.context(), calls = [];
    const held = Promise.withResolvers();
    await ctx.route('**/api/battle/workspace-decks', r => r.fulfill({json:{authenticated: true, username: '測試戶',
        decks: [{source: 'workspace', id: 'private', name: '私人牌表', cards, card_count: 60, playable: true}]}}));
    await ctx.route('**/api/battle/matches', async r => {
        calls.push(r.request().postDataJSON());
        if (calls.length === 2) await held.promise;
        await r.fulfill({json:sample});
    });
    await ctx.route('**/images/*', r => r.fulfill({status:204}));
    const lobby = await ctx.newPage();
    await lobby.goto(origin + '/battle'); await waitReady(lobby);
    await lobby.locator('#source-tabs-1 [data-source="workspace"]').click();
    await lobby.locator('[value=solo_practice]').check({force:true});
    await lobby.locator('#seed').fill('1');
    await lobby.locator('#start').click();
    await lobby.locator('#modal[open]').waitFor(); await lobby.keyboard.press('Escape');
    await lobby.locator('#modal[open]').waitFor({state:'hidden'});
    assert.deepEqual(calls[0].deck1, {cards});
    await Promise.all([lobby.waitForRequest('**/api/battle/matches'), lobby.locator('#redeal-btn').click()]);
    try {
        await p.evaluate(() => localStorage.setItem('ptcg.identity.changed', 'another'));
        await lobby.locator('#lobby:visible').waitFor({timeout:6000});
    } finally { held.resolve(); }
    await lobby.locator('body:not([aria-busy])').waitFor();
    assert.deepEqual(calls[1].deck1, {cards});
    assert.equal(await lobby.locator('#resume:visible,#stage:visible,#redeal-btn:visible,dialog[open],.hand-tray > *,#choices > *').count(), 0);
    await assert.rejects(readSpec(lobby), /選擇一副雲端牌組/);
    assert.doesNotMatch(await lobby.locator('body').textContent(), /私人牌表|測試戶/);
    await lobby.evaluate(() => document.getElementById('redeal-btn').click());
    await lobby.locator('body:not([aria-busy])').waitFor();
    assert.match(await lobby.locator('#notice').textContent(), /重新選擇牌組/);
    assert.equal(calls.length, 2);
});
