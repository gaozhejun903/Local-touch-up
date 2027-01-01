# 四份规范的实现与回归记录

本轮使用 Windows x64、Python 3.13.9 和 WebView2。文档中的旧项目路径按仓库根目录解析。源码和仓库内 EXE 共用 runtime 目录。运行方法见 [README](../README.md)。

## 功能与验证范围

| 规范 | 已接入的操作 | 仍需人工或外部条件的部分 |
|---|---|---|
| [局部图片替换](../modify/局部图片替换与选区外原色保护工作流规范.md) | 限制框、手绘、多边形、二值蒙版、独立保护区；界面统一为「Codex 生成局部补丁 → 本机 Photoshop 自动融合 → Agent 核验接缝 → 必要时自动二次处理」。可保存 .lrproj 和分层 PSD | 需要本机 Photoshop 2023 与 pywin32。接缝核验结合本地指标与视觉模型，Codex 不可用时明确降级；二次仍不通过会标注人工检查。PSD 提供 RGB 栅格层、蒙版和合并预览，未在 Photoshop 内实测重算。工程保留当前基准和图层，无法恢复全部撤销历史 |
| [AI 局部再生成](../modify/AI局部再生成与选区外零偏差修图工作流.md) | 原片与蒙版哈希、冻结选区、只读合成、拒绝覆盖、临时导出后复读、像素与 ICC 门禁、同名 .audit 目录、实际变化图、元数据差异及 30 项清单 | 检查清单区分机器判定、待人工复核和不适用项。JPEG 仅作分享。精确验收限方向正常的单帧 8 位 RGB，16 位、HDR、透明通道等不承诺无损 |
| [摄影降噪与锐化](../modify/摄影降噪与锐化设计规范.md) | 自动与手选原尺寸切片、留出验证、亮色度估计、双阶段 BM3D、纹理回填、色度双边滤波、多尺度锐化、重叠分块、锁定区域、候选比较、取消、偏好与批量。智能模式经确认后请求结构化参数建议，支持预算、重试、复核、回退 | 在线服务用离线模拟验证，未上传照片。可选分割需自行提供兼容 SegFormer ONNX，本轮未加载真实权重。费用上限无法核算时只走本地。候选缓存限定在单张照片单次任务内 |

摄影增强由用户单独启动，生成新基准。继续局部修复时，相对所选基准验收。对整幅图应用效果后，不能沿用局部修复的选区外零差异结论。

## check_eg 夜景样片

测试集是一张 5314 × 3017 的 Display P3 原片及同一场景的两个结果。两个流程都独立从这张原片开始。每次运行后复核源文件 SHA-256，两次均未改变。以下耗时包含本地处理与文件读写，不能直接作为引擎渲染性能。

| 流程 | 允许变化的像素数 | 实际变化 | 越界变化 | 本机耗时 |
|---|---:|---:|---:|---:|
| 灯带直接补丁 | 114,079 | 114,078 | 0 | 11.61 秒 |
| 降噪锐化 B，锁定灯带 | 15,918,259 | 3,666,380 | 0 | 39.35 秒 |

- **灯带**　按规范的 51 个顶点复建多边形。对已对齐且已羽化的 P3 修正版作直接补丁回放，无新 AI 生成。输出与参考的解码 RGB 完全相同。重开工程和读取 PSD 合并预览也一致。选区外各通道最大差、MAE 和 MSE 均为 0。旧中间稿越界 4,724,010 个像素，可作为失败对照。
- **羽化影响**　对同一已处理候选再次羽化，系数 0.012 与 0.002 的区内平均绝对误差分别为 15.1677 和 2.3714。两次都触发接缝或纹理复核提示。已羽化素材推荐直接写入，新生成的补丁应单独检查边界。
- **降噪锐化**　测得亮度噪声估计值 0.741，取 5 块样本和 1 块留出区。本地推荐 A，为同时检查锐化而选 B。18 块全尺寸处理，最小融合权重约 1。sRGB 工作副本的平滑样本平均梯度从 0.663 到 0.662，纹理样本从 15.373 到 15.942。该样片变化较轻，梯度变化不能换算成降噪率。仍需人像、白天风光和高 ISO 样片评估泛化效果。
- **色彩与元数据**　两份 PNG 均保留原始 ICC 字节、分辨率及 EXIF，PNG 密度约 299.9994 DPI。原片 EXIF ColorSpace 为 1，与 P3 冲突，输出改为 65535 并内嵌 P3。元数据并非逐字节复制。

