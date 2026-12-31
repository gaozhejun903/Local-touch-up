/* LocalRetouch 局部修图 前端逻辑 */
(function () {
  'use strict';

  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  const clamp01 = (v) => Math.min(1, Math.max(0, v));
  const clone = (o) => JSON.parse(JSON.stringify(o));

  const S = {
    api: null,
    mock: false,
    config: null,
    state: 'empty',
    image: null,
    baseId: null,
    history: [],
    analysis: null,
    maskSpec: { bbox: null, strokes: [], feather: 0.012 },
    hintBox: null,
    tool: 'rect',
    brushSize: 0.06,
    colorMatch: true,
    poisson: false,
    result: null,
    comparePos: 0.5,
    busy: false,
    activeStroke: null,
    dragStart: null,
    dragRect: null,
    dragCompare: false,
    view: { w: 0, h: 0, dpr: 1 },
  };

  const el = {};
  function cacheEls() {
    [
      'ambient', 'modeChip', 'modeText', 'btnSettings', 'stepBar', 'thumbImg', 'photoName', 'photoDims',
      'historyList', 'btnReselect', 'stage', 'stageView', 'imageHolder', 'mainImg', 'maskCanvas', 'compareLayer',
      'beforeImg', 'compareLine', 'compareKnob', 'stageEmpty', 'dropCard', 'btnPick', 'stageLoading', 'loadingText',
      'toolPill', 'btnClearMask', 'brushRange', 'descInput', 'hintChip', 'btnClearHint', 'btnAnalyze', 'issueTag',
      'interpText', 'instrInput', 'featherRange', 'featherOut', 'chkColor', 'chkPoisson', 'btnGenerate',
      'btnRedescribe', 'resultNote', 'resultMode', 'resultElapsed', 'exportFmt', 'exportQuality', 'btnExport', 'btnNextFix',
      'btnDiscard', 'settingsModal', 'btnCloseSettings', 'cfgBase', 'cfgKey', 'cfgChat', 'cfgImage',
      'btnTest', 'testResult', 'btnSaveCfg', 'btnCancelCfg', 'toasts', 'btnClearMask',
      'btnFetchModels', 'fetchResult', 'chatModelList', 'imageModelList', 'stageHint', 'filmstrip', 'keyHint',
    ].forEach((id) => { el[id] = document.getElementById(id); });
    el.ctx = el.maskCanvas.getContext('2d');
    el.toolBtns = $$('.tool-btn[data-tool]');
  }

  /* ------------------------------ 提示 ------------------------------ */
  function toast(msg, kind) {
    const node = document.createElement('div');
    node.className = 'toast' + (kind ? ' ' + kind : '');
    node.textContent = msg;
    el.toasts.appendChild(node);
    const kill = () => {
      node.classList.add('out');
      setTimeout(() => node.remove(), 240);
    };
    setTimeout(kill, 3500);
  }

  /* ------------------------------ 预览桥（仅供无后端时做界面截图核验，?preview=1 启用） ------------------------------ */
  const SAMPLE = 'assets/sample.jpg';
  const MockBridge = (() => {
    let cfg = { base_url: 'https://relay.example.com/v1', chat_model: 'gpt-4o', image_model: 'gpt-image-1', has_key: true, key_source: 'config', env_key: '' };
    const images = { m_001: { id: 'm_001', name: 'sample.jpg', width: 1600, height: 1067, preview: SAMPLE, color_profile: 'sRGB', has_icc: false } };
    let fixCount = 0;
    const ok = (o) => Object.assign({ ok: true }, o);
    return {
      async bootstrap() { return ok({ version: '0.1.0-preview', config: clone(cfg) }); },
      async save_config(patch) {
        const p = patch || {};
        if (p.api_key) cfg.has_key = true;
        ['base_url', 'chat_model', 'image_model'].forEach((k) => { if (p[k]) cfg[k] = p[k]; });
        return ok({ config: clone(cfg) });
      },
      async test_connection() {
        return ok({ detail: '连接正常（界面预览数据）' });
      },
      async list_models() {
        return ok({ models: ['gpt-4o', 'gpt-4.1', 'gpt-4o-mini', 'gpt-5', 'o3', 'o4-mini', 'gpt-image-1', 'gpt-image-1-mini', 'dall-e-3', 'flux-kontext-pro', 'seedream-4'] });
      },
      async pick_image() { return ok({ image: clone(images.m_001) }); },
      async load_image_path() { return ok({ image: clone(images.m_001) }); },
      async import_image_dataurl(dataUrl, name) {
        return ok({ image: { id: 'm_001', name: name || 'photo.jpg', width: 1600, height: 1067, preview: dataUrl, color_profile: 'sRGB', has_icc: false } });
      },
      async analyze_problem(image_id, description, hint_box) {
        const bbox = Array.isArray(hint_box) && hint_box.length === 4
          ? hint_box.map((v) => clamp01(Number(v)))
          : [0.55, 0.52, 0.86, 0.82];
        return ok({
          analysis: {
            issue_type: '色块溢出',
            region_text: '右下角区域',
            bbox,
            interpretation: '右下角这片区域出现了青绿色偏色，和周围的暖色暮调接不上。只需要重画这一块，并把颜色向周围的水面与晚霞靠拢。',
            repair_instruction: 'Repaint only the masked area so it blends into the surrounding water and warm dusk tones. Remove the green-cyan color spill, and keep texture and lighting consistent with the nearby water surface.',
          },
        });
      },
      async generate(image_id, description, instruction, mask) {
        fixCount += 1;
        const id = 'm_' + String(fixCount + 1).padStart(3, '0');
        const preview = SAMPLE;
        const image = { id, name: 'sample_修复' + fixCount + '.jpg', width: 1600, height: 1067, preview, color_profile: 'sRGB', has_icc: false };
        images[id] = image;
        return ok({
          result: {
            image,
            parent_id: image_id,
            label: '修复 ' + fixCount,
            mode_used: 'masked_edit',
            elapsed_ms: 1240,
            note: '已调用中转站图像编辑接口（界面预览数据）',
          },
        });
      },
      async get_image(image_id) {
        if (images[image_id]) return ok({ image: clone(images[image_id]) });
        return ok({ image: clone(images.m_001) });
      },
      async export_image() { return ok({ path: 'D:\\示例导出\\LocalRetouch_修复1.png', color_profile: 'sRGB' }); },
      async export_image_path(image_id, path) { return ok({ path, color_profile: 'sRGB' }); },
      async app_info() { return ok({ version: '0.1.0-mock', config_dir: 'mock' }); },
    };
  })();

  /* 桌面端桥接未就绪时的兜底：明确报错，不静默退化到演示数据 */
  const BRIDGE_ERROR = '桌面桥接未就绪，请重启应用';
  const DeadBridge = (() => {
    const fail = async () => ({ ok: false, error: BRIDGE_ERROR });
    return {
      bootstrap: async () => ({ ok: false, error: BRIDGE_ERROR, config: { base_url: '', chat_model: '', image_model: '', mode: 'demo', has_key: false } }),
      save_config: fail, test_connection: fail, list_models: fail, pick_image: fail, load_image_path: fail,
      import_image_dataurl: fail, analyze_problem: fail, generate: fail, get_image: fail,
      export_image: fail, export_image_path: fail, app_info: fail,
    };
  })();

  /* ------------------------------ 桥接等待 ------------------------------ */
  function waitForRealApi(timeout) {
    return new Promise((resolve) => {
      if (window.pywebview && window.pywebview.api) { resolve(window.pywebview.api); return; }
      let done = false;
      const finish = (api) => { if (!done) { done = true; clearInterval(timer); clearTimeout(guard); resolve(api || null); } };
      window.addEventListener('pywebviewready', () => { if (window.pywebview && window.pywebview.api) finish(window.pywebview.api); });
      const timer = setInterval(() => { if (window.pywebview && window.pywebview.api) finish(window.pywebview.api); }, 60);
      const guard = setTimeout(() => finish((window.pywebview && window.pywebview.api) || null), timeout);
    });
  }

  /* ------------------------------ 状态与步骤 ------------------------------ */
  const STEP_OF = { empty: 0, describe: 1, analyzing: 1, confirm: 2, generating: 2, result: 3 };
  const HINT_OF = {
    empty: '拖入照片，或点击画布中间选择文件',
    describe: '可选：在画布上拖出大致范围，然后到右侧描述问题',
    analyzing: '正在分析问题，请稍候',
    confirm: '用左侧工具修整蒙版，再点右侧「开始修复」',
    generating: '正在重生成蒙版内的区域，请稍候',
    result: '拖动分隔线对比修复前后',
  };

  function updateStep() {
    const cur = STEP_OF[S.state] != null ? STEP_OF[S.state] : 0;
    $$('li', el.stepBar).forEach((li) => {
      const idx = Number(li.dataset.step);
      li.classList.toggle('active', idx === cur);
      li.classList.toggle('done', idx < cur);
    });
  }

  function applyConfigChips() {
    const c = S.config || {};
    const live = !!c.has_key;
    el.modeChip.classList.toggle('live', live);
    el.modeText.textContent = live ? '已连接' : '未配置';
    el.modeChip.title = live ? '已配置中转站，解析与重绘走接口' : '未填写中转站地址或 API Key，点击右上角设置填写';
  }

  function syncToolUi() {
    const isDescribe = S.state === 'describe';
    el.toolBtns.forEach((btn) => {
      const t = btn.dataset.tool;
      btn.classList.toggle('active', t === S.tool);
      btn.disabled = isDescribe && t !== 'rect';
    });
    el.btnClearMask.disabled = isDescribe;
    el.imageHolder.classList.toggle('tool-brush', S.tool === 'brush');
    el.imageHolder.classList.toggle('tool-erase', S.tool === 'erase');
  }

  function setState(st) {
    S.state = st;
    document.body.dataset.state = st;
    updateStep();

    const hasImage = !!S.image;
    el.stageEmpty.hidden = hasImage;
    el.imageHolder.hidden = !hasImage;
    el.filmstrip.hidden = !hasImage;
    if (el.stageHint) el.stageHint.textContent = HINT_OF[st] || '';

    const loading = st === 'analyzing' || st === 'generating';
    el.stageLoading.hidden = !loading;
    el.loadingText.textContent = st === 'analyzing' ? '正在理解问题' : '正在重生成蒙版区域';

    el.toolPill.hidden = !(hasImage && (st === 'describe' || st === 'confirm'));
    if (st === 'describe') S.tool = 'rect';
    syncToolUi();

    const isResult = st === 'result' && !!S.result;
    el.compareLayer.hidden = !isResult;
    if (isResult) {
      el.mainImg.src = S.result.image.preview;
      el.beforeImg.src = S.image.preview;
      updateCompare();
    } else if (hasImage) {
      el.mainImg.src = S.image.preview;
    }

    if (st === 'confirm' && S.analysis) {
      el.issueTag.textContent = S.analysis.issue_type || '局部问题';
      el.interpText.textContent = S.analysis.interpretation || '';
      if (document.activeElement !== el.instrInput) el.instrInput.value = S.analysis.repair_instruction || '';
    }
    if (isResult) {
      const r = S.result;
      el.resultNote.textContent = r.note || '只重画了蒙版区域，其余像素保持原样。';
      const modes = { masked_edit: '带蒙版编辑', prompt_only_fallback: '纯提示词退化', demo_local: '本地演示修补' };
      el.resultMode.textContent = modes[r.mode_used] || r.mode_used || '';
      el.resultElapsed.textContent = (r.elapsed_ms != null ? r.elapsed_ms + ' ms' : '');
    }

    layoutImage();
    redrawMask();
  }

  /* ------------------------------ 画布布局与蒙版绘制 ------------------------------ */
  function layoutImage() {
    if (!S.image) { el.imageHolder.hidden = true; return; }
    el.imageHolder.hidden = false;
    const vw = el.stageView.clientWidth;
    const vh = el.stageView.clientHeight;
    if (!vw || !vh) return;
    const availW = Math.max(80, vw - 4);
    const availH = Math.max(80, vh - 4);
    const ar = S.image.width / S.image.height || 1;
    let w = availW;
    let h = w / ar;
    if (h > availH) { h = availH; w = h * ar; }
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    el.imageHolder.style.width = w + 'px';
    el.imageHolder.style.height = h + 'px';
    el.maskCanvas.width = Math.round(w * dpr);
    el.maskCanvas.height = Math.round(h * dpr);
    el.maskCanvas.style.width = w + 'px';
    el.maskCanvas.style.height = h + 'px';
    S.view = { w, h, dpr };
    redrawMask();
  }

  function fillBox(ctx, b, w, h, color) {
    ctx.fillStyle = color;
    ctx.fillRect(b[0] * w, b[1] * h, (b[2] - b[0]) * w, (b[3] - b[1]) * h);
  }
  function strokeBox(ctx, b, w, h, color, lw, dash) {
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = lw;
    if (dash) ctx.setLineDash(dash);
    ctx.strokeRect(b[0] * w + 0.5, b[1] * h + 0.5, (b[2] - b[0]) * w - 1, (b[3] - b[1]) * h - 1);
    ctx.restore();
  }
  function drawStroke(ctx, st, w, h) {
    const erase = st.mode === 'erase';
    ctx.save();
    ctx.globalCompositeOperation = erase ? 'destination-out' : 'source-over';
    const color = erase ? 'rgba(0,0,0,1)' : 'rgba(10,132,255,0.36)';
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = Math.max(1, st.size * Math.min(w, h));
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    const pts = st.points.map((p) => [p[0] * w, p[1] * h]);
    if (pts.length === 1) {
      ctx.beginPath();
      ctx.arc(pts[0][0], pts[0][1], ctx.lineWidth / 2, 0, Math.PI * 2);
      ctx.fill();
    } else {
      ctx.beginPath();
      ctx.moveTo(pts[0][0], pts[0][1]);
      for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i][0], pts[i][1]);
      ctx.stroke();
    }
    ctx.restore();
  }

  function redrawMask() {
    const { w, h, dpr } = S.view;
    if (!w || !h) return;
    const ctx = el.ctx;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const showMask = S.state === 'confirm' || S.state === 'generating';
    const showHint = S.state === 'describe' || S.state === 'analyzing';

    if (showHint && S.hintBox) {
      fillBox(ctx, S.hintBox, w, h, 'rgba(10,132,255,0.10)');
      strokeBox(ctx, S.hintBox, w, h, 'rgba(255,255,255,0.95)', 1.5, [6, 5]);
    }

    if (showMask) {
      if (S.maskSpec.bbox) fillBox(ctx, S.maskSpec.bbox, w, h, 'rgba(10,132,255,0.36)');
      const strokes = S.activeStroke ? S.maskSpec.strokes.concat([S.activeStroke]) : S.maskSpec.strokes;
      strokes.forEach((st) => drawStroke(ctx, st, w, h));
      if (S.maskSpec.bbox) strokeBox(ctx, S.maskSpec.bbox, w, h, 'rgba(255,255,255,0.95)', 1.5);
    }

    if (S.dragRect) {
      fillBox(ctx, S.dragRect, w, h, 'rgba(10,132,255,0.14)');
      strokeBox(ctx, S.dragRect, w, h, 'rgba(0,113,227,0.9)', 1.2, [5, 4]);
    }
  }

  /* ------------------------------ 画布指针交互 ------------------------------ */
  function normPoint(e) {
    const r = el.imageHolder.getBoundingClientRect();
    return [clamp01((e.clientX - r.left) / r.width), clamp01((e.clientY - r.top) / r.height)];
  }
  function normRect(a, b) {
    return [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])];
  }

  function updateCompareFromEvent(e) {
    const r = el.imageHolder.getBoundingClientRect();
    S.comparePos = clamp01((e.clientX - r.left) / r.width);
    updateCompare();
  }
  function updateCompare() {
    const p = clamp01(S.comparePos);
    el.beforeImg.style.clipPath = 'inset(0 ' + ((1 - p) * 100).toFixed(2) + '% 0 0)';
    el.compareLine.style.left = (p * 100).toFixed(2) + '%';
    el.compareKnob.style.left = (p * 100).toFixed(2) + '%';
    el.compareKnob.setAttribute('aria-valuenow', String(Math.round(p * 100)));
  }

  function onHolderDown(e) {
    if (e.button !== undefined && e.button !== 0) return;
    if (S.busy) return;
    if (S.state === 'result') {
      S.dragCompare = true;
      try { el.imageHolder.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
      updateCompareFromEvent(e);
      e.preventDefault();
      return;
    }
    if (S.state !== 'describe' && S.state !== 'confirm') return;
    const tool = S.state === 'describe' ? 'rect' : S.tool;
    const pt = normPoint(e);
    if (tool === 'rect') {
      S.dragStart = pt;
      S.dragRect = null;
    } else {
      S.activeStroke = { mode: tool === 'brush' ? 'add' : 'erase', size: S.brushSize, points: [pt] };
    }
    try { el.imageHolder.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
    e.preventDefault();
    redrawMask();
  }

  function onHolderMove(e) {
    if (S.dragCompare) { updateCompareFromEvent(e); return; }
    if (S.dragStart) {
      S.dragRect = normRect(S.dragStart, normPoint(e));
      redrawMask();
      return;
    }
    if (S.activeStroke) {
      const pt = normPoint(e);
      const pts = S.activeStroke.points;
      const last = pts[pts.length - 1];
      if (Math.hypot(pt[0] - last[0], pt[1] - last[1]) > 0.0025) {
        pts.push(pt);
        redrawMask();
      }
    }
  }

  function onHolderUp() {
    if (S.dragCompare) { S.dragCompare = false; return; }
    if (S.dragStart) {
      const r = S.dragRect;
      S.dragStart = null;
      S.dragRect = null;
      if (r && r[2] - r[0] > 0.004 && r[3] - r[1] > 0.004) {
        if (S.state === 'describe') {
          S.hintBox = r;
          el.hintChip.hidden = false;
        } else if (S.state === 'confirm') {
          S.maskSpec.bbox = r;
          S.maskSpec.strokes = [];
          if (S.analysis) S.analysis.bbox = r.slice();
        }
      }
      redrawMask();
      return;
    }
    if (S.activeStroke) {
      const st = S.activeStroke;
      S.activeStroke = null;
      if (st.points.length) S.maskSpec.strokes.push(st);
      redrawMask();
    }
  }

  /* ------------------------------ 左侧栏与历史 ------------------------------ */
  function renderHistory() {
    el.historyList.innerHTML = '';
    if (!S.history.length) {
      const li = document.createElement('li');
      li.className = 'history-empty';
      li.textContent = '还没有版本';
      el.historyList.appendChild(li);
      return;
    }
    const currentId = S.result ? S.result.image.id : (S.image ? S.image.id : null);
    S.history.forEach((item) => {
      const li = document.createElement('li');
      li.classList.toggle('current', item.id === currentId);
      li.tabIndex = 0;
      li.setAttribute('role', 'button');
      const img = document.createElement('img');
      img.src = item.preview;
      img.alt = '';
      const box = document.createElement('div');
      const lab = document.createElement('div');
      lab.className = 'h-label';
      lab.textContent = item.label || '版本';
      const sub = document.createElement('div');
      sub.className = 'h-sub';
      sub.textContent = item.id === (S.history[0] && S.history[0].id) ? '基准' : (item.width + ' × ' + item.height);
      box.appendChild(lab);
      box.appendChild(sub);
      li.appendChild(img);
      li.appendChild(box);
      const go = () => onHistoryClick(item.id);
      li.addEventListener('click', go);
      li.addEventListener('keydown', (ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); go(); } });
      el.historyList.appendChild(li);
    });
  }

  function renderLeft() {
    if (!S.image) {
      el.thumbImg.hidden = true;
      el.thumbImg.removeAttribute('src');
      el.photoName.textContent = '未选择照片';
      el.photoDims.textContent = '0 × 0';
      return;
    }
    el.thumbImg.hidden = false;
    el.thumbImg.src = S.image.preview;
    el.photoName.textContent = S.image.name || '未命名';
    el.photoName.title = S.image.name || '';
    el.photoDims.textContent = S.image.width + ' × ' + S.image.height + (S.image.color_profile ? ' · ' + S.image.color_profile : '');
  }

  function pushHistory(imageLike, label, parentId) {
    if (S.history.some((h) => h.id === imageLike.id)) return;
    S.history.push({
      id: imageLike.id,
      name: imageLike.name || (S.image && S.image.name) || 'image',
      width: imageLike.width,
      height: imageLike.height,
      preview: imageLike.preview,
      color_profile: imageLike.color_profile || (S.image && S.image.color_profile) || '',
      has_icc: !!(imageLike.has_icc != null ? imageLike.has_icc : (S.image && S.image.has_icc)),
      label: label || '修复',
      parent_id: parentId || null,
    });
    renderHistory();
  }

  function applyImage(img) {
    S.image = { id: img.id, name: img.name, width: img.width, height: img.height, preview: img.preview, color_profile: img.color_profile || '', has_icc: !!img.has_icc };
    S.baseId = img.id;
    S.history = [];
    S.analysis = null;
    S.result = null;
    S.hintBox = null;
    S.maskSpec = { bbox: null, strokes: [], feather: 0.012 };
    S.tool = 'rect';
    S.comparePos = 0.5;
    S.activeStroke = null;
    S.dragStart = null;
    S.dragRect = null;
    el.descInput.value = '';
    el.instrInput.value = '';
    el.featherRange.value = '0.012';
    el.featherOut.textContent = '0.012';
    el.chkColor.checked = true;
    el.chkColor.disabled = false;
    el.chkPoisson.checked = false;
    S.colorMatch = true;
    S.poisson = false;
    el.hintChip.hidden = true;
    pushHistory(S.image, '原图', null);
    el.ambient.style.backgroundImage = 'url("' + img.preview + '")';
    el.ambient.classList.add('on');
    renderLeft();
    setState('describe');
  }

  function resetRound() {
    S.analysis = null;
    S.hintBox = null;
    S.maskSpec = { bbox: null, strokes: [], feather: 0.012 };
    S.tool = 'rect';
    S.activeStroke = null;
    S.dragStart = null;
    S.dragRect = null;
    el.hintChip.hidden = true;
    el.featherRange.value = '0.012';
    el.featherOut.textContent = '0.012';
  }

  function onHistoryClick(id) {
    if (S.busy) return;
    if (S.state === 'analyzing' || S.state === 'generating') return;
    const curId = S.result ? S.result.image.id : (S.image ? S.image.id : null);
    if (id === curId && !S.result) return;
    const item = S.history.find((h) => h.id === id);
    if (!item) return;
    S.image = { id: item.id, name: item.name, width: item.width, height: item.height, preview: item.preview, color_profile: item.color_profile || '', has_icc: !!item.has_icc };
    S.baseId = item.id;
    S.result = null;
    resetRound();
    el.ambient.style.backgroundImage = 'url("' + item.preview + '")';
    renderLeft();
    setState('describe');
  }

  /* ------------------------------ 动作：选图 / 分析 / 生成 / 导出 ------------------------------ */
  async function pickImage() {
    if (S.busy) return;
    try {
      const r = await S.api.pick_image();
      if (!r || r.canceled) return;
      if (!r.ok) { toast(r.error || '无法读取图片', 'error'); return; }
      applyImage(r.image);
      toast('已载入 ' + r.image.name, 'ok');
    } catch (e) {
      toast('读取图片失败：' + (e && e.message ? e.message : e), 'error');
    }
  }

  async function onAnalyze() {
    if (S.busy) return;
    if (!S.config || !S.config.has_key) {
      toast('请先在设置中填写中转站地址与 API Key', 'error');
      openSettings();
      return;
    }
    const desc = el.descInput.value.trim();
    if (!desc) {
      toast('请先描述要修改的问题', 'error');
      el.descInput.focus();
      return;
    }
    if (!S.baseId) return;
    S.busy = true;
    setState('analyzing');
    try {
      const r = await S.api.analyze_problem(S.baseId, desc, S.hintBox);
      if (!r || !r.ok) {
        toast((r && r.error) || '分析失败', 'error');
        setState('describe');
        return;
      }
      S.analysis = r.analysis;
      S.maskSpec = { bbox: r.analysis.bbox.slice(), strokes: [], feather: 0.012 };
      S.tool = 'rect';
      el.featherRange.value = '0.012';
      el.featherOut.textContent = '0.012';
      setState('confirm');
    } catch (e) {
      toast('分析失败：' + (e && e.message ? e.message : e), 'error');
      setState('describe');
    } finally {
      S.busy = false;
    }
  }

  async function onGenerate() {
    if (S.busy) return;
    if (!S.baseId) return;
    if (!S.config || !S.config.has_key) {
      toast('请先在设置中填写中转站地址与 API Key', 'error');
      openSettings();
      return;
    }
    if (!S.maskSpec.bbox && (!S.maskSpec.strokes || !S.maskSpec.strokes.length)) {
      toast('蒙版为空，请先框选或涂抹要修改的区域', 'error');
      return;
    }
    const description = el.descInput.value.trim();
    const instruction = el.instrInput.value.trim();
    S.busy = true;
    setState('generating');
    try {
      const r = await S.api.generate(S.baseId, description, instruction, {
        bbox: S.maskSpec.bbox,
        strokes: S.maskSpec.strokes,
        feather: Number(el.featherRange.value),
      }, S.colorMatch, S.poisson);
      if (!r || !r.ok) {
        toast((r && r.error) || '修复失败', 'error');
        setState('confirm');
        return;
      }
      S.result = r.result;
      S.comparePos = 0.6;
      pushHistory(r.result.image, r.result.label || '修复', S.baseId);
      setState('result');
      toast('修复完成', 'ok');
    } catch (e) {
      toast('修复失败：' + (e && e.message ? e.message : e), 'error');
      setState('confirm');
    } finally {
      S.busy = false;
    }
  }

  async function onExport() {
    if (S.busy) return;
    const id = (S.state === 'result' && S.result) ? S.result.image.id : S.baseId;
    if (!id) return;
    const fmt = el.exportFmt.value;
    const quality = fmt === 'jpeg' ? Number(el.exportQuality.value) : 95;
    S.busy = true;
    el.btnExport.classList.add('loading');
    el.btnExport.disabled = true;
    try {
      const r = await S.api.export_image(id, fmt, quality);
      if (!r || r.canceled) return;
      if (!r.ok) { toast(r.error || '导出失败', 'error'); return; }
      toast('已导出：' + r.path + (r.color_profile ? '（按原图色彩配置 ' + r.color_profile + ' 输出）' : ''), 'ok');
    } catch (e) {
      toast('导出失败：' + (e && e.message ? e.message : e), 'error');
    } finally {
      S.busy = false;
      el.btnExport.classList.remove('loading');
      el.btnExport.disabled = false;
    }
  }

  function onNextFix() {
    if (S.busy || !S.result) return;
    const ri = S.result.image;
    S.image = { id: ri.id, name: ri.name, width: ri.width, height: ri.height, preview: ri.preview, color_profile: ri.color_profile || (S.image && S.image.color_profile) || '', has_icc: !!(ri.has_icc != null ? ri.has_icc : (S.image && S.image.has_icc)) };
    S.baseId = ri.id;
    S.result = null;
    resetRound();
    el.descInput.value = '';
    S.comparePos = 0.5;
    el.ambient.style.backgroundImage = 'url("' + ri.preview + '")';
    renderLeft();
    renderHistory();
    setState('describe');
  }

  function onDiscard() {
    if (S.busy || !S.result) return;
    S.result = null;
    resetRound();
    renderHistory();
    setState('describe');
  }

  /* ------------------------------ 设置 ------------------------------ */
  function openSettings() {
    const c = S.config || {};
    el.cfgBase.value = c.base_url || '';
    el.cfgChat.value = c.chat_model || '';
    el.cfgImage.value = c.image_model || '';
    el.cfgKey.value = '';
    const fromEnv = c.key_source === 'env';
    el.cfgKey.disabled = fromEnv;
    el.keyHint.hidden = !fromEnv;
    if (fromEnv) {
      el.cfgKey.placeholder = '已通过环境变量 ' + (c.env_key || 'LOCALRETOUCH_API_KEY') + ' 设置';
      el.keyHint.textContent = '当前 API Key 由环境变量 ' + (c.env_key || 'LOCALRETOUCH_API_KEY') + ' 提供，软件不会把它写入本地配置文件，也不允许在这里覆盖。';
    } else {
      el.cfgKey.placeholder = c.has_key ? '已保存，留空保持不变' : '填入你的 Key';
    }
    el.testResult.textContent = '';
    el.testResult.className = 'test-result';
    el.fetchResult.textContent = '从当前中转站拉取可用模型列表';
    el.fetchResult.className = 'test-result';
    el.chatModelList.innerHTML = '';
    el.imageModelList.innerHTML = '';
    el.settingsModal.hidden = false;
    el.cfgBase.focus();
  }
  function closeSettings() { el.settingsModal.hidden = true; }

  function classifyModels(list) {
    const chat = [];
    const image = [];
    const IMAGE_RE = /(image|dall-?e|flux|seedream|imagen|banana|sdxl|stable-?diffusion|midjourney|kolors|wanx|recraft|ideogram|cogview)/i;
    list.forEach((id) => { (IMAGE_RE.test(id) ? image : chat).push(id); });
    if (!image.length) image.push.apply(image, list.slice(0, Math.min(3, list.length)));
    if (!chat.length) chat.push.apply(chat, list.slice(0, Math.min(3, list.length)));
    return { chat, image };
  }

  function fillDatalist(dl, items) {
    dl.innerHTML = '';
    items.forEach((m) => {
      const opt = document.createElement('option');
      opt.value = m;
      dl.appendChild(opt);
    });
  }

  async function onFetchModels() {
    el.btnFetchModels.disabled = true;
    el.fetchResult.className = 'test-result';
    el.fetchResult.textContent = '正在获取…';
    try {
      const r = await S.api.list_models(el.cfgBase.value.trim(), el.cfgKey.value.trim());
      if (!r || !r.ok) {
        el.fetchResult.className = 'test-result err';
        el.fetchResult.textContent = (r && r.error) || '获取失败';
        return;
      }
      const models = Array.isArray(r.models) ? r.models : [];
      if (!models.length) {
        el.fetchResult.className = 'test-result err';
        el.fetchResult.textContent = '中转站没有返回可用模型';
        return;
      }
      const grouped = classifyModels(models);
      fillDatalist(el.chatModelList, grouped.chat);
      fillDatalist(el.imageModelList, grouped.image);
      el.fetchResult.className = 'test-result ok';
      el.fetchResult.textContent = '已获取 ' + models.length + ' 个模型，点模型输入框选择';
      el.fetchResult.title = models.join(', ');
    } catch (e) {
      el.fetchResult.className = 'test-result err';
      el.fetchResult.textContent = '获取失败：' + (e && e.message ? e.message : e);
    } finally {
      el.btnFetchModels.disabled = false;
    }
  }

  async function onSaveConfig() {
    const patch = {
      base_url: el.cfgBase.value.trim(),
      chat_model: el.cfgChat.value.trim(),
      image_model: el.cfgImage.value.trim(),
    };
    const key = el.cfgKey.disabled ? '' : el.cfgKey.value.trim();
    if (key) patch.api_key = key;
    try {
      const r = await S.api.save_config(patch);
      if (!r || !r.ok) { toast((r && r.error) || '保存失败', 'error'); return; }
      S.config = r.config;
      applyConfigChips();
      toast('设置已保存', 'ok');
      closeSettings();
    } catch (e) {
      toast('保存失败：' + (e && e.message ? e.message : e), 'error');
    }
  }

  async function onTestConnection() {
    el.btnTest.disabled = true;
    el.testResult.className = 'test-result';
    el.testResult.textContent = '正在测试…';
    try {
      const r = await S.api.test_connection();
      const okFlag = !!(r && r.ok);
      el.testResult.className = 'test-result ' + (okFlag ? 'ok' : 'err');
      el.testResult.textContent = (r && r.detail) || (okFlag ? '连接正常' : '连接失败');
    } catch (e) {
      el.testResult.className = 'test-result err';
      el.testResult.textContent = '连接失败：' + (e && e.message ? e.message : e);
    } finally {
      el.btnTest.disabled = false;
    }
  }

  /* ------------------------------ 拖放与绑定 ------------------------------ */
  function readFileAsDataURL(file) {
    return new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => resolve(fr.result);
      fr.onerror = () => reject(new Error('读取文件失败'));
      fr.readAsDataURL(file);
    });
  }

  async function handleDroppedFile(file) {
    if (!file) return;
    if (file.type && !file.type.startsWith('image/')) { toast('请拖入图片文件', 'error'); return; }
    try {
      const dataUrl = await readFileAsDataURL(file);
      const r = await S.api.import_image_dataurl(dataUrl, file.name);
      if (!r || !r.ok) { toast((r && r.error) || '导入失败', 'error'); return; }
      applyImage(r.image);
      toast('已载入 ' + r.image.name, 'ok');
    } catch (e) {
      toast('导入失败：' + (e && e.message ? e.message : e), 'error');
    }
  }

  function bindEvents() {
    el.btnSettings.addEventListener('click', openSettings);
    el.btnCloseSettings.addEventListener('click', closeSettings);
    el.btnCancelCfg.addEventListener('click', closeSettings);
    el.btnSaveCfg.addEventListener('click', onSaveConfig);
    el.btnTest.addEventListener('click', onTestConnection);
    el.btnFetchModels.addEventListener('click', onFetchModels);
    el.settingsModal.addEventListener('mousedown', (e) => { if (e.target === el.settingsModal) closeSettings(); });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && !el.settingsModal.hidden) { closeSettings(); return; }
      const tag = (e.target && e.target.tagName ? e.target.tagName : '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
      if (S.state !== 'confirm') return;
      if (e.key === '[' || e.key === ']') {
        // 快捷键：[/] 调整笔径，和 IOPaint 一致
        const v = Math.min(0.2, Math.max(0.02, S.brushSize + (e.key === ']' ? 0.01 : -0.01)));
        S.brushSize = Math.round(v * 100) / 100;
        el.brushRange.value = String(S.brushSize);
        e.preventDefault();
      }
    });

    el.stepBar.addEventListener('click', (e) => {
      const li = e.target.closest ? e.target.closest('li[data-step]') : null;
      if (!li || !li.classList.contains('done')) return;
      if (S.busy || S.state === 'analyzing' || S.state === 'generating') return;
      const idx = Number(li.dataset.step);
      const cur = STEP_OF[S.state] != null ? STEP_OF[S.state] : 0;
      if (idx >= cur) return;
      if (idx === 0) { pickImage(); return; }
      if (idx === 1) {
        if (S.result) { S.result = null; renderHistory(); }
        resetRound();
        setState('describe');
        return;
      }
      if (idx === 2 && S.state === 'result' && S.analysis) {
        S.result = null;
        renderHistory();
        setState('confirm');
      }
    });

    el.btnPick.addEventListener('click', (e) => { e.stopPropagation(); pickImage(); });
    el.dropCard.addEventListener('click', pickImage);
    el.dropCard.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pickImage(); } });
    el.btnReselect.addEventListener('click', pickImage);

    el.stage.addEventListener('dragover', (e) => { e.preventDefault(); el.stage.classList.add('dragover'); });
    el.stage.addEventListener('dragleave', (e) => { if (!el.stage.contains(e.relatedTarget)) el.stage.classList.remove('dragover'); });
    el.stage.addEventListener('drop', (e) => {
      e.preventDefault();
      el.stage.classList.remove('dragover');
      const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      handleDroppedFile(file);
    });

    el.btnAnalyze.addEventListener('click', onAnalyze);
    el.btnGenerate.addEventListener('click', onGenerate);
    el.btnRedescribe.addEventListener('click', () => { resetRound(); setState('describe'); });
    el.btnExport.addEventListener('click', onExport);
    el.btnNextFix.addEventListener('click', onNextFix);
    el.btnDiscard.addEventListener('click', onDiscard);

    el.btnClearHint.addEventListener('click', () => { S.hintBox = null; el.hintChip.hidden = true; redrawMask(); });
    el.btnClearMask.addEventListener('click', () => {
      S.maskSpec.bbox = null;
      S.maskSpec.strokes = [];
      S.activeStroke = null;
      redrawMask();
    });

    el.toolBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        if (btn.disabled) return;
        S.tool = btn.dataset.tool;
        syncToolUi();
      });
    });

    el.featherRange.addEventListener('input', () => {
      const v = Number(el.featherRange.value);
      S.maskSpec.feather = v;
      el.featherOut.textContent = v.toFixed(3);
    });
    el.chkColor.addEventListener('change', () => { S.colorMatch = el.chkColor.checked; });
    el.chkPoisson.addEventListener('change', () => {
      S.poisson = el.chkPoisson.checked;
      el.chkColor.disabled = S.poisson;
      if (S.poisson) { el.chkColor.checked = false; S.colorMatch = false; }
      else { el.chkColor.checked = true; S.colorMatch = true; }
    });
    el.brushRange.addEventListener('input', () => { S.brushSize = Number(el.brushRange.value); });
    el.exportFmt.addEventListener('change', () => { el.exportQuality.disabled = el.exportFmt.value !== 'jpeg'; });

    el.imageHolder.addEventListener('pointerdown', onHolderDown);
    el.imageHolder.addEventListener('pointermove', onHolderMove);
    el.imageHolder.addEventListener('pointerup', onHolderUp);
    el.imageHolder.addEventListener('pointercancel', onHolderUp);
    el.compareKnob.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowLeft') { S.comparePos = clamp01(S.comparePos - 0.03); updateCompare(); e.preventDefault(); }
      if (e.key === 'ArrowRight') { S.comparePos = clamp01(S.comparePos + 0.03); updateCompare(); e.preventDefault(); }
    });

    if (window.ResizeObserver) {
      const ro = new ResizeObserver(() => layoutImage());
      ro.observe(el.stageView);
    }
    window.addEventListener('resize', layoutImage);
  }

  /* ------------------------------ 启动与演示直达 ------------------------------ */
  async function previewState(params) {
    const st = params.get('state') || 'empty';
    if (st === 'empty') { setState('empty'); return; }
    const r = await S.api.load_image_path('assets/sample.jpg');
    if (!r || !r.ok) { setState('empty'); return; }
    applyImage(r.image);
    const desc = '右下角这块颜色溢出了，边缘发绿';
    el.descInput.value = desc;
    if (st === 'describe') return;

    const a = await S.api.analyze_problem(S.baseId, desc, null);
    if (!a || !a.ok) return;
    S.analysis = a.analysis;
    S.maskSpec = { bbox: a.analysis.bbox.slice(), strokes: [], feather: 0.012 };
    S.tool = 'rect';
    setState('confirm');
    if (st === 'confirm') return;

    const g = await S.api.generate(S.baseId, desc, S.analysis.repair_instruction, {
      bbox: S.maskSpec.bbox, strokes: [], feather: 0.012,
    }, true, false);
    if (g && g.ok) {
      S.result = g.result;
      S.comparePos = 0.56;
      pushHistory(g.result.image, g.result.label, S.baseId);
      setState('result');
    }
  }

  async function boot() {
    cacheEls();
    bindEvents();
    const params = new URLSearchParams(location.search);
    const forceMock = params.get('preview') === '1';

    let api = null;
    if (!forceMock) api = await waitForRealApi(4000);
    let dead = false;
    if (!api) {
      if (forceMock) { S.mock = true; api = MockBridge; }
      else { dead = true; api = DeadBridge; }
    }
    S.api = api;

    let boot = null;
    try { boot = await api.bootstrap(); } catch (e) { boot = { ok: false, error: String(e) }; }
    if (boot && boot.ok) S.config = boot.config;
    else S.config = { base_url: '', chat_model: '', image_model: '', mode: 'demo', has_key: false };
    applyConfigChips();
    if (dead) {
      el.modeChip.classList.remove('live');
      el.modeText.textContent = '未连接';
      toast(BRIDGE_ERROR, 'error');
    }
    window.__lrBridge = dead ? 'dead' : (S.mock ? 'mock' : 'real');
    window.__lrVersion = (boot && boot.version) || '';

    if (forceMock) {
      await previewState(params);
      if (params.get('settings') === '1') openSettings();
    } else {
      setState('empty');
      if (params.get('settings') === '1') openSettings();
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
