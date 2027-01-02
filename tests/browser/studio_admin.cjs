'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules flock -w 600 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_admin.cjs
// Set STUDIO_ADMIN_SHOTS to save screenshots. Real app, Vue, auth, tool openers and templates; no upstream traffic.
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');
const origin = 'https://studio-admin.test';
const read = file => fs.readFileSync('frontend/html/' + file, 'utf8');
const html = read('index.html').replace(/{% include '([^']+)' %}/g, (_, file) => read(file));
const overview = '/api/admin/auto-update/overview';
const operator = {id:'local-1', username:'Studio', role:'admin', is_admin:true};
const sample = {
    zone:'Asia/Hong_Kong', as_of:'2027-01-02 08:30', next_daily:'2027-01-03 04:00', interval:60,
    dates:{shop_jp:'2027-01-02', shop_en:'2027-01-01', limitless_jp:'2026-12-31', limitless_global:'2026-12-30'},
    shop_backlog:12, limitless_snapshot_gaps:0, paged_shop:false,
    jobs:[
        {pipeline:'card_db', status:'succeeded', last_success:'2027-01-02 04:12', last_attempt:'2027-01-02 04:00'},
        {pipeline:'jp_decks.daily', status:'partial', failed:2, changed:0, unchanged:null, pending:12,
            error:'raw-trace-must-not-display', retry_at:'2027-01-02 08:45', last_attempt:'2027-01-02 08:20',
            last_success:'2027-01-01 04:30', attempt:2, run_id:'shop-2027-01-02'},
        {pipeline:'limitless', status:'no_change', last_attempt:'2027-01-02 04:35'},
        {pipeline:'jp_decks.history', status:'succeeded'},
        {pipeline:'limitless.history', status:'running', last_attempt:'2027-01-02 08:24'}
    ]
};
const responses = {
    '/api/admin/deck-mapping/stats':{stats:{}}, '/api/admin/deck-update/status':{}, '/api/admin/deck-mapping/status':{},
    '/api/admin/limitless-meta/annotate/status':{running:false},
    '/api/admin/limitless/update/status':{}, '/api/admin/limitless/rematch/status':{}, '/api/admin/limitless/rematch/stats':{stats:{}},
    '/api/admin/data-health':{}, '/api/admin/card-bindings':{bindings:[]}, '/api/admin/provisional/list':{cards:[]},
    '/api/admin/decks':{decks:[]}, '/api/admin/users':{users:[{id:'test-user-7',username:'Test account',email:'demo@example.test',role:'user',created_at:'2026-08-07'}]},
    '/api/crawler/status':{}, '/api/crawler/expansions':{expansions:[]},
    '/api/limitless-jp/sets':{status:'success',sets:[]}, '/api/limitless-jp/status':{},
    '/api/admin/regulation-settings':{marks:[]}, '/api/admin/card-roles/status':{},
    '/api/admin/card-roles/list':{tags:[],total:0}, '/api/admin/ai-settings':{settings:{AI_MODEL:'local-test'}},
    '/api/limitless-meta/field':{window:{days:30,from:'2026-12-04',to:'2027-01-02'},decks:0,
        tournaments:{count:0,total_players:0,median_players:0,items:[]},combinations:[]},
    '/api/limitless-meta/briefs':{briefs:[]},
    '/api/limitless-tournaments/list':{tournaments:[]}
};
let browser;
before(async () => {
    browser = await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome', headless:true,
        args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking']});
});
after(() => browser?.close());

