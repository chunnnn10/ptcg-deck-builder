'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules flock -w 600 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_settings.cjs
// STUDIO_SETTINGS_SHOTS is optional. All HTML, scripts, fonts and API responses are served in-process.
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');
const html = file => fs.readFileSync('frontend/html/' + file, 'utf8');
const index = html('index.html').replace(/{% include '([^']+)' %}/g, (_, file) => html(file));
const origin = 'https://settings.test';
const defaultLook = {palette:'amber', density:'comfy', motion:'auto'};
const otherLook = {palette:'blue', density:'compact', motion:'reduced'};
const member = {id:'user-fixture', username:'星海練習生', email:'private@example.invalid', is_admin:false};
let browser;
before(async () => {
    browser = await chromium.launch({executablePath: process.env.CHROME || '/usr/bin/google-chrome',
        headless:true, args:['--no-sandbox', '--disable-dev-shm-usage', '--disable-background-networking']});
});
after(async () => browser?.close());

async function ready(p) {
    await p.waitForFunction(() => {
        window.v = document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return v?.authGeneration && v.activeDeckTab && !v.workspaceLoading;
    });
}
async function editor(t, {width=1440, height=900, user, init, api}={}) {
    const p = await browser.newPage({viewport:{width, height}, isMobile:width < 768, hasTouch:width < 768, serviceWorkers:'block'});
    p.setDefaultTimeout(30000);
    const errors = [];
    p.on('pageerror', e => errors.push(e.stack));
    t.after(async () => { await p.close(); assert.deepEqual(errors, []); });
    if (init) await p.addInitScript(init);
    await p.route('**/*', async route => {
        const req = route.request();
        const url = new URL(req.url()), file = url.pathname;
        if (url.origin === origin) {
            if (file === '/') return route.fulfill({body:index, contentType:'text/html; charset=utf-8'});
            if (file === '/favicon.ico') return route.fulfill({status:204});
            if (file.startsWith('/static/')) return route.fulfill({path:'frontend/' + file.slice(8)});
            if (file.startsWith('/api/') && api) {
                const res = await api(file, req);
                if (res) return route.fulfill(res);
            }
            if (file === '/api/auth/user') return route.fulfill({json:{is_authenticated:!!user, user}});
            if (file === '/api/workspace' && user && req.method() === 'GET') return route.fulfill({json:{success:true,workspace:[]}});
        }
        errors.push(req.method() + ' ' + req.url());
        return route.abort();
    });
    await p.goto(origin, {waitUntil:'domcontentloaded'});
    await ready(p);
    return p;
}
const layer = p => p.locator('[data-layer="個人設定"]');
const by = (p, role, name) => layer(p).getByRole(role, {name, exact:true});
const button = (p, name) => by(p, 'button', name);
const tab = (p, name) => by(p, 'tab', name);
const radio = (p, name) => by(p, 'radio', name);
const focused = locator => locator.evaluate(el => document.activeElement === el);
async function open(p, accountMenu=false) {
    await p.locator(accountMenu ? 'header .account-btn' : 'header button[aria-label="更多工具"]').click();
    await p.locator(accountMenu ? 'header .popover' : 'header .tool-curtain').getByRole('button', {name:'個人設定', exact:true}).click();
    await button(p, '關閉').waitFor();
    assert.ok(await focused(button(p, '關閉')));
    assert.equal(await p.locator('.popover').count(), 0);
}
async function snapshot(p, name) {
    if (!process.env.STUDIO_SETTINGS_SHOTS) return;
    await p.evaluate(() => document.fonts.ready);
    await p.screenshot({path:path.join(process.env.STUDIO_SETTINGS_SHOTS, `${name}.png`), animations:'disabled'});
}
async function geometry(p) {
    const problems = await layer(p).evaluate(el => {
        const checks = [el, ...el.querySelectorAll('.modal-panel, .settings-content, section, button, input, label')];
        return checks.filter(item => {
            const r = item.getBoundingClientRect();
            if (!r.width) return false;
            return r.left < -1 || r.right > innerWidth+1 || item.scrollWidth > item.clientWidth+1 ||
                (item.matches('button, input') && (item.offsetHeight < 44 || item.offsetWidth < 44)) || (item.matches('.modal-panel') && (r.top < -1 || r.bottom > innerHeight+1));
        }).map(item => [item.tagName, item.className, item.getBoundingClientRect().toJSON(),item.scrollWidth,item.clientWidth]);
    });
    assert.deepEqual(problems, []);
}
const look = p => p.evaluate(() => {
    const {palette,density,motion} = document.documentElement.dataset;
    return {palette,density,motion};
});
const prefs = p => p.evaluate(() => [JSON.parse(localStorage.getItem('ptcg.studio.appearance')),
    localStorage.getItem('ptcg.deckView'), localStorage.getItem('ptcg.sidePanelWidth'), localStorage.getItem('ptcg.studio.language')]);
