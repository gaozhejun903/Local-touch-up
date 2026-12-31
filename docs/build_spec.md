# LocalRetouch 局部修图 · 搭建契约

本文档是多个搭建任务之间的接口契约。前端、后端必须严格按下述文件名、方法签名和数据结构实现，不得擅自更名或改字段。

## 1. 产品与范围

- 产品名：LocalRetouch（中文副标题：局部修图）。Windows 桌面 exe，技术栈 Python 3.12 + pywebview 6（WebView2）+ 原生 HTML/CSS/JS + Pillow/numpy/OpenCV/requests。
- 依据 `设计思路.md` 的六步流程：配置 → 上传 → 描述问题 → 确认蒙版 → 局部生成 → 衔接与对比 → 导出。
- 能力边界：AI 能力全部走用户自备的 OpenAI 兼容中转站（ChatGPT 视觉模型解析问题 + 图像编辑接口重绘）；无 Key 或模式为 demo 时走本地演示模式（OpenCV 修补），保证流程可跑通。

## 2. 目录结构（各自只写自己负责的文件）

```
D:\HDU\photo_app\
  设计思路.md
  docs\build_spec.md          （本文件）
  design_skills\              （已下载的 GitHub UI skill 原文，只读）
  app\
    __init__.py               （主控写）
    main.py                   （主控写：pywebview 窗口）
    core\
      __init__.py             （后端 agent）
      config.py               （后端 agent）
      imaging.py              （后端 agent）
      providers.py            （后端 agent）
      bridge.py               （后端 agent：Api 类）
    web\
      index.html              （前端 agent）
      styles.css              （前端 agent）
      app.js                  （前端 agent）
      fonts\*                 （前端 agent）
      assets\sample.jpg       （前端 agent：演示/截图用样图）
  tests\
    test_core.py              （后端 agent）
    shots\                    （主控/核验 agent：截图）
  requirements.txt            （主控）
  build_exe.py                （主控）
  README.md                   （主控）
```

## 3. 后端契约（app/core/）

### 3.1 存储与配置 config.py

- 配置目录：环境变量 `LOCALRETOUCH_HOME` 指定则用之，否则 `%APPDATA%\LocalRetouch`。配置文件 `config.json`（UTF-8）。
- 字段：`base_url`（默认 `https://api.openai.com/v1`）、`api_key`（默认空串）、`chat_model`（默认 `gpt-4o`）、`image_model`（默认 `gpt-image-1`）、`mode`（`"live"` 或 `"demo"`，默认 `"live"`，但 api_key 为空时自动按 demo 运行）。
- `load_config() -> dict` 返回完整配置（含 api_key，仅供后端内部用）；`safe_config(cfg) -> dict` 返回给前端的视图：`{base_url, chat_model, image_model, mode, has_key: bool}`，**不得包含 api_key**。
- `save_config(patch: dict) -> dict`：api_key 为空串或 None 表示保持原值；base_url 去掉尾部 `/`；返回 safe_config。写入不得记录日志到控制台。
- 注意：所有出网 requests 必须 `session.trust_env = False`（用户机器系统代理是坏的）。

### 3.2 图像处理 imaging.py

统一用 PIL RGB（uint8）。函数：

- `load_rgb(path) -> PIL.Image`：`ImageOps.exif_transpose` 后转 RGB。
- `from_data_url(data_url) -> PIL.Image`：解析 `data:image/...;base64,`。
- `to_preview_data_url(img, max_side=1600, quality=88) -> str`：等比缩到最长边 ≤ max_side，JPEG data URL。
- `rasterize_mask(size, mask_spec) -> np.ndarray(bool HxW)`：
  - `mask_spec = {bbox:[x0,y0,x1,y1] 归一化 0..1, strokes:[{mode:"add"|"erase", size: float, points:[[x,y]...]}], feather: float}`
  - 先按 bbox 填充 True；再按 strokes 顺序绘制：`size` 是画笔直径占图像短边的比例，`d_px = size * min(W,H)`，相邻点连成圆头线段；add 涂 True，erase 涂 False。
  - 用 PIL ImageDraw 在 L 模式 0/255 图上绘制，最后 `>127` 转 bool。
