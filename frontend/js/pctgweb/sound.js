import { options } from './adapter.js';

// Crisp synthesized tabletop SFX (card snaps, shuffles, impacts, coin ping, chimes).
let audio,noise;
export function enableAudio(){
 if(!options.sound)return;
 try{
  if(!audio){
   audio=new AudioContext();
   noise=audio.createBuffer(1,audio.sampleRate,audio.sampleRate);
   const data=noise.getChannelData(0);for(let i=0;i<data.length;i++)data[i]=Math.random()*2-1;
  }
  if(audio.state==='suspended')audio.resume().catch(()=>{});
 }catch{audio=null}
}
export function play(name){
 if(!audio||!options.sound||audio.state!=='running')return;
 const ctx=audio,start=ctx.currentTime;
 function wave(a,b,duration,v,type,delay=0){
  const t=start+delay,g=ctx.createGain();
  g.gain.setValueAtTime(.0001,t);g.gain.exponentialRampToValueAtTime(v,t+.012);g.gain.exponentialRampToValueAtTime(.0001,t+duration);
  g.connect(ctx.destination);
  const raw=type==='noise',node=raw?ctx.createBufferSource():ctx.createOscillator(),filter=raw?ctx.createBiquadFilter():node;
  if(raw){node.buffer=noise;filter.type='bandpass';filter.Q.value=.8;node.connect(filter)}else node.type=type;
  filter.frequency.setValueAtTime(a,t);filter.frequency.exponentialRampToValueAtTime(b,t+duration);
  filter.connect(g);node.start(t);node.stop(t+duration);
 }
 if(name==='hit'){wave(180,32,.52,.25,'sine');wave(3800,110,.62,.48,'noise');wave(95,28,.42,.16,'triangle',.04)}
 else if(name==='charge'){wave(420,2400,.45,.15,'noise');wave(220,760,.36,.05,'triangle')}
 else if(name==='slide'){wave(5400,420,.22,.14,'noise');wave(320,120,.1,.05,'sine',.05)}
 else if(name==='phase'){wave(360,720,.28,.06,'sine');wave(540,1080,.28,.05,'triangle',.08)}
 else if(name==='heal'){wave(523,1046,.32,.06,'sine');wave(659,1318,.34,.05,'sine',.09)}
 else if(name==='spark'){wave(880,1760,.24,.06,'triangle');wave(1320,2640,.28,.04,'sine',.06)}
 else if(name==='flip'){wave(3800,6800,.24,.06,'noise');wave(2400,2350,.44,.06,'sine');wave(4200,4180,.3,.035,'sine')}
 else if(name==='land'){wave(2600,980,.12,.1,'noise');wave(1450,1380,.26,.05,'sine');wave(2800,2600,.2,.025,'sine',.08)}
 else wave(1180,680,.06,.045,'sine');
}
