import {createHash, randomBytes, scrypt as scryptCallback, timingSafeEqual} from 'node:crypto';
import {promisify} from 'node:util';

const scrypt=promisify(scryptCallback);
const COOKIE='wf_session';
const SESSION_MS=12*60*60*1000;
const RESET_MS=30*60*1000;
const MIN_PASSWORD=6;
const failCounts=new Map();
const DUMMY_USER_PROMISE=passwordRecord('DummyAccount123');

const digest=value=>createHash('sha256').update(value).digest('hex');
const opaque=()=>randomBytes(32).toString('base64url');
const publicUser=user=>user && ({id:user.id,username:user.username,email:user.email,role:user.role,
  must_change_password:!!user.must_change_password,last_seen_at:user.last_seen_at,online:user.online});
const dbTime=milliseconds=>new Date(milliseconds).toISOString().replace(/\.\d{3}Z$/,'+00:00');

async function passwordRecord(password) {
  if(typeof password!=='string' || [...password].length<MIN_PASSWORD || [...password].length>256
      || !/^[\p{L}\p{N}@]+$/u.test(password))
    throw Object.assign(new Error(`Mật khẩu cần có ít nhất ${MIN_PASSWORD} ký tự; chỉ dùng chữ, số và @.`),{status:400});
  const salt=randomBytes(16);
  const key=await scrypt(password,salt,64,{N:16384,r:8,p:1,maxmem:64*1024*1024});
  return {password_salt:salt.toString('hex'),password_hash:key.toString('hex')};
}

async function matchesPassword(password,user) {
  if(typeof password!=='string' || !user?.password_salt || !user?.password_hash) return false;
  if(password.length>256)return false;
  const salt=Buffer.from(user.password_salt,'hex');
  const expected=Buffer.from(user.password_hash,'hex');
  if(expected.length!==64) return false;
  const actual=await scrypt(password,salt,64,{N:16384,r:8,p:1,maxmem:64*1024*1024});
  return timingSafeEqual(actual,expected);
}

function cookieHeader(value,env,{clear=false}={}) {
  const parts=[`${COOKIE}=${clear?'':value}`,'Path=/','HttpOnly','SameSite=Lax'];
  if(env.APP_BASE_URL?.startsWith('https://')) parts.push('Secure');
  if(clear) parts.push('Max-Age=0');
  else parts.push(`Max-Age=${Math.floor(SESSION_MS/1000)}`);
  return parts.join('; ');
}

function cookieValue(req) {
  const pair=(req.headers.cookie||'').split(';').map(part=>part.trim()).find(part=>part.startsWith(`${COOKIE}=`));
  try {return pair ? decodeURIComponent(pair.slice(COOKIE.length+1)) : '';} catch {return '';}
}

function verifyOrigin(req,env) {
  const origin=req.headers.origin;
  if(!origin) return false;
  try {
    const parsed=new URL(origin);
    const expected=env.APP_BASE_URL ? new URL(env.APP_BASE_URL) : null;
    return expected ? parsed.origin===expected.origin : parsed.host===req.headers.host;
  } catch {return false;}
}

function rateLimit(key) {
  if(failCounts.size>5000)for(const [ip,item] of failCounts)if(Date.now()-item.at>15*60*1000)failCounts.delete(ip);
  const now=Date.now(), record=failCounts.get(key)||{count:0,at:now};
  if(now-record.at>15*60*1000){record.count=0;record.at=now;}
  if(record.count>=10) return false;
  record.count++; failCounts.set(key,record); return true;
}

