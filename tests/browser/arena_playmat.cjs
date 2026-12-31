'use strict';

// ARENA_URL=<server origin> [CHROME_BIN=<executable>] node tests/browser/arena_playmat.cjs
// Requires playwright-core (local or via NODE_PATH) and an already running /battle.
const assert = require('node:assert/strict');
const { before, after, test } = require('node:test');
const { chromium } = require('playwright-core');
const { show7_29, beforeAttack } = require('./arena_steps.json');

assert.ok(process.env.ARENA_URL, 'Set ARENA_URL to the running Battle Arena server');
const baseURL = new URL(process.env.ARENA_URL).origin;
const matches = '/api/battle/matches';
const desktop = { width: 1536, height: 960 };
const portrait = { width: 390, height: 844 };
const landscape = { width: 844, height: 390 };
const active = '.player-field .active-slot';
const eligibleBench = '.player-field .bench-slot.target-eligible';
let browser;

before(async () => {
    browser = await chromium.launch(process.env.CHROME_BIN
        ? { executablePath: process.env.CHROME_BIN } : { channel: 'chrome' });
});
after(async () => browser?.close());

async function readMatch(response, step) {
    if (!response.ok()) {
        throw new Error(`${step}: HTTP ${response.status()} ${(await response.text()).slice(0, 500)}`);
    }
    return response.json();
}

// The server can return 200 even when render() throws. Wait for the client's
// run() to finish, and check the alert BEFORE the next click can clear it.
async function clickForMatch(page, button, path, method = 'POST') {
    const [response] = await Promise.all([
        page.waitForResponse(r => r.url() === baseURL + path && r.request().method() === method),
        button.click(),
    ]);
    const data = await readMatch(response, `${method} ${path}`);
    await page.locator('body[aria-busy="true"]').waitFor({ state: 'detached' });
    const alerts = await page.locator('#notice:visible, #modal-error:visible')
        .evaluateAll(nodes => nodes.map(n => `#${n.id}: ${n.textContent}`));
    assert.equal(alerts.length, 0, `第 ${data.view.turn_number} 回合 ${alerts.join('; ')}`);
    return { data, body: response.request().postDataJSON() };
}

async function action(page, match, button, type) {
    const { data, body } = await clickForMatch(page, button, `${matches}/${match.match_id}/actions`);
    assert.equal(body.command.type, type);
    assert.equal(body.version, match.view.version);
    assert.equal(body.auto_step_bot, true);
    assert.ok(data.view.version > match.view.version, `${type} did not advance the match`);
    return data;
}

async function replay(t, steps) {
    const page = await browser.newPage({ baseURL, viewport: desktop, serviceWorkers: 'block' });
    page.setDefaultTimeout(10_000);
    let firstError;
    function report(error) {
        firstError ??= error;
        t.diagnostic(error.stack || error.message);
    }
    page.on('pageerror', report);
    page.on('console', message => {
        if (message.type() !== 'error') return;
        const { url, lineNumber } = message.location();
        report(new Error(`console.error at ${url}:${lineNumber + 1}: ${message.text()}`));
    });
    t.after(async () => {
        await page.close();
        if (firstError) throw firstError;
    });
    await page.route(url => url.origin !== baseURL, route => route.abort());
    await page.goto('/battle');
    if (firstError) throw firstError;
    await page.locator('#start:enabled, #notice:visible').first().waitFor();
    assert.equal(await page.locator('#notice').isVisible(), false, await page.locator('#notice').innerText());
    await page.locator('#seat-body-1 .deck-choice-card').filter({ hasText: '水君V' }).click();
    await page.locator('#seat-body-2 .deck-choice-card').filter({ hasText: '噴火龍ex' }).click();
    await page.selectOption('#first-player', 'P1');
    await page.selectOption('#lobby-speed', 'instant');
    await page.fill('#seed', '7');
    const { data, body } = await clickForMatch(page, page.locator('#start'), matches);
    assert.deepEqual(body, {
        mode: 'pve', deck1: { demo_id: 'water' }, deck2: { demo_id: 'fire' },
        first_player: 'P1', seed: 7, auto_step_bot: true,
    });
    await page.locator('#modal[open] #close').click();

    // Only fast-forward the setup. Bot turns can advance the version by more than one.
    const path = `${matches}/${data.match_id}`;
    let version = data.view.version;
    for (const [i, command] of steps.entries()) {
        const response = await page.request.post(`${path}/actions`, {
            data: { player_id: 'P1', auto_step_bot: true, version, command },
        });
        const next = await readMatch(response, `Replay ${i + 1}/${steps.length} v${version} ${command.type}`);
        version = next.view.version;
        await response.dispose();
    }
    const { data: match } = await clickForMatch(page, page.locator('#refresh'), `${path}?viewer=P1`, 'GET');
    assert.equal(match.view.version, version);
    assert.equal(match.view.turn_number, 5);
    assert.equal(match.view.active_player, 'P1');
    assert.equal(match.view.players.P1.active.card.name, '水君V');
    assert.equal(await page.locator(active).getAttribute('data-instance-id'), match.view.players.P1.active.instance_id);
    return { page, match };
}