async function studio(t, width=1440, user=operator) {
    const mobile = width < 768;
    const p = await browser.newPage({serviceWorkers:'block',isMobile:mobile,hasTouch:mobile,
        viewport:{width,height:mobile ? 800 : 900},reducedMotion:'reduce'});
    p.setDefaultTimeout(15000);
    p.setDefaultNavigationTimeout(45000);
    const api = {requests:[], user, summary:sample};
    const errors = [];
    p.on('pageerror', e => errors.push(e.stack));
    p.on('console', message => { if (message.type()==='error' && /(?:Type|Reference|Syntax)Error/.test(message.text())) errors.push(message.text()); });
    p.on('dialog', async d => { errors.push(d.message()); await d.dismiss(); });
    t.after(async () => { await p.close(); assert.deepEqual(errors,[]); });
    await p.route('**/*', async route => {
        const request = route.request(), url = new URL(request.url()), file = url.pathname;
        if (url.origin === origin && request.method() === 'GET') {
            if (file === '/') return route.fulfill({body:html,contentType:'text/html; charset=utf-8'});
            if (file.startsWith('/static/')) return route.fulfill({path:'frontend/'+file.slice(8)});
            if (file === '/favicon.ico') return route.fulfill({status:204});
            if (file === '/api/auth/user') return route.fulfill({json:{is_authenticated:!!api.user,user:api.user}});
            if (file === '/api/workspace') return route.fulfill({json:{success:true,workspace:[]}});
            api.requests.push(file + url.search);
            if (file === overview) {
                const snapshot = api.summary, status = api.status || 200;
                if (api.pause) await api.pause;
                return route.fulfill({status,json:{success:status===200,overview:snapshot}});
            }
            if (file === '/api/admin/users' && api.usersPause) await api.usersPause;
            if (Object.hasOwn(responses,file)) return route.fulfill({json:{success:true,status:{running:false},...responses[file]}});
        }
        // The existing add-card form references remote energy icons. Keep those requests offline too.
        if (url.hostname === 'asia.pokemon-card.com' && file.startsWith('/various_images/energy/') && request.resourceType() === 'image') return route.fulfill({status:204});
        errors.push(request.method()+' '+url.href);
        return route.abort();
    });
    await p.goto(origin);
    await p.waitForFunction(() => {
        window.v = document.getElementById('app')?.__vue_app__?._container._vnode.component.proxy;
        return v?.authGeneration && !v.workspaceLoading;
    });
    return {p,api};
}
const center = p => p.locator('[data-layer="管理中心"][open]');
const button = (where,name) => where.getByRole('button',{name,exact:true});
async function open(p, touch=false) {
    const action = touch ? 'tap' : 'click';
    await button(p,'更多工具')[action]();
    await button(p,'管理中心')[action]();
    await center(p).waitFor();
    await p.evaluate(() => document.fonts.ready);
}
async function ready(p) {
    await p.waitForFunction(() => !v.adminCenter.overview.loading && !!v.adminCenter.overview.snapshot);
}
async function shot(p, name) {
    if (!process.env.STUDIO_ADMIN_SHOTS) return;
    await p.screenshot({path:path.join(process.env.STUDIO_ADMIN_SHOTS, name+'.png'),animations:'disabled'});
}
async function layout(p) {
    const bad = await center(p).evaluate(el => [...el.querySelectorAll('button, .ac-scroll, .ac-panel, .ac-bar, nav, .ac-line, .ac-detail')]
        .filter(n => n.getClientRects().length && (n.scrollWidth > n.clientWidth + 1 ||
            n.matches('button') && (n.offsetHeight < 44 || n.offsetWidth < 44)))
        .map(n => [n.className,n.innerText.slice(0,36),n.clientWidth,n.scrollWidth,n.offsetHeight]));
    assert.deepEqual(bad,[]);
}
async function launch(p,name,layer,setup) {
    const target = button(center(p),name);
    await target.click();
    const child = p.locator(`[data-layer="${layer}"]`);
    await child.waitFor();
    assert.equal(await center(p).count(),0);
    if (setup) await setup(child);
    await p.keyboard.press('Escape');
    await center(p).waitFor();
    assert.equal(await target.evaluate(el => el === document.activeElement),true);
}

