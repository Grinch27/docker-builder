// 本机只读状态与用户发起的原生菜单。风险：原生 CLI 写临时草稿，正式保存需确认，禁止运行任务。
// 待验证其他 CLI 版本的提示格式；失败后由用户重新打开。
'use strict';
const $=id=>document.getElementById(id);
const token=document.querySelector('meta[name=token]').content;
const owner=Array.from(crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,'0')).join('');
let data=null,tab='home',revision='',busy=false;
let session=sessionStorage.getItem('fgo-panel-session')||'',role=sessionStorage.getItem('fgo-panel-role')||'';
function operator(){return role==='operator'}
function headers(){return {'Content-Type':'application/json','X-Panel':token,'X-Session':session}}
function authNeeded(){
 session='';role='';sessionStorage.removeItem('fgo-panel-session');sessionStorage.removeItem('fgo-panel-role');data=null;$('logout').hidden=true;
 endLive();pauseLog();$('pairbox').hidden=false;$('open').disabled=true;$('message').textContent='请完成本机配对';
 if($('menu').open)$('menu').close();
 for(const name of ['home','tasks','live','logs'])$(name).hidden=true;
}
function el(name,text){const node=document.createElement(name);node.textContent=text;return node}
async function api(cmd,extra={}){
 const response=await fetch('/'+cmd,{method:'POST',headers:headers(),body:JSON.stringify({owner,...extra})});
 const result=await response.json();
 if(response.status===401&&cmd!=='pair')authNeeded();
 if(!response.ok)throw Error(result.error||'页面已过期，请重新加载');
 return result;
}
function show(which){
 if((data&&!data.initialized&&which!=='home'&&which!=='logs')||(!operator()&&which==='live'))which='home';
 if(which!=='live')endLive();
 if(which!=='logs')pauseLog();
 tab=which;
 $('title').textContent=({home:'设备与配置',tasks:'任务目录',live:'实时预览',logs:'日志'})[tab];
 for(const name of ['home','tasks','live','logs'])$(name).hidden=!session||(!data&&name!=='logs')||name!==tab||(data&&!data.initialized&&name!=='home'&&name!=='logs');
 if(session&&tab==='logs')logs();
 document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('active',b.dataset.tab===tab));
}
function list(){
 const q=$('search').value.trim().toLowerCase(),g=$('group').value;
 const filtered=data.tasks.filter(t=>(!g||t.group===g)&&[t.label,t.name,...t.options].join(' ').toLowerCase().includes(q));
 $('total').textContent=filtered.length+' 项';
 $('list').replaceChildren();
 for(const t of filtered){
  const block=el('details',''),head=el('summary',t.label);
  head.append(el('small',t.group));block.append(head);
  if(t.desc)block.append(el('p',t.desc));
  block.append(el('p',t.options.length?'可配置项 · '+t.options.join('、'):'无独立选项'));
  const add=el('button','添加到草稿');
  add.className='add';add.disabled=!operator();add.onclick=()=>start('3',t.label);
  block.append(add);$('list').append(block);
 }
 if(!filtered.length)$('list').append(el('p','未找到匹配的任务'));
}
async function refresh(){
 $('reload').disabled=$('open').disabled=true;
 $('message').textContent='正在读取本机容器…';$('message').className='';
 try{
  const d=await api('status');data=d;
  $('pairbox').hidden=true;$('logout').hidden=false;
  $('version').textContent='MaaFgo '+d.version+'  /  MaaFramework '+d.fw;
  $('setup').hidden=d.initialized;
  $('open').textContent=d.initialized?'编辑配置':'开始首次配置';
  const selected=$('devicechoice').value;
  $('devicechoice').replaceChildren(new Option('请选择已授权 USB 设备',''));
  for(const device of d.devices){
   const opt=new Option(device.label+' · '+device.state+(device.usb?' · '+device.usb:''),device.id);
   opt.disabled=!device.selectable;$('devicechoice').append(opt);
  }
  if(d.devices.some(x=>x.id===selected&&x.selectable))$('devicechoice').value=selected;

  const live=d.state==='device'&&d.usb;
  $('online').textContent=live?'● 已连接':({unavailable:'ADB 不可用',unconfigured:'等待首次配置',offline:'离线',unauthorized:'等待授权',device:'非 USB 连接','no permissions':'USB 权限不足'}[d.state]||'未连接');
  $('online').className=live?'tag':'tag off';
  $('check').style.display=live?'':'none';
  $('phone').textContent=d.controller;
  $('usb').textContent=d.usb||'未检测到已授权的 USB 设备';
  $('size').textContent=d.size?'屏幕尺寸 '+d.size.replace('x',' × '):'';
  $('adb').textContent='ADB   '+d.adb;$('region').textContent=d.region;
  $('config').replaceChildren();
  for(const [k,v] of [['资源区',d.resource],['管理服务','fgo-r4 / panel'],['配置卷','fgo-r4_fgo-config'],['适用任务',d.tasks.length+' 项'],['配置来源','MaaPiCli']]){
   $('config').append(el('dt',k),el('dd',v));
  }
  $('qty').textContent=d.queue.length;
  $('queue').replaceChildren();
  d.queue.forEach((name,i)=>{const row=el('div','');row.className='row';row.append(el('b',String(i+1).padStart(2,'0')),el('span',name));if(d.parameters[i].length)row.append(el('small',d.parameters[i].join('，')));$('queue').append(row)});
  if(!d.queue.length)$('queue').append(el('p','当前队列为空'));
  const prev=$('group').value;
  $('group').replaceChildren(new Option('全部分组',''));
  for(const g of new Set(d.tasks.map(t=>t.group)))$('group').append(new Option(g,g));
  $('group').value=prev;list();
  for(const b of document.querySelectorAll('[data-shortcut]'))b.disabled=!operator()||!d.initialized||(b.dataset.shortcut==='4'&&d.queue.length<2)||(b.dataset.shortcut==='5'&&!d.queue.length);
  $('updated').textContent='更新于 '+new Date().toLocaleTimeString('zh-CN',{hour12:false});
  $('message').textContent=!operator()?'只读会话：可查看状态、任务与脱敏日志。':d.initialized?'':'请连接 USB、在手机确认 RSA 授权，刷新后选择设备。';$('open').disabled=!operator();
 }catch(e){data=null;$('message').textContent=e.message;$('message').className='error';$('updated').textContent='未取得当前状态'}
 finally{show(tab);$('reload').disabled=false}
}
let screen=null;
function button(text,fn){
 const b=el('button',text);b.onclick=fn;return b;
}
function describe(v){
 return v.region+' · '+(v.queue.map((name,i)=>{
  const items=v.parameters[i];
  return name+(items.length?'（'+items.join('，')+'）':'');
 }).join(' → ')||'空队列');
}
function render(s,selectName){
 screen=s;revision=s.revision;
 $('subtitle').textContent=s.title;
 const box=$('native'),pv=$('preview');
 pv.replaceChildren(el('strong',s.dirty?'未保存的草稿':'当前配置'),el('div',describe(s.draft)));
 if(s.draft.warning)pv.append(el('p',s.draft.warning));
 box.replaceChildren();box.className=s.home?'cards':'';
 $('filterbox').hidden=s.choices.length<10;
 $('filter').value='';$('choose').hidden=!s.multiple;
 $('apply').hidden=!s.home;$('apply').disabled=!s.dirty||!!s.draft.warning;
 $('back').hidden=s.home||!s.can_back;$('notice').textContent='';
 const selected=new Set();
 const count=()=>{$('choose').disabled=!selected.size;$('choose').textContent='确认选择（'+selected.size+'）'};
 const tips={2:'选择游戏资源',3:'按需配置参数',4:'调整执行顺序',5:'仅从草稿移除',7:'载入原生预设'};
 for(const item of s.choices){
  if(s.home && (item.disabled||item.id===8))continue;
  const id=String(item.id);
  const btn=button('',()=>{
   if(busy)return;
   if(!s.multiple)return menu('next',id);
   if(selected.has(id))selected.delete(id);else selected.add(id);
   btn.setAttribute('aria-pressed',String(selected.has(id)));count();
  });
  btn.append(el('b',item.label));
  if(s.home)btn.append(el('span',tips[id]));
  else if(s.multiple){
   btn.setAttribute('aria-pressed','false');
   if(selectName&&item.label.replace(/^[^a-zA-Z0-9\u4e00-\u9fff]+/u,'')===selectName){selected.add(id);btn.setAttribute('aria-pressed','true')}
  }
  if(s.home&&((id==='4'&&s.draft.queue.length<2)||(id==='5'&&!s.draft.queue.length)))btn.disabled=true;
  box.append(btn);
 }
 if(s.multiple){
  count();$('choose').onclick=()=>menu('next',[...selected].join(' '));
  $('notice').textContent='可选择多项，按选择顺序提交。';
 }
 if(s.field){
  const f=s.field, input=el(f.kind==='json'?'textarea':'input','');
  const label=el('label',f.label);
  label.htmlFor='entry';input.id='entry';input.autocomplete='off';input.spellcheck=false;
  if(f.kind==='number')input.inputMode='numeric';
  input.value=f.default;
  const submit=button('确认参数',()=>{
   let v=input.value;
   if(f.kind==='json'){
    try{const parsed=JSON.parse(v);if(!parsed||Array.isArray(parsed)||typeof parsed!=='object')throw Error();v=JSON.stringify(parsed)}
    catch{$('notice').textContent='请填写合法 JSON 对象';return}
   }
   menu('next',v);
  });
  submit.className='primary';
  box.append(label,input,el('p',f.help||(f.kind==='number'?'输入整数，提交时按原生规则校验。':'仅保存配置，不会读取链接内容。')),submit);
  input.focus();
 }else if(!s.choices.length)$('notice').textContent='当前提示无法安全转换为选项。请返回菜单，或改用本地 MaaPiCli。';
 $('filter').oninput=()=>{for(const b of box.children)b.hidden=!b.textContent.toLowerCase().includes($('filter').value.trim().toLowerCase())};
 box.scrollTop=0;
 if(selectName&&selected.size===1)box.querySelector('[aria-pressed=true]').scrollIntoView({block:'nearest'});
}
async function menu(cmd,value,shortcut,selectName){
 if(busy)return;
 busy=true;$('notice').textContent='正在读取原生菜单…';
 $('menu').setAttribute('aria-busy','true');
 try{
  let s=await api(cmd,{value,revision,confirm:cmd==='save',device:cmd==='initialize'?$('devicechoice').value:undefined});
  if(s.closed){
   $('native').replaceChildren();screen=null;$('menu').close();await refresh();
   if(s.saved&&data)$('message').textContent='配置已保存，任务未运行。';
   return;
  }
  if(shortcut&&s.home)s=await api('next',{value:shortcut,revision:s.revision});
  if(s.closed)throw Error('原生菜单已结束，请关闭后重新打开。');
  render(s,selectName);
 }catch(e){
  $('notice').textContent=e.message;
  if(cmd==='close'){$('native').replaceChildren();$('menu').close()}
 }finally{busy=false;$('menu').removeAttribute('aria-busy')}
}
function start(shortcut,selectName){
 endLive();
 $('subtitle').textContent='编辑配置';
 $('native').replaceChildren();$('preview').replaceChildren();
 for(const id of ['filterbox','back','choose','apply'])$(id).hidden=true;
 if(!data||!operator())return;
 if(!data.initialized&&!$('devicechoice').value){$('message').textContent='请先选择已授权 USB 设备';return}
 $('menu').showModal();menu(data.initialized?'open':'initialize',null,shortcut,selectName);
}
$('open').onclick=()=>start();
for(const b of document.querySelectorAll('[data-shortcut]'))b.onclick=()=>start(b.dataset.shortcut);
$('exit').onclick=()=>{
 if(!busy&&(!screen?.dirty||confirm('放弃未保存的草稿并关闭？')))menu('close');
};
$('menu').oncancel=e=>{e.preventDefault();$('exit').click()};
$('back').onclick=()=>menu('back');
$('apply').onclick=()=>{
 if(!busy&&screen?.home&&screen.dirty&&confirm('将草稿写入正式配置？\n\n当前　'+describe(screen.base)+'\n草稿　'+describe(screen.draft)+'\n\n将一并保存所选任务参数，不执行任务。'))menu('save');
};
$('group').onchange=list;$('search').oninput=list;$('reload').onclick=refresh;
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>show(b.dataset.tab));
window.addEventListener('pagehide',()=>{if($('menu').open)fetch('/close',{method:'POST',keepalive:true,headers:headers(),body:JSON.stringify({owner})}).catch(()=>{})});
// 浏览器不保留图片 URL、缓存或后台采集。画面仅在当前画布显示。
let live=null,logTimer=0,logData=[],fetchingLog=false;
function endLive(message=''){
 const active=live;live=null;
 if(active){
  clearTimeout(active.timer);clearTimeout(active.limit);active.controller.abort();
  if(active.key)api('end',{key:active.key}).catch(()=>{});
 }
 $('photo').width=1;$('photo').height=1;$('photo').hidden=true;
 $('empty').firstElementChild.textContent='预览已关闭';$('empty').hidden=false;$('begin').disabled=false;$('stop').disabled=true;
 $('running').textContent='已停止';$('metrics').textContent=message;
}
async function frame(session){
 if(live!==session||document.hidden||tab!=='live')return;
 const started=performance.now();
 try{
  const res=await fetch('/frame',{method:'POST',cache:'no-store',signal:session.controller.signal,headers:headers(),body:JSON.stringify({owner,key:session.key})});
  if(res.status===401){authNeeded();throw Error('请重新配对')}
  if(!res.ok)throw Error((await res.json()).error||'读取失败');
  const bitmap=await createImageBitmap(await res.blob());
  try{
   if(live!==session||document.hidden||tab!=='live')return;
   const canvas=$('photo'),w=bitmap.width,h=bitmap.height;
   canvas.width=w;canvas.height=h;
   const ctx=canvas.getContext('2d');ctx.drawImage(bitmap,0,0);
   if($('guide').checked){
    const rw=Math.min(w,h*16/9),rh=rw*9/16;
    ctx.strokeStyle='#96ff9c';ctx.lineWidth=3;ctx.setLineDash([12,7]);ctx.strokeRect((w-rw)/2+2,(h-rh)/2+2,rw-4,rh-4);
   }
   $('empty').hidden=true;canvas.hidden=false;
   $('metrics').textContent='预览 '+w+' × '+h+'　'+new Date().toLocaleTimeString('zh-CN')+'　用时 '+Math.round(performance.now()-started)+' ms';
  }finally{bitmap.close()}
  session.timer=setTimeout(()=>frame(session),Math.max(100,Number($('rate').value)-(performance.now()-started)));
 }catch(e){if(live===session)endLive(e.message)}
}
$('begin').onclick=async()=>{
 if(!operator()||document.hidden||tab!=='live'||live||!confirm('确认手机画面无敏感信息？\n开启后将显示当前屏幕，最长 2 分钟。'))return;
 const session={controller:new AbortController()};live=session;
 $('begin').disabled=true;$('stop').disabled=false;$('running').textContent='采集中';$('empty').firstElementChild.textContent='正在获取第一帧…';
 try{
  const result=await api('begin',{confirm:true});
  session.key=result.key;
  if(live!==session){api('end',{key:result.key}).catch(()=>{});return}
  session.limit=setTimeout(()=>endLive('已达到 2 分钟上限。'),120000);
  frame(session);
 }catch(e){if(live===session)endLive(e.message)}
};
$('stop').onclick=()=>endLive();
function renderLogs(){
 const rows=logData.filter(r=>(!$('source').value||r.source===$('source').value)&&(!$('level').value||r.level===$('level').value));
 $('loginfo').textContent=rows.length+' 条 · 最近更新 '+new Date().toLocaleTimeString('zh-CN');
 $('lines').replaceChildren();
 for(const row of rows){
  const line=el('div','');line.className='record '+row.level;
  line.append(el('time',new Date(row.time).toLocaleTimeString('zh-CN',{hour12:false})),el('b',row.level),el('span',row.source),el('span',row.message));
  $('lines').append(line);
 }
 if(!rows.length)$('lines').append(el('p','暂无符合条件的日志'));
}
async function logs(){
 if(tab!=='logs'||document.hidden||fetchingLog)return;
 fetchingLog=true;
 try{logData=(await api('logs')).records;renderLogs()}
 catch(e){$('loginfo').textContent=e.message}
 finally{fetchingLog=false}
}
function pauseLog(){clearInterval(logTimer);$('auto').checked=false}
$('auto').onchange=()=>{clearInterval(logTimer);if($('auto').checked)logTimer=setInterval(logs,5000)};
$('level').onchange=$('source').onchange=renderLogs;$('readlog').onclick=logs;
document.addEventListener('visibilitychange',()=>{if(document.hidden){endLive();pauseLog()}});
window.addEventListener('pagehide',()=>{endLive();pauseLog()});
$('pair').onclick=async()=>{
 try{
  const result=await api('pair',{code:$('paircode').value.trim()});
  session=result.session;role=result.role;sessionStorage.setItem('fgo-panel-session',session);sessionStorage.setItem('fgo-panel-role',role);
  $('paircode').value='';$('pairbox').hidden=true;await refresh();
 }catch(e){$('pairnotice').textContent=e.message}
};
$('logout').onclick=async()=>{if($('menu').open&&!confirm('退出并放弃草稿？'))return;if($('menu').open)await api('close').catch(()=>{});endLive();authNeeded()};
if(session)refresh();else authNeeded();
