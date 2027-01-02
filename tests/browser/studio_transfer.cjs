'use strict';
// From repo root: NODE_PATH=/tmp/arena-tools/node_modules flock -w 600 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_transfer.cjs
// Set TRANSFER_SHOTS to an existing directory to capture the actual interactions.
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { chromium } = require('playwright-core');
const html = f => readFileSync('frontend/html/' + f, 'utf8');
const index = html('index.html').replace(/{% include '([^']+)' %}/g, (_, path) => html(path));
const origin = 'https://transfer.test';
const names = ['星軌狐', '星軌狐', '星軌狐', '藍月鏡', '藍月鏡', '基本水能量'];
const cards = names.map((name, i) => ({ name, card_id: `D${i}`, printingId: `D${i}`, image_url: `/images/${i}.svg`,
    set_code: 'SKY', set_number: `00${i + 1} / 086`, card_type: i < 3 ? 'Pokémon' : i < 5 ? 'Trainer' : 'Energy' }));
const backup = { schemaVersion: 2, title: '星軌狐・月灣港', format: 'free', rulesVersion: 'v1', sourceRef: { source: 'backup' },
    lines: ['D1', 'D2', 'D1', 'D5'].map((printingId, i) => ({ printingId, qty: [1, 2, 1, 8][i] })),
    unresolved: [{ name: '夜航燈', code: 'SKY 076', qty: 2, reason: '未收錄' }] };
const doc = { schemaVersion: 2, title: '新牌表', lines: [{ printingId: 'D1', qty: 2 }] };
function art(i) {
    const color = ['#3261ba','#543ca3','#0a7572','#805755','#434b80','#2077af'][i];
    return `<svg xmlns="http://www.w3.org/2000/svg" width="300" height="420" viewBox="0 0 300 420">
        <rect width="300" height="420" rx="16" fill="#d4eaf6"/><rect x="8" y="8" width="284" height="404" rx="12" fill="${color}"/>
        <circle cx="${i*44+66}" cy="135" r="70" fill="#cdebff" opacity=".85"/><path fill="#14244c" d="M8 200L93 138L208 200L292 145V300H8Z"/>
        <path fill="${color}" d="M8 160L142 225L292 179V330H8Z"/><path fill="#e6f4ff" d="M135 85L158 164L219 191L153 210L130 279L115 213L60 198L112 166Z"/>
        <g fill="white" font-family="sans-serif"><text x="20" y="44" font-size="27" font-weight="700">${names[i]}</text>
        <text x="22" y="320" font-size="20">星海之光</text><text x="22" y="390" font-size="16">SKY 00${i+1} / 086</text></g>
        <path stroke="#ecf8ff" opacity=".7" d="M22 333H276 M22 345H170"/></svg>`;
}
let browser;
before(async () => { browser = await chromium.launch({ executablePath:process.env.CHROME || '/usr/bin/google-chrome',
    args:['--no-sandbox','--disable-background-networking','--disable-dev-shm-usage'] }); });
