const paths = {
  layout:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  radar:'M19 6a9 9 0 1 1-5-3M17 12a5 5 0 1 1-5-5m0 5 9-9M11 12a1 1 0 1 0 2 0 1 1 0 1 0-2 0',
  folder:'M3 6q0-2 2-2h5l2 3h7q2 0 2 2v9q0 2-2 2H5q-2 0-2-2zM3 10h18',
  book:'M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14',
  database:'M3 6a9 3.5 0 1 0 18 0 9 3.5 0 1 0-18 0v12a9 3.5 0 0 0 18 0V6M3 12a9 3.5 0 0 0 18 0',
  chart:'M4 3v17h17M8 15v-4m5 4V5m5 10V8',
  file:'M5 3q0-1 1-1h8l5 5v14q0 1-1 1H6q-1 0-1-1zM14 2v6h5M9 12h6m-6 4h6',
  settings:'M3 5h18v14H3zM7 9l3 3-3 3m6 0h4',
  calc:'M5 2h14v20H5zM9 7h6M9 12h1m4 0h1m-6 5h1m4 0h1',
  refresh:'M3 11A9 9 0 0 1 19 6l2 2m0-5v5h-5M21 13a9 9 0 0 1-16 5l-2-2m0 5v-5h5',
  calendar:'M5 5h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V7q0-2 2-2m2-3v6m10-6v6M3 11h18',
  plus:'M12 4v16M4 12h16', left:'m15 6-6 6 6 6', right:'m9 6 6 6-6 6', down:'m6 9 6 6 6-6',
  external:'M10 5H4v15h15v-6M14 4h6v6M20 4 10 14', menu:'M3 5h18M3 12h18M3 19h18',
  list:'M8 5h13M8 12h13M8 19h13M3 5h.5M3 12h.5M3 19h.5',
  board:'M3 4h18v16H3zM9 4v16m6-16v16', filter:'M3 7h4m4 0h10M3 17h10m4 0h4M7 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0M13 17a2 2 0 1 0 4 0 2 2 0 1 0-4 0',
  search:'M3 10.5a7.5 7.5 0 1 0 15 0 7.5 7.5 0 1 0-15 0M16 16l5 5',
  edit:'m4 16 12-12q1.5-1.5 3 0l1 1q1.5 1.5 0 3L8 20l-5 1zM14 6l4 4',
  more:'M4 12h.1m7.9 0h.1m7.9 0h.1', flag:'M5 21V4c5-4 9 4 15 0v10c-6 4-10-4-15 0',
  code:'M7 8l-4 4 4 4m10-8 4 4-4 4M14 4l-4 16',
  copy:'M9 9h12v12H9zM5 15H3V3h12v2', image:'M3 3h18v18H3zM3 17l5-5 4 4 4-5 5 5M9 7a1 1 0 1 0 0 2 1 1 0 1 0 0-2',
  close:'M5 5l14 14M5 19 19 5', upload:'M3 15v6h18v-6M12 16V3m-6 6 6-6 6 6',
  arrow:'M4 12h16m-6-6 6 6-6 6', eye:'M2 12q10-16 20 0-10 16-20 0M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0',
  check:'m4 12 5 5L20 6'
};
function icon(name){
  return `<svg aria-hidden="true" class="ic ic-${name}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${name==='more'?4:1.8}" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[name]}"/></svg>`;
}
document.querySelectorAll('[data-icon]').forEach(el=>el.outerHTML=icon(el.dataset.icon));
$('mobileNav').onclick=()=>document.body.classList.add('menuOpen');
$('veil').onclick=()=>document.body.classList.remove('menuOpen');
const options=(values,value)=>values.map(x=>`<option ${x===value?'selected':''}>${esc(x)}</option>`).join('');
const empty=msg=>`<div class="empty">${msg}</div>`;
const countWords=text=>Array.from((text||'').replace(/\s/g,'')).length;
const ordered=()=>[...S.items].sort((a,b)=>b.updated_at.localeCompare(a.updated_at)||a.id-b.id);
const getItem=id=>S.items.find(x=>x.id===id);
const coverUrl=i=>'/cover/'+i.id+'?v='+i.revision;
const dailyAvailable=i=>i.report_date && i.report_date===S.daily.latest?.trade_date;
const dailyLink=i=>'/daily-report?date='+encodeURIComponent(i.report_date);
const art=i=>i.cover?coverUrl(i):'/assets/'+(/铜|油|能源/.test(i.title)?'oil':/ETF/i.test(i.title)?'flight':'city')+'.jpg';
let start=0, stage='', view='list', radar='tech';
function renderPipeline(){
  $('wxSetup').textContent=S.wechat.server?'微信服务器':S.wechat.configured?'微信已配置':'微信接入';
  const day=new Date(S.today+'T12:00:00');
  $('today').textContent=day.toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'long'}).replace('星期','  星期');
  const current=$('category').value;
  $('category').innerHTML='<option value="">全部栏目</option>'+options([...new Set(S.items.map(i=>i.col).filter(Boolean))],current);
  renderQueue(); renderList(); renderAssets(); renderRadar(); renderReview();
}
function renderQueue(){
  if(tab!=='pipeline'||!S)return;
  const items=ordered().filter(i=>i.status==='待发布');
  const visible=Number(getComputedStyle($('queue')).getPropertyValue('--n'))||3;
  start=Math.max(0,Math.min(start,items.length-visible));
  $('pendingCount').textContent=items.length;
  $('back').disabled=start===0;
  $('next').disabled=start+visible>=items.length;
  $('queue').innerHTML=items.slice(start,start+visible).map(i=>`
    <button class="feature" title="${esc(i.title)}" onclick="editItem(${i.id},true)">
      <div class="landscape"><img src="${art(i)}" alt="" title="${i.cover?'稿件封面':'栏目插画，仅供工作台展示'}">
      <span>${esc(i.col||'未分类')}</span></div>
      <strong>${esc(i.title)}</strong>
      <div class="info">${icon('calendar')}${esc(i.plan_date||'未排期')}<span>${i.delivery?.status==='已回查'?'微信已入箱':'查看稿件'} ${icon('arrow')}</span></div>
    </button>`).join('')||empty('暂无待发布稿件');
}
$('back').onclick=()=>{start--;renderQueue()};
$('next').onclick=()=>{start++;renderQueue()};
window.addEventListener('resize',renderQueue);
function progress(i){
  return [['deliver_html','code','内嵌 HTML'],['deliver_copy','copy','一键复制版'],['deliver_images','image','配图']]
    .map(([k,ic,name])=>`<span class="tick ${i[k]?'ready':''}" title="${name}${i[k]?'已就绪':'未确认'}">${icon(ic)}</span>`).join('');
}
function pill(i){
  return `<label class="pill s${STATUSES.indexOf(i.status)}">${esc(i.status)}${icon('down')}
    <select aria-label="修改状态" onchange="changeStatus(${i.id},this.value)">${options(STATUSES,i.status)}</select></label>`;
}
function flag(i){
  return `<span class="priority p${['高','中','低'].indexOf(i.priority)}">${icon('flag')}${esc(i.priority)}</span>`;
}
function renderList(){
  if(!S)return;
  const q=$('q').value.trim().toLowerCase(), period=$('period').value, col=$('category').value, level=$('level').value;
  const items=ordered().filter(i=>(!q||[i.title,i.col,i.note,i.sources].join(' ').toLowerCase().includes(q))
    &&(!col||col===i.col)&&(!level||level===i.priority)
    &&(!period||(period==='今天'?i.plan_date===S.today:period==='未排期'?!i.plan_date:i.plan_date&&i.plan_date<S.today&&i.status!=='已发布')));
  $('filters').classList.toggle('active',!!(period||col||level));
  $('list').classList.toggle('active',view==='list');
  $('board').classList.toggle('active',view==='board');
  $('stages').hidden=view!=='list';
  $('stages').innerHTML=['',...STATUSES].map((s,n)=>`<button class="${stage===s?'active':''}" onclick="stage=this.dataset.status;renderList()" data-status="${s}">${s||'全部'} <span>${items.filter(i=>!s||i.status===s).length}</span></button>`).join('');
  const rows=items.filter(i=>!stage||i.status===stage);
  if(view==='board'){
    $('pipeline').innerHTML='<div class="kanban">'+STATUSES.map((s,n)=>{
      const cards=items.filter(i=>i.status===s);
      return `<div class="lane s${n}" data-drop="${n}"><b>${s} · ${cards.length}</b>
        ${cards.map(i=>`<div class="ticket" draggable="true" data-item="${i.id}">
        <button onclick="editItem(${i.id})">${esc(i.title)}</button>
        <div class="info">${esc(i.col)} · ${esc(i.plan_date||'未排期')}</div>
        <div class="row">${pill(i)}${flag(i)}</div></div>`).join('')}
        <button class="addCard" onclick="editItem(null,false,{status:'${s}'})">＋ 新建稿件</button></div>`;
    }).join('')+'</div>';
    return;
  }
  $('pipeline').innerHTML=rows.length?`<table class="manuscripts"><thead><tr><th>稿件标题</th><th>栏目</th><th>状态</th><th>优先级</th><th>计划日期</th><th>交付进度</th><th>操作</th></tr></thead><tbody>
    ${rows.map(i=>`<tr><td><button class="titleBtn" title="${esc(i.title)}" onclick="editItem(${i.id})">${icon('file')}<span>${esc(i.title)}</span></button></td>
    <td><span class="column">${esc(i.col||'—')}</span></td><td>${pill(i)}</td><td>${flag(i)}</td>
    <td>${esc(i.plan_date||'—')}</td><td>${progress(i)}</td>
    <td><div class="row"><button aria-label="编辑稿件" title="编辑稿件" onclick="editItem(${i.id})">${icon('edit')}</button>
    <button title="更多操作" aria-label="更多操作" onclick="more(this,${i.id})">${icon('more')}</button></div></td></tr>`).join('')}</tbody></table>`:empty('没有符合条件的稿件');
}
$('q').oninput=renderList;
for(const id of ['period','level','category'])$(id).onchange=renderList;
for(const id of ['list','board'])$(id).onclick=()=>{view=id;stage='';renderList()};
$('filters').onclick=()=>{$('conditions').hidden=!$('conditions').hidden;$('filters').setAttribute('aria-expanded',!$('conditions').hidden)};
$('reset').onclick=()=>{for(const id of ['period','level','category','q'])$(id).value='';stage='';renderList()};
let moving;
$('pipeline').ondragstart=e=>{moving=e.target.closest('.ticket')?.dataset.item};
$('pipeline').ondragover=e=>{if(moving)e.preventDefault()};
$('pipeline').ondragend=()=>moving=null;
$('pipeline').ondrop=e=>{
  e.preventDefault();
  const lane=e.target.closest('.lane');
  if(lane&&moving)changeStatus(Number(moving),STATUSES[lane.dataset.drop]);
  moving=null;
};
async function save(path,data){
  try{
    const r=await api('/api/'+path,data);
    if(!r.ok)throw new Error(r.error||'保存失败');
    await load();return r;
  }catch(e){toast(e.message);return null}
}
function publishConfirm(){return confirm('确认已在公众号发布？这里只更新本地记录，不会推送文章。')}
async function changeStatus(id,status){
  const item=getItem(id);
  if(item.status===status)return;
  if(status==='已发布'&&!publishConfirm())return renderList();
  const result=await save('items',{id,status,revision:item.revision});
  if(!result)renderList();else toast('已移至「'+status+'」');
}
async function removeRow(path,id){
  if(confirm('确认删除这条记录？删除后无法恢复。')&&await save(path+'/delete',{id}))toast('已删除');
}
function more(button,id){
  const el=document.createElement('div');
  el.className='popover';el.popover='auto';
  el.innerHTML=`<button onclick="editItem(${id},true)">预览与核对</button><button onclick="duplicate(${id})">${getItem(id).slot?'复制文字为新稿':'复制为新稿'}</button>
    <button class="danger" onclick="removeRow('items',${id})">删除稿件</button>`;
  document.body.append(el);
  el.onclick=()=>el.hidePopover();
  el.ontoggle=e=>{if(e.newState==='closed')el.remove()};
  el.showPopover();
  const box=button.getBoundingClientRect();
  el.style.top=(box.bottom+el.offsetHeight>innerHeight?box.top-el.offsetHeight:box.bottom)+'px';
  el.style.left=box.right-el.offsetWidth+'px';
}
function duplicate(id){
  const {title,body,col,sources,priority}=getItem(id);
  editItem(null,false,{title:title+'（副本）',body:body.replaceAll('[[图1]]','').replaceAll('[[图2]]',''),col,sources,priority,status:'写作中'});
}

