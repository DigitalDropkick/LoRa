"use strict";
(() => {
  const $ = name => document.getElementById("owner" + (name ? "-" + name : ""));
  const panel = $(""), notice = $("notice"), inputs = $("inputs");
  let radio = "rook", tool = "Sweeps", data, ticket, busy = false;
  const groups = {
    Sweeps: {start:"Preview sweep",pause:"Pause sweep",resume:"Resume sweep",cancel:"Cancel sweep"},
    Trace:{traceroute:"Targeted trace"},
    Nodes: {request_nodeinfo:"Request node info",traceroute:"Trace route",telemetry:"Request telemetry",position_request:"Request position",favorite:"Toggle favorite"},
    Messages:{send:"Send now",queue_send:"Queue until heard"},
    Settings:{config_set:"Change setting",channel_rename:"Rename channel",owner:"Rename Rook"},
    Device:{shell_test_script:"Test installed script",reboot:"Reboot Rook",shutdown:"Shut down Rook"},
    "Solar hops":{solar_read:"Read hop limit",solar_set:"Set hop limit"}
  };
  async function request(phase,body){
    const response=await fetch("/api/radio/"+phase,{cache:"no-store",redirect:"error",
      ...(body?{method:"POST",headers:{"Content-Type":"application/json","X-MeshDeck-Control":"1"},body:JSON.stringify(body)}:{})});
    const result=await response.json().catch(()=>({}));
    if(!response.ok) throw Error(result.error || "Controls unavailable. Check your device access and station status.");
    return result;
  }
  function locking(value){
    busy=value;
    panel.querySelectorAll("button,select,input,textarea").forEach(el=>el.disabled=value);
  }
  async function run(fn){
    if(busy)return;
    locking(true);
    notice.textContent="Checking station…";
    try{await fn()}catch(error){notice.textContent=error instanceof TypeError?"Connection interrupted. Check status before retrying.":error.message}
    finally{locking(false)}
  }
  function category(parent,label,selected,click){
    const b=document.createElement("button");
    b.type="button";b.textContent=label;b.setAttribute("aria-pressed",String(selected));b.onclick=click;parent.append(b);
  }
  function field(name,label,values,type="text"){
    const box=document.createElement("label");
    box.textContent=label;
    const el=document.createElement(values?"select":type==="textarea"?"textarea":"input");
    el.name=name;el.required=true;
    if(values)for(const [val,title] of values)el.add(new Option(title,val));
    else if(type!=="textarea")el.type=type;
    box.append(el);inputs.append(box);return el;
  }
  function render(){
    $("radios").replaceChildren();$("tools").replaceChildren();
    for(const id of ["rook","solar"]){
      const job=data.radios[id];
      const link=job.connected?"Online":"Unavailable";
      const name=id==="rook"?"Rook · USB":"Solar · BLE";
      category($("radios"),name+"\n"+link+" · "+(job.state||"no status")+(job.remaining?" · "+job.remaining+" left":""),radio===id,()=>{
        radio=id;tool="Sweeps";notice.textContent="";render();
      });
    }
    const tabs=radio==="solar"?["Sweeps","Trace","Solar hops"]:["Sweeps","Nodes","Messages","Settings","Device"];
    for(const name of tabs)category($("tools"),name,tool===name,()=>{tool=name;notice.textContent="";render()});
    inputs.replaceChildren();
    const action=field("action","Action",Object.entries(groups[tool]));
    const job=data.radios[radio];
    if(tool==="Sweeps")action.value=job.state==="running"?"pause":job.state==="paused"?"resume":"start";
    action.onchange=()=>configure(action.value);configure(action.value);
  }
  function configure(action){
    while(inputs.children.length>1)inputs.lastChild.remove();
    let help="Review before sending. Requests use the existing station connection.";
    const hops=()=>{field("hops","Hop limit",Array.from({length:7},(_,i)=>[i+1,String(i+1)])).value="3"};
    if(action==="start"){
      hops();help="Previewing sends no packets. Starting transmits paced traceroutes to eligible nodes. Each radio has its own sweep.";
    }else if(action==="solar_set"||action==="solar_read"){
      if(action==="solar_set")hops();
      help="Uses Rook’s authenticated LoRa admin link. Reading the setting also sends radio traffic.";
    }else if(tool==="Nodes"||tool==="Trace"||tool==="Messages"){
      const nodes=data.nodes.map(n=>[n.id,n.name+" · "+n.id+(n.favorite?" ★":"")]);
      if(action==="send")nodes.unshift(...data.channels.map(c=>["ch:"+c.index,"Broadcast · Channel "+c.index+" · "+c.name]));
      field("to","Destination",[["","Choose a destination"],...nodes]);
      if(action==="traceroute"||action==="request_nodeinfo")hops();
      if(action==="telemetry")field("metric","Reading",["device_metrics","environment_metrics","power_metrics","air_quality_metrics","local_stats"].map(k=>[k,k.replaceAll("_"," ")]));
      if(tool==="Messages"){
        field("text","Message",null,"textarea");
        if(action==="send")field("reply","Reply packet ID (optional)",null,"number").required=false;
        help=action==="send"?"Up to 233 UTF-8 bytes. Channel messages are broadcasts.":"Direct message · up to 200 UTF-8 bytes. Delivery waits for a LoRa reception.";
      }
    }else if(action==="config_set"){
      const picker=field("path","Rook setting",data.settings.map(s=>[s.path,s.path]));
      const update=()=>{
        while(inputs.children.length>2)inputs.lastChild.remove();
        const current=data.settings.find(s=>s.path===picker.value);
        if(!current)return;
        const items=current.choices.length?current.choices:typeof current.value==="boolean"?["true","false"]:null;
        field("value","New value · currently "+current.value,items?.map(c=>[c,c])).value=String(current.value);
      };picker.onchange=update;update();help="A change can interrupt radio contact. Credentials and security settings are excluded.";
    }else if(action==="channel_rename"){
      field("channel","Channel",data.channels.map(c=>[c.index,c.index+" · "+c.name]));
      field("name","New channel name · 11 bytes max");
    }else if(action==="owner"){
      field("name","Long name · 39 bytes max");field("short","Short name · 4 bytes max");
    }else if(action==="shell_test_script"){
      field("script","Installed sandbox test",data.scripts.map(s=>[s,s]));
      help=data.scripts.length?"Runs locally without transmitting.":"No verified sandbox scripts are available.";
    }else if(action==="reboot"||action==="shutdown"){
      help="Interrupts collection. A shutdown may require physical access to power Rook back on.";
    }
    $("help").textContent=help;
    $("review").textContent=action==="start"?"Preview sweep":"Review";
  }
  function edit(){
    ticket=null;$("body").hidden=false;$("check").hidden=true;
  }
  async function load(){
    data=await request("status");render();notice.textContent="";
  }
  async function open(){
    if(busy)return;
    document.body.classList.remove("nav-open");document.getElementById("more-sheet").classList.add("hidden");
    edit();panel.showModal();$("body").hidden=true;
    await run(async()=>{await load();$("body").hidden=false});
  }
  window.stationControl=async (id,task,receiver="rook")=>{
    if(busy)return;
    radio=receiver;
    tool=radio==="solar"?"Trace":["send","queue_send"].includes(task)?"Messages":"Nodes";
    await open();
    if(!data)return;
    const select=inputs.querySelector('[name="action"]');
    select.value=task;configure(task);
    const dest=inputs.querySelector('[name="to"]');
    if(dest){
      if(radio==="solar" && !data.nodes.some(n=>n.id===id)) dest.add(new Option(id,id));
      dest.value=id;
      if(!dest.value)notice.textContent="This receiver has no eligible entry for that node.";
    }
  };
  $("form").onsubmit=e=>{
    e.preventDefault();
    if(busy||!data)return;
    const body={radio,...Object.fromEntries(new FormData(e.currentTarget))};
    if(body.to?.startsWith("ch:")){body.channel=body.to.slice(3);body.to="^all"}
    for(const key of ["reply","hops","channel"])if(body[key]==="")delete body[key];else if(key in body)body[key]=Number(body[key]);
    run(async()=>{
      const review=await request("review",body);
      ticket=review.ticket;
      $("action").textContent=review.title;$("detail").textContent=review.detail;
      $("targets").hidden=!review.targets.length;$("targets").open=false;
      $("targets").querySelector("p").textContent=review.targets.join("  ·  ");
      $("body").hidden=true;$("check").hidden=false;notice.textContent="";
      $("apply").textContent=body.action==="start"?"Start sweep":"Confirm";
      panel.scrollTop=0;
    });
  };
  $("apply").onclick=()=>run(async()=>{
    if(!ticket)return;
    const current=ticket;edit();$("body").hidden=true;
    try{
      const result=await request("apply",{ticket:current});
      notice.textContent=result.message;
      try{data=await request("status");render()}catch{inputs.replaceChildren();notice.textContent+=" Refresh to reconnect."}
    }finally{$("body").hidden=false}
  });
  $("back").onclick=()=>{edit();notice.textContent=""};
  $("close").onclick=()=>panel.close();
  panel.oncancel=e=>{if(busy)e.preventDefault()};
  panel.onclose=()=>{edit();inputs.replaceChildren();data=null;$("detail").textContent="";$("targets").querySelector("p").textContent=""};
  $("refresh").onclick=()=>run(load);
  fetch("/api/radio/access",{cache:"no-store"}).then(r=>{
    if(r.status===204)document.querySelectorAll(".owner-open").forEach(b=>{b.hidden=false;b.onclick=open});
  }).catch(()=>{});
})();