- `expand_bbox(bbox, margin_ratio=0.18, min_margin_ratio=0.04) -> bbox`：以 bbox 为中心向外扩，边距 = max(bbox 宽高最大值 * margin_ratio, min(W,H) * min_margin_ratio)，clamp 到 [0,1]。
- `square_crop_box(bbox, W, H) -> (x0,y0,x1,y1)`：把 bbox 扩成正方形像素框（以 bbox 中心为准），clamp 到图像内；若贴边导致非正方形，则向内补齐为正方形。保证 `x1-x0 == y1-y0 >= 64`。
- `make_edit_crop(img, mask, bbox) -> dict`：裁出 `square_crop_box` 区域，返回 `{crop_pil, crop_box, mask_crop(np.bool), size}`。
- `mask_to_openai_png(mask_crop_bool, out_size=1024) -> bytes`：RGBA PNG，**编辑区（mask 为 True）alpha=0 全透明，其余 alpha=255**；RGB 通道编辑区填 (0,0,0)、其余 (255,255,255)；用 NEAREST 缩放到 out_size 正方形（调用方按实际请求边长传入 out_size，默认值仅为兼容保留）。
- `plan_edit_tiles(crop_side, mask_crop, max_side=1024, max_tiles=4) -> list[dict]`：按原生像素规划编辑分块。`crop_side` 为正方形裁剪边长 S，`mask_crop` 为 S×S bool 蒙版，`max_side` 为模型单次安全边长，`max_tiles` 为单次生成最多调用块数（默认常量 4）。返回每项 `{index, row, col, core, window, overlap, needs_edit}`，坐标均为 crop 内 `(x0,y0,x1,y1)`：
  - S ≤ max_side × 1.2：返回 1 块，`core == window == (0,0,S,S)`，`needs_edit = mask.any()`；
  - S 更大且 `max_tiles ≥ 4`：按 K=2 的 K×K 网格划分（`K² ≤ max_tiles`，否则退化为 1 块）。`core` 两两不交且并集恰好覆盖整张 crop；`window` 为 `core` 向外扩约 12%（`overlap = round(cell × 0.12)`）的正方形，贴边时向内收缩，始终在 crop 内且包含 `core`，`window` 边长 ≥ `core` 边长；`needs_edit = (mask_crop ∩ core).any()`（只在归属区内有蒙版的块才调用模型，未生成块保留原像素）。
- `compose_generated_crop(crop_pil, mask_crop_bool, tiles, results) -> PIL.Image`：把各 tile 的生成结果拼回 crop 尺寸 RGB 图。`results` 为 `{tile.index: PIL.Image}` 或与 `tiles` 等长的序列（None 表示未生成）；以原 crop 为底，未生成区域保持原像素。先对每个已生成 tile：结果 LANCZOS 缩放到 `window` 尺寸 → 以 `window` 内蒙版外的原始像素为环带调用 `harmonize_colors` 做局部颜色对齐，得到 window 坐标系下的生成场；再逐像素生成输出（cores 互不重叠，顺序无关、可重复）。
  接缝为「对称邻块过渡」：沿每条 core 公共边，边界带宽度 `feather_w = overlap // 2`，本块权重从 core 边界处 0.5 线性升到内退 `feather_w` 处 1.0（邻块相应从 0.5 降到 0）。若共边/对角相邻 core 也已生成且该像素在其 window 内，则按 x/y 可分离权重乘积与邻块 window 坐标的生成场对称混合：公共边两侧权重 0.5/0.5 对齐、四块交角各 0.25，边界带内蒙版像素只由生成内容混合，不混入原图。若相邻 core 未生成或不存在（如 crop 外边界）：非蒙版像素按权重向原图过渡；蒙版像素权重强制 1.0（取本块生成值，绝不混入未修复原图）。
