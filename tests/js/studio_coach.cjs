'use strict';
// Actual Vue reactivity, editor, consent and job boundary; no DOM or network.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm'), fs=require('node:fs');
const actions=[{type:'remove_card',card_id:'a',count:1},{type:'add_card',card_id:'b',count:1}];
const chatPosts=calls=>calls.filter(c=>c.path==='/api/ai/chat/jobs');
async function setup(){
    let seq=0;
    const ctx=vm.createContext({console, setTimeout, clearTimeout, AbortController, Response, TextDecoder,
        crypto:{randomUUID:()=>`fixture-${++seq}`},alert:text=>assert.fail(text)});
    for (const script of ['vendor/vue-3.5.40.global.prod','deck_codec','deck_manager','ai_assistant']){
        vm.runInContext(fs.readFileSync(`frontend/js/${script}.js`,'utf8'),ctx,{filename:script});
    }
    ctx.window=ctx;ctx.document={getElementById:()=>null};
    const identity=ctx.Vue.ref('test');
    const calls=[];
    const face=id=>({printingId:id,name:id,card_type:'Energy',sub_type:'Basic Energy'});
    const faces={a:face('a'),b:face('b'),p:{printingId:'p',name:'基礎獸',card_type:'Pokémon',sub_type:'Basic'}};
    const dm=ctx.useDeckManager();
    const tab=dm.openWorkspaceTab({id:'item',name:'秘密目標',type:'deck',revision:2},[faces.p,...Array(57).fill(faces.a),...Array(2).fill(faces.b)]);
    tab.sessionId=identity.value;
    const ai=ctx.useAIAssistant(null,{deckSession:dm,getSessionId:()=>identity.value});
    let reply;
    ctx.fetch=async (path,options)=>{
        const body=options.body && JSON.parse(options.body);calls.push({path,body,headers:options.headers});
        if(path==='/api/ai/health')return Response.json({success:true,configured:true,provider:'test',model:'test',chat_host:'synthetic.invalid'});
        if(path==='/api/regulation-settings')return Response.json({standard_marks:['I','J']});
        if(path.startsWith('/api/search?'))return Response.json([faces.b]);
        if(path==='/api/ai/chat/jobs')return Response.json({success:true,job_id:'fixture'});
        if(path==='/api/ai/chat/jobs/fixture')return Response.json({success:true,status:'finished',job_id:'fixture',result:reply});
        assert.equal(path,'/api/deck/validate');
        if(body.include_faces)return Response.json({success:true,validation:{},faces});
        const {lines,unresolved}=body.content;
        const total_cards=[...lines,...unresolved].reduce((sum,row)=>sum+row.qty,0);
        const violations=total_cards===60?[]:[{code:'deck_size',total:total_cards}];
        const unverified_cards=unresolved.map(r=>({...r,reason:'unresolved_card'}));
        return Response.json({success:true,validation:{ok:!violations.length&&!unresolved.length,structure_ok:true,format:'standard',total_cards,
            violations,unverified_cards,warnings:[],rules_version:'r1',lines,...ctx.report}});
    };
    await ai.openAIPanel();
    assert.ok(ai.aiHealth.value.model);
    assert.ok(calls.every(c=>c.path==='/api/ai/health'||c.path==='/api/regulation-settings'));
    const ask=async (result={},includeDeck=true)=>{
        reply={success:true,answer:'建議原因',deck_actions:actions,...result};
        ai.aiInput.value='建議換牌';ai.aiDeepThink.value=true;
        if(includeDeck)ai.addAITabReference(dm.activeDeckTab.value);
        const n=chatPosts(calls).length;
        await ai.sendAIMessage();
        assert.equal(ai.showCoachDialog.value.kind,'consent');
        assert.equal(chatPosts(calls).length,n);
        assert.equal(await ai.consentCoach('account-test'),true);
        assert.equal(chatPosts(calls).length,n+1);
        return ai.aiMessages.value.at(-1);
    };
    return {ai,tab,dm,ctx,calls,faces,ask,swapUser:()=>{identity.value='other';}};
}

