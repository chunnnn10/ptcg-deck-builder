// /Pokemon/public/js/io_manager.js

function useIOManager(deck, addToDeck, currentDeckName, workspaceAPI = null) {
    const { ref, computed } = Vue;

    const showImportModal = ref(false);
    const importText = ref("");
    const isImporting = ref(false);
    const importStatus = ref("");
    const conflictQueue = ref([]);
    const notFoundList = ref([]);
    const importIntoNewTab = ref(true);
    const importBuffer = ref([]);

    const showExportModal = ref(false);
    const exportTextContent = ref("");
    const exportWithId = ref(false);

    const showPrintModal = ref(false);
    const generating = ref(false);
    const currentGenPage = ref(0);
    const totalGenPages = ref(0);

    const showSaveModal = ref(false);
    const saveDeckName = ref("");
    const saveIsPublic = ref(false);
    const isSaving = ref(false);
    const showShareModal = ref(false);
    const savedDeckId = ref("");
    const shareUrl = ref("");

    const showDeckLibrary = ref(false);
    const publicDecks = ref([]);
    const publicDecksLoading = ref(false);
    const publicDeckSearchQuery = ref("");

    const showJpDeckLibrary = ref(false);
    const jpDecks = ref([]);
    const jpDecksLoading = ref(false);
    const jpDeckSearchQuery = ref("");
    const jpDeckSortMode = ref("match_count");
    const jpDeckPage = ref(1);
    const jpDeckTotalPages = ref(1);
    const jpSuggestion = ref(null);
    const jpImportMissing = ref([]);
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
    const limitlessImportMissing = ref([]);
    let limitlessTournamentSeq = 0;
    let limitlessDeckSeq = 0;
    let limitlessCardsSeq = 0;
    let limitlessComboSeq = 0;
    let limitlessImportSeq = 0;
    let jpListSeq = 0;
    let jpLoadSeq = 0;
    // 手機版 LimitLess 分步瀏覽：'tournaments' | 'decks' | 'detail'（桌面三欄並排不受影響）
    const limitlessMobileTab = ref("tournaments");
    const limitlessField = ref(null);
    const limitlessFieldLoading = ref(false);
    const limitlessFieldDays = ref(30);
    const limitlessBriefs = ref([]);
    const selectedLimitlessCombo = ref(null);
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
    const importMissingNotice = ref(null);

    const showLiveModal = ref(false);
    const liveDeckString = ref("");
    const liveNotFound = ref([]);
    const isConverting = ref(false);

    const normalizeMissingImportCard = (item = {}) => {
        const source = item || {};
        const count = Number(source.count || source.quantity || 1);
        return {
            name: source.jp_name || source.name_jp || source.name_tw || source.card_name || source.name || source.variant_id || "Unknown card",
            count: Number.isFinite(count) && count > 0 ? count : 1,
            code: source.jp_code || [source.set_name, source.set_no].filter(Boolean).join(" ") || source.variant_id || source.local_card_id || "",
            reason: source.reason || source.match_error || "中文牌庫中無法找到此卡牌",
            image_url: source.limitless_image_url || source.image_url || source.image || ""
        };
    };

    const openImportMissingNotice = ({
        source = "import",
        title = "牌組導入",
        importedCount = 0,
        missing = [],
        pendingConfirm = false,
        onConfirm = null,
    } = {}) => {
        importMissingNotice.value = {
            source,
            title,
            importedCount: Number(importedCount || 0),
            missing: (missing || []).map(normalizeMissingImportCard),
            pendingConfirm: !!pendingConfirm,
            onConfirm: typeof onConfirm === "function" ? onConfirm : null,
        };
    };

    const confirmPendingMissingImport = () => {
        const notice = importMissingNotice.value;
        if (!notice) return;
        const cb = notice.onConfirm;
        importMissingNotice.value = null;
        if (typeof cb === "function") cb();
    };

    const closeImportMissingNotice = () => {
        importMissingNotice.value = null;
    };

    const makeUniqueDeck = (cards) => (cards || []).map(card => ({
        ...card,
        uniqueId: Date.now() + Math.random().toString(36).substr(2, 9)
    }));

    const openImportedDeckTab = ({ source = "scratch", title = "未命名牌組", cards = [], meta = {} } = {}) => {
        if (workspaceAPI && typeof workspaceAPI.openImportedDeckTab === "function") {
            workspaceAPI.openImportedDeckTab({ source, title, cards, meta });
            return true;
        }
        return false;
    };

    const replaceCurrentDeckFallback = (cards, title, actionName) => {
        const run = () => {
            deck.value.length = 0;
            deck.value.push(...makeUniqueDeck(cards));
        };
        if (workspaceAPI && typeof workspaceAPI.withTimelineBatch === "function") {
            workspaceAPI.withTimelineBatch(actionName, run);
        } else {
            run();
            if (workspaceAPI && typeof workspaceAPI.markTimelineAction === "function") {
                workspaceAPI.markTimelineAction(actionName);
            }
        }
        currentDeckName.value = title || "未命名牌組";
    };

    const openDeckInTab = (payload, fallbackAction) => {
        if (!openImportedDeckTab(payload)) {
            replaceCurrentDeckFallback(payload.cards || [], payload.title, fallbackAction);
        }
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

    const openLimitlessDeckLibrary = async () => {
        showLimitlessDeckLibrary.value = true;
        if (limitlessTournaments.value.length === 0) await searchLimitlessTournaments(1);
        if (!limitlessField.value) await loadLimitlessField();
    };

    const loadLimitlessField = async () => {
        limitlessFieldLoading.value = true;
        try {
            const res = await fetch(`/api/limitless-meta/field?days=${encodeURIComponent(limitlessFieldDays.value || 30)}&format=standard`);
            const data = await res.json();
            if (data.success) {
                limitlessField.value = data;
            }
            const briefRes = await fetch("/api/limitless-meta/briefs");
            const briefData = await briefRes.json();
            if (briefData.success) limitlessBriefs.value = briefData.briefs || [];
        } catch (e) {
            console.error(e);
        } finally {
            limitlessFieldLoading.value = false;
        }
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

    const searchLimitlessTournaments = async (page = 1) => {
        limitlessTournamentsLoading.value = true;
        try {
            const params = new URLSearchParams({
                q: limitlessDeckSearchQuery.value.trim(),
                page,
                region: limitlessDeckRegion.value,
                format: limitlessDeckFormat.value
            });
            const res = await fetch(`/api/limitless-tournaments/list?${params.toString()}`);
            const data = await res.json();
            if (data.success) {
                limitlessTournaments.value = data.tournaments || [];
                limitlessTournamentPage.value = data.page || 1;
                limitlessTournamentTotalPages.value = data.pages || 1;
                if (limitlessTournaments.value.length && !selectedLimitlessTournament.value) {
                    await openLimitlessTournament(limitlessTournaments.value[0].tournament_id);
                } else if (limitlessTournaments.value.length === 0) {
                    selectedLimitlessTournament.value = null;
                    limitlessDecks.value = [];
                    selectedLimitlessDeck.value = null;
                }
            }
        } catch (e) {
            console.error(e);
        } finally {
            limitlessTournamentsLoading.value = false;
        }
    };

    const openLimitlessTournament = async (tournamentId) => {
        const seq = ++limitlessTournamentSeq;
        limitlessDecksLoading.value = true;
        selectedLimitlessDeck.value = null;
        selectedLimitlessEntry.value = null;
        try {
            const params = new URLSearchParams({ q: limitlessDeckSearchQuery.value.trim() });
            const res = await fetch(`/api/limitless-tournaments/${encodeURIComponent(tournamentId)}/decks?${params.toString()}`);
            const data = await res.json();
            if (seq !== limitlessTournamentSeq) return;
            if (data.success) {
                selectedLimitlessTournament.value = data.tournament;
                limitlessDecks.value = data.decks || [];
                // 手機版自動切到「牌組」頁（桌面三欄無影響）
                limitlessMobileTab.value = "decks";
                if (limitlessDecks.value.length) await openLimitlessDeck(limitlessDecks.value[0]);
            }
        } catch (e) {
            console.error(e);
        } finally {
            if (seq === limitlessTournamentSeq) limitlessDecksLoading.value = false;
        }
    };

    const searchLimitlessDecks = (page = 1) => searchLimitlessTournaments(page);

    const isLimitlessModeAvailable = (mode = limitlessMode.value) => {
        const detail = selectedLimitlessDeck.value;
        if (!detail || !detail.deck) return false;
        const avail = detail.available || {};
        const hasTw = Boolean(avail.tw && avail.tw[mode]);
        const hasJp = Boolean(avail.jp && avail.jp[mode]);
        return hasTw || hasJp;
    };

    const openLimitlessDeck = async (deckOrEntry) => {
        const entry = (deckOrEntry && typeof deckOrEntry === "object") ? { ...deckOrEntry } : null;
        const deckId = entry ? entry.deck_id : deckOrEntry;
        if (!deckId) return;

        const seq = ++limitlessDeckSeq;
        limitlessCardsSeq += 1;
        limitlessComboSeq += 1;
        limitlessDetailLoading.value = true;
        limitlessCardsLoading.value = false;
        selectedLimitlessDeck.value = null;
        selectedLimitlessEntry.value = entry;
        selectedLimitlessCombo.value = null;
        limitlessImportMissing.value = [];

        try {
            const res = await fetch(`/api/limitless-decks/${encodeURIComponent(deckId)}`);
            const data = await res.json();
            if (seq !== limitlessDeckSeq) return;
            if (data.success) {
                if (entry && data.deck) {
                    data.deck = {
                        ...data.deck,
                        entry_id: entry.entry_id || data.deck.entry_id,
                        player_name: entry.player_name || data.deck.player_name,
                        placement: entry.placement || data.deck.placement,
                    };
                }
                if (!data.cards) data.cards = { tw: {}, jp: {}, en: {} };
                selectedLimitlessDeck.value = data;
                const available = data.available || {};
                const nextMode = (available.tw && available.tw.normal) || (available.jp && available.jp.normal) || (available.en && available.en.normal)
                    ? "normal"
                    : ((available.tw && available.tw.bling) || (available.jp && available.jp.bling) || (available.en && available.en.bling) ? "bling" : "normal");
                const nextLang = available.tw && available.tw[nextMode]
                    ? "tw"
                    : (available.jp && available.jp[nextMode] ? "jp" : "en");
                limitlessMode.value = nextMode;
                limitlessLang.value = nextLang;
                // 手機版自動切到「牌表」頁（桌面三欄無影響）
                limitlessMobileTab.value = "detail";
                await loadLimitlessCards();
                if (seq !== limitlessDeckSeq) return;
                const comboSeq = ++limitlessComboSeq;
                try {
                    const comboRes = await fetch(`/api/limitless-decks/${encodeURIComponent(deckId)}/combo`);
                    const comboData = await comboRes.json();
                    if (comboSeq !== limitlessComboSeq || seq !== limitlessDeckSeq) return;
                    if (!selectedLimitlessDeck.value || !selectedLimitlessDeck.value.deck || selectedLimitlessDeck.value.deck.deck_id !== deckId) return;
                    if (comboData.success && comboData.combo) {
                        selectedLimitlessCombo.value = comboData.combo;
                        selectedLimitlessDeck.value.deck.combo_label_zh = comboData.combo.label_zh;
                        selectedLimitlessDeck.value.deck.combo_label = comboData.combo.label;
                        selectedLimitlessDeck.value.deck.combo_key = comboData.combo.combo_key;
                    }
                } catch (comboErr) {
                    console.error(comboErr);
                }
            } else {
                alert(data.error || "Limitless deck not found");
            }
        } catch (e) {
            if (seq !== limitlessDeckSeq) return;
            console.error(e);
            alert("Limitless deck load failed");
        } finally {
            if (seq === limitlessDeckSeq) limitlessDetailLoading.value = false;
        }
    };

    const closeLimitlessDeckDetail = () => {
        limitlessDeckSeq += 1;
        limitlessCardsSeq += 1;
        limitlessComboSeq += 1;
        selectedLimitlessDeck.value = null;
        selectedLimitlessEntry.value = null;
    };

    const setLimitlessMobileTab = (tab) => {
        if (["field", "tournaments", "decks", "detail"].includes(tab)) limitlessMobileTab.value = tab;
    };

    const loadLimitlessCards = async () => {
        const detail = selectedLimitlessDeck.value;
        if (!detail || !detail.deck) return;
        const deckId = detail.deck.deck_id;
        const lang = limitlessLang.value;
        const mode = limitlessMode.value;
        if (!detail.cards) detail.cards = { tw: {}, jp: {}, en: {} };
        if (!detail.cards[lang]) detail.cards[lang] = {};
        if (detail.cards[lang][mode]) return;

        const seq = ++limitlessCardsSeq;
        limitlessCardsLoading.value = true;
        try {
            const params = new URLSearchParams({ language: lang, mode });
            const res = await fetch(`/api/limitless-decks/${encodeURIComponent(deckId)}/cards?${params.toString()}`);
            const data = await res.json();
            if (seq !== limitlessCardsSeq) return;
            if (selectedLimitlessDeck.value !== detail || !detail.deck || detail.deck.deck_id !== deckId) return;
            if (data.success) {
                if (!detail.cards[lang]) detail.cards[lang] = {};
                detail.cards[lang][mode] = data.cards || [];
            }
        } catch (e) {
            console.error(e);
        } finally {
            if (seq === limitlessCardsSeq) limitlessCardsLoading.value = false;
        }
    };

    const setLimitlessLang = async (lang) => {
        limitlessLang.value = lang;
        await loadLimitlessCards();
    };

    const setLimitlessMode = async (mode) => {
        limitlessMode.value = mode;
        await loadLimitlessCards();
    };

    Vue.watch([limitlessLang, limitlessMode], () => {
        loadLimitlessCards();
    });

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

    const importLimitlessDeck = async () => {
        const detail = selectedLimitlessDeck.value;
        if (!detail || !detail.deck || limitlessImporting.value) return;
        const mode = limitlessMode.value;
        if (!isLimitlessModeAvailable(mode)) {
            alert("目前所選版本的牌表尚未同步，無法匯入");
            return;
        }
        const entry = selectedLimitlessEntry.value;
        const frozen = {
            deckId: detail.deck.deck_id,
            entryId: (entry && entry.entry_id) || detail.deck.entry_id || null,
            mode,
            title: detail.deck.title || "LimitLess Deck",
            tournament: detail.deck.tournament_title || "",
            player: (entry && entry.player_name) || detail.deck.player_name || "",
            placement: (entry && entry.placement) || detail.deck.placement || null,
        };
        const seq = ++limitlessImportSeq;
        limitlessImporting.value = true;
        limitlessImportMissing.value = [];
        try {
            const res = await fetch(`/api/limitless-decks/${encodeURIComponent(frozen.deckId)}/import`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ language: "tw", mode: frozen.mode })
            });
            const raw = await res.text();
            if (seq !== limitlessImportSeq) return;
            let data = {};
            try {
                data = JSON.parse(raw);
            } catch (parseErr) {
                throw new Error(`導入失敗 HTTP ${res.status}`);
            }
            if (data.success) {
                const title = data.name || frozen.title;
                const missing = Array.isArray(data.missing) ? data.missing : [];
                const payload = {
                    source: "limitless",
                    title,
                    cards: data.deck || [],
                    meta: {
                        deck_id: frozen.deckId,
                        entry_id: frozen.entryId,
                        mode: frozen.mode,
                        tournament: frozen.tournament,
                        player: frozen.player,
                        placement: frozen.placement,
                        missing_cards: missing.map(normalizeMissingImportCard),
                    },
                };
                limitlessImportMissing.value = missing;
                if (missing.length) {
                    openImportMissingNotice({
                        source: "limitless",
                        title,
                        importedCount: data.imported_count || (data.deck || []).length,
                        missing,
                        pendingConfirm: true,
                        onConfirm: () => {
                            openDeckInTab(payload, "匯入 LimitLess 牌組");
                            showLimitlessDeckLibrary.value = false;
                        },
                    });
                } else {
                    openDeckInTab(payload, "匯入 LimitLess 牌組");
                    showLimitlessDeckLibrary.value = false;
                }
            } else {
                alert(data.error || "Limitless deck import failed");
            }
        } catch (e) {
            if (seq !== limitlessImportSeq) return;
            console.error(e);
            alert("Limitless deck import request failed");
        } finally {
            if (seq === limitlessImportSeq) limitlessImporting.value = false;
        }
    };

    const openImportModal = () => {
        importText.value = "";
        conflictQueue.value = [];
        notFoundList.value = [];
        importBuffer.value = [];
        importIntoNewTab.value = true;
        showImportModal.value = true;
    };

    const addImportedTextCard = (card) => {
        if (importIntoNewTab.value) {
            importBuffer.value.push({ ...card });
            return true;
        }
        return addToDeck(card);
    };

    const finishTextImport = () => {
        if (importIntoNewTab.value && importBuffer.value.length) {
            const title = `文字匯入 ${new Date().toLocaleDateString("zh-TW")}`;
            openDeckInTab({
                source: "scratch",
                title,
                cards: importBuffer.value,
                meta: { source: "text-import" }
            }, "文字匯入牌組");
        } else if (workspaceAPI && typeof workspaceAPI.markTimelineAction === "function") {
            workspaceAPI.markTimelineAction("文字匯入牌組");
        }
        importBuffer.value = [];
        showImportModal.value = false;
    };

    const startImport = async () => {
        if (!importText.value.trim()) return;
        isImporting.value = true;
        conflictQueue.value = [];
        notFoundList.value = [];
        importBuffer.value = [];
        const lines = importText.value.split("\n").filter(line => line.trim() !== "");
        for (let i = 0; i < lines.length; i++) {
            const line = lines[i].trim();
            importStatus.value = `搜尋: ${line}`;
            const match = line.match(/^(.+?)(?:\s+\(([a-zA-Z0-9_-]+)\))?\s+(\d+)(?:\s*張?)?$/) || [null, line, null, "1"];
            const name = match[1].trim();
            const id = match[2] ? match[2].trim() : null;
            const count = parseInt(match[3]);

            try {
                let results = [];
                if (id) {
                    const resId = await fetch(`/api/search?q=${encodeURIComponent(id)}`);
                    results = await resId.json();
                }
                if (results.length === 0) {
                    const resName = await fetch(`/api/search?q=${encodeURIComponent(name)}`);
                    results = await resName.json();
                }
                if (results.length === 0) {
                    notFoundList.value.push(name);
                } else if (results.length === 1) {
                    for (let c = 0; c < count; c++) addImportedTextCard(results[0]);
                } else {
                    if (id) {
                        const exactMatch = results.find(c => c.image_file && c.image_file.includes(id));
                        if (exactMatch) {
                            for (let c = 0; c < count; c++) addImportedTextCard(exactMatch);
                            continue;
                        }
                    }
                    conflictQueue.value.push({ name, count, matches: results });
                }
            } catch (e) {
                notFoundList.value.push(`${name} (error)`);
            }
            await new Promise(r => setTimeout(r, 20));
        }
        isImporting.value = false;
        if (conflictQueue.value.length === 0) finishTextImport();
    };

    const resolveConflict = (item, card) => {
        for (let i = 0; i < item.count; i++) addImportedTextCard(card);
        conflictQueue.value.shift();
        if (conflictQueue.value.length === 0) finishTextImport();
    };

    const skipConflict = () => {
        conflictQueue.value.shift();
        if (conflictQueue.value.length === 0) finishTextImport();
    };

    const openExportModal = () => {
        regenerateExportText();
        showExportModal.value = true;
    };

    const regenerateExportText = () => {
        const counts = {};
        deck.value.forEach(c => {
            const id = c.image_file ? c.image_file.replace(/\.[^/.]+$/, "") : "";
            const key = exportWithId.value ? `${c.name} (${id})` : c.name;
            counts[key] = (counts[key] || 0) + 1;
        });
        exportTextContent.value = Object.entries(counts).map(([k, v]) => `${k} ${v}張`).join("\n");
    };

    const copyExportText = () => navigator.clipboard.writeText(exportTextContent.value).then(() => alert("已複製"));

    const openSaveModal = () => {
        if (deck.value.length === 0) return alert("牌組是空的");
        saveDeckName.value = currentDeckName.value || saveDeckName.value || "新牌組";
        showSaveModal.value = true;
    };

    const submitSaveDeck = async () => {
        if (!saveDeckName.value.trim()) return alert("請輸入牌組名稱");
        isSaving.value = true;
        try {
            const res = await fetch("/api/deck/save", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ name: saveDeckName.value, deck: deck.value, is_public: saveIsPublic.value })
            });
            const data = await res.json();
            if (data.success) {
                currentDeckName.value = saveDeckName.value;
                savedDeckId.value = data.id;
                shareUrl.value = `${window.location.origin}/card/${data.id}`;
                showSaveModal.value = false;
                showShareModal.value = true;
            } else {
                alert("儲存失敗: " + data.error);
            }
        } catch (e) {
            alert("連線失敗");
        } finally {
            isSaving.value = false;
        }
    };

    const copyShareLink = () => navigator.clipboard.writeText(shareUrl.value).then(() => alert("已複製"));

    const openDeckLibrary = async () => {
        showDeckLibrary.value = true;
        publicDeckSearchQuery.value = "";
        await searchPublicDecks();
    };

    const searchPublicDecks = async () => {
        publicDecksLoading.value = true;
        try {
            const q = encodeURIComponent(publicDeckSearchQuery.value.trim());
            const res = await fetch(`/api/decks/public?q=${q}`);
            publicDecks.value = await res.json();
        } catch (e) {
            console.error(e);
        } finally {
            publicDecksLoading.value = false;
        }
    };

    const loadPublicDeck = async (id, loadCallback = null) => {
        try {
            const res = await fetch(`/api/deck/${id}`);
            const data = await res.json();
            if (data.success) {
                if (loadCallback) {
                    loadCallback(data.deck, data.name);
                } else {
                    openDeckInTab({
                        source: "public",
                        title: data.name || "公開牌組",
                        cards: data.deck || [],
                        meta: { deck_id: id }
                    }, "載入公開牌組");
                }
                showDeckLibrary.value = false;
            } else {
                alert(data.error || "牌組載入失敗");
            }
        } catch (e) {
            alert("牌組載入失敗");
        }
    };

    const openPrintModal = () => {
        if (deck.value.length === 0) return alert("牌組是空的");
        showPrintModal.value = true;
    };

    const generateDeckImage = async (format) => {
        generating.value = true;
        const isA4 = format === "A4";
        const cardsPerPage = isA4 ? 9 : 18;
        const cols = isA4 ? 3 : 6;
        const totalCards = deck.value.length;
        const pages = Math.ceil(totalCards / cardsPerPage);
        totalGenPages.value = pages;

        const loadedResults = await Promise.all(deck.value.map((c, i) => new Promise(res => {
            const img = new Image();
            img.crossOrigin = "Anonymous";
            img.onload = () => res({ img, i, status: "ok" });
            img.onerror = () => res({ img: null, i, status: "error" });
            img.src = c.image_url;
        })));

        const validImg = loadedResults.find(r => r.img);
        let cardW = 734;
        let cardH = 1024;
        if (validImg && validImg.img.naturalWidth > 100) {
            cardW = validImg.img.naturalWidth;
            cardH = validImg.img.naturalHeight;
        }

        for (let p = 0; p < pages; p++) {
            currentGenPage.value = p + 1;
            const canvas = document.createElement("canvas");
            const ctx = canvas.getContext("2d");
            const pageCardsCount = Math.min(cardsPerPage, totalCards - p * cardsPerPage);
            canvas.width = cardW * cols;
            canvas.height = cardH * 3;
            ctx.fillStyle = "#ffffff";
            ctx.fillRect(0, 0, canvas.width, canvas.height);
            for (let i = 0; i < pageCardsCount; i++) {
                const globalIdx = p * cardsPerPage + i;
                const item = loadedResults[globalIdx];
                if (item && item.img) {
                    const col = i % cols;
                    const row = Math.floor(i / cols);
                    ctx.drawImage(item.img, col * cardW, row * cardH, cardW, cardH);
                }
            }
            const link = document.createElement("a");
            const pageSuffix = pages > 1 ? `_page_${p + 1}` : "";
            link.download = `deck_${format}${pageSuffix}.png`;
            link.href = canvas.toDataURL("image/png");
            link.click();
            await new Promise(r => setTimeout(r, 800));
        }
        generating.value = false;
        showPrintModal.value = false;
    };

    const openJpDeckLibrary = async () => {
        showJpDeckLibrary.value = true;
        await searchJpDecks(jpDeckPage.value || 1);
    };

    const searchJpDecks = async (page = 1) => {
        const seq = ++jpListSeq;
        jpDecksLoading.value = true;
        try {
            const q = encodeURIComponent(jpDeckSearchQuery.value.trim());
            const sort = jpDeckSortMode.value;
            const res = await fetch(`/api/decks/japanese/list?q=${q}&page=${page}&sort=${sort}`);
            const data = await res.json();
            if (seq !== jpListSeq) return;
            if (data.success) {
                jpDecks.value = data.decks || [];
                jpDeckPage.value = data.page || 1;
                jpDeckTotalPages.value = data.pages || 1;
                jpSuggestion.value = data.suggestion || null;
            }
        } catch (e) {
            console.error(e);
        } finally {
            if (seq === jpListSeq) jpDecksLoading.value = false;
        }
    };

    const loadJpDeck = async (code) => {
        const seq = ++jpLoadSeq;
        jpDecksLoading.value = true;
        try {
            const res = await fetch(`/api/decks/japanese/${encodeURIComponent(code)}`);
            const data = await res.json();
            if (seq !== jpLoadSeq) return;
            if (data.success) {
                const title = data.name || `日本牌組 ${code}`;
                const missing = Array.isArray(data.missing_cards) ? data.missing_cards : [];
                const payload = {
                    source: "japanese",
                    title,
                    cards: data.deck || [],
                    meta: {
                        code,
                        missing_cards: missing.map(normalizeMissingImportCard),
                    },
                };
                jpImportMissing.value = missing;
                if (missing.length) {
                    openImportMissingNotice({
                        source: "japanese",
                        title,
                        importedCount: data.imported_count || (data.deck || []).length,
                        missing,
                        pendingConfirm: true,
                        onConfirm: () => {
                            openDeckInTab(payload, "匯入日本牌組");
                            showJpDeckLibrary.value = false;
                        },
                    });
                } else {
                    openDeckInTab(payload, "匯入日本牌組");
                    showJpDeckLibrary.value = false;
                }
            } else {
                alert("載入失敗: " + data.error);
            }
        } catch (e) {
            if (seq !== jpLoadSeq) return;
            console.error(e);
            alert("連線失敗");
        } finally {
            if (seq === jpLoadSeq) jpDecksLoading.value = false;
        }
    };

    const openLiveModal = async () => {
        if (deck.value.length === 0) return alert("牌組是空的");
        showLiveModal.value = true;
        liveDeckString.value = "";
        liveNotFound.value = [];
        isConverting.value = true;
        try {
            const res = await fetch("/api/tools/convert-live", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ deck: deck.value })
            });
            const data = await res.json();
            if (data.success) {
                liveDeckString.value = data.deck_string;
                liveNotFound.value = data.not_found || [];
            } else {
                alert("轉換失敗: " + data.error);
                showLiveModal.value = false;
            }
        } catch (e) {
            alert("連線失敗");
            showLiveModal.value = false;
        } finally {
            isConverting.value = false;
        }
    };

    const copyLiveString = () => navigator.clipboard.writeText(liveDeckString.value).then(() => alert("已複製"));
    const prevJpPage = () => { if (jpDeckPage.value > 1) searchJpDecks(jpDeckPage.value - 1); };
    const nextJpPage = () => { if (jpDeckPage.value < jpDeckTotalPages.value) searchJpDecks(jpDeckPage.value + 1); };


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
        showBriefEditor.value = true;
        briefChatLog.value = [];
        briefChatInput.value = "";
        editingBrief.value = { combo_key: comboKey, label_zh: fallback.label_zh || comboKey };
        fillBriefDraft(editingBrief.value);
        try {
            const res = await fetch(`/api/limitless-meta/briefs/${encodeURIComponent(comboKey)}`);
            const data = await res.json();
            if (data.success && data.brief) {
                editingBrief.value = data.brief;
                fillBriefDraft(data.brief);
            }
        } catch (e) {
            console.error(e);
        }
    };

    const closeBriefEditor = () => {
        showBriefEditor.value = false;
        editingBrief.value = null;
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
        if (!editingBrief.value || briefSaving.value) return;
        briefSaving.value = true;
        try {
            const res = await fetch(`/api/admin/limitless-meta/briefs/${encodeURIComponent(editingBrief.value.combo_key)}`, {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    label_zh: briefDraft.value.label_zh,
                    analysis: analysisFromDraft(),
                    note: "manual edit",
                }),
            });
            const data = await res.json();
            if (!data.success) return alert(data.error || "儲存失敗");
            editingBrief.value = data.brief;
            fillBriefDraft(data.brief);
            await loadLimitlessField();
            alert("已儲存分析");
        } catch (e) {
            alert("儲存失敗");
        } finally {
            briefSaving.value = false;
        }
    };

    const annotateOpenBrief = async () => {
        if (!editingBrief.value || briefRevising.value) return;
        const comboKey = editingBrief.value.combo_key;
        briefRevising.value = true;
        briefChatLog.value = [...briefChatLog.value, { role: "user", text: "請用目錄整理打法／優缺／斬殺線" }];
        try {
            const res = await fetch(`/api/admin/limitless-meta/briefs/${encodeURIComponent(comboKey)}/annotate`, { method: "POST" });
            const data = await res.json();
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
                const statusRes = await fetch("/api/admin/limitless-meta/annotate/status");
                const statusData = await statusRes.json();
                const status = statusData.status || {};
                pushStatusLogs(status);
                const finishedThis = status.last_key === comboKey && (!status.running || status.current !== comboKey);
                if (finishedThis && (status.last_ok || status.last_error)) {
                    if (!status.last_ok) {
                        briefChatLog.value = [...briefChatLog.value, { role: "assistant", text: status.last_error || "整理失敗", error: status.last_error || "" }];
                        return;
                    }
                    const briefRes = await fetch(`/api/limitless-meta/briefs/${encodeURIComponent(comboKey)}`);
                    const briefData = await briefRes.json();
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
            briefChatLog.value = [...briefChatLog.value, { role: "assistant", text: "整理連線失敗" }];
        } finally {
            briefRevising.value = false;
        }
    };

    const sendBriefRevision = async () => {
        if (!editingBrief.value || !briefChatInput.value.trim() || briefRevising.value) return;
        const message = briefChatInput.value.trim();
        briefChatLog.value = [...briefChatLog.value, { role: "user", text: message }];
        briefChatInput.value = "";
        briefRevising.value = true;
        try {
            const res = await fetch(`/api/admin/limitless-meta/briefs/${encodeURIComponent(editingBrief.value.combo_key)}/revise`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ message }),
            });
            const data = await res.json();
            if (!data.success) {
                briefChatLog.value = [...briefChatLog.value, { role: "assistant", text: data.error || "修正失敗" }];
                return;
            }
            editingBrief.value = data.brief;
            fillBriefDraft(data.brief);
            briefChatLog.value = [...briefChatLog.value, { role: "assistant", text: data.reply || (data.brief && data.brief.analysis && data.brief.analysis.reply) || "已更新分析，請檢查傷害線同 quirks。" }];
            await loadLimitlessField();
        } catch (e) {
            briefChatLog.value = [...briefChatLog.value, { role: "assistant", text: "連線失敗" }];
        } finally {
            briefRevising.value = false;
        }
    };

    return {
        showImportModal, importText, isImporting, importStatus, conflictQueue, notFoundList, importIntoNewTab,
        showExportModal, exportTextContent, exportWithId,
        showPrintModal, generating, currentGenPage, totalGenPages,
        showSaveModal, saveDeckName, saveIsPublic, isSaving, showShareModal, savedDeckId, shareUrl,
        showDeckLibrary, publicDecks, publicDecksLoading, publicDeckSearchQuery,
        openImportModal, startImport, resolveConflict, skipConflict,
        openExportModal, regenerateExportText, copyExportText,
        openPrintModal, generateDeckImage,
        openSaveModal, submitSaveDeck, copyShareLink,
        openDeckLibrary, searchPublicDecks, loadPublicDeck,
        showJpDeckLibrary, jpDecks, jpDecksLoading, jpDeckSearchQuery, jpDeckSortMode, jpDeckPage, jpDeckTotalPages, jpSuggestion, jpImportMissing,
        openJpDeckLibrary, searchJpDecks, loadJpDeck, prevJpPage, nextJpPage, searchTag,
        showLimitlessDeckLibrary, limitlessTournaments, limitlessTournamentsLoading,
        selectedLimitlessTournament, limitlessDecks, limitlessDecksLoading, limitlessDeckSearchQuery,
        limitlessDeckSortMode, limitlessDeckRegion, limitlessDeckFormat, limitlessDeckPage,
        limitlessDeckTotalPages, limitlessTournamentPage, limitlessTournamentTotalPages,
        selectedLimitlessDeck, selectedLimitlessEntry, limitlessDetailLoading, limitlessCardsLoading, limitlessLang,
        limitlessMode, isLimitlessModeAvailable, openLimitlessDeckLibrary, searchLimitlessDecks, openLimitlessDeck,
        searchLimitlessTournaments, openLimitlessTournament, importLimitlessDeck,
        limitlessImporting, limitlessImportMissing, importMissingNotice, closeImportMissingNotice, confirmPendingMissingImport,
        limitlessMobileTab, setLimitlessMobileTab,
        limitlessField, limitlessFieldLoading, limitlessFieldDays, loadLimitlessField,
        limitlessPieSlices, limitlessPieGradient, limitlessBriefs, selectedLimitlessCombo,
        showBriefEditor, editingBrief, briefDraft, briefSaving, briefRevising, briefChatInput, briefChatLog,
        openBriefEditor, closeBriefEditor, saveBriefEditor, sendBriefRevision, annotateOpenBrief,
        loadLimitlessCards, setLimitlessLang, setLimitlessMode,
        closeLimitlessDeckDetail, getLimitlessCards, getLimitlessSectionCards,
        getLimitlessSectionCount, getLimitlessDeckName, getLimitlessTagName,
        getLimitlessSectionName, prevLimitlessPage, nextLimitlessPage,
        showJpPreviewModal, currentJpPreviewImage, openJpPreview,
        showLiveModal, liveDeckString, liveNotFound, isConverting,
        openLiveModal, copyLiveString
    };
}
