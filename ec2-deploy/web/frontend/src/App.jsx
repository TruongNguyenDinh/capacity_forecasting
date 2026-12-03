import React, {useEffect, useMemo, useState} from 'react';
import PowerChart from './PowerChart.jsx';
import TurbineChart from './TurbineChart.jsx';
import {number,power,time,localInput,signed,summarize} from './format.js';

function Donut({actual, predicted, replay, origin}) {
  const valid=actual!=null && predicted!=null && actual>=0 && predicted>=0;
  const total=valid?actual+predicted:0;
  const delta=total>0?(predicted-actual)/total*100:null;
  const share=total>0?actual/total*100:0;
  const tone=delta>0?'positive':delta<0?'negative':'neutral';
  return <div className="comparison panel">
    <div className="eyebrow">SO SÃNH CÃ™NG THá»œI ÄIá»‚M <span>{time(origin)}</span></div>
    <div className="comparison-body">
      <div className={`donut ${tone}`} style={{background:total>0?`conic-gradient(#2475d0 0% ${share}%, #ed9136 ${share}% 100%)`:'#e5eaf0'}}
        role="img" aria-label={`Thá»±c táº¿ ${power(actual)}, dá»± bÃ¡o ${power(predicted)}, chÃªnh lá»‡ch ${signed(delta,2)} pháº§n trÄƒm`}>
        <div><strong>{delta==null?'â€”':`${signed(delta,2)}%`}</strong><small>ChÃªnh lá»‡ch / tá»•ng</small>
          <small>{valid?`${signed(predicted-actual)} kW`:'Chá» dá»± bÃ¡o'}</small></div>
      </div>
      <div className="comparison-legend"><p><i className="dot blue"/>Thá»±c táº¿<strong>{power(actual)}</strong><small>{total>0?`${number(share,2)}%`:'â€”'}</small></p>
        <p><i className="dot orange"/>Dá»± bÃ¡o {replay?'há»“i cá»©u':''}<strong>{power(predicted)}</strong><small>{total>0?`${number(100-share,2)}%`:'â€”'}</small></p></div>
    </div>
  </div>;
}

