import React, {useEffect, useRef} from 'react';
import * as echarts from 'echarts/core';
import {LineChart} from 'echarts/charts';
import {GridComponent,TooltipComponent,LegendComponent,DataZoomComponent} from 'echarts/components';
import {CanvasRenderer} from 'echarts/renderers';
import {number,time,date} from './format.js';

echarts.use([LineChart,GridComponent,TooltipComponent,LegendComponent,DataZoomComponent,CanvasRenderer]);

export default function PowerChart({points=[], origin, horizon='10m'}) {
  const node = useRef(null), chart = useRef(null);
  useEffect(()=>{
    chart.current=echarts.init(node.current);
    const observer=new ResizeObserver(()=>chart.current?.resize());
    observer.observe(node.current);
    return ()=>{observer.disconnect(); chart.current?.dispose(); chart.current=null;};
  },[]);
  useEffect(()=>{
    const cutoff=Date.parse(origin);
    const modelName=horizon==='10m'?'LSTM':'TFT';
    const lead=horizon==='10m'?'+10m':horizon==='1h'?'+1h':horizon==='1d'?'+1d':'+1w';
    const dailyHorizon=['1d','1w'].includes(horizon);
    const cadence=horizon==='1h'?3600000:dailyHorizon?86400000:600000;
    // The 1h TFT predicts six ten-minute steps. For an hourly view, keep only
    // the +60m lead and show historical/actual points once per hour, aligned
    // to the current sample's minute so the lines compare the same instants.
    const visiblePoints=horizon==='1h'
      ? points.filter(point=>{
        const offset=Date.parse(point.timestamp)-cutoff;
        if (offset>0) return offset%cadence===0;
        return offset%cadence===0;
      })
      : points;
    const category=p=>p.kind==='replay'?'replay':(Date.parse(p.timestamp)>cutoff?'future':'past');
    const series = [
      {name:'Thực tế',color:'#2475d0',key:'actual'},
      {name:`${modelName} · dự báo quá khứ`,color:'#778ba5',key:'predicted',kind:'past'},
      {name:`${modelName} · dự báo tương lai (${lead})`,color:'#ed9136',key:'predicted',kind:'future'},
      {name:`${modelName} · dự báo hồi cứu`,color:'#9aabc0',key:'predicted',kind:'replay'},
    ];
    // Separate provenance styles must still meet at adjacent forecast points.
    // Use real endpoints only; never bridge an absent ten-minute sample.
    const actualAnchor=visiblePoints.find(point=>Date.parse(point.timestamp)===cutoff && point.actual!=null);
    const firstFuture=visiblePoints.find(point=>Date.parse(point.timestamp)>cutoff && point.predicted!=null);
    // Daily forecasts continue from the last forecast value. The actual value
    // remains a separate comparison series at the same daily timestamp.
    const hasActualAnchor=!dailyHorizon && Boolean(actualAnchor && firstFuture &&
      Date.parse(firstFuture.timestamp)-Date.parse(actualAnchor.timestamp)===cadence);
    const transitions = [];
    for (let i=1; i<visiblePoints.length; i++) {
      const previous=visiblePoints[i-1], current=visiblePoints[i];
      for (const key of ['predicted']) {
        const beforeCategory=category(previous), currentCategory=category(current);
        if (previous[key]!=null && current[key]!=null && beforeCategory!==currentCategory &&
            !(hasActualAnchor && currentCategory==='future' && Date.parse(previous.timestamp)===cutoff) &&
            Date.parse(current.timestamp)-Date.parse(previous.timestamp)===cadence) {
          const destination=series.find(s=>s.kind===currentCategory);
          transitions.push({id:`transition-${key}-${current.timestamp}`,type:'line',silent:true,
            connectNulls:false,showSymbol:false,tooltip:{show:false},
            lineStyle:{width:2.5,type:currentCategory==='future'?'solid':'dashed',color:destination.color},
            data:[[Date.parse(previous.timestamp),previous[key]],
              [Date.parse(current.timestamp),current[key]]]});
        }
      }
    }
    if (hasActualAnchor) {
      const futureSeries=series.find(item=>item.kind==='future');
      transitions.push({id:'transition-actual-to-forecast',type:'line',silent:true,
        connectNulls:false,showSymbol:false,tooltip:{show:false},
        lineStyle:{width:2.5,type:'solid',color:futureSeries.color},
        data:[[cutoff,actualAnchor.actual],[Date.parse(firstFuture.timestamp),firstFuture.predicted]]});
    }
    chart.current?.setOption({
      animationDuration:250,
      textStyle:{fontFamily:'Inter, Segoe UI, sans-serif'},
      grid:{left:70,right:30,top:45,bottom:96},
      legend:{data:series.map(s=>s.name),bottom:0,itemGap:25,textStyle:{color:'#586b80'}},
      tooltip:{trigger:'axis',renderMode:'richText',confine:true,
        formatter: params=>[dailyHorizon?date(params[0]?.value[0],true):time(params[0]?.value[0],true),...params.filter(p=>p.value[1]!=null && !p.seriesId.startsWith('transition-')).map(p=>`${p.seriesName}: ${number(p.value[1])} kW`)].join('\n')},
      xAxis:{type:'time',minInterval:['1h','1d','1w'].includes(horizon)?cadence:undefined,
        axisLabel:{formatter:value=>dailyHorizon?date(value):time(value),color:'#7c8a9b'},axisLine:{lineStyle:{color:'#e3e9ef'}},splitLine:{show:false}},
      yAxis:{type:'value',name:'kW',nameTextStyle:{color:'#7c8a9b'},axisLabel:{formatter:value=>number(value),color:'#7c8a9b'},splitLine:{lineStyle:{color:'#edf1f5'}}},
      dataZoom:[{type:'inside',filterMode:'none'},{type:'slider',bottom:35,height:22,borderColor:'#e3e9ef',fillerColor:'rgba(36,117,208,.08)'}],
      series:[...series.map(s=>({name:s.name,type:'line',smooth:false,connectNulls:false,showSymbol:true,
        symbolSize:5,lineStyle:{width:2.5,type:['replay','past'].includes(s.kind)?'dashed':'solid'},itemStyle:{color:s.color},
        data:visiblePoints.map(p=>[Date.parse(p.timestamp),s.kind && category(p)!==s.kind ? null : p[s.key]]),
      })), ...transitions],
    },{replaceMerge:['series']});
  },[points,origin,horizon]);
  return <div className="power-chart" ref={node} role="img" aria-label="Biểu đồ công suất thực tế và dự báo theo thời gian"/>;
}
