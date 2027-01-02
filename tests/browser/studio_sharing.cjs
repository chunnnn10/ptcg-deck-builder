'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules flock -w 2400 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_sharing.cjs
// Optional: SHARING_SHOTS=/absolute/path. Real editor/session, no live requests.
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright-core');
const read = name => fs.readFileSync(path.join(__dirname, '../../frontend/html', name), 'utf8');
const html = read('index.html').replace(/{% include '([^']+)' %}/g, (_, file) => read(file));
const origin = 'https://sharing.test';
const itemPath = '/api/workspace/item/stars';
const listPath = itemPath + '/shares', publish = itemPath + '/publish';
const history = '/api/deck/A7C2J9/releases', withdraw = '/api/deck/A7C2J9/revoke';
const names = '冰晶龍 暮光燕 夜巡鴞 風鈴鯉 海角鯨 雪原狐 浪花鯨 岩壁鳥 迷航羅盤 潮汐糖 觀星鏡 潛水鐘 風向標 星軌燈 夕光帆船 月灣港 基本水能量'.split(' ');
const qty = [4, 2, 2, 1, 2, 1, 1, 1, 4, 4, 4, 4, 4, 4, 4, 4, 14];
const faces = Object.fromEntries(names.map((name, i) => [`T-${100+i}`, { printingId:'T-'+(100+i), name,
    card_type: i<8 ? 'Pokémon' : i<16 ? 'Trainer' : 'Energy', image_url:`/face/${i}.svg` }]));
const deck = { schemaVersion:2, title:'冰晶龍 · 潮汐引擎', format:'standard', unresolved:[], sourceRef:null,
    lines:qty.map((qty,i)=>({printingId:'T-'+(100+i), qty})) };
