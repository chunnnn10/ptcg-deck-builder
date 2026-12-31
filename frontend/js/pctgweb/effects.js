import { $, asset, button, clamp, el, face, options, other, ownSide, spectrum } from "./adapter.js";
import { play } from "./sound.js";

let W, H, S;
// Clean PTCG Live tabletop effects: elemental attacks, card flights, popups, banners, and crisp SFX.
const rand=(l,h)=>l+(h-l)*Math.random();
const cs={
 water:['#34b5ff','#0e6fd8','#c9f2ff'],
 fire:['#ff7b2e','#e5281c','#fff1b8'],
 volt:['#ffe033','#f59e0b','#ffffe0'],
 leaf:['#4cd964','#16a34a','#dcffe4'],
 mind:['#c978f5','#8b35c4','#f6deff'],
 dark:['#6b8ba0','#274052','#cde3f0'],
 fight:['#e6803e','#a84a16','#ffe1c7'],
 metal:['#b8c7d9','#64748b','#f1f5f9'],
 dragon:['#dfbd4a','#9a7c18','#fff6cc'],
 colorless:['#e2e8f0','#94a3b8','#ffffff'],
 item:['#38bdf8','#0284c7','#e0f2fe'],
 friend:['#fb923c','#ea580c','#ffedd5'],
 field:['#34d399','#059669','#d1fae5']
};
const stampCache={};
function spark(c){
 if(stampCache[c])return stampCache[c];
 const can=document.createElement('canvas');can.width=can.height=96;
 const pen=can.getContext('2d'),g=pen.createRadialGradient(48,48,0,48,48,48);
 for(const [at,color] of [[0,'#fff'],[.14,c],[.34,c+'7a'],[.62,c+'24'],[1,c+'00']])g.addColorStop(at,color);
 pen.fillStyle=g;pen.fillRect(0,0,96,96);return stampCache[c]=can;
}
function shine(ctx,x,y,color,r,alpha,ry=r){ctx.globalAlpha=clamp(alpha,0,1);ctx.drawImage(spark(color),x-r,y-ry,2*r,2*ry)}
let fxCtx,fxs=[],af=0;
export function adjustCanvases(board){
 ({ W, H, S } = board);
 const c=$('fx'),s=Math.min(1.5,window.devicePixelRatio*S,2400/W);
 c.width=Math.round(W*s);c.height=Math.round(H*s);
 fxCtx=c.getContext('2d');fxCtx.setTransform(s,0,0,s,c.width/2,0);fxCtx.globalCompositeOperation='lighter';
}
function animate(t){
 if(fxs.length){
  fxCtx.clearRect(-W/2-2,-2,W+4,H+4);
  fxs=fxs.filter(e=>{
   const u=(t-e.t)/e.ms;if(u>=1)return false;
   if(u>=0){fxCtx.save();e.draw(fxCtx,u);fxCtx.restore()}
   return true;
  });
 }else if(fxCtx){
  fxCtx.clearRect(-W/2-2,-2,W+4,H+4);
 }
 af=fxs.length?requestAnimationFrame(animate):0;
}
function effect(ms,draw){
 if(options.still)return;
 fxs.push({ms,draw,t:performance.now()});
 if(!af)af=requestAnimationFrame(animate);
}
function halo(x,y,type='water',force=1){
 const c=cs[type]||cs.water;
 const dots=Array.from({length:Math.round(44*force)},(_,i)=>({a:rand(0,6.2832),r:rand(60,260)*force,v:rand(.65,1.05),sz:rand(4,15),cl:c[i%3]}));
 effect(680,(g,t)=>{
  const fade=(1-t)**1.8,u=1-(1-t)**3;
  g.translate(x,y);
  shine(g,0,0,c[1],force*(170+u*120),1.1*fade);
  shine(g,0,0,c[0],force*(115+t*95),fade*1.3);
  for(let j=1;j<3;j++){
   const r=(j+1.4)*u*56*force;
   g.beginPath();g.ellipse(0,0,r,r*.84,0,0,Math.PI*2);
   g.strokeStyle=c[j%3];g.globalAlpha=fade*(j===1?.82:.45);
   g.lineWidth=force*(2+(1-t)*9);g.stroke();
  }
  for(const d of dots){
   const kd=clamp(t/d.v,0,1),dist=d.r*(1-(1-kd)**3);
   const xx=Math.cos(d.a)*dist,yy=Math.sin(d.a)*dist*.82;
   shine(g,xx,yy,d.cl,d.sz*1.6*(1-kd*.6),fade);
  }
 });
}
function beam(a,b,type='water'){
 const c=cs[type]||cs.water;
 effect(620,(g,t)=>{
  const reach=clamp((t-.14)*4.2,0,1),span=(b-a)*reach,fade=clamp((1-t)*2.5,0,1);
  shine(g,0,a,c[2],(44+72*reach)*Math.min(1,H/800),fade);
  if(!reach)return;
  for(let i=0;i<7;i++){
   g.beginPath();g.moveTo(0,a);
   for(let n=0;n<=32;n++){
    const f=n/32;
    const sway=(Math.sin(6*f+i*2.1-t*18)*(i%2?36:12))*Math.sin(f*Math.PI);
    g.lineTo(sway,a+span*f);
   }
   g.lineCap='round';g.strokeStyle=c[i%3];
   g.lineWidth=(i%3===0?14:5)*fade;g.globalAlpha=.72*fade;g.stroke();
  }
  shine(g,0,a+span,c[2],78,fade);
  shine(g,0,a+span,c[0],175,fade,26);
 });
}

