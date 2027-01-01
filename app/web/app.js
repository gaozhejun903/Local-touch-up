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
    edits: [],
    qa: [],
    comparePos: 0.5,
    busy: false,
    activeStroke: null,
    dragStart: null,
    dragRect: null,
    dragCompare: false,
    view: { w: 0, h: 0, dpr: 1 },
    fit: { w: 0, h: 0 },
    zoom: 1,
    pan: { x: 0, y: 0 },
    spaceDown: false,
    panDrag: null,
    peeking: false,
    featherCommitted: 0.012,
    undoStack: [],
    redoStack: [],
  };

  const el = {};
  function cacheEls() {
    [
      'ambient', 'modeChip', 'modeText', 'btnSettings', 'stepBar', 'thumbImg', 'photoName', 'photoDims',
      'historyList', 'btnReselect', 'stage', 'stageView', 'imageHolder', 'mainImg', 'maskCanvas', 'compareLayer',
      'beforeImg', 'compareLine', 'compareKnob', 'stageEmpty', 'dropCard', 'btnPick', 'stageLoading', 'loadingText',
      'toolPill', 'btnClearMask', 'brushRange', 'descInput', 'hintChip', 'btnClearHint', 'btnAnalyze', 'issueTag',
      'interpText', 'instrInput', 'btnGenerate',
      'btnRedescribe', 'resultNote', 'resultMode', 'resultElapsed', 'exportFmt', 'exportQuality', 'btnExport', 'btnNextFix',
      'btnDiscard', 'settingsModal', 'btnCloseSettings', 'cliInfo',
      'btnTest', 'testResult', 'btnCancelCfg', 'toasts', 'btnClearMask', 'stageHint', 'filmstrip',
      'btnUndo', 'btnRedo', 'btnPeek', 'zoomHud', 'btnZoomOut', 'zoomPct', 'btnZoomIn', 'btnFit',
      'layersBlock', 'layersList', 'psEnvInfo', 'unifiedSteps', 'unifiedProgress', 'unifiedResult',
      'unifiedVerdict', 'unifiedDetail', 'unifiedRounds',
    ].forEach((id) => { el[id] = document.getElementById(id); });
    el.ctx = el.maskCanvas.getContext('2d',{willReadFrequently:true});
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
    const cfg = {project:'修图', model:'gpt-6.2-sol', effort:'high'};
    const images = {
      m_001: { id: 'm_001', name: 'sample.jpg', width: 1600, height: 1067, preview: SAMPLE, color_profile: 'sRGB', has_icc: false, locked: true, is_original: true, edit_id: null, root_id: 'm_001' },
    };
    let fixCount = 0;
    let verCount = 1;
    let editSeq = 0;
    let edits = [];
    let currentId = 'm_001';
    const mockJobs = {};
    // 每个版本实际应用的图层 id（对应后端 meta.edit_ids），用于按显示版本回显开关/自检
    let imageEdits = { m_001: [] };
    const ok = (o) => Object.assign({ ok: true }, o);
    const resetMock = () => {
      fixCount = 0;
      verCount = 1;
      editSeq = 0;
      edits = [];
      currentId = 'm_001';
      imageEdits = { m_001: [] };
    };
    const nextVer = () => {
      verCount += 1;
      return 'm_' + String(verCount).padStart(3, '0');
    };
    const makeImage = (name, editId, appliedIds) => {
      const id = nextVer();
      const image = {
        id, name, width: 1600, height: 1067, preview: SAMPLE, color_profile: 'sRGB', has_icc: false,
        locked: false, is_original: false, edit_id: editId || null, root_id: 'm_001',
      };
      images[id] = image;
      imageEdits[id] = Array.isArray(appliedIds) ? appliedIds.slice() : [];
      return clone(image);
    };
    const findEdit = (id) => edits.find((e) => e.id === id) || null;
    const sortedEdits = () => edits.slice().sort((a, b) => a.order - b.order);
    // 与后端一致：列表/自检的勾选状态按“这个版本实际应用的图层”显示
    const effectiveIdsOf = (imageId) => (imageId && Array.isArray(imageEdits[imageId]) ? imageEdits[imageId] : null);
    const appliedIdsNow = () => sortedEdits().filter((e) => e.enabled).map((e) => e.id);
    // 把全局开关对齐到某个版本实际应用的图层（模拟后端 _sync_enabled_to_version）
    const syncEnabledToVersion = (imageId) => {
      const applied = effectiveIdsOf(imageId);
      if (!applied) return;
      edits.forEach((e) => { e.enabled = applied.indexOf(e.id) >= 0; });
    };
    const publicEdit = (e, effectiveIds) => ({
      id: e.id,
      order: e.order,
      label: e.label,
      enabled: effectiveIds ? effectiveIds.indexOf(e.id) >= 0 : e.enabled,
      needs_review: e.needs_review,
      bbox_px: e.bbox_px.slice(),
      overlaps: e.overlaps.map((o) => ({ edit_id: o.edit_id, label: o.label, ratio: o.ratio })),
      instruction: e.instruction,
      feather: e.feather,
      mode_used: e.mode_used,
    });
    const markDependents = (target) => {
      edits.forEach((e) => {
        if (e.order <= target.order || !e.enabled) return;
        const hit = (e.overlaps || []).some((o) => o.edit_id === target.id && o.ratio >= 0.02);
        if (hit) e.needs_review = true;
      });
    };
    const recompositeResult = (parentId) => {
      const image = makeImage('sample_重新合成.jpg', null, appliedIdsNow());
      currentId = image.id;
      return {
        image,
        parent_id: parentId,
        label: '重新合成',
        mode_used: 'recomposite',
        elapsed_ms: 0,
        note: '已按启用的修复图层重新合成',
        edit_id: null,
        overlaps: [],
      };
    };
    return {
      async bootstrap() { return ok({ version: '0.1.0-preview', config: clone(cfg) }); },
      async test_connection() {
        return ok({ detail: '连接正常（界面预览数据）' });
      },
      async pick_image() { resetMock(); return ok({ image: clone(images.m_001) }); },
      async load_image_path() { resetMock(); return ok({ image: clone(images.m_001) }); },
      async import_image_dataurl(dataUrl, name) {
        resetMock();
        return ok({ image: { id: 'm_001', name: name || 'photo.jpg', width: 1600, height: 1067, preview: dataUrl, color_profile: 'sRGB', has_icc: false, locked: true, is_original: true, edit_id: null, root_id: 'm_001' } });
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
        const W = 1600;
        const H = 1067;
        const parent = image_id || currentId;
        // 以基准版本实际应用的图层为准（撤销回旧版本后再生成，旧开关状态不应把层弄丢）
        syncEnabledToVersion(parent);
        const nb = mask && Array.isArray(mask.bbox) && mask.bbox.length === 4
          ? mask.bbox.map((v) => clamp01(Number(v)))
          : [0.55, 0.52, 0.86, 0.82];
        const bboxPx = [
          Math.round(nb[0] * W), Math.round(nb[1] * H),
          Math.round(nb[2] * W), Math.round(nb[3] * H),
        ];
        if (bboxPx[2] <= bboxPx[0]) bboxPx[2] = bboxPx[0] + 1;
        if (bboxPx[3] <= bboxPx[1]) bboxPx[3] = bboxPx[1] + 1;
        const newArea = Math.max(1, (bboxPx[2] - bboxPx[0]) * (bboxPx[3] - bboxPx[1]));
        const overlaps = [];
        sortedEdits().forEach((e) => {
          if (!e.enabled) return;
          const b = e.bbox_px;
          const ix = Math.max(0, Math.min(bboxPx[2], b[2]) - Math.max(bboxPx[0], b[0]));
          const iy = Math.max(0, Math.min(bboxPx[3], b[3]) - Math.max(bboxPx[1], b[1]));
          const ratio = (ix * iy) / newArea;
          if (ratio > 0.05) overlaps.push({ edit_id: e.id, label: e.label, ratio: Math.round(ratio * 1000) / 1000 });
        });
        editSeq += 1;
        const editId = 'edit_' + String(editSeq).padStart(3, '0');
        const order = edits.length ? Math.max.apply(null, edits.map((e) => e.order)) + 1 : 1;
        const label = '修复 ' + fixCount;
        edits.push({
          id: editId,
          order,
          label,
          enabled: true,
          needs_review: false,
          image_id: null,
          bbox_px: bboxPx,
          overlaps,
          instruction: instruction || '',
          feather: mask && mask.feather != null ? Number(mask.feather) : 0.012,
          mode_used: 'masked_edit',
        });
        const image = makeImage('sample_修复' + fixCount + '.jpg', editId, appliedIdsNow());
        currentId = image.id;
        findEdit(editId).image_id = image.id;
        return ok({
          result: {
            image,
            parent_id: parent,
            label,
            mode_used: 'masked_edit',
            elapsed_ms: 1240,
            note: '已生成局部补丁（界面预览数据）',
            edit_id: editId,
            overlaps,
          },
        });
      },
      async list_edits(image_id) {
        if (image_id && !images[image_id]) return { ok: false, error: '找不到指定的图片版本' };
        const effective = effectiveIdsOf(image_id);
        return ok({
          root_id: 'm_001',
          original: { id: 'm_001', name: 'sample.jpg', width: 1600, height: 1067, locked: true },
          edits: sortedEdits().map((e) => publicEdit(e, effective)),
        });
      },
      async check_edits(image_id) {
        if (image_id && !images[image_id]) return { ok: false, error: '找不到指定的图片版本' };
        const effective = effectiveIdsOf(image_id);
        const isOn = (e) => (effective ? effective.indexOf(e.id) >= 0 : !!e.enabled);
        return ok({
          edits: sortedEdits().map((e) => (isOn(e)
            ? { edit_id: e.id, label: e.label, enabled: true, seam_delta: 3.2, noise_ratio: 1.05, flag: 'ok' }
            : { edit_id: e.id, label: e.label, enabled: false, seam_delta: null, noise_ratio: null, flag: 'skip' })),
        });
      },
      async set_edit_enabled(edit_id, enabled, base_image_id) {
        const e = findEdit(edit_id);
        if (!e) return { ok: false, error: '找不到这条修复记录' };
        if (base_image_id && !images[base_image_id]) return { ok: false, error: '找不到指定的图片版本' };
        if (base_image_id) syncEnabledToVersion(base_image_id);
        e.enabled = !!enabled;
        if (e.enabled) e.needs_review = false;
        else markDependents(e);
        const parent = base_image_id || currentId;
        return ok({ result: recompositeResult(parent) });
      },
      async remove_edit(edit_id, base_image_id) {
        const e = findEdit(edit_id);
        if (!e) return { ok: false, error: '找不到这条修复记录' };
        if (base_image_id && !images[base_image_id]) return { ok: false, error: '找不到指定的图片版本' };
        if (base_image_id) syncEnabledToVersion(base_image_id);
        markDependents(e);
        edits = edits.filter((x) => x.id !== edit_id);
        const parent = base_image_id || currentId;
        return ok({ result: recompositeResult(parent), removed: { id: e.id, label: e.label } });
      },
      async regenerate_edit(edit_id, instruction, description, base_image_id) {
        const e = findEdit(edit_id);
        if (!e) return { ok: false, error: '找不到这条修复记录' };
        if (base_image_id && !images[base_image_id]) return { ok: false, error: '找不到指定的图片版本' };
        if (base_image_id) syncEnabledToVersion(base_image_id);
        e.needs_review = false;
        if (instruction != null) e.instruction = instruction;
        markDependents(e);
        const parent = base_image_id || currentId;
        const image = makeImage('sample_' + e.label.replace(/\s+/g, '') + '.jpg', e.id, appliedIdsNow());
        e.image_id = image.id;
        currentId = image.id;
        return ok({
          result: {
            image,
            parent_id: parent,
            label: e.label,
            mode_used: 'masked_edit',
            elapsed_ms: 1240,
            note: '已重新生成该区域（以上下层为上下文）',
            edit_id: e.id,
            overlaps: e.overlaps.map((o) => ({ edit_id: o.edit_id, label: o.label, ratio: o.ratio })),
          },
        });
      },
      async photoshop_status() {
        return ok({ available: true, detail: '界面预览模式：将模拟本机 Photoshop 自动融合' });
      },
      async unified_start(image_id, spec, description, instruction, options) {
        resetMock();
        const job_id = 'mock_job_' + Date.now();
        mockJobs[job_id] = { image_id, spec: clone(spec || {}), description: description || '', instruction: instruction || '' };
        return ok({ job_id, image_id });
      },
      async unified_status(job_id) {
        return ok({ job_id, stage: 'agent_review', message: '正在模拟 Photoshop 融合与 Agent 核验…', round: 1 });
      },
      async unified_cancel() { return ok({}); },
      async unified_run(job_id) {
        const job = mockJobs[job_id];
        if (!job) return { ok: false, error: '任务不存在或已结束' };
        const res = await this.generate(job.image_id, job.description, job.instruction, job.spec);
        if (!res || !res.ok) return res;
        const verification = {
          pipeline: 'codex_photoshop_agent_review',
          passed: true,
          needs_manual_review: false,
          degraded: false,
          method: 'local+codex_vision',
          final_round: 1,
          reasons: [],
          note: '补丁替换完成：Codex 生成补丁 → Photoshop 融合 → Agent 核验通过（界面预览数据）',
          rounds: [{
            round: 1,
            passed: true,
            decision: '本地指标与 Agent 视觉核验均通过',
            photoshop: { params: { feather_width: 10, color_match: false } },
            local: { smooth: true, reasons: [] },
            ai: { available: true, requirements_met: true, smooth: true, issue_type: '无', suggestion: '' },
          }],
        };
        res.result.verification = verification;
        res.result.mode_used = 'codex_photoshop';
        res.result.note = verification.note;
        return res;
      },
      async unified_replace(image_id, spec, description, instruction, options) {
        const started = await this.unified_start(image_id, spec, description, instruction, options);
        if (!started || !started.ok) return started;
        return this.unified_run(started.job_id);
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
      bootstrap: async () => ({ ok: false, error: BRIDGE_ERROR, config: {} }),
      test_connection: fail, pick_image: fail, load_image_path: fail,
      import_image_dataurl: fail, analyze_problem: fail, generate: fail, get_image: fail,
      export_image: fail, export_image_path: fail, app_info: fail,
      list_edits: fail, set_edit_enabled: fail, remove_edit: fail, regenerate_edit: fail, check_edits: fail,
      unified_start: fail, unified_status: fail, unified_run: fail, unified_cancel: fail,
      unified_replace: fail, photoshop_status: fail,
    };
  })();

  /* ------------------------------ 桥接等待 ------------------------------ */
  function waitForRealApi(timeout) {
    return new Promise((resolve) => {
      if (typeof window.pywebview?.api?.bootstrap === "function") { resolve(window.pywebview.api); return; }
      let done = false;
      const finish = (api) => { if (!done) { done = true; clearInterval(timer); clearTimeout(guard); resolve(api || null); } };
      window.addEventListener('pywebviewready', () => { if (typeof window.pywebview?.api?.bootstrap === "function") finish(window.pywebview.api); });
      const timer = setInterval(() => { if (typeof window.pywebview?.api?.bootstrap === "function") finish(window.pywebview.api); }, 60);
      const guard = setTimeout(() => finish((window.pywebview && window.pywebview.api) || null), timeout);
    });
  }

  /* ------------------------------ 状态与步骤 ------------------------------ */
  const STEP_OF = { empty: 0, describe: 1, analyzing: 1, confirm: 2, generating: 2, result: 3 };
  const HINT_OF = {
    empty: '拖入照片，或点击画布中间选择文件',
    describe: '可选：在画布上拖出大致范围，然后到右侧描述问题',
    analyzing: '正在分析问题，请稍候',
    confirm: '用左侧工具修整蒙版，再点右侧「开始补丁替换」',
    generating: '正在生成补丁、Photoshop 融合并核验接缝，请稍候',
    result: '拖动分隔线对比修复前后 · 按住 \\ 看原图',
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
    el.modeText.textContent = c.model ? c.model + ' · ' + c.effort : 'Codex CLI';
    el.modeChip.title = c.project || 'Codex CLI';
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

  let studio;
  function setState(st) {
    document.getElementById('nativeView').hidden=!S.image;
    if(S.state!==st) {
      const panel=document.querySelector('[data-for="'+st+'"]');
      if(panel) panel.scrollTop=0;
    }
    document.getElementById('receipt').hidden=true;
    if(st==='confirm' && S.api?.confirm_limit) S.api.confirm_limit(S.baseId,S.hintBox);
    if(st==='confirm') refreshPhotoshopEnv();
    if(el.unifiedResult && st!=='result') el.unifiedResult.hidden = true;
    if(st==='generating') resetUnifiedSteps();
    if (S.peeking) {
      S.peeking = false;
      document.body.classList.remove('peeking');
      el.btnPeek.classList.remove('pressing');
      el.btnPeek.setAttribute('aria-pressed', 'false');
    }
    S.state = st;
    document.body.dataset.state = st;
    updateStep();

    const hasImage = !!S.image;
    el.stageEmpty.hidden = hasImage;
    el.imageHolder.hidden = !hasImage;
    el.filmstrip.hidden = !hasImage;
    if (el.stageHint) el.stageHint.textContent = HINT_OF[st] || '';
    syncUndoUi();

    const loading = st === 'analyzing' || st === 'generating';
    el.stageLoading.hidden = !loading;
    el.loadingText.textContent = st === 'analyzing' ? '正在理解问题' : '正在生成补丁并调用 Photoshop 融合';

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
      const modes = { codex_photoshop:'Codex 补丁 + Photoshop 融合', local_patch:'本地补丁', denoise:'降噪与锐化', masked_edit: '带蒙版编辑', prompt_only_fallback: '纯提示词退化', demo_local: '本地演示修补', recomposite: '图层重合成' };
      el.resultMode.textContent = modes[r.mode_used] || r.mode_used || '';
      el.resultElapsed.textContent = (r.elapsed_ms != null ? r.elapsed_ms + ' ms' : '');
      renderUnifiedResult(r.verification);
    }

    layoutImage();
    redrawMask();
  }

  async function refreshPhotoshopEnv() {
    if (!el.psEnvInfo) return;
    if (!S.api || typeof S.api.photoshop_status !== 'function') {
      el.psEnvInfo.textContent = '开始后将调用本机 Photoshop 自动融合。';
      return;
    }
    try {
      const r = await S.api.photoshop_status();
      if (!r || r.ok === false) {
        el.psEnvInfo.textContent = '提示：' + ((r && (r.detail || r.error)) || '无法检查本机 Photoshop，开始时会再次检测。');
        el.psEnvInfo.classList.add('warn');
        return;
      }
      el.psEnvInfo.textContent = r.available
        ? '本机 Photoshop 已就绪：' + (r.detail || '将自动完成融合')
        : '提示：' + (r.detail || '未检测到本机 Photoshop，请先安装并启动过一次 Photoshop 2023');
      el.psEnvInfo.classList.toggle('warn', !r.available);
    } catch (e) {
      el.psEnvInfo.textContent = '提示：无法检查本机 Photoshop，开始时会再次检测。';
      el.psEnvInfo.classList.add('warn');
    }
  }

  const UNIFIED_ORDER = ['codex_patch', 'photoshop_fuse', 'agent_review', 'second_pass', 'done'];
  function resetUnifiedSteps() {
    if (!el.unifiedSteps) return;
    $$('#unifiedSteps li').forEach((li) => li.classList.remove('active', 'done'));
    if (el.unifiedProgress) el.unifiedProgress.textContent = '正在准备…';
  }
  function setUnifiedStage(stage, message, roundNo) {
    const stageMap = { queued: 'codex_patch', prepare: 'codex_patch', saving: 'done', failed: 'done' };
    const norm = stageMap[stage] || stage;
    const idx = UNIFIED_ORDER.indexOf(norm);
    if (el.unifiedSteps) {
      $$('#unifiedSteps li').forEach((li, i) => {
        const s = li.dataset.stage;
        let done = idx >= 0 && i < idx;
        if ((roundNo || 0) >= 2 && s === 'second_pass' && norm !== 'second_pass') done = true;
        li.classList.toggle('active', s === norm);
        li.classList.toggle('done', done && s !== norm);
      });
    }
    const prefix = (roundNo || 0) > 1 ? '第 ' + roundNo + ' 轮 · ' : '';
    const text = prefix + (message || '');
    if (el.unifiedProgress) el.unifiedProgress.textContent = text;
    if (el.loadingText) el.loadingText.textContent = text || HINT_OF.generating;
    if (el.stageHint) el.stageHint.textContent = text || HINT_OF.generating;
  }
  function renderUnifiedResult(v) {
    if (!el.unifiedResult) return;
    if (!v || !Array.isArray(v.rounds)) {
      el.unifiedResult.hidden = true;
      return;
    }
    el.unifiedResult.hidden = false;
    el.unifiedResult.classList.toggle('failed', !v.passed);
    if (v.passed) {
      el.unifiedVerdict.textContent = v.rounds.at(-1)?.ai?.requirements_met === true
        ? 'AI 已确认修图要求和接缝，本地检查通过' : '历史记录未包含修图目标评审';
    } else {
      el.unifiedVerdict.textContent = '未通过自动核验，仅供人工复核';
    }
    const pieces = [];
    pieces.push('核验方式：' + (v.method === 'local_only_degraded' ? 'AI 未返回有效判断，仅有本地指标' : '本地接缝指标 + AI 修图评审'));
    pieces.push('完成轮次：第 ' + (v.final_round || 1) + ' 轮');
    if (v.degraded) pieces.push('有轮次发生核验降级');
    if (Array.isArray(v.reasons) && v.reasons.length) pieces.push('原因：' + v.reasons.join('；'));
    el.unifiedDetail.textContent = pieces.join(' · ');
    el.unifiedRounds.innerHTML = '';
    v.rounds.forEach((r) => {
      const li = document.createElement('li');
      const round = '第 ' + (r.round || 1) + ' 轮';
      const local = r.local && r.local.smooth ? '本地指标通过' : ('本地指标未通过' + (r.local && r.local.reasons && r.local.reasons.length ? '（' + r.local.reasons.join('；') + '）' : ''));
      let ai;
      if (!r.ai || !r.ai.available) ai = 'Agent 视觉核验不可用（' + ((r.ai && r.ai.error) || '已降级为本地指标') + '）';
      else {
        const goal = r.ai.requirements_met === true ? '目标达成' : r.ai.requirements_met === false ? '目标未达成' : '目标未评审';
        ai = [goal, r.ai.smooth ? '接缝自然' : '接缝需改善', r.ai.issue_type !== '无' && r.ai.issue_type, r.ai.suggestion].filter(Boolean).join(' · ');
      }
      const ps = (r.photoshop && r.photoshop.params) || {};
      const regions = ps.shadow_regions ?? ps.color_match_info?.regions ?? 0;
      const mode = !ps.light_shadow ? '常规融合' : regions > 0
        ? '浅色背景去阴影已应用于 ' + regions + ' 个区域'
        : '补丁不符合浅色去阴影条件，使用常规融合';
      const reviewOnly = r.round === 2 && v.rounds[0].retry_mode === 'review_only';
      const source = !r.patch ? '补丁' : r.patch.reused ? '沿用已有补丁' : 'AI 生成新补丁';
      const param = reviewOnly ? '复评首轮候选图，未重新修图' :
        source + ' → Photoshop · ' + mode + ' · 基础羽化 ' + (ps.feather_width != null ? ps.feather_width : '—') + ' px · 颜色匹配 ' + (ps.color_match ? '开' : '关');
      const decision = r.passed ? '本轮通过' : '本轮未通过';
      li.textContent = round + '：' + param + ' · ' + local + ' · ' + ai + ' · ' + decision;
      el.unifiedRounds.appendChild(li);
    });
  }

  /* ------------------------------ 画布布局与蒙版绘制 ------------------------------ */
  const MAX_CANVAS_PIXELS = 16e6;
  const MAX_ZOOM = 8;

  function updateZoomHud() {
    if (!S.image || !S.fit.w) return;
    const pct = Math.max(1, Math.round((S.fit.w * S.zoom) / S.image.width * 100));
    if (el.zoomPct) el.zoomPct.textContent = pct + '%';
    el.btnZoomOut.disabled = S.zoom <= 1.001;
    el.btnZoomIn.disabled = S.zoom >= MAX_ZOOM - 0.001;
  }

  function applyHolderPos() {
    const vw = el.stageView.clientWidth;
    const vh = el.stageView.clientHeight;
    const w = S.fit.w * S.zoom;
    const h = S.fit.h * S.zoom;
    el.imageHolder.style.left = (vw / 2 + S.pan.x - w / 2) + 'px';
    el.imageHolder.style.top = (vh / 2 + S.pan.y - h / 2) + 'px';
  }

  function clampPan() {
    const vw = el.stageView.clientWidth;
    const vh = el.stageView.clientHeight;
    if (S.zoom <= 1.001) { S.pan.x = 0; S.pan.y = 0; return; }
    const w = S.fit.w * S.zoom;
    const h = S.fit.h * S.zoom;
    // 放大后：图像大于视口的一边不留白边；仍小于视口的一边允许在视口内偏移，
    // 这样从“适应窗口”开始缩放时，鼠标下的像素也能尽量保持不动
    const maxX = w >= vw ? (w - vw) / 2 : Math.max(0, (vw - w) / 2);
    const maxY = h >= vh ? (h - vh) / 2 : Math.max(0, (vh - h) / 2);
    S.pan.x = Math.min(maxX, Math.max(-maxX, S.pan.x || 0));
    S.pan.y = Math.min(maxY, Math.max(-maxY, S.pan.y || 0));
  }

  function layoutImage() {
    if (!S.image) { el.imageHolder.hidden = true; el.zoomHud.hidden = true; return; }
    el.imageHolder.hidden = false;
    el.zoomHud.hidden = false;
    const vw = el.stageView.clientWidth;
    const vh = el.stageView.clientHeight;
    if (!vw || !vh) return;
    const availW = Math.max(80, vw - 4);
    const availH = Math.max(80, vh - 4);
    const ar = S.image.width / S.image.height || 1;
    let fw = availW;
    let fh = fw / ar;
    if (fh > availH) { fh = availH; fw = fh * ar; }
    S.fit = { w: fw, h: fh };
    S.zoom = Math.min(MAX_ZOOM, Math.max(1, S.zoom || 1));
    clampPan();
    const w = fw * S.zoom;
    const h = fh * S.zoom;
    el.imageHolder.style.width = w + 'px';
    el.imageHolder.style.height = h + 'px';
    applyHolderPos();
    // 蒙版 canvas 像素尺寸跟随当前显示尺寸（高 DPR），超大时限制总像素避免内存暴涨
    const baseDpr = Math.min(2, window.devicePixelRatio || 1);
    let density = baseDpr;
    if (w * h * density * density > MAX_CANVAS_PIXELS) density = Math.sqrt(MAX_CANVAS_PIXELS / (w * h));
    const cw = Math.max(1, Math.round(w * density));
    const ch = Math.max(1, Math.round(h * density));
    if (el.maskCanvas.width !== cw || el.maskCanvas.height !== ch) {
      el.maskCanvas.width = cw;
      el.maskCanvas.height = ch;
    }
    S.view = { w, h, dpr: density };
    updateZoomHud();
    redrawMask();
  }

  function zoomAt(targetZoom, clientX, clientY) {
    if (!S.image || !S.fit.w) return;
    const z = Math.min(MAX_ZOOM, Math.max(1, targetZoom));
    const sr = el.stageView.getBoundingClientRect();
    const hr = el.imageHolder.getBoundingClientRect();
    let nx = 0.5;
    let ny = 0.5;
    if (hr.width > 0 && hr.height > 0) {
      nx = clamp01((clientX - hr.left) / hr.width);
      ny = clamp01((clientY - hr.top) / hr.height);
    }
    const nw = S.fit.w * z;
    const nh = S.fit.h * z;
    const cx = clientX - sr.left;
    const cy = clientY - sr.top;
    S.zoom = z;
    S.pan.x = cx - nx * nw + nw / 2 - sr.width / 2;
    S.pan.y = cy - ny * nh + nh / 2 - sr.height / 2;
    layoutImage();
  }

  function zoomBy(factor, clientX, clientY) {
    if (!S.image) return;
    const sr = el.stageView.getBoundingClientRect();
    const x = clientX != null ? clientX : sr.left + sr.width / 2;
    const y = clientY != null ? clientY : sr.top + sr.height / 2;
    zoomAt(S.zoom * factor, x, y);
  }

  function fitCanvas() {
    if (!S.image) return;
    S.zoom = 1;
    S.pan.x = 0;
    S.pan.y = 0;
    layoutImage();
  }

  function toggleOneToOne(clientX, clientY) {
    if (!S.image || !S.fit.w || S.busy) return;
    const realZoom = S.image.width / S.fit.w;
    if (Math.abs(S.zoom - 1) < 0.002 && realZoom > 1.002) {
      zoomAt(Math.min(MAX_ZOOM, realZoom), clientX, clientY);
    } else {
      fitCanvas();
    }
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
    ctx.clearRect(0, 0, Math.ceil(w)+1, Math.ceil(h)+1);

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
      studio?.draw(ctx,w,h);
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
    if (!S.image) return;
    if (S.spaceDown || e.button === 1) {
      if (S.busy) return;
      e.preventDefault();
      S.panDrag = { px: e.clientX, py: e.clientY, x: S.pan.x, y: S.pan.y };
      document.body.classList.add('panning');
      try { el.imageHolder.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
      return;
    }
    if (e.button !== undefined && e.button !== 0) return;
    if (S.busy) return;
    if (S.peeking) return;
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
    if (tool === 'polygon') {
      commitUndo();
      (S.maskSpec.polygon ||= []).push([Math.round(pt[0]*S.image.width),Math.round(pt[1]*S.image.height)]);
      redrawMask();
      return;
    }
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
    if (S.panDrag) {
      S.pan.x = S.panDrag.x + (e.clientX - S.panDrag.px);
      S.pan.y = S.panDrag.y + (e.clientY - S.panDrag.py);
      clampPan();
      applyHolderPos();
      return;
    }
    if (S.dragCompare) { if (!S.peeking) updateCompareFromEvent(e); return; }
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
    if (S.panDrag) {
      S.panDrag = null;
      document.body.classList.remove('panning');
      return;
    }
    if (S.dragCompare) { S.dragCompare = false; return; }
    if (S.dragStart) {
      const r = S.dragRect;
      S.dragStart = null;
      S.dragRect = null;
      if (r && r[2] - r[0] > 0.004 && r[3] - r[1] > 0.004) {
        if (S.state === 'describe') {
          commitUndo();
          S.hintBox = r;
          el.hintChip.hidden = false;
        } else if (S.state === 'confirm') {
          commitUndo();
          delete S.maskSpec.binary;
          delete S.maskSpec.polygon;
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
      if (st.points.length) {
        commitUndo();
        S.maskSpec.strokes.push(st);
      }
      redrawMask();
    }
  }

  /* ------------------------------ 缩放 / 平移 / 查看原图 ------------------------------ */
  function releaseSpace() {
    S.spaceDown = false;
    document.body.classList.remove('space-down');
    if (S.panDrag) {
      S.panDrag = null;
      document.body.classList.remove('panning');
    }
  }

  function setPeek(on) {
    const want = !!on && S.state === 'result' && !!S.result && !S.busy;
    if (want === S.peeking) return;
    S.peeking = want;
    document.body.classList.toggle('peeking', want);
    el.btnPeek.classList.toggle('pressing', want);
    el.btnPeek.setAttribute('aria-pressed', want ? 'true' : 'false');
    if (S.state === 'result' && S.result) {
      if (want) {
        el.mainImg.src = S.image.preview;
        el.compareLayer.hidden = true;
      } else {
        el.mainImg.src = S.result.image.preview;
        el.compareLayer.hidden = false;
        updateCompare();
      }
    }
  }

  /* ------------------------------ 撤销 / 重做 ------------------------------ */
  function snapshot(opts) {
    const snap = clone({
      state: S.state,
      image: S.image,
      baseId: S.baseId,
      history: S.history,
      analysis: S.analysis,
      maskSpec: S.maskSpec,
      hintBox: S.hintBox,
      tool: S.tool,
      brushSize: S.brushSize,
      result: S.result,
      comparePos: S.comparePos,
      desc: el.descInput.value,
      instr: el.instrInput.value,
    });
    if (opts && opts.state) snap.state = opts.state;
    if (opts && opts.feather != null) snap.maskSpec.feather = opts.feather;
    return snap;
  }

  function syncUndoUi() {
    if (!el.btnUndo) return;
    const locked = !!S.busy || S.state === 'analyzing' || S.state === 'generating';
    el.btnUndo.disabled = locked || !S.undoStack.length;
    el.btnRedo.disabled = locked || !S.redoStack.length;
  }

  function pushUndoSnap(snap) {
    S.undoStack.push(snap || snapshot());
    if (S.undoStack.length > 60) S.undoStack.shift();
    S.redoStack = [];
    syncUndoUi();
  }
  function commitUndo() { pushUndoSnap(snapshot()); }

  function restoreSnapshot(raw) {
    const s = clone(raw);
    S.image = s.image;
    S.baseId = s.baseId;
    S.history = s.history || [];
    S.analysis = s.analysis || null;
    S.maskSpec = s.maskSpec || { bbox: null, strokes: [], feather: 0.012 };
    S.hintBox = s.hintBox || null;
    S.tool = s.tool || 'rect';
    S.brushSize = s.brushSize || 0.06;
    S.result = s.result || null;
    S.comparePos = s.comparePos != null ? s.comparePos : 0.5;
    S.featherCommitted = Number(S.maskSpec.feather);
    S.activeStroke = null;
    S.dragStart = null;
    S.dragRect = null;
    S.dragCompare = false;
    S.panDrag = null;
    S.peeking = false;
    document.body.classList.remove('peeking', 'panning');
    el.btnPeek.classList.remove('pressing');
    el.btnPeek.setAttribute('aria-pressed', 'false');
    el.descInput.value = s.desc || '';
    el.instrInput.value = s.instr || '';
    el.brushRange.value = String(S.brushSize);
    el.hintChip.hidden = !S.hintBox;
    if (S.image) {
      el.ambient.style.backgroundImage = 'url("' + S.image.preview + '")';
      el.ambient.classList.add('on');
    }
    renderLeft();
    renderHistory();
    setState(s.state);
    if (s.state === 'confirm') {
      el.instrInput.value=s.instr||'';
    }
    if (s.state === 'result' && S.result) {
      refreshEdits(S.result.image.id);
    } else {
      S.edits = [];
      S.qa = [];
      renderLayers();
    }
    syncUndoUi();
  }

  function undo() {
    if (S.busy || S.state === 'analyzing' || S.state === 'generating') return;
    if (!S.undoStack.length) return;
    S.redoStack.push(snapshot());
    restoreSnapshot(S.undoStack.pop());
  }
  function redo() {
    if (S.busy || S.state === 'analyzing' || S.state === 'generating') return;
    if (!S.redoStack.length) return;
    S.undoStack.push(snapshot());
    restoreSnapshot(S.redoStack.pop());
  }

  function snapshotRefsId(snap, id) {
    if (!snap) return false;
    if (snap.image && snap.image.id === id) return true;
    if (snap.baseId === id) return true;
    if (snap.result && snap.result.image && snap.result.image.id === id) return true;
    if (Array.isArray(snap.history) && snap.history.some((h) => h.id === id)) return true;
    return false;
  }
  function pruneUndoForId(id) {
    S.undoStack = S.undoStack.filter((s) => !snapshotRefsId(s, id));
    S.redoStack = S.redoStack.filter((s) => !snapshotRefsId(s, id));
    syncUndoUi();
  }

  /* ------------------------------ 修复图层 ------------------------------ */
  function layersLocked() {
    return !!S.busy || S.state === 'analyzing' || S.state === 'generating';
  }

  async function refreshEdits(imageId) {
    if (!imageId || !S.api || !S.api.list_edits) {
      S.edits = [];
      S.qa = [];
      renderLayers();
      return;
    }
    try {
      const [le, ce] = await Promise.all([
        S.api.list_edits(imageId),
        S.api.check_edits ? S.api.check_edits(imageId) : Promise.resolve(null),
      ]);
      S.edits = le && le.ok && Array.isArray(le.edits) ? le.edits : [];
      S.qa = ce && ce.ok && Array.isArray(ce.edits) ? ce.edits : [];
    } catch (e) {
      S.edits = [];
      S.qa = [];
    }
    renderLayers();
  }

  function renderLayers() {
    if (!el.layersBlock || !el.layersList) return;
    el.layersBlock.hidden = !S.edits.length;
    el.layersList.innerHTML = '';
    if (!S.edits.length) return;
    const locked = layersLocked();
    const qaMap = {};
    S.qa.forEach((q) => { if (q && (q.edit_id || q.id)) qaMap[q.edit_id || q.id] = q; });
    S.edits.slice().sort((a, b) => (a.order || 0) - (b.order || 0)).forEach((item) => {
      const li = document.createElement('li');
      li.className = 'layer-item' + (item.enabled === false ? ' off' : '');
      li.dataset.editId = item.id;

      const chk = document.createElement('input');
      chk.type = 'checkbox';
      chk.className = 'layer-toggle';
      chk.checked = !!item.enabled;
      chk.disabled = locked;
      chk.setAttribute('aria-label', '启用 ' + (item.label || item.id));
      chk.addEventListener('change', () => { onToggleEdit(item.id, chk.checked); });

      const info = document.createElement('div');
      info.className = 'layer-info';
      const name = document.createElement('div');
      name.className = 'layer-name';
      name.textContent = item.label || item.id;
      const meta = document.createElement('div');
      meta.className = 'layer-meta';
      if (Array.isArray(item.overlaps) && item.overlaps.length) {
        const ov = document.createElement('span');
        ov.className = 'layer-overlap';
        ov.textContent = item.overlaps.map((o) => '与「' + (o.label || o.edit_id) + '」重叠 ' + Math.round((Number(o.ratio) || 0) * 100) + '%').join(' · ');
        meta.appendChild(ov);
      }
      if (item.needs_review) {
        const tag = document.createElement('span');
        tag.className = 'layer-tag warn';
        tag.textContent = '需复检';
        meta.appendChild(tag);
      }
      const qa = qaMap[item.id];
      if (qa) {
        const qnode = document.createElement('span');
        const skip = qa.flag === 'skip';
        qnode.className = 'layer-qa' + (!skip && qa.flag === 'check' ? ' warn' : '');
        if (skip) {
          qnode.textContent = '已关闭';
        } else {
          const seam = typeof qa.seam_delta === 'number' ? qa.seam_delta.toFixed(2) : '—';
          const noise = typeof qa.noise_ratio === 'number' ? qa.noise_ratio.toFixed(2) : '—';
          qnode.textContent = '接缝 ' + seam + ' · 纹理 ' + noise;
        }
        meta.appendChild(qnode);
      }
      info.appendChild(name);
      if (meta.childNodes.length) info.appendChild(meta);

      const actions = document.createElement('div');
      actions.className = 'layer-actions';
      const regen = document.createElement('button');
      regen.type = 'button';
      regen.className = 'layer-regen';
      regen.textContent = '重生成';
      regen.disabled = locked || item.mode_used === 'local_patch';
      if(item.mode_used === 'local_patch') regen.title='本地补丁请重新导入，以免调用在线服务';
      regen.setAttribute('aria-label', '重生成 ' + (item.label || item.id));
      regen.addEventListener('click', (ev) => { ev.stopPropagation(); onRegenerateEdit(item.id); });
      const del = document.createElement('button');
      del.type = 'button';
      del.className = 'layer-del';
      del.textContent = '删除';
      del.disabled = locked;
      del.setAttribute('aria-label', '删除 ' + (item.label || item.id));
      del.addEventListener('click', (ev) => { ev.stopPropagation(); onRemoveEdit(item.id); });
      if(item.can_reblend && item.enabled && !S.mock) {
        const blend=document.createElement('button');
        blend.className='layer-regen';blend.textContent='重新融合';blend.disabled=locked;
        blend.onclick=()=>studio.fusion.reblend(item);
        actions.appendChild(blend);
      }
      if(item.mode_used!=='local_patch')actions.appendChild(regen);
      actions.appendChild(del);

      li.appendChild(chk);
      li.appendChild(info);
      li.appendChild(actions);
      el.layersList.appendChild(li);
    });
  }

  function currentResultImageId() {
    return (S.result && S.result.image && S.result.image.id) ? S.result.image.id : (S.baseId || null);
  }

  async function onToggleEdit(editId, enabled) {
    if (S.busy) return;
    const preSnap = snapshot();
    // 把当前显示的版本作为基准传给后端：撤销回旧版本后再点开关，也以这个版本的图层为准
    const baseId = currentResultImageId();
    S.busy = true;
    renderLayers();
    syncUndoUi();
    try {
      const r = await S.api.set_edit_enabled(editId, enabled, baseId);
      if (!r || !r.ok) {
        toast((r && r.error) || '切换修复图层失败', 'error');
        await refreshEdits(currentResultImageId());
        return;
      }
      S.result = r.result;
      pushHistory(r.result.image, r.result.label || '重新合成', r.result.parent_id || S.baseId);
      pushUndoSnap(preSnap);
      setState('result');
      await refreshEdits(S.result.image.id);
      toast('已重新合成', 'ok');
    } catch (e) {
      toast('切换修复图层失败：' + (e && e.message ? e.message : e), 'error');
      await refreshEdits(currentResultImageId());
    } finally {
      S.busy = false;
      renderLayers();
      syncUndoUi();
    }
  }

  async function onRemoveEdit(editId) {
    if (S.busy) return;
    const preSnap = snapshot();
    const baseId = currentResultImageId();
    S.busy = true;
    renderLayers();
    syncUndoUi();
    try {
      const r = await S.api.remove_edit(editId, baseId);
      if (!r || !r.ok) {
        toast((r && r.error) || '删除修复图层失败', 'error');
        await refreshEdits(currentResultImageId());
        return;
      }
      S.result = r.result;
      pushHistory(r.result.image, r.result.label || '重新合成', r.result.parent_id || S.baseId);
      pushUndoSnap(preSnap);
      setState('result');
      await refreshEdits(S.result.image.id);
      toast('已删除该层并重新合成', 'ok');
    } catch (e) {
      toast('删除修复图层失败：' + (e && e.message ? e.message : e), 'error');
      await refreshEdits(currentResultImageId());
    } finally {
      S.busy = false;
      renderLayers();
      syncUndoUi();
    }
  }

  async function onRegenerateEdit(editId) {
    if (S.busy) return;
    const preSnap = snapshot();
    const prevResult = S.result;
    const baseId = currentResultImageId();
    S.busy = true;
    setState('generating');
    try {
      const r = await S.api.regenerate_edit(editId, null, null, baseId);
      if (!r || !r.ok) {
        S.result = prevResult;
        setState('result');
        toast((r && r.error) || '重新生成失败', 'error');
        await refreshEdits(currentResultImageId());
        return;
      }
      S.result = r.result;
      S.comparePos = 0.6;
      pushHistory(r.result.image, r.result.label || '修复', r.result.parent_id || S.baseId);
      pushUndoSnap(preSnap);
      setState('result');
      await refreshEdits(S.result.image.id);
      if (r.result.verification?.passed === false) {
        toast('重生成结果未通过评审，仅供人工复核', 'warn');
      } else {
        toast('已重生成该区域', 'ok');
      }
    } catch (e) {
      S.result = prevResult;
      setState('result');
      toast('重新生成失败：' + (e && e.message ? e.message : e), 'error');
      await refreshEdits(currentResultImageId());
    } finally {
      S.busy = false;
      renderLayers();
      syncUndoUi();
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
    const baseId = S.history[0].id;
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
      const isOriginal = item.id === baseId;
      const sub = document.createElement('div');
      sub.className = 'h-sub';
      sub.textContent = isOriginal ? '只读' : (item.width + ' × ' + item.height);
      if (isOriginal) {
        const origTip = '原图只读，不会被覆盖或删除';
        sub.title = origTip;
        li.title = origTip;
      }
      box.appendChild(lab);
      box.appendChild(sub);
      li.appendChild(img);
      li.appendChild(box);
      const go = () => onHistoryClick(item.id);
      li.addEventListener('click', go);
      li.addEventListener('keydown', (ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); go(); } });
      if (item.id !== baseId) {
        const del = document.createElement('button');
        del.type = 'button';
        del.className = 'h-del';
        del.textContent = '×';
        del.title = '删除这个版本';
        del.setAttribute('aria-label', '删除版本：' + (item.label || item.id));
        del.addEventListener('click', (ev) => { ev.stopPropagation(); deleteVersion(item.id); });
        del.addEventListener('keydown', (ev) => { ev.stopPropagation(); });
        li.appendChild(del);
      }
      el.historyList.appendChild(li);
    });
  }

  function deleteVersion(id) {
    if (S.busy || S.state === 'analyzing' || S.state === 'generating') return;
    if (!S.history.length) return;
    if (id === S.history[0].id) return;
    const item = S.history.find((h) => h.id === id);
    if (!item) return;
    const isCurrent = !!((S.image && S.image.id === id) || (S.result && S.result.image && S.result.image.id === id));
    S.history = S.history.filter((h) => h.id !== id);
    if (isCurrent) {
      const fallback = (item.parent_id && S.history.some((h) => h.id === item.parent_id))
        ? S.history.find((h) => h.id === item.parent_id)
        : S.history[0];
      S.image = {
        id: fallback.id,
        name: fallback.name,
        width: fallback.width,
        height: fallback.height,
        preview: fallback.preview,
        color_profile: fallback.color_profile || '',
        has_icc: !!fallback.has_icc,
      };
      S.baseId = fallback.id;
      S.result = null;
      resetRound();
      el.ambient.style.backgroundImage = 'url("' + fallback.preview + '")';
      renderLeft();
      setState('describe');
    }
    pruneUndoForId(id);
    renderHistory();
    syncUndoUi();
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
    if(img.warning) toast(img.warning,'warn');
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
    S.zoom = 1;
    S.pan = { x: 0, y: 0 };
    S.featherCommitted = 0.012;
    S.edits = [];
    S.qa = [];
    S.undoStack = [];
    S.redoStack = [];
    renderLayers();
    S.panDrag = null;
    S.peeking = false;
    S.spaceDown = false;
    document.body.classList.remove('peeking', 'panning', 'space-down');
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
    S.featherCommitted = 0.012;
    el.hintChip.hidden = true;
  }

  function onHistoryClick(id) {
    if (S.busy) return;
    if (S.state === 'analyzing' || S.state === 'generating') return;
    const curId = S.result ? S.result.image.id : (S.image ? S.image.id : null);
    if (id === curId && !S.result) return;
    const item = S.history.find((h) => h.id === id);
    if (!item) return;
    commitUndo();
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
    const desc = el.descInput.value.trim();
    if (!desc) {
      toast('请先描述要修改的问题', 'error');
      el.descInput.focus();
      return;
    }
    if (!S.baseId) return;
    const preSnap = snapshot();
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
      S.featherCommitted = 0.012;
      pushUndoSnap(preSnap);
      setState('confirm');
    } catch (e) {
      toast('分析失败：' + (e && e.message ? e.message : e), 'error');
      setState('describe');
    } finally {
      S.busy = false;
      syncUndoUi();
    }
  }

  async function onGenerate() {
    if (S.busy) return;
    if (!S.baseId) return;
    if (!S.maskSpec.binary && !S.maskSpec.polygon && !S.maskSpec.bbox && (!S.maskSpec.strokes || !S.maskSpec.strokes.length)) {
      toast('蒙版为空，请先框选或涂抹要修改的区域', 'error');
      return;
    }
    const description = el.descInput.value.trim();
    const instruction = el.instrInput.value.trim();
    if (!description && !instruction) {
      toast('请先填写修复指令或问题描述', 'error');
      el.instrInput.focus();
      return;
    }
    const preSnap = snapshot();
    S.busy = true;
    setState('generating');
    let timer = null;
    try {
      if (!S.mock) {
        const confirmed = await S.api.confirm_limit(S.baseId, S.hintBox);
        if (confirmed && confirmed.ok === false) throw Error(confirmed.error);
      }
      const spec = { ...S.maskSpec, limit: S.hintBox, feather: Number(S.maskSpec.feather != null ? S.maskSpec.feather : 0.012) };
      const api = S.api;
      if (typeof api.unified_start !== 'function' || typeof api.unified_run !== 'function') {
        throw Error('当前桌面桥接不支持统一补丁替换，请重启应用');
      }
      const job = await api.unified_start(S.baseId, spec, description, instruction, {});
      if (!job || !job.ok) throw Error((job && job.error) || '无法开始补丁替换');
      const stop = document.getElementById('cancelPatchJob');
      stop.disabled = false;
      stop.onclick = async () => {
        stop.disabled = true;
        try {
          await api.unified_cancel(job.job_id);
          stop.textContent = '当前调用结束后停止';
        } catch (e) {
          stop.disabled = false;
          toast('取消请求失败，请重试', 'error');
        }
      };
      setUnifiedStage('queued', '正在准备补丁替换…', 0);
      timer = setInterval(async () => {
        try {
          const st = await api.unified_status(job.job_id);
          if (st && st.ok) setUnifiedStage(st.stage, st.message, st.round);
        } catch (e) { /* 轮询失败不打断主任务 */ }
      }, 350);
      const r = await api.unified_run(job.job_id);
      clearInterval(timer); timer = null;
      if (!r || !r.ok) {
        toast((r && r.error) || '补丁替换失败', 'error');
        setState('confirm'); el.instrInput.value = instruction;
        return;
      }
      S.result = r.result;
      S.comparePos = 0.6;
      pushHistory(r.result.image, r.result.label || '补丁替换', S.baseId);
      pushUndoSnap(preSnap);
      setState('result');
      await refreshEdits(S.result.image.id);
      const v = r.result.verification;
      if (v?.passed && v.rounds?.at(-1)?.ai?.requirements_met === true) {
        toast('修图要求与接缝评审通过', 'ok');
      } else {
        toast('未通过自动核验，当前图片仅供复核。请查看评审意见。', 'warn');
      }
      const overlaps = Array.isArray(r.result.overlaps) ? r.result.overlaps : [];
      if (overlaps.length) {
        const top = overlaps.reduce((a, b) => ((Number(b.ratio) || 0) > (Number(a.ratio) || 0) ? b : a));
        const pct = Math.round((Number(top.ratio) || 0) * 100);
        toast('新蒙版与「' + (top.label || top.edit_id || '其他修复') + '」重叠 ' + pct + '%，重叠区域会被重新生成', 'warn');
      }
    } catch (e) {
      if (timer) clearInterval(timer);
      toast('补丁替换失败：' + (e && e.message ? e.message : e), 'error');
      setState('confirm'); el.instrInput.value = instruction;
    } finally {
      if (timer) clearInterval(timer);
      const stop = document.getElementById('cancelPatchJob');
      stop.disabled = true;
      stop.onclick = null;
      stop.textContent = '停止修图';
      S.busy = false;
      renderLayers();
      syncUndoUi();
    }
  }

  async function onExport() {
    if (S.busy) return;
    const id = (S.state === 'result' && S.result) ? S.result.image.id : S.baseId;
    if (!id) return;
    const fmt = el.exportFmt.value;
    const quality = fmt === 'jpeg' ? Number(el.exportQuality.value) : 95;
    S.busy = true;
    syncUndoUi();
    el.btnExport.classList.add('loading');
    el.btnExport.disabled = true;
    try {
      const r = await S.api.export_image(id, fmt, quality);
      if (!r || r.canceled) return;
      if (!r.ok) { toast(r.error || '导出失败', 'error'); return; }
      let msg = '已导出：' + r.path + (r.color_profile ? '（按原图色彩配置 ' + r.color_profile + ' 输出）' : '');
      const v = r.verification;
      let level = 'ok';
      if (v) {
        if (v.passed) {
          msg += (v.scope && v.scope !== 'local' ? ' · 全图版本复读通过' : ' · 原图保护校验通过：选区外差异像素 0，最大绝对差 0') + (v.icc_identical ? '，ICC 一致' : '');
          if(r.audit) msg += ' · 验收记录见同名 .audit 目录';
        } else {
          const why = (v.reasons && v.reasons.length) ? v.reasons.join('；') : '存在未保留项';
          if (v.lossless_master === false) {
            msg += ' · 有损副本，不作为无损母版（' + why + '）';
          } else {
            msg += ' · 原图保护校验未通过：' + why;
            level = 'error';
          }
        }
      }
      const receipt=document.getElementById('receipt');
      receipt.hidden=false;receipt.dataset.failed=String(!v?.passed);
      receipt.textContent=msg;
      toast(msg, level);
    } catch (e) {
      toast('导出失败：' + (e && e.message ? e.message : e), 'error');
    } finally {
      S.busy = false;
      syncUndoUi();
      el.btnExport.classList.remove('loading');
      el.btnExport.disabled = false;
    }
  }

  function onNextFix() {
    if (S.busy || !S.result) return;
    commitUndo();
    const ri = S.result.image;
    S.image = { id: ri.id, name: ri.name, width: ri.width, height: ri.height, preview: ri.preview, color_profile: ri.color_profile || (S.image && S.image.color_profile) || '', has_icc: !!(ri.has_icc != null ? ri.has_icc : (S.image && S.image.has_icc)) };
    S.baseId = ri.id;
    S.result = null;
    S.edits = [];
    S.qa = [];
    renderLayers();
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
    commitUndo();
    S.result = null;
    S.edits = [];
    S.qa = [];
    renderLayers();
    resetRound();
    renderHistory();
    setState('describe');
  }

  /* ------------------------------ 设置 ------------------------------ */
  function openSettings() {
    const c = S.config || {};
    el.cliInfo.textContent = [c.project, c.model, c.effort].filter(Boolean).join(' · ');
    el.testResult.textContent = '';
    el.settingsModal.hidden = false;
    el.btnTest.focus();
  }
  function closeSettings() { el.settingsModal.hidden = true; }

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
    if (!file||S.busy||document.querySelector('dialog[open]')) return;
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
    el.btnTest.addEventListener('click', onTestConnection);
    el.settingsModal.addEventListener('mousedown', (e) => { if (e.target === el.settingsModal) closeSettings(); });
    document.addEventListener('keydown', (e) => {
      if (document.querySelector('dialog[open]')) return;
      if (!el.settingsModal.hidden) {
        if (e.key === 'Escape') closeSettings();
        return;
      }
      const tag = (e.target && e.target.tagName ? e.target.tagName : '').toLowerCase();
      const typing = tag === 'input' || tag === 'textarea' || tag === 'select';
      if (e.code === 'Space' || e.key === ' ') {
        if (typing || tag==='button') return;
        if (S.image) {
          if (!S.spaceDown) {
            S.spaceDown = true;
            document.body.classList.add('space-down');
          }
          e.preventDefault();
        }
        return;
      }
      if (typing) return;
      if ((e.ctrlKey || e.metaKey) && !e.altKey) {
        const k = (e.key || '').toLowerCase();
        if (k === 'z') {
          e.preventDefault();
          if (e.shiftKey) redo(); else undo();
          return;
        }
        if (k === 'y') {
          e.preventDefault();
          redo();
          return;
        }
      }
      if (e.key === '\\' || e.code === 'Backslash') {
        if (S.state === 'result' && S.result) {
          e.preventDefault();
          if (!e.repeat) setPeek(true);
        }
        return;
      }
      if (S.state !== 'confirm') return;
      if (e.key === '[' || e.key === ']') {
        // 快捷键：[/] 调整笔径，和 IOPaint 一致
        const v = Math.min(0.2, Math.max(0.02, S.brushSize + (e.key === ']' ? 0.01 : -0.01)));
        S.brushSize = Math.round(v * 100) / 100;
        el.brushRange.value = String(S.brushSize);
        e.preventDefault();
      }
    });
    document.addEventListener('keyup', (e) => {
      if (e.code === 'Space' || e.key === ' ') {
        if (S.spaceDown) e.preventDefault();
        releaseSpace();
        return;
      }
      if (e.key === '\\' || e.code === 'Backslash') {
        if (S.peeking) setPeek(false);
      }
    });
    window.addEventListener('blur', () => {
      releaseSpace();
      if (S.panDrag) S.panDrag = null;
      if (S.peeking) setPeek(false);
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
        commitUndo();
        if (S.result) { S.result = null; renderHistory(); }
        resetRound();
        setState('describe');
        return;
      }
      if (idx === 2 && S.state === 'result' && S.analysis) {
        commitUndo();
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
    el.btnRedescribe.addEventListener('click', () => {
      if (S.busy) return;
      if (S.state === 'confirm') commitUndo();
      resetRound();
      setState('describe');
    });
    el.btnExport.addEventListener('click', onExport);
    el.btnNextFix.addEventListener('click', onNextFix);
    el.btnDiscard.addEventListener('click', onDiscard);

    el.btnUndo.addEventListener('click', undo);
    el.btnRedo.addEventListener('click', redo);

    el.btnPeek.addEventListener('pointerdown', (e) => { e.preventDefault(); setPeek(true); });
    ['pointerup', 'pointerleave', 'pointercancel'].forEach((evt) => {
      el.btnPeek.addEventListener(evt, () => setPeek(false));
    });
    el.btnPeek.addEventListener('blur', () => setPeek(false));
    el.btnPeek.addEventListener('keydown', (e) => {
      if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); setPeek(true); }
    });
    el.btnPeek.addEventListener('keyup', (e) => {
      if (e.key === ' ' || e.key === 'Enter') setPeek(false);
    });

    el.btnClearHint.addEventListener('click', () => {
      if (!S.hintBox) return;
      commitUndo();
      S.hintBox = null;
      el.hintChip.hidden = true;
      redrawMask();
    });
    el.btnClearMask.addEventListener('click', () => {
      if (S.busy) return;
      if (!S.maskSpec.binary && !S.maskSpec.polygon && !S.maskSpec.bbox && !(S.maskSpec.strokes && S.maskSpec.strokes.length) && !S.activeStroke) return;
      commitUndo();
      delete S.maskSpec.binary;
      delete S.maskSpec.polygon;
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

    el.brushRange.addEventListener('input', () => { S.brushSize = Number(el.brushRange.value); });
    el.exportFmt.addEventListener('change', () => { el.exportQuality.disabled = el.exportFmt.value !== 'jpeg'; });

    el.imageHolder.addEventListener('pointerdown', onHolderDown);
    el.imageHolder.addEventListener('pointermove', onHolderMove);
    el.imageHolder.addEventListener('pointerup', onHolderUp);
    el.imageHolder.addEventListener('pointercancel', onHolderUp);
    el.imageHolder.addEventListener('auxclick', (e) => { if (e.button === 1) e.preventDefault(); });
    el.imageHolder.addEventListener('dblclick', (e) => {
      e.preventDefault();
      toggleOneToOne(e.clientX, e.clientY);
    });
    // 滚轮与 Ctrl+滚轮（含触控板双指捏合，浏览器会带 ctrlKey）都以鼠标所在位置为锚点缩放；
    // Alt+滚轮横向平移（向下滚 = 视图向右，与横向滚动条方向一致），不改变缩放
    el.stageView.addEventListener('wheel', (e) => {
      if (!S.image) return;
      e.preventDefault();
      const dy = e.deltaY * (e.deltaMode === 1 ? 16 : 1);
      if (!dy) return;
      if (e.altKey && !e.ctrlKey) {
        S.pan.x -= dy;
        clampPan();
        applyHolderPos();
        return;
      }
      zoomAt(S.zoom * Math.exp(-dy * 0.0015), e.clientX, e.clientY);
    }, { passive: false });
    el.btnZoomIn.addEventListener('click', () => zoomBy(1.25));
    el.btnZoomOut.addEventListener('click', () => zoomBy(1 / 1.25));
    el.btnFit.addEventListener('click', fitCanvas);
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

    const g = S.api.unified_replace
      ? await S.api.unified_replace(S.baseId, { bbox: S.maskSpec.bbox, strokes: [], feather: 0.012 }, desc, S.analysis.repair_instruction, {})
      : await S.api.generate(S.baseId, desc, S.analysis.repair_instruction, {
        bbox: S.maskSpec.bbox, strokes: [], feather: 0.012,
      }, true, false);
    if (g && g.ok) {
      S.result = g.result;
      S.comparePos = 0.56;
      pushHistory(g.result.image, g.result.label, S.baseId);
      setState('result');
      await refreshEdits(S.result.image.id);
    }
  }

  /* 仅供 ?preview=1 截图直达：zoom=真实百分比、peek=1 按住看原图 */
  function applyPreviewParams(params) {
    if (!S.image) return;
    const z = params.get('zoom');
    if (z) {
      const pct = Number(z);
      if (isFinite(pct) && pct > 0) {
        layoutImage();
        if (S.fit.w > 0) {
          const target = (pct / 100) * S.image.width / S.fit.w;
          S.zoom = Math.min(MAX_ZOOM, Math.max(1, target));
          S.pan = { x: 0, y: 0 };
          layoutImage();
        }
      }
    }
    if (params.get('peek') === '1' && S.state === 'result' && S.result) setPeek(true);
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
    studio=window.setupStudio({S,el,toast,setState,commitUndo,applyImage,pushHistory,refreshEdits,redrawMask,onExport});

    let boot = null;
    try { boot = await api.bootstrap(); } catch (e) { boot = { ok: false, error: String(e) }; }
    if (boot && boot.ok) S.config = boot.config;
    else {
      S.config = {};
      if(!dead)toast(boot?.error||'读取会话配置失败','error');
    }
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
      applyPreviewParams(params);
      if (params.get('settings') === '1') openSettings();
    } else {
      setState('empty');
      if (params.get('settings') === '1') openSettings();
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
