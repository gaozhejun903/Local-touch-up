"""本地工作区：授权蒙版、外部补丁、工程归档与独立全图版本。"""

import base64
import io
import json
import tempfile
import uuid
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from . import guard, imaging


def runtime():
    from .config import get_config_dir

    folder = get_config_dir()
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def safe(fn):
    # pywebview 从位置参数生成 JS 签名。
    import functools

    @functools.wraps(fn)
    def run(self, *args, **kwargs):
        try:
            return fn(self, *args, **kwargs)
        except Exception as exc:
            return dict(
                ok=False,
                error=str(exc) or "操作失败",
                code=getattr(exc, "code", "failed"),
            )

    import inspect

    run.__signature__ = inspect.signature(fn)
    return run


class Workspace:
    def _choose(self, suffix, save=False, label="LocalRetouch"):
        window, error = self._first_window()
        if not window:
            raise ValueError(error)
        kinds = self._dialog_types(save)
        args = dict(file_types=(f"LocalRetouch (*.{suffix})",))
        if save:
            args["save_filename"] = label + "." + suffix
        path = self._extract_dialog_path(
            window.create_file_dialog(kinds[int(save)], **args)
        )
        if not path:
            raise ValueError("已取消")
        return (
            path + "." + suffix
            if save and not path.lower().endswith("." + suffix)
            else path
        )

    @safe
    def original_preview(self, image_id):
        return dict(ok=True, preview=guard.url(self.images[image_id]))

    @safe
    def choose_mask(self, image_id):
        data = Path(self._choose("png")).read_bytes()
        mask = guard.read_mask(data, self.images[image_id].size)
        return dict(
            ok=True,
            binary=base64.b64encode(guard.mask_bytes(mask)).decode(),
            pixels=int(mask.sum()),
        )

    @safe
    def mask_details(self, image_id, spec, save=False):
        size = self.images[image_id].size
        mask = imaging.rasterize_mask(size, spec)
        if not mask.any():
            raise ValueError("可写区域为空")
        data = guard.mask_bytes(mask)
        if save:
            path = guard.check_path(self, self._choose("png", True, "授权蒙版"))
            with path.open("xb") as stream:
                stream.write(data)
        overlay = Image.new("RGBA", size, (15, 134, 255, 0))
        overlay.putalpha(Image.fromarray(mask.astype(np.uint8) * 126))
        if spec.get("protect"):
            lock=imaging.rasterize_mask(size,spec["protect"])
            overlay.paste((255,145,40,165),mask=Image.fromarray(lock))
        overlay.thumbnail((1800, 1800))
        return dict(
            ok=True,
            pixels=int(mask.sum()),
            preview=guard.url(overlay),
            sha256=guard.sha(data),
            bbox=Image.fromarray(mask).getbbox(),
        )

    @safe
    def choose_patch(self, image_id):
        path = self._choose("png;*.tif;*.tiff;*.jpg;*.jpeg")
        return self._register_patch(image_id, path)

    def _register_patch(self, image_id, path):
        data = Path(path).read_bytes()
        with Image.open(io.BytesIO(data)) as im:
            rec = guard.describe(im, data)
            if (
                rec["bits"] != 8
                or rec["mode"] != "RGB"
                or rec["frames"] != 1
                or rec["hdr_or_aux"]
            ):
                raise ValueError("补丁需为单帧 8 位 RGB")
            img, color = imaging._prepare_rgb_with_color(im)
        token = uuid.uuid4().hex
        self._patches = {token: (image_id, img, color, rec)}
        return dict(
            ok=True,
            token=token,
            size=img.size,
            profile=color["display_name"],
            tagged=bool(color["icc"]),
            preview=imaging.to_preview_data_url(img),
        )

    def _local_patch(self, iid, mask, opts, feather, color_match, poisson):
        base = self.images[iid]
        owner, img, color, rec = self._patches[opts["token"]]
        if owner != iid:
            raise ValueError("当前版本已改变，请重选补丁")
        if not color["icc"] and not opts.get("assume_srgb"):
            raise ValueError("补丁没有 ICC，请先确认来源为 sRGB")
        if color.get("note"):
            raise ValueError(color["note"])
        box = Image.fromarray(mask).getbbox()
        x, y, r, b = box
        scale = float(opts.get("scale", 1))
        dx, dy = int(opts.get("dx", 0)), int(opts.get("dy", 0))
        if not 0.05 <= scale <= 20:
            raise ValueError("缩放超出范围")
        full = img.size == base.size and not opts.get("fit")
        left, top = (0, 0) if full else (x, y)
        w, h = img.size if full else (r - x, b - y)
        sx, sy = img.width / (scale * w), img.height / (scale * h)
        tx, ty = (x - left - dx) * sx, (y - top - dy) * sy
        if (
            tx < 0
            or ty < 0
            or tx + (r - x) * sx > img.width + 1e-6
            or ty + (b - y) * sy > img.height + 1e-6
        ):
            raise ValueError("补丁未覆盖整个授权范围，请调整缩放或偏移")
        affine = (sx, 0, tx, 0, sy, ty)
        patch = img.transform(
            (r - x, b - y), Image.Transform.AFFINE, affine, Image.Resampling.BICUBIC
        )
        blur = float(opts.get("blur", 0))
        if blur:
            patch = patch.filter(ImageFilter.GaussianBlur(min(12, max(0, blur))))
        direct = opts.get("direct", True)
        result = imaging.compute_patch(
            base,
            patch,
            box,
            mask,
            0 if direct else feather,
            color_match and not direct,
            poisson and not direct,
        )
        native = None
        if (
            direct
            and full
            and not any((dx, dy, blur))
            and scale == 1
            and color["raw_exact"]
            and color["icc"] == self.meta[iid]["color"].get("icc")
        ):
            native = color["_raw_pixels"][y:b, x:r].copy()
        from .retouch import source_record
        if direct and native is None:
            raise ValueError("直接替换需要原尺寸、相同 ICC、无位移和柔化的补丁，请关闭直接替换")
        return dict(
            source=source_record(patch,box),
            patch=result,
            native=native,
            tiles=1,
            crop_side=max(r - x, b - y),
            transform=dict(
                sha256=rec["sha256"], affine=affine, blur=blur, direct=direct
            ),
            feather=0 if direct else feather,
            mode_used="local_patch",
        )

    def _global_version(self, parent, image, label, task, writable=None):
        if parent not in self.raw or image.size != self.images[parent].size:
            raise ValueError("仅支持等尺寸、方向正常的 8 位 RGB 输入")
        color = self.meta[parent]["color"]
        if color.get("note"):
            raise ValueError(color["note"])
        if writable is None:
            writable = np.ones(image.size[::-1], bool)
        native = self.raw[parent].copy()
        converted = (
            imaging.srgb_to_profile(image, color["icc"])
            if color["working_converted"]
            else image
        )
        changes = writable & np.any(
            np.asarray(image) != np.asarray(self.images[parent]), axis=2
        )
        native[changes] = np.asarray(converted)[changes]
        if not imaging.diff_report(self.raw[parent], native, writable)["passed"]:
            raise ValueError("锁定区域发生变化")
        task = dict(task, parent_id=parent)
        iid = self._store_image(
            image,
            Path(self.meta[parent]["name"]).stem + "_" + label + ".png",
            dict(
                color=color,
                parent_id=parent,
                label=label,
                task=task,
                mode_used=task["type"],
                edit_ids=[],
                is_original=False,
            ),
        )
        self._register_origin(iid, image, native)
        self.meta[iid].update(is_original=False, locked=False)
        self.sources[iid] = self.sources[self.root_of[parent]]
        self.global_masks[iid] = writable
        return dict(
            ok=True,
            result=dict(
                image=self._image_info(iid),
                parent_id=parent,
                label=label,
                mode_used=task["type"],
                elapsed_ms=task.get("elapsed_ms", 0),
                note="独立全图版本，原版本已保留",
                **{task["type"]: task},
            ),
        )

    @safe
    def save_psd(self, image_id, path=None):
        from . import psd

        target = guard.check_path(self, path or self._choose("psd", True))
        with tempfile.TemporaryDirectory(dir=target.parent) as td:
            tmp = Path(td) / "layers.psd"
            psd.write(self, image_id, tmp)
            guard.publish(tmp, target)
        return dict(ok=True, path=str(target))

    @safe
    def save_project(self, image_id, path=None, keep_sources=True):
        root = self.root_of[image_id]
        if root not in self.raw:
            raise ValueError("此源图无法保存为原生 RGB 工程")
        target = guard.check_path(self, path or self._choose("lrproj", True))
        enabled = self._version_enabled_ids(image_id) or set()
        meta = self.meta[root]
        layers = [e for e in self.edits.values() if e["root_id"] == root]
        with tempfile.TemporaryDirectory(dir=target.parent) as td:
            tmp = Path(td) / "save.zip"
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=2) as z:
                buf = io.BytesIO()
                source = self.sources[root]
                if meta.get("task"):
                    Image.fromarray(self.raw[root]).save(
                        buf, "PNG", icc_profile=meta["color"]["icc"]
                    )
                    content = buf.getvalue()
                else:
                    content = (
                        Path(source["path"]).read_bytes()
                        if source.get("path")
                        else source["data"]
                    )
                    if guard.sha(content) != source["record"]["sha256"]:
                        raise ValueError("原图已改变")
                z.writestr("original", content)
                manifest = dict(
                    version=1,
                    name=meta["name"],
                    sha256=guard.sha(content),
                    layers=[],
                    task=meta.get("task"),
                )
                saved=set()
                for i, layer in enumerate(sorted(layers, key=lambda l: l["order"])):
                    row = {
                        k: layer[k]
                        for k in (
                            "label",
                            "bbox",
                            "instruction",
                            "description",
                            "mode_used",
                            "feather",
                            "poisson",
                            "color_match",
                            "tiles",
                            "crop_side",
                            "transform",
                            "needs_review",
                            "verification",
                        )
                        if k in layer
                    }
                    row.update(
                        enabled=layer["id"] in enabled,
                        mask_sha256=layer["mask_spec"]["mask_sha256"],
                    )
                    if keep_sources and layer.get("source"):
                        rec=layer["source"]
                        sha=rec["sha256"]
                        row["source_ref"]=dict(box=rec["box"],sha256=sha)
                        if rec.get("protected"):
                            row["protected_sha256"]=guard.sha(rec["protected"])
                            z.writestr(f"{i}/protected.png",rec["protected"])
                        if sha not in saved:
                            z.writestr(f"sources/{sha}.png",rec["data"])
                            saved.add(sha)
                    z.writestr(f"{i}/mask.png", layer["mask_spec"]["mask_png"])
                    for key in ("alpha", "rgb", "native"):
                        if layer.get(key) is not None:
                            with z.open(f"{i}/{key}.npy", "w") as f:
                                np.save(f, layer[key], allow_pickle=False)
                    manifest["layers"].append(row)
                z.writestr("project.json", json.dumps(manifest, ensure_ascii=False))
            guard.publish(tmp, target)
        return dict(ok=True, path=str(target))

    @safe
    def open_project(self, path=None):
        with zipfile.ZipFile(path or self._choose("lrproj")) as z:
            if sum(f.file_size for f in z.infolist()) > 2**31:
                raise ValueError("工程超过 2 GB")
            m = json.loads(z.read("project.json"))
            data = z.read("original")
            if m["version"] != 1 or guard.sha(data) != m["sha256"]:
                raise ValueError("工程版本或原片哈希错误")
            base = self._load_bytes(data, m["name"])
            if not base["ok"]:
                return base
            root = base["image"]["id"]
            size = self.images[root].size
            staged = {}
            for i, row in enumerate(m["layers"]):
                spec = dict(
                    mask_png=z.read(f"{i}/mask.png"), mask_sha256=row["mask_sha256"]
                )
                mask = imaging.rasterize_mask(size, spec)
                x, y, r, b = row["bbox"]
                if not (0 <= x < r <= size[0] and 0 <= y < b <= size[1]):
                    raise ValueError("工程补丁越界")
                layer = {
                    k: row[k]
                    for k in (
                        "label",
                        "bbox",
                        "instruction",
                        "description",
                        "mode_used",
                        "feather",
                        "poisson",
                        "color_match",
                        "tiles",
                        "crop_side",
                        "transform",
                        "verification",
                        "enabled",
                    )
                    if k in row
                }
                for key in ("alpha", "rgb", "native"):
                    entry = f"{i}/{key}.npy"
                    if key == "native" and entry not in z.namelist():
                        continue
                    a = np.load(io.BytesIO(z.read(entry)), allow_pickle=False)
                    shape = (b - y, r - x) if key == "alpha" else (b - y, r - x, 3)
                    if (
                        a.shape != shape
                        or a.dtype != (np.uint8 if key == "native" else np.float32)
                        or not np.isfinite(a).all()
                        or a.min() < 0
                        or a.max() > (1 if key == "alpha" else 255)
                    ):
                        raise ValueError("工程补丁数据不合法")
                    layer[key] = a
                if row.get("source_ref"):
                    from .retouch import load_source
                    ref=row["source_ref"]
                    sha=ref["sha256"]
                    if len(sha)!=64 or any(c not in "0123456789abcdef" for c in sha):
                        raise ValueError("补丁引用不合法")
                    name=f"sources/{sha}.png"
                    if name in z.namelist():
                        if list(ref["box"])!=list(row["bbox"]):
                            raise ValueError("源补丁坐标不符")
                        layer["source"]=dict(box=ref["box"],sha256=sha,data=z.read(name))
                        load_source(layer["source"])
                        if row.get("protected_sha256"):
                            protected=z.read(f"{i}/protected.png")
                            if guard.sha(protected)!=row["protected_sha256"]:
                                raise ValueError("工程保护区域校验失败")
                            guard.read_mask(protected,(r-x,b-y))
                            layer["source"]["protected"]=protected
                if layer["alpha"][~mask[y:b, x:r]].any():
                    raise ValueError("工程补丁超出冻结蒙版")
                self.edit_counter += 1
                eid = f"edit_{self.edit_counter:03d}"
                staged[eid] = dict(
                    layer,
                    id=eid,
                    mask_spec=spec,
                    root_id=root,
                    order=i + 1,
                    needs_review=bool(row.get("needs_review", False)),
                    overlaps=[],
                    elapsed_ms=0,
                )
            self.edits.update(staged)
            result = self._store_recomposite(
                root, root, "恢复工程", "已载入独立图层与蒙版", "recomposite"
            )
            return dict(ok=True, image=base["image"], result=result)
