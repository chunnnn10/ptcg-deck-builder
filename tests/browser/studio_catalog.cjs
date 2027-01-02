'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules CATALOG_SHOTS=... flock -w 1800 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_catalog.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright-core');
const origin = 'https://catalog.test';
const html = name => fs.readFileSync('frontend/html/'+name,'utf8');
const index = html('index.html').replace(/{% include '([^']+)' %}/g,(_,name) => html(name));
const sets = [{code:'T1',name:'月光森林',series:'星海系列',card_count:112},
    {code:'T2',name:'冰原之旅',series:'星海系列',card_count:108},{code:'T3',name:'遙遠的海岸',series:'星海系列',card_count:90}];
const report = { id:23, data_generation:'gen-f8',finished_at:'2027-01-01 17:30:22', acknowledged:false,
    issues:['日文來源首頁有 4 副牌組未入庫','自動對卡待批准：12 筆'], unknown_probes:['limitless_partial_snapshots'],status:'unknown',
    counts:{jp_deck_local:775,jp_source_est:775,jp_source_pages:26,jp_missing_newest:4,pending_bindings:12,provisional_open:1,
        limitless_deck_total:322,limitless_tournament_total:18,empty_imported_decks:0,limitless_empty_decks:0},
    probes:{jp_missing_newest:{status:'missing',value:4}},repair_plan:[{task:'shop_daily'}],needs_repair:true };
const bindings = Array.from({length:12},(_,i) => ({ id:i+1,source_lang:'jp',source_key:`jp|T1|${i+1}`,source_set_code:'T1',
    source_set_number:i+1,source_name:i===1?'LongIdentifier'.repeat(10):'夜光の森',tw_name:'月光森林',tw_card_id:String(101+i),
    tw_set_code:'TW1',tw_set_number:'012',status:'pending',method:'auto',tw_image_url:'/images/moon.svg',jp_image_url:'/images_jp/moon.svg' }));
const image = jp => `<svg xmlns="http://www.w3.org/2000/svg" width="150" height="210" viewBox="0 0 150 210"><rect width="150" height="210" fill="${jp?'#acc8f8':'#6cdbc9'}"/><rect x="8" y="8" width="134" height="194" fill="#182749"/><circle cx="85" cy="65" r="38" fill="#edefff"/><path d="M10 119L40 63L80 121L105 88L141 119V142H10Z" fill="#5686ca"/><text x="44" y="183" font-family="sans-serif" font-size="24" fill="white">${jp?'T1':'TW1'}</text></svg>`;
const snap = async (page, name) => {
    if (!process.env.CATALOG_SHOTS) return;
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({path:path.join(process.env.CATALOG_SHOTS,name+'.png'),animations:'disabled'});
};
const button = (p,name) => p.getByRole('button',{name,exact:true});
const click = (p,name) => button(p.locator('.catalog-layer'),name).click();
const detail = (p,text) => p.locator('.cat-body summary').filter({hasText:text}).click();
const fits = async page => assert.deepEqual(await page.locator('.cat-panel,.cat-body,.cat-options,.cat-face').evaluateAll(nodes =>
    nodes.filter(n => n.scrollWidth > n.clientWidth+1).map(n=>[n.className,n.scrollWidth,n.clientWidth])),[]);

