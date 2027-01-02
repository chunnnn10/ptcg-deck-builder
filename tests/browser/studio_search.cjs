'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules STUDIO_SEARCH_OUT=... flock -w 600 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_search.cjs
// Actual Vue editor; no live app, image library, user accounts or upstream HTTP.
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');
const html = file => fs.readFileSync('frontend/html/' + file, 'utf8');
const index = html('index.html').replace(/{% include '([^']+)' %}/g, (_,file) => html(file));
const origin = 'https://studio-search.test';
let browser;
before(async () => {
    browser = await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome', headless:true,
        args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking']});
});
after(async () => browser?.close());

// Fictional test art, generated entirely offline.
function art(i) {
    const sky = ['#1495be','#6069c5','#188e93','#3763a4','#6850ab','#277ab8'][i%6];
    const light = ['#bdefff','#d1d6ff','#b3f6e8','#badcfe','#e6c6ff','#91e6f4'][i%6];
    const x = i%2 ? 80 : 234;
    return `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="448" viewBox="0 0 320 448">
    <rect width="320" height="448" rx="17" fill="#d8e6ee"/><rect x="8" y="8" width="304" height="432" rx="12" fill="${light}"/>
    <rect x="16" y="50" width="288" height="206" rx="6" fill="${sky}"/><circle cx="${x}" cy="112" r="44" fill="#fff7c6"/>
    <path d="M16 220 Q92 148 157 199 T304 192V256H16Z" fill="#11375b"/>
    <path d="M51 165 Q93 94 166 144 L233 164 L260 126 L253 173 L275 188 L228 185 Q90 266 51 165" fill="#a5edff" stroke="#0d426a" stroke-width="4"/>
    <path d="M56 172 Q120 198 220 181 Q103 247 56 172" fill="#fff"/><circle cx="103" cy="159" r="6" fill="#1d2b56"/>
    <path d="M139 171 L188 214 L172 176Z" fill="#3189b6"/><path d="M133 120 Q113 84 89 99 M141 116 Q146 74 163 90" stroke="white" stroke-width="6" fill="none"/>
    <g font-family="sans-serif" font-weight="bold" fill="#152b49"><text x="19" y="36" font-size="22">潮汐鯨 ${i+1}</text><text x="214" y="36" font-size="18">HP ${120+i}</text>
    <text x="28" y="301" font-size="20">破浪</text><text x="253" y="301" font-size="20">70</text><path d="M25 321H295 M25 341H213 M25 361H252 M25 398H295" stroke="${sky}" stroke-width="4"/>
    <text x="25" y="423" font-size="13">OCEAN · ${i+1} / 180</text></g></svg>`;
}
async function shot(p, name) {
    if (!process.env.STUDIO_SEARCH_OUT) return;
    await p.evaluate(() => document.fonts.ready);
    await p.screenshot({path:path.join(process.env.STUDIO_SEARCH_OUT, name + '.png'), animations:'disabled'});
}
const button = (p,name) => p.getByRole('button',{name,exact:true});
const results = p => p.locator('#card-results');
const query = p => p.locator('#card-search');
const tiles = p => p.locator('.result-tile');
const print = p => p.locator('.print-dialog');
const version = (p,id) => print(p).locator('.variants button').filter({hasText:id});
async function mount(t, width = 1440) {
    const mobile = width < 768;
    const p = await browser.newPage({serviceWorkers:'block', isMobile:mobile, hasTouch:mobile, viewport:{width,height:width===360 ? 720 : width===390 ? 844 : 900}});
    p.setDefaultTimeout(12000);
    const errors = [];
    p.on('pageerror', e => errors.push(e.message));
    p.on('console', e => { if (e.type()==='error' && !e.text().includes('Failed to load resource')) errors.push(e.text()); });
    t.after(async () => {
        if (!t.passed || errors.length) {
            t.diagnostic(await p.evaluate(() => JSON.stringify({calls:window.log, body:document.body.innerText.slice(0,500)})));
        }
        await p.close();
        assert.deepEqual(errors,[]);
    });
    await p.route('**/*', route => {
        const req = route.request(), url = new URL(req.url()), file = url.pathname;
        if (url.origin === origin) {
            if (file === '/') return route.fulfill({body:index,contentType:'text/html; charset=utf-8'});
            if (file.startsWith('/static/')) return route.fulfill({path:'frontend/' + file.slice(8)});
            if (file === '/favicon.ico') return route.fulfill({status:204});
            if (file === '/api/auth/user') return route.fulfill({json:{is_authenticated:false}});
            const face = file.match(/^\/face\/(\d+)\.svg$/);
            if (face) return route.fulfill({body:art(+face[1]),contentType:'image/svg+xml'});
            if (file === '/broken.svg') return route.fulfill({status:404});
        }
        errors.push(req.method()+' '+req.url());
        return route.abort();
    });
    await p.addInitScript(() => {
        const network = window.fetch.bind(window);
        const cards = Array.from({length:50}, (_,i) => ({card_id:`W${i+10}`, name:'潮汐鯨', japanese_name:'シオクジラ',
            card_type:'Pokémon', sub_type:'Stage 1', hp:120+i, element_type:'Water', regulation_mark:i%2?'I':'H',
            image_url:`/face/${i}.svg`, language:'tw', set_code:i<25?'OC1':'OC2',set_number:String(i+1).padStart(3,'0')}));
        const jp = {...cards[3],card_id:'jp71',name:'シオクジラ',chinese_name:'潮汐鯨',language:'jp'};
        const energy = {card_id:'E', name:'基本水能量', card_type:'Energy', sub_type:'Basic Energy'};
        const skills = [{type:'ability',name:'引潮',effect:'每回合可以從牌庫抽一張卡。'},
            {name:'破浪',damage:'70',cost:['Water','Colorless'],effect:'選擇對手的一隻寶可夢，將它移到備戰區。'}];
        Object.assign(window, {cards,jp,energy,log:[],nextFailure:{},gates:{},
            pauseRequest:key => { gates[key]={}; }, releaseRequest:key => { const g=gates[key]; delete gates[key]; g.finish(); },
            snapshot:() => v.deck.map(c => [c.printingId, c.uniqueId])});
        window.fetch = async (input, init={}) => {
            const url = new URL(input, location.href), file = url.pathname, params = url.searchParams;
            const body = typeof init.body === 'string' ? JSON.parse(init.body) : {};
            const id = body.ids?.[0], q = params.get('q');
            if (file === '/api/auth/user' && window.member) return Response.json({is_authenticated:true,user:window.member});
            if (file === '/api/workspace' && window.member) return Response.json({success:true,workspace:[]});
            if (file === '/api/deck/validate') return Response.json({success:true,validation:{structure_ok:true,violations:[],warnings:[],unverified_cards:[]},faces:{}});
            const key = file.endsWith('/search') ? `${file}:${q}` : id ? `${file}:${id}` : file;
            log.push([key, url.search]);
            // Deliberately ignore abort. A stale body must still never reach Vue.
            if (gates[key]) await new Promise(resolve => Object.assign(gates[key],{finish:resolve,signal:init.signal}));
            const failure = nextFailure[key];
            delete nextFailure[key];
            if (failure === 'wrong') return Response.json([cards[8]]);
            if (failure === 'malformed') return Response.json({cards});
            if (failure) return new Response('unavailable',{status:failure});
            if (file.endsWith('/search')) {
                if (q==='空') return Response.json([]);
                if (q==='長') return Response.json([{...cards[0],name:'長'.repeat(150),image_url:'/broken.svg',set_code:'X'.repeat(120)}]);
                if (q==='賽制') return Response.json([{...cards[0],source:'tcgdex'}]);
                if (file.includes('/jp/')) return Response.json([jp]);
                return Response.json(cards.filter(c => !params.get('type') || params.get('type')===c.card_type));
            }
            if (file.endsWith('/cards/batch')) {
                const card = [...cards,jp,energy].find(c => c.card_id===id);
                const data = {...card,skills};
                if (window.long) Object.assign(data,{name:'Ocean'.repeat(50),image_url:'/broken.svg',description:'試'.repeat(520)});
                return Response.json([data]);
            }
            if (file.startsWith('/api/card/variants/')) return Response.json({variants:[...cards.slice(0,3),jp].map(c=>({...c,printingId:c.card_id,same_rules:true}))});
            if (file==='/api/regulation-settings') return Response.json({standard_marks:['H']});
            return network(input,init);
        };
    });
    await p.goto(origin);
    await p.waitForFunction(() => {
        window.v = document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return v?.authGeneration && v.activeDeckTab;
    });
    await button(p,'卡牌庫').click();
    return p;
}
async function search(p,text) {
    await query(p).fill(text);
    await query(p).press('Enter');
    await p.waitForFunction(() => !v.loading && v.searched);
}
async function fits(p) {
    assert.deepEqual(await p.evaluate(() => [...document.querySelectorAll('body,.library,.library-tools,.results,.print-dialog,.print-details,.print-actions,.variants')]
        .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth+1).map(el=>[el.className,el.clientWidth,el.scrollWidth])), []);
}
const gate = (p,key) => p.waitForFunction(k => !!gates[k]?.finish, key);

