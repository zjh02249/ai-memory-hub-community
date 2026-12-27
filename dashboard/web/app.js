(() => {
'use strict';
const $ = id => document.getElementById(id);
const iconPaths = {
  orbit:'M14.5 12a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0M20.8 3.2C24 6.4 17.8 14 14 17.2S5.5 23 3.2 20.8C0 17.6 6.2 10 10 6.8S18.5 1 20.8 3.2ZM3.2 3.2C6.4 0 14 6.2 17.2 10S23 18.5 20.8 20.8C17.6 24 10 17.8 6.8 14S1 5.5 3.2 3.2Z',
  library:'M4 4h4v16H4zM11 4h3v16h-3zM16 5l3-1 3 15-3 1z',
  clock:'M3 11a9 9 0 1 1 2 7M3 5v6h6M12 7v6l3 2',
  star:'m12 2 3.05 6.3 6.95 1-5 4.9 1.2 6.9L12 17.8l-6.2 3.3L7 14.2 2 9.3l6.95-1z',
  help:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9 9a3 3 0 1 1 4.4 2.63C12 12.4 12 13 12 14m0 3h.01',
  lock:'M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3m-4 4v3',
  menu:'M3 6h18M3 12h18M3 18h18',right:'m9 5 7 7-7 7',
  search:'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0M16 16l5 5',
  refresh:'M20 10A8.4 8.4 0 0 0 5 6L3 9m0-6v6h6m-5 5a8.4 8.4 0 0 0 15 4l2-3m0 6v-6h-6',
  eye:'M2 12s3-7 10-7 10 7 10 7-3 7-10 7S2 12 2 12Zm13 0a3 3 0 1 1-6 0 3 3 0 1 1 6 0M3 3l18 18',
  minus:'M5 12h14',plus:'M5 12h14M12 5v14',
  fit:'M3 9V4h5m8 0h5v5M3 15v5h5m8 0h5v-5',
  pulse:'M2 12h5l3-9 4 18 3-9h5',power:'M12 2v10M6 5a9 9 0 1 0 12 0',close:'M6 6l12 12M6 18 18 6',
  layers:'m12 3 10 5.5L12 14 2 8.5zM2 13l10 5 10-5M2 17l10 5 10-5',
  folder:'M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 10h18',
  nodes:'M3 3h7v7H3zM14 14h7v7h-7zM14 3h7v7h-7zM3 14h7v7H3z',
  page:'M5 3h9l5 5v13H5ZM14 3v6h5M9 13h6m-6 4h4',
  code:'m7 7-5 5 5 5m10-10 5 5-5 5m-3-13-4 16',
  book:'M12 5c-3-2-6-2-10-1v14c4-1 7-1 10 1 3-2 6-2 10-1V4c-4-1-7-1-10 1ZM12 5v14',
  spark:'M12 2l2.5 7.5L22 12l-7.5 2.5L12 22l-2.5-7.5L2 12l7.5-2.5z',
};
const svgNS='http://www.w3.org/2000/svg';
function el(tag,cls,content) {
  const n=document.createElement(tag);
  if (cls) n.className=cls;
  if (content!==undefined) n.textContent=content;
  return n;
}
function button(cls,label,action) {
  const b=el('button',cls,label);b.type='button';b.onclick=action;return b;
}
function svg(tag,attrs) {
  const n=document.createElementNS(svgNS,tag);
  for (const [name,value] of Object.entries(attrs))n.setAttribute(name,value);
  return n;
}
function icon(name,node=el('i')) {
  const g=svg('svg',{viewBox:'0 0 24 24',fill:'none',stroke:'currentColor','stroke-width':1.7,'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':true});
  g.append(svg('path',{d:iconPaths[name]}));node.dataset.icon=name;node.replaceChildren(g);return node;
}
document.querySelectorAll('[data-icon]').forEach(n=>icon(n.dataset.icon,n));
const palette=['#55e4dc','#ae92ff','#63afff','#ffbb73','#f184aa','#70d898','#74d1fd','#e799fa','#bbd777','#ff997c','#8da4ff','#d8b360'];
const pages={orbit:'星图总览',library:'记忆库',history:'版本时间线',pins:'本次收藏'};
const events=new Map(Object.entries({added:'新增',updated:'更新',migrated:'迁移',deleted:'移除',reappeared:'重新出现',restored:'恢复',missing:'缺失',removed:'移除'}));
const errors=new Map(Object.entries({
  archive_busy:'归档正在同步。请等同步结束后刷新。',archive_changed:'归档刚刚发生了变化，请刷新后再试。',
  catalog_mismatch:'两份归档清单不一致。已暂停读取，请先检查归档。',catalog_checksum:'清单校验失败，已暂停读取。请先运行归档审计。',
  invalid_catalog:'归档清单不完整，无法确认版本与正文的对应关系。',unsafe_path:'此位置包含链接或不安全的路径，已拒绝读取。',
  unsupported_schema:'请选择使用 v2 清单的归档。',too_large:'超出安全读取上限，未加载该文件。',
  missing_file:'没有找到完整的归档文件。请确认所选目录包含 .ai-memory-hub。',permission_denied:'无法读取归档，请核对本机访问权限。',
  invalid_encoding:'此版本的文字编码无法安全识别。',index_required:'请先刷新本机归档。',not_found:'未找到此记忆或版本，请刷新归档。',
  object_checksum:'原文校验失败，已停止显示。',reader_unavailable:'无法启动归档读取器。请确认已安装 Python 3.10 或更高版本，或使用 --python 指定解释器。',
  reader_busy:'正在读取其他记录，请稍后重试。',reader_timeout:'读取超时，请刷新后重试。',
  expired:'本机会话已结束。请重新打开看板。',offline:'无法连接本机会话，请重新打开看板。',
}));
const describe=err=>errors.get(err.message)||'读取失败，未显示未经校验的内容。请核对归档状态后刷新。';
const clock=s=>new Date(s).getTime()||0;
const pad=v=>String(v).padStart(2,'0');
function stamp(s,short=false) {
  const d=new Date(s);
  if(!Number.isFinite(+d))return '未记录时间';
  return (short?'':d.getFullYear()+'-')+pad(d.getMonth()+1)+'-'+pad(d.getDate())+' '+pad(d.getHours())+':'+pad(d.getMinutes());
}
function age(s) {
  const minutes=Math.floor((Date.now()-clock(s))/60000);
  if(minutes<0||minutes>10080)return stamp(s,true).slice(0,5);
  if(minutes<1)return '刚刚';
  if(minutes<60)return minutes+' 分钟前';
  if(minutes<1440)return Math.floor(minutes/60)+' 小时前';
  return Math.floor(minutes/1440)+' 天前';
}
const fmt=n=>n.toLocaleString('zh-CN');
const bytes=n=>n>=1048576?(n/1048576).toFixed(1)+' MB':n>=1024?(n/1024).toFixed(1)+' KB':n+' B';
const down=s=>s.toLowerCase();
const checkedDate=(a,b)=>clock(b.updatedAt)-clock(a.updatedAt);
const inFile=location.protocol==='file:';
let token=location.hash.slice(1);
if(!inFile && location.hash) history.replaceState(null,'',location.pathname);
let closed=false, loading=false, demo=null, data=null, entries=[], source='',page='orbit', group='tool';
let query='', querySerial=0, matches=new Set(), searchTimer=0,searchNote='', currentPage=0;
let selected=null, readSerial=0, format='rich', remaining=null;
let sources=[], projects=[], itemsById=new Map(), colors=new Map();
const pins=new Set();
const colorFor=name=>colors.get(name)||palette[0];
const ink=(node,c)=>{node.style.setProperty('--ink',c);return node;};
const active=(node,on)=>{node.classList.toggle('selected',on);node.setAttribute('aria-pressed',String(on));};
function toolLabel(name) {
  const n=ink(el('span','tool'),colorFor(name));n.append(el('i'),el('span','clip',name));return n;
}
function glyph(e) {
  const types=['code','spark','page','book','layers','nodes','page'];
  const v=ink(el('span','glyph'),colorFor(e.tool));
  v.append(icon(types[Math.max(0,palette.indexOf(colorFor(e.tool)))%types.length]));return v;
}
function setStatus(text,bad=false) {
  $('status').textContent=text;$('status').classList.toggle('warning',bad);
}
function notice(text='') {
  $('notice').hidden=!text;$('notice').textContent=text;
}
async function api(command,body='',attempt=0) {
  if(inFile) return {demo:true};
  if(closed || !/^[a-f0-9]{64}$/.test(token)) throw new Error('expired');
  let response;
  try {
    response=await fetch('/api/'+command,{method:'POST',body,headers:{'X-Hub-Session':token,'Content-Type':'text/plain;charset=UTF-8'},cache:'no-store',credentials:'omit',redirect:'error',keepalive:command==='close'});
  } catch {throw new Error('offline');}
  if(response.status===403)throw new Error('expired');
  if(!response.headers.get('Content-Type')?.startsWith('application/json'))throw new Error('offline');
  const result=await response.json();
  if(result.error==='reader_busy'&&attempt<30&&!closed){
    await new Promise(resolve=>setTimeout(resolve,260));return api(command,body,attempt+1);
  }
  if(!result.ok)throw new Error(result.error);
  return result;
}
function grouped(key) {
  const map=new Map();
  for(const entry of entries){
    const name=entry[key];
    if(!map.has(name))map.set(name,[]);
    map.get(name).push(entry);
  }
  return [...map].sort((a,b)=>b[1].length-a[1].length||a[0].localeCompare(b[0],'zh-CN'))
    .map(([name,items],i)=>({name,items,color:palette[i%palette.length]}));
}
const space=orbitMap($('universe'),obj=>{
  if(obj.entry){openItem(obj.entry);return;}
  resetFilters();
  if(obj.group) {
    if(obj.group.rest){remaining=new Set(obj.group.items.map(e=>e.id));show('library');return;}
    if(group==='tool')source=obj.group.name;
    else $('projectFilter').value=obj.group.name;
  }
  show('library');
},n=>$('scale').textContent=n+'%');
function showMap() {
  const list=group==='tool'?sources:projects;
  const limit=$('universe').clientWidth<520?7:12;
  const visible=list.length<=limit?list:[...list.slice(0,limit-1),{name:'其他分组',items:list.slice(limit-1).flatMap(g=>g.items),color:palette[limit-1],rest:true}];
  for(const b of $('grouping').children) active(b,b.dataset.group===group);
  space.set(visible);
}
function chart(values,kind) {
  const s=svg('svg',{viewBox:'0 0 96 34',class:'spark',preserveAspectRatio:'none','aria-hidden':true});
  const max=Math.max(1,...values);
  if(kind==='bars'){
    values.forEach((v,i)=>{
      const h=2+v*28/max;
      s.append(svg('rect',{x:i*8,y:33-h,width:5,height:h,rx:2,fill:'currentColor',opacity:v?.8:.16}));
    });
  } else {
    const d=values.map((v,i)=>(i?'L':'M')+(i*95/(values.length-1))+','+(31-v*27/max)).join('');
    s.append(svg('path',{d:d+' L95,34 L0,34Z',fill:'currentColor',opacity:'.08'}));
    s.append(svg('path',{d,fill:'none',stroke:'currentColor','stroke-width':1.7,'stroke-linejoin':'round','stroke-linecap':'round'}));
  }
  return s;
}
function showStats() {
  const buckets=list=>{const out=Array(12).fill(0);list.slice(0,12).forEach((v,i)=>out[i]=v.items.length);return out;};
  const recent=Array(12).fill(0), history=Array(12).fill(0);
  const count=(list,date)=>{const days=Math.floor((Date.now()-clock(date))/86400000);if(days>=0&&days<12)list[11-days]++;};
  for(const item of entries){count(recent,item.updatedAt);for(const v of item.versions)count(history,v.timestamp);}
  const stats=[
    ['layers','记忆条目',entries.length,'library',recent,'line','近十二天更新的当前条目'],
    ['nodes','来源工具',sources.length,'tool',buckets(sources),'bars','条目数最多的十二个来源'],
    ['folder','关联项目',projects.length,'project',buckets(projects),'bars','条目数最多的十二组项目，含未分组'],
    ['clock','历史版本',data.versionCount,'history',history,'line','近十二天仍有当前条目的版本记录']
  ];
  $('stats').replaceChildren(...stats.map(([symbol,name,value,target,values,kind,hint],i)=>{
    const b=ink(button('stat','',()=>{
      resetFilters();
      if(target==='project'||target==='tool'){group=target;showMap();setStatus(group==='project'?'星图已按项目分组':'星图已按来源分组');}
      else show(target);
    }),[palette[0],palette[2],palette[1],palette[3]][i]);
    b.title=hint;const label=el('span','statTitle');label.append(icon(symbol),name);
    const line=el('span','statValue');line.append(el('strong','',fmt(value)),chart(values,kind));
    b.append(label,line);return b;
  }));
}
function renderNav() {
  for(const n of $('pages').children) {
    n.classList.toggle('active',n.dataset.page===page);
    if(n.dataset.page===page)n.setAttribute('aria-current','page');else n.removeAttribute('aria-current');
  }
  $('total').textContent=fmt(entries.length);$('pinTotal').textContent=String(pins.size);
  $('sources').replaceChildren(...sources.map(g=>{
    const b=ink(button('source','',()=>{resetFilters();source=g.name;show('library');}),g.color);
    b.title=g.name;b.classList.toggle('on',source===g.name);
    b.append(el('i'),el('span','clip',g.name),el('small','',fmt(g.items.length)));return b;
  }));
}
function empty(target,text,reset=false) {
  const box=el('div','empty');box.append(icon('library'),el('span','',text));
  if(reset)box.append(button('','清除筛选',()=>{resetFilters();show(page);}));
  target.replaceChildren(box);
}
function renderFeed() {
  const feed=$('feed');
  if(!entries.length){empty(feed,'归档内还没有记忆');return;}
  feed.replaceChildren(...entries.slice(0,20).map(entry=>{
    const b=button('quickRow','',()=>openItem(entry));b.title=entry.title;
    const meta=el('span','meta'),bottom=el('small');
    const when=el('time','',age(entry.updatedAt));when.title=stamp(entry.updatedAt);
    bottom.append(toolLabel(entry.tool),when);
    meta.append(el('strong','clip',entry.title),bottom);b.append(glyph(entry),meta);return b;
  }));
}

function setOptions(node,label,values) {
  const before=node.value;
  node.replaceChildren(new Option(label,''),...values.map(v=>new Option(v,v)));
  if(values.includes(before))node.value=before;
}
function closeMenu() {
  $('shell').classList.remove('expanded');$('scrim').hidden=true;
}
function show(next) {
  if(!data||closed)return;
  closeMenu();page=next;currentPage=0;
  $('where').textContent=pages[page];$('overview').hidden=page!=='orbit';$('listing').hidden=page==='orbit';
  renderNav();
  if(page==='orbit'){renderFeed();showMap();}else renderList();
  $('main').scrollTop=0;
}
function resetFilters() {
  clearTimeout(searchTimer);querySerial++;query='';matches.clear();searchNote='';source='';remaining=null;
  $('projectFilter').value='';$('categoryFilter').value='';$('query').value='';$('sort').value='new';currentPage=0;
}
function renderList() {
  const list=$('results'), tags=$('activeFilters'), history=page==='history';
  const project=$('projectFilter').value,category=$('categoryFilter').value,sort=$('sort').value;
  $('listTitle').textContent=pages[page];tags.replaceChildren();
  function filterTag(text,clear) {
    const tag=button('tag','',()=>{clear();currentPage=0;renderNav();renderList();});
    tag.append(el('span','clip',text),icon('close'));tags.append(tag);
  }
  if(source)filterTag(source,()=>source='');
  if(remaining)filterTag('其他分组',()=>remaining=null);
  if(query)filterTag('“'+query+'”',()=>{querySerial++;query='';matches.clear();searchNote='';$('query').value='';});
  if(searchNote)tags.append(el('span','',searchNote));
  const relevant=entries.filter(e=>(!remaining||remaining.has(e.id))&&(!source||source===e.tool)&&(!project||project===e.project)&&(!category||category===e.category)
    &&(page!=='pins'||pins.has(e.id))&&(!query||matches.has(e.id)||[e.title,e.summary,e.project,e.category,e.tool,...e.tags].some(s=>down(s).includes(down(query)))));
  const rows=history?relevant.flatMap(e=>e.versions.map(v=>({e,v}))):relevant.map(e=>({e}));
  const time=r=>clock(r.v?r.v.timestamp:r.e.updatedAt);
  rows.sort((a,b)=>sort==='name'?a.e.title.localeCompare(b.e.title,'zh-CN'):(sort==='old'?1:-1)*(time(a)-time(b)));
  $('count').textContent=fmt(rows.length)+(history?' 个版本':' 条');
  if(history&&data.versionCount>entries.reduce((n,e)=>n+e.versions.length,0))tags.append(el('span','','仅展示仍有当前条目的版本。'));
  const limit=32,maxPage=Math.max(1,Math.ceil(rows.length/limit));
  currentPage=Math.min(maxPage-1,currentPage);
  list.replaceChildren();
  let prevDay='';
  for(const {e,v} of rows.slice(currentPage*limit,(currentPage+1)*limit)) {
    const b=button(v?'eventRow':'row','',()=>openItem(e,v?.id));
    const main=el('span','mainText');
    main.append(el('b','entryTitle clip',e.title));b.title=e.title;
    if(v) {
      const when=stamp(v.timestamp),day=when.slice(0,10);
      if(day!==prevDay)list.append(el('h3','pageHead',day));
      prevDay=day;b.append(el('time','',when.slice(11)),el('span','event',events.get(v.event)||'归档'),main,toolLabel(e.tool),icon('right'));
    } else {
      const line=el('span','metaLine');line.append(toolLabel(e.tool),el('span','clip',e.project),el('span','clip',e.category));
      if(e.summary)main.append(el('span','summary clip',e.summary));
      main.append(line);
      const end=el('span','rowEnd');end.append(el('time','',stamp(e.updatedAt)),el('small','',e.versions.length+' 个版本 · '+bytes(e.size)));
      b.append(glyph(e),main,end,icon(pins.has(e.id)?'star':'right'));
    }
    list.append(b);
  }
  if(!rows.length) {
    const filtered=!!(query||source||project||category||remaining);
    empty(list,filtered?'没有符合筛选条件的记忆':page==='pins'?'打开任意记忆，点右上角的星标即可在本次会话收藏。':'当前还没有可浏览的内容。',filtered);
  }
  const bar=$('pagesBar');bar.replaceChildren();
  if(maxPage>1) {
    const turn=delta=>{currentPage+=delta;renderList();$('main').scrollTop=0;};
    const prev=button('','上一页',()=>turn(-1)), next=button('','下一页',()=>turn(1));
    prev.disabled=currentPage===0;next.disabled=currentPage===maxPage-1;
    bar.append(prev,el('span','',(currentPage+1)+' / '+maxPage),next);
  }
}
function search(wait=520) {
  if(!data)return;
  clearTimeout(searchTimer);
  query=$('query').value.trim();matches.clear();
  const serial=++querySerial,q=query;
  searchNote=query?'正在检索当前正文…':'';
  if(page!=='library'){source='';$('projectFilter').value='';$('categoryFilter').value='';}
  show('library');
  if(!q)return;
  searchTimer=setTimeout(async()=>{
    try {
      const result=demo?demo.search(q):await api('search',q);
      if(serial!==querySerial || closed)return;
      matches=new Set(result.ids);
      searchNote=result.skipped?'有 '+result.skipped+' 条正文未能检索':'已包含当前正文';
    } catch(err) {
      if(serial!==querySerial)return;
      searchNote='仅检索标题与摘要。'+describe(err);
    }
    if(page!=='orbit')renderList();
  },wait);
}
function richText(text) {
  const root=document.createDocumentFragment();
  if(text.length>420000) {root.append(el('pre','',text));return root;}
  const lines=text.replace(/\r\n?/g,'\n').split('\n');
  if(lines.length>8500){root.append(el('pre','',text));return root;}
  let code=null,buffer=[];
  const flush=()=>{if(buffer.length)root.append(el('p','',buffer.join('\n')));buffer=[];};
  for(const line of lines) {
    if(/^\s*(?:```|~~~)/.test(line)) {
      flush();
      if(code===null)code=[];else{root.append(el('pre','code',code.join('\n')));code=null;}
    } else if(code!==null)code.push(line);
    else if(!line.trim())flush();
    else if(/^#{1,6}\s/.test(line)) {
      flush();const level=line.match(/^#+/)[0].length;
      root.append(el('h'+Math.min(4,level+1),'',line.slice(level+1)));
    } else if(line.startsWith('> ')){flush();root.append(el('p','quote',line.slice(2)));}
    else buffer.push(line.replace(/^\s*[-*]\s/,'  •  '));
  }
  flush();
  if(code!==null)root.append(el('pre','code',code.join('\n')));
  return root;
}
function diffLines(before,after) {
  if(before===after)return el('p','','这两个版本的文字完全相同。');
  const root=el('div','diff');
  if(before.length+after.length>640000)return el('p','','两版合计过大，已停止逐行对比。可在原文中分别查看。');
  const a=before.split(/\r?\n/), b=after.split(/\r?\n/);
  if(a.length+b.length>6000 || a.length*b.length>2400000)return el('p','','行数过多，已停止逐行对比。可在原文中分别查看。');
  const table=Array.from({length:a.length+1},()=>new Uint16Array(b.length+1));
  for(let i=a.length-1;i>=0;i--)for(let j=b.length-1;j>=0;j--)
    table[i][j]=a[i]===b[j]?table[i+1][j+1]+1:Math.max(table[i+1][j],table[i][j+1]);
  let i=0,j=0;
  while(i<a.length||j<b.length){
    if(i<a.length&&j<b.length&&a[i]===b[j]){root.append(el('div','','  '+a[i++]));j++;}
    else if(j===b.length||i<a.length&&table[i+1][j]>=table[i][j+1])root.append(el('div','del','− '+a[i++]));
    else root.append(el('div','add','+ '+b[j++]));
  }
  return root;
}
function markHits(node,word) {
  if(!word||node.textContent.length>420000)return;
  const walk=document.createTreeWalker(node,NodeFilter.SHOW_TEXT);
  const nodes=[];while(walk.nextNode())nodes.push(walk.currentNode);
  const re=new RegExp(word.replace(/[.*+?^\x24{}()|[\]\\]/g,'\\$&'),'giu');
  let total=0;
  for(const text of nodes) {
    const val=text.data;let last=0;
    const frag=document.createDocumentFragment();
    for(const m of val.matchAll(re)){
      frag.append(val.slice(last,m.index),el('mark','',m[0]));
      last=m.index+m[0].length;if(++total>=100)break;
    }
    if(last){frag.append(val.slice(last));text.replaceWith(frag);}
    if(total>=100)break;
  }
}
function pinState() {
  const pinned=selected&&pins.has(selected.id);
  $('pin').title=pinned?'取消本次收藏':'本次收藏';active($('pin'),!!pinned);
}
async function drawBody() {
  if(!selected)return;
  const serial=++readSerial,version=$('versions').value,e=selected;
  const body=$('body');body.scrollTop=0;
  const old=version!=='current';
  $('bodyInfo').textContent='正在校验并读取…';body.replaceChildren();
  for(const b of $('viewMode').children) {
    active(b,b.dataset.format===format);b.disabled=b.dataset.format==='diff'&&!old&&e.versions.length<2;
  }
  const read=v=>demo?demo.read(e.id+' '+v):api('read',e.id+' '+v);
  try {
    const result=await read(version);
    if(serial!==readSerial)return;
    if(format==='diff' && old) {
      const now=await read('current');
      if(serial!==readSerial)return;
      body.append(diffLines(result.body,now.body));
      $('bodyInfo').textContent='所选版本 → 当前版本　 · 　− 旧版文字　 + 当前文字';
    } else {
      body.append(format==='raw'?el('pre','',result.body):richText(result.body));
      if(!result.body)body.append(el('p','','此版本的原文为空。'));
      markHits(body,query);
      $('bodyInfo').textContent=(old?'历史快照':'当前原文')+'　·　'+result.encoding+(demo?'　·　虚构演示':'　·　内容校验通过');
      if(query && body.querySelector('mark'))body.querySelector('mark').scrollIntoView({block:'center'});
    }
  } catch(err) {
    if(serial===readSerial){$('bodyInfo').textContent='未读取正文';body.replaceChildren(el('p','',describe(err)));}
  }
}
function openItem(entry,version='current') {
  selected=entry;format='rich';
  $('readerTitle').textContent=entry.title;$('readerSource').replaceChildren(toolLabel(entry.tool));pinState();
  $('facts').replaceChildren(...[entry.project,entry.category,stamp(entry.updatedAt),bytes(entry.size),...entry.tags.slice(0,5).map(t=>'#'+t)].map(v=>el('span','',v)));
  $('versions').replaceChildren(new Option('当前版本','current'),...entry.versions.map((v,i)=>new Option('v'+(entry.versions.length-i)+' · '+stamp(v.timestamp)+' · '+(events.get(v.event)||'记录'),v.id)));
  $('versions').value=version;
  $('reader').showModal();drawBody();
}
function dismiss() {
  readSerial++;selected=null;
  for(const id of ['readerTitle','readerSource','body','facts','versions','bodyInfo'])$(id).replaceChildren();
  if(!closed&&page==='pins')renderList();
}

async function load(refresh=false) {
  if(loading||closed)return;
  loading=true;$('refresh').disabled=true;$('query').disabled=true;querySerial++;clearTimeout(searchTimer);
  setStatus('正在校验归档清单…');notice();
  try {
    const payload=await api(refresh?'refresh':'index');
    if(closed)return;
    remaining=null;
    if(payload.demo && !demo)demo=makeExhibit();
    data=payload.demo?demo.data:payload;
    entries=data.entries.map(e=>({...e,title:e.title||'未命名记忆',project:e.project||'未分组',tool:e.tool||'未标注来源',category:e.category||'未分类'})).sort(checkedDate);
    itemsById=new Map(entries.map(e=>[e.id,e]));
    for(const id of pins)if(!itemsById.has(id))pins.delete(id);
    projects=grouped('project');sources=grouped('tool');colors=new Map(sources.map(g=>[g.name,g.color]));
    if(source&&!colors.has(source))source='';
    setOptions($('projectFilter'),'全部项目',projects.map(g=>g.name));
    setOptions($('categoryFilter'),'全部类别',[...new Set(entries.map(e=>e.category))].sort());
    $('mode').textContent=demo?'演示数据':'本机归档';
    $('asOf').textContent='归档时间　'+stamp(data.updatedAt);
    setStatus(demo?'演示模式 · 仅使用虚构数据':'已连接 · 归档清单校验通过');
    showStats();show(page);
    if(query)search(0);
  } catch(err) {
    if(closed)return;
    data=null;entries=[];sources=[];projects=[];itemsById.clear();space.set([]);renderNav();
    $('overview').hidden=true;$('listing').hidden=true;$('asOf').textContent='';
    for(const id of ['feed','results','stats','projectFilter','categoryFilter'])$(id).replaceChildren();
    notice(describe(err));setStatus('无法载入归档，请核对后刷新',true);
  } finally {
    if(closed)return;
    loading=false;$('refresh').disabled=false;$('query').disabled=!data;
  }
}
function conceal(){if(!$('veil').open)$('veil').showModal();}
function finish(send=true) {
  if(closed)return;
  if(send&&!inFile)api('close').catch(()=>{});
  closed=true;token='';querySerial++;readSerial++;clearTimeout(searchTimer);clearInterval(heartbeat);
  if($('reader').open)$('reader').close();if($('help').open)$('help').close();
  data=null;selected=null;demo=null;entries=[];sources=[];projects=[];pins.clear();matches.clear();itemsById.clear();colors.clear();
  space.set([]);$('shell').replaceChildren();remaining=null;conceal();$('veilTitle').textContent='会话已断开';
  $('veilNote').textContent='可以关闭窗口，重新打开程序开始新会话。';$('reveal').hidden=true;
}
$('veil').oncancel=e=>e.preventDefault();
$('reveal').onclick=()=>$('veil').close();
$('privacy').onclick=$('hideReader').onclick=conceal;
$('end').onclick=()=>finish();
$('menu').onclick=()=>{$('shell').classList.add('expanded');$('scrim').hidden=false;};
$('scrim').onclick=closeMenu;
$('guide').onclick=()=>{closeMenu();$('help').showModal();};
$('closeHelp').onclick=()=>$('help').close();
$('closeReader').onclick=()=>$('reader').close();
$('reader').onclose=dismiss;
for(const id of ['help','reader'])$(id).onclick=e=>{
  if(e.target!==$(id))return;
  const box=e.target.getBoundingClientRect();
  if(e.clientX<box.left||e.clientX>box.right||e.clientY<box.top||e.clientY>box.bottom)e.target.close();
};
$('pin').onclick=()=>{
  if(!selected)return;
  if(pins.has(selected.id))pins.delete(selected.id);else pins.add(selected.id);
  pinState();renderNav();if(page!=='orbit')renderList();
};
$('versions').onchange=()=>{if($('versions').value==='current'&&format==='diff')format='rich';drawBody();};
for(const b of $('viewMode').children)b.onclick=()=>{
  format=b.dataset.format;
  if(format==='diff'&&$('versions').value==='current')$('versions').value=selected.versions[1].id;
  drawBody();
};
for(const b of $('pages').children)b.onclick=()=>{resetFilters();show(b.dataset.page);};
for(const b of $('grouping').children)b.onclick=()=>{group=b.dataset.group;showMap();};
for(const name of ['sort','categoryFilter','projectFilter'])$(name).onchange=()=>{currentPage=0;renderList();};
$('allSources').onclick=$('seeAll').onclick=()=>{resetFilters();show('library');};
$('refresh').onclick=()=>load(true);
$('plus').onclick=()=>space.zoom(1.25);$('minus').onclick=()=>space.zoom(.8);
$('scale').onclick=$('reset').onclick=()=>space.reset();
$('query').oninput=e=>{if(!e.isComposing)search();};
$('query').oncompositionend=()=>search();
$('query').onkeydown=e=>{
  if(e.key==='Enter'&&!e.isComposing){e.preventDefault();search(0);}
};
document.addEventListener('keydown',e=>{
  if(closed)return;
  const key=e.key.toLowerCase(),ctrl=e.ctrlKey||e.metaKey;
  if(ctrl&&e.shiftKey&&key==='h'){e.preventDefault();if(!$('veil').open)conceal();return;}
  if(key==='f5'||ctrl&&key==='r'){
    e.preventDefault();
    if(!document.querySelector('dialog[open]'))load(true);
    return;
  }
  if(document.querySelector('dialog[open]')||e.isComposing)return;
  if(ctrl&&key==='k'){e.preventDefault();closeMenu();$('query').focus();$('query').select();}
  if(key==='escape'){
    closeMenu();
    if(query){resetFilters();show('library');}
    else if(document.activeElement===$('query'))$('query').blur();
  }
  if(e.key==='?'&&e.target.tagName!=='INPUT')$('guide').click();
});
const heartbeat=setInterval(async()=>{
  if(inFile||closed)return;
  try{await api('ping');}
  catch{finish(false);}
},25000);
window.addEventListener('pagehide',()=>finish(true),{once:true});
load();
})();
