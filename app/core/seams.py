"""Local seam diagnostics. Scores never authorize pixels or replace export gates."""

import math

import cv2
import numpy as np

WEIGHTS = {"color": 0.35, "gradient": 0.25, "structure": 0.25, "texture": 0.15}
EPS = 1e-6


def delta_e00(a, b):
    """CIEDE2000 with unit parametric factors, input CIELAB (L in 0..100)."""
    l1, a1, b1 = np.moveaxis(np.asarray(a, dtype=np.float64), -1, 0)
    l2, a2, b2 = np.moveaxis(np.asarray(b, dtype=np.float64), -1, 0)
    chroma = (np.hypot(a1, b1) + np.hypot(a2, b2)) / 2
    g = 0.5 * (1 - np.sqrt(chroma**7 / (chroma**7 + 25**7)))
    x1, x2 = a1 * (1 + g), a2 * (1 + g)
    c1, c2 = np.hypot(x1, b1), np.hypot(x2, b2)
    h1, h2 = np.degrees(np.arctan2(b1, x1)) % 360, np.degrees(np.arctan2(b2, x2)) % 360
    dh = h2 - h1
    zero = c1 * c2 == 0
    hsum = h1 + h2
    h = np.where(
        zero,
        hsum,
        np.where(
            np.abs(dh) <= 180,
            hsum / 2,
            np.where(hsum < 360, (hsum + 360) / 2, (hsum - 360) / 2),
        ),
    )
    dh = np.where(
        zero, 0, np.where(dh > 180, dh - 360, np.where(dh < -180, dh + 360, dh))
    )
    c = (c1 + c2) / 2
    z = ((l1 + l2) / 2 - 50) ** 2
    t = (
        1
        - 0.17 * np.cos(np.radians(h - 30))
        + 0.24 * np.cos(np.radians(2 * h))
        + 0.32 * np.cos(np.radians(3 * h + 6))
        - 0.20 * np.cos(np.radians(4 * h - 63))
    )
    dl = (l2 - l1) / (1 + 0.015 * z / np.sqrt(20 + z))
    dc = (c2 - c1) / (1 + 0.045 * c)
    dH = 2 * np.sqrt(c1 * c2) * np.sin(np.radians(dh / 2)) / (1 + 0.015 * c * t)
    rt = (
        -2
        * np.sqrt(c**7 / (c**7 + 25**7))
        * np.sin(np.radians(60 * np.exp(-(((h - 275) / 25) ** 2))))
    )
    return np.sqrt(np.maximum(0, dl**2 + dc**2 + dH**2 + rt * dc * dH))


def _lab(rgb):
    return cv2.cvtColor(rgb.astype(np.float32) / 255, cv2.COLOR_RGB2LAB)


