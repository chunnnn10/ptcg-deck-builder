'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules CHROME=/usr/bin/google-chrome [STUDIO_AUTH_SHOTS=dir] \
//   flock -w 600 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_auth.cjs
// Full local editor + synthetic in-process API. No server, external assets, real users or mail.
const { before, after, test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright-core');
const root = path.resolve(__dirname, '../../frontend');
const template = name => fs.readFileSync(path.join(root, 'html', name), 'utf8');
const index = template('index.html').replace(/{% include '([^']+)' %}/g, (_, file) => template(file));
const origin = 'https://auth.studio.test';
const shots = process.env.STUDIO_AUTH_SHOTS;
const fixture = 'offline-fixture';
const address = fixture + '@example.invalid';
const reset = '/reset-password/' + fixture;
const account = (id, username = '測試員' + id) => ({ id, username, is_admin: false, role: 'user' });
let browser;
before(async () => {
    browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME || '/usr/bin/google-chrome',
        args: ['--no-sandbox', '--disable-background-networking', '--disable-dev-shm-usage'] });
});
after(async () => browser?.close());

const dialog = p => p.locator('.auth-layer [role=dialog]');
const button = (p, name) => dialog(p).getByRole('button', { name, exact: true });
const waitStep = (p, view) => p.waitForFunction(view => v.authView === view && !v.authBusy, view);
const active = p => p.evaluate(() => document.activeElement.id);
const submit = p => dialog(p).locator('[type=submit]');
const loginFields = async p => { await p.fill('#auth-0', address); await p.fill('#auth-2', fixture); };
const openLogin = async p => { await p.locator('.account-btn').click(); await waitStep(p, 'login'); };
const openLogout = async p => {
    await p.locator('.account-btn').click();
    await p.locator('.popover button').filter({hasText:'登出'}).click();
    await waitStep(p, 'logout');
};
async function capture(p, name) {
    if (!shots) return;
    await p.evaluate(async () => { await document.fonts.ready; await Promise.allSettled(document.getAnimations().filter(a => a.effect?.getTiming().iterations !== Infinity).map(a => a.finished)); });
    assert.equal(await p.evaluate(() => [...document.querySelectorAll('.auth-layer input')].some(el => !!el.value)), false);
    await p.screenshot({ path: path.join(shots, `${name}.png`), animations: 'disabled' });
}

