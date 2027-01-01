"""Mask-limited CPU correction of diffuse coloured light on near-neutral surfaces."""

import re
import time

import cv2
import numpy as np

from . import fusion


def ramp(x, low, high):
    t = np.clip((x - low) / (high - low), 0, 1)
    return t * t * (3 - 2 * t)


def dominant(rgb, eligible, target):
    if target != "auto":
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", target):
            raise ValueError("请选择反光颜色")
        sample = np.frombuffer(bytes.fromhex(target[1:]), np.uint8).astype(np.float32)
    else:
        if eligible.sum() < 16:
            raise ValueError("选区内没有明显的有色反光，请重新选区")
        samples = rgb[eligible]
        hue = cv2.cvtColor(samples[:, None], cv2.COLOR_RGB2HSV)[:, 0, 0]
        # Circular voting: cap the influence of small, highly saturated signs.
        weights = np.minimum(np.ptp(samples, axis=1), 90).astype(float)
        hist = np.bincount(hue, weights=weights, minlength=180)
        votes = sum(np.roll(hist, k) for k in range(-12, 13))
        peak = votes.argmax()
        if votes[peak] < weights.sum() * 0.42:
            raise ValueError("颜色过于分散，请指定反光颜色或缩小选区")
        sample = np.median(
            samples[np.abs((hue.astype(int) - peak + 90) % 180 - 90) <= 12], axis=0
        ).astype(np.float32)
    if np.ptp(sample) < 10:
        raise ValueError("请指定有色光，灰色无法确定方向")
    return (sample - sample.mean()) / np.linalg.norm(sample - sample.mean())


def hue_hex(axis):
    color = np.rint((axis - axis.min()) / np.ptp(axis) * 255).astype(int)
    return "#" + "".join(f"{v:02x}" for v in color)


def fringe(rgb, mask, axis, excluded, strength, dim, peaks):
    """Remove a narrow fringe while leaving edge luminance and structure intact."""
    level = rgb.mean(axis=2)
    chroma = rgb - level[..., None]
    amplitude = np.linalg.norm(chroma, axis=2)
    cosine = (chroma @ axis) / np.maximum(amplitude, 1)
    # Weakly tinted material can have exactly the same hue as the fringe.
    # Base the threshold on the detected peaks, not on hue alone.
    candidates = amplitude[peaks & (cosine > 0.85)] if peaks is not None else None
    signal = (
        float(np.percentile(candidates, 25))
        if candidates is not None and candidates.size
        else 0
    )
    match = ramp(cosine, 0.48, 0.85) * ramp(
        amplitude, max(3, signal * 0.2), max(16, signal * 0.45)
    )
    valid = (~mask | (match < 0.05)) & (level < 235)
    if excluded is not None:
        valid &= ~excluded

    # Estimate brightness of the clean transition, damp only local overshoot.
    def blur(a):
        return cv2.GaussianBlur(a, (0, 0), 3)

    mass = blur(valid.astype(np.float32))
    baseline = blur(valid * level) / np.maximum(mass, 0.001)
    peak = np.maximum(level - baseline - 6, 0) * ramp(mass, 0.04, 0.28)
    weight = match * mask * ramp(mass, 0.005, 0.09)
    if not (weight > 0.1).any():
        raise ValueError("选区内未找到匹配的细边颜色")
    # Keep a subdued amount of original colour on the outer transition.
    distance = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 5)
    residual = 1 - ramp(distance, 0, 3)
    # A single-pixel stroke has no interior in which to finish the transition.
    extent = blur(mask.astype(np.float32))
    retained = np.minimum(11 * residual, amplitude * 0.65) * ramp(extent, 0.12, 0.45)
    # Recover a little of the clean side's colour at similar brightness.
    # This avoids replacing a coloured outline with a grey stripe.
    clean = valid & (match < 0.05) & (amplitude < 58)
    support = blur(clean.astype(np.float32))
    local = blur(rgb * clean[..., None]) / np.maximum(support, 0.001)[..., None]
    luma = local.mean(axis=2)
    fraction = ramp(support, 0.01, 0.38) * (
        1 - ramp(np.abs(level - peak - luma), 8, 52)
    )
    tint = (local - luma[..., None]) * (fraction * 0.76)[..., None]
    delta = (chroma * (1 - retained / np.maximum(amplitude, 1))[..., None] - tint) * (
        strength / 100
    ) + peak[..., None] * (dim / 100)
    return delta * weight[..., None], valid & ~mask & (extent > 0)


def diffuse(level, chroma, span, mask, axis, excluded, strength, dim, check):
    # Estimate ambient cast and the diffuse light floor from a read-only ring.
    ring = (
        cv2.dilate(mask.astype("uint8"), np.ones((81, 81), np.uint8)).astype(bool)
        & ~mask
    )
    if excluded is not None:
        ring &= ~excluded
    ref = ring & (span <= 23) & (level > 15) & (level < 215) & (chroma @ axis < 10)
    if ref.sum() < 24:
        raise ValueError("周围缺少中性参考，请在反光周围保留一圈未选中的同类表面")
    ambient = np.median(chroma[ref], axis=0)
    floor = float(np.percentile(level[ref], 65))
    residual = chroma - ambient
    projection = residual @ axis
    cosine = projection / np.maximum(np.linalg.norm(residual, axis=2), 1)
    # Reject other colours and lamp cores. Local smoothing is normalized over
    # matching samples only, so holes and excluded pixels cannot tint neighbours.
    weight = (
        ramp(cosine, 0.65, 0.94) * ramp(projection, 6, 24) * (1 - ramp(level, 186, 229))
    )
    weight *= mask
    check()

    def blur(a):
        return cv2.GaussianBlur(a, (0, 0), 2.2)

    support = blur(weight)
    broad = blur(level * weight) / np.maximum(support, 0.001)
    excess = blur(projection * weight) / np.maximum(support, 0.001)
    weight *= ramp(support, 0.05, 0.4) * (1 - ramp(level - broad, 25, 64))
    distance = cv2.distanceTransform(mask.astype("uint8"), cv2.DIST_L2, 5)
    weight *= ramp(distance, 0, 3)
    if not np.any(weight > 0.05):
        raise ValueError("没有找到匹配的连续反光，请检查所选颜色")
    # Subtract only low-frequency light, retaining local luminance variations.
    light = np.maximum(0, broad - floor) * ramp(excess, 5, 55)
    light = np.minimum(light, excess * 1.45)
    light = np.minimum(light, level * 0.57) * (dim / 100)
    delta = (
        residual
        * (strength / 100)
        * (0.67 + 0.33 * ramp(projection, 18, 75))[..., None]
        + light[..., None]
    )
    return delta * weight[..., None], ref