- `harmonize_colors(gen_crop_rgb, orig_crop_rgb, mask_crop_bool) -> np.ndarray(float)`：环形区域统计（mask 外扩约 3% 短边得 ring，ring = dilated & ~mask，只取 crop 内像素），对生成图做逐通道均值/标准差匹配，返回调整后的 float 数组（0..255）。
- `blend_back(orig_img, gen_sq_img, crop_box, mask_full_bool, feather, color_match=True, poisson=False) -> PIL.Image`：
  1. `gen_sq_img` 缩放到 crop 边长；
  2. 若 `poisson=True`：`cv2.seamlessClone`（NORMAL_CLONE，mask 为 crop 内 mask 的 uint8，中心为 crop 中心）得到融合后的 crop；
  3. 否则：`color_match=True` 时先 `harmonize_colors`；
  4. `feather` 是占短边比例，高斯模糊半径 `sigma = max(1.0, feather * min(W,H))`，`alpha = blur(mask_crop.astype(float)) * mask_crop`（**乘回硬蒙版，保证蒙版外像素逐位不变**）；
  5. `out_crop = orig_crop*(1-alpha) + gen_adj*alpha`，写回原图副本，四舍五入 uint8。蒙版外像素必须与原图完全相等。
- `demo_inpaint_crop(crop_pil, mask_crop_bool) -> PIL.Image`：用 `cv2.inpaint`（TELEA，半径 5）在 crop 上按蒙版修补，返回同尺寸 PIL 图。演示模式用。

### 3.3 提供方 providers.py

异常类 `ProviderError(Exception)`（message 为中文可读信息）。统一接口：

- `class DemoProvider`: `analyze(img, description, hint_box) -> analysis`；`edit(crop_pil, mask_crop_bool, instruction, description) -> (PIL.Image, mode_used)`，mode_used = `"demo_local"`。
  - analyze 规则：若 hint_box 非空直接用；否则按描述关键词简单定位（含"左上/右上/左下/右下/中间/顶部/底部/左侧/右侧"映射到固定区块，缺省取右下偏中 `[0.55,0.52,0.86,0.82]`），issue_type 统一 `"色块溢出"`，interpretation 为中文一句话复述，repair_instruction 为英文重绘指令（描述把该区域恢复为与周围一致的自然纹理与颜色）。
