'use strict';
(() => {
 function tooltipText(value) {
  const label = document.createElement('span');
  label.textContent = value;
  return label;
 }
 const map=L.map('map',{zoomControl:false,attributionControl:true,worldCopyJump:true,maxZoom:22}).setView([38.05,-84.55],9);
 map.attributionControl.setPrefix('<a href="/assets/vendor/leaflet/LICENSE">Leaflet 1.9.4</a> · private coordinate grid');
 const Grid=L.GridLayer.extend({createTile(coords){const tile=document.createElement('canvas');tile.width=tile.height=256;const c=tile.getContext('2d');c.fillStyle='#0e1924';c.fillRect(0,0,256,256);c.strokeStyle='#243344';c.strokeRect(0,0,256,256);const p=map.unproject(L.point(coords.x*256,coords.y*256),coords.z);c.fillStyle='#70879b';c.font='11px system-ui';c.fillText(`${p.lat.toFixed(3)}°, ${p.lng.toFixed(3)}°`,10,20);return tile;}});
 new Grid().addTo(map);
 window.stationMap=map;
 const hullLayer=L.layerGroup().addTo(map),surveyLayer=L.layerGroup().addTo(map),testersLayer=L.layerGroup().addTo(map),siteSearchLayer=L.layerGroup().addTo(map),siteLayer=L.layerGroup().addTo(map),links=L.layerGroup().addTo(map),fields=L.layerGroup().addTo(map),nodes=L.layerGroup().addTo(map);
 let fitted=false,bounds=[],reachData=null,surveyData=null,testersData=null,siteMode=false;
 const point=p=>[$('map-precise').checked?p.latitude:Math.round(p.latitude*100)/100,$('map-precise').checked?p.longitude:Math.round(p.longitude*100)/100];
 const known=n=>finite(n.position?.latitude)&&finite(n.position?.longitude);
 function passes(item){const f=$('map-evidence').value;if(f==='rf')return item.rf_verified;if(f==='mqtt')return item.transport==='MQTT-assisted';if(f==='unknown')return !item.rf_verified&&item.transport!=='MQTT-assisted';return f!=='field';}
 function snrColor(snr){
  if(!finite(snr))return '#8292a2';
  if(snr>=5)return '#4ade80';
  if(snr>=0)return '#55ded1';
  if(snr>=-10)return '#ffcf69';
  return '#f87171';
 }
 function hopColor(hops,mqtt){
  if(mqtt)return '#c29df2';
  if(hops===0)return '#ffcf69';
  if(hops===1)return '#55ded1';
  if(typeof hops==='number'&&hops<=3)return '#4ade80';
  return '#f43f5e';
 }
 function ageOpacity(ageSec){
  if(!finite(ageSec)||ageSec<=0)return 0.9;
  return Math.max(0.25,0.92-Math.min(0.67,(ageSec/(7*86400))*0.67));
 }
 const loaded=new Map(), pending=new Map();
 async function report(key,url,hostId,draw,visible) {
  if (pending.get(key)===url || (loaded.get(key)?.url===url && Date.now()-loaded.get(key).at<30000)) return;
  pending.set(key,url);
  try {
   const data=await MeshReports.get(url);
   if(pending.get(key)!==url) return;
   draw(data); loaded.set(key,{url,at:Date.now()});
  } catch(e) {
   if(pending.get(key)===url && visible()) MeshReports.failure($(hostId),e,()=>report(key,url,hostId,draw,visible));
  } finally {if(pending.get(key)===url) pending.delete(key);}
 }
 function loadActions() {
  report('actions','/api/next','do-next-list',data=>{
   const host=$('do-next-list');
     const acts=data.actions||[];
     host.innerHTML=acts.length?acts.slice(0,5).map((a,idx)=>`<article class="needs-you-card"><div class="needs-you-main"><span class="needs-you-sym ${esc(a.tone||'warn')}">${esc(a.symbol||'▲')}</span><div class="needs-you-text"><strong>${esc(a.title||a.summary)}</strong><span>${esc(a.reason||'')}</span></div></div><div class="needs-you-actions">${a.target_view?`<a class="report-action" href="${esc(a.target_view)}">${esc(a.action_label||'Open')}</a>`:''}${a.command?`<button type="button" data-copy-cmd="${esc(a.command)}" id="copy-next-${idx}">Copy</button>`:''}</div></article>`).join(''):'<div class="card"><p class="caption">Nothing needs you right now.</p></div>';
     host.querySelectorAll('[data-copy-cmd]').forEach(btn=>{btn.onclick=async()=>{try{await navigator.clipboard.writeText(btn.dataset.copyCmd);btn.textContent='Copied';setTimeout(()=>{btn.textContent='Copy';},2000);}catch{btn.textContent="Copy unavailable";}};});
  },()=>currentView==='overview');
 }
 function loadReach(sub) {
  report('reach','/api/reach',sub==='hours'?'hours-strip':'reach-section',data=>{
   reachData=data;renderReachSection();
  },()=>currentView==='network');
 }
 function loadTesters(view) {
  const precise=$('map-precise').checked;
  report('testers','/api/testers?days=7&precise='+precise,view==='map'?'map-report-status':'testers-section',data=>{
   testersData=data; renderTesters();
  },()=>currentView===view||(view==='map'&&mapVisible()));
 }
 function renderTesters(){
  testersLayer.clearLayers();
  const host=$('testers-section');
  const rows=testersData?.testers||[];
  if(host){
   host.innerHTML=rows.length?`<div class="table-scroll"><table><thead><tr><th>Sender</th><th>Tests</th><th>Last seen</th><th>Best arrival class</th><th>Best SNR</th><th>Distance</th><th>Follow-up trace</th></tr></thead><tbody>${rows.map(r=>`<tr><td><strong>${esc(r.name)}</strong> <small>${esc(r.sender)}</small></td><td>${r.test_count}</td><td>${esc(r.last_seen_display||stamp(r.last_seen))}</td><td>${esc(r.arrival_display||r.best_arrival_class)}</td><td>${esc(r.best_snr_display||num(r.best_snr_db,' dB'))}</td><td>${esc(r.distance_display||(finite(r.distance_km)?r.distance_km+' km':'—'))}</td><td>${r.followup_responded?'answered':'no answer'}</td></tr>`).join('')}</tbody></table></div>`:'<p class="caption">No responder tests recorded in this window.</p>';
  }
  if(!$('map-testers-layer')?.checked)return;
  for(const r of rows){
   if(!r.position||!finite(r.position.latitude)||!finite(r.position.longitude))continue;
   const col=r.best_arrival_class==='RF direct'?'#ffcf69':r.best_arrival_class==='RF relayed'?'#4ade80':r.best_arrival_class==='MQTT only'?'#c29df2':'#55ded1';
   const m=L.circleMarker([r.position.latitude,r.position.longitude],{radius:7,color:'#ffffff',fillColor:col,fillOpacity:0.9,weight:2}).addTo(testersLayer);
   m.bindTooltip(tooltipText(`Tester ${r.name} (${r.sender}) · ${r.test_count} test(s) · ${r.best_arrival_class} · best SNR ${num(r.best_snr_db,' dB')} · follow-up: ${r.followup_responded?'responded':'unconfirmed'}`));
  }
 }
 function loadSurvey(){
  const p=$('map-precise').checked;
  report('survey','/api/survey?precise='+p,'map-report-status',data=>{
   surveyData=data;drawSurvey();
  },()=>mapVisible());
 }
 function drawSurvey(){
  surveyLayer.clearLayers();
  if(!$('map-survey-layer')?.checked||!surveyData)return;
  for(const s of surveyData.surveys||[]){
   for(const gap of s.silent_stretches||[]){
    if(gap.start&&gap.end){
     const line=L.polyline([[gap.start.latitude,gap.start.longitude],[gap.end.latitude,gap.end.longitude]],{color:'#8292a2',weight:2,dashArray:'5 7',opacity:0.75}).addTo(surveyLayer);
     line.bindTooltip(tooltipText(`no_reception stretch · ${Math.round(gap.gap_seconds)}s gap (> ${Math.round(gap.threshold_seconds)}s threshold) · does not prove unreachability`));
    }
   }
   for(const pt of s.points||[]){
    if(!pt.position)continue;
    const col=hopColor(pt.hops,pt.mqtt_delivered);
    const rad=finite(pt.snr)?Math.max(4,Math.min(9,Math.round(6+pt.snr/4))):5;
    const m=L.circleMarker([pt.position.latitude,pt.position.longitude],{radius:rad,color:'#142330',fillColor:col,fillOpacity:0.88,weight:1.5}).addTo(surveyLayer);
    m.bindTooltip(tooltipText(`Survey ${pt.node} · ${stamp(pt.observed_time)} · ${pt.mqtt_delivered?'MQTT backhaul (not radio reach)':`LoRa hops: ${pt.hops??'unknown'}`} · SNR ${num(pt.snr,' dB')}`));
   }
  }
 }
 function renderReachSection(){
  const host=$('reach-section');
  if(!host||!reachData)return;
  const hHost=$('hours-strip');
  if(hHost){
   const hrs=(reachData.hours&&reachData.hours.hours)||[];
   const q=reachData.outbound_queue||{};
   const wr=q.waiting_reasons||{};const wrStr=Object.entries(wr).filter(([,v])=>v>0).map(([k,v])=>`${k}: ${v}`).join(" · ");const qLine=`<p class="caption"><strong>Send-when-heard queue:</strong> ${q.queued||0} queued${wrStr?` (${esc(wrStr)})`:""} · ${q.delivered||0} delivered · ${q.expired||0} expired · ${q.cancelled||0} cancelled</p>`;
   const cols=hrs.map(h=>{
    const rate=h.status==='insufficient'?'insufficient':Math.round((h.delivered_fraction||0)*100)+'%';
    const cu=h.channel_utilization&&finite(h.channel_utilization.median)?h.channel_utilization.median+'%':'—';
    return `<div class="hour-bin hour-cell ${h.status==='insufficient'?'insufficient':''}"><strong>${esc(h.label)}</strong><br>Ch: ${esc(cu)}${finite(h.channel_utilization?.median)?`<meter aria-label="Median channel utilization" max="100" value="${esc(h.channel_utilization.median)}"></meter>`:'<br>'}Probe: ${esc(rate)}</div>`;
   }).join('');
   hHost.innerHTML=qLine+(cols?`<div><p class="caption">24-hour local-time utilization & probe delivery strip (&lt;5 settled tests = insufficient):</p>${cols}</div>`:'');
  }
  const cr=reachData.confirmed_reach||{},secs=cr.sectors||[],front=reachData.frontier||[],lop=reachData.lopsided_paths||[],adv=reachData.hop_advisor||{};
  const far=cr.overall_farthest;
  let html=`<p><strong>Overall farthest confirmed round trip:</strong> ${far?`${esc(far.name)} (${esc(far.node)}) · ${far.distance_km} km ${far.sector} · ${far.forward_hops??'?'}→/${far.return_hops??'?'}← hops · ${esc(far.repeatability)} (${far.responses_in_window} in 7d)`:'None recorded'}</p>`;
  if(adv.recommended_hop_limit){
   html+=`<p><strong>Hop-limit advisor (30d, display only):</strong> Smallest hop limit reaching ≥95% of responded destinations is <strong>${adv.recommended_hop_limit} hops</strong> (${adv.total_responded_destinations} responded destinations). Destinations lost one hop lower: ${(adv.destinations_lost_one_below||[]).map(esc).join(', ')||'none'}.</p>`;
  }
  const secMap=new Map(secs.map(s=>[s.sector,s.farthest]));const order=['NW','N','NE','W','CENTER','E','SW','S','SE'];html+=`<div class="compass-grid">${order.map(sec=>{if(sec==='CENTER')return `<div class="compass-cell center-cell"><span class="compass-sector">BASE STATION</span><strong>${far?esc(far.distance_display||(far.distance_km+' km')) :'—'}</strong><span class="caption">farthest confirmed</span></div>`;const f=secMap.get(sec);return `<div class="compass-cell"><div class="compass-sector">${sec}</div>${f?`<strong>${esc(f.name)}</strong><div>${esc(f.distance_display||(f.distance_km+' km'))} · ${f.forward_hops??'?'}→/${f.return_hops??'?'}← hops</div><span class="caption">${esc(f.repeatability||'')} · ${esc(f.last_response_display||stamp(f.last_response))}</span>`:'<span class="caption">No confirmed round trip</span>'}</div>`;}).join('')}</div>`;
  html+=`<h4>Frontier nodes (heard over LoRa in 30d, position known, 0 responded tests): ${front.length}</h4>`;
  if(front.length){
   html+=`<p class="caption">${Math.min(front.length,20)} of ${front.length} shown. Open a radio in the planner to check a proposed link.</p><div class="table-scroll"><table><thead><tr><th>Node</th><th>Distance / bearing</th><th>Last heard</th><th>Hops when heard</th><th>Inbound relay</th><th>Tests attempted</th></tr></thead><tbody>${front.slice(0,20).map(f=>`<tr><td><strong>${esc(f.name)}</strong> <small>${esc(f.node)}${f.worth_testing?' · worth testing':''}</small></td><td>${esc(f.distance_display||(f.distance_km+' km'))} · ${esc(f.sector)}</td><td>${esc(f.last_heard_display||stamp(f.last_heard))}</td><td>${f.hops_when_heard??'unknown'}</td><td>${esc(f.resolved_inbound_relay||'unknown')}</td><td>${esc(f.tests_attempted)}<small><a class="archive-link" href="#/planning/sites?target=${encodeURIComponent(f.node)}">Plan a link out</a></small></td></tr>`).join('')}</tbody></table></div>`;
  }
  if(lop.length){
   html+=`<h4>Lopsided paths (≥${reachData.policy_lopsided_threshold_db} dB policy threshold across ≥3 tests): ${lop.length}</h4><ul>${lop.map(l=>`<li><strong>${esc(nodeName(l.destination))}</strong>: fwd ${l.median_weakest_forward_snr_db} dB vs return ${l.median_weakest_return_snr_db} dB (Δ ${l.difference_db} dB, weak ${esc(l.weak_direction)} hop ${esc(l.weak_hop||'unknown')})</li>`).join('')}</ul>`;
  }
  host.innerHTML=html;
 }
 if($('map-site-mode')){
  $('map-site-mode').onclick=()=>{
   siteMode=!siteMode;
   $('map-site-mode').setAttribute('aria-pressed',String(siteMode));
   $('map-site-mode').textContent=siteMode?'Stop site check':'Site check (terrain)';
   if(!siteMode){siteLayer.clearLayers(); $('site-evaluation').dataset.request=String(++siteRequest);}
  };
 }
 map.on('click',async e=>{
  if (window.MeshPlanner?.takePoint(e.latlng) || !siteMode) return;
  siteLayer.clearLayers();
  const {lat,lng}=e.latlng;
  L.circleMarker([lat,lng],{radius:8,color:'#ffcf69',fillColor:'#ffcf69',fillOpacity:0.8,weight:2}).bindTooltip('Candidate site (terrain only)').addTo(siteLayer);
  const host=$('site-evaluation');
  host.classList.remove('hidden'); host.setAttribute('aria-live','polite');
  const version=String(++siteRequest); host.dataset.request=version;
  if(host)host.innerHTML='<p class="caption">Evaluating candidate site against 1-arc-second (.hgt) terrain…</p>';
  try{
   const s=await MeshReports.get(`/api/site?lat=${lat.toFixed(6)}&lon=${lng.toFixed(6)}&height_m=2.0`,{timeout:60000});
   if (host.dataset.request!==version) return;
   for(const [verdict,col] of [['clear','#4ade80'],['marginal','#ffcf69'],['obstructed','#f87171']]){
    for(const item of (s.nodes_by_verdict?.[verdict]||[])){
     const targetNode=state?.nodes?.find(n=>n.id===item.node);
     if(targetNode&&known(targetNode)){
      L.polyline([[lat,lng],point(targetNode.position)],{color:col,weight:verdict==='clear'?2.2:1.4,dashArray:verdict==='clear'?null:'4 5',opacity:0.75}).bindTooltip(tooltipText(`terrain only: ${verdict} to ${item.name} (${item.distance_km} km)`)).addTo(siteLayer);
     }
    }
   }
   if(host){
    const cal=s.calibration||{},tw=cal.two_way_links||{},ow=cal.one_way_links||{};
    host.innerHTML=`<p><strong>Candidate (${lat.toFixed(4)}, ${lng.toFixed(4)}) · ground ${s.candidate.ground_elevation_m??'unknown'} m + antenna ${s.candidate.antenna_height_m} m · ${s.freq_mhz} MHz (${esc(s.freq_source)})</strong></p><p class="caption">${esc(s.note)} · Dataset: ${esc(s.dataset?.name)} (${esc(s.dataset?.version)}, ${esc(s.dataset?.license)})</p><p>Clear nodes: <strong>${s.counts.clear}</strong> (including <strong>${s.clear_frontier_count}</strong> frontier node(s) and <strong>${s.clear_backbone_count}</strong> backbone node(s); bypasses critical node for <strong>${s.critical_bypass_count}</strong> dependent node(s)) · Marginal: <strong>${s.counts.marginal}</strong> · Obstructed: <strong>${s.counts.obstructed}</strong></p><h4>Mandatory Terrain Model Calibration Against Measured Links</h4><div class="table-scroll"><table><thead><tr><th>Measured link class</th><th>Terrain Clear</th><th>Terrain Marginal</th><th>Terrain Obstructed</th><th>Terrain Unknown</th><th>Unobserved Clear Pairs (&lt;15 km)</th></tr></thead><tbody><tr><td>Two-way observed links</td><td>${tw.clear||0}</td><td>${tw.marginal||0}</td><td>${tw.obstructed||0}</td><td>${tw.unknown||0}</td><td rowspan="2">${cal.unobserved_clear_pairs_within_15km||0}</td></tr><tr><td>One-way observed links</td><td>${ow.clear||0}</td><td>${ow.marginal||0}</td><td>${ow.obstructed||0}</td><td>${ow.unknown||0}</td></tr></tbody></table></div>`;
   }
  }catch(e){
   if(host.dataset.request===version)host.textContent='Terrain evaluation · '+e.message;
  }
 });
 let siteRequest=0, attached=false;
 function mapVisible(){
  return currentView==='map'||$('native-map-slot')?.hidden===false;
 }
 function render(){
  if(!state || !mapVisible())return;
  const report=window.meshIntelligence?.report,coverage=report?.coverage;
  hullLayer.clearLayers();nodes.clearLayers();links.clearLayers();fields.clearLayers();bounds=[];
  const filter=$('map-evidence').value,session=$('session').value;
  const linkMode=$('map-link-layer')?.value||'all';
  const showCrit=$('map-critical')?.checked??true;
  const scaleRelay=$('map-relay-size')?.checked??false;
  const linkedSet=new Set(coverage?.linked_nodes||[]);
  const critMap=new Map((coverage?.critical_nodes||[]).map(c=>[c.node,c]));
  const relayShare=new Map((coverage?.inbound_relays||[]).map(r=>[r.relay_node,r.share]));

  if($('map-outline-toggle')?.checked&&coverage?.rf_hull?.length>=3&&filter!=='mqtt'&&filter!=='field'){
   const hullPts=coverage.rf_hull.map(point);
   const poly=L.polygon(hullPts,{color:'#3b82f6',weight:1.8,dashArray:'6 4',fillColor:'#3b82f6',fillOpacity:0.06}).addTo(hullLayer);
   poly.bindTooltip(tooltipText(coverage.rf_hull_label||'outline of nodes heard over radio'));
  }

  const showLinks=linkMode!=='none'&&filter!=='mqtt'&&filter!=='field';
  if(showLinks){
   for(const edge of coverage?.link_edges||[]){
    if(linkMode==='backbone'&&!edge.is_backbone)continue;
    if(selectedNode&&edge.node_a!==selectedNode&&edge.node_b!==selectedNode)continue;
    const a=point(edge.start),b=point(edge.end);bounds.push(a,b);
    const col=snrColor(edge.median_snr_db);
    const op=ageOpacity(edge.age_seconds);
    const isTwoWay=edge.directionality==='two-way';
    const dash=isTwoWay?null:'6 5';
    const w=edge.position_not_contemporaneous?(isTwoWay?2.0:1.4):(isTwoWay?3.5:2.4);
    const line=L.polyline([a,b],{color:col,weight:w,opacity:op,dashArray:dash}).addTo(links);
    const posNote=edge.position_not_contemporaneous?' · position not contemporaneous':'';
    const detail=`${nodeName(edge.node_a)} / ${nodeName(edge.node_b)} · ${edge.directionality} · ${edge.occasion_count} ${edge.occasion_count===1?'occasion':'occasions'} · last heard ${stamp(edge.last_seen)} · median SNR ${num(edge.median_snr_db,' dB')} · sources: ${(edge.sources||[]).join(', ')}${posNote}`;
    line.bindTooltip(tooltipText(detail));
    line.on('click',e=>{
     if(siteMode||!$('map-tool-banner').classList.contains('hidden')||$('map-workspace').querySelector('.bridge-picking'))return;
     L.DomEvent.stopPropagation(e);
     line.closeTooltip();
     map.openPopup(tooltipText(detail),e.latlng,{maxWidth:240});
    });
   }
  }

  let plotted=0;
  for(const n of state.nodes.filter(known)){
   if(filter==='field')continue;
   if(filter==='rf'&&!['Direct indication','Relayed indication'].includes(n.reception)&&!n.local)continue;
   if(filter==='mqtt'&&n.reception!=='MQTT-reported')continue;
   if(filter==='unknown'&&n.reception==='MQTT-reported')continue;
   const p=point(n.position);bounds.push(p);plotted++;
   const isCrit=showCrit&&critMap.has(n.id);
   const share=relayShare.get(n.id)||0;
   const baseRadius=n.id===selectedNode?10:(n.local||n.id===state.hub_id?8:6);
   const radius=scaleRelay&&share>0?Math.round(baseRadius+share*10):baseRadius;
   const color=isCrit?'#f43f5e':n.local?'#55ded1':n.reception==='MQTT-reported'?'#c29df2':n.recent?'#a7db8a':'#8292a2';
   if(isCrit){
    L.circleMarker(p,{radius:radius+5,color:'#f43f5e',fillOpacity:0.15,weight:2,dashArray:'3 3',interactive:false}).addTo(nodes);
   }
   const marker=L.circleMarker(p,{radius,color:n.id===selectedNode?'#ffffff':'#142330',fillColor:color,fillOpacity:(n.recent||n.local)?0.88:0.45,weight:n.id===selectedNode?3:1.5}).addTo(nodes);
   const hasLink=linkedSet.has(n.id)||n.local;
   const pathStatus=hasLink?'observed link evidence':(n.reception!=='Unknown'?'heard, path not known':'path not known');
   const critNote=isCrit?` · CRITICAL bridge for ${critMap.get(n.id).dependent_count} node(s)`:'';
   marker.bindTooltip(tooltipText(`${n.name} (${n.id}) · ${n.reception} · ${pathStatus}${critNote}`));
   const box=document.createElement('div'),title=document.createElement('strong'),note=document.createElement('p'),button=document.createElement('button');
   title.textContent=`${n.name} (${n.id})`;
   note.textContent=`${n.reception} · ${pathStatus} · ${age(n.age)}${critNote}`;
   button.textContent='Inspect node and tests';
   button.onclick=()=>{location.hash='#/nodes/'+n.id;};
   const inspect=document.createElement("button");
   inspect.textContent="Full station history";
   inspect.onclick=()=>window.openStation(n.id);
   box.append(title,note,button,inspect);
   marker.bindPopup(box);

  }

  for(const field of coverage?.field_tests||[]){if(session!=='all'&&field.label!==session)continue;if(filter!=='field'&&!passes(field))continue;const p=point(field);bounds.push(p);const marker=L.circleMarker(p,{radius:9,color:field.rf_verified?'#a7db8a':'#ffb875',fillOpacity:.15,weight:2,dashArray:'3 3'}).addTo(fields);const text=document.createElement('span');text.textContent=`Field measurement · ${nodeName(field.destination)} · ${field.outcome} · ${field.transport} · ${stamp(field.tested)}. Operator location; ${field.privacy}.`;marker.bindPopup(text);}
  $('map-empty').classList.toggle('hidden',bounds.length>0);
  $('map-evidence-key').textContent='Solid lines = two-way observed link · Dashed lines = one-way observed link · Thin lines = fallback non-contemporaneous position · Blue outline = outline of nodes heard over radio.';
  $('map-caption').textContent='Nodes heard without link evidence show a marker only ("heard, path not known"). Neither a heard packet nor a terrain result is called coverage.';
  map.invalidateSize({pan:false});if(!fitted&&bounds.length){fit();fitted=true;}
  if(surveyData)drawSurvey(); if(testersData)renderTesters();
  map.fire('meshdeck:render',{radios:plotted,showLinks,
   observedLinks:Array.isArray(coverage?.link_edges)?links.getLayers().length:null});
 }
 function renderDistance(){const coverage=window.meshIntelligence?.report?.coverage;
  const rbd=coverage?.reach_by_distance;
  if($('actual-vs-predicted')&&rbd){const rings=rbd.distance_rings||[],secs=rbd.compass_sectors||[];$('actual-vs-predicted').innerHTML=`<div class="table-scroll"><table><thead><tr><th>Distance band</th><th>0-hop direct RF</th><th>1+ hop relayed RF</th><th>LoRa unknown hops</th><th>Tested unconfirmed</th><th>MQTT-only</th></tr></thead><tbody>${rings.map(r=>`<tr><td><strong>${esc(r.band)}</strong></td><td>${r.direct_rf}</td><td>${r.relayed_rf}</td><td>${r.lora_unknown_hops||0}</td><td>${r.tested_unconfirmed}</td><td>${r.mqtt_only}</td></tr>`).join('')}</tbody></table></div><p class="caption">Max observed LoRa distance by sector: ${secs.map(s=>`${s.sector}: ${s.max_rf_km} km (${s.direct_rf} direct / ${s.relayed_rf} relayed)`).join(' · ')}</p>`;}
  const gaps=(coverage?.measurement_gaps||[]).filter(g=>!selectedNode||g.destination===selectedNode);$('coverage-gaps').innerHTML=gaps.length?gaps.map(g=>`<p><strong>${esc(nodeName(g.destination))}</strong> · ${g.unconfirmed}/${g.tests} unconfirmed field tests</p><p class="caption">${esc(g.conclusion)}</p>`).join(''):'<p class="caption">Not enough repeated field measurements to identify a measurement gap.</p>';
 }
 function fit(){if(bounds.length)map.fitBounds(bounds,{padding:[36,36],maxZoom:$('map-precise').checked?17:13});}
 function includes(n){return !$('map-bound-filter').checked||known(n)&&map.getBounds().contains(point(n.position));}
 $('zoom-in').onclick=()=>map.zoomIn();$('zoom-out').onclick=()=>map.zoomOut();$('map-fit').onclick=fit;
 const places=L.layerGroup().addTo(map), gaps=L.layerGroup().addTo(map);
 function pointLayer(group,rows,position,label,color) {
  group.clearLayers(); let count=0;
  for(const row of rows) {const pos=position(row); if(!known({position:pos}))continue;
   L.circleMarker(point(pos),{radius:9,color,fillOpacity:.12,weight:2,dashArray:'3 3'}).addTo(group).bindTooltip(tooltipText(label(row))); count++;}
  return count;
 }
 function loadPlaces(announce=false) {
  if(!$('map-sites-layer').checked){places.clearLayers();return;}
  report('sites','/api/sites','map-report-status',data=>{
   if(!$('map-sites-layer').checked)return;
   const n=pointLayer(places,data.sites||[],s=>s,s=>'Saved site · '+s.name+' · '+s.status,'#8bedcf');
   if(announce)$('map-report-status').textContent=n+' saved candidate sites mapped.';
  },()=>mapVisible());
 }
 function loadGaps(announce=false) {
  if(!$('map-gaps-layer').checked){gaps.clearLayers();return;}
  report('gaps','/api/gaps?precise='+$('map-precise').checked,'map-report-status',data=>{
   if(!$('map-gaps-layer').checked)return;
   const n=pointLayer(gaps,data.gaps||[],g=>g.centroid,g=>'Survey gap · '+g.evidence_label+' · '+g.crossing_count+' crossing(s)','#ffbf70');
   if(announce)$('map-report-status').textContent=n+' survey gaps mapped.';
  },()=>mapVisible());
 }
 let searchRequest=0;
 async function loadSiteSearch() {
  const seq=++searchRequest, host=$('map-report-status');
  siteSearchLayer.clearLayers();
  if(!$('map-site-search-layer').checked){host.textContent='';return;}
  host.textContent='Searching this map extent for potential sites…';
  const b=map.getBounds(),params=new URLSearchParams({south:b.getSouth().toFixed(4),west:b.getWest().toFixed(4),north:b.getNorth().toFixed(4),east:b.getEast().toFixed(4),height:10,step:1000});
  try {
   const data=await MeshReports.get('/api/site-search?'+params,{timeout:90000});
   if(seq!==searchRequest)return;
   const rows=data.top_sites||[];
   for(const s of rows)L.circleMarker(point(s),{radius:8,color:'#ffcf69',fillColor:'#4ade80',fillOpacity:.85}).addTo(siteSearchLayer).bindTooltip(tooltipText('Terrain candidate '+s.rank+' · score '+s.score+' · '+s.clear_backbone_count+' clear backbone nodes'));
   host.textContent=rows.length+' terrain candidates mapped. '+(data.reason||data.message||data.note||'');
  } catch(e){if(seq===searchRequest)MeshReports.failure(host,e,loadSiteSearch);}
 }
 function activate(view,sub) {
  if(view==='overview')loadActions();
  if(view==='network'&&['reach','hours'].includes(sub)){loadReach(sub);if(sub==='reach')renderDistance();}
  if(view==='tests'&&sub==='testers')loadTesters(view);
  if(view!=='map')return;
  map.invalidateSize({pan:false});
  if(!attached){attached=true; window.meshBasemap?.attach(map);}
  if($('map-survey-layer').checked)loadSurvey();
  if($('map-testers-layer').checked)loadTesters('map');
  loadGaps();loadPlaces();
 }
 ['map-evidence','map-precise','map-link-layer','map-critical','map-relay-size','map-survey-layer','map-testers-layer','map-site-search-layer','map-sites-layer','map-gaps-layer','map-outline-toggle'].forEach(id=>{
  const el=$(id); if(!el)return;
  el.onchange=()=>{
   if(id==='map-precise'){
    loaded.delete('sites');places.clearLayers();gaps.clearLayers();surveyLayer.clearLayers();testersLayer.clearLayers();surveyData=null;testersData=null;
    if($('map-site-search-layer').checked)loadSiteSearch();
   }
   if(id==='map-site-search-layer')loadSiteSearch();
   if(id==='map-sites-layer'){loaded.delete('sites');loadPlaces(true);}
   if(id==='map-gaps-layer'){loaded.delete('gaps');loadGaps(true);}
   activate('map','');render();
  };
 });
 $('map-bound-filter').onchange=renderNodes;
 map.on('moveend',()=>{if(state&&$('map-bound-filter').checked)renderNodes();});
 window.meshCoverage={render,renderDistance,includes,map,activate};
})();

