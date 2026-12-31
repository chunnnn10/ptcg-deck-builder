function useAIAssistant(openCardModal, options = {}) {
    const { ref, computed, nextTick } = Vue;
    const dm = options.deckSession;
    const codec = globalThis.DeckCodec;
    let chatGeneration = 0;
    let requestGeneration = 0;
    let actionGeneration = 0;
    const pendingActions = new WeakMap();
    let controller = null;
    let rejectPoll = null;

    const FALLBACK_STANDARD_MARKS = ['F', 'G', 'H', 'I', 'J'];
    const REGULATION_SETTINGS_ENDPOINTS = [
        '/api/regulation-settings',
        '/api/admin/regulation-settings'
    ];
    const STANDARD_MARKS_CACHE_TTL_MS = 5 * 60 * 1000;

    const aiStandardMarks = ref([...FALLBACK_STANDARD_MARKS]);
    const aiStandardMarksLabel = computed(() => aiStandardMarks.value.join('/'));
    let standardMarksCache = null;
    let standardMarksCacheExpiresAt = 0;
    let standardMarksPromise = null;

    const normalizeStandardMarks = (data) => {
        if (!data || typeof data !== 'object') return [];
        if (Array.isArray(data.standard_marks)) {
            const marks = data.standard_marks
                .map(mark => String(mark || '').trim().toUpperCase())
                .filter(Boolean);
            if (marks.length) return marks;
        }
        if (Array.isArray(data.marks)) {
            const marks = data.marks
                .filter(item => item && item.is_standard)
                .map(item => String(item.mark || '').trim().toUpperCase())
                .filter(Boolean);
            if (marks.length) return marks;
        }
        return [];
    };

    const buildWelcomeMessage = (marks) => {
        const list = Array.isArray(marks) && marks.length ? marks : FALLBACK_STANDARD_MARKS;
        return `我是 PTCG Agent。你可以請我查標準 ${list.join('/')} 卡池、參考 Limitless Meta，或提出可套用的牌組修改。`;
    };

    const aiPanelOpen = ref(false);
    const aiMessages = ref([
        {
            role: 'assistant',
            isWelcome: true,
            content: buildWelcomeMessage(aiStandardMarks.value)
        }
    ]);

    const loadAIStandardMarks = async (force = false) => {
        const now = Date.now();
        if (!force && Array.isArray(standardMarksCache) && standardMarksCache.length && now < standardMarksCacheExpiresAt) {
            return [...standardMarksCache];
        }
        if (!force && standardMarksPromise) {
            return standardMarksPromise;
        }

        standardMarksPromise = (async () => {
            for (const endpoint of REGULATION_SETTINGS_ENDPOINTS) {
                try {
                    const res = await fetch(endpoint, { cache: 'no-store' });
                    if (!res || !res.ok) continue;
                    const data = await res.json();
                    const marks = normalizeStandardMarks(data);
                    if (marks.length) {
                        standardMarksCache = marks;
                        standardMarksCacheExpiresAt = Date.now() + STANDARD_MARKS_CACHE_TTL_MS;
                        aiStandardMarks.value = [...marks];
                        if (aiMessages.value.length === 1 && aiMessages.value[0] && aiMessages.value[0].isWelcome) {
                            aiMessages.value[0].content = buildWelcomeMessage(marks);
                        }
                        return [...marks];
                    }
                } catch (e) {
                    // Ignore unavailable/unauthorized endpoint and try next fallback
                }
            }

            const fallback = [...FALLBACK_STANDARD_MARKS];
            standardMarksCache = fallback;
            standardMarksCacheExpiresAt = Date.now() + STANDARD_MARKS_CACHE_TTL_MS;
            aiStandardMarks.value = [...fallback];
            return [...fallback];
        })().finally(() => {
            standardMarksPromise = null;
        });

        return standardMarksPromise;
    };
    const aiInput = ref('');
    const aiLoading = ref(false);
    const aiError = ref('');
    const aiLastCards = ref([]);
    const aiToolSteps = ref([]);
    const aiDeepThink = ref(false);
    const aiLoadingMessage = ref('');
    const aiReferencedTabs = ref([]);
    const aiReferencedCards = ref([]);
    const aiTabPickerOpen = ref(false);
    const aiDropActive = ref(false);
    const pendingAIDeckImport = ref(null);
    let aiPollTimer = null;

    const getDeck = () => {
        if (dm) return dm.deck.value;
        if (typeof options.getDeck === 'function') return options.getDeck() || [];
        return [];
    };

    const getDeckTabs = () => {
        if (dm) return dm.deckTabs.value;
        if (typeof options.getDeckTabs === 'function') return options.getDeckTabs() || [];
        return [];
    };

    const getActiveDeckTabId = () => {
        if (dm) return dm.activeDeckTabId.value;
        if (typeof options.getActiveDeckTabId === 'function') return options.getActiveDeckTabId();
        return null;
    };

    const availableAITabs = computed(() => getDeckTabs()
        .filter(tab => tab && tab.id)
        .map(tab => ({
            id: tab.id,
            title: tab.title || 'Untitled Deck',
            source: tab.source || 'scratch',
            count: Array.isArray(tab.deck) ? tab.deck.length : 0,
            active: tab.id === getActiveDeckTabId()
        })));

    const compactCard = (card) => {
        if (!card || typeof card !== 'object') return null;
        const cardId = codec?.printingId(card) || card.card_id || card.id || '';
        return {
            card_id: cardId,
            id: cardId,
            name: card.name || card.card_name || card.jp_card_name || card.japanese_name || card.chinese_name || '',
            card_name: card.card_name || card.name || '',
            language: card.language || '',
            card_type: card.card_type || '',
            sub_type: card.sub_type || '',
            set_code: card.set_code || '',
            set_number: card.set_number || '',
            regulation_mark: card.regulation_mark || '',
            image_url: card.image_url || card.image || '',
            skills: card.skills || undefined,
            description: card.description || ''
        };
    };

    const compactDeck = (deck) => (Array.isArray(deck) ? deck : [])
        .map(compactCard)
        .filter(Boolean);

    const cardMention = (card) => {
        const name = card && (card.name || card.card_name || card.jp_card_name || card.japanese_name || card.chinese_name) || 'card';
        const setNumber = String(card && card.set_number || '').trim();
        const cardId = String(card && (card.card_id || card.id) || '').trim();
        let suffix = setNumber;
        if (!suffix && cardId) {
            const match = cardId.match(/(?:^|[-_])(\d{1,3}(?:\/\d{1,3})?)$/);
            suffix = match ? match[1] : cardId;
        }
        return `@${name}${suffix}`;
    };

    const insertAIReferenceText = (text) => {
        const current = aiInput.value.trimEnd();
        aiInput.value = current ? `${current} ${text}` : text;
        nextTick(() => {
            const el = document.getElementById('ai-input');
            if (el) el.focus();
        });
    };

    const addAITabReference = (tab) => {
        if (!tab || !tab.id) return;
        const source = getDeckTabs().find(item => item && item.id === tab.id) || tab;
        if (!aiReferencedTabs.value.some(item => item.id === source.id)) {
            aiReferencedTabs.value.push({
                id: source.id,
                title: source.title || 'Untitled Deck',
                source: source.source || 'scratch',
                count: Array.isArray(source.deck) ? source.deck.length : (source.count || 0)
            });
        }
        insertAIReferenceText(`@tab:${source.title || 'Untitled Deck'}`);
        aiTabPickerOpen.value = false;
    };

    const removeAITabReference = (tabId) => {
        aiReferencedTabs.value = aiReferencedTabs.value.filter(item => item.id !== tabId);
    };

    const normalizeReferenceText = (value) => String(value || '')
        .replace(/\s+/g, ' ')
        .trim()
        .toLowerCase();

    const typedTabReferences = (text) => {
        const tabs = getDeckTabs();
        const refs = [];
        const seen = new Set();
        const matches = String(text || '').matchAll(/@tab:([^@\n\r]+)/g);
        for (const match of matches) {
            const mention = normalizeReferenceText(match[1]);
            if (!mention) continue;
            const matching = tabs.filter(item => {
                if (!item?.id) return false;
                const title = normalizeReferenceText(item.title);
                return title && (mention === title || mention.startsWith(title + ' '));
            });
            const tab = matching.length === 1 ? matching[0] : null;
            if (!tab || seen.has(tab.id)) continue;
            seen.add(tab.id);
            refs.push({
                id: tab.id,
                title: tab.title || 'Untitled Deck',
                source: tab.source || 'scratch',
                count: Array.isArray(tab.deck) ? tab.deck.length : 0
            });
        }
        return refs;
    };

    const addAICardReference = (card) => {
        const compact = compactCard(card);
        if (!compact || !compact.name) return;
        const key = `${compact.language || ''}:${compact.card_id || compact.name}:${compact.set_number || ''}`;
        if (!aiReferencedCards.value.some(item => item.key === key)) {
            aiReferencedCards.value.push({ key, mention: cardMention(card), card: compact });
        }
        insertAIReferenceText(cardMention(card));
    };

    const removeAICardReference = (key) => {
        aiReferencedCards.value = aiReferencedCards.value.filter(item => item.key !== key);
    };

    const referencedTabPayloads = (text = '') => {
        const refs = [...aiReferencedTabs.value, ...typedTabReferences(text)];
        const seen = new Set();
        return refs
            .filter(ref => ref && ref.id && !seen.has(ref.id) && seen.add(ref.id))
            .map(ref => {
                const tab = getDeckTabs().find(item => item && item.id === ref.id);
                return {
                    id: ref.id,
                    title: (tab && tab.title) || ref.title,
                    source: (tab && tab.source) || ref.source,
                    count: tab && Array.isArray(tab.deck) ? tab.deck.length : ref.count,
                    deck: compactDeck(tab && tab.deck)
                };
            })
            .filter(ref => ref.deck && ref.deck.length);
    };

    const referencedCardPayloads = () => aiReferencedCards.value
        .map(item => item.card)
        .filter(Boolean);

    const handleAIDragOver = (event) => {
        if (!event || !event.dataTransfer) return;
        event.preventDefault();
        aiDropActive.value = true;
        event.dataTransfer.dropEffect = 'copy';
    };

    const handleAIDragLeave = () => {
        aiDropActive.value = false;
    };

    const handleAIDrop = (event) => {
        aiDropActive.value = false;
        const raw = event && event.dataTransfer ? event.dataTransfer.getData('application/json') : '';
        if (!raw) return;
        try {
            const payload = JSON.parse(raw);
            if (payload?.target && dm && !dm.matchesTarget(payload.target)) return;
            if (payload?.card) addAICardReference(payload.card);
        } catch (e) {
            console.warn('AI drop parse failed', e);
        }
    };

    const escapeHtml = (value) => String(value || '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');

    const renderMarkdown = (value) => {
        let html = escapeHtml(value);
        html = html.replace(/^### (.*)$/gm, '<h3 class="font-bold text-indigo-200 mt-3 mb-1">$1</h3>');
        html = html.replace(/^## (.*)$/gm, '<h2 class="font-bold text-indigo-100 mt-3 mb-1">$1</h2>');
        html = html.replace(/^# (.*)$/gm, '<h1 class="font-bold text-white mt-3 mb-1">$1</h1>');
        html = html.replace(/\*\*(.*?)\*\*/g, '<strong class="font-bold text-white">$1</strong>');
        html = html.replace(/`([^`]+)`/g, '<code class="px-1 py-0.5 rounded bg-gray-950 text-indigo-200">$1</code>');
        html = html.replace(/^\s*[-*] (.*)$/gm, '<li>$1</li>');
        html = html.replace(/(<li>.*<\/li>)(\n<li>.*<\/li>)*/gs, (match) => `<ul class="list-disc pl-5 space-y-1">${match}</ul>`);
        html = html.replace(/\n{2,}/g, '</p><p>');
        html = html.replace(/\n/g, '<br>');
        return `<p>${html}</p>`;
    };

    const scrollAIMessages = () => {
        nextTick(() => {
            const el = document.getElementById('ai-assistant-messages');
            if (el) el.scrollTop = el.scrollHeight;
        });
    };

    const openAIPanel = () => {
        aiPanelOpen.value = true;
        loadAIStandardMarks();
        scrollAIMessages();
    };

    const closeAIPanel = () => {
        aiPanelOpen.value = false;
        aiTabPickerOpen.value = false;
    };

    const toggleAIPanel = () => {
        aiPanelOpen.value = !aiPanelOpen.value;
        if (aiPanelOpen.value) {
            loadAIStandardMarks();
            scrollAIMessages();
        }
    };

    const FINISHED_STATUSES = ['finished', 'done', 'complete', 'completed'];
    const FAILED_STATUSES = ['failed', 'error'];   

    const normalizeStepStatus = (status) => {
        const value = String(status || '').toLowerCase();
        if (FAILED_STATUSES.includes(value)) return 'error';
        if (FINISHED_STATUSES.includes(value)) return 'done';
        if (value === 'running' || value === 'active') return 'running';
        return 'pending';
    };

    const normalizeSteps = (steps) => (Array.isArray(steps) ? steps : [])
        .filter(step => step && typeof step === 'object')
        .map(step => ({
            status: normalizeStepStatus(step.status),
            message: step.message || step.detail || step.tool || 'Agent step',
            tool: step.tool || null,
            result_count: (step.result_count === 0 || step.result_count) ? step.result_count : null,
            error: step.error || null,
            detail: step.detail || null
        }));

    const stepLabel = (step) => {
        if (!step) return '';
        const prefix = step.tool ? `[${step.tool}] ` : '';
        const count = (step.result_count === 0 || step.result_count)
            ? ` (${step.result_count} result${step.result_count === 1 ? '' : 's'})`
            : '';
        return `${prefix}${step.message || ''}${count}`;
    };

    const stopPolling = () => {
        if (aiPollTimer) {
            window.clearTimeout(aiPollTimer);
            aiPollTimer = null;
        }
    };

    const normalizeMessage = (data, target, title, sessionId) => ({
        role: 'assistant', target, targetTitle: title, chatGeneration, sessionId,
        content: data.answer || '',
        cards: Array.isArray(data.cards) ? data.cards.filter(Boolean) : [],
        meta_references: Array.isArray(data.meta_references) ? data.meta_references.filter(Boolean) : [],
        decklists: Array.isArray(data.decklists) ? data.decklists.filter(Boolean) : [],
        deck_actions: Array.isArray(data.deck_actions) ? data.deck_actions : [],
        deck_diff: data.deck_diff || null,
        tool_trace: normalizeSteps(data.tool_trace || data.steps),
        steps: normalizeSteps(data.steps || data.tool_trace),
        applied: false,
        error: !data.success
    });

    const sendAIMessage = async () => {
        const text = aiInput.value.trim();
        if (!text || aiLoading.value) return;

        const generation = ++requestGeneration;
        const target = dm?.captureTarget();
        const sessionId = options.getSessionId?.();
        const isCurrent = () => generation === requestGeneration && sessionId === options.getSessionId?.();
        const title = dm?.activeDeckTab.value?.title;
        controller = globalThis.AbortController ? new AbortController() : null;
        const signal = controller?.signal;
        aiMessages.value.push({ role: 'user', content: text });
        aiInput.value = '';
        aiLoading.value = true;
        aiError.value = '';
        aiToolSteps.value = [];
        aiLoadingMessage.value = '已送出，Agent 正在啟動…';
        scrollAIMessages();

        try {
            const payloadMessages = aiMessages.value
                .filter(m => !m.cancelled && !m.error && (m.role === 'user' || m.role === 'assistant'))
                .slice(-10)
                .map(m => ({ role: m.role, content: m.content }));
            // 在第一次 await 前凍結來源；不可在取得規則後改讀另一頁。
            const context = JSON.parse(JSON.stringify({
                deck: getDeck(),
                referenced_tabs: referencedTabPayloads(text),
                referenced_cards: referencedCardPayloads(),
                workspace_item_id: typeof options.getWorkspaceItemId === 'function' ? options.getWorkspaceItemId() : null,
                language: typeof options.getLanguage === 'function' ? options.getLanguage() : 'tw',
                deep_think: aiDeepThink.value,
                max_agent_steps: aiDeepThink.value ? 12 : 6
            }));
            context.standard_marks = await loadAIStandardMarks();
            if (!isCurrent()) return;
            const res = await fetch('/api/ai/chat/jobs', {
                method: 'POST', signal,
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ messages: payloadMessages, context })
            });
            const job = await res.json();
            if (!isCurrent()) return;
            if (!res.ok || !job.success || !job.job_id) throw new Error(job.error || '無法啟動 AI 工作');
            const data = await pollAIJob(job.job_id, context.deep_think, isCurrent, signal);
            if (!isCurrent()) return;
            if (!data.success) throw new Error(data.error || 'AI 未能完成工作');
            aiToolSteps.value = data.steps || data.tool_trace || [];
            aiLastCards.value = data.cards || [];
            aiMessages.value.push(normalizeMessage(data, target, title, sessionId));
        } catch (e) {
            if (!isCurrent()) return;
            aiError.value = e && e.message ? e.message : 'AI 連線失敗';
            aiMessages.value.push({ role: 'assistant', content: aiError.value, error: true });
        } finally {
            if (generation === requestGeneration) {
                stopPolling();
                rejectPoll = controller = null;
                aiLoading.value = false;
                scrollAIMessages();
            }
        }
    };

    const POLL_INTERVAL_MS = 1000;
    const MAX_POLL_RETRIES = 5;

    const jobStatusKind = (status) => {
        const value = String(status || '').toLowerCase();
        if (FINISHED_STATUSES.includes(value)) return 'finished';
        if (FAILED_STATUSES.includes(value)) return 'failed';
        return 'running';
    };

    const applyJobSnapshot = (data) => {
        const steps = normalizeSteps(data.steps);
        if (steps.length) {
            aiToolSteps.value = steps;
            const last = steps[steps.length - 1];
            aiLoadingMessage.value = data.message || stepLabel(last) || 'Agent 正在工作';
        } else if (data.message) {
            aiLoadingMessage.value = data.message;
        }
        scrollAIMessages();
    };

    const pollAIJob = (jobId, deepThink, isCurrent, signal) => new Promise((resolve, reject) => {
        rejectPoll = reject;
        const startedAt = Date.now();
        const timeoutMs = deepThink ? 900000 : 240000;
        let consecutiveErrors = 0;

        const schedule = () => {
            aiPollTimer = window.setTimeout(poll, POLL_INTERVAL_MS);
        };

        const poll = async () => {
            try {
                if (!isCurrent()) return reject(new Error('工作已過期'));
                const res = await fetch(`/api/ai/chat/jobs/${encodeURIComponent(jobId)}`, { cache: 'no-store', signal });
                const data = await res.json();
                if (!isCurrent()) return reject(new Error('工作已過期'));
                if (!res.ok || !data.success) throw new Error(data.error || '未能取得工作狀態');
                consecutiveErrors = 0;

                applyJobSnapshot(data);

                const kind = jobStatusKind(data.status);
                if (kind === 'finished') {
                    resolve(data.result || {});
                    return;
                }
                if (kind === 'failed') {
                    reject(new Error(data.error || data.message || 'AI job failed'));
                    return;
                }
                if (Date.now() - startedAt > timeoutMs) {
                    reject(new Error('AI job timeout'));
                    return;
                }
                schedule();
            } catch (e) {
                if (!isCurrent()) return reject(new Error('工作已過期'));
                consecutiveErrors += 1;
                if (consecutiveErrors > MAX_POLL_RETRIES) {
                    reject(new Error('AI 狀態連線中斷，請稍後再試'));
                    return;
                }
                if (Date.now() - startedAt > timeoutMs) {
                    reject(new Error('AI job timeout'));
                    return;
                }
                schedule();
            }
        };
        poll();
    });

    const cancelAIRequest = () => {
        if (!aiLoading.value && !controller && !aiPollTimer) return false;
        ++requestGeneration;
        controller?.abort();
        rejectPoll?.(new Error('已取消 AI 工作'));
        stopPolling();
        controller = rejectPoll = null;
        aiLoading.value = false;
        const last = aiMessages.value.at(-1);
        if (last?.role === 'user') last.cancelled = true;
        aiLoadingMessage.value = '';
        aiError.value = '已停止等候 AI 回覆；牌組沒有修改。';
        return true;
    };

    const clearAIChat = () => {
        ++chatGeneration;
        ++actionGeneration;
        cancelAIRequest();
        aiInput.value = '';
        aiReferencedTabs.value = [];
        aiReferencedCards.value = [];
        aiTabPickerOpen.value = aiDropActive.value = false;
        pendingAIDeckImport.value = null;
        aiMessages.value = [
            {
                role: 'assistant',
                content: '已清空對話。你可以問我標準卡牌效果、Meta 構築，或要求我產生可套用的牌組修改。'
            }
        ];
        aiLastCards.value = [];
        aiToolSteps.value = [];
        aiError.value = '';
        aiLoadingMessage.value = '';
        stopPolling();
        scrollAIMessages();
    };

    const openAICard = (card) => {
        if (typeof openCardModal === 'function') {
            openCardModal(card, 'search');
        }
    };

    const actionLabel = action => {
        if (!action) return '無效操作';
        const type = ['remove_card', 'remove'].includes(action.type) ? '移除' :
            ['add_card', 'add'].includes(action.type) ? '加入' : '未知操作';
        const id = action.printingId || action.printing_id || action.card_id || codec.printingId(action.card) || action.instanceId || action.instance_id || action.uniqueId;
        return `${type} ${quantity(action) || '?'} 張 ${action.card_name || action.name || action.card?.name || ''}（${id || '未指定印刷'}）`;
    };

    const metaTitle = (ref) => {
        if (!ref) return '';
        if (ref.type === 'archetype') return ref.archetype || ref.title || 'Meta archetype';
        return [ref.archetype || ref.title || ref.deck_id, ref.tournament_title, ref.date].filter(Boolean).join(' · ');
    };

    const decklistTitle = (decklist) => {
        if (!decklist) return '推薦牌表';
        return decklist.name || decklist.archetype || decklist.deck_id || '推薦牌表';
    };

    const decklistSubtitle = (decklist) => {
        const meta = decklist && decklist.meta ? decklist.meta : {};
        return [
            meta.player_name ? `玩家 ${meta.player_name}` : '',
            meta.placement ? `#${meta.placement}` : '',
            meta.tournament_title || '',
            meta.date || '',
        ].filter(Boolean).join(' · ');
    };

    const quantity = row => {
        if (!row || typeof row !== 'object' || Array.isArray(row)) return 0;
        const values = ['count', 'qty', 'quantity'].filter(key => key in row).map(key => {
            const n = row[key];
            return key !== 'qty' && typeof n === 'string' && /^\d+$/.test(n.trim()) ? Number(n) : n;
        });
        const count = values[0];
        return Number.isSafeInteger(count) && count > 0 && count <= 10000 && values.every(v => v === count) ? count : 0;
    };
    const decklistTotal = decklist => {
        const rows = decklist?.cards;
        if (!Array.isArray(rows) || !rows.every(quantity)) return 0;
        return rows.reduce((sum, row) => sum + quantity(row), 0);
    };

    const decklistSections = (decklist) => {
        const cards = Array.isArray(decklist?.cards) ? decklist.cards.filter(Boolean) : [];
        const definitions = [
            { key: 'pokemon', label: 'Pokémon' },
            { key: 'trainer', label: 'Trainer' },
            { key: 'energy', label: 'Energy' },
            { key: 'unknown', label: 'Other' },
        ];
        return definitions.map(section => {
            const sectionCards = cards.filter(card => (card.section || 'unknown') === section.key);
            return {
                ...section,
                cards: sectionCards,
                total: sectionCards.reduce((sum, card) => sum + quantity(card), 0)
            };
        }).filter(section => section.cards.length);
    };

    const cardDisplayName = (card) => card ? (card.name || card.card_name || card.jp_card_name || '') : '';

    const decklistCardKey = (decklist, card, index) => [
        decklist && decklist.deck_id,
        card && (card.card_id || card.id || card.name || card.card_name),
        card && card.section,
        index
    ].filter(Boolean).join('-');

    const openAIDeckImportPayload = pending => {
        const { title, expanded, missing, total, decklist } = pending;
        if (!expanded.length || (dm && !dm.matchesTarget(pending.target))) return false;
        const meta = {
            sourceRef: { source: 'ai', deck_id: decklist.deck_id || null, original_total: total },
            unresolved: missing.map(row => ({ name: row.name, qty: row.count }))
        };
        const open = options.openImportedDeckTab || dm?.openImportedDeckTab;
        if (open) return open({ source: 'ai', title, cards: expanded, meta }) !== false;
        if (options.replaceDeck && !missing.length) return options.replaceDeck(expanded, title) !== false;
        throw new Error('編輯器未提供新分頁接口。');
    };
    const importAIDecklistNew = decklist => {
        pendingAIDeckImport.value = null;
        try {
            const total = decklistTotal(decklist);
            if (!total || total > 10000) throw new Error('牌表張數無效。');
            const rows = [], missing = [];
            for (const card of decklist.cards) {
                const count = quantity(card);
                if (card.missing || !explicitId(card)) {
                    const name = cardDisplayName(card);
                    if (!name) throw new Error('缺少卡名，無法保留未解行。');
                    missing.push({ name, count, reason: card.reason || card.match_error || '未能對應印刷',
                        set_code: card.set_code, set_number: card.set_number, image_url: card.image_url || card.image });
                } else rows.push(card);
            }
            const expanded = codec.expand(rows, { lines: true });
            if (expanded.length + missing.reduce((n, row) => n + row.count, 0) !== total) throw new Error('牌表張數不符。');
            const pending = { decklist, title: decklistTitle(decklist), total, resolved: expanded.length,
                expanded, missing, target: dm?.captureTarget() };
            if (missing.length) { pendingAIDeckImport.value = pending; return false; }
            return openAIDeckImportPayload(pending);
        } catch (error) { alert(`無法開啟牌表：${error.message}`); return false; }
    };
    const cancelAIDeckImport = () => { pendingAIDeckImport.value = null; };
    const confirmAIDeckPartialImport = () => {
        const pending = pendingAIDeckImport.value;
        if (!pending) return false;
        try {
            if (!openAIDeckImportPayload(pending)) throw new Error('來源已變更或沒有可用的印刷。');
            cancelAIDeckImport();
            return true;
        } catch (error) { alert(error.message); return false; }
    };
    const addAIDecklistCard = (card, count = 1) => {
        try {
            if (!card || card.missing || !explicitId(card)) throw new Error('這張牌尚未對應到卡庫，暫不能加入。');
            if (dm) return dm.addCopies(card, count, null, 'AI 加入牌表卡片');
            return count === 1 && !!options.addToDeck?.(codec.instance(card));
        } catch (error) { alert(error.message); return false; }
    };

    const staleSuggestion = '原分頁或版本已變更，請在目標牌組重新要求建議。';
    const canApplyAI = message => {
        const tab = dm?.activeDeckTab.value;
        return !!tab && !tab.locked && !tab.readOnly && !message.error && message.sessionId === options.getSessionId?.() &&
            message.chatGeneration === chatGeneration && dm.matchesTarget(message.target);
    };
    const explicitId = (row, isAction = false) => {
        if (!row) return '';
        const fields = ['printingId', 'printing_id', 'card_id'];
        if (!isAction) fields.push('id');
        const values = fields.filter(k => row[k] != null).map(k => {
            if (!(typeof row[k] === 'string' || Number.isSafeInteger(row[k])) || !String(row[k]).trim()) throw new Error('印刷 ID 無效。');
            return String(row[k]).trim();
        });
        const pid = values[0] || '';
        if (values.some(v => v !== pid && v !== pid.replace(/^(tw|jp|prov):/, ''))) throw new Error('建議的印刷 ID 互相矛盾。');
        return pid;
    };
    // 先從原副本扣除所有指定的印刷／實例，不能用稍後加入的牌「補」不存在的移除。
    const planAIChanges = (message, deck) => {
        const remaining = deck.slice(), removals = [], additions = [];
        let countToAdd = 0;
        for (const action of message.deck_actions) {
            const count = quantity(action);
            if (!count) throw new Error('每項修改須指定正整數張數。');
            const id = explicitId(action, true), nested = explicitId(action.card);
            const base = pid => pid.replace(/^(tw|jp|prov):/, '');
            if (id && nested && id !== nested && id !== base(nested) && nested !== base(id)) {
                throw new Error('建議與所附卡面的印刷 ID 不符。');
            }
            const printingId = id !== base(id) ? id : nested || id;
            const instances = [action, action.card].flatMap(row => [row?.instanceId, row?.instance_id, row?.uniqueId])
                .filter(value => value != null);
            const instanceId = instances[0];
            if (instances.some(value => typeof value !== 'string' || !value.trim() || value !== instanceId)) {
                throw new Error('實例 ID 無效或互相矛盾。');
            }
            if (action.missing || action.card?.missing) throw new Error('建議仍有未解行。');
            if (action.type === 'remove' || action.type === 'remove_card') {
                if ((!printingId && !instanceId) || (instanceId && count !== 1)) throw new Error('移除須指定印刷 ID 或單一實例。');
                const matches = remaining.filter(card => (!printingId || codec.printingId(card) === printingId) &&
                    (!instanceId || card.uniqueId === instanceId));
                if (matches.length < count) throw new Error(`指定印刷或實例 ${printingId || instanceId} 不足 ${count} 張。`);
                const removed = new Set(matches.slice(0, count).map(card => card.uniqueId));
                removals.push({ card: matches[0], count });
                for (let i = remaining.length - 1; i >= 0; i--) if (removed.has(remaining[i].uniqueId)) remaining.splice(i, 1);
            } else if (action.type === 'add' || action.type === 'add_card') {
                if (!printingId || instanceId) throw new Error('加入須指定印刷 ID，不可重用舊實例。');
                countToAdd += count;
                if (countToAdd > 10000) throw new Error('加入張數超出上限。');
                additions.push({ printingId, count });
            } else throw new Error('不支援的牌組操作。');
        }
        return { remaining, removals, additions };
    };
    const cancelAIApplication = message => {
        if (!message?.applying) return;
        pendingActions.delete(message);
        message.applying = false;
        message.applyError = '已取消核對，牌組沒有修改。';
    };
    const applyAIMessageActions = async message => {
        if (!message || message.applied || message.applying || !Array.isArray(message.deck_actions) || !message.deck_actions.length) return false;
        message.applyError = '';
        if (!canApplyAI(message)) { message.applyError = staleSuggestion; return false; }
        const ticket = {};
        const generation = actionGeneration;
        pendingActions.set(message, ticket);
        const owns = () => pendingActions.get(message) === ticket;
        const current = () => owns() && generation === actionGeneration && canApplyAI(message);
        message.applying = true;
        try {
            const tab = dm.activeDeckTab.value;
            const { remaining, removals, additions } = planAIChanges(message, tab.deck);
            // 不信任 AI 的名稱、能量豁免或預計張數。僅用印刷 ID 重新取得卡庫資料。
            const faces = additions.length ? await codec.hydrate(additions.map(({ printingId }) => codec.instance({ printingId }))) : [];
            if (!current()) throw new Error(staleSuggestion);
            const after = remaining.slice();
            const lines = removals.map(({ card, count }) => `− ${count} 張 ${cardDisplayName(card)}（${codec.printingId(card)}）`);
            for (const [i, { printingId, count }] of additions.entries()) {
                const card = faces[i];
                if (!card || card.catalogMissing || codec.printingId(card) !== printingId) throw new Error(`未能核實印刷 ${printingId}。`);
                lines.push(`＋ ${count} 張 ${cardDisplayName(card)}（${printingId}）`);
                for (let n = 0; n < count; ++n) after.push(codec.instance(card));
            }
            const limit = dm.checkDeckLimits(after, tab.meta);
            if (limit) throw new Error(limit);
            const result = await codec.validate(codec.encode(after, tab.meta));
            if (!current()) throw new Error(staleSuggestion);
            if (result?.structure_ok !== true || !Array.isArray(result.violations)) throw new Error('無法核實建議的牌表結構。');
            // 允許編輯不足 60 張的草稿，但不能以 AI 繞過標準模式的其他限制。
            const pending = (tab.meta.unresolved || []).reduce((n, row) => n + row.qty, 0);
            const total = after.length + pending;
            if (result.total_cards != null && result.total_cards !== total) throw new Error('核對結果的張數與實際修改不符。');
            const violations = result.violations.filter(v => !(total < 60 && ['deck_size', 'no_basic_pokemon'].includes(v.code)));
            const unverified = result.unverified_cards || [];
            if (!Array.isArray(unverified) || (result.ok === false && !result.violations.length && !unverified.length)) {
                throw new Error('核對結果不完整，沒有套用修改。');
            }
            if (dm.isStandardMode.value && (violations.length || unverified.length)) {
                throw new Error(`未通過標準規則核對：${[...violations, ...unverified].map(v => v.code || v.reason).join('、')}`);
            }
            const warnings = [...result.violations, ...unverified, ...(result.warnings || [])];
            const notes = [...new Set(warnings.map(w => w.message || w.code || w.reason))];
            if (notes.length) lines.push(`仍需核對：${notes.join('、')}`);
            if (!confirm(`套用 AI 建議至「${tab.title}」？\n${tab.deck.length + pending} → ${total} 張\n${lines.join('\n')}`)) return false;
            if (!current() || !dm.applyDeckDiff(message.target, after, 'AI 套用建議')) throw new Error('沒有套用修改，請核對目標及內容。');
            message.applied = true;
            return true;
        } catch (error) {
            if (owns()) message.applyError = error.message || '未能核實 AI 建議。';
            return false;
        } finally {
            if (owns()) {
                pendingActions.delete(message);
                message.applying = false;
            }
        }
    };
    if (dm) {
        // 對話及未送出的輸入屬於原分頁，不把 A 的內容當成 B 下一次提問的上下文。
        const chats = new WeakMap();
        Vue.watch(dm.activeDeckTab, (tab, previous) => {
            ++actionGeneration;
            cancelAIRequest();
            cancelAIDeckImport();
            if (previous) chats.set(previous, {
                messages: aiMessages.value, input: aiInput.value, error: aiError.value,
                tabs: aiReferencedTabs.value, cards: aiReferencedCards.value, lastCards: aiLastCards.value, chatGeneration
            });
            const chat = chats.get(tab);
            chatGeneration = chat?.chatGeneration ?? 0;
            aiMessages.value = chat?.messages || [{ role: 'assistant', isWelcome: true, content: buildWelcomeMessage(aiStandardMarks.value) }];
            aiInput.value = chat?.input || '';
            aiError.value = chat?.error || '';
            aiLastCards.value = chat?.lastCards || [];
            aiToolSteps.value = [];
            aiTabPickerOpen.value = aiDropActive.value = false;
            aiReferencedTabs.value = chat?.tabs || [];
            aiReferencedCards.value = chat?.cards || [];
            scrollAIMessages();
        }, { flush: 'sync' });
    }

    return {
        aiPanelOpen,
        aiStandardMarks,
        aiStandardMarksLabel,
        aiMessages,
        cancelAIRequest,
        aiInput,
        aiLoading,
        aiError,
        aiLastCards,
        aiToolSteps,
        aiDeepThink,
        aiLoadingMessage,
        aiReferencedTabs,
        aiReferencedCards,
        aiTabPickerOpen,
        aiDropActive,
        availableAITabs,
        pendingAIDeckImport,
        openAIPanel,
        closeAIPanel,
        toggleAIPanel,
        loadAIStandardMarks,
        sendAIMessage,
        clearAIChat,
        openAICard,
        addAITabReference,
        removeAITabReference,
        addAICardReference,
        removeAICardReference,
        handleAIDragOver,
        handleAIDragLeave,
        handleAIDrop,
        renderMarkdown,
        stepLabel,
        normalizeSteps,
        normalizeStepStatus,
        actionLabel,
        metaTitle,
        decklistTitle,
        decklistSubtitle,
        decklistTotal,
        decklistSections,
        cardDisplayName,
        decklistCardKey,
        importAIDecklist: importAIDecklistNew,
        cancelAIDeckImport,
        confirmAIDeckPartialImport,
        addAIDecklistCard,
        canApplyAI, applyAIMessageActions, cancelAIApplication
    };
}
