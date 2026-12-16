import React,{useEffect,useRef,useState} from 'react';
import * as echarts from 'echarts/core';
import {LineChart} from 'echarts/charts';
import {GridComponent,TooltipComponent,LegendComponent,DataZoomComponent} from 'echarts/components';
import {CanvasRenderer} from 'echarts/renderers';
import {api} from './api.js';
import {number,time,date} from './format.js';

echarts.use([LineChart,GridComponent,TooltipComponent,LegendComponent,DataZoomComponent,CanvasRenderer]);

const MW=v=>v==null?'—':`${number(v/1000,2)} MW`;
const PCT=v=>v==null?'—':`${number(v,1)}%`;
const REF_NAMES={xgboost_daily_flat:'XGBoost 1 ngày đang chạy',persistence:'Giữ nguyên công suất',mean_last_7_days:'Trung bình 7 ngày trước'};

/** Rows comparing the trial with its reference, from validation, out-of-sample test and live. */
function comparisons(item,fit,window) {
  const rows=[];
  const add=(label,pair,refKey,note)=>{
    if(!pair) return;
    const trial=pair.trial_same_rows||pair.trial, ref=pair[refKey];
    if(trial) rows.push({label,trial,ref,refName:REF_NAMES[refKey]||item.compare_with,note});
  };
  const split=(source,label,note)=>{
    if(!source) return;
    if(source['D+1']) {add(`${label} · D+1`,source['D+1'],'xgboost_daily_flat',note);add(`${label} · D+2`,source['D+2'],'xgboost_daily_flat',note);}
    else add(label,source,Object.keys(source).find(k=>!['trial','issues','note','trial_same_rows'].includes(k)),note);
  };
  split(fit?.validation?.[item.id],`Kiểm định ${fit?`${date(`${fit.validation_window[0]}T00:00:00+07:00`)}–${date(`${fit.validation_window[1]}T00:00:00+07:00`)}`:''}`,
    'Dữ liệu lịch sử sau mốc dựng đường cong; dùng để chọn phương án.');
  split(item.backtest&&item.backtest.note?null:item.backtest,`Kiểm tra độc lập ${window?`${date(`${window[0]}T00:00:00+07:00`)}–${date(`${window[1]}T00:00:00+07:00`)}`:''}`,
    'SCADA live, chưa dùng cho việc chọn phương án.');
  if(item.live?.trial?.count) rows.push({label:'Live (từ khi bắt đầu thử nghiệm)',trial:item.live.trial_same_rows?.count?item.live.trial_same_rows:item.live.trial,
    ref:item.live.comparator,refName:item.compare_with,note:'Số liệu thực của đợt thử nghiệm.'});
  return rows;
}

function verdict(rows) {
  const last=[...rows].reverse().find(r=>r.trial?.count&&r.ref?.count);
  if(!last) return {className:'pending',text:'Chưa đủ dữ liệu'};
  const gain=100*(1-last.trial.mae_kw/last.ref.mae_kw);
  return gain>=1?{className:'good',text:`Tốt hơn ${number(gain,1)}%`}:gain>-1?{className:'neutral',text:'Tương đương'}:{className:'bad',text:`Kém hơn ${number(-gain,1)}%`};
}

const DAY=d=>date(`${d}T00:00:00+07:00`);

