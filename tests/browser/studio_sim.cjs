'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules flock -w 600 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_sim.cjs
// Optional SIM_OUT saves screenshots. SIM_ART points to the offline preview's fictional sample.cjs.
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright-core');
const read = name => fs.readFileSync('frontend/html/' + name, 'utf8');
const html = read('index.html').replace(/{% include '([^']+)' %}/g, (_, file) => read(file));
const origin = 'https://simulator.test';
const art = process.env.SIM_ART && require(process.env.SIM_ART);
const labels = '冰晶龍ex 冰晶龍 雪原幼龍 潮汐鯨 寒霧鳥 光輝月兔 青嵐博士 巡海員 天文研究員 極地探險家 高級球 交換裝置 能量回收 頂尖捕捉器 超級釣竿 神奇糖果 滑板 冰封海灣 基本水能量'.split(' ');
const counts = [3,3,4,2,2,1,4,3,2,2,4,3,3,1,2,4,2,2,13];
const cards = labels.map((name,i) => ({name, printingId:'D'+(101+i), card_type:i<6?'Pokémon':i===18?'Energy':'Trainer',
    sub_type:i<2?'Stage 1':i<6?'Basic':i===18?'Basic Energy':'Item', ...art?.cards[i], image_url:`/sample/${i}.svg`}));
const faces = Object.fromEntries(cards.map(c => [c.printingId,c]));
const doc = {schemaVersion:2, title:'冰晶龍 ex · 潮汐引擎', lines:cards.map(({printingId},i)=>({printingId,qty:counts[i]}))};
let browser;
before(async () => {
    browser = await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome', headless:true,
        args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking']});
});
after(async () => browser?.close());

async function editor(t, width=1440) {
    const mobile = width < 768;
    const p = await browser.newPage({viewport:{width,height:width===360?740:mobile?844:960}, isMobile:mobile, hasTouch:mobile,
        reducedMotion:'reduce', serviceWorkers:'block'});
    p.setDefaultTimeout(20000);
    const errors = [];
    p.on('pageerror', e => errors.push(e.stack));
    t.after(async () => { await p.close(); assert.deepEqual(errors,[]); });
    await p.route('**/*', route => {
        const req = route.request(), u = new URL(req.url()), file = u.pathname;
        if (u.origin === origin) {
            if (file === '/') return route.fulfill({body:html,contentType:'text/html; charset=utf-8'});
            if (file.startsWith('/static/')) return route.fulfill({path:'frontend/'+file.slice(8)});
            if (file === '/favicon.ico') return route.fulfill({status:204});
            if (file === '/api/auth/user') return route.fulfill({json:{success:true,is_authenticated:false}});
            if (file === '/api/deck/validate' && req.method()==='POST') {
                const {content,include_faces} = req.postDataJSON();
                const total_cards = (include_faces?content:content.lines).reduce((s,r)=>s+r.qty,0);
                return route.fulfill({json:{success:true,validation:{structure_ok:true,ok:total_cards===60,total_cards},faces}});
            }
            const match = /^\/sample\/(\d+)\.svg$/.exec(file);
            if (match) return route.fulfill({contentType:'image/svg+xml',body:art?.illustration(+match[1]) ||
                `<svg xmlns="http://www.w3.org/2000/svg" width="150" height="210"><rect width="150" height="210" fill="hsl(${+match[1]*22} 70% 30%)"/><text x="10" y="90" fill="white">${labels[match[1]]}</text></svg>`});
        }
        errors.push(req.method()+' '+req.url());
        return route.abort();
    });
    await p.goto(origin);
    await p.waitForFunction(() => {
        window.v = document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return v?.authGeneration && v.activeDeckTab && v.activeDeckTab.sessionId === v.getSessionId();
    });
    return p;
}
const dialog = p => p.getByRole('dialog',{name:'起手模擬'});
const button = (p,name) => dialog(p).getByRole('button',{name,exact:true});
async function snapshot(p, name) {
    const overflow = await dialog(p).evaluate(el => [el,...el.querySelectorAll('.sim-scroll,.sim-run,.sim-settings,.sim-tabs,.sim-choices')]
        .filter(n=>n.clientWidth && n.scrollWidth>n.clientWidth+1).map(n=>[n.className,n.scrollWidth,n.clientWidth]));
    assert.deepEqual(overflow,[],name);
    if (!process.env.SIM_OUT) return;
    fs.mkdirSync(process.env.SIM_OUT,{recursive:true});
    await p.evaluate(async()=>{await document.fonts.ready; await Promise.all([...document.querySelectorAll('.simulator img')].map(i=>i.decode().catch(()=>{})));});
    await p.screenshot({path:path.join(process.env.SIM_OUT,`${p.viewportSize().width}-${name}.png`)});
}
async function prepare(p) {
    await p.evaluate(async doc => {
        const {cards,meta,title} = DeckCodec.decode(doc);
        v.openImportedDeckTab({title,meta,cards:await DeckCodec.hydrate(cards)});
        window.seed = s => { Math.random = () => ((s = (Math.imul(1664525,s)+1013904223) >>> 0)/4294967296); };
        document.querySelector('.sim-link').addEventListener('click',()=>seed(3),{once:true,capture:true});
    },doc);
    await p.waitForFunction(()=>v.deck.length===60);
}
const state = p => p.evaluate(()=>[v.activeDeckTab.editSeq, v.activeDeckTab.historyIndex, v.activeDeckTab.dirty, v.deck.map(c=>c.uniqueId)]);
const done = p => p.waitForFunction(()=>!v.isSimulating && v.simProgress===100);

