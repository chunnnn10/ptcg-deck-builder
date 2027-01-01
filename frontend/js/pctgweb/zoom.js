import { $, abilities, action, button, chip, clamp, conditions, el, element, face, handActions, handLabels,
    options, pigment, ruleBadges } from './adapter.js';
import { icon } from './icons.js';

const dock = $('side-dock');
const inspector = $('inspector-content');
// H/I/J transparency: server-projected support status, locks and dynamic max HP.
// Every new field is optional so the UI degrades cleanly against older projections.
const CLAUSE_REASONS = { no_template: '效果文字未編譯', needs_op: '引擎原語未實裝', ambiguous: '效果文字有多種解讀' };
const CLAUSE_SOURCES = { trainer: '訓練家', ability: '特性', attack: '招式', energy: '能量' };
export const LIMIT_SCOPE_LABELS = {
    per_copy: '每隻每回合限1次',
    player_wide: '全場同名每回合限1次',
    unlimited: '每回合不限次數',
    passive: '常駐效果',
};
const LIMIT_SCOPE_STYLES = {
    per_copy: 'background:rgba(15,23,42,.78);color:#e2e8f0;border:1px solid rgba(148,163,184,.55)',
    player_wide: 'background:rgba(120,53,15,.88);color:#fef3c7;border:1px solid rgba(251,191,36,.6)',
    unlimited: 'background:rgba(6,78,59,.86);color:#d1fae5;border:1px solid rgba(52,211,153,.6)',
    passive: 'background:rgba(30,58,138,.84);color:#dbeafe;border:1px solid rgba(147,197,253,.55)',
};
const numberValue = value => typeof value === 'number' && Number.isFinite(value) ? value : NaN;
const lowerText = value => String(value || '').toLowerCase();

export function abilityBlockReason(item, mon, match, card = null) {
    if (!item || !match?.view) return '';
    if (item.supported === false || item.limit_scope === 'passive' || item.limit_scope === 'unlimited') return '';
    const view = match.view;
    const own = match.viewer_player_id || 'P1';
    const player = view.players?.[own];
    if (!player || view.active_player !== own || view.phase !== 'MAIN') return '';
    const isOwnMon = Boolean(mon && (player.active === mon || (Array.isArray(player.bench) && player.bench.includes(mon))));
    const isOwnCard = isOwnMon || Boolean(card && ownedByViewer(card, match));
    if (!isOwnCard) return '';
    const fam = item.once_family;
    if (fam && view.once_family_used && view.once_family_used[fam]) {
        return '本回合已使用過同名特性（全場限1次）';
    }
    if (isOwnMon && mon.ability_used_this_turn) {
        return '此寶可夢本回合已使用過特性';
    }
    return '';
}

export function hpInfo(card, mon) {
    const base = numberValue(card?.hp);
    const max = numberValue(mon?.max_hp);
    const effective = Number.isFinite(max) && max > 0 ? max : base;
    let bonus = numberValue(mon?.hp_bonus);
    if (!Number.isFinite(bonus)) bonus = Number.isFinite(max) && Number.isFinite(base) ? max - base : 0;
    if (!Number.isFinite(bonus)) bonus = 0;
    const remaining = numberValue(mon?.remaining_hp);
    return { base, max: effective, bonus,
        remaining: Number.isFinite(remaining) ? remaining : Number.isFinite(effective) ? effective : 0 };
}

function lockActive(lock) {
    return Boolean(lock && typeof lock === 'object' && lock.active !== false);
}