test('唯一入口只取摘要；異常、補漏及來源直達正確工具，鍵盤返回不改動牌組',async t => {
    const {p,api} = await studio(t);
    const c = center(p);
    await open(p);
    await ready(p);
    await shot(p,'admin-1440');
    await layout(p);
    assert.deepEqual(api.requests,[overview]);
    const before = await p.evaluate(()=>[v.activeDeckTabId,v.activeDeckTab.editSeq,v.activeDeckTab.historyIndex]);
    assert.doesNotMatch(await c.innerText(), /raw-trace|已是最新/);
    await p.keyboard.press('Tab');
    await p.keyboard.press('Shift+Tab');
    assert.equal(await c.evaluate(el=>el.contains(document.activeElement)),true);
    await c.locator('h3').first().click();
    await p.keyboard.press('Control+z');
    await p.keyboard.press('/');
    await p.keyboard.press('?');
    assert.equal(await p.evaluate(()=>v.activeActivity==='workspace' && !v.showShortcuts),true);
    const row = c.locator('.ac-job').filter({hasText:'Shop 日更'});
    await row.locator('.ac-toggle').click();
    assert.deepEqual(await row.locator('dd').allTextContents(),['0','未知','2','12']);
    assert.match(await row.innerText(),/預計重試/);
    await launch(p,'Shop 日更：開啟Shop 牌組匯入','匯入牌組管理',async () => {
        assert.equal(await p.evaluate(()=>v.deckAdminTab),'jp');
        await ready(p);
    });
    await launch(p,'Limitless 補漏：開啟Limitless 賽事牌組','匯入牌組管理',async () => {
        assert.equal(await p.evaluate(()=>v.deckAdminTab),'cl');
        await ready(p);
    });
    await launch(p,'開啟中文卡更新','中文卡更新');
    assert.ok(api.requests.includes('/api/crawler/status'));
    assert.ok(!api.requests.includes('/api/crawler/expansions'));
    assert.ok(!api.requests.some(r=>/users|admin\/decks|ai-settings|limitless-jp/.test(r)));
    await button(c,'全部任務').click();
    assert.equal(await c.locator('.ac-job').count(),5);
    await shot(p,'admin-sources-1440');
    await p.keyboard.press('Escape');
    assert.ok(await button(c,'全部任務').isVisible());
    await p.keyboard.press('Escape');
    await c.waitFor({state:'detached'});
    assert.equal(await p.evaluate(()=>document.activeElement.getAttribute('aria-label')),'更多工具');
    assert.deepEqual(await p.evaluate(()=>[v.activeDeckTabId,v.activeDeckTab.editSeq,v.activeDeckTab.historyIndex]),before);
    await p.keyboard.press('?');
    assert.equal(await p.evaluate(()=>v.showShortcuts),true);
});

test('分類不預取；原八入口及賽制、Meta、標籤使用真正開窗函數；私密篩選與表單不殘留',async t => {
    const {p,api} = await studio(t);
    const c = center(p);
    await open(p);
    await ready(p);
    const nav = name => button(c.locator('nav'),name).click();
    for (const s of ['進階工具','資料覆核','帳戶與設定','內容與分享','來源與任務']) await nav(s);
    assert.deepEqual(api.requests,[overview]);
    await launch(p,/^中文卡更新.*台灣/, '中文卡更新');
    await launch(p,/^Shop 牌組匯入 /, '匯入牌組管理');
    await launch(p,/^Limitless 賽事牌組 /, '匯入牌組管理');
    await nav('資料覆核');
    await launch(p,/^資料健康與對卡 /,'資料健康');
    await launch(p,/^新增卡片 /,'新增卡片');
    await nav('內容與分享');
    await p.evaluate(()=>{ v.deckManagerShowAll=true; });
    await launch(p,/^查閱分享牌組 /,'牌組管理',async child=>{
        await p.waitForFunction(()=>!v.deckManagerLoading);
        assert.equal(await p.evaluate(()=>v.deckManagerShowAll),false);
        assert.ok(api.requests.some(r=>r.split('?')[0]==='/api/admin/decks'));
        assert.ok(!api.requests.some(r=>r.includes('all=true')));
        await button(child,'包括非公開…').click();
        assert.ok(!api.requests.some(r=>r.includes('all=true')));
        await button(child,'確認查閱').click();
        await p.waitForFunction(()=>v.deckManagerShowAll);
        assert.ok(api.requests.some(r=>r.includes('all=true')));
        await p.waitForFunction(()=>!v.deckManagerLoading);
    });
    assert.equal(await p.evaluate(()=>v.deckManagerShowAll),false);
    await launch(p,/^Limitless Meta 簡報 /,'Limitless',async()=>{
        await p.waitForFunction(()=>v.limitlessField && !v.limitlessFieldLoading);
        assert.equal(await p.evaluate(()=>v.limitlessMobileTab),'field');
    });
    await nav('帳戶與設定');
    await launch(p,/^賽季與賽制設定 /,'賽制設定');
    assert.ok(!api.requests.includes('/api/admin/users'));
    await launch(p,/^管理用戶 /,'管理面板',async child => {
        await p.waitForFunction(()=>v.adminUsers.length===1);
        await child.locator('.people-row').click();
        await button(p,'重設密碼').click();
        await p.locator('[data-layer="編輯用戶"] input[type=password]').first().fill('fictional');
        await p.keyboard.press('Escape');
        assert.equal(await p.evaluate(()=>v.showAdminPanel && !v.editUserData.password),true);
    });
    assert.equal(await p.evaluate(()=>v.adminUsers.length),0);
    await nav('進階工具');
    await launch(p,/^日本卡更新 /,'日本卡更新');
    assert.ok(!api.requests.includes('/api/admin/ai-settings'));
    await launch(p,/^卡牌效果標籤與 AI 設定 /,'匯入牌組管理',async () => {
        assert.ok(!api.requests.includes('/api/admin/ai-settings'));
        await button(p,'AI 設定').click();
        await p.waitForFunction(()=>v.deckAdminTab==='roles' && v.aiSettingsForm.AI_MODEL==='local-test');
    });
    assert.equal(await p.evaluate(()=>v.aiSettingsForm.AI_MODEL),'');
});

