'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules flock -w 600 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_labels.cjs
// Set LABELS_SHOTS to an existing output directory to save screenshots of the synthetic data.
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');
const html = name => fs.readFileSync('frontend/html/' + name, 'utf8');
const index = html('index.html').replace(/{% include '([^']+)' %}/g, (_,name) => html(name));
const origin = 'https://labels.test';
const fake = 'SYNTHETIC_ONLY_88';
const examples = [
    ['航海日誌', 'draw', '先將手牌放回牌庫並重洗，然後從牌庫抽出5張卡。', '抽出5 張卡', {count:5, reshuffle:true}],
    ['星海信使', 'search', '從自己的牌庫選擇1張基本能量卡，展示給對手看後加入手牌。並且重洗牌庫。', '選擇1張基本能量卡', {count:1, from:'deck'}],
    ['雲帆鳥', 'switch', '將自己的戰鬥寶可夢與備戰寶可夢互換。', '與備戰寶可夢互換', {target:'active'}],
    ['晨光泉水', 'heal', '將自己場上1隻寶可夢的HP回復「30」。', 'HP回復「30」', {amount:30}],
    ['夜航燈塔', 'ramp', '從自己的棄牌區選擇1張基本能量，附於備戰寶可夢身上。', '附於備戰寶可夢身上', {from:'trash', to:'bench'}]
];
function sample(i) {
    const [tw_name,role,card_text,evidence_span,params] = examples[i % examples.length];
    return {id:i+1, card_id:'DEMO'+i,tw_name,role,card_text,evidence_span,params, set_code:'SEA', set_number:`0${10+i}/100`,
        confidence:i===2 ? 0.53 : 0.86,validation_errors:i===2?['low_confidence:0.53']:[], status:i<21?'pending':i===21?'approved':'rejected'};
}
let browser, desktop;
before(async () => {
    browser = await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome',
        headless:true,args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking']});
});
after(() => browser?.close());

