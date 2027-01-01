"""CPU-only patch comparison. All buffers are cropped to the same sRGB grid."""

import math
import time

import cv2
import numpy as np
from PIL import Image

from . import seams, surface

VERSION = "fusion-3"
TITLES = {"A": "向内羽化", "B": "分区校色", "C": "多尺度", "D": "泊松", "E": "亮度匹配"}
MODES = {"smart": "ABCDE", "distance": "A", "multi": "C", "poisson": "D"}


def context(mask, margin=96):
    x, y, r, b = Image.fromarray(mask).getbbox() or (0, 0, 0, 0)
    if r <= x:
        raise ValueError("请先选择要修复的区域")
    return (
        max(0, x - margin),
        max(0, y - margin),
        min(mask.shape[1], r + margin),
        min(mask.shape[0], b + margin),
    )


def feather(mask, width):
    if width == 0 or mask.all():
        return mask.astype(np.float32)
    d = cv2.distanceTransform(mask.astype("uint8"), cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    n, labels = cv2.connectedComponents(mask.astype("uint8"))
    radii = np.zeros(n, np.float32)
    np.maximum.at(radii, labels, d)
    if (radii[1:] <= 1).any():
        raise ValueError("选区含过细的区域，请将向内过渡宽度设为 0 或重新选区")
    t = np.clip((d - 1) / np.maximum(0.001, np.minimum(width, radii[labels] - 1)), 0, 1)
    return t * t * (3 - 2 * t)


def gray(a):
    return cv2.cvtColor(a, cv2.COLOR_RGB2GRAY)


def register(base, src, ref):
    """Track reference corners only. Validate on a separate set before warping."""
    a, b = gray(src), gray(base)
    unchanged = lambda why: (
        src,
        np.ones(ref.shape, bool),
        {"applied": False, "reason": why},
    )
    if np.array_equal(a, b):
        return unchanged("已对齐")
    allowed = cv2.erode(ref.astype("uint8"), np.ones((13, 13), np.uint8))
    pts = cv2.goodFeaturesToTrack(a, 600, 0.015, 9, mask=allowed)
    if pts is None or len(pts) < 16:
        return unchanged("稳定角点不足")
    # Repeated panes create good optical flow with multiple equally good matches.
    # Compare small reference patches at dispersed corners, without sampling the repair.
    locations = pts[:, 0].astype(int)
    locations = locations[
        (locations.min(axis=1) >= 6)
        & (locations[:, 0] < a.shape[1] - 6)
        & (locations[:, 1] < a.shape[0] - 6)
    ]
    if len(locations) >= 16:
        points = locations[:: max(1, len(locations) // 256)][:256]
        patches = np.float32(
            [a[y - 6 : y + 7, x - 6 : x + 7].ravel() for x, y in points]
        )
        patches -= patches.mean(axis=1, keepdims=True)
        patches /= np.maximum(1, np.linalg.norm(patches, axis=1, keepdims=True))
        correlations = patches @ patches.T
        np.fill_diagonal(correlations, 0)
        if np.mean(correlations.max(axis=1) > 0.995) > 0.5:
            return unchanged("重复纹理存在多组匹配，保留原位置")
    q, st, err = cv2.calcOpticalFlowPyrLK(a, b, pts, None, winSize=(13, 13), maxLevel=1)
    valid = (st.ravel() == 1) & (err.ravel() < 18)
    x, y = pts[valid, 0], q[valid, 0]
    h, w = ref.shape
    if len(x) < 16 or not np.isfinite(y).all():
        return unchanged("配对不足")
    test = np.arange(len(x)) % 4 == 0
    t, ok = cv2.estimateAffinePartial2D(x[~test], y[~test], ransacReprojThreshold=1)
    if t is None or ok.mean() < 0.6 or ok.sum() < 12:
        return unchanged("角点不一致")
    fit = x[~test][ok.ravel() > 0]
    if len(set((fit[:, 0] > w / 2).astype(int) + 2 * (fit[:, 1] > h / 2))) < 3:
        return unchanged("参考点分布过窄")
    before = np.median(np.linalg.norm((x - y)[test], axis=1))
    after = np.median(np.linalg.norm(x[test] @ t[:, :2].T + t[:, 2] - y[test], axis=1))
    if before < 0.5 or after > min(1, before * 0.8):
        return unchanged("原位误差小或留出验证未改善")
    offset = t @ np.array([w / 2, h / 2, 1]) - [w / 2, h / 2]
    if (
        np.linalg.norm(offset) > min(12, min(h, w) * 0.01)
        or abs(math.degrees(math.atan2(t[1, 0], t[0, 0]))) > 0.5
        or abs(np.linalg.norm(t[0, :2]) - 1) > 0.01
    ):
        return unchanged("变换超出安全范围")
    support = cv2.warpAffine(np.ones(ref.shape, np.float32), t, (w, h)) > 0.999
    warped = cv2.warpAffine(linear(src), t, (w, h), borderMode=cv2.BORDER_REPLICATE)
    return (
        encode(warped),
        support,
        {
            "applied": True,
            "matrix": t.tolist(),
            "before": float(before),
            "after": float(after),
            "points": int(ok.sum()),
        },
    )


def linear(a):
    s = a.astype(np.float32) / 255
    return np.where(s <= 0.04045, s / 12.92, ((s + 0.055) / 1.055) ** 2.4)


def encode(a):
    s = a.clip(0, 1)
    return np.rint(
        255 * np.where(s <= 0.0031308, 12.92 * s, 1.055 * s ** (1 / 2.4) - 0.055)
    ).astype(np.uint8)


def pyramid(base, src, alpha):
    # Decompose the weighted difference, using progressively wider low-band transitions.
    diff = linear(src) - linear(base)
    diff[alpha == 0] = 0
    levels = []
    weight = alpha
    while len(levels) < 4 and min(diff.shape[:2]) >= 32:
        small = cv2.pyrDown(diff)
        size = diff.shape[1::-1]
        levels.append(
            ((diff - cv2.pyrUp(small, dstsize=size)) * weight[..., None], size)
        )
        diff = small
        weight = cv2.pyrDown(weight)
    out = diff * weight[..., None]
    for band, size in reversed(levels):
        out = cv2.pyrUp(out, dstsize=size) + band
    return encode(linear(base) + out * np.minimum(1, alpha[..., None] * 5))


def lab(rgb):
    return cv2.cvtColor(rgb.astype(np.float32) / 255, cv2.COLOR_RGB2LAB)


def correction(base, src, mask, ref, opts):
    a, b = lab(base), lab(src)
    h, w = mask.shape
    barrier = np.zeros_like(mask)
    if opts.get("partition", True):
        edge = cv2.Canny(gray(base), 45, 120) > 0
        # Keep connected structural edges that continue outside the selection.
        n, ids, stats, _ = cv2.connectedComponentsWithStats(edge.astype("uint8"))
        evidence = np.bincount(ids[~mask], minlength=n)
        keep = (evidence >= 6) & (stats[:, 4] >= 16)
        keep[0] = False
        barrier = keep[ids] & ~mask
        # A shadow can touch a mullion. Only extrapolate a line whose own
        # continuation, rather than another branch of its contour, is visible.
        lines = cv2.HoughLinesP(
            edge.astype(np.uint8),
            1,
            np.pi / 180,
            threshold=24,
            minLineLength=24,
            maxLineGap=4,
        )
        if lines is not None:
            strokes = np.zeros_like(ids, dtype=np.uint8)
            for x1, y1, x2, y2 in lines.reshape(-1, 4)[:500]:
                n = max(abs(x1 - x2), abs(y1 - y2)) + 1
                xx = np.linspace(x1, x2, n).round().astype(int)
                yy = np.linspace(y1, y2, n).round().astype(int)
                if (edge[yy, xx] & ~mask[yy, xx]).sum() >= 6:
                    cv2.line(strokes, (x1, y1), (x2, y2), 1)
            barrier |= strokes > 0
    n, ids, stats, _ = cv2.connectedComponentsWithStats(
        (~barrier).astype("uint8"), connectivity=4
    )
    delta = a - b
    ref = (
        ref
        & ~barrier
        & (np.abs(delta).max(axis=2) < 34)
        & (base.max(axis=2) < 252)
        & (src.max(axis=2) < 252)
    )
    field = np.zeros_like(a)
    regions = []
    for i in np.flatnonzero(np.bincount(ids[ref], minlength=n) >= 64):
        x, y, rh, rw, _ = stats[i]
        sl = np.s_[y : y + rw, x : x + rh]
        active = ids[sl] == i
        inside = active & mask[sl]
        if not inside.any():
            continue
        yy, xx = np.where(active & ref[sl])
        samples = delta[sl][yy, xx]
        # Per-cell medians keep isolated highlights from dominating either side.
        grid = (yy // 16) * (w // 16 + 1) + xx // 16
        order = np.argsort(grid)
        groups = np.split(order, np.flatnonzero(np.diff(grid[order])) + 1)
        rows = np.array(
            [
                np.median(np.column_stack([xx[g], yy[g], samples[g]]), axis=0)
                for g in groups
                if len(g) >= 4
            ]
        )
        if len(rows) < 3:
            continue
        design = np.column_stack((np.ones(len(rows)), rows[:, 0] / w, rows[:, 1] / h))
        residual = rows[:, 2:]
        if np.linalg.matrix_rank(design) == 3 and np.linalg.cond(design) < 40:
            fit = np.linalg.lstsq(design, residual, rcond=None)[0]
            for _ in range(3):
                weight = np.minimum(
                    1, 2 / (0.001 + np.abs(design @ fit - residual).max(axis=1))
                )[:, None]
                fit = np.linalg.lstsq(design * weight, residual * weight, rcond=None)[0]
        else:
            fit = np.zeros((3, 3))
            fit[0] = np.median(residual, axis=0)
        iy, ix = np.where(inside)
        value = fit[0] + ix[:, None] / w * fit[1] + iy[:, None] / h * fit[2]
        # A patch can carry two opposing exposure offsets across an otherwise
        # continuous pane. Preserve a reliable column profile when its upper
        # and lower reference samples agree, instead of imposing one plane.
        paired = 0
        if np.ptp(samples[:, 0]) > 3 and len(samples) > 128:
            top = inside.argmax(0)
            bottom = inside.shape[0] - 1 - inside[::-1].argmax(0)
            cols = inside.any(axis=0)
            sums = []
            for valid in (yy < top[xx], yy > bottom[xx]):
                count = np.bincount(xx[valid], minlength=len(cols))
                avg = np.bincount(
                    xx[valid], weights=samples[valid, 0], minlength=len(cols)
                ) / np.maximum(count, 1)
                sums.append((count, avg))
            (na, upper), (nb, lower) = sums
            agree = cols & (na >= 5) & (nb >= 5) & (np.abs(upper - lower) < 2)
            paired = int(agree.sum())
            if paired >= max(24, 0.65 * cols.sum()):
                avg = (upper + lower) / 2
                profile = np.interp(
                    np.arange(len(cols)), np.where(agree)[0], avg[agree]
                )
                profile = cv2.GaussianBlur(profile[None, :], (5, 1), 1)[0]
                if np.ptp(profile) > 3:
                    value[:, 0] = profile[ix]
        field[sl][inside] = value.clip([-15, -6, -6], [15, 6, 6])
        regions.append(
            {
                "samples": len(samples),
                "cells": len(rows),
                "paired_columns": paired,
                "limited": bool((np.abs(value) > [15, 6, 6]).any()),
            }
        )
    if not opts.get("light", True):
        field[:, :, 0] = 0
    if not opts.get("tint", True):
        field[:, :, 1:] = 0

    def apply(f):
        adjusted = src.copy()
        changed = np.any(f != 0, axis=2)
        if changed.any():
            rgb = cv2.cvtColor(b + f, cv2.COLOR_LAB2RGB)
            adjusted[changed] = np.rint(rgb[changed].clip(0, 1) * 255).astype("uint8")
        return adjusted

    color = apply(field)
    field[:, :, 1:] = 0
    return color, apply(field), regions, ref


def texture(base, img, ref, alpha, opts, origin):
    a, b = gray(base).astype(np.float32), gray(img).astype(np.float32)

    def measure(y, allowed):
        grad = cv2.magnitude(cv2.Sobel(y, -1, 1, 0), cv2.Sobel(y, -1, 0, 1)) / 8
        flat = allowed & (grad < 5) & (y > 12) & (y < 237)
        if not seams.enough_blocks(flat):
            return None
        noise = cv2.Laplacian(y, -1)[flat] / math.sqrt(20)
        sig = float(np.median(np.abs(noise - np.median(noise))) / 0.6745)
        good = grad[allowed & (grad > 6) & (grad < 32)]
        return sig, float(np.percentile(good, 75)) if len(good) > 256 else None

    want, have = measure(a, ref), measure(b, alpha > 0.9)
    if not want or not have or want[0] < 0.2:
        return img, None
    adj = np.zeros_like(b)
    if opts.get("grainMatch"):
        if have[0] < 0.8 * want[0]:
            y, x = np.indices(alpha.shape)
            # Counter-based deterministic noise in absolute photo coordinates.
            counter = (x + origin[0] + (y + origin[1]) * 104729).astype(np.uint32)

            def uniform(k):
                z = counter + np.uint32(k)
                z = (z ^ (z >> 16)) * np.uint32(0x7FEB352D)
                z = (z ^ (z >> 15)) * np.uint32(0x846CA68B)
                return ((z ^ (z >> 16)).astype(np.float64) + 0.5) / 2**32

            adj += (
                np.sqrt(-2 * np.log(uniform(17)))
                * np.cos(2 * np.pi * uniform(97))
                * min(3, math.sqrt(want[0] ** 2 - have[0] ** 2))
            )
        elif have[0] > 1.25 * want[0]:
            adj += 0.25 * (cv2.bilateralFilter(b, 5, 7, 2) - b)
    if opts.get("sharpMatch") and want[1] and have[1]:
        adj += np.clip(want[1] / have[1] - 1, -0.18, 0.18) * (
            b - cv2.GaussianBlur(b, (0, 0), 1)
        )
    adj[(b < 12) | (b > 237) | (np.abs(cv2.Laplacian(b, -1)) > 36)] = 0
    out = np.rint((img + (alpha * adj.clip(-6, 6))[..., None]).clip(0, 255)).astype(
        "uint8"
    )
    out[alpha == 0] = base[alpha == 0]
    final = measure(gray(out).astype(np.float32), alpha > 0.9)
    return out, final[0] / want[0] if final else None


def _ramp(t):
    u = np.clip(t, 0.0, 1.0)
    return u * u * (3 - 2 * u)


def side_controls(options):
    sides = []
    for side in ("left", "right"):
        values = options.get(side) or {}
        item = []
        for k, limit, low in (
            ("light", 15, -15),
            ("a", 6, -6),
            ("b", 6, -6),
            ("width", 128, 0),
            ("entry", 256, 0),
        ):
            value = float(values.get(k, 0))
            if not math.isfinite(value) or not low <= value <= limit:
                raise ValueError("两侧颜色或过渡宽度超出允许范围")
            item.append(value)
        sides.append(item)
    return sides


def side_patch(src, m, dist, sides):
    """Manual endpoint correction in Lab, retaining the source as an independent comparison."""
    left, right = np.asarray(sides, np.float32)
    x, _, r, _ = Image.fromarray(m).getbbox()
    axis = np.arange(m.shape[1], dtype=np.float32)
    # Limit interpolation to a central band. A locked vertical bar separates the two fields.
    t = _ramp(((axis - x) / max(1, r - x - 1) - 0.4) * 5)
    gaps = np.flatnonzero(~m[:, x:r].any(axis=0))
    if gaps.size:
        split = gaps[np.argmin(np.abs(gaps - (r - x) / 2))]
        if 0.25 * (r - x) <= split <= 0.75 * (r - x):
            t = (axis >= x + split).astype(np.float32)
    settings = (1 - t[:, None]) * left + t[:, None] * right
    out = src.copy()
    if np.any(settings[:, :3]):
        y, xs = np.where(m)
        lab_values = lab(src)[y, xs] + settings[xs, :3]
        rgb = cv2.cvtColor(lab_values[None], cv2.COLOR_LAB2RGB)[0]
        out[y, xs] = np.rint(rgb.clip(0, 1) * 255).astype("uint8")
    width = settings[:, 3]
    weight = np.where(width > 0, _ramp((dist - 1) / np.maximum(0.001, width)), 1.0) * m
    for n, dx in ((left[4], axis - x), (right[4], r - 1 - axis)):
        if n > 0:
            weight *= _ramp(dx / n)
    return out, weight.astype(np.float32)


def adaptive(base, src, m, dist, width):
    # Near a projected light, blending high-chroma original pixels back in
    # creates a coloured outline. Fade on compatible material only.
    before = lab(base)
    after = lab(src)
    chroma = np.linalg.norm(before[:, :, 1:] - after[:, :, 1:], axis=2)
    delta = np.abs(before[:, :, 0] - after[:, :, 0])
    incompatible = np.maximum(_ramp((chroma - 7) / 14), _ramp((delta - 18) / 20))
    # Smooth evidence inwards, without reading untrusted colours outside the mask.
    strength = cv2.GaussianBlur(incompatible * m, (0, 0), 1.2) / np.maximum(
        0.001, cv2.GaussianBlur(m.astype(np.float32), (0, 0), 1.2)
    )
    w = max(2, min(8, width))
    ordinary = _ramp((dist - 1) / w)
    return m * np.maximum(ordinary, np.maximum(incompatible, strength))


def surface_fill(src, m):
    """Opt-in material extension. Never resample the base or borrow from protected holes."""
    n, _labels, stats, _ = cv2.connectedComponentsWithStats(m.astype(np.uint8))
    if n != 2 or stats[1, cv2.CC_STAT_AREA] < 512:
        return None
    x, y, w, h, _ = stats[1]
    region = m[y : y + h, x : x + w]
    if w < 64 or np.any(
        np.diff(region.astype(np.int8), axis=0).astype(bool).sum(0) > 2
    ):
        return None
    top = region.argmax(0)
    bottom = h - 1 - region[::-1].argmax(0)
    if not np.array_equal(bottom - top + 1, region.sum(axis=0)):
        return None
    part = src[y : y + h, x : x + w]
    ab = lab(part)[:, :, 1:]
    center = np.median(ab[region], axis=0)
    if np.linalg.norm(center) < 10:
        return None
    same = region & (np.linalg.norm(ab - center, axis=2) < 19)
    if same.sum() < 0.60 * region.sum():
        return None
    # Estimate the first and last rows supported by the material in each column.
    # Keep vertical panel joints. Extrapolate short missing tips from the nearest valid column.
    usable = np.flatnonzero(
        same.sum(axis=0) >= np.maximum(3, 0.25 * region.sum(axis=0))
    )
    if len(usable) < w * 0.80:
        return None
    grid = np.arange(w)
    i = np.searchsorted(usable, grid)
    a, b = usable[np.maximum(i - 1, 0)], usable[np.minimum(i, len(usable) - 1)]
    xx = np.where(grid - a <= b - grid, a, b)
    if np.max(np.abs(xx - grid)) > min(40, 0.06 * w):
        return None
    lo, hi = same.argmax(0)[xx], h - 1 - same[::-1].argmax(0)[xx]
    yy, xx0 = np.where(region)
    start, end = lo[xx0], hi[xx0]
    margin = np.minimum(6, (end - start) // 3)
    # The very last row is often anti-aliased glass. Use a robust interior
    # sample at each end, preserving panel joints and the original central shading.
    lower = yy > end - margin
    upper = yy < start + margin
    use = lower | upper | (xx[xx0] != xx0)
    sy = np.clip(yy, start + margin, end - margin)
    result = src.copy()
    rows = sy[use, None] + np.arange(-3, 4)
    rows = np.clip(
        rows, start[use, None] + margin[use, None], end[use, None] - margin[use, None]
    )
    result[y + yy[use], x + xx0[use]] = np.median(
        part[rows, xx[xx0[use], None]], axis=1
    ).astype(np.uint8)
    count = int(use.sum())
    return result, count


def border_soften(base, material, mask, ref):
    # A narrow anti-aliased transition uses only the external, unprotected reference.
    # Blending against the original inside the mask would reintroduce projection spill.
    def blur(field):
        return cv2.GaussianBlur(field, (5, 5), 0.85, borderType=cv2.BORDER_CONSTANT)

    available = blur(ref.astype(np.float32))
    ring = mask & (available > 0.045)
    if not ring.any():
        return material
    bg = blur(base.astype(np.float32) * ref[..., None])
    amount = np.minimum(0.48, available[ring])[:, None]
    out = material.copy()
    out[ring] = (
        np.rint(
            material[ring] * (1 - amount) + amount * bg[ring] / available[ring, None]
        )
        .clip(0, 255)
        .astype(np.uint8)
    )
    return out


def _memory_limit(size, mode):
    import psutil

    budget = psutil.virtual_memory().available
    if size * 185 > budget:
        raise ValueError("内存不足，未提交修复。请减小选区或关闭其他程序")
    return mode == "smart" and size * 360 > budget


def manual_preview(base, src, mask, dist, ref, options, filled=None):
    """Same manual path for transient preview and the full candidate comparison."""
    sides = side_controls(options)
    image = filled if filled is not None else src
    tuned, weight = side_patch(image, mask, dist, sides)
    if filled is not None:
        tuned = border_soften(base, tuned, mask, ref)
    output = base.copy()
    if not np.array_equal(base, src):
        bg = linear(base[mask])
        output[mask] = encode(bg + (linear(tuned[mask]) - bg) * weight[mask, None])
    return output, weight


def compare(
    base,
    source,
    mask,
    opts,
    origin=(0, 0),
    excluded=None,
    check=lambda: None,
    cache=None,
    progress=lambda stage: None,
):
    started = time.monotonic()
    if not mask.any():
        raise ValueError("可写区为空")
    if mask.size > 7500000:
        raise ValueError("智能融合参考区过大，请缩小选区或选择兼容旧版")
    mode = opts.get("mode", "smart")
    if mode not in MODES:
        raise ValueError("未知融合模式")
    limited = _memory_limit(mask.size, mode)
    sides = side_controls(opts)
    manual = bool(opts.get("manual"))
    x, y, r, b = Image.fromarray(mask).getbbox()
    band = max(8, min(96, round(0.08 * min(r - x, b - y))))
    width = opts.get("width")
    if width is None:
        width = max(2, min(24, round(0.03 * min(r - x, b - y))))
    if not 0 <= width <= 128:
        raise ValueError("向内过渡宽度应在 0 至 128 之间")
    ref = ~mask
    if excluded is not None:
        ref = ref & ~excluded
    # Each cache belongs to a single immutable preview session. Do not share
    # between documents, revisions, masks, colour conversions or user sessions.
    if cache is None:
        cache = {}
    progress("核对补丁坐标与参考区")
    align = bool(opts.get("align", True))
    signature = (
        VERSION,
        id(base),
        id(source),
        id(mask),
        id(excluded),
        tuple(origin),
        align,
    )
    reuse = cache.get("signature") == signature and "grid" in cache
    if not reuse:
        cache.clear()
        grid = (
            register(base, source, ref)
            if align
            else (
                source,
                np.ones_like(mask),
                {"applied": False, "reason": "未开启配准"},
            )
        )
        cache.update(signature=signature, grid=grid)
    src, support, reg = cache["grid"]
    m = mask & support
    if not m.any():
        raise ValueError("配准后没有有效覆盖")
    check()
    ref = (
        ref
        & support
        & (cv2.distanceTransform((~mask).astype("uint8"), cv2.DIST_L2, 5) <= band)
    )
    alpha = feather(m, width)
    dist = cv2.distanceTransform(m.astype("uint8"), cv2.DIST_L2, 5)
    warnings = []
    if limited:
        warnings.append("可用内存较少，仅比较原分辨率普通候选")
    progress("分析边界、结构与纹理")
    sampling = seams.Boundary(base, src, m, ref, dist)
    # Exposure correction discards all samples that disagree with the
    # returned background. For material transfer the original is authoritative.
    original_ref = ref
    # A returned, already blended patch can agree perfectly outside the mask
    # while still losing the actual correction if feathered a second time.
    perimeter = m & (dist <= 3)
    neighbor = ref & (
        cv2.dilate(perimeter.astype("uint8"), np.ones((7, 7), np.uint8)) > 0
    )
    deviation = np.abs(src.astype(np.int16) - base).max(axis=2)
    edge_risk = bool(perimeter.any() and np.mean(deviation[perimeter] > 18) > 0.15)
    aligned = bool(neighbor.sum() >= 64 and np.mean(deviation[neighbor] <= 2) > 0.98)
    if edge_risk and width:
        warnings.append("补丁边缘变化较大，羽化可能带回原色。请对照零过渡结果。")
    if not np.array_equal(m, mask):
        warnings.append("无覆盖区域已保留底图")
    if not limited and mode in ("smart", "multi"):
        tuning = tuple(bool(opts.get(k, True)) for k in ("partition", "light", "tint"))
        if cache.get("tuning") != tuning:
            cache.update(tuning=tuning, corrected=correction(base, src, m, ref, opts))
        color, luma, regions, ref = cache["corrected"]
        if not regions:
            warnings.append("可靠参考不足，保留原补丁颜色")
        elif any(t["limited"] for t in regions):
            warnings.append("颜色修正已限幅")
    else:
        regions = []
        color = luma = src
    check()
    choices = {}

    def record(key, title, out):
        if not np.isfinite(out).all():
            raise ValueError("候选数值无效")
        out[~m] = base[~m]
        if np.array_equal(base, src):
            out = base.copy()
        if not np.array_equal(out[~mask], base[~mask]):
            raise ValueError("候选越界")
        metrics, heat = sampling.evaluate(out)
        metrics["edge_residual"] = (
            round(
                float(np.mean(np.abs(out[perimeter].astype(float) - src[perimeter]))), 3
            )
            if perimeter.any()
            else None
        )
        if edge_risk and (metrics["edge_residual"] or 0) > 5:
            metrics["review"] = True
            metrics["reasons"].append("边缘可能带回原色")
        transition = {
            "D": 0,
            "H": 0,
            "N": 3,
            "M": [s[3] for s in sides],
            "F": [s[3] for s in sides],
            "K": max(2, min(8, width)),
            "R1": min(128, 1.5 * width),
            "R2": min(128, 2 * width),
        }.get(key.rstrip("+"), width)
        if key.startswith("N"):
            metrics["review"] = True
            metrics["reasons"].append("按邻近原片估计墙面颜色，请检查投影残留和转角")
        if key.startswith("F"):
            metrics["review"] = True
            metrics["reasons"].append("墙面延展涉及材质判断，请人工确认")
        choices[key] = dict(
            title=title, output=out, heat=heat, transition=transition, **metrics
        )

    def evaluate(key, title, out, weight):
        check()
        progress(f"检查 {key} · {title}")
        record(key, title, out)
        if (
            not limited
            and key != "H"
            and not key.startswith("R")
            and not np.array_equal(base, src)
            and (opts.get("grainMatch") or opts.get("sharpMatch"))
        ):
            alt, _ratio = texture(base, out, sampling.texture_ref, weight, opts, origin)
            # A zero texture weight inside a completed correction must preserve
            # that correction, not restore the original cast at the perimeter.
            if alt is not out:
                preserve = m & (weight == 0)
                alt[preserve] = out[preserve]
            if not np.array_equal(alt, out):
                check()
                record(key + "+", title + " · 质感", alt)

    def blend(a, weight):
        return encode(linear(base) + (linear(a) - linear(base)) * weight[..., None])

    anchors = {}
    if (
        not limited
        and mode == "smart"
        and edge_risk
        and not aligned
        and opts.get("light", True)
        and opts.get("tint", True)
        and np.array_equal(m, mask)
    ):
        check()
        if "fill" not in cache:
            cache["fill"] = surface_fill(src, m)
        if cache["fill"] is not None:
            progress("核对墙面原色与细纹")
            if "natural" not in cache:
                cache["natural"] = surface.recover(
                    base, cache["fill"][0], m, dist, original_ref
                )
            if cache["natural"] is not None:
                natural, anchors = cache["natural"]
                # Even when grain matching is enabled, leave original, compatible
                # colours alone. Texture correction ramps up inside the repair.
                weight = _ramp((dist - 1) / 3) * m * np.any(natural != base, axis=2)
                evaluate("N", "原片材质", natural.copy(), weight.astype(np.float32))
    if not limited and width and mode == "smart" and edge_risk:
        evaluate("H", "不再羽化", src.copy(), m.astype(np.float32))
    extended = 0
    cache["manual"] = (base, src, m, dist, ref)
    if manual and opts.get("surface") and not limited:
        if "fill" not in cache:
            cache["fill"] = surface_fill(src, m)
        fill = cache["fill"]
        if fill is not None:
            filled, extended = fill
            candidate, weights = manual_preview(*cache["manual"], opts, filled)
            evaluate("F", "沿轮廓延展墙面", candidate, weights)
            warnings.append("墙面延展按单一材质估计，请核对细节与轮廓")
        else:
            warnings.append("单一墙面证据不足或选区含孔洞，未延展")
    if manual and not limited:
        tuned, side_alpha = manual_preview(*cache["manual"], opts)
        evaluate("M", "左右独立校色", tuned, side_alpha)
    if not limited and mode == "smart" and edge_risk and width:
        adaptive_alpha = adaptive(base, src, m, dist, width)
        evaluate("K", "抑制边缘返色", blend(src, adaptive_alpha), adaptive_alpha)
    for key in "A" if limited else MODES[mode]:
        check()
        if key == "D":
            if (
                min(r - x, b - y) < 5
                or m.all()
                or x == 0
                or y == 0
                or r == m.shape[1]
                or b == m.shape[0]
            ):
                warnings.append("泊松缺少有效边界，已跳过")
                continue
            try:
                out = cv2.seamlessClone(
                    src,
                    base,
                    m.astype("uint8") * 255,
                    ((x + r) // 2, (y + b) // 2),
                    cv2.NORMAL_CLONE,
                )
            except cv2.error:
                warnings.append("泊松未收敛，已跳过")
                continue
        elif key == "C":
            out = pyramid(base, color, alpha)
        else:
            out = blend({"A": src, "B": color, "E": luma}[key], alpha)
        evaluate(key, TITLES[key], out, alpha)
    if not choices:
        raise ValueError("无法生成此候选，请改用向内羽化")
    if opts.get("grainMatch") and not any(k.endswith("+") for k in choices):
        warnings.append("无可信的同材质纹理差异，未额外添加颗粒")

    best = seams.score_all(choices)
    retries = []
    if "H" in choices and aligned:
        warnings.append("参考区已对齐，可先核对 H 的边缘。")
        best = None
    elif not limited and mode == "smart" and width and not edge_risk:
        viable = [
            k
            for k in ("A", "B", "E")
            if choices[k]["score"] is not None and choices[k]["changed"]
        ]
        if viable:
            first = min(viable, key=lambda k: choices[k]["score"])
            prev = first
            for n, scale in enumerate((1.5, 2.0), 1):
                before = choices[prev]
                if before["score"] < 0.5 or before["costs"].get("structure", 0) > 1:
                    break
                check()
                pixels = min(128, width * scale)
                weight = feather(m, pixels)
                key = "R" + str(n)
                evaluate(
                    key,
                    f"过渡 {pixels:g} px",
                    blend({"A": src, "B": color, "E": luma}[first], weight),
                    weight,
                )
                seams.score_all(choices)
                item = choices[key]
                improved = (
                    item["score"] is not None
                    and not item["review"]
                    and item["score"] < before["score"] * 0.95
                    and item["costs"].get("structure", 0)
                    <= before["costs"].get("structure", 0)
                )
                retries.append(
                    {"key": key, "source": prev, "width": pixels, "improved": improved}
                )
                if not improved:
                    item["review"] = True
                    item["reasons"].append("调整改善不足或仍有缺陷，保留原候选")
                    break
                prev = key
            best = seams.score_all(choices)
    if manual:
        best = None
    check()
    return (
        choices,
        {
            "algorithm": VERSION,
            "retries": retries,
            "weights": seams.WEIGHTS,
            "texture_samples": int(sampling.texture_ref.sum()),
            "manual": manual and not limited,
            "surface_pixels": extended,
            "material_reference": anchors,
            "edge_risk": edge_risk,
            "aligned_reference": aligned,
            "options": opts,
            "width": width,
            "registration": reg,
            "registration_cached": reuse,
            "regions": regions[:25],
            "warnings": warnings,
            "best": best,
            "elapsed_ms": round((time.monotonic() - started) * 1000),
        },
        ref,
    )