test('IME 選字打斷舊防抖；繁中、日文、慢網、失敗、清空及帳戶邊界', async t => {
    const p = await mount(t);
    await p.keyboard.press('/');
    assert.ok(await query(p).evaluate(e => document.activeElement===e));
    await query(p).evaluate(e => {
        e.value='シ'; e.dispatchEvent(new InputEvent('input',{bubbles:true}));
        e.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));
        e.value='ｼｵ'; e.dispatchEvent(new InputEvent('input',{bubbles:true,isComposing:true}));
        e.form.requestSubmit();
    });
    await p.waitForTimeout(430);
    assert.deepEqual(await p.evaluate(() => log.filter(([k])=>k.includes('/search'))), []);
    await query(p).evaluate(e => {
        e.value='ｼｵｸｼﾞﾗ'; e.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}));
        e.dispatchEvent(new InputEvent('input',{bubbles:true}));
    });
    await tiles(p).first().waitFor();
    assert.deepEqual(await p.evaluate(() => log.filter(([k])=>k.includes('/search')).map(c=>c[0])), ['/api/search:シオクジラ']);
    await p.evaluate(() => pauseRequest('/api/search:慢'));
    await query(p).fill('慢');
    await gate(p,'/api/search:慢');
    await results(p).getByText(/連線較慢/).waitFor();
    await button(p,'日文').click();
    await tiles(p).first().waitFor();
    assert.equal(await p.evaluate(() => {const a=gates['/api/search:慢'].signal.aborted; releaseRequest('/api/search:慢'); return a;}), true);
    await p.waitForFunction(() => !v.loading);
    assert.equal(await tiles(p).count(),1);
    assert.match(await tiles(p).first().innerText(),/シオクジラ/);
    await search(p,'空');
    await button(p,'修改關鍵字').click();
    assert.ok(await query(p).evaluate(e=>e===document.activeElement));
    await p.evaluate(() => nextFailure['/api/jp/search:失敗']=503);
    await search(p,'失敗');
    await results(p).getByText(/HTTP 503/).waitFor();
    await button(p,'重試').click();
    await tiles(p).first().waitFor();
    await p.evaluate(() => nextFailure['/api/jp/search:權限']=403);
    await search(p,'權限');
    await results(p).getByText(/查閱權限/).waitFor();
    await button(p,'清除關鍵字').click();
    assert.ok(await query(p).evaluate(e=>e===document.activeElement));
    await button(p,'繁中').click();
    await p.evaluate(() => { pauseRequest('/api/regulation-settings'); v.searchFilters.regulation='standard'; v.searchQuery='賽制'; window.waiting=v.searchCards(); });
    await gate(p,'/api/regulation-settings');
    await p.evaluate(async () => {
        window.member = {id:'second',username:'另一帳戶',is_admin:false};
        await v.checkAuth();
        releaseRequest('/api/regulation-settings');
        await waiting;
    });
    assert.equal(await p.evaluate(()=>v.user.id), 'second');
    assert.deepEqual(await p.evaluate(() => [v.searchResults.length,v.searchQuery,v.loading,v.showFilters,v.canGoBack]), [0,'',false,false,false]);
});

