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
    env:{...process.env,PORT:'0',HOST:'127.0.0.1',SCADA_OFFLINE:'1',LOG_API_TOKEN:'test-log-token',RATE_LIMIT_MAX:'100000',FORECAST_DB:path.join(directory,'test.sqlite3')},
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

test('per-IP rate limit returns 429 on /api/* but leaves token API and UI alone', {timeout:40000},async(t)=>{
  const directory=await mkdtemp(path.join(tmpdir(),'wind-dashboard-'));
  const child=spawn(process.execPath,['backend/server.mjs'],{
    env:{...process.env,PORT:'0',HOST:'127.0.0.1',SCADA_OFFLINE:'1',LOG_API_TOKEN:'test-log-token',
      RATE_LIMIT_MAX:'3',RATE_LIMIT_WINDOW_MS:'600000',FORECAST_DB:path.join(directory,'test.sqlite3')},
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
  for(let i=0;i<3;i++) assert.notEqual((await fetch(address+'/api/health')).status,429);
  const limited=await fetch(address+'/api/health');
  assert.equal(limited.status,429);
  assert.ok(Number(limited.headers.get('retry-after'))>0);
  assert.equal((await fetch(address+'/')).status,200);
  const params=new URLSearchParams({start:'2026-11-01T00:00:00+07:00',end:'2026-11-01T01:00:00+07:00'});
  const external=await fetch(address+'/api/v1/log?'+params,{headers:{Authorization:'Bearer test-log-token'}});
  assert.equal(external.status,200);
});

test('signed-in ADMIN is not rate limited', {timeout:60000},async(t)=>{
  const directory=await mkdtemp(path.join(tmpdir(),'wind-dashboard-'));
  const dbs={FORECAST_DB:path.join(directory,'test.sqlite3'),AUTH_DB:path.join(directory,'auth.sqlite3')};
  const {PythonWorker}=await import('./python.mjs');
  const {passwordRecord}=await import('./auth.mjs');
  const saved={AUTH_DB:process.env.AUTH_DB,FORECAST_DB:process.env.FORECAST_DB};
  Object.assign(process.env,dbs);
  const worker=new PythonWorker();
  try {
    await worker.request('auth',{action:'create_admin',username:'boss',email:'boss@example.com',...await passwordRecord('secret1')});
  } finally {
    worker.close();
    for(const [key,value] of Object.entries(saved)) if(value===undefined) delete process.env[key]; else process.env[key]=value;
  }
  const child=spawn(process.execPath,['backend/server.mjs'],{
    env:{...process.env,...dbs,PORT:'0',HOST:'127.0.0.1',SCADA_OFFLINE:'1',RATE_LIMIT_MAX:'3'},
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
  const login=await fetch(address+'/api/auth/login',{method:'POST',
    headers:{'Content-Type':'application/json',Origin:address},body:JSON.stringify({username:'boss',password:'secret1'})});
  assert.equal(login.status,200,errors);
  const cookie=login.headers.get('set-cookie').split(';')[0];
  for(let i=0;i<2;i++) assert.notEqual((await fetch(address+'/api/health')).status,429);
  assert.equal((await fetch(address+'/api/health')).status,429);
  assert.notEqual((await fetch(address+'/api/health',{headers:{Cookie:cookie}})).status,429);
  assert.equal((await fetch(address+'/api/auth/me',{headers:{Cookie:cookie}})).status,200);
});

test('ADMIN report endpoints save settings, generate files and refuse other users', {timeout:90000},async(t)=>{
  const directory=await mkdtemp(path.join(tmpdir(),'wind-dashboard-'));
  const dbs={FORECAST_DB:path.join(directory,'test.sqlite3'),AUTH_DB:path.join(directory,'auth.sqlite3'),
    REPORT_DIR:path.join(directory,'reports')};
  const {PythonWorker}=await import('./python.mjs');
  const {passwordRecord}=await import('./auth.mjs');
  const saved=Object.fromEntries(Object.keys(dbs).map(key=>[key,process.env[key]]));
  Object.assign(process.env,dbs);
  const worker=new PythonWorker();
  try {
    await worker.request('auth',{action:'create_admin',username:'boss',email:'boss@example.com',...await passwordRecord('secret1')});
  } finally {
    worker.close();
    for(const [key,value] of Object.entries(saved)) if(value===undefined) delete process.env[key]; else process.env[key]=value;
  }
  const child=spawn(process.execPath,['backend/server.mjs'],{
    env:{...process.env,...dbs,PORT:'0',HOST:'127.0.0.1',SCADA_OFFLINE:'1',RATE_LIMIT_MAX:'100000',REPORT_SCHEDULER:'0',
      SMTP_HOST:'',SMTP_PORT:'',SMTP_USER:'',SMTP_PASS:''},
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
  assert.equal((await fetch(address+'/api/admin/reports')).status,401);
  const login=await fetch(address+'/api/auth/login',{method:'POST',
    headers:{'Content-Type':'application/json',Origin:address},body:JSON.stringify({username:'boss',password:'secret1'})});
  assert.equal(login.status,200,errors);
  const headers={Cookie:login.headers.get('set-cookie').split(';')[0],Origin:address,'Content-Type':'application/json'};
  const initial=await (await fetch(address+'/api/admin/reports',{headers})).json();
  assert.equal(initial.settings.send_time,'01:00');
  assert.equal(initial.mail_ready,false);
  assert.deepEqual(initial.records,[]);
  const bad=await fetch(address+'/api/admin/reports/settings',{method:'POST',headers,body:JSON.stringify({settings:{recipients:'nope'}})});
  assert.equal(bad.status,400);
  const savedSettings=await fetch(address+'/api/admin/reports/settings',{method:'POST',headers,
    body:JSON.stringify({settings:{send_time:'02:15',recipients:'a@x.vn\nb@y.vn',ten_don_vi:'Đơn vị thử'}})});
  assert.equal(savedSettings.status,200);
  assert.deepEqual((await savedSettings.json()).settings.recipients,['a@x.vn','b@y.vn']);
  const created=await fetch(address+'/api/admin/reports/generate',{method:'POST',headers,body:JSON.stringify({kind:'daily'})});
  assert.equal(created.status,201,errors);
  const {record}=await created.json();
  assert.equal(record.number,null);
  const pdf=await fetch(address+`/api/admin/reports/${record.id}/file?format=pdf`,{headers});
  assert.equal(pdf.status,200);
  assert.equal(Buffer.from(await pdf.arrayBuffer()).subarray(0,4).toString(),'%PDF');
  const docx=await fetch(address+`/api/admin/reports/${record.id}/file?format=docx`,{headers});
  assert.match(docx.headers.get('content-disposition'),/BaoCaoNgay_.*\.docx/);
  // Without REPORT_EMAIL=1 every email action is locked and no official report is numbered.
  assert.equal(initial.email_enabled,false);
  assert.equal((await fetch(address+`/api/admin/reports/${record.id}/send`,{method:'POST',headers})).status,403);
  const sendNow=await fetch(address+'/api/admin/reports/generate',{method:'POST',headers,body:JSON.stringify({kind:'weekly',send:true})});
  assert.equal(sendNow.status,403);
  assert.equal((await fetch(address+'/api/admin/reports/test-email',{method:'POST',headers,body:JSON.stringify({to:'a@x.vn'})})).status,403);
  const after=await (await fetch(address+'/api/admin/reports',{headers})).json();
  assert.equal(after.records.length,1);
  assert.equal(after.records[0].number,null);
  const preview=await (await fetch(address+'/api/admin/reports/email-preview',{headers})).json();
  assert.match(preview.subject,/^Đây là email tự động, vui lòng không phản hồi/);
});
