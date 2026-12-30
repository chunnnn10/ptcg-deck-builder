/* Read-only bridge from Chun Deck Builder to Battle Arena v2.
 * Reads the active Vue 3 deck tab without modifying app.js or deck_manager.js.
 */
(() => {
    'use strict';

    const STORAGE_KEY = 'ptcg_battle_bridge_deck_v1';
    const BATTLE_URL = '/battle?from=builder';
    const EMPTY_BATTLE_URL = '/battle';

    function unwrap(val) {
        if (val && typeof val === 'object' && 'value' in val && (val.__v_isRef || Object.keys(val).length <= 4)) {
            return val.value;
        }
        return val;
    }

    function getBuilderState() {
        const root = document.querySelector('#app');
        const candidates = [
            root && root.__vue_app__ && root.__vue_app__._instance && root.__vue_app__._instance.proxy,
            root && root._vnode && root._vnode.component && root._vnode.component.proxy,
            root && root.__vue_app__ && root.__vue_app__._container && root.__vue_app__._container._vnode
                && root.__vue_app__._container._vnode.component && root.__vue_app__._container._vnode.component.proxy,
            root && root.__vue_app__ && root.__vue_app__._instance && root.__vue_app__._instance.setupState,
            root && root._vnode && root._vnode.component && root._vnode.component.setupState,
            window.app,
        ];
        for (const source of candidates) {
            if (!source || typeof source !== 'object') continue;
            const deck = unwrap(source.deck);
            const activeTab = unwrap(source.activeDeckTab);
            if (Array.isArray(deck) || (activeTab && Array.isArray(activeTab.deck))) {
                const cards = Array.isArray(deck) ? deck : activeTab.deck;
                const name = unwrap(source.currentDeckName) || (activeTab && activeTab.title) || '組牌器牌組';
                return {
                    title: String(name || '組牌器牌組').trim() || '組牌器牌組',
                    rawCards: cards || [],
                    tabSource: activeTab && activeTab.source ? String(activeTab.source) : 'scratch',
                };
            }
        }
        return { title: '組牌器牌組', rawCards: [], tabSource: 'scratch' };
    }

    function normalizeCards(rawCards) {
        const grouped = new Map();
        let total = 0;
        for (const item of rawCards || []) {
            if (!item || typeof item !== 'object') continue;
            const countNum = Number(item.count || 1);
            const count = Number.isFinite(countNum) && countNum > 0 ? Math.floor(countNum) : 1;
            const name = String(item.name || item.card_name || '').trim();
            const cardId = item.card_id != null && item.card_id !== '' ? String(item.card_id).trim() : '';
            const logicalKey = item.logical_card_key ? String(item.logical_card_key).trim() : '';
            const printingId = item.printing_id ? String(item.printing_id).trim() : '';
            if (!name && !cardId && !logicalKey && !printingId) continue;

            const imageUrl = String(item.image_url || '').trim();
            const imageFile = String(item.image_file || '').trim();
            const key = `${printingId || cardId || logicalKey}::${name}`;
            if (grouped.has(key)) {
                grouped.get(key).count += count;
            } else {
                const entry = {
                    name,
                    count,
                    image_url: imageUrl,
                    image_file: imageFile,
                    card_type: String(item.card_type || item.supertype || ''),
                    sub_type: String(item.sub_type || item.stage || ''),
                    element_type: String(item.element_type || ''),
                    hp: Number(item.hp || 0) || 0,
                };
                if (cardId) entry.card_id = cardId;
                if (logicalKey) entry.logical_card_key = logicalKey;
                if (printingId) entry.printing_id = printingId;
                grouped.set(key, entry);
            }
            total += count;
        }
        return { cards: Array.from(grouped.values()), cardCount: total };
    }

    function pickPreview(cards) {
        const score = (c) => {
            const ctype = String(c.card_type || '').toLowerCase();
            const name = String(c.name || '').toLowerCase();
            const isPokemon = ctype.includes('pok') || ctype.includes('寶可夢') ? 1 : 0;
            const isAce = /(ex|vstar|vmax|gx|v)$/.test(name) ? 1 : 0;
            const hasImg = c.image_url || c.image_file ? 1 : 0;
            return hasImg * 1000 + isPokemon * 200 + isAce * 100 + (c.hp || 0) + (c.count || 0);
        };
        const sorted = [...cards].sort((a, b) => score(b) - score(a));
        const cover = sorted[0] || null;
        return {
            coverImageUrl: cover ? (cover.image_url || (cover.image_file ? `/images/${cover.image_file}` : '')) : '',
            previewCards: sorted.slice(0, 4).map((c) => ({
                name: c.name,
                count: c.count,
                image_url: c.image_url || (c.image_file ? `/images/${c.image_file}` : ''),
                card_type: c.card_type,
                element_type: c.element_type,
            })),
        };
    }

    function exportDeckPayload() {
        const state = getBuilderState();
        const { cards, cardCount } = normalizeCards(state.rawCards);
        const { coverImageUrl, previewCards } = pickPreview(cards);
        return {
            title: state.title,
            cards,
            cardCount,
            coverImageUrl,
            previewCards,
            tabSource: state.tabSource,
            exportedAt: new Date().toISOString(),
            source: 'deck-builder',
        };
    }

    function showToast(message, options = {}) {
        const existing = document.getElementById('ptcg-battle-bridge-toast');
        if (existing) existing.remove();

        const toast = document.createElement('div');
        toast.id = 'ptcg-battle-bridge-toast';
        toast.setAttribute('role', 'status');
        toast.className = 'fixed bottom-5 right-5 z-[9999] max-w-sm rounded-2xl border border-amber-400/50 bg-gray-900/95 px-4 py-3 text-sm text-gray-100 shadow-2xl backdrop-blur flex flex-col gap-2';

        const header = document.createElement('div');
        header.className = 'flex items-start gap-2.5';

        const icon = document.createElement('span');
        icon.className = 'ms text-amber-400 shrink-0 mt-0.5';
        icon.setAttribute('aria-hidden', 'true');
        icon.textContent = options.icon || 'swords';

        const body = document.createElement('div');
        body.className = 'flex-1 leading-relaxed';
        body.textContent = message;

        const closeBtn = document.createElement('button');
        closeBtn.type = 'button';
        closeBtn.className = 'text-gray-400 hover:text-white ml-1';
        closeBtn.setAttribute('aria-label', '關閉提示');
        closeBtn.textContent = '✕';
        closeBtn.addEventListener('click', () => toast.remove());

        header.append(icon, body, closeBtn);
        toast.append(header);

        if (options.actions && options.actions.length) {
            const bar = document.createElement('div');
            bar.className = 'flex items-center justify-end gap-2 pt-1';
            for (const act of options.actions) {
                if (act.href) {
                    const link = document.createElement('a');
                    link.href = act.href;
                    link.target = '_blank';
                    link.rel = 'noopener';
                    link.className = act.primary
                        ? 'px-3 py-1.5 rounded-full bg-amber-500 hover:bg-amber-400 text-gray-950 font-bold text-xs transition'
                        : 'px-3 py-1.5 rounded-full bg-gray-800 hover:bg-gray-700 text-gray-200 text-xs transition';
                    link.textContent = act.label;
                    link.addEventListener('click', () => toast.remove());
                    bar.append(link);
                } else {
                    const btn = document.createElement('button');
                    btn.type = 'button';
                    btn.className = act.primary
                        ? 'px-3 py-1.5 rounded-full bg-amber-500 hover:bg-amber-400 text-gray-950 font-bold text-xs transition'
                        : 'px-3 py-1.5 rounded-full bg-gray-800 hover:bg-gray-700 text-gray-200 text-xs transition';
                    btn.textContent = act.label;
                    btn.addEventListener('click', () => {
                        toast.remove();
                        if (act.onClick) act.onClick();
                    });
                    bar.append(btn);
                }
            }
            toast.append(bar);
        }

        document.body.append(toast);
        if (!options.persist) {
            window.setTimeout(() => {
                if (toast.parentNode) toast.remove();
            }, options.duration || 5200);
        }
    }

    function launchCurrentDeck() {
        const payload = exportDeckPayload();
        if (!payload.cardCount) {
            showToast('目前分頁尚未加入任何卡片！你可以先在組牌器加入 60 張卡，或直接前往對戰沙盒體驗官方示範牌組。', {
                icon: 'info',
                persist: true,
                actions: [
                    { label: '留在組牌器' },
                    { label: '直接前往對戰沙盒', href: EMPTY_BATTLE_URL, primary: true },
                ],
            });
            return { ok: false, reason: 'empty', payload };
        }

        try {
            window.localStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
        } catch (err) {
            showToast('瀏覽器儲存空間無法寫入，請檢查隱私設定後再試。', { icon: 'warning' });
            return { ok: false, reason: 'storage_error', error: err };
        }

        const note = payload.cardCount === 60
            ? `已將「${payload.title}」（60 張）送往對戰沙盒！原組牌器分頁內容已完整保留。`
            : `已將「${payload.title}」（${payload.cardCount} 張）送往對戰沙盒。提醒：開戰需剛好 60 張，可在對戰大廳檢視或回組牌器補齊。`;

        const opened = window.open(BATTLE_URL, '_blank', 'noopener');
        if (!opened) {
            showToast(`${note}（瀏覽器阻擋了新分頁，請點擊下方按鈕開啟）`, {
                icon: 'swords',
                persist: true,
                actions: [{ label: '前往對戰沙盒 ↗', href: BATTLE_URL, primary: true }],
            });
        } else {
            showToast(note, { icon: 'swords' });
        }
        return { ok: true, payload };
    }

    window.ptcgBattleBridge = {
        STORAGE_KEY,
        readCurrentDeck: exportDeckPayload,
        exportDeckPayload,
        launchCurrentDeck,
    };

    // CSP-safe delegated listener for header and dropdown launch buttons.
    document.addEventListener('click', (event) => {
        const trigger = event.target && event.target.closest
            ? event.target.closest('#btn-send-to-battle, [data-battle-bridge-launch]')
            : null;
        if (!trigger) return;
        event.preventDefault();
        launchCurrentDeck();
    });
})();
