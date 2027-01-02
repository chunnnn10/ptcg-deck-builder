'use strict';
// Real Vue reactivity, deck manager, journal and workspace; no DOM, network or real storage.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = ['vendor/vue-3.5.40.global.prod', 'deck_codec', 'editor_session', 'deck_manager', 'editor_sharing', 'workspace']
    .map(name => readFileSync(path.join(__dirname, '../../frontend/js', name + '.js'), 'utf8')).join('\n');
const plain = obj => JSON.parse(JSON.stringify(obj));
const line = (printingId, qty = 1) => ({ printingId, qty });
const documentA = { schemaVersion: 2, title: '甲', format: 'free', rulesVersion: 'r1', sourceRef: { code: 'X', rows: [3] },
    lines: [line('tw:1', 2), line('jp:jp1'), line('tw:1')], unresolved: [{name:'待核', qty:2, note:{line:9}}] };
const count = doc => [...doc.lines, ...doc.unresolved].reduce((n, row) => n + row.qty, 0);
const json = (data, status = 200) => ({ status, ok: status === 200, json: async () => plain(data) });
const storage = () => {
    const rows = new Map();
    return { get length() { return rows.size; }, key: i => [...rows.keys()][i], getItem: k => rows.get(k) ?? null,
        setItem: (k, v) => rows.set(k, v), removeItem: k => rows.delete(k) };
};
function studio(t, fetch, localStorage = storage(), sessionStorage = storage()) {
    const env = { fetch, localStorage, sessionStorage, setTimeout, clearTimeout, AbortController, confirm: () => true };
    vm.runInNewContext(source + `\nconst dm = useDeckManager();
        const ws = useWorkspace(dm.deck, dm.currentDeckName, Vue.ref(true), {deckSession:dm});
        Object.assign(globalThis, {dm,ws,WorkspaceSession,EditorJournal,EditorAPI});`, env);
    t.after(() => env.ws.setAccount(null)); // dispose any scheduled editor timers
    return env;
}
const W = '/api/workspace/item';
function server(editReply = () => {}) {
    const calls = [];
    const original = {id:'A', type:'deck', revision:1, name:'甲', parent_id:null, content:documentA, card_count:6};
    const fetch = async (url, init) => {
        const body = init.body && JSON.parse(init.body);
        if (url === '/api/deck/validate') return json({success:true, validation:{}, faces:{}});
        if (url === '/api/workspace') return json({success:true, workspace:[original]});
        if (init.method === 'GET' && url.endsWith('/timeline')) return json({success:true, timeline:[{id:'T',item_id:'A'}]});
        if (init.method === 'GET') return json({success:true, item:original});
        calls.push({ url, body, account:init.headers['X-Workspace-Account'] });
        const content = plain(body.content || documentA), id = url === W ? 'copy' : 'A';
        const revision = (body.base_revision || 0) + 1, card_count = count(content);
        const ack = {success:true, request_id:body.request_id, revision, timeline:{item_id:id,revision,card_count},
            validation:{structure_ok:true,ok:false,total_cards:card_count},
            item:{...original,id,revision,card_count,name:body.name || original.name,content}};
        if (url.endsWith('/restore')) Object.assign(ack, {content:plain(documentA),restored_from:'T'});
        return (await editReply(ack, calls.length)) || json(ack);
    };
    return {calls, fetch, original};
}

for (const [label, change] of Object.entries({
    '替換同張數印刷': ack => { ack.item.content.lines[0].printingId = 'tw:2'; },
    '替換未解原文': ack => { ack.item.content.unresolved[0].note.line++; },
    '錯誤驗證張數': ack => { ack.validation.total_cards--; },
    '缺少結構驗證': ack => { delete ack.validation.structure_ok; },
    '時間軸張數不同': ack => { ack.timeline.card_count = 0; }
})) test(`PUT ${label}：不可確認；同一要求重試可接受伺服器重排鍵序`, async t => {
    const api = server((ack, n) => {
        if (n === 1) change(ack);
        else ack.item.content = Object.fromEntries(Object.entries(ack.item.content).reverse());
    });
    const {ws, dm, localStorage} = studio(t, api.fetch);
    await ws.setAccount({id:'甲'});
    const tab = await ws.openDeck(api.original);
    dm.addToDeck({printingId:'prov:X'});
    assert.equal(await ws.saveCurrentDeck(), false);
    assert.deepEqual([tab.dirty, tab.baseRevision, tab.ackedSeq, tab.syncError.retryable], [true,1,0,true]);
    assert.equal(localStorage.length, 1);
    assert.equal(await ws.saveCurrentDeck(), true);
    assert.deepEqual(api.calls[0], api.calls[1]);
    assert.equal(localStorage.length, 0);
});