## 统一补丁替换流程记录

- 界面入口收敛为单一「开始补丁替换」：进度按「Codex 生成局部补丁 → 本机 Photoshop 融合 → Agent 核验接缝 → 自动二次处理 → 完成/未通过」显示，结果页展示核验方式、最终轮次与每轮参数/结论。
- 本机 Photoshop 自动化：`app/core/photoshop.py` + `app/core/ps_worker.py`，通过 win32com 调用 `Photoshop.Application`；独立子进程运行并设超时，导出结果为 8 位 RGB PNG 且必须回到蒙版外零差异门禁；轻微越界按基准像素重合成，大范围异常拒绝。
- 核验与二次处理规则、降级策略和记录字段见 [统一补丁替换流程](unified_patch_flow.md)。新增 `tests/test_unified.py`（25 项，假 Codex/Photoshop/核验器）与 `tests/test_photoshop_integration.py`（2 项，真实 Photoshop 自动融合假补丁与真实本地样图 + 模拟 Codex 端到端；不可用时自动跳过）。
- 本轮实测（Windows x64，当前环境 Python 3.12.0，Photoshop 2023 24.5.0 COM 24.5）：`python -m unittest discover -s tests -p "test_*.py"` 共 135 项全部通过（含真实 Photoshop 集成测试，结束后无遗留 Photoshop 进程）；`python run_app.py --selftest "$env:TEMP\lr-unified-selftest.json"` 返回 `ok=true`，其中统一流程离线模拟步骤通过且蒙版外差异为 0。未真实调用网络 AI，避免费用；真实 Codex CLI 视觉审查与图像生成未联网实测，离线测试使用假提供方/假审查器，调用失败或解析异常按降级策略处理。
- 真实样图 + 模拟 Codex + 真实 Photoshop 二次处理端到端：`app/web/assets/sample.jpg` 左下平缓区域，首轮 Agent 视觉核验判定不顺畅（本地指标通过），自动复用补丁进入第二轮，Photoshop 参数由 `feather_width=8, color_match=false` 调整为 `feather_width=16, color_match=true`，第 2 轮本地与 Agent 均通过；耗时约 38 秒，蒙版外差异像素 0、最大通道差 0，原文件 SHA-256 保持不变，结束后无 Photoshop 进程残留。
- 打包与冻结验证：`LocalRetouch.spec` 收集 `win32com` / `pythoncom` / `pywintypes` 相关模块与 `pywin32_system32` 原生 DLL，并通过 `pywin32_runtime_hook.py` 为 frozen 主进程与 `--ps-worker` 子进程补齐 `sys.path` 和 DLL 搜索目录。重新执行 `python build_exe.py` 后，`dist\LocalRetouch\LocalRetouch.exe --selftest <临时out.json>` 返回 `ok=true`，包含 `unified_replace(offline stub)` 步骤且输出无 film 字段/错误；直接用打包 exe 执行 `--ps-worker` 调用真实 Photoshop 2023 24.5.0 融合本地假补丁成功（本机两次实测约 13.8 / 15.3 秒，输出 200×150 RGB PNG，蒙版外差异 0、内部变化 5376 像素，结束后无 Photoshop 进程残留）。

## 复测

按 README 设置 Python 3.13 环境并运行以下命令。本轮共 135 项测试通过。另已通过桌面桥接、浏览器交互、工作台冒烟和打包版验证：打包版 `--selftest` 返回 `ok=true`（含统一补丁替换离线模拟步骤），打包版 `--ps-worker` 已真实调用 Photoshop 完成一次融合并自动清理进程。离线自检中的局部重绘与统一流程使用离线模拟服务。

~~~powershell
$py = ".\.venv313\Scripts\python.exe"
& $py -m unittest discover -s tests -p "test_*.py"
& $py tests/studio_smoke.py
& $py scripts/check_effects.py
~~~

脚本将结果写入独立的 runtime/check-日期-时间 目录。打开 compare.html 切换原图、两个新结果与两份历史参考。results.json 是摘要，每个 PNG 旁的 .audit/report.json 包含逐项结果。对比页使用相对路径，请保留仓库中的 check_eg 目录。
