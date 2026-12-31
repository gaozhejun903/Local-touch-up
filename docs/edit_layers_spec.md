# 编辑层（edit layers）与只读自检 —— 实现契约 v1

2026-12-31。背景：用户确认「每次修改都是在之前修改结果的基础上继续改」（生成上下文 = 当前合成图）。需要解决的是：版本是线性链，撤销只能整版回退，不能单独关闭/重新生成某一次修复；新旧蒙版重叠时没有任何提示；原图缺少显式只读标记；缺少对补丁质量的只读检查。

本文件是后端、前端两个工作包共同遵守的冻结契约；所有 JSON 字段名、错误文案口径、DOM id 以此为准。

## 1. 数据模型（后端 `app/core/bridge.py`）

- `self.edits: dict[str, dict]`，键为 `edit_001`、`edit_002`…（`self.edit_counter` 自增）；`self.root_of: dict[str, str]`（任意版本 id → 原图版本 id）。
- 每条 edit 记录：
  - `id`, `order`（同一 root 内递增，从 1 开始）, `root_id`, `label`（"修复 N"，沿用 `repair_counter` 的编号）, `enabled`（bool）, `needs_review`（bool，默认 False）
  - `image_id`：该层最近一次生成/重生成时产出的版本 id
  - `bbox`: `[x0, y0, x1, y1]` 像素整数（= `make_edit_crop` 的 `crop_box`）
  - `rgb`: `np.float32 [h, w, 3]`（0–255，`compute_patch` 输出的生成块浮点值）
  - `alpha`: `np.float32 [h, w]`（0–1，羽化后的合成权重）
  - `mask_spec`：当时送进来的归一化蒙版 dict（bbox/strokes），供重生成时重新栅格化
  - `feather`, `color_match`, `poisson`, `description`, `instruction`, `mode_used`, `tiles`, `crop_side`, `elapsed_ms`
  - `overlaps`: `[{"edit_id", "label", "ratio"}]`（创建/重生成时与其它**启用**层的硬重叠比例，ratio ≥ 0.02 才记录）
- 版本 meta 新增：导入时 `locked=True, is_original=True, edit_ids=[], root_id=自身`；每个生成/重合成版本写 `root_id`、`edit_ids`（按应用顺序的 edit id 列表）、`edit_id`（生成该版本的新层 id，重合成为 None）；`self.latest_by_root[root_id]` 记录该 root 最新版本 id。
- `_image_info` 额外返回：`locked`、`is_original`、`edit_id`、`root_id`（原字段不变）。

## 2. 规则

1. **原图只读**：原图版本永不覆盖、不可作为删除对象（前端本就无删除按钮，`locked/is_original` 用于显式标注）。
2. **生成上下文**：`generate` 仍以传入的 `image_id`（当前合成图）为底裁 crop、调模型（现有链路不变）。
3. **补丁层**：只把蒙版内像素（`alpha` 加权）记为新层，`composite_edits(root, 启用层按 order)` 纯像素合成得到新版本，不再调模型。
4. **分支规则**：从旧版本继续生成时，以该版本 meta 的 `edit_ids` 为准，把 root 下所有层的 `enabled` 对齐为该集合（不在其中的关闭、在其中的重新打开——撤销回旧版本后直接生成/切换也能还原该版本的应用集合），新建层 `enabled=True`。
5. **重叠**：新层的硬蒙版（`alpha > 0.5`）与其它启用层求交，`ratio = 交 / 新层面积`，返回并由前端提示；后层优先（合成顺序即 order）。
6. **需复检**：关闭/删除/重生成某层后，同一 root 中 `order` 更大、仍启用且与其 `overlaps` 中 ratio ≥ 0.02 的层置 `needs_review=True`；重生成/重新启用该层时清掉自己的 `needs_review`。
7. **失败原子性**：`regenerate_edit` 提供方报错时，层记录与版本不得有任何改动，返回中文错误。

## 3. 成像函数（`app/core/imaging.py`）

