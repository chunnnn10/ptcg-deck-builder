'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules flock -w 900 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_coach.cjs
const {test,before,after} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');
const html = name => fs.readFileSync('frontend/html/'+name, 'utf8');
const index = html('index.html').replace(/{% include '([^']+)' %}/g, (_,file) => html(file));
const origin = 'https://coach.test';
// Optional locally provided fictional art, never required for a test run.
const art = process.env.COACH_SAMPLE && require(process.env.COACH_SAMPLE);
const names = '冰晶龍 星帆鳥 雪原幼龍 潮汐鯨 寒霧鳥 月兔 天文博士 巡海員 研究員 探險者 高空球 交換裝置 回收筒 捕捉器 釣竿 糖果 滑板 海灣 基本水能量'.split(' ');
const cards = art?.cards || names.map((name,i) => ({name,printingId:`D${i+101}`,image_url:`/demo/${i}.svg`,
    card_type:i===18?'Energy':i<6?'Pokémon':'Trainer',sub_type:i===18?'Basic Energy':i<6?'Basic':'Item',description:'星海卡文'}));
const demo = art?.illustration || (i=>`<svg xmlns="http://www.w3.org/2000/svg" width="240" height="336"><rect width="100%" height="100%" fill="teal"/><text x="30" y="60" fill="white">${i}</text></svg>`);
const qty = [3,3,4,2,2,1,4,3,2,2,4,3,3,1,2,4,2,2,13];
const shot = async (p,name) => {
    if (!process.env.COACH_OUT) return;
    await p.waitForTimeout(310);
    await p.screenshot({path:path.join(process.env.COACH_OUT,`${name}.png`), animations:'disabled'});
};
const btn = (p,name)=>p.locator('.coach').getByRole('button',{name,exact:true});
const dialog = p=>p.locator('.coach [role=dialog]');
const state = p=>p.evaluate(()=>[v.activeDeckTab.id,v.activeDeckTab.editSeq,v.historyIndex,v.deck.map(c=>c.uniqueId)]);
let browser;
before(async()=>{browser=await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome',headless:true,
    args:['--no-sandbox','--disable-background-networking','--disable-dev-shm-usage','--host-resolver-rules=MAP * ~NOTFOUND']});});
