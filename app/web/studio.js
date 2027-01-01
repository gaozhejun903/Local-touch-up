/* 原像素检查与独立摄影任务。 */
window.setupStudio = function (tools) {
  'use strict';
  const {S, el, toast, setState, commitUndo, applyImage, pushHistory, refreshEdits, redrawMask, onExport} = tools;
  const $ = id => document.getElementById(id);
  const all = q => [...document.querySelectorAll(q)];
  const current = () => S.result?.image || S.image;
  const dlg = document.createElement('dialog');
  dlg.id = 'workbench';
  document.body.append(dlg);
  let task, timer, active, samples, trial, poll, session = 0, overlay, lastMask;
  const say = text => { if ($('workNote')) $('workNote').textContent = text; };
  async function call(fn,...args) {
    if (!S.api[fn]) throw Error('当前环境不支持此功能');
    const r = await S.api[fn](...args);
    if (!r?.ok) throw Error(r?.error || '操作失败');
    return r;
  }
  function bind(id,fn) {
    $(id).onclick = async () => {
      const n = session;
      const btn = $(id);
      if (btn.disabled) return;
      btn.disabled = true;
      try { await fn(); }
      catch(e) {
        if (session===n) {
          if (dlg.open) say(e.message);
          else toast(e.message,'error');
        }
      } finally { btn.disabled = false; }
    };
  }
  function close() {
    session++;
    clearInterval(poll);
    if (task) call('photo_cancel',task).catch(()=>{});
    task = null;
    delete dlg.dataset.state;
    dlg.close();
    dlg.replaceChildren();
  }
  dlg.oncancel = e => { e.preventDefault(); close(); };
  function open(title, content, controls) {
    if (!current() || S.busy) throw Error('请先载入照片');
    active = current();
    session++;
    dlg.innerHTML = '<header><h2></h2><button id="closeWork" class="btn ghost small">取消并关闭</button></header>'+
      '<div class="workgrid"><div class="workcanvas">'+content+'</div><div class="workcontrols">'+controls+
      '</div></div><footer id="workNote" aria-live="polite"></footer>';
    dlg.querySelector('h2').textContent = title;
    $('closeWork').onclick = close;
    dlg.showModal();
    return session;
  }
  async function accept(result,n) {
    if (session!==n || current()?.id!==active.id) return;
    const parent = active;
    close();
    commitUndo();
    S.image = parent;
    S.baseId = parent.id;
    S.result = result;
    S.analysis = null;
    S.comparePos = .5;
    pushHistory(result.image,result.label,parent.id);
    setState('result');
    await refreshEdits(result.image.id);
  }
  bind('loadProject',async()=>{
    const r = await call('open_project');
    applyImage(r.image);
    active = r.image;
    await accept(r.result,session);
  });
  bind('savePSD',async()=>{
    const r=await call('save_psd',current().id);
    toast('已保存分层 PSD '+r.path,'ok');
  });
  bind('saveProject',async()=>{
    const r = await call('save_project',current().id,null,$('keepSources').checked);
    toast('已保存工程 '+r.path,'ok');
  });
  bind('nativeView',async()=>{
    const n = open('原像素检查','<div id="pixels"><img alt="全分辨率照片"></div>',
      '<p>拖动滚动条检查原始细节，使用下方按钮切换当前版本与父版本。</p>'+
      '<div class="studio-row"><button id="one" class="btn ghost">100%</button><button id="two" class="btn ghost">200%</button></div>'+
      '<button id="flip" class="btn primary">查看父版本</button>');
    let before = false;
    const img = $('pixels').firstChild;
    const show = async()=>{
      const id = before ? S.image.id : active.id;
      const r = S.mock ? {preview:active.preview} : await call('original_preview',id);
      if(n!==session) return;
      img.src = r.preview;
      $('flip').textContent = before ? '查看当前版本' : '查看父版本';
      say('原始尺寸 '+active.width+' × '+active.height+' · sRGB 工作副本');
    };
    $('flip').hidden = !S.result;
    bind('flip',()=>{ before=!before; return show(); });
    $('one').onclick = ()=>img.width=active.width;
    $('two').onclick = ()=>img.width=active.width*2;
    await show();
  });
  bind('manualMask',async()=>{
    if (!S.mock) await call('confirm_limit',S.baseId,S.hintBox);
    commitUndo();
    S.analysis = {issue_type:'手动选区',interpretation:'请调整蓝色蒙版并填写修复指令；点击开始后自动由 Codex 生成局部补丁、本机 Photoshop 融合，并由 Agent 核验接缝。',repair_instruction:''};
    S.maskSpec = {bbox:S.hintBox,strokes:[],feather:.012};
    S.tool='rect';
    setState('confirm');
    $('instrInput').value=$('descInput').value;
  });
  bind('exportCurrent',onExport);
  bind('polygon',()=>{
    commitUndo();
    S.maskSpec = {bbox:null,polygon:[],strokes:[],protect:S.maskSpec.protect,feather:S.maskSpec.feather};
    S.tool='polygon';
    redrawMask();
  });
  for(const [id,protect] of [['maskIn',false],['protectIn',true]]) bind(id,async()=>{
    const r = await call('choose_mask',S.baseId);
    commitUndo();
    if(protect) S.maskSpec.protect={binary:r.binary};
    else S.maskSpec={binary:r.binary,strokes:[],protect:S.maskSpec.protect,feather:S.maskSpec.feather};
    S.tool='brush';
    redrawMask();
  });
  bind('protectOff',()=>{commitUndo();delete S.maskSpec.protect;redrawMask();});
  bind('maskOut',async()=>{
    const m=await call('mask_details',S.baseId,{...S.maskSpec,limit:S.hintBox},true);
    toast('蒙版已保存，共 '+m.pixels+' 个像素','ok');
  });
  function draw(ctx,w,h) {
    const spec = S.maskSpec;
    $('polygon').classList.toggle('chosen',S.tool==='polygon');
    if (spec.polygon?.length) {
      ctx.save();ctx.strokeStyle='#0071e3';ctx.lineWidth=2;ctx.beginPath();
      for(const [x,y] of spec.polygon) ctx.lineTo(x*w/S.image.width,y*h/S.image.height);
      if(spec.polygon.length>=3) ctx.closePath();
      ctx.stroke();ctx.restore();
    }
    if(S.mock) return;
    const key=JSON.stringify([S.baseId,spec,S.hintBox]);
    if(lastMask!==key) {
      clearTimeout(timer);
      lastMask=key;
      overlay=null;
      timer=setTimeout(async()=>{
        try {
          const d=await call('mask_details',S.baseId,{...spec,limit:S.hintBox});
          const img=new Image();
          img.src=d.preview;
          await img.decode();
          if(key!==lastMask) return;
          overlay=img;
          $('maskInfo').textContent='授权 '+d.pixels.toLocaleString()+' 像素 · SHA-256 '+d.sha256.slice(0,10)+(spec.protect?' · 已扣除保护区':'');
          redrawMask();
        } catch(e) { if(key===lastMask) $('maskInfo').textContent=e.message; }
      },160);
    }
    if(overlay && !S.activeStroke && !S.dragRect) {
      ctx.clearRect(0,0,w,h);
      ctx.drawImage(overlay,0,0,w,h);
    }
  }

  function list(select,entries,value) {
    select.replaceChildren(...entries.map(([id,label])=>new Option(label,id)));
    if(entries.some(([id])=>id===value)) select.value=value;
  }
  const controls = {
    sigma_multiplier:['亮度降噪',0,1.5,.8],chroma_strength:['色度降噪',0,1,.4],
    restore:['纹理回填',0,1,.6],sharpen_weight:['锐化权重',0,1,.8],
    fine_gain:['细节增强',0,.6,.25],coarse_gain:['中尺度反差',0,.3,.1],
    fine_radius_px:['细节半径 px',.4,1.5,.75],coarse_radius_px:['中尺度半径 px',1,4,1.9]
  };
  const photoControls =
    '<fieldset id="photoSetup"><select id="photoMode" class="field"><option value="local">纯本地</option><option value="manual">专业手动</option><option value="smart">智能分析</option></select>'+
    '<div id="budgets" hidden><label>最多请求次数<input id="limit" type="number" min="0" max="3" value="3"></label>'+
    '<label>每次图片上限<input id="maxImages" type="number" min="0" max="30" value="20"></label>'+
    '<label>费用硬上限<input id="feeCap" type="number" placeholder="留空不限，填写后仅本地"></label></div>'+
    '<label>偏好<select id="intent" class="field"><option>自然保真</option><option>均衡增强</option></select></label>'+
    '<details id="parameters"><summary>参数与锁定</summary><p class="hint">勾选右侧可锁定参数。手动模式使用全部滑杆值。</p><div id="knobs"></div>'+
    '<label>历史预设<select id="presets" class="field"></select></label>'+
    '<div class="studio-row"><button class="btn quiet small" id="resetParams">重置</button><button class="btn quiet small" id="clearPrefs">清空历史</button></div></details>'+
    '<label><input type="checkbox" id="semantic"> 使用本机 SegFormer 模型</label>'+
    '<div class="studio-row"><button id="lock" class="btn ghost small">锁定区域 PNG</button><button class="btn quiet small" id="resetAreas">重选</button></div>'+
    '<p class="hint" id="regionInfo"></p><button id="sample" class="btn primary">分析与取样</button></fieldset>'+
    '<fieldset id="photoChoose" hidden><div id="sampleList"></div><div id="tileInfo"></div>'+
    '<label id="approval" hidden><input type="checkbox" id="approve"> 同意本轮通过 Codex CLI 向 ChatGPT 发送上述材料</label>'+
    '<button class="btn primary" id="trial">局部试算</button><div id="choicePanel" hidden>'+
    '<div class="studio-row" id="candidates"></div><label>同步放大<select id="zoomTile" class="field"><option value="1">100%</option><option value="2">200%</option></select></label>'+
    '<button class="btn ghost" id="review">在线复核候选</button>'+
    '<label><input id="remember" type="checkbox"> 记住手动选定的参数</label>'+
    '<button id="finish" class="btn primary">应用至全图</button><button id="batch" class="btn ghost">批量应用此参数</button></div>'+
    '<button class="btn quiet" id="restart">返回取样设置</button></fieldset>';
  async function openPhoto() {
    const n=open('摄影降噪与锐化','<div id="scene"><img alt="点击选择切片中心" id="sceneImg"></div>'+
      '<div id="tiles" hidden><div><img alt="原图"></div><div><img alt="候选"></div></div>',photoControls);
    $('sceneImg').src=active.preview;
    let area=S.hintBox?{bbox:S.hintBox}:{},points=[],key='O',index=0,smart=false;
    const note=()=>{$('regionInfo').textContent=(area.binary||area.bbox?'已锁定区域，上传预览会遮黑。':'未锁定区域。')+'手选 '+points.length+'/5，点击左图指定样本。';};
    note();
    say('本地模式不联网。所有候选均从同一版本计算，锁定区会保留原像素。');
    function setParams(p) {
      for(const [k,[label,min,max,value]] of Object.entries(controls)) {
        $(k).value=p[k]??value;
        $(k).oninput();
      }
    }
    for(const [k,[label,min,max]] of Object.entries(controls)) {
      $('knobs').insertAdjacentHTML('beforeend','<label>'+label+' <output id="v_'+k+'"></output><input id="fix_'+k+'" aria-label="锁定'+label+'" type="checkbox"><input type="range" id="'+k+'" min="'+min+'" max="'+max+'" step=".01"></label>');
      $(k).oninput=()=>{$('v_'+k).value=(+$(k).value).toFixed(2);};
    }
    setParams({});
    $('photoMode').onchange=()=>{
      smart=$('photoMode').value==='smart';
      $('budgets').hidden=!smart;
      $('parameters').open=$('photoMode').value==='manual';
    };
    $('intent').onchange=()=>setParams($('intent').selectedIndex?{restore:.48,fine_gain:.32,coarse_gain:.14}:{});
    $('resetParams').onclick=()=>{setParams({});all('#knobs input[type=checkbox]').forEach(e=>e.checked=false);};
    async function prefs(clear){
      if(S.mock)return;
      const r=await call('photo_preferences',clear);
      if(session!==n)return;
      list($('presets'),[['','选择记录'],...r.items.map((v,i)=>[String(i),v.scene+' · '+(i+1)])],'');
      $('presets').onchange=()=>{if($('presets').value!=='')setParams(r.items[+$('presets').value].params);};
    }
    prefs(false).catch(e=>say(e.message));
    bind('clearPrefs',()=>prefs(true));
    $('sceneImg').onclick=e=>{
      if(task||points.length>=5)return;
      const b=e.target.getBoundingClientRect();
      const x=(e.clientX-b.left)/b.width,y=(e.clientY-b.top)/b.height;
      points.push([x,y]);
      const pin=document.createElement('b');
      pin.style.left=(e.target.offsetLeft+x*b.width)+"px";pin.style.top=(e.target.offsetTop+y*b.height)+"px";pin.textContent=points.length;
      $('scene').append(pin);note();
    };
    $('resetAreas').onclick=()=>{area={};points=[];all('#scene b').forEach(e=>e.remove());note();};
    bind('lock',async()=>{const r=await call('choose_mask',active.id); if(session===n){area={binary:r.binary};note();}});
    const showTile=()=>{
      const item=samples.samples[index];
      const pair=all('#tiles img');
      $('scene').hidden=true;
      $('tiles').hidden=false;
      pair[0].src=item.png;
      pair[1].src=trial?.tiles[key][index].png||item.png;
      const size=+$('zoomTile').value;
      for(const im of pair) im.style.width=((item.box[2]-item.box[0])*size)+'px';
      const st=trial?.tiles[key][index];
      $('tileInfo').textContent=item.id+' '+item.kind+' · '+item.box.join(', ')+' · 亮度 σ '+item.stats.luma_sigma+
        ' · 色度 σ '+item.stats.chroma_sigma+(st?' · 梯度 '+item.stats.gradient+' → '+st.stats.gradient+(st.flag?' · 需复检':''):'');
      all('#sampleList button').forEach((b,i)=>b.classList.toggle('chosen',i===index));
      all('#candidates button').forEach(b=>b.classList.toggle('chosen',b.textContent===key));
    };
    for(const div of all('#tiles>div')) div.onscroll=()=>{
      const other=div.nextElementSibling||div.previousElementSibling;
      if(other.scrollLeft!==div.scrollLeft||other.scrollTop!==div.scrollTop)other.scrollTo(div.scrollLeft,div.scrollTop);
    };
    $('zoomTile').onchange=showTile;
    bind('sample',async()=>{
      const params={},locked_keys=[];
      for(const k in controls){params[k]=+$(k).value;if($('fix_'+k).checked)locked_keys.push(k);}
      const options={mode:$('photoMode').value,params,locked_keys,protect:area,points,semantic:$('semantic').checked,
        limit:smart?+$('limit').value:0,max_images:+$('maxImages').value,preference:$('intent').value,
        fee_cap:$('feeCap').value===''?null:+$('feeCap').value};
      say('正在测量原片…');
      const r=await call('photo_start',active.id,options);
      if(session!==n){call('photo_cancel',r.task_id);return;}
      samples=r; task=r.task_id; trial=null;
      $('sceneImg').src=r.preview;
      all('#scene b').forEach(e=>e.remove());
      $('photoSetup').hidden=true;
      $('photoChoose').hidden=false;
      $('approval').hidden=!smart||!r.limit||options.fee_cap!==null;
      for(const [i,item] of r.samples.entries()){
        const b=document.createElement('button');b.className='btn ghost small';b.textContent=item.id+' '+item.kind;
        b.onclick=()=>{index=i;showTile();};$('sampleList').append(b);
      }
      const c=r.capture||{};
      const capture=[c.iso&&'ISO '+c.iso,c.shutter_seconds&&c.shutter_seconds+' s',c.lens,c.jpeg_luma_quant_mean&&'JPEG 亮度量化均值 '+c.jpeg_luma_quant_mean].filter(Boolean);
      $('tileInfo').textContent=['噪声估计 σ '+r.sigma,r.samples.length+' 块',...capture].join(' · ')+'。点击切片检查原始像素。';
      say($('approval').hidden?'本地试算，不发送照片。':
        r.server+' · '+r.model+' · 将发送所示预览、非留出切片、统计与偏好。最多 '+r.limit+' 次请求，含重试。不勾选可仅本地试算。');
    });
    async function work(fn,...args){
      const id=task;
      const block=$('photoChoose');
      block.disabled=true;
      poll=setInterval(async()=>{
        try {const r=await call('photo_status',id);if(session===n)say(r.progress+' · 在线请求 '+r.used+'/'+r.limit);}catch{}
      },450);
      try {return await call(fn,id,...args);}
      finally {if(session===n)clearInterval(poll);block.disabled=false;}
    }
    function results(r){
      if(session!==n)return;
      trial=r;
      key=r.best;
      if(!r.review && r.reason) $('tileInfo').title=r.reason;
      $('approve').checked=false;
      $('trial').hidden=true;
      $('choicePanel').hidden=false;
      $('review').hidden=$('approval').hidden=!r.review;
      $('candidates').replaceChildren();
      for(const k in r.tiles){
        const b=document.createElement('button');b.className='btn ghost small';b.textContent=k;
        b.onclick=()=>{key=k;showTile();};$('candidates').append(b);
      }
      showTile();
      say(r.reason+' · 请求 '+r.used+'/'+r.limit+(r.review?' · 复核将向 '+samples.server+' 发送非留出位置的 '+r.comparison.join('、')+' 切片、统计和偏好。':' · O 为原图，左侧原图，右侧所选候选。'));
    }
    bind('trial',async()=>results(await work('photo_trial',$('approve').checked)));
    bind('review',async()=>{
      if(!$('approve').checked)throw Error('请先确认复核材料');
      results(await work('photo_review',true));
    });
    bind('batch',async()=>{
      const chosen=await call('batch_choose',task,key);
      if(session!==n || !window.confirm('将以当前参数在本地处理 '+chosen.count+' 张原片，每张独立测量。结果另存 PNG 到 '+chosen.folder+'。继续？')) return;
      const done=await work('batch_apply');
      if(session===n) say('已处理 '+done.done+' / '+done.count+'，详见 '+done.folder);
    });
    bind('finish',async()=>{
      if(key!=='O' && trial.tiles[key].some(s=>s.flag) && !window.confirm('部分切片未通过细节检查。仍要使用此候选处理全图吗？'))return;
      const r=await work('photo_finish',key,$('remember').checked);
      if(session!==n)return;
      if(r.keep_original){close();toast('已保留原图','ok');return;}
      await accept(r.result,n);
    });
    $('restart').onclick=()=>{close();openPhoto();};
  }
  all('.photo-tool').forEach(btn=>btn.onclick=()=>openPhoto().catch(e=>say(e.message)));
  bind('photoPick',async()=>{const r=await call('pick_image');applyImage(r.image);await openPhoto();});
  const fusion=window.setupFusion({S,call,bind,toast,applyImage,acceptResult:result=>{
    active=current();return accept(result,session);
  }});
  return {draw,fusion};
};