- `compute_patch(orig_img, gen_fit, crop_box, mask_full_bool, feather, color_match=True, poisson=False) -> {"bbox": (x0,y0,x1,y1), "rgb": float32[h,w,3], "alpha": float32[h,w]}`：把现 `blend_back` 的内部计算抽出，数学结果保持不变。
- `blend_back(...)` 改为 `compute_patch` + 回贴，现有测试（蒙版外逐位不变、泊松、颜色匹配）必须继续通过。
- `composite_edits(root_img, edits) -> PIL.Image`：`base=np.asarray(root,float64)`，按传入顺序对每个 `{bbox, rgb, alpha}` 做 `base[y0:y1,x0:x1] = region*(1-a)+rgb*a`，最后 `clip(rint)->uint8`；无层时逐位等于原图。单层结果与 `blend_back` 容差 ≤ 1。

## 4. 后端 API（全部返回可 JSON 序列化 dict；异常捕获为 `{"ok": False, "error": 中文}`）

### 4.1 `generate(...)`（既有签名不变，返回扩展）
`result` 增加 `"edit_id": "edit_001"`、`"overlaps": [{"edit_id","label","ratio"}]`。
新版本由 `composite_edits(root, 启用层)` 产出（不要再用 `blend_back(parent, ...)` 直接当版本），保证后续重放完全一致。

### 4.2 `list_edits(image_id)`
```json
{"ok": true, "root_id": "img_001",
 "original": {"id": "img_001", "name": "...", "width": 1600, "height": 1067, "locked": true},
 "edits": [{"id": "edit_001", "order": 1, "label": "修复 1", "enabled": true, "needs_review": false,
            "bbox_px": [x0,y0,x1,y1], "overlaps": [{"edit_id": "edit_000", "label": "修复 0", "ratio": 0.12}],
            "instruction": "...", "feather": 0.012, "mode_used": "masked_edit"}]}
```
`image_id` 可为同一 root 下任意版本；按 `order` 升序；`unknown image` → `{"ok": false, "error": "找不到指定的图片版本"}`。

> 2026-12-31 修订：`enabled` 按 **`image_id` 这个版本实际应用的图层（`meta.edit_ids`）** 返回，而不是全局开关；`check_edits(image_id)` 的启用集合、`final` 合成与 `below` 也按同一版本口径计算。这样前端 `Ctrl+Z` 回退到旧版本时，图层列表/自检与画面保持一致。

### 4.3 `set_edit_enabled(edit_id, enabled, base_image_id=None)`
严格布尔语义（缺省按 `bool(enabled)`）。**可选 `base_image_id`**：前端传入当前显示的版本 id；提供时先把全局启用开关对齐到该版本的 `edit_ids`（`_sync_enabled_to_version`），再应用本次切换，且新版本 `parent_id` = `base_image_id`。用于「先点开关 → Ctrl+Z 回退 → 再点开关/生成」时以画面为准，不丢另一层。`base_image_id` 不存在 → `找不到指定的图片版本`；不属于同一原图 → `该版本不属于这张原图，无法在其上操作修复图层`。切换后重合成，产出**新版本**并更新 `latest_by_root`；返回与 `generate` 同形的 `result`：`{"image": {...}, "parent_id": 基准版本或旧最新版本, "label": "重新合成", "mode_used": "recomposite", "elapsed_ms": 0, "note": "已按启用的修复图层重新合成", "edit_id": null}`。未知 edit → `{"ok": false, "error": "找不到这条修复记录"}`。

### 4.4 `remove_edit(edit_id, base_image_id=None)`
同上支持可选 `base_image_id`（先对齐再删除）。从 `self.edits` 删除并重合成；返回同 4.3 的 `result` 形状，另加 `"removed": {"id", "label"}`。

### 4.5 `regenerate_edit(edit_id, instruction=None, description=None, base_image_id=None)`
可选 `base_image_id`：提供时先把全局启用开关对齐到该版本再重生成；`parent_id` = `base_image_id`。
- 上下文 = `composite_edits(root, 同 root 中 order 更小且 enabled 的层)`（不管当前层是否启用）。
- 用该层 `mask_spec` 重新栅格化蒙版、`make_edit_crop` 裁切，复用与 `generate` 相同的分块/提供方调用逻辑（建议抽私有 `_synthesize_patch(base_img, mask_arr, description, instruction, feather, color_match, poisson)`）。
- 成功后原地替换该层 `rgb/alpha/bbox/mode_used/tiles/crop_side/elapsed_ms`（以及传入的新说明/指令），`needs_review=False`，重新计算 `overlaps`，重合成，返回 `generate` 同形 `result`，其中 `label` = 该层 `label`，`note` = `"已重新生成该区域（以上下层为上下文）"`。
- 该层保持原有 `enabled` 状态；仅当它启用时才会出现在新合成里（禁用层重生成不报错，返回的版本仍按启用集合合成）。

