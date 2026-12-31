'use strict';
// NODE_PATH=/tmp/arena-tools/node_modules VUE_JS=/tmp/vue.global.prod.js node --test tests/browser/wave45_cards.cjs
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { createHash } = require('node:crypto');
const { chromium } = require('playwright-core');
const read = file => readFileSync(`frontend/${file}`, 'utf8');
const partial = name => read(`html/partials/${name}.html`);
const vue = readFileSync(process.env.VUE_JS || '/tmp/vue.global.prod.js', 'utf8');
const hash = createHash('sha384').update(vue).digest('base64');
assert.ok(read('html/index.html').includes(`integrity="sha384-${hash}"`), '請指定與 index.html 版本相符的 VUE_JS');
let browser;
before(async () => {
    browser = await chromium.launch({ executablePath: process.env.CHROME_BIN || '/usr/bin/google-chrome', headless: true, args: ['--no-sandbox'] });
});
after(async () => browser?.close());

async function mount(t) {
    const page = await browser.newPage();
    page.setDefaultTimeout(12000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    t.after(async () => {
        errors.push(...await page.evaluate(() => window.unexpected || []));
        await page.close();
        assert.deepEqual(errors, [], '不能出現 Vue 例外或非預期 API');
    });
    // No requests to the running app, images, AI providers or other hosts.
    await page.route('**/*', route => route.abort());
    await page.setContent(`<style>[draggable=true]{display:inline-block;width:25px;height:20px;border:1px solid}</style>
        <div id="app"><main>${partial('main_panel')}</main><aside>${partial('search_panel')}</aside>
        ${partial('overlay')}${partial('modals/cards')}${partial('ai_assistant')}</div>`);
    for (const content of [vue, ...['deck_codec', 'deck_manager', 'card_manager', 'ai_assistant'].map(n => read(`js/${n}.js`))]) {
        await page.addScriptTag({ content });
    }
    await page.evaluate(() => {
        const x = { name: 'X', card_type: 'Pokémon', sub_type: 'Basic' };
        window.faces = Object.fromEntries(Object.entries({
            X1: x, X2: x, jp3: { ...x, language: 'jp' }, Y: { ...x, name: 'Y' }, Z: { ...x, name: 'Z' },
            E: { name: '基本水能量', card_type: 'Energy', sub_type: 'Basic Energy' },
            123: { ...x, name: '來源卡', set_code: 'series', set_number: '001' }
        }).map(([id, fields]) => [id, { printingId: id, card_id: id, ...fields }]));
        window.events = [];
        window.calls = [];
        window.answers = [];
        window.prompts = [];
        window.unexpected = [];
        window.alert = text => events.push(['alert', text]);
        window.confirm = text => { events.push(['confirm', text]); return answers.shift() ?? true; };
        window.prompt = () => prompts.shift() ?? null;
        window.actions = [];
        window.search = {};
        window.waits = {};
        window.hold = url => { waits[url] = {}; };
        // Intentionally settle even after abort to exercise late-response guards.
        window.fetch = async (url, opts = {}) => {
            const body = opts.body instanceof FormData ? Object.fromEntries([...opts.body].map(([k, v]) => [k, v instanceof File ? v.name : v])) : JSON.parse(opts.body || 'null');
            calls.push({ url, body });
            const gate = waits[url];
            if (gate) await new Promise(resolve => { gate.signal = opts.signal; gate.release = () => { delete waits[url]; resolve(); }; });
            const ok = data => Response.json(data);
            if (url === '/api/regulation-settings') return ok({ success: true, standard_marks: ['T'] });
            if (url.startsWith('/api/search?') || url.startsWith('/api/jp/search?')) return ok(search[url] || []);
            if (url.endsWith('cards/batch')) return ok(body.ids.map(id => faces[id]).filter(Boolean));
            if (url.startsWith('/api/card/variants/')) return ok(window.variants || { variants: [{ ...faces.X2, same_rules: true }, faces.jp3] });
            if (url === '/api/admin/provisional/extract') return ok({ success: true, parsed: { name: '抽取名', hp: 80, card_type: 'Pokémon', element_type: 'Water',
                skills: [{ name: '初稿', damage: '10', cost: ['Water'] }] } });
            if (url === '/api/card/add') {
                if (window.saveError === 502) return new Response('bad gateway', { status: 502 });
                if (window.saveError) return Response.json({ success: false, error: 'ID 已存在' }, { status: 400 });
                return ok({ success: true, card_id: body.card_id });
            }
            if (url === '/api/ai/chat/jobs') return ok({ success: true, job_id: 'mock' });
            if (url === '/api/ai/chat/jobs/mock') return ok({ success: true, status: 'finished', result: { success: true, answer: '建議內容', deck_actions: actions } });
            if (url === '/api/deck/validate') {
                const validation = { structure_ok: true, violations: [], unverified_cards: [], warnings: [] };
                return ok({ success: true, validation, faces: body.include_faces ? faces : {} });
            }
            unexpected.push(url);
            throw Error(url);
        };
        const app = Vue.createApp({
            delimiters: ['[[', ']]'],
            setup() {
                const dm = useDeckManager();
                const currentLang = Vue.ref('tw');
                const cm = useCardManager({ ...dm, currentLang, deckSession: dm });
                const ai = useAIAssistant(cm.openModal, { deckSession: dm });
                return { ...dm, ...cm, ...ai, currentLang, hasUnsavedChanges: dm.activeDeckTabDirty,
                    currentItem: null, saveStatus: '', sessionExpired: false, isWorkspaceAvailable: false,
                    tabCount: tab => (tab?.deck?.length || 0) + (tab?.meta?.unresolved || []).reduce((n, r) => n + (r.qty || 0), 0),
                    validationDetails: () => [],
                    closeSidePanel() {}, handleCardClick: card => dm.handleCardClick(card, c => cm.openModal(c, 'deck')) };
            }
        });
        app.config.errorHandler = err => unexpected.push(err.stack || err.message);
        window.v = app.mount('#app');
        window.order = () => v.deck.map(c => c.printingId);
    });
    return page;
}
const button = (page, name) => page.getByRole('button', { name, exact: true });
const waitForGate = (page, url) => page.waitForFunction(url => !!waits[url]?.release, url);
const mockFile = { name: 'fixture.png', mimeType: 'image/png', buffer: Buffer.from('not a real photo') };

test('實際表單只有一份；讀圖不核准；人工修正及檔案經 400、非 JSON 仍可同 ID 重試', async t => {
    const p = await mount(t);
    await p.evaluate(() => { v.openAddCardModal(); window.saveError = 400; });
    const file = p.locator('input[type=file]');
    assert.equal(await file.count(), 1);
    await file.setInputFiles(mockFile);
    await button(p, 'AI 讀圖填資料').click();
    const name = p.getByPlaceholder('卡名', { exact: true });
    assert.equal(await name.inputValue(), '抽取名');
    await name.fill('人工修正');
    await p.getByLabel('HP', { exact: true }).fill('120');
    await p.getByPlaceholder('名稱／特性').fill('修正招式');
    await p.getByPlaceholder('效果說明', { exact: true }).fill('招式說明');
    await p.getByLabel('卡片效果說明').fill('人工效果');
    await p.getByLabel('日文名稱').fill('テスト');
    await p.getByLabel('系列代號').fill('EXA');
    await p.evaluate(() => answers.push(false));
    await button(p, 'AI 讀圖填資料').click();
    const save = button(p, '存成未發售卡');
    await save.click();
    await p.getByText(/ID 已存在/).waitFor();
    const id = await p.getByPlaceholder('SV1a-001').inputValue();
    assert.match(id, /^prov_/);
    await p.evaluate(() => { window.saveError = 502; });
    await save.click();
    await p.getByText(/HTTP 502/).waitFor();
    assert.equal(await name.inputValue(), '人工修正');
    assert.equal(await p.evaluate(() => v.newCardData.imageFile.name), mockFile.name);
    await p.evaluate(() => { window.saveError = null; });
    await save.click();
    await file.waitFor({ state: 'detached' });
    const requests = await p.evaluate(() => calls.filter(c => c.body?.image));
    assert.equal(requests.length, 4);
    assert.deepEqual(requests[0], { url: '/api/admin/provisional/extract', body: { approve: '0', image: mockFile.name } });
    for (const { url, body } of requests.slice(1)) {
        assert.equal(url, '/api/card/add');
        assert.deepEqual([body.card_id, body.mode, body.image, body.name, body.hp, body.description, body.japanese_name, body.set_code],
            [id, 'new', mockFile.name, '人工修正', '120', '人工效果', 'テスト', 'EXA']);
        const skills = JSON.parse(body.skills_data);
        assert.equal(skills.length, 1);
        assert.deepEqual([skills[0].name, skills[0].effect, skills[0].cost], ['修正招式', '招式說明', ['Water']]);
    }
});

test('異圖來源過濾、失敗保留、取消清空；切頁後的遲到讀圖不寫回', async t => {
    const p = await mount(t);
    await p.evaluate(() => { v.openAddCardModal(); search['/api/search?q=source'] = [faces.X1, faces['123']]; window.saveError = 400; });
    await button(p, '異圖／再版').click();
    const source = p.getByPlaceholder('搜尋來源卡名或編號');
    await source.fill('source');
    await source.press('Enter');
    await p.getByText('來源卡', { exact: true }).click();
    await p.getByPlaceholder('SV4a-100').fill('alt-21');
    await p.locator('input[type=file]').setInputFiles(mockFile);
    await button(p, '新增異圖').click();
    await p.getByText(/ID 已存在/).waitFor();
    assert.deepEqual(await p.evaluate(() => calls.find(c => c.url === '/api/card/add').body),
        { mode: 'variant', image: mockFile.name, card_id: 'alt-21', source_card_id: '123' });
    assert.equal(await p.evaluate(() => v.newCardData.sourceCardId), '123');
    await button(p, '取消').click();
    const extract = '/api/admin/provisional/extract';
    await p.evaluate(path => { hold(path); v.openAddCardModal(); }, extract);
    assert.deepEqual(await p.evaluate(() => [v.addCardMode, v.newCardData.id, v.newCardData.sourceCardId, v.newCardData.imageFile]), ['new', '', '', null]);
    await p.locator('input[type=file]').setInputFiles(mockFile);
    await button(p, 'AI 讀圖填資料').click();
    await waitForGate(p, extract);
    assert.equal(await p.evaluate(url => {
        v.openImportedDeckTab({ title: '另一頁' });
        const aborted = waits[url].signal.aborted;
        v.openAddCardModal();
        v.newCardData.name = '下一張';
        waits[url].release();
        return aborted;
    }, extract), true);
    assert.deepEqual(await p.evaluate(() => [v.newCardData.name, v.isExtractingCard, calls.filter(c => c.url === '/api/card/add').length]), ['下一張', false, 1]);
});

test('標準 60／同名 4：預覽與取消不變，原位更換後一次復原；JP 查詢切頁失效', async t => {
    const p = await mount(t);
    const ids = await p.evaluate(() => {
        v.addCopies(faces.X1, 4); v.addCopies(faces.E, 56);
        return v.deck.map(c => c.uniqueId);
    });
    await p.locator('main [draggable=true]').nth(2).click();
    await p.getByText(/本印刷 4 · 同名 4 \/ 4/).waitFor();
    await p.locator('button[aria-pressed]').filter({ hasText: 'jp3' }).click();
    await p.evaluate(() => answers.push(false));
    const replace = button(p, '原位更換印刷');
    await replace.click();
    assert.deepEqual(await p.evaluate(() => [v.previewId, order()[2], v.activeDeckTab.editSeq, events.length]), ['jp3', 'X1', 2, 1]);
    await p.locator('button[aria-pressed]').filter({ hasText: 'X2' }).click();
    await replace.click();
    assert.deepEqual(await p.evaluate(() => [order().slice(0,4), v.deck.length, v.activeDeckTab.editSeq, v.deck.map(c=>c.uniqueId), events.length]),
        [['X1','X1','X2','X1'],60,3,ids,1]);
    await p.getByTitle('復原', { exact: true }).click();
    assert.deepEqual(await p.evaluate(() => [order()[2], v.deck[2].uniqueId, v.deck.length]), ['X1', ids[2], 60]);
    const jp = '/api/jp/cards/batch';
    await p.evaluate(async url => { hold(url); await v.openModal(v.deck[0], 'deck'); window.switching = v.switchCardVariant('jp3'); }, jp);
    await waitForGate(p, jp);
    assert.deepEqual(await p.evaluate(async url => {
        v.openImportedDeckTab({ title: 'B', cards: [faces.Z] });
        await v.openModal(v.deck[0], 'deck');
        waits[url].release();
        return [await switching, v.previewId, order(), v.deckTabs[0].deck[0].printingId];
    }, jp), [false,'Z',['Z'],'X1']);
});

test('搜尋亂序、單賽制、TCGDex 重套篩選；搜尋右鍵及牌組右鍵互斥；多選只記一筆', async t => {
    const p = await mount(t);
    await p.evaluate(() => {
        hold('/api/search?q=slow'); v.searchQuery = 'slow'; window.slow = v.searchCards();
        search['/api/search?regulation=standard'] = [faces.X1, { ...faces.Y, source: 'tcgdex', regulation_mark: 'EXPIRED' }];
        v.searchQuery = ''; v.showFilters = true;
    });
    await p.locator('aside select').last().selectOption('standard');
    await p.waitForFunction(() => !v.loading && v.searchResults.length > 0);
    assert.deepEqual(await p.evaluate(async () => {
        waits['/api/search?q=slow'].release(); await slow;
        return v.searchResults.map(c => c.printingId);
    }), ['X1']);
    await p.locator('aside [draggable=true]').click({ button: 'right' });
    await button(p, '加入一張').click();
    await p.evaluate(() => { v.addToDeck(faces.Y); });
    const x = p.locator('main [draggable=true]').first();
    await p.locator('aside [draggable=true]').click({ button: 'right' });
    await x.click({ button: 'right' });
    assert.equal(await button(p, '加入一張').count(), 0);
    await p.getByText('加入 1 張', { exact: true }).click();
    assert.deepEqual(await p.evaluate(() => order()), ['X1','X1','Y']);
    await p.getByTitle('復原', { exact: true }).click();
    assert.deepEqual(await p.evaluate(() => order()), ['X1','Y']);
    await p.getByTitle('重做', { exact: true }).click();
    assert.deepEqual(await p.evaluate(() => order()), ['X1','X1','Y']);
    await x.click({ button: 'right' });
    await p.evaluate(() => prompts.push('2'));
    await p.getByText('加入多張…', { exact: true }).click();
    assert.deepEqual(await p.evaluate(() => [order(), v.activeDeckTab.editSeq]), [['X1','X1','X1','X1','Y'], 6]);
    const ids = await p.evaluate(() => {
        v.toggleSelection(v.deck[0].uniqueId); v.toggleSelection(v.deck[4].uniqueId);
        return v.deck.map(c => c.uniqueId);
    });
    await x.click({ button: 'right' });
    await p.getByText('刪除', { exact: true }).click();
    assert.deepEqual(await p.evaluate(() => [v.deck.map(c => c.uniqueId), v.activeDeckTab.editSeq]), [ids.slice(1,4), 7]);
    await p.getByTitle('復原', { exact: true }).click();
    assert.deepEqual(await p.evaluate(() => v.deck.map(c => c.uniqueId)), ids);
});

test('AI 指定 X2：追加第五張 Y 整批拒絕；取消核對不變；成功只記一筆、一次復原', async t => {
    const p = await mount(t);
    const ids = await p.evaluate(() => {
        v.addToDeck(faces.X1); v.addToDeck(faces.X2); v.addCopies(faces.Y, 4);
        actions.push({ type: 'remove_card', card_id: 'X2', card_name: 'X', count: 1 },
            { type: 'add_card', card_id: 'Y', card: { name: '基本水能量', card_type: 'Energy', sub_type: 'Basic Energy' }, count: 1 });
        return v.deck.map(c => c.uniqueId);
    });
    const input = p.locator('#ai-input');
    await input.fill('修改'); await input.press('Enter');
    const apply = button(p, '核對並套用');
    await apply.click();
    await p.getByRole('alert').filter({ hasText: /同名 4 張上限/ }).waitFor();
    assert.deepEqual(await p.evaluate(() => [v.deck.map(c => c.uniqueId), v.activeDeckTab.editSeq, v.aiMessages.at(-1).applied, events.length]), [ids, 3, false, 0]);
    await p.evaluate(() => { actions[1] = { type: 'add', card_id: 'Z', count: 1 }; answers.push(false); });
    await input.fill('另一個建議'); await input.press('Enter');
    await p.waitForFunction(() => v.aiMessages.length === 5);
    await apply.last().click();
    assert.deepEqual(await p.evaluate(() => [v.deck.map(c => c.uniqueId), v.aiMessages.at(-1).applied]), [ids, false]);
    assert.match(await p.evaluate(() => events.at(-1)[1]), /6 → 6 張\n− 1 張 X（X2）\n＋ 1 張 Z（Z）/);
    await apply.last().click();
    await button(p, '已套用').waitFor();
    assert.deepEqual(await p.evaluate(() => [order(), v.activeDeckTab.editSeq, v.deck[0].uniqueId, v.aiMessages.at(-1).applied]),
        [['X1','Y','Y','Y','Y','Z'], 4, ids[0], true]);
    await p.getByTitle('復原', { exact: true }).click();
    assert.deepEqual(await p.evaluate(() => v.deck.map(c => c.uniqueId)), ids);
});

test('AI 取消／清空後的遲到輪詢無效；切頁後對話獨立，核對中的舊批次不可提交', async t => {
    const p = await mount(t);
    const poll = '/api/ai/chat/jobs/mock';
    await p.evaluate(url => {
        v.addToDeck(faces.X1); actions.push({ type: 'remove', printingId: 'X1', count: 1 });
        hold(url); v.aiInput = '取消的問題'; window.waiting = v.sendAIMessage();
    }, poll);
    await waitForGate(p, poll);
    await button(p, '停止等候').click();
    await p.getByText(/已停止等候 AI/).waitFor();
    assert.deepEqual(await p.evaluate(async url => {
        const aborted = waits[url].signal.aborted;
        waits[url].release(); await waiting;
        return [aborted, v.aiLoading, v.aiMessages.length, v.aiMessages.at(-1).cancelled, order()];
    }, poll), [true,false,2,true,['X1']]);
    await p.evaluate(url => { hold(url); v.aiInput = '清空的問題'; window.waiting = v.sendAIMessage(); }, poll);
    await waitForGate(p, poll);
    await p.getByTitle('Clear chat').click();
    assert.deepEqual(await p.evaluate(async url => {
        waits[url].release(); await waiting;
        return [v.aiMessages.length, v.aiLoading, v.aiInput, order()];
    }, poll), [1,false,'',['X1']]);
    const validation = '/api/deck/validate';
    await p.evaluate(async url => {
        v.aiInput = 'A 的牌表'; await v.sendAIMessage();
        hold(url); window.suggestion = v.aiMessages.at(-1);
        window.applying = v.applyAIMessageActions(suggestion);
    }, validation);
    await waitForGate(p, validation);
    assert.deepEqual(await p.evaluate(async url => {
        const a = v.activeDeckTab.id;
        v.aiInput = 'A 未送出';
        v.openImportedDeckTab({ title: 'B', cards: [faces.Y] });
        const fresh = [v.aiInput, v.aiMessages.length];
        v.aiInput = 'B 的牌表'; await v.sendAIMessage();
        const context = calls.filter(c => c.url === '/api/ai/chat/jobs').at(-1).body;
        const b = order();
        v.activateDeckTab(a); waits[url].release();
        const applied = await applying;
        return [fresh, context.messages.filter(m => m.role === 'user').map(m => m.content), context.context.deck.map(c => c.printingId),
            b, order(), v.aiInput, applied, suggestion.applied, v.activeDeckTab.editSeq, events.length];
    }, validation), [['',1], ['B 的牌表'], ['Y'], ['Y'], ['X1'], 'A 未送出', false, false, 1, 0]);
});

test('舊 tw/jp 接口另查同名、排除不相符印刷；拖放及補面經切頁來回都不改牌', async t => {
    const p = await mount(t);
    assert.deepEqual(await p.evaluate(async () => {
        window.variants = { tw: faces.X1, jp: faces.jp3 };
        search['/api/search?q=X'] = [faces.X1, faces.X2, faces.Y, faces.X2];
        v.addToDeck(faces.X1);
        await v.openModal(v.deck[0], 'deck');
        return v.variantChoices.map(c => c.printingId);
    }), ['X1','jp3','X2']);
    const jp = '/api/jp/cards/batch';
    assert.deepEqual(await p.evaluate(async url => {
        hold(url);
        const slow = v.switchCardVariant('jp3');
        const fast = await v.switchCardVariant('X2');
        waits[url].release();
        return [fast, await slow, v.previewId, v.sameRules, order()];
    }, jp), [true,false,'X2',false,['X1']]);
    await p.evaluate(() => { answers.push(false); });
    await button(p, '原位更換印刷').click();
    assert.deepEqual(await p.evaluate(() => [order(), v.activeDeckTab.editSeq, events.length]), [['X1'],1,1]);
    const validation = '/api/deck/validate';
    assert.deepEqual(await p.evaluate(async url => {
        v.closeModal();
        const a = v.activeDeckTab;
        const event = { dataTransfer: new DataTransfer() };
        v.handleDragStart(event, v.deck[0], 'deck');
        hold(url);
        const pending = v.replacePrinting(a.id, v.deck[0].uniqueId, 'X2');
        const b = v.openImportedDeckTab({ title: 'B', cards: [faces.Y] });
        v.handleLeftDrop(event);
        v.activateDeckTab(a.id);
        v.handleLeftDrop(event);
        waits[url].release();
        return [await pending, order(), a.editSeq, b.deck.map(c => c.printingId), b.editSeq];
    }, validation), [false,['X1'],1,['Y'],1]);
});

test('核對中可取消，舊結果不可確認、重試或標示為已套用', async t => {
    const p = await mount(t);
    const url = '/api/deck/validate';
    await p.evaluate(async path => {
        v.addToDeck(faces.X1);
        actions.push({ type: 'add', count: 1, printingId: 'Y' });
        v.aiInput = '加入'; await v.sendAIMessage(); hold(path);
    }, url);
    await button(p, '核對並套用').click();
    await waitForGate(p, url);
    await button(p, '取消核對').click();
    await p.getByText(/已取消核對/).waitFor();
    await p.evaluate(path => waits[path].release(), url);
    assert.deepEqual(await p.evaluate(() => [order(), v.aiMessages.at(-1).applied, v.aiMessages.at(-1).applying, events.length,
        calls.filter(c => c.url === '/api/deck/validate').length]), [['X1'],false,false,0,1]);
    await button(p, '核對並套用').click();
    await button(p, '已套用').waitFor();
    assert.deepEqual(await p.evaluate(() => [order(), v.activeDeckTab.editSeq, events.length]), [['X1','Y'],2,1]);
});
