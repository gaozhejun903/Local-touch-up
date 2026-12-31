# LocalRetouch 胶片模拟（SpektraLab 引擎）集成指令规范

**版本**　v1.0 草案　｜　**适用平台**　Windows 10/11 x64　｜　**状态**　拟开发，尚未接入
**引擎依赖**　SpektraLab Windows v2.5.0-beta.1 宿主进程（`spektralab-host.exe`，host protocol 1）

本文档是胶片模拟功能接入 LocalRetouch 的实现契约。实现者必须逐条落实；未注明"可选"的条目均为必须项。与 `docs/build_spec.md` 冲突时，以本文档为准；本文档未涉及的部分沿用 `docs/build_spec.md`。

## 1. 目标与边界

在 LocalRetouch 现有"局部修图"流程之后，增加一步本地"胶片模拟"：用户选胶片与相纸，引擎按物理过程重新渲染成片，生成一个新版本，可继续导出。引擎是 SpektraLab 的 Windows 原生 Vulkan 实现（C++20，光谱模型，非 LUT 调色），由本地子进程提供，**不上传任何图像，不调用网络**。

**首版范围**

- 胶片/相纸选择（121 款胶片、9 款相纸，来自引擎自带的 `StockCatalog.json`）、强度、胶片曝光补偿、颗粒与光晕开关。
- 预览渲染（`preview` tier）与最终渲染（`full` tier）。
- 结果为新的图片版本，复用现有历史版本胶片条与导出链路。
- 引擎不可用时功能整体禁用并给出原因，不得影响原有修图功能。

**首版不做**

- RAW 直通导入、片边/日期后背/漏光/多重曝光、多胶片批量套用、3D LUT 导入、镜头校正、图库。
- 从源码编译引擎；macOS / Linux 支持。
- 把胶片模拟并入 `imaging.blend_back` 的局部融合。

**不可破坏的约束**

1. **原图只读**：任何胶片操作不得修改已存入 `self.images` 的 `PIL.Image` 对象。
2. **局部修复不变量**：`blend_back` 仍保证"蒙版外像素与原图逐位相等"。胶片模拟是整图后处理，只能作为独立步骤作用于某个已完成版本，生成新版本。
3. **离线**：胶片渲染全程本地；不得为胶片功能发出任何 HTTP 请求。
4. **许可**：LocalRetouch 整体以 GPL-3.0-or-later 发布（见第 8 节）。这是接入的前置条件。

## 2. 已核实的基线事实

以下事实来自 2026-12-31 对官方 Release 与本机的实际检查，实现时以这些值为准；如需升级引擎版本，必须同步修改本节与附录 B。

### 2.1 固定版本与校验

| 项目 | 值 |
|---|---|
| Release tag | `spektralab-windows-v2.5.0-beta.1` |
| 源码 commit | `acef77a18e2d8d6f1e94e03155877715fdb234bb`（分支 `Windows_Linux_v2`） |
| 便携包 URL | `https://github.com/JamesQiu2005/SpektraLab/releases/download/spektralab-windows-v2.5.0-beta.1/SpektraLab-2.5.0-beta.1-windows-x64-portable.zip` |
| 便携包 SHA-256 | `429913f0499711c3d04bc4e3d39f59ab7c1a2c73192b3866bc8338bb79a07ef5` |
| 便携包大小 | 66,120,167 字节 |
| 对应源码包 | 同 Release 下 `SpektraLab-2.5.0-beta.1-windows-x64-source.zip`（SHA-256 `e011bfaf9184cba472d9851f259320588d0006cf8cd63e07891800060a9df197`） |
| 宿主版本 | `spektralab-host` 0.1.0，`build_info = spektrafilm-native 0.1.0 (Dec 28 2026 01:12:08, math=probed)` |

### 2.2 需要随包分发的文件（白名单）

从便携包解压目录 `SpektraLab-2.5.0-beta.1-windows-x64-portable/` 中**只取**：

| 源路径 | 大小（约） | 用途 |
|---|---|---|
| `spektralab-host.exe` | 19,182,507 字节 | 引擎宿主进程，必须 |
| `host/engine/**` | 48.4 MB / 254 个文件 | 运行资源：`profiles/`（胶片与相纸配置）、`spektrafilm_constants.bin`、`print_luts.json`、`vulkan/`（SPIR-V）、`DI/`、`io/sRGB.icc`、`lensfun/` 等，必须完整保留目录结构 |
| `host/licenses/**`、`licenses/project/**` | 约 1.6 MB | 第三方与项目许可文本，必须随包附带（GPL/CC BY-SA 合规） |
| `agents/StockCatalog.json` | 41 KB | 胶片/相纸目录（130 条：121 款胶片 + 9 款相纸），只取这一个文件 |

**不得打包**：`agents/node.exe`（约 93 MB）、`agents/agent.mjs`、`spektralab-v2.exe`、`spklib-host.exe`、`WebView2Loader.dll`、`licenses/rust/**`、`licenses/package-lock.json`、`licenses/Cargo.lock`。

