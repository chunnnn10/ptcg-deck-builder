'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules flock -w 600 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_space.cjs
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright-core');
const read = f => fs.readFileSync('frontend/html/' + f, 'utf8');
const markup = read('index.html').replace(/{% include '([^']+)' %}/g, (_, file) => read(file));
const origin = 'https://studio-space.test';
const api = '/api/workspace', item = api + '/item';
const names = ['星夜航線', '晨霧之森', '賽事準備', '春季練習', '月光飛船', '星'.repeat(240), '待核對原文'];
const doc = (qty, id = 'moon') => ({schemaVersion:2, lines:qty ? [{printingId:id, qty}] : [], unresolved:[]});
const n = data => [...data.lines,...data.unresolved].reduce((sum,r) => sum + r.qty, 0);
let browser;
before(async () => {
    browser = await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome',
        args:['--no-sandbox','--disable-background-networking','--disable-dev-shm-usage'], headless:true});
});
after(async () => browser?.close());
const btn = (loc,name) => loc.getByRole('button',{name,exact:true});
const row = (p,i) => p.locator('.workspace-item').filter({has:p.locator(`[title="${names[i]}"]`)});
async function shot(p, file) {
    if (!process.env.SPACE_SHOTS) return;
    await p.evaluate(() => document.fonts.ready);
    await p.screenshot({path:path.join(process.env.SPACE_SHOTS,file+'.png'), animations:'disabled'});
}
async function fit(p) {
    assert.deepEqual(await p.evaluate(() => [...document.querySelectorAll('.ws-space, .tree-scroll, .ws-space .workspace-item, .ws-row, .ws-actions, .modal-panel')]
        .filter(e => e.clientWidth && e.scrollWidth > e.clientWidth+1).map(e => e.className)), []);
}
async function mount(t,width=1440,owner='one') {
    const mobile = width < 768;
    const p = await browser.newPage({isMobile:mobile, hasTouch:mobile, viewport:{width,height:mobile ? 760 : 900},serviceWorkers:'block'});
    const items = {}, writes = [], errors = [], controls = [];
    const store = {owner, items, writes, next(url, options) { controls.push({url,...options}); },
        hold(url, method='GET') {
            const ready = Promise.withResolvers(), gate = Promise.withResolvers();
            this.next(url,{method,ready,gate}); return {ready:ready.promise, release:gate.resolve};
        }};
    function add(id,name,content,parent_id=null) {
        items[id] = {id,name,content,parent_id,type:content ? 'deck':'folder', revision:3,
            updated_at:'2026-12-23T16:20:00Z',card_count:content ? n(content) : 0};
        return items[id];
    }
    add('a',names[0],doc(3)); add('b',names[1],doc(0)); add('f',names[2]); add('g',names[3],null,'f');
    add('c',names[4],doc(2),'g'); add('long',names[5],doc(1),'g');
    Object.assign(add('raw',names[6],doc(0)),{content:null,read_only:true,raw_content:'{unreadable',card_count:null});
    const tree = parent => Object.values(items).filter(x => x.parent_id===parent).map(({content,raw_content,...x}) => ({...x,children:tree(x.id)}));
    p.on('pageerror',e => errors.push(e.stack)); p.on('dialog',d=>d.accept());
    p.setDefaultTimeout(30000);
    t.after(async () => { await p.close(); assert.deepEqual(errors,[]); });
    await p.route('**/*',async route=>{
        const req=route.request(), u=new URL(req.url()), url=u.pathname, method=req.method(), body=req.postDataJSON();
        const json=(data,status=200)=>route.fulfill({json:data,status});
        try {
            if(u.origin!==origin) return route.abort();
            if(url==='/') return route.fulfill({body:markup,contentType:'text/html; charset=utf-8'});
            if(url.startsWith('/static/')) return route.fulfill({path:'frontend/'+url.slice(8)});
            if(url==='/favicon.ico') return route.fulfill({status:204});
            if(req.resourceType()==='image') return route.fulfill({contentType:'image/svg+xml',body:`<svg xmlns="http://www.w3.org/2000/svg" width="280" height="390"><rect width="280" height="390" rx="14" fill="#aaccea"/><path d="M12 12H268V300H12Z" fill="#344f88"/><circle cx="174" cy="116" r="62" fill="#fcdf8b"/><path d="M12 230L87 170L165 245L215 194L268 238V300H12Z" fill="#639fbf"/></svg>`});
            if(url==='/api/auth/user') return json({is_authenticated:!!store.owner,user:{id:store.owner,username:'Demo'}});
            if(url==='/api/deck/validate') return json({success:true,validation:{},faces:{moon:{printingId:'moon',name:'星光號',image_url:'/face/moon.svg',card_type:'Basic Energy'}}});
            assert.ok(url.startsWith(api),url);
            assert.equal(req.headers()['x-workspace-account'],store.owner);
            if(method!=='GET') {assert.ok(body.request_id); writes.push({url,body});}
            const i=controls.findIndex(c=>c.url===url && (c.method||'GET')===method);
            const ctl=i<0?{}:controls.splice(i,1)[0];
            if(ctl.status) return json({success:false},ctl.status);
            const send=async result=>{
                const snapshot=structuredClone({success:true,...result,request_id:body?.request_id});
                if(ctl.gate) {ctl.ready.resolve(); await ctl.gate.promise;}
                if(ctl.wrongContent) snapshot.item.content = doc(snapshot.item.card_count,'other');
                return json(snapshot);
            };
            if(url===api) return send({workspace:store.owner==='one'?tree(null):[]});
            const [id,op]=url.slice(item.length+1).split('/');
            let target=items[id];
            if(url===item && method==='POST') {
                target=add('new'+writes.length,body.name,body.content,body.parent_id); target.revision=1;
            } else if(!target) return json({success:false},404);
            else if(method==='GET') {
                if(op==='timeline') return send({revision:target.revision,timeline:[3,2,1].map(revision=>({item_id:id,id:id+revision,revision,
                    action:['建立','更新牌組','加入 1 張星光號'][revision-1],card_count:revision,created_at:'2026-12-23T16:20:00Z'}))});
                if(op==='delete-preview') return send({base_revision:target.revision,descendant_revisions:{},active_shares:[]});
                return send({item:target});
            } else {
                if(target.revision!==body.base_revision) return json({error:'revision_conflict',current_revision:target.revision},409);
                if(op==='move') target.parent_id=body.parent_id;
                if(body.content) {target.content=body.content; target.card_count=n(body.content);}
                if(body.name) target.name=body.name;
                target.revision++;
            }
            return send({item:target,revision:target.revision,validation:{structure_ok:true,total_cards:target.card_count},
                timeline:{item_id:target.id,revision:target.revision,card_count:target.card_count}});
        } catch(e) { if(!p.isClosed()) errors.push(String(e)); return route.abort().catch(()=>{}); }
    });
    async function ready(){
        await p.waitForFunction(()=>{window.v=document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;return v?.authGeneration && !v.workspaceLoading;});
    }
    await p.goto(origin, {waitUntil:'domcontentloaded'}); await ready();
    const ws=p.locator('.ws-space');
    if(mobile) await p.locator('.tool-rail [title="Workspace"]').tap();
    return {p,ws,d:p.getByRole('dialog'),store,reload:async()=>{await p.reload({waitUntil:'domcontentloaded'});await ready();}};
}

