import {mkdirSync} from 'node:fs';
import {dirname,resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {DatabaseSync} from 'node:sqlite';

const STEP=10*60*1000, RETENTION=45*24*60*60*1000;
const zone=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Ho_Chi_Minh',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
const root=fileURLToPath(new URL('../../',import.meta.url));
const dbPath=resolve(root,process.env.CLOUD_DB||'logs/cloud_history.sqlite3');
mkdirSync(dirname(dbPath),{recursive:true});
const db=new DatabaseSync(dbPath);
db.exec(`PRAGMA journal_mode=WAL; PRAGMA busy_timeout=10000;
CREATE TABLE IF NOT EXISTS scada_history(
 timestamp_ms INTEGER NOT NULL,turbine INTEGER NOT NULL,active_power_kw REAL NOT NULL,
 temperature_c REAL,wind_speed_m_s REAL,wind_direction_deg REAL,
 PRIMARY KEY(timestamp_ms,turbine));
CREATE TABLE IF NOT EXISTS forecast_records(
 model_version TEXT NOT NULL,horizon TEXT NOT NULL,origin_ms INTEGER NOT NULL,target_ms INTEGER NOT NULL,
 turbine INTEGER NOT NULL,power REAL NOT NULL,generated_at_ms INTEGER NOT NULL,kind TEXT NOT NULL,
 PRIMARY KEY(model_version,horizon,origin_ms,turbine));
CREATE INDEX IF NOT EXISTS forecast_target ON forecast_records(horizon,target_ms);
CREATE TABLE IF NOT EXISTS cloud_state(key TEXT PRIMARY KEY,value TEXT);
`);

const readState=()=>Object.fromEntries(db.prepare('SELECT key,value FROM cloud_state').all().map(r=>[r.key,JSON.parse(r.value)]));
function writeState(values){const stmt=db.prepare('INSERT OR REPLACE INTO cloud_state(key,value) VALUES(?,?)');for(const [k,v] of Object.entries(values))stmt.run(k,JSON.stringify(v));}
function ms(value,label='timestamp') {const v=Date.parse(value);if(!Number.isFinite(v))throw Error(`Invalid ${label}`);return v;}
function iso(value){return value==null?null:new Date(value).toISOString();}
function wire(value){
 if(value==null)return null;
 const p=Object.fromEntries(zone.formatToParts(new Date(value)).map(x=>[x.type,x.value]));
 return `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}:${p.second}+07:00`;
}
const finite=v=>v!=null&&Number.isFinite(Number(v));

export function ingest(envelope){
 const snapshot=envelope?.snapshot;
 if(!snapshot||!Array.isArray(snapshot.turbines)||snapshot.turbines.length!==16)throw Error('Expected one complete 16-turbine snapshot');
 const origin=ms(snapshot.origin,'origin'),target=ms(snapshot.target,'target');
 if(target<=origin||target-origin>24*60*60*1000)throw Error('Invalid forecast target');
 const turbines=snapshot.turbines;
 const seen=new Set();
 for(const row of turbines){
  const t=Number(row.turbine);
  if(!Number.isInteger(t)||t<1||t>16||seen.has(t)||!finite(row.active_power_kw))throw Error('Invalid turbine readings');
  seen.add(t);
 }
 if(seen.size!==16)throw Error('Snapshot must include turbines 1 through 16');
 const version=String(snapshot.model_version||'LSTM-10m');
 const generated=finite(Date.parse(snapshot.generated_at||''))?Date.parse(snapshot.generated_at):Date.now();
 const insertScada=db.prepare(`INSERT INTO scada_history VALUES(?,?,?,?,?,?)
  ON CONFLICT(timestamp_ms,turbine) DO UPDATE SET active_power_kw=excluded.active_power_kw,
  temperature_c=COALESCE(excluded.temperature_c,scada_history.temperature_c),
  wind_speed_m_s=COALESCE(excluded.wind_speed_m_s,scada_history.wind_speed_m_s),
  wind_direction_deg=COALESCE(excluded.wind_direction_deg,scada_history.wind_direction_deg)`);
 const insertForecast=db.prepare(`INSERT INTO forecast_records VALUES(?,?,?,?,?,?,?,?)
  ON CONFLICT(model_version,horizon,origin_ms,turbine) DO UPDATE SET target_ms=excluded.target_ms,
  power=excluded.power,generated_at_ms=excluded.generated_at_ms,kind=excluded.kind`);
 const transaction=db.transaction(()=>{
  for(const row of turbines){
   const t=Number(row.turbine);
   insertScada.run(origin,t,Number(row.active_power_kw),finite(row.temperature_c)?Number(row.temperature_c):null,
    finite(row.wind_speed_m_s)?Number(row.wind_speed_m_s):null,finite(row.wind_direction_deg)?Number(row.wind_direction_deg):null);
   if(finite(row.forecast_power_kw))insertForecast.run(version,'10m',origin,target,t,Number(row.forecast_power_kw),generated,'live');
   const previousOrigin=origin-STEP;
   if(finite(row.matched_power_kw))insertForecast.run(version,'10m',previousOrigin,origin,t,Number(row.matched_power_kw),generated,row.matched_kind||'live');
  }
  const cutoff=origin-RETENTION;
  db.prepare('DELETE FROM scada_history WHERE timestamp_ms < ?').run(cutoff);
  db.prepare('DELETE FROM forecast_records WHERE target_ms < ?').run(cutoff);
  writeState({latest_status:snapshot.status||{},model_version:version,
   service_error:envelope.service_error||null,last_received_at:Date.now(),last_origin:origin});
 });
 transaction();
 return {stored:16,origin:wire(origin)};
}

function latestRows(){
 const latest=db.prepare(`SELECT timestamp_ms FROM scada_history GROUP BY timestamp_ms
  HAVING COUNT(DISTINCT turbine)=16 ORDER BY timestamp_ms DESC LIMIT 1`).get();
 return latest?{origin:latest.timestamp_ms,rows:db.prepare('SELECT * FROM scada_history WHERE timestamp_ms=? ORDER BY turbine').all(latest.timestamp_ms)}:null;
}
function forecastRows(version,origin,target){
 if(!version)return [];
 return db.prepare(`SELECT * FROM forecast_records WHERE model_version=? AND horizon='10m'
  AND ((origin_ms=? AND target_ms=?) OR target_ms=?) ORDER BY turbine`).all(version,origin,target,origin);
}
export function snapshot(){
 const latest=latestRows(),state=readState();
 const bounds=db.prepare('SELECT MIN(timestamp_ms) AS first,MAX(timestamp_ms) AS last FROM scada_history').get();
 const version=state.model_version||'missing';
 const output={status:{...(state.latest_status||{}),last_success:wire(state.last_received_at),sync_error:state.service_error},
  bounds:[wire(bounds.first),wire(bounds.last)],server_time:new Date().toISOString(),
  horizons:[{id:'10m',model:'LSTM',active:version!=='missing',experiment_active:false},
   {id:'1h',model:'TFT',active:false},{id:'1w',model:'TFT',active:false}],turbines:[]};
 if(!latest)return output;
 const origin=latest.origin,target=origin+STEP;
 const main=forecastRows(version,origin,target);
 const map=(rows,key)=>new Map(rows.map(r=>[`${r.turbine}:${key==='target'?r.target_ms:r.origin_ms}`,r]));
 const currentMain=map(main,'origin'),matchedMain=map(main,'target');
 for(const row of latest.rows){
  const t=row.turbine,prev=matchedMain.get(`${t}:${origin}`),future=currentMain.get(`${t}:${origin}`);
  output.turbines.push({turbine:t,timestamp:wire(origin),active_power_kw:row.active_power_kw,
   temperature_c:row.temperature_c,wind_speed_m_s:row.wind_speed_m_s,wind_direction_deg:row.wind_direction_deg,
   matched_power_kw:prev?.power??null,matched_kind:prev?.kind??null,forecast_power_kw:future?.power??null});
 }
 output.origin=wire(origin);output.target=wire(target);output.age_seconds=Math.max(0,(Date.now()-origin)/1000);
 output.model_version=version;
 output.generated_at=main.find(r=>r.origin_ms===origin)?.generated_at_ms?iso(main.find(r=>r.origin_ms===origin).generated_at_ms):null;
 return output;
}

function historyOne(params,turbine){
 const start=ms(params.start,'start'),end=ms(params.end,'end');
 if(end<start||end-start>7*24*60*60*1000)throw Error('Select a time range between 0 and 7 days');
 const horizon=params.horizon||'10m';if(!['10m','1h','1w'].includes(horizon))throw Error('Unknown forecast horizon');
 const measurements=db.prepare('SELECT * FROM scada_history WHERE timestamp_ms>=? AND timestamp_ms<=? ORDER BY timestamp_ms,turbine').all(start,end);
 const state=readState();
 let forecasts=[];
 if(state.model_version)forecasts=db.prepare(`SELECT * FROM forecast_records WHERE model_version=? AND horizon=? AND target_ms>=? AND target_ms<=? ORDER BY target_ms,turbine`).all(state.model_version,horizon,start,end);
 if(params.turbine_series==='1'){
  if(end-start>3600000)throw Error('Turbine card history is limited to one hour');
  return {turbines:Object.fromEntries(Array.from({length:16},(_,i)=>[String(i+1),historyOne({...params,turbine_series:'0'},i+1).points]))};
 }
 const count=turbine?1:16,actualGroups=new Map(),forecastGroups=new Map();
 for(const row of measurements){if(!turbine||row.turbine===turbine){const a=actualGroups.get(row.timestamp_ms)||[];a.push(row);actualGroups.set(row.timestamp_ms,a);}}
 for(const row of forecasts){if(!turbine||row.turbine===turbine){const a=forecastGroups.get(row.target_ms)||[];a.push(row);forecastGroups.set(row.target_ms,a);}}
 const stamps=new Set();for(let t=Math.ceil(start/STEP)*STEP;t<=Math.floor(end/STEP)*STEP;t+=STEP)stamps.add(t);
 for(const t of [...actualGroups.keys(),...forecastGroups.keys()])stamps.add(t);
 const points=[],errors=[],percentages=[];
 for(const t of [...stamps].sort((a,b)=>a-b)){
  const a=actualGroups.get(t)||[],f=forecastGroups.get(t)||[];
  const actual=a.length===count?a.reduce((s,r)=>s+r.active_power_kw,0):null;
  const predicted=f.length===count?f.reduce((s,r)=>s+r.power,0):null;
  const kind=predicted==null?null:(f.some(r=>r.kind==='replay')?'replay':'live');
  points.push({timestamp:wire(t),actual,predicted,kind,experiment_predicted:null,experiment_kind:null});
  if(actual!=null&&predicted!=null){errors.push(Math.abs(predicted-actual));if(Math.abs(actual)>1e-9)percentages.push(Math.abs(predicted-actual)/Math.abs(actual)*100);}
 }
 const avg=a=>a.length?a.reduce((s,v)=>s+v,0)/a.length:null;
 return {points,metrics:{count:errors.length,mae:avg(errors),mape:avg(percentages),experiment_count:0,
  experiment_mae:null,experiment_mape:null}};
}
export function history(params){
 const turbine=Number(params.turbine??0);if(!Number.isInteger(turbine)||turbine<0||turbine>16)throw Error('Invalid turbine');
 return historyOne(params,turbine);
}
export function exportCsv(params){
 const start=ms(params.start,'start'),end=ms(params.end,'end');
 if(end<start||end-start>7*24*60*60*1000)throw Error('Select a time range between 0 and 7 days');
 const kind=params.kind||'scada';if(!['scada','forecasts'].includes(kind))throw Error('Unknown export kind');
 const turbine=Number(params.turbine??0);if(!Number.isInteger(turbine)||turbine<0||turbine>16)throw Error('Invalid turbine');
 let rows,fields;
 if(kind==='scada'){
  rows=db.prepare(`SELECT timestamp_ms,turbine,active_power_kw,temperature_c,wind_speed_m_s,wind_direction_deg FROM scada_history
   WHERE timestamp_ms>=? AND timestamp_ms<=? ${turbine?'AND turbine=?':''} ORDER BY timestamp_ms,turbine`).all(...(turbine?[start,end,turbine]:[start,end]));
  fields=['timestamp','turbine','active_power_kw','temperature_c','wind_speed_m_s','wind_direction_deg'];
  rows=rows.map(r=>({...r,timestamp:wire(r.timestamp_ms)}));
 }else{
  rows=db.prepare(`SELECT model_version,horizon,origin_ms,target_ms,turbine,power,generated_at_ms,kind FROM forecast_records
   WHERE target_ms>=? AND target_ms<=? ${turbine?'AND turbine=?':''} ORDER BY target_ms,turbine`).all(...(turbine?[start,end,turbine]:[start,end]));
  fields=['model_version','horizon','origin','target','turbine','power','generated_at','kind'];
  rows=rows.map(r=>({...r,origin:wire(r.origin_ms),target:wire(r.target_ms),generated_at:wire(r.generated_at_ms)}));
 }
 const esc=v=>{const s=String(v??'');return /[",\r\n]/.test(s)?`"${s.replaceAll('"','""')}"`:s;};
 return [fields.join(','),...rows.map(r=>fields.map(f=>esc(r[f])).join(','))].join('\r\n');
}
