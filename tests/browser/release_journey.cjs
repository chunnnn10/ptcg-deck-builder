'use strict';
// Driven only by release_journey.py. Never use Playwright routing: it turns off
// the browser HTTP cache. The ONLY intercepted resource is old main's pinned Vue.
const assert = require('node:assert/strict');
const { once } = require('node:events');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { chromium } = require('playwright-core');
const { JOURNEY_ORIGIN: origin, JOURNEY_PASSWORD: password, RELEASE_SHOTS: shots } = process.env;
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
const cdn = 'https://unpkg.com/vue@3.5.40/dist/vue.global.prod.js';
const vue = readFileSync(join(__dirname, '../../frontend/js/vendor/vue-3.5.40.global.prod.js'));
const legacyRoot = process.env.JOURNEY_LEGACY;
const logo = readFileSync(join(legacyRoot, 'favicon.ico'));
const button = (root, name) => root.getByRole('button', {name, exact: true});
const press = loc => loc.page().viewportSize().width === 390 ? loc.tap() : loc.click();
const log = (p, ...args) => console.error(`[${p.viewportSize().width}]`, ...args);
const shot = async (p, step) => {
    if (shots) await p.screenshot({path: join(shots, `${p.viewportSize().width}-${step}.png`), animations: 'disabled'});
};
const waitAPI = (p, path, method = 'GET') => p.waitForResponse(r =>
    new URL(r.url()).pathname === '/api/' + path && r.request().method() === method);
async function body(promise, status = 200) {
    const r = await promise;
    assert.equal(r.status(), status, r.url());
    return r.json();
}

