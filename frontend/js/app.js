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
        const sidePanelVisible = ref(true);
        const sidePanelWidth = ref(320);
        try { sidePanelWidth.value = Number(localStorage.getItem("ptcg.sidePanelWidth")) || 320; } catch { /* optional */ }
        const mobileTab = ref("deck");
        const isResizingSidePanel = ref(false);

        const clampPanelWidth = (width) => Math.max(260, Math.min(520, width));
        const workspaceVisible = computed(() => sidePanelVisible.value && activeActivity.value === "workspace");

        const openActivity = (activity) => {
            activeActivity.value = activity;
            sidePanelVisible.value = true;
            if (activity === "ai" && aiAssistant) aiAssistant.openAIPanel();
        };

        const toggleActivity = (activity) => {
            if (activeActivity.value === activity && sidePanelVisible.value) {
                sidePanelVisible.value = false;
            } else {
                openActivity(activity);
            }
        };

        const toggleWorkspace = () => toggleActivity("workspace");

        const closeSidePanel = () => {
            sidePanelVisible.value = false;
        };

        const startSidePanelResize = (event) => {
            if (!isDesktop.value) return;
            event.preventDefault();
            isResizingSidePanel.value = true;
            const startX = event.clientX;
            const startWidth = sidePanelWidth.value;
            const onMove = (moveEvent) => {
                sidePanelWidth.value = clampPanelWidth(startWidth + moveEvent.clientX - startX);
            };
            const onUp = () => {
                isResizingSidePanel.value = false;
                try { localStorage.setItem("ptcg.sidePanelWidth", String(sidePanelWidth.value)); } catch { /* optional */ }
                window.removeEventListener("mousemove", onMove);
                window.removeEventListener("mouseup", onUp);
            };
            window.addEventListener("mousemove", onMove);
            window.addEventListener("mouseup", onUp);
        };

        const cardManager = useCardManager({
            deckSession: deckManager,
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
                hasItem: () => !!workspace.currentItem.value,
                save: workspace.saveCurrentDeck,
                close: workspace.closeCurrent,
                markTimelineAction: deckManager.markTimelineAction,
                withTimelineBatch: deckManager.withTimelineBatch,
                openImportedDeckTab: deckManager.openImportedDeckTab
            }
        );

        const adminFunction = useAdminUpdate();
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

        const handleResize = () => {
            isDesktop.value = window.innerWidth >= 768;
            if (isDesktop.value) {
                mobileTab.value = "deck";
            }
        };

        watch(activeActivity, (activity) => {
            if (activity === "ai") aiAssistant.openAIPanel();
        });

        let openingWorkspace;
        onMounted(async () => {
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
            window.removeEventListener("resize", handleResize);
            window.removeEventListener("click", handleGlobalClick);
            window.removeEventListener("contextmenu", handleGlobalClick);
            window.removeEventListener("keydown", handleKeydown);
        });

        watch(auth.authGeneration, generation => {
            openingWorkspace = workspace.setAccount(auth.user.value);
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
            if (e.defaultPrevented || e.isComposing || e.altKey || !(e.ctrlKey || e.metaKey)) return;
            if (e.target?.closest?.('input, textarea, select, [contenteditable]:not([contenteditable="false"])')) return;
            if (workspace.wsModal.visible || workspace.showSaveModal.value || auth.showAuthModal.value) return;
            const key = e.key.toLowerCase();
            if (key !== "z" && key !== "y") return;
            e.preventDefault();
            if (key === "y" || e.shiftKey) deckManager.redo();
            else deckManager.undo();
        }

        return {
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
