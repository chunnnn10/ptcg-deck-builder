'use strict';
// node --test tests/js/studio_people.cjs — actual local Vue watchers, no DOM or network.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const script = file => new vm.Script(fs.readFileSync(path.resolve(__dirname, '../../frontend/js', file), 'utf8'), {filename:file});
const vue = script('vendor/vue-3.5.40.global.prod.js');
const people = script('admin_function.js');
const users = '/api/admin/users';
const season = '/api/admin/regulation-settings';
const row = (id, role='user') => ({id,username:'用戶'+id,email:id+'@example.invalid',role,ai_enabled:false,is_verified:false});
const self = row('a','admin'), other = row('b'), admin = row('c','admin');
const json = (data, status=200) => ({ok:status===200,status,json:async()=>data});
const list = (...rows) => json({success:true,users:structuredClone(rows)});
const marks = (...letters) => json({success:true,marks:letters.map(mark=>({mark,is_standard:true})),standard_marks:letters});
const ok = () => json({success:true});
const denied = status => json({success:false,error:'not for display'}, status);
const tick = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
    let resolve;
    const promise = new Promise(r=>{resolve=r;});
    return {resolve,promise};
}
function setup(t) {
    const calls=[], replies=[], timers=new Map();
    const ctx=vm.createContext({
        AbortController,
        setTimeout(fn,ms){timers.set(fn,ms);return fn;},clearTimeout(fn){timers.delete(fn);},
        fetch(url,init){
            calls.push({url,method:init.method,body:init.body && JSON.parse(init.body),signal:init.signal,cache:init.cache});
            return replies.shift();
        }
    });
    vue.runInContext(ctx);
    people.runInContext(ctx);
    const auth={user:ctx.Vue.ref({id:self.id,is_admin:true,role:'admin'}),authGeneration:ctx.Vue.ref(1)};
    const api=ctx.useAdminUpdate(auth);
    const writes=()=>calls.filter(c=>c.method!=='GET').map(({url,method,body})=>({url,method,body}));
    t.after(()=>{
        assert.equal(timers.size,0,'cancel timers when the request finishes');
        assert.ok(calls.every(c=>c.cache==='no-store' && (c.url===season || c.url.startsWith(users))));
        assert.equal(replies.length,0,'expected API responses all consumed');
    });
    return {api,auth,calls,replies,writes,timers};
}

test('訪客、普通用戶與降權均不可讀寫；本人與最後一位管理員有保護',async t=>{
    const {api:a,auth,calls,replies}=setup(t);
    const actor=auth.user.value;
    for(const u of [null, {id:'b',is_admin:false,role:'user'}]){
        auth.user.value=u;
        await a.openAdminPanel();
        assert.match(a.peopleList.error,/登入|權限/);
        a.showAdminPanel.value=false;
        await a.openRegulationModal();
        assert.match(a.seasonView.error,/登入|權限/);
        assert.equal(calls.length,0);
    }
    auth.user.value=actor;
    replies.push(list(self,other));await a.openAdminPanel();
    for(const action of ['role','verify','delete','profile','ai','password'])assert.equal(a.canChangePerson(self,action),false);
    assert.ok(a.peopleLastAdmin(self));
    for(const fn of [a.toggleAiAccess,a.toggleUserRole,a.verifyUser,a.deleteUser])fn(self);
    assert.equal(a.showEditUserModal.value,false);
    replies.push(list(admin,other));await a.loadAdminUsers();
    assert.equal(a.canChangePerson(admin,'role'),false);
    assert.equal(a.canChangePerson(admin,'delete'),false);
    a.openEditUserModal(other);a.personStep('password');
    a.editUserData.password=a.person.repeat='test-only';
    auth.user.value.role='user';
    assert.equal(a.showAdminPanel.value,false);
    assert.deepEqual([a.person.target,a.person.repeat,a.editUserData.password,a.adminUsers.value.length],[null,'','',0]);
    assert.equal(calls.length,2);
});

