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
    compact = low.replace(" ", "").replace("_", "").replace("-", "")
    if "srgb" in low or "iec61966" in compact:
        return "sRGB"
    if "displayp3" in compact or ("p3" in compact and "apple" in compact):
        return "Display P3"
    if "adobergb" in compact or "adobe rgb" in low:
        return "Adobe RGB"
    if "prophoto" in compact:
        return "ProPhoto RGB"
    if "rec.2020" in compact or "rec2020" in compact:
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
        exif_obj = None

    # 原图保护（规范第 1、13、15 条）：在转正/转色之前保留原生 8 位 RGB 像素，
    # 仅当通道模式为 RGB 且无需按 EXIF 方向旋转时可用；其余情况记录原因、如实上报。
    exif_orientation: Optional[int] = None
    try:
        exif_orientation = im.getexif().get(_EXIF_ORIENTATION)
    except Exception:  # noqa: BLE001
        exif_orientation = None
    raw_array: Optional[np.ndarray] = None
    raw_note = ""
    if im.mode != "RGB":
        raw_note = f"源图通道模式为 {im.mode}，仅 8 位 RGB 支持逐像素保留原生像素"
    elif exif_orientation not in (None, 1):
        raw_note = f"源图带 EXIF 方向 {exif_orientation}，读入时已按方向转正，像素布局与原文件不同"
    else:
        try:
            raw_array = np.array(im, dtype=np.uint8, copy=True)
        except Exception:  # noqa: BLE001
            raw_array = None
            raw_note = "源图像素无法按 8 位 RGB 读取"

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
        # 原图保护相关：原生像素数组（桥接层取出后会从 color 中移除）、是否可逐像素保留、原因
        "exif_orientation": exif_orientation,
        "raw_exact": raw_array is not None,
        "raw_note": raw_note,
        "_raw_pixels": raw_array,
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
                cs = 1 if _is_srgb_description(_profile_description(icc)) else 65535
                exif[_EXIF_COLOR_SPACE] = cs
                if 34665 in exif:
                    sub = exif.get_ifd(34665)
                    sub[_EXIF_COLOR_SPACE] = cs
                    exif[34665] = sub
                params["exif"] = exif.tobytes()
            except Exception:  # noqa: BLE001
                pass

    out.save(path, pil_fmt, **params)


def srgb_to_profile(img: Image.Image, icc_bytes: bytes) -> Image.Image:
    """把 sRGB 工作图转换为原图 ICC 色彩空间（只用于蒙版内的生成像素，规范第 13、14 条）。"""
    if not icc_bytes:
        return img.convert("RGB")
    dst = ImageCms.ImageCmsProfile(io.BytesIO(icc_bytes))
    return ImageCms.profileToProfile(img.convert("RGB"), _srgb_profile(), dst, outputMode="RGB")


def diff_report(orig_rgb: Any, out_rgb: Any, mask_bool: np.ndarray) -> dict:
    """逐像素比对原图与成品（规范第 17、18 条）。

    蒙版内为授权修改区，蒙版外全部是受保护区，不排除任何边缘缓冲：
    outside_changed_pixels == 0 且 outside_max_abs_diff == 0 才算通过。
    返回 {same_shape, total_pixels, outside_pixels, outside_changed_pixels,
    outside_max_abs_diff, inside_changed_pixels, inside_max_abs_diff, passed}。
    """
    a = np.asarray(orig_rgb, dtype=np.uint8)
    b = np.asarray(out_rgb, dtype=np.uint8)
    if a.ndim == 2:
        a = np.stack([a] * 3, axis=-1)
    if b.ndim == 2:
        b = np.stack([b] * 3, axis=-1)
    mask = np.asarray(mask_bool, dtype=bool)
    report: dict[str, Any] = {
        "same_shape": bool(a.shape == b.shape),
        "total_pixels": int(a.shape[0] * a.shape[1]) if a.ndim == 3 else 0,
        "outside_pixels": None,
        "outside_changed_pixels": None,
        "outside_max_abs_diff": None,
        "inside_changed_pixels": None,
        "inside_max_abs_diff": None,
        "passed": False,
    }
    if not report["same_shape"] or a.ndim != 3 or mask.shape != a.shape[:2]:
        return report
    diff = np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=2)
    outside = ~mask
    report["outside_pixels"] = int(np.count_nonzero(outside))
    report["outside_changed_pixels"] = int(np.count_nonzero(diff[outside]))
    report["outside_max_abs_diff"] = int(diff[outside].max()) if outside.any() else 0
    report["inside_changed_pixels"] = int(np.count_nonzero(diff[mask]))
    report["inside_max_abs_diff"] = int(diff[mask].max()) if mask.any() else 0
    report["passed"] = (
        report["outside_changed_pixels"] == 0 and report["outside_max_abs_diff"] == 0
    )
    return report