打包后新增体积约 68 MB（解压态）。本项目不提交二进制到 Git，由脚本按固定版本拉取（见第 8 节）。

### 2.3 宿主启动条件与已知风险

- 启动命令：`spektralab-host.exe --resources <host/engine 目录> [--device <index>] [--log-level error|info|debug]`。`--resources` 必须是绝对路径。
- 运行条件：Windows x64；可用的 Vulkan 驱动（GPU）；引擎启动时做 Vulkan math probe 并**预留 3,221,225,472 字节（约 3 GB）系统提交内存**。
- 本机实测（RTX 5060 Laptop，15.7 GB 内存，剩余物理内存 3.26 GB / 可用提交内存 1.94 GB）：宿主 1.4 秒内正常应答 `hello`，但返回
  `backend = {"api":"vulkan","available":false,"error":"Vulkan math probe failed: Insufficient system commit budget for Vulkan allocation (available_bytes=1940004864, requested_bytes=1024, reserve_bytes=3221225472, gpu=NVIDIA GeForce RTX 5060 Laptop GPU). Free system memory and retry."}`。
  此时 `params_schema` 等引擎方法返回 `engine_error`，但 `hello`、`probe`、`thumbnail` 仍可用。
- **结论**：引擎可能因内存或驱动不可用。客户端必须在 `hello` 阶段读取 `backend.available`，不可用就整体禁用功能并原样展示中文原因；不得把启动失败当异常抛给用户。
- 官方验收环境为 MinGW GCC 15.2 构建 + NVIDIA RTX 5070 Ti；这是 Beta 版本，协议声明只做增量兼容。实现必须锁定版本与 SHA-256。

### 2.4 宿主协议（`desktop/HOST-PROTOCOL.md` 摘要，完整版以该文档为准）

传输：stdin/stdout 二进制帧，stderr 为纯文本日志。

```text
u32 LE  header_len      后面 JSON 头部的字节数
u32 LE  payload_len     JSON 之后的二进制负载字节数（可为 0）
u8[header_len]   UTF-8 JSON 头
u8[payload_len]  二进制负载
```

- 请求：`{"id": <u32>, "method": "<name>", "params": {...}}`
- 成功：`{"id": <u32>, "ok": true, "result": {...}}`
- 失败：`{"id": <u32>, "ok": false, "error": {"code": "<slug>", "message": "<text>"}}`
- 事件（无 id）：`{"event": "progress", "session", "progress_id", "fraction", "stage"}`，`stage` 取 `render` / `transform` / `encode` / `done`。
- 请求在宿主内**单工作线程串行处理**；只有 `cancel`、`ping`、`shutdown` 由读线程立即处理。
- 错误码：`bad_request`、`not_found`、`decode_failed`、`engine_error`、`unsupported`、`cancelled`、`io_error`、`internal`。

首版用到的宿主方法：

| 方法 | 入参 | 返回 / 说明 |
|---|---|---|
| `hello` | `{}` | `{protocol, host_version, build_info, backend:{api, available, device_name, device_type, math_mode, error?}, capabilities, resources_dir, methods, export_spaces?, view_formats?}` |
| `params_schema` | `{}` | 引擎参数 schema JSON；字段名与合法取值范围以它为准 |
| `open` | `{path, params?}` | `{session, width, height, kind, metadata, params, detected_input, output_color_space, timings_ms}`；`path` 支持 RAW / TIFF / JPEG / PNG，光栅图按其嵌入 ICC 解码 |
| `set_params` | `{session, delta:{...}}` | `{params}`；delta 事务生效，出错时 session 不变 |
| `render` | `{session, tier:"live"\|"preview"\|"full", format:"rgba8"\|"rgba16", display:"srgb"\|"display-p3"\|"prophoto", progress_id?, reprint?}` | `{image, tier, reprinted, negative_was_cached, engine_progress_id, timings_ms}` + 像素负载 |
| `close` | `{session}` | `{}` |
| `cancel` | `{session, progress_id}` | `{was_running}`；读线程立即处理 |
| `shutdown` | `{}` | `{}` 后进程退出 0 |

`render` 的像素：`result.image = {width, height, format, color_space, row_bytes}`。`format:"rgba8"` 为 8 位 RGBA、显示编码、首行在上、Alpha=255；`display:"srgb"` 时宿主已完成 ProPhoto→sRGB 输出变换（含曲线转换），客户端不再做任何颜色数学。每行字节数以 `row_bytes` 为准（实测示例中 1600 宽为 6400，即 `width * 4`），客户端必须按 `row_bytes` 步进解析。

已确认存在的参数键（来自引擎 wire 与随包 `agents/agent.mjs` 的字段映射，最终以 `params_schema` 为准）：

| 键 | 说明 |
|---|---|
| `film_stock` | 胶片 id，如 `kodak_portra_400` |
| `print_stock` | 相纸 id，如 `kodak_portra_endura` |
| `exposure_compensation_ev` | 胶片曝光补偿（EV） |
| `auto_exposure` | 自动曝光开关 |
| `grain_active` / `grain_sublayers_active` | 颗粒开关 / 分层颗粒 |
| `halation_active` | 光晕开关 |
| `print_exposure` | 印相曝光（喷印侧，重印代价低，首版不暴露） |

