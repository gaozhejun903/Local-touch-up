"""在解码基准上选择样本，单独保留盲测区域。"""

import cv2
import numpy as np
from PIL import Image

from . import guard


def stats(rgb):
    y, cr, cb = cv2.split(cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb).astype(np.float32))
    g = cv2.magnitude(cv2.Sobel(y, -1, 1, 0), cv2.Sobel(y, -1, 0, 1)) / 8
    valid = (g < 5) & (y > 8) & (y < 247)

    def estimate(a, selected):
        h, w = (n // 2 * 2 for n in a.shape)
        s = selected[:h, :w].reshape(h // 2, 2, w // 2, 2).all(axis=(1, 3))
        if s.sum() < 32:
            return 0.0
        d = a[:h:2, :w] - a[1:h:2, :w]
        hh = ((d[:, 0::2] - d[:, 1::2]) / 2)[s]
        return round(float(np.median(np.abs(hh - np.median(hh))) / 0.6745), 3)

    sig = estimate(y, valid)
    return dict(
        mean=round(float(y.mean()), 2),
        luma_sigma=sig,
        chroma_sigma=(estimate(cr, valid) + estimate(cb, valid)) / 2,
        bands=[
            estimate(y, valid & (y >= lo) & (y < hi))
            for lo, hi in [(0, 64), (64, 160), (160, 256)]
        ],
        confidence="normal" if sig else "low",
        gradient=round(float(g.mean()), 3),
        contrast=round(float(y.std()), 3),
        high_frequency=round(float(cv2.Laplacian(y, -1).std()), 3),
        highlights=int((y >= 240).sum()),
    )


def choose(image, locked, points=()):
    w, h = image.size
    tw, th = min(512, w), min(512, h)

    def box(x, y):
        x, y = max(0, min(w - tw, int(x))), max(0, min(h - th, int(y)))
        return x, y, x + tw, y + th

    # 小图和狭长画面优先保留可独立验证的无重叠样本。
    if w * h < 2 * tw * th and max(w, h) >= 64:
        if w >= h:
            tw = w // 2
        else:
            th = h // 2
    boxes = {
        box(x, y)
        for y in np.linspace(0, h - th, min(18, h // 256 + 2))
        for x in np.linspace(0, w - tw, min(18, w // 256 + 2))
    }
    scores = {}
    for rect in sorted(boxes):
        x, y, r, b = rect
        if locked[y:b, x:r].any():
            continue
        a = np.asarray(image.crop(rect).resize((96, 96)))
        gray = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY).astype(np.float32)
        grad = cv2.magnitude(cv2.Sobel(gray, -1, 1, 0), cv2.Sobel(gray, -1, 0, 1))
        hf = cv2.Laplacian(gray, -1).std()
        scores[rect] = (
            -hf,
            grad.std() / (1 + grad.mean()),
            hf + gray.std() * 0.2,
            -gray.mean(),
            (gray > 235).mean(),
            cv2.cvtColor(a, cv2.COLOR_RGB2HSV)[:, :, 1].mean(),
        )
    chosen = []

    def add(rect, kind):
        x, y, r, b = rect
        if locked[y:b, x:r].any():
            return False
        for old in chosen:
            l, t, u, v = old["box"]
            if max(0, min(r, u) - max(x, l)) * max(0, min(b, v) - max(y, t)) > 0:
                return False
        piece = image.crop(rect)
        piece.info.clear()
        chosen.append(
            dict(
                id="T%02d" % (len(chosen) + 1),
                box=rect,
                kind=kind,
                stats=stats(np.asarray(piece)),
                png=guard.url(piece),
            )
        )
        return True

    for x, y in points[:5]:
        if not add(box(x * w - tw / 2, y * h - th / 2), "手选"):
            raise ValueError("手选切片与保护区或已有样本重叠")
    for i, kind in enumerate(("平滑", "边缘", "纹理", "暗部", "高光", "留出")):
        if len(chosen) >= 6:
            break
        for rect in sorted(scores, key=lambda k: scores[k][i], reverse=True):
            if add(rect, kind):
                break
    if not chosen:
        # 保护区使 512px 方块无处可放时，缩小读取范围，禁止插值。
        while not chosen and min(tw, th) > 8:
            tw, th = max(1, tw // 2), max(1, th // 2)
            for y in np.linspace(0, h - th, 8):
                for x in np.linspace(0, w - tw, 8):
                    if len(chosen) < 6:
                        add(box(x, y), "未锁定")
        if not chosen:
            raise ValueError("没有足够的未锁定样本区域，请缩小保护区")
    if len(chosen) > 1:
        chosen[-1]["kind"] = "留出"
    return chosen


def material(image, locked, samples):
    rgb = np.array(image)
    rgb[locked] = 0
    for s in samples:
        if s["kind"] == "留出":
            x, y, r, b = s["box"]
            rgb[y:b, x:r] = 0
    preview = Image.fromarray(rgb)
    preview.thumbnail((1536, 1536))
    return guard.url(preview)


def semantic_weights(image, model):
    # 可选 ADE20K 类别顺序的 SegFormer ONNX，低置信度保留统计权重。
    net = cv2.dnn.readNetFromONNX(str(model))
    a = np.asarray(image.resize((512, 512))).astype(np.float32) / 255
    a = (a - np.float32([0.485, 0.456, 0.406])) / np.float32([0.229, 0.224, 0.225])
    net.setInput(a.transpose(2, 0, 1)[None])
    logits = net.forward()[0]
    if logits.ndim != 3 or logits.shape[0] != 150:
        raise ValueError("需要 ADE20K 150 类分割模型")
    probs = np.exp(logits - logits.max(axis=0))
    probs /= probs.sum(axis=0)
    cats = probs.argmax(axis=0)
    field = np.where((probs.max(axis=0) > 0.7) & np.isin(cats, [2, 12, 21]), 0.25, 1.0)
    return cv2.resize(
        field.astype(np.float32), image.size, interpolation=cv2.INTER_LINEAR
    )
