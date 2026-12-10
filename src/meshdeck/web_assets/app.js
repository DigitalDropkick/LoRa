'use strict';
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const finite = n => typeof n === 'number' && Number.isFinite(n);
const num = (n, unit='') => finite(n) ? `${Number(n.toFixed(2))}${unit}` : 'Unknown';
const stamp = n => finite(n) ? new Date(n * 1000).toLocaleString([], {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit'}) : 'Not observed';
const age = seconds => !finite(seconds) || seconds < 0 ? 'Unknown' : seconds < 60 ? `${Math.floor(seconds)}s ago` : seconds < 3600 ? `${Math.floor(seconds/60)}m ago` : seconds < 86400 ? `${Math.floor(seconds/3600)}h ago` : `${Math.floor(seconds/86400)}d ago`;
const good = r => ['responded','late-response'].includes(r.state);
const stateClass = s => ['responded','late-response','answered','normal','this station · online','On external power'].includes(s) ? 'good' : ['submitted','acknowledged','waiting','heard relayed'].includes(s) ? 'pending' : ['failed','critical'].includes(s) ? 'bad' : '';
const stateName = s => ({'responded':'answered','late-response':'answered','timed-out':'no answer','Known':'not tested','failed':'failed','submitted':'waiting','acknowledged':'waiting'}[s] || s);
const badge = s => `<span class="state ${stateClass(s)}">${esc(stateName(s))}</span>`;
let state = null, selectedNode = null, selectedTest = null, currentTag = '', timer = null, lastPayload = '';
const svgNS = 'http://www.w3.org/2000/svg';
function svgElement(tag, attrs={}, text='') { const e=document.createElementNS(svgNS,tag); Object.entries(attrs).forEach(([k,v])=>e.setAttribute(k,v)); if(text)e.textContent=text;return e; }
function nodeName(id) { return state.nodes.find(n=>n.id===id)?.name || id || 'Unknown hop'; }
function testRows() { return state.history.filter(r=>(!selectedNode||r.destination===selectedNode)&&($('session').value==='all'||r.label===$('session').value)); }
function power(metrics={}) { const n=metrics.batteryLevel;return n===101?'On external power':finite(n)&&n>=0&&n<=100?`${Math.round(n)}%`:'No telemetry yet'; }
function metric(title, value, note) { return `<div class="metric"><span>${esc(title)}</span><strong>${esc(value)}</strong><p>${esc(note)}</p></div>`; }
function setOptions(select, values, first) {const old=select.value;select.replaceChildren(new Option(first,'all'),...values.map(v=>new Option(v||'Unlabeled',v)));if([...select.options].some(o=>o.value===old))select.value=old;}
function renderOverview() {
 const s=state.summary;
 $('metrics').innerHTML=metric('Known nodes',s.known,'Local cache + recorded destinations')+metric('Recently observed',s.recent,`${s.known_of_total_display || (s.recent+' of '+s.known)} within ${state.window_minutes} minutes`)+metric('Answering nodes',s.responding_nodes,s.responses_of_tests_display || `${s.responses} of ${s.tests} answered`)+metric('Radio-only round trips',s.rf_verified||'0',s.rf_verified_display || 'Reception alone cannot prove the full path');
 const local=state.nodes.find(n=>n.local), m=local?.metrics||{};
 $('station-id').textContent=state.local_id||'Station unavailable';
 $('health').innerHTML=`<div class="power"><strong>${esc(local?.display_name||local?.name||'Unknown station')}</strong><span>${esc(local?.power_display||power(m))}</span></div><div><strong>${esc(local?.voltage_display||num(m.voltage,' V'))}</strong><span>Reported voltage</span></div><div><strong>${esc(local?.channel_utilization_display||num(m.channelUtilization,'%'))}</strong><span>Channel utilization</span></div><div><strong>${esc(local?.air_util_tx_display||num(m.airUtilTx,'%'))}</strong><span>TX airtime</span></div><div><strong>${s.direct} of ${s.direct+s.relayed}</strong><span>heard direct (${s.relayed} heard relayed)</span></div><div><strong>${s.mqtt}</strong><span>heard over internet</span></div><div><strong>${esc(state.mqtt_proxy)}</strong><span>MQTT proxy</span></div>`;
 $('snapshot-age').textContent=`Cache refreshed ${state.snapshot_age_display||age(Date.now()/1000-state.snapshot_at)} · ${state.total_observations} observations stored.`;
 const j=state.sweep,total=j.total||0,done=j.completed||0,skip=j.skipped||0;
 $('sweep-state').textContent=j.state;
 $('sweep-progress').innerHTML=`<div class="progress-labels"><span>${done} completed · ${skip} skipped</span><span>${j.remaining||0} remaining</span></div><div class="progress"><span></span></div>`;
 $('sweep-progress').querySelector('.progress span').style.width=`${total?100*(done+skip)/total:0}%`;
 $('sweep-note').textContent=[j.current?`Target: ${nodeName(j.current)} (${j.current})`:null,j.phase||'No active sweep.'].filter(Boolean).join(' · ');
 $('connection').textContent=state.connected?'● Radio connected':state.daemon_available?'◌ Radio disconnected':'◌ Daemon unavailable';
 $('connection').classList.toggle('offline',!state.connected);
 const notice=state.demo?'SIMULATED DATA · This preview does not describe a live network.':!state.daemon_available?'Daemon unavailable. Historical records remain readable; current station data may be stale.':!state.connected?'The daemon is available, but its radio connection is down. History is retained.':state.monitoring_status==='unavailable'?'Passive monitoring evaluation is unavailable. Current alert evaluation needs investigation.':'';
 $('notice').textContent=notice;$('notice').classList.toggle('hidden',!notice);
 lastRefreshEpoch = Date.now() / 1000;
 $('updated').textContent=`Updated ${state.generated_at_display||stamp(state.generated_at)} (${state.timezone||'EST'})`;
 $('updated').classList.remove('stale');
 renderOverviewTilesAndRecent();
}
function filteredNodes(){const needle=$('search').value.trim().toLowerCase(),status=$('status').value,key=$('sort').value;
 return state.nodes.filter(n=>(!window.meshCoverage||window.meshCoverage.includes(n))&&(n.name+n.id).toLowerCase().includes(needle)&&(status==='all'||n.state===status)&&(!$('recent-only').checked||n.recent)&&(!$('max-hops').value||(finite(n.hops)&&n.hops<=Number($('max-hops').value)))&&(!$('max-distance').value||(finite(n.distance)&&n.distance<=Number($('max-distance').value)))).sort((a,b)=>['name','state'].includes(key)?String(a[key]).localeCompare(String(b[key])):(a[key]??Infinity)-(b[key]??Infinity));}
function renderNodes(){const rows=filteredNodes();$('node-count').textContent=`${rows.length} of ${state.nodes.length} shown`;
 const body=$('nodes').tBodies[0], scroll=body.closest('.table-scroll'), top=scroll.scrollTop,left=scroll.scrollLeft;
 body.innerHTML=rows.length?rows.map(n=>`<tr class="${n.id===selectedNode?'selected':''}"><td><button data-node="${esc(n.id)}"><strong>${esc(n.display_name||n.name)}${n.local?' ●':''}</strong>${(!n.name||n.name===n.id)?`<small>${esc(n.id)}</small>`:''}</button></td><td>${esc(n.age_display||age(n.age))}</td><td>${esc(n.reception_display||n.reception)}</td><td>${badge(n.state_display||n.state)}</td><td>${esc(n.snr_display||num(n.snr,' dB'))}<small>${esc(n.rssi_display||num(n.rssi,' dBm'))}</small></td><td>${esc(n.distance_display||num(n.distance))} · ${n.hops??'—'} hops</td></tr>`).join(''):'<tr><td colspan="6" class="empty">No nodes match these filters.</td></tr>';
 scroll.scrollTop=top;scroll.scrollLeft=left;
 renderNodeDetail();
}
function renderNodeDetail(){const n=state.nodes.find(n=>n.id===selectedNode);if(!n)return;
 const tests=state.history.filter(r=>r.destination===n.id), replies=tests.filter(good),m=n.metrics||{},ob=n.observation||{};
 const telemetry=state.observations.find(o=>o.node===n.id&&o.kind==='telemetry');
 const hops=(typeof ob.hop_start==='number'&&typeof ob.hop_limit==='number')?`${ob.hop_start-ob.hop_limit} hops (${ob.hop_start} → ${ob.hop_limit})`:(finite(n.hops)?`${n.hops} hops`:'Unknown');
 const distMi=n.distance_display||(finite(n.distance)?`${(n.distance*0.621371).toFixed(1)} mi`:'—');
 $('node-detail').innerHTML=`<span class="eyebrow">NODE DOSSIER · ${esc(n.hardware||'MESHTASTIC')}</span><h3>${esc(n.display_name||n.name)}</h3><span class="mono">${esc(n.id)}</span><dl><dt>How heard</dt><dd><strong>${esc(n.reception_display||n.reception)}</strong></dd><dt>RF hop path</dt><dd>${esc(hops)}</dd><dt>Latest SNR / RSSI</dt><dd>${esc(n.snr_display||num(n.snr??ob.snr,' dB'))} / ${esc(n.rssi_display||num(n.rssi??ob.rssi,' dBm'))}</dd><dt>Distance from base</dt><dd>${esc(distMi)}</dd><dt>Latest test</dt><dd>${badge(n.state_display||n.state)}</dd><dt>Last heard</dt><dd>${esc(n.age_display||age(n.age))}</dd><dt>Response history</dt><dd>${replies.length} of ${tests.length} answered</dd><dt>Power / Battery</dt><dd>${esc(n.power_display||power(m))} · ${esc(n.voltage_display||num(m.voltage,' V'))}</dd><dt>Reported uptime</dt><dd>${esc(n.uptime_display||num(m.uptimeSeconds,' s'))}</dd><dt>Telemetry observed</dt><dd>${telemetry?esc(stamp(telemetry.observed)):'No telemetry yet'}</dd></dl><p class="caption">Click "Inspect tests ↓" to view hop-by-hop forward/return route diagrams and SNR sparklines.</p><button id="inspect-node">Inspect tests ↓</button>`;
 $('inspect-node').onclick=()=>$('history').scrollIntoView({behavior:'smooth'});
}
function selectNode(id) {
  selectedNode = id;
  selectedTest = null;
  // A bookmarked node can be selected before the initial state request finishes.
  if (!state) return;
  renderNodes();
  renderHistory();
  drawMap();
}
function renderHistory(){const rows=testRows(), comparisons=state.comparisons.filter(c=>(!selectedNode||c.destination===selectedNode)&&($('session').value==='all'||c.label===$('session').value));
 $('history-scope').textContent=selectedNode?`${nodeName(selectedNode)} · ${selectedNode}`:'All destinations';
 if($('antenna-sessions')){const ant=state.antenna_comparisons||[];$('antenna-sessions').tBodies[0].innerHTML=ant.length?ant.map(a=>`<tr><td><strong>${esc(a.label)}</strong><small>${esc(a.started_at_display||stamp(a.started_at))}</small></td><td>${esc(a.responses_of_settled_display||(a.responses+' of '+a.settled))} ${a.settled?`(${esc(a.response_pct_display)})`:''}</td><td>${a.direct_responders} heard direct · ${a.multihop_responders} heard relayed</td><td>${esc(a.median_forward_snr_display||num(a.median_forward_snr_db,' dB'))} / ${esc(a.median_return_snr_display||num(a.median_return_snr_db,' dB'))}</td><td>${finite(a.median_snr_delta_vs_baseline_db)?(a.median_snr_delta_vs_baseline_db>=0?'+':'')+a.median_snr_delta_vs_baseline_db.toFixed(1)+' dB ('+a.common_targets_vs_baseline+' shared)':'Baseline'}</td><td>${a.passive_direct_rf_nodes_in_window} heard direct · ${a.passive_relayed_rf_nodes_in_window} heard relayed</td></tr>`).join(''):'<tr><td colspan="6" class="empty">No antenna sessions recorded yet.</td></tr>';}
 if($('radio-topology-summary')){const rs=state.per_radio_stats||[],tp=state.topology||{};$('radio-topology-summary').innerHTML=`<div class="health-values">${rs.map(r=>`<div><strong>${esc(r.label)} (${esc(r.radio_id)})</strong><span>Direct RF: ${r.unique_direct_rf_nodes} nodes (${r.direct_rf_observations} obs) · Relayed RF: ${r.unique_relayed_rf_nodes} nodes (${r.relayed_rf_observations} obs)</span><span>LoRa Hop-Unknown: ${r.lora_hop_unknown_observations} · MQTT-Assisted (excluded from RF): ${r.mqtt_assisted_observations} · Median RF SNR: ${num(r.median_rf_snr_db,' dB')}</span></div>`).join('')}<div><strong>Connection Hop Breakdown</strong><span>0-Hop Direct: ${tp.direct_0hop_count||0} · 1-Hop Relayed: ${tp.single_hop_relayed_count||0} · 2+ Hop Relayed: ${tp.multihop_relayed_count||0} · MQTT-Only: ${tp.mqtt_only_count||0}</span></div></div>`;}
 $('comparisons').tBodies[0].innerHTML=comparisons.length?comparisons.map(c=>`<tr><td><strong>${esc(c.label||'Unlabeled')}</strong><small>${esc(nodeName(c.destination))}</small></td><td>${esc(c.responses_of_settled_display||(c.responses+' of '+c.settled))} ${c.settled?`(${esc(c.response_pct_display)})`:''}</td><td>${c.pending}</td><td>${num(c.median_seconds,' s')}</td><td>${esc(c.median_min_forward_snr_display||num(c.median_min_forward_snr,' dB'))}</td><td>${num(c.median_forward_links)} / ${num(c.median_return_links)}</td></tr>`).join(''):'<tr><td colspan="6" class="empty">No recorded tests for this selection.</td></tr>';
 const body=$('tests').tBodies[0],scroll=body.closest('.table-scroll'),top=scroll.scrollTop;
 body.innerHTML=rows.length?rows.map(r=>`<tr class="${r.ident===selectedTest?'selected':''}"><td><button data-test="${esc(r.ident)}">${esc(r.requested_display||stamp(r.requested))}</button></td><td><strong>${esc(nodeName(r.destination))}</strong><small>${esc(r.label||'Unlabeled')}</small></td><td>${badge(r.state_display||r.state)}</td><td>${num(r.elapsed,' s')}</td><td>${r.forward?.hops??'—'} / ${r.back?.hops??'—'}</td><td>${esc(r.route_summary_display||r.transport)}</td></tr>`).join(''):'<tr><td colspan="6" class="empty">No recorded tests. Start tests deliberately from the terminal.</td></tr>';
 scroll.scrollTop=top;
 const chronological=[...rows].reverse().slice(-60);
 $('response-chart').innerHTML=chronological.length?chronological.map(r=>`<button class="${stateClass(r.state)}" data-test="${esc(r.ident)}" aria-label="${esc(nodeName(r.destination)+' · '+stamp(r.requested)+' · '+stateName(r.state))}" title="${esc(nodeName(r.destination)+' · '+stamp(r.requested)+' · '+stateName(r.state))}"></button>`).join(''):'<p class="caption">No tests in this selection.</p>';
 drawSignal(chronological);
 const selected=rows.find(r=>r.ident===selectedTest);
 if(selected)renderRoute(selected);else if(rows.length){selectedTest=rows[0].ident;renderRoute(rows[0]);}else{$('route-detail').innerHTML='<h3>No route selected</h3><p class="caption">Responses and raw diagnostic evidence will appear after a test is recorded.</p>';}
}
function drawSignal(rows){const chart=$('signal-chart');chart.replaceChildren();$('signal-caption').textContent='Select a destination to compare its minimum reported forward SNR over time.';
 if(!selectedNode){chart.append(svgElement('text',{x:30,y:85},'Select one destination for a meaningful comparison.'));return;}
 const points=rows.map((r,i)=>({r,i,values:r.forward?.snr_db.filter(finite)||[]})).map(p=>({...p,value:p.values.length?Math.min(...p.values):null})),valid=points.filter(p=>finite(p.value));
 if(!valid.length){chart.append(svgElement('text',{x:30,y:85},'No reported SNR measurements in this selection.'));return;}
 let lo=Math.min(...valid.map(p=>p.value)),hi=Math.max(...valid.map(p=>p.value));const low=lo===hi?lo-1:lo,high=lo===hi?hi+1:hi;
 const x=i=>45+i/Math.max(1,rows.length-1)*525,y=v=>125-(v-low)/(high-low)*100;
 [low,(low+high)/2,high].forEach(v=>{chart.append(svgElement('line',{x1:40,x2:580,y1:y(v),y2:y(v),class:'axis'}));chart.append(svgElement('text',{x:0,y:y(v)+4},`${Number(v.toFixed(1))}`));});
 let previous=null;points.forEach(p=>{if(!finite(p.value)){previous=null;return;}if(previous)chart.append(svgElement('line',{x1:x(previous.i),y1:y(previous.value),x2:x(p.i),y2:y(p.value),class:'signal'}));const dot=svgElement('circle',{cx:x(p.i),cy:y(p.value),r:4});dot.append(svgElement('title',{},`${stamp(p.r.requested)} · ${p.value} dB · ${p.r.label}`));chart.append(dot);previous=p;});
 chart.append(svgElement('text',{x:45,y:153},'Oldest'));chart.append(svgElement('text',{x:530,y:153},'Newest'));
 $('signal-caption').textContent=`Minimum reported forward SNR per test · ${lo} to ${hi} dB · relative scale, no quality thresholds. Missing measurements break the line; paths can differ.`;
}
function routeMarkup(route,title,back=false){if(!route||!route.reported)return `<div class="direction ${back?'return':''}"><h4>${title}</h4><p class="caption">Path not reported. Directness and intermediates remain unknown.</p></div>`;
 const vals=route.snr_db.filter(finite),lo=Math.min(...vals),hi=Math.max(...vals);
 let html=`<div class="direction ${back?'return':''}"><h4>${title} · ${route.hops} link${route.hops===1?'':'s'} · ${route.intermediates===0?'DIRECT REPORTED PATH':route.intermediates+' INTERMEDIATE(S)'}</h4>`;
 route.nodes.forEach((id,i)=>{if(i){const v=route.snr_db[i-1],width=finite(v)?(hi>lo?10+(v-lo)/(hi-lo)*55:30):0;html+=`<div class="route-link">↓ ${num(v,' dB')} ${finite(v)?`<svg width="70" height="5" aria-hidden="true"><rect width="${width}" height="4" fill="#55ded1" rx="2"/></svg>`:''}</div>`;}html+=`<div class="route-node"><span class="dot ${back?'gray':'cyan'}"></span><span>${esc(nodeName(id))}<small>${esc(id||'Unidentified intermediate')}</small></span></div>`;});
 if(route.warnings.length)html+=`<p class="warning">${esc(route.warnings.join('; '))}</p>`;
 html+=`<p class="caption">${vals.length?`Signal bars scale within this path (${lo}…${hi} dB).`:'No valid signal measurements.'} Unknown values are never assigned a quality rating.</p></div>`;return html;
}
function renderRoute(r){const same=$('route-detail').dataset.test===r.ident;$('route-detail').dataset.test=r.ident;const oldEvidence=$('raw-evidence'),open=same&&oldEvidence&&!oldEvidence.classList.contains('hidden'),raw=oldEvidence?.textContent;
 $('route-detail').innerHTML=`<div class="route-head"><div><span class="eyebrow">ROUTE INSPECTOR</span><h3>${esc(nodeName(r.source))} → ${esc(nodeName(r.destination))}</h3><span class="mono">${esc(r.source)} → ${esc(r.destination)}</span></div>${badge(r.state_display||r.state)}</div><div class="route-meta"><span>Request ${esc(r.requested_detail_display||stamp(r.requested))}</span><span>Response ${esc(r.response_time_detail_display||stamp(r.response_time))}</span><span>RTT ${num(r.elapsed,' s')}</span><span>Packet #${esc(r.packet_id??'unconfirmed')}</span><span>${r.ack_count} ACK event${r.ack_count===1?'':'s'}</span><span>${esc(r.route_summary_display||r.transport)}</span></div><div class="route-directions">${routeMarkup(r.forward,'FORWARD')}${routeMarkup(r.back,'RETURN',true)}</div><p class="caption">Reply reception at observer: RSSI ${esc(r.response_rssi_display||num(r.response_rssi,' dBm'))}, SNR ${esc(r.response_snr_display||num(r.response_snr,' dB'))}. ${esc(r.route_summary_display||'')}</p>${r.correlation_warning?`<p class="warning">${esc(r.correlation_warning)}</p>`:''}<button class="raw-button" id="show-evidence">${open?'Hide':'Inspect'} raw diagnostic evidence</button><pre id="raw-evidence" class="${open?'':'hidden'}"></pre>`;
 if(open)$('raw-evidence').textContent=raw;
 $('show-evidence').onclick=async()=>{const box=$('raw-evidence');if(!box.classList.contains('hidden')){box.classList.add('hidden');$('show-evidence').textContent='Inspect raw diagnostic evidence';return;}box.classList.remove('hidden');box.textContent='Loading allowlisted evidence…';$('show-evidence').textContent='Hide raw diagnostic evidence';try{const response=await fetch(`/api/evidence/${encodeURIComponent(r.ident)}`,{cache:'no-store'});if(!response.ok)throw Error();const evidence=await response.json();if(selectedTest===r.ident)box.textContent=JSON.stringify(evidence,null,2);}catch{box.textContent='Evidence unavailable. Retry after the connection returns.';}};
}
function selectTest(id){selectedTest=id;const r=state.history.find(r=>r.ident===id);if(!r)return;renderRoute(r);drawMap();$('route-detail').scrollIntoView({behavior:'smooth',block:'start'});}
function drawMap(){window.meshCoverage?.render();}
function download(format){const params=new URLSearchParams({identities:$('identities').checked,coordinates:$('coordinates').value});if($('session').value!=='all')params.set('session',$('session').value);const a=document.createElement('a');a.href=`/api/export.${format}?${params}`;a.download=`meshdeck-report.${format}`;document.body.append(a);a.click();a.remove();}
async function refresh(){clearTimeout(timer);try{const response=await fetch(`/api/state?window_minutes=${$('window').value}`,{cache:'no-store',headers:currentTag?{'If-None-Match':currentTag}:{}});if(response.status===304)return;if(!response.ok)throw new Error(response.status===403?'This device is not authorized for MeshDeck.':'The observatory is temporarily unavailable.');currentTag=response.headers.get('ETag')||'';const data=await response.json();state=data;const payload=JSON.stringify(data);if(payload!==lastPayload){const active=document.activeElement;const focusId=active?.id,focusNode=active?.dataset.node,focusTest=active?.dataset.test;lastPayload=payload;setOptions($('session'),[...new Set([...data.sessions.map(s=>s.label),...data.history.map(r=>r.label)])],'All sessions');renderOverview();renderNodes();renderHistory();drawMap();window.meshIntelligence?.refresh();const restore=focusId?$(focusId):focusNode?document.querySelector(`[data-node="${CSS.escape(focusNode)}"]`):focusTest?document.querySelector(`[data-test="${CSS.escape(focusTest)}"]`):null;restore?.focus({preventScroll:true});}}catch(error){$('notice').textContent=error.message+' Displayed data may be stale.';$('notice').classList.remove('hidden');$('connection').textContent='◌ Connection unavailable';$('connection').classList.add('offline');}finally{timer=setTimeout(refresh,document.hidden?30000:5000);}}
['search','status','sort','recent-only','max-hops','max-distance'].forEach(id=>$(id).addEventListener('input',()=>state&&renderNodes()));
$('window').onchange=()=>{currentTag='';refresh();};$('session').onchange=()=>{selectedTest=null;if(state){renderHistory();drawMap();}};
$('clear-node').onclick=()=>{selectedNode=null;selectedTest=null;$('node-detail').innerHTML='<h3>All destinations</h3><p class="caption">Select a node to explore its recorded observations.</p>';if(state){renderNodes();renderHistory();drawMap();}};
$('nodes').onclick=e=>{const b=e.target.closest('[data-node]');if(b)selectNode(b.dataset.node);};
['tests','response-chart'].forEach(id=>$(id).onclick=e=>{const b=e.target.closest('[data-test]');if(b)selectTest(b.dataset.test);});
$('json-export').onclick=()=>download('json');$('csv-export').onclick=()=>download('csv');
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});

