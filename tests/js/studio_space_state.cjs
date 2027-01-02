'use strict';
// Use the locally pinned Vue reactivity + production workspace, codec, journal and tab manager.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = name => fs.readFileSync('frontend/js/' + name + '.js', 'utf8');
const scripts = ['deck_codec','deck_manager','editor_session','editor_sharing','workspace'].map(source).join('\n');
const W = '/api/workspace/item/';
const doc = (id,qty=1) => ({schemaVersion:2,lines:[{printingId:id,qty}]});
const item = (id,revision=1) => ({id,type:'deck',name:id,parent_id:null,revision,card_count:1,content:doc(id)});
function store() {
    const entries = new Map();
    return {get length(){return entries.size;},key:i=>[...entries.keys()][i],getItem:k=>entries.get(k)??null,
        setItem:(k,v)=>entries.set(k,v),removeItem:k=>entries.delete(k)};
}
function setup(t){
    const writes=[], gates=new Map(), sessionStorage=store(),localStorage=store(), events={};
    const hold=url=>{
        const start=Promise.withResolvers(), gate=Promise.withResolvers();
        gates.set(url,{start,gate});return {arrived:start.promise,release:gate.resolve};
    };
    const state={tree:[item('A'),item('B')],items:{A:item('A'),B:item('B')}};
    async function fetch(url,init){
        const id=url.split('/')[4], method=init.method;
        const reply=data=>({ok:true,json:async()=>({success:true,...data})});
        if(url==='/api/deck/validate')return reply({validation:{},faces:{}});
        if(method!=='GET'){
            writes.push({url,body:JSON.parse(init.body)});
            if (state.write) return reply(state.write(url,writes.at(-1).body));
            return {ok:false,status:409,json:async()=>({error:'revision_conflict',current_revision:state.conflictRevision ?? 2})};
        }
        if (state.offline && url==='/api/workspace') throw Error('offline');
        const result=structuredClone(url==='/api/workspace'?{workspace:state.tree}:url.endsWith('/timeline')?{timeline:[]}:{item:state.items[id]});
        if(gates.has(url)){
            const {start,gate}=gates.get(url);gates.delete(url);start.resolve();await gate.promise;
        }
        return reply(result);
    }
    const box=vm.createContext({console,fetch,sessionStorage,localStorage,AbortController,clearTimeout,setTimeout,confirm:()=>true});
    vm.runInContext(source('vendor/vue-3.5.40.global.prod'),box);
    box.window={innerWidth:1440,addEventListener:(type,cb)=>events[type]=cb,removeEventListener:()=>{}};
    box.document={addEventListener:()=>{},removeEventListener:()=>{},querySelector:()=>null};
    box.Vue.onMounted=fn=>fn(); box.Vue.onUnmounted=fn=>t.after(fn);
    vm.runInContext(scripts+`\nglobalThis.dm=useDeckManager(); globalThis.ws=useWorkspace(dm.deck,dm.currentDeckName,Vue.ref(true),{deckSession:dm});`,box);
    return {ws:box.ws,dm:box.dm,hold,writes,state,events,sessionStorage,localStorage};
}

test('重開清單的慢讀取未完成就離頁，未回應文件仍可再開；編輯後舊焦點要求失效',async t=>{
    const {ws,dm,events,sessionStorage,hold,writes}=setup(t);
    const key='ptcg.editor.v1.user%3Aa.open';
    sessionStorage.setItem(key,JSON.stringify([{draftId:'a',itemId:'A',active:true},{draftId:'b',itemId:'B',active:false}]));
    const first=hold(W+'A'); const loading=ws.setAccount({id:'a'}); await first.arrived;
    await new Promise(r=>setImmediate(r)); events.pagehide();
    assert.deepEqual(JSON.parse(sessionStorage.getItem(key)).map(r=>r.itemId).sort(),['A','B']);
    dm.addToDeck({printingId:'local'});first.release();await loading;
    assert.equal(dm.activeDeckTab.value.workspaceItemId,null);
    assert.equal(dm.deck.value[0].printingId,'local');assert.equal(writes.length,0);
});

test('較新的清單回應先到；損壞樹或重複 ID 不可取代上次有效內容',async t=>{
    const {ws,state,hold}=setup(t);await ws.setAccount({id:'a'});
    const first=hold('/api/workspace');const pending=ws.loadWorkspace();await first.arrived;
    state.tree=[item('B',3)];assert.equal(await ws.loadWorkspace(),true);first.release();assert.equal(await pending,false);
    state.tree=[item('B',3),item('B',4)];assert.equal(await ws.loadWorkspace(),false);
    assert.equal(ws.workspaceTree.value.length,1);assert.equal(ws.workspaceTree.value[0].revision,3);
    assert.ok(ws.treeIssue.value);
});

