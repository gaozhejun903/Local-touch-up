/* A preview holds a frozen source and never enters history until Apply. */
window.setupFusion = function({S,call,bind,toast,acceptResult,getPatch,clearPatch}) {
  const $ = id => document.getElementById(id);
  const route=$('route'), mode=$('blendMode'), direct=$('direct');
  const controls=['align','partition','light','tint','grainMatch','sharpMatch'];
  const dialog=document.createElement('dialog');
  dialog.className='fusion';
  document.body.append(dialog);
  const automated=window.setupAutomation({S,call});
  $('autoCloud').onchange=sync;
  function sync() {
    const ps=route.value==='adobe', cloud=route.value==='cloud', file=route.value==='file', copy=file&&direct.checked;
    const spill=route.value==='spill';
    const auto=automated.selected();
    automated.sync();
    $('cloudPanel').hidden=!cloud;
    $('localPatch').hidden=!(file||ps);
    $('psPanel').hidden=!ps;
    $('patchIn').textContent=ps?'导入返回的 PNG':'选择补丁';
    direct.parentElement.hidden=!file;
    for(const k of ['fitPatch','dx','dy','scale','blur']) {
      $(k).disabled=copy||ps;
      $(k).parentElement.hidden=ps;
    }
    $('instrInput').hidden=file||spill;
    document.querySelector('[for=instrInput]').hidden=file||spill;
    mode.hidden=document.querySelector('[for=blendMode]').hidden=auto||copy||spill;
    mode.querySelector('[value=legacy]').disabled=ps||cloud;
    if((ps||cloud) && mode.value==='legacy') mode.value='smart';
    $('legacyControls').hidden=auto||copy||spill||mode.value!=='legacy';
    $('tune').hidden=auto||copy||spill||mode.value==='legacy';
    for(const k of ['partition','tint','light']) $(k).disabled=!['smart','multi'].includes(mode.value);
    $('edgePx').disabled=mode.value==='poisson';
    if(auto){
      $('btnGenerate').textContent=cloud?'云端生成并核验':'本机融合并核验';
      $('routeInfo').textContent='结合接缝检测与 AI 评审，最多两轮。未通过时保留候选并标记待复核。';
      return;
    }
    if(spill){
      $('routeInfo').textContent='圈选反光表面，或沿色边画一条窄选区，在预览切换「细边去色」。请用保护区排除同色物体。全程离线。';
      $('btnGenerate').textContent='预览反光校正';
      return;
    }
    $('routeInfo').textContent=cloud?'仅在确认发送后联网，取消不会自动重试。':copy?'直接复制原生像素，不做羽化或调色。':ps||file?'仅使用导入文件，不调用模型。':'将裁片、蒙版与指令发给 Codex。';
    $('btnGenerate').textContent=cloud?'云端生成并预览':copy?'直接替换':mode.value==='legacy'?'开始修复':ps||file?'预览融合':'生成并预览';
  }
  route.onchange=()=>{clearPatch();sync();};
  mode.onchange=direct.onchange=sync;
  function setRoute(value) {
    route.value=value;
    if(value==='codex') $('autoCloud').checked=false;
    direct.checked=false;
    $('psPath').textContent='';
    $('revealPS').hidden=true;
    sync();
  }
  bind('sendPS',async()=>{
    if(!$('instrInput').value.trim()) throw Error('请先填写给 Photoshop 的修复指令');
    const r=await call('prepare_ps',S.baseId,{...S.maskSpec,limit:S.hintBox},$('instrInput').value.trim());
    clearPatch();
    sync();
    $('psPath').textContent=r.size.join(' × ')+' px · '+r.path;
    $('revealPS').hidden=false;
  });
  bind('revealPS',()=>call('show_ps_folder'));
  bind('cloudTest',async()=>{
    $('cloudInfo').textContent='正在检测 Adobe 连接…';
    try { $('cloudInfo').textContent=(await call('adobe_status')).detail; }
    catch(e){$('cloudInfo').textContent=e.message;}
  });
  async function cloud(iid,spec,instruction){
    const job=await call('adobe_prepare',iid,spec,instruction);
    const panel=document.createElement('dialog');
    panel.className='remote-dialog';
    document.body.append(panel);
    panel.innerHTML='<h2>Adobe 云端生成</h2><p></p><footer><button class="btn ghost" id="remoteStop">取消</button><button class="btn primary" id="remoteSend">确认发送</button></footer>';
    const note=panel.querySelector('p'), send=$('remoteSend'), stop=$('remoteStop');
    const message=txt=>{note.textContent=txt;};
    const ask=(txt,label)=>new Promise(resolve=>{
      message(txt);send.textContent=label;send.hidden=false;stop.textContent='取消';
      send.onclick=()=>resolve(true);stop.onclick=()=>resolve(false);
      panel.oncancel=e=>{e.preventDefault();resolve(false);};
    });
    async function confirmProfile(result){
      if(!result.tagged && !await ask('Adobe 回传的 '+result.size.join(' × ')+' PNG 未嵌入 ICC。参考裁片为 sRGB。是否按 sRGB 解释这份补丁？原片仍保留原始色彩配置。','按 sRGB 预览'))return null;
      return {photoshop:true,token:result.token,assume_srgb:!result.tagged};
    }
    let timer,busy=false,stopped=false;
    panel.showModal();
    try {
      if(job.previous){
        const extra=document.createElement('button');
        extra.className='btn ghost';
        extra.id='remoteNew';
        extra.textContent='重新生成…';
        send.before(extra);
        const answer=await Promise.race([
          ask('同一张照片、同一选区和指令已有回传素材。可离线复用，重新生成会再次请求 Adobe。','复用回传'),
          new Promise(resolve=>{extra.onclick=()=>resolve('new');})
        ]);
        extra.remove();
        if(!answer)return null;
        if(answer===true)return await confirmProfile(job.previous);
      }
      if(!await ask('将参考裁片（'+job.size.join(' × ')+' px）和修复指令发送至 Adobe。裁片包含选区外的环境，会保存到 Adobe 云端。仅 '+job.pixels.toLocaleString()+' 个授权像素可写。可能消耗 Adobe 额度。','确认发送'))return null;
      send.hidden=true;stop.textContent='停止等待';busy=true;
      message('正在连接 Adobe…');
      stop.onclick=()=>{stopped=true;stop.disabled=true;message('已请求取消，云端已收到的任务可能继续执行。');call('adobe_stop',job.job_id).catch(()=>{});};
      panel.oncancel=e=>{e.preventDefault();stop.click();};
      timer=setInterval(async()=>{
        try{const r=await call('adobe_status',job.job_id);if(busy&&!stopped&&r.detail)message(r.detail);}catch{}
      },1500);
      const r=await call('adobe_run',job.job_id);
      busy=false;
      $('cloudInfo').textContent='回传文件已另存至 '+r.path;
      if(stopped)return null;
      return await confirmProfile(r);
    } catch(e){
      if(!stopped){$('cloudInfo').textContent=e.message;throw e;}
      return null;
    } finally{
      busy=false;clearInterval(timer);
      panel.close();panel.remove();
      await call('adobe_stop',job.job_id).catch(()=>{});
    }
  }
  function options() {
    return {mode:mode.value,width:$('edgePx').value===''?null:+$('edgePx').value,
      ...Object.fromEntries(controls.map(k=>[k,$(k).checked]))};
  }
  async function preview(iid,spec,description,instruction,edit=null) {
    if(dialog.open) throw Error('已有预览正在处理');
    let opts=edit?.transform?.fusion?.options||(!edit && route.value==='spill'?{mode:'spill'}:options());
    if(opts.mode==='legacy') opts={...opts,mode:'smart'};
    const start=await call('fusion_start',iid,spec,description,instruction,opts,edit?.id||null);
    const id=start.task_id;
    if(opts.mode==='spill') return spillPreview(start,opts);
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
        <p id="evaluation" role="status"></p>
        <details id="metricsBox"><summary>查看检测详情</summary><p id="metricValues"></p></details>
        <button class="btn ghost small" id="locate">定位最明显的接缝</button>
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
      let restore=edit?.transform?.fusion?.candidate;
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
            $('metricValues').textContent='等待试算';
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
          const coverage=Math.round(v.coverage*100);
          $('evaluation').textContent=[
            shown.startsWith('N')?'从原片提取颜色与细纹，保留补丁的大范围明暗变化。':'',
            !v.changed?'没有实际变化':v.review?'请检查接缝与修复内容':'请确认修复效果',
            coverage<60?'可评平滑边界仅 '+coverage+'%，无法自动评分。':'',
          ].filter(Boolean).join('\n');
          $('metricValues').textContent=[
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
          if(type.value==='output'&&key.startsWith('N'))status.textContent='原片材质 · 适用于连续墙面去投影，请核对两端和明暗变化';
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
          const grain=r.choices['N+']?.noise_ratio;
          const material=grain>=.8&&grain<=1.25?'N+':'N';
          const automatic=r.choices.N?material:rep.best||(rep.edge_risk&&r.choices.H?'H':'A');
          key=rep.manual?(r.choices.F?'F':'M'):automatic;
          if(restore&&r.choices[restore])key=restore;
          restore=null;
          if(!r.choices[key])key=Object.keys(r.choices)[0];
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
  function spillPreview(start, opts) {
    const id=start.task_id;
    dialog.innerHTML=`
      <header><h2>反光与溢色</h2><div class="studio-row">
        <select class="field compact" id="inspectType" aria-label="查看内容">
          <option value="output">校正后</option><option value="base">校正前</option>
          <option value="heat">实际改动 · 橙色</option><option value="ref">选区与参考区</option>
        </select>
        <select class="field compact" id="inspectZoom" aria-label="缩放">
          <option value="0">适应画布</option><option value="1">100%</option><option value="2">200%</option>
        </select></div></header>
      <div class="workgrid"><div class="workcanvas"><div id="cropView"><img alt="反光校正预览"></div></div>
      <aside class="workcontrols">
        <label class="field-label" for="spillType">处理方式</label>
        <select id="spillType" class="field"><option value="diffuse">表面反光</option><option value="fringe">细边去色</option></select>
        <strong>目标颜色</strong>
        <label><input id="spillAuto" type="checkbox" checked> 自动识别颜色</label>
        <label class="studio-row"><input id="spillColor" type="color" value="#0088ff"> <span id="spillHue"></span></label>
        <label>去色偏　<output id="strengthValue"></output>
          <input type="range" min="0" max="100" id="spillStrength"></label>
        <label>压低亮斑　<output id="dimValue"></output>
          <input type="range" min="0" max="100" id="spillDim"></label>
        <p class="hint" id="spillHelp"></p>
        <p class="hint">选区与参考区视图中，蓝色为选区，绿色为取样区域，橙色为保护区。</p>
      </aside></div>
      <footer><span id="previewStatus" role="status"></span>
        <button id="abort" class="btn ghost">取消</button>
        <button id="applySpill" class="btn primary" disabled>应用校正</button></footer>`;
    const type=$('inspectType'), zoom=$('inspectZoom'), img=$('cropView').firstChild;
    const auto=$('spillAuto'), color=$('spillColor'), strength=$('spillStrength'), dim=$('spillDim');
    const status=$('previewStatus'), apply=$('applySpill'), abort=$('abort');
    const method=$('spillType');
    method.value=opts.fringe?'fringe':'diffuse';
    auto.checked=!opts.target||opts.target==='auto';
    if(!auto.checked) color.value=opts.target;
    strength.value=opts.strength??94;
    dim.value=opts.dim??75;
    const scale=()=>{
      img.style.width=+zoom.value?(start.box[2]-start.box[0])*Number(zoom.value)+'px':'100%';
      img.style.height=+zoom.value?'auto':'100%';
    };
    zoom.onchange=scale;
    scale();
    dialog.showModal();
    return new Promise(resolve=>{
      let closed=false, ticket=0, timer, data;
      function finish(result) {
        if(closed)return;
        closed=true;
        clearTimeout(timer);
        if(!result) call('fusion_cancel',id).catch(()=>{});
        dialog.close();
        dialog.replaceChildren();
        resolve(result);
      }
      abort.onclick=()=>finish(null);
      dialog.oncancel=e=>{e.preventDefault();if(!abort.disabled)finish(null);};
      async function show() {
        if(!data||closed)return;
        const n=++ticket;
        apply.disabled=true;
        try {
          const r=await call('fusion_view',id,'S',type.value);
          if(closed||ticket!==n)return;
          img.src=r.preview;
          await img.decode();
          if(closed||ticket!==n)return;
          const count=data.choices.S.changed;
          status.textContent=count?'预计改动 '+count.toLocaleString()+' 像素 · 仅在选区内':'参数未产生改动';
          apply.disabled=!count||type.value!=='output';
          if(count&&type.value!=='output') status.textContent+=' · 请切回校正后再应用';
        } catch(e){if(!closed&&ticket===n)status.textContent=e.message;}
      }
      type.onchange=show;
      function update() {
        const n=++ticket;
        clearTimeout(timer);
        data=null;
        apply.disabled=true;
        color.disabled=auto.checked;
        $('spillHelp').textContent=method.value==='fringe'?'沿残留色边画窄选区。自动识别易受邻近颜色干扰，请核对色块。需要保留的灯线请画入保护区。':'适合路面、墙面等中性表面。若影响同色物体，请取消并补画保护区。多种反光可分次处理。';
        $('spillHue').textContent=auto.checked?'自动识别中':color.value;
        $('strengthValue').textContent=strength.value+'%';
        $('dimValue').textContent=dim.value+'%';
        status.textContent='正在计算…';
        timer=setTimeout(async()=>{
          try {
            const result=await call('fusion_preview',id,{mode:'spill',target:auto.checked?'auto':color.value,
              strength:+strength.value,dim:+dim.value,fringe:method.value==='fringe'});
            if(closed||n!==ticket)return;
            data=result;
            if(auto.checked) color.value=result.report.detected;
            $('spillHue').textContent=color.value;
            await show();
          } catch(e){
            if(closed||n!==ticket)return;
            status.textContent=e.message;
            $('spillHue').textContent=auto.checked?'可手动指定颜色':color.value;
            img.removeAttribute('src');
          }
        },160);
      }
      dialog.querySelector('.workcontrols').oninput=update;
      apply.onclick=async()=>{
        if(closed||apply.disabled||!data)return;
        apply.disabled=abort.disabled=type.disabled=true;
        dialog.querySelector('.workgrid').inert=true;
        status.textContent='正在核验原始像素…';
        try {finish(await call('fusion_apply',id,'S',data.revision));}
        catch(e){toast(e.message,'error');finish(null);}
      };
      update();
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
  return {sync,setRoute,preview,reblend,cloud,automated};
};