目录数据（`StockCatalog.json` 的 `stocks` 数组，共 130 条）字段：`id`、`name`、`shortName`、`stage`、`use`、`type`、`targetPrint`、`formats`、`grain`、`swatch`、`iso`、`pairedFilm`、`hasPreviewLUT`。区分规则已核实：`stage == "filming"` 为胶片（121 条，其中 `type` 为 `negative` 92 条、`positive` 29 条；`use` 为 `still` 或 `cine`），`stage == "printing"` 为相纸（9 条）。负片的 `targetPrint` 指向默认配对相纸（如 `kodak_portra_400` → `kodak_portra_endura`）；反转片的 `targetPrint` 为空字符串，使用默认相纸。默认组合为 `kodak_portra_400` + `kodak_portra_endura`。

## 3. 总体架构与数据流

~~~mermaid
flowchart LR
    UI[app/web 胶片面板] -->|pywebview api| BR[bridge.py 新增方法]
    BR --> FM[app/core/film.py 宿主客户端]
    FM -->|临时 sRGB PNG| TMP[(%APPDATA%/LocalRetouch/film_tmp)]
    FM -->|stdin/stdout 二进制帧| HOST[spektralab-host.exe]
    HOST --> RES[host/engine 资源]
    HOST -->|Vulkan| GPU[GPU]
    FM -->|RGBA8 像素| BR
    BR -->|生成新版本| IMG[images / meta / 历史胶片条]
    IMG -->|导出走原链路| EXP[save_image_with_color]
~~~

一次胶片模拟的固定顺序：

1. 前端调用 `apply_film(image_id, ...)`；`bridge` 校验参数并从 `self.images` 取父版本 `PIL.Image`（RGB uint8，已是 sRGB 工作空间）。
2. `film.py` 把该图存为临时 sRGB PNG（嵌入 sRGB ICC；路径在 LocalRetouch 自己的缓存目录，文件名唯一，绝不写用户照片所在目录）。
3. `open {path}` → 得到 `session`；若已知父图对应目录条目可把 `film_stock`/`print_stock` 作为 `params` 一并传入，否则随后 `set_params {session, delta}` 设置：`film_stock`、`print_stock`、`exposure_compensation_ev`、`grain_active`、`halation_active`；关闭自动曝光之外的其他字段不要改动。
4. `render {session, tier:"preview"|"full", format:"rgba8", display:"srgb"}`；读取响应像素负载并校验 `len(payload) >= row_bytes * height`。
5. `close {session}`，删除临时文件（无论成功失败）。
6. `PIL.Image.fromarray(buf[..., :3], "RGB")` 得到引擎成片 `F`；按强度 `s` 做混合：`out = round(s * F + (1 - s) * P)`（uint8，仅此一处数值运算，sRGB 显示空间混合，写入文档说明）。
7. `_store_image(out, name, meta)` 生成新版本并返回；`meta.color` 沿用父版本，导出仍走原 `save_image_with_color`。

预览与最终渲染使用同一个 session：前端"预览"用 `preview` tier，"应用/导出"用 `full` tier；session 按 `(image_id, 胶片参数快照)` 复用，参数变化时 `set_params`，换图则 `close` 后重建。禁止在 UI 线程同步等待渲染。

## 4. 文件改动清单

| 文件 | 动作 | 内容 |
|---|---|---|
| `vendor/spektralab/` | 新增，**不入库** | 由拉取脚本生成：`spektralab-host.exe`、`engine/**`、`licenses/**`、`StockCatalog.json`、`SOURCE.txt` |
| `scripts/fetch_film_engine.py` | 新增 | 下载固定 ZIP、校验大小与 SHA-256、按白名单解压到 `vendor/spektralab/`，写入版本与来源 |
| `.gitignore` | 修改 | 追加 `vendor/spektralab/` |
| `app/core/film.py` | 新增 | 宿主客户端与高层 `apply_film_to_image`（见第 5 节） |
| `app/core/bridge.py` | 修改 | 新增 `film_status`、`list_film_stocks`、`apply_film`（见第 6 节）；`Api.__init__` 增加胶片计数器与客户端字段 |
| `app/web/index.html`、`styles.css`、`app.js` | 修改 | 成片步骤的胶片面板与状态（见第 7 节） |
| `build_exe.py`、`LocalRetouch.spec` | 修改 | 收集 `vendor/spektralab` 到冻结包；自检增加宿主存在性与 `hello` 探测 |
| `LICENSE`、`NOTICE`、`README.md` | 新增/修改 | GPL-3.0-or-later 全文、第三方声明、许可与来源说明（见第 8 节） |
| `tests/test_film.py`、`tests/fakes/fake_host.py` | 新增 | 协议与桥接单元测试、假宿主 |
| `tests/test_core.py` | 修改 | 回归确认原方法签名与行为不变 |
| `requirements.txt` | 不变 | 客户端只用标准库（`subprocess`、`struct`、`threading`、`json`、`tempfile`、`pathlib`） |

