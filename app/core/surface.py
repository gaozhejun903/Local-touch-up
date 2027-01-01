"""Local illumination and texture transfer for a projected colour cast on a continuous surface."""

import cv2
import numpy as np


def _lab(pixels):
    return cv2.cvtColor(pixels.astype(np.float32) / 255, cv2.COLOR_RGB2LAB)


def _smooth(data, weight, sx, sy):
    def blur(a):
        return cv2.GaussianBlur(
            a, (0, 0), sx, sigmaY=sy, borderType=cv2.BORDER_CONSTANT
        )

    return blur(data * weight) / np.maximum(1e-6, blur(weight))


def _endpoint(original, ref, mask, center, side):
    """Require a consistent colour on both sides of the selection at an end."""
    x = np.nonzero(mask.any(0))[0]
    reach = min(80, max(12, (x[-1] - x[0]) * 0.07))
    strip = np.abs(np.arange(mask.shape[1]) - x[side]) <= reach
    outer = ref & strip
    sample = original[outer]
    same = (np.linalg.norm(sample[:, 1:] - center[1:], axis=1) < 22) & (
        abs(sample[:, 0] - center[0]) < 16
    )
    if same.sum() < 128:
        return None
    anchor = np.median(sample[same], axis=0)
    if np.median(np.linalg.norm(sample[same] - anchor, axis=1)) > 10:
        return None
    inner = mask & strip
    keep = np.linalg.norm(original[inner] - anchor, axis=1) < 12
    if keep.sum() < 100 or keep.mean() < 0.15:
        return None
    return anchor, int(same.sum()), int(keep.sum())