after(async()=>browser?.close());
async function mount(t,width=1440,status=200) {
    const mobile = width<768;
    const p=await browser.newPage({isMobile:mobile,hasTouch:mobile,viewport:{width,height:mobile?760:900},serviceWorkers:'block'});
    p.setDefaultTimeout(20000);
    const errors=[];
    p.on('pageerror',e=>{errors.push(e.message); console.error(e.message);});
    t.after(async()=>{await p.close(); assert.deepEqual(errors,[]);});
    await p.route('**/*',route=>{
        const u=new URL(route.request().url()),file=u.pathname;
        if(u.origin===origin){
            if(file==='/')return route.fulfill({body:index,contentType:'text/html; charset=utf-8'});
            if(file.startsWith('/static/'))return route.fulfill({path:'frontend/'+file.slice(8)});
            if(file==='/favicon.ico')return route.fulfill({status:204});
            if(file==='/api/auth/user')return route.fulfill({json:{success:true,is_authenticated:true,
                user:{id:'account-test',username:'離線測試',ai_enabled:true}}});
            if(file==='/api/workspace')return route.fulfill({json:{success:true,workspace:[]}});
            const match=file.match(/^\/demo\/(\d+)\.svg$/);
            if(match)return route.fulfill({body:demo(+match[1]),contentType:'image/svg+xml'});
        }
        errors.push(route.request().url()); return route.abort();
    });
    await p.goto(origin,{waitUntil:'domcontentloaded',timeout:60000});
    await p.waitForFunction(()=>{
        window.v=document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return v?.authGeneration && v.activeDeckTab && !v.workspaceLoading;
    });
    await p.evaluate(({cards,qty,status})=>{
        window.calls=[]; window.waits={}; window.hold=url=>{waits[url]={};}; window.cards=cards;
        window.faces=Object.fromEntries(cards.map(c=>[c.printingId,c]));
        window.rule='standard:HIJ'; window.health=status;
        window.actions=[{type:'remove',printingId:'D105',qty:1},{type:'add',printingId:'D104',qty:1}];
        window.openDeck=(title='冰晶龍 ex · 潮汐引擎',missing=false)=>v.openImportedDeckTab({title,
            cards:cards.slice(0,qty.length).flatMap((c,i)=>Array(missing&&i===3?0:qty[i]).fill(c)),
            meta:{format:'standard',sourceRef:{private:'never-send'}, unresolved:missing?[{name:'待核の原文',set_code:'TEST',qty:2}]:[]}});
        window.fetch=async(url,opts={})=>{
            const body=opts.body?JSON.parse(opts.body):null;
            calls.push({url,body,account:opts.headers?.['X-Workspace-Account']});
            if(waits[url] && (url!=='/api/deck/validate'||body.include_faces))await new Promise(resolve=>{const gate=waits[url]; gate.signal=opts.signal; gate.release=()=>{delete waits[url];resolve();};});
            const ok=obj=>Response.json({success:true,...obj});
            if(url==='/api/auth/user')return ok({is_authenticated:!!window.nextAccount,user:window.nextAccount});
            if(url==='/api/workspace')return ok({workspace:[]});
            if(url==='/api/regulation-settings')return ok({standard_marks:['H','I','J']});
            if(url==='/api/ai/health')return health===200 ? ok({configured:!window.missingModel,model:'offline',provider:'test',chat_host:'synthetic.invalid'}) : new Response('',{status:health});
            if(url==='/api/deck/validate'){
                if(window.badResponse)return new Response('offline',{status:503});
                if(body.include_faces)return ok({faces,validation:{}});
                const {lines,unresolved}=body.content, total=[...lines,...unresolved].reduce((s,l)=>s+l.qty,0);
                const violations=window.violations || (total===60?[]:[{code:'deck_size',total,expected:60}]);
                const unverified_cards=unresolved.map(r=>({...r,reason:'unresolved_card'}));
                return ok({validation:{structure_ok:true, total_cards:total, format:'standard', rules_version:rule,
                    lines:lines.map(r=>({...r,copyLimitKey:r.printingId==='D101'||r.printingId==='D102'?'a':r.printingId})),
                    violations,unverified_cards,warnings:[],ok:!violations.length&&!unverified_cards.length}});
            }
            if(url.startsWith('/api/search?'))return Response.json([faces.D104]);
            if(url==='/api/ai/chat/jobs')return ok({job_id:'test-job'});
            if(url==='/api/ai/chat/jobs/test-job'){
                if(window.failPoll){window.failPoll=false;return new Response('offline',{status:502});}
                return ok({job_id:'test-job',status:'finished',result:{success:true,answer:'建議讓起手更容易見到潮汐鯨，代價是少一張寒霧鳥。',deck_actions:actions,
                    decklists:window.recommendations,
                    cards:[{printingId:'D104',name:'錯名',image_url:'https://never-fetch.invalid/test'}]}});
            }
            if(url==='/api/ai/chat/stream'){
                const encoder=new TextEncoder();
                const bytes=encoder.encode('event: delta\r\ndata: {"content":"測試回覆。"}\r\n\r\n');
                const body=new ReadableStream({start(control){
                    window.stream=control;
                    for(const b of bytes)control.enqueue(Uint8Array.of(b));
                    if(window.hang)return;
                    if(!window.truncated)control.enqueue(encoder.encode('event: done\ndata: {"success":true}\n\n'));
                    control.close();
                }});
                return new Response(body,{headers:{'Content-Type':'text/event-stream'}});
            }
            throw Error('Unexpected: '+url);
        };
    },{cards,qty,status});
    await openChat(p);
    return p;
}
async function openChat(p){
    await p.locator('.tool-rail [title="AI 對話"]').click();
    await p.waitForFunction(()=>v.aiHealth && !v.aiHealth.loading);
    await p.locator('.coach').getByRole('heading',{name:'AI 對話',exact:true}).waitFor();
    assert.equal(await p.locator('.coach nav,.coach [role=tab],.coach [role=tablist]').count(),0);
    assert.equal(await btn(p,'AI 對話').count(),0);
    assert.doesNotMatch(await p.locator('.coach').innerText(),/驗牌|試換|指定換入/);
}
async function citeCurrent(p){
    await btn(p,'引用分頁').click();await p.locator('.coach-picker button').filter({hasText:'（本頁）'}).click();
}
async function propose(p){
    await p.getByLabel('深入分析').check();await citeCurrent(p);
    await send(p,'比較我選的牌');await approve(p);await btn(p,'核對換牌差異').waitFor();
}
async function preview(p){
    await btn(p,'核對換牌差異').click();
    await btn(p,'開副本試').waitFor().catch(async err=>{console.error(await p.locator('.coach').innerText());throw err;});
}
async function send(p,text){await p.locator('#ai-input').fill(text);await btn(p,'預覽傳送內容').click();}
const approve=p=>btn(p,'同意並傳送這一次').click();
const waitGate=(p,url)=>p.waitForFunction(url=>!!waits[url]?.release,url);
const noOverflow=p=>p.evaluate(()=>[...document.querySelectorAll('.coach,.coach-scroll,.coach-compose,.coach-layer,.coach .modal-panel')].every(e=>!e.clientWidth || e.scrollWidth<=e.clientWidth+1));

