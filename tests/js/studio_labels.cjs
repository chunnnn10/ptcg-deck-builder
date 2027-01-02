'use strict';
// node --test tests/js/studio_labels.cjs — real locally vendored Vue with in-memory requests + timers.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const src = fs.readFileSync('frontend/js/admin_function.js','utf8');
const vue = fs.readFileSync('frontend/js/vendor/vue-3.5.40.global.prod.js','utf8');
const response = (data, status=200) => ({status,ok:status<300,json:async()=>({success:true,...data})});
const status = (running=false, pending=5) => response({queue:{pending,approved:7,rejected:3},
    status:{running,status:running?'running':'idle',logs:['[01:02:03] [retry] fixture-only'],message:'fixture-only'}});
const list = (id,role='draw') => response({total:1,tags:[{id,role,status:'pending',card_text:'<b>抽2張</b>',evidence_span:'抽 2 張'}]});
const deferred = () => {
    let resolve;
    const promise = new Promise(r=>{resolve=r;});
    return {resolve,promise};
};
const flush = () => new Promise(r=>setImmediate(r));
function setup(t) {
    const requests = [], timers = new Map(), logs = [];
    let serial = 0;
    const ctx = vm.createContext({URL,URLSearchParams,AbortController,
        console:{log:(...a)=>logs.push(a),error:(...a)=>logs.push(a),warn:(...a)=>logs.push(a)},
        setTimeout(cb,ms) {timers.set(++serial,{cb,ms});return serial;}, clearTimeout(id){timers.delete(id);},
        fetch(url,options) {
            const request = {url,options,body:options.body ? JSON.parse(options.body):undefined};
            requests.push(request);
            return ctx.reply(request);
        },
        reply:({url})=>url.endsWith('/status')?status():list(1)
    });
    vm.runInContext(vue,ctx);
    vm.runInContext(src,ctx);
    const auth={authGeneration:ctx.Vue.ref(1),user:ctx.Vue.ref({id:1,is_admin:true})};
    const app=ctx.useAdminUpdate(auth);
    const writes=()=>requests.filter(r=>r.body);
    const tick=ms=>{
        const matches=[...timers].filter(([,timer])=>timer.ms===ms);
        assert.ok(matches.length,`expected ${ms} ms timer`);
        for (const [id,timer] of matches) {timers.delete(id);timer.cb();}
    };
    t.after(()=>{
        app.showDeckAdmin.value=false;
        assert.equal(timers.size,0);
        assert.deepEqual(logs,[]);
        assert.ok(requests.every(r=>r.options.cache==='no-store'));
    });
    return {app,auth,ctx,requests,writes,timers,tick};
}

test('舊 Vue stub 合約可獨立建立；非管理員及訪客不查詢、不寫入',async t=>{
    const stub = vm.createContext({Vue:{ref:value=>({value}),reactive:o=>o,computed:f=>({get value(){return f();}})}});
    vm.runInContext(src,stub);
    assert.equal(typeof stub.useAdminUpdate().openCardRolesTab,'function');
    const {app,auth,requests}=setup(t);
    for (const user of [null,{id:5,is_admin:false}]) {
        auth.user.value=user;
        await app.openCardRolesTab();
        app.enterLabelPage('jobs');app.startCardRoleLabeling();app.clearCardRoleQueue('pending');
        app.enterLabelPage('ai');app.loadAiSettings();app.saveAiSettings();app.clearAiSettings();
        assert.equal(app.labelDesk.confirm,null);
    }
    assert.equal(requests.length,0);
});

test('晚到 JSON、慢查詢、舊 403 不能蓋過新篩選；清理全選；安全標示證據',async t=>{
    const {app,ctx,tick}=setup(t);
    await app.openCardRolesTab();
    assert.equal(app.highlightCardRoleEvidence('<b>抽2 張</b>', '抽 2張'),'&lt;b&gt;<mark>抽2 張</mark>&lt;/b&gt;');
    app.toggleCardRoleSelectAll();assert.equal(app.cardRoleSelected.value.size,1);
    const old=deferred(),older=deferred();
    ctx.reply=()=>older.promise;
    const req1=app.filterCardRoles('pending','draw');
    tick(4000);assert.ok(app.labelDesk.slow.list);
    ctx.reply=()=>({ok:true,status:200,json:()=>old.promise});
    const req2=app.filterCardRoles('pending','switch');
    await flush();
    ctx.reply=()=>list(3,'search');
    await app.filterCardRoles('pending','search');
    older.resolve(response({},403));old.resolve(await list(2,'switch').json());
    await Promise.all([req1,req2]);
    assert.equal(app.labelDesk.denied,'');assert.equal(app.cardRoleList.value[0].id,3);
    assert.equal(app.cardRoleSelected.value.size,0);assert.equal(app.cardRoleAllSelected.value,false);
    assert.ok(!app.labelDesk.slow.list);
});

