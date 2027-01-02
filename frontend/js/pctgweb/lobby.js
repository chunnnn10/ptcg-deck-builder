import { $, artSources, button, el, face } from './adapter.js';
import { icon } from './icons.js';
import { browse, clearPrompt } from './prompt_bridge.js';
import '../deck_codec.js';

const BRIDGE_KEY = 'ptcg_battle_bridge_deck_v1';
const sources = { demo: '示範牌組', builder: '組牌器', workspace: '雲端牌組', custom: '自訂' };
const seatState = [null, ...[1, 2].map(() => ({ source: 'demo', customText: '', shareCode: '' }))];
let demoDecks, cloudDecks, bridgeDeck, loadCode;
export const currentMode = () => document.querySelector('[name=mode]:checked').value;
// H/I/J transparency: a deck may contain cards whose effects are not implemented yet.
// This is a non-blocking note only; the deck can still be used.
function unimplementedCount(deck) {
    const cards = Array.isArray(deck?.cards) && deck.cards.length ? deck.cards
        : deck?.key_cards || deck?.preview_cards || deck?.previewCards || [];
    let total = 0;
    for (const card of Array.isArray(cards) ? cards : []) {
        if (card?.support_status !== 'unimplemented') continue;
        total += typeof card.count === 'number' && card.count > 0 ? card.count : 1;
    }
    return total;
}
function roles() {
    const mode = currentMode();
    $('role1').textContent = mode === 'bot_vs_bot' ? '電腦 1' : '玩家 1';
    $('role2').textContent = mode === 'hotseat' ? '玩家 2' : mode === 'solo_practice' ? '訓練假人' : '電腦 2';
}
function readBridgeDeck(legacy = false) {
    try {
        const deck = JSON.parse(localStorage.getItem(BRIDGE_KEY));
        if (deck?.source !== 'deck-builder' || !Array.isArray(deck.cards) || !deck.cards.length ||
            !deck.cards.every(c => Number.isSafeInteger(c?.count) && c.count > 0 && !c.missing && !c.unresolved) ||
            deck.cards.reduce((n, c) => n + c.count, 0) !== deck.cardCount) return null;
        if (legacy) {
            // Old builders wrote before window.open. Never restore a persistent
            // private export on ordinary entry, history navigation or reload.
            const age = Date.now() - Date.parse(deck.exportedAt);
            const ref = new URL(document.referrer);
            if (new URLSearchParams(location.search).get('from') !== 'builder' || ref.origin !== location.origin ||
                (ref.pathname !== '/' && !ref.pathname.startsWith('/card/')) || !(age >= 0 && age < 30000) ||
                performance.getEntriesByType('navigation')[0]?.type !== 'navigate') return null;
            localStorage.removeItem(BRIDGE_KEY);
            if (localStorage.getItem(BRIDGE_KEY) != null) return null;
        }
        return deck;
    } catch { /* Storage can be disabled. */ }
    return null;
}
function updateBridge(deck = null) {
    bridgeDeck = deck;
    const banner = $('bridge-banner');
    banner.hidden = !bridgeDeck;
    banner.replaceChildren();
    if (bridgeDeck) {
        seatState[1].source = 'builder';
        banner.append(icon('deck'), `組牌器帶入：${bridgeDeck.title}（${bridgeDeck.cardCount} 張）`);
        for (const n of [1, 2]) banner.append(button(`套用至 P${n}`, () => {
            seatState[n].source = 'builder';
            renderSeat(n);
        }));
        banner.append(button('清除暫存', () => updateBridge()));
    }
    [1, 2].forEach(renderSeat);
}
function renderSeat(n) {
    const st = seatState[n];
    const body = $(`seat-body-${n}`);
    const summary = $(`seat-summary-${n}`);
    body.replaceChildren();
    summary.textContent = sources[st.source];
    for (const tab of $(`source-tabs-${n}`).children) tab.setAttribute('aria-pressed', tab.dataset.source === st.source);
    if (st.source === 'custom') {
        const area = el('textarea');
        area.id = `custom${n}`;
        area.placeholder = '貼上 60 張牌的文字牌表或 JSON（至少 1 隻基礎寶可夢）';
        area.value = st.customText;
        area.oninput = () => { st.customText = area.value; };
        const code = el('input');
        code.placeholder = '6 位分享碼或連結';
        code.value = st.shareCode;
        code.oninput = () => { st.shareCode = code.value; };
        const row = el('div', 'row');
        row.append(code, button('載入分享碼', () => loadCode(st, area)));
        body.append(area, row);
        return;
    }
    const decks = st.source === 'demo' ? demoDecks : st.source === 'workspace' ? cloudDecks : bridgeDeck ? [bridgeDeck] : [];
    if (!decks.length) {
        const link = el('a', 'btn', '前往組牌器');
        link.href = '/';
        body.append(el('p', '', st.source === 'builder' ? '在組牌器選擇「用此牌組對戰」即可帶入牌組。' : '暫無可用牌組，請先登入組牌器。'), link);
        return;
    }
    const list = el('div', 'deck-list');
    for (const d of decks) {
        const name = d.name || d.title;
        const selected = d.demo_id ? st.demoId === d.demo_id : d === bridgeDeck || st.cloudKey === d.cloudKey;
        if (selected) summary.textContent = name;
        const wrap = el('div', 'deck-option');
        const choose = button('', () => {
            if (d.demo_id) st.demoId = d.demo_id;
            else if (d.cloudKey) st.cloudKey = d.cloudKey;
            renderSeat(n);
        }, 'deck-choice-card');
        choose.setAttribute('aria-pressed', selected);
        const keys = d.key_cards || d.preview_cards || d.previewCards || d.cards || [];
        const cover = el('span', 'deck-cover');
        const url = d.cover_image_url || d.coverImageUrl;
        const main = d.cards?.find(c => url && c.image_url === url) || keys[0];
        cover.append(face({ ...main, name: main?.name || name, image_url: url || main?.image_url,
            remote_image_url: d.cover_remote_image_url || main?.remote_image_url }, true));
        const info = el('span', 'deck-meta');
        const title = el('strong', '', name);
        title.append(el('small', '', `${d.card_count ?? d.cardCount} 張`));
        const thumbs = el('span', 'mini-thumb-row');
        for (const c of keys.slice(0, 4)) {
            const slot = el('span');
            slot.append(face(c));
            thumbs.append(slot);
        }
        const text = d.description || d.validation_note || (d.source === 'public_deck' ? '公開試玩' : sources[st.source]);
        info.append(title, el('span', 'desc', text), thumbs);
        const pending = unimplementedCount(d);
        if (pending) info.append(el('span', 'support-note', `含 ${pending} 張未實裝效果卡，仍可開局`));
        choose.append(cover, info);
        wrap.append(choose);
        if (d.cards?.length) wrap.append(button('查看牌表', () => browse(name, d.cards), 'deck-list-btn'));
        list.append(wrap);
    }
    body.append(list);
}

