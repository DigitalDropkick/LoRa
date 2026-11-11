'use strict';
(() => {
 const map=L.map('map',{zoomControl:false,attributionControl:true,worldCopyJump:true,maxZoom:22}).setView([38.05,-84.55],9);
 map.attributionControl.setPrefix('<a href="/assets/vendor/leaflet/LICENSE">Leaflet 1.9.4</a> · private coordinate grid');
 const Grid=L.GridLayer.extend({createTile(coords){const tile=document.createElement('canvas');tile.width=tile.height=256;const c=tile.getContext('2d');c.fillStyle='#0e1924';c.fillRect(0,0,256,256);c.strokeStyle='#243344';c.strokeRect(0,0,256,256);const p=map.unproject(L.point(coords.x*256,coords.y*256),coords.z);c.fillStyle='#70879b';c.font='11px system-ui';c.fillText(`${p.lat.toFixed(3)}°, ${p.lng.toFixed(3)}°`,10,20);return tile;}});
 new Grid().addTo(map);
 const hullLayer=L.layerGroup().addTo(map),links=L.layerGroup().addTo(map),fields=L.layerGroup().addTo(map),nodes=L.layerGroup().addTo(map);
 let fitted=false,bounds=[],reachData=null;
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
 function renderReachSection(){
  const host=$('reach-section');
  if(!host||!reachData)return;
  const cr=reachData.confirmed_reach||{},secs=cr.sectors||[],front=reachData.frontier||[],lop=reachData.lopsided_paths||[];
  const far=cr.overall_farthest;
  let html=`<p><strong>Overall farthest confirmed round trip:</strong> ${far?`${esc(far.name)} (${esc(far.node)}) · ${far.distance_km} km ${far.sector} · ${far.forward_hops||'?'}→/${far.return_hops||'?'}← hops · ${esc(far.repeatability)} (${far.responses_in_window} in 7d)`:'None recorded'}</p>`;
  html+=`<div class="table-scroll"><table><thead><tr><th>Sector</th><th>Farthest round-trip node</th><th>Distance</th><th>Hops (fwd / back)</th><th>Repeatability</th><th>Last response</th></tr></thead><tbody>${secs.map(s=>{const f=s.farthest;return `<tr><td><strong>${esc(s.sector)}</strong></td><td>${f?esc(f.name)+' ('+esc(f.node)+')':'—'}</td><td>${f?f.distance_km+' km':'—'}</td><td>${f?`${f.forward_hops||'?'} / ${f.return_hops||'?'}`:'—'}</td><td>${f?esc(f.repeatability):'—'}</td><td>${f?esc(stamp(f.last_response)):'—'}</td></tr>`;}).join('')}</tbody></table></div>`;
  html+=`<h4>Frontier nodes (heard over LoRa in 30d, position known, 0 responded tests): ${front.length}</h4>`;
  if(front.length){
   html+=`<div class="table-scroll"><table><thead><tr><th>Node</th><th>Distance / bearing</th><th>Last heard</th><th>Hops when heard</th><th>Inbound relay</th><th>Tests attempted</th></tr></thead><tbody>${front.slice(0,20).map(f=>`<tr><td><strong>${esc(f.name)}</strong> <small>${esc(f.node)}</small></td><td>${f.distance_km} km · ${f.bearing_deg}° (${esc(f.sector)})</td><td>${esc(stamp(f.last_heard))}</td><td>${f.hops_when_heard??'unknown'}</td><td>${esc(f.resolved_inbound_relay||'unknown')}</td><td>${f.tests_attempted}</td></tr>`).join('')}</tbody></table></div>`;
  }
  if(lop.length){
   html+=`<h4>Lopsided paths (≥${reachData.policy_lopsided_threshold_db} dB policy threshold across ≥3 tests): ${lop.length}</h4><ul>${lop.map(l=>`<li><strong>${esc(nodeName(l.destination))}</strong>: fwd ${l.median_weakest_forward_snr_db} dB vs return ${l.median_weakest_return_snr_db} dB (Δ ${l.difference_db} dB, weak ${esc(l.weak_direction)} hop ${esc(l.weak_hop||'unknown')})</li>`).join('')}</ul>`;
  }
  host.innerHTML=html;
 }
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

  // 1. Outline of nodes heard over radio (never labeled coverage)
  if(coverage?.rf_hull?.length>=3&&filter!=='mqtt'&&filter!=='field'){
   const hullPts=coverage.rf_hull.map(point);
   const poly=L.polygon(hullPts,{color:'#3b82f6',weight:1.8,dashArray:'6 4',fillColor:'#3b82f6',fillOpacity:0.06}).addTo(hullLayer);
   poly.bindTooltip(coverage.rf_hull_label||'outline of nodes heard over radio');
  }

  // 2. Honest Map Step 4: Draw link_summary edges (solid two-way, dashed one-way, SNR color, age opacity, thin if non-contemporaneous)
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
    line.bindTooltip(`${nodeName(edge.node_a)} ↔ ${nodeName(edge.node_b)} · ${edge.directionality} (${edge.occasion_count} occ) · median SNR ${num(edge.median_snr_db,' dB')} · sources: ${(edge.sources||[]).join(', ')}${posNote}`);
   }
  }

  // 3. Draw Node Markers (nodes without link evidence show marker only + "heard, path not known")
  for(const n of state.nodes.filter(known)){
   if(filter==='field')continue;
   if(filter==='rf'&&!['Direct indication','Relayed indication'].includes(n.reception)&&!n.local)continue;
   if(filter==='mqtt'&&n.reception!=='MQTT-reported')continue;
   if(filter==='unknown'&&n.reception==='MQTT-reported')continue;
   const p=point(n.position);bounds.push(p);
   const isCrit=showCrit&&critMap.has(n.id);
   const share=relayShare.get(n.id)||0;
   const baseRadius=n.id===selectedNode?10:(n.local?8:6);
   const radius=scaleRelay&&share>0?Math.round(baseRadius+share*10):baseRadius;
   const color=isCrit?'#f43f5e':n.local?'#55ded1':n.reception==='MQTT-reported'?'#c29df2':n.recent?'#a7db8a':'#8292a2';
   if(isCrit){
    L.circleMarker(p,{radius:radius+5,color:'#f43f5e',fillOpacity:0.15,weight:2,dashArray:'3 3',interactive:false}).addTo(nodes);
   }
   const marker=L.circleMarker(p,{radius,color:n.id===selectedNode?'#ffffff':'#142330',fillColor:color,fillOpacity:(n.recent||n.local)?0.88:0.45,weight:n.id===selectedNode?3:1.5}).addTo(nodes);
   const hasLink=linkedSet.has(n.id)||n.local;
   const pathStatus=hasLink?'observed link evidence':(n.reception!=='Unknown'?'heard, path not known':'path not known');
   const critNote=isCrit?` · CRITICAL bridge for ${critMap.get(n.id).dependent_count} node(s)`:'';
   marker.bindTooltip(`${n.name} (${n.id}) · ${n.reception} · ${pathStatus}${critNote}`);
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
 }
 function fit(){if(bounds.length)map.fitBounds(bounds,{padding:[36,36],maxZoom:$('map-precise').checked?17:13});}
 function includes(n){return !$('map-bound-filter').checked||known(n)&&map.getBounds().contains(point(n.position));}
 $('zoom-in').onclick=()=>map.zoomIn();$('zoom-out').onclick=()=>map.zoomOut();$('map-fit').onclick=fit;
 ['map-evidence','map-precise','map-link-layer','map-critical','map-relay-size'].forEach(id=>{if($(id))$(id).onchange=()=>{render();renderNodes();};});
 $('map-bound-filter').onchange=renderNodes;
 map.on('moveend',()=>{if(state&&$('map-bound-filter').checked)renderNodes();});
 window.meshCoverage={render,includes,map};window.meshBasemap?.attach(map);render();
})();
