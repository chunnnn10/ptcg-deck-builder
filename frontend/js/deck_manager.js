// /Pokemon/public/js/deck_manager.js

function useDeckManager() {
    const { ref, computed } = Vue;

    const makeId = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
    const codec = globalThis.DeckCodec;
    const copy = value => JSON.parse(JSON.stringify(value));
    const cloneDeckCards = (cards, meta = {}) => {
        codec.encode(cards, meta); // 只接受逐張實例，不重複展開數量行
        if (meta.unresolved?.some(row => 'image_file' in row || !row.name?.trim())) throw new Error('未解行格式不正確。');
        if (cards.some(card => card.missing)) throw new Error('未解行請放在待核對清單。');
        return cards.map(codec.instance);
    };
    const snapshot = (tab, action) => ({
        deck: copy(tab.deck), meta: copy(tab.meta), title: tab.title, action, time: Date.now()
    });
    const resetHistory = (tab = activeDeckTab.value) => {
        if (!tab) return;
        tab.history = [snapshot(tab, '載入牌組')];
        tab.historyIndex = 0;
        tab.selectedCards.clear();
        tab.pendingTimelineAction = null;
        tab.historyToken = makeId(); // 還原到相同序號也不可沿用舊對話框
    };
    const createDeckTab = ({
        title = '新牌組', source = 'scratch', cards = [], workspaceItem = null,
        workspaceItemId = null, meta = {}, dirty = false, readOnly = false, locked = false
    } = {}) => {
        const tab = Vue.reactive({
            id: makeId(), title, source, deck: cloneDeckCards(cards, { ...meta, title }), workspaceItem,
            workspaceItemId: workspaceItemId ?? workspaceItem?.id ?? null,
            baseRevision: workspaceItem?.revision || 0, editSeq: dirty ? 1 : 0, ackedSeq: 0,
            meta: copy(meta || {}), dirty, locked, readOnly: readOnly || !!workspaceItem?.read_only,
            selectedCards: new Set()
        });
        resetHistory(tab);
        return tab;
    };

    const deckTabs = ref([createDeckTab()]);
    const activeDeckTabId = ref(deckTabs.value[0].id);
    const isDragOver = ref(false);
    const isLeftDragOver = ref(false);
    let longPressTimer = null;
    let isLongPressEvent = false;
    let activationSeq = 0;
    const activeDeckTab = computed(() => deckTabs.value.find(tab => tab?.id === activeDeckTabId.value) || null);
    const deckTabsForDisplay = computed(() => deckTabs.value.filter(tab => tab?.id));
    const editable = tab => !!tab && !tab.locked && !tab.readOnly && tab === activeDeckTab.value;
    const captureTarget = () => {
        const tab = activeDeckTab.value;
        return tab && { id: tab.id, sessionId: tab.sessionId, editSeq: tab.editSeq, baseRevision: tab.baseRevision,
            workspaceItemId: tab.workspaceItemId, historyToken: tab.historyToken };
    };
    const matchesTarget = target => {
        const tab = activeDeckTab.value;
        return !!target && !!tab && target.id === tab.id && target.sessionId === tab.sessionId && target.historyToken === tab.historyToken &&
            target.editSeq === tab.editSeq && target.baseRevision === tab.baseRevision &&
            target.workspaceItemId === tab.workspaceItemId;
    };
    const isStandardMode = computed({
        get: () => activeDeckTab.value?.meta.format !== 'free',
        set(value) {
            if (!!value === isStandardMode.value) return;
            const meta = { ...state()?.meta, format: value ? 'standard' : 'free' };
            delete meta.rulesVersion;
            commit(activeDeckTab.value, { meta }, value ? '轉為標準模式' : '轉為自由模式');
        }
    });

    const deck = computed({
        get() {
            return activeDeckTab.value ? activeDeckTab.value.deck : [];
        },
        set(value) {
            const tab = activeDeckTab.value;
            if (!editable(tab) || value === tab.deck) return;
            try {
                const next = cloneDeckCards(value, state().meta);
                const error = checkDeckLimits(next);
                if (error) return reject(error);
                if (next.length || tab.deck.length) commit(tab, { deck: next }, '更換牌組');
            } catch (error) { reject(error.message); }
        }
    });

    const currentDeckName = computed({
        get() {
            return activeDeckTab.value ? activeDeckTab.value.title : '';
        },
        set(value) {
            const tab = activeDeckTab.value;
            const title = value || '未命名牌組';
            if (title !== state()?.title) commit(tab, { title }, '重新命名牌組');
        }
    });

    const selectedCards = computed({
        get() {
            return activeDeckTab.value ? activeDeckTab.value.selectedCards : new Set();
        },
        set(value) {
            const tab = activeDeckTab.value;
            if (!tab) return;
            tab.selectedCards = value instanceof Set ? value : new Set(value || []);
        }
    });

    const history = computed({
        get() {
            return activeDeckTab.value ? activeDeckTab.value.history : [];
        },
        set(value) {
            if (editable(activeDeckTab.value)) activeDeckTab.value.history = value || [];
        }
    });

    const historyIndex = computed({
        get() {
            return activeDeckTab.value ? activeDeckTab.value.historyIndex : 0;
        },
        set(value) {
            if (editable(activeDeckTab.value)) activeDeckTab.value.historyIndex = value;
        }
    });

    const activeDeckTabDirty = computed(() => !!(activeDeckTab.value && activeDeckTab.value.dirty));
    const activeWorkspaceItem = computed(() => {
        const tab = activeDeckTab.value;
        return tab && tab.source === 'workspace' ? tab.workspaceItem : null;
    });

    let editListener = null;
    const onEdit = callback => {
        editListener = callback;
        return () => { if (editListener === callback) editListener = null; };
    };
    const notify = (tab, action) => {
        tab.pendingTimelineAction = action;
        try { editListener?.(tab, action); }
        catch (error) { console.error('編輯已保留，但未能通知儲存服務', error); }
    };
    const markTimelineAction = action => {
        if (editable(activeDeckTab.value) && action) activeDeckTab.value.pendingTimelineAction = action;
    };
    const consumeTimelineAction = () => {
        const tab = activeDeckTab.value;
        const action = tab?.pendingTimelineAction || '修改牌組';
        if (tab) tab.pendingTimelineAction = null;
        return action;
    };
    const markActiveTabDirty = (action = '修改牌組') => {
        const tab = activeDeckTab.value;
        if (!editable(tab)) return false;
        tab.editSeq++;
        tab.dirty = true;
        notify(tab, action);
        return true;
    };
    const clearActiveTabDirty = () => {
        if (editable(activeDeckTab.value)) activeDeckTab.value.dirty = false;
    };
    const recordHistory = (action = '修改牌組', { dirty = true } = {}) => {
        const tab = activeDeckTab.value;
        if (!editable(tab)) return false;
        tab.history.splice(tab.historyIndex + 1);
        tab.history.push(snapshot(tab, action));
        if (tab.history.length > 50) tab.history.shift();
        tab.historyIndex = tab.history.length - 1;
        return !dirty || markActiveTabDirty(action);
    };

    // 命令先建立最終內容。舊同步批次入口在失敗、切頁或例外時棄掉整個暫存。
    let batch = null;
    const state = () => batch ? batch.draft : activeDeckTab.value;
    const reject = message => {
        if (batch) batch.failed = true;
        if (message) alert(message);
        return false;
    };
    const commit = (tab, changes, action) => {
        if (!editable(tab) || (batch && batch.tab !== tab)) return reject();
        if (batch) {
            Object.assign(batch.draft, changes);
            batch.changed = true;
            return true;
        }
        // 伺服器補面、改名或載入 meta 不另記一筆，但復原應回到操作前的實際值。
        const previous = tab.history[tab.historyIndex];
        tab.history[tab.historyIndex] = snapshot(tab, previous?.action || '載入牌組');
        Object.assign(tab, changes);
        const ids = new Set(tab.deck.map(card => card.uniqueId));
        for (const id of tab.selectedCards) if (!ids.has(id)) tab.selectedCards.delete(id);
        return recordHistory(action);
    };
    const withTimelineBatch = (action, callback) => {
        const tab = activeDeckTab.value;
        if (!editable(tab)) return reject();
        if (batch) {
            const result = callback();
            if (result === false) batch.failed = true;
            return result;
        }
        const target = captureTarget();
        const tx = { tab, draft: { deck: tab.deck.slice(), meta: copy(tab.meta), title: tab.title } };
        batch = tx;
        let result;
        try { result = callback(); }
        finally { batch = null; }
        if (tx.failed || result === false || !matchesTarget(target)) return false;
        if (tx.changed && !commit(tab, tx.draft, action)) return false;
        return result;
    };
    const moveHistory = delta => {
        const tab = activeDeckTab.value;
        if (!editable(tab) || batch) return reject();
        const entry = tab.history[tab.historyIndex + delta];
        if (!entry) return false;
        const current = tab.history[tab.historyIndex];
        tab.historyIndex += delta;
        tab.deck = copy(entry.deck);
        tab.meta = copy(entry.meta);
        if (tab.title === current.title && current.title !== entry.title) tab.title = entry.title;
        tab.selectedCards.clear();
        return markActiveTabDirty(delta < 0 ? `復原：${current.action}` : `重做：${entry.action}`);
    };
    const undo = () => moveHistory(-1);
    const redo = () => moveHistory(1);

    const activateDeckTab = (tabId) => {
        if (deckTabs.value.some(tab => tab && tab.id === tabId)) {
            activeDeckTabId.value = tabId;
            return true;
        }
        return false;
    };

    const openWorkspaceTab = (item, cards = null) => {
        if (!item || item.type !== 'deck') return null;
        const existing = deckTabs.value.find(tab => tab && tab.source === 'workspace' && tab.workspaceItemId === item.id);
        if (existing) {
            activeDeckTabId.value = existing.id;
            return existing;
        }

        const decoded = cards == null ? codec.decode(item.content) : { cards };
        const tab = createDeckTab({
            title: item.name || 'Workspace 牌組',
            source: 'workspace',
            cards: decoded.cards,
            meta: decoded.meta,
            workspaceItem: item,
            workspaceItemId: item.id,
            dirty: false
        });
        deckTabs.value.push(tab);
        activeDeckTabId.value = tab.id;
        return tab;
    };

    const openImportedDeckTab = ({ source = 'scratch', title = '未命名牌組', cards = [], meta = {} } = {}) => {
        const tab = createDeckTab({
            title,
            source,
            cards,
            meta,
            dirty: true
        });
        deckTabs.value.push(tab);
        activeDeckTabId.value = tab.id;
        notify(tab, '匯入牌組');
        return tab;
    };

    const bindActiveTabToWorkspace = (item) => {
        const tab = activeDeckTab.value;
        if (!editable(tab) || !item) return null;
        tab.source = 'workspace';
        tab.workspaceItem = item;
        tab.workspaceItemId = item.id;
        tab.title = item.name || tab.title;
        tab.baseRevision = item.revision || 0;
        tab.ackedSeq = tab.editSeq;
        tab.dirty = false;
        resetHistory(tab);
        return tab;
    };

    const closeDeckTab = (tabId, options = {}) => {
        const tab = deckTabs.value.find(item => item && item.id === tabId);
        if (!tab) return false;
        if (tab.dirty && !options.force) {
            const ok = confirm(`「${tab.title}」尚未儲存，確定要關閉分頁嗎？`);
            if (!ok) return false;
        }

        const idx = deckTabs.value.findIndex(item => item && item.id === tabId);
        if (idx < 0) return false;
        deckTabs.value.splice(idx, 1);

        if (deckTabs.value.length === 0) {
            const fresh = createDeckTab();
            deckTabs.value.push(fresh);
            activeDeckTabId.value = fresh.id;
        } else if (activeDeckTabId.value === tabId) {
            const next = deckTabs.value[Math.min(idx, deckTabs.value.length - 1)] || deckTabs.value.find(Boolean);
            if (next) activeDeckTabId.value = next.id;
        }
        return true;
    };

    const getDeckTabSourceLabel = (tab) => ({
        workspace: 'Workspace',
        scratch: 'Draft',
        ai: 'AI',
        limitless: 'Limitless',
        japanese: 'JP',
        public: 'Public'
    }[tab && tab.source] || 'Deck');

    const getDeckTabSourceIcon = (tab) => ({
        workspace: 'folder_open',
        scratch: 'description',
        ai: 'smart_toy',
        limitless: 'emoji_events',
        japanese: 'temple_buddhist',
        public: 'public'
    }[tab && tab.source] || 'layers');

    const totalCards = computed(() => deck.value.length);

    const getCountColorClass = computed(() =>
        isStandardMode.value
            ? (totalCards.value === 60 ? 'text-green-400' : totalCards.value > 60 ? 'text-red-400' : 'text-white')
            : 'text-purple-400'
    );

    const getCardDisplayName = card => String(card?.name || card?.card_name || codec.printingId(card) || '卡片');
    // 雙語卡面可提供本頁別名。譯名有歧義不猜；發佈始終由伺服器判定。
    const countCopies = cards => {
        const aliases = new Map(), counts = new Map(), limited = new Map();
        for (const card of cards) {
            const canonical = codec.copyKey(card);
            for (const name of [card.name, card.chinese_name, card.japanese_name, card.canonical_jp_name, card.english_name]) {
                if (!name) continue;
                const key = codec.copyKey({ name });
                if (key !== canonical) aliases.set(key, aliases.has(key) && aliases.get(key) !== canonical ? null : canonical);
            }
        }
        const resolve = card => {
            const key = codec.copyKey(card);
            return aliases.get(key) || key;
        };
        for (const card of cards) {
            const key = resolve(card);
            counts.set(key, (counts.get(key) || 0) + 1);
            if (!codec.isBasicEnergy(card)) limited.set(key, (limited.get(key) || 0) + 1);
        }
        return { resolve, counts, limited };
    };
    const copyCounts = computed(() => countCopies(deck.value));
    const getSameNameCount = card => {
        const { counts, resolve } = copyCounts.value;
        const keys = new Set([resolve(card)]);
        for (const name of [card.name, card.chinese_name, card.japanese_name, card.canonical_jp_name, card.english_name]) {
            if (name) keys.add(resolve({ name }));
        }
        return [...keys].reduce((n, key) => n + (counts.get(key) || 0), 0);
    };
    const getDeckDisplayGroup = (card) => {
        const cardType = String(card && card.card_type || '').toLowerCase();
        const subType = String(card && card.sub_type || '').toLowerCase();
        const text = `${cardType} ${subType}`;

        if (text.includes('energy')) return 'Energy';
        // 寶可夢判斷只看 card_type：sub_type 的「Pokémon Tool（寶可夢道具）」
        // 是道具不是寶可夢，若一起判斷會把所有道具卡誤丟進寶可夢區
        if (cardType.includes('pokemon') || cardType.includes('pokémon')) return 'Pokemon';
        if (text.includes('supporter') || text.includes('支援者')) return '支援者';
        if (text.includes('item') || text.includes('物品')) return '物品';
        // 道具與場地合併為一區（佔牌組比例較少，與使用者確認的顯示方式）
        if (text.includes('tool') || text.includes('道具') || text.includes('stadium') || text.includes('競技場')) return '道具・場地';
        return '其他訓練家';
    };
    const sortCardsForDisplay = (a, b) => {
        const countDiff = getSameNameCount(b) - getSameNameCount(a);
        if (countDiff !== 0) return countDiff;
        const nameDiff = getCardDisplayName(a).localeCompare(getCardDisplayName(b), 'zh-Hant');
        if (nameDiff !== 0) return nameDiff;
        return String(a.card_id || a.id || '').localeCompare(String(b.card_id || b.id || ''));
    };
    const groupedDeckDisplay = computed(() => {
        const order = ['Pokemon', '支援者', '物品', '道具・場地', '其他訓練家', 'Energy'];
        const buckets = Object.fromEntries(order.map(key => [key, []]));
        deck.value.forEach(card => {
            buckets[getDeckDisplayGroup(card)].push(card);
        });

        const groups = {};
        order.forEach(key => {
            if (buckets[key].length) groups[key] = buckets[key].slice().sort(sortCardsForDisplay);
        });
        return groups;
    });

    const stats = computed(() => {
        const s = { pokemon: 0, trainers: 0, energy: 0 };
        deck.value.forEach(c => {
            const type = c.card_type ? c.card_type.toLowerCase() : '';
            if (type.includes('pokemon') || type.includes('pokémon')) s.pokemon++;
            else if (type.includes('energy')) s.energy++;
            else s.trainers++;
        });
        return s;
    });

    const getGroupCount = (arr) => arr.length;
    const getCardCountInDeck = name => getSameNameCount(typeof name === 'object' ? name : { name });
    const normPrintId = id => String(id || '').trim().replace(/^tw:/, '');
    const getCardCountById = cardId => {
        const target = normPrintId(cardId);
        return target ? deck.value.filter(c => normPrintId(codec.printingId(c)) === target).length : 0;
    };
    const getCardLimitLabel = card => {
        const limit = codec.isBasicEnergy(card) || !isStandardMode.value ? '' : ' / 4';
        return `本印刷 ${getCardCountById(codec.printingId(card))} · 同名 ${getSameNameCount(card)}${limit}`;
    };
    const checkDeckLimits = (cards, meta = state()?.meta) => {
        const total = cards.length + (meta?.unresolved || []).reduce((n, row) => n + row.qty, 0);
        if (total > 10000) return '牌組超出可儲存的張數。';
        if (meta?.format === 'free') return '';
        if (total > 60) return '標準牌組最多 60 張（包括未解行）。';
        const { limited, resolve } = countCopies(cards);
        const excess = cards.find(card => limited.get(resolve(card)) > 4);
        return excess ? `${getCardDisplayName(excess)} 超出同名 4 張上限。` : '';
    };
    const appendInstances = (tabId, cards, meta = {}) => {
        const tab = activeDeckTab.value;
        if (!editable(tab) || tab.id !== tabId) return reject('分頁已切換或暫時不能編輯。');
        try {
            const extra = meta.unresolved ?? [];
            if (!Array.isArray(extra) || extra.some(row => !row || 'image_file' in row || !row.name?.trim())) {
                return reject('未解行格式不正確。');
            }
            const added = cloneDeckCards(cards);
            if (!added.length && !extra.length) return reject('沒有可追加的卡片。');
            const next = state().deck.concat(added);
            const merged = { ...state().meta };
            if (extra.length) merged.unresolved = [...(merged.unresolved || []), ...copy(extra)];
            codec.encode(next, { ...merged, title: tab.title });
            const error = checkDeckLimits(next, merged);
            if (error) return reject(`${error}請改用新分頁匯入。`);
            return commit(tab, { deck: next, meta: merged }, '追加匯入牌組');
        } catch (error) { return reject(error.message); }
    };
    const addCopies = (card, count, afterId = null, action = '') => {
        const tab = activeDeckTab.value;
        if (!editable(tab)) return reject('目前分頁不能編輯。');
        if (!card || card.missing || !codec.printingId(card)) return reject('未能辨識卡片的印刷 ID。');
        const cards = state().deck.slice();
        const index = afterId == null ? cards.length : cards.findIndex(c => c.uniqueId === afterId) + 1;
        if (afterId != null && !index) return reject();
        if (!Number.isSafeInteger(count) || count < 1 || cards.length + count > 10000) return reject('張數無效。');
        if (state().meta.format !== 'free' && cards.length + count > 60) return reject('標準牌組最多 60 張。');
        const added = Array.from({ length: count }, () => codec.instance(card));
        cards.splice(index, 0, ...added);
        const error = checkDeckLimits(cards);
        if (error) return reject(error);
        return commit(tab, { deck: cards }, action || `加入 ${count} 張 ${getCardDisplayName(card)}`);
    };
    const addToDeck = card => addCopies(card, 1);
    const removeCardInstance = uniqueId => {
        const cards = state()?.deck.slice() || [];
        const index = cards.findIndex(c => c.uniqueId === uniqueId);
        if (index < 0) return reject();
        const [card] = cards.splice(index, 1);
        return commit(activeDeckTab.value, { deck: cards }, `移除 ${getCardDisplayName(card)}`);
    };
    const samePrintingRules = (source, card) => {
        const key = c => c?.logical_card_key || c?.logicalKey;
        if (card?.same_rules === false || card?.sameRules === false) return false;
        if (key(source) && key(card)) return key(source) === key(card);
        return card?.same_rules === true || card?.sameRules === true;
    };
    const replacePrinting = (tabId, instanceId, targetPrintingId, targetCard = null) => {
        const tab = activeDeckTab.value;
        if (!editable(tab) || tab.id !== tabId) return reject('分頁已切換或不能編輯。');
        const index = state().deck.findIndex(c => c.uniqueId === instanceId);
        if (index < 0) return reject('原卡已不存在。');
        const original = state().deck[index];
        const id = typeof targetPrintingId === 'object' ? codec.printingId(targetPrintingId) : String(targetPrintingId || '').trim();
        if (!id || id === codec.printingId(original)) return reject();
        const card = targetCard || (typeof targetPrintingId === 'object' ? targetPrintingId : null);
        if (!card) {
            const target = captureTarget();
            const visit = activationSeq;
            return codec.hydrate([codec.instance({ printingId: id })]).then(([fresh]) => {
                if (visit !== activationSeq || !matchesTarget(target)) return false;
                if (!fresh?.name || fresh.catalogMissing) return reject('未能取得指定印刷。');
                return replacePrinting(tabId, instanceId, id, fresh);
            }).catch(error => visit === activationSeq && matchesTarget(target) && reject(error.message));
        }
        if (card.missing || card.catalogMissing || codec.printingId(card) !== id) return reject('指定印刷與卡面不符。');
        const cards = state().deck.slice();
        cards[index] = { ...codec.instance(card), uniqueId: instanceId };
        // 規則比對是「此候選相對原印刷」的結果，不能帶到下一次更換。
        delete cards[index].same_rules;
        delete cards[index].sameRules;
        const error = checkDeckLimits(cards);
        if (error) return reject(error);
        if (!samePrintingRules(original, card) && !confirm(`兩張卡的規則不同或未能核實。確定要以 ${getCardDisplayName(card)}（${id}）取代 ${getCardDisplayName(original)}（${codec.printingId(original)}）嗎？`)) return reject();
        return commit(tab, { deck: cards }, `更換印刷 ${codec.printingId(original)} → ${id}`);
    };
    const applyDeckDiff = (target, cards, action) => {
        const tab = activeDeckTab.value;
        if (!matchesTarget(target) || !editable(tab) || !Array.isArray(cards)) return reject();
        const seen = new Set();
        for (const card of cards) {
            if (!card?.uniqueId || card.missing || seen.has(card.uniqueId)) return reject('卡片實例有誤。');
            seen.add(card.uniqueId);
        }
        try { codec.encode(cards, tab.meta); } catch (error) { return reject(error.message); }
        if (cards.length === tab.deck.length && cards.every((card, i) => codec.printingId(card) === codec.printingId(tab.deck[i]))) return reject('牌組沒有變動。');
        const error = checkDeckLimits(cards);
        if (error) return reject(error);
        return commit(tab, { deck: cards.slice() }, action);
    };
    const clearDeck = () => {
        const tab = activeDeckTab.value;
        if (!editable(tab) || (!state().deck.length && !state().meta.unresolved?.length)) return reject();
        if (!confirm('確定要清空目前分頁的牌組及未解行嗎？')) return reject();
        return commit(tab, { deck: [], meta: { ...state().meta, unresolved: [] } }, '清空牌組');
    };

    const toggleSelection = (uniqueId) => {
        if (selectedCards.value.has(uniqueId)) selectedCards.value.delete(uniqueId);
        else selectedCards.value.add(uniqueId);
    };

    const handleCardClick = (card, openModalCallback) => {
        if (isLongPressEvent) {
            isLongPressEvent = false;
            return;
        }

        if (selectedCards.value.size > 0) {
            toggleSelection(card.uniqueId);
        } else if (openModalCallback) {
            openModalCallback(card);
        }
    };

    const handleMouseDown = (uniqueId) => {
        handleMouseUp();
        const tab = activeDeckTab.value;
        isLongPressEvent = false;
        longPressTimer = setTimeout(() => {
            if (!editable(tab) || !tab.deck.some(c => c.uniqueId === uniqueId)) return;
            if (!selectedCards.value.has(uniqueId)) toggleSelection(uniqueId);
            isLongPressEvent = true;
            if (navigator.vibrate) navigator.vibrate(50);
        }, 500);
    };

    const handleMouseUp = () => {
        if (longPressTimer) {
            clearTimeout(longPressTimer);
            longPressTimer = null;
        }
    };

    const clearSelection = () => {
        selectedCards.value.clear();
    };

    const deckContextMenu = Vue.reactive({
        visible: false,
        x: 0,
        y: 0,
        card: null,
        index: -1,
        tabId: null
    });
    const openDeckContextMenu = (event, card, index) => {
        event?.stopPropagation();
        handleMouseUp();
        if (!editable(activeDeckTab.value)) return;
        Object.assign(deckContextMenu, { visible: true, card, index, tabId: activeDeckTabId.value,
            x: Math.max(0, Math.min(event.clientX, window.innerWidth - 180)),
            y: Math.max(0, Math.min(event.clientY, window.innerHeight - 190)) });
    };
    const closeDeckContextMenu = () => {
        Object.assign(deckContextMenu, { visible: false, card: null, index: -1, tabId: null });
    };
    const handleDeckContextAction = action => {
        const { card: menuCard, tabId } = deckContextMenu;
        closeDeckContextMenu();
        const tab = activeDeckTab.value;
        if (!editable(tab) || tab.id !== tabId || !menuCard) return false;
        const card = tab.deck.find(c => c.uniqueId === menuCard.uniqueId);
        if (!card || codec.printingId(card) !== codec.printingId(menuCard)) return false;
        switch (action) {
            case 'delete': {
                const selected = tab.selectedCards;
                if (!selected.has(card.uniqueId)) return removeCardInstance(card.uniqueId);
                if (!confirm(`刪除選取的 ${selected.size} 張卡片？`)) return false;
                return commit(tab, { deck: tab.deck.filter(c => !selected.has(c.uniqueId)) }, '移除選取卡片');
            }
            case 'addOne': return addCopies(card, 1, card.uniqueId);
            case 'addMultiple': {
                const input = prompt(`要新增幾張 ${getCardDisplayName(card)}？`, '3');
                if (input == null || !input.trim()) return false;
                if (!/^\d+$/.test(input.trim())) return reject('請輸入正整數。');
                return editable(tab) && addCopies(card, Number(input), card.uniqueId);
            }
            default: return false;
        }
    };
    const handleDragStart = (e, card, source) => {
        handleMouseUp();
        e.dataTransfer.setData('application/json', JSON.stringify({ card, source, target: captureTarget(), visit: activationSeq }));
        e.dataTransfer.effectAllowed = source === 'deck' ? 'move' : 'copy';
    };
    const droppedCard = (e, expected) => {
        try {
            const { card, source, target, visit } = JSON.parse(e.dataTransfer.getData('application/json'));
            return source === expected && visit === activationSeq && matchesTarget(target) ? card : null;
        } catch { return null; }
    };
    Vue.watch(activeDeckTab, () => {
        ++activationSeq;
        handleMouseUp();
        isLongPressEvent = isDragOver.value = isLeftDragOver.value = false;
        closeDeckContextMenu();
    }, { flush: 'sync' });

    const handleDragOver = () => { isDragOver.value = true; };
    const handleDragLeave = () => { isDragOver.value = false; };

    const handleDrop = (e) => {
        isDragOver.value = false;
        const card = droppedCard(e, 'search');
        if (card) addToDeck(card);
    };

    const handleLeftDragOver = (e) => {
        e.preventDefault();
        isLeftDragOver.value = true;
    };
    const handleLeftDragLeave = () => { isLeftDragOver.value = false; };

    const handleLeftDrop = (e) => {
        isLeftDragOver.value = false;
        const card = droppedCard(e, 'deck');
        if (card) removeCardInstance(card.uniqueId);
    };

    return {
        createDeckTab, onEdit, captureTarget, matchesTarget,
        addCopies, appendInstances, replacePrinting, samePrintingRules, checkDeckLimits, applyDeckDiff,
        getCardLimitLabel, getSameNameCount,
        deckTabs,
        deckTabsForDisplay,
        activeDeckTabId,
        activeDeckTab,
        activeDeckTabDirty,
        activeWorkspaceItem,
        deck,
        isStandardMode,
        currentDeckName,
        selectedCards,
        isDragOver,
        isLeftDragOver,
        history,
        historyIndex,
        totalCards,
        getCountColorClass,
        groupedDeck: groupedDeckDisplay,
        stats,
        getGroupCount,
        getCardCountInDeck,
        getCardCountById,
        addToDeck,
        removeCardInstance,
        clearDeck,
        toggleSelection,
        handleCardClick,
        handleMouseDown,
        handleMouseUp,
        clearSelection,
        handleDragStart,
        handleDrop,
        handleDragOver,
        handleDragLeave,
        handleLeftDrop,
        handleLeftDragOver,
        handleLeftDragLeave,
        deckContextMenu,
        openDeckContextMenu,
        closeDeckContextMenu,
        handleDeckContextAction,
        undo,
        redo,
        resetHistory,
        markTimelineAction,
        consumeTimelineAction,
        withTimelineBatch,
        recordHistory,
        markActiveTabDirty,
        clearActiveTabDirty,
        activateDeckTab,
        closeDeckTab,
        openWorkspaceTab,
        openImportedDeckTab,
        bindActiveTabToWorkspace,
        getDeckTabSourceLabel,
        getDeckTabSourceIcon
    };
}
