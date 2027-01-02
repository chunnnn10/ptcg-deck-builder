'use strict';
// node --test tests/js/studio_sim.cjs — real bundled Vue, no dependencies or services.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const script = name=>fs.readFileSync('frontend/js/'+name+'.js','utf8');
const code = new vm.Script(script('vendor/vue-3.5.40.global.prod')+'\n'+script('simulation'));
const basic = name=>({card_type:'Pokémon',sub_type:'Basic',name});
const other = name=>({card_type:'Trainer',name});
const setup = cards => {
    let seed=421;
    const math = Object.create(Math);
    math.random=()=>((seed=(Math.imul(1664525,seed)+1013904223)>>>0)/4294967296);
    const queue = [];
    const ctx=vm.createContext({Math:math,console,setTimeout:fn=>queue.push(fn),clearTimeout:()=>{}});
    code.runInContext(ctx);
    const deck=ctx.Vue.ref(cards), sim=ctx.useSimulation(deck,ctx.Vue.ref(true));
    const flush=()=>{ while(queue.length) queue.shift()(); };
    const run=iterations=>{sim.simSettings.iterations=iterations;sim.runSimulation();flush();};
    return {sim,deck,math,run,flush,queue};
};
const copy = obj=>JSON.parse(JSON.stringify(obj));

test('逐張辨認：不同語言、工具、基礎能量、混合或缺漏階段，不能按 ex、V 猜測',()=>{
    const {sim}=setup([]);
    for (const c of [basic('X'),{supertype:'Pokemon',subtypes:['Basic','ex']},{card_type:'寶可夢',evolution_stage:'基礎寶可夢'},
        {card_type:'ポケモン',sub_type:'たね'},{card_type:'POKÉMON',stage:'Basic Pokémon'}]) assert.ok(sim.isBasicPokemon(c));
    for (const c of [{name:'X ex',card_type:'Pokemon'},{name:'X V'},{name:'光輝',card_type:'寶可夢',sub_type:'不明'},
        {card_type:'Trainer',sub_type:'Pokémon Tool',evolution_stage:'Basic'}, {card_type:'寶可夢道具',sub_type:'Basic'},
        {card_type:'Energy',sub_type:'Basic'}, {...basic('V'),evolution_stage:'V-UNION'},
        {...basic('X'),evolution_stage:'２階進化'}, {...basic('Y'),evolution_stage:'Stage 1'},null]) assert.equal(sim.isBasicPokemon(c),false);
});

test('不足張數及無基礎：不會虛構完整手牌、重抽、分母或獎賞',()=>{
    for (const n of [0,1,6,7,8,12,13,60]) {
        const {sim,run}=setup(Array.from({length:n},()=>basic('同名')));
        sim.openSimModal(); run(11);
        assert.equal(sim.simResults.lastHand.length,Math.min(n,7));
        assert.equal(sim.simResults.lastPrizes.length,Math.min(6,Math.max(n-7,0)));
        assert.equal(sim.simResults.isMulligan,false);
        assert.equal(sim.simResults.stats.totalRuns,n>=7?11:0);
        assert.equal(sim.simResults.stats.prizeRuns,n>7?11:0);
        if (n) {
            const row=sim.mathCalcResults.value[0];
            assert.equal(row.handProb,'100.00');
            assert.equal(row.prizeProb,n>7?'100.00':null);
        }
    }
    const {sim,run}=setup(Array.from({length:60},()=>other('能量回收')));
    sim.openSimModal();sim.togglePrizeTarget('能量回收');run(200);
    assert.equal(sim.simResults.stats.mulliganRate,'100.0');
    assert.equal(sim.simResults.stats.prizeRuns,0);
    assert.equal(sim.simResults.lastPrizes.length,0);
    assert.equal(sim.sortedCardStats.value[0].prizeProb,null);
    assert.equal(sim.mathCalcResults.value[0].prizeProb,null);
    sim.mathRawPrizes.value=true;
    assert.equal(sim.mathCalcResults.value[0].prizeProb,'100.00');
});

