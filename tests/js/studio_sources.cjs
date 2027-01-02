'use strict';
// Use the actual composable, local Vue and a deterministic timer / fetch boundary. No network or DB.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const vue = fs.readFileSync('frontend/js/vendor/vue-3.5.40.global.prod.js','utf8');
const script = fs.readFileSync('frontend/js/admin_function.js','utf8');
const flush = () => new Promise(r=>setImmediate(r));
const response = (data={}, status=200) => ({status,ok:status<400,json:async()=>({success:status<400,...data})});
const task = status => response({status});
const overview = flag => response({overview:{paged_shop:flag,dates:{shop_jp:'2026-12-30',limitless_global:null},jobs:[
    {pipeline:'jp_decks.daily',status:'waiting',last_status:'succeeded',last_success:'2026-12-31 03:30'},
    {pipeline:'jp_decks.history',status:'partial',due:'history:2027-01-02T03:00Z'},
],cursors:[{source:'shop:history:DJ',next_page:3},{source:'shop:history:source',next_page:1}]}});
function fixture(admin=true) {
    let serial=0;
    const timers=new Map(), calls=[], prompts=[], handlers={};
    const sandbox={console,AbortController,
        setTimeout(fn,ms){timers.set(++serial,{fn,ms});return serial;}, clearTimeout(id){timers.delete(id);},
        confirm(text){prompts.push(text);return true;},
        fetch:async (url,init={})=>{
            const path=url.slice('/api/admin/'.length);
            const call={path,init,body:init.body && JSON.parse(init.body),key:init.headers?.['Idempotency-Key']};
            calls.push(call);
            if (handlers[path]) return handlers[path](call);
            if (path==='auto-update/overview') return overview(false);
            if (path.includes('stats')) return response({stats:{total_missing:6,mapping_total:10,decks_total:20}});
            if (path.endsWith('status')) return task({running:false});
            return response({},500);
        }};
    vm.createContext(sandbox);vm.runInContext(vue,sandbox);vm.runInContext(script,sandbox);
    const {ref}=sandbox.Vue;
    const auth={authGeneration:ref(1),user:ref({id:'fixture',is_admin:admin})};
    const a=sandbox.useAdminUpdate(auth);
    const posts=()=>calls.filter(c=>c.init.method==='POST');
    const tick=async ms=>{
        const found=[...timers].find(([,t])=>t.ms===ms);
        assert.ok(found,`missing ${ms} timer`);
        timers.delete(found[0]);await found[1].fn();await flush();
    };
    return {a,auth,calls,posts,handlers,prompts,timers,tick};
}
test('開窗唯讀、分源、舊資料日和本窗口分開、補漏與詳情不寫入日更',async()=>{
    const {a,calls,posts,handlers}=fixture();
    handlers['deck-update/status']=()=>task({mode:'history',running:false,run_id:'h1',job_status:'partial',decks_new:88,
        last_run:'日更時間',history:{last_run:'歷史時間',summary:{decks_new:2}},gap_fill:{last_run:'手動補漏時間'}});
    a.openDeckAdmin();await flush();
    assert.equal(calls.length,4);assert.equal(posts().length,0);
    assert.equal(a.sourceSchedule.value.regions[0].date,'2026-12-30');
    assert.equal(a.sourceSchedule.value.regions[0].page,3);
    assert.equal(a.sourceSchedule.value.regions[1].page,undefined);
    assert.equal(a.sourceSchedule.value.jobs[0].status,'waiting');
    assert.equal(a.sourceDue(a.sourceSchedule.value.jobs[1].due),'2027-01-02 03:00 UTC');
    assert.equal(a.dailyUpdateState.last_run,'日更時間');assert.equal(a.dailyUpdateState.lastResult,null);
    assert.equal(a.sourceTaskRows.value[0].title,'歷史補漏');
    handlers['deck-update/status']=()=>task({mode:'detail_backfill',running:true,job_status:'running',run_id:'d1',progress:0});
    await a.loadDeckUpdateStatus();
    assert.equal(a.dailyUpdateState.running,false);assert.equal(a.sourceTaskRows.value[0].progress,null);
    calls.length=0;a.openLimitlessAdmin();await flush();
    assert.equal(calls.filter(c=>c.path.includes('deck-mapping')||c.path.includes('deck-update')).length,0);
    assert.equal(calls.filter(c=>c.path.includes('rematch/stats')).length,1);
    assert.equal(a.sourceSchedule.value.jobs[0].status,'unknown');
});
test('完整掃描：預設拒絕、過期與授權撤回都不派工；真布林授權才可提交',async()=>{
    const {a,handlers,posts,tick}=fixture();
    a.openDeckAdmin();await flush();await a.startFullUpdate();
    handlers['auto-update/overview']=()=>overview('true');await a.loadUpdateOverview();await a.startFullUpdate();
    handlers['auto-update/overview']=()=>overview(true);await a.loadUpdateOverview();assert.ok(a.sourcePaged.value);
    await tick(300000);assert.ok(a.updateOverview.expired);await a.startFullUpdate();
    await a.loadUpdateOverview();handlers['auto-update/overview']=()=>overview(false);await a.startFullUpdate();
    assert.equal(posts().length,0);
    handlers['auto-update/overview']=()=>overview(true);await a.loadUpdateOverview();
    handlers['deck-update/full']=()=>response({run_id:'full1'},202);
    handlers['deck-update/status']=()=>task({mode:'full',running:true,run_id:'full1',progress:33});
    a.fullUpdateBotCount.value=17;await a.startFullUpdate();assert.equal(posts().length,0);
    a.fullUpdateBotCount.value=7;await Promise.all([a.startFullUpdate(),a.startFullUpdate()]);await flush();
    assert.equal(posts().length,1);assert.deepEqual(posts()[0].body,{bot_count:7});assert.equal(a.fullUpdateState.progress,33);
    assert.ok(!a.dailyUpdateState.running);
});
test('409 明確說明其他持鎖者，不接管；逾時後同參數沿用 key，改參數就換 key',async()=>{
    const {a,handlers,posts,calls}=fixture();a.openLimitlessAdmin();await flush();
    const url='limitless/update/tournament/jp-71';a.limitlessManualTournament.value='jp-71';
    handlers[url]=()=>response({holder:{pipeline:'jp_decks.daily',run_id:'foreign',lease_until:'2027-01-02 05:17:00'}},409);
    await a.updateLimitlessTournament();
    assert.equal(a.limitlessManualState.run_id,null);assert.match(a.sourceNotice.text,/未獲寫入鎖.*奶爸日更.*foreign.*UTC/);
    assert.ok(!calls.some(c=>c.path.includes('/foreign')));
    handlers[url]=()=>{throw Error('offline');};
    await a.updateLimitlessTournament();await a.updateLimitlessTournament();
    a.limitlessMaxDecks.value=25;await a.updateLimitlessTournament();
    const keys=posts().map(c=>c.key);assert.equal(keys[1],keys[2]);assert.notEqual(keys[2],keys[3]);assert.notEqual(keys[0],keys[1]);
    assert.deepEqual(posts().at(-1).body,{include_bling:false,async:true,stale_hours:0,max_decks:25});
    handlers[url]=()=>response({duplicate:true,status:'succeeded',run_id:'original'});
    handlers['auto-update/jobs/original']=()=>response({job:{pipeline:'limitless.tournament',status:'succeeded',summary:{message:'ok'}}});
    await a.updateLimitlessTournament();await flush();assert.equal(a.limitlessManualState.status,'succeeded');
    assert.equal(posts().at(-1).key,keys[3]);
});
test('缺卡語言統計競態、重新對卡參數、停止只針對畫面上的 run，關窗停輪詢',async()=>{
    const {a,handlers,posts,timers}=fixture();let delayed;
    handlers['limitless/rematch/stats?languages=jp']=()=>new Promise(r=>delayed=r);
    a.openLimitlessAdmin();await flush();
    a.limitlessRematchLanguages.value=['en'];await a.loadRematchStats();
    delayed(response({stats:{total_missing:123}}));await flush();assert.equal(a.limitlessRematchStats.value.total_missing,6);
    handlers['limitless/rematch/start']=()=>response({run_id:'match1'},202);
    let cancelled=false;
    handlers['limitless/rematch/status']=()=>task({running:true,job_status:'running',run_id:'match1',cancel_requested:cancelled});
    handlers['auto-update/jobs/match1/cancel']=()=>{cancelled=true;return response({cancel_requested:true},202);};
    a.limitlessRematchLimit.value=0;a.limitlessRematchTcgdex.value=true;
    await a.startLimitlessRematch();await flush();
    assert.deepEqual(posts()[0].body,{languages:['en'],limit:null,use_tcgdex:true});
    await a.stopLimitlessRematch();await flush();await a.stopLimitlessRematch();
    assert.equal(posts().length,2);assert.equal(posts()[1].path,'auto-update/jobs/match1/cancel');
    assert.equal(a.limitlessRematchState.status,'cancelling');
    assert.ok(timers.size>0);a.showDeckAdmin.value=false;assert.equal(timers.size,0);
});
test('語言不選不得退回全選；日期、上限、ID 驗證及保留共享手動參數',async()=>{
    const {a,handlers,posts,calls}=fixture();a.openLimitlessAdmin();await flush();
    a.limitlessRematchLanguages.value=[];await a.loadRematchStats();await a.startLimitlessRematch();
    assert.equal(a.limitlessRematchStats.value,null);assert.equal(calls.filter(c=>c.path.includes('rematch/stats')).length,1);
    a.limitlessManualDeck.value='bad/path';await a.updateLimitlessDeck();
    a.limitlessRegionGlobal.value=false;a.limitlessRegionJp.value=false;await a.startLimitlessUpdate();
    a.limitlessRegionJp.value=true;a.limitlessStaleHours.value='';await a.startLimitlessUpdate();
    a.limitlessStaleHours.value=0;a.limitlessMaxTournaments.value=-1;await a.startLimitlessUpdate();
    assert.equal(posts().length,0);
    handlers['limitless/update/start']=()=>response({run_id:'ours'},202);
    handlers['limitless/update/status']=()=>task({running:true,run_id:'other',progress:50});
    handlers['auto-update/jobs/ours']=()=>response({job:{pipeline:'limitless',run_id:'ours',status:'failed',error_message:'lease expired'}});
    a.limitlessMaxTournaments.value=2;a.limitlessIncludeBling.value=true;
    await a.startLimitlessUpdate();await flush();
    assert.deepEqual(posts()[0].body,{regions:['jp'],include_bling:true,max_tournaments:2,max_decks:null,stale_hours:0});
    assert.equal(a.limitlessUpdateState.run_id,'ours');assert.equal(a.limitlessUpdateState.status,'failed');
    assert.equal(a.limitlessUpdateState.message,'lease expired');
});
test('危險操作核對範圍、備份、最新數量及整理狀態；風險條件變更不提交',async()=>{
    const {a,posts,handlers}=fixture();a.openDeckAdmin();await flush();
    await a.clearAllDecks();Object.assign(a.sourceRisk,{phrase:'清除匯入牌組',acknowledged:true});
    a.clearIdMapping.value=true;await a.clearAllDecks();
    a.sourceRisk.phrase='清除牌組及對照表';handlers['deck-mapping/stats']=()=>response({stats:{decks_total:21,mapping_total:10}});
    await a.clearAllDecks();assert.equal(a.clearIdMapping.value,false);assert.equal(a.sourceRisk.phrase,'');
    a.openLimitlessAdmin();await flush();await a.resetFormatMetaData();
    Object.assign(a.sourceRisk,{phrase:'重設 Meta',acknowledged:true});
    handlers['limitless-meta/annotate/status']=()=>task({running:true});
    await a.resetFormatMetaData();assert.equal(posts().length,0);
});
test('超時與壞回應有限退避、最後狀態保留，手動重連可恢復',async()=>{
    const {a,handlers,tick,timers}=fixture();a.openLimitlessAdmin();await flush();
    handlers['limitless/update/status']=()=>task({running:true,progress:47,run_id:'L'});await a.pollLimitlessUpdate();
    handlers['limitless/update/status']=()=>response({});await tick(2000);await tick(2000);await tick(4000);
    assert.equal(a.limitlessUpdateState.connectionStatus,'unknown');assert.equal(a.limitlessUpdateState.progress,47);
    assert.equal(a.sourceTaskRows.value[0].status,'unknown');assert.equal([...timers.values()].filter(t=>t.ms<=4000).length,0);
    handlers['limitless/update/status']=()=>task({running:false,job_status:'partial',run_id:'L'});await a.pollLimitlessUpdate();
    assert.equal(a.sourceTaskRows.value[0].status,'partial');assert.equal(a.limitlessUpdateState.connectionStatus,'ok');
});
test('切頁、切帳、403：即使 fetch 不接受 abort，舊回應也不能回填或觸發輪詢',async()=>{
    const {a,auth,handlers,calls,timers}=fixture();let stale,post;
    handlers['deck-mapping/stats']=()=>new Promise(r=>stale=r);
    a.openDeckAdmin();await flush();a.openLimitlessAdmin();await flush();
    stale(response({stats:{decks_total:999}}));await flush();assert.equal(a.dbStats.value,null);
    a.limitlessManualDeck.value='jp-3';handlers['limitless/update/deck/jp-3']=()=>new Promise(r=>post=r);
    const action=a.updateLimitlessDeck();auth.authGeneration.value++;
    post(response({run_id:'stale'},202));await action;await flush();
    assert.equal(a.showDeckAdmin.value,false);assert.equal(a.limitlessManualDeck.value,'');assert.equal(timers.size,0);
    assert.ok(!calls.some(c=>c.path.includes('/stale')));
    handlers['limitless/update/status']=()=>response({},403);a.openLimitlessAdmin();await flush();
    assert.match(a.sourceDenied.value,/權限/);assert.equal(a.limitlessRematchStats.value,null);assert.equal(timers.size,0);
    auth.user.value.is_admin=false;calls.length=0;a.openLimitlessAdmin();a.openDeckAdmin();await a.startDailyUpdate();
    assert.equal(a.showDeckAdmin.value,false);assert.equal(calls.length,0);
});
test('未授權時補漏不帶頁數，歷史任務與日更隔離；對照表保留機器人參數',async()=>{
    const {a,handlers,posts}=fixture();a.openDeckAdmin();await flush();
    handlers['deck-update/gap-fill']=()=>response({run_id:'bounded'},202);
    handlers['deck-update/status']=()=>task({running:false,run_id:'bounded',mode:'history',job_status:'no_change',history_scope:'home_only'});
    await a.startGapFill();await flush();assert.deepEqual(posts()[0].body,{});
    assert.equal(a.sourceTaskRows.value[0].status,'no_change');assert.equal(a.dailyUpdateState.run_id,null);
    handlers['deck-mapping/start']=()=>response({run_id:'map'},202);
    handlers['deck-mapping/status']=()=>task({run_id:'map',job_status:'succeeded',running:false,processed:120,matched:117,unmatched:3});
    a.mappingBotCount.value=33;await a.startMapping();assert.equal(posts().length,1);
    a.mappingBotCount.value=6;await a.startMapping();await flush();
    assert.deepEqual(posts()[1].body,{bot_count:6});assert.equal(a.mappingState.lastResult.matched,117);
});
test('指定任務 404 明示過期；停查詢不發送取消指令，重開不重派',async()=>{
    const {a,handlers,tick,posts}=fixture();a.openLimitlessAdmin();await flush();
    a.limitlessManualDeck.value='123';handlers['limitless/update/deck/123']=()=>response({run_id:'gone'},202);
    handlers['auto-update/jobs/gone']=()=>response({},404);
    await a.updateLimitlessDeck();await flush();await tick(2000);await tick(4000);
    assert.match(a.sourceReads.manual.error,/過期/);assert.ok(a.sourceBlocked.value);
    a.detachManualJob();assert.equal(a.limitlessManualState.run_id,null);assert.equal(a.sourceBlocked.value,'');
    a.showDeckAdmin.value=false;a.openLimitlessAdmin();await flush();assert.equal(posts().length,1);
});
test('手動重新整理不會把別人的最新任務當成剛獲接納的任務；未知終態不開放寫入',async()=>{
    const {a,handlers,posts}=fixture();a.openDeckAdmin();await flush();
    handlers['deck-update/daily']=()=>response({run_id:'our-daily'},202);
    handlers['deck-update/status']=()=>task({mode:'daily',running:true,run_id:'our-daily',progress:20});
    a.dailyUpdateBotCount.value=4;await a.startDailyUpdate();await flush();
    assert.deepEqual(posts()[0].body,{bot_count:4});assert.equal(a.dailyUpdateState.progress,20);
    handlers['deck-update/status']=()=>task({mode:'history',running:true,run_id:'not-ours',progress:98});
    handlers['auto-update/jobs/our-daily']=()=>response({job:{run_id:'our-daily',pipeline:'jp_decks.daily',status:'running',attempt:2}});
    a.refreshSource();await flush();assert.equal(a.dailyUpdateState.run_id,'our-daily');
    assert.equal(a.dailyUpdateState.attempt,2);assert.equal(a.sourceTaskRows.value[0].progress,null);
    handlers['auto-update/jobs/our-daily']=()=>response({job:{run_id:'our-daily',pipeline:'jp_decks.daily',status:'invalid'}});
    a.refreshSource();await flush();assert.equal(a.sourceTaskRows.value[0].status,'unknown');
    await a.startMapping();assert.equal(posts().length,1);
});
test('整理佇列未清、進度未知都阻止重設；恢復後才可確認，不捏造快照',async()=>{
    const {a,handlers,posts}=fixture();a.openLimitlessAdmin();await flush();
    handlers['limitless-meta/annotate/status']=()=>task({running:false,queued:['pending']});
    await a.pollFormatAnnotateStatus();await a.runMonthlyFormatBriefs();assert.equal(posts().length,0);
    handlers['limitless-meta/annotate/status']=()=>response({},503);await a.pollFormatAnnotateStatus();
    assert.equal(a.formatAnnotateStatus.value.connectionStatus,'unknown');
    Object.assign(a.sourceRisk,{phrase:'重設 Meta',acknowledged:true});await a.resetFormatMetaData();assert.equal(posts().length,0);
    handlers['limitless-meta/annotate/status']=()=>task({running:false});await a.pollFormatAnnotateStatus();
    handlers['limitless-meta/reset']=()=>response({deleted_briefs:4,deleted_caches:0,backup_id:null,reset_epoch:3});
    await a.resetFormatMetaData();await flush();assert.equal(posts().length,1);assert.match(a.sourceNotice.text,/快照：未確認/);
    assert.equal(a.sourceRisk.phrase,'');assert.equal(a.sourceRisk.acknowledged,false);
});
