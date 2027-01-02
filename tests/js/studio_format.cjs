'use strict';
// The real editor and the framework-free production rule engine. No DB, browser storage or network.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {execFileSync} = require('node:child_process');
const vm = require('node:vm');
const path = require('node:path');
const root = path.resolve(__dirname,'../..');
const scripts = ['vendor/vue-3.5.40.global.prod','deck_codec','deck_manager','editor_session','editor_sharing','workspace','io_manager']
    .map(name=>new vm.Script(readFileSync(path.join(root,'frontend/js',name+'.js'),'utf8'),{filename:name}));
const line = (printingId,qty=1)=>({printingId,qty});
const doc = (...lines)=>({schemaVersion:2,lines,unresolved:[]});
const face = (printingId,regulation_mark,props={})=>({printingId,name:printingId,card_type:'Trainer',regulation_mark,
    regulation_marks:[regulation_mark],...props});
const catalog = {
    old:face('old','H',{name:'同名卡'}), reprint:face('reprint','H',{name:'同名卡',regulation_marks:['H','Q']}),
    now:face('now','Q',{card_type:'Pokémon',sub_type:'Basic'}), other:face('other','Q'),
    basic:face('basic','H',{name:'基本水能量',card_type:'Energy',sub_type:'Basic Energy'}),
    special:face('special','H',{card_type:'Energy',sub_type:'Special Energy'}),
    'jp:test':face('jp:test','H'), 'prov:test':face('prov:test','H'), unmarked:face('unmarked','-'),
    red:face('red','Q',{name:'特殊紅牌'}), neo:face('neo','Q',{name:'新衝天能量',card_type:'Energy',sub_type:'Special Energy'}),
    ace:face('ace','Q',{rarity:'ACE'}), radiant:face('radiant','Q',{card_type:'Pokémon',sub_type:'Basic',radiant:true})
};
const judge = (content,marks=['Q'])=>JSON.parse(execFileSync('python3',['-IB','-c',`
import sys, json
sys.path.insert(0, 'backend')
from services.deck_contract import validate_deck
print(json.dumps(validate_deck(**json.load(sys.stdin))))`], {cwd:root,encoding:'utf8',
    input:JSON.stringify({raw_cards:content,standard_marks:marks,card_lookup:catalog})}));
const slim = id=>{const {regulation_marks,...card}=catalog[id];return card;};
const storage = ()=>{
    const data = new Map();
    return {get length(){return data.size;},key:i=>[...data.keys()][i],getItem:k=>data.get(k)??null,
        setItem:(k,v)=>data.set(k,v),removeItem:k=>data.delete(k)};
};
const tick = ()=>new Promise(resolve=>setImmediate(resolve));
function studio(t, content=doc(line('now'))) {
    const calls=[], gates=new Map(), timers=new Map();
    const state={marks:['Q'],item:{id:'fixture',type:'deck',name:'不可上傳的標題',revision:1,content,
        card_count:[...content.lines,...content.unresolved].reduce((n,l)=>n+l.qty,0)}};
    const hold=kind=>{
        const start=Promise.withResolvers(), gate=Promise.withResolvers();
        gates.set(kind,{start,gate});return {arrived:start.promise,release:gate.resolve};
    };
    const reply=async(kind,data)=>{
        const gate=gates.get(kind);
        if(gate){
            gates.delete(kind);gate.start.resolve();
            const override=await gate.gate.promise;
            if(override==='offline') throw Error('offline');
            if(override) data=override;
        }
        return {ok:true,status:200,json:async()=>structuredClone({success:true,...data})};
    };
    async function fetch(url,options={}) {
        const body=options.body && JSON.parse(options.body);
        calls.push({url,body});
        if(url==='/api/regulation-settings')return reply('marks',{standard_marks:state.marks});
        if(url==='/api/deck/validate')return reply(body.include_faces?'faces':'lookup',
            {validation:judge(body.content,state.marks),faces:catalog});
        if(url==='/api/workspace')return reply('tree',{workspace:[state.item]});
        if(url.endsWith('/timeline'))return reply('timeline',{timeline:[]});
        if(url==='/api/workspace/item/fixture'){
            if(!body)return reply('item',{item:state.item});
            const validation=judge(body.content,state.marks), revision=++state.item.revision;
            Object.assign(state.item,{content:body.content,card_count:validation.total_cards});
            return reply('save',{item:state.item,revision,validation,request_id:body.request_id,
                timeline:{item_id:state.item.id,revision,card_count:validation.total_cards}});
        }
        throw Error('unexpected '+url);
    }
    const env=vm.createContext({fetch, localStorage:storage(), sessionStorage:storage(), AbortController,
        URLSearchParams, TextEncoder, TextDecoder, confirm:()=>true,
        setTimeout(fn,ms){timers.set(fn,ms);return fn;}, clearTimeout(fn){timers.delete(fn);}});
    scripts.forEach(script=>script.runInContext(env));
    const dm=env.useDeckManager();
    const ws=env.useWorkspace(dm.deck,dm.currentDeckName,env.Vue.ref(true),{deckSession:dm});
    const io=env.useIOManager(dm.deck,dm.addToDeck,dm.currentDeckName,{
        deckSession:dm,getSessionId:ws.getSessionId,openImportedDeckTab:dm.openImportedDeckTab});
    const settle=async()=>{
        await tick();
        for(const [fn,ms] of [...timers]) if(ms<2000 && timers.delete(fn)) fn();
        await tick();
    };
    const open=async()=>{await ws.setAccount({id:'a'});return ws.openDeck(state.item);};
    t.after(()=>assert.equal(gates.size,0));
    return {dm,ws,io,state,calls,hold,open,settle,warning:()=>dm.canvasFormat.value.warning,
        lookups:()=>calls.filter(c=>c.url==='/api/deck/validate').map(c=>c.body)};
}

