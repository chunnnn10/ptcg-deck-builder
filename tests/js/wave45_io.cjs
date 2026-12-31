'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const codecSource = fs.readFileSync('frontend/js/deck_codec.js', 'utf8');
const ioSource = fs.readFileSync('frontend/js/io_manager.js', 'utf8');

function makeVue() {
    const watches = [];
    const ref = value => ({ value });
    const computed = getter => ({ get value() { return getter(); } });
    const watch = (source, callback) => { watches.push({ source, callback }); return () => {}; };
    return { ref, computed, watch, reactive: value => value, _watches: watches };
}
function response(payload, status = 200) {
    return { ok: status < 400, status, json: async () => payload, text: async () => JSON.stringify(payload) };
}
function makeHarness(fetchImpl, options = {}) {
    const Vue = makeVue();
    const tab = {
        id: options.tabId || 'tab-A', title: 'A', deck: [], meta: {}, editSeq: 0,
        baseRevision: 3, workspaceItemId: 'item-A', readOnly: false, locked: false,
    };
    const opened = [];
    const appended = [];
    const editor = {
        activeDeckTabId: Vue.ref(tab.id),
        activeDeckTab: Vue.computed(() => tab),
        appendInstances: (tabId, cards, meta) => {
            appended.push({ tabId, cards, meta });
            return options.appendResult === undefined ? true : options.appendResult;
        },
    };
    const deck = Vue.ref(tab.deck);
    const deckName = Vue.ref(tab.title);
    let session = options.session || 'session-A';
    const sandbox = {
        Vue, console, Date, Math, Set, Map, Array, Object, String, Number, Boolean, JSON, Error,
        Promise, URLSearchParams, encodeURIComponent, decodeURIComponent, RegExp,
        AbortController, setTimeout, clearTimeout,
        crypto: { randomUUID: (() => { let i = 0; return () => `uuid-${++i}`; })() },
        globalThis: null,
        fetch: fetchImpl,
        alert: message => { sandbox.alerts.push(String(message)); },
        alerts: [],
        navigator: { clipboard: { writeText: async () => {} } },
        window: { location: { origin: 'https://test.local' } },
    };
    sandbox.globalThis = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(codecSource, sandbox);
    vm.runInContext(ioSource, sandbox);
    const api = sandbox.useIOManager(deck, () => false, deckName, {
        deckSession: editor,
        activeDeckTab: editor.activeDeckTab,
        activeDeckTabId: editor.activeDeckTabId,
        getSessionId: () => session,
        openImportedDeckTab: payload => { opened.push(payload); return payload; },
    });
    return {
        api, sandbox, Vue, tab, deck, opened, appended, editor,
        changeSession: value => { session = value; },
    };
}
function validationPayload(opts) {
    const {content, include_faces} = JSON.parse(opts.body);
    const rows = include_faces ? content : content.lines.concat(content.unresolved);
    return response({
        success: true,
        validation: { ok: true, structure_ok: true, total_cards: rows.reduce((n, row) => n + row.qty, 0), violations: [], warnings: [], unverified_cards: [] },
        ...(include_faces ? { faces: { 'tw:sv1-001': { printingId: 'tw:sv1-001', card_id: 'sv1-001', name: '甲' } } } : {}),
    });
}
function wait(ms = 0) { return new Promise(resolve => setTimeout(resolve, ms)); }

test('文字匯入取消後，遲到搜尋不會寫入另一個分頁', async () => {
    let release, signal;
    const harness = makeHarness(async (url, opts) => {
        signal = opts.signal;
        if (url.startsWith('/api/search')) return new Promise(resolve => { release = () => resolve(response([{card_id:'X', name:'甲'}])); });
        throw new Error(`unexpected ${url}`);
    }, { appendResult: true });
    harness.api.importIntoNewTab.value = false;
    harness.api.importText.value = '甲 2張';
    const running = harness.api.startImport();
    await wait(0);
    harness.api.cancelImport();
    assert.equal(signal.aborted, true);
    harness.editor.activeDeckTabId.value = 'tab-B';
    harness.editor.activeDeckTab = harness.Vue.ref({id:'tab-B', deck:[], title:'B'});
    release();
    await running;
    assert.equal(harness.api.importMissingNotice.value, null);
    assert.equal(harness.api.confirmImport(), false);
    assert.equal(harness.opened.length, 0);
    assert.equal(harness.appended.length, 0);
});

