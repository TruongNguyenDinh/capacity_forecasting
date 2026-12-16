import React,{useCallback,useEffect,useState} from 'react';
import {api,post} from './api.js';
import {time} from './format.js';

const UNIT_FIELDS=[
  ['ten_don_vi','Tên đơn vị báo cáo'],['ten_co_quan_cap_tren','Cơ quan cấp trên (in đậm ở đầu báo cáo, trên tên đơn vị)'],
  ['ma_so_thue','Mã số thuế'],['dia_chi','Địa chỉ'],['dien_thoai','Điện thoại'],['email_don_vi','Email đơn vị'],
  ['noi_lap','Nơi lập (vd: Cà Mau)'],['ky_hieu_so','Ký hiệu số báo cáo (vd: BC-ĐGVA)'],
];
const SIGNER_FIELDS=[['chuc_danh_nguoi_ky','Chức danh người ký'],['ho_ten_nguoi_ky','Họ tên người ký']];
const LONG_FIELDS=[['kinh_gui','Kính gửi (mỗi đơn vị một dòng)'],['noi_nhan','Nơi nhận (mỗi dòng một mục)'],
  ['loi_cam_ket','Lời cam kết ({ten_don_vi} được thay bằng tên đơn vị)']];
const MAIL_FIELDS=[['sender_name','Tên người gửi'],['email_subject','Tiêu đề email'],['email_greeting','Lời chào'],
  ['email_closing','Lời kết']];
const SUPPORT_FIELDS=[['support_name','Đơn vị hỗ trợ'],['support_phone','Điện thoại'],['support_email','Email'],
  ['support_hours','Giờ làm việc']];
const LISTS=[['recipients','Người nhận (To)'],['cc','CC'],['bcc','BCC']];
const STATUS={sent:['Đã gửi','online'],error:['Lỗi','rejected'],not_sent:['Chưa gửi','locked'],
  pending:['Đang gửi','offline'],preview:['Chỉ tải về','offline']};
const KIND={daily:'Ngày',weekly:'Tuần'};

function today() {
  return new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Ho_Chi_Minh'}).format(new Date());
}
function nextRun(schedule) {
  if(!schedule) return '';
  const ranToday=schedule.last_run_date===schedule.today||schedule.now_hm>=schedule.send_time;
  const day=new Date(`${schedule.today}T00:00:00+07:00`);
  if(ranToday) day.setUTCDate(day.getUTCDate()+1);
  const label=new Intl.DateTimeFormat('vi-VN',{timeZone:'Asia/Ho_Chi_Minh',weekday:'long',day:'2-digit',month:'2-digit',year:'numeric'}).format(day);
  const weekly=new Intl.DateTimeFormat('en-US',{timeZone:'Asia/Ho_Chi_Minh',weekday:'short'}).format(day)==='Mon';
  return `${schedule.send_time} ${label}${weekly?' · báo cáo ngày + báo cáo tuần':' · báo cáo ngày'}`;
}
const period=r=>r.kind==='daily'?r.period_start.split('-').reverse().join('/')+(r.partial?` (tạm tính đến ${time(r.cutoff)})`:'')
  :`${r.period_start.split('-').reverse().join('/')} – ${r.period_end.split('-').reverse().join('/')}`;

