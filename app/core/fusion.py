"""CPU-only patch comparison. All buffers are cropped to the same sRGB grid."""

import math
import time

import cv2
import numpy as np
from PIL import Image

VERSION = "fusion-1"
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
        field[sl][inside] = value.clip([-15, -6, -6], [15, 6, 6])
        regions.append(
            {
                "samples": len(samples),
                "cells": len(rows),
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
        if flat.sum() < 1024:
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


def assess(base, src, out, m, ref, dist, ratio):
    # Residual steps over a 16 px strip, measured against the actual underlying gradient.
    y = gray(base).astype(np.float32)
    delta = lab(out) - lab(base)
    step = (
        np.maximum(
            np.abs(cv2.Sobel(delta[:, :, 0], -1, 1, 0)),
            np.abs(cv2.Sobel(delta[:, :, 0], -1, 0, 1)),
        )
        / 8
    )
    boundary = m & (dist < 1.5)
    strip = m & (dist <= 16)
    usable = cv2.dilate(ref.astype("uint8"), np.ones((5, 5), np.uint8)).astype(bool)
    valid = boundary & usable
    coverage = float(valid.sum() / max(1, boundary.sum()))
    grad = (
        np.maximum(np.abs(cv2.Sobel(y, -1, 1, 0)), np.abs(cv2.Sobel(y, -1, 0, 1))) / 8
    )
    smooth = strip & (grad < 10)
    yy, xx = np.where(smooth)
    segments = []
    if len(xx):
        groups = (yy // 24) * (m.shape[1] // 24 + 1) + xx // 24
        order = np.argsort(groups)
        for g in np.split(order, np.flatnonzero(np.diff(groups[order])) + 1):
            if len(g) < 8:
                continue
            v = step[yy[g], xx[g]]
            peak = g[v.argmax()]
            segments.append(
                [round(float(np.percentile(v, 95)), 3), int(xx[peak]), int(yy[peak])]
            )
    segments.sort(reverse=True)
    cost = None
    if segments and coverage >= 0.6:
        cost = segments[0][0] + (
            min(3, abs(math.log(max(0.01, ratio))) / math.log(1.25)) * 0.15
            if ratio is not None
            else 0
        )
    core = m & (dist >= max(1, float(dist.max()) * 0.55))
    change = float(np.abs(delta[core]).mean())
    goal = float(np.abs(src[core].astype(float) - base[core]).mean())
    changed = int(np.any(base != out, axis=2).sum())
    heat = out.copy()
    heat[strip] = cv2.applyColorMap(
        np.clip(step * 38, 0, 255).astype(np.uint8), cv2.COLORMAP_INFERNO
    )[:, :, ::-1][strip]
    return {
        "score": None if cost is None else round(cost, 3),
        "coverage": round(coverage, 3),
        "worst": segments[:6],
        "changed": changed,
        "noise_ratio": ratio,
        "review": bool(not changed or cost is None or cost > 3 or change < 0.03 * goal),
        "core_change": round(change, 3),
    }, heat


def compare(base, source, mask, opts, origin=(0, 0), excluded=None, check=lambda: None):
    started = time.monotonic()
    if not mask.any():
        raise ValueError("可写区为空")
    if mask.size > 7500000:
        raise ValueError("智能融合参考区过大，请缩小选区或选择兼容旧版")
    mode = opts.get("mode", "smart")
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
    if opts.get("align", True):
        src, support, reg = register(base, source, ref)
    else:
        src, support, reg = (
            source,
            np.ones_like(mask),
            {"applied": False, "reason": "未开启配准"},
        )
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
    if mode in ("smart", "multi"):
        color, luma, regions, ref = correction(base, src, m, ref, opts)
        if not regions:
            warnings.append("可靠参考不足，保留原补丁颜色")
        elif any(t["limited"] for t in regions):
            warnings.append("颜色修正已限幅")
    else:
        regions = []
        color = luma = src
    check()
    choices = {}

    def evaluate(key, title, out, weight):
        if not np.isfinite(out).all():
            raise ValueError("候选数值无效")
        out[~m] = base[~m]
        if np.array_equal(base, src):
            out = base.copy()
        if not np.array_equal(out[~mask], base[~mask]):
            raise ValueError("候选越界")
        metrics, heat = assess(base, src, out, m, ref, dist, None)
        metrics["edge_residual"] = (
            round(
                float(np.mean(np.abs(out[perimeter].astype(float) - src[perimeter]))), 3
            )
            if perimeter.any()
            else None
        )
        if edge_risk and (metrics["edge_residual"] or 0) > 5:
            metrics["review"] = True
        choices[key] = dict(title=title, output=out, heat=heat, **metrics)
        if (
            key != "H"
            and not np.array_equal(base, src)
            and (opts.get("grainMatch") or opts.get("sharpMatch"))
        ):
            alt, ratio = texture(base, out, ref, weight, opts, origin)
            if not np.array_equal(alt, out):
                metrics, heat = assess(base, src, alt, m, ref, dist, ratio)
                choices[key + "+"] = dict(
                    title=title + " · 质感", output=alt, heat=heat, **metrics
                )

    def blend(a, weight):
        return encode(linear(base) + (linear(a) - linear(base)) * weight[..., None])

    if width and mode == "smart" and edge_risk:
        evaluate("H", "不再羽化", src.copy(), m.astype(np.float32))
    for key in MODES[mode]:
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

    def rank():
        valid = [k for k, v in choices.items() if not v["review"]]
        return min(valid, key=lambda k: choices[k]["score"]) if valid else None

    best = rank()
    if "H" in choices and aligned:
        # Evidence for alignment, not a declaration of visual success.
        warnings.append("参考区已对齐，可先核对 H 的边缘。")
        best = None
    if (
        best
        and mode == "smart"
        and width
        and best in ("A", "B", "E")
        and choices[best]["score"] > 1
    ):
        check()
        wider = feather(m, min(128, width * 1.5))
        evaluate(
            "R",
            "加宽过渡",
            blend({"A": src, "B": color, "E": luma}[best], wider),
            wider,
        )
        if (
            choices["R"]["review"]
            or choices["R"]["score"] >= choices[best]["score"] * 0.95
        ):
            warnings.append("增宽改善不足，保留原候选")
        else:
            best = "R"
    return (
        choices,
        {
            "algorithm": VERSION,
            "edge_risk": edge_risk,
            "aligned_reference": aligned,
            "options": opts,
            "width": width,
            "registration": reg,
            "regions": regions[:25],
            "warnings": warnings,
            "best": best,
            "elapsed_ms": round((time.monotonic() - started) * 1000),
        },
        ref,
    )