export default function App() {
  const [message,setMessage]=useState(null),[connected,setConnected]=useState(false);
  const [horizon,setHorizon]=useState('10m'),[turbine,setTurbine]=useState(0);
  const [mode,setMode]=useState('live'),[duration,setDuration]=useState(2);
  const [from,setFrom]=useState(''),[to,setTo]=useState('');
  const [history,setHistory]=useState(null),[historyError,setHistoryError]=useState('');
  const [loading,setLoading]=useState(false),[clock,setClock]=useState(Date.now());
  const [cardHistory,setCardHistory]=useState(null),[cardError,setCardError]=useState('');
  useEffect(()=>{
    const events=new EventSource('/api/events');
    events.addEventListener('snapshot',event=>{setMessage(JSON.parse(event.data));setConnected(true);});
    events.onerror=()=>setConnected(false);
    const timer=setInterval(()=>setClock(Date.now()),15000);
    return ()=>{events.close();clearInterval(timer);};
  },[]);
  const snapshot=message?.snapshot;
  const model=snapshot?.horizons?.find(h=>h.id===horizon);
  const active=horizon==='10m' && !!model?.active;
  const origin=snapshot?.origin;
  const range=useMemo(()=>{
    if(mode==='history') return {start:from?`${from}:00+07:00`:null,end:to?`${to}:00+07:00`:null};
    if(!origin) return {};
    return {start:new Date(Date.parse(origin)-duration*3600000).toISOString(),
      end:new Date(Date.parse(origin)+(active?600000:0)).toISOString()};
  },[mode,from,to,origin,duration,active]);
  const revision=snapshot?.status?.last_success;
  const generated=snapshot?.generated_at;
  useEffect(()=>{
    if(!origin) return;
    const controller=new AbortController();
    setCardHistory(null);setCardError('');
    const query=new URLSearchParams({start:new Date(Date.parse(origin)-1800000).toISOString(),
      end:origin,horizon,turbine_series:'1'});
    fetch(`/api/history?${query}`,{signal:controller.signal}).then(async response=>{
      const result=await response.json();if(!response.ok)throw new Error(result.error);return result;
    }).then(setCardHistory).catch(error=>{if(error.name!=='AbortError')setCardError(error.message);});
    return ()=>controller.abort();
  },[origin,horizon,generated]);
  useEffect(()=>{
    if(!range.start || !range.end) return;
    const span=Date.parse(range.end)-Date.parse(range.start);
    if(!Number.isFinite(span) || span<0 || span>7*86400000){setHistoryError('Chá»n khoáº£ng thá»i gian há»£p lá»‡, tá»‘i Ä‘a 7 ngÃ y.');return;}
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
  const values=summarize(selected,active);
  const change=values.predicted!=null && values.actual!=null?values.predicted-values.actual:null;
  const age=origin?Math.max(0,(clock-Date.parse(origin))/60000):null;
  const status=snapshot?.status || {};
  const warning=message?.service_error || status.sync_error || status.inference_error;
  function showHistory() {
    if(origin && !from){setFrom(localInput(new Date(Date.parse(origin)-2*3600000)));setTo(localInput(origin));}
    setMode('history');
  }
  const exportUrl=kind=>`/api/export?${new URLSearchParams({...range,turbine,horizon,kind})}`;
  return <div className="app-shell">
    <header className="header"><div className="brand"><span className="brand-mark">â†—</span><div>WIND FARM<small>CAPACITY FORECAST</small></div></div>
      <div className="header-right"><span className={`connection ${connected?'online':''}`}><i/>{connected?'ÄÃ£ káº¿t ná»‘i':'Äang káº¿t ná»‘i láº¡i'}</span><span className="timezone">Giá» Viá»‡t Nam Â· UTC+7</span></div>
    </header>
    <main>
      <div className="heading"><div><div className="eyebrow">TRUNG TÃ‚M GIÃM SÃT</div><h1>Dá»± bÃ¡o cÃ´ng suáº¥t</h1><p>Theo dÃµi nhÃ  mÃ¡y, Ä‘á»‘i chiáº¿u dá»± bÃ¡o vÃ  xem láº¡i lá»‹ch sá»­ váº­n hÃ nh.</p></div>
        <label className="scope-label">Pháº¡m vi hiá»ƒn thá»‹<select value={turbine} onChange={e=>{setTurbine(Number(e.target.value));setHistory(null);}}>
          <option value={0}>ToÃ n bá»™ nhÃ  mÃ¡y Â· 16 turbine</option>{Array.from({length:16},(_,i)=><option value={i+1} key={i}>Turbine {String(i+1).padStart(2,'0')}</option>)}
        </select></label></div>
      <nav className="tabs" aria-label="NgÆ°á»¡ng dá»± bÃ¡o">{[['10m','10 phÃºt','LSTM'],['1h','1 giá»','TFT'],['1w','1 tuáº§n','TFT']].map(([id,label,name])=><button key={id} className={horizon===id?'active':''} onClick={()=>{setHorizon(id);setHistory(null);}}>{label}<span>{name}{id!=='10m'?' Â· ChÆ°a káº¿t ná»‘i':''}</span></button>)}</nav>
      {warning && <div className="notice error">Nguá»“n Ä‘ang gáº·p lá»—i: {warning}. Há»‡ thá»‘ng tá»± thá»­ láº¡i; dá»¯ liá»‡u Ä‘Ã£ lÆ°u váº«n hiá»ƒn thá»‹.</div>}
      {age>20 && <div className="notice">Máº«u gáº§n nháº¥t Ä‘Ã£ {Math.floor(age)} phÃºt. Dá»± bÃ¡o hiá»ƒn thá»‹ gáº¯n vá»›i má»‘c dá»¯ liá»‡u cÅ©; há»‡ thá»‘ng Ä‘ang chá» máº«u má»›i.</div>}
      {!active && <div className="notice">{model?.model || 'TFT'} {horizon}: chÆ°a káº¿t ná»‘i suy luáº­n trá»±c tiáº¿p. CÃ¡c sá»‘ Ä‘o SCADA vÃ  lá»‹ch sá»­ váº«n Ä‘Æ°á»£c cáº­p nháº­t.</div>}
      {!rows.length ? <div className="empty panel"><span className="loader"/>Äang Ä‘á»c dá»¯ liá»‡u Ä‘Ã£ lÆ°u vÃ  Ä‘á»“ng bá»™ cloudâ€¦</div> : <>
        <div className="overview">
          <Donut actual={values.actual} predicted={values.matched} replay={values.replay} origin={origin}/>
          <div className="forecast-panel panel"><div className="eyebrow">CÃ”NG SUáº¤T Dá»° BÃO {active?'+10 PHÃšT':''}</div><div className="big-number">{number(values.predicted)} <span>kW</span></div>
            <div className={`change ${change>0?'positive':change<0?'negative':''}`}>{signed(change)} kW <small>so vá»›i {time(origin)}</small></div>
            {false && active && model?.experiment_active && <div className="experiment-forecast"><span><i/>LSTM thá»­ nghiá»‡m Â· +10 phÃºt</span><strong>{power(values.experimentPredicted)}</strong></div>}
            <div className="forecast-clock"><div>Äáº§u vÃ o<strong>{time(origin)}</strong></div><span>â†’</span><div>Dá»± bÃ¡o cho<strong>{active?time(snapshot.target):'â€”'}</strong></div></div>
            <small className="muted">{active && snapshot.generated_at?`ÄÃ£ tÃ­nh lÃºc ${time(snapshot.generated_at,true)}`:status.inference_status==='waiting_history'?`Äang thu tháº­p: ${status.available_points || 0}/${status.required_points || 145} máº«u`:'Äang chá» káº¿t quáº£ dá»± bÃ¡o'}</small>
          </div>
          <div className="weather panel"><div className="eyebrow">ÄIá»€U KIá»†N Váº¬N HÃ€NH</div>
            <div><span>GiÃ³ trung bÃ¬nh</span><strong>{number(values.wind,1)} <small>m/s</small></strong></div>
            <div><span>HÆ°á»›ng giÃ³</span><strong>{number(values.direction)}Â°</strong></div>
            <div><span>Nhiá»‡t Ä‘á»™</span><strong>{number(values.temperature,1)} <small>Â°C</small></strong></div>
            <small className="muted">Máº«u {time(origin,true)}</small>
          </div>
        </div>
        <section className="panel chart-panel"><div className="section-top"><div><div className="eyebrow">CÃ”NG SUáº¤T THEO THá»œI GIAN</div><h2>{turbine?`Turbine ${String(turbine).padStart(2,'0')}`:'ToÃ n bá»™ nhÃ  mÃ¡y'}</h2></div>
          <div className="segmented"><button className={mode==='live'?'chosen':''} onClick={()=>setMode('live')}>Trá»±c tiáº¿p</button><button className={mode==='history'?'chosen':''} onClick={showHistory}>Lá»‹ch sá»­</button></div></div>
          <div className="chart-controls">{mode==='live'?<label>Khung hiá»ƒn thá»‹<select value={duration} onChange={e=>setDuration(Number(e.target.value))}><option value={2}>2 giá» gáº§n nháº¥t</option><option value={6}>6 giá» gáº§n nháº¥t</option><option value={24}>24 giá» gáº§n nháº¥t</option></select></label>:<>
            <label>Tá»«<input type="datetime-local" step="600" value={from} onChange={e=>setFrom(e.target.value)}/></label><label>Äáº¿n<input type="datetime-local" step="600" value={to} onChange={e=>setTo(e.target.value)}/></label>
          </>}<span className="muted">{loading?'Äang cáº­p nháº­tâ€¦':'Cuá»™n Ä‘á»ƒ thu phÃ³ng Â· KÃ©o thanh dÆ°á»›i Ä‘á»ƒ tua'}</span></div>
          {historyError && <div className="notice error">{historyError}</div>}
          <PowerChart points={history?.points || []} origin={origin}/>
          {history && !history.points.some(p=>p.actual!=null || p.predicted!=null) && <p className="muted">ChÆ°a cÃ³ báº£n ghi trong khoáº£ng Ä‘Ã£ chá»n.</p>}
          <div className="accuracy"><span>ÄÃ¡nh giÃ¡ dá»± bÃ¡o Ä‘Ã£ ghi <small>cÃ¹ng thá»i Ä‘iá»ƒm Â· khung Ä‘ang xem</small></span>
            <div>MAE Â· chÃ­nh<strong>{power(history?.metrics.mae)}</strong></div><div>MAE Â· thá»­ nghiá»‡m<strong>{power(history?.metrics.experiment_mae)}</strong></div>
            <div>MAPE Â· chÃ­nh<strong>{number(history?.metrics.mape,2)}%</strong></div><div>MAPE Â· thá»­ nghiá»‡m<strong>{number(history?.metrics.experiment_mape,2)}%</strong></div>
            <div>Má»‘c Â· chÃ­nh<strong>{history?.metrics.count ?? 0}</strong></div><div>Má»‘c Â· thá»­ nghiá»‡m<strong>{history?.metrics.experiment_count ?? 0}</strong></div>
          </div><p className="chart-note">Dá»± bÃ¡o LSTM thá»­ nghiá»‡m hiá»ƒn thá»‹ mÃ u tÃ­m: nÃ©t Ä‘á»©t á»Ÿ cÃ¡c má»‘c quÃ¡ khá»©, nÃ©t liá»n á»Ÿ dá»± bÃ¡o tiáº¿p theo. Dá»± bÃ¡o há»“i cá»©u cá»§a LSTM chÃ­nh hiá»ƒn thá»‹ mÃ u xÃ¡m nÃ©t Ä‘á»©t. Chá»‰ sá»‘ Ä‘Æ°á»£c tÃ­nh riÃªng theo tá»«ng mÃ´ hÃ¬nh táº¡i má»‘c cÃ³ dá»¯ liá»‡u thá»±c táº¿; MAPE bá» qua má»‘c thá»±c táº¿ báº±ng 0. Khoáº£ng thiáº¿u dá»¯ liá»‡u Ä‘Æ°á»£c Ä‘á»ƒ trá»‘ng.</p>
        </section>
        <div className="section-top turbine-heading"><div><div className="eyebrow">CHI TIáº¾T Váº¬N HÃ€NH</div><h2>{turbine?'ThÃ´ng sá»‘ turbine':'16 turbine Â· cÃ¹ng má»™t nguá»“n dá»¯ liá»‡u'}</h2></div>{turbine>0 && <button className="secondary" onClick={()=>setTurbine(0)}>Xem táº¥t cáº£ turbine</button>}</div>
        <section className="turbine-grid">{selected.map(row=>{
          const future=active?row.forecast_power_kw:null;
          const delta=future!=null?future-row.active_power_kw:null;
          return <button className="panel turbine-card" key={row.turbine} onClick={()=>setTurbine(row.turbine)}>
            <div className="turbine-top"><span>T{String(row.turbine).padStart(2,'0')}</span><small>30 phÃºt gáº§n nháº¥t</small></div>
            <div className="turbine-future"><div><small>Dá»± bÃ¡o tÆ°Æ¡ng lai Â· {active?time(snapshot.target):'â€”'}</small><strong>{power(future)}</strong></div>
              <span title="Dá»± bÃ¡o tÆ°Æ¡ng lai trá»« cÃ´ng suáº¥t thá»±c táº¿ hiá»‡n táº¡i" className={`delta-circle ${delta>0?'positive':delta<0?'negative':'neutral'}`}>{signed(delta)}<small>kW</small></span></div>
            {false && active && model?.experiment_active && <div className="experiment-turbine"><span>LSTM thá»­ nghiá»‡m Â· +10m</span><strong>{power(row.experiment_forecast_power_kw)}</strong></div>}
            <div className="turbine-comparison"><div><small>Thá»±c táº¿ Â· {time(origin)}</small><strong>{power(row.active_power_kw)}</strong></div>
              <div><small>{row.matched_kind==='replay'?'Dá»± bÃ¡o há»“i cá»©u':'Dá»± bÃ¡o trÆ°á»›c Ä‘Ã³'} Â· {time(origin)}</small><strong>{power(active?row.matched_power_kw:null)}</strong></div></div>
            {cardError?<div className="mini-empty">KhÃ´ng táº£i Ä‘Æ°á»£c lá»‹ch sá»­: {cardError}</div>:!cardHistory?<div className="mini-empty">Äang táº£i biá»ƒu Ä‘á»“â€¦</div>:<TurbineChart points={cardHistory.turbines?.[row.turbine] || []}/>}
          </button>;
        })}</section>
        <section className="panel log-panel"><div><h2>Lá»‹ch sá»­ Ä‘Æ°á»£c ghi tá»± Ä‘á»™ng</h2><p>Sá»‘ Ä‘o vÃ  dá»± bÃ¡o lÆ°u trÃªn á»• Ä‘Ä©a trong 45 ngÃ y. Táº£i CSV theo khung thá»i gian Ä‘ang xem.</p><small>Äá»“ng bá»™ thÃ nh cÃ´ng: {time(status.last_success,true)} Â· Log tá»« {time(snapshot.bounds?.[0],true)}</small></div>
          <div className="export-actions">{range.start && range.end && <><a className="secondary" href={exportUrl('scada')}>â†“ CSV sá»‘ Ä‘o</a><a className="secondary" href={exportUrl('forecasts')}>â†“ CSV dá»± bÃ¡o</a></>}</div></section>
      </>}
      <footer>Wind Farm Forecast <span>SCADA â†’ LSTM â†’ dá»± bÃ¡o +10 phÃºt</span></footer>
    </main>
  </div>;
}
