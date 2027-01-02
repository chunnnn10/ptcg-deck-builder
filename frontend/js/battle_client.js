// Battle Arena: commands and prompts are capabilities from the current server projection.
import { $, action, button, el, handActions, options } from './pctgweb/adapter.js';
import { buildDeckSpec, currentMode, initLobby } from './pctgweb/lobby.js';
import { icon } from './pctgweb/icons.js';
import { enableAudio, play } from './pctgweb/sound.js';
import { playEvents, positions, stopEffects, toss } from './pctgweb/effects.js';
import { renderStage } from './pctgweb/stage_render.js';
import { closeDrawer, showLog, zoom } from './pctgweb/zoom.js';
import { clearPrompt, promptCards, selectionFor } from './pctgweb/prompt_bridge.js';

const API = '/api/battle';
const SPEED_KEY = 'ptcg_battle_ai_speed';
const SPEED_MS = { normal: 720, fast: 250, instant: 0 };
const PROMPTS = {
    CHOOSE_INITIAL_ACTIVE: '選擇起始戰鬥寶可夢',
    CHOOSE_INITIAL_BENCH: '選擇起始備戰寶可夢',
    CHOOSE_MULLIGAN_DRAW: '選擇額外抽牌張數',
    CHOOSE_PROMOTION: '選擇新的戰鬥寶可夢',
    CHOOSE_CARDS: '選擇卡牌',
    CHOOSE_POKEMON_TARGET: '選擇目標寶可夢',
    CHOOSE_ENERGY_DISCARD: '選擇要丟棄的能量',
    CHOOSE_OPTION: '選擇一個選項',
};

const MODE_TITLES = {
    pve: '單人 PvE（對戰 AI）',
    hotseat: '本地雙人自測（Hotseat）',
    bot_vs_bot: 'AI 觀戰演示',
    solo_practice: '起手與展開練習',
};

function loadSpeed() {
    try {
        const saved = window.localStorage.getItem(SPEED_KEY);
        if (saved && saved in SPEED_MS) return saved;
    } catch {
        // ignore storage errors
    }
    return 'normal';
}

function saveSpeed(val) {
    if (!(val in SPEED_MS)) return;
    aiSpeed = val;
    try { window.localStorage.setItem(SPEED_KEY, val); } catch { /* ignore */ }
    if ($('lobby-speed')) $('lobby-speed').value = val;
    for (const btn of document.querySelectorAll('#speed-control button')) {
        btn.setAttribute('aria-pressed', String(btn.dataset.speed === val));
    }
}