async function legacy(browser, width, user) {
    const mobile = width === 390;
    const ctx = await browser.newContext({viewport:{width, height:mobile ? 844 : 900}, isMobile:mobile, hasTouch:mobile});
    ctx.setDefaultTimeout(10000);
    const errors = [], writes = [], statuses = [], baselineWithoutNoStore = [];
    let old = true;
    ctx.on('page', page => {
        page.on('pageerror', e => errors.push(e.stack));
        page.on('dialog', d => { errors.push(d.message()); return d.dismiss(); });
    });
    ctx.on('request', req => {
        const {origin: source, pathname} = new URL(req.url());
        if (source !== origin && !(old && req.url() === cdn)) errors.push(`nonlocal request: ${source}`);
        if (!old && pathname.startsWith('/api/workspace') && req.headers()['x-workspace-account'] !== user)
            errors.push(`missing or mismatched account fence: ${pathname}`);
        if (pathname.startsWith('/api/workspace') && req.method() !== 'GET') writes.push(req.method());
    });
    ctx.on('requestfailed', req => errors.push(`${req.failure().errorText} ${new URL(req.url()).pathname}`));
    ctx.on('response', r => {
        const url = new URL(r.url());
        if (r.status() >= 400) statuses.push(`${r.status()} ${url.pathname}`);
        if (url.pathname.startsWith('/api/') && !/no-store/.test(r.headers()['cache-control'])) {
            if (old) baselineWithoutNoStore.push(url.pathname);
            else errors.push(`cacheable ${url.pathname}`);
        }
    });
    const p = await ctx.newPage();
    const cdp = await ctx.newCDPSession(p);
    await cdp.send('Network.enable');
    await cdp.send('Fetch.enable', {patterns:[{urlPattern:cdn}]});
    cdp.on('Fetch.requestPaused', ({requestId}) => cdp.send('Fetch.fulfillRequest', {requestId, responseCode:200,
        responseHeaders:[{name:'Content-Type', value:'text/javascript'}, {name:'Access-Control-Allow-Origin', value:origin}],
        body:vue.toString('base64')}));
    const auth = waitAPI(p, 'auth/user');
    const js = p.waitForResponse('**/static/js/app.js');
    await p.goto(origin);
    assert.equal((await body(auth)).is_authenticated, false);
    const oldJS = await js;
    assert.deepEqual(await oldJS.body(), readFileSync(join(legacyRoot, 'js/app.js')));
    assert.ok(oldJS.headers().etag);
    await cdp.send('Fetch.disable');
    await cdp.detach();
    try {
        if (mobile) await press(p.locator('header button').filter({hasText:/^menu$/}));
        await press(button(p.locator('header'), mobile ? '登入 / 註冊' : '登入'));
        await p.getByPlaceholder('Username or Email').fill(user);
        await p.getByPlaceholder('Password').fill(password);
        const login = waitAPI(p, 'auth/login', 'POST'), tree = waitAPI(p, 'workspace');
        await press(button(p.locator('.modal-panel'), '登入'));
        assert.equal((await body(login)).user.id, user);
        assert.deepEqual((await body(tree)).workspace, []);
        const session = (await ctx.cookies()).find(c => c.name === 'session');
        assert.ok(session?.secure && session.httpOnly);
        // Exercise the actual old API with an instance carrying an obsolete count.
        // No owner header, V2 conversion, or manually constructed login cookie.
        const name = '舊文件-' + user, content = [{card_id:'rc02', uniqueId:user, count:4}];
        const seeded = await ctx.request.post(origin + '/api/workspace/item', {
            data:{request_id:'legacy-' + user, name, content}});
        assert.equal(seeded.status(), 200);
        const {item} = await seeded.json();
        assert.deepEqual([item.name,item.revision,item.card_count,item.content], [name,1,1,content]);
        if (!mobile) {
            const box = await p.locator('[class*="cursor-col-resize"]').boundingBox();
            await p.mouse.move(box.x+2, box.y+40); await p.mouse.down();
            await p.mouse.move(box.x+66, box.y+40); await p.mouse.up();
            assert.equal(await p.evaluate(() => localStorage.getItem('ptcg.sidePanelWidth')), '384');
        }
        await press(p.getByTitle('Search', {exact:true}));
        const search = p.getByPlaceholder('搜尋卡片...');
        await search.fill('霧港鰩'); await search.press('Enter');
        const first = p.locator('.card-hover img[src="/images/rc01.png"]');
        if (mobile) {
            const variants = waitAPI(p, 'card/variants/rc01');
            await first.tap();
            const pair = await body(variants);
            assert.deepEqual([pair.tw.card_id,pair.jp.card_id], ['rc01','jp01']);
            await press(button(p, '加入牌組'));
        } else {
            await first.click({button:'right'});
            await press(button(p, '加入一張'));
        }
        await p.waitForFunction(() => Object.keys(localStorage).some(k => k.startsWith('ptcg.editor.v1.') &&
            JSON.parse(localStorage[k]).document?.lines[0]?.printingId === 'rc01'));
        assert.deepEqual(writes, []);
        await shot(p, 'legacy');
        assert.deepEqual(baselineWithoutNoStore, ['/api/auth/login', '/api/search',
            ...(mobile ? ['/api/cards/batch','/api/card/variants/rc01'] : [])]);
        log(p, 'legacy Secure HttpOnly login; cloud rc02 + local rc01; old APIs without no-store:', baselineWithoutNoStore);
        old = false;
        return {p, ctx, user, errors, writes, statuses, oldJS, item};
    } catch (e) {
        console.error(e, errors);
        await shot(p, 'legacy-failure'); throw e;
    }
}

