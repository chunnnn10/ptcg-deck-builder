// A publication is a snapshot of a confirmed Workspace revision. Never resolve
// the active tab or infer the current state of a link from an old command ACK.
function useEditorSharing({ session, active, byId, bound, cloud, notify, openDeck,
    saveAsNewDeck, operationFailed, refreshPublicDecks }) {
    const { reactive, computed, ref, watch, nextTick } = Vue;
    const { itemPath, linkPath, version, uid, required } = EditorAPI;
    const six = code => typeof code === 'string' && /^[a-zA-Z0-9]{6}$/.test(code);
    const text = value => typeof value === 'string' && !!value.trim();
    const empty = () => ({ token: null, tabId: null, itemId: null, title: '', seq: null,
        base: null, epoch: null, binding: null, opening: false, denied: '', loading: false, readToken: null,
        busy: false, phase: '', loaded: false, shares: [], choice: '', error: '', result: null, receipt: null,
        validation: null, retry: null, revokeRetry: null, preview: false, slow: false,
        copyStatus: '', copyToken: null, manual: '', history: null, historyError: '', historyCode: '',
        historyOpen: false, historyToken: null, historyBusy: false, releaseId: '' });
    const share = reactive(empty());
    const showSaveModal = ref(false);
    const saveIsPublic = ref(false);
    const isSaving = computed(() => share.busy);
    const saveDeckName = computed(() => share.title);
    const savedDeckId = computed(() => share.result?.share_id || '');
    const showShareModal = computed(() => showSaveModal.value && !!share.result);
    const source = () => byId(share.tabId);
    const shareSource = computed(source);
    const shareTarget = computed(() => share.shares.find(row => !row.revoked && share.choice === `update:${row.share_id}`));
    const current = (s, token) => s === session() && s.alive && !s.expired && !!token && share.token === token && showSaveModal.value;
    const sameSource = (s, tab) => s.owns(tab, share.itemId) && tab === source() && tab.bindingEpoch === share.binding &&
        tab.historyToken === share.epoch && tab.editSeq === share.seq && tab.title === share.title;
    const shareBlocked = computed(() => {
        const tab = source();
        return !tab || !sameSource(session(), tab) || tab.readOnly || tab.locked || tab.paused || tab.invalidParent ||
            !!tab.syncError || !version(tab.baseRevision) || (!tab.dirty && tab.ackedSeq !== share.seq);
    });
    const shareSourceIssue = computed(() => {
        const tab = source();
        if (!tab || !sameSource(session(), tab)) return '來源分頁已變更，請關閉後重新開啟分享。';
        if (tab.readOnly) return '這份文件只供檢視，請先核對原文。你仍可管理現有分享。';
        if (tab.invalidParent) return '請先將這份文件移至有效的資料夾。';
        if (tab.syncError) return `尚未同步。${tab.syncError.message}`;
        if (tab.paused) return '本機草稿已暫停同步。先確認儲存，再決定是否分享。';
        if (shareBlocked.value && !share.busy) return '來源版本未能確認，請回到工作區核對。';
        if (tab.meta?.unresolved?.length) return '尚有未配對的卡片，請回到牌組核對。';
        if (tab.deck.length !== 60) return `標準賽需要 60 張牌，現在有 ${tab.deck.length} 張。請先修改牌組。`;
        return '';
    });
    const shareCanSave = computed(() => {
        const tab = source();
        return tab?.dirty && sameSource(session(), tab) && !tab.readOnly && !tab.invalidParent &&
            (!tab.syncError || tab.syncError.retryable) && !tab.locked && !tab.saving && !share.busy && !share.retry;
    });
    const shareActivity = computed(() => share.opening ? '正在開啟來源文件…' : share.loading ? '正在核對分享碼…' :
        share.historyBusy ? '正在讀取分享紀錄…' : share.phase);
    watch(shareActivity, (value, _, cleanup) => {
        share.slow = false;
        if (!value) return;
        const timer = setTimeout(() => { share.slow = true; }, 4000);
        cleanup(() => clearTimeout(timer));
    });

    // Keep the search field and the dismiss control in the visible area when a
    // software keyboard resizes only the visual viewport, not the layout viewport.
    const shareViewport = ref({});
    watch(showSaveModal, (visible, _, cleanup) => {
        const view = window.visualViewport;
        if (!view || !visible) return;
        const adjust = () => { shareViewport.value = { height: `${view.height}px`, top: `${view.offsetTop}px` }; };
        adjust();
        view.addEventListener('resize', adjust);
        view.addEventListener('scroll', adjust);
        cleanup(() => {
            view.removeEventListener('resize', adjust);
            view.removeEventListener('scroll', adjust);
        });
    });
    function focusShare(selector = '#sharing-title', select = false) {
        const token = share.token;
        nextTick(() => {
            if (share.token !== token || !showSaveModal.value) return;
            const el = document.querySelector(`#sharing-panel ${selector}`);
            if (!el) return;
            el.focus({ preventScroll: true });
            if (select) el.select();
            el.scrollIntoView({ block: 'nearest' });
        });
    }
    function clearCopy() {
        share.copyToken = null;
        share.copyStatus = share.manual = '';
    }
    function clearHistory() {
        clearCopy();
        share.history = share.historyToken = null;
        share.historyBusy = share.historyOpen = false;
        share.releaseId = share.historyError = '';
    }
    // Typing a new code, including an invalid one, cancels the last read and
    // removes its preview and destructive action immediately.
    watch(() => share.historyCode, clearHistory, { flush: 'sync' });
    // A pending clipboard prompt or manual fallback belongs to the live head,
    // not to whichever private snapshot the player inspects next.
    watch(() => share.releaseId, clearCopy, { flush: 'sync' });
    function resetSharing() {
        showSaveModal.value = false;
        saveIsPublic.value = false;
        Object.assign(share, empty());
    }
    function closeSharing() {
        if (!share.busy) resetSharing();
    }
    function closeForTab(tab) {
        if (tab.id === share.tabId) resetSharing();
    }
    function deny(message) {
        Object.assign(share, empty(), { denied: message });
        saveIsPublic.value = false;
        focusShare();
    }
    // Session expiry can also originate in another editor request. Drop owner
    // data rather than leaving a previously loaded private version on screen.
    watch(() => showSaveModal.value && !cloud(), unavailable => {
        if (unavailable) deny('登入已失效。請用同一帳戶重新登入。');
    }, { flush: 'sync' });
    watch(() => showSaveModal.value && share.itemId && !sameSource(session(), source()), changed => {
        if (changed) deny('來源分頁已關閉、重新載入或變更。請重新開啟分享。');
    }, { flush: 'sync' });
    function refused(e) {
        if (e.status !== 401 && e.status !== 403) return false;
        deny(e.status === 401 ? '登入已失效。請用同一帳戶重新登入。' : '你沒有權限管理這項分享。請核對登入帳戶。');
        return true;
    }
    function invalidate(s) {
        if (!s.alive) return;
        Promise.resolve().then(() => s.alive && refreshPublicDecks?.()).catch(() => {
            if (s.alive) notify('未能重新載入公開列表，請稍後再試。');
        });
    }
    function start(phase) {
        clearCopy();
        share.busy = true;
        share.phase = phase;
        share.error = '';
        focusShare('[data-share-progress]');
    }
    function finish(s, token) {
        if (!current(s, token)) return;
        share.busy = false;
        share.phase = '';
        focusShare(share.error ? '[data-share-error]' : '#sharing-title');
    }
    function openForTab(tab) {
        if (share.busy || !cloud()) return false;
        if (!session().owns(tab) || tab.locked) {
            notify('來源分頁已關閉或仍在處理中，請稍後再試。');
            return false;
        }
        resetSharing();
        if (!tab.workspaceItemId) {
            if (tab.readOnly || !EditorAPI.total(tab.deck, tab.meta)) {
                deny(tab.readOnly ? '這份草稿只供檢視，不能發佈。' : '牌組仍是空的。請先加入卡片，再儲存和分享。');
                showSaveModal.value = true;
                return false;
            }
            // Workspace binds the ACK to this draft and calls openForTab again.
            return saveAsNewDeck(null, tab, true);
        }
        Object.assign(share, { token: uid(), tabId: tab.id, itemId: tab.workspaceItemId,
            title: tab.title, seq: tab.editSeq, epoch: tab.historyToken, binding: tab.bindingEpoch,
            base: tab.baseRevision, validation: tab.validation });
        showSaveModal.value = true;
        return readShares();
    }
    const openSaveModal = () => openForTab(active.value);
    async function publishDeck(item) {
        if (item?.type !== 'deck' || !item.id || share.busy || !cloud()) return false;
        const s = session(), existing = bound(item.id);
        if (existing) return openForTab(existing);
        resetSharing();
        const token = share.token = uid();
        share.opening = showSaveModal.value = true;
        const tab = await openDeck(item);
        if (!current(s, token)) return false;
        share.opening = false;
        if (tab && s.owns(tab, item.id)) return openForTab(tab);
        deny('未能開啟來源文件。請核對權限或在工作區重新載入。');
        return false;
    }
    function openShareManagement() {
        if (!cloud() || share.busy) return false;
        resetSharing();
        share.token = uid();
        showSaveModal.value = true;
        return true;
    }
    function backToShares() {
        if (share.busy) return;
        const code = share.historyCode;
        const preview = share.preview;
        share.preview = false;
        clearHistory();
        focusShare(preview ? '[data-preview]' : share.result ? '[data-manage]' : `[data-manage="${code}"]`);
    }
    function previewShareSource() {
        if (share.busy || !shareSource.value || shareSource.value.readOnly) return;
        share.preview = true;
        focusShare();
    }
    function chooseShare(row) {
        if (share.busy || share.retry) return;
        share.choice = row ? `update:${row.share_id}` : 'new';
        // Changing the destination must not carry a public choice over to a
        // private code. A new code always starts private.
        saveIsPublic.value = row?.is_public === true;
        share.error = '';
    }
    const sameRelease = (row, ack) => row && !row.revoked && row.share_id === ack.share_id &&
        row.share_revision === ack.share_revision && row.release_id === ack.release_id &&
        row.source_revision === ack.source_revision && row.is_public === ack.is_public;
    const readShares = (clearError = false) => !share.busy && !share.retry && !share.revokeRetry && loadShares(clearError);
    async function loadShares(clearError = false) {
        const s = session(), token = share.token, id = share.itemId;
        if (!id || !current(s, token) || !sameSource(s, source())) return false;
        if (clearError) share.error = '';
        clearHistory();
        const request = share.readToken = uid();
        share.loading = true;
        share.loaded = share.preview = false;
        share.receipt ||= share.result;
        share.result = null;
        share.choice = '';
        share.shares = [];
        saveIsPublic.value = false;
        try {
            const data = await s.request(`${itemPath(id)}/shares`);
            if (!current(s, token) || share.readToken !== request) return false;
            required(Array.isArray(data.shares) && data.shares.every(link => six(link?.share_id) && version(link.share_revision) &&
                text(link.release_id) && version(link.source_revision) && (link.item_id == null || link.item_id === id) &&
                typeof link.revoked === 'boolean' && typeof link.is_public === 'boolean' && !(link.revoked && link.is_public)) &&
                new Set(data.shares.map(link => link.share_id)).size === data.shares.length);
            share.shares = data.shares;
            share.loaded = true;
            if (share.receipt) {
                const ack = share.receipt;
                share.receipt = null;
                if (!data.shares.some(row => sameRelease(row, ack))) {
                    share.error = '分享狀態已變更，不能確認原來的連結。請核對最新紀錄。';
                    return false;
                }
                share.result = ack;
            }
            if (!data.shares.length) share.choice = 'create';
            return true;
        } catch (e) {
            if (current(s, token) && share.readToken === request && !refused(e)) {
                share.error = `未能核對最新分享：${e.message}`;
            }
            return false;
        } finally {
            if (current(s, token) && share.readToken === request) share.loading = false;
        }
    }

    function checkHistory(data, target, row) {
        required(text(data.share_id) && (data.share_id === target || (six(target) && six(data.share_id) &&
            data.share_id.toUpperCase() === target.toUpperCase())) && version(data.share_revision) &&
            typeof data.revoked === 'boolean' && typeof data.legacy === 'boolean' && Array.isArray(data.releases) &&
            (data.is_public == null || typeof data.is_public === 'boolean') && !(data.revoked && data.is_public));
        if (data.legacy) {
            required(!row && !data.releases.length && !data.release_id);
            return;
        }
        const releases = data.releases.sort((a, b) => b?.share_revision - a?.share_revision);
        const latest = releases[0];
        required(six(data.share_id) && text(latest?.item_id) && releases.every((r, i) => text(r?.release_id) &&
            r.item_id === latest.item_id && (r.share_id == null || r.share_id === data.share_id) &&
            version(r.source_revision) && version(r.share_revision) && typeof r.name === 'string' &&
            r.share_revision === data.share_revision - Number(data.revoked) - i) &&
            new Set(releases.map(r => r.release_id)).size === releases.length &&
            (data.release_id == null || data.release_id === latest.release_id));
        if (row) required(data.share_id === row.share_id && latest.item_id === share.itemId &&
            latest.release_id === row.release_id && latest.source_revision === row.source_revision &&
            data.revoked === row.revoked && data.share_revision === row.share_revision &&
            (data.is_public == null || data.is_public === row.is_public));
    }
    const readReleases = code => !share.busy && !share.retry && !share.revokeRetry && loadHistory(code);
    async function loadHistory(code) {
        const s = session(), token = share.token, target = String(code || '').trim();
        if (!current(s, token) || share.loading || share.opening) return false;
        const row = share.shares.find(link => link.share_id === target);
        if (share.itemId && !row) return false;
        clearHistory();
        share.historyCode = target;
        share.historyOpen = true;
        share.error = '';
        if (!target || /[\/\\\x00-\x1f]/.test(target) || target === '.' || target === '..') {
            share.historyError = '請輸入完整分享碼，而非網址。';
            focusShare('#sharing-code');
            return false;
        }
        const ticket = share.historyToken = uid();
        share.historyBusy = true;
        focusShare(share.itemId ? '#sharing-title' : '[data-share-progress]');
        try {
            const data = await s.request(`${linkPath(target)}/releases`);
            if (!current(s, token) || share.historyToken !== ticket) return false;
            checkHistory(data, target, row);
            share.history = data;
            share.releaseId = data.releases[0]?.release_id || '';
            return true;
        } catch (e) {
            if (!current(s, token) || share.historyToken !== ticket || refused(e)) return false;
            if (row && (e.status === 404 || e.reason === 'invalid_response')) {
                // The list and the history no longer describe the same head.
                share.error = '這個分享碼已變更或無法核對。請重新選擇。';
                await loadShares();
                return false;
            }
            share.historyError = e.status === 404 ? '找不到這個分享碼，或你沒有管理權限。請核對大小寫及帳戶。' :
                `未能讀取分享紀錄。${e.message}`;
            return false;
        } finally {
            if (current(s, token) && share.historyToken === ticket) {
                share.historyBusy = false;
                focusShare(share.history ? '[data-live-code]' : '[data-share-error]');
            }
        }
    }

    // Use frozen faces, never today's catalogue, for a release. Render only
    // display name, exact printing ID and quantity, not arbitrary metadata.
    const shareRelease = computed(() => share.history?.releases.find(row => row.release_id === share.releaseId));
    const historical = computed(() => !!share.history && !share.history.legacy &&
        shareRelease.value?.share_revision !== share.history.share_revision);
    const sharePreview = computed(() => {
        try {
            const release = shareRelease.value;
            let cards;
            if (share.preview) cards = source().deck;
            else if (share.history?.legacy) cards = DeckCodec.expand(share.history.legacy_deck);
            else if (release) {
                cards = DeckCodec.expand(release.deck ?? release.document);
                if (release.document && release.deck) {
                    const ids = DeckCodec.expand(release.document);
                    required(ids.length === cards.length && ids.every((card, i) => card.printingId === cards[i].printingId));
                }
                required(cards.length === 60);
            } else return null;
            const lines = new Map();
            for (const card of cards) {
                const id = DeckCodec.printingId(card);
                required(id);
                if (!lines.has(id)) lines.set(id, { id, name: card.name || card.card_name || id, qty: 0 });
                lines.get(id).qty++;
            }
            return { lines: [...lines.values()], total: cards.length };
        } catch { return null; }
    });

    // Explicit recovery for a paused draft / failed PUT. This is a save only,
    // not permission to publish after the ACK arrives.
    async function saveShareSource() {
        const s = session(), token = share.token, tab = source();
        if (!current(s, token) || !shareCanSave.value || !cloud()) return false;
        start('正在儲存來源文件…');
        tab.locked = true;
        try {
            const saved = await s.save(tab, true);
            if (!current(s, token) || !sameSource(s, tab)) return false;
            if (tab.syncError && refused(tab.syncError)) return false;
            if (!saved || tab.dirty || tab.ackedSeq !== share.seq || tab.syncError) {
                share.error = '未能確認儲存，沒有發佈。';
                return false;
            }
            share.base = tab.baseRevision;
            share.validation = tab.validation;
            return true;
        } finally {
            tab.locked = false;
            finish(s, token);
        }
    }
    async function submitSaveDeck() {
        const s = session(), token = share.token, tab = source(), id = share.itemId;
        if (!current(s, token) || share.busy || share.loading || share.historyOpen || share.preview || share.result ||
            share.receipt || share.revokeRetry || !share.loaded || !cloud()) return false;
        if (shareBlocked.value || s.deleting.has(id)) {
            share.error = shareSourceIssue.value || '請先處理草稿，然後重新確認發佈。';
            return false;
        }
        if (typeof saveIsPublic.value !== 'boolean') { share.error = '請重新選擇可見度。'; return false; }
        const visibility = saveIsPublic.value, choice = share.choice, target = shareTarget.value;
        const fields = { mode: target ? 'update' : choice, is_public: visibility };
        if (target) {
            fields.share_id = target.share_id;
            fields.base_share_revision = target.share_revision;
        } else if (choice !== (share.shares.length ? 'new' : 'create')) {
            share.error = '請選擇要更新的分享碼，或另發新碼。';
            return false;
        }
        const retry = share.retry;
        start('正在確認來源已儲存…');
        tab.locked = true;
        let attempted = false;
        try {
            return await s.enqueue(id, async () => {
                if (!current(s, token) || !sameSource(s, tab)) return false;
                const saved = await s.drain(tab);
                if (!current(s, token) || !sameSource(s, tab) || (tab.syncError && refused(tab.syncError))) return false;
                if (!saved || tab.dirty || tab.ackedSeq !== share.seq ||
                    tab.syncError || tab.invalidParent || tab.paused || tab.readOnly || s.deleting.has(id) || !version(tab.baseRevision)) {
                    share.error = '未能確認來源已儲存，沒有發佈。';
                    return false;
                }
                const revision = tab.baseRevision;
                share.base = revision;
                share.validation = tab.validation;
                fields.base_revision = revision;
                if (retry && JSON.stringify(retry) !== JSON.stringify(fields)) throw Error('要求已改變，請核對分享紀錄後重新操作。');
                share.phase = '正在驗證標準賽牌表並發佈…';
                attempted = true;
                const data = await s.command('POST', `${itemPath(id)}/publish`, fields, ack => {
                    required(ack.item_id === id && ack.source_revision === revision && ack.is_public === visibility &&
                        six(ack.share_id) && text(ack.release_id) && ack.share_revision === (fields.base_share_revision || 0) + 1 &&
                        (!target || ack.share_id === fields.share_id));
                });
                invalidate(s);
                if (!current(s, token) || !sameSource(s, tab)) return false;
                share.retry = null;
                share.receipt = data;
                return loadShares();
            });
        } catch (e) {
            if (attempted) invalidate(s);
            if (current(s, token) && !refused(e)) {
                share.error = e.message;
                if (e.validation) share.validation = tab.validation = e.validation;
                if (e.reason === 'revision_conflict') operationFailed(s, tab, e);
                share.retry = attempted && e.retryable ? fields : null;
                if (e.status === 409 || e.status === 404) await loadShares();
            }
            return false;
        } finally {
            tab.locked = false;
            finish(s, token);
        }
    }
    function knownLink(row) {
        return !!row && (row === share.history || share.shares.includes(row) || row === share.result || row === share.revokeRetry);
    }
    async function revokeShare(row) {
        const s = session(), token = share.token, id = share.itemId;
        if (!current(s, token) || share.busy || share.loading || share.historyBusy || share.retry || historical.value ||
            (share.revokeRetry && row !== share.revokeRetry) || !knownLink(row) || row.revoked || !cloud()) return false;
        const code = row.share_id, base = row.share_revision;
        if (!version(base) || !text(code) || !confirm(`永久撤回分享碼「${code}」？\n這個碼及連結會立即失效，不能復用。已複製的牌組不受影響。`)) return false;
        const documentId = id || row.releases?.[0]?.item_id || row.item_id;
        start('正在撤回分享碼…');
        try {
            return await s.enqueue(documentId || `link:${code}`, async () => {
                if (!current(s, token) || !knownLink(row) || row.share_revision !== base || row.share_id !== code || row.revoked) return false;
                await s.command('POST', `${linkPath(code)}/revoke`, { base_revision: base }, ack => {
                    required(ack.share_id === code && ack.revoked === true && ack.share_revision === base + 1);
                });
                invalidate(s);
                if (!current(s, token)) return false;
                share.result = share.receipt = share.revokeRetry = null;
                clearHistory();
                if (id && !await loadShares()) return false;
                if (!await loadHistory(code)) return false;
                if (share.history?.revoked && share.history.share_revision === base + 1) return true;
                clearHistory();
                share.error = '未能核對撤回結果，請重新讀取分享紀錄。';
                return false;
            });
        } catch (e) {
            invalidate(s);
            if (current(s, token) && !refused(e)) {
                share.result = share.receipt = null;
                clearHistory();
                share.revokeRetry = e.retryable ? { share_id: code, share_revision: base, item_id: documentId } : null;
                if (!e.retryable) {
                    if (id) await loadShares();
                    else if (e.status === 409) await loadHistory(code);
                }
                if (current(s, token)) share.error = e.message;
            }
            return false;
        } finally { finish(s, token); }
    }

    const canCopyCode = row => knownLink(row) && !row.revoked && typeof row.is_public === 'boolean' &&
        !historical.value && !share.revokeRetry && !share.retry && !share.busy && !share.loading && !share.historyBusy;
    const existingLink = row => canCopyCode(row) && six(row.share_id)
        ? `${window.location.origin}/card/${encodeURIComponent(row.share_id)}` : '';
    const shareUrl = computed(() => existingLink(share.result));
    const shareLive = computed(() => share.historyOpen ? share.history : share.result);
    async function copyShareLink(row = null, codeOnly = false) {
        row ||= shareLive.value;
        const s = session(), token = share.token;
        const content = () => codeOnly && canCopyCode(row) ? row.share_id : existingLink(row);
        const value = content();
        if (!value || share.copyToken || !current(s, token) || !cloud()) return false;
        clearCopy();
        const ticket = share.copyToken = uid();
        const valid = () => current(s, token) && ticket === share.copyToken && value === content();
        try {
            const write = navigator.clipboard.writeText(value);
            if (typeof write?.then !== 'function') throw Error();
            await write;
            if (!valid()) return false;
            share.copyStatus = codeOnly ? '已複製分享碼。' : '已複製連結。';
            return true;
        } catch {
            if (valid()) {
                share.manual = value;
                share.copyStatus = '未能使用剪貼簿，請選取下方文字手動複製。毋須再次發佈。';
                focusShare('#sharing-manual', true);
            }
            return false;
        } finally { if (valid()) share.copyToken = null; }
    }
    return { share, shareSource, shareSourceIssue, shareCanSave, shareTarget, shareActivity, shareViewport,
        shareLive, sharePreview, shareRelease, shareBlocked, canCopyCode, existingLink, showSaveModal, showShareModal,
        saveIsPublic, saveDeckName, isSaving, savedDeckId, shareUrl, openSaveModal, publishDeck, openForTab,
        saveShareSource, chooseShare, previewShareSource, backToShares, submitSaveDeck, closeSharing, copyShareLink,
        openShareManagement, readShares, readReleases, revokeShare, resetSharing, closeForTab };
}