test('設定不讀任何憑證欄；拒絕未載入寫入；遲到回應、換頁、關閉及降權清理', async t=>{
    const {app,ctx,requests,writes,auth}=setup(t);
    await app.openCardRolesTab();
    let touched=false;
    const settings={AI_BASE_URL:'https://fixture:only@example.invalid/v1',AI_CHAT_MODEL:'demo',AI_MODEL:'synthetic',AI_THINKING_ENABLED:'false',
        get AI_API_KEY(){touched=true;return 'never';}, get AI_EMBEDDING_API_KEY(){touched=true;return 'never';}};
    const delayed=deferred();ctx.reply=()=>delayed.promise;
    const load=app.enterLabelPage('ai');app.clearAiSettings();app.saveAiSettings();
    assert.equal(app.labelDesk.confirm,null);
    const signal=requests.at(-1).options.signal;
    ctx.reply=()=>status();await app.enterLabelPage('jobs');
    assert.ok(signal.aborted);
    delayed.resolve(response({settings}));await load;
    assert.equal(app.aiSettingsForm.AI_MODEL,'');assert.equal(app.labelDesk.aiReady,false);
    ctx.reply=()=>response({settings});await app.enterLabelPage('ai');
    assert.equal(touched,false);assert.equal(app.aiSettingsForm.AI_THINKING_ENABLED,'false');
    assert.equal(app.aiSettingsForm.AI_BASE_URL,'');assert.ok(!JSON.stringify(app.labelDesk).includes('fixture'));
    app.aiSettingsForm.AI_MODEL='test-model';app.saveAiSettings();
    assert.equal(app.labelDesk.confirm.kind,'save');
    app.deckAdminTab.value='jp';
    assert.equal(app.labelDesk.confirm,null);assert.equal(app.aiSettingsForm.AI_MODEL,'');
    app.deckAdminTab.value='roles';await app.enterLabelPage('ai');
    auth.user.value.is_admin=false;
    assert.equal(app.showDeckAdmin.value,false);assert.equal(app.aiSettingsForm.AI_MODEL,'');assert.equal(writes().length,0);
});

test('只在工作頁輪詢、503 退避有上限，逾時或範圍不明不可啟動或刪除',async t=>{
    const {app,ctx,timers,tick,writes}=setup(t);
    ctx.reply=({url})=>url.endsWith('/status')?status(true):list(1);
    await app.openCardRolesTab();assert.equal(timers.size,0);
    await app.enterLabelPage('jobs');
    assert.equal(timers.size,1);assert.ok(!JSON.stringify(app.cardRoleState).includes('fixture-only'));
    ctx.reply=()=>response({error:'fixture-only'},503);
    for(const ms of [2500,2500,5000]) {tick(ms);await flush();}
    assert.equal(timers.size,0);assert.equal(app.cardRoleQueue.value.pending,null);
    assert.equal(app.cardRoleState.connectionStatus,'unknown');assert.ok(!app.cardRoleState.lastError.includes('fixture-only'));
    app.startCardRoleLabeling();app.clearCardRoleQueue('pending');assert.equal(app.labelDesk.confirm,null);
    const delay=deferred();ctx.reply=()=>delay.promise;
    const request=app.loadCardRoleStatus();tick(20000);assert.equal(app.labelDesk.statusLoading,false);
    delay.resolve(status());await request;assert.equal(app.roleCanRun.value,false);
    ctx.reply=()=>status();await app.loadCardRoleStatus();
    app.clearCardRoleQueue('approved');assert.equal(app.labelDesk.confirm,null);
    app.clearCardRoleQueue('rejected');await app.acceptLabelAction();assert.equal(writes().length,0);
    app.labelDesk.confirm.ack=true;ctx.reply=()=>status(true);
    await app.acceptLabelAction();assert.equal(writes().length,0);
    app.showDeckAdmin.value=false;assert.equal(timers.size,0);
});

