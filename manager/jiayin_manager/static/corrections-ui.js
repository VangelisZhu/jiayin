import {initOwnership,ownershipPanels} from './ownership-ui.js?v=preview14';
let c;
export function initCorrections(context){c=context;initOwnership({...context,refresh:correctionsPage});}
export async function sourcesPage(){
 const current=c.navigationGuard();
 const {api,el,text,actions,button,shell,notice}=c;
 const config=await api('sources-config');if(!current())return;
 const choices=[['qq','QQ 音乐'],['netease','网易云音乐']].map(([id,label])=>({id,label,input:el('input',{type:'checkbox',checked:config.enabled.includes(id),'aria-label':label})}));
 shell('资料来源','只在主动搜索时查询所选来源；关闭两项后仍可手动编辑。',el('section',{class:'panel'},...choices.map(x=>el('label',{class:'checkfield'},x.input,x.label)),text('公开接口可能限流或变化，来源故障不会阻止播放。AI 设置独立管理。'),button('保存来源',async()=>{await api('sources-config','PUT',{enabled:choices.filter(x=>x.input.checked).map(x=>x.id)});notice('资料来源已更新');},true)));
}
export async function membersPage(){
 const current=c.navigationGuard();
 const {api,el,text,actions,button,shell,notice}=c;
 const members=await api('members');if(!current())return;
 shell('成员与权限','成员先在家音设置连接后台，再由管理员批准。直接修改会影响家庭共享音乐文件。',el('div',{},...members.map(m=>{
  const role=el('select',{'aria-label':'权限 '+m.username},...Object.entries({readonly:'只读',request:'提交申请',direct:'直接修改'}).map(([id,label])=>el('option',{value:id},label)));role.value=m.role;
  return el('section',{class:'panel'},el('h2',{},m.username),text(m.approved?(m.enabled?'已批准':'已停用'):'等待批准加入'),actions(role,button('批准 / 保存权限',async()=>{await api('members/'+m.id,'PUT',{role:role.value,enabled:true});notice('权限已更新');await membersPage();},true),button('停用',async()=>{await api('members/'+m.id,'PUT',{role:role.value,enabled:false});await membersPage();})),...m.devices.map(d=>el('div',{class:'issue'},text(d.name+' · '+(d.revoked?'已撤销':'有效')),d.revoked?null:button('撤销设备',async()=>{await api('devices/'+d.id+'/revoke','POST',{});await membersPage();}))));
 })),[button('刷新',membersPage)]);
}
const reviewView={status:'open',q:'',cursor:0,history:[],revision:'',rows:new Map()};
const statusName={pending:'待审核',approved:'已批准',queued:'排队中',waiting_playback:'等待播放结束',
 executing:'正在执行',draft:'待提交',failed:'执行失败',paused:'已暂停',awaiting_scan:'等待服务器核对',
 verified:'已完成并核对',rejected:'已拒绝',withdrawn:'已撤回',undone:'已回退',partly_undone:'部分已回退'};

async function openReview(key){
 const {api,el,text,actions,button,dialog,diff,names,navigationGuard}=c;
 const current=navigationGuard(), item=await api('corrections/'+key);
 if(!current())return;
 const review=item.status==='pending'||(!item.job_id&&['paused','failed'].includes(item.status));
 const checks=[], reason=el('textarea',{rows:3,placeholder:'审核说明（可选）','aria-label':'审核说明'});
 const feedback=el('p',{role:'alert'}), footer=[];
 let busy=false;
 async function send(action,body={}){
  if(busy)return;
  busy=true;
  try{
   await api('corrections/'+key+'/'+action,'POST',body);
   document.querySelector('#drawer').close();
   await correctionsPage();
  }catch(e){feedback.textContent=e.message;}finally{busy=false;}
 }
 if(review){
  footer.push(button('拒绝',()=>send('review',{accept:false,reason:reason.value})),
   button('批准选中修改',()=>{
    const chosen=checks.filter(x=>x.input.checked);
    const fields=Object.fromEntries(chosen.map(x=>[x.id,x.fields.filter(f=>f.input.checked).map(f=>f.key)]));
    if(!chosen.length||Object.values(fields).some(f=>!f.length)){
     feedback.textContent='请为每个选中的项目至少选择一个字段。';return;
    }
    return send('review',{accept:true,change_ids:chosen.map(x=>x.id),fields,reason:reason.value});
   },true));
 }
 if(item.status==='draft'&&item.member_id==='admin')footer.push(button('确认并应用',()=>send('submit'),true));
 if((item.job_id||item.approval)&&['paused','failed'].includes(item.status))footer.push(button('继续已批准任务',()=>send('retry')));
 if(['draft','pending','approved','waiting_playback','queued','paused'].includes(item.status))
  footer.push(button('撤回未执行申请',()=>{if(window.confirm('仅撤回尚未写入的申请，确定继续？'))return send('withdraw');}));
 const sections=item.preview.map((p,i)=>{
  const result=item.decisions[i],input=el('input',{type:'checkbox',checked:true,'aria-label':p.title});
  const fields=Object.keys(p.values).concat(p.cover?['cover']:[]).map(key=>({key,input:el('input',{type:'checkbox',checked:true,'aria-label':names[key]||key})}));
  checks.push({id:p.id,input,fields});
  return el('section',{class:'panel'},el('h3',{},p.title),text('申请内容'),diff(p),p.cover?text('含内嵌封面'):null,
   item.status==='draft'?text('待提交预览'):review?el('div',{},el('label',{class:'checkfield'},input,'选择本项'),fields.map(f=>el('label',{class:'checkfield'},f.input,names[f.key]||f.key))):
    el('div',{},text(result.selected?'获批字段 · '+Object.keys(result.values||{}).map(k=>names[k]||k).concat(result.cover?['封面']:[]).join('、'):'未批准'),
       text('文件结果 · '+({queued:'待写入',draft:'草稿',rejected:'未执行',applied:'已写入',undone:'已回退',undo_queued:'等待回退'}[result.status]||'待核对'))));
 });
 dialog(review?'审核修改申请':'申请详情',el('div',{},text(item.note||'歌曲资料纠正'),
  item.source?text('来源 · '+item.source.provider):null,sections,
  item.review?text('审核说明 · '+(item.review.reason||'未填写')):null,
  (item.verification||[]).map(t=>text(t)),review?reason:null,feedback),footer);
}