async function open(t, mobile = false) {
    const fresh = mobile || !desktop;
    const p = !fresh ? desktop : await browser.newPage({isMobile:mobile,hasTouch:mobile,serviceWorkers:'block',
        viewport:mobile?{width:360,height:780}:{width:1440,height:900}});
    if (!mobile) desktop = p;
    p.setDefaultTimeout(12000);
    const failures = [], calls = [], rows = Array.from({length:23}, (_,i)=>sample(i));
    const settings = {AI_BASE_URL:'https://example.invalid/v1',AI_MODEL:'demo-chat', AI_API_KEY:fake,
        AI_EMBEDDING_API_KEY:fake,AI_CHAT_MODEL:'demo-dialogue',AI_EMBEDDING_MODEL:'demo-vectors',
        AI_TIMEOUT:'45',AI_REASONING_EFFORT:'high',AI_EMBEDDING_DIMENSIONS:'1536',AI_THINKING_ENABLED:'false'};
    const state = {job:{running:false,status:'idle'}, forbidden:false,failList:false, partial:false};
    const writes = () => calls.filter(c=>c.method!=='GET');
    p.on('pageerror',e=>failures.push(e.message));
    p.on('console',msg=>{if (msg.text().includes(fake)) failures.push('synthetic marker in log');});
    t.after(async () => {
        if (mobile) await p.close();
        else {
            await p.evaluate(()=>{if(window.vm)vm.showDeckAdmin=false;});
            await p.unrouteAll({behavior:'wait'});
            p.removeAllListeners('pageerror'); p.removeAllListeners('console');
        }
        assert.deepEqual(failures,[]);
    });
    await p.route('**/*', route => {
        const req = route.request(), url = new URL(req.url()), file = url.pathname;
        const reply = (json,status=200) => route.fulfill({json:{success:status<300,...json},status});
        if (url.origin===origin) {
            if (file==='/') return route.fulfill({body:index,contentType:'text/html; charset=utf-8'});
            if (file.startsWith('/static/')) return route.fulfill({path:'frontend/'+file.slice(8)});
            if (file==='/favicon.ico') return route.fulfill({status:204});
            if (file==='/api/auth/user') return reply({is_authenticated:true,user:{id:'fictional',is_admin:true,username:'Demo'}});
            if (file==='/api/workspace') return reply({workspace:[]});
            if (file.startsWith('/api/admin/')) {
                const method = req.method(), body = req.postDataJSON(), query = Object.fromEntries(url.searchParams);
                const endpoint = file.slice(11);
                calls.push({endpoint,method,query,body});
                if (state.forbidden) return reply({error:fake},403);
                if (endpoint==='ai-settings') {
                    if(method==='GET') return reply({settings});
                    if(method==='PUT') {
                        const updated = Object.keys(body).filter(k=>!state.partial || k==='AI_MODEL');
                        for(const k of updated) settings[k] = body[k];
                        return reply({updated});
                    }
                }
                if (endpoint==='card-roles/status') return reply({status:state.job,queue:Object.fromEntries(['pending','approved','rejected'].map(s=>[s,rows.filter(t=>t.status===s).length]))});
                if (endpoint==='card-roles/list') {
                    if (state.failList) return reply({error:fake},503);
                    const results = rows.filter(t=>(!query.status || query.status===t.status) && (!query.role || query.role===t.role));
                    const page = Number(query.page), size=Number(query.page_size);
                    return reply({page,total:results.length,tags:results.slice((page-1)*size,page*size)});
                }
                if (endpoint==='card-roles/review' && method==='POST') {
                    const changed = rows.filter(t=>body.ids.includes(t.id) && t.status==='pending');
                    for (const t of changed) t.status = body.action==='approve' ? 'approved' : 'rejected';
                    return reply({updated:changed.length});
                }
                if (endpoint==='card-roles/label' && method==='POST') {
                    state.job={running:true,status:'running',progress:50,processed:6,total:12,labeled:5,auto_approved:4,pending_added:1,
                        no_roles:1,all_rejected:0,rejected_roles:0,failed:0,started_at:'2026-12-31 15:10:24',message:fake,logs:['[15:10:24] [retry] '+fake]};
                    return reply({status:state.job},202);
                }
                if (endpoint==='card-roles/clear' && method==='POST') {
                    const initial=rows.length;
                    for (let i=rows.length-1;i>=0;i--) if(rows[i].status===body.status) rows.splice(i,1);
                    return reply({deleted:initial-rows.length,affected_cards:2,requeued:1,preserved_approved:true});
                }
            }
        }
        failures.push(req.method()+' '+file);
        return route.abort();
    });
    if (fresh) await p.goto(origin,{timeout:45000,waitUntil:'domcontentloaded'});
    await p.waitForFunction(()=>{
        window.vm = document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return window.vm?.user?.is_admin && vm.authGeneration;
    });
    await p.evaluate(()=>vm.openCardRolesTab());
    const panel=p.locator('.studio-labels');
    const button=name=>panel.getByRole('button',{name,exact:typeof name==='string'});
    await panel.locator('article').first().waitFor();
    return {p,panel,button,rows,calls,writes,state};
}
async function shot(p,name) {
    if (process.env.LABELS_SHOTS) {
        await p.evaluate(()=>document.fonts.ready);
        await p.screenshot({animations:'disabled',path:path.join(process.env.LABELS_SHOTS,name+'.png')});
    }
}
async function fit(panel) {
    const clipping = await panel.evaluate(root=> [root,...root.querySelectorAll('.modal-panel,#labels-body,article,fieldset,.labels-fields,.labels-nav')]
        .filter(el=>el.scrollWidth>el.clientWidth+1).map(el=>el.className));
    assert.deepEqual(clipping,[]);
    assert.deepEqual(await panel.evaluate(root=>[...root.querySelectorAll('button,select,summary,label.labels-check,input[type=text]')]
        .filter(el=>el.getClientRects().length && (el.offsetHeight<44 || el.offsetWidth<44)).map(el=>el.className)),[]);
}

