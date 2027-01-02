// /Pokemon/public/js/app.js
const { createApp, onMounted, onUnmounted, ref, computed, watch } = Vue;

// 攔截 429 + X-Need-Login 回應（未登錄查詢配額用盡）→ 觸發登入彈窗
(function () {
    const originalFetch = window.fetch;
    window.fetch = async function (...args) {
        const response = await originalFetch.apply(this, args);
        if (response.status === 429 && response.headers && response.headers.get('X-Need-Login') === '1') {
            window.dispatchEvent(new CustomEvent('ptcg:need-login'));
        }
        return response;
    };
})();

const WorkspaceTreeNode = {
    name: "WorkspaceTreeNode",
    template: "#workspace-tree-node-template",
    delimiters: ["[[", "]]"],
    props: {
        item: { type: Object, required: true },
        depth: { type: Number, default: 0 },
        currentItem: { type: Object, default: null },
        expandedFolders: { type: Set, required: true },
        hasUnsavedChanges: { type: Boolean, default: false }
    },
    emits: ["toggle-folder", "open-deck", "context-menu", "drag-start", "drag-over", "drop"],
    setup(props, { emit }) {
        const isDragOver = ref(false);
        const isExpanded = computed(() => props.expandedFolders.has(props.item.id));

        const handleClick = () => props.item.type === "folder"
            ? emit("toggle-folder", props.item.id)
            : emit("open-deck", props.item);
        const onDragOver = (e) => {
            if (props.item.type === "folder") {
                isDragOver.value = true;
                emit("drag-over", { event: e, item: props.item });
            }
        };
        const onDragLeave = () => { isDragOver.value = false; };
        const onDrop = (e) => {
            isDragOver.value = false;
            emit("drop", { event: e, item: props.item });
        };

        return { isDragOver, isExpanded, handleClick, onDragOver, onDragLeave, onDrop };
    }
};

