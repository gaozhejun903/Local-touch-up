# AGENTS.md - LocalRetouch 项目工作约定

## 最高优先级：AI 局部再生成及原图保护要求

在本项目内，**每次调用 AI 都必须使用并遵守** [`docs/ai_local_regeneration_protection.md`](docs/ai_local_regeneration_protection.md) 中的 20 条《AI 局部再生成及原图保护要求》。它同时约束：

- 应用运行时的每一次Codex CLI 调用（分析、重绘）与合成、导出流程；
- 任何 AI 助手在本项目内做的修图、合成、导出、验收与代码改动。

代码中的单一事实来源是 `app/core/policy.py`（规则原文、约束句、版本号）。改代码时不得弱化这 20 条，也不得删除提示词里的约束注入。

### 每次调用 AI 的硬性清单

1. 原图只读：不覆盖原文件，成品另存；用原始分辨率原图做合成底图，不用缩略图、预览图、截图或二次压缩图。
2. 每次请求都带规范约束：分析调用带 `ANALYZE_PROMPT_CONSTRAINTS_ZH`，重绘调用带 `EDIT_PROMPT_CONSTRAINTS_EN`（经 `providers.py` 自动注入，不要绕过）。
3. 蒙版是唯一写权限边界：参考区可大于蒙版，写入只发生在蒙版内；羽化只在蒙版内部向内过渡；要扩大修改范围必须先向用户说明并由用户重新指定。
4. 合成从原图像素副本起步，只写蒙版内像素（原 ICC 空间）；合成后门禁校验蒙版外差异必须为 0，否则拒绝保存。
5. 母版只用无损格式（PNG / TIFF）；JPEG / WebP 只是有损副本，回执写明 `lossless_master: false`。
6. 导出后必须重新打开文件逐像素比对（蒙版外差异像素 = 0、各通道最大绝对差 = 0）并校验 ICC 字节一致；任何指标未通过都如实写入 `verification.reasons`，禁止宣称完全无损。
7. 遇到当前架构不支持的源图（16 位、CMYK、EXIF 非 1 方向、HDR 等），按回执如实说明未保留的信息，不要假装通过。

### 补丁替换和自动核验

保留 dev/main 浅色工作台及补丁来源选择。本机路径使用 Codex 生成补丁和 Photoshop 自动融合。远程路径通过 Adobe 生成素材，在本地 CPU 按蒙版合成，可选择手动预览或自动核验。不得静默切换、重复发送或自动扩大选区。保留 Codex 独立生成、裁片往返、本地导入、反光与溢色、原片材质和独立摄影工具。

- 自动核验最多两轮。云端重生成仅在确认时勾选后允许，未选时需要新素材则保留待复核候选。未标记 ICC 的回传须确认按 sRGB 解释。

- Codex 生成补丁：复用 `providers.py` 的 Codex CLI 与 `EDIT_PROMPT_CONSTRAINTS_EN`，补丁 PNG 写入 `runtime/unified/<job>/roundN-codex-patch.png`；原图只读。
- Photoshop 自动融合：`app/core/photoshop.py` 在独立子进程 `app/core/ps_worker.py` 中通过 win32com 调用已注册的 `Photoshop.Application`（Adobe Photoshop 2023），默认超时 150 秒；不要依赖用户手动操作，不要用 Photoshop 覆盖原图，结束时关闭本次启动的实例与文档。前置条件：本机安装 Photoshop 2023 且当前 Python 环境安装 `pywin32`（见 `requirements.txt`）。
- 保护门禁：Photoshop 结果必须是同尺寸 8 位 RGB PNG；只接受蒙版内像素，蒙版外差异必须为 0（轻微漂移按原像素重合成并复验，异常大范围变化拒绝），最终仍走 `bridge._generate` 与 `imaging.diff_report` 零差异门禁，导出逐像素复验与 ICC 校验不得弱化。
- 核验：本地 `seams`/`fusion` 接缝指标与 Codex 视觉审查（提示注入 `ANALYZE_PROMPT_CONSTRAINTS_ZH`，严格 JSON：`smooth`/`issue_type`/`suggestion`/`needs_regenerate`）任一认为不顺畅即二次处理；Codex 失败/超时/解析失败时降级为本地指标并在 `verification` 中如实标注 `degraded`/`local_only`，禁止静默假通过。二次仍不通过时返回版本但标注「未通过自动核验/需要人工检查」，图层 `needs_review=true`。
- 每轮参数、输出与核验结论写入 `result.verification.rounds`，界面进度与结果页展示中文状态。细则见 `docs/unified_patch_flow.md`。

### 常用命令

```powershell
$env:PYTHONIOENCODING='utf-8'
python -m unittest tests.test_core      # 后端单元测试（离线桩，不联网）
python -m unittest discover -s tests -p "test_*.py"   # 全套（含统一流程与可选真实 Photoshop 集成测试）
python run_app.py --selftest "$env:TEMP\lr-unified-selftest.json"
python build_exe.py                     # 重新打包 dist\LocalRetouch\LocalRetouch.exe
dist\LocalRetouch\LocalRetouch.exe --selftest out.json
```

真实 Photoshop 集成测试在未安装或不可用时自动跳过；本机可用时会真实启动 Photoshop 融合假补丁并在结束后关闭本次启动的进程。

改完前端或后端源码后，用户运行的是 `dist\LocalRetouch\LocalRetouch.exe`，必须重新打包，否则新行为不会生效。
