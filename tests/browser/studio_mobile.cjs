'use strict';
// 從專案根目錄：flock -w 3300 /tmp/ptcg-studio-browser.lock node --test tests/browser/studio_mobile.cjs
// 可選 STUDIO_MOBILE_OUT 指向專屬截圖目錄。只讀取 Vue 啟動狀態，所有編輯經畫面操作。
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { chromium } = require('playwright-core');
const root = join(__dirname, '../../frontend');
const render = file => readFileSync(join(root, 'html', file), 'utf8')
    .replace(/{%\s*include\s+['"]([^'"]+)['"]\s*%}/g, (_, partial) => render(partial));
const index = render('index.html');
const origin = 'https://studio-mobile.example.invalid';
const out = process.env.STUDIO_MOBILE_OUT;
const cards = Array.from({ length: 6 }, (_, i) => ({
    printingId: `MOB${i+1}`, card_id: `MOB${i+1}`, name: '霧港航標', card_type: 'Trainer', sub_type: 'Item',
    language: 'tw', set_code: 'FOG', set_number: `00${i+1}`, image_url: `/art/${i+1}.svg`
}));
const face = id => cards.find(c => c.printingId === id);
const art = n => `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="448">
    <rect width="320" height="448" rx="18" fill="hsl(${170+n*19},55%,28%)"/>
    <path fill="#c3f5ef" d="M20 80L160 135L300 80V180L160 135L20 180Z"/>
    <path fill="#ffc961" d="M122 290L150 115H170L198 290Z"/>
    <path d="M0 300Q80 275 160 300T320 300M0 330Q80 305 160 330T320 330" stroke="#85d2f0" fill="none" stroke-width="8"/>
    <text x="24" y="404" font-size="28" fill="white">FOG / 00${n}</text></svg>`;

// 真實靜態資源（保留 index 的 Vue SRI），只合成圖像及這幾條旅程的訪客 API。
async function serve(route, errors, calls) {
    const req = route.request(), url = new URL(req.url()), f = url.pathname;
    const key = `${req.method()} ${f}`;
    const json = data => route.fulfill({ json: data });
    const svg = body => route.fulfill({ contentType: 'image/svg+xml', body });
    if (url.origin === origin) {
        if (f === '/') return route.fulfill({ body: index, contentType: 'text/html; charset=utf-8' });
        if (f === '/favicon.ico') return route.fulfill({ status: 204 });
        if (f.startsWith('/static/')) {
            const path = f.startsWith('/static/js/vendor/vue-') && process.env.VUE_JS ? process.env.VUE_JS : join(root, f.slice(8));
            return route.fulfill({ path });
        }
        const image = cards.find(c => c.image_url === f);
        if (image) return svg(art(Number(image.set_number)));
        calls.push(key + url.search);
        if (key === 'GET /api/auth/user') return json({ is_authenticated: false, user: null });
        if (key === 'GET /api/search') return json(cards.filter(c => c.name.includes(url.searchParams.get('q'))));
        if (key === 'POST /api/cards/batch') return json(req.postDataJSON().ids.map(face).filter(Boolean)
            .map(c => ({ ...c, description: '在霧中點亮信號，記下航道。' })));
        if (key.startsWith('GET /api/card/variants/') && face(f.split('/').at(-1))) {
            return json({ variants: cards.map(c => ({ ...c, same_rules: true })) });
        }
        if (key === 'POST /api/deck/validate') {
            const { content, include_faces } = req.postDataJSON();
            const rows = include_faces ? content : [...content.lines, ...(content.unresolved || [])];
            const total = rows.reduce((n, row) => n + row.qty, 0);
            const validation = { structure_ok: true, total_cards: total, ok: total === 60, warnings: [], unverified_cards: [],
                violations: total === 60 ? [] : [{ code: 'deck_size', total, expected: 60 }] };
            const faces = include_faces ? Object.fromEntries(rows.map(r => [r.printingId, face(r.printingId)])) : undefined;
            return json({ success: true, validation, faces });
        }
    }
    errors.push(`未預期要求：${req.method()} ${req.url()}`);
    return route.abort();
}

