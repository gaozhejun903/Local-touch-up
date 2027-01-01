# LocalRetouch 局部修图

LocalRetouch 是一款 Windows 桌面修图工具。用一句话描述要修改的地方，检查模型标出的蓝色蒙版，再决定哪些像素可以改动。每次修复都会生成独立图层，方便单独关闭或重做。

应用通过 Codex 生成局部补丁，由本机 Photoshop 合成。每次补丁替换最多进行两轮 AI 评审。评审会发送修复前后局部裁片、对应蒙版、成片预览、描述与修复指令。原图只读，写入仅限授权区域。详见[图像补丁规范](docs/图像补丁规范.md)。

## 功能与开发规范

| 工作流程 | 入口和能力 |
|---|---|
| [统一补丁替换流程](docs/unified_patch_flow.md) | 选区确认页。Codex 生成局部补丁 → 本机 Photoshop 自动融合 → Agent 核验接缝 → 必要时自动二次处理，详见流程与判定规则 |
| [局部智能融合](modify/局部修复智能融合设计与验收规范.md) | 复用素材比较候选，支持重新融合和接缝热图（后端能力保留） |
| [摄影降噪与锐化](modify/摄影降噪与锐化设计规范.md) | 导入页或照片右侧。原尺寸取样、候选对比、本地双阶段 BM3D、色度滤波、多尺度锐化、保护区、可选智能建议与批量导出 |
| [局部替换与原色保护](modify/局部图片替换与选区外原色保护工作流规范.md) | 手动选区、矩形、多边形、二值蒙版、独立保护区、外部补丁、图层工程与 PSD |
| [局部再生成与交付验收](modify/AI局部再生成与选区外零偏差修图工作流.md) | 文件哈希、冻结蒙版、导出复读、实际变化图、ICC 与元数据记录、30 项验收清单 |

开发时同时阅读 [AGENTS.md](AGENTS.md)、[modify/](modify/) 和[实现与测试记录](docs/implementation_status.md)。规范中的旧目录按项目根目录解析。

## 快速启动

已有打包目录时，双击 `dist\LocalRetouch\LocalRetouch.exe` 即可启动。复制到其他电脑时请保留整个 `LocalRetouch` 文件夹。程序优先使用 Microsoft Edge WebView2 显示窗口。

源码开发使用 Windows x64、Python 3.13 和 WebView2。项目根目录执行以下命令。安装脚本兼容 python313.exe 或 py -3.13，不修改全局 Python。

~~~powershell
.\scripts\setup_python313.ps1
$py = ".\.venv313\Scripts\python.exe"
& $py run_app.py
~~~

后文的 `python` 命令均使用同一虚拟环境。若本机默认解释器指向旧版，请替换为 `& $py`。

## 统一补丁替换流程（Codex + 本机 Photoshop + Agent 核验）

从首页打开照片或奥体样片，用「用 Codex 定位选区」或「手动选区 · 补丁替换」得到蓝色蒙版；蓝色可写，橙色锁定。确认蒙版与修复指令后点击「开始补丁替换」，程序自动执行：

1. **Codex 生成本地局部补丁**　通过本机 Codex CLI 生成局部补丁 PNG，保存到 `runtime/unified/<任务>/roundN-codex-patch.png`；原图只读，不会覆盖或使用缩略图做底图。
2. **本机 Photoshop 自动融合**　`app/core/photoshop.py` 通过独立工作进程和 win32com 调用 Photoshop（ProgID `Photoshop.Application`），把补丁按蒙版融合进基准图并导出 PNG，不依赖用户手动操作 Photoshop，也不会用 Photoshop 覆盖原图。若 Photoshop 调用超时会返回中文可操作错误。
3. **AI 评审**　按原始修图要求核对目标和保留内容，独立判断接缝。AI 与本地检查同时通过才标记合格。
4. **复评**　需要修图时，Codex 先根据反馈生成新补丁，再由 Photoshop 融合。若仅评审服务出错，复评同一张候选图。最多评审两轮，未获通过的版本标记为待复核。

前置条件：本机安装 Adobe Photoshop 2023 且 COM 接口 `Photoshop.Application` 已注册，当前 Python 环境已安装 `pywin32`（见 `requirements.txt`）。界面确认页会显示 Photoshop 检测状态。完整判定规则、记录字段与测试说明见[统一补丁替换流程](docs/unified_patch_flow.md)。

本机无需 GPU 即可进行局部处理。若需关闭 WebView GPU 加速，请先设置 `$env:LOCALRETOUCH_NO_GPU="1"`，再启动程序。

## 纯本地处理

