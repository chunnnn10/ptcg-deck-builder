/* The server owns every transition, including prompts and AI turns. */
(() => {
    'use strict';
    const $ = id => document.getElementById(id);
    const API = '/api/battle';
    const seats = [1, 2];
    const phases = {
        SETUP_ACTIVE: '選擇戰鬥寶可夢', SETUP_BENCH: '配置備戰區', SETUP_MULLIGAN_DRAW: '額外抽牌',
        MAIN: '主要階段', BETWEEN_TURNS: '寶可夢檢查', GAME_OVER: '對局結束'
    };
    const prompts = {
        CHOOSE_INITIAL_ACTIVE: '選擇起始戰鬥寶可夢', CHOOSE_INITIAL_BENCH: '選擇起始備戰寶可夢',
        CHOOSE_MULLIGAN_DRAW: '選擇額外抽牌張數', CHOOSE_PROMOTION: '選擇新的戰鬥寶可夢',
        CHOOSE_CARDS: '選擇卡牌', CHOOSE_POKEMON_TARGET: '選擇目標寶可夢',
        CHOOSE_ENERGY_DISCARD: '選擇要丟棄的能量', CHOOSE_OPTION: '選擇一個選項'
    };
    const commands = {
        PLAY_BASIC: '放上備戰區', EVOLVE: '進化', ATTACH_ENERGY: '附加能量', PLAY_TRAINER: '使用訓練家卡',
        USE_ABILITY: '使用特性', USE_STADIUM: '使用競技場', RETURN_DOLL: '收回人偶', DECLARE_ATTACK: '使出招式',
        RETREAT: '撤退', PASS_TURN: '結束回合', CONCEDE: '認輸', RESPOND_PROMPT: '回應提示'
    };
    const reasons = {
        PRIZES: '取完獎賞卡', NO_POKEMON: '對手場上沒有寶可夢', DECK_OUT: '對手無法抽牌',
        CONCEDE: '對手認輸', SIMULTANEOUS_KO: '雙方同時氣絕'
    };
    const conditions = { poisoned: '中毒', burned: '灼傷', asleep: '睡眠', paralyzed: '麻痺', confused: '混亂' };
    const elements = {
        Grass: ['草', '#92df79'], Fire: ['火', '#ff8b67'], Water: ['水', '#76c7ff'], Lightning: ['雷', '#ffe05c'],
        Psychic: ['超', '#d2a3ff'], Fighting: ['鬥', '#e99e6a'], Darkness: ['惡', '#85a4ba'], Metal: ['鋼', '#abbac7'],
        Fairy: ['妖', '#ffafe0'], Dragon: ['龍', '#cdcb5c'], Colorless: ['無', '#e4e6ed'], Special: ['特', '#afa2fb']
    };
    let match = null;
    let decks = [];
    let busy = false;
    let playing = false;
    let timer;

    // No card, imported text or API error is interpreted as markup.
    function el(tag, cls, text) {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text !== undefined) node.textContent = text;
        return node;
    }
    function icon(name) {
        const node = el('span', 'ms', name);
        node.setAttribute('aria-hidden', 'true');
        return node;
    }
    function button(text, click, cls = 'btn') {
        const node = el('button', cls, text);
        node.type = 'button';
        node.addEventListener('click', click);
        return node;
    }
    async function request(url, body) {
        const response = await fetch(url, body === undefined ? { cache: 'no-store' } : {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
        });
        const data = await response.json();
        if (!response.ok) {
            if (url.startsWith('/api/deck/')) throw new Error('未能載入組牌器牌組，請檢查分享碼及存取權限。');
            const details = data.errors?.filter(e => e.field).map(e => `${e.field === 'deck1' ? 'P1' : 'P2'}：${e.message}`);
            throw new Error(details?.length ? details.join('\n') : data.error || '無法完成操作。');
        }
        return data;
    }
    async function run(task) {
        if (busy) return;
        busy = true;
        document.body.setAttribute('aria-busy', 'true');
        $('notice').hidden = $('modal-error').hidden = true;
        try {
            await task();
        } catch (error) {
            pause();
            const box = $($('modal').open ? 'modal-error' : 'notice');
            box.textContent = error instanceof TypeError || error instanceof SyntaxError
                ? '未能讀取伺服器回應，請檢查連線並重新整理。' : error.message;
            box.hidden = false;
            box.scrollIntoView({ block: 'nearest' });
        } finally {
            document.body.removeAttribute('aria-busy');
            busy = false;
        }
    }
    const matchUrl = () => `${API}/matches/${match.match_id}`;
    function closeModal() {
        $('modal').close();
        $('modal-body').replaceChildren();
        $('modal-actions').replaceChildren();
    }
    function modal(title, content, ...controls) {
        pause();
        $('modal-title').textContent = title;
        $('modal-error').hidden = true;
        $('modal-body').replaceChildren(content);
        $('modal-actions').replaceChildren(...controls);
        $('modal').showModal();
        $('modal-body').scrollTop = 0;
    }
    $('close').onclick = closeModal;
    $('modal').addEventListener('cancel', closeModal);

    // Setup and builder imports -------------------------------------------------
    const mode = () => document.querySelector('[name=mode]:checked').value;
    function updateRoles() {
        $('role1').textContent = mode() === 'bot_vs_bot' ? '電腦 1' : '玩家 1';
        $('role2').textContent = mode() === 'hotseat' ? '玩家 2' : '電腦 2';
    }
    document.querySelector('.modes').onchange = updateRoles;
    function showDeck(n) {
        const id = $(`deck${n}`).value;
        const side = $(`side${n}`);
        const deck = decks.find(d => d.demo_id === id);
        side.dataset.deck = id;
        const sleeve = side.querySelector('.sleeve');
        if (deck) {
            const ns = 'http://www.w3.org/2000/svg';
            const svg = document.createElementNS(ns, 'svg');
            const use = document.createElementNS(ns, 'use');
            use.setAttribute('href', `#${id}`);
            svg.setAttribute('viewBox', '0 0 120 150');
            svg.append(use);
            sleeve.replaceChildren(svg);
        } else {
            sleeve.replaceChildren(icon('style'));
        }
        const list = $(`list${n}`);
        list.disabled = false;
        list.replaceChildren(icon(deck ? 'style' : 'edit'), deck ? `${deck.card_count} 張 · 查看牌表` : '編輯牌組');
        list.onclick = () => {
            if (!deck) {
                $('imports').open = true;
                $(`custom${n}`).focus();
                return;
            }
            const rows = el('div');
            for (const card of deck.cards) {
                const row = el('div', 'list-row');
                row.append(card.name, el('strong', '', `× ${card.count}`));
                rows.append(row);
            }
            modal(`${deck.name} · ${deck.card_count} 張`, rows);
        };
    }
    function setupSeat(n) {
        const select = $(`deck${n}`);
        select.replaceChildren(...decks.map(d => new Option(d.name, d.demo_id)), new Option('自訂牌組', 'custom'));
        select.value = decks[n - 1].demo_id;
        select.disabled = false;
        const fields = $('import-template').content.cloneNode(true);
        fields.querySelector('strong').textContent = `P${n} 自訂牌組`;
        const text = fields.querySelector('textarea');
        text.id = `custom${n}`;
        const code = fields.querySelector('input');
        const useCustom = () => {
            select.value = 'custom';
            showDeck(n);
        };
        text.oninput = useCustom;
        fields.querySelector('button').onclick = () => run(async () => {
            const id = code.value.trim().match(/(?:^|\/card\/)([A-Za-z0-9]{6})\/?(?:[?#].*)?$/)?.[1];
            if (!id) throw new Error('請輸入 6 位分享碼或組牌器的分享連結。');
            const result = await request(`/api/deck/${id.toUpperCase()}`);
            if (!Array.isArray(result.deck)) throw new Error('未能載入組牌器牌組。');
            text.value = JSON.stringify(result.deck, null, 2);
            useCustom();
        });
        $('import-fields').append(fields);
        select.onchange = () => {
            showDeck(n);
            if (select.value === 'custom') {
                $('imports').open = true;
                text.focus();
            }
        };
        showDeck(n);
    }
    function deckInput(n) {
        const id = $(`deck${n}`).value;
        if (id !== 'custom') return { demo_id: id };
        const text = $(`custom${n}`).value.trim();
        if (!text) throw new Error(`請先匯入 P${n} 的牌組。`);
        if (!/^[\[{]/.test(text)) return { deck_text: text };
        let data;
        try { data = JSON.parse(text); } catch { throw new Error(`P${n} 的 JSON 格式不正確。`); }
        const cards = Array.isArray(data) ? data : data.cards ?? data.deck;
        if (!Array.isArray(cards)) throw new Error(`P${n} 需要卡牌陣列或包含 cards 的物件。`);
        return { cards };
    }
    $('start').onclick = () => run(async () => {
        const data = { mode: mode(), deck1: deckInput(1), deck2: deckInput(2), first_player: $('first-player').value };
        const seed = $('seed');
        if (seed.value || seed.validity.badInput) {
            if (!Number.isSafeInteger(seed.valueAsNumber)) throw new Error('請輸入有效的整數種子。');
            data.seed = seed.valueAsNumber;
        }
        render(await request(`${API}/matches`, data));
        window.scrollTo(0, 0);
    });
    $('settings').onclick = () => {
        if (busy) return;
        pause();
        $('table').hidden = true;
        $('lobby').hidden = $('resume').hidden = false;
        $('notice').hidden = true;
    };
    $('resume').onclick = () => render(match);

    // Card and board rendering --------------------------------------------------
    function pip(type, label) {
        const [symbol, color] = elements[type] || elements.Special;
        const node = el('span', 'pip', symbol);
        node.title = label || `${symbol}能量`;
        node.style.setProperty('--element', color);
        return node;
    }
    function attackLine(attack) {
        const line = el('span', 'cost');
        for (const type of attack.energy_cost) line.append(pip(type));
        line.append(`${attack.name} ${attack.damage_base}${attack.damage_modifier || ''}`);
        return line;
    }
    function cardLabel(card) {
        const kind = card.subtype_label || { trainer: '訓練家', pokemon: '寶可夢', energy: '能量' }[card.supertype];
        return `${kind}${card.hp ? ` · HP ${card.hp}` : ''}`;
    }
    function cardSummary(node, card) {
        node.style.setProperty('--element', elements[card.types[0]]?.[1] || '#8798b2');
        node.append(el('small', '', cardLabel(card)), el('strong', '', card.name));
        if (card.attacks.length) node.append(attackLine(card.attacks[0]));
        const preview = card.effect_text || card.abilities[0]?.effect || card.attacks[0]?.effect;
        if (preview) node.append(el('span', 'preview', preview));
    }
    function inspect(card, actions = [], mon = null) {
        const content = el('div');
        const details = el('div', 'card-details');
        details.append(el('strong', '', cardLabel(card)));
        if (mon) {
            const attached = [...mon.attached_energy, ...mon.attached_tools].map(c => c.name);
            details.append(`剩餘 HP ${mon.remaining_hp} · 傷害指示物 ${mon.damage_counters} 個 · 撤退費用 ${card.retreat_cost}`);
            if (attached.length) details.append(`附加卡：${attached.join('、')}`);
            if (mon.evolution_stack.length > 1) details.append(mon.evolution_stack.map(c => c.name).join(' → '));
        }
        for (const ability of card.abilities) {
            details.append(el('strong', '', `特性 · ${ability.name}`), el('p', '', ability.effect));
        }
        for (const attack of card.attacks) {
            details.append(attackLine(attack));
            if (attack.effect) details.append(el('p', '', attack.effect));
        }
        if (card.effect_text) details.append(el('p', '', card.effect_text));
        if (card.rule_text) details.append(el('small', '', card.rule_text));
        content.append(details);
        const picker = el('div', 'picker');
        for (const action of actions) picker.append(actionButton(action));
        content.append(picker);
        modal(actions[0]?.target_id ? `${card.name} · 選擇目標` : card.name, content);
    }
    function inspectDiscard(player) {
        const list = el('div', 'options');
        for (const card of [...player.discard].reverse()) {
            const node = button('', () => inspect(card), 'option');
            cardSummary(node, card);
            list.append(node);
        }
        if (!player.discard.length) list.append('棄牌區沒有卡牌。');
        modal(`${player.name} · 棄牌區（${player.discard.length}）`, list);
    }
    function monsterSlot(mon, player, index) {
        const lead = index === 0;
        const cls = `slot${lead ? ' lead' : ''}`;
        const position = lead ? '戰鬥區' : `備戰 ${index}`;
        if (!mon) return el('div', `${cls} empty`, position);
        const { card } = mon;
        const node = button('', () => {
            const actions = match.legal_actions.filter(a => a.pokemon_id === mon.instance_id ||
                (lead && player.player_id === match.viewer_player_id && ['DECLARE_ATTACK', 'RETREAT', 'RETURN_DOLL'].includes(a.type)));
            inspect(card, actions, mon);
        }, cls);
        const label = el('span', 'seat-label', position);
        if (card.types[0]) {
            node.style.setProperty('--element', elements[card.types[0]]?.[1]);
            label.append(pip(card.types[0], `${elements[card.types[0]]?.[0]}屬性`));
        }
        const bar = el('progress');
        bar.max = card.hp || 1;
        bar.value = mon.remaining_hp;
        bar.setAttribute('aria-label', '剩餘 HP');
        if (bar.value / bar.max <= .4) node.classList.add('hurt');
        node.append(label, el('strong', '', card.name), el('span', 'health', `HP ${mon.remaining_hp}/${card.hp}`), bar);
        const badges = el('span', 'badges');
        for (const energy of mon.attached_energy) badges.append(pip(energy.types[0], energy.name));
        if (mon.damage_counters) badges.append(el('span', 'tag bad', `傷害 ${mon.total_damage}（${mon.damage_counters} 個）`));
        for (const tool of mon.attached_tools) badges.append(el('span', 'tag tool', `道具 · ${tool.name}`));
        for (const cond of mon.special_conditions) badges.append(el('span', 'tag bad', conditions[cond.toLowerCase()] || cond));
        if (badges.childNodes.length) node.append(badges);
        return node;
    }
    function field(container, player) {
        const strip = el('div', 'row player-strip');
        strip.append(el('strong', '', `${player.player_id} · ${player.name}`));
        const hand = el('div', 'row backs', `手牌 ${player.hand_count}`);
        if (!player.hand) {
            for (let i = 0; i < player.hand_count; i++) hand.append(el('i'));
        }
        const piles = el('div', 'row piles');
        const prizes = el('span', '', `獎賞卡 ${player.prize_count}`);
        prizes.prepend(icon('emoji_events'));
        const deck = el('span', '', `牌庫 ${player.deck_count}`);
        deck.prepend(icon('layers'));
        const discard = button(`棄牌區 ${player.discard.length}`, () => inspectDiscard(player), '');
        discard.prepend(icon('delete_outline'));
        piles.append(prizes, deck, discard);
        strip.append(hand, piles);
        const formation = el('div', 'formation');
        const bench = el('div', 'bench');
        for (let i = 0; i < player.max_bench_size; i++) bench.append(monsterSlot(player.bench[i], player, i + 1));
        formation.append(monsterSlot(player.active, player, 0), bench);
        container.replaceChildren(formation, strip);
    }
    function handTray(hand) {
        $('hand').replaceChildren();
        if (!hand) return;
        const tray = el('div', 'tray');
        for (const card of hand) {
            const actions = match.legal_actions.filter(a => a.card_id === card.instance_id);
            const node = button('', () => inspect(card, actions), 'hand-card');
            cardSummary(node, card);
            if (actions.length) {
                node.classList.add('playable');
                node.append(el('span', 'tag', commands[actions[0].type]));
            }
            tray.append(node);
        }
        $('hand').append(el('h2', '', `我的手牌 · ${hand.length}`), tray);
    }
    function board() {
        const view = match.view;
        const bottom = match.viewer_player_id || 'P1';
        const player = view.players[bottom];
        field($('opponent'), view.players[bottom === 'P1' ? 'P2' : 'P1']);
        field($('player'), player);
        handTray(player.hand);
        $('turn').textContent = view.turn_number ? `第 ${view.turn_number} 回合 · ${view.active_player}` : `準備階段 · ${view.first_player} 先攻`;
        $('phase').textContent = phases[view.phase];
        const stadium = view.stadium;
        const slot = stadium ? button(stadium.name, () => inspect(stadium, match.legal_actions.filter(a => a.type === 'USE_STADIUM')))
            : el('span', 'hint', '競技場 · 空置');
        slot.prepend(icon('stadium'));
        $('stadium').replaceChildren(slot);
        const { waiting_for: actor, bot_pending: bot } = match.status;
        const who = bot ? `AI ${actor}` : actor;
        const task = view.pending_prompt ? prompts[view.pending_prompt.prompt_type] : '行動中';
        $('status').textContent = actor ? `${who} · ${task}` : '對局結束';
    }

    // Commands and prompts -----------------------------------------------------
    function targets() {
        const result = new Map();
        for (const player of Object.values(match.view.players)) {
            [player.active, ...player.bench].forEach((mon, i) => {
                if (!mon) return;
                const location = `${player.player_id} · ${i ? '備戰 ' + i : '戰鬥區'}`;
                result.set(mon.instance_id, { mon, location });
                for (const energy of mon.attached_energy) {
                    result.set(energy.instance_id, { energy, location: `${location} · ${mon.card.name}` });
                }
            });
        }
        return result;
    }
    function send(command) {
        return run(async () => {
            const data = await request(`${matchUrl()}/actions`, {
                player_id: match.viewer_player_id, version: match.view.version, command, auto_step_bot: true
            });
            render(data);
        });
    }
    function actionButton(action) {
        const kind = action.type;
        const player = match.view.players[match.viewer_player_id];
        const node = button(commands[kind], () => {
            if (kind === 'CONCEDE') {
                modal('確認認輸？', el('p', '', '認輸後對局會立即結束。'),
                    button('取消', closeModal), button('確認認輸', () => send(action), 'btn danger'));
            } else send(action);
        });
        if (action.target_id) {
            const { mon, location } = targets().get(action.target_id);
            node.append(` → ${location} · ${mon.card.name}（HP ${mon.remaining_hp}）`);
        } else if (kind === 'USE_ABILITY') {
            const { mon, location } = targets().get(action.pokemon_id);
            node.textContent = `特性 · ${mon.card.abilities[action.ability_index].name}（${location}）`;
        } else if (kind === 'DECLARE_ATTACK') {
            node.append(attackLine(player.active.card.attacks[action.attack_index]));
            node.classList.add('primary');
        } else if (kind === 'CONCEDE') node.classList.add('danger');
        return node;
    }
    function promptModal(prompt) {
        const { min_select: min, max_select: max, metadata, prompt_type: kind } = prompt;
        const pool = targets();
        const selected = [];
        const count = el('strong');
        const list = el('div', 'options');
        const answer = ids => send({ type: prompt.type, prompt_id: prompt.prompt_id, selection: ids });
        const confirm = button('確認選擇', () => answer(selected.map(o => o.id)), 'btn primary');
        const controls = [count];
        if (prompt.allow_pass) controls.push(button('略過', () => answer([])));
        controls.push(confirm);
        function update() {
            const units = selected.reduce((total, o) => total + (o.units || 0), 0);
            const required = metadata.required_units;
            count.textContent = `已選 ${selected.length} / ${min}..${max}` + (required ? ` · 能量 ${units}/${required}` : '');
            const payment = !required || (units >= required && selected.every(o => units - o.units < required));
            confirm.disabled = selected.length < min || selected.length > max || !payment;
            prompt.options.forEach((option, i) => {
                const node = list.children[i];
                const index = selected.indexOf(option);
                node.setAttribute('aria-pressed', String(index !== -1));
                node.dataset.order = index + 1;
                node.disabled = index < 0 && max !== 1 && (selected.length >= max ||
                    (metadata.different_types && selected.some(o => o.element === option.element)));
            });
        }
        for (const option of prompt.options) {
            const node = button('', () => {
                const i = selected.indexOf(option);
                if (i !== -1) selected.splice(i, 1);
                else {
                    if (max === 1) selected.length = 0;
                    selected.push(option);
                }
                update();
            }, 'option');
            const target = pool.get(option.id);
            if (option.card) cardSummary(node, option.card);
            else if (target?.mon) {
                const mon = target.mon;
                node.append(el('small', '', target.location), el('strong', '', mon.card.name),
                    `HP ${mon.remaining_hp}/${mon.card.hp} · 附加能量 ${mon.attached_energy.length} 張`);
            } else if (target?.energy) {
                node.append(el('small', '', target.location), el('strong', '', target.energy.name));
                if (option.units) node.append(`提供 ${option.units} 個能量`);
            } else {
                const label = option.label || (kind === 'CHOOSE_OPTION' ? `${option.id} 個` : `選項 ${list.children.length + 1}`);
                node.append(el('strong', '', label));
            }
            list.append(node);
        }
        if (!prompt.options.length) list.append('沒有可選的卡牌，請略過。');
        update();
        modal(`${prompt.player_id} · ${prompt.title_zh || prompts[kind]}`, list, ...controls);
    }
    function actionPanel() {
        const panel = $('actions');
        panel.replaceChildren();
        const player = match.view.players[match.viewer_player_id];
        const seen = new Set();
        const end = el('div', 'row');
        for (const action of match.legal_actions) {
            if (action.type === 'RESPOND_PROMPT') {
                panel.append(button(action.title_zh || prompts[action.prompt_type], () => promptModal(action), 'btn primary'));
                promptModal(action);
            } else if (action.card_id) {
                const card = player.hand.find(c => c.instance_id === action.card_id);
                if (seen.has(card.printing_id)) continue; // Identical copies remain individually selectable in the tray.
                seen.add(card.printing_id);
                const actions = match.legal_actions.filter(a => a.card_id === action.card_id);
                panel.append(button(`${commands[action.type]} · ${card.name}`, () => {
                    if (action.target_id) inspect(card, actions);
                    else send(action);
                }));
            } else if (['PASS_TURN', 'CONCEDE'].includes(action.type)) end.append(actionButton(action));
            else panel.append(actionButton(action));
        }
        if (end.children.length) panel.append(end);
        if (panel.children.length) return;
        const actor = match.status.waiting_for;
        if (!actor) panel.append('對局已結束。');
        else if (match.mode === 'hotseat') panel.append(button(`交給 ${actor} 操作`, () => switchView(actor), 'btn primary'));
        else if (match.mode === 'pve') panel.append(button('繼續 AI 回合', () => step(32)));
        else panel.append(el('p', 'hint', '使用上方的「單步執行」或「自動播放」觀看 AI 對戰。'));
    }

    // Event history, perspective and AI playback --------------------------------
    function eventText(event) {
        const { player_id: p, type, amount } = event;
        const condition = conditions[event.condition?.toLowerCase()] || '';
        switch (type) {
            case 'START_TURN': return `${p} 開始回合，抽 1 張牌`;
            case 'COIN_FLIP': return `擲硬幣：${event.heads ? '正面' : '反面'}`;
            case 'DAMAGE': return `${p} 的寶可夢受到 ${amount} 點傷害`;
            case 'CONFUSION_DAMAGE': return `${p} 因混亂受到 ${amount} 點傷害`;
            case 'CONDITION': return `${p} 的戰鬥寶可夢陷入${condition}狀態`;
            case 'CHECKUP_DAMAGE': return `${p} 因${condition}受到 ${amount} 點傷害`;
            case 'KNOCK_OUT': return `${p} 的寶可夢氣絕，對手取得 ${event.prizes} 張獎賞卡`;
            case 'GAME_OVER': return `${event.winner ? event.winner + ' 勝出' : '平手'} · ${reasons[event.reason]}`;
            default: return `${p || ''} ${commands[type] || '完成操作'}`;
        }
    }
    function history(events, reset) {
        const log = $('log');
        const follow = reset || log.scrollHeight - log.scrollTop - log.clientHeight < 30;
        if (reset) log.replaceChildren();
        if (!events.length) log.replaceChildren(el('li', 'hint', '雙方準備中…'));
        else {
            if (log.firstElementChild?.classList.contains('hint')) log.replaceChildren();
            for (const event of events.slice(log.children.length)) {
                const entry = el('li');
                entry.append(el('small', '', event.turn ? `第 ${event.turn} 回` : '準備'), eventText(event));
                log.append(entry);
            }
        }
        if (follow) log.scrollTop = log.scrollHeight;
    }
    function render(data) {
        closeModal();
        const reset = data.match_id !== match?.match_id;
        match = data;
        const { view, mode } = match;
        const over = view.phase === 'GAME_OVER';
        if (over) pause();
        $('lobby').hidden = true;
        $('table').hidden = false;
        $('table-mode').textContent = document.querySelector(`[name=mode][value="${mode}"]`).parentElement.lastElementChild.textContent;
        $('viewers').hidden = mode !== 'hotseat';
        for (const b of $('viewers').children) b.setAttribute('aria-pressed', String(b.dataset.viewer === (match.viewer_player_id || 'spectator')));
        $('playback').hidden = mode !== 'bot_vs_bot';
        $('step').disabled = $('play').disabled = over;
        $('result').hidden = !over;
        $('result').textContent = over ? `獲勝者：${view.winner || '平手'}　·　勝利條件：${reasons[view.win_reason]}` : '';
        const blocked = mode === 'pve' && !over;
        $('export').disabled = $('verify').disabled = blocked;
        $('replay-hint').textContent = blocked ? '對戰 AI 時，對局結束後才可使用重播工具。'
            : over ? '' : '重播包含雙方的手牌及牌庫。';
        $('verification').textContent = '';
        board();
        history(view.event_log, reset);
        actionPanel();
    }
    function switchView(viewer) {
        pause();
        return run(async () => render(await request(`${matchUrl()}?viewer=${encodeURIComponent(viewer)}`)));
    }
    for (const b of $('viewers').children) b.onclick = () => switchView(b.dataset.viewer);
    $('refresh').onclick = () => switchView(match.viewer_player_id || 'spectator');
    function pause() {
        playing = false;
        clearTimeout(timer);
        $('play').replaceChildren(icon('play_arrow'), '自動播放');
    }
    function step(max_steps = 1) {
        return run(async () => {
            const data = await request(`${matchUrl()}/bot-step`, { max_steps });
            if (!data.bot_steps) pause();
            render(data);
            if (playing) timer = setTimeout(() => step(), 650);
        });
    }
    $('step').onclick = () => { pause(); step(); };
    $('play').onclick = () => {
        if (playing) return pause();
        if (busy) return;
        playing = true;
        $('play').replaceChildren(icon('pause'), '暫停');
        step();
    };

    // Export only the explicitly authorized replay, never a client snapshot.
    async function verify(file, output) {
        const replay = file?.replay ?? file;
        const result = await request(`${API}/replays/verify`, { replay, expected_state_hash: file?.state_hash });
        output.textContent = result.ok && result.verified_hash_match
            ? `驗證通過 · ${result.turn_number} 回合 · ${result.command_count} 個操作 · 狀態雜湊一致`
            : '驗證失敗：對局狀態雜湊不符。';
    }
    $('verify').onclick = () => {
        pause();
        run(async () => verify(await request(`${matchUrl()}/replay`), $('verification')));
    };
    $('export').onclick = () => {
        pause();
        run(async () => {
            const data = await request(`${matchUrl()}/replay`);
            const blob = new Blob([JSON.stringify(data.replay, null, 2)], { type: 'application/json' });
            const link = el('a');
            link.href = URL.createObjectURL(blob);
            link.download = `battle-${match.match_id}.json`;
            link.click();
            setTimeout(() => URL.revokeObjectURL(link.href), 1000);
        });
    };
    $('load-replay').onclick = () => $('replay-file').click();
    $('replay-file').onchange = event => run(async () => {
        const file = event.target.files[0];
        event.target.value = '';
        $('file-result').textContent = '';
        if (!file) return;
        let data;
        try { data = JSON.parse(await file.text()); } catch { throw new Error('請選擇有效的重播 JSON 檔案。'); }
        await verify(data, $('file-result'));
    });

    run(async () => {
        const data = await request(`${API}/demo-decks`);
        decks = data.decks;
        seats.forEach(setupSeat);
        updateRoles();
        const c = data.catalog;
        $('catalog').textContent = `離線卡池 · ${c.logical_card_count} 種卡牌 · ${c.printing_count} 個印刷版本 · ${c.schema_version}`;
        $('start').disabled = false;
    });
})();
