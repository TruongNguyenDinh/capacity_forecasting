import http from 'node:http';
import {readFile, stat} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import {timingSafeEqual} from 'node:crypto';
import {exportCsv,history,ingest,snapshot} from './cloud-store.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const dist = path.join(root, 'web/frontend/dist');
const port = Number(process.env.PORT || 8502);
const token = process.env.CLOUD_PUSH_TOKEN || '';
const clients = new Set();
let latest = null, lastError = null;

if (token.length < 32) {
  console.error('Set CLOUD_PUSH_TOKEN to a random secret of at least 32 characters.');
  process.exit(1);
}

function json(res,status,body) {
  res.writeHead(status,{'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store'});
  res.end(JSON.stringify(body));
}
function message() {return {snapshot:latest,service_error:lastError};}
function publish() {
  const event=`event: snapshot\ndata: ${JSON.stringify(message())}\n\n`;
  for (const client of clients) if (!client.write(event)) client.destroy();
}
function authorized(req) {
  const supplied=(req.headers.authorization || '').replace(/^Bearer\s+/i,'');
  const a=Buffer.from(supplied), b=Buffer.from(token);
  return a.length===b.length && timingSafeEqual(a,b);
}
async function body(req,limit=5*1024*1024) {
  const chunks=[];let size=0;
  for await (const chunk of req) {
    size+=chunk.length;
    if (size>limit) throw new Error('Payload exceeds 1 MB');
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}
async function loadLatest() {
  try {latest=snapshot();lastError=null;publish();}
  catch(error) {lastError=error.message;publish();}
}
const mime={'.html':'text/html; charset=utf-8','.js':'text/javascript; charset=utf-8',
  '.css':'text/css; charset=utf-8','.svg':'image/svg+xml','.png':'image/png','.ico':'image/x-icon'};

const server=http.createServer(async(req,res)=>{
  try {
    const url=new URL(req.url,'http://localhost');
    if (req.method==='POST' && url.pathname==='/api/push') {
      if (!authorized(req)) return json(res,401,{error:'Unauthorized'});
      const incoming=await body(req);
      const batch=Array.isArray(incoming.snapshots)?incoming.snapshots:[incoming];
      if (!batch.length||batch.length>100) return json(res,400,{error:'Send between 1 and 100 snapshots'});
      let result;
      for (const item of batch) result=ingest(item);
      await loadLatest();
      return json(res,200,{ok:true,snapshots:batch.length,origin:result.origin});
    }
    if (req.method!=='GET') return json(res,405,{error:'Method not allowed'});
    if (url.pathname==='/api/events') {
      if (clients.size>=200) return json(res,503,{error:'Too many subscribers'});
      res.writeHead(200,{'Content-Type':'text/event-stream','Cache-Control':'no-cache',
        'Connection':'keep-alive','X-Accel-Buffering':'no'});
      res.write(`event: snapshot\ndata: ${JSON.stringify(message())}\n\n`);
      clients.add(res);res.on('close',()=>clients.delete(res));return;
    }
    if (url.pathname==='/api/snapshot') return json(res,200,message());
    if (url.pathname==='/api/health') return json(res,latest?200:503,
      {ready:!!latest,service_error:lastError});
    if (url.pathname==='/api/history' || url.pathname==='/api/export') {
      const params=Object.fromEntries(url.searchParams);
      const start=Date.parse(params.start),end=Date.parse(params.end);
      const turbine=params.turbine??'0';
      if (!Number.isFinite(start)||!Number.isFinite(end)||end<start||end-start>7*86400000
          || !/^(?:[0-9]|1[0-6])$/.test(turbine)
          || !['10m','1h','1w'].includes(params.horizon||'10m'))
        return json(res,400,{error:'Invalid dates (maximum 7 days), turbine or horizon'});
      const exporting=url.pathname==='/api/export';
      if (exporting && !['scada','forecasts'].includes(params.kind||'scada'))
        return json(res,400,{error:'Invalid export kind'});
      const result=exporting?exportCsv(params):history(params);
      if (!exporting) return json(res,200,result);
      res.writeHead(200,{'Content-Type':'text/csv; charset=utf-8',
        'Content-Disposition':`attachment; filename="${params.kind||'scada'}-${start}.csv"`,
        'Cache-Control':'no-store'});
      return res.end('\uFEFF'+result);
    }
    if (url.pathname.startsWith('/api/')) return json(res,404,{error:'Unknown API route'});
    const requested=path.resolve(dist,'.'+decodeURIComponent(url.pathname));
    if (requested!==dist&&!requested.startsWith(dist+path.sep)) return json(res,403,{error:'Forbidden path'});
    let file=requested;
    try {if (!(await stat(file)).isFile()) file=path.join(dist,'index.html');}
    catch {file=path.join(dist,'index.html');}
    try {
      const data=await readFile(file);
      res.writeHead(200,{'Content-Type':mime[path.extname(file)]||'application/octet-stream',
        'Cache-Control':file.endsWith('.html')?'no-cache':'public, max-age=3600'});
      res.end(data);
    } catch {json(res,503,{error:'Frontend build is missing'});}
  } catch(error) {if (!res.headersSent) json(res,400,{error:error.message});else res.end();}
});
const heartbeat=setInterval(()=>{for(const client of clients)if(!client.write(': heartbeat\n\n'))client.destroy();},15000);
server.listen(port,process.env.HOST||'0.0.0.0',async()=>{
  await loadLatest();
  console.log(`Dashboard receiver listening on ${server.address().address}:${port}`);
});
function shutdown() {
  clearInterval(heartbeat);for(const client of clients)client.end();
  server.close();
}
process.on('SIGTERM',shutdown);process.on('SIGINT',shutdown);