after(async () => { await browser?.close(); });
async function pageFor(t, width) {
    const p = await browser.newPage({ viewport:{ width, height:width > 600 ? 940 : 780 }, isMobile:width <= 600, hasTouch:width <= 600, serviceWorkers:'block' });
    const errors = [], calls = [];
    p.setDefaultTimeout(20000);
    p.on('pageerror', e => errors.push(e.message));
    t.after(async () => { await p.close(); assert.deepEqual(errors, []); });
    await p.route('**/*', route => {
        const request = route.request(), url = new URL(request.url()), path = url.pathname;
        if (url.origin === origin) {
            if (path === '/') return route.fulfill({body:index, contentType:'text/html; charset=utf-8'});
            if (path.startsWith('/static/')) return route.fulfill({path:'frontend/' + path.slice(8)});
            if (path === '/favicon.ico') return route.fulfill({status:204});
            if (path === '/api/auth/user') return route.fulfill({json:{is_authenticated:false}});
            if (path === '/api/workspace') return route.fulfill({json:{success:true,workspace:[]}});
            if (/^\/images\/\d\.svg$/.test(path)) return route.fulfill({body:art(+path[8]), contentType:'image/svg+xml'});
            calls.push(path + url.search);
            if (path === '/api/decks/public') return route.fulfill({json:[{id:'Ab3dE6',name:'月海航圖',count:2,is_public:true}]});
            if (path === '/api/search') return route.fulfill({json:cards.filter(c=>c.name.includes(url.searchParams.get('q')))});
            if (path === '/api/deck/validate') {
                const {content, include_faces} = request.postDataJSON();
                const lines = include_faces ? content : [...content.lines, ...content.unresolved];
                const total = lines.reduce((n, c)=>n+c.qty, 0);
                const validation = {total_cards:total, structure_ok:true, ok:total === 60, violations:total === 60 ? [] : [{code:'deck_size',total,expected:60}]};
                const faces = Object.fromEntries(cards.map(c=>[c.printingId, c]));
                return route.fulfill({json:{success:true,validation, ...(include_faces && {faces})}});
            }
            if (path === '/api/deck/Ab3dE6') {
                if (calls.filter(s=>s===path).length === 1) return route.fulfill({status:403,body:'not authorised'});
                return route.fulfill({json:{success:true,id:'Ab3dE6',document:doc,deck:[],is_public:true,card_count:2}});
            }
            if (path === '/api/decks/japanese/D-123') return route.fulfill({json:{success:true,code:'D-123',name:'月灣港',deck:[cards[0]],
                missing_cards:[{name_jp:'夜灯', count:1,variant_id:'987',reason:'not_found'}],fallback_count:1}});
        }
        errors.push(request.url());
        return route.abort();
    });
    await p.goto(origin);
    await p.waitForFunction(() => {
        window.v = document.getElementById('app').__vue_app__?._container?._vnode?.component?.proxy;
        return v?.authGeneration && v?.activeDeckTab;
    });
    await p.evaluate(c => {
        v.currentDeckName = '潮汐引擎';
        v.addCopies(c, 2);
        window.initial = v.activeDeckTab.id;
        window.snapshot = () => [v.activeDeckTab.id === initial, v.deck.map(c=>c.printingId), v.activeDeckTab.meta.unresolved || [], v.deckTabs.length];
    }, cards[3]);
    return {p, calls};
}
const layer = p => p.locator('[data-layer="匯入牌組"]');
const button = (p, name) => layer(p).getByRole('button', {name, exact:true});
const source = p => layer(p).getByRole('combobox');
const text = p => layer(p).getByLabel('牌表內容');
const mode = (p, name) => layer(p).getByRole('radio',{ name });
const current = p => p.evaluate(() => snapshot());
const original = [true, ['D3','D3'], [], 1];
async function show(p) {
    const header = p.locator('header button[title="匯入牌組"]');
    if (await header.isVisible()) await header.click();
    else {
        await p.locator('#show-tools').tap();
        await p.locator('[data-command]').filter({hasText:'匯入牌組'}).tap();
    }
    await layer(p).waitFor();
}
async function shot(p, name) {
    await p.evaluate(() => document.fonts.ready);
    await layer(p).evaluate(el=>Promise.all(el.getAnimations({subtree:true}).filter(a=>a.effect.getTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>{}))));
    const issues = await layer(p).evaluate(el => {
        const bad = [];
        for (const e of [el, ...el.querySelectorAll('.modal-panel,.transfer-body,.transfer-actions,button,.transfer-modes label,.transfer-file,select')]) {
            const r = e.getBoundingClientRect();
            if (r.left < -1 || r.right > innerWidth+1 || e.scrollWidth > e.clientWidth+1 ||
                (e.matches('button,.transfer-modes label,.transfer-file,select') && r.height < 43) ||
                (e.matches('.transfer-actions') && r.bottom > visualViewport.offsetTop + visualViewport.height+1)) bad.push(e.className);
        }
        return bad;
    });
    assert.deepEqual(issues, [], name);
    if (process.env.TRANSFER_SHOTS) await p.screenshot({path:join(process.env.TRANSFER_SHOTS,name+'.png')});
}

