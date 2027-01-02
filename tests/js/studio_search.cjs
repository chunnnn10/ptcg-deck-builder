'use strict';
// Deterministic catalogue races with the bundled Vue reactivity, real manager and DeckCodec.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
function start() {
    const calls = [];
    const ctx = vm.createContext({console, AbortController, URLSearchParams, setTimeout, clearTimeout,
        confirm:()=>false, alert:msg=>assert.fail(msg), fetch:(url,options)=>new Promise(resolve=>{
            // Requests can resolve even when their signal has been cancelled.
            calls.push({url,options,finish:(data,status=200)=>resolve(Response.json(data,{status}))});
        })});
    for (const file of ['vendor/vue-3.5.40.global.prod','deck_codec','deck_manager','card_manager']) {
        vm.runInContext(fs.readFileSync(`frontend/js/${file}.js`,'utf8'),ctx);
    }
    const dm = ctx.useDeckManager();
    const lang = ctx.Vue.ref('tw');
    const cm = ctx.useCardManager({...dm,deckSession:dm,currentLang:lang});
    return {dm,cm,lang,calls,codec:ctx.DeckCodec};
}
const row = (id,language='tw') => ({card_id:id, name:id, language});
const tick = () => new Promise(resolve=>setImmediate(resolve));

test('A → B → A：相同條件仍以最後一次請求為準，錯誤亦不覆蓋載入狀態', async () => {
    const {cm,calls} = start();
    const tasks = ['A','B','A'].map(query => {cm.searchQuery.value=query; return cm.searchCards();});
    calls[1].finish([],503); calls[0].finish([row('stale')]);
    await Promise.all(tasks.slice(0,2));
    assert.deepEqual([cm.loading.value,cm.searchResults.value.length,cm.searchError.value],[true,0,'']);
    calls[2].finish([row('new'),row('new')]);
    await tasks[2];
    assert.equal(cm.searchResults.value.length,1);
    assert.equal(cm.searchResults.value[0].printingId,'new');
    assert.equal(cm.loading.value,false);
});

test('日版無前綴號碼：同號不同語言可核對、來回預覽及保存，舊分頁不得接收遲來版本表', async () => {
    const {dm,cm,lang,calls,codec} = start();
    lang.value='jp';
    cm.searchQuery.value='星';
    const task=cm.searchCards();
    calls[0].finish([row('77','jp')]);
    await task;
    const card=cm.searchResults.value[0];
    assert.equal(card.printingId,'jp:77');
    const open=cm.openModal(card);
    assert.equal(calls[1].url,'/api/jp/cards/batch');
    assert.deepEqual(JSON.parse(calls[1].options.body),{ids:['77']});
    calls[1].finish([row('77','jp')]);
    await tick();
    calls[2].finish({variants:[row('77','jp'),row('77')]});
    await open;
    assert.equal(cm.variantChoices.value.length,2);
    const preview=cm.switchCardVariant('77');
    assert.equal(calls[3].url,'/api/cards/batch');
    calls[3].finish([row('77')]); await preview;
    assert.equal(cm.previewId.value,'77');
    await cm.switchCardVariant('jp:77');
    assert.equal(cm.applyCardPreview('add'),true);
    assert.equal(codec.encode(dm.deck.value).lines[0].printingId,'jp:77');
    const later=cm.openModal(dm.deck.value[0],'deck');
    calls[4].finish([row('77','jp')]); await tick();
    const a=dm.activeDeckTabId.value;
    dm.openImportedDeckTab({title:'另一頁'});
    dm.activateDeckTab(a);
    calls[5].finish({variants:[row('88')]}); await later;
    assert.deepEqual([cm.variantChoices.value.length,cm.showModal.value,cm.applyCardPreview('remove')],[0,false,false]);
    assert.equal(dm.deck.value.length,1);
});

test('拒絕取得版本表不可改搜同名，異常資料不可當空結果', async () => {
    const {cm,calls}=start();
    const open=cm.openModal(row('17'));
    calls[0].finish([row('17')]); await tick();
    calls[1].finish({},403); await tick();
    assert.equal(calls.length,2); await open;
    assert.match(cm.variantError.value,/權限/);
    cm.closeModal();
    cm.searchQuery.value='17';
    const pending=cm.searchCards();
    calls[2].finish({cards:[]}); await pending;
    assert.match(cm.searchError.value,/格式/);
    assert.equal(cm.loading.value,false);
});

test('檔名不能冒充印刷編號，亦不接受卡號互相矛盾的搜尋或詳情', async () => {
    const {cm,calls,dm}=start();
    cm.searchQuery.value='86';
    const pending=cm.searchCards();
    calls[0].finish([{...row('86'),printingId:'87'}]); await pending;
    assert.match(cm.searchError.value,/編號/);
    assert.equal(cm.searchResults.value.length,0);
    const first=cm.openModal(row('86'));
    calls[1].finish([{name:'舊卡圖',image_file:'86.png'}]); await first;
    assert.equal(cm.applyCardPreview('add'),false);
    assert.equal(dm.deck.value.length,0);
    assert.match(cm.detailError.value,/找不到指定印刷/);
});

test('搜尋及詳情拒絕兩套互相矛盾的印刷編號',async()=>{
    const {cm,calls}=start();
    const conflict={...row('X'),printingId:'tw:X',printing_id:'tw:Y'};
    cm.searchQuery.value='X';const search=cm.searchCards();
    calls[0].finish([conflict]);await search;
    assert.equal(cm.searchResults.value.length,0);assert.match(cm.searchError.value,/編號/);
    const modal=cm.openModal({...row('X'),printingId:'tw:X'});
    calls[1].finish([conflict]);await tick();
    if(calls[2]) calls[2].finish({variants:[]});
    await modal;assert.equal(cm.applyCardPreview('add'),false);
});
