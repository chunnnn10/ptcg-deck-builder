'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules flock -w 600 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_sources.cjs
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');
const html = name => fs.readFileSync('frontend/html/'+name,'utf8');
const index = html('index.html').replace(/{% include '([^']+)' %}/g, (_,file) => html(file));
const origin = 'https://sources.test';
const button = (p,name) => p.getByRole('dialog').getByRole('button',{name,exact:true});
const summary = (p,text) => p.locator('.source-admin summary').filter({hasText:text});
const snapshot = {
    zone:'Asia/Hong_Kong', as_of:'2027-01-02 14:30', next_daily:'2027-01-03 04:00', interval:60,
    dates:{shop_jp:'2027-01-02',shop_en:'2026-12-31',limitless_global:'2026-12-27',limitless_jp:'2027-01-01'},
    shop_backlog:12,limitless_snapshot_gaps:8,paged_shop:false,
    cursors:[{source:'limitless.history:global',next_page:12},{source:'limitless.history:jp',next_page:17}],
    jobs:['card_db','jp_decks.daily','jp_decks.history','limitless','limitless.history'].map(pipeline=>({
        pipeline,enabled:true,due:pipeline.includes('history')?'history:2027-01-02T06:00Z':'2027-01-02',
        status:pipeline==='limitless'?'partial':pipeline==='jp_decks.history'?'waiting':'no_change',
        last_status:'no_change',attempt:1,last_attempt:'2027-01-02 04:02',last_success:'2027-01-02 04:16',
        ...(pipeline==='limitless' && {retry_at:'2027-01-02 14:31',last_success:'2027-01-01 04:20',last_status:'partial'}),
        changed:4,unchanged:34,failed:pipeline==='limitless'?1:0,pending:0,
    }))
};
async function shot(page,name) {
    if (!process.env.SOURCES_OUTPUT) return;
    await page.evaluate(()=>document.fonts.ready);
    await page.screenshot({path:path.join(process.env.SOURCES_OUTPUT, name+'.png'),animations:'disabled'});
}
async function fit(p) {
    await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    const problems = await p.locator('.source-admin').evaluate(layer=>{
        const bad = [];
        for (const e of [layer,...layer.querySelectorAll('section,summary,button,input,details,.source-panel,.source-body')]) {
            const r=e.getBoundingClientRect();
            if (!r.width || !r.height || e.closest('details:not([open])') && !e.matches('summary,details')) continue;
            if (r.x < -1 || r.right>innerWidth+1 || e.tagName!=='INPUT' && e.scrollWidth>e.clientWidth+1 ||
                e.matches('button,summary') && (e.offsetHeight<44 || e.offsetWidth<44)) bad.push([e.tagName,e.className,e.textContent.slice(0,25),r.width,r.height,e.clientWidth,e.scrollWidth]);
        }
        return bad;
    });
    assert.deepEqual(problems,[],JSON.stringify(problems));
}
test('真實編輯器：來源、參數、狀態、危險確認、手機觸控與焦點', {timeout:80000}, async t=>{
    const browser = await chromium.launch({executablePath:process.env.CHROME||'/usr/bin/google-chrome',
        headless:true,args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking']});
    t.after(()=>browser.close());
    const p = await browser.newPage({viewport:{width:1440,height:900},hasTouch:true,serviceWorkers:'block'});
    p.setDefaultTimeout(8500);
    const errors=[], calls=[], prompts=[];
    let allow=false, unavailable=false, forbidden=false, busy=false, cancel=false;
    p.on('pageerror', e=>errors.push(e.message));
    p.on('console', msg=>{if (msg.type()==='error' && !/Failed to load resource/.test(msg.text())) errors.push(msg.text().slice(0,160));});
    p.on('dialog', async d=>{prompts.push(d.message()); if (cancel) await d.dismiss(); else await d.accept();});
    await p.route('**/*', route => {
        const req=route.request(), url=new URL(req.url()), file=url.pathname;
        const reply=(json,status=200)=>route.fulfill({status,json:{success:status<400,...json}});
        if (url.origin===origin) {
            if(file==='/') return route.fulfill({body:index,contentType:'text/html; charset=utf-8'});
            if(file.startsWith('/static/')) return route.fulfill({path:'frontend/'+file.slice(8)});
            if(file==='/favicon.ico') return route.fulfill({status:204});
            if(file==='/api/auth/user')return reply({is_authenticated:true,user:{id:'admin-fixture',username:'測試',role:'admin',is_admin:true,is_verified:true}});
            if(file==='/api/workspace')return reply({workspace:[]});
            if(file.startsWith('/api/admin/')) {
                calls.push({path:file+url.search,method:req.method(),key:req.headers()['idempotency-key'],body:req.postDataJSON()});
                if(forbidden)return reply({},403);
                if(file.endsWith('/overview')) return unavailable ? reply({},503) : reply({overview:{...snapshot,paged_shop:allow}});
                if(file.endsWith('/deck-mapping/stats'))return reply({stats:{cards_total:27282,mapping_total:82,mapping_high:81,decks_total:451,decks_with_cards:427,latest_deck_date:'2027-01-02'}});
                if(file.endsWith('/rematch/stats'))return reply({stats:{total_missing:url.search.includes('en')?18:13,affected_decks:8,top_sets:[{set_code:'A3',cnt:4}]}});
                if(file.endsWith('/status'))return reply({status:{running:false}});
                if(file.endsWith('/deck-update/clear')) return reply({});
                if(file.endsWith('/limitless-meta/reset'))return reply({deleted_briefs:32,deleted_caches:1,backup_id:null,reset_epoch:4});
                if(file.endsWith('/limitless-meta/briefs/run'))return reply({created_count:1,skipped_count:3,created:[{label_zh:'合成組合',rank:2,combo_key:'test'}]});
                if(file.endsWith('/update/deck/jp-70083'))return reply({run_id:'manual-7'},202);
                if(file.endsWith('/jobs/manual-7')) return reply({job:{run_id:'manual-7',pipeline:'limitless.deck',status:'succeeded',summary:{message:'已補回合成牌組'}}});
                if(busy && req.method()==='POST')return reply({holder:{pipeline:'jp_decks.mapping',run_id:'lock-'.repeat(23),lease_until:'2027-01-02 06:32:11'}},409);
            }
        }
        errors.push(file);return route.abort();
    });
    await p.goto(origin);
    await p.waitForFunction(()=>{window.vm=document.querySelector('#app').__vue_app__?._container._vnode.component.proxy;return vm?.authGeneration && vm.user?.is_admin;});
    const posts=()=>calls.filter(c=>c.method==='POST');
    await p.evaluate(()=>{document.getElementById('show-tools').focus();vm.openDeckAdmin();});
    const layer=p.locator('.source-admin');
    await p.waitForFunction(()=>vm.sourceReady('stats') && !vm.sourceBlocked && !vm.updateOverview.loading);
    assert.equal(await layer.locator('.source-nav button').count(),2);
    assert.equal(await summary(p,'完整掃描列表').count(),0);
    await p.evaluate(()=>vm.startFullUpdate());
    assert.equal(posts().length,0);
    await p.evaluate(()=>vm.sourceNotice.text='');
    assert.match(await layer.innerText(),/2027-01-02 06:00 UTC/);
    assert.equal(calls.length,4);
    await shot(p,'sources-1440');await fit(p);
    await p.keyboard.press('Escape');await layer.waitFor({state:'detached'});
    assert.equal(await p.evaluate(()=>document.activeElement.id),'show-tools');
    await p.setViewportSize({width:360,height:740});
    await p.evaluate(()=>vm.openDeckAdmin());
    await layer.getByText('2026-12-31').waitFor();
    await fit(p);await shot(p,'shop-360');
    await button(p,'手動工具').tap();
    await summary(p,'危險操作').tap();
    const risk=layer.locator('.source-danger');
    const clear=risk.locator('button');
    assert.ok(await clear.isDisabled());
    await risk.getByText('已核對範圍',{exact:false}).tap();
    await risk.getByRole('textbox').fill('清除匯入牌組');
    await risk.getByText('同時清除',{exact:false}).tap();
    assert.equal(await risk.getByRole('textbox').inputValue(),'');
    assert.ok(await clear.isDisabled());
    await risk.getByText('已核對範圍',{exact:false}).tap();
    await risk.getByRole('textbox').fill('清除牌組及對照表');
    await fit(p);await shot(p,'clear-360');
    cancel=true; await clear.tap();assert.equal(posts().length,0);
    cancel=false;await clear.tap();
    await p.waitForFunction(()=>vm.sourceNotice.text.includes('已清除匯入牌組'));
    assert.equal(posts()[0].body.clear_id_mapping,true);
    assert.equal(await p.evaluate(()=>vm.clearIdMapping),false);
    await p.setViewportSize({width:390,height:844});
    await button(p,'Limitless').tap();
    await layer.getByText(/預計重試/).waitFor();
    await fit(p);await shot(p,'limitless-390');
    await summary(p,'補漏紀錄').tap();
    assert.match(await layer.innerText(),/全球 下頁：12/);
    await button(p,'手動工具').tap();
    await summary(p,'批量更新').tap();
    await layer.getByLabel('過期時數',{exact:false}).fill('0');
    await layer.getByLabel('賽事上限',{exact:true}).fill('10');
    await layer.getByLabel('每場牌組上限',{exact:true}).fill('4');
    await layer.getByText('包括 MaxRarity 牌表',{exact:true}).filter({visible:true}).tap();
    await fit(p);await shot(p,'tools-390');
    for (const width of [280,520,768]) {
        await p.setViewportSize({width,height:740});await fit(p);
    }
    await p.setViewportSize({width:390,height:844});
    busy=true;await button(p,'開始批量更新').tap();
    await layer.getByText(/未獲寫入鎖/).waitFor();
    assert.deepEqual(posts().at(-1).body,{regions:['global','jp'],include_bling:true,stale_hours:0,max_tournaments:10,max_decks:4});
    assert.equal(await p.evaluate(()=>vm.limitlessUpdateState.running),false);
    await fit(p);await shot(p,'lock-390');
    await summary(p,'指定賽事').tap();
    await layer.getByLabel('牌組 ID').fill('jp-70083');
    await p.setViewportSize({width:390,height:390});
    await fit(p);
    await button(p,'更新牌組').tap();
    await p.waitForFunction(()=>vm.limitlessManualState.status==='succeeded');
    assert.deepEqual(posts().at(-1).body,{async:true,include_bling:true});
    await p.setViewportSize({width:390,height:844});
    await summary(p,'重新對卡').tap();
    await layer.getByText('英文 EN').tap();
    await layer.getByText(/待對卡 18/).waitFor();
    await summary(p,'產生 Meta').tap();await button(p,'產生簡報').tap();
    await layer.getByText(/合成組合/).waitFor();
    await summary(p,'危險操作').tap();
    await risk.getByText('已核對範圍',{exact:false}).tap();
    await risk.getByRole('textbox').fill('重設 Meta');
    await button(p,'重設 Meta').tap();
    await layer.getByText(/簡報快照：未確認/).waitFor();
    assert.ok(posts().every(c=>c.key));
    assert.equal(prompts.length,6);
    await p.setViewportSize({width:320,height:640});
    await p.evaluate(()=>{document.documentElement.dataset.palette='amber';vm.refreshSource();});
    await fit(p);
    allow=true;await button(p,'奶爸').tap();
    await p.waitForFunction(()=>vm.sourcePaged);
    await button(p,'手動工具').tap();await summary(p,'完整掃描列表').tap();
    unavailable=true;await button(p,'開始完整掃描').tap();
    await p.waitForFunction(()=>!!vm.updateOverview.error);
    assert.ok(!posts().some(c=>c.path.endsWith('/full')));
    await button(p,'同步狀態').tap();
    await layer.getByText(/只供參考/).waitFor();
    unavailable=false;await button(p,'重試讀取').tap();
    await p.waitForFunction(()=>!vm.updateOverview.error && vm.sourcePaged);
    forbidden=true;await button(p,'重新整理').tap();
    await layer.getByText(/沒有管理權限/).waitFor();
    assert.deepEqual(await p.evaluate(()=>[vm.updateOverview.snapshot,vm.dbStats,vm.formatBriefRun,vm.limitlessManualDeck]),[null,null,null,'']);
    await p.keyboard.press('Escape');await layer.waitFor({state:'detached'});
    const callCount=calls.length;
    await p.evaluate(()=>{vm.user.is_admin=false;vm.openDeckAdmin();vm.openLimitlessAdmin();});
    assert.equal(await layer.count(),0);assert.equal(calls.length,callCount);
    assert.deepEqual(errors,[]);
});