test('只接受本頁已授權的建議，拒絕猜牌、衝突、缺印刷、額外張數及錯版核對',async()=>{
    const {ai,tab,ctx,ask,calls}=await setup();const before=JSON.stringify(tab);
    const unscoped=await ask({includesDeck:true},false);
    assert.equal(await ai.applyAIMessageActions(unscoped),false);assert.match(unscoped.applyError,/沒有引用/);
    const [remove,add]=actions;
    for(const [deck_actions,error] of [
        [[{...remove,count:3},add],/最多/],[[remove,{...add,count:3}],/最多/],[[remove,{...add,qty:2}],/正整數/],
        [[remove,{type:'add',name:'b',qty:1}],/印刷 ID/],[[{...remove,card:{id:'p'}},add],/不符/],
        [[remove,{...add,card_id:'missing'}],/未能核實/],[[remove,{...add,card_id:'a'}],/同時/],
        [[{...remove,instanceId:'missing'},add],/不足/],[[remove,{...add,card:{ambiguous:true}}],/未解行/],
        [[remove,{...add,instanceId:tab.deck[0].uniqueId}],/實例/],[[remove,{...add,type:'replace'}],/不支援/]
    ]){
        const message=await ask({deck_actions});
        assert.equal(await ai.applyAIMessageActions(message),false);assert.match(message.applyError,error);
    }
    const proposal=await ask();
    const lines=[{printingId:'p',qty:1},{printingId:'a',qty:56},{printingId:'b',qty:3}];
    for(const [report,error] of [[{lines:[{printingId:'wrong',qty:60}]},/送檢/],[{lines:[...lines,null]},/送檢/],
        [{lines:[lines[0],{...lines[1],qty:55},{...lines[2],qty:4}]},/送檢/],[{rules_version:''},/規則版本/],
        [{total_cards:61},/張數/],[{ok:false},/不完整/],[{ok:true,unverified_cards:[{reason:'unknown_printing'}]},/不完整/]]){
        ctx.report=report;
        assert.equal(await ai.applyAIMessageActions(proposal),false);assert.match(proposal.applyError,error);
        assert.equal(ai.showCoachDialog.value,null);
    }
    assert.equal(JSON.stringify(tab),before);
    assert.ok(chatPosts(calls).every(c=>c.body.messages.length===1 && c.body.context.coach.consent===true && c.headers['X-Workspace-Account']==='account-test'));
    assert.doesNotMatch(JSON.stringify(calls),/秘密目標|workspaceItemId|historyToken|uniqueId|sessionId/);
});

test('建議違規不能寫入或開副本；鎖定、唯讀及已變動的來源也不能套用',async()=>{
    const {ai,tab,ctx,ask}=await setup();const before=JSON.stringify(tab);
    ctx.report={ok:false,violations:[{code:'rotation',marks:['A']}]};
    const msg=await ask();assert.equal(await ai.applyAIMessageActions(msg),true);
    assert.match(ai.showCoachDialog.value.notes[0],/不在標準賽/);
    ai.confirmOriginalCoach();assert.equal(await ai.commitCoach('original'),false);
    assert.equal(await ai.commitCoach('copy'),false);
    tab.locked=true;assert.equal(ai.showCoachDialog.value,null);assert.equal(await ai.applyAIMessageActions(msg),false);
    tab.locked=false;tab.readOnly=true;assert.equal(await ai.applyAIMessageActions(msg),false);
    tab.readOnly=false;assert.equal(JSON.stringify(tab),before);
});

