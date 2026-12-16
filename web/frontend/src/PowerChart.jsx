import React, {useEffect, useRef} from 'react';
import * as echarts from 'echarts/core';
import {LineChart} from 'echarts/charts';
import {GridComponent,TooltipComponent,LegendComponent,DataZoomComponent} from 'echarts/components';
import {CanvasRenderer} from 'echarts/renderers';
import {number,time,date} from './format.js';

echarts.use([LineChart,GridComponent,TooltipComponent,LegendComponent,DataZoomComponent,CanvasRenderer]);

export default function PowerChart({points=[], origin, horizon='10m', trial=null}) {
  const node = useRef(null), chart = useRef(null);
  useEffect(()=>{
    chart.current=echarts.init(node.current);
    const observer=new ResizeObserver(()=>chart.current?.resize());
    observer.observe(node.current);
    return ()=>{observer.disconnect(); chart.current?.dispose(); chart.current=null;};
  },[]);
  useEffect(()=>{
    const cutoff=Date.parse(origin);
    const modelName='XGBoost';
    const lead=horizon==='10m'?'+10m':horizon==='1h'?'+1h':horizon==='1d'?'+1d':'+1w';
    const dailyHorizon=['1d','1w'].includes(horizon);
    const cadence=horizon==='1h'?3600000:dailyHorizon?86400000:600000;
    // The 1h model predicts six ten-minute steps. For an hourly view, keep only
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
    // ~80% prediction band, drawn as a stacked area: an invisible lower edge
    // plus the (high - low) range. Extra dims [low, high] feed the tooltip.
    const bandName='Khoảng dự báo ~80%';
    const hasBand=visiblePoints.some(p=>p.predicted_low!=null && p.predicted_high!=null);
    const band=hasBand?[
      {id:'band-lower',type:'line',stack:'band',silent:true,showSymbol:false,connectNulls:false,
        lineStyle:{opacity:0},tooltip:{show:false},
        data:visiblePoints.map(p=>[Date.parse(p.timestamp),p.predicted_high!=null?p.predicted_low:null])},
      {id:'band-range',name:bandName,type:'line',stack:'band',showSymbol:false,connectNulls:false,
        lineStyle:{opacity:0},itemStyle:{color:'#f3b77b'},areaStyle:{color:'rgba(237,145,54,.16)'},
        data:visiblePoints.map(p=>[Date.parse(p.timestamp),
          p.predicted_low!=null&&p.predicted_high!=null?p.predicted_high-p.predicted_low:null,
          p.predicted_low,p.predicted_high])},
    ]:[];
    // Daily horizons: forecast wind (GFS 100 m daily mean) on a right-hand axis.
    const windName='Gió dự báo (100 m)';
    const hasWind=dailyHorizon && visiblePoints.some(p=>p.weather_wind_m_s!=null);
    const wind=hasWind?[{id:'weather-wind',name:windName,type:'line',yAxisIndex:1,smooth:false,
      connectNulls:false,showSymbol:true,symbolSize:4,lineStyle:{width:1.5,type:'dotted'},itemStyle:{color:'#8a63c9'},
      data:visiblePoints.map(p=>[Date.parse(p.timestamp),p.weather_wind_m_s])}]:[];
    // Trial (experimental) bulletin, drawn apart from the deployed model's lines.
    const trialName=trial?.points?.length?`Thử nghiệm · ${trial.name}`:null;
    const trialSeries=trialName?[{id:'trial',name:trialName,type:'line',step:dailyHorizon?false:'start',
      connectNulls:false,showSymbol:dailyHorizon,symbolSize:5,lineStyle:{width:2,type:[6,4]},itemStyle:{color:'#c2378f'},
      data:trial.points.map(p=>[Date.parse(p.timestamp),p.power_kw])}]:[];
    const label=p=>p.seriesId==='band-range'?`${p.seriesName}: ${number(p.value[2])}–${number(p.value[3])} kW`:
      p.seriesId==='weather-wind'?`${p.seriesName}: ${number(p.value[1],1)} m/s`:`${p.seriesName}: ${number(p.value[1])} kW`;
    const kwAxis={type:'value',name:'kW',nameTextStyle:{color:'#7c8a9b'},axisLabel:{formatter:value=>number(value),color:'#7c8a9b'},splitLine:{lineStyle:{color:'#edf1f5'}}};
    chart.current?.setOption({
      animationDuration:250,
      textStyle:{fontFamily:'Inter, Segoe UI, sans-serif'},
      grid:{left:70,right:hasWind?58:30,top:45,bottom:96},
      legend:{data:[...series.map(s=>s.name),...(hasBand?[bandName]:[]),...(trialName?[trialName]:[]),...(hasWind?[windName]:[])],bottom:0,itemGap:25,textStyle:{color:'#586b80'}},
      tooltip:{trigger:'axis',renderMode:'richText',confine:true,
        formatter: params=>[dailyHorizon?date(params[0]?.value[0],true):time(params[0]?.value[0],true),...params.filter(p=>p.value[1]!=null && !p.seriesId.startsWith('transition-') && p.seriesId!=='band-lower').map(label)].join('\n')},
      xAxis:{type:'time',minInterval:['1h','1d','1w'].includes(horizon)?cadence:undefined,
        axisLabel:{formatter:value=>dailyHorizon?date(value):time(value),color:'#7c8a9b'},axisLine:{lineStyle:{color:'#e3e9ef'}},splitLine:{show:false}},
      yAxis:hasWind?[kwAxis,{type:'value',name:'m/s',min:0,position:'right',nameTextStyle:{color:'#8a63c9'},
        axisLabel:{formatter:value=>number(value,0),color:'#8a63c9'},splitLine:{show:false}}]:[kwAxis],
      dataZoom:[{type:'inside',filterMode:'none'},{type:'slider',bottom:35,height:22,borderColor:'#e3e9ef',fillerColor:'rgba(36,117,208,.08)'}],
      series:[...band,...series.map(s=>({name:s.name,type:'line',smooth:false,connectNulls:false,showSymbol:true,
        symbolSize:5,lineStyle:{width:2.5,type:['replay','past'].includes(s.kind)?'dashed':'solid'},itemStyle:{color:s.color},
        data:visiblePoints.map(p=>[Date.parse(p.timestamp),s.kind && category(p)!==s.kind ? null : p[s.key]]),
      })), ...transitions, ...trialSeries, ...wind],
    },{replaceMerge:['series','yAxis']});
  },[points,origin,horizon,trial]);
  return <div className="power-chart" ref={node} role="img" aria-label="Biểu đồ công suất thực tế và dự báo theo thời gian"/>;
}
