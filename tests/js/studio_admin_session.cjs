'use strict';
// node --test tests/js/studio_admin_session.cjs
// Resolve requests out of order against the real Vue watchers and shared admin loader.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {readFileSync} = require('node:fs');
const tick = () => new Promise(resolve => setImmediate(resolve));
const summaryPath = '/api/admin/auto-update/overview';
const summary = {overview:{as_of:'2027-01-02 05:00', jobs:[], dates:{}}};

function setup(t) {
    const queue = [];
    const sandbox = vm.createContext({setTimeout,clearTimeout,AbortController,URLSearchParams,URL,
        // Ignore abort in the transport so late responses still reach the code under test.
        fetch:(url,init) => new Promise(resolve => queue.push({url,signal:init?.signal,resolve}))});
    for (const file of ['vendor/vue-3.5.40.global.prod','admin_function','studio_admin']) {
        vm.runInContext(readFileSync(`frontend/js/${file}.js`,'utf8'),sandbox);
    }
    sandbox.document = {getElementById:()=>null,querySelector:()=>null, addEventListener(){}, removeEventListener(){}};
    const {ref} = sandbox.Vue;
    const operator = id => ({id,is_admin:true,role:'admin'});
    const auth = {authGeneration:ref(1),user:ref(operator('A'))};
    const admin = sandbox.useAdminUpdate(auth);
    const vmCenter = sandbox.useAdminCenter({auth,adminFunction:admin,cardManager:{showAddCardModal:ref(false)},
        ioManager:{showLimitlessDeckLibrary:ref(false)},deckManager:{activeDeckTabId:ref('first')},
        workspace:{getSessionId:()=>1,sessionExpired:ref(false)},isDesktop:ref(true),showMenu:ref(false),announce(){}});
    const {adminCenter:center,openAdminCenter:open} = vmCenter;
    vmCenter.adminCenterDialog.value = {close(){},showModal(){},querySelector:()=>null};
    const respond = async (url,body,status=200) => {
        const index = queue.findIndex(r => r.url.split('?')[0] === url);
        assert.notEqual(index,-1,`未有請求 ${url}`);
        queue.splice(index,1)[0].resolve({ok:status===200,status,json:async()=>({success:status===200,...body})});
        await tick();
    };
    const switchAccount = () => {auth.user.value=operator('B'); auth.authGeneration.value++; open();};
    t.after(()=>{center.leave();assert.deepEqual(queue.map(item=>item.url),[]);});
    open();
    return {admin,center,queue,respond,switchAccount};
}

test('重試成功後才抵達的舊身分核對不得關閉中心或清空新摘要',async t=>{
    const {center,queue,respond} = setup(t);
    await respond(summaryPath,{},503);
    const check = queue[0];
    assert.equal(check.url,'/api/auth/user');
    center.refresh();
    assert.equal(check.signal.aborted,true);
    await respond(summaryPath,summary);
    await respond(check.url,{is_authenticated:false});
    assert.ok(center.allowed && !center.failure);
    assert.equal(center.snapshot.as_of,summary.overview.as_of);
});

test('用戶面板只讀名單；換帳後舊名單不彈出健康視窗',async t=>{
    const {admin,center,queue,respond,switchAccount} = setup(t);
    await respond(summaryPath,summary);
    const loading = center.launch('users');
    assert.deepEqual(queue.map(r=>r.url),['/api/admin/users']);
    switchAccount();
    await respond(summaryPath,summary);
    await respond('/api/admin/users',{users:[{id:'test',username:'Sample'}]});
    await loading;
    assert.equal(admin.showDataHealthModal.value,false);
    assert.equal(admin.dataHealthState.report,null);
    assert.equal(admin.adminUsers.value.length,0);
    assert.ok(center.snapshot);
});

test('標籤不預取 AI 設定；換帳後新標籤頁不接收前一人的設定及覆核結果',async t=>{
    const {admin,center,queue,respond,switchAccount} = setup(t);
    await respond(summaryPath,summary);
    await center.launch('roles');
    assert.equal(admin.showDeckAdmin.value,true);
    assert.ok(!queue.some(x=>x.url.endsWith('/ai-settings')));
    const loading = admin.enterLabelPage('ai');
    assert.ok(queue.some(x=>x.url.endsWith('/ai-settings')));
    switchAccount();
    await respond(summaryPath,summary);
    assert.equal(admin.showDeckAdmin.value,false);
    await center.launch('roles');
    assert.equal(admin.showDeckAdmin.value,true);
    await respond('/api/admin/card-roles/status',{status:{running:false}});
    await respond('/api/admin/card-roles/list',{total:1,tags:[{id:1,role:'draw',status:'pending'}]});
    await respond('/api/admin/ai-settings',{settings:{AI_MODEL:'fixture-model'}});
    await loading;
    assert.equal(admin.cardRoleList.value.length,0);
    assert.equal(admin.aiSettingsForm.AI_MODEL,'');
    await respond('/api/admin/card-roles/status',{status:{running:false},queue:{pending:0,approved:0,rejected:0}});
    await respond('/api/admin/card-roles/list',{total:0,tags:[]});
    assert.equal(admin.labelDesk.page,'review');
});

test('空批次不當作已成功同步；缺項、空字串、負數與明確零分開',async t=>{
    const {center,respond} = setup(t);
    await respond(summaryPath,{overview:{jobs:[{pipeline:'limitless.history',status:'no_change',
        planned_count:0,changed:0,failed:'',pending:-1,unchanged:null}]}});
    const [job] = center.displayedJobs;
    assert.equal(job.tone,'neutral');
    assert.match(job.details[0],/沒有計劃處理的項目/);
    assert.deepEqual(Object.values(job.metrics),[0,'未知','未知','未知']);
    assert.ok(center.sources.every(source=>source.value==='未知'));
});

test('release_admin：上次空批不能遮蓋今次等候派工或失敗；已核實無變動仍算完成',async t=>{
    const {center,respond} = setup(t);
    await respond(summaryPath,{overview:{jobs:[
        {pipeline:'limitless',status:'waiting',last_status:'no_change',planned_count:0},
        {pipeline:'jp_decks.daily',status:'failed',planned_count:0,run_id:'retry-shop'},
        {pipeline:'card_db',status:'no_change',planned_count:1,unchanged:1}
    ]}});
    assert.equal(center.displayedJobs.length,2);
    const [waiting,failed] = center.displayedJobs;
    assert.match(waiting.details[0],/尚未派工/);
    assert.match(failed.details[0],/核對錯誤/);
    assert.equal(failed.id,'retry-shop');
    assert.equal(center.sources[0].job.tone,'complete');
});

test('日更及補漏按實際啟用狀態分開顯示；資料不完整不是全部停用',async t=>{
    const {center,respond} = setup(t);
    const jobs = ['card_db','jp_decks.daily','limitless','jp_decks.history','limitless.history']
        .map(pipeline=>({pipeline,enabled:false,status:'disabled'}));
    await respond(summaryPath,{overview:{jobs,interval:60}});
    assert.equal(center.schedule.daily,false);
    assert.equal(center.schedule.history,false);
    center.refresh();
    await respond(summaryPath,{overview:{jobs:[...jobs.slice(0,3),{pipeline:'jp_decks.history'}]}});
    assert.equal(center.schedule.daily,false);
    assert.equal(center.schedule.history,null);
    center.refresh();
    await respond(summaryPath,{overview:{jobs:[{pipeline:'jp_decks.history',enabled:true}]}});
    assert.equal(center.schedule.daily,null);
    assert.equal(center.schedule.history,true);
});