- `class RelayProvider(base_url, api_key, chat_model, image_model)`：
  - `test() -> dict`：GET `{base_url}/models`，返回 `{ok, detail}`，超时 15s。
  - `analyze(image_pil, description, hint_box) -> analysis`：POST `{base_url}/chat/completions`，`messages` 为 system（中文修图分析员，要求只输出 JSON）+ user（text + image_url data URL，JPEG ≤ 1280 长边）；请求 `response_format={"type":"json_object"}`，若 400 则去掉该字段重试一次；解析返回 JSON（容错剥 ```json 围栏）：`{issue_type: str, region_text: str, bbox: [x0,y0,x1,y1] 归一化 0..1, interpretation: str, repair_instruction: str}`；bbox 必须校验并 clamp；解析失败重试一次，再失败抛 ProviderError。**repair_instruction 要求模型用英文写给图像编辑模型，强调只修改蒙版区域、匹配周围颜色/光线/纹理；若用户给了 hint_box，告知模型以该框为主。**
  - `edit(crop_pil, mask_crop_bool, instruction, description) -> (PIL.Image, mode_used)`：按裁剪尺寸自适应请求，不再固定 1024。请求边长 `R = clamp(align(S, 64), 512, 2048)`（S 为裁剪正方形边长，`align` 四舍五入到 64 的倍数），默认策略 `native`：`image`（crop 转 RGB PNG，LANCZOS 缩放到 R×R）、`mask`（`mask_to_openai_png(..., out_size=R)`，R×R）、`size=f"{R}x{R}"` 三者尺寸一致。POST `{base_url}/images/edits`，multipart：`model`、`image`、`mask`、`prompt`（instruction + 简短英文上下文）、`size`、`n=1`；超时 180s。
    尺寸协商：POST 返回 400 时先按错误文本分类——含 mask/masked/transparent/alpha channel 判为蒙版不支持，记住本次调用不再带蒙版，在同一尺寸档位立即改为不带 mask 的纯提示词请求重试（若该无蒙版请求也因尺寸被拒，则继续按序降级，仍不带蒙版），成功时 mode_used=`"prompt_only_fallback"`；否则含 size/resolution/dimension/invalid value/unsupported/not support/width/height 等尺寸词（或无法归类）判为尺寸被拒，按 `native → "auto" → 1024x1024` 顺序降级（`auto` 仍按 R 上传图；`1024` 档上传图与请求都回到 1024×1024），每一步都保留蒙版判断；含 safety/moderation/policy/content/prompt 等且不含尺寸词的 400 视为不可重试直接报错。按 `(base_url 去尾斜杠, image_model)` 记入模块级进程缓存：`_EDIT_SIZE_CACHE` 记录可用尺寸档，`_EDIT_MASK_UNSUPPORTED` 记录模型不支持蒙版（下一次直接走无蒙版路径、仅 1 次请求成功并返回 `prompt_only_fallback`）；`_reset_edit_size_cache()` 同时清空两者（测试用）。
    响应：`data[0].b64_json` 或 `data[0].url`（url 需再 GET 下载，仍 trust_env=False）；解码后原样返回模型实际尺寸的图（不假设 1024、不额外缩放），带蒙版成功时 mode_used=`"masked_edit"`。HTTP 错误统一转成中文 ProviderError（带状态码与简要原因，不泄露 key）。
- 顶层 `get_provider(cfg) -> DemoProvider | RelayProvider`：`cfg["mode"]=="demo"` 或 api_key 为空时返回 DemoProvider。

analysis 结构固定：`{issue_type, region_text, bbox, interpretation, repair_instruction}`。

### 3.4 桥接 bridge.py（暴露给 JS：window.pywebview.api）

`class Api`：构造参数 `config_dir=None`。内部维护 `self.images: dict[str, PIL.Image]`、`self.meta: dict[str, dict]`、`self.counter`。所有方法返回 JSON 可序列化 dict，异常一律捕获并返回 `{ok: False, error: "中文信息"}`。方法：

| 方法 | 入参 | 返回 |
|---|---|---|
| `bootstrap()` | 无 | `{ok:True, version:"0.1.0", config: safe_config}` |
| `save_config(patch)` | dict | `{ok, config}` |
| `test_connection()` | 无 | `{ok, detail}`（demo 模式直接 `{ok:True, detail:"演示模式无需连接"}`） |
| `pick_image()` | 无 | 打开文件对话框（png/jpg/jpeg/webp/bmp/tif），成功 `{ok, image}`；取消 `{ok:False, canceled:True}` |
| `load_image_path(path)` | str | `{ok, image}` |
| `import_image_dataurl(data_url, name)` | str | `{ok, image}` |
| `analyze_problem(image_id, description, hint_box=None)` | str, str, list|None | `{ok, analysis, mode}` |
| `generate(image_id, description, instruction, mask, color_match=True, poisson=False)` | 见表 | `{ok, result}` |
| `get_image(image_id)` | str | `{ok, image}`（用于前端在历史版本间切换预览） |
| `export_image(image_id, fmt="png", quality=95)` | str,str,int | 打开保存对话框，`{ok, path}` 或 `{ok:False, canceled:True}` |
| `export_image_path(image_id, path, fmt="png", quality=95)` | 方便测试 | `{ok, path}` |
| `app_info()` | 无 | `{ok:True, version, config_dir}` |

- `image` 结构：`{id, name, width, height, preview}`，preview 为 JPEG data URL。新图 id 形如 `img_001`、`img_002`；原图 meta `{parent_id: None, label: "原图", ...}`，生成图 meta `{parent_id, label: "修复 1", mode_used, elapsed_ms, note}`。
- `analyze_problem`：description 为空返回 `{ok:False,error:"请先描述要修改的问题"}`；hint_box 为归一化 `[x0,y0,x1,y1]` 或 None；成功把 analysis 原样返回并附 `mode`。
- `generate`：`mask` 即 `rasterize_mask` 的 `mask_spec`；校验 image_id、mask 非空（否则 `{ok:False,error:"蒙版为空，请先框选或涂抹要修改的区域"}`）；流程：rasterize_mask → make_edit_crop → `plan_edit_tiles(crop_side, mask_crop)` → 仅对 `needs_edit=True` 的块逐个调用 `provider.edit(crop_pil.crop(window), mask_crop[window], instruction, description)`（单整块时直接把返回图缩放到 crop 尺寸；多块时先 `compose_generated_crop` 拼回 crop 尺寸，再 `blend_back` 融合回原图，仍保证蒙版外像素与原图逐位相等）→ 存入 images/meta → 返回 `result = {image: {id, name, width, height, preview}, parent_id, label, mode_used, elapsed_ms, note, tiles, crop_side}`（`tiles` 为实际调用的块数，`crop_side` 为裁剪边长，meta 同步记录）。`mode_used` 聚合：全部 demo_local → demo_local；任一 masked_edit → masked_edit；否则 prompt_only_fallback。`note` 为中文短句：masked_edit 单块 `"已调用中转站图像编辑接口"`，多块（`tiles > 1`）追加 `"（原分辨率分 N 块重绘）"`；prompt_only_fallback 同理；demo_local 固定 `"本地修补（未调用模型）"`。某一块失败即返回清晰中文错误，不保存半成品。
- `export_image_path`：按 fmt 保存（png 无损；jpeg 用 quality），不存在目录则报错返回 `{ok:False,error}`；绝不覆盖已有文件之外做多余操作（同名直接写，由前端保存对话框确认）。

### 3.5 测试 tests/test_core.py

用 `unittest`（pytest 若不可用也能跑 `python -m unittest`）。用 `LOCALRETOUCH_HOME` 指向临时目录。至少覆盖：配置往返与 safe_config 不含 key；rasterize_mask 的 bbox、add、erase；demo analyze（含 hint_box）；demo generate 端到端并断言**蒙版外像素与原图逐位相等**、蒙版内确实变化；export_image_path 出 PNG/JPEG 文件且可读；RelayProvider 的 JSON 解析容错（可用 fake response 单测）。测试里用 PIL 生成 320×240 合成图，不依赖外部资源。

## 4. 前端契约（app/web/）

- 单页：`index.html` + `styles.css` + `app.js`，无构建步骤、无 CDN、无外部网络请求。图标全部内联 SVG（线性 1.5px）。
- 与后端通信：`window.pywebview.api.<method>(...)` 返回 Promise；**同时**在 `app.js` 里内置 `MockBridge`：当 `window.pywebview` 不存在时（普通浏览器打开/截图），自动 mock `bootstrap/save_config/test_connection/analyze_problem/generate/export_image`，并允许 `?demo=1&state=empty|describe|confirm|result&settings=1` 直接进入指定界面状态用于截图核验；mock 使用 `assets/sample.jpg`。
- 所有 UI 文案为简体中文；可见文案禁用 em dash（—）、禁止 emoji、禁止出现 "AI 生成" 之外的英文装饰标语。
- 需要覆盖的状态：`empty`（未上传）、`describe`（已上传待描述）、`analyzing`、`confirm`（确认蒙版）、`generating`、`result`（对比与导出）、设置弹窗、toast。

### 4.1 视觉规范：液态玻璃 × 摄影

参考 `design_skills/awesome-skills_glassmorphism_SKILL.md`、`design_skills/awesome-glassmorphism-DESIGN.md`、`design_skills/taste-skill-SKILL.md` 的规则，落实为：

- 基调：暗房/光学器材质感。背景 `#0A0B0D`，叠加一层极淡径向光与细颗粒（SVG feTurbulence，透明度 ≤ 0.035）。当照片载入后，画布背后用同一张图放大模糊（`filter: blur(60px) saturate(.9) brightness(.45)`）做环境光，玻璃面板靠 `backdrop-filter` 折射这层底色。
- 液态玻璃材质 `.glass`：半透明渐变底（`rgba(255,255,255,.10)` → `.045`）、`backdrop-filter: blur(28px) saturate(170%)`、24px 圆角、1px 半透明描边、顶部内高光 `inset 0 1px 0 rgba(255,255,255,.28)`、深投影；外沿再叠一圈 1px 渐变高光边框（`::before` + `mask` 合成）模拟玻璃边缘反光。只允许一层，不做多层嵌套毛玻璃。
- 强调色：暗房安全灯暖琥珀 `#F2A45C`（蒙版覆盖、主按钮、焦点环），辅助冷银 `#C9CED6`，成功 `#5FD39A`，错误 `#F07A6A`。禁止紫色、霓虹、蓝紫渐变。
- 字体：拉丁与数字用 Plus Jakarta Sans（下载 woff2/ttf 到 `fonts/`，失败则回退 `Segoe UI`），参数数字用 JetBrains Mono；中文回退 `"Microsoft YaHei UI", "PingFang SC", sans-serif`。标题 600 字重、字距收紧；正文 13-14px，行高 1.6。
- 布局（1440×900 设计基准，最小宽 1120）：
  - 顶栏 56px 玻璃条：左品牌标（内联 SVG 光圈环）+ LocalRetouch + 小字「局部修图」；中部分段步骤条（导入 · 描述 · 蒙版 · 成片，当前步高亮）；右侧模式胶囊（演示模式/接口模式）+ 设置按钮。
  - 左栏 280px 玻璃面板：当前照片缩略图卡（文件名、W×H 等宽数字）、历史版本列表（原图、修复 1…，点击切换预览，当前高亮）、底部「重新选择照片」。
  - 中央画布舞台：玻璃圆角框内 contain 显示照片，上覆 `<canvas>` 蒙版层（暖琥珀半透明填充 `rgba(242,164,92,.32)` + 1.5px 实线描边 `#F6BE8A`）。底部居中浮动工具药丸（确认蒙版态出现）：框选、画笔、橡皮、清除，加画笔大小滑杆。
  - 右栏 340px 玻璃检查器：按状态切换（见 4.2）。
  - 设置弹窗：居中玻璃面板，含 中转站地址、API Key（password，已保存时 placeholder 显示「已保存，留空保持不变」）、视觉模型、图像模型、运行模式（接口 / 演示）。按钮：测试连接（结果就地显示）、保存、关闭。Esc 与点击遮罩关闭。
  - toast：右下角玻璃条，3.5 秒自动消失。