test('補面回應同時核實張數和賽制；慢回應只更新原頁，移除及復原不重送',async t=>{
    const content={...doc(line('old'),line('reprint'),line('old'),line('basic',3)),unresolved:[{name:'待配對原文',qty:2}]};
    const {dm,open,hold,settle,calls,lookups,warning}=studio(t,content);
    const gate=hold('faces'), tab=await open();await gate.arrived;
    const order=Array.from(tab.deck,c=>c.uniqueId);
    const second=dm.openImportedDeckTab({cards:[catalog.basic]});
    gate.release();await settle();assert.equal(warning(),false);
    dm.activateDeckTab(tab.id);
    assert.equal(warning(),true);assert.equal(tab.editSeq,0);assert.equal(tab.dirty,false);
    assert.deepEqual(Array.from(tab.deck,c=>c.uniqueId),order);
    assert.deepEqual(lookups(),[{include_faces:true,content:[line('old',2),line('reprint'),line('basic',3)]}]);
    const remove=()=>dm.removeCardInstance(tab.deck.find(c=>c.printingId==='old').uniqueId);
    remove();assert.equal(warning(),true);remove();assert.equal(warning(),false);
    dm.undo();assert.equal(warning(),true);dm.redo();assert.equal(warning(),false);
    dm.addToDeck(catalog.special);assert.equal(warning(),true);dm.undo();assert.equal(warning(),false);
    await settle();assert.equal(lookups().length,1);assert.ok(!calls.some(c=>c.url==='/api/regulation-settings'));
    assert.equal(second.editSeq,1);
});

test('真正 JSON 匯入、追加和替換：動態 Q 賽季、同名非同規則、合法重印、基本能量和未核實卡',async t=>{
    const {dm,io,settle,warning,lookups,calls}=studio(t);
    const submit=async(mode,...lines)=>{
        io.openImportModal('json');io.setImportMode(mode);
        io.importText.value=JSON.stringify({...doc(...lines),rulesVersion:'ptcg-rules-v1:standard:H'});
        await io.startImport();const reviewed=lookups().length;
        assert.equal(io.confirmImport(),true,io.importError.value);await settle();
        assert.equal(lookups().length,reviewed,'確認匯入時畫布不再驗整副牌');
    };
    await submit('new',line('reprint'),line('basic',6),line('jp:test'),line('prov:test'),line('unmarked'),line('missing'));
    assert.equal(warning(),false);
    await submit('append',{...line('old'),standard_legal:true,regulation_marks:['Q']});assert.equal(warning(),true);
    await submit('replace',line('now'));assert.equal(warning(),false);
    dm.undo();assert.equal(warning(),true);dm.redo();assert.equal(warning(),false);
    assert.ok(calls.filter(c=>c.url==='/api/regulation-settings').length<=1);
});

