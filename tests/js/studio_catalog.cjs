'use strict';
// node --test tests/js/studio_catalog.cjs — real local Vue with a deterministic transport and clock.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const vue = new vm.Script(fs.readFileSync('frontend/js/vendor/vue-3.5.40.global.prod.js','utf8'));
const admin = new vm.Script(fs.readFileSync('frontend/js/admin_function.js','utf8'));
const flush = () => new Promise(r => setImmediate(r));
const deferred = () => {let release; const promise = new Promise(r=>{release=r;}); return {promise,release};};
const response = (data,status=200) => ({status,ok:status>=200 && status<300,json:async()=>data});
const idle = () => response({running:false});
const health = report => response({success:true,status:{running:false},report});
const job = (run_id,pipeline,status,summary={},attempt=1) => response({success:true,job:{run_id,pipeline,status,summary,attempt}});
const accepted = run_id => response({success:true,run_id,job_status:'queued'},202);
function setup() {
    const calls = [], timers = new Map(); let seq=0;
    const mock = { request:()=>idle(), confirm:true };
    const ctx = vm.createContext({console,AbortController,
        setTimeout(fn,ms) {timers.set(++seq,{fn,ms}); return seq;}, clearTimeout(id){timers.delete(id);},
        confirm:()=>mock.confirm, fetch:async(url,opts)=>{
            calls.push({url,method:opts.method || 'GET',body:opts.body && JSON.parse(opts.body),key:opts.headers['Idempotency-Key'],signal:opts.signal});
            return mock.request(url,opts);
        }});
    vue.runInContext(ctx); admin.runInContext(ctx);
    const auth = {user:ctx.Vue.ref({id:1,is_admin:true}),authGeneration:ctx.Vue.ref(1)};
    const api = ctx.useAdminUpdate(auth);
    const tick = async expected => {
        assert.equal(timers.size,1); const [id,timer] = [...timers][0]; assert.equal(timer.ms,expected);
        timers.delete(id); await timer.fn(); await flush();
    };
    return {api,auth,calls,mock,tick,timers,posts:()=>calls.filter(c=>c.method==='POST')};
}
test('進入只讀；換頁、換帳及關窗後，即使 AJAX 無視 abort 亦不會回填',async()=>{
    const {api,auth,calls,mock,timers} = setup();
    await api.openUpdateModal();
    const slow = deferred(); mock.request = url=>url.endsWith('expansions?snapshot=1')?slow.promise:idle();
    const pending = api.fetchExpansions();
    assert.equal(calls[1].url,'/api/crawler/expansions?snapshot=1');
    await api.catalogEnter('jp');
    assert.equal(calls[1].signal.aborted,true);
    slow.release(response({success:true,expansions:[{code:'STALE'}]})); await pending;
    assert.equal(api.expansionList.value.length,0); assert.equal(api.catalog.listBusy,false);
    const slow2 = deferred(); mock.request = () => slow2.promise;
    const opening = api.openDataHealthModal();
    auth.authGeneration.value++;
    slow2.release(health({id:42})); await opening;
    assert.equal(api.showDataHealthModal.value,false); assert.equal(api.dataHealthState.report,null);
    mock.request=()=>response({is_running:true,progress:12}); await api.openJPUpdateModal();
    assert.equal(timers.size,1); api.showJPUpdateModal.value=false; assert.equal(timers.size,0);
    const n=calls.length; auth.user.value.is_admin=false;
    await api.openUpdateModal(); await api.fetchExpansions(); await api.scanDataHealth();
    assert.equal(calls.length,n); assert.match(api.catalog.denied,/管理員/);
});
test('較慢的 JSON 即使最後返回也不能蓋過新進度；斷線有限退避且不丟失進度',async()=>{
    const {api,mock,timers,tick,calls}=setup(); await api.openJPUpdateModal();
    const late=deferred(); mock.request=()=>({status:200,ok:true,json:()=>late.promise});
    const early=api.pollJPUpdateStatus(); await flush();
    mock.request=()=>response({is_running:true,progress:49,logs:[{time:'09:00',msg:'A'}]});
    await api.pollJPUpdateStatus(); late.release({running:true,progress:10}); await early;
    assert.equal(api.jpUpdateState.progress,49); assert.ok(api.jpUpdateState.logs[0].includes('A'));
    mock.request=()=>response({},503); await tick(2500); await tick(2000); await tick(4000);
    assert.equal(timers.size,0); assert.equal(api.jpUpdateState.connectionStatus,'unknown');
    assert.equal(api.jpUpdateState.progress,49); assert.match(api.jpUpdateState.lastError,/停止/);
    mock.request=()=>idle(); await api.pollJPUpdateStatus(); assert.equal(api.jpUpdateState.running,false);
    assert.ok(calls.every(r=>r.url==='/api/limitless-jp/status'));
});
test('只跟進已接納的 run；共用鎖 409 不當作啟動；重覆提交只派一次；舊 attempt 不倒退',async()=>{
    const {api,mock,calls,posts,timers}=setup(); await api.openJPUpdateModal();
    const blocked=deferred(); mock.request=()=>blocked.promise;
    const first=api.startJPSingleSet('SV8',4); await api.startJPSingleSet('SV8',4);
    assert.equal(posts().length,1); assert.ok(posts()[0].key);
    blocked.release(response({holder:{pipeline:'cards.tw',run_id:'wrong'}},409)); await first;
    assert.equal(api.jpUpdateState.running,false); assert.equal(api.jpUpdateState.run_id,null);
    assert.match(api.catalog.error,/cards.tw/); assert.equal(timers.size,0);
    let current = job('mine','cards.limitless_jp','running',{},2);
    mock.request=url=>url.endsWith('/start')?accepted('mine'):url.endsWith('/mine')?current:
        response({run_id:'other',job_status:'succeeded',progress:100,logs:['other secret']});
    await api.startJPSingleSet('SV8',4); await flush();
    assert.equal(api.jpUpdateState.run_id,'mine'); assert.equal(api.jpUpdateState.progress,null);
    assert.equal(api.jpUpdateState.logs.length,0); assert.equal(api.jpUpdateState.running,true);
    current=job('mine','cards.limitless_jp','succeeded',{},1); await api.pollJPUpdateStatus();
    assert.equal(api.jpUpdateState.attempt,2); assert.equal(api.jpUpdateState.connectionStatus,'unknown');
    current=job('mine','cards.jp','succeeded',{},2); await api.pollJPUpdateStatus();
    assert.equal(api.jpUpdateState.running,true);
    current=job('mine','cards.limitless_jp','partial',{failed_count:2},2); await api.pollJPUpdateStatus();
    assert.equal(api.jpUpdateState.title,'部分完成'); assert.equal(timers.size,0);
    assert.equal(calls.some(c=>c.url.endsWith('other')||c.url.endsWith('wrong')),false);
});
test('回應不明先查狀態；相同操作手動重送沿用原 key，不會背景補派',async()=>{
    const {api,mock,posts}=setup(); await api.openUpdateModal();
    api.selectedExpansions.value=['A']; api.selectedRegulations.value=[]; await api.startUpdate();
    api.selectedRegulations.value=[1]; mock.confirm=false; await api.startUpdate(); assert.equal(posts().length,0);
    mock.confirm=true; mock.request=()=>{throw Error('offline');}; await api.startUpdate(); await api.startUpdate();
    assert.equal(posts().length,1); assert.equal(api.catalog.submitting,''); assert.equal(api.updateState.running,false);
    mock.request=()=>idle(); await api.pollUpdateStatus(); assert.equal(posts().length,1);
    mock.request=url=>url.endsWith('start') ? response({duplicate:true,success:true,run_id:'x'}) :
        url.endsWith('/x') ? job('x','cards.tw','no_change',{planned_count:0}) : idle();
    await api.startUpdate(); await flush(); assert.equal(posts()[0].key,posts()[1].key);
    assert.match(api.updateState.title,/沒有計劃/); assert.equal(api.updateState.running,false);
});
test('官方日本系列與第三方全量分開；查台灣總數失敗保留本地，無自動重查',async()=>{
    const {api,mock,calls,posts}=setup(); await api.openUpdateModal();
    mock.request=()=>response({success:true,local:{total_cards:8},official:{total_cards:8}});
    await api.checkVersion(); assert.equal(api.versionInfo.diff,0);
    mock.request=()=>response({success:false,error:'官網失聯'},502); await api.checkVersion();
    assert.equal(api.versionInfo.status,'unknown'); assert.equal(api.versionInfo.localCount,8); assert.equal(api.versionInfo.diff,null);
    mock.request=url=>url.endsWith('expansions')?response([{code:'123',name:'星'}]):url.endsWith('/start')?response({},409):idle();
    await api.catalogEnter('jp'); await api.catalogLoadSets('jp'); api.catalogToggleSets(); await api.catalogStartOfficialJP();
    assert.deepEqual(posts()[0].body,{mode:'sets',expansions:['123'],workers:5,delay:0.3,skip_images:true});
    await api.openJPUpdateModal(); mock.request=url=>url.endsWith('/sets')?response({status:'success',sets:[{code:'SVX',card_count:21}]}):response({},409);
    await api.fetchJPExpansions(); api.jpWorkers.value=100; await api.startJPAll(); assert.equal(posts().length,1);
    api.jpWorkers.value=4; await api.startJPAll(); assert.deepEqual(posts()[1].body,{mode:'all',workers:4,delay:0.3});
    assert.equal(calls.filter(c=>c.url.includes('check_version')).length,2);
});
test('健康：必須有證據、報告編號及資料版本；已過期不可修復；掃描只在明示後送 async',async()=>{
    const {api,mock,posts}=setup(); const report={id:8,status:'missing',needs_repair:true,data_generation:'v7',counts:{jp_lag:6},repair_plan:[{task:'shop_full'}]};
    mock.request=()=>health(null); await api.openDataHealthModal(); await api.repairDataHealth(); await api.acknowledgeDataHealth();
    for (const change of [{id:null},{data_generation:''},{counts:{}},{unknown_probes:['shop_remote']},{repair_plan:[]},{repair_plan:[{task:'other'}]},{repair_started:true}]) {
        api.dataHealthState.report={...report,...change}; await api.repairDataHealth();
    }
    assert.equal(posts().length,0); api.dataHealthState.report=report;
    mock.request=()=>response({success:false,error:'stale'},400); await api.repairDataHealth(); await api.repairDataHealth();
    assert.equal(posts().length,1); assert.deepEqual(posts()[0].body,{report_id:8,data_generation:'v7'});
    mock.request=url=>url.endsWith('/scan')?accepted('scan'):url.endsWith('/jobs/scan')?job('scan','data_health.scan','running'):health(report);
    await api.scanDataHealth(); await flush(); assert.deepEqual(posts().at(-1).body,{async:true});
    assert.equal(api.dataHealthState.running,true); assert.equal(api.dataHealthState.repairing,false);
});
test('按狀態篩選綁定，拒絕舊清單或失權後的寫入',async()=>{
    const {api,mock,posts}=setup(); mock.request=()=>health(null); await api.openDataHealthModal();
    const slow=deferred(); mock.request=()=>slow.promise; const pending=api.catalogEnter('bindings');
    api.catalog.statusFilter='unresolved'; const item={id:123,source_lang:'en',source_key:'en|X|1',status:'unresolved'};
    mock.request=()=>response({success:true,bindings:[item]}); await api.catalogLoadRows('bindings',true);
    slow.release(response({success:true,bindings:[]})); await pending; assert.equal(api.cardBindings.value.length,1);
    const row=api.cardBindings.value[0]; await api.reviewCardBinding(row,'approve'); assert.equal(posts().length,0);
    mock.request=()=>response({},401); await api.reviewCardBinding(row,'reject');
    assert.deepEqual(posts()[0].body,{id:123,action:'reject',tw_card_id:null}); assert.match(api.catalog.denied,/登入/);
    assert.equal(api.cardBindings.value.length,0); await api.reviewCardBinding(row,'reject'); assert.equal(posts().length,1);
});
test('已受理任務 404 時停止追蹤，只容許用戶另查來源，不會重送或自動改跟另一工作',async()=>{
    const {api,mock,posts,timers,calls}=setup(); await api.openJPUpdateModal();
    mock.request=url=>url.endsWith('/start') ? accepted('missing') : url.endsWith('/missing') ? response({},404) :
        response({running:true,run_id:'someone-else',job_status:'running',progress:71});
    await api.startJPSingleSet('SV8',4); await flush();
    assert.equal(api.jpUpdateState.connectionStatus,'unknown'); assert.equal(api.jpUpdateState.run_id,'missing');
    assert.equal(api.jpUpdateState.progress,null); assert.equal(timers.size,0);
    assert.equal(calls.some(r=>r.url.endsWith('/someone-else')),false);
    mock.request=()=>idle(); await api.pollJPUpdateStatus();
    assert.equal(api.jpUpdateState.running,false); assert.equal(api.jpUpdateState.connectionStatus,'ok');
    assert.match(api.catalog.notice,/missing/); assert.equal(posts().length,1);
});
test('未通過修復核對的報告，重讀同一份仍鎖定；新報告可修復，舊報告不可覆蓋',async()=>{
    const {api,mock,posts}=setup(); const report={id:11,data_generation:'v11',status:'missing',needs_repair:true,
        counts:{limitless_partial_snapshots:27},repair_plan:[{task:'limitless_fill'}]};
    mock.request=url=>url.endsWith('/repair') ? response({},400) : health(report);
    await api.openDataHealthModal(); await api.repairDataHealth(); await api.loadDataHealth(); await api.repairDataHealth();
    assert.equal(posts().length,1); assert.equal(api.dataHealthState.staleReport,true);
    mock.request=()=>health({...report,id:12,data_generation:'v12'}); await api.loadDataHealth();
    assert.equal(api.catalogReportInfo.value.reason,''); assert.match(api.catalogReportInfo.value.tasks[0],/最多 80/);
    mock.request=()=>health(report); await api.loadDataHealth();
    assert.equal(api.dataHealthState.report.id,12); assert.equal(api.dataHealthState.connectionStatus,'unknown');
    await api.repairDataHealth(); assert.equal(posts().length,1); api.catalogClose();
});
test('官方系列目錄同步、總數比較與狀態查詢互相獨立；同步失敗不會自己重試',async()=>{
    const {api,mock,posts,timers,calls}=setup(); await api.openUpdateModal();
    mock.confirm=false; await api.catalogSync(); assert.equal(calls.length,1);
    mock.confirm=true; mock.request=()=>response({},502); await api.catalogSync();
    assert.equal(posts()[0].url,'/api/crawler/expansions/sync'); assert.equal(api.catalog.syncBusy,false);
    assert.match(api.catalog.syncError,/寫入/); assert.equal(timers.size,0);
    mock.request=()=>response({success:true,stats:{tw:45,jp:32}}); await api.catalogSync();
    assert.match(api.catalog.syncResult,/繁中 45.*日文 32/); assert.equal(calls.length,3);
});
test('目錄逾時後解除載入；原回應遲於重試返回，不可改寫系列或再發查詢',async()=>{
    const {api,mock,tick,timers,calls}=setup(); await api.openUpdateModal();
    const slow=deferred(); mock.request=()=>slow.promise;
    const first=api.fetchExpansions(); assert.equal(api.loadingExpansions.value,true);
    await tick(40000); assert.equal(api.catalog.listBusy,false); assert.match(api.catalog.listError,/逾時/);
    assert.equal(calls[1].signal.aborted,true); assert.equal(timers.size,0);
    mock.request=()=>response({success:true,expansions:[{code:'A'}]}); await api.fetchExpansions();
    slow.release(response({success:true,expansions:[{code:'B'}]})); await first;
    assert.equal(calls.length,3); assert.equal(api.expansionList.value[0].code,'A');
    assert.equal(api.catalog.listError,''); assert.equal(timers.size,0);
});
test('快取檔缺失的 0 / N/A 或成功回應欠缺本地數字，都不是可用的總數差距',async()=>{
    const {api,mock}=setup(); await api.openUpdateModal();
    for (const local of [{total_cards:0,last_update:'N/A'},undefined]) {
        mock.request=()=>response({success:true,local:{total_cards:9},official:{total_cards:11}});
        await api.checkVersion(); assert.equal(api.versionInfo.diff,2);
        mock.request=()=>response({success:true,local,official:{total_cards:11}});
        await api.checkVersion(); assert.equal(api.versionInfo.diff,null); assert.equal(api.versionInfo.localCount,null);
        assert.equal(api.versionInfo.officialCount,11);
    }
});
test('目錄 GET 產生的背景同步另查 run_id，不重讀有副作用的目錄，不接受補卡任務冒充',async()=>{
    const {api,mock,calls,posts}=setup(); await api.openUpdateModal();
    mock.request=()=>response({success:true,run_id:'directory',expansions:[{code:'T1'}]});
    await api.fetchExpansions(); assert.equal(calls.length,2); assert.ok(api.catalog.directory);
    mock.request=()=>job('directory','cards.tw','succeeded'); await api.catalogDirectoryStatus();
    assert.match(api.catalog.directory.result,/不符/);
    mock.request=()=>job('directory','cards.expansions','succeeded'); await api.catalogDirectoryStatus();
    assert.match(api.catalog.directory.result,/已完成/); assert.equal(posts().length,0);
    assert.equal(api.updateState.run_id,null);
    assert.deepEqual(calls.slice(2).map(r=>r.url),Array(2).fill('/api/admin/auto-update/jobs/directory'));
});
test('修復一經接納，舊副本沒有回填 repair_started 亦不可再按同一報告修復',async()=>{
    const {api,mock,posts}=setup(); const report={id:11,data_generation:'v11',status:'missing',needs_repair:true,
        counts:{jp_missing_newest:2},repair_plan:[{task:'shop_daily'}]};
    mock.request=url=>url.endsWith('/repair') ? accepted('repair-1') :
        url.endsWith('/repair-1') ? job('repair-1','data_health.repair','partial') : health(report);
    await api.openDataHealthModal(); await api.repairDataHealth(); await flush();
    assert.equal(api.dataHealthState.running,false); assert.equal(api.dataHealthState.staleReport,true);
    await api.loadDataHealth(); await api.repairDataHealth(); assert.equal(posts().length,1);
});
