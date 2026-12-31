"""Recover an Adobe patch's original pixel grid without resampling the base."""

import cv2
import numpy as np
from PIL import Image


def place(base, patch, writable, *, cloud=False):
    w, h = base.size
    a, b = patch.size
    info = {
        "input_size": [a, b],
        "target_size": [w, h],
        "offset": [0, 0],
        "scaled": False,
    }
    if (a, b) == (w, h):
        return patch, info
    if not writable.any() or writable.shape != (h, w):
        raise ValueError("补丁选区无效")
    if max(abs(a - w), abs(b - h)) > 8:
        # A user's file is never silently resized. A known cloud return may be
        # higher-resolution, so use uniform scale plus centered guard pixels.
        if not cloud or abs(a * h / (w * b) - 1) > 0.015 or not (0.5 <= w / a <= 2):
            raise ValueError(f"回传 {a}×{b} 与参考 {w}×{h} 不符，超出自动对齐范围")
        scale = min(w / a, h / b)
        a, b = round(a * scale), round(b * scale)
        if max(abs(a - w), abs(b - h)) > 8:
            raise ValueError("云端素材比例差异过大，请使用原尺寸裁片")
        patch = patch.resize((a, b), Image.Resampling.LANCZOS)
        info.update(scaled=True, scale=scale)
    # Fit only on the immutable reference pixels. Ambiguous matches use T0.
    x0, y0 = (w - a) // 2, (h - b) // 2
    left, top, right, bottom = Image.fromarray(writable).getbbox()
    orig = np.asarray(base.convert("L"), dtype=np.float32)
    src = np.asarray(patch.convert("L"), dtype=np.float32)
    available = ~writable
    yy, xx = np.where(available & (np.abs(cv2.Laplacian(orig, -1)) > 5))
    stride = max(1, len(xx) // 12000)
    yy, xx = yy[::stride], xx[::stride]
    candidates = []
    for y in range(min(0, h - b), max(0, h - b) + 1):
        for x in range(min(0, w - a), max(0, w - a) + 1):
            ok = (xx >= x) & (yy >= y) & (xx < x + a) & (yy < y + b)
            if ok.sum() < 64:
                continue
            scores = np.abs(orig[yy[ok], xx[ok]] - src[yy[ok] - y, xx[ok] - x])
            candidates.append((float(np.mean(np.minimum(scores, 40))), x, y))
    x, y = x0, y0
    if candidates:
        best = min(candidates)
        baseline = next((c[0] for c in candidates if c[1:] == (x0, y0)), None)
        if baseline is not None and best[0] < baseline * 0.90 and best[0] < 16:
            _, x, y = best
        info["reference_error"] = round(best[0], 3)
        if info["scaled"] and best[0] > 24:
            raise ValueError("云端补丁与参考区无法可靠对齐，已拒绝合成")
    if x > left or y > top or x + a < right or y + b < bottom:
        raise ValueError("回传裁片未覆盖完整授权区，禁止补黑或拉伸，请重新导出")
    out = base.copy()
    out.paste(patch, (x, y))
    info["offset"] = [x, y]
    info["note"] = (
        f"回传 {patch.width}×{patch.height} 对齐至 {w}×{h}，偏移 ({x}, {y}) px"
    )
    if info["scaled"]:
        info["note"] = (
            f"仅等比缩放云端补丁 {info['input_size'][0]}×{info['input_size'][1]}。"
            + info["note"]
        )
    return out, info