test('只接受對應印刷和數量的報告；完整牌組按後端規則，未足 60 或無法核實並非過期',async t=>{
    const {dm,warning,calls,settle}=studio(t);
    const check=(expected,...lines)=>{
        const cards=lines.flatMap(row=>Array(row.qty).fill(catalog[row.printingId]||{printingId:row.printingId,catalogMissing:true}));
        const tab=dm.openImportedDeckTab({cards});
        dm.acceptFormatReport(cards,judge(doc(...lines)));
        assert.equal(warning(),expected,JSON.stringify(lines));return tab;
    };
    check(false,line('basic',59));check(false,line('now'),line('basic',59));
    check(false,line('missing',60));check(false,line('basic',59),line('unmarked'));
    check(true,line('basic',60));check(true,line('now',5),line('basic',55));
    check(true,line('ace',2),line('now'),line('basic',57));check(true,line('radiant',2),line('basic',58));
    const tab=check(true,line('basic',60));
    dm.removeCardInstance(tab.deck[0].uniqueId);assert.equal(warning(),false);
    dm.addToDeck(catalog.now);assert.equal(warning(),false);
    dm.acceptFormatReport(tab.deck,judge(doc(line('basic',60))));assert.equal(warning(),false,'同張數仍非同一副牌');
    dm.undo();dm.undo();assert.equal(warning(),true);dm.redo();assert.equal(warning(),false);
    const old=check(true,line('old'));dm.acceptFormatReport(old.deck,judge(doc(line('old')),['H']));
    assert.equal(warning(),false,'伺服器改用 H，新報告優先於舊賽季');
    await settle();assert.equal(calls.length,0);
});

test('訪客只合併查有輪替疑問的精簡印刷，一頁至多一次；同名重印不誤報，不上載牌組',async t=>{
    const {dm,settle,warning,lookups,calls}=studio(t);
    dm.currentDeckName.value='私人標題';dm.addToDeck(slim('now'));dm.addCopies(slim('basic'),20);
    dm.addToDeck(slim('reprint'));dm.addCopies(slim('old'),2);
    assert.equal(warning(),false,'未核對重印前不能按舊字母判過期');
    await settle();assert.equal(warning(),true);
    assert.deepEqual(lookups(),[{include_faces:false,content:doc(line('reprint'),line('old'))}]);
    for(const card of dm.deck.value.filter(c=>c.printingId==='old'))dm.removeCardInstance(card.uniqueId);
    assert.equal(warning(),false);dm.undo();assert.equal(warning(),true);dm.redo();
    dm.addToDeck(slim('special'));await settle();assert.equal(lookups().length,1);
    assert.equal(calls.filter(c=>c.url==='/api/regulation-settings').length,1);
});

test('雲端加減採用現有 ACK；同步期間再編輯，第一個 ACK 不可污染新一版',async t=>{
    const {dm,ws,open,warning,hold,lookups,settle}=studio(t);
    const tab=await open();await settle();dm.addToDeck(slim('old'));await settle();
    const gate=hold('save'), save=ws.saveCurrentDeck();await gate.arrived;
    dm.undo();gate.release();assert.equal(await save,true);await settle();
    assert.equal(warning(),false);assert.equal(tab.validation.total_cards,1);
    dm.redo();assert.equal(await ws.saveCurrentDeck(),true);await settle();
    assert.ok(tab.validation.violations.some(v=>v.code==='rotation'));assert.equal(warning(),true);
    dm.undo();assert.equal(warning(),false);assert.equal(lookups().length,1);
});

