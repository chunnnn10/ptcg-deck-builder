import { $, abilities, action, asset, button, chip, clamp, conditions, el, element, face, handActions, handLabels,
    hpBar, options, other, ownSide, ruleBadges, toast } from './adapter.js';
import { icon } from './icons.js';
import { LIMIT_SCOPE_LABELS, abilityBlockReason, tilt, unplayableReason } from './zoom.js';
import { browse } from './prompt_bridge.js';
import { adjustCanvases } from './effects.js';

// The reference table is 1000 units high. On short landscape devices use actual CSS
// pixels and split the benches across the two flanks, not a shrunken desktop stage.
export function geometry() {
    const compact = innerWidth > innerHeight && innerHeight < 570;
    const S = compact ? 1 : innerHeight / 1000;
    const W = innerWidth / S, H = innerHeight / S;
    const portrait = W < 860 && !compact;
    const narrow = Math.min(W, 1820);
    const front = compact ? Math.min(H * .22, W * .135) : portrait ? Math.min(134, W * .245) : 140 * clamp(W / 1240, .78, 1);
    const pileW = compact ? Math.min(H * .122, W * .059) : portrait ? Math.min(W * .105, 60) : Math.min(104, W * .067);
    return { S, W, H, compact, portrait, front, pileW,
        center: compact ? [H * .59, H * .24] : [568, 324],
        pileY: compact ? [H * .68, H * .23] : portrait ? [607, 248] : [664, 244],
        pileX: portrait ? W * .37 : narrow * .332,
        fieldX: compact ? W * .28 : portrait ? W * .345 : narrow * .268,
        panel: compact ? Math.min(1, H / 375) : portrait ? Math.min(.89, W / 640) : Math.min(1, W / 1340),
        hud: compact ? .81 : portrait ? Math.min(.8, W / 640) : Math.min(1.04, W / 1600),
    };
}
function table(node, board, x, y, w, pitch, z = 0) {
    const { H } = board;
    const d = y - H * .46, tangent = Math.tan(pitch * Math.PI / 180);
    const depth = (d * tangent + z) / (1 + d * tangent / 2400), inv = 1 - depth / 2400;
    Object.assign(node.style, { width: w * inv + 'px', height: w * inv * 1.395 + 'px',
        transform: `translate3d(${x * inv}px,${d * inv}px,${depth}px) translate(-50%,-50%) rotateX(${pitch}deg)` });
    return node;
}
function place(node, board, x, y, scale = 1) {
    node.style.left = board.W / 2 + x + 'px';
    node.style.top = y + 'px';
    node.style.setProperty('--ui', scale);
    return node;
}
// H/I/J transparency: effective max HP from the server projection, falling back to printed HP.
const numberValue = value => typeof value === 'number' && Number.isFinite(value) ? value : NaN;
function hpMax(mon) {
    const max = numberValue(mon?.max_hp);
    if (max > 0) return max;
    const base = numberValue(mon?.card?.hp);
    return Number.isFinite(base) && base > 0 ? base : 0;
}
function hpBonus(mon) {
    const bonus = numberValue(mon?.hp_bonus);
    if (Number.isFinite(bonus)) return bonus;
    const max = numberValue(mon?.max_hp);
    const base = numberValue(mon?.card?.hp);
    return Number.isFinite(max) && Number.isFinite(base) ? max - base : 0;
}
function hpTitle(mon) {
    const base = numberValue(mon?.card?.hp);
    const max = hpMax(mon);
    const bonus = hpBonus(mon);
    const parts = [`基礎 HP ${Number.isFinite(base) ? base : max}`];
    if (bonus) parts.push(`最大 HP ${max}（${bonus > 0 ? '+' : ''}${bonus}）`);
    for (const mod of Array.isArray(mon?.hp_modifiers) ? mon.hp_modifiers : []) {
        if (!mod || typeof mod !== 'object') continue;
        const delta = numberValue(mod.delta);
        const source = [mod.source_name, mod.label && `【${mod.label}】`].filter(Boolean).join('');
        if (source) parts.push(`${source}${Number.isFinite(delta) ? ` ${delta > 0 ? '+' : ''}${delta}` : ''}`);
    }
    return parts.join(' · ');
}
function hpBarFor(mon) {
    const max = hpMax(mon);
    const bar = hpBar({ ...mon, card: { ...mon.card, hp: max || mon.card.hp } });
    const bonus = hpBonus(mon);
    if (bonus) bar.append(el('em', 'hpBonus' + (bonus < 0 ? ' neg' : ''), (bonus > 0 ? '+' : '') + bonus));
    bar.title = hpTitle(mon);
    return bar;
}
const LOCK_LABELS = { item: '物品卡', supporter: '支援者卡', stadium: '競技場卡' };
function lockEntries(view) {
    const locks = view?.locks;
    if (!locks || typeof locks !== 'object') return [];
    const rows = [];
    for (const key of Object.keys(LOCK_LABELS)) {
        const lock = locks[key];
        if (!lock || typeof lock !== 'object' || lock.active === false) continue;
        const source = typeof lock.source_name === 'string' ? lock.source_name.trim() : '';
        rows.push({ key, text: `🔒 本回合封鎖${LOCK_LABELS[key]}${source ? `（${source}）` : ''}` });
    }
    return rows;
}
function lockBarFor(panel) {
    let bar = panel.querySelector('.lockBar');
    if (!bar) {
        bar = el('div', 'lockBar');
        bar.setAttribute('role', 'status');
        const anchor = panel.querySelector('#resources');
        if (anchor) panel.insertBefore(bar, anchor);
        else panel.append(bar);
    }
    return bar;
}
function overlays(mon, readyAbilities, lead, x, y, w, board) {
    const h = w * 1.29, scale = Math.min(1, Math.max(.72, w / (lead ? 138 : 106)));
    const add = (node, dx, dy, sc = scale) => $('tags').append(place(node, board, x + dx, y + dy, sc));
    if (lead || mon.total_damage) add(hpBarFor(mon), 0, -h * .51);
    if (mon.total_damage) add(el('span', 'dmgCounter' + (lead ? '' : ' benchDmg'), mon.total_damage), w * .4, -h * .32);
    if (readyAbilities.length) {
        const badge = el('span', 'abReady');
        badge.append(icon('spark'), w < 80 ? '特性' : '特性可用');
        const list = Array.isArray(mon.card?.abilities) ? mon.card.abilities : [];
        const infos = readyAbilities.map(a => list[a.ability_index]).filter(Boolean);
        const scopes = infos.map(a => a.limit_scope).filter(Boolean);
        if (scopes[0]) badge.dataset.limitScope = scopes[0];
        const tips = infos.map(a => [a.name, LIMIT_SCOPE_LABELS[a.limit_scope]].filter(Boolean).join(' · ')).filter(Boolean);
        if (tips.length) badge.title = tips.join(' / ');
        add(badge, lead ? -w * .58 : 0, lead ? -h * .3 : mon.total_damage ? h * .19 : -h * .48);
    }
    if (mon.attached_energy.length) {
        const dock = el('span', 'energyDock');
        const limit = w < 75 ? 2 : 4;
        dock.append(...mon.attached_energy.slice(0, limit).map(c => chip(element(c))));
        if (mon.attached_energy.length > limit) dock.append(el('b', '', '+' + (mon.attached_energy.length - limit)));
        add(dock, 0, h * .49);
    }
    for (const [i, c] of mon.attached_tools.entries()) {
        const tool = el('span', 'tool-badge');
        tool.append(face(c));
        add(tool, w * .44, h * .21 - i * 23);
    }
    mon.special_conditions.forEach((condition, i) => {
        const [label, cls] = conditions[condition] || [condition, ''];
        add(el('span', 'condBadge ' + cls, label), w * .46, -h * .13 + i * scale * 25);
    });
}
function pokemon(field, mon, lead, side, pos, board, ui) {
    const { x, y, w } = pos;
    const team = side ? 'enemy' : 'self';
    const pitch = side ? 20 : 22;
    if (!mon) {
        const slot = table(el('div', `slot ${team}`), board, x, y, w, pitch);
        if (!side) slot.append(icon('plus'));
        field.append(slot);
        return;
    }
    const { card, instance_id: id } = mon;
    const readyAbilities = abilities(ui.match, mon);
    const ready = readyAbilities.length > 0;
    const attack = !side && lead && action(ui.match, 'DECLARE_ATTACK');
    const cls = `piece ${team} ${lead ? 'lead active-slot' : 'bench bench-slot'}`;
    const b = button('', () => ui.clickMon(mon), cls, `${card.name}，${lead ? '戰鬥' : '備戰'}寶可夢，剩餘 ${mon.remaining_hp}/${hpMax(mon)} HP`);
    b.dataset.instanceId = id;
    b.classList.toggle('playable', Boolean(ready || attack));
    if (!side && !ready && Array.isArray(card.abilities) && card.abilities.length) {
        const blocked = card.abilities.map(a => abilityBlockReason(a, mon, ui.match, card)).find(Boolean);
        if (blocked) {
            b.title = `${card.name} · ${blocked}`;
            b.dataset.abilityStatus = blocked.includes('全場限1次') ? 'family_used' : 'used';
        }
    }
    for (const condition of mon.special_conditions) if (conditions[condition]) b.classList.add('cond-' + conditions[condition][1]);
    mon.evolution_stack.slice(0, -1).forEach((c, i, stack) => {
        const layer = el('span', 'evoLayer');
        const off = (stack.length - i) * 5;
        layer.style.transform = `translate3d(${-off}px,${-off}px,${-off}px)`;
        layer.append(face(c));
        b.append(layer);
    });
    if (mon.attached_energy.length) b.append(el('span', 'energyTab'));
    const marks = ruleBadges(card).filter(mark => mark !== 'ACE SPEC');
    b.append(face(card, lead || marks.length));
    if (marks.length) {
        const labels = { RADIANT: '光輝', TERA: '太晶', MEGA: '超級進化' };
        b.append(el('span', 'rule-badge', marks.map(v => labels[v] || v).join(' / ')));
    }
    field.append(table(b, board, x, y, w, pitch, lead ? 18 : 0));
    overlays(mon, readyAbilities, lead, x, y, w, board);
}
function piles(field, player, side, board, ui) {
    const { W, compact, portrait, pileX, pileY, pileW } = board;
    const y = pileY[side], w = pileW * (side ? .94 : 1), pitch = side ? 20 : 22;
    const sc = Math.max(.68, w / 103);
    const team = side ? 'enemy' : 'self';
    const px = compact ? (side ? .15 : -.41) * W : -pileX;
    const dx = compact ? (side ? .34 : -.2) * W : pileX;
    function badge(x, y, key, count) {
        const b = el('span', 'badge ' + (key === 'trophy' ? 'prize' : ''));
        b.append(icon(key), String(count));
        $('tags').append(place(b, board, x, y, sc));
    }
    const prizes = el('div', `prizeWrap ${team}`);
    prizes.setAttribute('aria-label', `${player.name}獎賞卡 ${player.prize_count} 張`);
    for (let i = 0; i < 6; i++) {
        const slot = el('span', 'prizeSlot');
        Object.assign(slot.style, { left: i % 2 * 52 + '%', top: Math.floor(i / 2) * 25 + '%', transform: `translateZ(${i}px)` });
        if (i < player.prize_count) slot.append(face());
        else slot.classList.add('empty');
        prizes.append(slot);
    }
    field.append(table(prizes, board, px, y, w * 1.45, pitch));
    badge(px, y + w * (compact && side ? .69 : .97), 'trophy', player.prize_count);
    const powers = el('div', 'vstarToken');
    for (const power of ['VSTAR', 'GX']) {
        const used = player.powers_used?.includes(power);
        const label = el('span', used ? 'used' : '', power);
        label.setAttribute('aria-label', `${power} ${used ? '已用' : '未用'}`);
        powers.append(label);
    }
    $('tags').append(place(powers, board, portrait ? px : px + w * (compact ? 1.28 : -1.25),
        portrait ? y - w * 1.22 : y + (side ? 1 : -1) * w * .46, sc * .86));
    for (const discard of [false, true]) {
        const x = dx + (discard ? .58 : -.55) * w;
        const count = discard ? player.discard.length : player.deck_count;
        const zone = discard ? '棄牌區' : '牌庫';
        const show = () => {
            if (discard) browse(player.name + ' · 棄牌區', [...player.discard].reverse(), c => ui.inspect(c));
            else if (!ui.openSearch()) toast(`牌庫剩餘 ${count} 張 · 只可依卡牌效果檢索`);
        };
        const b = button('', show, (discard ? 'piece bin ' : 'stock ') + team, `${player.name}${zone}，${count} 張`);
        const sheets = discard ? Math.min(3, count - 1) : Math.min(8, Math.ceil(count / 4));
        for (let i = 0; i < sheets; i++) {
            const sheet = el('i', 'sheet');
            sheet.style.transform = `translateZ(${(i - sheets) * 1.5}px) rotate(${discard ? i * 1.6 : 0}deg)`;
            b.append(sheet);
        }
        if (count) b.append(face(discard ? player.discard.at(-1) : null));
        else b.classList.add('empty-stock');
        field.append(table(b, board, x, y, w * (discard ? .96 : 1), pitch, 8));
        badge(x, y + w * .74, discard ? 'discard' : 'deck', count);
    }
}
function profile(player, side, ui) {
    const n = el('div', 'profile ' + (side ? 'enemy' : 'self'));
    n.classList.toggle('on', ui.match.status.waiting_for === player.player_id);
    const image = player.hand?.length ? button('', () => browse('手牌', player.hand, c => {
        $('modal').close();
        ui.inspect(c, null, ui.clickHand);
    }), 'portrait', '檢視手牌') : el('span', 'portrait');
    if (player.hand?.length) image.title = '檢視手牌';
    image.append(asset('ava' + side, player.name + '頭像'));
    const meta = el('div', 'meta');
    const top = el('div', 'topRow');
    top.append(el('strong', '', player.name), el('span', 'tier', player.player_id));
    const sub = el('div', 'subRow');
    for (const [key, num] of [['hand', player.hand_count], ['deck', player.deck_count], ['trophy', player.prize_count]]) {
        const count = el('span');
        count.append(icon(key), String(num));
        sub.append(count);
    }
    meta.append(top, sub);
    n.append(image, meta);
    $('profiles').append(n);
}
const normName = value => String(value || '').normalize('NFKC').replace(/[\s'’【】<>＜＞]/g, '').toLowerCase();
const RARE_CANDY_NAMES = new Set(['神奇糖果', 'rarecandy', 'ふしぎなアメ']);

function evolutionUnplayableReason(card, match) {
    const view = match?.view;
    if (!card || !view || view.phase !== 'MAIN' || view.pending_prompt) return '';
    const own = ownSide(match);
    if (view.active_player !== own) return '';
    const player = view.players?.[own];
    if (!player) return '';
    const board = [player.active, ...(Array.isArray(player.bench) ? player.bench : [])].filter(Boolean);
    const turn = numberValue(view.turn_number);
    const supertype = String(card.supertype || '').toLowerCase();
    const stage = String(card.stage || '').toLowerCase();
    const subtypes = Array.isArray(card.subtypes) ? card.subtypes.map(s => String(s || '').toLowerCase()) : [];

    // Rare Candy (item lock already checked by unplayableReason)
    if (RARE_CANDY_NAMES.has(normName(card.name))) {
        if (Number.isFinite(turn) && turn <= 2) return '先攻／後攻第一回合無法使用神奇糖果進化';
        const hand = Array.isArray(player.hand) ? player.hand : [];
        const hasStage2 = hand.some(c => {
            if (!c || String(c.supertype || '').toLowerCase() !== 'pokemon') return false;
            const st = String(c.stage || '').toLowerCase();
            return st === 'stage 2' || st === '2階進化';
        });
        if (!hasStage2) return '手牌沒有對應的 2 階進化卡，無法使用神奇糖果';
        const hasEligibleBasic = board.some(mon => {
            const st = String(mon?.card?.stage || '').toLowerCase();
            if (st !== 'basic' && st !== '基礎') return false;
            return mon.turn_played !== turn && mon.turn_evolved !== turn;
        });
        if (!hasEligibleBasic) return '場上沒有可進化的基礎寶可夢（基礎寶可夢需在上一回合即出場）';
        return '手牌沒有對應的 2 階進化卡或場上沒有可進化的基礎寶可夢';
    }

    // Evolution Pokémon (Stage 1 / Stage 2 / evolution with evolves_from_name)
    const isEvo = supertype === 'pokemon' && (
        stage === 'stage 1' || stage === 'stage 2' || stage === '1階進化' || stage === '2階進化'
        || subtypes.includes('stage 1') || subtypes.includes('stage 2')
        || Boolean(card.evolves_from_name)
    );
    if (!isEvo) return '';
    if (Number.isFinite(turn) && turn <= 2) return '先攻／後攻第一回合無法進化';
    const fromName = String(card.evolves_from_name || '').trim();
    if (fromName) {
        const fromKey = normName(fromName);
        const matchesBoard = board.filter(mon => normName(mon?.card?.name) === fromKey);
        if (matchesBoard.length) {
            if (matchesBoard.every(mon => mon.turn_played === turn)) {
                return `「${fromName}」本回合剛出場，下一回合才能進化`;
            }
            if (matchesBoard.every(mon => mon.turn_evolved === turn)) {
                return `「${fromName}」本回合已進化過，下一回合才能再進化`;
            }
        }
        return `場上沒有可進化的「${fromName}」（或本回合剛出場）`;
    }
    return '場上沒有可進化的目標（或本回合剛出場）';
}

function hand(player, opponent, board, ui) {
    const { W, H, compact, portrait } = board;
    const backs = $('opponent-hand');
    backs.replaceChildren();
    const ow = compact ? 50 : portrait ? W * .1 : Math.min(102, W * .082);
    const ogap = Math.min(ow * .74, (W * (portrait ? .28 : .36) - ow) / Math.max(1, opponent.hand_count - 1));
    for (let i = 0; i < opponent.hand_count; i++) {
        const d = i - (opponent.hand_count - 1) / 2;
        const back = el('span', 'hand enemy');
        back.style.setProperty('--r', d * -2.1 + 'deg');
        back.style.width = ow + 'px';
        back.style.height = ow * 1.395 + 'px';
        back.append(face());
        backs.append(place(back, board, d * ogap, compact ? -18 : 24 - ow * .45));
    }
    const tray = $('hand').firstElementChild;
    tray.replaceChildren();
    const n = player.hand_count;
    const w = compact ? Math.min(106, H * .25) : portrait ? Math.min(156, W * .215) : Math.min(152, W * .108);
    const range = W * (portrait ? .94 : compact ? .7 : .56);
    const gap = Math.min(w * .76, (range - w) / Math.max(n - 1, 1));
    const rail = gap < Math.max(w * .57, 42 / board.S);
    const width = rail ? range : w + (n - 1) * gap;
    Object.assign(tray.style, { width: width + 'px', height: (compact ? H * .209 : portrait ? 142 : 154) + 'px' });
    tray.classList.toggle('rail', rail);
    for (let i = 0; i < n; i++) {
        const card = player.hand?.[i];
        const d = i - (n - 1) / 2;
        const acts = card ? handActions(ui.match, card) : [];
        const b = card ? button('', () => {
            const acts = handActions(ui.match, card);
            if (!acts.length && !ui.onBoard) {
                const reason = unplayableReason(card, ui.match) || evolutionUnplayableReason(card, ui.match);
                if (reason) toast(reason);
            }
            ui.clickHand(card);
        }, 'hand-item', card.name) : el('span', 'hand-item');
        const spread = rail ? Math.max(w * .8, 56) : gap;
        b.style.width = (i === n - 1 ? w : spread) + 'px';
        b.style.left = i * spread + 'px';
        b.style.setProperty('--card-w', w + 'px');
        b.style.setProperty('--angle', (rail ? 0 : d * 15 / Math.max(n, 3)) + 'deg');
        b.style.top = 12 + (rail ? 0 : Math.pow(d / Math.max(n / 2, 2), 2) * w * .17) + 'px';
        b.append(face(card, Boolean(card)));
        if (card) {
            b.dataset.instanceId = card.instance_id;
            b.title = card.support_status === 'unimplemented'
                ? `${card.name} · 效果尚未實裝 · 右鍵或長按檢視`
                : `${card.name} · 右鍵或長按檢視`;
            if (card.support_status === 'unimplemented') {
                const flag = el('span', 'supportFlag', '未實裝');
                flag.title = '此卡效果尚未實裝，目前僅支援基礎卡面與印刷傷害';
                b.append(flag);
            }
            b.oncontextmenu = e => { e.preventDefault(); ui.inspect(card, null, ui.clickHand); };
            b.onkeydown = e => { if (e.key === 'i') ui.inspect(card, null, ui.clickHand); };
            if (acts.length) {
                b.classList.add('playable');
                b.append(el('span', 'hand-action', handLabels[acts[0].type]));
                b.onpointerdown = e => startDrag(e, b, card, acts, board, ui);
            }
        }
        tray.append(b);
    }
}
let cancelDrag;
function startDrag(e, b, card, acts, board, ui) {
    if (e.button !== 0 || !e.isPrimary || document.body.ariaBusy === 'true') return;
    const targeted = acts.some(a => a.target_id);
    const ghost = el('span', 'drag-ghost');
    ghost.append(face(card));
    const drop = $('playDrop');
    function move(ev) {
        if (ev.pointerId !== e.pointerId) return;
        if (!ghost.isConnected) {
            if (Math.hypot(e.clientX - ev.clientX, e.clientY - ev.clientY) < 9) return;
            if (b.parentElement.classList.contains('rail') && Math.abs(e.clientY - ev.clientY) < 9) return;
            $('flying').append(ghost);
            b.classList.add('dragging');
            b.setPointerCapture(e.pointerId);
            ui.target(targeted ? card : null);
            drop.hidden = targeted;
        }
        place(ghost, board, ev.clientX / board.S - board.W / 2, ev.clientY / board.S);
    }
    function finish(ev) {
        if (ev && ev.pointerId !== e.pointerId) return;
        window.removeEventListener('pointermove', move);
        window.removeEventListener('pointerup', finish);
        window.removeEventListener('pointercancel', finish);
        window.removeEventListener('blur', abort);
        cancelDrag = null;
        if (!ghost.isConnected) return;
        b.classList.remove('dragging');
        const box = drop.getBoundingClientRect();
        drop.hidden = true;
        ghost.remove();
        const valid = ev?.type === 'pointerup';
        const id = valid && document.elementFromPoint(ev.clientX, ev.clientY)?.closest('.target-eligible')?.dataset.instanceId;
        const inZone = valid && ev.clientX >= box.left && ev.clientX <= box.right && ev.clientY >= box.top && ev.clientY <= box.bottom;
        const cmd = targeted ? acts.find(a => a.target_id === id) : inZone && acts[0];
        ui.target(null);
        b.onclick = null;
        setTimeout(() => { b.onclick = () => ui.clickHand(card); }, 0);
        if (cmd) ui.submit(cmd);
        else if (!options.still) b.animate([{ translate: '0 -28px' }, { translate: '0 0' }], 180);
    }
    const abort = () => finish();
    cancelDrag = abort;
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', finish);
    window.addEventListener('pointercancel', finish);
    window.addEventListener('blur', abort);
}
export function renderStage(ui) {
    cancelDrag?.();
    const board = geometry();
    const { S, W, H, front, compact, portrait } = board;
    const { match } = ui;
    const { view, mode, status } = match;
    const own = ownSide(match), player = view.players[own], opponent = view.players[other(own)];
    const stage = $('stage');
    Object.assign(stage.style, { width: W + 'px', height: H + 'px', transform: `scale(${S})` });
    stage.style.setProperty("--stage-scale", S);
    stage.classList.toggle('compact', compact);
    stage.classList.toggle('portraitMode', portrait);
    stage.style.setProperty('--hud', board.hud);
    stage.style.setProperty('--msg', compact ? .72 : Math.min(W / 690, 1.1));
    for (const id of ['plane', 'tags', 'profiles']) $(id).replaceChildren();
    adjustCanvases(board);
    for (const side of [1, 0]) {
        const p = side ? opponent : player;
        const field = el('section', side ? 'opponent-field' : 'player-field');
        field.setAttribute('aria-label', p.name);
        $('plane').append(field);
        const n = p.max_bench_size;
        const gap = compact ? W * .417 / n : portrait ? Math.min(120, W * .91 / n) : Math.min(140, W * .478 / n);
        const fill = n > 5 && (portrait || compact) ? .96 : compact ? .89 : .81;
        const back = Math.min(compact ? H * .167 : portrait ? 90 : 102, gap * fill);
        for (let i = 0; i < n; i++) {
            const x = (i - (n - 1) / 2) * gap * (side ? .95 : 1) + (compact ? W * (side ? -.276 : .276) : 0);
            const y = compact ? H * (side ? .245 : .66) : side ? 144 : 748;
            pokemon(field, p.bench[i], false, side, { x, y, w: back * (side ? .95 : 1) }, board, ui);
        }
        pokemon(field, p.active, true, side, { x: 0, y: board.center[side], w: front * (side ? .95 : 1) }, board, ui);
        piles(field, p, side, board, ui);
        profile(p, side, ui);
    }
    const stadium = view.stadium, use = action(match, 'USE_STADIUM');
    const field = stadium ? button('', () => ui.inspect(stadium), 'piece field' + (use ? ' playable' : ''), stadium.name) : el('div', 'zoneEmpty');
    if (stadium) field.append(face(stadium));
    else field.append(icon('field'), el('span', '', '競技場'));
    const sw = compact ? H * .118 : portrait ? Math.min(82, W * .16) : Math.min(102, W * .072);
    $('plane').append(table(field, board, -board.fieldX, H * .46, sw, 20));
    if (stadium) {
        const tag = use ? button('發動 · ' + stadium.name, () => ui.submit(use), 'tag usable') : el('span', 'tag', stadium.name);
        $('tags').append(place(tag, board, -board.fieldX + (compact ? sw * 1.8 : 0), H * .46 + (compact ? 0 : sw * .77), Math.max(.85, sw / 102)));
    }
    hand(player, opponent, board, ui);
    const panel = stage.querySelector('.turnPanel');
    place(panel, board, compact ? W * .265 : portrait ? W * .337 : Math.min(W, 1820) * .355, H * (compact ? .44 : .45), board.panel);
    const over = view.phase === 'GAME_OVER';
    const who = view.players[status.waiting_for]?.name;
    const turnOwner = view.players[view.active_player]?.name;
    $('turn-banner').textContent = over ? (view.winner ? `${view.players[view.winner].name} 勝出` : '平手') : `T${view.turn_number} · ${turnOwner || '準備中'}`;
    const marks = [['能量', 'energy_attached'], ['支援', 'supporter_played'], ['撤退', 'retreated'], ['場地', 'stadium_played']];
    $('resources').replaceChildren(...marks.map(([title, key]) => {
        const spent = player[key + '_this_turn'];
        const n = el('span', 'resChip' + (spent ? ' spent' : ''), title);
        n.setAttribute('aria-label', title + (spent ? '已用' : '未用'));
        return n;
    }));
    const lockBar = lockBarFor(panel);
    const locks = lockEntries(view);
    lockBar.replaceChildren(...locks.map(lock => {
        const node = el('span', 'lockChip', lock.text);
        node.dataset.lock = lock.key;
        return node;
    }));
    lockBar.hidden = !locks.length;
    $('viewers').hidden = mode !== 'hotseat';
    for (const b of $('viewers').children) b.setAttribute('aria-pressed', b.dataset.viewer === (match.viewer_player_id || 'spectator'));
    $('redeal-btn').hidden = mode !== 'solo_practice';
    $('exhibition').hidden = mode !== 'bot_vs_bot';
    $('ai-bubble').hidden = !who || status.waiting_for === match.viewer_player_id;
    $('ai-bubble').textContent = `${who || ''}${view.pending_prompt ? ' 選擇中…' : ' 行動中…'}`;
    const dock = $('action-dock');
    dock.replaceChildren();
    for (const cmd of match.legal_actions.filter(a => a.type === 'DECLARE_ATTACK')) {
        const atk = player.active.card.attacks[cmd.attack_index];
        const b = button(atk.name, () => ui.submit(cmd), 'attack-btn quick');
        b.append(el('b', '', atk.damage_preview?.estimated_damage));
        dock.append(b);
    }
    const pass = action(match, 'PASS_TURN');
    if (pass) {
        const end = button('結束回合', () => ui.submit(pass), 'turn');
        end.append(icon('next'));
        dock.append(end);
    } else if (over) dock.append(button('對戰結果', ui.log, 'turn'));
    else if (status.bot_pending && mode !== 'bot_vs_bot') dock.append(button('略過演出', ui.skip, 'turn'));
    else if (action(match, 'RESPOND_PROMPT') && !ui.onBoard) dock.append(button('繼續選擇', ui.openSearch, 'turn'));
    return board;
}
$('stage').addEventListener('pointermove', e => {
    const n = e.target.closest('.piece, .hand-item');
    if (n) tilt(n, e);
});
