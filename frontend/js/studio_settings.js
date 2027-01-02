// Device preferences only. The editor owns documents, history and save policy.
function useStudioSettings(ctx) {
    const { ref, reactive, computed, watch, nextTick, onMounted, onUnmounted } = Vue;
    const { auth, workspace, deckManager, sidePanelWidth, currentLang } = ctx;
    const { deckView } = deckManager;
    const keys = {
        appearance: 'ptcg.studio.appearance', language: 'ptcg.studio.language',
        view: 'ptcg.deckView', width: 'ptcg.sidePanelWidth'
    };
    const defaults = { palette: 'amber', density: 'comfy', motion: 'auto' };
    const choices = { palette: ['blue', 'amber'], density: ['comfy', 'compact'], motion: ['auto', 'reduced'] };
    const tabs = [
        { id: 'appearance', label: '外觀', icon: 'palette' },
        { id: 'editor', label: '編輯與牌庫', icon: 'tune' },
        { id: 'account', label: '帳戶', icon: 'account_circle' }
    ];
    const showStudioSettings = ref(false);
    const settingsPanel = ref(null);
    const section = ref('appearance');
    const confirming = ref(false);
    const appearance = reactive({ ...defaults });
    const saved = ref('');
    const failed = reactive(new Set());
    const invalid = reactive(new Set());
    const warning = computed(() => failed.size ? '未能存取瀏覽器儲存空間，部分設定只在此分頁生效。'
        : invalid.size ? '部分偏好格式不正確，已改用預設值。' : '');

    function read(part) {
        try {
            const raw = localStorage.getItem(keys[part]);
            failed.delete(part);
            return raw;
        } catch {
            failed.add(part);
            return null;
        }
    }
    function applyAppearance() {
        const { dataset } = document.documentElement;
        dataset.palette = appearance.palette;
        dataset.density = appearance.density;
        dataset.motion = appearance.motion;
        const theme = document.querySelector('meta[name="theme-color"]');
        if (theme) theme.content = appearance.palette === 'amber' ? '#1b1c1e' : '#101927';
    }
    function loadAppearance() {
        const raw = read('appearance');
        if (failed.has('appearance')) {
            applyAppearance();
            return;
        }
        let parsed;
        try { parsed = JSON.parse(raw); } catch { /* Recover each field independently. */ }
        invalid.delete('appearance');
        for (const [key, values] of Object.entries(choices)) {
            const valid = values.includes(parsed?.[key]);
            if (raw !== null && !valid) invalid.add('appearance');
            appearance[key] = valid ? parsed[key] : defaults[key];
        }
        applyAppearance();
    }
    loadAppearance();
    const language = read('language');
    if (language === 'jp' || language === 'tw') currentLang.value = language;
    else if (language !== null) invalid.add('language');

    // app.js already restores the canvas view and clamps the sidebar on load.
    // Do not copy an account, search, tab or arbitrary storage object into these values.
    function persist(part) {
        const { palette, density, motion } = appearance;
        const value = {
            appearance: JSON.stringify({ palette, density, motion }),
            language: currentLang.value === 'jp' ? 'jp' : 'tw',
            view: Object.hasOwn(deckManager.viewOptions, deckView.value) ? deckView.value : 'grid',
            width: String(sidePanelWidth.value)
        }[part];
        try {
            if (localStorage.getItem(keys[part]) !== value) localStorage.setItem(keys[part], value);
            failed.delete(part);
            invalid.delete(part);
            saved.value = '已儲存';
        } catch { failed.add(part); }
    }
    function retry() {
        for (const part of new Set([...failed, ...invalid])) persist(part);
        if (!warning.value) focusControl('[data-dismiss]');
    }
    function changeAppearance(key, value) {
        if (!Object.hasOwn(choices, key) || !choices[key].includes(value)) return;
        appearance[key] = value;
        applyAppearance();
        persist('appearance');
    }
    function resize(value) {
        if (!Number.isFinite(value)) return;
        sidePanelWidth.value = Math.min(520, Math.max(280, Math.round(value)));
        persist('width');
    }
    // The library's existing watcher handles cancellation, empty queries and search errors.
    watch(currentLang, () => persist('language'));
    // Check after the normal canvas writer (which intentionally ignores quota errors).
    watch(deckView, () => persist('view'), { flush: 'post' });
    function storageChanged(event) {
        if (event.key !== null && event.key !== keys.appearance) return;
        // Read the latest value, not a possibly queued older event. Never replay a query.
        loadAppearance();
        saved.value = '';
    }
    onMounted(() => window.addEventListener('storage', storageChanged));
    onUnmounted(() => window.removeEventListener('storage', storageChanged));

    let trigger;
    const activeTab = '[role=tab][aria-selected=true]';
    // A search retry button can disappear, and a width stepper can become
    // disabled at a boundary. Don't let the next keystroke reach the canvas.
    Vue.onUpdated(() => {
        if (showStudioSettings.value && document.activeElement === document.body) {
            settingsPanel.value?.querySelector(confirming.value ? '[data-dismiss]' : activeTab)?.focus({ preventScroll: true });
        }
    });
    function focusControl(selector) {
        nextTick(() => settingsPanel.value?.querySelector(selector)?.focus({ preventScroll: true }));
    }
    function openStudioSettings() {
        if (showStudioSettings.value) return;
        // The popover item itself disappears on open; return to its persistent trigger.
        trigger = document.querySelector('.top-actions button[aria-expanded="true"]') || document.activeElement;
        ctx.showMenu.value = auth.showUserMenu.value = false;
        section.value = 'appearance';
        confirming.value = false;
        saved.value = '';
        showStudioSettings.value = true;
        focusControl('[data-dismiss]');
    }
    function close() {
        if (!showStudioSettings.value) return;
        showStudioSettings.value = false;
        confirming.value = false;
        accountIssue.value = '';
        const target = trigger?.isConnected ? trigger : document.querySelector('.top-actions button[aria-label="更多工具"]');
        target?.focus({ preventScroll: true });
        nextTick(() => {
            if (!target?.isConnected && document.activeElement === document.body) {
                document.querySelector('.top-actions button[aria-label="更多工具"]')?.focus({ preventScroll: true });
            }
        });
        trigger = null;
    }
    function confirmReset(enabled) {
        confirming.value = enabled;
        focusControl(enabled ? '[data-dismiss]' : '[data-reset]');
    }
    function dismiss() {
        if (confirming.value) confirmReset(false);
        else close();
    }
    function reset() {
        if (!confirming.value) return;
        Object.assign(appearance, defaults);
        applyAppearance();
        sidePanelWidth.value = 344;
        deckView.value = 'grid';
        currentLang.value = 'tw';
        // Only these four keys, even when storage is partially unavailable.
        for (const part of Object.keys(keys)) persist(part);
        confirmReset(false);
        nextTick(() => { saved.value = '已還原預設'; });
    }
    function selectTab(id) {
        section.value = id;
        const content = settingsPanel.value?.querySelector('.settings-content');
        if (content) content.scrollTop = 0;
    }
    function tabKey(event) {
        const current = tabs.findIndex(tab => tab.id === section.value);
        const index = { ArrowLeft: (current + tabs.length - 1) % tabs.length,
            ArrowRight: (current + 1) % tabs.length, Home: 0, End: tabs.length - 1 }[event.key];
        if (index === undefined) return;
        event.preventDefault();
        selectTab(tabs[index].id);
        focusControl(activeTab);
    }
    // The host's initial layer list may not include preferences. Keep focus, Escape
    // and editor shortcuts local, including after switching to reset confirmation.
    function keydown(event) {
        if (event.defaultPrevented || event.isComposing) return;
        if (event.key === 'Escape') {
            event.preventDefault();
            dismiss();
        } else if (event.key === 'Tab') {
            const stops = [...settingsPanel.value.querySelectorAll('button, input')].filter(el =>
                !el.disabled && el.tabIndex >= 0 && (el.type !== 'radio' || el.checked) && el.getClientRects().length);
            const at = stops.indexOf(document.activeElement);
            if (at < 0 || (event.shiftKey ? at === 0 : at === stops.length - 1)) {
                event.preventDefault();
                stops.at(event.shiftKey ? -1 : 0)?.focus();
            }
        } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') event.preventDefault();
    }

    const pending = ref('');
    const accountIssue = ref('');
    const busy = computed(() => !auth.authGeneration.value || !!pending.value || auth.isLoading.value);
    // Account operations stay in Auth/Workspace, including leave checks, expiry,
    // confirmations, request timeouts and invalidation on an identity change.
    async function account(action) {
        if (busy.value || !showStudioSettings.value || confirming.value) return;
        accountIssue.value = '';
        const signedIn = auth.isAuthenticated.value;
        if (action === 'login' || (action === 'register' && !signedIn)) {
            close();
            auth.openAuthModal(action);
        } else if (action === 'forgot') {
            close();
            auth.openForgotModal();
        } else if (action === 'shares' && signedIn && workspace.isWorkspaceAvailable.value && !workspace.isSaving.value && !auth.authError.value) {
            close();
            workspace.openShareManagement();
        } else if (action === 'logout' && signedIn) {
            close();
            auth.openLogoutModal();
        } else if (action === 'check') {
            if (!workspace.prepareLeave()) {
                accountIssue.value = workspace.workspaceError.value;
                return;
            }
            const generation = auth.authGeneration.value;
            const previousError = workspace.workspaceError.value;
            pending.value = action;
            focusControl(activeTab);
            try {
                const ok = await auth.checkAuth();
                if (!ok && generation === auth.authGeneration.value && showStudioSettings.value &&
                    !auth.authError.value && previousError !== workspace.workspaceError.value) {
                    accountIssue.value = workspace.workspaceError.value;
                }
            } finally {
                if (generation === auth.authGeneration.value) pending.value = '';
            }
        }
    }
    watch(auth.authGeneration, () => {
        pending.value = accountIssue.value = '';
        close();
    }, { flush: 'sync' });
    // Includes an unsolicited quota/login prompt during a language change.
    watch([auth.showAuthModal, auth.showForgotModal, workspace.showSaveModal], values => {
        if (values.some(Boolean)) close();
    }, { flush: 'sync' });

    const studioSettings = reactive({ tabs, section, appearance, saved, warning, confirming, busy, pending, accountIssue,
        selectTab, tabKey, keydown, changeAppearance, resize, dismiss, confirmReset, reset, retry, account });
    return { openStudioSettings, showStudioSettings, studioSettings, settingsPanel };
}
