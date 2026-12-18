'use strict';

window.MeshPlanner = (() => {
  const form = $('link-plan'), target = $('plan-target'), result = $('plan-outcome');
  const fields = [...form.querySelectorAll('[data-candidate]')];
  let saved = [], targetSignature, savedSignature, requestedTarget=null, picking = null, generation = 0;
  const labels = ['Site A','Site B'];
  const positioned = n => finite(n?.position?.latitude) && finite(n?.position?.longitude);
  function targets() {
    if (!state) return;
    const radios = state.nodes.filter(n => n.id !== state.local_id && positioned(n)).sort((a,b)=>a.name.localeCompare(b.name));
    const signature = JSON.stringify(radios.map(n=>[n.id,n.name]));
    if (signature !== targetSignature) {
      const old = target.value;
      target.replaceChildren(new Option('Choose a positioned radio',''), ...radios.map(n=>new Option(n.name+' · '+n.id,n.id)));
      if (radios.some(n=>n.id===old)) target.value = old;
      targetSignature = signature;
    }
    if (requestedTarget) {
      const match=radios.some(n=>n.id===requestedTarget);
      if (match && target.value!==requestedTarget){target.value=requestedTarget;invalidate();}
      requestedTarget=null;
      if (!match) result.textContent='The requested radio has no position in the current snapshot. Choose another target.';
    }
    const station = state.nodes.find(n=>n.id===state.local_id);
    $('plan-target-note').textContent = (positioned(station) ? 'From '+station.name : 'The station has no recorded position. Its terrain path will be unknown.')+
      ' · '+radios.length+' radios with a recorded position. A mobile radio may have moved since its last report.';
  }
  function setSaved(sites) {
    saved=sites;
    const signature=JSON.stringify(sites.map(s=>[s.name,s.latitude,s.longitude,s.height_m]));
    if (signature===savedSignature) return;
    savedSignature=signature;
    for (const input of form.querySelectorAll('.plan-saved')) {
      const old=input.value;
      input.replaceChildren(new Option('Enter a point',''),...sites.map(s=>new Option(s.name,s.name)));
      if (sites.some(s=>s.name===old)) input.value=old;
    }
  }
  function invalidate() {
    generation++;
    form.removeAttribute('aria-busy');
    form.querySelector('[type=submit]').disabled=false;
    result.replaceChildren();
  }
  function fill(index,lat,lon,height) {
    const box=fields[index];
    box.querySelector('.plan-lat').value=lat;
    box.querySelector('.plan-lon').value=lon;
    if (finite(height)) box.querySelector('.plan-height').value=height;
    invalidate();
  }
  fields.forEach((box,index)=>{
    box.querySelector('.plan-saved').onchange=e=>{
      const site=saved.find(s=>s.name===e.target.value);
      if (site) fill(index,site.latitude,site.longitude,site.height_m);
    };
    box.querySelector('[data-pick]').onclick=()=>{
      for (const id of ['map-measure','map-site-mode']) if ($(id).getAttribute('aria-pressed')==='true') $(id).click();
      picking=index; location.hash='#/map';
    };
  });
  form.addEventListener('input',e=>{
    if (e.target.matches('.plan-lat,.plan-lon,.plan-height')) e.target.closest('fieldset').querySelector('.plan-saved').value='';
    invalidate();
  });
  function syncMap(view) {
    if (picking===null) return;
    if (view!=='map') { picking=null; resetBanner(); return; }
    $('map-measure-note').textContent='Tap the map to place '+labels[picking]+'.';
    $('map-tool-done').textContent='Cancel placement';
    $('map-tool-banner').classList.remove('hidden');
  }
  function resetBanner() {
    $('map-tool-done').textContent='Done';
    $('map-tool-banner').classList.add('hidden');
  }
  function takePoint(point) {
    if (picking===null) return false;
    const index=picking; picking=null; resetBanner();
    if (point) {
      fields[index].querySelector('.plan-saved').value='';
      fill(index,point.lat.toFixed(6),point.lng.toFixed(6));
    }
    location.hash='#/planning/sites';
    requestAnimationFrame(()=>fields[index].querySelector('[data-pick]').focus());
    return true;
  }

  const ratings={clear:3,marginal:2,obstructed:1};
  function terrainChart(path,backhaul) {
    const data=path?.profile_km_ground_m_sight_m;
    if (!Array.isArray(data) || data.length<2 || data.some(r=>r.length!==3||!r.every(finite))) {
      return '<small>Elevation profile unavailable.</small>';
    }
    const length=data[data.length-1][0];
    if (length<=0) return '<small>Endpoints coincide.</small>';
    const rows=backhaul?[...data].reverse().map(([km,ground,sight])=>[length-km,ground,sight]):data;
    const heights=rows.flatMap(r=>r.slice(1)),lo=Math.min(...heights),hi=Math.max(...heights);
    const x=r=>(2+176*r[0]/length).toFixed(2), y=value=>(42-36*(value-lo)/Math.max(1,hi-lo)).toFixed(2);
    const trace=index=>rows.map(r=>x(r)+','+y(r[index])).join(' ');
    const desc='Effective terrain and straight antenna sightline over '+num(length,' km')+'. Plotted elevation '+Math.floor(lo)+' to '+Math.ceil(hi)+' metres.';
    return '<figure class="mini-profile"><svg viewBox="0 0 180 46" preserveAspectRatio="none" role="img" aria-label="'+esc(desc)+'"><polygon class="terrain-fill" points="2,46 '+trace(1)+' 178,46"></polygon><polyline class="ground-line" points="'+trace(1)+'"></polyline><polyline class="sight-line" points="'+trace(2)+'"></polyline></svg><figcaption>'+Math.floor(lo)+'–'+Math.ceil(hi)+' m · '+esc(num(length,' km'))+'</figcaption></figure>';
  }
  function pathCard(site,data,station,destination) {
    const paths=Object.values(data.nodes_by_verdict||{}).flat();
    const legs=[station,destination].map(id=>paths.find(p=>p.node===id));
    const marks=legs.map(p=>ratings[p?.verdict]||0);
    const grade=marks.includes(0)?null:Math.min(...marks);
    const descriptions=['Terrain or endpoint position unavailable','Terrain obstructs at least one leg','At least one leg has marginal clearance','Both legs have terrain clearance'];
    const fragments=legs.map((p,i)=>{
      const verdict=Object.hasOwn(ratings,p?.verdict)?p.verdict:'unknown';
      return '<div class="path-leg '+verdict+'"><span>'+ (i?'Site → target':'Station → site')+'</span><strong>'+esc(verdict)+'</strong><small>'+esc(nodeName(i?destination:station))+' · '+esc(num(p?.distance_km,' km'))+'</small>'+terrainChart(p,i===0)+'</div>';
    });
    const hasProfile=legs.some(p=>p?.profile_km_ground_m_sight_m?.length>1);
    const legend=hasProfile?'<p class="profile-key"><i class="ground-swatch"></i> Terrain <i class="sight-swatch"></i> Antenna sightline</p>':'';
    const html='<article class="model-result"><div class="card-head"><h4>'+esc(site.label)+'</h4><span class="model-label">Modeled</span></div><strong>'+descriptions[grade||0]+'</strong><div class="path-legs">'+fragments.join('')+'</div>'+legend+'<p class="caption">Site antenna '+esc(num(site.height,' m'))+' above ground · '+esc(num(data.freq_mhz,' MHz'))+' · '+esc(data.freq_source||'frequency source unknown')+'</p></article>';
    return {grade,html,label:site.label};
  }
  async function compare(event) {
    event?.preventDefault();
    invalidate();
    const id=generation, station=state?.local_id, dest=target.value, points=[];
    if (!dest) {result.textContent='Choose a positioned radio first.'; return;}
    for (const [i,box] of fields.entries()) {
      const lat=box.querySelector('.plan-lat'), lon=box.querySelector('.plan-lon'), height=box.querySelector('.plan-height');
      if (i===1 && !lat.value && !lon.value) continue;
      if (![lat,lon,height].every(el=>el.value!==''&&el.validity.valid&&finite(el.valueAsNumber))) {
        result.textContent='Enter both coordinates and the antenna height for '+labels[i]+'.'; return;
      }
      points.push({label:labels[i]+(box.querySelector('.plan-saved').value?' · '+box.querySelector('.plan-saved').value:''),lat:lat.value,lon:lon.value,height:height.valueAsNumber});
    }
    form.setAttribute('aria-busy','true'); form.querySelector('[type=submit]').disabled=true;
    const cards=[];
    for (const p of points) {
      result.textContent='Checking '+p.label+' against both endpoints…';
      try {
        const query=new URLSearchParams({lat:p.lat,lon:p.lon,height_m:p.height,target:dest});
        const data=await MeshReports.get('/api/site?'+query,{ttl:60000,timeout:60000});
        cards.push(pathCard(p,data,station,dest));
      } catch(e) {
        cards.push({label:p.label,grade:null,html:'<article class="model-result"><h4>'+esc(p.label)+'</h4><p>'+esc(e.message)+'</p></article>'});
      }
      if (id!==generation) return;
    }
    const [a,b]=cards;
    let note='Verify both legs with a controlled radio test before choosing a site.';
    if (b) {
      if (a.grade===null || b.grade===null) note='There is insufficient evidence to rank these two sites.';
      else if (a.grade===b.grade) note='Both sites have the same weakest-leg terrain rating. A field test can distinguish them.';
      else note=(a.grade>b.grade?a:b).label+' has the better weakest-leg terrain rating. Verify both legs in the field.';
    }
    result.innerHTML='<div class="comparison-grid">'+cards.map(c=>c.html).join('')+'</div><p class="comparison-verdict">'+esc(note)+'</p>';
    form.removeAttribute('aria-busy'); form.querySelector('[type=submit]').disabled=false;
  }
  form.onsubmit=compare;
  function showSites() {
    const host=$('planning-sites-content');
    const selection=new Set([...host.querySelectorAll('input:checked')].map(el=>el.value));
    MeshReports.panel(host,'/api/sites',data=>{
      const sites=data.sites||[];
      return sites.length?'<p class="caption">Select saved sites to estimate their combined reach.</p><div class="saved-sites">'+sites.map(s=>'<label><input type="checkbox" value="'+esc(s.name)+'" '+(selection.has(s.name)?'checked':'')+'> <strong>'+esc(s.name)+'</strong> · '+esc(s.status)+' · '+esc(num(s.height_m,' m'))+'<small>'+esc(s.notes||'')+'</small></label>').join('')+'</div><div class="saved-result" aria-live="polite"></div>':
        '<p>No saved candidate sites. Choose a point on the map or enter coordinates above to evaluate a site now.</p>';
    },data=>{
      setSaved(data.sites||[]);
      const output=host.querySelector('.saved-result'); if (!output) return;
      let version=0;
      async function whatIf() {
        const current=++version, names=[...host.querySelectorAll('input:checked')].map(el=>el.value);
        if (!names.length) {output.textContent='';return;}
        output.textContent='Calculating the combined terrain model…';
        try {
          const d=await MeshReports.get('/api/sites/what-if?'+new URLSearchParams({names:names.join(',')}),{timeout:60000});
          if (current!==version) return;
          output.textContent='Modeled reach to radios with measured evidence: '+(d.measured_unlocked_count||0)+' · Frontier radios with clearance: '+(d.clear_frontier_nodes||[]).length+' · Critical bridges potentially bypassed: '+(d.critical_bypass_nodes||[]).length+' · Gateway-only radios: '+(d.gateway_reported_unlocked_count||0)+'.';
        } catch(e) {if(current===version) MeshReports.failure(output,e,whatIf);}
      }
      host.onchange=whatIf; if(selection.size) whatIf();
    });
  }
  function gaps(d) {
    const rows=d.gaps||[];
    if (!rows.length) return '<p>No qualifying gaps in recorded drive surveys.</p><p class="caption">A gap needs a receiver route with usable GPS and reception timing. An unsurveyed area has unknown coverage.</p><a href="#/map">Explore survey tracks on the map →</a>';
    return rows.map(g=>'<article class="gap-row"><strong>'+esc(g.gap_id)+' · '+esc(g.evidence_label)+'</strong><p>'+esc(g.crossing_count)+' crossings · '+esc(g.survey_window_count)+' survey windows · '+esc(g.total_duration_s)+' s</p></article>').join('');
  }
  function census(d) {
    const bars=obj=>Object.entries(obj||{}).map(([k,v])=>'<div class="distribution"><span>'+esc(k.replaceAll('_',' '))+'</span><meter min="0" max="'+esc(Math.max(1,d.active_node_count))+'" value="'+esc(v)+'"></meter><b>'+esc(v)+'</b></div>').join('')||'<p class="caption">No records in this window.</p>';
    const clients=(d.well_placed_clients||[]).map(n=>'<li><a href="#/nodes/'+encodeURIComponent(n.node)+'">'+esc(n.name)+'</a> · '+esc(n.measured_link_count)+' measured links · median SNR '+esc(num(n.median_snr_db,' dB'))+' '+esc(n.note||'')+'</li>').join('');
    const fleet=(d.fleet_firmware_audit||[]).map(n=>'<li>'+esc(n.name)+' · '+esc(n.firmware_version||'unknown')+' · '+(n.outdated?'older reported version':'no newer version in comparison')+'</li>').join('');
    return '<p><strong>'+esc(d.active_node_count||0)+' active nodes in 30 days</strong></p><div class="comparison-grid"><section><h4>How they were observed</h4>'+bars(d.by_evidence_source)+'</section><section><h4>Reported roles</h4>'+bars(d.by_role)+'</section></div><h4>Clients with multiple measured links</h4>'+(clients?'<ul>'+clients+'</ul>':'<p class="caption">No qualifying clients.</p>')+'<details><summary>Hardware and firmware</summary>'+bars(d.by_hardware)+bars(d.by_firmware)+(fleet?'<ul>'+fleet+'</ul>':'<p class="caption">No fleet firmware comparison.</p>')+'</details>';
  }
  function evidence(id,url,count) {
    const el=$(id);
    MeshReports.get(url).then(d=>{el.textContent=String(count(d));el.removeAttribute('title');}).catch(e=>{el.textContent='Unavailable';el.title=e.message;});
  }
  function open(sub) {
    requestedTarget=new URLSearchParams(location.hash.split('?')[1]||'').get('target');
    evidence('plan-links-count','/api/links?days=7&include_gateway_reports=false',d=>d.links.length);
    evidence('plan-frontier-count','/api/reach',d=>d.frontier.length);
    evidence('plan-gaps-count','/api/gaps',d=>d.gaps.filter(g=>g.confirmed).length);
    if (sub==='gaps') return MeshReports.panel($('planning-gaps-content'),'/api/gaps',gaps);
    if (sub==='census') return MeshReports.panel($('planning-census-content'),'/api/census?days=30',census);
    targets(); showSites();
  }
  return {open,targets,syncMap,takePoint};
})();