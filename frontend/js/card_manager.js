// /Pokemon/public/js/card_manager.js

// 需要傳入 deck 相關的操作方法
function useCardManager(deckHandlers) {
    const { ref, reactive, computed, onMounted, onUnmounted } = Vue;
    const { addToDeck, removeCardInstance, currentLang, deckSession: dm } = deckHandlers;
    const codec = globalThis.DeckCodec;
    const pid = card => codec.printingId(card);
    const locale = card => card?.language === 'jp' || card?.region === 'jp' || pid(card).startsWith('jp') ? 'jp' : 'tw';
    const searchPath = lang => lang === 'jp' ? '/api/jp/search' : '/api/search';
    const request = async (url, options) => {
        const res = await fetch(url, options);
        let data;
        try { data = await res.json(); }
        catch { throw new Error(`伺服器回應格式錯誤（HTTP ${res.status}）`); }
        if (!res.ok || data?.success === false || data?.error) throw new Error(data?.error || `連線失敗（HTTP ${res.status}）`);
        return data;
    };

    // === 狀態 ===
    const searchQuery = ref('皮卡丘');
    const searchFilters = reactive({
        type: '',        // Pokémon, Trainer...
        element: '',     // Fire, Water...
        stage: '',       // Basic, Stage 1...
        regulation: ''   // standard, expanded, all
    });
    const showFilters = ref(false);
    const hasActiveFilters = computed(() => !!(searchFilters.type || searchFilters.element || searchFilters.stage || searchFilters.regulation));
    const searchResults = ref([]);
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

    // 搜尋條件及語言屬於同一個請求；舊回應不可重設新結果或 loading。
    let searchSeq = 0;
    const searchKey = () => JSON.stringify([currentLang?.value, searchQuery.value.trim(), searchFilters]);
    // 舊 API 在 SQL 過濾後才加入跨語 TCGDex 結果，須對這些候選重套相同條件。
    const filterFallbacks = async (rows, params) => {
        const type = params.get('type'), stage = params.get('stage'), element = params.get('element');
        const trainer = ['Item', 'Pokémon Tool', 'Supporter', 'Stadium'].includes(type);
        const regulation = params.get('regulation');
        let marks;
        if (regulation && rows.some(card => card.source === 'tcgdex')) {
            try {
                const settings = await request('/api/regulation-settings', { cache: 'no-store' });
                if (Array.isArray(settings.standard_marks)) marks = new Set(settings.standard_marks);
            } catch { /* 沒有標記證據，不展示未經過濾的跨語候選。 */ }
        }
        return rows.filter(card => {
            if (card.source !== 'tcgdex') return true;
            if (trainer ? card.card_type !== 'Trainer' || card.sub_type !== type : type && card.card_type !== type) return false;
            if (stage && !String(card.sub_type || '').includes(stage)) return false;
            if (element && card.element_type !== element) return false;
            return !regulation || (marks?.size && marks.has(card.regulation_mark) === (regulation === 'standard'));
        });
    };
    const searchCards = async () => {
        const seq = ++searchSeq;
        const key = searchKey();
        const params = new URLSearchParams();
        if (searchQuery.value.trim()) params.set('q', searchQuery.value.trim());
        for (const [name, value] of Object.entries(searchFilters)) if (value) params.set(name, value);
        searchResults.value = [];
        closeContextMenu();
        loading.value = !!params.toString();
        if (!loading.value) return;
        try {
            const data = await request(`${searchPath(currentLang?.value)}?${params}`);
            if (!Array.isArray(data)) throw new Error('搜尋回應格式錯誤');
            if (seq !== searchSeq || key !== searchKey()) return;
            const results = await filterFallbacks(data, params);
            if (seq === searchSeq && key === searchKey()) searchResults.value = results;
        } catch (error) {
            if (seq === searchSeq && key === searchKey()) alert(`搜尋失敗：${error.message}`);
        } finally {
            if (seq === searchSeq) loading.value = false;
        }
    };
    if (currentLang) Vue.watch(currentLang, searchCards);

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
    let detailSeq = 0;
    let modalTarget = null;
    const detailCurrent = seq => seq === detailSeq && showModal.value;
    const hydrateCardDetail = async card => {
        const printingId = pid(card);
        const cid = printingId.replace(/^(tw|jp|prov):/, '');
        const language = locale(card);
        const url = language === 'jp' ? '/api/jp/cards/batch' : '/api/cards/batch';
        const data = await request(url, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ids: [cid] })
        });
        const exact = Array.isArray(data) && data.find(row => (pid(row) === cid || pid(row) === printingId) &&
            (!row.language || row.language === language));
        if (!exact) throw new Error(`找不到指定印刷 ${printingId}`);
        return { ...card, ...exact, printingId, language, catalogMissing: false, uniqueId: card.uniqueId };
    };
    const loadVariants = async (card, seq) => {
        const cid = pid(card).replace(/^(tw|jp|prov):/, '');
        const lang = locale(card);
        let data = {};
        try { data = await request(`/api/card/variants/${encodeURIComponent(cid)}?language=${lang}`); }
        catch (error) {
            if (!detailCurrent(seq)) return;
            detailError.value = `版本資料暫不可用：${error.message}。以下只列同名候選。`;
        }
        if (!detailCurrent(seq)) return;
        cardVariants.value = { tw: data.tw || null, jp: data.jp || null };
        const choices = new Map([[pid(card), card]]);
        const addChoice = item => {
            if (!pid(item) || pid(item) === cid || choices.has(pid(item))) return;
            choices.set(pid(item), { ...item, printingId: pid(item) });
        };
        const variants = data.variants || data.printings;
        if (Array.isArray(variants)) variants.forEach(addChoice);
        for (const language of ['tw', 'jp']) {
            if (data[language]) addChoice({ language, ...data[language] });
        }
        variantChoices.value = [...choices.values()];
        // 相容只回傳跨語版本的舊卡庫。同名不是同規則；套用時另行確認。
        if (!Array.isArray(variants) && card.name) {
            const rows = await request(`${searchPath(lang)}?q=${encodeURIComponent(card.name)}`);
            if (!detailCurrent(seq)) return;
            for (const row of rows) if (codec.copyKey(row) === codec.copyKey(card)) addChoice(row);
            variantChoices.value = [...choices.values()];
        }
    };
    const closeModal = () => {
        ++detailSeq;
        showModal.value = detailBusy.value = false;
        modalTarget = null;
        originalCard.value = null;
        selectedCard.value = {};
        variantChoices.value = [];
        cardVariants.value = { tw: null, jp: null };
    };
    const openModal = async (card, context = 'search') => {
        if (!card) return;
        closeModal();
        closeContextMenu();
        const seq = ++detailSeq;
        modalTarget = dm?.captureTarget();
        originalCard.value = selectedCard.value = { ...card };
        modalContext.value = context;
        showModal.value = true;
        isLowResolution.value = false;
        detailError.value = '';
        if (!pid(card) || card.missing) {
            detailError.value = '未能對應印刷，只供預覽。';
            return;
        }
        detailBusy.value = true;
        try {
            const fresh = await hydrateCardDetail(card);
            if (!detailCurrent(seq)) return;
            originalCard.value = selectedCard.value = { ...fresh, uniqueId: card.uniqueId };
        } catch (error) {
            if (!detailCurrent(seq)) return;
            detailError.value = `${error.message}，保留原卡面。`;
        } finally {
            if (detailCurrent(seq)) detailBusy.value = false;
        }
        try { await loadVariants(originalCard.value, seq); }
        catch (error) {
            if (detailCurrent(seq)) detailError.value = `未能載入其他印刷：${error.message}`;
        }
    };
    const switchCardVariant = async cardId => {
        if (!showModal.value || !cardId) return false;
        const candidate = variantChoices.value.find(card => pid(card) === String(cardId));
        if (!candidate) return false;
        const seq = ++detailSeq;
        detailBusy.value = true;
        detailError.value = '';
        try {
            const preview = pid(candidate) === originalId.value ? originalCard.value : await hydrateCardDetail(candidate);
            if (!detailCurrent(seq)) return false;
            selectedCard.value = preview;
            isLowResolution.value = false;
            return true;
        } catch (error) {
            if (detailCurrent(seq)) detailError.value = `未能切換印刷：${error.message}`;
            return false;
        } finally {
            if (detailCurrent(seq)) detailBusy.value = false;
        }
    };
    const sameRules = computed(() => dm?.samePrintingRules(originalCard.value, selectedCard.value) || false);
    const applyCardPreview = action => {
        if (!showModal.value || detailBusy.value || previewReadOnly.value) return false;
        const original = originalCard.value, card = selectedCard.value;
        if (dm && !dm.matchesTarget(modalTarget)) {
            detailError.value = '牌組版本已變更，請關閉再重新選取卡片。';
            return false;
        }
        let changed = false;
        if (action === 'add' && pid(card) && !card.missing) changed = addToDeck(card);
        if (modalContext.value === 'deck' && original?.uniqueId) {
            if (action === 'remove' && !previewingVariant.value) changed = removeCardInstance(original.uniqueId);
            if (action === 'replace' && previewingVariant.value && dm) {
                changed = dm.replacePrinting(modalTarget.id, original.uniqueId, pid(card), { ...card, same_rules: sameRules.value });
            }
        }
        if (changed) closeModal();
        return !!changed;
    };
    const searchSameName = name => {
        searchQuery.value = name || '';
        closeModal();
        return searchCards();
    };

    const handleImageError = (e) => {
        const img = e.target;
        if (img.src.includes("placehold.co")) return;
        if (img.src.includes("asia.pokemon-card.com") || img.dataset.officialFallback === '1') {
            img.src = "https://placehold.co/245x342?text=No+Image";
            return;
        }
        const srcParts = img.src.split('/');
        const fileName = srcParts[srcParts.length - 1];
        if (fileName && fileName.length > 0) {
            img.dataset.officialFallback = '1';
            img.src = `https://asia.pokemon-card.com/tw/card-img/${fileName}`;
        }
        else img.src = "https://placehold.co/245x342?text=No+Image";
    };

    const checkResolution = (e) => {
        if (e.target.naturalWidth < 300) {
            isLowResolution.value = true;
            resolutionInfo.value = `${e.target.naturalWidth}x`;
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
            x: Math.max(0, Math.min(event.clientX, window.innerWidth - 210)),
            y: Math.max(0, Math.min(event.clientY, window.innerHeight - 185)) };
    };
    const contextAction = action => {
        const { card, visible, target } = contextMenu.value;
        closeContextMenu();
        if (!visible || !card || (dm && !dm.matchesTarget(target))) return false;
        switch (action) {
            case 'delete': return removeCardInstance(card.uniqueId);
            case 'copy': return addToDeck(card);
            case 'search': return searchSameName(card.name);
            case 'detail': return openModal(card);
        }
    };

    // 新增、異圖及讀圖共用同一份可修正草稿。讀圖永不核准；儲存只提交畫面上的值。
    let formSeq = 0;
    let sourceSeq = 0;
    let extractController = null;
    const formBusy = computed(() => isSubmittingCard.value || isExtractingCard.value);
    const resetCardForm = () => {
        ++formSeq;
        ++sourceSeq;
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
            const data = await request('/api/card/add', { method: 'POST', body });
            if (seq !== formSeq) return false;
            if (!data.success || data.card_id !== id) return formError('未能確認新增結果，請先查核卡牌 ID。');
            showAddCardModal.value = false;
            alert(`已新增${variant ? '異圖' : '臨時卡'}：${id}`);
            if (searchQuery.value || hasActiveFilters.value) searchCards();
            return true;
        } catch (error) {
            if (seq === formSeq) return formError(`未能確認新增：${error.message}。已保留輸入，請核對 ID 後再試。`);
            return false;
        } finally {
            if (seq === formSeq) isSubmittingCard.value = false;
        }
    };
    const saveAsProvisionalCard = () => saveCard(true);
    const submitNewCard = () => saveCard(false);
    const resetCardSession = () => {
        closeContextMenu();
        closeModal();
        showAddCardModal.value = false;
        ++searchSeq;
        loading.value = false;
        searchResults.value = [];
    };
    if (dm) {
        Vue.watch(dm.activeDeckTab, () => {
            closeContextMenu();
            closeModal();
            showAddCardModal.value = false;
        }, { flush: 'sync' });
        Vue.watch(() => dm.deckContextMenu.visible, visible => { if (visible) closeContextMenu(); });
    }
    onMounted(() => window.addEventListener('click', closeContextMenu));
    onUnmounted(() => {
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
        previewId, originalId, previewingVariant, previewReadOnly, sameRules, applyCardPreview,
        showFilters, hasActiveFilters, // [新增]
        
        // Add Card
        showAddCardModal, addCardMode, isSubmittingCard, newCardData, sourceSearchQuery, sourceSearchResults, previewImage,
        formBusy, resetCardSession, openAddCardModal, closeAddCardModal, clearSourceCard, handleFileUpload, extractCardWithAI, saveAsProvisionalCard, isExtractingCard, extractMessage, searchSourceCard, selectSourceCard, submitNewCard,
        
        // Skills Edit
        addSkill, removeSkill, addSkillCost, removeLastSkillCost, addRuleBox
    };
}