def read_file_pixels(path: str) -> tuple[np.ndarray, Optional[bytes], tuple[int, int], str]:
    """以统一解码方式重新读取磁盘文件（规范第 17 条）。

    返回 (8 位 RGB 数组 HxWx3, 内嵌 ICC 字节或 None, (宽, 高), 文件原始模式)。
    只解码、不做任何颜色转换或缩放。
    """
    with Image.open(path) as im:
        im.load()
        mode = im.mode
        icc = im.info.get("icc_profile") or None
        size = im.size
        if mode == "RGB":
            arr = np.array(im, dtype=np.uint8, copy=True)
        elif mode in ("L", "P", "RGBA"):
            arr = np.array(im.convert("RGB"), dtype=np.uint8, copy=True)
        else:
            raise ValueError(f"无法按统一的 8 位 RGB 解码方式读取文件（模式 {mode}）")
    return arr, icc, size, mode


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
    from . import guard
    if spec.get("mask_png"):
        data = spec["mask_png"]
        if guard.sha(data) != spec.get("mask_sha256"):
            raise ValueError("冻结蒙版校验失败")
        return guard.read_mask(data, size)
    if spec.get("binary"):
        raw = base64.b64decode(spec["binary"].split(",")[-1], validate=True)
        canvas = Image.fromarray(guard.read_mask(raw, size).astype(np.uint8)*255)
        draw = ImageDraw.Draw(canvas)
    if spec.get("polygon"):
        canvas = Image.fromarray(guard.polygon(size, spec["polygon"]).astype(np.uint8)*255)
        draw = ImageDraw.Draw(canvas)

    bbox = normalize_bbox(spec.get("bbox"))
    if bbox is not None and not (spec.get("polygon") or spec.get("binary")):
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
    mask = arr > 127
    if spec.get("limit") is not None:
        limit = normalize_bbox(spec["limit"])
        if not limit:
            raise ValueError("无效的授权框")
        mask &= rasterize_mask(size, {"bbox": limit})
    if spec.get("protect"):
        mask &= ~rasterize_mask(size, spec["protect"])
    return mask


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


def compute_patch(
    orig_img: Image.Image,
    gen_sq_img: Image.Image,
    crop_box: tuple[int, int, int, int],
    mask_full_bool: np.ndarray,
    feather: float,
    color_match: bool = True,
    poisson: bool = False,
) -> dict:
    """计算局部补丁：返回 bbox / rgb(float32 0-255) / alpha(float32 0-1)。

    数学结果与原 blend_back 的内部计算一致：
    - poisson=True：使用 cv2.seamlessClone(NORMAL_CLONE) 融合（忽略 feather/color_match），
      蒙版内 alpha=1 且 rgb 取融合结果，蒙版外 alpha=0；
    - 否则：可选颜色匹配（harmonize_colors）+ 高斯羽化 alpha，
      alpha 乘回硬蒙版，保证蒙版外 alpha 恒为 0。
    """
    rgb = orig_img.convert("RGB")
    W, H = rgb.size
    orig_arr = np.asarray(rgb, dtype=np.uint8)
    x0, y0, x1, y1 = [int(v) for v in crop_box]
    x0 = max(0, min(W, x0))
    x1 = max(x0, min(W, x1))
    y0 = max(0, min(H, y0))
    y1 = max(y0, min(H, y1))
    side_w, side_h = x1 - x0, y1 - y0
    bbox = (x0, y0, x1, y1)
    if side_w <= 0 or side_h <= 0:
        return {
            "bbox": bbox,
            "rgb": np.zeros((0, 0, 3), dtype=np.float32),
            "alpha": np.zeros((0, 0), dtype=np.float32),
        }

    mask_full = np.asarray(mask_full_bool, dtype=bool)
    if mask_full.shape != (H, W):
        return {
            "bbox": bbox,
            "rgb": np.zeros((0, 0, 3), dtype=np.float32),
            "alpha": np.zeros((0, 0), dtype=np.float32),
        }
    mask_crop = mask_full[y0:y1, x0:x1]
    if not mask_crop.any():
        return {
            "bbox": bbox,
            "rgb": np.zeros((side_h, side_w, 3), dtype=np.float32),
            "alpha": np.zeros((side_h, side_w), dtype=np.float32),
        }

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
            rgb_patch = orig_crop.astype(np.float64).copy()
            rgb_patch[mask_crop] = blended_rgb[mask_crop]
            alpha_patch = mask_crop.astype(np.float64)
            return {
                "bbox": bbox,
                "rgb": rgb_patch.astype(np.float32),
                "alpha": alpha_patch.astype(np.float32),
            }
        # fallthrough 到羽化路径

    orig_float = orig_crop.astype(np.float64)
    gen_float = gen_np.astype(np.float64)
    if color_match:
        gen_float = harmonize_colors(gen_float, orig_float, mask_crop)
    if feather == 0:
        return dict(bbox=bbox, rgb=gen_float.astype(np.float32), alpha=mask_crop.astype(np.float32))
    sigma = max(1.0, float(feather) * float(min(W, H)))
    mask_f = mask_crop.astype(np.float64)
    blurred = cv2.GaussianBlur(mask_f, (0, 0), sigmaX=sigma, sigmaY=sigma, borderType=cv2.BORDER_REFLECT)
    alpha = blurred * mask_f  # 乘回硬蒙版：蒙版外 alpha 恒为 0
    return {
        "bbox": bbox,
        "rgb": gen_float.astype(np.float32),
        "alpha": alpha.astype(np.float32),
    }


