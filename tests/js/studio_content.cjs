'use strict';
// Use the project's Vue watchers (synchronous account changes and async response races).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const scripts = ['vendor/vue-3.5.40.global.prod','admin_function'].map(n=>new vm.Script(fs.readFileSync('frontend/js/'+n+'.js','utf8')));
function create(t) {
    const requests = [], timers = new Set();
    const env = vm.createContext({ AbortController, URLSearchParams,
        fetch: (url,opts) => new Promise(resolve => requests.push({url,opts,resolve})),
        setTimeout: fn => {timers.add(fn);return fn;}, clearTimeout: fn => timers.delete(fn) });
    scripts.forEach(s=>s.runInContext(env));
    const {ref, effectScope} = env.Vue, scope = effectScope();
    const auth = {user:ref({id:'one',is_admin:true}), authGeneration:ref(1)};
    const api = scope.run(()=>env.useAdminUpdate(auth));
    t.after(()=>{scope.stop();assert.equal(timers.size,0);});
    return {env,api,auth,requests,timers};
}
const publicRow = {id:'OLD-123456',name:'搜尋內容而非標題',is_public:true,count:15};
const privateRow = {...publicRow,is_public:false,name:'非公開',id:'HIDE'};
const reply = (...decks) => Response.json({success:true,decks});
async function open(f) {
    const opened = f.api.openDeckManager();
    f.requests.at(-1).resolve(reply(publicRow,privateRow));
    await opened;
    assert.equal(f.api.adminDecks.value.length,1);
}
function all(api) { api.deckResult.confirming=true;return api.changeDeckScope(true); }

test('未確認不可擴大範圍；投影只保留清單欄位及可信本機圖，沒有二次篩選',async t=>{
    const f=create(t), {api,requests}=f;
    await open(f);
    await api.changeDeckScope(true);
    assert.equal(requests.length,1);
    api.deckManagerShowAll.value=true;
    api.deckManagerSearch.value='  A&B  ';
    const pending=api.loadAdminDecks();
    assert.equal(requests.at(-1).url,'/api/admin/decks?q=A%26B');
    assert.equal(requests.at(-1).opts.cache,'no-store');
    assert.equal(api.filteredAdminDecks.value.length,0);
    await api.loadAdminDecks(); assert.equal(requests.length,2);
    requests.at(-1).resolve(reply({...publicRow,content:'raw',user_id:'alice',preview_images:['/images/foo.png','/images/../private.png','https://example.invalid/x.png','/api/admin/users']},
        privateRow,{...publicRow,is_public:'false'},{...publicRow,is_public:1},{...publicRow,revoked_at:'x'},{...publicRow,is_draft:true}));
    await pending;
    assert.equal(api.filteredAdminDecks.value.length,1);
    assert.equal(api.deckResult.incomplete,true);
    const row=api.adminDecks.value[0];
    assert.equal(row.user_id,undefined); assert.equal(row.content,undefined);
    assert.deepEqual([...row.preview_images],['/images/foo.png']);
    const both=all(api); assert.equal(requests.at(-1).url,'/api/admin/decks?q=A%26B&all=true');
    requests.at(-1).resolve(reply(privateRow,{...publicRow,status:'draft'},{...publicRow,is_public:null}));
    await both;
    assert.equal(api.filteredAdminDecks.value[0].id,'HIDE');assert.equal(api.filteredAdminDecks.value.length,1);
    api.showDeckManager.value=false;
    assert.equal(api.deckManagerSearch.value,''); assert.equal(api.deckManagerShowAll.value,false);
    assert.equal(api.adminDecks.value.length,0);
    await open(f);
    assert.equal(requests.at(-1).url,'/api/admin/decks?');
});

test('正在解碼舊回應時改搜尋；換分頁、同 ID 重登、換帳、降權均中止並丟棄非公開結果',async t=>{
    const f=create(t),{api,auth,requests,env}=f;
    await open(f);
    let release;
    const old=all(api);
    requests.at(-1).resolve({ok:true,status:200,json:()=>new Promise(resolve=>{release=resolve;})});
    await new Promise(done=>setImmediate(done));
    api.deckManagerSearch.value='另一條件';
    const newer=api.loadAdminDecks();
    release({success:true,decks:[privateRow]}); await old;
    assert.equal(api.deckManagerLoading.value,true);
    assert.equal(api.adminDecks.value.length,0);
    requests.at(-1).resolve(reply(publicRow));await newer;
    const tab=env.Vue.ref('a');
    for(const reset of [()=>tab.value='b',()=>auth.authGeneration.value++,()=>auth.user.value.id='two',()=>auth.user.value.is_admin=false]) {
        await open(f); api.observeDeckManagerTab(()=>tab.value);
        const pending=all(api), request=requests.at(-1);
        reset(); assert.equal(request.opts.signal.aborted,true);
        assert.equal(api.showDeckManager.value,false);
        request.resolve(reply(privateRow));await pending;
        assert.equal(api.adminDecks.value.length,0);assert.equal(api.deckManagerShowAll.value,false);
    }
    const n=requests.length;await api.openDeckManager();
    assert.equal(requests.length,n);assert.equal(api.deckResult.denied,true);
});