(() => {
  const el=id=>document.getElementById("native-"+id);
  const panel=el("desktop"),screen=el("screen"),state=el("state");
  const launch=document.getElementById("desktop-open");
  if(!launch||!panel)return;
  let rfb,epoch=0;
  const hint=el("hint"),sharedHint=hint.textContent;
  async function availability(){
    const r=await fetch("/api/desktop",{cache:"no-store"});
    el("modes").hidden=r.headers.get("X-Desktop-Direct")!=="1";
    launch.hidden=r.status!==204;
    return r.headers.get("X-Desktop-Busy")==="1";
  }
  const slot=el("map-slot"),workspace=document.getElementById("map-workspace");
  const anchor=document.createComment("Station map home");
  workspace.before(anchor);
  function stationMap(show){
    if(slot.hidden===!show)return;
    slot.hidden=!show;
    panel.classList.toggle("show-map",show);
    el("map").setAttribute("aria-pressed",String(show));
    el("map").textContent=show?"Return to Desktop":"Station map";
    if(show){
      slot.append(workspace);
      window.meshCoverage?.activate("map");
      window.meshCoverage?.render();
    }else{
      anchor.after(workspace);
      window.meshCoverage?.map.invalidateSize({pan:false});
    }
  }
  el("map").onclick=()=>stationMap(slot.hidden);
  el("dm").onclick=()=>{
    const guide=el("guide");
    guide.hidden=!guide.hidden;
    el("dm").setAttribute("aria-expanded",String(!guide.hidden));
    if(!guide.hidden)el("column").value="0.74";
  };
  el("compose").onclick=()=>window.stationControl("","send","rook");
  panel.addEventListener("cancel",e=>{
    if(!slot.hidden){e.preventDefault();stationMap(false);}
  });
  window.addEventListener("hashchange",()=>{if(panel.open)panel.close();});
  function stop(){
    stationMap(false);
    el("guide").hidden=true;
    el("dm").setAttribute("aria-expanded","false");
    el("column").value="0.20";
    epoch++;
    rfb?.disconnect();rfb=null;
    screen.replaceChildren();
    el("type").value="";
  }
  async function start(mode="shared"){
    const direct=mode!=="shared";
    const name=mode==="rook"?"Rook":"Solar";
    if(direct&&!confirm("Give Meshtastic Desktop control of "+name+" for up to 30 minutes? Native sends and settings will be real. Collection pauses on this radio while connected. Disabling its link may require physical recovery."))return;
    stop();
    el("compose").hidden=direct;
    const current=epoch;
    state.textContent="Connecting…";
    for(const id of ["shared","rook","solar"])el(id).setAttribute("aria-pressed",String(id===mode));
    hint.textContent=direct?name+" direct · Connect → Network → Add device manually → 127.0.0.1 port 4403 within 3 minutes. Back ends control and requests collection. Temporary session, no saved history.":sharedHint;
    el("scale").textContent="Zoom";
    try{
      for(let i=0;await availability();i++){
        if(current!==epoch||!panel.open)return;
        if(i>=8){state.textContent="Desktop busy. Close the other desktop tab and reconnect.";return;}
        state.textContent="Waiting for the other desktop session to close…";
        await new Promise(resolve=>setTimeout(resolve,450));
      }
      const {default:RFB}=await import("/desktop/core/rfb.js");
      if(current!==epoch||!panel.open)return;
      rfb=new RFB(screen,"wss://"+location.host+(direct?"/api/desktop/direct/"+mode:"/api/desktop/display"),{shared:false});
      rfb.scaleViewport=true;
      rfb.clipViewport=false;
      rfb.addEventListener("connect",()=>{if(current===epoch)state.textContent=direct?name+" desktop open":"Shared desktop open";});
      rfb.addEventListener("disconnect",()=>{if(current===epoch&&direct)screen.replaceChildren();if(current===epoch)state.textContent=direct?"Control ended. Check collector status or active sweeps. Reconnect opens shared view.":"Desktop closed. Reconnect to retry.";});
    }catch{state.textContent="Desktop unavailable. Check the local display service.";}
  }
  launch.onclick=()=>{panel.showModal();start();};
  el("back").onclick=()=>panel.close();
  el("retry").onclick=()=>start();
  for(const id of ["shared","rook","solar"])el(id).onclick=()=>start(id);
  el("scale").onclick=()=>{
    if(!rfb)return;
    rfb.scaleViewport=!rfb.scaleViewport;
    el("scale").textContent=rfb.scaleViewport?"Zoom":"Fit";
  };
  function scrollDesktop(direction){
    const canvas=screen.querySelector("canvas");
    if(!canvas||!rfb)return;
    const rect=canvas.getBoundingClientRect();
    const x=rect.left+rect.width*Number(el("column").value);
    const y=rect.top+rect.height*0.48;
    for(let i=0;i<3;i++)canvas.dispatchEvent(new WheelEvent("wheel",{
      clientX:x,clientY:y,deltaY:direction*100,bubbles:true,cancelable:true
    }));
  }
  el("up").onclick=()=>scrollDesktop(-1);
  el("down").onclick=()=>scrollDesktop(1);
  el("send").onclick=()=>{
    if(!rfb)return;
    for(const ch of el("type").value)if(ch>=" "&&ch<="~")rfb.sendKey(ch.codePointAt(0));
    el("type").value="";
  };
  el("enter").onclick=()=>rfb?.sendKey(0xff0d,"Enter");
  el("erase").onclick=()=>rfb?.sendKey(0xff08,"Backspace");
  panel.onclose=stop;
  window.addEventListener("pagehide",stop);
  availability().catch(()=>{launch.hidden=true;});
})();
