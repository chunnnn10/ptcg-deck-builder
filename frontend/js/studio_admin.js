// 管理中心只讀取排程摘要。工具的初始化、表單驗證及提交仍由原模組負責。
function useAdminCenter(ctx) {
    const { ref, computed, watch, nextTick } = Vue;
    const { auth, adminFunction: admin, cardManager, ioManager, workspace, deckManager } = ctx;
    // The source tabs own their own polling and discard all state on close.
    // The centre must be able to load independently without opening either tab.
    const overview = Vue.reactive({loading:false, snapshot:null, error:''});
    let read;
    const deniedGeneration = ref(null);
    const allowed = computed(() => {
        const user = auth.user.value;
        return user?.id != null && user.is_admin === true && (!user.role || user.role === 'admin') &&
            !workspace.sessionExpired.value && deniedGeneration.value !== auth.authGeneration.value;
    });
    const sections = [
        { id: 'home', icon: 'space_dashboard', title: '總覽' },
        { id: 'sources', icon: 'sync', title: '來源與任務', tools: ['cards', 'shop', 'limitless'] },
        { id: 'review', icon: 'fact_check', title: '資料覆核', tools: ['health', 'add'] },
        { id: 'content', icon: 'share', title: '內容與分享', tools: ['shares', 'meta'] },
        { id: 'accounts', icon: 'manage_accounts', title: '帳戶與設定', tools: ['users', 'rules'] },
        { id: 'advanced', icon: 'tune', title: '進階工具', tools: ['jp', 'roles'] }
    ];
    // A fixed allow-list, never dispatch a method name supplied by a job or a URL.
    const tools = {
        cards: { title: '中文卡更新', icon: 'style', hint: '讀取香港、台灣官方系列，選擇要更新的卡包。',
            open: () => admin.openUpdateModal() },
        shop: { title: 'Shop 牌組匯入', icon: 'storefront', hint: '查閱奶爸日本及國際牌組的日更、補漏和卡牌對照。',
            open: () => admin.openDeckAdmin() },
        limitless: { title: 'Limitless 賽事牌組', icon: 'emoji_events', hint: '查閱全球賽事及日本城市聯賽，補回牌表或重新對卡。',
            open: () => admin.openLimitlessAdmin() },
        health: { title: '資料健康與對卡', icon: 'monitor_heart', hint: '查看健康報告、覆核自動對卡紀錄及查閱臨時卡。',
            open: () => admin.openDataHealthModal() },
        add: { title: '新增卡片', icon: 'add_photo_alternate', hint: '建立未發售卡、臨時卡，或為現有卡片新增異圖及再版。',
            open: () => cardManager.openAddCardModal() },
        shares: { title: '查閱分享牌組', icon: 'public', hint: '預設只列出公開牌組，可按名稱或分享碼搜尋。',
            open() {
                admin.deckManagerShowAll.value = false;
                return admin.openDeckManager();
            } },
        meta: { title: 'Limitless Meta 簡報', icon: 'pie_chart', hint: '在賽事庫查看環境分佈，選擇牌組組合查閱簡報。',
            open() {
                const request = ioManager.openLimitlessDeckLibrary();
                ioManager.setLimitlessMobileTab('field');
                return request;
            } },
        users: { title: '管理用戶', icon: 'group', hint: '載入用戶名單，處理帳戶驗證、管理員及 AI 使用權限。',
            open: () => admin.openAdminPanel() },
        rules: { title: '賽季與賽制設定', icon: 'event', hint: '查看及設定標準賽制適用的卡牌標記。',
            open: () => admin.openRegulationModal() },
        jp: { title: '日本卡更新 · Limitless JP', icon: 'collections', hint: '讀取第三方日文單卡系列。此工具不會更新日本官方卡庫。',
            open: () => admin.openJPUpdateModal() },
        roles: { title: '卡牌效果標籤與 AI 設定', icon: 'sell', hint: '先載入標籤覆核清單。AI 設定須另行開啟。啟動標註可能產生費用。',
            open() {
                // The existing roles tab needs the common shell, not the Shop initializer.
                admin.openCardRolesTab();
            } }
    };
    const labels = Object.fromEntries(Object.entries(tools).map(([id, { title, hint, icon }]) => [id, { title, hint, icon }]));
    const pipelines = {
        card_db: ['cards', '官方卡庫'],
        'jp_decks.daily': ['shop', 'Shop 日更'],
        'jp_decks.history': ['shop', 'Shop 補漏'],
        'jp_decks.gap_fill': ['shop', 'Shop 補漏'],
        limitless: ['limitless', 'Limitless 日更'],
        'limitless.history': ['limitless', 'Limitless 補漏']
    };
    const unknown = '未知';
    const text = value => typeof value === 'string' && value.trim() ? value.trim() : '';
    const count = value => Number.isSafeInteger(value) && value >= 0 ? value : unknown;
    const stamp = value => text(value).replace(/^(\d{4}-\d\d-\d\d)T(?=\d\d:)/, '$1 ') || unknown;
    const showAdminCenter = ref(false);
    const adminCenterDialog = ref(null);
    const section = ref(sections[0]);
    const menu = ref(false);
    const expanded = ref('');
    const slow = ref(false);
    const failure = ref(false);
    const toolError = ref('');
    const lastAsOf = ref('');
    const snapshot = computed(() => !failure.value && showAdminCenter.value ? overview.snapshot : null);
    const home = computed(() => section.value.id === 'home');
    const withStatus = computed(() => home.value || section.value.id === 'sources');

    function describeJob(job) {
        const [tool, name] = Object.hasOwn(pipelines, job.pipeline) ? pipelines[job.pipeline] : [null, '其他任務'];
        const state = text(job.status);
        const blocked = state === 'blocked' || !!text(job.blocked_by);
        const label = blocked ? '受阻' : Object.hasOwn(admin.pipelineStates, state) ? admin.pipelineStates[state] : unknown;
        const issue = blocked || ['partial', 'failed', 'cancelled'].includes(state) || job.error || job.retry_at ||
            count(job.failed) > 0 || count(job.pending) > 0;
        const active = ['queued', 'running', 'cancelling'].includes(state);
        const success = ['succeeded', 'no_change'].includes(state);
        const done = success && job.planned_count !== 0;
        const tone = issue ? 'attention' : active ? 'active' : done ? 'complete' : 'neutral';
        // Don't echo exception text, raw logs, unknown holder ids or upstream URLs.
        let note = '';
        if (blocked) note = job.blocked_by === 'card_db' ? '等候官方卡庫放行' : '派工受阻，原因待查';
        else if (success && job.planned_count === 0) note = '本批沒有計劃處理的項目';
        else if (count(job.failed) > 0) note = `失敗或隔離 ${job.failed} 項`;
        else if (count(job.pending) > 0) note = `待處理 ${job.pending} 項`;
        else if (job.error || state === 'failed') note = '請到來源工具核對錯誤';
        else if (state === 'waiting') note = '尚未派工，來源狀態待查';
        const retry = text(job.retry_at) ? `預計重試 ${stamp(job.retry_at)}` : '';
        const details = [note, retry].filter(Boolean);
        return {
            key: job.pipeline, tool, name, tone, label, needsAttention: !!issue || (!done && state !== 'disabled'),
            details: details.length ? details : [`最近嘗試 ${stamp(job.last_attempt)}`],
            success: stamp(job.last_success), attempt: stamp(job.last_attempt),
            id: text(job.run_id), tries: count(job.attempt),
            metrics: { '寫入': count(job.changed), '無變動': count(job.unchanged),
                '失敗或隔離': count(job.failed), '待處理': count(job.pending) }
        };
    }
    const jobs = computed(() => {
        const rows = snapshot.value?.jobs;
        return Array.isArray(rows) ? rows.filter(row => text(row?.pipeline)).map(describeJob) : [];
    });
    const schedule = computed(() => {
        const snapshotJobs = snapshot.value?.jobs || [];
        function enabled(keys) {
            const flags = keys.map(key => snapshotJobs.find(j => j.pipeline === key)?.enabled);
            return flags.includes(true) ? true : flags.every(flag => flag === false) ? false : null;
        }
        return { daily: enabled(['card_db', 'jp_decks.daily', 'limitless']),
            history: enabled(['jp_decks.history', 'limitless.history']) };
    });
    const displayedJobs = computed(() => home.value ? jobs.value.filter(j => j.needsAttention) : jobs.value);
    const sources = computed(() => {
        const s = snapshot.value, dates = s?.dates;
        const cards = jobs.value.find(job => job.key === 'card_db');
        return [
            { tool: 'cards', name: '官方卡庫', job: cards, detail: '香港、台灣及日本 · 開啟中文卡更新',
                metric: '最近成功', value: cards?.success || unknown },
            { tool: 'shop', name: 'Shop · 奶爸', job: jobs.value.find(j => j.key === 'jp_decks.daily'),
                detail: `牌組日期　日本 ${stamp(dates?.shop_jp)} · 國際 ${stamp(dates?.shop_en)}`,
                metric: '待補詳情', value: count(s?.shop_backlog) },
            { tool: 'limitless', name: 'Limitless', job: jobs.value.find(j => j.key === 'limitless'),
                detail: `賽事日期　日本 ${stamp(dates?.limitless_jp)} · 全球 ${stamp(dates?.limitless_global)}`,
                metric: '已記錄缺口', value: count(s?.limitless_snapshot_gaps) }
        ];
    });

    let session = 0, slowTimer, permissionCheck;
    let trigger, returnTo, tool = '';
    const current = ticket => ticket === session && showAdminCenter.value && allowed.value;
    const adminLayers = [admin.showUpdateModal, admin.showJPUpdateModal, admin.showDeckAdmin, admin.showAdminPanel,
        admin.showRegulationModal, admin.showEditUserModal, admin.showDeckManager, admin.showDataHealthModal,
        cardManager.showAddCardModal];
    const childVisible = computed(() => adminLayers.some(layer => layer.value) ||
        ioManager.showLimitlessDeckLibrary.value);

    function stopRead() {
        clearTimeout(slowTimer);
        slow.value = overview.loading = false;
        read?.abort();
        read = null;
    }
    async function refresh() {
        if (!current(session) || overview.loading) return;
        permissionCheck?.abort();
        const ticket = session, request = read = new AbortController();
        const live = () => read === request && current(ticket);
        overview.loading = true;
        slowTimer = setTimeout(() => { if (live()) slow.value = true; }, 4000);
        const timer = setTimeout(() => request.abort(), 18000);
        try {
            const response = await fetch('/api/admin/auto-update/overview', {cache:'no-store',signal:request.signal});
            if (!live()) return;
            if ([401,403].includes(response.status)) {
                deniedGeneration.value = auth.authGeneration.value;
                return denied();
            }
            const data = response.ok && await response.json();
            if (!live()) return;
            const s = data?.overview;
            if (request.signal.aborted || data?.success !== true || !s || typeof s !== 'object' || Array.isArray(s)) throw new Error();
            overview.snapshot = { ...s, dates: s.dates || {}, jobs: Array.isArray(s.jobs) ? s.jobs.filter(row => text(row?.pipeline)) : [] };
            failure.value = false;
            const zone = s.zone === 'Asia/Hong_Kong' ? '香港時間' : text(s.zone) || '時區未知';
            lastAsOf.value = text(s.as_of) ? `${stamp(s.as_of)} · ${zone}` : '';
        } catch {
            if (live()) {
                failure.value = true;
                overview.snapshot = null;
                recheckPermission(ticket);
            }
        } finally {
            clearTimeout(timer);
            if (read === request) stopRead();
        }
    }
    function denied() {
        leave();
        ctx.announce('未能確認管理員權限，請重新登入。');
    }
    // On a transient error, recheck only our own identity;
    // never call checkAuth() here, which would replace the active editor session.
    async function recheckPermission(ticket) {
        permissionCheck?.abort();
        const check = permissionCheck = new AbortController();
        const timeout = setTimeout(() => check.abort(), 10000);
        try {
            const response = await fetch('/api/auth/user', { cache: 'no-store', signal: check.signal });
            const data = response.ok ? await response.json() : null;
            if (!current(ticket) || check.signal.aborted) return;
            if ([401, 403].includes(response.status) || (response.ok && (data?.is_authenticated !== true ||
                data.user?.id !== auth.user.value.id || data.user?.is_admin !== true))) {
                deniedGeneration.value = auth.authGeneration.value;
                denied();
            }
        } catch { /* Offline: keep the summary unknown. The server still authorizes each tool. */ }
        finally { clearTimeout(timeout); }
    }
    function reveal(ticket, target) {
        // app.js tracks the existing tool refs, but its layer list is built before this
        // composable. Wait for it to pop the child; the native dialog then owns focus.
        nextTick(() => {
            const dialog = adminCenterDialog.value;
            if (!current(ticket) || tool || !dialog || dialog.open) return;
            dialog.showModal();
            if (target?.isConnected && target.getClientRects().length) target.focus({ preventScroll: true });
        });
    }
    function openAdminCenter() {
        ctx.showMenu.value = false;
        if (!allowed.value) return denied();
        if (showAdminCenter.value || childVisible.value) return;
        trigger = document.querySelector('.topbar button[aria-label="更多工具"]') || document.activeElement;
        overview.snapshot = null;
        showAdminCenter.value = true;
        document.addEventListener('keydown', keydown);
        reveal(++session);
        refresh();
    }
    function navigate(id) {
        const next = sections.find(item => item.id === id);
        if (!current(session) || tool || !next) return;
        menu.value = false;
        section.value = next;
        expanded.value = toolError.value = '';
        nextTick(() => {
            const dialog = adminCenterDialog.value;
            dialog?.querySelector('.ac-scroll')?.scrollTo(0, 0);
            dialog?.querySelector('h2')?.focus();
        });
    }
    function toggleMenu() {
        menu.value = !menu.value;
        nextTick(() => adminCenterDialog.value?.querySelector(menu.value ? 'nav [aria-current]' : '.ac-menu')?.focus());
    }
    function back() {
        if (menu.value) toggleMenu();
        else if (!home.value) navigate('home');
        else leave();
    }
    function keydown(event) {
        // A click on non-focusable dialog text can leave the body as the key target.
        if (!adminCenterDialog.value?.open) return;
        event.stopPropagation();
        if (event.isComposing || event.defaultPrevented) return;
        if (event.key === 'Escape') {
            event.preventDefault();
            back();
        } else if (event.key === 'Tab') {
            const stops = [...adminCenterDialog.value.querySelectorAll('button:not(:disabled)')].filter(el => el.getClientRects().length);
            const i = stops.indexOf(document.activeElement);
            if (i < 0 || i === (event.shiftKey ? 0 : stops.length - 1)) {
                event.preventDefault();
                stops.at(event.shiftKey ? -1 : 0)?.focus();
            }
        }
    }

    const pending = new Set();
    async function launch(id, event) {
        if (!allowed.value) return denied();
        if (!showAdminCenter.value || tool || !Object.hasOwn(tools, id)) return;
        if (pending.has(id) || (id === 'shares' && admin.deckManagerLoading.value) ||
            (id === 'users' && admin.adminUsersLoading.value) ||
            (['shop', 'limitless', 'roles'].includes(id) && (admin.aiSettingsLoading.value || admin.cardRoleListLoading.value))) {
            toolError.value = '上次讀取尚未完成，請稍後再試。';
            nextTick(() => adminCenterDialog.value?.querySelector('.ac-notice')?.focus());
            return;
        }
        const ticket = session;
        tool = id;
        pending.add(id);
        toolError.value = '';
        returnTo = event?.currentTarget || document.activeElement;
        adminCenterDialog.value.close();
        try {
            await tools[id].open();
        } catch {
            if (current(ticket) && tool === id) toolError.value = '未能開啟工具，請稍後再試。';
        } finally {
            pending.delete(id);
            if (current(ticket) && tool === id && !childVisible.value) returnFromTool();
        }
    }
    function returnFromTool() {
        tool = '';
        reveal(session, returnTo);
        returnTo = null;
    }
    watch(childVisible, visible => {
        if (!visible && tool && showAdminCenter.value) returnFromTool();
    }, { flush: 'post' });

    // Do not retain a previous private search, password, or provider configuration.
    // A list may arrive after its dialog has already been dismissed.
    function discardWhenClosed(layer, list) {
        watch([layer, list], ([visible, rows]) => {
            if (!visible && rows?.length) list.value = [];
        }, { flush: 'sync' });
    }
    discardWhenClosed(admin.showAdminPanel, admin.adminUsers);
    discardWhenClosed(admin.showDeckManager, admin.adminDecks);
    discardWhenClosed(admin.showDataHealthModal, admin.cardBindings);
    discardWhenClosed(admin.showDataHealthModal, admin.provisionalList);
    discardWhenClosed(admin.showDeckAdmin, admin.cardRoleList);
    function clearFields(form) {
        for (const key of Object.keys(form)) form[key] = '';
    }
    watch(admin.showEditUserModal, visible => { if (!visible) clearFields(admin.editUserData); }, { flush: 'sync' });
    watch([admin.showDeckAdmin, admin.aiSettingsLoading], ([visible]) => {
        if (!visible) {
            clearFields(admin.aiSettingsForm);
            admin.aiSettingsMessage.value = '';
            admin.cardRoleSelected.value.clear();
        }
    }, { flush: 'sync' });
    watch(admin.showDeckManager, visible => {
        if (!visible) {
            admin.deckManagerShowAll.value = false;
            admin.deckManagerSearch.value = '';
        }
    }, { flush: 'sync' });
    watch([admin.showAdminPanel, admin.adminUsersLoading], ([visible]) => {
        if (visible) return;
        admin.adminUserSearch.value = '';
        for (const key of Object.keys(admin.adminStats)) admin.adminStats[key] = unknown;
    });
    watch([admin.showDataHealthModal, admin.showAdminPanel, () => admin.dataHealthState.report, () => admin.dataHealthState.logs],
        ([health, users, report, logs]) => {
            if (health || users) return;
            if (report) admin.dataHealthState.report = null;
            if (logs?.length) admin.dataHealthState.logs = [];
        });
    watch(admin.showDataHealthModal, visible => {
        if (visible && (!allowed.value || (!admin.showAdminPanel.value && pending.has('users') && tool !== 'health'))) {
            admin.showDataHealthModal.value = false;
        }
    }, { flush: 'sync' });

    function leave() {
        if (!showAdminCenter.value) return;
        ++session;
        showAdminCenter.value = false;
        document.removeEventListener('keydown', keydown);
        permissionCheck?.abort();
        stopRead();
        adminCenterDialog.value?.close();
        if (tool === 'meta') ioManager.showLimitlessDeckLibrary.value = false;
        for (const layer of adminLayers) layer.value = false;
        section.value = sections[0];
        menu.value = slow.value = failure.value = false;
        overview.snapshot = null;
        overview.error = lastAsOf.value = expanded.value = toolError.value = tool = '';
        admin.customUrl.value = '';
        admin.clearIdMapping.value = false;
        const origin = trigger;
        trigger = returnTo = null;
        nextTick(() => { if (!showAdminCenter.value) origin?.focus({ preventScroll: true }); });
    }
    watch([auth.authGeneration, () => auth.user.value?.id, allowed, workspace.getSessionId, deckManager.activeDeckTabId], leave, { flush: 'sync' });
    watch(ctx.isDesktop, () => { menu.value = false; });
    Vue.onMounted(() => window.addEventListener('pagehide', leave));
    Vue.onBeforeUnmount(() => {
        window.removeEventListener('pagehide', leave);
        leave();
    });
    const adminCenter = Vue.reactive({ overview, allowed, section, sections, tools: labels, menu, home, withStatus, snapshot, slow,
        failure, lastAsOf, toolError, sources, schedule, displayedJobs, expanded, stamp, count,
        navigate, launch, toggleMenu, refresh, back, leave });
    return { openAdminCenter, showAdminCenter, adminCenterDialog, adminCenter };
}