test('同次確認只提交一次；409 不接手；跨帳戶預檢及舊寫入回應均失效',async t=>{
    const {app,auth,ctx,writes}=setup(t);
    await app.openCardRolesTab();await app.enterLabelPage('jobs');
    ctx.reply=({body})=>body?response({},409):status();
    app.startCardRoleLabeling();
    await Promise.all([app.acceptLabelAction(),app.acceptLabelAction()]);
    assert.equal(writes().length,1);assert.ok(writes()[0].options.headers['Idempotency-Key']);
    assert.equal(app.cardRoleState.running,false);assert.match(app.labelDesk.notice,/佔用中/);
    await app.loadCardRoleStatus();
    const check=deferred();ctx.reply=()=>check.promise;
    app.startCardRoleLabeling();const pending=app.acceptLabelAction();auth.authGeneration.value++;
    check.resolve(status());await pending;assert.equal(writes().length,1);
    ctx.reply=({url})=>url.endsWith('/status')?status():list(7);
    await app.openCardRolesTab();
    const write=deferred();ctx.reply=()=>write.promise;
    const old=app.reviewCardRoles('approve',[7]);
    auth.user.value={id:2,is_admin:true};
    ctx.reply=({url})=>url.endsWith('/status')?status():list(8);
    await app.openCardRolesTab();write.resolve(response({updated:1}));await old;
    assert.equal(app.labelDesk.notice,'');assert.equal(app.cardRoleList.value[0].id,8);
});

test('接受要求不等於完成：另一程序的舊工作不可冒充今次結果',async t=>{
    const {app,ctx,writes}=setup(t);
    await app.openCardRolesTab();await app.enterLabelPage('jobs');
    const started_at='2026-12-31 09:00:00';
    ctx.reply=({body})=>body?response({status:{running:true,started_at}},202):
        writes().length ? response({status:{running:false,started_at:'2026-12-30 10:00:00',status:'succeeded'},queue:{pending:4,rejected:0,approved:8}}) : status();
    app.startCardRoleLabeling();await app.acceptLabelAction();await flush();
    assert.equal(app.roleCanRun.value,false);assert.match(app.cardRoleState.lastError,/未能核對/);
    ctx.reply=()=>response({status:{running:false,started_at,status:'no_change'},queue:{pending:4,rejected:0,approved:8}});
    await app.loadCardRoleStatus();
    assert.equal(app.cardRoleState.status,'no_change');assert.equal(app.roleCanRun.value,true);
});

test('設定載入錯誤及非成功 HTTP 不回顯；通用與向量網址不可帶登入資料；部分寫入必須覆查',async t=>{
    const {app,ctx,writes}=setup(t);
    await app.openCardRolesTab();
    ctx.reply=()=>response({settings:{AI_MODEL:'should-not-use'},error:'fixture-only'},500);
    await app.enterLabelPage('ai');
    assert.equal(app.labelDesk.aiReady,false);assert.ok(!app.labelDesk.aiError.includes('fixture-only'));
    const settings={AI_MODEL:'demo',AI_EMBEDDING_MODEL:'demo-e',AI_TIMEOUT:'45',AI_THINKING_ENABLED:'0'};
    ctx.reply=({body})=>body?response({updated:['AI_MODEL']}):response({settings});
    await app.loadAiSettings();assert.equal(app.aiSettingsForm.AI_THINKING_ENABLED,'false');
    for (const url of ['http://example.invalid/v1','https://name:test@example.invalid','https://example.invalid/v1?token=fixture']) {
        app.aiSettingsForm.AI_EMBEDDING_BASE_URL=url;app.saveAiSettings();assert.equal(app.labelDesk.confirm,null);
    }
    app.aiSettingsForm.AI_EMBEDDING_BASE_URL='';app.aiSettingsForm.AI_MODEL='new';app.aiSettingsForm.AI_TIMEOUT='60';
    app.saveAiSettings();await app.acceptLabelAction();await flush();
    assert.deepEqual(writes().map(req=>req.body),[{AI_MODEL:'new',AI_TIMEOUT:'60'}]);
    assert.match(app.aiSettingsMessage.value,/未能核實：通用模型、逾時秒數/);
});
