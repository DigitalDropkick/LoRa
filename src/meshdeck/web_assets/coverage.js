'use strict';
(() => {
 const map=L.map('map',{zoomControl:false,attributionControl:true,worldCopyJump:true,maxZoom:22}).setView([38.05,-84.55],9);
 map.attributionControl.setPrefix('<a href="/assets/vendor/leaflet/LICENSE">Leaflet 1.9.4</a> · private coordinate grid');
 const Grid=L.GridLayer.extend({createTile(coords){const tile=document.createElement('canvas');tile.width=tile.height=256;const c=tile.getContext('2d');c.fillStyle='#0e1924';c.fillRect(0,0,256,256);c.strokeStyle='#243344';c.strokeRect(0,0,256,256);const p=map.unproject(L.point(coords.x*256,coords.y*256),coords.z);c.fillStyle='#70879b';c.font='11px system-ui';c.fillText(`${p.lat.toFixed(3)}°, ${p.lng.toFixed(3)}°`,10,20);return tile;}});
 new Grid().addTo(map);
 const hullLayer=L.layerGroup().addTo(map),passiveLayer=L.layerGroup().addTo(map),links=L.layerGroup().addTo(map),fields=L.layerGroup().addTo(map),nodes=L.layerGroup().addTo(map);
 let fitted=false,bounds=[];
 const point=p=>[$('map-precise').checked?p.latitude:Math.round(p.latitude*100)/100,$('map-precise').checked?p.longitude:Math.round(p.longitude*100)/100];
 const known=n=>finite(n.position?.latitude)&&finite(n.position?.longitude);
 function passes(item){const f=$('map-evidence').value;if(f==='rf')return item.rf_verified;if(f==='mqtt')return item.transport==='MQTT-assisted';if(f==='unknown')return !item.rf_verified&&item.transport!=='MQTT-assisted';return f!=='field';}
 function nodeColor(n){
  if(n.local||n.id==='!b4cb0e30')return '#ffcf69'; // Gold: Base / Solar M6
  if(n.reception==='MQTT-reported')return '#c29df2'; // Purple: MQTT
  const ob=n.observation||{};
  const hops=(typeof ob.hop_start==='number'&&typeof ob.hop_limit==='number')?(ob.hop_start-ob.hop_limit):n.hops;
  if(n.reception==='Direct indication'||hops===0)return '#ffcf69'; // Gold: 0-hop direct
  if(hops===1)return '#55ded1'; // Cyan: 1-hop repeater
  if(n.reception==='Relayed indication'||(typeof hops==='number'&&hops<=3))return '#a7db8a'; // Emerald: 2-3 hop regional RF
  if(typeof hops==='number'&&hops>=4)return '#c29df2'; // Purple: 4+ hop deep mesh
  return n.recent?'#a7db8a':'#8292a2';
 }
 function render(){
  if(!state)return;
  const report=window.meshIntelligence?.report,coverage=report?.coverage;
  hullLayer.clearLayers();passiveLayer.clearLayers();nodes.clearLayers();links.clearLayers();fields.clearLayers();bounds=[];
  const filter=$('map-evidence').value,session=$('session').value;
  // 1. Draw Blue RF Mesh Convex Hull Polygon
  if(coverage?.rf_hull?.length>=3&&filter!=='mqtt'&&filter!=='field'){
   const hullPts=coverage.rf_hull.map(point);
   L.polygon(hullPts,{color:'#3b82f6',weight:2,dashArray:'6 4',fillColor:'#3b82f6',fillOpacity:0.08,interactive:false}).addTo(hullLayer);
  }
  // 1b. Draw Live DD Mobile 1 Route & Ping Breadcrumb Trail (Georgetown -> Mount Sterling / Louisville)
  if(coverage?.mobile_trail?.length){
   const trailPts=coverage.mobile_trail.map(point);
   if(trailPts.length>=2){
    L.polyline(trailPts,{color:'#0b151e',weight:6,opacity:0.7,interactive:false}).addTo(passiveLayer);
    L.polyline(trailPts,{color:'#f43f5e',weight:3.5,opacity:0.95}).addTo(passiveLayer);
   }
   coverage.mobile_trail.forEach((pt,idx)=>{
    const p=point(pt);bounds.push(p);
    const ptCol=pt.rf_class==='direct_rf'?'#ffcf69':pt.rf_class==='relayed_rf'?'#4ade80':pt.rf_class==='mqtt_assisted'?'#c29df2':'#f43f5e';
    const wp=L.circleMarker(p,{radius:pt.is_ping?7:5,color:'#ffffff',fillColor:ptCol,fillOpacity:0.95,weight:pt.is_ping?2.5:1.5}).addTo(nodes);
    const hopLabel=pt.rf_class==='direct_rf'?'Direct 0-Hop RF':pt.rf_class==='relayed_rf'?`Relayed RF (${pt.hops} hop${pt.hops===1?'':'s'})`:pt.rf_class==='mqtt_assisted'?'Tailscale MQTT Bridge':'LoRa RF';
    wp.bindTooltip(`${pt.is_ping?'📡 PING ':'🚗 GPS '}#${idx+1} · ${stamp(pt.observed)} · ${hopLabel} · SNR ${num(pt.snr_db,' dB')}`);
   });
  }
  // 2. Draw Passive RF Spiderweb Links (Direct / 1-Hop Cyan, Multi-Hop Dashed Amber)
  if(filter!=='mqtt'&&filter!=='field'){
   for(const pl of coverage?.passive_links||[]){
    if(selectedNode&&pl.source!==selectedNode&&pl.destination!==selectedNode)continue;
    const a=point(pl.start),b=point(pl.end);
    const isOneHop=pl.tier==='direct'||pl.tier==='repeater_1hop';
    const col=isOneHop?'#55ded1':'#ffb875';
    const dash=isOneHop?null:'5 6';
    const line=L.polyline([a,b],{color:col,weight:isOneHop?2.2:1.4,opacity:isOneHop?0.75:0.45,dashArray:dash}).addTo(passiveLayer);
    const hopTxt=typeof pl.hops==='number'?`${pl.hops} hop${pl.hops===1?'':'s'}`:'RF observed';
    line.bindTooltip(`RF Mesh Link: ${nodeName(pl.source)} ➔ ${nodeName(pl.destination)} · ${hopTxt} · SNR ${num(pl.snr_db,' dB')}`);
    line.on('click',()=>selectNode(pl.destination));
   }
  }
  // 3. Draw Active Sweep Radar Target Highlight + Node Markers
  const sweepTarget=(state.sweep?.state==='running')?state.sweep?.current:null;
  for(const n of state.nodes.filter(known)){
   if(filter==='field')continue;
   if(filter==='rf'&&!['Direct indication','Relayed indication'].includes(n.reception)&&!n.local)continue;
   if(filter==='mqtt'&&n.reception!=='MQTT-reported')continue;
   if(filter==='unknown'&&n.reception==='MQTT-reported')continue;
   const p=point(n.position);bounds.push(p);
   const color=nodeColor(n);
   if(n.id===sweepTarget){
    L.circleMarker(p,{radius:16,color:'#ffcf69',fillColor:'#ffcf69',fillOpacity:0.2,weight:2,dashArray:'3 3',interactive:false}).addTo(nodes);
   }
   const marker=L.circleMarker(p,{radius:n.id===selectedNode?10:(n.local||n.id==='!b4cb0e30'?8:6),color:n.id===selectedNode?'#ffffff':'#142330',fillColor:color,fillOpacity:(n.recent||n.local||n.reception!=='Unknown')?0.9:0.45,weight:n.id===selectedNode?3:1.5}).addTo(nodes);
   const ob=n.observation||{};
   const hops=(typeof ob.hop_start==='number'&&typeof ob.hop_limit==='number')?`${ob.hop_start-ob.hop_limit} hops (${ob.hop_start}→${ob.hop_limit})`:(finite(n.hops)?`${n.hops} hops`:'hops unknown');
   const box=document.createElement('div'),title=document.createElement('strong'),note=document.createElement('p'),button=document.createElement('button');
   title.textContent=`${n.name} (${n.id})`;
   note.textContent=`${n.reception} · ${hops} · SNR ${num(n.snr??ob.snr,' dB')} · ${age(n.age)}`;
   button.textContent='Open Node Dossier ↓';
   button.onclick=()=>{selectNode(n.id);$('explorer').scrollIntoView({behavior:'smooth'});};
   box.append(title,note,button);
   marker.bindPopup(box);
   marker.on('click',()=>{selectedNode=n.id;renderNodes();renderHistory();render();});
  }
  // 4. Draw Verified 2-Way Traceroute Hop Chains (Solid Bright Green)
  for(const link of coverage?.links||[]){
   if(!passes(link)||(session!=='all'&&link.label!==session))continue;
   if(selectedNode&&link.source!==selectedNode&&link.destination!==selectedNode&&state.history.find(r=>r.ident===link.trace)?.destination!==selectedNode)continue;
   const a=point(link.start),b=point(link.end);bounds.push(a,b);
   const color=link.rf_verified?'#4ade80':link.transport==='MQTT-assisted'?'#c29df2':link.direction==='forward'?'#55ded1':'#ffb875';
   const dash=link.rf_verified?null:link.transport==='MQTT-assisted'?'2 7':'8 7';
   L.polyline([a,b],{color:'#0b151e',weight:link.trace===selectedTest?7:5,opacity:.7,dashArray:dash,interactive:false}).addTo(links);
   const line=L.polyline([a,b],{color,weight:link.trace===selectedTest?4.5:3,opacity:1.0,dashArray:dash}).addTo(links);
   const text=document.createElement('span');text.textContent=`2-Way Traceroute (${link.direction}): ${nodeName(link.source)} → ${nodeName(link.destination)} · ${num(link.snr_db,' dB')} · ${link.transport} · ${stamp(link.tested)}`;
   line.bindTooltip(text);line.on('click',()=>selectTest(link.trace));
  }
  for(const field of coverage?.field_tests||[]){if(session!=='all'&&field.label!==session)continue;if(filter!=='field'&&!passes(field))continue;const p=point(field);bounds.push(p);const marker=L.circleMarker(p,{radius:9,color:field.rf_verified?'#a7db8a':'#ffb875',fillOpacity:.15,weight:2,dashArray:'3 3'}).addTo(fields);const text=document.createElement('span');text.textContent=`Field measurement · ${nodeName(field.destination)} · ${field.outcome} · ${field.transport} · ${stamp(field.tested)}. Operator location; ${field.privacy}.`;marker.bindPopup(text);}
  $('map-empty').classList.toggle('hidden',bounds.length>0);
  $('map-evidence-key').textContent='Pins: Gold = Base/0-Hop · Cyan = 1-Hop Repeater · Green = 2-3 Hop RF · Purple = 4+ Hop / MQTT · Blue Polygon = RF Mesh Perimeter Hull';
  $('map-caption').textContent='Solid bright green lines: verified 2-way traceroute hops; solid cyan lines: 0/1-hop RF repeaters; dashed amber lines: multi-hop relayed RF paths; blue polygon: outer RF mesh hull.';
  if($('actual-vs-predicted')&&coverage?.actual_vs_predicted){const avp=coverage.actual_vs_predicted,rings=avp.distance_rings||[],secs=avp.compass_sectors||[];$('actual-vs-predicted').innerHTML=`<div class="table-scroll"><table><thead><tr><th>Distance band</th><th>Predicted regime</th><th>Actual 0-hop direct RF</th><th>Actual 1+ hop relayed RF</th><th>Tested unconfirmed</th><th>MQTT-only (non-RF)</th></tr></thead><tbody>${rings.map(r=>`<tr><td><strong>${esc(r.band)}</strong></td><td>${esc(r.predicted_expectation)}</td><td>${r.direct_rf}</td><td>${r.relayed_rf}</td><td>${r.tested_unconfirmed}</td><td>${r.mqtt_only}</td></tr>`).join('')}</tbody></table></div><p class="caption">Max verified RF reach by compass sector: ${secs.map(s=>`${s.sector}: ${s.max_rf_km} km (${s.direct_rf} direct / ${s.relayed_rf} relayed)`).join(' · ')}</p>`;}
  const gaps=(coverage?.measurement_gaps||[]).filter(g=>!selectedNode||g.destination===selectedNode);$('coverage-gaps').innerHTML=gaps.length?gaps.map(g=>`<p><strong>${esc(nodeName(g.destination))}</strong> · ${g.unconfirmed}/${g.tests} unconfirmed field tests</p><p class="caption">${esc(g.conclusion)}</p>`).join(''):'<p class="caption">Click any node pin or link line on the Kentucky map to filter its hop chain and open its Node Dossier below.</p>';
  map.invalidateSize({pan:false});if(!fitted&&bounds.length){fit();fitted=true;}
 }
 function fit(){if(bounds.length)map.fitBounds(bounds,{padding:[36,36],maxZoom:$('map-precise').checked?17:13});}
 function includes(n){return !$('map-bound-filter').checked||known(n)&&map.getBounds().contains(point(n.position));}
 $('zoom-in').onclick=()=>map.zoomIn();$('zoom-out').onclick=()=>map.zoomOut();$('map-fit').onclick=fit;
 ['map-evidence','map-precise'].forEach(id=>$(id).onchange=()=>{render();renderNodes();});$('map-bound-filter').onchange=renderNodes;
 map.on('moveend',()=>{if(state&&$('map-bound-filter').checked)renderNodes();});
 window.meshCoverage={render,includes,map};window.meshBasemap?.attach(map);render();
})();