async function openSuicune(page) {
    await page.locator(active).click();
    await page.locator('#side-dock[open] #inspector-content h3').filter({ hasText: '水君V' }).waitFor();
}

async function closeDrawer(page, via = 'button') {
    if (via === 'Escape') await page.keyboard.press('Escape');
    else await page.locator('#side-dock[open] #close-drawer').click();
    await page.locator('#side-dock').waitFor({ state: 'hidden' });
    assert.equal(await page.locator('#side-dock').getAttribute('open'), null, `Drawer still open after ${via}`);
}

// Compare IDs, not names: the bench includes two copies of the same Pokémon.
async function checkTargets(page, selector, expectedIds) {
    assert.ok(expectedIds.length, `No legal targets for ${selector}`);
    const targets = page.locator(`${selector}:visible:enabled`);
    const ids = await targets.evaluateAll(slots => slots.map(slot => slot.dataset.instanceId));
    assert.deepEqual(ids.sort(), [...expectedIds].sort(), `Wrong legal targets: ${selector}`);
    assert.equal(await page.locator('.target-eligible').count(), ids.length, 'Extra targets outside the legal set');
    return targets;
}

async function attachEnergy(page, match) {
    const player = match.view.players.P1;
    const energy = page.locator('#hand .hand-item').filter({ hasText: '貼能' }).first();
    const cardId = await energy.getAttribute('data-instance-id');
    await energy.click();
    const legal = match.legal_actions.filter(a => a.type === 'ATTACH_ENERGY' && a.card_id === cardId);
    await checkTargets(page, '.player-field .target-eligible', legal.map(a => a.target_id));
    const target = page.locator(`${active}.target-eligible`);
    const next = await action(page, match, target, 'ATTACH_ENERGY');
    const updated = next.view.players.P1;
    assert.equal(updated.energy_attached_this_turn, true);
    assert.equal(updated.hand.length, player.hand.length - 1);
    assert.equal(updated.active.instance_id, player.active.instance_id);
    assert.ok(!updated.hand.some(c => c.instance_id === cardId), 'Selected energy is still in hand');
    assert.ok(updated.active.attached_energy.some(c => c.instance_id === cardId), 'Wrong energy attached');
    assert.equal(await page.locator('#hand .hand-item').count(), updated.hand.length);
    assert.equal(await page.locator('.player-field .target-eligible').count(), 0);
    return next;
}