async function palette(p, name) {
    assert.deepEqual(await p.evaluate(() => [document.documentElement.dataset.palette,
        getComputedStyle(document.body).getPropertyValue('--mint').trim(),
        getComputedStyle(document.querySelector('.topbar')).backgroundColor]), name === 'amber' ?
        ['amber','#fbc53b','rgb(27, 28, 30)'] : ['blue','#55e5ca','rgb(16, 25, 39)']);
}
async function count(p, n) {
    await p.locator('.count-display strong').filter({hasText:new RegExp(`^${n}$`)}).waitFor();
    assert.equal(await p.locator('.tab-open[aria-current] .tab-number').innerText(), String(n));
}
async function tool(p, name) {
    await press(p.locator('#show-tools'));
    await press(button(p.locator('#hub-tools'), name));
}
async function upgrade({p, user, ctx, oldJS, item, writes}) {
    const js = p.waitForResponse(r => new URL(r.url()).pathname === '/static/js/app.js');
    const auth = waitAPI(p, 'auth/user'), tree = waitAPI(p, 'workspace');
    const page = await p.goto(origin);
    assert.match(page.headers()['cache-control'], /no-store/);
    assert.match(page.headers()['content-security-policy'], /connect-src 'self'/);
    const app = await js, h = await app.request().allHeaders();
    log(p, 'upgrade app.js:', new URL(app.url()).search, 'old ETag:', h['if-none-match'],
        'new ETag:', app.headers().etag, 'policy:', app.headers()['cache-control']);
    if (app.url() === oldJS.url()) assert.equal(h['if-none-match'], oldJS.headers().etag);
    assert.notEqual(app.headers().etag, oldJS.headers().etag);
    assert.deepEqual(await app.body(), readFileSync(join(__dirname, '../../frontend/js/app.js')));
    assert.equal((await body(auth)).user.id, user);
    assert.deepEqual((await body(tree)).workspace.map(d => [d.id,d.name,d.revision,d.card_count]),
        [[item.id,item.name,1,1]]);
    await button(p, '帳戶：' + user).waitFor();
    await count(p, 1);
    await p.locator('.deck-tile img[src="/images/rc01.png"]').waitFor();
    assert.deepEqual(writes, []);
    if (user === 'wide') assert.equal(await p.getByRole('separator').getAttribute('aria-valuenow'), '384');
    assert.equal(await p.title(), 'Chun Deck Builder');
    const mark = p.locator('.wordmark img');
    await mark.waitFor();
    assert.deepEqual(await mark.evaluate(e => [e.getAttribute('src'),e.naturalWidth]), ['/favicon.ico',256]);
    assert.deepEqual(await (await ctx.request.get(origin + '/favicon.ico')).body(), logo);
    assert.deepEqual(await p.evaluate(() => [...document.styleSheets].filter(s => s.disabled).map(s => s.href)), []);
    assert.deepEqual(await p.evaluate(() => [...document.querySelectorAll('link[rel=stylesheet]')]
        .filter(l => !l.sheet).map(l => l.href)), []);
    assert.deepEqual(await p.evaluate(async () => [await caches.keys(), (await navigator.serviceWorker.getRegistrations()).length]), [[],0]);
    assert.equal(await p.evaluate(() => document.documentElement.scrollWidth), p.viewportSize().width);
    await palette(p, 'amber'); await shot(p, 'amber');
    await press(p.locator('#show-tools'));
    const tools = p.locator('#hub-tools');
    assert.doesNotMatch(await tools.innerText(), /安裝|離線|PWA|管理中心/i);
    await shot(p, 'tools');
    for (const word of ['安裝','離線','PWA']) {
        await p.locator('#find-tool').fill(word);
        assert.equal(await tools.locator('[data-command]').count(), 0);
    }
    await p.locator('#find-tool').fill('設定'); await press(button(tools,'個人設定'));
    const settings = p.locator('.studio-settings');
    assert.doesNotMatch(await settings.innerText(), /安裝|離線|PWA/i);
    assert.equal(await settings.getByRole('radio', {name:'琥珀'}).isChecked(), true);
    await press(settings.getByRole('radio', {name:'藍色'}));
    await palette(p, 'blue');
    await press(button(settings, '關閉'));
    log(p, 'restored draft + user, original logo, amber→blue, no install/offline commands or worker');
}

