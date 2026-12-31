# LocalRetouch 局部修图

LocalRetouch 是一款 Windows 桌面修图工具。用一句话描述要修改的地方，检查模型标出的蓝色蒙版，再决定哪些像素可以改动。每次修复都会生成独立图层，方便单独关闭或重做。

**使用前请确认照片可以发给所选服务。** 分析时，程序会发送整张照片的 JPEG 预览图（长边最多 1280 像素）、描述和可选的框选坐标。即使先框选目标，分析服务仍能看到完整画面。重绘时发送包含周围环境的裁剪图、修复指令和蒙版。如果服务拒收蒙版，程序会尝试只用裁剪图和指令重绘。最终合成在本机完成，写入范围仍由蒙版限定。

## 快速启动

已有打包目录时，双击 `dist\LocalRetouch\LocalRetouch.exe` 即可启动。复制到其他电脑时请保留整个 `LocalRetouch` 文件夹。程序优先使用 Microsoft Edge WebView2 显示窗口。

从源码运行时，在项目根目录打开 PowerShell。以下命令以 Python 3.12 为例。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_app.py
```

后面的开发命令使用 `python`。如果按上面的步骤创建了虚拟环境，可以将其替换为 `.\.venv\Scripts\python.exe`。

## 第一次修图

1. 打开右上角的「设置」，填写服务地址和 API Key。默认地址为 `https://api.openai.com/v1`，视觉模型默认为 `gpt-4o`，图像模型默认为 `gpt-image-1`。使用兼容服务时填写它提供的 API 根地址，程序会自行拼接接口路径。
2. 点击「自动获取模型」查看候选列表，分别选择支持图片分析和图片编辑的模型，保存后测试连接。「测试连接」只访问 `GET /models`。实际修图还需要 `POST /chat/completions` 返回可解析的分析结果，以及 `POST /images/edits` 接受图片编辑请求。
3. 选择原始照片或拖入 JPG、PNG、WebP、TIFF、BMP 文件。可以先框出大致范围，再输入“去掉右下角地砖上的纸屑，保留砖缝和旁边的阴影”，点击「分析问题，生成蒙版」。
4. 放大检查蓝色区域。用画笔补齐纸屑边缘，用橡皮擦掉误选的砖缝。按需修改修复指令、边缘过渡、颜色匹配或泊松融合设置，再点「开始修复」。
5. 拖动分隔线对比修复前后，检查砖缝是否连续、边缘是否有色差。需要处理另一处时点「继续修下一处」。图层和版本历史保存在本次会话的内存中，关闭程序前请导出需要保留的版本。
6. 点击「导出成片」，用新文件名保存。建议先存 PNG 母版，再按需另存 JPEG 分享副本（质量可选 85、92、95、100）。**不要选择原文件路径**，保存对话框会建议新文件名，但后端没有拦截同路径写入。

## 画布操作与快捷键

