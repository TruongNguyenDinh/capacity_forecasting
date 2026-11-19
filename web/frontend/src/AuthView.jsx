import React,{useState} from 'react';
import {post} from './api.js';

export default function AuthView({onAuthenticated,onCancel}) {
  const resetToken=new URLSearchParams(window.location.hash.slice(1)).get('token');
  const [mode,setMode]=useState(resetToken?'complete':'login');
  const [username,setUsername]=useState(''),[email,setEmail]=useState('');
  const [password,setPassword]=useState(''),[newPassword,setNewPassword]=useState(''),[confirm,setConfirm]=useState('');
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[message,setMessage]=useState('');
  async function submit(event) {
    event.preventDefault();setBusy(true);setError('');setMessage('');
    try {
      if(mode==='login') {
        const result=await post('/api/auth/login',{username,password});
        onAuthenticated(result.user);
      } else if(mode==='request') {
        const result=await post('/api/auth/password-reset-requests',{username,email});
        setMessage(result.message);
      } else {
        if(newPassword!==confirm) throw new Error('Hai mật khẩu không khớp.');
        await post('/api/auth/password-reset/complete',{token:resetToken,new_password:newPassword});
        setMessage('Đã đổi mật khẩu. Bạn có thể đăng nhập bằng mật khẩu mới.');
        window.history.replaceState({},'', '/');setMode('login');
      }
    } catch(err){setError(err.message);}
    finally{setBusy(false);}
  }
  const title=mode==='login'?'Đăng nhập':mode==='request'?'Xin cấp lại mật khẩu':'Đặt mật khẩu mới';
  return <div className="auth-shell"><header className="auth-brand"><span className="brand-mark">↗</span><div>WIND FARM<small>CAPACITY FORECAST</small></div></header>
    <section className="panel auth-card"><div className="eyebrow">KHU VỰC NGƯỜI DÙNG</div><h1>{title}</h1>
      <p>{mode==='request'?'Nhập username và Gmail đã đăng ký. Yêu cầu sẽ được ADMIN xem xét.':mode==='complete'?'Liên kết chỉ sử dụng một lần và hết hạn sau 30 phút.':'Đăng nhập bằng tài khoản do ADMIN cấp.'}</p>
      <form onSubmit={submit}>
        {mode!=='complete'&&<label>Tên đăng nhập<input autoComplete="username" value={username} onChange={e=>setUsername(e.target.value)} required/></label>}
        {mode==='login'&&<label>Mật khẩu<input type="password" autoComplete="current-password" value={password} onChange={e=>setPassword(e.target.value)} required/></label>}
        {mode==='request'&&<label>Gmail đã đăng ký<input type="email" autoComplete="email" value={email} onChange={e=>setEmail(e.target.value)} placeholder="ten@gmail.com" required/></label>}
        {mode==='complete'&&<><label>Mật khẩu mới<input type="password" autoComplete="new-password" minLength={6} maxLength={256} value={newPassword} onChange={e=>setNewPassword(e.target.value.replace(/[^\p{L}\p{N}@]/gu,''))} required/><small>Ít nhất 6 ký tự; chỉ gồm chữ, số và @.</small></label><label>Nhập lại mật khẩu mới<input type="password" autoComplete="new-password" minLength={6} maxLength={256} value={confirm} onChange={e=>setConfirm(e.target.value.replace(/[^\p{L}\p{N}@]/gu,''))} required/></label></>}
        {error&&<div className="notice error">{error}</div>}{message&&<div className="notice success">{message}</div>}
        <button className="primary auth-submit" disabled={busy}>{busy?'Đang xử lý…':mode==='login'?'Đăng nhập':mode==='request'?'Gửi yêu cầu':'Đặt mật khẩu mới'}</button>
      </form>
      {mode==='login'&&<button className="text-button" onClick={()=>{setMode('request');setError('');setMessage('');}}>Quên mật khẩu?</button>}
      {mode!=='login'&&<button className="text-button" onClick={()=>{window.history.replaceState({},'','/');setMode('login');setError('');setMessage('');}}>Quay lại đăng nhập</button>}
      {mode==='login'&&onCancel&&<button className="text-button" type="button" onClick={onCancel}>Quay lại xem dữ liệu</button>}
      <small className="auth-no-register">Không có chức năng đăng ký. Liên hệ ADMIN để được cấp tài khoản.</small>
    </section>
  </div>;
}
