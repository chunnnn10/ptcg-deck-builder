import { $, button, el, chip, face, element, options } from './adapter.js';
import { icon } from './icons.js';

const zones = { hand: '手牌', discard: '棄牌區', deck: '牌庫', prizes: '獎賞卡', attached_energy: '附加能量' };
const modal = $('modal');
const strip = $('choices');
const left = modal.querySelector('.left');
const right = modal.querySelector('.right');
function arrows() {
    left.disabled = strip.scrollLeft < 2;
    right.disabled = strip.scrollWidth - strip.clientWidth - strip.scrollLeft < 2;
}
strip.onscroll = arrows;
strip.onanimationend = arrows;
new ResizeObserver(arrows).observe(strip);
for (const dir of [-1, 1]) (dir < 0 ? left : right).onclick = () => strip.scrollBy({
    left: dir * strip.clientWidth * .85, behavior: options.still ? 'instant' : 'smooth'
});
$('close').onclick = () => modal.close();
export function clearPrompt() {
    modal.close();
    // Do not retain the previous seat's hand or prompt options on a viewer change.
    for (const id of ['choices', 'picked', 'prompt-controls', 'modal-title', 'zone']) $(id).replaceChildren();
}
function show(title, zone, type) {
    modal.className = 'searchLayer ' + type;
    $('modal-title').replaceChildren(icon('deck'), title);
    $('zone').textContent = zone;
    for (const id of ['choices', 'picked', 'prompt-controls']) $(id).replaceChildren();
    $('modal-error').hidden = true;
    if (!modal.open) modal.showModal();
    strip.scrollLeft = 0;
    requestAnimationFrame(arrows);
}
function candidate(card, click, i) {
    const b = button('', click, 'candidate', card?.name);
    b.style.setProperty('--j', Math.min(i, 8));
    b.append(face(card), el('b', 'copies', card?.name || '未公開卡牌'));
    return b;
}
// Only public zones or cards included in this viewer's prompt are ever enumerated.
export function browse(title, cards, inspect) {
    const count = cards.reduce((sum, c) => sum + (Number(c.count) || 1), 0);
    show(title, `${count} 張`, 'browse');
    cards.forEach((c, i) => {
        const b = candidate(c, () => inspect ? inspect(c) : preview(c), i);
        if (c.count) b.lastChild.append(' ×' + c.count);
        strip.append(b);
    });
    function preview(c) {
        const slot = el('span', 'picked');
        slot.append(face(c));
        $('picked').replaceChildren(slot, c.name, `×${c.count || 1}`);
    }
    $('prompt-controls').append(!count ? '此區沒有公開卡牌' : inspect ? '點選卡牌以放大檢視' : '點選卡牌查看數量');
    if (count && !inspect) preview(cards[0]);
}
export function selectionFor(q) {
    const ids = new Set();
    const { different_types, required_units = 0 } = q.metadata || {};
    const selected = () => q.options.filter(o => ids.has(o.id));
    const units = () => selected().reduce((n, o) => n + (o.units ?? 1), 0);
    function allowed(o) {
        return ids.has(o.id) || (ids.size < q.max_select && (!required_units || units() < required_units)
            && (!different_types || !selected().some(s => s.element === o.element)));
    }
    function valid() {
        if (ids.size === 0) return q.allow_pass && q.min_select === 0;
        if (ids.size < q.min_select || ids.size > q.max_select) return false;
        const total = units();
        return !required_units || (total >= required_units && selected().every(o => total - (o.units ?? 1) < required_units));
    }
    function toggle(o) {
        if (ids.has(o.id)) ids.delete(o.id);
        else if (allowed(o)) ids.add(o.id);
    }
    const counter = () => required_units ? `${units()} / ${required_units} 能量` : `${ids.size} / ${q.max_select}`;
    return { ids, allowed, valid, toggle, counter };
}
export function promptCards(q, player, respond) {
    const textOnly = ['CHOOSE_MULLIGAN_DRAW', 'CHOOSE_OPTION'].includes(q.prompt_type);
    const { zone, different_types } = q.metadata || {};
    const pick = selectionFor(q);
    const cards = [...(player.hand || []), ...player.discard, ...[player.active, ...player.bench].flatMap(m => m?.attached_energy || [])];
    const cardFor = o => o.card || cards.find(c => c.instance_id === o.id);
    show(q.title_zh, zones[zone] || '', textOnly ? 'options' : 'selecting');
    const count = el('span', 'pickedCount');
    const confirm = button('確定', () => { if (pick.valid()) respond([...pick.ids]); }, 'confirm');
    const controls = $('prompt-controls');
    if (!textOnly) {
        controls.append(different_types ? '選擇不同屬性' : q.min_select === q.max_select ? `選擇 ${q.min_select} 張` : `選擇 ${q.min_select}–${q.max_select} 張`, count);
        if (q.allow_pass) controls.append(button('略過', () => respond([]), 'pass'));
        controls.append(confirm);
    }
    const toggle = o => { pick.toggle(o); update(); };
    q.options.forEach((o, i) => {
        const c = cardFor(o);
        const b = textOnly ? button(o.label || o.id, () => respond([o.id]), 'answer') : candidate(c, () => toggle(o), i);
        b.dataset.optionId = o.id;
        if (!textOnly) {
            const mark = el('i', 'pickedMark');
            mark.append(icon('check'));
            if (o.units || q.prompt_type === 'CHOOSE_ENERGY_DISCARD') {
                const units = el('span', 'unit');
                units.append(chip(element(c)), o.units ? '×' + o.units : '');
                b.append(units);
            }
            b.append(mark);
        }
        strip.append(b);
    });
    function update() {
        count.textContent = pick.counter();
        confirm.disabled = !pick.valid();
        q.options.forEach((o, i) => {
            const b = strip.children[i];
            b.setAttribute('aria-pressed', pick.ids.has(o.id));
            b.disabled = !pick.allowed(o);
        });
        const picked = $('picked');
        picked.replaceChildren();
        for (const id of pick.ids) {
            const o = q.options.find(x => x.id === id);
            const c = cardFor(o);
            const b = button('', () => toggle(o), 'picked', '移除' + (c?.name || '卡牌'));
            b.append(face(c), el('i', '', '×'));
            picked.append(b);
        }
        for (let i = pick.ids.size; i < Math.min(6, q.max_select); i++) {
            const empty = el('span', 'emptyPick');
            empty.append(icon('plus'));
            picked.append(empty);
        }
    }
    if (!textOnly) update();
}