test('精確文字只用 printingId，預覽後一次追加並保留順序及張數', async () => {
    const calls = [];
    const harness = makeHarness(async (url, opts) => {
        calls.push(url);
        if (url === '/api/deck/validate') return validationPayload(opts);
        throw new Error(`unexpected ${url}`);
    });
    harness.api.importIntoNewTab.value = false;
    harness.api.importText.value = '甲 [TW|tw%3Asv1-001] 2張\n甲 [TW|tw%3Asv1-001] 1張';
    await harness.api.startImport();
    assert.equal(harness.api.importMissingNotice.value.pendingConfirm, true);
    assert.equal(harness.api.importMissingNotice.value.total, 3);
    assert.equal(harness.api.confirmImport(), true);
    assert.equal(harness.appended.length, 1);
    assert.equal(harness.appended[0].cards.length, 3);
    assert.equal(harness.appended[0].cards[0].card_id, 'sv1-001');
    assert.deepEqual(Array.from(harness.appended[0].cards.map(c => c.printingId)), ['tw:sv1-001', 'tw:sv1-001', 'tw:sv1-001']);
    assert.equal(calls.filter(url => url === '/api/deck/validate').length, 2);
});

test('JSON 未解行只在確認後開新分頁，取消不改編輯器', async () => {
    const harness = makeHarness(async (url, opts) => {
        if (url === '/api/deck/validate') return validationPayload(opts);
        throw new Error(`unexpected ${url}`);
    });
    harness.api.importFormat.value = 'json';
    harness.api.importText.value = JSON.stringify({
        schemaVersion: 2, title: '備份', format: 'standard', rulesVersion: 'x',
        lines: [{ printingId: 'tw:sv1-001', qty: 1 }],
        unresolved: [{ name: '未收錄', qty: 2 }],
    });
    await harness.api.startImport();
    assert.equal(harness.opened.length, 0);
    assert.equal(harness.api.importMissingNotice.value.missingCount, 2);
    harness.api.cancelImport();
    assert.equal(harness.opened.length, 0);
});

test('分享碼嚴格六碼，七碼不會發出讀取請求', async () => {
    let requests = 0;
    const harness = makeHarness(async () => { requests++; return response({ success: true }); });
    await harness.api.loadPublicDeck('ABC1234');
    assert.equal(requests, 0);
    assert.match(harness.api.importError.value, /完整六位/);
});

test('Live 零輸出不可複製，輸入輸出統計保留', async () => {
    const harness = makeHarness(async (url, opts) => {
        if (url === '/api/deck/validate') return validationPayload(opts);
        if (url === '/api/tools/convert-live') return response({
            success: true, deck_string: '', not_found: ['甲'],
            resolution_stats: { total_cards: 1, exported_cards: 0, resolved_local: 0, resolved_remote: 0, unresolved: 1 },
        });
        throw new Error(`unexpected ${url}`);
    });
    harness.deck.value.push({ printingId: 'tw:sv1-001', card_id: 'sv1-001', name: '甲', uniqueId: 'u1' });
    await harness.api.openLiveModal();
    assert.equal(harness.api.liveStats.value.total, 1);
    assert.equal(harness.api.liveStats.value.exported, 0);
    assert.equal(harness.api.canCopyLive.value, false);
});

test('換帳戶會取消暫存及輸出狀態', async () => {
    const harness = makeHarness(async () => response([]));
    harness.api.openImportModal();
    harness.api.importError.value = 'old';
    harness.changeSession('session-B');
    // The lightweight Vue mock does not run dependency watches automatically; resetIOSession is the
    // deterministic public boundary used by the account switch handler as well.
    harness.api.resetIOSession();
    assert.equal(harness.api.importError.value, '');
    assert.equal(harness.api.showImportModal.value, false);
});