// E1: Gateway-reported, unverified link layer label
window.MESHDECK_GATEWAY_EVIDENCE_LABEL = 'gateway-reported, unverified';

// F1, F2, F3: Sites layer, gap shading ('seen once, unconfirmed'), and Census card
window.MESHDECK_GAP_UNCONFIRMED_LABEL = 'seen once, unconfirmed';


// Release 4 & 5: Floating map popovers, in-bounds node list, and 8-sector compass grid
(() => {
  const $ = id => document.getElementById(id);
  if($('map-layers-btn')) $('map-layers-btn').onclick = () => {
    const p = $('map-layers-panel');
    const open = !p.classList.toggle('hidden');
    $('map-layers-btn').setAttribute('aria-expanded', String(open));
    $('map-tools-panel')?.classList.add('hidden');
  };
  if($('map-tools-btn')) $('map-tools-btn').onclick = () => {
    const p = $('map-tools-panel');
    const open = !p.classList.toggle('hidden');
    $('map-tools-btn').setAttribute('aria-expanded', String(open));
    $('map-layers-panel')?.classList.add('hidden');
  };
  if($('map-bounds-toggle')) $('map-bounds-toggle').onclick = () => {
    $('map-bounds-panel')?.classList.toggle('open');
  };
  if($('map-tool-done')) $('map-tool-done').onclick = () => {
    if(window.MeshPlanner?.takePoint(null))return;
    $('map-tool-banner')?.classList.add('hidden');
    if($('map-site-mode')?.getAttribute('aria-pressed') === 'true') $('map-site-mode').click();
    if($('map-measure')?.getAttribute('aria-pressed') === 'true') $('map-measure').click();
  };
  ['map-measure','map-site-mode'].forEach(id => {
    if($(id)) $(id).addEventListener('click', () => {
      setTimeout(() => {
        const active = $('map-measure')?.getAttribute('aria-pressed')==='true' || $('map-site-mode')?.getAttribute('aria-pressed')==='true';
        $('map-tool-banner')?.classList.toggle('hidden', !active);
      }, 20);
    });
  });
  function updateBoundsList(){
    const map = window.meshCoverage?.map;
    const list = $('map-bounds-list'), cnt = $('map-bounds-count');
    if(!map || !list || typeof state === 'undefined' || !state) return;
    const b = map.getBounds();
    const inView = (state.nodes || []).filter(n => n.position && finite(n.position.latitude) && finite(n.position.longitude) && b.contains([n.position.latitude, n.position.longitude]));
    if(cnt) cnt.textContent = String(inView.length);
    list.innerHTML = inView.length ? inView.map(n => `<button type="button" class="bounds-item" data-bnode="${esc(n.id)}"><span><strong>${esc(n.display_name||n.name)}</strong></span><span class="caption">${esc(n.reception_display||'')} · ${esc(n.distance_display||'')}</span></button>`).join('') : '<p class="inset-note caption">No positioned nodes in current map view.</p>';
    list.querySelectorAll('[data-bnode]').forEach(btn => {
      btn.onclick = () => { window.location.hash = `#/nodes/${btn.dataset.bnode}`; };
    });
  }
  if(window.meshCoverage?.map){
    window.meshCoverage.map.on('moveend meshdeck:render', updateBoundsList);
    setTimeout(updateBoundsList, 500);
  }
})();

