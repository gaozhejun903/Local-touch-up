"""图像处理工具：蒙版栅格化、上下文裁剪、颜色匹配、回贴融合、演示修补。

统一使用 PIL RGB（uint8）。所有对外函数只依赖 Pillow / numpy / OpenCV。
"""

from __future__ import annotations

import base64
import functools
import io
from typing import Any, Optional, Sequence

import cv2
import numpy as np
from PIL import Image, ImageCms, ImageDraw, ImageOps

DEFAULT_BBOX = [0.55, 0.52, 0.86, 0.82]
MIN_CROP_SIDE = 64

# EXIF 标签
_EXIF_ORIENTATION = 0x0112
_EXIF_COLOR_SPACE = 0xA001

# 支持嵌入 ICC / EXIF / DPI 的导出格式
_COLOR_FORMATS = {"JPEG", "PNG", "WEBP", "TIFF"}


# ---------------------------------------------------------------------------
# 色彩管理：读取原图色彩配置 -> sRGB 工作空间编辑 -> 导出按原配置输出
# ---------------------------------------------------------------------------

@functools.lru_cache(maxsize=1)
def srgb_icc_bytes() -> bytes:
    """标准 sRGB ICC 配置的字节内容（用于给未标记的原图按 sRGB 输出）。"""
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _srgb_profile():
    return ImageCms.ImageCmsProfile(io.BytesIO(srgb_icc_bytes()))


def _profile_description(icc: bytes) -> str:
    try:
        desc = ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(io.BytesIO(icc)))
        return " ".join(str(desc).split())
    except Exception:  # noqa: BLE001
        return "未知色彩配置"


def _short_profile_name(desc: str) -> str:
    low = desc.lower()
    if "srgb" in low or "iec61966" in low or "iec 61966" in low:
        return "sRGB"
    if "display p3" in low or ("p3" in low and "apple" in low):
        return "Display P3"
    if "adobe rgb" in low or "adobergb" in low:
        return "Adobe RGB"
    if "prophoto" in low:
        return "ProPhoto RGB"
    if "rec. 2020" in low or "rec2020" in low:
        return "Rec. 2020"
    if desc and desc != "未知色彩配置":
        return desc[:40]
    return "未标记"


def _is_srgb_description(desc: str) -> bool:
    low = desc.lower()
    return "srgb" in low or "iec61966-2.1" in low or "iec 61966-2.1" in low


def _prepare_rgb_with_color(im: Image.Image) -> tuple[Image.Image, dict]:
    """先读色彩元数据，再把像素转成 sRGB 工作图（必要时从原 ICC 转到 sRGB）。

    返回 (工作图 RGB, color 信息)。color 里保留原始 ICC / EXIF / DPI，
    导出时按它把 sRGB 结果转回原配置并嵌入同一份 ICC。
    """
    raw_icc = im.info.get("icc_profile") or None
    exif_cs: Optional[int] = None
    exif_bytes: Optional[bytes] = None
    dpi: Optional[tuple[float, float]] = None
    fmt = im.format or ""

    try:
        dpi_v = im.info.get("dpi")
        if dpi_v and len(dpi_v) == 2 and all(float(v) > 0 for v in dpi_v):
            dpi = (float(dpi_v[0]), float(dpi_v[1]))
    except Exception:  # noqa: BLE001
        dpi = None

    try:
        exif_obj = im.getexif()
        if exif_obj:
            exif_cs = exif_obj.get(_EXIF_COLOR_SPACE)
            exif_bytes = im.info.get("exif") or exif_obj.tobytes()
    except Exception:  # noqa: BLE001
        pass

    rgb = ImageOps.exif_transpose(im).convert("RGB")

    converted = False
    note = ""
    if raw_icc:
        desc = _profile_description(raw_icc)
        display = _short_profile_name(desc)
        if not _is_srgb_description(desc):
            try:
                rgb = ImageCms.profileToProfile(
                    rgb,
                    ImageCms.ImageCmsProfile(io.BytesIO(raw_icc)),
                    _srgb_profile(),
                    outputMode="RGB",
                )
                converted = True
            except Exception:  # noqa: BLE001
                converted = False
                note = "原图色彩配置无法转换，按原像素处理"
    elif exif_cs == 1:
        display = "sRGB"
    else:
        display = "sRGB（未标记）"

    export_icc = raw_icc if raw_icc else srgb_icc_bytes()
    color = {
        "icc": raw_icc,
        "has_icc": bool(raw_icc),
        "display_name": display,
        "exif_color_space": exif_cs,
        "dpi": dpi,
        "exif": exif_bytes,
        "working_converted": converted,
        "export_icc": export_icc,
        "export_profile": display if not note else display + "（按值）",
        "source_format": fmt,
        "note": note,
    }
    return rgb, color


