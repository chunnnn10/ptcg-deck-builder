'use strict';
// node --test tests/js/deck_sheet.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');
const sources = ['deck_codec', 'io_manager'].map(name => readFileSync(`frontend/js/${name}.js`, 'utf8'));
const ref = value => ({value});
const card = (printingId, card_type, image_url = `/${printingId}.png`) => ({printingId, card_type, name:'同名', image_url});
const tick = () => new Promise(resolve => setImmediate(resolve));

// Shape/identity assertions use a recording context. The browser suite checks real image pixels and downloads.
function setup(cards, meta = {}) {
    const trace = {positions:[], draws:[], labels:[], loads:[], urls:[], released:[], pending:0, maxPending:0};
    const context = {
        scale() {}, createLinearGradient: () => ({addColorStop() {}}), fillRect() {}, beginPath() {}, arc() {},
        moveTo() {}, quadraticCurveTo() {}, fill() {}, save() {}, restore() {}, roundRect() {}, stroke() {},
        translate(x,y) { trace.positions.push([x,y]); },
        drawImage(img,x,y,w,h) { trace.draws.push({src:img.src,x,y,w,h}); },
        measureText: s => ({width:38*s.length, actualBoundingBoxAscent:46, actualBoundingBoxDescent:0}),
        fillText(s) { trace.labels.push(s); },
    };
    const makeCanvas = () => ({
        getContext: () => context,
        toBlob(done, type) {
            trace.size = [this.width, this.height];
            const blob = {type, size:512};
            if (trace.encode) return trace.encode(done, blob);
            done(blob);
        }
    });
    class Image {
        set src(value) {
            this.url = value;
            trace.loads.push(value);
            trace.maxPending = Math.max(trace.maxPending, ++trace.pending);
            const load = () => {
                trace.pending--;
                if (value.includes('bad')) return this.onerror?.();
                [this.naturalWidth, this.naturalHeight] = value.startsWith('blob:') ? (trace.preview || trace.size)
                    : value.includes('wide') ? [810,300] : value.includes('zero') ? [0,100] : [190,330];
                this.onload?.();
            };
            if (value.includes('held')) trace.release = load;
            else queueMicrotask(load);
        }
        get src() { return this.url; }
        removeAttribute() { trace.cancelled = this.url; }
    }
    const tab = {meta};
    const sandbox = vm.createContext({
        Vue: {ref, computed: f => ({get value() { return f(); }}), watch() {}},
        Image, AbortController, clearTimeout, setTimeout, location: new URL('https://sheet.test/'),
        URL: class extends URL {
            static createObjectURL() { const url = 'blob:test' + trace.urls.length; trace.urls.push(url); return url; }
            static revokeObjectURL(url) { trace.released.push(url); }
        },
        document:{createElement(tag) { assert.equal(tag, 'canvas', '不應自動下載'); return makeCanvas(); }},
        fetch: async (url, options) => {
            assert.equal(url, '/api/deck/validate');
            const {content} = JSON.parse(options.body);
            const total_cards = content.lines.concat(content.unresolved).reduce((n,r)=>n+r.qty,0);
            return {ok:true, json:async () => ({success:true, validation:{structure_ok:true, total_cards}})};
        }
    });
    for (const source of sources) vm.runInContext(source, sandbox);
    const api = sandbox.useIOManager(ref(cards), null, ref('草稿 / 版本:一'), {deckSession:{activeDeckTab:ref(tab)}});
    return {api, trace, tab, sheet: () => api.deckSheet.value, generate: () => api.generateDeckImage('sheet')};
}

