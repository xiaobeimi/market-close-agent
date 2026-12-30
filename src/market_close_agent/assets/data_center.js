const dataCenter=(()=>{
  const groups={.../* research.groups */, manual:'手动指标'};
  const menu=$('researchGroups'),tools=$('researchTools'),info=$('researchInfo'),grid=$('researchCards');
  let group='margin', years=5, mode='compare', benchmark='szzs', data, request, wasBusy=false;
  const number=(n,digits=2)=>n.toLocaleString('zh-CN',{minimumFractionDigits:digits,maximumFractionDigits:digits});
  const signed=n=>(n>0?'+':'')+number(n);
  const label=d=>data.monthly?d.slice(0,7):d;
  const button=(type,value,text,on)=>'<button data-'+type+'="'+value+'" aria-pressed="'+on+'">'+esc(text)+'</button>';
  const rankMode=()=>mode==='rank'||data.monthly||!Object.keys(data.benchmarks).length;
  const resize=new ResizeObserver(entries=>entries.forEach(({target})=>target.redraw()));

  menu.innerHTML=Object.entries(groups).map(([key,name])=>button('group',key,name,group===key)).join('');
  menu.onclick=e=>{
    const next=e.target.dataset.group;
    if(!next||next===group)return;
    group=next;
    for(const b of menu.children)b.setAttribute('aria-pressed',b.dataset.group===group);
    refresh();
  };
  async function refresh(){
    request?.abort();
    resize.disconnect();
    $('manualIndicators').hidden=group!=='manual';
    $('research').hidden=group==='manual';
    if(group==='manual'){renderData();return}
    data=null;
    tools.replaceChildren();info.replaceChildren();
    grid.innerHTML='<p class="dc-message" role="status">正在读取历史数据…</p>';
    request=new AbortController();
    const {signal}=request;
    try{
      const res=await fetch('/api/research/'+group,{signal,cache:'no-store'});
      const result=await res.json();
      if(signal.aborted)return;
      if(!res.ok)throw new Error(result.error||'数据读取失败');
      data=result;
      if(!data.benchmarks[benchmark]&&!data.monthly)benchmark=Object.keys(data.benchmarks)[0]||'szzs';
      display();
    }catch(error){
      if(signal.aborted)return;
      grid.innerHTML='<p class="dc-message">'+esc(error.message)+' <button class="textBtn">重试</button></p>';
      grid.querySelector('button').onclick=refresh;
    }
  }
  tools.onclick=e=>{
    const {period,chart,reload}=e.target.dataset;
    if(reload)return refresh();
    if(period)years=+period;
    else if(chart)mode=chart;
    else return;
    display();
  };
  tools.onchange=e=>{benchmark=e.target.value;display()};

  function display(){
    const rank=rankMode(),refs=Object.entries(data.benchmarks);
    const choose=refs.length?'<div class="dc-options">'+button('chart','compare','指数叠加',!rank)+
      button('chart','rank','历史分位',rank)+'</div>':'<strong>历史分位</strong>';
    tools.innerHTML=choose+(!rank?'<label>对照指数 <select aria-label="对照指数">'+
      refs.map(([k,r])=>'<option value="'+k+'" '+(k===benchmark?'selected':'')+'>'+r.name+'</option>').join('')+
      '</select></label>':'')+'<div class="dc-options dc-years">'+[1,3,5,10].map(n=>button('period',n,'近'+n+'年',n===years)).join('')+
      '</div><button class="btn" data-reload="1">刷新</button>';
    const intro={
      margin:'两融含 ETF 等证券，2023-02-13 起计入北交所。分母取 A 股成交额或流通市值。',
      macro:'按指标所属月份展示，非公布日期。',
      basis:'期指主连的基差率按各自标的计算，切换对照指数不改变基差。',
    };
    info.textContent=(intro[group]||'')+(rank?'分位按各图所示区间内不高于该值的比例计算，虚线标出 20%、50%、80% 分位。':
      '叠加图和分位只使用共同交易日。'+(['rates','global','valuation'].includes(group)||benchmark==='spx'?'海外市场按当地日期对齐。':''));
    resize.disconnect();
    grid.replaceChildren();
    data.cards.forEach(item=>card(item,rank?null:data.benchmarks[benchmark]));
  }

  function card(item,ref){
    const el=document.createElement('article');
    el.className='dc-card';
    grid.append(el);
    const {name,unit,values,note}=item;
    const same=ref?.name===name;
    if(same)ref=null;
    const days=Object.keys(values).filter(d=>!ref||ref.values[d]!=null).sort();
    const end=days.at(-1);
    const start=end&&(Number(end.slice(0,4))-years)+end.slice(4);
    const dates=days.filter(d=>d>start);
    el.innerHTML='<div class="dc-title"><h3>'+esc(name)+'</h3><button title="切换图表宽度">放大</button></div>';
    const expand=el.querySelector('button');
    expand.onclick=()=>{
      const wide=el.classList.toggle('dc-wide');
      expand.textContent=wide?'还原':'放大';
      el.scrollIntoView({block:'nearest'});
    };
    if(!dates.length){
      expand.remove();
      el.insertAdjacentHTML('beforeend','<p class="dc-message">'+(days.length===0&&Object.keys(values).length?
        '没有共同交易日，请切换分位图。':'暂无历史数据，请在控制台更新对应数据。')+'</p>');
      return;
    }
    const raw=dates.map(d=>values[d]),other=ref&&dates.map(d=>ref.values[d]);
    const sorted=[...raw].sort((a,b)=>a-b);
    // Equal observations receive the same inclusive rank, including the latest one.
    const ranks=new Map(sorted.map((v,i)=>[v,100*(i+1)/sorted.length]));
    const pct=raw.map(v=>ranks.get(v)),last=raw.at(-1);
    const precision=unit==='元'?4:2;
    const fmt=v=>number(v,precision)+' '+unit;
    const rankLabel=n=>number(n,1)+'% 分位';
    const quantile=q=>fmt(sorted[Math.ceil(q*raw.length)-1]);
    const legend=ref?'<span class="dc-index">'+ref.name+'（右轴 · 点）</span>':'';
    let detail='',explanation=esc(note);
    if(ref&&raw.length>=21){
      const diff=last-raw.at(-21);
      detail='<span>近 20 个共同交易日</span><span>指标 '+signed(diff)+' '+(unit==='%'?'个百分点':unit)+
        '</span><span>'+ref.name+' '+signed(100*(other.at(-1)/other.at(-21)-1))+'%</span>';
      if(item.denominator){
        const balances=data.cards.find(c=>c.key==='balance').values;
        const before=balances[dates.at(-21)],after=balances[end];
        if(before>0&&after>0&&last>0){
          // Both ratios use the same balance. Recover the denominator change before rounding.
          const balanceFactor=after/before,baseFactor=balanceFactor*raw.at(-21)/last;
          explanation='同期两融余额 '+signed(100*(balanceFactor-1))+'%，'+item.denominator+' '+
            signed(100*(baseFactor-1))+'%。'+(diff>0&&balanceFactor<=1?'比值走高来自分母下降。':
              diff<0&&balanceFactor>=1?'比值回落来自分母增长。':'');
        }
      }
    }else if(!ref&&raw.length>1){
      detail=[.2,.5,.8].map(q=>'<span>P'+100*q+'　'+quantile(q)+'</span>').join('');
    }
    el.insertAdjacentHTML('beforeend',
      '<div class="dc-value"><strong>'+number(last,precision)+'</strong> '+unit+
      (raw.length>1?'<b>'+rankLabel(pct.at(-1))+'</b>':'')+'</div>'+
      '<div class="dc-legend"><span>'+(ref?'指标（左轴 · '+unit+'）':'区间分位（%）')+'</span>'+legend+'</div>'+
      '<div class="dc-plot"><canvas tabindex="0" aria-label="'+esc(name)+'，左右方向键查看历史数据"></canvas><div hidden class="dc-tip"></div></div>'+
      '<div class="dc-period">'+label(dates[0])+' 至 '+label(end)+(same?' · 与对照指数相同，显示分位':'')+'</div>'+
      '<div class="dc-detail">'+detail+'</div><p>'+explanation+'</p>');
    if(dates.length===1){
      el.querySelector('.dc-plot').textContent='仅有一个观测值，暂无法展示走势';
      el.querySelector('.dc-legend').remove();
      return;
    }
    const canvas=el.querySelector('canvas'),tip=el.querySelector('.dc-tip');
    let selected=-1, layout;
    canvas.redraw=()=>{
      if(!canvas.clientWidth)return;
      layout=plot(canvas,dates,ref?raw:pct,other,precision,selected);
      if(selected<0){tip.hidden=true;return}
      const i=selected;
      tip.innerHTML='<b>'+label(dates[i])+'</b><br>'+esc(name)+'　'+fmt(raw[i])+'<br>'+rankLabel(pct[i])+
        (ref?'<br>'+ref.name+'　'+number(other[i])+' 点':'');
      tip.hidden=false;
      const x=layout.x(i);
      tip.style.left=Math.max(0,Math.min(canvas.clientWidth-tip.offsetWidth,
        x>canvas.clientWidth/2?x-tip.offsetWidth-10:x+10))+'px';
    };
    resize.observe(canvas);
    const select=i=>{if(i!==selected){selected=i;canvas.redraw()}};
    canvas.onpointermove=canvas.onpointerdown=e=>{
      if(!layout)return;
      const x=e.clientX-canvas.getBoundingClientRect().left;
      select(Math.max(0,Math.min(dates.length-1,Math.round((x-layout.x(0))/layout.step))));
    };
    canvas.onpointerleave=e=>{if(e.pointerType!=='touch')select(-1)};
    canvas.onblur=()=>select(-1);
    canvas.onkeydown=e=>{
      if(e.key==='Escape')select(-1);
      if(!['ArrowLeft','ArrowRight'].includes(e.key))return;
      e.preventDefault();
      select(selected<0?dates.length-1:Math.max(0,Math.min(dates.length-1,selected+(e.key==='ArrowLeft'?-1:1))));
    };
  }

  function plot(canvas,dates,primary,secondary,digits,selected){
    const w=canvas.clientWidth,h=canvas.clientHeight,r=window.devicePixelRatio||1;
    const ctx=canvas.getContext('2d');
    canvas.width=Math.round(w*r);canvas.height=Math.round(h*r);
    ctx.scale(r,r);
    const blue='#285df0',amber='#ce791e',ink='#65758f',bottom=h-26,top=12,n=dates.length;
    ctx.font='11px -apple-system, Arial, sans-serif';ctx.textBaseline='middle';
    function axis(values,precision){
      const lo=Math.min(...values),hi=Math.max(...values);
      const pad=(hi-lo)*.06||Math.abs(lo)*.02||1;
      const min=lo-pad,max=hi+pad;
      const decimals=Math.max(0,Math.min(precision,Math.ceil(Math.log10(16/(max-min)))));
      const ticks=Array.from({length:5},(_,i)=>number(min+(max-min)*i/4,decimals));
      return {ticks,width:Math.max(...ticks.map(t=>ctx.measureText(t).width))+9,
        y:v=>bottom-(bottom-top)*(v-min)/(max-min)};
    }
    const a=secondary?axis(primary,digits):{width:34,y:v=>bottom-(bottom-top)*v/100};
    const b=secondary&&axis(secondary,2);
    const left=a.width,right=w-(b?b.width:6),step=(right-left)/(n-1),x=i=>left+i*step;
    function line(x0,y0,x1,y1,color,width=1){
      ctx.beginPath();ctx.moveTo(x0,y0);ctx.lineTo(x1,y1);
      ctx.strokeStyle=color;ctx.lineWidth=width;ctx.stroke();
    }
    const ticks=b?[0,25,50,75,100]:[0,20,50,80,100];
    if(!b){
      ctx.fillStyle='#fff4eb';ctx.fillRect(left,top,right-left,a.y(80)-top);
      ctx.fillStyle='#edf9f5';ctx.fillRect(left,a.y(20),right-left,bottom-a.y(20));
    }
    ticks.forEach((v,i)=>{
      const y=bottom-(bottom-top)*v/100;
      if(!b&&v&&v!==100)ctx.setLineDash([4,4]);
      line(left,y,right,y,b?'#e8edf5':'#cdd5e4');ctx.setLineDash([]);
      ctx.fillStyle=blue;ctx.textAlign='right';ctx.fillText(b?a.ticks[i]:v+'%',left-7,y);
      if(b){ctx.fillStyle=amber;ctx.textAlign='left';ctx.fillText(b.ticks[i],right+7,y)}
    });
    const count=Math.min(n,Math.max(2,Math.min(8,Math.floor((right-left)/70)+1)));
    const short=dates[0].slice(0,7)===dates.at(-1).slice(0,7);
    for(let j=0;j<count;j++){
      const i=Math.round((n-1)*j/(count-1));
      ctx.fillStyle=ink;ctx.textAlign='center';
      ctx.fillText(short?dates[i].slice(5):dates[i].slice(0,7),Math.min(w-23,Math.max(x(i),23)),h-9);
    }
    function trace(values,scale,color,width){
      ctx.beginPath();
      values.forEach((v,i)=>ctx.lineTo(x(i),scale.y(v)));
      ctx.lineWidth=width;ctx.strokeStyle=color;ctx.lineJoin='round';ctx.stroke();
      const i=selected<0?n-1:selected;
      ctx.beginPath();ctx.arc(x(i),scale.y(values[i]),3.5,0,Math.PI*2);ctx.fillStyle=color;ctx.fill();
      ctx.lineWidth=1.3;ctx.strokeStyle='white';ctx.stroke();
    }
    if(selected>=0)line(x(selected),top,x(selected),bottom,'#7788a9');
    if(b)trace(secondary,b,amber,1.35);
    trace(primary,a,blue,1.55);
    return {x,step};
  }
  return {refresh,active(){
    const done=wasBusy&&!S.busy;
    wasBusy=!!S.busy;
    if(done&&group!=='manual')refresh();
    return group!=='manual';
  }};
})();