test('取消慢速衝突核對後切換戶口，舊回應不能重開對話或改寫草稿',async t=>{
    const {ws,dm,state,hold,writes}=setup(t);await ws.setAccount({id:'a'});
    const a=await ws.openDeck(item('A'));dm.addToDeck({printingId:'mine'});await ws.saveCurrentDeck();
    assert.equal(a.syncError.status,409);state.items.A=item('A',2);
    const first=hold(W+'A');const conflict=ws.openWsConflict(a);await first.arrived;
    ws.cancelWsModal();state.tree=[];await ws.setAccount({id:'b'});ws.createLocalDraft();first.release();
    assert.equal(await conflict,false);assert.equal(ws.wsModal.mode,'localNew');assert.equal(ws.wsModal.remote,null);
    assert.equal(ws.wsModal.error,'');assert.equal(ws.localDrafts.value.length,0);assert.equal(writes.length,1);
    await ws.setAccount({id:'a'});assert.equal(dm.deck.value[1].printingId,'mine');assert.equal(dm.activeDeckTab.value.paused,true);
});

test('唯讀詳細資料與張數不符均保留原文；合法零張可開啟',async t=>{
    const {ws,state,writes}=setup(t);await ws.setAccount({id:'a'});
    state.items.A.card_count=0;
    const a=await ws.openDeck(item('A'));assert.equal(a.readOnly,true);assert.match(a.rawContent,/printingId/);
    assert.equal(ws.saveAsNewDeck(),false);assert.equal(ws.saveCurrentDeck(),false);
    state.items.B.content=[];state.items.B.card_count=0;
    const b=await ws.openDeck(item('B'));assert.equal(b.readOnly,false);assert.equal(b.deck.length,0);assert.equal(writes.length,0);
});

test('成功建立及移動後清單讀取失敗，仍按已確認的目的地顯示；唯讀資料夾不能作為目的地',async t=>{
    const {ws,state,writes}=setup(t);await ws.setAccount({id:'a'});
    state.offline=true;
    state.write=(url,body)=>({request_id:body.request_id,revision:1,
        timeline:{item_id:'folder',revision:1,card_count:0},
        item:{id:'folder',type:'folder',name:body.name,revision:1,parent_id:null,card_count:0}});
    ws.createNewFolder(null);assert.equal(await ws.submitWsModal(),true);
    const folder=ws.workspaceTree.value.find(node=>node.id==='folder');
    assert.equal(folder.name,'新資料夾');assert.ok(ws.treeIssue.value);
    folder.read_only=true;
    assert.equal(ws.moveItem('A','folder'),false);assert.equal(writes.length,1);
    folder.read_only=false;
    state.write=(url,body)=>({request_id:body.request_id,revision:2,validation:{structure_ok:true,total_cards:1},
        timeline:{item_id:'A',revision:2,card_count:1},item:{...item('A',2),parent_id:body.parent_id}});
    assert.equal(await ws.moveItem('A','folder'),true);
    assert.equal(folder.children[0].id,'A');assert.equal(folder.children[0].revision,2);
    assert.equal(ws.workspaceTree.value.some(node=>node.id==='A'),false);
    assert.equal(ws.workspaceTree.value.some(node=>node.id==='B'),true);
});

test('版本衝突：無空間先保留原稿，騰出空間後以獨立可還原的草稿備份再接收雲端',async t=>{
    const {ws,dm,state,localStorage,writes}=setup(t);await ws.setAccount({id:'a'});
    const a=await ws.openDeck(item('A'));dm.addToDeck({printingId:'mine'});await ws.saveCurrentDeck();
    state.items.A=item('A',2);
    assert.equal(await ws.openWsConflict(a),true);
    const save=localStorage.setItem;
    localStorage.setItem=()=>{throw Error('quota');};
    assert.equal(await ws.submitWsModal(),false);assert.match(ws.wsModal.error,/未能建立本機備份/);
    assert.equal(a.deck[1].printingId,'mine');assert.ok(a.dirty);
    localStorage.setItem=save;
    assert.equal(await ws.reviewConflict(),true);
    assert.equal(await ws.submitWsModal(),true,ws.wsModal.error);
    assert.equal(a.deck.length,1);assert.equal(a.dirty,false);
    assert.equal(ws.localDrafts.value.length,1);
    const backup=ws.localDrafts.value[0];
    assert.match(backup.title,/本機備份/);assert.ok(!backup.item && !backup.pending);
    assert.equal(backup.document.lines[1].printingId,'mine');assert.equal(writes.length,1);
});

