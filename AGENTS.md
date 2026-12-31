# AGENTS.md - LocalRetouch 项目工作约定

## 最高优先级：AI 局部再生成及原图保护要求

在本项目内，**每次调用 AI 都必须使用并遵守** [`docs/ai_local_regeneration_protection.md`](docs/ai_local_regeneration_protection.md) 中的 20 条《AI 局部再生成及原图保护要求》。它同时约束：

- 应用运行时的每一次中转站调用（`/chat/completions` 分析、`/images/edits` 重绘）与合成、导出流程；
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

### 常用命令

```powershell
$env:PYTHONIOENCODING='utf-8'
python -m unittest tests.test_core      # 后端单元测试（离线桩，不联网）
python build_exe.py                     # 重新打包 dist\LocalRetouch\LocalRetouch.exe
dist\LocalRetouch\LocalRetouch.exe --selftest out.json
```

改完前端或后端源码后，用户运行的是 `dist\LocalRetouch\LocalRetouch.exe`，必须重新打包，否则新行为不会生效。