window.addEventListener('resize',()=>{if(state)drawMap();});
refresh();


// Release 2 & 3: Hash router, size classes, Help/Export dialogs, and Overview renderer
const VIEW_TITLES = {overview:'Overview',map:'Map',nodes:'Nodes',network:'Network',tests:'Tests',power:'Power',readiness:'Readiness',planning:'Planning'};
const OLD_ANCHOR_MAP = {'#overview':'#/overview','#geography':'#/map','#explorer':'#/nodes','#reliability':'#/nodes','#history':'#/tests','#power':'#/power','#readiness':'#/readiness','#exports':'#/tests?export=1'};
let currentView = 'overview', lastRefreshEpoch = 0;
const scrollByView = new Map();

function updateSizeClass(){
  const w = window.innerWidth || 820;
  document.body.classList.toggle('phone', w < 600);
  document.body.classList.toggle('tablet', w >= 600 && w < 1100);
  document.body.classList.toggle('desktop', w >= 1100);
}
window.addEventListener('resize', updateSizeClass);
updateSizeClass();

function renderOverviewTilesAndRecent(){
  if(!state) return;
  if(state.station_pill_display && $('connection')){
    $('connection').textContent = state.station_pill_display;
  }
  if(state.station_row_display && $('station-row-summary')){
    $('station-row-summary').textContent = state.station_row_display;
  }
  if(Array.isArray(state.overview_tiles) && $('metrics')){
    $('metrics').innerHTML = state.overview_tiles.map(t => `<a class="metric metric-tile" id="${esc(t.id)}" href="${esc(t.href)}"><span>${esc(t.label)}</span><strong>${esc(t.value)}</strong><p>${esc(t.qualifier||'')}</p></a>`).join('');
  }
  if($('recent-list')){
    const evs = state.recent_events || [];
    $('recent-list').innerHTML = evs.length ? evs.map(e => `<a class="recent-row" href="${esc(e.href||'#/overview')}"><span class="recent-time">${esc(e.time_display||'')}</span><span>${esc(e.text||'')}</span></a>`).join('') : '<p class="caption">No recent activity in this window.</p>';
  }
}