test('離線、賽季設定故障預設值、未知及缺乏官方證據均不當作違規或通過',async t=>{
    const {dm,ws,open,warning,hold,settle,lookups}=studio(t,doc(line('old')));
    const gate=hold('faces');const tab=await open();await gate.arrived;gate.release('offline');await settle();
    assert.ok(tab.hydrateIssue);assert.equal(warning(),false);assert.ok(!tab.validation);
    await ws.setAccount(null);
    const settings=hold('marks');dm.addToDeck(catalog.old);await settings.arrived;
    settings.release({standard_marks:['Q'],marks:[]});await settle();
    assert.equal(warning(),false);assert.equal(lookups().length,1);
    await ws.setAccount({id:'new'});
    const fail=hold('lookup');dm.addToDeck(slim('old'));await settle();await fail.arrived;
    fail.release('offline');await settle();assert.equal(warning(),false);assert.ok(!dm.activeDeckTab.value.validation);
});

test('過期印刷及賽季回應：修改、重載及換帳後不能寫入舊結果',async t=>{
    const {dm,ws,state,hold,warning,settle}=studio(t);
    await ws.setAccount({id:'a'});
    const stale=hold('lookup');dm.addToDeck(slim('old'));await settle();await stale.arrived;
    dm.removeCardInstance(dm.deck.value[0].uniqueId);dm.addToDeck(slim('now'));stale.release();await settle();
    assert.equal(warning(),false);
    const one=hold('faces');const tab=await ws.openDeck(state.item);await one.arrived;
    const two=hold('faces');const later=ws.hydrate(tab);await two.arrived;
    two.release();await later;one.release({validation:judge(doc(line('now')),['H']),faces:catalog});
    await settle();assert.equal(warning(),false);
    await ws.setAccount({id:'b'});const marks=hold('marks');dm.addToDeck(catalog.old);await marks.arrived;
    await ws.setAccount({id:'c'});state.marks=['H'];dm.addToDeck(catalog.old);await settle();
    marks.release();await settle();assert.equal(warning(),false);assert.equal(dm.canvasMarks.value,'H');
});

test('背景分頁較慢的補面，不可將前景分頁切回舊賽季',async t=>{
    const {dm,state,hold,open,warning,settle}=studio(t);
    state.marks=['H'];
    const gate=hold('faces');await open();await gate.arrived;
    const foreground=dm.openImportedDeckTab({cards:[catalog.old]});
    dm.acceptFormatReport(foreground.deck,judge(doc(line('old')),['Q']));
    assert.equal(warning(),true);gate.release();await settle();
    assert.equal(dm.canvasMarks.value,'Q');assert.equal(warning(),true);
});


test('普通紅牌和特殊能量：畫布與實際後端只計一張 ACE SPEC',async t=>{
    const {dm,warning,settle}=studio(t);
    for(const name of ['特殊紅牌','特殊レッドカード','Special Red Card']) assert.equal(dm.specialRule({name}),'');
    for(const name of ['新衝天能量','ネオアッパーエネルギー','Neo Upper Energy']) assert.equal(dm.specialRule({name}),'ACE SPEC');
    assert.equal(dm.specialRule({...catalog.red,rarity:'ACE'}),'ACE SPEC');
    dm.openImportedDeckTab({cards:[catalog.now,catalog.red,catalog.neo,...Array(57).fill(catalog.basic)]});
    await settle();assert.equal(dm.deckProfile.value['ACE SPEC'],1);assert.equal(warning(),false);
    assert.equal(judge(doc(line('now'),line('red'),line('neo'),line('basic',57))).ok,true);
    const result=judge(doc(line('now'),line('red'),line('neo',2),line('basic',56)));
    assert.equal(result.violations.find(r=>r.code==='ace_spec_limit').count,2);
});

test('暫定卡、日版及官方同規則印刷以官方證據為準；取不到賽季時下一次修改會重試',async t=>{
    const {dm,settle,warning,hold,calls}=studio(t);
    const gate=hold('marks');dm.addToDeck(catalog.now);await gate.arrived;gate.release('offline');await settle();
    dm.addToDeck(face('draft','H',{source:'provisional',legality_verified:false,regulation_marks:[]}));await settle();
    assert.equal(warning(),false);assert.equal(calls.filter(c=>c.url==='/api/regulation-settings').length,2);
    dm.addToDeck(face('jp:z','Q',{language:'jp',legality_verified:true,regulation_marks:['H']}));await settle();
    assert.equal(warning(),true);dm.undo();assert.equal(warning(),false);
});
