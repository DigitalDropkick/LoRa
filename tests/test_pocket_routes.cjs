'use strict';
const assert = require('node:assert/strict');
const source = require('node:fs').readFileSync(process.argv[2], 'utf8');
const start = source.indexOf('const pocketRouteEvidence =');
const end = source.indexOf('\n\n(() => {', start);
assert.ok(start > 0 && end > start);
const api = require('node:vm').runInNewContext(
  source.slice(start,end) + '\npocketRouteEvidence;', {DOMException, URLSearchParams}
);

const date = '2025-03-09';
const at = Date.parse(date + 'T05:00:03Z');
const id = n => '!' + n.toString(16).padStart(8,'0');
const run = {kind:'receiver_run',installation:'kit',session:'drive',receiver:id(1),
  started:at-10000,ended:at+600000};
const fix = (delta=0) => ({recorded:at+delta,latitude:1.1234,longitude:-2.8765,accuracy:8});
const mark = {...fix(),id:8,source:'USB receiving radio'};
const gps = {time:at/1000-1,lat:mark.latitude,lon:mark.longitude,accuracy_m:mark.accuracy,mock:false};
const raw = {observer_gps:gps, receiver_node:run.receiver, source:id(2), class:'fresh',
  via_mqtt:false, transport:1, rssi:-77, snr:3.5, time:at/1000, rx_time:at/1000,
  hop_start:3, hop_limit:1, packet_id:22, relay_node:8};
const row = (change={}) => ({id:mark.id,source:mark.source,category:'fresh',installation:'kit',
  session:run.session, address:id(2), original:{kind:'receiver_event',event_type:'packet',
    original_session_id:run.session,measurement:{retained_original:{...raw,...change}}}});
const accepted = (r,m=mark,s=run) => api.packet(r,m,s,date);

// Eastern midnight, spring-forward, both fall-back hours, bad points and pauses.
assert.equal(api.shift('2024-03-01',-1),'2024-02-29');
assert.equal(api.day(at-4000),'2025-03-08');
assert.equal(api.day(Date.parse('2025-03-10T04:00:00Z')),'2025-03-10');
for (const h of ['05','06']) assert.equal(api.day(Date.parse('2025-11-02T'+h+':15Z')),'2025-11-02');
assert.equal(api.runs([run,run,{...run,kind:'other'},{...run,session:'past',ended:at-5000},
  {...run,installation:'second'}],date).length,2);
const segments = api.segments([fix(-4000),fix(),fix(15000),fix(30001),{...fix(),latitude:95},
  fix(40000),fix(39999),null,fix(45000)],date);
assert.deepEqual(Array.from(segments,x=>x.length),[2,1,1,1,1]);
assert.deepEqual(Array.from(api.xy(mark,false)),[1.12,-2.88]);
assert.equal(api.xy(mark,true)[0],mark.latitude);
assert.equal(api.coordinate({latitude:0,longitude:'0'}),false);
assert.equal(accepted(row()).sender,id(2));
assert.equal(accepted(row()).hops,'Relayed · 2 hops consumed');
assert.equal(accepted(row({hop_start:1})).hops,'No hop decrement');
assert.equal(accepted(row({hop_start:0})).hops,'Hop count unknown');
assert.equal(accepted(row({hop_start:null})).hops,'Hop count unknown');
assert.equal(accepted(row({hop_start:0, hop_limit:0})).hops,'Hop count unknown');
assert.equal(accepted(row({relay_node:0})).relay,null);
assert.equal(accepted(row({relay_node:255})).relay,255);
assert.equal(accepted(row()).fixTime,at-1000);
assert.equal(accepted(row({snr:null})).snr,null);
for (const change of [
  {via_mqtt:true},{via_mqtt:undefined},{transport:0},{transport:true},{class:'historical'},
  {receiver_node:id(3)},{source:run.receiver},{rssi:1},{snr:Infinity},{gps_reason:'expired'},
  {observer_gps:{...gps,lat:2}},{observer_gps:{...gps,mock:true}},
  {observer_gps:{...gps,time:at/1000-16}},{observer_gps:{...gps,time:at/1000+1}},
  {rx_time:at/1000-4},{rx_time:at/1000+3},{time:at/1000+1}
]) assert.equal(accepted(row(change)),null,JSON.stringify(change));
for (const change of [{session:'other'},{installation:'other'},{address:id(3)},
  {source:'normalized'},{id:9},{category:'cache'},{original:null}])
  assert.equal(accepted({...row(),...change}),null);

async function exercise() {
  let pages=0, reads=0, current=0, high=0;
  const read = async (kind,q) => {
    if (kind==='surveys') {
      assert.equal(q.start,'2025-03-08');
      assert.equal(q.end,date);
      assert.equal(q.page,pages++);
      return {rows:[run],more:q.page===0};
    }
    if (kind==='route') return {survey:run, fixes:[fix(-4000),fix()], truncated:true,
      packets:[mark,mark,...[9,10,11,12].map(id=>({...mark,id}))], excluded:{invalid:1}};
    assert.equal(kind,'record');
    reads++;
    current++;
    high=Math.max(high,current);
    await new Promise(resolve=>setImmediate(resolve));
    current--;
    if (q.id===10) throw Error('Unavailable');
    return {...row({via_mqtt:q.id===11}),id:q.id};
  };
  const result=await api.load(date,read,new AbortController().signal,()=>{});
  assert.equal(pages,2);
  assert.equal(reads,5);
  assert.equal(high,3);
  assert.equal(result.tracks[0].count,1);
  assert.deepEqual(Array.from(result.tracks[0].packets,p=>p.id),[8,9,12]);
  assert.equal(result.unavailable,1);
  assert.equal(result.excluded,2);
  assert.equal(result.truncated,true);
  const control=new AbortController();
  await assert.rejects(api.load(date,async kind=>{
    control.abort(); return {rows:[run],more:false};
  },control.signal,()=>assert.fail('Stale progress')), {name:'AbortError'});
  await assert.rejects(api.load(date,async kind=>kind==='surveys' ? {rows:[run]} :
    {survey:{...run,receiver:id(3)}},new AbortController().signal,()=>{}),/Survey changed/);
}
exercise().catch(e=>{console.error(e);process.exitCode=1;});