test('印刷合計、異畫及地區分開；不按名稱或數量排序，含道具、其他語言及未分類', async () => {
    const cards = [card('e','能量'), card('t','Trainer'), card('tw:1','Pokémon',''), card('x','Pokémon Tool'),
        card('jp:1','ポケモン'), card('tw:2','寶可夢'), card('1','Pokemon','/wide.png'), card('tw:2','寶可夢'),
        {...card('u'), card_supertype:'Special Energy'}, {...card('v'), logical_card_key:'trainer::stadium::v'},
        card('w'), card('t','Trainer'), card('t','Trainer')];
    const {api, trace, sheet, generate} = setup(cards);
    const opening = api.openPrintModal();
    await generate(); // 規則核對未完成
    assert.equal(trace.loads.length,0);
    cards[0].image_url = '/bad.png'; cards.length = 1;
    await opening;
    assert.deepEqual(Array.from(sheet().lines, x=>x.printingId), ['tw:1','jp:1','tw:2','t','x','v','e','u','w']);
    assert.equal(sheet().summary, '寶可夢 5 張 · 訓練家 5 張 · 能量 2 張 · 未分類 1 張');
    await generate();
    assert.equal(api.outputError.value, '');
    assert.equal(sheet().filename,'草稿 _ 版本_一_牌表_9款_13張.png');
    assert.deepEqual(trace.labels,['2','1','2','3','1','1','1','1','1']);
    assert.equal(trace.loads.length, 10); // 9 款 + 1 次 PNG 核對
    for (const {src,x,y,w,h} of trace.draws) {
        assert.ok(Math.abs(w/h - (src.includes('wide') ? 810/300 : 190/330)) < 1e-8);
        assert.ok(x >= -1e-8 && y >= -1e-8 && Math.abs(2*x+w-376)<1e-8 && Math.abs(2*y+h-526)<1e-8);
    }
    assert.equal(sheet().url, 'blob:test0');
    const preview = sheet();
    assert.equal(preview.blob.type, 'image/png');
    api.closeOutput();
    assert.equal(preview.blob, null);
    assert.equal(sheet(),null);
    assert.deepEqual(trace.released,trace.urls);
});

test('單款多位數、長表每行九款、最後一行靠左，限流兼保留所有張數', async () => {
    for (const n of [1,10,28,60,271]) {
        const cards = Array.from({length:n},(_,i)=>card(`p${i}`,'Pokemon'));
        cards.push(...Array(120).fill(cards[0]));
        const {api, trace, generate} = setup(cards);
        await api.openPrintModal(); await generate();
        assert.equal(api.outputError.value,'');
        assert.equal(trace.labels.length,n);
        assert.equal(trace.labels[0],'121');
        assert.equal(trace.labels.reduce((s,x)=>s+Number(x),0),cards.length);
        assert.ok(trace.maxPending <= 9);
        const [w,h] = trace.size;
        if (n===28) assert.deepEqual(trace.size,[3840,2160]);
        if (n===1) assert.ok(w<h);
        assert.ok(w*h<15000000 && h<=12288);
        trace.positions.forEach(([x,y],i) => {
            assert.equal(x,trace.positions[0][0] + 384*(i%9));
            assert.equal(y,16+534*Math.floor(i/9));
        });
    }
    const {api,trace,generate} = setup(Array.from({length:1500},(_,i)=>card(String(i),'Trainer')));
    await api.openPrintModal(); await generate();
    assert.match(api.outputError.value,/1500 款/);
    assert.deepEqual(trace.loads,[]);
});

test('未解、外站、待核卡面、無網址、解碼失敗、零尺寸均不輸出，不借用列印的部分確認',async () => {
    const cards = [card('bad','Trainer'),card('ok','Trainer'),card('bad','Trainer'),card('zero','Energy'),
        card('blank','Trainer',' '),card('remote','Trainer','//outside.invalid/a'),{...card('old','Trainer'), catalogMissing:true}];
    const {api,tab,trace,sheet,generate} = setup(cards,{unresolved:[{name:'待核',qty:3}]});
    await api.openPrintModal();
    tab.meta.unresolved[0].qty = 5;
    await generate();
    assert.equal(sheet().unresolved[0].qty,3);
    assert.equal(api.ioOutput.value.total,10);
    assert.deepEqual(trace.loads,[]);
    tab.meta.unresolved=[];
    await api.openPrintModal(); await generate(); await api.confirmPartialImage();
    assert.equal(sheet().missingCount,6);
    assert.deepEqual(Array.from(sheet().missing,x=>[x.printingId,x.qty]),[['bad',2],['blank',1],['remote',1],['old',1],['zero',1]]);
    assert.equal(trace.loads.length,3);
    assert.equal(api.printAvailable.value,0);
    assert.equal(api.printMissing.value.length,0);
    assert.equal(sheet().url,'');
    assert.deepEqual(trace.urls,[]);
});

