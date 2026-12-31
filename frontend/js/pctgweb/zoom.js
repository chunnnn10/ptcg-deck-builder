import { $, abilities, action, button, chip, clamp, conditions, el, element, face, handActions, handLabels,
    options, pigment, ruleBadges } from './adapter.js';
import { icon } from './icons.js';

const dock = $('side-dock');
const inspector = $('inspector-content');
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
function skill(item, legal, submit, ability) {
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
    if (!ability) header.append(el('b', 'dmgVal', preview?.estimated_damage ?? `${item.damage_base ?? ''}${item.damage_modifier || ''}`));
    b.append(header);
    if (item.effect) b.append(el('p', '', item.effect));
    if (preview) {
        const notes = [`預估 ${preview.estimated_damage}`, preview.modifier_text, preview.will_ko && '可氣絕', !preview.energy_ready && '能量不足'];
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
    for (const [i, a] of (card.abilities || []).entries()) moves.append(skill(a, skills.find(s => s.ability_index === i), submit, true));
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
        if (!info.childNodes.length) info.append(`HP ${mon?.remaining_hp ?? card.hp} / ${card.hp}`);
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
        if (current.hp) {
            const hp = el('div', 'hpTag3d');
            hp.append(el('small', '', 'HP'), String(live?.remaining_hp ?? current.hp), chip(element(current)));
            model.append(hp);
        }
        if (live?.total_damage) model.append(el('div', 'dmgCounter', live.total_damage));
        if (live?.attached_energy.length) {
            const dock = el('div', 'focusEnergy');
            for (const c of live.attached_energy.slice(0, 6)) dock.append(chip(element(c)));
            if (live.attached_energy.length > 6) dock.append(el('b', '', '+' + (live.attached_energy.length - 6)));
            model.append(dock);
        }
        const moves = panel(current, live, match, submit, playHand);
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
