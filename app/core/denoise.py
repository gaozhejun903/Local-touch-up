"""本地亮度 BM3D、色度双边滤波和受保护的多尺度锐化。数值域 0..255。"""

import math
import cv2
import numpy as np
import psutil
from PIL import Image

RANGES = dict(
    sigma_multiplier=(0, 1.5),
    chroma_strength=(0, 1),
    restore=(0, 1),
    sharpen_weight=(0, 1),
    fine_gain=(0, 0.6),
    coarse_gain=(0, 0.3),
    fine_radius_px=(0.4, 1.5),
    coarse_radius_px=(1, 4),
)
DEFAULTS = dict(
    sigma_multiplier=0.8,
    chroma_strength=0.4,
    restore=0.60,
    sharpen_weight=0.8,
    fine_gain=0.25,
    coarse_gain=0.10,
    fine_radius_px=0.75,
    coarse_radius_px=1.9,
)


def params(overrides):
    if set(overrides) - RANGES.keys():
        raise ValueError("未知的摄影参数")
    p = {**DEFAULTS, **overrides}
    for k, (a, b) in RANGES.items():
        if type(p[k]) not in (float, int) or not a <= p[k] <= b:
            raise ValueError("参数超出范围 " + k)
    if p["coarse_radius_px"] <= p["fine_radius_px"]:
        raise ValueError("中尺度半径须大于细节半径")
    return p


def dct(n):
    a = np.cos((np.arange(n) + 0.5) * np.arange(n)[:, None] * np.pi / n) * math.sqrt(
        2 / n
    )
    a[0] /= math.sqrt(2)
    return a.astype(np.float32)


D8, D4 = dct(8), dct(4)
WINDOW = np.outer(np.kaiser(8, 2), np.kaiser(8, 2)).astype(np.float32)


def _pass(y, sigma, basic, cancelled):
    # 4 像素步长的重叠 8×8 块。按二维 DCT 系数距离在邻域里找 4 个相似块。
    def transform(plane):
        blocks = np.lib.stride_tricks.sliding_window_view(plane, (8, 8))[::4, ::4]
        return (D8 @ blocks @ D8.T).reshape(*blocks.shape[:2], 64)

    noisy = transform(y)
    guide = transform(basic) if basic is not None else noisy
    rows, cols = noisy.shape[:2]
    total = rows * cols
    flat, ref = noisy.reshape(-1, 64), guide.reshape(-1, 64)
    agg = np.zeros_like(flat)
    weight = np.zeros(total, np.float32)
    offset = np.mgrid[-2:3, -2:3].reshape(2, -1)
    for start in range(0, total, 2048):
        cancelled()
        ids = np.arange(start, min(start + 2048, total))[:, None]
        ry, rx = ids // cols + offset[0], ids % cols + offset[1]
        valid = (ry >= 0) & (ry < rows) & (rx >= 0) & (rx < cols)
        index = np.where(valid, ry * cols + rx, 0)
        delta = ref[index] - ref[ids]
        dist = np.einsum("ijk,ijk->ij", delta, delta)
        dist[~valid] = np.inf
        dist[:, 12] = -1
        matches = np.take_along_axis(index, np.argsort(dist, axis=1)[:, :4], axis=1)
        grouped = D4 @ flat[matches]
        if basic is None:
            keep = np.abs(grouped) >= sigma * 2.7
            keep[:, 0, 0] = True
            grouped *= keep
            norm = keep.sum(axis=(1, 2))
        else:
            energy = np.square(D4 @ ref[matches])
            gains = energy / (energy + sigma**2)
            grouped *= gains
            norm = np.square(gains).sum(axis=(1, 2))
        w = (1 / np.maximum(norm, 1)).astype(np.float32)
        np.add.at(agg, matches, (D4.T @ grouped) * w[:, None, None])
        np.add.at(weight, matches, np.broadcast_to(w[:, None], matches.shape))
    blocks = D8.T @ (agg / weight[:, None]).reshape(rows, cols, 8, 8) @ D8
    out, den = np.zeros_like(y), np.zeros_like(y)
    for j in range(8):
        for i in range(8):
            sl = np.s_[j : j + 4 * rows : 4, i : i + 4 * cols : 4]
            out[sl] += blocks[:, :, j, i] * WINDOW[j, i]
            den[sl] += WINDOW[j, i]
    return out / den


def bm3d(y, sigma, cancelled):
    if sigma < 0.05:
        return y
    h, w = y.shape
    pad = np.pad(y, ((16, 16 + (-h) % 4), (16, 16 + (-w) % 4)), mode="symmetric")
    basic = _pass(pad, sigma, None, cancelled)
    return _pass(pad, sigma, basic, cancelled)[16 : 16 + h, 16 : 16 + w]


