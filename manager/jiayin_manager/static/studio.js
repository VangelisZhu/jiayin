// The workbench creates reviewable drafts only. Applying them is a separate action.
const filters = {
  albums:'专辑', artists:'歌手', versions:'跨专辑同名', collision:'曲序冲突', collaboration:'多人署名待核',
  missing_album_artists:'缺专辑歌手', missing_track:'缺曲序', missing_date:'缺日期',
  missing_genres:'缺曲风', missing_language:'缺语种', missing_region:'缺地区',
  lyrics_missing:'缺外置原词', lyrics_broken:'歌词编码', lyrics_timeline:'时间轴异常',
  cover_missing:'缺内嵌封面', cover_small:'低分辨率', cover_mixed:'封面不一致',
  identical:'相同文件', pcm:'相同解码内容', fingerprint:'相同指纹候选', read_only:'只读格式'
};
const view={kind:'albums',offset:0,q:'',ignored:false};
export async function studio({api,el,text,button,actions,dialog,shell,go,names,trackTable,state,current,notice,edit,analyzeSelected}){
  const path='studio?'+new URLSearchParams(view);
  const data=await api(path);
  if(!current())return;
  const reload=async patch=>{Object.assign(view,{offset:0},patch);await go('studio');};
  const query=el('input',{type:'search',value:view.q,placeholder:'专辑或歌手名称','aria-label':'按名称筛选'});
  const bar=el('form',{class:'actions',onsubmit:e=>{e.preventDefault();query.nextElementSibling.click();}},
    query,button('搜索',()=>reload({q:query.value.trim()}),true),
    button(view.ignored?'返回待整理':'已忽略',()=>reload({ignored:!view.ignored})),
    button('共享整理记录',history),button('完整体检',async()=>{await api('scan?full=true','POST',{});await go('jobs');}));
  const chips=el('div',{class:'studio-chips'},Object.entries(filters).map(([kind,name])=>
    button(name+' '+(data.counts[kind]||0),()=>reload({kind,ignored:false}),view.kind===kind)));
  const cards=el('div',{class:'groupgrid'},data.items.map(g=>{
    const card=button('',()=>details(g));
    card.append(el('strong',{},g.name),el('small',{},[g.credit,g.date,g.version].filter(Boolean).join(' · ')),
      el('small',{},g.count+' 首'+(g.duration_conflict?' · 时长差异超过 3 秒':'')));
    return card;
  }));
  const pager=actions(view.offset?button('上一页',()=>reload({offset:view.offset-40})):null,
    text(data.total?'第 '+(view.offset+1)+'–'+Math.min(data.total,view.offset+40)+' 组，共 '+data.total+' 组':'暂无此类记录'),
    view.offset+40<data.total?button('下一页',()=>reload({offset:view.offset+40})):null);
  shell('整理工作台',data.tracks+' 个文件 · 数字按组统计 · '+data.version,
    el('section',{class:'panel'},bar,chips,el('h2',{},filters[view.kind]+(view.ignored?' · 已忽略':'')),
      text('跨专辑和指纹仅作核对线索。请选择完整专辑检索资料。封面与歌词检查针对内嵌正面图及同名 LRC。'),cards,pager));

  const labels={workId:'同一作品',sharedRecording:'同一录音',aliases:'检索别名',credits:'参与人员'};
  async function history(){
    const events=await api('studio/history');
    if(!current())return;
    dialog('共享整理记录',el('section',{},events.length?events.map(item=>
      el('article',{class:'change'},text([new Date(item.at*1000).toLocaleString(),labels[item.kind],Object.keys(item.before).length+' 首'].join(' · ')),
        text((item.titles||[]).join(' / ')),Array.isArray(item.value)?text(item.value.join(' / ')):null,
        item.undone?text('已撤销'):button('撤销此次共享',async()=>{
          await api('studio/undo/'+item.id,'POST',{});await history();
        }))) : text('还没有共享整理记录。')));
  }
  async function relations(g,rows){
    const chosen=rows.filter(r=>state.selected.has(r.id));
    if(!chosen.length)throw Error('请先在本组勾选歌曲');
    const mode=el('select',{'aria-label':'整理方式'},Object.entries(labels).map(([key,name])=>el('option',{value:key},name)));
    const input=el('textarea',{rows:3,placeholder:'别名或参与人员每行一条。作品及录音分组无需填写。'});
    dialog('共享资料 · '+chosen.length+' 首',el('section',{},
      text('仅在已连接家音的家庭账户共享，不修改文件。所选关系会替换该字段上次的设置。'),
      text('同一作品可包含不同演唱。同一录音仅在已听过并确认音频一致时选择。'),
      mode,input,chosen.map(r=>el('article',{class:'change'},r.metadata.title+' · '+r.metadata.album+' · '+r.duration+'s',text(r.path)))),
      [button('确认共享所选关系',async()=>{
        await api('studio/relations','POST',{group:g.id,ids:chosen.map(r=>r.id),kind:mode.value,names:input.value.split(String.fromCharCode(10)).filter(Boolean)});
        document.querySelector('#drawer').close();state.selected.clear();notice('已共享，可在记录中撤销');await reload({});
      },true)]);
  }

  async function details(g){
    const result=await api('studio/group/'+g.id);
    if(!current())return;
    const rows=result.items;state.selected.clear();
    const ids=rows.map(r=>r.id);
    const box=el('section',{},text('本组 '+rows.length+' 首 · 选择修改后仍需核对草稿'),
      result.collisions.length&&result.single_album?text(result.collisions.length+' 个碟号与曲序组合重复，请核对版本。'):null,
      text('本组操作范围由勾选确定。AI 分析及指纹计算默认处理本组全部歌曲。'),trackTable(rows));
    const close=()=>document.querySelector('#drawer').close();
    const tools=[button(view.ignored?'恢复提示':'忽略本组',async()=>{
      await api('studio/group/'+g.id+'/ignore?ignored='+!view.ignored,'POST',{});close();await reload({});
    })];
    if(view.kind==='albums')tools.push(button('按专辑匹配',()=>sources(g),true));
    if(ids.length<=1000){
      tools.push(button('整理勾选关系',()=>relations(g,rows)),
        button('编辑勾选歌曲',()=>{
          const chosen=rows.filter(r=>state.selected.has(r.id));
          if(!chosen.length)throw Error('请先勾选歌曲');
          return edit(chosen);
        }),button('AI 分析',()=>{state.selected=new Set(ids);close();return analyzeSelected();}),
        data.fingerprint_available===false ? text('当前 FFmpeg 不支持 Chromaprint，已停用指纹计算。') : button('计算本地指纹',async()=>{
          await api('studio/tasks/fingerprint','POST',{ids});close();await go('jobs');
        }));
    }
    dialog(g.name,box,tools);
  }

  async function sources(g){
    const q=el('input',{value:g.name+' '+g.credit,'aria-label':'检索专辑'});
    const results=el('div',{class:'groupgrid'});
    const find=async()=>{
      const response=await api('sources/search','POST',{query:q.value.trim(),kind:'album'});
      if(!current())return;
      results.replaceChildren(...response.items.map(c=>button(
        [c.source==='qq'?'QQ 音乐':'网易云',c.title,(c.values.album_artists||[]).join(' / ')].filter(Boolean).join(' · '),
        async()=>{
          const detail=await api('sources/'+c.id);
          if(detail.warnings?.length)throw Error(detail.warnings.join(' · '));
          const report=await api('studio/compare/'+g.id+'/'+c.id);
          if(current())preview(g,c,report);
        })),...response.errors.map(e=>text(e.message)));
      if(!response.items.length)results.append(text('没有候选，试试去掉版本后缀或更换检索词。'));
    };
    dialog('检索整张专辑',el('section',{},text('仅发送下方检索词给已开启的资料来源。'),actions(q,button('查找候选',find,true)),results));
  }

  function preview(g,c,report){
    const cells=new Map(),fields=new Map();
    const approved=report.items.filter(v=>v.status==='supported'&&Object.keys(v.values).length);
    const check=(label,on,disabled=false)=>{
      const input=el('input',{type:'checkbox',checked:on});
      input.disabled=disabled;
      return [input,el('label',{class:'studio-check'},input,label)];
    };
    const options=actions();
    for(const field of new Set(report.items.flatMap(v=>Object.keys(v.values)))){
      const [input,node]=check(names[field]||field,true);fields.set(field,input);options.append(node);
    }
    const lines=report.items.map(v=>{
      const hasPatch=Object.keys(v.values).length>0;
      const [input,node]=check(v.title,false,!hasPatch);cells.set(v.id,input);
      const hit=v.candidate;
      return el('article',{class:'change studio-'+v.status},node,
        text('本地 '+(v.track||'—')+' · '+v.duration+'s　/　候选 '+(hit?[hit.track||'—',hit.title,hit.duration+'s',(hit.artists||[]).join(' / ')].join(' · '):'未匹配')),
        text(v.reasons.join(' · ')||(hasPatch?(v.status==='review'?'需复核 · ':'资料一致 · ')+
          Object.entries(v.values).map(([k,val])=>names[k]+'：空 → '+val).join('　'):'无待补字段')));
    });
    dialog('只补缺失字段 · '+g.name,el('section',{},text('已有资料、锁定字段及冲突曲目不会自动覆盖。'),
      report.missing.length?text('本地未找到的候选曲目：'+report.missing.join('、')):null,options,...lines),[
      button('选中资料一致项（'+approved.length+'）',()=>{for(const v of approved)cells.get(v.id).checked=true;}),
      approved.length?button('AI 复核一致项',async()=>{
        state.selected=new Set(approved.map(r=>r.id));
        await analyzeSelected(c.id);
      }):null,
      button('生成待审核草稿',async()=>{
        const selected=map=>[...map].filter(([,input])=>input.checked).map(([k])=>k);
        const ids=selected(cells);
        if(!ids.length||!selected(fields).length)throw Error('请先选择歌曲和字段');
        const changes=await api('studio/drafts','POST',{group:g.id,candidate:c.id,ids,fields:selected(fields),preview:report.preview});
        state.changes=new Set(changes.map(v=>v.id));document.querySelector('#drawer').close();
        notice('已生成 '+changes.length+' 项草稿，音乐文件未修改');await go('advice');
      },true)]);
  }
}
