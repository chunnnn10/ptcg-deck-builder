// IO owns the resource requests, versions and import transaction. The first result
// is preloaded by IO; it is not a request to advance a phone through two screens.
function useStudioEvents({ ioManager: io, workspaceAPI }) {
    const { computed, reactive, ref, watch, nextTick } = Vue;
    const visible = io.showLimitlessDeckLibrary;
    const step = ref('tournaments');
    const meta = computed(() => io.limitlessMobileTab.value === 'field');
    const query = ref('');
    const submitted = ref('');
    const page = ref(1);
    const order = ref('placement');
    const target = ref(null);
    const listView = ref(false);
    const summary = useStudioEventSummary(io, workspaceAPI);
    const field = ref(null);
    const hasIndex = ref(false);
    const slow = ref('');
    const regionName = region => ({ global: '國際', jp: '日本' })[region] || region || '地區未詳';
    const formatName = format => ({ standard: '標準賽', 'standard-jp': '日本標準賽', expanded: '擴充賽' })[format] || format;
    const tournament = computed(() => io.selectedLimitlessTournament.value || target.value || io.limitlessTournaments.value[0]);
    const detail = io.selectedLimitlessDeck;
    const entry = io.selectedLimitlessEntry;
    // The combo endpoint can finish after the cards. Keep the tournament name
    // for the selected deck stable and label the inference separately.
    const deckName = computed(() => io.getLimitlessDeckName(entry.value || detail.value?.deck));
    const rankings = computed(() => {
        const rows = io.limitlessDecks.value.slice();
        if (order.value === 'player') return rows.sort((a,b) => (a.player_name || '').localeCompare(b.player_name || '', 'zh-HK'));
        if (order.value === 'fetched') return rows.sort((a,b) => (b.fetched_at || '').localeCompare(a.fetched_at || ''));
        return rows.sort((a,b) => (a.placement || Infinity) - (b.placement || Infinity));
    });
    const active = row => !!entry.value && (row.entry_id != null ? entry.value.entry_id === row.entry_id : entry.value.deck_id === row.deck_id);
    const stage = computed(() => {
        if (io.limitlessTournamentsLoading.value || !tournament.value) return 'tournaments';
        if (!entry.value && !detail.value) return 'decks';
        return detail.value ? 'cards' : 'detail';
    });
    const loading = computed(() => io.limitlessTournamentsLoading.value || io.limitlessDecksLoading.value ||
        io.limitlessDetailLoading.value || io.limitlessCardsLoading.value);
    watch([loading, stage, meta, io.limitlessFieldLoading, visible], (_, prev, cleanup) => {
        slow.value = '';
        if (!visible.value || !(meta.value ? io.limitlessFieldLoading.value : loading.value)) return;
        const key = meta.value ? 'field' : stage.value;
        const timer = setTimeout(() => { slow.value = key; }, 5000);
        cleanup(() => clearTimeout(timer));
    }, {flush:'sync'});
    // Field and brief index share one request chain. Don't show yesterday's data
    // after a failed refresh, or lose fresh stats just because the index failed.
    watch(io.limitlessFieldLoading, busy => {
        if (busy) { field.value = null; hasIndex.value = false; }
    }, {flush:'sync'});
    watch(io.limitlessField, data => { field.value = data; }, {flush:'sync'});
    watch(io.limitlessBriefs, rows => { hasIndex.value = Array.isArray(rows); }, {flush:'sync'});
    const briefIndex = computed(() => new Set((hasIndex.value ? io.limitlessBriefs.value : []).map(row => row?.combo_key)));
    const combinations = computed(() => Array.isArray(field.value?.combinations) ? field.value.combinations : []);
    const pct = row => Math.min(100, Math.max(0, Number(row.share || row.n / field.value?.decks || 0) * 100));
    const label = row => row.label_zh || row.label || row.combo_key || '未分類';
    const titles = row => Array.isArray(row.official_titles) ? row.official_titles.map(t => t?.name).filter(Boolean).join('、') : '';

    const root = () => globalThis.document?.querySelector('.studio-events');
    function focusPane(name, back = false) {
        nextTick(() => {
            const pane = root()?.querySelector(`[data-event-pane="${name}"]`);
            if (!pane || !pane.getClientRects().length || io.showImportModal.value || summary.row) return;
            const button = back && pane.querySelector('[aria-current="true"]');
            (button || pane).focus({preventScroll:true});
            if (button) button.scrollIntoView({block:'nearest'});
        });
    }
    function rewind(name) {
        nextTick(() => { const el = root()?.querySelector(`[data-event-pane="${name}"] .ev-scroll`); if (el) el.scrollTop = 0; });
    }
    watch(io.limitlessTournamentsLoading, busy => {
        if (!busy) return;
        target.value = null;
        step.value = 'tournaments';
        submitted.value = query.value = io.limitlessDeckSearchQuery.value;
        rewind('tournaments');
    }, {flush:'sync'});
    watch(io.limitlessDecksLoading, busy => { if (busy) rewind('decks'); });
    watch(io.limitlessDetailLoading, busy => { if (busy) rewind('detail'); });
    function search(number = 1, term = query.value.trim()) {
        page.value = number;
        io.limitlessDeckSearchQuery.value = term;
        io.searchLimitlessTournaments(number);
        focusPane('tournaments');
    }
    function reset() {
        io.limitlessDeckRegion.value = io.limitlessDeckFormat.value = '';
        search(1, '');
    }
    function selectTournament(row, term = submitted.value, force = false) {
        step.value = 'decks';
        if (force || tournament.value?.tournament_id !== row.tournament_id || io.limitlessDeckSearchQuery.value !== term ||
            (!io.selectedLimitlessTournament.value && !io.limitlessDecksLoading.value)) {
            target.value = row;
            io.limitlessDeckSearchQuery.value = term;
            io.openLimitlessTournament(row.tournament_id, {fromList:true});
        }
        focusPane('decks');
    }
    function selectDeck(row, force = false) {
        if (!row?.deck_id) return;
        step.value = 'detail';
        if (force || !active(row) || (!detail.value && !io.limitlessDetailLoading.value)) io.openLimitlessDeck(row);
        focusPane('detail');
    }
    function retry() {
        if (stage.value === 'tournaments') search(page.value, submitted.value);
        else if (stage.value === 'decks') selectTournament(tournament.value, io.limitlessDeckSearchQuery.value, true);
        else if (stage.value === 'cards' && io.limitlessError.value) io.loadLimitlessCards();
        else selectDeck(entry.value, true);
    }
    function back() {
        step.value = step.value === 'detail' ? 'decks' : 'tournaments';
        focusPane(step.value, true);
    }
    function toggleMeta() {
        io.setLimitlessMobileTab(meta.value ? step.value : 'field');
        focusPane(meta.value ? 'field' : step.value);
    }
    const langNames = { tw: '中文', jp: '日文', en: '英文' };
    const modeNames = { normal: '一般', bling: '最高稀有度' };
    const sections = { pokemon:'寶可夢', trainer:'訓練家', energy:'能量', unknown:'其他' };
    const preview = computed(() => {
        const groups = Object.entries(sections).map(([id,name]) => ({ id, name, count:0, cards:[] }));
        const rows = io.getLimitlessCards();
        let count = 0, missing = 0, invalid = !Array.isArray(rows);
        if (!invalid) for (const card of rows) {
            const qty = Number(card?.count);
            if (!Number.isSafeInteger(qty) || qty < 1 || qty > 60) { invalid = true; continue; }
            const group = groups.find(g => g.id === card.section) || groups[3];
            group.cards.push(card);
            group.count += qty;
            count += qty;
            if (card.missing) missing += qty;
        }
        const lang = io.limitlessLang.value, mode = io.limitlessMode.value;
        const expected = detail.value?.counts?.[lang]?.[mode]?.card_count;
        if (count && expected != null && count !== Number(expected)) invalid = true;
        const available = io.isLimitlessModeAvailable(mode);
        const ready = !!count && !invalid && !io.limitlessCardsLoading.value && !io.limitlessError.value;
        const canImport = ready && available && !io.showImportModal.value && !io.limitlessImporting.value;
        const noJP = !io.hasLimitlessVersion('jp', mode);
        const action = !available ? (noJP ? '沒有日文來源，無法匯入' : '日文來源不完整') : '匯入中文牌組';
        const hint = !available ? '只供預覽。匯入需要同一版本的日文牌表。' :
            (lang === 'tw' ? '按日文來源核對中文印刷，確認後開新分頁。' : `${langNames[lang]}只供預覽。匯入會按同版日文牌表核對中文印刷。`);
        return { count, missing, invalid, ready, canImport, available, action, hint, groups:groups.filter(g => g.count) };
    });
    const bringIn = () => { if (preview.value.canImport && visible.value && !meta.value && !summary.row) io.importLimitlessDeck(); };

    // Keep controls inside the visible area when a software keyboard overlays a
    // fixed dialog (dvh alone does not shrink in this mode).
    const viewport = ref({});
    const shortView = ref(false);
    watch(visible, (open, old, cleanup) => {
        step.value = 'tournaments';
        order.value = 'placement';
        target.value = null;
        page.value = 1;
        if (!open) {
            summary.reset();
            field.value = null;
            hasIndex.value = false;
            // A one-off unfiltered ranking should not change the last search.
            io.limitlessDeckSearchQuery.value = submitted.value;
            return;
        }
        submitted.value = query.value = io.limitlessDeckSearchQuery.value;
        const view = globalThis.visualViewport;
        if (!view) return;
        const resize = () => {
            shortView.value = view.height < 460;
            viewport.value = {height:`${view.height}px`, top:`${view.offsetTop}px`};
            nextTick(() => {
                const input = document.activeElement;
                if (input?.matches('.studio-events input,.studio-events textarea')) input.scrollIntoView({block:'nearest'});
            });
        };
        resize();
        view.addEventListener('resize', resize);
        view.addEventListener('scroll', resize);
        cleanup(() => { view.removeEventListener('resize', resize); view.removeEventListener('scroll', resize); });
    }, {flush:'sync'});
    if (workspaceAPI?.getSessionId) watch(workspaceAPI.getSessionId, () => {
        query.value = submitted.value = '';
        listView.value = false;
    }, {flush:'sync'});
    watch(entry, () => { if (!meta.value && summary.row) summary.reset(); }, {flush:'sync'});
    if (workspaceAPI?.deckSession?.activeDeckTabId) watch(workspaceAPI.deckSession.activeDeckTabId, () => {
        // The confirmation dialog owns its own tab/target invalidation.
        if (visible.value && !io.showImportModal.value) visible.value = false;
    }, {flush:'sync'});
    return { studioEventBrief: summary, studioEvents: reactive({ step, meta, query, submitted, order, tournament, rankings, active, stage, deckName, slow,
        search, reset, selectTournament, selectDeck, retry, back, toggleMeta, regionName, formatName, langNames, modeNames,
        listView, preview, bringIn, field, briefIndex, combinations, label, titles, pct, viewport, shortView }) };
}

