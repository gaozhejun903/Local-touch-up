"""Adobe image_instruct_edit is a remote material source, not a desktop COM host."""

import io

import numpy as np
from PIL import Image

from . import fusion, guard, imaging, photoshop, placement, providers


def generate(base, mask, instruction, work, number, cancel, progress, assume_srgb):
    box = fusion.context(mask, 128)
    x, y, r, b = box
    if (r - x) * (b - y) > 7500000:
        raise ValueError("裁片超过 750 万像素，请缩小选区")
    crop = base.crop(box)
    cut = mask[y:b, x:r]
    data, request = providers.adobe_patch(crop, cut, instruction, cancel, progress)
    path = work / f"round{number}-adobe-return.png"
    path.write_bytes(data)
    with Image.open(io.BytesIO(data)) as im:
        if im.format != "PNG" or im.width * im.height > 20000000:
            raise ValueError("Adobe 返回格式或尺寸不受支持")
        rec = guard.describe(im, data)
        if (
            rec["bits"] != 8
            or rec["mode"] != "RGB"
            or rec["frames"] != 1
            or rec["orientation"] != 1
            or rec["hdr_or_aux"]
        ):
            raise ValueError("Adobe 补丁需为原方向的 8 位 RGB 单帧 PNG")
        patch, color = imaging._prepare_rgb_with_color(im)
    if color.get("note") or not (color.get("icc") or assume_srgb):
        raise ValueError(f"未确认补丁色彩空间，请检查回传文件 {path}")
    patch, grid = placement.place(crop, patch, cut, cloud=True)
    material = np.array(base)
    material[y:b, x:r] = np.asarray(patch)
    aligned = work / f"round{number}-aligned.png"
    aligned.write_bytes(guard.png(patch))
    return {
        "round": number,
        "patch_path": str(path),
        "patch_sha256": guard.sha(data),
        "material_path": str(aligned),
        "box": list(box),
        "mode": "adobe_cloud",
        "tiles": 1,
        "crop_side": max(crop.size),
        "material": material,
        "cloud": {
            "request_id": request,
            "placement": grid,
            "untagged": not bool(color.get("icc")),
        },
    }


def blend(base, patch, mask, params, excluded, check):
    """Select a local, mask-limited candidate for independent visual review."""
    x, y, r, b = patch["box"]
    roi = np.s_[y:b, x:r]
    original = base[roi]
    source = patch["material"][roi]
    cut = mask[roi]
    width = params["feather_width"]
    key = None
    if params.get("light_shadow"):
        alpha, width = photoshop.inward_alpha(cut, width)
        adjusted, alpha, info = photoshop.shadow_blend(
            original, source, cut, alpha, width, params["color_match"]
        )
        if info["regions"]:
            choice = (
                np.rint(original * (1 - alpha[..., None]) + adjusted * alpha[..., None])
                .clip(0, 255)
                .astype(np.uint8)
            )
            key = "shadow"
    if not key:
        choices, report, _ = fusion.compare(
            original,
            source,
            cut,
            {"mode": "smart", "grainMatch": True, "width": width},
            (x, y),
            excluded[roi] if excluded is not None else None,
            check,
        )
        key = next(
            (
                k
                for k in ("N+", "N", report["best"], "H", "A")
                if k in choices and choices[k]["changed"]
            ),
            None,
        )
        if not key:
            raise ValueError("远程补丁未产生可用变化，请检查选区")
        choice = choices[key]["output"]
    out = base.copy()
    out[roi][cut] = choice[cut]
    return {
        "fused": out,
        "params": params,
        "photoshop": {"backend": "adobe_cloud", "candidate": key, **patch["cloud"]},
    }