test('搜尋與分頁不另發查詢；慢讀、重新整理、空清單、未明狀態',async t=>{
    const {api:a,calls,replies,timers}=setup(t);
    const old=deferred();
    replies.push(old.promise,list(self,...Array.from({length:30},(_,i)=>row('ID'+i))));
    const pending=a.openAdminPanel();
    for(const [fn,ms] of timers)if(ms===3000)fn();
    assert.ok(a.adminUsersLoading.value && a.peopleList.slow);
    await a.loadAdminUsers();
    assert.ok(calls[0].signal.aborted);
    old.resolve(denied(403));await pending;
    assert.equal(a.adminStats.totalUsers,31);
    assert.equal(a.peopleList.error,'');
    a.peoplePage(2);assert.equal(a.peopleRows.value.length,6);
    a.adminUserSearch.value=' id23@EXAMPLE.invalid ';a.filterAdminUsers();
    assert.equal(a.peopleList.page,1);assert.equal(a.peopleRows.value[0].id,'ID23');
    assert.equal(calls.length,2);
    a.clearPeopleFilter();
    replies.push(list(),list({...other,ai_enabled:'false',is_verified:null}));
    await a.loadAdminUsers();assert.equal(a.adminStats.totalUsers,0);assert.equal(a.peopleList.error,'');
    await a.loadAdminUsers();
    const u=a.adminUsers.value[0];
    assert.match(a.peopleAI(u),/未知/);assert.match(a.peopleVerified(u),/未知/);
    assert.equal(a.canChangePerson(u,'ai'),false);assert.equal(a.canChangePerson(u,'verify'),false);
});

test('同帳戶重登入與換戶：延遲 JSON、舊 403 和已關窗的讀取不能改寫新畫面',async t=>{
    const {api:a,auth,replies,calls}=setup(t);
    const late=deferred();
    replies.push({status:200,ok:true,json:()=>late.promise},list(self,other));
    const first=a.openAdminPanel();await tick();
    auth.authGeneration.value++;
    assert.equal(a.showAdminPanel.value,false);assert.ok(calls[0].signal.aborted);
    await a.openAdminPanel();
    late.resolve({success:true,users:[admin]});await first;
    assert.equal(a.adminStats.totalUsers,2);
    a.adminUserSearch.value='private';
    const stale=deferred();replies.push(stale.promise,list(admin));
    const old=a.loadAdminUsers();
    auth.user.value={id:'c',is_admin:true};
    assert.equal(a.adminUserSearch.value,'');
    await a.openAdminPanel();stale.resolve(denied(403));await old;
    assert.equal(a.peopleList.error,'');assert.equal(a.adminUsers.value[0].id,'c');
    const closed=deferred();replies.push(closed.promise);
    const load=a.openRegulationModal();a.showRegulationModal.value=false;
    closed.resolve(marks('G'));await load;
    assert.equal(a.regulationMarks.value.length,0);
});

test('儲存前核對變更：遇到角色、AI、最後管理員人數變更時不得送舊值',async t=>{
    const {api:a,replies,writes}=setup(t);
    for(const changed of [{role:'admin'},{ai_enabled:true},{username:'已更新'}]){
        replies.push(list(self,other),list(self,{...other,...changed}));
        await a.openAdminPanel();a.openEditUserModal(other);a.personStep('profile');
        a.editUserData.username='準備改名';a.submitEditUser();await a.confirmPerson();
        assert.match(a.peopleList.error,/未有提交/);
    }
    replies.push(list(self,admin),list(admin));
    await a.openAdminPanel();a.deleteUser(admin);a.person.typed=admin.username;await a.confirmPerson();
    assert.match(a.peopleList.error,/未有提交/);assert.deepEqual(writes(),[]);
});

test('只送改動：改名、AI 布林 true/false、降權；連按不重送，核對讀回結果',async t=>{
    const {api:a,replies,writes}=setup(t);
    const named={...other,username:'新名稱'}, enabled={...named,ai_enabled:true};
    replies.push(list(self,other,admin));await a.openAdminPanel();
    a.openEditUserModal(other);a.personStep('profile');a.editUserData.username=' 新名稱 ';
    a.submitEditUser();assert.equal(writes().length,0);
    replies.push(list(self,other,admin),ok(),list(self,named,admin));
    await Promise.all([a.confirmPerson(),a.confirmPerson()]);
    for(const [start,end] of [[named,enabled],[enabled,named]]){
        a.toggleAiAccess(start);replies.push(list(self,start,admin),ok(),list(self,end,admin));
        await a.confirmPerson();assert.match(a.peopleList.notice,/已更新 AI/);
    }
    a.toggleUserRole(admin);await a.confirmPerson();assert.equal(writes().length,3);
    a.person.acknowledged=true;
    replies.push(list(self,named,admin),ok(),list(self,named,admin));
    await a.confirmPerson();assert.match(a.peopleList.error,/不符/);
    assert.deepEqual(writes(),[
        {url:users+'/b',method:'PUT',body:{username:'新名稱'}},
        {url:users+'/b',method:'PUT',body:{ai_enabled:true}},
        {url:users+'/b',method:'PUT',body:{ai_enabled:false}},
        {url:users+'/role',method:'POST',body:{user_id:'c',role:'user'}}
    ]);
});

