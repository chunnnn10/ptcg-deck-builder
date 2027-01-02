'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules VUE_JS=/tmp/vue.global.prod.js node --test tests/browser/deck_sheet.cjs
// Optional: DECK_SHEET_ART contains local fictional 0.svg..27.svg; DECK_SHEET_SAMPLE saves the actual Chrome download.
const {test,before,after} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');
const html = name => fs.readFileSync('frontend/html/'+name,'utf8');
const index = html('index.html').replace(/{% include '([^']+)' %}/g, (_,file) => html(file));
const vue = fs.readFileSync(process.env.VUE_JS || '/tmp/vue.global.prod.js');
const origin = 'https://deck-sheet.test';
const qty = [4,2,3,1,3,3,1,1,1, 1,4,3,3,2,2,1,1,2, 4,3,1,1,1,1,2,2,6, 1];
const names = ('浪花鯨 雲帆鳥 星濤鯨 雲帆鳥 森林狐 夜巡貓頭鷹 風鈴鯉 花翼蝶 星軌狐 小雪鴞 '+
    '迷航羅盤 信號旗 潮汐糖 觀星鏡 潛水鐘 風向標 登船票 紅氣球 夕光帆船 船長日誌 霧海燈塔 飛行郵差 星河觀測站 櫻花列車 暮光山城 月灣港 基本水能量 極光能量').split(' ');
const faces = names.map((name,i) => ({printingId:`deck-${i}`, name,
    image_url:`/face/${i}.svg`, card_type:i<10?'Pokémon':i<26?'Trainer':'Energy'}));