- **局部替换**　选择原图，点「手动选区 · 补丁替换」或先用 Codex 定位选区。描述步骤的框限定最大写入范围。使用多边形逐点描边或导入与原图等大的纯黑白 PNG。授权图白色可写，保护图白色禁止写。画笔与橡皮还可微调。点击「开始补丁替换」后统一走 Codex 生成局部补丁、本机 Photoshop 自动融合、Agent 核验与必要时的自动二次处理；旧的补丁来源/路线选择已从界面移除。
- **独立工程**　成片可保存 .lrproj，再从首页打开。它保存当前基准、图层数据与蒙版，含照片与指令，请按私人资料保管。全图处理产生独立基准，跨步骤返工前请另存前一步工程。PSD 保存 RGB 栅格层、用户蒙版与合并预览。编辑软件重新计算图层混合时可能产生差异，像素验收仍使用 PNG 或 TIFF。
- **摄影模式**　导入后选纯本地、专业手动或智能分析。单击照片可指定最多 5 个样本中心。白色保护区会排除取样，线上预览会将其遮黑。局部试算选 O 保留原图，A 侧重保真，B 在 A 上增加锐化，C 调整降噪强度，M 使用手动参数。点击切片同步比较，确认后才全图计算。可选保存参数，或对无单图蒙版的照片批量应用，批量结果存入 runtime/exports。可选语义保护需自行提供与 ADE20K 150 类、512 × 512 RGB 输入、NCHW 输出兼容的 models/segformer.onnx。
- **智能建议**　确认待发材料后，Codex 根据预览和切片提供参数建议。每张照片最多请求三次，含重试。拒绝联网或请求失败时使用本地候选。

## 第一次修图

1. 在本机 Codex 桌面版登录 ChatGPT。右上角的「检查登录」只检查登录状态，不上传图片，也不验证模型权限。
2. 每次分析、分块重绘或智能建议都在 `runtime/photo-data` 下新建本地会话。程序固定使用 gpt-6.2-sol 和 high，重绘由 Codex 调用内置图像生成工具。
3. 选择原始照片或拖入 JPG、PNG、WebP、TIFF、BMP 文件。可以先框出大致范围，再输入“去掉右下角地砖上的纸屑，保留砖缝和旁边的阴影”，点击「用 Codex 定位选区」。
4. 放大检查蓝色区域。用画笔补齐纸屑边缘，用橡皮擦掉误选的砖缝。按需修改修复指令，再点「开始补丁替换」。程序会依次显示「Codex 生成局部补丁 → 本机 Photoshop 融合 → Agent 核验 → 必要时自动二次处理 → 完成与核验结果」，请保持本机 Photoshop 可正常启动。
5. 拖动分隔线对比修复前后，检查砖缝是否连续、边缘是否有色差；结果页会显示核验结论与每轮记录。需要处理另一处时点「继续修下一处」。未保存的图层和历史在关闭后清空，请先保存工程与成片。
6. 点击「导出成片」，用新文件名保存。建议先存 PNG 母版，再按需另存 JPEG 分享副本（质量可选 85、92、95、100）。后端拒绝覆盖原片和已有文件。每次另存生成同名 .audit 目录，内有 report.json 及适用的 mask.png、changed.png 和 preview.png。校验失败的母版不会按目标名发布，精度不受支持的副本另标「未验收」。

## 画布操作与快捷键

当前桌面画布按原图尺寸计算缩放百分比，但显示的是长边最多 1600 像素的 JPEG 预览。大图放到 100% 或 200% 时仍可能看不清原始细节。点「原像素」查看原尺寸 sRGB 工作副本，最终色彩与接缝请再用导出文件复核。

