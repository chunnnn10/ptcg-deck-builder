// 共享 IO 負責清單的請求／取消及匯入。這裏只保留畫面位置，預覽不寫入編輯器。
function useStudioLibrary({ ioManager: io, workspaceAPI }) {
    const { ref, shallowRef, computed, reactive, watch, nextTick, onScopeDispose } = Vue;
    const session = () => workspaceAPI?.getSessionId?.();
    const tab = () => workspaceAPI?.deckSession?.activeDeckTab?.value;
    const shop = io.showJpDeckLibrary;
    const open = computed(() => shop.value || io.showDeckLibrary.value);
    const busy = computed(() => shop.value ? io.jpDecksLoading.value : io.publicDecksLoading.value);
    const query = computed(() => (shop.value ? io.jpDeckSearchQuery : io.publicDeckSearchQuery).value.trim());
    const draft = ref('');
    const area = ref('');
    const result = shallowRef(null);
    const slow = ref(false);
    const problem = ref('');
    const detail = ref(null);
    const back = ref(null);
    const publicSize = 10; // 公開 API 是陣列，最多 20 / 搜尋 50 副，並無伺服器分頁。
    const publicPage = ref(1);
    const places = new Map();
    const totals = reactive(new Map());
    let scroller, requestPage = 1, slowTimer, previewTask, staged, backTimer;
    let previewTrigger, zoomTrigger;
    // Old servers only support local filtering. Require a region echo for whole-library filtering.
    const serverRegions = computed(() => io.jpServerRegions?.value ?? Vue.isRef(io.jpDeckSource));
    const text = value => typeof value === 'string' ? value.trim() : '';
    const positive = n => Number.isSafeInteger(n) && n > 0;
    const focus = node => node?.isConnected && node.focus({ preventScroll: true });

    // deck_date 是來源的日曆日期。切勿代入抓取時間、created_at 或瀏覽器時區。
    function eventDay(value) {
        const m = text(value).match(/^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?:$|[T\s])/);
        if (!m) return '';
        const day = `${m[1]}-${m[2].padStart(2, '0')}-${m[3].padStart(2, '0')}`;
        const date = new Date(`${day}T00:00:00Z`);
        return Number.isFinite(+date) && date.toISOString().startsWith(day) ? day : '';
    }
    function publicationDay(value) {
        if (!text(value)) return '';
        if (/^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}$/.test(value)) return eventDay(value);
        const d = new Date(value); // Flask 的 RFC 1123 或 ISO 發佈時間
        return Number.isFinite(+d) ? d.toLocaleDateString('sv-SE', { timeZone: 'Asia/Hong_Kong' }) : '';
    }
    function region(value) {
        switch (text(value).toLowerCase()) {
            case 'jp': case 'dj': return '日本';
            case 'en': case 'de': return '國際';
            default: return '';
        }
    }
    function image(value, fromShop = false) {
        if (!text(value)) return '';
        try {
            const url = new URL(value, location.href);
            if (url.username || url.password) return '';
            if (url.origin === location.origin && /^https?:$/.test(url.protocol) && !url.pathname.startsWith('/api/')) return url.href;
            // 只保留奶爸原有封面；分享牌表不可以令訪客向任意外站讀圖。
            if (url.protocol === 'https:' && (fromShop || ['asia.pokemon-card.com', 'www.pokemon-card.com'].includes(url.hostname))) return url.href;
        } catch { /* 沒有可用的縮圖 */ }
        return '';
    }
    const sourceLink = value => {
        try {
            const url = new URL(value);
            if (url.protocol === 'https:' && !url.username && !url.password) return url.href;
        } catch { /* 無來源連結 */ }
        return '';
    };
    function normalize(row, isShop) {
        const key = text(isShop ? row?.code : row?.id);
        if (!key || key === '.' || key === '..' || (isShop && !/^[a-zA-Z0-9_-]+$/.test(key))) return null;
        const tags = isShop && Array.isArray(row.tags) ? row.tags.map(text).filter(Boolean) : [];
        const names = [...new Set(tags.map(tag => tag.replace(/[:：]\d+$/, '').replace(/^#/, '').trim()).filter(Boolean))];
        const pictures = isShop ? [image(row.image, true)] : Array.isArray(row.preview_images)
            ? row.preview_images.slice(0, 4).map(src => image(src)) : [];
        const count = isShop ? row.card_count : row.count;
        return {
            key, title: text(isShop ? row.title : row.name) || '未命名牌組',
            day: isShop ? eventDay(row.date ?? row.deck_date) : publicationDay(row.created_at),
            region: isShop ? region(row.source) : '', link: isShop ? sourceLink(row.source_url) : '',
            pictures: [...new Set(pictures.filter(Boolean))], names: names.slice(0, 3),
            readOnly: !!row.read_only || row.is_public === false, release: row.release_id,
            count: Number.isSafeInteger(count) && count >= 0 ? count : null
        };
    }
    const page = computed(() => shop.value ? result.value?.page || 1 : publicPage.value);
    const pages = computed(() => result.value?.pages || 1);
    const rows = computed(() => {
        const all = result.value?.rows || [];
        if (shop.value) return !serverRegions.value && area.value ? all.filter(row => row.region === area.value) : all;
        return all.slice((page.value - 1) * publicSize, page.value * publicSize);
    });
    const hasRow = row => rows.value.some(item => Vue.toRaw(item) === Vue.toRaw(row));
    const hasRegions = computed(() => serverRegions.value || area.value || result.value?.rows.some(row => row.region));
    const latest = computed(() => shop.value && rows.value.reduce((day, row) => row.day > day ? row.day : day, ''));
    const summary = computed(() => {
        const data = result.value;
        if (!data) return '';
        if (shop.value) {
            const dates = io.jpDeckLatestDates?.value;
            const jp = eventDay(dates?.jp), en = eventDay(dates?.en);
            const day = area.value === '日本' ? jp : area.value === '國際' ? en : jp && en && (jp > en ? jp : en);
            if (day) return `庫內最新賽事 ${day}`;
            return latest.value ? `本頁最新賽事 ${latest.value}` : '本頁未有賽事日期';
        }
        const n = data.rows.length;
        return data.query ? (n === 50 ? '只顯示最近 50 副' : `找到 ${n} 副`) : `最近發佈 ${n} 副`;
    });

    // 保留首個可見的穩定 ID 和相對位置。重讀後即使上方插入了新牌組也不會跳回頂部。
    function remember() {
        const data = result.value;
        if (!data || !scroller || problem.value) return;
        const top = scroller.getBoundingClientRect().top;
        const anchor = [...scroller.querySelectorAll('[data-library-id]')].find(el => el.getBoundingClientRect().bottom > top);
        places.set(data.shop, { query: data.query, sort: data.sort, page: data.page, area: area.value,
            scroll: scroller.scrollTop, id: anchor?.dataset.libraryId, offset: anchor ? anchor.getBoundingClientRect().top - top : 0 });
    }
    function restore(data) {
        const pos = places.get(data.shop);
        const same = pos && pos.query === data.query && pos.sort === data.sort && pos.page === data.page && pos.area === area.value;
        nextTick(() => {
            if (!scroller || data !== result.value || !open.value || busy.value) return;
            const anchor = same && [...scroller.querySelectorAll('[data-library-id]')].find(el => el.dataset.libraryId === pos.id);
            scroller.scrollTop = anchor ? scroller.scrollTop + anchor.getBoundingClientRect().top - scroller.getBoundingClientRect().top - pos.offset
                : same ? pos.scroll : 0;
            if (document.activeElement === document.body) focus(scroller);
        });
    }
    function listError(message) {
        if (/403|forbidden|denied|沒有權限|無權/i.test(message)) return '你沒有權限讀取這個牌組庫。請核對登入帳戶。';
        if (/429|配額|次數已用完/.test(message)) return '查詢次數已達上限。請登入或稍後再試。';
        if (/401|^請先登入|unauthenticated/i.test(message)) return '請先登入，再重新載入牌組庫。';
        if (/格式|伺服器回應/.test(message)) return '未能讀取牌組清單。請重新載入。';
        return '未能載入牌組。請檢查網絡連線，稍後再試。';
    }
    function finishList(isShop) {
        const error = isShop ? io.jpError.value : io.publicError.value;
        const raw = isShop ? io.jpDecks.value : io.publicDecks.value;
        const items = raw.map(row => normalize(row, isShop));
        const count = isShop ? io.jpDeckTotalPages.value : Math.max(1, Math.ceil(items.length / publicSize));
        const current = isShop ? io.jpDeckPage.value : Math.min(publicPage.value, count);
        const invalid = items.some(row => !row) || new Set(items.map(row => row.key)).size !== items.length;
        if (error || invalid || !positive(count) || !positive(current)) {
            problem.value = error ? listError(error) : '牌組清單格式不正確。請重新載入。';
            result.value = null;
            return;
        }
        if (current > count) { // 搜尋結果可能在翻頁期間減少。
            problem.value = '這一頁已不存在。';
            requestPage = count;
            result.value = null;
            return;
        }
        if (!isShop) publicPage.value = current;
        const suggestion = isShop ? io.jpSuggestion.value : null;
        const data = { shop: isShop, rows: items, page: current, pages: count, query: query.value,
            sort: isShop ? io.jpDeckSortMode.value : '', message: text(suggestion?.message),
            terms: Array.isArray(suggestion?.terms) ? [...new Set(suggestion.terms.map(text).filter(Boolean))] : [] };
        requestPage = current;
        result.value = data;
        restore(data);
    }
    function clearBack() {
        clearTimeout(backTimer);
        back.value = null;
    }
    for (const isShop of [false, true]) {
        const visible = isShop ? shop : io.showDeckLibrary;
        const loading = isShop ? io.jpDecksLoading : io.publicDecksLoading;
        watch(visible, shown => {
            if (shown) {
                const other = isShop ? io.showDeckLibrary : shop;
                if (other.value) other.value = false;
                clearBack();
                const pos = places.get(isShop);
                // openDeckLibrary 會先清空輸入框；在共用層發出唯一一次 GET 前回填已提交條件。
                if (!isShop) {
                    io.publicDeckSearchQuery.value = pos?.query || '';
                    publicPage.value = pos?.page || 1;
                }
                draft.value = query.value;
                area.value = isShop && serverRegions.value ? region(io.jpDeckSource.value) : pos?.area || '';
                requestPage = isShop ? io.jpDeckPage.value : publicPage.value;
            } else {
                remember();
                closePreview();
                clearTimeout(slowTimer);
                result.value = null;
                totals.clear();
                staged = null;
            }
            slow.value = false;
            problem.value = '';
        }, { flush: 'sync' });
        watch(loading, loadingNow => {
            if (!visible.value) return;
            clearTimeout(slowTimer);
            slow.value = false;
            if (loadingNow) {
                remember();
                closePreview();
                totals.clear();
                problem.value = '';
                slowTimer = setTimeout(() => { slow.value = true; }, 3000);
            } else {
                // beginRequest 取消舊請求時會同步發出 false → true，不能提交中間的空陣列。
                queueMicrotask(() => { if (visible.value && !loading.value) finishList(isShop); });
            }
        }, { flush: 'sync' });
    }
    function reload(target = page.value) {
        requestPage = target;
        if (shop.value) return io.searchJpDecks(target);
        return io.searchPublicDecks();
    }
    function search(term = draft.value) {
        // A new result set starts at the top even if Vue reuses every row.
        if (scroller && term.trim() !== query.value) scroller.scrollTop = 0;
        draft.value = term.trim();
        (shop.value ? io.jpDeckSearchQuery : io.publicDeckSearchQuery).value = draft.value;
        if (!serverRegions.value) area.value = '';
        publicPage.value = 1;
        document.activeElement?.blur();
        return reload(1);
    }
    function enter(event) {
        if (event.isComposing || event.keyCode === 229) return;
        event.preventDefault();
        search();
    }
    function turn(target) {
        if (busy.value || !positive(target) || target > pages.value || target === page.value) return;
        if (shop.value) return reload(target);
        publicPage.value = target;
        result.value = { ...result.value, page: target };
        scroller.scrollTop = 0;
    }
    function filter(value) {
        area.value = value;
        if (serverRegions.value) {
            io.jpDeckSource.value = value === '日本' ? 'jp' : value === '國際' ? 'en' : '';
            return reload(1);
        }
        if (scroller) scroller.scrollTop = 0;
    }

    // 預覽是唯讀的按需請求，不會為了顯示張數而逐副讀取整頁。與 IO 相同，優先採用發佈文件，
    // 奶爸的 deck 是逐張實例，missing_cards 則是數量行。標籤與 matched_card_count 均非牌組張數。
    function decodePreview(data, row, isShop) {
        const codec = globalThis.DeckCodec;
        if (!codec || data?.success !== true) throw Error('未能讀取牌表。');
        const id = isShop ? data.code : data.id;
        if (id != null && id !== row.key) throw Error('牌組編號與清單不符，請重新載入清單。');
        if (data.read_only || data.raw_content != null || data.is_public === false) throw Error('這副牌組已不再公開或內容待核對。');
        if (!isShop && row.release && row.release !== data.release_id) throw Error('發佈版本已變更，請重新載入清單。');
        let cards, missing, warnings;
        if (isShop) {
            const raw = data.deck;
            const pending = data.missing_cards ?? data.missing ?? [];
            if (!Array.isArray(raw) || !Array.isArray(pending) || raw.some(c => !c || c.missing || !(c.printingId || c.card_id || c.printing_id))) {
                throw Error('牌表格式或印刷編號不正確。');
            }
            const weighted = raw.filter(c => ['qty','count','quantity'].some(key => key in c)).length;
            if (weighted && weighted !== raw.length) throw Error('混合了數量行和逐張記錄，無法確認張數。');
            cards = codec.expand(raw, { lines: !!weighted && (data.total_count != null || data.imported_count != null) });
            missing = pending.map(line => {
                const name = line?.name_tw || line?.jp_name || line?.name_jp || line?.card_name || line?.name || line?.variant_id || line?.card_id;
                const qty = line?.qty ?? line?.count ?? line?.quantity;
                if (!name || !(positive(qty) || (typeof qty === 'string' && /^\d+$/.test(qty) && positive(+qty)))) throw Error('未解行缺少卡名或張數不正確。');
                return { name: String(name), qty: Number(qty) };
            });
            warnings = positive(data.fallback_count) ? `${data.fallback_count} 行使用後備對照，請核對印刷。` : '';
        } else {
            const decoded = codec.decode(data.document ?? data.deck);
            cards = decoded.cards;
            missing = decoded.meta.unresolved;
            warnings = decoded.warnings.length ? '舊檔含過時數量，已按逐張記錄計算。' : '';
        }
        const unresolved = missing.reduce((sum, line) => sum + line.qty, 0);
        const total = cards.length + unresolved;
        if (!total) throw Error('未有可用的牌表，請稍後再試。');
        const expected = isShop ? data.total_count : data.card_count;
        if (total > 10000 || (expected != null && total !== expected) || (row.count != null && row.count !== total)
            || (isShop && data.imported_count != null && data.imported_count !== cards.length)) {
            throw Error('牌表張數與來源不符，請重新載入清單。');
        }
        // 公開 document 只存 ID 和數量；同一回應的 deck 只可按完全相同的印刷 ID 補上顯示資料。
        const faces = new Map();
        if (!isShop && data.document && Array.isArray(data.deck)) {
            for (const c of data.deck) faces.set(codec.printingId(c), c);
        }
        const byId = new Map();
        for (const card of cards) {
            const pid = codec.printingId(card);
            if (!byId.has(pid)) {
                const face = faces.get(pid) || card;
                const name = text(face.name) || text(face.card_name) || text(card.name) || pid;
                byId.set(pid, { pid, name, img: image(face.image_url), qty: 0 });
            }
            byId.get(pid).qty++;
        }
        return { total, resolved: cards.length, unresolved, missing, lines: [...byId.values()], warnings };
    }
    function stopPreview() {
        if (!previewTask) return;
        clearTimeout(previewTask.slow);
        clearTimeout(previewTask.timeout);
        previewTask.controller.abort();
        previewTask = null;
    }
    function closePreview() {
        stopPreview();
        io.showJpPreviewModal.value = false;
        io.currentJpPreviewImage.value = '';
        detail.value = null;
        const trigger = previewTrigger;
        previewTrigger = null;
        if (trigger) nextTick(() => { if (open.value && !busy.value && !detail.value) focus(trigger); });
    }
    watch(io.showJpPreviewModal, visible => {
        if (visible) zoomTrigger = document.activeElement;
        else {
            const trigger = zoomTrigger;
            zoomTrigger = null;
            nextTick(() => focus(trigger));
        }
    }, { flush: 'sync' });
    async function preview(row) {
        if (busy.value || !hasRow(row) || io.showImportModal.value) return;
        stopPreview();
        if (!detail.value) previewTrigger = document.activeElement;
        const isShop = shop.value;
        const identity = session();
        detail.value = { row, loading: !row.readOnly, slow: false, error: '', deck: null };
        if (row.readOnly) return;
        const task = previewTask = { controller: new AbortController() };
        const current = () => previewTask === task && session() === identity && open.value && shop.value === isShop;
        task.slow = setTimeout(() => { if (current()) detail.value.slow = true; }, 3000);
        task.timeout = setTimeout(() => {
            if (!current()) return;
            stopPreview();
            detail.value.loading = false;
            detail.value.error = '讀取逾時。請檢查網絡連線後重試。';
        }, 20000);
        try {
            const path = isShop ? '/api/decks/japanese/' : '/api/deck/';
            const response = await fetch(path + encodeURIComponent(row.key), { signal: task.controller.signal, cache: 'no-store' });
            if (!current()) return;
            if (!response.ok) {
                const message = { 401: '請先登入再試。', 403: '你沒有權限讀取這副牌組。', 404: '找不到牌組、分享已撤回或你沒有讀取權限。',
                    429: '查詢次數已達上限。請登入或稍後再試。' }[response.status];
                detail.value.error = message || `未能讀取牌表（HTTP ${response.status}）。`;
                return;
            }
            const data = await response.json();
            if (!current()) return;
            const deck = decodePreview(data, row, isShop);
            detail.value.deck = deck;
            totals.set(row.key, deck.total);
        } catch (err) {
            if (current()) detail.value.error = err instanceof TypeError || err instanceof SyntaxError
                ? '未能讀取牌表。請檢查網絡連線後重試。' : err.message;
        } finally {
            if (current()) {
                detail.value.loading = false;
                stopPreview();
            }
        }
    }
    // 共用確認層每次重新讀取來源。不要把預覽內容、網址、權限或舊分頁當作匯入資料。
    function stage(row) {
        if (row.readOnly || busy.value || io.showImportModal.value || !hasRow(row)) return;
        if (detail.value && (!detail.value.deck || detail.value.row.key !== row.key)) return;
        remember();
        staged = { shop: shop.value, key: row.key, tab: tab()?.id, session: session(), trigger: document.activeElement };
        if (shop.value) return io.loadJpDeck(row.key);
        return io.loadListedPublicDeck({ id: row.key });
    }
    watch(io.showImportModal, visible => {
        if (visible || !staged) return;
        const prev = staged;
        staged = null;
        if (session() !== prev.session) return;
        const target = tab();
        const ref = target?.meta?.sourceRef;
        if (target && target.id !== prev.tab && (prev.shop ? ref?.source === 'japanese' && ref.code === prev.key
            : ref?.source === 'public' && ref.deck_id === prev.key)) {
            back.value = { shop: prev.shop, tab: target.id };
            backTimer = setTimeout(clearBack, 15000);
        } else nextTick(() => focus(prev.trigger));
    }, { flush: 'sync' });
    watch(() => tab()?.id, id => {
        if (back.value && id !== back.value.tab) clearBack();
        if (detail.value) closePreview();
    }, { flush: 'sync' });
    function reset() {
        clearTimeout(slowTimer);
        clearBack();
        closePreview();
        staged = null;
        result.value = null;
        draft.value = area.value = problem.value = '';
        publicPage.value = requestPage = 1;
        totals.clear();
        places.clear();
    }
    if (workspaceAPI?.getSessionId) watch(session, reset, { flush: 'sync' });
    onScopeDispose(reset);
    return { studioLibrary: reactive({
        shop, draft, area, serverRegions, hasRegions, latest, summary, result, rows, busy, slow, problem, page, pages, detail, back,
        count: row => row.readOnly ? null : totals.get(row.key) ?? row.count,
        bindList: el => { scroller = el; }, search, enter, turn, filter, stage,
        retry: () => reload(requestPage), preview, closePreview, image,
        dismiss: () => { (shop.value ? shop : io.showDeckLibrary).value = false; },
        resume: () => back.value?.shop ? io.openJpDeckLibrary() : io.openDeckLibrary(), clearBack
    }) };
}