async function editor(t, { width = 1440, user = null, url = '/', initialError = false } = {}) {
    const mobile = width < 768;
    const p = await browser.newPage({ viewport: {width, height: mobile ? 760 : 900}, deviceScaleFactor:1,
        isMobile:mobile, hasTouch:mobile, serviceWorkers:'block' });
    p.setDefaultTimeout(12000);
    const store = { user, calls: {}, writes:0, unauthorized:false, overrides:{}, errors:[] };
    const problem = text => store.errors.push(text);
    p.on('pageerror', e => problem(e.name));
    p.on('dialog', d => { problem('native dialog'); d.dismiss(); });
    p.on('console', m => { if (m.type() === 'log' && m.text().includes(fixture)) problem('private log'); });
    t.after(async () => { await p.close(); assert.deepEqual(store.errors, []); });
    await p.route('**/*', async route => {
        const req = route.request(), u = new URL(req.url()), file = u.pathname;
        const reply = (json, status = 200) => route.fulfill({json, status});
        if (u.origin !== origin) { problem('external request'); return route.abort(); }
        if (req.resourceType() === 'document' && (file === '/' || file === reset)) return route.fulfill({contentType:'text/html; charset=utf-8',body:index});
        if (file.startsWith('/static/')) return route.fulfill({path:path.join(root, file.slice(8))});
        if (req.resourceType() === 'image') return route.fulfill({contentType:'image/svg+xml', body:'<svg xmlns="http://www.w3.org/2000/svg"/>'});
        if (file === '/api/workspace' && req.method() === 'GET') {
            if (store.unauthorized) return reply({success:false},401);
            if (decodeURIComponent(req.headers()['x-workspace-account']) !== store.user?.id) problem('wrong workspace scope');
            return reply({success:true,workspace:[]});
        }
        if (file.startsWith('/api/workspace')) { store.writes++; return reply({success:false},403); }
        if (file === '/api/deck/validate') {
            const body = req.postDataJSON(), faces = {};
            if (body.include_faces) for (const {printingId} of body.content) faces[printingId] = {printingId,name:'虛構卡',card_type:'Basic Energy',image_url:'/fixture.svg'};
            return reply({success:true,validation:{structure_ok:true},faces});
        }
        if (file === '/api/regulation-settings') return reply({standard_marks:['J']});
        if (file.startsWith('/api/auth/')) {
            const kind = file.slice(10);
            if (u.search || req.headers().referer || req.method() !== (kind === 'user' ? 'GET' : 'POST')) problem('unsafe auth transport');
            store.calls[kind] = (store.calls[kind] || 0) + 1;
            const fields = req.postDataJSON();
            // Assert only the shape/booleans, never include body values in a failure report.
            const expected = { login:['password','username'], register:['email','password','username'],
                'forgot-password':['email'], 'reset-password':['password','token'] }[kind];
            if (expected && Object.keys(fields).sort().join() !== expected.join()) problem('unexpected auth fields');
            if (fields?.password && fields.password !== fixture) problem('wrong password field');
            if (fields?.email && fields.email !== address) problem('wrong email field');
            if (kind === 'reset-password' && fields.token !== fixture) problem('wrong reset field');
            if (store.overrides[kind]) return store.overrides[kind](reply, route);
            if (kind === 'user') {
                if (initialError && store.calls.user === 1) return route.fulfill({status:502,contentType:'text/html',body:'unavailable'});
                return reply(store.user ? {is_authenticated:true,user:{...store.user, email:address}} : {is_authenticated:false});
            }
            if (kind === 'logout') { store.user = null; return reply({success:true}); }
            if (kind === 'login') {
                if (fields.username !== address) problem('unexpected login identifier');
                store.user = account(store.loginAs || 'A');
                return reply({success:true,user:store.user});
            }
            if (expected) return reply({success:true, message:fixture, verify_link:fixture});
        }
        problem('unexpected local request'); return route.abort();
    });
    await p.goto(origin + url);
    await p.waitForFunction(() => {
        window.v = document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return v?.authGeneration && !v.workspaceLoading;
    });
    return { p, store };
}

async function privacy(p) {
    assert.equal(await p.evaluate(s => [JSON.stringify(localStorage), JSON.stringify(sessionStorage), location.href,
        JSON.stringify(history.state), document.body.innerText, JSON.stringify(v.user), v.forgotVerifyLink].some(value => value.includes(s)), fixture), false);
}

// Deliberately deliver a response even after abort. This tests the ownership
// guard separately from Chrome's transport cancellation, without storing a body.
async function stall(p, target) {
    await p.evaluate(target => {
        const previous = window.fetch;
        window.stalled = [];
        window.fetch = (url, opts) => {
            if (url !== '/api/auth/' + target) return previous(url, opts);
            return new Promise(resolve => stalled.push({ signal:opts.signal,
                release:() => resolve(Response.json({success:true,user:{id:'old',username:'過時'}})) }));
        };
    }, target);
}
const release = (p, n = 0) => p.evaluate(async n => {
    const job = stalled[n]; job.release(); await new Promise(resolve => setTimeout(resolve, 0)); return job.signal.aborted;
}, n);