test('收展、選擇、排序、清除；詳情、同名及分頁返回原捲動；280–520 側欄', async t => {
    const p = await mount(t);
    await p.evaluate(() => { v.addCopies(cards[0], 2); v.addCopies(cards[1],1); });
    await search(p,'潮汐');
    const toggle = p.locator('#card-filter-toggle');
    await toggle.click();
    await p.getByLabel('屬性',{exact:true}).selectOption('Water');
    await p.waitForFunction(() => !v.loading && v.resultSets.length === 2);
    await p.getByLabel('結果內的擴充包').selectOption('OC1');
    await p.getByLabel('結果內的賽制標記').selectOption('I');
    await p.getByLabel('結果排序').selectOption('hp');
    assert.equal(await tiles(p).count(),12);
    assert.equal(await p.evaluate(() => v.filteredCards[0].hp),143);
    await toggle.click();
    assert.equal(await toggle.getAttribute('aria-expanded'),'false');
    await button(p,'移除篩選：標記 I').click();
    assert.equal(await tiles(p).count(),25);
    for (const width of [280,520,344]) {
        await p.evaluate(n => {v.sidePanelWidth=n;},width);
        await fits(p);
    }
    await shot(p,'library-1440');
    await button(p,'清除篩選').click();
    await p.waitForFunction(() => !v.loading && v.filteredCards.length===50);
    assert.equal(await query(p).inputValue(),'潮汐');
    assert.equal(await tiles(p).count(),48);
    await button(p,'載入更多卡牌').click();
    await results(p).evaluate(el=>el.scrollTop=1175);
    const card = tiles(p).nth(16).locator('.art-frame');
    await card.focus();
    const top = await results(p).evaluate(el => el.scrollTop);
    assert.ok(top>700);
    await card.press('Enter');
    await print(p).getByText('破浪',{exact:true}).waitFor();
    await p.keyboard.press('Escape');
    await print(p).waitFor({state:'detached'});
    assert.ok(await card.evaluate(el=>document.activeElement===el));
    assert.equal(await results(p).evaluate(el => el.scrollTop),top);
    await card.press('Enter');
    await button(print(p),'搜同名卡').click();
    await button(p,'返回上次搜尋').click();
    assert.equal(await results(p).evaluate(el=>el.scrollTop), top);
    assert.equal(await tiles(p).count(),50);
    await p.evaluate(() => { window.a=v.activeDeckTab.id; window.b=v.openImportedDeckTab({title:'另頁'}).id; });
    assert.equal(await query(p).inputValue(),'');
    await p.evaluate(() => { pauseRequest('/api/search:遲'); v.searchQuery='遲'; window.waiting=v.searchCards(); });
    await gate(p, '/api/search:遲');
    await p.evaluate(async () => {v.activateDeckTab(a); releaseRequest('/api/search:遲'); await waiting;});
    assert.equal(await results(p).evaluate(el=>el.scrollTop),top);
    assert.equal(await query(p).inputValue(),'潮汐');
    await p.evaluate(() => v.activateDeckTab(b));
    assert.equal(await tiles(p).count(),0);
    await results(p).getByText(/搜尋已中斷/).waitFor();
});