async function edit({p, user, writes}) {
    await press(button(p.locator('.tool-rail'), '卡牌庫'));
    async function search(query) {
        const result = waitAPI(p,'search');
        const field = p.locator('#card-search');
        await field.fill(query); await field.press('Enter');
        return body(result);
    }
    assert.deepEqual(await search('查無此印刷'), []);
    await p.getByText('找不到符合條件的卡牌').waitFor();
    const hits = await search('霧港鰩');
    assert.deepEqual(hits.map(c => [c.card_id, c.regulation_marks]), [['rc01',['J']], ['rc02',['J']]]);
    const row = p.locator('.result-tile').filter({hasText:'BAY 002'});
    await press(button(row,'加入一張 霧港鰩'));
    await shot(p, 'search');
    assert.deepEqual((await search('基本水能量')).map(c => c.card_id), ['rc03']);
    await press(button(p.locator('.result-tile'), '加入一張 基本水能量'));
    await press(button(p, '收起卡牌庫'));
    await count(p, 3);
    await press(button(p, '緊湊清單'));
    await press(p.getByRole('button', {name:/^調整 基本水能量/}));
    const qty = p.getByLabel('本印刷張數');
    await qty.fill('57'); await qty.press('Enter');
    await count(p, 59);
    await press(p.getByTitle('復原', {exact:true})); await count(p, 3);
    await press(p.getByTitle('重做', {exact:true})); await count(p, 59);
    assert.deepEqual(writes, []);
    await press(p.locator('.save-btn'));
    const form = p.locator('.ws-file-layer');
    await form.getByLabel('名稱', {exact:true}).fill('霧港-' + user);
    const created = waitAPI(p, 'workspace/item', 'POST');
    await press(button(form,'儲存至雲端'));
    const first = await body(created), path = 'workspace/item/' + first.item.id;
    assert.deepEqual([first.revision, first.item.card_count, first.validation.ok], [1,59,false]);
    await p.locator('.sync-line').filter({hasText:'已儲存'}).waitFor();
    const changed = waitAPI(p,path,'PUT');
    await press(button(p.locator('.deck-tile'), '加入一張 基本水能量'));
    const second = await body(changed);
    assert.deepEqual([second.revision, second.item.card_count, second.validation.ok], [2,60,true]);
    await p.locator('.sync-line').filter({hasText:'已儲存'}).filter({hasText:'v2'}).waitFor();
    const loaded = waitAPI(p,path);
    await p.reload();
    const {item} = await body(loaded);
    assert.equal(item.revision, 2);
    assert.deepEqual(item.content.lines.map(l => [l.printingId,l.qty]), [['rc01',1],['rc02',1],['rc03',58]]);
    await count(p, 60); await palette(p, 'blue');
    await p.locator('.deck-heading h2').filter({hasText:'霧港-' + user}).waitFor();
    await p.locator('.deck-tile img[src="/images/rc02.png"]').waitFor();
    await p.locator('.edit-amount').filter({hasText:'58'}).waitFor();
    assert.equal(await button(p, '緊湊清單').getAttribute('aria-pressed'), 'true');
    await shot(p, 'reloaded');
    log(p, 'empty search → two printings → undo/redo → v1 59 invalid → autosave v2 60 valid → GET reload');
    return path;
}

