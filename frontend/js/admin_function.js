// /Pokemon/public/js/admin_function.js

function useAdminUpdate(auth = null) {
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
    
    // studio:catalog begin
    // 原入口：中文與官方 JP 共用官方卡庫；舊 JP 入口只處理 Limitless 單卡。
    const showUpdateModal = ref(false);
    const showJPUpdateModal = ref(false);
    const showDataHealthModal = ref(false);
    const uiState = ref('idle');
    const emptyVersion = () => ({ localCount: null, lastUpdate: '', officialCount: null,
        officialPages: null, diff: null, status: 'idle', checked: '', error: '' });
    const versionInfo = reactive(emptyVersion());
    const customUrl = ref('');
    const expansionList = ref([]), expansionGrouped = ref([]), selectedExpansions = ref([]);
    const selectedRegulations = ref([1, 2]), updateJapanese = ref(false), skipImages = ref(true);
    const loadingExpansions = ref(false);
    const jpTestSetCode = ref('SV8'), jpTestNumber = ref('1'), jpTestResult = ref(null);
    const jpExpansionList = ref([]), jpSelectedExpansions = ref([]), jpLoadingExpansions = ref(false);
    const jpWorkers = ref(5), jpDelay = ref(0.3);
    const provisionalList = ref([]), cardBindings = ref([]);
    const emptyTask = () => ({
        running: false, repairing: false, run_id: null, attempt: null, pipeline: '', job_status: '',
        progress: null, completed_sets: null, total_sets: null, current_set: '', steps: '',
        message: '', logs: [], result: [], details: [], report: null,
        connectionStatus: 'idle', lastError: '', checked: '', checking: false, warning: '',
        title: '未查詢', staleReport: false,
    });
    const updateState = reactive(emptyTask()), officialJPState = reactive(emptyTask());
    const jpUpdateState = reactive(emptyTask()), dataHealthState = reactive(emptyTask());
    const catalogSources = {
        tw: { state: updateState, path: '/api/crawler/status', pipelines: ['cards.tw', 'card_db'] },
        jp: { state: officialJPState, path: '/api/jp/crawler/status', pipelines: ['cards.jp', 'card_db'] },
        ljp: { state: jpUpdateState, path: '/api/limitless-jp/status', pipelines: ['cards.limitless_jp'] },
        health: { state: dataHealthState, path: '/api/admin/data-health', pipelines: ['data_health.scan', 'data_health.repair'] },
    };
    const catalogNames = { 'cards.tw': '官方繁中', 'cards.jp': '官方日文', card_db: '中日卡庫聯合任務',
        'cards.limitless_jp': 'Limitless JP 單卡', 'data_health.scan': '健康檢查', 'data_health.repair': '牌組修復' };
    const catalogLabels = { queued: '已排隊', running: '進行中', partial: '部分完成', failed: '失敗',
        succeeded: '已完成', no_change: '本次範圍未有變更', cancelled: '已取消' };
    const catalogDefaults = () => ({
        page: 'tw', denied: '', submitting: '', notice: '', error: '', preview: null,
        mode: 'sets', query: '', listBusy: false, listError: '', listNote: '',
        jpSets: [], jpCodes: [], jpSkip: true, workers: 5, delay: 0.3, first: '', last: '',
        single: '', syncBusy: false, syncResult: '', syncError: '', directory: null,
        statusFilter: 'pending', rowQuery: '', pageNumber: 1, editId: null, newId: '',
        candidate: null, candidateBusy: false, candidateError: '', reviewError: '',
    });
    const catalog = reactive(catalogDefaults());
    const catalogTask = computed(() => catalogSources[catalog.page]?.state);
    const catalogAdmin = () => !auth || auth.user?.value?.is_admin === true;
    const catalogAuthorized = computed(catalogAdmin);
    const catalogOpen = page => page === 'ljp' ? showJPUpdateModal.value :
        ['tw','jp'].includes(page) ? showUpdateModal.value : showDataHealthModal.value;
    const catalogAllows = page => catalogAdmin() && !catalog.denied &&
        (!auth || (catalogOpen(page) && catalog.page === page));
    const catalogNow = () => new Date().toISOString().slice(11,19) + ' UTC';
    let invalidReport = null;
    const catalogPoll = createPollTracker(3);
    const catalogRequests = new Map();
    const catalogPins = new Map(); // Only our accepted jobs; never a 409 holder.
    const catalogKeys = new Map(); // Retain an uncertain submission's key for explicit, identical retries.
    const catalogCount = value => Number.isSafeInteger(value) && value >= 0;
    const catalogId = id => (typeof id === 'string' || Number.isSafeInteger(id)) && /^[1-9]\d{0,17}$/.test(id);
    const catalogText = text => typeof text === 'string' ? text.replace(/https?:\/\/\S+/gi, '（網址已隱藏）').slice(0,500) : '';
    const catalogArray = value => Array.isArray(value) ? value : [];
    // studio:catalog end
    // studio:people begin
    const showAdminPanel = ref(false);
    const adminUsers = ref([]);
    const adminUsersLoading = ref(false);
    const adminUserSearch = ref('');
    const peopleList = reactive({ filter: 'all', page: 1, error: '', notice: '', slow: false });
    const peopleFilters = {
        all: { label: '全部', match: () => true },
        admin: { label: '管理員', match: u => u.role === 'admin' },
        verified: { label: '已驗證', match: u => u.is_verified === true },
        unverified: { label: '未驗證', match: u => u.is_verified === false },
    };
    const adminStats = reactive({ totalUsers: 0, adminCount: 0, verifiedCount: 0, unverifiedCount: 0 });
    function setPeople(rows) {
        adminUsers.value = rows;
        adminStats.totalUsers = rows.length;
        adminStats.adminCount = rows.filter(peopleFilters.admin.match).length;
        adminStats.verifiedCount = rows.filter(peopleFilters.verified.match).length;
        adminStats.unverifiedCount = rows.filter(peopleFilters.unverified.match).length;
    }
    const peopleCounts = computed(() => ({ all: adminStats.totalUsers, admin: adminStats.adminCount,
        verified: adminStats.verifiedCount, unverified: adminStats.unverifiedCount }));
    const filteredAdminUsers = computed(() => {
        const query = adminUserSearch.value.trim().toLowerCase();
        return adminUsers.value.filter(u => peopleFilters[peopleList.filter].match(u) &&
            (!query || [u.username, u.email, u.id].some(field => field?.toLowerCase().includes(query))));
    });
    // The API returns the entire directory. Keep the rendered (and masked) list small.
    const peoplePageSize = 25;
    const peoplePages = computed(() => Math.max(1, Math.ceil(filteredAdminUsers.value.length / peoplePageSize)));
    const peopleRows = computed(() => {
        const start = (peopleList.page - 1) * peoplePageSize;
        return filteredAdminUsers.value.slice(start, start + peoplePageSize);
    });

    const showEditUserModal = ref(false);
    const editUserData = reactive({ id: '', username: '', email: '', password: '' });
    const editUserSaving = ref(false);
    const person = reactive({ target: null, step: 'details', action: '', changes: {}, repeat: '',
        acknowledged: false, typed: '', error: '', slow: false });

    const showRegulationModal = ref(false);
    const regulationMarks = ref([]);
    const regulationLoading = ref(false);
    const regulationSaving = ref(false);
    const seasonView = reactive({ saved: [], review: false, acknowledged: false,
        error: '', notice: '', slow: false });
    const standardMarks = computed(() => regulationMarks.value.filter(m => m.is_standard).map(m => m.mark));
    const seasonDiff = computed(() => ({
        added: standardMarks.value.filter(m => !seasonView.saved.includes(m)),
        removed: seasonView.saved.filter(m => !standardMarks.value.includes(m)),
    }));
    const seasonChanged = computed(() => Boolean(seasonDiff.value.added.length || seasonDiff.value.removed.length));
    const peopleViewport = ref(null);

    // studio:people end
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

    // studio:catalog begin
    // Every channel owns its request and timeout. Aborting is an optimisation; identity
    // is rechecked after parsing too, even for a transport that ignores abort().
    function catalogAbort(channel) {
        const request = catalogRequests.get(channel);
        if (!request) return;
        catalogRequests.delete(channel);
        clearTimeout(request.timer);
        request.controller?.abort();
    }
    function catalogLeave() {
        catalogPoll.clear();
        catalogPoll.resetErrors();
        for (const key of catalogRequests.keys()) catalogAbort(key);
        for (const source of Object.values(catalogSources)) source.state.checking = false;
        catalog.preview = null;
        catalog.submitting = catalog.notice = catalog.error = '';
        catalog.query = catalog.listError = catalog.listNote = '';
        catalog.syncBusy = catalog.listBusy = false;
        if (catalog.directory) catalog.directory.checking = false;
        catalog.syncResult = catalog.syncError = '';
        loadingExpansions.value = jpLoadingExpansions.value = false;
        catalog.mode = 'sets';
        customUrl.value = catalog.first = catalog.last = catalog.single = '';
        jpTestResult.value = null;
        if (versionInfo.status === 'checking') Object.assign(versionInfo, emptyVersion());
        uiState.value = 'idle';
        catalogResetRows();
    }
    function catalogReset(reason = '') {
        catalogLeave();
        invalidReport = null;
        catalogPins.clear();
        catalogKeys.clear();
        for (const source of Object.values(catalogSources)) Object.assign(source.state, emptyTask());
        Object.assign(catalog, catalogDefaults(), { denied: reason });
        Object.assign(versionInfo, emptyVersion());
        for (const list of [expansionList, expansionGrouped, selectedExpansions, jpExpansionList, jpSelectedExpansions]) list.value = [];
        selectedRegulations.value = [1,2];
        skipImages.value = true;
        updateJapanese.value = false;
        jpWorkers.value = 5;
        jpDelay.value = 0.3;
        jpTestSetCode.value = 'SV8';
        jpTestNumber.value = '1';
    }
    function catalogClose() {
        showUpdateModal.value = showJPUpdateModal.value = showDataHealthModal.value = false;
        catalogLeave();
    }
    if (typeof Vue.watch === 'function') {
        for (const flag of [showUpdateModal, showJPUpdateModal, showDataHealthModal]) {
            Vue.watch(flag, open => { if (!open) catalogLeave(); }, { flush: 'sync' });
        }
        if (auth) Vue.watch([() => auth.authGeneration?.value, () => auth.user?.value?.id, () => auth.user?.value?.is_admin], () => {
            catalogClose();
            catalogReset();
        }, { flush: 'sync' });
    }
    if (typeof Vue.onBeforeUnmount === 'function' && Vue.getCurrentInstance?.()) Vue.onBeforeUnmount(catalogLeave);

    async function catalogIO(page, channel, work, fail, finish, timeout = 20000) {
        if (!catalogAllows(page)) return;
        catalogAbort(channel);
        const generation = auth?.authGeneration?.value, account = auth?.user?.value?.id;
        const request = { controller: typeof AbortController === 'function' ? new AbortController() : null };
        catalogRequests.set(channel, request);
        const current = () => catalogRequests.get(channel) === request && catalogAllows(page) &&
            generation === auth?.authGeneration?.value && account === auth?.user?.value?.id;
        const send = async (path, body, key) => {
            if (!current()) throw new Error();
            const headers = {};
            const init = { cache: 'no-store', headers, signal: request.controller?.signal };
            if (body !== undefined) {
                headers['Content-Type'] = 'application/json';
                init.method = 'POST';
                init.body = JSON.stringify(body);
            }
            if (key) headers['Idempotency-Key'] = key;
            let res;
            try { res = await fetch(path, init); }
            catch { throw new Error(request.controller?.signal.aborted ? '等候逾時，請重新查詢。' : '未能連線，請檢查網絡。'); }
            if (!current()) throw new Error();
            if (res.status === 401 || res.status === 403) {
                catalogReset(res.status === 401 ? '登入已失效，請重新登入。' : '未獲管理權限，請核對帳戶。');
                throw new Error();
            }
            const data = await parseJsonSafe(res);
            if (!current()) throw new Error();
            if (!res.ok) {
                const holder = catalogText(data?.holder?.pipeline);
                const why = res.status === 409 ? `未能啟動。${holder || '另一項工作'} 正佔用資源；請稍後查狀態。` :
                    res.status === 429 ? '查詢次數已達上限，請稍後再試。' :
                    (res.status < 500 || channel === 'version' ? catalogText(data?.error || data?.message || data?.msg) : '') || '服務暫時未能處理。';
                throw Object.assign(new Error(`${why}（HTTP ${res.status}）`), { status: res.status, local: data?.local });
            }
            if (!data || typeof data !== 'object') throw new Error('回應格式不符，請重新查詢。');
            return data;
        };
        try {
            request.timer = setTimeout(() => {
                if (!current()) return;
                // Invalidate even when parsing has already started or the transport
                // ignores cancellation. A late response cannot complete a retry.
                catalogAbort(channel);
                fail(new Error('等候逾時，請重新查詢。'));
                finish?.();
            }, timeout);
            await work(send, current);
        } catch (error) {
            if (current()) fail(error);
        } finally {
            clearTimeout(request.timer);
            if (current()) { catalogRequests.delete(channel); finish?.(); }
        }
    }
    function catalogFocus(selector = '.cat-task') {
        if (typeof document === 'undefined' || typeof Vue.nextTick !== 'function') return;
        Vue.nextTick(() => {
            const node = document.querySelector('.catalog-layer ' + selector);
            node?.focus({ preventScroll: true });
            node?.scrollIntoView({ block: 'nearest' });
        });
    }
    function catalogEnter(page) {
        if (catalog.submitting || catalog.syncBusy || catalog.preview || !catalogOpen(page)) return;
        catalogLeave();
        catalog.page = page;
        if (!catalogAdmin()) { catalogReset('只限管理員使用，請核對帳戶。'); return; }
        if (catalog.denied) return;
        if (page === 'bindings') return loadCardBindings();
        if (page === 'provisional') return loadProvisionalCards();
        return catalogStatus(page);
    }
    function catalogShow(page) {
        catalogClose();
        if (page === 'ljp') showJPUpdateModal.value = true;
        else if (page === 'health') showDataHealthModal.value = true;
        else showUpdateModal.value = true;
        return catalogEnter(page);
    }
    const openUpdateModal = () => catalogShow('tw');
    const openJPUpdateModal = () => catalogShow('ljp');
    const openDataHealthModal = () => catalogShow('health');
    const pollJPUpdateStatus = () => catalogStatus('ljp');
    const pollUpdateStatus = () => catalogStatus('tw');
    const loadDataHealth = (options = {}) => {
        // Older user panels ask for an automatic prompt. Never force a second dialog.
        if (options.promptIfNeeded && !showDataHealthModal.value) return;
        return catalogStatus('health');
    };

    function catalogOutcome(summary) {
        if (!summary) return [];
        return Object.entries({ planned_count: '計劃', committed_inserted: '新增', committed_updated: '更新',
            verified_unchanged: '核實未變', quarantined_count: '隔離', failed_count: '失敗', pending_count: '待處理' })
            .filter(([key]) => catalogCount(summary[key])).map(([key,label]) => `${label} ${summary[key]}`);
    }
    function catalogDetails(data, pipeline) {
        const details = [];
        const add = (label, result) => {
            if (result) details.push(`${label}：${catalogLabels[result.status] || '未核實'}　${catalogOutcome(result).join(' · ')}`);
        };
        if (pipeline === 'card_db' || data.stages) {
            for (const [code,label] of [['tw','繁中'], ['jp','日文']]) {
                const stage = data.stages?.[code];
                const sets = catalogArray(data[code + '_new_codes']);
                if (stage) add(`${label} ${sets.join('、')}`, stage);
                else details.push(`${label}：${data[code + '_started'] === false ? '本輪未執行' : '未有分項結果'}`);
            }
        }
        add('日文名稱補充', data.supplement || data.stages?.ptcgsp);
        add('後處理', data.postprocess);
        if (data.errors && typeof data.errors === 'object' && Object.keys(data.errors).length) details.push(`未能核實來源：${Object.keys(data.errors).join('、')}`);
        if (data.failed_pages) for (const [set, info] of Object.entries(data.failed_pages)) {
            details.push(`${set}：第 ${info?.page ?? '未知'} 頁未完成（${info?.status || '未知'}）`);
        }
        const ids = Array.isArray(data.failed_ids) ? data.failed_ids : Object.keys(data.failed_ids || {});
        if (ids.length) details.push(`失敗 ID（${ids.length}）：${ids.slice(0,50).join('、')}${ids.length > 50 ? '…' : ''}`);
        if (pipeline === 'cards.limitless_jp') for (const [code,stats] of Object.entries(data.sets || {})) {
            add(code + (stats?.count_mismatch ? '（張數不符）' : ''), stats);
        }
        if (data.source_report_id) {
            details.push(`報告 #${data.source_report_id} → #${data.report_id ?? '未知'}`);
            for (const [key,label] of Object.entries(catalogGaps)) {
                details.push(`${label}：${data.before_counts?.[key] ?? '未知'} → ${data.after_counts?.[key] ?? '未知'}`);
            }
        }
        return details;
    }
    // Aggregate status also covers card_db and can describe a newer or unrelated
    // task. Use the durable record for identity and outcome, the local one only for
    // matching progress/logs. Never assign a whole response over reactive state.
    async function catalogStatus(page, retry = false) {
        if (!catalogAllows(page) || catalog.submitting || !Object.hasOwn(catalogSources,page)) return;
        const { state, path, pipelines } = catalogSources[page];
        // If the durable record has disappeared, only an explicit new source
        // query may detach from it. Never silently follow a different task.
        if (!retry && catalogPins.get(page)?.missing) {
            catalogPins.delete(page);
            catalog.notice = `未能核實任務 ${state.run_id}。以下是重新查詢的來源狀態。`;
        }
        catalogPoll.clear();
        if (!retry) catalogPoll.resetErrors();
        state.checking = true;
        return catalogIO(page, 'status', async (send, current) => {
            const data = await send(path);
            if (!current()) return;
            const health = page === 'health';
            const status = health ? data.status : data;
            if ((health && data.success !== true) || !status || typeof status !== 'object' ||
                (!status.job_status && typeof (status.running ?? status.is_running) !== 'boolean')) {
                throw new Error('未能核實任務狀態。');
            }
            const pin = catalogPins.get(page);
            const run = pin?.id || status.run_id || null;
            let job;
            if (run) {
                if (!/^[\w-]{1,128}$/.test(run)) throw new Error('任務編號無效。');
                let reply;
                try { reply = await send('/api/admin/auto-update/jobs/' + encodeURIComponent(run)); }
                catch (error) {
                    if (current() && pin && error.status === 404) {
                        pin.missing = true;
                        throw new Error('找不到已接收的任務。請重試查詢來源狀態。');
                    }
                    throw error;
                }
                if (!current()) return;
                job = reply.job;
                if (!reply.success || !job || job.run_id !== run || !pipelines.includes(job.pipeline) ||
                    (pin && job.pipeline !== pin.pipeline) || !Object.hasOwn(catalogLabels, job.status) ||
                    (run === state.run_id && job.attempt < state.attempt)) throw new Error('任務或執行次數不符，未採用回應。');
            }
            const same = !job || (status.run_id === run && (!status.attempt || status.attempt === job.attempt) &&
                (!status.job_status || status.job_status === job.status));
            const local = same ? status : {};
            const phase = job?.status || local.job_status || ((local.running || local.is_running || local.repairing) ? 'running' : '');
            if (phase && !Object.hasOwn(catalogLabels, phase)) throw new Error('未能辨識任務狀態。');
            const active = ['queued','running'].includes(phase);
            const summary = active ? {} : job ? job.summary || {} : local;
            const pipeline = job?.pipeline || (pipelines.length === 1 ? pipelines[0] : '');
            const cancelled = active && !!(job?.cancel_requested_at || local.cancel_requested);
            let title = phase ? catalogLabels[phase] : '未見執行中的任務';
            if (cancelled) title = '正等候取消';
            if (summary.planned_count === 0 && ['no_change','succeeded'].includes(phase)) title = '本輪沒有計劃項目';
            const progress = phase === 'running' && local.progress > 0 && Number.isFinite(local.progress) ? Math.min(100,local.progress) : null;
            const logs = catalogArray(local.logs).map(log => catalogText(typeof log === 'string' ? log :
                `${log?.ts || log?.time || ''} ${log?.message || log?.msg || ''}`));
            const message = catalogText(active ? local.message : summary.message);
            const snapshot = { running: active, repairing: active && (pipeline === 'data_health.repair' || !!local.repairing),
                pipeline, job_status: phase, run_id: run, attempt: job?.attempt ?? local.attempt ?? null, title, progress,
                steps: active && local.total_tasks > 0 ? `${local.completed_tasks ?? '—'} / ${local.total_tasks} 項` : '',
                completed_sets: local.completed_sets, total_sets: local.total_sets, current_set: local.current_set,
                message: phase && message !== phase ? message : '', logs: health ? logs.reverse() : logs,
                result: catalogOutcome(summary), details: catalogDetails(summary, pipeline), checked: catalogNow(),
                lastError: '', connectionStatus: 'ok', warning: pin && !same ? '只顯示已提交任務。其他任務請另查狀態。' : '' };
            if (health) {
                // An explicit null must not fall back to the worker's cached report.
                const report = Object.hasOwn(data,'report') ? data.report : local.report;
                if (report != null && (typeof report !== 'object' || Array.isArray(report))) throw new Error('報告格式不符。');
                if (report && catalogId(state.report?.id) && Number(report.id) < Number(state.report.id)) throw new Error('收到較舊報告，請重新查詢。');
                snapshot.report = report || null;
                snapshot.staleReport = !!(report?.error || (invalidReport && invalidReport === report?.id) || local.phase === 'error' ||
                    (summary.report_id && (!report || Number(report.id) < Number(summary.report_id))));
            }
            Object.assign(state, snapshot);
            if (page === 'tw') uiState.value = active ? 'updating' : 'idle';
            catalogPoll.resetErrors();
            if (!active) catalogPins.delete(page);
            else catalogPoll.timer = setTimeout(() => catalogStatus(page, true), 2500);
        }, error => {
            state.connectionStatus = 'unknown';
            const retrying = !catalogPins.get(page)?.missing && error.status !== 429 && catalogPoll.scheduleRetry(() => catalogStatus(page, true), 2000);
            state.lastError = `${error.message} ${retrying ? '稍後自動重試。' : '已停止查詢，請手動重試。'}`;
        }, () => { state.checking = false; });
    }

    function catalogAsk(page, title, lines, action, submit) {
        if (!catalogAllows(page) || catalog.preview || catalog.submitting || catalog.syncBusy) return;
        if (typeof document === 'undefined') {
            if (typeof confirm === 'function' && confirm([title, ...lines].join('\n'))) return submit();
            return;
        }
        const trigger = document.activeElement;
        catalog.preview = { page, title, lines, action, submit, dismiss() {
            catalog.preview = null;
            Vue.nextTick(() => { if (trigger?.isConnected) trigger.focus({ preventScroll: true }); });
        } };
    }
    function catalogConfirm() {
        const decision = catalog.preview;
        if (!decision || !catalogAllows(decision.page)) return;
        catalog.preview = null;
        return decision.submit();
    }
    function catalogStopStatus(page) {
        catalogPoll.clear();
        catalogAbort('status');
        catalogSources[page].state.checking = false;
    }
    function catalogBusy(page) {
        const state = catalogSources[page]?.state;
        return !!(!state || catalog.submitting || catalog.syncBusy || catalog.listBusy || state.running ||
            (auth && (state.checking || state.connectionStatus !== 'ok')));
    }
    function catalogStart(page, pipeline, path, body, title, lines, action = '確認啟動') {
        if (catalogBusy(page)) return;
        return catalogAsk(page, title, lines, action, () => {
            if (catalogBusy(page) || !catalogAllows(page)) return;
            const { state } = catalogSources[page];
            if (pipeline === 'data_health.repair' && (body.report_id !== state.report?.id ||
                body.data_generation !== state.report?.data_generation || (auth && catalogReportInfo.value.reason))) {
                catalog.error = '報告已更改，請重新核對修復計劃。';
                catalogFocus();
                return;
            }
            catalogStopStatus(page);
            catalog.error = catalog.notice = '';
            catalog.submitting = '正在提交，請勿重複啟動…';
            const signature = JSON.stringify([path,body]);
            const key = catalogKeys.get(signature) || makeIdempotencyKey(pipeline);
            catalogKeys.set(signature, key);
            catalogFocus();
            return catalogIO(page, 'submit', async (send,current) => {
                const data = await send(path, body, key);
                if (!current()) return;
                const id = data.run_id || data.status?.run_id;
                if (!id || !/^[\w-]{1,128}$/.test(id) || (!data.duplicate && !data.success && data.status !== 'success')) {
                    throw new Error('未收到有效任務編號。');
                }
                catalogKeys.delete(signature);
                catalogPins.set(page, { id, pipeline });
                // A worker or replica may still return the pre-repair report.
                // Don't offer it for a second repair after accepting this one.
                if (pipeline === 'data_health.repair') invalidReport = body.report_id;
                Object.assign(state, emptyTask(), { report: state.report, pipeline, run_id: id,
                    title: data.duplicate ? '已找到相同請求，正核對結果' : '已接收，等候執行',
                    running: true, job_status: 'queued', repairing: pipeline === 'data_health.repair' });
                if (page === 'tw') uiState.value = 'updating';
                catalog.submitting = '';
                catalogStatus(page);
            }, error => {
                if (error.status && error.status < 500) catalogKeys.delete(signature);
                else {
                    state.connectionStatus = 'unknown';
                    state.lastError = '未能確認是否已接收，請先查狀態，再決定是否重送。';
                }
                catalog.error = error.message;
                if (pipeline === 'data_health.repair' && [400,404].includes(error.status)) {
                    invalidReport = body.report_id;
                    state.staleReport = true;
                    catalog.error = '報告或資料版本未能通過核對。請重新掃描，勿重用原報告。';
                }
            }, () => { catalog.submitting = ''; });
        });
    }

    // Directory GETs are never used by open, status, terminal, or retry paths.
    // TW can schedule a write. JP and Limitless call the upstream sites directly.
    const catalogSets = computed(() => catalog.page === 'tw' ? expansionList.value :
        catalog.page === 'jp' ? catalog.jpSets : jpExpansionList.value);
    const catalogSelection = computed(() => catalog.page === 'tw' ? selectedExpansions.value :
        catalog.page === 'jp' ? catalog.jpCodes : jpSelectedExpansions.value);
    const catalogGroups = computed(() => {
        const groups = new Map(), q = catalog.query.trim().toLowerCase();
        for (const row of catalogSets.value) {
            if (!`${row.code} ${row.name} ${row.series || ''}`.toLowerCase().includes(q)) continue;
            const group = row.series || '';
            if (!groups.has(group)) groups.set(group, []);
            groups.get(group).push(row);
        }
        return Array.from(groups, ([series,expansions]) => ({series,expansions}));
    });
    function catalogToggleSets() {
        const selection = catalogSelection.value, rows = catalogSets.value;
        if (catalog.page === 'ljp') return toggleSelectAllJP();
        selection.splice(0,selection.length,...(selection.length === rows.length ? [] : rows.map(row => row.code)));
    }
    function toggleSelectAllJP() {
        jpSelectedExpansions.value = jpSelectedExpansions.value.length === jpExpansionList.value.length ? [] : jpExpansionList.value.map(e => e.code);
    }
    const catalogSetCode = code => /^[a-z0-9_-]{1,64}$/i.test(code) && code.toLowerCase() !== 'all';
    function catalogLoadSets(page) {
        if (!catalogAllows(page) || catalog.listBusy || catalog.syncBusy || catalog.submitting) return;
        const tw = page === 'tw', ljp = page === 'ljp';
        const url = tw ? '/api/crawler/expansions?snapshot=1' : ljp ? '/api/limitless-jp/sets' : '/api/jp/crawler/expansions';
        catalog.listError = '';
        catalog.listBusy = true;
        loadingExpansions.value = tw;
        jpLoadingExpansions.value = ljp;
        return catalogIO(page,'sets',async (send,current) => {
            const data = await send(url);
            if (!current()) return;
            const raw = tw ? data.success && data.expansions : ljp ? data.status === 'success' && data.sets : data;
            if (tw && Array.isArray(raw) && !raw.length) {
                expansionList.value = expansionGrouped.value = selectedExpansions.value = [];
                catalog.listNote = '';
                throw new Error('本機未有系列。請到下方進階工具同步官方目錄。');
            }
            if (!Array.isArray(raw) || !raw.length) throw new Error('未取得系列。來源可能沒有回應，或清單格式已更改。');
            const seen = new Set();
            const rows = raw.map(row => {
                const code = typeof row?.code === 'string' ? row.code.trim() : '';
                const key = ljp ? code.toUpperCase() : code;
                if (!code || code.length > 64 || (!tw && !catalogSetCode(code)) || seen.has(key)) throw new Error('系列代碼無效或重複。');
                seen.add(key);
                return { code, name: row.name || code, series: row.series || '', card_count: row.card_count };
            });
            if (tw) {
                catalogAbort('directory');
                catalog.directory = data.run_id ? { id: data.run_id, checking: false, result: '清單可能仍是舊版。' } : null;
                expansionList.value = rows;
                expansionGrouped.value = catalogArray(data.grouped);
                selectedExpansions.value = selectedExpansions.value.filter(code => seen.has(code));
            } else if (ljp) {
                jpExpansionList.value = rows;
                jpSelectedExpansions.value = jpSelectedExpansions.value.filter(code => seen.has(code.toUpperCase()));
            } else {
                catalog.jpSets = rows;
                catalog.jpCodes = catalog.jpCodes.filter(code => seen.has(code));
            }
            catalog.query = '';
            catalog.listNote = tw ? `目錄時間：${data.last_synced ? data.last_synced.replace('T',' ') + ' UTC' : '未知'}。` : `讀取於 ${catalogNow()}`;
        }, error => { catalog.listError = error.message; }, () => {
            loadingExpansions.value = jpLoadingExpansions.value = catalog.listBusy = false;
        }, 40000);
    }
    const fetchExpansions = () => catalogLoadSets('tw');
    const fetchJPExpansions = () => catalogLoadSets('ljp');
    // The catalogue refresh is NOT included in /crawler/status. Checking its
    // outcome must not reload /expansions, which could start a second refresh.
    function catalogDirectoryStatus() {
        const entry = catalog.directory;
        if (!catalogAllows('tw') || !entry || entry.checking || catalog.listBusy) return;
        entry.checking = true;
        return catalogIO('tw','directory',async (send,current) => {
            if (!/^[\w-]{1,128}$/.test(entry.id)) throw new Error('目錄任務編號無效。');
            const { success,job } = await send('/api/admin/auto-update/jobs/' + encodeURIComponent(entry.id));
            if (!current() || entry !== catalog.directory) return;
            if (!success || job?.run_id !== entry.id || job.pipeline !== 'cards.expansions' ||
                !Object.hasOwn(catalogLabels, job.status)) throw new Error('目錄任務不符。');
            const hint = ['succeeded','no_change'].includes(job.status) ? '可重讀系列以核對清單。' : '清單可能仍是舊版。';
            entry.result = `${catalogLabels[job.status]}（${catalogNow()}）。${hint}`;
        }, error => { entry.result = `未能核實目錄任務。${error.message}`; }, () => { entry.checking = false; });
    }
    function catalogSync() {
        const page = catalog.page;
        if (!['tw','jp'].includes(page) || catalogBusy(page)) return;
        return catalogAsk(page, '同步中日官方目錄？', ['連接 HK、TW 及 JP 官網，寫入系列資料，不抓卡牌詳情。',
            '共用卡庫寫入鎖。可需約 90 秒；即使部分失敗，亦可能已寫入。'], '同步目錄', () => {
            catalog.syncBusy = true;
            catalog.syncResult = catalog.syncError = '';
            return catalogIO(page, 'sync', async (send,current) => {
                const result = await send('/api/crawler/expansions/sync', {}, makeIdempotencyKey('catalog-sync'));
                if (!current()) return;
                if (!result.success || !result.stats) throw new Error('未能核實同步結果。');
                catalog.syncResult = `已同步繁中 ${result.stats.tw ?? '未知'} 個、日文 ${result.stats.jp ?? '未知'} 個系列。請另行讀取清單。`;
            }, error => { catalog.syncError = `${error.message} 未能核實兩個目錄的寫入結果。`; }, () => { catalog.syncBusy = false; }, 105000);
        });
    }
    function catalogMode(mode) {
        catalog.mode = mode;
        customUrl.value = catalog.first = catalog.last = '';
        catalogSelection.value.splice(0);
        catalog.query = '';
    }
    const checkVersion = () => {
        if (!catalogAllows('tw') || versionInfo.status === 'checking') return;
        uiState.value = 'checking';
        Object.assign(versionInfo,{ status: 'checking', officialCount: null, officialPages: null, diff: null, error: '' });
        const local = meta => {
            // load_local_meta returns 0 / N/A for a missing or unreadable file.
            // That is not evidence of an empty collection.
            const available = meta?.last_update !== 'N/A' && catalogCount(meta?.total_cards);
            versionInfo.localCount = available ? meta.total_cards : null;
            versionInfo.lastUpdate = available ? meta.last_update || '' : '';
        };
        return catalogIO('tw','version', async (send,current) => {
            const data = await send('/api/admin/check_version');
            if (!current()) return;
            const total = data.official?.total_cards;
            if (!data.success || data.status === 'unknown' || !catalogCount(total)) {
                throw Object.assign(new Error('未取得可靠的 TW 列表總數。'), { local: data.local });
            }
            local(data.local);
            versionInfo.status = 'ok';
            versionInfo.officialCount = total;
            versionInfo.officialPages = data.official.total_pages || null;
            versionInfo.diff = versionInfo.localCount === null ? null : total - versionInfo.localCount;
        }, error => {
            if (error.local) local(error.local);
            versionInfo.status = 'unknown';
            versionInfo.error = error.message;
        }, () => {
            versionInfo.checked = catalogNow();
            uiState.value = updateState.running ? 'updating' : 'ready';
        });
    };
    function catalogLimits(workers,delay) {
        if (!Number.isInteger(workers) || workers < 1 || workers > 20) return '同時連線數須為 1 至 20 的整數。';
        if (!Number.isFinite(delay) || delay < 0.1 || delay > 5) return '請求間隔須為 0.1 至 5 秒。';
        return '';
    }
    function catalogFormError(page, mode) {
        if (mode === 'sets') {
            const codes = page === 'tw' ? selectedExpansions.value : page === 'ljp' ? jpSelectedExpansions.value : catalog.jpCodes;
            if (!codes.length || codes.length > 500) return '請選取 1 至 500 個系列。';
            if (page === 'tw' && (!selectedRegulations.value.length || selectedRegulations.value.some(r => ![1,2].includes(r)))) return '請至少選擇一種賽制。';
        } else if (mode === 'url') {
            const value = customUrl.value.trim();
            if (!value) return '請填寫官方搜尋網址。';
            if (!/^https?:\/\/asia\.pokemon-card\.com(?::(?:80|443))?(?:\/[^\s\\]*)?$/i.test(value)) return '只接受 asia.pokemon-card.com 的 HTTP 或 HTTPS 網址，不可包含帳密或非標準連接埠。';
        } else if (mode === 'range') {
            const { first,last } = catalog;
            if (![first,last].every(v => Number.isInteger(v) && v >= 1 && v <= 999999) || first > last || last - first >= 100000) {
                return 'ID 須為 1 至 999999，終點不可早於起點，每次最多 100000 個。';
            }
        }
        if (page === 'jp') return catalogLimits(catalog.workers,catalog.delay);
        if (page === 'ljp') return catalogLimits(jpWorkers.value,jpDelay.value);
        return '';
    }
    const catalogInvalid = computed(() => catalogFormError(catalog.page, catalog.mode));
    const catalogImagePlan = skip => skip ? '不下載圖片' : '一併下載圖片，需額外時間和儲存空間';
    const startUpdate = () => {
        // Direct legacy callers can still supply customUrl without first selecting a UI mode.
        const url = catalog.mode === 'url' || !auth ? customUrl.value.trim() : '';
        if (catalogFormError('tw',url ? 'url' : catalog.mode)) return;
        const codes = url ? [] : [...selectedExpansions.value];
        const regs = url ? [1,2] : [...selectedRegulations.value];
        const body = { target_expansion_codes: codes, target_regulations: regs,
            update_japanese: !!updateJapanese.value, skip_images: !!skipImages.value };
        if (url) body.custom_url = url;
        const lines = url ? [`只按此網址的搜尋條件，寫入 CUSTOM 系列：${url}`] :
            [`${codes.length} 個系列：${codes.join('、')}`, `賽制：${regs.map(n => n === 1 ? '標準' : '開放').join('、')}`];
        lines.push(catalogImagePlan(body.skip_images));
        if (body.update_japanese) lines.push('另用 ptcgsp 補日文名稱及 ID，涵蓋全庫最多 500 張。');
        return catalogStart('tw','cards.tw','/api/crawler/start',body,'補抓官方繁中卡？',lines);
    };
    function catalogStartOfficialJP() {
        const { mode,workers,delay,first,last,jpSkip } = catalog;
        if (catalogInvalid.value || !['sets','range'].includes(mode)) return;
        const body = { mode, workers, delay, skip_images: jpSkip };
        if (mode === 'range') Object.assign(body,{ start_id: first, end_id: last });
        else body.expansions = [...catalog.jpCodes];
        return catalogStart('jp','cards.jp','/api/jp/crawler/start',body,'補抓官方日文卡？',[
            mode === 'range' ? `核對 ID ${first} 至 ${last}，共 ${last-first+1} 個，補抓缺漏。` : `共 ${body.expansions.length} 個系列：${body.expansions.join('、')}`,
            catalogImagePlan(jpSkip), `${workers} 條連線 · 間隔 ${delay} 秒`,
        ]);
    }
    const catalogJPTotal = sets => sets.length && sets.every(s => catalogCount(s.card_count) && s.card_count > 0) ?
        sets.reduce((n,s) => n+s.card_count,0) + ' 張' : '張數未知';
    const catalogJPSelected = computed(() => jpExpansionList.value.filter(row => jpSelectedExpansions.value.includes(row.code)));
    function catalogLJP(body, scope) {
        const workers = jpWorkers.value, delay = jpDelay.value;
        if (catalogLimits(workers,delay)) return;
        return catalogStart('ljp','cards.limitless_jp','/api/limitless-jp/start',{...body, workers, delay},
            body.mode === 'all' ? '補抓 Limitless 全部日文系列？' : '從 Limitless 補抓日文卡？',
            [scope, `${workers} 條連線 · 間隔 ${delay} 秒`, '寫入日文卡庫，不更新官方目錄或賽事牌組。']);
    }
    const startJPSingleSet = (setCode,cardCount) => {
        const target = String(setCode || '').trim().toUpperCase();
        if (!catalogSetCode(target)) return;
        return catalogLJP({ mode: 'sets', target, card_count: cardCount }, `單一系列 ${target} · ${cardCount ? cardCount + ' 張' : '張數以來源為準'}`);
    };
    const startJPSelected = () => {
        if (catalogFormError('ljp','sets')) return;
        const targets = [...jpSelectedExpansions.value], rows = catalogJPSelected.value;
        const card_counts = Object.fromEntries(rows.filter(r => r.card_count > 0).map(r => [r.code,r.card_count]));
        return catalogLJP({mode: 'sets', targets, card_counts}, `${targets.length} 個系列（${catalogJPTotal(rows)}）：${targets.join('、')}`);
    };
    const startJPAll = () => {
        const rows = jpExpansionList.value;
        if (!rows.length || catalog.listError) return;
        return catalogLJP({ mode: 'all' }, `預覽 ${rows.length} 個系列 · ${catalogJPTotal(rows)}。執行時重新讀取全部系列，不受已選項目限制，可能需時數小時。`);
    };
    const jpTestCard = () => {
        if (!catalogAllows('ljp') || jpTestResult.value?.loading) return;
        const set_code = jpTestSetCode.value.trim().toUpperCase(), number = String(jpTestNumber.value).trim();
        if (!catalogSetCode(set_code) || !catalogSetCode(number)) {
            jpTestResult.value = { status: 'error', msg: '請輸入系列代碼及編號，只可用英文字母、數字、- 或 _。' };
            return;
        }
        jpTestResult.value = { loading:true };
        return catalogIO('ljp','test',async (send,current) => {
            const data = await send('/api/limitless-jp/test',{set_code,number});
            if (!current()) return;
            if (data.status !== 'success' || !data.card?.name) throw new Error(catalogText(data.msg) || '未能解析單卡。');
            jpTestResult.value = data;
        }, error => { jpTestResult.value = { status: 'error', msg: error.message }; });
    };
    // studio:catalog end
    // studio:people begin
    // Each dialog owns its reads, writes and timers. Never trust abort alone: a
    // response (including a delayed JSON body or 403) can outlive its account.
    const peopleActor = () => auth?.user?.value;
    const peopleAllowed = computed(() => {
        const u = peopleActor();
        return Boolean(u?.id && u.is_admin === true && (!u.role || u.role === 'admin'));
    });
    const peopleIdentity = () => JSON.stringify([auth?.authGeneration?.value, peopleActor()?.id,
        peopleActor()?.is_admin, peopleActor()?.role]);
    let peopleOwner = null;
    const peopleCurrent = () => peopleAllowed.value && peopleIdentity() === peopleOwner;
    const peopleSelf = u => String(peopleActor()?.id) === String(u.id);
    const peopleLastAdmin = u => u.role === 'admin' && adminStats.adminCount <= 1;
    const usersPath = '/api/admin/users';
    const seasonPath = '/api/admin/regulation-settings';
    const peopleScopes = {
        list: { open: showAdminPanel, busy: adminUsersLoading, state: peopleList },
        edit: { open: showEditUserModal, busy: editUserSaving, state: person },
        season: { open: showRegulationModal, busy: regulationLoading, state: seasonView },
    };
    const stopPeopleTask = scope => {
        const request = scope.request;
        scope.request = null;
        if (request) {
            clearTimeout(request.slowTimer);
            clearTimeout(request.timer);
            request.controller.abort();
        }
        scope.busy.value = false;
        scope.state.slow = false;
        if (scope === peopleScopes.season) regulationSaving.value = false;
    };
    const clearPeoplePassword = () => { editUserData.password = person.repeat = ''; };
    let personTrigger = null;
    const resetPerson = () => {
        const sent = peopleScopes.edit.request?.sent;
        const trigger = personTrigger;
        personTrigger = null;
        stopPeopleTask(peopleScopes.edit);
        clearPeoplePassword();
        Object.assign(editUserData, { id: '', username: '', email: '' });
        Object.assign(person, { target: null, step: 'details', action: '', changes: {},
            typed: '', acknowledged: false, error: '' });
        if (sent && showAdminPanel.value) {
            setPeople([]);
            peopleList.error = '已送出要求，但結果未明。請重新載入核對，勿重複提交。';
        }
        // Some browsers blur the originating row as soon as the list becomes inert,
        // before the shell's dialog observer gets to capture the focused element.
        if (trigger) Vue.nextTick?.(() => {
            if (trigger.isConnected && !trigger.closest('[inert]') && peopleCurrent()) trigger.focus({ preventScroll: true });
        });
    };
    const resetSeason = () => {
        if (peopleScopes.season.request?.sent && showAdminPanel.value) {
            peopleList.notice = '賽季設定已送出，請重新開啟賽季設定核對結果。';
        }
        stopPeopleTask(peopleScopes.season);
        regulationMarks.value = [];
        Object.assign(seasonView, { saved: [], review: false, acknowledged: false, error: '', notice: '' });
    };
    const resetPeopleList = () => {
        stopPeopleTask(peopleScopes.list);
        showEditUserModal.value = showRegulationModal.value = false;
        setPeople([]);
        adminUserSearch.value = '';
        Object.assign(peopleList, { filter: 'all', page: 1, error: '', notice: '' });
    };
    const closePeople = () => {
        peopleOwner = null;
        showAdminPanel.value = showEditUserModal.value = showRegulationModal.value = false;
    };
    const peopleFocus = id => Vue.nextTick?.(() => {
        if (typeof document === 'undefined') return;
        const el = document.getElementById(id);
        if (!el || el.closest('[inert]')) return;
        el.focus({ preventScroll: true });
        if (el.getAttribute('role') === 'alert') el.scrollIntoView({ block: 'nearest' });
    });
    // Mobile keyboards may resize only the visual viewport, not 100dvh.
    function fitPeopleViewport() {
        const vp = window.visualViewport;
        peopleViewport.value = vp && vp.scale === 1 ? { height: `${vp.height}px`, top: `${vp.offsetTop}px` } : null;
        const input = document.activeElement;
        if (input?.matches('.people-layer input')) Vue.nextTick(() => input.scrollIntoView({ block: 'nearest' }));
    }
    if (typeof Vue.watch === 'function') {
        const sync = { flush: 'sync' };
        Vue.watch(peopleIdentity, closePeople, sync);
        Vue.watch(showAdminPanel, open => { if (!open) resetPeopleList(); }, sync);
        Vue.watch(showEditUserModal, open => { if (!open) resetPerson(); }, sync);
        Vue.watch(showRegulationModal, open => { if (!open) resetSeason(); }, sync);
        if (typeof window !== 'undefined' && window.visualViewport) {
            Vue.watch(() => showAdminPanel.value || showRegulationModal.value, (open, _, cleanup) => {
                if (!open) return;
                fitPeopleViewport();
                const vp = window.visualViewport;
                vp.addEventListener('resize', fitPeopleViewport);
                vp.addEventListener('scroll', fitPeopleViewport);
                cleanup(() => {
                    vp.removeEventListener('resize', fitPeopleViewport);
                    vp.removeEventListener('scroll', fitPeopleViewport);
                });
            });
        }
        if (Vue.getCurrentInstance?.()) Vue.onBeforeUnmount?.(closePeople);
    }

    function denyPeople(status) {
        const seasonOnly = !showAdminPanel.value && showRegulationModal.value;
        resetPeopleList();
        const message = status === 401 ? '登入已失效，請重新登入。' : '沒有管理員權限，請核對登入帳戶。';
        if (seasonOnly) {
            showRegulationModal.value = true;
            seasonView.error = message;
        } else {
            peopleList.error = message;
        }
    }
    const peopleProblem = (message, status = 0, rejected = false) =>
        Object.assign(new Error(message), { safe: true, status, rejected });
    // update_profile can return raw database errors. Only relay known, public messages.
    function peopleFailure(status, message) {
        const known = ['用戶名稱已被使用', 'Email 已被使用', '無法移除最後一位管理員', '無法刪除最後一位管理員', '用戶不存在'];
        const fallback = { 400: '資料未獲接納，請核對輸入。', 404: '找不到這個帳戶。',
            409: '資料有衝突，請重新核對。', 429: '要求過於頻密，請稍後再試。', 503: '服務暫時無法使用。' };
        return known.includes(message) ? message.replace('Email', '電郵') + '。' :
            fallback[status] || (status >= 400 ? `伺服器未能完成要求（HTTP ${status}）。` : '伺服器回應不完整。');
    }
    async function peopleFetch(job, url, method = 'GET', body) {
        if (!job.current()) throw peopleProblem('視窗已關閉。');
        const init = { method, signal: job.controller.signal, cache: 'no-store' };
        if (method !== 'GET') {
            init.headers = { 'Content-Type': 'application/json' };
            init.body = JSON.stringify(body);
            job.sent = true;
        }
        job.timer = setTimeout(() => job.controller.abort(), method === 'GET' ? 15000 : 45000);
        try {
            const res = await fetch(url, init);
            const data = await parseJsonSafe(res);
            if (job.controller.signal.aborted || !job.current()) throw peopleProblem('連線逾時。');
            if (!res.ok || res.status !== 200 || data?.success !== true) {
                // A 5xx may be returned after a commit. Never offer to repeat an
                // uncertain write against the previous snapshot.
                throw peopleProblem(peopleFailure(res.status, data?.error), res.status,
                    res.status >= 400 && res.status < 500 && data?.success === false);
            }
            return data;
        } finally { clearTimeout(job.timer); }
    }
    async function runPeopleTask(scope, work, failed, saving = false) {
        if (!scope.open.value || !peopleCurrent()) return;
        stopPeopleTask(scope);
        const job = { controller: new AbortController(), sent: false,
            current: () => scope.request === job && scope.open.value && peopleCurrent() };
        scope.request = job;
        if (saving) regulationSaving.value = true;
        else scope.busy.value = true;
        scope.state.error = '';
        job.slowTimer = setTimeout(() => { if (job.current()) scope.state.slow = true; }, 3000);
        try {
            await work(job);
        } catch (error) {
            if (!job.current()) return;
            if (error.status === 401 || error.status === 403) return denyPeople(error.status);
            const message = job.controller.signal.aborted ? '連線逾時。' :
                error.safe ? error.message : '連線中斷，請檢查網絡。';
            failed(message, job, error);
        } finally {
            if (scope.request === job) stopPeopleTask(scope);
        }
    }

    // Directory. A new read supersedes the previous one, never a pending write.
    function peopleMaskEmail(email) {
        const at = email?.lastIndexOf('@') ?? -1;
        if (!email) return '未提供電郵';
        return at > 0 ? Array.from(email)[0] + '•••' + email.slice(at) : '•••';
    }
    function peopleRole(u) {
        return u.role === 'admin' ? '管理員' : u.role === 'user' ? '一般用戶' : '角色未知';
    }
    function peopleVerified(u) {
        return u.is_verified === true ? '已驗證' : u.is_verified === false ? '未驗證' : '驗證狀態未知';
    }
    function peopleAI(u) {
        if (u.role === 'admin') return '一直可用';
        return u.ai_enabled === true ? '已啟用' : u.ai_enabled === false ? '已停用' : '權限未知';
    }
    function peopleDate(value, full = false) {
        if (!value || !Number.isFinite(new Date(value).getTime())) return '日期不詳';
        return full ? formatDate(value) : new Date(value).toLocaleDateString('zh-HK', {year:'numeric',month:'2-digit',day:'2-digit'});
    }
    const peoplePage = n => {
        peopleList.page = Math.max(1, Math.min(n, peoplePages.value));
        Vue.nextTick?.(() => globalThis.document?.getElementById('people-results')?.scrollTo(0, 0));
    };
    const filterAdminUsers = () => peoplePage(1);
    const clearPeopleFilter = () => {
        adminUserSearch.value = '';
        peopleList.filter = 'all';
        filterAdminUsers();
        peopleFocus('people-search');
    };
    async function readPeople(job) {
        const { users } = await peopleFetch(job, usersPath);
        const ids = new Set();
        if (!Array.isArray(users)) throw peopleProblem('用戶清單不完整。');
        for (const u of users) {
            if (typeof u?.id !== 'string' || !u.id || ids.has(u.id) || typeof u.username !== 'string' ||
                (u.email != null && typeof u.email !== 'string')) throw peopleProblem('用戶資料不完整。');
            ids.add(u.id);
            if (peopleSelf(u) && u.role !== 'admin') throw peopleProblem('', 403);
        }
        return users;
    }
    const loadAdminUsers = async () => {
        if (!showAdminPanel.value || showEditUserModal.value || showRegulationModal.value || !peopleCurrent()) return;
        peopleList.notice = '';
        await runPeopleTask(peopleScopes.list, async job => {
            const users = await readPeople(job);
            if (!job.current()) return;
            setPeople(users);
            peoplePage(peopleList.page);
        }, message => { setPeople([]); peopleList.error = message; });
    };
    const openAdminPanel = async () => {
        if (editUserSaving.value || regulationSaving.value) return;
        resetPeopleList();
        peopleOwner = peopleIdentity();
        showAdminPanel.value = true;
        if (!peopleCurrent()) return denyPeople(peopleActor() ? 403 : 401);
        await loadAdminUsers();
    };

    // Open from an actual directory row, not a caller-supplied copy. Keep an
    // immutable baseline for previews and check it again just before writing.
    const samePerson = (a, b) => a && b && ['id','username','email','role','ai_enabled','is_verified','created_at']
        .every(key => a[key] === b[key]);
    const canChangePerson = (u, action) => {
        if (!u || !peopleCurrent() || peopleSelf(u) || !['user','admin'].includes(u.role)) return false;
        if (action === 'verify') return u.is_verified === false;
        if (action === 'ai') return typeof u.ai_enabled === 'boolean';
        if (action === 'role' || action === 'delete') return !peopleLastAdmin(u);
        return action === 'profile' || action === 'password';
    };
    const openEditUserModal = (targetUser, trigger = null) => {
        if (!peopleCurrent() || !showAdminPanel.value || adminUsersLoading.value || editUserSaving.value ||
            showRegulationModal.value || peopleList.error) return;
        const u = adminUsers.value.find(row => row.id === targetUser?.id);
        if (!samePerson(u, targetUser)) return;
        resetPerson();
        personTrigger = trigger;
        peopleList.notice = '';
        person.target = Object.freeze({ ...u });
        Object.assign(editUserData, { id: u.id, username: u.username, email: u.email || '' });
        showEditUserModal.value = true;
    };
    const personLabel = (u, action) => {
        if (action === 'ai') return (u.ai_enabled ? '停用' : '啟用') + (u.role === 'admin' ? '一般用戶 AI' : ' AI 助手');
        if (action === 'role') return u.role === 'admin' ? '改為一般用戶' : '設為管理員';
        return { details: '用戶詳情', verify: '手動驗證', profile: '編輯資料', password: '重設密碼', delete: '刪除帳戶' }[action];
    };
    const personStep = step => {
        if (editUserSaving.value || !showEditUserModal.value || !peopleCurrent()) return;
        if (step !== 'details' && !canChangePerson(person.target, step)) return;
        clearPeoplePassword();
        Object.assign(person, { step, action: '', error: '', acknowledged: false, typed: '', changes: {} });
        if (step === 'details') {
            editUserData.username = person.target.username;
            editUserData.email = person.target.email || '';
        }
        peopleFocus('person-heading');
    };
    function reviewPerson(u, action, changes = {}) {
        if (editUserSaving.value || !canChangePerson(u, action)) return;
        if (!showEditUserModal.value) openEditUserModal(u);
        if (!showEditUserModal.value || !samePerson(person.target, u) || person.step === 'review') return;
        if (action !== 'password') clearPeoplePassword();
        Object.assign(person, { step: 'review', action, changes: Object.freeze(changes), typed: '', acknowledged: false, error: '' });
        peopleFocus('person-heading');
    }
    const toggleUserRole = u => reviewPerson(u, 'role', { role: u.role === 'admin' ? 'user' : 'admin' });
    const toggleAiAccess = u => reviewPerson(u, 'ai', { ai_enabled: !u.ai_enabled });
    const verifyUser = u => reviewPerson(u, 'verify', { is_verified: true });
    const deleteUser = u => reviewPerson(u, 'delete');
    const submitEditUser = () => {
        const u = person.target;
        if (!showEditUserModal.value || !u || u.id !== editUserData.id || editUserSaving.value) return;
        if (person.step === 'password') {
            const password = editUserData.password;
            if (password.trim() !== password) person.error = '密碼開首和結尾不可有空格。';
            else if (Array.from(password).length < 6) person.error = '新密碼須至少有 6 個字元。';
            else if (person.repeat !== password) person.error = '兩次輸入的密碼不相符。';
            else return reviewPerson(u, 'password');
            return peopleFocus('person-error');
        }
        if (person.step !== 'profile') return;
        const changes = {};
        const username = editUserData.username.trim();
        const email = editUserData.email.trim();
        if (username !== u.username.trim()) changes.username = username;
        if (email !== (u.email || '').trim()) changes.email = email;
        if (!username) person.error = '請輸入用戶名稱。';
        else if (changes.email === '') person.error = '不能清除現有電郵，請輸入新地址。';
        else if (changes.email && !/^[^\s@]+@[^\s@]+$/.test(email)) person.error = '請輸入有效的電郵地址。';
        else if (!Object.keys(changes).length) person.error = '資料沒有改動。';
        else return reviewPerson(u, 'profile', changes);
        peopleFocus('person-error');
    };
    const personConfirmed = computed(() => {
        if (!person.target || person.step !== 'review' || editUserSaving.value) return false;
        if (person.action === 'delete') return person.typed !== '' && person.typed === (person.target.username || person.target.id);
        return person.action === 'ai' || (person.action === 'profile' && !person.changes.email) || person.acknowledged;
    });
    function finishPerson(rows, message, success = false) {
        showEditUserModal.value = false;
        setPeople(rows);
        peopleList.error = success ? '' : message;
        peopleList.notice = success ? message : '';
        peopleList.page = Math.min(peopleList.page, peoplePages.value);
        if (!success || !peopleRows.value.length) peopleFocus('people-feedback');
    }
    async function confirmPerson() {
        const { target, action, changes } = person;
        if (!personConfirmed.value || !canChangePerson(target, action) || editUserData.id !== target.id ||
            !showAdminPanel.value || !samePerson(target, adminUsers.value.find(u => u.id === target.id))) return;
        if (action === 'password' && (!editUserData.password || editUserData.password !== person.repeat)) return;
        await runPeopleTask(peopleScopes.edit, async job => {
            const fresh = await readPeople(job);
            if (!job.current()) return;
            const current = fresh.find(u => u.id === target.id);
            if (!samePerson(target, current) || (target.role === 'admin' && ['delete', 'role'].includes(action) &&
                fresh.filter(peopleFilters.admin.match).length <= 1)) {
                return finishPerson([], '帳戶或管理員人數已變更，未有提交。請重新載入核對。');
            }
            if (action === 'password') {
                const pending = peopleFetch(job, `${usersPath}/${encodeURIComponent(target.id)}`, 'PUT', { password: editUserData.password });
                clearPeoplePassword();
                await pending;
            } else if (action === 'ai' || action === 'profile') {
                await peopleFetch(job, `${usersPath}/${encodeURIComponent(target.id)}`, 'PUT', changes);
            } else {
                await peopleFetch(job, `${usersPath}/${action}`, 'POST', { user_id: target.id,
                    ...(action === 'role' ? { role: changes.role } : {}) });
            }
            if (!job.current()) return;
            job.accepted = true;
            // Profile, role and verify can return success even with zero matching rows.
            const rows = await readPeople(job);
            if (!job.current()) return;
            const updated = rows.find(u => u.id === target.id);
            const matched = action === 'delete' ? !updated : updated && Object.entries(changes).every(([k,v]) => updated[k] === v);
            job.sent = false;
            if (!matched) return finishPerson([], '最新清單與提交內容不符，未能確認變更。請重新載入核對。');
            const result = { verify: '已驗證帳戶', role: '已更新角色', delete: '已刪除帳戶',
                ai: '已更新 AI 設定', profile: '已更新資料', password: '伺服器已接納密碼重設要求' }[action];
            finishPerson(rows, `${result}：${updated?.username || target.username}`, true);
        }, (message, job, error) => {
            if (job.accepted || (job.sent && !error.rejected)) {
                return finishPerson([], `${message}要求已送出，請重新載入核對，勿重複提交。`);
            }
            job.sent = false;
            if ([404, 409].includes(error.status)) return finishPerson([], `${message}請重新載入核對。`);
            person.acknowledged = false;
            person.typed = '';
            if (action === 'password') {
                clearPeoplePassword();
                person.step = 'password';
                message += '請重新輸入密碼。';
            } else if (action === 'profile' && error.status === 400) person.step = 'profile';
            person.error = message;
            peopleFocus('person-error');
        });
    }

    // A freshly seeded database may contain only the standard letters. Conversely,
    // marks: [] plus non-empty standard_marks is the route's DB-error fallback.
    const peopleLetters = Array.from('ABCDEFGHIJKLMNOPQRSTUVWXYZ');
    const sameMarks = (a, b) => Array.isArray(a) && a.length === b.length && [...a].sort().every((v,i) => v === b[i]);
    async function readSeason(job) {
        const { marks, standard_marks } = await peopleFetch(job, seasonPath);
        if (!Array.isArray(marks) || marks.some(m => !peopleLetters.includes(m?.mark) || typeof m.is_standard !== 'boolean') ||
            new Set(marks.map(m => m.mark)).size !== marks.length) throw peopleProblem('賽季標記不完整。');
        const active = marks.filter(m => m.is_standard).map(m => m.mark).sort();
        if (!sameMarks(standard_marks, active)) throw peopleProblem('未能核實現有賽季，不能用預設值覆蓋。');
        return active;
    }
    function setSeason(saved) {
        seasonView.saved = saved;
        regulationMarks.value = peopleLetters.map(mark => ({ mark, is_standard: saved.includes(mark) }));
        seasonView.review = seasonView.acknowledged = false;
    }
    const loadRegulationSettings = async () => {
        if (!showRegulationModal.value || regulationSaving.value || !peopleCurrent()) return;
        resetSeason();
        await runPeopleTask(peopleScopes.season, async job => {
            const active = await readSeason(job);
            if (job.current()) setSeason(active);
        }, message => { seasonView.error = message; });
    };
    const openRegulationModal = async () => {
        if (showEditUserModal.value || regulationSaving.value) return;
        if (showAdminPanel.value && !peopleCurrent()) return;
        peopleOwner = peopleIdentity();
        showRegulationModal.value = true;
        if (!peopleCurrent()) return denyPeople(peopleActor() ? 403 : 401);
        await loadRegulationSettings();
    };
    const toggleRegulationMark = mark => {
        if (!peopleCurrent() || !showRegulationModal.value || regulationSaving.value || regulationLoading.value || seasonView.review) return;
        const item = regulationMarks.value.find(m => m.mark === mark);
        if (item) {
            item.is_standard = !item.is_standard;
            seasonView.notice = seasonView.error = '';
        }
    };
    const reviewSeason = show => {
        if (regulationSaving.value || !peopleCurrent() || (show && (!seasonChanged.value || !standardMarks.value.length))) return;
        seasonView.acknowledged = false;
        seasonView.review = show;
        seasonView.error = '';
        peopleFocus('season-heading');
    };
    const saveRegulationSettings = async () => {
        if (!showRegulationModal.value || regulationSaving.value || regulationLoading.value || !seasonView.review ||
            !seasonView.acknowledged || !seasonChanged.value || !standardMarks.value.length || !peopleCurrent()) return;
        const next = [...standardMarks.value];
        await runPeopleTask(peopleScopes.season, async job => {
            const active = await readSeason(job);
            if (!job.current()) return;
            if (!sameMarks(active, seasonView.saved)) {
                setSeason(active);
                seasonView.error = '賽季已由其他人更改。已載入最新設定，請重新選擇。';
                peopleFocus('season-error');
                return;
            }
            const data = await peopleFetch(job, seasonPath, 'PUT', { standard_marks: next });
            if (!job.current()) return;
            if (!sameMarks(data.standard_marks, next)) throw peopleProblem('伺服器回傳的標記與提交內容不符。');
            setSeason(next);
            job.sent = false;
            const details = [];
            if (Number.isInteger(data.regulation_version)) details.push(`版本 ${data.regulation_version}`);
            if (Number.isInteger(data.rotated_embeddings_deleted)) details.push(`已清除 ${data.rotated_embeddings_deleted} 筆 AI 向量`);
            seasonView.notice = ['已更新賽季', ...details].join(' · ');
            peopleFocus('season-heading');
        }, (message, job, error) => {
            seasonView.acknowledged = false;
            if (job.sent && !error.rejected) {
                regulationMarks.value = seasonView.saved = [];
                seasonView.review = false;
                message += '結果未明，請重新載入核對。';
            }
            job.sent = false;
            seasonView.error = message;
            peopleFocus('season-error');
        }, true);
    };

    // studio:people end
    // studio:content begin
    // 分享查閱只讀 listing，不取詳情、工作區、擁有人或原始牌表。
    const contentAdmin = computed(() => auth?.user?.value?.is_admin === true);
    const showDeckManager = ref(false);
    const adminDecks = ref([]);
    const deckManagerLoading = ref(false);
    const deckManagerSearch = ref('');
    const deckManagerShowAll = ref(false);
    const deckResult = reactive({
        confirming: false, denied: false, error: '', query: null, all: false, limited: false, incomplete: false
    });
    let listingRequest, stopListingTab, privateConfirmed = false;
    const listingQuery = () => deckManagerSearch.value.trim();
    // The server searches name OR serialized content, not the share ID. Don't
    // re-filter content matches by the few display fields we have here.
    const filteredAdminDecks = computed(() => showDeckManager.value && contentAdmin.value &&
        deckResult.query === listingQuery() && deckResult.all === deckManagerShowAll.value ? adminDecks.value : []);
    const invalidateListing = () => {
        if (listingRequest) {
            clearTimeout(listingRequest.timeout);
            listingRequest.controller?.abort();
            listingRequest = null;
        }
        adminDecks.value = [];
        deckManagerLoading.value = false;
        Object.assign(deckResult, { error: '', query: null, all: false, limited: false, incomplete: false });
    };
    const resetDeckManager = () => {
        privateConfirmed = false;
        deckResult.confirming = deckResult.denied = false;
        deckManagerSearch.value = '';
        deckManagerShowAll.value = false;
        invalidateListing();
    };
    const closeDeckManager = () => {
        showDeckManager.value = false;
        resetDeckManager();
    };
    // Some mobile browsers resize only the visual viewport above the keyboard.
    const fitContentLayer = layer => {
        const viewport = globalThis.visualViewport;
        if (!layer || !viewport) return;
        const fit = () => {
            const keyboard = viewport.scale === 1 && viewport.height < window.innerHeight - 48;
            layer.style.top = keyboard ? `${viewport.offsetTop}px` : '';
            layer.style.height = keyboard ? `${viewport.height}px` : '';
            layer.classList.toggle('sc-short', keyboard && viewport.height <= 520);
        };
        fit();
        viewport.addEventListener('resize', fit);
        viewport.addEventListener('scroll', fit);
        return () => {
            viewport.removeEventListener('resize', fit);
            viewport.removeEventListener('scroll', fit);
        };
    };
    const observeDeckManagerTab = (readTab, layer) => {
        stopListingTab?.();
        const unwatch = Vue.watch?.(readTab, closeDeckManager, { flush: 'sync' });
        const unfit = fitContentLayer(layer);
        stopListingTab = () => { unwatch?.(); unfit?.(); };
    };
    const denyListing = status => {
        resetDeckManager();
        deckResult.denied = true;
        deckResult.error = status === 401 ? '登入已失效。請關閉視窗，重新登入後再查閱。' : '權限不足。只有管理員可以查閱分享。';
    };
    // Old links may contain arbitrary image URLs. Never send an admin's
    // request to a host/path picked by the author, even as an error fallback.
    const contentImage = src => typeof src === 'string' &&
        /^\/images(?:_jp)?\/[a-z0-9][a-z0-9_.-]*\.(?:png|jpe?g|webp)$/i.test(src) ? src : '';
    const shareSummary = (row, all) => {
        if (!row || (row.is_public !== true && !(all && row.is_public === false)) ||
            row.revoked_at || row.revoked || row.is_draft || row.draft || row.draft_id ||
            [row.status, row.type, row.kind].some(value => /^(draft|revoked|deleted)$/i.test(value)) ||
            typeof row.id !== 'string' || !row.id || typeof row.name !== 'string') return null;
        return {
            id: row.id, name: row.name, is_public: row.is_public,
            release_id: typeof row.release_id === 'string' ? row.release_id : null,
            created_at: typeof row.created_at === 'string' && Number.isFinite(Date.parse(row.created_at)) ? row.created_at : null,
            count: Number.isSafeInteger(row.count) && row.count >= 0 ? row.count : null,
            preview_images: !row.read_only && Array.isArray(row.preview_images) ?
                row.preview_images.slice(0, 4).map(contentImage).filter(Boolean) : []
        };
    };
    const loadAdminDecks = async () => {
        if (!showDeckManager.value || deckResult.denied || deckResult.confirming) return;
        if (!contentAdmin.value) return denyListing(403);
        if (deckManagerShowAll.value && !privateConfirmed) deckManagerShowAll.value = false;
        const query = listingQuery(), all = deckManagerShowAll.value === true;
        const generation = auth.authGeneration?.value, owner = auth.user.value.id;
        if (listingRequest?.query === query && listingRequest.all === all) return;
        invalidateListing();
        const ticket = { query, all, controller: globalThis.AbortController ? new AbortController() : null };
        listingRequest = ticket;
        const current = () => ticket === listingRequest && showDeckManager.value && contentAdmin.value &&
            generation === auth.authGeneration?.value && owner === auth.user.value.id &&
            query === listingQuery() && all === deckManagerShowAll.value;
        deckManagerLoading.value = true;
        ticket.timeout = setTimeout(() => {
            if (!current()) return;
            invalidateListing();
            deckResult.error = '等候逾時，請檢查網絡後再試。';
        }, 20000);
        try {
            const params = new URLSearchParams();
            if (query) params.set('q', query);
            if (all) params.set('all', 'true');
            const res = await fetch(`/api/admin/decks?${params}`, { cache: 'no-store', signal: ticket.controller?.signal });
            if (!current()) return;
            if (res.status === 401 || res.status === 403) return denyListing(res.status);
            if (!res.ok) {
                deckResult.error = `未能讀取分享（HTTP ${res.status}），請稍後再試。`;
                return;
            }
            const data = await parseJsonSafe(res);
            if (!current()) return;
            if (data?.success !== true || !Array.isArray(data.decks)) {
                deckResult.error = '回應格式不符，未能核對分享。';
                return;
            }
            const rows = data.decks.slice(0, 100).map(row => shareSummary(row, all)).filter(Boolean);
            deckResult.limited = data.decks.length >= 100;
            deckResult.incomplete = rows.length !== Math.min(100, data.decks.length);
            deckResult.query = query;
            deckResult.all = all;
            adminDecks.value = rows;
        } catch {
            if (current()) deckResult.error = '未能連線，請檢查網絡後再試。';
        } finally {
            clearTimeout(ticket.timeout);
            if (listingRequest === ticket) {
                listingRequest = null;
                deckManagerLoading.value = false;
            }
        }
    };
    const openDeckManager = async () => {
        resetDeckManager();
        showDeckManager.value = true;
        await loadAdminDecks();
    };
    const changeDeckScope = all => {
        if (!showDeckManager.value || !contentAdmin.value || deckResult.denied || (all && !deckResult.confirming)) return;
        deckResult.confirming = false;
        privateConfirmed = all === true;
        deckManagerShowAll.value = privateConfirmed;
        return loadAdminDecks();
    };

    // Card entry is a view over useCardManager's ONE form. Only retain the
    // inactive mode's shared controls; never clone or persist the card draft.
    let cardForm, cardPanel, initialFields, otherMode, stopCardWatch, unfitCard;
    const cardEntry = reactive({
        step: 1, fileError: '', previewError: '', previewReady: false,
        mount(panel, form) {
            cardPanel = panel;
            unfitCard = fitContentLayer(panel.parentElement);
            cardForm = form;
            this.reset();
            initialFields = JSON.stringify(form.newCardData);
            stopCardWatch = Vue.watch?.(() => form.showAddCardModal, visible => {
                if (!visible) this.reset();
            }, { flush: 'sync' });
            window.addEventListener('beforeunload', protectCardEntry);
        },
        reset() {
            otherMode = { id: '', file: null, preview: null, step: 1, previewError: '', previewReady: false };
            this.step = 1;
            this.fileError = this.previewError = '';
            this.previewReady = false;
        },
        unmount() {
            stopCardWatch?.();
            unfitCard?.();
            unfitCard = null;
            window.removeEventListener('beforeunload', protectCardEntry);
            this.reset();
            cardPanel = cardForm = initialFields = stopCardWatch = null;
        },
        dirty() {
            return !!(cardForm?.showAddCardModal && (cardForm.newCardData.imageFile || otherMode.file || otherMode.id ||
                cardForm.sourceSearchQuery || JSON.stringify(cardForm.newCardData) !== initialFields));
        },
        leave() {
            if (!cardForm || cardForm.isSubmittingCard) return false;
            if (this.dirty() && !confirm('尚未儲存。離開會捨棄新卡和異圖的輸入及已選檔案。確定離開？')) return false;
            cardForm.closeAddCardModal();
            return true;
        },
        go(step, field) {
            if (!cardForm || cardForm.formBusy) return;
            this.step = step;
            this.fileError = '';
            const panel = cardPanel;
            Vue.nextTick(() => {
                if (!panel?.isConnected) return;
                panel.scrollTop = 0;
                panel.querySelector('.sc-body').scrollTop = 0;
                const target = panel.querySelector(field ? `#${field}` : '[aria-current="step"]');
                target?.focus();
            });
        },
        focusSkill(index) {
            Vue.nextTick(() => cardPanel?.querySelector(`#sc-skill-${index}`)?.focus());
        },
        switchMode(mode) {
            if (!cardForm || cardForm.formBusy || mode === cardForm.addCardMode) return;
            const { newCardData: data, previewImage: preview } = cardForm;
            const next = otherMode;
            otherMode = { id: data.id, file: data.imageFile, preview, step: this.step,
                previewError: data.imageFile && !preview ? '無法讀取，請重新選擇卡圖。' : this.previewError,
                previewReady: this.previewReady };
            cardForm.addCardMode = mode;
            data.id = next.id;
            data.imageFile = next.file;
            cardForm.previewImage = next.preview;
            this.previewError = next.previewError;
            this.previewReady = next.previewReady;
            this.go(next.step);
        },
        chooseFile(event) {
            const input = event.target, file = input.files?.[0];
            if (!file || !cardForm || cardForm.formBusy) return;
            this.fileError = '';
            if (!file.size || file.size > 8 * 1024 * 1024 ||
                !(file.type ? /^image\/(png|jpeg|webp)$/i.test(file.type) : /\.(png|jpe?g|webp)$/i.test(file.name))) {
                this.fileError = '檔案未採用。請選擇 8 MB 以內的 PNG、JPEG 或 WebP 靜態圖片。';
            } else {
                this.previewError = '';
                this.previewReady = false;
                cardForm.handleFileUpload(event);
            }
            // The File lives on the form, not the picker. Allow the same file again.
            input.value = '';
        },
        checkSize(image) {
            if (image.isConnected === false) return;
            if (image.naturalWidth * image.naturalHeight > 16000000) {
                this.previewReady = false;
                this.previewError = '卡圖超過 1,600 萬像素，請縮小後再選取。';
            } else this.previewReady = true;
        },
        failedPreview(image) {
            if (image.isConnected === false) return;
            this.previewReady = false;
            this.previewError = '無法預覽，請改選有效的靜態圖片。';
        },
        removeFile() {
            if (!cardForm || cardForm.formBusy) return;
            this.previewReady = false;
            cardForm.newCardData.imageFile = cardForm.previewImage = null;
            cardForm.extractMessage = this.previewError = this.fileError = '';
        },
        // Link the first missing field to its step, without changing a single
        // submitted value. The server still validates the card and provenance.
        problem(data, mode) {
            const variant = mode === 'variant', step = variant ? 2 : 1;
            if (variant && !data.sourceCardId) return [1, 'sc-source', '請選擇來源印刷。'];
            if (!data.imageFile || this.previewError) return [step, 'sc-file', this.previewError || '請選擇卡圖。'];
            if (!this.previewReady) return [step, 'sc-file', '請先確認卡圖預覽。'];
            const id = data.id.trim();
            if ((variant || id) && (!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$/.test(id) || /^\d+$|^jp/i.test(id)))
                return [step, 'sc-id', '請修正印刷 ID，純數字及 jp 字首屬保留編號。'];
            if (variant) return null;
            if (!data.name.trim()) return [1, 'sc-name', '請填寫卡名。'];
            if (data.name.trim().length > 180) return [1, 'sc-name', '卡名最多 180 個字元。'];
            const pokemon = data.type === 'Pokémon';
            if (!Number.isInteger(+data.hp) || +data.hp < (pokemon ? 1 : 0) || +data.hp > 9999)
                return [1, 'sc-hp', '請核對 HP，寶可夢須填 1 至 9999 的整數。'];
            if (pokemon && !data.element) return [1, 'sc-element', '請選擇寶可夢屬性。'];
            if (data.type === 'Energy' && !String(data.subType || '').trim()) return [1, 'sc-subtype', '請填寫能量子類別。'];
            const skills = this.skills(data);
            if (skills.some(s => ![s.name, s.damage, s.effect].some(v => String(v ?? '').trim())))
                return [2, 'sc-skills', '招式不可只有能量，請填寫名稱、傷害或效果。'];
            if (!skills.length && (pokemon || (data.type === 'Trainer' && !data.description.trim())))
                return [2, pokemon ? 'sc-skills' : 'sc-effect', pokemon ? '請填寫至少一項招式、特性或規則。' : '請填寫訓練家卡的效果或規則。'];
            return null;
        },
        skills(data) { return data.skills.filter(s => s.name || s.damage || s.effect || s.cost.length); },
        sources(rows) { return rows.filter(c => (!c.source || c.source === 'official') && !c.replaced_by); },
        hasOther() {
            if (otherMode?.file || otherMode?.id) return true;
            if (!cardForm) return false;
            if (cardForm.addCardMode === 'new') return !!cardForm.sourceSearchQuery;
            const base = { ...cardForm.newCardData, id: '', imageFile: null, sourceCardId: '', sourceName: '' };
            return JSON.stringify(base) !== initialFields;
        }
    });
    const protectCardEntry = event => {
        if (cardEntry.dirty()) {
            event.preventDefault();
            event.returnValue = '';
        }
    };
    if (typeof Vue.watch === 'function') {
        Vue.watch(showDeckManager, visible => {
            if (!visible) {
                stopListingTab?.();
                stopListingTab = null;
                resetDeckManager();
            }
        }, { flush: 'sync' });
        Vue.watch([listingQuery, deckManagerShowAll], () => {
            if (!deckManagerShowAll.value) privateConfirmed = false;
            if (!deckResult.denied) invalidateListing();
        }, { flush: 'sync' });
        if (auth) Vue.watch([() => auth.authGeneration?.value, () => auth.user?.value?.id, contentAdmin], () => {
            closeDeckManager();
            // Privilege loss is not a voluntary close (even during submission).
            if (cardForm) cardForm.showAddCardModal = false;
        }, { flush: 'sync' });
    }
    Vue.onScopeDispose?.(() => {
        stopListingTab?.();
        resetDeckManager();
    });

    // studio:content end
    // studio:sources begin
    // 兩個來源共用牌組寫入鎖，但資料日、排程和各工具的狀態不可互相代替。
    const showDeckAdmin = ref(false);
    const deckAdminTab = ref('jp');
    const sourceTools = ref(false);
    const sourceDenied = ref('');
    const sourceNotice = reactive({ text: '', warning: false });
    const sourceRisk = reactive({ acknowledged: false, phrase: '' });
    const clearIdMapping = ref(false);
    const mappingBotCount = ref(5);
    const dailyUpdateBotCount = ref(3);
    const fullUpdateBotCount = ref(5);
    const limitlessIncludeBling = ref(false);
    const limitlessRegionGlobal = ref(true);
    const limitlessRegionJp = ref(true);
    const limitlessStaleHours = ref(24);
    const limitlessMaxTournaments = ref(null);
    const limitlessMaxDecks = ref(null);
    const limitlessManualTournament = ref('');
    const limitlessManualDeck = ref('');
    const limitlessRematchLanguages = ref(['jp']);
    const limitlessRematchLimit = ref(null);
    const limitlessRematchTcgdex = ref(false);
    const limitlessRematchStats = ref(null);
    const dbStats = ref(null);
    const formatBriefRunning = ref(false);
    const formatBriefRun = ref(null);
    const formatAnnotateStatus = ref(null);
    const formatMetaResetting = ref(false);
    const formatMetaResetMessage = ref('');
    const formatMetaResetOk = ref(false);
    const updateOverview = reactive({ snapshot: null, error: '', loading: false, expired: false });
    const pipelineTitles = { card_db: '官方卡庫', 'jp_decks.daily': '奶爸日更／前頁更新', 'jp_decks.full': '奶爸全掃',
        'jp_decks.history': '奶爸歷史補漏', 'jp_decks.detail_backfill': '奶爸詳情回填',
        'jp_decks.mapping': '卡牌對照表', 'jp_decks.gap_fill': '奶爸手動補漏', limitless: 'Limitless 日更／批量更新',
        'limitless.history': 'Limitless 歷史補漏', 'limitless.rematch': 'Limitless 重新對卡',
        'limitless.tournament': '指定賽事', 'limitless.deck': '指定牌組', 'admin.clear': '清除匯入資料',
        'admin.reset_meta': '重設 Meta' };
    const pipelineStates = { disabled: '已停用', waiting: '等候派工', queued: '排隊中', running: '執行中',
        partial: '部分完成', failed: '失敗', cancelling: '停止中', cancelled: '已取消', expired: '已過期',
        succeeded: '已完成', no_change: '本批無變動', idle: '未有任務紀錄', unknown: '未知' };
    const isActiveJob = status => ['queued', 'running', 'cancelling'].includes(status);
    const blankTask = () => ({ running: false, run_id: null, status: '', message: '', progress: null,
        connectionStatus: 'unknown', lastError: '', lastResult: null });
    const dailyUpdateState = reactive(blankTask());
    const fullUpdateState = reactive(blankTask());
    const shopModes = { daily: dailyUpdateState, full: fullUpdateState, gap_fill: reactive(blankTask()),
        history: reactive(blankTask()), detail_backfill: reactive(blankTask()) };
    const mappingState = reactive(blankTask());
    const limitlessUpdateState = reactive(blankTask());
    const limitlessRematchState = reactive(blankTask());
    const limitlessManualState = reactive(blankTask());
    const sourceReads = reactive({});
    const sourceTrackers = {};
    const sourcePendingKeys = ['mapping','dailyDeck','fullDeck','gapFill','clearDecks','limitless','llTournament',
        'llDeck','rematch','stopRematch','briefs','resetMeta'];
    const sourceBusy = computed(() => sourcePendingKeys.some(key => pendingActions[key]));
    const isSourceAdmin = () => !auth || auth.user.value?.is_admin === true;
    const sourceOpen = () => showDeckAdmin.value && ['jp','cl'].includes(deckAdminTab.value);
    const canReadSource = () => !sourceDenied.value && isSourceAdmin() && (!auth || sourceOpen());
    let sourceEpoch = 0;
    let overviewExpiry, overviewTimer, overviewReadAt;
    let sourceViewport;
    const sourceHeight = ref(null);
    // Keep only an unconfirmed submission's key, in memory, for the same account + exact request.
    const sourceReceipts = new Map();
    const sourceRequests = new Set();
    const sourceTicket = () => {
        const epoch = sourceEpoch, generation = auth?.authGeneration.value, id = auth?.user.value?.id;
        return () => epoch === sourceEpoch && generation === auth?.authGeneration.value &&
            id === auth?.user.value?.id && canReadSource();
    };
    const replaceSourceState = (state, fields) => {
        for (const key of Object.keys(state)) if (!(key in fields)) delete state[key];
        Object.assign(state, fields);
    };
    const resetSourceRisk = () => {
        clearIdMapping.value = false;
        sourceRisk.phrase = '';
        sourceRisk.acknowledged = false;
    };
    const sourceFocus = selector => {
        if (typeof document === 'undefined' || !Vue.nextTick) return;
        Vue.nextTick(() => {
            const target = document.querySelector('.source-admin ' + selector);
            if (!target || !target.getClientRects().length) return;
            target.focus({ preventScroll: true });
            target.scrollIntoView({ block: 'nearest' });
        });
    };
    const sourceMessage = (text, warning = true) => {
        Object.assign(sourceNotice, { text, warning });
        sourceFocus('.source-feedback');
    };
    const switchSourcePane = () => {
        sourceTools.value = !sourceTools.value;
        if (!sourceTools.value) resetSourceRisk();
        sourceFocus(sourceTools.value ? '#source-tools :is(.source-feedback,.source-submitting,summary,button:not(:disabled))' : '#source-overview :is(summary,button:not(:disabled))');
    };
    const sizeSourcePanel = () => {
        sourceHeight.value = sourceViewport ? `${Math.floor(sourceViewport.height)}px` : null;
    };
    function leaveSource(forget = false) {
        sourceEpoch++;
        for (const ctrl of sourceRequests) ctrl.abort();
        sourceRequests.clear();
        clearTimeout(overviewExpiry);
        clearTimeout(overviewTimer);
        sourceViewport?.removeEventListener('resize', sizeSourcePanel);
        sourceViewport = null;
        for (const tracker of Object.values(sourceTrackers)) {
            tracker.clear();
            tracker.nextSeq();
            tracker.resetErrors();
        }
        for (const key of sourcePendingKeys) pendingActions[key] = false;
        for (const task of [...Object.values(shopModes), mappingState, limitlessUpdateState, limitlessRematchState]) {
            replaceSourceState(task, blankTask());
        }
        replaceSourceState(sourceReads, {});
        Object.assign(updateOverview, { snapshot: null, error: '', loading: false, expired: false });
        overviewReadAt = 0;
        dbStats.value = limitlessRematchStats.value = formatAnnotateStatus.value = null;
        formatBriefRunning.value = formatMetaResetting.value = formatMetaResetOk.value = false;
        formatMetaResetMessage.value = sourceDenied.value = sourceNotice.text = '';
        sourceTools.value = false;
        resetSourceRisk();
        if (!forget) return;
        sourceReceipts.clear();
        replaceSourceState(limitlessManualState, blankTask());
        formatBriefRun.value = null;
        mappingBotCount.value = fullUpdateBotCount.value = 5;
        dailyUpdateBotCount.value = 3;
        limitlessIncludeBling.value = limitlessRematchTcgdex.value = false;
        limitlessRegionGlobal.value = limitlessRegionJp.value = true;
        limitlessStaleHours.value = 24;
        limitlessMaxTournaments.value = limitlessMaxDecks.value = limitlessRematchLimit.value = null;
        limitlessManualTournament.value = limitlessManualDeck.value = '';
        limitlessRematchLanguages.value = ['jp'];
    }
    function denySource(status) {
        leaveSource(true);
        sourceDenied.value = status === 401 ? '登入已過期。請關閉視窗，重新登入再試。' : '沒有管理權限。請關閉視窗並核對帳戶。';
        sourceFocus('[data-dismiss]');
    }
    // Status and writes share the same generation fence, including the time spent decoding JSON.
    async function sourceRequest(url, current, options = {}) {
        const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
        let timeout;
        if (controller) {
            sourceRequests.add(controller);
            timeout = setTimeout(() => controller.abort(), options.method ? 120000 : 15000);
        }
        try {
            const res = await fetch('/api/admin/' + url, { cache: 'no-store', ...options, signal: controller?.signal });
            if (!current()) return;
            if ([401,403].includes(res.status)) { denySource(res.status); return; }
            const data = await parseJsonSafe(res);
            if (current()) return { res, data: data || {} };
        } finally {
            if (controller) { clearTimeout(timeout); sourceRequests.delete(controller); }
        }
    }
    const sourceHttpError = status => status === 404 ? '找不到紀錄，可能已過期（404）' :
        status === 429 ? '查詢過於頻密（429）' : status >= 400 ? `連線失敗（HTTP ${status}）` : '回應資料不完整';
    const sourceRecord = value => !!value && typeof value === 'object' && !Array.isArray(value);
    // One sequence per endpoint (all Shop modes share one), bounded 2s / 4s backoff.
    async function readSource(key, path, accept, { poll = false, delay = 2000, state = null } = {}) {
        if (!canReadSource()) return false;
        const tracker = sourceTrackers[key] ||= createPollTracker(3);
        tracker.clear();
        if (tracker.errors >= tracker.maxErrors) tracker.resetErrors();
        const ticket = sourceTicket(), seq = tracker.nextSeq();
        const current = () => ticket() && tracker.isCurrent(seq);
        sourceReads[key] ||= { checked: '', error: '', loading: false, retrying: false };
        const read = sourceReads[key];
        read.loading = true;
        const again = () => current() && readSource(key, path, accept, { poll, delay, state });
        let problem = '連線中斷或等候逾時';
        try {
            const response = await sourceRequest(path, current);
            if (!current() || !response) return false;
            const { res, data } = response;
            problem = sourceHttpError(res.status);
            if (!res.ok || data.success !== true) throw new Error();
            const repeat = await accept(data, current);
            if (!current()) return false;
            tracker.resetErrors();
            read.error = '';
            read.retrying = false;
            read.checked = new Date().toLocaleTimeString('zh-HK',{hour12:false});
            if (repeat && poll) tracker.timer = setTimeout(again, delay);
            return true;
        } catch {
            if (!current()) return false;
            read.retrying = poll && tracker.scheduleRetry(again, 2000);
            read.error = problem + (read.retrying ? '，稍後自動重試。' : '，請重新整理。');
            if (key === 'annotate') formatAnnotateStatus.value = { ...formatAnnotateStatus.value, connectionStatus: 'unknown' };
            const task = key === 'shop' ? shopModes[read.mode] : state;
            if (task) Object.assign(task, { connectionStatus: 'unknown', lastError: read.error });
            return false;
        } finally {
            if (current()) read.loading = false;
        }
    }
    const sourceOverviewFresh = () => updateOverview.snapshot && !updateOverview.error &&
        !updateOverview.expired && Date.now() - overviewReadAt < 300000;
    const sourcePaged = computed(() => !!sourceOverviewFresh() && updateOverview.snapshot.paged_shop === true);
    async function loadUpdateOverview() {
        if (!canReadSource() || updateOverview.loading) return false;
        clearTimeout(overviewTimer);
        const current = sourceTicket();
        updateOverview.loading = true;
        const ok = await readSource('overview', 'auto-update/overview', data => {
            const snapshot = data.overview;
            if (!sourceRecord(snapshot) || !Array.isArray(snapshot.jobs) || !sourceRecord(snapshot.dates)) throw new Error();
            updateOverview.snapshot = snapshot;
            updateOverview.expired = false;
            overviewReadAt = Date.now();
            clearTimeout(overviewExpiry);
            overviewExpiry = setTimeout(() => { if (current()) updateOverview.expired = true; }, 300000);
            const pipelines = deckAdminTab.value === 'jp' ? ['jp_decks.daily','jp_decks.history'] : ['limitless','limitless.history'];
            if (snapshot.jobs.some(job => pipelines.includes(job?.pipeline) && isActiveJob(job.status))) {
                overviewTimer = setTimeout(() => current() && loadUpdateOverview(), 10000);
            }
        });
        if (!current()) return false;
        updateOverview.error = ok ? '' : `同步狀態未知。${sourceReads.overview.error}`;
        updateOverview.loading = false;
        return ok;
    }
    const sourceStats = (key, path, target) => readSource(key, path, data => {
        if (!sourceRecord(data.stats)) throw new Error();
        target.value = data.stats;
    });
    const loadDbStats = () => sourceStats('stats', 'deck-mapping/stats', dbStats);
    const rematchLanguages = () => [...new Set(limitlessRematchLanguages.value.filter(l => l === 'jp' || l === 'en'))];
    function loadRematchStats() {
        const languages = rematchLanguages().join(',');
        limitlessRematchStats.value = null;
        if (!languages) {
            sourceTrackers.rematchStats?.nextSeq();
            delete sourceReads.rematchStats;
            return;
        }
        return sourceStats('rematchStats', 'limitless/rematch/stats?languages=' + encodeURIComponent(languages), limitlessRematchStats);
    }
    const pollFormatAnnotateStatus = () => readSource('annotate', 'limitless-meta/annotate/status', data => {
        if (typeof data.status?.running !== 'boolean') throw new Error();
        formatAnnotateStatus.value = { ...data.status, connectionStatus: 'ok' };
        return data.status.running;
    }, { poll: true });

    const sourceStatus = st => {
        const status = st.job_status || st.status;
        if (isActiveJob(status) && (st.cancel_requested || st.cancel_requested_at)) return 'cancelling';
        return status || (st.running ? 'running' : st.run_id ? 'unknown' : 'idle');
    };
    function assignSourceTask(state, st) {
        const status = sourceStatus(st);
        replaceSourceState(state, { ...blankTask(), ...st, status, running: isActiveJob(status),
            connectionStatus: 'ok', lastError: '', lastResult: state.lastResult });
    }
    function routeShopStatus(st) {
        const mode = Object.hasOwn(shopModes, st.mode) ? st.mode : '';
        if (!mode && (st.run_id || st.running)) throw new Error();
        sourceReads.shop.mode = mode;
        for (const [key, task] of Object.entries(shopModes)) {
            if (mode !== key) task.running = false;
            else {
                assignSourceTask(task, st);
                if (!task.running && (st.pages_done || st.decks_new || st.decks_skipped)) {
                    task.lastResult = { new: st.decks_new, skipped: st.decks_skipped, elapsed: st.elapsed };
                }
            }
            const record = key === 'daily' ? { last_run: st.last_run, summary: st.last_summary } : st[key];
            if (record?.last_run) {
                task.last_run = record.last_run;
                task.last_summary = record.summary;
                if (key !== 'daily') dailyUpdateState[key] = record;
            }
        }
        if (st.next_run !== undefined) dailyUpdateState.next_run = st.next_run;
    }
    const jobPath = id => 'auto-update/jobs/' + encodeURIComponent(id);
    function sourceJob(job, id, pipeline) {
        if (!job?.status || !Object.hasOwn(pipelineStates, job.status) || job.status === 'unknown' ||
            (job.run_id && job.run_id !== id) || (job.pipeline && job.pipeline !== pipeline)) throw new Error();
        const summary = job.summary || {};
        return { ...summary, run_id: id, job_status: job.status, attempt: job.attempt,
            cancel_requested: !!job.cancel_requested_at, message: job.error_message || summary.message || '' };
    }
    const sourceTaskPaths = { shop: 'deck-update/status', mapping: 'deck-mapping/status',
        limitless: 'limitless/update/status', rematch: 'limitless/rematch/status' };
    // Latest-by-pipeline can point at another run. Do not relabel it as our accepted submission.
    function pollSourceTask(key, path, state, expected = sourceReads[key]?.expected) {
        return readSource(key, path, async (data, current) => {
            let st = data.status;
            if (!sourceRecord(st) || (!st.job_status && typeof st.running !== 'boolean')) throw new Error();
            if (expected?.id && st.run_id !== expected.id) {
                const response = await sourceRequest(jobPath(expected.id), current);
                if (!current()) return;
                if (!response?.res.ok || !response.data.success) throw new Error();
                st = { ...sourceJob(response.data.job, expected.id, expected.pipeline), mode: expected.mode };
            }
            const status = sourceStatus(st);
            if (status === 'unknown' || !Object.hasOwn(pipelineStates, status)) throw new Error();
            const running = isActiveJob(status);
            const wasRunning = state?.running || (key === 'shop' && Object.values(shopModes).some(t => t.running));
            if (key === 'shop') {
                // Legacy 409 without a pipeline: only the matching mode's own status can confirm progress.
                if (expected?.legacy && st.running && !st.run_id && st.mode === expected.mode) st = { ...st, run_id: expected.legacy };
                routeShopStatus(st);
            } else {
                assignSourceTask(state, st);
                if (key === 'mapping' && !running && (st.processed || st.matched || st.unmatched)) {
                    state.lastResult = { processed: st.processed, matched: st.matched, unmatched: st.unmatched, elapsed: st.elapsed };
                }
            }
            if (!running) delete sourceReads[key].expected;
            if (wasRunning && !running) {
                loadUpdateOverview();
                if (deckAdminTab.value === 'jp') loadDbStats();
                else loadRematchStats();
            }
            return running;
        }, { poll: true, state });
    }
    const loadDeckUpdateStatus = () => pollSourceTask('shop', sourceTaskPaths.shop);
    const pollMappingStatus = () => pollSourceTask('mapping', sourceTaskPaths.mapping, mappingState);
    const pollLimitlessUpdate = () => pollSourceTask('limitless', sourceTaskPaths.limitless, limitlessUpdateState);
    const pollRematchStatus = () => pollSourceTask('rematch', sourceTaskPaths.rematch, limitlessRematchState);
    function pollLimitlessManualJob(id, kind) {
        return readSource('manual', jobPath(id), data => {
            const st = sourceJob(data.job, id, 'limitless.' + kind);
            assignSourceTask(limitlessManualState, { ...st, kind });
            if (!limitlessManualState.running) {
                loadRematchStats();
                loadUpdateOverview();
            }
            return limitlessManualState.running;
        }, { poll: true, delay: 1500, state: limitlessManualState });
    }
    function detachManualJob() {
        if (!sourceReads.manual?.error || sourceReads.manual.retrying || sourceReads.manual.loading) return;
        if (!confirm('停止查詢這項指定更新？任務仍可能在伺服器執行。請另行核實結果，切勿盲目重派。')) return;
        sourceTrackers.manual.clear();
        sourceTrackers.manual.nextSeq();
        delete sourceReads.manual;
        replaceSourceState(limitlessManualState, blankTask());
        sourceMessage('已停止查詢指定更新，並未取消任務。');
    }
    function refreshSource() {
        if (!canReadSource()) return;
        loadUpdateOverview();
        if (deckAdminTab.value === 'jp') {
            loadDbStats();
            loadDeckUpdateStatus();
            pollMappingStatus();
        } else {
            pollLimitlessUpdate();
            pollRematchStatus();
            loadRematchStats();
            pollFormatAnnotateStatus();
            const manual = limitlessManualState;
            if (manual.run_id && (manual.running || manual.connectionStatus === 'unknown')) pollLimitlessManualJob(manual.run_id, manual.kind);
        }
    }
    function enterSource(tab) {
        if (!isSourceAdmin()) return;
        if (sourceOpen() && deckAdminTab.value === tab && !sourceDenied.value) return;
        if (!Vue.watch || !sourceOpen() || sourceDenied.value) leaveSource();
        deckAdminTab.value = tab;
        showDeckAdmin.value = true;
        if (typeof window !== 'undefined') {
            sourceViewport = window.visualViewport;
            sourceViewport?.addEventListener('resize', sizeSourcePanel);
            sizeSourcePanel();
        }
        if ([...sourceReceipts.values()].some(r => r.tab === tab)) sourceMessage('上次提交的結果未知。請先核對任務及資料，勿重複執行。');
        refreshSource();
    }
    const openDeckAdmin = () => enterSource('jp');
    const openLimitlessAdmin = () => enterSource('cl');
    if (Vue.watch) {
        Vue.watch(() => sourceOpen() && deckAdminTab.value, (tab, last) => {
            if (last && last !== tab) leaveSource();
        }, { flush: 'sync' });
        if (auth) Vue.watch(() => [auth.authGeneration.value, auth.user.value?.id, auth.user.value?.is_admin], () => {
            leaveSource(true);
            if (sourceOpen()) showDeckAdmin.value = false;
        }, { flush: 'sync' });
    }
    if (Vue.onBeforeUnmount) Vue.onBeforeUnmount(() => leaveSource(true));

    // studio:sources end
    // studio:labels begin
    // 效果標籤：覆核、工作和設定各有獨立的讀取周期。離頁只停止訂閱，不取消伺服器工作。
    const roleNames = { draw: '抽牌', discard: '棄牌', search: '檢索', ramp: '能量加速',
        evolve_accel: '進化加速', heal: '回復', switch: '換位', damage: '招式傷害',
        condition: '狀態限制', stall: '防守干擾' };
    const roleStatuses = { pending: '待覆核', approved: '已批准', rejected: '已拒絕', all: '全部' };
    const roleJobStates = { idle: '未有工作紀錄', running: '標註中', partial: '部分完成',
        succeeded: '已完成', failed: '標註失敗', no_change: '沒有需要標註的卡牌' };
    const roleMetrics = { labeled: '新增標籤', auto_approved: '自動批准', pending_added: '新增待覆核',
        rejected_roles: '未通過驗證', no_roles: '無效果卡牌', all_rejected: '全數不符卡牌', failed: '失敗卡牌' };
    const blankRoleState = () => ({ running: false, progress: null, status: '', message: '', logs: [],
        total: null, processed: null, ...Object.fromEntries(Object.keys(roleMetrics).map(k => [k, null])),
        connectionStatus: 'unknown', lastError: '', checked: '', started: '', finished: '' });
    const blankQueue = () => ({ pending: null, approved: null, rejected: null });
    const cardRoleState = reactive(blankRoleState());
    const cardRoleQueue = ref(blankQueue());
    const cardRoleBatchSize = ref(200);
    const cardRoleRoleOptions = Object.keys(roleNames);
    const cardRoleFilterStatus = ref('pending');
    const cardRoleFilterRole = ref('');
    const cardRoleList = ref([]);
    const cardRoleListLoading = ref(false);
    const cardRoleTotal = ref(null);
    const cardRolePage = ref(1);
    const cardRolePageSize = ref(20);
    const cardRoleSelected = ref(new Set());
    const cardRolePoll = createPollTracker(3);
    const rolePending = computed(() => cardRoleList.value.filter(t => t.status === 'pending'));
    const cardRoleAllSelected = computed(() => rolePending.value.length > 0 &&
        rolePending.value.every(t => cardRoleSelected.value.has(t.id)));
    const rolePages = computed(() => Math.ceil(cardRoleTotal.value / cardRolePageSize.value));
    const roleValidBatch = computed(() => /^[1-9]\d{0,3}$/.test(String(cardRoleBatchSize.value)) &&
        Number(cardRoleBatchSize.value) <= 5000);

    // 僅處理原有八個非憑證欄位。禁止展開整個回應、回送未編輯的值或顯示遮罩尾碼。
    const labelAiFields = {
        AI_BASE_URL: '通用 API 網址', AI_MODEL: '通用模型', AI_TIMEOUT: '逾時秒數',
        AI_THINKING_ENABLED: '深度思考', AI_REASONING_EFFORT: '思考程度',
        AI_EMBEDDING_BASE_URL: '向量 API 網址', AI_EMBEDDING_MODEL: '向量模型', AI_EMBEDDING_DIMENSIONS: '向量維度'
    };
    const aiFieldNames = Object.keys(labelAiFields);
    const blankAI = () => Object.fromEntries(aiFieldNames.map(k => [k, '']));
    const aiSettingsForm = reactive(blankAI());
    const aiSettingsLoading = ref(false);
    const aiSettingsSaving = ref(false);
    const aiSettingsMessage = ref('');
    const aiOriginal = ref(blankAI());
    const blankDesk = page => ({ page, denied: '', statusLoading: false, listError: '', aiError: '',
        aiReady: false, chatModel: '', writing: false, notice: '', warning: false, confirm: null,
        submitted: '', slow: {}, viewport: null });
    const labelDesk = reactive(blankDesk('review'));
    const labelAllowed = computed(() => !auth || !!auth.user.value?.is_admin);
    const labelsOpen = () => showDeckAdmin.value && deckAdminTab.value === 'roles';
    const canUseLabels = page => labelsOpen() && labelAllowed.value && !labelDesk.denied &&
        (!page || labelDesk.page === page);
    const labelBusy = computed(() => labelDesk.writing || !!labelDesk.confirm);
    const roleCanRun = computed(() => !labelBusy.value && !labelDesk.statusLoading &&
        cardRoleState.connectionStatus === 'ok' && !cardRoleState.running);
    const isCount = n => Number.isSafeInteger(n) && n >= 0;
    const labelRequests = new Map();
    let labelEpoch = 0;
    let labelTrigger = null;

    function sizeLabels() {
        const vv = window.visualViewport;
        if (!vv || !labelsOpen()) return;
        labelDesk.viewport = { height: `${vv.height}px`, top: `${vv.offsetTop}px` };
    }
    function stopLabelRequest(channel) {
        const req = labelRequests.get(channel);
        if (!req) return;
        labelRequests.delete(channel);
        clearTimeout(req.timeout);
        clearTimeout(req.slow);
        delete labelDesk.slow[channel];
        req.controller?.abort();
    }
    function resetLabels(page = 'review') {
        labelEpoch++;
        labelTrigger = null;
        for (const channel of labelRequests.keys()) stopLabelRequest(channel);
        cardRolePoll.clear();
        cardRolePoll.resetErrors();
        if (typeof window !== 'undefined') {
            window.visualViewport?.removeEventListener('resize', sizeLabels);
            window.visualViewport?.removeEventListener('scroll', sizeLabels);
        }
        Object.assign(labelDesk, blankDesk(page));
        Object.assign(cardRoleState, blankRoleState());
        cardRoleQueue.value = blankQueue();
        cardRoleBatchSize.value = 200;
        cardRoleFilterStatus.value = 'pending';
        cardRoleFilterRole.value = '';
        cardRolePage.value = 1;
        cardRoleList.value = [];
        cardRoleTotal.value = null;
        cardRoleSelected.value = new Set();
        cardRoleListLoading.value = false;
        clearAiDraft();
        aiSettingsSaving.value = aiSettingsLoading.value = false;
        aiSettingsMessage.value = '';
    }
    if (typeof Vue.watch === 'function') {
        // 進入確認時原按鈕會停用，瀏覽器可能在 app.js 記下焦點前已移走焦點。
        Vue.watch(() => labelDesk.confirm, confirm => {
            labelTrigger = confirm && typeof document !== 'undefined' ? document.activeElement : null;
        }, { flush: 'sync' });
        Vue.watch(labelsOpen, open => { if (!open) resetLabels(); }, { flush: 'sync' });
        if (auth) Vue.watch([auth.authGeneration, () => auth.user.value?.id, () => auth.user.value?.is_admin], () => {
            if (labelsOpen()) showDeckAdmin.value = false;
        }, { flush: 'sync' });
    }
    if (Vue.getCurrentInstance?.()) Vue.onUnmounted(resetLabels);

    // 讀取、解析及清理都要核對同一請求。只顯示本地訊息，避免回顯供應商錯誤。
    async function labelRequest(channel, path, success, failure, done, body) {
        if (!canUseLabels()) return;
        stopLabelRequest(channel);
        const page = labelDesk.page, generation = auth?.authGeneration.value, owner = auth?.user.value?.id;
        const req = { controller: typeof AbortController === 'function' ? new AbortController() : null };
        labelRequests.set(channel, req);
        const current = () => labelRequests.get(channel) === req && canUseLabels(page) &&
            auth?.authGeneration.value === generation && auth?.user.value?.id === owner;
        req.slow = setTimeout(() => { if (current()) labelDesk.slow[channel] = true; }, 4000);
        req.timeout = setTimeout(() => {
            if (!current()) return;
            stopLabelRequest(channel);
            failure(0);
            done();
        }, 20000);
        try {
            const options = { cache: 'no-store', mode: 'same-origin', redirect: 'error', signal: req.controller?.signal };
            if (body) {
                options.method = path === 'ai-settings' ? 'PUT' : 'POST';
                options.headers = { 'Content-Type': 'application/json' };
                if (path === 'card-roles/label' || path === 'card-roles/clear') {
                    options.headers['Idempotency-Key'] = makeIdempotencyKey('card-role');
                }
                options.body = JSON.stringify(body);
            }
            const res = await fetch('/api/admin/' + path, options);
            if (!current()) return;
            if (res.status === 401 || res.status === 403) {
                resetLabels();
                labelDesk.denied = res.status === 401 ? '登入已失效，請關閉視窗後重新登入。' : '沒有管理權限，請向管理員查詢。';
                return;
            }
            if (!res.ok) return failure(res.status);
            const data = await res.json();
            if (!current()) return;
            if (data?.success !== true) return failure(res.status);
            success(data);
        } catch {
            if (current()) failure(0);
        } finally {
            if (current()) {
                stopLabelRequest(channel);
                done();
            }
        }
    }
    const labelNotice = (text = '', warning = false) => {
        labelDesk.notice = text;
        labelDesk.warning = warning;
    };
    function focusLabelContent() {
        const epoch = labelEpoch;
        Vue.nextTick?.(() => {
            if (epoch !== labelEpoch || typeof document === 'undefined') return;
            const el = document.getElementById('labels-body');
            if (el) { el.scrollTop = 0; el.focus({ preventScroll: true }); }
        });
    }
    function enterLabelPage(page) {
        if (!labelsOpen() || labelDesk.denied || !['review','jobs','ai'].includes(page)) return;
        resetLabels(page);
        if (!labelAllowed.value) return;
        if (typeof window !== 'undefined') {
            sizeLabels();
            window.visualViewport?.addEventListener('resize', sizeLabels);
            window.visualViewport?.addEventListener('scroll', sizeLabels);
        }
        if (page === 'ai') return loadAiSettings();
        return Promise.all([loadCardRoleStatus(), page === 'review' && loadCardRoleList()]);
    }
    function openCardRolesTab() {
        deckAdminTab.value = 'roles';
        showDeckAdmin.value = true;
        return enterLabelPage('review');
    }
    function refreshLabels() {
        if (labelBusy.value || !canUseLabels()) return;
        labelNotice();
        if (labelDesk.page === 'ai') return loadAiSettings();
        loadCardRoleStatus();
        if (labelDesk.page === 'review') loadCardRoleList();
    }

    // 將後端診斷轉為有限種類的事件；丟棄模型輸出、卡名和例外文字。
    function roleActivity(logs) {
        if (!Array.isArray(logs)) return [];
        return logs.slice(0, 200).flatMap(line => {
            if (typeof line !== 'string') return [];
            const match = line.match(/^\[(\d\d:\d\d:\d\d)\] (.*)/);
            if (!match) return [];
            const event = match[2];
            const name = event.startsWith('[retry]') ? '模型請求失敗，按設定重試' :
                event.startsWith('本批取出') ? '已選取卡牌' : event.includes('verifier 拒絕') ? '標籤未通過驗證' :
                event.includes('異常') || event.includes('失敗') ? '處理異常' : event === '標註完成' ? '標註完成' : '';
            return name ? [`${match[1]}　${name}`] : [];
        });
    }
    const roleTime = value => typeof value === 'string' && /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/.test(value) ? value : '';
    function readRoleStatus(poll = false) {
        if (!canUseLabels() || labelDesk.page === 'ai') return;
        cardRolePoll.clear();
        if (!poll) cardRolePoll.resetErrors();
        labelDesk.statusLoading = true;
        const failed = () => {
            cardRoleQueue.value = blankQueue();
            cardRoleState.connectionStatus = 'unknown';
            const retry = poll && cardRolePoll.scheduleRetry(pollCardRoleStatus, 2500);
            cardRoleState.lastError = retry ? '暫時未能取得進度，稍後自動重試。' : '未能核實隊列及工作狀態。請重新整理。';
        };
        return labelRequest('status', 'card-roles/status', data => {
            const st = data.status;
            if (typeof st?.running !== 'boolean' || !Object.keys(blankQueue()).every(k => isCount(data.queue?.[k]))) return failed();
            // 這個接口沒有 run_id，且進度只存在一個伺服器程序。不同時間的工作不能當作剛提交的結果。
            if (labelDesk.submitted && (st.status === 'idle' || labelDesk.submitted !== roleTime(st.started_at))) {
                failed();
                cardRoleState.lastError = '未能核對剛提交的工作。請稍後重試查詢，勿重複啟動。';
                return;
            }
            if (!st.running) labelDesk.submitted = '';
            const status = st.running ? 'running' : st.status;
            const values = Object.fromEntries(['total', 'processed', ...Object.keys(roleMetrics)].map(k =>
                [k, isCount(st[k]) ? st[k] : null]));
            const known = Object.hasOwn(roleJobStates, status) && (status !== 'running' || st.running);
            Object.assign(cardRoleState, values, {
                running: st.running, status: known ? status : '', message: known ? roleJobStates[status] : '沒有可核實的工作結果',
                progress: Number.isFinite(st.progress) && st.progress >= 0 && st.progress <= 100 && values.total > 0 ? st.progress : null,
                logs: roleActivity(st.logs), started: roleTime(st.started_at), finished: roleTime(st.finished_at),
                connectionStatus: 'ok', lastError: '', checked: new Date().toLocaleTimeString('zh-HK', { hour12: false })
            });
            cardRoleQueue.value = Object.fromEntries(Object.keys(blankQueue()).map(k => [k, data.queue[k]]));
            cardRolePoll.resetErrors();
            if (st.running && labelDesk.page === 'jobs') cardRolePoll.timer = setTimeout(pollCardRoleStatus, 2500);
        }, failed, () => { labelDesk.statusLoading = false; });
    }
    const loadCardRoleStatus = () => readRoleStatus();
    const pollCardRoleStatus = () => { if (canUseLabels('jobs')) return readRoleStatus(true); };

    // 與 tagger.verify_evidence 一樣忽略空白，但標示原文位置，不將卡文當 HTML。
    function roleEvidence(text, evidence) {
        if (!text || !evidence?.trim()) return { before: text || '' };
        const needle = evidence.replace(/\s/g, '');
        const index = text.replace(/\s/g, '').indexOf(needle);
        if (index < 0) return { before: text };
        const offsets = [];
        for (let i = 0; i < text.length; i++) if (!/\s/.test(text[i])) offsets.push(i);
        const first = offsets[index], end = offsets[index + needle.length - 1] + 1;
        return { before: text.slice(0, first), hit: text.slice(first, end), after: text.slice(end) };
    }
    function highlightCardRoleEvidence(text, evidence) {
        const { before, hit, after } = roleEvidence(text, evidence);
        const escape = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
        return hit ? `${escape(before)}<mark>${escape(hit)}</mark>${escape(after)}` : escape(before);
    }
    const roleBadgeClass = role => cardRoleRoleOptions.includes(role) ? 'labels-role' : 'labels-warning';
    const formatCardRoleParams = params => {
        try {
            const obj = typeof params === 'string' ? JSON.parse(params) : params;
            return Object.entries(obj || {}).map(([k, v]) => `${k}: ${JSON.stringify(v)}`).join(' · ');
        } catch { return '未能解析參數'; }
    };
    const roleQuery = () => new URLSearchParams({ status: cardRoleFilterStatus.value === 'all' ? '' : cardRoleFilterStatus.value,
        role: cardRoleFilterRole.value, page: cardRolePage.value, page_size: cardRolePageSize.value }).toString();
    function loadCardRoleList(corrected = false) {
        if (!canUseLabels('review') || labelBusy.value) return;
        const query = roleQuery();
        cardRoleListLoading.value = true;
        cardRoleSelected.value = new Set();
        cardRoleList.value = [];
        cardRoleTotal.value = null;
        labelDesk.listError = '';
        const failed = () => { labelDesk.listError = '未能讀取標籤，請重試。'; };
        return labelRequest('list', 'card-roles/list?' + query, data => {
            if (query !== roleQuery()) return;
            if (!Array.isArray(data.tags) || !isCount(data.total) || data.tags.some(t => !isCount(t?.id) || !t.id) ||
                (data.page != null && data.page !== cardRolePage.value)) return failed();
            const last = Math.max(1, Math.ceil(data.total / cardRolePageSize.value));
            if (cardRolePage.value > last && corrected !== true) {
                cardRolePage.value = last;
                return loadCardRoleList(true);
            }
            cardRoleList.value = data.tags.map(tag => ({
                id: tag.id, role: tag.role, status: tag.status, card_id: tag.card_id, tw_name: tag.tw_name,
                japanese_name: tag.japanese_name, set_code: tag.set_code, set_number: tag.set_number,
                confidence: tag.confidence, params: tag.params, card_text: tag.card_text, evidence_span: tag.evidence_span,
                evidence: roleEvidence(tag.card_text, tag.evidence_span),
                warnings: Array.isArray(tag.validation_errors) ? tag.validation_errors.map(error =>
                    String(error).startsWith('low_confidence:') ? '可信度偏低，請仔細核對' : String(error)) : []
            }));
            cardRoleTotal.value = data.total;
        }, failed, () => { cardRoleListLoading.value = false; });
    }
    function filterCardRoles(status, role, page = 1) {
        if (labelBusy.value || !canUseLabels('review') || !Object.hasOwn(roleStatuses, status) ||
            (role && !cardRoleRoleOptions.includes(role))) return;
        const paged = cardRolePage.value !== page;
        cardRoleFilterRole.value = role;
        cardRoleFilterStatus.value = status;
        cardRolePage.value = page;
        labelNotice();
        if (paged) focusLabelContent();
        return loadCardRoleList();
    }
    function toggleCardRoleSelect(id) {
        if (labelBusy.value || !rolePending.value.some(t => t.id === id)) return;
        const next = new Set(cardRoleSelected.value);
        if (next.has(id)) next.delete(id); else next.add(id);
        cardRoleSelected.value = next;
    }
    function toggleCardRoleSelectAll() {
        if (!labelBusy.value) cardRoleSelected.value = new Set(cardRoleAllSelected.value ? [] : rolePending.value.map(t => t.id));
    }

    // 設定讀取、欄位驗證及逐項對賬。只在設定頁查詢，不以預設值覆蓋伺服器。
    function clearAiDraft() {
        Object.assign(aiSettingsForm, blankAI());
        aiOriginal.value = blankAI();
        labelDesk.aiReady = false;
        labelDesk.chatModel = '';
    }
    const aiValue = (key, value) => {
        const s = String(value ?? '').trim();
        if (key !== 'AI_THINKING_ENABLED' || !s) return s;
        if (/^(true|yes|on|1)$/i.test(s)) return 'true';
        if (/^(false|no|off|0)$/i.test(s)) return 'false';
        return s;
    };
    function aiInvalid(key, value) {
        if (!value) return '';
        if (key === 'AI_TIMEOUT') return /^\d+$/.test(value) && +value >= 5 && +value <= 300 ? '' : '請輸入 5 至 300 的整數';
        if (key === 'AI_EMBEDDING_DIMENSIONS') return /^[1-9]\d*$/.test(value) && Number.isSafeInteger(+value) ? '' : '請輸入正整數';
        if (key === 'AI_THINKING_ENABLED') return /^(true|false)$/.test(value) ? '' : '請選擇開關';
        if (key === 'AI_REASONING_EFFORT') return /^(low|medium|high)$/.test(value) ? '' : '請選擇程度';
        const sensitive = /(?:^|\/)(?:sk-|bearer|api[_-]?key|token[=:])/i.test(value);
        if (key.endsWith('_BASE_URL')) {
            try {
                const url = new URL(value);
                if (!sensitive && /^https:\/\/[^\s@?#\\]+$/i.test(value) && url.hostname && !url.username && !url.password) return '';
            } catch { /* 不回顯輸入 */ }
            return '請用 HTTPS 網址，不可含登入資料、查詢或片段';
        }
        return !sensitive && /^[\w.:/@+-]{1,200}$/.test(value) ? '' : '請只填寫模型代號';
    }
    const labelAiErrors = computed(() => Object.fromEntries(aiFieldNames.map(k => [k, aiInvalid(k, aiValue(k, aiSettingsForm[k]))])));
    const labelAiChanges = computed(() => aiFieldNames.filter(k => aiValue(k, aiSettingsForm[k]) !== aiOriginal.value[k]));
    const labelAiCanSave = computed(() => labelDesk.aiReady && !labelBusy.value && !aiSettingsLoading.value &&
        labelAiChanges.value.length > 0 && !Object.values(labelAiErrors.value).some(Boolean));
    const labelAiPayload = () => Object.fromEntries(labelAiChanges.value.map(k => [k, aiValue(k, aiSettingsForm[k])]));
    function labelAiPreview(key, value) {
        if (!value) return '清除自訂值';
        if (key === 'AI_THINKING_ENABLED') return value === 'true' ? '啟用' : '停用';
        if (key === 'AI_REASONING_EFFORT') return { low: '低', medium: '中', high: '高' }[value];
        return value;
    }
    function loadAiSettings(receipt = null) {
        if (!canUseLabels('ai') || labelBusy.value) return;
        clearAiDraft();
        labelDesk.aiError = '';
        aiSettingsMessage.value = '';
        aiSettingsLoading.value = true;
        const failed = () => {
            labelDesk.aiError = receipt?.keys ? '已提交，但未能重新核實設定。請重讀後再決定是否修改。' : '未能讀取設定，暫停編輯。請重試。';
        };
        return labelRequest('settings', 'ai-settings', data => {
            const s = data.settings;
            if (!s || !aiFieldNames.some(k => Object.hasOwn(s, k))) return failed();
            const fields = blankAI();
            const hidden = [];
            for (const key of aiFieldNames) {
                const value = aiValue(key, s[key]);
                if (aiInvalid(key, value)) hidden.push(labelAiFields[key]);
                else fields[key] = value;
            }
            const chat = aiValue('AI_CHAT_MODEL', s.AI_CHAT_MODEL);
            labelDesk.chatModel = aiInvalid('AI_CHAT_MODEL', chat) ? '未能顯示' : chat;
            Object.assign(aiSettingsForm, fields);
            aiOriginal.value = fields;
            labelDesk.aiReady = true;
            if (hidden.length) labelDesk.aiError = `格式不符，已隱藏：${hidden.join('、')}。未修改的欄位不會隨儲存送出。`;
            if (receipt?.keys) {
                const missing = receipt.keys.filter(k => !receipt.updated.includes(k) || (receipt.body[k] && fields[k] !== receipt.body[k]));
                aiSettingsMessage.value = missing.length ? `部分設定未能核實：${missing.map(k => labelAiFields[k]).join('、')}。請檢查重讀結果。` :
                    `伺服器已接收 ${receipt.keys.length} 項設定變更，已重新讀取。`;
            }
        }, failed, () => { aiSettingsLoading.value = false; });
    }

    // 確認畫面保存確切範圍；所有寫入均不自動重試。啟動及清空前再讀一次狀態。
    function saveAiSettings() {
        if (!canUseLabels('ai') || !labelAiCanSave.value) return;
        labelDesk.confirm = { kind: 'save', title: '儲存 AI 設定',
            body: labelAiPayload() };
    }
    function clearAiSettings() {
        if (!canUseLabels('ai') || !labelDesk.aiReady || labelBusy.value || aiSettingsLoading.value) return;
        labelDesk.confirm = { kind: 'reset', title: '清除自訂設定', body: blankAI() };
    }
    function startCardRoleLabeling() {
        if (!canUseLabels('jobs') || !roleCanRun.value || !roleValidBatch.value) return;
        labelDesk.confirm = { kind: 'start', title: '啟動標註', limit: Number(cardRoleBatchSize.value) };
    }
    function clearCardRoleQueue(status) {
        if (!canUseLabels('jobs') || !roleCanRun.value || !['pending','rejected'].includes(status)) return;
        const count = cardRoleQueue.value[status];
        if (count > 0) labelDesk.confirm = { kind: 'clear', title: `清空${roleStatuses[status]}標籤`, status, count };
    }
    function reviewCardRoles(action, ids = null) {
        if (!canUseLabels('review') || labelBusy.value || !['approve','reject'].includes(action)) return;
        const wanted = ids ? new Set(ids) : cardRoleSelected.value;
        const valid = rolePending.value.filter(t => wanted.has(t.id)).map(t => t.id);
        if (!valid.length || valid.length !== wanted.size) return;
        const op = { kind: 'review', title: action === 'approve' ? '批准' : '拒絕', action, ids: valid, query: roleQuery() };
        if (ids && valid.length === 1) return submitLabels(op);
        labelDesk.confirm = op;
    }
    function cancelLabelAction() {
        const trigger = labelTrigger, epoch = labelEpoch;
        labelDesk.confirm = null;
        Vue.nextTick?.(() => {
            if (epoch === labelEpoch && trigger?.isConnected) trigger.focus({ preventScroll: true });
        });
    }
    function acceptLabelAction() {
        const op = labelDesk.confirm;
        if (!op || labelDesk.writing || (op.kind === 'clear' && !op.ack)) return;
        labelDesk.confirm = null;
        return submitLabels(op);
    }
    async function submitLabels(op) {
        const ai = op.kind === 'save' || op.kind === 'reset';
        const review = op.kind === 'review', start = op.kind === 'start';
        if (!canUseLabels(ai ? 'ai' : review ? 'review' : 'jobs') || labelBusy.value) return;
        labelNotice();
        labelDesk.writing = true;
        aiSettingsSaving.value = ai;
        aiSettingsMessage.value = '';
        const finish = () => { labelDesk.writing = aiSettingsSaving.value = false; };
        let path, body;
        if (ai) {
            path = 'ai-settings';
            body = op.kind === 'reset' ? blankAI() : labelAiPayload();
            if (!labelDesk.aiReady || !Object.keys(body).length || JSON.stringify(body) !== JSON.stringify(op.body)) return finish();
        } else if (review) {
            path = 'card-roles/review';
            if (op.query !== roleQuery() || !op.ids.every(id => rolePending.value.some(t => t.id === id))) return finish();
            body = { ids: op.ids, action: op.action };
        } else {
            const epoch = labelEpoch;
            await loadCardRoleStatus();
            if (epoch !== labelEpoch || !canUseLabels('jobs')) return;
            const changed = start ? !roleValidBatch.value || Number(cardRoleBatchSize.value) !== op.limit :
                !['pending','rejected'].includes(op.status) || cardRoleQueue.value[op.status] !== op.count;
            if (changed || cardRoleState.running || cardRoleState.connectionStatus !== 'ok' || labelDesk.statusLoading) {
                finish();
                labelNotice('工作狀態或範圍有變，未有提交。請重新核對。', true);
                return focusLabelContent();
            }
            path = start ? 'card-roles/label' : 'card-roles/clear';
            body = start ? { limit: op.limit } : { status: op.status, requeue: true };
        }
        const failed = status => {
            finish();
            const message = status === 409 ? '另有工作佔用中，未能提交。請重新整理。' :
                status === 400 ? '伺服器拒絕了這次修改。請核對輸入。' : '未能核實提交結果。請重新整理，勿重複提交。';
            labelNotice(message, true);
            if (ai && status !== 400) clearAiDraft();
            if (review && status !== 400) loadCardRoleList();
            if (!review && !ai) cardRoleState.connectionStatus = 'unknown';
            focusLabelContent();
        };
        return labelRequest('write', path, data => {
            finish();
            if (ai) {
                loadAiSettings({ keys: Object.keys(body), updated: Array.isArray(data.updated) ? data.updated : [], body });
            } else {
                if (review) {
                    if (!isCount(data.updated) || data.updated > op.ids.length) return failed(0);
                    labelNotice(`已${op.title} ${data.updated} 項，跳過 ${op.ids.length - data.updated} 項。`, data.updated !== op.ids.length);
                    loadCardRoleList();
                } else if (start) {
                    labelDesk.submitted = data.status?.running ? roleTime(data.status.started_at) : '';
                    labelNotice('已接收標註要求，並非完成通知。請核對下方工作狀態。');
                } else {
                    const count = n => isCount(n) ? n : '未知';
                    labelNotice(`已刪除 ${count(data.deleted)} 項，涉及 ${count(data.affected_cards)} 張卡，重新排隊 ${count(data.requeued)} 張。`, data.deleted !== op.count);
                }
                loadCardRoleStatus();
            }
            focusLabelContent();
        }, failed, finish, body);
    }

    // studio:labels end
    // studio:sources begin
    // 牌組來源：手動提交與結果。202 只是接收；409 的持鎖者不等於本次工作。
    const shopNames = { daily: '前頁更新', history: '歷史補漏', gap_fill: '手動補漏', full: '完整掃描', detail_backfill: '詳情回填' };
    const taskStates = { mapping: mappingState, limitless: limitlessUpdateState, rematch: limitlessRematchState,
        manual: limitlessManualState };
    const sourceJP = computed(() => deckAdminTab.value === 'jp');
    const sourceRiskPhrase = computed(() => sourceJP.value ? (clearIdMapping.value ? '清除牌組及對照表' : '清除匯入牌組') : '重設 Meta');
    const riskReady = () => sourceRisk.acknowledged && sourceRisk.phrase.trim() === sourceRiskPhrase.value;
    const sourceRiskReady = computed(riskReady);
    const sourceReady = key => !!sourceReads[key]?.checked && !sourceReads[key].error;
    const sourceClearReady = computed(() => sourceReady('stats') && Number.isInteger(dbStats.value?.decks_total) &&
        (!clearIdMapping.value || Number.isInteger(dbStats.value?.mapping_total)));
    const sourceBlocked = computed(() => {
        const keys = sourceJP.value ? ['shop','mapping'] : ['limitless','rematch'];
        if (!sourceJP.value && sourceReads.manual?.error) return '指定更新狀態未知，請先核對原任務。';
        if (keys.some(k => !sourceReady(k))) return keys.some(k => sourceReads[k]?.error) ?
            '任務狀態未知，請重新整理再操作。' : '正在核對任務狀態…';
        if (sourceJP.value) {
            if (Object.values(shopModes).some(s => s.running) || mappingState.running) return '奶爸有任務進行中，請等候寫入鎖釋放。';
        } else if (limitlessUpdateState.running || limitlessRematchState.running || limitlessManualState.running) {
            return 'Limitless 有任務進行中，請等候寫入鎖釋放。';
        }
        return '';
    });
    const sourceMetaBlocked = computed(() => !sourceReady('annotate') ? '未能確認整理進度' :
        formatAnnotateStatus.value?.running || formatAnnotateStatus.value?.queued?.length ? '正在整理簡報' :
        sourceReads.annotate?.loading ? '正在核對整理進度' : '');
    const sourceWriteAllowed = tab => canReadSource() && (!auth || deckAdminTab.value === tab) && !sourceBusy.value;
    const sourceInt = (value, min, max) => Number.isInteger(value) && value >= min && value <= max;
    const sourceEmpty = value => value == null || value === '';
    const sourceLimit = value => sourceEmpty(value) ? null : value;
    const sourceRegion = id => id.startsWith('jp-') ? '日本' : '全球';
    const sourceLockMessage = data => {
        const holder = data.holder || {};
        const name = pipelineTitles[holder.pipeline] || holder.pipeline || holder.scope || '其他任務';
        const lease = holder.lease_until ? ` 租約至 ${String(holder.lease_until).slice(0,19)} UTC，可續期。` : '';
        const id = holder.run_id || data.run_id;
        return `提交時未獲寫入鎖（409），沒有派工。當時持鎖：${name}${id ? ' · ' + id : ''}。${lease}請重新整理後再試。`;
    };
    function trackAccepted({ channel, mode, kind, pipeline }, data) {
        const id = extractRunId(data);
        const task = channel === 'shop' ? shopModes[mode] : taskStates[channel];
        const status = sourceRecord(data.status) ? data.status : {};
        const jobStatus = data.job_status || status.job_status || (data.duplicate ? data.status : 'queued');
        assignSourceTask(task, { ...status, mode, kind, run_id: id, job_status: jobStatus });
        if (channel === 'manual') return pollLimitlessManualJob(id, kind);
        const read = sourceReads[channel] ||= {};
        read.expected = { id, mode, pipeline }; // Keep following this run even on a manual refresh.
        if (channel === 'shop') read.mode = mode;
        pollSourceTask(channel, sourceTaskPaths[channel], channel === 'shop' ? null : task);
    }
    async function sendSourceAction(action) {
        const { key, tab, url, body, prefix, title, channel, prompt, before, complete } = action;
        if (!sourceWriteAllowed(tab)) return;
        if (auth && (channel || action.destructive) && sourceBlocked.value) return sourceMessage(sourceBlocked.value);
        if (auth && (key === 'briefs' || key === 'resetMeta') && sourceMetaBlocked.value) return sourceMessage(sourceMetaBlocked.value);
        const current = sourceTicket();
        const payload = body === undefined ? undefined : JSON.stringify(body);
        const signature = JSON.stringify([url,payload]);
        const retryKey = sourceReceipts.get(signature)?.key;
        if (prompt && !confirm(prompt + (retryKey ? '\n上次結果未知。請先確認未重複執行。' : ''))) return;
        if (!current()) return;
        pendingActions[key] = true;
        sourceFocus('.source-submitting');
        if (key === 'briefs') formatBriefRunning.value = true;
        if (key === 'resetMeta') {
            formatMetaResetting.value = true;
            formatMetaResetMessage.value = '';
            formatMetaResetOk.value = false;
        }
        const failed = message => {
            if (key === 'resetMeta') formatMetaResetMessage.value = message;
            sourceMessage(message);
        };
        const uncertain = `${title}：未能確認結果，伺服器可能已執行。請先重新整理核對，切勿重複提交。`;
        try {
            if (before) {
                const verified = await before();
                if (!current()) return;
                if (!verified || (auth && sourceBlocked.value)) return failed('未提交。狀態、授權或影響範圍已變更或未能核實，請重新整理再確認。');
            }
            const idempotencyKey = retryKey || makeIdempotencyKey(prefix);
            const headers = { 'Idempotency-Key': idempotencyKey };
            if (payload !== undefined) headers['Content-Type'] = 'application/json';
            sourceReceipts.set(signature, { tab, key: idempotencyKey });
            const response = await sourceRequest(url, current, { method: 'POST', headers, body: payload });
            if (!current() || !response) return;
            const { res, data } = response;
            if (res.status >= 500 || (res.ok && typeof data.success !== 'boolean' && res.status !== 202)) return failed(uncertain);
            if (channel && res.status === 202 && !extractRunId(data)) return failed(uncertain);
            sourceReceipts.delete(signature);
            if (res.status === 409) {
                if (data.message === 'Idempotency key reused with different parameters') {
                    return failed('相同請求編號的參數不一致，沒有重複執行。請先核對原任務。');
                }
                if (key === 'stopRematch') {
                    pollRematchStatus();
                    return failed('停止要求未獲接納。任務可能已結束，正在核對狀態。');
                }
                if (channel === 'shop' && !data.holder?.pipeline) {
                    pollSourceTask('shop', sourceTaskPaths.shop, null, { legacy: extractRunId(data), mode: action.mode });
                }
                return failed(sourceLockMessage(data));
            }
            if (!res.ok || data.success === false) {
                if (data.duplicate) return failed(`同一請求已有紀錄：${pipelineStates[data.status] || '未知'}。未重複派工。`);
                return failed(`${title}未獲接納（HTTP ${res.status}）。${res.status === 400 ? '請核對參數及授權。' : '請重新整理再試。'}`);
            }
            if (channel && (res.status === 202 || data.duplicate || data.status?.running || (extractRunId(data) && !data.result))) {
                if (!extractRunId(data)) return failed(uncertain);
                trackAccepted(action, data);
                sourceMessage(data.duplicate ? '同一請求已有紀錄，正在核對原任務，沒有重複派工。' : `${title}已獲接納，請查看任務進度。`, false);
            } else if (data.duplicate) {
                sourceMessage(`沒有重複執行。原任務：${pipelineStates[data.status] || '未知'}。請核對最新資料。`);
                refreshSource();
            } else if (complete) complete(data);
            else {
                sourceMessage(`${title}已完成。`, false);
                refreshSource();
            }
        } catch {
            if (current()) failed(uncertain);
        } finally {
            if (current()) {
                pendingActions[key] = false;
                if (key === 'briefs') formatBriefRunning.value = false;
                if (key === 'resetMeta') formatMetaResetting.value = false;
                if (action.destructive) resetSourceRisk();
            }
        }
    }
    function startShopTask(mode) {
        if (!sourceWriteAllowed('jp') || Object.values(shopModes).some(state => state.running) || mappingState.running) return;
        const full = mode === 'full';
        if (full && (!sourcePaged.value || !sourceOverviewFresh())) return sourceMessage('未能確認分頁授權，不能完整掃描。請重新整理。');
        const bots = full ? fullUpdateBotCount.value : dailyUpdateBotCount.value;
        if (!sourceInt(bots,1,16)) return sourceMessage('請輸入 1 至 16 的整數作為機器人數目。');
        const title = full ? '完整掃描奶爸列表' : '更新奶爸前頁';
        return sendSourceAction({ key: full ? 'fullDeck' : 'dailyDeck', tab: 'jp', channel: 'shop', mode, title,
            pipeline: 'jp_decks.' + mode, prefix: 'shop-' + mode, url: 'deck-update/' + mode, body: { bot_count: bots },
            prompt: `${title}？使用 ${bots} 個機器人讀取日本及國際牌組，寫入資料庫。${full ? '會長時間佔用牌組寫入鎖，詳情仍受上限限制。' : '不會改動日更排程。'}`,
            before: full ? async () => await loadUpdateOverview() && sourcePaged.value : null });
    }
    const startDailyUpdate = () => startShopTask('daily');
    const startFullUpdate = () => startShopTask('full');
    function startGapFill() {
        const paged = sourcePaged.value;
        const mode = paged ? 'gap_fill' : 'history';
        return sendSourceAction({ key: 'gapFill', tab: 'jp', channel: 'shop', mode, title: '手動補漏',
            pipeline: 'jp_decks.' + mode, prefix: 'shop-gap', url: 'deck-update/gap-fill', body: {},
            prompt: paged ? '輪轉檢查奶爸列表並補回缺漏？會佔用牌組寫入鎖。' : '檢查兩個首頁及補回待處理詳情？不會掃描歷史分頁。',
            before: auth ? async () => await loadUpdateOverview() && updateOverview.snapshot.paged_shop === paged : null });
    }
    function startMapping() {
        const count = mappingBotCount.value;
        if (!sourceInt(count,1,32)) return sourceMessage('請輸入 1 至 32 的整數作為機器人數目。');
        return sendSourceAction({ key: 'mapping', tab: 'jp', channel: 'mapping', title: '更新卡牌對照表',
            pipeline: 'jp_decks.mapping', prefix: 'deck-map', url: 'deck-mapping/start', body: { bot_count: count },
            prompt: `使用 ${count} 個機器人核對 1 至 100000 號卡牌變體？這會寫入對照表，可能長時間阻礙兩個來源更新。` });
    }
    function startLimitlessUpdate() {
        const regions = [];
        if (limitlessRegionGlobal.value) regions.push('global');
        if (limitlessRegionJp.value) regions.push('jp');
        if (!regions.length) return sourceMessage('請最少選擇一個賽事地區。');
        const stale = limitlessStaleHours.value;
        const tournaments = sourceLimit(limitlessMaxTournaments.value), decks = sourceLimit(limitlessMaxDecks.value);
        if (!sourceInt(stale,0,87600)) return sourceMessage('過期時數須為 0 至 87600 的整數。');
        if ([tournaments,decks].some(n => n !== null && !sourceInt(n,1,50000))) return sourceMessage('上限請留空或填寫 1 至 50000 的整數。');
        const bling = !!limitlessIncludeBling.value;
        return sendSourceAction({ key: 'limitless', tab: 'cl', channel: 'limitless', pipeline: 'limitless',
            title: '批量更新賽事', url: 'limitless/update/start', prefix: 'll-start',
            body: { include_bling: bling, regions, stale_hours: stale, max_tournaments: tournaments, max_decks: decks },
            prompt: `批量更新${regions.map(r => r === 'jp' ? '日本' : '全球').join('、')}賽事？\n${stale ? '過期時數：' + stale : '強制重抓，不略過新資料'}。賽事上限：${tournaments ?? '不另設'}；每場牌組上限：${decks ?? '不另設'}。${bling ? '包括' : '不包括'} MaxRarity。可能長時間佔用寫入鎖。` });
    }
    function startLimitlessManual(kind) {
        if (limitlessManualState.running) return;
        const tournament = kind === 'tournament';
        const id = (tournament ? limitlessManualTournament : limitlessManualDeck).value.trim();
        const title = tournament ? '更新指定賽事' : '更新指定牌組';
        if (!/^(jp-)?[0-9]+$/.test(id)) return sourceMessage('請輸入數字 ID，日本賽事或牌組請加 jp- 前綴。');
        const body = { include_bling: !!limitlessIncludeBling.value, async: true };
        if (tournament) {
            const max = sourceLimit(limitlessMaxDecks.value);
            if (max !== null && !sourceInt(max,1,50000)) return sourceMessage('每場牌組上限請留空或填寫 1 至 50000 的整數。');
            Object.assign(body, { stale_hours: 0, max_decks: max });
        }
        return sendSourceAction({ key: tournament ? 'llTournament' : 'llDeck', tab: 'cl', channel: 'manual', kind,
            pipeline: 'limitless.' + kind, prefix: 'll-' + kind, url: `limitless/update/${kind}/${encodeURIComponent(id)}`, title, body,
            prompt: `${title}（${sourceRegion(id)} · ${id}）？\n強制重抓。${tournament ? '牌組上限：' + (body.max_decks ?? '不另設') + '。' : ''}${body.include_bling ? '包括' : '不包括'} MaxRarity。` });
    }
    const updateLimitlessTournament = () => startLimitlessManual('tournament');
    const updateLimitlessDeck = () => startLimitlessManual('deck');
    function startLimitlessRematch() {
        const languages = rematchLanguages();
        if (!languages.length) return sourceMessage('請最少選擇一種語言。');
        const limit = sourceLimit(limitlessRematchLimit.value);
        if (limit !== null && !sourceInt(limit,0,1000000)) return sourceMessage('處理上限請留空或填寫 0 至 1000000 的整數。');
        const tcgdex = !!limitlessRematchTcgdex.value;
        return sendSourceAction({ key: 'rematch', tab: 'cl', channel: 'rematch', pipeline: 'limitless.rematch',
            title: '重新對卡', url: 'limitless/rematch/start', prefix: 'll-rematch',
            body: { limit: limit || null, use_tcgdex: tcgdex, languages },
            prompt: `重新配對 ${languages.join('、').toUpperCase()} 的缺卡、失效及低信心紀錄？\n處理上限：${limit || '全部'}。${tcgdex ? '會向 TCGdex 查詢，需時較長。' : '不查詢 TCGdex。'}已寫入的結果不能靠停止任務復原。` });
    }
    function stopLimitlessRematch() {
        const task = limitlessRematchState;
        if (!task.running || task.status === 'cancelling' || !task.run_id || task.connectionStatus !== 'ok') return;
        const id = task.run_id;
        // /rematch/stop targets whichever job holds the lock *later*. Bind cancellation to the displayed run instead.
        return sendSourceAction({ key: 'stopRematch', tab: 'cl', title: '要求停止對卡', url: jobPath(id) + '/cancel',
            prefix: 'll-rematch-stop', prompt: `要求停止對卡任務 ${id}？已寫入的配對不會復原。`,
            complete: () => {
                if (task.run_id === id && task.running) task.status = 'cancelling';
                sourceMessage('已要求停止，請等候任務確認。已寫入的配對不會復原。', false);
                pollRematchStatus();
            } });
    }
    const runMonthlyFormatBriefs = () => sendSourceAction({ key: 'briefs', tab: 'cl', title: '產生 Meta 簡報',
        url: 'limitless-meta/briefs/run', prefix: 'meta-briefs', body: { days: 30, quota: 20, format: 'standard' },
        prompt: '按最近 30 日標準賽制數據，新增最多 20 份簡報？會使用 AI 額度，費用不詳。此操作沒有伺服器防重保證。',
        complete: data => {
            formatBriefRun.value = data;
            sourceMessage(`新建 ${data.created_count ?? '未知'} 份簡報，略過 ${data.skipped_count ?? '未知'} 份。AI 整理不等於已覆核。`, false);
            pollFormatAnnotateStatus();
        } });
    function clearAllDecks() {
        if (auth && (!riskReady() || !sourceClearReady.value)) return;
        const mapping = !!clearIdMapping.value;
        const decks = dbStats.value?.decks_total;
        const mappings = dbStats.value?.mapping_total;
        const scope = mapping ? '同時刪除 id_mapping，影響 PTCG Live 匯出及日文牌組解析' : '保留 id_mapping';
        if (!auth && !confirm('清空所有匯入牌組？此操作不能撤銷。')) return;
        return sendSourceAction({ key: 'clearDecks', tab: 'jp', title: '清除匯入牌組', destructive: true,
            url: 'deck-update/clear', prefix: 'clear-decks', body: { clear_id_mapping: mapping },
            prompt: `最後確認：清空所有匯入牌組（包括 DJ 和 DE）、卡牌明細及搜尋索引？\n${scope}。無法撤銷。`,
            before: auth ? async () => await loadDbStats() && sourceClearReady.value && dbStats.value.decks_total === decks &&
                (!mapping || dbStats.value.mapping_total === mappings) && riskReady() && mapping === clearIdMapping.value : null,
            complete: () => {
                sourceMessage(`已清除匯入牌組、明細及索引。${mapping ? '已刪除' : '已保留'} id_mapping。請核對待補佇列及游標。`, false);
                loadDbStats();
                loadUpdateOverview();
            } });
    }
    function resetFormatMetaData() {
        if (auth && !riskReady()) return;
        return sendSourceAction({ key: 'resetMeta', tab: 'cl', title: '重設 Meta', destructive: true,
            url: 'limitless-meta/reset', prefix: 'meta-reset',
            prompt: '最後確認：永久刪除全部 Meta 簡報、人手及 AI 修訂、統計快取？保留 Limitless 賽事及牌組。這裏無法復原。',
            before: auth ? async () => await pollFormatAnnotateStatus() && !sourceMetaBlocked.value && riskReady() : null,
            complete: data => {
                formatBriefRun.value = null;
                formatMetaResetOk.value = true;
                formatMetaResetMessage.value = `已重設 Meta。刪除簡報 ${data.deleted_briefs ?? '未知'} 份、快取 ${data.deleted_caches ?? '未知'} 筆。` +
                    `重設版本：${data.reset_epoch ?? '未知'}。簡報快照：${data.backup_id ?? '未確認'}。賽事及牌組已保留。`;
                sourceMessage(formatMetaResetMessage.value, false);
                pollFormatAnnotateStatus();
            } });
    }

    // Read model: never infer a run, a zero count or full coverage from a date or a cursor.
    const sourceSchedule = computed(() => {
        const snapshot = updateOverview.snapshot || {};
        const jobs = snapshot.jobs || [];
        const jp = sourceJP.value;
        const keys = jp ? ['jp_decks.daily','jp_decks.history'] : ['limitless','limitless.history'];
        const pick = pipeline => jobs.find(job => job?.pipeline === pipeline) || { pipeline, status: 'unknown' };
        const dates = snapshot.dates || {};
        const regions = jp ? [['日本 · DJ','shop_jp'],['國際 · DE','shop_en']] :
            [['全球','limitless_global'],['日本 · City Leagues','limitless_jp']];
        const cursors = Array.isArray(snapshot.cursors) ? snapshot.cursors : [];
        const pages = jp ? ['shop:history:DJ','shop:history:DE'] : ['limitless.history:global','limitless.history:jp'];
        const jobsForSource = keys.map(pick);
        return { ...snapshot, jobs: jobsForSource, official: pick('card_db'),
            regions: regions.map(([label,key], i) => ({ label, date: dates[key], page: cursors.find(r => r?.source === pages[i])?.next_page })),
            backlog: jp ? snapshot.shop_backlog : snapshot.limitless_snapshot_gaps };
    });
    const sourceDue = due => !due ? '未知' : String(due).replace(/^history:(\d{4}-\d\d-\d\d)T(\d\d:\d\d)Z$/, '$1 $2 UTC');
    const sourceShopHistory = computed(() => Object.entries(shopModes).map(([mode,task]) => ({
        label: shopNames[mode], date: task.last_run, summary: task.last_summary })));
    const sourceTaskRows = computed(() => {
        const mode = sourceReads.shop?.mode;
        const rows = sourceJP.value ? [['shop',shopNames[mode] || '奶爸更新',shopModes[mode]],['mapping','卡牌對照表',mappingState]] :
            [['limitless','批量更新',limitlessUpdateState],['rematch','重新對卡',limitlessRematchState],
                ['manual',limitlessManualState.kind === 'deck' ? '指定牌組' : '指定賽事',limitlessManualState]];
        return rows.filter(([key,,task]) => sourceReads[key]?.error || task?.run_id || task?.running ||
            (task?.status && task.status !== 'idle')).map(([key,title,task]) => {
            const read = sourceReads[key] || {};
            const status = read.error || task?.connectionStatus === 'unknown' ? 'unknown' : task?.status || 'unknown';
            const progress = task?.progress;
            const known = Number.isFinite(progress) && progress > 0 && progress <= 100 && !read.error && status !== 'queued';
            return { key, title, task, read, status, progress: known ? progress : null,
                warning: ['failed','partial','expired','unknown'].includes(status),
                message: !task?.message || Object.hasOwn(pipelineStates,task.message) ? '' : task.message };
        });
    });

    // studio:sources end
    // studio:catalog begin
    // Only confirmed gaps in the saved plan can authorise a repair. Local card
    // samples, binding counts and failed probes are not repair instructions.
    const catalogGaps = { jp_lag: 'DJ 數量差距', jp_missing_newest: 'DJ 首頁遺漏', empty_imported_decks: 'Shop 空牌表',
        limitless_empty_decks: 'Limitless 空牌表', limitless_partial_snapshots: 'Limitless 快照缺口' };
    const catalogRepairTasks = {
        shop_full: ['掃描 Shop 全列表（DJ 及 DE）', 'jp_lag'],
        shop_daily: ['執行 Shop 日常更新（DJ 及 DE）', 'jp_missing_newest'],
        shop_detail_backfill: ['補回 Shop 牌組詳情', 'empty_imported_decks'],
        limitless_fill: ['補回 Limitless 牌表（最多 80 副）', 'limitless_empty_decks', 'limitless_partial_snapshots'],
    };
    const catalogProbes = { ...catalogGaps, shop_lag:'DJ 數量差距', shop_remote:'Shop 日文來源',
        tw_empty_sets:'繁中空系列', jp_empty_sets:'日文空系列', tw_incomplete_cards:'繁中卡資料不全', jp_incomplete_cards:'日文卡資料不全',
        jp_deck_total:'Shop 本地牌組', jp_deck_local:'DJ 本地牌組', limitless_deck_total:'Limitless 牌組',
        limitless_tournament_total:'Limitless 賽事', limitless_unmapped_decks:'至少 3 張未配對的牌組',
        limitless_unmapped:'未配對日文卡', pending_bindings:'待覆核綁定', provisional_open:'臨時卡' };
    const catalogReport = computed(() => dataHealthState.report);
    const catalogReportInfo = computed(() => {
        const report = catalogReport.value || {}, counts = report.counts || {};
        const unknown = new Set(catalogArray(report.unknown_probes));
        for (const [key, probe] of Object.entries(report.probes || {})) if (probe?.status === 'unknown') unknown.add(key);
        const issues = catalogArray(report.issues)
            .filter(text => typeof text === 'string' && !(unknown.size && text.startsWith('部分探針狀態未知')))
            .map(text => text.replace('（參考，唔會單靠呢項觸發狂爬）','（本地參考）'));
        const plan = catalogArray(report.repair_plan);
        const tasks = [];
        let valid = report.needs_repair === true && plan.length > 0 && !report.error;
        for (const step of plan) {
            if (!Object.hasOwn(catalogRepairTasks,step?.task)) { valid = false; continue; }
            const [name,...keys] = catalogRepairTasks[step.task];
            const evidence = keys.filter(key => catalogCount(counts[key]) && counts[key] > 0 &&
                !unknown.has(key === 'jp_lag' ? 'shop_lag' : key) && !(key.startsWith('jp_') && unknown.has('shop_remote')));
            if (!evidence.length) valid = false;
            tasks.push(`${name}：${evidence.map(key => `${catalogGaps[key]} ${counts[key]} 副`).join('、') || '缺乏可核實數據'}`);
        }
        const uncertain = unknown.size || report.status === 'unknown' || report.error || !report.status;
        const heading = uncertain ? '部分結果未能確認' : (issues.length || report.status === 'missing' || plan.length) ?
            '有項目待跟進' : report.status === 'ok' && Array.isArray(report.issues) ? '本次檢查未見缺口' : '缺乏檢查結果';
        const bound = catalogId(report.id) && typeof report.data_generation === 'string' && !!report.data_generation.trim();
        const reason = dataHealthState.staleReport || !bound ? '報告未能核實，請重新掃描。' :
            report.repair_started ? '此報告已用於修復。再次修復前請重新掃描。' :
            !valid ? '沒有具備完整證據的牌組修復計劃。' : '';
        return { heading, counts, issues, unknown: [...unknown].map(key => catalogProbes[key] || key), tasks, reason,
            canAck: catalogId(report.id) && !report.acknowledged && !dataHealthState.staleReport };
    });
    const scanDataHealth = () => catalogStart('health','data_health.scan','/api/admin/data-health/scan',{async:true},
        '重新掃描及儲存報告？',['檢查本地卡庫及牌組，連接 Shop 日文來源（DJ）。', '會佔用牌組寫入鎖，不會自動修復。'],'開始掃描');
    const repairDataHealth = () => {
        const report = catalogReport.value, info = catalogReportInfo.value;
        // The legacy JS caller supplies only a bound report pair. The actual
        // administrator view always requires the plan and its matching counts.
        if (!report || !catalogId(report.id) || !report.data_generation) return;
        if (info.reason && (auth || 'repair_plan' in report || typeof document !== 'undefined')) return;
        const body = { report_id:report.id, data_generation:report.data_generation };
        return catalogStart('health','data_health.repair','/api/admin/data-health/repair',body,
            `按報告 #${report.id} 修復牌組？`,[...info.tasks,`資料版本：${report.data_generation}`,
                '會寫入牌組並重新掃描。並非重建卡庫，亦不會重設排程。'],'確認修復');
    };
    const acknowledgeDataHealth = () => {
        const report = catalogReport.value;
        if (!catalogReportInfo.value.canAck || catalogBusy('health')) return;
        return catalogAsk('health',`確認已知悉報告 #${report.id}？`,[
            '會為所有管理員標記為已知悉。缺口仍會保留，不會啟動修復。'], '為全體確認', () => {
            if (catalogReport.value !== report || !catalogReportInfo.value.canAck || catalogBusy('health')) return;
            catalogStopStatus('health');
            catalog.error = catalog.notice = '';
            catalog.submitting = '正在確認報告…';
            catalogFocus();
            return catalogIO('health','submit',async (send,current) => {
                const data = await send('/api/admin/data-health/ack',{report_id:report.id});
                if (!current()) return;
                if (!data.success || data.report?.id !== report.id || data.report.acknowledged !== true) throw new Error('未能核實確認結果，請重新查詢。');
                dataHealthState.report = data.report;
                catalog.notice = `全體已知悉報告 #${report.id}，未有執行修復。`;
            }, error => { catalog.error = `未能確認報告。${error.message}`; }, () => { catalog.submitting = ''; });
        });
    };

    const catalogRowStatus = { pending:'待覆核', unresolved:'未配對', approved:'已批准', rejected:'已否決',
        review_required:'需要覆核', replaced:'已取代', promoted:'已轉正' };
    function catalogEditBinding(id = null) {
        catalogAbort('candidate');
        catalog.editId = id;
        catalog.candidate = null;
        catalog.candidateBusy = false;
        catalog.candidateError = catalog.reviewError = catalog.newId = '';
        if (id) catalogFocus('.cat-reassign input');
    }
    function catalogResetRows() {
        cardBindings.value = provisionalList.value = [];
        catalog.rowQuery = '';
        catalog.pageNumber = 1;
        catalog.statusFilter = 'pending';
        catalogEditBinding();
    }
    function catalogLoadRows(page, reset = false) {
        if (!catalogAllows(page) || catalog.submitting) return;
        const bindings = page === 'bindings';
        const rows = bindings ? cardBindings : provisionalList;
        const filter = bindings && catalog.statusFilter ? `?status=${encodeURIComponent(catalog.statusFilter)}` : '';
        const path = bindings ? '/api/admin/card-bindings' + filter : '/api/admin/provisional/list';
        catalogEditBinding();
        if (reset) {
            rows.value = [];
            catalog.notice = catalog.rowQuery = '';
            catalog.pageNumber = 1;
        }
        catalog.listBusy = true;
        catalog.listError = '';
        return catalogIO(page,'rows',async (send,current) => {
            const data = await send(path);
            if (!current()) return;
            const list = bindings ? data.bindings : data.cards;
            if (!data.success || !Array.isArray(list) || list.some(row => !row || typeof row !== 'object')) throw new Error('未能讀取清單。');
            if (bindings) {
                rows.value = list.filter(row => !catalog.statusFilter || row.status === catalog.statusFilter);
            } else {
                // Do not retain extraction payloads or raw AI notes in the UI.
                rows.value = list.map(({temp_card_id,name,status,set_code,set_number,created_at,replaced_by}) =>
                    ({temp_card_id,name,status,set_code,set_number,created_at,replaced_by}))
                    .sort((a,b) => Number(b.status === 'review_required') - Number(a.status === 'review_required'));
            }
            catalog.pageNumber = Math.min(catalog.pageNumber,catalogRows.value.pages);
            catalog.listNote = `讀取於 ${catalogNow()}`;
        }, error => { catalog.listError = error.message; }, () => { catalog.listBusy = false; });
    }
    const loadCardBindings = () => catalogLoadRows('bindings');
    const loadProvisionalCards = () => catalogLoadRows('provisional');
    const catalogRows = computed(() => {
        const all = catalog.page === 'bindings' ? cardBindings.value : provisionalList.value;
        const query = catalog.rowQuery.trim().toLowerCase();
        const rows = all.filter(row => !query || [row.name,row.temp_card_id,row.set_code,row.set_number,row.source_name,row.source_key,
            row.source_set_code,row.source_set_number,row.tw_card_id,row.tw_name,row.tw_set_code,row.tw_set_number]
            .join(' ').toLowerCase().includes(query));
        const start = (catalog.pageNumber-1)*10;
        return { total:all.length, count: rows.length, items:rows.slice(start,start+10), pages:Math.max(1,Math.ceil(rows.length/10)) };
    });
    function catalogRowPage(n) {
        catalogEditBinding();
        catalog.pageNumber = n;
        catalogFocus('.cat-list-head');
    }
    function catalogImage(url) {
        if (typeof url !== 'string' || !/^\/images(?:_jp)?\/(?!\/)/.test(url) || /\\|\.\.|[?#]/.test(url)) return '';
        return url;
    }
    function catalogPhotoLink(url) {
        return catalogImage(url) || (typeof url === 'string' && /^https:\/\/[^\s@]+$/i.test(url) ? url : '');
    }
    function catalogCandidate() {
        const id = catalog.newId.trim();
        if (!catalogAllows('bindings') || !id || catalog.candidateBusy) return;
        catalog.candidateBusy = true;
        catalog.candidateError = '';
        catalog.candidate = null;
        return catalogIO('bindings','candidate',async (send,current) => {
            const rows = await send('/api/cards/batch',{ids:[id]});
            if (!current() || catalog.newId.trim() !== id) return;
            const row = catalogArray(rows).find(r => String(r.card_id) === id && !r.replaced_by && r.source === 'official');
            if (!row) throw new Error('找不到有效的官方繁中卡，請核對 ID。');
            const { name,card_id,set_code,set_number,image_url } = row;
            catalog.candidate = { name,card_id,set_code,set_number,image_url };
        }, error => { catalog.candidateError = error.message; }, () => { catalog.candidateBusy = false; });
    }
    function catalogReviewable(item) {
        return catalogId(item.id) && ['jp','en'].includes(item.source_lang) && !!item.source_key &&
            !catalog.listError && !catalog.listBusy && !catalog.submitting;
    }
    const reviewCardBinding = (item,action) => {
        if (!catalogReviewable(item) || !cardBindings.value.includes(item) || !['approve','reject','reassign'].includes(action)) return;
        if (action === 'reassign' && (catalog.editId !== item.id || !catalog.candidate || String(catalog.candidate.card_id) !== catalog.newId.trim())) return;
        const reject = action === 'reject', swap = action === 'reassign';
        const target = swap ? catalog.candidate.card_id : item.tw_card_id;
        if (!reject && !target) return;
        const label = reject ? '否決綁定' : swap ? '改綁並批准' : '批准綁定';
        const body = { id:item.id, action:reject ? 'reject' : 'approve', tw_card_id:reject ? null : target };
        return catalogAsk('bindings',`${label}？`,[
            `${item.source_key} · ${item.source_name || '未有名稱'}`,
            reject ? '移除此來源在 Limitless 牌組的繁中對應。' : `對應至 ${swap ? catalog.candidate.name : item.tw_name || '繁中卡'}（ID ${target}）`,
            '會更新相同來源印刷的 Limitless 對應，不修改 Shop 對照。'], label, () => {
            if (!catalogReviewable(item) || !cardBindings.value.includes(item)) return;
            catalog.submitting = '正在提交覆核…';
            catalog.reviewError = catalog.notice = '';
            catalogFocus('.cat-list-head');
            return catalogIO('bindings','review',async (send,current) => {
                const data = await send('/api/admin/card-bindings/review',body);
                if (!current()) return;
                if (!data.success) throw new Error('未能核實覆核結果。');
                catalog.notice = `${item.source_key}：已${label}。健康報告的數字以掃描時為準。`;
                catalog.submitting = '';
                cardBindings.value = cardBindings.value.filter(row => row.id !== item.id);
                loadCardBindings();
            }, error => {
                catalog.reviewError = `覆核未獲確認。${error.message}`;
                if (!error.status || error.status >= 500) catalog.listError = '請重新讀取清單，核對結果後才再提交。';
            }, () => { catalog.submitting = ''; });
        });
    };
    // studio:catalog end
    return {
        // studio:catalog begin
        catalog, catalogAuthorized, catalogTask, catalogNames, catalogEnter, catalogClose, catalogConfirm, catalogStatus, catalogBusy,
        catalogSets, catalogSelection, catalogGroups, catalogToggleSets, catalogLoadSets, catalogMode, catalogSync, catalogDirectoryStatus,
        catalogInvalid, catalogStartOfficialJP, catalogJPTotal, catalogJPSelected, catalogSetCode, catalogLimits,
        catalogReport, catalogReportInfo, catalogProbes, catalogArray, catalogRowStatus, catalogRows, catalogRowPage, catalogLoadRows,
        catalogImage, catalogPhotoLink, catalogEditBinding, catalogReviewable, catalogCandidate,
        showUpdateModal, uiState, versionInfo, customUrl, updateState, officialJPState, pollUpdateStatus,
        expansionList, expansionGrouped, selectedExpansions, selectedRegulations, updateJapanese, skipImages,
        loadingExpansions, fetchExpansions, openUpdateModal, checkVersion, startUpdate,
        // studio:catalog end
        // studio:people begin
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
        peopleAllowed, peopleViewport, peopleSelf, peopleLastAdmin, peopleList, peopleFilters, peopleCounts,
        peopleRows, peoplePage, peoplePages, clearPeopleFilter, peopleMaskEmail, peopleRole, peopleAI,
        peopleVerified, peopleDate, person, personStep, personLabel, canChangePerson, personConfirmed,
        confirmPerson, seasonView, seasonDiff, seasonChanged, reviewSeason,

        // studio:people end
        // studio:content begin
        showDeckManager, adminDecks, deckManagerLoading, deckManagerSearch, deckManagerShowAll,
        filteredAdminDecks, openDeckManager, loadAdminDecks, closeDeckManager, changeDeckScope,
        contentAdmin, contentImage, deckResult, observeDeckManagerTab, cardEntry,
        // studio:content end
        // studio:sources begin
        // 牌組來源
        sourceTools, sourceDenied, sourceNotice, sourceRisk, sourceHeight, switchSourcePane,
        sourceBusy, sourceJP, sourcePaged, sourceReads, sourceReady, sourceClearReady, sourceBlocked, sourceMetaBlocked,
        resetSourceRisk, sourceRiskPhrase, sourceRiskReady, sourceSchedule, sourceDue, sourceShopHistory,
        sourceTaskRows, refreshSource, pollFormatAnnotateStatus, detachManualJob,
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
        updateOverview, loadUpdateOverview, pipelineTitles, pipelineStates,
        startMapping,
        pollMappingStatus,

        // studio:sources end
        // studio:labels begin
        labelDesk, labelAllowed, labelBusy, enterLabelPage, refreshLabels, acceptLabelAction, cancelLabelAction,
        roleNames, roleStatuses, rolePending, rolePages, roleMetrics, roleCanRun, roleValidBatch, filterCardRoles,
        labelAiFields, labelAiErrors, labelAiChanges, labelAiCanSave, labelAiPreview,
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

        // studio:labels end
        // studio:catalog begin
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

        // studio:catalog end
        // studio:sources begin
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

        // studio:sources end
        // studio:catalog begin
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
        showJPUpdateModal,
        // studio:catalog end
    };
}
