// The warehouse check is deliberately separate from the frequently polled workbench state.
const warehouse=(()=>{
  const rows=$('consoleTasks'),summary=$('warehouseSummary'),filters=$('warehouseFilters');
  const states={current:'已覆盖',missing:'待核对',empty:'待初始化',stale:'历史落后',error:'检查失败'};
  let checks=new Map(),filter='all',busy=false,request;
  const needsCheck=d=>d&&d.status!=='current';
  const shortDate=d=>d.oldest===d.latest?d.latest:d.oldest+' 至 '+d.latest;
  const status=d=>!d?(checks.size?'<span>未纳入检查</span>':''):('<span class="wh-state wh-'+d.status+'">'+states[d.status]+'</span>');
  function coverage(d){
    if(!d)return '';
    const reason=d.message||(d.status==='stale'?'最近记录早于检查窗口，需手动增量更新。':
      d.status==='empty'&&!d.auto?'请先手动抓取，再检查日期覆盖。':'');
    const detail=d.issues.map(i=>'<div><b>'+esc(i.name)+'</b>　'+esc(i.dates.length?i.dates.join('、'):i.reason)+'</div>').join('');
    return (reason?'<p>'+esc(reason)+'</p>':'')+(detail?'<details><summary>查看 '+d.issues.length+' 项缺口</summary>'+detail+'</details>':'');
  }
  function action(task){
    return '<button class="btn" data-task="'+esc(task.id)+'" '+(S.busy?'disabled':'')+'>'+esc(task.button||task.label)+'</button>';
  }
  function draw(){
    if(!S)return;
    const all=S.tasks.filter(t=>t.mode==='inc');
    const q=$('warehouseSearch').value.trim().toLowerCase();
    const n=all.filter(t=>needsCheck(checks.get(t.dataset))).length;
    const categories=[...new Set(all.map(t=>t.category))];
    filters.innerHTML=[['all','全部 '+all.length],['attention','待处理 '+n],
      ...categories.map(c=>[c,c])].map(([value,label])=>{
      return '<button data-category="'+esc(value)+'" aria-pressed="'+(filter===value)+'">'+esc(label)+'</button>'
    }).join('');
    const matched=all.filter(t=>(filter==='all'||filter===t.category||
      (filter==='attention'&&needsCheck(checks.get(t.dataset))))&&
      (t.module_label+' '+t.category).toLowerCase().includes(q));
    const opened=new Set([...rows.querySelectorAll('details[open]')].map(d=>d.closest('[data-source]').dataset.source));
    rows.innerHTML=[...new Set(matched.map(t=>t.category))].map(category=>{
      const entries=matched.filter(t=>t.category===category).map(t=>{
        const pair=S.tasks.filter(x=>x.dataset===t.dataset);
        const d=checks.get(t.dataset);
        const runs=pair.filter(x=>x.state?.running||x.state?.finished_at);
        return '<div class="wh-entry" data-source="'+esc(t.dataset)+'"><div class="wh-line">'+
          '<div><strong>'+esc(t.name)+'</strong><small>'+esc(t.dataset)+'</small></div>'+
          '<div class="wh-date">'+status(d)+(d?.latest?'<span>'+esc(shortDate(d))+'</span>':'')+'</div>'+
          '<div class="row">'+pair.map(action).join('')+'</div></div>'+
          '<div class="meta">'+coverage(d)+runs.map(x=>'<div>'+x.button+'　'+taskStatus(x)+'</div>').join('')+'</div></div>';
      }).join('');
      return '<div class="card wh-list"><h3>'+esc(category)+'</h3>'+entries+'</div>';
    }).join('')||'<div class="card meta">没有符合条件的数据集</div>';
    rows.querySelectorAll('[data-source]').forEach(el=>{
      if(opened.has(el.dataset.source)&&el.querySelector('details'))el.querySelector('details').open=true;
    });
  }
  function renderConsoleTasks(){
    draw();
    $('warehouseOther').innerHTML=S.tasks.filter(t=>!t.dataset&&t.group!=='报告生成').map(t=>
      '<div>'+action(t)+'<div class="meta">'+taskStatus(t)+'</div></div>').join('');
    $('warehouseSync').disabled=!!S.busy;
    const c=S.catchup,r=c.result;
    $('warehouseRun').innerHTML=c.running?'正在抓取最近数据…':!r?'':r.error?esc(r.error):
      '上次补库　'+esc(c.finished_at)+'　执行成功 '+r.updated.length+' 项，其中仍待核对 '+(r.pending||[]).length+
      ' 项，失败 '+r.failed.length+' 项'+
      (r.pending?.length?'<div>仍待核对　'+r.pending.map(k=>esc(checks.get(k)?.label||k)).join('、')+'</div>':'')+
      Object.entries(r.errors||{}).map(([k,v])=>'<p>'+esc(k)+'　'+esc(v)+'</p>').join('');
    if(busy&&!S.busy&&tab==='console')refresh();
    busy=!!S.busy;
  }
  async function refresh(){
    request?.abort();
    request=new AbortController();
    const {signal}=request;
    summary.textContent='正在检查本地数据库…';
    try{
      const res=await fetch('/api/warehouse',{cache:'no-store',signal});
      if(!res.ok)throw new Error('检查失败，请重新检查');
      const {datasets,window_start,end}=await res.json();
      if(signal.aborted)return;
      checks=new Map(datasets.map(d=>[d.dataset,d]));
      const complete=datasets.filter(d=>!needsCheck(d)).length;
      summary.innerHTML='<strong>'+complete+' / '+datasets.length+'</strong> 项已覆盖 <span>'+window_start+' 至 '+end+'</span>';
    }catch(error){
      if(signal.aborted)return;
      checks.clear();
      summary.textContent=error.message;
    }
    draw();
  }
  $('warehouseRefresh').onclick=refresh;
  $('warehouseSync').onclick=()=>$('syncButton').click();
  $('warehouseSearch').oninput=draw;
  filters.onclick=e=>{if(e.target.dataset.category){filter=e.target.dataset.category;draw()}};
  return {refresh,renderConsoleTasks};
})();
