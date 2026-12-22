(() => {
  const get = id => document.getElementById(id);
  const fmt = n => Number(n).toLocaleString();
  const stamp = n => n ? new Date(n).toLocaleString('en-US', {timeZone:'America/New_York',dateStyle:'medium',timeStyle:'medium'})+' ET' : 'Undated';
  const el = (tag, value) => { const node=document.createElement(tag); if(value!==undefined)node.textContent=value; return node; };
  let generation=0, review=false, page=0, initialized=false, installation='', collector='',opening=0;
  const request = async(kind,args={}) => {
    if(collector && ['explore','record','surveys','options'].includes(kind))args={...args,collector};
    const r=await fetch('/api/pocket/' +kind+'?'+new URLSearchParams(args),{cache:'no-store'});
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
    const panel=el('details');panel.className='ph-phase';root.append(panel);
    panel.append(el('summary',p.label+' · '+stamp(p.at)+' · '+p.basis+(p.issue?' · '+p.issue:'')));
    const info=[];
    for(const [k,label] of [['planned_at','Scheduled'],['cue_at','Cue'],['actual_at','Actual'],['end_ms','End (exclusive)']]){
      if(p[k])info.push(label+' '+stamp(p[k]));
    }
    if(p.receiver_moved)info.push('Receiver moved');
    if(p.references_incomplete)info.push('Reference coverage incomplete');
    if(p.shifted)info.push(p.shifted+' of '+p.usable_refs+' recently heard references shifted ≥6 dB');
    if(info.length)panel.append(el('p',info.join(' · ')));
    if(!p.series.length)return;
    const duration=Math.max(1,Math.min(180,(p.end_ms-p.at)/1000));
    const lastSecond=Math.ceil(duration)-1;
    const labelFor=s=>s.label&&s.label.toUpperCase()!==s.address.toUpperCase()?s.label+' · '+s.address:s.address;
    panel.append(el('p','One-second mean RSSI in dBm. Gaps have no sample. Statistics use all raw readings.'+
      (p.end_ms-p.at>180000?' Trace limited to the first 180 seconds.':'')));
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('viewBox','0 0 540 226');svg.setAttribute('role','img');
    svg.setAttribute('aria-label','One-second mean RSSI in dBm by elapsed second. Missing seconds have no point.');
    svg.classList.add('ph-chart');
    function mark(tag,attrs,text){
      const n=document.createElementNS(svg.namespaceURI,tag);
      for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);
      if(text!==undefined)n.textContent=text;svg.append(n);return n;
    }
    const vals=p.series.flatMap(s=>s.points.map(pt=>pt[1]));
    const high=Math.max(-20,Math.ceil(Math.max(...vals)/10)*10);
    const low=Math.min(-110,Math.floor(Math.min(...vals)/10)*10);
    const y=v=>20+160*(high-v)/(high-low),x=t=>65+461*t/duration;
    const levels=[high];
    for(let v=high-20;v>low;v-=20)if(y(low)-y(v)>21)levels.push(v);
    levels.push(low);
    for(const v of levels){
      mark('line',{x1:65,x2:526,y1:y(v),y2:y(v),stroke:'currentColor',opacity:0.19});
      mark('text',{x:54,y:y(v)+6,fill:'currentColor','text-anchor':'end'},v);
    }
    for(const t of (duration>=2?[0,Math.floor(duration/2),duration]:[0,duration])){
      const anchor=t===0?'start':t===duration?'end':'middle';
      mark('text',{x:x(t),y:214,'text-anchor':anchor,fill:'currentColor'},Number(t.toFixed(3))+'s');
    }
    panel.append(svg);
    const guide=mark('line',{y1:12,y2:182,stroke:'currentColor','stroke-width':1.5,'stroke-dasharray':'3 3'});
    const inspect=el('label'),slider=el('input'),time=el('span'),readings=el('output');
    slider.type='range';slider.min=0;slider.max=lastSecond;slider.value=0;slider.step=1;
    slider.setAttribute('aria-label','Elapsed second in '+p.label);
    inspect.append(time,slider);panel.append(inspect,readings);
    const controls=el('div'),traces=[];panel.append(controls);
    function update(){
      const t=Number(slider.value);
      time.textContent='Inspect second '+t;
      guide.setAttribute('x1',x(t));guide.setAttribute('x2',x(t));
      const parts=[];
      for(const {show,name,points} of traces){
        if(!show.checked)continue;
        const pt=points.get(t);
        parts.push(name+' · '+(pt?pt[1].toFixed(1)+' dBm · n='+pt[2]:'no sample'));
      }
      readings.replaceChildren(...(parts.length?parts:['Select a trace to inspect.']).map(text=>el('span',text)));
    }
    slider.oninput=update;
    svg.onclick=event=>{
      const point=svg.createSVGPoint();point.x=event.clientX;point.y=event.clientY;
      const px=point.matrixTransform(svg.getScreenCTM().inverse()).x;
      slider.value=Math.max(0,Math.min(lastSecond,Math.round((px-65)*duration/461)));update();
    };
    p.series.forEach((s,i)=>{
      const color=['#73caff','#efad57','#81dbc3','#db93ff','#ff879a','#b3bdff'][i%6];
      const layer=mark('g',{});let last;
      const name=s.role+' · '+labelFor(s);
      for(const [t,mean,n] of s.points){
        const cx=x(t),cy=y(mean);
        if(last&&t===last.t+1)layer.append(mark('line',{x1:last.x,y1:last.y,x2:cx,y2:cy,stroke:color,'stroke-width':1.5}));
        const dot=mark('circle',{cx,cy,r:2.6,fill:color});layer.append(dot);
        dot.append(mark('title',{},name+' · '+t+'s · '+mean.toFixed(1)+' dBm · n='+n));
        last={t,x:cx,y:cy};
      }
      const label=el('label'),show=el('input');show.type='checkbox';show.checked=true;
      traces.push({show,name,points:new Map(s.points.map(point=>[point[0],point]))});
      show.onchange=()=>{layer.setAttribute('visibility',show.checked?'visible':'hidden');update();};
      label.append(show,el('span',' ● '+name));label.lastChild.style.color=color;
      const box=el('p');box.append(label);controls.append(box);
      const level=s.missing?'No observations':'n='+s.n+' · raw median '+s.median+' dBm · '+s.min+'…'+s.max+
        ' · Δ '+(s.delta===null?'unknown':s.delta+' dB')+' · '+s.bins+' occupied 10s bins · final lag '+s.lag_ms/1000+'s · longest gap '+s.max_gap_ms/1000+'s';
      box.append(el('span',level+(s.stale?' · stale':'')+(!s.supported?' · limited support':'')+
        (s.shifted?' · reference shifted':'')));
    });
    update();
  }
  function phases(root,trials){
    for(const trial of trials||[]){
      root.append(el('h3',trial.timed?'Timed isolation':'Marked isolation'),el('p',trial.method+' Select the traces to compare. A cue cannot confirm movement.'));
      for(const p of trial.phases)phasePlot(root,p);
    }
  }
  function trendView(root,signal,id){
    if(!signal)return;
    const box=el('section');box.className='ph-trend';root.append(box);
    box.append(el('h3','Saved signal history'));
    if(signal.points){
      const label=el('label','Rolling median '), select=el('select');
      for(const seconds of [10,30,60,120,180])select.add(new Option(seconds+' seconds',seconds));
      select.value=signal.window;label.append(select);box.append(label);
      select.onchange=async()=>{
        select.disabled=true;
        try{
          const r=await request('record',{id,signal_window:select.value});
          const fragment=document.createDocumentFragment();
          trendView(fragment,r.signal_trend,id);box.replaceWith(fragment);
        }catch(e){select.disabled=false;box.append(el('p',e.message));}
      };
      if(signal.points.length){
        const canvas=el('canvas');canvas.setAttribute('role','img');
        canvas.setAttribute('aria-label','Measured dBm in blue, rolling median in green. Gaps have no connecting lines.');
        box.append(canvas);
        const seek=el('input'), readout=el('output'), data=signal.points;
        seek.type='range';seek.min=0;seek.max=data.length-1;seek.value=seek.max;
        seek.setAttribute('aria-label','Inspect measured signal samples');
        readout.setAttribute('aria-live','polite');box.append(seek,readout);
        const low=Math.min(-105,signal.total.low-4),high=Math.max(-25,signal.total.high+4);
        function paint(){
          const [t,v,median,cut]=data[Number(seek.value)];
          readout.textContent=stamp(t)+' · '+v+' dBm · '+(median===null?'median pending':'median '+median+' dBm')
              +(cut?' · after gap':'');
          seek.setAttribute('aria-valuetext',readout.textContent);
          const w=canvas.clientWidth,h=canvas.clientHeight;
          if(!w||!h)return;
          const scale=Math.min(3,window.devicePixelRatio||1);
          canvas.width=Math.round(w*scale);canvas.height=Math.round(h*scale);
          const c=canvas.getContext('2d');c.scale(scale,scale);
          const x=time=>44+(time-signal.end+signal.span)*(w-56)/signal.span;
          const y=level=>10+(high-level)*(h-40)/(high-low);
          c.font='14px sans-serif';c.lineWidth=1;
          for(let level=-100;level<=-40;level+=20){
            c.fillStyle='#c2cfdd';c.fillText(String(level),4,y(level)+5);c.strokeStyle='#385368';
            c.beginPath();c.moveTo(44,y(level));c.lineTo(w-12,y(level));c.stroke();
          }
          for(const [at,,gap] of signal.marks){
            c.fillStyle=gap?'#f6b95f':'#647e91';c.fillRect(x(at),10,1.5,h-40);
          }
          c.fillStyle='#9dcffa';
          for(const [at,raw] of data)c.fillRect(x(at)-1.5,y(raw)-1.5,3,3);
          c.beginPath();c.lineWidth=2;c.strokeStyle='#56dda5';let drawing=false;
          for(const [at,,mid,breakHere] of data){
            if(breakHere||mid===null)drawing=false;
            if(mid===null)continue;
            if(drawing)c.lineTo(x(at),y(mid));else c.moveTo(x(at),y(mid));
            drawing=true;
          }
          c.stroke();c.strokeStyle='#fff';c.beginPath();c.arc(x(t),y(v),5,0,2*Math.PI);c.stroke();
          c.fillStyle='#c2cfdd';c.fillText('−6 min',44,h-8);c.textAlign='right';
          c.fillText('Record time',w-12,h-8);
        }
        seek.oninput=paint;new ResizeObserver(paint).observe(canvas);paint();
        box.append(el('p','Blue samples in dBm · green rolling median · white ring selects a sample · amber interruptions or motion. Blank time has no usable samples.'));
      }
    }
    for(const line of signal.lines)box.append(el('p',line));
  }
  async function details(root,id){
    try{const r=await request('record',{id});const pre=el('pre',JSON.stringify(r.original,null,2));root.replaceChildren();
      interpretation(root,r.interpretation);
      if(r.dwell)root.append(el('p',r.dwell.line));
      for(const line of r.history_notes||[])root.append(el('p',line));
      for(const line of r.environment?.lines||[])root.append(el('p',line));
      trendView(root,r.signal_trend,id);
      const a=r.nearby_samples;
      if(a){
        if(!r.signal_trend)root.append(el('p','Same survey, site and receiver · up to 5 minutes through this reading · raw median '+
          (a.n?a.median+' dBm · n='+a.n:'unavailable')+(a.truncated?' · limited to last 256 readings':'')));
        if(a.formats.length)root.append(disclosure('Earlier labels on this address · '+a.checked+' samples checked',
          a.formats.map(x=>stamp(x.measured)+' · '+x.title+' · #'+x.id)));
      }
      if(r.evidence)root.append(el('p',r.evidence));
      if(r.broadcast_fields?.length){
        const fields=el('details');
        fields.append(el('summary','Other broadcast fields'),el('pre',r.broadcast_fields.join('\n')));
        root.append(fields);
      }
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
        if(!collector)get('ph-coverage').append(el('p','Historical Pocket journal · '+fmt(result.usb_packets)+' USB packet rows. Normalized LoRa rows are separate. Relay bytes are ambiguous. Signal describes the receiving link. Select one session for measurement intervals. Quiet time can include scheduled pauses.'));
        for(const line of result.broadcast_lines||[])get('ph-coverage').append(el('p',line));
        for(const line of result.receiver_lines||[])get('ph-coverage').append(el('p',line));
        if(result.dwell_lines?.length)get('ph-coverage').append(
          disclosure('Channel timing · requested and recorded listening',result.dwell_lines));
        if(result.ble_wifi_lines?.length)get('ph-coverage').append(
          disclosure('BLE readings during native Wi-Fi',result.ble_wifi_lines));
        const receipt=result.capture;
        for(const line of result.coverage_lines||[])get('ph-coverage').append(el('p',line));
        if(receipt){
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
          const timing=x.minutes==null?'':' · '+fmt(x.minutes)+' journal minutes with measurements · largest gap '+gap;
          const range=(first,last)=>stamp(first)+' — '+stamp(last);
          const selected='clock_first' in x?range(x.clock_first,x.clock_last):range(x.first,x.last);
          const journal=range(x.first,x.last);
          const extra=selected===journal?'':' · Original journal '+journal;
          const z=button(x.source+' · '+x.category+' · '+fmt(x.rows)+' · '+selected+extra+timing,()=>{f.elements.source.value=x.source;f.elements.category.value=x.category;page=0;load();});get('ph-coverage').append(z);}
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
      for(const row of o.rows){
        const kind=row.kind==='field_run'?'Field survey'+(row.field_source?' · '+row.field_source:''):
          row.kind==='receiver_run'?'Receiver survey':row.kind;
        const label=stamp(row.started)+' · '+kind+' · '+(row.antenna||row.site||'Unassigned');
        root.append(button(label+(row.gps_summary?' · '+row.gps_summary:'')+(row.coverage_note?' · '+row.coverage_note:''),()=>{
        f.reset();installation=row.installation;f.elements.session.value=row.session;page=0;
        if(review)location.hash='/pocket/explore';else load();}));}
      if(!o.rows.length)root.append(el('p','No survey summaries started in this interval.'));
      if(n>0)get('ph-pages').append(button('Previous surveys',()=>surveys(n-1)));
      if(o.more)get('ph-pages').append(button('More surveys',()=>surveys(n+1)));
    }catch(e){if(token===generation)root.textContent=e.message;}
  }
  async function equipment(view='cameras'){
    const token=++generation, root=get('ph-records');
    for(const id of ['ph-coverage','ph-timeline','ph-route','ph-pages','ph-records'])get(id).replaceChildren();
    get('ph-state').textContent='Known equipment · private history across saved surveys';
    const label=el('label','Show '), choose=el('select');
    for(const [key,name] of [['cameras','Owner-confirmed cameras'],['setup','Setup history'],
        ['claims','Self-reported camera types on known interfaces'],['range','Measured calibrations'],
        ['corrected','Withdrawn evidence']])choose.add(new Option(name,key));
    choose.value=view;choose.onchange=()=>equipment(choose.value);label.append(choose);root.append(label);
    root.append(el('p','Review links and correct evidence in Pocket → Known equipment. Setup signals stay historical. A product type alone cannot identify a physical camera.'));
    try{
      const report=await request('equipment',{view});if(token!==generation)return;
      if(report.incomplete)root.append(el('p','Incomplete evidence withheld. Check sync coverage.'));
      if(!report.rows.length)root.append(el('p','No matching shared evidence. A missing report does not establish absence.'));
      for(const r of report.rows){
        const item=disclosure(r.title,r.lines);item.className='ph-record';
        if(r.record){
          const content=el('div');
          item.append(button('Original observation',()=>details(content,r.record)),content);
        }
        root.append(item);
      }
    }catch(e){if(token===generation)root.append(el('p',e.message));}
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
    const id=++opening;
    review=sub==='review';
    if(review)collector='';
    if(window.PocketStations && get('ph-store')){
      get('ph-stations').hidden=review;
      if(!review)window.PocketStations.open(request,collector,choice=>{
        collector=choice;generation++;page=0;installation='';get('ph-form').reset();
        get('ph-form').elements.clock.value=choice?'journal':'recording';
        for(const k of ['ph-records','ph-pages','ph-coverage','ph-timeline','ph-route'])get(k).replaceChildren();
        open('explore');
      });
      for(const k of ['ph-preview','ph-equipment','ph-native'])if(get(k))get(k).hidden=!!collector;
    }
    if(!initialized){initialized=true;
      if(get('ph-preview-check'))get('ph-preview-check').onclick=readPreview;
      if(get('ph-equipment'))get('ph-equipment').onclick=()=>equipment();
      get('ph-native').onclick=()=>nativeFiles();get('ph-surveys').onclick=()=>surveys();get('ph-form').onsubmit=e=>{e.preventDefault();page=0;load();};
      get('ph-clear').onclick=()=>{get('ph-form').reset();if(collector)get('ph-form').elements.clock.value='journal';page=0;installation='';load();};}
    try{
      {const o=await request('options'); if(id!==opening)return;
        select('source',[...new Set(o.coverage.map(x=>x.source))].map(x=>[x,x]));
        select('category',[...new Set(o.coverage.map(x=>x.category))].map(x=>[x,x]));
        select('site',Object.entries(o.sites));select('receiver',o.receivers.map(x=>[x,x]));
        const status=o.sync.outcome||o.refresh[0]?.outcome||'historical checkpoint';
        get('ph-sync').textContent='Station sync · '+status+' · last verified '+stamp(o.sync.last_success_ms||o.refresh[0]?.last_success)+'. USB packets and their LoRa copies are separate journal rows.';
        if(collector)get('ph-sync').textContent=collector+' · managed station originals only. Counts may overlap the primary sync.';
        const measurements=Object.entries(o.latest_measurements||{});
        if(measurements.length)get('ph-sync').append(el('br'),el('span',
          'Latest measurements · '+measurements.map(([source,t])=>source+' '+stamp(t)).join(' · ')));}
      page=0;await load();
    }catch(e){get('ph-state').replaceChildren(el('span',e.message+' '),button('Retry',()=>open(sub)));}
  }
  window.PocketHistoryView={open,interpretation};
})();