const chooseOtherLook = async p => {
    for (const option of ['藍色','緊湊','減少動態']) await radio(p, option).check();
};

test('外觀即時套用，桌面闊度、牌組檢視與中日牌庫在重新載入後保留', async t => {
    const p = await editor(t);
    assert.deepEqual(await look(p), defaultLook);
    await open(p);
    await geometry(p);
    await snapshot(p, 'settings-1440-amber');
    await chooseOtherLook(p);
    assert.deepEqual(await look(p), otherLook);
    assert.equal(await layer(p).locator('.modal-panel').evaluate(el => getComputedStyle(el).animationName), 'none');
    await snapshot(p, 'settings-1440-blue');
    await tab(p, '編輯與牌庫').click();
    await radio(p, '按印刷合併').check();
    const slider = by(p, 'slider', '桌面側欄闊度');
    await slider.press('End');
    assert.ok(await button(p,'加闊側欄').isDisabled());
    await p.waitForFunction(() => document.getElementById('side-panel').offsetWidth === 520);
    await slider.press('Home');
    assert.ok(await button(p,'收窄側欄').isDisabled());
    await p.waitForFunction(() => document.getElementById('side-panel').offsetWidth === 280);
    await button(p,'加闊側欄').click();
    await radio(p, '日文').check();
    await geometry(p);
    await snapshot(p, 'settings-1440-editor');
    assert.deepEqual(await prefs(p), [otherLook, 'stack', '288', 'jp']);
    await button(p, '完成').click();
    await p.reload({waitUntil:'domcontentloaded'}); await ready(p);
    assert.deepEqual(await look(p), otherLook);
    assert.deepEqual(await p.evaluate(() => [v.deckView, v.sidePanelWidth, v.currentLang]), ['stack',288,'jp']);
    await p.evaluate(() => v.addToDeck({printingId:'fixture-a',name:'星鯨',card_type:'Pokémon'}));
    await p.locator('.canvas-tools [aria-label="緊湊清單"]').click();
    await p.locator('.resize-handle').press('ArrowRight');
    await p.locator('.tool-rail button[aria-controls]').filter({hasText:'卡牌庫'}).click();
    await p.locator('.library [aria-label="卡牌語言"]').getByRole('button',{name:'中'}).click();
    await open(p); await tab(p, '編輯與牌庫').click();
    assert.ok(await radio(p, '繁體中文').isChecked());
    assert.ok(await radio(p, '緊湊清單').isChecked());
    assert.deepEqual(await prefs(p), [otherLook, 'list', '304', 'tw']);
});