def load_image_with_color(path: str) -> tuple[Image.Image, dict]:
    """读取图片文件：先取 ICC/EXIF/DPI 等色彩数据，再转成 sRGB 工作图返回。"""
    with Image.open(path) as im:
        return _prepare_rgb_with_color(im)


def load_rgb(path: str) -> Image.Image:
    """读取图片，按 EXIF 方向转正后转为 RGB（sRGB 工作图）。"""
    img, _color = load_image_with_color(path)
    return img


def image_from_data_url_with_color(data_url: str) -> tuple[Image.Image, dict]:
    """解析 data:image/...;base64,... 形式的 data URL，同时读取其色彩配置。"""
    if not isinstance(data_url, str):
        raise ValueError("图片数据格式不正确")
    text = data_url.strip()
    if text.startswith("data:"):
        marker = text.find("base64,")
        if marker < 0:
            raise ValueError("无法识别的图片数据")
        text = text[marker + len("base64,"):]
    try:
        raw = base64.b64decode(text, validate=False)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("图片数据解码失败") from exc
    try:
        with Image.open(io.BytesIO(raw)) as im:
            return _prepare_rgb_with_color(im)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("图片数据无法识别为有效图像") from exc


def from_data_url(data_url: str) -> Image.Image:
    """解析 data URL 并返回 RGB 工作图（sRGB）。"""
    img, _color = image_from_data_url_with_color(data_url)
    return img


def save_image_with_color(
    img: Image.Image,
    path: str,
    pil_fmt: str,
    quality: Optional[int] = None,
    color: Optional[dict] = None,
) -> None:
    """按原图色彩配置导出：

    - 原图带 ICC：编辑阶段已转到 sRGB 的，导出时转回原 ICC 并嵌入同一份 ICC；
    - 原图不带 ICC：按 sRGB 输出并嵌入标准 sRGB ICC，避免看图软件各自猜测；
    - 同时保留 EXIF（方向归 1、色彩空间置 sRGB 编码）与 DPI（支持的格式）。
    """
    out = img.convert("RGB")
    params: dict = {}
    if pil_fmt in ("JPEG", "WEBP") and quality is not None:
        try:
            q = int(quality)
        except (TypeError, ValueError):
            q = 95
        params["quality"] = max(1, min(100, q))

    if color and pil_fmt in _COLOR_FORMATS:
        icc = color.get("export_icc")
        if icc and color.get("working_converted"):
            try:
                out = ImageCms.profileToProfile(
                    out,
                    _srgb_profile(),
                    ImageCms.ImageCmsProfile(io.BytesIO(icc)),
                    outputMode="RGB",
                )
            except Exception:  # noqa: BLE001
                # 转不回原配置时按 sRGB 输出，避免像素与嵌入的 ICC 不一致造成更明显色差
                icc = srgb_icc_bytes()
        if not icc:
            icc = srgb_icc_bytes()
        params["icc_profile"] = icc

        dpi = color.get("dpi")
        if dpi:
            try:
                params["dpi"] = (int(round(float(dpi[0]))), int(round(float(dpi[1]))))
            except Exception:  # noqa: BLE001
                pass

        exif_bytes = color.get("exif")
        if exif_bytes:
            try:
                exif = Image.Exif()
                exif.load(exif_bytes)
                exif[_EXIF_ORIENTATION] = 1
                exif[_EXIF_COLOR_SPACE] = 1
                params["exif"] = exif.tobytes()
            except Exception:  # noqa: BLE001
                pass

    out.save(path, pil_fmt, **params)