test('逾時復原、非 JSON 與真正空結果分開；401／403 清掉查詢和範圍，不可原地重試',async t=>{
    const f=create(t),{api,requests,timers}=f;
    const stuck=api.openDeckManager(), first=requests.at(-1);
    [...timers][0]();assert.equal(first.opts.signal.aborted,true);assert.match(api.deckResult.error,/逾時/);
    const retry=api.loadAdminDecks(); requests.at(-1).resolve(new Response('<html>'));
    await retry;assert.match(api.deckResult.error,/格式/);
    const empty=api.loadAdminDecks();requests.at(-1).resolve(reply());await empty;
    assert.equal(api.deckResult.error,'');assert.equal(api.deckResult.query,'');
    first.resolve(reply(publicRow));await stuck;assert.equal(api.adminDecks.value.length,0);
    for(const status of [401,403]) {
        await open(f); api.deckManagerSearch.value='不可保留';
        const pending=all(api); requests.at(-1).resolve(new Response('',{status}));await pending;
        assert.equal(api.deckResult.denied,true);assert.equal(api.deckManagerShowAll.value,false);
        assert.equal(api.deckManagerSearch.value,'');assert.equal(api.adminDecks.value.length,0);
        const n=requests.length;await api.loadAdminDecks();assert.equal(requests.length,n);
    }
});

test('核對導回首個問題，辨別寶可夢、訓練家、能量及異圖；預覽尺寸與保留編號', t=>{
    const {api,requests}=create(t), view=api.cardEntry;
    const card={id:'',name:'星空',imageFile:{name:'image.png'},type:'Pokémon',skills:[],hp:'',element:'Water',description:'',subType:''};
    const field=(mode='new')=>view.problem(card,mode)?.[1];
    assert.equal(field(),'sc-file');
    view.checkSize({naturalWidth:4001,naturalHeight:4000});assert.equal(field(),'sc-file');
    view.reset();view.checkSize({naturalWidth:4000,naturalHeight:4000});
    assert.equal(field(),'sc-hp');card.hp=120;assert.equal(field(),'sc-skills');
    card.skills.push({name:'',cost:['Water']});assert.equal(field(),'sc-skills');
    card.skills[0].name='星河';assert.equal(field(),undefined);
    card.skills=[];card.type='Trainer';assert.equal(field(),'sc-effect');
    card.description='抽一張卡。';assert.equal(field(),undefined);
    card.type='Energy';assert.equal(field(),'sc-subtype');card.subType='Special';assert.equal(field(),undefined);
    assert.equal(field('variant'),'sc-source');card.sourceCardId='123';
    for(const id of ['','123','Jp123','../xyz','X'.repeat(64)]) { card.id=id; assert.equal(field('variant'),'sc-id'); }
    card.id='ALT-1';assert.equal(field('variant'),undefined);
    assert.equal(requests.length,0);
});

test('返回及關頁保護：無改動不提示，正在提交不能捨棄，關閉及換帳銷毀另一模式的輸入',t=>{
    const {api,auth,env}=create(t), view=api.cardEntry, listeners=new Map();
    env.window={addEventListener:(key,fn)=>listeners.set(key,fn),removeEventListener:key=>listeners.delete(key)};
    let prompted=0;
    env.confirm=()=>{prompted++;return false;};
    const form=env.Vue.reactive({showAddCardModal:true,addCardMode:'new',sourceSearchQuery:'',
        newCardData:{id:'',imageFile:null,sourceName:'',sourceCardId:'',name:''},previewImage:null,
        closeAddCardModal(){this.showAddCardModal=false;}});
    view.mount({isConnected:false},form);
    assert.ok(!view.dirty());assert.ok(view.leave());assert.equal(prompted,0);
    form.showAddCardModal=true; form.newCardData.name='月灣港';view.switchMode('variant');
    assert.ok(view.hasOther());
    form.newCardData.id='ALT-1';form.newCardData.imageFile={name:'a.png'};view.switchMode('new');
    assert.equal(form.newCardData.id,'');assert.equal(form.newCardData.imageFile,null);
    let prevented=false; listeners.get('beforeunload')({preventDefault(){prevented=true;}});assert.ok(prevented);
    form.isSubmittingCard=true;assert.equal(view.leave(),false);assert.equal(prompted,0);
    form.isSubmittingCard=false;assert.equal(view.leave(),false);assert.equal(prompted,1);
    auth.authGeneration.value++;assert.equal(form.showAddCardModal,false);assert.ok(!view.hasOther());
    view.unmount();assert.equal(listeners.size,0);
});