async function loadNetworkAndPlanningPanes(){
  try {
    if(currentView === 'network'){
      const incGw = $('net-include-gw')?.checked ? 'true' : 'false';
      const [lkRes, gwRes, stRes] = await Promise.all([
        fetch(`/api/links?days=7&include_gateway_reports=${incGw}`, {cache:'no-store'}),
        fetch('/api/gateways?days=7', {cache:'no-store'}),
        fetch('/api/stations', {cache:'no-store'})
      ]);
      if(lkRes.ok && $('net-links-content')){
        const d = await lkRes.json();
        const lks = d.links || [], crit = d.critical_nodes || [];
        const critHtml = crit.length ? `<p class="caption"><strong>Critical bridges:</strong> ${crit.map(c => `${esc(nodeName(c.node))} (${c.dependent_count} dependent)`).join(' · ')}</p>` : '';
        $('net-links-content').innerHTML = critHtml + (lks.length ? `<div class="table-scroll"><table><thead><tr><th>Link</th><th>Direction</th><th>Median signal</th><th>Sightings</th><th>Sources</th></tr></thead><tbody>${lks.map(l => `<tr><td><strong>${esc(nodeName(l.node_a))} ↔ ${esc(nodeName(l.node_b))}</strong></td><td>${esc(l.directionality)}</td><td>${l.median_snr_db!=null?l.median_snr_db.toFixed(1)+' dB':'—'}</td><td>${l.occasion_count}</td><td>${esc((l.sources||[]).join(', '))}</td></tr>`).join('')}</tbody></table></div>` : '<p class="caption">No observed links in this window.</p>');
      }
      if(gwRes.ok && stRes.ok && $('net-gateways-content')){
        const gw = await gwRes.json(), st = await stRes.json();
        const stRows = st.stations || [], gwRows = gw.gateways || [];
        $('net-gateways-content').innerHTML = `<h4>Listening posts (${stRows.length})</h4>` + (stRows.length ? `<ul>${stRows.map(x => `<li><strong>${esc(x.label)}</strong> (${esc(x.role)}) · ${x.observation_count} observations · ${x.link_count} links</li>`).join('')}</ul>` : '<p class="caption">No secondary listening posts imported yet.</p>') + `<h4>MQTT gateways (${gwRows.length})</h4>` + (gwRows.length ? `<ul>${gwRows.map(g => `<li><strong>${esc(nodeName(g.gateway_id))}</strong> · ${g.packet_count} envelopes · ${g.direct_link_count} direct / ${g.relay_link_count} relay links (${esc(g.evidence_label)})</li>`).join('')}</ul>` : '<p class="caption">No MQTT gateways observed in this window.</p>');
      }
    }
    if(currentView === 'planning'){
      const [sRes, gRes, cRes] = await Promise.all([
        fetch('/api/sites', {cache:'no-store'}),
        fetch('/api/gaps', {cache:'no-store'}),
        fetch('/api/census?days=30', {cache:'no-store'})
      ]);
      if(sRes.ok && $('planning-sites-content')){
        const sd = await sRes.json(), sites = sd.sites || [];
        const addCmd = "meshdeck sites add ridge-1 38.2200 -84.5450 --height 10 --status idea --notes 'Candidate site'";
        let sHtml = `<div class="toolbar" style="justify-content:space-between"><span class="caption">Sites are edited from the terminal (read-only here).</span><button type="button" data-copy-site="${esc(addCmd)}">Copy add command</button></div>`;
        if(sites.length){
          sHtml += `<div class="power-cards">${sites.map(s => `<label class="card"><input type="checkbox" class="whatif-check" value="${esc(s.name)}"> <strong>${esc(s.name)}</strong> <span class="state ${s.status==='installed'?'good':s.status==='rejected'?'bad':'warn'}">${esc(s.status)}</span><p class="caption">Height: ${s.height_m} m · ${esc(s.notes||'No notes')}</p></label>`).join('')}</div><div id="whatif-result" class="card"><p class="caption">Select one or more candidate sites above to simulate unlocked nodes.</p></div>`;
        } else {
          sHtml += '<p class="caption">No candidate repeater sites saved yet.</p>';
        }
        $('planning-sites-content').innerHTML = sHtml;
        $('planning-sites-content').querySelectorAll('[data-copy-site]').forEach(btn => {
          btn.onclick = async () => { try { await navigator.clipboard.writeText(btn.dataset.copySite); btn.textContent = 'Copied'; setTimeout(()=>{btn.textContent='Copy add command';},2000); } catch {} };
        });
        $('planning-sites-content').querySelectorAll('.whatif-check').forEach(chk => {
          chk.onchange = async () => {
            const picked = [...$('planning-sites-content').querySelectorAll('.whatif-check:checked')].map(c=>c.value);
            const wBox = $('whatif-result');
            if(!picked.length){ wBox.innerHTML = '<p class="caption">Select one or more candidate sites above to simulate unlocked nodes.</p>'; return; }
            wBox.innerHTML = '<p class="caption">Simulating terrain line-of-sight…</p>';
            try {
              const wr = await fetch(`/api/sites/what-if?names=${encodeURIComponent(picked.join(','))}`, {cache:'no-store'});
              if(!wr.ok) throw Error();
              const wd = await wr.json();
              wBox.innerHTML = `<h4>What-if simulation (${picked.map(esc).join(' + ')})</h4><p><strong>Measured nodes with clear/marginal sightline:</strong> ${wd.measured_unlocked_count||0} · <strong>Frontier reached:</strong> ${(wd.clear_frontier_nodes||[]).length} · <strong>Critical bridges bypassed:</strong> ${(wd.critical_bypass_nodes||[]).length}</p><p class="caption"><strong>Gateway-reported (unverified) nodes:</strong> ${wd.gateway_reported_unlocked_count||0}</p>`;
            } catch { wBox.innerHTML = '<p class="caption">What-if evaluation unavailable.</p>'; }
          };
        });
      }
      if(gRes.ok && $('planning-gaps-content')){
        const gd = await gRes.json(), gaps = gd.gaps || [];
        $('planning-gaps-content').innerHTML = gaps.length ? `<div class="needs-you-list">${gaps.map(g => `<article class="needs-you-card"><div class="needs-you-main"><span class="needs-you-sym ${g.confirmed?'warn':'dim'}">${g.confirmed?'▲':'?'}</span><div class="needs-you-text"><strong>${esc(g.gap_id)} · ${esc(g.evidence_label)}</strong><span>${g.crossing_count} crossing(s) across ${g.survey_window_count} survey(s) · ${g.total_duration_s}s total</span></div></div></article>`).join('')}</div>` : '<p class="caption">No coverage gaps recorded across drive surveys yet.</p>';
      }
      if(cRes.ok && $('planning-census-content')){
        const cd = await cRes.json();
        const total = Math.max(1, cd.active_node_count || 1);
        const mkBars = obj => {
          const entries = Object.entries(obj || {});
          if(!entries.length) return '<p class="caption">None recorded.</p>';
          return `<div class="census-bars">${entries.map(([k,v]) => `<div class="census-bar-row"><span>${esc(k.replaceAll('_',' '))}</span><div class="census-bar-track"><div class="census-bar-fill" style="width:${Math.min(100,Math.round(100*v/total))}%"></div></div><strong>${v}</strong></div>`).join('')}</div>`;
        };
        const wpc = cd.well_placed_clients || [];
        const flt = cd.fleet_firmware_audit || [];
        $('planning-census-content').innerHTML = `<p><strong>Active nodes in last 30 days:</strong> ${cd.active_node_count||0}</p><h4>By role</h4>${mkBars(cd.by_role)}<h4>By how known</h4>${mkBars(cd.by_evidence_source)}<h4>By hardware</h4>${mkBars(cd.by_hardware)}<h4>By firmware</h4>${mkBars(cd.by_firmware)}<h4>Well-placed client nodes</h4>` + (wpc.length ? `<ul>${wpc.map(w => `<li><strong>${esc(w.name)}</strong> · ${w.measured_link_count} measured links · median SNR ${w.median_snr_db!=null?w.median_snr_db.toFixed(1)+' dB':'—'}${w.note?' · note: '+esc(w.note):''}</li>`).join('')}</ul>` : '<p class="caption">No client nodes with multiple measured links yet.</p>') + `<h4>Fleet firmware status</h4>` + (flt.length ? `<ul>${flt.map(f => `<li><strong>${esc(f.name)}</strong> · firmware ${esc(f.firmware_version||'unknown')} ${f.outdated?'<span class="state warn">▲ outdated</span>':'<span class="state good">✓ current</span>'}</li>`).join('')}</ul>` : '<p class="caption">No fleet nodes configured.</p>');
      }
    }
  } catch {}
}

