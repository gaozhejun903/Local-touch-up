# LocalRetouch 局部修图

Windows 桌面修图应用：用户用自然语言描述画面问题（或顺手框选范围），系统生成蒙版，AI 只重生成蒙版内的区域，再与原图羽化衔接。蒙版外像素保持原样，不做整图重绘。界面为亮色液态玻璃主题 + 多彩渐变背景，按工作流顺序组织：顶部四步导航（导入 → 描述 → 蒙版 → 成片）、左侧竖排蒙版工具条、右侧随步骤切换的情境面板、底部版本胶片条，版式参考苹果官网与 IOPaint / RapidRAW 的开源做法（见 `docs/ui_research.md`）。设计文档见 `设计思路.md`，搭建契约见 `docs/build_spec.md`。

## 功能与流程

1. **配置**：右上角设置里填中转站地址、API Key、视觉模型（默认 `gpt-4o`）、图像模型（默认 `gpt-image-1`），可测试连接；点「自动获取模型」会用当前地址与 Key 调 `GET /models` 拉取可用模型，填入两个模型输入框的下拉候选。没有演示模式，解析与重绘都走中转站接口；未填 Key 时提示先配置。
2. **上传**：拖入图片或点击选择（JPG / PNG / WEBP / TIFF / BMP）。
3. **描述问题**：输入自然语言，可选先在图上框出大致范围。
4. **确认蒙版**：视觉模型返回问题类型、区域、解释与英文修复指令；蒙版可用框选 / 画笔 / 橡皮修改，可调边缘过渡、颜色匹配、泊松融合。
5. **局部生成**：按"裁剪块 + 蒙版"调用图像编辑接口（OpenAI 兼容 `/images/edits`）；接口不接受蒙版时自动退化为纯提示词编辑。
6. **衔接与导出**：颜色统计匹配 + 羽化回贴（或泊松融合）；前后对比滑杆；导出 PNG / JPEG（JPEG 可选质量 85/92/95/100）到新文件。

## 运行

```powershell
# 源码运行
python run_app.py

# 打包（PyInstaller onedir）
python build_exe.py
# 产物：dist\LocalRetouch\LocalRetouch.exe
```

### API Key 用环境变量提供（推荐）

程序不会把 Key 写死在代码里。读取优先级：环境变量 > 本地配置文件。

- `LOCALRETOUCH_API_KEY`（若未设置则读 `OPENAI_API_KEY`）：API Key。只要环境变量里有 Key，软件不会把它写入 `config.json`，设置里的 Key 输入框也会锁定并显示“已通过环境变量设置”。
- `LOCALRETOUCH_BASE_URL`、`LOCALRETOUCH_CHAT_MODEL`、`LOCALRETOUCH_IMAGE_MODEL`：可选，覆盖中转站地址与模型名（不设则在设置弹窗里改）。

设置方法（Windows 用户环境变量，永久生效）：

```powershell
# 方式一：双击或运行，粘贴 Key 时屏幕不回显
scripts\set_api_key.bat

# 方式二：直接传参
powershell -ExecutionPolicy Bypass -File scripts\set_api_key.ps1 -Key "sk-你的Key"
```

设置后需重新打开 LocalRetouch.exe（已打开的程序不会继承新环境变量）。

其余配置（中转站地址、模型名）保存在 `%APPDATA%\LocalRetouch\config.json`（可用环境变量 `LOCALRETOUCH_HOME` 重定向）；旧版本若在设置里保存过 Key，仍会作为后备读取。Key 不会写入日志或返回给前端。

## 色彩管理（避免导出色差）

- **读取时先取色彩数据**：载入图片（点击选择或拖入）时先读取 ICC 配置、EXIF ColorSpace（sRGB / 未校准）、DPI 与 EXIF 方向，画布顶部会显示识别到的色彩配置（如 `sRGB`、`Display P3`）。
- **编辑在 sRGB 工作空间**：原图带非 sRGB ICC（如 Display P3、Adobe RGB）时，先转到 sRGB 再交给模型与融合，保证模型看到的颜色与预览一致；蒙版外像素仍保持原值。
- **导出按原配置输出**：原图带 ICC 的转回原配置并嵌入同一份 ICC；原图未标记的按 sRGB 输出并嵌入标准 sRGB ICC，避免看图软件各自猜测；EXIF 方向归 1、色彩空间标为 sRGB，DPI 一并保留（PNG / JPEG / WebP / TIFF）。导出完成的提示会写明本次导出的色彩配置。

## 目录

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

## 测试

```powershell
$env:PYTHONIOENCODING='utf-8'
python -m unittest tests.test_core        # 后端 47 项（离线桩提供方，不联网）
python tests\test_gui_smoke.py            # 桌面窗口 + 真实桥冒烟
python tests\shots\_shots.py              # 七张界面截图 + 溢出/控制台检查
python tests\shots\_interact.py           # 浏览器 Mock 桥交互链路
dist\LocalRetouch\LocalRetouch.exe --selftest out.json   # 打包产物自检
```

## 已知限制

- 真实中转站接口未在本机联调（无 Key），联调时重点看 `/chat/completions` 的 JSON 输出与 `/images/edits` 是否接受蒙版。
- 图像编辑请求固定 1024×1024 裁剪块，超大图只回贴裁剪区域，其余像素不变。
- 自然语言定位目前由视觉模型直接给 bbox，未接本地分割模型细化边界。