## 5. `app/core/film.py` 契约

### 5.1 公开对象

- `class FilmEngineError(Exception)`：属性 `code`（宿主错误码或本地码）、`message`（中文可读）；`str()` 返回中文信息。
- `class FilmHost`：
  - `start() -> dict`：懒启动宿主并完成 `hello`；返回 `hello.result`。已启动则直接返回缓存。失败抛 `FilmEngineError(code="engine_unavailable" | "spawn_failed")`。
  - `request(method: str, params: dict, timeout: float, payload: bytes = b"") -> tuple[dict, bytes]`：返回 `(result, payload)`；`ok=false` 时抛 `FilmEngineError(code=error.code, message=error.message)`。
  - `close()` / `shutdown()`：结束进程；`atexit` 注册清理。
  - 属性：`available: bool`、`device_name: str`、`unavailable_reason: str`、`host_version: str`。
- `def host_dir() -> Path`：定位 `vendor/spektralab`；优先环境变量 `LOCALRETOUCH_SPEKTRA_DIR`；冻结态用 `sys._MEIPASS`（PyInstaller onedir）下的 `vendor/spektralab`；开发态用仓库根 `vendor/spektralab`。目录缺少 `spektralab-host.exe` 或 `engine/` 时抛 `FilmEngineError("engine_missing", "未安装胶片引擎，请先运行 scripts/fetch_film_engine.py")`。
- `def load_catalog() -> dict`：读取 `StockCatalog.json`，返回 `{"films": [...], "papers": [...], "defaults": {"film": "kodak_portra_400", "print": "kodak_portra_endura"}}`。分类规则：`stage == "filming"` 归胶片（121 条），`stage == "printing"` 归相纸（9 条）；测试中固化期望数量。
- `def render_film(image: PIL.Image, *, film_stock: str, print_stock: str, strength: float = 1.0, exposure_ev: float = 0.0, grain: bool = True, halation: bool = True, tier: str = "full", timeout: float = 180.0) -> tuple[PIL.Image, dict]`：完成第 3 节第 2–6 步；返回 `(图像, {"elapsed_ms", "timings_ms", "width", "height"})`。校验：`film_stock` 必须在胶片目录中、`print_stock` 必须在相纸目录中（不强制要求配对）；`strength` 夹到 `[0, 1]`，`exposure_ev` 夹到 `[-2.0, 2.0]`；`tier ∈ {"preview", "full"}`。
- `def get_host() -> FilmHost`：进程级单例。
- `def film_status() -> dict`：返回 `{"available", "reason", "device", "host_version", "protocol", "films", "papers", "methods"}`，不抛异常。

### 5.2 进程与线程模型

1. 启动参数：`[host_exe, "--resources", str(engine_dir), "--log-level", "error"]`，`cwd=host_exe.parent`，`stdin=PIPE`、`stdout=PIPE`、`stderr=PIPE`，`creationflags=subprocess.CREATE_NO_WINDOW`（Windows）。不得用 `text=True`。
2. 一个**读线程**常驻：循环读 8 字节帧头 → 读 JSON（UTF-8）→ 读 payload；按 `id` 投递给等待者；无 `id` 且带 `event` 的存为事件（只保留最近 32 条，`progress` 可用于调试）；读到 EOF 时把所有等待者标记为 `host_exited` 并把 `available` 置 False。
3. 一个**日志线程**常驻排空 stderr，只保留最近 40 行到内存（用于错误附注），禁止打印到控制台，禁止当作协议解析。
4. 请求-响应：`request()` 持有一把互斥锁，保证同一时刻只有一个在途请求（宿主工作线程本身串行），写入帧后阻塞等待该 `id` 的结果或超时。超时抛 `FilmEngineError("timeout", "胶片引擎响应超时")`，并把宿主标记为不健康，下一次调用重启进程。
5. 帧编解码：`u32 LE header_len + u32 LE payload_len + JSON + payload`。`header_len` 上限 16 MB、`payload_len` 上限 512 MB，越界按 `protocol_error` 处理。
6. 重启策略：进程意外退出后，下一次 `start()`/`request()` 自动拉起一次；同一操作最多重试一次，仍失败则返回中文错误，不做无限重试。
7. 超时建议：`hello` 15 秒；`open` 30 秒；`preview` 渲染 60 秒；`full` 渲染 180 秒；`close` 5 秒；`shutdown` 3 秒。超时后调用 `cancel`（带 `progress_id`）再杀进程兜底。

### 5.3 临时文件与像素约定