test('焦點循環、快捷鍵隔離、取消及確認還原不觸碰草稿、唯讀分頁或其他儲存項目', async t => {
    const p = await editor(t);
    await p.evaluate(() => {
        v.addToDeck({printingId:'fixture-a',name:'星鯨',card_type:'Pokémon'});
        const locked = v.createDeckTab({title:'唯讀',readOnly:true,meta:{format:'free'}});
        v.deckTabs.push(locked);
        v.activateDeckTab(locked.id);
        localStorage.setItem('ptcg.unrelated','keep');
    });
    const state = () => p.evaluate(() => [v.activeDeckTabId, v.deckTabs.map(t => [t.id,t.deck,t.history,t.meta,t.dirty,t.editSeq,t.readOnly]),
        Object.entries(localStorage).filter(([k]) => !['ptcg.studio.appearance','ptcg.sidePanelWidth','ptcg.deckView','ptcg.studio.language'].includes(k)).sort()]);
    const original = await state();
    await open(p);
    await p.keyboard.press('Shift+Tab'); assert.ok(await focused(button(p,'完成')));
    await p.keyboard.press('Tab'); assert.ok(await focused(button(p,'關閉')));
    await p.keyboard.press('Tab'); assert.ok(await focused(tab(p,'外觀')));
    await p.keyboard.press('ArrowRight'); assert.ok(await focused(tab(p,'編輯與牌庫')));
    for (const key of ['Control+z', 'Control+s', '/', '?']) await p.keyboard.press(key);
    assert.equal(await p.locator('[data-layer]').count(),1);
    await radio(p, '緊湊清單').check();
    await radio(p, '日文').check();
    await button(p,'加闊側欄').click();
    await tab(p,'外觀').click(); await chooseOtherLook(p);
    await button(p,'還原預設').click();
    assert.ok(await focused(button(p,'取消')));
    await p.keyboard.press('Escape'); assert.ok(await focused(button(p,'還原預設')));
    assert.deepEqual(await prefs(p), [otherLook,'list','352','jp']);
    await button(p,'還原預設').click();
    await geometry(p);
    await snapshot(p, 'settings-1440-reset');
    await button(p,'確認還原').click();
    assert.deepEqual(await look(p), defaultLook);
    assert.deepEqual(await prefs(p), [defaultLook,'grid','344','tw']);
    assert.deepEqual(await state(), original);
    await p.keyboard.press('Escape');
    assert.equal(await layer(p).count(),0);
    assert.ok(await focused(p.locator('header button[aria-label="更多工具"]')));
});

test('語言沿用搜尋請求，過期回應、失敗重試、空結果及 429 登入彈窗', async t => {
    let release;
    const slow = new Promise(resolve => { release = resolve; });
    const seen = [];
    const p = await editor(t, {api:async (file, req) => {
        if (!['/api/search','/api/jp/search'].includes(file)) return;
        seen.push([file, new URL(req.url()).searchParams.get('q')]);
        if (seen.length === 1) { await slow; return {json:[{name:'舊卡',printingId:'old'}]}; }
        if (seen.length === 2) return {status:503,json:{error:'連線中斷'}};
        if (seen.length === 3) return {json:[]};
        return {status:429, headers:{'X-Need-Login':'1'},json:{error:'登入後再試'}};
    }});
    await p.evaluate(() => { v.searchQuery = '星海'; void v.searchCards(); });
    await open(p); await tab(p,'編輯與牌庫').click();
    await layer(p).getByText('正在搜尋卡牌…').waitFor();
    await radio(p,'日文').check();
    await button(p,'重新搜尋').waitFor();
    release();
    await button(p,'重新搜尋').click();
    await layer(p).getByText('目前條件下找不到卡牌。').waitFor();
    assert.ok(await layer(p).evaluate(el => el.contains(document.activeElement)));
    assert.deepEqual(await p.evaluate(() => v.searchResults), []);
    assert.deepEqual(seen, [['/api/search','星海'],['/api/jp/search','星海'],['/api/jp/search','星海']]);
    // 429 immediately unmounts the radio; verify the selected language via state.
    await radio(p,'繁體中文').click();
    await p.locator('[data-layer="帳戶"]').waitFor();
    assert.equal(await p.evaluate(() => v.currentLang), 'tw');
    assert.equal(await layer(p).count(),0);
    assert.ok(await focused(p.locator('#auth-0')));
    assert.doesNotMatch(await p.evaluate(() => JSON.stringify(localStorage)), /星海/);
});

