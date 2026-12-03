import React, {useEffect, useMemo, useState} from 'react';
import {date, localInput, number, power, time} from './format.js';

const PAGE_SIZE = 100;
const currentLocal = () => localInput(new Date());
const toIso = value => value ? new Date(`${value}:00+07:00`).toISOString() : '';

export default function LogView() {
  const [from, setFrom] = useState(() => localInput(new Date(Date.now()-86400000)));
  const [to, setTo] = useState(currentLocal);
  const [turbine, setTurbine] = useState('0');
  const [horizon, setHorizon] = useState('10m');
  const [view, setView] = useState('measurements');
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState({rows:[], total:0});
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const query = useMemo(() => new URLSearchParams({start:toIso(from),end:toIso(to),
    turbine,horizon,view,limit:String(PAGE_SIZE),offset:String(offset)}),[from,to,turbine,horizon,view,offset]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError('');
    fetch(`/api/log?${query}`,{signal:controller.signal}).then(async response => {
      const body = await response.json();
      if (!response.ok) throw new Error(body.error || `HTTP ${response.status}`);
      return body;
    }).then(setData).catch(err => {if (err.name !== 'AbortError') setError(err.message);})
      .finally(() => {if (!controller.signal.aborted) setLoading(false);});
    return () => controller.abort();
  },[query]);

  function applyFilters(event) {
    event.preventDefault();
    setOffset(0);
  }
  const csvUrl = `/api/log.csv?${new URLSearchParams({start:toIso(from),end:toIso(to),turbine,horizon,view})}`;
  const first = data.total ? offset+1 : 0;
  const last = Math.min(offset+data.rows.length,data.total);

  return <main className="log-page">
    <div className="heading"><div><div className="eyebrow">NHẬT KÝ VẬN HÀNH</div>
      <h1>Log dữ liệu</h1><p>Số đo SCADA và dự báo đã ghi, có thể lọc, tải CSV hoặc đọc qua API.</p></div></div>
    <section className="panel log-browser">
      <form className="log-filters" onSubmit={applyFilters}>
        <label>{view==='forecasts'?'Từ lúc ghi dự báo':'Từ thời điểm'}<input type="datetime-local" step="600" value={from} onChange={e=>setFrom(e.target.value)}/></label>
        <label>{view==='forecasts'?'Đến lúc ghi dự báo':'Đến thời điểm'}<input type="datetime-local" step="600" value={to} onChange={e=>setTo(e.target.value)}/></label>
        <label>Turbine<select value={turbine} onChange={e=>{setTurbine(e.target.value);setOffset(0);}}>
          <option value="0">Tất cả turbine</option>{Array.from({length:16},(_,i)=><option key={i+1} value={i+1}>Turbine {String(i+1).padStart(2,'0')}</option>)}
        </select></label>
        <label>Horizon dự báo<select value={horizon} onChange={e=>{const next=e.target.value;setHorizon(next);setView(['1d','1w'].includes(next)?'forecasts':'measurements');setFrom(localInput(new Date(Date.now()-(next==='1w'?14:1)*86400000)));setTo(currentLocal());setOffset(0);}}>
          <option value="10m">10 phút</option><option value="1h">1 giờ</option><option value="1d">1 ngày</option><option value="1w">1 tuần</option>
        </select></label>
        {['1d','1w'].includes(horizon) && <label>Nội dung log<select value={view} onChange={e=>{setView(e.target.value);setOffset(0);}}>
          <option value="forecasts">Bản ghi dự báo</option><option value="measurements">{horizon==='1w'?'Số đo theo tuần':'Số đo theo ngày'}</option>
        </select></label>}
        <button className="primary" type="submit">Lọc log</button>
        <a className="secondary" href={csvUrl}>Tải CSV</a>
      </form>
      <div className="log-summary"><span>{loading?'Đang tải…':`Hiển thị ${first}–${last} / ${number(data.total,0)} bản ghi`}</span>
        <span>{horizon==='1w'?'Mỗi mốc là một tuần lịch · Thứ Hai–Chủ nhật':horizon==='1h'?'Mỗi mốc là trung bình của 6 mẫu trong một giờ':view==='forecasts'?'Lọc theo lúc ghi dự báo':'Múi giờ: Việt Nam (UTC+7)'}</span></div>
      {error && <div className="notice error">Không tải được log: {error}</div>}
      <div className="log-table-wrap"><table className="log-table">
        {view==='forecasts' ? <thead><tr><th>Lúc ghi dự báo</th><th>{horizon==='1w'?'Tuần dự báo':'Ngày dự báo'}</th><th>Turbine</th><th>{horizon==='1w'?'Dự báo TB tuần':'Dự báo TB ngày'}</th>
          <th>{horizon==='1w'?'Thực tế TB tuần':'Thực tế TB ngày'}</th><th>Ngày đầu vào</th><th>Loại</th><th>Gió thực (m/s)</th><th>Hướng gió thực (°)</th><th>Nhiệt độ thực (°C)</th></tr></thead> :
          <thead><tr><th>{horizon==='1w'?'Tuần':horizon==='1d'?'Ngày':horizon==='1h'?'Mốc giờ':'Thời gian'}</th><th>Turbine</th><th>{horizon==='1w'?'Thực tế TB tuần':horizon==='1d'?'Thực tế TB ngày':horizon==='1h'?'Thực tế TB giờ (kW)':'Công suất thực (kW)'}</th><th>{horizon==='1w'?'Dự báo TB tuần':horizon==='1d'?'Dự báo TB ngày':horizon==='1h'?'Dự báo TB +1 giờ (kW)':'Dự báo cùng thời điểm (kW)'}</th>
            <th>{horizon==='1h'?'Lần phát dự báo đầu':'Thời điểm phát dự báo'}</th><th>Gió (m/s)</th><th>Hướng gió (°)</th><th>Nhiệt độ (°C)</th>{horizon==='1w'&&<th>Số ngày thực tế</th>}</tr></thead>}
        <tbody>{data.rows.map((row,index)=><tr key={`${row.timestamp}-${row.turbine}-${index}`}>
          {view==='forecasts' ? <><td>{time(row.forecast_generated_at,true)}</td><td>{horizon==='1w'?<>{date(row.timestamp)}–{date(row.period_end)}<small> · {row.forecast_days}/7 ngày dự báo</small></>:date(row.forecast_target,true)}</td>
            <td>T{String(row.turbine).padStart(2,'0')}</td><td>{power(row.forecast_power_kw)}</td>
            <td>{power(row.active_power_kw)}</td><td>{date(row.forecast_origin,true)}</td>
            <td>{row.forecast_kind==='replay'?'Hồi cứu':'Live'}</td><td>{number(row.wind_speed_m_s,2)}</td>
            <td>{number(row.wind_direction_deg,2)}</td><td>{number(row.temperature_c,2)}</td></> :
            <><td>{horizon==='1w'?`${date(row.timestamp)}–${date(row.period_end)}`:horizon==='1d'?date(row.timestamp,true):time(row.timestamp,true)}</td><td>T{String(row.turbine).padStart(2,'0')}</td>
              <td>{power(row.active_power_kw)}</td><td>{power(row.forecast_power_kw)}</td>
              <td>{time(row.forecast_origin,true)}</td><td>{number(row.wind_speed_m_s,2)}</td>
              <td>{number(row.wind_direction_deg,2)}</td><td>{number(row.temperature_c,2)}</td>{horizon==='1w'&&<td>{row.actual_days}/7</td>}</>}
        </tr>)}</tbody>
      </table>{!error && !data.rows.length && <div className="log-empty">Không có bản ghi trong khoảng thời gian đã chọn.</div>}</div>
      <div className="log-pagination"><button className="secondary" disabled={offset===0||loading} onClick={()=>setOffset(Math.max(0,offset-PAGE_SIZE))}>Mới hơn</button>
        <button className="secondary" disabled={offset+PAGE_SIZE>=data.total||loading} onClick={()=>setOffset(offset+PAGE_SIZE)}>Cũ hơn</button></div>
    </section>
  </main>;
}