test('覆核：只讀開頁、證據、選取、翻頁回退、衝突跳過、讀取錯誤重試',async t=>{
    const {p,panel,button,rows,calls,writes,state}=await open(t);
    assert.deepEqual(calls.map(c=>c.endpoint).sort(),['card-roles/list','card-roles/status']);
    assert.equal(writes().length,0);
    assert.equal(await panel.locator('mark').first().textContent(),'抽出5張卡');
    await fit(panel); await shot(p,'review-1440');
    await panel.getByLabel('全選本頁待覆核').check();
    assert.equal(await p.evaluate(()=>vm.cardRoleSelected.size),20);
    await button('下一頁').click();
    await p.waitForFunction(()=>!vm.cardRoleListLoading && vm.cardRolePage===2);
    assert.equal(await p.evaluate(()=>vm.cardRoleSelected.size),0);
    await button('批准').click();
    await p.waitForFunction(()=>vm.cardRolePage===1 && vm.cardRoleTotal===20);
    assert.deepEqual(writes()[0].body,{action:'approve',ids:[21]});
    await button('全部').click();
    await panel.getByLabel('按效果篩選').selectOption('search');
    await p.waitForFunction(()=>vm.cardRoleTotal===5);
    await panel.getByLabel('全選本頁待覆核').check();
    await button('拒絕所選').click();
    assert.match(await panel.locator('#labels-impact').innerText(),/4 項/);
    rows[1].status='approved'; // concurrent admin
    await button('確認拒絕').click();
    await panel.getByText('已拒絕 3 項，跳過 1 項。').waitFor();
    assert.deepEqual(writes()[1].body,{ids:[2,7,12,17],action:'reject'});
    await p.waitForFunction(()=>!vm.cardRoleListLoading && !vm.labelDesk.statusLoading);
    assert.equal(await panel.getByRole('checkbox').count(),0);
    await button(/^待覆核/).click();
    await panel.getByText('沒有符合條件的標籤').waitFor();
    state.failList=true;
    await button('查看全部標籤').click();
    await button('重試').waitFor();
    state.failList=false;
    rows[0].card_text='<img src="/forbidden">';rows[0].evidence_span='找不到';
    await button('重試').click();
    await panel.getByText(/未能匹配證據/).waitFor();
    assert.equal(await panel.locator('img').count(),0);
    assert.ok(!(await panel.innerText()).includes(fake));
    await p.keyboard.press('Escape');await panel.waitFor({state:'detached'});
});

test('工作：輸入上限、Esc 退一層、啟動前核對、進度、全庫清空及重排',async t=>{
    const {p,panel,button,writes,state,rows}=await open(t);
    await button('標註工作').click();
    const input=panel.locator('#labels-limit');
    for(const v of ['','1e3','-3','0','5001','2.4']) {
        await input.fill(v);assert.equal(await button('核對並啟動').isDisabled(),true);
    }
    await input.fill('12');await button('核對並啟動').click();
    assert.match(await panel.locator('#labels-impact').innerText(),/最多 12 張[\s\S]*無法估算費用/);
    await p.keyboard.press('Escape');await button('取消').waitFor({state:'hidden'});
    assert.equal(await button('核對並啟動').evaluate(el=>document.activeElement===el),true);
    assert.equal(writes().length,0);
    await button('核對並啟動').click();await button('確認啟動標註').click();
    await panel.locator('progress').waitFor();
    assert.deepEqual(writes().map(c=>c.body),[{limit:12}]);
    assert.equal(await button('核對並啟動').isDisabled(),true);
    assert.ok(!(await panel.innerText()).includes(fake));
    await fit(panel);await shot(p,'jobs-1440');
    Object.assign(state.job,{running:false,status:'partial',failed:1});
    await button('重新整理').click();await panel.getByText('部分完成').waitFor();
    await panel.locator('summary').filter({hasText:'清理標籤隊列'}).click();
    await button(/^清空待覆核/).click();
    assert.equal(await button('確認清空待覆核標籤').isDisabled(),true);
    await panel.getByLabel(/無法復原/).check();
    rows[0].status='approved';
    await button('確認清空待覆核標籤').click();
    await panel.getByText(/範圍有變/).waitFor();
    assert.equal(writes().length,1);
    await button(/^清空待覆核/).click();
    await panel.getByLabel(/無法復原/).check();await button('確認清空待覆核標籤').click();
    await panel.getByText(/已刪除 20 項，涉及 2 張卡，重新排隊 1 張/).waitFor();
    assert.deepEqual(writes()[1].body,{status:'pending',requeue:true});
});