- 目录：`config.get_config_dir()` 下的 `film_tmp/`，不存在时创建；文件名 `film_<uuid4hex>.png`；`PIL.Image.save(..., "PNG", icc_profile=srgb_icc_bytes())`。
- `open` 的 `path` 传绝对路径（`Path.resolve()`），兼容含空格与中文的路径。
- 像素解析：`rgba = np.frombuffer(payload, np.uint8)`；按 `row_bytes` 与 `height`  reshape 或切片（`row_bytes` 可能大于 `width*4`，必须按 `row_bytes` 步进，不能假设紧密排列）；取前 `width*4` 字节 reshape 为 `(height, width, 4)`，丢弃第 4 通道。
- 强度混合用 `np.float32` 计算后 `np.rint(...).clip(0,255).astype(np.uint8)`；`strength >= 0.999` 时直接返回引擎结果，避免无意义的舍入。
- 任何异常路径都必须 `finally` 删除临时文件并 `close` session；`finally` 中不得再抛异常掩盖原始错误。

### 5.4 错误映射（给用户的中文提示）

| 来源 | 判定 | 用户可见信息 |
|---|---|---|
| 宿主未安装 | `host_dir()` 缺文件 | `未安装胶片引擎，请先运行 scripts/fetch_film_engine.py` |
| 进程起不来 | `spawn_failed` | `胶片引擎启动失败：<系统错误>` |
| 无 Vulkan / 内存不足 | `hello.backend.available == false` | `胶片引擎不可用：<backend.error 原文>`（保留英文原因，前面加中文前缀） |
| 打开失败 | `decode_failed` / `not_found` | `胶片引擎无法读取该图片` |
| 参数被拒 | `bad_request` / `unsupported` | `当前胶片引擎不支持该设置：<message>` |
| GPU 故障 | `engine_error` | `胶片引擎渲染失败，请重试或重启软件` |
| 超时 | `timeout` | `胶片渲染超时，请重试` |
| 取消 | `cancelled` | `已取消胶片渲染` |

## 6. `bridge.py` 新增契约

所有新方法沿用现有约定：返回 JSON 可序列化 dict；异常一律捕获并返回 `{ok: False, error: 中文}`；不得抛出到 JS。新增字段：`Api.__init__` 中 `self.film_counter = 0`，`self.film = film`（模块引用）。

| 方法 | 入参 | 返回 |
|---|---|---|
| `film_status()` | 无 | `{ok: True, available: bool, reason: str, device: str, host_version: str, films: int, papers: int}`；未安装/未启动也算 `ok: True, available: False` |
| `list_film_stocks()` | 无 | `{ok: True, available: bool, films: [{id, name, short_name, iso, type, swatch, target_print, formats}], papers: [{id, name}], defaults: {film, print}}`；不可用时 `films: [], papers: []` |
| `apply_film(image_id, film_stock, print_stock=None, strength=1.0, exposure_ev=0.0, grain=True, halation=True)` | 见左 | 成功：`{ok: True, result: {image, parent_id, label, mode_used: "film_engine", elapsed_ms, note, film: {stock, stock_name, print, print_name, strength, exposure_ev, grain, halation}}}`；失败：`{ok: False, error, code?}` |

`apply_film` 执行规则：

1. 校验 `image_id` 存在，否则 `{ok:False, error:"找不到指定的图片，请重新选择照片"}`。
2. 校验 `film_stock` 在胶片目录中，否则 `{ok:False, error:"未知的胶片：<id>"}`；`print_stock` 为空时取该胶片目录项的 `targetPrint`，仍为空（如反转片）则取默认相纸 `kodak_portra_endura`；`print_stock` 非空时必须在相纸目录中，否则 `{ok:False, error:"未知的相纸：<id>"}`。
3. `strength` 转 float 并夹到 `[0, 1]`；`exposure_ev` 夹到 `[-2, 2]`；`grain`/`halation` 转 `bool`。`strength == 0` 直接返回 `{ok:False, error:"强度不能为 0，请至少保留少许胶片效果"}`。
4. 调用 `film.render_film(...)`（`tier="full"`），得到成片 `out` 与计时；`out.size` 必须等于父图尺寸，否则报错不落库。
5. `self.film_counter += 1`，`label = f"胶片 {n}"`；新文件名沿用 `generate` 的命名方式：`<父文件名去扩展>_胶片{n}<原扩展或 .png>`。
6. `_store_image(out, new_name, {parent_id: image_id, label: label, mode_used: "film_engine", elapsed_ms, note: "已用 SpektraLab 引擎完成胶片模拟", color: parent_meta.get("color"), film: {...}})`。
7. 返回结构中的 `result.image` 即 `self._image_info(new_id)`（含 `preview` data URL）。
8. 错误码透传：引擎不可用返回 `code:"film_unavailable"`；其余 `code` 为 `FilmEngineError.code`。前端据此决定禁用或提示。

现有 `bootstrap`、`generate`、`export_image`、`export_image_path`、`get_image` 的签名与返回结构**不得改动**；`_NOTE_BY_MODE` 等既有映射保持不变。

## 7. 前端契约（`app/web/`）

### 7.1 入口与状态

入口放在"成片"步骤的右栏（现有结果面板内新增"胶片模拟"分区），不改四步导航。新增状态：

