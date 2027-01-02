'use strict';
// Offline actual Vue tree + app.js focus handling. STUDIO_CONTENT_OUT is optional.
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright-core');
const html = file => fs.readFileSync('frontend/html/' + file, 'utf8');
const index = html('index.html').replace(/{% include '([^']+)' %}/g, (_,file) => html(file));
const origin = 'https://content.test';
const out = process.env.STUDIO_CONTENT_OUT;
let browser;
before(async () => {
    if (out) fs.mkdirSync(out,{recursive:true});
    browser = await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome', headless:true,
        args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking']});
});
after(async () => browser?.close());
async function editor(t, width) {
    const mobile = width < 600;
    const page = await browser.newPage({viewport:{width,height:mobile?800:900},isMobile:mobile,hasTouch:mobile,serviceWorkers:'block'});
    page.setDefaultTimeout(12000);
    page.setDefaultNavigationTimeout(45000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    t.after(async () => {
        errors.push(...await page.evaluate(() => window.unexpected || []));
        await page.close();
        assert.deepEqual(errors,[]);
    });
    await page.route('**/*', r => {
        const u = new URL(r.request().url());
        if (u.origin === origin) {
            if (u.pathname === '/') return r.fulfill({body:index,contentType:'text/html; charset=utf-8'});
            if (u.pathname.startsWith('/static/')) return r.fulfill({path:'frontend/' + u.pathname.slice(8)});
            if (u.pathname === '/favicon.ico') return r.fulfill({status:204});
            const img = u.pathname.match(/^\/images\/(\d).png$/);
            if (img) return r.fulfill({body:`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 140"><rect width="100" height="140" fill="hsl(${154+img[1]*35},70%,73%)"/><path d="M6 14H94V76H6Z" fill="#16344a"/><circle cx="52" cy="45" r="23" fill="hsl(${154+img[1]*35},65%,64%)"/><path d="M8 110H80M8 93H94M8 124H90" stroke="#16344a" stroke-width="5"/></svg>`,contentType:'image/svg+xml'});
        }
        errors.push(r.request().url());
        return r.abort();
    });
    await page.addInitScript(() => {
        window.unexpected = []; window.calls = []; window.answers = []; window.notices = [];
        window.alert = text => notices.push(text);
        window.confirm = text => { notices.push(text); return answers.shift() ?? false; };
        window.userFixture = {id:'local',username:'本機測試',is_admin:true,is_verified:true};
        const row = {name:'星海觀測站',id:'SEA678',count:60,is_public:true,created_at:'2026-12-20T01:20:00Z',release_id:'r',
            preview_images:['/images/1.png','/images/2.png','/images/3.png','/images/4.png'],user_id:'not-for-display',raw_content:'secret-raw'};
        const pub = ['星海觀測站','雪原漫遊 · 冬季賽','北極光航線','月灣港的清晨','暮光山城','森之信使'].map((name,i) => ({...row,name,id:`SEA67${i}`,
            release_id:i===1?null:'r',preview_images:row.preview_images.slice(i%3).concat(row.preview_images.slice(0,i%3))}));
        const hidden = {...row,name:'非公開測試',id:'HIDE23',is_public:false};
        const source = {name:'極光帆船',set_code:'EX',set_number:'004',card_id:'123',source:'official',card_type:'Pokémon',image_url:'/images/2.png'};
        window.fetch = async (request,options={}) => {
            const url = new URL(request.url || request,location.href), p = url.pathname, q = url.searchParams.get('q');
            const body = options.body instanceof FormData ? Object.fromEntries([...options.body].map(([k,v])=>[k,v instanceof File?v.name:v])) : null;
            const ok = data => Response.json({success:true,...data});
            if (p === '/api/auth/user') return ok({is_authenticated:true,user:userFixture});
            if (p === '/api/workspace') return ok({workspace:[]});
            if (p === '/api/regulation-settings') return ok({standard_marks:['H','I']});
            if (p === '/api/deck/validate') return ok({validation:{structure_ok:true,total_cards:0}});
            calls.push({path:p,query:q,all:url.searchParams.get('all'),method:options.method||'GET',cache:options.cache,body});
            if (p === '/api/admin/decks') {
                if (window.fail) return new Response('not JSON',{status:fail});
                if (q === 'slow') await new Promise(resolve => { window.release = resolve; }); // even after abort
                if (q === 'bad') return ok({decks:[hidden,{...row,is_public:1},{...row,is_draft:true},{...row,revoked_at:'2026'},
                    {...row,id:'clean',preview_images:['//elsewhere.invalid/image.png','/api/admin/users']}]});
                if (q === 'none') return ok({decks:[]});
                if (q === 'long') return ok({decks:[{...row,name:'A'.repeat(230),id:'a'.repeat(90)}]});
                if (q === 'limit') return ok({decks:Array.from({length:100},(_,i)=>({...row,id:'D'+i,preview_images:[]}))});
                if (url.searchParams.get('all') === 'true') return ok({decks:[hidden,...pub]});
                return ok({decks:q?[row]:pub});
            }
            if (p === '/api/search') return Response.json([source,{...source,card_id:'125',source:'variant'},
                {...source,card_id:'129',replaced_by:'456'},{...source,card_id:'jp12'}]);
            if (p === '/api/admin/provisional/extract') return ok({parsed:{name:'極光帆船',card_type:'Pokémon',hp:80,sub_type:'Basic',element_type:'Water',
                set_code:'EX',set_number:'004',skills:[{name:'潮汐',damage:'30',cost:['Water']}]}});
            if (p === '/api/card/add') {
                if (window.fail) return Response.json({error:'ID 已存在'},{status:fail});
                return ok({card_id:body.card_id});
            }
            unexpected.push(p); throw Error(p);
        };
    });
    await page.goto(origin);
    await page.waitForFunction(() => {
        window.vm = document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return vm?.authGeneration && vm.activeDeckTab;
    });
    await page.evaluate(() => document.fonts.ready.then(()=>true));
    return page;
}
const btn = (p,name) => p.locator('.sc-layer').getByRole('button',{name,exact:true});
async function check(p,name) {
    const overflow = await p.locator('.sc-layer, .sc-layer > .modal-panel, .sc-body, .sc-fields').evaluateAll(nodes =>
        nodes.filter(n=>n.scrollWidth>n.clientWidth+1).map(n=>[n.className,n.scrollWidth,n.clientWidth]));
    assert.deepEqual(overflow,[],name);
    if (out && name) await p.screenshot({path:path.join(out,name+'.png'),animations:'disabled'});
}

test('公開預設、單一搜尋、非公開確認及重設、過期回應、降權、錯誤和手機', async t => {
    const p = await editor(t,1440);
    const query = p.locator('.sc-shares input');
    const search = async q => { await query.fill(q); await query.press('Enter'); await p.waitForFunction(()=>!vm.deckManagerLoading); };
    await p.evaluate(()=>vm.openDeckManager());
    assert.deepEqual(await p.evaluate(()=>calls.map(c=>[c.path,c.method,c.all,c.cache])),[['/api/admin/decks','GET',null,'no-store']]);
    await check(p,'shares-1440');
    await query.fill('  內容 & 1  ');
    assert.equal(await p.locator('.sc-results').count(),0);
    await query.press('Enter');
    await p.getByText('星海觀測站',{exact:true}).waitFor();
    assert.equal(await p.evaluate(()=>calls.at(-1).query),'內容 & 1');
    await btn(p,'包括非公開…').click();
    assert.equal(await p.evaluate(()=>calls.length),2);
    await p.keyboard.press('Escape');
    assert.equal(await p.locator('.sc-confirm').count(),0);
    assert.equal(await p.evaluate(()=>vm.showDeckManager),true);
    await btn(p,'包括非公開…').click();
    await btn(p,'確認查閱').click();
    await p.getByText('非公開測試',{exact:true}).waitFor();
    assert.deepEqual(await p.evaluate(()=>[calls.at(-1).all,calls.at(-1).query]),['true','內容 & 1']);
    await query.fill('slow'); await query.press('Enter');
    await p.waitForFunction(()=>!!window.release);
    await query.fill('bad'); await btn(p,'返回公開範圍').click();
    await p.evaluate(()=>release());
    await p.waitForFunction(()=>!vm.deckManagerLoading && vm.deckResult.query === 'bad');
    assert.deepEqual(await p.evaluate(()=>vm.adminDecks.map(d=>[d.id,d.preview_images,d.user_id??null,d.raw_content??null])),[['clean',[],null,null]]);
    await search('none'); assert.match(await p.locator('.sc-outcome').innerText(),/找不到/);
    await search('limit'); assert.match(await p.locator('.sc-outcome').innerText(),/100 筆上限/);
    await p.setViewportSize({width:280,height:520});
    await search('long'); await check(p);
    await p.setViewportSize({width:360,height:720}); await check(p);
    await btn(p,'清除搜尋').click(); await p.locator('.sc-results').waitFor(); await check(p,'shares-360');
    await btn(p,'包括非公開…').click(); await check(p,'scope-360');
    await btn(p,'確認查閱').click(); await p.keyboard.press('Escape');
    assert.deepEqual(await p.evaluate(()=>[vm.showDeckManager,vm.adminDecks,vm.deckManagerShowAll,vm.deckManagerSearch]),[false,[],false,'']);
    await p.evaluate(()=>{window.fail=502;return vm.openDeckManager();});
    assert.match(await p.locator('.sc-outcome').innerText(),/502/);
    await p.evaluate(()=>{window.fail=0;}); await btn(p,'重試').click();
    assert.equal(await p.evaluate(()=>calls.at(-1).all),null);
    await p.evaluate(()=>{window.fail=403;}); await btn(p,'包括非公開…').click(); await btn(p,'確認查閱').click();
    await p.locator('.sc-shares [role=alert]').filter({hasText:/權限不足/}).waitFor(); assert.equal(await p.evaluate(()=>vm.deckManagerShowAll),false);
    await p.evaluate(async()=>{window.fail=0;await vm.openDeckManager(); vm.openImportedDeckTab({title:'另一頁'});});
    assert.equal(await p.evaluate(()=>vm.showDeckManager),false);
    await p.evaluate(async()=>{await vm.openDeckManager();vm.user.is_admin=false;});
    assert.equal(await p.locator('.sc-shares').count(),0);
    assert.equal(await p.evaluate(async()=>{const n=calls.length;await vm.openDeckManager();return calls.length-n;}),0);
    await p.keyboard.press('Escape'); await p.evaluate(()=>vm.openAddCardModal());
    assert.equal(await p.locator('.sc-entry input').count(),0);
});

test('單一表單：檔案、AI、人工核對、兩模式草稿、未存離開、失敗同 ID 重試及換帳',async t=>{
    const p = await editor(t,390);
    const png = Buffer.from(await p.evaluate(()=>{
        const c=document.createElement('canvas');c.width=300;c.height=420;const g=c.getContext('2d');
        g.fillStyle='#abe6ef';g.fillRect(0,0,300,420);g.fillStyle='#16344a';g.fillRect(12,50,276,200);
        g.fillStyle='#63dec8';g.beginPath();g.moveTo(68,180);g.lineTo(150,65);g.lineTo(150,180);g.fill();
        g.fillStyle='#fff';g.fillRect(48,190,210,16);g.fillStyle='#16344a';g.font='bold 23px sans-serif';
        g.fillText('極光帆船',15,34);g.fillText('HP 80',207,35);g.fillText('潮汐                    30',23,310);g.fillRect(12,341,276,3);
        g.fillText('EX   004',20,398);return c.toDataURL().split(',')[1];
    }),'base64');
    const file = name=>p.locator('#sc-file').setInputFiles({name,mimeType:'image/png',buffer:png});
    const ready = ()=>p.waitForFunction(()=>vm.cardEntry.previewReady);
    await p.evaluate(()=>vm.openAddCardModal());
    await btn(p,'下一步').tap(); await btn(p,'核對資料').tap(); await btn(p,'修正資料').tap();
    assert.equal(await p.evaluate(()=>document.activeElement.id),'sc-file');
    await file('deck.png'); await ready();
    await p.locator('#sc-file').setInputFiles({name:'invalid.txt',mimeType:'text/plain',buffer:Buffer.from('no')});
    assert.equal(await p.evaluate(()=>vm.newCardData.imageFile.name),'deck.png');
    await p.getByText(/檔案未採用/).waitFor();
    await file('deck.png'); await ready(); await btn(p,'AI 讀圖填資料').tap();
    await p.waitForFunction(()=>vm.newCardData.name==='極光帆船');
    assert.equal(await p.evaluate(()=>calls.at(-1).body.approve),'0');
    await check(p,'new-390');
    await p.setViewportSize({width:390,height:400});
    await p.locator('#sc-name').focus(); await check(p);
    await p.setViewportSize({width:390,height:800});
    await p.locator('#sc-name').fill('極光帆船 · 修訂');
    await btn(p,'下一步').tap(); await p.locator('#sc-skill-0').fill('潮汐迴旋');
    await btn(p,'加入水能量').tap(); await check(p,'skills-390');
    await p.keyboard.press('Escape');
    assert.equal(await p.evaluate(()=>vm.showAddCardModal),true);
    assert.match(await p.evaluate(()=>notices.at(-1)),/尚未儲存/);
    await btn(p,'異圖／再版').tap(); await p.locator('#sc-source').fill('123'); await btn(p,'搜尋').tap();
    await p.locator('.sc-options button').first().waitFor();
    assert.equal(await p.locator('.sc-options button').count(),1);
    await p.locator('.sc-options button').tap(); assert.equal(await p.evaluate(()=>vm.newCardData.imageFile),null);
    await p.locator('#sc-id').fill('ALT-001'); await file('alt.png'); await ready();
    await btn(p,'核對資料').tap(); await check(p,'variant-390');
    await btn(p,'新卡／未發售卡').tap(); await ready();
    assert.deepEqual(await p.evaluate(()=>[vm.cardEntry.step,vm.newCardData.name,vm.newCardData.imageFile.name,vm.newCardData.id]),[2,'極光帆船 · 修訂','deck.png','']);
    await p.setViewportSize({width:360,height:700}); await btn(p,'核對資料').tap(); await check(p,'review-360');
    await p.setViewportSize({width:520,height:650}); await check(p);
    await p.setViewportSize({width:1440,height:900}); await check(p,'review-1440');
    await p.evaluate(()=>{window.fail=400;}); await btn(p,'存成未發售卡').tap();
    await p.getByText(/ID 已存在/).waitFor();
    const draft = await p.evaluate(()=>calls.at(-1).body);
    assert.match(draft.card_id,/^prov_/); assert.equal(draft.image,'deck.png');
    assert.deepEqual(JSON.parse(draft.skills_data)[0].cost,['Water','Water']);
    await btn(p,'異圖／再版').tap(); await ready(); await btn(p,'新增異圖').tap();
    await p.getByText(/ID 已存在/).waitFor();
    assert.deepEqual(await p.evaluate(()=>calls.at(-1).body),{card_id:'ALT-001',mode:'variant',source_card_id:'123',image:'alt.png'});
    await btn(p,'新卡／未發售卡').tap(); await ready(); await p.evaluate(()=>{window.fail=0;});
    await btn(p,'存成未發售卡').tap(); await p.locator('.sc-entry').waitFor({state:'detached'});
    assert.deepEqual(await p.evaluate(()=>calls.at(-1).body),draft);
    await p.evaluate(()=>vm.openAddCardModal()); await file('again.png'); await ready();
    await p.evaluate(()=>{answers.push(true);}); await btn(p,'取消').tap();
    assert.equal(await p.evaluate(()=>vm.newCardData.imageFile),null);
    await p.evaluate(()=>vm.openAddCardModal()); await p.locator('#sc-name').fill('不應保留');
    await p.evaluate(()=>{userFixture.id='other';return vm.checkAuth();});
    assert.deepEqual(await p.evaluate(()=>[vm.showAddCardModal,vm.newCardData.name,vm.cardEntry.step]),[false,'',1]);
});