def composite_edits(root_img: Image.Image, edits: Sequence[dict]) -> Image.Image:
    """按给定顺序把补丁层叠到原图上：base*(1-a)+rgb*a，最后取整为 uint8。"""
    root = root_img.convert("RGB")
    base = np.asarray(root, dtype=np.float64).copy()
    height, width = base.shape[:2]
    for edit in edits or []:
        if not isinstance(edit, dict):
            continue
        try:
            x0, y0, x1, y1 = [int(v) for v in edit["bbox"]]
        except (KeyError, TypeError, ValueError):
            continue
        x0 = max(0, min(width, x0))
        x1 = max(x0, min(width, x1))
        y0 = max(0, min(height, y0))
        y1 = max(y0, min(height, y1))
        if x1 <= x0 or y1 <= y0:
            continue
        rgb_patch = np.asarray(edit["rgb"], dtype=np.float64)
        alpha_patch = np.asarray(edit["alpha"], dtype=np.float64)
        if alpha_patch.ndim == 2:
            alpha_patch = alpha_patch[..., None]
        if rgb_patch.shape[:2] != (y1 - y0, x1 - x0) or alpha_patch.shape[:2] != (y1 - y0, x1 - x0):
            continue
        region = base[y0:y1, x0:x1]
        base[y0:y1, x0:x1] = region * (1.0 - alpha_patch) + rgb_patch * alpha_patch
    out = np.clip(np.rint(base), 0, 255).astype(np.uint8)
    return Image.fromarray(out, mode="RGB")


def blend_back(
    orig_img: Image.Image,
    gen_sq_img: Image.Image,
    crop_box: tuple[int, int, int, int],
    mask_full_bool: np.ndarray,
    feather: float,
    color_match: bool = True,
    poisson: bool = False,
) -> Image.Image:
    """把生成的方形裁剪结果回贴到原图（基于 compute_patch + composite_edits）。"""
    rgb = orig_img.convert("RGB")
    patch = compute_patch(
        rgb,
        gen_sq_img,
        crop_box,
        mask_full_bool,
        feather,
        color_match=color_match,
        poisson=poisson,
    )
    x0, y0, x1, y1 = patch["bbox"]
    alpha = patch["alpha"]
    if x1 <= x0 or y1 <= y0 or alpha.size == 0:
        return rgb.copy()
    return composite_edits(rgb, [patch])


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


# ---------------------------------------------------------------------------
# 原分辨率分块规划与拼接
# ---------------------------------------------------------------------------

DEFAULT_TILE_MAX_SIDE = 1024
DEFAULT_TILE_MAX_COUNT = 4
_TILE_GRID = 2
_TILE_OVERLAP_RATIO = 0.12


