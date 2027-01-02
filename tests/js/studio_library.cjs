'use strict';
// No network, DOM renderer or database. Run the actual Vue watchers alongside the IO manager.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const script = name => fs.readFileSync(`frontend/js/${name}.js`,'utf8');
const bundle = new vm.Script(['vendor/vue-3.5.40.global.prod','deck_codec','deck_manager','studio_library','io_manager'].map(script).join('\n;\n'));
function harness(t) {
    const answers = new Map();
    const requests = [];
    const app = { console, setTimeout,clearTimeout,queueMicrotask,AbortController,URL,URLSearchParams,location:new URL('https://local.test/'),
        fetch: async url=>{
            requests.push(url);
            const answer = answers.get(url);
            if (!answer) throw Error('unexpected request '+url);
            return answer instanceof Response ? answer : Response.json(answer);
        } };
    bundle.runInNewContext(app);
    app.document={activeElement:null};
    const scope=app.Vue.effectScope();
    t.after(()=>scope.stop());
    const dm=scope.run(()=>app.useDeckManager());
    const session=app.Vue.ref('a');
    const context={deckSession:dm,getSessionId:()=>session.value,openImportedDeckTab:dm.openImportedDeckTab};
    const io=scope.run(()=>app.useIOManager(dm.deck,dm.addToDeck,dm.currentDeckName,context));
    return {io,app,dm,scope,lib:io.studioLibrary,requests,answers,session};
}
const shop='/api/decks/japanese/';
const list=(page=1)=>`${shop}list?q=&page=${page}&sort=match_count`;

test('合併清單只以日曆日期排序顯示，不從代碼、建立或抓取時間猜測；翻頁縮短可復原',async t=>{
    const {io,lib,answers,requests}=harness(t);
    answers.set(list(),{success:true,page:1,pages:8,decks:[
        {code:'DE_1',updated_at:'2027-04-07',created_at:'2027-09-01',last_fetched_at:'2027-10-30',matched_card_count:60},
        {code:'DJ_11',date:'2026-02-29',source:'en'},
        {code:'DK_12',date:'2024年2月29日',source:'DJ'},
        {code:'X',deck_date:'2026/4/05',source:'unknown'}]});
    await io.openJpDeckLibrary();
    assert.equal(lib.latest,'2026-04-05');
    assert.equal(lib.count(lib.rows[0]),null);
    assert.equal(lib.rows[0].region,'');
    lib.filter('國際');
    assert.equal(lib.summary,'本頁未有賽事日期');
    lib.filter('日本');
    assert.equal(lib.latest,'2024-02-29');
    assert.equal(requests.length,1);
    lib.filter('');
    answers.set(list(8),{success:true,decks:[],page:8,pages:3});
    await lib.turn(8);
    assert.match(lib.problem,/不存在/);
    answers.set(list(3),{success:true,decks:[{code:'OK_1'}],page:3,pages:3});
    await lib.retry();
    assert.equal(lib.page,3);
    assert.equal(lib.problem,'');
    assert.deepEqual(requests,[list(),list(8),list(3)]);
});

test('逐張實例、數量行、混合及未解：印刷 ID 不可按同名或圖片合併，錯表不動分頁',async t=>{
    const {io,lib,dm,answers}=harness(t);
    answers.set(list(),{success:true,decks:[{code:'DK'}]});
    await io.openJpDeckLibrary();
    const preview=async data=>{
        answers.set(shop+'DK',{success:true,...data});
        await lib.preview(lib.rows[0]);
        return lib.detail;
    };
    const a={card_id:'A',name:'甲'};
    const b={card_id:'B',name:'甲'};
    const deck=[{...a,count:2},{...b,count:3},{...a,count:1}];
    let info=await preview({deck,total_count:9,imported_count:6,missing_cards:[{variant_id:9,count:'3'}]});
    assert.equal(info.deck.total,9);
    assert.equal(info.deck.lines.length,2);
    assert.equal(info.deck.lines[0].qty,3);
    assert.equal(info.deck.unresolved,3);
    for(const data of [ {code:'other',deck:[a]}, {deck:[]}, {deck:[a,{...a,count:2}]}, {deck}, {deck:[a],total_count:60},
        {deck:[a],imported_count:2}, {deck:[a],missing_cards:[{variant_id:'v1',count:-1}]}, {deck:[{image_file:'hidden.png'}]} ]) {
        info=await preview(data);
        assert.ok(info.error,JSON.stringify(data));
        assert.equal(info.deck,null);
        await lib.stage(lib.rows[0]);
        assert.equal(io.showImportModal.value,false);
    }
    assert.equal(dm.deckTabs.value.length,1);
    assert.equal(dm.deck.value.length,0);
});