test('雲端：深層搜尋、路徑、排序、鍵盤選單與移動；空牌組與唯讀不混淆',async t=>{
    const {p,ws,d,store}=await mount(t);
    await row(p,0).click(); await p.waitForFunction(()=>v.deck.length===3 && !v.activeDeckTab.hydrating);
    await row(p,2).press('ArrowRight'); await row(p,2).press('ArrowRight'); assert.ok(await row(p,3).evaluate(el=>el===document.activeElement)); await row(p,3).press('Enter');
    await fit(p); await shot(p,'desktop-1440');
    await p.evaluate(()=>{v.resizeSidePanel(-120);}); await fit(p);
    await p.evaluate(()=>{v.resizeSidePanel(300);}); await fit(p);
    const search=ws.getByLabel('尋找工作區文件');
    await search.fill('月光'); assert.match(await ws.innerText(),/賽事準備 ／ 春季練習/);
    await ws.locator('.ws-document').click(); await p.waitForFunction(()=>v.currentItem?.id==='c');
    await search.fill('不存在'); await ws.getByText('找不到相符的項目').waitFor();
    await search.press('Escape'); assert.equal(await search.inputValue(),'');
    await ws.getByLabel('排列方式').selectOption('name');
    const menu=btn(row(p,2),'項目選單'); await menu.focus(); await menu.press('Enter');
    assert.ok(await btn(d,'移動至…').isDisabled(),'cannot move root folder into its child');
    await p.keyboard.press('Escape'); assert.ok(await menu.evaluate(el=>el===document.activeElement));
    await btn(row(p,0),'項目選單').click(); await btn(d,'移動至…').click();
    await d.getByRole('combobox').selectOption('g'); await btn(d,'移動').click(); await d.waitFor({state:'hidden'});
    assert.equal(store.items.a.parent_id,'g'); assert.equal(store.writes.length,1);
    assert.equal(await p.evaluate(()=>v.moveItem('f','g')),false);
    await row(p,1).click(); await p.waitForFunction(()=>v.currentItem?.id==='b');
    assert.equal(await p.evaluate(()=>v.activeDeckTab.readOnly),false);
    await row(p,6).click(); await p.waitForFunction(()=>v.activeDeckTab.readOnly);
    assert.equal(await p.evaluate(()=>v.moveItem('raw','f')),false);
    assert.equal(await p.evaluate(()=>v.deleteItem(v.currentItem)),false);
    await btn(row(p,6),'項目選單').click(); assert.equal(await btn(d,'刪除…').count(),0);
    assert.equal(store.writes.length,1);
});