const validation = {ok:true, total_cards:60, structure_ok:true, format:'standard'};
function release(code, v, name, document=deck) {
    return { release_id:`${code}-${v}`, share_revision:v, item_id:'stars', source_revision:v+3, name,
        created_at:`2026-12-${10+v}T12:30:00Z`, document, validation,
        deck:document.lines.flatMap(l=>Array(l.qty).fill(faces[l.printingId])) };
}
function model() {
    const old = structuredClone(deck);
    old.lines[0].qty=2;
    old.lines.push({printingId:'T-100',qty:2});
    const a = release('A7C2J9', 2, '冰晶龍 · 極光航線');
    const b = release('R3X1B8', 1, '月灣港');
    const row = (code, r, is_public) => ({share_id:code, share_revision:r.share_revision, source_revision:r.source_revision,
        release_id:r.release_id, revoked:false, is_public});
    const m = { calls:[], errors:[], owner:'a', cancel:false, steps:[],
        item:{ id:'stars', type:'deck', name:deck.title, parent_id:null, content:deck, card_count:60, revision:8 },
        shares:[row('A7C2J9',a,true),row('R3X1B8',b,false)],
        versions:{A7C2J9:[a,release('A7C2J9',1,'未公開的試作',old)],R3X1B8:[b]},
        next(file, step) { m.steps.push({file,step}); },
        hold(file, step={}) {
            const gate=Promise.withResolvers(), arrived=Promise.withResolvers();
            m.next(file,{...step,gate,arrived});
            return {arrived:arrived.promise,release:()=>gate.resolve()};
        },
        sent(file) { return m.calls.filter(c=>c.file===file); }
    };
    const receipts = new Map();
    m.api = async (route, file) => {
        const req=route.request(), body=req.postDataJSON(), method=req.method();
        m.calls.push({file,body,method});
        const json = (value, status=200) => route.fulfill({json:value,status});
        if (file==='/api/auth/user') return json({is_authenticated:true,user:{id:m.owner,username:'Demo'}});
        if (file==='/api/regulation-settings') return json({standard_marks:['J']});
        if (file==='/api/deck/validate') return json({success:true,faces,validation});
        if (file==='/api/decks/public') return json([]);
        assert.equal(req.headers()['x-workspace-account'],m.owner);
        const pos=m.steps.findIndex(s=>s.file===file);
        const ctrl=pos<0?{}:m.steps.splice(pos,1)[0].step;
        const answer=async (value, status=200) => {
            const result=structuredClone({success:status===200,...value});
            if (body?.request_id && status===200) {
                result.request_id=body.request_id;
                receipts.set(body.request_id,result);
            }
            if(ctrl.gate){ ctrl.arrived.resolve(); await ctrl.gate.promise; }
            if(ctrl.lost) return route.abort();
            return json(result,status);
        };
        if(ctrl.reply || ctrl.status) return answer(ctrl.reply||{},ctrl.status);
        if(body?.request_id && receipts.has(body.request_id)) return answer(receipts.get(body.request_id));
        if(file==='/api/workspace') return answer({workspace:m.owner==='a'?[m.item]:[]});
        if(file===itemPath+'/timeline') return answer({timeline:[]});
        if(file===itemPath && method==='GET') return answer({item:m.item});
        if(file===itemPath && method==='PUT') {
            m.item={...m.item,revision:m.item.revision+1,content:body.content,name:body.name||m.item.name};
            return answer({item:m.item,revision:m.item.revision,validation,
                timeline:{item_id:m.item.id,revision:m.item.revision,card_count:m.item.card_count}});
        }
        if(file===listPath) return answer({shares:m.shares});
        if(file===publish){
            assert.ok(body.request_id);
            assert.equal(body.base_revision,m.item.revision);
            assert.equal(typeof body.is_public,'boolean');
            let link=m.shares.find(l=>l.share_id===body.share_id);
            if (link) {
                assert.equal(body.mode,'update'); assert.equal(body.base_share_revision,link.share_revision);
            } else {
                assert.equal(body.mode,m.shares.length?'new':'create');
                link={ share_id:'Z9Y8X7',share_revision:0,revoked:false };
                m.shares.push(link); m.versions[link.share_id]=[];
            }
            const r=release(link.share_id,link.share_revision+1,m.item.name,m.item.content);
            r.source_revision=m.item.revision;
            m.versions[link.share_id].unshift(r);
            Object.assign(link,row(link.share_id,r,body.is_public));
            return answer({...link,item_id:'stars'});
        }
        if(file==='/api/deck/Old-Key-773/releases') return answer({share_id:'Old-Key-773',name:'舊版潮汐',share_revision:1,
            is_public:false,revoked:false,legacy:true,legacy_deck:[{printingId:'T-113',qty:3,name:'星軌燈'}],releases:[]});
        const code=file.split('/')[3], link=m.shares.find(l=>l.share_id===code.toUpperCase());
        if(!link) return answer({error:'not_found'},404);
        if(file.endsWith('/releases')) return answer({...link,releases:m.versions[link.share_id],legacy:false});
        if(file.endsWith('/revoke')){
            assert.equal(body.base_revision,link.share_revision);
            link.share_revision++; link.revoked=true; link.is_public=false;
            return answer(link);
        }
        throw Error(file);
    };
    return m;
}
let browser;
before(async()=>{browser=await chromium.launch({headless:true,executablePath:process.env.CHROME||'/usr/bin/google-chrome',
    args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking']});});
after(async()=>browser?.close());
const panel=p=>p.locator('#sharing-panel');
const button=(p,name)=>panel(p).getByRole('button',{name,exact:true});
const wait=p=>p.waitForFunction(()=>v.showSaveModal&&!v.shareActivity&&!v.share.busy);
const share=p=>p.evaluate(()=>v.openSaveModal());
const text=p=>panel(p).innerText();
async function fixture(t,width=1440,height=900){
    const m=model();
    const p=await browser.newPage({viewport:{width,height},isMobile:width<600,hasTouch:width<600,serviceWorkers:'block'});
    p.setDefaultTimeout(30000);
    p.on('pageerror',e=>m.errors.push(e.stack));
    p.on('dialog',d=>m.cancel?d.dismiss():d.accept());
    t.after(async()=>{await p.close();assert.deepEqual(m.errors,[]);});
    await p.route('**/*',async route=>{
        try{
            const u=new URL(route.request().url()), file=u.pathname;
            if (u.origin!==origin) throw Error('external request: '+u.origin);
            if(file==='/') return route.fulfill({body:html,contentType:'text/html; charset=utf-8'});
            if(file.startsWith('/static/')) return route.fulfill({path:path.join(__dirname,'../../frontend',file.slice(8))});
            if(file.startsWith('/face/')){
                const i=parseInt(file.slice(6));
                return route.fulfill({contentType:'image/svg+xml',body:`<svg xmlns="http://www.w3.org/2000/svg" width="160" height="224">
                    <rect width="160" height="224" rx="9" fill="hsl(${i*11+185},65%,77%)"/><path d="M5 30h150v85H5z" fill="#2955a4"/>
                    <path d="M5 95l35-32 11 8 31-28 40 33 33-7v45H5" fill="#99f2ec"/><text x="10" y="23">${names[i]}</text></svg>`});
            }
            if(file==='/favicon.ico') return route.fulfill({status:204});
            if(file.startsWith('/api/')) return await m.api(route,file);
            throw Error(file);
        } catch(e) { if(!p.isClosed()) m.errors.push(e.stack); return route.abort().catch(()=>{}); }
    });
    await p.goto(origin);
    await p.waitForFunction(()=>{window.v=document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;return v?.workspaceTree.length;});
    await p.evaluate(async()=>{await v.openDeck(v.workspaceTree[0]);});
    await p.waitForFunction(()=>v.activeDeckTab.workspaceItemId==='stars'&&!v.activeDeckTab.hydrating);
    return {p,m};
}
async function shot(p,file){
    await p.evaluate(()=>document.fonts.ready);
    await panel(p).evaluate(el=>Promise.all(el.getAnimations().map(a=>a.finished)));
    await p.waitForFunction(()=>document.querySelector('.sharing-layer').clientHeight===Math.round(visualViewport.height));
    const problems=await panel(p).evaluate(el=>{
        const scroll=el.querySelector('.sharing-scroll');
        const box=el.getBoundingClientRect();
        return [box.left>=-1 && box.right<=innerWidth+1,box.bottom<=innerHeight+1,scroll.scrollWidth<=scroll.clientWidth+1,
            [...el.querySelectorAll('button')].every(b=>b.offsetHeight>=44)];
    });
    assert.deepEqual(problems,[true,true,true,true],file);
    if(process.env.SHARING_SHOTS) await p.screenshot({path:path.join(process.env.SHARING_SHOTS,file+'.png'),animations:'disabled'});
}

test('Desktop: source, update visibility, frozen preview, historical versions and revoke retry',async t=>{
    const {p,m}=await fixture(t);
    await p.locator('header [title="分享牌組"]').click(); await wait(p);
    assert.ok(await button(p,'請先選擇分享碼').isDisabled());
    await panel(p).getByRole('radio',{name:/A7C2J9/}).check();
    assert.equal(await p.evaluate(()=>v.saveIsPublic),true);
    await panel(p).getByRole('radio',{name:'非公開',exact:true}).check();
    assert.match(await text(p),/原連結會從牌組庫移除/);
    await shot(p,'01-update-1440');
    await button(p,'預覽牌表').click();
    assert.match(await text(p),/17 款 · 60 張/);
    await p.keyboard.press('Escape');
    assert.equal(await p.evaluate(()=>document.activeElement.hasAttribute('data-preview')),true);
    await button(p,'更新 A7C2J9 為非公開').click(); await wait(p);
    const body=m.sent(publish)[0].body;
    assert.deepEqual({...body,request_id:'key'},{mode:'update',share_id:'A7C2J9',base_share_revision:2,base_revision:8,is_public:false,request_id:'key'});
    assert.match(await text(p),/只供你登入/);
    await button(p,'查看版本').click(); await wait(p);
    await p.evaluate(()=>{
        Object.defineProperty(navigator,'clipboard',{value:{writeText:()=>new Promise(resolve=>window.finishCopy=resolve)}});
        window.copy=v.copyShareLink();
    });
    await panel(p).getByRole('combobox').selectOption('A7C2J9-1');
    assert.deepEqual(await p.evaluate(async()=>{
        finishCopy(); return [await window.copy,v.share.copyStatus,v.shareUrl,await v.copyShareLink(),await v.revokeShare(v.share.history)];
    }),[false,'','',false,false]);
    assert.match(await text(p),/未公開的試作/);
    assert.match(await text(p),/沒有獨立分享連結/);
    assert.equal(await panel(p).locator('input[readonly]').count(),0);
    assert.match(await panel(p).locator('li').first().innerText(),/× 4/);
    await shot(p,'02-history-1440');
    await panel(p).getByRole('combobox').selectOption('A7C2J9-3');
    m.cancel=true;
    await button(p,'永久撤回').click(); assert.equal(m.sent(withdraw).length,0);
    m.cancel=false; m.next(withdraw,{lost:true});
    await button(p,'永久撤回').click(); await wait(p);
    assert.doesNotMatch(await text(p),/已永久撤回|複製連結/);
    await button(p,'重試撤回 A7C2J9').click(); await wait(p);
    assert.deepEqual(m.sent(withdraw)[0].body,m.sent(withdraw)[1].body);
    assert.match(await text(p),/已永久撤回/);
    assert.equal(await p.evaluate(()=>v.savedDeckId),'');
    assert.equal(await p.evaluate(()=>v.revokeShare({...v.share.shares[1]})),false);
    await p.keyboard.press('Escape'); await p.keyboard.press('Escape');
    assert.equal(await p.evaluate(()=>document.activeElement.title),'分享牌組');
});

test('Touch: create, read-back only, clipboard failure and no repeated publication',async t=>{
    const {p,m}=await fixture(t,360,720);
    m.shares.length=0;
    await share(p);
    assert.equal(await p.evaluate(()=>v.saveIsPublic),false);
    await panel(p).getByRole('radio',{name:'公開',exact:true}).tap();
    await shot(p,'03-publish-360');
    const response=m.hold(listPath,{status:503});
    await button(p,'建立公開分享碼').tap(); await response.arrived;
    assert.deepEqual(await p.evaluate(()=>[v.savedDeckId,v.shareUrl,v.showShareModal]),['','',false]);
    assert.doesNotMatch(await text(p),/發佈完成|複製/);
    response.release(); await wait(p);
    assert.equal(await p.evaluate(()=>v.submitSaveDeck()),false);
    await shot(p,'04-readback-error-360');
    await button(p,'重新讀取分享紀錄').tap(); await wait(p);
    assert.match(await text(p),/Z9Y8X7/);
    await p.evaluate(()=>Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:()=>Promise.reject(Error('denied'))}}));
    await button(p,'複製連結').tap();
    const manual=p.locator('#sharing-manual'); await manual.waitFor();
    assert.equal(await manual.inputValue(),origin+'/card/Z9Y8X7');
    assert.doesNotMatch(await text(p),/已複製連結/);
    await button(p,'全選').tap();
    assert.ok(await manual.evaluate(el=>el.selectionEnd-el.selectionStart===el.value.length));
    await shot(p,'05-copy-fallback-360');
    await p.evaluate(()=>{navigator.clipboard.writeText=async x=>{window.copied=x;};});
    await button(p,'複製分享碼').tap();
    assert.equal(await p.evaluate(()=>copied),'Z9Y8X7');
    assert.match(await text(p),/已複製分享碼/);
    assert.equal(m.sent(publish).length,1);
});

test('Touch: exact legacy keys, keyboard, changing query invalidates pending reads, access denial',async t=>{
    const {p,m}=await fixture(t,390,844);
    await p.evaluate(()=>v.openShareManagement());
    const input=p.locator('#sharing-code'); await input.waitFor();
    assert.equal(await p.evaluate(()=>document.activeElement.id),'sharing-code');
    await p.setViewportSize({width:390,height:385});
    await input.fill('A7C2J9');
    const pending=m.hold(history);
    await input.press('Enter'); await pending.arrived;
    await input.fill('Old-Key-773'); await input.press('Enter'); await wait(p);
    pending.release();
    assert.match(await text(p),/舊分享碼/);
    assert.match(await text(p),/星軌燈/);
    assert.equal(await panel(p).locator('input[readonly]').count(),0);
    await shot(p,'06-short-viewport-390');
    await p.setViewportSize({width:390,height:844});
    await shot(p,'07-legacy-390');
    await p.evaluate(()=>Object.defineProperty(navigator,'clipboard',{value:undefined}));
    await button(p,'複製分享碼').tap();
    assert.equal(await p.locator('#sharing-manual').inputValue(),'Old-Key-773');
    await input.fill('https://sharing.test/card/A7C2J9');await input.press('Enter');
    assert.match(await text(p),/而非網址/);
    assert.equal(await p.evaluate(()=>v.share.history),null);
    await input.fill('a7C2j9'); await input.press('Enter'); await wait(p);
    assert.match(await text(p),/A7C2J9/);
    await input.fill('MISSING'); await input.press('Enter'); await wait(p);
    assert.match(await text(p),/沒有管理權限/);
    assert.doesNotMatch(await text(p),/試作|極光航線|永久撤回/);
    m.next(history,{status:403});
    await input.fill('A7C2J9'); await input.press('Enter'); await wait(p);
    assert.match(await text(p),/沒有權限/);
    assert.equal(await p.evaluate(()=>v.share.history),null);
    await p.evaluate(()=>v.closeSharing());
    m.item.name='超長牌組名稱'+'XYZ'.repeat(55);
    await p.evaluate(async()=>{await v.reloadDeck(v.activeDeckTab); await v.openSaveModal();});
    await shot(p,'08-long-390');
    for (const width of [280,520]) {
        await p.setViewportSize({width,height:740});
        await p.waitForFunction(()=>document.querySelector('#sharing-panel').getBoundingClientRect().bottom<=innerHeight+1);
        await shot(p,'08-long-'+width);
    }
    await p.evaluate(()=>{v.closeSharing();v.openShareManagement();});
    await p.evaluate(()=>v.readReleases('A7C2J9'));
    m.next(history,{status:401,reply:{error:'account_changed'}});
    await p.evaluate(()=>v.readReleases('A7C2J9'));
    assert.deepEqual(await p.evaluate(()=>[v.sessionExpired,v.share.history,v.savedDeckId]),[true,null,'']);
    assert.doesNotMatch(await text(p),/極光航線|未公開的試作/);
});

test('Lost POST replay cannot resurrect a changed code; late version reads and clipboard never cross sessions',async t=>{
    const {p,m}=await fixture(t);
    await share(p);
    m.next(publish,{lost:true});
    assert.equal(await p.evaluate(()=>{v.share.choice='new';return v.submitSaveDeck();}),false);
    const link=m.shares.at(-1); link.release_id='replaced';
    assert.equal(await p.evaluate(()=>v.submitSaveDeck()),false);
    assert.equal(await p.evaluate(()=>v.showShareModal),false);
    assert.deepEqual(m.sent(publish)[0].body,m.sent(publish)[1].body);
    assert.match(await text(p),/狀態已變更/);
    const original=m.versions.A7C2J9;
    m.next(history,{reply:{...m.shares[0],legacy:false,releases:original.map(r=>({...r,item_id:'other'}))}});
    assert.equal(await p.evaluate(()=>v.readReleases('A7C2J9')),false);
    assert.doesNotMatch(await text(p),/極光航線|試作/);
    await p.evaluate(()=>v.readReleases('A7C2J9'));
    await p.evaluate(()=>{
        Object.defineProperty(navigator,'clipboard',{value:{writeText:()=>new Promise(resolve=>window.finishCopy=resolve)}});
        window.copy=v.copyShareLink();
        v.closeSharing();v.openShareManagement();finishCopy();
    });
    assert.equal(await p.evaluate(()=>window.copy),false);
    assert.equal(await p.evaluate(()=>v.share.copyStatus),'');
    const delayed=m.hold(history);
    await p.evaluate(()=>{window.reading=v.readReleases('A7C2J9');});await delayed.arrived;
    m.owner='b'; await p.evaluate(()=>v.checkAuth());delayed.release();
    assert.equal(await p.evaluate(()=>window.reading),false);
    assert.deepEqual(await p.evaluate(()=>[v.share.history,v.share.shares.length,v.showSaveModal,v.user.id]),[null,0,false,'b']);
});

test('Failed source ACK can only be retried as a save; 422 and forbidden read remove dangerous actions',async t=>{
    const {p,m}=await fixture(t,390,844);
    m.shares.length=0;
    // Arm the lost receipt before editing. Do not race the 2s autosave
    // timer while waiting on Playwright round trips on a loaded CI host.
    m.next(itemPath,{lost:true});
    assert.equal(await p.evaluate(async()=>{
        v.removeCardInstance(v.deck[0].uniqueId);
        v.addToDeck(v.deck[0]);
        await v.openSaveModal();
        return v.submitSaveDeck();
    }),false);
    assert.match(await text(p),/未能確認來源/);
    await button(p,'重試儲存草稿').tap(); await wait(p);
    assert.deepEqual(m.sent(itemPath).filter(c=>c.method==='PUT').map(c=>c.body.request_id),Array(2).fill(m.sent(itemPath).at(-1).body.request_id));
    assert.equal(m.sent(publish).length,0);
    m.next(publish,{status:422,reply:{error:'standard_validation_failed',validation:{...validation,ok:false,violations:[{code:'no_basic_pokemon'}]}}});
    await button(p,'建立非公開分享碼').tap();await wait(p);
    assert.match(await text(p),/沒有基礎寶可夢/);
    assert.equal(m.sent(publish)[0].body.base_revision,9);
    await shot(p,'09-validation-390');
    m.next(listPath,{status:403});
    await p.evaluate(()=>v.readShares(true));
    assert.equal(await p.evaluate(()=>v.submitSaveDeck()),false);
    assert.match(await text(p),/沒有權限/);
    assert.equal(await panel(p).getByRole('radio').count(),0);
});

test('Delayed shares stay bound to the source generation; denied draft save clears all owner controls',async t=>{
    const {p,m}=await fixture(t);
    const delayed=m.hold(listPath);
    await p.evaluate(()=>{window.shares=v.openSaveModal();});
    await delayed.arrived;
    await p.waitForFunction(()=>v.share.slow);
    assert.match(await text(p),/稍後再查/);
    await p.evaluate(()=>v.reloadDeck(v.activeDeckTab));
    delayed.release();
    assert.equal(await p.evaluate(()=>window.shares),false);
    assert.doesNotMatch(await text(p),/A7C2J9/);
    await p.waitForFunction(()=>!v.activeDeckTab.hydrating);
    m.next(itemPath,{status:403});
    await p.evaluate(async()=>{
        v.closeSharing(); v.removeCardInstance(v.deck[0].uniqueId); v.addToDeck(v.deck[0]);
        await v.openSaveModal();
        v.share.choice='new';
    });
    assert.equal(await p.evaluate(()=>v.submitSaveDeck()),false);
    assert.match(await text(p),/沒有權限/);
    assert.doesNotMatch(await text(p),/A7C2J9|複製|版本與連結/);
    assert.equal(m.sent(publish).length,0);
});
