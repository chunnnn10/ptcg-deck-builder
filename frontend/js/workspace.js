// Workspace owns the binding between an editor draft and a versioned item.
// deck_manager owns edits/history; loading or focusing a tab is NOT an edit.
function useWorkspace(deck, currentDeckName, isAuthenticated, options = {}) {
    const { ref, reactive, computed, watch } = Vue;
    const { itemPath, encode, uid, version, required, problem, checkItem, checkWrite } = EditorAPI;
    const dm = options.deckSession;
    const active = dm.activeDeckTab;
    const tabs = dm.deckTabs;
    const byId = id => tabs.value.find(t => t.id === id);
    const bound = id => id && tabs.value.find(t => t.workspaceItemId === id);
    const currentItem = computed(() => active.value?.workspaceItem || null);
    const hasUnsavedChanges = computed(() => !!active.value?.dirty);
    const workspaceVisible = ref(true);
    const workspaceTree = ref([]);
    const workspaceLoading = ref(false);
    const treeIssue = ref('');
    const expandedFolders = ref(new Set());
    const workspaceError = ref('');
    const storageWarning = ref('');
    const sessionExpired = ref(false);
    const isWorkspaceAvailable = computed(() => isAuthenticated.value && !sessionExpired.value);
    const wsContextMenu = reactive({ visible: false, item: null, x: 0, y: 0 });
    // app.js observes show* refs to trap and return focus, including on Escape.
    const showWsMenu = computed(() => wsContextMenu.visible);
    const wsModal = reactive({ visible: false, busy: false });
    const wsViewport = ref(null);
    const wsView = ref('cloud'), wsQuery = ref(''), wsSort = ref('original');
    const wsOpening = ref(null), wsOpenError = ref(null), wsRecent = ref([]);
    const wsHistory = ref(true);
    const timelineEntries = computed(() => active.value?.timeline || []);
    const timelineLoading = computed(() => !!active.value?.timelineLoading);
    const timelineRestoring = computed(() => !!active.value?.restoring);
    const wsCanRestore = computed(() => {
        const tab = active.value;
        return isWorkspaceAvailable.value && !!tab?.workspaceItemId && !tab.readOnly && !tab.invalidParent &&
            !tab.paused && !tab.syncError && !tab.locked && !tab.restoring && !tab.timelineLoading;
    });
    const localDrafts = ref([]);
    const guestDrafts = ref([]);
    const deletingItem = ref(false);
    let ctx, guestJournal, resetting = false, focusSeq = 0, treeSeq = 0;
    const sessionId = ref('');
    const getSessionId = () => sessionId.value;
    const warn = () => { storageWarning.value = '無法完整存取瀏覽器儲存空間。離開前請匯出備份。'; };
    const notify = e => { workspaceError.value = e?.message || String(e); };
    const blocked = tab => !tab || !ctx.owns(tab) || tab.locked || tab.readOnly || ctx.deleting.has(tab.workspaceItemId);
    const cloud = () => {
        if (isWorkspaceAvailable.value && ctx.owner !== 'guest') return true;
        notify(sessionExpired.value ? problem(401) : '訪客只能儲存於此瀏覽器。登入後可自行選擇另存至帳戶。');
        return false;
    };
    const cloudIndex = computed(() => {
        const index = new Map();
        function visit(nodes, trail) {
            for (const node of nodes) {
                index.set(node.id, { node, trail });
                if (node.children?.length) visit(node.children, trail.concat(node));
            }
        }
        visit(workspaceTree.value, []);
        return index;
    });
    const findNode = id => cloudIndex.value.get(id)?.node;
    const pathText = nodes => nodes.map(n => n.name).join(' ／ ');
    function reveal(id, includeSelf = false) {
        const entry = cloudIndex.value.get(id);
        if (!entry) return;
        for (const folder of entry.trail) expandedFolders.value.add(folder.id);
        if (includeSelf && entry.node.type === 'folder') expandedFolders.value.add(id);
    }
    const wsCloudTree = computed(() => {
        const sort = wsSort.value;
        if (sort === 'original') return workspaceTree.value;
        const collator = new Intl.Collator('zh-HK', { numeric: true });
        const ordered = nodes => nodes.slice().sort((a, b) => sort === 'name' ? collator.compare(a.name, b.name) :
            (Date.parse(b.updated_at) || 0) - (Date.parse(a.updated_at) || 0))
            .map(n => n.children?.length ? { ...n, children: ordered(n.children) } : n);
        return ordered(workspaceTree.value);
    });
    const visibleTree = computed(() => {
        const rows = [];
        const visit = nodes => nodes.forEach(node => {
            rows.push(node);
            if (expandedFolders.value.has(node.id)) visit(node.children || []);
        });
        visit(wsCloudTree.value);
        return rows;
    });
    const formatTimelineTime = value => {
        const date = new Date(value);
        return !value || Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-HK', {
            month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'
        });
    };

    // Window-scoped identifiers only; titles and content come from the current
    // account's tree/journal. Never turn a recent entry into a write target.
    const recentKey = tab => tab.workspaceItemId ? `cloud:${tab.workspaceItemId}` : `local:${tab.localId}`;
    function noteVisit(tab, key = recentKey(tab)) {
        if (!ctx.owns(tab) || (!tab.workspaceItemId && !tab.dirty)) return;
        if (wsRecent.value[0] === key) return;
        wsRecent.value = [key, ...wsRecent.value.filter(k => k !== key)].slice(0, 30);
        ctx.journal.writeWindow('recent', wsRecent.value);
    }
    const plain = value => String(value || '').normalize('NFKC').toLowerCase().trim();
    const wsRows = computed(() => {
        const query = plain(wsQuery.value);
        const view = wsView.value;
        const rows = new Map();
        const add = row => rows.set(row.key, row);
        if (view !== 'local') {
            for (const { node, trail } of cloudIndex.value.values()) {
                if (view === 'recent' && node.type === 'folder') continue;
                add({ key: `cloud:${node.id}`, name: node.name, item: node,
                    info: pathText(trail) || (node.type === 'folder' ? '資料夾' : '我的雲端') });
            }
        }
        if (view !== 'cloud') {
            for (const tab of tabs.value) {
                if (!tab.dirty && (view !== 'recent' || !tab.workspaceItemId)) continue;
                const key = view === 'recent' ? recentKey(tab) : `local:${tab.localId}`;
                add({ key, tab, name: tab.title, item: view === 'recent' && findNode(tab.workspaceItemId),
                    info: `${tab.dirty ? (tab.workspaceItemId ? '未同步' : '本機') : tab.readOnly ? '唯讀' : '雲端'} · 已開啟` });
            }
            for (const draft of localDrafts.value) {
                add({ key: `local:${draft.draftId}`, draft, name: draft.title || '未命名牌組',
                    info: [draft.item ? '未同步' : '本機', formatTimelineTime(draft.time)].filter(Boolean).join(' · ') });
            }
            if (view === 'local') for (const draft of guestDrafts.value) {
                add({ key: `guest:${draft.draftId}`, draft, guest: true, name: draft.title || '未命名牌組', info: '訪客 · 開啟為副本' });
            }
        }
        const list = view === 'recent' ? wsRecent.value.map(k => rows.get(k)).filter(Boolean) : [...rows.values()];
        return list.filter(r => !query || plain(r.name).includes(query) || plain(r.info).includes(query));
    });
    function changeWsView(view) {
        cancelOpening();
        wsView.value = view;
        wsQuery.value = '';
        if (view !== 'cloud') refreshDrafts();
    }
    async function openWsRow(row, done) {
        const s = ctx;
        if (row.tab) {
            if (!ctx.owns(row.tab) || !activateDeckTab(row.tab.id)) return;
        } else if (row.draft) {
            if (!recoverLocalDraft(row.draft, !!row.guest)) return;
        } else if (row.item?.type === 'folder') {
            changeWsView('cloud');
            reveal(row.item.id, true);
            await Vue.nextTick();
            if (s.alive) {
                const index = visibleTree.value.findIndex(node => node.id === row.item.id);
                document.querySelectorAll('.ws-space .ws-tree .workspace-item')[index]?.focus();
            }
            return;
        } else if (!await openDeck(row.item)) return;
        if (s.alive) done?.();
    }
    function cancelOpening() {
        ++focusSeq;
        if (wsOpenError.value?.message === workspaceError.value) workspaceError.value = '';
        wsOpening.value = wsOpenError.value = null;
    }

    function remember() {
        if (resetting || !ctx.alive || ctx.initial) return;
        const opened = tabs.value.filter(t => t.dirty || t.workspaceItemId).map(t => ({
            draftId: t.localId, itemId: t.workspaceItemId, active: t.id === dm.activeDeckTabId.value
        }));
        // A pagehide halfway through reopening must not forget slower tabs.
        for (const info of ctx.reopening.values()) {
            if (!bound(info.itemId)) opened.push({ ...info, active: info.active && !opened.some(t => t.active) });
        }
        ctx.journal.writeWindow('open', opened);
    }

    function register(tab) {
        if (tab.sessionId === ctx.id) return;
        ctx.register(tab);
        if (tab.dirty && !tab.hasBackup && !resetting) ctx.journal.persist(tab);
    }

    function onEdit(tab, action) {
        if (!ctx.owns(tab)) return;
        if (tab === active.value) cancelOpening();
        tab.lastAction = action;
        tab.validation = null;
        tab.validationIssue = '';
        // A corrected payload can be submitted after a definitive rejection;
        // a conflict or an uncertain commit always needs an explicit choice.
        if ([400, 413, 422].includes(tab.syncError?.status)) tab.syncError = null;
        ctx.journal.persist(tab);
        if (tab === active.value) noteVisit(tab);
        remember();
        ctx.schedule(tab);
    }

    const saveFailed = (tab, e) => {
        if (e.reason === 'revision_conflict') {
            const known = Math.max(findNode(tab.workspaceItemId)?.revision || 0, tab.syncError?.revision || 0);
            if (known > (e.revision || 0)) e = problem(409, { error: 'revision_conflict', current_revision: known });
        }
        tab.syncError = { message: e.message, status: e.status, reason: e.reason, revision: e.revision, retryable: !!e.retryable };
        if (e.validation && !tab.pendingSave) tab.validation = e.validation;
    };

    function operationFailed(s, tab, e) {
        if (!s.alive) return;
        if (tab && s.owns(tab)) {
            if (e.validation) tab.validation = e.validation;
            if (e.reason === 'revision_conflict' || e.reason === 'revision_integrity' || e.status === 404) {
                saveFailed(tab, e);
                s.journal.persist(tab);
            }
        }
        notify(e);
    }

    async function readTimeline(tab) {
        const s = ctx;
        const id = tab?.workspaceItemId;
        if (!id || !s.owns(tab) || s.expired) return false;
        const token = tab.timelineToken = uid();
        tab.timelineLoading = true;
        tab.timelineError = '';
        try {
            const data = await s.request(`${itemPath(id)}/timeline`);
            if (!s.owns(tab, id) || tab.timelineToken !== token) return false;
            required(Array.isArray(data.timeline) && data.timeline.every(e => e.id != null && e.item_id === id));
            if (version(data.revision) && data.revision < tab.baseRevision) throw Error('版本紀錄尚未更新，請重試。');
            tab.timeline = data.timeline;
            return true;
        } catch (e) {
            if (s.owns(tab, id) && tab.timelineToken === token) tab.timelineError = e.message;
            return false;
        } finally {
            if (tab.timelineToken === token) tab.timelineLoading = false;
        }
    }
    const loadTimeline = () => readTimeline(active.value);

    function updateSummary(item) {
        const node = findNode(item.id);
        if (!node || node.revision > item.revision) return;
        for (const key of ['name', 'parent_id', 'sort_order', 'revision', 'card_count', 'updated_at', 'classification', 'read_only']) {
            if (key === 'parent_id' && node.invalid_parent) continue;
            if (key in item) node[key] = item[key];
        }
    }

    // The write is already confirmed. A failed follow-up tree GET must not
    // make a new folder disappear or show a moved item in the old folder.
    function placeConfirmed(item) {
        const index = cloudIndex.value;
        const entry = index.get(item.id), target = index.get(item.parent_id);
        if (entry?.node.revision > item.revision || ctx.deleted.has(item.id)) return;
        if (item.parent_id != null && (target?.node.type !== 'folder' || target.node.id === item.id ||
            target.trail.some(n => n.id === item.id))) return;
        const node = entry?.node || { id: item.id, type: item.type, children: [] };
        const old = entry?.trail.at(-1)?.children || workspaceTree.value;
        const next = target ? (target.node.children ??= []) : workspaceTree.value;
        if (!entry || old !== next) {
            if (entry) {
                const position = old.indexOf(node);
                if (position < 0) return;
                old.splice(position, 1);
            }
            next.push(node);
        }
        delete node.invalid_parent;
        updateSummary(item);
    }

    function applyACK(tab, data) {
        tab.workspaceItem = data.item;
        tab.workspaceItemId = data.item.id;
        tab.source = 'workspace';
        if (!tab.dirty) tab.title = data.item.name;
        tab.baseRevision = data.revision;
        tab.validation = tab.dirty ? null : data.validation;
        tab.syncError = null;
        tab.paused = false;
        const latest = findNode(data.item.id)?.revision;
        if (latest > data.revision) {
            // A replay is the ACK for our write, not proof of current state.
            // Keep the local document until the user resolves the conflict.
            if (tab.ackedSeq) tab.dirty = true;
            saveFailed(tab, problem(409, { error: 'revision_conflict', current_revision: latest }));
        }
        updateSummary(data.item);
        readTimeline(tab);
    }

    function decodeItem(item) {
        try {
            if (item.read_only || item.raw_content != null || item.content == null ||
                ['malformed', 'ambiguous', 'expansion_limit', 'damaged_json'].includes(item.classification)) throw Error('需要人工核對');
            const decoded = DeckCodec.decode(item.content);
            if (decoded.cards.some(card => card.missing)) throw Error('未核實的卡片資料');
            if (decoded.meta.unresolved.some(row => 'image_file' in row)) throw Error('待核對行含有卡面資料');
            DeckCodec.encode(decoded.cards, decoded.meta);
            if (item.card_count != null && EditorAPI.total(decoded.cards, decoded.meta) !== item.card_count) throw Error('張數與文件摘要不符');
            return decoded;
        } catch (e) {
            return { issue: e.message, raw: item.raw_content ?? JSON.stringify(item.content, null, 2) ?? '（沒有正文）' };
        }
    }

    async function hydrate(tab) {
        const s = ctx, seq = tab.editSeq, deckRef = tab.deck;
        if (tab.readOnly || !deckRef.length) return;
        const token = tab.hydrateToken = uid();
        tab.hydrating = true;
        try {
            const { cards, validation } = await dm.hydrateCanvas(deckRef);
            if (!s.owns(tab) || tab.hydrateToken !== token || seq !== tab.editSeq || tab.deck !== deckRef) return;
            required(cards.length === deckRef.length && cards.every((c, i) => c.uniqueId === deckRef[i].uniqueId &&
                DeckCodec.printingId(c) === DeckCodec.printingId(deckRef[i])));
            tab.deck = cards;
            if (!s.expired) dm.acceptFormatReport(cards, validation, tab);
            tab.hydrateIssue = cards.some(c => c.catalogMissing) ? '部分印刷編號仍未能在卡庫核實。' : '';
        } catch {
            if (s.owns(tab) && tab.hydrateToken === token && tab.editSeq === seq) tab.hydrateIssue = '卡面未能完整載入；印刷編號仍保留。';
        } finally {
            if (tab.hydrateToken === token) tab.hydrating = false;
        }
    }

    // Save/share already supply server validation. Consume each result once;
    // merely returning to a tab must not reinstate an older season.
    const seenReports = new WeakSet();
    watch(() => tabs.value.map(tab => tab.validation), reports => {
        if (ctx.expired) return;
        reports.forEach((report, index) => {
            if (!report || typeof report !== 'object' || seenReports.has(report)) return;
            seenReports.add(report);
            const tab = tabs.value[index];
            if (ctx.owns(tab)) dm.acceptFormatReport(tab.deck, report, tab);
        });
    });

    // Only slim catalog results may need a second source of reprint evidence.
    // Do not spend a query for every click, revalidate a cloud autosave, or
    // send a draft to look up a mark. The public season lookup is unmetered.
    let seasonRequest, guestLookupUsed = false;
    async function readSeason(s) {
        try {
            const response = await fetch('/api/regulation-settings', { cache: 'no-store' });
            const data = await response.json(), marks = data?.standard_marks;
            if (!response.ok || data?.success === false || !Array.isArray(marks) || !marks.length ||
                !marks.every(m => typeof m === 'string' && /^[A-Z]$/.test(m))) return;
            const letters = [...new Set(marks)].sort().join('');
            // marks: [] with non-empty standard_marks is the server's DB-error fallback.
            if (data.marks != null && (!Array.isArray(data.marks) ||
                data.marks.filter(m => m?.is_standard).map(m => m.mark).sort().join('') !== letters)) return;
            if (s.alive && !s.expired && !dm.canvasMarks.value) dm.canvasMarks.value = letters;
        } catch { /* Unknown is neither a violation nor a pass. */ }
    }
    watch([dm.canvasFormat, active, () => active.value?.editSeq, sessionExpired], ([format, tab], _, cleanup) => {
        const s = ctx;
        if (!tab || !s.owns(tab) || s.expired || tab.hydrating || tab.readOnly || format.warning ||
            (tab.workspaceItemId && !tab.paused && !tab.syncError)) return;
        if (format.needsMarks) {
            // Deduplicate concurrent edits, not all future retries after an error.
            if (!seasonRequest) {
                const request = seasonRequest = readSeason(s);
                request.finally(() => { if (seasonRequest === request) seasonRequest = null; });
            }
            return;
        }
        const ids = format.candidates;
        if (!ids.length || (s.owner === 'guest' && guestLookupUsed)) return;
        const target = dm.captureTarget();
        let cancelled = false;
        const current = () => !cancelled && s.owns(tab) && !s.expired && dm.matchesTarget(target) && format === dm.canvasFormat.value;
        const timer = setTimeout(async () => {
            if (!current()) return;
            if (s.owner === 'guest') guestLookupUsed = true;
            const lines = ids.map(printingId => ({ printingId, qty: 1 }));
            try {
                const report = await DeckCodec.validate({ schemaVersion: 2, lines, unresolved: [] });
                if (current()) dm.acceptFormatReport(lines, report, tab);
            } catch { /* A missing catalog response is not a ruling. */ }
        }, 600);
        cleanup(() => { cancelled = true; clearTimeout(timer); });
    });

    async function validateTab(tab) {
        const s = ctx, seq = tab.editSeq, epoch = tab.historyToken;
        if (!s.owns(tab) || tab.readOnly || tab.validating) return;
        tab.validating = true;
        try {
            const result = await DeckCodec.validate(encode(tab));
            if (s.owns(tab) && tab.editSeq === seq && tab.historyToken === epoch) {
                tab.validation = result;
                tab.validationIssue = '';
            }
        } catch (e) {
            if (s.owns(tab) && tab.editSeq === seq && tab.historyToken === epoch) tab.validationIssue = `未能驗證：${e.message}`;
        } finally { if (tab.historyToken === epoch) tab.validating = false; }
    }

    // Only explicit reload/restore may replace a document. Invalidate old
    // editor/IO targets as one new, already acknowledged local generation.
    function install(item, decoded, existing = null, focus = true, validation = null) {
        let tab = existing;
        if (!tab) {
            if (bound(item.id)) return bound(item.id);
            if (focus) tab = dm.openWorkspaceTab(item, decoded.cards || []);
            else {
                const next = dm.createDeckTab({ title: item.name, source: 'workspace', workspaceItem: item,
                    workspaceItemId: item.id, cards: decoded.cards || [], dirty: false });
                tabs.value.push(next);
                tab = byId(next.id);
            }
        } else {
            tab.deck = decoded.cards || [];
            if (tab.dirty) {
                // Explicit discard starts a clean history, not a fictitious ACK
                // for the discarded sequence. There is no outstanding PUT here.
                tab.editSeq = tab.ackedSeq = 0;
            }
            tab.selectedCards.clear();
        }
        Object.assign(tab, {
            title: item.name, workspaceItem: item, workspaceItemId: item.id, source: 'workspace',
            meta: decoded.meta || {}, baseRevision: item.revision, readOnly: !!decoded.issue,
            readIssue: decoded.issue, rawContent: decoded.raw, invalidParent: !!(item.invalid_parent || findNode(item.id)?.invalid_parent),
            dirty: false, paused: false, pendingSave: null, syncError: null, validation,
            hydrateIssue: '', validationIssue: '', hydrateToken: null, hydrating: false, validating: false
        });
        dm.resetHistory(tab);
        ctx.journal.persist(tab);
        remember();
        updateSummary(decoded.issue ? { ...item, read_only: true } : item);
        if (tab === active.value) {
            noteVisit(tab);
            reveal(item.id);
        }
        if (!tab.timelineLoading || existing) readTimeline(tab);
        hydrate(tab);
        return tab;
    }

    function detail(s, id) {
        if (!s.reads.has(id)) {
            const pending = s.request(itemPath(id)).then(({ item }) => {
                checkItem(item, id);
                required('content' in item || 'raw_content' in item);
                return item;
            }).finally(() => s.reads.delete(id));
            s.reads.set(id, pending);
        }
        return s.reads.get(id);
    }

    async function openDeck(item) {
        if (!cloud() || item?.type !== 'deck' || !item.id) return null;
        cancelOpening();
        const s = ctx, id = item.id, ticket = focusSeq;
        if (s.deleted.has(id) || s.deleting.has(id)) return null;
        const existing = bound(id);
        if (existing) {
            activateDeckTab(existing.id);
            return existing;
        }
        wsOpening.value = { id, name: item.name || '牌組' };
        try {
            const loaded = await detail(s, id);
            if (!s.alive || ticket !== focusSeq || s.deleted.has(id) || s.deleting.has(id)) return null;
            if (bound(id)) {
                activateDeckTab(bound(id).id);
                return bound(id);
            }
            if (Math.max(item.revision || 0, findNode(id)?.revision || 0) > loaded.revision) throw Error('讀取期間文件已變更，請再開啟。');
            return install(loaded, decodeItem(loaded));
        } catch (e) {
            if (s.alive && ticket === focusSeq) {
                wsOpenError.value = { item, message: e.message };
                notify(e);
            }
            return null;
        } finally {
            if (s.alive && ticket === focusSeq) wsOpening.value = null;
        }
    }

    // Fork before replacing a dirty document. Never transfer a pending PUT,
    // its idempotency key or its binding into the independent local backup.
    function backupBeforeReload(s, tab) {
        if (!tab.dirty) return;
        if (!s.journal.persist(tab, copyName(tab.title, '本機備份'))) throw Error('未能建立本機備份，沒有取代目前版本。請先騰出空間或另存副本。');
        refreshDrafts();
    }

    async function reloadDeck(tab, automatic = false) {
        const s = ctx, id = tab?.workspaceItemId;
        if (!id || !s.owns(tab) || tab.locked || tab.saving || s.deleting.has(id) || (automatic && tab.dirty) || !cloud()) return false;
        tab.locked = true;
        s.stopTimer(tab);
        return s.enqueue(id, async () => {
            if (!s.owns(tab, id) || (automatic && tab.dirty)) return false;
            const item = await detail(s, id);
            if (!s.owns(tab, id)) return false;
            if (item.revision < Math.max(tab.baseRevision, findNode(id)?.revision || 0, tab.syncError?.revision || 0)) {
                throw Error('伺服器傳回較舊的版本，已保留這個分頁。請重新整理。');
            }
            const decoded = decodeItem(item);
            if (tab.dirty) {
                if (decoded.issue) throw Error('伺服器版本無法讀取，已保留本機草稿。');
                if (!confirm(`「${tab.title}」本機 ${EditorAPI.total(tab.deck, tab.meta)} 張（基於 v${tab.baseRevision}），伺服器 v${item.revision} ${EditorAPI.total(decoded.cards, decoded.meta)} 張。\n先保留獨立本機備份，再以雲端版本取代此分頁？`)) return false;
                backupBeforeReload(s, tab);
            }
            install(item, decoded, tab);
            return true;
        }).catch(e => { operationFailed(s, tab, e); return false; }).finally(() => {
            tab.locked = false;
            if (tab.dirty && s.owns(tab)) s.schedule(tab);
        });
    }

    function checkTree(nodes, seen = new Set(), parent = null) {
        required(Array.isArray(nodes));
        for (const node of nodes) {
            required(node && !seen.has(node.id) && ['deck', 'folder'].includes(node.type));
            checkItem(node, node.id, node.type);
            required((node.parent_id ?? null) === parent && (node.type === 'folder' || !node.children?.length));
            seen.add(node.id);
            checkTree(node.children ?? [], seen, node.id);
        }
    }

    async function loadWorkspace() {
        if (!isWorkspaceAvailable.value || ctx.owner === 'guest') return false;
        const s = ctx, ticket = ++treeSeq;
        const known = new Map(tabs.value.map(t => [t.id, t.baseRevision]));
        workspaceLoading.value = true;
        try {
            const data = await s.request('/api/workspace');
            if (!s.alive || ticket !== treeSeq) return false;
            checkTree(data.workspace);
            // A delayed read must not resurrect a deleted subtree or roll
            // back an ACK received while this request was in flight.
            const outdated = nodes => nodes.some(n => s.deleted.has(n.id) || findNode(n.id)?.revision > n.revision ||
                bound(n.id)?.baseRevision > n.revision || bound(n.id)?.syncError?.revision > n.revision ||
                outdated(n.children || []));
            if (outdated(data.workspace)) throw Error('清單版本較舊，已保留目前文件。請重新整理。');
            treeIssue.value = '';
            workspaceTree.value = data.workspace;
            for (const id of expandedFolders.value) if (!findNode(id)) expandedFolders.value.delete(id);
            for (const tab of tabs.value) {
                if (!tab.workspaceItemId) continue;
                const node = tab.workspaceItemId && findNode(tab.workspaceItemId);
                if (!node) {
                    if (known.get(tab.id) === tab.baseRevision && !tab.saving && !tab.locked && !tab.pendingSave) {
                        s.stopTimer(tab);
                        saveFailed(tab, problem(404));
                        s.journal.persist(tab);
                    }
                    continue;
                }
                tab.invalidParent = !!node.invalid_parent;
                if (node.revision === tab.baseRevision && tab.readOnly) node.read_only = true;
                if (node.read_only && tab.dirty && !tab.pendingSave && !tab.saving) {
                    s.stopTimer(tab);
                    saveFailed(tab, problem(403, { error: 'read_only_content' }));
                    s.journal.persist(tab);
                    continue;
                }
                if (node.revision <= tab.baseRevision || tab.locked || tab.saving || tab.pendingSave) continue;
                if (tab.dirty) {
                    s.stopTimer(tab);
                    saveFailed(tab, problem(409, { error: 'revision_conflict', current_revision: node.revision }));
                    s.journal.persist(tab);
                } else reloadDeck(tab, true);
            }
            if (active.value?.workspaceItemId) reveal(active.value.workspaceItemId);
            return true;
        } catch (e) {
            if (s.alive && ticket === treeSeq) treeIssue.value = `未能載入工作區：${e.message}`;
            return false;
        } finally {
            if (s.alive && ticket === treeSeq) workspaceLoading.value = false;
        }
    }

    function activateDeckTab(tabId) {
        cancelOpening();
        const ok = dm.activateDeckTab(tabId);
        if (ok) { noteVisit(active.value); reveal(active.value.workspaceItemId); }
        return ok;
    }

    function removeTab(s, tab, keepLocal = false) {
        if (!s.owns(tab)) return false;
        if (keepLocal) noteVisit(tab, `local:${tab.localId}`);
        s.forget(tab);
        s.reopening.delete(tab.workspaceItemId);
        if (!keepLocal && tab.hasBackup) s.journal.remove(tab.localId);
        if (wsModal.tabId === tab.id) cancelWsModal();
        sharing.closeForTab(tab);
        const result = dm.closeDeckTab(tab.id, { force: true });
        remember();
        refreshDrafts();
        return result;
    }

    async function closeDeckTab(tabId) {
        const s = ctx, tab = byId(tabId);
        if (!tab || tab.locked || tab.closing || s.deleting.has(tab.workspaceItemId)) return false;
        tab.closing = tab.locked = true;
        try {
            if (tab.workspaceItemId && tab.dirty && !tab.syncError && !tab.paused) await s.save(tab);
            if (!s.owns(tab)) return false;
            if (tab.dirty) {
                if (!s.journal.persist(tab)) return false;
                if (!confirm(`「${tab.title}」未同步。保留於此瀏覽器並關閉分頁？可在工作區的本機草稿重新開啟。`)) return false;
            }
            return removeTab(s, tab, tab.dirty);
        } finally { tab.closing = tab.locked = false; }
    }
    const closeCurrent = () => closeDeckTab(dm.activeDeckTabId.value);
    const flushWorkspaceTabAutosave = tab => ctx.save(tab);
    const flushActiveWorkspaceAutosave = () => ctx.save(active.value);
    function saveCurrentDeck() {
        const tab = active.value;
        if (blocked(tab)) return false;
        if (!tab.workspaceItemId) return saveAsNewDeck();
        if (!cloud()) return false;
        return ctx.save(tab, true);
    }

    function restoreTimeline(entry) {
        const s = ctx, tab = active.value, id = tab?.workspaceItemId;
        if (!id || blocked(tab) || tab.invalidParent || tab.syncError || tab.paused || !cloud() || entry?.item_id !== id || entry.read_only ||
            !tab.timeline?.some(e => e.id === entry.id && !e.read_only && !e.is_deleted)) return false;
        const tid = entry.id;
        if (!confirm(`先儲存「${tab.title}」的變更，再還原「${entry.action || tid}」為新版本？`)) return false;
        tab.restoring = tab.locked = true;
        return s.enqueue(id, async () => {
            if (!await s.drain(tab) || !s.owns(tab, id)) throw Error('未能確認目前版本；沒有還原，請先處理待存變更。');
            const base = tab.baseRevision, seq = tab.editSeq;
            const data = await s.command('POST', `${itemPath(id)}/timeline/${encodeURIComponent(tid)}/restore`,
                { base_revision: base }, ack => {
                    checkWrite(ack, id, base);
                    required(String(ack.restored_from) === String(tid) && ack.content != null &&
                        !decodeItem({ ...ack.item, content: ack.content }).issue);
                });
            if (!s.owns(tab, id) || tab.editSeq !== seq || tab.baseRevision !== base) return false;
            const item = { ...data.item, content: data.content };
            install(item, decodeItem(item), tab, false, data.validation);
            return true;
        }).catch(e => { operationFailed(s, tab, e); return false; }).finally(() => {
            tab.restoring = tab.locked = false;
        });
    }

    function copyName(title, suffix = '副本') {
        const ending = `（${suffix}）`;
        return Array.from(title).slice(0, 256 - ending.length).join('') + ending;
    }
    const treeHeight = item => 1 + (item?.children || []).reduce((h, n) => Math.max(h, treeHeight(n)), 0);
    function destinations(item = null) {
        const choices = [], height = treeHeight(item);
        if (!item || item.parent_id || item.invalid_parent) choices.push({ id: null, label: '我的雲端' });
        for (const { node, trail } of cloudIndex.value.values()) {
            if (node.type !== 'folder' || node.invalid_parent || node.read_only || node.id === item?.id ||
                node.id === item?.parent_id || trail.some(n => n.id === item?.id) || trail.length + 1 + height > 128) continue;
            choices.push({ id: node.id, label: pathText(trail.concat(node)) });
        }
        return choices;
    }
    const wsDestinations = computed(() => destinations(wsModal.mode === 'move' ? findNode(wsModal.itemId) : null));
    const wsDestination = computed(() => wsDestinations.value.find(d => d.id === wsModal.parentId));
    const wsMenuBlocked = computed(() => {
        const item = wsContextMenu.item;
        const tab = item && bound(item.id);
        return !item || item.read_only || !isWorkspaceAvailable.value || !!(tab && blocked(tab));
    });
    const wsMenuCanMove = computed(() => !wsMenuBlocked.value && !!destinations(wsContextMenu.item).length);
    const wsModalTitle = computed(() => ({ rename: '重新命名', createFolder: '新增資料夾', create: '新增雲端牌組',
        save: wsModal.boundId ? '另存副本' : '儲存至雲端', local: '儲存本機草稿', localNew: '新增本機草稿',
        move: '移動至資料夾', conflict: '處理版本衝突' })[wsModal.mode]);
    const wsModalAction = computed(() => ({ rename: '改名', move: '移動', createFolder: '建立資料夾', create: '建立牌組',
        save: wsModal.boundId ? '建立副本' : '儲存至雲端', local: '儲存於本機', localNew: '建立草稿', conflict: '採用雲端版本' })[wsModal.mode]);
    function showEditorDialog(mode, { tab = null, item = null, type = 'deck', name, parentId = null, thenShare = false } = {}) {
        if (wsModal.busy || (tab && blocked(tab)) || item?.read_only || (item && ctx.deleting.has(item.id))) return false;
        cancelOpening();
        Object.assign(wsModal, {
            visible: true, busy: false, token: uid(), mode, type, name, parentId, thenShare,
            itemId: item?.id, item, tabId: tab?.id, sessionId: ctx.id, seq: tab?.editSeq,
            revision: item?.revision ?? tab?.baseRevision, count: tab && EditorAPI.total(tab.deck, tab.meta),
            remote: null, loading: false,
            boundId: tab?.workspaceItemId, epoch: tab?.historyToken, title: tab?.title, error: '', uncertain: false, payload: null
        });
        return true;
    }
    function cancelWsModal() {
        if (wsModal.busy) return;
        Object.assign(wsModal, { visible: false, token: null, item: null, tabId: null, payload: null, name: '', title: '', error: '',
            itemId: null, boundId: null, remote: null, parentId: null, loading: false });
    }
    function saveAsNewDeck(parentId = null, tab = active.value, thenShare = false) {
        if (!tab || (ctx.owner !== 'guest' && !cloud())) return false;
        const name = tab.workspaceItemId ? copyName(tab.title) : tab.title;
        return showEditorDialog(ctx.owner === 'guest' ? 'local' : 'save', { tab, name, parentId, thenShare });
    }
    const saveActiveTabAsWorkspace = parentId => saveAsNewDeck(parentId);
    function createNewDeck(parentId = null) {
        if (ctx.owner !== 'guest' && !cloud()) return false;
        return showEditorDialog(ctx.owner === 'guest' ? 'localNew' : 'create', { name: '新牌組', parentId });
    }
    const createNewFolder = (parentId = null) => cloud() && showEditorDialog('createFolder', { type: 'folder', name: '新資料夾', parentId });
    const createLocalDraft = () => showEditorDialog('localNew', { name: '新牌組' });
    const openRenameModal = item => cloud() && !item.invalid_parent && showEditorDialog('rename', { item, type: item.type, name: item.name });
    function openMoveModal(item) {
        const choices = destinations(item);
        if (!cloud() || !choices.length) return false;
        return showEditorDialog('move', { item, type: item.type, name: item.name, parentId: choices[0].id });
    }

    function sameSource(form, tab) {
        return !blocked(tab) && tab.editSeq === form.seq && tab.historyToken === form.epoch &&
            tab.workspaceItemId === form.boundId && tab.title === form.title;
    }
    async function conflictVersion(s, tab, form) {
        const item = await detail(s, form.boundId);
        if (!s.owns(tab, form.boundId) || form.token !== wsModal.token) return null;
        const min = Math.max(tab.baseRevision, tab.syncError?.revision || 0, findNode(item.id)?.revision || 0);
        if (item.revision < min) throw Error('雲端版本較舊，請重新核對。');
        if (tab.syncError?.reason === 'revision_conflict' && item.revision > (tab.syncError.revision || 0)) {
            saveFailed(tab, problem(409, { error: 'revision_conflict', current_revision: item.revision }));
            s.journal.persist(tab);
        }
        const decoded = decodeItem(item);
        if (decoded.issue || tab.syncError?.reason === 'revision_integrity') throw Error('雲端內容未能核實。請保留本機版本或另存副本。');
        return { item, decoded };
    }
    async function openWsConflict(tab = active.value) {
        if (!tab?.workspaceItemId || tab.syncError?.status !== 409 || !cloud() || tab.saving || !showEditorDialog('conflict', { tab, name: tab.title })) return false;
        const s = ctx, form = { ...wsModal };
        wsModal.loading = true;
        try {
            const version = await conflictVersion(s, tab, form);
            if (!version || form.token !== wsModal.token || !s.alive) return false;
            const { item, decoded } = version;
            wsModal.remote = { name: item.name, revision: item.revision, count: EditorAPI.total(decoded.cards, decoded.meta) };
            return true;
        } catch (e) {
            if (s.alive && form.token === wsModal.token) wsModal.error = e.message;
            return false;
        } finally {
            if (s.alive && form.token === wsModal.token) wsModal.loading = false;
        }
    }
    function copyConflict() {
        const tab = byId(wsModal.tabId);
        if (!sameSource(wsModal, tab)) { wsModal.error = '來源已變更，請關閉並重新核對。'; return; }
        saveAsNewDeck(null, tab);
    }
    const reviewConflict = () => wsModal.mode === 'conflict' && openWsConflict(byId(wsModal.tabId) || null);

    async function changeItem(item, fields, move = false) {
        const s = ctx, id = item.id, tab = bound(id);
        if (!cloud() || item.read_only || (!move && item.invalid_parent) || (tab && blocked(tab)) || s.deleting.has(id) || s.deleted.has(id)) return false;
        if (tab) tab.locked = true;
        try {
            return await s.enqueue(id, async () => {
                // An orphan cannot be saved under its current parent. Moving
                // just the binding is safe; keep any unsent edits paused.
                const repair = move && tab?.invalidParent && !tab.pendingSave && !tab.syncError;
                if (tab && (!s.owns(tab, id) || (!repair && !await s.drain(tab)))) throw Error(tab.syncError?.message || '請先處理這份文件的待存變更。');
                const base = tab ? tab.baseRevision : item.revision;
                required(version(base));
                const data = await s.command(move ? 'POST' : 'PUT', itemPath(id) + (move ? '/move' : ''),
                    { ...fields, base_revision: base }, ack => {
                        checkWrite(ack, id, base, item.type);
                        required(move ? ack.item.parent_id === fields.parent_id : ack.item.name === fields.name);
                        // A metadata-only write must not silently rebase an open
                        // document on different cards. Older ACKs omit content.
                        if (tab?.workspaceItem?.content != null && 'content' in ack.item) {
                            required(sameDocument(tab.workspaceItem.content, ack.item.content));
                        }
                    });
                if (!s.alive) return false;
                if (move) {
                    placeConfirmed(data.item);
                    if (fields.parent_id) reveal(fields.parent_id, true);
                }
                if (tab && s.owns(tab, id) && tab.baseRevision === base) {
                    applyACK(tab, data);
                    if (!move) dm.adoptDocumentTitle(tab, data.item.name);
                    tab.bindingEpoch = uid();
                    if (repair) {
                        tab.invalidParent = false;
                        tab.paused = tab.dirty;
                        s.journal.persist(tab);
                    }
                }
                updateSummary(data.item);
                await loadWorkspace();
                return s.alive;
            });
        } catch (e) {
            operationFailed(s, tab, e);
            return false;
        } finally { if (tab) tab.locked = false; }
    }

    async function submitWsModal(onOpen) {
        if (!wsModal.visible || wsModal.busy || wsModal.loading || wsModal.sessionId !== ctx.id) return false;
        const s = ctx, form = { ...wsModal }, name = form.name.trim(), tab = byId(form.tabId);
        const current = () => s.alive && form.token === wsModal.token && wsModal.visible;
        const focusTicket = focusSeq;
        wsModal.error = '';
        if (!['move','conflict'].includes(form.mode) && (!name || Array.from(name).length > 256 || name.includes('\0'))) {
            wsModal.error = '請輸入 1 至 256 個字的名稱。';
            return false;
        }
        if (form.tabId && !sameSource(form, tab)) {
            wsModal.error = '來源分頁已關閉或變更，請取消後重新選擇。';
            return false;
        }
        if (form.itemId && findNode(form.itemId)?.revision !== form.revision) {
            wsModal.error = '項目已移除或變更，請關閉並重新選擇。';
            return false;
        }
        if (['create', 'createFolder', 'save', 'move'].includes(form.mode) && !form.payload && !wsDestination.value) {
            wsModal.error = '找不到目的地，請重新選擇。';
            return false;
        }
        if (!['local', 'localNew'].includes(form.mode) && !cloud()) {
            wsModal.error = workspaceError.value;
            return false;
        }
        wsModal.busy = true;
        if (tab) tab.locked = true;
        let saved = null;
        try {
            if (form.mode === 'local' || form.mode === 'localNew') {
                const local = tab || dm.openImportedDeckTab({ title: name, source: 'scratch', cards: [] });
                dm.adoptDocumentTitle(local, name);
                local.dirty = true;
                if (!s.journal.persist(local)) {
                    Object.assign(wsModal, { mode: 'local', tabId: local.id, seq: local.editSeq, boundId: null,
                        epoch: local.historyToken, title: local.title });
                    throw Error(local.localIssue);
                }
                noteVisit(local);
                remember();
                saved = local;
            } else if (form.mode === 'conflict') {
                if (!form.remote || tab.saving || tab.baseRevision !== form.revision) throw Error('請先重新核對版本。');
                const applied = await s.enqueue(form.boundId, async () => {
                    const latest = await conflictVersion(s, tab, form);
                    if (!latest || !current()) return false;
                    if (form.remote.revision !== latest.item.revision || tab.editSeq !== form.seq || tab.historyToken !== form.epoch) {
                        throw Error('版本又有變更，已保留本機草稿。請重新核對。');
                    }
                    backupBeforeReload(s, tab);
                    install(latest.item, latest.decoded, tab);
                    return true;
                });
                if (!applied) return false;
            } else if (form.mode === 'rename' || form.mode === 'move') {
                const moved = form.mode === 'move';
                const ok = moved ? await moveItem(form.itemId, form.parentId) : await changeItem(form.item, { name });
                if (!ok) throw Error(workspaceError.value || '未能完成，請核對項目後再試。');
            } else {
                const fields = form.payload || { type: form.type, name, parent_id: form.parentId };
                if (!form.payload && form.type === 'deck') fields.content = tab ? encode(tab, name) : DeckCodec.encode([], { title: name });
                wsModal.payload = fields;
                const key = form.boundId || tab?.draftId || `new:${form.parentId || 'root'}`;
                const result = await s.enqueue(key, async () => {
                    if (!current() || (tab && !s.owns(tab, form.boundId))) return false;
                    const data = await s.command('POST', '/api/workspace/item', fields, ack => {
                        checkWrite(ack, ack.item?.id, 0, form.type);
                        required(ack.item.name === fields.name && ack.item.parent_id === fields.parent_id);
                        if (fields.content) {
                            required(ack.item.card_count === (form.count ?? 0));
                            // A success for a different document with the same
                            // count must never retire the original local draft.
                            required(ack.item.id !== form.boundId && sameDocument(ack.item.content, fields.content));
                        }
                    }, tab?.draftId);
                    if (!current() || s.deleted.has(data.item.id) || s.deleting.has(data.item.id)) return false;
                    placeConfirmed(data.item);
                    if (form.parentId) reveal(form.parentId, true);
                    if (form.type === 'deck') {
                        if (tab && !form.boundId && s.owns(tab, form.boundId) && tab.editSeq === form.seq &&
                            tab.historyToken === form.epoch && !bound(data.item.id)) {
                            tab.ackedSeq = form.seq;
                            tab.dirty = false;
                            applyACK(tab, data);
                            dm.adoptDocumentTitle(tab, data.item.name);
                            s.journal.persist(tab);
                            noteVisit(tab);
                            remember();
                            saved = tab;
                        } else {
                            // A copy is a different document. Never rebind an
                            // already bound tab or steal focus from a later one.
                            const item = { ...data.item, content: fields.content };
                            saved = install(item, decodeItem(item), null, current() && focusSeq === focusTicket && (!tab || active.value === tab), data.validation);
                        }
                    }
                    loadWorkspace();
                    return true;
                });
                if (!result) return false;
            }
            if (!current()) return false;
            wsModal.visible = false;
            wsModal.payload = null;
            return true;
        } catch (e) {
            if (current()) {
                wsModal.error = e.message;
                if (form.mode === 'conflict') wsModal.remote = null;
                wsModal.uncertain = !!wsModal.payload && !!e.retryable;
                if (!wsModal.uncertain) wsModal.payload = null;
                if (e.validation && tab) tab.validation = e.validation;
            }
            return false;
        } finally {
            if (tab) tab.locked = false;
            if (s.alive && form.token === wsModal.token) {
                wsModal.busy = false;
                if (saved && form.thenShare) sharing.openForTab(saved);
                else if (saved === active.value && saved && typeof onOpen === 'function') onOpen();
            }
        }
    }

    // JSONB command replays need not preserve the order of object keys.
    function sameDocument(a, b) {
        if (a === b) return true;
        if (!a || !b || typeof a !== 'object' || typeof b !== 'object' || Array.isArray(a) !== Array.isArray(b)) return false;
        const keys = Object.keys(a);
        return keys.length === Object.keys(b).length && keys.every(k => Object.hasOwn(b, k) && sameDocument(a[k], b[k]));
    }

    function moveItem(itemId, newParentId) {
        const item = findNode(itemId);
        if (!item || item.read_only || !destinations(item).some(d => d.id === newParentId)) {
            notify(item?.read_only ? '唯讀文件不能移動。' : '請選擇另一個有效的資料夾，不能移到原位或自己的子資料夾。');
            return false;
        }
        return changeItem(item, { parent_id: newParentId }, true);
    }

    async function deleteItem(item) {
        if (!cloud() || !item?.id || item.read_only || item.invalid_parent || deletingItem.value) return false;
        const s = ctx, id = item.id, affected = [], keys = [];
        deletingItem.value = true;
        try {
            const preview = await s.request(`${itemPath(id)}/delete-preview`);
            if (!s.alive) return false;
            const { base_revision, descendant_revisions, active_shares } = preview;
            required(version(base_revision) && descendant_revisions && typeof descendant_revisions === 'object' &&
                !Array.isArray(descendant_revisions) && Object.values(descendant_revisions).every(version) && Array.isArray(active_shares));
            if (active_shares.length) throw Error(`請先撤回分享（包括私人連結）：${active_shares.map(x => x.share_id).join('、')}。`);
            const versions = new Map([[id, base_revision], ...Object.entries(descendant_revisions)]);
            const localRoot = findNode(id);
            const subtreeIds = node => [node.id, ...(node.children || []).flatMap(subtreeIds)];
            const localKeys = localRoot ? subtreeIds(localRoot) : [];
            if (localKeys.length !== versions.size || !localKeys.every(k => versions.has(k))) {
                throw problem(409, { error: 'subtree_conflict' });
            }
            const unsaved = s.journal.list().filter(d => versions.has(d.item?.id)).map(d => d.title);
            for (const tab of tabs.value.filter(t => versions.has(t.workspaceItemId))) {
                if (tab.dirty || tab.saving || tab.locked || tab.syncError) unsaved.push(tab.title);
                affected.push(tab);
            }
            if (unsaved.length) throw Error(`未刪除。請先處理待存或使用中的草稿：${[...new Set(unsaved)].join('、')}。可另存副本。`);
            for (const [key, rev] of versions) {
                const node = findNode(key);
                if (node?.read_only || bound(key)?.readOnly) throw Error('未刪除。資料夾內有唯讀文件，請先核對原文。');
                if (s.lanes.has(key) || (node && node.revision !== rev) || (bound(key) && bound(key).baseRevision !== rev)) {
                    throw Error('項目已變更或仍在處理，請重新整理並再次預覽。');
                }
            }
            const names = [...versions.keys()].map(k => findNode(k)?.name || k);
            if (!confirm(`永久刪除以下 ${names.length} 個項目？沒有回收筒。\n${names.join('、')}`)) return false;
            keys.push(...versions.keys());
            keys.forEach(k => s.deleting.add(k));
            affected.forEach(tab => { tab.locked = true; s.stopTimer(tab); });
            return await s.enqueue(keys, async () => {
                const data = await s.command('DELETE', itemPath(id), { base_revision, descendant_revisions }, ack => {
                    required(ack.revision === base_revision + 1 && Array.isArray(ack.deleted_ids) &&
                        ack.deleted_ids.length === versions.size && keys.every(k => ack.deleted_ids.includes(k)));
                });
                if (!s.alive) return false;
                for (const key of data.deleted_ids) {
                    const tab = bound(key);
                    if (tab) removeTab(s, tab);
                    s.deleted.add(key);
                    expandedFolders.value.delete(key);
                }
                const prune = nodes => nodes.filter(n => !s.deleted.has(n.id)).map(n => ({ ...n, children: prune(n.children || []) }));
                workspaceTree.value = prune(workspaceTree.value);
                await loadWorkspace();
                return true;
            });
        } catch (e) {
            if (s.alive) notify(e);
            return false;
        } finally {
            // Failed previews never acquired these locks (e.g. a restore).
            if (keys.length) affected.forEach(tab => { tab.locked = false; });
            keys.forEach(k => s.deleting.delete(k));
            if (s.alive) deletingItem.value = false;
        }
    }

    const toggleFolder = id => expandedFolders.value.has(id) ? expandedFolders.value.delete(id) : expandedFolders.value.add(id);
    // The recursive node template already handles Enter / Space and menus.
    // Navigate only rendered rows, never expand a hidden or filtered branch.
    function wsTreeKeys(event) {
        if (!event.target.matches('.workspace-item') || event.altKey || event.metaKey || event.ctrlKey) return;
        if (!['Home', 'End', 'ArrowDown', 'ArrowUp', 'ArrowRight', 'ArrowLeft'].includes(event.key)) return;
        const rows = [...event.currentTarget.querySelectorAll('.workspace-item')];
        const row = event.target, index = rows.indexOf(row), group = row.parentElement;
        let target;
        switch (event.key) {
            case 'Home': target = rows[0]; break;
            case 'End': target = rows.at(-1); break;
            case 'ArrowDown': target = rows[index + 1]; break;
            case 'ArrowUp': target = rows[index - 1]; break;
            case 'ArrowRight':
                if (row.nextElementSibling) target = row.nextElementSibling.querySelector('.workspace-item');
                else if (visibleTree.value[index]?.type === 'folder') row.click();
                break;
            case 'ArrowLeft':
                if (row.nextElementSibling) row.click();
                else target = group.parentElement.closest('.workspace-node')?.firstElementChild;
                break;
            default: return;
        }
        event.preventDefault();
        target?.focus();
    }
    function openWsContextMenu({ event, item }) {
        event.preventDefault();
        event.stopPropagation();
        cancelOpening();
        const anchor = event.currentTarget;
        anchor?.focus?.({ preventScroll: true });
        const rect = anchor?.getBoundingClientRect?.();
        const x = event.clientX || rect?.right || 0, y = event.clientY || rect?.bottom || 0;
        Object.assign(wsContextMenu, { visible: true, item, revision: item.revision, x, y });
        Vue.nextTick(() => {
            const panel = document.querySelector('.ws-menu-layer .modal-panel');
            if (!panel || wsContextMenu.item?.id !== item.id) return;
            wsContextMenu.x = Math.max(8, Math.min(x, window.innerWidth - panel.offsetWidth - 8));
            wsContextMenu.y = Math.max(8, Math.min(y, window.innerHeight - panel.offsetHeight - 8));
        });
    }
    const closeWsContextMenu = () => { wsContextMenu.visible = false; };
    async function handleWsContextAction(action, done) {
        const item = findNode(wsContextMenu.item?.id);
        closeWsContextMenu();
        if (!item || item.revision !== wsContextMenu.revision) { notify('項目已變更，請重新選擇。'); return; }
        const parent = item.type === 'folder' ? item.id : null;
        switch (action) {
            case 'open': return parent && !wsQuery.value.trim() ? toggleFolder(parent) : openWsRow({ item }, done);
            case 'rename': return openRenameModal(item);
            case 'move': return openMoveModal(item);
            case 'moveRoot': return moveItem(item.id, null);
            case 'delete': return deleteItem(item);
            case 'newDeck': return createNewDeck(parent);
            case 'newFolder': return createNewFolder(parent);
            case 'copy': {
                const s = ctx, tab = await openDeck(item);
                if (!tab || !s.owns(tab, item.id) || active.value !== tab) return false;
                if (tab.readOnly) { notify('唯讀文件不能另存。請先核對原文。'); return false; }
                return saveAsNewDeck(item.invalid_parent ? null : item.parent_id, tab);
            }
            case 'publish': return sharing.publishDeck(item);
        }
    }
    function handleWsDragStart({ event, item }) {
        if (!isWorkspaceAvailable.value || item.read_only || !event.dataTransfer) return event.preventDefault();
        event.dataTransfer.setData('workspace-item', JSON.stringify({ id: item.id, session: ctx.id, revision: item.revision }));
        event.dataTransfer.effectAllowed = 'move';
    }
    function handleWsDragOver({ event }) {
        event.preventDefault();
        if (event.dataTransfer) event.dataTransfer.dropEffect = 'move';
    }
    function handleWsDrop({ event, item }) {
        event.preventDefault();
        event.stopPropagation();
        const raw = event.dataTransfer?.getData('workspace-item');
        if (!raw) return;
        try {
            const dragged = JSON.parse(raw);
            if (dragged.session !== ctx.id || dragged.revision !== findNode(dragged.id)?.revision) return;
            return moveItem(dragged.id, item ? (item.type === 'folder' ? item.id : item.parent_id) : null);
        } catch { notify('無效的拖放項目。'); }
    }

    function refreshDrafts() {
        const opened = new Set(tabs.value.map(t => t.localId));
        localDrafts.value = ctx.journal.list().filter(row => !opened.has(row.draftId));
        guestDrafts.value = guestJournal?.list() || [];
    }

    function recoverLocalDraft(row, fromGuest = false, focus = true) {
        const journal = fromGuest ? guestJournal : ctx.journal;
        if (!journal || row?.owner !== journal.owner || (fromGuest && !cloud())) return null;
        const record = journal.list().find(d => d.draftId === row.draftId);
        if (!record) { refreshDrafts(); return null; }
        const already = !fromGuest && tabs.value.find(t => t.localId === record.draftId);
        if (already) {
            if (focus) activateDeckTab(already.id);
            return already;
        }
        let item = fromGuest || ctx.owner === 'guest' ? null : record.item;
        let fork = fromGuest;
        if (item && (ctx.deleted.has(item.id) || ctx.deleting.has(item.id) || bound(item.id))) {
            if (!focus || !confirm('此文件已開啟或已刪除。要保留原草稿，另開一份獨立副本嗎？')) return null;
            item = null;
            fork = true;
        }
        try {
            if (item) {
                checkItem(item, item.id);
                required(!item.read_only);
            }
            const decoded = DeckCodec.decode(record.document ?? record.instances);
            const meta = record.document ? decoded.meta : { ...record.meta,
                unresolved: [...(record.meta?.unresolved || []), ...decoded.meta.unresolved] };
            const tab = dm.createDeckTab({ title: fork && !fromGuest ? copyName(record.title) : record.title,
                source: item ? 'workspace' : 'scratch', dirty: true, workspaceItem: item, cards: decoded.cards, meta });
            // Recovered changes never issue a PUT until explicitly resumed.
            if (!fork) {
                tab.localId = record.draftId;
                tab.hasBackup = true;
                tab.draftId = record.editorId || record.draftId;
            }
            tab.editSeq = version(record.editSeq) ? record.editSeq : 1;
            tab.lastAction = record.action;
            if (item) {
                tab.paused = true;
                tab.invalidParent = !!findNode(item.id)?.invalid_parent;
                tab.ackedSeq = record.ackedSeq || 0;
                tab.syncError = record.error;
                if (record.pending) {
                    const pending = record.pending;
                    required(pending.owner === ctx.owner && pending.draftId === tab.draftId && pending.itemId === item.id && pending.base === item.revision &&
                        pending.seq <= tab.editSeq && pending.seq > tab.ackedSeq && pending.key && pending.content);
                    tab.pendingSave = Object.freeze({ ...pending, sessionId: ctx.id });
                } else if (findNode(item.id)?.read_only) {
                    saveFailed(tab, problem(403, { error: 'read_only_content' }));
                } else if (findNode(item.id)?.revision > Math.max(item.revision, record.error?.revision || 0)) {
                    saveFailed(tab, problem(409, { error: 'revision_conflict', current_revision: findNode(item.id).revision }));
                }
            }
            tabs.value.push(tab);
            const live = byId(tab.id);
            // Upgrade recovered legacy rows only after the tab owns the fully decoded document.
            if (record.instances != null && !fork) ctx.journal.persist(live);
            if (focus) activateDeckTab(live.id);
            hydrate(live);
            remember();
            refreshDrafts();
            return live;
        } catch (e) {
            notify(`本機版本未能復原，原文已保留：${e.message}`);
            return null;
        }
    }

    function discardLocalDraft(row) {
        if (row.owner !== ctx.owner || tabs.value.some(t => t.localId === row.draftId)) return;
        if (!confirm(`永久移除本機草稿「${row.title}」？不會刪除伺服器文件。`)) return;
        ctx.journal.remove(row.draftId);
        refreshDrafts();
        if (localDrafts.value.some(d => d.draftId === row.draftId)) notify('草稿已變更或無法移除，已保留原檔。');
    }

    function persistAll() {
        const results = tabs.value.map(tab => ctx.journal.persist(tab));
        remember();
        return results.every(Boolean);
    }
    function prepareLeave() {
        if (!persistAll()) {
            notify('有草稿未能保存到本機，請先匯出，再切換帳戶。');
            return false;
        }
        return true;
    }
    function beforeUnload(event) {
        const safe = persistAll();
        if (!safe || ctx.lanes.size || tabs.value.some(t => t.dirty && t.workspaceItemId)) {
            event.preventDefault();
            event.returnValue = '';
        }
    }
    function visibility() {
        if (document.visibilityState !== 'hidden') return;
        persistAll();
        tabs.value.filter(t => t.workspaceItemId && t.dirty && !t.locked).forEach(t => ctx.save(t));
    }
    function storageChanged(event) {
        if (event.key?.startsWith(ctx.journal.prefix) || (guestJournal && event.key?.startsWith(guestJournal.prefix))) refreshDrafts();
    }

    const sharing = useEditorSharing({ session: () => ctx, active, byId, bound, cloud, notify, openDeck,
        saveAsNewDeck, operationFailed, refreshPublicDecks: options.refreshPublicDecks });

    async function setAccount(user, initial = false) {
        const backupFailed = ctx && !persistAll();
        if (ctx) {
            ctx.dispose();
        }
        resetting = true;
        cancelOpening();
        ++treeSeq;
        workspaceTree.value = [];
        expandedFolders.value.clear();
        deletingItem.value = workspaceLoading.value = sessionExpired.value = false;
        workspaceError.value = storageWarning.value = treeIssue.value = '';
        if (backupFailed) storageWarning.value = '帳戶已切換。之前的部分修改未能備份，請用原帳戶檢查。';
        Object.assign(wsContextMenu, { visible: false, item: null });
        wsModal.busy = false;
        cancelWsModal();
        sharing.resetSharing();
        const owner = user?.id != null ? `user:${user.id}` : 'guest';
        wsView.value = owner === 'guest' ? 'local' : 'cloud';
        wsQuery.value = '';
        wsSort.value = 'original';
        wsHistory.value = (globalThis.window?.innerWidth ?? 1024) >= 768;
        wsRecent.value = [];
        const s = ctx = new WorkspaceSession(owner, dm, {
            applyACK, saveFailed, remember, storageWarning: warn,
            expired() {
                sessionExpired.value = true;
                notify(problem(401));
                persistAll();
            }
        });
        s.initial = initial;
        s.reopening = new Map();
        dm.canvasMarks.value = '';
        seasonRequest = null;
        sessionId.value = s.id;
        guestJournal = owner === 'guest' ? null : new EditorJournal('guest', warn);
        if (!initial) {
            tabs.value = [dm.createDeckTab()];
            dm.activeDeckTabId.value = tabs.value[0].id;
        }
        tabs.value.forEach(register);
        localDrafts.value = guestDrafts.value = [];
        resetting = false;
        if (initial) return;
        const recent = s.journal.readWindow('recent', []);
        if (Array.isArray(recent)) wsRecent.value = [...new Set(recent.filter(k => typeof k === 'string'))].slice(0, 30);
        const opened = s.journal.readWindow('open', []);
        refreshDrafts();
        const reopen = [];
        for (const info of Array.isArray(opened) ? opened : []) {
            if (!info?.draftId) continue;
            const local = localDrafts.value.find(d => d.draftId === info.draftId);
            if (local) recoverLocalDraft(local, false, !!info.active);
            else if (info.itemId && owner !== 'guest' && !s.reopening.has(info.itemId)) {
                reopen.push(info);
                s.reopening.set(info.itemId, info);
            }
        }
        const ticket = focusSeq;
        if (owner !== 'guest') {
            const tree = loadWorkspace();
            await Promise.all(reopen.map(async info => {
                try {
                    const loaded = await detail(s, info.itemId);
                    if (!s.alive || !s.reopening.has(loaded.id) || bound(loaded.id) || s.deleted.has(loaded.id) || s.deleting.has(loaded.id)) return;
                    if (findNode(loaded.id)?.revision > loaded.revision) throw Error('重開時文件已有新版本，請從雲端重新開啟。');
                    install(loaded, decodeItem(loaded), null, info.active && ticket === focusSeq);
                } catch (e) { if (s.alive) notify(e); }
                finally { s.reopening.delete(info.itemId); }
            }));
            await tree;
        }
        if (s.alive) remember();
    }

    // Register membership, not deck contents. Imported pages (including AI
    // and /card/) follow exactly the same focus and persistence path.
    setAccount(null, true);
    dm.onEdit(onEdit);
    watch(() => tabs.value.map(t => t.id), () => {
        if (!resetting) tabs.value.forEach(register);
    }, { flush: 'sync' });
    watch(dm.activeDeckTabId, (id, previous) => {
        if (resetting) return;
        cancelOpening();
        const old = byId(previous), tab = byId(id);
        if (tab) { noteVisit(tab); reveal(tab.workspaceItemId); }
        if (old?.dirty && old.workspaceItemId && !old.locked && !old.paused && !old.syncError) ctx.save(old);
        if (tab?.workspaceItemId && !tab.timelineLoading) readTimeline(tab);
        remember();
    }, { flush: 'sync' });
    watch(() => wsModal.mode, (mode, previous) => {
        if (wsModal.visible && previous === 'conflict' && mode === 'save') {
            document.querySelector('.ws-file-layer input')?.focus();
        }
    }, { flush: 'post' });
    // On mobile the keyboard can shrink only the visual viewport, not 100dvh.
    watch(() => wsModal.visible, (open, _, cleanup) => {
        const viewport = window.visualViewport;
        if (!open || !viewport) return;
        const fit = () => {
            wsViewport.value = { '--ws-top': `${viewport.offsetTop}px`, '--ws-height': `${viewport.height}px` };
        };
        fit();
        viewport.addEventListener('resize', fit);
        viewport.addEventListener('scroll', fit);
        cleanup(() => {
            viewport.removeEventListener('resize', fit);
            viewport.removeEventListener('scroll', fit);
            wsViewport.value = null;
        });
    });

    Vue.onMounted(() => {
        window.addEventListener('beforeunload', beforeUnload);
        window.addEventListener('pagehide', persistAll);
        window.addEventListener('storage', storageChanged);
        document.addEventListener('visibilitychange', visibility);
    });
    Vue.onUnmounted(() => {
        persistAll();
        ctx.dispose();
        window.removeEventListener('beforeunload', beforeUnload);
        window.removeEventListener('pagehide', persistAll);
        window.removeEventListener('storage', storageChanged);
        document.removeEventListener('visibilitychange', visibility);
    });

    const tabCount = tab => EditorAPI.total(tab.deck, tab.meta);
    const validationLabels = {
        rotation: '不屬於目前標準賽輪替範圍', deck_size: '張數不符', max_copies: '同名卡超出上限',
        no_basic_pokemon: '沒有基礎寶可夢', ace_spec_limit: 'ACE SPEC 超出上限', radiant_limit: '光輝寶可夢超出上限',
        unresolved_card: '未配對卡片', unknown_printing: '不明印刷編號', missing_regulation_mark: '缺乏賽制標記',
        no_official_legality_evidence: '缺乏官方合法性證明', stale_count_on_instance: '逐張記錄中有舊數量欄位'
    };
    const validationDetails = report => {
        if (!report) return [];
        const labels = { violations: '違規', unverified_cards: '未核實', warnings: '提示' };
        return Object.keys(labels).flatMap(key => !Array.isArray(report[key]) ? [] : report[key].map(issue => {
            const code = issue?.code || issue?.reason;
            const detail = validationLabels[code] ? [validationLabels[code], issue.name || issue.names?.join('／'),
                issue.printingId, issue.total != null ? `${issue.total} / ${issue.expected}` : '',
                issue.count != null ? `${issue.count} / ${issue.limit}` : '', issue.qty ? `×${issue.qty}` : '', `(${code})`]
                .filter(Boolean).join(' · ') : typeof issue === 'string' ? issue : JSON.stringify(issue);
            return `${labels[key]}：${detail}`;
        }));
    };
    const saveStatus = computed(() => {
        const tab = active.value;
        if (!tab) return '';
        if (tab.readOnly) return '唯讀 · 待核對';
        if (tab.localIssue) return '未能在本機備份';
        if (sessionExpired.value && tab.workspaceItemId) return '登入失效 · 暫停同步';
        if (tab.saving) return '儲存中…';
        if (tab.syncError?.status === 403) return '沒有寫入權限';
        if (tab.syncError?.status === 404) return '找不到雲端文件';
        if (tab.syncError) return tab.syncError.status === 409 ? '版本衝突' : '未同步';
        if (tab.invalidParent) return '父層異常 · 暫停同步';
        if (tab.paused) return '待確認同步';
        if (tab.locked) return '處理中…';
        if (!tab.workspaceItemId) return tab.dirty ? '只存於此瀏覽器' : '本機草稿';
        return tab.dirty ? '等待儲存' : '已儲存';
    });
    return {
        wsView, wsQuery, wsSort, wsRows, wsCloudTree, wsOpening, wsOpenError, wsHistory, wsCanRestore, cancelOpening, wsTreeKeys,
        wsDestinations, wsDestination, wsModalTitle, wsModalAction, wsViewport, showWsMenu, wsMenuBlocked, wsMenuCanMove,
        changeWsView, openWsRow, createLocalDraft, openMoveModal, openWsConflict, reviewConflict, copyConflict,
        ...sharing, getSessionId, setAccount, prepareLeave, localDrafts, guestDrafts, recoverLocalDraft,
        discardLocalDraft, refreshDrafts, workspaceError, treeIssue, storageWarning, sessionExpired, saveStatus,
        tabCount, validationDetails, validateTab, hydrate, workspaceVisible, workspaceTree, workspaceLoading, currentItem,
        hasUnsavedChanges, timelineEntries, timelineLoading, timelineRestoring, wsContextMenu, wsModal,
        expandedFolders, isWorkspaceAvailable, loadWorkspace, saveCurrentDeck, saveActiveTabAsWorkspace,
        flushActiveWorkspaceAutosave, flushWorkspaceTabAutosave, loadTimeline, restoreTimeline,
        formatTimelineTime, openDeck, reloadDeck, activateDeckTab, closeDeckTab, toggleFolder, closeCurrent,
        saveAsNewDeck, createNewDeck, createNewFolder, deleteItem, deletingItem, moveItem, openRenameModal,
        toggleWorkspace: () => { workspaceVisible.value = !workspaceVisible.value; },
        openWsContextMenu, closeWsContextMenu, handleWsContextAction, submitWsModal, cancelWsModal,
        handleWsDragStart, handleWsDragOver, handleWsDrop
    };
}
