"""8-bit RGB PSD v1: raw channels, named raster layers, user masks and embedded ICC."""

from struct import pack
import numpy as np
from PIL import Image

from . import imaging


def block(data, alignment=1):
    return pack(">I", len(data)) + data + b"\0" * ((-len(data)) % alignment)


def write(api, image_id, path):
    root = api.root_of[image_id]
    if image_id not in api.raw:
        raise ValueError("PSD 工程需要原生 RGB 像素")
    w, h = api.images[root].size
    if max(w, h) > 30000:
        raise ValueError("尺寸超过 PSD v1 上限")
    color = api.meta[root]["color"]
    icc = color["export_icc"]
    resource = b"8BIM" + pack(">H", 1039) + b"\0\0" + block(icc, 2)
    enabled = api._version_enabled_ids(image_id) or set()
    edits = sorted(
        (e for e in api.edits.values() if e["root_id"] == root),
        key=lambda e: e["order"],
    )
    records, channels = [], []
    for idx, e in enumerate([None, *edits]):
        if e is None:
            x, y, r, b = 0, 0, w, h
            rgb = api.raw[root]
            label, visible = "原图", True
        else:
            x, y, r, b = e["bbox"]
            label, visible = e["label"], e["id"] in enabled
            rgb = e.get("native")
            if rgb is None:
                rgb = np.rint(e["rgb"]).astype(np.uint8)
                if color.get("working_converted"):
                    rgb = np.asarray(imaging.srgb_to_profile(Image.fromarray(rgb), icc))
        rect = pack(">4i", y, x, b, r)
        planes = [(k, rgb[:, :, k]) for k in range(3)]
        mask = b""
        if e is not None:
            planes.append((-2, np.rint(e["alpha"] * 255).astype(np.uint8)))
            mask = rect + b"\x00\x00\x00\x00"
        desc = rect + pack(">H", len(planes))
        for ident, plane in planes:
            desc += pack(">hI", ident, plane.size + 2)
            channels.append(plane)
        desc += b"8BIMnorm" + bytes([255, 1 if idx == 0 else 0, 0 if visible else 2, 0])
        ascii_name = (f"Edit {idx}" if idx else "Original").encode()
        name = bytes([len(ascii_name)]) + ascii_name
        name += b"\0" * ((-len(name)) % 4)
        unicode_name = label.encode("utf-16-be")
        extra = (
            block(mask)
            + block(b"")
            + name
            + b"8BIMluni"
            + block(pack(">I", len(unicode_name) // 2) + unicode_name, 4)
        )
        if not idx:
            extra += b"8BIMlspf" + block(pack(">I", 7))
        records.append(desc + block(extra))
    info = pack(">h", len(records)) + b"".join(records)
    size = len(info) + sum(p.size + 2 for p in channels)
    if size + 3 * w * h > 2**31 - 1024:
        raise ValueError("工程超过 PSD v1 容量，请改存图层工程")
    with path.open("xb") as f:
        f.write(
            pack(">4sH6xHIIHH", b"8BPS", 1, 3, h, w, 8, 3)
            + block(b"")
            + block(resource)
        )
        f.write(pack(">II", size + size % 2 + 8, size + size % 2) + info)
        for plane in channels:
            f.write(b"\0\0" + plane.tobytes())
        f.write(b"\0" * (size % 2) + block(b"") + b"\0\0")
        for plane in np.moveaxis(api.raw[image_id], 2, 0):
            f.write(plane.tobytes())
    with Image.open(path) as im:
        if not np.array_equal(np.asarray(im.convert("RGB")), api.raw[image_id]):
            raise ValueError("PSD 合并预览与当前版本不符")
