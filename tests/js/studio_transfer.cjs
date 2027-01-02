'use strict';
// Local Vue reactivity, real DeckCodec / editor commands. All responses are synthetic.
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');
const scripts = ['vendor/vue-3.5.40.global.prod','deck_codec','deck_manager','io_manager'].map(name=>
    new vm.Script(readFileSync(`frontend/js/${name}.js`,'utf8'),{filename:name}));
const array = rows => Array.from(rows,c=>c.printingId);
const reply = (data,status=200)=>({status,ok:status<400,json:async()=>data});
const face = id => ({printingId:id,card_id:id,name:'同名',card_type:'Pokémon'});
const snapshot = tab=>JSON.stringify([tab.id,tab.title,tab.deck,tab.meta,tab.historyIndex,tab.editSeq]);
function rig() {
    const calls = [],timers = new Map(), edits = [],alerts = [];
    const app = vm.createContext({console, URLSearchParams, AbortController, TextEncoder, TextDecoder,
        setTimeout(fn,ms) { timers.set(fn,ms); return fn; }, clearTimeout(fn) { timers.delete(fn); },
        confirm:()=>true,alert:m=>alerts.push(m),
        async fetch(url,opts={}) {
            const body = opts.body && JSON.parse(opts.body);
            calls.push({url,body,signal:opts.signal});
            const res = await app.respond?.(url,body);
            if (res) return res;
            if (url !== '/api/deck/validate') throw Error(`unexpected: ${url}`);
            const rows = body.include_faces ? body.content : [...body.content.lines,...body.content.unresolved];
            const total = rows.reduce((n,row)=>n+row.qty,0);
            const faces = Object.fromEntries(rows.filter(r=>r.printingId).map(r=>[r.printingId,face(r.printingId)]));
            return reply({success:true,faces,validation:{structure_ok:true,ok:total===60,total_cards:total}});
        }});
    scripts.forEach(script=>script.runInContext(app));
    const session = app.Vue.ref('A');
    const dm = app.useDeckManager();
    dm.onEdit((tab,action)=>edits.push(action));
    const io = app.useIOManager(dm.deck,dm.addToDeck,dm.currentDeckName,{
        deckSession:dm,getSessionId:()=>session.value,openImportedDeckTab:dm.openImportedDeckTab});
    const submit = (text,format='text',mode='new')=>{
        io.openImportModal(format); io.importText.value=text; io.setImportMode(mode); return io.startImport();
    };
    return {app,dm,io,submit,calls,edits,alerts,session,fire(ms) {
        const task = Array.from(timers.keys()).find(fn=>timers.get(fn)===ms);assert.ok(task);task();
    }};
}

test('讀取前限流：4 MiB 包括多位元組貼文、10,000 張、獨立搜尋數及錯誤行號',async()=>{
    const {io,submit,calls,edits} = rig();
    for (const [value,rule] of [
        ['　',/請輸入/],['\n甲 3張\n乙 0張',/第 3 行/],['甲 [TW|%00X] 2張',/第 1 行/],
        ['甲 1e3張',/張數/],['甲 2/3',/張數/],['甲 9999張\n乙 2張',/10,000/],['甲\n'.repeat(10001),/10,000/],
        [Array.from({length:129},(_,i)=>`第${i}款`).join('\n'),/128/],['甲'.repeat(1400000),/4 MB/],
        ['https://example.test','japanese'],['a'.repeat(129),'japanese']]) {
        await submit(value,typeof rule==='string' ? rule : 'text');
        assert.match(io.importError.value,typeof rule==='string'?/日本牌組碼/:rule);
        assert.equal(io.confirmImport(),false);
    }
    io.openImportModal('json');
    let reads = 0;
    await io.startImport({name:'過大.json',size:4*1024*1024+1,text:async()=>{reads++;return '[]';}});
    assert.match(io.importFileLabel.value,/過大/);
    assert.match(io.importError.value,/4 MB/);
    assert.equal(reads,0);assert.equal(calls.length,0);assert.equal(edits.length,0);
    await submit('甲 [TW|X] 10000張');
    assert.equal(io.importMissingNotice.value.total,10000);
    assert.equal(io.importMissingNotice.value.lines.length,1);
    io.cancelImport();
});