createApp({
    delimiters: ["[[", "]]"],
    components: {
        "workspace-tree-node": WorkspaceTreeNode
    },
    setup() {
        const auth = useAuth({ prepareLeave: () => workspace.prepareLeave() });
        const deckManager = useDeckManager();
        const currentLang = ref("tw");
        const showMenu = ref(false);

        const isDesktop = ref(window.innerWidth >= 768);
        const activeActivity = ref("workspace");
        const sidePanelVisible = ref(isDesktop.value);
        const sidePanelWidth = ref(344);
        const mobileTab = ref('deck');
        const isResizingSidePanel = ref(false);
        const tools = [
            { id: 'workspace', label: '工作區', title: 'Workspace' , icon: 'folder_open' },
            { id: 'search', label: '卡牌庫', title: 'Search', icon: 'search' },
            { id: 'ai', label: 'AI 助手', title: 'AI 對話', icon: 'auto_awesome' }
        ];
        const showShortcuts = ref(false);
        const shortcuts = { '搜尋工具': 'Ctrl / ⌘ + K', '搜尋卡牌': '/', '儲存': 'Ctrl / ⌘ + S', '復原': 'Ctrl / ⌘ + Z', '重做': 'Ctrl / ⌘ + Y',
            '關閉視窗或取消選取': 'Esc', '選取卡片': '選取 / 長按 / 空白鍵', '分頁移動': '← → / Home / End', '調整張數': '+ / −', '卡片選單': '右鍵 / Shift+F10', '快捷鍵': '?' };
        const toast = ref(null);
        let toastTimer;
        const announce = message => {
            clearTimeout(toastTimer);
            toast.value = { message, id: Date.now() };
            toastTimer = setTimeout(() => { toast.value = null; }, 2100);
        };
        const clampPanelWidth = width => Math.max(280, Math.min(520, width));
        try {
            sidePanelWidth.value = clampPanelWidth(Number(localStorage.getItem('ptcg.sidePanelWidth')) || 344);
            const view = localStorage.getItem('ptcg.deckView');
            if (Object.hasOwn(deckManager.viewOptions, view)) deckManager.deckView.value = view;
        } catch { /* Optional display preferences, no deck data. */ }
        const resizeSidePanel = delta => {
            sidePanelWidth.value = clampPanelWidth(sidePanelWidth.value + delta);
            try { localStorage.setItem('ptcg.sidePanelWidth', String(sidePanelWidth.value)); } catch { /* optional */ }
        };
        watch(deckManager.deckView, view => {
            try { localStorage.setItem('ptcg.deckView', view); } catch { /* optional */ }
            document.querySelector('.deck-scroll')?.scrollTo(0, 0);
        });
        const workspaceVisible = computed(() => sidePanelVisible.value && activeActivity.value === "workspace");

        const openActivity = (activity) => {
            activeActivity.value = activity;
            sidePanelVisible.value = true;
            mobileTab.value = activity;
            if (activity === 'ai') aiAssistant.openAIPanel();
        };

        const toggleActivity = (activity) => {
            if (activeActivity.value === activity && sidePanelVisible.value) {
                closeSidePanel();
            } else {
                openActivity(activity);
            }
        };

        const toggleWorkspace = () => toggleActivity("workspace");

        const closeSidePanel = () => {
            sidePanelVisible.value = false;
            mobileTab.value = 'deck';
        };
        const focusSearch = () => {
            openActivity('search');
            Vue.nextTick(() => document.getElementById('card-search')?.select());
        };

        const startSidePanelResize = (event) => {
            if (!isDesktop.value) return;
            event.preventDefault();
            isResizingSidePanel.value = true;
            const startX = event.clientX;
            const startWidth = document.getElementById('side-panel').offsetWidth;
            const onMove = (moveEvent) => {
                sidePanelWidth.value = clampPanelWidth(startWidth + moveEvent.clientX - startX);
            };
            const onUp = () => {
                isResizingSidePanel.value = false;
                resizeSidePanel(0);
                revealTab();
                window.removeEventListener("mousemove", onMove);
                window.removeEventListener("mouseup", onUp);
            };
            window.addEventListener("mousemove", onMove);
            window.addEventListener("mouseup", onUp);
        };

        const cardManager = useCardManager({
            deckSession: deckManager,
            openSearch: focusSearch,
            addToDeck: deckManager.addToDeck,
            removeCardInstance: deckManager.removeCardInstance,
            currentLang
        });

        const simulation = useSimulation(deckManager.deck, deckManager.isStandardMode);

        const workspace = useWorkspace(
            deckManager.deck,
            deckManager.currentDeckName,
            auth.isAuthenticated,
            {
                consumeTimelineAction: deckManager.consumeTimelineAction,
                resetHistory: deckManager.resetHistory,
                deckSession: deckManager,
                refreshPublicDecks: () => ioManager.refreshPublicDecks()
            }
        );

        const ioManager = useIOManager(
            deckManager.deck,
            deckManager.addToDeck,
            deckManager.currentDeckName,
            {
                deckSession: deckManager,
                getSessionId: workspace.getSessionId,
                getAccountId: () => auth.user.value?.id,
                hasItem: () => !!workspace.currentItem.value,
                save: workspace.saveCurrentDeck,
                close: workspace.closeCurrent,
                markTimelineAction: deckManager.markTimelineAction,
                withTimelineBatch: deckManager.withTimelineBatch,
                openImportedDeckTab: deckManager.openImportedDeckTab
            }
        );

        const adminFunction = useAdminUpdate(auth);
        const aiAssistant = useAIAssistant(
            (card, context) => cardManager.openModal(card, context),
            {
                deckSession: deckManager,
                getSessionId: workspace.getSessionId,
                getDeck: () => deckManager.deck.value,
                getDeckTabs: () => deckManager.deckTabs.value,
                getActiveDeckTabId: () => deckManager.activeDeckTabId.value,
                addToDeck: deckManager.addToDeck,
                removeCardInstance: deckManager.removeCardInstance,
                openImportedDeckTab: (payload) => deckManager.openImportedDeckTab({
                    source: "ai",
                    ...(payload || {})
                }),
                replaceDeck: (cards, name) => deckManager.openImportedDeckTab({
                    source: "ai",
                    title: name || "AI 推薦牌表",
                    cards: cards || [],
                    meta: { source: "ai" }
                }),
                markTimelineAction: deckManager.markTimelineAction,
                withTimelineBatch: deckManager.withTimelineBatch,
                hasWorkspaceItem: () => !!workspace.currentItem.value,
                getWorkspaceItemId: () => workspace.currentItem.value ? workspace.currentItem.value.id : null,
                getLanguage: () => currentLang.value
            }
        );

        const openAIPanel = () => openActivity("ai");
        const closeAIPanel = () => {
            aiAssistant.closeAIPanel();
            if (activeActivity.value === "ai") sidePanelVisible.value = false;
        };
        const toggleAIPanel = () => toggleActivity("ai");

        const handleGlobalClick = () => {
            cardManager.contextMenu.value.visible = false;
            workspace.wsContextMenu.visible = false;
            deckManager.closeDeckContextMenu();
            showMenu.value = false;
            auth.showUserMenu.value = false;
        };

        const originalHandleCardClick = deckManager.handleCardClick;
        const handleCardClick = (card) => {
            originalHandleCardClick(card, (c) => cardManager.openModal(c, "deck"));
        };

        const loadPublicDeck = (id) => ioManager.loadPublicDeck(id);
        const goHome = () => window.location.href = "/";

        const revealTab = () => {
            const tab = document.querySelector('.deck-tab.current');
            if (!tab) return;
            const strip = tab.parentElement;
            const offset = tab.getBoundingClientRect().left - strip.getBoundingClientRect().left;
            if (offset < 0) strip.scrollLeft += offset;
            else if (offset + tab.offsetWidth > strip.clientWidth) strip.scrollLeft += offset + tab.offsetWidth - strip.clientWidth;
        };
        const handleResize = () => {
            Vue.nextTick(revealTab);
            const desktop = window.innerWidth >= 768;
            if (isDesktop.value === desktop) return;
            isDesktop.value = desktop;
            if (desktop) sidePanelVisible.value = true;
            else closeSidePanel();
        };
        const openWorkspaceDeck = async item => {
            const tab = await workspace.openDeck(item);
            if (tab && !isDesktop.value && activeActivity.value === 'workspace') closeSidePanel();
        };
        // Tab selection is visual only: never write, rehydrate or replay history here.
        watch(deckManager.activeDeckTabId, () => {
            document.querySelector('.deck-scroll')?.scrollTo(0, 0);
            revealTab();
        }, { flush: 'post' });
        watch(sidePanelVisible, shown => {
            if (isDesktop.value) return revealTab();
            if (shown) return;
            // v-show hides the entire strip on mobile. Wait for the canvas to
            // regain its layout; don't move focus or change document selection.
            const selected = deckManager.activeDeckTabId.value;
            Vue.nextTick(() => requestAnimationFrame(() => {
                if (!sidePanelVisible.value && deckManager.activeDeckTabId.value === selected) revealTab();
            }));
        }, { flush: 'post' });
        watch(() => deckManager.activeDeckTab.value?.editSeq, (seq, prev) => {
            const action = deckManager.activeDeckTab.value?.lastAction;
            if (seq === prev + 1 && action && /^(更換印刷|復原：|重做：)/.test(action)) announce(action);
        });
        // Dialogs stay in their original Vue trees. Track nested layers, including the
        // Limitless editor, so Escape/Tab never operate on a covered page or dialog.
        let dialog = null;
        const triggers = new WeakMap();
        const focusables = 'button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), a[href], summary, [tabindex="0"]';
        const visible = el => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
        const layerOrder = el => el.matches('dialog[open]') ? Infinity : parseInt(getComputedStyle(el).zIndex, 10) || 0;
        function syncDialogs() {
            const layers = [...document.querySelectorAll('[data-layer]')].filter(visible);
            const top = layers.reduce((prev, el) => !prev || prev.contains(el) ||
                layerOrder(el) >= layerOrder(prev) ? el : prev, null);
            if (top === dialog) return;
            const last = dialog;
            dialog = top;
            if (last && !visible(last)) {
                const target = triggers.get(last);
                triggers.delete(last);
                if (target?.isConnected && visible(target)) {
                    target.focus({ preventScroll: true });
                    // A rotation can reflow the results while a print is open.
                    // Correct only the inner scroller and only if the original
                    // button is no longer reachable. Preserve normal scrollback.
                    const pane = target.closest('#card-results, .deck-scroll');
                    if (pane && !top && document.activeElement === target) {
                        const {top: start, bottom: end} = pane.getBoundingClientRect();
                        const rect = target.getBoundingClientRect();
                        const offset = (rect.top + rect.bottom) / 2;
                        if (offset < start || offset >= end) pane.scrollTop += offset - (start + end) / 2;
                    }
                }
            }
            if (!top) return;
            if (!triggers.has(top)) {
                // An async check can temporarily disable its own launch button
                // and move focus to body. Prefer the opener captured pre-check.
                const trigger = top.studioOpener?.isConnected ? top.studioOpener : document.activeElement;
                triggers.set(top, !trigger || trigger === document.body || top.contains(trigger)
                    ? document.getElementById('show-tools') : trigger);
            }

            const panel = top.matches('[role="dialog"]') ? top : top.querySelector('[role="dialog"]') || top;
            panel.setAttribute('role', 'dialog');
            panel.setAttribute('aria-modal', 'true');
            if (!panel.hasAttribute('aria-label') && !panel.hasAttribute('aria-labelledby')) {
                panel.setAttribute('aria-label', top.dataset.layer);
            }
            if (top.contains(document.activeElement)) return;
            panel.tabIndex = -1;
            (panel.querySelector('[autofocus]') || panel).focus({ preventScroll: true });
        }
        // Modules can mount a nested dialog without exporting a special boolean.
        // Observe only inserted / detached layers; changes to cards or text do not rescan the tree.
        const layerObserver = new MutationObserver(records => {
            if (records.some(record => record.type === 'attributes' || [...record.addedNodes, ...record.removedNodes].some(el =>
                el.nodeType === 1 && (el.hasAttribute('data-layer') || el.querySelector('[data-layer]'))))) syncDialogs();
        });
        const skipToDeck = () => {
            if (!isDesktop.value) closeSidePanel();
            Vue.nextTick(() => document.getElementById('deck-main')?.focus({preventScroll:true}));
        };

        let openingWorkspace;
        onMounted(async () => {
            layerObserver.observe(document.getElementById('app'), { childList:true, subtree:true, attributes:true, attributeFilter:['open'] });
            syncDialogs();
            window.addEventListener("resize", handleResize);
            window.addEventListener("click", handleGlobalClick);
            window.addEventListener("contextmenu", handleGlobalClick);
            window.addEventListener("keydown", handleKeydown);

            const checked = await auth.checkAuth();
            if (!checked) return;
            const match = window.location.pathname.match(/^\/card\/([A-Za-z0-9]{6})$/);
            if (match) {
                const identity = workspace.getSessionId();
                // Reopening clean tabs must not invalidate the URL import's target.
                await openingWorkspace;
                if (identity === workspace.getSessionId()) await ioManager.loadPublicDeck(match[1]);
            }
        });

        onUnmounted(() => {
            layerObserver.disconnect();
            clearTimeout(toastTimer);
            window.removeEventListener("resize", handleResize);
            window.removeEventListener("click", handleGlobalClick);
            window.removeEventListener("contextmenu", handleGlobalClick);
            window.removeEventListener("keydown", handleKeydown);
        });

        watch(auth.authGeneration, generation => {
            openingWorkspace = workspace.setAccount(auth.user.value);
            toast.value = null;
            if (generation === 1) return;
            showMenu.value = false;
            activeActivity.value = "workspace";
            // G watches the reactive getSessionId() synchronously to reset IO.
            cardManager.resetCardSession();
            cardManager.searchQuery.value = "";
            deckManager.closeDeckContextMenu();
            aiAssistant.closeAIPanel();
            aiAssistant.clearAIChat();
            simulation.showSimModal.value = false;
            simulation.mathTargets.clear();
            simulation.simResults.prizeTargets.clear();
            Object.assign(simulation.simResults, { lastHand: [], lastPrizes: [], prizeStats: [], isMulligan: false,
                stats: { totalRuns: 0, mulliganCount: 0, mulliganRate: 0, cardStats: {} } });
            for (const [name, value] of Object.entries(adminFunction)) {
                if (name.startsWith("show") && Vue.isRef(value) && typeof value.value === "boolean") value.value = false;
            }
            adminFunction.adminUsers.value = [];
            adminFunction.adminDecks.value = [];
        }, { flush: "sync" });

        function handleKeydown(e) {
            if (e.defaultPrevented || e.isComposing || e.altKey) return;
            const key = e.key.toLowerCase();
            if ((e.ctrlKey || e.metaKey) && key === 'k' && (!dialog || showMenu.value)) {
                e.preventDefault();
                if (showMenu.value) commands.closeTools();
                else commands.openTools(true);
                return;
            }
            if (dialog) {
                if (key === 'escape') {
                    e.preventDefault();
                    [...dialog.querySelectorAll('[data-dismiss]')].find(visible)?.click();
                } else if (key === 'tab') {
                    const stops = [...dialog.querySelectorAll(focusables)].filter(visible);
                    const at = stops.indexOf(document.activeElement);
                    if (at < 0 || (e.shiftKey ? at === 0 : at === stops.length - 1)) {
                        e.preventDefault();
                        stops.at(e.shiftKey ? -1 : 0)?.focus();
                    }
                }
                return;
            }
            if (key === 'escape') {
                if (auth.showUserMenu.value) {
                    handleGlobalClick();
                    document.querySelector('.top-actions .account-btn')?.focus();
                } else if (aiAssistant.aiTabPickerOpen.value) aiAssistant.aiTabPickerOpen.value = false;
                else if (showMenu.value || auth.showUserMenu.value || cardManager.contextMenu.value.visible ||
                    workspace.wsContextMenu.visible || deckManager.deckContextMenu.visible) handleGlobalClick();
                else if (e.target?.matches('input, textarea, select')) e.target.blur();
                else if (deckManager.selectedCards.value.size) deckManager.clearSelection();
                else closeSidePanel();
                return;
            }
            if (e.target?.closest?.('input, textarea, select, [contenteditable]:not([contenteditable="false"])')) return;
            if (!(e.ctrlKey || e.metaKey)) {
                if (key === '/') { e.preventDefault(); handleGlobalClick(); focusSearch(); }
                if (key === '?') showShortcuts.value = true;
                return;
            }
            if (key === 's') {
                e.preventDefault();
                document.querySelector('.save-btn')?.click();
            } else if (key === 'z' || key === 'y') {
                e.preventDefault();
                if (key === 'y' || e.shiftKey) deckManager.redo();
                else deckManager.undo();
            }
        }

        const studio = { auth, deckManager, cardManager, adminFunction, workspace, aiAssistant, ioManager,
            simulation, currentLang, sidePanelWidth, isDesktop, openActivity, closeSidePanel, announce, showMenu };
        const preferences = useStudioSettings(studio);
        const administration = useAdminCenter(studio);
        const commands = useStudioCommands({ ...studio, preferences, administration, showShortcuts, focusSearch });
        return {
            ...preferences, ...administration, ...commands, skipToDeck,
            tools, focusSearch, shortcuts, showShortcuts, openWorkspaceDeck, toast, resizeSidePanel,
            currentLang,
            ...auth,
            ...deckManager,
            ...cardManager,
            ...simulation,
            ...ioManager,
            ...adminFunction,
            ...aiAssistant,
            ...workspace,
            workspaceVisible,
            toggleWorkspace,
            openAIPanel,
            closeAIPanel,
            toggleAIPanel,
            showMenu,
            handleCardClick,
            loadPublicDeck,
            goHome,
            handleGlobalClick,
            mobileTab,
            isDesktop,
            activeActivity,
            sidePanelVisible,
            sidePanelWidth,
            isResizingSidePanel,
            openActivity,
            toggleActivity,
            closeSidePanel,
            startSidePanelResize
        };
    }
}).mount("#app");