test('密碼分開提交、校驗、失敗後清空、重試；在途寫入不跨帳戶、不再讀取',async t=>{
    const {api:a,auth,calls,replies,writes}=setup(t);
    replies.push(list(self,other));await a.openAdminPanel();a.openEditUserModal(other);a.personStep('password');
    a.editUserData.password='demo-only';a.person.repeat='demo';a.submitEditUser();
    assert.match(a.person.error,/不相符/);
    a.person.repeat='demo-only';a.submitEditUser();a.person.acknowledged=true;
    replies.push(list(self,other),denied(400));await a.confirmPerson();
    assert.equal(a.person.step,'password');assert.doesNotMatch(a.person.error,/not for display/);
    assert.deepEqual([a.editUserData.password,a.person.repeat],['','']);
    const late=deferred();replies.push(list(self,other),late.promise);
    a.editUserData.password=a.person.repeat='retry-demo';a.submitEditUser();a.person.acknowledged=true;
    const save=a.confirmPerson();await tick();
    assert.deepEqual([a.editUserData.password,a.person.repeat],['','']);
    assert.deepEqual(writes(),['demo-only','retry-demo'].map(password=>({url:users+'/b',method:'PUT',body:{password}})));
    auth.user.value={id:'c',is_admin:true};assert.ok(calls.at(-1).signal.aborted);
    replies.push(list(admin));await a.openAdminPanel();late.resolve(ok());await save;
    assert.equal(calls.length,6);assert.equal(a.adminUsers.value[0].id,'c');assert.equal(a.peopleList.notice,'');
});

test('核對期間關窗不寫入；送出後 5xx 結果未明，只能重新讀取；401 清除清單',async t=>{
    const {api:a,replies,writes}=setup(t);
    const preflight=deferred();replies.push(list(self,other),preflight.promise);
    await a.openAdminPanel();a.toggleAiAccess(other);const save=a.confirmPerson();
    a.showEditUserModal.value=false;preflight.resolve(list(self,other));await save;
    assert.deepEqual(writes(),[]);
    replies.push(list(self,other),denied(500),denied(401));
    a.toggleAiAccess(other);await a.confirmPerson();await a.confirmPerson();
    assert.equal(writes().length,1);assert.match(a.peopleList.error,/勿重複提交/);
    await a.loadAdminUsers();assert.match(a.peopleList.error,/登入已失效/);
    assert.equal(a.adminUsers.value.length,0);
});

test('賽季不讀用戶；拒絕後備資料與過期差異；錯誤後重新核對，回傳不符不能報成功',async t=>{
    const {api:a,replies,writes,calls}=setup(t);
    replies.push(json({success:true,marks:[],standard_marks:['F','G','H','I','J']}),marks('H','I'));
    await a.openRegulationModal();assert.match(a.seasonView.error,/不能用預設值/);
    await a.loadRegulationSettings();a.toggleRegulationMark('K');a.reviewSeason(true);
    await a.saveRegulationSettings();assert.equal(calls.length,2);
    a.seasonView.acknowledged=true;replies.push(marks('I','J'));await a.saveRegulationSettings();
    assert.match(a.seasonView.error,/已由其他人更改/);assert.equal(writes().length,0);
    a.toggleRegulationMark('L');a.reviewSeason(true);a.seasonView.acknowledged=true;
    replies.push(denied(503));await a.saveRegulationSettings();assert.equal(a.seasonView.acknowledged,false);
    a.seasonView.acknowledged=true;replies.push(marks('I','J'),marks('J'));await a.saveRegulationSettings();
    assert.match(a.seasonView.error,/結果未明/);assert.equal(a.seasonView.notice,'');
    assert.ok(calls.every(c=>c.url===season));
    assert.deepEqual(writes(),[{url:season,method:'PUT',body:{standard_marks:['I','J','L']}}]);
});
