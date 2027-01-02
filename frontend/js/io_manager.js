// /Pokemon/public/js/io_manager.js

function useIOManager(deck, addToDeck, currentDeckName, workspaceAPI = null) {
    const { ref, computed } = Vue;

    const codec = globalThis.DeckCodec;
    const editor = workspaceAPI?.deckSession;
    const sessionId = () => workspaceAPI?.getSessionId?.();
    const activeTab = () => editor?.activeDeckTab?.value;
    const copy = value => JSON.parse(JSON.stringify(value));
    const onChange = (source, fn) => Vue.watch(source, fn, { flush: "sync" });
    const errorText = error => error?.message || "連線失敗，請再試。";
    const asArray = rows => {
        if (!Array.isArray(rows)) throw new Error("回應的清單格式不正確。請重新載入。");
        return rows;
    };
    const request = async (url, signal, body, readOptions) => {
        const response = await fetch(url, body === undefined ? { signal, cache: "no-store", ...readOptions } : {
            signal, method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
        });
        const status = response.status;
        if (status === 401) throw new Error("請先登入再試。");
        if (status === 403) throw new Error("沒有讀取權限。請核對帳戶及分享設定。");
        if (status === 404) throw Object.assign(new Error("找不到牌組或沒有讀取權限，連結亦可能已撤回。"), { status });
        if (status === 429) throw new Error("請求太頻密，請稍後再試。");
        let data;
        try {
            data = response.json ? await response.json() : JSON.parse(await response.text());
        } catch {
            throw new Error(`無法讀取伺服器回應（HTTP ${status}）。請檢查連線或重新登入。`);
        }
        if (response.ok === false || status >= 400 || data?.error || (data?.success !== undefined && data.success !== true) ||
            !(Array.isArray(data) || data?.success === true || data?.tournaments || data?.tournament || data?.deck || data?.resolution_stats || data?.users)) {
            throw new Error(data?.error || `讀取失敗（HTTP ${status}）。`);
        }
        return data;
    };

    // 每個資源只接受最後一次讀取。即使中途無法 abort（如卡面補全），舊回應也不能寫回。
    const requests = new Map();
    const cancelRequest = key => {
        const old = requests.get(key);
        if (!old) return;
        requests.delete(key);
        old.controller?.abort();
        if (old.busy) old.busy.value = false;
    };
    const beginRequest = (key, busy) => {
        cancelRequest(key);
        const session = sessionId();
        const controller = typeof AbortController === "function" ? new AbortController() : null;
        const task = {
            busy, controller, signal: controller?.signal,
            current: () => requests.get(key) === task && session === sessionId(),
            finish: () => {
                if (requests.get(key) !== task) return;
                requests.delete(key);
                if (busy) busy.value = false;
            }
        };
        requests.set(key, task);
        if (busy) busy.value = true;
        return task;
    };
    const publicError = ref("");
    const jpError = ref("");
    const limitlessError = ref("");
    const fieldError = ref("");
    const showDeckLibrary = ref(false);
    const publicDecks = ref([]);
    const publicDecksLoading = ref(false);
    const publicDeckSearchQuery = ref("");

    const showJpDeckLibrary = ref(false);
    const jpDecks = ref([]);
    const jpDecksLoading = ref(false);
    const jpDeckSearchQuery = ref("");
    const jpDeckSortMode = ref("match_count");
    const jpDeckSource = ref("");
    const jpDeckLatestDates = ref(null);
    const jpServerRegions = ref(false);
    const jpDeckPage = ref(1);
    const jpDeckTotalPages = ref(1);
    const jpSuggestion = ref(null);
    const showJpPreviewModal = ref(false);
    const currentJpPreviewImage = ref("");

    const showLimitlessDeckLibrary = ref(false);
    const limitlessTournaments = ref([]);
    const limitlessTournamentsLoading = ref(false);
    const selectedLimitlessTournament = ref(null);
    const limitlessDecks = ref([]);
    const limitlessDecksLoading = ref(false);
    const limitlessDeckSearchQuery = ref("");
    const limitlessDeckSortMode = ref("date");
    const limitlessDeckRegion = ref("");
    const limitlessDeckFormat = ref("");
    const limitlessDeckPage = ref(1);
    const limitlessDeckTotalPages = ref(1);
    const limitlessTournamentPage = ref(1);
    const limitlessTournamentTotalPages = ref(1);
    const selectedLimitlessDeck = ref(null);
    const selectedLimitlessEntry = ref(null);
    const limitlessDetailLoading = ref(false);
    const limitlessCardsLoading = ref(false);
    const limitlessLang = ref("tw");
    const limitlessMode = ref("normal");
    const limitlessImporting = ref(false);
    // 手機版 LimitLess 分步瀏覽：'tournaments' | 'decks' | 'detail'（桌面三欄並排不受影響）
    const limitlessMobileTab = ref("tournaments");
    const limitlessField = ref(null);
    const limitlessFieldLoading = ref(false);
    const limitlessFieldDays = ref(30);
    const limitlessBriefs = ref([]);
    const selectedLimitlessCombo = ref(null);
    const limitlessComboLoading = ref(false);
    const limitlessComboError = ref("");
    const showBriefEditor = ref(false);
    const editingBrief = ref(null);
    const briefSaving = ref(false);
    const briefRevising = ref(false);
    const briefChatInput = ref("");
    const briefChatLog = ref([]);
    const briefDraft = ref({
        label_zh: "",
        tempo_note: "",
        note: "",
        combo_lines_text: "",
        quirks_text: "",
        gameplan: "",
        advantages_text: "",
        weaknesses_text: "",
        kill_lines_text: "",
        roles_text: "",
    });

    const printingId = card => codec ? codec.printingId(card) : String(card.card_id || "");
    // 即時中文對照不可使用舊檔的檔名推斷，亦不能把賽事資料的行號當作卡號。
    const validTwPrint = row => {
        if (!row || row.missing || (row.language && row.language !== 'tw')) return false;
        const id = printingId(row), raw = id.replace(/^(tw|prov):/, '');
        const ids = [row.printingId, row.printing_id, row.card_id].filter(v => v != null);
        return !!raw && !/^(jp|en:)/.test(id) && ids.length > 0 && ids.every(v =>
            (typeof v === 'string' || Number.isSafeInteger(v)) && [id, raw].includes(String(v)));
    };
    const cardName = card => card.name || card.card_name || printingId(card);
    const quantity = value => {
        const n = typeof value === "string" && /^\d+$/.test(value) ? Number(value) : value;
        if (!Number.isSafeInteger(n) || n < 1 || n > 10000) throw new Error("張數必須是 1 至 10,000 的整數。");
        return n;
    };
    const sumQty = rows => rows.reduce((n, row) => n + quantity(row.qty), 0);
    const rowQty = (row, message) => {
        const counts = ["qty", "count", "quantity"].filter(key => key in row).map(key => quantity(row[key]));
        if (new Set(counts).size !== 1) throw new Error(message);
        return counts[0];
    };
    const missingLine = row => {
        if (!row || typeof row !== "object" || Array.isArray(row)) throw new Error("未解行格式不正確。");
        const qty = rowQty(row, "未解行缺少張數或張數互相矛盾。");
        const name = row.name_tw || row.jp_name || row.name_jp || row.card_name || row.name || row.variant_id || row.card_id;
        if (!(typeof name === "string" && name.trim()) && !Number.isSafeInteger(name)) throw new Error("未解行缺少卡名或來源編號。");
        const code = row.jp_code || [row.set_name, row.set_no].filter(Boolean).join(" ") || row.variant_id;
        const reason = row.reason || row.match_error;
        return {
            name: String(name), qty,
            ...(code && { code: String(code) }), ...(reason && { reason: String(reason) })
        };
    };
    const displayLines = cards => {
        const lines = [];
        for (const card of cards) {
            const id = printingId(card);
            if (!id) throw new Error("部分卡片沒有印刷 ID，請先核對牌組。");
            const last = lines[lines.length - 1];
            if (last && last.printingId === id) last.qty++;
            else lines.push({ name: cardName(card), printingId: id, qty: 1 });
        }
        return lines;
    };
    const describe = row => {
        if (typeof row === "string") return row;
        const code = row.reason || row.code;
        const label = {
            stale_count_on_instance: `舊檔第 ${row.index + 1} 行是逐張記錄，已略去舊數量 ${row.stale_count}，按 1 張計算。`,
            deck_size: `牌組有 ${row.total} 張，標準賽需要 ${row.expected} 張。`,
            no_basic_pokemon: "沒有基礎寶可夢", max_copies: "超出同名上限", rotation: "超出輪替範圍",
            ace_spec_limit: "超出 ACE SPEC 上限", radiant_limit: "超出光輝寶可夢上限",
            unresolved_card: "未配對", unknown_printing: "卡庫未有此印刷", missing_regulation_mark: "缺少規則標記",
            no_official_legality_evidence: "未有官方賽制證明"
        }[code];
        return [row.message || label || code, row.name || row.names?.join("、"), row.printingId,
            row.qty ? `×${row.qty}` : "", row.count != null ? `（${row.count}${row.limit ? ` / ${row.limit}` : ""}）` : ""
        ].filter(Boolean).join(" ");
    };
    const validationMessages = report => {
        if (!report) return [];
        return [
            ...(report.violations || []).map(row => `規則：${describe(row)}`),
            ...(report.unverified_cards || []).map(row => `待核：${describe(row)}`),
            ...(report.warnings || []).map(row => `提示：${describe(row)}`)
        ];
    };
    const validateSnapshot = async (doc, warnings) => {
        let report;
        try {
            report = await codec.validate(doc);
        } catch (e) {
            if (e.message === "invalid_content") throw new Error("伺服器拒絕這份牌表的結構，請檢查原始資料。");
            warnings.push(`未能驗證標準賽規則：${errorText(e)}`);
            return null;
        }
        if (report.structure_ok === false) throw new Error("牌表結構不正確。" + validationMessages(report).join("；"));
        if (report.total_cards != null && report.total_cards !== sumQty(doc.lines) + sumQty(doc.unresolved)) {
            throw new Error("規則核對的張數與原表不符，請檢查來源。");
        }
        if (report.lines != null) {
            const remaining = new Map([["", sumQty(doc.unresolved)]]);
            for (const {printingId, qty} of doc.lines) remaining.set(printingId, (remaining.get(printingId) || 0) + qty);
            for (const row of asArray(report.lines)) {
                if (!remaining.has(row?.printingId) || !Number.isSafeInteger(row.qty) || row.qty <= 0) {
                    throw new Error("規則核對的印刷或張數與原表不符。");
                }
                remaining.set(row.printingId, remaining.get(row.printingId) - row.qty);
            }
            if ([...remaining.values()].some(n => n !== 0)) throw new Error("規則核對的印刷或張數與原表不符。");
        }
        warnings.push(...validationMessages(report));
        return report;
    };

    // 匯入只有一個暫存工作。網絡回應和選圖都不能直接觸碰編輯器。
    const showImportModal = ref(false);
    const importText = ref("");
    const importFormat = ref("text");
    const importIntoNewTab = ref(true);
    const isImporting = ref(false);
    const importStatus = ref("");
    const importError = ref("");
    const importFromForm = ref(true);
    const conflictQueue = ref([]);
    const importMissingNotice = ref(null); // 所有來源共用的確認畫面（包括沒有缺卡的情況）
    const notFoundList = computed(() => importMissingNotice.value?.missing || []);
    const jpImportMissing = computed(() => importMissingNotice.value?.source === "japanese" ? notFoundList.value : []);
    const limitlessImportMissing = computed(() => importMissingNotice.value?.source === "limitless" ? notFoundList.value : []);
    const importTargetName = computed(() => activeTab()?.title || currentDeckName.value || "未命名牌組");
    const importReplace = ref(false);
    const importMode = computed(() => importIntoNewTab.value ? "new" : importReplace.value ? "replace" : "append");
    const importTabCount = computed(() => (activeTab()?.deck?.length || 0) + sumQty(activeTab()?.meta?.unresolved || []));
    const importTabIssue = computed(() => {
        const tab = activeTab();
        if (!tab || !editor.appendInstances) return "目前沒有可編輯的分頁";
        if (tab.readOnly) return "目前分頁只可讀取";
        if (tab.locked) return "目前分頁已鎖定";
        if (tab.hydrating) return "目前分頁仍在載入卡面";
        if (tab.sessionId != null && workspaceAPI?.getSessionId && tab.sessionId !== sessionId()) return "分頁不屬於目前帳戶";
        if ([401, 403, 404, 409].includes(tab.syncError?.status)) return "請先處理目前分頁的同步問題";
        return "";
    });
    const importView = ref(null);
    const importFile = ref(null);
    const importFileLabel = computed(() => {
        const file = importFile.value;
        if (!file) return "";
        return file.name + (file.text != null && importText.value !== file.text ? "（已修改）" : "");
    });
    const importViewport = ref({});
    const drafts = new Map();
    let importJob = null;
    const setImportMode = mode => {
        importReplace.value = mode === "replace";
        importIntoNewTab.value = mode === "new";
    };
    const changeImportFormat = format => {
        resetImport();
        drafts.set(importFormat.value, { text: importText.value, file: importFile.value });
        importFormat.value = format;
        importText.value = drafts.get(format)?.text || "";
        importFile.value = drafts.get(format)?.file || null;
        importError.value = "";
        if (format === "share") setImportMode("new");
    };
    // app.js handles entering/leaving the layer. Within it, move focus off the
    // discarded control and reset the scroll position for each new question.
    const focusImport = () => Vue.nextTick?.(() => {
        const title = globalThis.document?.getElementById?.("io-import-title");
        if (!title || !showImportModal.value) return;
        const body = title.closest("[data-layer]").querySelector(".transfer-body");
        body.scrollTop = 0;
        (body.querySelector('[role="alert"]') || title).focus({ preventScroll: true });
    });
    const viewport = globalThis.window?.visualViewport;
    const fitImport = () => {
        importViewport.value = viewport?.scale === 1 ? { top: `${viewport.offsetTop}px`, height: `${viewport.height}px` } : {};
    };
    const stopWaiting = job => {
        if (job?.slowTimer) clearTimeout(job.slowTimer);
        if (job?.timeout) clearTimeout(job.timeout);
        isImporting.value = limitlessImporting.value = false;
    };
    const resetImport = () => {
        stopWaiting(importJob);
        importJob = null;
        cancelRequest("import");
        importStatus.value = importError.value = "";
        conflictQueue.value = [];
        importMissingNotice.value = importView.value = null;
    };
    const clearForm = () => {
        drafts.clear();
        importText.value = "";
        importFile.value = null;
        setImportMode("new");
    };
    const cancelImport = () => {
        resetImport();
        clearForm();
        showImportModal.value = false;
    };
    const editImport = () => {
        resetImport();
        focusImport();
    };
    const openImportModal = (format = "text") => {
        resetImport();
        clearForm();
        importFormat.value = ["json", "share", "japanese"].includes(format) ? format : "text";
        importFromForm.value = true;
        showImportModal.value = true;
    };
    const invalidateImport = message => {
        resetImport();
        setImportMode("new");
        importError.value = message;
        focusImport();
    };
    const targetChanged = job => {
        const tab = activeTab();
        return job.tabId !== tab?.id || (editor?.activeDeckTabId && editor.activeDeckTabId.value !== job.tabId)
            || job.historyToken !== tab?.historyToken || job.tabSession !== tab?.sessionId
            || (job.mode !== "new" && (importTabIssue.value || job.editSeq !== tab.editSeq
                || job.revision !== tab.baseRevision || job.itemId !== tab.workspaceItemId
                || (job.target && !editor.matchesTarget(job.target))));
    };
    const stillImporting = job => {
        if (!job || job !== importJob || !showImportModal.value) return false;
        if (!job.task.current()) { cancelImport(); return false; }
        if (targetChanged(job) || (job.options.sourceCurrent && !job.options.sourceCurrent())) {
            invalidateImport("來源或目標分頁已變更或被鎖定，請重新選擇。尚未加入任何卡片。");
            return false;
        }
        return true;
    };
    onChange(showImportModal, (visible, previous, cleanup) => {
        if (!visible) { resetImport(); clearForm(); return; }
        fitImport();
        for (const event of ["resize", "scroll"]) viewport?.addEventListener(event, fitImport);
        cleanup?.(() => {
            for (const event of ["resize", "scroll"]) viewport?.removeEventListener(event, fitImport);
        });
    });
    Vue.onUnmounted?.(cancelImport);
    if (editor) onChange(() => {
        const tab = activeTab();
        return [editor.activeDeckTabId?.value, tab?.id, tab?.editSeq, tab?.baseRevision, tab?.sessionId,
            tab?.workspaceItemId, tab?.historyToken, tab?.readOnly, tab?.locked, tab?.hydrating, tab?.syncError?.status];
    }, () => {
        if (importJob) stillImporting(importJob);
        else if (!importView.value && showImportModal.value && importMode.value !== "new") invalidateImport("目標分頁已變更，請重新選擇匯入位置。");
    });

    const targetLabel = job => job.mode === "new" ? "新分頁" : `${job.mode === "replace" ? "替換" : "加入"}「${job.targetName}」`;
    const targetIssue = (job, payload) => {
        if (job.mode === "new") return "";
        const tab = activeTab(), extra = payload.meta.unresolved || [];
        const replacing = job.mode === "replace";
        const cards = replacing ? payload.cards : tab.deck.concat(payload.cards);
        const unresolved = replacing ? extra : [...(tab.meta.unresolved || []), ...extra];
        if (replacing && !extra.length && !tab.meta.unresolved?.length && cards.length === tab.deck.length &&
            cards.every((card, i) => printingId(card) === printingId(tab.deck[i]))) return "印刷及次序與目前牌組相同。";
        const issue = editor.checkDeckLimits?.(cards, { ...tab.meta, unresolved });
        return issue ? `${issue}請改用新分頁匯入。` : "";
    };
    const useNewImportTab = () => {
        const job = importJob, notice = importMissingNotice.value;
        if (!stillImporting(job) || !notice) return;
        job.mode = "new";
        setImportMode("new");
        notice.target = importView.value.target = targetLabel(job);
        notice.blocked = false;
        importError.value = "";
        focusImport();
    };
    const beginWaiting = job => {
        isImporting.value = true;
        limitlessImporting.value = job.source === "limitless";
        importView.value.slow = false;
        job.slowTimer = setTimeout(() => {
            if (stillImporting(job)) importView.value.slow = true;
        }, 4000);
        job.timeout = setTimeout(() => {
            if (stillImporting(job)) failImport(job, new Error("等候逾時，未有匯入任何卡片。請檢查連線再試。"));
        }, 60000);
    };
    // The codec cannot abort a face lookup. Bound each call to one server batch
    // so cancelling also prevents subsequent requests under another account.
    const hydrateImport = async (job, cards) => {
        const hydrated = [];
        let i = 0;
        while (i < cards.length) {
            const start = i, ids = new Set();
            while (i < cards.length && (ids.size < 256 || ids.has(printingId(cards[i])))) ids.add(printingId(cards[i++]));
            const batch = await codec.hydrate(cards.slice(start, i));
            if (!stillImporting(job)) return;
            hydrated.push(...batch);
        }
        return hydrated;
    };
    const prepareReview = async (job, decoded) => {
        const { source, title, meta } = decoded;
        const warnings = (decoded.warnings || []).map(describe);
        let cards = decoded.cards;
        const missing = meta.unresolved || [];
        const missingCount = sumQty(missing);
        const total = cards.length + missingCount;
        if (!total) throw new Error("來源沒有可匯入的卡片，未有建立分頁。");
        quantity(total);
        if (decoded.total != null && decoded.total !== total) throw new Error("來源張數不符，請重新載入。未有匯入任何卡片。");
        if (typeof title !== "string" || !title.trim()) throw new Error("來源牌組名稱無效，請檢查原文。");
        job.decoded = decoded;
        importView.value.origin = decoded.origin || job.options.origin;
        let report, retryCheck = false;
        if (codec) {
            importStatus.value = "正在核對印刷 ID 及標準賽規則…";
            const doc = codec.encode(cards, { ...meta, title });
            if (cards.length) {
                let hydrated;
                try { hydrated = await hydrateImport(job, cards); }
                catch (e) {
                    retryCheck = true;
                    cards = cards.map(card => ({ ...card, catalogMissing: true }));
                    warnings.push(`未能補齊卡面，保留原印刷 ID 待核：${errorText(e)}`);
                }
                if (!stillImporting(job)) return;
                if (hydrated) {
                    if (hydrated.length !== cards.length || cards.some((card, i) => printingId(card) !== printingId(hydrated[i]))) {
                        throw new Error("補齊卡面後印刷 ID 或張數不符，已停止匯入。");
                    }
                    const renamed = new Set();
                    cards.forEach((card, i) => {
                        const id = printingId(card), name = cardName(card);
                        if (name !== id && name !== cardName(hydrated[i])) renamed.add(`${name} → ${cardName(hydrated[i])}（${id}）`);
                    });
                    if (renamed.size) warnings.push(`卡名不同，已按印刷 ID 配對：${[...renamed].join("、")}`);
                    cards = hydrated;
                    const unknown = cards.filter(card => card.catalogMissing);
                    retryCheck = !!unknown.length;
                    if (unknown.length) warnings.push(`卡庫未能確認 ${unknown.length} 張，保留原印刷 ID 待核：${[...new Set(unknown.map(printingId))].join("、")}`);
                }
            }
            report = await validateSnapshot(doc, warnings);
            if (!stillImporting(job)) return;
            retryCheck ||= typeof report?.ok !== "boolean";
        }
        const lines = displayLines(cards);
        let offset = 0;
        for (const line of lines) {
            const card = cards[offset];
            line.image = importArt(card);
            line.unverified = !!card.catalogMissing;
            offset += line.qty;
        }
        job.report = retryCheck ? null : report;
        job.payload = { source, title, cards, meta };
        importError.value = retryCheck && job.mode !== "new" ? "未能完成核對，請重新核對或改用新分頁。" : targetIssue(job, job.payload);
        importMissingNotice.value = {
            title, source, lines, importedCount: cards.length, missing, missingCount, total,
            target: targetLabel(job), previous: importTabCount.value, blocked: !!importError.value,
            needsClear: !!(importTabCount.value && (missingCount || activeTab()?.meta?.unresolved?.length)),
            origin: importView.value.origin, pendingConfirm: true, warnings, valid: !retryCheck && !missingCount && report?.ok === true, retryCheck,
            visibleLines: 60, visibleMissing: 20, visibleWarnings: 10
        };
        stopWaiting(job);
        focusImport();
    };
    const failImport = (job, error) => {
        if (!stillImporting(job)) return;
        stopWaiting(job);
        // Retire this identity, even when file.text(), the codec or fetch ignores abort.
        importJob = { ...job, task: beginRequest("import"), payload: null };
        importMissingNotice.value = null;
        importError.value = error?.name === "TypeError" ? "未能讀取牌表。請檢查連線及資料格式，再試一次。" : errorText(error);
        importView.value.failed = true;
        focusImport();
    };
    const retryImport = () => {
        const job = importJob;
        if (!stillImporting(job) || isImporting.value) return;
        if (job.options.form && !importMissingNotice.value) return startImport(job.pendingFile);
        if (importMissingNotice.value?.retryCheck) {
            importMissingNotice.value = null;
            job.payload = null;
            importError.value = "";
            beginWaiting(job);
            focusImport();
            return prepareReview(job, job.decoded).catch(error => failImport(job, error));
        }
        return stageImport(job.source, job.load, job.options);
    };
    const stageImport = async (source, load, options = {}) => {
        const tab = activeTab();
        resetImport();
        importFromForm.value = !!options.form;
        if (!options.form) clearForm();
        if (source === "public") setImportMode("new");
        showImportModal.value = true;
        const job = importJob = {
            task: beginRequest("import", isImporting), source, options, load, mode: importMode.value,
            tabId: tab?.id, tabSession: tab?.sessionId, revision: tab?.baseRevision, editSeq: tab?.editSeq,
            itemId: tab?.workspaceItemId, targetName: importTargetName.value, historyToken: tab?.historyToken,
            target: editor?.captureTarget?.(), answered: []
        };
        importView.value = { origin: options.origin, target: targetLabel(job), answered: 0 };
        importStatus.value = "正在讀取牌表…";
        if (!stillImporting(job)) return;
        beginWaiting(job);
        focusImport();
        try {
            if (!codec && (editor || !["japanese", "limitless"].includes(source))) throw new Error("未能載入牌組編碼器，請重新整理頁面。");
            const decoded = await load(job);
            if (stillImporting(job) && decoded) await prepareReview(job, decoded);
        } catch (e) { failImport(job, e); }
    };
    const replaceImport = (job, payload) => {
        const tab = activeTab();
        if (!tab.meta.unresolved?.length && !payload.meta.unresolved?.length && editor.applyDeckDiff) {
            return editor.applyDeckDiff(job.target, payload.cards, "替換匯入牌組");
        }
        // applyDeckDiff cannot replace unresolved rows. Both commands operate on
        // the editor's draft; declining clearDeck or a failed append commits neither.
        return editor.withTimelineBatch("替換匯入牌組", () => {
            if (importTabCount.value && !editor.clearDeck()) return false;
            return editor.appendInstances(job.tabId, payload.cards, payload.meta);
        });
    };
    const confirmImport = () => {
        const job = importJob;
        if (!stillImporting(job) || !job.payload || isImporting.value || importMissingNotice.value?.blocked) return false;
        // 在同步命令前取走工作，防止雙擊及切頁／editSeq 的同步 watcher 再次消費。
        importJob = null;
        const payload = job.payload;
        try {
            const result = job.mode === "new" ? workspaceAPI?.openImportedDeckTab?.(payload)
                : job.mode === "replace" ? replaceImport(job, payload) : editor?.appendInstances(job.tabId, payload.cards, payload.meta);
            if (!result) throw new Error(job.mode === "new" ? "無法建立新分頁。" : job.mode === "replace"
                ? "未有替換，原牌組不變。可再確認或改用新分頁。" : "未能整批加入。請檢查張數限制或返回改用新分頁。");
        } catch (e) {
            importJob = job;
            if (stillImporting(job)) {
                importError.value = errorText(e);
                focusImport();
            }
            return false;
        }
        // The import is committed. Reuse the preview verdict only for the
        // matching printings; never retry an edit because a hint is unavailable.
        if (job.report) editor?.acceptFormatReport?.(payload.cards, job.report);
        cancelImport();
        if (job.source === "limitless") showLimitlessDeckLibrary.value = false;
        if (job.source === "public") showDeckLibrary.value = false;
        if (job.source === "japanese") showJpDeckLibrary.value = false;
        return true;
    };

    // 精確文字：名稱 [語言|URI 編碼的完整 printingId] 數量張。印刷 ID 從不經名稱搜尋。
    const printingRegion = id => {
        if (/^jp/i.test(id)) return "JP";
        if (/^prov[:_]/i.test(id)) return "PROV";
        if (/^en:/i.test(id)) return "EN";
        return "TW";
    };
    // Keep existing search results usable. The new review thumbnails are
    // local only; no third-party fallback is attempted on either screen.
    const importArt = (card, search = false) => {
        if (card?.catalogMissing) return "";
        const url = card?.image_url;
        if (typeof url !== "string") return "";
        if (search && /^https:\/\//i.test(url)) return url;
        return /^(?:\/(?![\\/])|data:image\/|blob:)/i.test(url) ? url : "";
    };
    const importLimit = 4 * 1024 * 1024;
    const checkInput = text => {
        if (text.length > importLimit || (typeof TextEncoder === "function" && new TextEncoder().encode(text).length > importLimit)) {
            throw new Error("檔案或文字不可大於 4 MB。請分批匯入。");
        }
        if (!text.trim()) throw new Error("請輸入牌表，或選擇有內容的檔案。");
        if (/[\0\uD800-\uDFFF]/u.test(text)) throw new Error("文字編碼有誤，請使用 UTF-8。");
    };
    const parseTextLine = line => {
        if (line.length > 2048) throw new Error("單行過長。請確認每行只有一款卡。");
        // 只轉換張數的全形數字，保留原卡名與大小寫敏感的印刷 ID。
        line = line.replace(/(\s)([０-９]+)(?=\s*張?$)/u, (_, space, n) => space + n.normalize("NFKC"));
        const exact = line.match(/^(.+?)\s+\[(TW|JP|EN|PROV)\|([^\]\s]+)\]\s+(\d+)\s*張?$/i);
        if (exact) {
            let id;
            try { id = decodeURIComponent(exact[3]); } catch { throw new Error(`無效的印刷 ID：${line}`); }
            if (!id.trim() || id.trim() !== id || /[\x00-\x1f\x7f]/.test(id) || printingRegion(id) !== exact[2].toUpperCase()) {
                throw new Error(`語言與印刷 ID 不符：${line}`);
            }
            return { name: exact[1], printingId: id, qty: quantity(exact[4]) };
        }
        const pending = line.match(/^(.+?)\s+\[未解\]\s+(\d+)\s*張?$/);
        if (pending) return { name: pending[1], qty: quantity(pending[2]), pending: true };
        if (/\[[^\]]*\||\[(?:TW|JP|EN|PROV|未解)(?:\s|\]|$)/i.test(line)) throw new Error("精確文字格式不正確。請保留完整的 [語言|印刷 ID] 及張數。");
        if (/^(?:Pok[eé]mon|Trainers?|Energy|Total Cards)\s*:/i.test(line) || /^\d+\s+/.test(line)) {
            throw new Error("暫不支援 PTCG Live 或數量在前的文字。請改用 DeckV2 JSON 或「卡名 2張」，不會以末尾卡號猜測數量。");
        }
        if (/^\d+\s*張?$|\s[+\-−×x]\s*\d+\s*張?$|\s\d+(?:[.,/]|[eE][+-]?)\d+\s*張?$|\s\d+\s+\d+張$/.test(line)) {
            throw new Error("張數不正確，請用「卡名 2張」。");
        }
        const match = line.match(/^(.+?)\s+(\d+)\s*張?$/);
        if (!match && /張$/.test(line)) throw new Error("卡名與張數之間請留空格，例如「皮卡丘 2張」。");
        const name = match ? match[1].trim() : line;
        const qty = match ? quantity(match[2]) : 1;
        // 舊版括號可能是圖片檔名。只當作完整 ID 待核，絕不 includes 或退回同名首張。
        const legacy = name.match(/^(.+?)\s+\(([^()]*)\)$/);
        if (legacy && /^[\w.:/\\-]+$/.test(legacy[2])) {
            return { name: legacy[1], printingId: legacy[2], qty, legacy: true };
        }
        if (legacy && !legacy[2]) return { name: legacy[1], qty, pending: true, reason: "舊版匯出沒有印刷 ID" };
        return { name, qty };
    };
    const decodeTextRows = job => {
        const lines = [], unresolved = [];
        for (const { name, qty, printingId, reason } of job.rows) {
            if (printingId) lines.push({ name, printingId, qty });
            else unresolved.push({ name, qty, ...(reason && { reason }) });
        }
        const title = `文字匯入 ${new Date().toLocaleDateString("zh-HK")}`;
        const decoded = codec.decode({ schemaVersion: 2, title, format: "standard", lines, unresolved, sourceRef: { source: "text" } });
        const warnings = [];
        for (const { item } of job.answered) {
            const row = job.rows[item.index];
            if (row.printingId && row.name !== item.name) warnings.push(`第 ${item.lineNumber} 行已改選相近卡名：${item.name} → ${row.name} × ${row.qty}`);
        }
        if (job.rows.some(row => row.legacy)) warnings.push("舊版括號可能是檔名，僅按完整 ID 核對。請檢查卡名及待核印刷。");
        return { ...decoded, source: "scratch", title, warnings, total: sumQty(job.rows) };
    };
    const readText = async (job, text) => {
        const names = new Set();
        job.rows = [];
        let lineNumber = 0;
        for (const value of text.split(/\r\n?|\n/, 10001)) {
            if (++lineNumber > 10000) throw new Error("超過 10,000 行，請分批匯入。");
            const line = value.trim();
            if (!line) continue;
            try {
                const row = parseTextLine(line);
                if (!row.printingId && !row.pending) {
                    if (row.name.length > 256) throw new Error("搜尋的卡名過長。請改用精確文字。");
                    names.add(row.name);
                }
                job.rows.push({ ...row, lineNumber });
            } catch (e) { throw new Error(`第 ${lineNumber} 行：${errorText(e)}`); }
        }
        quantity(sumQty(job.rows));
        if (names.size > 128) throw new Error("每次可搜尋 128 個不同卡名。請分批匯入，或改用包含印刷 ID 的文字或 JSON。");
        const searches = new Map(), conflicts = [];
        for (const [index, row] of job.rows.entries()) {
            if (row.printingId || row.pending) continue;
            if (!searches.has(row.name)) {
                importStatus.value = `搜尋 ${searches.size + 1} / ${names.size}：${row.name}`;
                const results = await request(`/api/search?q=${encodeURIComponent(row.name)}`, job.task.signal);
                if (!stillImporting(job)) return;
                const distinct = new Map();
                for (const card of asArray(results)) {
                    if (!validTwPrint(card) || !(card.name || card.card_name)) throw new Error(`「${row.name}」的搜尋結果缺少卡名或印刷 ID 不符，請重試。`);
                    distinct.set(printingId(card), card);
                }
                const matches = [...distinct.values()];
                const exact = matches.filter(card => cardName(card) === row.name);
                // /api/search caps the catalogue at 50. A single exact match at
                // that boundary is not proof there is only one printing.
                searches.set(row.name, { matches: exact.length ? exact : matches, similar: !exact.length, limited: results.length >= 50 });
            }
            const found = searches.get(row.name);
            if (!found.similar && !found.limited && found.matches.length === 1) row.printingId = printingId(found.matches[0]);
            else if (!found.matches.length) row.reason = "找不到相符的印刷";
            else conflicts.push({ index, lineNumber: row.lineNumber, name: row.name, count: row.qty, ...found });
        }
        // 所有搜尋完成後才公開衝突，避免中途清空佇列就提早提交。
        if (!conflicts.length) return decodeTextRows(job);
        conflictQueue.value = conflicts;
        stopWaiting(job);
        focusImport();
    };
    const previousConflict = () => {
        const job = importJob;
        if (!stillImporting(job) || isImporting.value || !job.answered.length) return;
        const { item, original } = job.answered.pop();
        job.rows[item.index] = original;
        job.payload = null;
        importError.value = "";
        importMissingNotice.value = null;
        importView.value.answered = job.answered.length;
        conflictQueue.value.unshift(item);
        focusImport();
    };
    const resolveConflict = async (item, card) => {
        const job = importJob;
        if (!stillImporting(job) || isImporting.value || !item || item !== conflictQueue.value[0]) return;
        const row = job.rows[item.index];
        const choice = card && item.matches.find(match => printingId(match) === printingId(card));
        if (card && !choice) return;
        job.answered.push({ item, original: { ...row } });
        importView.value.answered = job.answered.length;
        if (choice) {
            row.printingId = printingId(choice);
            row.name = cardName(choice);
        } else row.reason = "未選擇印刷";
        conflictQueue.value.shift();
        focusImport();
        if (!conflictQueue.value.length) {
            beginWaiting(job);
            try { await prepareReview(job, decodeTextRows(job)); }
            catch (e) { failImport(job, e); }
        }
    };
    const skipConflict = () => resolveConflict(conflictQueue.value[0], null);
    const decodeDocument = raw => {
        const lines = Array.isArray(raw) ? raw : raw?.lines;
        const pending = raw?.unresolved;
        if (Array.isArray(lines)) {
            if (lines.length + (Array.isArray(pending) ? pending.length : 0) > 10000) throw new Error("牌表超過 10,000 行，請分批匯入。");
            for (const [i, row] of lines.entries()) {
                const id = printingId(row) || printingId(row?.card);
                if (id.length > 1024 || /[\x00-\x1f\x7f]/.test(id) || row?.name?.length > 1024 || row?.card_name?.length > 1024) {
                    throw new Error(`第 ${i + 1} 行：卡名或印刷 ID 過長或含有無效字元。`);
                }
            }
        }
        const decoded = codec.decode(raw);
        // 舊檔可能在未解行帶空的欄位。非空 ID 應由 codec 拒絕，不把空欄當作印刷。
        for (const row of decoded.meta.unresolved) {
            for (const key of ["id", "card_id", "printing_id", "image_file", "image_url"]) delete row[key];
        }
        // 不信任上載檔或舊分享的卡面、網址或規則資料；只留清單身分、卡名及文件 metadata。
        decoded.cards = decoded.cards.map(card => codec.instance({
            printingId: printingId(card), card_id: printingId(card), name: cardName(card)
        }));
        return decoded;
    };
    // Native JSON.parse silently keeps the *last* duplicate key. Check the
    // original tokens as well, before a duplicate qty/printingId can disappear.
    const readJSON = text => {
        let raw;
        try { raw = JSON.parse(text); }
        catch { throw new Error("JSON 格式不正確。請檢查檔案或貼上的內容。"); }
        const stack = [];
        for (const [token] of text.matchAll(/"(?:[^"\\]|\\.)*"\s*:?|[{}\[\]]|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g)) {
            if (token === "{" || token === "[") {
                if (stack.length >= 64) throw new Error("JSON 結構太深，請改用 DeckV2 牌表。");
                stack.push(new Set());
            } else if (token === "}" || token === "]") stack.pop();
            else if (token.startsWith('"')) {
                const key = token.endsWith(":");
                const value = JSON.parse(key ? token.slice(0, -1) : token);
                if (/[\0\uD800-\uDFFF]/u.test(value)) throw new Error("JSON 含有無效字元。");
                if (key) {
                    if (stack.at(-1).has(value)) throw new Error(`JSON 欄位重複：${value.slice(0, 64)}。請核對原檔。`);
                    stack.at(-1).add(value);
                }
            } else if (!Number.isFinite(Number(token))) throw new Error("JSON 數值過大。");
        }
        const decoded = decodeDocument(raw);
        return { ...decoded, title: decoded.title || "JSON 匯入", source: "scratch" };
    };
    const importOrigin = format => {
        if (!importFileLabel.value) return format === "json" ? "貼上的 JSON" : "貼上的文字";
        return `${format === "json" ? "JSON 檔案" : "文字檔案"} · ${importFileLabel.value}`;
    };
    const startImport = file => {
        if (isImporting.value || importMissingNotice.value || conflictQueue.value.length) return;
        const fromFile = typeof file?.text === "function";
        if (fromFile) {
            // Never retry a failed file selection with the previous file's data.
            importText.value = "";
            importFile.value = { name: file.name || "所選檔案", text: null };
        }
        const input = importText.value;
        let format = importFormat.value;
        if (format === "share") return loadPublicDeck(input.trim(), { form: true });
        if (format === "japanese") return loadJpDeck(input.trim(), { form: true });
        return stageImport(format, async job => {
            let text = input;
            if (fromFile) {
                job.pendingFile = file;
                if (file.size > importLimit) throw new Error("檔案不可大於 4 MB。請分批匯入。");
                if (file.name && !/\.(txt|json)$/i.test(file.name) && !["text/plain", "application/json"].includes(file.type)) {
                    throw new Error("請選擇 UTF-8 文字檔（.txt）或 JSON 檔（.json）。");
                }
                try {
                    text = file.arrayBuffer && typeof TextDecoder === "function"
                        ? new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer()) : await file.text();
                } catch { throw new Error("未能讀取檔案。請確認檔案仍可讀取，並使用 UTF-8 編碼。"); }
                if (!stillImporting(job)) return;
                job.pendingFile = null;
                importText.value = importFile.value.text = text;
            }
            checkInput(text);
            if (format === "text" && /^\s*(?:\{|\[\s*(?:\{|\]|$|["\d]))/.test(text)) format = "json";
            importView.value.origin = job.options.origin = importOrigin(format);
            return format === "json" ? readJSON(text.trim()) : readText(job, text);
        }, { form: true, origin: importOrigin(format) });
    };
    const importJSONFile = event => {
        const file = event.target.files?.[0];
        if (!file || event.target.isConnected === false || isImporting.value || importMissingNotice.value || conflictQueue.value.length) return;
        event.target.value = "";
        if (importFormat.value !== "json" && (/\.json$/i.test(file.name) || file.type === "application/json")) changeImportFormat("json");
        return startImport(file);
    };
    const updateImportText = () => {
        if (importView.value?.failed) resetImport();
        importError.value = "";
        if (importFile.value?.text == null || !importText.value) importFile.value = null;
    };

    const openJpPreview = (imgUrl) => {
        if (!imgUrl) return;
        currentJpPreviewImage.value = imgUrl;
        showJpPreviewModal.value = true;
    };

    const searchTag = (tagName) => {
        jpDeckSearchQuery.value = String(tagName || "").split(":")[0];
        jpDeckPage.value = 1;
        searchJpDecks(1);
    };

    // 日碼和 Limitless 現行 API 回逐張實例；只有明確的數量行才用 lines 模式。
    const externalDeck = (data, source, ref, title, origin, total, preview) => {
        if (data.read_only || data.raw_content != null) throw new Error("這份牌表只可讀取，不能匯入。");
        if (total != null && data.total_count != null && total !== data.total_count) throw new Error("來源張數不符，請重新載入。");
        total ??= data.total_count;
        const missing = asArray(data.missing_cards ?? data.missing ?? []).map(missingLine);
        let rows = asArray(data.deck);
        if (rows.length + missing.length > 10000) throw new Error("牌表超過 10,000 行，請分批匯入。");
        if (rows.some(row => !row || typeof row !== "object" || Array.isArray(row) || row.missing)) throw new Error("牌表行格式錯誤。");
        const hasQty = row => ["count", "qty", "quantity"].some(key => key in row);
        const lines = rows.length > 0 && rows.every(hasQty);
        if (!lines && rows.some(hasQty)) throw new Error("牌表混合了數量行和逐張記錄，無法確認張數。");
        if (rows.some(row => !validTwPrint(row))) throw new Error("回應缺少中文印刷 ID 或編號不符，不能以牌表行號代替。");
        if (source === "limitless") {
            rows = rows.map(row => ({ ...row, id: row.card_id || row.printingId || row.printing_id }));
        }
        let cards;
        // 沒有來源總數時由 codec 拒絕舊版「逐張重複、每張亦有 count」的歧義。
        if (codec) cards = codec.expand(rows, { lines: lines && (total != null || data.imported_count != null) });
        else {
            // 舊版獨立牌庫只可預覽伺服器的逐張資料，不能自行推算數量或處理檔案。
            if (lines || rows.some(card => !card.card_id)) throw new Error("請先載入牌組編碼器。");
            const batch = Date.now().toString(36) + Math.random().toString(36).slice(2);
            cards = rows.map((card, i) => ({ ...card, uniqueId: `${batch}-${i}` }));
        }
        if (data.imported_count != null && data.imported_count !== cards.length) throw new Error("回應的可匯入張數不符，請重新載入。");
        if (preview?.length) {
            // 未配對行可在匯入時補回，已預覽的中文印刷則不可減少或被同名異畫取代。
            const available = new Map();
            for (const card of cards) {
                const id = printingId(card).replace(/^tw:/, '');
                available.set(id, (available.get(id) || 0) + 1);
            }
            for (const row of preview) {
                if (row.missing || !(row.card_id || row.printingId || row.printing_id)) continue;
                const id = printingId(row).replace(/^tw:/, '');
                const left = (available.get(id) || 0) - rowQty(row, "預覽張數不符，請重新載入牌表。");
                if (!validTwPrint(row) || left < 0) throw new Error("中文印刷或張數已變更，請重新載入牌表。");
                available.set(id, left);
            }
        }
        const warnings = [];
        if (data.fallback_count) warnings.push(`${data.fallback_count} 行採用後備對照，請核對中文印刷。`);
        return { source, title, cards, warnings, origin, total, meta: {
            ...ref, sourceRef: { source, ...ref }, unresolved: missing, missing_cards: missing
        } };
    };
    const openDeckLibrary = async () => {
        publicDeckSearchQuery.value = "";
        showDeckLibrary.value = true;
        await searchPublicDecks();
    };
    const searchPublicDecks = async () => {
        const task = beginRequest("publicList", publicDecksLoading);
        publicDecks.value = [];
        publicError.value = "";
        try {
            const q = encodeURIComponent(publicDeckSearchQuery.value.trim());
            const data = await request(`/api/decks/public?q=${q}`, task.signal);
            if (task.current()) publicDecks.value = asArray(data);
        } catch (e) {
            if (task.current()) publicError.value = errorText(e);
        } finally { task.finish(); }
    };
    const refreshPublicDecks = () => {
        cancelRequest("publicList");
        if (importJob?.source === "public") cancelImport();
        publicDecks.value = [];
        if (showDeckLibrary.value) return searchPublicDecks();
    };
    // 登入時沿用帳戶配額，並要求伺服器拒絕已切換的 cookie。訪客不借用別頁的登入。
    const shareOptions = account => account == null ? { credentials: 'omit' } :
        { headers: { 'X-Workspace-Account': encodeURIComponent(account) } };
    const loadPublicDeck = (code, { form = false, listed = false } = {}) => stageImport("public", async job => {
        const id = String(code ?? "").trim();
        // 六碼交伺服器按原碼優先、不歧義才忽略大小寫。只有列表中確實存在的舊鍵可原樣載入。
        if (!/^[a-z0-9]{6}$/i.test(id) && !(listed && publicDecks.value.some(item => item.id === id))) {
            throw new Error("分享碼必須是完整六位英文字母或數字。");
        }
        const entry = listed && publicDecks.value.find(row => row.id === id);
        if (listed && !entry) throw new Error("牌組已不在清單內，請重新載入。");
        importView.value.origin = `分享碼 ${id}`;
        const account = workspaceAPI?.getAccountId?.();
        const data = await request(`/api/deck/${encodeURIComponent(id)}`, job.task.signal, undefined, shareOptions(account));
        if (!stillImporting(job)) return;
        if (data.is_public !== undefined && ![true, 1].includes(data.is_public)) {
            if (![false, 0].includes(data.is_public) || listed || account == null || !String(account).trim() ||
                data.owner_id == null || String(data.owner_id) !== String(account) || account !== workspaceAPI.getAccountId()) {
                throw new Error("私人分享只限原帳戶讀取，請重新核對登入狀態。");
            }
            job.options.sourceCurrent = () => account === workspaceAPI.getAccountId();
        }
        if (data.read_only || data.raw_content != null) throw new Error(`這份分享只可讀取，不能匯入（${data.classification || "內容待核"}）。`);
        if (data.id && data.id !== id && (!/^[a-z0-9]{6}$/i.test(id) || data.id.toUpperCase() !== id.toUpperCase())) {
            throw new Error("回應的分享碼不符。");
        }
        if (entry && ((data.id && entry.id !== data.id) || (entry.release_id && entry.release_id !== data.release_id) ||
            (entry.count != null && data.card_count != null && data.card_count !== entry.count))) {
            throw new Error("分享版本、張數或公開狀態已變更。請重新載入清單後核對。");
        }
        const decoded = decodeDocument(data.document ?? data.deck);
        const sourceRef = { source: "public", deck_id: data.id || id, release_id: data.release_id,
            share_revision: data.share_revision, source_revision: data.source_revision };
        return { ...decoded, source: "public", title: data.name || decoded.title || "公開牌組",
            origin: `分享碼 ${sourceRef.deck_id}`, total: data.card_count ?? entry?.count,
            meta: { ...decoded.meta, deck_id: sourceRef.deck_id, sourceRef } };
    }, { form });
    const loadListedPublicDeck = item => loadPublicDeck(item.id, { listed: true });
    onChange(showDeckLibrary, visible => {
        if (visible) return;
        cancelRequest("publicList");
        if (importJob?.source === "public") cancelImport();
    });

    const openJpDeckLibrary = async () => {
        showJpDeckLibrary.value = true;
        await searchJpDecks(jpDeckPage.value || 1);
    };
    const searchJpDecks = async (page = 1) => {
        const task = beginRequest("jpList", jpDecksLoading);
        if (importJob?.source === "japanese" && !importFromForm.value) cancelImport();
        jpDecks.value = [];
        jpSuggestion.value = null;
        jpError.value = "";
        try {
            const params = new URLSearchParams({ q: jpDeckSearchQuery.value.trim(), page, sort: jpDeckSortMode.value });
            const region = jpDeckSource.value;
            if (region) params.set("source", region);
            const data = await request(`/api/decks/japanese/list?${params}`, task.signal);
            if (!task.current()) return;
            const rows = asArray(data.decks);
            if ((data.source ?? "") !== region || (region && rows.some(row => row.source !== region))) {
                throw new Error("回應的賽事地區不符。請重新載入或選擇全部地區。");
            }
            jpServerRegions.value = Object.hasOwn(data, 'source');
            jpDeckLatestDates.value = data.latest_dates || null;
            jpDecks.value = rows;
            jpDeckPage.value = data.page || 1;
            jpDeckTotalPages.value = data.pages || 1;
            jpSuggestion.value = data.suggestion || null;
        } catch (e) {
            if (task.current()) jpError.value = errorText(e);
        } finally { task.finish(); }
    };
    const prevJpPage = () => { if (jpDeckPage.value > 1) searchJpDecks(jpDeckPage.value - 1); };
    const nextJpPage = () => { if (jpDeckPage.value < jpDeckTotalPages.value) searchJpDecks(jpDeckPage.value + 1); };
    const loadJpDeck = (input, { form = false, expectedCount, preview } = {}) => stageImport("japanese", async job => {
        const code = String(input ?? "").trim();
        if (code.length > 128) throw new Error("日本牌組碼過長。請只輸入牌組碼，不要貼上網址。");
        if (!/^[a-zA-Z0-9_-]+$/.test(code)) throw new Error("請輸入日本牌組碼（英文字母、數字、- 或 _），不要貼上網址。");
        importView.value.origin = `奶爸牌組碼 ${code}`;
        const data = await request(`/api/decks/japanese/${encodeURIComponent(code)}`, job.task.signal);
        if (!stillImporting(job)) return;
        if (data.code && data.code !== code) throw new Error("回應的日本牌組碼不符。");
        const region = data.source === 'jp' ? '日本' : data.source === 'en' ? '國際' : '地區未標明';
        const provenance = { code };
        if (['jp','en'].includes(data.source)) provenance.region = data.source;
        if (/^\d{4}-\d{2}-\d{2}$/.test(data.date || '')) provenance.eventDate = data.date;
        return externalDeck(data, "japanese", provenance, data.name || `奶爸牌組 ${code}`, `奶爸 · ${region} · ${code} → 中文`, expectedCount, preview);
    }, { form });
    onChange(showJpDeckLibrary, visible => {
        if (visible) return;
        cancelRequest("jpList");
        if (importJob?.source === "japanese") cancelImport();
        showJpPreviewModal.value = false;
        currentJpPreviewImage.value = "";
    });

    // Keep in sync with the single-column event view in events.css. On a
    // small screen the other panes are invisible and cost visitor quota.
    const singleEventPane = () => !!globalThis.matchMedia?.('(max-width: 1060px)')?.matches;
    const openLimitlessDeckLibrary = async () => {
        showLimitlessDeckLibrary.value = true;
        await Promise.all([searchLimitlessTournaments(1), singleEventPane() ? null : loadLimitlessField()]);
    };
    const loadLimitlessField = async () => {
        const task = beginRequest("field", limitlessFieldLoading);
        fieldError.value = "";
        try {
            const data = await request(`/api/limitless-meta/field?days=${encodeURIComponent(limitlessFieldDays.value || 30)}&format=standard`, task.signal);
            if (!task.current()) return;
            limitlessField.value = data;
            const briefs = await request("/api/limitless-meta/briefs", task.signal);
            if (task.current()) limitlessBriefs.value = briefs.briefs || [];
        } catch (e) {
            if (task.current()) fieldError.value = errorText(e);
        } finally { task.finish(); }
    };

    const limitlessPieSlices = computed(() => {
        const combos = (limitlessField.value && limitlessField.value.combinations) || [];
        const palette = ["#eab308", "#22c55e", "#38bdf8", "#f97316", "#a855f7", "#f43f5e", "#14b8a6", "#e879f9", "#94a3b8"];
        const top = combos.slice(0, 8);
        const rest = combos.slice(8);
        const restN = rest.reduce((sum, row) => sum + Number(row.n || 0), 0);
        const slices = top.map((row, index) => ({
            key: row.combo_key,
            label: row.label_zh || row.label,
            n: row.n,
            share: row.share,
            share_pct: row.share_pct,
            color: palette[index % palette.length],
        }));
        if (restN > 0) {
            const total = Number((limitlessField.value && limitlessField.value.decks) || restN);
            slices.push({
                key: "other",
                label: "其他",
                n: restN,
                share: total ? restN / total : 0,
                share_pct: total ? `${((restN / total) * 100).toFixed(2)}%` : "0%",
                color: "#64748b",
            });
        }
        let cursor = 0;
        return slices.map((slice) => {
            const start = cursor;
            cursor += Number(slice.share || 0);
            return { ...slice, start, end: cursor };
        });
    });

    const limitlessPieGradient = computed(() => {
        const parts = limitlessPieSlices.value.map((slice) => {
            const a = (slice.start * 100).toFixed(2);
            const b = (slice.end * 100).toFixed(2);
            return `${slice.color} ${a}% ${b}%`;
        });
        return parts.length ? `conic-gradient(${parts.join(",")})` : "conic-gradient(#334155 0 100%)";
    });

    // 比賽 → 參賽記錄 → 牌表。切換上層時一併撤銷下層；同一 deck_id 可屬不同選手。
    const closeLimitlessDeckDetail = () => {
        ["detail", "cards", "combo"].forEach(cancelRequest);
        if (importJob?.source === "limitless") cancelImport();
        selectedLimitlessDeck.value = selectedLimitlessEntry.value = selectedLimitlessCombo.value = null;
        limitlessComboError.value = "";
        limitlessError.value = "";
    };
    const clearTournament = () => {
        cancelRequest("players");
        closeLimitlessDeckDetail();
        selectedLimitlessTournament.value = null;
        limitlessDecks.value = [];
    };
    const clearTournaments = () => {
        cancelRequest("tournaments");
        clearTournament();
        limitlessTournaments.value = [];
        limitlessMobileTab.value = "tournaments";
    };
    onChange([limitlessDeckRegion, limitlessDeckFormat, limitlessDeckSortMode], clearTournaments);
    onChange(showLimitlessDeckLibrary, visible => {
        if (visible) return;
        clearTournaments();
        cancelRequest("field");
        fieldError.value = "";
        limitlessField.value = null;
        limitlessBriefs.value = [];
        closeBriefEditor();
    });
    const setLimitlessMobileTab = tab => {
        if (["field", "tournaments", "decks", "detail"].includes(tab)) limitlessMobileTab.value = tab;
        if (tab === 'field' && showLimitlessDeckLibrary.value && !limitlessField.value &&
            !limitlessFieldLoading.value && !fieldError.value) return loadLimitlessField();
    };
    const searchLimitlessTournaments = async (page = 1) => {
        clearTournaments();
        const task = beginRequest("tournaments", limitlessTournamentsLoading);
        try {
            const params = new URLSearchParams({ q: limitlessDeckSearchQuery.value.trim(), page,
                region: limitlessDeckRegion.value, format: limitlessDeckFormat.value });
            const data = await request(`/api/limitless-tournaments/list?${params}`, task.signal);
            if (!task.current()) return;
            limitlessTournaments.value = asArray(data.tournaments);
            limitlessTournamentPage.value = data.page || 1;
            limitlessTournamentTotalPages.value = data.pages || 1;
            task.finish();
            if (!singleEventPane() && limitlessTournaments.value.length && limitlessMobileTab.value !== 'field') {
                await openLimitlessTournament(limitlessTournaments.value[0].tournament_id);
            }
        } catch (e) {
            if (task.current()) limitlessError.value = errorText(e);
        } finally { task.finish(); }
    };
    const searchLimitlessDecks = (page = 1) => searchLimitlessTournaments(page);
    const openLimitlessTournament = async (tournamentId, { fromList = false } = {}) => {
        clearTournament();
        const task = beginRequest("players", limitlessDecksLoading);
        try {
            const params = new URLSearchParams({ q: limitlessDeckSearchQuery.value.trim() });
            const data = await request(`/api/limitless-tournaments/${encodeURIComponent(tournamentId)}/decks?${params}`, task.signal);
            if (!task.current()) return;
            if (data.tournament?.tournament_id !== tournamentId || asArray(data.decks).some(d => d.tournament_id && d.tournament_id !== tournamentId)) {
                throw new Error("比賽編號不符，請重新載入。");
            }
            selectedLimitlessTournament.value = data.tournament;
            const decks = data.decks;
            if (limitlessDeckSortMode.value === "player") decks.sort((a, b) => String(a.player_name || "").localeCompare(b.player_name || ""));
            if (limitlessDeckSortMode.value === "fetched") decks.sort((a, b) => String(b.fetched_at || "").localeCompare(a.fetched_at || ""));
            limitlessDecks.value = decks;
            if (limitlessMobileTab.value !== "field") limitlessMobileTab.value = "decks";
            task.finish();
            if (decks.length && !(fromList && singleEventPane())) await openLimitlessDeck(decks[0]);
        } catch (e) {
            if (task.current()) limitlessError.value = errorText(e);
        } finally { task.finish(); }
    };
    const langs = ["tw", "jp", "en"];
    const modes = ["normal", "bling"];
    const hasLimitlessVersion = (lang, mode = limitlessMode.value) => {
        const detail = selectedLimitlessDeck.value;
        return modes.includes(mode) && langs.includes(lang) && detail?.available?.[lang]?.[mode] === true;
    };
    const hasLimitlessPreview = mode => langs.some(lang => hasLimitlessVersion(lang, mode));
    const isLimitlessModeAvailable = (mode = limitlessMode.value) => {
        const detail = selectedLimitlessDeck.value;
        const count = detail?.counts?.jp?.[mode];
        // TW 是 JP 的投影，不是有獨立來源的證據；EN-only 只能預覽。
        if (!hasLimitlessVersion("jp", mode)) return false;
        if (detail.cards?.jp?.[mode]?.length === 0 || detail.cards?.tw?.[mode]?.length === 0) return false;
        // 舊版沒有 counts 時只採納明示的 available.jp。新舊數據矛盾則拒絕匯入。
        return !detail.counts || (!!count && Number.isSafeInteger(count.card_count) && count.card_count > 0
            && (count.card_kinds == null || count.card_kinds > 0));
    };
    const loadLimitlessCombo = async detail => {
        if (!detail || detail !== selectedLimitlessDeck.value) return;
        const task = beginRequest("combo", limitlessComboLoading);
        limitlessComboError.value = "";
        const deckId = detail.deck.deck_id;
        try {
            const data = await request(`/api/limitless-decks/${encodeURIComponent(deckId)}/combo`, task.signal);
            if (!task.current() || detail !== selectedLimitlessDeck.value) return;
            if (data.deck_id && data.deck_id !== deckId) throw new Error('牌組編號不符。');
            if (!data.combo) return;
            if (!data.combo.combo_key) throw new Error('組合編號不符。');
            selectedLimitlessCombo.value = data.combo;
            Object.assign(detail.deck, { combo_label_zh: data.combo.label_zh, combo_label: data.combo.label, combo_key: data.combo.combo_key });
        } catch (e) {
            // No inferred combo (404) is normal. Retry a failed lookup separately
            // without replacing a usable list or cancelling an import.
            if (!task.current() || detail !== selectedLimitlessDeck.value) return;
            selectedLimitlessCombo.value = null;
            if (e.status !== 404) limitlessComboError.value = '未能載入組合分析。';
        } finally { task.finish(); }
    };
    const retryLimitlessCombo = () => {
        if (limitlessComboError.value && !limitlessComboLoading.value) return loadLimitlessCombo(selectedLimitlessDeck.value);
    };
    let settingVersion = false;
    const selectVersion = (lang, mode) => {
        settingVersion = true;
        limitlessMode.value = mode;
        limitlessLang.value = lang;
        settingVersion = false;
        return loadLimitlessCards();
    };
    const openLimitlessDeck = async deckOrEntry => {
        const entry = deckOrEntry && typeof deckOrEntry === "object" ? { ...deckOrEntry } : null;
        const deckId = entry ? entry.deck_id : deckOrEntry;
        const tournament = selectedLimitlessTournament.value;
        closeLimitlessDeckDetail();
        if (!deckId || (entry?.tournament_id && tournament && entry.tournament_id !== tournament.tournament_id)) return;
        selectedLimitlessEntry.value = entry;
        const task = beginRequest("detail", limitlessDetailLoading);
        if (limitlessMobileTab.value !== "field") limitlessMobileTab.value = "detail";
        try {
            const data = await request(`/api/limitless-decks/${encodeURIComponent(deckId)}`, task.signal);
            if (!task.current()) return;
            if (data.deck?.deck_id !== deckId) throw new Error("牌組編號不符，請重新載入。");
            if (entry) {
                // 牌組共用 metadata 可能來自另一場比賽：選手、名次、賽事以該筆 entry 為準。
                data.deck = { ...data.deck, ...entry, entry_id: entry.entry_id ?? null,
                    player_name: entry.player_name || "", placement: entry.placement ?? null,
                    tournament_id: entry.tournament_id || tournament?.tournament_id,
                    tournament_title: tournament?.title || entry.tournament_title || "",
                    source_region: entry.source_region || tournament?.source_region || "",
                    date: tournament?.date || entry.date || "", location: tournament?.location || entry.location || "" };
                if (entry.title || entry.archetype || entry.title_zh || entry.archetype_zh) {
                    for (const key of ["title", "archetype", "title_zh", "archetype_zh"]) data.deck[key] = entry[key] || "";
                }
            }
            data.cards = data.cards || {};
            selectedLimitlessDeck.value = data;
            const detail = selectedLimitlessDeck.value;
            const mode = modes.find(isLimitlessModeAvailable) || modes.find(hasLimitlessPreview) || "normal";
            const lang = langs.find(item => hasLimitlessVersion(item, mode)) || "tw";
            task.finish();
            await Promise.all([selectVersion(lang, mode), loadLimitlessCombo(detail)]);
        } catch (e) {
            if (task.current()) limitlessError.value = errorText(e);
        } finally { task.finish(); }
    };
    const loadLimitlessCards = async () => {
        // 命中快取也要先取消舊請求，不可讓慢回應改寫其他語言或繼續顯示載入中。
        cancelRequest("cards");
        if (importJob?.source === "limitless") cancelImport();
        const detail = selectedLimitlessDeck.value;
        const lang = limitlessLang.value, mode = limitlessMode.value;
        limitlessError.value = "";
        if (!detail || !hasLimitlessVersion(lang, mode) || detail.cards?.[lang]?.[mode]) return;
        const deckId = detail.deck.deck_id;
        const task = beginRequest("cards", limitlessCardsLoading);
        try {
            const params = new URLSearchParams({ language: lang, mode });
            const data = await request(`/api/limitless-decks/${encodeURIComponent(deckId)}/cards?${params}`, task.signal);
            if (!task.current() || detail !== selectedLimitlessDeck.value || lang !== limitlessLang.value || mode !== limitlessMode.value) return;
            const mismatch = row => (row.deck_id && row.deck_id !== deckId) || (row.language && row.language !== lang) || (row.mode && row.mode !== mode);
            if ((data.deck && data.deck.deck_id !== deckId) || mismatch(data) || asArray(data.cards).some(mismatch)) {
                throw new Error("牌表與選擇的語言或版本不符。請重新載入。");
            }
            if (!detail.cards[lang]) detail.cards[lang] = {};
            detail.cards[lang][mode] = data.cards;
        } catch (e) {
            if (task.current()) limitlessError.value = errorText(e);
        } finally { task.finish(); }
    };
    const setLimitlessLang = lang => {
        if (hasLimitlessVersion(lang)) return selectVersion(lang, limitlessMode.value);
    };
    const setLimitlessMode = mode => {
        if (!hasLimitlessPreview(mode)) return;
        const lang = hasLimitlessVersion(limitlessLang.value, mode) ? limitlessLang.value : langs.find(l => hasLimitlessVersion(l, mode));
        return selectVersion(lang, mode);
    };
    onChange([limitlessLang, limitlessMode], () => { if (!settingVersion) loadLimitlessCards(); });
    const importLimitlessDeck = async () => {
        const detail = selectedLimitlessDeck.value;
        const mode = limitlessMode.value, lang = limitlessLang.value, region = limitlessDeckRegion.value;
        if (limitlessImporting.value || limitlessCardsLoading.value || limitlessError.value || !detail || !isLimitlessModeAvailable(mode)) return;
        const entry = selectedLimitlessEntry.value;
        const deck = detail.deck;
        const ref = {
            deck_id: deck.deck_id, entry_id: deck.entry_id, player: deck.player_name, placement: deck.placement,
            tournament_id: deck.tournament_id, tournament: deck.tournament_title, region: deck.source_region || region,
            mode, language: "tw", preview_language: lang
        };
        const sourceCurrent = () => selectedLimitlessDeck.value === detail && selectedLimitlessEntry.value === entry
            && lang === limitlessLang.value && mode === limitlessMode.value && region === limitlessDeckRegion.value;
        const title = getLimitlessDeckName(deck);
        const origin = ["Limitless", ref.tournament, ref.player, ref.placement && `#${ref.placement}`, mode, `${lang.toUpperCase()} 預覽 → 中文`].filter(Boolean).join(" · ");
        const total = detail.counts?.jp?.[mode]?.card_count;
        return stageImport("limitless", async job => {
            const data = await request(`/api/limitless-decks/${encodeURIComponent(ref.deck_id)}/import`, job.task.signal,
                { language: "tw", mode, entry_id: ref.entry_id });
            if (!stillImporting(job)) return;
            const mismatch = row => (row.entry_id && row.entry_id !== ref.entry_id) || (row.deck_id && row.deck_id !== ref.deck_id)
                || (row.mode && row.mode !== mode) || (row.language && row.language !== "tw");
            // Two players can use the same list. Its occurrence number may have
            // been reassigned in a more recent tournament snapshot.
            if (data.entry && (data.entry.tournament_id !== ref.tournament_id ||
                (data.entry.player_name || '') !== (ref.player || '') ||
                (data.entry.placement ?? null) !== (ref.placement ?? null))) {
                throw new Error('賽事排名已更新，請重新選擇選手。');
            }
            if (mismatch(data) || asArray(data.deck).some(mismatch)) {
                throw new Error("匯入來源與所選牌組不符，請重新載入。");
            }
            return externalDeck(data, "limitless", ref, title, origin, total, detail.cards.tw?.[mode]);
        }, { sourceCurrent });
    };

    const getLimitlessCards = () => {
        const detail = selectedLimitlessDeck.value;
        if (!detail || !detail.cards) return [];
        const langBucket = detail.cards[limitlessLang.value] || {};
        return langBucket[limitlessMode.value] || [];
    };

    const getLimitlessSectionCards = (section) => getLimitlessCards().filter(c => c.section === section);
    const getLimitlessSectionCount = (section) => getLimitlessSectionCards(section).reduce((sum, c) => sum + Number(c.count || 0), 0);
    const getLimitlessDeckName = (item) => {
        if (!item) return "";
        return item.combo_label_zh || item.archetype_zh || item.title_zh || item.archetype || item.title || "未命名牌組";
    };
    const getLimitlessTagName = (item, tag, index) => {
        const translated = item && Array.isArray(item.tags_zh) ? item.tags_zh[index] : "";
        return translated || tag;
    };
    const getLimitlessSectionName = (section) => ({
        pokemon: "Pokemon",
        trainer: "Trainer",
        energy: "Energy",
        unknown: "Other"
    }[section] || section);
    const prevLimitlessPage = () => { if (limitlessTournamentPage.value > 1) searchLimitlessTournaments(limitlessTournamentPage.value - 1); };
    const nextLimitlessPage = () => { if (limitlessTournamentPage.value < limitlessTournamentTotalPages.value) searchLimitlessTournaments(limitlessTournamentPage.value + 1); };

    // 所有出口先同步擷取同一結構的快照。轉換、重選格式、複製及分頁均不再讀 activeTab。
    const showExportModal = ref(false);
    const exportWithId = ref(false);
    const exportTextContent = ref("");
    const showPrintModal = ref(false);
    const generating = ref(false);
    const currentGenPage = ref(0);
    const totalGenPages = ref(0);
    const printMissing = ref([]);
    const printAvailable = ref(0);
    const deckSheet = ref(null);
    const clearSheetPreview = () => {
        if (deckSheet.value?.url) {
            URL.revokeObjectURL(deckSheet.value.url);
            deckSheet.value.url = "";
            deckSheet.value.blob = null;
        }
    };
    const showLiveModal = ref(false);
    const liveDeckString = ref("");
    const liveNotFound = ref([]);
    const liveStats = ref(null);
    const liveMappings = ref([]);
    const livePartialConfirmed = ref(false);
    const isConverting = ref(false);
    const ioOutput = ref(null);
    const outputError = ref("");
    const outputMessage = ref("");
    const outputs = { text: showExportModal, print: showPrintModal, live: showLiveModal };
    let output = null;
    const closeOutput = () => {
        output = null;
        cancelRequest("output");
        clearSheetPreview();
        deckSheet.value = null;
        ioOutput.value = liveStats.value = null;
        showExportModal.value = showPrintModal.value = showLiveModal.value = false;
        outputError.value = outputMessage.value = liveDeckString.value = exportTextContent.value = "";
        liveNotFound.value = liveMappings.value = printMissing.value = [];
        isConverting.value = livePartialConfirmed.value = generating.value = false;
        printAvailable.value = currentGenPage.value = totalGenPages.value = 0;
    };
    Vue.onUnmounted?.(closeOutput);
    for (const [kind, visible] of Object.entries(outputs)) {
        onChange(visible, show => { if (!show && output?.kind === kind) closeOutput(); });
    }
    const outputCurrent = snap => !!snap && snap === output && snap.task.current() && outputs[snap.kind].value;
    const openOutput = async (kind, snapshot = null) => {
        closeOutput();
        outputs[kind].value = true;
        const snap = output = { kind, task: beginRequest("output") };
        try {
            if (!codec) throw new Error("未能載入牌組編碼器，請重新整理頁面。");
            if (snapshot) {
                // Switching formats must not silently export a newer edit or a different tab.
                snap.cards = snapshot.cards;
                snap.doc = snapshot.doc;
            } else {
                const tab = activeTab();
                if (tab?.locked || tab?.hydrating) throw new Error("牌組仍在載入或處理中，請稍後重試。");
                if (tab?.readOnly) throw new Error("這份牌表只可讀取，請先核對原始內容。");
                snap.cards = copy(deck.value);
                snap.doc = codec.encode(snap.cards, { ...tab?.meta, title: currentDeckName.value || "未命名牌組" });
            }
            const missing = sumQty(snap.doc.unresolved);
            const total = snap.cards.length + missing;
            if (!total) throw new Error("牌組是空的。");
            ioOutput.value = { title: snap.doc.title, total, missing, warnings: [], checking: true };
            if (kind === "text") regenerateExportText();
            if (kind === "print") prepareDeckSheet(snap);
            const warnings = [];
            const report = await validateSnapshot(snap.doc, warnings);
            if (!outputCurrent(snap)) return;
            ioOutput.value = { ...ioOutput.value, checking: false, warnings, valid: report?.ok };
            return snap;
        } catch (e) {
            if (!outputCurrent(snap)) return;
            ioOutput.value = null;
            outputError.value = errorText(e);
        }
    };
    const openExportModal = () => openOutput("text");
    const regenerateExportText = () => {
        if (!outputCurrent(output) || output.kind !== "text" || !ioOutput.value) return;
        const { cards, doc } = output;
        const lines = [];
        const singleLine = name => name.replace(/[\r\n]+/g, " ").trim();
        if (exportWithId.value) {
            for (const row of displayLines(cards)) {
                const id = row.printingId;
                lines.push(`${singleLine(row.name)} [${printingRegion(id)}|${encodeURIComponent(id)}] ${row.qty}張`);
            }
        } else {
            const counts = new Map();
            for (const card of cards) {
                const name = singleLine(cardName(card));
                counts.set(name, (counts.get(name) || 0) + 1);
            }
            for (const [name, qty] of counts) lines.push(`${name} ${qty}張`);
        }
        for (const row of doc.unresolved) lines.push(`${singleLine(row.name)} [未解] ${row.qty}張`);
        exportTextContent.value = lines.join("\n");
        outputMessage.value = "";
    };
    const copyText = async text => {
        const snap = output;
        if (!outputCurrent(snap) || !ioOutput.value || !text?.trim()) return false;
        try {
            await navigator.clipboard.writeText(text);
            if (outputCurrent(snap)) outputMessage.value = "已複製。";
            return true;
        } catch {
            if (outputCurrent(snap)) outputMessage.value = "無法寫入剪貼簿，請選取文字手動複製。";
            return false;
        }
    };
    const copyExportText = () => copyText(exportTextContent.value);
    const download = (href, filename) => {
        const link = document.createElement("a");
        link.download = filename;
        link.href = href;
        link.click();
    };
    const downloadDeckJSON = () => {
        if (!outputCurrent(output) || !ioOutput.value || output.kind !== "text") return false;
        outputError.value = "";
        try {
            const doc = output.doc;
            const url = URL.createObjectURL(new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" }));
            try { download(url, `${doc.title.replace(/[\\/:*?"<>|]/g, "_")}.json`); }
            finally { setTimeout(() => URL.revokeObjectURL(url), 1000); }
            return true;
        } catch { outputError.value = "未能下載 JSON，請檢查瀏覽器的下載權限。"; return false; }
    };

    // PTCG Live 的 unresolved 是「行數」而非張數；以輸入及實際輸出張數核對。
    const canCopyLive = computed(() => !isConverting.value && !!liveDeckString.value.trim() && liveStats.value?.exported > 0
        && (liveStats.value.missing === 0 || livePartialConfirmed.value));
    const copyLiveString = () => canCopyLive.value && copyText(liveDeckString.value);
    const liveQty = row => rowQty(row, "Live 張數不符，不可複製。");
    const liveLine = row => [row.name, row.printingId || row.card_id, row.code, row.reason,
        `×${liveQty(row)}`].filter(Boolean).join(" ");
    const liveMethod = row => ({ printing: "原印刷", jp_pivot: "日版編號", sibling: "同規則替代印刷",
        basic_energy: "基本能量", remote: "外部對照", limitless_card_mapping: "Limitless 對照" }[row.method] || row.method || "未提供依據");
    const applyLiveResult = (snap, data) => {
        const stats = data.resolution_stats || data.stats;
        const text = (data.deck_string || "").trim();
        const exported = stats?.exported_cards;
        const input = snap.cards.length;
        const total = ioOutput.value.total;
        const apiMissing = input - exported;
        const lines = text.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
        const byCode = new Map();
        const lineQty = lines.reduce((n, line) => {
            if (/^(Pok[eé]mon|Trainers?|Energy):\s*\d+$/i.test(line)) return n;
            const end = line.match(/^Total Cards:\s*(\d+)$/i);
            if (end && Number(end[1]) === exported) return n;
            const match = line.match(/^([1-9]\d*)\s+(.+?\s+[A-Za-z0-9-]+\s+[A-Za-z0-9-]*\d[A-Za-z0-9-]*)$/);
            if (!match) throw new Error("Live 牌表格式或總張數不符，不可複製。");
            const qty = quantity(match[1]);
            byCode.set(match[2], (byCode.get(match[2]) || 0) + qty);
            return n + qty;
        }, 0);
        if (stats?.total_cards !== input || !Number.isSafeInteger(exported) || apiMissing < 0 || lineQty !== exported) {
            throw new Error("Live 轉換的輸入和輸出張數不符，不可複製。");
        }
        const missing = asArray(data.unresolved ?? data.not_found ?? []);
        if ((!apiMissing && missing.length) || [stats.unresolved_cards, data.unresolved_cards]
                .some(count => count != null && count !== apiMissing)) {
            throw new Error("Live 未解統計與張數不符，不可複製。");
        }
        if (missing.every(row => typeof row === "object") && (data.unresolved || missing.length)) {
            const count = missing.reduce((n, row) => n + liveQty(row), 0);
            if (count !== apiMissing) throw new Error("Live 未解張數不符，不可複製。");
        }
        const mappings = asArray(data.resolutions ?? [...(data.resolved_local || []), ...(data.resolved_remote || [])]);
        // 舊轉換器會移除 tw: 前綴。只接受相同 ID，並以快照的原編號向用戶展示。
        const byId = new Map();
        for (const line of snap.doc.lines) {
            const id = line.printingId.replace(/^tw:/, "");
            if (!byId.has(id)) byId.set(id, { ...line, qty: 0 });
            byId.get(id).qty += line.qty;
        }
        const sourceLine = row => {
            if (typeof row === "string") return row; // 舊版 not_found 沒有結構化 ID。
            const ids = [row.printingId, row.printing_id, row.card_id].filter(v => v != null).map(v => String(v).replace(/^tw:/, ''));
            if (new Set(ids).size !== 1) throw new Error('Live 印刷編號不符，不可複製。');
            const id = ids[0];
            const source = byId.get(id);
            if (!source || source.qty < liveQty(row)) throw new Error("Live 回應的印刷或張數與原表不符，不可複製。");
            source.qty -= liveQty(row);
            return liveLine({ ...row, printingId: source.printingId, name: source.name || row.name });
        };
        if (data.resolutions || data.resolved_local || data.resolved_remote) {
            // 同一 Live 代碼可能合併多張不同印刷，應按代碼相加而非按行數核對。
            for (const row of mappings) {
                if (["name", "name_only", "same_name"].includes(row.method)) throw new Error("Live 只有同名對照，不能確認卡片規則，不可複製。");
                const code = row.ptcgl_code;
                byCode.set(code, (byCode.get(code) || 0) - liveQty(row));
            }
            if ([...byCode.values()].some(qty => qty !== 0)) throw new Error("Live 代碼與對照明細不符，不可複製。");
        } else if (exported) {
            ioOutput.value.warnings.push("伺服器未提供逐張對照，無法確認是否使用替代印刷。");
        }
        liveMappings.value = mappings.map(row => `${sourceLine(row)} → ${row.ptcgl_code}（${liveMethod(row)}）`);
        liveNotFound.value = [...snap.doc.unresolved.map(liveLine), ...missing.map(sourceLine)];
        if (apiMissing && !missing.length) liveNotFound.value.push(`沒有 Live 對照：${apiMissing} 張（伺服器未提供明細）`);
        ioOutput.value.warnings.push(...asArray(data.warnings ?? []).map(describe));
        liveStats.value = { total, exported, missing: total - exported };
        liveDeckString.value = exported ? text : "";
        if (!exported) outputMessage.value = data.message || "沒有可轉換的卡片，不能複製。";
    };
    const convertLive = async snapshot => {
        const pending = openOutput("live", snapshot);
        isConverting.value = true;
        const snap = output;
        try {
            if (!await pending || !outputCurrent(snap)) return;
            // 未解行不送外部轉換，不憑同名補卡；僅傳有印刷編號的數量行。
            const data = snap.cards.length ? await request("/api/tools/convert-live", snap.task.signal, {
                deck: { schemaVersion: 2, lines: snap.doc.lines.map(({printingId, qty}) => ({printingId, qty})), unresolved: [] }
            }) : { resolution_stats: { total_cards: 0, exported_cards: 0 } };
            if (outputCurrent(snap)) applyLiveResult(snap, data);
        } catch (e) {
            if (outputCurrent(snap)) outputError.value = errorText(e);
        } finally { if (outputCurrent(snap)) isConverting.value = false; }
    };

    const openLiveModal = () => convertLive(null);
    const switchOutput = kind => {
        if (!outputCurrent(output) || !ioOutput.value || kind === output.kind || generating.value) return;
        if (kind === 'live') return convertLive(output);
        if (kind === 'text' || kind === 'print') return openOutput(kind, output);
    };
    const openPrintModal = () => openOutput("print");

    // 牌表按印刷（不是名稱、規則或圖片網址）合計。類內沿用快照的首次出現次序。
    const sheetGroups = ["寶可夢", "訓練家", "能量", "未分類"];
    const sheetGroup = card => {
        for (const value of [card.card_type, card.supertype, card.card_supertype, card.category,
            card.logical_card_key?.split?.("::")[0], card.section, card.type, card.sub_type, card.card_subtype]) {
            const type = String(value || "").toLowerCase().replace(/[\s_-]/g, "").replace("é", "e");
            if (/^(pokemon(card)?|寶可夢卡?|ポケモン)$/.test(type)) return 0;
            if (/^(trainers?|supporter|item|stadium|(?:pokemon)?tool|訓練家卡?|支援者|物品|競技場|場地|(?:寶可夢)?道具|トレーナーズ)$/.test(type)) return 1;
            if (/^(?:basic|special)?energy$|^(?:基本|特殊)?(?:能量卡?|エネルギー)$/.test(type)) return 2;
        }
        return 3;
    };
    const sheetImageURL = (card, print = false) => {
        if (card.catalogMissing) return "";
        const src = typeof card.image_url === "string" ? card.image_url.trim() : "";
        if (/^data:image\//i.test(src)) return src;
        // 九欄牌表只讀本機卡面，逐張列印另保留官方卡圖。不可跟隨匯入文件中的任意外站網址。
        if (src) {
            try {
                const url = new URL(src, location.href);
                if (url.username || url.password) return "";
                if (print && ['https://asia.pokemon-card.com', 'https://www.pokemon-card.com'].includes(url.origin)) return url.href;
                if (url.origin === location.origin && /^(https?|blob):$/.test(url.protocol)) return url.href;
            } catch {
                if (/^\/(?![\\/])[^\s\\]+$/.test(src)) return src;
            }
        }
        if (typeof card.image_file === "string" && /^[\w.-]+\.(?:png|webp|jpe?g)$/i.test(card.image_file)) {
            const jp = card.language === "jp" || card.region === "jp" || printingRegion(printingId(card)) === "JP";
            return `/${jp ? "images_jp" : "images"}/${card.image_file}`;
        }
        return "";
    };
    const prepareDeckSheet = snap => {
        const byPrint = new Map();
        for (const card of snap.cards) {
            const id = printingId(card);
            // 舊卡庫的裸 ID 與相應的區域前綴指同一印刷，不能跨區合併。
            const key = id.includes(":") ? id : `${printingRegion(id).toLowerCase()}:${id}`;
            if (!byPrint.has(key)) byPrint.set(key, {
                printingId: id, name: cardName(card), qty: 0, group: 3, urls: new Set()
            });
            const row = byPrint.get(key);
            row.qty++;
            if (row.group === 3) row.group = sheetGroup(card);
            const url = sheetImageURL(card);
            if (url) row.urls.add(url);
        }
        const rows = [...byPrint.values()].sort((a, b) => a.group - b.group);
        snap.sheetRows = rows;
        const counts = sheetGroups.map(() => 0);
        const lines = rows.map(({ printingId, name, qty, group }) => {
            counts[group] += qty;
            return { printingId, name, qty, category: sheetGroups[group] };
        });
        const name = snap.doc.title.replace(/[\\/:*?"<>|\x00-\x1f]/g, "_").trim().slice(0, 60);
        deckSheet.value = {
            lines, unresolved: copy(snap.doc.unresolved), missing: [], done: null, url: "", blob: null,
            summary: sheetGroups.flatMap((label, i) => counts[i] ? [`${label} ${counts[i]} 張`] : []).join(" · "),
            filename: `${name || "牌組"}_牌表_${rows.length}款_${snap.cards.length}張.png`
        };
    };

    const loadImage = (url, signal) => new Promise(resolve => {
        if (!url || signal?.aborted) return resolve(null);
        const img = new Image();
        const finish = result => {
            clearTimeout(timer);
            signal?.removeEventListener("abort", cancel);
            img.onload = img.onerror = null;
            if (!result) img.removeAttribute?.("src");
            resolve(result);
        };
        const cancel = () => finish(null);
        const timer = setTimeout(cancel, 20000);
        signal?.addEventListener("abort", cancel, { once: true });
        img.crossOrigin = "anonymous";
        img.onload = () => finish(img.naturalWidth > 0 && img.naturalHeight > 0 ? img : null);
        img.onerror = cancel;
        img.src = url;
    });

    // 滿行 9 款，四行為 3840 × 2160。每格預留 8px 間距，短表收窄畫布，長表等比縮小。
    const sheetCols = 9, cellWidth = 384, cellHeight = 534, sheetWidth = 3840;
    const sheetLayout = count => {
        const cols = Math.min(count, sheetCols);
        const width = Math.round(sheetWidth * cols / sheetCols);
        const height = Math.ceil(count / sheetCols) * cellHeight + 24;
        // 限制畫布面積及長邊，避免流動裝置超出記憶體後輸出空白圖片。
        const scale = Math.min(2, sheetWidth / width, Math.sqrt(14500000 / (width * height)), 12288 / height);
        if (scale * 66 < 12) throw new Error(`${count} 款卡超出單張圖片可清楚顯示的範圍，請減少款數。`);
        return { width, height, scale, left: (width - cols * cellWidth) / 2 + 4 };
    };
    const drawSheetPaper = (ctx, { width, height }) => {
        const paper = ctx.createLinearGradient(0, 0, 0, height);
        paper.addColorStop(0, "#f5f5f5");
        paper.addColorStop(1, "#e8e9ea");
        ctx.fillStyle = paper;
        ctx.fillRect(0, 0, width, height);
        // 交錯的鏤空四芒星紋，毋須載入素材或字型。
        ctx.fillStyle = "rgba(75, 81, 90, 0.08)";
        for (let y = 0, row = 0; y < height + 36; y += 106, row++) {
            for (let x = row % 2 ? 58 : 210; x < width + 36; x += 304) {
                ctx.beginPath();
                ctx.arc(x, y, 36, 0, Math.PI * 2);
                ctx.moveTo(x, y - 26);
                ctx.quadraticCurveTo(x + 4, y - 4, x + 24, y);
                ctx.quadraticCurveTo(x + 4, y + 4, x, y + 26);
                ctx.quadraticCurveTo(x - 4, y + 4, x - 24, y);
                ctx.quadraticCurveTo(x - 4, y - 4, x, y - 26);
                ctx.fill("evenodd");
            }
        }
    };
    const drawSheetCard = (ctx, left, index, img, qty) => {
        const w = cellWidth - 8, h = cellHeight - 8;
        const fit = Math.min(w / img.naturalWidth, h / img.naturalHeight);
        const iw = img.naturalWidth * fit, ih = img.naturalHeight * fit;
        ctx.save();
        ctx.translate(left + index % sheetCols * cellWidth, 16 + Math.floor(index / sheetCols) * cellHeight);
        ctx.fillStyle = "#fafafa";
        ctx.beginPath();
        ctx.roundRect(0, 0, w, h, 20);
        ctx.fill();
        ctx.drawImage(img, (w - iw) / 2, (h - ih) / 2, iw, ih);
        const label = String(qty);
        ctx.font = "bold 66px Arial, sans-serif";
        ctx.textAlign = "center";
        const text = ctx.measureText(label);
        const badgeWidth = Math.max(114, Math.ceil(text.width) + 40);
        const cy = h - 54;
        ctx.beginPath();
        ctx.roundRect((w - badgeWidth) / 2, cy - 42, badgeWidth, 84, 13);
        ctx.fillStyle = "#070707";
        ctx.fill();
        ctx.lineWidth = 3;
        ctx.strokeStyle = "rgba(255,255,255,0.7)";
        ctx.stroke();
        ctx.fillStyle = "#fff";
        ctx.fillText(label, w / 2, cy + (text.actualBoundingBoxAscent - text.actualBoundingBoxDescent) / 2);
        ctx.restore();
    };
    const loadSheetFace = async (row, signal) => {
        for (const url of row.urls) {
            const img = await loadImage(url, signal);
            if (img?.naturalWidth > 0 && img.naturalHeight > 0) return img;
            if (signal?.aborted) break;
        }
        return null;
    };
    const renderDeckSheet = async snap => {
        const sheet = deckSheet.value, rows = snap.sheetRows;
        if (!rows.length || snap.doc.unresolved.length) return;
        const layout = sheetLayout(rows.length);
        const canvas = document.createElement("canvas");
        let url;
        try {
            sheet.done = 0;
            const width = canvas.width = Math.floor(layout.width * layout.scale);
            const height = canvas.height = Math.floor(layout.height * layout.scale);
            const ctx = canvas.getContext("2d");
            if (!ctx) throw new Error("瀏覽器未能建立畫布。請關閉其他分頁再試。");
            ctx.scale(layout.scale, layout.scale);
            ctx.imageSmoothingQuality = "high";
            drawSheetPaper(ctx, layout);
            let drawn = 0;
            const missing = [];
            // 每次只保留一行解碼後的卡圖。不同速度的圖片仍按快照位置繪製。
            for (let i = 0; i < rows.length; i += sheetCols) {
                const batch = rows.slice(i, i + sheetCols);
                const images = await Promise.all(batch.map(row => loadSheetFace(row, snap.task.signal)));
                if (!outputCurrent(snap)) return;
                batch.forEach((row, j) => {
                    if (!images[j]) {
                        missing.push({ ...sheet.lines[i + j], reason: row.urls.size ? "載入失敗或逾時" : "沒有可用的本機卡圖" });
                        return;
                    }
                    drawSheetCard(ctx, layout.left, i + j, images[j], row.qty);
                    drawn += row.qty;
                });
                sheet.done += batch.length;
            }
            if (missing.length) {
                sheet.missing = missing;
                sheet.missingCount = sumQty(missing);
                return;
            }
            if (drawn !== ioOutput.value.total || drawn !== sumQty(snap.doc.lines)) throw new Error("合成張數與快照不符。");
            const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
            if (!outputCurrent(snap)) return;
            if (!blob?.size || blob.type !== "image/png" || ctx.isContextLost?.()) throw new Error("無法產生完整 PNG。");
            canvas.width = canvas.height = 0; // 先釋放合成畫布才解碼大圖
            url = URL.createObjectURL(blob);
            // 先解碼實際檔案，預覽及下載共用同一個 Blob；不聲稱瀏覽器已儲存。
            const preview = await loadImage(url, snap.task.signal);
            if (!outputCurrent(snap)) return;
            if (preview?.naturalWidth !== width || preview.naturalHeight !== height) {
                throw new Error("未能核對 PNG 尺寸。請重試。");
            }
            sheet.width = width;
            sheet.height = height;
            // The synchronous URL watcher can share the verified file as-is,
            // without allocating a second full-size canvas on mobile.
            sheet.blob = blob;
            sheet.url = url;
            url = null;
        } finally {
            if (url) URL.revokeObjectURL(url);
            if (canvas.width) canvas.width = canvas.height = 0;
            sheet.done = null;
        }
    };

    const drawPages = async (snap, images, format) => {
        const cols = format === "A4" ? 3 : 6;
        const perPage = cols * 3;
        totalGenPages.value = Math.ceil(images.length / perPage);
        const sample = images[0];
        const w = sample.naturalWidth > 100 ? sample.naturalWidth : 734;
        const h = sample.naturalWidth > 100 ? sample.naturalHeight : 1024;
        for (let p = 0; p < totalGenPages.value; p++) {
            if (!outputCurrent(snap)) return;
            currentGenPage.value = p + 1;
            const canvas = document.createElement("canvas");
            canvas.width = w * cols;
            canvas.height = h * 3;
            const ctx = canvas.getContext("2d");
            ctx.fillStyle = "#ffffff";
            ctx.fillRect(0, 0, canvas.width, canvas.height);
            images.slice(p * perPage, (p + 1) * perPage).forEach((img, i) => {
                ctx.drawImage(img, (i % cols) * w, Math.floor(i / cols) * h, w, h);
            });
            const suffix = totalGenPages.value > 1 ? `_page_${p + 1}` : "";
            const url = canvas.toDataURL("image/png");
            if (!url.startsWith("data:image/png")) throw new Error("無法產生 PNG。");
            download(url, `deck_${format}${suffix}.png`);
            if (p + 1 < totalGenPages.value) await new Promise(resolve => setTimeout(resolve, 800));
        }
        if (outputCurrent(snap)) closeOutput();
    };
    const generateDeckImage = async (format, partial = false) => {
        const snap = output;
        if (!outputCurrent(snap) || !ioOutput.value || ioOutput.value.checking || snap.kind !== "print" || generating.value) return;
        if (!partial && !["sheet", "A4", "A3"].includes(format)) return;
        if (partial && (!snap.print || !snap.print.images.length)) return;
        generating.value = true;
        currentGenPage.value = totalGenPages.value = 0;
        outputError.value = "";
        try {
            if (partial) return await drawPages(snap, snap.print.images, snap.print.format);
            printMissing.value = [];
            printAvailable.value = 0;
            snap.print = null;
            clearSheetPreview();
            deckSheet.value.missing = [];
            if (format === "sheet") return await renderDeckSheet(snap);
            const cache = new Map();
            const loaded = await Promise.all(snap.cards.map(card => {
                const url = sheetImageURL(card, true);
                if (!cache.has(url)) cache.set(url, loadImage(url, snap.task.signal));
                return cache.get(url);
            }));
            if (!outputCurrent(snap)) return;
            const images = loaded.filter(Boolean);
            printAvailable.value = images.length;
            printMissing.value = [...displayLines(snap.cards.filter((card, i) => !loaded[i])), ...snap.doc.unresolved];
            if (printMissing.value.length) {
                snap.print = { images, format };
                return;
            }
            await drawPages(snap, images, format);
        } catch (e) {
            if (outputCurrent(snap)) outputError.value = format === "sheet" ? `未能產生牌表：${errorText(e)}`
                : `合成失敗（第 ${currentGenPage.value || 1} 頁）：${errorText(e)}`;
        } finally { if (outputCurrent(snap)) generating.value = false; }
    };
    const confirmPartialImage = () => generateDeckImage(null, true);

    const fillBriefDraft = (brief) => {
        const analysis = (brief && brief.analysis) || {};
        const lines = Array.isArray(analysis.combo_lines) ? analysis.combo_lines : [];
        const quirks = Array.isArray(analysis.quirks) ? analysis.quirks : [];
        const listText = (value) => {
            if (!Array.isArray(value)) return value ? String(value) : "";
            return value.map((row) => {
                if (typeof row === "string") return row;
                if (row && row.attacker) {
                    return [row.attacker, row.role, row.kind, row.attack, row.damage, (row.breaks || []).join("、"), row.note].filter(Boolean).join(" | ");
                }
                if (row && (row.role || row.name)) {
                    return [row.name, row.role, row.reason].filter(Boolean).join(" | ");
                }
                return [row.rule, row.note].filter(Boolean).join(" — ");
            }).join("\n");
        };
        briefDraft.value = {
            label_zh: (brief && (brief.label_zh || brief.label)) || "",
            tempo_note: analysis.tempo_note || "",
            note: analysis.note || "",
            gameplan: analysis.gameplan || "",
            advantages_text: listText(analysis.advantages),
            weaknesses_text: listText(analysis.weaknesses),
            kill_lines_text: listText(analysis.kill_lines),
            roles_text: listText(analysis.pokemon_roles),
            combo_lines_text: lines.map((line) => {
                if (typeof line === "string") return line;
                return [line.damage, line.card || line.pieces, line.line || line.formula, line.note].filter(Boolean).join(" | ");
            }).join("\n"),
            quirks_text: listText(quirks),
        };
    };

    const openBriefEditor = async (comboKey, fallback = {}) => {
        if (!comboKey) return;
        const task = beginRequest("brief");
        showBriefEditor.value = true;
        briefChatLog.value = [];
        briefChatInput.value = "";
        editingBrief.value = { combo_key: comboKey, label_zh: fallback.label_zh || comboKey };
        fillBriefDraft(editingBrief.value);
        try {
            const res = await fetch(`/api/limitless-meta/briefs/${encodeURIComponent(comboKey)}`, { signal: task.signal });
            const data = await res.json();
            if (task.current() && data.success && data.brief) {
                editingBrief.value = data.brief;
                fillBriefDraft(data.brief);
            }
        } catch (e) {
            if (task.current()) briefChatLog.value = [{ role: "assistant", text: "讀取分析失敗" }];
        } finally { task.finish(); }
    };

    const closeBriefEditor = () => {
        cancelRequest("brief");
        showBriefEditor.value = false;
        editingBrief.value = null;
        briefChatLog.value = [];
        briefChatInput.value = "";
        fillBriefDraft(null);
    };

    const analysisFromDraft = () => {
        const prev = (editingBrief.value && editingBrief.value.analysis) || {};
        const linesOf = (text) => String(text || "").split("\n").map((line) => line.trim()).filter(Boolean);
        return {
            ...prev,
            tempo_note: briefDraft.value.tempo_note,
            note: briefDraft.value.note,
            gameplan: briefDraft.value.gameplan,
            advantages: linesOf(briefDraft.value.advantages_text),
            weaknesses: linesOf(briefDraft.value.weaknesses_text),
            kill_lines: linesOf(briefDraft.value.kill_lines_text),
            pokemon_roles: linesOf(briefDraft.value.roles_text),
            combo_lines: linesOf(briefDraft.value.combo_lines_text),
            quirks: linesOf(briefDraft.value.quirks_text).map((line) => ({ rule: line })),
            verified: true,
        };
    };

    const saveBriefEditor = async () => {
        if (!editingBrief.value || briefSaving.value || briefRevising.value) return;
        const task = beginRequest("brief", briefSaving);
        try {
            const res = await fetch(`/api/admin/limitless-meta/briefs/${encodeURIComponent(editingBrief.value.combo_key)}`, {
                method: "PUT", signal: task.signal,
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    label_zh: briefDraft.value.label_zh,
                    analysis: analysisFromDraft(),
                    note: "manual edit",
                }),
            });
            const data = await res.json();
            if (!task.current()) return;
            if (!data.success) return alert(data.error || "儲存失敗");
            editingBrief.value = data.brief;
            fillBriefDraft(data.brief);
            await loadLimitlessField();
            if (task.current()) alert("已儲存分析");
        } catch (e) {
            if (task.current()) alert("儲存失敗");
        } finally { task.finish(); }
    };

    const annotateOpenBrief = async () => {
        if (!editingBrief.value || briefRevising.value || briefSaving.value) return;
        const comboKey = editingBrief.value.combo_key;
        const task = beginRequest("brief", briefRevising);
        briefChatLog.value = [...briefChatLog.value, { role: "user", text: "請用目錄整理打法／優缺／斬殺線" }];
        try {
            const res = await fetch(`/api/admin/limitless-meta/briefs/${encodeURIComponent(comboKey)}/annotate`, { method: "POST", signal: task.signal });
            const data = await res.json();
            if (!task.current()) return;
            if (!data.success && !data.started) {
                briefChatLog.value = [...briefChatLog.value, { role: "assistant", text: data.error || data.message || "無法開始整理" }];
                return;
            }
            briefChatLog.value = [...briefChatLog.value, { role: "assistant", text: "已背景開始三步整理。下面會即時出步驟、輸出同 error。" }];
            const seenLog = new Set();
            const pushStatusLogs = (status) => {
                for (const entry of status.log || []) {
                    const id = [entry.at, entry.step, entry.text, entry.error].join("|");
                    if (seenLog.has(id)) continue;
                    seenLog.add(id);
                    const bits = [];
                    if (entry.step) bits.push("[" + entry.step + "]");
                    bits.push(entry.text || "");
                    if (entry.error && entry.error !== entry.text) bits.push("ERROR: " + entry.error);
                    briefChatLog.value = [...briefChatLog.value, {
                        role: "assistant",
                        text: bits.join(" "),
                        raw: entry.raw || "",
                        error: entry.error || "",
                    }];
                }
            };
            const deadline = Date.now() + 12 * 60 * 1000;
            while (Date.now() < deadline) {
                await new Promise((resolve) => setTimeout(resolve, 2000));
                if (!task.current()) return;
                const statusRes = await fetch("/api/admin/limitless-meta/annotate/status", { signal: task.signal });
                const statusData = await statusRes.json();
                if (!task.current()) return;
                const status = statusData.status || {};
                pushStatusLogs(status);
                const finishedThis = status.last_key === comboKey && (!status.running || status.current !== comboKey);
                if (finishedThis && (status.last_ok || status.last_error)) {
                    if (!status.last_ok) {
                        briefChatLog.value = [...briefChatLog.value, { role: "assistant", text: status.last_error || "整理失敗", error: status.last_error || "" }];
                        return;
                    }
                    const briefRes = await fetch(`/api/limitless-meta/briefs/${encodeURIComponent(comboKey)}`, { signal: task.signal });
                    const briefData = await briefRes.json();
                    if (!task.current()) return;
                    if (briefData.success && briefData.brief) {
                        editingBrief.value = briefData.brief;
                        fillBriefDraft(briefData.brief);
                    }
                    briefChatLog.value = [...briefChatLog.value, { role: "assistant", text: status.last_reply || "已完成角色分類、斬殺線同打法整理" }];
                    return;
                }
            }
            briefChatLog.value = [...briefChatLog.value, { role: "assistant", text: "前端停止自動刷新（12 分鐘）。背景可能仲跑緊，上面 log 係目前睇到嘅步驟／輸出／error。稍後再開 brief 睇有冇寫入。" }];
        } catch (e) {
            if (!task.current()) return;
            briefChatLog.value = [...briefChatLog.value, { role: "assistant", text: "整理連線失敗" }];
        } finally { task.finish(); }
    };

    const sendBriefRevision = async () => {
        if (!editingBrief.value || !briefChatInput.value.trim() || briefRevising.value || briefSaving.value) return;
        const message = briefChatInput.value.trim();
        briefChatLog.value = [...briefChatLog.value, { role: "user", text: message }];
        briefChatInput.value = "";
        const task = beginRequest("brief", briefRevising);
        try {
            const res = await fetch(`/api/admin/limitless-meta/briefs/${encodeURIComponent(editingBrief.value.combo_key)}/revise`, {
                method: "POST", signal: task.signal,
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ message }),
            });
            const data = await res.json();
            if (!task.current()) return;
            if (!data.success) {
                briefChatLog.value = [...briefChatLog.value, { role: "assistant", text: data.error || "修正失敗" }];
                return;
            }
            editingBrief.value = data.brief;
            fillBriefDraft(data.brief);
            briefChatLog.value = [...briefChatLog.value, { role: "assistant", text: data.reply || (data.brief && data.brief.analysis && data.brief.analysis.reply) || "已更新分析，請檢查傷害線同 quirks。" }];
            await loadLimitlessField();
        } catch (e) {
            if (!task.current()) return;
            briefChatLog.value = [...briefChatLog.value, { role: "assistant", text: "連線失敗" }];
        } finally { task.finish(); }
    };

    const resetIOSession = () => {
        for (const key of requests.keys()) cancelRequest(key);
        cancelImport();
        closeOutput();
        clearTournaments();
        closeBriefEditor();
        showJpDeckLibrary.value = showDeckLibrary.value = showLimitlessDeckLibrary.value = false;
        showJpPreviewModal.value = false;
        currentJpPreviewImage.value = jpDeckSearchQuery.value = publicDeckSearchQuery.value = "";
        publicDecks.value = jpDecks.value = limitlessBriefs.value = [];
        jpSuggestion.value = limitlessField.value = null;
        publicError.value = jpError.value = fieldError.value = "";
        limitlessDeckSearchQuery.value = limitlessDeckRegion.value = limitlessDeckFormat.value = "";
        jpDeckSortMode.value = "match_count";
        jpDeckSource.value = "";
        jpDeckLatestDates.value = null;
        jpServerRegions.value = false;
        limitlessDeckSortMode.value = "date";
        jpDeckPage.value = jpDeckTotalPages.value = limitlessTournamentPage.value = limitlessTournamentTotalPages.value = 1;
        limitlessLang.value = "tw";
        limitlessMode.value = "normal";
        importFormat.value = "text";
        importIntoNewTab.value = true;
    };
    if (workspaceAPI?.getSessionId) onChange(sessionId, resetIOSession);

    const api = {
        resetIOSession, showImportModal, importText, importFormat, importTargetName, importFromForm,
        isImporting, importStatus, importError, conflictQueue, notFoundList, importIntoNewTab,
        openImportModal, startImport, importJSONFile, resolveConflict, skipConflict, importPrintingId: printingId,
        cancelImport, confirmImport, editImport, importMissingNotice,
        importView, importFileLabel, importTabCount, importTabIssue, importViewport, importMode, importArt,
        setImportMode, changeImportFormat, updateImportText, previousConflict, retryImport, useNewImportTab,
        closeImportMissingNotice: cancelImport, confirmPendingMissingImport: confirmImport,
        ioOutput, outputError, outputMessage, closeOutput, switchOutput,
        showExportModal, exportTextContent, exportWithId, openExportModal, regenerateExportText, copyExportText, downloadDeckJSON,
        showPrintModal, generating, currentGenPage, totalGenPages, printMissing, printAvailable, deckSheet,
        openPrintModal, generateDeckImage, confirmPartialImage,
        showLiveModal, liveDeckString, liveNotFound, isConverting, liveStats, liveMappings,
        livePartialConfirmed, canCopyLive, openLiveModal, copyLiveString,
        showDeckLibrary, publicDecks, publicDecksLoading, publicDeckSearchQuery, publicError,
        openDeckLibrary, searchPublicDecks, refreshPublicDecks, loadPublicDeck, loadListedPublicDeck,
        showJpDeckLibrary, jpDecks, jpDecksLoading, jpDeckSearchQuery, jpDeckSortMode, jpDeckSource, jpDeckLatestDates, jpServerRegions, jpDeckPage, jpDeckTotalPages, jpSuggestion, jpImportMissing, jpError,
        openJpDeckLibrary, searchJpDecks, loadJpDeck, prevJpPage, nextJpPage, searchTag,
        showJpPreviewModal, currentJpPreviewImage, openJpPreview,
        showLimitlessDeckLibrary, limitlessTournaments, limitlessTournamentsLoading, limitlessError, fieldError,
        selectedLimitlessTournament, limitlessDecks, limitlessDecksLoading, limitlessDeckSearchQuery,
        limitlessDeckSortMode, limitlessDeckRegion, limitlessDeckFormat, limitlessDeckPage,
        limitlessDeckTotalPages, limitlessTournamentPage, limitlessTournamentTotalPages,
        selectedLimitlessDeck, selectedLimitlessEntry, limitlessDetailLoading, limitlessCardsLoading, limitlessLang,
        limitlessMode, isLimitlessModeAvailable, hasLimitlessVersion, hasLimitlessPreview,
        openLimitlessDeckLibrary, searchLimitlessDecks, openLimitlessDeck,
        searchLimitlessTournaments, openLimitlessTournament, importLimitlessDeck,
        limitlessImporting, limitlessImportMissing, limitlessMobileTab, setLimitlessMobileTab,
        limitlessField, limitlessFieldLoading, limitlessFieldDays, loadLimitlessField,
        limitlessPieSlices, limitlessPieGradient, limitlessBriefs, selectedLimitlessCombo,
        limitlessComboError, limitlessComboLoading, retryLimitlessCombo,
        showBriefEditor, editingBrief, briefDraft, briefSaving, briefRevising, briefChatInput, briefChatLog,
        openBriefEditor, closeBriefEditor, saveBriefEditor, sendBriefRevision, annotateOpenBrief,
        loadLimitlessCards, setLimitlessLang, setLimitlessMode,
        closeLimitlessDeckDetail, getLimitlessCards, getLimitlessSectionCards,
        getLimitlessSectionCount, getLimitlessDeckName, getLimitlessTagName,
        getLimitlessSectionName, prevLimitlessPage, nextLimitlessPage
    };
    const context = { ioManager: api, deck, currentDeckName, workspaceAPI };
    // Presentation helpers are additive. Core imports/exports work without a DOM.
    return { ...api, ...globalThis.useStudioLibrary?.({ ...context, shareOptions, validTwPrint, missingLine }),
        ...globalThis.useStudioEvents?.(context), ...globalThis.useStudioOutput?.(context) };
}