test('唯讀只開獨立推薦副本；半形日文按 Enter 不能繞過跨語同意',async t=>{
    const p=await mount(t);
    await p.evaluate(()=>{
        window.original=openDeck('唯讀原副');original.readOnly=true;original.rawContent='不可傳送原文';
        window.recommendations=[{name:'獨立推薦',cards:[{printingId:'D101',qty:1},{printingId:'D119',qty:59}]}];
    });
    const before=await state(p);
    await btn(p,'引用卡牌').click();const input=dialog(p).getByLabel('搜尋卡庫',{exact:true});
    await input.fill('ﾃｽﾄ');await input.press('Enter');await btn(p,'同意這次跨語搜尋').waitFor();
    assert.equal(await p.evaluate(()=>calls.some(c=>c.url.includes('/search?'))),false);
    await btn(p,'取消').click();await p.getByLabel('深入分析').check();await send(p,'推薦整副');await approve(p);
    await p.locator('.coach-turn summary').filter({hasText:'獨立推薦'}).click();await btn(p,'核對並開新分頁').click();
    await btn(p,'開副本試').waitFor();assert.deepEqual(await state(p),before);
    assert.equal(await btn(p,'採用到原副…').count(),0);await btn(p,'開副本試').click();
    await dialog(p).waitFor({state:'hidden'});
    assert.deepEqual(await p.evaluate(()=>[v.activeDeckTab.source,v.activeDeckTab.workspaceItemId,v.deck.length,original.readOnly,original.rawContent]),
        ['ai',null,60,true,'不可傳送原文']);
    assert.doesNotMatch(await p.evaluate(()=>JSON.stringify(calls)),/不可傳送原文|唯讀原副/);
    await p.evaluate(()=>{v.activateDeckTab(original.id);});assert.deepEqual(await state(p),before);
});

test('只接收本頁畫布的一次性拖放引用，不可重播或偽造',async t=>{
    const p=await mount(t);await p.evaluate(()=>{openDeck();});
    const before=await state(p);
    await p.evaluate(()=>{
        const dataTransfer=new DataTransfer();
        v.handleDragStart({dataTransfer},v.deck[0],'deck');
        window.dropToken=dataTransfer.getData('application/json');
        document.querySelector('#coach-panel').dispatchEvent(new DragEvent('drop',{dataTransfer}));
    });
    await btn(p,'移除卡牌引用').click();
    await p.evaluate(()=>{
        for(const token of [window.dropToken,JSON.stringify({source:'deck',card:v.deck[0]})]){
            const dataTransfer=new DataTransfer();dataTransfer.setData('application/json',token);
            document.querySelector('#coach-panel').dispatchEvent(new DragEvent('drop',{dataTransfer}));
        }
    });
    assert.equal(await btn(p,'移除卡牌引用').count(),0);
    assert.deepEqual(await state(p),before);
});