test('另存副本及還原：拒絕同張數不同內容；慢回應只更新來源分頁，保留待核資料', async t => {
    const gate = Promise.withResolvers(), sent = Promise.withResolvers();
    const api = server(async (ack, n) => {
        if (n === 1 || n === 3) ack.item.content.lines.push(ack.item.content.lines.shift());
        if (n === 4) { sent.resolve(); await gate.promise; }
    });
    const {dm, ws} = studio(t, api.fetch);
    await ws.setAccount({id:'甲'});
    const a = await ws.openDeck(api.original);
    const entry = {id:'T',item_id:'A'};
    await ws.loadTimeline();
    assert.equal(await ws.restoreTimeline(entry), false);
    assert.equal(a.baseRevision, 1);
    assert.equal(await ws.restoreTimeline(entry), true);
    assert.equal(a.baseRevision, 2);
    ws.saveAsNewDeck(); ws.wsModal.name = '副本';
    assert.equal(await ws.submitWsModal(), false);
    assert.equal(ws.wsModal.uncertain, true);
    const copying = ws.submitWsModal();
    await sent.promise;
    const b = dm.openImportedDeckTab({title:'乙',cards:[{printingId:'other'}]});
    gate.resolve();
    assert.equal(await copying, true);
    assert.equal(dm.activeDeckTab.value, b);
    const copy = dm.deckTabs.value.find(tab => tab.workspaceItemId === 'copy');
    assert.deepEqual(plain(copy.meta), plain(a.meta));
    assert.deepEqual(plain(copy.deck.map(c => c.printingId)), ['tw:1','tw:1','jp:jp1','tw:1']);
    assert.deepEqual(api.calls[0], api.calls[1]);
    assert.deepEqual(api.calls[2], api.calls[3]);
    assert.equal(a.workspaceItemId, 'A');
});

test('舊本機 instances：未有印刷嘅原文要連同既有待核行還原，不可被註冊分頁時覆寫掉', async t => {
    const {ws, EditorJournal, localStorage} = studio(t);
    const journal = new EditorJournal('guest', assert.fail);
    const row = {owner:'guest',draftId:'local',title:'舊檔',instances:[{card_id:'01'}, {jp_name:'原文', set_number:'7'}],
        meta:{format:'free',unresolved:[{name:'待定',qty:3}]}};
    const key = journal.prefix + row.draftId;
    localStorage.setItem(key, JSON.stringify(row));
    const tab = ws.recoverLocalDraft(row);
    assert.equal(ws.tabCount(tab), 5);
    assert.deepEqual(plain(tab.meta.unresolved).map(x => [x.name,x.qty]).sort(), [['原文',1],['待定',3]].sort());
    assert.equal(count(JSON.parse(localStorage.getItem(key)).document), 5);
});

test('重開後同一序號的 pending 不能用另一印刷覆蓋草稿', async t => {
    const api = server((_ack,n) => n === 1 ? json({},500) : null);
    const {dm, ws, localStorage} = studio(t, api.fetch);
    await ws.setAccount({id:'甲'});
    await ws.openDeck(api.original);
    dm.addToDeck({printingId:'recent'});
    assert.equal(await ws.saveCurrentDeck(), false);
    await ws.setAccount(null);
    const key = localStorage.key(0), record = JSON.parse(localStorage.getItem(key));
    record.pending.content.lines.at(-1).printingId = 'different';
    localStorage.setItem(key, JSON.stringify(record));
    await ws.setAccount({id:'甲'});
    const restored = dm.activeDeckTab.value;
    assert.equal(restored.deck.at(-1).printingId, 'recent');
    assert.match(restored.syncError.message, /待送版本/);
    dm.addToDeck({printingId:'later'});
    assert.equal(await ws.saveCurrentDeck(), false);
    assert.equal(api.calls.length, 1);
    assert.equal(restored.dirty, true);
    assert.equal(JSON.parse(localStorage.getItem(key)).document.lines.at(-2).printingId, 'recent');
});