// Snapshot only the last public projection. Targets can already have left the field
// when a KO or a switch arrives in the same response as the attack.
export function positions() {
    const map = new Map();
    for (const node of document.querySelectorAll('#plane .piece, #plane .stock, .prizeWrap, .hand-item')) {
        const r = node.getBoundingClientRect();
        const key = node.dataset.instanceId || ['prizeWrap', 'stock', 'bin', 'field'].find(k => node.classList.contains(k)) + (node.classList.contains('enemy') ? 1 : 0);
        map.set(key, { x: (r.left + r.width / 2) / S - W / 2, y: (r.top + r.height / 2) / S, w: r.width / S });
    }
    return map;
}
function motion(node, frames, ms) {
    if (options.still) return Promise.resolve();
    return node.animate(frames, { duration: ms, easing: 'ease-out', fill: 'forwards' }).finished.catch(() => {});
}
function popup(pos, text, kind = '') {
    if (options.still) return;
    const n = el('div', 'pop ' + kind, text);
    Object.assign(n.style, { left: W / 2 + pos.x + 'px', top: pos.y + 'px' });
    $('flying').append(n);
    motion(n, [
        { opacity: 0, transform: 'translateY(22px) scale(.55)' },
        { opacity: 1, transform: 'translateY(-18px) scale(1.18)', offset: .2 },
        { opacity: 1, transform: 'translateY(-30px) scale(.96)', offset: .72 },
        { opacity: 0, transform: 'translateY(-78px) scale(.92)' },
    ], 910).then(() => n.remove());
}
function fly(card, from, to, flip = false, ko = false) {
    if (options.still || !from || !to) return;
    const n = el('div', 'floatCard');
    const back = face();
    back.classList.add('back');
    n.append(face(card), back);
    $('flying').append(n);
    const tr = (pos, z, angle) => `translate3d(${pos.x}px,${pos.y - H * .46}px,${z}px) translate(-50%,-50%) rotateY(${angle}deg) scale(${pos.w / 135})`;
    const middle = { x: (from.x + to.x) / 2, y: (from.y + to.y) / 2 - H * .065, w: Math.max(from.w, to.w) * 1.15 };
    motion(n, [{ transform: tr(from, 0, flip ? -180 : 0) }, { transform: tr(middle, 140, ko ? 90 : 8) },
        { transform: tr(to, 0, ko ? 360 : 0), opacity: .15 }], flip ? 610 : 430).then(() => n.remove());
}
function announce(text, enemy) {
    if (options.still) return;
    const n = el('div', 'banner ' + (enemy ? 'enemy' : 'self'));
    n.append(el('span', 'bTitle', text));
    $('announcer').replaceChildren(n);
    motion(n, [{ opacity: 0, translate: '-20%' }, { opacity: 1, translate: '0', offset: .2 },
        { opacity: 1, offset: .72 }, { opacity: 0, translate: '20%' }], 690).then(() => n.remove());
}
let timers = [];
function later(fn, delay) { timers.push(setTimeout(fn, delay)); }
export function stopEffects() {
    timers.forEach(clearTimeout);
    timers = [];
    fxs = [];
    if (af) cancelAnimationFrame(af);
    af = 0;
    fxCtx?.clearRect(-W / 2 - 2, -2, W + 4, H + 4);
    for (const id of ['flying', 'announcer', 'coin-layer']) {
        $(id).getAnimations({ subtree: true }).forEach(a => a.cancel());
        $(id).replaceChildren();
    }
    $('coin-layer').hidden = true;
}
export function toss(heads, label, onDone) {
    if (options.still) { onDone?.(); return; }
    const layer = $('coin-layer');
    const scene = el('div', 'coinScene');
    const row = el('div', 'coinRow');
    const mint = el('div', 'mint');
    const coin = el('div', 'coin');
    for (let i = -3; i <= 3; i++) {
        const slice = el('i');
        slice.style.setProperty('--z', i + 'px');
        coin.append(slice);
    }
    coin.append(asset('heads', '正面'), asset('tails', '反面', 'reverse'));
    mint.append(el('div', 'shadowCoin'), coin, el('span', 'landing'));
    row.append(mint);
    const outcome = el('div', 'outcome', label);
    outcome.hidden = true;
    function finish() {
        if (!scene.isConnected) return;
        layer.hidden = true;
        layer.replaceChildren();
        onDone?.();
    }
    scene.append(row, outcome);
    if (onDone) scene.append(button('略過', finish, 'skip-coin'));
    layer.replaceChildren(scene);
    layer.hidden = false;
    play('flip');
    motion(coin, [{ transform: 'rotateX(0deg)' }, { transform: 'translateY(-45%) rotateX(810deg) scale(1.2)' },
        { transform: `rotateX(${heads ? 1440 : 1620}deg)` }], 720).then(() => {
        if (!scene.isConnected) return;
        play('land');
        outcome.hidden = false;
        mint.classList.add('landed');
        later(finish, 520);
    });
}
export function playEvents(before, match, old, board, command) {
    const { view, events } = match;
    if (!events?.length) return;
    const now = positions();
    const own = ownSide(match);
    const target = id => now.get(id) || old.get(id);
    let delay = 0;
    for (const e of events) {
        const pid = e.player_id || own;
        const side = pid === own ? 0 : 1;
        const oldMon = before.players[pid]?.active;
        const mon = oldMon || view.players[pid]?.active;
        const hand = { x: 0, y: side ? 0 : H, w: board.front };
        const center = { x: 0, y: board.center[side], w: board.front };
        const pos = target(e.target_instance_id) || center;
        const card = e.card_name && { ...e, name: e.card_name };
        const type = spectrum(mon?.card);
        const scale = clamp(board.front / 140, .5, 1);
        later(() => {
            switch (e.type) {
            case 'DECLARE_ATTACK': {
                play('charge');
                beam(board.center[side], board.center[1 - side], type);
                const preview = mon?.card.attacks.find(a => a.name === e.attack_name)?.damage_preview;
                if (preview?.weakness_applied) popup({ x: 0, y: board.center[1 - side] - 52 }, `弱點 ${preview.weakness_applied}`, 'weak');
                break;
            }
            case 'DAMAGE': case 'CHECKUP_DAMAGE': case 'CONFUSION_DAMAGE': case 'HEAL': {
                const heal = e.type === 'HEAL';
                play(heal ? 'heal' : 'hit');
                halo(pos.x, pos.y, heal ? 'leaf' : spectrum(before.players[other(pid)]?.active?.card), scale);
                popup(pos, (heal ? '+' : '') + e.amount, heal ? 'heal' : '');
                break;
            }
            case 'KNOCK_OUT':
                play('hit');
                halo(pos.x, pos.y, 'fire', 1.4 * scale);
                popup(pos, '氣絕', 'weak');
                fly(card, pos, target('bin' + side), false, true);
                break;
            case 'PRIZE': {
                play('spark');
                // Only the count is public. A batched turn can also draw, shuffle or play cards.
                const pile = target('prizeWrap' + side);
                if (pile) popup(pile, `獎賞 +${e.count}`, 'weak');
                for (let i = 0; i < e.count; i++) later(() => fly(null, pile, hand, true), i * 100);
                break;
            }
            case 'COIN_FLIP': toss(e.heads, e.text_zh); break;
            case 'START_TURN': play('phase'); announce(`第 ${e.turn} 回合 · ${e.player_name}`, side); break;
            case 'GAME_OVER': announce(view.winner ? `${view.players[view.winner].name} 勝出` : '平手', view.winner !== own); break;
            case 'ATTACH_ENERGY': case 'EVOLVE': case 'PLAY_BASIC': case 'PLAY_TRAINER': {
                const dest = e.type === 'PLAY_TRAINER' && view.stadium?.name === e.card_name ? target('field0') || center : pos;
                const played = before.players[pid].hand?.find(c => c.instance_id === command?.card_id && c.name === e.card_name);
                play('slide');
                fly(played || card, old.get(played?.instance_id) || hand, dest);
                halo(dest.x, dest.y, played ? spectrum(played) : type, scale * .74);
                break;
            }
            case 'USE_ABILITY': case 'USE_STADIUM': case 'PROMOTE':
                play('spark'); halo(pos.x, pos.y, type, scale * .7); break;
            case 'DRAW': play('slide'); fly(null, target('stock' + side), hand); break;
            }
        }, delay);
        delay += options.still ? 0 : ({ DECLARE_ATTACK: 235, DAMAGE: 255, KNOCK_OUT: 300, COIN_FLIP: 1100, START_TURN: 440 }[e.type] || 135);
    }
}