def to_preview_data_url(img: Image.Image, max_side: int = 1600, quality: int = 88) -> str:
    """等比缩放到最长边不超过 max_side，输出 JPEG data URL 供前端预览。"""
    rgb = img.convert("RGB")
    w, h = rgb.size
    longest = max(w, h)
    if longest > max_side and longest > 0:
        scale = max_side / float(longest)
        new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
        rgb = rgb.resize(new_size, Image.LANCZOS)
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=int(quality), optimize=True)
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return "data:image/jpeg;base64," + encoded


# ---------------------------------------------------------------------------
# 蒙版与裁剪框
# ---------------------------------------------------------------------------

def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def normalize_bbox(bbox: Any) -> Optional[list[float]]:
    """校验并规范化归一化 bbox，返回 [x0, y0, x1, y1]；非法返回 None。

    允许 x0>x1 或 y0>y1 时自动交换，结果 clamp 到 [0, 1]。
    """
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None
    try:
        vals = [float(v) for v in bbox]
    except (TypeError, ValueError):
        return None
    if any(v != v for v in vals):  # NaN
        return None
    x0, y0, x1, y1 = vals
    if x0 > x1:
        x0, x1 = x1, x0
    if y0 > y1:
        y0, y1 = y1, y0
    x0, x1 = _clamp01(x0), _clamp01(x1)
    y0, y1 = _clamp01(y0), _clamp01(y1)
    return [x0, y0, x1, y1]


def rasterize_mask(size: tuple[int, int], mask_spec: Optional[dict]) -> np.ndarray:
    """把 mask_spec 栅格化为 bool HxW 蒙版。

    mask_spec:
      - bbox: 归一化 [x0, y0, x1, y1]，先整块填充 True（可缺省）；
      - strokes: [{mode: "add"|"erase", size: float, points: [[x, y], ...]}]，
        size 为画笔直径占图像短边的比例，相邻点连成圆头线段；
        mode == "erase" 涂 False，其余涂 True；
      - feather: 仅记录，不参与栅格化。
    """
    width, height = int(size[0]), int(size[1])
    canvas = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(canvas)
    spec = mask_spec if isinstance(mask_spec, dict) else {}

    bbox = normalize_bbox(spec.get("bbox"))
    if bbox is not None:
        px0 = int(round(bbox[0] * width))
        py0 = int(round(bbox[1] * height))
        px1 = int(round(bbox[2] * width))
        py1 = int(round(bbox[3] * height))
        px0, px1 = max(0, min(width, px0)), max(0, min(width, px1))
        py0, py1 = max(0, min(height, py0)), max(0, min(height, py1))
        if px1 > px0 and py1 > py0:
            draw.rectangle([px0, py0, px1 - 1, py1 - 1], fill=255)

    short_side = float(min(width, height)) or 1.0
    strokes = spec.get("strokes") or []
    if isinstance(strokes, list):
        for stroke in strokes:
            if not isinstance(stroke, dict):
                continue
            mode = stroke.get("mode", "add")
            fill = 0 if mode == "erase" else 255
            try:
                brush = float(stroke.get("size", 0.03))
            except (TypeError, ValueError):
                brush = 0.03
            diameter = max(1.0, brush * short_side)
            radius = diameter / 2.0
            points = stroke.get("points") or []
            pts: list[tuple[float, float]] = []
            for pt in points:
                if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                    continue
                try:
                    px = float(pt[0]) * width
                    py = float(pt[1]) * height
                except (TypeError, ValueError):
                    continue
                if px != px or py != py:
                    continue
                pts.append((px, py))
            if not pts:
                continue
            for cx, cy in pts:
                draw.ellipse(
                    [cx - radius, cy - radius, cx + radius, cy + radius],
                    fill=fill,
                )
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                draw.line([(ax, ay), (bx, by)], fill=fill, width=max(1, int(round(diameter))))
                # 线段两端补圆头
                draw.ellipse([bx - radius, by - radius, bx + radius, by + radius], fill=fill)

    arr = np.asarray(canvas, dtype=np.uint8)
    return arr > 127


