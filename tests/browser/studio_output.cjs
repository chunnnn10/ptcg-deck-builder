'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules flock -w 1800 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_output.cjs
// STUDIO_OUTPUT_SHOTS = screenshot directory. Optional STUDIO_OUTPUT_FIXTURE = local fictional sample.cjs.
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');
const html = f => fs.readFileSync(`frontend/html/${f}`, 'utf8');
const index = html('index.html').replace(/{% include '([^']+)' %}/g, (_, f) => html(f));
const origin = 'https://output.test';
const demo = process.env.STUDIO_OUTPUT_FIXTURE && require(path.resolve(process.env.STUDIO_OUTPUT_FIXTURE));
const qty = [3,3,4,2,2,1,4,3,2,2,4,3,3,1,2,4,2,2,13];
const sample = qty.flatMap((n, i) => Array(n).fill({
    ...(demo?.cards[i] || {printingId:`D${101+i}`,name:'測試卡 '+i,card_type:i<6?'Pokémon':i===18?'Energy':'Trainer'}),
    image_url:`/sample/${i}.svg`
}));
const art = i => demo ? demo.illustration(i) : `<svg xmlns="http://www.w3.org/2000/svg" width="144" height="200"><rect width="144" height="200" fill="hsl(${20*i},60%,45%)"/><text x="60" y="100" fill="white">${i+1}</text></svg>`;
const partial = {success:true,deck_string:'Pokémon: 1\n2 Snow Fox ABC 2\nTotal Cards: 2',
    resolution_stats:{total_cards:3,exported_cards:2},resolved_local:[{card_id:'A',count:2,method:'sibling',ptcgl_code:'Snow Fox ABC 2'}],
    unresolved:[{card_id:'B',count:1}]};