/** NSMO scoring (QĐ 1022, Điều 16–18): MAPE per day vs requirement, monthly like the Mục 6 template. */
function NsmoBlock({item,window}) {
  const n=item.nsmo, b=item.backtest_nsmo;
  const months={};
  n.days.forEach(d=>{const m=d.day.slice(0,7);(months[m]??=[]).push(d);});
  return <div className="devlog-nsmo">
    <h3>Chấm điểm theo NSMO <small>yêu cầu MAPE ≤ {number(n.threshold,1)}%/ngày</small></h3>
    <div className="admin-table-wrap"><table className="admin-table devlog-table"><thead><tr><th>Giai đoạn</th><th>Số ngày đánh giá</th><th>Số ngày đạt</th><th>MAPE trung bình</th><th>Đối chiếu</th></tr></thead><tbody>
      {b?.days>0&&<tr><td><strong>Kiểm tra độc lập {window?`${DAY(window[0])}–${DAY(window[1])}`:''}</strong><small>SCADA live, mỗi chu kỳ lấy giá trị đã chốt</small></td>
        <td>{b.days}</td><td className={b.passed===b.days?'gain':''}>{b.passed}/{b.days}</td><td>{PCT(b.mape)}</td>
        <td>{b.reference}: đạt {b.reference_passed}/{b.days}, MAPE {PCT(b.reference_mape)}</td></tr>}
      {Object.entries(months).map(([m,days])=>{const judged=days.filter(d=>d.evaluated);const passed=judged.filter(d=>d.passed).length;
        const published=days.filter(d=>d.published_on_time===d.periods).length;
        return <tr key={m}><td><strong>Live tháng {m.slice(5)}/{m.slice(0,4)}</strong><small>Công bố đủ, đúng hạn: {published}/{days.length} ngày</small></td>
          <td>{judged.length}</td><td className={judged.length&&passed===judged.length?'gain':passed<judged.length?'loss':''}>{passed}/{judged.length}</td>
          <td>{judged.length?PCT(judged.reduce((s,d)=>s+d.mape,0)/judged.length):'—'}</td><td>—</td></tr>;})}
      {!n.days.length&&!b?.days&&<tr><td colSpan="5" className="muted">Chưa có ngày nào đủ điều kiện đánh giá.</td></tr>}
    </tbody></table></div>
    {n.days.length>0&&<details className="devlog-days"><summary>Chi tiết từng ngày (live)</summary>
      <div className="admin-table-wrap"><table className="admin-table devlog-table"><thead><tr><th>Ngày</th><th>Chu kỳ có SCADA</th><th>Công bố đúng hạn</th><th>MAPE (NSMO)</th><th>MAPE giá trị dự báo</th><th>A ngày dự báo / thực tế</th><th>Kết quả</th></tr></thead><tbody>
        {n.days.map(d=><tr key={d.day}><td>{DAY(d.day)}</td><td>{d.measured}/{d.periods}</td>
          <td>{d.published_on_time??0}/{d.periods}{d.from_day_ahead?<small>{d.from_day_ahead} chu kỳ lấy từ bản tin ngày tới</small>:null}</td>
          <td>{d.mape==null?'—':PCT(d.mape)}</td><td>{d.mape_values==null?'—':PCT(d.mape_values)}</td>
          <td>{d.energy_forecast_mwh==null?'—':number(d.energy_forecast_mwh,1)} / {d.energy_actual_mwh==null?'—':number(d.energy_actual_mwh,1)} MWh</td>
          <td className={!d.evaluated?'':d.passed?'gain':'loss'}>{!d.evaluated?'Thiếu SCADA':d.passed?'Đạt':'Không đạt'}</td></tr>)}
      </tbody></table></div>
      <p className="muted">Chu kỳ không có giá trị công bố đúng hạn tính APE = 100% (Điều 17.1). MAPE giá trị dự báo bỏ qua yếu tố đúng hạn, chỉ để xem chất lượng dự báo.</p></details>}
  </div>;
}

