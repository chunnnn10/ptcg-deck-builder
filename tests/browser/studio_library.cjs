'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules flock -w 600 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_library.cjs
// Optional: STUDIO_LIBRARY_SHOTS=<directory> STUDIO_LIBRARY_ART=<local fictional sample.cjs>
const {test,before,after} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright-core');
const html = name => fs.readFileSync('frontend/html/'+name,'utf8');
const index = html('index.html').replace(/{% include '([^']+)' %}/g, (_,file) => html(file));
const origin = 'https://library.test';
const art = process.env.STUDIO_LIBRARY_ART && require(path.resolve(process.env.STUDIO_LIBRARY_ART));
const draw = i => art ? art.illustration(i) : `<svg xmlns="http://www.w3.org/2000/svg" width="300" height="420"><rect width="300" height="420" fill="hsl(${i*40},66%,43%)"/><text x="150" y="220" font-size="48" fill="white">${i}</text></svg>`;
const names = ['冰晶龍 ex · 潮汐引擎','雷電快攻','雪原幼龍與寒霧鳥','月下森林','星光引擎','港灣守衛','極地探險','晨曦之翼','銀河列車','迷霧燈塔'];
const cards = ['冰晶龍 ex','冰晶龍','雪原幼龍','潮汐鯨','寒霧鳥','光輝月兔','青嵐博士','巡海員'].map((name,i) => ({
    name,card_id:`T${i}`, printingId:`T${i}`, image_url:`/face/${i}.svg`,card_type:'Pokémon'
}));
const date = i => '2026-12-'+(28-(i%18));
const make = (n,fn) => Array.from({length:n},(_,i)=>fn(i));
const publicRows = make(20,i=>({name:names[i%10],id:`HK${1000+i}`,release_id:`r${i}`,count:60,
    created_at:date(i)+'T08:30:00Z',preview_images:make(4,j=>`/face/${(i*3+j)%18}.svg`)}));
const doc = {schemaVersion:2,lines:[{printingId:'T0',qty:2},{printingId:'T1',qty:55},{printingId:'T0',qty:2}],unresolved:[{name:'未收錄',qty:1}]};
const publicData = id => ({success:true,name:'發佈版',is_public:true,id,document:doc,deck:cards,card_count:60,release_id:'r'+(+id.slice(2)-1000)});
// 目前 routes.py 的合併結果不含 source、card_count，tags 及 matched_card_count 均不是總張數。
const shopRows = page => make(20,i=>({code:`DK_${page}_${i}`,title:names[i%10]+' · '+['城市聯賽','區域錦標賽','春季大會'][i%3],
    date:date(i),image:`/cover/${i%6}.svg`,matched_card_count:36, tags:[cards[i%6].name+':4','光輝月兔:1']}));
const shopData = {success:true,name:'奶爸牌表',deck:[cards[0],cards[1],cards[0],cards[2],cards[3],cards[4],cards[5],cards[6],cards[7]],
    missing_cards:[{variant_id:382,name_tw:'雲間飛船',count:2},{variant_id:97,count:1}],fallback_count:1};
