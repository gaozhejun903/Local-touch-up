# 本机 Photoshop 与 Adobe 云端的补丁替换和核验

选区绘制、浅色背景去阴影的触发条件、分区处理和交付检查见[图像补丁规范](图像补丁规范.md)。

## 在浅色工作台选择路径

「手动选区」下的「补丁来源」保留手动预览、裁片往返、本地导入和反光校正。自动核验使用相同的原图保护和导出门禁。

- 本机自动融合使用 `backend=local`。预检本机 COM 后才生成补丁。下文的本机安装步骤、进程管理和 Photoshop 输出校验只适用于该路径。
- Adobe 云端使用 `image_instruct_edit` 获取局部素材，回传通过 `placement.place` 校验并对齐。本机无需安装 Photoshop。默认由用户预览并选择融合候选。勾选自动模式后，`backend=cloud` 且须显式确认 `allow_cloud=true`，本地 CPU 可采用 N/N+ 原片材质或浅色背景去阴影。确认时说明未标记的回传按 sRGB 处理，原片按其 ICC 合成。
- 自动核验会将四张图和指令交给 Codex。只有单独同意 `allow_retry=true` 才会再次请求 Adobe 生成。未授权、第二次 Adobe 请求失败时，第一轮通过像素门禁的候选只作待复核版本。取消、越界或过期时不提交。两个路径不会相互回退。
- 工程中保留核验记录和待复核标记。手工继续修复后，旧记录仅对应当时的候选，不代替成品复读。云端如需再次生成，从新选区或原选区重新确认。

## 本机自动融合


1. **Codex 生成本地局部补丁**：复用 `app/core/providers.py` 的 Codex CLI 调用与 `policy.with_edit_constraints` 保护提示，在运行目录 `runtime/unified/<job_id>/roundN-codex-patch.png` 保存补丁 PNG（原图只读，不覆盖原文件）。
2. **本机 Photoshop 自动融合**：`app/core/photoshop.py` 在独立子进程中通过 `win32com.client.Dispatch("Photoshop.Application")` 调用本机 Photoshop 2023，打开基准图与带透明蒙版的补丁层，合并图层并导出 PNG。默认超时 150 秒；工作进程单独运行，不占用 WebView 线程。
3. **AI 评审**。通过像素保护检查后，AI 对照原始描述和指令检查成片。本地指标同时检查接缝。首轮通过即结束。
4. **修正与复评**。每个任务最多评审两轮，超时、无效回复同样计入。第二轮仍未通过时，版本标明待复核。

## 本机前置条件（Photoshop）

- Windows 已安装 Adobe Photoshop 2023，且 COM ProgID `Photoshop.Application` 已注册（LocalServer32 指向 `Photoshop.exe /Automation`）。
- 当前 Python 环境已安装 `pywin32`（已加入 `requirements.txt`）。缺少时界面会提示安装命令，接口返回中文可操作错误。
- 第一次自动调用时 Photoshop 可能启动较慢（本机约 12–16 秒），请保持桌面可交互；若被登录/弹窗阻塞会按超时错误返回。
- 程序只关闭本进程打开的文档；若调用前 Photoshop 未运行，结束时会退出本次启动的实例；若用户本来已打开 Photoshop，不强制退出用户实例。
- 工作文件写入 `runtime/unified/<job_id>/roundN/`，不写入原始照片，也不依赖用户手动操作 Photoshop。

## Photoshop 调用与保护门禁

- 融合参数：`feather_width`（只向蒙版内部过渡的羽化宽度，像素）与 `color_match`（启用 Lab 明暗/色彩匹配）。
- 输入：基准图与补丁 RGBA 按未标记 sRGB 数值写入工作目录（避免 Photoshop 色彩设置自动转换像素），原图 ICC 仍由现有保护流程在最终版本与导出时保留并校验。
- 输出校验：必须是同尺寸 8 位 RGB PNG；不接受透明通道、16 位或未知 ICC（输出无 ICC 时按 sRGB 工作空间解释）。
- 蒙版外门禁（`photoshop.enforce_boundary`）：导出结果蒙版外必须与基准图逐像素一致。轻微差异（最多 8 个色阶且影响不超过蒙版外 25%）会按基准图原像素重新合成并复验；差异更大（疑似全图修改或色彩空间转换）直接拒绝该结果。
- 最终版本仍走 `bridge._generate` 的原生像素合成与 `imaging.diff_report` 零差异门禁；导出后仍走逐像素与 ICC 复验。

## 核验判定规则

### 本地接缝指标（`unified.local_seam_review`）

在蒙版周边上下文上调用 `seams.Boundary.evaluate` 与 `seams.score_all`，并补充 `check_edits` 同类的接缝色差与拉普拉斯噪声比。以下任一情况判定为明显不顺畅：