function DetailChart({points=[]}) {
  const node=useRef(null),chart=useRef(null);
  useEffect(()=>{chart.current=echarts.init(node.current);const o=new ResizeObserver(()=>chart.current?.resize());o.observe(node.current);
    return()=>{o.disconnect();chart.current?.dispose();};},[]);
  useEffect(()=>{
    const line=(name,key,color,extra={})=>({name,type:'line',connectNulls:false,showSymbol:false,itemStyle:{color},
      lineStyle:{width:2,...(extra.lineStyle||{})},step:extra.step,data:points.map(p=>[Date.parse(p.timestamp),p[key]])});
    chart.current?.setOption({
      grid:{left:64,right:24,top:30,bottom:80},tooltip:{trigger:'axis',confine:true,
        valueFormatter:v=>v==null?'—':`${number(v)} kW`},
      legend:{bottom:0,textStyle:{color:'#586b80'}},
      xAxis:{type:'time',axisLabel:{formatter:v=>time(v),color:'#7c8a9b'}},
      yAxis:{type:'value',name:'kW',axisLabel:{formatter:v=>number(v),color:'#7c8a9b'},splitLine:{lineStyle:{color:'#edf1f5'}}},
      dataZoom:[{type:'inside'},{type:'slider',bottom:30,height:18}],
      series:[line('Thực tế (trung bình chu kỳ)','actual','#2475d0',{step:'start'}),
        line('Bản thử nghiệm','trial','#c2378f',{step:'start',lineStyle:{type:[6,4]}}),
        line('Đối chiếu','comparator','#9aabc0',{step:'start',lineStyle:{type:'dotted'}})],
    },{replaceMerge:['series']});
  },[points]);
  return <div className="devlog-chart" ref={node}/>;
}