let browser;
before(async () => { browser = await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome',
    headless:true, args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking']}); });
after(async () => browser?.close());
const dialog = p => p.getByRole('dialog');
const btn = (p,name) => dialog(p).getByRole('button',{name,exact:true});
const tab = (p,name) => btn(p,name).evaluate(el => el.click());
async function screenshot(p, name) {
    const box = await dialog(p).evaluate(d => {
        const panel = d.querySelector('.out-panel'), foot = d.querySelector('.out-foot');
        return [panel.scrollWidth - panel.clientWidth, ...Array.from(d.querySelectorAll('.out-body,.out-formats,.out-actions'), el => el.scrollWidth-el.clientWidth),
            Math.max(0, Math.floor(foot.getBoundingClientRect().bottom-innerHeight)),
            ...Array.from(d.querySelectorAll('button,a.btn'),el => el.offsetHeight && el.offsetHeight<44 ? el.innerText : 0)];
    });
    assert.ok(box.every(v => v===0), `${name}: overflow or touch targets: ${box}`);
    if (process.env.STUDIO_OUTPUT_SHOTS) {
        await p.evaluate(()=>document.fonts.ready);
        await p.screenshot({path:path.join(process.env.STUDIO_OUTPUT_SHOTS,`${name}.png`),animations:'disabled'});
    }
}
async function mount(t, width) {
    const mobile = width<500;
    const p = await browser.newPage({viewport:{width,height:width===360?690:mobile?800:900}, isMobile:mobile, hasTouch:mobile, acceptDownloads:true});
    p.setDefaultTimeout(12000);
    await p.addInitScript(()=>localStorage.setItem('ptcg.studio.appearance', JSON.stringify({motion:'reduced'})));
    const errors = [];
    p.on('pageerror',e => errors.push(e.message));
    t.after(async () => { await p.close(); assert.deepEqual(errors,[]); });
    await p.route('**/*',r => {
        const url = new URL(r.request().url()), f = url.pathname;
        if (url.origin === origin) {
            if (f==='/') return r.fulfill({body:index, contentType:'text/html; charset=utf-8',headers:{
                'Content-Security-Policy':"default-src 'self'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'"}});
            if (f.startsWith('/static/')) return r.fulfill({path:'frontend/'+f.slice(8)});
            if (f==='/favicon.ico') return r.fulfill({status:204});
            if (f==='/api/auth/user') return r.fulfill({json:{is_authenticated:false}});
            if (f==='/api/deck/validate') {
                const {content, include_faces} = r.request().postDataJSON();
                if (include_faces) return r.fulfill({json:{success:true,validation:{structure_ok:true},faces:
                    Object.fromEntries(content.map(row=>[row.printingId,{printingId:row.printingId,image_url:'/sample/1.svg'}]))}});
                const total = [...content.lines,...content.unresolved].reduce((sum,row)=>sum+row.qty,0);
                return r.fulfill({json:{success:true,validation:{structure_ok:true,ok:total===60,total_cards:total,
                    violations:total===60?[]:[{code:'deck_size',total,expected:60}]}}});
            }
            const match = f.match(/^\/sample\/(\d+)\.svg$/);
            if (match) return r.fulfill({body:art(+match[1]),contentType:'image/svg+xml'});
        }
        errors.push(r.request().url()); return r.abort();
    });
    await p.goto(origin,{waitUntil:'domcontentloaded',timeout:30000});
    await p.waitForFunction(()=>{
        window.v = document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return v?.authGeneration && v.activeDeckTab;
    });
    await p.evaluate(cards=>{
        window.cards = cards;
        window.add = (custom={})=>v.openImportedDeckTab({title:'冰晶龍 ex · 潮汐引擎',cards,meta:{format:'standard',sourceRef:{source:'import'}},...custom});
        window.small = [{printingId:'A',name:'雪原狐',image_url:'/sample/1.svg',card_type:'Pokémon'},
            {printingId:'A',name:'雪原狐',image_url:'/sample/1.svg',card_type:'Pokémon'},
            {printingId:'B',name:'冰原鳥',image_url:'/sample/2.svg',card_type:'Pokémon'}];
        Object.defineProperty(navigator,'clipboard',{value:{writeText: async text => {
            if (window.deny) throw Error('denied');
            if (window.defer) await new Promise(r=>window.resolveCopy=r);
            window.written=text;
        }}});
    },sample);
    return p;
}

test('1440：真匯出入口、ID、JSON 預覽與檔案完全相同；換頁不串快照，拒寫及舊回應不誤報', async t=>{
    const p=await mount(t,1440);
    await p.evaluate(()=>{add();});
    const trigger=p.locator('header button[title="匯出牌組"]');
    await trigger.click();
    await p.waitForFunction(()=>v.studioOutput.ready);
    await screenshot(p,'1440-text');
    await dialog(p).getByLabel('包含卡片 ID').check();
    assert.match(await dialog(p).getByLabel('匯出文字').inputValue(),/\[TW\|D101\] 3張/);
    await tab(p,'JSON');
    const json=await dialog(p).getByLabel('JSON 預覽').inputValue();
    assert.equal(JSON.parse(json).sourceRef.source,'import');
    await screenshot(p,'1440-json');
    await p.evaluate(()=>{add({title:'不應匯出',cards:small});window.deny=true;});
    await tab(p,'牌表 PNG / 列印');
    await tab(p,'JSON');
    await p.waitForFunction(()=>v.studioOutput.ready);
    assert.equal(await dialog(p).getByLabel('JSON 預覽').inputValue(),json);
    await btn(p,'複製 JSON').click();
    assert.match(await dialog(p).innerText(),/手動複製/);
    assert.ok(await p.evaluate(()=>document.activeElement.selectionEnd===document.activeElement.value.length));
    await p.evaluate(()=>{window.deny=false;});
    await tab(p,'複製 JSON');
    assert.equal(await p.evaluate(()=>written),json);
    const [d]=await Promise.all([p.waitForEvent('download'),btn(p,'下載 DeckV2 JSON').click()]);
    assert.equal(fs.readFileSync(await d.path(),'utf8'),json);
    assert.match(await dialog(p).innerText(),/已要求下載 JSON/);
    await p.evaluate(()=>{window.defer=true;});
    await tab(p,'複製 JSON');
    await btn(p,'文字').click();
    await p.evaluate(()=>resolveCopy());
    assert.equal(await p.locator('.out-feedback').count(),0);
    await p.keyboard.press('Escape');
    assert.ok(await trigger.evaluate(el=>el===document.activeElement));
    await p.evaluate(async()=>{v.activateDeckTab(v.deckTabs[1].id); await v.openPrintModal();});
    await screenshot(p,'1440-print');
    await tab(p,'產生牌表 PNG');
    await dialog(p).getByRole('link',{name:'下載牌表 PNG'}).waitFor();
    await dialog(p).getByAltText('完整牌表預覽，按圖放大').evaluate(img=>img.decode());
    await screenshot(p,'1440-png');
    assert.equal(await btn(p,'分享 PNG').count(),0);
    await tab(p,'關閉');
});

test('390：真 PNG 下載、觸控分享原尺寸及逐像素比對、取消及拒絕；A3 缺張確認才下載，提示核對檔案', async t=>{
    const p = await mount(t,390);
    const policyErrors=[];
    p.on('console', m=>{ if (/Content Security Policy/i.test(m.text())) policyErrors.push(m.text()); });
    const files = [];
    p.on('download',d=>files.push(d.suggestedFilename()));
    await p.evaluate(async()=>{add({cards:small,meta:{unresolved:[{name:'未配對',qty:2}]}});await v.openPrintModal();});
    assert.ok(await btn(p,'產生牌表 PNG').isDisabled());
    await tab(p,'A3 · 18 張 / 頁');
    await btn(p,'只下載有圖片的 3 張').waitFor();
    assert.equal(files.length,0);
    assert.match(await dialog(p).innerText(),/A3 缺圖或未解 2 張/);
    await screenshot(p,'390-partial');
    const [page]=await Promise.all([p.waitForEvent('download'),btn(p,'只下載有圖片的 3 張').tap()]);
    assert.equal(page.suggestedFilename(),'deck_A3.png');
    assert.match(await p.locator('.studio-output-notice').innerText(),/核對下載項目中的 1 個 PNG/);
    await p.evaluate(()=>v.setAccount(null));
    assert.equal(await p.locator('.studio-output-notice').count(),0);
    await p.evaluate(async()=>{
        Object.defineProperties(navigator,{
            canShare:{value:data=>data.files?.[0]?.type==='image/png'},
            share:{value:async data=>{
                window.sent=data.files[0];
                if (window.fail) throw new DOMException('share',window.fail);
            }}
        });
        window.fail='AbortError';add();await v.openPrintModal();
    });
    await screenshot(p,'390-print');
    await btn(p,'產生牌表 PNG').tap();
    await dialog(p).getByRole('link',{name:'下載牌表 PNG'}).waitFor();
    const original = await dialog(p).getByRole('link',{name:'下載牌表 PNG'}).getAttribute('href');
    assert.equal(await dialog(p).getByRole('link',{name:'開啟原圖'}).getAttribute('href'),original);
    assert.equal(await p.evaluate(()=>v.deckSheet.blob instanceof Blob && v.deckSheet.blob.type==='image/png'),true);
    assert.equal(await btn(p,'準備分享').count(),0);
    await btn(p,'分享 PNG').waitFor();
    assert.equal(await p.evaluate(()=>!!window.sent),false);
    await screenshot(p,'390-png');
    assert.deepEqual(files,['deck_A3.png']);
    await btn(p,'分享 PNG').tap();
    assert.match(await dialog(p).innerText(),/分享已取消/);
    await p.evaluate(()=>{window.fail=null;});
    await btn(p,'分享 PNG').tap();
    assert.match(await dialog(p).innerText(),/系統處理/);
    const [png] = await Promise.all([p.waitForEvent('download'),dialog(p).getByRole('link',{name:'下載牌表 PNG'}).tap()]);
    const bytes=fs.readFileSync(await png.path());
    assert.equal(bytes.readUInt32BE(16),3840);
    assert.equal(await p.evaluate(()=>sent.name),png.suggestedFilename());
    assert.equal(await dialog(p).getByRole('link',{name:'下載牌表 PNG'}).getAttribute('href'),original);
    assert.deepEqual(policyErrors,[]);
    // Compare all decoded pixels in strips. No blob: fetch (blocked by the real CSP)
    // and no assumption about browser-specific PNG compression or metadata.
    const match=await p.evaluate(async()=>{
        const source=document.querySelector('.out-photo img');
        const bitmap=await createImageBitmap(sent);
        const {width,height}=bitmap;
        const canvas=document.createElement('canvas');
        canvas.width=width; canvas.height=128;
        const ctx=canvas.getContext('2d',{willReadFrequently:true});
        function pixels(image,y) {
            ctx.clearRect(0,0,width,128); ctx.drawImage(image,0,-y);
            return new Uint32Array(ctx.getImageData(0,0,width,128).data.buffer);
        }
        try {
            if (sent.type!=='image/png' || source.naturalWidth!==width || source.naturalHeight!==height) return false;
            for (let y=0;y<height;y+=128) {
                const a=pixels(bitmap,y), b=pixels(source,y);
                for (let i=0;i<a.length;i++) if (a[i]!==b[i]) return false;
            }
            return [width,height];
        } finally {bitmap.close();canvas.width=0;}
    });
    assert.deepEqual(match,[bytes.readUInt32BE(16),bytes.readUInt32BE(20)]);
    assert.match(await dialog(p).innerText(),/已要求下載 PNG/);
    await p.evaluate(()=>{window.fail='NotAllowedError';});
    await btn(p,'分享 PNG').tap();
    assert.match(await dialog(p).innerText(),/無法使用系統分享/);
    await tab(p,'關閉');
});

test('360：Live 登入錯誤、錯配重試，部分轉換同意才可複製與分享，切換格式撤銷舊回饋',async t=>{
    const p = await mount(t,360);
    let reply = {status:401,json:{error:'auth'}};
    await p.route('**/api/tools/convert-live',r=>r.fulfill(reply));
    await p.evaluate(async()=>{
        Object.defineProperty(navigator,'share',{value: data => new Promise(r=>{window.shared=data;window.finishShare=r;})});
        add({cards:small,meta:{unresolved:[{name:'未配對',qty:2}]}});await v.openLiveModal();
    });
    assert.equal(await btn(p,'前往登入').count(),1);
    assert.ok(await btn(p,'複製 Live 牌表').isDisabled());
    reply={json:{...partial,deck_string:'4 Snow Fox ABC 2'}};
    await tab(p,'文字'); await tab(p,'PTCG Live');
    await btn(p,'重試轉換').waitFor();
    assert.match(await dialog(p).innerText(),/張數不符/);
    reply={json:partial};
    await tab(p,'重試轉換');
    const agree=dialog(p).getByRole('checkbox',{name:/不完整/});
    await agree.waitFor();
    assert.equal(await dialog(p).locator('textarea').count(),0);
    assert.equal(await btn(p,'分享').count(),0);
    assert.ok(await btn(p,'複製 Live 牌表').isDisabled());
    await screenshot(p,'360-live');
    await agree.check();
    await btn(p,'複製 Live 牌表').tap();
    assert.equal(await p.evaluate(()=>written),partial.deck_string);
    await agree.uncheck();
    assert.equal(await p.locator('.out-feedback').count(),0);
    await agree.check();
    await btn(p,'分享').tap();
    assert.equal(await p.evaluate(()=>shared.text),partial.deck_string);
    await tab(p,'文字');
    await p.evaluate(()=>finishShare());
    assert.equal(await p.locator('.out-feedback').count(),0);
    await p.evaluate(async()=>{
        document.documentElement.dataset.palette='amber';
        add({title:'長標題'+ 'ABC123'.repeat(50),cards:[{...small[0],name:'長卡名'.repeat(100)}]});
        await v.openExportModal();
    });
    await screenshot(p,'360-long-amber');
});

test('360：空牌組、唯讀、載入中、撤回權限、合成取消；A4 估頁及取消後續下載', async t=>{
    const p=await mount(t,360);
    const files=[];p.on('download', d=>files.push(d.suggestedFilename()));
    await p.evaluate(()=>v.openExportModal());
    assert.match(await dialog(p).innerText(),/牌組是空的/);
    await p.evaluate(async()=>{add();v.activeDeckTab.readOnly=true;await v.openExportModal();});
    assert.match(await dialog(p).innerText(),/只可讀取/);
    await p.evaluate(async()=>{v.activeDeckTab.readOnly=false;v.activeDeckTab.hydrating=true;await v.openExportModal();});
    assert.equal(await dialog(p).locator('textarea').count(),0);
    assert.match(await dialog(p).innerText(),/仍在載入或處理中/);
    assert.equal(await btn(p,'重新讀取快照').count(),0);
    await p.evaluate(()=>{v.activeDeckTab.hydrating=false;});
    await btn(p,'重新讀取快照').tap();
    await dialog(p).getByLabel('匯出文字').waitFor();
    await p.evaluate(()=>{v.activeDeckTab.readOnly=true;});
    await dialog(p).waitFor({state:'hidden'});
    await p.evaluate(async()=>{
        v.activeDeckTab.readOnly=false;
        window.realImage=Image;
        window.Image=class {set src(v){} removeAttribute(){window.stopped=true;}};
        await v.openPrintModal();
    });
    assert.match(await dialog(p).innerText(),/預計 7 頁/);
    await tab(p,'產生牌表 PNG');
    await tab(p,'取消');
    assert.deepEqual(await p.evaluate(()=>[stopped,v.showPrintModal,v.deckSheet]),[true,false,null]);
    assert.deepEqual(files,[]);
    // Cancel after the first page is rendered, without an 800ms race with the test runner.
    await p.evaluate(async()=>{
        window.Image=realImage;add({cards:cards.slice(0,10)});await v.openPrintModal();
        const stop=Vue.watch(()=>v.currentGenPage, n=>{
            if (n===1) { stop(); document.querySelector('.out-actions .out-close').click(); }
        },{flush:'post'});
    });
    await Promise.all([p.waitForEvent('download'),tab(p,'A4 · 9 張 / 頁')]);
    assert.match(await p.locator('.studio-output-notice').innerText(),/已停止後續/);
    await p.waitForTimeout(850);
    assert.deepEqual(files,['deck_A4_page_1.png']);
});