test('未知不是零，失敗只留上次時間，慢回應不重複請求，重試可恢復', async t => {
    const {p,api} = await studio(t);
    const c = center(p);
    let resume;
    api.pause = new Promise(resolve=>{ resume=resolve; });
    await open(p);
    assert.equal(await button(c,'重新整理').isDisabled(),true);
    await button(c,'重新整理').dispatchEvent('click');
    await c.getByText('回應較慢，仍在讀取…').waitFor();
    assert.deepEqual(api.requests,[overview]);
    resume();
    await ready(p);
    api.status=503;
    await button(c,'重新整理').click();
    await c.getByText('目前狀態未知').waitFor();
    await shot(p,'admin-retry-1440');
    assert.match(await c.innerText(),/上次資料截至 2027-01-02 08:30/);
    assert.doesNotMatch(await c.innerText(),/部分完成|日更已完成|待補詳情\s*12/);
    api.status=200;
    api.summary={jobs:[], shop_backlog:null, limitless_snapshot_gaps:0};
    await button(c,'重試').click();
    await ready(p);
    assert.match(await c.innerText(),/未有任務紀錄/);
    assert.deepEqual(await c.locator('.ac-metric b').allTextContents(),['未知','未知','0']);
    api.summary={jobs:[null,{pipeline:'card_db',status:'failed',error:'synthetic private string'},
        {pipeline:'jp_decks.daily',status:'blocked',blocked_by:'card_db'},
        {pipeline:'limitless',status:'waiting'}, {pipeline:'limitless.history',status:'no_change',planned_count:0},
        {pipeline:'openAdminPanel',status:'__proto__'}]};
    await button(c,'重新整理').click();
    await ready(p);
    assert.match(await c.innerText(),/等候官方卡庫放行/);
    assert.match(await c.innerText(),/尚未派工/);
    assert.equal(await c.locator('.ac-job').filter({hasText:'沒有計劃處理的項目'}).locator('strong.ac-neutral').count(),1);
    assert.doesNotMatch(await c.innerText(),/synthetic|openAdminPanel|最新|停更/);
    assert.equal(await c.locator('.ac-job').last().getByRole('button').count(),1);
    assert.deepEqual(api.requests,Array(4).fill(overview));
});

test('訪客、一般用戶、字串假權限及過期工作階段均不可直接開啟',async t => {
    const {p,api} = await studio(t,1440,null);
    await button(p,'更多工具').click();
    assert.equal(await button(p,'管理中心').count(),0);
    for (const user of [null,{...operator,is_admin:false},{...operator,is_admin:'false'},{...operator,role:'user'}]) {
        await p.evaluate(user=>{v.user=user; v.openAdminCenter();},user);
        assert.equal(await center(p).count(),0);
    }
    await p.evaluate(user=>{ v.user=user; v.sessionExpired=true; v.openAdminCenter(); },operator);
    assert.equal(await center(p).count(),0);
    assert.deepEqual(api.requests,[]);
});