test('確認前不寫入，儲存 ACK 令預覽作廢；採用後 ACK 不阻止一次復原',async()=>{
    const {ai,tab,ask}=await setup();const before=JSON.stringify(tab.deck);
    const old=await ask();
    assert.equal(await ai.applyAIMessageActions(old),true);assert.equal(await ai.commitCoach('original'),false);
    ai.confirmOriginalCoach();tab.baseRevision++;
    assert.equal(ai.showCoachDialog.value,null);assert.equal(await ai.commitCoach('original'),false);assert.equal(JSON.stringify(tab.deck),before);
    assert.equal(await ai.applyAIMessageActions(old),false);
    const proposal=await ask();assert.equal(await ai.applyAIMessageActions(proposal),true);
    tab.saving=true;ai.confirmOriginalCoach();assert.equal(await ai.commitCoach('original'),false);
    tab.saving=false;ai.confirmOriginalCoach();
    const done=ai.commitCoach('original');assert.equal(await ai.commitCoach('original'),false);assert.equal(await done,true);
    assert.equal(proposal.applied,true);assert.equal(tab.historyIndex,1);assert.equal(tab.deck.filter(c=>c.printingId==='b').length,3);
    tab.baseRevision++;assert.equal(ai.canUndoCoach.value,true);ai.undoCoach();ai.undoCoach();assert.equal(tab.historyIndex,0);
    assert.equal(proposal.undone,true);assert.equal(JSON.stringify(tab.deck),before);
});

test('只含待核行的參考頁保留張數，移除即撤權；跨語卡牌搜尋獨立取得同意',async()=>{
    const {ai,dm,tab,calls}=await setup();
    const ref=dm.openImportedDeckTab({title:'不可傳送的頁名',cards:[],meta:{unresolved:[{name:'秘密の行',qty:2}]}});
    ai.pickCoach();assert.equal(ai.showCoachDialog.value.query,'');
    ai.showCoachDialog.value.query='テスト';assert.equal(ai.crossLanguage.value,true);
    await ai.searchCoach();assert.ok(!calls.some(c=>c.path.includes('search')));
    assert.equal(await ai.searchCoach(true),true);ai.chooseCoach(ai.showCoachDialog.value.results[0].card);
    assert.equal(ai.aiReferencedCards.value.length,1);
    dm.activateDeckTab(tab.id);assert.equal(ai.aiReferencedCards.value.length,0);
    ai.addAITabReference(ref);ai.aiInput.value='@tab:不自動引用';await ai.sendAIMessage();
    const draft=ai.showCoachDialog.value;assert.match(draft.extra,/2 張/);assert.doesNotMatch(draft.content,/秘密|不可傳送/);
    ai.closeCoachDialog();ai.removeAITabReference(ref.id);await ai.sendAIMessage();
    assert.equal(ai.showCoachDialog.value.extra,'');assert.equal(ai.showCoachDialog.value.context.deck,undefined);
    assert.equal(chatPosts(calls).length,0);assert.doesNotMatch(JSON.stringify(calls),/秘密|不可傳送/);
});

test('AI 整副只開新分頁，不採用模型卡圖，原副不變；換帳後已審核的方案亦失效',async()=>{
    const {ai,tab,ask,dm,swapUser}=await setup();const before=JSON.stringify(tab.deck);
    const list={name:'測試推薦',cards:[{printingId:'p',qty:1},{printingId:'a',qty:59,image_url:'https://never.invalid'}]};
    const message=await ask({decklists:[list]},false);
    assert.equal(await ai.importAIDecklist(message.decklists[0],message),true);assert.equal(ai.showCoachDialog.value.copyOnly,true);
    ai.confirmOriginalCoach();assert.equal(await ai.commitCoach('original'),false);
    assert.equal(await ai.commitCoach('copy'),true);assert.equal(dm.activeDeckTab.value.workspaceItemId,null);
    assert.ok(dm.deck.value.every(c=>!c.image_url));assert.equal(JSON.stringify(tab.deck),before);
    assert.equal(await ai.applyAIMessageActions(await ask()),true);swapUser();assert.equal(await ai.commitCoach('copy'),false);
    assert.equal(ai.showCoachDialog.value,null);assert.equal(ai.aiMessages.value.length,1);assert.equal(ai.aiHealth.value,null);
    assert.equal(JSON.stringify(tab.deck),before);
});

