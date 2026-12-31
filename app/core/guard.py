"""文件级基准、冻结选区和独立验收。"""

import base64
import hashlib
import io
import json
import os
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ExifTags, __version__ as pillow_version


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def describe(im, data):
    ex = im.getexif()
    bits = getattr(im, "bits", 8)
    if im.format == "PNG":
        bits = data[24]
    if im.format == "TIFF":
        bits = max(im.tag_v2.get(258, (8,)))
    icc = im.info.get("icc_profile")
    hdr = any(
        k in data
        for k in (
            b"hdrgm:",
            b"hdr-gain-map",
            b"urn:iso:std:iso:ts:21496",
            b"cICP",
            b"MPF\x00",
            b"gmAP",
        )
    )
    try:
        thumb = ex.get_ifd(ExifTags.IFD.IFD1)
        thumbnail = bool(513 in thumb or 273 in thumb)
    except (AttributeError, OSError, KeyError, TypeError, ValueError):
        thumbnail = None
    # 只在本地使用拍摄信息，避免将厂商自定义数据、序列号或 GPS 发给分析服务。
    sub = ex.get_ifd(34665)
    capture = {}
    for tag, key in ((34855, "iso"), (33434, "shutter_seconds"), (42036, "lens")):
        val = sub.get(tag, ex.get(tag))
        if val is not None:
            capture[key] = str(val)[:120]
    tables = getattr(im, "quantization", None)
    if tables and tables.get(0):
        capture["jpeg_luma_quant_mean"] = round(float(np.mean(tables[0])), 2)
    return dict(
        capture=capture,
        sha256=sha(data),
        decoder="Pillow " + pillow_version,
        format=im.format,
        size=list(im.size),
        mode=im.mode,
        bits=bits,
        orientation=ex.get(274, 1),
        dpi=[float(x) for x in im.info.get("dpi", ())] or None,
        icc_sha256=sha(icc) if icc else None,
        exif=bool(im.info.get("exif")),
        exif_fields=sorted(ex.keys()),
        exif_color_space=ex.get_ifd(34665).get(40961, ex.get(40961)),
        gps=34853 in ex,
        copyright=33432 in ex,
        xmp=bool(im.info.get("xmp")),
        thumbnail=thumbnail,
        hdr_or_aux=hdr,
        frames=getattr(im, "n_frames", 1),
        alpha="A" in im.getbands() or "transparency" in im.info,
    )


def png(image):
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


def url(image):
    return "data:image/png;base64," + base64.b64encode(png(image)).decode()


def mask_bytes(mask):
    return png(Image.fromarray(mask))


def frozen(mask):
    data = mask_bytes(mask)
    return {"mask_png": data, "mask_sha256": sha(data)}


def read_mask(data, size):
    with Image.open(io.BytesIO(data)) as im:
        if im.format != "PNG" or im.size != size or im.mode not in ("1", "L"):
            raise ValueError("请选择与原图等大的黑白二值 PNG 蒙版")
        arr = np.asarray(im.convert("L"))
        if ((arr != 0) & (arr != 255)).any():
            raise ValueError("授权蒙版只能包含纯黑和纯白")
        return arr == 255


def polygon(size, points):
    w, h = size
    if not 3 <= len(points) <= 8192:
        raise ValueError("请至少标出三个轮廓点")
    pts = [(round(float(x)), round(float(y))) for x, y in points]
    if any(x < 0 or y < 0 or x > w or y > h for x, y in pts):
        raise ValueError("轮廓超出照片")
    # 对每条非水平边计算整数扫描线交点，严格采用 x < 交点。
    rows = [[] for _ in range(h)]
    for (x, y), (u, v) in zip(pts, pts[-1:] + pts[:-1]):
        for j in range(min(y, v), max(y, v)):
            rows[j].append((u - x) * (j - y) / (v - y) + x)
    result = np.zeros((h, w), bool)
    for j, row in enumerate(rows):
        row.sort()
        for a, b in zip(row[::2], row[1::2]):
            result[j, int(np.ceil(a)) : int(np.ceil(b))] = True
    return result