// Independent oracle: enumerate physical subsets, never use the product's combinatorial formula.
function subsets(list,k) {
    if (!k) return [[]];
    return list.flatMap((item,i)=>i>list.length-k?[]:subsets(list.slice(i+1),k-1).map(tail=>[item,...tail]));
}
test('窮舉每一手及餘牌：混合同名、少於 6 張獎賞、有效首手條件與無條件機率',()=>{
    for (const n of [10,14]) {
        const cards=Array.from({length:n},(_,i)=>i<2?basic('甲'):i===2?basic('乙'):i<5?other('甲'):i<10?other('丙'):other('丁'));
        const {sim}=setup(cards);
        const hands=subsets(cards,7), valid=hands.filter(hand=>hand.some(c=>c.sub_type==='Basic'));
        const percent=(list,match)=>(100*list.filter(match).length/list.length).toFixed(2);
        assert.equal(sim.basicChance.value,(100*valid.length/hands.length).toFixed(2));
        for(const raw of [false,true]) {
            sim.mathRawPrizes.value=raw;
            const prizes=(raw?hands:valid).flatMap(hand=>subsets(cards.filter(c=>!hand.includes(c)),Math.min(6,n-7)));
            for (const {name,count,handProb,prizeProb,prizeProb2} of sim.mathCalcResults.value) {
                const matches=pile=>pile.filter(c=>c.name===name).length;
                assert.equal(handProb,percent(hands,h=>matches(h)>0));
                assert.equal(prizeProb,percent(prizes,p=>matches(p)>0));
                if(count>=2) assert.equal(prizeProb2,percent(prizes,p=>matches(p)>=2));
            }
        }
    }
});

test('60 張只有一張基礎：重抽後絕不入獎；重複印刷合計，不把未抽中組合漏掉',()=>{
    const cards=Array.from({length:60},(_,i)=>({...(!i?basic('A'):other(i<=4?'__proto__':'B')),uniqueId:`x${i}`}));
    const {sim,run,deck}=setup(cards);
    sim.openSimModal(); sim.togglePrizeTarget('A'); sim.togglePrizeTarget('__proto__'); run(20000);
    assert.equal(sim.basicChance.value,'11.67');
    const theory=sim.mathCalcResults.value;
    assert.equal(theory.find(c=>c.name==='A').prizeProb,'0.00');
    assert.equal(theory.find(c=>c.name==='__proto__').handProb,'39.95');
    const {stats,prizeStats}=sim.simResults;
    assert.equal(stats.prizeRuns+stats.mulliganCount,20000);
    assert.equal(stats.cardStats.A.prizeCount,0);
    assert.equal(stats.cardStats.A.handCount,stats.prizeRuns);
    assert.ok(Math.abs(stats.prizeRuns/20000-7/60)<.01);
    assert.ok(Math.abs(stats.cardStats.__proto__.handCount/20000-.3995)<.012);
    assert.ok(prizeStats.some(r=>r.combo.__proto__===2));
    assert.ok(prizeStats.some(r=>!Object.keys(r.combo).length));
    assert.equal(prizeStats.reduce((s,r)=>s+r.count,0),stats.prizeRuns);
    assert.equal(prizeStats.filter(r=>r.combo.__proto__).reduce((s,r)=>s+r.count,0),stats.cardStats.__proto__.prizeCount);
    assert.deepEqual(copy(deck.value),cards);
    sim.mathRawPrizes.value=true;
    assert.equal(sim.mathCalcResults.value.find(c=>c.name==='A').prizeProb,'10.00');
    sim.togglePrizeTarget('A'); assert.equal(sim.simResults.prizeStats.length,0);
});

test('均勻首手和獎賞的各位置頻率；手法不重複、不漏牌、不改源牌序',()=>{
    const cards=Array.from({length:13},(_,i)=>({...basic('P'+i),uniqueId:i}));
    const {sim,deck}=setup(cards);
    sim.openSimModal();
    const counts=Array.from(cards,()=>Array(13).fill(0));
    for(let i=0;i<6500;i++) {
        sim.dealHand();
        [...sim.simResults.lastHand,...sim.simResults.lastPrizes].forEach(({uniqueId},k)=>counts[k][uniqueId]++);
    }
    for(const n of counts.flat()) assert.ok(Math.abs(n-500)<100,`${n} / 6500`);
    for(const state of ['sorted','random']) for(const methods of [{mash:true},{hindu:true},{mash:true,hindu:true},{}]) {
        Object.assign(sim.simSettings,{initialState:state,methods,shuffleCount:7});
        sim.dealHand();
        const all=[...sim.simResults.lastHand,...sim.simResults.lastPrizes].map(c=>c.uniqueId);
        assert.equal(new Set(all).size,13);
        if (sim.simFixed.value) assert.deepEqual(all,cards.map(c=>c.uniqueId));
    }
    assert.deepEqual(copy(deck.value),cards);
});