def mask_bounds_normalized(mask: np.ndarray) -> Optional[list[float]]:
    """由 bool 蒙版计算归一化外接框 [x0, y0, x1, y1]；全空返回 None。"""
    arr = np.asarray(mask, dtype=bool)
    if arr.ndim != 2 or not arr.any():
        return None
    height, width = arr.shape
    ys, xs = np.where(arr)
    x0 = float(xs.min()) / width
    x1 = float(xs.max() + 1) / width
    y0 = float(ys.min()) / height
    y1 = float(ys.max() + 1) / height
    return [max(0.0, x0), max(0.0, y0), min(1.0, x1), min(1.0, y1)]


def expand_bbox(
    bbox: Sequence[float],
    margin_ratio: float = 0.18,
    min_margin_ratio: float = 0.04,
) -> list[float]:
    """以 bbox 为中心向外扩展，返回归一化 bbox。

    边距 = max(bbox 宽高最大值 * margin_ratio, 归一化参考短边 * min_margin_ratio)。
    归一化坐标下短边取 1.0（即 min_margin_ratio 直接作为归一化边距），
    结果 clamp 到 [0, 1]。
    """
    nb = normalize_bbox(bbox)
    if nb is None:
        nb = list(DEFAULT_BBOX)
    x0, y0, x1, y1 = nb
    margin = max(max(x1 - x0, y1 - y0) * float(margin_ratio), 1.0 * float(min_margin_ratio))
    margin = max(0.0, margin)
    return [
        _clamp01(x0 - margin),
        _clamp01(y0 - margin),
        _clamp01(x1 + margin),
        _clamp01(y1 + margin),
    ]


def square_crop_box(bbox: Sequence[float], W: int, H: int) -> tuple[int, int, int, int]:
    """把归一化 bbox 扩成图像内的正方形像素裁剪框 (x0, y0, x1, y1)。

    以 bbox 中心为基准，边长取 bbox 像素宽高最大值（至少 MIN_CROP_SIDE，且不超过短边）；
    贴边时向内平移补齐，保证 x1-x0 == y1-y0。
    """
    width, height = int(W), int(H)
    if width <= 0 or height <= 0:
        raise ValueError("图像尺寸无效")
    nb = normalize_bbox(bbox)
    if nb is None:
        nb = list(DEFAULT_BBOX)
    x0f, y0f, x1f, y1f = nb
    cx = (x0f + x1f) / 2.0 * width
    cy = (y0f + y1f) / 2.0 * height
    side = max((x1f - x0f) * width, (y1f - y0f) * height)
    side = max(side, float(MIN_CROP_SIDE))
    side = min(side, float(min(width, height)))
    side_i = max(1, int(round(side)))
    side_i = min(side_i, min(width, height))

    left = int(round(cx - side_i / 2.0))
    top = int(round(cy - side_i / 2.0))
    left = max(0, min(width - side_i, left))
    top = max(0, min(height - side_i, top))
    return (left, top, left + side_i, top + side_i)


def make_edit_crop(img: Image.Image, mask: np.ndarray, bbox: Sequence[float]) -> dict:
    """按 square_crop_box 裁出编辑上下文，返回裁剪图、裁剪框、裁剪内蒙版与尺寸。"""
    rgb = img.convert("RGB")
    W, H = rgb.size
    box = square_crop_box(bbox, W, H)
    x0, y0, x1, y1 = box
    crop_pil = rgb.crop(box)
    mask_arr = np.asarray(mask, dtype=bool)
    if mask_arr.shape != (H, W):
        mask_arr = np.zeros((H, W), dtype=bool)
    mask_crop = mask_arr[y0:y1, x0:x1].copy()
    return {
        "crop_pil": crop_pil,
        "crop_box": box,
        "mask_crop": mask_crop,
        "size": (x1 - x0, y1 - y0),
    }