test('1440 · 空組、真實匯入及開窗、手牌與獎賞、模擬及理論均不改牌組或歷史',async t=>{
    const p = await editor(t);
    await p.locator('.sim-link').click();
    await dialog(p).getByText(/還未有卡牌/).waitFor();
    await button(p,'返回牌組').click();
    await p.locator('header button[title="匯入牌組"]').click();
    await p.getByRole('dialog').getByRole('combobox').selectOption('json');
    await p.getByLabel('牌表內容').fill(JSON.stringify(doc));
    await p.getByRole('button',{name:'預覽匯入',exact:true}).click();
    await p.getByRole('button',{name:'確認匯入',exact:true}).click();
    await p.waitForFunction(()=>v.deck.length===60 && !v.activeDeckTab.hydrating);
    const initial = await state(p);
    await p.evaluate(()=>document.querySelector('.sim-link').addEventListener('click',()=>{ let s=3; Math.random=()=>((s=(Math.imul(1664525,s)+1013904223)>>>0)/4294967296); },{once:true,capture:true}));
    await p.locator('.sim-link').click();
    await dialog(p).waitFor();
    assert.ok(await dialog(p).evaluate(d=>d.contains(document.activeElement)));
    assert.equal(await p.evaluate(()=>v.basicCount),9);
    assert.equal(await p.locator('.sim-hand figure').count(),7);
    assert.equal(await p.locator('.prizes button').count(),6);
    assert.equal(await p.locator('.prizes img').count(),0);
    await snapshot(p,'hand');
    await button(p,'獎賞卡 1 · 翻開').click();
    assert.equal(await p.locator('.prizes img').count(),1);
    await p.locator('.prizes button').first().click();
    assert.equal(await p.locator('.prizes img').count(),0);
    await button(p,'全部翻開').click();
    assert.equal(await p.locator('.prizes img').count(),6);
    await snapshot(p,'revealed');
    await button(p,'全部蓋上').click();
    await button(p,'再抽一次').click();
    assert.equal(await p.evaluate(()=>v.revealedPrizes.size),0);
    await dialog(p).getByRole('combobox').selectOption('1000');
    await button(p,'執行模擬 · 1,000 次').click();
    await done(p);
    assert.equal(await p.locator('.sim-table tbody tr').count(),19);
    assert.ok(await p.evaluate(()=>v.simResults.stats.mulliganCount+v.simResults.stats.prizeRuns===1000));
    await button(p,'獎賞分析').click();
    await dialog(p).getByLabel(/^高級球/).check();
    await dialog(p).getByLabel(/^潮汐鯨/).check();
    await button(p,'執行模擬 · 1,000 次').click();
    await done(p);
    await dialog(p).getByText('全部未入獎').waitFor();
    assert.ok(await p.evaluate(()=>v.simResults.prizeStats.reduce((n,r)=>n+r.count,0) === v.simResults.stats.prizeRuns));
    await snapshot(p,'prizes');
    await button(p,'理論機率').click();
    assert.equal(await p.locator('.sim-table tbody tr').count(),19);
    await dialog(p).getByLabel(/^雪原幼龍/).check();
    assert.equal(await p.locator('.sim-table tbody tr').count(),1);
    const conditional = await p.locator('.sim-table tbody').innerText();
    await dialog(p).getByLabel(/不限首手/).check();
    assert.notEqual(await p.locator('.sim-table tbody').innerText(),conditional);
    await button(p,'清除選取').click();
    await dialog(p).getByLabel(/不限首手/).uncheck();
    await snapshot(p,'math');
    await button(p,'獎賞分析').click();
    assert.equal(await p.locator('.sim-choices :checked').count(),2);
    await button(p,'清除選取').click();
    assert.equal(await p.locator('.sim-table tbody').count(),0);
    await p.keyboard.press('Escape');
    await dialog(p).waitFor({state:'hidden'});
    assert.ok(await p.locator('.sim-link').evaluate(el=>el===document.activeElement));
    assert.deepEqual(await state(p),initial);
});