const shots = process.env.STUDIO_LIBRARY_SHOTS;
async function shot(p,name) {
    if (!shots) return;
    fs.mkdirSync(shots,{recursive:true});
    await p.evaluate(async () => {
        await document.fonts.ready;
        await Promise.all([...document.images].filter(el=>el.getBoundingClientRect().top<innerHeight).map(el=>el.decode().catch(()=>{})));
    });
    await p.screenshot({path:path.join(shots,name+'.png'),animations:'disabled'});
}
let browser;
before(async () => {
    browser = await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome',headless:true,
        args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking']});
});
after(async () => browser?.close());
const btn = (p,name) => p.getByRole('button',{name,exact:true});
const list = p => p.locator('.sl-library .sl-panel:not(.sl-detail) .sl-scroll');
const row = (p,id) => p.locator(`[data-library-id="${id}"]`);
const top = node => node.evaluate(el=>el.getBoundingClientRect().top);
async function fits(p) {
    const overflow = await p.locator('.sl-panel,.sl-scroll,.sl-row,.sl-body,.sl-controls,.sl-bottom,.sl-return').evaluateAll(els=>els
        .filter(el=>el.scrollWidth>el.clientWidth+1 || el.getBoundingClientRect().right>innerWidth+1)
        .map(el=>[el.className,el.scrollWidth,el.clientWidth]));
    assert.deepEqual(overflow,[]);
}
async function mount(t,width=1440) {
    const mobile = width < 600;
    const p = await browser.newPage({viewport:{width,height:mobile?780:900},isMobile:mobile,hasTouch:mobile,serviceWorkers:'block'});
    const errors = [], calls = [];
    const api = {
        public: () => publicRows, onePublic: id => publicData(id), oneShop: () => shopData,
        shop: (q,page) => ({success:true,decks:shopRows(page),page,pages:3,total:60})
    };
    p.on('pageerror', e => errors.push(e.message));
    p.setDefaultTimeout(18000);
    t.after(async()=>{await p.close();assert.deepEqual(errors,[]);});
    await p.route('**/*', async route => {
        const req=route.request(), url=new URL(req.url()), file=url.pathname, params=url.searchParams;
        const reply = answer => answer?.status ? route.fulfill(answer) : route.fulfill({json:answer});
        if (url.origin===origin) {
            if (file==='/') return route.fulfill({body:index,contentType:'text/html; charset=utf-8'});
            if (file.startsWith('/static/')) return route.fulfill({path:'frontend/'+file.slice(8)});
            if (file==='/favicon.ico') return route.fulfill({status:204});
            if (file==='/api/auth/user') return reply({is_authenticated:false});
            const face = file.match(/^\/face\/(\d+)\.svg$/);
            if (face) return route.fulfill({body:draw(+face[1]),contentType:'image/svg+xml'});
            const cover = file.match(/^\/cover\/(\d+)\.svg$/);
            if (cover) {
                const body = `<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630">${make(24,i=>
                    `<image x="${i%8*150}" y="${Math.floor(i/8)*210}" width="150" height="210" href="data:image/svg+xml;base64,${Buffer.from(draw((i+(+cover[1]))%18)).toString('base64')}"/>`).join('')}</svg>`;
                return route.fulfill({body,contentType:'image/svg+xml'});
            }
            calls.push(url.pathname+url.search);
            if (file==='/api/deck/validate') {
                const {content,include_faces} = req.postDataJSON();
                const total = (include_faces?content:[...content.lines,...content.unresolved]).reduce((n,r)=>n+r.qty,0);
                return reply({success:true, validation:{ok:total===60,structure_ok:true,total_cards:total},
                    ...(include_faces && {faces:Object.fromEntries(cards.map(c=>[c.printingId,c]))})});
            }
            if (file==='/api/decks/public') return reply(api.public(params.get('q')));
            if (file==='/api/decks/japanese/list') return reply(api.shop(params.get('q'),+params.get('page'),params.get('sort'),params.get('source')||''));
            if (file.startsWith('/api/decks/japanese/')) return reply(api.oneShop(file.split('/').at(-1)));
            if (file.startsWith('/api/deck/')) return reply(api.onePublic(file.split('/').at(-1)));
        }
        errors.push(req.method()+' '+req.url());
        return route.abort();
    });
    await p.goto(origin);
    await p.waitForFunction(()=>{
        window.v=document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return v?.authGeneration && v.activeDeckTab;
    });
    // Deliver an obsolete reply even if the controller did abort it.
    await p.evaluate(()=>{
        const request = window.fetch;
        window.hold = (url,answer) => {
            window.fetch = async (path,opts)=>{
                if (path!==url) return request(path,opts);
                window.fetch=request;
                window.pendingSignal=opts.signal;
                return new Promise(resolve=>{window.deliver=()=>resolve(Response.json(answer));});
            };
        };
    });
    const open = async (shop=false) => {
        const name=shop?'奶爸賽事':'公開牌組';
        if (mobile) {await btn(p,'更多工具').tap();await btn(p,name).tap();}
        else await btn(p,name).click();
        await p.locator('.sl-panel').first().waitFor();
    };
    return {p,api,open,calls};
}