const editor=$('editor');
const checks=[['deliver_html','内嵌 HTML'],['deliver_copy','一键复制版'],['deliver_images','配图'],['draft_saved','已存微信草稿']];
function draftHtml(body,figures){
  let n=0;
  const content=body.split('\n').map(raw=>{
    const line=raw.trim();
    if(!line)return '';
    if(/^\[\[图[12]\]\]$/.test(line)){
      const src=figures[Number(line[3])-1];
      return src?`<img src="${esc(src)}" style="display:block;width:100%;height:auto;margin:24px 0 8px;">`:'<p>配图未载入</p>';
    }
    const text=esc(line.replace(/^(## |&gt; |> )/,'')).replace(/\*\*(.+?)\*\*/g,'<strong>$1</strong>');
    if(line.startsWith('## '))return `<h2 style="font-size:19px;color:#132848;line-height:1.55;margin:30px 0 15px;font-weight:700;"><span style="color:#e96534;">${String(++n).padStart(2,'0')}　</span>${text}</h2>`;
    if(line.startsWith('> '))return `<p style="font-size:13px;margin:0 0 16px;line-height:1.65;color:#68788c;word-break:break-all;">${text}</p>`;
    return `<p style="margin:0 0 17px;line-height:1.85;">${text}</p>`;
  }).join('');
  return `<section style="background:#fff;color:#202935;line-height:1.85;font-size:16px;word-break:break-word;text-align:left;">${content}</section>`;
}
async function copyText(text){
  try{await navigator.clipboard.writeText(text);toast('已复制')}
  catch{toast('无法访问剪贴板，请手动复制')}
}
async function copyArticle(){
  const el=$('articleBody');
  if(!el||!el.innerText.trim())return toast('暂无正文可复制');
  try{
    await navigator.clipboard.write([new ClipboardItem({
      'text/html':new Blob([el.innerHTML],{type:'text/html'}),
      'text/plain':new Blob([el.innerText],{type:'text/plain'})
    })]);
    toast('已复制排版正文');
  }catch{
    const range=document.createRange();
    range.selectNodeContents(el);
    getSelection().removeAllRanges();getSelection().addRange(range);
    toast('正文已选中，请按 ⌘C 或 Ctrl+C');
  }
}
function coverWarning(item,day){
  if(!item.cover)return '';
  const matches=S.items.filter(other=>{
    if(!other.cover||other.id===item.id)return false;
    const when=other.published_on||other.plan_date||other.cover.updated_at.slice(0,10);
    if(Math.abs(Date.parse(when)-Date.parse(day))>7*86400000)return false;
    return [...item.cover.fingerprint].filter((b,i)=>b!==other.cover.fingerprint[i]).length<=6;
  });
  return matches.length?'七天内封面相似，请复核《'+matches.map(m=>m.title).join('》《')+'》':'';
}
let dirty=false;
window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue=true}});
editor.oncancel=e=>{if($('writeForm').inert)return e.preventDefault();if(dirty&&!confirm('放弃尚未保存的修改？'))e.preventDefault()};
editor.onclose=()=>{dirty=false};
function editItem(id,preview=false,fields={}){
  const item=id?getItem(id):{status:'选题中',priority:'中',...fields};
  const daily=dailyAvailable(item);
  let coverData, figures=[], originalHtml='', loading=!!(daily||item.slot), show=preview;
  dirty=false;
  editor.innerHTML=`<form id="writeForm">
    <div class="editorBar"><b>${id?'稿件详情':'新建稿件'}</b>
    <div class="switch"><button type="button" id="writeMode">编辑</button><button type="button" id="previewMode">预览</button></div>
    <button type="button" id="closeEditor" aria-label="关闭">${icon('close')}</button></div>
    <div class="workspace"><div class="paper">
      <textarea rows="1" name="title" required id="headline" placeholder="输入稿件标题" aria-label="稿件标题">${esc(item.title)}</textarea>
      <div id="writing"><textarea id="bodyText" name="body" aria-label="正文" placeholder="${daily?'默认使用该期日报原文。在这里填写正文可替换预览，清空后恢复日报。':'从这里开始写作…'}">${esc(item.body)}</textarea>
      <div class="info">支持 ## 小标题 和 **加粗** <span id="wordCount"></span></div></div>
      <div id="previewPane"><div class="row" id="sizes">${[320,375,414].map(w=>`<button type="button" data-width="${w}" class="${w===375?'active':''}">${w}px</button>`).join('')}</div>
      <div id="pagePreview"></div></div>
    </div>
    <div class="details">
      <div class="pair"><label>栏目<input name="col" list="columns" placeholder="输入或选择" value="${esc(item.col)}"></label>
      <datalist id="columns">${options([...new Set(S.items.map(i=>i.col))])}</datalist>
      <label>稿件状态<select name="status">${options(STATUSES,item.status)}</select></label>
      <label>计划日期<input name="plan_date" type="date" value="${esc(item.plan_date)}"></label>
      <label>优先级<select name="priority">${options(['高','中','低'],item.priority)}</select></label></div>
      <h4>文章封面</h4>
      <div id="coverBox"></div><input type="file" id="coverFile" accept="image/png,image/jpeg,image/webp" hidden>
      <div id="warnings"></div>
      <div id="wxStatus" class="small"></div>
      <button class="btn" type="button" id="toWx">存入微信草稿箱</button>
      <h4>人工核对</h4><div class="pair">${checks.map(([key,title])=>`<label class="check"><input name="${key}" type="checkbox" ${item[key]?'checked':''}>${title}</label>`).join('')}</div>
      <label>参考来源<textarea name="sources" rows="2" placeholder="记录来源、日期或原文链接">${esc(item.sources)}</textarea></label>
      <select id="attach" aria-label="从素材库引用"><option value="">＋ 从素材库引用</option>${S.assets.map(a=>`<option value="${a.id}">${esc(a.name)}</option>`).join('')}</select>
      <label>内部备注<textarea name="note" rows="3" placeholder="写作角度、待核实信息等">${esc(item.note)}</textarea></label>
    </div></div>
    <div class="editorBar footer"><span class="small">「保存稿件」仅保存到本地</span>
    <button type="button" id="copyTitle" class="btn">复制标题</button>
    <button type="button" id="copyBody" class="btn">${icon('copy')}复制正文</button>
    <button class="btn primary" id="saveArticle">保存稿件</button></div></form>`;
  const form=$('writeForm'), f=form.elements;
  const wx=item.delivery;
  $('wxStatus').textContent=wx?'微信草稿 · '+wx.status+' '+wx.error:'';
  $('toWx').hidden=!!(item.status==='已发布'||item.draft_saved||(wx&&wx.status!=='失败'));
  $('toWx').onclick=async()=>{
    if(!S.wechat.configured)return showWx();
    if(!id||dirty)return toast('请先保存稿件，再打开已保存版本入箱');
    if(!confirm('将本稿及配图提交到 '+S.wechat.account+' 微信草稿箱？不会发布。'))return;
    form.inert=true;
    $('wxStatus').textContent='正在上传并回查…';
    const r=await save('wechat/draft',{id,revision:item.revision});
    form.inert=false;
    if(r){editor.close();toast('已存微信草稿并回查通过')}
    else{await load();$('wxStatus').textContent=getItem(id)?.delivery?.error||'提交未完成，请检查配置'}
  };
  form.oninput=()=>{dirty=true;refresh()};
  form.onkeydown=e=>{
    if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='s'){
      e.preventDefault();if(!$('saveArticle').disabled)form.requestSubmit();
    }
  };
  $('closeEditor').onclick=()=>{if(!dirty||confirm('放弃尚未保存的修改？'))editor.close()};
  $('attach').onchange=e=>{
    const a=S.assets.find(x=>x.id===Number(e.target.value));
    if(a){f.sources.value=[f.sources.value,[a.origin,a.name,a.location].filter(Boolean).join(' · ')].filter(Boolean).join('\n');dirty=true}
    e.target.value='';
  };
  function renderCover(){
    const src=coverData===undefined?(item.cover?coverUrl(item):''):coverData;
    $('coverBox').innerHTML=(src?`<div class="crops"><img src="${src}" alt="横版裁切"><img src="${src}" alt="方形裁切"></div>`:'')+
      `<button type="button" id="uploadCover">${icon('upload')}${src?'更换封面':'上传封面'}</button>`+
      (src?'<button type="button" id="clearCover">移除</button>':'');
    $('uploadCover').onclick=()=>$('coverFile').click();
    if(src)$('clearCover').onclick=()=>{coverData='';dirty=true;renderCover();refresh()};
  }
  $('coverFile').onchange=async e=>{
    const file=e.target.files[0];e.target.value='';
    if(!file)return;
    if(file.size>5*1024*1024)return toast('封面不能超过 5 MB');
    const reader=new FileReader();
    reader.onload=()=>{if(form.isConnected){coverData=reader.result;dirty=true;renderCover();refresh()}};
    reader.readAsDataURL(file);
  };
  function refresh(){
    const text=f.body.value.trim(), title=f.title.value.trim();
    $('headline').hidden=show&&!!title;
    if(!$('headline').hidden){
      $('headline').style.height='auto';
      $('headline').style.height=($('headline').scrollHeight+1)+'px';
    }
    $('writing').hidden=show;$('previewPane').hidden=!show;
    $('writeMode').classList.toggle('active',!show);
    $('previewMode').classList.toggle('active',show);
    $('wordCount').textContent=countWords(text)+' 字';
    $('copyBody').disabled=loading||(!text&&!originalHtml)||!!(item.slot&&figures.length!==2);
    const warning=coverData===undefined?coverWarning(item,f.plan_date.value||item.published_on||S.today):coverData?'保存后将核对七天内的相似封面':'';
    const duplicate=title&&S.items.some(i=>i.id!==id&&i.title.trim()===title);
    $('warnings').textContent=[warning,duplicate?'已有同名稿件，请检查是否重复':''].filter(Boolean).join(' · ');
    if(show){
      const html=text?draftHtml(text,figures):originalHtml;
      const missing=item.report_date?'这期日报文件已不在本地报告目录。':'该稿件还没有正文。';
      $('pagePreview').innerHTML=`<h2>${esc(title||'未命名稿件')}</h2>`+
        (html?`<div id="articleBody">${html}</div>`:empty(loading?'正在载入日报…':missing+'<br>可切换到编辑填写正文。'))+
        (daily?`<a class="original" href="${dailyLink(item)}" target="_blank">打开该期日报 ↗</a>`:'');
    }
  }
  $('writeMode').onclick=()=>{show=false;refresh();f.body.focus()};
  $('previewMode').onclick=()=>{show=true;refresh()};
  $('copyTitle').onclick=()=>copyText(f.title.value);
  $('copyBody').onclick=()=>{show=true;refresh();copyArticle()};
  $('sizes').onclick=e=>{
    if(!e.target.dataset.width)return;
    $('pagePreview').style.width=e.target.dataset.width+'px';
    for(const b of $('sizes').children)b.classList.toggle('active',b===e.target);
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    if(!f.title.value.trim()){show=false;refresh();f.title.focus();return toast('请填写标题')}
    if(f.status.value==='已发布'&&item.status!=='已发布'&&!publishConfirm())return;
    const out={...Object.fromEntries(new FormData(form)),id,revision:item.revision};
    for(const [key] of checks)out[key]=f[key].checked;
    if(coverData!==undefined)out.cover_data=coverData.split(',')[1]||'';
    $('saveArticle').disabled=true;
    form.inert=true;
    const result=await save('items',out);
    form.inert=false;
    if(!result){if(form.isConnected)$('saveArticle').disabled=false;return}
    dirty=false;editor.close();
    const saved=getItem(result.id);
    const warning=saved&&coverWarning(saved,saved.plan_date||saved.published_on||S.today);
    toast(warning||'稿件已保存');
  };
  renderCover();editor.showModal();refresh();if(!id)f.title.focus();
  if(item.slot)fetch('/api/illustrations/'+id).then(r=>r.json()).then(rows=>{figures=rows})
    .catch(()=>toast('配图读取失败')).finally(()=>{loading=false;if(form.isConnected)refresh()});
  if(daily)fetch(dailyLink(item)).then(r=>r.ok?r.text():'').then(html=>{
    const article=new DOMParser().parseFromString(html,'text/html').getElementById('article');
    originalHtml=article?.outerHTML||'';
  }).catch(()=>toast('日报读取失败')).finally(()=>{loading=false;if(form.isConnected)refresh()});
}

