import React from 'react';
import {power,time} from './format.js';

export default function TurbineChart({points=[]}) {
  const values=points.flatMap(p=>[p.actual,p.predicted]).filter(Number.isFinite);
  if(!values.length) return <div className="mini-empty">ChÆ°a cÃ³ lá»‹ch sá»­ 30 phÃºt</div>;
  const low=Math.min(...values), high=Math.max(...values);
  const padding=Math.max((high-low)*.15,10);
  const minimum=low-padding, span=high-low+padding*2;
  const first=Date.parse(points[0].timestamp), last=Date.parse(points.at(-1).timestamp);
  const x=p=>12+(Date.parse(p.timestamp)-first)/Math.max(last-first,1)*276;
  const y=value=>78-(value-minimum)/span*64;
  return <div className="mini-chart">
    <svg viewBox="0 0 300 106" role="img" aria-label="CÃ´ng suáº¥t thá»±c táº¿ vÃ  dá»± bÃ¡o trong 30 phÃºt gáº§n nháº¥t">
      {[25,50,78].map(v=><line key={v} x1="12" x2="288" y1={v} y2={v} stroke="#edf1f5"/>)}
      {[['actual','#2475d0'],['predicted','#778ba5']].map(([key,color])=><g key={key}>
        {points.slice(1).map((p,i)=>{
          const before=points[i];
          return Number.isFinite(p[key]) && Number.isFinite(before[key]) &&
            Date.parse(p.timestamp)-Date.parse(before.timestamp)===600000 ?
            <line key={p.timestamp} x1={x(before)} y1={y(before[key])} x2={x(p)} y2={y(p[key])}
              stroke={color} strokeWidth="2" strokeDasharray={key==='actual'?undefined:'5 4'}/> : null;
        })}
        {points.filter(p=>Number.isFinite(p[key])).map(p=><circle key={p.timestamp} cx={x(p)} cy={y(p[key])} r="3" fill="white" stroke={color} strokeWidth="1.5">
          <title>{time(p.timestamp)} Â· {key==='actual'?'Thá»±c táº¿':key==='experiment_predicted'?'LSTM thá»­ nghiá»‡m Â· dá»± bÃ¡o quÃ¡ khá»©':p.kind==='replay'?'Dá»± bÃ¡o há»“i cá»©u':'Dá»± bÃ¡o trÆ°á»›c Ä‘Ã³'}: {power(p[key])}</title>
        </circle>)}
      </g>)}
      <text x="12" y="100">{time(points[0].timestamp)}</text>
      <text x="288" y="100" textAnchor="end">{time(points.at(-1).timestamp)}</text>
    </svg>
  </div>;
}