// A public reader and a separate, revision-aware editor. The legacy IO editor
// treats a missing brief as a blank draft and a saved AI proposal as a revision.
// Neither is safe to do with the current API, so keep this state page-local.
function useStudioEventSummary(io, workspaceAPI) {
    const { reactive, computed, nextTick } = Vue;
    const fields = [
        ['gameplan','打法'], ['pokemon_roles','寶可夢分工',true], ['advantages','優勢',true], ['weaknesses','弱點',true],
        ['kill_lines','斬殺線',true], ['tempo_note','節奏與展開'], ['quirks','規則及版本差異',true],
        ['note','備註'], ['combo_lines','特性及招式目錄',true]
    ].map(([key,label,list]) => ({key,label,list}));
    const text = value => {
        if (Array.isArray(value)) return value.map(text).filter(Boolean).join('\n');
        if (value && typeof value === 'object') return Object.values(value).map(text).filter(Boolean).join(' · ');
        return String(value ?? '');
    };
    const blank = () => ({ row:null, brief:null, editing:false, draft:{}, busy:'', error:'', notice:'', message:'',
        conflict:false, denied:false, loaded:false, history:[], progress:'', proposed:false });
    const state = reactive(blank());
    const original = computed(() => ({ label_zh:state.brief?.label_zh || state.row?.label_zh || state.row?.label || state.row?.combo_key,
        ...Object.fromEntries(fields.map(f => [f.key, text(state.brief?.analysis?.[f.key])])) }));
    const dirty = computed(() => state.editing && (state.proposed || Object.keys(original.value).some(k => state.draft[k] !== original.value[k])));
    const content = computed(() => fields.filter(f => original.value[f.key]));
    const proposal = computed(() => state.brief?.pending_proposal);
    const changes = computed(() => fields.filter(f => proposal.value?.[f.key] != null && text(proposal.value[f.key]) !== original.value[f.key]));
    const stale = computed(() => {
        const b = state.brief;
        return !!b && (b.proposal_status === 'conflict' || (b.proposal_base_revision != null && b.revision !== b.proposal_base_revision) ||
            (b.proposal_reset_epoch != null && b.reset_epoch !== b.proposal_reset_epoch));
    });
    // A stale user.is_admin must not bring back write controls on reopening.
    const session = () => workspaceAPI?.getSessionId?.();
    const revoked = Vue.ref(false);
    if (workspaceAPI?.getSessionId) Vue.watch(session, () => { revoked.value = false; }, {flush:'sync'});
    const canEdit = user => user?.id != null && user.is_admin === true && state.loaded && !revoked.value && !!state.row;
    const canGenerate = user => canEdit(user) && state.editing && !!state.brief && !state.busy && !dirty.value && !state.conflict;
    const canSave = user => canEdit(user) && !state.busy && dirty.value && !state.conflict && !!state.draft.label_zh?.trim() &&
        fields.some(f => state.draft[f.key]?.trim());
    let controller;
    function reset() {
        controller?.abort();
        controller = null;
        Object.assign(state, blank());
    }
    function close() {
        if (state.busy && state.busy !== '讀取中') {
            if (!confirm('伺服器可能仍會完成處理。關閉後請重新核對摘要。')) return;
        } else if (dirty.value && !confirm('放棄未儲存的摘要修改？')) return;
        reset();
    }
    function focus(selector) {
        nextTick(() => document.querySelector('.ev-summary ' + selector)?.focus());
    }
    const failure = (message, extra) => Object.assign(new Error(message), extra);
    async function request(task, url, method = 'GET', body) {
        const timeout = setTimeout(() => task.abort(), method === 'GET' ? 25000 : 120000);
        try {
            const response = await fetch(url, {method, signal:task.signal, cache:'no-store',
                ...(body && {headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)})});
            if (response.status === 401 || response.status === 403) throw failure('登入狀態或權限已改變，請重新登入。', {denied:true});
            const data = await response.json();
            if (task.signal.aborted) throw new Error();
            if (response.status === 404 && method === 'GET' && data?.error === 'brief not found') return null;
            if (response.status === 409 || data?.conflict) throw failure('摘要已變更或重設。請先複製要保留的修改，再重新讀取。', {conflict:true});
            if (!response.ok || data?.success !== true) throw failure(`未能完成要求（HTTP ${response.status}）。請稍後再試。`);
            return data;
        } catch (e) {
            if (task.signal.aborted) throw failure('等候逾時，請重新讀取以確認最新狀態。');
            if (e instanceof TypeError || e instanceof SyntaxError) throw failure('未能讀取伺服器回應，請檢查連線再試。');
            throw e;
        } finally { clearTimeout(timeout); }
    }
    function assignBrief(brief) {
        if (brief?.combo_key !== state.row.combo_key) throw failure('摘要與所選組合不符，請重新讀取。');
        state.brief = brief;
        state.draft = {...original.value};
        state.proposed = false;
    }
    const pause = task => new Promise(resolve => {
        function done() { clearTimeout(timer); task.signal.removeEventListener('abort', done); resolve(); }
        const timer = setTimeout(done, 2000);
        task.signal.addEventListener('abort', done, {once:true});
    });
    async function run(kind, user) {
        if (!io.showLimitlessDeckLibrary.value || !state.row || state.busy || !['read','save','revise','annotate'].includes(kind)) return;
        const read = kind === 'read', save = kind === 'save', revise = kind === 'revise';
        if (!read && !(save ? canSave(user) : canGenerate(user))) return;
        if (revise && !state.message.trim()) return;
        // annotate_brief_with_ai checks for a curated gold overlay first. Unlike
        // model output, that path can update the published brief immediately.
        if (kind === 'annotate') {
            if (!confirm('如有適用的人手範本，伺服器可直接更新摘要；否則會產生 AI 提案。原有提案可能被取代。繼續？')) return;
        } else if (!read && proposal.value && !state.proposed && !confirm(save ? '儲存人手修改後會清除待審提案，繼續？' : '新提案會取代待審提案，繼續？')) return;
        const key = state.row.combo_key, path = '/limitless-meta/briefs/' + encodeURIComponent(key);
        const ticket = session();
        const task = controller = new AbortController();
        const current = () => controller === task && ticket === session() && io.showLimitlessDeckLibrary.value;
        state.busy = read ? '讀取中' : save ? '儲存中' : revise ? '正在擬訂提案' : '正在整理目錄';
        state.notice = state.error = state.progress = '';
        try {
            if (read) {
                const data = await request(task, '/api' + path);
                if (!current()) return;
                if (data) assignBrief(data.brief);
                state.loaded = true;
                return;
            }
            if (save) {
                // Only patch changed fields. Preserve structured role / damage
                // objects verbatim when a reviewer edits an unrelated value.
                const analysis = {};
                for (const {key:k,list} of fields) {
                    const raw = state.draft[k];
                    if (raw === original.value[k]) continue;
                    if (state.proposed && proposal.value?.[k] != null && raw === text(proposal.value[k])) analysis[k] = proposal.value[k];
                    else if (list) {
                        const lines = raw.split('\n').filter(line => line.trim());
                        analysis[k] = k === 'quirks' ? lines.map(rule => ({rule})) : lines;
                    } else analysis[k] = raw.trim();
                }
                const data = await request(task, '/api/admin' + path, 'PUT', {
                    label_zh:state.draft.label_zh.trim(), analysis, note:state.proposed ? 'reviewed proposal' : 'manual edit',
                    base_revision: state.brief ? state.brief.revision ?? 1 : 0,
                    reset_epoch:state.brief?.reset_epoch ?? io.limitlessField.value?.reset_epoch ?? 0
                });
                if (!current()) return;
                assignBrief(data.brief);
                state.editing = false;
                state.notice = '已儲存摘要。';
                io.loadLimitlessField();
                focus('.ev-scroll');
                return;
            }
            if (revise) {
                const message = state.message.trim();
                const data = await request(task, '/api/admin' + path + '/revise', 'POST', {message});
                if (!current()) return;
                assignBrief(data.brief);
                state.history.push({message, reply:data.reply || '已提交修改建議。'});
                state.message = '';
            } else {
                let status = await request(task, '/api/admin' + path + '/annotate', 'POST', {});
                // Queue is shared with other jobs. Never attribute another key's
                // output/log to this one. Re-read this brief as the source of truth.
                for (let i=0; current() && status?.running; i++) {
                    if (i >= 360) throw failure('已停止等候，背景工作可能仍在進行，請稍後重新讀取。');
                    if (status.current !== key && !status.queued?.includes(key)) break;
                    state.progress = status.current === key ? '正在整理角色、斬殺線和打法…' : '正在排隊…';
                    await pause(task);
                    if (!current()) return;
                    status = (await request(task, '/api/admin/limitless-meta/annotate/status')).status;
                }
                if (!current()) return;
                if (!status || (status.last_key === key && !status.last_ok)) throw failure('未能完成整理，請核對目錄後重試。');
                const data = await request(task, '/api' + path);
                if (!current()) return;
                const revision = state.brief.revision;
                assignBrief(data?.brief);
                if (state.brief.revision !== revision && state.brief.analysis_source === 'gold') {
                    state.notice = '伺服器已套用人手範本，請核對新版摘要。';
                    state.editing = false;
                    io.loadLimitlessField();
                    focus('.ev-scroll');
                    return;
                }
            }
            state.notice = proposal.value ? '提案尚未套用，請先覆核。' : '暫未收到提案，請稍後重新讀取。';
            focus('.ev-proposal');
        } catch (e) {
            if (!current()) return;
            state.error = e.message;
            state.conflict = !!e.conflict;
            if (e.denied) {
                revoked.value = state.denied = true;
                state.editing = false;
                state.history = [];
                state.draft = {};
                state.message = '';
            }
            focus('[role=alert]');
        } finally {
            if (current()) { state.busy = state.progress = ''; controller = null; }
        }
    }
    function open(row) {
        if (!row?.combo_key || !io.showLimitlessDeckLibrary.value || io.showImportModal.value) return;
        if (dirty.value && !confirm('放棄未儲存的摘要修改？')) return;
        reset();
        state.row = row;
        run('read');
    }
    function edit(user) {
        if (!canEdit(user) || state.busy) return;
        state.draft = {...original.value};
        state.editing = true;
        focus('input');
    }
    function review(user) {
        if (!canGenerate(user) || stale.value || !changes.value.length) return;
        for (const {key} of changes.value) state.draft[key] = text(proposal.value[key]);
        state.proposed = true;
        state.notice = '已帶入提案，請核對後儲存。';
        focus('input');
    }
    return reactive({state, row:computed(() => state.row), fields, original, dirty, content, proposal, changes, stale, text,
        canEdit, canGenerate, canSave, reset, close, open, edit, review, run});
}
