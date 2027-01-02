'use strict';
// Production page, isolated accounts, and no upstream calls. Run from repo root.
const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const {chromium}=require('playwright-core');
const fs=require('node:fs');
const markup=file=>fs.readFileSync('frontend/html/'+file,'utf8');
const index=markup('index.html').replace(/{% include '([^']+)' %}/g,(_,file)=>markup(file));
const origin='https://studio-shell.example.invalid';
let browser;
before(async()=>{browser=await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome',args:['--no-sandbox','--disable-dev-shm-usage']});});
after(()=>browser?.close());
async function mount(t,role='guest',mobile=false) {
    const page=await browser.newPage({viewport:mobile?{width:360,height:720}:{width:1440,height:860},hasTouch:mobile,isMobile:mobile,serviceWorkers:'block'});
    const errors=[], calls=[];
    page.on('pageerror',e=>errors.push(String(e)));
    page.setDefaultTimeout(30000);
    t.after(async()=>{await page.close();assert.deepEqual(errors,[]);});
    const user=role==='guest'?null:{id:'sample',username:'桌面訪客'+('abc'.repeat(44)),email:'example@example.invalid',is_admin:role==='admin',role};
    await page.route('**/*',route=>{
        const req=route.request(),u=new URL(req.url()),f=u.pathname;
        if(u.origin!==origin)return route.abort();
        if(f==='/')return route.fulfill({body:index,contentType:'text/html; charset=utf-8'});
        if(f.startsWith('/static/')){
            if(mobile&&f.endsWith('.woff2'))return route.abort(); // font unavailable: layout must remain navigable
            return route.fulfill({path:'frontend/'+f.slice(8)});
        }
        if(f==='/favicon.ico')return route.fulfill({status:204});
        calls.push(req.method()+' '+f);
        const json=data=>route.fulfill({json:{success:true,...data}});
        if(f==='/api/auth/user')return json({is_authenticated:!!user,user});
        if(f==='/api/workspace')return json({workspace:[]});
        if(f==='/api/regulation-settings')return json({standard_marks:['H','I','J']});
        if(f.endsWith('/search'))return route.fulfill({json:[]});
        return route.fulfill({status:503,json:{success:false,error:'offline'}});
    });
    if(mobile)await page.addInitScript(()=>localStorage.setItem('ptcg.studio.appearance',JSON.stringify({palette:'amber',motion:'reduced',density:'comfy'})));
    await page.goto(origin,{waitUntil:"domcontentloaded"});
    await page.waitForFunction(()=>{
        window.vm=document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return vm?.authGeneration && !vm.workspaceLoading && vm.activeDeckTab;
    });
    return {p:page,calls};
}
async function fits(p){
    const dimensions=await p.evaluate(()=>[innerWidth,document.documentElement.scrollWidth,document.querySelector('#show-tools').getBoundingClientRect().right]);
    assert.ok(dimensions[1]<=dimensions[0]&&dimensions[2]<=dimensions[0],JSON.stringify(dimensions));
}
const focused=(p,selector)=>p.waitForFunction(sel=>document.activeElement?.matches(sel),selector);
test('Tools: keyboard search, focus return, authenticated restrictions, no edits or admin prefetch',async t=>{
    const {p,calls}=await mount(t,'user');
    const more=p.locator('#show-tools');
    const snapshot=()=>p.evaluate(()=>[vm.activeDeckTab.id,vm.activeDeckTab.editSeq,vm.deck.length,vm.activeDeckTab.dirty]);
    await p.evaluate(()=>vm.addToDeck({printingId:'example',name:'虛構測試卡',card_type:'Trainer'}));
    const initial=await snapshot(); assert.equal(initial[2],1);
    await more.focus(); await p.keyboard.press('Control+k'); await focused(p,'#find-tool');
    const box=p.locator('#find-tool'),commands=p.locator('#hub-tools [data-command]');
    const labels=await commands.evaluateAll(els=>els.map(el=>el.innerText));
    for(const label of ['公開牌組','奶爸賽事','Limitless','匯入牌組','匯出牌組','個人設定','管理我的分享','牌表 PNG','起手模擬','清空目前分頁'])assert.ok(labels.some(title=>title.includes(label)),label);
    assert.ok(!labels.some(title=>title.includes('管理中心')));
    await box.fill('admin'); assert.equal(await commands.count(),0);
    await p.getByRole('button',{name:'清除搜尋'}).click(); await focused(p,'#find-tool');
    await box.fill('圖片'); assert.equal(await commands.count(),1);
    await box.press('ArrowDown'); await focused(p,'[data-command]');await p.keyboard.press('ArrowUp');await focused(p,'#find-tool');
    await box.fill('刪除全部'); await box.press('Enter');await focused(p,'[data-command].danger');
    await p.keyboard.press('Escape'); await focused(p,'#show-tools');
    await p.keyboard.press('Control+k'); await focused(p,'#find-tool'); assert.equal(await box.inputValue(),'');
    await box.fill('快捷鍵');await box.press('Enter');await p.locator('[data-layer="快捷鍵"]').waitFor();
    await p.keyboard.press('Escape');await focused(p,'#show-tools');
    await more.click();await p.locator('#hub-tools [data-dismiss]').focus();await p.keyboard.press('Shift+Tab');
    assert.equal(await p.evaluate(()=>document.activeElement===document.querySelector('#hub-tools [data-command].danger')),true);
    await p.keyboard.press('Escape'); await focused(p,'#show-tools');
    await p.locator('.account-btn').click();await p.keyboard.press('Escape');await focused(p,'.account-btn');
    assert.deepEqual(await snapshot(),initial);
    assert.deepEqual(calls.filter(req=>req.includes('/admin/')||req.startsWith('PUT')),[]);
    await fits(p);
});
test('Guest: navigation, mobile safe widths with unavailable icon fonts, amber preferences and touch',async t=>{
    const {p,calls}=await mount(t,'guest',true);
    assert.deepEqual(await p.evaluate(()=>[document.documentElement.dataset.palette,document.documentElement.dataset.motion]),['amber','reduced']);
    for(const [width,height]of [[320,620],[360,700],[390,840],[412,880],[725,355],[768,900],[920,768],[1221,920],[360,700]]){
        await p.setViewportSize({width,height});
        await p.waitForFunction(()=>vm.isDesktop===(innerWidth>=768));
        await fits(p);
    }
    for(const title of ['工作區','卡牌庫','牌組']){
        await p.locator('.tool-rail button').filter({hasText:title}).first().tap(); await fits(p);
    }
    await p.locator('#show-tools').tap();await p.locator('#hub-tools').waitFor(); await fits(p);
    assert.equal(await p.locator('#hub-tools [data-command]').filter({hasText:/管理中心|管理我的分享/}).count(),0);
    assert.equal(await p.evaluate(()=>[...document.querySelectorAll('#hub-tools [data-command]')].every(el=>el.getBoundingClientRect().height>=44)),true);
    await p.locator('#find-tool').fill('導入');await p.locator('#hub-tools [data-command]').tap();
    await p.locator('[data-layer="匯入牌組"]').waitFor();await fits(p);
    await p.keyboard.press('Escape'); await p.locator('[data-layer="匯入牌組"]').waitFor({state:'hidden'});
    assert.deepEqual(calls.filter(req=>req.includes('/admin/')),[]);
});
test('Administrator: exactly one entry, opening the tools never starts any privileged work', async t=>{
    const {p,calls}=await mount(t,'admin');
    await p.locator('#show-tools').click();
    await p.locator('#find-tool').fill('ＡＤＭＩＮ');
    assert.equal(await p.locator('#hub-tools [data-command]').count(),1);
    assert.match(await p.locator('#hub-tools [data-command]').innerText(),/管理中心/);
    assert.deepEqual(calls.filter(req=>req.includes('/admin/')||req.startsWith('POST')),[]);
    await p.keyboard.press('Escape');await focused(p,'#show-tools');
});
