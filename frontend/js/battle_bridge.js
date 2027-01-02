/* Read-only boundary: the editor owns the document; the lobby accepts {cards: [...]}.
 * Keep the public synchronous entry points for integrations and the v1 storage key.
 */
(() => {
    'use strict';
    const STORAGE_KEY = 'ptcg_battle_bridge_deck_v1';
    const BATTLE_URL = '/battle?from=builder';
    const TRIGGER = '#btn-send-to-battle, [data-battle-bridge-launch]';
    const unwrap = v => v?.__v_isRef || (v && typeof v === 'object' && 'value' in v && Object.keys(v).length === 1) ? v.value : v;
    const text = v => typeof v === 'string' ? v.trim() : '';
    const identifier = v => Number.isSafeInteger(v) ? String(v) : text(v);
    const codec = globalThis.DeckCodec || window.DeckCodec;
    const root = () => document.querySelector('#app');
    function editor() {
        const el = root(), app = el?.__vue_app__;
        const vm = app?._instance || el?._vnode?.component || app?._container?._vnode?.component;
        return vm?.proxy || vm?.setupState || window.app;
    }

    // Do not fall back to a previously active tab when the editor has no current document.
    function accessIssue(vm, tab) {
        if (!vm || vm.authGeneration === 0 || vm.isLoading || (!tab && 'activeDeckTab' in vm)) return 'loading';
        if (vm.sessionExpired || vm.authError || (tab?.workspaceItemId && vm.isWorkspaceAvailable === false) ||
            [401, 403, 404].includes(tab?.syncError?.status)) return 'permission';
        if (vm.getSessionId && (!tab?.sessionId || vm.getSessionId() !== tab.sessionId ||
            vm.activeDeckTabId !== tab.id || !vm.deckTabs.includes(tab))) return 'stale';
        if (tab?.readOnly || tab?.readIssue || tab?.workspaceItem?.read_only) return 'readonly';
        if (tab?.hydrating || tab?.locked || tab?.loading || tab?.restoring) return 'loading';
        if (vm.getSessionId && !codec) return 'invalid';
    }

    // Older embedded builders have neither EditorSession nor DeckCodec. Only their
    // original flat rows support a name-only reference; Studio must never guess one.
    function legacyRows(rows) {
        if (!Array.isArray(rows)) throw Error();
        const seen = new Map();
        return rows.map(row => {
            const weights = ['qty', 'count', 'quantity'].filter(k => Object.hasOwn(row, k)).map(k => {
                const q = row[k];
                const n = k !== 'qty' && typeof q === 'string' && /^\d+$/.test(q.trim()) ? Number(q) : q;
                if (!Number.isSafeInteger(n) || n < 1 || n > 10000) throw Error();
                return n;
            });
            if (new Set(weights).size > 1) throw Error();
            const instance = [row.uniqueId, row.instanceId, row.instance_id].some(id => id != null && id !== '');
            const printingId = identifier(row.printingId) || identifier(row.printing_id) || identifier(row.card_id) || identifier(row.id);
            if (row.printingId && identifier(row.printing_id) && printKey(printingId) !== printKey(identifier(row.printing_id))) throw Error();
            const count = instance ? 1 : weights[0] ?? 1;
            const key = printingId ? printKey(printingId) : `legacy:${text(row.logical_card_key) || text(row.name) || text(row.card_name)}`;
            const weighted = count > 1 && !(row.printingId && row.qty != null);
            if (seen.has(key) && (weighted || seen.get(key))) throw Error();
            seen.set(key, weighted);
            return { ...row, printingId, count };
        });
    }

    // The same bare and regional IDs are aliases in the editor catalog. Do not
    // group by name, artwork URL or logical key (all can be shared by alt prints).
    function printKey(id) {
        if (id.includes(':')) return id;
        const region = id.startsWith('jp') ? 'jp' : id.startsWith('prov_') ? 'prov' : 'tw';
        return `${region}:${id}`;
    }
    function cardRow(card) {
        const pid = card.printingId;
        const logical = text(card.logical_card_key) || text(card.logicalCardKey) || text(card.logicalKey);
        const name = text(card.name) || text(card.card_name) || text(card.canonical_tw_name) || text(card.chinese_name);
        if (!(pid || logical || name)) throw Error();
        // Keep only existing local card paths. Never relay credentials, arbitrary
        // URLs, inline images, editorial metadata or instance/session identifiers.
        const file = /^[\w-]+\.(?:png|webp|jpe?g)$/i.test(text(card.image_file)) ? text(card.image_file) : '';
        const local = text(card.image_url);
        const jp = card.language === 'jp' || card.region === 'jp' || pid.startsWith('jp');
        const url = /^\/images(?:_jp)?\/[\w-]+\.(?:png|webp|jpe?g)$/i.test(local) ? local
            : file ? `/${jp ? 'images_jp' : 'images'}/${file}` : '';
        const row = {
            name: name || pid || logical, count: card.count ?? 1, image_url: url, image_file: file,
            card_type: text(card.card_type) || text(card.supertype), sub_type: text(card.sub_type) || text(card.stage),
            element_type: text(card.element_type), hp: Number(card.hp) || 0,
        };
        if (pid) row.printing_id = pid;
        const cid = identifier(card.card_id);
        if (cid && printKey(cid) === printKey(pid)) row.card_id = cid;
        if (logical) row.logical_card_key = logical;
        if (card.support_status === 'unimplemented') row.support_status = card.support_status;
        return row;
    }
    function group(cards) {
        const grouped = new Map();
        for (const card of cards) {
            const row = cardRow(card);
            const key = row.printing_id ? printKey(row.printing_id) : `legacy:${row.logical_card_key || row.name}`;
            const prev = grouped.get(key);
            if (!prev) grouped.set(key, row);
            else {
                prev.count += row.count;
                if (prev.name === prev.printing_id) prev.name = row.name;
                if (!prev.image_url && row.image_url) {
                    prev.image_url = row.image_url;
                    prev.image_file = row.image_file;
                }
            }
        }
        return [...grouped.values()];
    }
    function payloadFor(title, source, cards) {
        const score = c => (c.image_url ? 1000 : 0) + (/pok|寶可夢/i.test(c.card_type) ? 200 : 0) +
            (/(ex|vstar|vmax|gx|v)$/i.test(c.name) ? 100 : 0) + c.hp + c.count;
        const previewCards = [...cards].sort((a, b) => score(b) - score(a)).slice(0, 4)
            .map(({ name, count, image_url, card_type, element_type }) => ({ name, count, image_url, card_type, element_type }));
        return {
            title: title || '組牌器牌組', cards, cardCount: cards.reduce((n, c) => n + c.count, 0),
            coverImageUrl: previewCards[0]?.image_url || '', previewCards,
            tabSource: ['workspace', 'ai', 'limitless', 'japanese', 'public', 'import'].includes(source) ? source : 'scratch',
            exportedAt: new Date().toISOString(), source: 'deck-builder',
        };
    }
    // Never expose a partial, transferable payload on a failed read.
    function blocked(reason, pending = 0) {
        return { ...payloadFor('', '', []), reason, pending };
    }
    function exportDeckPayload() {
        try {
            const vm = editor(), tab = unwrap(vm?.activeDeckTab);
            const issue = accessIssue(vm, tab);
            if (issue) return blocked(issue);
            const raw = unwrap(tab?.deck ?? vm.deck);
            // Older flat lists flagged unavailable printings as `missing:true`,
            // even when they carried an ID. Count these via the codec, but never
            // let one of these rows enter an outbound payload.
            const pending = c => c?.missing || c?.unresolved === true;
            const list = Array.isArray(raw) && raw.some(pending) ? raw.map(c =>
                pending(c) ? {...c, missing:false, unresolved:false, catalogMissing:true} : c) : raw;
            const decoded = codec ? codec.decode(list) : { cards: legacyRows(list), meta: {} };
            const extra = tab?.meta?.unresolved ?? [];
            if (!Array.isArray(extra)) return blocked('invalid');
            const missing = [...extra, ...(decoded.meta.unresolved || []),
                ...decoded.cards.filter(c => c.catalogMissing || c.missing || c.unresolved)];
            if (missing.length) {
                const pending = missing.reduce((n, c) => n + (c.qty ?? c.count ?? 1), 0);
                return blocked('unresolved', Number.isSafeInteger(pending) && pending > 0 ? pending : 0);
            }
            if (tab?.hydrateIssue && decoded.cards.length) return blocked('hydrate');
            if (!decoded.cards.length && vm.workspaceLoading) return blocked('loading');
            const title = text(tab?.title) || text(unwrap(vm.currentDeckName)) || text(decoded.title);
            return payloadFor(title, tab?.source, group(decoded.cards));
        } catch { return blocked('invalid'); }
    }

    const problems = {
        loading: ['正在讀取牌組', '請等候帳戶和卡牌資料載入完畢，再檢查目前分頁。'],
        readonly: ['牌組只供檢視', '未能安全讀取這份牌表。請先在組牌器核對原文。'],
        permission: ['未能確認存取權限', '沒有帶入牌組。請核對登入狀態及文件權限後再試。'],
        invalid: ['未能讀取牌表', '請檢查印刷編號及張數。每行須有明確的正整數張數。'],
        hydrate: ['未能載入卡牌資料', '請在牌組上方按「重新核對」，載入完成後再試。'],
        unresolved: ['尚有卡牌待核對', '請先核對卡牌及印刷編號。為免漏牌，未有帶入任何卡牌。'],
        stale: ['目前牌組已變更', '已停止轉交。請在目前分頁重新確認牌組。'],
        storage_error: ['未能使用本機儲存', '請允許此網站使用本機儲存，或騰出瀏覽器空間後再試。'],
        cleanup: ['未能清除對戰暫存', '請關閉對戰分頁，核對瀏覽器儲存設定後再試。'],
        popup_blocked: ['未能開啟新分頁', '沒有帶入牌組。請允許此網站開啟彈出式視窗，再試一次。'],
        lobby: ['未能帶入牌組', '對戰大廳未有接收牌表。請檢查連線及對戰分頁後再試。'],
        timeout: ['等候時間過長', '已停止轉交。請檢查連線後再試，組牌器的內容不受影響。'],
        network: ['未能核對帳戶', '請檢查連線後再試。未有帶入牌組。'],
    };
    let layer, operation, toast;
    function el(tag, cls, value) {
        const node = document.createElement(tag);
        node.className = cls;
        if (value) node.textContent = value;
        return node;
    }
    function icon(name) {
        const symbol = el('span', 'ms', name);
        symbol.setAttribute('aria-hidden', 'true');
        return symbol;
    }
    function button(label, cls, fn) {
        const btn = el('button', cls, label);
        btn.type = 'button';
        btn.addEventListener('click', fn);
        return btn;
    }
    function dismiss() {
        operation?.cancel();
        layer?.remove();
        layer = null;
    }
    function status(message) {
        toast?.remove();
        const note = toast = el('div', 'studio-toast bridge-status', message);
        note.id = 'ptcg-battle-bridge-toast';
        note.setAttribute('role', 'status');
        document.body.append(note);
        window.setTimeout(() => note.remove(), 4200);
    }
    // Mount inside #app so the existing nested layer trap handles Tab, Escape
    // and restoration to the header or tools button, including on touch devices.
    function dialog(title, detail, { deck, action, run, href, busy, warning } = {}) {
        toast?.remove();
        const panel = el('section', 'modal-panel');
        panel.setAttribute('role', 'dialog');
        panel.setAttribute('aria-modal', 'true');
        panel.setAttribute('aria-labelledby', 'bridge-title');
        panel.setAttribute('aria-describedby', 'bridge-detail');
        panel.tabIndex = -1;
        const head = el('div', 'bridge-head');
        const h = el('h2', '', title);
        h.id = 'bridge-title';
        const close = button('', 'icon-btn', dismiss);
        close.setAttribute('aria-label', '關閉');
        close.setAttribute('data-dismiss', '');
        close.append(icon('close'));
        head.append(icon(warning ? 'info' : 'swords'), h, close);
        const description = el('div', 'bridge-detail');
        description.id = 'bridge-detail';
        if (deck) {
            const summary = el('div', 'bridge-summary');
            summary.append(el('strong', '', deck.title), el('b', '', `${deck.cardCount} 張`));
            description.append(summary);
        }
        const message = el('p', '', detail);
        if (!deck) message.setAttribute('role', warning ? 'alert' : 'status');
        description.append(message);
        const actions = el('div', 'bridge-actions');
        actions.append(button(busy ? '取消轉交' : '返回組牌器', 'btn outline', dismiss));
        if (action) {
            const next = href ? el('a', 'btn primary', action) : button(action, 'btn primary', run);
            if (href) {
                next.href = href;
                next.target = '_blank';
                next.rel = 'noopener';
                next.addEventListener('click', dismiss);
            }
            if (deck || href) next.append(icon('open_in_new'));
            actions.append(next);
        }
        panel.append(head, description, actions);
        if (layer?.replaceChildren) {
            layer.replaceChildren(panel);
            panel.focus({ preventScroll: true });
        } else {
            layer = el('div', 'bridge-layer');
            layer.setAttribute('data-layer', '用此牌組對戰');
            layer.addEventListener('click', e => { if (e.target === layer) dismiss(); });
            layer.append(panel);
            (root()?.append ? root() : document.body).append(layer);
        }
        layer.className = `bridge-layer${warning ? ' bridge-warning' : ''}`;
        const name = panel.querySelector?.('.bridge-summary strong');
        if (name && name.scrollHeight > name.clientHeight) name.tabIndex = 0;
    }
    function fail(reason, pending) {
        const [title, detail] = problems[reason];
        const retry = ['loading', 'stale', 'network', 'storage_error', 'lobby', 'popup_blocked', 'timeout'].includes(reason);
        dialog(pending ? `尚有 ${pending} 張待核對` : title, detail, {
            warning: reason !== 'loading', action: retry && '重新檢查', run: review,
        });
        return { ok: false, reason };
    }
    function unavailable(deck) {
        if (deck.reason) return fail(deck.reason, deck.pending);
        if (deck.cardCount) return null;
        dialog('目前牌組是空的', '請先加入卡牌，或直接到對戰大廳選擇示範牌組。', {
            action: '直接前往大廳', href: '/battle',
        });
        return { ok: false, reason: 'empty', payload: deck };
    }
    function review() {
        if (operation) return;
        const deck = exportDeckPayload();
        if (unavailable(deck)) return;
        const target = editor().captureTarget?.();
        const diff = 60 - deck.cardCount;
        const detail = diff ? `${diff > 0 ? `還欠 ${diff}` : `多了 ${-diff}`} 張。開局需要剛好 60 張，目前只可在大廳預覽牌表。`
            : '新分頁會為玩家 1 選用這副牌。重新整理大廳後，需再次帶入牌組。';
        dialog('帶入對戰大廳', detail, {
            deck, warning: !!diff, action: diff ? '預覽牌表' : '帶入牌組',
            run: () => launchCurrentDeck({ target, deck }),
        });
    }

    function matches(vm, target, deck, current) {
        if (target && !vm.matchesTarget(target)) {
            // Hiding the builder can ACK a save. Allow only a revision-only
            // change on the exact same, now acknowledged document and edit.
            const tab = vm.activeDeckTab;
            if (!tab || tab.ackedSeq !== target.editSeq || tab.baseRevision <= target.baseRevision ||
                !vm.matchesTarget({ ...target, baseRevision: tab.baseRevision })) return false;
        }
        return current.title === deck.title && JSON.stringify(current.cards) === JSON.stringify(deck.cards);
    }

    const identityKey = 'ptcg.identity.changed';
    // The v1 receiver has no account namespace. Remove old persistent exports
    // on boot, and signal an empty slot to already open lobbies on sign-out.
    function forget(notify = false) {
        try {
            const storage = window.localStorage;
            if (notify && storage.getItem(STORAGE_KEY) == null) storage.setItem(STORAGE_KEY, 'null');
            storage.removeItem(STORAGE_KEY);
        } catch { /* A new hand-off requires working storage and checks it again. */ }
    }
    function resetAccount() {
        dismiss();
        toast?.remove();
        forget(true);
    }
    function lobbyReady(child) {
        if (child.closed) throw 'lobby';
        const { location, document: doc } = child;
        if (location.href === 'about:blank') return false;
        if (location.origin !== window.location.origin || location.pathname + location.search !== BATTLE_URL ||
            doc.getElementById('lobby')?.hidden || doc.getElementById('notice')?.hidden === false) throw 'lobby';
        return !!doc.querySelector('#start:not(:disabled)') && !!doc.getElementById('bridge-banner');
    }
    function waitForLobby(child, signal) {
        return new Promise((resolve, reject) => {
            let timer;
            signal.addEventListener('abort', () => { window.clearTimeout(timer); reject('timeout'); }, { once: true });
            function check() {
                try {
                    if (lobbyReady(child)) return resolve();
                    timer = window.setTimeout(check, 150);
                } catch { reject('lobby'); }
            }
            check();
        });
    }
    async function checkAccount(vm, signal) {
        // A different tab can change the cookie before the storage event arrives.
        // Do not call checkAuth(): it resets EditorSession and the current tab.
        if (!vm.getSessionId) return;
        const id = vm.user?.id;
        let data;
        try {
            const res = await window.fetch('/api/auth/user', { cache: 'no-store', signal });
            if (res.status === 401 || res.status === 403) throw 'permission';
            if (!res.ok) throw 'network';
            data = await res.json();
        } catch (e) { throw e === 'permission' ? e : 'network'; }
        if (id == null ? data?.is_authenticated !== false :
            data?.is_authenticated !== true || data.user?.id !== id) throw 'permission';
    }

    // Write from the receiving window. A writer gets no native storage event,
    // so notify its existing lobby listener of this write synchronously. Remove
    // the slot in the same task, from that same window: no delayed remove event
    // can undo its selection. Do not keep a second deck, URL payload or owner ID.
    function deliver(child, deck, stamp) {
        const raw = JSON.stringify(deck);
        let storage, written = false;
        try {
            storage = child.localStorage;
            if (storage.getItem(identityKey) !== stamp) throw 'permission';
            storage.removeItem(STORAGE_KEY);
            storage.setItem(STORAGE_KEY, raw);
            written = true;
            if (storage.getItem(STORAGE_KEY) !== raw) throw 'storage_error';
            child.dispatchEvent(new child.StorageEvent('storage', { key: STORAGE_KEY, storageArea: storage, newValue: raw }));
            const doc = child.document;
            if (doc.getElementById('bridge-banner').hidden ||
                doc.getElementById('seat-summary-1')?.textContent !== deck.title ||
                !doc.querySelector('#source-tabs-1 [data-source="builder"][aria-pressed="true"]')) throw 'lobby';
        } catch (e) {
            throw e === 'permission' || e === 'lobby' ? e : 'storage_error';
        } finally {
            if (written) {
                try {
                    storage.removeItem(STORAGE_KEY);
                    if (storage.getItem(STORAGE_KEY) != null) throw Error();
                } catch {
                    try { storage.setItem(STORAGE_KEY, 'null'); } catch { /* report below */ }
                    // The receiver already rendered the deck. Revoke just that
                    // selection too; this writer gets no native storage event.
                    try { child.dispatchEvent(new child.StorageEvent('storage', { key: STORAGE_KEY, storageArea: storage })); }
                    catch { /* report below */ }
                    throw 'cleanup';
                }
            }
        }
    }
    async function transfer(child, vm, target, deck, stamp) {
        const controller = new AbortController();
        const job = operation = { cancel() { operation = null; controller.abort(); } };
        const timer = window.setTimeout(() => controller.abort(), 18000);
        dialog('正在開啟對戰大廳', '正在等候新分頁及核對帳戶。取消後不會帶入牌組。', { busy: true });
        try {
            await waitForLobby(child, controller.signal);
            await checkAccount(vm, controller.signal);
            if (controller.signal.aborted || job !== operation) throw 'timeout';
            if (!lobbyReady(child)) throw 'lobby';
            const current = exportDeckPayload();
            if (current.reason) throw current.reason;
            if (vm !== editor() || !matches(vm, target, deck, current)) throw 'stale';
            deliver(child, current, stamp);
            operation = null;
            dismiss();
            status(`已帶入 ${deck.cardCount} 張至玩家 1${deck.cardCount === 60 ? '。' : '，只供預覽。'}`);
            return { ok: true };
        } catch (e) {
            if (job !== operation) return { ok: false, reason: 'cancelled' };
            operation = null;
            return fail(controller.signal.aborted ? 'timeout' : Object.hasOwn(problems, e) ? e : 'lobby');
        } finally {
            window.clearTimeout(timer);
            if (!controller.signal.aborted) controller.abort();
        }
    }
    function launchCurrentDeck(reviewed) {
        if (operation) return { ok: false, reason: 'busy' };
        const vm = editor(), payload = exportDeckPayload();
        const issue = unavailable(payload);
        if (issue) return issue;
        if (reviewed?.deck && !matches(vm, reviewed.target, reviewed.deck, payload)) return fail('stale');
        const target = vm.captureTarget?.();
        let stamp, child;
        try {
            const storage = window.localStorage;
            storage.removeItem?.(STORAGE_KEY);
            if (storage.getItem(STORAGE_KEY) != null) return fail('cleanup');
            stamp = storage.getItem(identityKey);
        } catch { return fail('storage_error'); }
        try {
            // noopener as a feature also returns null on a successful open. Detach
            // synchronously, before navigation, so blocked and opened are distinct.
            child = window.open(BATTLE_URL, '_blank');
            if (!child || child.closed || child === window) return fail('popup_blocked');
            child.opener = null;
            if (child.location?.href === 'about:blank') {
                // A fresh _blank inherits a copy of the opener's session journal.
                // Do not take private editor requests into the new tab.
                const copy = child.sessionStorage;
                for (let i = copy.length - 1; i >= 0; i--) {
                    const k = copy.key(i);
                    if (k?.startsWith('ptcg.editor.v1.')) copy.removeItem(k);
                }
            }
        } catch { return fail(child ? 'storage_error' : 'popup_blocked'); }
        if (!vm.getSessionId && !child.document) {
            // Legacy embedded launchers expose only an open handle, not a DOM.
            try {
                window.localStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
                window.setTimeout(forget, 0);
            } catch { return fail('storage_error'); }
            status('已要求開啟對戰大廳。');
            return { ok: true, payload };
        }
        return { ok: true, pending: true, payload, completion: transfer(child, vm, target, payload, stamp) };
    }

    window.ptcgBattleBridge = { STORAGE_KEY, readCurrentDeck: exportDeckPayload, exportDeckPayload, launchCurrentDeck };
    forget();
    window.addEventListener?.('pagehide', () => { dismiss(); forget(); });
    window.addEventListener?.('storage', e => { if (e.key === identityKey || e.key === null) resetAccount(); });
    const vm = editor();
    if (vm && window.Vue?.watch) {
        window.Vue.watch([() => vm.authGeneration, () => vm.getSessionId?.(), () => vm.sessionExpired, () => vm.user?.id],
            (_, previous) => { if (previous[0]) resetAccount(); }, { flush: 'sync' });
        window.Vue.watch(() => vm.activeDeckTabId, dismiss, { flush: 'sync' });
    }
    document.getElementById('btn-send-to-battle')?.setAttribute('aria-haspopup', 'dialog');
    document.addEventListener('click', event => {
        const trigger = event.target?.closest?.(TRIGGER);
        if (!trigger || trigger.disabled || trigger.getAttribute?.('aria-disabled') === 'true') return;
        event.preventDefault();
        if (layer) return;
        if (!document.activeElement?.closest('[data-layer]')) trigger.focus?.({ preventScroll: true });
        review();
    });
})();
