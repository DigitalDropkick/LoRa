"use strict";
(() => {
const panel=$("station-panel"), body=$("st-body"), tabs=$("st-tabs"), msg=$("st-status");
let prefs={}, operator=false, view="", rev=0, polling, selected="", lastReport, lastNode;
const map=window.stationMap;
const date=t=>t?new Date(t*1000).toLocaleString():"—";
const val=v=>v===undefined||v===null?"—":typeof v==="object"?JSON.stringify(v):String(v);
const cell=v=>esc(val(v)), tile=(title,value,sub="")=>`<div class="st-tile"><small>${esc(title)}</small><strong>${cell(value)}</strong><small>${esc(sub)}</small></div>`;
const button=(label,action,extra="")=>`<button type="button" data-do="${esc(action)}" ${extra}>${esc(label)}</button>`;
const nodeButton=(id,name)=>button(name||id,"node:"+id);
const empty='<p>No matching records in this interval.</p>';
const grid=html=>'<div class="st-grid">'+html+'</div>';
const row=html=>'<div class="st-row">'+html+'</div>';
function table(cols,rows){
 return rows.length?'<div class="st-scroll"><table><thead><tr>'+cols.map(c=>'<th>'+esc(c)+'</th>').join("")+'</tr></thead><tbody>'+rows.map(r=>'<tr>'+r.map(v=>'<td>'+v+'</td>').join("")+'</tr>').join("")+'</tbody></table></div>':empty;
}
function list(rows){
 if(!rows?.length)return empty;
 const cols=[...new Set(rows.flatMap(Object.keys))];
 return table(cols,rows.map(r=>cols.map(k=>cell(["at","observed","tested","opened","requested","time","resolved","updated","response_time"].includes(k)?date(r[k]):r[k]))));
}
function details(title,rows,open=false){
 return `<details ${open?"open":""}><summary>${esc(title)} · ${rows?.length||0}</summary>${list(rows)}</details>`;
}
async function get(url,body){
 const response=await fetch(url,body?{method:"POST",headers:{"Content-Type":"application/json","X-MeshDeck-Control":"1"},body:JSON.stringify(body),redirect:"error"}:{cache:"no-store"});
 const result=await response.json().catch(()=>({}));
 if(!response.ok)throw Error(typeof result.detail==="string"?result.detail:"Station request unavailable");
 return result;
}
const owner=body=>get("/api/radio/workspace",body);
const report=(params={})=>get("/api/station?"+new URLSearchParams(params));
async function save(key,value){
 prefs=await owner({action:"save",key,value});
 msg.textContent="Saved on station";
}
function showError(e){msg.textContent=e.message||"Station unavailable";}
function period(hours){
 return '<select aria-label="History window" id="st-window">'+[[1,"1 hour"],[24,"24 hours"],[168,"7 days"],[720,"30 days"],[0,"All retained"]].map(([h,t])=>`<option value="${h}" ${h===hours?"selected":""}>${t}</option>`).join("")+'</select>';
}
const summary=d=>grid(tile("Unique over radio",d.unique,"Distinct senders")+tile("Shared",d.shared,"Two or more receivers")+Object.entries(d.stations).map(([r,s])=>tile(r.toUpperCase(),s.nodes+" nodes",(s.exclusive||0)+" exclusive · "+(s.direct||0)+" direct receptions")).join(""));
function badgeTime(d){
 return `<p>${d.start?date(d.start):"Earliest retained"} – ${date(d.end)} · ${d.count} observations${d.count>d.sampled?" · reception analysis uses newest "+d.sampled:""}. Radio counts exclude MQTT. A received packet does not prove two-way reach.</p>`;
}
function questions(){
 return operator?`<details><summary>Ask Kestrel about this report</summary>
 <p>Your question and summarized numerical evidence go to Kestrel’s configured provider. Node IDs, names, messages, notes and locations are omitted from the automatic summary. Leave private details out of your question.</p>
 <textarea id="st-question" maxlength="600" placeholder="Which receiver has the stronger evidence? What should I check next?"></textarea>
 ${button("Ask Kestrel","ask")}<p id="st-answer" role="status"></p></details>`:"";
}
function directory(d){
 const records=new Map(d.records.map(r=>[r.node,r]));
 const items=Object.values(d.archive);
 for(const n of d.records)if(!d.archive[n.node])items.push({id:n.node});
 items.sort((a,b)=>Number(!!prefs["profile:"+b.id]?.watch)-Number(!!prefs["profile:"+a.id]?.watch)||(records.get(b.id)?.last||0)-(records.get(a.id)?.last||0));
 return row('<input id="st-find" class="st-grow" placeholder="Name, ID, hardware, tag, note or receiver" aria-label="Search station">'+button("Watchlist","watched"))+
 '<div id="st-directory">'+table(["Node","ID","RF receivers","Last seen","Hardware","Tags"],items.map(n=>{
 const r=records.get(n.id),p=prefs["profile:"+n.id]||{};
 return [nodeButton(n.id,(p.watch?"★ ":"")+(n.name||n.id)),cell(n.id),esc(Object.keys(r?.receivers||{}).join(" + ")||(r?.mqtt?"MQTT":"—")),date(r?.last),cell(n.hardware),cell(p.tags)+`<span hidden>${esc(p.note||"")}</span>`];
 }))+'</div>';
}
function chart(events,signal=false){
 const canvas=$("st-chart");if(!canvas)return;
 const ctx=canvas.getContext("2d");canvas.width=1000;canvas.height=200;
 const colors={rook:"#59d7c7",solar:"#ffbd78"};
 if(signal){
  events.slice().reverse().forEach((p,i)=>{if(!finite(p.snr)||!p.rf)return;
    ctx.fillStyle=colors[p.receiver]||"#bab4f9";
    ctx.fillRect(10+974*i/Math.max(1,events.length-1),Math.max(0,Math.min(192,80-4*p.snr)),6,7);
  });
 }else{
  const kinds=[...new Set(events.map(p=>p.kind))];
  kinds.forEach((kind,i)=>{const y=i*196/kinds.length;ctx.fillStyle="#a7c0d7";ctx.font="16px sans-serif";ctx.fillText(kind,5,y+17);
    events.slice().reverse().forEach((p,j)=>{if(p.kind!==kind)return;ctx.fillStyle=colors[p.receiver]||"#b7ade7";ctx.globalAlpha=finite(p.snr)?Math.max(.3,Math.min(1,.85+p.snr/35)):0.55;ctx.fillRect(140+850*j/events.length,y+2,6,Math.max(4,190/kinds.length-4));ctx.globalAlpha=1;});
  });
 }
}
function packets(d){
 return table(["Observed","Radio","From","To","Type","Path","SNR","RSSI","Hops","Packet","Pair"],d.events.map(p=>[date(p.at),cell(p.receiver),nodeButton(p.node),cell(p.target),cell(p.kind),cell(p.path),cell(p.snr),cell(p.rssi),cell(p.hops),cell(p.packet_id),p.matched?"✓":""]));
}
function diagnosis(d){
 const rows=d.records[0], paths=Object.keys(rows?.receivers||{}),t=d.traces||[],power=d.latest.deviceMetrics?.value;
 const checks=[];
 if(!paths.length)checks.push("No confirmed RF reception in this sample. Check receiver health and channel configuration.");
 else checks.push("Radio evidence from "+paths.join(", ")+". "+(Object.values(rows.receivers).some(r=>r.direct)?"Direct reception recorded.":"No direct reception confirmed."));
 if(!t.length)checks.push("No trace on this page. A manual trace can check the return path.");
 else checks.push(t.filter(r=>r.rf_verified).length+" of "+t.length+" displayed traces verified over RF. Last outcome: "+t[0].state+".");
 if(finite(power?.batteryLevel)&&power.batteryLevel<=20)checks.push("Last reported battery was low. Check freshness before acting.");
 if(rows&&Date.now()/1000-rows.last>86400)checks.push("Last observation is over a day old. Refresh history before requesting telemetry.");
 return '<h3>Diagnostic checks</h3>'+checks.map(t=>'<p>'+esc(t)+'</p>').join("");
}
function profile(d,id){
 const n=d.archive[id]||{}, p=prefs["profile:"+id]||{}, r=d.records[0]||{}, times=d.totals.map(t=>t.first);
 const quick=operator?row([["traceroute","Rook trace"],["solar","Solar trace"],["request_nodeinfo","Node info"],["telemetry","Telemetry"],["position_request","Position"],["send","Message"],["queue_send","Queue"],["favorite","Favorite"]].map(([k,l])=>button(l,"radio:"+k)).join("")):"";
 return `<h2>${esc(n.name||id)}</h2><p>${esc([id,n.short_name,n.hardware,n.role,n.firmware].filter(Boolean).join(" · "))}</p>
 ${grid(tile("First recorded",times.length?date(Math.min(...times)):"—")+tile("Latest observation",date(r.last),r.last?age(Date.now()/1000-r.last):"")+tile("Retained in window",d.count,"Observations, including repeats")+tile("Paired packets",d.matched,"Same sender, ID, type and channel within 60s"))}
 ${quick}<p>Refresh reads the database. Radio commands require a separate confirmation. Neighbor reports are shown when advertised.</p>
 ${questions()}${diagnosis(d)}
 ${list(Object.entries(r.receivers||{}).map(([receiver,v])=>({receiver,...v,last:date(v.last)})))}
 <h3>Last reported values</h3>${grid(Object.entries(d.latest).map(([k,g])=>tile(k,g.value instanceof Array?g.value.join(", "):Object.entries(g.value).map(([a,b])=>a+" "+b).join(" · "),g.receiver+" · "+date(g.at))).join("")||empty)}
 <p>Positions are rounded unless precise map display is selected. Each reading has its own observation time.</p>
 ${details("Advertised neighbors",d.neighbors,true)}${details("Observed links",d.links)}${details("Trace routes",d.traces,true)}
 ${details("Delivery tests",d.deliveries)}${details("Message metadata",d.messages)}${details("Telemetry requests",d.requests)}${details("Field tests",d.surveys)}${details("Tester reports",d.testers)}${details("Alerts",d.alerts)}${details("Terminal notes",d.notes)}
 ${operator?`<h3>Shared watchlist</h3><label><input type="checkbox" id="st-watch" ${p.watch?"checked":""}> Watch this node</label>
 <input id="st-tags" value="${esc(p.tags||"")}" placeholder="Tags" maxlength="100">
 <textarea id="st-note" maxlength="1200" placeholder="Operator notes">${esc(p.note||"")}</textarea>${button("Save profile","saveProfile")}`:""}
 <h3>Signal trend · oldest to newest</h3><canvas id="st-chart"></canvas>
 <p>RF SNR by observation · teal Rook · amber Solar</p>
 ${packets(d)}${details("Measurements and reported positions",d.events)}${details("All retained counts by type and receiver",d.totals)}`;
}
function comparison(d){
 const delta=d.differences;
 return summary(d)+badgeTime(d)+row(button("Replay on map","replay")+button("Daily briefing","brief"))+questions()+
 '<h3>Matched receptions</h3>'+grid(tile("Likely same packet",d.matched,"Same sender, ID, type and channel within 60s")+["snr","rssi"].map(k=>tile("Solar minus Rook · "+k.toUpperCase(),delta[k]?delta[k].median+" dB":"—",(delta[k]?.samples||0)+" paired direct samples")).join(""))+
 '<h3>Collector status</h3>'+list(d.heartbeat.map(h=>({...h,last:date(h.last)})))+directory(d);
}
function briefing(d){
 const alerts=prefs.alerts||{}, overdue=Object.keys(prefs).filter(k=>k.startsWith("profile:")&&prefs[k].watch).map(k=>k.slice(8)).filter(id=>!d.records.find(n=>n.node===id&&Date.now()/1000-n.last<(alerts.hours||12)*3600));
 const newNodes=Object.values(d.archive).filter(n=>n.updated>=d.start&&!d.records.find(r=>r.node===n.id));
 return '<h2>Daily briefing</h2>'+summary(d)+badgeTime(d)+
  '<p>'+d.heartbeat.map(h=>esc(h.receiver)+" · "+(h.connected?"connected":"disconnected")+" · last update "+date(h.last)).join("<br>")+'</p>'+
  '<h3>Watchlist past threshold</h3>'+row(overdue.map(n=>nodeButton(n)).join("")||"None")+
  '<p>Watchlist threshold applies to observations in the last day. Archive entries updated without a packet in this window: '+newNodes.length+'</p>'+
  list(Object.entries(d.kinds).map(([kind,count])=>({kind,count})))+
  (operator?'<h3>Local alerts while this dashboard is open</h3>'+row('<label>Silence threshold (hours)<input id="st-hours" type="number" min="1" max="24" value="'+cell(alerts.hours||12)+'"></label><label>Quiet from<input id="st-quiet" type="time" value="'+cell(alerts.quiet||"22:00")+'"></label><label>Until<input type="time" id="st-wake" value="'+cell(alerts.wake||"07:00")+'"></label>'+button("Save alerts","alerts")+button("Browser notifications","notify")):"");
}
function homeOrder(){
 const blocks=[...document.querySelectorAll("#overview > .overview-block,#overview > #station-summary,#overview > #reception-evidence")];
 blocks.forEach((b,i)=>b.dataset.layout=b.id||"block-"+i);
 return blocks;
}
function arrange(){
 const blocks=homeOrder();
 const anchor=document.querySelector("#overview .station-summary-row");
 for(const k of prefs.layout?.order||[]){
  const item=blocks.find(b=>b.dataset.layout===k);if(item&&anchor)anchor.before(item);
 }
}
function tools(){
 return '<h2>Customize overview</h2>'+homeOrder().map((b,i)=>row(button("↑","up:"+i)+esc(b.querySelector(".block-label,h3,strong")?.textContent||"Receivers"))).join("")+
 '<h3>Saved map views</h3><p>Save the center and zoom. Opening a bookmark never enables an online provider.</p>'+row('<input placeholder="Name this view" maxlength="40" id="st-map-name">'+button("Save map center","saveMap"))+row(Object.keys(prefs).filter(k=>k.startsWith("map:")).map(k=>button(k.slice(4),"map:"+k)).join(""))+
 '<h3>Jump to</h3>'+row([...document.querySelectorAll("#primary-nav a")].map(a=>button(a.title,"go:"+a.dataset.nav)).join(""))+'<p>Ctrl K opens search. Escape closes this panel.</p>';
}
function numberInput(id,title,value,min,max){
 return `<label>${title}<input type="number" step="any" id="st-${id}" value="${value}" min="${min}" max="${max}"></label>`;
}
function model(){
 return '<h2>Compare antenna heights</h2><p>Center your map on a proposed transmitter. This samples 24 bearings at eight distances using local terrain, Earth curvature (4/3 radius) and 60% first Fresnel clearance. Link budget uses free-space loss. Buildings, foliage and interference are excluded.</p>'+
 grid([["h1","Current height (m)",5,0,500],["h2","Proposed height (m)",12,0,500],["rx","Receiver height (m)",1.5,0,500],["km","Radius (km)",5,0.1,50],["mhz","Frequency (MHz)",915,100,3000],["tx","TX power (dBm)",20,-50,50],["gain","Combined gains (dBi)",3,-20,80],["loss","Cable loss (dB)",1,0,100],["threshold","Sensitivity (dBm)",-125,-180,0]].map(a=>numberInput(...a)).join(""))+
 row(button("Model map center","predict")+button("Move map","go:map"))+'<div id="st-model"></div>';
}
let overlay,player,playTimer;
function clearOverlay(){
 clearInterval(fieldRefresh);
 clearInterval(playTimer);
 if(overlay)overlay.remove();
 player?.remove();
 map.getContainer().classList.remove("st-history");
}
function mapMode(history=false){
 clearOverlay();panel.close();location.hash="#/map";
 $("map-layers-panel").classList.add("hidden");
 $("map-layers-btn").setAttribute("aria-expanded","false");
 if(!map.getPane("stationPane"))map.createPane("stationPane").style.zIndex="450";
 map.getContainer().classList.toggle("st-history",history);
 overlay=L.layerGroup().addTo(map);
 player=document.createElement("div");player.id="st-player";player.className="st-row";
 map.getContainer().parentElement.append(player);
 setTimeout(()=>map.invalidateSize(),150);
}
const tip=text=>{const span=document.createElement("span");span.textContent=text;return span;};
const dot=(pos,color,txt,radius=6)=>L.circleMarker(pos,{pane:"stationPane",radius,color,fillOpacity:.74,weight:1.5}).bindTooltip(tip(txt)).addTo(overlay);
function closeMap(){
 const exit=document.createElement("button");exit.textContent="Back to live";exit.onclick=clearOverlay;player.append(exit);
}
function replay(d){
 if(!d.timeline?.length)throw Error("No observations for playback. Select a wider interval.");
 mapMode(true);
 const start=d.timeline[0][0],end=d.end;
 player.innerHTML=`<strong id="st-clock"></strong><button id="st-play">Play</button><input aria-label="Replay time" id="st-time" type="range" min="${start}" max="${end}" value="${end}" step="any"><select id="st-speed"><option>10</option><option selected>100</option><option>1000</option><option>10000</option></select>×<select id="st-rx"><option value="">All receivers</option>${Object.keys(d.stations).map(k=>'<option>'+esc(k)+'</option>').join("")}</select><small id="st-legend"></small>`;
 closeMap();
 const slider=$("st-time");
 function draw(){
  overlay.clearLayers();const t=Number(slider.value),which=$("st-rx").value;
  $("st-clock").textContent=date(t);
  const nodes=new Map();
  for(const [at,id,r,path,pos,snr] of d.timeline){
   if(at>t)break;if(which&&r!==which)continue;
   if(!nodes.has(id))nodes.set(id,{rf:new Set()});
   const n=nodes.get(id);if(pos){n.pos=pos;n.fix=at;}
   n.at=at;n.snr=snr;
   if(["direct_rf","relayed_rf","lora_hop_unknown"].includes(path))n.rf.add(r);
   if(path==="mqtt_assisted")n.mqtt=true;
  }
  for(const e of d.edges||[]){
   if(which||e.observed>t||t-e.observed>3600)continue;
   const a=nodes.get(e.from_node),b=nodes.get(e.to_node);
   if(a?.pos&&b?.pos&&a.fix<=e.observed&&b.fix<=e.observed&&e.observed-Math.min(a.fix,b.fix)<=3600)
    L.polyline([a.pos,b.pos],{pane:"stationPane",weight:1.5,color:"#9fbad4",opacity:.55}).addTo(overlay);
  }
  let placed=0;
  for(const [id,n] of nodes){
   if(!n.pos)continue;placed++;
   const color=t-n.at>86400?"#8d96a1":n.rf.size>1?"#62e09a":n.rf.has("rook")?"#68acff":n.rf.has("solar")?"#ffac58":n.rf.size?"#63ddd1":n.mqtt?"#bf90ff":"#99a5ba";
   dot(n.pos,color,[id,...n.rf,date(n.fix),num(n.snr," dB")].join(" · ")).on("click",()=>window.openStation(id));
  }
  $("st-legend").textContent=placed+" placed / "+nodes.size+" observed · green shared · blue Rook · amber Solar · purple MQTT · gray stale or unknown. Latest recorded fix in window.";
 }
 slider.oninput=draw;$("st-rx").onchange=draw;
 $("st-play").onclick=()=>{
  if($("st-play").textContent==="Pause"){clearInterval(playTimer);$("st-play").textContent="Play";return;}
  if(+slider.value>=end-1)slider.value=start;
  $("st-play").textContent="Pause";
  playTimer=setInterval(()=>{slider.value=Math.min(end,+slider.value+Number($("st-speed").value)/4);draw();if(+slider.value>=end-1)$("st-play").click();},250);
 };
 draw();
}
async function predict(){
 if(!window.stationElevation)throw Error("Open Map first to load local terrain.");
 const v={};for(const input of body.querySelectorAll("input")){if(!input.value||!input.reportValidity())return;v[input.id.slice(3)]=+input.value;}
 const center=map.getCenter(),cache=new Map(),ground=await window.stationElevation(center,cache), turn=rev;
 if(!finite(ground))throw Error("Terrain is missing at map center.");
 const dots=[],counts=[0,0];let missing=0;
 for(let i=0;i<24;i++){
  if(turn!==rev||!panel.open)return;
  msg.textContent="Sampling terrain · bearing "+(i+1)+" / 24";
  const ray=[],rad=i*Math.PI/12;
  for(let j=1;j<=8;j++){
   const km=v.km*j/8,d=km*1000;
   const point={lat:center.lat+km*Math.cos(rad)/111.2,lng:center.lng+km*Math.sin(rad)/(111.2*Math.cos(center.lat*Math.PI/180))};
   const alt=await window.stationElevation(point,cache);
   const margin=v.tx+v.gain-v.loss-32.44-20*Math.log10(v.mhz*km)-v.threshold;
   if(!finite(alt)||ray.some(p=>!finite(p.alt))){missing++;ray.push({alt,d});continue;}
   const clear=[v.h1,v.h2].map((h,k)=>{
    const ok=margin>=0&&ray.every(p=>{
     const f=p.d/d,bulge=p.d*(d-p.d)/(2*8495000),zone=.6*Math.sqrt(299.792458/v.mhz*p.d*(d-p.d)/d);
     return ground+h+(alt+v.rx-ground-h)*f>p.alt+zone+bulge;
    });
    if(ok)counts[k]++;return ok;
   });
   dots.push({point,clear,margin});ray.push({alt,d});
  }
 }
 if(turn!==rev||!panel.open)return;
 mapMode();
 for(const {point,clear,margin} of dots)dot(point,clear[0]&&clear[1]?"#62e09a":clear[1]?"#65bdff":clear[0]?"#ffca75":"#fa8181","Modeled · free-space margin "+num(margin," dB"));
 player.textContent="Modeled clear samples "+counts[0]+" → "+counts[1]+" / "+dots.length+" · "+missing+" missing. Blue gains · amber losses · green both · red neither. Sparse samples, not verified coverage.";
 closeMap();
 if(dots.length)map.fitBounds(dots.map(x=>x.point));
}
let survey=null,watch=null,requestArea=null;
function surveyView(){
 return '<h2>Field survey</h2><p>GPS is recorded only after Start. Keep this page open in the foreground. Tracks remain in this browser until you save to the private station. A nearby reception in time is not proof of a route.</p>'+
 row(button("Start GPS","startGPS")+button("Stop","stopGPS")+button("Plot track","plotGPS")+button("Save track","saveGPS")+button("Clear draft","clearGPS"))+
 '<p id="st-gps">'+(survey?.points.length||0)+' fixes · '+(watch===null?"Stopped":"Recording")+'</p>'+
 row(Object.keys(prefs).filter(k=>k.startsWith("survey:")).map(k=>button(date(+k.slice(7)/1000),"survey:"+k)).join(""))+
 '<h3>Pair with a recorded test</h3><p>Use a known mobile test node for the survey. A trace requires confirmation. Saved tracks can be compared against the test node’s RF observations.</p>'+
 '<input id="st-mobile" placeholder="!node ID" value="'+cell(survey?.node||"")+'">'+row(button("Choose mobile node","bindGPS")+button("Review trace","probeGPS"));
}
function startGPS(){
 if(watch!==null||!navigator.geolocation)throw Error("GPS unavailable or already running");
 survey=survey||{started:Date.now(),points:[]};
 watch=navigator.geolocation.watchPosition(p=>{
  const fixes=survey.points;
  if(fixes.length&&p.timestamp-fixes.at(-1)[0]<5000)return;
  fixes.push([p.timestamp,p.coords.latitude,p.coords.longitude,Math.round(p.coords.accuracy)]);
  if($("st-gps"))$("st-gps").textContent=fixes.length+" fixes · ±"+fixes.at(-1)[3]+" m";
  $("desk-open").textContent="● GPS "+fixes.length;
  if(fixes.length>=1000)stopGPS();
 },error=>{stopGPS();msg.textContent=error.message;},{enableHighAccuracy:true,timeout:30000});
}
function stopGPS(){
 if(watch!==null)navigator.geolocation.clearWatch(watch);
 watch=null;$("desk-open").textContent="⌕ Station";
 if($("st-gps"))$("st-gps").textContent=(survey?.points.length||0)+" fixes · Stopped";
}
async function plotSurvey(track){
 if(!track?.points.length)throw Error("No GPS fixes yet.");
 const end=Math.ceil(track.points.at(-1)[0]/1000)+30;
 const d=track.node?await report({hours:Math.ceil((end-track.started/1000)/3600)+1,end}):null;
 mapMode();const line=track.points.map(p=>p.slice(1,3));
 L.polyline(line,{pane:"stationPane",color:"#749fbb",weight:3}).addTo(overlay);
 for(const [t,lat,lng,accuracy] of track.points){
  const matches=new Set((d?.timeline||[]).filter(e=>e[1]===track.node&&Math.abs(e[0]-t/1000)<30&&["direct_rf","relayed_rf","lora_hop_unknown"].includes(e[3])).map(e=>e[2]));
  dot([lat,lng],matches.size>1?"#66e1ac":matches.has("solar")?"#ffac58":matches.size?"#65bcff":"#8696a6",date(t/1000)+" ±"+accuracy+"m · "+([...matches].join(", ")||"Unconfirmed"),4);
 }
 player.textContent="Recorded track · RF within 30s of fix · blue Rook · amber Solar · green shared · gray unconfirmed";closeMap();
 map.fitBounds(line,{maxZoom:17});
}
function storeView(info,local,nas){
 const size=b=>finite(b)?(b/1e9).toFixed(2)+" GB":"—";
 const layers=[...local.layers.map(l=>({...l,storage:"SSD"})),...(nas.layers||[]).map(l=>({...l,storage:"NAS"}))];
 return '<h2>Storage & maps</h2>'+grid(tile("Free on station",size(info.free))+tile("History",size(info.database))+tile("Google requests",info.google_requests, "Guard "+(info.google_limit||"off")+" · resets at UTC midnight or restart")+tile("Backup verified",date(info.backup?.at),info.backup?.state||"No verification recorded"))+
 list(layers.map(l=>({title:l.title,storage:l.storage,size:size(l.bytes),detail:l.resolution,date:l.data_date})))+
 '<h3>Kentucky public imagery</h3><p>Use a map rectangle up to 400 km². Only area bounds go to the public imagery catalog. Estimates vary by terrain and source tiling. The worker checks storage before downloading.</p>'+
 row(button("Draw rectangle","rectangle")+button("Use map bounds","bounds")+'<select id="st-resolution"><option value="native">Native</option><option value="overview">Overview</option></select><select id="st-place"><option value="ssd">Station SSD</option><option value="nas">NAS</option></select>'+button("Estimate","estimate"))+
 '<p id="st-estimate">'+cell(requestArea||"Pick a region first")+'</p>'+button("Confirm download","download","disabled")+
 '<h3>Worker status</h3><pre>'+cell(info.imagery||"No imagery worker report")+'</pre><h3>Optional spectrum receiver</h3><pre>'+cell(info.sdr||"No SDR measurements attached")+'</pre>';
}
function rectangle(){
 mapMode();player.textContent="Tap two opposite corners";closeMap();
 const layer=overlay;let first;
 function pick(e){
  if(overlay!==layer||!map.hasLayer(layer)){map.off("click",pick);return;}
  if(!first){first=e.latlng;dot(first,"#7de3d9","First corner");return;}
  map.off("click",pick);requestArea=L.latLngBounds(first,e.latlng).toBBoxString().split(",").map(Number);
  clearOverlay();open("Storage");
 }
 map.on("click",pick);layer.once("remove",()=>map.off("click",pick));
}
function waterfall(d){
 return '<h2>Packet waterfall</h2><p>Oldest to newest · one column per observation · teal Rook · amber Solar · brightness tracks SNR. This shows decoded activity, not a spectrum scan.</p><canvas id="st-chart"></canvas>'+
 grid(tile("Observations",d.count)+tile("Per minute",(d.count/Math.max(1,(d.end-d.start)/60)).toFixed(2))+tile("Matched",d.matched)+tile("RF senders",d.unique))+
 row(button(polling?"Pause":"Live · 10 s","live")+'<input placeholder="Filter ID, kind, path or radio" id="st-filter">')+packets(d);
}
const types={
 roundtrip:["#61e5a5","Verified round trip"],down:["#64b5ff","Pocket heard base"],
 up:["#ffc66b","Base heard mobile"],heard:["#54d7cc","Pocket heard other node"],
 timeout:["#ffb998","Trace timeout"],sample:["#93a2b4","GPS only"]
};
let fieldData,fieldRefresh;
function fieldUrl(hours){return "/api/station/field?"+new URLSearchParams({hours,precise:!!$("map-precise")?.checked});}
function fieldView(d,hours){
 const s=d.sync,c=d.counts,stamp=s.last_success_ms/1000,stale=!stamp||d.at-stamp>900;
 return row(period(hours)+button("Refresh","fieldRefresh")+button("Coverage map","fieldMap"))+
 '<h2>Field coverage</h2>'+grid(tile("Pocket journal",s.cursor?.toLocaleString()||"Awaiting sync",s.outcome||"No relay report")+
 tile(stale?"Sync overdue":"Last successful check",date(stamp),s.phone_cursor?"Phone checkpoint "+s.phone_cursor.toLocaleString():"")+
 tile("Pocket receptions",(c.heard||0)+(c.down||0),"With receiver GPS")+
 tile("Verified round trips",c.roundtrip||0,"Trace with location evidence"))+
 '<p>Checks run five minutes after the previous sync finishes. Counts include retained records in the selected window. Only the map refreshes automatically.</p>'+
 (d.limited?'<p>Sample limit reached. Narrow the interval for more detail.</p>':'')+
 row(button("Survey history","go:pocket/explore")+button("Home signals","go:home-signals"))+
 '<h3>Packet matches</h3>'+grid(tile("All three",d.three)+tile("Includes Pocket",d.mobile)+tile("Any two or more",d.matched))+
 '<p>Candidate matches share a sender and packet number within 60 seconds. Known channels and decoded kinds must agree. A generic packet or missing channel reduces certainty. Timing cannot establish relay order.</p>'+
 row('<select id="field-match" aria-label="Reception group"><option value="">All matches</option><option value="pocket">Includes Pocket</option><option value="three">All three</option><option value="rook">Includes Rook</option><option value="solar">Includes Solar</option></select><input id="field-node" placeholder="Sender ID or packet #" aria-label="Find packet">')+
 '<div id="field-groups"></div>';
}
function drawGroups(){
 const text=$("field-node").value.trim().toLowerCase(),which=$("field-match").value;
 const groups=fieldData.matches.filter(g=>(!which||(which==="three"?g.receivers.length===3:g.receivers.includes(which)))&&
 (g.node+" #"+g.packet).toLowerCase().includes(text));
 $("field-groups").innerHTML='<p>'+groups.length+' shown from '+fieldData.matches.length+' groups · Pocket first, up to 500</p>'+
 (groups.map(g=>'<details class="field-match"><summary>'+cell(g.node)+' · #'+cell(g.packet)+' · '+cell(g.receivers.join(" + "))+' · '+cell(date(g.at))+'</summary>'+
 '<p>'+cell(g.span)+' s observation spread · '+(g.partial?"Some packet metadata unavailable":"Compatible decoded metadata")+'</p>'+
 table(["Receiver","Offset","Kind","Path","Hops","RSSI","SNR","Channel","Relay byte"],g.readings.map(r=>[cell(r.receiver),cell((r.at-g.at).toFixed(2)+" s"),cell(r.kind),cell(r.path),cell(r.hops),cell(r.rssi),cell(r.snr),cell(r.channel),cell(r.relay_node)]))+
 row(nodeButton(g.node,"Node profile")+(g.receivers.includes("pocket")?button("Locate reception","fieldLocate:"+g.node+":"+g.packet+":"+g.at):""))+'</details>').join("")||empty);
}
function coverageMap(hours,locate){
 if(!fieldData.points.length)throw Error("No measured positions in this interval.");
 mapMode(true);
 const layer=overlay,bar=player;
 const options=(id,label,items)=>'<select aria-label="'+label+'" id="'+id+'">'+items.map(([k,v])=>'<option value="'+esc(k)+'">'+esc(v)+'</option>').join("")+'</select>';
 const peers=[...new Set(fieldData.points.filter(x=>x.type!=="sample").map(x=>x.peer))].sort();
 bar.innerHTML='<strong>Field coverage</strong>'+
 options("fc-base","Receiver",[[ "", "Combined"],["rook","Rook links"],["solar","Solar links"],["pocket","Pocket RX"]])+
 options("fc-kind","Evidence",[[ "", "All evidence"],["relay","Relayed only"],["direct","Direct only"],...Object.entries(types).map(([k,v])=>[k,v[1]])])+
 options("fc-peer","Node",[[ "", "All nodes"],...peers.map(n=>[n,n])])+
 '<button id="fc-back">Field report</button><small id="fc-info"></small>'+
 '<div class="fc-key">'+Object.values(types).concat([["#ca95ff","Relayed"],["#ff747c","Repeated timeouts"]]).map(([color,label])=>'<span style="color:'+color+'">● '+label+'</span>').join("")+'</div>';
 closeMap();
 $("fc-back").onclick=()=>{clearOverlay();open("Field","",hours);};
 if(locate)$("fc-peer").value=locate.node;
 function draw(fit=false){
  if(layer!==overlay||!map.hasLayer(layer))return;
  const base=$("fc-base").value,kind=$("fc-kind").value,peer=$("fc-peer").value;
  const cells=new Map(),bounds=[];
  layer.clearLayers();
  for(const p of fieldData.points){
   if(peer&&p.peer!==peer)continue;
   if(base&&(base==="pocket"?!["down","heard","sample"].includes(p.type):p.base!==base))continue;
   if(kind&&!(kind==="relay"?p.path==="relayed_rf":kind==="direct"?p.path==="direct_rf":p.type===kind))continue;
   if(locate&&(p.peer!==locate.node||p.packet_id!==locate.packet||Math.abs(p.at-locate.at)>60))continue;
   const key=[p.lat.toFixed(3),p.lon.toFixed(3)].join(",");
   if(!cells.has(key))cells.set(key,[]);
   cells.get(key).push(p);
  }
  for(const rows of cells.values()){
   const p=rows[0],pos=[p.lat,p.lon],ageDays=Math.max(0,(fieldData.at-p.at)/86400);
   const repeated=fieldData.precise&&p.type==="timeout"&&rows.filter(q=>q.type==="timeout"&&q.base===p.base&&q.peer===p.peer&&p.at-q.at<86400).length>=2;
   const color=repeated?"#ff747c":p.path==="relayed_rf"?"#ca95ff":types[p.type][0];
   const n=rows.filter(q=>q.type!=="sample").length;
   const marker=dot(pos,color,types[p.type][1]+" · "+date(p.at),n?6+Math.min(6,Math.log2(n)):3);
   marker.setStyle({fillOpacity:Math.max(.24,.9*Math.pow(.5,ageDays/30))});
   const popup=document.createElement("div");popup.className="field-popup";
   popup.append(tip(n+" radio observations · "+new Set(rows.map(q=>q.survey)).size+" surveys"));
   for(const q of rows.slice(0,15)){
    const line=document.createElement("p");
    line.textContent=[date(q.at),types[q.type][1],q.base,q.peer,q.path,q.rssi!=null?q.rssi+" dBm":null,q.snr!=null?q.snr+" dB":null,q.accuracy!=null?"GPS ±"+q.accuracy+" m":null].filter(Boolean).join(" · ");
    popup.append(line);
   }
   marker.bindPopup(popup);bounds.push(pos);
  }
  $("fc-info").textContent=cells.size+" cells · "+(fieldData.precise?"~100 m grouping":"Rounded locations · enable precise map for detail")+" · Latest radio evidence per cell · older fades · "+date(fieldData.at);
  if(fit&&bounds.length)map.fitBounds(bounds,{maxZoom:fieldData.precise?16:12,padding:[30,30]});
 }
 for(const id of ["fc-base","fc-kind","fc-peer"])$(id).onchange=()=>{locate=null;draw(true);};
 draw(true);
 fieldRefresh=setInterval(async()=>{
  if(document.hidden||layer!==overlay||!map.hasLayer(layer)||location.hash!=="#/map")return;
  try{
   const next=await get(fieldUrl(hours));
   if(layer!==overlay||!map.hasLayer(layer))return;
   fieldData=next;draw();
  }catch(e){if(layer===overlay&&$("fc-info"))$("fc-info").textContent="Refresh failed · last measurements retained";}
 },60000);
}

let labData,labRange;
const labTabs=["Antenna Lab","Time machine"];
const localInput=t=>new Date(t*1000-new Date(t*1000).getTimezoneOffset()*60000).toISOString().slice(0,16);
const labDate=id=>Math.floor(new Date($(id).value).getTime()/1000);
const delta=n=>n==null?"—":(n>0?"+":"")+n;
function labControls(){
 const {a,b,hours}=labRange;
 const input=(id,label,t)=>'<label>'+label+'<input type="datetime-local" id="'+id+'" value="'+localInput(t)+'"></label>';
 return '<div class="lab-controls">'+input("lab-a","A ends",a)+input("lab-b","B ends",b)+
 '<label>Each window<select id="lab-hours">'+[1,6,12,24,72,168,720].map(h=>'<option value="'+h+'" '+(hours===h?"selected":"")+'>'+h+' h</option>').join("")+'</select></label>'+
 button("Compare","labCompare")+button("Latest","labLatest")+'</div>';
}
function labView(d){
 const a=d.analytics,x=a.before,y=a.after,m=a.solar_minus_rook_direct_change;
 const fmt=(v,k)=>delta(v[k])+" ("+v[k+"_n"]+")";
 const pct=r=>r.observations?(100*r.mqtt/r.observations).toFixed(1)+"%":"—";
 const timeView=view==="Time machine";
 const badges=grid(tile("RF senders",x.nodes+" → "+y.nodes,"A → B · all three receivers")+
 tile("Direct SNR change",delta(m.snr)+" dB",m.snr_n+" shared senders · Solar − Rook")+
 tile("MQTT share",pct(x)+" → "+pct(y),"Of non-self observations"));
 const head=labControls()+'<p>A · '+date(x.start)+' – '+date(x.end)+'<br>B · '+date(y.start)+' – '+date(y.end)+'</p>'+
 (a.overlap?'<p>Windows overlap. Some receptions contribute to both.</p>':'')+
 (x.limited||y.limited?'<p>Sampled · newest 25,000 rows per receiver per window.</p>':'')+
 (!x.rf||!y.rf?'<p>One or both intervals lack RF records. Missing history cannot establish a loss.</p>':'')+badges+
 row(button(timeView?"Antenna Lab":"Time machine","tab:"+(timeView?"Antenna Lab":"Time machine"))+button("Compare on map","labMap"))+
 questions();
 const receivers=table(["Window","Receiver","RF","Direct","Nodes","Exclusive¹","UTC hours with RF"],[x,y].flatMap((r,i)=>Object.entries(r.receivers).map(([k,v])=>[i?"B":"A",k,v.rf,v.direct,v.nodes,cell(v.exclusive),v.active_hours])))+
 '<p>¹ Heard by just one fixed receiver. Activity does not measure uptime.</p>';
 const changes=table(["Sender","Heard","RF A → B","SNR Δ","Direct gap Δ","Paths A → B"],d.changes.map(c=>{
  const p=d.left.nodes[c.node],q=d.right.nodes[c.node];
  const paths=r=>Object.entries(r?.paths||{}).map(([k,n])=>cell(k)+" ×"+n).join(", ")||"—";
  return [nodeButton(c.node),c.state,(p?.rf||0)+" → "+(q?.rf||0),delta(c.snr_change),delta(c.snr),paths(p)+" → "+paths(q)];
 }));
 if(timeView)return head+grid(["A only","both","B only"].map(k=>tile(k,a.senders[k]||0,"Observed senders")).join(""))+
 '<h3>Network changes</h3><p>'+a.path_changes+' senders changed path types. SNR Δ pools all receivers, so a different receiver mix can move it. Direct gap Δ compares Solar minus Rook for the same sender.</p>'+
 table(["Window","Solar reading","Battery","Voltage","Channel use"],[x,y].map((s,i)=>[i?"B":"A",date(s.solar.at),s.solar.batteryLevel===101?"External power":cell(s.solar.batteryLevel)+"%",cell(s.solar.voltage)+" V",cell(s.solar.channelUtilization)+"%"]))+
 '<h3>Pocket receptions with GPS</h3>'+table(["Link","A","B"],[...new Set([...Object.keys(x.pocket_links),...Object.keys(y.pocket_links)])].map(k=>[cell(k),x.pocket_links[k]||0,y.pocket_links[k]||0]))+
 '<p>Map shows up to 1,500 fixes and 1,500 located receptions per window. Rings mark Pocket receptions. A gap in sampling cannot establish lost coverage.</p>'+
 receivers+changes;
 const events=Object.entries(prefs).filter(([k])=>k.startsWith("hardware:")).sort().reverse();
 return head+'<h3>Matched packets · Solar minus Rook</h3><p>Positive favors Solar. Medians in dB with reading counts in parentheses. Relay and unknown paths can have very different last hops. Use both-direct pairs to compare installations. Candidate matches use sender and packet number within 60 seconds.</p>'+
 table(["Window","Path","Pairs","SNR Δ","RSSI Δ"],[x,y].flatMap((r,i)=>["paired","direct"].map(k=>[i?"B":"A",k==="paired"?"Any":"Both direct",r[k].n,fmt(r[k],"snr"),fmt(r[k],"rssi")])))+
 '<p>Partial metadata · '+x.partial+' / '+y.partial+' pairs. Median change in direct RSSI gap across shared senders · '+fmt(m,"rssi")+' dB. Traffic, environment and receiver availability can also affect results.</p>'+
 (operator?'<h3>Hardware journal</h3>'+row('<input id="lab-note" maxlength="180" placeholder="What changed?" aria-label="Hardware note">'+button("Record at A end","labSave"))+
 '<p>Choose the change time in A. Select an entry for equal before and after windows once enough time has elapsed.</p>'+row(events.map(([k,v])=>button(date(v.at)+" · "+v.note,"labEvent:"+k)).join("")):"")+
 receivers+[d.left,d.right].map((s,i)=>'<details><summary>'+(i?"B":"A")+' · Exclusive senders</summary>'+Object.entries(s.exclusive).map(([name,ids])=>row(name+" "+(ids.map(n=>nodeButton(n)).join("")||"—"))).join("")+'</details>').join("")+
 '<h3>Direct receptions</h3><p>Median signals by UTC hour and estimated geography. Bearings and ranges use latest reported positions within each window. Missing positions leave geographic bands empty.</p>'+
 [d.left,d.right].map((s,i)=>'<details><summary>'+(i?"B":"A")+' · Direct signal bands</summary>'+table(["Receiver","Group","Band","Packets","SNR","RSSI"],s.bands.map(v=>[v.receiver,v.group,cell(v.band),v.n,fmt(v,"snr"),fmt(v,"rssi")]))+'</details>').join("");
}
function labMap(){
 const d=labData,name=view;
 mapMode(true);
 player.innerHTML='<strong>Time machine</strong><select id="lab-layer" aria-label="Historical layer"><option value="both">Changes</option><option value="A">A</option><option value="B">B</option></select><button id="lab-back">Report</button><small id="lab-count"></small>';
 closeMap();
 $("lab-back").onclick=()=>{clearOverlay();open(name);};
 function draw(){
  overlay.clearLayers();
  const mode=$("lab-layer").value,bounds=[];
  let count=0;
  for(const c of d.changes){
   const p=d.left.nodes[c.node],q=d.right.nodes[c.node],v=mode==="A"?p:mode==="B"?q:q||p;
   if(!v?.position)continue;
   const color=c.state==="A only"?"#ff965e":c.state==="B only"?"#5ff6bd":c.path_change?"#d29aff":"#7acaff";
   dot(v.position,color,c.node+" · "+c.state+" · "+date(v.last)+" · "+val(v.snr)+" dB · "+v.sources.join(", ")).on("click",()=>{clearOverlay();open("Profile",c.node);});
   bounds.push(v.position);count++;
   if(mode==="both"&&p?.position&&q?.position){
    bounds.push(p.position);L.polyline([p.position,q.position],{pane:"stationPane",color,weight:2,dashArray:"4 6",interactive:false}).addTo(overlay);
   }
  }
  for(const [label,s,color] of [["A",d.left,"#ff965e"],["B",d.right,"#5ff6bd"]]){
   if(mode!=="both"&&mode!==label)continue;
   for(const [t,lat,lon,base,path] of s.coverage){
    L.circleMarker([lat,lon],{pane:"stationPane",radius:10,color,fill:false,weight:2}).bindTooltip(tip(label+" · "+base+" · "+path+" · "+date(t))).addTo(overlay);
    bounds.push([lat,lon]);
   }
   for(const [t,lat,lon] of s.track){dot([lat,lon],color,"Pocket "+label+" · "+date(t),3);bounds.push([lat,lon]);}
  }
  $("lab-count").textContent=count+" located · Orange A only · Mint B only · Blue both · Violet path change · Small dots Pocket · Dashed lines join reported positions";
  if(bounds.length)map.fitBounds(bounds,{padding:[32,32],maxZoom:15});
 }
 $("lab-layer").onchange=draw;draw();
}

const planTabs=["Resilience","Repeater sites","Assignments"];
const planDefaults={hours:168,removed:"",offline:false,height:12,peer:2,freq:915,power:20,gain:3,loss:1,sensitivity:-130};
let planArgs={...planDefaults},planData;
const planFields={height:"Site height · m",peer:"Peer height · m",freq:"Frequency · MHz",power:"TX · dBm",gain:"Net antenna gain · dB",loss:"Cable loss · dB",sensitivity:"Sensitivity · dBm"};
const coord=p=>p.map(v=>v.toFixed(5)).join(", ");
function planView(d){
 const tabs=row(planTabs.filter(k=>k!==view).map(k=>button(k,"tab:"+k)).join("")+
 '<select id="plan-hours" aria-label="History window">'+[24,168,720].map(h=>'<option value="'+h+'" '+(h===planArgs.hours?"selected":"")+'>'+h/24+' days</option>').join("")+'</select>'+button("Refresh","planRefresh"));
 const header=tabs+'<p>'+date(d.at)+' · '+(planArgs.precise?"Precise positions":"Rounded to 0.01°. Enable precise locations on the map for finer planning.")+(d.limited?" · Limited history sample":"")+'</p>';
 if(view==="Assignments"){
  const saved=Object.entries(prefs).filter(([k])=>k.startsWith("assignment:")).sort().reverse();
  return header+'<h3>Survey queue</h3>'+row(button("Map priorities","planMap")+button("Field survey","tab:Survey"))+
  (operator?table(["Assignment","Area","State","Update"],saved.map(([k,v])=>[cell(v.label),button(coord([v.lat,v.lon]),"planSaved:"+k),v.state,button(v.state==="Done"?"Reopen":v.state==="Planned"?"Start":"Complete","planNext:"+k)])):"")+
  '<h3>Recommended checks · '+d.total+' cells</h3><p>Showing up to 60. Visit only places you can access safely with permission. Timeouts and one-way evidence lead the queue. Older evidence gets up to 14 extra points. A GPS fix alone says nothing about reception. Status changes only update the journal.</p>'+
  table(["Priority","Goal","Map","Evidence","Last seen","Queue"],d.tasks.map((t,i)=>[t.score,cell(t.reason),button(coord(t.position),"planTask:"+i),cell(t.counts),date(t.last),operator?button("Add","planAdd:"+i):"—"]));
 }
 if(view==="Repeater sites"){
  const r=d.ranking;
  return header+'<h3>Model a repeater</h3><div class="lab-controls">'+Object.entries(planFields).map(([k,v])=>'<label>'+v+'<input type="number" step="any" id="plan-'+k+'" value="'+planArgs[k]+'"></label>').join("")+'</div>'+
  row(button("Drop a pin","planPin")+button("Draw search area","planBox")+(planArgs.area?button("Recalculate","planRefresh"):"")+button("Clear area","planClear"))+
  '<p>Pick one point or two corners up to 1° apart. A 5 × 5 grid prioritizes sites with a base link. Scores give 10 per base, 4 per vulnerable peer, 3 per survey priority and 1 per other peer. Up to 24 located nodes and 12 survey targets.</p>'+
  '<p>Model only · 120 terrain intervals, 60% first Fresnel clearance and ≥10 dB free-space margin. Height required is terrain clearance at the candidate end. Vegetation, buildings, interference and actual antenna patterns can change the result.</p>'+
  (r?row(button("Map candidates","planMap")+'<strong>'+r.usable+' usable of '+r.tested+' sites · '+r.targets+' targets</strong>')+
  (r.sites.length?r.sites.map((s,i)=>'<details '+(!i?"open":"")+'><summary>#'+(i+1)+' · '+coord(s.position)+' · '+s.score+' points · '+s.ground+' m elevation</summary>'+
  row(button("Locate","planSite:"+i)+(operator?button("Queue visit","planVisit:"+i):""))+
  '<p>Passing links · '+cell(s.counts)+' · '+s.unknown+' unavailable or under 30 m</p>'+
  table(["Target","Class","km","Terrain","Fresnel m","Height needed m","Margin dB","Pass"],s.links.map(l=>[cell(l.target),l.kind,l.km,l.verdict,l.fresnel,l.required,l.margin,l.clear?"Yes":"—"]))+'</details>').join(""):'<p>No usable paths. Check terrain availability and target positions.</p>'):"");
 }
 const bases=Object.fromEntries(Object.entries(d.bases).map(([name,id])=>[id,name]));
 const ids=[...new Set([...Object.keys(bases),...d.nodes.flatMap(n=>n.paths.flatMap(p=>p.path)),...d.trips.flatMap(t=>t.outbound)])];
 const excluded=planArgs.removed.split(",");
 const path=p=>p.map(n=>esc(bases[n]||n)).join(" → ");
 return header+'<h3>Simulate an outage</h3><p>Select unavailable nodes. This only filters observed paths. No radio settings change.</p>'+
 '<div class="plan-choices">'+ids.map(n=>'<label><input type="checkbox" name="plan-id" value="'+esc(n)+'" '+(excluded.includes(n)?"checked":"")+'>'+esc(bases[n]||n)+'</label>').join("")+'</div>'+
 row('<label><input type="checkbox" id="plan-offline" '+(planArgs.offline?"checked":"")+'> No MQTT</label>'+button("Simulate","planRefresh")+button("Reset","planReset")+button("Map impact","planMap"))+
 grid(["retained","alternate","MQTT only","no path","removed"].map(k=>tile(k,d.states[k]||0,"Senders")).join(""))+
 '<p>Alternate means one or more observations were lost but an RF path remains. Only direct RF, complete trace return paths and MQTT observations qualify. '+d.unknown+' receptions lacked a complete RF path. No surviving recorded route does not prove isolation.</p>'+
 '<h3>Shared RF dependencies</h3>'+table(["Relay","Senders relying on relay across all known RF paths"],Object.entries(d.critical).map(([n,v])=>[nodeButton(n),v]))+
 '<h3>Sender paths</h3>'+table(["Sender","Scenario","Surviving RF bases","Recorded paths"],d.nodes.map(n=>[nodeButton(n.node),n.state,path(n.receivers).replaceAll(" → ",", ")||"—",n.paths.map(p=>(p.survives?"✓ ":"× ")+p.kind+" · "+path(p.path)+" ×"+p.count).join("<br>")]))+
 '<h3>Round trips · '+d.trips.filter(t=>t.broken).length+' affected of '+d.trips.length+'</h3>'+table(["Time","Out","Return","Scenario"],d.trips.map(t=>[date(t.at),path(t.outbound),path(t.back),t.broken?"Affected":"Intact"]));
}
function planPick(box){
 mapMode(true);const layer=overlay;let first;
 player.textContent=box?"Tap two opposite corners":"Tap a candidate site";closeMap();
 function pick(e){
  if(layer!==overlay)return;
  if(box&&!first){first=e.latlng;dot(first,"#77d6fd","First corner");player.firstChild.textContent="Tap opposite corner";return;}
  const b=L.latLngBounds(first||e.latlng,e.latlng);
  planArgs.area=[b.getSouth(),b.getWest(),b.getNorth(),b.getEast()].join(",");
  clearOverlay();open("Repeater sites");
 }
 map.on("click",pick);layer.once("remove",()=>map.off("click",pick));
}
function planPlot(focus,label){
 const name=view,d=planData,points=[];
 mapMode(true);
 const marker=(pos,color,text,r=7)=>{if(pos){points.push(pos);dot(pos,color,text,r).bindPopup(tip(text));}};
 if(focus)marker(focus,"#58efc4",label,10);
 else if(name==="Assignments")d.tasks.forEach((t,i)=>marker(t.position,t.score>=75?"#ff9a65":"#75d5ff",(i+1)+" · "+t.reason));
 else if(name==="Repeater sites"){
  for(const [k,id] of Object.entries(d.bases))marker(d.positions[id],"#71cfff",k);
  d.ranking.sites.forEach((s,i)=>marker(s.position,i?"#ffd680":"#54efbc","#"+(i+1)+" · "+s.score+" points",i?7:11));
  for(const l of d.ranking.sites[0]?.links||[]){
   const pos=l.kind==="survey"?d.tasks[+l.target-1]?.position:d.positions[l.target];
   if(pos&&l.clear){points.push(pos);L.polyline([d.ranking.sites[0].position,pos],{pane:"stationPane",color:"#58efc4",weight:2,dashArray:"4 5"}).addTo(overlay);}
  }
 }else{
  for(const n of d.nodes){
   marker(d.positions[n.node],({"no path":"#fa696c","removed":"#888","MQTT only":"#bb93ff","alternate":"#ffcf72"})[n.state]||"#5adbb4",n.node+" · "+n.state);
   for(const p of n.paths){
    const line=p.path.map(id=>d.positions[id]);
    if(p.kind!=="mqtt"&&line.every(Boolean))L.polyline(line,{pane:"stationPane",color:p.survives?"#5adbb4":"#fa696c",weight:2,interactive:false}).addTo(overlay);
   }
  }
  for(const [k,id] of Object.entries(d.bases))marker(d.positions[id],planArgs.removed.includes(id)?"#888":"#71cfff",k,10);
 }
 player.innerHTML='<button id="plan-back">Back to report</button><small>'+cell(focus?label:name==="Resilience"?"Red lost · Gold alternate · Purple MQTT · Mint retained · Gray removed":name==="Assignments"?"Orange higher priority · Blue other visits":"Mint best candidate and modeled links · Gold runners-up")+'</small>';
 if(!points.length)player.append("No located points");
 $("plan-back").onclick=()=>{clearOverlay();open(name);};closeMap();
 if(points.length)map.fitBounds(points,{padding:[35,35],maxZoom:planArgs.precise?16:12});
}
async function planAction(op,key){
 const d=planData;
 if(op==="planMap")return planPlot();
 if(op==="planSaved"){const v=prefs[key];return planPlot([v.lat,v.lon],v.label);}
 if(op==="planNext"){
  const v=prefs[key];await save(key,{...v,state:({"Planned":"In progress","In progress":"Done","Done":"Planned"})[v.state]});return open(view);
 }
 if(["planSite","planTask","planVisit","planAdd"].includes(op)){
  const t=["planSite","planVisit"].includes(op)?d.ranking.sites[+key]:d.tasks[+key];
  const label=t.reason||"Evaluate repeater site · "+t.score+" points";
  if(op==="planSite"||op==="planTask")return planPlot(t.position,label);
  const [lat,lon]=t.position;
  const exists=Object.entries(prefs).some(([k,v])=>k.startsWith("assignment:")&&v.state!=="Done"&&v.lat===lat&&v.lon===lon&&v.label===label);
  if(exists)throw Error("This visit is already queued.");
  await save("assignment:"+Date.now(),{lat,lon,label,state:"Planned",at:Date.now()/1000});return open("Assignments");
 }
 const next={...planArgs,hours:+$("plan-hours").value};
 if(view==="Resilience"){
  next.removed=[...body.querySelectorAll('input[name="plan-id"]:checked')].map(el=>el.value).join(",");
  if(next.removed.split(",").length>64)throw Error("Select at most 64 nodes.");
  next.offline=$("plan-offline").checked;
 }
 if(view==="Repeater sites"){
  for(const k of Object.keys(planFields)){
   next[k]=$("plan-"+k).valueAsNumber;
   if(!Number.isFinite(next[k]))throw Error("Check the radio parameters.");
  }
 }
 if(op==="planClear")delete next.area;
 if(op==="planReset"){next.removed="";next.offline=false;}
 planArgs=next;
 if(op==="planBox"||op==="planPin")return planPick(op==="planBox");
 return open(view);
}

const pages=["Search","Field",...labTabs,...planTabs,"Receivers","Packets","Briefing","Survey","Model","Storage","Customize"];
async function open(name="Search",id="",hours=id?0:24,page=0,end=0,live=false){
 const turn=++rev;view=name;selected=id;
 if(id)lastNode=id;
 if(!live){clearInterval(polling);polling=null;}
 if(!panel.open)panel.showModal();
 msg.textContent="";$("more-sheet").classList.add("hidden");
 if(!live){body.innerHTML="<p>Reading station history…</p>";panel.scrollTop=0;}
 tabs.innerHTML=[...pages,...(lastNode?["Profile"]:[])].map(k=>button(k,"tab:"+k,'aria-pressed="'+(view===k)+'"')).join("");
 try{
  if(planTabs.includes(name)){
   if(!live)body.innerHTML="<p>Reading routes and survey evidence…</p>";
   planArgs.precise=!!$("map-precise")?.checked;
   const params={...planArgs};
   if(name!=="Repeater sites")delete params.area;
   if(name!=="Resilience"){params.removed="";params.offline=false;}
   try{
    const data=await get("/api/station/plan?"+new URLSearchParams(params));
    if(turn!==rev)return;
    planData=data;body.innerHTML=planView(data);return;
   }catch(e){if(turn===rev)planArgs={...planDefaults};throw e;}
  }
  if(labTabs.includes(name)){
   const b=Math.floor(Date.now()/60000)*60;
   labRange??={a:b-86400,b,hours:24};
   const data=await get("/api/station/lab?"+new URLSearchParams({...labRange,precise:!!$("map-precise")?.checked}));
   if(turn!==rev)return;
   labData=data;body.innerHTML=labView(data);return;
  }
  if(name==="Field"){
   const data=await get(fieldUrl(hours));if(turn!==rev)return;
   fieldData=data;body.innerHTML=fieldView(data,hours);
   $("st-window").onchange=e=>open("Field","",+e.target.value);
   $("field-match").onchange=drawGroups;$("field-node").oninput=drawGroups;drawGroups();return;
  }
  if(name==="Survey"){body.innerHTML=button("Survey queue","tab:Assignments")+surveyView();return;}
  if(name==="Model"){body.innerHTML=model();return;}
  if(name==="Customize"){body.innerHTML=tools();return;}
  if(name==="Storage"){
   const results=await Promise.all([get("/api/station/storage"),get("/api/maps"),get("/api/maps/kentucky").catch(()=>({}))]);
   if(turn===rev)body.innerHTML=storeView(...results);return;
  }
  const query={hours,page,precise:!!$("map-precise")?.checked};
  if(end)query.end=end;if(id)query.node=id;
  if(name==="Briefing")query.hours=24;
  const d=await report(query);
  if(turn!==rev)return;
  lastReport=d;
  const more=d.more||["links","messages","traces","requests","alerts","testers","deliveries","surveys"].some(k=>d[k]?.length===100);
  const nav=row((name!=="Briefing"?period(hours):"")+button("Refresh","refresh")+(page?button("Newer","newer"):"")+(more?button("Older","older"):"")+(id?button("Show on map","locate"):""));
  const filter=$("st-filter")?.value||"";
  body.innerHTML=nav+(id?profile(d,id)+badgeTime(d):name==="Receivers"?comparison(d):name==="Briefing"?briefing(d):name==="Packets"?waterfall(d):directory(d)+badgeTime(d));
  if($("st-window"))$("st-window").onchange=e=>open(view,id,+e.target.value);
  if($("st-find")){
   const input=$("st-find");input.oninput=()=>{for(const tr of $("st-directory").querySelectorAll("tbody tr"))tr.hidden=!tr.textContent.toLowerCase().includes(input.value.toLowerCase());};
   if(name==="Search")input.focus();
  }
  if($("st-filter")){
   const el=$("st-filter");el.oninput=()=>body.querySelectorAll("tbody tr").forEach(tr=>tr.hidden=!tr.textContent.toLowerCase().includes(el.value.toLowerCase()));
   el.value=filter;el.oninput();
  }
  chart(d.events,!!id);
 }catch(e){if(turn===rev){body.innerHTML=button("Retry","tab:"+name);showError(e);}}
}
let estimateKey="";
function area(){return {bounds:requestArea,detail:$("st-resolution").value,storage:$("st-place").value};}
async function act(action){
 const [op,...args]=action.split(":"),key=args.join(":"),hours=+($("st-window")?.value??24);
 if(op==="tab")return key==="Field"?open("Field","",0):open(key,key==="Profile"?lastNode:"");
 if(op.startsWith("plan"))return planAction(op,key);
 if(op==="labMap")return labMap();
 if(["labCompare","labLatest","labEvent","labSave"].includes(op)){
  const h=+$("lab-hours").value,now=Math.floor(Date.now()/60000)*60;
  let a=labDate("lab-a"),b=labDate("lab-b");
  if(op==="labLatest"){b=now;a=b-h*3600;}
  if(op==="labSave"){
   if(!(a>0&&a<=now))throw Error("Choose a past change time in A.");
   await save("hardware:"+Date.now(),{at:a,note:$("lab-note").value.trim()});return open(view);
  }
  if(op==="labEvent"){a=prefs[key].at;b=a+h*3600;}
  if(!(a>0&&a<b&&b<=now))throw Error("Choose increasing historical times or a shorter window.");
  labRange={a,b,hours:h};return open(view);
 }
 if(op==="fieldRefresh")return open("Field","",hours);
 if(op==="fieldMap")return coverageMap(hours);
 if(op==="fieldLocate")return coverageMap(hours,{node:args[0],packet:+args[1],at:+args[2]});
 if(op==="node")return open("Profile",key);
 if(op==="refresh")return open(view,selected,hours);
 if(op==="older"||op==="newer")return open(view,selected,hours,lastReport.page+(op==="older"?1:-1),Math.ceil(lastReport.end));
 if(op==="watched"){$("st-find").value="★";$("st-find").oninput();return;}
 if(op==="live"){
  if(polling){clearInterval(polling);polling=null;return open("Packets","",hours);}
  polling=setInterval(()=>open("Packets","",hours,0,0,true),10000);return open("Packets","",hours,0,0,true);
 }
 if(op==="radio"){panel.close();return window.stationControl(selected,key==="solar"?"traceroute":key,key==="solar"?"solar":"rook");}
 if(op==="ask"){
  const text=$("st-answer"),question=$("st-question").value.trim();
  text.textContent="Asking Kestrel…";
  const result=await owner({action:"ask",question,node:selected||null,hours,...(labTabs.includes(view)?{lab:labRange}:{})});
  text.textContent=result.answer;return;
 }
 if(op==="saveProfile")return save("profile:"+selected,{watch:$("st-watch").checked,note:$("st-note").value,tags:$("st-tags").value});
 if(op==="brief")return open("Briefing");
 if(op==="alerts")return save("alerts",{hours:+$("st-hours").value,quiet:$("st-quiet").value,wake:$("st-wake").value});
 if(op==="notify"){
  if(!("Notification" in window))throw Error("Notifications are unavailable here.");
  msg.textContent=await Notification.requestPermission();return;
 }
 if(op==="replay")return replay(lastReport);
 if(op==="go"){panel.close();location.hash="#/"+key;return;}
 if(op==="locate"){
  const pos=lastReport.latest.position?.value||lastReport.archive[selected]?.position;
  if(!pos)throw Error("No recorded position");
  mapMode();map.setView(pos,15);dot(pos,"#a4e5f1",selected);player.textContent="Recorded position · "+selected;closeMap();return;
 }
 if(op==="saveMap"){const p=map.getCenter();await save("map:"+$("st-map-name").value.trim(),{lat:p.lat,lng:p.lng,z:map.getZoom()});return open("Customize");}
 if(op==="map"){const v=prefs[key];panel.close();location.hash="#/map";map.setView([v.lat,v.lng],v.z);return;}
 if(op==="up"){
  const blocks=homeOrder(),i=+key;if(!i)return;
  [blocks[i],blocks[i-1]]=[blocks[i-1],blocks[i]];
  await save("layout",{order:blocks.map(b=>b.dataset.layout)});arrange();return open("Customize");
 }
 if(op==="predict")return predict();
 if(op==="startGPS")return startGPS();
 if(op==="stopGPS")return stopGPS();
 if(op==="clearGPS"){stopGPS();survey=null;return open("Survey");}
 if(op==="bindGPS"){
  const node=$("st-mobile").value.toLowerCase();if(!/^![0-9a-f]{8}$/.test(node))throw Error("Use a complete node ID");
  survey=survey||{started:Date.now(),points:[]};survey.node=node;msg.textContent="Mobile node selected";return;
 }
 if(op==="probeGPS"){if(!survey?.node)throw Error("Choose a mobile node first.");panel.close();return window.stationControl(survey.node,"traceroute");}
 if(op==="saveGPS"){stopGPS();if(!survey?.points.length)throw Error("Record a track first");return save("survey:"+survey.started,survey);}
 if(op==="survey"||op==="plotGPS")return plotSurvey(op==="survey"?prefs[action]:survey);
 if(op==="rectangle")return rectangle();
 if(op==="bounds"){requestArea=map.getBounds().toBBoxString().split(",").map(Number);$("st-estimate").textContent=requestArea.join(", ");return;}
 if(op==="estimate"){
  const job=area(),x=await owner({action:"estimate",...job});estimateKey=JSON.stringify(job);
  $("st-estimate").textContent=x.area+" km² · about "+x.mb+" MB final · allow "+x.work_mb+" MB temporary. "+(x.area>400?"Select a smaller area.":"");
  body.querySelector('[data-do="download"]').disabled=x.area>400;return;
 }
 if(op==="download"){
  if(estimateKey!==JSON.stringify(area()))throw Error("Estimate these settings first");
  await owner({action:"imagery",...area(),confirm:true});msg.textContent="Queued for imagery worker";return;
 }
}
function click(e){const item=e.target.closest("[data-do]");if(item)act(item.dataset.do).catch(showError);}
tabs.onclick=body.onclick=$("station-summary").onclick=click;
$("st-close").onclick=()=>panel.close();
panel.onclose=()=>{rev++;clearInterval(polling);polling=null;};
window.openStation=id=>open("Profile",id);
$("desk-open").onclick=()=>open();
$("st-replay").onclick=()=>open("Receivers");
$("st-opacity").oninput=e=>{if(map.getPane("basemapPane"))map.getPane("basemapPane").style.opacity=e.target.value/100;};
window.addEventListener("keydown",e=>{if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==="k"&&!$("owner").open){e.preventDefault();open();}});
let previousAlerts=null;
async function home(){
 const d=await report({hours:24});
 const alerts=prefs.alerts||{},now=new Date(),clock=now.toTimeString().slice(0,5);
 const quiet=alerts.quiet>alerts.wake?clock>=alerts.quiet||clock<alerts.wake:clock>=alerts.quiet&&clock<alerts.wake;
 const silent=Object.keys(prefs).filter(k=>k.startsWith("profile:")&&prefs[k].watch).map(k=>k.slice(8)).filter(id=>!d.records.some(r=>r.node===id&&now/1000-r.last<(alerts.hours||12)*3600));
 const warnings=[...silent,...d.heartbeat.filter(r=>!r.connected||now/1000-r.last>300).map(r=>r.receiver)];
 $("station-summary").innerHTML=row('<strong>Receiver comparison · 24 hours</strong>'+button("Field coverage","tab:Field")+button("Planning","go:planning")+button("Resilience","tab:Resilience")+button("Antenna Lab","tab:Antenna Lab")+button("Time machine","tab:Time machine")+button("Compare","tab:Receivers")+button("All nodes","tab:Search")+button("Packet waterfall","tab:Packets")+button("Briefing","brief"))+summary(d)+(warnings.length?'<p>'+warnings.length+' watchlist or receiver checks need attention.</p>':"");
 const id=warnings.sort().join(",");
 if(previousAlerts!==null&&id!==previousAlerts&&!quiet&&window.Notification?.permission==="granted")new Notification("MeshDeck",{body:warnings.length?warnings.length+" station checks need attention":"Station checks recovered"});
 previousAlerts=id;
}
async function init(){
 operator=(await fetch("/api/radio/access")).status===204;
 if(operator)try{prefs=await owner({action:"settings"});arrange();}catch(e){showError(e);}
 await home();
 setInterval(()=>{if(!document.hidden)home().catch(showError);},60000);
}
init().catch(e=>{$("station-summary").textContent="Station overview unavailable. "+e.message;});
})();
