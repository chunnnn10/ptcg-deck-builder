'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules flock -w 600 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_canvas.cjs
// CANVAS_SHOTS: optional output directory. CANVAS_SAMPLE: optional local hub-tailnet-preview/sample.cjs (fictional art).
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');
const root = path.resolve(__dirname, '../../frontend');
const html = name => fs.readFileSync(path.join(root, 'html', name), 'utf8');
const pageSource = html('index.html').replace(/{% include '([^']+)' %}/g, (_, partial) => html(partial));
const origin = 'https://studio-canvas.test';
const sample = process.env.CANVAS_SAMPLE && require(process.env.CANVAS_SAMPLE);
const cards = sample?.cards || ['冰晶龍 ex','冰晶龍','雪原幼龍','潮汐鯨','寒霧鳥','光輝月兔','博士','巡海員','天文研究員','極地探險家','高級球','交換裝置','能量回收','頂尖捕捉器','超級釣竿','糖果','滑板','冰封海灣','基本水能量','冰晶龍 ex'].map((name,i)=>({
    name, printingId:`D${101+i}`, card_id:`D${101+i}`, logical_card_key:'test:'+name, image_url:`/demo/${i}.svg`,
    card_type:i===18?'Energy':i<6 || i===19?'Pokémon':'Trainer', sub_type:i===0 || i===19?'Stage 2':i===1?'Stage 1':i<6?'Basic':i<10?'Supporter':i===16?'Pokémon Tool':i===17?'Stadium':i===18?'Basic Energy':'Item'
}));
const faces = Object.fromEntries(cards.map(row=>[row.printingId,row]));
const lines = [3,3,4,2,2,1,4,3,2,2,4,3,3,1,2,4,2,2,13].map((qty,i)=>({qty, printingId:cards[i].printingId}));
const content = {schemaVersion:2,title:'冰晶龍 ex · 潮汐引擎',format:'standard',lines,unresolved:[]};
const total = data => [...data.lines,...data.unresolved].reduce((sum,r)=>sum+r.qty,0);
const report = data => ({ok:total(data)===60 && !data.unresolved.length, total_cards:total(data), structure_ok:true, format:'standard',
    violations:total(data)===60 ? [] : [{code:'deck_size',total:total(data),expected:60}], warnings:[], unverified_cards:[]});