test('1440：原生表單、靜默自動填寫、鍵盤、訪客副本及切換帳戶隔離', async t => {
    const {p, store} = await editor(t);
    await p.evaluate(() => v.addToDeck({printingId:'guest', name:'訪客測試'}));
    await openLogin(p);
    assert.equal(await active(p), 'auth-0');
    assert.deepEqual(await dialog(p).locator('input').evaluateAll(inputs => inputs.map(el => [el.name, el.autocomplete])),
        [['username','username'],['password','current-password']]);
    await capture(p,'auth-1440-login');
    await submit(p).click();
    assert.equal(await active(p),'auth-0');
    assert.equal(await p.locator('#auth-0').getAttribute('aria-invalid'),'true');
    await p.keyboard.press('Enter');
    assert.equal(await active(p),'auth-2');
    await p.keyboard.press('Enter');
    assert.equal(await active(p),'auth-0');
    await p.keyboard.press('Escape');
    assert.ok(await p.locator('.account-btn').evaluate(b => b === document.activeElement));
    await openLogin(p);
    await p.evaluate(([a,b]) => { document.getElementById('auth-0').value = a; document.getElementById('auth-2').value = b; },[address,fixture]);
    await p.locator('#auth-2').press('Enter');
    await p.waitForFunction(() => v.user?.id === 'A' && !v.workspaceLoading && v.guestDrafts.length === 1);
    await privacy(p);
    await p.evaluate(() => v.addToDeck({printingId:'private',name:'帳戶測試'}));
    await openLogout(p);
    await button(p,'取消').click();
    assert.equal(store.calls.logout, undefined);
    await openLogout(p);
    await capture(p,'auth-1440-switch');
    await button(p,'登出並切換帳戶').click();
    await waitStep(p,'login');
    assert.ok(await p.evaluate(() => !v.user && v.deck[0]?.printingId === 'guest'));
    store.loginAs = 'B';
    await loginFields(p); await submit(p).click();
    await p.waitForFunction(() => v.user?.id === 'B' && !v.workspaceLoading);
    assert.deepEqual(await p.evaluate(() => [v.deck.length, v.localDrafts.length,v.guestDrafts.length]), [0,0,1]);
    await openLogout(p); await button(p,'登出並切換帳戶').click(); await waitStep(p,'login');
    store.loginAs = 'A';
    await loginFields(p); await submit(p).click();
    await p.waitForFunction(() => v.user?.id === 'A' && v.deck[0]?.printingId === 'private');
    assert.equal(store.writes,0);
});

test('登入失敗、未驗證、限流、無權限、損壞回應；配額通知不覆蓋正在填寫的表單', async t => {
    const {p, store} = await editor(t);
    await p.evaluate(() => dispatchEvent(new Event('ptcg:need-login')));
    await waitStep(p, 'login');
    assert.match(await dialog(p).innerText(),/訪客查詢/);
    await loginFields(p);
    await p.evaluate(() => dispatchEvent(new Event('ptcg:need-login')));
    for (const [status,error,expected] of [[401,fixture,'不正確'], [401,'帳號尚未驗證'+fixture,'未驗證'], [429,fixture,'次數太多'], [403,fixture,'沒有權限'], [200,fixture,'未能確認']]) {
        store.overrides.login = reply => reply({ success:true, error, user:{id:'bad'} }, status);
        await p.fill('#auth-2',fixture);
        await submit(p).click();
        await dialog(p).getByRole('alert').filter({hasText:expected}).waitFor();
        assert.equal(await p.evaluate(() => v.user), null);
        await privacy(p);
    }
    assert.equal(store.calls.login,5);
    await p.keyboard.press('Escape');
    assert.equal(await dialog(p).count(),0);
});