- `film_ready`：显示胶片卡列表、相纸下拉、三个参数控件与主按钮"应用胶片模拟"。
- `film_unavailable`：隐藏控件，仅显示一行说明："胶片引擎不可用：<reason>"，不显示重试按钮。
- `film_running`：主按钮变为禁用态并显示"正在冲洗…"，画布保留当前图并可继续对比；完成后 toast 提示并切到新版本（`film_result`），失败回到 `film_ready` 并 toast 错误。

所有胶片相关数据来自 `film_status` / `list_film_stocks`，禁止在前端硬编码完整胶片表；`MockBridge` 内置 8–10 款胶片与 3–4 款相纸即可（覆盖负片、反转片、黑白、电影负片各至少一款），并支持 `?state=film_ready|film_unavailable` 截图态。

### 7.2 控件

| 控件 | 规格 |
|---|---|
| 胶片选择 | 可搜索列表/卡片，每项显示名称（`name` 或 `shortName`，如 `Kodak Portra 400`）、`ISO` 标签与 `swatch` 色点；可按 `type`（`negative` 负片 / `positive` 正片）筛选，`use == "cine"` 的标"电影"角标；目录里没有单独的"黑白"分类字段，不得虚构；默认选中 `kodak_portra_400` |
| 相纸选择 | 下拉，默认 `kodak_portra_endura`；切换胶片时若当前相纸不是该胶片的 `targetPrint` 且存在配对，则自动切到配对相纸 |
| 强度 | 滑杆 0–100%，默认 100%，步进 1%；显示为 `100%` |
| 胶片曝光 | 滑杆 -2.0 至 +2.0 EV，默认 0.0，步进 0.1，等宽数字显示 `+0.0 EV` |
| 颗粒 / 光晕 | 两个开关，默认都开 |
| 主按钮 | "应用胶片模拟"；运行中禁用；成功后新版本出现在左侧历史列表与底部胶片条 |

### 7.3 视觉与文案

- 沿用现有玻璃材质、琥珀强调色 `#F2A45C` 与 8px 间距节奏；胶片色点只作为小圆点，不得用 emoji 或外链图片。
- 文案全部简体中文，不使用 em dash 与 emoji；引擎署名放在面板底部小字：`胶片过程模型来自 spektrafilm / SpektraLab（GPL-3.0-or-later）`。
- 版本标签统一"胶片 N"；`对比` 滑杆继续工作：胶片版本的对比基准为其 `parent_id` 版本。

## 8. 打包、拉取与许可

### 8.1 `scripts/fetch_film_engine.py`

- 固定常量：`RELEASE_TAG`、`ZIP_URL`、`ZIP_SHA256`、`ZIP_SIZE`（附录 B）。
- 流程：若 `vendor/spektralab/.stamp.json` 已存在且版本号一致 → 直接退出 0；否则下载到临时目录（`urllib.request`，超时 120 秒）→ 校验大小与 SHA-256（不一致则删除并报错退出 1）→ 用 `zipfile` 仅解压白名单文件到 `vendor/spektralab/`（`spektralab-host.exe`、`engine/**` 映射到 `vendor/spektralab/engine/`、`licenses/**`、`StockCatalog.json`）→ 写入 `.stamp.json`（tag、commit、sha256、拉取时间）和 `SOURCE.txt`（上游仓库、tag、commit、源码包 URL、许可证说明）。
- 支持 `--force` 重新拉取；支持 `--check` 只校验现有文件（供 CI 与 `build_exe.py` 调用）。不得覆盖或删除白名单之外的任何文件。

### 8.2 PyInstaller

- `LocalRetouch.spec` 的 `datas` 增加 `("vendor/spektralab", "vendor/spektralab")`；`build_exe.py` 在打包前调用 `fetch_film_engine.py --check`，缺失则先拉取。
- 冻结后 `sys._MEIPASS/vendor/spektralab/spektralab-host.exe` 与 `.../engine` 必须存在；`--selftest` 增加一项：定位宿主并发送 `hello`，把 `available`、`reason`、`host_version` 写入自检 JSON；`available=false` 不算自检失败。
- 预期安装包增重约 68 MB（onedir，`dist/LocalRetouch/` 内 `_internal/vendor/spektralab/` 或等价位置）；不得把 `agents/` 或任何 `node.exe` 打进包。

### 8.3 许可（必须完成才可分发）

1. 仓库根新增 `LICENSE`：GPL-3.0-or-later 全文。`README.md` 顶部或末尾增加"许可"节：LocalRetouch 以 GPL-3.0-or-later 发布；胶片模拟使用 SpektraLab 引擎（GPL-3.0-or-later，© JamesQiu2005，衍生自 Andrea Volpato 的 spektrafilm），随包附带 `host/licenses/**` 原文。
2. 新增 `NOTICE`：列出 SpektraLab（代码，GPL-3.0-or-later）、spektrafilm（胶片与相纸配置、放大 LUT，CC BY-SA 4.0）、随包第三方（LibRaw LGPL-2.1、Lensfun、OpenEXR、libheif、Little CMS、stb、Vulkan-Headers 等，以 `host/licenses/` 为准）。
3. **对应源码**：发布二进制时必须在 README/关于页给出上游对应源码位置（tag `spektralab-windows-v2.5.0-beta.1` 与源码包 URL），以及 LocalRetouch 自身源码仓库；若将来修改引擎源码，必须把修改后的源码一并公开。
4. **商标**：功能命名使用"胶片模拟"，不得将功能命名为 "SpektraLab"、不得使用 SpektraLab 图标暗示官方背书；界面与文档中只以"引擎来自 SpektraLab"的事实性措辞署名。

