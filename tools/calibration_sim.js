/*
  node tools/calibration_sim.js

  Tests the timing-calibration maths (static/js/calibrate-core.js) on simulated microphone
  recordings, with no browser: quiet laptop mics, audio processing that turns the speaker down,
  room echoes, Bluetooth delay, someone singing or clapping during the measurement, and clap mode
  with and without headphones. Each line shows the true delay in its name and what was measured.
  "REFUSED" is the right answer where nothing measurable was played (e.g. no beep reached the mic).
*/
const fs=require('fs'),vm=require('vm');
const ctx={window:{},document:{addEventListener(){},dispatchEvent(){},getElementById:()=>null,querySelectorAll:()=>[]},performance:{now:()=>0},localStorage:{getItem:()=>null},CustomEvent:function(){},console,Math,Float32Array,Float64Array,Map,WeakMap,Promise,setTimeout,setInterval,clearInterval,Array};
ctx.window=ctx; vm.createContext(ctx);
for (const f of ['audio.js','calibrate-core.js']) vm.runInContext(fs.readFileSync(require('path').join(__dirname,'..','static','js',f),'utf8'),ctx);
const C=ctx.Vox.calib, sr=48000, T0=1.5, times=Array.from({length:10},(_,i)=>T0+i*0.6);
let seed=7; const rnd=()=>{seed=(seed*16807)%2147483647;return seed/2147483647;}; const g=()=>{let u=rnd()||1e-9,v=rnd();return Math.sqrt(-2*Math.log(u))*Math.cos(2*Math.PI*v);};
function sim(o){
  const N=Math.round(sr*(T0+6.6)), x=new Float32Array(N), sw=C.makeSweep(sr);
  for(let i=0;i<N;i++) x[i]=(o.noise??0.003)*g();
  if(o.sing) for(let i=0;i<N;i++){const t=i/sr; [1,.6,.4,.3].forEach((a,k)=>x[i]+=o.sing*a*Math.sin(2*Math.PI*196*(k+1)*t*(1+0.003*Math.sin(2*Math.PI*5.5*t))));}
  const add=(t,amp,wave)=>{const s=Math.round(t*sr); for(let j=0;j<wave.length&&s+j<N;j++) if(s+j>=0) x[s+j]+=amp*wave[j];};
  const clap=new Float32Array(Math.round(0.04*sr)).map((_,j)=>g()*Math.exp(-j/(0.006*sr)));
  times.forEach((ct,k)=>{
    if(o.blip!==0){ const a=o.blip??0.05; add(ct+o.delay,a,sw); (o.echo||[]).forEach(([d,r])=>add(ct+o.delay+d,a*r,sw)); }
    if(o.claps && k>=2) add(ct+o.clapDelay+(rnd()*2-1)*o.clapJit, o.claps, clap);
    if(o.randomClaps) add(ct+rnd()*0.5, o.randomClaps, clap);
  });
  const blocks=[]; for(let i=0;i<N;i+=768) blocks.push({t:i/sr,data:x.slice(i,i+768)}); return blocks;
}
const S=[
 ["laptop, quiet room, true 38 ms", {delay:0.038}, "speakers"],
 ["very quiet mic (blip 0.004)", {delay:0.041, blip:0.004}, "speakers"],
 ["AEC-attenuated blip 0.0012", {delay:0.04, blip:0.0012}, "speakers"],
 ["blip removed entirely", {delay:0.04, blip:0}, "speakers"],
 ["user SINGS loudly meanwhile", {delay:0.045, sing:0.25}, "speakers"],
 ["user CLAPS randomly meanwhile", {delay:0.045, randomClaps:0.4}, "speakers"],
 ["room echoes", {delay:0.036, echo:[[0.004,0.9],[0.011,0.7],[0.023,0.5]]}, "speakers"],
 ["Bluetooth 230 ms", {delay:0.23}, "speakers"],
 ["NO blip, user claps randomly", {blip:0, randomClaps:0.4}, "speakers"],
 ["NO blip, user sings", {blip:0, sing:0.25}, "speakers"],
 ["NO blip, user claps ON the beat", {blip:0, claps:0.3, clapDelay:0.05, clapJit:0.01}, "speakers"],
 ["blip .0012 + singing", {delay:0.04, blip:0.0012, sing:0.1}, "speakers"],
 ["clap, headphones (no loopback), claps 60±12", {blip:0, claps:0.3, clapDelay:0.06, clapJit:0.012}, "clap"],
 ["clap on laptop speakers, loop 40, claps 85±12", {delay:0.04, claps:0.3, clapDelay:0.085, clapJit:0.012}, "clap"],
 ["clap, quiet claps 0.05, loop louder 0.1", {delay:0.04, blip:0.1, claps:0.05, clapDelay:0.02, clapJit:0.01}, "clap"],
 ["clap, headphones, EARLY clapper -30±10", {blip:0, claps:0.3, clapDelay:-0.03, clapJit:0.01}, "clap"],
 ["clap, laptop, early -20±10, loop 40", {delay:0.04, claps:0.3, clapDelay:-0.02, clapJit:0.01}, "clap"],
 ["clap, sloppy ±60", {blip:0, claps:0.3, clapDelay:0.05, clapJit:0.06}, "clap"],
];
for(const [n,o,m] of S){ const t=Date.now(); const r=C.measure(sim(o),times,sr,m);
  console.log(n.padEnd(46), m.padEnd(8), r.ok?`OK ${r.ms.toFixed(1)} ms ±${r.spread.toFixed(1)}`:`REFUSED (${r.reason})`, `found ${r.found}/${r.total}`, (Date.now()-t)+"ms"); }