def recover(base, filled, m, dist, ref):
    """The supplied material must have already passed the single-surface check.
    Use the patch for low-frequency lighting only. Preserve fine relief from
    the camera and avoid transporting foreign panel lines or cast shadows.
    """
    yy, xx = np.where(m)
    if len(yy) < 1024 or np.ptp(xx) < 96:
        return None
    piece = _lab(filled)
    center = np.median(piece[m], axis=0)
    original = _lab(base)
    # Do not offer this treatment for normal detail edits or similar colours.
    if np.mean(np.linalg.norm(original[m, 1:] - center[1:], axis=1) > 25) < 0.50:
        return None
    ends = [_endpoint(original, ref, m, center, i) for i in (0, -1)]
    if not any(ends):
        return None
    left, right = ends
    ramp = (xx - xx.min()) / np.ptp(xx)
    tone = (1 - ramp[:, None]) * (left or right)[0] + ramp[:, None] * (right or left)[0]
    y = original[:, :, 0]
    weight = m.astype(np.float32)
    # Separate fine texture, reflected light, and the broad return gradient.
    level = _smooth(y, weight, 2.0, 0.45)
    detail = (y - level).clip(-2.0, 2.0)
    interior = (m & (dist > 4)).astype(np.float32)
    relief = _smooth(detail, interior, 0.55, 2.8)
    # If relief persists across adjacent rows, keep its horizontal spacing.
    # Strong local edges from the projection itself have no weight.
    stable = interior / (1 + np.abs(cv2.Sobel(y, -1, 0, 1) / 10) ** 2)
    rib = (stable * detail).sum(0) / np.maximum(1, stable.sum(0))
    rib -= cv2.GaussianBlur(rib[None], (17, 1), 2.2)[0]
    rib = rib.clip(-0.55, 0.55)
    broad = _smooth(y, weight, 28, 20)[m]
    illumination = _smooth(piece[:, :, 0], weight, 24, 18)[m]
    shade = (illumination - np.median(illumination)).clip(-18, 18)
    light = (broad - np.median(broad)).clip(-15, 15)
    pixels = tone.copy()
    # Ambient light near the two long edges carries the colour of local reflections.
    ambient = _smooth(y, ref.astype(np.float32), 19, 19)
    bleed = (ambient[m] - 35).clip(-12, 12)
    # A vertical light profile gives the material some depth without copying
    # the projected graphic. Suppress narrow or unusually dark return shadows.
    depth = (yy - m.argmax(0)[xx]) / np.maximum(1, m.sum(0)[xx] - 1)
    pixels[:, 0] += 0.18 * shade + 0.22 * light + relief[m] + 2.55 * rib[xx]
    pixels[:, 0] += 1.7 - 8 * (depth - 0.4) ** 2
    distance = np.minimum(ramp if left else 1.0, 1 - ramp if right else 1.0)
    pixels[:, 0] -= distance * 3.5
    pixels[:, 1:] *= (0.77 - distance * 0.21)[:, None]
    pixels[:, 1:] += 0.03 * shade[:, None]
    # Retain part of the return hue, without spreading its panel joints.
    for channel in (1, 2):
        tint = _smooth(piece[:, :, channel], weight, 18, 15)[m]
        pixels[:, channel] += 0.27 * (tint - tone[:, channel]).clip(-14, 14)
    # The original profile across the rail and lower lip has real falloff.
    # Retain a soft shadow at the rim without mixing blue colour back in.
    edge = np.exp(-(dist[m] - 1) / 6)
    pixels[:, 0] += edge * (bleed * 0.24 - 3.8)
    rim = np.clip((np.minimum(broad, 63) - y[m] - 3) / 23, 0, 1) * np.clip(
        (10 - dist[m]) / 5, 0, 1
    )
    rim = rim * rim * (3 - 2 * rim)
    pixels[:, 0] = (1 - rim) * pixels[:, 0] + rim * y[m]
    # Recover the narrow contact shadow where the bright material meets
    # a dark surround. A soft profile avoids outlining a same-material edge.
    contact = (1 - np.abs(2 * rim - 1)) * np.clip(
        (tone[:, 0] - ambient[m] - 5) / 20, 0, 1
    )
    pixels[:, 0] -= contact * 7
    pixels[:, 1:] = (1 - rim[:, None]) * pixels[:, 1:] + rim[:, None] * original[
        m, 1:
    ] * 0.68
    agreement = np.linalg.norm(original[m] - tone, axis=1)
    fade = np.clip((agreement - 4) / 13, 0, 1)
    fade = fade * fade * (3 - 2 * fade)
    pixels = original[m] + fade[:, None] * (pixels - original[m])
    out = base.copy()
    rgb = cv2.cvtColor(pixels[None].astype(np.float32), cv2.COLOR_LAB2RGB)[0]
    out[m] = np.rint(rgb.clip(0, 1) * 255).astype(np.uint8)
    # Smooth the clipping contour inwards. The input to this filter contains
    # the original outside the mask and the replacement inside, never the blue cast.
    soften_area = (m | ref).astype(np.float32)
    softened = cv2.GaussianBlur(out * soften_area[..., None], (7, 7), 1.15)
    softened /= np.maximum(0.001, cv2.GaussianBlur(soften_area, (7, 7), 1.15))[
        ..., None
    ]
    edge_mix = np.clip((4 - dist[m]) / 2.5, 0, 1) * fade
    out[m] = np.rint(
        out[m] + (softened[m].astype(np.float32) - out[m]) * edge_mix[:, None]
    ).astype(np.uint8)
    # Blur may borrow the removed illumination from outside the selection.
    # Suppress only a residual pointing towards the dominant original cast.
    # Keep the shading of the contact edge and the colour of compatible trim.
    band = (dist[m] <= 7) & (fade > 0)
    old = base[m].astype(np.float32)
    chroma = old - old.mean(axis=1, keepdims=True)
    cast = np.median(chroma[dist[m] > 4], axis=0) if interior.any() else np.zeros(3)
    magnitude = np.linalg.norm(cast)
    if magnitude > 18 and band.any():
        axis = cast / magnitude
        boundary = out[m][band].astype(np.float32)
        excess = boundary - boundary.mean(axis=1, keepdims=True)
        similarity = (excess @ axis) / np.maximum(1, np.linalg.norm(excess, axis=1))
        # Do not neutralize the intended finish if it has the projected hue.
        target = np.median(rgb[dist[m] > 4], axis=0) * 255
        expected = max(3, float((target - target.mean()) @ axis))
        amount = np.clip((similarity - 0.65) / 0.28, 0, 1) * fade[band]
        excess_cast = np.maximum(0, excess @ axis - expected)
        boundary -= (amount * excess_cast)[:, None] * axis
        out[yy[band], xx[band]] = np.rint(boundary.clip(0, 255)).astype(np.uint8)
    out[yy[fade == 0], xx[fade == 0]] = base[yy[fade == 0], xx[fade == 0]]
    evidence = {
        name: {"lab": values[0].tolist(), "outside": values[1], "inside": values[2]}
        for name, values in zip(("left", "right"), ends)
        if values is not None
    }
    return out, evidence