test('壞資料逐欄回復、儲存空間不足仍可使用，重試只寫設定鍵，外觀跟隨其他視窗', async t => {
    const p = await editor(t, {init: () => {
        localStorage.setItem('ptcg.studio.appearance', JSON.stringify({palette:'bad',density:'compact',motion:[],identity:'ignore'}));
        localStorage.setItem('ptcg.studio.language','other');
        const original = Storage.prototype.setItem;
        window.block = true;
        Storage.prototype.setItem = function(key, value) {
            if (window.block && key === 'ptcg.studio.appearance') throw new DOMException('full','QuotaExceededError');
            return original.call(this,key,value);
        };
    }});
    assert.equal(await p.evaluate(() => window.block), true);
    await open(p);
    assert.deepEqual(await look(p), {...defaultLook, density:'compact'});
    assert.match(await layer(p).getByRole('alert').innerText(), /格式不正確/);
    await radio(p,'藍色').check();
    assert.equal((await look(p)).palette,'blue');
    assert.match(await layer(p).getByRole('alert').innerText(), /只在此分頁生效/);
    await button(p,'還原預設').click(); await button(p,'確認還原').click();
    assert.equal(await layer(p).getByRole('alert').count(),1);
    await p.evaluate(() => { window.block = false; });
    await button(p,'儲存目前設定').click();
    assert.deepEqual(await prefs(p), [defaultLook,'grid','344','tw']);
    assert.equal(await layer(p).getByRole('alert').count(),0);
    await p.evaluate(look => {
        const key = 'ptcg.studio.appearance';
        localStorage.setItem(key,JSON.stringify(look));
        window.dispatchEvent(new StorageEvent('storage',{key, newValue:'stale'}));
    }, otherLook);
    assert.deepEqual(await look(p),otherLook);
    await p.evaluate(() => {
        const key='ptcg.studio.appearance'; localStorage.setItem(key,'{');
        window.dispatchEvent(new StorageEvent('storage',{key}));
    });
    assert.deepEqual(await look(p),defaultLook);
});

test('訪客沿用登入、註冊、忘記密碼；不顯示管理分享或登出', async t => {
    const p = await editor(t);
    for (const [label, title] of [['登入','登入帳戶'],['註冊帳戶','註冊帳戶'],['忘記密碼','忘記密碼']]) {
        await open(p); await tab(p,'帳戶').click();
        assert.equal(await button(p,'按碼管理我的分享').count(),0);
        assert.equal(await button(p,'登出').count(),0);
        await button(p,label).click();
        await p.getByRole('dialog').getByRole('heading',{name:title,exact:true}).waitFor();
        assert.equal(await p.locator('[data-layer]').count(),1);
        await p.keyboard.press('Escape');
        await p.locator('[data-layer]').waitFor({state:'hidden'});
    }
});

test('帳戶選單、管理分享、登出取消、慢回應防重送及重新核對', async t => {
    let attempts = 0, release;
    const slow = new Promise(resolve => { release = resolve; });
    const p = await editor(t,{user:member, api:async (file,req) => {
        if (file === '/api/auth/logout' && req.method() === 'POST') {
            attempts++; await slow;
            return attempts === 1 ? {status:500, json:{success:false}} : {json:{success:true}};
        }
    }});
    await open(p,true); await tab(p,'帳戶').click();
    assert.match(await layer(p).innerText(), /星海練習生/);
    await snapshot(p, 'settings-1440-account');
    await button(p,'按碼管理我的分享').click();
    await p.getByRole('textbox',{name:'分享碼'}).waitFor();
    assert.equal(await p.evaluate(() => v.share.tabId), null);
    await p.keyboard.press('Escape');
    await open(p,true); await tab(p,'帳戶').click();
    const signOut = label => p.locator('.auth-layer').getByRole('button',{name:label, exact:true});
    await button(p,'登出').click();
    await signOut('取消').click();
    assert.equal(attempts,0);
    await open(p,true); await tab(p,'帳戶').click();
    await button(p,'登出').click();
    await signOut('登出').click();
    await signOut('正在處理…').waitFor();
    assert.ok(await signOut('正在處理…').isDisabled());
    assert.ok(await signOut('登出並切換帳戶').isDisabled());
    release();
    await signOut('重新核對登入狀態').waitFor();
    assert.equal(attempts,1);
    await signOut('取消').click();
    await open(p,true); await tab(p,'帳戶').click();
    assert.equal(await button(p,'按碼管理我的分享').count(),0);
    await button(p,'重新核對').click();
    await button(p,'按碼管理我的分享').waitFor();
    // Re-checking the same account must not reset its open drafts or change identity.
    assert.equal(await p.evaluate(() => v.authGeneration), 1);
    await tab(p,'外觀').click(); await radio(p,'藍色').check(); await tab(p,'帳戶').click();
    await button(p,'登出').click();
    await signOut('登出').click();
    await p.waitForFunction(() => !v.isAuthenticated && !v.showStudioSettings && v.authGeneration === 2);
    assert.equal(attempts,2);
    assert.equal((await look(p)).palette,'blue');
    assert.doesNotMatch(await p.evaluate(() => JSON.stringify(localStorage)), /private@|星海練習生|user-fixture/);
});

