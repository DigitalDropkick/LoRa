'use strict';
(() => {
 let report=null, selected=null, polled=0, pendingDays=null, completedDays=null, signature='';
 const status = s => `<span class="power-state ${esc(s)}">${esc(s)}</span>`;
 const byId = id => report?.power.find(n=>n.node===id);
 function collectionText(n){
  const target=report.collection?.targets?.find(t=>t.node===n.node);
  if(!target?.enabled)return 'Listening for telemetry · scheduled requests disabled for this node.';
  if(!n.policy.enabled||n.policy.maintenance_until>report.generated_at)return 'Scheduled requests paused by monitoring preferences or maintenance.';
  const last=target.last_request;
  return `Stale-only collection · minimum ${target.interval_seconds/60} minutes. Fresh readings postpone requests. ${last?'Last scheduled attempt '+last.state+' at '+stamp(last.requested)+'.':'No scheduled attempt yet.'} Earliest next request ${stamp(target.next_eligible)}, subject to airtime and activity checks.${target.failures?' Backoff '+target.backoff_seconds/60+' minutes.':''}`;
 }
 function renderCollection(){
  const collection=report.collection||{}, targets=(collection.targets||[]).filter(t=>t.enabled), check=collection.collector;
  const current=check?`${report.generated_at-check.checked>720?'Check is stale':'Last check'} ${stamp(check.checked)} · ${check.state}. ${check.detail}`:'Collector has not checked yet.';
  $('power-collection').textContent=targets.length?`Stale-only collection configured for ${targets.length} remote node(s). ${current} Browser refreshes only read stored data.`:'Automatic telemetry requests disabled. Power history grows from received observations.';
 }
 function renderCards(){
  const enrolled=report.power.filter(n=>n.policy.enabled||n.policy.critical);
  $('power-cards').innerHTML=enrolled.length?enrolled.map(n=>`<button class="card power-card ${selected===n.node?'selected':''}" data-power="${esc(n.node)}">${status(n.status_display||n.status)}<h3>${esc(n.name)}</h3><span class="mono">${esc(n.node)} · ${esc(n.hardware)}</span><div class="voltage">${finite(n.voltage)?esc(n.voltage_display||num(n.voltage,' V')):(n.external_power?'On external power':'No telemetry yet')}</div><p>${n.external_power?'On external power':(n.percent_display?esc(n.percent_display):'No telemetry yet')}</p><p class="caption">${n.last_telemetry?'Measurement '+esc(n.telemetry_age_display||age(n.telemetry_age)):'No telemetry yet'}</p></button>`).join(''):'<div class="card power-empty">No monitored nodes configured. Passive telemetry remains available below.</div>';
 }
 function graph(id,node,key,percent=false){
  const svg=$(id);svg.replaceChildren();const width=Math.max(280,svg.clientWidth||600),right=width-20;svg.setAttribute('viewBox',`0 0 ${width} 210`);
  const samples=node.samples, end=report.generated_at,start=end-report.days*86400;
  const value=s=>{const v=s.metrics[key];return finite(v)&&(!percent||(v>=0&&v<=100))&&(!s.clock_uncertain)?v:null;};
  const valid=samples.filter(s=>value(s)!==null&&s.effective_time>=start);
  if(!valid.length){svg.append(svgElement('text',{x:30,y:105},'No retained measurements in this window.'));return;}
  const limits=percent?[]:[node.policy.warning_voltage,node.policy.critical_voltage].filter(finite);
  const vals=valid.map(value).concat(limits), min=Math.min(...vals),max=Math.max(...vals);
  const padding=Math.max(.05,(max-min)*.12),low=percent?0:min-padding,high=percent?100:max+padding;
  const x=t=>52+(t-start)/(end-start)*(width-72),y=v=>165-(v-low)/(high-low)*135;
  [low,(low+high)/2,high].forEach(v=>{svg.append(svgElement('line',{x1:50,x2:right,y1:y(v),y2:y(v),class:'axis'}));svg.append(svgElement('text',{x:3,y:y(v)+4},num(v,percent?'%':' V')));});
  (width<450?[start,end]:[start,(start+end)/2,end]).forEach(t=>svg.append(svgElement('text',{x:t===end?right:x(t),y:193,'text-anchor':t===end?'end':t===start?'start':'middle'},new Date(t*1000).toLocaleString([],{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}))));
  limits.forEach(v=>svg.append(svgElement('line',{x1:52,x2:right,y1:y(v),y2:y(v),class:'threshold'})));
  let previous=null;
  samples.forEach(s=>{const v=value(s),t=s.effective_time;if(v===null||t<start||t>end){previous=null;return;}
   if(previous&&t-previous.t<=node.policy.silence_hours*3600)svg.append(svgElement('line',{x1:x(previous.t),y1:y(previous.v),x2:x(t),y2:y(v),class:'trace'}));
   const info=`${stamp(t)} · ${num(v,percent?'% reported':' V')} · received ${stamp(s.observed)}`;
   const dot=svgElement('circle',{cx:x(t),cy:y(v),r:3,tabindex:0,'aria-label':info});dot.append(svgElement('title',{},info));
   dot.onfocus=dot.onpointerenter=()=>{svg.setAttribute('aria-label',info);$('power-chart-reading').textContent=info;};svg.append(dot);previous={t,v};
  });
 }
 function renderPower(){
  renderCards();renderCollection();const n=byId(selected);if(!n){$('power-count').textContent='No retained telemetry in this window.';$('power-detail').textContent='No radio has reported power measurements in this window.';return;}
  const old=$('power-node').value;
  $('power-node').replaceChildren(...report.power.map(n=>new Option(`${n.name} · ${n.node}`,n.node)));$('power-node').value=selected||old;
  $('power-count').textContent=`${n.total_samples} retained samples in ${report.days===1?'24 hours':report.days+' days'} · ${n.samples.length} plot points`;
  const fields=[['Reported battery',num(n.reported_percent,'%')],['Battery voltage',num(n.voltage,' V')],['Powered indication',n.external_power?'Yes · protocol 101':'Unknown'],['Charging / solar input','Unknown'],['Device uptime',num(n.uptime_seconds,' seconds')],['Measurement age',age(n.telemetry_age)],['Observed at collector',stamp(n.last_telemetry)],['Source/effective time',stamp(n.measurement_at)]];
  $('power-detail').innerHTML=`<div class="card-head"><h3>${esc(n.name)} <span class="mono">${esc(n.hardware)}</span></h3>${status(n.status)}</div><div class="power-detail-grid">${fields.map(([k,v])=>`<div><span>${esc(k)}</span><strong>${esc(v)}</strong></div>`).join('')}</div><p class="caption">${n.warnings.map(esc).join(' ')}</p><p class="caption">Last retained low observation: ${n.latest_low_event?esc(stamp(n.latest_low_event.observed))+' · '+num(n.latest_low_event.voltage,' V'):'None retained'}. Silence policy ${n.policy.silence_hours}h · ${n.policy.maintenance_until>report.generated_at?'Maintenance until '+esc(stamp(n.policy.maintenance_until)):'Monitoring '+(n.policy.enabled?'enabled':'not enrolled')}.</p><details><summary>Inspect retained measurement evidence</summary><pre>${esc(JSON.stringify(n.samples.slice(-20),null,2))}</pre><p class="caption">Latest 20 displayed samples; source times and transport evidence preserved.</p></details><p id="power-chart-reading" class="caption" aria-live="polite">Focus or point to a graph measurement for its timestamp.</p>`;
  const collectionNote=document.createElement('p');collectionNote.className='caption';collectionNote.id='power-collection-node';collectionNote.textContent=collectionText(n);$('power-detail').prepend(collectionNote);
  graph('voltage-chart',n,'voltage');graph('battery-chart',n,'batteryLevel',true);
  $('voltage-note').textContent=`Voltage is not a charge estimate. Warning ${num(n.policy.warning_voltage,' V')} / critical ${num(n.policy.critical_voltage,' V')} are configurable application policies. Observed slope ${num(n.voltage_slope_v_per_hour,' V/hour')}. Gaps longer than the silence policy break the line.`;
  const powered=n.samples.filter(s=>s.metrics.batteryLevel===101),resets=n.possible_restarts;
  $('power-events').innerHTML=powered.slice(-24).map(s=>`<span class="power-event" title="${esc(stamp(s.effective_time))}">⚡ Powered · ${esc(stamp(s.effective_time))}</span>`).join('')+resets.slice(-24).map(r=>`<span class="power-event restart">↻ Possible restart · ${esc(stamp(r.observed))}</span>`).join('')||'<p class="caption">No powered or restart indications retained in this window.</p>';
 }
 function renderReadiness(){
  $('readiness-cards').innerHTML=report.critical_nodes.map(h=>{const n=byId(h.node),station=report.stations.find(s=>s.station_id==='radio:'+h.node),local=h.local;
   return `<article class="card"><div class="card-head"><h3>${esc(h.name)}</h3>${status(h.state_display||h.state)}</div><p class="caption">${esc(local?'This station · online':h.reason)}</p><dl class="readiness-grid"><dt>Last observation</dt><dd>${esc(h.last_observation_display||stamp(h.last_observation))}</dd>${local?'':`<dt>Last two-way trace</dt><dd>${esc(h.last_response_display||stamp(h.last_response))}</dd>`}<dt>Power evidence</dt><dd>${esc(n?.status_display||n?.status||'No telemetry yet')} · ${esc(n?.voltage_display||num(n?.voltage,' V'))}</dd><dt>Collector</dt><dd>${local?(station?.fresh&&station.connected?'This station · online':'No fresh connected heartbeat'):'Remote node'}</dd></dl></article>`;
  }).join('')||'<p class="caption">No critical nodes designated.</p>';
  $('readiness-paths').innerHTML=report.paths.map((p,idx)=>{const cmd=`meshdeck traceroute ${p.destination} --hops 3 --label "${p.label}"`;return `<article class="card"><div class="card-head"><h3>${esc(p.label)}</h3><button type="button" data-copy-path="${esc(cmd)}" id="copy-path-${idx}">Copy test command</button></div><p>${esc(nodeName(p.source))} → ${esc(nodeName(p.destination))}</p><strong class="state ${p.status==='READY'?'good':'warn'}">${p.status==='READY'?'✓':'▲'} ${esc(p.recent_responses+' of '+p.min_tests+' answered in '+p.max_age_hours+' h')}</strong><p class="caption">${p.recent_rf_verified} radio-only round trips · Last answered: ${esc(stamp(p.last_success))}</p></article>`;}).join('')||'<p class="caption">No required paths designated.</p>';$('readiness-paths').querySelectorAll('[data-copy-path]').forEach(btn=>{btn.onclick=async()=>{try{await navigator.clipboard.writeText(btn.dataset.copyPath);btn.textContent='Copied';setTimeout(()=>{btn.textContent='Copy test command';},2000);}catch{}};});
  const alerts=report.alerts,body=$('alerts-table').tBodies[0],scroll=body.closest('.table-scroll'),top=scroll.scrollTop;
  body.innerHTML=alerts.length?alerts.map(a=>`<tr><td><strong>${esc(a.rule.replaceAll('_',' '))}</strong><small>${esc(nodeName(a.node))} · ${esc(a.severity)}</small></td><td>${esc(a.evidence.detail)}<small>Evidence ${esc(stamp(a.evidence.evidence_at))}</small></td><td>${esc(stamp(a.opened))}</td><td>${a.resolved?'Recovered '+esc(stamp(a.resolved)):a.suppressed?'Open · maintenance suppressed':'Open · evidence needs attention'}</td></tr>`).join(''):'<tr><td colspan="4" class="empty">No local alert episodes recorded.</td></tr>';scroll.scrollTop=top;
  $('drills').innerHTML=report.drills.map(d=>`<p>${esc(d.label)} · ${d.finished?'Finished':'Open'} · ${d.responses}/${d.tests} responses · ${d.rf_verified} RF verified</p>`).join('')||'<p class="caption">No outage drills recorded.</p>';
 }
 function renderHealth(){
  const body=$('reliability-table').tBodies[0],scroll=body.closest('.table-scroll'),top=scroll.scrollTop;
  const rows=[...report.health].sort((a,b)=>Number(b.critical)-Number(a.critical)||a.name.localeCompare(b.name));
  body.innerHTML=rows.map(h=>`<tr><td><button data-health="${esc(h.node)}"><strong>${esc(h.name)}${h.critical?' ◇':''}</strong>${status(h.state_display||h.state)}</button><small>${esc(h.local?'This station · online':h.reason)}</small></td><td>${esc(h.last_observation_display||stamp(h.last_observation))}</td><td>${esc(h.last_response_display||stamp(h.last_response))}</td><td>${esc(h.responses_of_settled_display||(h.responses+' of '+h.settled))}${h.pending?` · ${h.pending} waiting`:''}</td><td>${num(h.median_seconds,' s')}</td><td>${h.route_changes}</td><td>${esc(h.power_status_display||h.power_status)}</td></tr>`).join('');scroll.scrollTop=top;
  $('stations').innerHTML=report.stations.map(s=>`<div><strong>${esc(s.label)}</strong><span>${s.fresh?(s.connected?'Radio connected':'Radio disconnected'):'Heartbeat stale'} · ${esc(s.age_display||age(report.generated_at-s.last_seen))} · ${esc(s.station_id)}</span></div>`).join('')||'<p class="caption">Awaiting collector heartbeat.</p>';
 }
 async function refresh(){const days=$('power-window').value;if(!state||pendingDays===days||(completedDays===days&&Date.now()-polled<30000))return;pendingDays=days;
  try{const result=await MeshReports.get('/api/intelligence?days='+days);if(days!==$('power-window').value)return;polled=Date.now();completedDays=days;const next=JSON.stringify(result);report=result;window.meshIntelligence.report=report;if(!selected||!byId(selected))selected=report.power.find(n=>n.policy.solar)?.node||report.power.find(n=>n.policy.critical)?.node||report.power[0]?.node;
   if(signature!==next){renderPower();renderReadiness();renderHealth();signature=next;if(currentView==='map')window.meshCoverage?.render();if(currentView==='network')window.meshCoverage?.renderDistance();if(currentView==='nodes')renderNodes();}
   $('intelligence-notice').classList.add('hidden');
  }catch(error){if(days!==$('power-window').value)return;completedDays=null;MeshReports.failure($('intelligence-notice'),error,refresh);$('intelligence-notice').classList.remove('hidden');}finally{if(pendingDays===days)pendingDays=null;}
 }
 function downloadPower(format){const params=new URLSearchParams({days:$('power-window').value,identities:$('identities').checked,coordinates:$('coordinates').value==='omit'?'omit':'coarse'});if($('session').value!=='all')params.set('session',$('session').value);const a=document.createElement('a');a.href=`/api/intelligence/export.${format}?${params}`;a.download=`meshdeck-power-report.${format}`;document.body.append(a);a.click();a.remove();}
 $('power-cards').onclick=e=>{const b=e.target.closest('[data-power]');if(b){selected=b.dataset.power;renderPower();}};
 $('power-node').onchange=()=>{selected=$('power-node').value;renderPower();};
 $('power-window').onchange=()=>refresh();
 $('reliability-table').onclick=e=>{const b=e.target.closest('[data-health]');if(b){selectNode(b.dataset.health);$('history').scrollIntoView({behavior:'smooth'});}};
 $('power-json-export').onclick=()=>downloadPower('json');$('power-csv-export').onclick=()=>downloadPower('csv');
 document.addEventListener('click',e=>{const b=e.target.closest('[data-expand]');if(!b)return;const card=$(b.dataset.expand);card.classList.toggle('maximized');if(card.classList.contains('maximized')){const restore=document.createElement('button');restore.textContent='Restore table · Esc';restore.className='restore-table';restore.onclick=()=>{card.classList.remove('maximized');restore.remove();b.focus();};card.prepend(restore);restore.focus();}else card.querySelector('.restore-table')?.remove();});
 document.addEventListener('keydown',e=>{if(e.key==='Escape')document.querySelectorAll('.restore-table').forEach(b=>b.click());});
 window.meshIntelligence={refresh,report:null};
})();
