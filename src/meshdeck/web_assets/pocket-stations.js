(() => {
  const $ = id => document.getElementById(id);
  const el = (tag, text, cls='') => {
    const v = document.createElement(tag);
    if (text !== undefined) v.textContent = text;
    if (cls) v.className = cls;
    return v;
  };
  const fmt = value => value == null ? '—' : value.toLocaleString('en-US');
  const signed = value => value == null ? '—' : (value > 0 ? '+' : '') + fmt(value);
  const et = {timeZone:'America/New_York'};
  const time = t => t ? new Date(t).toLocaleString('en-US',{...et,dateStyle:'short',timeStyle:'medium'})+' ET' : 'no fresh reading';
  const inputTime = () => {
    const parts = new Intl.DateTimeFormat('en-US',{...et,hourCycle:'h23',year:'numeric',
      month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit'}).formatToParts();
    const p = Object.fromEntries(parts.map(x=>[x.type,x.value]));
    return p.year+'-'+p.month+'-'+p.day+'T'+p.hour+':'+p.minute+':'+p.second;
  };
  const label = row => row.address+(row.mhz?' · '+row.mhz+' MHz':'');
  let refresh=0, sequence=0;
  function choices(s,rows,value) {
    s.replaceChildren(...rows.map(([v,t])=>new Option(t,v)));
    if(rows.some(([v])=>v===value))s.value=value;
  }
  function receipt(info){
    const root=el('article');
    root.append(el('strong',info.name),el('span',info.state,'ph-receipt-state'));
    if(info.latest){
      const last=info.latest;
      root.append(el('p',fmt(last.rows)+' rows · closed '+time(last.ended)),
        el('p','Receipt '+time(last.received),'caption'));
      for(const [src,when] of Object.entries(info.fresh)) root.append(el('p',src+' · '+time(when),'caption'));
      root.append(el('p',fmt(info.archives)+' archives · '+fmt(info.rows)+' rows total'));
      if(info.missing || last.issues)root.append(el('p',info.missing+' earlier intervals missing in this run · '+
        last.issues+' limitations in latest archive','ph-caution'));
    }
    return root;
  }
  function profile(row){
    const root=el('div',undefined,'ph-stop-list');
    for(const [i,p] of row.phases.entries()){
      const cell=el('div');
      cell.append(el('strong',['At A','At B','Return'][i]+' · '+signed(p.contrast)+' dB'));
      const meter=el('meter');
      meter.min=-60;meter.max=60;meter.value=Math.max(-60,Math.min(60,p.contrast??0));
      meter.setAttribute('aria-label','A minus B in dB');
      if(p.contrast!==null)cell.append(meter);
      for(const [key,v] of [['A',p.a],['B',p.b]]) cell.append(el('p',key+' · '+
        (v.samples?fmt(v.median)+' dBm · MAD '+fmt(v.mad)+' dB · n '+fmt(v.samples):'no fresh samples')));
      cell.append(el('p',p.paired+' / 6 bins shared','caption'));
      root.append(cell);
    }
    return root;
  }
  function render(root,data){
    root.replaceChildren(el('p','A · '+data.a+'    B · '+data.b+'    '+data.source+
      ' · B clock offset '+signed(data.b_minus_a_ms)+' ms'));
    const words=['At A','At B','Return'];
    data.times.forEach((mark,i)=>{
      const a=data.coverage[0][i],b=data.coverage[1][i];
      root.append(el('p',words[i]+' · '+time(mark)+' · fresh A/B '+fmt(a.count)+' / '+fmt(b.count)+
        ' · excluded '+fmt(a.excluded+b.excluded)+' · latest A/B '+time(a.last)+' / '+time(b.last),
        a.count&&b.count?'caption':'ph-caution'));
    });
    if(!data.rows.length){
      root.append(el('p','No usable samples at these stops. Check the archive times on both receivers.'));
      return;
    }
    const reference=el('select'),picker=el('label','Stationary reference ');
    picker.append(reference);
    choices(reference,[['','No reference selected'],...data.rows.filter(s=>s.changes).map(r=>[label(r),label(r)])],'');
    const rows=el('div'),warning=el('p','','ph-caution');
    root.append(el('p','A minus B uses median differences from matching 10-second bins. Each change compares an end stop with the middle stop. Two positive changes fit an A–B–A pattern. MAD shows the median absolute deviation.'),
      el('p','Shared travel, body position, clock errors and changing surroundings can give the same pattern. Addresses stay separate. No ownership, distance or bearing is inferred.','caption'),
      picker,warning,rows);
    function update(){
      const ref=data.rows.find(x=>label(x)===reference.value);
      warning.textContent=ref?'Reference changes '+ref.changes.map(signed).join(' / ')+
        ' dB. Check for simultaneous changes before using the adjusted values.':'Without a reference, changes affecting both positions can be misleading.';
      const ranked=data.rows.map(row=>{
        const delta=row.changes?.map((d,i)=>d-(ref?.changes[i]??0));
        return {row,delta,score:delta?Math.min(...delta):-Infinity};
      }).sort((a,b)=>b.score-a.score);
      rows.replaceChildren();
      const sparse=el('details'), few=ranked.filter(x=>!x.delta).length;
      if(few)sparse.append(el('summary',few+' interfaces with fewer than two shared bins at one or more stops'));
      for(const {row,delta} of ranked){
        const box=el('details'),title=el('summary',label(row)+(ref===row?' · reference':''));
        if(delta)title.append(el('span',(ref?'adjusted ':'')+delta.map(signed).join(' / ')+' dB','ph-change'));
        box.append(title);
        if(ref&&delta)box.append(el('p','Unadjusted changes '+row.changes.map(signed).join(' / ')+' dB'));
        box.append(profile(row));
        (delta?rows:sparse).append(box);
      }
      if(few)rows.append(sparse);
      if(data.omitted)rows.append(el('p',fmt(data.omitted)+' more interfaces omitted by the view limit.'));
    }
    reference.onchange=update;
    update();
  }
  function bind(request){
    const form=$('ph-marks'),result=$('ph-walk-results');
    const values=()=>Object.fromEntries(new FormData(form));
    form.oninput=()=>{sequence++; result.replaceChildren();};
    for(const btn of form.querySelectorAll('[data-mark]'))btn.onclick=()=>{
      sequence++;const when=inputTime();form.elements[btn.dataset.mark].value=when;
      result.textContent='Marked '+when.replace('T',' ')+' ET. Stay here for one minute.';
    };
    form.onsubmit=async event=>{
      event.preventDefault();
      const token=++sequence;
      result.textContent='Checking fresh original measurements…';
      try{
        const data=await request('walk',values());
        if(token===sequence)render(result,data);
      }catch{
        if(token===sequence)result.textContent='Check two distinct receivers, three valid Eastern times at least 60 seconds apart, and readable station archives.';
      }
    };
    $('ph-save-marks').onclick=()=>{
      const a=el('a'),v=values();
      const url=URL.createObjectURL(new Blob([JSON.stringify({schema:'pocket-walk/1',zone:et.timeZone,...v},null,2)],{type:'application/json'}));
      a.href=url;a.download='Pocket-walk-'+(v.first||inputTime()).replaceAll(':','-')+'.json';
      a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
    };
  }
  async function open(request,current,choose){
    const call=++refresh, form=$('ph-marks'), panel=$('ph-stations'), store=$('ph-store');
    if(!form)return;
    $('ph-receipts').onclick=()=>open(request,current,choose);
    store.onchange=()=>choose(store.value);
    bind(request);
    try{
      const data=await request('stations');
      if(call!==refresh)return;
      panel.hidden=!data.stations.length&&!current;
      const list=data.stations.filter(s=>s.latest).map(x=>[x.name,x.name]);
      const stores=[['','Primary phone sync'],...list];
      if(current&&!list.some(([name])=>name===current))stores.push([current,current+' · unavailable']);
      choices(store,stores,current);
      $('ph-receivers').replaceChildren(...data.stations.map(receipt),
        el('p','Receipts confirm saved history. A recent archive cannot prove either phone is still recording. The same phone can also appear in the primary sync. Keep those counts separate.','caption'));
      choices(form.elements.a,list,form.elements.a.value);
      choices(form.elements.b,list,form.elements.b.value||list[1]?.[0]);
      $('ph-walk').hidden=list.length<2;
    }catch{
      if(call===refresh)$('ph-receivers').textContent='Station receipts unavailable. Primary history remains separate.';
    }
  }
  window.PocketStations={open};
})();
