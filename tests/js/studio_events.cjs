'use strict';
// Exercise the session guards through IO's real composition without a browser.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const flush = () => new Promise(resolve => setImmediate(resolve));
const row = {combo_key:'a+b',label_zh:'雙星'};
const admin = {id:1,is_admin:true};
const existing = {...row,reset_epoch:5,revision:9,analysis:{gameplan:'舊版'}};
function setup(confirm=()=>true) {
    const calls = [], replies = [];
    const sandbox = vm.createContext({AbortController, setTimeout, clearTimeout, confirm,
        fetch:async (path, opts)=>{
            calls.push({path,method:opts.method,body:JSON.parse(opts.body || 'null'),signal:opts.signal});
            const {status=200,...response} = await replies.shift();
            return {ok:status===200,status,json:async()=>({success:status===200,...response})};
        }});
    for (const name of ['vendor/vue-3.5.40.global.prod','studio_events','io_manager']) {
        vm.runInContext(fs.readFileSync(`frontend/js/${name}.js`,'utf8'),sandbox);
    }
    sandbox.document = {querySelector:()=>null};
    const {ref} = sandbox.Vue, session=ref('one'), activeDeckTabId=ref('tab1');
    const io = sandbox.useIOManager(ref([]),()=>{},ref(''),{getSessionId:()=>session.value,deckSession:{activeDeckTabId}});
    io.showLimitlessDeckLibrary.value=true;
    io.limitlessField.value={reset_epoch:5};
    return {io,summary:io.studioEventBrief,session,activeDeckTabId,calls,replies};
}

test('只有明確的 brief not found 可建立摘要，須以第 0 版和當前重設版本提交',async()=>{
    const {summary,replies,calls}=setup();
    for (const failed of [{status:404,error:'database unavailable'},{status:500},{brief:{combo_key:'other'}}]) {
        replies.push(failed);
        summary.open(row); await flush();
        assert.ok(summary.state.error);
        assert.equal(summary.canEdit(admin),false);
    }
    replies.push({status:404,error:'brief not found'});
    summary.open(row); await flush();
    assert.equal(summary.canEdit(admin),true);
    summary.edit(admin);
    summary.state.draft.gameplan='新打法';
    for (const user of [null,{id:2,is_admin:false},{id:2,is_admin:'true'},{is_admin:true}]) {
        await summary.run('save',user);
    }
    assert.equal(calls.length,4);
    replies.push({brief:{...existing,revision:1,analysis:{gameplan:'新打法'}}},{reset_epoch:5},{briefs:[]});
    await summary.run('save',admin); await flush();
    assert.equal(calls[4].path,'/api/admin/limitless-meta/briefs/a%2Bb');
    assert.equal(calls[4].method,'PUT');
    assert.deepEqual(calls[4].body,{label_zh:'雙星',analysis:{gameplan:'新打法'},note:'manual edit',base_revision:0,reset_epoch:5});
    assert.equal(summary.original.gameplan,'新打法');
});

test('不帶入過期提案；切換分頁或帳戶後，不接納遲到的修訂或發出後續請求',async()=>{
    for (const target of ['session','activeDeckTabId']) {
        const context=setup(), {io,summary,calls,replies}=context;
        replies.push({brief:{...existing,pending_proposal:{gameplan:'過時'},proposal_base_revision:8}});
        summary.open(row); await flush();
        summary.edit(admin); summary.review(admin);
        assert.equal(summary.state.draft.gameplan,'舊版');
        assert.equal(summary.canSave(admin),false);
        let finish;
        replies.push(new Promise(resolve=>{finish=resolve;}));
        summary.state.message='更新';
        const pending=summary.run('revise',admin);
        assert.equal(calls[1].method,'POST');
        context[target].value='other';
        assert.equal(calls[1].signal.aborted,true);
        finish({brief:existing,reply:'遲到的修訂'}); await pending;
        assert.equal(io.showLimitlessDeckLibrary.value,false);
        assert.equal(summary.row,null);
        assert.equal(summary.state.history.length,0);
        assert.equal(calls.length,2);
    }
});

test('整理前先確認；範本直接更新時顯示新版，權限遭拒後同一登入不可重開編輯',async()=>{
    let confirmed=false;
    const {summary,calls,replies}=setup(message=>{
        assert.match(message,/人手範本/);
        return confirmed;
    });
    replies.push({brief:existing});
    summary.open(row); await flush();
    summary.edit(admin);
    await summary.run('annotate',admin);
    assert.equal(calls.length,1);
    confirmed=true;
    replies.push({running:false,last_key:row.combo_key,last_ok:true},
        {brief:{...existing,revision:10,analysis_source:'gold',verified:true,analysis:{gameplan:'人手範本'}}},
        {reset_epoch:5},{briefs:[]});
    await summary.run('annotate',admin); await flush();
    assert.equal(calls[1].method,'POST');
    assert.equal(calls[1].path,'/api/admin/limitless-meta/briefs/a%2Bb/annotate');
    assert.equal(summary.state.editing,false);
    assert.match(summary.state.notice,/已套用人手範本/);
    assert.equal(summary.original.gameplan,'人手範本');
    summary.edit(admin);
    summary.state.draft.gameplan='新內容';
    replies.push({status:403});
    await summary.run('save',admin);
    assert.equal(summary.state.denied,true);
    summary.close();
    replies.push({brief:existing});
    summary.open(row); await flush();
    assert.equal(summary.canEdit(admin),false);
});
