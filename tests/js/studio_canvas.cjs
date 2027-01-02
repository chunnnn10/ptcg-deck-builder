'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const js = file=>fs.readFileSync(path.resolve(__dirname,'../../frontend/js',file),'utf8');
const vue = js('vendor/vue-3.5.40.global.prod.js');
function manager() {
    const requests=[], messages=[], actions=[];
    const ctx=vm.createContext({setTimeout,clearTimeout,console,JSON, Map, Set, Array, Math, navigator:{},
        alert:text=>messages.push(text), confirm:()=>true,
        fetch:(url,opts)=>{
            assert.equal(url,'/api/deck/validate');
            const response=Promise.withResolvers();
            requests.push({body:JSON.parse(opts.body),reply:faces=>response.resolve({ok:true,json:async()=>({success:true,validation:{},faces})})});
            return response.promise;
        }});
    for(const code of [vue,js('deck_codec.js'),js('deck_manager.js')]) vm.runInContext(code,ctx);
    const d=ctx.useDeckManager();
    d.onEdit((tab,action)=>actions.push([tab.id,tab.editSeq,action]));
    return {d,requests,messages,actions,ctx};
}
const face=(printingId,name='星鳥')=>({printingId,name,card_type:'Pokémon',stage:'Basic',logical_card_key:'p:'+name});
const energy={printingId:'w',name:'基本水能量',card_type:'Energy',sub_type:'Basic Energy'};
const ids=d=>Array.from(d.deck.value,c=>c.uniqueId);

test('自由模式跨印刷、操作撤回、批次失敗不留局部編輯或破壞重做',()=>{
    const {d,actions}=manager();
    const tab=d.activeDeckTab.value;
    d.withTimelineBatch('起步',()=>{d.addCopies(face('a'),2);d.addCopies(face('b'),2);d.addCopies(energy,56);});
    const original=ids(d);
    assert.equal(actions.length,1);
    assert.equal(d.addToDeck(face('a')),false);
    d.withTimelineBatch('自由加牌',()=>{d.isStandardMode.value=false;d.addCopies(face('a'),6);});
    assert.equal(d.canvasTotal.value,66);
    assert.equal(tab.historyIndex,2);
    const added=ids(d);
    d.undo(); assert.equal(d.isStandardMode.value,true);
    assert.deepEqual(ids(d),original);
    const fail=d.withTimelineBatch('不應套用',()=>{d.removeCardInstance(original[0]);d.addCopies(face('a'),3);});
    assert.equal(fail,false);
    assert.deepEqual(ids(d),original);
    d.redo();assert.deepEqual(ids(d),added);
    assert.equal(actions.length,4);
    d.deckView.value='stack';
    d.handleCardClick(d.deck.value[0],()=>{});
    d.setCanvasSelection(true); d.handleCardClick(d.deck.value[0]);
    assert.equal(d.selectedCards.value.size,8);
    d.deleteSelection(); assert.equal(d.printCount(face('b')),2);
    assert.equal(d.canvasTotal.value,58);
    d.undo();assert.deepEqual(ids(d),added);
});

test('未分類不當作訓練家；舊卡種、道具及進化欄位可分辨；自由模式仍受儲存上限約束',()=>{
    const {d}=manager();
    d.openImportedDeckTab({cards:[face('A'), {printingId:'B',card_type:'寶可夢道具'}, {printingId:'C',catalogMissing:true},
        {printingId:'D',card_supertype:'Pokémon',card_subtype:'Mega',evolution_stage:'Stage 2'},energy,{printingId:'F'}],
        meta:{format:'free',unresolved:[{name:'待核對',qty:9994}]}});
    assert.equal(d.canvasTotal.value,10000);
    assert.equal(d.unknownCount.value,2);
    assert.deepEqual({...d.stats.value},{pokemon:2,trainers:1,energy:1});
    assert.equal(d.deckProfile.value['二階'],1);
    assert.equal(d.deckProfile.value['基礎'],1);
    assert.ok(d.addLimit(energy));assert.equal(d.addToDeck(energy),false);
    assert.equal(d.historyIndex.value,0);
});

test('後選印刷優先；舊回應、重新鎖定、批次內異步命令一律不修改牌組', async()=>{
    const {d,requests,actions}=manager();
    const tab=d.activeDeckTab.value;
    d.addToDeck(face('a'));
    const original=ids(d);
    const swap=id=>d.replacePrinting(tab.id,original[0],id);
    const b=swap('b'),c=swap('c');
    requests[0].reply({b:face('b')});assert.equal(await b,false);
    requests[1].reply({c:face('c')});assert.equal(await c,true);
    assert.deepEqual(ids(d),original);
    const pending=swap('d');tab.locked=true;tab.locked=false;
    requests[2].reply({d:face('d')});assert.equal(await pending,false);
    assert.equal(d.withTimelineBatch('不能異步混入',()=>{d.addToDeck(energy);swap('e');}),false);
    assert.equal(requests.length,3);assert.equal(actions.length,2);
    assert.equal(tab.deck.length,1);assert.equal(tab.deck[0].printingId,'c');
});

