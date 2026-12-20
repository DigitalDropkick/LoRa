(() => {
  const get = id => document.getElementById(id);
  const fmt = n => Number(n).toLocaleString();
  const stamp = n => n ? new Date(n).toLocaleString('en-US', {timeZone:'America/New_York',dateStyle:'medium',timeStyle:'medium'})+' ET' : 'Undated';
  const el = (tag, value) => { const node=document.createElement(tag); if(value!==undefined)node.textContent=value; return node; };
  let generation=0, review=false, page=0, initialized=false, installation='';
  const request = async(kind,args={}) => {
    const r=await fetch('/api/pocket/'+kind+'?'+new URLSearchParams(args),{cache:'no-store'});
    if(!r.ok) throw Error(r.status===503?'History index unavailable. Check the Pocket sync service.':'History request failed ('+r.status+').');
    return r.json();
  };
  function button(label,fn){const b=el('button',label);b.type='button';b.onclick=fn;return b;}
  function select(name,pairs){const s=get('ph-form').elements[name],previous=s.value;s.replaceChildren();
    for(const [key,title] of [['','All'],...pairs])s.add(new Option(title,key));
    if([...s.options].some(option=>option.value===previous))s.value=previous;}
  function graph(parent,points,markers){
    if(!points.length&&!markers.length)return;
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('viewBox','0 0 640 240');svg.setAttribute('role','img');svg.setAttribute('aria-label','Relative receiver GPS route. Markers indicate fresh packets at the receiver.');
    const all=points.concat(markers);const lat=Math.PI*all[0].latitude/180;
    const coords=r=>[r.longitude*Math.cos(lat),r.latitude];
    const xs=all.map(r=>coords(r)[0]),ys=all.map(r=>coords(r)[1]);
    const x0=Math.min(...xs),y0=Math.min(...ys);
    const dx=Math.max(...xs)-x0,dy=Math.max(...ys)-y0;
    const scale=Math.min(600/Math.max(0.00001,dx),200/Math.max(0.00001,dy));
    const pos=r=>[(640-dx*scale)/2+(coords(r)[0]-x0)*scale,(240+dy*scale)/2-(r.latitude-y0)*scale];
    const elem=(tag,settings)=>{const o=document.createElementNS(svg.namespaceURI,tag);for(const [k,v] of Object.entries(settings))o.setAttribute(k,v);svg.append(o);return o;};
    elem('polyline',{points:points.map(r=>pos(r).join(',')).join(' '),fill:'none',stroke:'#5bb7db','stroke-width':2});
    if(points.length===1){const [cx,cy]=pos(points[0]);elem('circle',{cx,cy,r:3,fill:'#5bb7db'});}
    for(const r of markers){const [cx,cy]=pos(r);const dot=elem('circle',{cx,cy,r:4,fill:'#f3bb65'});const title=elem('title',{});title.textContent='Receiver at '+stamp(r.recorded);dot.append(title);}
    parent.append(svg);
  }
  function disclosure(label,lines){
    const box=el('details');box.append(el('summary',label));
    for(const line of lines)box.append(el('p',line));return box;
  }
  function interpretation(root,f){
    if(!f)return;
    root.append(el('strong',f.title+' · '+f.level),
      el('p',f.source+' · measured '+stamp(f.measured)+' · saved #'+f.id+' · '+f.v+' · '+
        (f.issues.length?f.issues.join(' · '):f.state)),
      disclosure('Why this label?',f.why.length?f.why:['No eligible public field. Check evidence availability.']),
      disclosure('What would confirm it?',[f.confirm,'A broadcast alone cannot verify a physical device or its owner.']));
  }
  function phasePlot(root,p){
    const panel=el('details');root.append(panel);
    panel.append(el('summary',p.label+' · '+stamp(p.at)+' · '+p.basis+(p.issue?' · '+p.issue:'')));
    const info=[];
    for(const [k,label] of [['planned_at','Scheduled'],['cue_at','Cue'],['actual_at','Actual'],['end_ms','End (exclusive)']]){
      if(p[k])info.push(label+' '+stamp(p[k]));
    }
    if(p.receiver_moved)info.push('Receiver moved');
    if(p.references_incomplete)info.push('Reference coverage incomplete');
    if(p.shifted)info.push(p.shifted+' of '+p.usable_refs+' references shifted ≥6 dB');
    if(info.length)panel.append(el('p',info.join(' · ')));
    if(!p.series.length)return;
    const duration=Math.max(1,Math.min(180,(p.end_ms-p.at)/1000));
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('viewBox','0 0 630 198');svg.setAttribute('role','img');
    svg.setAttribute('aria-label','One-second mean RSSI in dBm by elapsed second. Missing seconds have no point.');
    svg.style.maxWidth='790px';svg.style.width='100%';
    function mark(tag,attrs,text){
      const n=document.createElementNS(svg.namespaceURI,tag);
      for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);
      if(text!==undefined)n.textContent=text;svg.append(n);return n;
    }
    const vals=p.series.flatMap(s=>s.points.map(pt=>pt[1]));
    const high=Math.max(-20,Math.ceil(Math.max(...vals)/10)*10);
    const low=Math.min(-110,Math.floor(Math.min(...vals)/10)*10);
    const y=v=>10+155*(high-v)/(high-low),x=t=>48+552*t/duration;
    for(let v=low;v<=high;v+=20){
      mark('line',{x1:48,x2:600,y1:y(v),y2:y(v),stroke:'currentColor',opacity:0.17});
      mark('text',{x:3,y:y(v)+5,fill:'currentColor','font-size':14},v);
    }
    for(const t of [0,Math.floor(duration/2),duration])mark('text',{x:x(t),y:189,'text-anchor':'middle',fill:'currentColor','font-size':14},t+'s');
    panel.append(svg);
    const controls=el('div');panel.append(controls);
    p.series.forEach((s,i)=>{
      const color=['#73caff','#efad57','#81dbc3','#db93ff','#ff879a','#b3bdff'][i%6];
      const layer=mark('g',{});let last;
      for(const [t,mean,n] of s.points){
        const cx=x(t),cy=y(mean);
        if(last&&t===last.t+1)layer.append(mark('line',{x1:last.x,y1:last.y,x2:cx,y2:cy,stroke:color,'stroke-width':1.5}));
        const dot=mark('circle',{cx,cy,r:2.6,fill:color});layer.append(dot);
        dot.append(mark('title',{},s.label+' · '+t+'s · '+mean.toFixed(1)+' dBm · n='+n));
        last={t,x:cx,y:cy};
      }
      const label=el('label'),show=el('input');show.type='checkbox';show.checked=true;
      show.onchange=()=>layer.setAttribute('visibility',show.checked?'visible':'hidden');
      label.append(show,el('span',' ● '+s.role+' · '+s.label+' · '+s.address));label.lastChild.style.color=color;
      const box=el('p');box.append(label);controls.append(box);
      const level=s.missing?'No observations':'n='+s.n+' · median '+s.median+' dBm · '+s.min+'…'+s.max+
        ' · Δ '+(s.delta===null?'unknown':s.delta+' dB')+' · '+s.bins+' occupied 10s bins · final lag '+s.lag_ms/1000+'s · longest gap '+s.max_gap_ms/1000+'s';
      box.append(el('span',' · '+level+(s.stale?' · stale':'')+(!s.supported?' · limited support':'')+
        (s.shifted?' · reference shifted':'')+(s.truncated?' · trace limited to 180s':'')));
    });
  }
  function phases(root,trials){
    for(const trial of trials||[]){
      root.append(el('h3',trial.timed?'Timed isolation':'Marked isolation'),el('p',trial.method+' Select the traces to compare. A cue cannot confirm movement.'));
      for(const p of trial.phases)phasePlot(root,p);
    }
  }
  async function details(root,id){
    try{const r=await request('record',{id});const pre=el('pre',JSON.stringify(r.original,null,2));root.replaceChildren();
      interpretation(root,r.interpretation);
      if(r.dwell)root.append(el('p',r.dwell.line));
      const a=r.nearby_samples;
      if(a){
        root.append(el('p','Same survey, site and receiver · up to 5 minutes through this reading · raw median '+
          (a.n?a.median+' dBm · n='+a.n:'unavailable')+(a.truncated?' · limited to last 256 readings':'')));
        if(a.formats.length)root.append(disclosure('Earlier labels on this address · '+a.checked+' samples checked',
          a.formats.map(x=>stamp(x.measured)+' · '+x.title+' · #'+x.id)));
      }
      if(r.evidence)root.append(el('p',r.evidence));
      const raw=el('details');raw.append(el('summary','Original reading'),pre);root.append(raw);
      if(r.session)root.prepend(button('Open whole survey',()=>{installation=r.installation;const f=get('ph-form').elements;for(const k of ['start','end','source','category','site','receiver'])f[k].value='';
        f.session.value=r.session;page=0;if(review)location.hash='/pocket/explore';else load();}));}
    catch(e){root.textContent=e.message;}
  }
  function timeline(bins){
    const root=get('ph-timeline');root.replaceChildren();if(!bins.length)return;
    const totalBins=Math.min(80,bins.length), series=Array.from({length:totalBins},()=>0);
    const start=bins[0][0],end=bins[bins.length-1][0];
    for(const [hour,n] of bins)series[Math.min(totalBins-1,Math.floor((hour-start)*totalBins/(end-start+1)))]+=n;
    root.append(el('h3','Activity over the selected interval'));
    const chart=el('div');chart.className='ph-bars';const max=Math.max(...series);
    series.forEach((v,i)=>{const b=el('meter');b.min=0;b.max=max;b.value=v;
      b.setAttribute('aria-label',fmt(v)+' rows');b.title=stamp((start+Math.floor(i*(end-start+1)/totalBins))*3600000)+' · '+fmt(v)+' rows';chart.append(b);});
    root.append(chart,el('p',stamp(start*3600000)+' — '+stamp(end*3600000)));
  }
  async function load(){
    const token=++generation; const f=get('ph-form'),pars=Object.fromEntries([...new FormData(f)].filter(p=>p[1]));
    if(installation&&pars.session)pars.installation=installation;
    if(review&&!pars.site){pars.site='home';f.elements.site.value='home';}
    get('ph-state').textContent='Reading saved evidence…';
    for(const name of ['ph-records','ph-pages','ph-coverage','ph-timeline','ph-route'])get(name).replaceChildren();
    try{
      const result=await request(review?'review':'explore',{...pars,page}); if(token!==generation)return;
      get('ph-state').textContent=review?'Exact radio identities observed at '+pars.site+' outside its expected membership.':
        fmt(result.total)+' journal rows · '+f.elements.clock.selectedOptions[0].text+' · Eastern time';
      if(!review){
        get('ph-coverage').append(el('p','Historical Pocket journal · '+fmt(result.usb_packets)+' USB packet rows. Normalized LoRa rows are separate. Relay bytes are ambiguous. Signal describes the receiving link. Select one session for measurement intervals. Quiet time can include scheduled pauses.'));
        for(const line of result.broadcast_lines||[])get('ph-coverage').append(el('p',line));
        if(result.dwell_lines?.length)get('ph-coverage').append(
          disclosure('Channel timing · requested and recorded listening',result.dwell_lines));
        const receipt=result.capture;
        if(receipt){
          for(const line of result.coverage_lines||[])get('ph-coverage').append(el('p',line));
          if(receipt.source){
            get('ph-coverage').append(el('p','Last callback '+stamp(receipt.last_callback_ms)+
              ' · latest saved measurement '+stamp(receipt.committed_measurement_ms)+
              ' · last commit '+stamp(receipt.last_commit_ms)));
            get('ph-coverage').append(disclosure('Listener intervals · receipt #'+receipt.id,
              receipt.intervals.map(([start,end,ms],i)=>stamp(start)+' — '+stamp(end)+' · '+ms/1000+' s'+
                (receipt.interval_modes?' · requested mode '+receipt.interval_modes[i].replace('_',' '):''))));
          }
        }
        for(const mark of result.markers||[])get('ph-coverage').append(el('p',mark));
        phases(get('ph-coverage'),result.isolation);
        for(const x of result.counts){
          const gap=x.max_gap_ms==null?'unknown':(x.max_gap_ms/1000).toFixed(3)+' s';
          const timing=x.minutes==null?'':' · '+fmt(x.minutes)+' clock minutes with data · longest interval '+gap;
          const z=button(x.source+' · '+x.category+' · '+fmt(x.rows)+' · '+stamp(x.first)+' — '+stamp(x.last)+timing,()=>{f.elements.source.value=x.source;f.elements.category.value=x.category;page=0;load();});get('ph-coverage').append(z);}
        timeline(result.timeline);
      }
      for(const r of result.rows){const row=el('details');row.className='ph-record';const summary=el('summary');
        summary.append(el('strong',review?r.address:r.source+' · '+r.category),
          el('span',review?r.status+' · '+r.identity_status+(r.reviewed?' · reviewed here':'')+' · '+r.source+' · '+fmt(r.samples)+' rows · '+r.sessions+' surveys':stamp(r[result.clock])+(r.rssi===null?'':' · '+r.rssi+' dBm')),
          el('small',review?stamp(r.first)+' — '+stamp(r.last):r.address||r.site||'Open evidence'));
        if(r.interpretation){
          const f=r.interpretation;
          summary.prepend(el('strong',f.title+' · '+f.level));
          summary.append(el('small','Measured '+stamp(f.measured)+' · '+f.state+' · saved #'+f.id));
        }
        if(r.evidence)summary.append(el('small',r.evidence));
        const detail=el('div');row.append(summary,detail);row.ontoggle=()=>{if(row.open&&!detail.childNodes.length)details(detail,review?r.evidence_id:r.id);};get('ph-records').append(row);}
      if(!result.rows.length)get('ph-records').append(el('p','No matching saved observations.'));
      const pages=get('ph-pages');
      if(page>0)pages.append(button('Previous',()=>{page--;load();}));
      if(review?result.more:result.total>(page+1)*40)pages.append(button('Next',()=>{page++;load();}));
      if(!review&&pars.session&&result.ambiguous_session){
        get('ph-route').textContent='Several installations share this survey ID. Select a recording in Find a survey to see its route and isolation evidence.';
      }else if(!review&&pars.session&&result.resolved_installation&&result.rows.length){
        const route=await request('route',{installation:result.resolved_installation,session:pars.session});
        if(token!==generation)return;const wrap=get('ph-route');wrap.append(el('h3','Receiver route · whole survey'),el('p',fmt(route.fixes.length)+' handset fixes · '+fmt(route.packets.length)+' fresh reception markers'+(route.truncated?' · limited to first 10,000 per source':'')));
        const excluded=Object.entries(route.excluded||{});
        if(excluded.length)wrap.append(disclosure('Why some markers were excluded',excluded.map(([reason,n])=>fmt(n)+' · '+reason)));
        graph(wrap,route.fixes,route.packets);
      }
    }catch(e){if(token===generation)get('ph-state').replaceChildren(el('span',e.message+' '),button('Retry',load));}
  }
  async function surveys(n=0){
    const f=get('ph-form'),params=Object.fromEntries(new FormData(f));const root=get('ph-records');
    const token=++generation;get('ph-state').textContent='Saved surveys · start date in Eastern time';
    for(const label of ['ph-coverage','ph-timeline','ph-route','ph-pages'])get(label).replaceChildren();
    try{const o=await request('surveys',{...params,page:n});if(token!==generation)return;root.replaceChildren();
      for(const row of o.rows){root.append(button(stamp(row.started)+' · '+row.kind+' · '+(row.antenna||row.site||'Unassigned'),()=>{
        f.reset();installation=row.installation;f.elements.session.value=row.session;page=0;
        if(review)location.hash='/pocket/explore';else load();}));}
      if(!o.rows.length)root.append(el('p','No survey summaries started in this interval.'));
      if(n>0)get('ph-pages').append(button('Previous surveys',()=>surveys(n-1)));
      if(o.more)get('ph-pages').append(button('More surveys',()=>surveys(n+1)));
    }catch(e){if(token===generation)root.textContent=e.message;}
  }
  async function nativeFiles(n=0){
    const token=++generation,root=get('ph-records'),pages=get('ph-pages');
    for(const id of ['ph-coverage','ph-timeline','ph-route','ph-pages','ph-records'])get(id).replaceChildren();
    get('ph-state').textContent='Saved native Wi-Fi reports · all retained captures';
    try{
      const data=await request('native',{page:n});if(token!==generation)return;
      for(const file of data.rows){
        const item=el('details'),content=el('div');item.className='ph-record';
        const title=el('summary',file.capture+' · '+file.name+' · '+fmt(file.bytes)+' bytes');
        if(file.dwell)title.append(el('small',file.dwell.line));
        item.append(title,content);
        item.ontoggle=async()=>{if(!item.open||content.childNodes.length)return;
          content.textContent='Verifying original…';
          try{const result=await request('native',{digest:file.digest});
            content.replaceChildren(el('small','Verified SHA-256 '+result.digest),el('pre',result.original));}catch(e){content.textContent=e.message;}};
        root.append(item);
      }
      if(!data.rows.length)root.append(el('p','No retained native metadata files.'));
      if(n)pages.append(button('Previous files',()=>nativeFiles(n-1)));
      if(data.more)pages.append(button('More files',()=>nativeFiles(n+1)));
    }catch(e){if(token===generation)root.textContent=e.message;}
  }
  let previewTimer=0,previewRequest=0;
  async function readPreview(){
    const root=get('ph-preview-info'),seq=++previewRequest;
    clearTimeout(previewTimer);root.textContent='Reading local station copy…';
    try{
      const s=await request('preview');
      if(seq!==previewRequest)return;
      if(!s){root.textContent='No recent handset preview published.';return;}
      root.textContent='Checked '+stamp(s.checked_ms)+' · latency '+s.latency_ms+' ms · '+s.state;
      if(s.state!=='available')return;
      const ttl=Math.min(s.expires_ms-Date.now(),s.expires_ms-s.checked_ms-s.age_ms);
      if(ttl<=0||ttl>30000||s.checked_ms>Date.now()+1000){
        root.textContent='Stale preview or clocks disagree · checked '+stamp(s.checked_ms);return;
      }
      root.append(el('p',s.field_runs+' open Android channel records · '+s.receiver_runs+' open receiver sessions. Activity alone cannot establish listening time.'));
      for(const g of s.groups){
        root.append(el('p',g.label+' · '+fmt(g.records)+' in 60s · last '+stamp(g.last_ms)+
          (g.stale?' · stale':'')+(g.measured?' · measurement':' · context')));
      }
      previewTimer=setTimeout(()=>{root.textContent='Preview expired · last check '+stamp(s.checked_ms);},ttl);
    }catch(e){if(seq===previewRequest)root.textContent='Preview disconnected. Historical readings remain available.';}
  }
  async function open(sub){
    review=sub==='review';
    if(!initialized){initialized=true;
      if(get('ph-preview-check'))get('ph-preview-check').onclick=readPreview;
      get('ph-native').onclick=()=>nativeFiles();get('ph-surveys').onclick=()=>surveys();get('ph-form').onsubmit=e=>{e.preventDefault();page=0;load();};
      get('ph-clear').onclick=()=>{get('ph-form').reset();page=0;installation='';load();};}
    try{
      {const o=await request('options');
        select('source',[...new Set(o.coverage.map(x=>x.source))].map(x=>[x,x]));
        select('category',[...new Set(o.coverage.map(x=>x.category))].map(x=>[x,x]));
        select('site',Object.entries(o.sites));select('receiver',o.receivers.map(x=>[x,x]));
        const status=o.sync.outcome||o.refresh[0]?.outcome||'historical checkpoint';
        get('ph-sync').textContent='Station sync · '+status+' · last verified '+stamp(o.sync.last_success_ms||o.refresh[0]?.last_success)+'. USB packets and their LoRa copies are separate journal rows.';}
      page=0;await load();
    }catch(e){get('ph-state').replaceChildren(el('span',e.message+' '),button('Retry',()=>open(sub)));}
  }
  window.PocketHistoryView={open,interpretation};
})();