test('發佈版本撤回、內容只讀與回應錯誤不可流入預覽，重讀舊碼按 document 計算',async t=>{
    const {io,lib,answers,dm}=harness(t);
    const id='OLD-1';
    answers.set('/api/decks/public?q=',[{id,release_id:'rev1',created_at:'Tue, 01 Sep 2026 16:05:00 GMT'}]);
    await io.openDeckLibrary();
    const row=lib.rows[0];
    assert.equal(row.day,'2026-09-02');
    const data={success:true,id,release_id:'rev1',deck:[{card_id:'Z'}],document:{schemaVersion:2,lines:[{printingId:'X',qty:17}],unresolved:[]}};
    for(const change of [{is_public:false},{id:'other'},{release_id:'rev2'},{raw_content:'do not display'},{read_only:true},{card_count:1}]) {
        answers.set('/api/deck/'+id,{...data,...change});
        await lib.preview(row);
        assert.ok(lib.detail.error);
        assert.doesNotMatch(JSON.stringify(lib.detail),/do not display/);
    }
    answers.set('/api/deck/'+id,data);
    await lib.preview(row);
    assert.equal(lib.detail.deck.lines[0].pid,'X');
    assert.equal(lib.count(row),17);
    assert.equal(dm.deck.value.length,0);
});

test('主線可選接線：來源條件必須交回 IO 重新查詢，庫內賽事日期只讀 jp / en 日期',async t=>{
    const {app,scope}=harness(t);
    const {ref}=app.Vue;
    const io=Object.fromEntries(['showDeckLibrary','showJpDeckLibrary','showImportModal','showJpPreviewModal','publicDecksLoading','jpDecksLoading'].map(k=>[k,ref(false)]));
    const calls=[];
    Object.assign(io,{jpDeckSource:ref(''),jpDeckLatestDates:ref({jp:'2026-12-25',en:'2026-12-30'}),
        jpDeckSearchQuery:ref(''),jpDeckPage:ref(1),jpDeckTotalPages:ref(3),jpDeckSortMode:ref('date'),jpSuggestion:ref(null),jpError:ref(''),
        currentJpPreviewImage:ref(''),jpDecks:ref([{code:'M',date:'2021-12-27'}]),searchJpDecks:async page=>{
            calls.push([page,io.jpDeckSource.value]);
            io.jpDecksLoading.value=true;
            io.jpDeckPage.value=page;
            io.jpDecksLoading.value=false;
        }});
    const {studioLibrary:lib}=scope.run(()=>app.useStudioLibrary({ioManager:io}));
    io.showJpDeckLibrary.value=true;
    await io.searchJpDecks(2);
    assert.equal(lib.summary,'庫內最新賽事 2026-12-30');
    await lib.filter('日本');
    assert.equal(lib.summary,'庫內最新賽事 2026-12-25');
    await lib.turn(2);
    assert.deepEqual(calls,[[2,''],[1,'jp'],[2,'jp']]);
});

test('奶爸預覽與匯入均拒絕互相矛盾的印刷、未解數量及清單張數',async t=>{
    const {io,lib,answers,dm}=harness(t);
    answers.set(list(),{success:true,decks:[{code:'DK',card_count:3}]});
    await io.openJpDeckLibrary();const row=lib.rows[0];
    for(const data of [{deck:[{card_id:'A',printingId:'B',count:3}]},
        {deck:[{card_id:'A'}],missing_cards:[{name:'缺',qty:2,count:3}]},
        {deck:[{card_id:'A',count:2}]}]) {
        answers.set(shop+'DK',{success:true,...data});
        await lib.preview(row);assert.ok(lib.detail.error);assert.equal(lib.detail.deck,null);
        lib.closePreview();await lib.stage(row);
        assert.equal(io.confirmImport(),false);assert.equal(dm.deckTabs.value.length,1);
        io.cancelImport();
    }
});

test('奶爸再讀仍須保留預覽的各印刷張數，未解可補回',async t=>{
    const {io,lib,answers,dm}=harness(t);
    answers.set(list(),{success:true,decks:[{code:'DK'}]});
    await io.openJpDeckLibrary();const row=lib.rows[0];
    answers.set(shop+'DK',{success:true,deck:[{card_id:'A',count:2}],missing_cards:[{name:'缺',qty:1}]});
    await lib.preview(row);assert.equal(lib.detail.deck.total,3);
    for (const id of ['B','A']) {
        answers.set(shop+'DK',{success:true,deck:[{card_id:'A'},{card_id:id},{card_id:'C'}]});
        await lib.stage(row);
        assert.equal(io.confirmImport(),id==='A');
        io.cancelImport();
    }
    assert.deepEqual(Array.from(dm.deck.value,c=>c.printingId),['A','A','C']);
});