test('右鍵、長按、拖曳及配對鎖定原分頁；拖出不洩漏內容，移除須確認，偽造或重播無效',async()=>{
    const {d,requests,ctx}=manager();
    const first=d.openImportedDeckTab({cards:[face('a')],meta:{unresolved:[{name:'原文',qty:2}]}});
    const event={dataTransfer:{setData(key,data){this.value=data;},getData(){return this.value;}}};
    d.handleDragStart(event,first.deck[0],'deck');
    assert.ok(!event.dataTransfer.value.includes('星鳥'));
    ctx.confirm=()=>false;d.handleLeftDrop(event);
    ctx.confirm=()=>true;d.handleLeftDrop(event);
    assert.equal(d.canvasTotal.value,3);
    d.startPending(first.meta.unresolved[0]);d.pendingEdit.value.id='b';
    const lookup=d.checkPending();
    d.handleMouseDown(first.deck[0].uniqueId);
    d.handleDragStart(event,first.deck[0],'deck');
    d.openImportedDeckTab({cards:[face('c')]});d.activateDeckTab(first.id);
    d.handleLeftDrop(event);
    requests[0].reply({b:face('b')});await lookup;
    assert.equal(d.pendingEdit.value,null);assert.equal(d.canvasTotal.value,3);
    d.handleDragStart(event,first.deck[0],'deck');d.handleLeftDrop(event);
    assert.equal(d.canvasTotal.value,2);d.undo();
    assert.equal(d.canvasTotal.value,3);
    first.readOnly=true;
    d.toggleSelection(first.deck[0].uniqueId);d.startPending(first.meta.unresolved[0]);
    assert.equal(d.selectedCards.value.size,0);assert.equal(d.pendingEdit.value,null);
    assert.equal(d.removeCanvasCard(first.deck[0]),false);
    assert.equal(d.undo(),false);
});

test('清單更改張數時不跳行，重複編輯不會誤改剛好排到首行的鄰卡',()=>{
    const {d}=manager();
    d.addCopies(face('A','甲'),4);d.addCopies(face('B','乙'),3);
    d.deckView.value='list';
    const first=()=>d.canvasGroups.value.Pokemon.cards[0];
    assert.equal(first().printingId,'A');
    d.editAmount(first()); d.amount.text='2';d.applyAmount(first());
    assert.equal(first().printingId,'A');
    assert.equal(d.printCount(first()),2);
    d.isStandardMode.value=false;
    d.editAmount(first()); d.amount.text='12';d.applyAmount(first());
    assert.equal(d.printCount(face('A')),12);assert.equal(d.printCount(face('B')),3);
});

test('Save As anchors undo and redo to the new filename without disabling later title edits', () => {
    const {d} = manager();
    const tab = d.activeDeckTab.value;
    d.currentDeckName.value = '來稿';
    d.addToDeck({printingId:'F1', name:'星光', card_type:'Pokémon'});
    d.addToDeck({printingId:'F2', name:'霧港', card_type:'Pokémon'});
    d.undo();
    d.adoptDocumentTitle(tab, '校樣');
    d.redo();
    assert.equal(tab.title, '校樣');
    assert.equal(tab.deck.length, 2);
    d.undo(); d.undo();
    assert.equal(tab.deck.length, 0);
    assert.equal(tab.title, '校樣');
    d.currentDeckName.value = '定稿';
    d.undo(); assert.equal(tab.title, '校樣');
    d.redo(); assert.equal(tab.title, '定稿');
});

test('未解行重查失敗，舊卡面不能再覆蓋原文；成功重試和復原保留數量',async()=>{
    const {d,requests}=manager();
    const tab=d.openImportedDeckTab({meta:{unresolved:[{name:'原文',qty:3,note:'A'}]}});
    const row=tab.meta.unresolved[0];
    d.startPending(row);d.pendingEdit.value.id='x';
    const lookup=async faces=>{const job=d.checkPending();requests.at(-1).reply(faces);await job;};
    await lookup({x:face('x')});assert.equal(d.pendingEdit.value.face.printingId,'x');
    await lookup({});assert.ok(d.pendingEdit.value.error);
    d.finishPending(row);
    assert.equal(tab.deck.length,0);assert.equal(tab.meta.unresolved[0],row);
    await lookup({x:face('x')});d.finishPending(row);assert.equal(tab.deck.length,3);
    d.undo();assert.equal(tab.meta.unresolved[0].note,'A');assert.equal(d.canvasTotal.value,3);
});

test('按印刷減量只改同地區別名，復原不會換地區',()=>{
    const {d}=manager();
    const original=['jp87','jp:jp87','tw:jp87'];
    d.openImportedDeckTab({cards:original.map(id=>face(id))});
    const first=d.deck.value[0];assert.equal(d.printCount(first),2);
    d.removePrint(first);
    assert.deepEqual(Array.from(d.deck.value,c=>c.printingId),['jp87','tw:jp87']);
    d.undo();assert.deepEqual(Array.from(d.deck.value,c=>c.printingId),original);
});

test('核對回應有未配對標記或印刷欄位矛盾時，原文保持可還原',async()=>{
    const {d,requests}=manager();
    const tab=d.openImportedDeckTab({meta:{unresolved:[{name:'原文',qty:2}]}});
    const row=tab.meta.unresolved[0];
    d.startPending(row);d.pendingEdit.value.id='x';
    for(const extra of [{unresolved:true},{printing_id:'y'},{catalogMissing:true}]){
        const lookup=d.checkPending();requests.at(-1).reply({x:{...face('x'),...extra}});await lookup;
        d.finishPending(row);
        assert.equal(tab.deck.length,0);assert.equal(tab.meta.unresolved[0],row);
    }
});
