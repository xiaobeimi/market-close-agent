"""Single-page UI for the local self-media workbench (no external assets)."""

import json
from pathlib import Path

from .data_center import GROUPS
from .valuation_article import COLUMNS

ASSETS = Path(__file__).parent / "assets"

PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>投研工作台</title>
<link rel="icon" href="data:,">
<style>
:root{--card:#fff;--green:#1a9e54;--lgreen:#7bc47f;--orange:#e8912d;--red:#d64541}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font-size:14px}
.btn.primary{background:var(--accent);color:#fff;border-color:var(--accent)}
.btn:disabled{opacity:.55;cursor:wait}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;
padding:14px 16px;margin-bottom:14px}
.meta{color:var(--muted);font-size:12px;line-height:1.6}
.tag{display:inline-block;border-radius:999px;padding:1px 9px;font-size:12px;color:#fff}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:12px}
.ind b{font-size:20px}.ind .name{color:var(--muted)}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:7px 8px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}
th{background:#10243e;color:#fff}.scroll{overflow-x:auto}
.bar{position:relative;width:130px;height:10px;border-radius:5px;
background:linear-gradient(90deg,var(--green),var(--lgreen),#f2c94c,var(--orange),var(--red))}
.bar i{position:absolute;top:-3px;width:3px;height:16px;background:#111;border-radius:2px}
dialog{border:1px solid var(--line);border-radius:12px;padding:18px;width:min(520px,92vw)}
dialog label{display:block;margin:9px 0 3px;color:var(--muted);font-size:12px}
dialog input,dialog select,dialog textarea{width:100%;padding:7px;border:1px solid var(--line);border-radius:8px}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
#toast{position:fixed;bottom:18px;left:50%;transform:translateX(-50%);background:#10243e;
color:#fff;padding:9px 18px;border-radius:999px;display:none;max-width:92vw}
h2.sec{background:#10243e;color:#fff;padding:8px 14px;border-radius:8px;font-size:15px}
.small{font-size:12px;color:var(--muted)}a{color:var(--accent)}
.modrow{padding:10px 0;border-bottom:1px solid var(--line)}
.modrow .name{font-weight:600;min-width:240px}
#consoleLog{background:#10243e;color:#d7e2ef;padding:12px;border-radius:8px;
max-height:360px;overflow:auto;white-space:pre-wrap;font-size:12px;margin:10px 0 0;
font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.valtools{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:12px}
.valtools input{max-width:230px;border-radius:18px;padding:8px 14px}
.valtools .btn[aria-pressed="true"]{background:#10243e;color:white}
#valTables td{font-variant-numeric:tabular-nums}
#valTables .source{color:#146553;font-size:11px}
#valTables .mainval{background:#eef6f3}
#valTables .sec span{font-weight:400;color:#cad7e6;font-size:13px;margin-left:10px}
@media(max-width:760px){#valTables tr>*:first-child{position:sticky;left:0;background:#fff;z-index:1}
#valTables tr>th:first-child{background:#10243e}#valTables .scroll{padding:0}}
</style><style>/* publishing.css */</style><style>/* data_center.css */
/* warehouse.css */</style></head><body>
<button class="mobileNav" id="mobileNav" aria-label="打开导航"><i data-icon="menu"></i>投研工作台</button>
<div id="veil"></div>
<aside id="sidebar">
<h1><svg width="34" height="34" viewBox="0 0 34 34" aria-hidden="true"><rect width="34" height="34" rx="10" fill="#335fff"/><path fill="#aac6ff" d="m6 12 9-5v18l-9 4z"/><path fill="white" d="m12 15 15-8v15l-15 7z"/><path fill="#335fff" d="m15 18 9-4.8v2L15 20zm0 4 6-3.2v2L15 24z"/></svg>投研工作台</h1>
<nav>
<div>内容管理</div>
<button data-tab="pipeline" class="on"><i data-icon="layout"></i>发文工作台</button>
<button data-tab="radar"><i data-icon="radar"></i>选题雷达</button>
<button data-tab="assets"><i data-icon="folder"></i>素材库</button>
<button data-tab="review"><i data-icon="book"></i>采编日报</button>
<div>投研工具</div>
<button data-tab="data"><i data-icon="database"></i>数据中心</button>
<button data-tab="valuation"><i data-icon="chart"></i>指数估值观察表</button>
<button data-tab="report"><i data-icon="file"></i>报告生成</button>
<button data-tab="console"><i data-icon="settings"></i>控制台</button>
</nav>
<div class="sideFoot">
<button id="refreshBtn"><i data-icon="calc"></i>重算估值分位</button>
<button id="syncButton"><i data-icon="refresh"></i><span id="catchupBtn">抓取最近数据落库</span></button>
<div id="service">正在连接本地服务</div>
</div></aside>
<main>
<div class="headline"><h2 id="pageName">发文工作台</h2><span id="today"></span>
<div id="actions">
<button class="btn" id="wxSetup" onclick="showWx()">微信接入</button>
<a class="btn" href="https://mp.weixin.qq.com/" target="_blank" rel="noopener noreferrer"><svg width="19" height="19" viewBox="0 0 24 24" fill="#11b764"><path d="M10 3C5 3 1 6.3 1 10.4c0 2.3 1.3 4.4 3.4 5.7l-.9 3.2 3.6-1.9c1 .3 2 .4 3.1.4a7 7 0 0 1-.7-3c0-4 3.8-7 8.3-7h.6C17.2 5 14 3 10 3Z"/><path d="M23.7 15c0-3.3-3-6-6.6-6s-6.7 2.7-6.7 6 3 6 6.7 6c.8 0 1.6-.1 2.3-.4l3 1.5-.8-2.6a5.6 5.6 0 0 0 2.1-4.5Z"/><g fill="white"><circle cx="7" cy="8" r="1.15"/><circle cx="13" cy="8" r="1.15"/><circle cx="15" cy="13.6" r="1"/><circle cx="19.3" cy="13.6" r="1"/></g></svg>微信公众平台<i data-icon="external"></i></a>
<button class="btn primary" onclick="editItem()"><i data-icon="plus"></i>新建稿件</button>
</div></div>
<section id="tab-pipeline">
<div class="lineTitle"><h3>待发布 <small id="pendingCount"></small></h3>
<div class="row"><button class="square" id="back" aria-label="上一组"><i data-icon="left"></i></button>
<button class="square" id="next" aria-label="下一组"><i data-icon="right"></i></button></div></div>
<div id="queue"></div>
<div class="lineTitle libraryHead"><h3>稿件管理</h3>
<div class="row tools">
<label class="search"><i data-icon="search"></i><input type="search" id="q" placeholder="搜索标题、栏目或备注" aria-label="搜索稿件"></label>
<button id="filters" class="btn" aria-expanded="false"><i data-icon="filter"></i>筛选</button>
<div class="switch"><button id="list" title="列表视图" aria-label="列表视图"><i data-icon="list"></i></button><button id="board" title="看板视图" aria-label="看板视图"><i data-icon="board"></i></button></div>
</div></div>
<div class="panel">
<div id="conditions" class="row" hidden><select aria-label="栏目" id="category"></select>
<select id="level" aria-label="优先级"><option value="">全部优先级</option><option>高</option><option>中</option><option>低</option></select>
<select id="period" aria-label="排期"><option value="">全部排期</option><option>今天</option><option>已逾期</option><option>未排期</option></select>
<button class="textBtn" id="reset">清除筛选</button></div>
<div id="stages"></div>
<div id="pipeline"></div>
</div>
</section>
<section id="tab-assets" hidden>
<div class="lineTitle"><label class="search"><i data-icon="search"></i><input id="assetQ" type="search" placeholder="搜索素材"></label>
<button class="btn primary" onclick="editAsset()"><i data-icon="plus"></i>新增素材</button></div>
<div id="assetList" class="panel"></div>
</section>
<section id="tab-radar" hidden>
<div class="lineTitle"><div class="switch"><button id="tech">科技热点</button><button id="local">估值线索</button><button id="feeds">外部资讯</button></div>
<div class="row"><button class="btn primary" id="refreshTech"><i data-icon="refresh"></i>采集热点</button><button class="btn" id="importBtn"><i data-icon="upload"></i>导入 RSS</button>
<button class="btn" onclick="editAsset(null,true)">添加线索</button></div></div>
<div class="row" id="radarTools">
<label class="search"><i data-icon="search"></i><input type="search" id="radarQ" placeholder="搜索线索或来源" aria-label="搜索线索或来源"></label>
<select id="techSource" aria-label="科技来源" hidden></select>
<select id="sortNews" aria-label="热点排序" hidden><option value="score">综合热度</option><option value="comments">讨论最多</option><option value="stars">今日 Star 增长</option></select>
<select id="origin" aria-label="来源筛选" hidden></select></div>
<div id="signals"></div></section>
<section id="tab-review" hidden><div class="lineTitle"><input type="date" aria-label="日报日期" id="reviewDay"><button class="textBtn" onclick="recentDay()">最近有稿日</button><button class="btn" id="copyReview"><i data-icon="copy"></i>复制日报</button></div><div id="review"></div></section>
<section id="tab-data" hidden>
<div id="researchGroups" aria-label="数据分类"></div>
<div id="research">
<div id="researchTools"></div>
<div id="researchInfo"></div>
<div id="researchCards"></div>
</div>
<div id="manualIndicators" hidden>
<div class="row" style="margin-bottom:12px"><button class="btn primary" onclick="editIndicator()">+ 新增指标卡</button>
<span class="small">数值均为快照，数据日期见卡片；不自动抓取。</span></div>
<div id="indicators"></div>
</div>
</section>
<section id="tab-valuation" hidden>
<div class="card" style="display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap">
<div><b style="font-size:17px">指数估值观察表</b><b style="font-size:17px" id="valDate"></b></div>
<div class="row"><button class="btn primary" id="valuationArticleBtn">公众号文章（一键复制）</button>
<img src="/assets/wechat-qrcode.png" alt="公众号关注二维码" style="height:96px;width:auto;max-width:100%"></div></div>
<div class="valtools">
<button class="btn" data-view="all">综合观察</button>
<button class="btn" data-view="market">market 表</button>
<button class="btn" data-view="original">本地缓存</button>
<input type="search" id="valSearch" placeholder="搜索指数名称或代码" aria-label="搜索指数名称或代码">
<span class="meta" id="valCount"></span></div>
<div id="valTables"></div>
<div class="card"><b>四档判断与操作参考</b>
<div class="meta">低估（分位≤20%）：分批买入 · 合理偏低（20%–50%）：可定投 ·
合理偏高（50%–80%）：持有或小幅调仓 · 高估（≥80%）：分批止盈</div>
<div class="meta" id="rateInfo"></div></div>
</section>
<section id="tab-report" hidden>
<div class="card"><b style="font-size:17px">报告生成</b>
<div class="meta" style="margin-top:6px">所有报告都在这里生成：收盘日报在最前面，
下面是晨报、汇金、巴菲特等专题报告。生成前自动补最近数据，同一时间只跑一个任务，
完成或失败都会在按钮下方显示时间和结果。</div></div>
<div class="card"><b style="font-size:17px">收盘日报</b>
<div class="meta" style="margin-top:6px">七个模块：行情汇总 · 市场估值锚 · 股债性价比 ·
宽基涨跌幅 · 两融数据 · 股指期货 · 铜油比与巴菲特指数。生成前自动补最近数据，
生成后旧日报自动清理，只保留最新一份，并自动进入发文工作台「待发布」。</div>
<div class="row" style="margin-top:14px">
<button class="btn primary" id="dailyBtn">生成收盘日报</button>
<a class="btn" id="dailyLink" href="/daily-report" target="_blank" hidden>打开日报（复制到公众号）</a>
<span class="small" id="dailyStatus"></span></div>
<div class="meta" id="dailyHint" style="margin-top:10px"></div></div>
<div id="reportTasks"></div>
</section>
<section id="tab-console" hidden>
<div id="warehouseHead" class="card">
<div class="row"><div><h3>报告数据检查</h3><div id="warehouseSummary" role="status"></div></div>
<div class="row"><button class="btn" id="warehouseRefresh">重新检查</button>
<button class="btn primary" id="warehouseSync">抓取最近数据</button></div></div>
<div class="meta">检查报告补库涉及的序列，16 点前按上一工作日。日期范围为各序列最新记录的起止日期。未覆盖的交易日历、利率、商品与全球指标按工作日估算，休市或披露延迟也会显示待核对。</div>
<div class="meta" id="warehouseRun"></div></div>
<div class="wh-tools"><div id="warehouseFilters" aria-label="数据集筛选"></div>
<input type="search" id="warehouseSearch" aria-label="搜索数据集" placeholder="搜索名称或数据集代码"></div>
<div id="consoleTasks"></div>
<div class="card"><b>批量任务与测试</b>
<div class="meta">数据抓取与维护在这里完成，同一模块的增量、全量放在同一行。同一时间只运行一个任务。</div>
<div id="warehouseOther"></div></div>
<div class="card"><b>运行日志</b>
<div class="meta" style="margin-top:6px">显示当前或最近一次任务的输出；失败时也会留下完整报错。</div>
<pre id="consoleLog">尚无运行日志</pre></div>
<div class="card"><b>维护</b>
<div class="row" style="margin-top:10px">
<button class="btn" id="restartBtn">重启工作台（代码更新后点这个）</button>
<span class="small">开机自动启动已配置；重启后等几秒刷新页面。</span></div></div>
</section>
</main>
<dialog id="dlg"><form method="dialog" id="dlgForm"></form></dialog>
<dialog id="wxDialog"><form id="wxForm" autocomplete="off">
<h3>连接微信草稿箱</h3>
<p id="wxProfile"></p>
<p>仅上传封面、正文配图并保存草稿。发布和群发由你在微信公众平台操作。</p>
<label>AppSecret<input id="wxSecret" type="password" required autocomplete="new-password" placeholder="在此设备输入公众号密钥"></label>
<p class="small" id="wxHint"></p>
<button class="btn" type="button" id="dotSync" hidden>同步 Dot 云端稿件</button>
<p id="wxMsg" role="status"></p>
<div class="row"><button class="btn primary" id="wxVerify">验证并保存</button><button type="button" class="btn" onclick="$('wxDialog').close()">关闭</button></div>
</form></dialog>
<dialog id="editor"></dialog>
<dialog id="importer"><form id="importForm"><b>导入外部资讯</b>
<p>选择 RSS 或 Atom 文件，也可以粘贴 XML。每次最多 500 条，按原文链接去重，同步收入素材库。</p>
<input type="file" accept=".xml,.rss,.atom" id="feedFile">
<textarea id="feedText" rows="8" required placeholder="粘贴 RSS 或 Atom 内容"></textarea>
<div class="row"><button type="submit" class="btn primary">确认导入</button>
<button type="button" class="btn" onclick="$('importer').close()">取消</button></div></form></dialog>
<div id="toast" role="status"></div>
<script>
let S=null,tab='pipeline';
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function toast(m){const t=toast.node??=$('toast'); const host=document.querySelector('dialog[open]')||document.body;host.append(t);clearTimeout(toast.timer);t.textContent=m;t.style.display='block';
toast.timer=setTimeout(()=>t.style.display='none',4200)}
async function api(path,body){const r=await fetch(path,{method:'POST',
headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});
return r.json()}
async function load(){
try{S=await (await fetch('/api/state',{cache:'no-store'})).json()}
catch(e){$('service').textContent='连接断开，请刷新';$('service').className='';return}
$('service').textContent='本地服务正常';$('service').className='online';render()}
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{
tab=b.dataset.tab;document.body.classList.remove('menuOpen');
$('actions').hidden=tab!=='pipeline';$('pageName').textContent=b.textContent;window.scrollTo(0,0);document.querySelectorAll('nav button').forEach(x=>
x.classList.toggle('on',x===b));['pipeline','radar','assets','review','data','valuation','report','console'].forEach(t=>
$('tab-'+t).hidden=t!==tab);if(tab==='data')dataCenter.refresh();if(tab==='console')warehouse.refresh();render()});
function judge(p){if(p==null||p==='')return['待接入','#999'];
p=+p;return p<=20?['低估','var(--green)']:p<=50?['合理偏低','var(--lgreen)']:
p<=80?['合理偏高','var(--orange)']:['高估','var(--red)']}
function render(){if(!S)return;renderPipeline();if(tab==='data')renderData();if(tab==='valuation')renderVal();renderConsole();
const c=S.catchup;$('syncButton').disabled=!!S.busy;
$('refreshBtn').disabled=!!S.busy;$('restartBtn').disabled=!!S.busy;
$('valuationArticleBtn').disabled=!!S.busy;
$('catchupBtn').textContent=c.running?'补库中…':'抓取最近数据落库';
const d=S.daily||{};$('dailyBtn').disabled=!!S.busy;
$('dailyBtn').textContent=d.running?'日报生成中…':'生成收盘日报';
$('dailyLink').hidden=!d.latest;
$('dailyStatus').textContent=d.running?'正在补库并生成日报…':
(d.latest?'最新日报 '+d.latest.trade_date+'（生成于 '+
(d.latest.generated_at||'未知')+'）':'尚无日报');
const dres=d.result||{};
if(dres.error&&!d.running){$('dailyHint').innerHTML=
'<span style="color:var(--red)">上次生成失败：</span>'+esc(String(dres.error).split('\n')[0])+
'<details><summary>看错误详情</summary><pre style="white-space:pre-wrap">'+
esc(dres.detail||dres.error)+'</pre></details>'}
else{$('dailyHint').textContent=(d.target_date&&d.running?
'正在生成 '+d.target_date+' 的日报（周末或16:00前自动按最近交易日）。':'')+
(d.latest?'打开的是上面这个日期的日报；改版或新交易日后要先点「生成收盘日报」，链接内容才会更新。':
'还没有日报，点「生成收盘日报」生成第一份。')}}

function taskStatus(t){const st=t.state||{},r=st.result||{};
if(st.running)return '运行中…（开始于 '+(st.started_at||'')+'）';
if(!st.finished_at)return t.latest?'最新产物 '+t.latest.name+'（生成于 '+t.latest.generated_at+'）':'尚未运行';
const when='上次运行 '+st.finished_at+'：';
if(r.error)return when+'<span style="color:var(--red)">失败</span> '+
esc(String(r.error).split('\n')[0])+
'<details><summary>看错误详情</summary><pre style="white-space:pre-wrap">'+
esc(r.error)+'</pre></details>';
return when+'<span style="color:var(--green)">成功</span> '+esc(r.summary||'')+
(r.detail?'<details><summary>看输出</summary><pre style="white-space:pre-wrap">'+
esc(r.detail)+'</pre></details>':'')}
function renderTasks(elId,keepGroup){const tasks=(S.tasks||[]).filter(t=>keepGroup(t.group));
const groups=[...new Set(tasks.map(t=>t.group))];
$(elId).innerHTML=groups.map(g=>'<h2 class="sec">'+esc(g)+'</h2>'+
'<div class="card">'+tasks.filter(t=>t.group===g).map(t=>{
return '<div style="padding:8px 0;border-bottom:1px solid var(--line)">'+
'<div class="row"><button class="btn'+(t.id==='full-history'?' primary':'')+
'" data-task="'+esc(t.id)+'" '+(S.busy?'disabled':'')+'>'+esc(t.label)+'</button>'+
(t.latest?'<a class="btn" href="/report/'+esc(t.id)+'" target="_blank">打开最新报告</a>':'')+
'</div><div class="meta" style="margin-top:5px">'+taskStatus(t)+'</div></div>'}).join('')+
'</div>').join('')}
/* warehouse.js */
function renderConsoleLog(){const el=$('consoleLog');if(!el)return;
const tasks=S.tasks||[];
const running=tasks.find(t=>t.state&&t.state.running);
const finished=tasks.filter(t=>t.state&&t.state.finished_at)
.sort((a,b)=>a.state.finished_at<b.state.finished_at?1:-1)[0];
const current=running||finished;
const logs=(current&&current.state&&current.state.logs)||[];
const stick=el.scrollHeight-el.scrollTop-el.clientHeight<40;
el.textContent=logs.length?logs.join('\n'):'尚无运行日志';
if(stick)el.scrollTop=el.scrollHeight}
function renderConsole(){renderTasks('reportTasks',g=>g==='报告生成');
warehouse.renderConsoleTasks();renderConsoleLog()}
for(const container of ['reportTasks','consoleTasks','warehouseOther']){
$(container).onclick=e=>{const btn=e.target.closest('button[data-task]');if(btn&&!btn.disabled)startTask(btn.dataset.task)}
}
let polling=false;
function pollTasks(){if(polling)return;polling=true;
const timer=setInterval(async()=>{await load();
const running=S.busy;
if(!running){clearInterval(timer);polling=false;
const done=(S.tasks||[]).filter(t=>t.state&&t.state.finished_at)
.sort((a,b)=>a.state.finished_at<b.state.finished_at?1:-1)[0];
if(done){const r=done.state.result||{};
toast(r.error?done.label+' 失败：'+String(r.error).split('\n')[0]:
done.label+' 完成：'+(r.summary||''))}}},3000)}
async function startTask(id){const r=await api('/api/task',{id});
if(!r.ok){toast(r.error||'启动失败');return}
toast('任务已启动…');await load();pollTasks()}
$('restartBtn').onclick=async()=>{if(!confirm('重启工作台？页面会短暂断开，几秒后刷新即可。'))return;
const r=await api('/api/restart');
toast(r.ok?'工作台重启中，等几秒刷新页面':(r.error||'重启失败'))};
const STATUSES=['选题中','写作中','待排版','待发布','已发布'];
/* publishing.js */
/* data_center.js */
function renderData(){if(dataCenter.active())return;
const groups=[...new Set(S.indicators.map(i=>i.grp))];
$('indicators').innerHTML=groups.map(g=>'<h2 class="sec">'+esc(g)+'</h2><div class="grid">'+
S.indicators.filter(i=>i.grp===g).map(i=>'<div class="card ind"><div class="name">'+
esc(i.name)+'</div><b>'+esc(i.value)+'</b> <span>'+esc(i.change_pct)+'</span>'+
'<div class="meta">'+esc(i.data_date)+' · '+esc(i.source)+'<br>'+esc(i.extra)+'</div>'+
'<div class="row" style="margin-top:7px"><button class="btn" onclick="editIndicator('+
i.id+')">编辑</button><button class="btn" onclick="removeRow(\'indicators\','+i.id+
')">删除</button></div></div>').join('')+'</div>').join('')}
function bar(p){return p==null?'':'<div class="bar"><i style="left:calc('+p+'% - 1px)"></i></div>'}
let valView='all';
document.querySelectorAll('[data-view]').forEach(b=>b.onclick=()=>{valView=b.dataset.view;renderVal()});
$('valSearch').oninput=()=>renderVal();
function renderVal(){const st=S.settings;
document.querySelectorAll('[data-view]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.view===valView)));
const q=$('valSearch').value.trim().toLowerCase();
const source=valView==='original'?S.original_valuation_rows:S.valuation_rows;
const shown=source.filter(r=>(r.pe_value||r.pb_value)&&(valView!=='market'||r.fund_code)&&
[r.name,r.full_name,r.code,r.fund_code].join(' ').toLowerCase().includes(q));
$('valCount').textContent=shown.length+' 个指数';
const latest=shown.map(r=>r.data_date||'').sort().pop();
$('valDate').textContent=latest?'（最新交易日 '+latest+'）':'';
$('rateInfo').textContent='无风险利率参考：中国10年国债 '+(st.cn10y||'—')+
' · 美国10年国债 '+(st.us10y||'—')+' · 中美利差 '+(st.spread||'—');
const sections=[...new Set(shown.map(r=>r.section))];
$('valTables').innerHTML=sections.map(sec=>{
const rows=shown.filter(r=>r.section===sec);
if(sec!=='A股核心宽基')rows.sort((a,b)=>(a.temperature_10y??999)-(b.temperature_10y??999));
const headings=/* valuation.columns */;
return '<h2 class="sec">'+esc(sec)+'<span>'+rows.length+' 个</span></h2><div class="card scroll"><table><thead><tr>'+
headings.map(label=>'<th>'+esc(label)+'</th>').join('')+'</tr></thead><tbody>'+
rows.map(r=>{
const temp=r.temperature_10y, j=judge(temp);
const pct=p=>p==null?'—':Number(p).toFixed(1)+'%';
const pair=k=>'<td>'+(r[k+'_value']?'<b>'+esc(r[k+'_value'])+'</b><div class="small">5年分位 '+pct(r[k+'_pct_5y'])+
'<br>10年分位 '+pct(r[k+'_pct_10y'])+'</div>':'—')+'</td>';
return '<tr><td title="'+esc([r.source,r.data_date].filter(Boolean).join(' · '))+'"><b>'+esc(r.full_name||r.name)+'</b><div class="small">'+
esc(r.fund_code||r.code)+'</div></td>'+pair('pe')+pair('pb')+
'<td title="近10年估值温度"><b>'+pct(temp)+'</b>'+bar(temp)+'</td>'+
'<td><span class="tag" style="background:'+j[1]+'">'+j[0]+'</span></td></tr>'}).join('')+'</tbody>'+
'</table></div>'}).join('')||'<div class="card">'+(q?'未找到匹配的指数':'请在控制台运行同花顺基金指数估值全量抓取')+'</div>'}

function form(title,fields,values,onSave){const f=$('dlgForm');
f.innerHTML='<b>'+title+'</b>'+fields.map(([k,label,type,opts])=>{
const v=values[k]??'';
if(type==='select')return '<label>'+label+'</label><select name="'+k+'">'+
opts.map(o=>'<option '+(o===v?'selected':'')+'>'+o+'</option>').join('')+'</select>';
if(type==='check')return '<label><input type="checkbox" name="'+k+'" '+
(v?'checked':'')+' style="width:auto"> '+label+'</label>';
if(type==='area')return '<label>'+label+'</label><textarea name="'+k+'" rows="3">'+
esc(v)+'</textarea>';
return '<label>'+label+'</label><input name="'+k+'" value="'+esc(v)+'" '+
(type==='number'?'type="number" step="0.1"':'')+'>'}).join('')+
'<div class="row" style="margin-top:14px"><button class="btn primary" id="saveBtn">保存</button>'+
'<button class="btn" formnovalidate onclick="document.getElementById(\'dlg\').close()">取消</button></div>';
$('dlg').showModal();
$('saveBtn').onclick=async e=>{e.preventDefault();const out={...values};
fields.forEach(([k,,type])=>{const el=f.elements[k];
out[k]=type==='check'?el.checked:type==='number'?(el.value===''?null:+el.value):el.value});
try{const result=await onSave(out);if(!result.ok)return toast(result.error)}
catch(e){return toast('保存失败，请检查本地连接')}$('dlg').close();load()}}
const find=(list,id)=>S[list].find(x=>x.id===id)||{};
function editIndicator(id){form(id?'编辑指标卡':'新增指标卡',
[['name','名称'],['grp','分组'],['value','当前值'],['change_pct','涨跌'],
['data_date','数据日期'],['source','来源'],['extra','补充说明','area']],
find('indicators',id),v=>api('/api/indicators',v))}
$('refreshBtn').onclick=async()=>{$('refreshBtn').disabled=true;
const r=await api('/api/refresh-valuation');
toast('已重算：'+(r.updated||[]).join('、')+'；无本地历史未动：'+(r.skipped||[]).length+' 行');
$('refreshBtn').disabled=false;load()};
$('syncButton').onclick=async()=>{const r=await api('/api/catchup');
if(!r.ok){toast(r.error||'启动失败');return}
toast('补库已启动，抓最近数据落库中…');load();
const timer=setInterval(async()=>{await load();
if(!S.catchup.running){clearInterval(timer);const res=S.catchup.result||{};
toast(res.error?'补库失败：'+res.error:
'补库完成，执行成功 '+(res.updated||[]).length+' 项，其中仍待核对 '+(res.pending||[]).length+
' 项，失败 '+(res.failed||[]).length+' 项。详情见控制台')}},3000)};
$('valuationArticleBtn').onclick=async()=>{
const reportWindow=window.open('about:blank','_blank');
if(reportWindow){reportWindow.document.write('<meta charset="utf-8"><p style="font:16px -apple-system,sans-serif;padding:24px">正在更新最近缺失交易日数据并生成报告…</p>');reportWindow.document.close()}
const r=await api('/api/catchup');
if(!r.ok){if(reportWindow)reportWindow.close();toast(r.error||'启动失败');return}
toast('正在更新最近缺失交易日数据并生成报告…');load();
const timer=setInterval(async()=>{await load();
if(!S.catchup.running){clearInterval(timer);const res=S.catchup.result||{};
if(res.error){if(reportWindow)reportWindow.close();toast('报告生成失败：'+res.error);return}
const note=(res.failed?.length||res.pending?.length)?'报告已生成；部分数据未更新，已使用最近可用交易日':'报告已生成';
toast(note);
if(reportWindow&&!reportWindow.closed)reportWindow.location='/valuation-article';
else window.location='/valuation-article'}} ,1000)};
$('dailyBtn').onclick=async()=>{const r=await api('/api/daily');
if(!r.ok){toast(r.error||'启动失败');return}
toast('日报生成已启动'+(r.target_date?'（数据日期 '+r.target_date+'）':'')+'，补库后自动生成…');load();
const timer=setInterval(async()=>{await load();
if(!S.daily.running){clearInterval(timer);const res=S.daily.result||{};
toast(res.error?'日报生成失败：'+res.error:
'日报已生成（'+res.trade_date+'），旧日报已清理，已进入发文工作台待发布。点「打开日报」复制到公众号')}} ,3000)};
load().then(()=>{if(S&&S.busy)pollTasks();
if(S?.wechat.dot)syncDot(false);
if(S&&location.hash==='#wechat')showWx();
if(S&&location.hash==='#tech')document.querySelector('[data-tab="radar"]').click();
if(S&&location.hash==='#console')document.querySelector('[data-tab="console"]').click();
if(S&&location.hash==='#data')document.querySelector('[data-tab="data"]').click();
if(S&&location.hash.startsWith('#article-')&&getItem(Number(location.hash.slice(9))))editItem(Number(location.hash.slice(9)),true)});
</script></body></html>
"""

for name in ("publishing.css", "publishing.js", "data_center.css", "data_center.js", "warehouse.css", "warehouse.js"):
    PAGE = PAGE.replace(f"/* {name} */", (ASSETS / name).read_text(encoding="utf-8"))

PAGE = PAGE.replace("/* research.groups */", json.dumps({k: v[0] for k, v in GROUPS.items()}, ensure_ascii=False))
PAGE = PAGE.replace("/* valuation.columns */", json.dumps(COLUMNS, ensure_ascii=False))