test('直接進入對話；引用卡牌可移除，58 + 待核 2 不補位、不傳原文、不套用',async t=>{
    const p=await mount(t);
    await p.locator('#ai-input').waitFor();
    await p.evaluate(()=>{openDeck(undefined,true);});
    const before=await state(p);
    assert.match(await p.locator('.coach-source').innerText(),/60 張[\s\S]*已配對 58[\s\S]*待核 2/);
    await shot(p,'1440-pending');
    await btn(p,'引用卡牌').click();
    await dialog(p).locator('.coach-pick').filter({hasText:'D105'}).getByRole('button',{name:'選擇'}).click();
    await btn(p,'移除卡牌引用').click();
    await btn(p,'引用卡牌').click();await dialog(p).getByLabel('搜尋卡庫',{exact:true}).fill('D104');
    await dialog(p).getByRole('button',{name:'搜尋',exact:true}).click();
    await dialog(p).getByText(/卡庫結果/).waitFor();await btn(p,'選擇').click();
    await p.getByLabel('深入分析').check();await citeCurrent(p);await send(p,'建議換牌');
    await dialog(p).locator('summary').click();
    assert.match(await dialog(p).innerText(),/未配對 1.*× 2/);
    assert.doesNotMatch(await dialog(p).innerText(),/待核の原文/);
    assert.equal(await p.evaluate(()=>calls.some(c=>c.url.includes('/chat/'))),false);
    await approve(p);await btn(p,'核對換牌差異').click();
    await p.locator('.coach [role=alert]').filter({hasText:'待核行已計入總數'}).waitFor();
    const sent=await p.evaluate(()=>calls.find(c=>c.url.endsWith('/jobs')).body.context);
    assert.deepEqual(sent.referenced_cards,[{printingId:'D104',name:cards[3].name}]);
    assert.deepEqual(sent.deck.unresolved,[{name:'未配對 1',qty:2}]);
    assert.doesNotMatch(JSON.stringify(sent),/待核の原文|never-send|image_url|uniqueId|TEST/);
    assert.deepEqual(await state(p),before);assert.ok(await noOverflow(p));
});

test('聊天換牌：機會差、Esc 焦點、取消、規則改版重驗、原副確認一次提交及一次復原',async t=>{
    const p=await mount(t);
    await p.evaluate(()=>{openDeck();}); const before=await state(p);
    await propose(p);await preview(p);
    assert.match(await dialog(p).innerText(),/22.15% → 31.54%（\+9.40/);
    await shot(p,'1440-proposal');
    await p.keyboard.press('Escape');await dialog(p).waitFor({state:'hidden'});
    assert.equal(await p.evaluate(()=>document.activeElement.innerText),'核對換牌差異');
    assert.deepEqual(await state(p),before);
    await preview(p);await btn(p,'引用換牌數據再問').click();
    assert.match(await p.getByLabel('引述內容，可修改').inputValue(),/22.15% → 31.54%/);
    assert.equal(await btn(p,'移除分頁引用').count(),0);
    await btn(p,'移除引述內容').click();await p.locator('#ai-input').fill('');
    await preview(p);await btn(p,'採用到原副…').click();
    assert.equal(await p.evaluate(()=>document.activeElement.id),'coach-confirm');
    await p.evaluate(()=>{rule='standard:IJ';});
    await btn(p,'確認套用到原副').click();await p.getByText(/卡面或規則有更新/).waitFor();
    assert.deepEqual(await state(p),before);
    await btn(p,'採用到原副…').click();await btn(p,'確認套用到原副').click();
    await btn(p,'復原換牌').waitFor();await btn(p,'已套用').waitFor();
    assert.equal(await p.evaluate(()=>document.activeElement.id),'coach-notice');
    assert.deepEqual(await p.evaluate(()=>[v.historyIndex,v.activeDeckTab.editSeq,v.deck.filter(c=>c.printingId==='D104').length]),[1,2,3]);
    await btn(p,'復原換牌').click();await btn(p,'已復原').waitFor();
    assert.deepEqual((await state(p))[3],before[3]);
    assert.equal(await btn(p,'復原換牌').count(),0);
    assert.equal(await p.evaluate(()=>calls.filter(c=>c.url.endsWith('/jobs')).length),1);
    assert.equal(await p.locator('#ai-input').isVisible(),true);
});