test('公開牌組：單次讀取、本地分頁、精確印刷合併，取消與確認後再開都保留來源位置',async t=>{
    const {p,open,calls,api}=await mount(t);
    await open();
    await row(p,'HK1000').waitFor();
    assert.equal(await p.locator('.sl-row').count(),10);
    await fits(p); await shot(p,'public-1440');
    const input=p.getByRole('searchbox');
    await input.fill(' 海 & 月 ');
    await input.dispatchEvent('keydown',{key:'Enter',isComposing:true});
    assert.equal(calls.length,1);
    await input.press('Enter');
    await p.getByText('找到 20 副').waitFor();
    await btn(p,'下一頁').click();
    assert.deepEqual(calls,['/api/decks/public?q=','/api/decks/public?q='+encodeURIComponent('海 & 月')]);
    const li=row(p,'HK1014');
    await list(p).evaluate(el=>{el.scrollTop=256;window.listNode=el;});
    const y=await top(li);
    const box=await li.locator('.sl-art').boundingBox();
    await p.mouse.click(box.x+box.width/2,box.y+box.height/2);
    await p.locator('.sl-tally').waitFor();
    assert.deepEqual(await p.evaluate(()=>[v.studioLibrary.detail.deck.lines.map(r=>r.qty),v.studioLibrary.detail.deck.unresolved,v.deckTabs.length]),[[4,55],1,1]);
    await btn(p,'核對並匯入').click();
    await btn(p,'確認匯入並保留未解行').waitFor();
    await p.keyboard.press('Escape');
    await p.locator('[data-layer="匯入牌組"]').waitFor({state:'detached'});
    assert.equal(await p.evaluate(()=>document.activeElement.textContent.trim()),'核對並匯入');
    await p.keyboard.press('Escape');
    await p.locator('.sl-detail').waitFor({state:'detached'});
    assert.equal(await top(li),y);
    assert.equal(await p.evaluate(()=>listNode.isConnected && v.deckTabs.length===1),true);
    assert.equal(await p.evaluate(()=>document.activeElement.textContent.trim()),'預覽');
    // refresh reorders rows without recreating the visible anchor
    api.public=()=>[...publicRows.slice(0,10),publicRows[19],...publicRows.slice(10,19)];
    await btn(p,'重新載入清單').click();
    await p.waitForFunction(()=>v.studioLibrary.rows[0].key==='HK1019');
    assert.equal(await top(li),y);
    await btn(li,'複製此牌組').click();
    await btn(p,'確認匯入並保留未解行').click();
    await btn(p,'返回公開牌組').waitFor();
    assert.deepEqual(await p.evaluate(()=>[v.deck.length,v.activeDeckTab.meta.sourceRef.release_id,v.deckTabs.length]),[59,'r14',2]);
    await btn(p,'返回公開牌組').click();
    await li.waitFor();
    assert.equal(await input.inputValue(),'海 & 月');
    assert.equal(await top(li),y);
    assert.equal(calls.at(-1),'/api/decks/public?q='+encodeURIComponent('海 & 月'));
    await btn(p,'清除搜尋').click();
    await row(p,'HK1000').waitFor();
    assert.equal(await list(p).evaluate(el=>el.scrollTop),0);
});