## 9. 测试与验收

### 9.1 单元测试（不依赖真宿主与 GPU）

`tests/fakes/fake_host.py` 实现与宿主同协议的假进程（可脚本化返回 `hello` 可用/不可用、错误码、延迟、崩溃）。`tests/test_film.py` 至少覆盖：

1. 帧编解码往返（含 0 字节 payload、含中文 JSON、超限长度拒绝）。
2. `render_film`：假宿主返回已知 RGBA8 时，输出像素、尺寸、`strength` 混合数学（0.5 混合、1.0 直通）正确；`row_bytes > width*4` 时解析正确。
3. 错误映射：`engine_unavailable`（backend.available=false）、`decode_failed`、`bad_request`、`timeout`、进程崩溃后重试一次的路径。
4. 超时与清理：超时后临时文件被删、session 被关闭、进程被杀。
5. 目录解析：9 款相纸 / 121 款胶片（以真实 `StockCatalog.json` 固化断言，白名单缺失时 skip）；默认组合与 `targetPrint` 配对正确。

### 9.2 桥接测试（`tests/test_core.py` 或 `tests/test_film.py`）

用假宿主注入 `Api`，覆盖：`film_status` 不可用时 `ok=True, available=False`；`list_film_stocks` 结构；`apply_film` 生成新版本（`parent_id`、`label="胶片 1"`、`mode_used="film_engine"`、`film` 字段、尺寸不变）；父版本对象像素未被修改；非法 `image_id`/胶片/强度 0 的中文错误；导出新版本仍保留父图 ICC。

### 9.3 真机集成测试（`LOCALRETOUCH_REAL_FILM=1` 时运行，否则 skip）

前置：已拉取引擎且 `film_status().available == True`。用 `app/web/assets/sample.jpg` 走完整链路：`open` → `set_params`（如 `kodak_portra_400` / `kodak_portra_endura`）→ `render` preview → `render` full；断言 full 输出尺寸等于输入、格式 RGBA8、`grain_active=false, halation_active=false` 时同参数两次渲染逐字节一致、`elapsed_ms > 0`。同时记录本机 GPU 的首次/二次 full 渲染耗时到测试输出（仅记录，不设硬阈值）。引擎不可用（如本机当前提交内存不足）时测试必须明确 skip 并打印 `backend.error`，不得判失败。

### 9.4 界面与手工验收清单

- 截图脚本增加 `film_ready`、`film_unavailable` 两个状态，无横向溢出、无控制台报错。
- 真机可用时：选择 Portra 400 + Portra Endura，点"应用胶片模拟"，新版本出现、标签"胶片 1"、对比滑杆可拖动、导出 PNG/JPEG 成功且色彩配置与原逻辑一致；连续应用两张不崩溃；处理中切换版本不产生错位结果。
- 真机不可用时：面板显示"胶片引擎不可用：<原因>"，其余导入、描述、蒙版、局部修复、导出全部正常；`--selftest` 正常产出 JSON。
- 卸载/删除 `vendor/spektralab` 后源码运行：给出"未安装胶片引擎"提示，不崩溃。

## 10. 实施顺序与完成标志

| 阶段 | 内容 | 完成标志 |
|---|---|---|
| M0 环境探针 | 写 `fetch_film_engine.py`，拉取到 `vendor/spektralab/`；用独立脚本完成 `hello`/`open`/`set_params`/`render` 手工验证（可参考本机已解包到临时目录的便携包） | 在可用 Vulkan 的机器上拿到一张 `sample.jpg` 的 sRGB 渲染结果并记录耗时；明确记录 `params_schema` 中胶片/相纸/曝光/颗粒/光晕字段名与 `preview` tier 的实际输出尺寸 |
| M1 客户端 | `app/core/film.py` + 假宿主 + 单测 | 9.1 全绿，不依赖 GPU |
| M2 桥接 | `bridge.py` 三个新方法 + 测试 | 9.2 全绿，原 `tests/test_core.py` 回归全绿 |
| M3 前端 | 胶片面板、状态、MockBridge、截图态 | 新增截图无溢出/报错，交互链路在浏览器 Mock 下可走通 |
| M4 打包与许可 | PyInstaller 收集、`--selftest`、`LICENSE`/`NOTICE`/README | 打包产物内宿主与资源齐全；自检 JSON 含胶片引擎状态；许可文件随包 |
| M5 真机验收 | 9.3 与 9.4 全部执行 | 可用/不可用两种路径都验证通过并留档 |

## 11. 待验证事项（实现时若与假设不符，以实测为准并回写本文档）

