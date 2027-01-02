'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {chromium} = require('playwright-core');

test('localhost Chrome · 保留主畫面圖示，不建立離線編輯器，安全移除舊快取', {timeout:90000}, async t => {
    const flask = spawn('python3',['-u','tests/test_studio_pwa.py','--localhost'],{stdio:['ignore','pipe','inherit']});
    t.after(() => flask.kill());
    const origin = String((await Promise.race([once(flask.stdout,'data'), once(flask,'exit').then(()=>{throw Error('Flask fixture failed to start');})]))[0]).trim();
    assert.match(origin,/^http:\/\/localhost:\d+$/);
    const ctx = await chromium.launchPersistentContext('', {executablePath:process.env.CHROME || '/usr/bin/google-chrome',
        viewport:{width:390,height:844},isMobile:true,hasTouch:true,
        args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking',
            '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1']});
    const errors=[];
    t.after(async () => { await ctx.close(); assert.deepEqual(errors,[]); });
    const p = ctx.pages()[0];
    p.on('pageerror',err=>errors.push(err.message));
    await p.goto(origin+'/');
    await p.locator('#show-tools').tap();
    assert.doesNotMatch(await p.locator('#hub-tools').innerText(), /安裝|離線|部署|PWA/i);
    await p.locator('#find-tool').fill('離線');
    assert.equal(await p.locator('#hub-tools [data-command]').count(),0);
    assert.equal(await p.locator('.wordmark img').evaluate(el=>el.naturalWidth),256);
    assert.equal(await p.title(),'Chun Deck Builder');
    assert.equal(await p.locator('html').getAttribute('data-palette'),'amber');
    const cdp=await ctx.newCDPSession(p);
    const manifest=await cdp.send('Page.getAppManifest');
    assert.equal(manifest.url,origin+'/static/pwa/manifest.webmanifest');
    assert.equal(JSON.parse(manifest.data).display,'standalone');
    assert.equal(JSON.parse(manifest.data).short_name,'Chun');
    assert.deepEqual((await cdp.send('Page.getInstallabilityErrors')).installabilityErrors,[]);
    assert.deepEqual(await p.evaluate(async()=>[await caches.keys(),(await navigator.serviceWorker.getRegistrations()).length]),[[],0]);
    const previous=async legacy=>ctx.request.post(origin+'/__fixture',{data:{legacy}});
    await previous(true);
    await p.evaluate(async()=>{
        await navigator.serviceWorker.register('/sw.js',{scope:'/',updateViaCache:'none'});
        await navigator.serviceWorker.ready;
        localStorage.setItem('draft:fixture','do not delete');
        for (const key of ['ptcg-hub:studio-kit:legacy','other-app']) await caches.open(key);
    });
    await previous(false);
    await p.evaluate(async()=> (await navigator.serviceWorker.getRegistration()).update());
    await p.waitForFunction(async()=>!(await navigator.serviceWorker.getRegistration()));
    await p.reload();
    await p.locator('#show-tools').waitFor();
    assert.deepEqual(await p.evaluate(async()=>[await caches.keys(), localStorage.getItem('draft:fixture'),
        (await navigator.serviceWorker.getRegistrations()).length]),[['other-app'],'do not delete',0]);
});
