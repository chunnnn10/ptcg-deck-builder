'use strict';
// From the repo root: NODE_PATH=/tmp/arena-tools/node_modules VUE_JS=/tmp/vue.global.prod.js node --test tests/browser/wave45_io.cjs
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { createHash } = require('node:crypto');
const { chromium } = require('playwright-core');
const read = path => readFileSync(`frontend/${path}`, 'utf8');
const vue = readFileSync(process.env.VUE_JS || '/tmp/vue.global.prod.js', 'utf8');
const hash = createHash('sha384').update(vue).digest('base64');
assert.ok(read('html/index.html').includes(`integrity="sha384-${hash}"`), '請指定與 index.html 相符的 VUE_JS');
const scripts = [vue, ...['deck_codec', 'deck_manager', 'studio_library', 'studio_events', 'studio_output', 'io_manager'].map(name => read(`js/${name}.js`))];
let browser;
before(async () => {
    browser = await chromium.launch({ executablePath: process.env.CHROME_BIN || '/usr/bin/google-chrome', headless: true, args: ['--no-sandbox'] });
});
after(async () => browser?.close());

async function mount(t, viewport = { width: 1440, height: 900 }) {
    const page = await browser.newPage({ viewport });
    page.setDefaultTimeout(15000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    t.after(async () => {
        errors.push(...await page.evaluate(() => window.unexpected || []));
        await page.close();
        assert.deepEqual(errors, [], '不應有 Vue 例外或非預期 API');
    });
    // This page never connects to the running application, external services or a database.
    await page.route('**/*', route => route.abort());
    await page.setContent(`<style>.ms{display:none}</style><div id="app">${['library','events','io','output'].map(file => read(`html/partials/modals/${file}.html`)).join('\n')}</div>`);
    await page.addScriptTag({ content: read('js/vendor/tailwind-3.4.17.js') });
    for (const content of scripts) await page.addScriptTag({ content });
    await page.evaluate(() => {
        window.unexpected = [];
        window.alerts = [];
        window.alert = message => alerts.push(message);
        window.calls = [];
        window.route = Object.create(null);
        window.gates = Object.create(null);
        window.hold = (url, answer) => { gates[url] = { answer }; };
        window.untilHeld = async url => {
            const deadline = Date.now() + 8000;
            while (!gates[url]?.release) {
                if (Date.now() > deadline) throw Error(`未有預期的請求 ${url}`);
                await new Promise(resolve => setTimeout(resolve, 10));
            }
        };
        window.faces = Object.fromEntries(Object.entries({
            X: '甲', X2: '甲', Y: '乙', Y2: '乙', Z: '丙', jp35: '日卡', 'prov_test': '臨時', 'tw:A/1#2': '甲',
            E: '基本水能量'
        }).map(([id, name]) => [id, { printingId: id, card_id: id, name, card_type: id === 'E' ? 'Energy' : 'Pokémon' }]));
        window.fetch = async (url, opts = {}) => {
            const body = JSON.parse(opts.body || 'null');
            calls.push({ url, body, method: opts.method || 'GET' });
            let answer = route[url];
            const gate = gates[url];
            if (gate && !gate.release) {
                gate.signal = opts.signal;
                answer = gate.answer;
                // Intentionally deliver even after abort: response guards must work independently.
                await new Promise((resolve,reject) => {
                    const timeout = setTimeout(() => reject(Error(`未有解除延遲 ${url}`)), 15000);
                    gate.release = () => { clearTimeout(timeout); delete gates[url]; resolve(); };
                });
            }
            if (answer === undefined && url === '/api/deck/validate') {
                const { include_faces, content } = body;
                const rows = include_faces ? content : [...content.lines, ...content.unresolved];
                const total = rows.reduce((n, row) => n + row.qty, 0);
                answer = { success: true, validation: { ok: total === 60, structure_ok: true, total_cards: total,
                    violations: total === 60 ? [] : [{ code: 'deck_size', total, expected: 60 }], warnings: [], unverified_cards: [] } };
                if (include_faces) answer.faces = Object.fromEntries(content.map(c => [c.printingId, faces[c.printingId]]));
            }
            if (answer === undefined) { unexpected.push(url); throw Error(`無此替身 ${url}`); }
            return answer instanceof Response ? answer : Response.json(answer);
        };
        window.downloads = [];
        const create = URL.createObjectURL.bind(URL);
        const blobs = new Map();
        URL.createObjectURL = blob => { const url = create(blob); blobs.set(url, blob); return url; };
        HTMLAnchorElement.prototype.click = function () {
            downloads.push({ name: this.download, blob: blobs.get(this.href), png: this.href.startsWith('data:image/png;') });
        };
        window.copied = [];
        Object.defineProperty(navigator, 'clipboard', { value: { writeText: async text => {
            if (window.denyClipboard) throw Error('denied');
            copied.push(text);
        } } });
        window.session = Vue.ref(1);
        window.edits = [];
        const app = Vue.createApp({
            delimiters: ['[[', ']]'],
            setup() {
                const dm = useDeckManager();
                dm.onEdit((tab, action) => edits.push({ id: tab.id, seq: tab.editSeq, action }));
                const io = useIOManager(dm.deck, dm.addToDeck, dm.currentDeckName, {
                    deckSession: dm, getSessionId: () => session.value, openImportedDeckTab: dm.openImportedDeckTab
                });
                return { ...dm, ...io, user: null, handleImageError() {} };
            }
        });
        app.config.errorHandler = e => unexpected.push(e.stack || e.message);
        window.v = app.mount('#app');
        window.order = () => v.deck.map(c => c.printingId);
        window.submit = async (text, format = 'text', append = false) => {
            v.openImportModal(format);
            v.importText = text;
            v.importIntoNewTab = !append;
            await v.startImport();
        };
    });
    return page;
}
const button = (p, name) => p.getByRole('button', { name, exact: true });
const waitForGate = (p, url) => p.waitForFunction(url => !!gates[url]?.release, url);

test('手機：所有搜尋完成後才選圖；未解及原序一次追加，一次復原；超限全拒', async t => {
    const p = await mount(t, { width: 390, height: 750 });
    const slow = '/api/search?q=' + encodeURIComponent('缺');
    await p.evaluate(slow => {
        route['/api/search?q=' + encodeURIComponent('甲')] = [faces.X, faces.X2];
        route['/api/search?q=' + encodeURIComponent('乙')] = [faces.Y, faces.Y2];
        route['/api/search?q=' + encodeURIComponent('丙')] = [faces.Z];
        hold(slow, []);
        v.openImportModal();
    }, slow);
    await p.getByLabel('牌表內容').fill('甲 2張\n丙\n乙 3張\n缺 2張');
    await p.getByRole('radio', { name: /加入目前分頁/ }).check();
    await button(p, '預覽匯入').click();
    await waitForGate(p, slow);
    assert.deepEqual(await p.evaluate(() => [v.conflictQueue.length, v.confirmImport(), edits.length]), [0, false, 0]);
    await p.evaluate(slow => gates[slow].release(), slow);
    await p.getByRole('button', { name: /甲.*X2/ }).click();
    await button(p, '保留為未解').click();
    const confirm = button(p, '確認匯入並保留未解行');
    await confirm.waitFor();
    assert.deepEqual(await p.evaluate(() => [v.importMissingNotice.total, v.importMissingNotice.missingCount, v.deck.length, edits.length]), [8, 5, 0, 0]);
    assert.match(await p.getByRole('dialog').innerText(), /標準賽需要 60 張/);
    await confirm.click();
    assert.deepEqual(await p.evaluate(() => [order(), v.activeDeckTab.meta.unresolved.map(r => [r.name, r.qty]),
        v.activeDeckTab.editSeq, edits.length, v.confirmImport()]), [['X2','X2','Z'], [['乙',3],['缺',2]], 1, 1, false]);
    assert.deepEqual(await p.evaluate(() => {
        v.undo(); return [order(), v.activeDeckTab.meta.unresolved || [], edits.length];
    }), [[], [], 2]);
    const refusal = await p.evaluate(async () => {
        v.redo();
        await submit('先加入 [TW|Y] 1張\n甲 [TW|X] 3張', 'text', true);
        return [v.confirmImport(), order(), edits.length, v.showImportModal, v.importError];
    });
    assert.deepEqual(refusal.slice(0, 4), [false, ['X2','X2','Z'], 3, true]);
    assert.match(refusal[4], /新分頁/);
});

test('取消搜尋後切頁、A→B→A、版本與歷史變更、換帳途中補面均不寫入', async t => {
    const p = await mount(t);
    const result = await p.evaluate(async () => {
        const a = v.activeDeckTab;
        const b = v.createDeckTab({title: 'B', cards: [faces.Z]});
        v.deckTabs.push(b);
        const url = '/api/search?q=' + encodeURIComponent('甲');
        const outcomes = [];
        for (const change of [() => { v.cancelImport(); v.activateDeckTab(b.id); },
            () => { v.activateDeckTab(b.id); v.activateDeckTab(a.id); }, () => a.editSeq++, () => a.baseRevision++,
            () => v.resetHistory(a), () => { a.locked = true; a.locked = false; }]) {
            v.activateDeckTab(a.id);
            hold(url, [faces.X]);
            const job = submit('甲 2張', 'text', true);
            change();
            const aborted = gates[url].signal.aborted;
            gates[url].release(); await job;
            outcomes.push([aborted, v.confirmImport(), v.importMissingNotice]);
        }
        const hydrate = '/api/deck/validate';
        hold(hydrate, { success:true, faces, validation:{} });
        const job = submit('甲 [TW|X] 2張');
        await untilHeld(hydrate);
        session.value++;
        gates[hydrate].release(); await job;
        return [outcomes, a.deck.length, b.deck.length, v.deckTabs.length, edits.length, v.showImportModal, v.confirmImport()];
    });
    assert.deepEqual(result, [Array(6).fill([true,false,null]),0,1,2,0,false,false]);
});

test('真 JSON File 與下載、精確文字往返異圖 / JP / 臨時 / 未解；快照不跟隨切頁', async t => {
    const p = await mount(t);
    const doc = { schemaVersion:2, title:'另存', rulesVersion:'規則甲', format:'free', sourceRef:{source:'backup'},
        lines:[['X',1],['tw:A/1#2',2],['X',1],['jp35',1],['prov_test',2]].map(([printingId,qty]) => ({printingId,qty})),
        unresolved:[{name:'未找到',qty:2,reason:'舊資料'}] };
    await p.evaluate(() => v.openImportModal());
    await p.getByRole('combobox').selectOption('json');
    await p.locator('input[type=file]').setInputFiles({ name:'test.json', mimeType:'application/json', buffer:Buffer.from(JSON.stringify(doc)) });
    await button(p, '確認匯入並保留未解行').waitFor();
    assert.deepEqual(await p.evaluate(() => [v.deckTabs.length, v.importMissingNotice.total, v.confirmImport(), v.confirmImport(), v.deckTabs.length, edits.length]), [1,9,true,false,2,1]);
    const expected = ['X','tw:A/1#2','tw:A/1#2','X','jp35','prov_test','prov_test'];
    assert.deepEqual(await p.evaluate(() => order()), expected);
    await p.evaluate(async () => { await v.openExportModal(); v.activateDeckTab(v.deckTabs[0].id); v.addToDeck(faces.Y); });
    assert.match(await p.getByRole('dialog').innerText(), /無法還原原圖/);
    assert.match(await p.getByLabel('匯出文字').inputValue(), /甲 4張/);
    await p.getByRole('checkbox', {name:'包含卡片 ID'}).check();
    const text = await p.getByLabel('匯出文字').inputValue();
    assert.match(text, /\[TW\|tw%3AA%2F1%232\] 2張/);
    assert.match(text, /\[JP\|jp35\] 1張/);
    assert.match(text, /\[PROV\|prov_test\] 2張/);
    await button(p, '下載 DeckV2 JSON').click();
    const saved = await p.evaluate(async () => JSON.parse(await downloads[0].blob.text()));
    assert.deepEqual({ ...saved, lines:saved.lines.map(({printingId,qty}) => ({printingId,qty})) }, doc);
    await button(p, '關閉').click();
    const back = await p.evaluate(async text => {
        await submit(text);
        return [v.confirmImport(), order(), v.activeDeckTab.meta.unresolved, new Set(v.deck.map(c=>c.uniqueId)).size,
            calls.every(c=>c.url === '/api/deck/validate')];
    }, text);
    assert.deepEqual(back, [true,expected,[{ name:'未找到',qty:2 }],7,true]);
    assert.match(await p.evaluate(async () => { await submit('4 X ABC 123'); return v.importError; }), /PTCG Live/);
});

test('分享六碼保留大小寫，只取 document；公開庫刷新、舊碼逐張及撤回錯誤', async t => {
    const p = await mount(t);
    await p.evaluate(() => {
        route['/api/deck/aBc123'] = { success:true, id:'ABC123', name:'發佈版', is_public:true, release_id:'rel', card_count:2,
            deck:[faces.Y,faces.Y], document:{schemaVersion:2, lines:[{printingId:'X',qty:2}],unresolved:[]} };
        v.openImportModal('share');
    });
    const input = p.getByLabel('分享碼', {exact:true});
    await input.fill('aBc1234'); await button(p,'預覽匯入').click();
    assert.match(await p.getByRole('alert').innerText(), /完整六位/);
    assert.equal(await p.evaluate(() => calls.length),0);
    await input.fill('aBc123'); await button(p,'預覽匯入').click();
    await button(p,'確認匯入').click();
    assert.deepEqual(await p.evaluate(() => [order(),v.activeDeckTab.title,v.activeDeckTab.meta.sourceRef.release_id,
        v.activeDeckTab.workspaceItemId,'is_public' in v.activeDeckTab.meta]), [['X','X'],'發佈版','rel',null,false]);
    await p.evaluate(async () => {
        route['/api/decks/public?q='] = [{id:'OLD-KEY',name:'舊牌',count:1}];
        route['/api/deck/OLD-KEY'] = {success:true,id:'OLD-KEY',deck:[faces.Z]};
        await v.openDeckLibrary();
    });
    await button(p,'複製此牌組').click(); await button(p,'確認匯入').waitFor();
    assert.deepEqual(await p.evaluate(async () => {
        const lines = v.importMissingNotice.lines.map(c=>c.printingId);
        route['/api/decks/public?q='] = []; await v.refreshPublicDecks();
        const stale = v.confirmImport();
        route['/api/deck/OLD123'] = new Response('{}',{status:404});
        await v.loadPublicDeck('OLD123');
        return [lines,stale,v.publicDecks.length,order(),v.importError.includes('撤回'),v.deckTabs.length];
    }), [['Z'],false,0,['X','X'],true,2]);
});

test('日碼及日本庫每次重讀；未配對不當作已解，取消不建頁，舊搜尋不得蓋新搜尋', async t => {
    const p = await mount(t);
    const result = await p.evaluate(async () => {
        const list = '/api/decks/japanese/list?q=&page=1&sort=match_count';
        hold(list,{success:true,decks:[{code:'A'}]});
        const a = v.openJpDeckLibrary();
        route[list] = {success:true,decks:[{code:'B'}]};
        await v.openJpDeckLibrary();
        gates[list].release(); await a;
        const url = '/api/decks/japanese/Deck-1';
        route[url] = {success:true,deck:[faces.X,faces.X],missing_cards:[{name_jp:'部品',count:3,variant_id:'v2',image_file:'not-an-id'}]};
        await v.loadJpDeck('Deck-1');
        const first = v.importMissingNotice;
        v.cancelImport();
        const size = v.deckTabs.length;
        route[url] = {success:true,deck:[faces.Z],missing_cards:[{name_jp:'部品',count:3,variant_id:'v2'}]};
        await submit('Deck-1','japanese');
        const second = v.importMissingNotice;
        return [v.jpDecks[0].code,first.total,first.missingCount,size,second.total,v.confirmImport(),order(),v.activeDeckTab.meta.unresolved];
    });
    assert.deepEqual(result,['B',5,3,1,4,true,['Z'],[{ name:'部品',qty:3,code:'v2' }]]);
});

async function tournament(p) {
    await p.evaluate(async () => {
        window.base = '/api/limitless-decks/D';
        window.cardUrl = (lang,mode) => `${base}/cards?language=${lang}&mode=${mode}`;
        window.cardsFor = (language,mode) => ({success:true, language, mode, deck:{deck_id:'D'},
            cards:[{id:123,deck_id:'D',language,mode,section:'pokemon',count:4,card_name:`${language} ${mode}`} ]});
        window.entries = ['Alice','Bob'].map((player_name,i) => ({deck_id:'D', entry_id:`e${i}`, player_name,
            title:`牌型 ${i}`, placement:i+1, tournament_id:'T'}));
        const versions = {normal:true,bling:true};
        const qty = { card_kinds:1,card_count:4 };
        route['/api/limitless-tournaments/T/decks?q='] = {success:true,tournament:{tournament_id:'T',title:'香港賽事',source_region:'global'},decks:entries};
        route[base] = {success:true,deck:{deck_id:'D',player_name:'舊選手',tournament_id:'Old',archetype_zh:'舊牌型'},
            available:{tw:versions,jp:versions},counts:{jp:{normal:qty,bling:qty}}};
        for (const lang of ['tw','jp']) for (const mode of ['normal','bling']) route[cardUrl(lang,mode)] = cardsFor(lang,mode);
        route[base+'/combo'] = {success:true,combo:null};
        route[base+'/import'] = {success:true,deck:[{card_id:'X',id:123,count:4,language:'tw',mode:'normal',deck_id:'D'}],imported_count:4};
        v.showLimitlessDeckLibrary = true;
        await v.openLimitlessTournament('T');
    });
}

test('Limitless 同 deck 兩名選手，舊 POST 不開新頁；4 張刪一餘 3，重新匯入取新綁定', async t => {
    const p = await mount(t);
    await tournament(p);
    const first = await p.evaluate(async () => {
        hold(base+'/import',route[base+'/import']);
        const old = v.importLimitlessDeck();
        await v.openLimitlessDeck(entries[1]);
        const aborted = gates[base+'/import'].signal.aborted;
        gates[base+'/import'].release(); await old;
        return [aborted,v.showImportModal,v.deckTabs.length,v.selectedLimitlessEntry.entry_id,v.selectedLimitlessDeck.deck.player_name];
    });
    assert.deepEqual(first,[true,false,1,'e1','Bob']);
    await button(p,'匯入中文牌組').click(); await button(p,'確認匯入').waitFor();
    assert.match(await p.getByRole('dialog').innerText(), /香港賽事.*Bob.*#2/);
    await button(p,'確認匯入').click();
    const result = await p.evaluate(async () => {
        const tab = v.activeDeckTab;
        const before = [tab.title,tab.meta.sourceRef.entry_id,tab.meta.sourceRef.player,tab.meta.sourceRef.tournament_id,order(),
            tab.deck.every(c=>c.id === 'X' && !('count' in c || 'qty' in c || 'quantity' in c))];
        v.removeCardInstance(v.deck[0].uniqueId);
        const after = [v.deck.length,DeckCodec.encode(v.deck,tab.meta).lines[0].qty];
        route[base+'/import'] = {success:true, imported_count:3,deck:[faces.Y,faces.Y,faces.Y],missing:[{count:1,jp_name:'日文',jp_code:'XX 3'}]};
        await v.openLimitlessTournament('T');
        await v.importLimitlessDeck();
        return [before,after,v.confirmImport(),v.activeDeckTab.meta.sourceRef.entry_id,order(),v.activeDeckTab.meta.unresolved,
            calls.filter(c=>c.url.endsWith('/import')).map(c=>c.body.entry_id)];
    });
    assert.deepEqual(result,[['牌型 1','e1','Bob','T',['X','X','X','X'],true],[3,3],true,'e0',['Y','Y','Y'],
        [{name:'日文',qty:1,code:'XX 3'}],['e0','e1','e0']]);
});

test('Limitless 亂序 detail、combo、TW/JP、normal/bling、切地區及空日文來源', async t => {
    const p = await mount(t);
    await tournament(p);
    const outcome = await p.evaluate(async () => {
        hold(base,route[base]);
        const a = v.openLimitlessDeck(entries[0]);
        await v.openLimitlessDeck(entries[1]);
        gates[base].release(); await a;
        const player = v.selectedLimitlessDeck.deck.player_name;
        hold(base+'/combo',{success:true,combo:{label_zh:'舊結果'}});
        const combo = v.openLimitlessDeck(entries[0]);
        await untilHeld(base+'/combo');
        await v.openLimitlessDeck(entries[1]);
        gates[base+'/combo'].release(); await combo;
        const jp = cardUrl('jp','normal');
        hold(jp,route[jp]);
        const old = v.setLimitlessLang('jp');
        await v.setLimitlessMode('bling');
        const newResult = [v.getLimitlessCards()[0].card_name,v.limitlessCardsLoading];
        gates[jp].release(); await old;
        const cached = v.selectedLimitlessDeck.cards.jp.normal;
        await v.setLimitlessMode('normal');
        await v.setLimitlessLang('tw');
        const binding = [v.getLimitlessCards()[0].card_name,v.selectedLimitlessCombo];
        const post = base+'/import';
        hold(post,route[post]);
        const running = v.importLimitlessDeck();
        v.limitlessDeckRegion = 'jp';
        gates[post].release(); await running;
        const reset = [v.selectedLimitlessTournament,v.selectedLimitlessDeck,v.confirmImport()];
        hold('/api/limitless-tournaments/list?q=&page=1&region=jp&format=',{success:true,tournaments:[{tournament_id:'T'}]});
        const stale = v.searchLimitlessTournaments();
        v.limitlessDeckRegion = 'global';
        route['/api/limitless-tournaments/list?q=&page=1&region=global&format='] = {success:true,tournaments:[]};
        await v.searchLimitlessTournaments();
        gates['/api/limitless-tournaments/list?q=&page=1&region=jp&format='].release(); await stale;
        route[base].available = {en:{normal:true},tw:{normal:true}};
        await v.openLimitlessDeck(entries[0]);
        await v.importLimitlessDeck();
        return [player,newResult,cached == null,binding,reset,v.limitlessTournaments.length,v.isLimitlessModeAvailable(),
            calls.filter(c=>c.url===post).length,v.deckTabs.length];
    });
    assert.deepEqual(outcome,['Bob',['jp bling',false],true,['tw normal',null],[null,null,false],0,false,1,1]);
    assert.equal(await button(p,'沒有日文來源，無法匯入').isDisabled(),true);
});

test('Live 60→58 有印刷依據、缺 2 張需明確同意，剪貼簿失敗可重試；零張與錯配不可複製', async t => {
    const p = await mount(t);
    await p.evaluate(async () => {
        v.addCopies(faces.E,58); v.addCopies(faces.X,2);
        window.liveUrl = '/api/tools/convert-live';
        window.partial = {success:true,deck_string:'Pokémon: 0\n\nTrainer: 0\n\nEnergy: 1\n58 Water Energy ABC 2\n\nTotal Cards: 58',
            resolution_stats:{total_cards:60,exported_cards:58,resolved_local:1,unresolved:1},
            resolved_local:[{card_id:'E',name:'基本水能量',method:'sibling',ptcgl_code:'Water Energy ABC 2',count:58}],
            unresolved:[{card_id:'X',name:'甲',count:2}],warnings:['對照並非原印刷']};
        route[liveUrl] = partial;
        await v.openLiveModal();
    });
    const copy = button(p,'複製 Live 牌表');
    assert.equal(await copy.isDisabled(),true);
    assert.match(await p.getByRole('dialog').innerText(), /輸入 60 張.*已轉換 58 張.*未解 2 張/);
    assert.match(await p.getByRole('dialog').innerText(), /甲 X ×2/);
    await p.locator('summary').filter({hasText:/Live 代碼/}).click();
    assert.match(await p.getByRole('dialog').innerText(), /Water Energy ABC 2（同規則替代印刷）/);
    await p.getByRole('checkbox',{name:/不完整/}).check();
    await p.evaluate(() => { window.denyClipboard = true; });
    await copy.click();
    assert.match(await p.getByRole('dialog').innerText(),/手動複製/);
    await p.evaluate(() => { window.denyClipboard = false; });
    await copy.click();
    assert.equal(await p.evaluate(() => copied[0] === partial.deck_string),true);
    const rejected = await p.evaluate(async () => {
        route[liveUrl] = {success:true,deck_string:'',resolution_stats:{total_cards:60,exported_cards:0},not_found:['未配對']};
        await v.openLiveModal();
        const zero = [v.liveStats.exported,v.livePartialConfirmed,await v.copyLiveString()];
        route[liveUrl] = {...partial,deck_string:'59 Water Energy ABC 2\nTotal Cards: 58'};
        await v.openLiveModal();
        return [zero,v.canCopyLive,v.outputError,copied.length];
    });
    assert.deepEqual(rejected[0],[0,false,false]);
    assert.equal(rejected[1],false);
    assert.match(rejected[2], /張數不符/);
    assert.equal(rejected[3],1);
});

test('Live 遲到回應不覆蓋新轉換；合成圖缺張須確認，取消等待不下載', async t => {
    const p = await mount(t);
    const state = await p.evaluate(async () => {
        const url = '/api/tools/convert-live';
        v.addToDeck(faces.X);
        hold(url,{success:true,deck_string:'1 Old ABC 1',resolution_stats:{total_cards:1,exported_cards:1}});
        const old = v.openLiveModal();
        await untilHeld(url);
        v.closeOutput();
        v.addToDeck(faces.Y);
        route[url] = {success:true,deck_string:'1 New ABC 2\n1 More ABC 3',resolution_stats:{total_cards:2,exported_cards:2}};
        await v.openLiveModal();
        gates[url].release(); await old;
        const current = [v.canCopyLive,v.liveDeckString,v.liveStats.total];
        const canvas = document.createElement('canvas');
        canvas.width = 128; canvas.height = 176;
        v.deck[0].image_url = canvas.toDataURL('image/png');
        v.deck[1].image_url = 'data:image/png;base64,AA==';
        await v.openPrintModal();
        await v.generateDeckImage('A4');
        return [current,downloads.length,v.printAvailable,v.printMissing[0].printingId];
    });
    assert.deepEqual(state,[[true,'1 New ABC 2\n1 More ABC 3',2],0,1,'Y']);
    await button(p,'只下載有圖片的 1 張').click();
    assert.deepEqual(await p.evaluate(async () => {
        window.Image = class {set src(value) {} removeAttribute() {}};
        await v.openPrintModal();
        const running = v.generateDeckImage('A3');
        v.closeOutput(); await running;
        return [downloads.map(d=>[d.name,d.png]),v.showPrintModal,v.printAvailable];
    }), [[['deck_A4.png',true]],false,0]);
});
