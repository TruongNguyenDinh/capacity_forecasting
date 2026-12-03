import React, {useEffect, useRef} from 'react';
import * as echarts from 'echarts/core';
import {LineChart} from 'echarts/charts';
import {GridComponent,TooltipComponent,LegendComponent,DataZoomComponent} from 'echarts/components';
import {CanvasRenderer} from 'echarts/renderers';
import {number,time} from './format.js';

echarts.use([LineChart,GridComponent,TooltipComponent,LegendComponent,DataZoomComponent,CanvasRenderer]);

export default function PowerChart({points=[], origin}) {
  const node = useRef(null), chart = useRef(null);
  useEffect(()=>{
    chart.current=echarts.init(node.current);
    const observer=new ResizeObserver(()=>chart.current?.resize());
    observer.observe(node.current);
    return ()=>{observer.disconnect(); chart.current?.dispose(); chart.current=null;};
  },[]);
  useEffect(()=>{
    const cutoff=Date.parse(origin);
    const category=p=>p.kind==='replay'?'replay':(Date.parse(p.timestamp)>cutoff?'future':'past');
    const series = [
      {name:'Thá»±c táº¿',color:'#2475d0',key:'actual'},
      {name:'LSTM Â· dá»± bÃ¡o quÃ¡ khá»©',color:'#778ba5',key:'predicted',kind:'past'},
      {name:'LSTM Â· dá»± bÃ¡o tÆ°Æ¡ng lai (+10m)',color:'#ed9136',key:'predicted',kind:'future'},
      {name:'LSTM Â· dá»± bÃ¡o há»“i cá»©u',color:'#9aabc0',key:'predicted',kind:'replay'},
    ];
    // Separate provenance styles must still meet at adjacent forecast points.
    // Use real endpoints only; never bridge an absent ten-minute sample.
    const transitions = [];
    for (let i=1; i<points.length; i++) {
      const previous=points[i-1], current=points[i];
      for (const key of ['predicted']) {
        const beforeCategory=category(previous), currentCategory=category(current);
        if (previous[key]!=null && current[key]!=null && beforeCategory!==currentCategory &&
            Date.parse(current.timestamp)-Date.parse(previous.timestamp)===600000) {
          const destination=series.find(s=>s.kind===currentCategory);
          transitions.push({id:`transition-${key}-${current.timestamp}`,type:'line',silent:true,
            connectNulls:false,showSymbol:false,tooltip:{show:false},
            lineStyle:{width:2.5,type:currentCategory==='future'?'solid':'dashed',color:destination.color},
            data:[[Date.parse(previous.timestamp),previous[key]],
              [Date.parse(current.timestamp),current[key]]]});
        }
      }
    }
    chart.current?.setOption({
      animationDuration:250,
      textStyle:{fontFamily:'Inter, Segoe UI, sans-serif'},
      grid:{left:70,right:30,top:45,bottom:96},
      legend:{data:series.map(s=>s.name),bottom:0,itemGap:25,textStyle:{color:'#586b80'}},
      tooltip:{trigger:'axis',renderMode:'richText',confine:true,
        formatter: params=>[time(params[0]?.value[0],true),...params.filter(p=>p.value[1]!=null && !p.seriesId.startsWith('transition-')).map(p=>`${p.seriesName}: ${number(p.value[1])} kW`)].join('\n')},
      xAxis:{type:'time',axisLabel:{formatter:value=>time(value),color:'#7c8a9b'},axisLine:{lineStyle:{color:'#e3e9ef'}},splitLine:{show:false}},
      yAxis:{type:'value',name:'kW',nameTextStyle:{color:'#7c8a9b'},axisLabel:{formatter:value=>number(value),color:'#7c8a9b'},splitLine:{lineStyle:{color:'#edf1f5'}}},
      dataZoom:[{type:'inside',filterMode:'none'},{type:'slider',bottom:35,height:22,borderColor:'#e3e9ef',fillerColor:'rgba(36,117,208,.08)'}],
      series:[...series.map(s=>({name:s.name,type:'line',smooth:false,connectNulls:false,showSymbol:true,
        symbolSize:5,lineStyle:{width:2.5,type:['replay','past'].includes(s.kind)?'dashed':'solid'},itemStyle:{color:s.color},
        data:points.map(p=>[Date.parse(p.timestamp),s.kind && category(p)!==s.kind ? null : p[s.key]]),
      })), ...transitions],
    },{replaceMerge:['series']});
  },[points,origin]);
  return <div className="power-chart" ref={node} role="img" aria-label="Biá»ƒu Ä‘á»“ cÃ´ng suáº¥t thá»±c táº¿ vÃ  dá»± bÃ¡o theo thá»i gian"/>;
}
