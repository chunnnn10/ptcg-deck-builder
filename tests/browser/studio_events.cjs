'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules flock -w 600 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_events.cjs
// Optional: STUDIO_EVENTS_SHOTS=/... for screenshots from the same offline flows.
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {chromium} = require('playwright-core');
const html = file => readFileSync('frontend/html/' + file, 'utf8');
const index = html('index.html').replace(/{% include '([^']+)' %}/g, (_, file) => html(file));
const origin = 'https://local-events.test';
let browser;
before(async () => {
    browser = await chromium.launch({executablePath:process.env.CHROME || process.env.CHROME_BIN || '/usr/bin/google-chrome',
        headless:true, args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking']});
});
after(async () => browser?.close());
const button = (p, name) => p.getByRole('button', {name, exact:true});
const pane = (p, name) => p.locator(`[data-event-pane=${name}]`);
const row = (p, text) => p.locator('.studio-events button.ev-row:visible').filter({hasText:text});
const reader = p => p.locator('.ev-summary');
async function shot(p, name) {
    if (!process.env.STUDIO_EVENTS_SHOTS) return;
    await p.evaluate(() => document.fonts.ready);
    await p.screenshot({path:join(process.env.STUDIO_EVENTS_SHOTS, name+'.png'),animations:'disabled'});
}
function art(i) {
    const c = ['#3479aa','#1599b5','#7d65bf','#3083ac','#51aaa9','#be7927','#569165'][i%7];
    return `<svg xmlns="http://www.w3.org/2000/svg" width="250" height="350" viewBox="0 0 250 350">
    <rect width="250" height="350" fill="#d6e4ed" rx="15"/><rect x="6" y="7" width="238" height="336" rx="12" fill="${c}"/>
    <path d="M18 49H232V184H18Z" fill="#12335d"/><circle cx="${60+9*i}" cy="85" r="29" fill="#fce6a9"/>
    <path d="M18 156L70 127L102 153L158 85L232 159V184H18Z" fill="${c}"/><path d="M115 140L158 85L185 121L156 115Z" fill="#deeefe"/>
    <path d="M18 212H232M18 244H180M18 263H215M18 308H226M18 29H110" stroke="#e8f2ff" stroke-width="9"/></svg>`;
}
// Isolated fake API. In particular, delayed responses can arrive despite abort.
function fixtures(role) {
    const user = {id:12,username:'Twelve',role,is_admin:role==='admin'};
    const tournaments = ['香港區域錦標賽','橫濱城市聯賽','新加坡公開賽','京都城市聯賽','曼谷區域錦標賽','名古屋城市聯賽','悉尼公開賽','大阪城市聯賽'].map((title,i) => ({
        tournament_id:`t${i}`,title,source_region:i%2?'jp':'global',location:['香港','神奈川','新加坡','京都','泰國','愛知','澳洲','大阪'][i],
        format:i%2?'standard-jp':'standard',date:`2026-12-${29-i*2}`,detail_synced:i!==3,players:1520-i*145,
        deck_count:i===3?0:32,fetched_deck_count:i===3?0:32-i,decks:32-i
    }));
    const decks = ['星濤鯨 ex','霧海燈塔','星濤鯨 ex','暮光山城','火山列車','旭日之翼','星河觀測站','閃電引擎','風鈴鯉','彩虹松鼠'].map((archetype_zh,i) => ({
        player_name:['Yuki Lau','海堂 晴','Ashley Lee','Kai','Ming','Wing','Rei','Alex','Sun','Lok'][i],placement:i+1,
        deck_id:i===2?'d0':`d${i}`,entry_id:`e${i}`,archetype_zh,archetype:i===0?'Starlight Whale ex':'',fetched_at:i===3?null:`2026-12-2${i}`
    }));
    const counts = [4,3,3,2,3,4,4,4,4,3,3,3,3,2,2,13];
    const cards = '星濤鯨 ex 浪花鯨 雲帆鳥 極光角鹿 海星兔 領航員 觀星鏡 尋寶羅盤 天文學家 燈塔守衛 信號旗 船長日誌 霧海燈塔 遠足背包 夜航圖 基本水能量'.split(' ').filter(n=>n!=='ex').map((name,i) => ({
        name:i?name:'星濤鯨 ex',card_id:`F${i}`,printingId:`F${i}`,section:i<5?'pokemon':i<15?'trainer':'energy',count:counts[i],
        set_code:i%2?'SV6':'SV8',set_number:15+i*6,image_url:`/art/${i}.svg`
    }));
    const combinations = decks.filter((_,i)=>i!==2).map((d,i) => ({combo_key:i?'c'+i:'whale+star',label_zh:i?d.archetype_zh:'星濤鯨 ex ＋ 雲帆鳥',
        official_titles:[{name:d.archetype||d.archetype_zh}],n:[64,38,25,22,15,13,10,9,4][i],events:Math.max(1,7-i),has_brief:i===0}));
    combinations.forEach(c=> {c.share=c.n/200;c.share_pct=(c.share*100).toFixed(1)+'%';});
    const brief = {combo_key:'whale+star',label_zh:'星濤鯨 ex ＋ 雲帆鳥',reset_epoch:3,revision:7,verified:true,
        analysis:{gameplan:'先用雲帆鳥找齊進化所需的卡，再讓星濤鯨出擊。',pokemon_roles:[{name:'星濤鯨 ex',role:'主攻手'}],advantages:['能量調度靈活'],weaknesses:['展開需時']}};
    const field = {reset_epoch:3, window:{from:'2026-12-01',to:'2026-12-30',days:30},tournaments:{count:8,total_players:8100,median_players:1085,items:tournaments},decks:200,unparsed_decks:4,combinations};
    const answer = (data={},status=200) => Response.json({success:status===200,...data},{status});
    const original = fetch;
    const base = '/api/limitless-meta/briefs/whale%2Bstar';
    window.fx = {tournaments,decks,cards,brief,field,base,calls:[],fail:{},hold:{},anonymous:role==='guest',unexpected:[]};
    window.fetch = async (url, options={}) => {
        const u = new URL(url,location.href), path=u.pathname, q=u.searchParams;
        if (u.origin!==location.origin || !path.startsWith('/api/')) return original(url,options);
        const method=options.method||'GET', body=JSON.parse(options.body||'null');
        fx.calls.push({path,method,body,q:q.toString()});
        const gate=fx.hold[path];
        if (gate && !gate.done) {
            gate.signal=options.signal;
            await new Promise(resolve=>{gate.done=resolve;});
            if (gate.answer) return answer(gate.answer);
        }
        if (fx.fail[path]) return answer({error:'未能連線'},fx.fail[path]);
        if (path==='/api/auth/user') return answer({is_authenticated:!fx.anonymous,user:fx.anonymous?null:user});
        if (path==='/api/workspace') return answer({workspace:[]});
        if (path==='/api/limitless-tournaments/list') {
            const region=q.get('region'),term=q.get('q'),page=Number(q.get('page'));
            return answer({tournaments:page>1?[tournaments[3]]:tournaments.filter(t=>(!region||region===t.source_region)&&t.title.includes(term)),page,pages:2});
        }
        if (path.startsWith('/api/limitless-tournaments/')) {
            const tournament_id=path.split('/')[3];
            return answer({tournament:tournaments.find(t=>t.tournament_id===tournament_id),decks:tournament_id==='t3'||q.get('q')?[]:decks.map(d=>({...d,tournament_id}))});
        }
        if (path==='/api/limitless-meta/field') return answer(field);
        if (path==='/api/limitless-meta/briefs') return answer({briefs:[brief]});
        if (path===base) return answer({brief});
        if (path.startsWith('/api/limitless-meta/briefs/')) return answer({error:'brief not found'},404);
        const admin=base.replace('api/','api/admin/');
        if (path===admin && method==='PUT') {
            Object.assign(brief,{analysis:{...brief.analysis,...body.analysis},verified:true,revision:brief.revision+1,pending_proposal:null});
            return answer({brief});
        }
        if (path===admin+'/revise') {
            brief.pending_proposal={gameplan:'未經審核的新打法'};
            return answer({brief,proposal_only:true,reply:'請核對'});
        }
        if (path===admin+'/annotate' && fx.gold) {
            Object.assign(brief,{analysis_source:'gold',analysis:{gameplan:'範本打法'},verified:true,revision:brief.revision+1});
            return answer({running:false,last_key:brief.combo_key,last_ok:true});
        }
        if (path===admin+'/annotate') return answer({running:true,current:'unrelated',queued:[brief.combo_key]});
        if (path==='/api/admin/limitless-meta/annotate/status') {
            brief.pending_proposal={gameplan:'按目錄整理的打法'};
            return answer({status:{running:false,last_key:'unrelated',last_reply:'另一份提案'}});
        }
        if (path.startsWith('/api/limitless-decks/')) {
            const deck_id=path.split('/')[3],mode=q.get('mode'),language=q.get('language');
            if (path.endsWith('/combo')) return answer({deck_id,combo:deck_id==='d0'?{...combinations[0],families:[{zh:'星濤鯨',count:4}]}:null});
            if (path.endsWith('/cards')) return answer({deck_id,mode,language,cards:fx.empty?[]:cards.map((c,i)=>({...c,deck_id,mode,language,
                card_name:language==='tw'?c.name:`${language} ${mode} ${i}`,missing:i===0 && deck_id==='d5'}))});
            if (path.endsWith('/import')) return answer({deck_id,entry_id:body.entry_id,entry:fx.entry,mode:body.mode,language:'tw',deck:cards,imported_count:60});
            const normal={normal:true}, versions={...normal,bling:true},qty={card_count:60,card_kinds:16};
            return answer({deck:{deck_id,player_name:'錯誤選手'},available:deck_id==='d1'?{en:normal}:deck_id==='d3'?{}:{tw:versions,jp:versions,en:normal},
                counts:{jp:{normal:qty,bling:qty},tw:{normal:qty,bling:qty},en:{normal:qty}}});
        }
        if (path==='/api/deck/validate') return answer({validation:{ok:true,structure_ok:true,total_cards:60},faces:Object.fromEntries(cards.map(({count,...c})=>[c.card_id,c]))});
        fx.unexpected.push(method+' '+path);
        return answer({},404);
    };
}
async function mount(t, width, role='user') {
    const mobile = width<600;
    const p = await browser.newPage({viewport:{width,height:mobile?800:900},isMobile:mobile,hasTouch:mobile});
    p.setDefaultTimeout(20000);
    const errors = [];
    p.on('pageerror',e=>errors.push(e.stack));
    t.after(async()=>{
        errors.push(...await p.evaluate(()=>fx.unexpected));
        await p.close();
        assert.deepEqual(errors,[]);
    });
    await p.route('**/*',route=>{
        const url=new URL(route.request().url()), path=url.pathname;
        if (url.origin===origin) {
            if (path==='/') return route.fulfill({body:index,contentType:'text/html; charset=utf-8'});
            if (path.startsWith('/static/')) return route.fulfill({path:'frontend/'+path.slice(8)});
            if (path==='/favicon.ico') return route.fulfill({status:204});
            if (/^\/art\/\d+\.svg$/.test(path)) return route.fulfill({body:art(parseInt(path.slice(5))),contentType:'image/svg+xml'});
        }
        errors.push(url.href);
        return route.abort();
    });
    await p.addInitScript(fixtures,role);
    await p.goto(origin);
    await p.waitForFunction(()=>{
        window.v=document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return v?.authGeneration && v.activeDeckTab;
    });
    if (mobile) {
        await button(p,'更多工具').tap();
        await p.locator('#hub-tools [data-command]').filter({hasText:'Limitless'}).tap();
    } else await button(p,'Limitless').click();
    if (mobile) {
        await row(p,'香港區域').waitFor();
        assert.deepEqual(await p.evaluate(()=>fx.calls.filter(c=>c.path.includes('limitless')).map(c=>c.path)),
            ['/api/limitless-tournaments/list']);
    } else await p.waitForFunction(()=>v.selectedLimitlessCombo && v.studioEvents.preview.ready);
    return p;
}
async function checkLayout(p, names) {
    assert.deepEqual(await p.locator('.studio-events [data-event-pane]:visible').evaluateAll(els=>els.map(e=>e.dataset.eventPane)),names);
    const overflow=await p.locator('.studio-events :is(.ev-sheet,.ev-pane,.ev-scroll,.ev-bar,.ev-import,.ev-options,.ev-summary):visible')
        .evaluateAll(els=>els.filter(el=>el.scrollWidth>el.clientWidth+1).map(el=>[el.className,el.scrollWidth,el.clientWidth]));
    assert.deepEqual(overflow,[]);
}

test('桌面：同牌表不同選手、語言及版本、取消和再次確認才在新分頁帶入', async t=>{
    const p=await mount(t,1440);
    await checkLayout(p,['tournaments','decks','detail']);
    await shot(p,'1440-events');
    await row(p,'Ashley').click();
    await button(p,'英文').click();
    await pane(p,'detail').getByText('en normal 0',{exact:true}).waitFor();
    await button(p,'最高稀有度').click();
    assert.equal(await button(p,'英文').isDisabled(),true);
    await button(p,'日文').click();
    await pane(p,'detail').getByText('jp bling 0',{exact:true}).waitFor();
    await button(p,'純文字').click();
    assert.equal(await pane(p,'detail').locator('img').count(),0);
    await button(p,'匯入中文牌組').click();
    await button(p,'確認匯入').waitFor();
    assert.deepEqual(await p.evaluate(()=>[v.deckTabs.length,v.importMissingNotice.total,fx.calls.find(c=>c.path.endsWith('/import')).body]),
        [1,60,{language:'tw',mode:'bling',entry_id:'e2'}]);
    await button(p,'取消匯入').click();
    assert.equal(await p.evaluate(()=>v.deckTabs.length),1);
    // Same deck and entry IDs, but a different player after a ranking refresh.
    await p.evaluate(()=>{fx.entry={tournament_id:'t0',player_name:'Yuki Lau',placement:1};});
    await button(p,'匯入中文牌組').click();
    await p.getByText('賽事排名已更新，請重新選擇選手。',{exact:true}).waitFor();
    assert.equal(await p.evaluate(()=>v.deckTabs.length),1);
    await button(p,'取消匯入').click();
    await p.evaluate(()=>{fx.entry={tournament_id:'t0',player_name:'Ashley Lee',placement:3};});
    await button(p,'匯入中文牌組').click();
    await button(p,'確認匯入').click();
    assert.deepEqual(await p.evaluate(()=>[v.deck.length,v.deckTabs.length,v.activeDeckTab.meta.sourceRef.player,v.activeDeckTab.meta.sourceRef.preview_language,v.showLimitlessDeckLibrary]),[60,2,'Ashley Lee','jp',false]);
});

test('390 觸控：單欄、慢排名不跳頁、返回焦點、只供預覽及訪客登入', async t=>{
    const p=await mount(t,390,'guest');
    await checkLayout(p,['tournaments']);
    await shot(p,'390-tournaments');
    await p.evaluate(()=>fx.hold['/api/limitless-tournaments/t1/decks']={});
    await row(p,'橫濱').tap();
    await checkLayout(p,['decks']);
    await button(p,'返回賽事').tap();
    await p.evaluate(()=>fx.hold['/api/limitless-tournaments/t1/decks'].done());
    await p.waitForFunction(()=>v.limitlessDecks.length && v.selectedLimitlessTournament?.tournament_id==='t1');
    assert.equal(await p.evaluate(()=>fx.calls.some(c=>c.path.startsWith('/api/limitless-decks/'))),false);
    await checkLayout(p,['tournaments']);
    assert.match(await p.evaluate(()=>document.activeElement.innerText),/橫濱/);
    await row(p,'橫濱').tap();
    await shot(p,'390-rankings');
    await row(p,'海堂').tap();
    await checkLayout(p,['detail']);
    assert.equal(await button(p,'沒有日文來源，無法匯入').isDisabled(),true);
    assert.equal(await button(p,'中文').isDisabled(),true);
    await shot(p,'390-preview-only');
    await button(p,'返回排名').tap();
    assert.match(await p.evaluate(()=>document.activeElement.innerText),/海堂/);
    await row(p,'Yuki').tap();
    await button(p,'登入後匯入').tap();
    await p.locator('[data-layer="帳戶"]').waitFor();
    assert.equal(await p.evaluate(()=>fx.calls.some(c=>c.method!=='GET')),false);
});

test('手機：組合分析失敗可單獨重試、404 不當斷線、切換後不接受遲到結果',async t=>{
    const p=await mount(t,390);
    await row(p,'香港區域').tap();
    const path='/api/limitless-decks/d0/combo';
    await p.evaluate(path=>{fx.fail[path]=503;},path);
    await row(p,'Yuki').tap();
    await button(p,'重試組合分析').waitFor();
    assert.equal(await button(p,'匯入中文牌組').isEnabled(),true);
    const before=await p.evaluate(()=>fx.calls.length);
    await p.evaluate(()=>{fx.fail={};});
    await button(p,'重試組合分析').tap();
    await button(p,'組合摘要').waitFor();
    assert.deepEqual(await p.evaluate(i=>fx.calls.slice(i).map(r=>r.path),before),[path]);
    await button(p,'返回排名').tap();
    await p.evaluate(path=>{fx.hold[path]={};fx.fail['/api/limitless-decks/d1/combo']=404;},path);
    await row(p,'Ashley').tap();
    await p.waitForFunction(path=>!!fx.hold[path].done,path);
    await button(p,'返回排名').tap();
    await row(p,'海堂').tap();
    await pane(p,'detail').getByText('暫未取得組合分析').waitFor();
    await p.evaluate(path=>fx.hold[path].done(),path);
    assert.deepEqual(await p.evaluate(()=>[v.selectedLimitlessCombo,v.limitlessComboError,v.selectedLimitlessEntry.entry_id]),[null,'','e1']);
});

test('360：搜尋與地區、只命中賽事時取得全部排名、空白/待同步、長字和鍵盤',async t=>{
    const p=await mount(t,360);
    await p.getByLabel('地區',{exact:true}).selectOption('jp');
    await row(p,'橫濱').waitFor();
    assert.equal(await row(p,'香港').count(),0);
    const search=p.getByLabel('搜尋 Limitless');
    await search.fill('香港'); await search.press('Enter');
    await button(p,'清除篩選').click();
    await button(p,'下一頁').click();
    await row(p,'京都').tap();
    await pane(p,'decks').getByText(/尚未同步/).waitFor();
    await button(p,'返回賽事').tap();
    await button(p,'上一頁').tap();
    await search.fill('香港'); await search.press('Enter');
    await row(p,'香港區域').tap();
    await button(p,'全部排名').click();
    await row(p,'Yuki').tap();
    await checkLayout(p,['detail']);
    await shot(p,'360-deck');
    await p.evaluate(()=>{
        v.selectedLimitlessDeck.deck.player_name='ABC'.repeat(80);
        v.selectedLimitlessDeck.deck.archetype='超長標題'.repeat(30);
        v.getLimitlessCards()[0].card_name='LongName'.repeat(35);
    });
    await checkLayout(p,['detail']);
    await button(p,'返回排名').tap(); await button(p,'返回賽事').tap();
    assert.equal(await search.inputValue(),'香港');
    await p.setViewportSize({width:360,height:340}); await search.focus();
    await checkLayout(p,['tournaments']);
    await search.fill('沒有比賽'); await search.press('Enter');
    await button(p,'清除篩選').waitFor();
});

test('針對錯誤的層級重試；空卡、未配對、亂序、分頁與狀態隔離',async t=>{
    const p=await mount(t,1440);
    await p.evaluate(()=>{fx.fail['/api/limitless-tournaments/t1/decks']=500;});
    await row(p,'橫濱').click();
    await button(p,'重試排名').waitFor();
    await p.evaluate(()=>{fx.fail={};fx.fail['/api/limitless-decks/d0']=500;});
    await button(p,'重試排名').click();
    await button(p,'重試牌表').waitFor();
    await p.evaluate(()=>{fx.fail={'/api/limitless-decks/d0/cards':500};});
    await button(p,'重試牌表').click();
    await button(p,'重試卡牌').waitFor();
    assert.equal(await button(p,'匯入中文牌組').isDisabled(),true);
    await shot(p,'1440-retry');
    await p.evaluate(()=>{fx.fail={};fx.empty=true;});
    await button(p,'重試卡牌').click();
    await button(p,'重新載入牌表').waitFor();
    assert.equal(await button(p,'日文來源不完整').isDisabled(),true);
    await p.evaluate(()=>{fx.empty=false;fx.hold['/api/limitless-decks/d0/cards']={};});
    await button(p,'重新載入牌表').click();
    await p.waitForFunction(()=>fx.hold['/api/limitless-decks/d0/cards'].done);
    await row(p,'Wing').click();
    await pane(p,'detail').getByText(/4 張未配對/).waitFor();
    assert.equal(await p.evaluate(()=>{const gate=fx.hold['/api/limitless-decks/d0/cards']; gate.done();return gate.signal.aborted;}),true);
    await pane(p,'decks').getByLabel('排序',{exact:true}).selectOption('player');
    assert.equal(await p.evaluate(()=>v.selectedLimitlessEntry.player_name),'Wing');
    await p.evaluate(()=>{fx.fail={'/api/limitless-tournaments/list':500};});
    await button(p,'下一頁').click();
    await button(p,'重試').waitFor();
    await p.evaluate(()=>{fx.fail={};});
    await button(p,'重試').click();
    await p.waitForFunction(()=>v.limitlessTournamentPage===2);
    assert.equal(await p.evaluate(()=>v.limitlessTournaments.length),1);
});

test('一般帳戶只讀組合摘要；摘要清單失敗仍可用最新概覽，慢讀取不能回填',async t=>{
    const p=await mount(t,1440);
    await button(p,'組合摘要').click();
    await reader(p).getByText(/先用雲帆鳥/).waitFor();
    assert.equal(await reader(p).locator('input, textarea,fieldset').count(),0);
    assert.equal(await reader(p).getByText(/AI|管理員|編輯摘要|建立摘要/).count(),0);
    await shot(p,'1440-summary');
    await p.keyboard.press('Escape');
    await reader(p).waitFor({state:'hidden'});
    await button(p,'30 日概覽').click();
    await checkLayout(p,['field']);
    await shot(p,'1440-overview');
    await p.evaluate(()=>{fx.fail['/api/limitless-meta/briefs']=500;fx.field.decks=199;});
    await button(p,'重新載入').click();
    await pane(p,'field').getByText(/未能取得摘要清單/).waitFor();
    await pane(p,'field').getByText('199',{exact:true}).waitFor();
    await p.evaluate(()=>{fx.hold[fx.base]={};});
    await row(p,'雲帆鳥').click();
    await reader(p).getByText('讀取中…').waitFor();
    await button(p,'關閉摘要').click();
    await row(p,'霧海燈塔').click();
    await reader(p).getByText(/沒有摘要/).waitFor();
    await p.evaluate(()=>fx.hold[fx.base].done());
    await button(p,'關閉摘要').click();
    await p.evaluate(()=>{fx.fail={'/api/limitless-meta/field':500};});
    await button(p,'重新載入').click();
    await pane(p,'field').getByText(/未能載入概覽/).waitFor();
    assert.equal(await row(p,'雲帆鳥').count(),0);
    await button(p,'返回賽事').click();
    assert.equal(await p.evaluate(()=>fx.calls.some(c=>c.path.includes('/admin/'))),false);
});

test('授權人手儲存保留結構並送出版本；409 保留修改，403 收回操作',async t=>{
    const p=await mount(t,1440,'admin');
    await button(p,'組合摘要').click();
    await button(p,'編輯摘要').click();
    const text=reader(p).getByLabel('打法',{exact:true});
    await text.fill('這是人手修改');
    assert.equal(await button(p,'按目錄整理角色、打法及斬殺線').isDisabled(),true);
    await p.evaluate(()=>{fx.fail[fx.base.replace('api/','api/admin/')]=409;});
    await button(p,'儲存摘要').click();
    await reader(p).getByText(/摘要已變更/).waitFor();
    assert.equal(await text.inputValue(),'這是人手修改');
    assert.equal(await button(p,'儲存摘要').isDisabled(),true);
    assert.deepEqual(await p.evaluate(()=>fx.calls.find(c=>c.method==='PUT').body),{analysis:{gameplan:'這是人手修改'},label_zh:'星濤鯨 ex ＋ 雲帆鳥',note:'manual edit',base_revision:7,reset_epoch:3});
    await p.evaluate(()=>{fx.fail={};});
    p.once('dialog',d=>d.accept());
    await button(p,'重新讀取').click();
    await button(p,'編輯摘要').click();
    await text.fill('已覆核');
    await button(p,'儲存摘要').click();
    await reader(p).getByText('已覆核',{exact:true}).waitFor();
    await button(p,'編輯摘要').click();
    const annotate=button(p,'按目錄整理角色、打法及斬殺線');
    await p.evaluate(()=>{fx.gold=true;});
    p.once('dialog',d=>d.dismiss());
    await annotate.click();
    assert.equal(await p.evaluate(()=>fx.calls.some(c=>c.path.endsWith('/annotate'))),false);
    p.once('dialog',d=>d.accept());
    await annotate.click();
    await reader(p).getByText(/伺服器已套用人手範本/).waitFor();
    await reader(p).getByText('範本打法',{exact:true}).waitFor();
    await button(p,'編輯摘要').click();
    await p.evaluate(()=>{fx.fail[fx.base.replace('api/','api/admin/')]=403;});
    await text.fill('不可發佈');
    await button(p,'儲存摘要').click();
    await reader(p).getByText(/權限已改變/).waitFor();
    assert.equal(await reader(p).locator('input, textarea, fieldset').count(),0);
    assert.equal(await button(p,'編輯摘要').count(),0);
    await button(p,'關閉摘要').click();
    await button(p,'組合摘要').click();
    await reader(p).getByText('範本打法',{exact:true}).waitFor();
    assert.equal(await button(p,'編輯摘要').count(),0);
});

test('手機授權提案：忙碌互斥，修改和排隊整理皆須覆核；切換帳戶清理讀取',async t=>{
    const p=await mount(t,390,'admin');
    await button(p,'30 日概覽').tap();
    await row(p,'雲帆鳥').tap();
    await button(p,'編輯摘要').tap();
    await reader(p).getByLabel('修改要求').fill('更正打法');
    await p.evaluate(()=>{fx.hold[fx.base.replace('api/','api/admin/')+'/revise']={};});
    await button(p,'產生提案').click();
    await p.waitForFunction(()=>v.studioEventBrief.state.busy);
    assert.equal(await button(p,'按目錄整理角色、打法及斬殺線').isDisabled(),true);
    assert.equal(await button(p,'儲存摘要').isDisabled(),true);
    await p.evaluate(()=>fx.hold[fx.base.replace('api/','api/admin/')+'/revise'].done());
    await reader(p).getByText('未經審核的新打法',{exact:true}).waitFor();
    assert.match(await reader(p).getByLabel('打法',{exact:true}).inputValue(),/先用雲帆鳥/);
    await checkLayout(p,['field']);
    await shot(p,'390-proposal');
    p.once('dialog',d=>d.accept());
    await button(p,'按目錄整理角色、打法及斬殺線').click();
    await reader(p).getByText('按目錄整理的打法',{exact:true}).waitFor();
    assert.equal(await reader(p).getByText(/另一份提案/).count(),0);
    await button(p,'帶入草稿覆核').click();
    assert.equal(await p.evaluate(()=>fx.calls.some(c=>c.method==='PUT')),false);
    await button(p,'儲存摘要').click();
    await reader(p).getByText('已儲存摘要。').waitFor();
    await button(p,'關閉摘要').click();
    await p.evaluate(()=>{fx.hold[fx.base]={};});
    await row(p,'雲帆鳥').click();
    await reader(p).getByText('讀取中…').waitFor();
    await p.evaluate(async()=>{fx.anonymous=true;await v.checkAuth();});
    await p.locator('.studio-events').waitFor({state:'detached'});
    assert.equal(await p.evaluate(()=>{fx.hold[fx.base].done();return fx.hold[fx.base].signal.aborted;}),true);
    assert.deepEqual(await p.evaluate(()=>[v.studioEventBrief.row,v.studioEvents.field,v.user]),[null,null,null]);
});
