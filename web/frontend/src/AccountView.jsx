import React,{useCallback,useEffect,useState} from 'react';
import {api,post} from './api.js';
import {time} from './format.js';

export default function AccountView({user,onUserChanged}) {
  const [current,setCurrent]=useState(''),[next,setNext]=useState(''),[confirm,setConfirm]=useState('');
  const [requests,setRequests]=useState([]),[tokens,setTokens]=useState([]),[tokenSecret,setTokenSecret]=useState('');
  const [tokenName,setTokenName]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('');
  const refresh=useCallback(async()=>{
    const [requestData,tokenData]=await Promise.all([api('/api/account/token-requests'),api('/api/account/tokens')]);
    setRequests(requestData);setTokens(tokenData);
  },[]);
  useEffect(()=>{if(!user.must_change_password) refresh().catch(err=>setError(err.message));},[refresh,user.must_change_password]);
  async function changePassword(event) {
    event.preventDefault();setError('');setNotice('');
    if(next!==confirm){setError('Hai mật khẩu mới không khớp.');return;}
    setBusy(true);
    try {await post('/api/auth/change-password',{current_password:current,new_password:next});setCurrent('');setNext('');setConfirm('');setNotice('Đã cập nhật mật khẩu.');onUserChanged({...user,must_change_password:false});}
    catch(err){setError(err.message);}finally{setBusy(false);}
  }
  async function requestToken(event) {
    event.preventDefault();setError('');setNotice('');setBusy(true);
    try {await post('/api/account/token-requests',{name:tokenName});setTokenName('');setNotice('Đã gửi yêu cầu token tới ADMIN.');await refresh();}
    catch(err){setError(err.message);}finally{setBusy(false);}
  }
  async function claimToken(id) {
    setError('');setNotice('');setBusy(true);
    try {const result=await post(`/api/account/token-requests/${id}/claim`);setTokenSecret(result.token);setNotice('Sao chép token ngay. Chuỗi bí mật sẽ không thể xem lại.');await refresh();}
    catch(err){setError(err.message);}finally{setBusy(false);}
  }
  async function revokeToken(hash) {
    if(!window.confirm('Thu hồi token này? Các ứng dụng đang dùng token sẽ mất quyền gọi API.'))return;
    try {await post(`/api/account/tokens/${hash}/revoke`);setNotice('Đã thu hồi token.');await refresh();}
    catch(err){setError(err.message);}
  }
  return <main className="account-page"><div className="heading"><div><div className="eyebrow">TÀI KHOẢN</div><h1>{user.must_change_password?'Đổi mật khẩu tạm':'Thông tin và quyền API'}</h1><p>{user.username} · {user.role} · {user.email}</p></div></div>
    {error&&<div className="notice error">{error}</div>}{notice&&<div className="notice success">{notice}</div>}
    <section className="panel account-card"><div className="eyebrow">MẬT KHẨU</div><h2>{user.must_change_password?'Cần đổi mật khẩu trước khi sử dụng hệ thống':'Đổi mật khẩu'}</h2>
      <form className="account-form" onSubmit={changePassword}>
        {!user.must_change_password&&<label>Mật khẩu hiện tại<input type="password" autoComplete="current-password" value={current} onChange={e=>setCurrent(e.target.value)} required/></label>}
        <label>Mật khẩu mới<input type="password" minLength={6} maxLength={256} autoComplete="new-password" value={next} onChange={e=>setNext(e.target.value.replace(/[^\p{L}\p{N}@]/gu,''))} required/><small>Ít nhất 6 ký tự; chỉ gồm chữ, số và @.</small></label>
        <label>Nhập lại mật khẩu<input type="password" minLength={6} maxLength={256} autoComplete="new-password" value={confirm} onChange={e=>setConfirm(e.target.value.replace(/[^\p{L}\p{N}@]/gu,''))} required/></label>
        <button className="primary" disabled={busy}>Cập nhật mật khẩu</button>
      </form>
    </section>
    {!user.must_change_password&&<section className="panel account-card"><div className="eyebrow">API TOKEN</div><h2>Yêu cầu quyền đọc dữ liệu API</h2><p>Token được duyệt có thể đọc log 24 giờ gần nhất và snapshot realtime.</p>
      <form className="token-request-form" onSubmit={requestToken}><label>Tên token<input value={tokenName} onChange={e=>setTokenName(e.target.value)} placeholder="Ví dụ: hệ thống báo cáo" minLength={2} maxLength={60} required/></label><button className="primary" disabled={busy}>Gửi yêu cầu</button></form>
      {requests.map(item=><div className="account-row" key={item.id}><div><strong>{item.name}</strong><small>log:read · {time(item.requested_at,true)}</small></div><span className={`status-pill ${item.status.toLowerCase()}`}>{({PENDING:'Chờ duyệt',APPROVED:'Đã duyệt',REJECTED:'Từ chối',CLAIMED:'Đã nhận'})[item.status]||item.status}</span>{item.status==='APPROVED'&&<button className="secondary" disabled={busy} onClick={()=>claimToken(item.id)}>Nhận token</button>}</div>)}
      {tokenSecret&&<div className="secret-token"><strong>Token chỉ hiện lần này</strong><code>{tokenSecret}</code><button className="secondary" onClick={()=>navigator.clipboard?.writeText(tokenSecret)}>Sao chép</button></div>}
      {tokens.length>0&&<div className="account-token-list"><h3>Token đã cấp</h3>{tokens.map(token=><div className="account-row" key={token.token_hash}><div><strong>{token.name}</strong><small>log:read · tạo {time(token.created_at,true)} · dùng gần nhất {time(token.last_used_at,true)||'chưa dùng'}</small></div><span className={`status-pill ${token.revoked_at?'rejected':'claimed'}`}>{token.revoked_at?'Đã thu hồi':'Đang hoạt động'}</span>{!token.revoked_at&&<button className="secondary danger-button" onClick={()=>revokeToken(token.token_hash)}>Thu hồi</button>}</div>)}</div>}
    </section>}
  </main>;
}
