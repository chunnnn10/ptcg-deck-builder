// DOM vocabulary and projection helpers. No client-owned copy of the card pool or game rules.
import { icon } from './icons.js';

export const $ = id => document.getElementById(id);
export const ASSETS = '/assets/pctgweb/';
export const options = { sound: true, still: false };
export const clamp = (n, min, max) => Math.max(min, Math.min(n, max));
export const other = pid => pid === 'P1' ? 'P2' : 'P1';
export const ownSide = match => match.viewer_player_id || 'P1';
export const artSources = {};
export const handLabels = { ATTACH_ENERGY: '貼能', EVOLVE: '進化', PLAY_TRAINER: '使用', PLAY_BASIC: '上場' };
export const handActions = (match, card) => match.legal_actions.filter(a => a.card_id === card.instance_id);
export const action = (match, type) => match.legal_actions.find(a => a.type === type);
export const abilities = (match, mon) => match.legal_actions.filter(a => a.type === 'USE_ABILITY' && a.pokemon_id === mon.instance_id);
export const conditions = { poisoned: ['中毒','poison'], burned: ['灼傷','burn'], asleep: ['睡眠','sleep'],
    paralyzed: ['麻痺','paralyze'], confused: ['混亂','confuse'] };
const types = {
    Grass: ['leaf','草','#21864c'], Fire: ['fire','火','#d34627'], Water: ['water','水','#097ac7'],
    Lightning: ['volt','雷','#c4930c'], Psychic: ['mind','超','#9748bf'], Fighting: ['fight','鬥','#ba5827'],
    Darkness: ['dark','惡','#235472'], Metal: ['metal','鋼','#61798e'], Dragon: ['dragon','龍','#ac8730'],
    Colorless: ['colorless','無','#64748b'], Fairy: [null,'妖','#d65995'], Special: [null,'特','#6856c9']
};
export const element = card => card?.energy_types?.[0] || card?.types?.[0] || 'Colorless';
export const pigment = type => (types[type] || types.Special)[2];
export const spectrum = card => types[element(card)]?.[0] || 'colorless';
export function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
}
export function button(text, onClick, cls = 'btn', label) {
    const n = el('button', cls, text);
    n.type = 'button';
    if (onClick) n.onclick = onClick;
    if (label) n.setAttribute('aria-label', label);
    return n;
}
export function asset(name, alt, cls) {
    const img = el('img', cls);
    img.src = ASSETS + name + '.webp';
    img.alt = alt;
    return img;
}
export function chip(type) {
    const [name, label, color] = types[type] || types.Special;
    if (name) return asset('i-' + name, label + '能量', 'chip');
    const node = el('span', 'chip color-chip', label);
    node.style.backgroundColor = color;
    return node;
}
export function ruleBadges(card) {
    return [...(card.ace_spec ? ['ACE SPEC'] : []), ...(card.rule_boxes || []).map(v => String(v).toUpperCase())];
}
export function face(card, foil = false) {
    const wrap = el('span', 'face');
    if (!card) {
        wrap.append($('card-back-motif').content.cloneNode(true));
        return wrap;
    }
    const img = el('img', 'paper');
    img.alt = card.name || card.card_name || '卡牌';
    img.referrerPolicy = 'no-referrer';
    wrap.append(img);
    const local = card.image_url;
    const urls = [...new Set([local, card.remote_image_url])].filter(url => {
        if (typeof url !== 'string') return false;
        if (/^https:\/\//i.test(url)) return artSources.remote !== false;
        if (!/^\/(?![\\/])/.test(url)) return false;
        return !url.startsWith('/images/') || url.startsWith('/images/battle/') || artSources.local !== false;
    });
    function nextSource() {
        if (urls.length) {
            img.src = urls.shift();
            return;
        }
        img.onerror = null;
        img.src = ASSETS + 'cardback.webp';
        // Identifiable even for synthetic cards, without suggesting the back is a scan.
        wrap.classList.add('fallback');
        wrap.style.setProperty('--tint', pigment(element(card)));
        const caption = el('span', 'card-caption');
        const mark = card.energy_types?.length || card.types?.length ? chip(element(card)) : icon('pokeball');
        mark.classList.add('chip');
        caption.append(mark, el('b', '', img.alt));
        wrap.append(caption);
    }
    img.onerror = nextSource;
    nextSource();
    if (foil) wrap.append(el('i', 'foil'));
    if (card.ace_spec) wrap.append(el('span', 'ace-mark', 'ACE SPEC'));
    return wrap;
}
export function hpBar(mon) {
    const hp = el('span', 'hpMini');
    const bar = el('i');
    const pct = clamp(mon.remaining_hp / Math.max(mon.card.hp, 1) * 100, 0, 100);
    bar.style.setProperty('--hp', pct + '%');
    bar.style.setProperty('--hpCol', pct > 50 ? '#22c55e' : pct > 25 ? '#f59e0b' : '#ef4444');
    bar.append(el('b'));
    hp.append(bar, `${mon.remaining_hp}/${mon.card.hp}`);
    return hp;
}
let timer;
export function toast(text) {
    clearTimeout(timer);
    $('toast').textContent = text;
    timer = setTimeout(() => { $('toast').textContent = ''; }, 2000);
}
