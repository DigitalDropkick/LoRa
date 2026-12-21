'use strict';
(() => {
  const map=window.meshCoverage.map, layer=L.layerGroup().addTo(map);
  const el=k=>document.getElementById('bridge'+(k?'-'+k:''));
  const box=el(''), mode=el('mode'), origin=el('origin'), form=el('form'), result=el('result');
  const precise=$('map-precise');
  let points=[], picking=false, version=0;
  const roof=L.layerGroup().addTo(map);
  function sharedPin(){
    roof.clearLayers();
    if(!state||!precise.checked||$('map-evidence').value!=='all')return;
    const shared=state.nodes.filter(n=>n.planning_source);
    const node=shared.find(n=>n.planning_source==='Home approximation');
    if(!node)return;
    const text=document.createElement('span');
    text.textContent=shared.map(n=>n.name).join(' + ')+' · shared home estimate';
    L.circleMarker([node.position.latitude,node.position.longitude],
      {radius:13,weight:2,color:'#ffd176',fill:false,interactive:false})
      .bindTooltip(text,{permanent:true,direction:'top',offset:[0,-12]}).addTo(roof);
  }
  map.on('meshdeck:render',sharedPin);
  sharedPin();
  const say=text=>{result.textContent=text;};
  const label=p=>p.map(x=>x.toFixed(5)).join(', ');
  function fold(on) {
    box.classList.toggle('folded',on);
    el('fold').textContent=on?'Show':'Hide';
  }
  function pick(on){
    picking=on;
    box.parentElement.classList.toggle('bridge-picking',on);
    box.querySelector('strong').textContent=on?(mode.value==='route'?'Tap destination':points.length+' sites · Tap to add'):'Relay planner';
    fold(on);
  }
  function pin(p,name) {
    L.marker(p,{icon:L.divIcon({className:'bridge-pin',html:name,iconSize:[28,28]}),interactive:false}).addTo(layer);
  }
  function reset(clear=false){
    version++;
    form.removeAttribute('aria-busy');
    el('run').disabled=false;
    if(clear) points=[];
    layer.clearLayers();
    points.forEach((p,i)=>pin(p,i+1));
    const compass=mode.value==='compass';
    el('pick').hidden=compass;
    el('undo').hidden=compass;
    el('undo').disabled=!points.length;
    say(compass?'Search 63 sites per direction.':points.length?points.length+' selected. Calculate to compare.':'Choose a point on the map.');
  }
  function source(){
    const n=state?.nodes.find(n=>n.id===origin.value);
    el('start').value=n?.planning_height_m??2;
    el('source').textContent=n?.planning_source||'Reported position · Verify the pin before relying on it.';
  }
  function close(){
    pick(false);reset(true);box.classList.add('hidden');
  }
  el('open').onclick=()=>{
    $('map-tools-btn').click();
    $('map-tool-done').click();
    const rows=(state?.nodes||[]).filter(n=>finite(n.position?.latitude)&&finite(n.position?.longitude));
    rows.sort((a,b)=>Number(!!b.local)-Number(!!a.local)||a.name.localeCompare(b.name));
    origin.replaceChildren(...rows.map(n=>new Option(n.name+' · '+n.id,n.id)));
    box.classList.remove('hidden');
    pick(false);reset(true);source();
    el('precise').hidden=precise.checked;
    if(!precise.checked) say('Enable Layers → Show precise locations to plan on this private screen.');
  };
  el('close').onclick=close;
  el('precise').onclick=()=>{if(!precise.checked)precise.click();reset();};
  for(const id of ['map-clear','map-measure','map-site-mode']) $(id).addEventListener('click',close);
  precise.addEventListener('change',()=>{el('precise').hidden=precise.checked;if(!precise.checked)close();});
  el('fold').onclick=()=>{if(picking)pick(false);else fold(!box.classList.contains('folded'));};
  origin.onchange=()=>{source();reset(true);};
  mode.onchange=()=>reset(true);
  form.oninput=()=>reset();
  el('undo').onclick=()=>{points.pop();reset();};
  function ready(){
    if(!precise.checked){say('Enable Layers → Show precise locations first.');return false;}
    return form.reportValidity();
  }
  el('pick').onclick=()=>{if(ready())pick(true);};
  map.on('click',e=>{
    if(!picking||!precise.checked)return;
    if(mode.value==='route')points=[];
    points.push([e.latlng.lat,e.latlng.lng]);
    reset();
    if(mode.value==='route'){pick(false);form.requestSubmit();}
    else pick(points.length<10);
  });
  const describe=s=>s.km+' km · '+s.verdict+(s.margin==null?'':' · '+s.margin+' m margin');
  function line(a,b,clear){
    L.polyline([a,b],{color:clear?'#55ded1':'#ffac58',weight:3,dashArray:clear?null:'5 5',interactive:false}).addTo(layer);
  }
  function row(p,text,warn){
    const b=document.createElement('button');
    b.textContent=text+' · '+label(p);
    b.classList.toggle('warn',warn);
    b.onclick=()=>{fold(true);map.setView(p,16);};
    result.append(b);
  }
  function show(data){
    layer.clearLayers();
    pin(data.origin,'A');
    const bounds=[data.origin];
    if(data.legs){
      const legs=data.legs;
      say((legs.length?(legs.length-1)+' repeaters · '+legs.length+' hops':'No clear chain found')+
        ' · '+data.km+' km · '+data.candidates+' candidate sites. Direct path: '+describe(data.direct)+'.');
      let from=data.origin;
      legs.forEach((s,i)=>{
        const last=i===legs.length-1;
        line(from,s.point,true);pin(s.point,last?'B':i+1);
        bounds.push(s.point);
        row(s.point,(last?'Destination':'Relay '+(i+1))+' · '+describe(s),s.margin<1);
        from=s.point;
      });
      if(!legs.length){pin(points[0],'B');bounds.push(points[0]);line(from,points[0],false);}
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
    note.textContent=data.checked+' terrain paths · '+data.unknown+' unknown. '+(data.legs?'Fewest clear hops in the sampled corridor.':'Compared with up to 20 nearest positioned radios heard over LoRa in 7 days per sector, including relays.')+' Margins below 1 m are fragile.';
    result.append(note);
    if(bounds.length>1) map.fitBounds(bounds,{paddingTopLeft:[map.getSize().x>720?365:36,90],paddingBottomRight:[35,50],maxZoom:16});
    result.scrollIntoView({block:'nearest'});
  }
  form.onsubmit=async e=>{
    e.preventDefault();
    if(!ready())return;
    if(!points.length&&mode.value!=='compass'){pick(true);return;}
    const id=++version;
    const query=new URLSearchParams({origin:origin.value,mode:mode.value,start_height:el('start').value,mast:el('mast').value,end_height:el('end').value,limit:el('limit').value});
    points.forEach(p=>query.append('point',p.join(',')));
    form.setAttribute('aria-busy','true');el('run').disabled=true;
    say('Checking terrain paths…');
    try{
      const data=await MeshReports.get('/api/bridge?'+query,{timeout:90000,ttl:0});
      if(id===version)show(data);
    }catch(error){if(id===version)say(error.message);}
    finally{if(id===version){form.removeAttribute('aria-busy');el('run').disabled=false;}}
  };
})();
