const localUrl = (process.env.LOCAL_WEB_URL || 'http://127.0.0.1:8502').replace(/\/$/,'');
const cloudUrl = process.env.CLOUD_PUSH_URL;
const token = process.env.CLOUD_PUSH_TOKEN;
const STEP = 10 * 60 * 1000;
const MAX_RANGE = 7 * 24 * 60 * 60 * 1000;

if (!cloudUrl || !token) {
  console.error('Set CLOUD_PUSH_URL and CLOUD_PUSH_TOKEN before running this script.');
  process.exit(1);
}

async function getJson(url) {
  const response = await fetch(url, {signal:AbortSignal.timeout(30000)});
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || `HTTP ${response.status}: ${url}`);
  return body;
}
async function postSnapshots(snapshots) {
  const response = await fetch(cloudUrl, {
    method:'POST',
    headers:{'Content-Type':'application/json','Authorization':`Bearer ${token}`},
    body:JSON.stringify({snapshots}),
    signal:AbortSignal.timeout(60000),
  });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || `Cloud returned HTTP ${response.status}`);
  return body;
}
function toMs(value) {
  const result=Date.parse(value);
  if (!Number.isFinite(result)) throw new Error(`Invalid timestamp: ${value}`);
  return result;
}
function iso(value) {return new Date(value).toISOString();}
function isNumber(value) {return value!=null&&Number.isFinite(Number(value));}

const live=await getJson(`${localUrl}/api/snapshot`);
const current=live.snapshot;
if (!current?.bounds?.[0] || !current?.bounds?.[1]) throw new Error('Local web has no stored SCADA history yet.');
const earliest=Math.max(toMs(current.bounds[0]),Date.now()-45*24*60*60*1000);
const latest=toMs(current.bounds[1]);
const byTime=new Map();
for (let start=earliest;start<=latest;start+=MAX_RANGE) {
  const end=Math.min(start+MAX_RANGE-STEP,latest);
  const requests=Array.from({length:16},(_,i)=>{
    const params=new URLSearchParams({start:iso(start),end:iso(end),horizon:'10m',turbine:String(i+1)});
    return getJson(`${localUrl}/api/history?${params}`);
  });
  const results=await Promise.all(requests);
  for(let i=0;i<16;i++)for(const point of results[i].points||[]){
    const timestamp=toMs(point.timestamp);
    const turbine=i+1;
    const rows=byTime.get(timestamp)||Array(16).fill(null);
    rows[turbine-1]={turbine,point};
    byTime.set(timestamp,rows);
  }
  console.log(`Read local history through ${iso(end)}`);
}

const times=[...byTime.keys()].sort((a,b)=>a-b);
const snapshots=[];
for(const timestamp of times){
  const turbines=byTime.get(timestamp);
  if(turbines.some(row=>!row||!isNumber(row.point.actual)))continue;
  const future=byTime.get(timestamp+STEP);
  snapshots.push({snapshot:{
    origin:iso(timestamp),target:iso(timestamp+STEP),generated_at:iso(timestamp),
    model_version:current.model_version,
    status:{...(current.status||{}),experiment_model_version:current.status?.experiment_model_version},
    turbines:turbines.map(({turbine,point},i)=>({
      turbine,active_power_kw:Number(point.actual),temperature_c:null,wind_speed_m_s:null,wind_direction_deg:null,
      matched_power_kw:isNumber(point.predicted)?Number(point.predicted):null,
      matched_kind:point.kind||null,
      forecast_power_kw:future&&isNumber(future[i]?.point.predicted)?Number(future[i].point.predicted):null,
      experiment_matched_power_kw:isNumber(point.experiment_predicted)?Number(point.experiment_predicted):null,
      experiment_forecast_power_kw:future&&isNumber(future[i]?.point.experiment_predicted)?Number(future[i].point.experiment_predicted):null,
    })),
  },service_error:null});
}

for(let i=0;i<snapshots.length;i+=50){
  const batch=snapshots.slice(i,i+50);
  await postSnapshots(batch);
  console.log(`Uploaded ${Math.min(i+batch.length,snapshots.length)}/${snapshots.length} snapshots`);
}
console.log(`Backfill complete: ${snapshots.length} complete 10-minute timestamps sent to cloud.`);