test('AI 設定：不觸碰憑證、只改差異、部分失敗、還原範圍、切頁及 403 清除',async t=>{
    const {p,panel,button,writes,state}=await open(t);
    await button('AI 設定').click();
    const model=panel.getByLabel('通用模型',{exact:true});
    assert.equal(await panel.getByLabel('深度思考').inputValue(),'false');
    assert.equal(await panel.locator('input[type=password]').count(),0);
    assert.ok(!JSON.stringify(await p.evaluate(()=>[vm.aiSettingsForm,vm.labelDesk])).includes(fake));
    await model.fill('fictional-one');await panel.getByLabel('逾時秒數').fill('0');
    assert.equal(await button('核對並儲存').isDisabled(),true);
    await panel.getByLabel('逾時秒數').fill('60');
    state.partial=true;
    await button('核對並儲存').click();await button('確認儲存 AI 設定').click();
    await panel.getByText(/部分設定未能核實：逾時秒數/).waitFor();
    assert.deepEqual(writes()[0].body,{AI_MODEL:'fictional-one',AI_TIMEOUT:'60'});
    state.partial=false;
    await panel.locator('summary').click();await button('清除自訂設定').click();
    await button('確認清除自訂設定').click();
    await panel.getByText(/已接收 8 項設定變更/).waitFor();
    assert.equal(Object.keys(writes()[1].body).length,8);
    assert.ok(Object.entries(writes()[1].body).every(([k,v])=>!k.includes('KEY') && !v));
    await model.fill('draft');await button('標籤覆核').click();
    assert.ok(await p.evaluate(()=>Object.values(vm.aiSettingsForm).every(v=>!v)));
    await button('AI 設定').click();await model.fill('again');
    await button('關閉').click();
    assert.ok(await p.evaluate(()=>Object.values(vm.aiSettingsForm).every(v=>!v)));
    await p.evaluate(()=>vm.openCardRolesTab());
    state.forbidden=true;
    await button('AI 設定').click();await panel.getByText(/沒有管理權限/).waitFor();
    assert.equal(await panel.locator('input').count(),0);
    assert.equal(await p.evaluate(()=>vm.cardRoleList.length),0);
});

test('觸控 280–520、長卡名、鍵盤高度、舊皮膚、換帳清理',async t=>{
    const {p,panel,button,rows}=await open(t,true);
    await fit(panel);await shot(p,'review-360');
    rows[0].tw_name='虛構'.repeat(50)+'long'.repeat(80);
    rows[0].params={condition:'condition'.repeat(100)};
    await p.evaluate(()=>vm.loadCardRoleList());
    for(const width of [280,320,520,390]) {await p.setViewportSize({width,height:824});await fit(panel);}
    await button('標註工作').tap();
    await panel.locator('summary').tap();await button(/^清空已拒絕/).tap();
    assert.ok((await button('取消').boundingBox()).width>=68);
    await fit(panel);await shot(p,'clear-390');await button('取消').tap();
    await button('AI 設定').tap();await panel.getByLabel('通用模型').waitFor();
    await fit(panel);await shot(p,'settings-390');
    await p.setViewportSize({width:360,height:360});
    await panel.getByLabel('向量維度').fill('999');
    await panel.getByLabel('向量維度').scrollIntoViewIfNeeded();
    const box = await panel.getByLabel('向量維度').boundingBox();
    assert.ok(box.y>=0 && box.y+box.height<=360);
    await p.evaluate(()=>document.documentElement.dataset.palette='amber');
    await fit(panel);
    await p.evaluate(()=>vm.authGeneration++);
    await panel.waitFor({state:'detached'});
    assert.ok(await p.evaluate(()=>Object.values(vm.aiSettingsForm).every(v=>!v)));
});
