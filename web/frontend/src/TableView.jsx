import React, {useState} from 'react';
import {number, time, date} from './format.js';

// Summary table: actual power and every horizon's forecast for the farm and
// each turbine. It renders straight from the SSE snapshot, so it refreshes
// whenever the worker publishes new SCADA data or new forecasts.

const TURBINE_KW=3100, FARM_KW=TURBINE_KW*16;
const DEADBAND=0.01;            // |change| < 1% of installed capacity is shown as "no change"
const RATED_KW=3000, STOPPED_KW=10;
const COMPASS=['Bắc','Đông Bắc','Đông','Đông Nam','Nam','Tây Nam','Tây','Tây Bắc'];

const kw=v=>number(v);
const signedKw=v=>{const r=Math.round(v);return `${r>0?'+':r<0?'−':'±'}${number(Math.abs(r))}`;};
const finite=v=>v!=null&&Number.isFinite(v);
const sum=(rows,key)=>rows.length===16&&rows.every(r=>finite(r[key]))?rows.reduce((s,r)=>s+r[key],0):null;

function horizonReady(snapshot,id){
  const model=snapshot?.horizons?.find(h=>h.id===id);
  if(!model?.active)return false;
  if(id==='10m')return true;
  return snapshot?.status?.[`tft_${id}_status`]==='ready';
}

function Cell({value,base,capacity,view}){
  if(!finite(value))return <td className="num"><span className="muted">—</span></td>;
  if(!finite(base))return <td className="num"><strong>{kw(value)}</strong></td>;
  const change=value-base;
  const tone=Math.abs(change)<DEADBAND*capacity?'flat':change>0?'up':'down';
  const arrow=tone==='flat'?'≈':tone==='up'?'▲':'▼';
  const pctValue=base>0?Math.round(change/base*1000)/10:null;
  const pct=pctValue==null?'':` (${pctValue>0?'+':pctValue<0?'−':'±'}${number(Math.abs(pctValue),1)}%)`;
  const label=`${kw(value)} kW, ${tone==='flat'?'gần như không đổi':tone==='up'?'tăng':'giảm'} ${number(Math.abs(change))} kW`;
  return <td className="num" aria-label={label}>
    {view==='kw'?<><strong className={tone}>{kw(value)}</strong><span className={`chip ${tone}`}>{arrow} {signedKw(change)}{pct}</span></>
      :<><strong className={tone}>{arrow} {signedKw(change)}</strong><span className={`chip ${tone}`}>{kw(value)} kW</span></>}
  </td>;
}

function Row({name,status,actual,daily,values,capacity,view,total,onSelect}){
  const load=finite(actual)?Math.min(100,Math.max(0,actual/capacity*100)):0;
  return <tr className={total?'row-all':''}>
    <th scope="row">
      {onSelect?<button type="button" className="link" onClick={onSelect}>{name}</button>:name}
      <small>{status}</small>
    </th>
    <td className="num actual">
      <strong>{kw(actual)}</strong>
      <span className="actual-sub"><small>TB {kw(daily)}</small><i aria-hidden="true"><b style={{width:`${load}%`}}/></i></span>
    </td>
    <Cell value={values.m10} base={actual} capacity={capacity} view={view}/>
    <Cell value={values.h1} base={actual} capacity={capacity} view={view}/>
    <Cell value={values.d1} base={daily} capacity={capacity} view={view}/>
    <Cell value={values.w1} base={daily} capacity={capacity} view={view}/>
  </tr>;
}

function turbineStatus(power){
  if(!finite(power))return 'Không có số đo';
  return power>=RATED_KW?'Đầy tải':power<STOPPED_KW?'Dừng':'Đang phát';
}

