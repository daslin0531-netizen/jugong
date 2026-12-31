'use strict';
const $=id=>document.getElementById(id), display=(id,v)=>$(id).hidden=!v;
const put=(id,v)=>{const el=$(id),s=String(v);if(el.textContent!==s)el.textContent=s};
const icons={
 car:'M3 11l2-6h14l2 6M2 18v-5l2-2h16l2 2v5H2zm3 0v2m14-2v2M5 14h2m10 0h2',
 help:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9 9a3 3 0 1 1 4 3q-1 .5-1 2m0 3v.1',
 cam:'M3 6h4l2-2h6l2 2h4a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1M16 13a4 4 0 1 1-8 0 4 4 0 1 1 8 0',
 zoom:'M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5',
 chat:'M5 4h14a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3H9l-6 4v-5q-1-.5-1-2V7a3 3 0 0 1 3-3M7 11h.1M12 11h.1M17 11h.1',
 tune:'M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0m6 10a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
 eye:'M2 12Q12-4 22 12 12 28 2 12zm13 0a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
 pulse:'M2 12h5l3-9 4 18 3-9h5',
 device:'M4 5h16v14H4zm-2 3h2m-2 4h2m-2 4h2m16-8h2m-2 4h2m-2 4h2M8 9h8v6H8z',
 link:'M10 13a5 5 0 0 0 7 .4l4-4a5 5 0 0 0-7-7l-2 2M14 11a5 5 0 0 0-7-.4l-4 4a5 5 0 0 0 7 7l2-2',
 lock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3m-4 4v3',
 shield:'M12 2l9 3v6q0 7-9 11-9-4-9-11V5zM8 12l3 3 5-6',
 check:'M5 12l5 5L20 6',arrow:'M4 12h16m-6-6 6 6-6 6'
};
for(const el of document.querySelectorAll('[data-icon]'))el.innerHTML='<svg aria-hidden="true" viewBox="0 0 24 24"><path d="'+icons[el.dataset.icon]+'"/></svg>';
const tab=crypto.randomUUID().replaceAll('-','');
const ctx=$('picture').getContext('2d',{alpha:false}), raf=()=>new Promise(requestAnimationFrame);
let seconds=300,sid='',phase='',ack=-1,renderUntil=0,historyTimes=[],lastCard='',lastPage=-1,gains={},lastContact=performance.now(),lastTick=0;
let pending=false,needsCheck=false,closing=false,readyOnce=false;
const visible=()=>!document.hidden && document.visibilityState==='visible';
const nav=[...document.querySelectorAll('[data-page]')];
const duration=n=>[Math.floor(Math.max(0,n)/60),Math.max(0,n)%60].map(v=>String(v).padStart(2,'0')).join(':');
const active=()=>!!sid&&phase!=='done';
const badge=(s,cls='')=>{put('status',s);$('badge').className=cls};
const hint=s=>{put('hint',s);display('hint',!!s)};
function caption(k,t){
 put('kind',k);put('reply',t);
}
function clearFrame(){
 if(!$('picture').hidden){ctx.clearRect(0,0,512,384);display('picture',false)}
 display('idle',true);display('zoom',false);historyTimes=[];renderUntil=0;
 $('fps').className='';put('fps',active()?'等待画面':'待机');
}
function reset(){
 clearFrame();ack=-1;lastCard='';lastPage=-1;readyOnce=false;closing=false;
 $('feedback').replaceChildren();$('checked').checked=false;
 caption('橘工','开启对话后，这里会显示橘工的回答。');
}
function setNav(k,enabled){
 nav.forEach((b,i)=>{
  b.disabled=!enabled;b.classList.toggle('on',i===k);b.setAttribute('aria-pressed',i===k?'true':'false');
  b.title=enabled?'切换到'+b.textContent:'打开对话后，电脑和 CAM 可同步切页';
 });
}
async function api(act,data={},timeout=2200){
 const c=new AbortController(),id=setTimeout(()=>c.abort(),timeout);
 try{
  const r=await fetch('/api',{method:'POST',cache:'no-store',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({tab,sid,act,visible:visible(),...data}),signal:c.signal});
  const x=await r.json();if(!r.ok&&!x.phase)throw Error(String(r.status));
  lastContact=performance.now();return x;
 }finally{clearTimeout(id)}
}
function leave(){
 if(!active())return;
 const b=new Blob([JSON.stringify({tab,sid,act:'leave'})],{type:'application/json'});
 navigator.sendBeacon('/api',b);
}
function lines(id,rows){
 const key=JSON.stringify(rows);const root=$(id);
 if(root.dataset.key===key)return;
 root.dataset.key=key;root.replaceChildren();
 for(const [title,val] of rows){
  const d=document.createElement('div'),s=document.createElement('span'),v=document.createElement('strong');
  s.textContent=title;v.textContent=val;d.append(s,v);root.append(d);
 }
}
// The wireless link is exclusive. Speed samples are for display only.
const freshness=1500;
const carLabels={
 ok:['3508 反馈有效','连续收到 3508 反馈'],
 waiting:['等待反馈','等待相邻的有效新帧'],
 offline:['实车未连接','未直连实车，可单独使用 CAM'],
 disconnected:['实车未连接','未直连实车，可单独使用 CAM'],
 unavailable:['直连不可用','未收到实车数据'],
 simulated:['模拟数据','不显示模拟速度，请确认采集来源'],
 schema:['格式不符','未收到匹配的 3508 诊断数据'],
 invalid:['数据异常','数据格式或数值无效'],
 stale:['数据超时','直连数据已过期，等候新反馈'],
 stalled:['数据中断','数据未前进，等候新反馈'],
 gap:['数据不连续','序号或时钟中断，重新核对中'],
 feedback_off:['反馈不可用','未收到有效的 3508 反馈'],
 feedback_stale:['反馈超时','3508 接收时钟未正常更新'],
 lost:['服务中断','本机网页服务未响应'],
 hidden:['暂停显示','网页已隐藏']
};
let car={ok:false},carDeadline=0,waveKey='';
const isSpeed=v=>Number.isInteger(v)&&v>=-32768&&v<=32767;
const isCounter=v=>Number.isInteger(v)&&v>=0&&v<=4294967295;
function updateGraph(points){
 const key=car.ok?[car.seq,car.tick,car.p2_rx,car.value,points?.length].join('.'):car.reason;
 if(waveKey===key)return;
 waveKey=key;
 const valid=car.ok&&Array.isArray(points)&&points.length>1&&points.length<=8001&&
  points.every((p,i)=>Array.isArray(p)&&p.length===2&&Number.isFinite(p[0])&&p[0]>=-8&&p[0]<=0&&
    isSpeed(p[1])&&(!i||points[i-1][0]<p[0]))&&points.at(-1)[0]===0&&points.at(-1)[1]===car.value;
 display('traceMessage',!valid);
 if(!valid){
  for(const id of ['traceArea','traceLine'])$(id).removeAttribute('d');
  const msg=car.ok?'等待连续的波形样本':car.message;
  put('traceMessage',msg);put('traceSpan','p2_v');
  $('speedWave').setAttribute('aria-label',msg);return;
 }
 const span=-points[0][0],values=points.map(p=>p[1]);
 const lo=Math.min(...values),hi=Math.max(...values);
 // Fixed zero baseline at the vertical centre. A valid zero stays a flat line.
 const amp=Math.max(1,Math.abs(lo),Math.abs(hi));
 const path=points.map(([t,v],i)=>(i?'L':'M')+((1+t/span)*500).toFixed(2)+' '+(28-v*24/amp).toFixed(2)).join(' ');
 $('traceArea').setAttribute('d',path+' L500 28 H0 Z');
 $('traceLine').setAttribute('d',path);
 const info=Number(span.toFixed(3))+' 秒 · 峰峰值 '+(hi-lo);
 put('traceSpan',info);put('traceMessage','');
 $('speedWave').setAttribute('aria-label','最近 '+info+'，最小值 '+lo+'，最大值 '+hi+'，右侧为最新样本');
}
function telemetry(c,start=performance.now()){
 const now=performance.now();
 let reason=Object.hasOwn(carLabels,c?.reason)?c.reason:'unavailable';
 const fields=c?.link===true&&[c.seq,c.tick,c.p2_rx].every(isCounter)&&[0,1].includes(c.p2_on);
 if(reason==='ok'&&(!fields||c.online!==true||c.p2_on!==1||!isSpeed(c.value)||
    ((c.tick-c.p2_rx)>>>0)>=100))reason='invalid';
 let until=0;
 if(fields&&['ok','feedback_off','feedback_stale','gap','waiting'].includes(reason)){
  until=Number.isFinite(c.age_ms)&&c.age_ms>=0?start+freshness-c.age_ms:0;
  if(until<=now){reason='stale';until=0}
 }
 const wasOk=car.ok;
 const [label,message]=carLabels[reason];
 car={ok:reason==='ok',reason,label,message,value:reason==='ok'?c.value:null};
 if(until)Object.assign(car,{seq:c.seq,tick:c.tick,p2_on:c.p2_on,p2_rx:c.p2_rx});
 carDeadline=until||((reason==='lost'||reason==='hidden')?0:start+freshness);
 $('drive').classList.toggle('good',car.ok);
 $('carBadge').className='offline'+(car.ok?' good':c?.link?' wait':'');
 $('carBadge').title=message;put('carStatus',label);put('speedRaw',car.value??'—');
 updateGraph(c?.samples);
 if(wasOk&&!car.ok&&phase==='live'&&lastCard&&($('kind').textContent==='查询'||/转速|速度原始值|峰峰值/.test(lastCard))){
  caption('橘工','反馈已中断，之前的数值已清除。');
 }
}
function clearTelemetry(reason){
 telemetry({reason});
 if(reason!=='stale')readTune(null);
 if(phase==='live'&&(lastPage===1||lastPage===3))renderMetrics(lastPage);
 if(phase==='live'&&lastPage===4&&$('metrics').lastElementChild){
  $('metrics').lastElementChild.lastElementChild.textContent=car.label;
  delete $('metrics').dataset.key;
 }
}
// Only the latest board readback can enable a proposal. The client never predicts a successful write.
let tune={},review=null,tuneBusy='',noticeText='',noticeUntil=0;
const consumed=new Set();
const KPS=[5,9,10,15,20];
const hasKp=v=>KPS.includes(v);
const idleHere=()=>!sid&&phase==='idle';
const liveHere=()=>!!sid&&phase==='live'&&!closing&&visible();
const readable=()=>tune.hasValue===true&&performance.now()<tune.until;
const canTune=()=>readable()&&tune.ready===true&&(!car.ok||car.value===0);
const canPropose=()=>liveHere()&&canTune()&&!tuneBusy&&!review&&!tune.hasOffer;
function validReview(){
 return liveHere()&&canTune()&&review&&performance.now()<review.until&&review.version===tune.version&&
  review.from===tune.kp&&review.sid===sid&&!consumed.has(review.id);
}
function tuneMessage(text,span=3500){
 noticeText=text;noticeUntil=performance.now()+span;
}
function readTune(t,start=performance.now()){
 const now=performance.now();
 const connected=t?.connected===true;
 const until=connected&&Number.isInteger(t.age_ms)&&t.age_ms>=0?start+freshness-t.age_ms:0;
 const hasValue=until>now&&['ok','locked'].includes(t.reason)&&t.zero===true&&hasKp(t.kp)&&Number.isInteger(t.version)&&t.version>=0&&t.version<=65535;
 const ready=hasValue&&t.reason==='ok'&&t.ready===true;
 const event=typeof t?.event==='string'?t.event.trim():'';
 const p=t?.proposal;
 tune={seen:typeof t?.connected==='boolean',connected,ready,hasValue,until,event,kp:hasValue?t.kp:null,
       version:hasValue?t.version:null,hasOffer:!!p,reason:t?.reason};
 const accept=liveHere()&&canTune()&&p&&typeof p.id==='string'&&/^[a-f0-9]{32}$/i.test(p.id)&&!consumed.has(p.id)&&
  hasKp(p.kp)&&p.kp!==t.kp&&p.version===t.version&&Number.isSafeInteger(p.remaining)&&p.remaining>0;
 if(review&&(!accept||review.id!==p.id||review.kp!==p.kp||review.from!==t.kp||review.version!==p.version||review.sid!==sid)){
  consumed.add(review.id);review=null;
 }
 if(accept&&!consumed.has(p.id)){
  const expiry=start+p.remaining*1000;
  if(!review){
   review={id:p.id,kp:p.kp,from:t.kp,version:p.version,until:expiry,sid,allowAfter:now+550};
   if(document.fullscreenElement)document.exitFullscreen().catch(()=>{});
  }else review.until=Math.min(review.until,expiry);
 }
 paintTune();
}
function paintTune(){
 const now=performance.now(),isLive=liveHere(),good=readable();
 if(review&&!validReview()){
  if(review.until<=now)tuneMessage('提案已过期，请重新提议。');
  consumed.add(review.id);review=null;
 }
 const linked=tune.connected,working=!!tuneBusy;
 const locked=good&&!canTune(),connecting=linked&&tune.reason==='offline';
 put('ramState',good?'RAM · Kp = '+tune.kp+(locked?' · 只读':''):connecting?'正在直连…':linked?'已直连 · 回读未就绪':tune.seen?'实车未连接':'等待直连状态');
 $('direct').classList.toggle('ready',good&&!locked);
 display('link',!linked);display('unlink',!!linked);
 $('link').disabled=working||pending||!idleHere()||!tune.seen;
 $('unlink').disabled=working||pending||!idleHere()||!tune.seen;
 if(now>=noticeUntil)noticeUntil=0;
 const transient=noticeUntil?noticeText:'';
 const busyText={link:'正在直连实车…',unlink:'正在断开直连…',offer:'正在提交提案…',apply:'正在提交，等待板端回读…',reject:'正在拒绝提案…'}[tuneBusy];
 const status=busyText||[transient,tune.event].filter(Boolean).join(' ');
 put('linkNote',status);display('linkNote',!!status);
 const showReview=isLive&&!!review;
 display('proposal',showReview);
 display('tools',phase==='live'&&!showReview);
 display('offers',isLive&&!showReview&&lastPage===1);
 for(const k of KPS)$('offer'+k).disabled=!canPropose()||tune.kp===k;
 $('reject').disabled=working||!showReview||now<review.allowAfter;
 // The service reports whole seconds. Stop accepting writes before the final fractional second.
 $('apply').disabled=$('reject').disabled||review.until-now<=1000;
 put('fromKp',showReview?review.from:'—');put('toKp',showReview?review.kp:'—');
 put('reviewVersion',showReview?'参数版本 '+review.version+' · 停机改参':'');
 put('expiry',showReview?'等待确认 · 剩余 '+Math.ceil((review.until-now)/1000)+' 秒':'');
 const info=good?'RAM Kp = '+tune.kp+(locked?' · 只读锁定':' · 停机可调'):linked?'回读未就绪':'';
 const note=[!showReview?info:'',status||(!linked&&lastPage===1?'请返回准备页直连实车。':'')].filter(Boolean).join('　');
 display('tuneStatus',isLive&&!!note);put('tuneStatus',isLive?note:'');
}
async function tuneAction(e,act,arg){
 if(!e.isTrusted||tuneBusy||pending||!visible())return;
 let data={};
 if(act==='link'||act==='unlink'){
  if(!idleHere()||!tune.seen||tune.connected!==(act==='unlink'))return;
 }else if(act==='offer'){
  if(!canPropose()||!hasKp(arg)||arg===tune.kp)return;
  data={kp:arg};
 }else if(act==='apply'||act==='reject'){
  if(!validReview()||performance.now()<review.allowAfter||e.detail>1)return;
  if(act==='apply'&&(review.until-performance.now()<=1000||(e.detail===1&&armedId!==review.id)))return;
  armedId='';
  data={id:review.id};
  consumed.add(review.id);
 }else return;
 const owner=sid;
 tuneBusy=act;noticeUntil=0;paintTune();
 if(!owner)$('open').disabled=true;
 try{
  const r=await api(act,data,act==='link'?5000:2800);
  if(owner!==sid)return;
  if(r.ok!==true)tuneMessage('操作未获确认，请查看直连状态。');
 }catch{
  if(owner===sid)tuneMessage(act==='apply'?'提交结果未知，请核对板端回读。':'请求未完成，请检查连接。');
 }finally{
  tuneBusy='';paintTune();
  if(idleHere()&&!pending)$('open').disabled=false;
 }
}
// Replacing a proposal between pointer-down and release cannot approve its successor.
let armedId='';
$('apply').onpointerdown=e=>{armedId=e.isTrusted&&validReview()?review.id:''};
$('apply').onpointercancel=()=>{armedId=''};
for(const act of ['link','unlink','apply','reject'])$(act).onclick=e=>tuneAction(e,act);
for(const k of KPS)$('offer'+k).onclick=e=>tuneAction(e,'offer',k);
const panels=[
 ['助手','边看边聊','把物品放进画面，直接开口。也可以随时打断，换一件再追问。','你看到的物品是什么颜色、什么形状？','和刚才那件相比，哪里不一样？'],
 ['调试','Pitch2 · 3508','速度反馈','仅调 Kp，改参需要停机；本页不发送动作命令。Ki 固定为 0.016，Kd 固定为 0。'],
 ['视觉','同一颗镜头','取景和模型共用松果 CAM。模型会抽帧，回答的画面时刻可能和网页略有差异。','我现在把物品换到哪边了？'],
 ['诊断','3508 反馈诊断','接收状态','无线直连读取反馈。速度原始值为 0 仍是一次读数，横线表示不可用。'],
 ['设备','松果 CAM','本场使用板上的麦克风和扬声器。切页时无需重新开始。']
];
function page(k,d){
 if(k!==lastPage){
  lastPage=k;
  let [section,title,desc,...questions]=panels[k];
  $('tools').dataset.tab=String(k);
  put('tag',section+'  /  0'+(k+1));put('pageTitle',title);
  let p=document.createElement('p');p.textContent=desc;
  $('panel').replaceChildren(p);
  for(const q of questions){
   let t=document.createElement('div'),note=(k===1||k===3);
   t.className=note?'secondary':'quote';t.textContent=note?q:'“'+q+'”';$('panel').append(t);
  }
 }
 renderMetrics(k,d);
 put('bench',d?'4312 实时视觉 · '+d.mirror:'打开对话后，网页和板端选页会同步。');
}
function renderMetrics(k,d){
 if(k===1||k===3){
  const p=$('panel').firstElementChild;
  p.classList.toggle('muted',!car.ok);
  const msg=k===1&&car.ok?'速度原始值见实时波形':car.message;
  if(p.textContent!==msg)p.textContent=msg;
 }
 if(!d&&k!==1&&k!==3)return;
 let events=d?.events||{};
 const rows=[
   [['对话模型','MiniCPM-o 5'],['回答字幕',(events.answers||0)+' 次']],
   [['速度原始值',car.value??'—'],['Kp · RAM 回读',readable()?tune.kp:'—'],['参数版本',readable()?tune.version:'—'],...['Kp','Ki','Kd'].map(k=>[k+' · 源码默认',gains.ok?(gains[k.toLowerCase()]??'—'):'—'])],
   [['取景分辨率','512 × 384'],['已接收',d?.received||0],['已显示',d?.shown||0]],
   [['seq · 帧序号',car.seq??'—'],['tick · 板端时钟',car.tick??'—'],['p2_on · 反馈标志',car.p2_on??'—'],['p2_rx · 接收时刻',car.p2_rx??'—'],['p2_v · 速度原始值',car.value??'—']],
   [['相机',d?.fresh?'有新画面':'待连接'],['语音',d?.voiceOk?'会话中':'未就绪'],['网页',renderUntil>performance.now()?'正在显示':'等待取景'],['实车',car.label]]
 ];
 lines('metrics',rows[k]);
}
async function draw(d,start){
 if(!visible()||closing||sid!==d.sid||d.seq<=ack)return;
 const img=new Image();img.src='data:image/jpeg;base64,'+d.jpeg;await img.decode();
 const limit=start+1300-d.age;
 await raf();
 if(!visible()||closing||sid!==d.sid||limit<performance.now()||img.width!==512||img.height!==384)return;
 ctx.drawImage(img,0,0);display('picture',true);display('idle',false);display('zoom',true);
 renderUntil=limit;
 await raf();
 const t=performance.now(),r=$('picture').getBoundingClientRect();
 if(!visible()||closing||t>=limit||sid!==d.sid||r.width<48||r.height<36||r.bottom<36||r.top>innerHeight-36||r.left>innerWidth-48||r.right<48)return;
 ack=d.seq;historyTimes.push(t);historyTimes=historyTimes.filter(x=>t-x<2000);
 const fps=historyTimes.length>1?((historyTimes.length-1)*1000/(t-historyTimes[0])).toFixed(1)+' 帧/秒':'实时取景';
 $('fps').className='lit';put('fps',fps);
}
function show(d,start=performance.now()){
 phase=d.phase;
 const trace=visible()&&d.phase==='live'&&Array.isArray(d.review)?d.review.join('    →    '):'';
 const label=d.analysisOnly?'自定义数据 · 只读分析，已禁用实车连接和写入':'';
 display('direct',!d.analysisOnly);
 display('reviewTrail',!!(trace||label));
 put('reviewTrail',[label,trace&&'本次工具记录    '+trace].filter(Boolean).join('    /    '));
 telemetry(visible()?d.car:{reason:'hidden'},start);
 readTune(visible()?d.tune:null,start);
 if(d.gains)gains=d.gains;
 const idle=phase==='idle'||phase==='check',busy=phase==='occupied',live=phase==='live',done=phase==='done';
 const end=phase==='closing',lobby=phase==='lobby',pre=phase==='loading'||lobby||end||busy;
 if(!live&&lastPage>=0){lines('metrics',[]);$('panel').replaceChildren();lastPage=-1}
 display('setup',idle);display('pre',pre);display('end',done);
 display('stop',active()&&!busy);$('stop').disabled=end;
 display('begin',lobby);display('lobbyInfo',lobby);
 display('confirm',phase==='check');needsCheck=phase==='check';
 $('open').disabled=pending||!!tuneBusy||!idle||(needsCheck&&!$('checked').checked);
 setNav(live&&d.meta?d.page:0,live&&d.meta&&!closing);
 put('time','');hint('');
 put('tip',active()?'保持网页可见，隐藏超过 2.5 秒将结束':'音频由松果 CAM 采集和播放');
 if(!live)clearFrame();
 if(idle){
  badge(needsCheck?'请检查板端':'镜头和麦克风关闭',needsCheck?'go':'');
  caption('橘工',needsCheck?'上次未确认完整恢复。请先确认板端已返回首页，且采集已关闭。':'开启对话后，这里会显示橘工的回答。');
 }else if(pre){
  $('stop').textContent=end?'正在结束…':'取消并返回';
  let stage=d.stage||'等待连接',ins='请让松果 CAM 保持在首页。程序在内存中运行，此时不会开麦或开镜头。';
  let note='正在准备板端程序，请保持本页可见。';
  if(busy){stage='已有页面正在使用 CAM';ins='请回到先打开的橘工窗口。上一场结束后，这里会自动恢复。';note='等待其他窗口结束。'}
  if(lobby){
   stage=d.touch?'请在松果 CAM 上点按开启':'请从网页开启';
   ins=d.touch?'轻点板上「开启镜头和麦克风」。如果不方便触屏，也可以点下面的按钮。':'没有检测到触摸输入。请用下方按钮确认开启。';
   note='看到实际画面和「可以说话」提示后，再向 CAM 提问。';
   put('time',d.secondsLeft+' 秒后返回首页');$('begin').disabled=d.busy;
  }
  if(end){stage='正在恢复系统首页';ins='请稍候，等待板端确认退出。';note='正在结束本场会话。'}
  badge(busy?'占用中':end?'正在结束':lobby?'等待开启':'连接中','go');
  put('stage',stage);put('instruction',ins);caption('橘工',note);
  $('s1').parentNode.hidden=end||busy;
  $('s1').className=lobby?'ok':'now';$('s2').className=lobby?'now':'';$('s3').className='';
  if(lobby||!end&&!busy)hint(lobby?'镜头和麦克风尚未开启':stage);
 }else if(live){
  const ok=d.talk&&visible()&&renderUntil>performance.now();
  if(ok)readyOnce=true;
  badge(ok?'可以说话':readyOnce?'正在恢复':'正在准备',ok?'ok':'go');
  put('time',d.meta?'剩余 '+duration(Math.ceil(d.seconds-d.elapsed)):'正在连接');
  $('stop').textContent='结束对话';
  if(!d.fresh){clearFrame();hint(d.received?'新画面中断，已隐藏上一帧':'正在等待松果 CAM 画面')}
  else if(!ok)hint('等待语音和画面就绪');
  if(d.reply&&d.meta&&d.reply!==lastCard){lastCard=d.reply;caption(d.origin==='data'?'查询':'橘工',d.reply)}
  else if(!lastCard)caption('橘工',ok?'我在听。现在可以问我画面里的物品，也可以随时切换页面。':'请等「可以说话」提示再开口。');
  page(d.meta?d.page:Math.max(0,lastPage),d);
  paintTune();
 }else if(done){
  if(document.fullscreenElement)document.exitFullscreen().catch(()=>{});
  closing=false;lastCard='';finish(d);
 }
}
const feedback=[
 ['取景','画面持续可见','偶有停顿','没有画面'],
 ['切页','两端都能切，语音继续','只测了板上切换','只测了网页切换','卡住或语音中断'],
 ['看图','描述准确','描述不准确','没有回应'],
 ['回答','有声音和字幕','只有声音','只有字幕','都没有']
];
function finish(d){
 const ok=d.restored&&d.released,fail=!d.started&&!d.restored&&!d.begin;
 let title=ok?'已恢复系统首页':fail?'未能打开橘工':'请检查 CAM 首页';
 let msg=ok?'已核实录音、播放设备关闭，Harness 已退出。':fail?'确认 CAM 开机且处在系统首页，检查同一网络和配对地址 192.0.2.10。':'未收到完整的恢复确认。请先在板上确认系统首页和采集状态。';
 if(fail){
  const fixes={busy:'松果 CAM 正忙。请退出当前应用并回到系统首页，再试一次。',harness:'已有 Harness 在运行。请先在 CAM 上退出它，回到首页后重试。',audio:'板端声卡正在使用。请先结束其他音频程序，回到首页再试。',homepage:'请先把松果 CAM 退回系统首页，再试一次。',host:'设备身份不匹配，已停止。请核对已配对的 CAM。',vendor:'当前板端的官方程序不匹配，未启动采集。',memory:'板端剩余内存不足，已停止。请退出其他应用后再试。',transfer:'界面加载中断，请检查网络。',preflight:'板端自检未通过。先退出其他应用，让 CAM 回到系统首页后重试。'};
  fixes.empty_busy='发现空的 busy 占用标记。请先核实板端应用和设备是否已退出。程序已停止，不会自动清除标记。';
  if(fixes[d.err])msg=fixes[d.err];
 }
 if(d.exit==='TIMEOUT')msg='等待开启超时，本场没有启动采集。'+msg;
 else if(d.exit)msg='启动页已关闭，未启动采集。'+msg;
 else if(d.reason==='hidden'||d.reason==='closed')msg='网页不可见，本场已停止。'+msg;
 else if(d.reason==='not_rendered')msg='网页未持续显示新画面，本场已停止。'+msg;
 else if(d.begin&&!d.ready)msg='本场未达到对话就绪条件。'+msg;
 if(d.warning&&d.warning!=='touch_unavailable'){
  const meanings={auth:'厂商认证失败',network:'厂商连接失败',upstream_lost:'模型连接中断',unbound:'设备尚未绑定',quota:'厂商限流',ready_timeout:'模型未及时就绪',audio_unavailable:'音频设备未就绪',no_fresh_camera:'相机无新画面',desktop_not_rendering:'网页显示中断'};
  msg=(meanings[d.warning]||'板端启动或运行异常')+'。'+msg;
 }
 badge(ok?'已结束':fail?'连接未完成':'待核实',ok?'ok':'err');
 put('result',title);put('resultText',msg);caption('橘工',d.ready?'本次对话已结束，画面和字幕已清除。':'本场没有进入自由对话。');
 lines('stats',d.ready?[['网页显示 / 接收',d.shown+' / '+d.received+' 帧'],['网页切页 / 板端切页',(d.events.pc||0)+' / '+(d.events.touch||0)+' 次'],['回答字幕',(d.events.answers||0)+' 次']]:[]);
 display('feedback',d.ready&&!d.feedback);if(d.feedback)caption('橘工','反馈已保存在本机。没有保存音视频或问答原文。');
 const f=$('feedback');
 if(d.ready&&!f.children.length){
  for(const [name,...opts] of feedback){
   const l=document.createElement('label'),s=document.createElement('select');l.textContent=name;
   for(const [k,t] of ['未测或跳过',...opts].entries())s.add(new Option(t,k));l.append(s);f.append(l);
  }
  let b=document.createElement('button');b.textContent='保存本机反馈';f.append(b);
 }
}
$('feedback').onsubmit=async e=>{
 e.preventDefault();const choices=[...e.target.querySelectorAll('select')].map(s=>+s.value);
 try{await api('feedback',{choices});display('feedback',false)}catch{badge('未能保存','err')}
};
$('open').onclick=async e=>{
 if(!e.isTrusted||pending||tuneBusy||sid||!visible()||!['idle','check'].includes(phase))return;
 pending=true;$('open').disabled=true;paintTune();
 try{
  const d=await api('open',{seconds,mirror:$('mirror').checked,checked:$('checked').checked},4500);
  if(d.sid){sid=d.sid;reset()}
  show(d);
 }catch{badge('打开失败，请重试','err')}
 finally{pending=false}
};
$('begin').onclick=async e=>{
 if(!e.isTrusted||!visible()||phase!=='lobby'||pending)return;
 $('begin').disabled=true;try{await api('begin')}catch{badge('请核对板端','go')}
};
$('stop').onclick=async()=>{
 if(!active())return;
 closing=true;paintTune();clearFrame();caption('橘工','正在结束会话。');$('stop').disabled=true;
 try{await api('stop')}catch{leave()}
};
$('next').onclick=()=>{if(phase==='done'){sid='';reset();show({phase:'idle'});$('open').disabled=true}};
$('checked').onchange=()=>{$('open').disabled=needsCheck&&!$('checked').checked};
for(const b of nav)b.onclick=()=>{if(phase==='live'&&visible()&&!closing)api('page',{page:+b.dataset.page}).catch(()=>{})};
for(const b of document.querySelectorAll('[data-n]'))b.onclick=()=>{
 seconds=+b.dataset.n;for(const x of $('length').children)x.classList.toggle('pick',x===b);
};
$('help').onclick=()=>$('guide').showModal();
$('close').onclick=()=>$('guide').close();
function zoom(){
 if(document.fullscreenElement)document.exitFullscreen().catch(()=>{});
 else if(phase==='live'&&!$('picture').hidden)$('screen').requestFullscreen().catch(()=>{});
}
$('zoom').onclick=zoom;$('picture').ondblclick=zoom;
document.addEventListener('fullscreenchange',()=>{
 if(document.fullscreenElement){$('zoom').title='退出全屏';$('zoom').setAttribute('aria-label','退出全屏')}
 else{$('zoom').title='放大取景';$('zoom').setAttribute('aria-label','放大取景')}
});
window.addEventListener('pagehide',()=>{leave();clearFrame();caption('橘工','');lastCard='';clearTelemetry('hidden')});
document.addEventListener('visibilitychange',()=>{
 if(!visible()){clearFrame();clearTelemetry('hidden');if(active())badge('网页已隐藏','go')}
});
async function poll(){
 const start=performance.now(),requestSid=sid;
 try{
  if(!pending){
   const d=await api('pulse',{ack});
   if(requestSid===sid&&!pending){
    if(d.jpeg&&d.phase==='live')await draw(d,start);
    delete d.jpeg;
    if(requestSid===sid&&(!closing||d.phase!=='live'))show(d,start);
   }
  }
 }catch{
  clearTelemetry('lost');
  if(performance.now()-lastContact>1800){clearFrame();badge('本机服务中断','err');caption('橘工','请确认 CAM 恢复首页，重新打开程序。');$('open').disabled=true}
 }finally{
  setTimeout(poll,active()?Math.max(12,65-(performance.now()-start)):450);
 }
}
setInterval(()=>{
 if(carDeadline&&performance.now()>=carDeadline)clearTelemetry(car.ok?'stale':'lost');
 if(tune.hasValue&&!readable()){
  tune.hasValue=tune.ready=false;tune.kp=tune.version=null;tune.event='板端回读超时，已暂停调参。';
  if(phase==='live'&&lastPage===1)renderMetrics(1);
 }
 if(review||tune.connected||noticeUntil)paintTune();
 if(renderUntil&&performance.now()>=renderUntil){
  clearFrame();if(phase==='live'){badge('画面中断','go');hint('已隐藏过期画面')}
 }
},100);
async function art(){
 if(matchMedia('(prefers-reduced-motion: reduce)').matches)return;
 const delays=await (await fetch('/timing.json')).json();
 const imgs=delays.map((_,i)=>{let img=new Image();img.src='/idle/'+i+'.png';return img});
 await Promise.all(imgs.map(i=>i.decode()));
 let i=0;
 function tick(){
  if(visible()&&!$('idle').hidden){const current=imgs[i];current.id='mascot';current.alt='橘工状态图标';$('mascot').replaceWith(current)}
  const ms=delays[i];i=(i+1)%imgs.length;setTimeout(tick,Math.max(70,ms));
 }
 tick();
}
setNav(0,false);clearFrame();poll();art().catch(()=>{});