test('工作區回報登入過期後只可重新登入，不會打開分享或寫入文件', async t => {
    const p = await editor(t,{user:member,api:file => file === '/api/workspace' && {status:401,json:{error:'account_changed'}}});
    await open(p); await tab(p,'帳戶').click();
    assert.equal(await button(p,'按碼管理我的分享').count(),0);
    await p.evaluate(() => v.studioSettings.account('shares'));
    assert.equal(await p.locator('[data-layer="發佈及管理分享"]').count(),0);
    await button(p,'重新登入').click();
    await p.locator('[data-layer="帳戶"]').waitFor();
});

for (const width of [360,390]) test(`${width}px 手機觸控、長帳戶名稱、縮短視窗及焦點`, async t => {
    const p = await editor(t,{width, height:width===360?690:844, user:{...member,username:'LongUserName'.repeat(12)}});
    await p.locator('header button[aria-label="更多工具"]').tap();
    await p.locator('header .tool-curtain').getByRole('button',{name:'個人設定'}).tap();
    await button(p,'關閉').waitFor(); await geometry(p);
    await snapshot(p, `settings-${width}-amber`);
    await radio(p,'藍色').tap();
    assert.equal((await look(p)).palette, 'blue');
    await tab(p,'編輯與牌庫').tap();
    await radio(p,'日文').tap(); await radio(p,'緊湊清單').tap();
    await geometry(p); await snapshot(p, `settings-${width}-editor`);
    await tab(p,'帳戶').tap(); await geometry(p);
    await p.setViewportSize({width,height:350});
    await geometry(p);
    await button(p,'還原預設').tap();
    await geometry(p);
    await button(p,'取消').tap();
    await button(p,'完成').tap();
    assert.equal(await layer(p).count(),0);
});

test('瀏覽器拒絕存取本機儲存時，設定可暫用、關閉、還原及重試', async t => {
    const p = await editor(t,{width:360,height:640,init: () => {
        const local = window.localStorage;
        Object.defineProperty(window, 'localStorage', { configurable:true, get() {
            if (!window.granted) throw new DOMException('disabled', 'SecurityError');
            return local;
        }});
    }});
    await open(p);
    await chooseOtherLook(p);
    assert.deepEqual(await look(p), otherLook);
    await tab(p,'編輯與牌庫').click();
    await button(p,'收窄側欄').click();
    await radio(p,'緊湊清單').check();
    await radio(p,'日文').check();
    await geometry(p);
    await snapshot(p,'settings-360-storage');
    await button(p,'完成').click();
    await open(p);
    assert.ok(await radio(p,'藍色').isChecked());
    await p.evaluate(() => { window.granted = true; });
    await button(p,'儲存目前設定').click();
    assert.deepEqual(await prefs(p), [otherLook,'list','336','jp']);
    assert.equal(await layer(p).getByRole('alert').count(),0);
    await button(p,'還原預設').click(); await button(p,'確認還原').click();
    assert.deepEqual(await prefs(p), [defaultLook,'grid','344','tw']);
});

test('帳戶核對未完成時切換身分，舊回應不會蓋過新帳戶或關閉重開的設定', async t => {
    let release, requests = 0;
    const slow = new Promise(resolve => { release = resolve; });
    const p = await editor(t,{user:member, api:async file => {
        if (file !== '/api/auth/user') return;
        if (++requests === 1) return {status:503, json:{error:'offline'}};
        if (requests === 2) { await slow; return {json:{is_authenticated:false}}; }
        return {json:{is_authenticated:true,user:member}};
    }});
    await open(p); await tab(p,'帳戶').click();
    await button(p,'重新核對').click();
    assert.ok(await button(p,'重新核對').isDisabled());
    await p.evaluate(() => dispatchEvent(new StorageEvent('storage',{key:'ptcg.identity.changed'})));
    await p.waitForFunction(() => v.user && !v.showStudioSettings && v.authGeneration === 2);
    await open(p); await tab(p,'帳戶').click();
    release(); // The old request was aborted; the resolved handler must not win.
    await p.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    assert.equal(requests,3);
    assert.match(await layer(p).innerText(),/星海練習生/);
    assert.equal(await p.evaluate(() => v.authGeneration), 2);
    assert.ok(await button(p,'按碼管理我的分享').isEnabled());
});