- Boundary 报告有效变化缺失、核心区原影回流、局部色差超过参考阈值、连续亮度跳变、新增平行双边、关键结构无法验证、结构偏移超过 1 px、结构角度变化超过 3°、纹理差异偏大；
- 融合前后蒙版内没有有效变化；
- `seam_delta > 15`（内外环平均 RGB 欧氏距离）；
- `noise_ratio` 超出 `0.35–1.8`；
- 综合代价 `score > 1.0`；
- 没有可评估的接缝样本（`可评平滑边界不足 60%`、`缺少有效参考方向`、`无可信平滑段` 仅记为提示，不单独作为失败硬条件，但不能在完全无样本时静默通过）。

### AI 评审与复评

每次评审通过 `providers.py` 发送四张图，依次为融合后局部裁片、融合前同位置裁片、对应黑白蒙版和融合后全图预览。裁片最长边 1024 像素，预览最长边 1280 像素。评审附上完整的原始描述、指令、本地检查结果及上一轮反馈，保留 `ANALYZE_PROMPT_CONSTRAINTS_ZH`。重生成统一补丁图层时也检查上层叠加后的可见结果。

通过时的 JSON 示例如下。

```json
{"requirements_met":true,"smooth":true,"issue_type":"无","suggestion":"","needs_regenerate":false}
```

三个布尔字段必须是真正的布尔值。问题类型必须是非空文本，建议必须是文本。目标不符合、接缝不自然、仍需重绘或本地检查未通过，均不能标为通过。

| 首轮情况 | 第二轮动作 |
| --- | --- |
| 目标未完成、保留内容受损、AI 要求重绘或判定内容错误 | 沿用原图和蒙版，结合反馈生成新补丁，再由 Photoshop 合成 |
| 仅接缝或本地检查未通过 | 根据接缝反馈生成新补丁，再由 Photoshop 融合 |
| 评审不可用，本地检查通过 | 原样复评候选图，不重新生成或融合 |
| 评审不可用，本地检查未通过 | 根据本地检查结果生成新补丁，再由 Photoshop 融合并复评 |

每次调用 Photoshop 融合前都必须先成功生成本轮补丁并校验哈希和尺寸。生成失败时立即停止。第二轮沿用第一轮的颜色匹配设置，增加向内羽化宽度，最大为 128 像素。只有原样复评时才沿用首轮候选图，此时不调用 Photoshop。

默认每次评审超时 240 秒。服务不可用或解析失败记录 `degraded=true`，不能仅靠本地指标放行。首次失败后复评成功时，保留第一次的错误记录。最终以第二轮实际结论为准。两轮用尽时，不再自动调用 AI。未获通过的候选版本标记为待复核，保留 `verification.passed=false`、`needs_manual_review=true`、`needs_review=true`。取消后等待正在执行的调用结束，不启动下一轮。

每一轮在 `runtime/unified/<任务编号>/roundN/` 保存 `review.json` 和四张送审图。保存版本前，重新计算实际合成图的 RGB 字节哈希，与送审候选的 `candidate_sha256` 比较。不一致时拒绝保存。导出后仍需独立检查像素和 ICC。

## 记录与界面

- `result.verification`（同时保存在版本 meta 与图层记录）包含：`pipeline`、`passed`、`needs_manual_review`、`degraded`、`method`、`final_round`、`reasons`、`rounds[]`、`work_dir`、`elapsed_ms`。
- 每轮 `rounds[i]` 包含：`round`、`patch`（补丁 PNG 路径、哈希、裁切框、是否复用）、`photoshop`（参数、输出路径、Photoshop 版本/耗时/边界修复记录）、`local`（本地指标与原因）、`ai`（是否可用、结论、问题类型、建议、错误）、`review_images`（核验裁片路径）、`passed`、`decision`、失败原因及 `retry_mode`。
- 前端进度面板按「Codex 生成局部补丁 → 本机 Photoshop 融合 → Agent 核验接缝 → 自动二次处理 → 完成与核验结果」显示中文状态；结果页显示通过/未通过、核验方式与每轮摘要。

## 测试

离线单元测试见 `tests/test_unified.py`（假 Codex、假 Photoshop、假审查器覆盖正常通过、首轮不顺畅二次通过、补丁重生成、二次仍失败、Photoshop 异常、Codex 异常、降级、严格 JSON 校验与蒙版外门禁）。真实 Photoshop 集成测试见 `tests/test_photoshop_integration.py`（未安装或不可用时自动跳过，本机用本地假补丁/模拟 Codex 跑通并在结束时关闭本次启动的 Photoshop）。整套命令：

```powershell
$env:PYTHONIOENCODING = 'utf-8'
python -m unittest discover -s tests -p "test_*.py"
python run_app.py --selftest "$env:TEMP\lr-unified-selftest.json"
```