test('JSON 原檔重複欄位、NUL、壞版本、模糊舊張數及過深來源不可被靜默修正',async()=>{
    const {io,submit,calls} = rig();
    for (const raw of ['[{"printingId":"A","qty":2,"q\\u0074y":3}]','[{"card_id":"\\u0000"}]',
        '[{"card_id":"A","quantity":1e501}]','[{"card_id":"A","count":2},{"card_id":"A","count":2}]',
        '{"schemaVersion":1,"lines":[]}','{"schemaVersion":2,"lines":[{"printingId":"A","count":3}]}',
        '{"schemaVersion":2,"lines":[],"unresolved":[{"name":"乙","qty":1,"card_id":"id"}]}',
        '['.repeat(80)+'{}'+']'.repeat(80)]) {
        await submit(raw,'json');assert.ok(io.importError.value,raw);assert.equal(io.confirmImport(),false);
    }
    assert.equal(calls.length,0);
});

test('檔案失敗不可錯用舊內容；同檔重試，精確文字異畫及未解 roundtrip 不經名稱搜尋',async()=>{
    const {io,dm,calls} = rig();
    let attempt = 0;
    const lines = ['tw:A/B#1','jp:jp88','tw:A/B#1','en:ONE','prov:temp%0'];
    const json = JSON.stringify({schemaVersion:2,title:'原檔',format:'free',sourceRef:{note:'[]{} : " },'},
        lines:lines.map(printingId=>({printingId,qty:1,image_url:'https://example.test/unsafe'})),unresolved:[{name:'待查',qty:3}]});
    io.openImportModal('json');io.importText.value='[{"card_id":"old"}]';
    await io.startImport({name:'私人備份.json',text:async()=>{if(!attempt++)throw Error();return json;}});
    assert.equal(io.importText.value,'');assert.equal(io.confirmImport(),false);
    await io.retryImport();assert.match(io.importMissingNotice.value.origin,/私人備份.json/);
    assert.equal(io.confirmImport(),true);assert.equal(io.confirmImport(),false);
    assert.deepEqual(array(dm.deck.value),lines);
    assert.equal(dm.deck.value.some(c=>c.image_url),false);
    await io.openExportModal();io.exportWithId.value=true;io.regenerateExportText();
    const text=io.exportTextContent.value;io.closeOutput();
    io.openImportModal();io.importText.value=text;
    await io.startImport();assert.equal(io.confirmImport(),true);
    assert.deepEqual(array(dm.deck.value),lines);
    assert.equal(dm.activeDeckTab.value.meta.unresolved[0].qty,3);
    assert.equal(calls.every(c=>c.url==='/api/deck/validate' && !JSON.stringify(c.body).includes('私人備份')),true);
});

test('同名印刷重試、相近卡不可自選；已選行重核毋須重搜，已失效選項不可提交',async()=>{
    const {app,io,submit,dm,calls} = rig();
    let offline=true;
    app.respond = (url,body)=>{
        if (url.startsWith('/api/search')) return reply([face('A'),face('A')]);
        if (offline && body.include_faces) throw Error('offline');
    };
    await submit('近似 ２張\r近似 1張');
    let first=io.conflictQueue.value[0];
    assert.equal(first.similar,true);assert.equal(first.matches.length,1);
    await io.resolveConflict(first,face('B'));assert.equal(io.conflictQueue.value.length,2);
    await io.resolveConflict(first,face('A'));await io.resolveConflict(first,face('A'));
    assert.equal(io.conflictQueue.value.length,1);
    await io.skipConflict();assert.equal(io.importMissingNotice.value.retryCheck,true);
    offline=false;await io.retryImport();
    assert.equal(io.importMissingNotice.value.retryCheck,false);
    assert.equal(io.confirmImport(),true);
    assert.deepEqual(array(dm.deck.value),['A','A']);assert.equal(dm.activeDeckTab.value.meta.unresolved[0].qty,1);
    assert.equal(calls.filter(c=>c.url.startsWith('/api/search')).length,1);
});

