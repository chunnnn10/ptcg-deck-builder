/* Battle Arena Client — Server-authoritative transitions, rich tabletop UX, strict DOM APIs, zero external URLs. */
(() => {
    'use strict';

    const $ = (id) => document.getElementById(id);
    const API = '/api/battle';
    const BRIDGE_KEY = 'ptcg_battle_bridge_deck_v1';
    const SPEED_KEY = 'ptcg_battle_ai_speed';
    const SEATS = [1, 2];
    const SVG_NS = 'http://www.w3.org/2000/svg';

    const PHASES = {
        SETUP_ACTIVE: '選擇起始戰鬥寶可夢',
        SETUP_BENCH: '配置起始備戰區',
        SETUP_MULLIGAN_DRAW: '重抽額外抽牌',
        MAIN: '主要階段',
        BETWEEN_TURNS: '寶可夢檢查',
        GAME_OVER: '對局結束',
    };

    const PROMPTS = {
        CHOOSE_INITIAL_ACTIVE: '選擇起始戰鬥寶可夢',
        CHOOSE_INITIAL_BENCH: '選擇起始備戰寶可夢',
        CHOOSE_MULLIGAN_DRAW: '選擇額外抽牌張數',
        CHOOSE_PROMOTION: '選擇新的戰鬥寶可夢',
        CHOOSE_CARDS: '選擇卡牌',
        CHOOSE_POKEMON_TARGET: '選擇目標寶可夢',
        CHOOSE_ENERGY_DISCARD: '選擇要丟棄的能量',
        CHOOSE_OPTION: '選擇一個選項',
    };

    const MODE_TITLES = {
        pve: '單人 PvE（對戰 AI）',
        hotseat: '本地雙人自測（Hotseat）',
        bot_vs_bot: 'AI 觀戰演示',
        solo_practice: '起手與展開練習',
    };

    const COMMANDS = {
        PLAY_BASIC: '放上備戰區',
        EVOLVE: '進化',
        ATTACH_ENERGY: '附加能量',
        PLAY_TRAINER: '使用訓練家卡',
        USE_ABILITY: '發動特性',
        USE_STADIUM: '使用競技場',
        RETURN_DOLL: '收回人偶',
        DECLARE_ATTACK: '使出招式',
        RETREAT: '撤退',
        PASS_TURN: '結束回合',
        CONCEDE: '認輸',
        RESPOND_PROMPT: '回應提示',
    };

    const SHORT_HAND_ACTION = {
        PLAY_BASIC: '上場',
        EVOLVE: '進化',
        ATTACH_ENERGY: '貼能',
        PLAY_TRAINER: '使用',
    };

    const REASONS = {
        PRIZES: '取完所有獎賞卡',
        NO_POKEMON: '對手場上沒有剩餘寶可夢',
        DECK_OUT: '對手牌庫抽乾無法抽牌',
        CONCEDE: '對手選擇認輸',
        SIMULTANEOUS_KO: '雙方同時氣絕',
    };

    const CONDITIONS = {
        poisoned: '中毒',
        burned: '灼傷',
        asleep: '睡眠',
        paralyzed: '麻痺',
        confused: '混亂',
    };

    const ELEMENTS = {
        Grass: ['草', '#69d96e'],
        Fire: ['火', '#ff7b54'],
        Water: ['水', '#5bc0ff'],
        Lightning: ['雷', '#ffd94a'],
        Psychic: ['超', '#c68dff'],
        Fighting: ['鬥', '#e89355'],
        Darkness: ['惡', '#6a8ba8'],
        Metal: ['鋼', '#9fb3c4'],
        Fairy: ['妖', '#ff9fd6'],
        Dragon: ['龍', '#c9bc4a'],
        Colorless: ['無', '#dce3ec'],
        Special: ['特', '#a494ff'],
    };

    const CATEGORY_ICONS = {
        turn_start: 'flag',
        draw: 'style',
        play_pokemon: 'pets',
        evolve: 'auto_awesome',
        attach_energy: 'bolt',
        play_trainer: 'auto_stories',
        use_ability: 'flare',
        attack: 'swords',
        damage: 'local_fire_department',
        knockout: 'cancel',
        prize: 'emoji_events',
        retreat: 'swap_horiz',
        heal: 'healing',
        victory: 'emoji_events',
        turn_end: 'schedule',
        coin: 'stars',
    };

    const SPEED_MS = { normal: 620, fast: 240, instant: 0 };

    // Application state ---------------------------------------------------------
    let match = null;
    let demoDecks = [];
    let workspaceInfo = { authenticated: false, username: null, decks: [] };
    let publicDecks = [];
    let bridgeDeck = null;

    const seatState = {
        1: { source: 'demo', demoId: 'fire', cloudKey: '', customText: '', shareCode: '' },
        2: { source: 'demo', demoId: 'water', cloudKey: '', customText: '', shareCode: '' },
    };

    let aiSpeed = loadSpeed();
    let busy = false;
    let playingBotExhibition = false;
    let botTimer = null;
    let pveLoopToken = 0;

    let selectedHandCardId = null;
    let artSources = {};
    let lastRenderedTurnKey = '';
    const seenCardsByName = new Map();

    // DOM & utility helpers (strictly textContent/createElement, no raw markup injection)
    function el(tag, cls, text) {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text !== undefined) node.textContent = String(text);
        return node;
    }

    function icon(name, extraCls = '') {
        const node = el('span', extraCls ? `ms ${extraCls}` : 'ms', name);
        node.setAttribute('aria-hidden', 'true');
        return node;
    }

    function button(text, onClick, cls = 'btn') {
        const node = el('button', cls, text);
        node.type = 'button';
        if (onClick) node.addEventListener('click', onClick);
        return node;
    }

    function svgUse(symbolId, viewBox) {
        const svg = document.createElementNS(SVG_NS, 'svg');
        if (viewBox) svg.setAttribute('viewBox', viewBox);
        svg.setAttribute('aria-hidden', 'true');
        const use = document.createElementNS(SVG_NS, 'use');
        use.setAttribute('href', `#${symbolId}`);
        svg.append(use);
        return svg;
    }

    function cardBackNode(cls = '') {
        const wrap = el('span', cls ? `card-back ${cls}` : 'card-back');
        wrap.append(svgUse('card-back-motif', '0 0 126 176'));
        return wrap;
    }

    function loadSpeed() {
        try {
            const saved = window.localStorage.getItem(SPEED_KEY);
            if (saved && saved in SPEED_MS) return saved;
        } catch {
            // ignore storage errors
        }
        return 'normal';
    }

    function saveSpeed(val) {
        if (!(val in SPEED_MS)) return;
        aiSpeed = val;
        try { window.localStorage.setItem(SPEED_KEY, val); } catch { /* ignore */ }
        if ($('lobby-speed')) $('lobby-speed').value = val;
        for (const btn of document.querySelectorAll('.speed-btn')) {
            btn.setAttribute('aria-pressed', String(btn.dataset.speed === val));
        }
    }

    function readBridgeDeck() {
        try {
            const raw = window.localStorage.getItem(BRIDGE_KEY);
            if (!raw) return null;
            const parsed = JSON.parse(raw);
            if (!parsed || !Array.isArray(parsed.cards) || !parsed.cards.length) return null;
            return parsed;
        } catch {
            return null;
        }
    }

    async function request(url, body) {
        let response, data;
        try {
            response = await fetch(url, body === undefined ? { cache: 'no-store' } : {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            });
            data = await response.json();
        } catch {
            throw new Error('未能讀取伺服器回應，請檢查連線並重新整理。');
        }
        if (!response.ok) {
            if (url.startsWith('/api/deck/')) {
                throw new Error('未能載入組牌器牌組，請檢查分享碼及存取權限。');
            }
            const details = data.errors?.filter((e) => e.field)
                .map((e) => `${e.field === 'deck1' ? 'P1' : 'P2'}：${e.message}`);
            throw new Error(details?.length ? details.join('\n') : (data.error || '無法完成操作。'));
        }
        return data;
    }

    async function run(task, { silentBusy = false } = {}) {
        if (busy) return null;
        busy = true;
        if (!silentBusy) document.body.setAttribute('aria-busy', 'true');
        $('notice').hidden = $('modal-error').hidden = true;
        try {
            return await task();
        } catch (error) {
            stopAllAi();
            const box = $($('modal').open ? 'modal-error' : 'notice');
            if (error instanceof TypeError || error instanceof SyntaxError) {
                console.error(error);
                box.textContent = '未能更新畫面，請重新整理牌桌。';
            } else box.textContent = error.message;
            box.hidden = false;
            box.scrollIntoView({ block: 'nearest' });
            return null;
        } finally {
            document.body.removeAttribute('aria-busy');
            busy = false;
        }
    }

    const matchUrl = () => `${API}/matches/${match.match_id}`;

    // Modal & Mobile Drawer -----------------------------------------------------
    function closeModal() {
        if ($('modal').open) $('modal').close();
        $('modal-body').replaceChildren();
        $('modal-actions').replaceChildren();
        $('modal-preview').replaceChildren();
        $('modal-preview').hidden = true;
    }

    function openModal(title, content, ...controls) {
        stopExhibition();
        $('modal-title').textContent = title;
        $('modal-error').hidden = true;
        $('modal-preview').hidden = true;
        $('modal-body').replaceChildren(content);
        $('modal-actions').replaceChildren(...controls);
        if (!$('modal').open) $('modal').showModal();
        $('modal-body').scrollTop = 0;
    }

    $('close').onclick = closeModal;
    $('modal').addEventListener('cancel', closeModal);

    const dock = $('side-dock');
    function openDrawer(tab) {
        hidePeek();
        if (!dock.open) dock.showModal();
        setSideTab(tab);
    }

    function closeDrawer() {
        if (dock.open) dock.close();
    }

    $('mobile-inspector-btn').onclick = () => openDrawer('log');
    $('close-drawer').onclick = closeDrawer;
    dock.addEventListener('click', event => {
        if (event.target !== dock) return;
        const rect = dock.getBoundingClientRect();
        if (event.clientX < rect.left || event.clientX > rect.right ||
            event.clientY < rect.top || event.clientY > rect.bottom) closeDrawer();
    });

    const full = $('fullscreen');
    if (document.fullscreenEnabled) {
        full.hidden = false;
        full.onclick = async () => {
            try {
                if (document.fullscreenElement) await document.exitFullscreen();
                else await document.documentElement.requestFullscreen();
            } catch { full.hidden = true; }
        };
        document.addEventListener('fullscreenchange', () => {
            const on = Boolean(document.fullscreenElement);
            full.title = on ? '離開全螢幕' : '全螢幕';
            full.setAttribute('aria-label', full.title);
            full.replaceChildren(icon(on ? 'fullscreen_exit' : 'fullscreen'));
        });
    }

    function setSideTab(tab) {
        const isInspector = tab === 'inspector';
        $('tab-inspector').classList.toggle('active', isInspector);
        $('tab-inspector').setAttribute('aria-selected', String(isInspector));
        $('tab-log').classList.toggle('active', !isInspector);
        $('tab-log').setAttribute('aria-selected', String(!isInspector));
        $('inspector-pane').hidden = !isInspector;
        $('log-pane').hidden = isInspector;
        if (!isInspector) {
            $('log-pane').scrollTop = $('log-pane').scrollHeight;
        }
    }

    $('tab-inspector').onclick = () => setSideTab('inspector');
    $('tab-log').onclick = () => setSideTab('log');

    // Card Artwork & Elemental Pips --------------------------------------------
    function pip(type, label, extraCls = '') {
        const [symbol, color] = ELEMENTS[type] || ELEMENTS.Special;
        const node = el('span', extraCls ? `pip ${extraCls}` : 'pip', symbol);
        node.title = label || `${symbol}能量`;
        node.style.setProperty('--element', color);
        return node;
    }

    function cardColor(card) {
        const firstType = (card.types && card.types[0]) || (card.energy_types && card.energy_types[0]) || card.element_type || '';
        if (ELEMENTS[firstType]) return ELEMENTS[firstType][1];
        const st = String(card.supertype || card.card_type || '').toLowerCase();
        const sub = String(card.trainer_type || card.subtype_label || card.sub_type || '');
        if (st.includes('trainer') || sub.includes('訓練')) {
            if (sub.includes('Supporter') || sub.includes('支援')) return '#ff8b78';
            if (sub.includes('Stadium') || sub.includes('競技')) return '#4fd9a8';
            if (sub.includes('Tool') || sub.includes('道具')) return '#c292ff';
            return '#69b4ff';
        }
        if (st.includes('energy') || sub.includes('能量')) return '#fbc53b';
        return '#8ca3bd';
    }

    // Visual identity only: the API and rules engine own the actual attributes.
    function landscape(card, type, isBasicEnergy) {
        if (isBasicEnergy || card.supertype === 'energy') return 'energy';
        if (card.supertype === 'trainer' || card.trainer_type) return 'trainer';
        if (type === 'Water' && /冰|雪|霜|酋雷姆|帕路奇亞/.test(card.name)) return 'ice';
        return ({ Fire: 'fire', Grass: 'grass', Water: 'water', Lightning: 'storm',
            Darkness: 'dark', Psychic: 'psychic', Fighting: 'fire', Metal: 'ice',
            Fairy: 'psychic', Dragon: 'storm' })[type] || 'sky';
    }

    function cardLabel(card) {
        const kind = card.subtype_label || card.sub_type || {
            trainer: '訓練家',
            pokemon: '寶可夢',
            energy: '能量',
        }[card.supertype] || '卡牌';
        return card.hp ? `${kind} · HP ${card.hp}` : kind;
    }

    function buildCardFallback(card) {
        const color = cardColor(card);
        const firstType = (card.types && card.types[0]) || (card.energy_types && card.energy_types[0]) || card.element_type || '';
        const isBasicEnergy = Boolean(card.is_basic_energy)
            || String(card.subtype_label || card.sub_type || '').includes('基本能量')
            || (String(card.supertype || '').toLowerCase() === 'energy' && String(card.name || '').startsWith('基本'));

        const fb = el('div', isBasicEnergy ? 'ptcg-card-fallback energy-face' : 'ptcg-card-fallback');
        fb.style.setProperty('--el-color', color);
        const art = svgUse(`pa-${landscape(card, firstType, isBasicEnergy)}`);
        art.classList.add('pa-art');
        fb.append(art);

        if (isBasicEnergy) {
            const [sym] = ELEMENTS[firstType] || ELEMENTS.Special;
            fb.append(
                el('div', 'energy-orb-lg', sym),
                el('div', 'energy-face-title', card.name || `${sym}能量`)
            );
            return fb;
        }

        const head = el('div', 'fb-head');
        head.append(el('span', 'fb-name', card.name || '未知卡牌'));
        if (card.hp) head.append(el('span', 'fb-hp', `${card.hp}`));

        const foot = el('div', 'fb-foot');
        foot.append(el('span', 'fb-kind', card.subtype_label || card.sub_type || '卡牌'));
        const summary = card.attacks?.[0]
            ? `${card.attacks[0].name} ${card.attacks[0].damage_base || ''}${card.attacks[0].damage_modifier || ''}`.trim()
            : (card.abilities?.[0]?.name || card.effect_text || '');
        if (summary) foot.append(el('div', '', summary));

        fb.append(head, foot);
        return fb;
    }

    function renderCardFace(card, { eager = false, compact = false } = {}) {
        const wrap = el('div', compact ? 'ptcg-card compact' : 'ptcg-card');
        const fallback = buildCardFallback(card);
        wrap.append(fallback);

        wrap.classList.toggle('foil', Boolean(card.rule_boxes?.length || card.ace_spec));
        const localUrl = artSources.local === false ? '' : card.image_url || '';
        const remoteUrl = artSources.remote === false ? '' : card.remote_image_url || '';
        const firstSrc = localUrl || remoteUrl;

        if (firstSrc && !card.is_synthetic) {
            const img = el('img', 'ptcg-card-img');
            img.alt = card.name || '寶可夢卡牌';
            img.decoding = 'async';
            if (!eager) img.loading = 'lazy';
            img.hidden = true;
            img.addEventListener('load', () => {
                fallback.hidden = true;
                img.hidden = false;
            });
            img.addEventListener('error', () => {
                if (remoteUrl && img.src !== remoteUrl && !img.dataset.remoteTried) {
                    img.dataset.remoteTried = '1';
                    img.src = remoteUrl;
                } else {
                    img.hidden = true;
                    fallback.hidden = false;
                }
            });
            img.src = firstSrc;
            wrap.append(img);
        }
        return wrap;
    }

    function recordSeenCard(card) {
        if (!card || !card.name) return;
        const prev = seenCardsByName.get(card.name);
        if (!prev || (!prev.attacks?.length && card.attacks?.length) || (!prev.image_url && card.image_url)) {
            seenCardsByName.set(card.name, card);
        }
    }

    function indexVisibleCards(view) {
        if (!view) return;
        if (view.stadium) recordSeenCard(view.stadium);
        for (const p of Object.values(view.players || {})) {
            for (const c of (p.hand || [])) recordSeenCard(c);
            for (const c of (p.discard || [])) recordSeenCard(c);
            const board = [p.active, ...(p.bench || [])].filter(Boolean);
            for (const mon of board) {
                recordSeenCard(mon.card);
                for (const c of (mon.evolution_stack || [])) recordSeenCard(c);
                for (const c of (mon.attached_energy || [])) recordSeenCard(c);
                for (const c of (mon.attached_tools || [])) recordSeenCard(c);
            }
        }
    }

    // Lobby Setup & 4-Source Deck Picker ---------------------------------------
    const currentMode = () => document.querySelector('[name=mode]:checked').value;

    function updateRoles() {
        const m = currentMode();
        $('role1').textContent = m === 'bot_vs_bot' ? '電腦 1' : '玩家 1';
        $('role2').textContent = m === 'hotseat' ? '玩家 2' : (m === 'solo_practice' ? '訓練假人' : '電腦 2');
    }

    document.querySelector('.modes').addEventListener('change', updateRoles);

    function allCloudDecks() {
        const list = [];
        for (const d of (workspaceInfo.decks || [])) {
            list.push({ ...d, cloudKey: `${d.source}:${d.id}` });
        }
        for (const d of (publicDecks || [])) {
            const key = `${d.source}:${d.id}`;
            if (!list.some((x) => x.cloudKey === key)) {
                list.push({ ...d, cloudKey: key });
            }
        }
        return list;
    }

    function inspectDeckList(title, cards) {
        const grid = el('div', 'deck-view-grid');
        for (const card of (cards || [])) {
            const item = el('div', 'deck-view-item');
            item.append(renderCardFace(card));
            item.append(el('span', 'deck-qty-badge', `×${card.count || 1}`));
            item.append(el('span', 'grid-card-label', card.name || card.card_id || '卡牌'));
            grid.append(item);
        }
        const total = (cards || []).reduce((acc, c) => acc + (Number(c.count) || 1), 0);
        openModal(`${title} · 共 ${total} 張`, grid);
    }

    function seatSummaryText(n) {
        const st = seatState[n];
        if (st.source === 'builder') {
            return bridgeDeck ? `組牌器 · ${bridgeDeck.title} (${bridgeDeck.cardCount}張)` : '尚未帶入牌組';
        }
        if (st.source === 'workspace') {
            const found = allCloudDecks().find((d) => d.cloudKey === st.cloudKey);
            return found ? `雲端 · ${found.name} (${found.card_count}張)` : '請選擇雲端牌組';
        }
        if (st.source === 'demo') {
            const d = demoDecks.find((x) => x.demo_id === st.demoId);
            return d ? `示範 · ${d.name} (${d.card_count}張)` : '載入中…';
        }
        return st.customText.trim() ? '自訂 · 已貼上牌表' : '請貼上 JSON / 文字';
    }

    function renderSeat(n) {
        const st = seatState[n];
        const tabs = $(`source-tabs-${n}`);
        for (const tab of tabs.querySelectorAll('.source-tab')) {
            const active = tab.dataset.source === st.source;
            tab.classList.toggle('active', active);
            tab.setAttribute('aria-selected', String(active));
            tab.classList.toggle('has-bridge', tab.dataset.source === 'builder' && Boolean(bridgeDeck));
        }
        $(`seat-summary-${n}`).textContent = seatSummaryText(n);

        const body = $(`seat-body-${n}`);
        body.replaceChildren();

        if (st.source === 'builder') {
            if (!bridgeDeck) {
                const box = el('div', 'cloud-empty-box');
                box.append(
                    icon('local_fire_department'),
                    el('strong', '', '尚未偵測到剛從組牌器帶入的牌組'),
                    el('p', 'hint', '在組牌器頂部點擊「用此牌組對戰」，就會自動帶入這裡並預選為 P1 牌組！')
                );
                const go = el('a', 'btn sm primary', '前往組牌器選牌');
                go.href = '/';
                box.append(go);
                body.append(box);
                return;
            }
            const box = el('div', 'bridge-deck-box');
            const top = el('div', 'bridge-deck-top');
            const coverWrap = el('div', 'deck-choice-cover');
            const coverCard = bridgeDeck.previewCards?.[0] || bridgeDeck.cards[0] || { name: bridgeDeck.title };
            coverWrap.append(renderCardFace({
                ...coverCard,
                image_url: bridgeDeck.coverImageUrl || coverCard.image_url || '',
            }));

            const info = el('div', 'bridge-deck-info');
            info.append(el('strong', '', bridgeDeck.title || '組牌器牌組'));
            const statusPill = el(
                'span',
                bridgeDeck.cardCount === 60 ? 'pill ok' : 'pill warn',
                bridgeDeck.cardCount === 60 ? '60 / 60 張 · 已就緒' : `${bridgeDeck.cardCount} / 60 張 · 需剛好 60 張`
            );
            const metaRow = el('div', 'row');
            metaRow.append(statusPill);
            if (bridgeDeck.exportedAt) {
                const dt = new Date(bridgeDeck.exportedAt);
                if (!Number.isNaN(dt.getTime())) {
                    metaRow.append(el('small', '', `帶入時間 ${dt.toLocaleTimeString('zh-TW', { hour12: false })}`));
                }
            }
            info.append(metaRow);

            const thumbs = el('div', 'mini-thumb-row');
            for (const c of (bridgeDeck.previewCards || []).slice(0, 4)) {
                const t = el('div', 'mini-thumb');
                t.title = `${c.name} ×${c.count}`;
                t.append(renderCardFace(c, { compact: true }));
                thumbs.append(t);
            }
            info.append(thumbs);
            top.append(coverWrap, info);

            const foot = el('div', 'row');
            foot.append(
                button('查看牌表', () => inspectDeckList(bridgeDeck.title, bridgeDeck.cards), 'btn sm'),
                button('重新整理帶入資料', () => {
                    bridgeDeck = readBridgeDeck();
                    renderBridgeBanner();
                    SEATS.forEach(renderSeat);
                }, 'btn sm quiet')
            );
            box.append(top, foot);
            body.append(box);
            return;
        }

        if (st.source === 'workspace') {
            const list = el('div', 'cloud-deck-list');
            const myDecks = workspaceInfo.decks || [];
            const pubList = publicDecks || [];

            if (!workspaceInfo.authenticated && !pubList.length) {
                const box = el('div', 'cloud-empty-box');
                box.append(
                    icon('lock'),
                    el('strong', '', '登入後即可直接存取我的組牌器雲端牌組'),
                    el('p', 'hint', '你在組牌器 Workspace 儲存的所有牌組都會自動同步顯示於此。')
                );
                const loginLink = el('a', 'btn sm primary', '前往組牌器登入');
                loginLink.href = '/';
                box.append(loginLink);
                body.append(box);
                return;
            }

            if (!workspaceInfo.authenticated) {
                const promptRow = el('div', 'row');
                promptRow.append(el('small', '', '未登入組牌器 · '));
                const loginLink = el('a', 'btn sm quiet', '前往登入載入我的 Workspace');
                loginLink.href = '/';
                promptRow.append(loginLink);
                body.append(promptRow);
            } else if (!myDecks.length) {
                body.append(el('p', 'hint', `已登入（${workspaceInfo.username}），但 Workspace 目前尚無已儲存牌組。`));
            }

            const renderDeckChoices = (items, label) => {
                if (!items.length) return;
                list.append(el('div', 'cloud-section-label', label));
                for (const d of items) {
                    const key = `${d.source}:${d.id}`;
                    const selected = st.cloudKey === key;
                    const cardBtn = button('', () => {
                        st.cloudKey = key;
                        renderSeat(n);
                    }, selected ? 'deck-choice-card selected' : 'deck-choice-card');

                    const cover = el('div', 'deck-choice-cover');
                    cover.append(renderCardFace({
                        name: d.preview_cards?.[0]?.name || d.name,
                        image_url: d.cover_image_url,
                        remote_image_url: d.cover_remote_image_url,
                        supertype: 'pokemon',
                    }));

                    const meta = el('div', 'deck-choice-meta');
                    const titleRow = el('div', 'deck-choice-title');
                    titleRow.append(
                        el('strong', '', d.name),
                        el('span', d.playable ? 'pill ok' : 'pill warn', `${d.card_count} 張`)
                    );
                    meta.append(titleRow);

                    const subText = d.playable
                        ? (d.source === 'workspace' ? 'Workspace 雲端牌組 · 可直接開戰' : (d.source === 'public_deck' ? '近期公開牌組 · 可直接開戰' : '已儲存牌組 · 可直接開戰'))
                        : (d.validation_note || '需符合 60 張且於離線卡池內');
                    meta.append(el('div', 'deck-choice-desc', subText));

                    const foot = el('div', 'deck-choice-foot');
                    const thumbs = el('div', 'mini-thumb-row');
                    for (const pc of (d.preview_cards || []).slice(0, 4)) {
                        const t = el('div', 'mini-thumb');
                        t.title = `${pc.name} ×${pc.count}`;
                        t.append(renderCardFace(pc, { compact: true }));
                        thumbs.append(t);
                    }
                    const viewBtn = button('牌表', (ev) => {
                        ev.stopPropagation();
                        inspectDeckList(d.name, d.cards);
                    }, 'btn sm quiet');
                    foot.append(thumbs, viewBtn);
                    meta.append(foot);

                    cardBtn.append(cover, meta);
                    list.append(cardBtn);
                }
            };

            renderDeckChoices(myDecks, `我的組牌器雲端牌組（${myDecks.length}）`);
            renderDeckChoices(pubList, `近期公開試玩牌組（${pubList.length}）`);
            body.append(list);
            return;
        }

        if (st.source === 'demo') {
            const grid = el('div', 'demo-deck-grid');
            for (const d of demoDecks) {
                const selected = st.demoId === d.demo_id;
                const cardBtn = button('', () => {
                    st.demoId = d.demo_id;
                    renderSeat(n);
                }, selected ? 'deck-choice-card selected' : 'deck-choice-card');

                const cover = el('div', 'deck-choice-cover');
                cover.append(renderCardFace({
                    name: d.name,
                    image_url: d.cover_image_url,
                    remote_image_url: d.cover_remote_image_url,
                    supertype: 'pokemon',
                    types: d.demo_id === 'fire' ? ['Fire'] : ['Water'],
                }));

                const meta = el('div', 'deck-choice-meta');
                const titleRow = el('div', 'deck-choice-title');
                titleRow.append(el('strong', '', d.name), el('span', 'pill ok', `${d.card_count} 張`));
                meta.append(titleRow);
                if (d.description) meta.append(el('div', 'deck-choice-desc', d.description));

                const foot = el('div', 'deck-choice-foot');
                const thumbs = el('div', 'mini-thumb-row');
                for (const kc of (d.key_cards || []).slice(0, 4)) {
                    const t = el('div', 'mini-thumb');
                    t.title = `${kc.name} ×${kc.count}`;
                    t.append(renderCardFace(kc, { compact: true }));
                    thumbs.append(t);
                }
                const listBtn = button('查看牌表', (ev) => {
                    ev.stopPropagation();
                    inspectDeckList(d.name, d.cards);
                }, 'btn sm quiet');
                foot.append(thumbs, listBtn);
                meta.append(foot);

                cardBtn.append(cover, meta);
                grid.append(cardBtn);
            }
            if (!demoDecks.length) grid.append(el('p', 'hint', '正在載入官方示範牌組…'));
            body.append(grid);
            return;
        }

        // Custom JSON / text + share code
        const pane = el('div', 'custom-pane');
        const textarea = el('textarea');
        textarea.id = `custom${n}`;
        textarea.spellcheck = false;
        textarea.placeholder = '貼上純文字牌表（例：小火龍 4張\\n基本火能量 56張）或 JSON 陣列…';
        textarea.value = st.customText;
        textarea.addEventListener('input', () => {
            st.customText = textarea.value;
            $(`seat-summary-${n}`).textContent = seatSummaryText(n);
        });

        const shareRow = el('div', 'share-row');
        const codeInput = el('input');
        codeInput.type = 'text';
        codeInput.placeholder = '輸入 6 位分享碼或 /card/XXXXXX 連結';
        codeInput.value = st.shareCode;
        codeInput.addEventListener('input', () => { st.shareCode = codeInput.value; });

        const loadBtn = button('載入分享碼', () => run(async () => {
            const id = codeInput.value.trim().match(/(?:^|\/card\/)([A-Za-z0-9]{6})\/?(?:[?#].*)?$/)?.[1];
            if (!id) throw new Error('請輸入 6 位分享碼或組牌器的分享連結。');
            const result = await request(`/api/deck/${id.toUpperCase()}`);
            if (!Array.isArray(result.deck)) throw new Error('未能載入組牌器牌組。');
            st.customText = JSON.stringify(result.deck, null, 2);
            textarea.value = st.customText;
            $(`seat-summary-${n}`).textContent = seatSummaryText(n);
        }), 'btn sm');

        shareRow.append(codeInput, loadBtn);
        pane.append(textarea, shareRow, el('p', 'hint', '每副牌組需剛好 60 張卡（含至少 1 隻基礎寶可夢），支援繁中卡名、編號與 JSON。'));
        body.append(pane);
    }

    function renderBridgeBanner() {
        const banner = $('bridge-banner');
        if (!bridgeDeck) {
            banner.hidden = true;
            banner.replaceChildren();
            return;
        }
        banner.hidden = false;
        const msg = el('span', 'row');
        msg.append(icon('local_fire_department'), `已偵測到組牌器傳來的牌組「${bridgeDeck.title}」（${bridgeDeck.cardCount} 張）`);
        const controls = el('div', 'row');
        controls.append(
            button('套用至 P1', () => {
                seatState[1].source = 'builder';
                renderSeat(1);
            }, 'btn sm primary'),
            button('套用至 P2', () => {
                seatState[2].source = 'builder';
                renderSeat(2);
            }, 'btn sm'),
            button('清除暫存', () => {
                try { window.localStorage.removeItem(BRIDGE_KEY); } catch { /* ignore */ }
                bridgeDeck = null;
                if (seatState[1].source === 'builder') seatState[1].source = 'demo';
                if (seatState[2].source === 'builder') seatState[2].source = 'demo';
                renderBridgeBanner();
                SEATS.forEach(renderSeat);
            }, 'btn sm quiet')
        );
        banner.replaceChildren(msg, controls);
    }

    for (const tab of document.querySelectorAll('.source-tab')) {
        tab.addEventListener('click', () => {
            const seat = Number(tab.dataset.seat);
            seatState[seat].source = tab.dataset.source;
            if (tab.dataset.source === 'workspace' && !seatState[seat].cloudKey) {
                const first = allCloudDecks()[0];
                if (first) seatState[seat].cloudKey = first.cloudKey;
            }
            renderSeat(seat);
        });
    }

    function buildDeckSpec(n) {
        const st = seatState[n];
        if (st.source === 'demo') {
            return { demo_id: st.demoId || demoDecks[n - 1]?.demo_id || 'fire' };
        }
        if (st.source === 'builder') {
            if (!bridgeDeck || !Array.isArray(bridgeDeck.cards) || !bridgeDeck.cards.length) {
                throw new Error(`P${n} 尚未帶入組牌器牌組，請在組牌器點「用此牌組對戰」或改選其他來源。`);
            }
            return { cards: bridgeDeck.cards };
        }
        if (st.source === 'workspace') {
            const chosen = allCloudDecks().find((d) => d.cloudKey === st.cloudKey);
            if (!chosen) throw new Error(`請為 P${n} 選擇一副雲端牌組，或改選示範牌組。`);
            return { cards: chosen.cards };
        }
        const text = st.customText.trim();
        if (!text) throw new Error(`請先在 P${n} 貼上牌組文字或 JSON。`);
        if (!/^[\[{]/.test(text)) return { deck_text: text };
        let parsed;
        try { parsed = JSON.parse(text); } catch { throw new Error(`P${n} 的 JSON 格式不正確。`); }
        const cards = Array.isArray(parsed) ? parsed : (parsed.cards ?? parsed.deck);
        if (!Array.isArray(cards)) throw new Error(`P${n} 需要卡牌陣列或包含 cards 的物件。`);
        return { cards };
    }

    async function startNewMatch({ freshSeed = false } = {}) {
        stopAllAi();
        const m = currentMode();
        const autoStep = (m === 'pve' || m === 'solo_practice') && aiSpeed === 'instant';
        const data = {
            mode: m,
            deck1: buildDeckSpec(1),
            deck2: buildDeckSpec(2),
            first_player: $('first-player').value,
            auto_step_bot: autoStep,
        };
        const seedInput = $('seed');
        if (!freshSeed && (seedInput.value || seedInput.validity.badInput)) {
            if (!Number.isSafeInteger(seedInput.valueAsNumber)) {
                throw new Error('請輸入有效的整數種子。');
            }
            data.seed = seedInput.valueAsNumber;
        }
        const result = await request(`${API}/matches`, data);
        selectedHandCardId = null;
        lastRenderedTurnKey = '';
        render(result, { animateEvents: result.events });
        window.scrollTo(0, 0);
        maybeStartPveAiLoop();
    }

    $('start').onclick = () => run(() => startNewMatch());
    $('redeal-btn').onclick = () => run(() => startNewMatch({ freshSeed: true }));

    $('settings').onclick = () => {
        if (busy) return;
        cancelDrag?.();
        stopAllAi();
        closeDrawer();
        hidePeek();
        $('table').hidden = true;
        $('lobby').hidden = false;
        $('resume').hidden = !match;
        $('notice').hidden = true;
    };

    $('resume').onclick = () => {
        if (!match) return;
        $('lobby').hidden = true;
        $('table').hidden = false;
        maybeStartPveAiLoop();
    };

    $('lobby-speed').addEventListener('change', (e) => saveSpeed(e.target.value));
    for (const btn of document.querySelectorAll('.speed-btn')) {
        btn.addEventListener('click', () => {
            saveSpeed(btn.dataset.speed);
            if (match && match.status.bot_pending && (match.mode === 'pve' || match.mode === 'solo_practice')) {
                maybeStartPveAiLoop();
            }
        });
    }

    // Card Inspector Panel ------------------------------------------------------
    function renderInspector(card, { mon = null, actions = [] } = {}) {
        const pane = $('inspector-content');
        pane.replaceChildren();
        $('inspector-pane').scrollTop = 0;
        if (!card) {
            pane.append(el('p', 'hint', '點選場上卡牌即可檢視詳情。'));
            return;
        }
        const box = el('div', 'inspector-content');
        const artWrap = el('div', 'inspector-art-wrap');
        artWrap.append(renderCardFace(card, { eager: true }));
        box.append(artWrap);

        const header = el('div', 'inspector-header');
        const titleRow = el('div', 'inspector-title-row');
        const titleLeft = el('div', 'row');
        if (card.types?.[0]) titleLeft.append(pip(card.types[0], `${ELEMENTS[card.types[0]]?.[0] || ''}屬性`, 'lg'));
        titleLeft.append(el('h3', '', card.name || '未知卡牌'));
        titleRow.append(titleLeft);
        if (card.hp) {
            const hpLabel = mon ? `HP ${mon.remaining_hp}/${card.hp}` : `HP ${card.hp}`;
            titleRow.append(el('span', 'inspector-hp', hpLabel));
        }
        header.append(titleRow);

        const metaRow = el('div', 'inspector-meta-row');
        metaRow.append(el('span', 'tag', card.subtype_label || card.supertype || '卡牌'));
        if (card.evolves_from_name) metaRow.append(el('span', '', `進化自：${card.evolves_from_name}`));
        if (card.set_code || card.set_number) {
            metaRow.append(el('span', '', `${card.set_code || ''} ${card.set_number || ''}`.trim()));
        }
        if (card.regulation_mark) metaRow.append(el('span', 'pill', `賽標 ${card.regulation_mark}`));
        header.append(metaRow);
        box.append(header);

        if (card.supertype === 'pokemon') {
            const stats = el('div', 'inspector-stats-grid');
            const weakCell = el('div', 'stat-cell');
            weakCell.append(el('span', '', '弱點'));
            const wVal = el('strong');
            if (card.weaknesses?.length) {
                for (const w of card.weaknesses) {
                    wVal.append(pip(w.type), w.value || '×2');
                }
            } else wVal.textContent = '無';
            weakCell.append(wVal);

            const resCell = el('div', 'stat-cell');
            resCell.append(el('span', '', '抵抗力'));
            const rVal = el('strong');
            if (card.resistances?.length) {
                for (const r of card.resistances) {
                    rVal.append(pip(r.type), r.value || '-30');
                }
            } else rVal.textContent = '無';
            resCell.append(rVal);

            const retCell = el('div', 'stat-cell');
            retCell.append(el('span', '', '撤退費用'));
            const rc = mon && mon.effective_retreat_cost !== undefined ? mon.effective_retreat_cost : (card.retreat_cost || 0);
            const rcVal = el('strong');
            if (rc > 0) {
                for (let i = 0; i < rc; i++) rcVal.append(pip('Colorless'));
            } else rcVal.textContent = '0（免費）';
            retCell.append(rcVal);

            stats.append(weakCell, resCell, retCell);
            box.append(stats);
        }

        if (mon) {
            const bState = el('div', 'inspector-board-state');
            bState.append(el('strong', '', `場上狀態 · 傷害指示物 ${mon.damage_counters} 個（已受 ${mon.total_damage} 傷害）`));
            if (mon.attached_energy?.length) {
                const eRow = el('div', 'row');
                eRow.append(el('small', '', '能量：'));
                for (const e of mon.attached_energy) eRow.append(pip(e.types?.[0], e.name));
                bState.append(eRow);
            }
            if (mon.attached_tools?.length) {
                bState.append(el('small', '', `道具：${mon.attached_tools.map((t) => t.name).join('、')}`));
            }
            if (mon.special_conditions?.length) {
                bState.append(el('small', '', `特殊狀態：${mon.special_conditions.map((c) => CONDITIONS[c.toLowerCase()] || c).join('、')}`));
            }
            if (mon.evolution_stack?.length > 1) {
                bState.append(el('small', '', `進化鏈：${mon.evolution_stack.map((c) => c.name).join(' → ')}`));
            }
            box.append(bState);
        }

        for (const ability of (card.abilities || [])) {
            const blk = el('div', 'inspector-block ability-block');
            const head = el('div', 'inspector-block-head');
            head.append(el('span', '', `特性 · ${ability.name}`));
            blk.append(head);
            if (ability.effect) blk.append(el('p', '', ability.effect));
            box.append(blk);
        }

        for (let idx = 0; idx < (card.attacks || []).length; idx++) {
            const atk = card.attacks[idx];
            const blk = el('div', 'inspector-block attack-block');
            const head = el('div', 'inspector-block-head');
            const left = el('span', 'cost');
            const preview = atk.damage_preview;
            for (const t of (atk.energy_cost || [])) {
                left.append(pip(t, undefined, preview && !preview.energy_ready ? 'dim' : ''));
            }
            left.append(el('span', '', atk.name));
            const rawDmg = atk.damage_base ? `${atk.damage_base}${atk.damage_modifier || ''}` : (atk.damage_modifier || '—');
            head.append(left, el('span', '', rawDmg));
            blk.append(head);

            if (preview) {
                const dp = el('div', preview.will_ko ? 'damage-preview-box ko-box' : 'damage-preview-box');
                const headline = el('div', 'dp-headline');
                if (preview.estimated_damage > 0) {
                    const estText = preview.is_variable
                        ? `預估 ${preview.estimated_damage}+ 傷害`
                        : `預估傷害 ${preview.estimated_damage}`;
                    headline.append(el('span', '', estText));
                } else {
                    headline.append(el('span', '', preview.is_variable ? '動態傷害（視效果決定）' : '效果招式（0 傷害）'));
                }
                if (preview.weakness_applied) headline.append(el('span', 'weak-tag', `弱點 ${preview.weakness_applied}`));
                if (preview.resistance_applied) headline.append(el('span', 'res-tag', `抗性 ${preview.resistance_applied}`));
                if (preview.will_ko) headline.append(el('span', 'ko-tag', '可一擊擊倒！'));
                headline.append(el(
                    'span',
                    preview.energy_ready ? 'pill ok' : 'pill bad',
                    preview.energy_ready ? '能量就緒' : '能量不足'
                ));
                dp.append(headline);
                if (preview.modifier_text) dp.append(el('div', 'dp-sub', preview.modifier_text));
                blk.append(dp);
            }
            if (atk.effect) blk.append(el('p', '', atk.effect));
            box.append(blk);
        }

        if (card.effect_text) {
            const blk = el('div', 'inspector-block');
            blk.append(el('div', 'inspector-block-head', '卡牌效果'), el('p', '', card.effect_text));
            box.append(blk);
        }
        if (card.rule_text) {
            box.append(el('small', '', card.rule_text));
        }

        if (actions.length) {
            const actWrap = el('div', 'inspector-actions');
            for (const act of actions) {
                actWrap.append(buildActionButton(act));
            }
            box.append(actWrap);
        }

        $('inspector-content').replaceChildren(box);
    }

    // A hover preview is visual only, never a second set of stale action buttons.
    let peekTimer;
    function hidePeek() {
        clearTimeout(peekTimer);
        $('peek').hidden = true;
        $('peek').replaceChildren();
    }

    function bindPeek(node, card) {
        node.addEventListener('pointerenter', event => {
            if (event.pointerType !== 'mouse' || !matchMedia('(min-width: 961px)').matches) return;
            hidePeek();
            peekTimer = setTimeout(() => {
                if (!node.isConnected || dock.open || $('modal').open || selectedHandCardId) return;
                const preview = $('peek');
                preview.classList.toggle('peek-left', event.clientX > window.innerWidth / 2);
                preview.replaceChildren(renderCardFace(card, { eager: true }), el('strong', '', card.name));
                const text = card.effect_text || card.abilities?.[0]?.effect || card.attacks?.[0]?.effect;
                if (text) preview.append(el('p', '', text));
                preview.hidden = false;
            }, 320);
        });
        node.addEventListener('pointerleave', hidePeek);
        node.addEventListener('pointerdown', hidePeek);
    }
    window.addEventListener('blur', hidePeek);

    function inspect(card, mon = null, actions = []) {
        renderInspector(card, { mon, actions });
        openDrawer('inspector');
    }

    // Bind details and legal commands to this response only. An outgoing active
    // can be null after a KO, or replaced by an entirely different attacker.
    function renderDefaultInspector() {
        const own = match.view.players[match.viewer_player_id];
        const target = own?.active || Object.values(match.view.players).find(p => p.active)?.active;
        renderInspector(target?.card, {
            mon: target,
            actions: own?.active ? pokemonActions(own.active, own.player_id, true) : [],
        });
    }

    // Target Lookup & Direct Manipulation Helpers ------------------------------
    function targetsMap() {
        const result = new Map();
        if (!match) return result;
        for (const player of Object.values(match.view.players)) {
            [player.active, ...player.bench].forEach((mon, i) => {
                if (!mon) return;
                const location = `${player.player_id} · ${i ? `備戰 ${i}` : '戰鬥區'}`;
                result.set(mon.instance_id, { mon, player, location, isActive: i === 0 });
                for (const energy of mon.attached_energy) {
                    result.set(energy.instance_id, { energy, mon, location: `${location} · ${mon.card.name}` });
                }
            });
        }
        return result;
    }

    function pokemonActions(mon, playerId, isActive) {
        if (!match) return [];
        return match.legal_actions.filter((a) => (
            a.pokemon_id === mon.instance_id
            || (isActive && playerId === match.viewer_player_id && ['DECLARE_ATTACK', 'RETREAT', 'RETURN_DOLL'].includes(a.type))
        ));
    }

    function selectedHandActions() {
        if (!match || !selectedHandCardId) return [];
        return match.legal_actions.filter((a) => a.card_id === selectedHandCardId);
    }

    // A drag is only a shortcut for clicking a highlighted button. Never infer
    // legality from card type, resolve an action by coordinates, or submit twice.
    let cancelDrag = null;
    function beginDrag(event, card) {
        if (busy || cancelDrag || !event.isPrimary || event.button !== 0) return;
        const { pointerId, clientX, clientY } = event;
        const origin = event.currentTarget;
        const hand = $('hand');
        const handlers = new AbortController();
        const opts = { signal: handlers.signal };
        let ghost, over;
        const hit = e => document.elementFromPoint(e.clientX, e.clientY)?.closest('#player button.target-eligible');
        function finish(e) {
            if (e && pointerId !== e.pointerId) return;
            handlers.abort();
            cancelDrag = null;
            if (!ghost) return; // Normal tap: the original button handles it.
            if (hand.hasPointerCapture(pointerId)) hand.releasePointerCapture(pointerId);
            document.body.classList.remove('is-dragging');
            over?.classList.remove('drop-hover');
            ghost.remove();
            const target = e?.type === 'pointerup' && hit(e);
            if (target && selectedHandCardId === card.instance_id) target.click();
            else clearSelection();
        }
        function move(e) {
            if (pointerId !== e.pointerId) return;
            if (!ghost) {
                if (Math.hypot(e.clientX - clientX, e.clientY - clientY) < 9) return;
                if (!origin.isConnected || busy || !e.buttons) return finish();
                // Capture on the persistent tray before renderBoard replaces the hand.
                hand.setPointerCapture(pointerId);
                ghost = el('div', 'lifted-card');
                ghost.setAttribute('aria-hidden', 'true');
                ghost.append(renderCardFace(card, { eager: true }));
                document.body.append(ghost);
                document.body.classList.add('is-dragging');
                selectedHandCardId = card.instance_id;
                renderBoard();
            }
            ghost.style.translate = `${e.clientX}px ${e.clientY}px`;
            const next = hit(e);
            if (over !== next) {
                over?.classList.remove('drop-hover');
                next?.classList.add('drop-hover');
                over = next;
            }
        }
        cancelDrag = () => finish();
        document.addEventListener('pointermove', move, opts);
        document.addEventListener('pointerup', finish, opts);
        document.addEventListener('pointercancel', finish, opts);
        document.addEventListener('keydown', e => { if (e.key === 'Escape') finish(); }, opts);
        hand.addEventListener('lostpointercapture', e => { if (e.target === hand) finish(e); }, opts);
        window.addEventListener('blur', cancelDrag, opts);
    }

    function clearSelection() {
        if (!selectedHandCardId) return;
        selectedHandCardId = null;
        renderBoard();
    }

    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && !cancelDrag && selectedHandCardId && !$('modal').open && !dock.open) {
            clearSelection();
        }
    });

    // Tabletop Rendering --------------------------------------------------------
    function renderPokemonSlot(mon, player, benchIndex, eligibleByTarget, canPlaceBasicHere) {
        const isActive = benchIndex === 0;
        const posLabel = isActive ? '戰鬥區' : `備戰 ${benchIndex}`;
        const slotCls = `poke-slot ${isActive ? 'active-slot' : 'bench-slot'}`;

        if (!mon) {
            if (canPlaceBasicHere) {
                const slot = button('', () => {
                    const playAction = selectedHandActions().find((a) => a.type === 'PLAY_BASIC');
                    if (playAction) sendCommand(playAction);
                }, `${slotCls} empty-slot target-eligible`);
                slot.append(el('span', 'target-hint-pill', '點此上場'), el('span', '', posLabel));
                return slot;
            }
            const empty = el('div', `${slotCls} empty-slot`);
            if (isActive) {
                empty.dataset.playerId = player.player_id;
                empty.dataset.zone = 'active';
            }
            empty.append(el('span', '', posLabel));
            return empty;
        }

        const { card } = mon;
        const targetAction = eligibleByTarget.get(mon.instance_id) || null;
        const ownActions = pokemonActions(mon, player.player_id, isActive);
        const cls = `${slotCls}${mon.evolution_stack.length > 1 ? ' has-evo' : ''}${targetAction ? ' target-eligible' : ''}`;

        const slot = button('', () => {
            if (targetAction) {
                sendCommand(targetAction);
                return;
            }
            inspect(card, mon, ownActions);
        }, cls);
        slot.title = `${card.name} · HP ${mon.remaining_hp}/${card.hp}`;
        slot.dataset.instanceId = mon.instance_id;
        slot.dataset.playerId = player.player_id;
        slot.dataset.zone = isActive ? 'active' : 'bench';

        bindPeek(slot, card);

        const frame = el('div', 'poke-card-frame');
        frame.append(renderCardFace(card));

        // Top HP overlay
        const hpOverlay = el('div', 'hp-overlay');
        const maxHp = card.hp || 1;
        const pct = Math.max(0, Math.min(100, Math.round((mon.remaining_hp / maxHp) * 100)));
        const hpRow = el('div', 'hp-row');
        hpOverlay.title = `HP ${mon.remaining_hp}/${card.hp}`;
        hpRow.append(el('span', '', `HP ${mon.remaining_hp}`), el('span', '', `/${card.hp}`));
        const track = el('div', 'hp-bar-track');
        const fill = el('div', `hp-bar-fill${pct <= 28 ? ' low' : pct <= 55 ? ' mid' : ''}`);
        fill.style.width = `${pct}%`;
        track.append(fill);
        hpOverlay.append(hpRow, track);
        frame.append(hpOverlay);

        // Red Damage Counter Badge
        if (mon.total_damage > 0) {
            const dmg = el('span', 'dmg-counter-badge', `-${mon.total_damage}`);
            dmg.title = `傷害指示物 ${mon.damage_counters} 個（共 ${mon.total_damage} 點傷害）`;
            frame.append(dmg);
        }

        // Tools & Special Conditions
        if (mon.attached_tools?.length || mon.special_conditions?.length) {
            const pills = el('div', 'status-pills');
            for (const tool of (mon.attached_tools || [])) {
                pills.append(el('span', 'status-chip tool-chip', `道具 ${tool.name}`));
            }
            for (const cond of (mon.special_conditions || [])) {
                const key = cond.toLowerCase();
                pills.append(el('span', `status-chip cond-${key}`, CONDITIONS[key] || cond));
            }
            frame.append(pills);
        }

        // Attached Energy Orbs
        if (mon.attached_energy?.length) {
            const strip = el('div', 'energy-strip');
            const energyCards = mon.attached_energy;
            const limit = isActive ? 5 : 3;
            for (const energy of energyCards.slice(0, limit)) {
                strip.append(pip(energy.types?.[0], energy.name));
            }
            if (energyCards.length > limit) strip.append(el('span', 'extra-energy', `+${energyCards.length - limit}`));
            strip.title = energyCards.map(c => c.name).join('、');
            frame.append(strip);
        }

        if (targetAction) {
            const label = targetAction.type === 'ATTACH_ENERGY'
                ? '點此貼能'
                : targetAction.type === 'EVOLVE'
                    ? '點此進化'
                    : targetAction.type === 'RESPOND_PROMPT' ? '換上場' : '點此裝備';
            frame.append(el('span', 'target-hint-pill', label));
        }

        slot.append(frame, el('span', 'poke-name-tag', card.name));
        return slot;
    }

    function inspectDiscard(player) {
        const list = el('div', 'card-grid-options');
        const cards = [...player.discard].reverse();
        for (const card of cards) {
            const opt = button('', () => {
                closeModal();
                inspect(card);
            }, 'grid-card-opt');
            opt.append(renderCardFace(card), el('span', 'grid-card-label', card.name));
            opt.addEventListener('mouseenter', () => {
                $('modal-preview').textContent = `${card.name} · ${cardLabel(card)}${card.effect_text ? ` — ${card.effect_text}` : ''}`;
                $('modal-preview').hidden = false;
            });
            list.append(opt);
        }
        if (!cards.length) list.append(el('p', 'hint', '棄牌區目前沒有任何卡牌。'));
        openModal(`${player.name} · 棄牌區（${cards.length} 張）`, list);
    }

    // Only bypass the prompt dialog when every legal choice is a visible own
    // bench slot. Optional switches, multi-choice and hidden prompts keep it.
    function boardPromotion() {
        const action = match.legal_actions.find(a => a.type === 'RESPOND_PROMPT');
        const player = match.view.players[match.viewer_player_id];
        if (action?.prompt_type !== 'CHOOSE_PROMOTION' || !player || player.active ||
            action.player_id !== player.player_id || action.allow_pass || action.min_select !== 1 ||
            action.max_select !== 1 || !action.options.length ||
            !action.options.every(o => player.bench.some(m => m.instance_id === o.id))) return null;
        return action;
    }

    function renderField(container, player, isOwnSide) {
        const isCurrentTurn = (match.status.waiting_for || match.view.active_player) === player.player_id && match.view.phase !== 'GAME_OVER';

        // Player HUD strip
        const hud = el('div', 'player-hud');
        const ident = el('div', 'player-identity');
        if (isCurrentTurn) ident.append(el('span', 'active-turn-dot'));
        ident.append(el('strong', '', `${player.player_id} · ${player.name}`));

        const flags = el('div', 'turn-flags');
        flags.append(
            el('span', player.energy_attached_this_turn ? 'flag-chip used' : 'flag-chip', '手貼能量'),
            el('span', player.supporter_played_this_turn ? 'flag-chip used' : 'flag-chip', '支援者'),
            el('span', player.retreated_this_turn ? 'flag-chip used' : 'flag-chip', '撤退')
        );
        ident.append(flags);
        hud.append(ident);

        if (!player.hand) {
            const fan = el('div', 'opp-hand-fan');
            fan.append(el('span', '', `對手手牌 ${player.hand_count} 張`));
            const cardsWrap = el('div', 'opp-hand-cards');
            const showCount = Math.min(player.hand_count, 9);
            for (let i = 0; i < showCount; i++) cardsWrap.append(cardBackNode());
            fan.append(cardsWrap);
            hud.append(fan);
        } else {
            const counters = el('small', '', `手牌 ${player.hand_count} 張`);
            counters.append(el('span', 'prizes-taken', ` · 已拿獎賞 ${player.prizes_taken} 張`));
            hud.append(counters);
        }

        // Prize rail
        const prizeZone = el('div', 'prize-zone');
        prizeZone.dataset.prizeOwner = player.player_id;
        prizeZone.append(el('span', 'zone-caption', `獎賞 ${player.prize_count}/6`));
        const prizeGrid = el('div', 'prize-grid');
        for (let i = 0; i < 6; i++) {
            if (i < player.prize_count) {
                prizeGrid.append(cardBackNode('prize-slot'));
            } else {
                prizeGrid.append(el('span', 'prize-slot taken'));
            }
        }
        prizeZone.append(prizeGrid);

        // Eligible targeting map for own side
        const eligibleByTarget = new Map();
        let canPlaceBasic = false;
        if (isOwnSide && selectedHandCardId) {
            for (const act of selectedHandActions()) {
                if (act.target_id) eligibleByTarget.set(act.target_id, act);
                if (act.type === 'PLAY_BASIC') canPlaceBasic = true;
            }
        }

        const promotion = isOwnSide && boardPromotion();
        if (promotion) {
            for (const { id } of promotion.options) {
                eligibleByTarget.set(id, { type: 'RESPOND_PROMPT', prompt_id: promotion.prompt_id, selection: [id] });
            }
        }

        // Active + Bench
        const coreLanes = el('div', 'core-lanes');
        const activeRow = el('div', 'active-row');
        activeRow.append(renderPokemonSlot(player.active, player, 0, eligibleByTarget, false));

        const benchRow = el('div', 'bench-row');
        benchRow.style.setProperty('--slots', player.max_bench_size);
        for (let i = 0; i < player.max_bench_size; i++) {
            const mon = player.bench[i] || null;
            const allowBasicSlot = canPlaceBasic && !mon && i === player.bench.length;
            benchRow.append(renderPokemonSlot(mon, player, i + 1, eligibleByTarget, allowBasicSlot));
        }
        coreLanes.append(activeRow, benchRow);

        // Deck + Discard
        const pileZone = el('div', 'pile-zone');

        const deckCol = el('div', 'pile-col');
        const deckStack = el('div', player.deck_count ? 'deck-stack has-cards' : 'deck-stack empty');
        deckStack.dataset.deckOwner = player.player_id;
        if (player.deck_count) {
            deckStack.append(cardBackNode());
            deckStack.append(el('span', 'pile-count-badge', String(player.deck_count)));
        } else {
            deckStack.textContent = '空';
        }
        deckCol.append(deckStack, el('span', 'zone-caption', `牌庫 ${player.deck_count}`));

        const discardCol = el('div', 'pile-col');
        const topDiscard = player.discard.length ? player.discard[player.discard.length - 1] : null;
        const discardBtn = button('', () => inspectDiscard(player), topDiscard ? 'discard-btn has-cards' : 'discard-btn');
        discardBtn.title = `點擊檢視 ${player.name} 的棄牌區`;
        if (topDiscard) {
            discardBtn.append(renderCardFace(topDiscard, { compact: true }));
            discardBtn.append(el('span', 'pile-count-badge', String(player.discard.length)));
            bindPeek(discardBtn, topDiscard);
        } else {
            discardBtn.textContent = '棄牌 0';
        }
        discardCol.append(discardBtn, el('span', 'zone-caption', `棄牌 ${player.discard.length}`));

        pileZone.append(deckCol, discardCol);

        const matZone = el('div', 'mat-zone');
        matZone.append(prizeZone, coreLanes, pileZone);

        if (isOwnSide) {
            container.replaceChildren(matZone, hud);
        } else {
            container.replaceChildren(hud, matZone);
        }
    }

    function renderTargetBanner(player) {
        const banner = $('target-banner');
        if (!selectedHandCardId || !player?.hand) {
            banner.hidden = true;
            banner.replaceChildren();
            return;
        }
        const card = player.hand.find((c) => c.instance_id === selectedHandCardId);
        const actions = selectedHandActions();
        if (!card || !actions.length) {
            selectedHandCardId = null;
            banner.hidden = true;
            banner.replaceChildren();
            return;
        }

        banner.hidden = false;
        const hasTargets = actions.some((a) => a.target_id);
        const isBasic = actions[0].type === 'PLAY_BASIC';
        const hintText = hasTargets
            ? `「${card.name}」· 點選發光目標`
            : isBasic
                ? `「${card.name}」· 選擇備戰格`
                : `使用「${card.name}」？`;

        const hintWrap = el('span', 'row');
        hintWrap.append(icon(hasTargets || isBasic ? 'target' : 'auto_awesome'), hintText);
        const controls = el('div', 'target-banner-actions');
        if (!hasTargets) {
            controls.append(button(
                isBasic ? '上場' : '使用',
                () => sendCommand(actions[0]),
                'btn sm emerald'
            ));
        }
        controls.append(button('詳情', () => inspect(card, null, actions), 'btn sm quiet'),
            button('取消', clearSelection, 'btn sm quiet'));
        banner.replaceChildren(hintWrap, controls);
    }

    function renderHand(player, drawn) {
        const container = $('hand');
        const oldTray = container.querySelector('.hand-tray');
        const oldScroll = { x: oldTray?.scrollLeft || 0, y: oldTray?.scrollTop || 0 };
        container.replaceChildren();
        if (!player?.hand) {
            container.hidden = true;
            return;
        }
        container.hidden = false;

        const header = el('div', 'hand-header');
        header.append(icon('style'), el('h2', '', `手牌 ${player.hand.length}`));
        const tray = el('div', 'hand-tray');
        const middle = (player.hand.length - 1) / 2;
        for (const [index, card] of player.hand.entries()) {
            const actions = match.legal_actions.filter((a) => a.card_id === card.instance_id);
            const playable = actions.length > 0;
            const selected = selectedHandCardId === card.instance_id;
            const cls = `hand-item${playable ? ' playable' : ''}${selected ? ' selected' : ''}`;

            const btn = button('', () => {
                if (!playable) {
                    inspect(card);
                    return;
                }
                const hasTargets = actions.some((a) => a.target_id);
                if (selected) {
                    if (!hasTargets) {
                        sendCommand(actions[0]);
                    } else {
                        clearSelection();
                    }
                    return;
                }
                selectedHandCardId = card.instance_id;
                renderBoard();
            }, cls);

            if (actions.some(a => a.target_id || a.type === 'PLAY_BASIC')) {
                btn.classList.add('movable');
                btn.addEventListener('pointerdown', e => beginDrag(e, card));
                btn.addEventListener('dragstart', e => e.preventDefault());
            }
            btn.dataset.instanceId = card.instance_id;
            btn.setAttribute('aria-pressed', String(selected));
            btn.classList.toggle('just-drawn', Boolean(drawn?.has(card.instance_id)));
            const offset = (index - middle) / Math.max(3, middle);
            btn.style.setProperty('--fan', offset);
            btn.style.setProperty('--arc', offset ** 2);
            bindPeek(btn, card);
            if (playable) {
                btn.append(el('span', 'hand-action-pill', SHORT_HAND_ACTION[actions[0].type] || '可用'));
            }
            btn.append(renderCardFace(card), el('span', 'hand-card-caption', card.name));
            tray.append(btn);
        }

        container.append(header, tray);
        tray.scrollLeft = oldScroll.x;
        tray.scrollTop = oldScroll.y;
    }

    function buildActionButton(action) {
        const kind = action.type;
        const player = match.view.players[match.viewer_player_id];
        const btn = button('', () => {
            if (kind === 'CONCEDE') {
                openModal(
                    '確認認輸？',
                    el('p', '', '認輸後對局會立即結束並判定對手獲勝。'),
                    button('取消', closeModal),
                    button('確認認輸', () => sendCommand(action), 'btn danger')
                );
            } else {
                sendCommand(action);
            }
        });

        if (kind === 'DECLARE_ATTACK') {
            const atk = player.active.card.attacks[action.attack_index];
            const preview = atk.damage_preview;
            btn.className = `attack-btn${preview?.will_ko ? ' ko-ready' : ''}`;
            const costSpan = el('span', 'cost');
            for (const t of (atk.energy_cost || [])) costSpan.append(pip(t));
            btn.append(costSpan, el('span', '', atk.name));
            if (preview) {
                const dmgText = preview.estimated_damage > 0
                    ? `${preview.estimated_damage}${preview.is_variable ? '+' : ''}`
                    : (atk.damage_base ? `${atk.damage_base}${atk.damage_modifier || ''}` : '效果');
                const pillNode = el('span', 'dmg-pill', dmgText);
                if (preview.weakness_applied) pillNode.append(el('span', 'weak-tag', preview.weakness_applied));
                if (preview.resistance_applied) pillNode.append(el('span', 'res-tag', preview.resistance_applied));
                btn.append(pillNode);
                if (preview.will_ko) btn.append(el('span', 'ko-tag', '一擊擊倒'));
                btn.title = `${atk.name}：${preview.modifier_text || `預估傷害 ${preview.estimated_damage}`}`;
            }
            bindPeek(btn, player.active.card);
            return btn;
        }

        if (action.target_id) {
            const target = targetsMap().get(action.target_id);
            btn.textContent = target
                ? `${COMMANDS[kind]} → ${target.location} · ${target.mon.card.name}（HP ${target.mon.remaining_hp}）`
                : COMMANDS[kind];
        } else if (kind === 'USE_ABILITY') {
            const target = targetsMap().get(action.pokemon_id);
            const aname = target?.mon?.card?.abilities?.[action.ability_index]?.name || '特性';
            btn.append(icon('flare'), `特性 · ${aname}（${target?.mon?.card?.name || ''}）`);
        } else if (kind === 'USE_STADIUM') {
            btn.append(icon('stadium'), `發動競技場 · ${match.view.stadium?.name || ''}`);
        } else if (kind === 'RETREAT') {
            const rc = player?.active?.effective_retreat_cost ?? player?.active?.card?.retreat_cost ?? 0;
            btn.append(icon('swap_horiz'), `撤退（費 ${rc}）`);
        } else if (kind === 'RETURN_DOLL') {
            btn.append(icon('undo'), '收回人偶');
        } else if (kind === 'PASS_TURN') {
            btn.append(icon('skip_next'), '結束回合');
            btn.classList.add('primary');
        } else if (kind === 'CONCEDE') {
            btn.append(icon('flag'), '認輸');
            btn.classList.add('danger');
            btn.setAttribute('aria-label', '認輸');
        } else {
            btn.textContent = COMMANDS[kind] || kind;
        }
        return btn;
    }

    function renderActionDock(player) {
        const dock = $('action-dock');
        dock.replaceChildren();
        const left = el('div', 'action-dock-group');
        const right = el('div', 'action-dock-right');

        const promptAction = match.legal_actions.find((a) => a.type === 'RESPOND_PROMPT');
        if (boardPromotion()) {
            const hint = el('strong', 'promote-hint');
            hint.append(icon('swap_vert'), '請點選發光的備戰寶可夢上場');
            left.append(hint, button('查看清單', () => promptModal(promptAction), 'btn sm quiet'));
            dock.append(left);
            return;
        }
        if (promptAction) {
            const pBtn = button(`繼續回應提示：${promptAction.title_zh || PROMPTS[promptAction.prompt_type]}`, () => promptModal(promptAction), 'btn primary');
            pBtn.prepend(icon('fact_check'));
            left.append(pBtn);
            dock.append(left);
            return;
        }

        const canAct = match.legal_actions.length > 0;
        if (canAct && player?.active) {
            const legalAttackIdx = new Set(
                match.legal_actions.filter((a) => a.type === 'DECLARE_ATTACK').map((a) => a.attack_index)
            );
            for (let idx = 0; idx < (player.active.card.attacks || []).length; idx++) {
                if (legalAttackIdx.has(idx)) {
                    left.append(buildActionButton({ type: 'DECLARE_ATTACK', attack_index: idx }));
                } else {
                    const atk = player.active.card.attacks[idx];
                    const preview = atk.damage_preview;
                    const disabledBtn = el('button', 'attack-btn');
                    disabledBtn.type = 'button';
                    disabledBtn.disabled = true;
                    const costSpan = el('span', 'cost');
                    for (const t of (atk.energy_cost || [])) costSpan.append(pip(t, undefined, 'dim'));
                    disabledBtn.append(costSpan, el('span', '', atk.name));
                    const dmgLabel = preview?.estimated_damage
                        ? `${preview.estimated_damage}`
                        : (atk.damage_base ? `${atk.damage_base}${atk.damage_modifier || ''}` : '—');
                    disabledBtn.append(el('span', 'dmg-pill', dmgLabel));
                    disabledBtn.title = preview && !preview.energy_ready
                        ? '能量不足，請先貼附能量'
                        : '目前無法使用此招式（先攻第一回合或受異常狀態限制）';
                    left.append(disabledBtn);
                }
            }
        }

        for (const act of match.legal_actions) {
            if (['USE_ABILITY', 'USE_STADIUM', 'RETREAT', 'RETURN_DOLL'].includes(act.type)) {
                left.append(buildActionButton(act));
            } else if (['PASS_TURN', 'CONCEDE'].includes(act.type)) {
                right.append(buildActionButton(act));
            }
        }

        if (!left.children.length && !right.children.length) {
            const actor = match.status.waiting_for;
            if (!actor) {
                left.append(el('span', 'hint', '對局結束。可在「對戰紀錄」匯出或驗證重播。'));
            } else if (match.mode === 'hotseat') {
                left.append(button(`切換至 ${actor} 視角操作`, () => switchView(actor), 'btn primary'));
            } else if (match.mode === 'pve' || match.mode === 'solo_practice') {
                left.append(el('span', 'hint', '對手行動演出中…'));
                right.append(button('立即完成 AI 回合', () => skipAiTurn(), 'btn sm'));
            } else {
                left.append(el('span', 'hint', '使用上方「單步」或「自動播放」觀看 AI 對決。'));
            }
        }

        dock.append(left);
        if (right.children.length) dock.append(right);
    }

    function renderBoard(drawn) {
        hidePeek();
        const view = match.view;
        const bottomId = match.viewer_player_id || 'P1';
        const topId = bottomId === 'P1' ? 'P2' : 'P1';
        const bottomPlayer = view.players[bottomId];
        const topPlayer = view.players[topId];

        renderField($('opponent'), topPlayer, false);
        renderField($('player'), bottomPlayer, true);

        const turnText = view.turn_number
            ? `第 ${view.turn_number} 回合 · ${view.players[view.active_player]?.name || view.active_player}`
            : `準備階段 · ${view.first_player} 先攻`;
        $('turn').textContent = turnText;
        $('toolbar-turn').textContent = turnText;
        $('phase').textContent = PHASES[view.phase] || view.phase;

        const stadium = view.stadium;
        const stadiumZone = $('stadium');
        if (stadium) {
            const useAction = match.legal_actions.filter((a) => a.type === 'USE_STADIUM');
            const chip = button('', () => {
                inspect(stadium, null, useAction);
            }, 'stadium-chip');
            const thumb = el('span', 'stadium-thumb');
            thumb.append(renderCardFace(stadium, { compact: true }));
            chip.append(thumb, el('span', '', `競技場 · ${stadium.name}`));
            bindPeek(chip, stadium);
            stadiumZone.replaceChildren(chip);
        } else {
            const empty = el('span', 'stadium-empty');
            empty.append(icon('stadium'), '競技場 · 空置');
            stadiumZone.replaceChildren(empty);
        }

        const { waiting_for: actor, bot_pending: bot } = match.status;
        const actorName = actor ? (view.players[actor]?.name || actor) : '';
        $('table').classList.toggle('awaiting-promotion', Boolean(boardPromotion()));
        const task = boardPromotion() ? '選擇上場' : view.pending_prompt ? (PROMPTS[view.pending_prompt.prompt_type] || '等待選擇') : '行動中';
        $('status').textContent = actor ? `${bot ? '[AI] ' : ''}${actorName} · ${task}` : '對局結束';

        renderTargetBanner(bottomPlayer);
        renderActionDock(bottomPlayer);
        renderHand(bottomPlayer, drawn);
    }

    // Prompt Modal (Card-Art Grid) ---------------------------------------------
    function promptModal(prompt) {
        const { min_select: min, max_select: max, metadata, prompt_type: kind } = prompt;
        const pool = targetsMap();
        const selected = [];
        const countLabel = el('strong');
        const usesCards = prompt.options.some((o) => o.card || pool.has(o.id));
        const list = el('div', usesCards ? 'card-grid-options' : 'text-options');

        const submitAnswer = (ids) => sendCommand({
            type: prompt.type,
            prompt_id: prompt.prompt_id,
            selection: ids,
        });

        const confirmBtn = button('確認選擇', () => submitAnswer(selected.map((o) => o.id)), 'btn primary');
        const controls = [countLabel];
        if (prompt.allow_pass) controls.push(button('略過', () => submitAnswer([]), 'btn quiet'));
        controls.push(confirmBtn);

        function update() {
            const units = selected.reduce((acc, o) => acc + (o.units || 0), 0);
            const required = metadata?.required_units;
            const rangeText = min === max ? `${max}` : `${min}–${max}`;
            countLabel.textContent = `已選 ${selected.length} / ${rangeText}` + (required ? ` · 能量 ${units}/${required}` : '');
            const paymentOk = !required || (units >= required && selected.every((o) => units - o.units < required));
            confirmBtn.disabled = selected.length < min || selected.length > max || !paymentOk;

            prompt.options.forEach((opt, i) => {
                const node = list.children[i];
                const idx = selected.indexOf(opt);
                node.setAttribute('aria-pressed', String(idx !== -1));
                node.dataset.order = String(idx + 1);
                node.disabled = idx < 0 && max !== 1 && (
                    selected.length >= max
                    || (metadata?.different_types && selected.some((s) => s.element === opt.element))
                );
            });
        }

        for (const opt of prompt.options) {
            const target = pool.get(opt.id);
            const cardObj = opt.card || target?.mon?.card || target?.energy || null;
            const node = button('', () => {
                const i = selected.indexOf(opt);
                if (i !== -1) selected.splice(i, 1);
                else {
                    if (max === 1) selected.length = 0;
                    selected.push(opt);
                }
                update();
            }, usesCards ? 'grid-card-opt' : 'text-opt');

            if (cardObj) {
                recordSeenCard(cardObj);
                node.append(renderCardFace(cardObj));
                node.append(el('span', 'grid-card-label', cardObj.name));
                if (target?.mon) {
                    node.append(el('span', 'grid-card-sub', `${target.location} · HP ${target.mon.remaining_hp}/${target.mon.card.hp}`));
                } else if (target?.energy) {
                    node.append(el('span', 'grid-card-sub', opt.units ? `提供 ${opt.units} 能量` : target.location));
                } else {
                    node.append(el('span', 'grid-card-sub', cardLabel(cardObj)));
                }
                node.addEventListener('mouseenter', () => {
                    const effect = cardObj.effect_text || cardObj.abilities?.[0]?.effect || cardObj.attacks?.[0]?.effect || '';
                    $('modal-preview').textContent = `${cardObj.name}（${cardLabel(cardObj)}）${effect ? `：${effect}` : ''}`;
                    $('modal-preview').hidden = false;
                });
            } else {
                const label = opt.label || (kind === 'CHOOSE_OPTION' ? `${opt.id} 個` : `選項 ${list.children.length + 1}`);
                node.textContent = label;
            }
            list.append(node);
        }

        if (!prompt.options.length) list.append(el('p', 'hint', '沒有符合條件的卡牌，請點選「略過」。'));
        update();
        openModal(`${prompt.player_id} · ${prompt.title_zh || PROMPTS[kind]}`, list, ...controls);
    }

    // Rich Structured Battle Log -----------------------------------------------
    function renderLog(events) {
        const log = $('log');
        const scroller = $('log-pane');
        const wasAtBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 40;
        log.replaceChildren();
        $('log-count').textContent = String(events.length);

        if (!events.length) {
            log.append(el('li', 'hint', '雙方配置起始寶可夢中…'));
            return;
        }

        let lastTurn = null;
        for (const ev of events) {
            const turnNum = ev.turn || 0;
            if (turnNum !== lastTurn) {
                lastTurn = turnNum;
                log.append(el('li', 'log-turn-sep', turnNum ? `第 ${turnNum} 回合` : '準備階段'));
            }
            const cat = ev.category || 'action';
            const li = el('li', `log-item cat-${cat}`);
            const ico = el('span', 'log-icon');
            ico.append(icon(CATEGORY_ICONS[cat] || 'bolt'));

            const body = el('div', 'log-body');
            body.append(el('span', '', ev.text_zh || `${ev.player_name || ev.player_id || ''} 完成操作`));

            const meta = el('div', 'log-meta-row');
            if (ev.card_name) {
                const chip = button(ev.card_name, () => {
                    const found = seenCardsByName.get(ev.card_name) || {
                        name: ev.card_name,
                        image_url: ev.image_url || '',
                        remote_image_url: ev.remote_image_url || '',
                    };
                    inspect(found);
                }, 'log-card-chip');
                meta.append(chip);
            }
            if (ev.amount) {
                meta.append(el('span', ev.type === 'HEAL' ? 'log-num-badge draw' : 'log-num-badge', ev.type === 'HEAL' ? `+${ev.amount} HP` : `-${ev.amount}`));
            }
            if (ev.prizes) {
                meta.append(el('span', 'log-num-badge prize', `+${ev.prizes} 獎賞`));
            }
            if (ev.count && ev.type === 'DRAW') {
                meta.append(el('span', 'log-num-badge draw', `抽 ${ev.count} 張`));
            }
            if (meta.children.length) body.append(meta);

            li.append(ico, body);
            log.append(li);
        }

        if (wasAtBottom) scroller.scrollTop = scroller.scrollHeight;
    }

    // Animations & Visual Feedback ---------------------------------------------
    function showTurnBanner(text, isOpponent) {
        const banner = $('turn-banner');
        banner.hidden = true;
        banner.className = `turn-banner${isOpponent ? ' opp-turn' : ''}`;
        banner.textContent = text;
        void banner.offsetWidth; // restart CSS animation cleanly
        banner.hidden = false;
        window.clearTimeout(banner._hideTimer);
        banner._hideTimer = window.setTimeout(() => { banner.hidden = true; }, 1300);
    }

    function findSlotForEvent(ev) {
        if (ev.target_instance_id) {
            const byId = document.querySelector(`.poke-slot[data-instance-id="${CSS.escape(ev.target_instance_id)}"]`);
            if (byId) return byId;
        }
        if (ev.player_id) {
            const zone = ev.target_zone || 'active';
            const byZone = document.querySelector(`.poke-slot[data-player-id="${CSS.escape(ev.player_id)}"][data-zone="${CSS.escape(zone)}"]`);
            if (byZone) return byZone;
        }
        return null;
    }

    function spawnFloatingFx(slot, text, cls) {
        if (!slot) return;
        const fx = el('span', cls, text);
        slot.append(fx);
        window.setTimeout(() => fx.remove(), 1050);
    }

    // Take geometry only from the public board; never animate out of an
    // opponent's concealed hand. The engine already committed the swap.
    function promotedCards(data) {
        if (matchMedia('(prefers-reduced-motion: reduce)').matches) return [];
        const moves = [];
        for (const player of Object.values(data.view.players)) {
            const id = player.active?.instance_id;
            if (!id) continue;
            const from = document.querySelector(`.bench-slot[data-instance-id="${CSS.escape(id)}"]`);
            if (from) moves.push({ id, rect: from.getBoundingClientRect() });
        }
        return moves;
    }

    function animatePromotion({ id, rect }) {
        const card = document.querySelector(`.active-slot[data-instance-id="${CSS.escape(id)}"]`);
        if (!card || !rect.width) return;
        const to = card.getBoundingClientRect();
        const dx = rect.x - to.x + (rect.width - to.width) / 2;
        const dy = rect.y - to.y + (rect.height - to.height) / 2;
        card.animate([
            { transform: `translate(${dx}px, ${dy}px) scale(${rect.width / to.width})` },
            { transform: `translate(${dx * .33}px, ${dy * .33}px) scale(1.09) rotateZ(-4deg)` },
            { transform: 'none' },
        ], { duration: 360, easing: 'cubic-bezier(.16,.62,.34,1)' });
    }

    function triggerAnimations(events) {
        if (!Array.isArray(events) || !events.length || !match) return;
        const bottomId = match.viewer_player_id || 'P1';

        for (const ev of events) {
            if (ev.type === 'DECLARE_ATTACK') {
                const slot = document.querySelector(`.poke-slot[data-player-id="${CSS.escape(ev.player_id || '')}"][data-zone="active"]`);
                if (slot) {
                    const cls = ev.player_id === bottomId ? 'anim-lunge-up' : 'anim-lunge-down';
                    slot.classList.add(cls);
                    window.setTimeout(() => slot.classList.remove(cls), 500);
                }
            } else if (ev.type === 'DAMAGE' || ev.type === 'CHECKUP_DAMAGE' || ev.type === 'CONFUSION_DAMAGE') {
                const slot = findSlotForEvent(ev);
                if (slot) {
                    slot.classList.add('anim-hit-shake');
                    if (!slot.classList.contains('empty-slot')) spawnFloatingFx(slot, '', 'fx-impact');
                    window.setTimeout(() => slot.classList.remove('anim-hit-shake'), 520);
                    if (ev.amount) spawnFloatingFx(slot, `-${ev.amount}`, 'fx-float');
                }
            } else if (ev.type === 'HEAL') {
                const slot = findSlotForEvent(ev);
                if (slot && ev.amount) spawnFloatingFx(slot, `+${ev.amount}`, 'fx-float heal');
            } else if (ev.type === 'KNOCK_OUT') {
                const slot = document.querySelector(`.poke-slot[data-player-id="${CSS.escape(ev.player_id || '')}"][data-zone="${CSS.escape(ev.target_zone || 'active')}"]`);
                spawnFloatingFx(slot || $(ev.player_id === bottomId ? 'player' : 'opponent'), '氣絕 KO！', 'fx-ko');
            } else if (ev.type === 'EVOLVE') {
                const slot = findSlotForEvent(ev);
                if (slot) {
                    slot.classList.add('anim-evo-glow');
                    window.setTimeout(() => slot.classList.remove('anim-evo-glow'), 850);
                }
            }
        }
    }

    function showAiBubble(text) {
        const bubble = $('ai-bubble');
        if (!text) {
            bubble.hidden = true;
            bubble.replaceChildren();
            return;
        }
        bubble.hidden = false;
        const bubbleText = el('span', 'row');
        bubbleText.append(icon('smart_toy'), text);
        bubble.replaceChildren(
            bubbleText,
            button('跳過 AI', () => skipAiTurn(), 'btn sm quiet')
        );
    }

    // Core Render & Server Command Flow ----------------------------------------
    function render(data, { animateEvents = null, skipAutoPrompt = false } = {}) {
        cancelDrag?.();
        closeModal();
        const isNewMatch = data.match_id !== match?.match_id;
        const viewer = data.viewer_player_id;
        const changedSide = viewer !== match?.viewer_player_id;
        if (isNewMatch || changedSide) {
            seenCardsByName.clear();
            $('hand').replaceChildren();
        }
        const moves = !isNewMatch && !changedSide && animateEvents ? promotedCards(data) : [];
        const drawn = new Set();
        if (viewer && !isNewMatch && !changedSide && animateEvents?.length) {
            const previous = new Set(match.view.players[viewer].hand?.map(c => c.instance_id));
            for (const c of data.view.players[viewer].hand || []) {
                if (!previous.has(c.instance_id)) drawn.add(c.instance_id);
            }
        }
        if (isNewMatch || changedSide || data.view.pending_prompt?.player_id === viewer) closeDrawer();
        match = data;
        const { view, mode } = match;
        const over = view.phase === 'GAME_OVER';
        if (over) stopAllAi();

        indexVisibleCards(view);
        $('lobby').hidden = true;
        $('table').hidden = false;
        $('table-mode').textContent = MODE_TITLES[mode] || mode;

        $('viewers').hidden = mode !== 'hotseat';
        for (const b of $('viewers').children) {
            b.setAttribute('aria-pressed', String(b.dataset.viewer === (match.viewer_player_id || 'spectator')));
        }
        $('playback').hidden = mode !== 'bot_vs_bot';
        $('step').disabled = $('play').disabled = over;
        $('speed-control').hidden = !(mode === 'pve' || mode === 'solo_practice');
        $('redeal-btn').hidden = mode !== 'solo_practice';

        const resultBar = $('result');
        resultBar.hidden = !over;
        if (over) {
            const winLabel = view.winner
                ? `${view.players[view.winner]?.name || view.winner}（${view.winner}）獲勝！`
                : '雙方平手';
            const resText = el('span', 'row');
            resText.append(icon('emoji_events'), `${winLabel} · ${REASONS[view.win_reason] || view.win_reason}`);
            resultBar.replaceChildren(
                resText,
                button('再戰一局', () => run(() => startNewMatch({ freshSeed: true })), 'btn sm primary')
            );
        }

        const replayBlocked = mode === 'pve' && !over;
        $('export').disabled = $('verify').disabled = replayBlocked;
        $('replay-hint').textContent = replayBlocked
            ? '對戰 AI 時，對局結束後即可匯出並驗算重播。'
            : (over ? '對局已結束，可一鍵驗證決定性雜湊。' : '重播檔案包含雙方手牌與牌庫。');
        if (isNewMatch) $('verification').textContent = '';

        // Turn switch banner
        const turnKey = `${match.match_id}:${view.turn_number}:${view.active_player}:${view.phase}`;
        if (view.phase === 'MAIN' && turnKey !== lastRenderedTurnKey && !boardPromotion()) {
            lastRenderedTurnKey = turnKey;
            const bottomId = match.viewer_player_id || 'P1';
            const isMine = view.active_player === bottomId;
            const label = !match.viewer_player_id ? $('toolbar-turn').textContent : isMine
                ? `輪到你的回合！第 ${view.turn_number} 回合`
                : `${view.players[view.active_player]?.name || view.active_player} 的回合 · 第 ${view.turn_number} 回合`;
            showTurnBanner(label, !isMine);
        }

        renderBoard(drawn);
        moves.forEach(animatePromotion);
        renderLog(view.event_log || []);
        renderDefaultInspector();

        if (animateEvents && animateEvents.length) {
            triggerAnimations(animateEvents);
        }

        const promptAction = match.legal_actions.find((a) => a.type === 'RESPOND_PROMPT');
        if (promptAction && !skipAutoPrompt && !boardPromotion()) {
            promptModal(promptAction);
        }

        if (!match.status.bot_pending) {
            showAiBubble('');
        }
    }

    function sendCommand(command) {
        if (busy) return;
        closeDrawer();
        return run(async () => {
            const autoStep = (match.mode === 'pve' || match.mode === 'solo_practice') && aiSpeed === 'instant';
            const data = await request(`${matchUrl()}/actions`, {
                player_id: match.viewer_player_id,
                version: match.view.version,
                command,
                auto_step_bot: autoStep,
            });
            selectedHandCardId = null;
            render(data, { animateEvents: data.events });
            maybeStartPveAiLoop();
        });
    }

    // Stepped PvE AI Playback ---------------------------------------------------
    function stopExhibition() {
        playingBotExhibition = false;
        window.clearTimeout(botTimer);
        $('play').replaceChildren(icon('play_arrow'), '自動播放');
    }

    function stopAllAi() {
        stopExhibition();
        pveLoopToken += 1;
        showAiBubble('');
    }

    function maybeStartPveAiLoop() {
        if (!match || !(match.mode === 'pve' || match.mode === 'solo_practice')) return;
        if (!match.status.bot_pending || match.view.phase === 'GAME_OVER') {
            showAiBubble('');
            return;
        }
        const token = ++pveLoopToken;
        if (aiSpeed === 'instant') {
            skipAiTurn();
            return;
        }
        showAiBubble('對手思考中…');
        const stepOnce = async () => {
            if (token !== pveLoopToken || !match || !match.status.bot_pending || match.view.phase === 'GAME_OVER') {
                showAiBubble('');
                return;
            }
            const data = await run(() => request(`${matchUrl()}/bot-step`, { max_steps: 1 }), { silentBusy: true });
            if (!data || token !== pveLoopToken) return;

            const lastEv = (data.events || []).slice().reverse().find((e) => e.text_zh && e.type !== 'START_TURN')
                || (data.events || [])[0];
            render(data, { animateEvents: data.events });
            if (data.status.bot_pending && data.bot_steps > 0 && data.view.phase !== 'GAME_OVER') {
                showAiBubble(lastEv?.text_zh || '對手行動中…');
                const delay = SPEED_MS[aiSpeed] ?? 620;
                window.setTimeout(stepOnce, delay);
            } else {
                showAiBubble('');
            }
        };
        window.setTimeout(stepOnce, Math.min(350, SPEED_MS[aiSpeed] ?? 350));
    }

    function skipAiTurn() {
        pveLoopToken += 1;
        if (!match || !match.status.bot_pending) return;
        run(async () => {
            const data = await request(`${matchUrl()}/bot-step`, { max_steps: 40 });
            showAiBubble('');
            render(data, { animateEvents: data.events });
        });
    }

    // Hotseat Viewer & Bot-vs-Bot Exhibition -----------------------------------
    function switchView(viewer) {
        stopAllAi();
        selectedHandCardId = null;
        return run(async () => {
            const data = await request(`${matchUrl()}?viewer=${encodeURIComponent(viewer)}`);
            render(data);
            maybeStartPveAiLoop();
        });
    }

    for (const b of $('viewers').children) {
        b.onclick = () => switchView(b.dataset.viewer);
    }
    $('refresh').onclick = () => switchView(match.viewer_player_id || 'spectator');

    function botExhibitionStep(maxSteps = 1) {
        return run(async () => {
            const data = await request(`${matchUrl()}/bot-step`, { max_steps: maxSteps });
            if (!data.bot_steps) stopExhibition();
            render(data, { animateEvents: data.events });
            if (playingBotExhibition && data.view.phase !== 'GAME_OVER') {
                botTimer = window.setTimeout(() => botExhibitionStep(1), 620);
            }
        });
    }

    $('step').onclick = () => { stopExhibition(); botExhibitionStep(1); };
    $('play').onclick = () => {
        if (playingBotExhibition) return stopExhibition();
        if (busy) return;
        playingBotExhibition = true;
        $('play').replaceChildren(icon('pause'), '暫停');
        botExhibitionStep(1);
    };

    // Replay Export & Deterministic Verification -------------------------------
    async function verifyReplayData(file, output) {
        const replay = file?.replay ?? file;
        const result = await request(`${API}/replays/verify`, {
            replay,
            expected_state_hash: file?.state_hash,
        });
        output.textContent = result.ok && result.verified_hash_match
            ? `驗證通過 · ${result.turn_number} 回合 · ${result.command_count} 個操作 · 狀態雜湊一致`
            : '驗證失敗：對局狀態雜湊不符。';
    }

    $('verify').onclick = () => {
        stopAllAi();
        run(async () => verifyReplayData(await request(`${matchUrl()}/replay`), $('verification')));
    };

    $('export').onclick = () => {
        stopAllAi();
        run(async () => {
            const data = await request(`${matchUrl()}/replay`);
            const blob = new Blob([JSON.stringify(data.replay, null, 2)], { type: 'application/json' });
            const link = el('a');
            link.href = URL.createObjectURL(blob);
            link.download = `battle-${match.match_id}.json`;
            link.click();
            window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
        });
    };

    $('load-replay').onclick = () => $('replay-file').click();
    $('replay-file').onchange = (event) => run(async () => {
        const file = event.target.files[0];
        event.target.value = '';
        $('file-result').textContent = '';
        if (!file) return;
        let data;
        try { data = JSON.parse(await file.text()); } catch { throw new Error('請選擇有效的重播 JSON 檔案。'); }
        await verifyReplayData(data, $('file-result'));
    });

    // Live sync if user sends another deck from Deck Builder tab ----------------
    window.addEventListener('storage', (ev) => {
        if (ev.key !== BRIDGE_KEY) return;
        bridgeDeck = readBridgeDeck();
        renderBridgeBanner();
        if (bridgeDeck) seatState[1].source = 'builder';
        SEATS.forEach(renderSeat);
    });

    // Boot ---------------------------------------------------------------------
    saveSpeed(aiSpeed);

    run(async () => {
        bridgeDeck = readBridgeDeck();
        const params = new URLSearchParams(window.location.search);
        const fromBuilder = params.get('from') === 'builder';

        const [demoRes, wsRes, pubRes] = await Promise.all([
            request(`${API}/demo-decks`),
            request(`${API}/workspace-decks`).catch(() => ({ authenticated: false, username: null, decks: [] })),
            request(`${API}/public-decks`).catch(() => ({ decks: [] })),
        ]);

        artSources = demoRes.art_sources || {};
        demoDecks = demoRes.decks || [];
        workspaceInfo = wsRes || { authenticated: false, username: null, decks: [] };
        publicDecks = pubRes?.decks || [];

        if (demoDecks[0]) seatState[1].demoId = demoDecks[0].demo_id;
        if (demoDecks[1]) seatState[2].demoId = demoDecks[1].demo_id;

        const firstCloud = allCloudDecks()[0];
        if (firstCloud) {
            seatState[1].cloudKey = firstCloud.cloudKey;
            seatState[2].cloudKey = firstCloud.cloudKey;
        }

        if (bridgeDeck && fromBuilder) {
            seatState[1].source = 'builder';
        }

        if (workspaceInfo.authenticated && workspaceInfo.username) {
            const pill = $('auth-pill');
            pill.replaceChildren(icon('person'), workspaceInfo.username);
            pill.hidden = false;
        }

        renderBridgeBanner();
        SEATS.forEach(renderSeat);
        updateRoles();

        const c = demoRes.catalog;
        $('catalog').textContent = `離線卡池 · ${c.logical_card_count} 種卡牌 · ${c.printing_count} 個印刷版本 · ${c.schema_version}`;
        $('start').disabled = false;
    });
})();