export default function TableView({snapshot,connected,onSelectTurbine}){
  const [view,setView]=useState('kw');
  if(!snapshot?.turbines?.length)return <main><div className="empty panel"><span className="loader"/>Đang đọc dữ liệu đã lưu và đồng bộ SCADA…</div></main>;
  const rows=[...snapshot.turbines].sort((a,b)=>a.turbine-b.turbine);
  const status=snapshot.status||{};
  const ready={m10:horizonReady(snapshot,'10m'),h1:horizonReady(snapshot,'1h'),d1:horizonReady(snapshot,'1d'),w1:horizonReady(snapshot,'1w')};
  const keys={m10:'forecast_power_kw',h1:'forecast_1h_power_kw',d1:'forecast_1d_power_kw',w1:'forecast_1w_mean_power_kw'};
  const pick=(source,getter)=>Object.fromEntries(Object.entries(keys).map(([id,key])=>[id,ready[id]?getter(source,key):null]));
  const farm={actual:sum(rows,'active_power_kw'),daily:sum(rows,'daily_active_power_kw'),
    values:pick(rows,(r,key)=>sum(r,key))};
  const first=rows[0]||{};
  const wind=first.wind_speed_m_s, direction=first.wind_direction_deg, temperature=first.temperature_c;
  const running=rows.filter(r=>finite(r.active_power_kw)&&r.active_power_kw>=STOPPED_KW).length;
  const rated=rows.filter(r=>finite(r.active_power_kw)&&r.active_power_kw>=RATED_KW).length;
  const stopped=rows.filter(r=>finite(r.active_power_kw)&&r.active_power_kw<STOPPED_KW).length;
  const risk=snapshot.ramp_risk;
  const age=snapshot.origin?(Date.now()-Date.parse(snapshot.origin))/60000:null;
  const targets=snapshot.targets||{};
  const dailyOrigin=snapshot.daily_origin;
  const generated={m10:snapshot.generated_at,h1:status.tft_1h_generated_at,d1:status.tft_1d_generated_at,w1:status.tft_1w_generated_at};
  const head=(label,target,id)=><th scope="col" className="num"><span>{label}</span><small>{target}</small>
    <small className="generated">{ready[id]?`tính lúc ${time(generated[id])}`:'chưa sẵn sàng'}</small></th>;
  const farmPct=finite(farm.actual)?farm.actual/FARM_KW*100:null;
  return <main className="table-page">
    <div className="heading"><div><div className="eyebrow">BẢNG TỔNG HỢP</div><h1>Công suất thực tế và dự báo</h1>
      <p>Mỗi ô dự báo so với mốc gốc của nó: xanh là tăng, đỏ là giảm, xám là gần như không đổi. Bảng tự cập nhật khi có số đo hoặc dự báo mới.</p></div>
      <div className="table-chips">
        <span>Mẫu SCADA <strong>{time(snapshot.origin)} · {date(snapshot.origin)}</strong></span>
        <span>Ngày gốc dự báo ngày <strong>{date(dailyOrigin)}</strong></span>
        <span className={connected?'live':''}><i/>{connected?'Đang cập nhật trực tiếp':'Đang kết nối lại'}</span>
      </div>
    </div>
    {age>20&&<div className="notice">Mẫu gần nhất đã {Math.floor(age)} phút. Hệ thống đang chờ mẫu mới.</div>}

    <section className="panel ops" aria-labelledby="ops-title">
      <div className="ops-top"><h2 id="ops-title" className="eyebrow">ĐIỀU KIỆN VẬN HÀNH · TOÀN NHÀ MÁY</h2>
        <small>Gió, hướng, nhiệt độ: một cảm biến chung cho cả 16 turbine</small></div>
      <div className="ops-grid">
        <div><span>Tốc độ gió</span><strong>{number(wind,1)} <small>m/s</small></strong></div>
        <div><span>Hướng gió</span><div className="compass">
          {finite(direction)&&<svg width="30" height="30" viewBox="0 0 30 30" role="img" aria-label={`Hướng gió ${number(direction)} độ`}><circle cx="15" cy="15" r="13" fill="none" stroke="#dbe4ee" strokeWidth="1.5"/><g transform={`rotate(${direction} 15 15)`}><path d="M15 5 L19 15 L15 13 L11 15 Z" fill="#2475d0"/></g></svg>}
          <strong>{number(direction)}° <small>{finite(direction)?COMPASS[Math.round(direction/45)%8]:''}</small></strong></div></div>
        <div><span>Nhiệt độ</span><strong>{number(temperature,1)} <small>°C</small></strong></div>
        <div><span>Công suất nhà máy</span><strong>{number(finite(farm.actual)?farm.actual/1000:null,1)} <small>MW / {number(FARM_KW/1000,1)}</small></strong>
          <i className="bar" aria-hidden="true"><b style={{width:`${Math.min(100,farmPct||0)}%`}}/></i><small>Hệ số tải {number(farmPct,1)}%</small></div>
        <div><span>Trạng thái turbine</span><strong>{running}<small>/16 đang phát</small></strong><small>{rated} đầy tải (≥ {number(RATED_KW)} kW) · {stopped} dừng</small></div>
        <div><span>Biến động 1 giờ tới</span>{risk?.available?<>
          <strong className={risk.alert?'down':'up'}>{risk.alert?(risk.direction==='up'?'Có thể tăng mạnh':'Có thể giảm mạnh'):'Bình thường'}</strong>
          <small>Khoảng ~80%: {number(risk.low_kw/1000,1)}–{number(risk.high_kw/1000,1)} MW</small></>:<strong className="flat">—</strong>}</div>
      </div>
    </section>

    <section className="panel summary-table" aria-labelledby="table-title">
      <div className="ops-top"><div><h2 id="table-title">16 turbine · đơn vị kW</h2>
        <p>+10m, +1h so với công suất hiện tại. +1 ngày, +1 tuần (công suất trung bình ngày) so với trung bình ngày {date(dailyOrigin)}.</p></div>
        <div className="segmented" role="group" aria-label="Kiểu hiển thị">
          <button type="button" className={view==='kw'?'chosen':''} onClick={()=>setView('kw')}>kW</button>
          <button type="button" className={view==='delta'?'chosen':''} onClick={()=>setView('delta')}>Chênh lệch</button></div></div>
      <div className="table-scroll"><table>
        <thead><tr>
          <th scope="col">Turbine</th>
          <th scope="col" className="num"><span>Công suất thực tế</span><small>{time(snapshot.origin)} · TB ngày {date(dailyOrigin)}</small></th>
          {head('+10m',time(targets['10m']),'m10')}
          {head('+1h',time(targets['1h']),'h1')}
          {head('+1 ngày',`TB ${date(targets['1d'])}`,'d1')}
          {head('+1 tuần',`TB ${date(targets['1w_start']||targets['1d'])}–${date(targets['1w'])}`,'w1')}
        </tr></thead>
        <tbody>
          <Row total name="Tất cả" status="16 turbine" actual={farm.actual} daily={farm.daily} values={farm.values} capacity={FARM_KW} view={view}/>
          {rows.map(r=><Row key={r.turbine} name={`T${String(r.turbine).padStart(2,'0')}`} status={turbineStatus(r.active_power_kw)}
            actual={r.active_power_kw} daily={r.daily_active_power_kw} values={pick(r,(row,key)=>finite(row[key])?row[key]:null)}
            capacity={TURBINE_KW} view={view} onSelect={()=>onSelectTurbine(r.turbine)}/>)}
        </tbody>
      </table></div>
      <div className="table-legend">
        <span><b className="up">▲ xanh</b> dự báo cao hơn mốc gốc</span>
        <span><b className="down">▼ đỏ</b> dự báo thấp hơn</span>
        <span><b className="flat">≈ xám</b> chênh lệch dưới 1% công suất lắp đặt ({number(TURBINE_KW*DEADBAND)} kW/turbine, {number(FARM_KW*DEADBAND)} kW cả nhà máy)</span>
        <span><b className="actual-text">Xanh dương</b> số đo thực tế · bấm tên turbine để xem biểu đồ</span>
      </div>
    </section>
  </main>;
}