let browser;
before(async () => {
    browser = await chromium.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome',
        args: ['--no-sandbox', '--disable-dev-shm-usage', '--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    console.log('Chrome', browser.version());
});
after(() => browser?.close());
const button = (scope, name) => scope.getByRole('button', { name, exact: true });
const shot = async (p, name) => { if (out) await p.screenshot({ path: join(out, `${name}.png`) }); };
async function mount(t, width, height) {
    const ctx = await browser.newContext({ viewport: { width, height }, isMobile: true, hasTouch: true, serviceWorkers: 'block' });
    const p = await ctx.newPage(), errors = [], calls = [];
    p.setDefaultTimeout(15000);
    p.on('pageerror', e => errors.push(e.message));
    t.after(async () => {
        if (!t.passed || errors.length) {
            t.diagnostic(JSON.stringify({ calls, errors, active: await p.evaluate(() => document.activeElement?.outerHTML.slice(0, 260)) }));
            await shot(p, `failure-${width}`);
        }
        await ctx.close();
        assert.deepEqual(errors, []);
    });
    await ctx.route('**/*', route => serve(route, errors, calls).catch(e => {
        errors.push(String(e));
        return route.abort().catch(() => {});
    }));
    await p.goto(origin);
    await p.waitForFunction(() => {
        const vm = document.querySelector('#app')?.__vue_app__?._container?._vnode?.component?.proxy;
        return vm?.authGeneration && !vm.authError && !vm.workspaceLoading && !!vm.activeDeckTab;
    });
    await p.evaluate(() => document.fonts.ready);
    assert.deepEqual(await p.evaluate(() => [...document.querySelectorAll('link[rel=stylesheet]')].filter(l => !l.sheet).map(l => l.href)), []);
    return p;
}

// 等候瀏覽器完成重排；不把有意可捲動的分頁列或文字欄當作整頁溢出。
async function fits(p, regions, width, height) {
    if (width) await p.setViewportSize({ width, height });
    const issues = await p.evaluate(async extra => {
        await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
        await Promise.all(document.getAnimations().filter(a => a.effect.getTiming().iterations !== Infinity)
            .map(a => a.finished.catch(() => {})));
        const nodes = document.querySelectorAll(`html, body, #app, .topbar, .tool-rail, [data-layer], .modal-panel, ${extra}`);
        return [...nodes].filter(el => {
            const r = el.getBoundingClientRect();
            const clips = el === document.documentElement || getComputedStyle(el).overflowX !== 'visible';
            return r.width && (r.left < -1 || r.right > visualViewport.width + 1 || (clips && el.scrollWidth > el.clientWidth + 1) ||
                (el.matches('.modal-panel,.tool-rail,.topbar') && (r.top < -1 || r.bottom > visualViewport.height + 1)));
        }).map(el => [el.id || el.className || el.tagName, el.getBoundingClientRect().toJSON(), el.scrollWidth]);
    }, regions);
    assert.deepEqual(issues, [], `${JSON.stringify(p.viewportSize())} 越界：${JSON.stringify(issues)}`);
}

// 在任何會自動捲動的 Playwright 動作之前驗證焦點及命中，避免「有焦點但藏在捲軸外」假通過。
async function reachable(loc, focus = false) {
    await loc.waitFor();
    const state = await loc.evaluate(el => {
        const rect = el.getBoundingClientRect(), x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
        const top = document.elementFromPoint(x, y);
        const pane = el.closest('#card-results,.transfer-body,.deck-scroll,.tool-index');
        return { focused: el === document.activeElement, hit: el.contains(top), target: el.getAttribute('aria-label') || el.id || el.innerText,
            rect: rect.toJSON(), viewport: [innerWidth, innerHeight], pane: pane?.getBoundingClientRect().toJSON(), scroll: pane?.scrollTop,
            actual: top?.outerHTML.slice(0, 100), active: document.activeElement?.outerHTML.slice(0, 120) };
    });
    if (focus) assert.ok(state.focused, `焦點錯位：${JSON.stringify(state)}`);
    assert.ok(state.hit, `中心受遮擋或在畫面外：${JSON.stringify(state)}`);
}
const focused = loc => reachable(loc, true);
async function search(p, height) {
    await button(p.locator('.tool-rail'), '卡牌庫').tap();
    const field = p.locator('#card-search');
    await field.tap();
    const original = p.viewportSize();
    if (height) await fits(p, '.library,.search-box', original.width, height);
    await focused(field);
    await p.keyboard.insertText('霧港');
    await p.keyboard.press('Enter');
    await p.locator('.result-tile').last().waitFor();
    if (height) await p.setViewportSize(original);
    await fits(p, '.library,.search-box,#card-results');
}

test('320：工具搜尋 → 設定配色及鍵盤循環 → 橫向工具清單及關閉', async t => {
    const p = await mount(t, 320, 640), more = p.locator('#show-tools');
    const settings = p.locator('.studio-settings'), close = button(settings, '關閉');
    const bar = () => p.locator('.topbar').evaluate(el => getComputedStyle(el).backgroundColor);
    const amber = await bar();
    await more.tap();
    await p.locator('#find-tool').tap();
    await fits(p, '.tool-filter,.tool-index', 320, 330);
    await p.keyboard.insertText('設定');
    await p.keyboard.press('ArrowDown');
    await focused(button(p.locator('#hub-tools'), '個人設定'));
    await p.keyboard.press('Enter');
    await close.waitFor();
    await fits(p, '.settings-tabs,.settings-content,.settings-footer', 320, 640);
    await focused(close);
    await p.keyboard.press('Shift+Tab');
    await focused(button(settings, '完成'));
    await p.keyboard.press('Tab');
    await focused(close);
    assert.ok(await settings.getByRole('radio', { name: '琥珀' }).isChecked());
    await settings.getByRole('radio', { name: '藍色' }).tap();
    assert.notEqual(await bar(), amber);
    await fits(p, '.settings-content,.settings-footer');
    await shot(p, '320-blue');
    await p.keyboard.press('Escape');
    await focused(more);
    await p.keyboard.press('Enter');
    const tools = p.locator('#hub-tools');
    await tools.waitFor();
    await fits(p, '.tool-filter,.tool-index', 640, 320);
    assert.doesNotMatch(await tools.innerText(), /安裝|離線|私人部署/);
    const shortcut = button(tools, '快捷鍵');
    await shortcut.scrollIntoViewIfNeeded();
    await reachable(shortcut);
    await shot(p, '640-tools');
    await p.keyboard.press('Escape');
    await focused(more);
});

test('360：工作區新增本機草稿 → 短屏搜尋 → 詳情選另一印刷 → 畫布再開及復原', async t => {
    const p = await mount(t, 360, 760);
    await button(p.locator('.tool-rail'), '工作區').tap();
    await fits(p, '.ws-space,.ws-views,.ws-actions');
    await button(p.locator('.ws-tools'), '新增本機草稿').tap();
    const form = p.locator('.ws-file-layer');
    await form.getByRole('textbox').fill('夜航練習');
    await button(form, '建立草稿').tap();
    await p.getByRole('heading', { name: '夜航練習', exact: true }).waitFor();
    await search(p, 356);
    const result = button(p, '查看 霧港航標 FOG 001'), detail = p.locator('.print-dialog');
    await result.tap();
    const other = detail.locator('.variants button').filter({ hasText: 'MOB2' });
    await other.tap();
    await detail.locator('[aria-pressed=true]').filter({ hasText: 'MOB2' }).waitFor();
    await fits(p, '.print-details,.print-actions,.variants');
    await reachable(button(detail, '加入牌組'));
    await shot(p, '360-detail');
    await button(detail, '加入牌組').tap();
    await focused(result);
    const deck = p.locator('.mobile-canvas');
    assert.equal(await deck.locator('small').innerText(), '1');
    await deck.tap();
    await fits(p, '.deck-studio,.deck-heading,.deck-metrics,.canvas-tools');
    const card = p.locator('.tile-open[aria-label*="MOB2"]');
    assert.equal(await p.locator('.deck-title h2').innerText(), '夜航練習');
    await card.tap();
    await detail.locator('.variants button[aria-pressed=true]').filter({ hasText: 'MOB2' }).waitFor();
    await reachable(button(detail, '再加一張'));
    await p.keyboard.press('Escape');
    await focused(card);
    await shot(p, '360-canvas');
    await p.locator('.history-tools [title="復原"]').tap();
    assert.equal(await p.locator('.count-display strong').innerText(), '0');
});

test('橫向 640×320 → 直向 320×640：詳情 Esc 後，原搜尋按鈕的焦點須在可見結果內', async t => {
    const p = await mount(t, 640, 320);
    await search(p);
    const opener = button(p, '查看 霧港航標 FOG 005'); // 橫向第一行，直向重排至第三行
    await opener.scrollIntoViewIfNeeded();
    await shot(p, '640-search');
    await opener.tap();
    await p.locator('.variants button[aria-pressed=true]').filter({ hasText: 'MOB5' }).waitFor();
    await fits(p, '.print-details,.print-actions', 320, 640);
    await p.keyboard.press('Tab');
    await focused(button(p.locator('.print-dialog'), '關閉'));
    await shot(p, '320-rotated');
    await p.keyboard.press('Escape');
    await p.locator('.print-dialog').waitFor({ state: 'hidden' });
    await fits(p, '#card-results');
    assert.equal(await p.locator('#card-search').inputValue(), '霧港');
    await focused(opener);
});

test('390：已有卡牌時由工具匯入 → 短屏預覽 → 返回修改、Esc 取消，保留搜尋及原稿', async t => {
    const p = await mount(t, 390, 844);
    await search(p);
    await button(p.locator('.result-tile').first(), '加入一張 霧港航標').tap();
    const more = p.locator('#show-tools'), form = p.locator('.transfer'), text = form.getByLabel('牌表內容');
    await more.tap();
    await button(p.locator('#hub-tools'), '匯入牌組').tap();
    await text.waitFor();
    await fits(p, '.transfer-body,.transfer-actions', 390, 348);
    await text.tap();
    await focused(text);
    const row = '霧港航標 [TW|MOB3] 2張';
    await p.keyboard.insertText(row);
    const preview = button(form, '預覽匯入');
    await reachable(preview);
    await preview.tap();
    await reachable(button(form, '確認匯入'));
    await focused(form.locator('#io-import-title'));
    assert.match(await form.locator('.transfer-lines').innerText(), /MOB3/);
    assert.equal(await form.locator('.transfer-totals dd').first().innerText(), '2 張');
    await fits(p, '.transfer-body,.transfer-actions');
    await shot(p, '390-import-review');
    const back = button(form, '返回修改');
    await reachable(back);
    await back.tap();
    assert.equal(await text.inputValue(), row);
    await text.tap();
    await focused(text);
    await p.keyboard.press('Escape');
    await form.waitFor({ state: 'hidden' });
    await fits(p, '.library,#card-results', 390, 844);
    await focused(more);
    assert.equal(await p.locator('#card-search').inputValue(), '霧港');
    await p.locator('.mobile-canvas').tap();
    assert.equal(await p.locator('.deck-tab').count(), 1);
    assert.equal(await p.locator('.count-display strong').innerText(), '1');
    assert.match(await p.locator('.tile-open').getAttribute('aria-label'), /MOB1/);
});