def mask_to_openai_png(mask_crop_bool: np.ndarray, out_size: int = 1024) -> bytes:
    """生成 OpenAI 图像编辑接口要求的 RGBA PNG 蒙版字节。

    编辑区（mask True）alpha=0 全透明、RGB=(0,0,0)；其余 alpha=255、RGB=(255,255,255)。
    使用 NEAREST 缩放到 out_size 正方形。
    """
    arr = np.asarray(mask_crop_bool, dtype=bool)
    if arr.ndim != 2:
        arr = arr.reshape(arr.shape[0], -1)
    h, w = arr.shape
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[..., 0] = 255
    rgba[..., 1] = 255
    rgba[..., 2] = 255
    rgba[..., 3] = 255
    rgba[arr, 0] = 0
    rgba[arr, 1] = 0
    rgba[arr, 2] = 0
    rgba[arr, 3] = 0
    im = Image.fromarray(rgba, mode="RGBA")
    side = int(out_size)
    if im.size != (side, side):
        im = im.resize((side, side), Image.NEAREST)
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=False)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 颜色匹配与回贴
# ---------------------------------------------------------------------------

def _ring_mask(mask_crop_bool: np.ndarray, ratio: float = 0.03) -> np.ndarray:
    """沿蒙版向外扩约 ratio 倍短边得到环带（dilated & ~mask）。"""
    mask = np.asarray(mask_crop_bool, dtype=bool)
    h, w = mask.shape
    radius = max(1, int(round(min(h, w) * ratio)))
    ksize = 2 * radius + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
    dilated = cv2.dilate(mask.astype(np.uint8), kernel, iterations=1) > 0
    return dilated & ~mask


def harmonize_colors(
    gen_crop_rgb: Any,
    orig_crop_rgb: Any,
    mask_crop_bool: np.ndarray,
) -> np.ndarray:
    """对生成图做逐通道均值/标准差匹配，使其与周围环形区域一致。

    返回形状与生成图相同的 float64 数组（0..255，未取整）。
    若环形区域为空，退回蒙版外全部像素；仍为空则原样返回 float 数组。
    """
    gen = np.asarray(gen_crop_rgb, dtype=np.float64)
    orig = np.asarray(orig_crop_rgb, dtype=np.float64)
    if gen.ndim == 2:
        gen = np.stack([gen] * 3, axis=-1)
    if orig.ndim == 2:
        orig = np.stack([orig] * 3, axis=-1)
    mask = np.asarray(mask_crop_bool, dtype=bool)
    if mask.shape != gen.shape[:2]:
        return np.clip(gen, 0.0, 255.0)
    if mask.all():
        return np.clip(gen, 0.0, 255.0)

    ring = _ring_mask(mask, 0.03)
    if not ring.any():
        ring = ~mask
    if not ring.any():
        return np.clip(gen, 0.0, 255.0)

    gen_px = gen[ring]
    orig_px = orig[ring]
    gen_mean = gen_px.mean(axis=0)
    gen_std = gen_px.std(axis=0)
    orig_mean = orig_px.mean(axis=0)
    orig_std = orig_px.std(axis=0)

    scale = np.ones(3, dtype=np.float64)
    valid = gen_std > 1e-3
    scale[valid] = orig_std[valid] / gen_std[valid]
    # 防止极端比例放大噪声
    scale = np.clip(scale, 0.25, 4.0)

    adjusted = (gen - gen_mean) * scale + orig_mean
    return np.clip(adjusted, 0.0, 255.0)


