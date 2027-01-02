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
    let pressedId = null;
    let activationSeq = 0;
    const activeDeckTab = computed(() => deckTabs.value.find(tab => tab?.id === activeDeckTabId.value) || null);
    const deckTabsForDisplay = computed(() => deckTabs.value.filter(tab => tab?.id));
    const editable = tab => !!tab && !tab.locked && !tab.readOnly && tab === activeDeckTab.value;
    const canvasEditable = computed(() => editable(activeDeckTab.value));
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
            if (!editable(activeDeckTab.value) || !!value === (state().meta.format !== 'free')) return;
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
        const target = captureTarget(), visit = activationSeq;
        const tx = { tab, draft: { deck: tab.deck.slice(), meta: copy(tab.meta), title: tab.title } };
        batch = tx;
        let result;
        try { result = callback(); }
        finally { batch = null; }
        if (tx.failed || result === false || visit !== activationSeq || !matchesTarget(target)) return false;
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
        clearSelection();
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

    // The file was named outside the edit timeline (Save As or workspace
    // rename). Card undo/redo must never rename that document on the next PUT.
    // Inline title edits made later are still ordinary, undoable commands.
    const adoptDocumentTitle = (tab, name) => {
        if (!tab || !name) return;
        tab.title = name;
        for (const entry of tab.history) entry.title = name;
    };
    const bindActiveTabToWorkspace = (item) => {
        const tab = activeDeckTab.value;
        if (!editable(tab) || !item) return null;
        tab.source = 'workspace';
        tab.workspaceItem = item;
        tab.workspaceItemId = item.id;
        adoptDocumentTitle(tab, item.name);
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
    const pendingQty = meta => (meta?.unresolved || []).reduce((n, row) => n + row.qty, 0);
    const canvasTotal = computed(() => totalCards.value + pendingQty(activeDeckTab.value?.meta));

    const getCountColorClass = computed(() =>
        isStandardMode.value
            ? (canvasTotal.value === 60 ? 'text-green-400' : canvasTotal.value > 60 ? 'text-red-400' : 'text-white')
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
        if (card.catalogMissing) return 'pending';
        const cardType = String(card.card_type || card.card_supertype || card.supertype || '').toLowerCase();
        const subType = String(card.sub_type || card.card_subtype || card.subtype || '').toLowerCase();
        const text = `${cardType} ${subType}`;
        // 「寶可夢道具」不是寶可夢。未補面的印刷亦不能算作訓練家。
        if (/tool|道具|stadium|競技場|場地|スタジアム|どうぐ/.test(text)) return '道具・場地';
        if (/pok[eé]mon|寶可夢|ポケモン/.test(cardType)) return 'Pokemon';
        if (/supporter|支援者|サポート/.test(text)) return '支援者';
        if (/item|物品|グッズ/.test(text)) return '物品';
        if (/trainer|訓練家|トレーナー/.test(cardType)) return '其他訓練家';
        if (/energy|能量|エネルギー/.test(text)) return 'Energy';
        return 'pending';
    };
    const normPrintId = id => codec.printKey(String(id ?? '').trim());
    const printKey = card => normPrintId(codec.printingId(card));
    // One index per edit, shared by search, the inspector and both compact views.
    const prints = computed(() => {
        const map = new Map();
        for (const card of deck.value) {
            const id = printKey(card);
            if (!map.has(id)) map.set(id, []);
            map.get(id).push(card);
        }
        return map;
    });
    const getCardCountById = cardId => prints.value.get(normPrintId(cardId))?.length || 0;
    const printCount = card => getCardCountById(printKey(card));
    const removePrint = card => {
        const last = prints.value.get(printKey(card))?.at(-1);
        return last ? removeCardInstance(last.uniqueId) : false;
    };
    const displayGroups = {
        Pokemon: ['寶可夢', 'pets', 'pokemon'], '支援者': ['支援者', 'person', 'trainers'],
        '物品': ['物品', 'inventory_2', 'trainers'], '道具・場地': ['道具・場地', 'stadium', 'trainers'],
        '其他訓練家': ['其他訓練家', 'school', 'trainers'], Energy: ['能量', 'bolt', 'energy'],
        pending: ['待核對印刷', 'help', 'unresolved']
    };
    const orderedCanvas = computed(previous => {
        const epoch = activeDeckTab.value?.historyToken;
        const buckets = Object.fromEntries(Object.keys(displayGroups).map(key => [key, []]));
        for (const card of deck.value) buckets[getDeckDisplayGroup(card)].push(card);
        const groups = {};
        for (const [key, bucket] of Object.entries(buckets)) {
            if (!bucket.length) continue;
            // 同一組仍是原來的印刷時，加減不要即時重排，以免連按時改到鄰卡。
            const old = previous?.epoch === epoch ? previous?.groups[key] : null;
            const rank = new Map(old?.map((card, index) => [printKey(card), index]));
            if (old && rank.size === new Set(bucket.map(printKey)).size && bucket.every(c => rank.has(printKey(c)))) {
                groups[key] = bucket.sort((a, b) => rank.get(printKey(a)) - rank.get(printKey(b)));
                continue;
            }
            const counts = new Map();
            for (const card of bucket) if (!counts.has(printKey(card))) counts.set(printKey(card), getSameNameCount(card));
            groups[key] = bucket.sort((a, b) => counts.get(printKey(b)) - counts.get(printKey(a)) ||
                getCardDisplayName(a).localeCompare(getCardDisplayName(b), 'zh-Hant') ||
                printKey(a).localeCompare(printKey(b)));
        }
        return { epoch, groups };
    });
    const groupedDeckDisplay = computed(() => orderedCanvas.value.groups);
    const stats = computed(() => {
        const s = { pokemon: 0, trainers: 0, energy: 0 };
        for (const [type, cards] of Object.entries(groupedDeckDisplay.value)) {
            if (type !== 'pending') s[displayGroups[type][2]] += cards.length;
        }
        return s;
    });
    const unknownCount = computed(() => groupedDeckDisplay.value.pending?.length || 0);
    // Hints only: server validation (including reprints) remains authoritative.
    const specialRule = card => {
        const tags = [card.sub_type, card.card_subtype, card.card_type, card.rule_text, card.rarity].join(' ');
        if (card.ace_spec || card.is_ace_spec || card.aceSpec || card.rarity === 'ACE' ||
            /ace[ -]?spec|エーススペック|ace規格/i.test(tags) ||
            /^(極限腰帶|能量輸送PRO|遺產能量|不公印章|新衝天能量|ネオアッパーエネルギー|Neo Upper Energy|大師球|頂尖捕捉器|英雄斗篷)$/.test(card.name)) return 'ACE SPEC';
        if (getDeckDisplayGroup(card) === 'Pokemon' && (card.radiant || card.is_radiant ||
            [card.name, card.sub_type, card.japanese_name, card.chinese_name].some(n => /^(光輝|輝耀|かがやく|radiant)/i.test(n)))) return '光輝';
        return '';
    };
    const deckProfile = computed(() => {
        const profile = { '基礎': 0, '一階': 0, '二階': 0, 'ACE SPEC': 0, '光輝': 0 };
        for (const card of deck.value) {
            const type = getDeckDisplayGroup(card);
            if (type === 'pending') continue;
            const rule = specialRule(card);
            if (rule) profile[rule]++;
            if (type !== 'Pokemon') continue;
            const stage = [card.sub_type, card.card_subtype, card.evolution_stage, card.stage].join(' ').normalize('NFKC');
            if (/basic|基礎|たね/i.test(stage)) profile['基礎']++;
            else if (/stage ?1|[１1一]階|1進化/i.test(stage)) profile['一階']++;
            else if (/stage ?2|[２2二]階|2進化/i.test(stage)) profile['二階']++;
        }
        return profile;
    });

    // The face lookup already validates the requested printings. Keep that result,
    // using actual quantities but never sending order, titles, notes or unresolved text.
    const quantities = cards => {
        const counts = new Map();
        for (const card of cards) {
            const id = codec.printingId(card);
            counts.set(id, (counts.get(id) || 0) + 1);
        }
        return counts;
    };
    const hydrateCanvas = async cards => {
        const counts = quantities(cards);
        if (counts.size > 256) return { cards: await codec.hydrate(cards) }; // already oversized
        const content = Array.from(counts, ([printingId, qty]) => ({ printingId, qty }));
        const response = await fetch('/api/deck/validate', { method: 'POST', cache: 'no-store',
            headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ content, include_faces: true }) });
        const data = await response.json();
        const record = obj => obj && typeof obj === 'object' && !Array.isArray(obj);
        if (!response.ok || data?.success !== true || !record(data.faces) || !record(data.validation)) throw Error('未能核對卡庫');
        const faces = new Map();
        for (const id of counts.keys()) {
            const face = codec.checkedFace(data.faces[id], id);
            if (face) faces.set(id, face);
        }
        return { validation: data.validation, cards: cards.map(card => {
            const printingId = codec.printingId(card), face = faces.get(printingId);
            return face ? { ...card, ...face, uniqueId: card.uniqueId, catalogMissing: false } :
                { ...card, printingId, name: card.name || printingId, catalogMissing: true };
        }) };
    };

    // Ephemeral, tab-local evidence only. A rotation follows an exact printing
    // through undo/redo; a deck-wide violation must match ALL quantities.
    const canvasMarks = ref('');
    const evidence = Vue.reactive(new WeakMap());
    const signature = counts => JSON.stringify([...counts.keys()].sort().map(id => [id, counts.get(id)]));
    const currentEvidence = tab => {
        const saved = evidence.get(tab);
        if (saved && saved.epoch === tab.historyToken && saved.session === tab.sessionId &&
            saved.marks === canvasMarks.value) return saved;
    };
    const acceptFormatReport = (cards, report, tab = activeDeckTab.value) => {
        if (!tab || tab.readOnly || !cards?.length || report?.format !== 'standard' || report.structure_ok !== true ||
            typeof report.ok !== 'boolean' || !Array.isArray(report.violations) || !Array.isArray(report.unverified_cards) ||
            (report.ok && (report.violations.length || report.unverified_cards.length))) return;
        const counts = quantities(cards), inTab = cards === tab.deck ? counts : quantities(tab.deck);
        const pending = report.total_cards - cards.length;
        if (!Number.isSafeInteger(report.total_cards) || pending < 0 || pending > pendingQty(tab.meta) ||
            [...counts].some(([id, n]) => !id || (inTab.get(id) || 0) < n)) return;
        if (report.lines != null) {
            if (!Array.isArray(report.lines)) return;
            const remaining = new Map(counts);
            remaining.set('', pending);
            for (const row of report.lines) {
                if (!Number.isSafeInteger(row?.qty) || row.qty < 1 || !remaining.has(row.printingId)) return;
                remaining.set(row.printingId, remaining.get(row.printingId) - row.qty);
            }
            if ([...remaining.values()].some(n => n !== 0)) return;
        }
        const season = /:standard:([A-Z]*)$/.exec(report.rules_version);
        if (season) {
            // A slow background tab must not roll the active tab back to a different season.
            if (!season[1] || (tab !== activeDeckTab.value && canvasMarks.value && season[1] !== canvasMarks.value)) return;
            canvasMarks.value = season[1];
        }
        const saved = currentEvidence(tab) || { epoch: tab.historyToken, session: tab.sessionId,
            marks: canvasMarks.value, prints: new Map(), complete: new Map() };
        const unknown = new Set(report.unverified_cards.map(row => row?.printingId));
        const rotated = new Set(report.violations.filter(v => v?.code === 'rotation').map(v => v.printingId));
        for (const id of counts.keys()) saved.prints.set(id, unknown.has(id) ? 'unknown' : rotated.has(id) ? 'rotation' : 'checked');
        if (cards.length === 60 && !pending) {
            const violation = report.violations.some(v => {
                if (v?.code === 'no_basic_pokemon') return !unknown.size;
                if (v?.code === 'max_copies') return counts.has(v.printingId) && !unknown.has(v.printingId);
                return v?.code === 'ace_spec_limit' || v?.code === 'radiant_limit';
            });
            saved.complete.set(signature(counts), violation);
            if (saved.complete.size > 50) saved.complete.delete(saved.complete.keys().next().value);
        }
        evidence.set(tab, saved);
    };
    const canvasFormat = computed(() => {
        const tab = activeDeckTab.value;
        const result = { warning: false, needsMarks: false, candidates: [] };
        if (!tab || tab.readOnly || tab.hydrating) return result;
        if (canvasTotal.value > 60) return { ...result, warning: true };
        const saved = currentEvidence(tab), marks = canvasMarks.value;
        const seen = new Set();
        let certain = !tab.hydrateIssue && !unknownCount.value;
        for (const card of tab.deck) {
            const id = codec.printingId(card);
            if (seen.has(id)) continue;
            seen.add(id);
            const status = saved?.prints.get(id);
            if (status === 'rotation') result.warning = true;
            if (status === 'unknown') certain = false;
            if (status || card.catalogMissing || codec.isBasicEnergy(card)) continue;
            const foreign = card.language === 'jp' || ['provisional', 'tcgdex'].includes(card.source) ||
                [id, card.card_id, card.legacy_card_id].some(s => /^(jp|prov_|prov:)/i.test(s));
            if (foreign && card.legality_verified !== true) { certain = false; continue; }
            if (typeof card.rotation === 'boolean') { result.warning ||= card.rotation; continue; }
            const siblings = Array.isArray(card.regulation_marks) ? card.regulation_marks : null;
            // Foreign faces can have a different printed letter. Only their
            // official same-rule TW siblings count towards this format.
            const letters = (foreign ? siblings || [] : [card.regulation_mark, card.regulationMark, ...(siblings || [])])
                .map(m => String(m || '').trim().toUpperCase()).filter(m => /^[A-Z]$/.test(m));
            if (!letters.length) { certain = false; continue; }
            if (!marks) { result.needsMarks = true; continue; }
            if (letters.some(m => marks.includes(m))) continue;
            // A slim search face has only its own mark. A same-rule official
            // reprint can still make it legal; never infer this from the name.
            if (siblings) result.warning = true;
            else result.candidates.push(id);
        }
        if (tab.deck.length === 60) {
            const violation = saved?.complete.get(signature(quantities(tab.deck)));
            if (violation != null) result.warning ||= violation;
            else if (certain) {
                const p = deckProfile.value;
                result.warning ||= p['ACE SPEC'] > 1 || p['光輝'] > 1 ||
                    [...copyCounts.value.limited.values()].some(n => n > 4) ||
                    (!p['基礎'] && stats.value.pokemon === p['一階'] + p['二階']);
            }
        }
        return result;
    });

    const addLimit = card => {
        if (!canvasEditable.value) return activeDeckTab.value?.locked ? '處理中，請稍候' : '唯讀';
        if (!card || card.missing || card.catalogMissing || !codec.printingId(card)) return '請先核對印刷編號';
        if (activeDeckTab.value.hydrating && getDeckDisplayGroup(card) === 'pending') return '正在載入卡面';
        if (canvasTotal.value >= 10000) return '已達可儲存的張數上限';
        if (!isStandardMode.value) return '';
        if (canvasTotal.value >= 60) return '牌組已滿 60 張';
        if (!codec.isBasicEnergy(card) && getSameNameCount(card) >= 4) return '同名已滿 4 張';
        return '';
    };
    const deckView = ref('grid');
    const viewOptions = { grid: ['逐張卡圖', 'grid_view'], stack: ['按印刷合併', 'stacks'], list: ['緊湊清單', 'view_list'] };
    const visibleLimit = ref(120);
    const canvasGroups = computed(() => {
        const groups = {};
        for (const [type, group] of Object.entries(groupedDeckDisplay.value)) {
            const cards = deckView.value === 'grid' ? group : group.filter(card => prints.value.get(printKey(card))[0] === card);
            if (cards.length) groups[type] = { cards: cards.slice(0, visibleLimit.value), more: Math.max(0, cards.length - visibleLimit.value) };
        }
        return groups;
    });
    const draggingDeck = ref(false);
    let drag = null;
    const endDrag = () => {
        drag = null;
        draggingDeck.value = isDragOver.value = isLeftDragOver.value = false;
    };
    const getGroupCount = arr => arr.length;
    const getCardCountInDeck = name => getSameNameCount(typeof name === 'object' ? name : { name });
    const getCardLimitLabel = card => {
        const limit = codec.isBasicEnergy(card) || !isStandardMode.value ? '' : ' / 4';
        return `本印刷 ${getCardCountById(codec.printingId(card))} · 同名 ${getSameNameCount(card)}${limit}`;
    };
    const checkDeckLimits = (cards, meta = state()?.meta) => {
        const total = cards.length + pendingQty(meta);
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
        if (!card || card.missing || card.catalogMissing || !codec.printingId(card)) return reject('未能辨識卡片的印刷 ID。');
        const cards = state().deck.slice();
        const index = afterId == null ? cards.length : cards.findIndex(c => c.uniqueId === afterId) + 1;
        if (afterId != null && !index) return reject();
        if (!Number.isSafeInteger(count) || count < 1 || cards.length + count > 10000) return reject('張數無效。');
        if (state().meta.format !== 'free' && cards.length + count + pendingQty(state().meta) > 60) return reject('標準牌組最多 60 張（包括未解行）。');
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
    let replacementSeq = 0;
    const replacePrinting = (tabId, instanceId, targetPrintingId, targetCard = null) => {
        const tab = activeDeckTab.value;
        if (!editable(tab) || tab.id !== tabId) return reject('分頁已切換或不能編輯。');
        const index = state().deck.findIndex(c => c.uniqueId === instanceId);
        if (index < 0) return reject('原卡已不存在。');
        const original = state().deck[index];
        const id = typeof targetPrintingId === 'object' ? codec.printingId(targetPrintingId) : String(targetPrintingId || '').trim();
        const request = ++replacementSeq;
        if (!id || normPrintId(id) === printKey(original)) return reject();
        const card = targetCard || (typeof targetPrintingId === 'object' ? targetPrintingId : null);
        if (!card) {
            if (batch) return reject('批次操作前請先載入卡面。');
            const target = captureTarget();
            const visit = activationSeq;
            const current = () => request === replacementSeq && visit === activationSeq && matchesTarget(target) && editable(tab);
            return hydrateCanvas([codec.instance({ printingId: id })]).then(({ cards: [fresh], validation }) => {
                if (!current()) return false;
                if (!fresh?.name || fresh.catalogMissing) return reject('未能取得指定印刷。');
                const replaced = replacePrinting(tabId, instanceId, id, fresh);
                if (replaced) acceptFormatReport([fresh], validation);
                return replaced;
            }).catch(error => current() && reject(error.message));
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

    // 只有畫布處理焦點和鍵盤；分頁啟用及關閉仍由工作區執行。
    const canvasRoot = ref(null);
    const find = selector => canvasRoot.value?.querySelector(selector);
    const failedArt = ref(new Set());
    const artFailed = (event, card) => {
        if (canvasRoot.value?.contains(event.target)) failedArt.value.add(card.image_url);
    };
    const canvasButtons = () => Array.from(canvasRoot.value?.querySelectorAll('.tile-open') || []);
    const afterRender = fn => {
        const visit = activationSeq;
        Vue.nextTick(() => { if (visit === activationSeq && canvasRoot.value) fn(); });
    };
    const navigateCanvasTabs = (event, tab, activate) => {
        const tabs = deckTabsForDisplay.value;
        const index = tabs.indexOf(tab);
        const next = { Home: 0, End: tabs.length - 1, ArrowLeft: (index + tabs.length - 1) % tabs.length,
            ArrowRight: (index + 1) % tabs.length }[event.key];
        if (!Number.isInteger(next) || event.altKey || event.ctrlKey || event.metaKey) return;
        event.preventDefault();
        activate(tabs[next].id);
        afterRender(() => find('.deck-tab.current .tab-open')?.focus());
    };
    const closeCanvasTab = async (tab, close) => {
        if (tab.locked) return;
        const owner = tab.sessionId;
        await close(tab.id);
        if (owner !== activeDeckTab.value?.sessionId || !canvasRoot.value) return;
        afterRender(() => {
            if (document.activeElement === document.body || document.activeElement?.closest('.tab-x')) {
                find('.deck-tab.current .tab-open')?.focus();
            }
        });
    };
    const focusSurvivor = (id, index) => afterRender(() => {
        const nodes = canvasButtons();
        const focus = nodes.find(el => el.dataset.instance === id) || nodes[Math.min(index, nodes.length - 1)];
        (focus || find('.empty-deck button, .pending-lines button') || find('.tab-open[aria-current]'))?.focus();
    });

    // 逐張檢視選實例，合併檢視選同一印刷的整疊。跨檢視仍以實例記錄。
    const choosing = ref(false);
    const canvasSelecting = computed(() => canvasEditable.value && (choosing.value || selectedCards.value.size > 0));
    const selectedPrints = computed(() => {
        const map = new Map();
        for (const card of deck.value) {
            if (!selectedCards.value.has(card.uniqueId)) continue;
            const key = printKey(card);
            map.set(key, (map.get(key) || 0) + 1);
        }
        return map;
    });
    const selectedCount = card => deckView.value === 'grid' ? Number(selectedCards.value.has(card.uniqueId)) :
        selectedPrints.value.get(printKey(card)) || 0;
    const tileCount = card => deckView.value === 'grid' ? 1 : printCount(card);
    const toggleSelection = uniqueId => {
        if (!canvasEditable.value || !deck.value.some(c => c.uniqueId === uniqueId)) return;
        if (selectedCards.value.has(uniqueId)) selectedCards.value.delete(uniqueId);
        else selectedCards.value.add(uniqueId);
    };
    const toggleTile = card => {
        if (!canvasEditable.value) return;
        if (deckView.value === 'grid') return toggleSelection(card.uniqueId);
        const copies = prints.value.get(printKey(card));
        if (!copies?.some(c => c.uniqueId === card.uniqueId)) return;
        const remove = selectedCount(card) === copies.length;
        for (const c of copies) {
            if (remove) selectedCards.value.delete(c.uniqueId);
            else selectedCards.value.add(c.uniqueId);
        }
    };
    const toggleAllCards = () => {
        if (!canvasSelecting.value) return;
        choosing.value = true;
        selectedCards.value = new Set(selectedCards.value.size === totalCards.value ? [] : deck.value.map(c => c.uniqueId));
    };
    const clearSelection = () => {
        choosing.value = false;
        selectedCards.value.clear();
    };
    const setCanvasSelection = enabled => {
        if (enabled && canvasEditable.value) {
            choosing.value = true;
            afterRender(() => find('.canvas-cancel')?.focus({ preventScroll: true }));
        } else {
            clearSelection();
            afterRender(() => find('.canvas-select')?.focus({ preventScroll: true }));
        }
    };
    const handleCardClick = (card, openModalCallback) => {
        if (pressedId === card.uniqueId) {
            pressedId = null;
            return;
        }
        if (canvasSelecting.value) toggleTile(card);
        else if (deck.value.some(c => c.uniqueId === card.uniqueId)) openModalCallback?.(card);
    };
    const handleMouseDown = uniqueId => {
        handleMouseUp();
        pressedId = null;
        if (!canvasEditable.value || canvasSelecting.value) return;
        const tab = activeDeckTab.value;
        longPressTimer = setTimeout(() => {
            const card = tab.deck.find(c => c.uniqueId === uniqueId);
            if (!editable(tab) || !card) return;
            toggleTile(card);
            pressedId = uniqueId;
            navigator.vibrate?.(30);
        }, 500);
    };
    const handleMouseUp = () => {
        if (longPressTimer) clearTimeout(longPressTimer);
        longPressTimer = null;
    };
    const removeCanvasCard = (card, alwaysAsk = false) => {
        const tab = activeDeckTab.value;
        if (!editable(tab) || !tab.deck.includes(card)) return false;
        if ((alwaysAsk || printCount(card) === 1) &&
            !confirm(`從「${tab.title}」移除 1 張「${getCardDisplayName(card)}」（${codec.printingId(card)}）？`)) return false;
        const index = canvasButtons().findIndex(el => el.dataset.instance === card.uniqueId);
        if (!removeCardInstance(card.uniqueId)) return false;
        if (index >= 0) focusSurvivor(card.uniqueId, index);
        return true;
    };
    const deleteSelection = () => {
        const tab = activeDeckTab.value;
        if (!editable(tab) || !tab.selectedCards.size) return false;
        const cards = tab.deck.filter(c => !tab.selectedCards.has(c.uniqueId));
        const count = tab.deck.length - cards.length;
        if (!count || !confirm(`從「${tab.title}」移除所選的 ${count} 張？移除後餘下 ${cards.length + pendingQty(tab.meta)} 張。`)) return false;
        const index = canvasButtons().findIndex(el => tab.selectedCards.has(el.dataset.instance));
        if (!commit(tab, { deck: cards }, `移除所選的 ${count} 張`)) return false;
        clearSelection();
        focusSurvivor(null, Math.max(0, index));
        return true;
    };

    // 清單直接輸入最終張數。減量只移除最後的實例，保留其他卡的相對次序。
    const amount = Vue.reactive({ id: null, text: '', error: '' });
    const cancelAmount = (focus = true) => {
        const id = amount.id;
        amount.id = null;
        if (focus && id) focusSurvivor(id, 0);
    };
    const editAmount = card => {
        if (!canvasEditable.value || canvasSelecting.value || !deck.value.includes(card)) return;
        Object.assign(amount, { id: card.uniqueId, text: String(printCount(card)), error: '' });
        afterRender(() => {
            const input = find('.amount-form input');
            input?.focus();
            input?.select();
        });
    };
    const applyAmount = card => {
        if (!canvasEditable.value || amount.id !== card.uniqueId || !deck.value.includes(card)) return;
        const input = amount.text.trim();
        const n = Number(input), before = printCount(card);
        if (!/^\d+$/.test(input) || !Number.isSafeInteger(n) || n > 10000) {
            amount.error = '請輸入 0 至 10000 的整數。';
            return;
        }
        if (n === before) return cancelAmount();
        const delta = n - before;
        const index = canvasButtons().findIndex(el => el.dataset.instance === card.uniqueId);
        if (delta > 0) {
            amount.error = addLimit(card) || checkDeckLimits(deck.value.concat(Array(delta).fill(card)));
            if (amount.error || !addCopies(card, delta, card.uniqueId)) return;
        } else {
            if (!confirm(`「${getCardDisplayName(card)}」（${codec.printingId(card)}）由 ${before} 張減至 ${n} 張？`)) return;
            const removed = new Set(prints.value.get(printKey(card)).slice(n).map(c => c.uniqueId));
            if (!commit(activeDeckTab.value, { deck: deck.value.filter(c => !removed.has(c.uniqueId)) },
                `移除 ${-delta} 張 ${getCardDisplayName(card)}`)) return;
        }
        focusSurvivor(card.uniqueId, index);
    };

    // 未解行仍保留原文及數量。只認玩家明確輸入、卡庫能逐一核實的印刷編號。
    const pendingEdit = ref(null);
    const startPending = row => {
        const tab = activeDeckTab.value;
        if (!editable(tab) || !tab.meta.unresolved?.includes(row)) return;
        pendingEdit.value = { row, id: '', busy: false, error: '', face: null };
        afterRender(() => find('.pending-form input')?.focus());
    };
    const checkPending = async () => {
        const edit = pendingEdit.value;
        if (!edit || edit.busy || !canvasEditable.value) return;
        const id = edit.id.trim();
        if (!id) return;
        edit.busy = true;
        edit.error = '';
        edit.face = edit.validation = null;
        try {
            const { cards: [card], validation } = await hydrateCanvas([codec.instance({ printingId: id })]);
            if (pendingEdit.value !== edit || edit.id.trim() !== id || !canvasEditable.value) return;
            if (card?.catalogMissing || card?.missing || !card?.name || codec.printingId(card) !== id) {
                edit.error = '找不到這個印刷編號，請核對後再試。';
            } else { edit.face = card; edit.validation = validation; }
        } catch {
            edit.error = '未能連接卡庫。原文已保留，請重試。';
        } finally { edit.busy = false; }
    };
    const finishPending = (row, remove = false) => {
        const tab = activeDeckTab.value;
        if (!editable(tab) || !tab.meta.unresolved?.includes(row)) return;
        const meta = { ...tab.meta, unresolved: tab.meta.unresolved.filter(r => r !== row) };
        let cards = tab.deck;
        const edit = pendingEdit.value;
        if (remove) {
            if (!confirm(`從「${tab.title}」移除待核對的「${row.name}」共 ${row.qty} 張？`)) return;
        } else {
            if (edit?.row !== row || !edit.face || edit.busy || edit.id.trim() !== codec.printingId(edit.face)) return;
            cards = cards.concat(Array.from({ length: row.qty }, () => codec.instance(edit.face)));
            edit.error = checkDeckLimits(cards, meta);
            if (edit.error) return;
        }
        if (commit(tab, { deck: cards, meta }, `${remove ? '移除未解行' : '配對印刷'}：${row.name} × ${row.qty}`)) {
            if (!remove) acceptFormatReport([edit.face], edit.validation);
            afterRender(() => (find('.pending-lines button') || find('.tile-open') || find('.empty-deck button'))?.focus());
        }
    };

    const locatePrinting = id => {
        const card = prints.value.get(normPrintId(id))?.[0];
        if (!card) return;
        const group = groupedDeckDisplay.value[getDeckDisplayGroup(card)];
        visibleLimit.value = Math.max(visibleLimit.value, group.indexOf(card) + 1);
        afterRender(() => {
            const node = canvasButtons().find(el => el.dataset.instance === card.uniqueId);
            node?.scrollIntoView({ block: 'center' });
            node?.focus({ preventScroll: true });
        });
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
        if (event.pointerType === 'touch') return;
        handleMouseUp();
        if (!canvasEditable.value || !deck.value.includes(card)) return;
        const rect = event.currentTarget?.getBoundingClientRect();
        Object.assign(deckContextMenu, { visible: true, card, index, tabId: activeDeckTabId.value,
            x: Math.max(8, Math.min(event.clientX || rect?.left || 0, window.innerWidth - 232)),
            y: Math.max(8, Math.min(event.clientY || rect?.top || 0, window.innerHeight - 240)) });
        afterRender(() => find('.canvas-menu button:not(:disabled)')?.focus({ preventScroll: true }));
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
        focusSurvivor(card.uniqueId, 0);
        switch (action) {
            case 'delete': {
                return selectedCount(card) ? deleteSelection() : removeCanvasCard(card, true);
            }
            case 'select': return toggleTile(card);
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
    const canvasKey = (event, card) => {
        if (event.altKey || event.metaKey || event.ctrlKey || event.isComposing) return;
        pressedId = null;
        const key = event.key;
        if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(key)) {
            event.preventDefault();
            const nodes = canvasButtons(), from = event.currentTarget;
            const i = nodes.indexOf(from);
            const cols = from.closest('.deck-grid').querySelectorAll('.tile-open');
            let width = 1;
            while (width < cols.length && cols[width].parentElement.offsetTop === cols[0].parentElement.offsetTop) width++;
            const to = { ArrowLeft: i - 1, ArrowRight: i + 1, ArrowUp: i - width, ArrowDown: i + width,
                Home: 0, End: nodes.length - 1 }[key];
            nodes[Math.max(0, Math.min(to, nodes.length - 1))]?.focus();
            return;
        }
        if (key === ' ') event.preventDefault();
        if (!canvasEditable.value) return;
        if (key === 'ContextMenu' || (event.shiftKey && key === 'F10')) {
            event.preventDefault();
            return openDeckContextMenu(event, card, deck.value.indexOf(card));
        }
        if (![' ', 'Delete', '+', '-'].includes(key)) return;
        event.preventDefault();
        if (event.repeat) return;
        if (key === ' ') toggleTile(card);
        else if (key === 'Delete') {
            if (canvasSelecting.value) deleteSelection();
            else removeCanvasCard(card, true);
        } else if (!canvasSelecting.value) {
            if (key === '-') removeCanvasCard(card);
            else if (!addLimit(card)) addCopies(card, 1, card.uniqueId);
        }
    };
    const escapeCanvas = event => {
        if (event.isComposing) return;
        if (deckContextMenu.visible) {
            focusSurvivor(deckContextMenu.card.uniqueId, 0);
            closeDeckContextMenu();
        } else if (amount.id) cancelAmount();
        else if (pendingEdit.value) pendingEdit.value = null;
        else if (canvasSelecting.value) setCanvasSelection(false);
        else return;
        event.preventDefault();
    };

    const handleDragStart = (e, card, source) => {
        handleMouseUp();
        if (!canvasEditable.value || (source === 'deck' && (canvasSelecting.value || !deck.value.includes(card)))) {
            e.preventDefault?.();
            return;
        }
        // 拖曳只傳一次性代號；不接受其他視窗送來的卡片或刪除指令。
        drag = { token: makeId(), source, card, target: captureTarget() };
        e.dataTransfer.setData('application/json', JSON.stringify({ token: drag.token, source }));
        draggingDeck.value = source === 'deck';
        e.dataTransfer.effectAllowed = source === 'deck' ? 'move' : 'copy';
    };
    const droppedCard = (e, expected) => {
        try {
            const { token, source } = JSON.parse(e.dataTransfer.getData('application/json'));
            return drag && drag.token === token && drag.source === expected && source === expected &&
                canvasEditable.value && matchesTarget(drag.target) ? drag.card : null;
        } catch { return null; } finally { endDrag(); }
    };
    Vue.watch([activeDeckTab, () => activeDeckTab.value?.historyToken, () => activeDeckTab.value?.sessionId, canvasEditable], () => {
        ++activationSeq;
        endDrag();
        handleMouseUp();
        pressedId = pendingEdit.value = null;
        choosing.value = false;
        cancelAmount(false);
        closeDeckContextMenu();
    }, { flush: 'sync' });
    Vue.watch([activeDeckTab, deckView], () => {
        visibleLimit.value = 120;
        failedArt.value.clear();
        closeDeckContextMenu();
    }, { flush: 'sync' });
    Vue.watch([() => activeDeckTab.value?.editSeq, deckView, canvasSelecting], () => {
        pendingEdit.value = null;
        cancelAmount(false);
    }, { flush: 'sync' });
    Vue.onUnmounted?.(handleMouseUp);

    const handleDragOver = () => { isDragOver.value = drag?.source === 'search' && canvasEditable.value; };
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
        if (card) removeCanvasCard(card, true);
    };

    return {
        canvasRoot, canvasTotal, canvasEditable, unknownCount, getCardDisplayName, navigateCanvasTabs, closeCanvasTab, failedArt, artFailed,
        canvasSelecting, selectedCount, tileCount, toggleAllCards, setCanvasSelection, removeCanvasCard, canvasKey, escapeCanvas,
        amount, editAmount, applyAmount, cancelAmount, pendingEdit, startPending, checkPending, finishPending,
        canvasFormat, acceptFormatReport, canvasMarks, hydrateCanvas, locatePrinting,
        createDeckTab, onEdit, captureTarget, matchesTarget, adoptDocumentTitle,
        addCopies, appendInstances, replacePrinting, samePrintingRules, checkDeckLimits, applyDeckDiff,
        getCardLimitLabel, getSameNameCount, printCount, removePrint, specialRule, addLimit, deckProfile,
        displayGroups, deckView, viewOptions, canvasGroups, visibleLimit, draggingDeck, endDrag, droppedCard,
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
        clearSelection, deleteSelection,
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