test('無法復原的逐張備份不能覆寫可用版本或放行離開', async t => {
    const {dm,ws,localStorage} = studio(t);
    const tab = dm.openImportedDeckTab({title:'待查', cards:[{printingId:'x'}]});
    const key = localStorage.key(0), saved = localStorage.getItem(key);
    tab.deck.push({id:'y', count:4}); // a broken instance list: neither expand nor silently lose three
    assert.equal(ws.prepareLeave(),false);
    assert.match(tab.localIssue,/未有覆寫/);
    assert.equal(localStorage.getItem(key),saved);
    tab.deck.pop();
    assert.equal(ws.prepareLeave(),true);
    assert.equal(tab.localIssue,'');
});

test('時間軸的 120 字上限不能將最後一個 Unicode 字元截斷', async t => {
    const api = server();
    const {dm,ws} = studio(t,api.fetch);
    await ws.setAccount({id:'甲'});
    await ws.openDeck(api.original);
    dm.markActiveTabDirty('字'.repeat(119)+'🂡尾');
    assert.equal(await ws.saveCurrentDeck(),true);
    assert.equal(api.calls[0].body.timeline_action,'字'.repeat(119)+'🂡');
});

test('雙視窗改動、配額不足後重試及過期帳戶不得污染本機草稿', async t => {
    const local = storage();
    const {WorkspaceSession} = studio(t, null, local);
    const open = (owner, id, localId) => {
        const tab = {id:'tab',title:id,dirty:true,deck:[{printingId:id}],meta:{},localId,editSeq:1,ackedSeq:0};
        const s = new WorkspaceSession(owner,{deckTabs:{value:[tab]}},{storageWarning:assert.fail});
        s.register(tab);
        return {s,tab};
    };
    const a = open('user:a','one');
    assert.equal(a.s.journal.persist(a.tab),true);
    const first = a.tab.localId;
    const b = open('user:a','two',first);
    b.s.journal.list(); b.s.journal.persist(b.tab);
    a.s.journal.list(); // a storage event is not permission to clobber the newer row
    const store = local.setItem;
    local.setItem = () => { throw Error('full'); };
    assert.equal(a.s.journal.persist(a.tab),false);
    assert.equal(a.tab.localId,first);
    local.setItem = store;
    assert.equal(a.s.journal.persist(a.tab),true);
    assert.notEqual(a.tab.localId,first);
    assert.deepEqual(plain(b.s.journal.list()).map(r => r.title).sort(),['one','two']);
    const c = open('user:a.b','new');
    assert.equal(c.s.journal.persist(a.tab),false);
    assert.equal(await c.s.save(a.tab),false);
    assert.equal(c.s.journal.list().length,0);
    a.s.dispose();
    await assert.rejects(a.s.command('POST', W, {name:'舊草稿'}, assert.fail));
    assert.equal(a.s.journal.readWindow('requests',[]).length,0);
});

test('儲存期間切換帳戶：遲到 ACK 不能觸碰新草稿，原帳戶明示重試才可補送', async t => {
    const gate = Promise.withResolvers(), sent = Promise.withResolvers();
    const api = server(async (_ack,n) => { if (n === 1) { sent.resolve(); await gate.promise; } });
    const {ws, dm} = studio(t,api.fetch);
    await ws.setAccount({id:'甲'});
    const a = await ws.openDeck(api.original);
    dm.addToDeck({printingId:'x'});
    const saving = ws.saveCurrentDeck(); await sent.promise;
    await ws.setAccount({id:'乙'});
    assert.equal(ws.localDrafts.value.length,0);
    const b = dm.openImportedDeckTab({title:'新草稿',cards:[{printingId:'b'}]});
    gate.resolve();
    assert.equal(await saving,false);
    assert.equal(a.dirty,true);
    assert.equal(dm.activeDeckTab.value,b);
    assert.equal(b.deck[0].printingId,'b');
    await ws.setAccount({id:'甲'});
    assert.equal(dm.activeDeckTab.value.paused,true);
    assert.equal(api.calls.length,1);
    assert.equal(await ws.saveCurrentDeck(),true);
    assert.deepEqual(api.calls[0],api.calls[1]);
    assert.equal(api.calls[0].account,encodeURIComponent('甲'));
});