- **滚轮 / `Ctrl+滚轮`**：以鼠标所在位置为中心缩放（适应窗口 ~ 8 倍；触控板捏合同效）；**`Alt+滚轮`** 左右平移视图（向下滚视图向右，不改变缩放）；画布右下角缩放 HUD 显示真实像素百分比，也可点「−」「+」「适应」；**双击画布**在「适应窗口 ↔ 100%（1 图 px = 1 CSS px）」之间切换。
- **空格 + 左键拖动**（或中键拖动）：平移画布，带边界钳制，成片对比时同样可用。
- **`\`**：在成片对比态按住查看本轮修改前的原图，松开恢复；也可按住顶部的「按住看原图」按钮。
- **`Ctrl+Z`** 撤销，**`Ctrl+Shift+Z`** 或 **`Ctrl+Y`** 重做；版本胶片条上每个非基准版本右上角的 × 可删除该版本（删除当前版本会回退到其父版本）。
- **`[` / `]`**：在确认蒙版态减小 / 增大画笔笔径。

## 修复图层（单独关闭 / 重生成 / 重叠提示 / 只读自检）

每次「开始修复」都会记成一个补丁层（蒙版内的生成像素 + 羽化权重 + 当时的提示词与融合参数），最终成片始终由「原图 + 启用的图层按顺序合成」得到，而不是把上一版成品整图交给 AI 反复重绘（契约见 `docs/edit_layers_spec.md`）。成片面板的「修复图层」列表支持：

- **勾选 / 取消**：关闭某一层后从原图重新合成一个新版本，其余层保留；与它重叠且顺序更后的层标「需复检」。
- **重生成**：以该层下方各层的合成为上下文，用同一蒙版与提示词重新生成这一层并替换，不动其它层。
- **删除**：永久移除该层并重新合成（历史版本仍在胶片条里可回看）。
- **重叠提示**：新蒙版的硬区域与已有启用层重叠 ≥ 2% 时，生成后提示「与「修复 N」重叠 x%」，重叠处按后层优先。
- 胶片条首项标注「只读」，不能在版本列表中删除。从旧版本继续修复时，后续图层会自动关闭，可再手动打开。
- **只读自检**：每层显示「接缝 · 纹理」（补丁内外环色差 ΔE 与拉普拉斯噪声比，只读测量、不调用 AI）；接缝 > 15 或纹理比超出 0.35–1.8 时标黄提示复检。
- **撤销与图层一致**：`Ctrl+Z` / `Ctrl+Y` 退回或前进到某个版本时，图层列表的勾选与自检按该版本实际应用的层回显；此时再点开关、删除、重生成或继续修，前端会把当前显示的版本作为基准传给后端，先对齐到该版本的应用集合再操作，不会丢掉其它层。

## 用环境变量配置 API Key

程序不会把 Key 写死在代码里。读取优先级：环境变量 > 本地配置文件。

- `LOCALRETOUCH_API_KEY`（若未设置则读 `OPENAI_API_KEY`）：API Key。只要环境变量里有 Key，软件不会把它写入 `config.json`，设置里的 Key 输入框也会锁定并显示“已通过环境变量设置”。
- `LOCALRETOUCH_BASE_URL`、`LOCALRETOUCH_CHAT_MODEL`、`LOCALRETOUCH_IMAGE_MODEL`：可选，覆盖中转站地址与模型名（不设则在设置弹窗里改）。

在项目根目录运行 `.\scripts\set_api_key.bat`，按提示粘贴 Key，输入时屏幕不会回显。脚本设置的是 Windows 用户环境变量。设置后请重新打开终端和应用。

默认配置文件为 `%APPDATA%\LocalRetouch\config.json`，可用 `LOCALRETOUCH_HOME` 指定其他配置目录。直接在界面保存的 Key 会以明文写入配置文件，请勿分享该文件。设置环境变量不会自动清除以前保存的 Key。

## 原图保护规范（每次 AI 调用都必须遵守）

完整 20 条见 [`docs/ai_local_regeneration_protection.md`](docs/ai_local_regeneration_protection.md)，代码侧单一事实来源是 `app/core/policy.py`（规则原文、约束句、版本号），项目根 `AGENTS.md` 将其设为强制约定。

- **每次请求都带约束**：分析调用（`/chat/completions`）的 system 提示附加 `ANALYZE_PROMPT_CONSTRAINTS_ZH`，重绘调用（`/images/edits`，含纯提示词退化路径）的 prompt 附加 `EDIT_PROMPT_CONSTRAINTS_EN`：只改蒙版区、匹配曝光/色温/光照/阴影/反射/纹理/噪点/锐度/景深/镜头，禁止全局调整与无关内容改动。
- **原图像素空间合成**：载入原图时保留原生 8 位 RGB 像素副本（原 ICC 空间）；生成结果只作为补丁素材，父版本原生像素副本起步，仅把蒙版内的生成像素写入（广色域原图只把蒙版内像素从 sRGB 工作空间转回原 ICC）。蒙版外一个像素都不写。
- **合成门禁**：版本保存前逐像素比对父版本，蒙版外差异像素数必须为 0、各通道最大绝对差必须为 0，否则拒绝保存并报中文错误。
- **导出后重读校验**：导出完成会重新打开最终文件，与原始照片逐像素比较并校验 ICC 字节，结果写入回执 `verification`（`passed`、`outside_changed_pixels`、`outside_max_abs_diff`、`inside_changed_pixels`、`icc_identical`、`reasons`、`notes`）；有损格式（JPEG / WebP）标注 `lossless_master: false`，仅作分享副本。任何未通过项都会在导出提示里如实显示，不会宣称完全无损。
- **已知差距**：非 8 位 RGB（16 位、CMYK、灰度、带透明通道）、EXIF 方向非 1、HDR 源图不支持逐像素保留，回执里会写明原因。

## 色彩管理（避免导出色差）

- **读取时先取色彩数据**：载入图片（点击选择或拖入）时先读取 ICC 配置、EXIF ColorSpace（sRGB / 未校准）、DPI 与 EXIF 方向，画布顶部会显示识别到的色彩配置（如 `sRGB`、`Display P3`）。
- **编辑在 sRGB 工作空间**：原图带非 sRGB ICC（如 Display P3、Adobe RGB）时，先转到 sRGB 再交给模型与融合，保证模型看到的颜色与预览一致；蒙版外像素仍保持原值。
- **导出按原配置输出**：导出以原图原生像素副本为底，只替换蒙版内像素，嵌入原 ICC 字节；原图未标记 ICC 的按 sRGB 输出并嵌入标准 sRGB ICC，避免看图软件各自猜测；EXIF 方向归 1、色彩空间标为 sRGB，DPI 一并保留（PNG / JPEG / WebP / TIFF）。导出完成的提示会写明本次导出的色彩配置与校验结果。

## 局部修图实测案例与功能设计

[modify 目录](modify/) 收录了两份局部修图工作流和两份功能设计。当前应用可以分析照片、编辑蒙版、生成局部补丁、管理修复图层并校验导出结果。下方的灯带案例记录了独立修图流程，两份设计中的专用工具尚未集成到桌面应用。

### 杭州奥体中心夜景灯带修复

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

### 摄影降噪、锐化与胶片模拟

这两项设计涉及整张照片的处理，需要用户单独选择。当前局部修复流程不会自动给整张照片降噪、锐化或套用胶片效果。

**[摄影降噪与锐化](modify/摄影降噪与锐化设计规范.md)** 计划先从原片截取暗部、细密纹理、文字和点光源等有代表性的区域，在相同切片上比较多组参数。自动模式可请视觉模型辅助判断，手动模式允许调整强度、半径和保护区。如果树叶、幕墙或文字出现涂抹，应减弱处理或保留原片。选定参数后再处理全图。

**[SpektraLab 胶片模拟](modify/胶片模拟SpektraLab集成指令规范.md)** 计划在局部修复后增加可选步骤。用户选择胶片和相纸后，由本地 Vulkan 引擎渲染一个新版本，保留修复前后的对照。该步骤按设计无需上传照片。集成前还需验证 Windows 宿主程序、显卡兼容性和再分发许可。

## 代码与设计文档

界面设计见 [设计思路](设计思路.md) 和 [界面调研](docs/ui_research.md)，前后端接口见 [搭建契约](docs/build_spec.md)，版本和图层的关系见 [图层设计](docs/edit_layers_spec.md)。合成使用本地 Python 图像处理代码，无需启动 Photoshop。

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

在项目根目录运行离线测试，无需 API Key。自检使用内置样图和模拟服务，检查导入、分析、生成、PNG 导出和选区外像素差异。

```powershell
$env:PYTHONIOENCODING = 'utf-8'
python -m unittest tests.test_core
python run_app.py --selftest "$env:TEMP\LocalRetouch-source.json"
Get-Content -Raw -Encoding UTF8 "$env:TEMP\LocalRetouch-source.json"
```

查看报告顶层的 `ok` 和最后一步的 `verification`。选区外变化像素数 `outside_changed_pixels` 和最大通道差值 `outside_max_abs_diff` 都应为 0。若 `passed` 为 `false`，请查看 `reasons`。原图没有 ICC 时，`icc_identical` 可以为空，处理方式见 `notes`。

桌面窗口测试需要可交互的 Windows 会话。浏览器测试使用模拟接口，另需安装 Playwright 和 Chromium。截图脚本会更新 `tests/shots/` 下的截图。

```powershell
python tests\test_gui_smoke.py
python -m pip install playwright
python -m playwright install chromium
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
- 大范围修复最多拆成 2×2 个重叠块，分别重绘后再拼接。单块超过 2048 像素时可能缩放，建议放大检查细节和拼接处。
- 桌面界面提供 PNG 和 JPEG。后端还可识别 TIFF、WebP 和 BMP 导出请求。JPEG 即使选质量 100 也可能改变选区外像素。
- 离线自检无法验证真实服务的模型权限、蒙版支持和尺寸限制。如果能获取模型但修复失败，请根据失败阶段检查对应接口。