// Pocket routes. All reads use the existing authenticated Pocket History APIs.
const pocketRouteEvidence = (() => {
  const zone = 'America/New_York';
  const calendar = new Intl.DateTimeFormat('sv-SE', {
    timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit'
  });
  const clock = new Intl.DateTimeFormat('en-US', {
    timeZone: zone, hour: 'numeric', minute: '2-digit', second: '2-digit', hour12: true
  });
  const day = ms => calendar.format(ms);
  const time = ms => clock.format(ms);
  const shift = (date, n) => new Date(Date.parse(date + 'T00:00:00Z') + n * 86400000).toISOString().slice(0, 10);
  const valid = (v, lo, hi) => Number.isFinite(v) && lo <= v && v <= hi;
  const coordinate = p => valid(p?.latitude, -90, 90) && valid(p.longitude, -180, 180);
  const fix = p => coordinate(p) && valid(p.accuracy, 0, 1e12) && valid(p.recorded, 1, 1e14);
  const id = v => typeof v === 'string' && /^![0-9a-f]{8}$/i.test(v) ? v.toLowerCase() : '';
  const xy = (p, precise) => [p.latitude,p.longitude].map(v => precise ? v : Math.round(v * 100) / 100);
  const key = s => JSON.stringify([s.installation, s.session]);

  function runs(surveys, date) {
    const found = new Map();
    for (const s of surveys) {
      if (s.kind !== 'receiver_run' || !s.installation || !s.session ||
          !valid(s.started, 1, 1e14) || day(s.started) > date ||
          (s.ended != null && (!valid(s.ended, s.started, 1e14) || day(s.ended) < date))) continue;
      found.set(key(s), s);
    }
    return [...found.values()].sort((a,b) => a.started-b.started);
  }

  // Break at session boundaries, missing/invalid measurements and pauses. Never
  // connect endpoints across the part of a drive that was not recorded.
  function segments(points, date) {
    const parts = [];
    let previous = null;
    for (const p of points) {
      if (!fix(p) || day(p.recorded) !== date) { previous = null; continue; }
      if (!previous || p.recorded <= previous.recorded || p.recorded - previous.recorded > 15000)
        parts.push([]);
      parts.at(-1).push(p);
      previous = p;
    }
    return parts;
  }

  function hops(p) {
    const a = p.hop_start, b = p.hop_limit;
    if (![a,b].every(Number.isInteger) || b < 0 || a <= 0 || a < b || a > 7) return 'Hop count unknown';
    if (a === b) return 'No hop decrement';
    return 'Relayed · ' + (a-b) + (a-b === 1 ? ' hop' : ' hops') + ' consumed';
  }

  // Route markers refer to the USB event, never its normalized LoRa mirror.
  // Recheck the original because older stations have less strict route queries.
  function packet(row, mark, run, date) {
    const original = row?.original, p = original?.measurement?.retained_original;
    const gps = p?.observer_gps, sender = id(p?.source), receiver = id(p?.receiver_node);
    if (!fix(mark) || mark.source !== 'USB receiving radio' || !p || !gps ||
        row.id !== mark.id || row.source !== mark.source || row.category !== 'fresh' ||
        row.installation !== run.installation || row.session !== run.session ||
        original.kind !== 'receiver_event' || original.event_type !== 'packet' ||
        original.original_session_id !== run.session || !sender || !receiver || sender === receiver ||
        receiver !== id(run.receiver) || sender !== id(row.address) ||
        p.class !== 'fresh' || p.via_mqtt !== false || !Number.isInteger(p.transport) ||
        !valid(p.transport,1,4) || !valid(p.rssi,-160,0) ||
        (p.snr != null && !valid(p.snr,-128,128)) || gps.mock ||
        (p.gps_reason != null && p.gps_reason !== 'paired') ||
        mark.latitude !== gps.lat || mark.longitude !== gps.lon || mark.accuracy !== gps.accuracy_m ||
        ![gps.time,p.time,p.rx_time].every(v => valid(v,1,1e11))) return null;
    const at = Math.trunc(p.rx_time*1000), measured = Math.trunc(gps.time*1000);
    const arrival = Math.trunc(p.time*1000);
    if (day(at) !== date || Math.abs(arrival-mark.recorded) > 1 ||
        arrival-measured < 0 || arrival-measured > 15000 || Math.abs(at-measured) > 15000 ||
        arrival-at < -2000 || arrival-at > 10000) return null;
    return {id: mark.id, sender, receiver, at, point: mark, hops: hops(p),
      rssi: p.rssi, snr: p.snr, packet: p.packet_id, fixTime: measured,
      relay: Number.isInteger(p.relay_node) && valid(p.relay_node,1,255) ? p.relay_node : null};
  }

  async function pool(items, fn, signal) {
    const results = [];
    let next = 0;
    async function worker() {
      while (!signal.aborted && next < items.length) {
        const index = next++;
        results[index] = await fn(items[index]);
      }
    }
    await Promise.all(Array.from({length: Math.min(3,items.length)}, worker));
    if (signal.aborted) throw new DOMException('Canceled', 'AbortError');
    return results;
  }

  async function load(date, request, signal, progress) {
    // A bounded receiver survey may start before midnight. Clip each measurement
    // by Eastern calendar day, including both occurrences of a fall-back hour.
    const sessions = [];
    let more, page = 0;
    do {
      const r = await request('surveys', {start:shift(date,-1),end:date,page:page++});
      sessions.push(...r.rows);
      more = r.more;
    } while (more && page < 100);
    let excluded = 0, unavailable = 0, truncated = Boolean(more);
    const tracks = await pool(runs(sessions,date), async run => {
      const result = await request('route', {installation:run.installation,session:run.session});
      if (result.survey?.kind !== 'receiver_run' || result.survey.started !== run.started ||
          (result.survey.receiver || '') !== (run.receiver || '')) throw Error('Survey changed');
      if (result.truncated) truncated = true;
      const parts = segments(result.fixes,date);
      excluded += Object.values(result.excluded || {}).reduce((n,v) => n + v, 0);
      const marks = new Map();
      for (const p of result.packets) {
        if (fix(p) && Number.isSafeInteger(p.id) && p.id > 0) marks.set(p.id,p);
        else excluded++;
      }
      return {run,parts,marks:[...marks.values()],count:parts.reduce((n,line) => n+line.length,0),packets:[]};
    },signal);
    const jobs = tracks.flatMap(track => track.marks.map(mark => ({track,mark})));
    progress(tracks, jobs.length);
    let finished = 0;
    await pool(jobs, async ({track,mark}) => {
      try {
        const row = await request('record',{id:mark.id});
        const item = packet(row,mark,track.run,date);
        if (item) track.packets.push(item);
        else if (day(mark.recorded) === date) excluded++;
      } catch (e) {
        if (signal.aborted) throw e;
        unavailable++;
      }
      if (++finished % 50 === 0) progress(tracks,jobs.length,finished);
    },signal);
    for (const track of tracks) track.packets.sort((a,b) => a.at-b.at || a.id-b.id);
    return {tracks,unavailable,excluded,truncated};
  }
  return {day,time,shift,coordinate,id,xy,segments,runs,hops,packet,load};
})();