test('卡面只接受同一批請求的精確印刷；補回卡面時清除上一次缺圖狀態', async t => {
    let i = 0;
    const requests = [];
    const {DeckCodec:codec} = studio(t,async (_url,init) => {
        const {content} = JSON.parse(init.body); requests.push(content);
        const faces = i++ === 0 ? {'tw:1':{printingId:'tw:1',name:'甲',qty:4}} :
            {'tw:1':{printingId:'tw:1',name:'錯批'}, 'tw:257':{printingId:'tw:257',name:'乙'}};
        return json({success:true, validation:{}, faces});
    });
    const cards = Array.from({length:257},(_,k) => codec.instance({printingId:`tw:${k+1}`,catalogMissing:true}));
    const updated = await codec.hydrate([...cards,cards[0]]);
    assert.deepEqual(requests.map(rows => rows.length),[256,1]);
    assert.equal(updated[0].name,'甲');
    assert.ok(!updated[0].catalogMissing && !updated[256].catalogMissing && updated[1].catalogMissing);
    assert.equal(updated[0].uniqueId,cards[0].uniqueId);
    assert.equal(cards[0].catalogMissing,true);
    assert.equal(count(codec.encode(updated)),258);
});

test('逐張編碼同解碼一致拒絕畸形資料，先計入未解行再檢查一萬張上限', async t => {
    const {DeckCodec:c} = studio(t);
    for (const card of [{printingId:'',id:'fallback'},{id:'a',card:{count:3}}, {id:'a',missing:true}])
        assert.throws(() => c.encode([card]));
    assert.throws(() => c.encode([],{unresolved:[{qty:2, name:'甲',card_id:true}]}));
    assert.throws(() => c.encode([],{unresolved:[{qty:2, name:'甲',card:{count:3}}]}));
    const raw = {schemaVersion:2,lines:[line('A',9999)],unresolved:[{name:'待查',qty:1,image_file:''}]};
    const {cards,meta} = c.decode(raw);
    assert.equal(count(c.encode(cards,meta)),10000);
    assert.ok(!('image_file' in meta.unresolved[0]));
    assert.throws(() => c.encode([...cards,c.instance({id:'B'})],meta));
    raw.unresolved[0].qty++;
    assert.throws(() => c.decode(raw));
});

test('改名 ACK 夾帶不同印刷，不得推進版本及讓下一次自動儲存覆蓋雲端', async t => {
    const api = server((ack, n) => { if (n === 1) ack.item.content.lines[0].printingId = 'unseen'; });
    const {ws, dm} = studio(t, api.fetch);
    await ws.setAccount({id:'甲'});
    const tab = await ws.openDeck(api.original);
    ws.openRenameModal(ws.workspaceTree.value[0]);ws.wsModal.name = '乙';
    assert.equal(await ws.submitWsModal(),false);
    assert.deepEqual([tab.title,tab.baseRevision,tab.deck[0].printingId],['甲',1,'tw:1']);
    assert.equal(await ws.submitWsModal(),true);
    assert.deepEqual(api.calls[0],api.calls[1]);
    assert.deepEqual([dm.currentDeckName.value,tab.baseRevision],['乙',2]);
});

for (const edited of [false,true]) test(`儲存中已見 v3，舊 v2 ACK 不可清走本機副本或再寫，後續修改=${edited}`, async t=>{
    const gate=Promise.withResolvers(), sent=Promise.withResolvers();
    const api=server(async (ack,n)=>{if(n===1){sent.resolve();await gate.promise;}});
    const {ws,dm,localStorage}=studio(t,api.fetch);
    await ws.setAccount({id:'甲'});
    const a=await ws.openDeck(api.original);
    dm.addToDeck({printingId:'sent'});
    const saving=ws.saveCurrentDeck();await sent.promise;
    if(edited) dm.addToDeck({printingId:'later'});
    api.original.revision=3;assert.equal(await ws.loadWorkspace(),true);
    gate.resolve();assert.equal(await saving,false);
    assert.equal(api.calls.length,1);assert.equal(localStorage.length,1);
    await ws.setAccount(null);await ws.setAccount({id:'甲'});
    const reopened=dm.activeDeckTab.value;
    assert.deepEqual([reopened.localId,reopened.dirty,reopened.syncError.revision,reopened.deck.at(-1).printingId],
        [a.localId,true,3,edited?'later':'sent']);
    assert.equal(await ws.openWsConflict(),true);assert.equal(await ws.submitWsModal(),true);
    assert.equal(ws.localDrafts.value[0].document.lines.at(-1).printingId,edited?'later':'sent');
});
