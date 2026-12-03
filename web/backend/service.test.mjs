import test from 'node:test';
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {mkdtemp,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import path from 'node:path';
import {summarize,localInput} from '../frontend/src/format.js';

test('farm totals require all selected readings; time uses Vietnam offset',()=>{
  const rows=[{active_power_kw:42,matched_power_kw:45,forecast_power_kw:50,wind_speed_m_s:6,
    temperature_c:27,wind_direction_deg:359,matched_kind:'live'},
    {active_power_kw:42,matched_power_kw:null,forecast_power_kw:50,wind_speed_m_s:6,
      temperature_c:27,wind_direction_deg:1,matched_kind:null}];
  const result=summarize(rows,true);
  assert.equal(result.actual,84);
  assert.equal(result.matched,null);
  assert.equal(result.predicted,100);
  assert.ok(result.direction<0.01 || result.direction>359.99);
  assert.equal(summarize(rows,false).predicted,null);
  assert.equal(localInput('2026-11-07T16:00:00Z'),'2026-11-07T23:00');
});

test('isolated server serves UI, validates bounded API and publishes SSE without a browser', {timeout:40000},async(t)=>{
  const directory=await mkdtemp(path.join(tmpdir(),'wind-dashboard-'));
  const child=spawn(process.execPath,['backend/server.mjs'],{
    env:{...process.env,PORT:'0',HOST:'127.0.0.1',SCADA_OFFLINE:'1',LOG_API_TOKEN:'test-log-token',FORECAST_DB:path.join(directory,'test.sqlite3')},
    stdio:['ignore','pipe','pipe'],
  });
  let errors='';child.stderr.on('data',chunk=>{errors+=chunk;});
  const exited=new Promise(resolve=>child.once('exit',resolve));
  t.after(async()=>{child.kill('SIGTERM');await exited;await rm(directory,{recursive:true,force:true});});
  const address=await new Promise((resolve,reject)=>{
    let output='';
    const timeout=setTimeout(()=>reject(new Error('Server did not start: '+errors)),30000);
    child.stdout.on('data',chunk=>{output+=chunk;const match=output.match(/http:\/\/localhost:(\d+)/);if(match){clearTimeout(timeout);resolve(`http://127.0.0.1:${match[1]}`);}});
    child.once('error',reject);
  });
  let state;
  for(let i=0;i<300;i++){
    state=await (await fetch(address+'/api/snapshot')).json();
    if(state.snapshot)break;
    await new Promise(resolve=>setTimeout(resolve,100));
  }
  assert.ok(state.snapshot, errors);
  assert.deepEqual(state.snapshot.turbines,[]);
  assert.equal((await fetch(address+'/')).status,200);
  assert.match(await (await fetch(address+'/')).text(),/<div id="root">/);
  assert.equal((await fetch(address+'/api/health')).status,200);
  assert.equal((await fetch(address+'/api/history?start=bad&end=bad')).status,400);
  const params=new URLSearchParams({start:'2026-11-01T00:00:00+07:00',end:'2026-11-09T00:00:00+07:00'});
  assert.equal((await fetch(address+'/api/history?'+params)).status,400);
  params.set('end','2026-11-01T01:00:00+07:00');
  const history=await (await fetch(address+'/api/history?'+params)).json();
  assert.equal(history.points.length,7);
  assert.ok(history.points.every(p=>p.actual===null && p.predicted===null));
  assert.equal(history.metrics.count,0);
  const logParams=new URLSearchParams({start:'2026-11-01T00:00:00+07:00',end:'2026-11-01T01:00:00+07:00'});
  assert.equal((await fetch(address+'/api/log?start=bad&end=bad')).status,400);
  assert.equal((await fetch(address+'/api/log?'+new URLSearchParams({start:'2026-10-31T00:00:00+07:00',end:'2026-11-09T00:00:00+07:00'}))).status,400);
  assert.equal((await fetch(address+'/api/log?'+new URLSearchParams({start:'2026-11-01T00:00:00+07:00',end:'2026-11-01T01:00:00+07:00',limit:'501'}))).status,400);
  const uiLog=await (await fetch(address+'/api/log?'+logParams)).json();
  assert.deepEqual(uiLog,{rows:[],total:0,limit:100,offset:0});
  assert.equal((await fetch(address+'/api/v1/log?'+logParams)).status,401);
  assert.equal((await fetch(address+'/api/v1/log?'+logParams,{headers:{Authorization:'Bearer wrong'}})).status,401);
  const publicLog=await fetch(address+'/api/v1/log?'+logParams,{headers:{Authorization:'Bearer test-log-token'}});
  assert.equal(publicLog.status,200);
  assert.deepEqual(await publicLog.json(),uiLog);
  const csv=await fetch(address+'/api/log.csv?'+logParams);
  assert.equal(csv.status,200);
  assert.match(csv.headers.get('content-type'),/text\/csv/);
  assert.match(await csv.text(),/forecast_target,model_version,forecast_generated_at/);
  assert.equal((await fetch(address+'/api/log.csv')).status,400);
  const legacyCsv=await fetch(address+'/api/export?'+new URLSearchParams({...Object.fromEntries(logParams),kind:'scada'}));
  assert.equal(legacyCsv.status,200);
  assert.match(legacyCsv.headers.get('content-type'),/text\/csv/);
  params.set('turbine','17');
  assert.equal((await fetch(address+'/api/history?'+params)).status,400);
  // Decided behavior: an unmatched /api GET from an anonymous client asks for a login
  // (401) rather than revealing whether the route exists (404).
  assert.equal((await fetch(address+'/api/no-such-route')).status,401);
  const controller=new AbortController();
  const event=await fetch(address+'/api/events',{signal:controller.signal});
  const reader=event.body.getReader();
  const initial=await reader.read();
  assert.match(new TextDecoder().decode(initial.value),/event: snapshot/);
  controller.abort();
});
