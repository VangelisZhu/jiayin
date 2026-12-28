import {studio} from './studio.js?v=21';
import {initCorrections,membersPage,correctionsPage,sourceCorrection,sourcesPage} from './corrections-ui.js?v=preview21';
const $ = s => document.querySelector(s);
const state = {page:'overview',libraryView:'songs',groupOffset:0,selected:new Set(),q:'',issue:'',offset:0,filterIds:[],tracks:[],summary:{},changes:new Set()};
const names={title:'歌名',artists:'歌曲歌手',artist_credit:'显示署名',album:'专辑',album_artists:'专辑歌手',artist_ids:'歌手 MusicBrainz ID',album_artist_ids:'专辑歌手 MusicBrainz ID',genres:'曲风',date:'发行日期',original_date:'首次发行日期',track:'曲序',disc:'碟号',language:'语种',region:'整理地区',album_version:'专辑版本',recording_id:'MusicBrainz 录音 ID',release_id:'发行 ID',release_track_id:'发行曲目 ID',compilation:'合集',lyrics:'歌词',path:'路径'};
const issueNames={unreadable:'暂时无法读取',missing_date:'缺少发行日期',missing_track:'缺少曲序',encoding:'歌曲标签乱码',lyrics_encoding:'歌词编码异常',missing_title:'缺少歌名',missing_artists:'缺少歌曲歌手',missing_album:'缺少专辑',missing_album_artists:'缺少专辑歌手',missing_genres:'缺少曲风',missing_region:'缺少整理地区',missing_language:'缺少语种',collaboration:'合唱署名待核对',album_review:'同名专辑版本待核对',directory:'目录整理建议',missing_file:'原文件待核对'};
const statuses={withdrawn:'已撤回',waiting_playback:'等待歌曲播放结束',pending:'待审核',approved:'已批准',executing:'正在执行',draft:'待确认',queued:'已排队',undo_queued:'回退已排队',applied:'已应用',undone:'已回退',rejected:'已拒绝',paused:'已暂停',running:'运行中',failed:'有失败项',awaiting_scan:'等待服务器核对',verified:'已核对',completed:'已完成',supported:'有来源支持',conflict:'存在冲突',insufficient:'资料不足'};
function el(tag,attrs={},...children){const n=document.createElement(tag);for(const[k,v]of Object.entries(attrs)){if(k.startsWith('on'))n.addEventListener(k.slice(2),v);else if(k==='class')n.className=v;else if(k==='checked')n.checked=v;else if(v!==undefined&&v!==null)n.setAttribute(k,v);}for(const c of children.flat(Infinity))if(c!==null&&c!==undefined)n.append(c instanceof Node?c:document.createTextNode(String(c)));return n;}
const button=(text,fn,primary=false)=>{
 const node=el('button',{type:'button',class:primary?'primary':''},text);
 node.addEventListener('click',async()=>{
  if(node.disabled)return;
  node.disabled=true;node.setAttribute('aria-busy','true');state.actionPending=(state.actionPending||0)+1;
  try{await act(fn);}finally{node.disabled=false;node.removeAttribute('aria-busy');state.actionPending--;}
 });
 return node;
};
const text=(s,cls='muted')=>el('p',{class:cls},s);
const actions=(...c)=>el('div',{class:'actions'},c);
const badge=(s,warn=false)=>el('span',{class:'badge'+(warn?' warn':'')},statuses[s]||s);
function notice(message){$('#notice').textContent=message;$('#notice').classList.add('show');clearTimeout(notice.timer);notice.timer=setTimeout(()=>$('#notice').classList.remove('show'),6500);}
async function act(fn){try{return await fn();}catch(e){if(e.name!=='AbortError')notice(e.message||'操作失败，请重试');}}
async function api(path,method='GET',body){
 const controller=method==='GET'?new AbortController():null;
 const navigation=state.renderController?.signal;
 const cancel=()=>controller?.abort();
 let timedOut=false;
 if(controller){if(navigation?.aborted)cancel();else navigation?.addEventListener('abort',cancel,{once:true});}
 const timer=controller?setTimeout(()=>{timedOut=true;controller.abort();},20000):null;
 try{
  const r=await fetch('/api/'+path,{method,headers:{'Content-Type':'application/json','X-Jiayin-Request':'1'},body:body===undefined?undefined:JSON.stringify(body),signal:controller?.signal});
  let v;try{v=await r.json();}catch(e){if(e.name==='AbortError')throw e;throw Error('服务器返回了无法读取的响应');}
  if(!r.ok){if(r.status===401)login();throw Error(typeof v.detail==='string'?v.detail:'提交内容有误，请检查字段');}
  return v;
 }catch(e){if(timedOut)throw Error('加载超时，请重试');throw e;}
 finally{clearTimeout(timer);navigation?.removeEventListener('abort',cancel);}
}
function field(label,input,help){return el('label',{class:'field'},el('span',{},label),input,help?el('small',{},help):null);}
function dialog(title,body,footer=[]){const d=$('#drawer');d.replaceChildren(el('div',{class:'dialoghead'},el('h2',{id:'dialog-title'},title),button('关闭',()=>d.close())),body,el('div',{class:'dialogfoot'},footer));if(!d.open)d.showModal();return d;}
function login(){state.authRequired=true;const input=el('input',{type:'password',autocomplete:'current-password',required:true,'aria-label':'管理员密码'});const form=el('form',{class:'login',onsubmit:e=>{e.preventDefault();act(async()=>{await api('login','POST',{password:input.value});await render();});}},el('div',{class:'brand'},'家音'),el('h1',{},'整理每一份喜欢'),text('登录你的 NAS 曲库管理后台。首次启动使用部署时设置的管理员密码。'),field('管理员密码',input),el('button',{class:'primary',type:'submit'},'登录'));$('#app').replaceChildren(form);input.focus();}
function shell(title,subtitle,content,top=[]){const nav=[['overview','曲库体检'],['health','曲库健康检查'],['studio','整理工作台'],['library','歌曲与专辑'],['artists','歌手关系'],['corrections','资料纠正与审核'],['members','成员与权限'],['sources','资料来源'],['advice','AI 建议'],['directory','分类与目录'],['jobs','任务与回退'],['settings','连接与 AI 设置']];$('#app').replaceChildren(el('div',{class:'shell'},el('aside',{class:'sidebar'},el('div',{class:'brand'},'家音'),el('div',{class:'subbrand'},'音乐在家，井然有序'),nav.map(([id,label])=>el('button',{class:state.page===id?'active':'',onclick:()=>go(id)},label)),el('div',{class:'foot'},'先预览，再应用。',el('br'),'每次修正都有来处。',button('退出管理',async()=>{await api('logout','POST',{});login();}))),el('main',{},el('header',{class:'pagehead'},el('div',{},el('p',{class:'eyebrow'},'家音 / LIBRARY MANAGER'),el('h1',{},title),text(subtitle)),actions(top)),content)));}
async function go(page){state.page=page;await act(render);}
function navigationGuard(){const revision=state.renderRevision;return()=>revision===state.renderRevision;}
async function render({background=false}={}){
 state.renderController?.abort();
 state.renderController=new AbortController();
 const revision=state.renderRevision=(state.renderRevision||0)+1;
 state.renderPending=revision;state.authRequired=false;
 const page=state.page;
 const title=({overview:'曲库体检',health:'曲库健康检查',studio:'整理工作台',library:'歌曲与专辑',artists:'歌手关系',corrections:'资料纠正与审核',members:'成员与权限',sources:'资料来源',advice:'AI 建议',directory:'分类与目录',jobs:'任务与回退',settings:'连接与 AI 设置'})[page];
 if(!background)shell(title,'正在加载…',el('section',{class:'panel','aria-busy':'true'},text('正在读取页面内容，请稍候。')));
 try{
  if(page==='studio')return await studio({api,el,text,button,actions,dialog,shell,go,names,trackTable,state,current:navigationGuard(),notice,edit,analyzeSelected});
  if(page==='health')return await healthPage(navigationGuard());
  if(page==='overview'){
   const force=state.forceSummary;state.forceSummary=false;
   const summary=await api(force?'summary?refresh=true':'summary');
   if(revision!==state.renderRevision)return;
   state.summary=summary;return overview();
  }
  if(page==='corrections')return await correctionsPage(background);
  if(page==='members')return await membersPage();
  if(page==='sources')return await sourcesPage();
  if(['library','artists','directory'].includes(page))return await library();
  if(page==='advice')return await advice();
  if(page==='jobs')return await jobs();
  return await settings();
 }catch(e){
  if(!background&&e.name!=='AbortError'&&revision===state.renderRevision&&!state.authRequired)
   shell(title,'暂时无法加载',el('section',{class:'panel'},text(e.message),button('重试',()=>render())));
  throw e;
 }finally{if(revision===state.renderRevision)state.renderPending=null;}
}
function overview(){const s=state.summary;const stats=el('div',{class:'stats'},[['歌曲',s.tracks],['专辑版本',s.albums],['歌手署名',s.artists],['待确认修改',s.drafts]].map(([label,value])=>el('div',{class:'stat'},el('span',{class:'muted'},label),el('strong',{},value))));const issues=Object.entries(s.issues||{});shell('曲库体检','先找出问题，再决定怎样修正。体检只读取音乐文件。',el('div',{},stats,el('div',{class:'split'},el('section',{class:'panel'},el('h2',{},'需要留意'),issues.length?issues.map(([kind,count])=>el('div',{class:'issue'},el('span',{},issueNames[kind]||kind),button(count,()=>{state.issue=kind;state.offset=0;return go('library');}))):el('div',{class:'empty'},s.tracks?'暂未发现这些类型的异常。':'还没有曲库索引，先运行一次只读体检。')),el('section',{class:'panel'},el('h2',{},'一次整理，三个步骤'),el('ol',{class:'steps'},['体检并选择要处理的歌曲','人工编辑或让 AI 提出建议','检查对照、应用并核对服务器'].map(x=>el('li',{},x))),text('合唱与不同发行版本会保留关系，不会按同名自动合并或删除。'),button('查看整理任务',()=>go('jobs')))),s.scan?.errors?.length?el('section',{class:'panel'},el('h2',{},'读取失败的文件'),s.scan.errors.map(e=>text(e.path+' · '+e.error))):null),[button('进入整理工作台',()=>go('studio'),true),button('刷新统计',()=>{state.forceSummary=true;return render();}),button('只读体检',async()=>{await api('scan','POST',{});notice('体检已开始，可在任务页查看进度');await go('jobs');},true)]);}
async function library(){const revision=state.renderRevision;const result=await api('tracks?'+new URLSearchParams({q:state.q,issue:state.issue,offset:state.offset,limit:50}));if(revision!==state.renderRevision)return;state.tracks=result.items;state.filterIds=result.ids;let groupPanel=null;if(state.page==='artists'||state.page==='library'&&state.libraryView==='albums')groupPanel=await groupBrowser(state.page==='artists'?'artists':'albums');if(state.page==='directory')groupPanel=el('section',{class:'panel'},el('h2',{},'分类与目录分开整理'),text('语种、整理地区、曲风分别编辑。迁移目录前，先完成标签修改和服务器身份核对；实体目录不按地区反复搬动。'),actions(button('批量设置分类',()=>editSelected(['language','region','genres'])),button('生成目录迁移预览',async()=>{requireSelected();const c=await api('changes/move','POST',{ids:[...state.selected]});notice('已生成 '+c.length+' 项目录草稿');await go('advice');})));
const search=el('input',{type:'search',value:state.q,placeholder:'搜索歌曲、歌手、专辑或路径','aria-label':'搜索曲库',oninput:e=>{state.q=e.target.value;state.groupOffset=0;clearTimeout(state.searchTimer);state.searchTimer=setTimeout(()=>act(refreshTable),220);}});const select=el('select',{'aria-label':'问题类型',onchange:e=>{state.issue=e.target.value;state.offset=0;act(render);}},el('option',{value:''},'所有问题类型'),Object.entries(issueNames).map(([v,label])=>el('option',{value:v},label)));select.value=state.issue;
const content=el('div',{},state.page==='library'?actions(button('歌曲列表',()=>{state.libraryView='songs';return render();}),button('专辑版本',()=>{state.libraryView='albums';state.groupOffset=0;return render();})):null,el('div',{class:'toolbar'},search,select),groupPanel,el('div',{class:'selection'},el('span',{'data-selection-count':'true'},'已选 '+state.selected.size+' 首 / 筛选结果 '+result.total+' 首'),actions(button('选择全部筛选结果',()=>{result.ids.forEach(i=>state.selected.add(i));return render();}),button('清空选择',()=>{state.selected.clear();return render();}))),el('div',{class:'toolbar'},button('批量编辑',()=>editSelected()),button('AI 分析所选',analyzeSelected),button('生成目录预览',async()=>{requireSelected();const c=await api('changes/move','POST',{ids:[...state.selected]});notice('已生成 '+c.length+' 项迁移草稿');await go('advice');})),trackTable(result.items),el('div',{class:'pagination'},button('上一页',()=>{state.offset=Math.max(0,state.offset-50);return render();}),el('span',{},`${Math.min(state.offset+1,result.total)}–${Math.min(state.offset+50,result.total)} / ${result.total}`),button('下一页',()=>{if(state.offset+50<result.total)state.offset+=50;return render();})));
if(revision!==state.renderRevision)return;shell(state.page==='artists'?'歌手关系':state.page==='directory'?'分类与目录':'歌曲与专辑','保留原始信息，逐批修正。勾选歌曲后进行批量操作。',content,[button('只读体检',async()=>{await api('scan','POST',{});await go('jobs');})]);}
async function refreshTable(){state.offset=0;const focused=document.activeElement;const pos=focused?.selectionStart;await render();const search=$('input[type=search]');search?.focus();if(pos!==null&&pos!==undefined)search?.setSelectionRange(pos,pos);}
async function allTracks(){const out=[];let offset=0;while(true){const r=await api('tracks?limit=100&offset='+offset);out.push(...r.items);if(out.length>=r.total)break;offset+=100;}return out;}
function trackTable(rows){
 const head=el('thead',{},el('tr',{},['选择','歌曲 / 文件','歌手 / 专辑歌手','专辑 / 版本','分类','操作'].map(s=>el('th',{},s))));
 const body=el('tbody',{},rows.map(t=>{
  const select=el('input',{type:'checkbox',checked:state.selected.has(t.id),'aria-label':'选择 '+(t.metadata.title||t.path),onchange:e=>{if(e.target.checked)state.selected.add(t.id);else state.selected.delete(t.id);const label=document.querySelector('[data-selection-count]');if(label)label.textContent='已选 '+state.selected.size+' 首 / 筛选结果 '+state.filterIds.length+' 首';}});
  return el('tr',{},el('td',{},select),
   el('td',{},el('strong',{},t.metadata.title||'未命名'),el('small',{},t.path),t.locks.length?badge('人工锁定 '+t.locks.length+' 项'):null),
   el('td',{},t.metadata.artists.join(' / ')||'未知',el('small',{},'专辑歌手：'+(t.metadata.album_artists.join(' / ')||'未填写'))),
   el('td',{},t.metadata.album||'未填写',el('small',{},[t.metadata.date,t.metadata.album_version].filter(Boolean).join(' · '))),
   el('td',{},t.metadata.genres.join(' / ')||'缺少曲风',el('small',{},[t.metadata.language,t.metadata.region].filter(Boolean).join(' · ')||'语种 / 地区未填写')),
   el('td',{},actions(t.inspection?.read_only?badge('只读格式'):button('编辑',()=>edit([t])),button('歌词',()=>lyric(t)),button('QQ / 网易云',()=>sourceCorrection(t)),button('资料',()=>evidence(t)),button('身份',()=>binding(t)),button('复查',()=>recheckFile(t.path,navigationGuard())))))
 }));
 return el('div',{class:'tablebox'},el('table',{},head,body),rows.length?null:el('div',{class:'empty'},'没有符合条件的歌曲。'));
}
function requireSelected(max=1000){if(!state.selected.size)throw Error('请先选择歌曲');if(state.selected.size>max)throw Error('选择数量超出本次操作上限：'+max);}
async function editSelected(fields){requireSelected();const tracks=await api('tracks/selection','POST',{ids:[...state.selected]});edit(tracks,fields);}
function edit(rows,fields=Object.keys(names).filter(k=>!['lyrics','path'].includes(k))){const values={},inputs={};const body=el('div',{},text(`共 ${rows.length} 首。只修改勾选的字段；多位歌手和曲风每行填写一项。`));for(const key of fields){const same=rows.every(r=>JSON.stringify(r.metadata[key])===JSON.stringify(rows[0].metadata[key]));const value=same?rows[0].metadata[key]:'';const check=el('input',{type:'checkbox','aria-label':'修改 '+names[key]});let input;if(key==='compilation')input=el('input',{type:'checkbox',checked:value===true});else if(['artists','album_artists','artist_ids','album_artist_ids','genres'].includes(key))input=el('textarea',{rows:2,'aria-label':names[key]},Array.isArray(value)?value.join('\n'):'');else input=el('input',{value:value||'',placeholder:same?'':'各曲目值不同，勾选后统一替换','aria-label':names[key]});input.addEventListener('input',()=>check.checked=true);inputs[key]={check,input};body.append(el('div',{class:'editorrow'},el('label',{},check,' '+names[key]),input));}const lock=el('input',{type:'checkbox',checked:true});body.append(el('label',{class:'checkfield'},lock,'保存后锁定这些字段，AI 不再覆盖'));if(rows.length===1)body.append(button('解除此曲目全部人工锁定',async()=>{await api('tracks/'+rows[0].id+'/unlock','POST',{});notice('已解除锁定');}));dialog('编辑元数据 · '+rows.length+' 首',body,[button('生成修改预览',async()=>{for(const[k,{check,input}]of Object.entries(inputs))if(check.checked)values[k]=k==='compilation'?input.checked:['artists','album_artists','artist_ids','album_artist_ids','genres'].includes(k)?input.value.split('\n').map(v=>v.trim()).filter(Boolean):input.value.trim();const c=await api('changes/tags','POST',{ids:rows.map(r=>r.id),values,lock:lock.checked});$('#drawer').close();notice('已生成 '+c.length+' 项修改，尚未写入文件');await go('advice');},true)]);}
async function evidence(track){const content=el('div',{},text('检索只发送歌名与署名。不同专辑候选可能都正确，请核对时长、版本和实际文件来源。'));const show=values=>{content.replaceChildren(text('候选资料只作为核对依据。'),...values.map(c=>el('section',{class:'panel'},el('h3',{},c.values.title+' · '+(c.values.album||'未指定发行')),text(c.values.artists.join(' / ')+' · '+c.duration+' 秒'),el('a',{href:c.url,target:'_blank',rel:'noreferrer'},'查看 MusicBrainz 来源'),el('pre',{},JSON.stringify(c.values,null,2)),button('以此候选生成草稿',async()=>{await api('changes/tags','POST',{ids:[track.id],values:c.values,lock:true});$('#drawer').close();await go('advice');}))));};show(await api('evidence/'+track.id));dialog('候选资料 · '+track.metadata.title,content,[button('QQ / 网易云纠正',()=>sourceCorrection(track)),button('联网检索候选',async()=>show(await api('evidence/'+track.id+'/search','POST',{})),true)]);}
async function binding(track){const current=el('input',{value:track.server_id||'',placeholder:'服务器歌曲 ID','aria-label':'服务器歌曲 ID'});const box=el('div',{},text('实际路径与接口路径可能不同。请在服务器曲目列表中核对后绑定；不会仅按同名自动关联。'),field('歌曲 ID',current),button('加载服务器曲目供核对',async()=>{const songs=await api('navidrome/catalog');const input=el('input',{type:'search',placeholder:'筛选服务器歌曲','aria-label':'筛选服务器歌曲'});const results=el('div',{});const show=()=>results.replaceChildren(...songs.filter(s=>(s.title+' '+s.artist+' '+s.album+' '+s.path).includes(input.value)).slice(0,30).map(s=>el('div',{class:'issue'},el('span',{},s.title+' · '+s.artist+' · '+s.album+' · '+s.duration+'s',el('small',{class:'path'},s.path)),button('选择',()=>{current.value=s.id;}))));input.addEventListener('input',show);box.append(input,results);show();}));dialog('核对服务器身份',box,[button('确认绑定',async()=>{await api('navidrome/bind','POST',{file_id:track.id,server_id:current.value});$('#drawer').close();notice('已保存身份绑定；仍需执行扫描核对');await render();},true)]);}
async function analyzeSelected(album_candidate=""){requireSelected(10000);const config=await api('ai/config');if(state.selected.size>100&&!config.full_library_enabled)throw Error('先完成 50–100 首样本，再在设置中开启全库分批分析');const input=el('textarea',{rows:3,'aria-label':'AI 整理要求'},'检查专辑归属、合唱署名和分类，依据候选资料提出修正建议。');dialog('AI 分析 · '+state.selected.size+' 首',el('div',{},text('发送必要的歌曲信息与检索候选，不发送音乐、NAS 路径、账号或歌词正文。结果只生成草稿。'),field('本批整理要求',input,'请勿在要求里填写私人地址、账号或密钥。')),[button('开始分析',async()=>{await api('ai/analyze','POST',{ids:[...state.selected],instruction:input.value,album_candidate});$('#drawer').close();notice('AI 分析已开始，可在任务页查看');await go('jobs');},true)]);}
function diff(change){return el('div',{class:'diff'},el('div',{},el('label',{},'原值'),Object.entries(change.before).map(([k,v])=>`${names[k]||k}：${Array.isArray(v)?v.join(' / '):v}`).join('\n')),el('div',{class:'after'},el('label',{},'建议值'),Object.entries(change.values).map(([k,v])=>`${names[k]||k}：${Array.isArray(v)?v.join(' / '):v}`).join('\n')));}
async function advice(){const current=navigationGuard();const [changes,suggestions]=await Promise.all([api('changes?drafts=true'),api('suggestions')]);if(!current())return;const drafts=changes.filter(c=>c.status==='draft'&&!c.correction_id);for(const id of [...state.changes])if(!drafts.some(c=>c.id===id))state.changes.delete(id);const content=el('div',{},el('div',{class:'selection'},el('span',{},drafts.length+' 项待确认修改'),actions(button('选择全部草稿',()=>{drafts.forEach(c=>state.changes.add(c.id));return render();}),button('清空',()=>{state.changes.clear();return render();}),button('应用选中修改',applySelected,true))),el('section',{class:'panel'},drafts.length?drafts.map(c=>el('article',{class:'change'},actions(el('input',{type:'checkbox',checked:state.changes.has(c.id),'aria-label':'选择修改 '+c.path,onchange:e=>e.target.checked?state.changes.add(c.id):state.changes.delete(c.id)}),el('strong',{},c.kind==='move'?'目录迁移':c.kind==='lyrics'?'歌词修复':'标签修正'),badge(c.source==='ai'?'有来源支持':c.source==='album'?'专辑匹配':c.source)),text(c.path,'path'),diff(c),c.evidence.length?text('依据：'+c.evidence.join('；')):null,button('拒绝此项',async()=>{await api('changes/'+c.id+'/reject','POST',{});await render();}))):el('div',{class:'empty'},'还没有修改草稿。选择歌曲后手动编辑，或让 AI 分析。')),suggestions.length?el('section',{class:'panel'},el('h2',{},'AI 判断与待核实项'),suggestions.slice(-100).reverse().map(s=>el('article',{class:'change'},badge(s.status,s.status!=='supported'),text(s.reason),text('依据：'+(s.evidence.join('；')||'不足，未生成可应用修改'))))):null);shell('每次修正，都看得清楚','选中后应用。AI 建议与人工编辑使用同一套备份和回退流程。',content);}
async function applySelected(){if(!state.changes.size)throw Error('请勾选要应用的草稿');const c=await api('changes?drafts=true');const chosen=c.filter(v=>state.changes.has(v.id));dialog('应用 '+chosen.length+' 项修改',el('div',{},text('将为选中的文件建立恢复副本，验证音频内容后写入。完成后还需要扫描核对服务器。'),el('ul',{},chosen.map(v=>el('li',{class:'path'},v.path))),text('标签与目录迁移必须分别提交。')),[button('确认应用',async()=>{await api('studio/tasks/prepare','POST',{ids:chosen.map(v=>v.id)});state.changes.clear();$('#drawer').close();await go('jobs');},true)]);}
async function jobs(){const current=navigationGuard();const [tasks,jobs,changes]=await Promise.all([api('tasks'),api('jobs?summary=true'),api('changes?summary=true')]);if(!current())return;const content=el('div',{},el('section',{class:'panel'},el('h2',{},'服务器扫描与核对'),text('标签写入完成后，先启动 Navidrome 扫描，再核对歌曲 ID 和字段。核对通过后才能迁移目录。'),actions(button('启动服务器扫描',async()=>{await api('navidrome/scan','POST',{});notice('扫描请求已提交');}),button('核对全部歌曲',async()=>{const results=await api('navidrome/verify','POST',{});showVerification(results);}),el('a',{href:'/api/backup'},'下载恢复备份（不含密钥）'))),tasks.length?el('section',{class:'panel'},el('h2',{},'体检与 AI 分析'),tasks.slice().reverse().map(t=>el('article',{class:'change'},actions(el('strong',{},({ai:'AI 样本分析',fingerprint:'音频指纹',prepare:'备份与执行'})[t.kind]||'只读体检'),badge(t.status,t.status==='failed')),t.kind==='fingerprint'&&['failed','paused'].includes(t.status)?button('继续指纹计算',async()=>{await api('studio/resume/'+t.id,'POST',{});await render();}):null,t.kind==='fingerprint'&&t.status==='running'?button('暂停',()=>api('studio/pause/'+t.id,'POST',{})):null,t.progress?text(t.progress):null,t.error?text(t.error):null,t.kind==='ai'&&['paused','failed'].includes(t.status)?button('继续分析',async()=>{await api('tasks/'+t.id+'/resume','POST',{});await render();}):null,t.result?el('pre',{},JSON.stringify(t.result,null,2)):null,t.status==='running'&&t.kind==='ai'?button('暂停后续分析',async()=>{await api('tasks/'+t.id+'/pause','POST',{});notice('将在当前请求结束后暂停');}):null))):null,el('section',{class:'panel'},el('h2',{},'文件修改任务'),jobs.length?jobs.slice().reverse().map(j=>el('article',{class:'change'},actions(el('strong',{},(j.undo?'回退':'应用')+' · '+j.ids.length+' 项'),badge(j.status,j.status==='failed')),text(Object.values(j.results).filter(v=>v.ok).length+' 项已完成'),Object.entries(j.results).filter(([,r])=>!r.ok).map(([id,r])=>text(id.slice(0,8)+' · '+r.error)),j.stage?text(j.stage):null,(j.verification||[]).filter(r=>!r.ok).map(r=>text(r.detail)),j.correction_id?button('查看纠正申请',()=>go('corrections')):null,actions(!j.correction_id&&['paused','failed'].includes(j.status)?button('继续 / 重试',async()=>{await api('jobs/'+j.id+'/resume','POST',{});await render();},true):null,['running','waiting_playback','queued'].includes(j.status)?button('全部暂停',async()=>{await api('jobs/'+j.id+'/pause','POST',{});await render();}):null,['awaiting_scan','verified'].includes(j.status)?button('仅重新核对',async()=>{showVerification(await api('navidrome/verify?job_id='+j.id,'POST',{}));}):null,!j.undo&&['awaiting_scan','verified','failed','paused'].includes(j.status)?button('回退已完成项',async()=>{const ids=j.ids.slice().reverse().filter(id=>changes.some(c=>c.id===id&&c.can_undo));if(!ids.length)throw Error('此批尚无已完成项');dialog('回退此批已完成修改',text('将检查文件是否有后续变化。有冲突的项会停止，不覆盖后来的编辑。'),[button('确认回退',async()=>{const undo=await api('jobs/undo','POST',{ids});await api('jobs/'+undo.id+'/resume','POST',{});$('#drawer').close();await render();},true)]);}):null))):el('div',{class:'empty'},'还没有文件修改任务。')));const legacy=changes.filter(c=>c.status==='legacy_review');
if(legacy.length)content.append(el('section',{class:'panel'},el('h2',{},'历史草稿待核对 · '+legacy.length),text('未找到可靠申请归属，已设为只读。请核对后从歌曲页面重新预览。'),el('details',{},el('summary',{},'查看路径'),legacy.map(c=>text(c.path,'path')))));
const unused=changes.filter(c=>!c.correction_id&&c.status==='queued'&&!c.can_undo);if(unused.length)content.append(el('section',{class:'panel'},el('h2',{},'尚未写入的排队项'),text('先暂停文件任务，再放弃失效草稿以重新编辑。'),unused.map(c=>el('div',{class:'issue'},text(c.path,'path'),button('放弃此未写入项',async()=>{await api('changes/'+c.id+'/reject','POST',{});await render();})))));shell('进度有记录，修改可回退','暂停会在当前文件完成后生效；应用重启后，未完成文件任务保持暂停。',content,[button('刷新状态',render),button('查看修改预览',()=>go('advice'))]);}
function showVerification(results){dialog('服务器核对结果',el('div',{},text('通过 '+results.filter(r=>r.ok).length+' / '+results.length+' 项'),results.map(r=>el('div',{class:'issue'},el('span',{},r.file_id.slice(0,8)+' · '+r.detail),badge(r.ok?'已核对':'待处理',!r.ok)))),[button('返回',async()=>{$('#drawer').close();await render();})]);}
async function lyric(track){const value=await api('lyrics/'+track.id);const editor=el('textarea',{rows:10,'aria-label':'歌词正文'},value.text);const audio=el('audio',{controls:true,preload:'none',src:'/api/audio/'+track.id});const lines=el('div',{class:'lyric-lines'});let revision=0,timer;
function preview(){
 const id=++revision;clearTimeout(timer);
 timer=setTimeout(async()=>{
  try {
   const parsed=await api('lyrics/inspect/content','POST',{text:editor.value});
   if(id!==revision)return;
   const nodes=parsed.cues.map(([ms,v])=>el('button',{onclick:()=>audio.currentTime=Math.max(0,ms/1000)},v||'…'));
   lines.replaceChildren(...(parsed.errors.length?[text('请检查时间轴，第 '+parsed.errors.join('、')+' 行','warn')]:[]),...nodes);
   audio.ontimeupdate=()=>{const t=parsed.cues.findLast(x=>x[0]<=audio.currentTime*1000)?.[0];nodes.forEach((node,i)=>node.classList.toggle('current',parsed.cues[i][0]===t));};
  } catch(e){if(id===revision)lines.replaceChildren(text(e.message));}
 },220);
}
editor.addEventListener('input',preview);preview();const candidates=el('div',{});const body=el('div',{},text('原文件在应用前不会改变。点击时间轴预览行可以试听对应位置；非中文原文和已有翻译文件会分别保留。'),audio,lines,field('原文歌词',editor),button('AI 比较原词与候选（会发送歌词）',async()=>{const result=await api('lyrics/'+track.id+'/analyze','POST',{});notice('已生成 '+result.drafts.length+' 项歌词建议');$('#drawer').close();await go('advice');}),actions(value.candidates.map(c=>button('预览 '+c.encoding,()=>{editor.value=c.text;preview();})),button('联网匹配歌词',async()=>{const result=await api('lyrics/'+track.id+'/search','POST',{});candidates.replaceChildren(...result.map(c=>el('section',{class:'panel'},el('h3',{},c.title+' · '+c.artist),text(c.album+' · '+c.duration+' 秒'),badge(c.duration_match?'时长相符':'时长不符',!c.duration_match),el('pre',{},c.text.slice(0,800)),button('使用此候选预览',()=>{editor.value=c.text;editor.dataset.source='LRCLIB:'+c.id;preview();}))));})),candidates,(value.variants||[]).map(x=>text(x.role+' · '+x.name)));dialog('歌词 · '+track.metadata.title,body,[button('生成歌词修复草稿',async()=>{await api('lyrics/'+track.id,'POST',{text:editor.value,source:editor.dataset.source||'人工修正'});$('#drawer').close();await go('advice');},true)]);}
async function settings(){const current=navigationGuard();const [config,remote]=await Promise.all([api('ai/config'),api('navidrome')]);if(!current())return;const inputs={};const add=(key,type='text')=>inputs[key]=el('input',{type,value:config[key]??'',...(type==='number'?{min:0}:{}),'aria-label':key});const clientServer=el('input',{value:remote.config.client_server||'',placeholder:'与手机配置一致的音乐服务器地址'});const serverUrl=el('input',{value:remote.config.url||'',placeholder:'http://navidrome:4533'}),user=el('input',{value:remote.config.username||''}),password=el('input',{type:'password',autocomplete:'off'});const aiKey=el('input',{type:'password',autocomplete:'off',placeholder:config.key_saved?'已加密保存，留空保持':'填写你自己的 API 密钥'});const outputFormat=el('select',{'aria-label':'结构化输出模式'},el('option',{value:'json_schema'},'JSON Schema'),el('option',{value:'json_object'},'JSON 对象'));outputFormat.value=config.output_format;const allowLyrics=el('input',{type:'checkbox',checked:config.allow_lyrics});const fullLibrary=el('input',{type:'checkbox',checked:config.full_library_enabled});const usage=config.usage;const content=el('div',{},el('section',{class:'panel'},el('h2',{},'音乐服务器'),text('此实例管理一个 Navidrome 音乐服务器；家庭成员在“成员与权限”中独立授权。此处是后台扫描与核对的服务账户。'),el('div',{class:'fields'},field('Navidrome 连接地址',serverUrl),field('手机使用的音乐服务器地址',clientServer,'留空使用连接地址；内外网地址不同可在这里显式绑定。'),field('用户名',user),field('密码',password)),actions(button('测试并保存连接',async()=>{const result=await api('navidrome/connect','POST',{url:serverUrl.value,client_server:clientServer.value,username:user.value,password:password.value});password.value='';notice(`服务器已连接，关联 ${result.mapped} 首；待核对 ${result.unmapped} 首`);await render();},true),button('重新记录服务器基线',async()=>{const r=await api('navidrome/capture','POST',{});notice('已关联 '+r.mapped+' 首');}),button('生成家音只读连接码',async()=>{const v=await api('client/token','POST',{});dialog('家音只读连接码',el('div',{},text('在家音设置中填写此后台地址与连接码。仅此次显示，重新生成后旧码失效。'),el('textarea',{rows:3,readonly:true,'aria-label':'只读连接码'},v.token)),[button('关闭',()=>$('#drawer').close())]);}))),el('section',{class:'panel'},el('h2',{},'云端 AI'),text('使用支持 chat/completions 与结构化 JSON 输出的服务。可选择 JSON Schema 或 JSON 对象模式；不支持的配置会明确报错。'),el('div',{class:'fields'},field('API 基础地址',add('endpoint'),'例如 https://api.example.com/v1；请求到该地址的 /chat/completions。'),field('模型名称',add('model')),field('结构化输出模式',outputFormat,'按服务文档选择。两种模式都经过相同证据检查，不会直接执行模型返回内容。'),field('API 密钥',aiKey),field('累计调用上限',add('call_limit','number')),field('累计 token 预算',add('token_limit','number'),'请求前保守预留；超时也保留预算，避免重复请求超支。'),field('单次输出 token 上限',add('max_output_tokens','number')),field('输入单价 / 百万 token（可选）',add('input_price','number')),field('输出单价 / 百万 token（可选）',add('output_price','number'))),el('label',{class:'checkfield'},allowLyrics,'允许在歌词页主动分析时发送原词与候选歌词'),el('label',{class:'checkfield'},fullLibrary,'已核对样本，开启全库分批分析'),el('div',{class:'warning'},'默认只发送元数据和候选资料。歌词分析需单独开启并在歌词页主动操作；音乐文件、NAS 地址、真实路径和登录信息不发送。修改仍需在预览页确认。'),text(`累计调用 ${usage.calls} 次 · 已预留 ${usage.reserved_tokens} token · 服务报告输入 ${usage.input_tokens} / 输出 ${usage.output_tokens}${config.estimated_cost===null?' · 未配置价格，不估算金额':' · 估算金额 '+config.estimated_cost.toFixed(4)+'（与填写单价同币种）'}`),config.sample?text(`最近样本：${config.sample.count} 首，${config.sample.seconds} 秒，${config.sample.drafts} 项草稿。请检查正确率后再扩大范围。`):text('先选取 50–100 首覆盖典型问题的歌曲进行样本分析。'),actions(button('保存 AI 设置',async()=>{const body={};for(const[k,input]of Object.entries(inputs))body[k]=input.type==='number'?(input.value===''?null:Number(input.value)):input.value.trim();body.output_format=outputFormat.value;body.allow_lyrics=allowLyrics.checked;body.full_library_enabled=fullLibrary.checked;if(aiKey.value)body.key=aiKey.value;await api('ai/config','PUT',body);aiKey.value='';notice('AI 设置已保存');await render();},true),button('测试 AI 连接',async()=>{await api('ai/test','POST',{});notice('结构化响应与连接测试通过；本次计入预算');}))),el('section',{class:'panel'},el('h2',{},'运行环境与备份'),remote.version?text([remote.version,remote.architecture,'兼容家音 preview.22','数据盘可用 '+remote.free_gib+' GiB',remote.db_ready?'数据库备份挂载可用':'未检测到数据库备份挂载',remote.music_writable?'音乐目录可写':'音乐目录只读',remote.fingerprint?'支持音频指纹':'缺少 Chromaprint，音频指纹已停用'].join(' · ')):null,text('恢复备份包含修改记录及原文件副本，不包含 API 密钥和登录凭据。管理员密码在首次部署时设置；更换密码使用命令行工具。建议仅在家庭局域网访问。'),el('a',{href:'/api/backup'},'下载恢复备份')));shell('连接与你的整理偏好','密钥由后台加密保存，浏览器只显示保存状态。',content);}
setInterval(()=>{if(['jobs','corrections'].includes(state.page)&&state.renderPending==null&&!state.actionPending&&document.activeElement?.tagName!=='INPUT'&&!document.hidden&&!$('#drawer').open)act(()=>render({background:true}));},5000);
initCorrections({api,el,text,field,actions,button,shell,badge,dialog,notice,diff,names,go,navigationGuard});
act(async()=>{try{await render();}catch{login();}});