test('串流：逐位元組、取消同意、零預設牌表、明選引述、移除分頁、截斷重試必須再同意',async t=>{
    const p=await mount(t,390);
    await p.evaluate(()=>{openDeck('秘密分頁');});
    await p.setViewportSize({width:390,height:430});
    const input=p.locator('#ai-input');await input.tap();await input.fill('組字中');
    await input.dispatchEvent('keydown',{key:'Enter',isComposing:true,bubbles:true});
    assert.equal(await dialog(p).count(),0);
    const box=await input.boundingBox();assert.ok(box.y>=0 && box.y+box.height<=431);
    await p.setViewportSize({width:390,height:760});
    await citeCurrent(p);await btn(p,'移除分頁引用').click();
    await send(p,'@tab:秘密分頁 這個字串不是授權');
    assert.equal(await p.evaluate(()=>calls.some(c=>c.url.includes('/chat/'))),false);
    await btn(p,'取消').click();assert.equal(await p.evaluate(()=>calls.some(c=>c.url.includes('/chat/'))),false);
    await send(p,'怎樣選核心卡？');await approve(p);await btn(p,'引用回覆').waitFor();
    assert.match(await p.locator('.ai-md').innerText(),/測試回覆/);
    const body=await p.evaluate(()=>calls.find(c=>c.url.endsWith('/stream')).body);
    assert.equal(body.messages[0].content,'怎樣選核心卡？');
    assert.equal(await p.evaluate(()=>calls.find(c=>c.url.endsWith('/stream')).account),'account-test');
    assert.doesNotMatch(JSON.stringify(body),/never-send|D101|秘密分頁|workspace|deck|uniqueId/);
    await btn(p,'引用回覆').click();await p.evaluate(()=>{window.truncated=true;});
    await send(p,'補充一下');await shot(p,'390-consent');await approve(p);
    await btn(p,'重試').waitFor();assert.equal(await p.locator('.ai-md').count(),1);
    await btn(p,'重試').click();assert.match(await dialog(p).innerText(),/引述：測試回覆/);
    assert.equal(await p.evaluate(()=>calls.filter(c=>c.url.endsWith('/stream')).length),2);
    await p.evaluate(()=>{window.truncated=false;});await approve(p);await p.waitForFunction(()=>v.aiMessages.length===6);
    assert.equal(await p.locator('.ai-md').count(),2);
    assert.ok(await noOverflow(p));
});

test('深入分析：只重試 GET，假卡圖不載入，提案複驗前無改動；儲存 ACK 隔離舊預覽',async t=>{
    const p=await mount(t);
    await p.evaluate(()=>{openDeck('私密分頁');window.failPoll=true;});
    const before=await state(p);await propose(p);
    const jobs=await p.evaluate(()=>calls.filter(c=>c.url.endsWith('/jobs')));
    assert.equal(jobs.length,1); assert.ok(jobs[0].body.context.deck.lines.length);
    assert.doesNotMatch(JSON.stringify(jobs),/image_url|私密分頁|never-send|uniqueId|workspace_item_id/);
    await shot(p,'1440-analysis');
    await p.locator('.coach-turn summary').filter({hasText:'參考卡牌'}).click();
    await p.locator('.coach-turn .coach-item').filter({hasText:'D104'}).click();
    await dialog(p).getByText(cards[3].name+' · D104',{exact:true}).waitFor();
    assert.doesNotMatch(await dialog(p).innerText(),/錯名|選作換入牌|試加 1 張/);
    await btn(p,'關閉').click();await preview(p);
    assert.doesNotMatch(await dialog(p).innerText(),/錯名/);
    assert.deepEqual(await state(p),before);
    await p.evaluate(()=>{v.activeDeckTab.baseRevision++;});
    await dialog(p).waitFor({state:'hidden'});assert.equal(await btn(p,'核對換牌差異').count(),0);
    assert.deepEqual(await state(p),before);
});

