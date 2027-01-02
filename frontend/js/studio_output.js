// Only presentation state lives here. IO owns the snapshot, validation, conversions,
// cancellation, downloads and the lifetime of the original PNG object URL.
function useStudioOutput({ ioManager: io, deck, currentDeckName, workspaceAPI }) {
    const { ref, shallowRef, computed, watch, nextTick, reactive } = Vue;
    const editor = workspaceAPI?.deckSession;
    const sync = { flush: 'sync' };
    const layer = ref(null);
    const formats = [
        { key: 'text', icon: 'notes', label: '文字' },
        { key: 'json', icon: 'data_object', label: 'JSON' },
        { key: 'print', icon: 'image', label: '牌表 PNG / 列印' },
        { key: 'live', icon: 'sports_esports', label: 'PTCG Live' }
    ];
    const papers = [{ name: 'A4', count: 9 }, { name: 'A3', count: 18 }];
    const jsonMode = ref(false);
    const kind = computed(() => io.showPrintModal.value ? 'print' : io.showLiveModal.value ? 'live'
        : io.showExportModal.value ? (jsonMode.value ? 'json' : 'text') : '');
    const snapshot = shallowRef(null);
    const paper = ref('');
    const pending = ref('');
    const note = ref('');
    const slow = ref(false);
    const notice = ref('');
    let actionId = 0, noticeTimer;
    const clearAction = () => {
        ++actionId;
        pending.value = note.value = '';
    };
    const dismissNotice = () => {
        clearTimeout(noticeTimer);
        notice.value = '';
    };
    const noticeForPages = text => {
        dismissNotice();
        notice.value = text;
        noticeTimer = setTimeout(dismissNotice, 10000);
    };
    if (workspaceAPI?.getSessionId) watch(workspaceAPI.getSessionId, dismissNotice, sync);
    Vue.onUnmounted(() => { clearAction(); dismissNotice(); });

    // ioOutput is set synchronously, before validateSnapshot awaits the server. Mirror
    // DeckV2 once at that boundary, never from the active tab on a later preview click.
    // switchOutput closes and reopens synchronously with the *same* private document.
    let switching = false;
    function capture(info) {
        const tab = editor?.activeDeckTab?.value;
        const target = editor?.captureTarget?.();
        const blocked = tab?.locked || tab?.hydrating || tab?.readOnly;
        let doc;
        if (!blocked && info.title === (currentDeckName.value || '未命名牌組') &&
                info.total === deck.value.length + info.missing) {
            try {
                doc = DeckCodec.encode(deck.value, { ...tab?.meta, title: info.title });
            } catch { /* Keep the original IO export available, never guess a preview. */ }
        }
        return { tab, target, blocked, doc };
    }
    // Direct callers of the legacy switchOutput do not pass through switchTo.
    // Don't mistake a same-title, same-size deck on another tab for that snapshot.
    const changed = computed(() => !!snapshot.value?.ambiguous ||
        (!!snapshot.value?.target && !editor.matchesTarget(snapshot.value.target)));
    let closing;
    watch(io.ioOutput, (info, previous) => {
        if (info && !info.checking) return; // validation replaces the summary, not the snapshot
        clearAction();
        paper.value = '';
        if (!switching) {
            jsonMode.value = false;
            if (!info) {
                closing = { previous, kind: kind.value, changed: changed.value };
                queueMicrotask(() => { closing = null; });
                snapshot.value = null;
            } else {
                const next = capture(info);
                if (closing?.changed && closing.kind !== kind.value
                    && closing.previous.title === info.title && closing.previous.total === info.total) {
                    next.doc = null;
                    next.ambiguous = true;
                }
                snapshot.value = next;
            }
        }
        if (info && !previous) dismissNotice();
    }, sync);
    watch([io.exportWithId, io.livePartialConfirmed, jsonMode], clearAction, sync);
    watch(() => snapshot.value?.tab?.readOnly, locked => { if (locked) io.closeOutput(); }, sync);
    const blocked = computed(() => !!snapshot.value?.blocked);
    const ready = computed(() => !!io.ioOutput.value && !io.ioOutput.value.checking && !blocked.value);
    const json = computed(() => snapshot.value?.doc ? JSON.stringify(snapshot.value.doc, null, 2) : '');
    const preview = computed(() => {
        if (!io.ioOutput.value || blocked.value) return '';
        if (kind.value === 'live') return io.canCopyLive.value ? io.liveDeckString.value : '';
        if (kind.value === 'json') return json.value;
        return kind.value === 'text' ? io.exportTextContent.value : '';
    });
    const busy = computed(() => io.generating.value || io.isConverting.value || !!io.ioOutput.value?.checking);
    watch(busy, (waiting, _, onCleanup) => {
        slow.value = false;
        if (!waiting) return;
        const timer = setTimeout(() => { slow.value = true; }, 5000);
        onCleanup(() => clearTimeout(timer));
    });
    const validity = computed(() => {
        const info = io.ioOutput.value;
        if (info?.checking) return '正在核對標準賽…';
        if (info?.valid === true) return '通過標準賽核對';
        return info?.valid === false ? '未通過標準賽核對' : '未能核對標準賽';
    });
    const canRetry = computed(() => {
        const tab = editor?.activeDeckTab?.value;
        return !busy.value && !changed.value && !tab?.readOnly && !tab?.locked && !tab?.hydrating;
    });
    function retry() {
        if (!canRetry.value) return;
        const mode = kind.value;
        if (mode === 'live') io.openLiveModal();
        else if (mode === 'print') io.openPrintModal();
        else { io.openExportModal(); jsonMode.value = mode === 'json'; }
        focusResult('[aria-pressed="true"]');
    }
    function switchTo(mode) {
        if (!io.ioOutput.value || blocked.value || io.generating.value || kind.value === mode) return;
        switching = true;
        try {
            io.switchOutput(mode === 'json' ? 'text' : mode);
            jsonMode.value = mode === 'json';
        } finally { switching = false; }
        nextTick(() => {
            const body = layer.value?.querySelector('.out-body');
            if (body) body.scrollTop = 0;
        });
    }
    function focusResult(selector) {
        const parent = layer.value;
        nextTick(() => {
            if (!parent?.isConnected || parent !== layer.value) return;
            const el = parent.querySelector(selector);
            if (!el || (document.activeElement !== document.body && !parent.contains(document.activeElement))) return;
            el.focus({ preventScroll: true });
            el.scrollIntoView({ block: 'nearest' });
        });
    }
    function selectText() {
        const area = layer.value?.querySelector('textarea');
        if (!area || !preview.value) return;
        area.focus({ preventScroll: true });
        area.select();
        area.scrollIntoView({ block: 'nearest' });
    }
    async function copyPreview() {
        if (!ready.value || pending.value || !preview.value) return;
        const id = ++actionId;
        pending.value = '正在複製…';
        note.value = '';
        let ok = false;
        try {
            if (kind.value === 'json') {
                await navigator.clipboard.writeText(json.value);
                ok = true;
            } else ok = await (kind.value === 'live' ? io.copyLiveString() : io.copyExportText());
        } catch { /* clipboard not available, or permission denied */ }
        if (actionId !== id) return;
        pending.value = '';
        note.value = ok ? '已複製到剪貼簿。' : '無法寫入剪貼簿，請選取預覽文字手動複製。';
        if (!ok) selectText();
    }
    function downloadJSON() {
        if (!ready.value || !io.showExportModal.value || io.outputError.value) return;
        clearAction();
        io.downloadDeckJSON();
        if (io.outputError.value) focusResult('.out-error');
        else note.value = '已要求下載 JSON，請在瀏覽器的下載項目確認。';
    }
    function requestPNG(event) {
        if (!io.deckSheet.value?.url || !ready.value) return event.preventDefault();
        clearAction();
        note.value = '已要求下載 PNG，請在下載項目確認。沒有檔案？可開啟原圖另存。';
    }

    // connect-src 'self' disallows fetch(blob:...). Use IO's verified Blob directly
    // when provided. With URL-only IO, defer the cost of a 1:1 PNG copy until asked.
    // Sharing is always a separate user gesture; never change the download or its URL.
    const file = shallowRef(null);
    const shareUnsupported = ref(false);
    function shareFile(blob, name) {
        if (!blob?.size || blob.type !== 'image/png') return null;
        const png = new File([blob], name, { type: blob.type });
        return navigator.canShare({ files: [png] }) ? png : null;
    }
    watch([kind, () => io.deckSheet.value?.url], ([, url]) => {
        file.value = null;
        shareUnsupported.value = false;
        if (!url || !navigator.share || !navigator.canShare) return;
        const { blob, filename } = io.deckSheet.value;
        try {
            if (blob) {
                file.value = shareFile(blob, filename);
                shareUnsupported.value = !file.value;
            } else {
                const probe = new File([], filename, { type: 'image/png' });
                shareUnsupported.value = !navigator.canShare({ files: [probe] });
            }
        } catch { shareUnsupported.value = true; }
    }, sync);
    const needsFile = computed(() => ready.value && !!io.deckSheet.value?.url && !file.value &&
        !shareUnsupported.value && !!navigator.share && !!navigator.canShare);
    async function preparePNG() {
        const { url, filename, width, height } = io.deckSheet.value;
        const id = ++actionId;
        pending.value = '正在準備分享檔…';
        note.value = '';
        const canvas = document.createElement('canvas');
        try {
            const img = layer.value.querySelector('.out-photo img');
            await img.decode();
            if (id !== actionId || io.deckSheet.value?.url !== url) return;
            if (img.src !== url || img.naturalWidth !== width || img.naturalHeight !== height) throw Error();
            canvas.width = width;
            canvas.height = height;
            const ctx = canvas.getContext('2d');
            ctx.drawImage(img, 0, 0);
            const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
            if (id !== actionId || io.deckSheet.value?.url !== url) return;
            if (ctx.isContextLost?.()) throw Error();
            file.value = shareFile(blob, filename);
            if (!file.value) throw Error();
            note.value = '按「分享 PNG」選擇應用程式。';
        } catch {
            if (id !== actionId) return;
            shareUnsupported.value = true;
            note.value = '無法準備分享檔，請下載 PNG 或開啟原圖另存。';
        } finally {
            canvas.width = canvas.height = 0;
            if (id === actionId) pending.value = '';
        }
    }
    const sharePayload = computed(() => {
        if (!ready.value || !navigator.share || shareUnsupported.value) return null;
        if (kind.value === 'print') return file.value ? { files: [file.value] } : null;
        if (!preview.value || kind.value === 'json') return null;
        const data = { text: preview.value };
        try { return !navigator.canShare || navigator.canShare(data) ? data : null; }
        catch { return null; }
    });
    async function share() {
        if (pending.value) return;
        if (needsFile.value) return preparePNG();
        if (!sharePayload.value) return;
        const id = ++actionId;
        note.value = '';
        pending.value = '正在開啟系統分享…';
        try {
            await navigator.share(sharePayload.value);
            if (id === actionId) note.value = '已交由系統處理，請在目標應用程式確認。';
        } catch (e) {
            if (id !== actionId) return;
            if (e?.name === 'AbortError') note.value = '分享已取消，或沒有可用的分享目標。';
            else {
                shareUnsupported.value = true;
                note.value = kind.value === 'print' ? '無法使用系統分享，請下載 PNG 或開啟原圖另存。' : '無法使用系統分享，請改用複製。';
            }
        } finally { if (id === actionId) pending.value = ''; }
    }

    const pageCount = (format, count) => Math.ceil(count / (format === 'A3' ? 18 : 9));
    const progress = computed(() => {
        const sheet = io.deckSheet.value;
        if (sheet?.done != null) return sheet.done === sheet.lines.length ? '正在核對 PNG…'
            : `正在合成牌表 · ${sheet.done} / ${sheet.lines.length} 款`;
        return io.currentGenPage.value ? `正在合成第 ${io.currentGenPage.value} / ${io.totalGenPages.value} 頁…` : '正在載入卡圖…';
    });
    // drawPages closes IO itself on the last page. A click is NOT proof of a
    // completed download: give a file count to check, including partial/cancelled runs.
    watch(io.showPrintModal, visible => {
        if (visible || !io.generating.value || !io.currentGenPage.value) return;
        const n = io.currentGenPage.value;
        noticeForPages(n < io.totalGenPages.value
            ? `已停止後續頁面。前 ${n} 頁可能已開始下載，請檢查下載項目。`
            : `請核對下載項目中的 ${n} 個 PNG 檔案。${n > 1 ? '如有缺頁，請允許網站下載多個檔案。' : ''}`);
    }, sync);
    async function generate(format) {
        if (!ready.value || !io.showPrintModal.value || io.generating.value) return;
        const sheet = io.deckSheet.value;
        if (format === 'sheet' && io.ioOutput.value.missing) return;
        if (format === 'partial' && (!io.printAvailable.value || !io.printMissing.value.length)) return;
        clearAction();
        if (format !== 'partial') paper.value = format === 'sheet' ? '' : format;
        const job = format === 'partial' ? io.confirmPartialImage() : io.generateDeckImage(format);
        focusResult('.out-progress');
        await job;
        if (!sheet || io.deckSheet.value !== sheet || io.generating.value) return;
        focusResult(io.outputError.value ? '.out-error' : sheet.url ? '.out-photo' : '.out-issue');
    }
    return {
        studioOutputLayer: layer,
        studioOutput: reactive({
            formats, papers, kind, validity, changed, blocked, ready, busy, slow, pending, note, notice,
            preview, canRetry, needsFile, canShare: computed(() => needsFile.value || !!sharePayload.value), paper, progress,
            retry, switchTo, selectText, copyPreview, downloadJSON, requestPNG, share,
            pageCount, generate, dismissNotice
        })
    };
}