def check_path(api, path):
    target = Path(path).resolve()
    for item in api.sources.values():
        src = item.get("path")
        if src and (
            Path(src) == target
            or (target.exists() and Path(src).exists() and target.samefile(src))
        ):
            raise ValueError("原片只读，请选择新的文件名")
    if target.exists():
        raise ValueError("文件已存在，请另存为新文件")
    if not target.parent.is_dir():
        raise ValueError("导出目录不存在")
    return target


def publish(tmp, target):
    # 同一文件系统，独占发布，避免用户确认后其他程序创建同名文件。
    if os.name == "nt":
        os.rename(tmp, target)
    else:
        os.link(tmp, target)


def metrics(a, b, mask):
    peaks = np.zeros(3, np.int16)
    absolute = squared = 0
    changed = np.zeros(mask.shape, bool)
    for start in range(0, len(mask), 128):
        r = slice(start, start + 128)
        delta = np.abs(a[r].astype(np.int16) - b[r])
        changed[r] = delta.any(axis=2)
        delta[mask[r]] = 0
        peaks = np.maximum(peaks, delta.max(axis=(0, 1)))
        absolute += int(delta.sum(dtype=np.int64))
        squared += int(np.square(delta, dtype=np.int32).sum(dtype=np.int64))
    n = int(mask.size - mask.sum())
    return dict(
        outside_pixels=n,
        outside_max_rgb=peaks.tolist(),
        outside_mae=absolute / (3 * n) if n else None,
        outside_mse=squared / (3 * n) if n else None,
    ), changed


def checklist(v, local):
    pending = "待人工复核"
    values = [
        v["source_unchanged"],
        v["size_identical"],
        v["size_identical"],
        pending,
        v["output"]["orientation"] == 1,
        v["output"]["bits"] == v["input"]["bits"] == 8,
        v["icc_identical"] if v["input"]["icc_sha256"] else "原片无 ICC，按 sRGB 输出",
        v["outside_changed_pixels"] == 0,
    ]
    values += [n == 0 for n in v.get("outside_max_rgb", [None] * 3)]
    values += [
        v.get("outside_mae") == 0,
        v.get("outside_mse") == 0,
        pending if v["input"]["alpha"] else "不适用",
        v["outside_changed_pixels"] == 0,
        v["outside_changed_pixels"] is not None,
    ]
    values += [pending if local else "独立全图步骤，按任务记录核对"] * 6
    values += [pending] * 4 + [
        "见 metadata_changes 和输入输出字段",
        pending if v["input"]["hdr_or_aux"] else "未检出已知标记",
        v["lossless_master"] and v["passed"],
        "已复读，观感待复核",
    ]
    labels = "原片哈希 宽 高 像素比例 方向 位深 ICC 越界像素 R G B MAE MSE Alpha 蒙版范围 包含边缘 重采样 全局调色 锐化 降噪 透视 整图重绘 接缝 材质 光影 几何与文字 元数据 HDR 母版 独立验收".split()
    return {
        f"{i:02d} {key}": value
        for i, (key, value) in enumerate(zip(labels, values, strict=True), 1)
    }


