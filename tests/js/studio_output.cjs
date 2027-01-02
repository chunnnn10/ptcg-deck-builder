'use strict';
// node --test tests/js/studio_output.cjs  (uses the same local Vue watchers as the editor)
const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');
const fs = require('node:fs');
const scripts = ['vendor/vue-3.5.40.global.prod','deck_codec','deck_manager','studio_output','io_manager']
    .map(f => new vm.Script(fs.readFileSync(`frontend/js/${f}.js`, 'utf8'), {filename:f}));
function setup() {
    const clock = new Map();
    const s = vm.createContext({AbortController, queueMicrotask, navigator:{},
        setTimeout(fn,ms) { clock.set(ms,fn); return ms; }, clearTimeout(ms) { clock.delete(ms); },
        fetch: async url => {
            assert.equal(url,'/api/deck/validate');
            return {ok:true,json: async()=>({success:true,validation:{ok:false,structure_ok:true,total_cards:2}})};
        }});
    scripts.forEach(script=>script.runInContext(s));
    const dm = s.useDeckManager(), account = s.Vue.ref(1);
    const io = s.useIOManager(dm.deck,dm.addToDeck,dm.currentDeckName,{deckSession:dm,getSessionId:()=>account.value});
    const add = id=>dm.openImportedDeckTab({title:'同名',cards:[{printingId:id,name:'同名卡'}],meta:{sourceRef:{key:id},unresolved:[{name:'缺卡',qty:1}]}});
    add('A');
    return {s,clock,io,out:io.studioOutput,add,account,dm};
}

test('同標題、同張數、不同分頁：介面切換保留快照，直接呼叫舊介面亦不會預覽另一分頁',async()=>{
    const {io,out,add}=setup();
    await io.openPrintModal();
    add('B');
    out.switchTo('json');
    assert.equal(JSON.parse(out.preview).sourceRef.key,'A');
    assert.equal(out.changed,true);
    await io.switchOutput('print');
    await io.switchOutput('text');
    out.switchTo('json');
    assert.ok(!out.preview || JSON.parse(out.preview).sourceRef.key==='A');
    await io.openExportModal();
    out.switchTo('json');
    assert.equal(JSON.parse(out.preview).sourceRef.key,'B');
});

test('慢回應取消：舊核對和舊剪貼簿結果不會重新開啟介面或串到新帳戶',async()=>{
    const {s,clock,io,out,account}=setup();
    const original = s.fetch;
    let release;
    s.fetch = () => new Promise(resolve=>{ release=()=>resolve({ok:false,json:()=>({error:'invalid_content'})}); });
    const job = io.openExportModal();
    await s.Vue.nextTick();
    clock.get(5000)();
    assert.equal(out.slow,true);
    assert.equal(out.ready,false);
    io.closeOutput();
    s.fetch = original;
    await io.openExportModal();
    release(); await job;
    assert.equal(io.outputError.value,'');
    assert.equal(out.slow,false);
    s.navigator.clipboard={writeText:()=>new Promise(r=>{release=r;})};
    const copying=out.copyPreview();
    account.value++;
    release(); await copying;
    assert.deepEqual([out.kind,out.preview,out.note,out.pending],['','','','']);
});

test('核對張數不符不匯出；下載遭拒不報成功，改用複製或讀回同一牌組',async()=>{
    const {s,io,out}=setup();
    const original=s.fetch;
    s.fetch=async()=>({ok:true,json:async()=>({success:true,validation:{ok:true,structure_ok:true,total_cards:3}})});
    await io.openExportModal();
    assert.match(io.outputError.value,/張數與原表不符/);
    assert.equal(out.ready,false);
    assert.equal(out.preview,'');
    s.fetch=original;
    await io.openExportModal();
    out.switchTo('json');
    const doc=out.preview;
    assert.equal(JSON.parse(doc).unresolved[0].qty,1);
    let fail=true, clicks=0, copied;
    s.Blob=Blob;
    s.URL={createObjectURL:()=>'blob:test',revokeObjectURL(){}};
    s.document={createElement:()=>({click(){if(fail)throw Error('denied');clicks++;}})};
    s.navigator.clipboard={writeText:async text=>{copied=text;}};
    out.downloadJSON();
    assert.match(io.outputError.value,/未能下載 JSON/);
    assert.equal(out.note,'');
    await out.copyPreview();
    assert.equal(copied,doc);
    fail=false;
    out.retry();
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(out.preview,doc);
    out.downloadJSON();
    assert.equal(clicks,1);
    assert.match(out.note,/已要求下載/);
    assert.doesNotMatch(out.note,/已儲存|已下載|成功/);
});

test('分享檔：關閉後丟棄準備中的副本；如 IO 有原 Blob 直接用，毋須再合成',async()=>{
    const {s,io,out,dm}=setup();
    dm.openImportedDeckTab({title:'PNG', cards:[{printingId:'A'},{printingId:'B'}]});
    s.File=require('node:buffer').File;
    s.URL={revokeObjectURL(){}};
    let sent, finish;
    s.navigator.canShare=data=>data.files?.[0]?.type==='image/png';
    s.navigator.share=async data=>{sent=data.files[0];};
    const blob=new Blob(['fixture'],{type:'image/png'});
    const img={src:'blob:test',naturalWidth:40,naturalHeight:25,decode:async()=>{}};
    const canvas={getContext:()=>({drawImage(){}}), toBlob(cb){finish=cb;}};
    s.document={createElement:()=>canvas};
    await io.openPrintModal();
    io.studioOutputLayer.value={querySelector:()=>img};
    Object.assign(io.deckSheet.value,{width:40,height:25,url:img.src});
    assert.equal(out.needsFile,true);
    const task=out.share();
    await new Promise(resolve=>setImmediate(resolve));
    assert.deepEqual([canvas.width,canvas.height],[40,25]);
    io.closeOutput();
    finish(blob);
    await task;
    assert.deepEqual([out.note,out.pending,out.canShare,sent,canvas.width],['','',false,undefined,0]);
    await io.openPrintModal();
    Object.assign(io.deckSheet.value,{blob,url:'blob:second'});
    assert.equal(out.needsFile,false);
    assert.equal(out.canShare,true);
    await out.share();
    assert.equal(sent.name,io.deckSheet.value.filename);
    assert.equal(await sent.text(),await blob.text());
});

test('Live 逐行編號與張數欄位須相符，tw: 與同一裸編號可並存',async()=>{
    const {s,io}=setup(), validate=s.fetch;
    for (const override of [{card_id:'B'},{count:2},{}]) {
        const row={printingId:'tw:A',card_id:'A',qty:1,count:1,ptcgl_code:'Card TST 1',method:'printing',...override};
        s.fetch=async url=>url.endsWith('validate')?validate(url):Response.json({success:true,deck_string:'1 Card TST 1',
            resolution_stats:{total_cards:1,exported_cards:1},resolved_local:[row],unresolved:[]});
        await io.openLiveModal();io.livePartialConfirmed.value=true;
        assert.equal(io.canCopyLive.value,!Object.keys(override).length);
    }
});