def blend_back(
    orig_img: Image.Image,
    gen_sq_img: Image.Image,
    crop_box: tuple[int, int, int, int],
    mask_full_bool: np.ndarray,
    feather: float,
    color_match: bool = True,
    poisson: bool = False,
) -> Image.Image:
    """把生成的方形裁剪结果回贴到原图。

    - poisson=True：使用 cv2.seamlessClone(NORMAL_CLONE) 融合（忽略 feather/color_match）；
    - 否则：可选颜色匹配（harmonize_colors）+ 高斯羽化 alpha，
      alpha 乘回硬蒙版，保证蒙版外像素与原图逐位相等。
    """
    rgb = orig_img.convert("RGB")
    W, H = rgb.size
    orig_arr = np.asarray(rgb, dtype=np.uint8)
    out_arr = orig_arr.copy()
    x0, y0, x1, y1 = [int(v) for v in crop_box]
    x0 = max(0, min(W, x0))
    x1 = max(x0, min(W, x1))
    y0 = max(0, min(H, y0))
    y1 = max(y0, min(H, y1))
    side_w, side_h = x1 - x0, y1 - y0
    if side_w <= 0 or side_h <= 0:
        return rgb.copy()

    mask_full = np.asarray(mask_full_bool, dtype=bool)
    if mask_full.shape != (H, W):
        return rgb.copy()
    mask_crop = mask_full[y0:y1, x0:x1]
    if not mask_crop.any():
        return rgb.copy()

    orig_crop = orig_arr[y0:y1, x0:x1]
    gen = gen_sq_img.convert("RGB")
    if gen.size != (side_w, side_h):
        gen = gen.resize((side_w, side_h), Image.LANCZOS)
    gen_np = np.asarray(gen, dtype=np.uint8)

    if poisson:
        dst_bgr = cv2.cvtColor(orig_crop, cv2.COLOR_RGB2BGR).copy()
        src_bgr = cv2.cvtColor(gen_np, cv2.COLOR_RGB2BGR)
        mask_u8 = (mask_crop.astype(np.uint8)) * 255
        ys, xs = np.where(mask_crop)
        mcx = int((xs.min() + xs.max()) // 2)
        mcy = int((ys.min() + ys.max()) // 2)
        # 让蒙版外接框中心对齐到该位置，避免蒙版偏在角落时被裁切
        bx0, bx1 = int(xs.min()), int(xs.max()) + 1
        by0, by1 = int(ys.min()), int(ys.max()) + 1
        half_w = max(1, (bx1 - bx0 + 1) // 2)
        half_h = max(1, (by1 - by0 + 1) // 2)
        mcx = max(half_w, min(side_w - half_w, mcx))
        mcy = max(half_h, min(side_h - half_h, mcy))
        try:
            blended = cv2.seamlessClone(src_bgr, dst_bgr, mask_u8, (mcx, mcy), cv2.NORMAL_CLONE)
            blended_rgb = cv2.cvtColor(blended, cv2.COLOR_BGR2RGB)
        except cv2.error:
            # 极端情况（蒙版贴边）下退回羽化融合
            blended_rgb = None
        if blended_rgb is not None:
            result_crop = orig_crop.copy()
            result_crop[mask_crop] = blended_rgb[mask_crop]
            out_arr[y0:y1, x0:x1] = result_crop
            return Image.fromarray(out_arr, mode="RGB")
        # fallthrough 到羽化路径

    orig_float = orig_crop.astype(np.float64)
    gen_float = gen_np.astype(np.float64)
    if color_match:
        gen_float = harmonize_colors(gen_float, orig_float, mask_crop)
    sigma = max(1.0, float(feather) * float(min(W, H)))
    mask_f = mask_crop.astype(np.float64)
    blurred = cv2.GaussianBlur(mask_f, (0, 0), sigmaX=sigma, sigmaY=sigma, borderType=cv2.BORDER_REFLECT)
    alpha = blurred * mask_f  # 乘回硬蒙版：蒙版外 alpha 恒为 0
    alpha3 = alpha[..., None]
    blended = orig_float * (1.0 - alpha3) + gen_float * alpha3
    result_crop = np.clip(np.rint(blended), 0, 255).astype(np.uint8)
    out_arr[y0:y1, x0:x1] = result_crop
    return Image.fromarray(out_arr, mode="RGB")


def demo_inpaint_crop(crop_pil: Image.Image, mask_crop_bool: np.ndarray) -> Image.Image:
    """演示模式：在裁剪块上用 OpenCV inpaint(TELEA, 半径 5) 修补蒙版区，返回同尺寸 RGB 图。"""
    rgb = crop_pil.convert("RGB")
    arr = np.asarray(rgb, dtype=np.uint8)
    mask = np.asarray(mask_crop_bool, dtype=bool)
    if mask.shape != arr.shape[:2]:
        return rgb.copy()
    if not mask.any():
        return rgb.copy()
    bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    mask_u8 = (mask.astype(np.uint8)) * 255
    repaired = cv2.inpaint(bgr, mask_u8, 5, cv2.INPAINT_TELEA)
    out = cv2.cvtColor(repaired, cv2.COLOR_BGR2RGB)
    return Image.fromarray(out, mode="RGB")