test('轉帳戶及轉牌組分頁清理：不接收舊摘要、遲到名單；權限失效時退出工具',async t => {
    const {p,api} = await studio(t);
    let resume;
    api.pause = new Promise(resolve=>{ resume=resolve; });
    await open(p);
    await p.waitForFunction(()=>v.adminCenter.overview.loading);
    assert.deepEqual(api.requests,[overview]);
    api.user = {...operator,id:'local-2'};
    await p.evaluate(()=>v.checkAuth());
    assert.equal(await center(p).count(),0);
    // The stub snapshots the response when the request arrives, not on resume.
    // Give account 2 its own response before opening, while #1 is still held.
    api.summary = {...sample,shop_backlog:83};
    await open(p);
    assert.equal(await p.evaluate(()=>v.adminCenter.overview.snapshot),null);
    resume();
    await ready(p);
    assert.equal(await p.evaluate(()=>v.adminCenter.overview.snapshot.shop_backlog),83);
    assert.deepEqual(api.requests,[overview,overview]);
    await button(center(p),'帳戶與設定').click();
    api.usersPause=new Promise(resolve=>{resume=resolve;});
    await button(center(p),/^管理用戶 /).click();
    await p.locator('[data-layer="管理面板"]').waitFor();
    await p.evaluate(()=>{v.user.is_admin=false;});
    assert.equal(await p.locator('[data-layer]:visible').count(),0);
    resume();
    await p.waitForFunction(()=>!v.adminUsersLoading);
    assert.equal(await p.evaluate(()=>v.adminCenter.overview.snapshot===null && !v.adminUsers.length),true);
    await p.evaluate(()=>v.checkAuth());
    await open(p);
    await ready(p);
    await p.evaluate(()=>{const tab=v.createDeckTab(); v.deckTabs.push(tab); v.activateDeckTab(tab.id);});
    assert.equal(await center(p).count(),0);
    assert.equal(await p.evaluate(()=>v.adminCenter.overview.snapshot),null);
    await open(p);
    await ready(p);
    api.user={...api.user,role:'user',is_admin:false};
    api.status=403;
    await button(center(p),'重新整理').click();
    await center(p).waitFor({state:'detached'});
    assert.equal(await p.evaluate(()=>v.adminCenter.overview.snapshot),null);
    await p.evaluate(()=>v.openAdminCenter());
    assert.equal(await center(p).count(),0);
});

for (const width of [360,390]) test(`觸控 ${width}：分類往返、任務展開、長字、窄屏與鍵盤高度`, async t=>{
    const {p,api} = await studio(t,width);
    const c = center(p);
    await open(p,true);
    await ready(p);
    await layout(p);
    await shot(p,`admin-${width}`);
    await button(c,'分類').tap();
    if (width===390) await shot(p,'admin-sections-390');
    await layout(p);
    await button(c,'資料覆核').tap();
    await layout(p);
    await button(c,/^新增卡片 /).tap();
    await p.locator('[data-layer="新增卡片"] [data-dismiss]').tap();
    await c.waitFor();
    await button(c,'返回總覽').tap();
    api.summary={...sample,jobs:[{...sample.jobs[1],run_id:'verylong-id-'.repeat(25)}]};
    await button(c,'重新整理').tap();
    await ready(p);
    await c.locator('.ac-toggle').first().tap();
    await c.locator('.ac-detail').first().waitFor();
    if (width===390) {
        await p.setViewportSize({width:768,height:540});
        await layout(p);
    }
    await layout(p);
    await p.setViewportSize({width:320,height:380});
    await layout(p);
    await p.setViewportSize({width,height:380});
    await p.evaluate(()=>{document.documentElement.style.fontSize='200%';});
    await layout(p);
    await button(c,'關閉管理中心').tap();
    assert.equal(await center(p).count(),0);
});