test('替換及追加都須通過編輯器：原表、選取、歷史先不動；單次復原及拒絕超額',async()=>{
    const {io,dm,submit,edits,alerts} = rig();
    dm.addCopies(face('A'),3);const tab=dm.activeDeckTab.value;
    dm.toggleSelection(tab.deck[0].uniqueId);const initial=snapshot(tab);
    await submit('同名 [TW|B] 2張','text','append');
    assert.equal(io.importMissingNotice.value.blocked,true);assert.equal(io.confirmImport(),false);
    assert.match(io.importError.value,/同名/);assert.equal(alerts.length,0);
    await submit('同名 [TW|B] 2張','text','replace');
    assert.equal(snapshot(tab),initial);io.cancelImport();assert.equal(snapshot(tab),initial);
    assert.equal(tab.selectedCards.size,1);
    await submit('同名 [TW|B] 2張','text','replace');assert.equal(io.confirmImport(),true);
    assert.deepEqual(array(dm.deck.value),['B','B']);assert.equal(edits.length,2);
    dm.undo();assert.deepEqual(array(dm.deck.value),['A','A','A']);
    dm.redo();assert.deepEqual(array(dm.deck.value),['B','B']);
    const before=snapshot(tab);
    for(const status of [401,403,404,409]) {
        tab.syncError={status};await submit('同名 [TW|C] 1張','text','replace');
        assert.equal(io.confirmImport(),false);assert.equal(snapshot(tab),before);
    }
});

test('逾時重試與切戶：遲到回應不改新牌表，補面不再發第二批，切回舊頁亦不復活',async()=>{
    const {app,io,dm,submit,calls,session,fire} = rig();
    const wait = Promise.withResolvers();
    app.respond = url=>url.startsWith('/api/search') ? wait.promise : undefined;
    const old=submit('同名 1張');fire(4000);assert.equal(io.importView.value.slow,true);
    fire(60000);assert.match(io.importError.value,/逾時/);assert.ok(calls[0].signal.aborted);
    app.respond = url=>url.startsWith('/api/search') ? reply([face('B')]) : undefined;
    await io.retryImport();wait.resolve(reply([face('old')]));await old;
    assert.equal(io.importMissingNotice.value.lines[0].printingId,'B');
    const tab=dm.activeDeckTab.value;
    dm.openImportedDeckTab({title:'第二頁'});dm.activateDeckTab(tab.id);
    assert.equal(io.confirmImport(),false);
    const delayed=Promise.withResolvers(), arrived=Promise.withResolvers();
    app.respond = ()=>{arrived.resolve();return delayed.promise;};
    calls.length=0;
    const run=submit(Array.from({length:257},(_,i)=>`同名 [TW|X${i}] 1張`).join('\n'));
    await arrived.promise;session.value='B';session.value='A';
    delayed.resolve(reply({success:true,faces:{},validation:{}}));await run;
    assert.equal(calls.length,1);assert.equal(io.showImportModal.value,false);assert.equal(io.confirmImport(),false);
    assert.equal(io.importText.value,'');assert.equal(io.importFileLabel.value,'');assert.equal(tab.deck.length,0);
});

test('分享 / 日碼：權限與錯誤回應、缺卡張數矛盾、驗證總數不符均不可局部匯入',async()=>{
    const {app,io,dm,edits} = rig();
    for(const data of [{success:false,deck:[face('bad')]},{success:true,read_only:true,deck:[face('bad')]},
        {success:true,deck:[face('bad')],missing_cards:[{name_jp:'缺',qty:1,count:2}]},
        {success:true,deck:[face('bad')],total_count:3},{success:true,code:'ABC',deck:[face('bad')]}]) {
        app.respond=()=>reply(data);await io.loadJpDeck('JP_1');
        assert.ok(io.importError.value);assert.equal(io.confirmImport(),false);
    }
    for(const status of [401,403,404,429]) {
        app.respond=()=>reply({},status);await io.loadPublicDeck('ABC123');
        assert.ok(io.importError.value);assert.equal(io.confirmImport(),false);
    }
    app.respond=(url,body)=>!body ? reply({success:true,deck:[face('bad')]}) : !body.include_faces ?
        reply({success:true,validation:{ok:true,total_cards:77}}):undefined;
    await io.retryImport();assert.match(io.importError.value,/張數/);
    assert.equal(dm.deckTabs.value.length,1);assert.equal(edits.length,0);
});