### 4.6 `check_edits(image_id)`（只读，不生成、不改状态）
```json
{"ok": true, "edits": [{"edit_id": "edit_001", "label": "修复 1", "enabled": true,
  "seam_delta": 3.21, "noise_ratio": 1.05, "flag": "ok"}]}
```
未启用层：`seam_delta/noise_ratio` 为 `null`，`flag="skip"`。计算口径（numpy/cv2，全分辨率布尔数组）：
- `mask = alpha > 0.5`（放在 bbox 内全图坐标）；`kernel=np.ones((5,5),uint8)`；`core=erode(mask,kernel)`，`inner=mask & ~core`，`outer=dilate(mask,kernel) & ~mask`。
- `seam_delta` = `‖mean(final[inner]) − mean(base[outer])‖₂`（0–255 的 RGB 欧氏距离；`base` = 仅其下方层的合成，`final` = 当前启用层全部合成）。
- `noise_ratio` = `std(Laplacian(gray(final)))[core] / std(...)[outer]`；`core` 或 `outer` 为空、或分母 < 1e-6 时为 `null`。
- `flag="check"` 当 `seam_delta > 15`，或 `noise_ratio` 非空且不在 `[0.35, 1.8]`；否则 `"ok"`。数值保留两位小数。（噪声比下限由 0.6 放宽到 0.35：生成补丁普遍比自然纹理略平滑，0.6 会把正常补丁也标黄；用 DemoProvider 本地修补端到端实测后调整，接缝阈值不变。）

## 5. 前端契约（`app/web/`）

### 5.1 DOM（`index.html`）
在 `data-for="result"` 区块的 `ai-card` 之后、`export-row` 之前插入：
```html
<div class="layers-block" id="layersBlock" hidden>
  <div class="control-row"><span class="field-label">修复图层</span><span class="muted layers-tip">关闭某层会从原图重新合成，不影响其他层</span></div>
  <ul class="layers-list" id="layersList"></ul>
</div>
```
每行（`li.layer-item`，带 `data-edit-id`）：
- `input type=checkbox`（`.layer-toggle`，checked=enabled，`aria-label="启用 修复 N"`）
- 名称 `.layer-name`（label）+ 状态行 `.layer-meta`：`与「修复 2」重叠 18%`（有 overlaps 时）、`需复检`（`.layer-tag.warn`，needs_review 时）、自检 `接缝 3.21 · 纹理 1.05`（`.layer-qa`，flag=check 时加 `.warn`；flag=skip 显示 `已关闭`）
- 按钮 `.layer-regen`「重生成」、`.layer-del`「删除」
- 忙碌时（`S.busy` / analyzing / generating）行内按钮与复选框 disabled。
- 胶片条首项（原图）子文案改成 `只读`，title 说明“原图只读，不会被覆盖或删除”。

### 5.2 行为（`app.js`）
- 新增 `S.edits = []`、`S.qa = []`；`refreshEdits(imageId)`：并行调 `list_edits` + `check_edits`，写入状态并 `renderLayers()`；`querySelector('#layersBlock').hidden = !S.edits.length`。
- 调用时机：`onGenerate` 成功后、`onToggleEdit/onRemoveEdit/onRegenerateEdit` 成功后、`previewState` 生成完成后、`restoreSnapshot` 后若 `state==='result' && S.result` 则补一次刷新（imageId 用 `S.result.image.id`）。
- `onGenerate` 成功后若 `r.result.overlaps.length`：额外 `toast('新蒙版与「<label>」重叠 <pct>%，重叠区域会被重新生成', 'warn')`（多条时取最大 ratio 的那条；`toast()` 已支持 kind 参数，样式加 `.toast.warn`）。
- `onToggleEdit(editId, enabled)`：`preSnap=snapshot()`；`S.busy=true`；调 `api.set_edit_enabled(editId, enabled)`；失败 toast 错误并 `refreshEdits` 回滚勾选；成功：`S.result = r.result`（含 image/parent_id/label/note/mode_used/elapsed_ms）、`pushHistory(r.result.image, r.result.label||'重新合成', r.result.parent_id || S.baseId)`、`pushUndoSnap(preSnap)`、`setState('result')`、`await refreshEdits(S.result.image.id)`、`toast('已重新合成','ok')`；finally `S.busy=false; syncUndoUi()`。
- `onRemoveEdit(editId)`：同上，调 `api.remove_edit(editId)`，toast `已删除该层并重新合成`。
- `onRegenerateEdit(editId)`：保存 `prevResult`；`S.busy=true; setState('generating')`；调 `api.regenerate_edit(editId)`；失败恢复 `S.result=prevResult; setState('result')` + toast；成功同 `onGenerate` 收尾（`S.comparePos=0.6`、pushHistory、pushUndoSnap、setState('result')、refreshEdits、toast `已重生成该区域`）。
- `setState('result')` 的 `modes` 映射增加 `recomposite: '图层重合成'`。
- `DeadBridge` 补齐 `list_edits/set_edit_enabled/remove_edit/regenerate_edit/check_edits` 失败桩。

