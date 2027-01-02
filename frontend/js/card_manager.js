// /Pokemon/public/js/card_manager.js

// 需要傳入 deck 相關的操作方法
function useCardManager(deckHandlers) {
    const { ref, reactive, computed, onMounted, onUnmounted } = Vue;
    const { addToDeck, removeCardInstance, currentLang, deckSession: dm } = deckHandlers;
    const codec = globalThis.DeckCodec;
    const pid = card => codec.printingId(card);
    const rawId = card => pid(card).replace(/^(tw|jp|prov):/, '');
    const locale = card => card?.language || card?.region || (pid(card).startsWith('jp') ? 'jp' : 'tw');
    // 搜尋和 batch 必須有明確編號。DeckCodec 匯入舊檔時可從檔名推斷，但不可用它核實卡面。
    const catalogId = row => {
        if (!row || [row.printingId, row.printing_id, row.card_id, row.id].every(value => value == null || !String(value).trim())) return '';
        const id = pid(row);
        return [row.printingId, row.printing_id, row.card_id].every(value => value == null ||
            ((typeof value === 'string' || Number.isSafeInteger(value)) && [id, rawId(row)].includes(String(value)))) ? id : '';
    };
    // DeckV2 只保留 printingId。日版舊庫偶有不帶 jp 的卡號，不可於重開時變成繁中卡。
    const catalogCard = (row, language) => {
        const id = catalogId(row);
        if (!id || !rawId(row) || !['tw', 'jp'].includes(language) || (row.language && row.language !== language) ||
            (language === 'jp' ? /^(tw|prov):/ : /^jp:/).test(id)) {
            throw new Error('卡牌編號或語言不符。');
        }
        return { ...row, language, printingId: language === 'jp' && !id.startsWith('jp') ? `jp:${id}` : id };
    };
    const searchPath = lang => lang === 'jp' ? '/api/jp/search' : '/api/search';
    const request = async (url, options, catalog = false) => {
        const res = await fetch(url, options);
        if (catalog && res.status === 401) throw new Error('請先登入，再試一次。');
        if (catalog && res.status === 403) throw new Error('此帳戶沒有查閱權限。');
        if (catalog && res.status === 429) throw new Error(res.headers?.get('X-Need-Login') === '1'
            ? '今日的訪客查詢次數已用完，請登入後再試。' : '查詢次數過多，請稍後再試。');
        let data;
        try { data = await res.json(); }
        catch { throw new Error(`伺服器回應格式錯誤（HTTP ${res.status}）`); }
        if (!res.ok || data?.success === false || data?.error) throw new Error(data?.error || `連線失敗（HTTP ${res.status}）`);
        return data;
    };
    // 只限卡庫讀取，不替新增卡片、讀圖等寫入請求設自動重試。
    const readCatalog = async (url, controller, options = {}) => {
        const timer = setTimeout(() => controller.abort(), 20000);
        try {
            const data = await request(url, { ...options, cache: 'no-store', signal: controller.signal }, true);
            if (controller.signal.aborted) throw new Error();
            return data;
        } catch (error) {
            if (controller.signal.aborted) throw new Error('等候逾時，請重試。');
            if (error instanceof TypeError) throw new Error('連線中斷，請檢查網絡。');
            throw error;
        } finally { clearTimeout(timer); }
    };

    // === 狀態 ===
    const searchQuery = ref('');
    const searchFilters = reactive({
        type: '',        // Pokémon, Trainer...
        element: '',     // Fire, Water...
        stage: '',       // Basic, Stage 1...
        regulation: ''   // standard, expanded, all
    });
    const showFilters = ref(false);
    // These facets describe only the current result set, never SQL parameters.
    const facets = reactive({ set: '', mark: '' });
    const searchOrder = ref('default');
    const searchError = ref('');
    const searched = ref(false);
    const searchLimit = ref(48);
    const filterNames = {
        'Pokémon': '寶可夢', Trainer: '訓練家', Item: '物品', 'Pokémon Tool': '寶可夢道具', Supporter: '支援者', Stadium: '競技場', Energy: '能量',
        Grass: '草', Fire: '火', Water: '水', Lightning: '雷', Psychic: '超', Fighting: '鬥', Darkness: '惡', Metal: '鋼', Dragon: '龍', Colorless: '無色', Fairy: '妖',
        Basic: '基礎', 'Stage 1': '一階', 'Stage 2': '二階', standard: '標準賽', expanded: '非標準'
    };
    const filterChips = computed(() => Object.entries({ ...searchFilters, ...facets }).filter(([,v]) => v)
        .map(([key,v]) => ({ key, label: key === 'mark' ? `標記 ${v}` : (filterNames[v] || v) })));
    const hasActiveFilters = computed(() => filterChips.value.length > 0);
    const searchResults = ref([]);
    const facetValues = key => [...new Set(searchResults.value.map(card => card[key]).filter(Boolean))].sort();
    const resultSets = computed(() => facetValues('set_code'));
    const resultMarks = computed(() => facetValues('regulation_mark'));
    const resultOrder = computed(() => new Intl.Collator(currentLang?.value === 'jp' ? 'ja' : 'zh-Hant', { numeric: true }));
    const filteredCards = computed(() => {
        const cards = searchResults.value.filter(card => (!facets.set || card.set_code === facets.set) &&
            (!facets.mark || card.regulation_mark === facets.mark));
        switch (searchOrder.value) {
            case 'hp': return cards.sort((a,b) => (Number(b.hp) || 0) - (Number(a.hp) || 0));
            case 'name': return cards.sort((a,b) => resultOrder.value.compare(a.name, b.name));
            case 'set': return cards.sort((a,b) => resultOrder.value.compare(`${a.set_code} ${a.set_number}`, `${b.set_code} ${b.set_number}`));
            default: return cards;
        }
    });
    const resultPane = ref(null);
    const loading = ref(false);
    const showModal = ref(false);
    const selectedCard = ref({});
    const contextMenu = ref({ visible: false, x: 0, y: 0, card: null });
    
    // 解析度檢查
    const isLowResolution = ref(false);
    const resolutionInfo = ref("");

    // 新增卡牌
    const showAddCardModal = ref(false);
    const addCardMode = ref('new');
    const isSubmittingCard = ref(false);
    const isExtractingCard = ref(false);
    const extractMessage = ref('');
    
    const emptyCard = () => ({
        name: '', id: '', type: 'Pokémon', subType: 'Basic', hp: '', element: 'Lightning',
        skills: [], imageFile: null, sourceCardId: '', sourceName: '',
        set_code: '', set_number: '', set_name: '', rarity: '', description: '',
        japanese_name: '', english_name: ''
    });
    const newCardData = reactive(emptyCard());

    const sourceSearchQuery = ref('');
    const sourceSearchResults = ref([]);
    const previewImage = ref(null);

    // 能量圖標映射
    const energyMap = {
        'Grass': 'https://asia.pokemon-card.com/various_images/energy/Grass.png',
        'Fire': 'https://asia.pokemon-card.com/various_images/energy/Fire.png',
        'Water': 'https://asia.pokemon-card.com/various_images/energy/Water.png',
        'Lightning': 'https://asia.pokemon-card.com/various_images/energy/Lightning.png',
        'Psychic': 'https://asia.pokemon-card.com/various_images/energy/Psychic.png',
        'Fighting': 'https://asia.pokemon-card.com/various_images/energy/Fighting.png',
        'Darkness': 'https://asia.pokemon-card.com/various_images/energy/Darkness.png',
        'Metal': 'https://asia.pokemon-card.com/various_images/energy/Metal.png',
        'Fairy': 'https://asia.pokemon-card.com/various_images/energy/Fairy.png',
        'Dragon': 'https://asia.pokemon-card.com/various_images/energy/Dragon.png',
        'Colorless': 'https://asia.pokemon-card.com/various_images/energy/Colorless.png'
    };
    const getEnergyIcon = (type) => energyMap[type] || energyMap['Colorless'];

    // === 技能編輯功能 ===
    
    // 新增一個空白技能
    const addSkill = () => {
        newCardData.skills.push({
            name: '',
            damage: '',
            cost: [], // 能量陣列
            effect: '',
            isAbility: false // 是否為特性
        });
    };

    // 移除技能
    const removeSkill = (index) => {
        newCardData.skills.splice(index, 1);
    };

    // 增加技能能量消耗
    const addSkillCost = (skillIndex, energyType) => {
        if (!newCardData.skills[skillIndex].cost) newCardData.skills[skillIndex].cost = [];
        newCardData.skills[skillIndex].cost.push(energyType);
    };

    // 移除技能最後一個能量消耗
    const removeLastSkillCost = (skillIndex) => {
        if (newCardData.skills[skillIndex].cost && newCardData.skills[skillIndex].cost.length > 0) {
            newCardData.skills[skillIndex].cost.pop();
        }
    };

    // 添加特殊規則 (Rule Box)
    const addRuleBox = (type) => {
        let ruleName = "";
        let ruleText = "";
        
        switch(type) {
            case 'ex':
                ruleName = "寶可夢ex規則";
                ruleText = "寶可夢ex【氣絕】時，對手獲得2張獎賞卡。";
                break;
            case 'V':
                ruleName = "寶可夢V規則";
                ruleText = "寶可夢V【氣絕】時，對手獲得2張獎賞卡。";
                break;
            case 'VMAX':
                ruleName = "寶可夢VMAX規則";
                ruleText = "寶可夢VMAX【氣絕】時，對手獲得3張獎賞卡。";
                break;
            case 'VSTAR':
                ruleName = "VSTAR規則";
                ruleText = "寶可夢VSTAR【氣絕】時，對手獲得2張獎賞卡。";
                break;
            case 'ACE SPEC':
                ruleName = "ACE SPEC規則";
                ruleText = "ACE SPEC卡在牌組中只能有1張。";
                break;
        }

        // 檢查是否已存在類似規則，避免重複
        const exists = newCardData.skills.find(s => s.name === ruleName);
        if (!exists) {
            newCardData.skills.push({
                name: ruleName,
                damage: '',
                cost: [],
                effect: ruleText,
                isAbility: false,
                isRule: true // 標記為規則
            });
        }
    };

    // 舊 API 在 SQL 過濾後才加入跨語 TCGDex 結果，須對這些候選重套相同條件。
    const filterFallbacks = async (rows, params, controller) => {
        const type = params.get('type'), stage = params.get('stage'), element = params.get('element');
        const trainer = ['Item', 'Pokémon Tool', 'Supporter', 'Stadium'].includes(type);
        const regulation = params.get('regulation');
        let marks;
        if (regulation && rows.some(card => card.source === 'tcgdex')) {
            const settings = await readCatalog('/api/regulation-settings', controller);
            if (!Array.isArray(settings?.standard_marks) || !settings.standard_marks.length) throw new Error('暫時無法核對賽制。');
            marks = new Set(settings.standard_marks);
        }
        return rows.filter(card => {
            if (card.source !== 'tcgdex') return true;
            if (trainer ? card.card_type !== 'Trainer' || card.sub_type !== type : type && card.card_type !== type) return false;
            if (stage && !String(card.sub_type || '').includes(stage)) return false;
            if (element && card.element_type !== element) return false;
            return !regulation || (marks.has(card.regulation_mark) === (regulation === 'standard'));
        });
    };
    // 在輸入或轉頁當刻作廢，而非等到下一次 fetch。即使網絡層忽略 abort，
    // A → B → A 的首個回應亦不能更新結果、錯誤或載入狀態。
    const searchInput = ref(null);
    const inputEpoch = ref(0);
    const composing = ref(false);
    const slowSearch = ref(false);
    const canGoBack = ref(false);
    const keyword = () => searchQuery.value.trim().normalize('NFKC');
    const searchKey = () => JSON.stringify([currentLang?.value, keyword(), searchFilters]);
    let searchSeq = 0, searchController, searchTimer, slowTimer, settledKey, pendingKey;
    let tabSearches = new WeakMap(), previousSearch, restoring = false, resultTop = 0;
    const stopSearch = () => {
        ++searchSeq;
        clearTimeout(searchTimer);
        clearTimeout(slowTimer);
        searchController?.abort();
        searchController = null;
        pendingKey = null;
        loading.value = slowSearch.value = false;
        closeContextMenu();
    };
    const rememberScroll = () => {
        if (resultPane.value?.clientHeight) resultTop = resultPane.value.scrollTop;
    };
    const restoreScroll = () => {
        if (resultPane.value?.clientHeight) resultPane.value.scrollTop = resultTop;
    };
    const startAtTop = () => {
        if (restoring) return;
        resultTop = 0;
        searchLimit.value = 48;
        restoreScroll();
    };
    Vue.watch([searchOrder, facets], startAtTop, { flush: 'sync' });
    const searchCards = async () => {
        if (composing.value) return;
        stopSearch();
        const seq = searchSeq, key = searchKey(), lang = currentLang?.value || 'tw';
        const current = () => seq === searchSeq && key === searchKey();
        const params = new URLSearchParams();
        if (keyword()) params.set('q', keyword());
        for (const [name, value] of Object.entries(searchFilters)) if (value) params.set(name, value);
        if (key !== settledKey) {
            facets.mark = facets.set = '';
            startAtTop();
        }
        searchResults.value = [];
        searchError.value = '';
        settledKey = null;
        searched.value = !!params.toString();
        if (!searched.value) return;
        const controller = searchController = new AbortController();
        pendingKey = key;
        loading.value = true;
        slowTimer = setTimeout(() => { if (current()) slowSearch.value = true; }, 1800);
        try {
            const data = await readCatalog(`${searchPath(lang)}?${params}`, controller);
            if (!current()) return;
            if (!Array.isArray(data)) throw new Error('卡庫回應格式錯誤。');
            const results = await filterFallbacks(data.map(row => catalogCard(row, lang)), params, controller);
            if (!current()) return;
            searchResults.value = [...new Map(results.map(row => [pid(row), row])).values()];
            settledKey = key;
        } catch (error) {
            if (current()) searchError.value = `搜尋失敗：${error.message}`;
        } finally {
            if (seq === searchSeq) {
                clearTimeout(slowTimer);
                searchController = null;
                pendingKey = null;
                slowSearch.value = loading.value = false;
            }
        }
    };
    const scheduleSearch = () => {
        // 有些輸入法在 compositionend 後仍發最後一次 input。
        if (pendingKey === searchKey()) return;
        stopSearch();
        if (composing.value || settledKey === searchKey()) return;
        if (!keyword()) return searchCards();
        loading.value = true;
        searchError.value = '';
        searchTimer = setTimeout(searchCards, 280);
    };
    const startComposition = () => {
        stopSearch();
        composing.value = true;
    };
    const inputSearch = event => {
        if (event.target !== searchInput.value) return;
        searchQuery.value = event.target.value;
        // 部分手機鍵盤在確認選字／離開輸入框時只觸發 change。
        if (event.type === 'compositionend' || event.type === 'change') composing.value = false;
        if (event.isComposing && !composing.value) startComposition();
        if (!composing.value) scheduleSearch();
    };
    const submitSearch = () => {
        if (composing.value) return;
        if (!keyword() && !hasActiveFilters.value) return searchInput.value?.focus();
        searchInput.value?.blur();
        if (pendingKey !== searchKey() && settledKey !== searchKey()) return searchCards();
    };
    const clearFilters = () => {
        for (const key of Object.keys(searchFilters)) searchFilters[key] = '';
        facets.mark = facets.set = '';
        searchOrder.value = 'default';
    };
    const clearFilter = key => {
        if (key === 'query') {
            composing.value = false;
            searchQuery.value = '';
            searchInput.value?.focus({ preventScroll: true });
        } else if (key in facets) facets[key] = '';
        else if (key) searchFilters[key] = '';
        else clearFilters();
        if (key !== 'query') Vue.nextTick(() => {
            if (document.activeElement === document.body) document.getElementById('card-filter-toggle')?.focus();
        });
        if (settledKey !== searchKey()) return searchCards();
        stopSearch();
    };
    if (currentLang) Vue.watch(currentLang, () => {
        if (!restoring) searchCards();
    }, { flush: 'sync' });

    // 每頁只保留已完成的搜尋及一層「搜同名卡」返回點，絕不持久化或重用未完成的回應。
    const captureSearch = () => {
        rememberScroll();
        return { lang: currentLang?.value, query: searchQuery.value, filters: { ...searchFilters },
            facets: { ...facets }, expanded: showFilters.value, order: searchOrder.value,
            rows: !loading.value && !composing.value ? searchResults.value : [], limit: searchLimit.value,
            error: loading.value || composing.value ? '搜尋已中斷，請重試。' : searchError.value,
            top: resultTop, searched: searched.value };
    };
    const restoreSearch = state => {
        stopSearch();
        restoring = true;
        composing.value = false;
        ++inputEpoch.value;
        clearFilters();
        searchQuery.value = state?.query || '';
        if (state) {
            if (currentLang) currentLang.value = state.lang;
            Object.assign(searchFilters, state.filters);
            Object.assign(facets, state.facets);
            searchOrder.value = state.order;
        }
        showFilters.value = !!state?.expanded;
        searchResults.value = state?.rows || [];
        searchLimit.value = state?.limit || 48;
        searchError.value = state?.error || '';
        searched.value = !!state?.searched;
        settledKey = searchError.value ? null : searchKey();
        resultTop = state?.top || 0;
        restoring = false;
        Vue.nextTick(restoreScroll);
    };
    const returnToResults = () => {
        if (!previousSearch) return;
        restoreSearch(previousSearch);
        previousSearch = null;
        canGoBack.value = false;
        Vue.nextTick(() => resultPane.value?.focus({ preventScroll: true }));
    };

    // 詳情只讀；瀏覽另一印刷不會改變來源實例或目標分頁。
    const modalContext = ref('search');
    const cardVariants = ref({ tw: null, jp: null });
    const variantChoices = ref([]);
    const detailBusy = ref(false);
    const detailError = ref('');
    const originalCard = ref(null);
    const previewingVariant = computed(() => !!originalCard.value && pid(originalCard.value) !== pid(selectedCard.value));
    const previewId = computed(() => pid(selectedCard.value));
    const originalId = computed(() => pid(originalCard.value));
    const previewReadOnly = computed(() => {
        const tab = dm?.activeDeckTab.value;
        return !!dm && (!tab || tab.locked || tab.readOnly);
    });
    const variantsBusy = ref(false);
    const pendingPrint = ref('');
    const failedPrint = ref('');
    const variantError = ref('');
    const imageFailed = ref(false);
    const printPreviews = new Map();
    let detailSeq = 0, detailController, variantsController, modalTarget;
    const targetChanged = computed(() => showModal.value && !!dm && !dm.matchesTarget(modalTarget));
    const previewBlocked = computed(() => detailBusy.value || previewReadOnly.value || targetChanged.value ||
        !!detailError.value || !previewId.value || !!selectedCard.value.missing);
    const detailCurrent = seq => seq === detailSeq && showModal.value;
    const hydrateCardDetail = async (card, controller) => {
        const printingId = pid(card), cid = rawId(card), language = locale(card);
        const url = language === 'jp' ? '/api/jp/cards/batch' : '/api/cards/batch';
        const data = await readCatalog(url, controller, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ids: [cid] })
        });
        // batch 也接受 image_file。即使有同名或同檔名結果，亦不可代替指定的印刷。
        const exact = Array.isArray(data) && data.find(row => [cid, printingId].includes(catalogId(row)) &&
            (!row.language || row.language === language));
        if (!exact || exact.missing || exact.catalogMissing || !exact.name) throw new Error(`找不到指定印刷 ${printingId}。`);
        return { ...card, ...exact, printingId, language, catalogMissing: false, uniqueId: card.uniqueId };
    };
    const loadVariants = async () => {
        if (!showModal.value || !originalCard.value) return;
        const card = originalCard.value, cid = rawId(card), lang = locale(card);
        variantsController?.abort();
        const controller = variantsController = new AbortController();
        const current = () => variantsController === controller && showModal.value;
        variantsBusy.value = true;
        variantError.value = '';
        try {
            const data = await readCatalog(`/api/card/variants/${encodeURIComponent(cid)}?language=${lang}`, controller);
            if (!current()) return;
            const variants = data?.variants ?? data?.printings;
            if (!data || (!Array.isArray(variants) && !('tw' in data || 'jp' in data)) ||
                (data[lang] && rawId(data[lang]) !== cid)) throw new Error('印刷資料不符。');
            cardVariants.value = { tw: data.tw || null, jp: data.jp || null };
            const choices = new Map([[pid(card), card]]);
            const addChoice = (item, language, verified) => {
                if (!pid(item) || (language === lang && rawId(item) === cid)) return;
                const candidate = catalogCard(item, language);
                if (choices.has(pid(candidate))) return;
                // 僅 variants[] 相對原卡的核對結果有效；同名／同系列編號都不是規則證據。
                if (!verified) candidate.same_rules = false;
                choices.set(pid(candidate), candidate);
            };
            if (Array.isArray(variants)) {
                for (const row of variants) addChoice(row, locale(row), true);
            }
            for (const language of ['tw', 'jp']) {
                if (data[language]) addChoice(data[language], language, false);
            }
            variantChoices.value = [...choices.values()];
            // 只有舊版成功回傳 {tw,jp} 才查同名候選。拒絕、配額或逾時不可觸發另一次搜尋。
            if (!Array.isArray(variants) && card.name) {
                const rows = await readCatalog(`${searchPath(lang)}?q=${encodeURIComponent(card.name)}`, controller);
                if (!current()) return;
                if (!Array.isArray(rows)) throw new Error('同名卡資料有誤。');
                for (const row of rows) if (row && codec.copyKey(row) === codec.copyKey(card)) addChoice(row, lang, false);
                variantChoices.value = [...choices.values()];
            }
        } catch (error) {
            if (current()) variantError.value = `未能載入其他印刷：${error.message}`;
        } finally {
            if (current()) variantsBusy.value = false;
        }
    };
    const closeModal = () => {
        ++detailSeq;
        detailController?.abort();
        variantsController?.abort();
        variantsController = detailController = modalTarget = null;
        showModal.value = detailBusy.value = variantsBusy.value = false;
        printPreviews.clear();
        originalCard.value = null;
        selectedCard.value = {};
        variantChoices.value = [];
        cardVariants.value = { tw: null, jp: null };
        detailError.value = variantError.value = pendingPrint.value = failedPrint.value = '';
    };
    const switchCardVariant = async cardId => {
        if (!showModal.value || !cardId) return false;
        const id = String(cardId), first = id === originalId.value && !printPreviews.has(id);
        const candidate = first ? originalCard.value : variantChoices.value.find(card => pid(card) === id);
        if (!candidate || candidate.missing) return false;
        const seq = ++detailSeq;
        detailController?.abort();
        detailController = new AbortController();
        detailBusy.value = true;
        pendingPrint.value = id;
        detailError.value = failedPrint.value = '';
        try {
            const preview = printPreviews.get(id) || await hydrateCardDetail(candidate, detailController);
            if (!detailCurrent(seq)) return false;
            printPreviews.set(id, preview);
            if (first) originalCard.value = preview;
            selectedCard.value = preview;
        } catch (error) {
            if (detailCurrent(seq)) {
                failedPrint.value = id;
                detailError.value = `${first ? '未能核對卡牌' : '未能切換印刷'}：${error.message} 已保留原卡面。`;
            }
            return false;
        } finally {
            if (detailCurrent(seq)) {
                detailBusy.value = false;
                pendingPrint.value = '';
            }
        }
        if (first) await loadVariants();
        return detailCurrent(seq);
    };
    const openModal = async (card, context = 'search') => {
        if (!card) return;
        closeModal();
        closeContextMenu();
        modalTarget = dm?.captureTarget();
        originalCard.value = selectedCard.value = { ...card };
        modalContext.value = context;
        showModal.value = true;
        if (!pid(card) || card.missing) {
            detailError.value = '未能對應印刷，只供預覽。';
            return;
        }
        return switchCardVariant(pid(card));
    };
    const sameRules = computed(() => dm?.samePrintingRules(originalCard.value, selectedCard.value) || false);
    const applyCardPreview = action => {
        if (!showModal.value || detailBusy.value || previewReadOnly.value) return false;
        const original = originalCard.value, card = selectedCard.value;
        if (dm && !dm.matchesTarget(modalTarget)) {
            detailError.value = '牌組版本已變更，請關閉再重新選取卡片。';
            return false;
        }
        if (action !== 'remove' && previewBlocked.value) return false;
        let changed = false;
        if (action === 'add') {
            const copy = { ...card };
            delete copy.same_rules;
            delete copy.sameRules;
            changed = addToDeck(copy);
        }
        if (modalContext.value === 'deck' && original?.uniqueId) {
            if (action === 'remove' && !previewingVariant.value && !failedPrint.value) changed = removeCardInstance(original.uniqueId);
            if (action === 'replace' && previewingVariant.value && dm) {
                changed = dm.replacePrinting(modalTarget.id, original.uniqueId, pid(card), { ...card, same_rules: sameRules.value });
            }
        }
        if (changed) closeModal();
        return !!changed;
    };
    const searchSameName = (name, source = selectedCard.value) => {
        if (!name) return;
        const lang = pid(source) ? locale(source) : currentLang?.value;
        if (searched.value && !loading.value) {
            previousSearch = captureSearch();
            canGoBack.value = true;
        }
        closeModal();
        composing.value = false;
        clearFilters();
        showFilters.value = false;
        searchQuery.value = name;
        deckHandlers.openSearch?.();
        if (currentLang && currentLang.value !== lang) currentLang.value = lang;
        else return searchCards();
    };

    const previewImageUrl = computed(() => {
        const src = selectedCard.value.image_url;
        return typeof src === 'string' && /^(?:https?:\/\/|\/(?!\/))/.test(src) ? src : '';
    });
    Vue.watch([previewId, previewImageUrl], () => {
        imageFailed.value = isLowResolution.value = false;
    });
    const cardArtFailed = event => event.target.classList.add('art-failed');
    const imageReady = event => { event.target.classList.add('art-loaded'); };
    const handleImageError = (e) => {
        const img = e.target;
        if (!img.src.includes('asia.pokemon-card.com') && !img.dataset.officialFallback) {
            const fileName = img.src.split('/').pop();
            if (fileName) {
                img.dataset.officialFallback = '1';
                img.src = `https://asia.pokemon-card.com/tw/card-img/${fileName}`;
                return;
            }
        }
        // No third-party placeholder request (or recursive error event).
        img.classList.add('art-failed');
    };

    const checkResolution = (e) => {
        if (!e.target.isConnected) return;
        if (e.target.naturalWidth < 300) {
            isLowResolution.value = true;
            resolutionInfo.value = `${e.target.naturalWidth}`;
        } else {
            isLowResolution.value = false;
        }
    };

    const closeContextMenu = () => {
        contextMenu.value.visible = false;
        contextMenu.value.card = null;
    };
    const openContextMenu = (event, card) => {
        event.preventDefault();
        event.stopPropagation();
        dm?.closeDeckContextMenu();
        contextMenu.value = { visible: true, card, target: dm?.captureTarget(),
            x: Math.max(0, Math.min(event.clientX, window.innerWidth - 240)),
            y: Math.max(0, Math.min(event.clientY, window.innerHeight - 232)) };
    };
    const contextAction = action => {
        const { card, visible, target } = contextMenu.value;
        closeContextMenu();
        if (!visible || !card || (dm && !dm.matchesTarget(target))) return false;
        switch (action) {
            case 'delete': return removeCardInstance(card.uniqueId);
            case 'copy': return !previewReadOnly.value && addToDeck(card);
            case 'search': return searchSameName(card.name, card);
            case 'detail': return openModal(card);
        }
    };

    // 新增、異圖及讀圖共用同一份可修正草稿。讀圖永不核准；儲存只提交畫面上的值。
    let formSeq = 0;
    let sourceSeq = 0;
    let extractController = null, submitController = null;
    const formBusy = computed(() => isSubmittingCard.value || isExtractingCard.value);
    const resetCardForm = () => {
        ++formSeq;
        ++sourceSeq;
        submitController?.abort();
        submitController = null;
        extractController?.abort();
        extractController = null;
        isSubmittingCard.value = isExtractingCard.value = false;
        extractMessage.value = '';
        previewImage.value = null;
        sourceSearchQuery.value = '';
        sourceSearchResults.value = [];
        Object.assign(newCardData, emptyCard());
        addSkill();
    };
    const closeAddCardModal = () => {
        if (isSubmittingCard.value) return;
        showAddCardModal.value = false;
    };
    Vue.watch(showAddCardModal, visible => { if (!visible) resetCardForm(); }, { flush: 'sync' });
    const openAddCardModal = () => {
        if (showAddCardModal.value) return;
        resetCardForm();
        addCardMode.value = 'new';
        showAddCardModal.value = true;
    };
    const handleFileUpload = event => {
        const file = event.target.files?.[0];
        if (!file || formBusy.value) return;
        const seq = ++formSeq;
        newCardData.imageFile = file;
        previewImage.value = null;
        extractMessage.value = '';
        const reader = new FileReader();
        reader.onload = () => { if (formSeq === seq) previewImage.value = reader.result; };
        reader.onerror = () => { if (formSeq === seq) extractMessage.value = '無法預覽圖片，請重新選擇。'; };
        reader.readAsDataURL(file);
    };
    const textFields = ['set_code', 'set_number', 'set_name', 'rarity', 'description', 'japanese_name', 'english_name'];
    const formError = message => {
        extractMessage.value = message;
        return false;
    };
    const extractCardWithAI = async () => {
        if (formBusy.value || !showAddCardModal.value || addCardMode.value !== 'new') return false;
        if (!newCardData.imageFile) return formError('請先上傳卡圖。');
        const initial = emptyCard();
        if ((['name', 'hp', 'type', 'subType', 'element', ...textFields].some(key => newCardData[key] !== initial[key]) ||
            newCardData.skills.some(s => s.name || s.damage || s.effect || s.cost.length)) &&
            !confirm('重新讀圖會填寫卡片資料及招式，可能覆蓋人工修正。確定繼續？')) return false;
        const seq = formSeq;
        isExtractingCard.value = true;
        extractMessage.value = 'AI 讀圖中…';
        extractController = globalThis.AbortController ? new AbortController() : null;
        try {
            const body = new FormData();
            body.append('image', newCardData.imageFile);
            body.append('approve', '0');
            const data = await request('/api/admin/provisional/extract', { method: 'POST', body, signal: extractController?.signal });
            if (seq !== formSeq) return false;
            const parsed = data.parsed;
            if (!data.success || typeof parsed?.name !== 'string' || !parsed.name.trim() ||
                !['Pokémon', 'Trainer', 'Energy'].includes(parsed.card_type)) {
                return formError('讀圖資料不完整，請手動填寫或重試。');
            }
            const skills = (parsed.skills || []).map(skill => ({
                name: skill.name || '', damage: skill.damage ?? '', cost: Array.isArray(skill.cost) ? skill.cost : [],
                effect: skill.effect || skill.text || '', isAbility: skill.type === 'ability', isRule: skill.type === 'rule'
            }));
            Object.assign(newCardData, {
                name: parsed.name, type: parsed.card_type, subType: parsed.sub_type || '', hp: parsed.hp || '',
                element: parsed.element_type || '', skills
            });
            for (const key of textFields) newCardData[key] = String(parsed[key] ?? '');
            extractMessage.value = '已填入讀圖結果，未有儲存。請核對卡名、招式、系列及編號後再提交。';
            return true;
        } catch (error) {
            if (seq === formSeq) return formError(`讀圖失敗：${error.message}`);
            return false;
        } finally {
            if (seq === formSeq) { isExtractingCard.value = false; extractController = null; }
        }
    };
    const clearSourceCard = () => {
        ++sourceSeq;
        sourceSearchResults.value = [];
        newCardData.sourceCardId = newCardData.sourceName = '';
    };
    Vue.watch(sourceSearchQuery, () => {
        clearSourceCard();
        extractMessage.value = '';
    }, { flush: 'sync' });
    Vue.watch(addCardMode, () => {
        ++sourceSeq;
        sourceSearchResults.value = [];
        extractMessage.value = '';
    }, { flush: 'sync' });
    const searchSourceCard = async () => {
        if (formBusy.value || !showAddCardModal.value) return;
        clearSourceCard();
        const seq = sourceSeq;
        const query = sourceSearchQuery.value.trim();
        if (!query) return formError('請輸入來源卡名或編號。');
        extractMessage.value = '搜尋來源卡…';
        try {
            const data = await request(`/api/search?q=${encodeURIComponent(query)}`);
            if (seq !== sourceSeq) return;
            if (!Array.isArray(data)) throw new Error('來源卡資料有誤');
            sourceSearchResults.value = data.filter(card => /^\d+$/.test(pid(card)) && card.set_code && card.set_number);
            extractMessage.value = sourceSearchResults.value.length ? '' : '找不到有系列及編號的官方中文印刷。';
        } catch (error) {
            if (seq === sourceSeq) formError(`搜尋失敗：${error.message}`);
        }
    };
    const selectSourceCard = card => {
        clearSourceCard();
        newCardData.sourceCardId = pid(card);
        newCardData.sourceName = card.name;
        extractMessage.value = '';
    };
    const saveCard = async provisional => {
        if (!showAddCardModal.value || formBusy.value) return false;
        const variant = addCardMode.value === 'variant';
        if (variant && provisional) return formError('異圖需要選擇官方來源。');
        if (!newCardData.imageFile) return formError('請先上傳卡圖。');
        if (variant && !newCardData.sourceCardId) return formError('請選擇來源印刷。');
        if (!variant && !newCardData.name.trim()) return formError('請輸入卡名。');
        if (provisional && !newCardData.id.trim()) {
            // 固定本次草稿 ID；斷線後重試不可生成另一張卡，亦不以檔名當印刷 ID。
            const bytes = crypto.getRandomValues(new Uint8Array(12));
            newCardData.id = 'prov_' + Array.from(bytes, n => n.toString(16).padStart(2, '0')).join('');
        }
        const id = newCardData.id.trim();
        if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$/.test(id) || /^\d+$|^jp/i.test(id)) {
            return formError('請輸入 1 至 63 個英數字、點、底線或連字號，以英數字開頭；純數字及 jp 字首為保留編號。');
        }
        const seq = formSeq;
        isSubmittingCard.value = true;
        extractMessage.value = '儲存中…';
        const controller = submitController = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 45000);
        try {
            const body = new FormData();
            body.append('image', newCardData.imageFile);
            body.append('card_id', id);
            body.append('mode', addCardMode.value);
            if (variant) body.append('source_card_id', newCardData.sourceCardId);
            else {
                const skills = newCardData.skills.filter(s => s.name || s.damage || s.effect || s.cost.length)
                    .map(skill => ({ ...skill, type: skill.isRule ? 'rule' : skill.isAbility ? 'ability' : 'attack' }));
                const fields = { name: newCardData.name, card_type: newCardData.type, sub_type: newCardData.subType,
                    hp: newCardData.hp, element_type: newCardData.element, skills_data: JSON.stringify(skills) };
                for (const key of textFields) fields[key] = newCardData[key];
                for (const [key, value] of Object.entries(fields)) body.append(key, value);
            }
            const data = await request('/api/card/add', { method: 'POST', body, signal: controller.signal });
            if (controller.signal.aborted) throw new Error('回應逾時');
            if (seq !== formSeq) return false;
            if (!data.success || data.card_id !== id) return formError('未能確認新增結果，請先查核卡牌 ID。');
            showAddCardModal.value = false;
            alert(`已新增${variant ? '異圖' : '臨時卡'}：${id}`);
            if (searchQuery.value || hasActiveFilters.value) searchCards();
            return true;
        } catch (error) {
            if (seq === formSeq) return formError(`未能確認新增：${controller.signal.aborted ? '回應逾時' : error.message}。已保留輸入，請核對 ID 後再試。`);
            return false;
        } finally {
            clearTimeout(timeout);
            if (seq === formSeq) { isSubmittingCard.value = false; submitController = null; }
        }
    };
    const saveAsProvisionalCard = () => saveCard(true);
    const submitNewCard = () => saveCard(false);
    const resetCardSession = () => {
        closeModal();
        showAddCardModal.value = false;
        tabSearches = new WeakMap();
        previousSearch = null;
        canGoBack.value = false;
        restoreSearch();
    };
    if (dm) {
        Vue.watch(dm.activeDeckTab, (tab, prior) => {
            if (prior) tabSearches.set(prior, { state: captureSearch(), previousSearch });
            closeModal();
            showAddCardModal.value = false;
            const saved = tabSearches.get(tab);
            previousSearch = saved?.previousSearch;
            canGoBack.value = !!previousSearch;
            restoreSearch(saved?.state);
        }, { flush: 'sync' });
        Vue.watch(() => dm.deckContextMenu.visible, visible => { if (visible) closeContextMenu(); });
    }
    let observer;
    onMounted(() => {
        window.addEventListener('click', closeContextMenu);
        // 分頁在卡庫隱藏時切換：待 v-show 重現、有實際高度才可還原 scrollTop。
        if (resultPane.value && globalThis.ResizeObserver) {
            observer = new ResizeObserver(restoreScroll);
            observer.observe(resultPane.value);
        }
    });
    onUnmounted(() => {
        observer?.disconnect();
        window.removeEventListener('click', closeContextMenu);
        resetCardSession();
    });

    return {
        searchQuery, searchFilters, searchResults, loading, showModal, selectedCard, contextMenu,
        isLowResolution, resolutionInfo, getEnergyIcon,
        searchCards, openModal, closeModal, searchSameName, handleImageError, checkResolution,
        openContextMenu, contextAction,
        modalContext,
        cardVariants, switchCardVariant, variantChoices, detailBusy, detailError,
        failedPrint, pendingPrint, variantError, variantsBusy, loadVariants, previewBlocked, targetChanged,
        imageFailed, previewImageUrl, cardArtFailed,
        previewId, originalId, previewingVariant, previewReadOnly, sameRules, applyCardPreview,
        showFilters, hasActiveFilters, facets, filterNames, filterChips, searchOrder, searchError, searched,
        searchInput, inputEpoch, composing, inputSearch, submitSearch, startComposition, slowSearch,
        rememberScroll, returnToResults, canGoBack,
        filteredCards, resultPane, searchLimit, resultSets, resultMarks, scheduleSearch, clearFilter, imageReady,
        
        // Add Card
        showAddCardModal, addCardMode, isSubmittingCard, newCardData, sourceSearchQuery, sourceSearchResults, previewImage,
        formBusy, resetCardSession, openAddCardModal, closeAddCardModal, clearSourceCard, handleFileUpload, extractCardWithAI, saveAsProvisionalCard, isExtractingCard, extractMessage, searchSourceCard, selectSourceCard, submitNewCard,
        
        // Skills Edit
        addSkill, removeSkill, addSkillCost, removeLastSkillCost, addRuleBox
    };
}