test('取消、過期計時器、換牌及故障：只發佈完整的最新結果，錯誤後可重試',()=>{
    const {sim,run,flush,deck,math,queue}=setup(Array.from({length:13},(_,i)=>basic('P'+i)));
    sim.openSimModal();sim.togglePrizeTarget('P1');sim.toggleMathTarget('P2');run(10);
    const last=copy(sim.simResults.stats);
    sim.simSettings.iterations=100000;sim.runSimulation();
    assert.ok(sim.isSimulating.value);sim.stopSimulation();flush();
    assert.deepEqual(copy(sim.simResults.stats),last);assert.equal(sim.simProgress.value,0);
    sim.runSimulation();sim.showSimModal.value=false;sim.openSimModal();run(3);
    assert.equal(sim.simResults.stats.totalRuns,3);
    for (const bad of [NaN,0,-1,1.5,100001,Infinity]) {run(bad);assert.ok(sim.simError.value);assert.equal(queue.length,0);}
    const rand=math.random;
    math.random=()=>{throw Error('test');};run(5);
    assert.equal(sim.isSimulating.value,false);assert.ok(sim.simError.value);assert.equal(sim.simResults.stats.totalRuns,3);
    math.random=rand;run(7);assert.equal(sim.simError.value,'');assert.equal(sim.simResults.stats.totalRuns,7);
    sim.runSimulation();sim.revealAll();deck.value=Array.from({length:13},()=>other('new'));flush();
    assert.equal(sim.simResults.stats.totalRuns,0);assert.equal(sim.simResults.prizeTargets.size,0);
    assert.equal(sim.mathTargets.size,0);assert.equal(sim.revealedPrizes.size,0);
    assert.ok(sim.simResults.lastHand.every(c=>c.name==='new'));
    sim.runSimulation();deck.value[0].name='changed';flush();
    assert.equal(sim.simResults.stats.totalRuns,0);
});

test('100,000 次按批回報進度，保留上一份完整結果；取消不混入下一批',()=>{
    const cards=Array.from({length:60},(_,i)=>i<9?basic('基礎'):other('X'+i));
    const {sim,run,queue,flush,math}=setup(cards);
    sim.openSimModal();sim.togglePrizeTarget('基礎');run(1);
    sim.simSettings.iterations=100000;
    sim.runSimulation();sim.runSimulation();
    assert.equal(queue.length,1);
    while (!sim.simProgress.value) queue.shift()();
    assert.ok(sim.isSimulating.value && sim.simProgress.value<100);
    assert.equal(sim.simResults.stats.totalRuns,1);
    sim.togglePrizeTarget('基礎');
    assert.ok(sim.simResults.prizeTargets.has('基礎'));
    sim.stopSimulation();sim.runSimulation();flush();
    assert.equal(sim.simProgress.value,100);
    assert.equal(sim.simResults.stats.totalRuns,100000);
    const {prizeRuns,mulliganCount}=sim.simResults.stats;
    assert.equal(prizeRuns+mulliganCount,100000);
    assert.ok(Math.abs(mulliganCount/1000-Number(sim.simRedrawChance.value))<.6);
    const observed=100*sim.simResults.stats.cardStats['基礎'].prizeCount/prizeRuns;
    assert.ok(Math.abs(observed-Number(sim.mathCalcResults.value.find(r=>r.name==='基礎').prizeProb))<.7);
    let k=0;
    math.random=()=>.5+(k++%13)*.01; // 13 distinct positions, all beyond the first nine
    run(20);
    assert.equal(sim.simResults.stats.prizeRuns,0);
    assert.equal(sim.simResults.prizeStats.length,0);
    assert.equal(sim.simResults.lastPrizes.length,0);
    assert.ok(sim.sortedCardStats.value.every(c=>c.prizeProb===null));
});

test('自由牌組上限、極低機率及篩選：不顯示為零、不影響計數、讀取次序獨立',()=>{
    const cards=Array.from({length:10000},(_,i)=>i<2?basic('稀有'):other('其他'));
    const {sim,run}=setup(cards);
    sim.openSimModal();sim.toggleMathTarget('稀有');
    const row=sim.mathCalcResults.value[0];
    assert.equal(row.handProb,'0.14');
    assert.equal(row.prizeProb2,'0.00');
    sim.mathRawPrizes.value=true;
    assert.equal(sim.mathCalcResults.value[0].prizeProb2,'<0.01');
    sim.togglePrizeTarget('其他');run(10);
    assert.deepEqual(copy([...sim.mathTargets]),['稀有']);
    assert.deepEqual(copy([...sim.simResults.prizeTargets]),['其他']);
    assert.equal(sim.simResults.lastHand.length,7);
    assert.equal(sim.simResults.stats.totalRuns,10);
});