test('印刷重試、錯號拒絕、快速切換、唯讀及舊目標防護；60 張換圖保序、一次復原', async t => {
    const p = await mount(t);
    const before = await p.evaluate(() => {
        v.addCopies(cards[0],4); v.addCopies(energy,56);
        nextFailure['/api/cards/batch:W10']='wrong'; nextFailure['/api/card/variants/W10']=503;
        return snapshot();
    });
    await p.locator('.deck-tile').nth(2).click();
    await button(print(p),'重試').click();
    await button(print(p),'重試查找印刷').click();
    await version(p,'W11').waitFor();
    await p.evaluate(() => { nextFailure['/api/cards/batch:W11']='wrong'; });
    await version(p,'W11').click();
    await print(p).getByText(/未能切換印刷/).waitFor();
    assert.equal(await p.evaluate(()=>v.previewId),'W10');
    await button(print(p),'重試').click();
    await p.waitForFunction(()=>v.previewId==='W11');
    await p.evaluate(() => pauseRequest('/api/jp/cards/batch:jp71'));
    await version(p,'jp71').click();
    await gate(p,'/api/jp/cards/batch:jp71');
    const replace = button(print(p),'原位更換印刷');
    assert.ok(await replace.isDisabled());
    await version(p,'W12').click();
    await p.waitForFunction(()=>v.previewId==='W12');
    await p.evaluate(()=>releaseRequest('/api/jp/cards/batch:jp71'));
    assert.deepEqual(await p.evaluate(()=>snapshot()),before);
    await shot(p,'printing-1440');
    await replace.click();
    const expected = structuredClone(before);
    expected[2][0]='W12';
    assert.deepEqual(await p.evaluate(()=>snapshot()),expected);
    await p.keyboard.press('Control+z');
    assert.deepEqual(await p.evaluate(()=>snapshot()),before);
    await p.evaluate(async () => { await v.openModal(v.deck[0],'deck'); await v.switchCardVariant('W11'); v.activeDeckTab.readOnly=true; });
    assert.ok(await replace.isDisabled());
    assert.equal(await p.evaluate(()=>v.applyCardPreview('replace')),false);
    await p.evaluate(()=>{v.activeDeckTab.readOnly=false;v.activeDeckTab.baseRevision++;});
    assert.ok(await replace.isDisabled());
    assert.equal(await p.evaluate(()=>v.applyCardPreview('replace')),false);
    assert.deepEqual(await p.evaluate(()=>snapshot()),before);
});