export default function ReportAdmin() {
  const [tab,setTab]=useState('report');
  const [data,setData]=useState(null),[form,setForm]=useState(null);
  const [error,setError]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false);
  const [kind,setKind]=useState('daily'),[date,setDate]=useState(today()),[created,setCreated]=useState(null);
  const [preview,setPreview]=useState(null),[testTo,setTestTo]=useState(''),[pending,setPending]=useState(''),[toastId,setToastId]=useState(0);
  const load=useCallback(async(resetForm=false)=>{
    const result=await api('/api/admin/reports');
    setData(result);
    if(resetForm) setForm({...result.settings,...Object.fromEntries(LISTS.map(([key])=>[key,result.settings[key].join('\n')]))});
  },[]);
  useEffect(()=>{load(true).catch(err=>setError(err.message));const timer=setInterval(()=>load().catch(()=>{}),30000);return()=>clearInterval(timer);},[load]);
  const field=(key,label,props={})=><label key={key}>{label}<input value={form[key]??''} onChange={e=>setForm({...form,[key]:e.target.value})} {...props}/></label>;
  const area=(key,label,rows=3)=><label key={key} className="report-wide">{label}<textarea rows={rows} value={form[key]??''} onChange={e=>setForm({...form,[key]:e.target.value})}/></label>;
  // Shown on the full-screen loading layer while the matching request runs.
  const BUSY={schedule:'Đang lưu lịch gửi…',unit:'Đang lưu thông tin đơn vị…',lists:'Đang lưu danh sách người nhận…',
    mail:'Đang lưu mẫu email…',download:'Đang lập báo cáo (.docx và .pdf)…',send:'Đang lập báo cáo và gửi email…',
    preview:'Đang tạo bản xem trước email…',test:'Đang gửi email thử…',resend:'Đang gửi lại báo cáo…'};
  async function run(task,success,key='') {
    setBusy(true);setPending(key);setError('');setNotice('');setToastId(id=>id+1);
    try {const result=await task();if(success)setNotice(typeof success==='function'?success(result):success);await load();return result;}
    catch(err){setError(err.message);await load().catch(()=>{});}
    finally{setBusy(false);setPending('');}
  }
  useEffect(()=>{if(!notice)return;const timer=setTimeout(()=>setNotice(''),5000);return()=>clearTimeout(timer);},[notice]);
  async function save(keys,key) {
    const settings=Object.fromEntries(keys.map(key=>[key,form[key]]));
    const result=await run(()=>post('/api/admin/reports/settings',{settings}),'Đã lưu.',key);
    // Refresh only the saved fields so unsaved edits in other sections are kept.
    if(result) setForm(current=>({...current,...Object.fromEntries(keys.map(key=>[key,
      LISTS.some(([list])=>list===key)?result.settings[key].join('\n'):result.settings[key]]))}));
  }
  async function generate(send) {
    if(send&&!window.confirm(`Lập báo cáo ${kind==='daily'?'ngày':'tuần'} chính thức (cấp số) và gửi email ngay cho danh sách người nhận?`))return;
    const result=await run(()=>post('/api/admin/reports/generate',{kind,send,...(kind==='daily'?{date}:{})}),
      r=>send?`Đã gửi đến ${r.sent_to.join(', ')}.`:'Đã lập bản xem trước.',send?'send':'download');
    if(result) setCreated(result.record);
  }
  if(!data||!form) return <section className="panel admin-section">{error?<div className="notice error">{error}</div>:<p className="muted">Đang tải…</p>}</section>;
  // A button that shows a spinner and a progress label while its own request runs.
  const locked=!data.email_enabled;
  const act=(key,label,busyLabel,onClick,className='primary',type='button',off=false)=><button type={type} className={`${className} report-button`} disabled={busy||off} title={off?'Chức năng gửi email chưa được cấu hình':undefined} aria-busy={pending===key} onClick={onClick}>{pending===key?<><span className="loader"/>{busyLabel}</>:label}</button>;
  const files=r=><span className="admin-actions"><a className="secondary" href={`/api/admin/reports/${r.id}/file?format=docx`}>.docx</a><a className="secondary" href={`/api/admin/reports/${r.id}/file?format=pdf`}>.pdf</a></span>;
  return <>
    <div className="tabs report-subtabs">{[['report','Report','Lịch gửi, xuất báo cáo, thông tin đơn vị'],['email','Email','Người nhận, mẫu email, đội hỗ trợ']].map(([id,label,hint])=>
      <button key={id} className={tab===id?'active':''} onClick={()=>{setTab(id);setError('');setNotice('');}}>{label}<span>{hint}</span></button>)}</div>
    {pending&&<div className="report-overlay" role="alert" aria-live="assertive"><div className="report-overlay-card">
      <span className="report-spinner"/><strong>{BUSY[pending]||BUSY[pending.split('-')[0]]||'Đang xử lý…'}</strong>
      <small>Vui lòng chờ, không đóng trang.</small></div></div>}
    {(error||notice)&&<div key={toastId} className={`report-toast ${error?'error':'success'}`} role="status">
      <span className="report-toast-icon">{error?'!':'✓'}</span>
      <div><strong>{error?'Không thành công':'Thành công'}</strong><p>{error||notice}</p></div>
      <button className="report-toast-close" aria-label="Đóng" onClick={()=>{setError('');setNotice('');}}>×</button></div>}
    {locked&&<div className="notice"><strong>Chức năng gửi email chưa được cấu hình.</strong> Gửi tự động, Gửi email ngay, Gửi lại và Gửi thử đang bị khóa. Vẫn lập và tải báo cáo (bản xem trước) được bình thường.</div>}
    {!locked&&!data.mail_ready&&<div className="notice">Máy chủ chưa cấu hình SMTP (SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS), nên báo cáo vẫn được lập và lưu nhưng chưa gửi được email.</div>}
    {tab==='report'?<>
      <section className="panel admin-section"><div className="eyebrow">LỊCH GỬI</div><h2>Gửi tự động hằng ngày</h2>
        <p>Mỗi ngày gửi báo cáo ngày của hôm trước. Thứ Hai gửi kèm báo cáo tuần (dự báo thứ Hai – Chủ nhật).</p>
        <div className="report-form">
          <label className="report-check"><input type="checkbox" disabled={locked} checked={!locked&&!!form.enabled} onChange={e=>setForm({...form,enabled:e.target.checked})}/>Bật gửi tự động{locked&&' (chưa cấu hình)'}</label>
          {field('send_time','Giờ gửi (giờ Việt Nam)',{type:'time',required:true})}
          {act('schedule','Lưu lịch gửi','Đang lưu…',()=>save(['enabled','send_time'],'schedule'),'primary','button',locked)}
        </div>
        <p className="muted">{locked?'Chức năng gửi email chưa được cấu hình — gửi tự động đang khóa.':data.settings.enabled?`Lần gửi kế tiếp: ${nextRun(data.schedule)}`:'Đang tắt gửi tự động.'}</p>
      </section>
      <section className="panel admin-section"><div className="eyebrow">XUẤT NGAY</div><h2>Lập báo cáo theo yêu cầu</h2>
        <p>Ngày chưa kết thúc thì số liệu chốt đến thời điểm bấm. “Tải về” chỉ lập bản xem trước, không cấp số. “Gửi email ngay” cấp số chính thức và gửi cho danh sách người nhận.</p>
        <div className="report-form">
          <label>Loại báo cáo<select value={kind} onChange={e=>setKind(e.target.value)}><option value="daily">Báo cáo ngày</option><option value="weekly">Báo cáo tuần này (thứ Hai – Chủ nhật)</option></select></label>
          {kind==='daily'&&<label>Ngày báo cáo<input type="date" value={date} max={today()} onChange={e=>setDate(e.target.value)}/></label>}
          {act('download','Tải về (xem trước)','Đang lập báo cáo…',()=>generate(false),'secondary')}
          {act('send','Gửi email ngay','Đang lập và gửi…',()=>generate(true),'primary','button',locked)}
        </div>
        {created&&<div className="admin-queue-row"><div><strong>{KIND[created.kind]} · {period(created)}</strong><small>{created.number?`Số ${String(created.number).padStart(3,'0')}`:'Bản xem trước'}</small></div>{files(created)}</div>}
      </section>
      <section className="panel admin-section"><div className="eyebrow">THÔNG TIN ĐƠN VỊ</div><h2>Thông tin in trên báo cáo</h2>
        <p>Ô để trống được in là “…”. Dùng chung cho báo cáo ngày và báo cáo tuần.</p>
        <div className="report-grid">{UNIT_FIELDS.map(([key,label])=>field(key,label,{maxLength:300}))}{LONG_FIELDS.map(([key,label])=>area(key,label))}</div>
        <h3>Người ký</h3>
        <div className="report-grid">{SIGNER_FIELDS.map(([key,label])=>field(key,label,{maxLength:200}))}</div>
        <p className="muted">Chưa dùng chữ ký số: ô chữ ký ghi “Văn bản được lập tự động từ hệ thống”. Chữ ký số từ xa sẽ được nối khi nhà máy chọn nhà cung cấp.</p>
        {act('unit','Lưu thông tin','Đang lưu…',()=>save([...UNIT_FIELDS,...SIGNER_FIELDS,...LONG_FIELDS].map(([key])=>key),'unit'))}
      </section>
      <section className="panel admin-section"><div className="eyebrow">LỊCH SỬ</div><h2>Báo cáo đã lập</h2>
        <div className="admin-table-wrap"><table className="admin-table"><thead><tr><th>Số</th><th>Loại</th><th>Kỳ báo cáo</th><th>Lập lúc</th><th>Nguồn</th><th>Trạng thái</th><th>File</th><th></th></tr></thead>
          <tbody>{data.records.map(r=><tr key={r.id}>
            <td>{r.number?String(r.number).padStart(3,'0'):'–'}</td><td>{KIND[r.kind]}</td><td>{period(r)}</td><td>{time(r.created_at,true)}</td>
            <td>{({schedule:'Tự động',manual_send:'Gửi ngay',manual_download:'Tải về',test:'Gửi thử',preview:'Xem trước'})[r.trigger]||r.trigger}{r.created_by?` · ${r.created_by}`:''}</td>
            <td><span className={`status-pill ${(STATUS[r.status]||[])[1]||''}`} title={r.error||''}>{(STATUS[r.status]||[r.status])[0]}{r.sent_at?` · ${time(r.sent_at,true)}`:''}</span>{r.error&&<small className="report-error">{r.error}</small>}</td>
            <td>{files(r)}</td>
            <td>{!!r.official&&act(`resend-${r.id}`,'Gửi lại','Đang gửi…',()=>window.confirm('Gửi lại báo cáo này cho danh sách người nhận?')&&run(()=>post(`/api/admin/reports/${r.id}/send`),'Đã gửi lại.',`resend-${r.id}`),'text-button','button',locked)}</td>
          </tr>)}{!data.records.length&&<tr><td colSpan="8" className="muted">Chưa có báo cáo.</td></tr>}</tbody></table></div>
      </section>
    </>:<>
      <section className="panel admin-section"><div className="eyebrow">NGƯỜI NHẬN</div><h2>Danh sách email</h2>
        <p>Mỗi dòng một địa chỉ (có thể ngăn cách bằng dấu phẩy). Mọi người nhận trong To và CC thấy nhau; BCC thì không.</p>
        <div className="report-grid three">{LISTS.map(([key,label])=>area(key,label,5))}</div>
        {act('lists','Lưu danh sách','Đang lưu…',()=>save(LISTS.map(([key])=>key),'lists'))}
      </section>
      <section className="panel admin-section"><div className="eyebrow">MẪU EMAIL</div><h2>Nội dung email</h2>
        <p>Trong tiêu đề, {'{loai_bao_cao}'}, {'{ky_bao_cao}'} và {'{ten_don_vi}'} được hệ thống tự điền. Thân email luôn có dòng “Đây là email tự động…”, phần tóm tắt số liệu và thông tin hỗ trợ.</p>
        <div className="report-grid">{MAIL_FIELDS.map(([key,label])=>key==='email_closing'?area(key,label,2):field(key,label,{maxLength:500}))}</div>
        <h3>Đội hỗ trợ kỹ thuật</h3>
        <div className="report-grid">{SUPPORT_FIELDS.map(([key,label])=>field(key,label,{maxLength:200}))}</div>
        <div className="admin-actions">{act('mail','Lưu mẫu email','Đang lưu…',()=>save([...MAIL_FIELDS,...SUPPORT_FIELDS].map(([key])=>key),'mail'))}
          {act('preview','Xem trước email','Đang tạo bản xem trước…',()=>run(async()=>setPreview(await api('/api/admin/reports/email-preview')),'','preview'),'secondary')}</div>
        {preview&&<div className="report-preview"><div><small>Tiêu đề</small><strong>{preview.subject}</strong></div><iframe title="Xem trước email" sandbox="" srcDoc={preview.html}/></div>}
      </section>
      <section className="panel admin-section"><div className="eyebrow">GỬI THỬ</div><h2>Gửi email thử</h2>
        <p>Gửi một email thử (bản xem trước báo cáo ngày hôm qua) đến một địa chỉ, không gửi cho danh sách người nhận.</p>
        <form className="report-form" onSubmit={e=>{e.preventDefault();run(()=>post('/api/admin/reports/test-email',{to:testTo}),`Đã gửi thử đến ${testTo}.`,'test');}}>
          <label>Email nhận thử<input type="email" required value={testTo} onChange={e=>setTestTo(e.target.value)}/></label>
          {act('test','Gửi thử','Đang gửi thử…',undefined,'primary','submit',locked)}
        </form>
      </section>
    </>}
  </>;
}