test('390 觸控：奶爸來源與賽事日期、搜尋和排序、翻頁失敗重試、放大、未解與返回',async t=>{
    const {p,api,calls,open}=await mount(t,390);
    api.shop=(q,page)=>({success:true,page,pages:3,decks:shopRows(page).map((r,i)=>({...r,
        date:i===0?'':i===1?'2026/11/02':i===2?'2026-02-31':r.date,
        created_at:'2028-10-01',updated_at:'2028-12-01',last_fetched_at:'2028-12-02'}))});
    await open(true);
    await row(p,'DK_1_0').waitFor();
    assert.equal(await p.evaluate(()=>v.studioLibrary.latest),'2026-12-28');
    assert.doesNotMatch(await list(p).innerText(),/2028|36 張|日期無效|Invalid Date/);
    assert.match(await row(p,'DK_1_0').innerText(),/日期未提供/);
    await fits(p); await shot(p,'shop-390');
    const input=p.getByRole('searchbox');
    await input.fill('冰晶龍 雪原幼龍');
    await input.press('Enter');
    await p.waitForFunction(()=>v.studioLibrary.result?.query==='冰晶龍 雪原幼龍');
    await p.getByLabel('排序',{exact:true}).selectOption('date');
    await p.waitForFunction(()=>v.studioLibrary.result?.sort==='date');
    const real=api.shop;
    api.shop=()=>({status:503,body:'offline'});
    await btn(p,'下一頁').tap();
    await p.getByRole('alert').waitFor();
    api.shop=real;
    await btn(p,'重試').tap();
    const item=row(p,'DK_2_5');
    await item.waitFor();
    const expected='/api/decks/japanese/list?'+new URLSearchParams({q:'冰晶龍 雪原幼龍',page:2,sort:'date'});
    assert.deepEqual(calls.slice(-2),[expected,expected]);
    await list(p).evaluate(el=>{el.scrollTop=528;});
    await item.locator('.sl-peek').tap();
    await p.locator('.sl-tally').waitFor();
    assert.match(await p.locator('.sl-body').innerText(),/奶爸 · 地區未標明/);
    assert.deepEqual(await p.evaluate(()=>{const d=v.studioLibrary.detail.deck;return [d.total,d.resolved,d.unresolved,d.lines[0].qty];}),[12,9,3,2]);
    await fits(p);await shot(p,'preview-390');
    await btn(p,'放大原圖').tap();
    await btn(p,'關閉圖片').tap();
    await btn(p,'核對並匯入').tap();
    await btn(p,'確認匯入並保留未解行').waitFor();
    assert.deepEqual(await p.evaluate(()=>[v.importMissingNotice.total,v.importMissingNotice.missingCount,v.deck.length]),[12,3,0]);
    assert.equal(calls.filter(url=>url==='/api/decks/japanese/DK_2_5').length,2);
    await btn(p,'取消').tap();
    await btn(p,'返回清單').tap();
    assert.equal(await list(p).evaluate(el=>el.scrollTop),528);
    await btn(item,'載入牌組').tap();
    await btn(p,'確認匯入並保留未解行').tap();
    await btn(p,'返回奶爸賽事').tap();
    await item.waitFor();
    assert.equal(calls.at(-1),expected);
    assert.equal(await list(p).evaluate(el=>el.scrollTop),528);
    await btn(item,'搜尋 光輝月兔').tap();
    await p.waitForFunction(()=>v.studioLibrary.result.page===1);
    assert.equal(await input.inputValue(),'光輝月兔');
});

test('360 / 280：長字、唯讀、權限、數量不符、空搜尋、手機橫向及回復',async t=>{
    const {p,api,open,calls}=await mount(t,360);
    api.public=q=>q?[]:[...publicRows.slice(0,2),{id:'legacy-'+('X'.repeat(120)),name:'A'.repeat(300),read_only:true,count:null},
        {...publicRows[3],preview_images:['javascript:alert(1)','https://other.test/leak']}];
    await open();await row(p,'HK1000').waitFor();
    await fits(p);await shot(p,'public-360');
    const old=p.locator('[data-library-id^="legacy"]');
    assert.ok(await btn(old,'內容待核對').isDisabled());
    await old.locator('.sl-peek').tap();
    await p.getByText(/暫時無法預覽/).waitFor();
    assert.equal(calls.length,1);
    await fits(p);
    await btn(p,'返回清單').tap();
    api.onePublic=()=>({status:403,json:{error:'forbidden'}});
    await row(p,'HK1000').locator('.sl-peek').tap();
    await p.getByText(/沒有權限/).waitFor();
    api.onePublic=id=>({...publicData(id),card_count:3});
    await btn(p,'重試').tap();
    await p.getByText(/張數與來源不符/).waitFor();
    assert.equal(await btn(p,'核對並匯入').count(),0);
    api.onePublic=publicData;
    await btn(p,'重試').tap();
    await btn(p,'核對並匯入').waitFor();
    await btn(p,'返回清單').tap();
    await p.setViewportSize({width:280,height:520});
    await fits(p);
    await p.setViewportSize({width:520,height:300});
    await p.getByRole('searchbox').fill('不存在');
    await btn(p,'搜尋').tap();
    await p.getByText('沒有找到相關牌組').waitFor();
    await fits(p);
    await p.locator('.sl-state .sl-link').tap();
    await row(p,'HK1000').waitFor();
});

