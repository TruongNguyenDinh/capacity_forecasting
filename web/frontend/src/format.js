export const number = (v, digits=0) => v == null || !Number.isFinite(v) ? '—' :
  new Intl.NumberFormat('vi-VN',{maximumFractionDigits:digits}).format(v);
export const power = (v) => v == null ? '—' : `${number(v)} kW`;
export const time = (v, full=false) => !v ? '—' : new Intl.DateTimeFormat('vi-VN',{
  timeZone:'Asia/Ho_Chi_Minh',hour:'2-digit',minute:'2-digit',hourCycle:'h23',
  ...(full ? {day:'2-digit',month:'2-digit',year:'numeric'} : {}),
}).format(new Date(v));
export const date = (v, full=false) => !v ? '—' : new Intl.DateTimeFormat('vi-VN',{
  timeZone:'Asia/Ho_Chi_Minh',day:'2-digit',month:'2-digit',
  ...(full ? {year:'numeric'} : {}),
}).format(new Date(v));
export const localInput = (v) => new Intl.DateTimeFormat('sv-SE',{
  timeZone:'Asia/Ho_Chi_Minh',year:'numeric',month:'2-digit',day:'2-digit',
  hour:'2-digit',minute:'2-digit',hourCycle:'h23',
}).format(new Date(v)).replace(' ','T');
export const signed = (v,digits=0) => v==null ? '—' : `${v>0?'+':''}${number(v,digits)}`;

export function summarize(rows, active, horizon='10m') {
  const sum = key => rows.length && rows.every(r=>Number.isFinite(r[key])) ? rows.reduce((s,r)=>s+r[key],0) : null;
  const mean = key => rows.length ? sum(key)/rows.length : null;
  const radians = rows.map(r=>r.wind_direction_deg*Math.PI/180);
  const direction = radians.length ? (Math.atan2(radians.reduce((a,r)=>a+Math.sin(r),0),radians.reduce((a,r)=>a+Math.cos(r),0))*180/Math.PI+360)%360 : null;
  const actualKey=['1d','1w'].includes(horizon)?'daily_active_power_kw':'active_power_kw';
  const matchedKey=horizon==='1h'?'matched_1h_power_kw':horizon==='1d'?'matched_1d_power_kw':horizon==='1w'?'matched_1w_power_kw':'matched_power_kw';
  const forecastKey=horizon==='1h'?'forecast_1h_power_kw':horizon==='1d'?'forecast_1d_power_kw':horizon==='1w'?'forecast_1w_mean_power_kw':'forecast_power_kw';
  return {actual:sum(actualKey), matched:active?sum(matchedKey):null,
    predicted:active?sum(forecastKey):null,
    experimentPredicted:active?sum('experiment_forecast_power_kw'):null, wind:mean('wind_speed_m_s'),
    temperature:mean('temperature_c'),direction,
    replay:active && rows.some(r=>(horizon==='1d'?r.matched_1d_kind:horizon==='1w'?r.matched_1w_kind:r.matched_kind)==='replay')};
}