### 5.3 `MockBridge`（`?preview=1` 内部预览与交互测试用）
- 维护 `edits` 数组与一个“当前图片 id”：`generate` 追加 `edit_00N`（label `修复 N`，enabled，needs_review:false），与前一条启用层计算 bbox 交叠比例 `ratio = inter/newArea`（>0.05 才写入 `overlaps`）并随 `result` 返回、`result.edit_id` 一并返回。
- `list_edits(image_id)`、`check_edits(image_id)`（启用行给确定值 `seam_delta: 3.2, noise_ratio: 1.05, flag: 'ok'`，关闭行 `null/null/'skip'`）、`set_edit_enabled`（切换并产出新版本 id，`label:'重新合成'`，`mode_used:'recomposite'`，按第 2 节规则置 `needs_review`）、`remove_edit`、`regenerate_edit`（清自身 needs_review，把与之重叠且更高 order 的启用层置 needs_review，产出新版本）全部实现，返回形状与后端一致。
- 所有返回的 image 用现有 `SAMPLE` 预览与 1600×1067 尺寸。

### 5.4 样式（`styles.css`）
沿用现有亮色液态玻璃 token；`.layers-block` 顶部细分割线；`.layers-list` 无默认列表样式；行 `display:grid` 或 flex，长文案换行不溢出；在 1120×720 下不产生横向滚动；`.toast.warn` 用琥珀色描边/文字。

## 6. 测试要求

- 后端（`tests/test_core.py`，unittest，`python -m unittest tests.test_core` 全绿）：至少覆盖——原图 locked/is_original；两次生成记录两层且 `list_edits` 顺序/标签正确；`set_edit_enabled(False)` 后该层区域回到“下层合成”的像素、其它层区域不变，重新启用后与完整结果一致（容差 ≤1）；`remove_edit`；`regenerate_edit` 替换补丁、上下文只含下层、失败原子性（计数不变）、重叠上层被标 `needs_review`；`generate` 重叠返回 `overlaps` 且 ratio 合理、不重叠为空；从旧版本生成会关闭后续层（`enabled=False`）；`check_edits` 在明显偏色补丁上 `flag='check'`、匹配补丁 `ok`、关闭层 `skip`；`composite_edits` 无层时与原图逐位一致。
- 前端（`tests/shots/_interact.py`，`python tests/shots/_interact.py` 必须 `failed=0 errors=0`）：在脚本末尾**新开一次页面会话**（避免影响既有版本数断言）走 Mock：生成→图层面板可见 1 行并有自检文案→取消勾选出现“重新合成”版本与 toast→重新勾选→「重生成」→「删除」后面板隐藏；再验证“继续修下一处”后再生成时出现含“重叠”的 toast 且图层 2 行；原图行显示“只读”。既有全部断言不得回退。

## 7. 文件归属

- 后端工作包：`app/core/bridge.py`、`app/core/imaging.py`、`tests/test_core.py`；不得改 `app/web/**`、`tests/shots/**`、README、docs。
- 前端工作包：`app/web/app.js`、`app/web/index.html`、`app/web/styles.css`、`tests/shots/_interact.py`；不得改 `app/core/**`、`tests/test_core.py`、README、docs。