// Keep the existing custom text/legacy array API. Never pick the first of
// two lists, drop unresolved rows, or replace the text on a malformed reply.
function checkedJSON(raw, shared = false) {
    const invalid = () => { throw new Error('牌表無效或仍有待核對的卡牌，請先在組牌器核對。'); };
    const lists = ['cards', 'deck', 'entries', 'instances', 'lines'].filter(k => Array.isArray(raw?.[k]));
    if (!Array.isArray(raw) && (lists.length !== 1 || lists[0] === 'instances' ||
        (raw.schemaVersion != null && lists[0] !== 'lines') ||
        ('unresolved' in raw && (!Array.isArray(raw.unresolved) || raw.unresolved.length)))) invalid();
    const rows = Array.isArray(raw) ? raw : raw[lists[0]];
    if (!rows.length || rows.some(c => c?.missing || c?.unresolved || c?.catalogMissing)) invalid();
    const lines = lists[0] === 'lines';
    const { cards, meta } = DeckCodec.decode(lines && 'schemaVersion' in raw ? raw : rows, { lines });
    if (shared && meta.unresolved.length) invalid();
    return { spec: lines ? raw : rows, cards };
}

export async function initLobby(request, run, onAccountChange) {
    let identityChanged = false;
    window.addEventListener('storage', e => {
        if (e.key === 'ptcg.identity.changed' || e.key === null ||
            (e.key === BRIDGE_KEY && e.oldValue == null && e.newValue === 'null')) {
            identityChanged = true;
            onAccountChange?.();
            if (!demoDecks) return;
            cloudDecks = cloudDecks.filter(d => d.source === 'public_deck');
            $('auth-pill').textContent = '';
            $('auth-pill').hidden = true;
            for (const st of seatState.slice(1)) {
                st.customText = st.shareCode = '';
                st.cloudKey = null;
            }
            if (!$('lobby').hidden) clearPrompt();
            updateBridge();
        } else if (e.key === BRIDGE_KEY && !e.isTrusted && demoDecks) {
            // Only this window's synchronous hand-off is addressed to it.
            // Native storage events belong to another lobby's write/remove.
            if (e.newValue == null) updateBridge();
            else if (e.newValue === localStorage.getItem(BRIDGE_KEY)) updateBridge(readBridgeDeck());
        }
    });
    const legacy = readBridgeDeck(true);
    const [demo, ws, pub] = await Promise.all([
        request('/api/battle/demo-decks'),
        request('/api/battle/workspace-decks').catch(() => ({})),
        request('/api/battle/public-decks').catch(() => ({})),
    ]);
    Object.assign(artSources, demo.art_sources);
    demoDecks = demo.decks;
    const wsDecks = identityChanged ? [] : ws.decks || [];
    const seenIds = new Set(wsDecks.map(d => String(d.id || '')).filter(Boolean));
    const pubDecks = (pub.decks || []).filter(d => {
        const id = String(d.id || '');
        const src = String(d.source_item_id || '');
        return !(id && seenIds.has(id)) && !(src && seenIds.has(src));
    });
    cloudDecks = [...wsDecks, ...pubDecks].map(d => ({ ...d, cloudKey: `${d.source}:${d.id}` }));
    if (!identityChanged && ws.authenticated && ws.username) {
        $('auth-pill').textContent = ws.username;
        $('auth-pill').hidden = false;
    }
    loadCode = (st, area) => run(async () => {
        const id = st.shareCode.trim().match(/(?:^|\/card\/)([A-Za-z0-9]{6})\/?(?:[?#].*)?$/)?.[1];
        if (!id) throw new Error('請輸入 6 位分享碼或組牌器分享連結。');
        const { customText, shareCode } = st;
        const data = await request(`/api/deck/${id}`);
        if (!area.isConnected || st.source !== 'custom' || st.customText !== customText || st.shareCode !== shareCode) {
            throw new Error('輸入已變更，沒有取代牌表。');
        }
        if (!data || data.success === false || data.read_only || data.raw_content != null ||
            (data.id != null && String(data.id).toUpperCase() !== id.toUpperCase())) throw new Error('未能載入組牌器牌組。');
        const {cards} = checkedJSON(data.deck, true);
        if (data.card_count != null && data.card_count !== cards.length) throw new Error('分享牌表張數不符。');
        if (data.document != null) {
            const frozen = checkedJSON(data.document, true).cards;
            if (frozen.length !== cards.length || frozen.some((c, i) => c.printingId !== cards[i].printingId)) {
                throw new Error('分享版本與牌表不符。');
            }
        }
        if (customText.trim() && !confirm('以分享牌表取代已輸入的內容？')) return;
        area.value = st.customText = JSON.stringify(data.document ?? data.deck, null, 2);
    });
    for (const n of [1, 2]) {
        const seat = seatState[n];
        seat.demoId = demoDecks[n - 1]?.demo_id;
        seat.cloudKey = cloudDecks[0]?.cloudKey;
        for (const [source, label] of Object.entries(sources)) {
            const tab = button(label, () => { seat.source = source; renderSeat(n); }, 'source-tab');
            tab.dataset.source = source;
            tab.dataset.seat = n;
            $(`source-tabs-${n}`).append(tab);
        }
    }
    document.querySelector('.modes').onchange = roles;
    roles();
    updateBridge(identityChanged ? null : legacy);
    const c = demo.catalog;
    const sourceNote = c.is_fallback_fixture ? '　·　開發測試卡池（未載入完整卡庫）' : '';
    $('catalog').textContent = `對戰卡池　/　${c.logical_card_count} 種卡牌　·　${c.printing_count} 個印刷版本${sourceNote}`;
    $('start').disabled = false;
}

export function buildDeckSpec(n) {
    const st = seatState[n];
    if (st.source === 'demo') {
        return { demo_id: st.demoId || demoDecks[n - 1]?.demo_id || 'fire' };
    }
    if (st.source === 'builder') {
        if (!bridgeDeck || !Array.isArray(bridgeDeck.cards) || !bridgeDeck.cards.length) {
            throw new Error(`P${n} 尚未帶入組牌器牌組，請在組牌器點「用此牌組對戰」或改選其他來源。`);
        }
        return { cards: bridgeDeck.cards };
    }
    if (st.source === 'workspace') {
        const chosen = cloudDecks.find((d) => d.cloudKey === st.cloudKey);
        if (!chosen) throw new Error(`請為 P${n} 選擇一副雲端牌組，或改選示範牌組。`);
        if (chosen.playable === false) throw new Error(chosen.validation_note || '請先在組牌器核對牌組。');
        return { cards: chosen.cards };
    }
    const text = st.customText.trim();
    if (!text) throw new Error(`請先在 P${n} 貼上牌組文字或 JSON。`);
    if (!/^[\[{]/.test(text)) return { deck_text: text };
    let parsed;
    try { parsed = JSON.parse(text); } catch { throw new Error(`P${n} 的 JSON 格式不正確。`); }
    return { cards: checkedJSON(parsed).spec };
}