export default function DeveloperLog() {
  const [data,setData]=useState(null),[error,setError]=useState('');
  const [selected,setSelected]=useState('nsmo_day'),[days,setDays]=useState(3),[detail,setDetail]=useState(null),[detailError,setDetailError]=useState('');
  useEffect(()=>{const load=()=>api('/api/admin/trials').then(setData).catch(e=>setError(e.message));load();
    const timer=setInterval(load,60000);return()=>clearInterval(timer);},[]);
  useEffect(()=>{setDetail(null);setDetailError('');
    api(`/api/admin/trials/detail?trial=${selected}&days=${days}`).then(setDetail).catch(e=>setDetailError(e.message));},[selected,days]);
  if(error) return <div className="notice error">{error}</div>;
  if(!data) return <section className="panel admin-section"><p className="muted"><span className="loader"/>Đang tải nhật ký thử nghiệm…</p></section>;
  const fit=data.fit, end=data.end_date;
  const remaining=Math.ceil((Date.parse(`${end}T23:59:59+07:00`)-Date.parse(data.now))/86400000);
  return <>
    <section className="panel admin-section devlog-head">
      <div className="devlog-badge">BẢN THỬ NGHIỆM</div>
      <h2>Bản tin công suất dự báo theo quy định Portal NSMO</h2>
      <div className="devlog-facts">
        <div><small>Trạng thái</small><strong className={data.closed?'closed':'running'}>{data.closed?'Đã đóng thử nghiệm':'Đang thử nghiệm'}</strong></div>
        <div><small>Ngày thử nghiệm (bắt đầu)</small><strong>{data.started_at?date(data.started_at,true):'Chưa phát hành bản tin nào'}</strong></div>
        <div><small>Ngày đóng thử nghiệm</small><strong>{date(`${end}T00:00:00+07:00`,true)}</strong>{!data.closed&&<em>còn {Math.max(remaining,0)} ngày</em>}</div>
        <div><small>Ảnh hưởng tới bản đang triển khai</small><strong>Không. Chạy song song, chỉ để đánh giá</strong></div>
      </div>
      <p className="muted">{data.method}</p>
      {data.rules&&<p className="muted">Sai số theo NSMO: APE mỗi chu kỳ = |P dự báo − P thực tế| / Pđm × 100%, MAPE = trung bình APE trong ngày ({data.rules.method_source}). Yêu cầu: {data.rules.threshold_source}. Pđm đang dùng: {number(data.rules.capacity_mw,1)} MW (16 × 3,1 MW, <strong>chưa xác nhận với công suất được công nhận COD</strong>). Chưa loại trừ các chu kỳ bị điều độ giảm công suất hoặc sự cố lưới (Điều 17.5) vì chưa có dữ liệu lệnh điều độ.</p>}
      {fit&&<p className="muted">Đường cong dựng trên dữ liệu trước {date(`${fit.curves_fitted_before}T00:00:00+07:00`,true)}; chọn phương án trên giai đoạn {date(`${fit.validation_window[0]}T00:00:00+07:00`,true)} – {date(`${fit.validation_window[1]}T00:00:00+07:00`,true)}; kiểm tra độc lập trên SCADA live. Không train lại mô hình XGBoost.</p>}
    </section>
    {data.trials.map(item=>{const rows=comparisons(item,fit,data.backtest_window);const v=verdict(rows);
      return <section className="panel admin-section devlog-trial" key={item.id}>
        <div className="section-top"><div><div className="eyebrow">THỬ NGHIỆM · {item.period_minutes} PHÚT · PHÁT HÀNH {item.issue.toUpperCase()}</div><h2>{item.name}</h2></div>
          <span className={`devlog-verdict ${v.className}`}>{v.text}</span></div>
        <p className="muted">{item.scope} Đối chiếu với: {item.compare_with}.</p>
        <div className="devlog-facts small">
          <div><small>Bản tin gần nhất</small><strong>{item.latest_issue?time(item.latest_issue,true):'—'}</strong></div>
          <div><small>Khoảng dự báo của bản tin đó</small><strong>{item.latest_targets?`${time(item.latest_targets[0],true)} → ${time(item.latest_targets[1],true)}`:'—'}</strong></div>
          <div><small>Số bản tin / đúng hạn</small><strong>{item.punctuality.issues} / {item.punctuality.on_time}</strong></div>
        </div>
        <div className="admin-table-wrap"><table className="admin-table devlog-table"><thead><tr><th>Giai đoạn</th><th>Số chu kỳ</th><th>MAE thử nghiệm</th><th>nMAE</th><th>RMSE</th><th>Lệch TB</th><th>MAE đối chiếu</th><th>Chênh</th></tr></thead>
          <tbody>{rows.length?rows.map(r=>{const gain=r.ref?.mae_kw?100*(1-r.trial.mae_kw/r.ref.mae_kw):null;
            return <tr key={r.label} title={r.note}><td><strong>{r.label}</strong><small>{r.note}</small></td><td>{number(r.trial.count)}</td><td>{MW(r.trial.mae_kw)}</td>
              <td>{PCT(r.trial.nmae_percent)}</td><td>{MW(r.trial.rmse_kw)}</td><td>{r.trial.bias_kw==null?'—':`${r.trial.bias_kw>0?'+':''}${number(r.trial.bias_kw/1000,2)} MW`}</td>
              <td>{MW(r.ref?.mae_kw)}<small>{r.refName}</small></td><td className={gain==null?'':gain>=0?'gain':'loss'}>{gain==null?'—':`${gain>=0?'tốt hơn':'kém hơn'} ${number(Math.abs(gain),1)}%`}</td></tr>;})
            :<tr><td colSpan="8" className="muted">Chưa có số liệu.</td></tr>}</tbody></table></div>
        {item.backtest?.note&&<p className="muted">{item.backtest.note}</p>}
        <NsmoBlock item={item} window={data.backtest_window}/>
      </section>;})}
    <section className="panel admin-section">
      <div className="section-top"><div><div className="eyebrow">BIỂU ĐỒ THEO CHU KỲ</div><h2>Thực tế · bản thử nghiệm · đối chiếu</h2></div>
        <div className="devlog-controls"><select value={selected} onChange={e=>setSelected(e.target.value)}>{data.trials.map(t=><option key={t.id} value={t.id}>{t.name}</option>)}</select>
          <select value={days} onChange={e=>setDays(Number(e.target.value))}>{[1,3,7,14].map(d=><option key={d} value={d}>{d} ngày gần nhất + dự báo</option>)}</select></div></div>
      {detailError?<div className="notice error">{detailError}</div>:!detail?<p className="muted">Đang tải…</p>:<>
        <DetailChart points={detail.points}/>
        <p className="muted">Mỗi chu kỳ dùng giá trị được tính là đã công bố: ngày tới lấy bản phát hành trước 08:30 hôm trước; chu kỳ tới lấy bản gần nhất phát hành trước chu kỳ ≥ 5 phút (không có thì lấy bản tin ngày tới); tuần tới lấy bản phát hành thứ Ba tuần trước. Thực tế là trung bình công suất trong chu kỳ, nội suy từ SCADA 10 phút.</p></>}
    </section>
  </>;
}