test('聊天可明確引述建議的機會差，不附牌表、不自動送出，無帳戶不得傳送',async()=>{
    const {ai,tab,calls,ask}=await setup();const before=JSON.stringify(tab.deck);
    const message=await ask({deck_diff:{current_total:1,projected_total:999}});
    assert.equal(await ai.applyAIMessageActions(message),true);
    assert.equal(ai.showCoachDialog.value.total,60);
    ai.quoteCoachPreview();assert.equal(ai.showCoachDialog.value,null);
    assert.match(ai.aiQuote.value,/22.15% → 31.54%（\+9.40/);
    await ai.sendAIMessage();
    const consent=ai.showCoachDialog.value;
    assert.equal(consent.extra,'');assert.equal(consent.context.deck,undefined);
    assert.doesNotMatch(consent.content,/秘密目標|workspace|建議原因/);
    assert.equal(ai.consentCoach(null),false);assert.match(consent.error,/登入/);
    assert.equal(chatPosts(calls).length,1);
    assert.equal(JSON.stringify(tab.deck),before);
});

test('58＋待核 2 不補位、不洩漏原文；推薦牌表可另存待核草稿',async()=>{
    const {ai,tab,dm,ask,calls}=await setup();
    const original=dm.openImportedDeckTab({title:'待核',cards:tab.deck.slice(0,58),
        meta:{unresolved:[{name:'待核原文',qty:2,set_code:'TEST'}]}});
    const before=JSON.stringify(original);
    const list={name:'測試推薦',cards:[{printingId:'p',qty:1},{printingId:'a',qty:57},{name:'推薦待核',qty:2,missing:true}]};
    const message=await ask({decklists:[list]});
    assert.equal(ai.coachSource.value.count,60);
    assert.deepEqual(chatPosts(calls)[0].body.context.deck.unresolved,[{name:'未配對 1',qty:2}]);
    assert.equal(await ai.applyAIMessageActions(message),false);assert.match(message.applyError,/待核/);
    assert.equal(await ai.importAIDecklist(message.decklists[0],message),true);
    const {total,copyOnly,passed}=ai.showCoachDialog.value;assert.deepEqual([total,copyOnly,passed],[60,true,false]);
    assert.equal(await ai.commitCoach('copy'),true);
    const copy=dm.activeDeckTab.value;assert.deepEqual([copy.deck.length,copy.meta.unresolved[0].qty,copy.workspaceItemId],[58,2,null]);
    assert.equal(JSON.stringify(original),before);
    assert.doesNotMatch(JSON.stringify(calls),/待核原文|推薦待核|TEST/);
});

test('聊天換牌複驗未回覆不開頁；取消後舊結果無效，重新確認才開獨立副本',async()=>{
    const {ai,tab,dm,ctx,ask}=await setup();
    const before=JSON.stringify(tab), base=ctx.fetch;
    const message=await ask();
    assert.equal(await ai.applyAIMessageActions(message),true);
    let release,ready;const pending=new Promise(resolve=>{ready=resolve;});
    ctx.fetch=async (url,opts)=>{
        if(url==='/api/deck/validate' && !JSON.parse(opts.body).include_faces) {
            await new Promise(resolve=>{release=resolve;ready();});
        }
        return base(url,opts);
    };
    const task=ai.commitCoach('copy');await pending;
    assert.equal(dm.activeDeckTab.value.id,tab.id);assert.equal(JSON.stringify(tab),before);
    ai.closeCoachDialog();release();assert.equal(await task,false);
    assert.equal(dm.activeDeckTab.value.id,tab.id);ctx.fetch=base;
    assert.equal(await ai.applyAIMessageActions(message),true);
    assert.equal(await ai.commitCoach('copy'),true);
    const copy=dm.activeDeckTab.value;
    assert.notEqual(copy.id,tab.id);
    assert.deepEqual([copy.deck.length,copy.meta.unresolved.length,copy.workspaceItemId],[60,0,null]);
    assert.ok(copy.deck.every(c=>!tab.deck.some(orig=>orig.uniqueId===c.uniqueId)));
    assert.equal(JSON.stringify(tab),before);
});