for (const width of [360,390]) test(`${width} · 觸控試抽、手動重抽、設定、進度及取消、極長名稱、鍵盤`,async t=>{
    const p = await editor(t,width);
    await prepare(p);
    const initial = await state(p);
    await p.locator('.sim-link').tap();
    await dialog(p).waitFor();
    await snapshot(p,'hand');
    assert.ok(await p.locator('.prizes button').evaluateAll(buttons=>buttons.length===6 && buttons.every(b=>b.offsetWidth>=44 && b.offsetHeight>=44)));
    await button(p,'全部翻開').tap();
    await p.evaluate(()=>{ Math.random=()=>.5; });
    await button(p,'再抽一次').tap();
    assert.equal(await p.locator('.prizes button').count(),0);
    assert.equal(await p.evaluate(()=>v.revealedPrizes.size),0);
    await snapshot(p,'mulligan');
    await p.evaluate(()=>{ Math.random=()=>0; });
    await button(p,'重抽一次').tap();
    assert.equal(await p.locator('.prizes button').count(),6);
    assert.equal(await p.locator('.prizes img').count(),0);
    await p.evaluate(()=>seed(13));
    await button(p,'執行模擬 · 100 次').tap();
    await done(p);
    await button(p,'查看統計').tap();
    assert.ok(await p.locator('.sim-table').evaluate(el=>el===document.activeElement && el.getBoundingClientRect().top<200));
    await snapshot(p,'stats');
    await button(p,'設定').tap();
    await dialog(p).getByRole('combobox').selectOption('100000');
    await snapshot(p,'settings');
    await button(p,'執行模擬 · 100,000 次').tap();
    await p.waitForFunction(()=>v.isSimulating && v.simProgress>0);
    await button(p,/取消模擬/).tap();
    assert.deepEqual(await p.evaluate(()=>[v.isSimulating,v.simProgress,v.simResults.stats.totalRuns]),[false,0,100]);
    assert.match(await dialog(p).innerText(),/保留上次完整結果/);
    await button(p,'設定').tap();
    await dialog(p).getByRole('combobox').selectOption('100');
    await button(p,'分類排序').tap();
    await dialog(p).getByLabel(/印度洗牌/).check();
    await dialog(p).getByLabel(/交錯洗牌/).check();
    await dialog(p).getByRole('slider').press('ArrowRight');
    assert.equal(await p.evaluate(()=>v.simSettings.shuffleCount),6);
    assert.equal(await p.evaluate(()=>v.simResults.stats.totalRuns),0);
    await snapshot(p,'shuffle');
    await button(p,'執行模擬 · 100 次').tap();
    await done(p);
    await button(p,'獎賞分析').tap();
    await dialog(p).getByLabel(/^雪原幼龍/).tap();
    await button(p,'執行模擬 · 100 次').tap();
    await done(p);
    await snapshot(p,'prizes');
    await button(p,'理論機率').tap();
    await snapshot(p,'math');
    await button(p,'算法').tap();
    await button(p,'返回結果').tap();
    await button(p,'關閉').tap();
    assert.deepEqual(await state(p),initial);
    await p.evaluate(()=>{
        const cards = v.deck.map(c=>({...c, name:'極長卡名'+c.name+'S'.repeat(90)}));
        v.openImportedDeckTab({cards,title:'ABC'.repeat(140)}); v.openSimModal();
    });
    await button(p,'理論機率').tap();
    await snapshot(p,'long');
    if (width===360) {
        await p.setViewportSize({width:280,height:640});
        await snapshot(p,'compact');
        await p.setViewportSize({width:520,height:390});
        await snapshot(p,'landscape');
    }
    await p.keyboard.press('Tab');
    assert.ok(await dialog(p).evaluate(el=>el.contains(document.activeElement)));
    await p.keyboard.press('Escape');
    await dialog(p).waitFor({state:'hidden'});
});

