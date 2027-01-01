/* Automatic review is opt-in on the cloud route. Never switch engines on error. */
window.setupAutomation = function({S,call}) {
  const $=id=>document.getElementById(id);
  const route=$('route'), env=$('psEnvInfo');
  const selected=()=>route.value==='localPS'||(route.value==='cloud'&&$('autoCloud').checked);
  let serial=0;
  async function sync() {
    const token=++serial;
    $('psAutomatic').hidden=!selected();
    if(!selected())return;
    const local=route.value==='localPS';
    $('psMatchLabel').hidden=!local;
    if(!local){
      env.textContent='Adobe 生成素材，本地 CPU 对齐并融合。会将成片预览发送给 Codex 核验。';
      return;
    }
    env.textContent='正在检测本机 Photoshop…';
    try {
      const state=await call('photoshop_status');
      if(token===serial)env.textContent=state.available?'本机 Photoshop 已就绪。补丁生成和 AI 核验仍需联网。':state.detail;
    } catch(e){if(token===serial)env.textContent=e.message;}
  }

  function consent(cloud) {
    const dialog=document.createElement('dialog');
    dialog.className='remote-dialog';
    dialog.innerHTML=`<h2>${cloud?'Adobe 云端':'本机 Photoshop'} · 自动核验</h2>
      <p>${cloud?'参考裁片和指令发送至 Adobe，素材可能保存在云端。未标记 ICC 的回传按 sRGB 解释。':'Codex 生成补丁，本机 Photoshop 负责融合。'} 修复前后裁片、蒙版、全图预览和要求将交给 Codex 核验。</p>
      <p>仅在蒙版内写入。核验最多两轮，可能消耗${cloud?' Adobe 和':''} Codex 额度。</p>
      ${cloud?'<label class="ps-choice"><input id="psRetry" type="checkbox"> 核验不通过时允许再生成一次 Adobe 补丁</label>':'<p>核验不通过时最多再生成一次补丁。</p>'}
      <footer><button class="btn ghost" id="psBack">返回</button><button class="btn primary" id="psSend">确认并开始</button></footer>`;
    document.body.append(dialog);
    return new Promise(resolve=>{
      dialog.onclose=()=>{
        const retry=cloud&&$('psRetry').checked;
        dialog.remove();
        resolve(dialog.returnValue==='start'?{retry}:null);
      };
      $('psBack').onclick=()=>dialog.close();
      $('psSend').onclick=()=>dialog.close('start');
      dialog.showModal();
    });
  }

  async function run(iid,spec,description,instruction) {
    const cloud=route.value==='cloud';
    if(!description&&!instruction)throw Error('请先填写修复指令');
    const width=$('psWidth');
    if(!width.checkValidity())throw Error('羽化宽度需为 0 至 128 的整数');
    if(!cloud){
      const state=await call('photoshop_status');
      if(!state.available)throw Error(state.detail);
    }
    const granted=await consent(cloud);
    if(!granted)return null;
    const options={backend:cloud?'cloud':'local', allow_cloud:cloud, assume_srgb:cloud, allow_retry:granted.retry,
      feather_width:width.value===''?null:+width.value,color_match:!cloud&&$('psMatch').checked};
    const {job_id:id}=await call('unified_start',iid,spec,description,instruction,options);
    const cancel=$('psCancel'),panel=$('psProgress');
    let closed=false, pending=false;
    panel.hidden=false;
    cancel.disabled=false;
    const show=text=>{$('psStage').textContent=text;$('loadingText').textContent=text;};
    show('准备局部补丁…');
    const timer=setInterval(async()=>{
      if(pending||cancel.disabled)return;
      pending=true;
      try{
        const info=await call('unified_status',id);
        if(!closed&&!cancel.disabled)show((info.round?'第 '+info.round+' 轮 · ':'')+info.message);
      } catch {} finally {pending=false;}
    },750);
    cancel.onclick=async()=>{
      cancel.disabled=true;
      show('正在取消，已发出的请求可能继续执行…');
      try{await call('unified_cancel',id);}catch(e){if(!closed){cancel.disabled=false;show(e.message);}}
    };
    try{
      const reply=await S.api.unified_run(id);
      return reply?.code==='cancelled'?null:reply;
    } finally{
      closed=true;clearInterval(timer);panel.hidden=true;cancel.onclick=null;
    }
  }

  function result(v) {
    const details=$('psReview'), list=$('psRounds');
    list.replaceChildren();
    details.hidden=!v?.rounds?.length;
    if(details.hidden)return;
    details.open=false;
    const last=v.rounds[v.rounds.length-1];
    if(!v.passed){
      const reason=v.retry_error?'第二次生成失败，保留首轮候选':
        !last.ai?.available?'视觉核验不可用':last.ai.issue_type&&last.ai.issue_type!=='无'?
        last.ai.issue_type:'请放大检查边缘与纹理';
      $('resultNote').textContent=reason.slice(0,110);
    }
    details.querySelector('summary').textContent=(v.passed?'核验通过':'待人工复核')+' · '+v.rounds.length+' 轮';
    if(v.retry_error){
      const error=document.createElement('p');
      error.className='hint';
      error.textContent=v.retry_error;
      list.append(error);
    }
    for(const r of v.rounds){
      const row=document.createElement('p');
      row.className='hint';
      const ai=r.ai?.available?(r.ai.requirements_met?'目标达成':'目标未达成'):'视觉核验不可用';
      const candidate=r.photoshop?.candidate;
      row.textContent=['第 '+r.round+' 轮',candidate?'融合 '+candidate:'',r.local.smooth?'接缝通过':'请检查接缝',ai,
        r.patch.reused?'复评同一候选':'',r.photoshop?.untagged?'补丁按 sRGB 解释':''].filter(Boolean).join(' · ');
      for(const text of r.failure_reasons||[]){
        row.append(document.createElement('br'),document.createTextNode(text));
      }
      list.append(row);
    }
  }
  return {selected,sync,run,result};
};
