import React, {useEffect, useMemo, useState} from 'react';
import PowerChart from './PowerChart.jsx';
import TurbineChart from './TurbineChart.jsx';
import LogView from './LogView.jsx';
import TableView from './TableView.jsx';
import AuthView from './AuthView.jsx';
import AccountView from './AccountView.jsx';
import AdminView from './AdminView.jsx';
import {api,post} from './api.js';
import {number,power,time,date,localInput,signed,summarize} from './format.js';

// Shown when the farm's ~80% 1h band reaches >= 10 MW from current output.
// It is a risk signal, so the text states how often it was right in validation.
function RampNotice({risk}) {
  const mw=value=>number(value/1000,1);
  const up=risk.direction==='up';
  return <div className="notice ramp" role="status">
    <strong>Nguy cơ biến động lớn trong 1 giờ tới:</strong> công suất nhà máy có thể {up?`tăng lên khoảng ${mw(risk.high_kw)} MW`:`giảm xuống khoảng ${mw(risk.low_kw)} MW`} (hiện tại {mw(risk.now_kw)} MW; khoảng dự báo ~80%: {mw(risk.low_kw)}–{mw(risk.high_kw)} MW).
    <small>Trên dữ liệu kiểm định, khi cảnh báo xuất hiện thì khoảng {Math.round(risk.holdout_precision*100)}% số lần công suất thực sự thay đổi ≥ {mw(risk.event_kw)} MW trong 1 giờ; cảnh báo bắt được khoảng {Math.round(risk.holdout_recall*100)}% các biến động như vậy.</small>
  </div>;
}

function pageFromPath() {
  const path=window.location.pathname;
  return path.startsWith('/admin')?'admin':path.startsWith('/account')?'account':path==='/log'?'log':path==='/table'?'table':'dashboard';
}

function calendarWeeklyRange(dailyOrigin, span) {
  if(!dailyOrigin)return {};
  const dayMs=86400000;
  const originMs=Date.parse(dailyOrigin);
  if(!Number.isFinite(originMs))return {};
  const localDay=new Date(originMs+7*3600000).getUTCDay();
  const monday=originMs-((localDay+6)%7)*dayMs;
  return {start:new Date(monday-7*dayMs).toISOString(),
    end:new Date(monday+(span-1)*7*dayMs-1).toISOString()};
}

function previousCalendarWeek(dailyOrigin) {
  const range=calendarWeeklyRange(dailyOrigin,2);
  if(!range.start)return {};
  return {start:range.start,end:new Date(Date.parse(range.start)+7*86400000-1).toISOString()};
}

function summarizeWeeklyComparison(turbines) {
  if(!turbines)return null;
  const series=Array.from({length:16},(_,index)=>turbines[String(index+1)] || []);
  const dates=new Set(series.flatMap(points=>points.map(point=>point.timestamp)));
  const paired=[...dates].sort().filter(timestamp=>series.every(points=>points.some(point=>
    point.timestamp===timestamp && Number.isFinite(point.actual) && Number.isFinite(point.predicted))));
  if(!paired.length)return {days:0,actual:null,matched:null,replay:false,byTurbine:{}};
  const byTurbine={};
  for(let index=0;index<16;index++){
    const points=series[index].filter(point=>paired.includes(point.timestamp));
    byTurbine[index+1]={actual:points.reduce((sum,point)=>sum+point.actual,0)/paired.length,
      matched:points.reduce((sum,point)=>sum+point.predicted,0)/paired.length};
  }
  return {days:paired.length,actual:Object.values(byTurbine).reduce((sum,row)=>sum+row.actual,0),
    matched:Object.values(byTurbine).reduce((sum,row)=>sum+row.matched,0),
    replay:series.some(points=>points.some(point=>paired.includes(point.timestamp)&&point.kind==='replay')),
    byTurbine};
}