test('未引用本副不能採用建議；明選卡面後可預覽第 60 張，取消不改牌',async t=>{
    const p=await mount(t);
    await p.evaluate(()=>{openDeck();v.removeCardInstance(v.deck.find(c=>c.printingId==='D105').uniqueId);});
    const before=await state(p);
    await p.getByLabel('深入分析').check();await send(p,'建議修改');await approve(p);
    await p.locator('.coach-proposal').filter({hasText:'未引用本副'}).waitFor();
    assert.equal(await btn(p,'核對換牌差異').count(),0);
    await btn(p,'清除這頁的對話').click();await propose(p);
    await p.locator('.coach-turn summary').filter({hasText:'參考卡牌'}).click();
    await p.locator('.coach-turn .coach-item').filter({hasText:'D104'}).click();await btn(p,'試加 1 張').click();
    await btn(p,'採用到原副…').waitFor();assert.match(await dialog(p).innerText(),/59 → 60 張/);
    await btn(p,'取消').click();assert.deepEqual(await state(p),before);
});

test('停止串流、換頁、切帳、清空、遲到的審核不得再寫入', async t=>{
    const p=await mount(t); await p.evaluate(()=>{window.a=openDeck('A');window.hang=true;});
    await send(p,'只問一次');await approve(p);await p.waitForFunction(()=>v.aiPartial.length>0);
    await btn(p,'停止等候').click();assert.equal(await p.evaluate(()=>document.activeElement.id),'ai-input');
    assert.deepEqual(await p.evaluate(()=>[v.aiLoading,v.aiPartial,v.aiMessages.at(-1).cancelled]),[false,'',true]);
    const url='/api/ai/chat/stream';
    await p.evaluate(url=>{hold(url);window.hang=false;},url);await send(p,'不准跨頁');await approve(p);await waitGate(p,url);
    await p.evaluate(url=>{openDeck('B');waits[url].release();},url);
    assert.deepEqual(await p.evaluate(()=>[v.aiLoading,v.aiMessages.length,v.aiInput]),[false,1,'']);
    await p.evaluate(()=>{v.activateDeckTab(a.id);}); assert.equal(await p.locator('.ai-md').count(),0);
    await btn(p,'清除這頁的對話').click();assert.equal(await p.evaluate(()=>v.aiMessages.length),1);
    await p.evaluate(url=>{hold(url);},url);await send(p,'不准跨帳');await approve(p);await waitGate(p,url);
    await p.evaluate(url=>{
        window.nextAccount={id:'second',username:'另一測試帳戶'};
        window.dispatchEvent(new StorageEvent('storage',{key:'ptcg.identity.changed'}));waits[url].release();
    },url);
    assert.deepEqual(await p.evaluate(()=>[v.aiLoading,v.aiMessages.length,v.aiInput,v.aiHealth]),[false,1,'',null]);
    await p.waitForFunction(()=>v.authGeneration>=3 && v.user?.id==='second' && !v.workspaceLoading);
    await openChat(p);await p.evaluate(()=>{openDeck();});
    await propose(p);const before=await state(p);
    const validation='/api/deck/validate';await p.evaluate(url=>{hold(url);},validation);
    await btn(p,'核對換牌差異').click();await waitGate(p,validation);await btn(p,'取消核對').click();
    await p.evaluate(url=>{waits[url].release();},validation);
    await p.locator('.coach [role=alert]').filter({hasText:'已取消核對'}).waitFor();
    assert.equal(await dialog(p).count(),0);assert.deepEqual(await state(p),before);
});

