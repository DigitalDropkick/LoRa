'use strict';
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const finite = n => typeof n === 'number' && Number.isFinite(n);
const num = (n, unit='') => finite(n) ? `${Number(n.toFixed(2))}${unit}` : 'Unknown';
const stamp = n => finite(n) ? new Date(n * 1000).toLocaleString([], {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit'}) : 'Not observed';
const age = seconds => !finite(seconds) || seconds < 0 ? 'Unknown' : seconds < 60 ? `${Math.floor(seconds)}s ago` : seconds < 3600 ? `${Math.floor(seconds/60)}m ago` : seconds < 86400 ? `${Math.floor(seconds/3600)}h ago` : `${Math.floor(seconds/86400)}d ago`;
const good = r => ['responded','late-response'].includes(r.state);
const stateClass = s => ['responded','late-response'].includes(s) ? 'good' : ['submitted','acknowledged'].includes(s) ? 'pending' : s === 'failed' ? 'bad' : '';
const stateName = s => ({'timed-out':'Timed out · unconfirmed','Known':'Known · untested','failed':'Reported failure','late-response':'Late response'}[s] || s);
const badge = s => `<span class="state ${stateClass(s)}">${esc(stateName(s))}</span>`;
let state = null, selectedNode = null, selectedTest = null, currentTag = '', timer = null, lastPayload = '';
const svgNS = 'http://www.w3.org/2000/svg';
function svgElement(tag, attrs={}, text='') { const e=document.createElementNS(svgNS,tag); Object.entries(attrs).forEach(([k,v])=>e.setAttribute(k,v)); if(text)e.textContent=text;return e; }
function nodeName(id) { return state.nodes.find(n=>n.id===id)?.name || id || 'Unknown hop'; }
function testRows() { return state.history.filter(r=>(!selectedNode||r.destination===selectedNode)&&($('session').value==='all'||r.label===$('session').value)); }
function power(metrics={}) { const n=metrics.batteryLevel;return n===101?'External power · charge unknown':finite(n)&&n>=0&&n<=100?`${n}% reported`:'Battery unknown'; }
function metric(title, value, note) { return `<div class="metric"><span>${esc(title)}</span><strong>${esc(value)}</strong><p>${esc(note)}</p></div>`; }
function setOptions(select, values, first) {const old=select.value;select.replaceChildren(new Option(first,'all'),...values.map(v=>new Option(v||'Unlabeled',v)));if([...select.options].some(o=>o.value===old))select.value=old;}
function renderOverview() {
 const s=state.summary;
 $('metrics').innerHTML=metric('Known nodes',s.known,'Local cache + recorded destinations')+metric('Recently observed',s.recent,`Within ${state.window_minutes} minutes · transport varies`)+metric('Responding nodes',s.responding_nodes,`${s.responses} responses / ${s.tests} recorded tests`)+metric('Verified RF-only routes',s.rf_verified||'Not established','Reception alone cannot prove the full path');
 const local=state.nodes.find(n=>n.local), m=local?.metrics||{};
 $('station-id').textContent=state.local_id||'Station unavailable';
 $('health').innerHTML=`<div class="power"><strong>${esc(local?.name||'Unknown station')}</strong><span>${esc(power(m))}</span></div><div><strong>${num(m.voltage,' V')}</strong><span>Reported voltage</span></div><div><strong>${num(m.channelUtilization,'%')}</strong><span>Channel utilization</span></div><div><strong>${num(m.airUtilTx,'%')}</strong><span>TX airtime</span></div><div><strong>${s.direct} / ${s.relayed}</strong><span>Direct / relayed indications</span></div><div><strong>${s.mqtt}</strong><span>Recent MQTT reports</span></div><div><strong>${esc(state.mqtt_proxy)}</strong><span>MQTT proxy</span></div>`;
 $('snapshot-age').textContent=`Cache refreshed ${age(Date.now()/1000-state.snapshot_at)} · ${state.total_observations} persisted observations since upgrade. Metrics are cached, not newly requested.`;
 const j=state.sweep,total=j.total||0,done=j.completed||0,skip=j.skipped||0;
 $('sweep-state').textContent=j.state;
 $('sweep-progress').innerHTML=`<div class="progress-labels"><span>${done} completed · ${skip} skipped</span><span>${j.remaining||0} remaining</span></div><div class="progress"><span></span></div>`;
 $('sweep-progress').querySelector('.progress span').style.width=`${total?100*(done+skip)/total:0}%`;
 $('sweep-note').textContent=[j.current?`Target: ${nodeName(j.current)} (${j.current})`:null,j.phase||'No active sweep.'].filter(Boolean).join(' · ');
 $('connection').textContent=state.connected?'● Radio connected':state.daemon_available?'◌ Radio disconnected':'◌ Daemon unavailable';
 $('connection').classList.toggle('offline',!state.connected);
 const notice=state.demo?'SIMULATED DATA · This preview does not describe a live network.':!state.daemon_available?'Daemon unavailable. Historical records remain readable; current station data may be stale.':!state.connected?'The daemon is available, but its radio connection is down. History is retained.':state.monitoring_status==='unavailable'?'Passive monitoring evaluation is unavailable. Current alert evaluation needs investigation.':'';
 $('notice').textContent=notice;$('notice').classList.toggle('hidden',!notice);
 $('updated').textContent=`Updated ${stamp(state.generated_at)} · showing ${s.tests}/${state.total_tests} tests`;
}
function filteredNodes(){const needle=$('search').value.trim().toLowerCase(),status=$('status').value,key=$('sort').value;
 return state.nodes.filter(n=>(!window.meshCoverage||window.meshCoverage.includes(n))&&(n.name+n.id).toLowerCase().includes(needle)&&(status==='all'||n.state===status)&&(!$('recent-only').checked||n.recent)&&(!$('max-hops').value||(finite(n.hops)&&n.hops<=Number($('max-hops').value)))&&(!$('max-distance').value||(finite(n.distance)&&n.distance<=Number($('max-distance').value)))).sort((a,b)=>['name','state'].includes(key)?String(a[key]).localeCompare(String(b[key])):(a[key]??Infinity)-(b[key]??Infinity));}
function renderNodes(){const rows=filteredNodes();$('node-count').textContent=`${rows.length} shown / ${state.nodes.length} known`;
 const body=$('nodes').tBodies[0], scroll=body.closest('.table-scroll'), top=scroll.scrollTop,left=scroll.scrollLeft;
 body.innerHTML=rows.length?rows.map(n=>`<tr class="${n.id===selectedNode?'selected':''}"><td><button data-node="${esc(n.id)}"><strong>${esc(n.name)}${n.local?' ◈':''}</strong><small>${esc(n.id)}</small></button></td><td>${esc(age(n.age))}</td><td>${esc(n.reception)}</td><td>${badge(n.state)}</td><td>${num(n.snr,' dB')}<small>${num(n.rssi,' dBm')}</small></td><td>${num(n.distance)} / ${num(n.hops)}</td></tr>`).join(''):'<tr><td colspan="6" class="empty">No nodes match these filters.</td></tr>';
 scroll.scrollTop=top;scroll.scrollLeft=left;
 renderNodeDetail();
}
function renderNodeDetail(){const n=state.nodes.find(n=>n.id===selectedNode);if(!n)return;
 const tests=state.history.filter(r=>r.destination===n.id), replies=tests.filter(good),m=n.metrics||{};
 const telemetry=state.observations.find(o=>o.node===n.id&&o.kind==='telemetry');
 $('node-detail').innerHTML=`<span class="eyebrow">NODE OBSERVATIONS</span><h3>${esc(n.name)}</h3><span class="mono">${esc(n.id)}</span><dl><dt>Latest test</dt><dd>${badge(n.state)}</dd><dt>Last heard</dt><dd>${esc(age(n.age))}</dd><dt>Last tested</dt><dd>${esc(stamp(n.last_tested))}</dd><dt>Last response</dt><dd>${esc(stamp(n.last_response))}</dd><dt>Response history</dt><dd>${replies.length} / ${tests.length} tests</dd><dt>Power indication</dt><dd>${esc(power(m))}</dd><dt>Voltage</dt><dd>${num(m.voltage,' V')}</dd><dt>Reported uptime</dt><dd>${num(m.uptimeSeconds,' s')}</dd><dt>Telemetry observed</dt><dd>${telemetry?esc(stamp(telemetry.observed)):'Not retained in current window'}</dd><dt>GPS distance</dt><dd>${num(n.distance,' km')}</dd></dl><p class="caption">${esc(n.reception)}. Cached measurements do not establish present connectivity or charging state.</p><button id="inspect-node">Inspect tests ↓</button>`;
 $('inspect-node').onclick=()=>$('history').scrollIntoView({behavior:'smooth'});
}
function selectNode(id){selectedNode=id;selectedTest=null;renderNodes();renderHistory();drawMap();}
function renderHistory(){const rows=testRows(), comparisons=state.comparisons.filter(c=>(!selectedNode||c.destination===selectedNode)&&($('session').value==='all'||c.label===$('session').value));
 $('history-scope').textContent=selectedNode?`${nodeName(selectedNode)} · ${selectedNode}`:'All destinations';
 $('comparisons').tBodies[0].innerHTML=comparisons.length?comparisons.map(c=>`<tr><td><strong>${esc(c.label||'Unlabeled')}</strong><small>${esc(nodeName(c.destination))}</small></td><td>${c.responses} / ${c.settled} ${c.settled?`(${num(c.response_fraction*100,'%')})`:''}</td><td>${c.pending}</td><td>${num(c.median_seconds,' s')}</td><td>${num(c.median_min_forward_snr,' dB')}</td><td>${num(c.median_forward_links)} / ${num(c.median_return_links)}</td></tr>`).join(''):'<tr><td colspan="6" class="empty">No recorded tests for this selection.</td></tr>';
 const body=$('tests').tBodies[0],scroll=body.closest('.table-scroll'),top=scroll.scrollTop;
 body.innerHTML=rows.length?rows.map(r=>`<tr class="${r.ident===selectedTest?'selected':''}"><td><button data-test="${esc(r.ident)}">${esc(stamp(r.requested))}</button></td><td><strong>${esc(nodeName(r.destination))}</strong><small>${esc(r.label||'Unlabeled')}</small></td><td>${badge(r.state)}</td><td>${num(r.elapsed,' s')}</td><td>${num(r.forward?.hops)} / ${num(r.back?.hops)}</td><td>${esc(r.transport)}</td></tr>`).join(''):'<tr><td colspan="6" class="empty">No recorded tests. Start tests deliberately from the terminal.</td></tr>';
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
 $('route-detail').innerHTML=`<div class="route-head"><div><span class="eyebrow">ROUTE INSPECTOR</span><h3>${esc(nodeName(r.source))} → ${esc(nodeName(r.destination))}</h3><span class="mono">${esc(r.source)} → ${esc(r.destination)}</span></div>${badge(r.state)}</div><div class="route-meta"><span>Request ${esc(stamp(r.requested))}</span><span>Response ${esc(stamp(r.response_time))}</span><span>RTT ${num(r.elapsed,' s')}</span><span>Packet #${esc(r.packet_id??'unconfirmed')}</span><span>${r.ack_count} ACK events · one logical acknowledgment</span><span>${esc(r.transport)}</span></div><div class="route-directions">${routeMarkup(r.forward,'FORWARD')}${routeMarkup(r.back,'RETURN',true)}</div><p class="caption">Reply reception at observer: RSSI ${num(r.response_rssi,' dBm')}, SNR ${num(r.response_snr,' dB')}. These are not per-hop RSSI measurements. ${r.route_complete?'Reported path measurements complete.':'Path measurements incomplete or unknown.'}</p>${r.correlation_warning?`<p class="warning">${esc(r.correlation_warning)}</p>`:''}<button class="raw-button" id="show-evidence">${open?'Hide':'Inspect'} raw diagnostic evidence</button><pre id="raw-evidence" class="${open?'':'hidden'}"></pre>`;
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
const sectionObserver=new IntersectionObserver(entries=>entries.forEach(entry=>{if(entry.isIntersecting){document.querySelectorAll('nav a').forEach(a=>a.classList.toggle('active',a.getAttribute('href')==='#'+entry.target.id));}}),{rootMargin:'-10% 0px -65% 0px'});document.querySelectorAll('main>section').forEach(s=>sectionObserver.observe(s));
window.addEventListener('resize',()=>{if(state)drawMap();});
refresh();