async function tools(p, user) {
    for (const [name,layer,api] of [
        ['匯入牌組','匯入牌組'], ['匯出牌組','匯出牌組'], ['牌表 PNG / 列印','匯出牌組'],
        ['PTCG Live','匯出牌組','tools/convert-live'], ['起手模擬','起手模擬'], ['分享牌組','發佈及管理分享'],
        ['公開牌組','公開牌組','decks/public'], ['奶爸賽事','日本賽事','decks/japanese/list'],
        ['Limitless','Limitless','limitless-tournaments/list']]) {
        await press(p.locator('#show-tools'));
        const response = api && waitAPI(p,api,name === 'PTCG Live' ? 'POST' : 'GET');
        await press(button(p.locator('#hub-tools'), name));
        const pane = p.locator(`[data-layer="${layer}"]`);
        await pane.waitFor();
        if (response) {
            const data = await body(response);
            if (name === 'PTCG Live') assert.equal(data.resolution_stats.exported_cards,60);
        }
        if (layer === '匯出牌組') {
            await pane.getByText(/快照 · 60 張/).waitFor();
            await pane.locator('.out-rule').filter({hasText:'通過標準賽核對'}).waitFor();
        }
        if (name === '牌表 PNG / 列印') {
            await press(button(pane,'產生牌表 PNG'));
            const [file] = await Promise.all([p.waitForEvent('download'),
                press(pane.getByRole('link', {name:'下載牌表 PNG'}))]);
            assert.equal(file.suggestedFilename(), '霧港-' + user + '_牌表_3款_60張.png');
            const png = readFileSync(await file.path());
            assert.equal(png.subarray(0,8).toString('hex'), '89504e470d0a1a0a');
            assert.deepEqual([png.readUInt32BE(16),png.readUInt32BE(20)], [2560,1116]);
            log(p, 'download:', file.suggestedFilename(), '2560x1116');
            if (shots) await file.saveAs(join(shots, file.suggestedFilename()));
        }
        await press(pane.locator('[data-dismiss]'));
        await pane.waitFor({state:'hidden'});
        log(p, 'tool:', name);
    }
    const health = waitAPI(p,'ai/health');
    await press(button(p.locator('.tool-rail'), 'AI 助手'));
    // checkCoachHealth does not consume a failed fetch body. Chromium can
    // withhold its completion; verify UI + status, then read JSON as the same user.
    assert.equal((await health).status(),403);
    await p.locator('#coach-panel .coach-status').getByText('此帳戶未有 AI 使用權。').waitFor();
    await p.locator('#coach-panel .coach-source').filter({hasText:'60 張'}).waitFor();
    const denied = await body(p.context().request.get(origin + '/api/ai/health'),403);
    assert.deepEqual(denied,{success:false,error:'AI 助手使用權已停用，請聯絡管理員。'});
    await press(button(p.locator('#coach-panel'), '返回牌組'));
    log(p, 'AI 403 in browser and authenticated JSON + denied notice, returning to deck');
    await tool(p,'用此牌組對戰');
    const pending = p.waitForEvent('popup');
    await press(button(p.locator('.bridge-layer'),'帶入牌組'));
    const lobby = await pending;
    await lobby.locator('#bridge-banner:not([hidden])').waitFor();
    assert.equal(await lobby.locator('#seat-summary-1').textContent(), '霧港-' + user);
    assert.equal(await lobby.evaluate(() => localStorage.getItem('ptcg_battle_bridge_deck_v1')), null);
    await shot(lobby, 'battle'); await lobby.close();
    log(p,'AI panel only; real /battle lobby received deck');
}

async function account({p,ctx,user,writes,item}, path) {
    await press(button(p,'帳戶：' + user)); await press(button(p.locator('.popover'),'登出'));
    const logout = waitAPI(p, 'auth/logout','POST');
    await press(button(p.locator('.auth-layer'), '登出'));
    assert.equal((await body(logout)).success, true);
    await count(p,0);
    const privateDoc = await ctx.request.get(origin + '/api/' + path);
    assert.equal(privateDoc.status(),401);
    assert.match(privateDoc.headers()['cache-control'],/no-store/);
    assert.doesNotMatch(await p.locator('body').innerText(), /霧港|舊文件/);
    await press(button(p,'登入 / 註冊'));
    await p.locator('#auth-0').fill(user);
    const submit = p.locator('.auth-layer [type=submit]');
    const denied = waitAPI(p,'auth/login','POST');
    await p.locator('#auth-2').fill('incorrect'); await press(submit);
    assert.equal((await body(denied,401)).success,false);
    await p.locator('#auth-password-error').waitFor();
    assert.equal(await p.locator('#auth-2').inputValue(),'');
    const login = waitAPI(p,'auth/login','POST'), tree = waitAPI(p,'workspace');
    await p.locator('#auth-2').fill(password); await press(submit);
    assert.equal((await body(login)).user.id,user);
    assert.deepEqual((await body(tree)).workspace.map(d => d.name),[item.name, '霧港-' + user]);
    await button(p,'帳戶：' + user).waitFor();
    await count(p,60);
    const workspace = button(p.locator('.tool-rail'),'工作區');
    if (await workspace.getAttribute('aria-expanded') !== 'true') await press(workspace);
    const loaded = waitAPI(p,'workspace/item/' + item.id);
    await press(p.getByRole('treeitem',{name:item.name}));
    assert.deepEqual((await body(loaded)).item.content,item.content);
    await count(p,1);
    await p.locator('.deck-tile img[src="/images/rc02.png"]').waitFor();
    await shot(p, 'legacy-cloud');
    assert.deepEqual(writes, ['POST','PUT']);
    log(p,'logout → guest denied 401 → incorrect password 401 → member login + restored private workspace');
}

