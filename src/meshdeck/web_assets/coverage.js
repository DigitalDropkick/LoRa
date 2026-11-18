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
 const hullLayer=L.layerGroup().addTo(map),surveyLayer=L.layerGroup().addTo(map),testersLayer=L.layerGroup().addTo(map),siteSearchLayer=L.layerGroup().addTo(map),siteLayer=L.layerGroup().addTo(map),links=L.layerGroup().addTo(map),fields=L.layerGroup().addTo(map),nodes=L.layerGroup().addTo(map);
 let fitted=false,bounds=[],reachData=null,surveyData=null,testersData=null,nextData=null,siteMode=false;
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
 async function loadReach(){
  try{
   const res=await fetch('/api/reach',{cache:'no-store'});
   if(res.ok){reachData=await res.json();renderReachSection();}
  }catch{}
 }
 async function loadNextAndTesters(){
  try{
   const p=$('map-precise')?.checked?'true':'false';
   const [nRes,tRes]=await Promise.all([
    fetch('/api/next',{cache:'no-store'}),
    fetch(`/api/testers?days=7&precise=${p}`,{cache:'no-store'})
   ]);
   if(nRes.ok){
    nextData=await nRes.json();
    const host=$('do-next-list');
    if(host){
     const acts=nextData.actions||[];
     host.innerHTML=acts.length?acts.slice(0,5).map((a,idx)=>`<article class="needs-you-card"><div class="needs-you-main"><span class="needs-you-sym ${esc(a.tone||'warn')}">${esc(a.symbol||'▲')}</span><div class="needs-you-text"><strong>${esc(a.title||a.summary)}</strong><span>${esc(a.reason||'')}</span></div></div><div class="needs-you-actions">${a.target_view?`<a class="button" href="${esc(a.target_view)}"><button type="button">${esc(a.action_label||'Open')}</button></a>`:''}${a.command?`<button type="button" data-copy-cmd="${esc(a.command)}" id="copy-next-${idx}">Copy</button>`:''}</div></article>`).join(''):'<div class="card"><p class="caption">Nothing needs you right now.</p></div>';
     host.querySelectorAll('[data-copy-cmd]').forEach(btn=>{btn.onclick=async()=>{try{await navigator.clipboard.writeText(btn.dataset.copyCmd);btn.textContent='Copied';setTimeout(()=>{btn.textContent='Copy';},2000);}catch{}};});
    }
   }
   if(tRes.ok){
    testersData=await tRes.json();
    renderTesters();
   }
  }catch{}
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
 async function loadSurvey(){
  try{
   const p=$('map-precise')?.checked?'true':'false';
   const res=await fetch(`/api/survey?precise=${p}`,{cache:'no-store'});
   if(res.ok){surveyData=await res.json();drawSurvey();}
  }catch{}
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
    return `<div class="hour-cell ${h.status==='insufficient'?'insufficient':''}" style="display:inline-block;min-width:62px;padding:6px;margin:2px;border:1px solid #244a54;border-radius:6px;font-size:11px;text-align:center;"><strong>${esc(h.label)}</strong><br>Ch: ${esc(cu)}<br>Probe: ${esc(rate)}</div>`;
   }).join('');
   hHost.innerHTML=qLine+(cols?`<div><p class="caption">24-hour local-time utilization & probe delivery strip (&lt;5 settled tests = insufficient):</p>${cols}</div>`:'');
  }
  const cr=reachData.confirmed_reach||{},secs=cr.sectors||[],front=reachData.frontier||[],lop=reachData.lopsided_paths||[],adv=reachData.hop_advisor||{};
  const far=cr.overall_farthest;
  let html=`<p><strong>Overall farthest confirmed round trip:</strong> ${far?`${esc(far.name)} (${esc(far.node)}) · ${far.distance_km} km ${far.sector} · ${far.forward_hops||'?'}→/${far.return_hops||'?'}← hops · ${esc(far.repeatability)} (${far.responses_in_window} in 7d)`:'None recorded'}</p>`;
  if(adv.recommended_hop_limit){
   html+=`<p><strong>Hop-limit advisor (30d, display only):</strong> Smallest hop limit reaching ≥95% of responded destinations is <strong>${adv.recommended_hop_limit} hops</strong> (${adv.total_responded_destinations} responded destinations). Destinations lost one hop lower: ${(adv.destinations_lost_one_below||[]).map(esc).join(', ')||'none'}.</p>`;
  }
  const secMap=new Map(secs.map(s=>[s.sector,s.farthest]));const order=['NW','N','NE','W','CENTER','E','SW','S','SE'];html+=`<div class="compass-grid">${order.map(sec=>{if(sec==='CENTER')return `<div class="compass-cell center-cell"><span class="compass-sector">BASE STATION</span><strong>${far?esc(far.distance_display||(far.distance_km+' km')):'0 mi'}</strong><span class="caption">farthest confirmed</span></div>`;const f=secMap.get(sec);return `<div class="compass-cell"><div class="compass-sector">${sec}</div>${f?`<strong>${esc(f.name)}</strong><div>${esc(f.distance_display||(f.distance_km+' km'))} · ${f.forward_hops||'?'}→/${f.return_hops||'?'}← hops</div><span class="caption">${esc(f.repeatability||'')} · ${esc(f.last_response_display||stamp(f.last_response))}</span>`:'<span class="caption">No confirmed round trip</span>'}</div>`;}).join('')}</div>`;
  html+=`<h4>Frontier nodes (heard over LoRa in 30d, position known, 0 responded tests): ${front.length}</h4>`;
  if(front.length){
   html+=`<div class="table-scroll"><table><thead><tr><th>Node</th><th>Distance / bearing</th><th>Last heard</th><th>Hops when heard</th><th>Inbound relay</th><th>Tests attempted</th></tr></thead><tbody>${front.slice(0,20).map(f=>`<tr><td><strong>${esc(f.name)}</strong> <small>${esc(f.node)}${f.worth_testing?' · worth testing':''}</small></td><td>${esc(f.distance_display||(f.distance_km+' km'))} · ${esc(f.sector)}</td><td>${esc(f.last_heard_display||stamp(f.last_heard))}</td><td>${f.hops_when_heard??'unknown'}</td><td>${esc(f.resolved_inbound_relay||'unknown')}</td><td>${f.tests_attempted}</td></tr>`).join('')}</tbody></table></div>`;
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
   if(!siteMode)siteLayer.clearLayers();
  };
 }
 map.on('click',async e=>{
  if(!siteMode)return;
  siteLayer.clearLayers();
  const {lat,lng}=e.latlng;
  L.circleMarker([lat,lng],{radius:8,color:'#ffcf69',fillColor:'#ffcf69',fillOpacity:0.8,weight:2}).bindTooltip('Candidate site (terrain only)').addTo(siteLayer);
  const host=$('site-evaluation');
  if(host)host.innerHTML='<p class="caption">Evaluating candidate site against 1-arc-second (.hgt) terrain…</p>';
  try{
   const res=await fetch(`/api/site?lat=${lat.toFixed(6)}&lon=${lng.toFixed(6)}&height_m=2.0`,{cache:'no-store'});
   if(!res.ok)throw Error();
   const s=await res.json();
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
  }catch{
   if(host)host.innerHTML='<p class="caption">Terrain site evaluation unavailable.</p>';
  }
 });
 function render(){
  if(!state)return;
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

  if(linkMode!=='none'&&filter!=='mqtt'&&filter!=='field'){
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
    line.bindTooltip(tooltipText(`${nodeName(edge.node_a)} ↔ ${nodeName(edge.node_b)} · ${edge.directionality} (${edge.occasion_count} occ) · median SNR ${num(edge.median_snr_db,' dB')} · sources: ${(edge.sources||[]).join(', ')}${posNote}`));
   }
  }

  for(const n of state.nodes.filter(known)){
   if(filter==='field')continue;
   if(filter==='rf'&&!['Direct indication','Relayed indication'].includes(n.reception)&&!n.local)continue;
   if(filter==='mqtt'&&n.reception!=='MQTT-reported')continue;
   if(filter==='unknown'&&n.reception==='MQTT-reported')continue;
   const p=point(n.position);bounds.push(p);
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
   button.onclick=()=>{selectNode(n.id);$('explorer').scrollIntoView({behavior:'smooth'});};
   box.append(title,note,button);
   marker.bindPopup(box);
   marker.on('click',()=>{selectedNode=n.id;renderNodes();renderHistory();render();});
  }

  for(const field of coverage?.field_tests||[]){if(session!=='all'&&field.label!==session)continue;if(filter!=='field'&&!passes(field))continue;const p=point(field);bounds.push(p);const marker=L.circleMarker(p,{radius:9,color:field.rf_verified?'#a7db8a':'#ffb875',fillOpacity:.15,weight:2,dashArray:'3 3'}).addTo(fields);const text=document.createElement('span');text.textContent=`Field measurement · ${nodeName(field.destination)} · ${field.outcome} · ${field.transport} · ${stamp(field.tested)}. Operator location; ${field.privacy}.`;marker.bindPopup(text);}
  $('map-empty').classList.toggle('hidden',bounds.length>0);
  $('map-evidence-key').textContent='Solid lines = two-way observed link · Dashed lines = one-way observed link · Thin lines = fallback non-contemporaneous position · Blue outline = outline of nodes heard over radio.';
  $('map-caption').textContent='Nodes heard without link evidence show a marker only ("heard, path not known"). Neither a heard packet nor a terrain result is called coverage.';
  const rbd=coverage?.reach_by_distance;
  if($('actual-vs-predicted')&&rbd){const rings=rbd.distance_rings||[],secs=rbd.compass_sectors||[];$('actual-vs-predicted').innerHTML=`<div class="table-scroll"><table><thead><tr><th>Distance band</th><th>0-hop direct RF</th><th>1+ hop relayed RF</th><th>LoRa unknown hops</th><th>Tested unconfirmed</th><th>MQTT-only</th></tr></thead><tbody>${rings.map(r=>`<tr><td><strong>${esc(r.band)}</strong></td><td>${r.direct_rf}</td><td>${r.relayed_rf}</td><td>${r.lora_unknown_hops||0}</td><td>${r.tested_unconfirmed}</td><td>${r.mqtt_only}</td></tr>`).join('')}</tbody></table></div><p class="caption">Max observed LoRa distance by sector: ${secs.map(s=>`${s.sector}: ${s.max_rf_km} km (${s.direct_rf} direct / ${s.relayed_rf} relayed)`).join(' · ')}</p>`;}
  const gaps=(coverage?.measurement_gaps||[]).filter(g=>!selectedNode||g.destination===selectedNode);$('coverage-gaps').innerHTML=gaps.length?gaps.map(g=>`<p><strong>${esc(nodeName(g.destination))}</strong> · ${g.unconfirmed}/${g.tests} unconfirmed field tests</p><p class="caption">${esc(g.conclusion)}</p>`).join(''):'<p class="caption">Not enough repeated field measurements to identify a measurement gap.</p>';
  map.invalidateSize({pan:false});if(!fitted&&bounds.length){fit();fitted=true;}
  if(!reachData)loadReach();
  if(!surveyData)loadSurvey();else drawSurvey();
  if(!testersData||!nextData)loadNextAndTesters();else renderTesters();
 }
 function fit(){if(bounds.length)map.fitBounds(bounds,{padding:[36,36],maxZoom:$('map-precise').checked?17:13});}
 function includes(n){return !$('map-bound-filter').checked||known(n)&&map.getBounds().contains(point(n.position));}
 $('zoom-in').onclick=()=>map.zoomIn();$('zoom-out').onclick=()=>map.zoomOut();$('map-fit').onclick=fit;
 async function loadSiteSearch(){siteSearchLayer.clearLayers();if(!$('map-site-search-layer')?.checked)return;try{const b=map.getBounds();const h=parseFloat($('site-height')?.value||'10')||10;const res=await fetch(`/api/site-search?south=${b.getSouth().toFixed(4)}&west=${b.getWest().toFixed(4)}&north=${b.getNorth().toFixed(4)}&east=${b.getEast().toFixed(4)}&height=${h}&step=1000`,{cache:'no-store'});if(!res.ok)return;const d=await res.json();for(const s of (d.top_sites||[])){const m=L.circleMarker([s.latitude,s.longitude],{radius:8,color:'#ffcf69',fillColor:'#4ade80',fillOpacity:0.85,weight:2}).addTo(siteSearchLayer);m.bindTooltip(tooltipText(`#${s.rank} Candidate site (${s.latitude.toFixed(4)}, ${s.longitude.toFixed(4)}) · Score ${s.score} · Clear backbone: ${s.clear_backbone_count} · Clear frontier: ${s.clear_frontier_count} · Bypass: ${s.critical_bypass_count}`));}}catch{}}
 ['map-evidence','map-precise','map-link-layer','map-critical','map-relay-size','map-survey-layer','map-testers-layer','map-site-search-layer'].forEach(id=>{if($(id))$(id).onchange=()=>{if(id==='map-precise'){loadSurvey();loadNextAndTesters();}if(id==='map-site-search-layer'){loadSiteSearch();}render();renderNodes();};});
 $('map-bound-filter').onchange=renderNodes;
 map.on('moveend',()=>{if(state&&$('map-bound-filter').checked)renderNodes();});
 window.meshCoverage={render,includes,map};window.meshBasemap?.attach(map);render();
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
    const inView = (state.nodes || []).filter(n => n.position && typeof n.position.latitude === 'number' && b.contains([n.position.latitude, n.position.longitude]));
    if(cnt) cnt.textContent = String(inView.length);
    list.innerHTML = inView.length ? inView.map(n => `<button type="button" class="bounds-item" data-bnode="${n.id}"><span><strong>${n.display_name||n.name}</strong></span><span class="caption">${n.reception_display||''} · ${n.distance_display||''}</span></button>`).join('') : '<p class="caption" style="padding:8px">No positioned nodes in current map view.</p>';
    list.querySelectorAll('[data-bnode]').forEach(btn => {
      btn.onclick = () => { window.location.hash = `#/nodes/${btn.dataset.bnode}`; };
    });
  }
  if(window.meshCoverage?.map){
    window.meshCoverage.map.on('moveend', updateBoundsList);
    setTimeout(updateBoundsList, 500);
  }
})();