async function groupBrowser(kind){
 const result=await api('groups?'+new URLSearchParams({kind,q:state.q,offset:state.groupOffset}));
 const cards=result.items.map(g=>el('button',{onclick:()=>act(async()=>{
  if(g.ids.length>1000)throw Error('本组超过 1000 首，请先按歌曲筛选分批编辑');
  const rows=await api('tracks/selection','POST',{ids:g.ids});
  dialog(g.name,el('div',{},text([g.date,g.version,g.album_artists.join(' / ')].filter(Boolean).join(' · ')),trackTable(rows)),[button('选择本组并编辑',()=>{state.selected=new Set(g.ids);$('#drawer').close();return editSelected();},true)]);
 })},el('strong',{},g.name),el('small',{},g.ids.length+' 首 · '+[g.date,g.version,kind==='albums'?g.album_artists.join(' / '):'演唱者关系'].filter(Boolean).join(' · '))));
 return el('section',{class:'panel'},el('h2',{},kind==='artists'?'演唱者与参与作品':'按发行版本查看专辑'),text(kind==='artists'?'明确的多值署名分别列出；不会按符号强行拆分乐队名。':'同名不同发行、原专辑与精选集分别保留。进入专辑可统一修正署名、日期和曲序。'),el('div',{class:'groupgrid'},cards),el('div',{class:'pagination'},button('上一组',()=>{state.groupOffset=Math.max(0,state.groupOffset-100);return render();}),text((state.groupOffset+1)+'–'+Math.min(state.groupOffset+100,result.total)+' / '+result.total),button('下一组',()=>{if(state.groupOffset+100<result.total)state.groupOffset+=100;return render();})));
}


