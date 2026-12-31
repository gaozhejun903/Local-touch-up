"""Frozen CPU fusion sessions and file exchange with external Photoshop."""

import io
import json
import os
import sys
import threading
import uuid
from pathlib import Path

import numpy as np
from PIL import Image

from . import config, fusion, guard, imaging, policy
from .workspace import safe


def picture(a):
    return guard.url(Image.fromarray(a))


def crop(a, box):
    x, y, r, b = box
    return a[y:b, x:r]


def metrics(v):
    return {k: t for k, t in v.items() if k not in ("output", "heat")}


def source_record(img, box):
    clean = img.copy()
    clean.info.clear()
    data = guard.png(clean)
    return {"box": list(box), "data": data, "sha256": guard.sha(data)}


def load_source(rec):
    if guard.sha(rec["data"]) != rec["sha256"]:
        raise ValueError("源补丁校验失败")
    with Image.open(io.BytesIO(rec["data"])) as im:
        x, y, r, b = rec["box"]
        if im.size != (r - x, b - y) or im.mode != "RGB" or im.format != "PNG":
            raise ValueError("源补丁尺寸或色彩格式不符")
        return np.array(im)


class Retouch:
    @safe
    def example(self, preview=False):
        base = Path(__file__).resolve().parents[2]
        if getattr(sys, "frozen", False):
            base = Path(sys.executable).resolve().parents[2]
        src = base / "check_eg" / "微信图片_20260714223736_718_112.jpg"
        if not src.is_file():
            src = Path(getattr(sys, "_MEIPASS", base)) / "app/web/assets/sample.jpg"
        if not preview:
            return self.load_image_path(str(src))
        with Image.open(src) as im:
            im.thumbnail((1800, 1800))
            return {
                "ok": True,
                "preview": imaging.to_preview_data_url(
                    imaging._prepare_rgb_with_color(im)[0]
                ),
                "name": "杭州奥体中心" if src.parent.name == "check_eg" else "示例照片",
            }

    def _authorized(self, iid, spec):
        spec = dict(spec)
        if self.limits.get(iid):
            spec["limit"] = self.limits[iid]
        mask = imaging.rasterize_mask(self.images[iid].size, spec)
        if not mask.any():
            raise ValueError("没有可写像素，请先绘制或导入蒙版")
        return mask

    @safe
    def prepare_ps(self, iid, spec, instruction):
        mask = self._authorized(iid, spec)
        box = fusion.context(mask, 128)
        folder = (
            config.get_config_dir(self.config_dir) / "photoshop" / uuid.uuid4().hex[:12]
        )
        folder.mkdir(parents=True)
        rgb = self.images[iid].crop(box)
        rgb.info.clear()
        rgb.save(folder / "reference.png", icc_profile=imaging.srgb_icc_bytes())
        (folder / "mask.png").write_bytes(guard.mask_bytes(crop(mask, box)))
        (folder / "instruction.txt").write_text(
            policy.with_edit_constraints(
                "Photoshop local patch. White = editable. Black = locked. Return an aligned opaque RGB sRGB PNG.\n"
                + instruction
            ),
            encoding="utf8",
        )
        manifest = {
            "box": box,
            "mask_sha256": guard.frozen(mask)["mask_sha256"],
            "reference_sha256": guard.file_sha(folder / "reference.png"),
            "source_sha256": self.sources[self.root_of[iid]]["record"]["sha256"],
            "policy": policy.POLICY_VERSION,
        }
        (folder / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf8"
        )
        self.ps_folder = str(folder)
        self.ps_exchange = (iid, manifest)
        return dict(ok=True, path=str(folder), size=rgb.size, **manifest)

    @safe
    def show_ps_folder(self):
        if not getattr(self, "ps_exchange", None):
            raise ValueError("请先准备裁片")
        os.startfile(self.ps_folder)
        return {"ok": True}

    def _revision(self, iid):
        root = self.root_of[iid]
        layers = [
            (e["id"], e.get("image_id"), e["mask_spec"]["mask_sha256"])
            for e in self.edits.values()
            if e["root_id"] == root
        ]
        return guard.sha(
            json.dumps(
                [
                    iid,
                    self.latest_by_root[root],
                    self.meta[iid].get("edit_ids"),
                    layers,
                    self.limits.get(iid),
                ]
            ).encode()
        )

    @safe
    def fusion_start(self, iid, spec, description, instruction, options, edit_id=None):
        if iid not in self.raw:
            raise ValueError("融合预览需要原生 8 位 RGB 和正常方向")
        root = self.root_of[iid]
        revision = self._revision(iid)
        base = self.images[iid]
        excluded = None
        if edit_id:
            layer = self.edits[edit_id]
            ids = self._version_enabled_ids(iid)
            if edit_id not in ids or not layer.get("source"):
                raise ValueError("当前图层已关闭或缺少原始补丁")
            lower = sorted(
                [self.edits[i] for i in ids if self.edits[i]["order"] < layer["order"]],
                key=lambda e: e["order"],
            )
            base = imaging.composite_edits(self.images[root], lower)
            mask = self._layer_mask(layer, base.size)
            source = layer["source"]
            transform = layer.get("transform", {})
            mode = layer["mode_used"]
            description, instruction = layer["description"], layer["instruction"]
        else:
            mask = self._authorized(iid, spec)
            if spec.get("protect"):
                excluded = imaging.rasterize_mask(base.size, spec["protect"])
            local = spec.get("patch")
            if local:
                owner, img, color, rec = self._patches[local["token"]]
                if (
                    owner != iid
                    or color.get("note")
                    or (not color["icc"] and not local.get("assume_srgb"))
                ):
                    raise ValueError("请重新选择补丁并确认来源色彩配置")
                mode = "local_patch"
                transform = {"sha256": rec["sha256"], "source_size": img.size}
                if local.get("photoshop"):
                    if not getattr(self, "ps_exchange", None):
                        raise ValueError("请先准备 Photoshop 素材")
                    owner, manifest = self.ps_exchange
                    box = manifest["box"]
                    if (
                        owner != iid
                        or manifest["mask_sha256"] != guard.frozen(mask)["mask_sha256"]
                    ):
                        raise ValueError("选区或版本已变化，请重新准备 Photoshop 素材")
                    if rec["format"] != "PNG" or rec["orientation"] != 1:
                        raise ValueError("请导回原方向、未压缩的 RGB PNG")
                    if img.size != (box[2] - box[0], box[3] - box[1]):
                        raise ValueError("返回图尺寸与 Photoshop 参考裁片不符")
                    transform.update(tool="Photoshop 文件回贴", exchange=manifest)
                    source = source_record(img, box)
                elif (
                    img.size == base.size
                    and not any(local.get(k) for k in ("fit", "dx", "dy", "blur"))
                    and local.get("scale", 1) == 1
                ):
                    box = fusion.context(mask)
                    source = source_record(img.crop(box), box)
                else:
                    obj = self._local_patch(
                        iid, mask, {**local, "direct": False}, 0, False, False
                    )
                    source = obj["source"]
                    transform = obj["transform"]
            else:
                if not instruction.strip() and not description.strip():
                    raise ValueError("请先填写修复指令")
                obj = self._synthesize_patch(
                    base, mask, description, instruction, 0, False, False
                )
                source, transform, mode = (
                    obj["source"],
                    obj["transform"],
                    obj["mode_used"],
                )
        if excluded is not None:
            source = dict(
                source, protected=guard.mask_bytes(crop(excluded, source["box"]))
            )
        box = source["box"]
        orig = np.array(base.crop(box))
        material = load_source(source)
        cut = crop(mask, box)
        if int(mask.sum()) != int(cut.sum()):
            raise ValueError("源补丁未覆盖完整选区")
        task = {
            "iid": iid,
            "revision": revision,
            "edit_id": edit_id,
            "source": source,
            "base": orig,
            "material": material,
            "mask": guard.frozen(mask),
            "cut": cut,
            "excluded": guard.read_mask(
                source["protected"], (cut.shape[1], cut.shape[0])
            )
            if source.get("protected")
            else None,
            "description": description,
            "instruction": instruction,
            "mode": mode,
            "transform": transform,
            "cancel": threading.Event(),
        }
        uid = uuid.uuid4().hex
        self.fusions[uid] = task
        return {
            "ok": True,
            "task_id": uid,
            "revision": revision,
            "box": box,
            "pixels": int(mask.sum()),
            "options": options,
        }

    @safe
    def fusion_preview(self, uid, options):
        task = self.fusions[uid]

        def check():
            if task["cancel"].is_set():
                raise ValueError("已取消预览")

        check()
        box = task["source"]["box"]
        task.pop("choices", None)
        choices, report, ref = fusion.compare(
            task["base"],
            task["material"],
            task["cut"],
            options,
            box[:2],
            task["excluded"],
            check,
        )
        check()
        task.update(choices=choices, report=report, ref=ref)
        return {
            "ok": True,
            "report": report,
            "choices": {k: metrics(v) for k, v in choices.items()},
        }

    @safe
    def fusion_view(self, uid, key, kind):
        t = self.fusions[uid]
        if kind == "ref":
            out = t["base"].copy()
            out[t["ref"]] = [83, 215, 161]
            out[t["cut"]] = [35, 132, 245]
            if t["excluded"] is not None:
                out[t["excluded"]] = [242, 162, 82]
        elif kind in ("base", "material"):
            out = t[kind]
        else:
            out = t["choices"][key][kind]
        return {"ok": True, "preview": picture(out)}

    @safe
    def fusion_cancel(self, uid):
        t = self.fusions.pop(uid, None)
        if t:
            t["cancel"].set()
        return {"ok": True}

    @safe
    def fusion_apply(self, uid, key, revision):
        t = self.fusions.pop(uid)
        iid = t["iid"]
        if (
            t["cancel"].is_set()
            or self._revision(iid) != revision
            or t["revision"] != revision
        ):
            raise ValueError("底图或选区已变化，请重新预览")
        v = t["choices"][key]
        if not v["changed"]:
            raise ValueError("候选没有实际变化，请保留原图")
        box = t["source"]["box"]
        frozen = t["mask"]
        mask = imaging.rasterize_mask(self.images[iid].size, frozen)
        if not np.array_equal(v["output"][~t["cut"]], t["base"][~t["cut"]]):
            raise ValueError("候选越界，已拒绝应用")
        patch = {
            "bbox": box,
            "rgb": v["output"].astype("float32"),
            "alpha": t["cut"].astype("float32"),
        }
        info = dict(
            **t["report"],
            candidate=key,
            metrics=metrics(v),
            base_sha256=guard.sha(t["base"].tobytes()),
            source_sha256=t["source"]["sha256"],
            box=box,
            visual="待人工复核",
            actual_width=0
            if key in ("H", "D")
            else t["report"]["width"] * (1.5 if key.startswith("R") else 1),
        )
        transform = dict(t["transform"], fusion=info)
        synth = {
            "mode_used": t["mode"],
            "transform": transform,
            "source": t["source"],
            "tiles": len(transform.get("tiles", [])) or 1,
            "crop_side": max(t["cut"].shape),
            "patch": patch,
            "feather": 0,
        }
        if not t["edit_id"]:
            return self._generate(
                iid,
                t["description"],
                t["instruction"],
                frozen,
                key in ("B", "C", "E"),
                key == "D",
                synth,
            )
        old = self.edits[t["edit_id"]]
        root = old["root_id"]
        ids = self._version_enabled_ids(iid)
        self.edit_counter += 1
        eid = f"edit_{self.edit_counter:03d}"
        staged = dict(
            old,
            **patch,
            id=eid,
            transform=transform,
            enabled=True,
            needs_review=False,
            feather=0,
            label=old["label"] + " · " + key,
            mode_used=t["mode"],
        )
        staged.pop("native", None)
        enabled = [
            e for e in self.edits.values() if e["id"] in ids and e is not old
        ] + [staged]
        enabled.sort(key=lambda e: e["order"])
        candidate = imaging.composite_edits(self.images[root], enabled)
        raw, _, _ = self._build_version_raw(
            candidate,
            root,
            self._combined_enabled_mask(enabled, candidate.size),
            enabled,
        )
        if raw is None or not imaging.diff_report(self.raw[iid], raw, mask)["passed"]:
            raise ValueError("底图发生变化，已拒绝越界修改")
        self._sync_enabled_to_version(iid, root)
        old["enabled"] = False
        self.edits[eid] = staged
        try:
            result = self._store_recomposite(
                root,
                iid,
                staged["label"],
                "已复用原始补丁，未调用模型",
                "recomposite",
                eid,
            )
        except Exception:
            old["enabled"] = True
            del self.edits[eid]
            raise
        staged["image_id"] = result["image"]["id"]
        self._mark_higher_needs_review(eid, root, old["order"])
        return {"ok": True, "result": result}