- **滚轮 / `Ctrl+滚轮`**：以鼠标所在位置为中心缩放（适应窗口 ~ 8 倍；触控板捏合同效）；**`Alt+滚轮`** 左右平移视图（向下滚视图向右，不改变缩放）；画布右下角缩放 HUD 显示真实像素百分比，也可点「−」「+」「适应」；**双击画布**在「适应窗口 ↔ 100%（1 图 px = 1 CSS px）」之间切换。
- **空格 + 左键拖动**（或中键拖动）：平移画布，带边界钳制，成片对比时同样可用。
- **`\`**：在成片对比态按住查看本轮修改前的原图，松开恢复；也可按住顶部的「按住看原图」按钮。
- **`Ctrl+Z`** 撤销，**`Ctrl+Shift+Z`** 或 **`Ctrl+Y`** 重做；版本胶片条上每个非基准版本右上角的 × 可删除该版本（删除当前版本会回退到其父版本）。
- **`[` / `]`**：在确认蒙版态减小 / 增大画笔笔径。

## 修复图层（单独关闭 / 重生成 / 重叠提示 / 只读自检）

每次「开始补丁替换」都会记成一个补丁层（蒙版内的融合像素 + 羽化权重 + 当时的提示词、Photoshop 融合参数与核验记录），最终成片始终由「原图 + 启用的图层按顺序合成」得到，而不是把上一版成品整图交给 AI 反复重绘（契约见 `docs/edit_layers_spec.md`）。成片面板的「修复图层」列表支持：

- **勾选 / 取消**：关闭某一层后从原图重新合成一个新版本，其余层保留；与它重叠且顺序更后的层标「需复检」。
- **重生成**：以该层下方各层的合成为上下文，用同一蒙版与提示词重新生成这一层并替换，不动其它层。
- **删除**：永久移除该层并重新合成（历史版本仍在胶片条里可回看）。
- **重叠提示**：新蒙版的硬区域与已有启用层重叠 ≥ 2% 时，生成后提示「与「修复 N」重叠 x%」，重叠处按后层优先。
- 胶片条首项标注「只读」，不能在版本列表中删除。从旧版本继续修复时，后续图层会自动关闭，可再手动打开。
- **只读自检**：每层显示「接缝 · 纹理」。接缝取内外环平均 RGB 的欧氏距离，纹理取内部与外环的拉普拉斯标准差之比。接缝 > 15 或纹理比超出 0.35–1.8 时标黄提示复检。两项都是启发式指标，不调用 AI。
- **撤销与图层一致**：`Ctrl+Z` / `Ctrl+Y` 退回或前进到某个版本时，图层列表的勾选与自检按该版本实际应用的层回显；此时再点开关、删除、重生成或继续修，前端会把当前显示的版本作为基准传给后端，先对齐到该版本的应用集合再操作，不会丢掉其它层。

## Codex CLI 与本地文件

程序优先使用桌面版自带的 CLI，找不到时在 PATH 中查找 codex.exe。运行时跳过用户配置，不修改全局设置。项目路径和模型位于 app/core/config.py。修改后需重新打包。统一补丁替换还会调用本机 Photoshop 自动化，需要已安装并注册 COM 的 Photoshop 2023 与 `pywin32`；调用在独立子进程中进行，默认超时 150 秒，结束时关闭本次启动的 Photoshop 实例和文档，不覆盖原图。

调用 AI 时会保留保护约束：局部补丁生成使用 `EDIT_PROMPT_CONSTRAINTS_EN`，分析/视觉核验使用 `ANALYZE_PROMPT_CONSTRAINTS_ZH`，全流程遵守 `docs/ai_local_regeneration_protection.md`。发送给 CLI 的临时文件会在调用结束时清理；Codex 会保留会话和生成的补丁，应用只读取当前会话生成的一张方形 PNG，缺少结果或结果不唯一时停止重绘，并把本地补丁 PNG 另存到 `runtime/unified/` 工作目录。


可用 LOCALRETOUCH_HOME 指定应用数据目录。

## 原图保护规范（每次 AI 调用都必须遵守）

完整 20 条见 [`docs/ai_local_regeneration_protection.md`](docs/ai_local_regeneration_protection.md)，代码侧单一事实来源是 `app/core/policy.py`（规则原文、约束句、版本号），项目根 `AGENTS.md` 将其设为强制约定。

- 分析与智能建议附加 ANALYZE_PROMPT_CONSTRAINTS_ZH，重绘附加 EDIT_PROMPT_CONSTRAINTS_EN。只改蒙版区，匹配曝光、色温、光照、阴影、反射、纹理、噪点、锐度、景深及镜头特征，禁止全局调整与无关内容改动。
- **原图像素空间合成**：载入原图时保留原生 8 位 RGB 像素副本（原 ICC 空间）；生成结果只作为补丁素材，父版本原生像素副本起步，仅把蒙版内的生成像素写入（广色域原图只把蒙版内像素从 sRGB 工作空间转回原 ICC）。蒙版外一个像素都不写。
- **合成门禁**：版本保存前逐像素比对父版本，蒙版外差异像素数必须为 0、各通道最大绝对差必须为 0，否则拒绝保存并报中文错误。
- **导出后重读校验**：导出完成会重新打开最终文件，与原始照片逐像素比较并校验 ICC 字节，结果写入回执 `verification`（`passed`、`outside_changed_pixels`、`outside_max_abs_diff`、`inside_changed_pixels`、`icc_identical`、`reasons`、`notes`）；有损格式（JPEG / WebP）标注 `lossless_master: false`，仅作分享副本。任何未通过项都会在导出提示里如实显示，不会宣称完全无损。
- **已知差距**：非 8 位 RGB（16 位、CMYK、灰度、带透明通道）、EXIF 方向非 1、HDR 源图不支持逐像素保留，回执里会写明原因。

## 色彩管理（避免导出色差）

- **读取时先取色彩数据**：载入图片（点击选择或拖入）时先读取 ICC 配置、EXIF ColorSpace（sRGB / 未校准）、DPI 与 EXIF 方向，画布顶部会显示识别到的色彩配置（如 `sRGB`、`Display P3`）。
- **编辑在 sRGB 工作空间**：原图带非 sRGB ICC（如 Display P3、Adobe RGB）时，先转到 sRGB 再交给模型与融合，保证模型看到的颜色与预览一致；蒙版外像素仍保持原值。
- **导出按原配置输出**：导出以原图原生像素副本为底，只替换蒙版内像素，嵌入原 ICC 字节；原图未标记 ICC 的按 sRGB 输出并嵌入标准 sRGB ICC，避免看图软件各自猜测；EXIF 方向归 1、sRGB 写入标准 EXIF 标记，广色域写未校准并保留 ICC，DPI 一并保留（PNG / JPEG / WebP / TIFF）。导出完成的提示会写明本次导出的色彩配置与校验结果。

## 局部修图实测案例与功能设计

[modify 目录](modify/) 收录了两份局部修图工作流和两份功能设计。当前应用可以分析照片、编辑蒙版、生成局部补丁、管理修复图层并校验导出结果。下方的灯带案例记录了独立修图流程，另可运行 `scripts/check_effects.py` 验证新版后端和本机效果。

### 杭州奥体中心夜景灯带修复

本地打开 [灯带样片对比页](docs/check_eg.html) 可切换中间稿与 P3 修正版，在 100% 或 200% 下对照原图。下表对应仓库已有样图。运行 `python -m unittest -v tests.test_check_eg` 还可用固定蒙版和已知候选回放应用后端，检查导出是否越界及羽化影响。该测试不上传照片，临时输出自动清理。

这次修复只允许去掉右下角弧形灯带上的蓝白投影，延续左侧暖色墙面。为了让模型看清周围的光线和透视，操作者从 [5314 × 3017 的原始照片](check_eg/微信图片_20260714223736_718_112.jpg) 裁出 1536 × 960 的参考图。最终可以写入的范围更小，沿灯带轮廓划定的多边形只包含 114,079 个像素。

在 Photoshop 中对齐补丁、匹配清晰度并羽化边缘后，中间稿丢失了原图的 Display P3 配置。修正版从原始 JPG 解码后的像素副本开始，只复制多边形内的补丁，并将原始 ICC 数据嵌入 PNG。重新打开两份文件，按同一多边形逐像素复验，边缘不留免检区。

| 与原始 JPG 比较 | [灯带修复中间稿](check_eg/微信图片_20260714223736_718_112_仅灯带修复.png) | [原色 P3 修正版](check_eg/微信图片_20260714223736_718_112_原色P3仅修灯带.png) |
| --- | ---: | ---: |
| 选区内变化像素数 | 114,078 | 114,078 |
| 选区外变化像素数 | 4,724,010 | 0 |
| ICC 配置 | 缺失 | 与原图逐字节一致 |

修正版保留了选区外全部 15,918,259 个像素和原始 ICC，但没有保留原始 EXIF 和 DPI 记录。这里的“零偏差”只指选区外的解码像素。判断灯带弧度、接缝和纹理是否自然，还需要放大查看。

- [局部图片替换与选区外原色保护工作流规范](modify/局部图片替换与选区外原色保护工作流规范.md) 第 5 节提供多边形顶点和 Python 复验脚本。在其他电脑上运行时，将 `folder` 改为本地的 `check_eg` 路径。
- [AI 局部再生成与选区外零偏差修图工作流](modify/AI局部再生成与选区外零偏差修图工作流.md) 按八个步骤说明如何准备原图、固定选区、裁出参考图、生成候选、对齐补丁、合成、导出和复验。遇到天空变淡、边缘重影或纹理断裂时，可以查阅其中的 33 类问题和 30 项验收清单。

### 摄影降噪与锐化

全图工具均需单独选择，不会随局部修复自动运行。对比方法、范围限制和本机实测见[回归报告](docs/implementation_status.md)。

## 代码与设计文档

界面设计见 [设计思路](设计思路.md) 和 [界面调研](docs/ui_research.md)，前后端接口见 [搭建契约](docs/build_spec.md)，版本和图层的关系见 [图层设计](docs/edit_layers_spec.md)，统一补丁替换判定规则见 [统一补丁替换流程](docs/unified_patch_flow.md)。统一流程调用本机 Photoshop 自动融合；旧的融合候选与本地合成能力保留在后端，用于重新融合与测试。

```
run_app.py            启动入口
app/main.py           pywebview 窗口 + --selftest 自检
app/core/             config / imaging / providers / bridge
app/web/              index.html + styles.css + app.js + fonts + 样图
app/assets/icon.ico   应用图标
docs/build_spec.md    前后端契约
design_skills/        参考的 GitHub UI skill 原文（taste-skill、glassmorphism）
tests/                test_core.py、test_gui_smoke.py、shots/ 截图与交互脚本
```

## 测试与打包

在项目根目录运行离线测试。自检使用内置样图和模拟服务，检查导入、分析、生成、统一补丁替换（离线模拟 Codex/Photoshop/Agent）、PNG 导出和选区外像素差异。

```powershell
$env:PYTHONIOENCODING = 'utf-8'
$py = ".\.venv313\Scripts\python.exe"
& $py -m unittest discover -s tests -p 'test_*.py'
# 将对比页、PNG、工程和验收记录写入独立的 runtime/check-日期-时间 目录
& $py scripts/check_effects.py
python run_app.py --selftest "$env:TEMP\lr-unified-selftest.json"
Get-Content -Raw -Encoding UTF8 "$env:TEMP\lr-unified-selftest.json"
```

新增的 `tests/test_unified.py` 使用假 Codex、假 Photoshop 与假审查器覆盖正常通过、首次不顺畅二次处理、补丁重生成、二次仍失败、Photoshop/Codex 异常和核验降级；`tests/test_photoshop_integration.py` 是可选的真实 Photoshop 集成测试，未安装或不可用时自动跳过，本机用本地假补丁和模拟 Codex 验证 Photoshop 自动融合与统一流程端到端，并在结束后关闭本次启动的 Photoshop。

查看报告顶层的 `ok` 和最后一步的 `verification`。选区外变化像素数 `outside_changed_pixels` 和最大通道差值 `outside_max_abs_diff` 都应为 0。若 `passed` 为 `false`，请查看 `reasons`。原图没有 ICC 时，`icc_identical` 可以为空，处理方式见 `notes`。

桌面窗口测试需要可交互的 Windows 会话。浏览器测试使用模拟接口，另需安装 Playwright 和 Chromium。截图脚本会更新 `tests/shots/` 下的截图。

```powershell
python tests\test_gui_smoke.py
python -m pip install playwright
python -m playwright install chromium
# 下列脚本默认使用已安装的 Chrome，接入本地 Python 后端
python tests\studio_smoke.py
python tests\olympic_smoke.py
python tests\shots\_interact.py
python tests\shots\_shots.py
```

修改前端或后端源码后，重新打包才能在 EXE 中看到变化。PyInstaller 需要单独安装。

```powershell
python -m pip install pyinstaller
python build_exe.py
Start-Process -FilePath .\dist\LocalRetouch\LocalRetouch.exe -ArgumentList '--selftest out.json' -Wait
Get-Content -Raw -Encoding UTF8 .\out.json
```

## 已知限制

- 视觉模型返回矩形框，程序没有用本地分割模型细化轮廓。目标形状不规则时，请在生成前手动修整蒙版。
- 统一补丁替换需要本机已安装 Photoshop 2023（COM ProgID `Photoshop.Application`）和 `pywin32`；未安装或调用超时会返回中文错误，不会静默改用本地合成。
- 接缝核验是启发式门槛与视觉模型建议的组合，不能替代人工放大检查；Codex 视觉核验不可用时会明确标记录降级并按本地指标判定，二次处理后仍不通过会标注需要人工检查。
- 大范围修复最多拆成 2×2 个重叠块，分别重绘后再拼接。单块超过 2048 像素时可能缩放，建议放大检查细节和拼接处。
- 桌面成片导出提供 PNG、TIFF 和 JPEG，分层文件另有 PSD 入口。后端还可识别 WebP 和 BMP 导出请求。JPEG 即使选质量 100 也可能改变选区外像素。
- 离线自检无法验证真实账号的模型和图像生成权限；真实 Photoshop 集成测试会在本机存在 Photoshop 时实际启动并自动关闭它。


## 许可与来源

LocalRetouch 按 GPL-3.0-or-later 发布，见 [LICENSE](LICENSE) 和 [NOTICE](NOTICE)。[应用源码](https://github.com/gaozhejun903/Local-touch-up/tree/dev/main) 与打包脚本一同提供。