function editAsset(id,news=false){
  form(id?'编辑素材':news?'添加线索':'新增素材',
    [['name','名称'],['kind','类型'],['origin','媒体或账号'],['location','位置或原文链接'],['note','日期与备注','area'],['ready','就绪','check']],
    id?find('assets',id):{kind:news?'资讯':'稿件',ready:news},v=>api('/api/assets',v));
  $('dlgForm').elements.name.required=true;
}
function link(a){
  if(!/^https?:\/\//i.test(a.location))return esc(a.location);
  return `<a href="${esc(a.location)}" target="_blank" rel="noopener noreferrer">查看原文 ↗</a>`;
}
function cite(id){
  const a=find('assets',id);
  editItem(null,false,{title:a.name,sources:[a.origin,a.name,a.location,a.note].filter(Boolean).join('\n')});
}
function renderAssets(){
  if(tab!=='assets')return;
  const q=$('assetQ').value.trim().toLowerCase();
  const rows=S.assets.filter(a=>[a.name,a.kind,a.origin,a.location,a.note].join(' ').toLowerCase().includes(q)).reverse();
  $('assetList').innerHTML=rows.map(a=>`<div class="entry"><div><b>${esc(a.name)}</b>
    <p>${esc(a.origin||a.kind)} · ${a.ready?'已就绪':'待准备'}　${link(a)}</p>${esc(a.note)}</div>
    <div class="row"><button class="textBtn" onclick="cite(${a.id})">转为选题</button>
    <button onclick="editAsset(${a.id})">编辑</button><button class="danger" onclick="removeRow('assets',${a.id})">删除</button></div></div>`).join('')||empty(q?'未找到匹配的素材':'素材库还没有内容。可添加原文、数据或本地文件位置。');
}
$('assetQ').oninput=renderAssets;
let leads=[];
function topic(n){
  const r=leads[n];
  editItem(null,false,{title:r.name+'估值处在什么位置？',col:'估值观察',sources:signalText(r),note:'核对最新数据日期、估值口径与历史区间。'});
}
function signalText(r){
  return `${r.name} · ${r.source||'本地估值表'} · ${r.data_date} · 近10年估值温度 ${r.pct_10y}% · PE ${r.pe_value||'—'} · PB ${r.pb_value||'—'}`;
}
function renderRadar(){
  if(tab!=='radar')return;
  const local=radar==='local';
  const q=$('radarQ').value.trim().toLowerCase();
  const tech=radar==='tech';
  $('origin').hidden=radar!=='feeds';
  $('techSource').hidden=$('sortNews').hidden=$('refreshTech').hidden=!tech;
  $('tech').classList.toggle('active',tech);
  $('local').classList.toggle('active',local);$('feeds').classList.toggle('active',radar==='feeds');
  if(tech)return renderTech(q);
  if(local){
    leads=S.valuation_rows.filter(r=>r.pct_10y!=null&&r.data_date&&[r.name,r.code,r.source].join(' ').toLowerCase().includes(q))
      .sort((a,b)=>Math.abs(b.pct_10y-50)-Math.abs(a.pct_10y-50));
    $('signals').innerHTML='<p>按近 10 年估值温度偏离 50% 的幅度排序，数据日期见每条来源。</p><div class="panel">'+
      (leads.map((r,n)=>`<div class="entry"><div><b>${esc(r.name)}　${esc(r.pct_10y)}%</b><p>${esc(signalText(r))}</p></div>
      <button class="btn" onclick="topic(${n})">转为选题</button></div>`).join('')||empty(q?'未找到匹配的指数':'暂无估值数据，可先从本地库重算估值分位'))+'</div>';
  }else{
    const all=S.assets.filter(a=>a.kind==='资讯').reverse();
    const origins=new Map();
    for(const a of all){const key=a.origin||'未分类';origins.set(key,(origins.get(key)||0)+1)}
    const prior=$('origin').value;
    $('origin').innerHTML='<option value="">全部来源</option>'+[...origins].map(([name,n])=>
      `<option value="${esc(name)}" ${name===prior?'selected':''}>${esc(name)}（${n}）</option>`).join('');
    const chosen=$('origin').value;
    const assets=all.filter(a=>(!chosen||(a.origin||'未分类')===chosen)&&
      [a.name,a.origin,a.note,a.location].join(' ').toLowerCase().includes(q));
    $('signals').innerHTML=`<p>共 ${assets.length} 条资讯，来自手动添加和 RSS 导入。</p><div class="panel">`+
      (assets.map(a=>`<div class="entry"><div><b>${esc(a.name)}</b><p>${esc(a.origin)}　${esc(a.note)}　${link(a)}</p></div>
      <button class="btn" onclick="cite(${a.id})">转为选题</button></div>`).join('')||empty(all.length?'未找到匹配的线索':'导入 RSS 文件或添加线索，可在这里筛选外部资讯。'))+'</div>';
  }
}
$('radarQ').oninput=renderRadar;
$('origin').onchange=renderRadar;
for(const id of ['tech','local','feeds'])$(id).onclick=()=>{radar=id;$('radarQ').value='';renderRadar()};
$('importBtn').onclick=()=>$('importer').showModal();
$('feedFile').onchange=async e=>{
  const file=e.target.files[0];
  if(!file)return;
  if(file.size>5000000)return toast('请选择 5 MB 以内的文件');
  $('feedText').value=await file.text();
};
$('importForm').onsubmit=async e=>{
  e.preventDefault();
  const xml=new DOMParser().parseFromString($('feedText').value,'application/xml');
  const channel=xml.querySelector('channel > title, feed > title')?.textContent||'';
  const entries=[...xml.querySelectorAll('item, entry')].map(entry=>{
    const link=entry.querySelector('link[rel="alternate"]')||entry.querySelector('link');
    const date=entry.querySelector('pubDate, published, updated')?.textContent;
    return {name:entry.querySelector('title')?.textContent.trim(),location:(link?.getAttribute('href')||link?.textContent||'').trim(),origin:channel.trim(),note:date||''};
  }).filter(a=>a.name&&/^https?:\/\//.test(a.location));
  if(!entries.length||xml.querySelector('parsererror'))return toast('无法解析，请检查 XML、标题或原文链接');
  radar='feeds';$('origin').value='';$('radarQ').value='';
  const r=await save('sources',{entries});
  if(r){$('importer').close();$('importForm').reset();toast('已导入 '+r.added+' 条，跳过重复 '+(entries.length-r.added)+' 条')}
};
$('reviewDay').onchange=renderReview;
function recentDay(){
  $('reviewDay').value=S.items.flatMap(i=>[i.plan_date,i.published_on,i.updated_at.slice(0,10)])
    .filter(d=>d&&d<=S.today).sort().pop()||S.today;
  renderReview();
}
function renderReview(){
  if(tab!=='review')return;
  const day=$('reviewDay').value||S.today;
  $('reviewDay').value=day;
  const articles=ordered().filter(i=>[i.plan_date,i.published_on,i.updated_at.slice(0,10)].includes(day));
  const planned=articles.filter(i=>i.plan_date===day).length;
  const published=articles.filter(i=>i.published_on===day).length;
  const assets=S.assets.filter(a=>a.updated_at.startsWith(day)).length;
  $('review').innerHTML=`<div class="panel"><div class="summary"><b>${esc(day)} 采编日报</b>
    <p>计划 ${planned} 篇　登记发布 ${published} 篇　更新素材 ${assets} 条</p>
    <span class="small">汇总当日排期、登记发布或最后修改的稿件。微信草稿以接口回查或人工确认为准。</span></div>
    ${articles.map(i=>`<div class="entry"><div><b>${esc(i.title)}</b>
      <p>${esc(i.status)} · ${i.body.trim()?countWords(i.body)+' 字':dailyAvailable(i)?'日报原文':'未录入正文'} · ${i.cover?'已上传封面':'未上传封面'} · ${i.draft_saved?'微信草稿已确认':'微信草稿未确认'}</p>
      ${esc(i.sources||'尚未记录来源')}<div class="danger">${esc(coverWarning(i,day))}</div></div>
      <button class="btn" onclick="editItem(${i.id},true)">查看稿件</button></div>`).join('')||empty('当日暂无稿件')}</div>`;
}
$('copyReview').onclick=()=>copyText($('review').innerText.replaceAll('查看稿件',''));

let syncingDot=false;
async function syncDot(manual){
  if(syncingDot||!S?.wechat.dot)return;
  syncingDot=true;
  const button=$('dotSync');
  button.disabled=true;button.textContent='正在同步 Dot 稿件…';
  try{
    let total=0,batch;
    do{
      batch=await api('/api/wechat/sync',{});
      if(!batch.ok)throw new Error(batch.error||'请检查服务器连接');
      total+=batch.added;
    }while(batch.more&&batch.added);
    if(total)await load();
    if(manual||total)toast(total?'已同步 '+total+' 篇微信草稿':'已是最新');
  }catch(e){toast('Dot 同步失败，'+e.message)}
  finally{button.disabled=false;button.textContent='同步 Dot 云端稿件';syncingDot=false}
}
$('dotSync').onclick=()=>syncDot(true);
function showWx(){
  const wx=S.wechat;
  $('dotSync').hidden=!wx.dot;
  $('wxProfile').textContent=[wx.account,wx.original_id,wx.appid].join(' · ');
  $('wxSecret').required=!wx.server;
  $('wxSecret').parentElement.hidden=!!wx.server;
  $('wxHint').textContent=wx.server?'通过 '+wx.server+' 调用微信接口，凭据只保存在服务器。验证连接只查询草稿总数。':'验证通过后存到本机用户目录的专用文件，仅当前系统用户可读。更换密钥时重新验证。';
  $('wxVerify').textContent=wx.server?'验证服务器连接':'验证并保存';
  $('wxMsg').textContent=!wx.server&&wx.configured?'本机已配置密钥。':'';
  $('wxDialog').showModal();
}
$('wxDialog').onclose=()=>$('wxForm').reset();
$('wxForm').onsubmit=async event=>{
  event.preventDefault();
  $('wxVerify').disabled=true;$('wxMsg').textContent='正在验证…';
  try{
    const r=await api('/api/wechat/connect',S.wechat.server?{}:{secret:$('wxSecret').value});
    $('wxMsg').textContent=!r.ok?r.error:!S.wechat.server?'微信凭据验证通过，已保存。':
      r.mode==='stable'?'连接正常，可自动获取微信访问凭据。':'连接正常。服务器使用临时访问凭据，到期需更新。';
    if(r.ok)await load();
  }catch{$('wxMsg').textContent='连接失败，请检查本地工作台'}
  finally{$('wxVerify').disabled=false;$('wxSecret').value=''}
};
let news=null,newsLoading=false;
async function fetchTech(refresh){
  if(newsLoading)return;
  newsLoading=true;$('refreshTech').disabled=true;
  try{
    const value=refresh?await api('/api/tech'):await (await fetch('/api/tech')).json();
    if(!value.items)throw new Error(value.error);
    news=value;
    if(tab==='radar'&&radar==='tech')renderRadar();
  }catch(err){toast(err.message)}
  finally{newsLoading=false;$('refreshTech').disabled=false}
}
$('refreshTech').onclick=()=>fetchTech(true);
$('techSource').onchange=$('sortNews').onchange=renderRadar;
function useLead(n){
  const r=news.items[n];
  editItem(null,false,{title:r.title,col:'科技',sources:[r.url,r.discussion].filter((s,i)=>s&&(!i||s!==r.url)).join('\n'),note:r.source+' · '+r.signal+' · '+news.time});
}
function renderTech(q){
  if(!news){$('signals').innerHTML=empty('读取热点…');fetchTech(false);return}
  const selected=$('techSource').value, sort=$('sortNews').value;
  $('techSource').innerHTML='<option value="">全部科技来源</option>'+Object.entries(news.feeds).map(([name,v])=>`<option value="${esc(name)}" ${selected===name?'selected':''}>${esc(name)} · ${v.count}${v.error?'（失败）':''}</option>`).join('');
  const rows=news.items.filter(r=>(!selected||r.source===selected)&&[r.title,r.source,r.summary].join(' ').toLowerCase().includes(q)&&r[sort]!=null).sort((a,b)=>b[sort]-a[sort]);
  const errors=Object.keys(news.feeds).filter(k=>news.feeds[k].error);
  $('signals').innerHTML=`<div class="panel"><div class="summary"><b>科技选题 · ${rows.length} 条</b>
    <p>${esc(news.time?.slice(0,16).replace('T',' ')||'尚未采集')}　${Object.keys(news.feeds).length} 个来源　${errors.length?'本轮失败 · '+esc(errors.join('、')):''}</p>
    <span class="small">综合热度参考站内互动、榜单位置、时效与跨站相似标题。评论量只代表讨论活跃程度。</span></div>
    ${rows.map(r=>`<div class="entry news"><div><b>${esc(r.title)}</b>
    <p>${esc(r.source)}　${esc(r.signal)}　${r.used?'近七天已选　':''}<a target="_blank" rel="noopener noreferrer" href="${esc(r.url)}">原文 ↗</a>
    ${r.discussion&&r.url!==r.discussion?`　<a href="${esc(r.discussion)}" target="_blank" rel="noopener noreferrer">讨论 ↗</a>`:''}</p>
    <span class="small">${esc(r.summary?.slice(0,120))}</span></div>
    <strong>${r.score.toFixed(1)}</strong>
    <button class="btn" onclick="useLead(${news.items.indexOf(r)})">转为选题</button></div>`).join('')||empty('暂无匹配的科技线索，可点击「采集热点」')}</div>`;
}