function Donut({actual, predicted, replay, origin, horizon, weeklyDays, weeklyStart, weeklyEnd}) {
  const valid=actual!=null && predicted!=null && actual>=0 && predicted>=0;
  const total=valid?actual+predicted:0;
  const delta=total>0?(predicted-actual)/total*100:null;
  const share=total>0?actual/total*100:0;
  const tone=delta>0?'positive':delta<0?'negative':'neutral';
  return <div className="comparison panel">
    <div className="eyebrow">{horizon==='1w'?'SO SÁNH TRUNG BÌNH TUẦN':horizon==='1d'?'SO SÁNH CÔNG SUẤT TRUNG BÌNH NGÀY':'SO SÁNH CÙNG THỜI ĐIỂM'} <span>{horizon==='1w'?`${date(weeklyStart)}–${date(weeklyEnd)} · ${weeklyDays||0} ngày đối chiếu`:horizon==='1d'?date(origin,true):time(origin)}</span></div>
    <div className="comparison-body">
      <div className={`donut ${tone}`} style={{background:total>0?`conic-gradient(#2475d0 0% ${share}%, #ed9136 ${share}% 100%)`:'#e5eaf0'}}
        role="img" aria-label={`Thực tế ${power(actual)}, dự báo ${power(predicted)}, chênh lệch ${signed(delta,2)} phần trăm`}>
        <div><strong>{delta==null?'—':`${signed(delta,2)}%`}</strong><small>Chênh lệch / tổng</small>
          <small>{valid?`${signed(predicted-actual)} kW`:'Chờ dự báo'}</small></div>
      </div>
      <div className="comparison-legend"><p><i className="dot blue"/>{horizon==='1d'?'Thực tế TB ngày':'Thực tế'}<strong>{power(actual)}</strong><small>{total>0?`${number(share,2)}%`:'—'}</small></p>
        <p><i className="dot orange"/>{horizon==='1d'?'Dự báo TB ngày':'Dự báo'} {replay?'hồi cứu':''}<strong>{power(predicted)}</strong><small>{total>0?`${number(100-share,2)}%`:'—'}</small></p></div>
    </div>
  </div>;
}

