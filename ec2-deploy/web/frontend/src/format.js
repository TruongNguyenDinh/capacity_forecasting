export const number = (v, digits=0) => v == null || !Number.isFinite(v) ? '—' :
  new Intl.NumberFormat('vi-VN',{maximumFractionDigits:digits}).format(v);
export const power = (v) => v == null ? '—' : `${number(v)} kW`;
export const time = (v, full=false) => !v ? '—' : new Intl.DateTimeFormat('vi-VN',{
  timeZone:'Asia/Ho_Chi_Minh',hour:'2-digit',minute:'2-digit',hourCycle:'h23',
  ...(full ? {day:'2-digit',month:'2-digit',year:'numeric'} : {}),
}).format(new Date(v));
export const localInput = (v) => new Intl.DateTimeFormat('sv-SE',{
  timeZone:'Asia/Ho_Chi_Minh',year:'numeric',month:'2-digit',day:'2-digit',
  hour:'2-digit',minute:'2-digit',hourCycle:'h23',
}).format(new Date(v)).replace(' ','T');
export const signed = (v,digits=0) => v==null ? '—' : `${v>0?'+':''}${number(v,digits)}`;

export function summarize(rows, active) {
  const sum = key => rows.length && rows.every(r=>Number.isFinite(r[key])) ? rows.reduce((s,r)=>s+r[key],0) : null;
  const mean = key => rows.length ? sum(key)/rows.length : null;
  const radians = rows.map(r=>r.wind_direction_deg*Math.PI/180);
  const direction = radians.length ? (Math.atan2(radians.reduce((a,r)=>a+Math.sin(r),0),radians.reduce((a,r)=>a+Math.cos(r),0))*180/Math.PI+360)%360 : null;
  return {actual:sum('active_power_kw'), matched:active?sum('matched_power_kw'):null,
    predicted:active?sum('forecast_power_kw'):null,
    experimentPredicted:active?sum('experiment_forecast_power_kw'):null, wind:mean('wind_speed_m_s'),
    temperature:mean('temperature_c'),direction,
    replay:active && rows.some(r=>r.matched_kind==='replay')};
}
