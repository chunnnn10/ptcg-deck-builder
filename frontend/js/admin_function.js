// /Pokemon/public/js/admin_function.js

function useAdminUpdate() {
    const { ref, reactive, computed } = Vue;

    // === 統一冪等與輪詢協調工具（P1-20 / P1-21） ===
    const pendingActions = reactive({});
    const makeIdempotencyKey = (prefix) => {
        const rand = Math.random().toString(36).slice(2, 10);
        return `${prefix}-${Date.now()}-${rand}`;
    };
    const extractRunId = (data) => {
        if (!data || typeof data !== 'object') return null;
        return data.run_id || (data.holder && data.holder.run_id) || (data.status && data.status.run_id) || null;
    };
    const parseJsonSafe = async (res) => {
        try {
            return await res.json();
        } catch {
            return {};
        }
    };
    const postIdempotent = async (url, body, prefix) => {
        const headers = { 'Idempotency-Key': makeIdempotencyKey(prefix) };
        const init = { method: 'POST', headers };
        if (body !== undefined) {
            headers['Content-Type'] = 'application/json';
            init.body = JSON.stringify(body);
        }
        const res = await fetch(url, init);
        const data = await parseJsonSafe(res);
        return { res, data };
    };
    const createPollTracker = (maxErrors = 3) => ({
        timer: null,
        seq: 0,
        errors: 0,
        maxErrors,
        clear() {
            if (this.timer) {
                clearTimeout(this.timer);
                this.timer = null;
            }
        },
        nextSeq() {
            this.seq += 1;
            return this.seq;
        },
        isCurrent(seq) {
            return seq === this.seq;
        },
        resetErrors() {
            this.errors = 0;
        },
        scheduleRetry(fn, baseMs = 2000) {
            this.errors += 1;
            if (this.errors >= this.maxErrors) {
                return false;
            }
            const delay = Math.min(baseMs * Math.pow(2, this.errors - 1), 12000);
            this.clear();
            this.timer = setTimeout(fn, delay);
            return true;
        },
    });
    
    // === 卡牌更新相關 ===
    const showUpdateModal = ref(false);
    const uiState = ref('idle'); // idle, checking, ready, unknown, updating, formatting
    const versionInfo = reactive({
        localCount: 0,
        lastUpdate: '',
        officialCount: null,
        officialPages: null,
        diff: null,
        status: 'idle',
        error: ''
    });
    const customUrl = ref("");
    
    // [新增] 擴充包與賽制選擇
    const expansionList = ref([]);
    const expansionGrouped = ref([]); // [新增] 系列分組
    const selectedExpansions = ref([]);
    const selectedRegulations = ref([1, 2]); 
    const updateJapanese = ref(false); // [新增] 日文更新開關
    const skipImages = ref(true);
    const loadingExpansions = ref(false);

    const updateState = reactive({
        running: false,
        run_id: null,
        progress: 0,
        message: '就緒',
        logs: [],
        connectionStatus: 'ok',
        lastError: ''
    });
    const updatePoll = createPollTracker(3);

    // === 用戶管理相關 ===
    const showAdminPanel = ref(false);
    const adminUsers = ref([]);
    const adminUsersLoading = ref(false);
    const adminUserSearch = ref('');
    const adminStats = reactive({
        totalUsers: 0,
        adminCount: 0,
        verifiedCount: 0,
        unverifiedCount: 0
    });

    // 過濾後的用戶列表
    const filteredAdminUsers = computed(() => {
        if (!adminUserSearch.value.trim()) return adminUsers.value;
        const query = adminUserSearch.value.toLowerCase();
        return adminUsers.value.filter(u => 
            u.username.toLowerCase().includes(query) || 
            (u.email && u.email.toLowerCase().includes(query))
        );
    });

    // 格式化日期
    const formatDate = (dateStr) => {
        if (!dateStr) return '-';
        try {
            const date = new Date(dateStr);
            return date.toLocaleDateString('zh-TW', { 
                year: 'numeric', 
                month: '2-digit', 
                day: '2-digit',
                hour: '2-digit',
                minute: '2-digit'
            });
        } catch {
            return dateStr;
        }
    };

    // === 卡牌更新功能 ===
    const pollUpdateStatus = async () => {
        updatePoll.clear();
        const seq = updatePoll.nextSeq();
        try {
            const res = await fetch('/api/crawler/status');
            if (!updatePoll.isCurrent(seq)) return;
            if (!res.ok) {
                const retry = updatePoll.scheduleRetry(pollUpdateStatus, 1500);
                if (!retry) {
                    updateState.connectionStatus = 'unknown';
                    updateState.lastError = `狀態查詢失敗 (HTTP ${res.status})`;
                }
                return;
            }
            const data = await parseJsonSafe(res);
            if (!updatePoll.isCurrent(seq)) return;
            updatePoll.resetErrors();
            updateState.connectionStatus = 'ok';
            updateState.lastError = '';
            updateState.running = !!data.running;
            if (data.run_id) updateState.run_id = data.run_id;
            updateState.progress = Number(data.progress || 0);
            updateState.message = data.message || '';
            updateState.logs = Array.isArray(data.logs) ? data.logs : [];

            if (data.running) {
                uiState.value = 'updating';
                updatePoll.timer = setTimeout(pollUpdateStatus, 1000);
            } else {
                if (uiState.value === 'updating') {
                    checkVersion();
                }
            }
        } catch (e) {
            if (!updatePoll.isCurrent(seq)) return;
            console.error("Poll error", e);
            const retry = updatePoll.scheduleRetry(pollUpdateStatus, 1500);
            if (!retry) {
                updateState.connectionStatus = 'unknown';
                updateState.lastError = '無法連線至伺服器查詢進度';
            }
        }
    };

    const fetchExpansions = async () => {
        loadingExpansions.value = true;
        try {
            const res = await fetch('/api/crawler/expansions');
            const data = await res.json();
            if (data.success) {
                // 支援新分組格式
                expansionList.value = data.expansions || [];
                expansionGrouped.value = data.grouped || [];
                // 預設選取最新的擴充包
                if (expansionList.value.length > 0 && selectedExpansions.value.length === 0) {
                    selectedExpansions.value = [expansionList.value[0].code];
                }
            }
        } catch (e) {
            console.error(e);
        } finally {
            loadingExpansions.value = false;
        }
    };

    // =========================================
    // JP 卡牌更新 (Limitless TCG)
    // =========================================
    const showJPUpdateModal = ref(false);
    const jpUpdateState = reactive({
        running: false,
        run_id: null,
        progress: 0,
        message: '就緒',
        logs: [],
        current_set: '',
        completed_sets: 0,
        total_sets: 0,
        connectionStatus: 'ok',
        lastError: ''
    });
    const jpTestSetCode = ref('SV8');
    const jpTestNumber = ref('1');
    const jpTestResult = ref(null);
    const jpExpansionList = ref([]);       // [{code, name, card_count}, ...]
    const jpSelectedExpansions = ref([]);
    const jpSelectAll = ref(false);
    const jpLoadingExpansions = ref(false);
    const jpWorkers = ref(5);
    const jpDelay = ref(0.3);
    const jpPoll = createPollTracker(3);

    const openJPUpdateModal = () => {
        showJPUpdateModal.value = true;
        jpTestResult.value = null;
        fetchJPExpansions();
        pollJPUpdateStatus();
    };

    const fetchJPExpansions = async () => {
        jpLoadingExpansions.value = true;
        try {
            const res = await fetch('/api/limitless-jp/sets');
            const data = await res.json();
            if (data.status === 'success') {
                jpExpansionList.value = data.sets || [];
            } else {
                jpExpansionList.value = [];
            }
        } catch (e) {
            console.error(e);
        } finally {
            jpLoadingExpansions.value = false;
        }
    };

    const toggleSelectAllJP = () => {
        if (jpSelectedExpansions.value.length === jpExpansionList.value.length) {
            jpSelectedExpansions.value = [];
        } else {
            jpSelectedExpansions.value = jpExpansionList.value.map(e => e.code);
        }
    };

    const startJPSingleSet = (setCode, cardCount) => {
        if (jpUpdateState.running) return;
        _startJPCrawl({ mode: 'sets', target: setCode, card_count: cardCount, workers: jpWorkers.value, delay: jpDelay.value });
    };

    const startJPSelected = () => {
        if (jpUpdateState.running) return;
        if (jpSelectedExpansions.value.length === 0) {
            alert('請至少選擇一個系列');
            return;
        }
        // 將所有已選系列一次傳給後端依序爬取
        const codes = [...jpSelectedExpansions.value];
        const cardCounts = {};
        for (const exp of jpExpansionList.value) {
            if (codes.includes(exp.code)) {
                cardCounts[exp.code] = exp.card_count;
            }
        }
        _startJPCrawl({
            mode: 'sets',
            targets: codes,
            card_counts: cardCounts,
            workers: jpWorkers.value,
            delay: jpDelay.value,
        });
    };

    const startJPAll = () => {
        if (jpUpdateState.running) return;
        if (!confirm(`確定要爬取全部 ${jpExpansionList.value.length} 個系列嗎？這可能需要數小時。`)) return;
        _startJPCrawl({ mode: 'all', workers: jpWorkers.value, delay: jpDelay.value });
    };

    const _startJPCrawl = async (body) => {
        if (pendingActions.jpCrawl || jpUpdateState.running) return;
        pendingActions.jpCrawl = true;
        try {
            const { res, data } = await postIdempotent('/api/limitless-jp/start', body, 'ljp');
            const runId = extractRunId(data);
            if (res.status === 202 || data.status === 'success' || data.success) {
                jpUpdateState.running = true;
                if (runId) jpUpdateState.run_id = runId;
                pollJPUpdateStatus();
            } else if (res.status === 409) {
                jpUpdateState.running = true;
                if (runId) jpUpdateState.run_id = runId;
                jpUpdateState.message = data.message || data.error || '已有日本卡牌更新任務執行中，已接續追蹤';
                pollJPUpdateStatus();
            } else {
                alert(data.msg || data.error || '啟動失敗');
            }
        } catch (e) {
            console.error(e);
            alert('連線錯誤');
        } finally {
            pendingActions.jpCrawl = false;
        }
    };

    const pollJPUpdateStatus = async () => {
        jpPoll.clear();
        const seq = jpPoll.nextSeq();
        try {
            const res = await fetch('/api/limitless-jp/status');
            if (!jpPoll.isCurrent(seq)) return;
            if (!res.ok) {
                const retry = jpPoll.scheduleRetry(pollJPUpdateStatus, 1500);
                if (!retry) {
                    jpUpdateState.connectionStatus = 'unknown';
                    jpUpdateState.lastError = `狀態查詢失敗 (HTTP ${res.status})`;
                }
                return;
            }
            const data = await parseJsonSafe(res);
            if (!jpPoll.isCurrent(seq)) return;
            jpPoll.resetErrors();
            jpUpdateState.connectionStatus = 'ok';
            jpUpdateState.lastError = '';
            const isRunning = Boolean(data.is_running !== undefined ? data.is_running : data.running);
            jpUpdateState.running = isRunning;
            if (data.run_id) jpUpdateState.run_id = data.run_id;
            jpUpdateState.progress = data.progress || 0;
            jpUpdateState.message = data.message || '';
            jpUpdateState.logs = (data.logs || []).map(l => typeof l === 'string' ? l : `[${l.time}] ${l.msg}`);
            jpUpdateState.current_set = data.current_set || '';
            jpUpdateState.completed_sets = data.completed_sets || 0;
            jpUpdateState.total_sets = data.total_sets || 0;

            if (isRunning) {
                jpPoll.timer = setTimeout(pollJPUpdateStatus, 1500);
            }
        } catch (e) {
            if (!jpPoll.isCurrent(seq)) return;
            console.error("JP poll error", e);
            const retry = jpPoll.scheduleRetry(pollJPUpdateStatus, 2000);
            if (!retry) {
                jpUpdateState.connectionStatus = 'unknown';
                jpUpdateState.lastError = '無法連線查詢日本卡牌更新進度';
            }
        }
    };

    const jpTestCard = async () => {
        jpTestResult.value = { loading: true };
        try {
            const res = await fetch('/api/limitless-jp/test', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ set_code: jpTestSetCode.value, number: jpTestNumber.value })
            });
            const data = await res.json();
            jpTestResult.value = data;
        } catch (e) {
            jpTestResult.value = { status: 'error', msg: '連線失敗' };
        }
    };

    const openUpdateModal = () => {
        showUpdateModal.value = true;
        uiState.value = 'idle'; 
        pollUpdateStatus();
        if(expansionList.value.length === 0) fetchExpansions();
    };

    const checkVersion = async () => {
        uiState.value = 'checking';
        versionInfo.status = 'checking';
        versionInfo.error = '';
        try {
            const res = await fetch('/api/admin/check_version');
            const data = await parseJsonSafe(res);
            if (res.ok && data.success && data.official) {
                versionInfo.localCount = data.local ? data.local.total_cards : 0;
                versionInfo.lastUpdate = data.local ? data.local.last_update : '';
                versionInfo.officialCount = data.official.total_cards;
                versionInfo.officialPages = data.official.total_pages;
                versionInfo.diff = data.official.total_cards - versionInfo.localCount;
                versionInfo.status = 'ok';
                versionInfo.error = '';
                uiState.value = 'ready';
            } else {
                versionInfo.localCount = data.local ? data.local.total_cards : versionInfo.localCount;
                versionInfo.lastUpdate = data.local ? data.local.last_update : versionInfo.lastUpdate;
                versionInfo.officialCount = null;
                versionInfo.officialPages = null;
                versionInfo.diff = null;
                versionInfo.status = 'unknown';
                versionInfo.error = data.error || `無法確認官網版本 (HTTP ${res.status})`;
                uiState.value = 'ready';
                alert("檢查失敗（狀態未知）: " + versionInfo.error);
            }
        } catch (e) {
            versionInfo.officialCount = null;
            versionInfo.officialPages = null;
            versionInfo.diff = null;
            versionInfo.status = 'unknown';
            versionInfo.error = '連線錯誤，無法確認官網版本';
            uiState.value = 'ready';
            alert("連線錯誤");
        }
    };

    const startUpdate = async () => {
        if (pendingActions.twUpdate || updateState.running) return;
        const trimmedUrl = (customUrl.value || '').trim();
        if (!trimmedUrl && selectedExpansions.value.length === 0) {
            alert('請至少選擇一個擴充包，或填寫自定義搜尋網址');
            return;
        }
        const payload = {
            target_expansion_codes: trimmedUrl ? [] : [...selectedExpansions.value],
            target_regulations: [...selectedRegulations.value],
            update_japanese: !!updateJapanese.value,
            skip_images: !!skipImages.value,
        };
        if (trimmedUrl) {
            payload.custom_url = trimmedUrl;
        }

        pendingActions.twUpdate = true;
        try {
            const { res, data } = await postIdempotent('/api/crawler/start', payload, 'tw-crawl');
            const runId = extractRunId(data);
            if (res.status === 202 || data.success) {
                uiState.value = 'updating';
                updateState.running = true;
                updateState.run_id = runId;
                updateState.progress = 0;
                pollUpdateStatus();
            } else if (res.status === 409) {
                uiState.value = 'updating';
                updateState.running = true;
                updateState.run_id = runId;
                updateState.message = data.message || data.error || '已有更新任務執行中，已接續追蹤';
                pollUpdateStatus();
            } else {
                alert(data.message || data.error || '啟動失敗');
            }
        } catch (e) {
            alert("啟動失敗: " + e.message);
        } finally {
            pendingActions.twUpdate = false;
        }
    };

    // === 用戶管理功能 ===
    const openAdminPanel = async () => {
        showAdminPanel.value = true;
        await loadAdminUsers();
        await loadDataHealth({ promptIfNeeded: true });
    };

    const loadAdminUsers = async () => {
        adminUsersLoading.value = true;
        try {
            const res = await fetch('/api/admin/users');
            const data = await res.json();
            if (data.success) {
                adminUsers.value = data.users;
                // 計算統計
                adminStats.totalUsers = data.users.length;
                adminStats.adminCount = data.users.filter(u => u.role === 'admin').length;
                adminStats.verifiedCount = data.users.filter(u => u.is_verified).length;
                adminStats.unverifiedCount = data.users.filter(u => !u.is_verified).length;
            } else {
                alert("載入失敗: " + (data.error || '權限不足'));
            }
        } catch (e) {
            alert("連線錯誤");
        } finally {
            adminUsersLoading.value = false;
        }
    };

    const filterAdminUsers = () => {
        // 已由 computed 屬性處理
    };

    const toggleUserRole = async (targetUser) => {
        const newRole = targetUser.role === 'admin' ? 'user' : 'admin';
        const action = newRole === 'admin' ? '升級為管理員' : '降級為普通用戶';
        
        if (!confirm(`確定要將 "${targetUser.username}" ${action}？`)) return;
        
        try {
            const res = await fetch('/api/admin/users/role', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ user_id: targetUser.id, role: newRole })
            });
            const data = await res.json();
            if (data.success) {
                targetUser.role = newRole;
                // 更新統計
                if (newRole === 'admin') {
                    adminStats.adminCount++;
                } else {
                    adminStats.adminCount--;
                }
                alert(`已成功將 "${targetUser.username}" ${action}`);
            } else {
                alert("操作失敗: " + data.error);
            }
        } catch (e) {
            alert("連線錯誤");
        }
    };

    const toggleAiAccess = async (targetUser) => {
        const next = !targetUser.ai_enabled;
        const action = next ? '開放 AI 助手使用權' : '停用 AI 助手使用權';
        if (!confirm(`確定要對 "${targetUser.username}" ${action}？`)) return;

        try {
            const res = await fetch(`/api/admin/users/${targetUser.id}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ ai_enabled: next })
            });
            const data = await res.json();
            if (data.success) {
                targetUser.ai_enabled = next;
                alert(`已成功對 "${targetUser.username}" ${action}`);
            } else {
                alert("操作失敗: " + data.error);
            }
        } catch (e) {
            alert("連線錯誤");
        }
    };

    const verifyUser = async (targetUser) => {
        if (!confirm(`確定要手動驗證 "${targetUser.username}" 的帳號？`)) return;
        
        try {
            const res = await fetch('/api/admin/users/verify', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ user_id: targetUser.id })
            });
            const data = await res.json();
            if (data.success) {
                targetUser.is_verified = true;
                adminStats.verifiedCount++;
                adminStats.unverifiedCount--;
                alert(`已成功驗證 "${targetUser.username}" 的帳號`);
            } else {
                alert("操作失敗: " + data.error);
            }
        } catch (e) {
            alert("連線錯誤");
        }
    };

    const deleteUser = async (targetUser) => {
        if (!confirm(`⚠️ 警告：確定要刪除用戶 "${targetUser.username}"？\n\n此操作無法撤銷！`)) return;
        if (!confirm(`再次確認：刪除 "${targetUser.username}"？`)) return;
        
        try {
            const res = await fetch('/api/admin/users/delete', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ user_id: targetUser.id })
            });
            const data = await res.json();
            if (data.success) {
                // 從列表移除
                const idx = adminUsers.value.findIndex(u => u.id === targetUser.id);
                if (idx !== -1) {
                    adminUsers.value.splice(idx, 1);
                }
                // 更新統計
                adminStats.totalUsers--;
                if (targetUser.role === 'admin') adminStats.adminCount--;
                if (targetUser.is_verified) adminStats.verifiedCount--;
                else adminStats.unverifiedCount--;
                
                alert(`已成功刪除用戶 "${targetUser.username}"`);
            } else {
                alert("無法刪除用戶: " + data.error);
            }
        } catch (e) {
            alert("發生錯誤");
        }
    };

    // === 賽季設定 ===
    const showRegulationModal = ref(false);
    const regulationMarks = ref([]);       // [{mark: 'A', is_standard: true}, ...]
    const regulationLoading = ref(false);
    const regulationSaving = ref(false);

    const standardMarks = computed(() =>
        regulationMarks.value.filter(m => m.is_standard).map(m => m.mark)
    );

    const openRegulationModal = async () => {
        showRegulationModal.value = true;
        await loadRegulationSettings();
    };

    const loadRegulationSettings = async () => {
        regulationLoading.value = true;
        try {
            const res = await fetch('/api/admin/regulation-settings');
            const data = await res.json();
            if (data.success) {
                if (data.marks.length > 0) {
                    regulationMarks.value = data.marks;
                } else {
                    // 無資料時建立 A-Z 全列表，標記預設標準
                    const defaults = data.standard_marks || ['F', 'G', 'H', 'I', 'J'];
                    regulationMarks.value = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'.split('').map(m => ({
                        mark: m,
                        is_standard: defaults.includes(m)
                    }));
                }
            }
        } catch (e) {
            console.error(e);
        } finally {
            regulationLoading.value = false;
        }
    };

    const toggleRegulationMark = (mark) => {
        const item = regulationMarks.value.find(m => m.mark === mark);
        if (item) item.is_standard = !item.is_standard;
    };

    const saveRegulationSettings = async () => {
        regulationSaving.value = true;
        try {
            const res = await fetch('/api/admin/regulation-settings', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ standard_marks: standardMarks.value })
            });
            const data = await res.json();
            if (data.success) {
                alert('賽季設定已儲存');
            } else {
                alert('儲存失敗: ' + data.error);
            }
        } catch (e) {
            alert('連線錯誤');
        } finally {
            regulationSaving.value = false;
        }
    };

    // === 編輯用戶 Modal ===
    const showEditUserModal = ref(false);
    const editUserData = reactive({
        id: '',
        username: '',
        email: '',
        password: ''
    });
    const editUserSaving = ref(false);

    // === 編輯用戶方法 ===
    const openEditUserModal = (targetUser) => {
        editUserData.id = targetUser.id;
        editUserData.username = targetUser.username;
        editUserData.email = targetUser.email || '';
        editUserData.password = '';
        showEditUserModal.value = true;
    };

    const submitEditUser = async () => {
        if (!editUserData.username.trim()) {
            alert('請輸入用戶名稱');
            return;
        }
        editUserSaving.value = true;
        try {
            const body = {
                username: editUserData.username.trim(),
                email: editUserData.email.trim()
            };
            if (editUserData.password.trim()) {
                body.password = editUserData.password.trim();
            }
            // 保留目前的 AI 助手使用權狀態（後端欄位：ai_enabled，1/0）
            const currentUser = adminUsers.value.find(u => u.id === editUserData.id);
            if (currentUser && typeof currentUser.ai_enabled !== 'undefined') {
                body.ai_enabled = currentUser.ai_enabled ? 1 : 0;
            }
            const res = await fetch(`/api/admin/users/${editUserData.id}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body)
            });
            const data = await res.json();
            if (data.success) {
                const targetUser = adminUsers.value.find(u => u.id === editUserData.id);
                if (targetUser) {
                    targetUser.username = editUserData.username.trim();
                    targetUser.email = editUserData.email.trim();
                }
                showEditUserModal.value = false;
                alert('用戶資料已更新');
            } else {
                alert('更新失敗: ' + (data.error || '未知錯誤'));
            }
        } catch (e) {
            alert('連線錯誤');
        } finally {
            editUserSaving.value = false;
        }
    };

    // === 推薦列表管理相關 ===
    const showDeckManager = ref(false);
    const adminDecks = ref([]);
    const deckManagerLoading = ref(false);
    const deckManagerSearch = ref('');
    const deckManagerShowAll = ref(false);
    
    // 編輯牌組相關
    const showEditDeckModal = ref(false);
    const editDeckData = reactive({
        id: '',
        name: '',
        is_public: false,
        count: 0
    });
    const editDeckSaving = ref(false);

    // 過濾後的牌組列表
    const filteredAdminDecks = computed(() => {
        if (!deckManagerSearch.value.trim()) return adminDecks.value;
        const query = deckManagerSearch.value.toLowerCase();
        return adminDecks.value.filter(d => 
            d.name.toLowerCase().includes(query) || 
            d.id.toLowerCase().includes(query)
        );
    });

    // 開啟推薦列表管理面板
    const openDeckManager = async () => {
        showDeckManager.value = true;
        deckManagerSearch.value = '';
        await loadAdminDecks();
    };

    // 載入牌組列表
    const loadAdminDecks = async () => {
        deckManagerLoading.value = true;
        try {
            const params = new URLSearchParams();
            if (deckManagerSearch.value.trim()) {
                params.append('q', deckManagerSearch.value.trim());
            }
            if (deckManagerShowAll.value) {
                params.append('all', 'true');
            }
            const res = await fetch(`/api/admin/decks?${params.toString()}`);
            const data = await res.json();
            if (data.success) {
                adminDecks.value = data.decks;
            } else {
                alert("載入失敗: " + (data.error || '權限不足'));
            }
        } catch (e) {
            console.error(e);
            alert("連線錯誤");
        } finally {
            deckManagerLoading.value = false;
        }
    };

    // 開啟編輯牌組彈窗
    const openEditDeckModal = (deck) => {
        editDeckData.id = deck.id;
        editDeckData.name = deck.name;
        editDeckData.is_public = deck.is_public;
        editDeckData.count = deck.count;
        showEditDeckModal.value = true;
    };

    // 儲存編輯
    const saveEditDeck = async () => {
        if (!editDeckData.name.trim()) {
            alert('請輸入牌組名稱');
            return;
        }
        editDeckSaving.value = true;
        try {
            const res = await fetch(`/api/admin/deck/${editDeckData.id}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    name: editDeckData.name.trim(),
                    is_public: editDeckData.is_public
                })
            });
            const data = await res.json();
            if (data.success) {
                // 更新本地數據
                const deck = adminDecks.value.find(d => d.id === editDeckData.id);
                if (deck) {
                    deck.name = editDeckData.name.trim();
                    deck.is_public = editDeckData.is_public;
                }
                showEditDeckModal.value = false;
                alert('牌組已更新');
            } else {
                alert("更新失敗: " + data.error);
            }
        } catch (e) {
            alert("連線錯誤");
        } finally {
            editDeckSaving.value = false;
        }
    };

    // 切換公開狀態
    const toggleDeckPublic = async (deck) => {
        const newStatus = !deck.is_public;
        const action = newStatus ? '公開' : '設為私密';
        
        if (!confirm(`確定要將 "${deck.name}" ${action}嗎？`)) return;
        
        try {
            const res = await fetch(`/api/admin/deck/${deck.id}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ is_public: newStatus })
            });
            const data = await res.json();
            if (data.success) {
                deck.is_public = newStatus;
                alert(`已將 "${deck.name}" ${action}`);
            } else {
                alert("操作失敗: " + data.error);
            }
        } catch (e) {
            alert("連線錯誤");
        }
    };

    // 刪除牌組
    const deleteAdminDeck = async (deck) => {
        if (!confirm(`⚠️ 警告：確定要刪除牌組 "${deck.name}"？\n\n此操作無法撤銷！`)) return;
        if (!confirm(`再次確認：刪除 "${deck.name}"？`)) return;
        
        try {
            const res = await fetch(`/api/admin/deck/${deck.id}`, {
                method: 'DELETE'
            });
            const data = await res.json();
            if (data.success) {
                // 從列表移除
                const idx = adminDecks.value.findIndex(d => d.id === deck.id);
                if (idx !== -1) {
                    adminDecks.value.splice(idx, 1);
                }
                alert(`已刪除牌組 "${deck.name}"`);
            } else {
                alert("刪除失敗: " + data.error);
            }
        } catch (e) {
            alert("連線錯誤");
        }
    };

    // === 牌組管理（日本/美國/City Leagues） ===
    const showDeckAdmin = ref(false);
    const deckAdminTab = ref('jp'); // jp | us | cl
    const clearIdMapping = ref(false);
    const mappingBotCount = ref(5);
    const limitlessIncludeBling = ref(false);
    const limitlessRegionGlobal = ref(true);
    const limitlessRegionJp = ref(true);
    const limitlessStaleHours = ref(24);
    const limitlessMaxTournaments = ref(null);
    const limitlessMaxDecks = ref(null);
    const limitlessManualTournament = ref("567");
    const limitlessManualDeck = ref("27586");
    const limitlessManualState = reactive({
        running: false,
        run_id: null,
        kind: "",
        status: "idle",
        message: "",
        connectionStatus: "ok",
        lastError: ""
    });
    const limitlessManualPoll = createPollTracker(3);
    const limitlessUpdateState = reactive({
        running: false,
        run_id: null,
        mode: "",
        message: "idle",
        tournaments_found: 0,
        tournaments_done: 0,
        decks_found: 0,
        decks_fetched: 0,
        decks_skipped: 0,
        decks_failed: 0,
        progress: 0,
        elapsed: "",
        logs: [],
        connectionStatus: "ok",
        lastError: ""
    });
    const limitlessPoll = createPollTracker(3);

    // === Limitless 缺卡重新對卡 ===
    const limitlessRematchState = reactive({
        running: false,
        run_id: null,
        message: "idle",
        total: 0,
        processed: 0,
        matched: 0,
        tcgdex_only: 0,
        still_missing: 0,
        errors: 0,
        progress: 0,
        elapsed: "",
        use_tcgdex: false,
        connectionStatus: "ok",
        lastError: ""
    });
    const limitlessRematchLanguages = ref(['jp']);
    const formatBriefRunning = ref(false);
    const formatBriefRun = ref(null);
    const formatAnnotateStatus = ref(null);
    const formatAnnotatePoll = createPollTracker(3);
    const pollFormatAnnotateStatus = async () => {
        formatAnnotatePoll.clear();
        const seq = formatAnnotatePoll.nextSeq();
        try {
            const res = await fetch('/api/admin/limitless-meta/annotate/status');
            if (!formatAnnotatePoll.isCurrent(seq)) return;
            if (!res.ok) {
                if (!formatAnnotatePoll.scheduleRetry(pollFormatAnnotateStatus, 2000)) {
                    formatAnnotateStatus.value = { ...(formatAnnotateStatus.value || {}), connectionStatus: 'unknown' };
                }
                return;
            }
            const data = await parseJsonSafe(res);
            if (!formatAnnotatePoll.isCurrent(seq)) return;
            formatAnnotatePoll.resetErrors();
            if (data.success) formatAnnotateStatus.value = { ...(data.status || {}), connectionStatus: 'ok' };
            if (data.status && data.status.running) {
                formatAnnotatePoll.timer = setTimeout(pollFormatAnnotateStatus, 2000);
            }
        } catch (e) {
            if (!formatAnnotatePoll.isCurrent(seq)) return;
            if (!formatAnnotatePoll.scheduleRetry(pollFormatAnnotateStatus, 2000)) {
                formatAnnotateStatus.value = { ...(formatAnnotateStatus.value || {}), connectionStatus: 'unknown' };
            }
        }
    };
    const formatMetaResetting = ref(false);
    const formatMetaResetMessage = ref("");
    const formatMetaResetOk = ref(false);
    const resetFormatMetaData = async () => {
        if (formatMetaResetting.value) return;
        if (!confirm('確定完全重設 Meta data？會刪晒所有 brief、人手／AI 修正同 30 日統計快取。Limitless 牌表同比賽唔會刪。')) return;
        formatMetaResetting.value = true;
        formatMetaResetMessage.value = "";
        try {
            const { res, data } = await postIdempotent('/api/admin/limitless-meta/reset', undefined, 'meta-reset');
            formatMetaResetOk.value = res.ok && !!data.success;
            formatMetaResetMessage.value = data.message || data.error || (formatMetaResetOk.value ? '已重設' : '重設失敗');
            if (formatMetaResetOk.value) formatBriefRun.value = null;
        } catch (e) {
            formatMetaResetOk.value = false;
            formatMetaResetMessage.value = '重設連線失敗';
        } finally {
            formatMetaResetting.value = false;
        }
    };
    const runMonthlyFormatBriefs = async () => {
        if (formatBriefRunning.value) return;
        if (!confirm('確定要執行每月格式簡報（Monthly Format Briefs）？\n這會呼叫 AI 產生大量內容（quota 20、30 天資料），耗時且會消耗 AI 額度，確定要繼續嗎？')) return;
        formatBriefRunning.value = true;
        try {
            const { data } = await postIdempotent('/api/admin/limitless-meta/briefs/run', { days: 30, quota: 20, format: 'standard' }, 'meta-briefs');
            formatBriefRun.value = data;
            if (!data.success) alert(data.error || 'Meta brief 失敗');
            if (data.success) pollFormatAnnotateStatus();
        } catch (e) {
            alert('Meta brief 連線失敗');
        } finally {
            formatBriefRunning.value = false;
        }
    };
    const limitlessRematchLimit = ref(null);
    const limitlessRematchTcgdex = ref(false);
    const limitlessRematchStats = ref(null);
    const limitlessRematchPoll = createPollTracker(3);

    const loadRematchStats = async () => {
        try {
            const langs = (limitlessRematchLanguages.value || []).filter(Boolean);
            const qs = langs.length ? `?languages=${encodeURIComponent(langs.join(','))}` : '';
            const res = await fetch('/api/admin/limitless/rematch/stats' + qs);
            const data = await parseJsonSafe(res);
            if (res.ok && data.success) limitlessRematchStats.value = data.stats;
        } catch (e) { console.error('Rematch stats error:', e); }
    };

    const pollRematchStatus = async () => {
        limitlessRematchPoll.clear();
        const seq = limitlessRematchPoll.nextSeq();
        try {
            const res = await fetch('/api/admin/limitless/rematch/status');
            if (!limitlessRematchPoll.isCurrent(seq)) return;
            if (!res.ok) {
                if (!limitlessRematchPoll.scheduleRetry(pollRematchStatus, 2000)) {
                    limitlessRematchState.connectionStatus = 'unknown';
                    limitlessRematchState.lastError = `狀態查詢失敗 (HTTP ${res.status})`;
                }
                return;
            }
            const data = await parseJsonSafe(res);
            if (!limitlessRematchPoll.isCurrent(seq)) return;
            if (data.success) {
                limitlessRematchPoll.resetErrors();
                limitlessRematchState.connectionStatus = 'ok';
                limitlessRematchState.lastError = '';
                Object.assign(limitlessRematchState, data.status);
                if (data.status.running) {
                    limitlessRematchPoll.timer = setTimeout(pollRematchStatus, 2000);
                } else {
                    loadRematchStats();
                }
            }
        } catch (e) {
            if (!limitlessRematchPoll.isCurrent(seq)) return;
            if (!limitlessRematchPoll.scheduleRetry(pollRematchStatus, 2000)) {
                limitlessRematchState.connectionStatus = 'unknown';
                limitlessRematchState.lastError = '無法連線查詢對卡進度';
            }
        }
    };

    const startLimitlessRematch = async () => {
        if (pendingActions.rematch || limitlessRematchState.running) return;
        const langs = (limitlessRematchLanguages.value || []).filter(l => l === 'jp' || l === 'en');
        if (!langs.length) {
            alert('請至少選擇一種語言（JP 或 EN）');
            return;
        }
        pendingActions.rematch = true;
        try {
            const body = {
                limit: limitlessRematchLimit.value || null,
                use_tcgdex: !!limitlessRematchTcgdex.value,
                languages: langs
            };
            const { res, data } = await postIdempotent('/api/admin/limitless/rematch/start', body, 'll-rematch');
            const runId = extractRunId(data);
            if (res.status === 202 || data.success) {
                Object.assign(limitlessRematchState, data.status || {});
                limitlessRematchState.running = true;
                if (runId) limitlessRematchState.run_id = runId;
                pollRematchStatus();
            } else if (res.status === 409) {
                limitlessRematchState.running = true;
                if (runId) limitlessRematchState.run_id = runId;
                limitlessRematchState.message = data.message || data.error || '已有對卡任務執行中，已接續追蹤';
                pollRematchStatus();
            } else {
                alert(data.message || data.error || '重新對卡啟動失敗');
            }
        } catch (e) {
            alert('重新對卡請求失敗');
        } finally {
            pendingActions.rematch = false;
        }
    };

    const stopLimitlessRematch = async () => {
        if (pendingActions.stopRematch) return;
        pendingActions.stopRematch = true;
        try {
            const { data } = await postIdempotent('/api/admin/limitless/rematch/stop', undefined, 'll-rematch-stop');
            if (data.success) {
                Object.assign(limitlessRematchState, data.status || {});
                pollRematchStatus();
            } else {
                alert(data.message || '停止失敗');
            }
        } catch (e) {
            alert('停止請求失敗');
        } finally {
            pendingActions.stopRematch = false;
        }
    };

    const mappingState = reactive({
        running: false,
        run_id: null,
        total: 0,
        processed: 0,
        matched: 0,
        unmatched: 0,
        errors: 0,
        message: '就緒',
        progress: 0,
        elapsed: '',
        lastResult: null,  // 保留上次完成結果
        connectionStatus: 'ok',
        lastError: ''
    });
    const mappingPoll = createPollTracker(3);

    // === 資料庫狀態 ===
    const dbStats = ref(null);

    const loadDbStats = async () => {
        try {
            const res = await fetch('/api/admin/deck-mapping/stats');
            const data = await res.json();
            if (data.success) dbStats.value = data.stats;
        } catch (e) { console.error('Stats error:', e); }
    };

    const openDeckAdmin = () => {
        showDeckAdmin.value = true;
        deckAdminTab.value = 'jp';
        loadDbStats();
        loadDeckUpdateStatus();
        pollMappingStatus();
    };

    const openLimitlessAdmin = () => {
        showDeckAdmin.value = true;
        deckAdminTab.value = 'cl';
        loadDbStats();
        pollLimitlessUpdate();
        loadRematchStats();
        pollRematchStatus();
    };

    const clearAllDecks = async () => {
        if (pendingActions.clearDecks) return;
        const includeMapping = !!clearIdMapping.value;
        const tablesDesc = includeMapping
            ? 'imported_decks、deck_cards、deck_search_index 與 id_mapping（含對照表）'
            : 'imported_decks、deck_cards、deck_search_index（保留 id_mapping）';
        if (!confirm(`⚠️ 確定要刪除所有日本牌組資料？\n\n將清除：${tablesDesc}。\n此操作無法撤銷！`)) return;
        if (!confirm(`再次確認：真的要刪除（${includeMapping ? '含 id_mapping' : '保留 id_mapping'}）嗎？`)) return;
        pendingActions.clearDecks = true;
        try {
            const { res, data } = await postIdempotent('/api/admin/deck-update/clear', { clear_id_mapping: includeMapping }, 'clear-decks');
            if (res.ok && data.success) {
                alert(data.message || (includeMapping ? '已清除所有牌組資料及 id_mapping' : '已清除所有牌組資料（保留 id_mapping）'));
                loadDbStats();
            } else {
                alert('清除失敗: ' + (data.error || data.message || `HTTP ${res.status}`));
            }
        } catch (e) { alert('連線錯誤'); }
        finally { pendingActions.clearDecks = false; }
    };

    const startMapping = async () => {
        if (pendingActions.mapping || mappingState.running) return;

        const botCount = mappingBotCount.value;
        if (botCount < 1) {
            alert('機器人數量最少為 1');
            return;
        }
        if (!confirm(`確定要啟動牌組對應（Deck Mapping）？\n這會啟動 ${botCount} 個機器人長時間爬取並寫入資料庫，可能耗時很久，確定要繼續嗎？`)) return;

        pendingActions.mapping = true;
        try {
            const { res, data } = await postIdempotent('/api/admin/deck-mapping/start', { bot_count: botCount }, 'deck-map');
            const runId = extractRunId(data);
            if (res.status === 202 || data.success) {
                mappingState.running = true;
                Object.assign(mappingState, data.status || {});
                if (runId) mappingState.run_id = runId;
                pollMappingStatus();
            } else if (res.status === 409) {
                mappingState.running = true;
                if (runId) mappingState.run_id = runId;
                mappingState.message = data.message || data.error || '已有對應任務執行中，已接續追蹤';
                pollMappingStatus();
            } else {
                alert(data.message || data.error || '啟動失敗');
            }
        } catch (e) {
            alert('連線錯誤: ' + e.message);
        } finally {
            pendingActions.mapping = false;
        }
    };

    const pollMappingStatus = async () => {
        mappingPoll.clear();
        const seq = mappingPoll.nextSeq();
        try {
            const res = await fetch('/api/admin/deck-mapping/status');
            if (!mappingPoll.isCurrent(seq)) return;
            if (!res.ok) {
                if (!mappingPoll.scheduleRetry(pollMappingStatus, 2000)) {
                    mappingState.connectionStatus = 'unknown';
                    mappingState.lastError = `狀態查詢失敗 (HTTP ${res.status})`;
                }
                return;
            }
            const data = await parseJsonSafe(res);
            if (!mappingPoll.isCurrent(seq)) return;
            if (data.success) {
                mappingPoll.resetErrors();
                mappingState.connectionStatus = 'ok';
                mappingState.lastError = '';
                const st = data.status;
                mappingState.running = !!st.running;
                if (st.run_id) mappingState.run_id = st.run_id;
                mappingState.total = st.total;
                mappingState.processed = st.processed;
                mappingState.matched = st.matched;
                mappingState.unmatched = st.unmatched;
                mappingState.errors = st.errors;
                mappingState.message = st.message;
                mappingState.progress = st.progress;
                mappingState.elapsed = st.elapsed;

                if (st.running) {
                    mappingPoll.timer = setTimeout(pollMappingStatus, 2000);
                } else if (st.processed || st.matched || st.unmatched) {
                    mappingState.lastResult = {
                        processed: st.processed,
                        matched: st.matched,
                        unmatched: st.unmatched,
                        elapsed: st.elapsed
                    };
                }
            }
        } catch (e) {
            if (!mappingPoll.isCurrent(seq)) return;
            console.error('Mapping poll error:', e);
            if (!mappingPoll.scheduleRetry(pollMappingStatus, 2000)) {
                mappingState.connectionStatus = 'unknown';
                mappingState.lastError = '無法連線查詢對照表進度';
            }
        }
    };

    // === AI 設定（LLM/Agent 配置，admin 可編輯） ===
    const aiSettingsForm = reactive({
        AI_BASE_URL: '', AI_API_KEY: '', AI_MODEL: '',
        AI_EMBEDDING_BASE_URL: '', AI_EMBEDDING_API_KEY: '', AI_EMBEDDING_MODEL: '',
        AI_EMBEDDING_DIMENSIONS: '', AI_TIMEOUT: '',
        AI_THINKING_ENABLED: 'true', AI_REASONING_EFFORT: 'high',
    });
    const aiSettingsLoading = ref(false);
    const aiSettingsSaving = ref(false);
    const aiSettingsMessage = ref('');

    const loadAiSettings = async () => {
        aiSettingsLoading.value = true;
        try {
            const res = await fetch('/api/admin/ai-settings');
            const data = await res.json();
            if (data.success) {
                const s = data.settings || {};
                aiSettingsForm.AI_BASE_URL = s.AI_BASE_URL || '';
                aiSettingsForm.AI_API_KEY = '';  // key 只顯示佔位（尾 4 碼）
                aiSettingsForm.AI_API_KEY_MASK = s.AI_API_KEY || '';
                aiSettingsForm.AI_MODEL = s.AI_MODEL || '';
                aiSettingsForm.AI_EMBEDDING_BASE_URL = s.AI_EMBEDDING_BASE_URL || '';
                aiSettingsForm.AI_EMBEDDING_API_KEY = '';
                aiSettingsForm.AI_EMBEDDING_API_KEY_MASK = s.AI_EMBEDDING_API_KEY || '';
                aiSettingsForm.AI_EMBEDDING_MODEL = s.AI_EMBEDDING_MODEL || '';
                aiSettingsForm.AI_EMBEDDING_DIMENSIONS = s.AI_EMBEDDING_DIMENSIONS || '';
                aiSettingsForm.AI_TIMEOUT = s.AI_TIMEOUT || '45';
                aiSettingsForm.AI_THINKING_ENABLED = s.AI_THINKING_ENABLED ? 'true' : 'false';
                aiSettingsForm.AI_REASONING_EFFORT = s.AI_REASONING_EFFORT || 'high';
            }
        } catch (e) {
            console.error('AI settings load error:', e);
        } finally {
            aiSettingsLoading.value = false;
        }
    };

    const saveAiSettings = async () => {
        aiSettingsSaving.value = true;
        aiSettingsMessage.value = '';
        try {
            const body = {
                AI_BASE_URL: aiSettingsForm.AI_BASE_URL,
                AI_API_KEY: aiSettingsForm.AI_API_KEY,  // 空 = 不修改
                AI_MODEL: aiSettingsForm.AI_MODEL,
                AI_EMBEDDING_BASE_URL: aiSettingsForm.AI_EMBEDDING_BASE_URL,
                AI_EMBEDDING_API_KEY: aiSettingsForm.AI_EMBEDDING_API_KEY,
                AI_EMBEDDING_MODEL: aiSettingsForm.AI_EMBEDDING_MODEL,
                AI_EMBEDDING_DIMENSIONS: aiSettingsForm.AI_EMBEDDING_DIMENSIONS,
                AI_TIMEOUT: aiSettingsForm.AI_TIMEOUT,
                AI_THINKING_ENABLED: aiSettingsForm.AI_THINKING_ENABLED,
                AI_REASONING_EFFORT: aiSettingsForm.AI_REASONING_EFFORT,
            };
            const res = await fetch('/api/admin/ai-settings', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body)
            });
            const data = await res.json();
            if (data.success) {
                aiSettingsMessage.value = `已儲存設定（${(data.updated || []).length} 項），立即生效。`;
                aiSettingsForm.AI_API_KEY = '';
                aiSettingsForm.AI_EMBEDDING_API_KEY = '';
                await loadAiSettings();
            } else {
                aiSettingsMessage.value = '儲存失敗: ' + (data.error || '未知錯誤');
            }
        } catch (e) {
            aiSettingsMessage.value = '儲存失敗: ' + e.message;
        } finally {
            aiSettingsSaving.value = false;
        }
    };

    const clearAiSettings = async () => {
        if (!confirm('確定要清除所有 AI 自訂設定（回到 .env 的環境變量）？')) return;
        aiSettingsSaving.value = true;
        try {
            const res = await fetch('/api/admin/ai-settings', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    AI_BASE_URL: '', AI_MODEL: '', AI_EMBEDDING_BASE_URL: '', AI_EMBEDDING_MODEL: '',
                    AI_EMBEDDING_DIMENSIONS: '', AI_TIMEOUT: '', AI_THINKING_ENABLED: '', AI_REASONING_EFFORT: ''
                })
            });
            const data = await res.json();
            aiSettingsMessage.value = data.success ? '已清除自訂設定，回到環境變量。' : '清除失敗';
            await loadAiSettings();
        } finally {
            aiSettingsSaving.value = false;
        }
    };

    // === 效果角色標籤 ===
    const cardRoleState = reactive({
        running: false, progress: 0, message: '就緒', logs: [],
        total: 0, processed: 0, labeled: 0, auto_approved: 0, pending_added: 0,
        rejected_roles: 0, failed: 0, connectionStatus: 'ok', lastError: ''
    });
    const cardRoleQueue = ref({ pending: 0, approved: 0, rejected: 0 });
    const cardRoleBatchSize = ref(200);
    const cardRoleRoleOptions = ['draw', 'discard', 'search', 'ramp', 'evolve_accel', 'heal', 'switch', 'damage', 'condition', 'stall'];
    const cardRoleFilterStatus = ref('pending');
    const cardRoleFilterRole = ref('');
    const cardRoleList = ref([]);
    const cardRoleListLoading = ref(false);
    const cardRoleTotal = ref(0);
    const cardRolePage = ref(1);
    const cardRolePageSize = ref(20);
    const cardRoleSelected = ref(new Set());
    const cardRolePoll = createPollTracker(3);

    const cardRoleAllSelected = computed(
        () => cardRoleList.value.length > 0 && cardRoleList.value.filter(t => t.status === 'pending').every(t => cardRoleSelected.value.has(t.id))
    );

    const openCardRolesTab = () => {
        deckAdminTab.value = 'roles';
        loadCardRoleStatus();
        loadCardRoleList();
        loadAiSettings();
    };

    const loadCardRoleStatus = async () => {
        try {
            const res = await fetch('/api/admin/card-roles/status');
            const data = await parseJsonSafe(res);
            if (!res.ok || !data.success) {
                cardRoleState.connectionStatus = 'unknown';
                cardRoleState.lastError = data.error || `狀態查詢失敗 (HTTP ${res.status})`;
                return;
            }
            cardRoleState.connectionStatus = 'ok';
            cardRoleState.lastError = '';
            const st = data.status || {};
            cardRoleState.running = !!st.running;
            cardRoleState.progress = st.progress || 0;
            cardRoleState.message = st.message || '';
            cardRoleState.logs = st.logs || [];
            cardRoleState.total = st.total || 0;
            cardRoleState.processed = st.processed || 0;
            cardRoleState.labeled = st.labeled || 0;
            cardRoleState.auto_approved = st.auto_approved || 0;
            cardRoleState.pending_added = st.pending_added || 0;
            cardRoleState.rejected_roles = st.rejected_roles || 0;
            cardRoleState.failed = st.failed || 0;
            if (data.queue) cardRoleQueue.value = data.queue;
            if (st.running) pollCardRoleStatus();
        } catch (e) {
            console.error('Card role status error:', e);
            cardRoleState.connectionStatus = 'unknown';
        }
    };

    const startCardRoleLabeling = async () => {
        if (pendingActions.cardRole || cardRoleState.running) return;
        const limit = Math.max(1, cardRoleBatchSize.value || 200);
        pendingActions.cardRole = true;
        try {
            const { res, data } = await postIdempotent('/api/admin/card-roles/label', { limit }, 'card-role');
            if (res.status === 202 || data.success) {
                cardRoleState.running = true;
                Object.assign(cardRoleState, data.status || {});
                cardRoleState.running = true;
                pollCardRoleStatus();
                loadCardRoleList();
            } else if (res.status === 409) {
                cardRoleState.running = true;
                pollCardRoleStatus();
            } else {
                alert(data.message || data.error || '啟動失敗');
            }
        } catch (e) { alert('連線錯誤: ' + e.message); }
        finally { pendingActions.cardRole = false; }
    };

    const pollCardRoleStatus = async () => {
        cardRolePoll.clear();
        const seq = cardRolePoll.nextSeq();
        try {
            const res = await fetch('/api/admin/card-roles/status');
            if (!cardRolePoll.isCurrent(seq)) return;
            if (!res.ok) {
                if (!cardRolePoll.scheduleRetry(pollCardRoleStatus, 2500)) {
                    cardRoleState.connectionStatus = 'unknown';
                    cardRoleState.lastError = `狀態查詢失敗 (HTTP ${res.status})`;
                }
                return;
            }
            const data = await parseJsonSafe(res);
            if (!cardRolePoll.isCurrent(seq)) return;
            if (data.success) {
                cardRolePoll.resetErrors();
                cardRoleState.connectionStatus = 'ok';
                cardRoleState.lastError = '';
                const st = data.status || {};
                Object.assign(cardRoleState, {
                    running: !!st.running,
                    progress: st.progress || 0,
                    message: st.message || '',
                    logs: st.logs || [],
                    total: st.total || 0,
                    processed: st.processed || 0,
                    labeled: st.labeled || 0,
                    auto_approved: st.auto_approved || 0,
                    pending_added: st.pending_added || 0,
                    rejected_roles: st.rejected_roles || 0,
                    failed: st.failed || 0,
                });
                if (data.queue) cardRoleQueue.value = data.queue;
                if (st.running) {
                    cardRolePoll.timer = setTimeout(pollCardRoleStatus, 2500);
                } else {
                    loadCardRoleList();
                }
            }
        } catch (e) {
            if (!cardRolePoll.isCurrent(seq)) return;
            console.error('Card role poll error:', e);
            if (!cardRolePoll.scheduleRetry(pollCardRoleStatus, 2500)) {
                cardRoleState.connectionStatus = 'unknown';
                cardRoleState.lastError = '無法連線查詢角色標籤進度';
            }
        }
    };

    const loadCardRoleList = async () => {
        cardRoleListLoading.value = true;
        try {
            const params = new URLSearchParams({
                status: cardRoleFilterStatus.value === 'all' ? '' : cardRoleFilterStatus.value,
                role: cardRoleFilterRole.value,
                page: cardRolePage.value,
                page_size: cardRolePageSize.value,
            });
            const res = await fetch('/api/admin/card-roles/list?' + params.toString());
            const data = await res.json();
            if (data.success) {
                cardRoleList.value = data.tags || [];
                cardRoleTotal.value = data.total || 0;
                // 清除已不在本頁的選取
                const valid = new Set((data.tags || []).map(t => t.id));
                cardRoleSelected.value = new Set([...cardRoleSelected.value].filter(id => valid.has(id)));
            }
        } catch (e) { console.error('Card role list error:', e); }
        finally { cardRoleListLoading.value = false; }
    };

    const toggleCardRoleSelect = (id) => {
        const next = new Set(cardRoleSelected.value);
        if (next.has(id)) next.delete(id); else next.add(id);
        cardRoleSelected.value = next;
    };

    const toggleCardRoleSelectAll = () => {
        if (cardRoleAllSelected.value) {
            cardRoleSelected.value = new Set();
        } else {
            cardRoleSelected.value = new Set(cardRoleList.value.filter(t => t.status === 'pending').map(t => t.id));
        }
    };

    const reviewCardRoles = async (action, ids = null) => {
        const idList = ids || [...cardRoleSelected.value];
        if (!idList.length) {
            if (!ids) alert('請先勾選要操作的標註');
            return;
        }
        try {
            const res = await fetch('/api/admin/card-roles/review', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ ids: idList, action })
            });
            const data = await res.json();
            if (data.success) {
                alert(`已${action === 'approve' ? '批准' : '拒絕'} ${data.updated} 筆標註`);
                if (!ids) cardRoleSelected.value = new Set();
                loadCardRoleList();
                loadCardRoleStatus();
            } else {
                alert('操作失敗: ' + (data.error || ''));
            }
        } catch (e) { alert('連線錯誤: ' + e.message); }
    };

    const clearCardRoleQueue = async (status) => {
        const label = status === 'pending' ? '待審核' : '已拒絕';
        if (!confirm(`⚠️ 確定要清空所有「${label}」狀態的標註？\n此操作無法復原！`)) return;
        try {
            const res = await fetch('/api/admin/card-roles/clear', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ status })
            });
            const data = await res.json();
            if (data.success) {
                alert(`已清空 ${data.deleted} 筆`);
                loadCardRoleList();
                loadCardRoleStatus();
            } else {
                alert('清空失敗: ' + (data.error || ''));
            }
        } catch (e) { alert('連線錯誤'); }
    };

    const roleBadgeClass = (role) => {
        const colors = {
            draw: 'bg-blue-900/50 text-blue-400',
            discard: 'bg-red-900/50 text-red-400',
            search: 'bg-green-900/50 text-green-400',
            ramp: 'bg-orange-900/50 text-orange-400',
            evolve_accel: 'bg-pink-900/50 text-pink-400',
            heal: 'bg-teal-900/50 text-teal-400',
            switch: 'bg-indigo-900/50 text-indigo-400',
            damage: 'bg-yellow-900/50 text-yellow-400',
            condition: 'bg-fuchsia-900/50 text-fuchsia-400',
            stall: 'bg-cyan-900/50 text-cyan-400',
        };
        return colors[role] || 'bg-gray-900/50 text-gray-400';
    };

    const formatCardRoleParams = (params) => {
        try {
            const obj = (params && typeof params === 'object') ? params : JSON.parse(params || '{}');
            return Object.entries(obj).map(([k, v]) => `${k}: ${JSON.stringify(v)}`).join(', ') || '{}';
        } catch (e) { return String(params || '{}'); }
    };

    const highlightCardRoleEvidence = (text, evidence) => {
        if (!text || !evidence) return escapeHtml(text || '');
        const index = text.indexOf(evidence);
        if (index < 0) return escapeHtml(text);
        const before = escapeHtml(text.slice(0, index));
        const hit = escapeHtml(text.slice(index, index + evidence.length));
        const after = escapeHtml(text.slice(index + evidence.length));
        return before + '<mark class="bg-yellow-500/40 text-yellow-100 px-0.5 rounded font-bold">' + hit + '</mark>' + after;
    };

    const escapeHtml = (value) => {
        return String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    };

    // === 每日 / 完整牌組更新（通道完全隔離，不再互相覆蓋） ===
    const dailyUpdateBotCount = ref(3);
    const dailyUpdateState = reactive({
        running: false,
        run_id: null,
        mode: '',
        total_pages: 0,
        pages_done: 0,
        decks_found: 0,
        decks_new: 0,
        decks_skipped: 0,
        decks_failed: 0,
        message: '就緒',
        progress: 0,
        elapsed: '',
        lastResult: null,
        last_run: null,
        next_run: null,
        gap_fill: {},
        connectionStatus: 'ok',
        lastError: ''
    });
    const dailyPoll = createPollTracker(3);

    const fullUpdateBotCount = ref(5);
    const fullUpdateState = reactive({
        running: false,
        run_id: null,
        mode: 'full',
        total_pages: 0,
        pages_done: 0,
        decks_found: 0,
        decks_new: 0,
        decks_skipped: 0,
        decks_failed: 0,
        cards_total: 0,
        message: '就緒',
        progress: 0,
        elapsed: '',
        lastResult: null,
        connectionStatus: 'ok',
        lastError: ''
    });
    const fullPoll = createPollTracker(3);

    const _routeShopStatus = (st) => {
        if (!st || typeof st !== 'object') return;
        const mode = String(st.mode || '');
        if (st.last_run !== undefined) dailyUpdateState.last_run = st.last_run;
        if (st.next_run !== undefined) dailyUpdateState.next_run = st.next_run;
        if (st.gap_fill !== undefined) dailyUpdateState.gap_fill = st.gap_fill;

        if (mode === 'full') {
            Object.assign(fullUpdateState, st);
            dailyUpdateState.running = false;
            if (!st.running && (st.decks_new || st.decks_skipped || st.pages_done)) {
                fullUpdateState.lastResult = { new: st.decks_new, skipped: st.decks_skipped, elapsed: st.elapsed };
            }
        } else {
            Object.assign(dailyUpdateState, st);
            fullUpdateState.running = false;
            if (!st.running && (st.decks_new || st.decks_skipped || st.pages_done)) {
                dailyUpdateState.lastResult = { new: st.decks_new, skipped: st.decks_skipped, elapsed: st.elapsed };
            }
        }
    };

    const startDailyUpdate = async () => {
        if (pendingActions.dailyDeck || dailyUpdateState.running || fullUpdateState.running) return;
        const botCount = dailyUpdateBotCount.value;
        if (botCount < 1) { alert('機器人數量最少為 1'); return; }
        if (!confirm(`確定要執行每日更新？\n這會啟動 ${botCount} 個機器人爬取並更新牌組資料，屬於長時間、耗資源的工作，確定要繼續嗎？`)) return;
        pendingActions.dailyDeck = true;
        try {
            const { res, data } = await postIdempotent('/api/admin/deck-update/daily', { bot_count: botCount }, 'shop-daily');
            const runId = extractRunId(data);
            if (res.status === 202 || data.success) {
                dailyUpdateState.running = true;
                dailyUpdateState.mode = 'daily';
                if (runId) dailyUpdateState.run_id = runId;
                Object.assign(dailyUpdateState, data.status || {});
                pollDailyUpdate();
            } else if (res.status === 409) {
                if (runId) dailyUpdateState.run_id = runId;
                loadDeckUpdateStatus();
            } else {
                alert(data.message || data.error || '啟動失敗');
            }
        } catch (e) { alert('連線錯誤'); }
        finally { pendingActions.dailyDeck = false; }
    };

    const pollDailyUpdate = async () => {
        dailyPoll.clear();
        const seq = dailyPoll.nextSeq();
        try {
            const res = await fetch('/api/admin/deck-update/status');
            if (!dailyPoll.isCurrent(seq)) return;
            if (!res.ok) {
                if (!dailyPoll.scheduleRetry(pollDailyUpdate, 2000)) {
                    dailyUpdateState.connectionStatus = 'unknown';
                    dailyUpdateState.lastError = `狀態查詢失敗 (HTTP ${res.status})`;
                }
                return;
            }
            const data = await parseJsonSafe(res);
            if (!dailyPoll.isCurrent(seq)) return;
            if (data.success) {
                dailyPoll.resetErrors();
                dailyUpdateState.connectionStatus = 'ok';
                dailyUpdateState.lastError = '';
                const st = data.status || {};
                _routeShopStatus(st);
                if (st.running) {
                    if (st.mode === 'full') {
                        pollFullUpdate();
                    } else {
                        dailyPoll.timer = setTimeout(pollDailyUpdate, 2000);
                    }
                }
            }
        } catch (e) {
            if (!dailyPoll.isCurrent(seq)) return;
            if (!dailyPoll.scheduleRetry(pollDailyUpdate, 2000)) {
                dailyUpdateState.connectionStatus = 'unknown';
                dailyUpdateState.lastError = '無法連線查詢每日更新進度';
            }
        }
    };

    // 載入牌庫更新狀態（開啟面板時呼叫一次；依實際模式接續對應通道）
    const loadDeckUpdateStatus = async () => {
        try {
            const res = await fetch('/api/admin/deck-update/status');
            const data = await parseJsonSafe(res);
            if (res.ok && data.success) {
                const st = data.status || {};
                _routeShopStatus(st);
                if (st.running) {
                    if (st.mode === 'full') pollFullUpdate();
                    else pollDailyUpdate();
                }
            }
        } catch (e) { console.error('deck update status load error:', e); }
    };

    // 手動觸發缺漏偵測（輪轉增量，預設掃 10 頁，補齊從未匯入的牌組）
    const startGapFill = async () => {
        if (pendingActions.gapFill || dailyUpdateState.running || fullUpdateState.running) return;
        pendingActions.gapFill = true;
        try {
            const { res, data } = await postIdempotent('/api/admin/deck-update/gap-fill', {}, 'shop-gap');
            const runId = extractRunId(data);
            if (res.status === 202 || data.success) {
                dailyUpdateState.running = true;
                dailyUpdateState.mode = 'gap_fill';
                if (runId) dailyUpdateState.run_id = runId;
                Object.assign(dailyUpdateState, data.status || {});
                pollDailyUpdate();
            } else if (res.status === 409) {
                loadDeckUpdateStatus();
            } else {
                alert(data.message || data.error || '啟動失敗');
            }
        } catch (e) { alert('連線錯誤'); }
        finally { pendingActions.gapFill = false; }
    };

    const startFullUpdate = async () => {
        if (pendingActions.fullDeck || fullUpdateState.running || dailyUpdateState.running) return;
        const botCount = fullUpdateBotCount.value;
        if (botCount < 1) { alert('機器人數量最少為 1'); return; }
        if (!confirm(`確定要執行完整更新？\n這會啟動 ${botCount} 個機器人完整重新爬取所有牌組，非常耗時且消耗資源，確定要繼續嗎？`)) return;
        pendingActions.fullDeck = true;
        try {
            const { res, data } = await postIdempotent('/api/admin/deck-update/full', { bot_count: botCount }, 'shop-full');
            const runId = extractRunId(data);
            if (res.status === 202 || data.success) {
                fullUpdateState.running = true;
                fullUpdateState.mode = 'full';
                if (runId) fullUpdateState.run_id = runId;
                Object.assign(fullUpdateState, data.status || {});
                pollFullUpdate();
            } else if (res.status === 409) {
                loadDeckUpdateStatus();
            } else {
                alert(data.message || data.error || '啟動失敗');
            }
        } catch (e) { alert('連線錯誤'); }
        finally { pendingActions.fullDeck = false; }
    };

    const pollFullUpdate = async () => {
        fullPoll.clear();
        const seq = fullPoll.nextSeq();
        try {
            const res = await fetch('/api/admin/deck-update/status');
            if (!fullPoll.isCurrent(seq)) return;
            if (!res.ok) {
                if (!fullPoll.scheduleRetry(pollFullUpdate, 2000)) {
                    fullUpdateState.connectionStatus = 'unknown';
                    fullUpdateState.lastError = `狀態查詢失敗 (HTTP ${res.status})`;
                }
                return;
            }
            const data = await parseJsonSafe(res);
            if (!fullPoll.isCurrent(seq)) return;
            if (data.success) {
                fullPoll.resetErrors();
                fullUpdateState.connectionStatus = 'ok';
                fullUpdateState.lastError = '';
                const st = data.status || {};
                _routeShopStatus(st);
                if (st.running) {
                    if (st.mode === 'full') {
                        fullPoll.timer = setTimeout(pollFullUpdate, 2000);
                    } else {
                        pollDailyUpdate();
                    }
                }
            }
        } catch (e) {
            if (!fullPoll.isCurrent(seq)) return;
            if (!fullPoll.scheduleRetry(pollFullUpdate, 2000)) {
                fullUpdateState.connectionStatus = 'unknown';
                fullUpdateState.lastError = '無法連線查詢完整更新進度';
            }
        }
    };

    const pollLimitlessUpdate = async () => {
        limitlessPoll.clear();
        const seq = limitlessPoll.nextSeq();
        try {
            const res = await fetch('/api/admin/limitless/update/status');
            if (!limitlessPoll.isCurrent(seq)) return;
            if (!res.ok) {
                if (!limitlessPoll.scheduleRetry(pollLimitlessUpdate, 2000)) {
                    limitlessUpdateState.connectionStatus = 'unknown';
                    limitlessUpdateState.lastError = `狀態查詢失敗 (HTTP ${res.status})`;
                }
                return;
            }
            const data = await parseJsonSafe(res);
            if (!limitlessPoll.isCurrent(seq)) return;
            if (data.success) {
                limitlessPoll.resetErrors();
                limitlessUpdateState.connectionStatus = 'ok';
                limitlessUpdateState.lastError = '';
                Object.assign(limitlessUpdateState, data.status || {});
                if (data.status && data.status.running) {
                    limitlessPoll.timer = setTimeout(pollLimitlessUpdate, 2000);
                }
            }
        } catch (e) {
            if (!limitlessPoll.isCurrent(seq)) return;
            if (!limitlessPoll.scheduleRetry(pollLimitlessUpdate, 2000)) {
                limitlessUpdateState.connectionStatus = 'unknown';
                limitlessUpdateState.lastError = '無法連線查詢 Limitless 更新進度';
            }
        }
    };

    const pollLimitlessManualJob = async (runId) => {
        if (!runId) return;
        limitlessManualPoll.clear();
        const seq = limitlessManualPoll.nextSeq();
        limitlessManualState.run_id = runId;
        try {
            const res = await fetch(`/api/admin/auto-update/jobs/${encodeURIComponent(runId)}`);
            if (!limitlessManualPoll.isCurrent(seq)) return;
            if (!res.ok) {
                if (!limitlessManualPoll.scheduleRetry(() => pollLimitlessManualJob(runId), 2000)) {
                    limitlessManualState.connectionStatus = 'unknown';
                    limitlessManualState.lastError = `無法查詢手動任務狀態 (HTTP ${res.status})`;
                    limitlessManualState.running = false;
                }
                return;
            }
            const data = await parseJsonSafe(res);
            if (!limitlessManualPoll.isCurrent(seq)) return;
            limitlessManualPoll.resetErrors();
            limitlessManualState.connectionStatus = 'ok';
            limitlessManualState.lastError = '';
            const job = data.job || {};
            limitlessManualState.status = job.status || '';
            const active = job.status === 'queued' || job.status === 'running';
            limitlessManualState.running = active;
            limitlessManualState.message = (job.summary && job.summary.message) || job.error_message || job.status || '';
            if (active) {
                limitlessManualPoll.timer = setTimeout(() => pollLimitlessManualJob(runId), 1500);
            } else {
                loadRematchStats();
            }
        } catch (e) {
            if (!limitlessManualPoll.isCurrent(seq)) return;
            if (!limitlessManualPoll.scheduleRetry(() => pollLimitlessManualJob(runId), 2000)) {
                limitlessManualState.connectionStatus = 'unknown';
                limitlessManualState.lastError = '連線中斷，請稍後重新整理';
                limitlessManualState.running = false;
            }
        }
    };

    const startLimitlessUpdate = async () => {
        if (pendingActions.limitless || limitlessUpdateState.running) return;
        const regions = [];
        if (limitlessRegionGlobal.value) regions.push('global');
        if (limitlessRegionJp.value) regions.push('jp');
        if (regions.length === 0) return alert('Select at least one Limitless region');
        if (!confirm(`確定要啟動 Limitless 更新？\n這會長時間爬取 ${regions.join(', ')} 的賽事與牌組資料，非常耗時且消耗資源，確定要繼續嗎？`)) return;
        pendingActions.limitless = true;
        try {
            const stale = Number.isFinite(Number(limitlessStaleHours.value)) ? Math.max(0, Number(limitlessStaleHours.value)) : 24;
            const body = {
                include_bling: !!limitlessIncludeBling.value,
                regions,
                stale_hours: stale,
                max_tournaments: limitlessMaxTournaments.value || null,
                max_decks: limitlessMaxDecks.value || null
            };
            const { res, data } = await postIdempotent('/api/admin/limitless/update/start', body, 'll-start');
            const runId = extractRunId(data);
            if (res.status === 202 || data.success) {
                Object.assign(limitlessUpdateState, data.status || {});
                limitlessUpdateState.running = true;
                if (runId) limitlessUpdateState.run_id = runId;
                pollLimitlessUpdate();
            } else if (res.status === 409) {
                limitlessUpdateState.running = true;
                if (runId) limitlessUpdateState.run_id = runId;
                limitlessUpdateState.message = data.message || data.error || '已有 Limitless 更新執行中，已接續追蹤';
                pollLimitlessUpdate();
            } else {
                alert(data.message || data.error || 'Limitless update failed to start');
            }
        } catch (e) {
            alert('Limitless update request failed');
        } finally {
            pendingActions.limitless = false;
        }
    };

    const updateLimitlessTournament = async () => {
        if (pendingActions.llTournament || limitlessManualState.running) return;
        const tid = limitlessManualTournament.value.trim();
        if (!tid) return;
        pendingActions.llTournament = true;
        try {
            const { res, data } = await postIdempotent(
                `/api/admin/limitless/update/tournament/${encodeURIComponent(tid)}`,
                { include_bling: !!limitlessIncludeBling.value, stale_hours: 0, max_decks: limitlessMaxDecks.value || null, async: true },
                'll-tournament'
            );
            const runId = extractRunId(data);
            if (res.status === 202 && runId) {
                limitlessManualState.running = true;
                limitlessManualState.kind = 'tournament';
                limitlessManualState.message = data.message || '賽事更新已排程';
                pollLimitlessManualJob(runId);
            } else if (res.status === 409 && runId) {
                limitlessManualState.running = true;
                limitlessManualState.kind = 'tournament';
                limitlessManualState.message = data.message || '已有 Limitless 任務執行中，已接續追蹤';
                pollLimitlessManualJob(runId);
            } else if (res.ok && data.success) {
                alert('Tournament update finished');
            } else {
                alert(data.error || data.message || 'Tournament update failed');
            }
        } catch (e) {
            alert('Tournament update request failed');
        } finally {
            pendingActions.llTournament = false;
        }
    };

    const updateLimitlessDeck = async () => {
        if (pendingActions.llDeck || limitlessManualState.running) return;
        const did = limitlessManualDeck.value.trim();
        if (!did) return;
        pendingActions.llDeck = true;
        try {
            const { res, data } = await postIdempotent(
                `/api/admin/limitless/update/deck/${encodeURIComponent(did)}`,
                { include_bling: !!limitlessIncludeBling.value, async: true },
                'll-deck'
            );
            const runId = extractRunId(data);
            if (res.status === 202 && runId) {
                limitlessManualState.running = true;
                limitlessManualState.kind = 'deck';
                limitlessManualState.message = data.message || '牌組更新已排程';
                pollLimitlessManualJob(runId);
            } else if (res.status === 409 && runId) {
                limitlessManualState.running = true;
                limitlessManualState.kind = 'deck';
                limitlessManualState.message = data.message || '已有 Limitless 任務執行中，已接續追蹤';
                pollLimitlessManualJob(runId);
            } else if (res.ok && data.success) {
                alert('Deck update finished');
            } else {
                alert(data.error || data.message || 'Deck update failed');
            }
        } catch (e) {
            alert('Deck update request failed');
        } finally {
            pendingActions.llDeck = false;
        }
    };

    const showDataHealthModal = ref(false);
    const dataHealthState = reactive({
        running: false,
        repairing: false,
        run_id: null,
        phase: 'idle',
        progress: 0,
        message: '就緒',
        report: null,
        connectionStatus: 'ok',
        lastError: ''
    });
    const provisionalList = ref([]);
    const dataHealthPoll = createPollTracker(3);

    const openDataHealthModal = async () => {
        showDataHealthModal.value = true;
        await loadDataHealth();
        await loadProvisionalCards();
        await loadCardBindings();
    };

    const loadDataHealth = async ({ promptIfNeeded = false } = {}) => {
        dataHealthPoll.clear();
        const seq = dataHealthPoll.nextSeq();
        try {
            const res = await fetch('/api/admin/data-health');
            if (!dataHealthPoll.isCurrent(seq)) return;
            if (!res.ok) {
                if (!dataHealthPoll.scheduleRetry(() => loadDataHealth(), 2500)) {
                    dataHealthState.connectionStatus = 'unknown';
                    dataHealthState.lastError = `狀態查詢失敗 (HTTP ${res.status})`;
                }
                return;
            }
            const data = await parseJsonSafe(res);
            if (!dataHealthPoll.isCurrent(seq)) return;
            if (!data.success) return;
            dataHealthPoll.resetErrors();
            dataHealthState.connectionStatus = 'ok';
            dataHealthState.lastError = '';
            Object.assign(dataHealthState, data.status || {});
            dataHealthState.report = data.report || (data.status && data.status.report) || null;
            if (dataHealthState.running || dataHealthState.repairing) {
                dataHealthPoll.timer = setTimeout(() => loadDataHealth(), 2000);
            }
            const report = dataHealthState.report;
            if (promptIfNeeded && report && report.needs_repair && !report.acknowledged) {
                showDataHealthModal.value = true;
            }
        } catch (e) {
            if (!dataHealthPoll.isCurrent(seq)) return;
            console.warn('data health load failed', e);
            if (!dataHealthPoll.scheduleRetry(() => loadDataHealth(), 2500)) {
                dataHealthState.connectionStatus = 'unknown';
                dataHealthState.lastError = '無法連線查詢資料健康狀態';
            }
        }
    };

    const scanDataHealth = async () => {
        if (pendingActions.healthScan || dataHealthState.running) return;
        pendingActions.healthScan = true;
        dataHealthState.running = true;
        dataHealthState.message = '檢查中...';
        try {
            const { res, data } = await postIdempotent('/api/admin/data-health/scan', {}, 'health-scan');
            if (res.status === 202) {
                const runId = extractRunId(data);
                if (runId) dataHealthState.run_id = runId;
                dataHealthState.running = true;
                loadDataHealth();
            } else if (res.ok && data.success) {
                Object.assign(dataHealthState, data.status || {});
                dataHealthState.report = data.report;
                dataHealthState.running = false;
            } else {
                dataHealthState.running = false;
                dataHealthState.message = data.error || `檢查失敗 (HTTP ${res.status})`;
                alert(dataHealthState.message);
            }
        } catch (e) {
            dataHealthState.running = false;
            dataHealthState.message = '連線錯誤';
            alert('連線錯誤');
        } finally {
            pendingActions.healthScan = false;
            if (!dataHealthState.repairing && dataHealthState.phase !== 'scanning') {
                dataHealthState.running = false;
            }
        }
    };

    const acknowledgeDataHealth = async () => {
        if (pendingActions.healthAck) return;
        pendingActions.healthAck = true;
        try {
            const { res, data } = await postIdempotent(
                '/api/admin/data-health/ack',
                { report_id: dataHealthState.report && dataHealthState.report.id },
                'health-ack'
            );
            if (!res.ok || !data.success) {
                alert('確認失敗，請稍後再試: ' + (data.error || `HTTP ${res.status}`));
                return;
            }
            if (data.report) {
                dataHealthState.report = data.report;
            } else if (dataHealthState.report) {
                dataHealthState.report.acknowledged = true;
            }
            showDataHealthModal.value = false;
        } catch (e) {
            alert('連線錯誤，確認未儲存');
        } finally {
            pendingActions.healthAck = false;
        }
    };

    const repairDataHealth = async () => {
        if (pendingActions.healthRepair || dataHealthState.repairing) return;
        if (!confirm('確認執行背景更新修復缺漏？過程可隨時喺此視窗查看進度。')) return;
        pendingActions.healthRepair = true;
        try {
            const body = {};
            if (dataHealthState.report && dataHealthState.report.id) {
                body.report_id = dataHealthState.report.id;
            }
            if (dataHealthState.report && dataHealthState.report.data_generation) {
                body.data_generation = dataHealthState.report.data_generation;
            }
            const { res, data } = await postIdempotent('/api/admin/data-health/repair', body, 'health-repair');
            const runId = extractRunId(data);
            if (res.status === 202 || data.success) {
                Object.assign(dataHealthState, data.status || {});
                dataHealthState.repairing = true;
                if (runId) dataHealthState.run_id = runId;
                showDataHealthModal.value = true;
                loadDataHealth();
            } else if (res.status === 409) {
                dataHealthState.repairing = true;
                if (runId) dataHealthState.run_id = runId;
                dataHealthState.message = data.message || data.error || '已有修復或更新任務執行中，已接續追蹤';
                showDataHealthModal.value = true;
                loadDataHealth();
            } else {
                alert(data.message || data.error || '無法開始修復');
            }
        } catch (e) {
            alert('連線錯誤');
        } finally {
            pendingActions.healthRepair = false;
        }
    };

    const loadProvisionalCards = async () => {
        try {
            const res = await fetch('/api/admin/provisional/list');
            const data = await res.json();
            if (data.success) provisionalList.value = data.cards || [];
        } catch (e) {
            console.warn(e);
        }
    };

    const cardBindings = ref([]);
    const loadCardBindings = async () => {
        try {
            const res = await fetch('/api/admin/card-bindings');
            const data = await res.json();
            if (data.success) cardBindings.value = data.bindings || [];
        } catch (e) {
            console.warn(e);
        }
    };

    const reviewCardBinding = async (item, action) => {
        let twCardId = item.tw_card_id;
        if (action === 'reassign') {
            twCardId = prompt('輸入要改綁的中文 card_id', item.tw_card_id || '');
            if (!twCardId) return;
            action = 'approve';
        }
        try {
            const res = await fetch('/api/admin/card-bindings/review', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ id: item.id, action, tw_card_id: twCardId })
            });
            const data = await res.json();
            if (!data.success) return alert(data.message || '更新失敗');
            await loadCardBindings();
        } catch (e) {
            alert('連線錯誤');
        }
    };

        return {
        // 卡牌更新
        showUpdateModal,
        uiState,
        versionInfo,
        customUrl,
        updateState,
        
        expansionList,
        expansionGrouped,
        selectedExpansions,
        selectedRegulations,
        updateJapanese, 
        skipImages, // [新增]
        loadingExpansions,
        fetchExpansions, 

        openUpdateModal,
        checkVersion,
        startUpdate,
        
        // 用戶管理
        showAdminPanel,
        adminUsers,
        adminUsersLoading,
        adminUserSearch,
        adminStats,
        filteredAdminUsers,
        formatDate,
        openAdminPanel,
        loadAdminUsers,
        filterAdminUsers,
        toggleUserRole,
        toggleAiAccess,
        verifyUser,
        deleteUser,

        // 賽季設定
        showRegulationModal, regulationMarks, regulationLoading, regulationSaving,
        standardMarks, openRegulationModal, loadRegulationSettings,
        toggleRegulationMark, saveRegulationSettings,

        // 編輯用戶
        showEditUserModal, editUserData, editUserSaving,
        openEditUserModal, submitEditUser,

        // 推薦列表管理
        showDeckManager,
        adminDecks,
        deckManagerLoading,
        deckManagerSearch,
        deckManagerShowAll,
        filteredAdminDecks,
        showEditDeckModal,
        editDeckData,
        editDeckSaving,
        openDeckManager,
        loadAdminDecks,
        openEditDeckModal,
        saveEditDeck,
        toggleDeckPublic,
        deleteAdminDeck,

        // 牌組管理（日本/美國/City Leagues）
        showDeckAdmin,
        deckAdminTab,
        clearIdMapping,
        pendingActions,
        dbStats,
        loadDbStats,
        clearAllDecks,
        mappingBotCount,
        mappingState,
        openDeckAdmin,
        openLimitlessAdmin,
        startMapping,
        pollMappingStatus,

        // 效果角色標籤
        cardRoleState,
        cardRoleQueue,
        cardRoleBatchSize,
        cardRoleRoleOptions,
        cardRoleFilterStatus,
        cardRoleFilterRole,
        cardRoleList,
        cardRoleListLoading,
        cardRoleTotal,
        cardRolePage,
        cardRolePageSize,
        cardRoleSelected,
        cardRoleAllSelected,
        openCardRolesTab,
        loadCardRoleStatus,
        startCardRoleLabeling,
        // AI 設定
        aiSettingsForm, aiSettingsLoading, aiSettingsSaving, aiSettingsMessage,
        loadAiSettings, saveAiSettings, clearAiSettings,
        pollCardRoleStatus,
        loadCardRoleList,
        toggleCardRoleSelect,
        toggleCardRoleSelectAll,
        reviewCardRoles,
        clearCardRoleQueue,
        roleBadgeClass,
        formatCardRoleParams,
        highlightCardRoleEvidence,

        showDataHealthModal,
        dataHealthState,
        openDataHealthModal,
        loadDataHealth,
        scanDataHealth,
        acknowledgeDataHealth,
        repairDataHealth,
        provisionalList,
        loadProvisionalCards,
        cardBindings,
        loadCardBindings,
        reviewCardBinding,

        // 每日 + 完整牌組更新
        dailyUpdateBotCount,
        dailyUpdateState,
        startDailyUpdate,
        loadDeckUpdateStatus,
        startGapFill,
        fullUpdateBotCount,
        fullUpdateState,
        startFullUpdate,
        limitlessIncludeBling,
        limitlessRegionGlobal,
        limitlessRegionJp,
        limitlessStaleHours,
        limitlessMaxTournaments,
        limitlessMaxDecks,
        limitlessManualTournament,
        limitlessManualDeck,
        limitlessManualState,
        limitlessUpdateState,
        startLimitlessUpdate,
        pollLimitlessUpdate,
        updateLimitlessTournament,
        updateLimitlessDeck,
        limitlessRematchState,
        limitlessRematchLimit,
        limitlessRematchTcgdex,
        limitlessRematchLanguages,
        limitlessRematchStats,
        startLimitlessRematch,
        stopLimitlessRematch,
        formatBriefRunning,
        formatBriefRun,
        formatAnnotateStatus,
        runMonthlyFormatBriefs,
        formatMetaResetting,
        formatMetaResetMessage,
        formatMetaResetOk,
        resetFormatMetaData,
        loadRematchStats,

        // ========== JP 卡牌更新 (Limitless) ==========
        jpUpdateState,
        jpTestSetCode,
        jpTestNumber,
        jpTestResult,
        jpTestCard,
        jpExpansionList,
        jpSelectedExpansions,
        jpLoadingExpansions,
        jpWorkers,
        jpDelay,
        openJPUpdateModal,
        fetchJPExpansions,
        toggleSelectAllJP,
        startJPSingleSet,
        startJPSelected,
        startJPAll,
        pollJPUpdateStatus,
        showJPUpdateModal
    };
}
