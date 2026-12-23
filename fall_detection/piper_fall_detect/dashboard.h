// =====================================================================
//  PIPER fall node — web dashboard (served from the ESP32)
//  Live thermal view, detector state, event log, and a zone painter for
//  marking floor / bed / ignore areas without reflashing.
// =====================================================================
#pragma once
#include <pgmspace.h>

const char INDEX_HTML[] PROGMEM = R"rawliteral(<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>PIPER Fall Sensor</title>
<style>
:root{--bg:#111214;--card:#1b1c1f;--line:#2e3035;--text:#eceef2;--muted:#8b9099;
--ok:#22c55e;--warn:#f59e0b;--alert:#ef4444;--info:#60a5fa}
*{box-sizing:border-box}
body{margin:0;padding:16px;background:var(--bg);color:var(--text);
font:14px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;display:flex;justify-content:center}
.wrap{width:100%;max-width:520px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin-bottom:12px}
.head{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:10px}
h1{font-size:17px;margin:0}
.sub{color:var(--muted);font-size:12px}
.badge{padding:12px;border-radius:8px;text-align:center;font-weight:700;letter-spacing:.03em;margin-bottom:12px;border:1px solid}
.b-ok{background:rgba(34,197,94,.12);color:var(--ok);border-color:var(--ok)}
.b-idle{background:rgba(139,144,153,.12);color:var(--muted);border-color:var(--line)}
.b-warn{background:rgba(245,158,11,.15);color:var(--warn);border-color:var(--warn)}
.b-alert{background:rgba(239,68,68,.22);color:var(--alert);border-color:var(--alert);animation:blink .7s infinite alternate}
@keyframes blink{from{opacity:.65}to{opacity:1}}
.view{position:relative;background:#000;border-radius:8px;overflow:hidden;border:1px solid var(--line)}
canvas{width:100%;height:auto;aspect-ratio:4/3;display:block;touch-action:none}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:10px}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-top:12px}
.stat{background:#0c0d0f;border:1px solid var(--line);border-radius:6px;padding:7px 4px;text-align:center}
.lbl{font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
.val{font-weight:700;margin-top:2px;font-variant-numeric:tabular-nums}
button{padding:9px 12px;border-radius:6px;border:1px solid #474a52;background:#26282d;color:var(--text);font-size:13px;cursor:pointer}
button:active{background:#33363c}
button.primary{border-color:var(--alert);color:#fff;background:#7f1d1d}
button.sel{outline:2px solid var(--info)}
label{font-size:12px;color:var(--muted);cursor:pointer;display:flex;gap:4px;align-items:center}
.ev{font-family:ui-monospace,Consolas,monospace;font-size:12px;color:#c9ccd3;max-height:170px;overflow:auto;margin:0;padding:0;list-style:none}
.ev li{padding:3px 0;border-bottom:1px solid #24262b}
.hint{color:var(--muted);font-size:12px;margin-top:8px}
textarea{width:100%;height:120px;background:#0c0d0f;color:#c9ccd3;border:1px solid var(--line);border-radius:6px;font:11px ui-monospace,Consolas,monospace;margin-top:8px}
.hidden{display:none}
</style>
</head>
<body>
<div class="wrap">
 <div class="card">
  <div class="head"><h1>PIPER Fall Sensor</h1><span class="sub" id="node">—</span></div>
  <div id="badge" class="badge b-idle">CONNECTING…</div>
  <div class="sub" id="ai" style="text-align:center;margin:-4px 0 8px">AI: –</div>
  <div class="view"><canvas id="cv" width="320" height="240"></canvas></div>
  <div class="row">
   <label><input type="checkbox" id="smooth" checked>Smooth</label>
   <label><input type="checkbox" id="zones" checked>Zones</label>
   <label><input type="checkbox" id="mask">Body mask</label>
   <span class="sub" id="cell" style="margin-left:auto">row – col –</span>
  </div>
  <div class="grid">
   <div class="stat"><div class="lbl">Posture</div><div class="val" id="posture">–</div></div>
   <div class="stat"><div class="lbl">Motion</div><div class="val" id="motion">–</div></div>
   <div class="stat"><div class="lbl">On floor</div><div class="val" id="floor">–</div></div>
   <div class="stat"><div class="lbl">H / W</div><div class="val" id="ratio">–</div></div>
   <div class="stat"><div class="lbl">Top row</div><div class="val" id="top">–</div></div>
   <div class="stat"><div class="lbl">vs standing</div><div class="val" id="hvs">–</div></div>
   <div class="stat"><div class="lbl">Frames/s</div><div class="val" id="fps">–</div></div>
   <div class="stat"><div class="lbl">MQTT</div><div class="val" id="mqtt">–</div></div>
  </div>
  <div class="row">
   <button class="primary" onclick="act('/clear')">Clear alert</button>
   <button onclick="act('/ok')">Person says they're OK</button>
  </div>
 </div>

 <div class="card">
  <div class="head"><h1>Events</h1><span class="sub">newest first</span></div>
  <ul class="ev" id="events"><li>—</li></ul>
 </div>

 <div class="card">
  <div class="head"><h1>Teach: sitting vs lying</h1><span class="sub" id="tuneNow">–</span></div>
  <ol class="hint" style="margin:0;padding-left:18px">
   <li>Stand in view for 5 s, until "vs standing" shows about 100%.</li>
   <li>Press a Record button. You get 5 s to get into position, then it records for 6 s.</li>
   <li>Do each pose 2–3 times, in different spots on the floor.</li>
   <li>Press <b>Save to sensor</b>.</li>
  </ol>
  <div class="row">
   <button onclick="rec('sit')">Record SITTING</button>
   <button onclick="rec('lie')">Record LYING</button>
  </div>
  <div class="hint" id="recInfo">Sitting: 0 samples · Lying: 0 samples</div>
  <div class="row">
   <button onclick="saveTune()">Save to sensor</button>
   <button onclick="clearSamples()">Start over</button>
   <button onclick="resetTune()">Turn off</button>
  </div>
  <div class="hint" id="tuneMsg"></div>
 </div>

 <div class="card">
  <div class="head"><h1>Room zones</h1>
   <button id="editBtn" onclick="toggleEdit()">Edit zones</button></div>
  <div id="editor" class="hidden">
   <div class="row">
    <button class="brush" data-z="F" onclick="brush(this)">Floor</button>
    <button class="brush" data-z="B" onclick="brush(this)">Bed / sofa</button>
    <button class="brush" data-z="X" onclick="brush(this)">Ignore</button>
    <button class="brush" data-z="." onclick="brush(this)">Erase</button>
   </div>
   <div class="row">
    <button onclick="saveMask()">Save to sensor</button>
    <button onclick="revertMask()">Undo changes</button>
    <button onclick="showCode()">Copy for config.h</button>
    <button onclick="resetMask()">Reset to config.h</button>
   </div>
   <div class="hint">Paint on the image above. Floor = where the floor is visible.
    A person lying there counts as "on the floor". Bed/sofa = resting, never a fall.
    Ignore = heaters, TV, sunny windows.</div>
   <textarea id="code" class="hidden" readonly></textarea>
  </div>
  <div class="hint" id="zoneInfo"></div>
 </div>
</div>

<script>
const W=32,H=24,cv=document.getElementById('cv'),ctx=cv.getContext('2d');
const off=document.createElement('canvas');off.width=W;off.height=H;const octx=off.getContext('2d');
let aiMode='',mask='',savedMask='',editing=false,curBrush='F',painting=false,last=null;
const $=id=>document.getElementById(id);
const ZC={F:'rgba(96,165,250,.28)',B:'rgba(167,139,250,.35)',X:'rgba(120,120,120,.55)'};

function cmap(t,mn,mx){const n=Math.max(0,Math.min(1,(t-mn)/((mx-mn)||1)));
 return[255*Math.sqrt(n)|0,255*Math.pow(n,3)|0,255*Math.sin(n*Math.PI)|0];}

async function loadConfig(){
 try{const c=await(await fetch('/config',{cache:'no-store'})).json();
  mask=c.mask;savedMask=c.mask;$('node').textContent=c.node+' · '+c.mount+' mount · '+c.ip;
  aiMode=c.ai;$('ai').textContent=c.ai==='on'?'AI sees: –':c.ai==='off'?'AI model off (config.h)':'AI: no model yet (using rules)';
  $('zoneInfo').textContent='Zones: '+(c.mask_source==='saved'?'saved on sensor':'from config.h');
  const lh=c.params.lyingHeightFrac,lr=c.params.lyingRatioMax,on=[];
  if(lh<1)on.push('lying ≤ '+Math.round(lh*100)+'% of standing');
  if(lr>0)on.push('H/W ≤ '+lr.toFixed(2));
  $('tuneNow').textContent=on.length?on.join(' · ')+(c.tune_source==='saved'?' (taught)':' (config.h)'):'not taught yet';
 }catch(e){setTimeout(loadConfig,2000);}
}

function draw(d){
 const img=octx.createImageData(W,H);
 for(let i=0;i<W*H;i++){const[r,g,b]=cmap(d.pixels[i],d.min,d.max);
  img.data[i*4]=r;img.data[i*4+1]=g;img.data[i*4+2]=b;img.data[i*4+3]=255;}
 octx.putImageData(img,0,0);
 ctx.imageSmoothingEnabled=$('smooth').checked;
 ctx.drawImage(off,0,0,cv.width,cv.height);
 const sx=cv.width/W,sy=cv.height/H;
 if(($('zones').checked||editing)&&mask.length===W*H){
  for(let i=0;i<W*H;i++){const z=mask[i];if(ZC[z]){ctx.fillStyle=ZC[z];ctx.fillRect((i%W)*sx,((i/W)|0)*sy,sx,sy);}}
 }
 if($('mask').checked&&d.body){
  ctx.fillStyle='rgba(255,255,255,.25)';
  for(let i=0;i<W*H;i++)if(d.body[i]==='1')ctx.fillRect((i%W)*sx,((i/W)|0)*sy,sx,sy);
 }
 if(d.present&&d.box[0]>=0){
  ctx.strokeStyle=d.alert?'#ef4444':(d.state==='DESCENT'||d.state==='ON_FLOOR'||d.state==='SAT_DOWN')?'#f59e0b':'#22c55e';
  ctx.lineWidth=2;ctx.strokeRect(d.box[0]*sx,d.box[1]*sy,(d.box[2]-d.box[0]+1)*sx,(d.box[3]-d.box[1]+1)*sy);
  ctx.fillStyle=ctx.strokeStyle;ctx.beginPath();ctx.arc((d.f.cx+.5)*sx,(d.f.cy+.5)*sy,4,0,7);ctx.fill();
  ctx.setLineDash([4,3]);ctx.beginPath();ctx.moveTo(0,(d.f.top+.5)*sy);ctx.lineTo(cv.width,(d.f.top+.5)*sy);ctx.stroke();ctx.setLineDash([]);
 }
}

function badge(d){
 const b=$('badge');
 if(d.age>3000){b.textContent='NO SENSOR DATA';b.className='badge b-alert';return;}
 if(d.alert&&d.level==='check'){b.textContent='CHECK: ARE YOU OKAY? — '+d.reason.replace(/_/g,' ');b.className='badge b-warn';return;}
 if(d.alert){b.textContent='FALL DETECTED — '+d.reason.replace(/_/g,' ');b.className='badge b-alert';return;}
 if(d.state==='DESCENT'){b.textContent='SUDDEN DROP — FALL ALERT IN 15 s UNLESS YOU STAND UP';b.className='badge b-warn';return;}
 if(d.state==='SAT_DOWN'){b.textContent='SITTING AFTER A DROP — CHECKING';b.className='badge b-warn';return;}
 if(d.state==='ON_FLOOR'){b.textContent='PERSON ON FLOOR — CHECKING';b.className='badge b-warn';return;}
 if(d.present&&d.posture==='floor'){b.textContent='LYING ON THE FLOOR — ALERT IF STILL FOR 30 s';b.className='badge b-warn';return;}
 if(d.present&&d.posture==='low'&&d.f.floor>=0.05){b.textContent='SITTING ON THE FLOOR — ASKING IF STILL THERE IN 10 min';b.className='badge b-warn';return;}
 if(!d.present){b.textContent='ROOM EMPTY';b.className='badge b-idle';return;}
 b.textContent='NORMAL';b.className='badge b-ok';
}

async function loop(){
 try{
  const d=await(await fetch('/data'+($('mask').checked?'?body=1':''),{cache:'no-store'})).json();
  draw(d);badge(d);sample(d);
  $('posture').textContent=d.present?d.posture+(d.still?' · still':''):'–';
  $('motion').textContent=d.present?d.f.motion.toFixed(2):'–';
  $('floor').textContent=d.present?Math.round(d.f.floor*100)+'%':'–';
  $('ratio').textContent=d.present?d.f.ratio.toFixed(2):'–';
  $('top').textContent=d.present?d.f.top.toFixed(1):'–';
  $('hvs').textContent=(d.present&&d.f.hvs>=0)?Math.round(d.f.hvs*100)+'%':'–';
  $('fps').textContent=d.fps.toFixed(1);
  $('mqtt').textContent=d.mqtt;
  if(aiMode==='on')$('ai').textContent=d.ai?'AI sees: '+d.ai.toUpperCase()+' '+Math.round(d.aip*100)+'%':'AI sees: –';
 }catch(e){}
 setTimeout(loop,150);
}

async function events(){
 try{const e=await(await fetch('/events',{cache:'no-store'})).json();
  $('events').innerHTML=e.length?e.map(x=>'<li>'+fmt(x.ago)+' ago — '+x.text+'</li>').join(''):'<li>No events yet</li>';
 }catch(e){}
 setTimeout(events,2000);
}
function fmt(ms){const s=Math.round(ms/1000);if(s<60)return s+'s';const m=Math.floor(s/60);if(m<60)return m+'m '+(s%60)+'s';return Math.floor(m/60)+'h '+(m%60)+'m';}
async function act(u){try{await fetch(u,{method:'POST'});}catch(e){}}

// ---- teach sitting vs lying ----
let R={mode:null,start:0,until:0};
const S={sit:{h:[],r:[]},lie:{h:[],r:[]}};
const NAME={sit:'SITTING',lie:'LYING'};
function msg(t){$('tuneMsg').textContent=t;}
function rec(m){if(R.mode)return;const t=Date.now();R={mode:m,start:t+5000,until:t+11000,n:0,nh:0};}
function sample(d){
 if(!R.mode)return;const t=Date.now();
 if(t>=R.until){
  msg(R.n===0?'Nobody seen — make sure you are in view and try again.':
      R.nh===0?'Recorded, but your standing height was not known. Stand in view for 5 s first, then record again.':
      'Done! Stand up, then record the next one.');
  R.mode=null;showSamples();return;}
 if(t<R.start){msg('Get into position: '+NAME[R.mode]+' in '+Math.ceil((R.start-t)/1000)+' s…');return;}
 msg('Recording '+NAME[R.mode]+' — hold the pose ('+Math.ceil((R.until-t)/1000)+' s)');
 if(!d.present)return;
 const s=S[R.mode];s.r.push(d.f.ratio);R.n++;
 if(d.f.hvs>=0){s.h.push(d.f.hvs);R.nh++;}
}
function pct(a,p){const b=[...a].sort((x,y)=>x-y);return b[Math.min(b.length-1,Math.max(0,Math.round(p*(b.length-1))))];}
function rng(a,k){if(!a.length)return'';return' ('+(k?Math.round(pct(a,.1)*100)+'–'+Math.round(pct(a,.9)*100)+'% of standing':
 'H/W '+pct(a,.1).toFixed(2)+'–'+pct(a,.9).toFixed(2))+')';}
function showSamples(){
 $('recInfo').textContent='Sitting: '+S.sit.r.length+' samples'+(S.sit.h.length?rng(S.sit.h,1):rng(S.sit.r,0))+
  ' · Lying: '+S.lie.r.length+' samples'+(S.lie.h.length?rng(S.lie.h,1):rng(S.lie.r,0));}
// threshold halfway between "highest lying" and "lowest sitting" (ignoring the odd 10% outliers)
function split(lie,sit){if(lie.length<5||sit.length<5)return null;
 const hi=pct(lie,.9),lo=pct(sit,.1);return{hi,lo,ok:hi<lo,mid:(hi+lo)/2};}
async function saveTune(){
 const h=split(S.lie.h,S.sit.h),r=split(S.lie.r,S.sit.r);
 if(!h&&!r){msg('Not enough yet — record SITTING and LYING at least once each.');return;}
 if(!(h&&h.ok)&&!(r&&r.ok)){msg('Sitting and lying looked too alike. Press "Start over", sit up straight, lie fully flat, and try again.');return;}
 const hv=(h&&h.ok)?h.mid:1,rv=(r&&r.ok)?r.mid:0;
 try{const res=await fetch('/tune',{method:'POST',body:'lyingHeightFrac='+hv.toFixed(2)+';lyingRatioMax='+rv.toFixed(2)});
  if(!res.ok)throw 0;
  msg('Saved! '+(h&&h.ok?'Lying is now at or below '+Math.round(hv*100)+'% of your standing height. ':'')+
      'Test it: sit on the floor for 1 minute — it should stay NORMAL.');
  loadConfig();
 }catch(e){msg('Save failed — check the sensor is still connected and try again.');}
}
function clearSamples(){S.sit={h:[],r:[]};S.lie={h:[],r:[]};R.mode=null;showSamples();msg('Cleared. Ready when you are.');}
async function resetTune(){if(!confirm('Turn off the sitting/lying check (back to config.h)?'))return;
 try{await fetch('/tune',{method:'POST',body:'default'});}catch(e){}msg('Turned off.');loadConfig();}

// ---- zone editor ----
function toggleEdit(){editing=!editing;$('editor').classList.toggle('hidden',!editing);
 $('editBtn').textContent=editing?'Done':'Edit zones';if(editing)brush(document.querySelector('.brush'));}
function brush(el){curBrush=el.dataset.z;document.querySelectorAll('.brush').forEach(b=>b.classList.toggle('sel',b===el));}
function cellAt(ev){const r=cv.getBoundingClientRect();
 const x=Math.floor((ev.clientX-r.left)/r.width*W),y=Math.floor((ev.clientY-r.top)/r.height*H);
 return(x>=0&&x<W&&y>=0&&y<H)?{x,y}:null;}
function paint(c){if(!c||mask.length!==W*H)return;const i=c.y*W+c.x;
 mask=mask.substring(0,i)+curBrush+mask.substring(i+1);}
cv.addEventListener('pointerdown',e=>{if(!editing)return;painting=true;cv.setPointerCapture(e.pointerId);paint(cellAt(e));});
cv.addEventListener('pointermove',e=>{const c=cellAt(e);if(c)$('cell').textContent='row '+c.y+' col '+c.x;
 if(editing&&painting)paint(c);});
cv.addEventListener('pointerup',()=>painting=false);
async function saveMask(){try{const r=await fetch('/mask',{method:'POST',body:mask});
 if(r.ok){savedMask=mask;$('zoneInfo').textContent='Zones: saved on sensor';}else alert('Save failed');}catch(e){alert('Save failed');}}
function revertMask(){mask=savedMask;}
async function resetMask(){if(!confirm('Go back to the zones in config.h?'))return;
 try{await fetch('/mask',{method:'POST',body:'default'});}catch(e){}loadConfig();}
function showCode(){let s='static const char* const ROOM_MASK[24] = {\n';
 for(let y=0;y<H;y++)s+='  "'+mask.substr(y*W,W)+'",  // '+y+'\n';s+='};';
 const t=$('code');t.value=s;t.classList.remove('hidden');t.select();
 try{navigator.clipboard.writeText(s);}catch(e){}}

loadConfig();loop();events();
</script>
</body>
</html>
)rawliteral";