test('複驗卡面更新須再確認，引用的另一副改版後不能沿用原有建議',async()=>{
    const {ai,dm,tab,faces,ask}=await setup();
    const ref=dm.openImportedDeckTab({title:'參考牌組',cards:[faces.b]});
    dm.activateDeckTab(tab.id);
    const before=JSON.stringify(tab);
    ai.addAITabReference(ref);
    const message=await ask();
    assert.equal(await ai.applyAIMessageActions(message),true);
    ai.confirmOriginalCoach();
    faces.b.image_url='/updated-face.svg';
    assert.equal(await ai.commitCoach('original'),false);
    assert.match(ai.showCoachDialog.value.error,/卡面或規則有更新/);
    assert.equal(await ai.commitCoach('original'),false);
    ai.confirmOriginalCoach();ref.baseRevision++;
    assert.equal(await ai.commitCoach('original'),false);
    assert.equal(await ai.commitCoach('copy'),false);
    assert.equal(dm.activeDeckTab.value.id,tab.id);
    assert.equal(JSON.stringify(tab),before);
});

test('拖放引用不接受自行夾帶的卡片或已切換分頁的畫布代號',async()=>{
    const {ai,dm,tab,calls}=await setup();
    let data=JSON.stringify({card:tab.deck[0],target:dm.captureTarget(),visit:0});
    const event={dataTransfer:{getData:()=>data,setData:(_,value)=>{data=value;}}};
    ai.handleAIDrop(event);assert.equal(ai.aiReferencedCards.value.length,0);
    dm.handleDragStart(event,tab.deck[0],'deck');
    assert.ok(JSON.parse(data).token);
    dm.openImportedDeckTab({title:'另一頁',cards:[]});dm.activateDeckTab(tab.id);
    ai.handleAIDrop(event);assert.equal(ai.aiReferencedCards.value.length,0);
    assert.equal(chatPosts(calls).length,0);
});

test('卡庫會先做 NFKC：半形日文及相容漢字仍須先同意跨語搜尋',async()=>{
    const {ai,calls}=await setup();
    for(const [lang,query] of [['tw','ﾃｽﾄ'],['jp','㊤']]){
        ai.pickCoach();Object.assign(ai.showCoachDialog.value,{lang,query});
        await ai.searchCoach();
        assert.equal(calls.some(c=>c.path.includes('/search?')),false);
        assert.equal(ai.crossLanguage.value,true);ai.closeCoachDialog();
    }
    ai.pickCoach();ai.showCoachDialog.value.query='ﾃｽﾄ';
    assert.equal(await ai.searchCoach(true),true);
    assert.equal(calls.filter(c=>c.path.includes('/search?')).length,1);
});

