import http from 'node:http';
import { readFile, stat } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { timingSafeEqual } from 'node:crypto';
import { PythonWorker } from './python.mjs';
import {createAuthService} from './auth.mjs';
import {createMailer} from './mail.mjs';
import {createReportService} from './reports.mjs';

const dist = path.resolve(fileURLToPath(new URL('../frontend/dist/', import.meta.url)));
const port = Number(process.env.PORT || 8502);
const pollMs = Math.max(10000, Number(process.env.SCADA_POLL_MS || 30000));
const worker = new PythonWorker();
const mailer=createMailer(process.env);
const auth=createAuthService({worker,env:process.env,mailer});
const reports=createReportService({worker,mailer,env:process.env});
const clients = new Map();
let current = null, lastError = null, timer, shuttingDown = false;
let cloudLastSent = '', cloudPushInFlight = false;
let historyImportAttempted = false;
let reportTimer;
// Per-IP cap on /api/* requests (fixed window). Token-protected /api/v1/* is exempt.
const rateLimitMax = Math.max(1, Number(process.env.RATE_LIMIT_MAX || 200));
const rateLimitWindowMs = Math.max(1000, Number(process.env.RATE_LIMIT_WINDOW_MS || 60*60*1000));
const requestCounts = new Map();

function json(res, status, body) {
  res.writeHead(status, {'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store'});
  res.end(JSON.stringify(body));
}
/** Count one request for `ip`; returns ms to wait when over the limit, else 0. */
function rateLimitWait(ip, now=Date.now()) {
  if (requestCounts.size > 10000)
    for (const [key,item] of requestCounts) if (now-item.start >= rateLimitWindowMs) requestCounts.delete(key);
  let record = requestCounts.get(ip);
  if (!record || now-record.start >= rateLimitWindowMs) {record = {start:now,count:0}; requestCounts.set(ip,record);}
  if (record.count >= rateLimitMax) return record.start+rateLimitWindowMs-now;
  record.count++;
  return 0;
}
async function readBody(req) {
  let raw='',size=0;
  for await (const chunk of req) {
    size+=chunk.length;
    if(size>24*1024) throw Object.assign(new Error('Request body is too large'),{status:413});
    raw+=chunk;
  }
  if(!raw) return {};
  try {return JSON.parse(raw);} catch {throw Object.assign(new Error('Invalid JSON body'),{status:400});}
}
function message() {return {snapshot:current, service_error:lastError};}
function logQuery(url, maximum=500) {
  const params = Object.fromEntries(url.searchParams);
  const hasStart = params.start !== undefined, hasEnd = params.end !== undefined;
  const start = hasStart ? Date.parse(params.start) : NaN;
  const end = hasEnd ? Date.parse(params.end) : NaN;
  const turbine = params.turbine ?? '0';
  const horizon = params.horizon ?? '10m';
  const view = params.view ?? 'measurements';
  const maximumDays = horizon === '1w' ? 21 : 7;
  const limit = params.limit ?? '100', offset = params.offset ?? '0';
  if (hasStart !== hasEnd || (hasStart && (!Number.isFinite(start) || !Number.isFinite(end)
      || end < start || end-start > maximumDays*86400000))
      || !/^(?:[0-9]|1[0-6])$/.test(turbine)
      || !['10m','1h','1d','1w'].includes(horizon)
      || !['measurements','forecasts'].includes(view)
      || (view === 'forecasts' && !['1d','1w'].includes(horizon))
      || !/^\d+$/.test(limit) || Number(limit) < 1 || Number(limit) > maximum
      || !/^\d+$/.test(offset) || !Number.isSafeInteger(Number(offset))) {
    throw new Error(`Invalid log filters (date range maximum ${maximumDays} days; turbine 0..16; valid horizon and pagination required)`);
  }
  return {...params, turbine, horizon, view, limit:Number(limit), offset:Number(offset)};
}
function authorized(req, expected) {
  const supplied = req.headers.authorization || '';
  const token = supplied.startsWith('Bearer ') ? supplied.slice(7) : '';
  const a = Buffer.from(token), b = Buffer.from(expected);
  return a.length === b.length && timingSafeEqual(a,b);
}
function csvCell(value) {
  const text = value == null ? '' : String(value);
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"','""')}"` : text;
}
function publish() {
  const event = `event: snapshot\ndata: ${JSON.stringify(message())}\n\n`;
  for (const client of clients.keys()) {
    // Slow clients reconnect and receive the newest snapshot; never buffer an
    // unbounded event history in the Node process.
    if (!client.write(event)) client.destroy();
  }
}
async function pushSnapshotToCloud() {
  const endpoint = process.env.CLOUD_PUSH_URL;
  const secret = process.env.CLOUD_PUSH_TOKEN;
  if (!endpoint || !secret || !current?.origin || cloudPushInFlight) return;
  const key = `${current.origin}|${current.generated_at || ''}`;
  if (key === cloudLastSent) return;
  cloudPushInFlight = true;
  try {
    const response = await fetch(endpoint, {
      method: 'POST',
      headers: {'Content-Type':'application/json','Authorization':`Bearer ${secret}`},
      body: JSON.stringify({snapshot:current,service_error:lastError}),
      signal: AbortSignal.timeout(12000),
    });
    if (!response.ok) throw new Error(`Cloud receiver returned HTTP ${response.status}`);
    cloudLastSent = key;
    console.log(`[cloud relay] forwarded snapshot ${current.origin}`);
  } catch (error) {
    console.error(`[cloud relay] ${error.message}; will retry on next refresh`);
  } finally {cloudPushInFlight = false;}
}
async function refresh() {
  try {
    await worker.request('infer');
    current = await worker.request('snapshot');
    lastError = null;
  } catch (error) {lastError = error.message;}
  publish();
  void pushSnapshotToCloud();
}
async function tick() {
  if (shuttingDown) return;
  try {
    if (process.env.SCADA_OFFLINE !== '1') {
      const synced = await worker.request('sync');
      if (!historyImportAttempted) {
        historyImportAttempted = true;
        try {
          const imported = await worker.request('bootstrap',
            {preserve_timestamp:synced.source_timestamp},45000);
          if (!imported.ok) console.warn(`[history import] ${imported.error}`);
        } catch (error) {
          console.warn(`[history import] ${error.message}`);
        }
      }
    }
    await refresh();
  } catch (error) {lastError = error.message; publish();}
  finally {if (!shuttingDown) timer = setTimeout(tick, pollMs);}
}

const mime = {'.html':'text/html; charset=utf-8','.js':'text/javascript; charset=utf-8',
  '.css':'text/css; charset=utf-8','.svg':'image/svg+xml','.png':'image/png','.ico':'image/x-icon'};

const server = http.createServer(async (req,res) => {
  try {
    const url = new URL(req.url,'http://localhost');
    if (url.pathname.startsWith('/api/') && !url.pathname.startsWith('/api/v1/')) {
      const wait = rateLimitWait(req.socket?.remoteAddress || 'unknown');
      // Signed-in ADMIN sessions are never limited; only checked once an IP is over the cap.
      const admin = wait > 0 && (await auth.authenticate(req).catch(()=>null))?.role === 'ADMIN';
      if (wait > 0 && !admin) {
        res.setHeader('Retry-After', String(Math.ceil(wait/1000)));
        return json(res,429,{error:'Quá nhiều yêu cầu từ địa chỉ này, vui lòng thử lại sau'});
      }
    }
    const isWrite=['POST','PUT','PATCH','DELETE'].includes(req.method);
    if(isWrite && !auth.verifyOrigin(req)) return json(res,403,{error:'Cross-origin request denied'});

    if(url.pathname==='/api/auth/login' && req.method==='POST') {
      const result=await auth.login(req,await readBody(req));
      res.setHeader('Set-Cookie',result.cookie);
      return json(res,200,{user:result.user});
    }
    if(url.pathname==='/api/auth/logout' && req.method==='POST') {
      const currentUser=await auth.authenticate(req).catch(()=>null);
      const result=await auth.logout(req);
      if(currentUser) for(const [client,session] of clients) if(session?.session_hash===currentUser.session_hash){client.end();clients.delete(client);}
      res.setHeader('Set-Cookie',result.cookie);
      return json(res,200,{ok:true});
    }
    if(url.pathname==='/api/auth/me' && req.method==='GET') {
      const user=await auth.authenticate(req);
      if(!user)return json(res,401,{error:'Authentication required'});
      const {session_hash,...safeUser}=user;
      return json(res,200,{user:safeUser});
    }
    if(url.pathname==='/api/auth/password-reset-requests' && req.method==='POST')
      return json(res,200,await auth.requestReset(req,await readBody(req)));
    if(url.pathname==='/api/auth/password-reset/complete' && req.method==='POST')
      return json(res,200,await auth.completeReset(await readBody(req)));
    if(url.pathname==='/api/health' && req.method==='GET') return json(res,current ? 200 : 503,
      {ready:!!current,worker_running:!!worker.child,service_error:lastError});
    if(url.pathname.startsWith('/api/')) {
      const publicReadPaths=new Set(['/api/health','/api/snapshot','/api/events','/api/history','/api/trial',
        '/api/export','/api/log','/api/log.csv']);
      const publicRead=req.method==='GET' && publicReadPaths.has(url.pathname);
      const user=['/api/v1/log','/api/v1/data'].includes(url.pathname)||publicRead
        ?null:await auth.authenticate(req);
      const requireUser=()=>{
        if(!user) throw Object.assign(new Error('Authentication required'),{status:401});
        if(user.must_change_password) throw Object.assign(new Error('Change your temporary password before continuing'),{status:423});
        return user;
      };
      const requireAdmin=()=>{
        const currentUser=requireUser();
        if(currentUser.role!=='ADMIN') throw Object.assign(new Error('ADMIN role required'),{status:403});
        return currentUser;
      };
      if(url.pathname==='/api/auth/change-password' && req.method==='POST') {
        if(!user) return json(res,401,{error:'Authentication required'});
        return json(res,200,await auth.changePassword(user,await readBody(req)));
      }
      if(url.pathname==='/api/account/token-requests' && req.method==='POST')
        return json(res,201,await auth.requestApiToken(requireUser(),await readBody(req)));
      if(url.pathname==='/api/account/token-requests' && req.method==='GET')
        return json(res,200,await worker.request('auth',{action:'list_user_token_requests',user_id:requireUser().id}));
      const claimMatch=url.pathname.match(/^\/api\/account\/token-requests\/(\d+)\/claim$/);
      if(claimMatch && req.method==='POST')
        return json(res,200,await auth.claimApiToken(requireUser(),Number(claimMatch[1])));
      if(url.pathname==='/api/account/tokens' && req.method==='GET')
        return json(res,200,await auth.listApiTokens(requireUser()));
      const revokeMatch=url.pathname.match(/^\/api\/account\/tokens\/([a-f0-9]{64})\/revoke$/);
      if(revokeMatch && req.method==='POST')
        return json(res,200,await auth.revokeApiToken(requireUser(),{token_hash:revokeMatch[1]}));

      if(url.pathname==='/api/admin/users' && req.method==='GET')
        return json(res,200,await auth.listUsers(requireAdmin()));
      if(url.pathname==='/api/admin/users' && req.method==='POST')
        return json(res,201,await auth.createUser(requireAdmin(),await readBody(req)));
      const userAction=url.pathname.match(/^\/api\/admin\/users\/(\d+)\/(lock|unlock|delete)$/);
      if(userAction && req.method==='POST') {
        const actor=requireAdmin();
        const result=await auth.manageUser(actor,Number(userAction[1]),({lock:'lock_user',unlock:'unlock_user',delete:'delete_user'})[userAction[2]]);
        if(userAction[2]!=='unlock') for(const [client,session] of clients) if(session.user_id===Number(userAction[1])){client.end();clients.delete(client);}
        return json(res,200,result);
      }
      if(url.pathname==='/api/admin/password-reset-requests' && req.method==='GET') {
        requireAdmin(); return json(res,200,await auth.listResetRequests());
      }
      const resetDecision=url.pathname.match(/^\/api\/admin\/password-reset-requests\/(\d+)\/(approve|reject)$/);
      if(resetDecision && req.method==='POST')
        return json(res,200,await auth.reviewReset(requireAdmin(),Number(resetDecision[1]),resetDecision[2]==='approve'));
      if(url.pathname==='/api/admin/api-token-requests' && req.method==='GET') {
        requireAdmin(); return json(res,200,await auth.listApiTokenRequests());
      }
      const tokenDecision=url.pathname.match(/^\/api\/admin\/api-token-requests\/(\d+)\/(approve|reject)$/);
      if(tokenDecision && req.method==='POST')
        return json(res,200,await auth.reviewApiToken(requireAdmin(),Number(tokenDecision[1]),tokenDecision[2]==='approve'));
      if(url.pathname==='/api/admin/api-tokens' && req.method==='GET') {
        requireAdmin(); return json(res,200,await auth.listAllApiTokens());
      }
      const adminTokenRevoke=url.pathname.match(/^\/api\/admin\/api-tokens\/([a-f0-9]{64})\/revoke$/);
      if(adminTokenRevoke && req.method==='POST')
        return json(res,200,await auth.adminRevokeApiToken(requireAdmin(),adminTokenRevoke[1]));
      if(url.pathname==='/api/admin/audit' && req.method==='GET') {
        requireAdmin(); return json(res,200,await auth.listAudit());
      }
      // Trial (experimental) NSMO bulletins: developer log for ADMIN.
      if(url.pathname==='/api/admin/trials' && req.method==='GET') {
        requireAdmin(); return json(res,200,await worker.request('trial',{action:'summary'},60000));
      }
      if(url.pathname==='/api/admin/trials/detail' && req.method==='GET') {
        requireAdmin();
        return json(res,200,await worker.request('trial',{action:'detail',trial:url.searchParams.get('trial'),
          days:Number(url.searchParams.get('days')||3)},60000));
      }
      if(url.pathname.startsWith('/api/admin/reports'))
        return await reports.route({req,res,url,actor:requireAdmin(),readBody,json});
      if(req.method==='GET' && ['/api/v1/log','/api/v1/data'].includes(url.pathname)) {
        const supplied=(req.headers.authorization||'').startsWith('Bearer ')?req.headers.authorization.slice(7):'';
        const legacyToken=process.env.LOG_API_TOKEN;
        if(url.pathname==='/api/v1/log' && !legacyToken && !supplied)
          return json(res,503,{error:'External log API is not configured'});
        const legacyAuthorized=legacyToken&&authorized(req,legacyToken);
        const tokenUser=legacyAuthorized?null:await auth.authenticateApiToken(supplied);
        if(!legacyAuthorized && (!tokenUser || tokenUser.scope!=='log:read')) return json(res,401,{error:'Unauthorized'});
        if(url.pathname==='/api/v1/data') {
          const end=new Date();
          const start=new Date(end.getTime()-24*60*60*1000);
          const from=start.toISOString(), to=end.toISOString();
          const history=await worker.request('log',{start:from,end:to,turbine:0,horizon:'10m',limit:20000,offset:0},30000);
          return json(res,200,{generated_at:new Date().toISOString(),range:{from,to},
            realtime:message(),history:{...history,horizon:'10m',limit:history.rows.length,offset:0}});
        }
      } else if (req.method!=='GET') {
        return json(res,405,{error:'Method not allowed'});
      } else if(!publicRead && !['/api/health'].includes(url.pathname)) {
        requireUser();
      }
    } else if(req.method!=='GET') return json(res,405,{error:'Only GET is supported'});

    if (url.pathname === '/api/events') {
      if (clients.size >= 200) return json(res,503,{error:'Too many subscribers'});
      res.writeHead(200, {'Content-Type':'text/event-stream','Cache-Control':'no-cache',
        'Connection':'keep-alive','X-Accel-Buffering':'no'});
      res.write(`event: snapshot\ndata: ${JSON.stringify(message())}\n\n`);
      const session=await auth.authenticate(req).catch(()=>null);
      clients.set(res,session?{session_hash:session.session_hash,user_id:session.id}:null);
      res.on('close', () => clients.delete(res));
      return;
    }
    if (url.pathname === '/api/snapshot') return json(res,200,message());
    if (url.pathname === '/api/trial') {
      const params=Object.fromEntries(['trial','start','end','resolution'].map(k=>[k,url.searchParams.get(k)||undefined]));
      if(!params.start||!params.end) return json(res,400,{error:'start and end are required'});
      try {return json(res,200,await worker.request('trial',{action:'series',...params},30000));}
      catch(error) {return json(res,400,{error:error.message});}
    }
    if (url.pathname === '/api/health') return json(res,current ? 200 : 503,
      {ready:!!current,worker_running:!!worker.child,service_error:lastError});
    if (['/api/log','/api/log.csv','/api/v1/log'].includes(url.pathname)) {
      const external = url.pathname === '/api/v1/log';
      if (external) {
        // Authorized above with either the legacy shared token or a scoped user token.
      }
      const exporting = url.pathname === '/api/log.csv';
      let params;
      try {params = logQuery(url);}
      catch (error) {return json(res,400,{error:error.message});}
      if (exporting && !params.start) return json(res,400,{error:'CSV export requires both start and end'});
      const result = await worker.request('log',params,30000);
      if (!exporting) return json(res,200,{...result,limit:params.limit,offset:params.offset});
       const columns = ['timestamp','turbine','active_power_kw','forecast_power_kw','forecast_origin',
        'forecast_target','model_version','forecast_generated_at','forecast_kind',
        'wind_speed_m_s','wind_direction_deg','temperature_c'];
       if (params.horizon === '1w') columns.push('period_end','actual_days','forecast_days');
      const slug = params.turbine === '0' ? 'all-turbines' : `turbine-${params.turbine}`;
      res.writeHead(200, {'Content-Type':'text/csv; charset=utf-8',
        'Content-Disposition':`attachment; filename="wind-log-${slug}.csv"`,'Cache-Control':'no-store'});
      const write = async chunk => {
        if (!res.write(chunk)) await new Promise(resolve=>{res.once('drain',resolve);res.once('close',resolve);});
      };
      await write('\uFEFF'+columns.join(',')+'\r\n');
      let page = result, rowOffset = 0;
      while (true) {
        for (const row of page.rows) await write(columns.map(key=>csvCell(row[key])).join(',')+'\r\n');
        rowOffset += page.rows.length;
        if (rowOffset >= result.total || page.rows.length === 0 || res.destroyed) break;
        page = await worker.request('log',{...params,offset:rowOffset},30000);
      }
      return res.end();
    }
    if (url.pathname === '/api/history' || url.pathname === '/api/export') {
      const params = Object.fromEntries(url.searchParams);
      const start = Date.parse(params.start), end = Date.parse(params.end);
      const turbine = params.turbine ?? '0';
      const maximumDays = params.horizon === '1w' ? 21 : 7;
      if (!Number.isFinite(start) || !Number.isFinite(end) || end < start || end-start > maximumDays*86400000
          || !/^(?:[0-9]|1[0-6])$/.test(turbine)
          || !['10m','1h','1d','1w'].includes(params.horizon || '10m')) {
        return json(res,400,{error:`Invalid dates (maximum ${maximumDays} days), turbine or horizon`});
      }
      const exporting = url.pathname === '/api/export';
      if (exporting && !['scada','forecasts'].includes(params.kind || 'scada'))
        return json(res,400,{error:'Invalid export kind'});
      const result = await worker.request(exporting ? 'export' : 'history', params, 20000);
      if (!exporting) return json(res,200,result);
      res.writeHead(200, {'Content-Type':'text/csv; charset=utf-8',
        'Content-Disposition':`attachment; filename="${params.kind || 'scada'}-${start}.csv"`,
        'Cache-Control':'no-store'});
      return res.end('\uFEFF'+result);
    }
    if (url.pathname.startsWith('/api/')) return json(res,404,{error:'Unknown API route'});
    const requested = path.resolve(dist, '.'+decodeURIComponent(url.pathname));
    if (requested !== dist && !requested.startsWith(dist + path.sep)) return json(res,403,{error:'Forbidden path'});
    let file = requested;
    try {if (!(await stat(file)).isFile()) file = path.join(dist,'index.html');}
    catch {file = path.join(dist,'index.html');}
    try {
      const body = await readFile(file);
      res.writeHead(200, {'Content-Type':mime[path.extname(file)] || 'application/octet-stream',
        'Cache-Control':file.endsWith('.html') ? 'no-cache' : 'public, max-age=3600'});
      res.end(body);
    } catch {json(res,503,{error:'Frontend is not built. Run npm run build in web/.'});}
  } catch (error) {if (!res.headersSent) json(res,error.status||503,{error:error.message}); else res.end();}
});

const heartbeat = setInterval(() => {
  for (const [client,session] of clients) {
    if(!session){
      if(!client.write(': heartbeat\n\n')){clients.delete(client);client.destroy();}
      continue;
    }
    void auth.refreshSession(session.session_hash,session.user_id).then(active=>{
      if(!active){clients.delete(client);client.end();return;}
      if(!client.write(': heartbeat\n\n')){clients.delete(client);client.destroy();}
    }).catch(()=>{clients.delete(client);client.end();});
  }
},15000);
server.on('error',(error) => {console.error(error.message); shutdown(); process.exitCode=1;});
server.listen(port, process.env.HOST || '0.0.0.0', async () => {
  console.log(`Wind dashboard: http://localhost:${server.address().port}`);
  // First use persisted data, then fetch the cloud without involving browsers.
  await refresh();
  tick();
  // shutdown() may already have run while the first refresh was awaited.
  if(!shuttingDown && process.env.REPORT_SCHEDULER!=='0') reportTimer=setInterval(()=>void reports.tick(),30000);
});
function shutdown() {
  shuttingDown = true;
  clearTimeout(timer); clearInterval(heartbeat); clearInterval(reportTimer);
  for (const client of clients.keys()) client.end();
  worker.close(); server.close();
}
process.on('SIGTERM',shutdown);
process.on('SIGINT',shutdown);