test('360 觸控：註冊 → 驗證提示／寄信失敗；鍵盤壓縮與焦點、Tab 循環、敏感欄位清空', async t => {
    const {p,store} = await editor(t,{width:360});
    await p.locator('.account-btn').tap();
    await button(p,'註冊帳戶').tap();
    assert.equal(await active(p),'studio-auth-title');
    await capture(p,'auth-360-register');
    assert.deepEqual(await dialog(p).locator('input').evaluateAll(list => list.map(i => i.autocomplete)),['username','email','new-password']);
    await p.locator('#auth-2').tap();
    await p.evaluate(() => {
        Object.defineProperties(visualViewport, {height:{value:300, configurable:true}, offsetTop:{value:24, configurable:true}});
        visualViewport.dispatchEvent(new Event('resize'));
    });
    await p.waitForFunction(() => document.querySelector('.auth-layer').getBoundingClientRect().height === 300);
    const rect = await p.locator('#auth-2').boundingBox();
    assert.ok(rect.y >= 24 && rect.y + rect.height <= 324);
    assert.ok(await dialog(p).evaluate(el => el.scrollWidth <= el.clientWidth && [...el.querySelectorAll('input,button')].every(c => c.getBoundingClientRect().height >= 44)));
    await p.evaluate(() => {delete visualViewport.height; delete visualViewport.offsetTop; visualViewport.dispatchEvent(new Event('resize'));});
    await button(p,'返回登入').focus(); await p.keyboard.press('Tab');
    assert.ok(await dialog(p).locator('[data-dismiss]').evaluate(b => b === document.activeElement));
    for (const delivered of [true, false]) {
        if (!delivered) {
            store.overrides.register = reply => reply({success:true,message:'驗證信發送失敗'+fixture});
            await button(p,'註冊帳戶').tap();
        }
        await p.fill('#auth-0','合成測試'); await p.fill('#auth-1',address); await p.fill('#auth-2',fixture);
        await submit(p).tap(); await waitStep(p,'verify');
        assert.equal(await dialog(p).locator('input').count(),0);
        assert.match(await dialog(p).innerText(),delivered ? /一小時/ : /未能寄出/);
        if (delivered) await capture(p,'auth-360-verify');
        await privacy(p);
        await button(p,'前往登入').tap();
        assert.equal(await dialog(p).locator('input').evaluateAll(list => list.some(i => !!i.value)),false);
    }
    assert.equal(store.calls.login,undefined);
});

test('390 觸控：忘記密碼回應不透露帳戶是否存在；未寄出有重試，沒有驗證連結', async t => {
    const {p,store} = await editor(t,{width:390});
    await openLogin(p); await button(p,'忘記密碼？').tap();
    await submit(p).tap(); assert.equal(await active(p),'auth-3');
    const messages = [];
    for (const message of ['如果此 Email 已註冊','重設密碼郵件已發送','郵件未發送']) {
        store.overrides['forgot-password'] = reply => reply({success:true,message:message+fixture,verify_link:fixture});
        await p.fill('#auth-3',address); await p.locator('#auth-3').press('Enter');
        if (message === '郵件未發送') {
            await dialog(p).getByRole('alert').filter({hasText:'暫時無法使用'}).waitFor();
        } else {
            await waitStep(p,'sent'); messages.push(await dialog(p).innerText());
            await button(p,'重新輸入電郵').tap();
        }
        await privacy(p);
    }
    assert.equal(messages[0],messages[1]);
    await button(p,'返回登入').tap();
    assert.equal(await dialog(p).locator('input').evaluateAll(list => list.some(i => !!i.value)),false);
});

for (const expired of [false,true]) test(`電郵重設：${expired ? '過期後可重新索取' : '成功後即時回登入'}，不殘留路徑或憑證`, async t => {
    const {p,store} = await editor(t,{url:reset+'?ignored#fragment',width:390});
    await waitStep(p,'reset');
    assert.equal(p.url() === origin + '/',true);
    assert.equal(await dialog(p).locator('[autocomplete=new-password]').count(),2);
    if (!expired) await capture(p,'auth-390-reset');
    await p.fill('#auth-4','短'); await submit(p).tap(); assert.equal(await active(p),'auth-4');
    await p.fill('#auth-4',fixture); await submit(p).tap(); assert.equal(await active(p),'auth-5');
    assert.equal(store.calls['reset-password'],undefined);
    if (expired) store.overrides['reset-password'] = reply => reply({success:false,error:'重設連結無效或已過期'},400);
    await p.fill('#auth-5',fixture); await p.locator('#auth-5').press('Enter');
    await waitStep(p,expired ? 'expired':'login');
    if (expired) {
        await capture(p,'auth-390-expired');
        await button(p,'重新索取連結').tap(); await waitStep(p,'email');
    } else assert.match(await dialog(p).innerText(), /已重設/);
    assert.ok(await p.evaluate(() => !v.forgotToken && !v.forgotPassword && !v.forgotPassword2));
    await privacy(p);
});

