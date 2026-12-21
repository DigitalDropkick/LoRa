'use strict';
(() => {
  const map=window.meshCoverage.map, layer=L.layerGroup().addTo(map);
  const el=k=>document.getElementById('bridge'+(k?'-'+k:''));
  const box=el(''), mode=el('mode'), origin=el('origin'), form=el('form'), result=el('result');
  const precise=$('map-precise');
  let points=[], picking=false, version=0, routed=false, choices='', startPosition='';
  const roof=L.layerGroup().addTo(map);
  function sharedPin(){
    roof.clearLayers();
    if(!state||!precise.checked||!box.classList.contains('hidden')||$('map-evidence').value!=='all')return;
    const shared=state.nodes.filter(n=>n.planning_source);
    const node=shared.find(n=>n.planning_source==='Home approximation');
    if(!node)return;
    const text=document.createElement('span');
    text.textContent=shared.map(n=>n.name).join(' + ')+' · shared home estimate';
    L.circleMarker([node.position.latitude,node.position.longitude],
      {radius:13,weight:2,color:'#ffd176',fill:false,interactive:false})
      .bindTooltip(text,{permanent:true,direction:'top',offset:[0,-12]}).addTo(roof);
  }
  map.on('meshdeck:render',e=>{
    sharedPin();
    const links=!e.showLinks?'Links hidden by filters':e.observedLinks==null?'Link data pending':
      e.observedLinks+' observed link'+(e.observedLinks===1?'':'s');
    el('evidence').textContent=e.radios+' mapped radio'+(e.radios===1?'':'s')+' · '+links;
    if(!box.classList.contains('hidden'))syncOrigins();
  });
  sharedPin();
  const manual=()=>mode.value==='chain';
  const say=text=>{
    result.textContent=text;
    el('live').querySelector('span').textContent=text;
  };
  const label=p=>p.map(x=>x.toFixed(5)).join(', ');
  function fold(on) {
    box.classList.toggle('folded',on);
    el('fold').setAttribute('aria-expanded',String(!on));
    el('fold').textContent=on?'Show':'Hide';
    box.scrollTop=0;
  }
  function pick(on){
    picking=on;
    el('live').hidden=!on||!manual();
    el('back').disabled=!points.length;
    box.parentElement.classList.toggle('bridge-picking',on);
    box.querySelector('strong').textContent=on?(mode.value==='route'?'Tap destination':points.length+' sites · Tap to add'):'Relay planner';
    fold(on);
    if(on)el('fold').textContent='Done';
  }
  function pin(p,name) {
    L.marker(p,{icon:L.divIcon({className:'bridge-pin',html:name,iconSize:[28,28]}),interactive:false}).addTo(layer);
  }
  // Anchor the dot at the exact endpoint. Offset its letter so a nearby relay
  // remains visible even at overview zoom.
  function endpoint(p,name){
    L.circleMarker(p,{radius:5,color:'#132435',weight:2,fillColor:'#79fbe5',
      fillOpacity:1,interactive:false}).addTo(layer).bindTooltip(name,{
        className:'bridge-endpoint',permanent:true,direction:name==='A'?'left':'right',
        offset:[name==='A'?-18:18,0]
      });
  }
  function reset(clear=false){
    el('last').hidden=!manual();
    el('help').textContent=({
      route:'Tap one endpoint. Search for the fewest clear hops using terrain and recent radio positions.',
      chain:'Tap each relay in order. Each leg starts at the previous pin. Choose Done to review or mark the last pin as the receiver.',
      sites:'Each site is checked independently from the same starting radio.',
      compass:'Find one candidate in each direction from the start.'
    })[mode.value];
    version++;
    form.removeAttribute('aria-busy');
    el('run').disabled=false;
    if(clear){points=[];el('finish').checked=false;}
    layer.clearLayers();
    points.forEach((p,i)=>pin(p,i+1));
    const compass=mode.value==='compass';
    el('pick').hidden=compass;
    el('undo').hidden=compass;
    el('undo').disabled=!points.length;
    el('back').disabled=!points.length;
    el('pick').textContent=manual()&&points.length?'Add sites':'Pick on map';
    if(manual()){
      say(points.length?'Calculate to check the chain.':'Tap the first repeater site.');
      return;
    }
    say(compass?'Search 63 sites per direction.':points.length?points.length+' selected. Calculate to compare.':'Choose a point on the map.');
  }
  function source(){
    const n=state?.nodes.find(n=>n.id===origin.value);
    el('start').value=n?.planning_height_m??2;
    el('source').textContent=n?.planning_source||'Reported position · Verify the pin before relying on it.';
  }
  function syncOrigins(){
    const rows=(state?.nodes||[]).filter(n=>finite(n.position?.latitude)&&finite(n.position?.longitude));
    rows.sort((a,b)=>Number(!!b.local)-Number(!!a.local)||a.name.localeCompare(b.name));
    const next=JSON.stringify(rows.map(n=>[n.id,n.name]));
    const selected=origin.value;
    if(next!==choices){
      choices=next;
      origin.replaceChildren(...rows.map(n=>new Option(n.name+' · '+n.id,n.id)));
      if(rows.some(n=>n.id===selected))origin.value=selected;
    }
    const p=rows.find(n=>n.id===origin.value)?.position;
    const position=JSON.stringify([origin.value,p?.latitude,p?.longitude]);
    if(startPosition!==position){
      if(!startPosition||origin.value!==selected){pick(false);source();reset(true);}
      else reset();
      startPosition=position;
    }
    el('wait').hidden=!!p;
    if(!p)el('wait').textContent=state?'No radio has a usable position yet.':'Waiting for radio positions…';
    el('precise').hidden=precise.checked||!p;
    form.hidden=result.hidden=!precise.checked||!p;
  }
  function hide(){
    pick(false);reset(true);box.classList.add('hidden');sharedPin();
  }
  function close(){
    hide();
    if(routed)location.replace('#/map');
  }
  function open(){
    for(const name of ['tools','layers']){
      $('map-'+name+'-panel').classList.add('hidden');
      $('map-'+name+'-btn').setAttribute('aria-expanded','false');
    }
    window.MeshPlanner?.syncMap('planning');
    $('map-tool-done').click();
    if(box.classList.contains('hidden'))startPosition='';
    box.classList.remove('hidden');sharedPin();
    pick(false);syncOrigins();
  }
  window.MeshBridge={route(active){
    if(active)open();
    else if(!box.classList.contains('hidden'))hide();
    routed=active;
  }};
  el('open').onclick=open;
  el('close').onclick=close;
  el('precise').onclick=()=>{if(!precise.checked)precise.click();};
  for(const id of ['map-clear','map-measure','map-site-mode']) $(id).addEventListener('click',close);
  precise.addEventListener('change',()=>{
    if(box.classList.contains('hidden'))return;
    if(!precise.checked){pick(false);reset(true);}
    syncOrigins();
  });
  el('fold').onclick=()=>{if(picking)pick(false);else fold(!box.classList.contains('folded'));};
  origin.onchange=()=>{startPosition='';syncOrigins();};
  mode.onchange=()=>reset(true);
  form.oninput=()=>reset();
  function undo(){
    points.pop();reset();
    if(manual()&&points.length)form.requestSubmit();
    if(picking)pick(true);
  }
  el('back').onclick=el('undo').onclick=undo;
  el('finish').onchange=()=>{if(points.length)form.requestSubmit();};
  function ready(){
    if(!precise.checked){say('Enable Layers → Show precise locations first.');return false;}
    return !form.hidden&&form.reportValidity();
  }
  el('pick').onclick=()=>{
    if(!ready())return;
    if(mode.value!=='route'&&points.length>=10){say('Ten sites selected. Undo to change the last one.');return;}
    pick(true);
  };
  map.on('click',e=>{
    if(!picking||!precise.checked||points.length>=10||form.hasAttribute('aria-busy'))return;
    if(manual()){
      const start=state.nodes.find(n=>n.id===origin.value)?.position;
      const prev=points.at(-1)||[start.latitude,start.longitude];
      if(map.distance(prev,e.latlng)<50){say('Move at least 50 m from the previous pin.');return;}
    }
    if(mode.value==='route')points=[];
    points.push([e.latlng.lat,e.latlng.lng]);
    reset();
    if(mode.value==='route'){pick(false);form.requestSubmit();}
    else {
      pick(points.length<10);
      if(manual())form.requestSubmit();
    }
  });
  const describe=s=>s.km+' km · '+s.verdict+(s.margin==null?'':' · '+s.margin+' m margin');
  function line(a,b,clear){
    L.polyline([a,b],{color:clear?'#55ded1':'#ffac58',weight:4,dashArray:'1 7',interactive:false}).addTo(layer);
  }
  function row(p,text,warn){
    const b=document.createElement('button');
    b.textContent=text+' · '+label(p);
    b.classList.toggle('warn',warn);
    b.onclick=()=>{fold(true);map.setView(p,16);};
    result.append(b);
  }
  function showChain(data){
    const broken=data.first_break;
    let from=data.origin;
    for(const [i,leg] of data.chain.entries()){
      const clear=leg.verdict==='clear';
      const color=leg.reachable?'#55ded1':clear?'#a8b3c3':'#ff945e';
      const name=(i||'A')+' → '+(i+1);
      const caption=name+' · '+describe(leg)+(clear&&!leg.reachable?' · isolated':'');
      L.polyline([from,leg.point],{color,weight:4,dashArray:'1 7'})
        .bindTooltip('Modeled · '+caption).addTo(layer);
      pin(leg.point,i+1);
      row(leg.point,caption+' · '+leg.height+' m antenna',!leg.reachable||leg.margin<1);
      from=leg.point;
    }
    const last=data.chain.at(-1);
    const summary=(broken?'Break at pin '+broken:'Clear through pin '+data.chain.length)+
      ' · Last leg '+describe(last)+(broken&&!last.reachable&&last.verdict==='clear'?' · isolated':'');
    const note=document.createElement('strong');
    note.textContent=summary;
    result.prepend(note);
    el('live').querySelector('span').textContent=summary;
    if(!picking)result.scrollIntoView({block:'nearest'});
  }
  function show(data){
    layer.clearLayers();
    endpoint(data.origin,'A');
    if(data.chain){result.replaceChildren();showChain(data);return;}
    const bounds=[data.origin];
    if(data.legs){
      const legs=data.legs;
      say((legs.length?(legs.length-1)+' repeaters · '+legs.length+' hops':'No clear chain found')+
        ' · '+data.km+' km · '+data.candidates+' sites including '+data.reported_sites+' reported positions. Direct path: '+describe(data.direct)+'.');
      let from=data.origin;
      legs.forEach((s,i)=>{
        const last=i===legs.length-1;
        line(from,s.point,true);if(last)endpoint(s.point,'B');else pin(s.point,i+1);
        bounds.push(s.point);
        row(s.point,(last?'Destination':'Relay '+(i+1))+' · '+describe(s)+(s.reported_site?' · reported location':''),s.margin<1);
        from=s.point;
      });
      if(!legs.length){
        endpoint(points[0],'B');bounds.push(points[0]);
        const reason=document.createElement('small');
        reason.textContent=data.unknown?'Some paths lack elevation data.':'No continuous clear route in the sampled area. Try a higher receiver or repeater, or move the destination.';
        result.append(reason);
      }
    } else {
      say('Potential gains over the start alone. Ranked by additional radio positions, then test points. Gold marks sites, green marks new clear points.');
      for(const r of data.rows){
        const s=r.site;
        if(!s){const note=document.createElement('span');note.textContent=r.label+' · No clear first hop among '+r.tested+' sites.';result.append(note);continue;}
        bounds.push(s.point);
        pin(s.point,r.label.slice(0,2));
        line(data.origin,s.point,s.verdict==='clear');
        for(const p of s.added){
          bounds.push(p);
          L.circleMarker(p,{radius:4,weight:1,color:'#72ef9d',fillOpacity:.85,interactive:false}).addTo(layer);
        }
        row(s.point,r.label+' · '+describe(s)+' · +'+s.new_radios+'/'+r.radios+' radio positions · +'+s.added.length+'/50 test points',s.verdict!=='clear'||s.margin<1);
      }
    }
    const note=document.createElement('small');
    note.textContent=data.checked+' terrain paths · '+data.unknown+' unknown. '+(data.legs?'Search from both ends with side paths and short final hops. Recent LoRa positions are candidates only.':'Compared with up to 20 nearest positioned radios heard over LoRa in 7 days per sector, including relays.')+' Margins below 1 m are fragile.';
    result.append(note);
    if(bounds.length>1) map.fitBounds(bounds,{paddingTopLeft:[map.getSize().x>720?395:54,90],paddingBottomRight:[54,50],maxZoom:16});
    result.scrollIntoView({block:'nearest'});
  }
  form.onsubmit=async e=>{
    e.preventDefault();
    if(!ready())return;
    if(!points.length&&mode.value!=='compass'){pick(true);return;}
    const id=++version;
    const query=new URLSearchParams({origin:origin.value,mode:manual()&&el('finish').checked?'finish':mode.value,start_height:el('start').value,mast:el('mast').value,end_height:el('end').value,limit:el('limit').value});
    points.forEach(p=>query.append('point',p.join(',')));
    form.setAttribute('aria-busy','true');el('run').disabled=true;
    say(mode.value==='route'?'Searching from both ends for the fewest clear hops…':'Checking terrain paths…');
    try{
      const data=await MeshReports.get('/api/bridge?'+query,{timeout:90000,ttl:0});
      if(id===version)show(data);
    }catch(error){if(id===version)say(error.message);}
    finally{if(id===version){form.removeAttribute('aria-busy');el('run').disabled=false;}}
  };
})();