let browser;
before(async () => { browser = await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome', headless:true,
    args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND']}); });
after(async()=>browser?.close());
async function editor(t, width=1440, cloud=false) {
    const p = await browser.newPage({viewport:{width,height:width===360?740:width===390?844:900}, hasTouch:width<768, isMobile:width<768, serviceWorkers:'block'});
    p.setDefaultTimeout(16000);
    const state = {requests:[], errors:[], owner:cloud?'demo':null, gates:[], item:{id:'one',name:content.title,type:'deck',revision:8,card_count:60,content}};
    state.hold = kind => {
        const {promise,resolve} = Promise.withResolvers();
        const arrived = Promise.withResolvers();
        state.gates.push({kind,promise,arrived});
        return {release:resolve, arrived:arrived.promise};
    };
    p.on('pageerror', e=>state.errors.push(String(e)));
    t.after(async()=>{await p.close();assert.deepEqual(state.errors,[]);});
    await p.route('**/*',async route=>{
        const request = route.request(), url = new URL(request.url()), file = url.pathname;
        const json = data=>route.fulfill({json:{success:true,...data}});
        if (file.startsWith('/various_images/energy/')) return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'});
        if (url.origin===origin) {
            if (file==='/') return route.fulfill({contentType:'text/html; charset=utf-8',body:pageSource});
            if (file.startsWith('/static/')) return route.fulfill({path:path.join(root,file.slice(8))});
            if (file==='/favicon.ico') return route.fulfill({status:204});
            if (file.startsWith('/demo/')) {
                if (state.imageError===file) return route.fulfill({status:503,body:''});
                const i = parseInt(file.slice(6));
                const art = sample?.illustration(i) || `<svg xmlns="http://www.w3.org/2000/svg" width="300" height="420"><rect width="300" height="420" fill="hsl(${i*31},56%,39%)"/><text x="150" y="210" fill="white" font-size="32" text-anchor="middle">${cards[i].name}</text></svg>`;
                return route.fulfill({contentType:'image/svg+xml',body:art});
            }
            const body = request.postDataJSON();
            state.requests.push({file,method:request.method(),body});
            if (file==='/api/auth/user') return json({is_authenticated:!!state.owner,user:state.owner?{id:state.owner,username:'Demo'}:null});
            if (file==='/api/workspace') return json({workspace:[state.item]});
            if (file.endsWith('/timeline')) return json({timeline:[]});
            if (file==='/api/workspace/item/one') {
                const item = state.item;
                if (request.method()==='GET') return json({item});
                if (request.method()==='PUT') {
                    assert.equal(body.base_revision,item.revision);
                    item.content=body.content; item.card_count=total(body.content); item.revision++;
                    return json({item,revision:item.revision,request_id:body.request_id,validation:report(body.content),
                        timeline:{item_id:item.id,revision:item.revision,card_count:item.card_count}});
                }
            }
            if (file==='/api/deck/validate') {
                const i = state.gates.findIndex(g=>g.kind===(body.include_faces?'hydrate':'validate'));
                if (i>=0) {
                    const gate = state.gates.splice(i,1)[0]; gate.arrived.resolve();
                    const data = await gate.promise;
                    if (data==='error') return route.fulfill({status:503,json:{success:false,error:'卡庫暫時未能連線'}});
                    if (data) return json(data);
                }
                return body.include_faces ? json({validation:{},faces}) : json({validation:report(body.content)});
            }
            if (file==='/api/regulation-settings') return json({standard_marks:['H','I','J']});
            if (file==='/api/cards/batch') return route.fulfill({json:body.ids.map(id=>faces[id])});
            if (file==='/api/card/variants/D101') return json({variants:[{...faces.D120,same_rules:true}]});
            if (file==='/api/search') return route.fulfill({json:[faces.D103]});
        }
        state.errors.push(url.href); return route.abort();
    });
    await p.goto(origin);
    await p.waitForFunction(()=>{
        window.v=document.getElementById('app')?.__vue_app__?._container._vnode.component.proxy;
        return v?.authGeneration && v.activeDeckTab && !v.workspaceLoading;
    });
    await p.evaluate(({content,faces})=>{
        window.faces=faces;
        window.openFixture=(title=content.title)=>v.openImportedDeckTab({title,cards:DeckCodec.expand(content).map(c=>faces[c.printingId])});
        window.order=()=>v.deck.map(c=>[c.uniqueId,c.printingId]);
    },{content,faces});
    return {p,state};
}
const shot = async (p,name)=>{
    if (!process.env.CANVAS_SHOTS) return;
    await p.evaluate(()=>document.fonts.ready);
    await p.screenshot({path:path.join(process.env.CANVAS_SHOTS,name+'.png'),animations:'disabled'});
};
const overflow = p=>p.evaluate(()=>[...document.querySelectorAll('.deck-studio,.deck-heading,.deck-metrics,.edit-controls,.canvas-tools,.deck-scroll,.deck-grid,.deck-tile,.pending-form,.canvas-actions')]
    .filter(el=>el.clientWidth>0 && el.scrollWidth-el.clientWidth>2).map(el=>[el.className,el.scrollWidth,el.clientWidth]));
const respond = (p,yes)=>p.once('dialog',d=>yes?d.accept():d.dismiss());
const mode = (p,key)=>p.locator('.canvas-tools .segment button').nth(key);
const tile = (p,n=0)=>p.locator('.tile-open').nth(n);
const history = p=>p.evaluate(()=>[v.historyIndex, v.activeDeckTab.editSeq, v.canvasTotal]);

test('工作區開啟 → 完整統計 → 60 張原位換印刷 → 復原、重做與真正儲存',async t=>{
    const {p,state}=await editor(t,1440,true);
    await p.evaluate(async()=>{ v.openImportedDeckTab({title:'雷電快攻',cards:[faces.D103]});await v.openDeck(v.workspaceTree[0]); });
    await p.waitForFunction(()=>!v.activeDeckTab.hydrating && v.deck.length===60);
    assert.deepEqual(await p.evaluate(()=>[v.stats,v.deckProfile]),[{pokemon:15,trainers:32,energy:13},{'基礎':9,'一階':3,'二階':3,'ACE SPEC':1,'光輝':1}]);
    assert.equal(await p.locator('.deck-scroll .stepper button:last-child:enabled').count(),0);
    await shot(p,'deck-1440');
    for (const w of [280,520,344]) {
        await p.evaluate(w=>{ v.sidePanelWidth=w; },w);
        assert.deepEqual(await overflow(p),[]);
    }
    const ids=await p.evaluate(()=>order());
    const dragon=p.locator('.tile-open[aria-label*="D101"]').nth(1);
    await dragon.focus(); await dragon.press('Enter');
    await p.locator('.variants button').filter({hasText:'D120'}).click();
    await p.getByRole('button',{name:'原位更換印刷'}).click();
    assert.deepEqual(await history(p),[1,1,60]);
    const next=await p.evaluate(()=>order());
    assert.deepEqual(next.map(r=>r[0]),ids.map(r=>r[0]));
    assert.equal(next[1][1],'D120');
    await p.keyboard.press('Control+z'); assert.deepEqual(await p.evaluate(()=>order()),ids);
    await p.keyboard.press('Control+Shift+z'); assert.deepEqual(await p.evaluate(()=>order()),next);
    await p.locator('.deck-studio .save-btn').click();
    await p.waitForFunction(()=>!v.activeDeckTab.dirty);
    assert.equal(state.item.card_count,60);
    assert.equal(state.item.content.lines[1].printingId,'D120');
    assert.ok(state.requests.some(r=>r.method==='PUT' && r.body.request_id));
});

test('鍵盤與卡片選單：方向鍵、空白、刪除確認，切頁隔離及恢復焦點',async t=>{
    const {p}=await editor(t);
    await shot(p,'empty-1440');
    await p.evaluate(()=>{v.addCopies(faces.D103,3);v.addToDeck(faces.D104);});
    await tile(p).focus(); await p.keyboard.press('ArrowRight');
    assert.equal(await tile(p,1).evaluate(el=>el===document.activeElement),true);
    await p.keyboard.press('Space'); await p.keyboard.press('ArrowRight'); await p.keyboard.press('Space');
    assert.equal(await p.locator('.card-selected').count(),2);
    respond(p,false); await p.keyboard.press('Delete');
    assert.deepEqual(await history(p),[2,2,4]);
    respond(p,true); await p.keyboard.press('Delete');
    assert.deepEqual(await history(p),[3,3,2]);
    assert.equal(await p.evaluate(()=>document.activeElement.className),'tile-open');
    await p.keyboard.press('Control+z');
    await tile(p).press('Shift+F10');
    await p.locator('.canvas-menu').waitFor();
    await p.keyboard.press('Escape');
    assert.equal(await p.evaluate(()=>document.activeElement.className),'tile-open');
    await tile(p).click({button:'right'});
    await p.locator('.canvas-menu button').first().click();
    assert.deepEqual(await history(p),[3,5,5]);
    assert.equal(await p.getByTitle('重做',{exact:true}).isDisabled(),true);
    await tile(p).press('Space');
    await p.evaluate(()=>{v.openImportedDeckTab({title:'測試分頁'.repeat(12),cards:[faces.D104]});});
    await p.locator('.tab-open').last().press('Home');
    assert.equal(await p.locator('.card-selected').count(),1);
    await p.keyboard.press('Escape'); await p.keyboard.press('ArrowRight');
    await p.locator('.tab-open').last().press('End');
    assert.equal(await p.evaluate(()=>v.canvasTotal),1);
    respond(p,false); await p.locator('.tab-x').last().click(); assert.equal(await p.locator('.tab-open').count(),2);
    respond(p,true); await p.locator('.tab-x').last().click(); await p.waitForFunction(()=>v.deckTabs.length===1);
    assert.equal(await p.evaluate(()=>document.activeElement.className),'tab-open');
});

for(const width of [360,390]) test(`${width} 觸控：直接選取整疊、減量確認、清單批量、自由模式、過長牌名`,async t=>{
    const {p}=await editor(t,width);
    if(width===360) await shot(p,'empty-360');
    await p.evaluate(()=>{window.openFixture();});
    assert.deepEqual(await overflow(p),[]);
    await shot(p,`deck-${width}`);
    await mode(p,1).tap();
    await p.locator('.canvas-select').tap(); await tile(p).tap();
    assert.equal(await p.evaluate(()=>v.selectedCards.size),4);
    assert.deepEqual(await overflow(p),[]);
    await p.locator('.canvas-tools button').filter({hasText:'逐張選'}).tap();
    await tile(p,2).tap();
    assert.equal(await p.evaluate(()=>v.selectedCards.size),3);
    await shot(p,`select-${width}`);
    respond(p,true); await p.locator('.canvas-danger').tap();
    assert.deepEqual(await history(p),[1,2,57]);
    await p.getByTitle('復原',{exact:true}).tap();
    await mode(p,2).tap();
    const edit=p.locator('.edit-amount').first();
    const input=p.getByLabel('本印刷張數');
    await edit.tap(); await input.fill('6'); await input.press('Enter');
    await p.locator('.amount-form [role=alert]').waitFor();
    await input.fill('2'); respond(p,false); await input.press('Enter');
    assert.deepEqual(await history(p),[0,3,60]);
    respond(p,true); await p.locator('.amount-form .primary').tap();
    assert.deepEqual(await history(p),[1,4,58]);
    await p.locator('.format-toggle button').last().tap();
    await edit.tap(); assert.equal(await input.inputValue(),'2','更改張數後不可重排到另一張卡');
    if(width===360) {
        await p.setViewportSize({width,height:430});
        await input.scrollIntoViewIfNeeded();
        assert.deepEqual(await overflow(p),[]);
    }
    await input.fill('12'); await input.press('Enter');
    if(width===360) await p.setViewportSize({width,height:740});
    assert.deepEqual(await history(p),[3,6,68]);
    await p.getByTitle('復原',{exact:true}).tap(); assert.deepEqual(await history(p),[2,7,58]);
    await p.getByTitle('重做',{exact:true}).tap(); assert.deepEqual(await history(p),[3,8,68]);
    await shot(p,`list-${width}`);
    await p.locator('.format-toggle button').first().tap();
    await p.getByText(/超出標準牌組上限 8 張/).waitFor();
    await p.evaluate(()=>{v.openImportedDeckTab({title:'特長的分頁名稱'.repeat(20),cards:[{...faces.D101,name:'LongText'.repeat(20)}]});});
    assert.deepEqual(await overflow(p),[]);
    respond(p,false); await p.locator('.stepper button').filter({hasText:'remove'}).last().tap();
    assert.equal(await p.evaluate(()=>v.canvasTotal),1);
    await p.locator('.deck-scroll .stepper button:last-child').tap();
    assert.equal(await p.evaluate(()=>v.canvasTotal),2);
    await p.locator('.deck-scroll .stepper button:first-child').tap();
    assert.equal(await p.evaluate(()=>v.canvasTotal),1);
});

test('320px：補面同時自動提示非標準賽制，切頁、移除最後一張、復原及重做不再驗牌',async t=>{
    const {p,state}=await editor(t,320,true);
    const badge=p.getByText('非標準賽制',{exact:true});
    const gate=state.hold('hydrate');
    await p.evaluate(async()=>{await v.openDeck(v.workspaceTree[0]);}); await gate.arrived;
    assert.equal(await p.locator('.deck-studio .verify,.canvas-report').count(),0);
    assert.equal(await p.getByRole('button',{name:/驗證標準賽|重試驗證/}).count(),0);
    assert.equal(await badge.count(),0);
    gate.release({faces,validation:{...report(content),ok:false,rules_version:'ptcg-rules-v1:standard:Q',lines,
        violations:[{code:'rotation',printingId:'D118',marks:['H']}]}});
    await badge.waitFor();
    assert.deepEqual(await history(p),[0,0,60]);
    assert.deepEqual(await overflow(p),[]);
    await p.locator('.deck-scroll').evaluate(el=>{el.scrollTop=el.scrollHeight;});
    assert.ok(await badge.evaluate(el=>{
        const r=el.getBoundingClientRect();
        return r.left>=0 && r.right<=innerWidth && r.top>=0 && r.bottom<=innerHeight &&
            el.clientWidth>=el.scrollWidth && parseFloat(getComputedStyle(el).fontSize)>=13 && !el.closest('button');
    }));
    await p.locator('.tab-open').first().tap(); assert.equal(await badge.count(),0);
    await p.locator('.tab-open').last().tap(); await badge.waitFor();
    const remove=()=>p.evaluate(()=>v.removeCardInstance(v.deck.find(c=>c.printingId==='D118').uniqueId));
    await remove(); assert.equal(await badge.count(),1);
    await remove(); assert.equal(await badge.count(),0);
    await p.getByTitle('復原',{exact:true}).tap(); await badge.waitFor();
    await p.getByTitle('重做',{exact:true}).tap(); assert.equal(await badge.count(),0);
    assert.deepEqual(await history(p),[2,4,58]);
    assert.equal(await p.getByText(/已通過標準賽驗證|未通過標準賽驗證/).count(),0);
    assert.equal(state.requests.filter(r=>r.file==='/api/deck/validate').length,1);
});

test('未解 3 張計入 60 張：精確印刷失敗與重試、配對整行、復原重做、切頁及帳戶更換',async t=>{
    const {p,state}=await editor(t,360);
    await p.evaluate(()=>{
        v.openImportedDeckTab({title:'尚未配對', cards:Array(57).fill(faces.D119),meta:{format:'standard',unresolved:[{name:'待核對原文'.repeat(4),qty:3}]}});
    });
    assert.equal(await p.evaluate(()=>v.canvasTotal),60);
    assert.equal(await p.locator('.stepper button:last-child:enabled').count(),0);
    const start=p.locator('.pending-line .outline').first();
    const input=p.getByLabel('印刷編號',{exact:true});
    await start.tap(); await input.fill('bad'); await input.press('Enter');
    await p.getByText(/找不到這個印刷編號/).waitFor();
    await input.fill('D103'); await input.press('Enter');
    await p.getByText('確認配對 3 張').waitFor();
    assert.deepEqual(await overflow(p),[]);
    await shot(p,'pending-360');
    await p.getByText('確認配對 3 張').tap();
    assert.deepEqual(await p.evaluate(()=>[v.historyIndex,v.canvasTotal,v.deck.length,v.activeDeckTab.meta.unresolved.length,new Set(v.deck.map(c=>c.uniqueId)).size]),[1,60,60,0,60]);
    await p.getByTitle('復原',{exact:true}).tap();
    assert.deepEqual(await p.evaluate(()=>[v.canvasTotal,v.deck.length,v.activeDeckTab.meta.unresolved[0].qty]),[60,57,3]);
    await p.getByTitle('重做',{exact:true}).tap(); assert.equal(await p.evaluate(()=>v.deck.length),60);
    await p.getByTitle('復原',{exact:true}).tap();
    const gate=state.hold('hydrate');
    await start.tap(); await input.fill('D103'); await input.press('Enter'); await gate.arrived;
    await p.evaluate(()=>{const id=v.activeDeckTab.id;v.activateDeckTab(v.deckTabs[0].id);v.activateDeckTab(id);});
    gate.release();
    assert.equal(await p.locator('.pending-form').count(),0);
    assert.equal(await p.evaluate(()=>v.deck.length),57);
    const next=state.hold('hydrate');
    await start.tap(); await input.fill('D103'); await input.press('Enter'); await next.arrived;
    await p.evaluate(async()=>{ await v.setAccount({id:'another'}); }); next.release();
    assert.deepEqual(await p.evaluate(()=>[v.pendingEdit,v.canvasTotal,v.activeDeckTab.editSeq]),[null,0,0]);
    assert.equal(state.requests.filter(r=>r.method==='PUT').length,0);
});

test('慢載入、斷線及重試不改牌；唯讀原文及鎖定不可編輯',async t=>{
    const {p,state}=await editor(t,1440,true);
    const slow=state.hold('hydrate');
    await p.evaluate(async()=>{await v.openDeck(v.workspaceTree[0]);}); await slow.arrived;
    assert.deepEqual(await p.evaluate(()=>[v.stats,v.unknownCount,v.canvasTotal]),[{pokemon:0,trainers:0,energy:0},60,60]);
    assert.equal(await p.locator('.empty-deck').count(),0);
    state.imageError='/demo/2.svg';
    slow.release('error'); await p.getByText('重新核對',{exact:true}).waitFor();
    assert.equal(await p.locator('.format-warning,.canvas-report').count(),0);
    await p.getByText('重新核對',{exact:true}).click();
    await p.waitForFunction(()=>!v.activeDeckTab.hydrating);
    assert.deepEqual(await p.evaluate(()=>[v.stats.trainers,v.unknownCount,v.activeDeckTab.editSeq]),[32,0,0]);
    await p.getByText('重試載入卡圖').waitFor(); state.imageError=null;
    await p.getByText('重試載入卡圖').click();
    await p.locator('.tile-open[aria-label*="D103"] img.art-loaded').first().waitFor();
    await p.evaluate(()=>{v.activeDeckTab.locked=true;});
    await tile(p).press('Space'); await tile(p).press('Delete');
    assert.equal(await p.locator('main [draggable=true],main .stepper').count(),0);
    assert.equal(await p.locator('.verify,.canvas-report,.format-warning').count(),0);
    assert.deepEqual(await history(p),[0,0,60]);
    await p.evaluate(()=>{v.activeDeckTab.locked=false;});
    Object.assign(state.item,{read_only:true,raw_content:'{broken: '+ 'word'.repeat(150), content:null, card_count:null,classification:'damaged_json'});
    await p.locator('.sync-line button').first().click();
    await p.locator('main pre').waitFor();
    assert.equal(await p.locator('main .stepper,main .verify,main .canvas-select,main .empty-deck,main .edit-controls').count(),0);
    assert.deepEqual(await overflow(p),[]);
    assert.equal(state.requests.filter(r=>r.method==='PUT').length,0);
});