test('409 後才到的舊清單不可降低已知雲端版本，重開草稿也要保留這道界線',async t=>{
    const {ws,dm,state,writes,hold}=setup(t);await ws.setAccount({id:'a'});
    const a=await ws.openDeck(item('A'));
    state.tree=[item('A',2)];state.items.A=item('A',2);state.conflictRevision=3;
    const delayed=hold('/api/workspace');const reading=ws.loadWorkspace();await delayed.arrived;
    dm.addToDeck({printingId:'mine'});
    assert.equal(await ws.saveCurrentDeck(),false);
    assert.equal(a.syncError.revision,3);
    delayed.release();assert.equal(await reading,false);
    await ws.setAccount(null);await ws.setAccount({id:'a'});
    assert.equal(dm.activeDeckTab.value.syncError.revision,3);
    assert.equal(await ws.openWsConflict(),false);
    state.items.A=item('A',3);
    assert.equal(await ws.reviewConflict(),true);
    assert.equal(dm.deck.value[1].printingId,'mine');assert.equal(writes.length,1);
});

test('無聲寫失敗不可當作 409 已備份或放行切戶，原稿必須可重試',async t=>{
    const {ws,dm,state,localStorage}=setup(t);await ws.setAccount({id:'a'});
    const a=await ws.openDeck(item('A'));dm.addToDeck({printingId:'mine'});await ws.saveCurrentDeck();
    state.items.A=item('A',2);
    const key=localStorage.key(0), before=localStorage.getItem(key), save=localStorage.setItem;
    localStorage.setItem=()=>{};
    dm.addToDeck({printingId:'later'});
    assert.equal(ws.prepareLeave(),false);
    assert.equal(await ws.openWsConflict(),true);
    assert.equal(await ws.submitWsModal(),false);
    assert.equal(localStorage.getItem(key),before);
    assert.equal(a.dirty,true);assert.equal(a.deck.at(-1).printingId,'later');
    localStorage.setItem=save;
    assert.equal(await ws.reviewConflict(),true);assert.equal(await ws.submitWsModal(),true);
    assert.equal(ws.localDrafts.value[0].document.lines.at(-1).printingId,'later');
});

test('訪客、兩位會員及再回訪客：匯入副本與原稿獨立，復原後重讀保留待核原文及張數',async t=>{
    const {ws,dm,writes}=setup(t);await ws.setAccount(null);
    const pending={name:'待配對',qty:3,note:{original:'原文'}};
    const guest=dm.openImportedDeckTab({title:'訪客牌表',cards:[{printingId:'A'}],meta:{unresolved:[pending]}});
    await ws.setAccount({id:'a'});
    const copy=ws.recoverLocalDraft(ws.guestDrafts.value[0],true);
    assert.notEqual(copy.localId,guest.localId);assert.equal(copy.workspaceItemId,null);
    dm.addToDeck({printingId:'B'});dm.finishPending(copy.meta.unresolved[0],true);dm.undo();
    await ws.setAccount({id:'b'});assert.equal(ws.localDrafts.value.length,0);
    assert.equal(ws.guestDrafts.value[0].document.lines.length,1);
    await ws.setAccount({id:'a'});
    assert.equal(dm.canvasTotal.value,5);assert.equal(dm.activeDeckTab.value.meta.unresolved[0].note.original,'原文');
    await ws.setAccount(null);
    assert.equal(dm.canvasTotal.value,4);assert.equal(dm.activeDeckTab.value.localId,guest.localId);
    assert.equal(writes.length,0);
});

test('核對見 v4 後重讀或重試不可再用 v3 解決衝突',async t=>{
    const {ws,dm,state,writes}=setup(t);await ws.setAccount({id:'a'});
    const a=await ws.openDeck(item('A'));dm.addToDeck({printingId:'mine'});await ws.saveCurrentDeck();
    state.items.A=item('A',4);assert.equal(await ws.openWsConflict(),true);
    state.items.A=item('A',3);
    assert.equal(await ws.reviewConflict(),false);assert.equal(await ws.submitWsModal(),false);
    assert.equal(a.dirty,true);assert.equal(a.deck.at(-1).printingId,'mine');
    await ws.setAccount(null);await ws.setAccount({id:'a'});
    assert.equal(await ws.openWsConflict(),false);
    state.items.A=item('A',4);assert.equal(await ws.reviewConflict(),true);
    assert.equal(await ws.submitWsModal(),true);assert.equal(writes.length,1);
    assert.equal(ws.localDrafts.value[0].document.lines.at(-1).printingId,'mine');
});