test('列印圖片失敗會列出缺圖，未確認前不下載', async () => {
    const harness = makeHarness(async (url, opts) => {
        if (url === '/api/deck/validate') return validationPayload(opts);
        throw new Error(`unexpected ${url}`);
    });
    let downloads = 0;
    harness.sandbox.Image = class {
        constructor() { this.naturalWidth = 734; this.naturalHeight = 1024; }
        set src(value) { setTimeout(() => value.includes('bad') ? this.onerror?.() : this.onload?.(), 0); }
        removeAttribute() {}
    };
    harness.sandbox.document = {
        createElement: () => ({ click: () => { downloads++; } }),
    };
    harness.deck.value.push(
        { printingId: 'tw:ok', card_id: 'ok', name: '好卡', image_url: '/ok.png', uniqueId: 'u1' },
        { printingId: 'tw:bad', card_id: 'bad', name: '壞卡', image_url: '/bad.png', uniqueId: 'u2' },
    );
    await harness.api.openPrintModal();
    await harness.api.generateDeckImage('A4');
    assert.equal(harness.api.printMissing.value.length, 1);
    assert.equal(harness.api.printAvailable.value, 1);
    assert.equal(downloads, 0);
});

test('Limitless 沒有日文行時拒絕匯入，而不沿用上一副牌表', async () => {
    const harness = makeHarness(async url => {
        if (url === '/api/limitless-decks/deck-A') return response({
            success: true, deck: { deck_id: 'deck-A' },
            available: { jp: { normal: true }, tw: { normal: true } },
            counts: { jp: { normal: { card_count: 0, card_kinds: 0 } } },
        });
        if (url.includes('/cards?')) return response({ success: true, deck: { deck_id: 'deck-A' }, cards: [] });
        throw new Error(`unexpected ${url}`);
    });
    await harness.api.openLimitlessDeck({ entry_id: 'entry-A', deck_id: 'deck-A', player_name: 'A' });
    assert.equal(harness.api.isLimitlessModeAvailable('normal'), false);
    await harness.api.importLimitlessDeck();
    assert.equal(harness.api.importError.value, ''); // disabled path makes no request and no mutation
    assert.equal(harness.opened.length, 0);
});

test('文字格式及舊重複數量行有歧義時拒絕，逐張殘留 count 則只計一次並列明原因', async () => {
    const {api, opened} = makeHarness(async (url, opts) => {
        assert.equal(url, '/api/deck/validate');
        return validationPayload(opts);
    });
    for (const text of ['4 X ABC 123', '甲 [JP|tw%3Asv1-001] 1張', '甲 [TW|%XX] 1張', '甲 0張', '甲 -1張', '甲 2.5張',
        '[{"card_id":"X","count":4},{"card_id":"X","count":4}]', '{"schemaVersion":2,"lines":[{"printingId":"a","qty":"2"}]}',
        '{"schemaVersion":2,"lines":[],"unresolved":[{"card_id":"a","name":"甲","qty":1}]}']) {
        api.openImportModal(); api.importText.value = text;
        await api.startImport();
        assert.ok(api.importError.value, text);
        assert.equal(api.confirmImport(), false);
    }
    api.openImportModal('json');
    api.importText.value = JSON.stringify([1,2,3].map(i=>({card_id:'tw:sv1-001',count:4,uniqueId:`old${i}`})));
    await api.startImport();
    assert.match(api.importMissingNotice.value.warnings[0], /舊數量 4/);
    assert.equal(api.confirmImport(), true);
    assert.equal(opened.length, 1);
    assert.equal(opened[0].cards.length, 3);
    assert.equal(opened[0].cards.every(c=>!('count' in c) && !c.uniqueId.startsWith('old')),true);
});

