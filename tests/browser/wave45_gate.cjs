// Actual Vue + Flask + PG16. Use wave45_gate.py, never an existing server.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { createHash } = require('node:crypto');
const { chromium } = require('playwright-core');
const baseURL = process.env.GATE_URL;
assert.match(baseURL, /^http:\/\/127\.0\.0\.1:\d+$/);
const vue = fs.readFileSync(process.env.VUE_JS);
const sri = 'sha384-' + createHash('sha384').update(vue).digest('base64');
assert.ok(fs.readFileSync('frontend/html/index.html', 'utf8').includes(sri), 'Use the Vue distribution pinned by index.html');
const W = '/api/workspace/item';
const line = (printingId,qty) => ({printingId,qty});
const errors = [], puts = [], messages = [];
async function api(context, method, url, data, status = 200) {
    const response = await context.request.fetch(url, {method,data});
    assert.equal(response.status(),status, `${method} ${url}: ${await response.text().then(x=>x.slice(0,200))}`);
    return response.json();
}
async function tab(context, name) {
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    page.on('pageerror', e => { errors.push(String(e)); console.error('page error', e); });
    page.on('dialog', async d => {messages.push(d.message()); await d.accept()});
    page.on('request', r => {
        if (r.method()==='PUT' && r.url().includes(W+'/')) puts.push([name,new URL(r.url()).pathname,r.postDataJSON()]);
    });
    await page.goto('/', {waitUntil:'domcontentloaded'});
    await page.waitForFunction(() => !!document.querySelector('#app')?.__vue_app__?._instance?.proxy || !!document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy);
    await page.evaluate(() => {window.vm = document.querySelector('#app').__vue_app__._container._vnode.component.proxy;});
    await page.waitForFunction(() => window.vm.workspaceTree.length===3);
    return page;
}
async function open(page, id) {
    const entry = page.locator('.workspace-item').filter({has:page.locator(`[title="${id}"]`)});
    await entry.click();
    await page.waitForFunction(id => window.vm.activeDeckTab.title === id && !window.vm.activeDeckTab.hydrating,id);
}
const state = page => page.evaluate(() => {
    const t=window.vm.activeDeckTab;
    return {name:t.title,n:t.deck.length,v:t.baseRevision,dirty:t.dirty, issue:t.syncError?.status || null};
});
async function main() {
    const browser = await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome',headless:true,
        args:['--disable-dev-shm-usage','--no-sandbox']});
    try {
        const ctx = await browser.newContext({baseURL,viewport:{width:1366,height:850}});
        // Supply only the pinned runtime and neutral images. All application requests go to real Flask.
        await ctx.route('**/*', async route => {
            const url = new URL(route.request().url());
            if (url.hostname==='unpkg.com' && url.pathname.endsWith('/vue.global.prod.js')) {
                return route.fulfill({body:vue, contentType:'text/javascript', headers:{'Access-Control-Allow-Origin':'*'}});
            }
            if (route.request().resourceType()==='image') return route.fulfill({contentType:'image/svg+xml',
                body:'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="88"><rect width="64" height="88" fill="#284767"/></svg>'});
            return url.origin===baseURL ? route.continue() : route.abort();
        });
        const user = await api(ctx, 'POST','/api/auth/login',{username:'alice', password:'editor-fixture'});
        assert.equal(user.user.id,'a');
        const paths={};
        for (const [name,lines] of Object.entries({A:[line('starter',4),line('water',56)],B:[line('water',1)],C:[line('starter',1)]})) {
            const response = await api(ctx,'POST',W,{request_id:`test-${name}`,name,content:{schemaVersion:2,title:name,lines}});
            paths[name]=W+'/'+response.item.id;
        }
        const one=await tab(ctx,'one'), two=await tab(ctx,'two');
        await open(one,'A'); await open(one,'B'); await open(one,'C'); await open(two,'C');
        assert.equal(puts.length,0);
        console.log('real Vue: two windows, open/switch and hydrate: no PUT');
        // Delay a COMMITTED response, not the request. Continue editing locally during that gap.
        let signal, release;
        const held = new Promise(resolve=>{signal=resolve}), wait = new Promise(resolve=>{release=resolve});
        let hold = true;
        await one.route('**'+paths.C, async route => {
            if (!hold || route.request().method()!=='PUT') return route.continue();
            hold=false;
            const response = await route.fetch(); signal(response.status()); await wait;
            await route.fulfill({response});
        });
        await one.evaluate(()=>{ const v=window.vm; v.addToDeck(v.deck[0]); window.saving=v.saveCurrentDeck(); });
        assert.equal(await held,200);
        await one.evaluate(()=>{window.vm.addToDeck(window.vm.deck[0])});
        await open(one,'B'); release();
        await one.evaluate(()=>window.saving);
        await one.waitForFunction(()=>window.vm.deckTabs.find(t=>t.title==='C')?.baseRevision===3);
        assert.deepEqual(await state(one),{name:'B', n:1, v:1, dirty:false, issue:null});
        assert.deepEqual(puts.map(p=>[p[1],p[2].base_revision,p[2].content.lines[0].qty]),[[paths.C,1,2],[paths.C,2,3]]);
        assert.equal((await api(ctx,'GET',paths.C)).item.card_count,3);
        console.log('real PG: delayed ACK, 1→2→3 auto-drain while B remains untouched');
        await two.evaluate(async()=>{const v=window.vm; v.addToDeck(v.deck[0]);await v.saveCurrentDeck()});
        assert.deepEqual(await state(two),{name:'C', n:2, v:1, dirty:true, issue:409});
        assert.equal((await api(ctx,'GET',paths.C)).item.card_count,3);
        console.log('second window: 409 preserves 2 local cards and 3 remote cards');
        await open(one,'A');
        await publication(ctx,one,paths.A);
        assert.equal(puts.filter(p=>p[1]===paths.B).length,0);
        await one.setViewportSize({width:360,height:690});
        await one.waitForFunction(()=>!window.vm.isDesktop);
        assert.ok(await one.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
        assert.deepEqual(errors,[]);
        console.log('desktop + mobile mount, no uncaught page errors');
    } catch (e) {
        console.error('dialog log:',messages.slice(-6),'PUT attempts:',puts.map(x=>[x[0],x[1],x[2].base_revision]));
        throw e;
    } finally {await browser.close()}
}
async function publication(ctx, page, path) {
    assert.deepEqual(await state(page),{name:'A', n:60, v:1, dirty:false, issue:null});
    const edit = await page.evaluate(async () => {
        const v=window.vm, id=v.deck[1].uniqueId;
        const changed=await v.replacePrinting(v.activeDeckTab.id, id, 'art2');
        const face=v.deck[1].printingId, count=v.deck.length;
        v.undo();
        return [changed,face,count,v.deck[1].printingId,v.deck[1].uniqueId===id];
    });
    assert.deepEqual(edit,[true,'art2',60,'starter',true]);
    const first = await page.evaluate(async () => {
        const v=window.vm;
        await v.openSaveModal();
        v.saveIsPublic=true;
        const ok=await Promise.all([v.submitSaveDeck(),v.submitSaveDeck()]);
        return {ok, id:v.savedDeckId,error:v.share.error};
    });
    assert.deepEqual(first.ok,[true,false],JSON.stringify(first));
    assert.match(first.id,/^[A-Z0-9]{6}$/);
    const guest=await ctx.browser().newContext({baseURL});
    const live=`/api/deck/${first.id}`;
    const original=await api(guest,'GET',live);
    assert.equal(original.document.lines[0].qty,4);
    assert.equal(original.deck.length,60);
    const update = await page.evaluate(async id => {
        const v=window.vm; v.closeSharing();
        v.removeCardInstance(v.deck[0].uniqueId);
        v.addToDeck(v.deck.at(-1));
        await v.openSaveModal();
        const visibility=v.saveIsPublic;
        v.share.choice=`update:${id}`;
        v.saveIsPublic=true;
        const ok=await v.submitSaveDeck();
        return {ok,id:v.savedDeckId,error:v.share.error,visibility};
    },first.id);
    assert.deepEqual(update,{ok:true,id:first.id,error:'',visibility:false});
    const changed=await api(guest,'GET',live);
    assert.equal(changed.document.lines[0].qty,3);
    assert.equal(changed.deck.length,60);
    assert.equal(changed.source_revision,(await api(ctx,'GET',path)).item.revision);
    assert.equal((await api(ctx,'GET',path+'/shares')).shares.length,1);
    assert.equal((await api(ctx,'GET',live+'/releases')).releases.length,2);
    assert.ok(await page.evaluate(async()=>window.vm.revokeShare(window.vm.share.shares[0])));
    await api(guest,'GET',live,undefined,404);
    assert.deepEqual(await api(guest,'GET','/api/decks/public'),[]);
    await guest.close();
    await page.evaluate(()=>window.vm.closeSharing());
    console.log('60 cards: swap print/undo, double publish, 4→3+energy, link update, revoke');
}
main().catch(e=>{console.error(e);process.exitCode=1});