test('深入分析已送出但編號遲到：停止、換頁或換帳均只取消原工作，不取回或落盤',async()=>{
    for(const stop of ['cancel','tab','account']){
        const {ai,ctx,tab,dm,calls,swapUser}=await setup();
        const before=JSON.stringify(tab), base=ctx.fetch;
        let release,started;const accepted=new Promise(resolve=>{started=resolve;});
        ctx.fetch=async (url,options)=>{
            const res=await base(url,options);
            if(url==='/api/ai/chat/jobs' && !JSON.parse(options.body).context.coach_cancel){
                await new Promise(resolve=>{release=resolve;started();});
                options.signal?.throwIfAborted();
            }
            return res;
        };
        ai.aiInput.value='只送一次';ai.aiDeepThink.value=true;ai.addAITabReference(tab);
        await ai.sendAIMessage();const task=ai.consentCoach('account-test');await accepted;
        if(stop==='cancel')ai.cancelAIRequest();
        if(stop==='tab')dm.openImportedDeckTab({title:'另一頁'});
        if(stop==='account')swapUser();
        assert.equal(ai.aiLoading.value,false);release();assert.equal(await task,false);
        const posts=chatPosts(calls);
        assert.equal(posts.length,2,stop);
        assert.deepEqual(posts[1].body,{messages:[{role:'control',content:'cancel'}],context:{coach_cancel:'fixture'}});
        assert.equal(calls.some(c=>c.path.includes('/jobs/')),false);
        assert.equal(ai.aiMessages.value.filter(m=>m.role==='assistant'&&!m.isWelcome).length,0);
        assert.equal(JSON.stringify(tab),before);
    }
});

test('唯讀原文不可引用或修改；獨立的完整推薦經驗證後只可開本機副本',async()=>{
    const {ai,tab,ask,dm,calls}=await setup();
    tab.readOnly=true;tab.rawContent='不可傳送的原文';const before=JSON.stringify(tab);
    ai.addAITabReference(tab);assert.equal(ai.aiReferencedTabs.value.length,0);
    const list={name:'獨立建議',cards:[{printingId:'p',qty:1},{printingId:'a',qty:59}]};
    const message=await ask({decklists:[list]},false);
    assert.equal(await ai.applyAIMessageActions(message),false);
    assert.equal(await ai.addAIDecklistCard(list.cards[0],1,message),false);
    assert.equal(await ai.importAIDecklist(message.decklists[0],message),true);
    assert.equal(ai.showCoachDialog.value.copyOnly,true);
    ai.confirmOriginalCoach();assert.equal(await ai.commitCoach('original'),false);
    assert.equal(await ai.commitCoach('copy'),true);
    const copy=dm.activeDeckTab.value;
    assert.deepEqual([copy.deck.length,copy.workspaceItemId,copy.readOnly],[60,null,false]);
    assert.equal(JSON.stringify(tab),before);
    assert.doesNotMatch(JSON.stringify(calls),/不可傳送的原文|秘密目標/);
});

test('進度 GET 已回傳但答案解碼遲到：換帳、跳頁再返回、原副改版均不能採用',async()=>{
    for(const change of ['account','return','revision']){
        const {ai,ctx,tab,dm,calls,swapUser}=await setup();
        const before=JSON.stringify(tab.deck),base=ctx.fetch;
        let ready,release;const waiting=new Promise(resolve=>{ready=resolve;});
        ctx.fetch=async(url,opts)=>{
            const res=await base(url,opts);
            if(url!=='/api/ai/chat/jobs/fixture')return res;
            res.json=async()=>{
                await new Promise(resolve=>{release=resolve;ready();});
                return {success:true,status:'finished',job_id:'fixture',result:{success:true,answer:'不應落盤',deck_actions:actions}};
            };
            return res;
        };
        ai.aiInput.value='測試延遲';ai.aiDeepThink.value=true;ai.addAITabReference(tab);
        await ai.sendAIMessage();const pending=ai.consentCoach('account-test');await waiting;
        if(change==='account')swapUser();
        if(change==='return'){dm.openImportedDeckTab({title:'另一頁'});dm.activateDeckTab(tab.id);}
        if(change==='revision')tab.baseRevision++;
        release();assert.equal(await pending,false);
        assert.equal(ai.aiLoading.value,false);assert.equal(ai.showCoachDialog.value,null);
        assert.doesNotMatch(JSON.stringify(ai.aiMessages.value),/不應落盤|deck_actions/);
        assert.deepEqual([JSON.stringify(tab.deck),tab.historyIndex],[before,0]);
        assert.equal(chatPosts(calls).filter(c=>c.body.context.coach_cancel==='fixture').length,1);
    }
});