test('啟動核對失敗、離線復原、工作區 401 後重新登入同一帳戶，不重播草稿', async t => {
    const {p,store} = await editor(t,{initialError:true});
    assert.ok(await p.evaluate(() => !v.isAuthenticated && !!v.authError));
    await p.evaluate(() => v.addToDeck({printingId:'guest',name:'訪客'}));
    const guest = await p.evaluate(() => v.getSessionId());
    await p.context().setOffline(true);
    await openLogin(p);
    await dialog(p).getByText(/目前離線/).waitFor();
    assert.ok(await submit(p).isDisabled());
    await p.context().setOffline(false);
    await button(p,'重新核對登入狀態').click();
    await p.waitForFunction(() => !v.authError && !v.authBusy);
    assert.equal(await p.evaluate(() => v.getSessionId()),guest);
    await loginFields(p); await submit(p).click();
    await p.waitForFunction(() => v.user?.id === 'A' && !v.workspaceLoading);
    store.unauthorized = true;
    await p.evaluate(async () => {v.addToDeck({printingId:'private',name:'草稿'}); await v.loadWorkspace();});
    await p.waitForFunction(() => v.sessionExpired);
    await p.getByRole('button',{name:'重新登入', exact:true}).click();
    assert.match(await dialog(p).innerText(), /原來的帳戶/);
    const old = await p.evaluate(() => v.getSessionId());
    store.unauthorized = false;
    await loginFields(p); await submit(p).click();
    await p.waitForFunction(() => !v.sessionExpired && !v.workspaceLoading && v.deck[0]?.printingId === 'private');
    assert.notEqual(await p.evaluate(() => v.getSessionId()),old);
    assert.equal(store.writes,0);
});

test('本機儲存寫滿阻止切換；登出遇到 403 保留草稿，401 則退回訪客', async t => {
    const {p,store} = await editor(t,{user:account('A','長名稱'.repeat(90)),width:360});
    await p.evaluate(() => {
        v.addToDeck({printingId:'private',name:'本機'});
        window.write = Storage.prototype.setItem;
        Storage.prototype.setItem = function(k,x) {
            if (k.startsWith('ptcg.editor.')) throw new DOMException('QuotaExceededError');
            return write.call(this,k,x);
        };
    });
    await openLogout(p);
    assert.ok(await dialog(p).evaluate(el => el.querySelector('.auth-body').scrollWidth <= el.clientWidth));
    await button(p,'登出並切換帳戶').click();
    await dialog(p).getByRole('alert').filter({hasText:'匯出'}).waitFor();
    assert.equal(store.calls.logout, undefined);
    await p.evaluate(() => {Storage.prototype.setItem = write;});
    store.overrides.logout = reply => reply({success:false},403);
    await button(p,'登出').click();
    await dialog(p).getByRole('alert').filter({hasText:'沒有權限'}).waitFor();
    assert.ok(await p.evaluate(() => v.user.id === 'A' && v.deck[0].printingId === 'private'));
    store.overrides.logout = reply => reply({success:false},401);
    await button(p,'登出').click();
    await p.waitForFunction(() => !v.user && !v.authView);
    assert.equal(await p.evaluate(() => v.deck.length),0);
    await privacy(p);
});

test('正在登入時另一分頁切戶，取消舊要求並立即核對；遲到的回應不可重設工作區', async t => {
    const {p,store} = await editor(t);
    await stall(p,'login');
    await openLogin(p); await loginFields(p); await submit(p).click();
    await p.waitForFunction(() => v.isLoading && stalled.length === 1);
    assert.ok(await submit(p).isDisabled());
    await p.evaluate(() => document.querySelector('#studio-auth-form').requestSubmit());
    assert.equal(await p.evaluate(() => stalled.length),1);
    store.user = account('B');
    await p.evaluate(() => dispatchEvent(new StorageEvent('storage',{key:'ptcg.identity.changed'})));
    await p.waitForFunction(() => v.user?.id === 'B' && !v.authView && !v.workspaceLoading);
    const session = await p.evaluate(() => v.getSessionId());
    assert.ok(await release(p));
    assert.equal(await p.evaluate(() => v.getSessionId()),session);
    assert.equal(await p.evaluate(() => v.user.id),'B');
    assert.equal(store.calls.user,2);
    await privacy(p);
});