test('409：對比版本、拒絕變更中的雲端、儲存空間不足不取代、備份可再開',async t=>{
    const {p,ws,d,store,reload}=await mount(t);
    await row(p,0).click(); await p.waitForFunction(()=>v.currentItem?.id==='a');
    Object.assign(store.items.a,{revision:5,content:doc(7),card_count:7});
    await p.evaluate(async()=>{v.addToDeck(v.deck[0]);await v.saveCurrentDeck();});
    await btn(ws,'處理衝突').click(); await btn(d,'採用雲端版本').waitFor();
    assert.match(await d.innerText(),/4 張 · 基於 v3/);assert.match(await d.innerText(),/7 張 · v5/);
    await shot(p,'conflict-1440');
    store.items.a.revision++;
    await btn(d,'採用雲端版本').click(); await d.getByText(/版本又有變更/).waitFor();
    assert.equal(await p.evaluate(()=>v.deck.length),4);
    await btn(d,'重新核對').click();
    await p.evaluate(()=>{window.original=Storage.prototype.setItem;Storage.prototype.setItem=function(){throw Error('full');};});
    await btn(d,'採用雲端版本').click(); await d.getByText(/未能建立本機備份/).waitFor();
    assert.equal(await p.evaluate(()=>v.activeDeckTab.dirty),true);
    await p.evaluate(()=>{Storage.prototype.setItem=original;});
    await btn(d,'重新核對').click(); await btn(d,'採用雲端版本').click(); await d.waitFor({state:'hidden'});
    assert.deepEqual(await p.evaluate(()=>[v.deck.length,v.activeDeckTab.dirty,v.localDrafts.length]),[7,false,1]);
    await reload(); await ws.locator('.ws-views button').filter({hasText:'本機'}).click();
    await ws.locator('.ws-document').filter({hasText:'本機備份'}).click();
    assert.deepEqual(await p.evaluate(()=>[v.deck.length,v.activeDeckTab.dirty,v.currentItem]),[4,true,null]);
    assert.equal(store.writes.length,1);
});

test('重開、最近、本機：同一文件另開草稿不會破壞原備份，副本保留未配對行，錯誤 ACK 不清檔',async t=>{
    const {p,ws,d,store,reload}=await mount(t);
    store.items.a.content.unresolved=[{name:'待核對',qty:2}];store.items.a.card_count=5;
    await row(p,0).click(); await p.waitForFunction(()=>v.currentItem?.id==='a');
    store.next(item+'/a',{method:'PUT',status:403});
    await p.evaluate(async()=>{v.addToDeck(v.deck[0]);await v.saveCurrentDeck();await v.closeCurrent();});
    const id=await p.evaluate(()=>v.localDrafts[0].draftId);
    await btn(ws,'最近').click(); assert.match(await ws.locator('.ws-document').first().innerText(),/未同步/); await ws.locator('.ws-document').filter({hasText:'我的雲端'}).click(); await p.waitForFunction(()=>v.currentItem?.id==='a');
    await ws.locator('.ws-views button').filter({hasText:'本機'}).click();
    await ws.locator('.ws-document').first().click();
    assert.deepEqual(await p.evaluate(()=>[v.localDrafts[0].draftId,v.currentItem,v.tabCount(v.activeDeckTab)]),[id,null,6]);
    await btn(ws,'儲存至雲端').click(); await d.getByRole('combobox').selectOption('g');
    store.next(item,{method:'POST',wrongContent:true});await btn(d,'儲存至雲端').click();await btn(d,'原要求重試').waitFor();
    assert.equal(await p.evaluate(()=>v.activeDeckTab.dirty),true);
    await btn(d,'取消').click();await reload();
    assert.equal(await p.evaluate(()=>v.localDrafts.some(r=>!!r.item && r.error.status===403)),true);
    assert.equal(await p.evaluate(()=>v.tabCount(v.activeDeckTab)),6);
    assert.deepEqual(store.writes[1].body.content.unresolved,[{name:'待核對',qty:2}]);
    assert.equal(store.writes[1].body.parent_id,'g');
});

