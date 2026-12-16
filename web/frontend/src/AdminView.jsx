import React,{useCallback,useEffect,useState} from 'react';
import {api,post} from './api.js';
import {time} from './format.js';
import ReportAdmin from './ReportAdmin.jsx';
import DeveloperLog from './DeveloperLog.jsx';

export default function AdminView() {
  const [section,setSection]=useState(window.location.pathname.startsWith('/admin/report')?'report':
    window.location.pathname.startsWith('/admin/devlog')?'devlog':'accounts');
  const [users,setUsers]=useState([]),[resets,setResets]=useState([]),[requests,setRequests]=useState([]),[tokens,setTokens]=useState([]),[audit,setAudit]=useState([]);
  const [expanded,setExpanded]=useState(null),[username,setUsername]=useState(''),[email,setEmail]=useState('');
  const [initial,setInitial]=useState(null),[error,setError]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false);
  const refresh=useCallback(async()=>{
    const [u,r,q,t,a]=await Promise.all([
      api('/api/admin/users'),api('/api/admin/password-reset-requests'),api('/api/admin/api-token-requests'),api('/api/admin/api-tokens'),api('/api/admin/audit'),
    ]);
    setUsers(u);setResets(r);setRequests(q);setTokens(t);setAudit(a);
  },[]);
  useEffect(()=>{refresh().catch(err=>setError(err.message));const timer=setInterval(()=>refresh().catch(err=>setError(err.message)),30000);return()=>clearInterval(timer);},[refresh]);
  async function createUser(event) {
    event.preventDefault();setError('');setNotice('');setBusy(true);
    try {const result=await post('/api/admin/users',{username,email});setInitial(result);setUsername('');setEmail('');setNotice('Đã tạo tài khoản. Mật khẩu mặc định là 123456; user phải đổi ở lần đăng nhập đầu tiên.');await refresh();}
    catch(err){setError(err.message);}finally{setBusy(false);}
  }
  async function act(path,body={},confirmText='') {
    if(confirmText&&!window.confirm(confirmText))return;
    setBusy(true);setError('');setNotice('');
    try {await post(path,body);setNotice('Đã cập nhật.');await refresh();}
    catch(err){setError(err.message);}finally{setBusy(false);}
  }
  const activeAdmins=users.filter(user=>user.role==='ADMIN'&&!user.locked_at&&!user.deleted_at).length;
  const showSection=next=>{setSection(next);window.history.replaceState({},'',{report:'/admin/report',devlog:'/admin/devlog'}[next]||'/admin/users');};
  return <main className="admin-page"><div className="heading"><div><div className="eyebrow">QUẢN TRỊ HỆ THỐNG · CHỈ ADMIN</div>{section==='report'?<><h1>Báo cáo tự động</h1><p>Báo cáo ngày, báo cáo tuần và email gửi tự động.</p></>:section==='devlog'?<><h1>Developer log</h1><p>Nhật ký của nhà phát triển: các bản thử nghiệm đang chạy song song và độ chính xác của chúng.</p></>:<><h1>Tài khoản và quyền API</h1><p>Tạo user, quản lý truy cập, yêu cầu đặt lại mật khẩu và API token.</p></>}</div>{section==='accounts'&&<span className="admin-count">{users.length} tài khoản</span>}</div>
    <div className="tabs admin-tabs">{[['accounts','Tài khoản','Người dùng, mật khẩu, API token'],['report','Report','Báo cáo và email gửi tự động'],['devlog','Developer log','Bản thử nghiệm, sai số, đánh giá']].map(([id,label,hint])=>
      <button key={id} className={section===id?'active':''} onClick={()=>showSection(id)}>{label}<span>{hint}</span></button>)}</div>
    {section==='report'?<ReportAdmin/>:section==='devlog'?<DeveloperLog/>:<>
    {error&&<div className="notice error">{error}</div>}{notice&&<div className="notice success">{notice}</div>}
    <section className="panel admin-section"><div className="section-top"><div><div className="eyebrow">TÀI KHOẢN</div><h2>Người dùng</h2></div></div>
      <form className="admin-create-form" onSubmit={createUser}><label>Tên đăng nhập<input value={username} onChange={e=>setUsername(e.target.value)} pattern="[A-Za-z0-9_.-]{3,40}" required/></label><label>Gmail đã xác nhận<input type="email" value={email} onChange={e=>setEmail(e.target.value)} required/></label><button className="primary" disabled={busy}>+ Tạo tài khoản</button></form>
      {initial&&<div className="initial-password"><strong>Mật khẩu mặc định</strong><span>{initial.username} · {initial.email}</span><code>{initial.initial_password}</code><button className="secondary" onClick={()=>navigator.clipboard?.writeText(initial.initial_password)}>Sao chép</button><small>User phải đổi mật khẩu ngay lần đăng nhập đầu.</small></div>}
      <div className="admin-table-wrap"><table className="admin-table"><thead><tr><th>Tên đăng nhập</th><th>Email</th><th>Vai trò</th><th>Trạng thái</th><th>Hoạt động gần nhất</th><th></th></tr></thead><tbody>{users.map(user=><React.Fragment key={user.id}>
        <tr><td><strong>{user.username}</strong></td><td>{user.email}</td><td>{user.role}</td><td><span className={`status-pill ${user.deleted_at?'rejected':user.locked_at?'locked':user.online?'online':'offline'}`}>{user.deleted_at?'Đã xóa':user.locked_at?'Đã khóa':user.online?`Online · ${time(user.last_seen_at,true)}`:'Offline'}</span></td><td>{user.online?'Đang hoạt động':user.last_logout_at?`Offline · ${time(user.last_logout_at,true)}`:user.last_seen_at?`Hoạt động cuối · ${time(user.last_seen_at,true)}`:'Chưa đăng nhập'}</td><td><button className="text-button" onClick={()=>setExpanded(expanded===user.id?null:user.id)}>Quản lý</button></td></tr>
        {expanded===user.id&&<tr className="user-detail-row"><td colSpan="6"><div className="user-detail"><div><small>Đăng nhập gần nhất</small><strong>{time(user.last_seen_at,true)}</strong></div><div><small>Đăng xuất</small><strong>{time(user.last_logout_at,true)}</strong></div>{!user.deleted_at&&<div className="admin-actions">{user.locked_at?<button className="secondary" disabled={busy} onClick={()=>act(`/api/admin/users/${user.id}/unlock`)}>Mở khóa</button>:<button className="secondary" disabled={busy||(user.role==='ADMIN'&&activeAdmins<=1)} onClick={()=>act(`/api/admin/users/${user.id}/lock`,{},`Khóa tài khoản ${user.username}?`)}>Khóa tài khoản</button>}<button className="secondary danger-button" disabled={busy||(user.role==='ADMIN'&&activeAdmins<=1)} onClick={()=>act(`/api/admin/users/${user.id}/delete`,{},`Vô hiệu hóa và thu hồi toàn bộ phiên/token của ${user.username}?`)}>Xóa tài khoản</button></div>}</div></td></tr>}
      </React.Fragment>)}</tbody></table></div>
    </section>
    <section className="panel admin-section"><div className="eyebrow">KHÔI PHỤC MẬT KHẨU</div><h2>Yêu cầu chờ duyệt <span className="count-badge">{resets.length}</span></h2>
      {!resets.length?<p className="muted">Không có yêu cầu đang chờ.</p>:resets.map(row=><div className="admin-queue-row" key={row.id}><div><strong>{row.username}</strong><small>{row.email} · gửi lúc {time(row.requested_at,true)}</small></div><div className="admin-actions"><button className="primary" disabled={busy} onClick={()=>act(`/api/admin/password-reset-requests/${row.id}/approve`)}>Duyệt và gửi link</button><button className="secondary danger-button" disabled={busy} onClick={()=>act(`/api/admin/password-reset-requests/${row.id}/reject`)}>Từ chối</button></div></div>)}
    </section>
    <section className="panel admin-section"><div className="eyebrow">API TOKEN</div><h2>Yêu cầu quyền đọc Log API <span className="count-badge">{requests.filter(r=>r.status==='PENDING').length}</span></h2>
      {requests.map(row=><div className="admin-queue-row" key={row.id}><div><strong>{row.username} · {row.name}</strong><small>{row.scope} · gửi lúc {time(row.requested_at,true)} · {row.status}</small></div>{row.status==='PENDING'&&<div className="admin-actions"><button className="primary" disabled={busy} onClick={()=>act(`/api/admin/api-token-requests/${row.id}/approve`)}>Duyệt</button><button className="secondary danger-button" disabled={busy} onClick={()=>act(`/api/admin/api-token-requests/${row.id}/reject`)}>Từ chối</button></div>}</div>)}
      <h3>Token đã cấp · ADMIN không xem được chuỗi bí mật</h3>
      {tokens.map(token=><div className="admin-queue-row" key={token.token_hash}><div><strong>{token.username} · {token.name}</strong><small>{token.scope} · tạo {time(token.created_at,true)} · dùng gần nhất {time(token.last_used_at,true)||'chưa dùng'} · {token.revoked_at?'đã thu hồi':'đang hoạt động'}</small></div>{!token.revoked_at&&<button className="secondary danger-button" disabled={busy} onClick={()=>act(`/api/admin/api-tokens/${token.token_hash}/revoke`,{},'Thu hồi token này ngay?')}>Thu hồi</button>}</div>)}
    </section>
    <section className="panel admin-section"><div className="eyebrow">AUDIT LOG</div><h2>Hoạt động gần đây</h2><div className="audit-list">{audit.slice(0,30).map(row=><div className="audit-row" key={row.id}><span>{time(row.created_at,true)}</span><strong>{row.action}</strong><span>{row.actor||'Hệ thống'}{row.subject?` → ${row.subject}`:''}</span></div>)}</div></section>
    </>}
  </main>;
}