export function createAuthService({worker,env=process.env,mailer,now=()=>Date.now()}) {
  const call=(action,fields={})=>worker.request('auth',{action,...fields});
  return {
    async login(req,body) {
      const key=req.socket?.remoteAddress||'unknown';
      if(!rateLimit(key)) throw Object.assign(new Error('Too many login attempts; try again later'),{status:429});
      const user=await call('user_by_username',{username:String(body.username||'').trim()});
      const matched=await matchesPassword(String(body.password||''),user||await DUMMY_USER_PROMISE);
      if(!matched || user.locked_at || user.deleted_at) {
        await call('record_audit',{event:'login_failed'}).catch(()=>{});
        throw Object.assign(new Error('Invalid username or password'),{status:401});
      }
      failCounts.delete(key);
      const session=opaque();
      await call('create_session',{user_id:user.id,session_hash:digest(session),expires_at:dbTime(now()+SESSION_MS)});
      return {user:publicUser(user),cookie:cookieHeader(session,env)};
    },
    async authenticate(req) {
      const value=cookieValue(req);
      if(!value) return null;
      const sessionHash=digest(value);
      const user=await call('user_by_session',{session_hash:sessionHash});
      if(!user) return null;
      await call('touch_session',{session_hash:sessionHash,user_id:user.id});
      return {...publicUser(user),session_hash:sessionHash};
    },
    async refreshSession(sessionHash,userId) {
      const user=await call('user_by_session',{session_hash:sessionHash});
      if(!user || user.id!==userId) return false;
      await call('touch_session',{session_hash:sessionHash,user_id:userId});
      return true;
    },
    async logout(req) {
      const value=cookieValue(req);
      if(value) await call('delete_session',{session_hash:digest(value)});
      return {cookie:cookieHeader('',env,{clear:true})};
    },
    async changePassword(user,body) {
      if(!user.must_change_password && !await matchesPassword(String(body.current_password||''),await call('user_by_username',{username:user.username})))
        throw Object.assign(new Error('Current password is incorrect'),{status:400});
      const record=await passwordRecord(body.new_password);
      await call('change_password',{user_id:user.id,...record,keep_session_hash:user.session_hash});
      return {ok:true};
    },
    async requestReset(req,body) {
      const key=`reset:${req.socket?.remoteAddress||'unknown'}`;
      if(!rateLimit(key)) throw Object.assign(new Error('Too many requests; try again later'),{status:429});
      const username=String(body.username||'').trim(), email=String(body.email||'').trim().toLowerCase();
      if(!username || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) throw Object.assign(new Error('Enter a valid username and Gmail address'),{status:400});
      await call('request_password_reset',{username,email});
      return {ok:true,message:'If the account and email match, the request will be sent to an administrator for review.'};
    },
    async reviewReset(actor,requestId,approve) {
      if(approve && !mailer?.ready) throw Object.assign(new Error('Email delivery is not configured'),{status:503});
      const secret=opaque();
      const expires=dbTime(now()+RESET_MS);
      if(approve) {
        const pending=await call('list_reset_requests',{status:'PENDING'});
        const item=pending.find(row=>row.id===requestId);
        if(!item) throw Object.assign(new Error('Password reset request not found'),{status:404});
        let resetUrl;
        try {resetUrl=new URL(`/reset-password#token=${encodeURIComponent(secret)}`,env.APP_BASE_URL).toString();}
        catch {throw Object.assign(new Error('Set APP_BASE_URL to the web address users can access'),{status:503});}
        await mailer.sendReset({to:item.email,username:item.username,resetUrl,expiresMinutes:30});
      }
      await call('review_reset_request',{request_id:requestId,approve,actor_id:actor.id,
        token_hash:approve?digest(secret):'',expires_at:expires});
      return {ok:true};
    },
    async completeReset(body) {
      const token=String(body.token||'');
      if(token.length<30) throw Object.assign(new Error('Reset link is invalid or expired'),{status:400});
      const record=await passwordRecord(body.new_password);
      await call('consume_reset_token',{token_hash:digest(token),...record});
      return {ok:true};
    },
    async createUser(actor,body) {
      const username=String(body.username||'').trim(), email=String(body.email||'').trim().toLowerCase();
      if(!/^[a-zA-Z0-9_.-]{3,40}$/.test(username)) throw Object.assign(new Error('Username must be 3–40 letters, digits, dot, dash or underscore'),{status:400});
      if(!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) throw Object.assign(new Error('Enter a valid email address'),{status:400});
      const initialPassword='123456';
      const record=await passwordRecord(initialPassword);
      let result;
      try {result=await call('create_user',{actor_id:actor.id,username,email,...record});}
      catch(error){throw Object.assign(new Error('Username or email is already in use'),{status:409});}
      return {id:result.id,username,email,initial_password:initialPassword,must_change_password:true};
    },
    async listUsers(){return call('list_users');},
    async manageUser(actor,id,action) {
      if(!Number.isSafeInteger(id)||id<1) throw Object.assign(new Error('Invalid account id'),{status:400});
      if(!['lock_user','unlock_user','delete_user'].includes(action)) throw Object.assign(new Error('Invalid account action'),{status:400});
      try {return await call(action,{actor_id:actor.id,user_id:id});}
      catch(error){throw Object.assign(error,{status:400});}
    },
    async listResetRequests(){return call('list_reset_requests',{status:'PENDING'});},
    async listApiTokenRequests(){return call('list_api_token_requests');},
    async reviewApiToken(actor,requestId,approve) {
      if(!Number.isSafeInteger(requestId)||requestId<1) throw Object.assign(new Error('Invalid request id'),{status:400});
      return call('review_api_token_request',{request_id:requestId,approve,actor_id:actor.id});
    },
    async requestApiToken(user,body) {
      const name=String(body.name||'').trim();
      if(name.length<2||name.length>60) throw Object.assign(new Error('Token name must be 2–60 characters'),{status:400});
      return call('request_api_token',{user_id:user.id,name,scope:'log:read'});
    },
    async claimApiToken(user,requestId) {
      if(!Number.isSafeInteger(requestId)||requestId<1) throw Object.assign(new Error('Invalid token request id'),{status:400});
      const secret=`wfa_${opaque()}`;
      await call('claim_api_token',{user_id:user.id,request_id:requestId,token_hash:digest(secret)});
      return {token:secret,scope:'log:read'};
    },
    async listApiTokens(user){return call('list_api_tokens',{user_id:user.id});},
    async revokeApiToken(user,body) {
      const hash=String(body.token_hash||'');
      if(!/^[a-f0-9]{64}$/.test(hash)) throw Object.assign(new Error('Invalid token identifier'),{status:400});
      return call('revoke_api_token',{user_id:user.id,token_hash:hash});
    },
    async authenticateApiToken(token) {
      if(!token) return null;
      return call('authenticate_api_token',{token_hash:digest(token)});
    },
    async listAllApiTokens(){return call('list_all_api_tokens');},
    async adminRevokeApiToken(actor,tokenHash) {
      if(!/^[a-f0-9]{64}$/.test(tokenHash)) throw Object.assign(new Error('Invalid token identifier'),{status:400});
      return call('admin_revoke_api_token',{actor_id:actor.id,token_hash:tokenHash});
    },
    listAudit(){return call('audit');},
    verifyOrigin(req){return verifyOrigin(req,env);},
    setCookie(value){return value;},
    publicUser,
  };
}

export {COOKIE, RESET_MS, SESSION_MS, digest, passwordRecord, cookieHeader};