test('慢回應：編輯、取消、切戶及舊清單皆不能取代目前文件；刪除預覽不能釋放別人的鎖',async t=>{
    const {p,ws,store}=await mount(t);
    let held=store.hold(item+'/a');await row(p,0).click();await held.ready;
    await btn(ws,'取消').click();held.release();await p.waitForFunction(()=>!v.wsOpening);
    held=store.hold(item+'/b');await row(p,1).click();await held.ready;
    await p.evaluate(()=>v.addToDeck({printingId:'moon'}));held.release();
    await p.evaluate(()=>v.loadWorkspace());assert.equal(await p.evaluate(()=>v.currentItem),null);
    await row(p,0).click();await p.waitForFunction(()=>v.currentItem?.id==='a');
    held=store.hold(api);await p.evaluate(()=>{window.oldTree=v.loadWorkspace();});await held.ready;
    await p.evaluate(async()=>{v.addToDeck(v.deck[0]);await v.saveCurrentDeck();});held.release();
    assert.equal(await p.evaluate(()=>oldTree),false);
    assert.equal(await p.evaluate(()=>v.workspaceTree[0].revision),4);
    assert.equal(await p.evaluate(async()=>{v.activeDeckTab.locked=true; await v.deleteItem(v.currentItem);return v.activeDeckTab.locked;}),true);
    await p.evaluate(()=>{v.activeDeckTab.locked=false;});
    held=store.hold(item+'/b');await p.evaluate(()=>{window.opening=v.openDeck(v.workspaceTree[1]);});await held.ready;
    store.owner='two';await p.evaluate(()=>v.setAccount({id:'two'}));held.release();
    assert.equal(await p.evaluate(()=>opening),null);
    assert.deepEqual(await p.evaluate(()=>[v.workspaceTree.length,v.localDrafts.length,v.wsRows.length,v.deck.length,v.wsQuery]),[0,0,0,0,'']);
    await ws.getByText('雲端未有文件').waitFor();
});

for(const width of [360,390]) test(`${width} 觸控、長名稱、另存位置、焦點、手機鍵盤高度`,async t=>{
    const {p,ws,d,store}=await mount(t,width);
    await row(p,2).tap(); await row(p,3).tap(); await fit(p); await shot(p,'mobile-'+width);
    await btn(row(p,5),'項目選單').tap();await btn(d,'另存副本').tap();await d.getByRole('textbox').waitFor();
    await fit(p);await shot(p,'copy-'+width);
    assert.equal(await d.getByRole('textbox').evaluate(el=>el===document.activeElement),true);
    await p.setViewportSize({width,height:380});await d.getByRole('textbox').fill('   ');await d.getByRole('textbox').press('Enter');
    await d.getByRole('alert').waitFor();assert.equal(store.writes.length,0);
    await d.getByRole('textbox').fill('副本');await d.getByRole('combobox').selectOption('f');await fit(p);
    await btn(d,'建立副本').tap(); await d.waitFor({state:'hidden'});
    await p.waitForFunction(()=>v.activeDeckTab.title==='副本');
    assert.equal(store.writes[0].body.parent_id,'f');
    assert.equal(await ws.isVisible(),false);assert.equal(await p.evaluate(()=>v.deckTabs.filter(t=>t.workspaceItemId).length),2);
});

test('訪客空清單、命名及重新載入不觸發雲端要求',async t=>{
    const {p,ws,d,store,reload}=await mount(t,390,null);
    await ws.getByText('未有本機草稿').waitFor();await ws.locator('.ws-empty button').tap();
    await d.getByRole('textbox').fill('本機測試');await btn(d,'建立草稿').tap();await d.waitFor({state:'hidden'});
    await reload();assert.equal(await p.evaluate(()=>v.activeDeckTab.title),'本機測試');assert.equal(store.writes.length,0);
});
