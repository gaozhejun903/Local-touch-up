/* A preview holds a frozen source and never enters history until Apply. */
window.setupFusion = function({S,call,bind,toast,applyImage,acceptResult,getPatch,clearPatch}) {
  const $ = id => document.getElementById(id);
  const route=$('route'), mode=$('blendMode'), direct=$('direct');
  const controls=['align','partition','light','tint','grainMatch','sharpMatch'];
  const dialog=document.createElement('dialog');
  dialog.className='fusion';
  document.body.append(dialog);
  function sync() {
    const ps=route.value==='adobe', file=route.value==='file', copy=file&&direct.checked;
    $('localPatch').hidden=!(file||ps);
    $('psPanel').hidden=!ps;
    $('patchIn').textContent=ps?'导入返回的 PNG':'选择补丁';
    direct.parentElement.hidden=!file;
    for(const k of ['fitPatch','dx','dy','scale','blur']) {
      $(k).disabled=copy||ps;
      $(k).parentElement.hidden=ps;
    }
    $('instrInput').hidden=file;
    document.querySelector('[for=instrInput]').hidden=file;
    mode.hidden=document.querySelector('[for=blendMode]').hidden=copy;
    mode.querySelector('[value=legacy]').disabled=ps;
    if(ps && mode.value==='legacy') mode.value='smart';
    $('legacyControls').hidden=copy||mode.value!=='legacy';
    $('tune').hidden=copy||mode.value==='legacy';
    for(const k of ['partition','tint','light']) $(k).disabled=!['smart','multi'].includes(mode.value);
    $('edgePx').disabled=mode.value==='poisson';
    $('routeInfo').textContent=copy?'直接复制原生像素，不做羽化或调色。':ps||file?'仅使用导入文件，不调用模型。':'将裁片、蒙版与指令发给 Codex。';
    $('btnGenerate').textContent=copy?'直接替换':mode.value==='legacy'?'开始修复':ps||file?'预览融合':'生成并预览';
  }
  route.onchange=()=>{clearPatch();sync();};
  mode.onchange=direct.onchange=sync;
  function setRoute(value) {
    route.value=value;
    direct.checked=false;
    $('psPath').textContent='';
    $('revealPS').hidden=true;
    sync();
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
  bind('sendPS',async()=>{
    if(!$('instrInput').value.trim()) throw Error('请先填写给 Photoshop 的修复指令');
    const r=await call('prepare_ps',S.baseId,{...S.maskSpec,limit:S.hintBox},$('instrInput').value.trim());
    clearPatch();
    sync();
    $('psPath').textContent=r.size.join(' × ')+' px · '+r.path;
    $('revealPS').hidden=false;
  });
  bind('revealPS',()=>call('show_ps_folder'));
  function options() {
    return {mode:mode.value,width:$('edgePx').value===''?null:+$('edgePx').value,
      ...Object.fromEntries(controls.map(k=>[k,$(k).checked]))};
  }
  async function preview(iid,spec,description,instruction,edit=null) {
    if(dialog.open) throw Error('已有预览正在处理');
    let opts=edit?.transform?.fusion?.options||options();
    if(opts.mode==='legacy') opts={...opts,mode:'smart'};
    const start=await call('fusion_start',iid,spec,description,instruction,opts,edit?.id||null);
    const id=start.task_id;
    dialog.innerHTML=`
      <header><h2>局部融合</h2><div class="studio-row">
        <select class="field compact" id="inspectType" aria-label="查看内容"><option value="output">当前融合</option>
          <option value="base">底图</option><option value="material">原始补丁</option>
          <option value="heat">接缝热图</option><option value="ref">采样与保护区</option></select>
        <select class="field compact" id="inspectZoom" aria-label="缩放"><option value="0">适应画布</option><option value="1">100%</option><option value="2">200%</option></select>
      </div></header>
      <div class="workgrid"><div class="workcanvas"><div id="cropView"><img alt=""></div></div>
      <aside class="workcontrols">
        <strong>比较同一份补丁</strong><div id="variants"></div>
        <p id="evaluation"></p><button class="btn ghost small" id="locate">定位最明显的接缝</button>
        <label>重试其他候选的过渡宽度（像素）<input type="number" min="0" max="128" id="retryWidth"></label>
        <button class="btn ghost" id="retry">重新试算 · 不联网</button>
        <p class="hint" id="diagnosis"></p>
      </aside></div>
      <footer><span id="previewStatus" role="status"></span><button id="abort" class="btn ghost">取消</button>
        <button id="applyVariant" class="btn primary" disabled>应用候选</button></footer>`;
    dialog.showModal();
    return new Promise(resolve=>{
      const img=$('cropView').firstChild, view=$('cropView'), status=$('previewStatus');
      const type=$('inspectType'), zoom=$('inspectZoom'), apply=$('applyVariant'), abort=$('abort');
      let key,data,closed=false,seq=0,busy=false;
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
        const v=data.choices[key];
        try {
          const r=await call('fusion_view',id,key,type.value);
          if(closed||n!==seq)return;
          img.src=r.preview;
          await img.decode();
          if(closed||n!==seq)return;
          scale();
          for(const b of $('variants').children) b.classList.toggle('chosen',b.dataset.key===key);
          const width=key==='H'||key==='D'?0:data.report.width;
          $('evaluation').textContent=(data.report.edge_risk && data.report.width?'羽化可能带回原色。 ':'')+'当前过渡 '+width+' px · '+v.changed.toLocaleString()+' 像素改变 · 可评边界 '+Math.round(100*v.coverage)+'% · 亮度梯度代价 '+(v.score??'无法评估')+(v.review?' · 请人工复核':'');
          $('locate').disabled=!v.worst.length;
          status.textContent=type.value==='ref'?'蓝色可写 · 绿色参考 · 橙色保护':type.value==='heat'?'亮色表示边界附近变化大，热图不会写入照片。':'已限制在授权区内 · '+key+' · 请检查边缘与修复内容';
          apply.disabled=!v.changed||type.value!=='output';
          if(type.value!=='output') status.textContent+=' · 切回当前融合后应用';
        } catch(e) {if(!closed&&n===seq)status.textContent=e.message;}
      }
      type.onchange=show;
      zoom.onchange=scale;
      $('locate').onclick=async()=>{
        zoom.value='2';type.value='heat';await show();
        if(closed)return;
        const [,x,y]=data.choices[key].worst[0];
        view.scrollTo(x*2-view.clientWidth/2,y*2-view.clientHeight/2);
      };
      async function compare(){
        if(busy||closed)return;
        busy=true; ++seq;
        apply.disabled=true;
        status.textContent='正在本地计算候选…';
        $('retry').disabled=$('locate').disabled=true;
        $('variants').replaceChildren();
        data=null;
        try {
          const r=await call('fusion_preview',id,opts);
          if(closed)return;
          data=r;
          const rep=r.report;
          $('retryWidth').value=rep.width;
          $('retryWidth').disabled=opts.mode==='poisson';
          if(rep.edge_risk && rep.width) $('evaluation').title='边缘变化较大，请检查原色残留';
          key=rep.best||(rep.aligned_reference && r.choices.H?'H':'A');if(!r.choices[key])key=Object.keys(r.choices)[0];
          for(const [k,v] of Object.entries(r.choices)) {
            const b=document.createElement('button');
            b.className='btn ghost'; b.dataset.key=k;
            b.textContent=k+'　'+v.title+(rep.best===k?' · 优先查看':'');
            b.onclick=()=>{key=k;type.value='output';show();};
            $('variants').append(b);
          }
          $('diagnosis').textContent=[rep.elapsed_ms+' ms',rep.registration.applied?'配准后误差 '+rep.registration.after.toFixed(2)+' px':rep.registration.reason,...rep.warnings].join(' · ');
          busy=false;
          type.value='output';
          await show();
        } catch(e){status.textContent=e.message;}
        finally{busy=false;if(!closed)$('retry').disabled=false;}
      }
      $('retry').onclick=()=>{opts={...opts,width:+$('retryWidth').value};compare();};
      apply.onclick=async()=>{
        if(apply.disabled||closed)return;
        abort.disabled=apply.disabled=true;
        dialog.querySelector('.workgrid').inert=true;
        status.textContent='正在核验原始像素…';
        try{finish(await call('fusion_apply',id,key,start.revision));}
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
  sync();
  return {sync,setRoute,preview,reblend};
};
