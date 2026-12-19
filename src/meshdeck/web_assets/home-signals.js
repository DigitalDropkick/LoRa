(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const kinds = {wifi:'Wi-Fi access points', ble:'Bluetooth LE', classic:'Bluetooth Classic',
    lora:'LoRa node', network_client:'LAN client', bt_controller:'Bluetooth controller', bt_pairing:'Saved pairing'};
  const stamp = t => new Date(t).toLocaleString('en-US',{timeZone:'America/New_York',dateStyle:'medium',timeStyle:'short'});
  const spotTime = t => new Date(t).toLocaleTimeString('en-US',{timeZone:'America/New_York',timeZoneName:'short',hour12:false});
  const time = t => new Date(t).toLocaleTimeString('en-US',{timeZone:'America/New_York',hour12:false});
  const dayTitle = (day,opts) => new Date(day+'T12:00:00Z').toLocaleDateString('en-US',{timeZone:'America/New_York',...opts});
  const fmt = n => n.toLocaleString();
  const node = (tag,text,cls) => { const n=document.createElement(tag); if(text!==undefined)n.textContent=text; if(cls)n.className=cls; return n; };
  const button = (text,action) => { const b=node('button',text); b.type='button'; b.onclick=action; return b; };
  const note = text => node('p',text,'caption');
  const svgEl = (type,attrs) => {const n=document.createElementNS('http://www.w3.org/2000/svg',type);
    for(const [k,v] of Object.entries(attrs)) n.setAttribute(k,v); return n;};
  async function read(kind,params={},signal) {
    const response=await fetch('/api/pocket/'+kind+'?'+new URLSearchParams(params),{cache:'no-store',signal});
    if(!response.ok) throw Error(response.status===503?'The station history index is unavailable. Check Pocket sync and retry.':
      'The station could not read that selection ('+response.status+').');
    return response.json();
  }
  let savedWalk, active=false, timer=0, request, day='', page=0, last, init=false;
  function readWalkLink(){
    const query=new URLSearchParams(location.hash.split('?')[1]||'');
    const raw=['record','at','near','away','returned'].map(k=>query.get(k));
    if(raw.some(x=>!x||!/^\d{1,15}$/.test(x)))return null;
    const [id,at,...times]=raw.map(Number);
    const scope=query.get('scope')||'session';
    return ['session','cycle'].includes(scope)&&id>0&&times[1]-times[0]>=10000&&times[2]-times[1]>=10000?{id,at,times,scope}:null;
  }
  async function restoreWalk(saved){
    const root=$('hs-saved-walk');root.hidden=false;root.textContent='Opening the saved receiver comparison…';
    try{const r=await read('home-trace',{id:saved.id,at:saved.at,scope:saved.scope});
      if(!active||saved!==savedWalk)return;
      walk(root,r,(at,scope=saved.scope)=>restoreWalk(savedWalk={...saved,at,scope,times:[]}),saved.id,saved.times);
      root.prepend(node('h3','Saved comparison'));
    }catch(e){if(saved===savedWalk)root.textContent=e.message;}
  }
  function params(){const f={days:$('hs-days').value,protocol:$('hs-protocol').value,group:$('hs-group').value,page};
    if($('hs-end').value)f.end=$('hs-end').value;
    if(day)f.day=day;return f;}
  function controls(){
    for(const id of ['hs-days','hs-end']) $(id).onchange=()=>{day='';page=0;load();};
    for(const id of ['hs-protocol','hs-group']) $(id).onchange=()=>{page=0;load();};
    $('hs-refresh').onclick=()=>load();
    $('hs-roster').ontoggle=()=>{if($('hs-roster').open)roster();};
  }
  async function load(quiet=false){
    if(!active)return;
    request?.abort(); request=new AbortController(); const own=request;
    if(!quiet&&!last)$('hs-state').textContent='Reading the synced Home history…';
    try{
      const r=await read('home-signals',params(),own.signal); if(!active||request!==own)return;
      if(!r.ready){$('hs-main').hidden=true;$('hs-state').textContent='Waiting for the first Home history sync.';return;}
      $('hs-state').textContent='Private Pocket history · Eastern time · '+(r.sync?'last successful sync '+stamp(r.sync):'sync time unavailable');
      $('hs-main').hidden=false;
      if(!quiet||!last||last.sync!==r.sync){
        // A background refresh must leave an open reading or controlled comparison in place.
        charts(r); if(!quiet||!$('hs-list details[open]')) readings(r);
        if($('hs-roster').open)roster();
      }
      last=r;
    }catch(e){if(!active||own.signal.aborted)return; $('hs-state').replaceChildren(
      node('span',(last?'Showing the last loaded history. ':'')+e.message+' '),button('Retry',()=>load()));}
  }
  function charts(r){
    const root=$('hs-charts'); root.replaceChildren();
    for(const [proto,values] of Object.entries(r.series)){
      const panel=node('article',undefined,'hs-lane card');
      const h=node('h4',kinds[proto]); panel.append(h);
      const chart=node('div',undefined,'hs-bars'); const peak=Math.max(1,...values.map(v=>v?v.first+v.returning:0));
      values.forEach((v,i)=>{
        const d=r.calendar[i], label=dayTitle(d,{month:'short',day:'numeric'});
        const b=button('',()=>{day=d;page=0;$('hs-protocol').value=proto;$('hs-group').value='all';load().then(()=>$('hs-date').scrollIntoView({block:'start'}));});
        b.className='hs-day'; b.dataset.day=d; b.dataset.protocol=proto;
        b.setAttribute('aria-pressed',String(d===r.selected&&($('hs-protocol').value==='all'||$('hs-protocol').value===proto)));
        const total=v?v.first+v.returning:0;
        const description=label+' · '+kinds[proto]+' · '+(v?fmt(v.first)+' first seen, '+fmt(v.returning)+' returning':'no qualifying readings');
        b.setAttribute('aria-label',description);b.title=description;
        b.append(node('strong',v?fmt(total):'—'));
        const svg=svgEl('svg',{viewBox:'0 0 24 72',preserveAspectRatio:'none','aria-hidden':'true'});
        if(v){
          const a=70*v.returning/peak, f=70*v.first/peak;
          svg.append(svgEl('rect',{x:2,y:72-a,width:20,height:a,class:'hs-fill-repeat'}),
                     svgEl('rect',{x:2,y:72-a-f,width:20,height:f,class:'hs-fill-first'}));
        }
        b.append(svg,node('small',label)); chart.append(b);
      });
      panel.append(chart);root.append(panel);
    }
  }
  function readings(r){
    $('hs-date').textContent='Day review · '+dayTitle(r.selected,{weekday:'short',month:'short',day:'numeric',year:'numeric'});
    const counts=$('hs-counts');counts.replaceChildren();
    for(const [key,label] of [['all','Observed'],['first','First seen here'],['expected','Expected here'],['mine','Confirmed mine']]){
      const b=button('',()=>{$('hs-group').value=key;page=0;load();});b.append(node('strong',fmt(r.counts[key])),node('span',label));counts.append(b);
    }
    const root=$('hs-list');root.replaceChildren();
    if(!r.rows.length)root.append(note(r.counts.all?'No addresses match this selection.':'No qualifying readings for this radio selection and date.'));
    for(const row of r.rows){
      const box=node('details',undefined,'hs-reading'), head=node('summary');
      const title=node('span');title.append(node('strong',row.name||row.address),node('small',kinds[row.protocol]+(row.name?' · '+row.address:'')));
      const flags=node('span',row.new?'First seen here':'Returning',row.new?'hs-badge hs-new':'hs-badge');
      const context=node('span',row.mine?'Confirmed mine':row.status,'hs-label');
      if(row.interpretation)title.append(node('small',row.interpretation.title+' · '+row.interpretation.level));
      head.append(title,flags,context);
      const body=node('div',undefined,'hs-reading-body');
      body.append(note((row.expected?'Expected at Home':'Outside the saved Home expectations')+(row.site_label?' · '+row.site_label:'')+' · first recorded here '+row.first_day+
        ' · '+fmt(row.samples)+' saved readings on this date · '+time(row.first_ms)+'–'+time(row.last_ms)+' ET.'));
      const tools=node('div',undefined,'hs-toolbar'),out=node('div');
      tools.append(button('Compare three stops',()=>recordings(out,row.evidence_id,0)),
        button('Original reading',async()=>{out.textContent='Reading evidence…';try{const v=await read('record',{id:row.evidence_id});out.replaceChildren(node('pre',JSON.stringify(v.original,null,2)));}catch(e){out.textContent=e.message;}}));
      if(row.interpretation)window.PocketHistoryView?.interpretation(body,row.interpretation);
      body.append(tools,out);box.append(head,body);root.append(box);
    }
    const pages=$('hs-pages');pages.replaceChildren();
    if(r.page)pages.append(button('Previous addresses',()=>{page=r.page-1;load();}));
    if(r.more)pages.append(button('More addresses',()=>{page=r.page+1;load();}));
  }
  async function roster(){
    const root=$('hs-roster-body');if(!root.childNodes.length)root.textContent='Reading equipment…';
    try{
      const data=await read('home-roster');root.replaceChildren(note(fmt(data.expected)+' radio interfaces are explicitly expected at Home. Dates below refer to the three charted radio types.'));
      const label=node('label','Equipment filter '),filter=node('select'),list=node('div');
      for(const [value,text] of [['all','All registered equipment and expectations'],['expected','Expected at Home'],['missing','Verified interfaces outside Home baseline'],['mine','Confirmed mine'],['quiet','No interface enrolled']])filter.add(new Option(text,value));
      label.append(filter);root.append(label,list);
      function draw(){
        list.replaceChildren();
        for(const asset of data.rows){
          const selected=asset.interfaces.filter(x=>filter.value==='all'||
            (filter.value==='expected'&&x.expected)||(filter.value==='missing'&&!x.expected&&x.status==='verified equipment association')||
            (filter.value==='mine'&&x.mine));
          if(!selected.length&&!(filter.value==='all'||filter.value==='quiet'&&!asset.interfaces.length))continue;
          const item=node('details',undefined,'hs-reading'),title=node('summary');
          title.append(node('strong',asset.name||asset.interfaces[0]?.address||'Unnamed equipment'),
            node('span',asset.interfaces.filter(x=>x.expected).length+' / '+asset.interfaces.length+' expected','hs-label'));
          item.append(title);
          if(!asset.interfaces.length)item.append(note('No radio interfaces enrolled.'));
          for(const x of selected)item.append(note((kinds[x.protocol]||x.protocol)+' · '+x.address+' · '+x.status+
            (x.mine?' · confirmed mine':'')+' · '+(x.expected?'expected at Home':'outside Home expectations')+
            (x.site_label?' · '+x.site_label:'')+(['wifi','ble','classic'].includes(x.protocol)?' · '+x.days+' recorded Home days':'')));
          list.append(item);
        }
        if(!list.childNodes.length)list.append(note('No equipment matches this filter.'));
      }
      filter.onchange=draw;draw();
    }catch(e){root.replaceChildren(note(e.message),button('Retry roster',roster));}
  }
  async function recordings(root,id,page){
    const panel=node('div');root.replaceChildren(panel);panel.textContent='Finding saved surveys for this exact interface…';
    try{
      const result=await read('home-recordings',{id,page}); if(!panel.isConnected)return;panel.replaceChildren();
      if(!result.rows.length){panel.append(note('No timed Home surveys contain individually measured readings for this address.'));return;}
      const select=node('select');select.setAttribute('aria-label','Recording and receiver');
      for(const r of result.rows)select.add(new Option(stamp(r.first_ms)+' · '+r.source+' · '+fmt(r.samples)+' readings · '+r.session.slice(-8),r.id));
      const body=node('div'); const open=async (at,scope='session')=>{
        const t=node('div');body.replaceChildren(t);t.textContent='Loading measured signal…';
        try{const args={id:select.value,scope};if(at!=null)args.at=at;const trace=await read('home-trace',args);if(t.isConnected)walk(t,trace,open,Number(select.value));}
        catch(e){t.textContent=e.message;}
      };
      const toolbar=node('div',undefined,'hs-toolbar');toolbar.append(select);
      if(page)toolbar.append(button('Newer surveys',()=>recordings(root,id,page-1)));
      if(result.more)toolbar.append(button('Older surveys',()=>recordings(root,id,page+1)));
      panel.append(toolbar,body);select.onchange=()=>open();await open();
    }catch(e){panel.textContent=e.message;}
  }
  function median(a){const b=[...a].sort((x,y)=>x-y),m=Math.floor(b.length/2);
    return b.length%2?b[m]:(b[m-1]+b[m])/2;}
  function walk(root,r,open,recordId,restore=[]){
    root.replaceChildren();
    if(r.reason){root.append(note(r.reason));return;}
    const nav=node('div',undefined,'hs-toolbar');
    if(r.previous!=null)nav.append(button('Earlier 15 minutes',()=>open(r.previous,r.scope)));
    if(r.next!=null)nav.append(button('Later 15 minutes',()=>open(r.next,r.scope)));
    if(r.scope==='cycle')nav.append(button('Show selected recording only',()=>open(r.start,'session')));
    else if(r.has_cycle_segments)nav.append(button('Compare across this collection cycle',()=>open(r.start,'cycle')));
    root.append(node('h4','Near → away → return'),note(r.source+' · '+stamp(r.start)+' · '+time(r.start)+'–'+time(r.end-1)+' ET'),nav);
    if(r.scope==='cycle'){
      const detail=node('details');detail.append(node('summary','Collection cycle · '+r.segments.length+' contributing recording segments'));
      for(const s of r.segments)detail.append(note(s.session+' · '+stamp(s.first_ms)+' · '+time(s.first_ms)+'–'+time(s.last_ms)+' ET'));
      root.append(detail);
    }
    if(!r.bins.length){root.append(note('No usable RSSI measurements in this section of the survey.'));return;}
    const levels=r.bins.map(b=>b[1]);const low=Math.floor(Math.min(...levels)/5)*5, high=Math.max(low+5,Math.ceil(Math.max(...levels)/5)*5);
    const svg=svgEl('svg',{viewBox:'0 0 600 120',class:'hs-trace',role:'img','aria-label':'Measured per-second receiver signal, '+low+' to '+high+' dBm. Gaps have no samples.'});
    for(const [at,level] of r.bins)svg.append(svgEl('circle',{cx:5+590*(at-Math.floor(r.start/1000)*1000)/Math.max(1000,r.end-Math.floor(r.start/1000)*1000),cy:113-105*(level-low)/(high-low),r:2,class:'hs-fill-repeat'}));
    root.append(svg,note('Measured scale '+low+' to '+high+' dBm. Choose the start of each 10-second stop you actually performed. Each dot is one measured second.'));
    const f=node('div',undefined,'hs-walk-inputs'),inputs=[];
    for(const label of ['Near','Away','Returned']){
      const wrap=node('label',label),select=node('select');select.add(new Option('Choose time…',''));
      for(const bin of r.bins)select.add(new Option(spotTime(bin[0]),bin[0]));
      inputs.push(select);wrap.append(select);f.append(wrap);
    }
    const feedback=node('div');feedback.setAttribute('role','status');root.append(f,feedback);
    const calculate=()=>{
      feedback.replaceChildren();if(inputs.some(x=>!x.value))return;
      const times=inputs.map(x=>Number(x.value));
      if(times[1]-times[0]<10000||times[2]-times[1]<10000){feedback.append(note('Choose three separate 10-second stops in the order you performed them.'));return;}
      const samples=times.map(t=>r.bins.filter(b=>b[0]>=t&&b[0]<t+10000));
      const med=samples.map(b=>median(b.map(x=>x[1])));
      for(let i=0;i<3;i++)feedback.append(note(['Near','Away','Returned'][i]+' · '+med[i]+' dBm median · '+samples[i].length+' measured seconds · '+fmt(samples[i].reduce((sum,b)=>sum+b[2],0))+' readings'));
      const link=node('a','Bookmark this comparison','report-action');
      const params=new URLSearchParams({record:recordId,at:r.start,near:times[0],away:times[1],returned:times[2]});
      if(r.scope==='cycle')params.set('scope','cycle');
      link.href='#/home-signals?'+params;feedback.append(link);
      if(samples.some(b=>b.length<3||b.at(-1)[0]-b[0][0]<3000)){feedback.append(note('Insufficient coverage. Hold each position longer or repeat with a more frequently advertising interface.'));return;}
      const noise=Math.max(0,...samples.map((b,i)=>median(b.map(x=>Math.abs(x[1]-med[i])))));
      const threshold=Math.max(6,2*noise);
      const agrees=med[0]-med[1]>=threshold&&med[2]-med[1]>=threshold;
      feedback.append(node('strong',agrees?'Consistent with your near–away–return test':'Inconclusive signal change'));
      feedback.append(note('Required change on each leg '+threshold.toFixed(1)+' dB, accounting for within-stop variability. Repeat with the same exact interface and confirm its independent record in Pocket.'));
    };
    for(const input of inputs)input.onchange=calculate;
    if(restore.length===3){
      inputs.forEach((input,i)=>{input.value=String(restore[i]);});
      if(inputs.every(x=>x.value))calculate();
      else feedback.append(note('The saved stop times are outside the available measurements.'));
    }
  }
  window.HomeSignals={
    open(){if(!init){controls();init=true;}active=true;savedWalk=readWalkLink();$('hs-saved-walk').hidden=!savedWalk;
      if(savedWalk)restoreWalk(savedWalk);load();clearInterval(timer);
      timer=setInterval(()=>{if(!document.hidden&&!$('hs-list details[open]')&&!$('hs-roster').open)load(true);},300000);},
    close(){active=false;request?.abort();clearInterval(timer);}
  };
})();