test('360 觸控、長名稱、無權限、缺模型不假答、斷線後重試建議及副本隔離',async t=>{
    const p=await mount(t,360,403);await p.evaluate(()=>{window.a=openDeck('冰晶龍 ex · 潮汐引擎'+'longname'.repeat(20));});
    await p.getByText(/未有 AI 使用權/).waitFor();assert.equal(await p.locator('#ai-input').count(),0);
    await p.evaluate(()=>{health=401;});await btn(p,'重新檢查').tap();await btn(p,'登入').waitFor();
    await p.evaluate(()=>{health=200;window.missingModel=true;});await btn(p,'重新檢查').tap();await p.getByText(/未設定可用/).waitFor();
    assert.equal(await p.evaluate(()=>calls.some(c=>c.url.includes('/chat/'))),false);
    await p.evaluate(()=>{window.missingModel=false;});await btn(p,'重新檢查').tap();await propose(p);
    const before=await state(p);await p.evaluate(()=>{window.badResponse=true;});
    await btn(p,'核對換牌差異').tap();await p.locator('.coach [role=alert]').filter({hasText:'未能載入卡面'}).waitFor();
    assert.deepEqual(await state(p),before);await p.evaluate(()=>{window.badResponse=false;});
    await preview(p);assert.ok(await noOverflow(p));await btn(p,'取消').tap();
    await preview(p);await shot(p,'360-proposal');await btn(p,'開副本試').tap();await dialog(p).waitFor({state:'hidden'});
    assert.deepEqual(await p.evaluate(()=>[a.deck.filter(c=>c.printingId==='D104').length,v.deck.filter(c=>c.printingId==='D104').length,
        v.deck.some(c=>a.deck.some(d=>c.uniqueId===d.uniqueId)),v.activeDeckTab.workspaceItemId,v.activeDeckTab.source]),[2,3,false,null,'ai']);
    await p.locator('#coach-notice').filter({hasText:'原副不變'}).waitFor();
    assert.equal(await p.locator('.ai-md').count(),0);assert.equal(await p.locator('#ai-input').isVisible(),true);
    await p.evaluate(()=>{v.activateDeckTab(a.id);});assert.deepEqual(await state(p),before);
    assert.equal(await p.locator('.ai-md').count(),1);assert.equal(await btn(p,'核對換牌差異').count(),0);
});

test('280–520 側欄、鎖定分頁、引用另一頁變更、取消已入隊分析與唯讀保護',async t=>{
    const p=await mount(t);await p.evaluate(()=>{window.a=openDeck('參考牌組');window.b=openDeck('本副');});
    for(const width of [280,520]){
        await p.evaluate(width=>{v.sidePanelWidth=width;},width);
        assert.ok(await noOverflow(p));
        assert.equal((await p.locator('#side-panel').boundingBox()).width,width);
    }
    await p.evaluate(()=>{v.sidePanelWidth=280;});
    const before=await state(p);
    await p.evaluate(()=>{a.locked=true;});await btn(p,'引用分頁').click();
    assert.equal(await p.locator('.coach-picker button').filter({hasText:'參考牌組'}).isDisabled(),true);
    await btn(p,'引用分頁').click();await p.evaluate(()=>{a.locked=false;});
    await btn(p,'引用分頁').click();await p.locator('.coach-picker button').filter({hasText:'參考牌組'}).click();
    await send(p,'比較');await p.evaluate(()=>{a.baseRevision++;});await dialog(p).waitFor({state:'hidden'});
    assert.equal(await p.evaluate(()=>calls.some(c=>c.url.includes('/chat/'))),false);await btn(p,'移除分頁引用').click();
    const poll='/api/ai/chat/jobs/test-job';await p.evaluate(url=>{hold(url);},poll);
    await p.getByLabel('深入分析').check();await send(p,'想搵新卡');await approve(p);await waitGate(p,poll);
    await btn(p,'停止等候').click();await p.evaluate(url=>waits[url].release(),poll);
    assert.equal(await p.evaluate(()=>calls.filter(c=>c.url.endsWith('/jobs')).at(-1).body.context.coach_cancel),'test-job');
    assert.equal(await p.locator('.ai-md').count(),0);assert.ok(await noOverflow(p));
    await propose(p);await preview(p);await p.evaluate(()=>{b.readOnly=true;});
    await dialog(p).waitFor({state:'hidden'});assert.equal(await btn(p,'核對換牌差異').count(),0);
    await btn(p,'引用分頁').click();assert.equal(await p.locator('.coach-picker button').filter({hasText:'（本頁）'}).isDisabled(),true);
    assert.deepEqual(await state(p),before);
});