test('1440：由頁首開啟、來源切換保留草稿、鍵盤取消復原焦點；JSON 檔名、修訂、替換未解行與整批復原', async t => {
    const {p} = await pageFor(t,1440);
    await show(p);
    assert.ok(await button(p,'預覽匯入').isDisabled());
    await text(p).fill('星軌狐 2張\n藍月鏡 1張\n基本水能量 8張');
    await source(p).selectOption('json'); assert.equal(await text(p).inputValue(),'');
    await source(p).selectOption('text'); assert.match(await text(p).inputValue(),/星軌狐/);
    await shot(p,'1440-input');
    await p.keyboard.press('Escape');
    assert.equal(await p.evaluate(()=>document.activeElement.title),'匯入牌組');
    await show(p); assert.equal(await text(p).inputValue(),'');
    await source(p).selectOption('json');
    await mode(p,/替換目前分頁/).check();
    await layer(p).locator('input[type=file]').setInputFiles({name:'星海備份.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(backup))});
    await button(p,'確認替換').waitFor();
    assert.match(await layer(p).innerText(),/星海備份\.json/);
    assert.match(await layer(p).innerText(),/替換「潮汐引擎」.*2 → 14 張/);
    await shot(p,'1440-replace');
    await button(p,'返回修改').click();
    await text(p).fill(JSON.stringify({...backup,title:'已修訂'}));
    await button(p,'預覽匯入').click(); await button(p,'確認替換').waitFor();
    assert.match(await layer(p).innerText(),/星海備份\.json（已修改）/);
    p.once('dialog',d=>d.dismiss());
    await button(p,'確認替換').click();
    assert.deepEqual(await current(p),original);
    assert.match(await layer(p).getByRole('alert').innerText(),/未有替換/);
    p.once('dialog',d=>d.accept());
    await button(p,'確認替換').click();
    assert.deepEqual(await current(p),[true, ['D1','D2','D2','D1',...Array(8).fill('D5')],backup.unresolved,1]);
    assert.deepEqual(await p.evaluate(()=>[v.currentDeckName,v.activeDeckTab.meta.format || 'standard',v.undo()]),['潮汐引擎','standard',true]);
    assert.deepEqual(await current(p),original);
});

test('390：實際觸控文字檔、逐行選異畫、返回重選、保留缺卡；追加超額改開新頁毋須重搜', async t => {
    const {p,calls} = await pageFor(t,390);
    await show(p);
    await mode(p,/加入目前分頁/).check();
    await layer(p).locator('input[type=file]').setInputFiles({name:'月灣港.txt',mimeType:'text/plain',buffer:Buffer.from('星軌狐 ２張\r\n星軌狐 1張\r藍月鏡 3張\n未收錄 2張')});
    const choose = id => layer(p).getByRole('button',{name:new RegExp(id)}).tap();
    await button(p,'保留為未解').waitFor();
    await shot(p,'390-choose');
    await choose('D0'); await choose('D1'); await button(p,'上一行').tap();
    await choose('D2'); await choose('D3');
    await button(p,'改用新分頁').waitFor();
    assert.match(await layer(p).getByRole('alert').innerText(),/同名 4 張/);
    assert.deepEqual(await current(p),original);
    await button(p,'重選卡圖').tap(); await choose('D4');
    await button(p,'改用新分頁').tap();
    assert.match(await layer(p).innerText(),/新分頁「文字匯入/);
    await shot(p,'390-review');
    await button(p,'確認匯入並保留未解行').tap();
    assert.deepEqual(await current(p),[false,['D0','D0','D2','D4','D4','D4'],[{name:'未收錄',qty:2,reason:'找不到相符的印刷'}],2]);
    assert.equal(calls.filter(s=>s.startsWith('/api/search')).length,3);
    assert.deepEqual(await p.evaluate(()=>v.deckTabs[0].deck.map(c=>c.printingId)),['D3','D3']);
});

test('360：唯讀、長檔名、窄鍵盤視窗、輸入法、六碼 403 重試；日碼缺卡及取消', async t => {
    const {p,calls} = await pageFor(t,360);
    await p.evaluate(()=>{ v.activeDeckTab.readOnly = true; });
    await show(p);
    assert.ok(await mode(p,/加入目前分頁/).isDisabled());
    assert.ok(await mode(p,/替換目前分頁/).isDisabled());
    await shot(p,'360-form');
    await layer(p).locator('input[type=file]').setInputFiles({name:'A'.repeat(126)+'.json',mimeType:'application/json',buffer:Buffer.from('{')});
    await layer(p).getByRole('alert').waitFor(); await shot(p,'360-long-error');
    await source(p).selectOption('share');
    const code = p.getByLabel('分享碼',{exact:true});
    await code.fill('Ab3dE6');
    await code.dispatchEvent('keydown',{ key:'Enter',isComposing:true });
    assert.deepEqual(calls,[]);
    await p.setViewportSize({width:360,height:354});
    await shot(p,'360-short');
    await code.press('Enter');
    assert.match(await layer(p).getByRole('alert').innerText(),/權限/);
    assert.deepEqual(await current(p),original);
    await button(p,'重試').tap();
    await button(p,'確認匯入').waitFor();
    await p.setViewportSize({width:360,height:780});
    await button(p,'取消').tap();
    await show(p);
    await source(p).selectOption('japanese');
    await p.getByLabel('日本牌組碼',{exact:true}).fill('D-123');
    await button(p,'預覽匯入').tap();
    await button(p,'確認匯入並保留未解行').waitFor();
    assert.match(await layer(p).innerText(),/奶爸 · 地區未標明 · D-123 → 中文/);
    assert.match(await layer(p).innerText(),/後備對照/);
    await shot(p,'360-japanese');
    await button(p,'取消匯入').tap();
    assert.deepEqual(await current(p),original);
});

test('窄畫面及黃皮膚，牌組庫匯入失敗可原地重試；取消返回原搜尋與按鈕',async t=>{
    const {p} = await pageFor(t,520);
    await p.evaluate(()=>{ document.documentElement.dataset.palette='amber'; });
    await show(p);
    await shot(p,'520-amber');
    await p.setViewportSize({width:280,height:640});
    await shot(p,'280-form');
    await button(p,'取消').tap();
    await p.evaluate(()=>v.openDeckLibrary());
    const query = p.getByRole('searchbox',{name:'搜尋牌組名稱或內容'});
    await query.fill('藍月');
    await Promise.all([p.waitForResponse(r=>new URL(r.url()).searchParams.get('q')==='藍月'), query.press('Enter')]);
    const copy = p.getByRole('button',{name:'複製此牌組'});
    await copy.click();
    await button(p,'重試').waitFor();
    assert.match(await layer(p).innerText(),/分享碼 Ab3dE6/);
    await button(p,'重試').tap();
    await button(p,'確認匯入').waitFor();
    await shot(p,'280-review');
    await p.keyboard.press('Escape');
    await copy.waitFor();
    assert.equal(await copy.evaluate(el=>el===document.activeElement),true);
    assert.equal(await p.evaluate(()=>v.publicDeckSearchQuery),'藍月');
    assert.deepEqual(await current(p),original);
});