for (const width of [360,390]) test(`${width} 觸控：加減、日版預覽、長字缺圖及鍵盤高度`, async t => {
    const p = await mount(t,width);
    await button(p,'寶可夢').tap();
    const first = tiles(p).first();
    await button(first,'加入一張 潮汐鯨').tap();
    assert.equal(await p.evaluate(()=>v.deck.length),1);
    await button(first,'移除一張 潮汐鯨').tap();
    assert.equal(await p.evaluate(()=>v.deck.length),0);
    await p.locator('#card-filter-toggle').tap();
    await fits(p);
    await shot(p,`library-${width}`);
    await first.locator('.art-frame').tap();
    await version(p,'jp71').tap();
    await p.waitForFunction(()=>v.previewId==='jp71');
    await fits(p);
    await shot(p,`printing-${width}`);
    await button(print(p),'加入牌組').tap();
    assert.equal(await p.evaluate(()=>v.deck[0].printingId),'jp71');
    await button(p,'清除篩選').tap();
    await p.setViewportSize({width,height:420});
    await query(p).tap();
    await search(p,'長');
    await fits(p);
    await p.evaluate(()=>window.long=true);
    await tiles(p).first().locator('.art-frame').tap();
    await button(print(p),'重試載入卡圖').waitFor();
    await fits(p);
    await button(print(p),'關閉').tap();
    await print(p).waitFor({state:'detached'});
});