export default function App() {
  const [page,setPage]=useState(pageFromPath);
  const [authUser,setAuthUser]=useState(undefined),[loginOpen,setLoginOpen]=useState(()=>window.location.pathname==='/login'||new URLSearchParams(window.location.search).has('reset'));
  const [message,setMessage]=useState(null),[connected,setConnected]=useState(false);
  const [horizon,setHorizon]=useState('10m'),[turbine,setTurbine]=useState(0);
  const [mode,setMode]=useState('live'),[duration,setDuration]=useState(2);
  const [dailySpan,setDailySpan]=useState('week');
  const [weeklySpan,setWeeklySpan]=useState(2);
  const [from,setFrom]=useState(''),[to,setTo]=useState('');
  const [history,setHistory]=useState(null),[historyError,setHistoryError]=useState('');
  const [loading,setLoading]=useState(false),[clock,setClock]=useState(Date.now());
  const [cardHistory,setCardHistory]=useState(null),[cardError,setCardError]=useState('');
  const [weeklyHistory,setWeeklyHistory]=useState(null),[weeklyError,setWeeklyError]=useState('');
  useEffect(()=>{
    api('/api/auth/me').then(({user})=>setAuthUser(user)).catch(()=>setAuthUser(null));
  },[]);
  useEffect(()=>{
    if(!authUser||authUser.must_change_password)return;
    const timer=setInterval(()=>api('/api/auth/me').then(({user})=>setAuthUser(user)).catch(()=>setAuthUser(null)),30000);
    return()=>clearInterval(timer);
  },[authUser?.id,authUser?.must_change_password]);
  useEffect(()=>{
    const onPop=()=>setPage(pageFromPath());
    window.addEventListener('popstate',onPop);return()=>window.removeEventListener('popstate',onPop);
  },[]);
  useEffect(()=>{
    if(authUser && authUser.role!=='ADMIN'&&page==='admin'){
      setPage('dashboard');window.history.replaceState({},'','/');
    }
  },[authUser?.role,page]);
  useEffect(()=>{
    if(authUser===null&&(page==='admin'||page==='account'))setLoginOpen(true);
  },[authUser,page]);
  useEffect(()=>{
    const events=new EventSource('/api/events');
    events.addEventListener('snapshot',event=>{setMessage(JSON.parse(event.data));setConnected(true);});
    events.onerror=()=>setConnected(false);
    const timer=setInterval(()=>setClock(Date.now()),15000);
    return ()=>{events.close();clearInterval(timer);};
  },[]);
  const snapshot=message?.snapshot;
  const model=snapshot?.horizons?.find(h=>h.id===horizon);
  const active=horizon==='10m'?!!model?.active && (snapshot?.status?.inference_status==='ready' || (snapshot?.status?.inference_status==='stale' && (snapshot?.status?.available_points||0)>=144)):horizon==='1h'?!!model?.active && snapshot?.status?.tft_1h_status==='ready':horizon==='1d'?!!model?.active && snapshot?.status?.tft_1d_status==='ready':horizon==='1w'?!!model?.active && snapshot?.status?.tft_1w_status==='ready':false;
  const dailyHorizon=['1d','1w'].includes(horizon);
  const origin=snapshot?.origin;
  const range=useMemo(()=>{
    if(mode==='history') return {start:from?`${from}:00+07:00`:null,end:to?`${to}:00+07:00`:null};
    if(!origin) return {};
    if(horizon==='1d') {
      const target=snapshot?.targets?.['1d'];
      return target ? {start:new Date(Date.parse(target)-(dailySpan==='three'?3:7)*86400000).toISOString(),end:target} : {};
    }
    if(horizon==='1w') {
      return calendarWeeklyRange(snapshot?.daily_origin,weeklySpan);
    }
    const back=horizon==='1h'?Math.max(duration,1):duration;
    const ahead=active?(horizon==='1h'?3600000:600000):0;
    return {start:new Date(Date.parse(origin)-back*3600000).toISOString(),
      end:new Date(Date.parse(origin)+ahead).toISOString()};
  },[mode,from,to,origin,duration,dailySpan,weeklySpan,active,horizon,snapshot?.daily_origin,snapshot?.targets]);
  const revision=snapshot?.status?.last_success;
  // Trial NSMO bulletin shown beside the deployed forecast (whole farm only).
  const [trialSeries,setTrialSeries]=useState(null);
  const trialId=horizon==='1d'?'nsmo_day':horizon==='1w'?'nsmo_week':'nsmo_rt';
  useEffect(()=>{
    setTrialSeries(null);
    if(turbine||!range.start||!range.end)return;
    const extra={nsmo_rt:5*3600000,nsmo_day:2*86400000,nsmo_week:7*86400000}[trialId];
    const end=new Date(Math.max(Date.parse(range.end),Date.parse(origin||range.end))+(mode==='history'?0:extra)).toISOString();
    const query=new URLSearchParams({trial:trialId,start:range.start,end,...(dailyHorizon?{resolution:'day'}:{})});
    const controller=new AbortController();
    fetch(`/api/trial?${query}`,{signal:controller.signal}).then(r=>r.ok?r.json():null).then(setTrialSeries).catch(()=>{});
    return ()=>controller.abort();
  },[range.start,range.end,trialId,turbine,revision,mode]);
  const generated=snapshot?.generated_at;
  const weeklyRange=useMemo(()=>previousCalendarWeek(snapshot?.daily_origin),[snapshot?.daily_origin]);
  useEffect(()=>{
    if(horizon!=='1w'||!weeklyRange.start)return;
    const controller=new AbortController();
    setWeeklyHistory(null);setWeeklyError('');
    const query=new URLSearchParams({...weeklyRange,horizon:'1w',turbine_series:'1'});
    fetch(`/api/history?${query}`,{signal:controller.signal}).then(async response=>{
      const result=await response.json();if(!response.ok)throw new Error(result.error);return result;
    }).then(setWeeklyHistory).catch(error=>{if(error.name!=='AbortError')setWeeklyError(error.message);});
    return ()=>controller.abort();
  },[horizon,weeklyRange.start,weeklyRange.end,revision]);
  const weeklyComparison=useMemo(()=>summarizeWeeklyComparison(weeklyHistory?.turbines),[weeklyHistory]);
  useEffect(()=>{
    if(!origin) return;
    const controller=new AbortController();
    setCardHistory(null);setCardError('');
    const cardEnd=dailyHorizon?(snapshot?.targets?.[horizon]||origin):origin;
    const cardStart=horizon==='1w'?snapshot?.daily_origin:
      horizon==='1d'?new Date(Date.parse(cardEnd)-(dailySpan==='three'?3:7)*86400000).toISOString():
      new Date(Date.parse(origin)-(horizon==='1h'?3600000:1800000)).toISOString();
    if(!cardStart || !cardEnd)return ()=>controller.abort();
    const query=new URLSearchParams({start:cardStart,end:cardEnd,horizon,turbine_series:'1'});
    fetch(`/api/history?${query}`,{signal:controller.signal}).then(async response=>{
      const result=await response.json();if(!response.ok)throw new Error(result.error);return result;
    }).then(setCardHistory).catch(error=>{if(error.name!=='AbortError')setCardError(error.message);});
    return ()=>controller.abort();
  },[origin,horizon,dailySpan,generated,snapshot?.daily_origin,snapshot?.targets]);
  useEffect(()=>{
    if(!range.start || !range.end) return;
    const span=Date.parse(range.end)-Date.parse(range.start);
    const maxDays=horizon==='1w'?21:7;
    if(!Number.isFinite(span) || span<0 || span>maxDays*86400000){setHistoryError(`Chọn khoảng thời gian hợp lệ, tối đa ${maxDays} ngày.`);return;}
    const controller=new AbortController();
    setLoading(true);setHistoryError('');
    const query=new URLSearchParams({...range,turbine,horizon});
    fetch(`/api/history?${query}`,{signal:controller.signal}).then(async response=>{
      const data=await response.json();if(!response.ok)throw new Error(data.error);return data;
    }).then(setHistory).catch(error=>{if(error.name!=='AbortError')setHistoryError(error.message);})
      .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return ()=>controller.abort();
  },[range,turbine,horizon,revision,generated]);
  const rows=snapshot?.turbines || [];
  const selected=turbine?rows.filter(r=>r.turbine===turbine):rows;
  const values=summarize(selected,active,horizon);
  const comparisonActual=horizon==='1w'?(turbine?weeklyComparison?.byTurbine?.[turbine]?.actual:weeklyComparison?.actual):values.actual;
  const comparisonMatched=horizon==='1w'?(turbine?weeklyComparison?.byTurbine?.[turbine]?.matched:weeklyComparison?.matched):values.matched;
  const change=values.predicted!=null && comparisonActual!=null?values.predicted-comparisonActual:null;
  const age=origin?Math.max(0,(clock-Date.parse(origin))/60000):null;
  const status=snapshot?.status || {};
  const warning=message?.service_error || status.inference_error ||
    (age>20 ? status.sync_error : null);
  function showHistory() {
    if(origin && !from){
      const end=horizon==='1w'?calendarWeeklyRange(snapshot?.daily_origin,weeklySpan).end:
        dailyHorizon?(snapshot?.targets?.[horizon]||origin):origin;
      const start=horizon==='1w'?calendarWeeklyRange(snapshot?.daily_origin,weeklySpan).start:
        new Date(Date.parse(end)-(horizon==='1d'?(dailySpan==='three'?3:7)*86400000:2*3600000)).toISOString();
      setFrom(localInput(start));
      setTo(localInput(end));
    }
    setMode('history');
  }
  function navigate(next) {
    if((next==='admin'||next==='account')&&!authUser){setPage(next);setLoginOpen(true);return;}
    if(next==='admin'&&authUser?.role!=='ADMIN')next='dashboard';
    setPage(next);
    const route={dashboard:'/',table:'/table',log:'/log',admin:'/admin/users',account:'/account'}[next]||'/';
    if(window.location.pathname!==route)window.history.pushState({},'',route);
  }
  async function logout() {
    try{await post('/api/auth/logout');}catch{}
    setAuthUser(null);setPage('dashboard');window.history.replaceState({},'','/');
  }
  function finishLogin(user) {
    setAuthUser(user);setLoginOpen(false);
    const route=page==='log'?'/log':page==='table'?'/table':page==='account'?'/account':page==='admin'?'/admin/users':'/';
    if(window.location.pathname==='/login'||page==='account'||page==='admin')window.history.replaceState({},'',route);
  }
  function cancelLogin() {
    setLoginOpen(false);
    if(page==='account'||page==='admin'){setPage('dashboard');window.history.replaceState({},'','/');}
    else if(window.location.pathname==='/login')window.history.replaceState({},'',page==='log'?'/log':page==='table'?'/table':'/');
  }
  const exportUrl=kind=>`/api/export?${new URLSearchParams({...range,turbine,horizon,kind})}`;
  if(loginOpen)return <AuthView onAuthenticated={finishLogin} onCancel={cancelLogin}/>;
  if(authUser?.must_change_password)return <div className="app-shell"><header className="header"><div className="brand"><span className="brand-mark">↗</span><div>WIND FARM<small>CAPACITY FORECAST</small></div></div><button className="header-action" onClick={logout}>Đăng xuất</button></header><AccountView user={authUser} onUserChanged={setAuthUser}/></div>;
  return <div className="app-shell">
    <header className="header"><div className="brand"><span className="brand-mark">↗</span><div>WIND FARM<small>CAPACITY FORECAST</small></div></div>
      <div className="header-right"><nav className="header-tabs" aria-label="Điều hướng chính">
        <button className={page==='dashboard'?'active':''} onClick={()=>navigate('dashboard')}>Dashboard</button>
        <button className={page==='table'?'active':''} onClick={()=>navigate('table')}>Table</button>
        <button className={page==='log'?'active':''} onClick={()=>navigate('log')}>Log</button>
        {authUser?.role==='ADMIN'&&<button className={page==='admin'?'active':''} onClick={()=>navigate('admin')}>Quản trị</button>}
        {authUser&&<button className={page==='account'?'active':''} onClick={()=>navigate('account')}>Tài khoản</button>}
      </nav>{authUser?<><span className="user-label">{authUser.username}</span><button className="header-action" onClick={logout}>Đăng xuất</button></>:<button className="header-action" onClick={()=>setLoginOpen(true)}>Đăng nhập</button>}<span className={`connection ${connected?'online':''}`}><i/>{connected?'Đã kết nối':'Đang kết nối lại'}</span><span className="timezone">Giờ Việt Nam · UTC+7</span></div>
    </header>
    {page==='dashboard' && <main>
      <div className="heading"><div><div className="eyebrow">TRUNG TÂM GIÁM SÁT</div><h1>Dự báo công suất</h1><p>Theo dõi nhà máy, đối chiếu dự báo và xem lại lịch sử vận hành.</p></div>
        <label className="scope-label">Phạm vi hiển thị<select value={turbine} onChange={e=>{setTurbine(Number(e.target.value));setHistory(null);}}>
          <option value={0}>Toàn bộ nhà máy · 16 turbine</option>{Array.from({length:16},(_,i)=><option value={i+1} key={i}>Turbine {String(i+1).padStart(2,'0')}</option>)}
        </select></label></div>
      <nav className="tabs" aria-label="Forecast horizon">{[['10m','10 phút','XGBoost'],['1h','1 giờ','XGBoost'],['1d','1 ngày','XGBoost'],['1w','1 tuần','XGBoost']].map(([id,label,name])=><button key={id} className={horizon===id?'active':''} onClick={()=>{setHorizon(id);setHistory(null);}}>{label}<span>{name}</span></button>)}</nav>
      {warning && <div className="notice error">Nguồn đang gặp lỗi: {warning}. Hệ thống tự thử lại; dữ liệu đã lưu vẫn hiển thị.</div>}
      {horizon==='1w' && weeklyError && <div className="notice error">Không tải được số liệu so sánh tuần: {weeklyError}</div>}
      {['10m','1h'].includes(horizon) && snapshot?.ramp_risk?.alert && <RampNotice risk={snapshot.ramp_risk}/>}
      {age>20 && <div className="notice">Mẫu gần nhất đã {Math.floor(age)} phút. Dự báo hiển thị gắn với mốc dữ liệu cũ; hệ thống đang chờ mẫu mới.</div>}
      {!active && <div className="notice">{horizon==='1d'?`XGBoost 1 ngày: ${status.tft_1d_status==='waiting_history'?`cần 7 ngày hoàn chỉnh, hiện có ${status.tft_1d_complete_days||0}/7 ngày`:status.tft_1d_status==='error'?`lỗi suy luận: ${status.tft_1d_error}`:'đang chờ dữ liệu đầu vào'}`:horizon==='1w'?`XGBoost 1 tuần: ${status.tft_1w_status==='waiting_history'?`cần 7 ngày hoàn chỉnh, hiện có ${status.tft_1w_complete_days||0}/7 ngày`:status.tft_1w_status==='error'?`lỗi: ${status.tft_1w_error}`:'đang chờ dữ liệu và thời tiết dự báo'}`:horizon==='1h'?`XGBoost 1 giờ: ${status.tft_1h_status==='waiting_history'?`cần 144 mẫu 10 phút, hiện có ${status.tft_1h_available||0}/144`:status.tft_1h_status==='error'?`lỗi suy luận: ${status.tft_1h_error}`:'đang chờ dữ liệu đầu vào'}`:`XGBoost 10 phút: ${status.inference_status==='waiting_history'?`cần 144 mẫu 10 phút, hiện có ${status.available_points||0}/144`:status.inference_status==='error'?`lỗi suy luận: ${status.inference_error}`:'đang chờ dữ liệu đầu vào'}`} Các số đo SCADA và lịch sử vẫn được cập nhật.</div>}
      {!rows.length ? <div className="empty panel"><span className="loader"/>Đang đọc dữ liệu đã lưu và đồng bộ SCADA…</div> : <>
        <div className="overview">
          <Donut actual={comparisonActual} predicted={comparisonMatched} replay={horizon==='1w'?weeklyComparison?.replay:values.replay} origin={dailyHorizon?snapshot?.daily_origin:origin} horizon={horizon} weeklyDays={weeklyComparison?.days} weeklyStart={weeklyRange.start} weeklyEnd={weeklyRange.end}/>
          <div className="forecast-panel panel"><div className="eyebrow">{horizon==='1w'?'CÔNG SUẤT TRUNG BÌNH DỰ BÁO 7 NGÀY':horizon==='1d'?'CÔNG SUẤT TRUNG BÌNH DỰ BÁO NGÀY':`CÔNG SUẤT DỰ BÁO ${active?(horizon==='10m'?'+10 PHÚT':horizon==='1h'?'+1 GIỜ':''):''}`}</div><div className="big-number">{number(values.predicted)} <span>kW</span></div>
             <div className={`change ${change>0?'positive':change<0?'negative':''}`}>{signed(change)} kW <small>so với {horizon==='1w'?`trung bình tuần ${date(weeklyRange.start)}–${date(weeklyRange.end)}`:dailyHorizon?date(snapshot?.daily_origin,true):time(origin)}</small></div>
            <div className="forecast-clock"><div>{dailyHorizon?'Dữ liệu đến ngày':'Đầu vào'}<strong>{dailyHorizon?date(horizon==='1d'?(snapshot?.one_day_origin||snapshot?.daily_origin):snapshot?.daily_origin,true):time(origin,true)}</strong></div><span>→</span><div>{horizon==='1w'?'Dự báo đến ngày':horizon==='1d'?'Dự báo trung bình ngày':'Dự báo cho'}<strong>{active?(dailyHorizon?date(snapshot.targets?.[horizon],true):time(snapshot.targets?.[horizon]||snapshot.target,true)):'—'}</strong></div></div>
            <small className="muted">{active?`Đã tính lúc ${time(horizon==='10m'?snapshot.generated_at:status[horizon==='1h'?'tft_1h_generated_at':horizon==='1d'?'tft_1d_generated_at':'tft_1w_generated_at'],true)}`:status.inference_status==='waiting_history'?`Đang thu thập: ${status.available_points || 0}/${status.required_points || 144} mẫu`:'Đang chờ kết quả dự báo'}</small>
            {horizon==='1d' && active && snapshot?.one_day_issue_time && <small className="muted" style={{display:'block',marginTop:6}}>Bản dự báo ngày phát hành lúc {snapshot.one_day_issue_time} hằng ngày cho ngày hôm sau, dùng số liệu đến hết ngày trước đó.</small>}
            {dailyHorizon && active && <small className="muted" style={{display:'block',marginTop:6}}>Dùng bản tin thời tiết dự báo Open-Meteo (GFS, ECMWF, ICON) tại vị trí nhà máy, phát hành trước mốc dự báo.</small>}
          </div>
          <div className="weather panel"><div className="eyebrow">ĐIỀU KIỆN VẬN HÀNH</div>
            <div><span>Gió trung bình</span><strong>{number(values.wind,1)} <small>m/s</small></strong></div>
            <div><span>Hướng gió</span><strong>{number(values.direction)}°</strong></div>
            <div><span>Nhiệt độ</span><strong>{number(values.temperature,1)} <small>°C</small></strong></div>
            <small className="muted">Mẫu {time(origin,true)}</small>
          </div>
        </div>
        <section className="panel chart-panel"><div className="section-top"><div><div className="eyebrow">{horizon==='1d'?'CÔNG SUẤT TRUNG BÌNH THEO NGÀY':'CÔNG SUẤT THEO THỜI GIAN'}</div><h2>{turbine?`Turbine ${String(turbine).padStart(2,'0')}`:'Toàn bộ nhà máy'}</h2></div>
          <div className="segmented"><button className={mode==='live'?'chosen':''} onClick={()=>setMode('live')}>Trực tiếp</button><button className={mode==='history'?'chosen':''} onClick={showHistory}>Lịch sử</button></div></div>
          <div className="chart-controls">{mode==='live'?horizon==='1d'?<label>Khung hiển thị<select value={dailySpan} onChange={e=>setDailySpan(e.target.value)}><option value="three">3 ngày</option><option value="week">1 tuần</option></select></label>:horizon==='1w'?<label>Khung hiển thị<select value={weeklySpan} onChange={e=>setWeeklySpan(Number(e.target.value))}><option value={2}>2 tuần</option><option value={3}>3 tuần</option></select></label>:<label>Khung hiển thị<select value={duration} onChange={e=>setDuration(Number(e.target.value))}><option value={2}>2 giờ gần nhất</option><option value={6}>6 giờ gần nhất</option><option value={24}>24 giờ gần nhất</option></select></label>:<>
            <label>Từ<input type="datetime-local" step="600" value={from} onChange={e=>setFrom(e.target.value)}/></label><label>Đến<input type="datetime-local" step="600" value={to} onChange={e=>setTo(e.target.value)}/></label>
          </>}{horizon==='1d' && mode==='live' && <span className="muted">Mỗi điểm là công suất trung bình của một ngày; dự báo hồi cứu hiển thị nét đứt.</span>}{horizon==='1w' && mode==='live' && <span className="muted">2 tuần: tuần trước + tuần này · 3 tuần: thêm tuần kế tiếp · Thứ Hai–Chủ nhật</span>}<span className="muted">{loading?'Đang cập nhật…':'Cuộn để thu phóng · Kéo thanh dưới để tua'}</span></div>
          {historyError && <div className="notice error">{historyError}</div>}
          <PowerChart points={history?.points || []} origin={dailyHorizon?snapshot?.daily_origin:origin} horizon={horizon} trial={trialSeries}/>
          {!turbine&&trialSeries?.points?.length>0&&<small className="muted trial-note">Đường chấm hồng là <strong>bản thử nghiệm</strong> ({trialSeries.name}), chạy song song để đánh giá; không thay thế dự báo đang triển khai.{dailyHorizon?' Hiển thị trung bình ngày.':''}</small>}
          {history && !history.points.some(p=>p.actual!=null || p.predicted!=null) && <p className="muted">Chưa có bản ghi trong khoảng đã chọn.</p>}
          <div className="accuracy"><span>Đánh giá dự báo đã ghi <small>cùng thời điểm · khung đang xem</small></span>
            <div title="Sai số tuyệt đối trung bình">MAE<strong>{power(history?.metrics.mae)}</strong></div>
            <div title="Căn bậc hai sai số bình phương trung bình; phạt mạnh sai số lớn">RMSE<strong>{power(history?.metrics.rmse)}</strong></div>
            <div title={`MAE chia cho công suất lắp đặt (${number((history?.metrics.capacity_kw||0)/1000,1)} MW). Thay cho MAPE, vốn mất ổn định khi công suất thực tế gần 0.`}>nMAE · % công suất<strong>{number(history?.metrics.nmae_percent,1)}%</strong></div>
            <div title="Trung bình (dự báo − thực tế); dương là dự báo cao hơn thực tế">Sai lệch TB<strong>{history?.metrics.bias==null?'—':`${signed(history.metrics.bias)} kW`}</strong></div>
            <div title="Số mốc có cả số đo và dự báo: trực tiếp + hồi cứu">Mốc<strong>{history?.metrics.count ?? 0}</strong><small>{history?.metrics.count?`${history.metrics.count_live} trực tiếp · ${history.metrics.count_replay} hồi cứu`:''}</small></div>
           </div><p className="chart-note">{horizon==='1d'?'Dự báo quá khứ được tính hồi cứu từ dữ liệu có trước từng ngày và hiển thị màu xám nét đứt. Chúng không phải dự báo đã được phát hành vào các ngày đó. Chỉ số của các mốc này là chỉ số hồi cứu (xem số mốc trực tiếp/hồi cứu ở trên).':horizon==='1w'?'Các tuần theo lịch thứ Hai–Chủ nhật; ngày quá khứ chưa đủ đầu vào thì để trống. Dự báo hồi cứu dùng bản tin thời tiết lưu trữ phát hành trước từng mốc và hiển thị màu xám nét đứt; chỉ dùng bước dự báo ngày kế tiếp để so sánh. Mô hình được huấn luyện bằng chính loại bản tin dự báo này, giống khi chạy trực tiếp. Đường tím (trục phải) là tốc độ gió dự báo trung bình ngày ở 100 m.':'Dự báo quá khứ hiển thị màu xám nét đứt, dự báo tương lai màu cam. Chỉ số chỉ tính tại mốc có cả số đo thực tế và dự báo. nMAE là MAE chia cho công suất lắp đặt; không dùng MAPE vì công suất gió thường gần 0.'}{horizon==='1d' && ' Đường tím (trục phải) là tốc độ gió dự báo trung bình ngày ở 100 m.'}{horizon!=='10m' && ' Vùng tô cam nhạt là khoảng dự báo ~80%: trên dữ liệu kiểm định, khoảng 8 trên 10 giá trị thực tế nằm trong vùng này.'} Khoảng thiếu dữ liệu được để trống.</p>
        </section>
        <div className="section-top turbine-heading"><div><div className="eyebrow">CHI TIẾT VẬN HÀNH</div><h2>{turbine?'Thông số turbine':'16 turbine · cùng một nguồn dữ liệu'}</h2></div>{turbine>0 && <button className="secondary" onClick={()=>setTurbine(0)}>Xem tất cả turbine</button>}</div>
        <section className="turbine-grid">{selected.map(row=>{
          const actual=horizon==='1w'?weeklyComparison?.byTurbine?.[row.turbine]?.actual:
            dailyHorizon?row.daily_active_power_kw:row.active_power_kw;
          const future=active?(horizon==='1h'?row.forecast_1h_power_kw:horizon==='1d'?row.forecast_1d_power_kw:horizon==='1w'?row.forecast_1w_mean_power_kw:row.forecast_power_kw):null;
          const previous=horizon==='1w'?weeklyComparison?.byTurbine?.[row.turbine]?.matched:
            horizon==='1h'?row.matched_1h_power_kw:horizon==='1d'?row.matched_1d_power_kw:row.matched_power_kw;
          const delta=future!=null?future-actual:null;
          return <button className="panel turbine-card" key={row.turbine} onClick={()=>setTurbine(row.turbine)}>
            <div className="turbine-top"><span>T{String(row.turbine).padStart(2,'0')}</span><small>{horizon==='1w'?'trung bình 7 ngày':horizon==='1d'?'trung bình ngày':horizon==='1h'?'60 phút tới':'30 phút gần nhất'}</small></div>
            <div className="turbine-future"><div><small>Dự báo {horizon==='1w'?'trung bình 7 ngày':horizon==='1d'?'ngày':'tương lai'} · {active?(dailyHorizon?date(snapshot.targets?.[horizon],true):time(snapshot.targets?.[horizon]||snapshot.target,true)):'—'}</small><strong>{power(future)}</strong></div>
              <span title={horizon==='1w'?'Dự báo trung bình 7 ngày tới trừ công suất thực tế trung bình của tuần trước':'Dự báo trừ công suất thực tế ở mốc đầu vào'} className={`delta-circle ${delta>0?'positive':delta<0?'negative':'neutral'}`}>{signed(delta)}<small>kW</small></span></div>
             <div className="turbine-comparison"><div><small>{horizon==='1w'?`Trung bình thực tế tuần · ${weeklyComparison?.days||0} ngày`:dailyHorizon?'Trung bình thực tế ngày':'Thực tế'} · {horizon==='1w'?`${date(weeklyRange.start)}–${date(weeklyRange.end)}`:dailyHorizon?date(snapshot?.daily_origin,true):time(origin,true)}</small><strong>{power(actual)}</strong></div>
               <div><small>{horizon==='1w'?'Dự báo cùng tuần':'Dự báo cùng thời điểm'} · {horizon==='1w'?`${date(weeklyRange.start)}–${date(weeklyRange.end)}`:dailyHorizon?date(snapshot?.daily_origin,true):time(origin,true)}</small><strong>{power(active?previous:null)}</strong></div></div>
            {cardError?<div className="mini-empty">Không tải được lịch sử: {cardError}</div>:!cardHistory?<div className="mini-empty">Đang tải biểu đồ…</div>:<TurbineChart points={cardHistory.turbines?.[row.turbine] || []} horizon={horizon}/>}
          </button>;
        })}</section>
        <section className="panel log-panel"><div><h2>Lịch sử được ghi tự động</h2><p>Số đo và dự báo lưu trên ổ đĩa trong 45 ngày. Tải CSV theo khung thời gian đang xem.</p><small>Đồng bộ thành công: {time(status.last_success,true)} · Log từ {time(snapshot.bounds?.[0],true)}</small></div>
          <div className="export-actions">{range.start && range.end && <><a className="secondary" href={exportUrl('scada')}>↓ CSV số đo</a><a className="secondary" href={exportUrl('forecasts')}>↓ CSV dự báo</a></>}</div></section>
      </>}
      <footer>Wind Farm Forecast <span>SCADA → {`XGBoost ${horizon==='10m'?'+10 phút':horizon==='1h'?'1 giờ':horizon==='1d'?'1 ngày':'1 tuần'}`}</span></footer>
    </main>}
    {page==='table' && <TableView snapshot={snapshot} connected={connected} onSelectTurbine={id=>{setTurbine(id);setHistory(null);navigate('dashboard');}}/>}
    {page==='log' && <LogView/>}
    {page==='account' && authUser && <AccountView user={authUser} onUserChanged={setAuthUser}/>}
    {page==='admin' && authUser?.role==='ADMIN' && <AdminView/>}
  </div>;
}