def material_samples(base, src, ref, core):
    """Conservative colour and brightness gate, common to all candidates."""
    if not ref.any() or not core.any():
        return np.zeros_like(ref)
    pixels = src[core]
    # Cap the median sample cost for a very large core.
    sample = _lab(pixels[:: max(1, len(pixels) // 10000)][None, :, :])[0]
    center = np.median(sample, axis=0)
    outside = _lab(base[ref][None, :, :])[0]
    ok = (np.abs(outside[:, 0] - center[0]) <= 28) & (
        np.linalg.norm(outside[:, 1:] - center[1:], axis=1) <= 21
    )
    result = np.zeros_like(ref)
    result[ref] = ok
    return result


def enough_blocks(flat):
    if flat.sum() < 1024:
        return False
    yy, xx = np.where(flat)
    cells = (yy // 16) * ((flat.shape[1] + 15) // 16) + xx // 16
    return np.count_nonzero(np.bincount(cells) >= 32) >= 4


def _noise(gray, valid):
    # Compare only flat, unclipped blocks. No estimate is different from silence.
    y = gray.astype(np.float32)
    grad = cv2.magnitude(cv2.Sobel(y, -1, 1, 0), cv2.Sobel(y, -1, 0, 1)) / 8
    smooth = valid & (grad < 5) & (y > 12) & (y < 237)
    noise = None
    if enough_blocks(smooth):
        high = cv2.Laplacian(y, -1)[smooth]
        noise = float(
            np.median(np.abs(high - np.median(high))) / (0.67449 * math.sqrt(20))
        )
    details = grad[valid & (grad > 6) & (grad < 36)]
    sharp = float(np.percentile(details, 75)) if len(details) > 256 else None
    return noise, sharp


def _edges(rgb):
    return cv2.Canny(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), 45, 115)


def _lines(edges, mask, ref):
    """Track only long edges with evidence outside and inside the repair."""
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180, 24, minLineLength=28, maxLineGap=3)
    if lines is None:
        return []
    tracks = []
    h, w = mask.shape
    for x, y, r, b in lines.reshape(-1, 4)[:160]:
        length = math.hypot(r - x, b - y)
        t = np.arange(0, length, 1.0)
        dx, dy = (r - x) / length, (b - y) / length
        xx = np.rint(x + t * dx).astype(int)
        yy = np.rint(y + t * dy).astype(int)
        if np.count_nonzero(ref[yy, xx]) < 6 or not mask[yy, xx].any():
            continue
        inside = mask[yy, xx]
        if inside.sum() < 8 or not np.any(np.diff(inside)):
            continue
        cross = np.flatnonzero(np.diff(inside))
        # Limit the measurement to the two ends of each crossing, not the entire subject.
        dist = np.minimum.reduce([np.abs(t - i) for i in cross[:12]])
        use = inside & (dist <= 28)
        if use.sum() < 8:
            continue
        off = np.arange(-6, 7)[None, :]
        sx = np.rint(xx[use, None] - dy * off).astype(int).clip(0, w - 1)
        sy = np.rint(yy[use, None] + dx * off).astype(int).clip(0, h - 1)
        old = edges[sy, sx] > 0
        if old[:, 5:8].any(axis=1).mean() < 0.70:
            continue
        tracks.append((sy, sx, old, t[use]))
    return tracks


def _structure(tracks, out):
    if not tracks:
        return None
    edges = _edges(out)
    results = []
    offsets = np.arange(-6, 7)
    for sy, sx, old, t in tracks:
        new = edges[sy, sx] > 0
        near = new[:, 5:8].any(axis=1)
        lost = not new.any(axis=1).mean() >= 0.60
        # A new parallel track must persist alongside the old one, not be a pre-existing pair.
        novel = new & ~cv2.dilate(
            old.astype(np.uint8), np.ones((1, 3), np.uint8)
        ).astype(bool)
        doubled = bool(
            (novel & near[:, None]).sum(axis=0).max() >= max(6, len(t) * 0.45)
        )

        def positions(edge):
            return offsets[np.argmin(np.where(edge, np.abs(offsets), 100), axis=1)]

        good = old.any(axis=1) & new.any(axis=1)
        angle = shift = None
        if good.sum() >= 6 and np.ptp(t[good]) >= 6:
            diff = positions(new)[good] - positions(old)[good]
            shift = float(np.median(abs(diff)))
            angle = abs(math.degrees(math.atan(float(np.polyfit(t[good], diff, 1)[0]))))
        results.append(
            {
                "offset": shift,
                "angle": angle,
                "double": doubled,
                "lost": lost,
                "x": int(sx[0, 6]),
                "y": int(sy[0, 6]),
            }
        )
    return results


def _run(values, n=8):
    if len(values) < n:
        return 0.0
    return float(
        np.max(np.min(np.lib.stride_tricks.sliding_window_view(values, n), axis=1))
    )


class Boundary:
    """Build a common sampling grid once per frozen crop, reused for every variant."""

    def __init__(self, base, src, mask, ref, dist):
        self.base = base
        self.mask = mask
        self.strip = mask & (dist <= 16)
        self.core = mask & (dist >= max(1, float(dist.max()) * 0.55))
        self.goal = np.abs(src[self.core].astype(np.float32) - base[self.core]).mean()
        self.src = src
        self.texture_ref = material_samples(base, src, ref, self.core)
        self.noise = _noise(cv2.cvtColor(base, cv2.COLOR_RGB2GRAY), self.texture_ref)
        self.tracks = _lines(_edges(base), mask, ref)
        self.segments = []
        self.coverage = 0.0
        self.unavailable = ["上", "下", "左", "右"]
        self.valid = False
        h, w = mask.shape
        contours, _ = cv2.findContours(
            mask.astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE
        )
        # Short boundary runs, including internal holes. Bound pathological masks.
        total = sum(map(len, contours))
        if not ref.any() or not total or total > 100000:
            return
        points = np.concatenate(contours, axis=0).reshape(-1, 2)
        start = 0
        for line in contours:
            for j in range(0, len(line), 24):
                self.segments.append(slice(start + j, start + min(len(line), j + 24)))
            start += len(line)
        x, y = points.T
        normal = cv2.GaussianBlur(mask.astype(np.float32), (5, 5), 1)
        nx, ny = cv2.Sobel(normal, -1, 1, 0)[y, x], cv2.Sobel(normal, -1, 0, 1)[y, x]
        norm = np.maximum(EPS, np.hypot(nx, ny))
        depths = np.array([-4, -2, -1, 0, 1, 2, 4, 8, 16], np.float32)
        xx = np.rint(x[:, None] + depths * (nx / norm)[:, None]).astype(int)
        yy = np.rint(y[:, None] + depths * (ny / norm)[:, None]).astype(int)
        ok = (xx >= 0) & (xx < w) & (yy >= 0) & (yy < h)
        xx = xx.clip(0, w - 1)
        yy = yy.clip(0, h - 1)
        outside = (ref[yy[:, :3], xx[:, :3]] & ok[:, :3]).all(axis=1)
        inside = np.logical_and.accumulate(
            mask[yy[:, 3:], xx[:, 3:]] & ok[:, 3:], axis=1
        )
        directions = {
            "上": ny > np.abs(nx),
            "下": -ny > np.abs(nx),
            "左": nx >= np.abs(ny),
            "右": -nx >= np.abs(ny),
        }
        self.unavailable = [
            name
            for name, indices in directions.items()
            if (outside & indices).sum() < 6
        ]
        self.lookup = (yy, xx)
        bg = _lab(base)[yy, xx]
        self.depths = depths[3:]
        slope = (bg[:, 2] - bg[:, 0]) / 3
        # Reject external material breaks. Do not extrapolate long noisy trends.
        smooth = (
            outside
            & (np.linalg.norm(slope, axis=1) < 4)
            & (np.linalg.norm(bg[:, 2] - bg[:, 1], axis=1) < 8)
        )
        # Never penalize a material boundary already present in the original as a flat seam.
        split = np.linalg.norm(bg[:, 3:6] - bg[:, 2:3], axis=2)
        natural = ((split[:, 0] > 12) | (split[:, 1] > 18)) & (split[:, 2] > 15)
        smooth &= ~natural
        self.coverage = float(smooth.mean())
        self.use = inside & smooth[:, None]
        self.pred = (
            bg[:, 2:3]
            + slope[:, None, :] * np.minimum(5, self.depths + 1)[None, :, None]
        )
        self.slope = slope[:, 0, None]
        self.threshold = np.maximum(
            1.0, 3 * np.abs(bg[:, 2, 0] - bg[:, 1, 0] - slope[:, 0])
        )
        self.valid = True

    def evaluate(self, out):
        changed = int(np.any(self.base != out, axis=2).sum())
        core = out[self.core].astype(np.float32)
        change = float(np.abs(core - self.base[self.core]).mean())
        residual = float(np.abs(core - self.src[self.core]).mean())
        reasons = []
        if not changed or change < 0.05 * self.goal:
            reasons.append("目标区没有有效变化")
        if self.goal > 6 and residual > self.goal * 0.75:
            reasons.append("核心区可能有原影回流")
        if self.coverage < 0.60:
            reasons.append("可评平滑边界不足 60%")
        if self.unavailable:
            reasons.append("缺少有效参考方向 " + "/".join(self.unavailable))
        heat = out.copy()
        heat[self.strip] //= 3
        rows = []
        if self.valid:
            yy, xx = self.lookup
            actual = _lab(out)[yy, xx]
            de = delta_e00(actual[:, 3:], self.pred)
            slope = (
                np.diff(actual[:, 2:, 0], axis=1)
                / np.diff(np.r_[-1, self.depths])[None, :]
            )
            err = np.abs(slope - self.slope)
            jump = np.where(self.use, err / self.threshold[:, None], 0).max(axis=1)
            # ΔE is short-range, gradient also checks the second step further in.
            short = np.where(self.use[:, :4], de[:, :4], 0)
            peak = np.maximum(short.max(axis=1) / 5, jump)
            pixels = np.zeros(self.mask.shape, np.float32)
            good = self.use
            np.maximum.at(
                pixels,
                (yy[:, 3:][good], xx[:, 3:][good]),
                np.maximum(err / 3, de / 5)[good],
            )
            pixels = cv2.dilate(pixels, np.ones((3, 3), np.uint8))
            heat[self.strip] = cv2.applyColorMap(
                np.minimum(255, pixels * 145).astype(np.uint8), cv2.COLORMAP_INFERNO
            )[..., ::-1][self.strip]
            for sl in self.segments:
                valid = self.use[sl, :4]
                if np.count_nonzero(valid[:, 0]) < 6:
                    continue
                mid, p95 = np.percentile(short[sl][valid], [50, 95])
                i = sl.start + int(peak[sl].argmax())
                run = _run(jump[sl])
                rows.append(
                    {
                        "x": int(xx[i, 3]),
                        "y": int(yy[i, 3]),
                        "median": round(float(mid), 3),
                        "p95": round(float(p95), 3),
                        "gradient": round(run, 3),
                        "cost": round(max(float(mid) / 2, float(p95) / 5, run), 3),
                    }
                )
        rows.sort(key=lambda row: row["cost"], reverse=True)
        costs = {}
        if rows:
            costs["color"] = max(max(v["median"] / 2, v["p95"] / 5) for v in rows)
            costs["gradient"] = max(v["gradient"] for v in rows)
            if costs["color"] > 1:
                reasons.append("局部色差超过参考阈值")
            if costs["gradient"] > 1:
                reasons.append("检测到连续亮度跳变")
        else:
            reasons.append("无可信平滑段")
        tracks = _structure(self.tracks, out)
        if tracks:
            offsets = [t["offset"] for t in tracks if t["offset"] is not None]
            angles = [t["angle"] for t in tracks if t["angle"] is not None]
            doubled = any(t["double"] for t in tracks)
            lost = any(t["lost"] for t in tracks)
            if doubled:
                reasons.append("新增平行双边")
            if lost or len(offsets) != len(tracks):
                reasons.append("关键结构无法验证")
            if max(offsets, default=0) > 1:
                reasons.append("结构偏移超过 1 px")
            if max(angles, default=0) > 3:
                reasons.append("结构角度变化超过 3°")
            costs["structure"] = max(
                max(offsets, default=0),
                max(angles, default=0) / 3,
                3 if doubled or lost else 0,
            )
            for t in tracks:
                if t["double"] or t["lost"] or (t["offset"] or 0) > 1:
                    cv2.circle(heat, (t["x"], t["y"]), 7, (255, 55, 61), 2)
        stats = _noise(cv2.cvtColor(out, cv2.COLOR_RGB2GRAY), self.core)
        ratios = [
            v / u if u is not None and v is not None and u > 0.2 else None
            for u, v in zip(self.noise, stats)
        ]
        texture = [
            abs(math.log(max(0.001, v))) / math.log(1.25)
            for v in ratios
            if v is not None
        ]
        if texture:
            costs["texture"] = max(texture)
            if max(texture) > 1:
                reasons.append("纹理差异偏大")
        sides = {}
        for side in ("left", "right"):
            if rows:
                split = (min(v["x"] for v in rows) + max(v["x"] for v in rows)) / 2
                vals = [v["p95"] for v in rows if (v["x"] <= split) == (side == "left")]
                sides[side] = max(vals, default=None)
        return {
            "score": None,
            "coverage": round(self.coverage, 3),
            "worst": [[v["cost"], v["x"], v["y"]] for v in rows[:6]]
            or [
                [3, t["x"], t["y"]]
                for t in (tracks or [])
                if t["double"] or t["lost"] or (t["offset"] or 0) > 1
            ][:6],
            "segments": rows[:16],
            "missing_directions": self.unavailable,
            "sides": sides,
            "changed": changed,
            "noise_ratio": ratios[0],
            "sharpness_ratio": ratios[1],
            "structure": (tracks or [])[:24],
            "costs": {k: round(min(3, v), 4) for k, v in costs.items()},
            "review": bool(reasons),
            "reasons": reasons,
            "core_change": round(change, 3),
            "core_residual": round(residual, 3),
        }, heat


def score_all(choices):
    common = set(WEIGHTS)
    for v in choices.values():
        common.intersection_update(v["costs"])
    total = sum(WEIGHTS[k] for k in common)
    for v in choices.values():
        v["score"] = None
        v["missing"] = [k for k in WEIGHTS if k not in common]
        if total and "color" in common and v["coverage"] >= 0.6:
            v["score"] = round(
                sum(WEIGHTS[k] * v["costs"][k] for k in common) / total, 4
            )
    eligible = [
        k for k, v in choices.items() if v["score"] is not None and not v["review"]
    ]
    if not eligible:
        return None
    lowest = min(choices[k]["score"] for k in eligible)
    return min(
        (k for k in eligible if choices[k]["score"] - lowest < 0.05),
        key=lambda k: choices[k]["changed"],
    )
