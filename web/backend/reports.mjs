import {readFile} from 'node:fs/promises';
import path from 'node:path';

/**
 * Daily/weekly plant reports: the Python worker computes figures and writes .docx/.pdf;
 * this module schedules them, emails them and serves the ADMIN endpoints.
 * Schedule: every day at the configured time (default 01:00 Vietnam time) a daily report
 * for the previous day; on Mondays the weekly report (Monday–Sunday forecast) is attached too.
 */
export function createReportService({worker,mailer,env=process.env}) {
  const call=(action,params={},timeout=120000)=>worker.request('report',{action,...params},timeout);
  const audit=(event,actor)=>worker.request('auth',{action:'record_audit',event,actor_id:actor?.id??null}).catch(()=>{});
  const retryMs=Math.max(1000,Number(env.REPORT_RETRY_MS||15*60*1000));
  // Email sending (scheduled and manual) stays locked until REPORT_EMAIL=1 is set on the server.
  const emailEnabled=env.REPORT_EMAIL==='1';
  const locked=()=>Object.assign(new Error('Chức năng gửi email chưa được cấu hình (REPORT_EMAIL=1)'),{status:403});
  let running=false;

  async function send(ids,{test=null}={}) {
    const mail=await call('email',{ids,test:!!test});
    const to=test?[test]:mail.to;
    if(!to.length) {
      if(!test) await call('mark',{ids,status:'not_sent',error:'Chưa cấu hình email người nhận'});
      throw Object.assign(new Error('Chưa cấu hình email người nhận (tab Report › Email)'),{status:400,final:true});
    }
    const cc=test?[]:mail.cc, bcc=test?[]:mail.bcc;
    try {await mailer.sendReport({...mail,to,cc,bcc});}
    catch(error) {
      if(!test) await call('mark',{ids,status:'error',error:error.message});
      throw Object.assign(error,{status:502,final:!mailer.reportReady});
    }
    if(!test) await call('mark',{ids,status:'sent',sent_to:[...to,...cc,...bcc]});
    return {sent_to:[...to,...cc,...bcc]};
  }

  /** Scheduled sends retry up to 3 more times, 15 minutes apart. */
  function sendWithRetry(ids,attempt=1) {
    return send(ids).catch(error=>{
      console.error(`[report] gửi lần ${attempt} thất bại: ${error.message}`);
      if(attempt<=3 && !error.final) setTimeout(()=>void sendWithRetry(ids,attempt+1),retryMs).unref?.();
    });
  }

  async function tick() {
    if(running || !emailEnabled) return;
    running=true;
    try {
      const state=await call('schedule_state',{},30000);
      if(!state.enabled || state.now_hm<state.send_time || state.last_run_date===state.today) return;
      if(!await call('claim_run',{date:state.today},30000)) return;
      const ids=[(await call('generate',{kind:'daily',official:true,trigger:'schedule'})).id];
      if(state.weekday===0) ids.push((await call('generate',{kind:'weekly',official:true,trigger:'schedule'})).id);
      console.log(`[report] đã lập báo cáo ${ids.join(', ')} lúc ${state.now_hm}`);
      await audit('report_scheduled');
      await sendWithRetry(ids);
    } catch(error) {console.error(`[report] ${error.message}`);}
    finally {running=false;}
  }

  async function file(res,id,format) {
    const record=await call('get',{id},30000);
    const file=format==='pdf'?record.pdf_path:record.docx_path;
    if(!file) throw Object.assign(new Error('Báo cáo chưa có file'),{status:404});
    const body=await readFile(file);
    const name=path.basename(file);
    res.writeHead(200,{'Content-Type':format==='pdf'?'application/pdf'
      :'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
      'Content-Disposition':`attachment; filename="${name.replace(/[^\x20-\x7e]/g,'_')}"; filename*=UTF-8''${encodeURIComponent(name)}`,
      'Cache-Control':'no-store'});
    res.end(body);
  }

  /** ADMIN routes under /api/admin/reports. Returns undefined when the path is not ours. */
  async function route({req,res,url,actor,readBody,json}) {
    const p=url.pathname;
    if(!p.startsWith('/api/admin/reports')) return undefined;
    if(p==='/api/admin/reports' && req.method==='GET') {
      const [records,settings,schedule]=await Promise.all([call('list',{},30000),call('get_settings',{},30000),
        call('schedule_state',{},30000)]);
      return json(res,200,{records,settings,schedule,mail_ready:mailer.reportReady,email_enabled:emailEnabled});
    }
    if(p==='/api/admin/reports/settings' && req.method==='POST') {
      const body=await readBody(req);
      const settings=await call('save_settings',{settings:body.settings||{}},30000)
        .catch(error=>{throw Object.assign(error,{status:400});});
      await audit('report_settings_updated',actor);
      return json(res,200,{settings});
    }
    if(p==='/api/admin/reports/generate' && req.method==='POST') {
      const body=await readBody(req);
      if(!['daily','weekly'].includes(body.kind)) return json(res,400,{error:'Loại báo cáo không hợp lệ'});
      if(body.send && !emailEnabled) throw locked();
      if(body.date!==undefined && !/^\d{4}-\d{2}-\d{2}$/.test(String(body.date))) return json(res,400,{error:'Ngày không hợp lệ'});
      const record=await call('generate',{kind:body.kind,date:body.date,official:!!body.send,
        trigger:body.send?'manual_send':'manual_download',created_by:actor.username});
      await audit(body.send?'report_sent_now':'report_previewed',actor);
      if(!body.send) return json(res,201,{record});
      try {return json(res,201,{record,...await send([record.id])});}
      catch(error) {return json(res,error.status||502,{error:`Đã lập báo cáo nhưng gửi email lỗi: ${error.message}`,record});}
    }
    if(p==='/api/admin/reports/test-email' && req.method==='POST') {
      const body=await readBody(req);
      if(!emailEnabled) throw locked();
      const to=String(body.to||'').trim().toLowerCase();
      if(!/^[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+$/.test(to)) return json(res,400,{error:'Email không hợp lệ'});
      const record=await call('generate',{kind:'daily',official:false,trigger:'test',created_by:actor.username});
      await send([record.id],{test:to});
      await audit('report_test_email',actor);
      return json(res,200,{sent_to:[to],record});
    }
    if(p==='/api/admin/reports/email-preview' && req.method==='GET') {
      const records=await call('list',{limit:1},30000);
      const id=records[0]?.id ?? (await call('generate',{kind:'daily',official:false,trigger:'preview',created_by:actor.username})).id;
      const mail=await call('email',{ids:[id]},30000);
      return json(res,200,{subject:mail.subject,html:mail.html,text:mail.text,to:mail.to,cc:mail.cc,bcc:mail.bcc});
    }
    const resend=p.match(/^\/api\/admin\/reports\/(\d+)\/send$/);
    if(resend && req.method==='POST') {
      if(!emailEnabled) throw locked();
      const record=await call('get',{id:Number(resend[1])},30000);
      if(!record.official) return json(res,400,{error:'Bản xem trước không gửi được; dùng “Gửi email ngay”'});
      const ids=[record.id];
      await audit('report_resent',actor);
      return json(res,200,await send(ids));
    }
    const download=p.match(/^\/api\/admin\/reports\/(\d+)\/file$/);
    if(download && req.method==='GET') {
      const format=url.searchParams.get('format');
      if(!['docx','pdf'].includes(format)) return json(res,400,{error:'Định dạng phải là docx hoặc pdf'});
      return file(res,Number(download[1]),format);
    }
    return json(res,404,{error:'Unknown report route'});
  }

  return {tick,route,send};
}
