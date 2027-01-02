// Local only: consume the editor's expanded instances; never hydrate, save or re-order a tab here.
function useSimulation(deck, isStandardMode) {
    const { ref, reactive, computed } = Vue;
    // The two-ref entry point is also used outside the editor. Read the hosting component's
    // public bindings lazily (after setup), not a copy of the tab at construction time.
    const editor = Vue.getCurrentInstance?.()?.proxy;
    const showSimModal = ref(false);
    const isSimulating = ref(false);
    const simProgress = ref(0);
    const simTab = ref('hand');
    const simMobileView = ref('results');
    const simMessage = ref('');
    const simError = ref('');
    const simLimit = ref(40);
    const handSerial = ref(0);
    const revealedPrizes = reactive(new Set());
    const mathTargets = reactive(new Set());
    const mathRawPrizes = ref(false);
    const defaults = () => ({ iterations: 100, initialState: 'random', methods: { hindu: false, mash: false }, shuffleCount: 5 });
    const simSettings = reactive(defaults());
    const emptyStats = () => ({ totalRuns: 0, mulliganCount: 0, mulliganRate: 0, prizeRuns: 0, cardStats: {} });
    const simResults = reactive({
        lastHand: [], lastPrizes: [], isMulligan: false, fromBatch: false,
        stats: emptyStats(), prizeTargets: new Set(), prizeStats: []
    });

    const cardName = card => String(card?.name || card?.card_name || '').trim();
    const simBlock = computed(() => {
        if (editor) {
            const tab = editor.activeDeckTab;
            if (!editor.authGeneration || !tab) return 'loading';
            if (editor.sessionExpired || tab.sessionId !== editor.getSessionId()) return 'session';
            if (tab.readOnly) return 'readonly';
            if (tab.locked || tab.hydrating) return 'loading';
            if (tab.meta?.unresolved?.length) return 'unresolved';
            if (tab.hydrateIssue && deck.value.length) return 'missing';
        }
        if (!deck.value.length) return 'empty';
        if (deck.value.some(c => !c || c.missing || c.catalogMissing || !cardName(c))) return 'missing';
        return '';
    });
    const simIssues = {
        loading: '正在載入牌組，完成後才會試抽。',
        session: '帳戶狀態已改變。請返回工作區重新登入，再開啟牌組。',
        readonly: '這個牌組是唯讀的。請返回工作區核對文件，或改用可編輯的牌組。',
        unresolved: '牌組尚有未配對的卡牌。請先返回牌組完成核對。',
        missing: '未能取得完整卡牌資料。請重試載入，或返回牌組核對印刷編號。',
        empty: '牌組還未有卡牌。請先加入卡牌，再來試抽。'
    };
    const token = value => String(value || '').normalize('NFKC').normalize('NFD')
        .replace(/[\u0300-\u036f\s_-]/g, '').normalize('NFC').toLowerCase();

    // Pokémon Tool is a Trainer. A card name containing “ex” or “V” says nothing about stage.
    function kindOf(card) {
        for (const field of ['supertype', 'card_type', 'card_supertype', 'category']) {
            const t = token(card[field]);
            if (/^(pokemon(card)?|寶可夢卡?|ポケモン)$/.test(t)) return 'pokemon';
            if (/^(trainers?|訓練家卡?|トレーナーズ|item|supporter|stadium|pokemontool|tool|物品|支援者|寶可夢道具|競技場)$/.test(t)) return 'trainer';
            if (/^(energy|basicenergy|specialenergy|能量卡?|基本能量|特殊能量|エネルギー)$/.test(t)) return 'energy';
        }
        return /^(pokemon|trainer|energy)::/.exec(card.logical_card_key)?.[1];
    }
    function stageOf(card, kind) {
        if (!kind) return 'unknown';
        if (kind !== 'pokemon') return 'other';
        const stages = [card.sub_type, card.subtype, card.subtypes, card.card_subtype, card.stage, card.evolution_stage]
            .flat().map(token);
        if (stages.some(t => /stage[12]|[一二12]階|[12]進化|vmax|vstar|vunion/.test(t))) return 'other';
        if (stages.some(t => /^(basic|basicpokemon|基礎|基礎寶可夢|たね|たねポケモン)$/.test(t))) return 'basic';
        return card.evolves_from ? 'other' : 'unknown';
    }
    const isBasicPokemon = card => !!card && stageOf(card, kindOf(card)) === 'basic';
    const source = computed(() => deck.value.map(card => {
        const kind = kindOf(card);
        const stage = stageOf(card, kind);
        return { ...card, name: cardName(card), basic: stage === 'basic', uncertain: stage === 'unknown',
            rank: kind === 'pokemon' ? 1 : kind === 'energy' ? 3 : 2 };
    }));
    const basicCount = computed(() => source.value.filter(c => c.basic).length);
    const simUncertain = computed(() => source.value.filter(c => c.uncertain).length);
    const simHandSize = computed(() => Math.min(7, deck.value.length));
    const simPrizeSize = computed(() => Math.min(6, Math.max(0, deck.value.length - 7)));
    const uniqueDeckList = computed(() => {
        const byName = new Map();
        for (const card of source.value) {
            if (!byName.has(card.name)) byName.set(card.name, { ...card, count: 0, basics: 0 });
            const entry = byName.get(card.name);
            entry.count++;
            if (card.basic) entry.basics++;
        }
        const order = new Intl.Collator('zh-Hant');
        return [...byName.values()].sort((a, b) => order.compare(a.name, b.name));
    });

    // Theoretical model: ordered draws without replacement from a uniform permutation.
    // Sample sizes never exceed 7; even for a free-format list C(N,7) fits a Number.
    function choose(n, k) {
        if (k < 0 || k > n) return 0;
        let ways = 1;
        for (let i = 1; i <= Math.min(k, n - k); i++) ways = ways * (n - i + 1) / i;
        return ways;
    }
    const exact = (n, draws, copies, hits) => choose(copies, hits) * choose(n - copies, draws - hits) / choose(n, draws);
    function atLeastOne(n, draws, copies) {
        if (n - copies < draws) return 1;
        return 1 - exact(n, draws, copies, 0);
    }
    function percent(p, digits = 2) {
        // Don't round a rare possible event to an apparent impossibility (or certainty).
        const value = (100 * Math.min(1, Math.max(0, p))).toFixed(digits);
        if (p > 0 && +value === 0) return '<' + (10 ** -digits).toFixed(digits);
        if (p < 1 - 1e-12 && +value === 100) return '>' + (100 - 10 ** -digits).toFixed(digits);
        return value;
    }
    const basicChance = computed(() => percent(atLeastOne(deck.value.length, simHandSize.value, basicCount.value)));
    const simRedrawChance = computed(() => percent(exact(deck.value.length, simHandSize.value, basicCount.value, 0)));

    // Condition on j Basics among the prizes, then on a valid hand among the remaining N-P.
    // Given j, target copies are independent hypergeometrics inside the two strata. This
    // also covers the same display name appearing on both Basic and non-Basic prints.
    function prizeModel(n, p, basics, raw) {
        if (!p || (!basics && !raw)) return () => [null, null];
        const weights = [];
        for (let j = Math.max(0, p - (n - basics)); j <= Math.min(p, basics); j++) {
            const valid = raw ? 1 : atLeastOne(n - p, 7, basics - j);
            if (valid) weights.push([j, exact(n, p, basics, j) * valid]);
        }
        const total = weights.reduce((sum, [, mass]) => sum + mass, 0);
        return ({ count, basics: hits }) => {
            let one = 0, two = 0;
            for (const [j, mass] of weights) {
                for (let a = 0; a <= Math.min(j, hits); a++) {
                    const chance = mass * exact(basics, j, hits, a);
                    for (let b = 0; b <= Math.min(p - j, count - hits); b++) {
                        if (a + b === 0) continue;
                        const term = chance * exact(n - basics, p - j, count - hits, b);
                        one += term;
                        if (a + b >= 2) two += term;
                    }
                }
            }
            return [percent(one / total), percent(two / total)];
        };
    }
    const mathCalcResults = computed(() => {
        const n = deck.value.length;
        const prizeOdds = prizeModel(n, simPrizeSize.value, basicCount.value, mathRawPrizes.value);
        return uniqueDeckList.value.filter(c => !mathTargets.size || mathTargets.has(c.name)).map(card => {
            const { name, count } = card;
            const [prizeProb, prizeProb2] = prizeOdds(card);
            return { name, count, handProb: percent(atLeastOne(n, simHandSize.value, count)), prizeProb,
                prizeProb2: count < 2 ? 0 : prizeProb2 };
        });
    });
    const sortedCardStats = computed(() => {
        const { totalRuns, prizeRuns, cardStats } = simResults.stats;
        if (!totalRuns) return [];
        return uniqueDeckList.value.map(({ name, count }) => {
            const { handCount, prizeCount } = cardStats[name];
            return { name, count, handCount, handProb: percent(handCount / totalRuns, 1),
                prizeProb: prizeRuns ? percent(prizeCount / prizeRuns, 1) : null };
        }).sort((a, b) => b.handCount - a.handCount);
    });
    const getProbColor = prob => parseFloat(prob) >= 60 ? 'sim-high' : '';

    const simMethods = computed(() => ['hindu', 'mash'].filter(key => simSettings.methods[key]));
    const simFixed = computed(() => simSettings.initialState === 'sorted' && !simMethods.value.length);
    function prepareTrial() {
        const { initialState, shuffleCount } = simSettings;
        const methods = simMethods.value;
        if (!['random', 'sorted'].includes(initialState) || !Number.isInteger(shuffleCount) || shuffleCount < 1 || shuffleCount > 20) {
            throw Error('Invalid shuffle settings');
        }
        // Plain local array and objects; no editor mutations or reactive access in a trial.
        const cards = source.value.slice();
        if (initialState === 'sorted') cards.sort((a, b) => a.rank - b.rank);
        return { cards, random: initialState === 'random', methods, count: methods.length ? shuffleCount : 0 };
    }
    function shuffleDeck({ cards, random, methods, count }) {
        const n = cards.length;
        if (random && !count) {
            // Partial Fisher–Yates: uniformly sample only the 13 positions we need. Undo the
            // swaps so the next independent trial starts with exactly the same input.
            const swaps = [], size = Math.min(n, 13);
            for (let i = 0; i < size; i++) {
                const j = swaps[i] = i + Math.floor(Math.random() * (n - i));
                [cards[i], cards[j]] = [cards[j], cards[i]];
            }
            const result = cards.slice(0, size);
            for (let i = size - 1; i >= 0; i--) {
                const j = swaps[i];
                [cards[i], cards[j]] = [cards[j], cards[i]];
            }
            return result;
        }
        let pile = cards.slice();
        if (random) {
            for (let i = n - 1; i > 0; i--) {
                const j = Math.floor(Math.random() * (i + 1));
                [pile[i], pile[j]] = [pile[j], pile[i]];
            }
        }
        for (let pass = 0; pass < count && n > 1; pass++) {
            if (methods[pass % methods.length] === 'hindu') {
                // Strip successive small packets from the top, preserving order within each.
                const next = new Array(n);
                for (let start = 0; start < n;) {
                    const end = Math.min(n, start + 1 + Math.floor(Math.random() * Math.ceil(n / 6)));
                    for (let i = start; i < end; i++) next[n - end + i - start] = pile[i];
                    start = end;
                }
                pile = next;
            } else {
                // Random cut, then interleave in proportion to the remaining packet sizes.
                // Never reverse the packets or force the same side to supply the first card.
                let cut = 0;
                for (let i = 0; i < n; i++) if (Math.random() < .5) cut++;
                let left = 0, right = cut;
                const next = new Array(n);
                for (let i = 0; i < n; i++) next[i] = Math.random() * (n - i) < cut - left ? pile[left++] : pile[right++];
                pile = next;
            }
        }
        return pile;
    }

    function draw(trial) {
        const cards = shuffleDeck(trial);
        const hand = cards.slice(0, 7);
        const mulligan = hand.length === 7 && !hand.some(c => c.basic);
        return { hand, prizes: mulligan ? [] : cards.slice(7, 13), mulligan };
    }
    function showDeal({ hand, prizes, mulligan }, fromBatch) {
        Object.assign(simResults, { lastHand: hand, lastPrizes: prizes, isMulligan: mulligan, fromBatch });
        revealedPrizes.clear();
        handSerial.value++;
    }
    function dealHand() {
        if (isSimulating.value || (editor && !showSimModal.value) || simBlock.value) return;
        simMessage.value = simError.value = '';
        try {
            showDeal(draw(prepareTrial()), false);
        } catch {
            simError.value = '未能試抽。請檢查洗牌設定後重試。';
        }
    }
    function toggleReveal(i) {
        if (!Number.isInteger(i) || !simResults.lastPrizes[i] || isSimulating.value) return;
        if (revealedPrizes.has(i)) revealedPrizes.delete(i);
        else revealedPrizes.add(i);
    }
    function revealAll() {
        if (isSimulating.value) return;
        if (revealedPrizes.size === simResults.lastPrizes.length) revealedPrizes.clear();
        else simResults.lastPrizes.forEach((_, i) => revealedPrizes.add(i));
    }
    const simSelection = computed(() => simTab.value === 'math' ? mathTargets : simResults.prizeTargets);
    function changeSelection(targets, name) {
        if (targets === simResults.prizeTargets) {
            if (isSimulating.value) return;
            simResults.prizeStats = [];
            simMessage.value = '';
        }
        if (name == null) targets.clear();
        else if (targets.has(name)) targets.delete(name);
        else targets.add(name);
        simLimit.value = 40;
    }
    const togglePrizeTarget = name => changeSelection(simResults.prizeTargets, name);
    const toggleMathTarget = name => changeSelection(mathTargets, name);

    let runId = 0, timer;
    function cancelRun() {
        ++runId;
        if (timer != null) clearTimeout(timer);
        timer = null;
        isSimulating.value = false;
        simProgress.value = 0;
    }
    function stopSimulation() {
        if (isSimulating.value) simMessage.value = simResults.stats.totalRuns ? '已取消，保留上次完整結果。' : '已取消，未計入本次試抽。';
        cancelRun();
    }
    function clearResults() {
        cancelRun();
        simMessage.value = simError.value = '';
        revealedPrizes.clear();
        Object.assign(simResults, { lastHand: [], lastPrizes: [], isMulligan: false, fromBatch: false,
            stats: emptyStats(), prizeStats: [] });
        simLimit.value = 40;
    }
    function resetDeck() {
        clearResults();
        mathTargets.clear();
        mathRawPrizes.value = false;
        simResults.prizeTargets.clear();
        simTab.value = 'hand';
        simMobileView.value = 'results';
    }
    // The editor replaces the deck on edits, hydration and tab changes. Do not carry
    // e.g. a fixed order or a 100,000-trial setting into a different tab or account.
    Vue.watch?.([deck, isStandardMode], () => {
        if (!showSimModal.value) {
            resetDeck();
            Object.assign(simSettings, defaults());
        }
    }, { flush: 'sync' });
    Vue.watch?.(showSimModal, open => {
        if (!open) {
            stopSimulation();
            revealedPrizes.clear();
        }
    }, { flush: 'sync' });
    Vue.watch?.(() => showSimModal.value && editor ? [editor.activeDeckTab?.id, editor.getSessionId(), editor.authGeneration] : null,
        (now, prev) => {
            if (now && prev && now.some((value, i) => value !== prev[i])) {
                showSimModal.value = false;
                resetDeck();
                Object.assign(simSettings, defaults());
            }
        }, { flush: 'sync' });
    // In-place edits, loading and loss of access invalidate even an already-scheduled batch.
    Vue.watch?.(() => showSimModal.value && !simBlock.value ? [source.value, isStandardMode.value] : null, (cards, previous) => {
        if (!showSimModal.value) return;
        if (!cards || previous) resetDeck();
        if (cards && !simResults.lastHand.length) dealHand();
    }, { flush: 'sync' });
    Vue.watch?.(simTab, () => { simLimit.value = 40; });
    Vue.watch?.(() => [simSettings.initialState, simSettings.shuffleCount, ...simMethods.value], () => {
        clearResults();
        if (showSimModal.value) dealHand();
    }, { flush: 'sync' });
    if (Vue.getCurrentScope?.()) Vue.onScopeDispose(cancelRun);

    function openSimModal() {
        simMobileView.value = 'results';
        showSimModal.value = true;
        if (!simBlock.value && !simResults.lastHand.length) dealHand();
    }

    // One trial = one first hand, NOT a loop until success. Prizes and combinations have
    // a different denominator. An empty combination is a real observation, not missing data.
    function runSimulation() {
        if (isSimulating.value || (editor && !showSimModal.value) || simBlock.value || simHandSize.value < 7) return;
        const iterations = simSettings.iterations;
        simMessage.value = simError.value = '';
        if (!Number.isInteger(iterations) || iterations < 1 || iterations > 100000) {
            simError.value = '模擬次數須為 1 至 100,000 的整數。';
            return;
        }
        const id = ++runId;
        const fail = () => {
            if (id !== runId) return;
            cancelRun();
            simError.value = '模擬中斷，未採用部分結果。請檢查設定後重試。';
        };
        let trial;
        try { trial = prepareTrial(); } catch { return fail(); }
        // Keep keys compact even for long names and nearly 100,000 distinct combinations.
        const selected = [...simResults.prizeTargets];
        const targets = new Map(selected.map((name, i) => [name, i]));
        const cardStats = Object.create(null);
        for (const card of trial.cards) cardStats[card.name] = { handCount: 0, prizeCount: 0 };
        const combos = new Map();
        let mulligans = 0, prizeRuns = 0, iter = 0, last;
        isSimulating.value = true;
        simProgress.value = 0;
        simMobileView.value = 'results';
        const processBatch = () => {
            if (id !== runId) return;
            timer = null;
            try {
                const start = Date.now(), end = Math.min(iter + 2000, iterations);
                // Yield often even with 10,000 cards × 20 passes. Never publish a partial hand or table.
                do {
                    last = draw(trial);
                    const { hand, prizes, mulligan } = last;
                    if (mulligan) mulligans++;
                    for (const name of new Set(hand.map(c => c.name))) cardStats[name].handCount++;
                    if (prizes.length) {
                        prizeRuns++;
                        const names = prizes.map(c => c.name);
                        for (const name of new Set(names)) cardStats[name].prizeCount++;
                        if (targets.size) {
                            const key = names.filter(name => targets.has(name)).map(name => targets.get(name)).sort().join(',');
                            combos.set(key, (combos.get(key) || 0) + 1);
                        }
                    }
                    iter++;
                } while (iter < end && Date.now() - start < 10);
                if (id !== runId) return;
                simProgress.value = Math.floor(iter / iterations * 100);
                if (iter < iterations) {
                    timer = setTimeout(processBatch, 0);
                    return;
                }
                // Expand names only for rows the user actually reads.
                const prizeStats = Array.from(combos, ([key, count]) => ({
                    count, prob: percent(count / prizeRuns),
                    get combo() {
                        const combo = Object.create(null);
                        for (const index of key ? key.split(',') : []) {
                            const name = selected[index];
                            combo[name] = (combo[name] || 0) + 1;
                        }
                        return combo;
                    }
                })).sort((a, b) => b.count - a.count);
                if (id !== runId) return;
                simResults.stats = { totalRuns: iterations, mulliganCount: mulligans, prizeRuns,
                    mulliganRate: percent(mulligans / iterations, 1), cardStats };
                simResults.prizeStats = prizeStats;
                simLimit.value = 40;
                showDeal(last, true);
                isSimulating.value = false;
                simMessage.value = `已完成 ${iterations.toLocaleString()} 次 · ${mulligans.toLocaleString()} 次須重抽`;
            } catch { fail(); }
        };
        timer = setTimeout(processBatch, 16);
    }
    const simRows = computed(() => simTab.value === 'prize' ? simResults.prizeStats :
        simTab.value === 'math' ? mathCalcResults.value : sortedCardStats.value);
    return {
        showSimModal, isSimulating, simProgress, simTab, simSettings, simResults, simMobileView,
        basicCount, basicChance, revealedPrizes, toggleReveal, revealAll, dealHand, handSerial, stopSimulation,
        openSimModal, runSimulation, isBasicPokemon, sortedCardStats, getProbColor, uniqueDeckList, togglePrizeTarget,
        mathTargets, toggleMathTarget, mathCalcResults, mathRawPrizes, simSelection, simRows, simLimit,
        simBlock, simIssues, simMethods, simFixed, simMessage, simError, simRedrawChance, simUncertain, simHandSize, simPrizeSize
    };
}