test('無卡面或補面中斷仍保留原 ID 待核，精確 ID 不會退回同名搜尋', async () => {
    for (const offline of [true,false]) {
        const calls = [];
        const {api,opened} = makeHarness(async (url,opts) => {
            calls.push(url);
            if (offline) throw Error('offline');
            return validationPayload(opts);
        });
        api.importText.value = '甲 (sv1) 2張\n甲 () 1張';
        await api.startImport();
        assert.deepEqual(calls,['/api/deck/validate','/api/deck/validate']);
        const notice = api.importMissingNotice.value;
        assert.equal(notice.missingCount,1);
        assert.match(notice.warnings.join(' '),offline ? /未能補齊卡面.*未能驗證/ : /卡庫未能確認 2 張/);
        assert.equal(api.confirmImport(),true);
        assert.deepEqual(Array.from(opened[0].cards,c=>c.printingId),['sv1','sv1']);
        assert.equal(opened[0].meta.unresolved[0].name,'甲');
    }
});

test('日碼、分享及驗證的錯誤不能當成空牌、沿用上次暫存或局部提交', async () => {
    let payload;
    const {api,opened} = makeHarness(async () => payload);
    payload = {ok:false,status:502,json:async()=>{ throw Error('html'); }};
    await api.loadJpDeck('A');
    assert.match(api.importError.value,/502/);
    payload = response({success:true,deck:[],missing_cards:[]});
    await api.loadJpDeck('B');
    assert.match(api.importError.value,/沒有可匯入/);
    payload = response({success:true,deck:[{card_id:'x',count:4}],total_count:2});
    await api.loadJpDeck('C');
    assert.match(api.importError.value,/張數不符/);
    payload = response({success:true,deck:[{card_id:'x'}],read_only:true,classification:'ambiguous'});
    await api.loadPublicDeck('old123');
    assert.match(api.importError.value,/ambiguous/);
    payload = response({success:true,faces:{},validation:{structure_ok:false,violations:[{message:'文件損壞'}]}});
    api.openImportModal(); api.importText.value = '甲 [TW|X] 1張';
    await api.startImport();
    assert.match(api.importError.value,/文件損壞/);
    assert.equal(api.confirmImport(),false);
    assert.equal(opened.length,0);
});

test('取消檔案讀取後的新工作不受舊內容影響；換帳戶後的舊確認失效', async () => {
    const {api,changeSession,opened} = makeHarness(async (url,opts) => validationPayload(opts));
    api.openImportModal('json');
    let release;
    const pending = api.startImport({text:()=>new Promise(resolve=>{release=()=>resolve('[{"card_id":"A"}]');})});
    api.cancelImport();
    api.openImportModal('json'); api.importText.value = '[{"card_id":"B"}]';
    await api.startImport();
    release(); await pending;
    assert.equal(api.importMissingNotice.value.lines[0].printingId,'B');
    assert.equal(api.importText.value,'[{"card_id":"B"}]');
    changeSession('session-2');
    assert.equal(api.confirmImport(),false);
    assert.equal(opened.length,0);
    assert.equal(api.showImportModal.value,false);
});

test('Limitless 禁止 joined 行號冒充印刷、舊版重複 count 膨脹、模式或數量不符', async () => {
    let deck;
    const {api,opened} = makeHarness(async (url,opts) => {
        if (url === '/api/limitless-decks/D') return response({success:true,deck:{deck_id:'D'},available:{jp:{normal:true}},counts:{jp:{normal:{card_count:4}}}});
        if (url.includes('/cards?')) return response({success:true,cards:[{count:4,language:'jp'}]});
        if (url.endsWith('/combo')) return response({success:true});
        if (url.endsWith('/import')) return response({success:true,deck,imported_count:4});
        throw Error(`意外請求 ${url} ${opts.method}`);
    });
    await api.openLimitlessDeck('D');
    for (deck of [[{id:101,count:4}],Array(4).fill({id:102,card_id:'x',count:4}),[{card_id:'x',mode:'bling',count:4}],
        [{card_id:'x',count:3}],[{card_id:'x',count:3},{card_id:'y'}]]) {
        await api.importLimitlessDeck();
        assert.ok(api.importError.value);
        assert.equal(api.confirmImport(),false);
    }
    assert.equal(opened.length,0);
});