test('慢回應、取消、逾時及重試：上一個要求不能解鎖下一個要求或跳到舊畫面', async t => {
    const {p} = await editor(t);
    await stall(p,'forgot-password');
    await p.evaluate(() => {
        const timer = window.setTimeout;
        window.delays = {};
        window.setTimeout = (f,ms,...args) => {
            if (ms === 3500 || ms === 30000) delays[ms] = f;
            return timer(f,ms,...args);
        };
    });
    for (let n=0; n<2; n++) {
        await openLogin(p); await button(p,'忘記密碼？').click();
        await p.fill('#auth-3',address); await submit(p).click();
        await p.waitForFunction(n => v.forgotLoading && stalled.length === n+1,n);
        await p.evaluate(() => delays[3500]());
        await dialog(p).getByText(/仍在等候/).waitFor();
        if (!n) await p.keyboard.press('Escape');
    }
    assert.ok(await release(p));
    assert.ok(await p.evaluate(() => v.forgotLoading && v.authView === 'email'));
    await p.evaluate(() => delays[30000]());
    await dialog(p).getByRole('alert').filter({hasText:'逾時'}).waitFor();
    assert.ok(await release(p,1));
    assert.ok(await submit(p).isEnabled());
    await submit(p).click(); await p.waitForFunction(() => stalled.length === 3);
    await p.context().setOffline(true);
    await p.waitForFunction(() => !v.forgotLoading && v.authOffline);
    assert.ok(await release(p,2));
    await p.context().setOffline(false);
    await button(p,'返回登入').click(); await waitStep(p,'login');
    await privacy(p);
});

for (const mode of ['register', 'reset-password']) test(`${mode} 送出後關閉或離頁，不可被遲來的成功結果覆蓋`, async t => {
    const {p} = await editor(t,{url:mode === 'register' ? '/' : reset});
    await stall(p,mode);
    if (mode === 'register') {
        await openLogin(p); await button(p,'註冊帳戶').click();
        await p.fill('#auth-0','虛構用戶'); await p.fill('#auth-1',address); await p.fill('#auth-2',fixture);
    } else { await p.fill('#auth-4',fixture); await p.fill('#auth-5',fixture); }
    await submit(p).click(); await p.waitForFunction(() => stalled.length === 1);
    if (mode === 'register') await button(p,'停止等候並關閉').first().click();
    else await p.evaluate(() => dispatchEvent(new PageTransitionEvent('pagehide')));
    assert.ok(await p.evaluate(() => !v.authView && !v.forgotToken));
    await openLogin(p); await button(p,'忘記密碼？').click();
    assert.ok(await release(p));
    await waitStep(p,'email');
    await privacy(p);
});

test('核對帳戶連續被另一分頁更新，舊 /user 回應無效；280 / 520 及舊黃皮膚不溢出', async t => {
    const {p} = await editor(t,{width:280});
    await p.evaluate(() => {document.documentElement.dataset.palette = 'amber';});
    await openLogin(p);
    for (const width of [280,520]) {
        await p.setViewportSize({width,height:580});
        await p.waitForFunction(w => Math.round(visualViewport.width) === w,width);
        assert.ok(await dialog(p).evaluate(el => {
            const box = el.getBoundingClientRect();
            const body = el.querySelector('.auth-body');
            return box.left >= 0 && box.right <= innerWidth && body.scrollWidth <= body.clientWidth;
        }));
    }
    await stall(p,'user');
    await p.evaluate(() => {
        const event = () => dispatchEvent(new StorageEvent('storage',{key:'ptcg.identity.changed'}));
        event(); event();
    });
    await p.waitForFunction(() => stalled.length === 2 && !v.authView);
    assert.ok(await release(p));
    assert.ok(await p.evaluate(() => v.authBusy === 'user' && v.user === null));
    await p.evaluate(() => { stalled[1].release(); }); // A login-shaped payload is not a /user response.
    await p.waitForFunction(() => !v.authBusy && !!v.authError);
    assert.equal(await p.evaluate(() => v.user),null);
});