export function unplayableReason(card, match) {
    if (!card || !match?.view) return '';
    const view = match.view;
    const own = match.viewer_player_id || 'P1';
    const player = view.players?.[own];
    if (!player) return '';
    const name = card.name || '此卡';
    const supertype = lowerText(card.supertype);
    const trainerType = lowerText(card.trainer_type);
    const subtypes = Array.isArray(card.subtypes) ? card.subtypes.map(lowerText) : [];
    const isTrainer = supertype === 'trainer' ||
        ['item', 'supporter', 'stadium', 'pokémon tool', 'pokemon tool'].includes(trainerType);
    const isItem = trainerType === 'item' || subtypes.includes('item');
    const isSupporter = trainerType === 'supporter' || subtypes.includes('supporter');
    const isStadium = trainerType === 'stadium' || subtypes.includes('stadium');
    const isEnergy = supertype === 'energy' || card.is_basic_energy === true ||
        subtypes.includes('basic energy') || subtypes.includes('special energy');
    const isBasicPokemon = supertype === 'pokemon' && (lowerText(card.stage) === 'basic' || subtypes.includes('basic'));
    const sourceName = lock => typeof lock?.source_name === 'string' ? lock.source_name.trim() : '';
    if (isTrainer && card.support_status === 'unimplemented') {
        return `『${name}』效果尚未實裝，暫時無法打出`;
    }
    if (isBasicPokemon) {
        const bench = Array.isArray(player.bench) ? player.bench.length : 0;
        const max = numberValue(player.max_bench_size);
        if (Number.isFinite(max) && bench >= max) return `備戰區已滿（${bench}/${max}），無法再放置基礎寶可夢`;
    }
    if (isItem && lockActive(view.locks?.item)) {
        return `本回合受『${sourceName(view.locks.item) || '對手'}』效果封鎖，無法使用物品卡`;
    }
    if (isSupporter) {
        if (lockActive(view.locks?.supporter)) {
            return `本回合受『${sourceName(view.locks.supporter) || '對手'}』效果封鎖，無法使用支援者卡`;
        }
        if (player.supporter_played_this_turn) return '本回合已經使用過支援者卡';
        if (view.turn_number === 1 && view.first_player === own) return '先攻第 1 回合不能使用支援者卡';
    }
    if (isStadium) {
        if (lockActive(view.locks?.stadium)) {
            return `本回合受『${sourceName(view.locks.stadium) || '對手'}』效果封鎖，無法使用競技場卡`;
        }
        if (player.stadium_played_this_turn) return '本回合已經使用過競技場卡';
    }
    if (isEnergy && player.energy_attached_this_turn) return '本回合已經附加過能量';
    return '';
}

function unsupportedClauses(card) {
    const list = card?.unsupported_clauses;
    return Array.isArray(list) ? list.filter(item => item && (item.text || item.label)) : [];
}

function supportNotice(card) {
    const status = card?.support_status;
    if (status !== 'unimplemented' && status !== 'partial') return null;
    const clauses = unsupportedClauses(card);
    const box = el('div', 'supportNotice ' + (status === 'unimplemented' ? 'none' : 'partial'));
    box.setAttribute('role', 'note');
    box.append(el('strong', '', status === 'unimplemented' ? '此卡效果尚未實裝' : '部分效果已實裝'));
    if (status === 'unimplemented') box.append(el('span', 'supportHint', '目前僅支援基礎卡面／印刷傷害'));
    if (clauses.length) {
        box.append(el('span', 'supportHint', status === 'unimplemented' ? '未實裝條文：' : '尚未實裝的條文：'));
        const list = el('ul', 'clauseList');
        for (const clause of clauses) {
            const row = el('li');
            const label = clause.label || CLAUSE_SOURCES[clause.source] || '';
            if (label) row.append(el('b', '', label));
            if (clause.text) row.append(el('span', '', String(clause.text)));
            if (clause.reason) row.append(el('em', '', CLAUSE_REASONS[clause.reason] || String(clause.reason)));
            list.append(row);
        }
        box.append(list);
    }
    return box;
}

const safeActions = (match, card) => Array.isArray(match?.legal_actions) ? handActions(match, card) : [];