def process(rgb, sigma, p, cancelled, cache=None, semantic=None):
    src = rgb.astype(np.float32)
    y, cr, cb = cv2.split(cv2.cvtColor(src / 255, cv2.COLOR_RGB2YCrCb) * 255)
    eff = sigma * p["sigma_multiplier"]
    if cache is not None and eff in cache:
        base = cache[eff]
    else:
        base = bm3d(y, eff, cancelled)
        if cache is not None:
            cache[eff] = base
    grad = cv2.magnitude(cv2.Sobel(y, -1, 1, 0), cv2.Sobel(y, -1, 0, 1)) / 8
    detail = cv2.GaussianBlur(np.clip(grad / (3 + sigma * 2), 0, 1), (0, 0), 1)
    highlights = cv2.dilate((y > 241).astype(np.uint8), np.ones((5, 5), np.uint8))
    protect = (highlights > 0) | (grad > 48)
    restore = p["restore"] + (1 - p["restore"]) * detail * 0.85
    kept = base + (y - base) * restore
    mid = cv2.GaussianBlur(kept, (0, 0), p["fine_radius_px"])
    low = cv2.GaussianBlur(kept, (0, 0), p["coarse_radius_px"])
    gain = detail * np.clip((y - 6) / 36, 0, 1) * p["sharpen_weight"]
    if semantic is not None:
        gain *= semantic
    delta = gain * (p["fine_gain"] * (kept - mid) + p["coarse_gain"] * (mid - low))
    yout = np.clip(
        kept + np.clip(delta, -6, 6), cv2.erode(y, None), cv2.dilate(y, None)
    )
    strength = p["chroma_strength"]

    def chroma(c):
        if strength == 0:
            return c
        return c + (cv2.bilateralFilter(c, 7, 8 + sigma, 2) - c) * strength * (
            1 - 0.75 * detail
        )

    out = (
        cv2.cvtColor(
            cv2.merge([yout, chroma(cr), chroma(cb)]) / 255, cv2.COLOR_YCrCb2RGB
        )
        * 255
    )
    out[protect] = src[protect]
    return out


def segments(n, side):
    for start in range(0, n, side):
        lo, hi = max(0, start - 16), min(n, start + side + 16)
        wt = np.ones(hi - lo, np.float32)
        if start:
            length = min(32, len(wt))
            wt[:length] *= np.linspace(0, 1, length)
        if start + side < n:
            length = min(32, len(wt))
            wt[-length:] *= np.linspace(1, 0, length)
        yield lo, hi, wt


def render(image, sigma, p, locked, cancelled, progress, side=None, semantic=None):
    p = params(p)
    w, h = image.size
    src = np.asarray(image)
    if (
        not p["chroma_strength"]
        and not p["sigma_multiplier"]
        and (not p["sharpen_weight"] or not (p["fine_gain"] or p["coarse_gain"]))
    ):
        return image.copy(), dict(tiles=0, max_seam=0)
    # 串行处理，保留 64 像素邻域供两轮块匹配。分配失败时缩块重试。
    budget = psutil.virtual_memory().available
    side = side or max(128, min(1024, int(math.sqrt(budget / 1600)) // 16 * 16))
    if budget < w * h * 22:
        raise ValueError("内存不足以保持原分辨率，请释放内存后重试")
    out = np.zeros((h, w, 3), np.float32)
    weight = np.zeros((h, w), np.float32)
    while True:
        try:
            count = math.ceil(w / side) * math.ceil(h / side)
            n = 0
            for y, b, wy in segments(h, side):
                for x, r, wx in segments(w, side):
                    cancelled()
                    l, t = max(0, x - 64), max(0, y - 64)
                    rect = np.s_[t : b + 64, l : r + 64]
                    region = semantic[rect] if semantic is not None else None
                    tile = process(src[rect], sigma, p, cancelled, semantic=region)
                    win = wy[:, None] * wx
                    out[y:b, x:r] += tile[y - t : b - t, x - l : r - l] * win[..., None]
                    weight[y:b, x:r] += win
                    n += 1
                    progress(n, count)
            break
        except MemoryError:
            if side <= 128:
                raise
            side //= 2
            weight.fill(0)
            out.fill(0)
    cancelled()
    if weight.min() <= 0:
        raise ValueError("分块未完全覆盖画面")
    out /= weight[..., None]
    out[locked] = src[locked]
    seams = []
    for axis in (0, 1):
        a = np.swapaxes(out, 0, axis)
        s = np.swapaxes(src, 0, axis)
        for j in range(side, len(a), side):
            seams.append(float(np.mean(np.abs((a[j] - s[j]) - (a[j - 1] - s[j - 1])))))
    return Image.fromarray(np.rint(out.clip(0, 255)).astype(np.uint8)), dict(
        tiles=count,
        side=side,
        max_seam=max(seams, default=0),
        min_weight=float(weight.min()),
    )