test('只使用同一印刷提供的後備圖片；裸編號與完整區域編號合計，本機檔名不可越界',async () => {
    const cards = [card('tw:A','Trainer','/bad.png'),card('A','Trainer','/good.png'),
        {...card('jp:jp33','Energy',''),image_file:'jp33.webp'},
        {...card('jp33','Energy',''),image_file:'../outside.png'},
        {...card('B','Trainer','https://remote.invalid/image'),image_file:'B.jpg'}];
    const {api,trace,sheet,generate} = setup(cards);
    await api.openPrintModal(); await generate();
    assert.ok(sheet().url);
    assert.deepEqual(trace.labels,['2','1','2']);
    assert.deepEqual(trace.draws.map(x=>x.src),['https://sheet.test/good.png','/images/B.jpg','/images_jp/jp33.webp']);
    assert.equal(trace.loads.length,5);
});

test('取消載圖、禁止雙擊、編碼期間換工作；舊回呼不可發佈或清掉新快照', async () => {
    const cards = [card('held','Trainer')];
    const {api,trace,generate,sheet} = setup(cards);
    await api.openPrintModal();
    const loading = generate(); await generate();
    assert.equal(trace.loads.length,1);
    api.closeOutput(); await loading;
    assert.match(trace.cancelled,/held/);
    cards[0] = card('ok','Trainer');
    await api.openPrintModal();
    let finish;
    trace.encode = (done, blob) => { finish = () => done(blob); };
    const encoding = generate(); await tick();
    await api.openPrintModal();
    trace.encode = null;
    await generate();
    trace.release(); finish(); await encoding;
    assert.equal(trace.urls.length,1);
    assert.equal(sheet().url,trace.urls[0]);
    assert.deepEqual(trace.released,[]);
    api.resetIOSession();
    assert.deepEqual(trace.released,trace.urls);
    assert.equal(api.generating.value,false);
});

test('編碼例外、空檔、非 PNG 及尺寸不符時撤回下載，重試可恢復',async () => {
    const {api,trace,generate,sheet} = setup([card('A','Trainer')]);
    await api.openPrintModal();
    for (const encode of [()=>{throw Error('taint');}, done=>done(null), done=>done({type:'image/png',size:0}),
        done=>done({type:'image/jpeg',size:42}), null]) {
        trace.preview = [1,1]; trace.encode = encode;
        await generate();
        assert.match(api.outputError.value,/未能產生牌表/);
        assert.equal(api.generating.value,false);
        assert.equal(sheet().url,'');
        assert.deepEqual(trace.released,trace.urls);
    }
    trace.preview = null;
    await generate();
    assert.equal(api.outputError.value,'');
    assert.ok(sheet().url);
});

test('逐張列印不下載待核舊圖或任意外站；零尺寸列缺圖，保留本機檔名及官方卡面',async()=>{
    const official='https://asia.pokemon-card.com/tw/card-img/first.jpg';
    const {api,trace}=setup([{...card('unknown'),catalogMissing:true},card('remote','','https://other.test/card.png'),
        card('zero'),{...card('local','',''),image_file:'local.png'},card('ok','',official)]);
    await api.openPrintModal();await api.generateDeckImage('A4');
    assert.deepEqual(trace.loads,['https://sheet.test/zero.png','/images/local.png',official]);
    assert.equal(api.printAvailable.value,2);
    assert.deepEqual(Array.from(api.printMissing.value,r=>r.printingId),['unknown','remote','zero']);
});