function ownedByViewer(card, match) {
    const own = match?.viewer_player_id || 'P1';
    const hand = match?.view?.players?.[own]?.hand;
    return Array.isArray(hand) && hand.some(item => item?.instance_id && item.instance_id === card?.instance_id);
}
export function closeDrawer() {
    dock.close();
    inspector.replaceChildren();
    $('log').replaceChildren();
}
$('close-drawer').onclick = closeDrawer;
dock.oncancel = closeDrawer;
dock.onclick = e => { if (e.target === dock || e.target === inspector) closeDrawer(); };
function openDrawer(log) {
    dock.className = log ? 'logDrawer' : 'zoomLayer';
    $('journal').hidden = !log;
    $('tab-log').hidden = inspector.hidden = log;
    if (!dock.open) dock.showModal();
}
export function showLog(view) {
    inspector.replaceChildren();
    const list = $('log');
    list.replaceChildren();
    for (const event of view.event_log) {
        const row = el('li', event.category);
        row.append(el('small', '', `T${event.turn}`));
        const art = el('div', 'event-thumb');
        if (event.card_name) art.append(face({ ...event, name: event.card_name }));
        else if (event.target_name) art.append(face({ name: event.target_name, image_url: event.target_image_url,
            remote_image_url: event.target_remote_image_url }));
        else art.append(icon(event.type === 'PRIZE' ? 'trophy' : 'flag'));
        row.append(art, el('span', '', event.text_zh));
        list.append(row);
    }
    openDrawer(true);
    list.onscroll = () => list.classList.toggle('scrolled', list.scrollTop > 0);
    list.scrollTop = list.scrollHeight;
    list.onscroll();
}
export function tilt(node, e) {
    if (options.still) return;
    const r = node.getBoundingClientRect();
    const x = clamp((e.clientX - r.left) / r.width, 0, 1);
    const y = clamp((e.clientY - r.top) / r.height, 0, 1);
    node.style.setProperty('--mx', x * 100 + '%');
    node.style.setProperty('--my', y * 100 + '%');
    node.style.setProperty('--ry', (x - .5) * 28 + 'deg');
    node.style.setProperty('--rx', (y - .5) * -23 + 'deg');
    node.style.setProperty('--shine', 20 + x * 44 + '%');
}
function skill(item, legal, submit, ability, blockNote = '') {
    const cls = 'skillBtn ' + (ability ? 'power ability-btn' : 'attack-btn');
    const b = button('', () => submit(legal), cls + (legal ? ' ready' : ''));
    b.disabled = !legal;
    b.setAttribute('aria-disabled', !legal);
    const header = el('header');
    const preview = item.damage_preview;
    if (ability) header.append(el('em', '', '特性'));
    else {
        const pay = el('span', 'pay');
        pay.append(...(item.energy_cost || []).map(chip));
        header.append(pay);
    }
    header.append(item.name);
    if (item.supported === false) header.append(el('span', 'unsupportedTag', '效果未實裝'));
    if (ability && item.limit_scope && LIMIT_SCOPE_LABELS[item.limit_scope]) {
        const tag = el('span', 'abilityScopeTag', LIMIT_SCOPE_LABELS[item.limit_scope]);
        tag.dataset.limitScope = item.limit_scope;
        tag.style.cssText = 'align-self:center;flex:none;margin-left:auto;padding:2px 7px;border-radius:999px;font-size:11px;font-weight:800;white-space:nowrap;text-shadow:none;'
            + (LIMIT_SCOPE_STYLES[item.limit_scope] || '');
        header.append(tag);
    }
    if (!ability) header.append(el('b', 'dmgVal', preview?.estimated_damage ?? `${item.damage_base ?? ''}${item.damage_modifier || ''}`));
    b.append(header);
    if (item.effect) b.append(el('p', '', item.effect));
    if (ability && !legal && blockNote) {
        const note = el('p', 'ability-limit-note', blockNote);
        note.style.cssText = 'margin:0 6px 6px;padding:4px 8px;border-radius:7px;font-size:12px;font-weight:800;color:#92400e;background:#fef3c7;border:1px solid rgba(217,119,6,.35)';
        b.append(note);
    }
    if (preview) {
        const notes = [`預估 ${preview.estimated_damage}`, preview.modifier_text, preview.will_ko && '可氣絕', !preview.energy_ready && '能量不足',
            Array.isArray(preview.unsupported_effects) && preview.unsupported_effects.length && '效果未實裝（傷害已計）'];
        const description = el('p', 'damage-preview', notes.filter(Boolean).join(' · '));
        description.dataset.estimatedDamage = preview.estimated_damage;
        b.append(description);
    }
    return b;
}
function panel(card, mon, match, submit, playHand) {
    const moves = el('div', 'moves');
    const mine = match.view.players[match.viewer_player_id];
    const active = mon && mine?.active === mon;
    const skills = mon ? abilities(match, mon) : [];
    for (const [i, a] of (card.abilities || []).entries()) {
        const legal = skills.find(s => s.ability_index === i);
        const blockNote = legal ? '' : abilityBlockReason(a, mon, match, card);
        moves.append(skill(a, legal, submit, true, blockNote));
    }
    for (const [i, a] of (card.attacks || []).entries()) {
        const legal = active && match.legal_actions.find(s => s.type === 'DECLARE_ATTACK' && s.attack_index === i);
        moves.append(skill(a, legal, submit, false));
    }
    if (card.hp) {
        const withdraw = el('div', 'withdraw');
        const info = el('div', 'miniMeta');
        for (const [label, items] of [['弱點', card.weaknesses], ['抵抗', card.resistances]]) {
            for (const item of items || []) info.append(label, chip(item.type), item.value);
        }
        const hp = hpInfo(card, mon);
        info.append(`HP ${hp.remaining} / ${hp.max}`);
        if (hp.bonus) info.append(el('em', 'hpBonus' + (hp.bonus < 0 ? ' neg' : ''), (hp.bonus > 0 ? '+' : '') + hp.bonus));
        const legal = active && action(match, 'RETREAT');
        const cost = mon?.effective_retreat_cost ?? card.retreat_cost ?? 0;
        const retreat = button(`撤退 ${cost}`, () => submit(legal), legal ? 'primary' : '');
        retreat.disabled = !legal;
        for (let i = 0; i < Math.min(cost, 4); i++) retreat.append(chip('Colorless'));
        withdraw.append(info, retreat);
        moves.append(withdraw);
    }
    const command = match.view.stadium === card ? action(match, 'USE_STADIUM') : active && action(match, 'RETURN_DOLL');
    const hand = playHand && handActions(match, card)[0];
    if (!mon && !hand && ownedByViewer(card, match) && !safeActions(match, card).length) {
        const reason = unplayableReason(card, match);
        if (reason) moves.append(el('div', 'rule-text blockReason', `目前無法打出：${reason}`));
    }
    if (command || hand) {
        const b = button(hand ? handLabels[hand.type] : command.type === 'USE_STADIUM' ? '發動競技場' : '收回人偶',
            () => { closeDrawer(); if (hand) playHand(card); else submit(command); }, 'turn');
        moves.append(b);
    }
    const status = mon?.special_conditions.map(c => conditions[c]?.[0] || c).join('、');
    const text = [status, card.effect_text, card.rule_text].filter(Boolean).join(' · ');
    if (text) moves.append(el('div', 'rule-text', text));
    return moves;
}
export function zoom({ card, mon, match, submit, playHand }) {
    const stack = mon ? [...mon.evolution_stack].reverse().concat(mon.attached_tools, mon.attached_energy) : [card];
    let printed = false;
    function display(index) {
        const current = stack[index];
        const live = index === 0 ? mon : null;
        const frame = el('div', 'zoomFrame');
        const model = el('div', 'zoomCard holo');
        frame.style.setProperty('--glow', pigment(element(current)));
        model.append(face(current, true));
        model.onpointermove = e => tilt(model, e);
        model.onpointerleave = () => model.removeAttribute('style');
        const title = el('h3', '', current.name);
        const details = [current.subtype_label, ...ruleBadges(current), current.set_code, current.set_number].filter(Boolean);
        title.append(el('small', '', details.join(' · ')));
        if (current.mega === true || current.prize_value === 3) {
            model.append(el('span', 'megaBadge', '超級進化 ex · 氣絕對手取 3 張獎賞卡'));
        }
        if (current.hp) {
            const hp = hpInfo(current, live);
            const tag = el('div', 'hpTag3d');
            tag.append(el('small', '', 'HP'), String(hp.remaining));
            if (Number.isFinite(hp.max) && (hp.max !== hp.base || hp.bonus)) {
                tag.append(el('small', 'hpMax', '/' + hp.max));
            }
            if (hp.bonus) {
                tag.append(el('small', 'hpBonus' + (hp.bonus < 0 ? ' neg' : ''), (hp.bonus > 0 ? '+' : '') + hp.bonus));
            }
            tag.append(chip(element(current)));
            model.append(tag);
        }
        if (current.support_status === 'unimplemented' || current.support_status === 'partial') {
            model.append(el('span', 'supportRibbon ' + (current.support_status === 'unimplemented' ? 'none' : 'partial'),
                current.support_status === 'unimplemented' ? '效果未實裝' : '部分效果未實裝'));
        }
        if (live?.total_damage) model.append(el('div', 'dmgCounter', live.total_damage));
        if (live?.attached_energy.length) {
            const dock = el('div', 'focusEnergy');
            for (const c of live.attached_energy.slice(0, 6)) dock.append(chip(element(c)));
            if (live.attached_energy.length > 6) dock.append(el('b', '', '+' + (live.attached_energy.length - 6)));
            model.append(dock);
        }
        const moves = panel(current, live, match, submit, playHand);
        const notice = supportNotice(current);
        if (notice) moves.prepend(notice);
        frame.append(title, model, moves);
        if (stack.length > 1) {
            const strip = el('div', 'attachStrip');
            strip.append(el('small', '', '疊層 / 附加'));
            stack.forEach((c, i) => {
                const b = button('', () => display(i), `attachThumb${index === i ? ' sel' : ''}`, c.name);
                b.append(face(c));
                strip.append(b);
            });
            frame.append(strip);
        }
        const controls = el('div', 'viewerBtns');
        const toggle = button('', () => { printed = !printed; togglePrint(); }, 'round print-toggle');
        function togglePrint() {
            frame.classList.toggle('printed', printed);
            toggle.setAttribute('aria-pressed', printed);
            toggle.replaceChildren(icon(printed ? 'eyeOff' : 'eye'), printed ? '顯示詳情' : '純卡面');
        }
        togglePrint();
        controls.append(toggle);
        if (stack.length > 1) for (const dir of [-1, 1]) {
            const b = button('', () => display((index + dir + stack.length) % stack.length), 'round', dir < 0 ? '上一張' : '下一張');
            b.append(icon(dir < 0 ? 'chevL' : 'chevR'));
            controls.append(b);
        }
        frame.append(controls);
        inspector.replaceChildren(frame);
        openDrawer(false);
        const sel = frame.querySelector('.sel');
        if (sel) sel.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
    display(0);
}