let login = new AbortController();
async function request(url, body) {
    // initLobby separately handles a login change during its three startup reads.
    const scoped = url.startsWith(`${API}/matches`) || url.startsWith('/api/deck/') || body !== undefined;
    const signal = scoped ? login.signal : undefined;
    let response, data;
    try {
        response = await fetch(url, body === undefined ? { cache: 'no-store', signal } : {
            signal,
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        data = await response.json();
    } catch {
        throw new Error('未能讀取伺服器回應，請檢查連線並重新整理。');
    }
    if (signal?.aborted) throw new Error('登入狀態已變更。');
    if (!response.ok) {
        if (url.startsWith('/api/deck/')) {
            throw new Error('未能載入組牌器牌組，請檢查分享碼及存取權限。');
        }
        const details = data.errors?.filter((e) => e.field)
            .map((e) => `${e.field === 'deck1' ? 'P1' : 'P2'}：${e.message}`);
        const err = new Error(details?.length ? details.join('\n') : (data.error || '無法完成操作。'));
        throw Object.assign(err, { status: response.status, code: data.code });
    }
    return data;
}

async function verifyReplayData(file, output) {
    const replay = file?.replay ?? file;
    const result = await request(`${API}/replays/verify`, {
        replay,
        expected_state_hash: file?.state_hash,
    });
    output.textContent = result.ok && result.verified_hash_match
        ? `驗證通過 · ${result.turn_number} 回合 · ${result.command_count} 個操作 · 狀態雜湊一致`
        : '驗證失敗：對局狀態雜湊不符。';
}

$('verify').onclick = () => {
    if (!match) return;
    run(async () => verifyReplayData(await request(`${matchUrl()}/replay`), $('verification')));
};

$('export').onclick = () => {
    if (!match) return;
    run(async () => {
        const data = await request(`${matchUrl()}/replay`);
        const blob = new Blob([JSON.stringify(data.replay, null, 2)], { type: 'application/json' });
        const link = el('a');
        link.href = URL.createObjectURL(blob);
        link.download = `battle-${match.match_id}.json`;
        link.click();
        window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    });
};

$('load-replay').onclick = () => $('replay-file').click();
$('replay-file').onchange = (event) => run(async () => {
    const scope = login;
    const file = event.target.files[0];
    event.target.value = '';
    $('file-result').textContent = '';
    if (!file) return;
    let data;
    try { data = JSON.parse(await file.text()); } catch { throw new Error('請選擇有效的重播 JSON 檔案。'); }
    if (scope === login) await verifyReplayData(data, $('file-result'));
});

let match, ui, lastSetup, botTimer;
let busy = false, playing = false, aiSpeed = loadSpeed();
const matchUrl = () => `${API}/matches/${match.match_id}`;
const autoStep = mode => ['pve', 'solo_practice'].includes(mode) && aiSpeed === 'instant';
const viewer = () => match.viewer_player_id || 'spectator';
const readView = (pid = viewer()) => request(`${matchUrl()}?viewer=${pid}`);
function showLobby() {
    pause();
    stopEffects();
    clearPrompt();
    if ($('settings').open) $('settings').close();
    closeDrawer();
    $('notice').hidden = $('modal-error').hidden = true;
    $('stage').hidden = true;
    $('lobby').hidden = false;
    $('resume').hidden = !match;
}
function forgetPreviousLogin() {
    const hadSession = !!(match || lastSetup);
    login.abort();
    login = new AbortController();
    match = ui = lastSetup = null;
    showLobby();
    $('redeal-btn').hidden = true;
    // Hiding the stage alone leaves the previous hand, prompts and callbacks in the DOM.
    for (const id of ['plane', 'tags', 'profiles', 'opponent-hand', 'hint', 'turn-banner', 'resources',
        'action-dock', 'ai-bubble', 'announcer', 'toast', 'verification', 'file-result', 'modal-error']) {
        $(id).replaceChildren();
    }
    $('hand').firstElementChild.replaceChildren();
    $('notice').replaceChildren();
    if (hadSession) {
        $('notice').textContent = '登入狀態已變更，請重新選擇牌組。';
        $('notice').hidden = false;
    }
}
function showExpiredNotice(message) {
    pause();
    stopEffects();
    clearPrompt();
    if ($('settings').open) $('settings').close();
    closeDrawer();
    match = null;
    ui = null;
    $('resume').hidden = true;
    $('modal-error').hidden = true;
    const notice = $('notice');
    notice.replaceChildren(el('span', 'notice-text', message || '對局不存在或已過期，請開始新對局。'));
    const actions = el('div', 'notice-actions');
    if (lastSetup) {
        actions.append(button('重新開始對局', () => startNewMatch(true), 'btn primary'));
    }
    actions.append(button('返回大廳', showLobby, 'btn'));
    notice.append(actions);
    notice.hidden = false;
}
async function run(task) {
    if (busy) return;
    const scope = login;
    busy = true;
    document.body.setAttribute('aria-busy', 'true');
    $('notice').hidden = $('modal-error').hidden = true;
    try {
        await task();
    } catch (error) {
        if (scope !== login) return;
        if (error.status === 404 && error.code === 'not_found') {
            showExpiredNotice(error.message);
        } else {
            const alert = $($('modal').open ? 'modal-error' : 'notice');
            if ($('settings').open) $('settings').close();
            closeDrawer();
            alert.replaceChildren(error.message);
            alert.hidden = false;
            pause();
        }
    } finally {
        busy = false;
        document.body.removeAttribute('aria-busy');
    }
}
function submit(command) {
    if (!command || busy || !match) return;
    if (command.type === 'RESPOND_PROMPT') {
        if (command.prompt_id !== action(match, 'RESPOND_PROMPT')?.prompt_id) return;
    } else if (!match.legal_actions.includes(command)) return;
    clearTimeout(botTimer);
    return run(async () => {
        let next;
        try {
            next = await request(`${matchUrl()}/actions`, {
                version: match.view.version, player_id: match.viewer_player_id,
                command, auto_step_bot: autoStep(match.mode),
            });
        } catch (err) {
            // Never replay a command against a changed board or prompt.
            if (err.status !== 409 || err.code !== 'stale_version') throw err;
            render(await readView());
            return;
        }
        render(next, { command });
    });
}
function inspect(card, mon, playHand) { zoom({ card, mon, match, submit, playHand }); }
function log() { showLog(match.view); }
function controls(data) {
    const q = action(data, 'RESPOND_PROMPT');
    const onBoard = q && ['CHOOSE_PROMOTION', 'CHOOSE_POKEMON_TARGET'].includes(q.prompt_type);
    const pick = onBoard && selectionFor(q);
    const respond = selection => submit({ type: 'RESPOND_PROMPT', prompt_id: q.prompt_id, selection });
    let selected = null;
    function openSearch() {
        if (!q || onBoard || data !== match) return false;
        promptCards(q, data.view.players[q.player_id], respond);
        return true;
    }
    function target(card) {
        selected = card;
        const commands = card ? handActions(data, card) : [];
        $('stage').classList.toggle('choosing', Boolean(onBoard || selected));
        const hint = $('hint');
        hint.replaceChildren();
        for (const slot of document.querySelectorAll('#plane [data-instance-id]')) {
            const id = slot.dataset.instanceId;
            const opt = onBoard && q.options.find(o => o.id === id);
            const legal = onBoard ? opt && pick.allowed(opt) : commands.some(a => a.target_id === id);
            slot.classList.toggle('target', Boolean(legal));
            slot.classList.toggle('target-eligible', Boolean(legal));
            slot.classList.toggle('chosen', Boolean(onBoard && pick.ids.has(id)));
            slot.disabled = Boolean((onBoard || selected) && !legal);
        }
        for (const b of document.querySelectorAll('.hand-item')) b.classList.toggle('chosen', b.dataset.instanceId === selected?.instance_id && !!selected);
        if (selected) {
            hint.append(`為「${card.name}」選擇目標`, button('×', () => target(null), '', '取消選擇'));
        } else if (onBoard) {
            hint.append(q.title_zh || PROMPTS[q.prompt_type]);
            if (q.max_select > 1) {
                const confirm = button('確定', () => respond([...pick.ids]), 'confirm');
                confirm.disabled = !pick.valid();
                hint.append(pick.counter(), confirm);
            }
            if (q.allow_pass) hint.append(button('略過', () => respond([]), 'pass'));
        }
    }
    function clickMon(mon) {
        const id = mon.instance_id;
        if (onBoard) {
            const opt = q.options.find(o => o.id === id);
            if (!opt) return;
            if (q.max_select === 1) respond([id]);
            else { pick.toggle(opt); target(null); }
        } else if (selected) submit(handActions(data, selected).find(a => a.target_id === id));
        else inspect(mon.card, mon);
    }
    function clickHand(card) {
        if (busy || onBoard) return;
        const acts = handActions(data, card);
        if (acts.some(a => a.target_id)) {
            target(selected === card ? null : card);
        } else {
            target(null);
            if (acts.length) submit(acts[0]);
            else inspect(card);
        }
    }
    return { match: data, inspect, clickMon, clickHand, target, onBoard, openSearch, submit, log, skip: skipAiTurn };
}
function render(next, { start, command } = {}) {
    clearTimeout(botTimer);
    const before = match?.view;
    const old = before && positions();
    stopEffects();
    closeDrawer();
    clearPrompt();
    $('settings').close();
    $('lobby').hidden = true;
    $('stage').hidden = false;
    $('verification').textContent = '';
    $('concede').disabled = !action(next, 'CONCEDE');
    $('mode-title').textContent = `${MODE_TITLES[next.mode]} · ${next.view.first_player} 先攻`;
    const locked = next.mode === 'pve' && next.view.phase !== 'GAME_OVER';
    $('export').disabled = $('verify').disabled = locked;
    $('replay-hint').textContent = locked ? '人機對戰結束後即可匯出及驗證回放。' : '';
    match = next;
    ui = controls(next);
    const board = renderStage(ui);
    ui.target(null);
    if (start) {
        const first = match.view.first_player;
        toss(first === 'P1', `${match.view.players[first].name} · 先攻`, ui.openSearch);
    } else {
        ui.openSearch();
        if (before) playEvents(before, next, old, board, command);
    }
    if (next.view.phase === 'GAME_OVER') pause();
    else scheduleBot();
}
function startNewMatch(redeal = false) {
    run(async () => {
        if (redeal && !lastSetup) throw new Error('請重新選擇牌組。');
        const mode = currentMode();
        const data = redeal ? { ...lastSetup } : {
            mode, deck1: buildDeckSpec(1), deck2: buildDeckSpec(2), first_player: $('first-player').value,
        };
        data.auto_step_bot = autoStep(data.mode);
        const seed = $('seed');
        if (!redeal && (seed.value || seed.validity.badInput)) {
            if (!Number.isSafeInteger(seed.valueAsNumber)) throw new Error('請輸入有效的整數種子。');
            data.seed = seed.valueAsNumber;
        }
        const next = await request(`${API}/matches`, data);
        lastSetup = { ...data };
        delete lastSetup.seed;
        pause();
        render(next, { start: true });
    });
}
function pause() {
    clearTimeout(botTimer);
    playing = false;
    $('play').textContent = '播放';
}
function botStep(maxSteps) {
    if (busy || !match?.status.bot_pending || $('stage').hidden) return;
    clearTimeout(botTimer);
    run(async () => {
        const next = await request(`${matchUrl()}/bot-step`, { max_steps: maxSteps });
        render(next);
        if (!next.bot_steps) pause();
    });
}
function scheduleBot() {
    clearTimeout(botTimer);
    if (!match?.status.bot_pending || $('stage').hidden || (match.mode === 'bot_vs_bot' && !playing)) return;
    botTimer = setTimeout(() => {
        if (busy || !$('coin-layer').hidden || document.querySelector('dialog[open]')) {
            botTimer = setTimeout(scheduleBot, 160);
            return;
        }
        botStep(autoStep(match.mode) ? 40 : 1);
    }, SPEED_MS[aiSpeed]);
}
function skipAiTurn() { botStep(40); }
for (const b of $('viewers').children) b.onclick = () => { if (match) run(async () => render(await readView(b.dataset.viewer))); };
$('refresh').onclick = () => { if (match) run(async () => render(await readView())); };
$('step').onclick = () => { pause(); botStep(1); };
$('play').onclick = () => {
    if (playing) return pause();
    if (busy || !match?.status.bot_pending) return;
    playing = true;
    $('play').textContent = '暫停';
    botStep(1);
};
$('start').onclick = () => startNewMatch();
$('redeal-btn').onclick = () => startNewMatch(true);
$('back-lobby').onclick = showLobby;
$('resume').onclick = () => { if (match) run(async () => render(await readView())); };
$('mobile-inspector-btn').onclick = $('tab-log').onclick = log;
$('settings-btn').onclick = () => { $('concede').textContent = '投降'; $('settings').showModal(); };
$('close-settings').onclick = () => $('settings').close();
$('concede').onclick = () => {
    if (!match) return;
    if ($('concede').textContent !== '確認投降') $('concede').textContent = '確認投降';
    else submit(action(match, 'CONCEDE'));
};
for (const b of document.querySelectorAll('[data-icon]')) b.append(icon(b.dataset.icon));
for (const b of document.querySelectorAll('.tech')) b.title = b.getAttribute('aria-label');
$('fullscreen').hidden = !document.fullscreenEnabled;
$('fullscreen').onclick = () => {
    const p = document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen();
    p.catch(() => {});
};
document.onfullscreenchange = () => $('fullscreen').replaceChildren(icon(document.fullscreenElement ? 'shrink' : 'full'));
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
function preferences() {
    options.still = reduced.matches || $('motion-check').checked;
    document.body.classList.toggle('still', options.still);
    $('stage').classList.toggle('still', options.still);
    $('motion-check').disabled = reduced.matches;
    $('sound-check').checked = options.sound;
    $('sound').replaceChildren(icon(options.sound ? 'sound' : 'mute'));
    $('sound').setAttribute('aria-pressed', options.sound);
    if (options.still) {
        const interrupted = !$('coin-layer').hidden;
        stopEffects();
        if (interrupted) ui?.openSearch();
    }
}
$('motion-check').onchange = preferences;
reduced.onchange = () => { $('motion-check').checked = reduced.matches; preferences(); };
$('sound').onclick = $('sound-check').onchange = () => {
    options.sound = !options.sound;
    preferences();
    if (options.sound) { enableAudio(); play('spark'); }
};
document.addEventListener('pointerdown', enableAudio);
document.addEventListener('keydown', e => {
    enableAudio();
    if (e.key === 'Escape' && !document.querySelector('dialog[open]')) {
        document.querySelector('.skip-coin')?.click();
        ui?.target(null);
    }
});
window.addEventListener('resize', () => {
    if (!$('stage').hidden && ui) { renderStage(ui); ui.target(null); }
});
$('lobby-speed').onchange = e => saveSpeed(e.target.value);
for (const b of document.querySelectorAll('#speed-control button')) b.onclick = () => { saveSpeed(b.dataset.speed); scheduleBot(); };
$('motion-check').checked = reduced.matches;
preferences();
saveSpeed(aiSpeed);
run(() => initLobby(request, run, forgetPreviousLogin));