async function recheckFile(path, current) {
 const result = await api('library-health/recheck','POST',{path});
 if (!current()) return;
 notice(({audio:'已更新此歌曲的本地索引',video:'已归入视频，保留原文件',error:'仍有读取异常，请查看曲库健康检查'})[result.status]);
 await render();
}

function exportHealthRows(rows, filename) {
 const cell=v=>{let s=String(v??'');if(/^[\s]*[=+@-]|^[\t\r\n]/.test(s))s="'"+s;return '"'+s.replaceAll('"','""')+'"';};
 const link=el('a',{download:filename});
 link.href=URL.createObjectURL(new Blob(['\ufeff',rows.map(row=>row.map(cell).join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'}));
 link.click();setTimeout(()=>URL.revokeObjectURL(link.href),10000);
}

async function audioHealth(current) {
 const view=el('section',{class:'panel','aria-live':'polite'},text('正在读取播放检查…'));
 let revision=0;
 const refresh=async()=>{
  const request=++revision;
  const data=await api('audio-health');
  if(!current()||request!==revision)return;
  const labels={compat:'需要转码',integrity:'校验异常',unknown:'未能核实',incident:'手机上报'};
  const states={idle:'尚未运行',running:'正在检查',paused:'已暂停',interrupted:'上次检查中断',completed:'检查完成',failed:'检查未完成'};
  const drawStatus=t=>[states[t.state],t.total?String(t.done)+' / '+t.total:'',t.at?new Date(t.at*1000).toLocaleString():''].filter(Boolean).join(' · ');
  const status=text(drawStatus(data.task));
  const running=data.task.state==='running';
  const launch=async(path)=>{await api(path,'POST',{});if(current())await refresh();};
  const filters=actions(),list=el('div',{}),tabs=[];
  let selected='all',limit=50;
  function draw(){
   const items=data.issues.filter(i=>selected==='all'||i.kind===selected);
   for(const [k,b] of tabs)b.setAttribute('aria-pressed',String(selected===k));
   list.replaceChildren();
   if(!items.length)list.append(text('此分类暂无记录。未校验的歌曲仍需检查。'));
   for(const item of items.slice(0,limit)){
    const when=item.at?' · '+new Date(item.at*1000).toLocaleString():'';
    const detail=el('div',{},badge(labels[item.kind],item.kind!=='compat'),
      el('strong',{class:'health-path'},item.path),text(item.detail+when));
    const id=encodeURIComponent(item.id);
    list.append(el('div',{class:'health-row'},detail,actions(
      running?null:button('校验音频',()=>launch('audio-health?file_id='+id)),
      item.kind==='incident'?button('标为已处理',()=>launch('audio-health/resolve?file_id='+id+'&revision='+item.revision)):null)));
   }
   if(items.length>limit)list.append(button('再显示 50 条',()=>{limit+=50;draw();}));
  }
  for(const [key,label] of Object.entries({all:'全部',...labels})){
   const b=button(label+' '+data.issues.filter(i=>key==='all'||i.kind===key).length,()=>{selected=key;limit=50;draw();});
   filters.append(b);tabs.push([key,b]);
  }
  draw();
  view.replaceChildren(el('h2',{},'播放与文件完整性'),status,
    text('当前索引已校验 '+data.checked+' / '+data.total+' 首。单线程只读解码，首次检查可能耗时较长。继续检查会复用未变化文件的结果。'),
    actions(running?button('当前文件完成后暂停',()=>launch('audio-health/pause')):
     button(data.checked?'继续检查':'开始检查',()=>launch('audio-health'),true),
     !running&&data.checked?button('全部重新校验',()=>launch('audio-health?force=true')):null,
     button('刷新结果',refresh),
     button('导出播放检查',()=>exportHealthRows([['类别','文件','说明','上报时间'],
       ...data.issues.map(i=>[labels[i.kind],i.path,i.detail,i.at?new Date(i.at*1000).toLocaleString():''])],
       '播放检查.csv'))),filters,list);
  if(running){
   const poll=async()=>{
    if(!current()||view.isConnected===false||!Array.from(view.children).includes(status))return;
    const task=await api('audio-health/status');
    if(!current()||!Array.from(view.children).includes(status))return;
    if(task.state!=='running')return refresh();
    status.textContent=drawStatus(task);
    setTimeout(()=>act(poll),3000);
   };
   setTimeout(()=>act(poll),3000);
  }
 };
 await refresh();
 return view;
}

async function healthPage(current) {
 let data, warning;
 try { data=await api('library-health'); }
 catch(e) {
  if(!current()||state.authRequired||e.name==='AbortError')return;
  warning='未能核对服务器索引 · '+e.message;
  data={issues:[],local:null,remote:null,matched:null};
 }
 if(!current())return;
 const audio=await audioHealth(current);
 if (!current()) return;
 const labels = {file:'读取与格式',index:'索引与绑定',remote:'仅服务器或未核实',video:'视频文件'};
 const issues = data.issues;
 const count = issues.filter(x=>x.kind!=='video').length;
 const summary = warning || (data.remote==null ? '尚未连接 Navidrome，仅显示本地检查结果'
  : data.physical ? '按实际路径、ID、大小和时长核对' : '未挂载数据库，仅按已绑定的 ID、大小和时长核对');
 const cards=el('div',{class:'stats'},[['后台歌曲',data.local],['Navidrome',data.remote],['已匹配',data.matched],['待核对',count]]
  .map(([title,n])=>el('div',{class:'stat'},el('span',{class:'muted'},title),el('strong',{},n??'—'))));
 const results=el('section',{class:'panel health-results','aria-live':'polite'});
 const filters=actions();
 let selected='all',limit=50;
 const tabs=[];
 function show() {
  const shown=issues.filter(x=>selected==='all'||x.kind===selected);
  for(const [kind,b] of tabs)b.setAttribute('aria-pressed',String(kind===selected));
  results.replaceChildren(el('h2',{},selected==='all'?'核对明细':labels[selected]));
  if(!shown.length)results.append(text(!data.scanned_at?'请先在曲库体检中运行一次只读体检。':'本次检查未发现此类问题。'));
  for(const item of shown.slice(0,limit)){
   const details=el('div',{},badge(labels[item.kind],item.kind!=='video'),el('strong',{class:'health-path'},item.path||'音乐目录'),text(item.detail));
   const b=item.retry?button('复查此文件',()=>recheckFile(item.path,current)):null;
   if(b)b.setAttribute('aria-label','复查此文件 '+item.path);
   results.append(el('div',{class:'health-row'},details,b));
  }
  if(shown.length>limit)results.append(button('再显示 50 条',()=>{limit+=50;show();}));
 }
 for(const [kind,label] of Object.entries({all:'全部',...labels})){
  const b=button(label+' '+issues.filter(x=>kind==='all'||x.kind===kind).length,()=>{selected=kind;limit=50;show();});
  tabs.push([kind,b]);filters.append(b);
 }
 show();
 function exportReport(){
  exportHealthRows([['类别','文件或歌曲','说明'],...issues.map(x=>[labels[x.kind],x.path,x.detail])],'曲库健康检查.csv');
 }
 const stamp=data.scanned_at?new Date(data.scanned_at*1000).toLocaleString():'尚未体检';
 shell('曲库健康检查',summary,el('div',{},cards,audio,
  el('section',{class:'panel'},text('上次体检　'+stamp+'。复查只更新本地记录，不修改音乐或自动绑定。更换文件名后请重新运行只读体检。'),filters),results),
  [button('导出报告',exportReport),button('重新检查',()=>render(),true)]);
}
