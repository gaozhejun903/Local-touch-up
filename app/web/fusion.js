/* A preview holds a frozen source and never enters history until Apply. */
window.setupFusion = function({S,call,bind,toast,applyImage,acceptResult}) {
  const $ = id => document.getElementById(id);
  const dialog=document.createElement('dialog');
  dialog.className='fusion';
  document.body.append(dialog);
  function defaultOptions() {
    return {mode:'smart',width:null,align:true,partition:true,light:true,tint:true,grainMatch:false,sharpMatch:false};
  }
  $('launchRepair').onclick=()=>$('btnPick').click();
  if(!S.mock && S.api.example) setTimeout(()=>call('example',true).then(r=>{
    $('cover').src=r.preview;
    $('openExample').textContent='打开'+r.name+'样片　↗';
  }).catch(()=>{}),150);
  bind('openExample',async()=>{
    const r=S.mock?await call('pick_image'):await call('example',false);
    applyImage(r.image);
  });
  async function preview(iid,spec,description,instruction,edit=null) {
    if(dialog.open) throw Error('已有预览正在处理');
    let opts=edit?.transform?.fusion?.options||defaultOptions();
    if(opts.mode==='legacy') opts={...opts,mode:'smart'};
    const start=await call('fusion_start',iid,spec,description,instruction,opts,edit?.id||null);
    const id=start.task_id;
    dialog.innerHTML=`
      <header><h2>局部融合</h2><div class="studio-row">
        <select class="field compact" id="inspectType" aria-label="查看内容"><option value="output">当前融合</option>
          <option value="recommended" disabled>推荐候选</option><option value="base">底图</option><option value="material">原始补丁</option>
          <option value="overlay">底图半透明叠加</option><option value="edges">结构对比</option><option value="heat">接缝热图</option><option value="ref">采样与保护区</option></select>
        <select class="field compact" id="inspectZoom" aria-label="缩放"><option value="0">适应画布</option><option value="1">100%</option><option value="2">200%</option></select>
      </div></header>
      <div class="workgrid"><div class="workcanvas"><div id="cropView"><img alt=""></div></div>
      <aside class="workcontrols">
        <strong>比较同一份补丁</strong><div id="variants"></div>
        <p id="evaluation"></p><button class="btn ghost small" id="locate">定位最明显的接缝</button>
        <details id="manualBox"><summary>左右独立校色与过渡</summary>
          <label><input id="manualOn" type="checkbox"> 加入手动候选 M</label>
          <div class="side-fields" id="sideFields"><span>参数</span><b>左侧</b><b>右侧</b></div>
          <p class="hint">羽化从四周向内，端部过渡仅从左右两端向内。设为 0 可避免混回原色。负值偏绿或偏蓝。</p>
          <label><input type="checkbox" id="surfaceFill"> 沿轮廓延展墙面 F</label>
          <p class="hint">仅适合单色墙面。会在选区内沿竖向延展补丁材质，可能遮挡细节。</p>
          <button class="btn ghost small" id="clearSide">两侧归零</button>
        </details>
        <label><input type="checkbox" id="retryGrain"> 匹配颗粒</label>
        <label><input type="checkbox" id="retrySharp"> 匹配锐度</label>
        <label>其他候选的过渡宽度（像素）<input type="number" min="0" max="128" id="retryWidth"></label>
        <p class="hint" id="diagnosis"></p>
      </aside></div>
      <footer><span id="previewStatus" role="status"></span><button class="btn ghost" id="retry">重新试算 · 不联网</button><button id="abort" class="btn ghost">取消</button>
        <button id="applyVariant" class="btn primary" disabled>应用候选</button></footer>`;
    dialog.showModal();
    return new Promise(resolve=>{
      const img=$('cropView').firstChild, view=$('cropView'), status=$('previewStatus');
      const type=$('inspectType'), zoom=$('inspectZoom'), apply=$('applyVariant'), abort=$('abort');
      let key,data,closed=false,seq=0,busy=false,dirty=false,hotspot=0;
      const sides=['left','right'];
      const params=[['light','明度 L*',-15,15],['a','绿 / 红 a*',-6,6],['b','蓝 / 黄 b*',-6,6],['width','羽化 px',0,128],['entry','端部 px',0,256]];
      $('manualBox').open=$('manualOn').checked=!!opts.manual;
      $('surfaceFill').checked=!!opts.surface;
      $('retryGrain').checked=!!opts.grainMatch;
      $('retrySharp').checked=!!opts.sharpMatch;
      for(const [name,label,min,max] of params){
        const caption=document.createElement('span');
        caption.textContent=label;$('sideFields').append(caption);
        for(const side of sides){
          const field=document.createElement('input');
          Object.assign(field,{type:'number',min,max,step:min<0?0.5:1,id:side+'_'+name,value:opts[side]?.[name]??0});
          field.setAttribute('aria-label',(side==='left'?'左侧':'右侧')+label);
          field.required=true;
          $('sideFields').append(field);
        }
      }
      let pending;
      function settings(){
        const values={...opts,width:+$('retryWidth').value,manual:$('manualOn').checked,surface:$('surfaceFill').checked,
          grainMatch:$('retryGrain').checked,sharpMatch:$('retrySharp').checked};
        for(const side of sides)values[side]=Object.fromEntries(params.map(([k])=>[k,+$(side+'_'+k).value]));
        return values;
      }
      function modified(){
        dirty=true;apply.disabled=true;
        status.textContent='参数已修改，请重新试算后应用';
        clearTimeout(pending);
        const n=++seq;
        if(!data||busy||!$('manualOn').checked||dialog.querySelector('.workcontrols input:invalid'))return;
        pending=setTimeout(async()=>{
          if(closed||n!==seq)return;
          try{
            const r=await call('fusion_sample',id,data.revision,settings());
            if(closed||n!==seq)return;
            type.value='output';img.src=r.preview;scale();
            status.textContent=r.variant+' · 临时预览，未补偿纹理。请重新试算后应用';
            $('evaluation').textContent='正在预览修改后的参数，重新试算可更新评分。';
            $('locate').disabled=true;
            for(const b of $('variants').children)b.classList.remove('chosen');
          }catch(e){if(!closed&&n===seq)status.textContent=e.message;}
        },190);
      }
      $('clearSide').onclick=()=>{
        for(const field of $('sideFields').querySelectorAll('input'))field.value=0;
        $('manualOn').checked=true;modified();
      };
      dialog.querySelector('.workcontrols').oninput=e=>{
        if(e.target.closest('#sideFields')||e.target.id==='surfaceFill')$('manualOn').checked=true;
        modified();
      };
      function finish(result){
        if(closed)return;
        closed=true;
        if(!result) call('fusion_cancel',id).catch(()=>{});
        dialog.close();
        dialog.replaceChildren();
        resolve(result);
      }
      abort.onclick=()=>finish(null);
      dialog.oncancel=e=>{e.preventDefault(); if(!abort.disabled) finish(null);};
      const scale=()=>{
        if(!+zoom.value){img.style.width='100%';img.style.height='100%';}
        else { img.style.width=(start.box[2]-start.box[0])*Number(zoom.value)+'px';img.style.height='auto'; }
      };
      async function show(){
        if(!data||busy||closed)return;
        const n=++seq;
        apply.disabled=true;
        const shown=type.value==='recommended'?data.report.best:key;
        const v=data.choices[shown];
        try {
          const r=await call('fusion_view',id,key,type.value);
          if(closed||n!==seq)return;
          img.src=r.preview;
          await img.decode();
          if(closed||n!==seq)return;
          scale();
          for(const b of $('variants').children) b.classList.toggle('chosen',b.dataset.key===shown);
          const width=Array.isArray(v.transition)?v.transition.join(' / '):v.transition;
          const fmt=x=>x==null?'—':x.toFixed(2);
          const shifts=v.structure.map(t=>t.offset).filter(Number.isFinite);
          const missing={color:'色差',gradient:'梯度',texture:'纹理',structure:'结构'};
          $('evaluation').textContent=[
            '过渡 '+width+' px · 改变 '+v.changed.toLocaleString()+' 像素',
            '可评平滑边界 '+Math.round(100*v.coverage)+'% · 综合代价 '+fmt(v.score),
            '分段 ΔE00 P95　左 '+fmt(v.sides.left)+' / 右 '+fmt(v.sides.right),
            '梯度代价 '+fmt(v.costs.gradient)+' · 结构偏移 '+fmt(shifts.length?Math.max(...shifts):null)+' px',
            '噪声比 '+fmt(v.noise_ratio)+' · 锐度比 '+fmt(v.sharpness_ratio),
            v.missing.length?'未参与评分的项目有'+v.missing.map(k=>missing[k]).join('、'):'',
            ...v.reasons
          ].filter(Boolean).join('\n');
          $('evaluation').classList.toggle('review',v.review);
          $('locate').disabled=!v.worst.length||type.value==='recommended';
          status.textContent=type.value==='ref'?'蓝色可写 · 绿色参考 · 橙色保护':type.value==='heat'?'亮色表示边界附近变化大，热图不会写入照片。':'已限制在授权区内 · '+key+' · 请检查边缘与修复内容';
          if(type.value==='recommended')status.textContent='推荐候选 '+shown+' · 点击右侧候选可切换';
          if(type.value==='edges')status.textContent='红色为底图边缘，青色为候选边缘，白色为重合处';
          apply.disabled=dirty||!v.changed||type.value!=='output';
          if(type.value!=='output') status.textContent+=' · 切回当前融合后应用';
          if(dirty)status.textContent='当前显示上次试算的结果，请重新试算后应用';
        } catch(e) {if(!closed&&n===seq)status.textContent=e.message;}
      }
      type.onchange=show;
      zoom.onchange=scale;
      $('locate').onclick=async()=>{
        zoom.value='2';type.value='heat';await show();
        if(closed||!data||busy)return;
        const points=data.choices[key].worst;
        if(!points.length)return;
        const [,x,y]=points[hotspot%points.length];
        status.textContent='热图 '+(hotspot%points.length+1)+' / '+points.length+' · 原图位置 ('+(start.box[0]+x)+', '+(start.box[1]+y)+') · 仅查看';
        hotspot=(hotspot+1)%points.length;
        $('locate').textContent='定位下一处接缝';
        view.scrollTo(x*2-view.clientWidth/2,y*2-view.clientHeight/2);
      };
      async function compare(){
        if(busy||closed)return;
        busy=true;dirty=false; ++seq;
        dialog.querySelector('.workcontrols').inert=true;
        apply.disabled=true;
        status.textContent='正在本地计算候选…';
        $('retry').disabled=$('locate').disabled=true;
        $('variants').replaceChildren();
        data=null;
        const poll=setInterval(async()=>{
          try{
            const value=await call('fusion_status',id);
            if(!closed&&busy&&value.detail)status.textContent=value.detail+'…';
          }catch{}
        },800);
        try {
          const r=await call('fusion_preview',id,opts);
          if(closed)return;
          data=r;
          const rep=r.report;
          type.querySelector('[value=recommended]').disabled=!rep.best;
          hotspot=0;
          $('retryWidth').value=rep.width;
          $('retryWidth').disabled=opts.mode==='poisson';
          if(rep.edge_risk && rep.width) $('evaluation').title='边缘变化较大，请检查原色残留';
          key=rep.manual?(r.choices.F?'F':'M'):rep.best||(rep.edge_risk && r.choices.H?'H':'A');if(!r.choices[key])key=Object.keys(r.choices)[0];
          for(const [k,v] of Object.entries(r.choices)) {
            const b=document.createElement('button');
            b.className='btn ghost'; b.dataset.key=k;
            b.textContent=k+'　'+v.title+(rep.best===k?' · 优先查看':'');
            b.onclick=()=>{key=k;hotspot=0;$('locate').textContent='定位最明显的接缝';type.value='output';show();};
            $('variants').append(b);
          }
          $('diagnosis').textContent=[rep.elapsed_ms+' ms',rep.registration_cached?'复用配准结果':'首次计算',rep.registration.applied?'配准后误差 '+rep.registration.after.toFixed(2)+' px':rep.registration.reason,...rep.warnings].join(' · ');
          busy=false;
          type.value='output';
          await show();
        } catch(e){status.textContent=e.message;}
        finally{clearInterval(poll);busy=false;if(!closed){$('retry').disabled=false;dialog.querySelector('.workcontrols').inert=false;}}
      }
      $('retry').onclick=()=>{
        if(busy||closed||abort.disabled)return;
        for(const field of dialog.querySelectorAll('.workcontrols input'))if(!field.reportValidity())return;
        opts=settings();
        compare();
      };
      apply.onclick=async()=>{
        if(apply.disabled||closed)return;
        abort.disabled=apply.disabled=$('retry').disabled=true;
        dialog.querySelector('.workgrid').inert=true;
        status.textContent='正在核验原始像素…';
        try{finish(await call('fusion_apply',id,key,data.revision));}
        catch(e){toast(e.message,'error');finish(null);}
      };
      compare();
    });
  }
  async function reblend(edit){
    try{
      const iid=S.result.image.id;
      const r=await preview(iid,{},'','',edit);
      if(S.result?.image.id!==iid)return;
      if(r) await acceptResult(r.result);
    }catch(e){toast(e.message,'error');}
  }
  return {preview,reblend};
};