def _split_spans(total: int, parts: int) -> list[tuple[int, int]]:
    edges = [int(round(i * total / float(parts))) for i in range(parts + 1)]
    edges[0] = 0
    edges[-1] = total
    return [(edges[i], edges[i + 1]) for i in range(parts)]


def plan_edit_tiles(
    crop_side: int,
    mask_crop: np.ndarray,
    max_side: int = DEFAULT_TILE_MAX_SIDE,
    max_tiles: int = DEFAULT_TILE_MAX_COUNT,
) -> list[dict]:
    """规划编辑分块。

    - S <= max_side * 1.2：返回 1 块（core = window = 整张裁剪，needs_edit = mask.any()）。
    - 否则按 K×K 网格（K=2，K² <= max_tiles）划分：cores 互不重叠且并集覆盖整张裁剪；
      window 为 core 向外扩约 12% 得到的正方形（贴边向内收缩，始终包含 core 且不出裁剪）；
      needs_edit 仅在 mask ∩ core 非空时为 True。
    返回 list[dict]，每项含 index/row/col/core/window/overlap/needs_edit，坐标均为 (x0,y0,x1,y1)。
    """
    side = int(crop_side)
    if side <= 0:
        raise ValueError("裁剪边长无效")
    mask = np.asarray(mask_crop, dtype=bool)
    if mask.shape != (side, side):
        raise ValueError("蒙版尺寸与裁剪边长不一致")
    max_side = max(1, int(max_side))
    max_tiles = max(1, int(max_tiles))

    def _single() -> list[dict]:
        core = (0, 0, side, side)
        return [{
            "index": 0,
            "row": 0,
            "col": 0,
            "core": core,
            "window": core,
            "overlap": 0,
            "needs_edit": bool(mask.any()),
        }]

    if side <= max_side * 1.2 or max_tiles < 4:
        return _single()
    grid = _TILE_GRID
    if grid * grid > max_tiles:
        grid = int(max_tiles ** 0.5)
    if grid <= 1:
        return _single()

    xs = _split_spans(side, grid)
    ys = _split_spans(side, grid)
    tiles: list[dict] = []
    index = 0
    for row, (y0, y1) in enumerate(ys):
        for col, (x0, x1) in enumerate(xs):
            core = (x0, y0, x1, y1)
            cw, ch = x1 - x0, y1 - y0
            cell = max(cw, ch)
            overlap = max(1, int(round(cell * _TILE_OVERLAP_RATIO)))
            win_side = min(side, cell + 2 * overlap)
            cx = (x0 + x1) // 2
            cy = (y0 + y1) // 2
            wx0 = max(0, min(side - win_side, cx - win_side // 2))
            wy0 = max(0, min(side - win_side, cy - win_side // 2))
            window = (wx0, wy0, wx0 + win_side, wy0 + win_side)
            tiles.append({
                "index": index,
                "row": row,
                "col": col,
                "core": core,
                "window": window,
                "overlap": overlap,
                "needs_edit": bool(mask[y0:y1, x0:x1].any()),
            })
            index += 1
    return tiles


def _tile_result_lookup(tile: dict, position: int, results: Any) -> Optional[Image.Image]:
    if results is None:
        return None
    if isinstance(results, dict):
        if tile.get("index") in results:
            return results[tile["index"]]
        core = tuple(tile.get("core", ()))
        if core in results:
            return results[core]
        return None
    seq = list(results)
    if 0 <= position < len(seq):
        return seq[position]
    return None


def _core_side_relation(core_a: Sequence[int], core_b: Sequence[int]) -> Optional[str]:
    """返回 b 相对 a 的位置：left/right/top/bottom 或四角相邻，否则 None。"""
    ax0, ay0, ax1, ay1 = [int(v) for v in core_a]
    bx0, by0, bx1, by1 = [int(v) for v in core_b]
    y_overlap = min(ay1, by1) > max(ay0, by0)
    x_overlap = min(ax1, bx1) > max(ax0, bx0)
    if y_overlap:
        if bx1 == ax0:
            return "left"
        if bx0 == ax1:
            return "right"
    if x_overlap:
        if by1 == ay0:
            return "top"
        if by0 == ay1:
            return "bottom"
    if bx1 == ax0 and by1 == ay0:
        return "top_left"
    if bx1 == ax0 and by0 == ay1:
        return "bottom_left"
    if bx0 == ax1 and by1 == ay0:
        return "top_right"
    if bx0 == ax1 and by0 == ay1:
        return "bottom_right"
    return None


def _sample_window_field(
    field: dict,
    gx0: int,
    gy0: int,
    cw: int,
    ch: int,
) -> tuple[np.ndarray, np.ndarray]:
    """把 field 的 window 生成场对齐到全局矩形 [gx0,gx0+cw)×[gy0,gy0+ch)，返回 (值, 覆盖掩码)。"""
    wx0, wy0, wx1, wy1 = field["window"]
    vals = np.zeros((ch, cw, 3), dtype=np.float64)
    cov = np.zeros((ch, cw), dtype=bool)
    ix0, ix1 = max(gx0, wx0), min(gx0 + cw, wx1)
    iy0, iy1 = max(gy0, wy0), min(gy0 + ch, wy1)
    if ix0 < ix1 and iy0 < iy1:
        vals[iy0 - gy0:iy1 - gy0, ix0 - gx0:ix1 - gx0] = field["adjusted"][
            iy0 - wy0:iy1 - wy0, ix0 - wx0:ix1 - wx0
        ]
        cov[iy0 - gy0:iy1 - gy0, ix0 - gx0:ix1 - gx0] = True
    return vals, cov


def compose_generated_crop(
    crop_pil: Image.Image,
    mask_crop_bool: np.ndarray,
    tiles: Sequence[dict],
    results: Any,
) -> Image.Image:
    """把各 tile 的生成结果拼回 crop 尺寸的 RGB 图。

    以原 crop 为底：仅处理 results 中提供的 tile（未生成区域保持原像素）。
    每个已生成 tile：结果缩放到 window 尺寸 → 以 window 内蒙版外的原始像素为环带
    局部对齐颜色，得到该块在 window 坐标系下的生成场，再只写入自己的 core（cores 互不重叠，
    逐像素结果与处理顺序无关、可重复）。

    接缝采用「对称邻块过渡」：core 边界带宽度 `feather_w = overlap // 2`，沿某条公共边
    本块权重从 core 边界处的 0.5 线性升到内退 feather_w 处的 1.0（对应邻块 weight 从 0.5
    降到 0）。若共边/对角相邻 core 也已生成、且该像素落在邻块 window 内，则按上述权重对
    邻块 window 坐标下的生成场做可分离（x/y 乘积）对称混合：公共边两侧权重 0.5/0.5 对齐，
    四块交角处四块各 0.25，与处理顺序无关；边界带内蒙版像素同样只由生成内容混合，不混入原图。
    若相邻 core 未生成（或不存在，如 crop 外边界）：非蒙版像素按权重向原图过渡；蒙版像素
    强制取本块生成值（权重 1.0），绝不把未修复的原图像素混进蒙版。
    results 可为 {tile.index: PIL.Image} 或与 tiles 等长的序列（None 表示该块未生成）。
    """
    rgb = crop_pil.convert("RGB")
    W, H = rgb.size
    orig = np.asarray(rgb, dtype=np.float64)
    out = orig.copy()
    mask = np.asarray(mask_crop_bool, dtype=bool)
    if mask.shape != (H, W):
        mask = np.zeros((H, W), dtype=bool)

    fields: list[dict] = []
    for pos, tile in enumerate(tiles):
        res = _tile_result_lookup(tile, pos, results)
        if res is None:
            continue
        wx0, wy0, wx1, wy1 = [int(v) for v in tile["window"]]
        wx0 = max(0, min(W, wx0))
        wx1 = max(wx0, min(W, wx1))
        wy0 = max(0, min(H, wy0))
        wy1 = max(wy0, min(H, wy1))
        ww, wh = wx1 - wx0, wy1 - wy0
        if ww <= 0 or wh <= 0:
            continue
        gen = res.convert("RGB")
        if gen.size != (ww, wh):
            gen = gen.resize((ww, wh), Image.LANCZOS)
        gen_np = np.asarray(gen, dtype=np.float64)
        orig_win = orig[wy0:wy1, wx0:wx1]
        mask_win = mask[wy0:wy1, wx0:wx1]
        adjusted = harmonize_colors(gen_np, orig_win, mask_win)
        fields.append({
            "tile": tile,
            "window": (wx0, wy0, wx1, wy1),
            "adjusted": adjusted,
        })
    field_by_core = {tuple(f["tile"]["core"]): f for f in fields}
    diag_sides = {
        "top_left": ("left", "top"),
        "top_right": ("right", "top"),
        "bottom_left": ("left", "bottom"),
        "bottom_right": ("right", "bottom"),
    }

    for field in fields:
        tile = field["tile"]
        wx0, wy0, wx1, wy1 = field["window"]
        adjusted = field["adjusted"]
        cx0, cy0, cx1, cy1 = [int(v) for v in tile["core"]]
        lx0 = max(0, min(wx1 - wx0, cx0 - wx0))
        ly0 = max(0, min(wy1 - wy0, cy0 - wy0))
        lx1 = max(lx0, min(wx1 - wx0, cx1 - wx0))
        ly1 = max(ly0, min(wy1 - wy0, cy1 - wy0))
        cw, ch = lx1 - lx0, ly1 - ly0
        if cw <= 0 or ch <= 0:
            continue
        gx0, gy0 = wx0 + lx0, wy0 + ly0
        tile_core = adjusted[ly0:ly0 + ch, lx0:lx0 + cw]
        orig_core = orig[gy0:gy0 + ch, gx0:gx0 + cw]
        core_mask = mask[gy0:gy0 + ch, gx0:gx0 + cw]

        neighbors: dict[str, dict] = {}
        for other_tile in tiles:
            if other_tile is tile:
                continue
            rel = _core_side_relation(tile["core"], other_tile["core"])
            if rel is not None:
                neighbors[rel] = other_tile

        feather_w = max(1, int(tile.get("overlap", 0)) // 2)
        xx = np.broadcast_to(np.arange(cw, dtype=np.float64)[None, :], (ch, cw))
        yy = np.broadcast_to(np.arange(ch, dtype=np.float64)[:, None], (ch, cw))
        d_to = {
            "left": xx,
            "right": (cw - 1) - xx,
            "top": yy,
            "bottom": (ch - 1) - yy,
        }
        needed_sides = {s for s in d_to if s in neighbors}
        for rel in neighbors:
            if rel in diag_sides:
                needed_sides.update(diag_sides[rel])
        base_w = {s: np.zeros((ch, cw), dtype=np.float64) for s in d_to}
        for s in needed_sides:
            base_w[s] = 0.5 * np.clip(1.0 - d_to[s] / float(feather_w), 0.0, 1.0)

        own_x = np.clip(1.0 - base_w["left"] - base_w["right"], 0.0, 1.0)
        own_y = np.clip(1.0 - base_w["top"] - base_w["bottom"], 0.0, 1.0)
        own_w = own_x * own_y
        val_sum = tile_core * own_w[..., None]
        w_sum = own_w.copy()
        orig_w = np.zeros((ch, cw), dtype=np.float64)

        for side, axis_own in (("left", own_y), ("right", own_y),
                               ("top", own_x), ("bottom", own_x)):
            other_tile = neighbors.get(side)
            if other_tile is None:
                continue
            w_side = base_w[side] * axis_own
            other_field = field_by_core.get(tuple(other_tile["core"]))
            if other_field is not None:
                vals, cov = _sample_window_field(other_field, gx0, gy0, cw, ch)
                w_gen = w_side * cov
                val_sum += vals * w_gen[..., None]
                w_sum += w_gen
                orig_w += w_side * (~cov)
            else:
                orig_w += w_side

        for rel, (sx, sy) in diag_sides.items():
            other_tile = neighbors.get(rel)
            if other_tile is None:
                continue
            w_diag = base_w[sx] * base_w[sy]
            other_field = field_by_core.get(tuple(other_tile["core"]))
            if other_field is not None:
                vals, cov = _sample_window_field(other_field, gx0, gy0, cw, ch)
                w_gen = w_diag * cov
                val_sum += vals * w_gen[..., None]
                w_sum += w_gen
                orig_w += w_diag * (~cov)
            else:
                orig_w += w_diag

        # 原图只允许进入非蒙版像素；蒙版像素权重全部留给生成内容
        orig_eff = orig_w * (~core_mask)
        val_sum += orig_core * orig_eff[..., None]
        w_sum += orig_eff
        blended = tile_core.copy()
        pos = w_sum > 1e-9
        blended[pos] = val_sum[pos] / w_sum[pos, None]
        out[gy0:gy0 + ch, gx0:gx0 + cw] = blended
    return Image.fromarray(np.clip(np.rint(out), 0, 255).astype(np.uint8), mode="RGB")
