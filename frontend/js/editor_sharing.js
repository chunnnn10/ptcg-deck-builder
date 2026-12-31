// A publication is a snapshot of a confirmed Workspace revision, never an
// upload of whatever happens to be visible when the network returns.
function useEditorSharing({ session, active, byId, bound, cloud, notify, openDeck,
    saveAsNewDeck, operationFailed, refreshPublicDecks }) {
    const { reactive, computed, ref } = Vue;
    const { itemPath, linkPath, version, uid, required } = EditorAPI;
    const empty = () => ({ token: null, tabId: null, itemId: null, title: '', seq: null,
        base: null, epoch: null, binding: null, loading: false, busy: false, loaded: false, shares: [], choice: '',
        error: '', result: null, validation: null, copyStatus: '', retry: null,
        history: null, historyError: '', historyCode: '', historyToken: null, historyBusy: false });
    const share = reactive(empty());
    const showSaveModal = ref(false);
    const saveIsPublic = ref(false);
    const isSaving = computed(() => share.busy);
    const saveDeckName = computed(() => share.title);
    const savedDeckId = computed(() => share.result?.share_id || '');
    const shareUrl = computed(() => savedDeckId.value ? `${window.location.origin}/card/${encodeURIComponent(savedDeckId.value)}` : '');
    const showShareModal = computed(() => showSaveModal.value && !!share.result);
    const source = () => byId(share.tabId);
    const shareSource = computed(source);
    const shareBlocked = computed(() => {
        const tab = source();
        return !tab || tab.workspaceItemId !== share.itemId || tab.readOnly || tab.locked || tab.paused || tab.invalidParent ||
            tab.bindingEpoch !== share.binding ||
            !!tab.syncError || tab.editSeq !== share.seq || tab.historyToken !== share.epoch || tab.title !== share.title;
    });
    const current = (s, token) => s.alive && share.token === token && showSaveModal.value;
    function resetSharing() {
        showSaveModal.value = false;
        saveIsPublic.value = false;
        Object.assign(share, empty());
    }
    function closeSharing() {
        if (!share.busy) resetSharing();
    }
    function closeForTab(tab) {
        if (tab.id === share.tabId) closeSharing();
    }
    function invalidate(s) {
        if (!s.alive) return;
        Promise.resolve().then(() => s.alive && refreshPublicDecks?.()).catch(() => {
            if (s.alive) notify('分享狀態已更改，但公開列表未能重新載入。');
        });
    }
    async function readShares(clearError = false) {
        const s = session(), token = share.token, id = share.itemId;
        if (!id || !current(s, token)) return false;
        if (clearError) share.error = '';
        const request = share.readToken = uid();
        share.loading = true;
        share.loaded = false;
        share.choice = '';
        share.shares = [];
        try {
            const data = await s.request(`${itemPath(id)}/shares`);
            if (!current(s, token) || share.readToken !== request) return false;
            required(Array.isArray(data.shares) && data.shares.every(link => link.share_id && version(link.share_revision) &&
                typeof link.revoked === 'boolean' && typeof link.is_public === 'boolean'));
            share.shares = data.shares;
            share.loaded = true;
            if (!data.shares.length) share.choice = 'create';
            // An idempotent ACK describes the original command, not the
            // current visibility of a link that may since have been revoked.
            if (share.result) {
                const live = data.shares.find(row => row.share_id === savedDeckId.value);
                if (!live || live.revoked || live.share_revision !== share.result.share_revision) {
                    share.result = null;
                    share.error = '已記錄這次操作，但連結狀態其後有變。請核對下方紀錄。';
                }
            }
            return true;
        } catch (e) {
            if (current(s, token) && share.readToken === request) share.error = `未能核對最新分享：${e.message}`;
            return false;
        } finally {
            if (current(s, token) && share.readToken === request) share.loading = false;
        }
    }
    function openForTab(tab) {
        if (share.busy || !cloud() || !session().owns(tab) || tab.locked) return false;
        resetSharing();
        if (!tab.workspaceItemId) return saveAsNewDeck(null, tab, true);
        Object.assign(share, { token: uid(), tabId: tab.id, itemId: tab.workspaceItemId,
            title: tab.title, seq: tab.editSeq, epoch: tab.historyToken, binding: tab.bindingEpoch, base: tab.baseRevision, validation: tab.validation });
        showSaveModal.value = true;
        return readShares();
    }
    const openSaveModal = () => openForTab(active.value);
    async function publishDeck(item) {
        if (item?.type !== 'deck' || !cloud()) return false;
        const s = session();
        const tab = bound(item.id) || await openDeck(item);
        return !!tab && s.owns(tab, item.id) && openForTab(tab);
    }
    function openShareManagement() {
        if (!cloud() || share.busy) return;
        resetSharing();
        share.token = uid();
        showSaveModal.value = true;
    }
    async function readReleases(code) {
        const s = session(), token = share.token;
        const target = String(code || '').trim();
        if (!current(s, token)) return false;
        if (!target || target.includes('/')) { share.historyError = '請輸入分享碼，而非網址。'; return false; }
        share.historyError = '';
        const ticket = share.historyToken = uid();
        share.historyBusy = true;
        share.history = null;
        share.historyCode = target;
        try {
            const data = await s.request(`${linkPath(target)}/releases`);
            if (!current(s, token) || share.historyToken !== ticket) return false;
            required(data.share_id && version(data.share_revision) && typeof data.revoked === 'boolean' &&
                Array.isArray(data.releases) && (data.share_id === target ||
                    (/^[A-Za-z0-9]{6}$/.test(target) && data.share_id.toUpperCase() === target.toUpperCase())));
            share.history = data;
            return true;
        } catch (e) {
            if (current(s, token) && share.historyToken === ticket) share.historyError = e.message;
            return false;
        } finally {
            if (current(s, token) && share.historyToken === ticket) share.historyBusy = false;
        }
    }
    async function submitSaveDeck() {
        const s = session(), token = share.token, tab = source(), id = share.itemId;
        if (!current(s, token) || share.busy || share.loading || share.result || !share.loaded || !cloud()) return false;
        if (!s.owns(tab, id) || shareBlocked.value || s.deleting.has(id)) {
            share.error = '來源已變更、唯讀或未同步。請先處理草稿，然後重新確認發佈。';
            return false;
        }
        if (typeof saveIsPublic.value !== 'boolean') { share.error = '請重新選擇可見度。'; return false; }
        const visibility = saveIsPublic.value, choice = share.choice, seq = share.seq;
        const target = share.shares.find(row => !row.revoked && choice === `update:${row.share_id}`);
        const fields = { mode: target ? 'update' : choice, is_public: visibility };
        if (target) {
            fields.share_id = target.share_id;
            fields.base_share_revision = target.share_revision;
        } else if (choice !== (share.shares.length ? 'new' : 'create')) {
            share.error = '請明確選擇更新哪條連結，或另發連結。';
            return false;
        }
        const retry = share.retry;
        share.busy = tab.locked = true;
        share.error = '';
        let attempted = false;
        try {
            return await s.enqueue(id, async () => {
                if (!await s.drain(tab) || !s.owns(tab, id) || tab.editSeq !== seq || tab.ackedSeq !== seq ||
                    tab.historyToken !== share.epoch || tab.bindingEpoch !== share.binding || tab.title !== share.title || !current(s, token)) {
                    if (current(s, token)) share.error = tab.syncError?.message || '來源未能確認，沒有發佈。';
                    return false;
                }
                const revision = tab.baseRevision;
                share.base = revision;
                share.validation = tab.validation;
                fields.base_revision = revision;
                if (retry && JSON.stringify(retry) !== JSON.stringify(fields)) throw Error('要求已改變，請核對分享紀錄後重新操作。');
                attempted = true;
                const data = await s.command('POST', `${itemPath(id)}/publish`, fields, ack => {
                    required(ack.item_id === id && ack.source_revision === revision && ack.is_public === visibility &&
                        /^[A-Za-z0-9]{6}$/.test(ack.share_id) && ack.release_id &&
                        ack.share_revision === (fields.base_share_revision || 0) + 1 && (!target || ack.share_id === fields.share_id));
                });
                invalidate(s);
                if (!current(s, token) || !s.owns(tab, id)) return true;
                share.result = data;
                share.retry = null;
                share.history = null;
                share.historyToken = null;
                share.historyBusy = false;
                await readShares();
                return true;
            });
        } catch (e) {
            if (current(s, token)) {
                share.error = e.message;
                if (e.validation) share.validation = tab.validation = e.validation;
                if (e.reason === 'revision_conflict') operationFailed(s, tab, e);
                share.retry = attempted && e.retryable ? fields : null;
                if (e.status === 409 || e.status === 404) { invalidate(s); await readShares(); }
            }
            return false;
        } finally {
            tab.locked = false;
            if (s.alive && share.token === token) share.busy = false;
        }
    }
    async function revokeShare(row) {
        const s = session(), token = share.token, id = share.itemId;
        if (!current(s, token) || share.busy || share.loading || share.retry || row?.revoked || !row?.share_id || !cloud()) return false;
        const code = row.share_id, base = row.share_revision;
        if (!version(base) || !confirm(`撤回「${code}」第 ${base} 版？此連結會永久失效，不能復用。`)) return false;
        const documentId = id || row.releases?.[0]?.item_id;
        share.busy = true;
        share.error = '';
        try {
            return await s.enqueue(documentId || `link:${code}`, async () => {
                await s.command('POST', `${linkPath(code)}/revoke`, { base_revision: base }, ack => {
                    required(ack.share_id === code && ack.revoked === true && ack.share_revision === base + 1);
                });
                invalidate(s);
                if (!current(s, token)) return true;
                share.result = null;
                share.retry = null;
                share.copyStatus = '';
                saveIsPublic.value = false;
                if (id) await readShares();
                await readReleases(code);
                return true;
            });
        } catch (e) {
            if (current(s, token)) {
                share.error = e.message;
                if (e.status === 409 || e.status === 404) {
                    invalidate(s);
                    if (id) await readShares();
                    await readReleases(code);
                }
            }
            return false;
        } finally { if (s.alive && share.token === token) share.busy = false; }
    }
    const existingLink = row => !row.revoked && /^[a-zA-Z0-9]{6}$/.test(row.share_id)
        ? `${window.location.origin}/card/${encodeURIComponent(row.share_id)}` : '';
    async function copyShareLink(row = null) {
        const s = session(), token = share.token, url = row?.share_id ? existingLink(row) : shareUrl.value;
        if (!url || !current(s, token)) return false;
        try {
            await navigator.clipboard.writeText(url);
            if (current(s, token)) share.copyStatus = '已複製連結。';
            return true;
        } catch {
            if (current(s, token)) share.copyStatus = '未能使用剪貼簿，請選取連結手動複製。毋須再次發佈。';
            return false;
        }
    }
    return { share, shareSource, shareBlocked, existingLink, showSaveModal, showShareModal, saveIsPublic, saveDeckName, isSaving, savedDeckId, shareUrl,
        openSaveModal, publishDeck, openForTab, submitSaveDeck, closeSharing, copyShareLink, openShareManagement,
        readShares, readReleases, revokeShare, resetSharing, closeForTab };
}