(() => {
  const api = pocketRouteEvidence, map = window.meshCoverage?.map;
  const get = name => document.getElementById(name);
  const dock = get('map-bounds-panel'), nodesTab = get('map-bounds-toggle');
  const list = get('map-bounds-list'), precise = get('map-precise'), base = get('map-base');
  if (!map || !dock || !nodesTab || !list || !precise || !base) return;
  const node = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };
  const button = (text, label, fn) => {
    const el = node('button', text);
    el.type = 'button';
    el.title = label;
    el.setAttribute('aria-label',label);
    el.onclick = fn;
    return el;
  };
  const group = (cls,...children) => {
    const el = node('div',null,cls);
    el.append(...children);
    return el;
  };
  const mobile = () => !document.body.classList.contains('desktop');
  const online = () => base.value.startsWith('google-') || get('map').closest('.online-map');
  const projection = p => api.xy(p,precise.checked);
  const catalog = () => new Map((state?.nodes || []).map(n => [api.id(n.id),n]));
  const label = (names,id) => names.get(id)?.display_name || names.get(id)?.name || id;
  const startLabel = run => (api.day(run.started) === date.value ? '' : 'Prev day · ') + api.time(run.started);
  const palette = ['#5bdeff','#fbad65','#9ae68c','#dc9bff','#ff8292','#ffe484'];
  const fmt = n => n.toLocaleString('en-US');
  const tabs = node('div',null,'pr-tabs');
  dock.setAttribute('aria-label','Map nodes and Pocket routes');
  const tab = button('Pocket routes','Pocket routes', showPanel);
  tab.id = 'pocket-routes';
  tab.setAttribute('aria-controls','pocket-route-panel');
  tab.setAttribute('aria-expanded','false');
  const panel = node('section',null,'pr-panel');
  panel.id = 'pocket-route-panel';
  panel.setAttribute('aria-label','Pocket routes');
  panel.hidden = true;
  nodesTab.before(tabs);
  tabs.append(nodesTab,tab);
  dock.append(panel);
  const status = node('p',null,'pr-status');
  status.setAttribute('role','status');
  const date = node('input');
  date.type = 'date';
  date.value = api.day(Date.now());
  date.setAttribute('aria-label','Pocket date in Eastern time');
  const pick = node('select');
  pick.setAttribute('aria-label','Pocket run');
  pick.id = 'pocket-run';
  const actions = node('div',null,'pr-actions');
  const browse = button('Browse packets','Browse reception packets',browsePackets);
  browse.className = 'pr-browse';
  browse.hidden = true;
  const preciseCopy = node('input'), guides = node('input');
  preciseCopy.type = guides.type = 'checkbox';
  guides.checked = true;
  const check = (input,text) => {
    const l = node('label');
    l.append(input,document.createTextNode(text));
    return l;
  };
  const summary = node('div',null,'pr-summary');
  const origins = node('div',null,'pr-origins');
  const info = node('div',null,'pr-info');
  const caption = node('p',null,'pr-caption');
  const showLocal = button('Use local streets','Switch to the private street map',() => {
    base.value = 'dark';
    base.dispatchEvent(new Event('change'));
    loadDay();
  });
  const disarm = button('Hide','Remove Pocket routes',hide);
  const refresh = button('↻','Reload day',loadDay);
  const previous = button('‹','Previous day',() => moveDay(-1));
  const next = button('›','Next day',() => moveDay(1));
  const fitTrip = button('Fit route','Fit GPS tracks',() => fit(false,true));
  const fitLinks = button('Fit guides','Fit tracks and known origins',() => fit(true,true));
  const toggleGuide = check(guides,'Origin guides');
  const togglePrecise = check(preciseCopy,'Precise map');
  actions.append(fitTrip,fitLinks);
  info.append(pick,summary,actions,browse,group('pr-choices',toggleGuide,togglePrecise),caption,origins);
  panel.append(group('pr-heading',node('strong','Day · Eastern'),refresh,disarm),
    group('pr-calendar',previous,date,next),status,showLocal,info);
  for (const [name,z] of [['pocketTrack',365],['pocketGuide',375],['pocketSpot',417]]) {
    const pane = map.createPane(name);
    pane.style.zIndex = String(z);
    if (name !== 'pocketSpot') pane.style.pointerEvents = 'none';
  }
  const lines = L.layerGroup().addTo(map), spots = L.layerGroup().addTo(map);
  let request, data, active = false, origin = '', routeBounds = [], guideBounds = [];
  let initialView, signature = '', ready = false;

  function display(visible) {
    panel.hidden = !visible;
    list.classList.toggle('pr-concealed',visible);
    tab.setAttribute('aria-expanded',String(visible));
    dock.classList.toggle('pr-open',visible);
    if (visible) dock.classList.add('open');
  }
  nodesTab.addEventListener('click',() => {
    if (panel.hidden) return;
    display(false);
    dock.classList.add('open');
  });
  function showPanel() {
    if (!panel.hidden) {
      display(false);
      if (mobile()) dock.classList.remove('open');
      return;
    }
    display(true);
    if (!active) loadDay();
    else preciseCopy.checked = precise.checked;
  }
  function erase() {
    closeReception();
    lines.clearLayers();
    spots.clearLayers();
    routeBounds = [];
    guideBounds = [];
  }
  function stopLoading() {
    request?.abort();
    request = null;
    erase();
    origin = '';
    data = null;
    ready = false;
    signature = '';
    active = false;
    info.hidden = true;
    showLocal.hidden = true;
    origins.replaceChildren();
    summary.replaceChildren();
    pick.replaceChildren();
    tab.classList.remove('pr-on');
  }
  function hide() {
    stopLoading();
    display(false);
    dock.classList.remove('open');
    if (initialView && !online()) map.setView(initialView.center,initialView.zoom,{animate:false});
    initialView = null;
    if (location.hash.startsWith('#/map?pocket=')) history.replaceState(null,'','#/map');
    tab.focus({preventScroll:true});
  }
  function moveDay(n) {
    date.value = api.shift(date.value || api.day(Date.now()),n);
    loadDay();
  }
  date.onchange = loadDay;
  pick.onchange = () => { origin = ''; draw(); fit(false,false); };
  guides.onchange = () => draw();
  preciseCopy.onchange = () => {
    precise.checked = preciseCopy.checked;
    precise.dispatchEvent(new Event('change',{bubbles:true}));
  };
  precise.addEventListener('change',() => {
    preciseCopy.checked = precise.checked;
    if (active && data) { draw(); fit(false,false); }
  });
  // Never send an automatically fitted route viewport to an online tile service.
  base.addEventListener('change',event => {
    if (!active || !base.value.startsWith('google-')) return;
    event.stopImmediatePropagation();
    base.value = previousBase;
    display(true);
    status.textContent = 'Hide Pocket routes before using an online map.';
  },true);
  let previousBase = base.value;
  base.addEventListener('change',() => { if (!online()) previousBase = base.value; });
  async function loadDay() {
    stopLoading();
    if (!date.value || !date.validity.valid || date.value < '0002-01-01' || date.value > '9999-12-30') {
      status.textContent = 'Choose a valid date.';
      return;
    }
    if (online()) {
      status.textContent = 'Choose a local map to keep your route private.';
      showLocal.hidden = false;
      return;
    }
    previousBase = base.value;
    if (!initialView) initialView = {center:map.getCenter(),zoom:map.getZoom()};
    const control = new AbortController(), signal = control.signal;
    request = control;
    active = true;
    tab.classList.add('pr-on');
    preciseCopy.checked = precise.checked;
    const day = date.value;
    if (location.hash.startsWith('#/map?pocket=')) history.replaceState(null,'','#/map?pocket='+day);
    status.textContent = 'Reading saved GPS runs…';
    async function read(kind,fields) {
      const response = await fetch('/api/pocket/'+kind+'?'+new URLSearchParams(fields),
        {cache:'no-store',signal,mode:'same-origin'});
      if (!response.ok) throw Error('Pocket history unavailable');
      return response.json();
    }
    try {
      const result = await api.load(day,read,signal,(tracks,total,done=0) => {
        if (signal.aborted) return;
        if (!data) {
          data = {tracks};
          setup();
          draw();
          fit(false,false);
        }
        status.textContent = 'Checking packets · '+fmt(done)+' / '+fmt(total);
      });
      if (signal.aborted) return;
      data = result;
      ready = true;
      const warnings = [];
      if (!result.tracks.length) warnings.push('No saved Pocket receiver runs on this day.');
      if (result.truncated) warnings.push('Partial day · history display limit reached.');
      if (result.excluded) warnings.push(fmt(result.excluded)+' ineligible markers omitted.');
      if (result.unavailable) warnings.push(fmt(result.unavailable)+' packet details unavailable. Reload to retry.');
      status.textContent = warnings.join(' ');
      draw();
    } catch (error) {
      if (signal.aborted) return;
      hide();
      display(true);
      status.textContent = 'Could not load this day from Pocket History. Tap reload to retry.';
    }
  }

  function setup() {
    const tracks = data.tracks;
    info.hidden = !tracks.length;
    if (!tracks.length) return;
    pick.add(new Option('All runs · '+tracks.length,'all'));
    const withRadio = tracks.filter(t => api.id(t.run.receiver) && t.count);
    if (withRadio.length) pick.add(new Option('LoRa + GPS · '+withRadio.length,'radio'));
    let color = 0;
    tracks.forEach((t,i) => {
      t.color = t.count && api.id(t.run.receiver) ? palette[color++ % palette.length] : '#b7c9e5';
      const gps = t.count ? fmt(t.count)+' fixes' : 'no fixes';
      const part = startLabel(t.run)+' · '+gps;
      pick.add(new Option(part,String(i)));
    });
  }
  function selected() {
    if (!data) return [];
    if (pick.value === 'radio') return data.tracks.filter(t => api.id(t.run.receiver) && t.count);
    if (pick.value === 'all') return data.tracks;
    return data.tracks.filter((t,i) => String(i) === pick.value);
  }
  function fit(includeGuides, collapse) {
    const points = includeGuides ? routeBounds.concat(guideBounds) : routeBounds;
    if (!points.length || online()) return;
    if (mobile() && collapse) { display(false); dock.classList.remove('open'); }
    const inset = mobile() && !panel.hidden ? Math.min(dock.offsetHeight, map.getSize().y * .52) : 0;
    map.fitBounds(points,{paddingTopLeft:[35,65],paddingBottomRight:[35,55+inset],
      maxZoom:precise.checked ? 17 : 13,animate:false});
  }
  function cluster(packets) {
    // Keep the marker on a real receiving fix. Never use a computed radio position.
    const cells = new Map();
    for (const item of packets) {
      const p = projection(item.point), pixel = map.project(p,map.getZoom());
      const name = Math.round(pixel.x/16)+','+Math.round(pixel.y/16);
      if (!cells.has(name)) cells.set(name,{p,packets:[]});
      cells.get(name).packets.push(item);
    }
    return [...cells.values()];
  }
  let reception = null;
  function closeReception() {
    if (reception) map.closePopup(reception);
    reception = null;
  }
  function collapseOnPhone() {
    if (!mobile()) return;
    display(false);
    dock.classList.remove('open');
  }
  function browsePackets() {
    const items = selected().flatMap(t=>t.packets).filter(p=>!origin || p.sender === origin)
      .sort((a,b)=>a.at-b.at || a.id-b.id);
    if (!items.length) return;
    openReception(items,catalog());
  }
  function openReception(items, names) {
    collapseOnPhone();
    closeReception();
    reception = L.popup({className:'pr-reception', maxWidth:254,
      autoPanPaddingTopLeft:[16,60],autoPanPaddingBottomRight:[16,76]});
    const instance = reception;

    const root = node('div',null,'pr-popup');
    let index = 0;
    const show = () => {
      const p = items[index];
      const relay = p.relay != null
        ? '0x'+p.relay.toString(16).toUpperCase().padStart(2,'0') : 'unknown';
      const snr = p.snr == null ? 'SNR unknown' : p.snr+' dB SNR';
      const position = names.get(p.sender)?.position;
      const recorded = position?.time;
      const when = Number.isFinite(recorded) && recorded > 0 && recorded < 1e11
        ? api.day(recorded*1000)+' '+api.time(recorded*1000)+' ET' : 'time unknown';
      root.replaceChildren(node('small',api.time(p.at)+' ET · fresh RF'),
        node('strong',label(names,p.sender)),
        node('div','Origin '+p.sender),
        node('div','Received by '+label(names,p.receiver)),
        node('b',p.rssi+' dBm · '+snr),
        node('div',p.hops),
        node('div','Relay byte '+relay+' · not unique'),
        node('div','Packet '+(p.packet ?? 'unknown')+' · MQTT off'),
        node('small','Receiver fix '+api.time(p.fixTime)+' · ±'+Math.round(p.point.accuracy)+' m'),
        node('small',api.coordinate(position) ? 'Latest known origin position · '+when :
          'Origin position unavailable.'));
      if (items.length > 1) {
        const step = delta => {
          index=(index+items.length+delta)%items.length;
          show();
          root.querySelector(delta > 0 ? 'button:last-child' : 'button:first-child').focus({preventScroll:true});
        };
        root.append(group('pr-pager',button('‹','Previous packet',()=>step(-1)),
          node('span',(index+1)+' of '+items.length),button('›','Next packet',()=>step(1))));
      }
      instance.setLatLng(projection(p.point)).setContent(root);
    };
    show();
    instance.openOn(map);
  }
  function drawSpots(packets,names) {
    spots.clearLayers();
    guideBounds = [];
    const destinations = new Set();
    if (guides.checked) for (const p of packets) {
      const originPos = names.get(p.sender)?.position;
      if (!api.coordinate(originPos)) continue;
      const end = projection(originPos), start = projection(p.point);
      guideBounds.push(end);
      L.polyline([start,end],{pane:'pocketGuide',color:'#ffd487',weight:origin ? 2.5 : 1.6,
        opacity:origin ? .95 : .67,dashArray:'2 7',lineCap:'round',interactive:false}).addTo(spots);
      if (destinations.has(p.sender)) continue;
      destinations.add(p.sender);
      const ring = L.circleMarker(end,{pane:'pocketSpot',color:'#ffcf69',weight:2,fillOpacity:0,
        radius:11,interactive:false}).addTo(spots);
      ring.bindTooltip(node('span',label(names,p.sender)),{
        permanent:true,className:'pr-map-label',direction:'top',offset:[0,-10]});
    }
    fitLinks.disabled = !guideBounds.length;
    for (const c of cluster(packets)) {
      const many = c.packets.length > 1;
      const tip = many ? c.packets.length+' receptions · tap to browse' :
        label(names,c.packets[0].sender)+' · '+c.packets[0].rssi+' dBm';
      const marker = L.circleMarker(c.p,{pane:'pocketSpot',radius:many ? 10 : 6.5,color:'#261a0d',
        weight:2,fillColor:'#ffcf69',fillOpacity:1}).addTo(spots);
      marker.bindTooltip(node('span',many ? String(c.packets.length) : tip),many ?
        {permanent:true,direction:'center',className:'pr-marker-count'} : {});
      marker.on('click',() => openReception(c.packets,names));
    }
  }
  function locationSignature(names) {
    return JSON.stringify(data.tracks.flatMap(t => t.packets.map(p => {
      const n = names.get(p.sender);
      return [p.sender,n?.name,n?.display_name,n?.position?.latitude,n?.position?.longitude,n?.position?.time];
    })));
  }
  function draw() {
    if (!active || !data || online()) return;
    erase();
    const tracks = selected(), names = catalog();
    signature = locationSignature(names);
    const packets = ready ? tracks.flatMap(t => t.packets) : [];
    const counts = new Map();
    for (const p of packets) counts.set(p.sender,(counts.get(p.sender)||0)+1);
    if (!counts.has(origin)) origin = '';
    const filtered = packets.filter(p => !origin || p.sender === origin);
    const pathCount = tracks.reduce((n,t) => n + t.count,0);
    for (const t of tracks) {
      const coords = [];
      for (const segment of t.parts) {
        const points = segment.map(projection);
        for (const pt of points) { coords.push(pt); routeBounds.push(pt); }
        if (points.length===1 && segment!==t.parts[0] && segment!==t.parts.at(-1)) {
          L.circleMarker(points[0],{pane:'pocketTrack',radius:3,weight:2,color:t.color,interactive:false}).addTo(lines);
        }
        if (points.length>1) {
          L.polyline(points,{pane:'pocketTrack',color:'#091519',weight:6.5,opacity:.8,interactive:false}).addTo(lines);
          L.polyline(points,{pane:'pocketTrack',color:t.color,weight:3.4,opacity:.98,interactive:false,
            dashArray:api.id(t.run.receiver) ? null : '6 5'}).addTo(lines);
        }
      }
      if (coords.length) {
        for (const [pt,tag] of [[coords[0],'Start'],[coords.at(-1),'Last GPS']]) {
          const ms = tag === 'Start' ? t.parts[0][0].recorded : t.parts.at(-1).at(-1).recorded;
          L.circleMarker(pt,{pane:'pocketSpot',radius:5,weight:2,color:'#0b1822',fillColor:t.color,fillOpacity:1})
            .bindTooltip(node('span',tag+' · '+api.time(ms)+' ET')).addTo(lines);
        }
      }
    }
    drawSpots(filtered,names);
    browse.hidden = !filtered.length;
    browse.textContent = 'Browse '+fmt(filtered.length)+(filtered.length===1 ? ' packet' : ' packets');
    fitTrip.disabled = !routeBounds.length;
    const chips = group('pr-stats');
    for (const [value,title] of [[fmt(pathCount),'GPS fixes'],[ready?fmt(packets.length):'…','Fresh RF'],
      [ready?fmt(counts.size):'…','Origins']])
      chips.append(group('',node('b',value),node('span',title)));
    summary.replaceChildren(chips);
    const seen = tracks.filter(t => t.count);
    const key = node('div',null,'pr-key');
    for (const t of seen) {
      if (tracks.length > 1 && !api.id(t.run.receiver)) continue;
      const pickRun = button(startLabel(t.run),'Choose run at '+startLabel(t.run),() => {
        pick.value = String(data.tracks.indexOf(t)); pick.onchange();
      });
      pickRun.style.setProperty('--run',t.color);
      key.append(pickRun);
    }
    summary.append(key);
    if (!seen.length) summary.append(node('p','No saved GPS fixes for this selection.'));
    else if (tracks.length === 1) {
      const t = tracks[0], last = t.parts.at(-1).at(-1);
      summary.append(node('p','Last GPS '+api.time(last.recorded)+' · '+
        (api.id(t.run.receiver) ? label(names,api.id(t.run.receiver)) : 'GPS only')));
    }
    caption.textContent = (precise.checked ? 'Precise receiver fixes.' : 'Rounded to 0.01°. Turn on Precise map for streets.')+
      ' Lines stop at gaps over 15 s. Gold dots are receptions.'+
      (guides.checked ? ' Dotted guides use latest known origin positions. Relay paths are unknown.' : '');
    origins.replaceChildren();
    if (!ready || !packets.length) {
      if (ready && seen.length) origins.append(node('p','No fresh GPS-paired packets in this selection.'));
      return;
    }
    const known = [...counts.keys()].filter(k=>api.coordinate(names.get(k)?.position)).length;
    const heading = group('pr-heading',node('strong','Origins · '+known+' located'));
    if (origin) heading.append(button('All','Show all packet origins',()=>{origin='';draw();fit(false,true);}));
    origins.append(heading);
    const rows = [...counts].sort(([a,x],[b,y]) => y-x || label(names,a).localeCompare(label(names,b)));
    for (const [id,n] of rows) {
      const name = label(names,id), position = names.get(id)?.position;
      const entry = button('',name+' · '+n+' packets',() => {
        origin = origin === id ? '' : id;
        draw();
        if (!origin) { fit(false,true); return; }
        const bounds = packets.filter(p => p.sender===id).map(p=>projection(p.point));
        if (guides.checked && api.coordinate(position)) bounds.push(projection(position));
        if (mobile()) { display(false); dock.classList.remove('open'); }
        map.fitBounds(bounds,{padding:[50,65],maxZoom:precise.checked ? 16 : 13,animate:false});
      });
      const sub = (name === id ? '' : id + ' · ')+(api.coordinate(position) ? 'last position' : 'no position');
      entry.append(group('',node('strong',name),node('small',sub)),node('b',String(n)));
      entry.className = 'pr-origin';
      entry.setAttribute('aria-pressed',String(origin===id));
      origins.append(entry);
    }
  }

  // The station periodically rebuilds its own overlays. Keep our layers separate.
  map.on('meshdeck:render',() => {
    if (ready && data && signature !== locationSignature(catalog())) draw();
  });
  map.on('zoomend',() => {
    if (!ready || !data || !active) return;
    const items = selected().flatMap(t => t.packets).filter(p => !origin || p.sender === origin);
    drawSpots(items,catalog());
  });
  function fromFragment() {
    if (location.hash.split('?')[0] !== '#/map') return;
    const value = new URLSearchParams(location.hash.split('?')[1]).get('pocket');
    if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return;
    if (date.value===value && active) { display(true); return; }
    date.value = value;
    if (date.value) { display(true); loadDay(); }
  }
  window.addEventListener('hashchange',fromFragment);
  if (state) fromFragment();
  else map.once('meshdeck:render',fromFragment);
})();
