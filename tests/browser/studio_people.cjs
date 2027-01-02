'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules flock -w 2400 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_people.cjs
// Set PEOPLE_OUT for local screenshots. All requests are intercepted, including static dependencies.
const {test,before,after} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');
const html = name => fs.readFileSync('frontend/html/' + name, 'utf8');
const index = html('index.html').replace(/{% include '([^']+)' %}/g, (_,file) => html(file));
const origin = 'https://studio-people.test';
const users = '/api/admin/users', season = '/api/admin/regulation-settings';
const directory = '[data-layer="管理面板"]', person = '[data-layer="編輯用戶"]', settings = '[data-layer="賽制設定"]';
const button = (loc,name) => loc.getByRole('button',{name, exact:true});
const account = (p, name) => p.locator('.people-row').filter({hasText:name});
const user = {id:'f0',username:'Demo',is_admin:true,role:'admin'};
const dataset = () => ['Demo','星海旅人','Alan','白夜','Rin','海風','Nova','Terry','風'.repeat(70)].map((username,i)=>({
    id:'f'+i,username,email:i===5?null:`${i===8?'x'.repeat(88):'player'+i}@example.invalid`,
    is_verified:i!==1 && i!==5, ai_enabled:i%3!==0, role:i===0||i===3?'admin':'user', created_at:`2026-12-${29-i}T08:00:00Z`
}));
let browser;
before(async()=>{ browser=await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome',
    headless:true,args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking']}); });
after(async()=>browser?.close());
async function open(t, mobile=false){
    const p=await browser.newPage({viewport:mobile?{width:390,height:844}:{width:1440,height:900},hasTouch:mobile,isMobile:mobile,
        reducedMotion:'reduce',serviceWorkers:'block',timezoneId:'Asia/Hong_Kong'});
    p.setDefaultTimeout(6000);
    const errors=[],calls=[],rows=dataset();
    const data={p,calls,rows,marks:['H','I','J'],reject:0};
    p.on('pageerror',e=>errors.push(e.message));
    p.on('dialog',d=>{errors.push(d.message());d.dismiss();});
    t.after(async()=>{await p.close();assert.deepEqual(errors,[]);});
    await p.route('**/*',route=>{
        const req=route.request(), url=new URL(req.url()), file=url.pathname, method=req.method();
        if(url.origin===origin){
            if(file==='/')return route.fulfill({body:index,contentType:'text/html; charset=utf-8'});
            if(file.startsWith('/static/'))return route.fulfill({path:'frontend/'+file.slice(8)});
            if(file==='/favicon.ico')return route.fulfill({status:204});
            if(file==='/api/auth/user')return route.fulfill({json:{is_authenticated:true,user}});
            if(file==='/api/workspace')return route.fulfill({json:{success:true,workspace:[]}});
            if(file.startsWith('/api/admin/')){
                const body=method==='GET'?null:req.postDataJSON();
                calls.push({file,method,body});
                if (data.reject){const status=data.reject;data.reject=0;return route.fulfill({status,json:{success:false}});}
                const ok=(fields={})=>route.fulfill({json:{success:true,...fields}});
                if(file===users && method==='GET')return ok({users:rows});
                if(file===season && method==='GET')return ok({marks:data.marks.map(mark=>({mark,is_standard:true})),standard_marks:data.marks});
                if(file===season && method==='PUT'){
                    data.marks=body.standard_marks;
                    return ok({standard_marks:data.marks,regulation_version:8,rotated_embeddings_deleted:16});
                }
                if (file.startsWith(users+'/') && method==='PUT'){
                    const row=rows.find(r=>file===users+'/'+r.id);
                    for(const field of ['username','email','ai_enabled'])if(field in body)row[field]=body[field];
                    return ok();
                }
                if(method==='POST' && file.startsWith(users+'/')){
                    const row=rows.find(r=>r.id===body.user_id);
                    if(file===users+'/role')row.role=body.role;
                    else if(file===users+'/verify')row.is_verified=true;
                    else if(file===users+'/delete')rows.splice(rows.indexOf(row),1);
                    else errors.push(file);
                    return ok();
                }
            }
        }
        errors.push(method+' '+req.url());return route.abort();
    });
    await p.goto(origin,{timeout:20000});
    await p.waitForFunction(()=>{
        window.vm=document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return vm?.user?.is_admin && vm?.activeDeckTab;
    },undefined,{timeout:20000});
    assert.deepEqual(calls,[]);
    return data;
}
async function shot(p,name){
    await p.evaluate(()=>document.fonts.ready);
    if(process.env.PEOPLE_OUT){
        await p.screenshot({path:path.join(process.env.PEOPLE_OUT,name+'.png'),animations:'disabled'});
    }
    const overflow=await p.locator('.people-layer:not([inert])').evaluate(el=>{
        const panel=el.querySelector('.modal-panel');
        const box=panel.getBoundingClientRect();
        return [box.left < -1 || box.right>innerWidth+1 || box.bottom>innerHeight+1,
            ...[panel,panel.querySelector('.people-scroll')].map(e=>e.scrollWidth>e.clientWidth+1)];
    });
    assert.deepEqual(overflow,[false,false,false],name);
}
const writes = d => d.calls.filter(c=>c.method!=='GET');
const done = p => p.locator(person).waitFor({state:'hidden'});

test('目錄、搜尋、本人保護、核對變更、讀回、角色和刪除',async t=>{
    const d=await open(t),{p}=d, detail=p.locator(person);
    await p.evaluate(()=>vm.openAdminPanel());
    await account(p,'Demo').waitFor();
    assert.deepEqual(d.calls,[{file:users,method:'GET',body:null}]);
    await shot(p,'people-1440');
    await account(p,'Demo').click();
    assert.equal(await detail.locator('button').count(),1);
    await p.keyboard.press('Escape');await done(p);
    await p.waitForFunction(()=>document.activeElement.matches('.people-row'));
    assert.equal(await account(p,'Demo').evaluate(b=>document.activeElement===b),true);
    const search=p.locator('#people-search');
    await search.fill('  PLAYER1@EXAMPLE.INVALID ');
    assert.equal(await p.locator('.people-row').count(),1);
    assert.doesNotMatch(await p.locator(directory).innerText(),/player1@/);
    await search.fill('not found');await button(p,'清除搜尋和篩選').click();
    await p.locator('.people-tabs button').filter({hasText:'未驗證'}).click();
    assert.equal(await p.locator('.people-row').count(),2);
    await account(p,'星海').click();await shot(p,'details-1440');
    await button(detail,'手動驗證').click();
    assert.ok(await button(detail,'確認手動驗證').isDisabled());
    await detail.getByRole('checkbox').check();await button(detail,'確認手動驗證').click();await done(p);
    assert.equal(await p.locator('.people-row').count(),1);
    await p.locator('.people-tabs button').filter({hasText:'全部'}).click();
    await account(p,'星海').click();await button(detail,'編輯資料').click();
    await detail.getByLabel('電郵',{exact:true}).fill('');await button(detail,'核對變更').click();
    assert.match(await detail.innerText(),/不能清除/);
    await detail.getByLabel('電郵',{exact:true}).fill('new@example.invalid');await button(detail,'核對變更').click();
    await detail.getByRole('checkbox').check();await button(detail,'確認儲存').click();await done(p);
    await account(p,'星海').click();await button(detail,'停用 AI 助手').click();
    await button(detail,'確認停用 AI 助手').click();await done(p);
    assert.match(await account(p,'星海').innerText(),/已停用/);
    await account(p,'星海').click();await button(detail,'設為管理員').click();
    await detail.getByRole('checkbox').check();await button(detail,'確認設為管理員').click();await done(p);
    assert.match(await account(p,'星海').innerText(),/一直可用/);
    await account(p,'星海').click();await button(detail,'刪除帳戶').click();
    await shot(p,'delete-1440');
    await detail.getByRole('textbox').fill('Demo');assert.ok(await button(detail,'永久刪除帳戶').isDisabled());
    await detail.getByRole('textbox').fill('星海旅人');await button(detail,'永久刪除帳戶').click();await done(p);
    assert.equal(await account(p,'星海').count(),0);
    assert.deepEqual(writes(d),[
        {file:users+'/verify',method:'POST',body:{user_id:'f1'}},
        {file:users+'/f1',method:'PUT',body:{email:'new@example.invalid'}},
        {file:users+'/f1',method:'PUT',body:{ai_enabled:false}},
        {file:users+'/role',method:'POST',body:{user_id:'f1',role:'admin'}},
        {file:users+'/delete',method:'POST',body:{user_id:'f1'}}
    ]);
});

test('手機：獨立賽季、差異及回讀，觸控、長字、鍵盤、重試及權限失效',async t=>{
    const d=await open(t,true),{p}=d, reg=p.locator(settings), detail=p.locator(person);
    await p.evaluate(()=>vm.openRegulationModal());
    assert.deepEqual(d.calls,[{file:season,method:'GET',body:null}]);
    assert.ok(await button(reg,'核對賽季變更').isDisabled());
    for(const letter of ['H','I','J']) await button(reg,letter).tap();
    assert.ok(await button(reg,'核對賽季變更').isDisabled());
    for(const letter of ['K','J','I']) await button(reg,letter).tap();
    assert.deepEqual(await p.evaluate(()=>vm.seasonDiff),{added:['K'],removed:['H']});
    await shot(p,'season-390');
    await button(reg,'核對賽季變更').tap();assert.equal(writes(d).length,0);
    await shot(p,'season-review-390');
    await reg.getByRole('checkbox').check();await button(reg,'確認更新賽季').tap();
    await reg.getByText(/版本 8/).waitFor();
    assert.deepEqual(writes(d),[{file:season,method:'PUT',body:{standard_marks:['I','J','K']}}]);
    await p.keyboard.press('Escape');
    await p.evaluate(()=>vm.openAdminPanel());
    await shot(p,'people-390');
    await p.setViewportSize({width:360,height:748});await shot(p,'people-360');
    await account(p,'風風').tap();await shot(p,'long-360');await p.keyboard.press('Escape');
    await account(p,'星海').tap();await shot(p,'details-360');
    await button(detail,'重設密碼').tap();
    await detail.locator('[type=password]').first().fill('Test-only-demo');
    await p.setViewportSize({width:360,height:370});
    await detail.locator('[type=password]').last().fill('Test-only-demo');
    await shot(p,'keyboard-360');
    await p.keyboard.press('Escape');await done(p);
    assert.deepEqual(await p.evaluate(()=>[vm.editUserData.password,vm.person.repeat,vm.person.target]),['','',null]);
    await p.setViewportSize({width:360,height:748});
    d.reject=503;await button(p,'重新整理用戶清單').tap();await button(p,'重新載入清單').waitFor();
    await button(p,'重新載入清單').tap();await account(p,'星海').tap();
    await button(detail,'停用 AI 助手').tap();d.reject=403;await button(detail,'確認停用 AI 助手').tap();
    await done(p);assert.match(await p.locator(directory).innerText(),/沒有管理員權限/);
    assert.deepEqual(await p.evaluate(()=>[vm.adminUsers.length,vm.person.target,vm.adminUserSearch]),[0,null,'']);
    assert.equal(writes(d).length,1);
});