1. `preview` tier 的输出长边由谁决定（参数 schema 是否提供 `preview_long_edge` 之类字段），以及 `live` / `preview` / `full` 三档在 Windows 宿主上的实际尺寸与耗时。此前仅在文档中确认三档存在，未在真机 render。
2. `params_schema` 中胶片曝光、颗粒、光晕字段的准确拼写与取值范围（本文档的键名来自引擎 wire 与随包 agent 的映射，尚未在本机执行 `params_schema`，因本机 Vulkan 暂不可用）。
3. `StockCatalog.json` 中胶片与相纸的区分字段（`type` / `stage`）及各自准确数量；`type` 分类名用于前端分组时的映射。
4. 是否需要在首次调用前 `warm_up`（宿主协议未暴露 `spk_warm_up`，首版忽略；若首张预览明显偏慢可在 M0 记录）。
5. `grain_active=false` 与 `halation_active=false` 是否足以保证同参数多次渲染逐字节一致（用于 9.3 的确定性断言；若仍有其他随机项，改测均值误差阈值并记录）。

### 11.1 Windows 实测记录

使用固定版 Windows x64 宿主、协议 1 和 NVIDIA GeForce RTX 5070 Laptop GPU。以下时间仅供本机复测参考。

- 宿主提供 `preview_long_edge`，默认 1600，可设 800–8192。用 1600 × 1067 的 sample.jpg 按顺序请求 live、preview、full，三次都返回 1600 × 1067 RGBA8，单次 render 分别耗时 1312、161、157 ms。首次调用包含冷启动开销，未调用 warm_up。另用 5314 × 3017 样片验证 full 保留原尺寸。
- `exposure_compensation_ev` 支持 −8 至 +8，应用限制在 −2 至 +2。布尔字段为 `grain_active` 和 `halation_active`。手动补偿时关闭 `auto_exposure`。
- 按 `stage` 区分 filming 121 项、printing 9 项。关闭颗粒与光晕后，同一会话两次 full 输出逐字节相同。
- [实现记录与回归方法](../docs/implementation_status.md) 列出真实渲染、离线模拟和人工复核的范围。

## 附录 A　宿主协议握手与渲染示例

~~~text
→ {"id":1,"method":"hello","params":{}}
← {"id":1,"ok":true,"result":{"protocol":1,"host_version":"0.1.0","backend":{"api":"vulkan","available":true,"device_name":"...","device_type":"discrete"},"methods":[...], ...}}
→ {"id":2,"method":"open","params":{"path":"C:/Users/.../film_tmp/film_ab12.png","params":{"film_stock":"kodak_portra_400","print_stock":"kodak_portra_endura"}}}
← {"id":2,"ok":true,"result":{"session":"s1","width":1600,"height":1067,"kind":"png","params":{...},"timings_ms":{"decode":..,"open":..}}}
→ {"id":3,"method":"set_params","params":{"session":"s1","delta":{"film_stock":"kodak_portra_400","print_stock":"kodak_portra_endura","exposure_compensation_ev":0.0,"grain_active":true,"halation_active":true}}}
← {"id":3,"ok":true,"result":{"params":{...}}}
→ {"id":4,"method":"render","params":{"session":"s1","tier":"full","format":"rgba8","display":"srgb"}}
← {"id":4,"ok":true,"result":{"image":{"width":1600,"height":1067,"format":"rgba8","color_space":"sRGB","row_bytes":6400},...}} + 1600*1067*4 字节负载
→ {"id":5,"method":"close","params":{"session":"s1"}}
← {"id":5,"ok":true,"result":{}}
→ {"id":6,"method":"shutdown","params":{}}
~~~

（示例中的 id 与字段仅示意顺序；实际尺寸、耗时与返回字段以真机响应为准。）

## 附录 B　固定常量

~~~python
RELEASE_TAG = "spektralab-windows-v2.5.0-beta.1"
SOURCE_COMMIT = "acef77a18e2d8d6f1e94e03155877715fdb234bb"
ZIP_URL = (
    "https://github.com/JamesQiu2005/SpektraLab/releases/download/"
    "spektralab-windows-v2.5.0-beta.1/"
    "SpektraLab-2.5.0-beta.1-windows-x64-portable.zip"
)
ZIP_SHA256 = "429913f0499711c3d04bc4e3d39f59ab7c1a2c73192b3866bc8338bb79a07ef5"
ZIP_SIZE = 66120167
HOST_EXE = "spektralab-host.exe"
HOST_SHA256 = "0a9c326438b4ac7aefaced2a3b5df7306266df978b5451a8e4f8e23e251ad285"  # 取自包内 host/windows-build.json 的 hostSha256
SOURCE_ZIP_URL = (
    "https://github.com/JamesQiu2005/SpektraLab/releases/download/"
    "spektralab-windows-v2.5.0-beta.1/"
    "SpektraLab-2.5.0-beta.1-windows-x64-source.zip"
)
DEFAULT_FILM = "kodak_portra_400"
DEFAULT_PRINT = "kodak_portra_endura"
~~~