// Playwright's 'visible' also matches a tab clipped by its scroll container.
// Read layout without focusing/clicking the tab: that would scroll it into view.
async function checkTab(p, name) {
    const current = p.locator('.deck-tab.current .tab-open');
    assert.equal(await current.getAttribute('title'), name);
    await p.evaluate(() => document.fonts.ready.then(() => undefined));
    const measure = () => current.evaluate(el => {
        const strip = el.closest('.tab-scroll'), origin = strip.getBoundingClientRect().left;
        const {left,right} = el.querySelector('.truncate').getBoundingClientRect();
        return {title:[left-origin,right-origin], width:strip.clientWidth, scroll:strip.scrollLeft,
            total:strip.scrollWidth, tabs:strip.children.length};
    });
    log(p, 'selected tab after opening old document:', await measure());
    try {
        await p.waitForFunction(() => {
            const strip = document.querySelector('.tab-scroll').getBoundingClientRect();
            const title = document.querySelector('.deck-tab.current .tab-open .truncate').getBoundingClientRect();
            return title.width > 0 && title.left >= strip.left-1 && title.right <= strip.right+1;
        }, null, {timeout:2500});
    } finally {
        log(p, 'selected tab at visibility check:', await measure());
    }
}

async function run() {
    const browser = await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome',
        chromiumSandbox:true, args:['--disable-background-networking','--disable-dev-shm-usage',
            '--proxy-server=http://127.0.0.1:1','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});
    console.error('Chrome', browser.version(), origin);
    try {
        const pages = [await legacy(browser,1440,'wide'), await legacy(browser,390,'touch')];
        process.stdout.write('upgrade\n');
        assert.equal(String((await once(process.stdin,'data'))[0]),'ready\n');
        for (const j of pages) {
            try {
                await upgrade(j);
                const path = await edit(j);
                await tools(j.p, j.user);
                await account(j,path);
                const other = pages.find(peer => peer !== j);
                const denied = await j.ctx.request.get(origin + '/api/workspace/item/' + other.item.id);
                assert.equal(denied.status(), 404);
                assert.equal((await denied.json()).error,'not_found');
                const mismatch = await body(j.ctx.request.get(origin + '/api/' + path,
                    {headers:{'X-Workspace-Account':other.user}}),401);
                assert.equal(mismatch.error,'account_changed');
                log(j.p, 'legacy instance stays 1, not 4; foreign document 404; wrong account header 401');
                assert.deepEqual(j.statuses,['403 /api/ai/health', '401 /api/auth/login']);
                assert.deepEqual(j.errors,[]);
                await checkTab(j.p, j.item.name);
            } catch (err) {
                process.exitCode = 1;
                console.error(err, j.errors);
                await shot(j.p,'failure');
            }
        }
    } finally { await browser.close(); }
}
run().catch(e => { console.error(e); process.exitCode = 1; });
