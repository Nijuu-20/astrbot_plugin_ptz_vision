const $ = id => document.getElementById(id);
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
let state, position, editing, pending = false, removal = false;
let sequence = 0;
const message = (s, error=false) => {
  $('notice').hidden = !s;
  $('notice').textContent = s;
  $('notice').classList.toggle('error', error);
};
async function api(command) {
  const r = command ? await bridge.apiPost('control',{guard:state.guard,revision:state.revision,...command}) : await bridge.apiGet('status',{});
  if (r?.status==='error') throw new Error(r.message || '操作失败');
  const data = r?.status==='ok' && r.data ? r.data : r;
  if (!data?.guard) throw new Error('无法确认登录状态，请从本机 AstrBot 面板进入。');
  return data;
}
function el(tag, text, cls) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (cls) node.className=cls;
  return node;
}
function svg(parent, tag, attrs, text='') {
  const node=document.createElementNS('http://www.w3.org/2000/svg',tag);
  for(const [key,value] of Object.entries(attrs)) node.setAttribute(key,value);
  node.textContent=text;
  $(parent).append(node);
}
const xy=(angle,r)=>[174+r*Math.sin(angle),113-r*Math.cos(angle)];
for(let index=0; index<60; index++){
  const angle=index*Math.PI/30;
  const [x1,y1]=xy(angle,84), [x2,y2]=xy(angle,index%5===0?76:81);
  svg('ticks','line',{x1,y1,x2,y2,stroke:'#6b9486'});
}
function renderDial() {
  const first=state.views[0]?.point?.x || 0;
  const angle=x=>(x-first)*171*Math.PI/180;
  $('points').replaceChildren();
  const current=position && state.views.find(v=>Math.abs(v.point.x-position.x)<0.004 && Math.abs(v.point.y-position.y)<0.012);
  if(position){
    const a=angle(position.x);
    const left=xy(a-0.38,76), right=xy(a+0.38,76);
    svg('points','path',{d:'M174,113 L'+left+' A76,76 0 0 1 '+right+'Z',fill:'#b7e8c12b'});
    const [x2,y2]=xy(a,85);
    svg('points','line',{x1:174,y1:113,x2,y2,stroke:'#aef4c1','stroke-width':2.5});
  }
  state.views.forEach((v,i)=>{
    const a=angle(v.point.x);
    const [x,y]=xy(a,84);
    const active=current===v;
    svg('points','circle',{cx:x,cy:y,r:12,fill:active?'#bef7bc':'#f5faf5'});
    svg('points','text',{x,y:y+4,'text-anchor':'middle','font-weight':700,'font-size':12,fill:'#123d37'},String(i+1));
  });
  $('direction').textContent=position?(current?.name||'其他位置'):'未读取实时位置';
  $('coords').textContent=position?'X '+position.x.toFixed(4)+'   Y '+position.y.toFixed(4):'顶部为首个预设位 · 方向示意';
}
function render(s) {
  state=s;
  if(s.position) position=s.position;
  $('loading').hidden=true;
  $('app').hidden=false;
  const label=(id,value,ok)=>{ $(id).textContent=value;$(id).classList.toggle('ok',!!ok); };
  label('camera',s.model||'待配对',s.model);
  $('cameraNote').textContent=s.firmware?'已配对 · '+s.firmware:'在 Windows 上运行配对工具';
  label('private',s.enabled?'可按需查看':s.paused?'已暂停':'待配置',s.enabled);
  $('provider').textContent=s.provider_ready?s.provider:'请配置支持图片输入的模型';
  label('idle',s.auto_ready?'允许自主查看':s.paused||!s.idle_switch||!s.idle_config?'已停止':'待授权',s.auto_ready);
  const count=s.views.filter(v=>v.idle).length;
  $('gate').textContent=count+' 个授权位 · 无每日次数上限';
  $('linked').textContent=s.authorized?'已授权 · 仅本人':s.companion==='已连接'?'已连接 · 待授权':s.companion;
  $('share').textContent=s.ambient?'由陪伴插件决定':'未启用';
  $('quota').textContent=s.quota?'已用 '+s.quota:'暂不可用';
  const c=s.counts;
  const steps=s.trace?.length?s.trace:['本次运行尚无自动观察决策'];
  $('trace').replaceChildren(...steps.map(step=>el('li',step)));
  $('counterNote').textContent=s.counts_saved?'北京时间 · 仅统计启用此版本后的自动观察':'今日计数暂时仅在内存中';
  $('people').textContent=s.person_enabled?s.person_feed+' · '+c.entries+' 次新信号':'已关闭';
  $('entryCounts').textContent=c.entry_choices+' 次决策 · '+c.entry_views+' 个画面';
  $('timerCounts').textContent=c.timed_choices+' 次决策 · '+c.timed_views+' 个画面';
  $('roundCounts').textContent=c.view_rounds+' 轮观察 · '+c.declined+' 次放弃 · '+c.stopped+' 次谨慎停止';
  $('personPolicy').textContent=s.person_enabled?'人形触发从当前授权位开始。连续上报会合并，收到离开通知或信号中断 '+s.rearm_seconds+' 秒后可再次触发。':'可在插件配置中开启人形触发。';
  $('entryNote').textContent=s.person_note?'最近一次处理 · '+s.person_note:'';
  $('cityPolicy').textContent=s.same_city?'同城补看已开启。无重点时按列表顺序查看同一城市的其他授权位，找到重点即停。':'同城补看未开启，每轮只看一个位置。';
  $('topicCounts').textContent=c.topics+' 轮有话题 · '+c.deduplicated+' 次去重 · '+c.boosted+' 次优先接收';
  $('extraCounts').textContent=c.extra_views+' 个补看画面 · '+c.empty_rounds+' 轮看完无重点';
  $('boostPolicy').textContent=s.boost?'同组连续 '+s.empty_threshold+' 轮无重点，且连续在线 '+s.quiet_minutes+' 分钟无人形回报，再次触发并看清一人清醒时，优先考虑合适的话题。'+(s.quiet_ready?'时长条件已满足。':'时长条件尚未满足。'):'久无人形后的话题加权未开启。';
  $('offerCounts').textContent=c.submitted+' 次提交 · '+c.accepted+' 次接收 · '+c.rejected+' 次拒收'+(c.unknown?' · '+c.unknown+' 次待确认':'');
  $('deliveryCounts').textContent=c.delivered+' 次确认送达 · '+c.expired+' 次过期 · '+c.skipped+' 次跳过';
  $('material').textContent='最近观察 · '+s.material;
  $('receipt').textContent='最近接收的素材 · '+s.delivery;
  $('last').textContent=s.last?s.outcome+' · '+s.last:'本次运行尚无';
  $('policy').textContent=s.authorized?'私聊空闲 '+s.after_minutes+' 分钟后，每 '+s.interval+' 分钟由机器人决定是否观察。分享沿用陪伴小屋的免打扰与消息额度。':'在陪伴小屋的本人私聊窗口打开「外部插件授权」，选择本插件并授权生活状态。如需主动分享，另选「提交主动联系素材」。';
  const next=s.auto_ready&&s.next_minutes>0?'约 '+s.next_minutes+' 分钟后再次检查空闲状态':'';
  $('statusNote').textContent=s.busy?'镜头操作中…':[s.idle_notice,next].filter(Boolean).join(' · ');
  $('pause').disabled=false;
  $('pause').textContent=s.paused?'恢复镜头':'暂停镜头';
  $('pause').className=s.paused?'':'pause';
  $('toggle').textContent=s.idle_switch?'停止主动观察':'开启主动观察';
  $('toggle').disabled=!s.idle_config;
  $('views').replaceChildren();
  const disabled=s.paused||!s.configured||!!s.issue;
  for(const [i,v] of s.views.entries()){
    const row=el('div','','preset'), info=el('div','');
    const scope=v.idle?'私聊与空闲观察':'仅私聊观察';
    info.append(el('b',v.name),el('small',(v.city||'未分组')+' · '+scope));
    if(s.boost&&v.streak) info.append(el('small','本组连续 '+v.streak+' 轮未见重点'));
    const edit=el('button','编辑','link'),go=el('button','转向','minor');
    edit.disabled=go.disabled=disabled;
    edit.onclick=()=>openEditor(v);
    go.onclick=()=>act({action:'move',target:v.name},'云台已到达'+v.name+'。');
    row.append(el('span',String(i+1),'number'),info,edit,go);
    $('views').append(row);
  }
  if(!s.views.length) $('views').append(el('p','调整镜头后，保存第一个预设位置。'));
  for(const node of document.querySelectorAll('[data-move],#read,#add,#home')) node.disabled=disabled;
  $('home').disabled=disabled||!s.views.length;
  renderDial();
}
async function act(payload,success='') {
  if(pending && payload?.action!=='pause') return;
  const serial=++sequence;
  pending=true;
  const revision=state?.guard;
  try {
    if(payload?.action==='move')message('正在转动，等待云台停稳…');
    const s=await api(payload);
    if(serial!==sequence)return;
    if(payload && revision!==s.guard) throw new Error('插件已重新加载，请刷新。');
    if(!payload || payload.action==='pause' || payload.action==='resume') position=null;
    render(s);
    message(s.issue||success,!!s.issue);
    if($('edit').open) $('edit').close();
  } catch(error){
    if(serial!==sequence)return;
    if(!state)$('loading').hidden=true;
    if(payload?.action==='move'||payload?.action==='position'){
      position=null;
      renderDial();
    }
    const msg=error.message||'操作未确认，请刷新并检查连接。';
    if($('edit').open) $('formIssue').textContent=msg;
    else message(msg,true);
  } finally {if(serial===sequence)pending=false;}
}
function openEditor(view) {
  editing=view?.name||'';
  removal=false;
  $('formTitle').textContent=editing?'编辑位置':'保存当前朝向';
  $('name').value=editing;
  $('city').value=view?.city||'';
  $('allowed').checked=view?.idle||false;
  $('replace').checked=false;
  $('replaceLabel').hidden=!editing;
  $('remove').hidden=!editing;
  $('remove').textContent='移除位置';
  $('formIssue').textContent='';
  $('edit').showModal();
  $('name').focus();
}
$('cancel').onclick=()=>$('edit').close();
$('remove').onclick=()=>{
  if(!removal){
    $('formIssue').textContent='将从电脑移除这个位置。若移除首个位置，下一个会成为回正位置。';
    $('remove').textContent='确认移除';
    removal=true;
    return;
  }
  act({action:'remove',target:editing},'已移除本机预设位。');
};
$('editForm').onsubmit=e=>{
  e.preventDefault();
  const action=!editing||$('replace').checked?'save':'edit';
  act({action,target:editing,name:$('name').value.trim(),city:$('city').value.trim(),idle:$('allowed').checked},'已保存预设位和授权。');
};
$('add').onclick=()=>openEditor();
$('read').onclick=()=>act({action:'position'},'已读取云台位置，没有取景。');
$('refresh').onclick=()=>act(null);
$('pause').onclick=()=>act({action:state.paused?'resume':'pause'},state.paused?'已解除暂停。':'插件的镜头调用已暂停。');
$('toggle').onclick=()=>act({action:state.idle_switch?'idle_off':'idle_on'},'已更新空闲观察开关。');
$('home').onclick=()=>act({action:'move',target:state.views[0].name},'已回到首个位置。');
for(const button of document.querySelectorAll('[data-move]')) button.onclick=()=>act({action:'move',target:button.dataset.move},'云台已停稳。');
try{
  if(!bridge)throw new Error('请从本机 AstrBot 面板的插件视图进入镜头工作台。');
  await bridge.ready();
  await act(null);
}catch(e){$('loading').hidden=true;message(e.message,true);}