def compare(base, mask, options, excluded, check):
    started = time.monotonic()
    fusion._memory_limit(mask.size, "spill")
    target = options.get("target", "auto")
    strength = int(options.get("strength", 94))
    dim = int(options.get("dim", 75))
    if not (0 <= strength <= 100 and 0 <= dim <= 100):
        raise ValueError("调节范围为 0 至 100")
    rgb = base.astype(np.float32)
    level = rgb.mean(axis=2)
    chroma = rgb - level[..., None]
    span = np.ptp(base, axis=2)
    eligible = mask & (span >= 18) & (level > 15) & (level < 215)
    fine = bool(options.get("fringe"))
    if fine and target == "auto":
        # A broad surface may dominate the histogram. Vote only at local
        # chroma peaks so a one-pixel coloured outline is not drowned out.
        allowed = (
            np.ones_like(span, np.float32)
            if excluded is None
            else (~excluded).astype(np.float32)
        )
        nearby_span = cv2.GaussianBlur(span * allowed, (0, 0), 3) / np.maximum(
            cv2.GaussianBlur(allowed, (0, 0), 3), 0.001
        )
        eligible &= span > nearby_span + 18
        if eligible.sum() < 16:
            raise ValueError("没有明显的窄色边，请手动指定颜色或重新选区")
    axis = dominant(base, eligible, target)
    check()
    if fine:
        correction, ref = fringe(
            rgb,
            mask,
            axis,
            excluded,
            strength,
            dim,
            eligible if target == "auto" else None,
        )
    else:
        correction, ref = diffuse(
            level, chroma, span, mask, axis, excluded, strength, dim, check
        )
    check()
    out = base.copy()
    out[mask] = np.clip(np.rint(rgb[mask] - correction[mask]), 0, 255).astype(np.uint8)
    changed = np.any(out != base, axis=2)
    heat = base // 3
    heat[changed] = [255, 165, 56]
    check()
    report = {
        "algorithm": "fringe-1" if fine else "spill-1",
        "options": {
            "mode": "spill",
            "fringe": fine,
            "target": target,
            "strength": strength,
            "dim": dim,
        },
        "detected": hue_hex(axis),
        "reference_pixels": int(ref.sum()),
        "elapsed_ms": round((time.monotonic() - started) * 1000),
        "warnings": [],
        "best": "S",
    }
    candidate = {
        "title": "细边去色" if fine else "反光与溢色",
        "output": out,
        "heat": heat,
        "changed": int(changed.sum()),
        "transition": 3,
    }
    return {"S": candidate}, report, ref


def nearby(before, after, mask):
    """Read-only clue for a follow-up selection, never a proposed write mask."""
    if not mask.any() or mask.all():
        return None
    x, y, r, b = fusion.context(mask)
    # Bound the cost of the advisory scan independently of the edit resolution.
    step = max(1, int(np.ceil(max(r - x, b - y) / 1600)))
    region = np.s_[y:b:step, x:r:step]
    old = before[region].astype(np.uint8)
    new = after[region]
    cut = mask[region]
    saturated = cut & (np.ptp(old, axis=2) >= 45)
    if saturated.sum() < max(40, 0.035 * cut.sum()):
        return None
    samples = old[saturated].astype(np.float32)
    current = new[saturated].astype(np.float32)
    delta = samples - current
    removed = np.linalg.norm(delta - delta.mean(axis=1, keepdims=True), axis=1) > 38
    if removed.sum() < max(32, 0.025 * cut.sum()):
        return None
    saturated[saturated] = removed
    try:
        axis = dominant(old, saturated, "auto")
    except ValueError:
        return None
    radius = max(1, 96 // step)
    ring = (
        cv2.dilate(
            cut.astype(np.uint8), np.ones((2 * radius + 1,) * 2, np.uint8)
        ).astype(bool)
        & ~cut
    )
    valid = ring & (np.ptp(new, axis=2) > 40)
    if not valid.any():
        return None
    colors = new[valid].astype(np.float32)
    chroma = colors - colors.mean(axis=1, keepdims=True)
    valid[valid] = (chroma @ axis > 0.94 * np.linalg.norm(chroma, axis=1)) & (
        colors.max(axis=1) < 225
    )
    # Erode flecks, narrow outlines and isolated lights before counting clusters.
    blobs = cv2.erode(valid.astype(np.uint8), np.ones((3, 3), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(blobs)
    if len(stats) < 2 or stats[1:, cv2.CC_STAT_AREA].max() < max(18, 350 / step**2):
        return None
    return hue_hex(axis)