export async function correctionsPage(background=false){
 const current=c.navigationGuard();
 const {api,el,text,actions,button,shell,badge,dialog}=c, v=reviewView;
 const params=new URLSearchParams({page:'true',limit:'50',cursor:String(v.cursor),status:v.status,q:v.q,revision:background===true?v.revision:''});
 const response=await api('corrections?'+params);
 if(!current()||response.unchanged)return;
 const ownership=await ownershipPanels(current);if(!current())return;
 const items=Array.isArray(response)?response:response.items;
 const search=el('input',{type:'search',placeholder:'歌名、申请人或编号',value:v.input??v.q,'aria-label':'搜索申请',oninput:e=>{v.input=e.target.value;}});
 function filter(status){v.cursor=0;v.history=[];v.status=status;v.q=(search.value||'').trim();return correctionsPage();}
 const controls=el('form',{class:'actions',onsubmit:e=>{e.preventDefault();filter(v.status);}},search,
  button('搜索',()=>filter(v.status),true),
  Object.entries({'':'全部',open:'待处理',pending:'待审核',waiting:'等待中',failed:'失败',closed:'已结束'}).map(([key,label])=>
    button(label,()=>filter(key),key===v.status)));
 const next=new Map();
 const cards=items.map(item=>{
  const key=JSON.stringify(item),old=v.rows.get(key);
  if(old&&background===true){next.set(key,old);return old;}
  const age=Math.max(0,Math.floor(Date.now()/1000)-(item.updated||item.at||0));
  const feedback=el('p',{role:'alert'});
  const verify=async()=>{
   try{
    const results=await api('navidrome/verify?job_id='+item.job_id,'POST',{});
    dialog('仅重新核对',el('div',{},results.map(r=>text(r.detail))));
    await correctionsPage();
   }catch(e){feedback.textContent=e.message;}
  };
  const node=el('section',{class:'panel review-card'},actions(badge(statusName[item.status]||item.status,['failed','paused'].includes(item.status)),
   el('strong',{},item.username),el('small',{},'#'+item.id.slice(0,10))),
   el('h3',{},item.preview.map(p=>p.title).join(' · ')||'歌曲资料纠正'),
   item.waiting_devices?text('正在播放的设备 · '+item.waiting_devices+' 台'):null,
   item.ahead?text('前方还有 '+item.ahead+' 个申请'):null,
   item.progress?text('已完成 '+item.progress.completed+' / '+item.progress.total+' 项'+(item.progress.failed?' · '+item.progress.failed+' 项失败':'')):null,
   item.stage?text(item.stage):null,item.error?text(item.error,'warn'):null,item.message?text(item.message):null,
   item.status==='waiting_playback'?text('已上报播放占用，所有相关设备释放后自动继续。'):null,
   item.updated?text('最近进展 · '+new Date(item.updated*1000).toLocaleString()+(item.status==='executing'&&age>120?' · 耗时较长，请检查文件任务':' ')):null,
   item.status==='awaiting_scan'?text('自动核对已尝试 '+(item.verify_attempts||0)+' / 3 次，手动核对不会再次写入文件。'):null,
   actions(button(item.status==='pending'?'审核':'查看申请与结果',()=>openReview(item.id),item.status==='pending'),
    item.job_id&&item.status==='awaiting_scan'?button('仅重新核对',verify):null,
    button('复制诊断编号',async()=>{try{await navigator.clipboard.writeText(item.id);feedback.textContent='已复制';}catch{feedback.textContent=item.id;}})),feedback);
  next.set(key,node);return node;
 });
 const pager=actions(v.history.length?button('上一页',()=>{v.cursor=v.history.pop();return correctionsPage();}):null,
  text('第 '+(v.history.length+1)+' 页 · '+items.length+' 项'),
  response.next?button('下一页',()=>{v.history.push(v.cursor);v.cursor=response.next;return correctionsPage();}):null);
 const y=globalThis.scrollY||0;
 shell('资料纠正与审核','作品归属只影响浏览分组。修改音乐文件需单独审核，播放保护仅覆盖已上报设备。',
  el('div',{},ownership,controls,cards.length?cards:text('此范围暂无申请'),pager),[button('刷新',()=>correctionsPage())]);
 v.revision=response.revision||'';v.rows=next;
 if(background===true)globalThis.scrollTo?.(0,y);
}
export async function sourceCorrection(track){
 const {api,el,text,field,actions,button,dialog,notice,names}=c;
 if(!track.server_id)throw Error('请先核对该曲目的音乐服务器身份');
 const query=el('input',{value:track.metadata.title+' '+track.metadata.artists.join(' '),'aria-label':'检索关键词'});
 const kind=el('select',{'aria-label':'检索对象'},el('option',{value:'song'},'歌曲'),el('option',{value:'album'},'专辑'),el('option',{value:'artist'},'歌手'));
 const results=el('div',{});
 const search=async()=>{const term=query.value,type=kind.value;results.replaceChildren(text('正在查询：'+term));await Promise.all(['qq','netease'].map(async source=>{try{const r=await api('sources/search','POST',{query:term,kind:type,source});results.append(...r.errors.map(e=>text(e.source+'：'+e.message)),...r.items.map(item=>el('section',{class:'panel'},el('h3',{},item.title),text(item.source+' · '+(item.values.artists||[]).join(' / ')+' · '+(item.values.album||'')),button('查看字段与歌词',()=>chooseSource(track,item),true))));}catch(e){results.append(text(source+'：'+e.message));}}));};
 dialog('QQ / 网易云纠正 · '+track.metadata.title,el('div',{},text('默认只处理当前歌曲。来源资料可能属于其他发行版本，请核对。'),field('关键词',query),actions(kind,button('搜索候选',search,true)),button('手动纠正',()=>chooseSource(track,null)),results));
}
async function chooseSource(track,chosen){
 const {api,el,text,field,actions,button,dialog,notice,names}=c;
 const item=chosen?await api('sources/'+chosen.id):{values:{}};
 const values={},inputs={};
 const arrays=['artists','album_artists','genres'];
 for(const key of ['title','artists','album','album_artists','date','genres','language','region','album_version']){
  const before=track.metadata[key];
  const selected=el('input',{type:'checkbox','aria-label':'修改 '+names[key]});
  const value=item.values[key]??before;
  const input=el('textarea',{rows:1,'aria-label':names[key]},Array.isArray(value)?value.join('\n'):value);
  input.addEventListener('input',()=>selected.checked=true);inputs[key]={selected,input};
  values[key]=el('section',{class:'change'},el('label',{},selected,' '+names[key]),text('原值：'+(Array.isArray(before)?before.join(' / '):before)),input);
 }
 const lyrics=el('textarea',{rows:7,'aria-label':'原文歌词'},item.lyrics||'');const translation=el('textarea',{rows:5,'aria-label':'中文译文'},item.translation||'');
 const lc=el('input',{type:'checkbox','aria-label':'更新原文歌词'}),tc=el('input',{type:'checkbox','aria-label':'更新中文译文'}),cover=el('input',{type:'checkbox','aria-label':'更新当前歌曲内嵌封面'});
 const content=el('div',{},...(item.warnings||[]).map(w=>text(w)),text('逐项选择需要修改的字段；未勾选内容保持不变。修改共享文件会影响所有家庭成员。'),text('时长：本地 '+track.duration+' 秒 / 来源 '+(item.duration||'未知')+' 秒'),...Object.values(values),el('label',{},lc,'更新原文歌词'),lyrics,el('label',{},tc,'更新中文译文（独立轨道）'),translation,item.cover_url?el('div',{},el('img',{src:'/api/sources/'+item.id+'/cover',alt:'来源封面',width:160,height:160}),el('label',{},cover,'更新当前歌曲内嵌封面')):null);
 dialog('字段对照 · '+track.metadata.title,content,[button('生成修改预览',async()=>{
  const selected={};for(const [key,v] of Object.entries(inputs))if(v.selected.checked)selected[key]=arrays.includes(key)?v.input.value.split('\n').map(s=>s.trim()).filter(Boolean):v.input.value;
  const body={ids:[track.server_id],values:selected,candidate_id:item.id||'',cover:cover.checked};if(lc.checked)body.lyrics=lyrics.value;if(tc.checked)body.translation=translation.value;
  await api('corrections/preview','POST',body);
  Object.assign(reviewView,{status:'',cursor:0,history:[],input:'',q:''});document.querySelector('#drawer').close();await c.go('corrections');
 },true)]);
}