function applyRouteFromHash(){
  const raw = window.location.hash || '#/overview';
  if(OLD_ANCHOR_MAP[raw]){
    window.history.replaceState(null, '', OLD_ANCHOR_MAP[raw]);
  }
  const h = (OLD_ANCHOR_MAP[raw] || raw).replace(/^#\/?/, '');
  const [pathPart, queryPart] = h.split('?');
  const parts = pathPart.split('/').filter(Boolean);
  let view = parts[0] || 'overview';
  const sub = parts[1] || '';
  if(!VIEW_TITLES[view]) view = 'overview';

  scrollByView.set(currentView, window.scrollY || 0);
  const changed = view !== currentView;
  currentView = view;
  document.body.classList.remove('nav-open');
  $('more-sheet')?.classList.add('hidden');

  document.querySelectorAll('main > section.view').forEach(sec => {
    sec.classList.toggle('hidden', sec.dataset.view !== view);
  });
  document.querySelectorAll('[data-nav]').forEach(a => {
    a.classList.toggle('active', a.dataset.nav === view);
  });
  if($('view-title')) $('view-title').textContent = VIEW_TITLES[view] || 'Overview';
  if($('open-export-btn')) $('open-export-btn').classList.toggle('hidden', !['tests','power'].includes(view));
  if($('window-wrap')) $('window-wrap').classList.toggle('hidden', !['overview','nodes'].includes(view));

  if(view === 'nodes' && sub.startsWith('!')){
    selectNode(sub);
  }
  if(view === 'network'){
    const activeSub = ['links','reach','hours','stations'].includes(sub) ? sub : 'links';
    document.querySelectorAll('[data-subtab]').forEach(t => t.classList.toggle('active', t.dataset.subtab === activeSub));
    document.querySelectorAll('[data-subpane]').forEach(p => p.classList.toggle('hidden', p.dataset.subpane !== activeSub));
    loadNetworkAndPlanningPanes();
  }
  if(view === 'tests'){
    const activeT = sub === 'testers' ? 'testers' : 'routes';
    document.querySelectorAll('[data-testtab]').forEach(t => t.classList.toggle('active', t.dataset.testtab === activeT));
    $('tests-routes-pane')?.classList.toggle('hidden', activeT !== 'routes');
    $('tests-testers-pane')?.classList.toggle('hidden', activeT !== 'testers');
  }
  if(view === 'planning'){
    const activeP = ['sites','gaps','census'].includes(sub) ? sub : 'sites';
    document.querySelectorAll('[data-plantab]').forEach(t => t.classList.toggle('active', t.dataset.plantab === activeP));
    $('plan-sites-pane')?.classList.toggle('hidden', activeP !== 'sites');
    $('plan-gaps-pane')?.classList.toggle('hidden', activeP !== 'gaps');
    $('plan-census-pane')?.classList.toggle('hidden', activeP !== 'census');
    loadNetworkAndPlanningPanes();
  }
  if(queryPart && queryPart.includes('export=1')){
    $('exports')?.classList.remove('hidden');
  }
  if(view === 'map'){
    setTimeout(() => drawMap(), 50);
  }
  if(changed) window.scrollTo(0, 0);
}
window.addEventListener('hashchange', applyRouteFromHash);
if($('nav-toggle')) $('nav-toggle').onclick = () => {
  const open = document.body.classList.toggle('nav-open');
  $('nav-toggle').setAttribute('aria-expanded', String(open));
};
if($('more-nav-btn')) $('more-nav-btn').onclick = () => {
  const sh = $('more-sheet');
  const hidden = sh.classList.toggle('hidden');
  $('more-nav-btn').setAttribute('aria-expanded', String(!hidden));
};
if($('help-btn')) $('help-btn').onclick = () => $('help-panel')?.classList.remove('hidden');
if($('close-help-btn')) $('close-help-btn').onclick = () => $('help-panel')?.classList.add('hidden');
if($('open-export-btn')) $('open-export-btn').onclick = () => $('exports')?.classList.remove('hidden');
if($('close-export-btn')) $('close-export-btn').onclick = () => $('exports')?.classList.add('hidden');
if($('net-include-gw')) $('net-include-gw').onchange = loadNetworkAndPlanningPanes;
document.addEventListener('keydown', e => {
  if(e.key === 'Escape'){
    $('help-panel')?.classList.add('hidden');
    $('exports')?.classList.add('hidden');
    $('more-sheet')?.classList.add('hidden');
    document.body.classList.remove('nav-open');
  }
});
setInterval(() => {
  if(lastRefreshEpoch > 0 && $('updated')){
    $('updated').classList.toggle('stale', (Date.now()/1000 - lastRefreshEpoch) > 120);
  }
}, 10000);
applyRouteFromHash();


// Releases 4, 5 & 6: Nodes 7d/All/Reliability chips, column sorting, Census default detail, session-grouped tests, and Planning what-if/bars
let nodes7dOnly = true, showReliabilityCol = false, sortAsc = true, cachedCensus = null;

function renderDefaultNodeDetailCensus(){
  const box = $('node-detail');
  if(!box || selectedNode) return;
  if(!cachedCensus){
    fetch('/api/census?days=30',{cache:'no-store'}).then(r=>r.ok?r.json():null).then(d=>{if(d){cachedCensus=d;if(!selectedNode)renderDefaultNodeDetailCensus();}}).catch(()=>{});
    box.innerHTML = '<h3>Mesh summary (30 days)</h3><p class="caption">Loading census summary…</p>';
    return;
  }
  const roles = Object.entries(cachedCensus.by_role||{}).map(([k,v])=>`<div><dt>${esc(k)}</dt><dd><strong>${v}</strong></dd></div>`).join('');
  const srcs = Object.entries(cachedCensus.by_evidence_source||{}).map(([k,v])=>`<div><dt>${esc(k.replaceAll('_',' '))}</dt><dd><strong>${v}</strong></dd></div>`).join('');
  const wpc = (cachedCensus.well_placed_clients||[]).slice(0,5).map(w=>`<li><button type="button" data-node="${esc(w.node)}"><strong>${esc(w.name)}</strong></button> · ${w.measured_link_count} links (${w.median_snr_db!=null?w.median_snr_db.toFixed(1)+' dB':'—'})</li>`).join('');
  box.classList.remove('slide-open');
  box.innerHTML = `<span class="eyebrow">MESH CENSUS · ${cachedCensus.active_node_count||0} ACTIVE NODES (30D)</span><h3>Select any node to inspect</h3><h4>By role</h4><dl class="readiness-grid">${roles}</dl><h4>By how known</h4><dl class="readiness-grid">${srcs}</dl><h4>Well-placed client nodes</h4>${wpc?`<ul>${wpc}</ul>`:'<p class="caption">None recorded yet.</p>'}`;
  box.querySelectorAll('[data-node]').forEach(b=>{b.onclick=()=>selectNode(b.dataset.node);});
}

// Override filteredNodes and renderNodes for Release 5 rules
filteredNodes = function(){
  if(!state) return [];
  const needle = ($('search')?.value||'').trim().toLowerCase();
  const status = $('status')?.value || 'all';
  const howHeard = $('how-heard-filter')?.value || 'all';
  const key = $('sort')?.value || 'answered_recent';
  const maxH = $('max-hops')?.value ? Number($('max-hops').value) : null;
  const maxMi = $('max-distance')?.value ? Number($('max-distance').value) : null;
  const cutoff7d = 7 * 86400;
  const rows = state.nodes.filter(n => {
    if(nodes7dOnly && !needle && !n.local){
      const heard7d = finite(n.age) && n.age <= cutoff7d;
      const tested = n.state && n.state !== 'Known';
      if(!heard7d && !tested) return false;
    }
    const hay = [n.name, n.display_name, n.short_name, n.id, n.hardware, n.role].filter(Boolean).join(' ').toLowerCase();
    if(needle && hay.indexOf(needle) === -1) return false;
    if(status !== 'all' && n.state !== status) return false;
    if(howHeard !== 'all' && (n.reception_display||'') !== howHeard) return false;
    if($('recent-only')?.checked && !n.recent && !n.local) return false;
    if(maxH !== null && (!finite(n.hops) || n.hops > maxH)) return false;
    if(maxMi !== null && (!finite(n.distance) || (n.distance * 0.621371) > maxMi)) return false;
    return true;
  });
  rows.sort((a,b) => {
    if(key === 'answered_recent'){
      const aAns = ['responded','late-response'].includes(a.state) ? 0 : (a.local ? -1 : 1);
      const bAns = ['responded','late-response'].includes(b.state) ? 0 : (b.local ? -1 : 1);
      if(aAns !== bAns) return aAns - bAns;
      return (a.age ?? Infinity) - (b.age ?? Infinity);
    }
    if(['name','state','reception'].includes(key)){
      const av = String(a[key === 'name' ? 'display_name' : (key === 'reception' ? 'reception_display' : 'state_display')] || a[key] || '');
      const bv = String(b[key === 'name' ? 'display_name' : (key === 'reception' ? 'reception_display' : 'state_display')] || b[key] || '');
      return sortAsc ? av.localeCompare(bv) : bv.localeCompare(av);
    }
    const av = a[key] ?? Infinity, bv = b[key] ?? Infinity;
    return sortAsc ? (av - bv) : (bv - av);
  });
  return rows;
};

renderNodes = function(){
  if(!state) return;
  const rows = filteredNodes();
  if($('node-count')) $('node-count').textContent = `${rows.length} of ${state.nodes.length}`;
  const healthMap = new Map(((window.meshIntelligence?.report?.health)||[]).map(h=>[h.node,h]));
  document.querySelectorAll('#nodes .col-reliability').forEach(el=>el.classList.toggle('hidden',!showReliabilityCol));
  const body = $('nodes').tBodies[0];
  body.innerHTML = rows.length ? rows.map(n => {
    const h = healthMap.get(n.id);
    const relCell = showReliabilityCol ? `<td class="col-reliability">${h ? `${esc(h.state_display||h.state)} (${esc(h.responses_of_settled_display||'')})` : '—'}</td>` : '<td class="col-reliability hidden"></td>';
    const arrTone = n.arrival?.tone || 'dim';
    const arrSym = n.arrival?.symbol || '?';
    return `<tr class="${n.id===selectedNode?'selected':''}"><td><button type="button" data-node="${esc(n.id)}"><strong>${esc(n.display_name||n.name)}${n.local?' ●':''}</strong>${(!n.name||n.name===n.id)?`<small>${esc(n.id)}</small>`:''}</button></td><td>${esc(n.age_display||age(n.age))}</td><td class="col-tablet col-desktop"><span class="state ${esc(arrTone)}">${esc(arrSym)} ${esc(n.reception_display||n.reception)}</span></td><td class="col-tablet col-desktop">${esc(n.distance_display||'—')}</td><td class="col-tablet col-desktop">${badge(n.state_display||n.state)}</td><td class="col-desktop">${n.hops??'—'}</td><td class="col-desktop">${esc(n.snr_display||'—')}</td><td class="col-desktop">${esc(n.power_display||'—')}</td>${relCell}</tr>`;
  }).join('') : '<tr><td colspan="9" class="empty">No nodes match these filters.</td></tr>';
  if(selectedNode) renderNodeDetail(); else renderDefaultNodeDetailCensus();
};

const _origRenderNodeDetail = renderNodeDetail;
renderNodeDetail = function(){
  const n = state?.nodes?.find(x => x.id === selectedNode);
  if(!n){ renderDefaultNodeDetailCensus(); return; }
  _origRenderNodeDetail();
  const box = $('node-detail');
  if(!box) return;
  if(!document.body.classList.contains('desktop')) box.classList.add('slide-open');
  const backBtn = document.createElement('button');
  backBtn.type = 'button';
  backBtn.textContent = '← Back to nodes';
  backBtn.style.marginBottom = '12px';
  backBtn.onclick = () => { selectedNode = null; box.classList.remove('slide-open'); renderNodes(); };
  box.prepend(backBtn);
  const tests = state.history.filter(r => r.destination === n.id).slice(0, 5);
  if(tests.length){
    const tList = document.createElement('div');
    tList.innerHTML = `<h4>Last ${tests.length} route test${tests.length===1?'':'s'}</h4><ul>${tests.map(t => `<li><a href="#/tests" data-jump-test="${esc(t.ident)}">${esc(t.requested_display||stamp(t.requested))} · ${esc(t.state_display||t.state)} (${t.forward?.hops??'?'}→/${t.back?.hops??'?'}← hops)</a></li>`).join('')}</ul>`;
    tList.querySelectorAll('[data-jump-test]').forEach(a => { a.onclick = () => { selectedTest = a.dataset.jumpTest; }; });
    box.append(tList);
  }
};

// Release 6: Conditional signal chart & session-grouped route tests
const _origDrawSignal = drawSignal;
drawSignal = function(rows){
  const chart = $('signal-chart');
  if(!selectedNode){
    if(chart) chart.classList.add('hidden');
    if($('signal-caption')) $('signal-caption').textContent = 'Pick a destination below to plot its forward signal trend over time.';
    return;
  }
  if(chart) chart.classList.remove('hidden');
  _origDrawSignal(rows);
};

const _origRenderHistory = renderHistory;
renderHistory = function(){
  _origRenderHistory();
  if(!state) return;
  const s = state.summary || {};
  if($('response-count-tag')) $('response-count-tag').textContent = s.responses_of_tests_display || `${s.responses||0} of ${s.tests||0} answered`;
  // Group route tests under session headers so session name prints once
  const rows = testRows();
  const body = $('tests')?.tBodies?.[0];
  if(body && rows.length){
    let lastSession = null, html = '';
    for(const r of rows){
      const sess = r.label || 'Unlabeled session';
      if(sess !== lastSession){
        lastSession = sess;
        html += `<tr class="session-group-row"><td colspan="6">Session: ${esc(sess)}</td></tr>`;
      }
      const sym = r.test?.symbol || '?';
      html += `<tr class="${r.ident===selectedTest?'selected':''}"><td><button type="button" data-test="${esc(r.ident)}">${esc(r.requested_display||stamp(r.requested))}</button></td><td><strong>${esc(nodeName(r.destination))}</strong></td><td><span class="state ${esc(r.test?.tone||stateClass(r.state))}">${esc(sym)} ${esc(r.state_display||r.state)}</span></td><td>${num(r.elapsed,' s')}</td><td>${r.forward?.hops??'—'} / ${r.back?.hops??'—'}</td><td>${esc(r.route_summary_display||r.transport)}</td></tr>`;
    }
    body.innerHTML = html;
  }
  // Add progress bar to comparisons
  const compBody = $('comparisons')?.tBodies?.[0];
  const comparisons = state.comparisons.filter(c=>(!selectedNode||c.destination===selectedNode)&&($('session').value==='all'||c.label===$('session').value));
  if(compBody && comparisons.length){
    compBody.innerHTML = comparisons.map(c => {
      const pct = Math.round((c.response_fraction||0)*100);
      return `<tr><td><strong>${esc(c.label||'Unlabeled')}</strong><small>${esc(nodeName(c.destination))}</small></td><td><span class="frac-bar"><span style="width:${pct}%"></span></span>${esc(c.responses_of_settled_display||(c.responses+' of '+c.settled))} (${esc(c.response_pct_display)})</td><td class="col-desktop">${c.pending}</td><td class="col-desktop">${num(c.median_seconds,' s')}</td><td>${esc(c.median_min_forward_snr_display||num(c.median_min_forward_snr,' dB'))}</td><td class="col-desktop">${num(c.median_forward_links)} / ${num(c.median_return_links)}</td></tr>`;
    }).join('');
  }
};

// Wire Nodes chips, Filters drawer, and column sorting
if($('nodes-chip-7d')) $('nodes-chip-7d').onclick = () => {
  nodes7dOnly = true;
  $('nodes-chip-7d').classList.add('active'); $('nodes-chip-7d').setAttribute('aria-pressed','true');
  $('nodes-chip-all')?.classList.remove('active'); $('nodes-chip-all')?.setAttribute('aria-pressed','false');
  renderNodes();
};
if($('nodes-chip-all')) $('nodes-chip-all').onclick = () => {
  nodes7dOnly = false;
  $('nodes-chip-all').classList.add('active'); $('nodes-chip-all').setAttribute('aria-pressed','true');
  $('nodes-chip-7d')?.classList.remove('active'); $('nodes-chip-7d')?.setAttribute('aria-pressed','false');
  renderNodes();
};
if($('nodes-chip-reliability')) $('nodes-chip-reliability').onclick = () => {
  showReliabilityCol = !showReliabilityCol;
  $('nodes-chip-reliability').classList.toggle('active', showReliabilityCol);
  $('nodes-chip-reliability').setAttribute('aria-pressed', String(showReliabilityCol));
  renderNodes();
};
if($('nodes-filters-btn')) $('nodes-filters-btn').onclick = () => {
  const dr = $('nodes-filters-drawer');
  const open = !dr.classList.toggle('hidden');
  $('nodes-filters-btn').setAttribute('aria-expanded', String(open));
};
if($('how-heard-filter')) $('how-heard-filter').onchange = () => state && renderNodes();
document.querySelectorAll('#nodes th[data-sort]').forEach(th => {
  th.onclick = () => {
    const k = th.dataset.sort;
    if($('sort').value === k) sortAsc = !sortAsc; else { $('sort').value = k; sortAsc = true; }
    renderNodes();
  };
});
if ('serviceWorker' in navigator) { navigator.serviceWorker.register('/sw.js').catch(() => {}); }
let activeDossierNode = null, latestDossierData = null;
async function runMeshAction(operation, args, statusEl) {
  if (statusEl) { statusEl.textContent = 'Sending command to ser3d daemon…'; statusEl.className = 'caption'; }
  try {
    const r = await fetch('/api/action', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({operation, args})});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.detail || 'Command failed');
    if (statusEl) { statusEl.textContent = '✓ Command accepted by ser3d (' + operation + ')'; statusEl.className = 'caption state good'; }
    setTimeout(() => { currentTag = ''; refresh(); if (selectedNode) loadNodeDossier(selectedNode); }, 1200);
  } catch (err) {
    if (statusEl) { statusEl.textContent = '✕ ' + (err.message || 'Action failed'); statusEl.className = 'caption state bad'; }
  }
}
async function loadNodeDossier(nodeId) {
  activeDossierNode = nodeId;
  const container = document.getElementById('deep-dossier-box');
  if (!container) return;
  container.innerHTML = '<p class="caption">Loading full packet dossier & session timeline from ser3d…</p>';
  try {
    const r = await fetch('/api/node-dossier?node=' + encodeURIComponent(nodeId) + '&limit=80', {cache: 'no-store'});
    if (!r.ok) throw new Error('Dossier request failed');
    const d = await r.json();
    if (activeDossierNode !== nodeId) return;
    latestDossierData = d;
    const fmtTs = ts => ts ? new Date(ts * 1000).toLocaleString() : 'Never';
    const fmtDur = s => s < 60 ? (s + 's') : s < 3600 ? (Math.round(s/60) + 'm') : ((s/3600).toFixed(1) + 'h');
    const sessRows = (d.sessions || []).map((s, idx) =>
      '<tr><td>#' + (d.sessions.length - idx) + '</td><td>' + esc(fmtTs(s.start)) + '</td><td>' + esc(fmtTs(s.end)) + '</td><td>' + esc(fmtDur(s.duration_seconds)) + '</td><td><strong>' + s.packet_count + '</strong></td></tr>'
    ).join('') || '<tr><td colspan="5" class="empty">No recorded sessions.</td></tr>';
    const pktRows = (d.packets || []).slice(0, 40).map(p =>
      '<tr><td>' + esc(fmtTs(p.observed)) + '</td><td><span class="tag">' + esc(p.kind) + '</span></td><td class="mono">' + esc(p.id ?? '—') + '</td><td>' + (p.hop_start ?? '—') + ' → ' + (p.hop_limit ?? '—') + ' (' + (p.hops_used ?? '?') + 'h)</td><td class="mono">' + (p.relay_node ?? '—') + (p.relay_resolved ? ' (' + esc(p.relay_resolved) + ')' : '') + '</td><td>' + (p.rx_snr != null ? p.rx_snr + ' dB' : '—') + ' / ' + (p.rx_rssi != null ? p.rx_rssi + ' dBm' : '—') + '</td><td>' + (p.via_mqtt ? 'MQTT' : 'LoRa RF') + '</td></tr>'
    ).join('') || '<tr><td colspan="7" class="empty">No raw packet observations stored for this node.</td></tr>';
    const msgRows = (d.messages || []).slice(0, 10).map(m =>
      '<li><strong>' + esc(fmtTs(m.time)) + '</strong> [' + esc(m.direction) + '/' + esc(m.status) + '] <span class="mono">' + esc(m.sender) + ' → ' + esc(m.target) + '</span>: <em>' + esc(m.text) + '</em></li>'
    ).join('');
    const qRows = (d.queued_messages || []).filter(q => q.status === 'queued').map(q =>
      '<li>Queued wake-up message: <em>' + esc(q.text) + '</em> (' + esc(q.wait_reason || 'waiting for RF packet') + ')</li>'
    ).join('');
    container.innerHTML =
      '<div style="margin-top:16px;border-top:1px solid rgba(255,255,255,0.1);padding-top:14px">' +
      '<span class="eyebrow">ACTIVE COCKPIT CONTROLS (SER3D)</span>' +
      '<div class="button-row" style="margin:8px 0;flex-wrap:wrap;gap:6px">' +
      '<button type="button" id="act-trace-btn" class="primary">⌖ Traceroute Now</button>' +
      '<button type="button" id="act-telem-btn">☀ Poll Telemetry</button>' +
      '<button type="button" id="act-ninfo-btn">◎ Request NodeInfo</button>' +
      '</div>' +
      '<div style="display:flex;gap:6px;margin:8px 0;flex-wrap:wrap">' +
      '<input type="text" id="act-msg-input" placeholder="Message or wake-up trap text (under 190 chars)…" maxlength="190" style="flex:1;min-width:180px">' +
      '<button type="button" id="act-queue-btn" title="Auto-send the split-second ser3d hears this node on RF">⏳ Queue When Heard</button>' +
      '<button type="button" id="act-send-btn" title="Transmit immediately over RF">➤ Send Now</button>' +
      '</div><p id="act-status-msg" class="caption"></p>' +
      (qRows ? '<ul style="margin:6px 0">' + qRows + '</ul>' : '') +
      '</div>' +
      '<div style="margin-top:14px;border-top:1px solid rgba(255,255,255,0.1);padding-top:14px">' +
      '<span class="eyebrow">SCANNER & HARDWARE CORRELATION (DD-POCKET)</span><dl>' +
      '<dt>Hardware / Role</dt><dd><strong>' + esc(d.hardware) + '</strong> · ' + esc(d.role) + '</dd>' +
      '<dt>Total observations</dt><dd><strong>' + d.total_observations + '</strong> packets (Relayed others: ' + d.packets_relayed_by_node + ')</dd>' +
      '<dt>First / Last heard</dt><dd>' + esc(fmtTs(d.first_heard)) + ' → ' + esc(fmtTs(d.last_heard)) + '</dd>' +
      '<dt>Wi-Fi / Base MAC tail</dt><dd class="mono">' + esc(d.mac_suffix_hint) + ' (Relay byte: ' + d.relay_low_byte_dec + ' / ' + esc(d.relay_low_byte_hex) + ')</dd>' +
      '<dt>ESP32 BLE MAC tail hint</dt><dd class="mono">' + esc(d.esp32_ble_suffix_hint) + '</dd>' +
      '<dt>Meshtastic BLE UUID</dt><dd class="mono" style="font-size:11px">' + esc(d.meshtastic_ble_service_uuid) + '</dd>' +
      '</dl></div>' +
      (msgRows ? '<div style="margin-top:14px"><h4>Recorded Text Messages (' + d.messages.length + ')</h4><ul>' + msgRows + '</ul></div>' : '') +
      '<div style="margin-top:14px"><h4>Power-On Sessions (' + d.sessions.length + ' distinct sessions)</h4>' +
      '<div class="table-scroll" style="max-height:180px"><table style="font-size:12px"><thead><tr><th>#</th><th>Start</th><th>End</th><th>Duration</th><th>Packets</th></tr></thead><tbody>' + sessRows + '</tbody></table></div></div>' +
      '<div style="margin-top:14px"><div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px"><h4 style="margin:0">Raw Packet Inspector (Last ' + Math.min(40, (d.packets||[]).length) + ' of ' + d.total_observations + ')</h4><button type="button" id="copy-raw-pkts-btn" style="font-size:12px;padding:4px 8px">📋 Copy Raw Fields JSON</button></div>' +
      '<div class="table-scroll" style="max-height:260px"><table style="font-size:12px"><thead><tr><th>Time</th><th>Kind</th><th>Packet ID</th><th>Hops</th><th>Relay</th><th>SNR / RSSI</th><th>Via</th></tr></thead><tbody>' + pktRows + '</tbody></table></div></div>';
    const stEl = document.getElementById('act-status-msg');
    document.getElementById('act-trace-btn').onclick = () => runMeshAction('traceroute', {to: nodeId, hops: 4, label: 'Mobile App Trace'}, stEl);
    document.getElementById('act-telem-btn').onclick = () => runMeshAction('telemetry', {to: nodeId, kind: 'device_metrics'}, stEl);
    document.getElementById('act-ninfo-btn').onclick = () => runMeshAction('request_nodeinfo', {to: nodeId, hops: 3}, stEl);
    document.getElementById('act-queue-btn').onclick = () => {
      const txt = (document.getElementById('act-msg-input')?.value || '').trim();
      if (!txt) { stEl.textContent = 'Enter a message first.'; return; }
      runMeshAction('queue_send', {to: nodeId, text: txt, channel: 0, expires_hours: 168, rf_only: true}, stEl);
    };
    document.getElementById('act-send-btn').onclick = () => {
      const txt = (document.getElementById('act-msg-input')?.value || '').trim();
      if (!txt) { stEl.textContent = 'Enter a message first.'; return; }
      runMeshAction('send', {to: nodeId, text: txt, channel: 0}, stEl);
    };
    document.getElementById('copy-raw-pkts-btn').onclick = () => {
      const clean = (d.packets || []).map(p => ({
        from: p.from, to: p.to, id: p.id, hop_start: p.hop_start, hop_limit: p.hop_limit,
        relay_node: p.relay_node, rx_rssi: p.rx_rssi, rx_snr: p.rx_snr, rx_time: p.rx_time, via_mqtt: p.via_mqtt
      }));
      navigator.clipboard?.writeText(JSON.stringify(clean, null, 2));
      document.getElementById('copy-raw-pkts-btn').textContent = '✓ Copied!';
    };
  } catch (e) {
    container.innerHTML = '<p class="caption">Dossier unavailable: ' + esc(e.message || '') + '</p>';
  }
}
const _prevRenderNodeDetail = renderNodeDetail;
renderNodeDetail = function() {
  _prevRenderNodeDetail();
  const box = $('node-detail');
  if (!box || !selectedNode) return;
  let dBox = document.getElementById('deep-dossier-box');
  if (!dBox) {
    dBox = document.createElement('div');
    dBox.id = 'deep-dossier-box';
    box.appendChild(dBox);
  }
  if (activeDossierNode !== selectedNode || !dBox.innerHTML) {
    loadNodeDossier(selectedNode);
  }
};