test('seed 7: pin 水君V → attack → KO → promote on the playmat → play on turn 7', async t => {
    const { page, match } = await replay(t, [...show7_29, ...beforeAttack]);
    const moves = match.legal_actions.filter(a => a.type === 'DECLARE_ATTACK');
    assert.equal(moves.length, 1);
    const moveName = match.view.players.P1.active.card.attacks[moves[0].attack_index].name;
    const inspector = page.locator('#inspector-content');
    await openSuicune(page);
    await inspector.locator('.attack-btn:enabled').filter({ hasText: moveName }).waitFor();
    await closeDrawer(page);

    const attack = page.locator('#action-dock .attack-btn:enabled');
    assert.equal(await attack.count(), 1, 'Expected just one usable attack');
    const ko = await action(page, match, attack, 'DECLARE_ATTACK');
    assert.equal(ko.view.turn_number, 6);
    assert.ok(ko.events.some(e => e.type === 'KNOCK_OUT' && e.card_name === '水君V'));
    assert.equal(ko.view.players.P1.active, null);
    const prompt = ko.view.pending_prompt;
    assert.equal(prompt?.prompt_type, 'CHOOSE_PROMOTION');
    assert.equal(prompt.player_id, 'P1');
    assert.equal(await page.locator('#modal[open], #side-dock[open]').count(), 0, 'Promotion opened a dialog');
    // The drawer is closed: a visibility check would miss stale commands in its DOM.
    assert.equal(await inspector.locator('.attack-btn').count(), 0, 'Attack button survived KO');
    assert.ok(!(await inspector.textContent()).includes(moveName), `Stale 水君V attack after KO: ${moveName}`);
    const targets = await checkTargets(page, eligibleBench, prompt.options.map(o => o.id));
    const replacement = targets.first();
    const id = await replacement.getAttribute('data-instance-id');

    const next = await action(page, ko, replacement, 'RESPOND_PROMPT');
    assert.equal(next.view.players.P1.active.instance_id, id);
    assert.equal(next.view.pending_prompt, null);
    assert.equal(next.view.turn_number, 7);
    assert.equal(next.view.active_player, 'P1');
    assert.equal(await page.locator(active).getAttribute('data-instance-id'), id);
    assert.equal(await page.locator('.target-eligible').count(), 0, 'Promotion highlights survived the switch');
    await attachEnergy(page, next);
});

async function checkLayout(page, issues, viewport) {
    await page.mouse.move(0, 0);
    await page.setViewportSize(viewport);
    // Measure before Playwright can scroll an off-screen card into view. A rail
    // may scroll internally, but the tray itself must fit at the top of the page.
    const { pageWidth, clientWidth } = await page.evaluate(async () => {
        await document.fonts.ready;
        window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
        const root = document.documentElement;
        return { pageWidth: Math.max(root.scrollWidth, document.body.scrollWidth), clientWidth: root.clientWidth };
    });
    const box = await page.locator('#hand .hand-tray').boundingBox();
    const { width, height } = viewport;
    if (pageWidth > clientWidth) {
        issues.push(`${width}×${height}: horizontal overflow (${pageWidth}px > ${clientWidth}px)`);
    }
    if (!box || box.width <= 0 || box.height <= 0 || box.x < -1 || box.y < -1 ||
        box.x + box.width > width + 1 || box.y + box.height > height + 1) {
        issues.push(`${width}×${height}: hand outside viewport: ${JSON.stringify(box)}`);
    }
}

test('seed 7 step 29: attach energy → log → portrait and landscape drawers', async t => {
    const { page, match } = await replay(t, show7_29);
    const issues = [];
    assert.equal(match.view.players.P1.hand.length, 6);
    await checkLayout(page, issues, desktop);
    const next = await attachEnergy(page, match);
    const event = next.events.find(e => e.type === 'ATTACH_ENERGY');
    assert.ok(event, 'Missing energy attachment event');
    await page.locator('#mobile-inspector-btn').click();
    const entry = page.locator('#side-dock[open] #log').getByText(event.text_zh, { exact: true });
    await entry.waitFor();
    await closeDrawer(page);

    await checkLayout(page, issues, portrait);
    await openSuicune(page);
    await page.locator('#tab-log').click();
    await entry.waitFor();
    await closeDrawer(page, 'Escape');

    await checkLayout(page, issues, landscape);
    await openSuicune(page);
    await closeDrawer(page);
    assert.deepEqual(issues, [], 'Playmat layout errors');
});
