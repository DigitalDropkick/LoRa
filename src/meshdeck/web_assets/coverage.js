'use strict';
(() => {
 const map=L.map('map',{zoomControl:false,attributionControl:true,worldCopyJump:true,maxZoom:22}).setView([37.8,-85.7],7);
 map.attributionControl.setPrefix('<a href="/assets/vendor/leaflet/LICENSE">Leaflet 1.9.4</a> · private coordinate grid');
 const Grid=L.GridLayer.extend({createTile(coords){const tile=document.createElement('canvas');tile.width=tile.height=256;const c=tile.getContext('2d');c.fillStyle='#0e1924';c.fillRect(0,0,256,256);c.strokeStyle='#243344';c.strokeRect(0,0,256,256);const p=map.unproject(L.point(coords.x*256,coords.y*256),coords.z);c.fillStyle='#70879b';c.font='11px system-ui';c.fillText(`${p.lat.toFixed(3)}°, ${p.lng.toFixed(3)}°`,10,20);return tile;}});
 new Grid().addTo(map);const nodes=L.layerGroup().addTo(map),links=L.layerGroup().addTo(map),fields=L.layerGroup().addTo(map);let fitted=false,bounds=[];
 const point=p=>[$('map-precise').checked?p.latitude:Math.round(p.latitude*100)/100,$('map-precise').checked?p.longitude:Math.round(p.longitude*100)/100];
 const known=n=>finite(n.position?.latitude)&&finite(n.position?.longitude);
 function passes(item){const f=$('map-evidence').value;if(f==='rf')return item.rf_verified;if(f==='mqtt')return item.transport==='MQTT-assisted';if(f==='unknown')return !item.rf_verified&&item.transport!=='MQTT-assisted';return f!=='field';}
 function render(){if(!state)return;const report=window.meshIntelligence?.report,coverage=report?.coverage;nodes.clearLayers();links.clearLayers();fields.clearLayers();bounds=[];
  const filter=$('map-evidence').value,session=$('session').value;
  for(const n of state.nodes.filter(known)){
   if(filter==='field'||filter==='rf')continue;
   if(filter==='mqtt'&&n.reception!=='MQTT-reported')continue;
   if(filter==='unknown'&&n.reception==='MQTT-reported')continue;
   const p=point(n.position);bounds.push(p);
   const color=n.local?'#55ded1':n.reception==='MQTT-reported'?'#c29df2':n.recent?'#a7db8a':'#8292a2';
   const marker=L.circleMarker(p,{radius:n.id===selectedNode?9:6,color:n.id===selectedNode?color:'#142330',fillColor:color,fillOpacity:(n.recent||n.local)?0.8:0.35,weight:n.id===selectedNode?3:1}).addTo(nodes);
   const box=document.createElement('div'),title=document.createElement('strong'),note=document.createElement('p'),button=document.createElement('button');title.textContent=n.name;note.textContent=`${n.reception} · ${age(n.age)} · ${$('map-precise').checked?'reported position':'generalized to 0.01°'}; position is not coverage.`;button.textContent='Inspect node and tests';button.onclick=()=>{selectNode(n.id);$('explorer').scrollIntoView({behavior:'smooth'});};box.append(title,note,button);marker.bindPopup(box);marker.on('click',()=>{selectedNode=n.id;renderNodes();renderHistory();});
  }
  for(const link of coverage?.links||[]){if(!passes(link)||(session!=='all'&&link.label!==session))continue;if(selectedNode&&link.source!==selectedNode&&link.destination!==selectedNode&&state.history.find(r=>r.ident===link.trace)?.destination!==selectedNode)continue;
   const a=point(link.start),b=point(link.end);bounds.push(a,b);const color=link.rf_verified?'#a7db8a':link.transport==='MQTT-assisted'?'#c29df2':link.direction==='forward'?'#55ded1':'#ffb875';
   const dash=link.rf_verified?null:link.transport==='MQTT-assisted'?'2 7':'8 7';
   L.polyline([a,b],{color:'#142330',weight:link.trace===selectedTest?6:4,opacity:.5,dashArray:dash,interactive:false}).addTo(links);
   const line=L.polyline([a,b],{color,weight:link.trace===selectedTest?4:2,opacity:.9,dashArray:dash}).addTo(links);
   const text=document.createElement('span');text.textContent=`${link.direction}: ${nodeName(link.source)} → ${nodeName(link.destination)} · ${num(link.snr_db,' dB')} · ${link.transport} · ${stamp(link.tested)}`;line.bindTooltip(text);line.on('click',()=>selectTest(link.trace));
  }
  for(const field of coverage?.field_tests||[]){if(session!=='all'&&field.label!==session)continue;if(filter!=='field'&&!passes(field))continue;const p=point(field);bounds.push(p);const marker=L.circleMarker(p,{radius:9,color:field.rf_verified?'#a7db8a':'#ffb875',fillOpacity:.15,weight:2,dashArray:'3 3'}).addTo(fields);const text=document.createElement('span');text.textContent=`Field measurement · ${nodeName(field.destination)} · ${field.outcome} · ${field.transport} · ${stamp(field.tested)}. Operator location; ${field.privacy}.`;marker.bindPopup(text);}
  $('map-empty').classList.toggle('hidden',bounds.length>0);$('map-empty').textContent=filter==='rf'?'No verified RF-only paths available.':'No positions for this evidence filter. Missing positions are not inferred.';
  $('map-evidence-key').textContent=`${$('map-precise').checked?'Precise private positions':'Positions generalized to 0.01°'} · Visibility is not reachability. Routes: solid green = verified RF-only; dashed = transport uncertain; dotted purple = MQTT-assisted.`;
  $('map-caption').textContent=`${$('map-precise').checked?'Precise private display':'Locations generalized to 0.01°'} · solid green: verified RF only; dashed cyan/orange: reported forward/return, transport uncertain; dotted purple: MQTT-assisted. ${coverage?.omitted_segments||0} historical segments omitted for missing test-time positions. Lines do not establish coverage between points. No external tiles or location services.`;
  const gaps=(coverage?.measurement_gaps||[]).filter(g=>!selectedNode||g.destination===selectedNode);$('coverage-gaps').innerHTML=gaps.length?gaps.map(g=>`<p><strong>${esc(nodeName(g.destination))}</strong> · ${g.unconfirmed}/${g.tests} unconfirmed field tests</p><p class="caption">${esc(g.conclusion)}</p>`).join(''):'<p class="caption">Not enough repeated field measurements to identify a measurement gap. Known node positions alone cannot recommend a repeater site.</p>';
  map.invalidateSize({pan:false});if(!fitted&&bounds.length){fit();fitted=true;}
 }
 function fit(){if(bounds.length)map.fitBounds(bounds,{padding:[36,36],maxZoom:$('map-precise').checked?17:13});}
 function includes(n){return !$('map-bound-filter').checked||known(n)&&map.getBounds().contains(point(n.position));}
 $('zoom-in').onclick=()=>map.zoomIn();$('zoom-out').onclick=()=>map.zoomOut();$('map-fit').onclick=fit;
 ['map-evidence','map-precise'].forEach(id=>$(id).onchange=()=>{render();renderNodes();});$('map-bound-filter').onchange=renderNodes;
 map.on('moveend',()=>{if(state&&$('map-bound-filter').checked)renderNodes();});
 window.meshCoverage={render,includes,map};window.meshBasemap?.attach(map);render();
})();