test('短牌組、不明階段、無基礎、手法固定及未有派獎樣本', async t=>{
    const p = await editor(t,390);
    await p.evaluate(()=>{
        window.load = (size,hasBasic=false) => {
            const cards=Array.from({length:size},(_,i)=>({printingId:'p'+i, name:i?'訊號':'雲鯨 ex',card_type:i?'Trainer':'Pokémon',
                sub_type:i?'Item':hasBasic?'基礎':'',image_url:'/sample/'+(i+1)+'.svg'}));
            v.openImportedDeckTab({cards});v.openSimModal();
        };
        load(6);
    });
    assert.match(await dialog(p).innerText(),/不足 7 張/);
    assert.equal(await p.locator('.sim-hand figure').count(),6);
    assert.ok(await button(p,/執行模擬/).isDisabled());
    await snapshot(p,'short');
    await button(p,'關閉').tap();
    await p.evaluate(()=>load(12,true));
    await button(p,'設定').tap();
    await button(p,'分類排序').tap();
    await button(p,'返回結果').tap();
    assert.match(await dialog(p).innerText(),/只餘 5 張/);
    assert.match(await dialog(p).innerText(),/每次牌序相同/);
    assert.equal(await p.locator('.prizes button').count(),5);
    await button(p,'關閉').tap();
    await p.evaluate(()=>load(13));
    assert.match(await dialog(p).innerText(),/進化階段未明/);
    await button(p,/執行模擬/).tap();await done(p);
    assert.equal(await p.evaluate(()=>v.simResults.stats.mulliganRate),'100.0');
    assert.equal(await p.locator('.prizes button').count(),0);
    await button(p,'獎賞分析').tap();
    assert.match(await dialog(p).innerText(),/無法派獎/);
    assert.ok(await button(p,/執行模擬/).isDisabled());
    await button(p,'理論機率').tap();
    assert.equal(await p.locator('.sim-table tbody tr:first-child td').nth(2).innerText(),'—');
    await dialog(p).getByLabel(/不限首手/).check();
    assert.notEqual(await p.locator('.sim-table tbody tr:first-child td').nth(2).innerText(),'—');
});

