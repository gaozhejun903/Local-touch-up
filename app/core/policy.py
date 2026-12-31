"""AI 局部再生成及原图保护要求：代码侧单一事实来源。

规范原文见 docs/ai_local_regeneration_protection.md，编号与本模块 RULES 一一对应。
本项目中每一次 AI 调用（问题分析、局部重绘）都必须带上本模块给出的约束句，
合成与导出必须执行本模块定义的零差异门禁。
"""

from __future__ import annotations

POLICY_VERSION = "1.0"
POLICY_DOC = "docs/ai_local_regeneration_protection.md"
POLICY_TITLE = "AI 局部再生成及原图保护要求"

# 20 条规范原文，不得删改；索引 0 对应第 1 条。
RULES: tuple[str, ...] = (
    "必须使用原始分辨率照片作为最终合成底图，禁止使用缩略图、聊天预览图、截图或者经过二次压缩的图片代替原图。",
    "原始文件必须保留，禁止覆盖。",
    "根据指定目标的实际轮廓建立精确蒙版，禁止擅自扩大最终修改范围。",
    "允许扩大 AI 参考区域，帮助模型理解环境、材质、透视和光照关系，但参考区域不代表允许修改的区域。",
    "AI 生成结果仅作为局部修补素材，禁止直接使用 AI 重新生成的整张图片作为最终成品。",
    "使用 Adobe Photoshop 完成局部素材的几何对齐、颜色匹配、蒙版处理与合成。",
    "AI 生成区域需要匹配原图的曝光、色温、光照、阴影、反射、纹理、噪点、锐度、景深和镜头特征。",
    "禁止擅自修改其他建筑、文字、人物、天空、道路、树木、灯光及其他无关内容。",
    "禁止对原始照片进行全局调色、降噪、锐化、曝光调整、透视矫正、裁剪、缩放、AI 扩图或者超分辨率处理。",
    "蒙版羽化只能在允许修改的区域内部进行，禁止向受保护区域溢出。",
    "检查是否存在白边、黑边、紫边、蓝边、颜色溢出、重影、锯齿、纹理断裂及几何错位。",
    "如果消除外围反光、阴影或者颜色残留需要扩大修改区域，必须先说明情况，禁止直接修改指定范围之外的内容。",
    "保留原始照片分辨率、宽高比、位深、方向、ICC 色彩配置及适用的元数据。禁止未经授权转换原始色彩空间。",
    "原图为 Display P3 等广色域照片时，必须保留原始 ICC 配置；原图存在 HDR 信息时，需要单独检查其兼容性。",
    "最终合成时，指定区域之外的每一个像素必须直接取自原图。",
    "使用无损格式输出母版，禁止通过普通 JPG 二次压缩作为像素级无损成品。",
    "导出后必须重新读取最终文件，使用统一的解码方式，与原始照片进行逐像素比较。",
    "选区外差异像素数量必须为 0，各颜色通道最大绝对差值必须为 0，不得额外排除未经授权的边缘缓冲区域。",
    "同时验证原始 ICC 色彩配置，避免出现像素数值一致但显示颜色发生改变的问题。",
    "最终提供完整成品、局部修复预览、实际修改范围及像素差异检测结果，明确列出所有未能保留的信息。"
    "任何指标未通过时，继续处理或如实说明，禁止直接宣称完全无损。",
)

# 第 7、8、9 条等对图像编辑模型的硬性约束；附加到每一次 /images/edits 的 prompt 末尾。
EDIT_PROMPT_CONSTRAINTS_EN = (
    "Constraints (must follow): only the masked region may be modified; the returned image is a "
    "local patch source only, never a finished whole image. Keep the framing, crop, resolution and "
    "perspective unchanged and every pixel outside the mask identical to the input. Match the "
    "original exposure, color temperature, lighting direction, shadows, reflections, texture, "
    "noise/grain, sharpness, depth of field and lens characteristics. Do not apply global color "
    "grading, denoising, sharpening, exposure changes, perspective correction, cropping, scaling, "
    "outpainting or upscaling. Do not alter or add buildings, text, people, sky, roads, trees, "
    "lights, watermarks or any other unrelated content."
)

# 第 3、4、5、12 条对分析模型的约束；附加到 /chat/completions 的 system 提示末尾。
ANALYZE_PROMPT_CONSTRAINTS_ZH = (
    "约束：你只负责定位与描述，不负责重绘整张图。bbox 必须贴合用户指定目标的实际轮廓，"
    "不得擅自扩大修改范围；参考区域可以大于 bbox 用于理解环境、材质、透视与光照，"
    "但真正允许修改的只有蒙版区域。若消除外围反光、阴影或颜色残留需要超出用户给定范围，"
    "必须在 interpretation 中说明，不得直接扩大 bbox。repair_instruction 必须写明：只改蒙版内、"
    "匹配原图曝光/色温/光照/阴影/反射/纹理/噪点/锐度/景深/镜头特征、禁止全局调整与无关内容改动。"
)

# 无损母版格式（第 16 条）
LOSSLESS_FORMATS = ("PNG", "TIFF", "BMP")


def rule(number: int) -> str:
    """取第 number 条（1 起）规范原文。"""
    if not 1 <= int(number) <= len(RULES):
        raise IndexError(f"规范条号超出范围：{number}")
    return RULES[int(number) - 1]


def policy_text() -> str:
    """返回带编号的完整规范原文（供提示词、报告与界面引用）。"""
    lines = [f"{POLICY_TITLE}（v{POLICY_VERSION}，{POLICY_DOC}）", ""]
    lines.extend(f"{i}. {text}" for i, text in enumerate(RULES, 1))
    return "\n".join(lines)


def with_edit_constraints(prompt: str) -> str:
    """给重绘指令追加规范约束句；已包含时不重复追加。"""
    base = (prompt or "").strip()
    if EDIT_PROMPT_CONSTRAINTS_EN in base:
        return base
    return f"{base}\n{EDIT_PROMPT_CONSTRAINTS_EN}".strip()


def with_analyze_constraints(system_prompt: str) -> str:
    """给分析 system 提示追加规范约束句；已包含时不重复追加。"""
    base = (system_prompt or "").strip()
    if ANALYZE_PROMPT_CONSTRAINTS_ZH in base:
        return base
    return f"{base}\n{ANALYZE_PROMPT_CONSTRAINTS_ZH}".strip()
