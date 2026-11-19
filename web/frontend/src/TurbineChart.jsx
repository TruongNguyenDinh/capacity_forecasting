import React from 'react';
import {power,time,date} from './format.js';

export default function TurbineChart({points=[],horizon='10m'}) {
  const dailyHorizon=['1d','1w'].includes(horizon);
  const values=points.flatMap(p=>[p.actual,p.predicted]).filter(Number.isFinite);
  if(!values.length) return <div className="mini-empty">Chưa có dữ liệu trong khung đang xem</div>;
  const low=Math.min(...values), high=Math.max(...values);
  const padding=Math.max((high-low)*.15,10);
  const minimum=low-padding, span=high-low+padding*2;
  const first=Date.parse(points[0].timestamp), last=Date.parse(points.at(-1).timestamp);
  const x=p=>12+(Date.parse(p.timestamp)-first)/Math.max(last-first,1)*276;
  const y=value=>78-(value-minimum)/span*64;
  return <div className="mini-chart">
    <svg viewBox="0 0 300 106" role="img" aria-label="Công suất thực tế và dự báo trong khung đang xem">
      {[25,50,78].map(v=><line key={v} x1="12" x2="288" y1={v} y2={v} stroke="#edf1f5"/>)}
      {[['actual','#2475d0'],['predicted','#778ba5']].map(([key,color])=><g key={key}>
        {points.slice(1).map((p,i)=>{
          const before=points[i];
          return Number.isFinite(p[key]) && Number.isFinite(before[key]) &&
            Date.parse(p.timestamp)-Date.parse(before.timestamp)===(dailyHorizon?86400000:600000) ?
            <line key={p.timestamp} x1={x(before)} y1={y(before[key])} x2={x(p)} y2={y(p[key])}
              stroke={color} strokeWidth="2" strokeDasharray={key==='actual'?undefined:'5 4'}/> : null;
        })}
        {points.filter(p=>Number.isFinite(p[key])).map(p=><circle key={p.timestamp} cx={x(p)} cy={y(p[key])} r="3" fill="white" stroke={color} strokeWidth="1.5">
          <title>{dailyHorizon?date(p.timestamp,true):time(p.timestamp,true)} · {key==='actual'?'Thực tế':p.kind==='replay'?'Dự báo hồi cứu':'Dự báo trước đó'}: {power(p[key])}</title>
        </circle>)}
      </g>)}
      <text x="12" y="100">{dailyHorizon?date(points[0].timestamp):time(points[0].timestamp)}</text>
      <text x="288" y="100" textAnchor="end">{dailyHorizon?date(points.at(-1).timestamp):time(points.at(-1).timestamp)}</text>
    </svg>
  </div>;
}