test('Live 只傳有 ID 的數量行，保留本機未解張數，合併同碼及核對明細', async () => {
    let outbound, badCode = false;
    const {api,tab,deck} = makeHarness(async (url,opts) => {
        if (url === '/api/deck/validate') return validationPayload(opts);
        outbound = JSON.parse(opts.body);
        return response({success:true,deck_string:'3 Card ABC 3\nTotal Cards: 3',resolution_stats:{total_cards:3,exported_cards:3},
            resolved_local:[{card_id:'A',count:2,method:'printing',ptcgl_code:'Card ABC 3'}],
            resolved_remote:[{card_id:'B',count:1,method:'remote',ptcgl_code:badCode?'Other ABC 4':'Card ABC 3'}],unresolved:[]});
    });
    deck.value.push({card_id:'A',name:'甲'},{card_id:'A',name:'甲'},{card_id:'B',name:'乙'});
    tab.meta = {unresolved:[{name:'私人記錄',qty:2}]};
    await api.openLiveModal();
    assert.deepEqual(outbound,{deck:{schemaVersion:2,lines:[{printingId:'A',qty:2},{printingId:'B',qty:1}],unresolved:[]}});
    assert.equal(api.liveStats.value.total,5);
    assert.equal(api.liveStats.value.missing,2);
    assert.match(api.liveNotFound.value[0],/私人記錄 ×2/);
    assert.equal(api.liveMappings.value.length,2);
    assert.equal(api.canCopyLive.value,false);
    api.livePartialConfirmed.value=true;
    assert.equal(api.canCopyLive.value,true);
    badCode=true;
    await api.openLiveModal();
    assert.match(api.outputError.value,/明細不符/);
    assert.equal(api.canCopyLive.value,false);
});

test('唯讀、空草稿及純未解匯出；沒有印刷時不呼叫外部 Live、不下載空白圖', async () => {
    const calls=[];
    const {api,tab} = makeHarness(async (url,opts) => { calls.push(url); return validationPayload(opts); });
    tab.readOnly=true;
    await api.openExportModal();
    assert.match(api.outputError.value,/只可讀取/);
    tab.readOnly=false;
    await api.openExportModal();
    assert.match(api.outputError.value,/空的/);
    tab.meta={unresolved:[{name:'待查',qty:2}]};
    await api.openLiveModal();
    assert.equal(api.canCopyLive.value,false);
    assert.equal(api.liveStats.value.missing,2);
    await api.openPrintModal();
    await api.generateDeckImage('A3');
    await api.confirmPartialImage();
    assert.equal(api.printAvailable.value,0);
    assert.equal(api.printMissing.value[0].qty,2);
    assert.equal(api.outputError.value,'');
    assert.deepEqual(calls,['/api/deck/validate','/api/deck/validate']);
});

test('Live 舊版只回 not_found 時用張數差額；明細錯印刷、純同名或缺張不符不能複製', async () => {
    const old = {success:true,deck_string:'58 Water Energy ABC 2\nTotal Cards: 58', not_found:['甲 (X)'],
        resolution_stats:{total_cards:60,exported_cards:58,unresolved:1}};
    let payload = old;
    const {api,deck} = makeHarness(async (url,opts) => url === '/api/deck/validate' ? validationPayload(opts) : response(payload));
    deck.value.push(...Array.from({length:58},()=>({printingId:'tw:E',name:'水能量'})),{card_id:'X'},{card_id:'X'});
    await api.openLiveModal();
    assert.equal(api.liveStats.value.missing,2);
    assert.equal(api.liveNotFound.value[0],'甲 (X)');
    assert.equal(api.canCopyLive.value,false);
    const correct = {card_id:'E',count:58,method:'printing',ptcgl_code:'Water Energy ABC 2'};
    payload = {...old,resolutions:[correct],unresolved:[{card_id:'X',qty:2}]};
    await api.openLiveModal();
    assert.match(api.liveMappings.value[0],/tw:E ×58/);
    for (const bad of [{resolutions:[{...correct,card_id:'Different'}]}, {resolutions:[{...correct,method:'name_only'}]},
        {unresolved:[{card_id:'X',qty:1}]}]) {
        payload = {...old,...bad};
        await api.openLiveModal();
        api.livePartialConfirmed.value=true;
        assert.equal(api.canCopyLive.value,false);
        assert.match(api.outputError.value,/不可複製/);
    }
});