test('離線完整工作台：官方來源、第三方補源、健康及跨語言覆核', {timeout:110000}, async t => {
    const browser = await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome',headless:true,
        args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking']});
    t.after(() => browser.close());
    const errors = [], requests = [], jobs = {};
    let localReport = structuredClone(report), denied = false, equal = true, current = null, ackFail = true;
    const p = await browser.newPage({viewport:{width:1440,height:940},hasTouch:true,isMobile:true,serviceWorkers:'block'});
    p.setDefaultTimeout(15000);
    p.on('pageerror',e => { errors.push(e.message); console.error(e.message); });
    await p.route('**/*', async route => {
        const req = route.request(), u = new URL(req.url()), file = u.pathname;
        const reply = (json,status=200) => route.fulfill({json,status});
        if (u.origin !== origin) { errors.push(u.origin); return route.abort(); }
        if (file === '/') return route.fulfill({body:index,contentType:'text/html; charset=utf-8'});
        if (file.startsWith('/static/')) return route.fulfill({path:'frontend/'+file.slice(8)});
        if (file === '/favicon.ico') return route.fulfill({status:204});
        if (file.endsWith('moon.svg')) return route.fulfill({body:image(file.includes('_jp')),contentType:'image/svg+xml'});
        if (file === '/api/auth/user') return reply({is_authenticated:true,user:{id:'demo',username:'Demo',is_admin:true,is_verified:true,role:'admin'}});
        if (file === '/api/workspace') return reply({success:true,workspace:[]});
        if (file === '/api/deck/validate') return reply({success:true,validation:{ok:false,total_cards:0},faces:{}});
        const body = req.postData() && req.postDataJSON();
        requests.push({file,body,query:u.search,method:req.method(),key:req.headers()['idempotency-key']});
        if (denied) return reply({success:false},403);
        if (file.endsWith('/status')) return reply({running:false});
        if (file === '/api/crawler/expansions') return reply({success:true,expansions:sets,last_synced:'2027-01-01T16:00:00'});
        if (file === '/api/jp/crawler/expansions') return reply([{code:'989',name:'星空の旅'}]);
        if (file === '/api/admin/check_version') return reply({success:equal,status:equal?'ok':'unknown',local:{total_cards:499,last_update:'2027-01-01'},
            official:equal?{total_cards:499,total_pages:17}:null,error:'來源失聯'},equal?200:502);
        if (file === '/api/limitless-jp/sets') return reply({status:'success',sets});
        if (file === '/api/limitless-jp/test') return reply({status:'success',card:{name:'夜光の森',set_code:body.set_code,set_number:body.number,skills:[{name:'試驗'}]}});
        if (file.endsWith('/start') || file.endsWith('/repair') || file.endsWith('/scan')) {
            const pipeline = {'/api/jp/crawler/start':'cards.jp','/api/crawler/start':'cards.tw','/api/limitless-jp/start':'cards.limitless_jp',
                '/api/admin/data-health/repair':'data_health.repair','/api/admin/data-health/scan':'data_health.scan'}[file];
            const run_id = 'demo-'+Object.keys(jobs).length;
            jobs[run_id] = {run_id,pipeline,status:'partial',attempt:1,summary:{planned_count:2,failed_count:1,committed_updated:1,failed_ids:['T1-1']}};
            if (file.endsWith('/repair')) current=run_id;
            return reply({success:true,run_id,job_status:'queued'},202);
        }
        if (file.includes('/auto-update/jobs/')) return reply({success:true,job:jobs[file.split('/').at(-1)]});
        if (file === '/api/admin/data-health') return reply({success:true,status:{running:false,run_id:current},report:localReport});
        if (file.endsWith('/ack')) {
            if (ackFail) {ackFail=false; return reply({success:false},500);}
            localReport.acknowledged=true;
            return reply({success:true,report:localReport});
        }
        if (file.endsWith('/card-bindings')) return reply({success:true,bindings:bindings.filter(r => !u.search || r.status===u.searchParams.get('status'))});
        if (file === '/api/cards/batch') return reply([{source:'official',card_id:'202',name:'風之城',set_code:'F2'}]);
        if (file.endsWith('/review')) { bindings.find(r=>r.id===body.id).status='approved'; return reply({success:true}); }
        if (file.endsWith('/provisional/list')) return reply({success:true,cards:[{name:'冰原之星',temp_card_id:'sample',status:'review_required'}]});
        errors.push(file); return route.abort();
    });
    await p.goto(origin);
    await p.waitForFunction(() => {
        window.vm = document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return vm?.authGeneration && vm?.user?.is_admin;
    });
    const open = name => p.evaluate(name=>vm[name](),name);
    const wait = text => p.locator('.catalog-layer').getByText(text,{exact:false}).first().waitFor();
    const ready = () => p.waitForFunction(()=>!vm.catalogTask?.checking && !vm.catalog.listBusy && !vm.catalog.submitting);
    const posts = () => requests.filter(r=>r.method==='POST');
    requests.length = 0;
    await open('openUpdateModal');
    assert.equal(await p.locator('.catalog-layer').getAttribute('data-layer'),'中文卡更新');
    assert.deepEqual(requests.map(r=>r.file),['/api/crawler/status']);
    await click(p,'查狀態'); await ready();
    assert.deepEqual(requests.map(r=>r.file),['/api/crawler/status','/api/crawler/status']);
    await click(p,'讀取系列'); await p.getByLabel(/月光森林/).check();
    await fits(p); await snap(p,'official-1440');
    await click(p,'核對補抓範圍'); await wait('補抓官方繁中卡？');
    assert.equal(posts().length,0);
    await p.keyboard.press('Escape');
    await p.locator('.cat-confirm').waitFor({state:'hidden'});
    assert.equal(await p.evaluate(()=>document.activeElement.textContent.trim()),'核對補抓範圍');
    await click(p,'進階：指定網址');
    await p.getByLabel('官方搜尋網址').fill('https://asia.pokemon-card.com/tw/card-search/list/?keyword=sample');
    await click(p,'改用系列'); assert.equal(await p.evaluate(()=>vm.customUrl),'');
    await p.getByLabel(/月光森林/).check();
    await click(p,'核對補抓範圍'); await click(p,'確認啟動'); await wait('部分完成');
    assert.deepEqual(posts()[0].body,{target_expansion_codes:['T1'],target_regulations:[1,2],update_japanese:false,skip_images:true});
    assert.ok(posts()[0].key); assert.ok(!requests.some(r=>r.file.includes('check_version')));
    await click(p,'日文 · JP'); await ready(); await click(p,'進階：指定 ID');
    await p.getByLabel('起始 ID').fill('990'); await p.getByLabel('結束 ID').fill('980');
    assert.ok(await button(p,'核對補抓範圍').isDisabled());
    await p.setViewportSize({width:390,height:844});
    await p.getByLabel('結束 ID').fill('991'); await fits(p); await snap(p,'official-jp-390');
    await click(p,'核對補抓範圍'); await click(p,'確認啟動'); await wait('部分完成');
    assert.deepEqual(posts().at(-1).body,{mode:'range',start_id:990,end_id:991,workers:5,delay:0.3,skip_images:true});
    await p.setViewportSize({width:1440,height:940});
    await click(p,'繁中 · HK / TW'); await ready();
    await detail(p,'台灣官網'); await click(p,'查詢 TW 總數'); await wait('總數相同');
    assert.doesNotMatch(await p.locator('.cat-panel').innerText(),/最新/);
    equal=false; await click(p,'查詢 TW 總數'); await wait('官網狀態未知');
    assert.deepEqual(await p.evaluate(()=>[vm.versionInfo.localCount,vm.versionInfo.diff]),[499,null]);
    await p.setViewportSize({width:360,height:760});
    await click(p,'Limitless JP 補源'); await ready();
    assert.equal(await p.locator('.catalog-layer').getAttribute('data-layer'),'日本卡更新');
    assert.equal(requests.at(-1).file,'/api/limitless-jp/status');
    await detail(p,'測試單卡解析'); await click(p,'測試解析'); await wait('夜光の森');
    await detail(p,'測試單卡解析');
    await button(p,'讀取系列').tap(); await ready(); await p.getByLabel(/冰原之旅/).tap();
    await fits(p); await snap(p,'limitless-360');
    await click(p,'核對補抓範圍'); await click(p,'確認啟動'); await wait('部分完成');
    assert.deepEqual(posts().at(-1).body,{mode:'sets',targets:['T2'],card_counts:{T2:108},workers:5,delay:0.3});
    await click(p,'關閉'); await p.setViewportSize({width:390,height:844});
    const count=requests.length; await open('openDataHealthModal');
    assert.equal(await p.locator('.catalog-layer').getAttribute('data-layer'),'資料健康');
    assert.deepEqual(requests.slice(count).map(r=>r.file),['/api/admin/data-health']);
    await fits(p); await snap(p,'health-390');
    await click(p,'確認已知悉（全體）'); await click(p,'為全體確認'); await wait('未能確認報告');
    assert.equal(await p.evaluate(()=>vm.catalogReport.acknowledged),false);
    await click(p,'確認已知悉（全體）'); await click(p,'為全體確認'); await wait('全體已知悉報告');
    assert.deepEqual(posts().at(-1).body,{report_id:23});
    await detail(p,'按報告修復'); await click(p,'核對修復計劃'); await wait('確認修復');
    await snap(p,'repair-confirm-390'); await click(p,'確認修復'); await wait('部分完成');
    assert.deepEqual(posts().at(-1).body,{report_id:23,data_generation:'gen-f8'});
    await click(p,'卡牌綁定'); await ready(); assert.equal(requests.at(-1).query,'?status=pending');
    await fits(p); await snap(p,'bindings-390');
    await click(p,'下一頁'); assert.equal(await p.locator('.cat-body article').count(),2);
    await click(p,'上一頁'); await button(p,'手動改綁').first().click();
    await p.getByLabel('繁中官方卡 ID').fill('202'); await click(p,'查核卡牌'); await wait('風之城');
    await p.setViewportSize({width:360,height:440}); await fits(p);
    await click(p,'改綁並批准'); await p.locator('.cat-confirm .btn.primary').click(); await wait('已改綁並批准');
    assert.deepEqual(posts().at(-1).body,{id:1,action:'approve',tw_card_id:'202'});
    await p.setViewportSize({width:320,height:640}); await fits(p);
    await click(p,'臨時卡'); await wait('冰原之星');
    denied=true; await click(p,'重讀清單'); await wait('未獲管理權限');
    assert.deepEqual(await p.evaluate(()=>[vm.cardBindings.length,vm.provisionalList.length,vm.catalogReport,vm.jpExpansionList.length]),[0,0,null,0]);
    await p.keyboard.press('Escape'); await p.locator('.catalog-layer').waitFor({state:'hidden'});
    assert.deepEqual(errors,[]);
});