test('遲回應不能蓋過搜尋、詳情、編輯分頁或新工作階段；分頁及來源篩選不虛報全庫',async t=>{
    const {p,api,open}=await mount(t);
    api.shop=(q,page,sort,source)=>q==='無 結果'?{success:true,decks:[],page,pages:1,source,suggestion:{terms:['無','結果']}}:
        {success:true,source,latest_dates:{jp:'2026-12-31',en:'2026-12-11'},decks:shopRows(page).map((r,i)=>({...r,
            source:i%2?'en':'jp',source_url:'https://example.test/detail'})).filter(row=>!source||row.source===source),page,pages:3};
    await open(true);
    await row(p,'DK_1_0').waitFor();
    await shot(p,'shop-1440');
    await p.getByLabel('篩選賽事地區').selectOption('國際');
    await p.getByText('庫內最新賽事 2026-12-11').waitFor();
    assert.equal(await p.evaluate(()=>v.jpDeckSource),'en');
    assert.equal(await p.locator('.sl-row').count(),10);
    assert.equal(await row(p,'DK_1_0').count(),0);
    await p.getByLabel('篩選賽事地區').selectOption('');
    await row(p,'DK_1_0').waitFor();
    await p.evaluate(()=>{hold('/api/decks/japanese/list?q=slow&page=1&sort=match_count',{success:true,decks:[{code:'old'}]});v.studioLibrary.search('slow');});
    await p.getByText(/連線較慢/).waitFor();
    await p.getByRole('searchbox').fill('無 結果');
    await btn(p,'搜尋').click();
    await btn(p,'試試「結果」').waitFor();
    assert.equal(await p.evaluate(()=>{deliver();return pendingSignal.aborted;}),true);
    await btn(p,'試試「結果」').click();
    await row(p,'DK_1_0').waitFor();
    assert.equal(await p.evaluate(()=>v.studioLibrary.result.query),'結果');
    await p.evaluate(()=>hold('/api/decks/japanese/DK_1_0',{success:true,deck:[{card_id:'bad'}]}));
    await row(p,'DK_1_0').locator('.sl-peek').click();
    await btn(p,'返回清單').click();
    await row(p,'DK_1_1').locator('.sl-peek').click();
    await p.locator('.sl-tally').waitFor();
    await p.evaluate(()=>deliver());
    assert.equal(await p.evaluate(()=>v.studioLibrary.detail.deck.total),12);
    await btn(p,'返回清單').click();
    await p.evaluate(()=>hold('/api/decks/japanese/DK_1_0',{success:true,deck:[{card_id:'bad'}]}));
    await row(p,'DK_1_0').locator('.sl-peek').click();
    await p.evaluate(()=>{v.openImportedDeckTab({title:'另一分頁'});deliver();});
    assert.equal(await p.evaluate(()=>v.studioLibrary.detail),null);
    await p.evaluate(()=>hold('/api/decks/japanese/DK_1_0',{success:true,deck:[{card_id:'bad'}]}));
    await row(p,'DK_1_0').locator('.sl-peek').click();
    await p.evaluate(async ()=>{await v.setAccount(null);deliver();});
    await p.locator('.sl-panel').first().waitFor({state:'detached'});
    assert.deepEqual(await p.evaluate(()=>[v.studioLibrary.detail,v.studioLibrary.back,v.studioLibrary.result,v.jpDecks.length,pendingSignal.aborted]),[null,null,null,0,true]);
    await open(true);await row(p,'DK_1_0').waitFor();
    assert.equal(await p.getByRole('searchbox').inputValue(),'');
});
