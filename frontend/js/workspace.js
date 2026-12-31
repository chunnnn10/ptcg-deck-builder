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
    const wsModal = reactive({ visible: false, busy: false });
    const timelineEntries = computed(() => active.value?.timeline || []);
    const timelineLoading = computed(() => !!active.value?.timelineLoading);
    const timelineRestoring = computed(() => !!active.value?.restoring);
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
    const findNode = (id, nodes = workspaceTree.value) => {
        for (const node of nodes) {
            if (node.id === id) return node;
            const found = node.children && findNode(id, node.children);
            if (found) return found;
        }
        return null;
    };
    const formatTimelineTime = value => {
        const date = new Date(value);
        return !value || Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-HK', {
            month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'
        });
    };

    function remember() {
        if (resetting || !ctx.alive || ctx.initial) return;
        ctx.journal.writeWindow('open', tabs.value.filter(t => t.dirty || t.workspaceItemId).map(t => ({
            draftId: t.localId, itemId: t.workspaceItemId, active: t.id === dm.activeDeckTabId.value
        })));
    }

    function register(tab) {
        if (tab.sessionId === ctx.id) return;
        ctx.register(tab);
        if (tab.dirty && !resetting) ctx.journal.persist(tab);
    }

    function onEdit(tab, action) {
        if (!ctx.owns(tab)) return;
        tab.lastAction = action;
        tab.validation = null;
        tab.validationIssue = '';
        // A corrected payload can be submitted after a definitive rejection;
        // a conflict or an uncertain commit always needs an explicit choice.
        if ([400, 413, 422].includes(tab.syncError?.status)) tab.syncError = null;
        ctx.journal.persist(tab);
        remember();
        ctx.schedule(tab);
    }

    const saveFailed = (tab, e) => {
        tab.syncError = { message: e.message, status: e.status, revision: e.revision, retryable: !!e.retryable };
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
            if (key in item) node[key] = item[key];
        }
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
        if (latest > data.revision && !tab.dirty) {
            // A replay is the ACK for our write, not proof of current state.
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
            const cards = await DeckCodec.hydrate(deckRef);
            if (!s.owns(tab) || tab.hydrateToken !== token || seq !== tab.editSeq || tab.deck !== deckRef) return;
            required(cards.length === deckRef.length && cards.every((c, i) => c.uniqueId === deckRef[i].uniqueId &&
                DeckCodec.printingId(c) === DeckCodec.printingId(deckRef[i])));
            tab.deck = cards;
            tab.hydrateIssue = cards.some(c => c.catalogMissing) ? '部分印刷編號仍未能在卡庫核實。' : '';
        } catch {
            if (s.owns(tab) && tab.hydrateToken === token && tab.editSeq === seq) tab.hydrateIssue = '卡面未能完整載入；印刷編號仍保留。';
        } finally {
            if (tab.hydrateToken === token) tab.hydrating = false;
        }
    }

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
        updateSummary(item);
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
        const s = ctx, id = item.id, ticket = ++focusSeq;
        if (s.deleted.has(id) || s.deleting.has(id)) return null;
        const existing = bound(id);
        if (existing) {
            activateDeckTab(existing.id);
            return existing;
        }
        try {
            const loaded = await detail(s, id);
            if (!s.alive || ticket !== focusSeq || s.deleted.has(id) || s.deleting.has(id)) return null;
            if (bound(id)) return bound(id);
            if (findNode(id)?.revision > loaded.revision) throw Error('讀取期間文件已變更，請再開啟。');
            return install(loaded, decodeItem(loaded));
        } catch (e) {
            if (s.alive && ticket === focusSeq) notify(e);
            return null;
        }
    }

    async function reloadDeck(tab, automatic = false) {
        const s = ctx, id = tab?.workspaceItemId;
        if (!id || !s.owns(tab) || tab.locked || tab.saving || s.deleting.has(id) || (automatic && tab.dirty)) return false;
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
                if (!confirm(`「${tab.title}」本機 ${EditorAPI.total(tab.deck, tab.meta)} 張（基於 v${tab.baseRevision}），伺服器 v${item.revision} ${EditorAPI.total(decoded.cards, decoded.meta)} 張。\n重新載入會捨棄本機變更。需要保留請取消並另存副本。`)) return false;
            }
            install(item, decoded, tab);
            return true;
        }).catch(e => { operationFailed(s, tab, e); return false; }).finally(() => {
            tab.locked = false;
            if (tab.dirty && s.owns(tab)) s.schedule(tab);
        });
    }

    function checkTree(nodes, seen = new Set()) {
        required(Array.isArray(nodes));
        for (const node of nodes) {
            required(node && !seen.has(node.id) && ['deck', 'folder'].includes(node.type));
            checkItem(node, node.id, node.type);
            seen.add(node.id);
            checkTree(node.children ?? [], seen);
        }
    }

    async function loadWorkspace() {
        if (!isWorkspaceAvailable.value || ctx.owner === 'guest') return false;
        const s = ctx, ticket = ++treeSeq;
        const known = new Set(tabs.value.map(t => t.workspaceItemId).filter(Boolean));
        workspaceLoading.value = true;
        try {
            const data = await s.request('/api/workspace');
            if (!s.alive || ticket !== treeSeq) return false;
            checkTree(data.workspace);
            treeIssue.value = '';
            workspaceTree.value = data.workspace;
            for (const tab of tabs.value) {
                const node = tab.workspaceItemId && findNode(tab.workspaceItemId);
                if (!node) {
                    if (known.has(tab.workspaceItemId) && !tab.saving && !tab.locked && !tab.pendingSave) {
                        s.stopTimer(tab);
                        saveFailed(tab, problem(404));
                        s.journal.persist(tab);
                    }
                    continue;
                }
                tab.invalidParent = !!node.invalid_parent;
                if (node.revision < tab.baseRevision) updateSummary(tab.workspaceItem);
                if (node.revision <= tab.baseRevision || tab.locked || tab.saving || tab.pendingSave) continue;
                if (tab.dirty) {
                    s.stopTimer(tab);
                    saveFailed(tab, problem(409, { error: 'revision_conflict', current_revision: node.revision }));
                    s.journal.persist(tab);
                } else reloadDeck(tab, true);
            }
            return true;
        } catch (e) {
            if (s.alive && ticket === treeSeq) treeIssue.value = `未能載入工作區：${e.message}`;
            return false;
        } finally {
            if (s.alive && ticket === treeSeq) workspaceLoading.value = false;
        }
    }

    function activateDeckTab(tabId) {
        ++focusSeq;
        return dm.activateDeckTab(tabId);
    }

    function removeTab(s, tab, keepLocal = false) {
        if (!s.owns(tab)) return false;
        s.forget(tab);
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
    const saveCurrentDeck = () => active.value?.workspaceItemId ? ctx.save(active.value, true) : saveAsNewDeck();

    function restoreTimeline(entry) {
        const s = ctx, tab = active.value, id = tab?.workspaceItemId;
        if (!id || blocked(tab) || tab.invalidParent || tab.syncError || tab.paused || !cloud() || entry?.item_id !== id || entry.read_only ||
            !tab.timeline?.some(e => e.id === entry.id)) return false;
        const tid = entry.id;
        if (!confirm(`先儲存「${tab.title}」的變更，再還原「${entry.action || tid}」為新版本？`)) return false;
        tab.restoring = tab.locked = true;
        return s.enqueue(id, async () => {
            if (!await s.drain(tab) || !s.owns(tab, id)) throw Error('未能確認目前版本；沒有還原，請先處理待存變更。');
            const base = tab.baseRevision, seq = tab.editSeq;
            const data = await s.command('POST', `${itemPath(id)}/timeline/${encodeURIComponent(tid)}/restore`,
                { base_revision: base }, ack => {
                    checkWrite(ack, id, base);
                    required(String(ack.restored_from) === String(tid) && ack.content != null);
                });
            if (!s.owns(tab, id) || tab.editSeq !== seq || tab.baseRevision !== base) return false;
            const item = { ...data.item, content: data.content };
            install(item, decodeItem(item), tab, false, data.validation);
            return true;
        }).catch(e => { operationFailed(s, tab, e); return false; }).finally(() => {
            tab.restoring = tab.locked = false;
        });
    }

    function showEditorDialog(mode, { tab = null, item = null, type = 'deck', name, parentId = null, thenShare = false } = {}) {
        if (wsModal.busy || (tab && blocked(tab))) return false;
        Object.assign(wsModal, {
            visible: true, busy: false, token: uid(), mode, type, name, parentId, thenShare,
            itemId: item?.id, item, tabId: tab?.id, sessionId: ctx.id, seq: tab?.editSeq,
            boundId: tab?.workspaceItemId, epoch: tab?.historyToken, title: tab?.title, error: '', uncertain: false, payload: null
        });
        return true;
    }
    function cancelWsModal() {
        if (wsModal.busy) return;
        Object.assign(wsModal, { visible: false, token: null, item: null, tabId: null, payload: null, name: '', title: '', error: '' });
    }
    function saveAsNewDeck(parentId = null, tab = active.value, thenShare = false) {
        if (!tab || (ctx.owner !== 'guest' && !cloud())) return false;
        return showEditorDialog(ctx.owner === 'guest' ? 'local' : 'save', { tab, name: tab.title, parentId, thenShare });
    }
    const saveActiveTabAsWorkspace = parentId => saveAsNewDeck(parentId);
    function createNewDeck(parentId = null) {
        if (ctx.owner !== 'guest' && !cloud()) return false;
        return showEditorDialog(ctx.owner === 'guest' ? 'localNew' : 'create', { name: '新牌組', parentId });
    }
    const createNewFolder = (parentId = null) => cloud() && showEditorDialog('createFolder', { type: 'folder', name: '新資料夾', parentId });
    const openRenameModal = item => cloud() && showEditorDialog('rename', { item, type: item.type, name: item.name });

    async function changeItem(item, fields, move = false) {
        const s = ctx, id = item.id, tab = bound(id);
        if (!cloud() || (tab && blocked(tab)) || s.deleting.has(id) || s.deleted.has(id)) return false;
        if (tab) tab.locked = true;
        try {
            return await s.enqueue(id, async () => {
                // An orphan cannot be saved under its current parent. Moving
                // just the binding is safe; keep any unsent edits paused.
                const repair = move && tab?.invalidParent && !tab.pendingSave && !tab.syncError;
                if (tab && (!s.owns(tab, id) || (!repair && !await s.drain(tab)))) throw Error('請先處理這份文件的待存變更。');
                const base = tab ? tab.baseRevision : item.revision;
                required(version(base));
                const data = await s.command(move ? 'POST' : 'PUT', itemPath(id) + (move ? '/move' : ''),
                    { ...fields, base_revision: base }, ack => {
                        checkWrite(ack, id, base, item.type);
                        required(move ? ack.item.parent_id === fields.parent_id : ack.item.name === fields.name);
                    });
                if (!s.alive) return false;
                if (tab && s.owns(tab, id) && tab.baseRevision === base) {
                    applyACK(tab, data);
                    tab.bindingEpoch = uid();
                    if (repair) {
                        tab.invalidParent = false;
                        tab.paused = tab.dirty;
                        s.journal.persist(tab);
                    }
                }
                updateSummary(data.item);
                await loadWorkspace();
                return true;
            });
        } catch (e) {
            operationFailed(s, tab, e);
            return false;
        } finally { if (tab) tab.locked = false; }
    }

    async function submitWsModal() {
        if (!wsModal.visible || wsModal.busy || wsModal.sessionId !== ctx.id) return false;
        const s = ctx, form = { ...wsModal }, name = form.name.trim(), tab = byId(form.tabId);
        const current = () => s.alive && form.token === wsModal.token && wsModal.visible;
        const focusTicket = focusSeq;
        wsModal.error = '';
        if (!name) { wsModal.error = '請輸入名稱。'; return false; }
        if (form.tabId && (blocked(tab) || tab.editSeq !== form.seq || tab.historyToken !== form.epoch ||
            tab.workspaceItemId !== form.boundId || tab.title !== form.title)) {
            wsModal.error = '來源分頁已關閉或變更，請取消後重新選擇。';
            return false;
        }
        wsModal.busy = true;
        if (tab) tab.locked = true;
        let saved = null;
        try {
            if (form.mode === 'local' || form.mode === 'localNew') {
                const local = tab || dm.openImportedDeckTab({ title: name, source: 'scratch', cards: [] });
                local.title = name;
                local.dirty = true;
                if (!s.journal.persist(local)) {
                    Object.assign(wsModal, { mode: 'local', tabId: local.id, seq: local.editSeq, boundId: null,
                        epoch: local.historyToken, title: local.title });
                    throw Error(local.localIssue);
                }
                remember();
            } else if (form.mode === 'rename') {
                if (!await changeItem(form.item, { name })) throw Error(workspaceError.value || '未能改名。');
            } else {
                if (!cloud()) return false;
                const fields = form.payload || { type: form.type, name, parent_id: form.parentId };
                if (!form.payload && form.type === 'deck') fields.content = tab ? encode(tab, name) : DeckCodec.encode([], { title: name });
                wsModal.payload = fields;
                const key = form.boundId || tab?.draftId || `new:${form.parentId || 'root'}`;
                const result = await s.enqueue(key, async () => {
                    if (!current() || (tab && !s.owns(tab, form.boundId))) return false;
                    const data = await s.command('POST', '/api/workspace/item', fields, ack => {
                        checkWrite(ack, ack.item?.id, 0, form.type);
                        required(ack.item.name === fields.name && ack.item.parent_id === fields.parent_id);
                        if (fields.content) required(ack.item.card_count === EditorAPI.total(tab?.deck || [], tab?.meta));
                    }, tab?.draftId);
                    if (!s.alive) return false;
                    if (form.parentId) expandedFolders.value.add(form.parentId);
                    if (form.type === 'deck') {
                        if (tab && !form.boundId && s.owns(tab, form.boundId) && tab.editSeq === form.seq && !bound(data.item.id)) {
                            tab.ackedSeq = form.seq;
                            tab.dirty = false;
                            applyACK(tab, data);
                            s.journal.persist(tab);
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
            if (current()) { wsModal.visible = false; wsModal.payload = null; }
            return true;
        } catch (e) {
            if (current()) {
                wsModal.error = e.message;
                wsModal.uncertain = !!e.retryable;
                if (!wsModal.uncertain) wsModal.payload = null;
                if (e.validation && tab) tab.validation = e.validation;
            }
            return false;
        } finally {
            if (tab) tab.locked = false;
            if (s.alive && form.token === wsModal.token) {
                wsModal.busy = false;
                if (saved && form.thenShare) sharing.openForTab(saved);
            }
        }
    }

    function moveItem(itemId, newParentId) {
        const item = findNode(itemId);
        if (!item || itemId === newParentId || (!item.invalid_parent && item.parent_id === newParentId) ||
            (newParentId && findNode(newParentId)?.type !== 'folder')) return false;
        return changeItem(item, { parent_id: newParentId }, true);
    }

    async function deleteItem(item) {
        if (!cloud() || !item?.id || deletingItem.value) return false;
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
            affected.forEach(tab => { tab.locked = false; });
            keys.forEach(k => s.deleting.delete(k));
            if (s.alive) deletingItem.value = false;
        }
    }

    const toggleFolder = id => expandedFolders.value.has(id) ? expandedFolders.value.delete(id) : expandedFolders.value.add(id);
    function openWsContextMenu({ event, item }) {
        event.preventDefault();
        event.stopPropagation();
        Object.assign(wsContextMenu, { visible: true, item, x: Math.max(0, Math.min(event.clientX, window.innerWidth - 180)),
            y: Math.max(0, Math.min(event.clientY, window.innerHeight - 230)) });
    }
    const closeWsContextMenu = () => { wsContextMenu.visible = false; };
    function handleWsContextAction(action) {
        const item = wsContextMenu.item;
        closeWsContextMenu();
        if (!item) return;
        const parent = item.type === 'folder' ? item.id : null;
        switch (action) {
            case 'open': return parent ? toggleFolder(parent) : openDeck(item);
            case 'rename': return openRenameModal(item);
            case 'moveRoot': return moveItem(item.id, null);
            case 'delete': return deleteItem(item);
            case 'newDeck': return createNewDeck(parent);
            case 'newFolder': return createNewFolder(parent);
            case 'publish': return sharing.publishDeck(item);
        }
    }
    function handleWsDragStart({ event, item }) {
        event.dataTransfer.setData('workspace-item', JSON.stringify({ id: item.id, session: ctx.id }));
        event.dataTransfer.effectAllowed = 'move';
    }
    function handleWsDragOver({ event }) {
        event.preventDefault();
        event.dataTransfer.dropEffect = 'move';
    }
    function handleWsDrop({ event, item }) {
        event.preventDefault();
        event.stopPropagation();
        const raw = event.dataTransfer.getData('workspace-item');
        if (!raw) return;
        try {
            const dragged = JSON.parse(raw);
            if (dragged.session !== ctx.id) return;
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
        const already = tabs.value.find(t => t.localId === record.draftId);
        if (already) return already;
        let item = fromGuest || ctx.owner === 'guest' ? null : record.item;
        if (item && (ctx.deleted.has(item.id) || ctx.deleting.has(item.id) || bound(item.id))) {
            if (!focus || !confirm('此文件已開啟或已刪除。要將本機版本開為獨立草稿嗎？')) return null;
            item = null;
        }
        try {
            if (item) checkItem(item, item.id);
            const decoded = DeckCodec.decode(record.document ?? record.instances);
            const tab = dm.createDeckTab({ title: record.title, source: item ? 'workspace' : 'scratch',
                dirty: true, workspaceItem: item, cards: decoded.cards, meta: record.document ? decoded.meta : record.meta });
            // Recovered changes never issue a PUT until explicitly resumed.
            if (!fromGuest) {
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
                }
            }
            tabs.value.push(tab);
            const live = byId(tab.id);
            if (focus) dm.activateDeckTab(live.id);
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
        if (ctx) {
            persistAll();
            ctx.dispose();
        }
        resetting = true;
        ++focusSeq;
        ++treeSeq;
        workspaceTree.value = [];
        expandedFolders.value.clear();
        deletingItem.value = workspaceLoading.value = sessionExpired.value = false;
        workspaceError.value = storageWarning.value = treeIssue.value = '';
        Object.assign(wsContextMenu, { visible: false, item: null });
        wsModal.busy = false;
        cancelWsModal();
        sharing.resetSharing();
        const owner = user?.id != null ? `user:${user.id}` : 'guest';
        const s = ctx = new WorkspaceSession(owner, dm, {
            applyACK, saveFailed, remember, storageWarning: warn,
            expired() {
                sessionExpired.value = true;
                notify(problem(401));
                persistAll();
            }
        });
        s.initial = initial;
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
        const opened = s.journal.readWindow('open', []);
        refreshDrafts();
        const reopen = [];
        for (const info of Array.isArray(opened) ? opened : []) {
            if (!info?.draftId) continue;
            const local = localDrafts.value.find(d => d.draftId === info.draftId);
            if (local) recoverLocalDraft(local, false, !!info.active);
            else if (info.itemId && owner !== 'guest') reopen.push(info);
        }
        const ticket = focusSeq;
        if (owner !== 'guest') {
            const tree = loadWorkspace();
            await Promise.all(reopen.map(async info => {
                try {
                    const loaded = await detail(s, info.itemId);
                    if (!s.alive || bound(loaded.id) || s.deleted.has(loaded.id) || s.deleting.has(loaded.id)) return;
                    install(loaded, decodeItem(loaded), null, info.active && ticket === focusSeq);
                } catch (e) { if (s.alive) notify(e); }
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
        ++focusSeq;
        const old = byId(previous), tab = byId(id);
        if (old?.dirty && old.workspaceItemId && !old.locked && !old.paused && !old.syncError) ctx.save(old);
        if (tab?.workspaceItemId && !tab.timelineLoading) readTimeline(tab);
        remember();
    }, { flush: 'sync' });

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
        if (tab.saving) return '儲存中…';
        if (tab.syncError) return tab.syncError.status === 409 ? '版本衝突' : '未同步';
        if (tab.invalidParent) return '父層異常 · 暫停同步';
        if (tab.paused) return '待確認同步';
        if (tab.locked) return '處理中…';
        if (!tab.workspaceItemId) return tab.dirty ? '只存於此瀏覽器' : '本機草稿';
        return tab.dirty ? '等待儲存' : '已儲存';
    });
    return {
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