function fixture(i) {
    if (process.env.DECK_SHEET_ART) return fs.readFileSync(path.join(process.env.DECK_SHEET_ART, `${i}.svg`));
    return `<svg xmlns="http://www.w3.org/2000/svg" width="300" height="420"><rect width="300" height="420" rx="16" fill="hsl(${i*41},66%,42%)"/><text x="150" y="220" text-anchor="middle" fill="white" font-size="70">${i+1}</text></svg>`;
}
let browser;
before(async () => {
    browser = await chromium.launch({executablePath:process.env.CHROME_BIN || process.env.CHROME || '/usr/bin/google-chrome',
        headless:true, args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking']});
});
after(async () => browser?.close());

// Mount the actual editor, menu, workspace and dialogs. Every request is fulfilled in-process or blocked.
async function openEditor(t, mobile = false) {
    const p = await browser.newPage({acceptDownloads:true, isMobile:mobile, hasTouch:mobile,
        viewport:mobile?{width:360,height:690}:{width:1366,height:900}, deviceScaleFactor:mobile?2:1});
    p.setDefaultTimeout(45000);
    const errors = [];
    p.on('pageerror', e => errors.push(e.message));
    t.after(async () => { await p.close(); assert.deepEqual(errors,[]); });
    await p.route('**/*', route => {
        const req = route.request(), url = new URL(req.url()), file = url.pathname;
        if (url.hostname==='unpkg.com' && file.endsWith('vue.global.prod.js')) return route.fulfill({
            body:vue, contentType:'text/javascript', headers:{'Access-Control-Allow-Origin':'*'}});
        if (url.origin===origin) {
            if (file==='/') return route.fulfill({body:index, contentType:'text/html; charset=utf-8'});
            if (file.startsWith('/static/')) return route.fulfill({path:'frontend/'+file.slice(8)});
            if (file==='/favicon.ico') return route.fulfill({status:204});
            if (file==='/api/auth/user') return route.fulfill({json:{is_authenticated:false}});
            if (file==='/api/deck/validate') {
                const {content,include_faces} = req.postDataJSON();
                const rows = include_faces ? content : [...content.lines,...content.unresolved];
                const total = rows.reduce((s,r)=>s+r.qty,0);
                const validation = {structure_ok:true,ok:total===60,total_cards:total};
                return route.fulfill({json:{success:true,validation,
                    ...(include_faces && {faces:Object.fromEntries(faces.map(c=>[c.printingId,c]))})}});
            }
            const match = file.match(/^\/face\/(\d+)\.svg$/);
            if (match) return route.fulfill({body:fixture(+match[1]), contentType:'image/svg+xml'});
        }
        errors.push(req.method()+' '+req.url());
        return route.abort();
    });
    await p.goto(origin);
    await p.waitForFunction(() => {
        window.v = document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return v?.authGeneration && v.activeDeckTab;
    });
    return p;
}
const button = (p,name) => p.getByRole('dialog').getByRole('button',{name,exact:true});
const download = p => p.getByRole('link',{name:'下載牌表 PNG'});
async function menu(p,text) {
    await p.locator('header button').filter({hasText:'menu'}).click();
    await p.locator('header [data-command]').filter({hasText:text}).click();
}
async function openSheet(p) {
    await menu(p,'牌表 PNG / 列印');
    await p.waitForFunction(() => v.ioOutput && !v.ioOutput.checking);
}
async function importDeck(p) {
    // Interleave categories and split one printing across the first and last lines.
    const lines = [26,10,0,27,...qty.map((_,i)=>i).filter(i=>![26,10,0,27].includes(i))]
        .map(i=>({printingId:faces[i].printingId,qty:qty[i]-(i===26?1:0)}));
    lines.push({printingId:faces[26].printingId,qty:1});
    await menu(p,'匯入牌組');
    const dialog = p.getByRole('dialog');
    await dialog.getByRole('combobox').selectOption('json');
    await dialog.getByLabel('牌表內容').fill(JSON.stringify({schemaVersion:2,title:'星海 / 測試',lines,unresolved:[]}));
    await button(p,'預覽匯入').click();
    await button(p,'確認匯入').click();
    await p.waitForFunction(() => v.deck.length===60);
}
async function verifyPNG(p, mobile) {
    const link = download(p);
    await link.waitFor();
    const [file] = await Promise.all([p.waitForEvent('download'), mobile ? link.tap() : link.click()]);
    assert.equal(file.suggestedFilename(),'星海 _ 測試_牌表_28款_60張.png');
    const bytes = fs.readFileSync(await file.path());
    assert.equal(bytes.subarray(0,8).toString('hex'),'89504e470d0a1a0a');
    assert.deepEqual([bytes.readUInt32BE(16),bytes.readUInt32BE(20)],[3840,2160]);
    const stats = await p.getByAltText('完整牌表預覽，按圖放大').evaluate(async image => {
        await image.decode();
        const canvas = document.createElement('canvas');
        canvas.width = image.naturalWidth; canvas.height = image.naturalHeight;
        const ctx = canvas.getContext('2d',{willReadFrequently:true});
        ctx.drawImage(image,0,0);
        const badges = [], digits = [];
        for (let i=0;i<36;i++) {
            const x = 384+i%9*384, y = 488+Math.floor(i/9)*534;
            const data = ctx.getImageData(x-48,y-32,96,64).data;
            let dark=0, light=0;
            for (let j=0;j<data.length;j+=4) {
                if (data[j]<15 && data[j+1]<15 && data[j+2]<15) dark++;
                if (data[j]>250 && data[j+1]>250 && data[j+2]>250) light++;
            }
            if (dark>4000 && light>250) {
                badges.push(i);
                digits.push(light);
            }
        }
        const file = await (await fetch(image.src)).blob();
        return {badges,digits,size:file.size,url:image.src,href:image.closest('a').href};
    });
    assert.equal(stats.size,bytes.length);
    assert.equal(stats.url,stats.href);
    assert.equal(stats.url,await link.getAttribute('href'));
    assert.deepEqual(stats.badges,qty.map((_,i)=>i));
    // Every occurrence of the same numeral should have identical ink, including all the singletons.
    assert.deepEqual(stats.digits.map(n=>stats.digits.indexOf(n)),qty.map(n=>qty.indexOf(n)));
    if (!mobile && process.env.DECK_SHEET_SAMPLE) await file.saveAs(process.env.DECK_SHEET_SAMPLE);
}

for (const mobile of [false,true]) test(`${mobile?'觸控手機':'桌面'}：主線匯入 → 選單 → 28 款 60 張 → 單一高清下載及逐格像素核對`, async t => {
    const p = await openEditor(t,mobile);
    const downloads = [];
    p.on('download', d=>downloads.push(d.suggestedFilename()));
    await importDeck(p);
    const state = () => p.evaluate(()=>[v.activeDeckTab.editSeq,v.activeDeckTab.historyIndex,v.deck.map(c=>c.uniqueId)]);
    const before = await state();
    await openSheet(p);
    const region = p.getByRole('region',{name:'單張高清牌表'});
    assert.match(await region.innerText(),/寶可夢 20 張 · 訓練家 33 張 · 能量 7 張/);
    await region.locator('summary').click();
    assert.equal(await region.locator('li').count(),28);
    assert.deepEqual(await p.evaluate(()=>v.deckSheet.lines.map(x=>[x.printingId,x.qty])),faces.map((c,i)=>[c.printingId,qty[i]]));
    await region.locator('summary').click();
    await button(p,'產生牌表 PNG').click();
    await download(p).waitFor();
    assert.deepEqual(downloads,[]);
    const url = await download(p).getAttribute('href');
    const box = await download(p).boundingBox();
    assert.ok(box.x>=0 && box.x+box.width<=p.viewportSize().width && box.y+box.height<=p.viewportSize().height);
    await verifyPNG(p,mobile);
    assert.equal(downloads.length,1);
    assert.deepEqual(await state(),before);
    await button(p,'關閉').click();
    assert.equal(await p.evaluate(url=>fetch(url).then(()=>false,()=>true),url),true);
});

test('缺圖阻止整表、部分列印不串用、取消、換帳及快照隔離', async t => {
    const p = await openEditor(t);
    const downloads = [];
    p.on('download', d=>downloads.push(d.suggestedFilename()));
    await p.evaluate(async () => {
        const c = document.createElement('canvas'); c.width=128; c.height=176;
        const ctx = c.getContext('2d'); ctx.fillStyle='#0099dd'; ctx.fillRect(0,0,128,176);
        window.good = {printingId:'A',name:'甲',image_url:c.toDataURL(),card_type:'Pokémon'};
        v.addToDeck(good);
        // Only the sheet loader sees a failed image. The editor uses its own display fallback.
        window.RealImage = window.Image;
        window.Image = class extends RealImage { set src(value) { super.src = 'data:image/png;base64,AA=='; } };
    });
    await openSheet(p);
    await button(p,'產生牌表 PNG').click();
    await p.getByRole('alert').filter({hasText:'缺圖 1 款（1 張）'}).waitFor();
    assert.equal(await download(p).count(),0);
    assert.match(await p.getByRole('dialog').innerText(),/甲 A × 1/);
    await p.evaluate(async () => {
        window.Image = RealImage;
        const b = v.createDeckTab({title:'B',cards:[good,good],meta:{unresolved:[{name:'無圖',qty:4}]}});
        v.deckTabs.push(b); v.activateDeckTab(b.id);
    });
    await button(p,'重試產生牌表 PNG').click();
    await download(p).waitFor();
    assert.match(await download(p).getAttribute('download'),/1款_1張.png$/);
    await button(p,'關閉').click();
    await openSheet(p);
    assert.equal(await button(p,'產生牌表 PNG').isDisabled(),true);
    assert.match(await p.getByRole('dialog').innerText(),/尚有 4 張未解/);
    await button(p,'A4 · 9 張 / 頁').click();
    await button(p,'只下載有圖片的 2 張').waitFor();
    await button(p,'關閉').click();
    await p.evaluate(async () => {
        v.activateDeckTab(v.deckTabs[0].id);
        window.Image = class {set src(value) {} removeAttribute() {window.aborted=true;} };
    });
    await openSheet(p);
    await button(p,'產生牌表 PNG').click();
    await button(p,'取消').click();
    assert.equal(await p.evaluate(()=>window.aborted),true);
    await p.evaluate(async () => {
        window.Image = RealImage;
        await v.openPrintModal();
        const real = HTMLCanvasElement.prototype.toBlob;
        HTMLCanvasElement.prototype.toBlob = function(cb,type) {
            real.call(this,blob=>{ window.release = ()=>cb(blob); },type);
        };
        window.old = v.generateDeckImage('sheet');
    });
    await p.waitForFunction(()=>!!window.release);
    await p.evaluate(async ()=>{await v.setAccount(null); release(); await old;});
    assert.deepEqual(await p.evaluate(()=>[v.deckSheet,v.showPrintModal,v.generating]),[null,false,false]);
    assert.deepEqual(downloads,[]);
});

test('A4、A3 繼續逐張排版及逐頁下載，不使用合併數量', async t => {
    const p = await openEditor(t);
    const files = [];
    p.on('download',d=>files.push(d.suggestedFilename()));
    await p.evaluate(()=>{
        const c = document.createElement('canvas'); c.width=128; c.height=176;
        v.addCopies({printingId:'A',name:'基本水能量',card_type:'Energy',sub_type:'Basic Energy',image_url:c.toDataURL()},10);
    });
    for (const format of ['A4 · 9 張 / 頁','A3 · 18 張 / 頁']) {
        await openSheet(p);
        await button(p,format).click();
        await p.getByRole('dialog').waitFor({state:'hidden'});
    }
    assert.deepEqual(files,['deck_A4_page_1.png','deck_A4_page_2.png','deck_A3.png']);
});

test('大型自由牌組等比縮放，橫圖與直圖不裁切，尾行仍有卡圖',async t => {
    const p = await openEditor(t);
    const result = await p.evaluate(async () => {
        const solid = (w,h) => {
            const c = document.createElement('canvas'); c.width=w; c.height=h;
            const ctx = c.getContext('2d'); ctx.fillStyle='#0080ff'; ctx.fillRect(0,0,w,h);
            return c.toDataURL();
        };
        const wide = solid(160,80), tall = solid(80,160);
        const cards = Array.from({length:109},(_,i)=>({printingId:'test-'+i, name:'卡', card_type:'Trainer',image_url:i%2?tall:wide}));
        v.openImportedDeckTab({cards,title:'測試長表',meta:{format:'free'}});
        await v.openPrintModal(); await v.generateDeckImage('sheet');
        const {url,width,height,lines} = v.deckSheet;
        if (!url) throw Error(v.outputError || '沒有長表');
        const img = new Image(); img.src=url; await img.decode();
        const c = document.createElement('canvas'); c.width=width; c.height=height;
        const ctx = c.getContext('2d',{willReadFrequently:true}); ctx.drawImage(img,0,0);
        const isBlue = (x,y)=>ctx.getImageData(x*width/3840,y*height/(13*534+24),1,1).data[0]<50;
        return [lines.length,width*height, isBlue(384,100),isBlue(384,280),isBlue(768,100),isBlue(590,280),
            isBlue(384,280+12*534),isBlue(768,280+12*534)];
    });
    assert.ok(result[1]<=15000000);
    assert.deepEqual(result.slice(2),[false,true,true,false,true,false]);
    assert.equal(result[0],109);
});