test('慢載入與錯誤重試、權限變更、換分頁、關閉及帳戶隔離',async t=>{
    const p = await editor(t);
    await prepare(p);
    await p.evaluate(()=>{v.activeDeckTab.hydrateIssue='請重試';});
    await p.locator('.sim-link').click();
    await dialog(p).getByText(/未能取得完整/).waitFor();
    await p.route('**/api/deck/validate',route=>route.fulfill({status:503,json:{success:false}}),{times:1});
    await button(p,'重新載入卡牌').click();
    await p.waitForFunction(()=>v.activeDeckTab.hydrateIssue?.includes('未能完整') && !v.activeDeckTab.hydrating);
    let release;
    const gate=new Promise(resolve=>{release=resolve;});
    await p.route('**/api/deck/validate',async route=>{await gate;await route.fallback();},{times:1});
    await button(p,'重新載入卡牌').click();
    await dialog(p).getByText(/正在載入/).waitFor();
    assert.equal(await p.locator('.sim-hand').count(),0);
    release();
    await p.waitForFunction(()=>v.simResults.lastHand.length===7 && !v.activeDeckTab.hydrating);
    await p.evaluate(()=>{v.togglePrizeTarget('高級球');v.toggleMathTarget('潮汐鯨');v.simSettings.iterations=100000;v.runSimulation();v.activeDeckTab.readOnly=true;});
    await dialog(p).getByText(/唯讀/).waitFor();
    assert.deepEqual(await p.evaluate(()=>[v.isSimulating,v.simResults.lastHand.length,v.simResults.stats.totalRuns,v.simResults.prizeTargets.size,v.mathTargets.size]),[false,0,0,0,0]);
    await p.evaluate(()=>{v.activeDeckTab.readOnly=false;v.activeDeckTab.meta.unresolved=[{name:'待核對',qty:1}];});
    await dialog(p).getByText(/未配對/).waitFor();
    await p.evaluate(()=>{v.activeDeckTab.meta.unresolved=[];v.sessionExpired=true;});
    await dialog(p).getByText(/重新登入/).waitFor();
    await p.evaluate(()=>{v.sessionExpired=false;v.simSettings.iterations=100000;v.runSimulation();v.showSimModal=false;v.openSimModal();});
    await p.waitForTimeout(70);
    assert.deepEqual(await p.evaluate(()=>[v.isSimulating,v.simResults.stats.totalRuns]),[false,0]);
    await p.evaluate(()=>{
        const tab=v.createDeckTab({title:'B',cards:v.deck});v.deckTabs.push(tab);
        v.togglePrizeTarget('高級球');v.runSimulation();v.activateDeckTab(tab.id);
    });
    await dialog(p).waitFor({state:'hidden'});
    await p.locator('.sim-link').click();
    assert.equal(await p.evaluate(()=>v.simSettings.iterations),100);
    assert.deepEqual(await p.evaluate(()=>[v.simResults.prizeTargets.size,v.simResults.stats.totalRuns,v.simResults.lastHand.every(c=>v.deck.some(k=>k.uniqueId===c.uniqueId))]),[0,0,true]);
    // A guest session staying a guest should keep both its hand and its targets.
    const guest = await p.evaluate(async()=>{
        v.toggleMathTarget('潮汐鯨');v.togglePrizeTarget('高級球');
        const before = v.authGeneration;
        await v.checkAuth();
        return [v.showSimModal, before === v.authGeneration, v.simResults.lastHand.length,
            v.simResults.prizeTargets.size, v.mathTargets.size];
    });
    assert.deepEqual(guest,[true,true,7,1,1]);
    // Actually change identity while a batch is in flight, without forcing the reset ourselves.
    await p.route('**/api/workspace',route=>route.fulfill({json:{success:true,workspace:[]}}));
    await p.route('**/api/auth/user',route=>route.fulfill({json:{success:true,is_authenticated:true,
        user:{id:'player-2',username:'模擬測試',role:'user'}}}));
    await p.evaluate(async()=>{
        v.simSettings.iterations=100000;v.runSimulation();await v.checkAuth();
    });
    await p.waitForFunction(()=>v.user?.id==='player-2' && !v.workspaceLoading);
    await dialog(p).waitFor({state:'hidden'});
    await p.waitForTimeout(100);
    assert.deepEqual(await p.evaluate(()=>[v.isSimulating,v.simResults.lastHand.length,v.simResults.stats.totalRuns,v.simResults.prizeTargets.size,v.mathTargets.size]),[false,0,0,0,0]);
});