- 动效：页面载入一次面板错峰上浮淡入（≤ 520ms）；状态切换 180ms 淡入；按钮按下 scale(.98)；滑块对比拖动实时。全部包在 `@media (prefers-reduced-motion: reduce)` 降级里。
- 可访问性：焦点环 2px `#F2A45C`、对比度 ≥ 4.5:1、按钮有 aria-label、键盘 Esc 可用、`cursor: pointer`。
- 禁忌：不用 emoji 当图标；不做 landing page 式大标题与营销段落；不使用卡片三连、眉标（eyebrow）堆叠、01/02 编号装饰、无意义光晕；圆角与间距保持 8px 基准节奏。

### 4.2 交互状态机（app.js）

- `empty`：画布区显示玻璃拖放卡「把照片拖到这里，或点击选择」；支持点击调用 `pick_image()`、拖拽读文件转 dataURL 调 `import_image_dataurl`。
- `describe`：右栏标题「描述问题」，textarea placeholder「例如：右下角这块颜色溢出了，边缘发绿」；提示「可先在图上框出大致范围，也可以不框」；主按钮「分析问题」→ `analyzing` → `analyze_problem`。画布工具切换为「框选」可用（拖拽得到 hint_box，可选）。
- `confirm`：右栏显示「AI 的理解」：问题类型胶囊、interpretation、可编辑的修复指令输入框；蒙版可继续用 框选/画笔/橡皮 修改（初始蒙版 = analysis.bbox，通过向 maskSpec.bbox 赋值、strokes 记录增量）；滑杆「边缘过渡」（feather 0.002–0.05，默认 0.012）；开关「颜色匹配」（默认开）、「泊松融合」（默认关，开启时颜色匹配禁用）；主按钮「开始修复」→ `generating` → `generate`；次按钮「重新描述」回 `describe`。
- `result`：画布显示修复后的图，顶部叠加前后对比滑杆（左原图右修复图，默认分割线 50%，手柄玻璃圆钮）；右栏显示「修复完成」、mode note、耗时、「导出成片」（主，点开调用 `export_image`）、「继续修下一处」（次，返回 describe，保留当前图为新原图）、「放弃本次」（次，回到 parent 图并回 describe）。
- 每次成功结果把 `{id, label, preview}` 压入历史版本栈并刷新左栏列表；点击历史版本调 `get_image(id)` 切换画布显示（只读预览，继续修下一处时以当前选中版本为基准）。
- 缩放：画布 contain 自适应，窗口 resize 时重算 canvas 尺寸；maskSpec 坐标始终归一化 0..1。

## 5. 验收自检（两个 agent 各自完成）

- 前端：用普通浏览器打开 `app/web/index.html`（带 `?demo=1&state=...`）无控制台报错；1440×900 与 1120×720 两档截图布局不溢出、不重叠；所有状态可达。
- 后端：`python -m unittest tests.test_core -v` 全绿；`python -c "from app.core.bridge import Api; print(Api().bootstrap())"` 正常输出。