def export(api, iid, path, fmt, quality):
    target = check_path(api, path)
    root = api.root_of[iid]
    src = api.sources[root]
    original, mask = api.raw.get(root), api.write_masks.get(iid)
    task = api.meta[root].get("task")
    if task and iid == root:
        original, mask = api.raw[task["parent_id"]], api.global_masks[root]
    if (
        fmt.lower() not in ("jpg", "jpeg", "tif", "tiff")
        and target.suffix.lower() != "." + fmt.lower()
    ):
        raise ValueError("文件扩展名与导出格式不符")
    if fmt.lower() in ("jpg", "jpeg", "tif", "tiff") and target.suffix.lower() not in (
        (".jpg", ".jpeg") if fmt.lower() in ("jpg", "jpeg") else (".tif", ".tiff")
    ):
        raise ValueError("文件扩展名与导出格式不符")
    audit = target.with_name(target.name + ".audit")
    if audit.exists():
        raise ValueError("同名验收目录已存在，请更换文件名")
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".lr-") as td:
        tmp = Path(td) / target.name
        api._save_image(iid, str(tmp), fmt, quality)
        v = api._verify_export(iid, str(tmp), fmt)
        data = tmp.read_bytes()
        with Image.open(io.BytesIO(data)) as im:
            meta = describe(im, data)
            output = np.asarray(im.convert("RGB"))
        source = src["record"]
        unchanged = (
            file_sha(src["path"]) == source["sha256"] if src.get("path") else None
        )
        v.update(
            input=source,
            output=meta,
            source_unchanged=unchanged,
            scope=task["type"] if task and iid == root else "local",
            task=task,
            metadata_changes=[
                k
                for k in source
                if k not in ("sha256", "decoder") and source[k] != meta.get(k)
            ],
        )
        if unchanged is False:
            raise ValueError("原始文件已变化，请重新载入")
        if unchanged is None:
            v["notes"].append("仅核验载入时的字节，无法核验原文件路径")
        if meta["bits"] != 8 or meta["orientation"] != 1:
            v["reasons"].append("输出位深或方向不符")
        if source["exif_color_space"] == 1 and api._export_profile(iid) != "sRGB":
            v["notes"].append("源图 EXIF 色彩标记与 ICC 可能冲突，以嵌入 ICC 为准")
        bundle = Path(td) / "audit"
        bundle.mkdir()
        if original is not None and mask is not None and original.shape == output.shape:
            stats, changed = metrics(original, output, mask)
            v.update(stats)
            for name, bitmap in (("mask", mask), ("changed", changed)):
                content = mask_bytes(bitmap)
                (bundle / (name + ".png")).write_bytes(content)
                v[name + "_sha256"] = sha(content)
            box = Image.fromarray(mask).getbbox()
            if box:
                v["bbox"] = box
                preview = Image.fromarray(output).crop(box)
                preview.thumbnail((1600, 1600))
                preview.save(
                    bundle / "preview.png",
                    icc_profile=api.meta[root].get("color", {}).get("export_icc"),
                )
            if mask.any() and not changed.any():
                v["notes"].append("选区内无变化，请确认是否达到目标")
        if (
            v["lossless_master"]
            and iid in api.raw
            and not np.array_equal(output, api.raw[iid])
        ):
            v["reasons"].append("文件与已确认版本的像素不一致")
        v["passed"] = not v["reasons"]
        if original is not None and mask is not None and mask.all():
            v["notes"].append("可写范围为全图，没有可用于局部保护评估的选区外像素")
        v["checklist"] = checklist(v, v["scope"] == "local")
        if v.get("outside_pixels")==0:
            for k in list(v["checklist"]):
                if 8<=int(k[:2])<=13:
                    v["checklist"][k]="不适用，整图处理"
        v["layers"] = api.list_edits(iid).get("edits", [])
        v["layers"] = [e for e in v["layers"] if e["enabled"]]
        (bundle / "report.json").write_text(
            json.dumps(v, indent=2, ensure_ascii=False), encoding="utf8"
        )
        if not v["passed"] and v["lossless_master"]:
            # 不支持原生精度时隔离输出，保留旧 API 的诊断回执。
            if original is not None:
                return dict(
                    ok=False,
                    verification=v,
                    error="母版未通过校验，未发布：" + "；".join(v["reasons"]),
                )
            target = check_path(
                api, target.with_name(target.stem + "_未验收" + target.suffix)
            )
            audit = target.with_name(target.name + ".audit")
        os.rename(bundle, audit)
        try:
            publish(tmp, target)
        except Exception:
            os.rename(audit, bundle)
            raise
        return dict(
            ok=True,
            path=str(target),
            audit=str(audit),
            verification=v,
            color_profile=api._export_profile(iid),
        )
