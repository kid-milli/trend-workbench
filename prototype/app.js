'use strict';
const $ = id => document.getElementById(id);
const events = [
  [16,'宏观','通胀预期降温','模拟调查显示通胀预期下降，市场重新讨论政策宽松的可能性。','多头倾向增加，但不少人仍在等待成交量确认。',48,125],
  [42,'链上','大额 BTC 转入交易所','模拟监测到一笔大额转入，地址归属不明。转入本身不代表卖出。','讨论集中在是否存在抛压，少数人认为是交易所内部调拨。',92,-240],
  [68,'衍生品','多头清算短时放大','模拟合约市场连续触发多头清算，持仓量同步下降。','一部分人等待反弹，另一部分人担心清算尚未结束。',134,-360],
  [94,'资金流','ETF 净流入回升','模拟快讯显示，连续两日净流出后，现货 ETF 资金转为净流入。','讨论从观望转向追涨。分歧在于资金流入能否持续，以及反弹是否主要来自空头回补。',178,380],
  [125,'社群','短线追涨讨论激增','模拟社群中，追涨相关发言数短时上升，观点明显趋同。','多数发言预期继续突破，少数人提示杠杆过热。',206,158]
].map(([i,type,title,detail,chat,people,shock])=>({i,type,title,detail,chat,people,shock}));

// One synthetic 12-hour session. Times are UTC seconds; format only in UTC+8.
const start = Date.UTC(2026,0,12)/1000;
const clock = t => new Date((t+28800)*1000).toISOString().slice(11,16);
let seed=87, prev=96750;
function random(){ seed=(Math.imul(seed,1664525)+1013904223)>>>0; return seed/4294967296; }
const drift=[8,26,12,-23,3,-31,-6,22,44,7,14,-14];
const mood=[8,24,41,16,-12,-42,-68,-36,17,54,76,46];
const bars=Array.from({length:144},(_,i)=>{
  const open=prev;
  const close=prev=Math.round(open+drift[Math.floor(i/12)]+(random()-.5)*178+(events.find(e=>e.i===i)?.shock||0));
  return {time:start+i*300,open,close,high:Math.max(open,close)+Math.round(random()*90),low:Math.min(open,close)-Math.round(random()*90)};
});
const LC=LightweightCharts;
const chart=LC.createChart($('chart'),{
  autoSize:true,layout:{background:{color:'#101721'},textColor:'#91a5ba',panes:{separatorColor:'#324252',enableResize:false}},
  localization:{timeFormatter:clock},grid:{vertLines:{color:'#17212d'},horzLines:{color:'#1d2835'}},
  rightPriceScale:{borderVisible:false,minimumWidth:85},timeScale:{timeVisible:true,secondsVisible:false,
    tickMarkFormatter:clock,minBarSpacing:1,fixLeftEdge:true,fixRightEdge:true,borderColor:'#25303e'},
  crosshair:{mode:LC.CrosshairMode.Normal}
});
const up='#37cfad', down='#ff7284';
const price=chart.addSeries(LC.CandlestickSeries,{upColor:up,downColor:down,wickUpColor:up,wickDownColor:down,borderVisible:false,priceFormat:{type:'price',precision:0,minMove:1}});
price.priceScale().applyOptions({scaleMargins:{top:.17,bottom:.08}});
price.setData(bars);
const sentiment=chart.addSeries(LC.LineSeries,{color:'#94a7ff',lineType:LC.LineType.WithSteps,lineWidth:2,
  priceLineVisible:false,lastValueVisible:false,priceFormat:{type:'price',precision:0,minMove:1},
  autoscaleInfoProvider:()=>({priceRange:{minValue:-100,maxValue:100}})},1);
sentiment.setData(bars.map(({time},i)=>({time,value:mood[Math.floor(i/12)]})));
sentiment.createPriceLine({price:0,color:'#536782',axisLabelVisible:false,lineStyle:LC.LineStyle.Dashed});
let selected=3, hours=12;
const signed=n=>(n>0?'+':'')+n;
function read(i){
  const b=bars[i], score=mood[Math.floor(i/12)];
  $('ohlc').innerHTML='<b>'+clock(b.time)+'</b>'+['开 '+b.open,'高 '+b.high,'低 '+b.low,'收 '+b.close].map(t=>'<div>'+t+'</div>').join('');
  $('score').textContent=signed(score)+' · '+(score>0?'偏多':'偏空');
  $('score').className=score>0?'up':'down';
}
chart.subscribeCrosshairMove(p=>{
  const i=(p.time-start)/300;
  read(bars[i]?i:events[selected].i);
});
function align(){
  const h=chart.panes()[0].getHeight();
  $('marks').style.height=h+'px';
  $('marks').style.right=chart.priceScale('right').width()+'px';
  document.querySelector('.legend').style.top=h+4+'px';
  events.forEach((e,n)=>{
    const pin=$('marks').children[n], b=bars[e.i];
    const x=chart.timeScale().timeToCoordinate(b.time), y=price.priceToCoordinate(b.high);
    pin.hidden=x===null||y===null;
    pin.style.left=x+'px'; pin.style.top=Math.max(14,y-22)+'px';
  });
}
function focusEvent(n){
  selected=n;
  const e=events[n];
  document.querySelectorAll('#news button,.pin').forEach(btn=>{
    const on=Number(btn.dataset.event)===n;
    btn.classList.toggle('on',on);
    btn.setAttribute('aria-pressed',String(on));
  });
  $('source').textContent=clock(bars[e.i].time)+'　/　'+e.type+' · 模拟事件';
  $('headline').textContent=e.title;
  $('detail').textContent=e.detail;
  $('chat').textContent=e.chat;
  $('active').textContent='5 分钟内 '+e.people+' 人发言';
  $('results').innerHTML=[5,30].map(m=>{
    const ret=100*(bars[e.i+m/5-1].close/bars[e.i-1].close-1);
    return '<div><span>+'+m+' 分钟</span><strong class="'+(ret>=0?'up':'down')+'">'+(ret>0?'+':'')+ret.toFixed(2)+'%</strong></div>';
  }).join('');
  read(e.i);
  const count=hours*12, from=Math.max(0,Math.min(bars.length-count,e.i-Math.floor(count/2)));
  chart.timeScale().setVisibleLogicalRange({from:from-.5,to:from+count-.5});
  requestAnimationFrame(align);
}
events.forEach((e,n)=>{
  const pin=document.createElement('button'), row=document.createElement('button');
  pin.className='pin'; pin.textContent=n+1; pin.setAttribute('aria-label',e.title);
  row.innerHTML='<b>'+(n+1)+'</b><span>'+clock(bars[e.i].time)+'</span>'+e.title;
  pin.dataset.event=row.dataset.event=n;
  pin.onclick=row.onclick=()=>focusEvent(n);
  $('marks').append(pin); $('news').append(row);
});
const choices=document.querySelectorAll('nav button');
choices.forEach(btn=>btn.onclick=()=>{
  hours=Number(btn.dataset.h);
  choices.forEach(b=>b.classList.toggle('on',b===btn));
  focusEvent(selected);
});
chart.timeScale().subscribeVisibleLogicalRangeChange(()=>requestAnimationFrame(align));
new ResizeObserver(()=>{
  chart.panes()[1].setHeight(Math.round($('plot').clientHeight*.25));
  requestAnimationFrame(align);
}).observe($('plot'));
choices[2].click();
