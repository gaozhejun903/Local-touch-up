"""Frozen CPU fusion sessions and file exchange with external Photoshop."""

import io
import json
import os
import sys
import threading
import uuid
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from . import config, fusion, guard, imaging, placement, policy, providers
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

    @safe
    def adobe_status(self, job_id=None):
        if job_id:
            job = self._adobe_jobs.get(job_id)
            return {"ok": True, "detail": job["status"] if job else ""}
        from .adobe import Connector

        with Connector(providers.cli_path()):
            return {
                "ok": True,
                "detail": "Adobe 工具可用，生成权限以实际调用为准。未上传照片。",
            }

    @safe
    def adobe_prepare(self, iid, spec, instruction):
        if iid not in self.raw:
            raise ValueError("仅支持原生 8 位 RGB 和正常方向")
        if not instruction.strip():
            raise ValueError("请填写 Adobe 修复指令")
        if self._adobe_jobs:
            raise ValueError("已有 Adobe 请求，请先结束当前任务")
        mask = self._authorized(iid, spec)
        x, y, r, b = fusion.context(mask, 128)
        if (r - x) * (b - y) > 7500000:
            raise ValueError("裁片超过 750 万像素，请缩小选区")
        ps = self.prepare_ps(iid, spec, instruction)
        if not ps["ok"]:
            raise ValueError(ps["error"])
        key = uuid.uuid4().hex
        self._adobe_jobs[key] = {
            "iid": iid,
            "rev": self._revision(iid),
            "event": threading.Event(),
            "status": "等待发送",
            "ps": ps,
            "mask": mask,
            "instruction": instruction,
            "lock": threading.Lock(),
        }
        previous = None
        if self._adobe_ready:
            token, _, saved = self._adobe_ready
            if (
                token in self._patches
                and self._patches[token][0] == iid
                and saved["mask"] == ps["mask_sha256"]
                and saved["instruction"] == instruction
                and saved["revision"] == self._revision(iid)
            ):
                previous = saved["response"]
        return {
            "ok": True,
            "job_id": key,
            "size": ps["size"],
            "pixels": int(mask.sum()),
            "previous": previous,
        }

    @safe
    def adobe_stop(self, key):
        job = self._adobe_jobs.get(key)
        if job:
            job["event"].set()
            if not job["lock"].locked():
                self._adobe_jobs.pop(key, None)
        return {"ok": True}

    @safe
    def adobe_run(self, key):
        job = self._adobe_jobs.get(key)
        if not job or not job["lock"].acquire(False):
            raise ValueError("Adobe 请求已失效或正在运行")
        try:
            iid, ps = job["iid"], job["ps"]
            box = ps["box"]

            def verify():
                if (
                    job["event"].is_set()
                    or job["rev"] != self._revision(iid)
                    or self.ps_folder != ps["path"]
                ):
                    raise ValueError("Adobe 任务已取消或选区已变化，未应用结果")

            verify()
            data, req = providers.adobe_patch(
                self.images[iid].crop(box),
                crop(job["mask"], box),
                job["instruction"],
                job["event"],
                lambda msg: job.update(status=msg),
            )
            verify()
            with Image.open(io.BytesIO(data)) as im:
                if im.format != "PNG" or im.width * im.height > 20000000:
                    raise ValueError("Adobe 返回格式或尺寸不受支持")
            work = Path(ps["path"])
            path = work / "adobe-return.png"
            with path.open("xb") as f:
                f.write(data)
            reply = self._register_patch(iid, path)
            verify()
            info = {
                "tool": "Adobe · image_instruct_edit",
                "request_id": req,
                "returned_sha256": guard.sha(data),
                "untagged": not reply["tagged"],
            }
            (work / "adobe.json").write_text(
                json.dumps(info, ensure_ascii=False), encoding="utf8"
            )
            result = {
                "ok": True,
                "token": reply["token"],
                "tagged": reply["tagged"],
                "size": reply["size"],
                "path": str(path),
            }
            self._adobe_ready = (
                reply["token"],
                info,
                {
                    "response": result,
                    "mask": ps["mask_sha256"],
                    "revision": job["rev"],
                    "instruction": job["instruction"],
                },
            )
            return result
        finally:
            self._adobe_jobs.pop(key, None)
            job["lock"].release()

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
                    cloud = self._adobe_ready and self._adobe_ready[0] == local["token"]
                    img, grid = placement.place(
                        base.crop(box), img, crop(mask, box), cloud=bool(cloud)
                    )
                    transform.update(
                        tool="Photoshop 文件回贴", exchange=manifest, placement=grid
                    )
                    if cloud:
                        transform.update(self._adobe_ready[1])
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
            "lock": threading.Lock(),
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
    def fusion_status(self, uid):
        t = self.fusions.get(uid)
        return {"ok": True, "detail": t.get("progress", "") if t else ""}

    @safe
    def fusion_preview(self, uid, options):
        task = self.fusions[uid]

        with task["lock"]:
            ticket = uuid.uuid4().hex if "preview_id" in task else task["revision"]
            task["preview_id"] = ticket
            task.pop("choices", None)
            cache = dict(task.get("cache", {}))

        def check():
            if task["cancel"].is_set() or task["preview_id"] != ticket:
                raise ValueError("已取消或替换预览")

        def progress(stage):
            check()
            task["progress"] = stage

        check()
        box = task["source"]["box"]
        choices, report, ref = fusion.compare(
            task["base"],
            task["material"],
            task["cut"],
            options,
            box[:2],
            task["excluded"],
            check,
            cache,
            progress,
        )
        check()
        grid = task["transform"].get("placement", {})
        if grid.get("note"):
            report["warnings"].insert(0, grid["note"])
        if task["transform"].get("untagged"):
            report["warnings"].append("Adobe 未附 ICC，补丁按已确认的 sRGB 解释")
        with task["lock"]:
            check()
            task.update(choices=choices, report=report, ref=ref, cache=cache)
        return {
            "ok": True,
            "revision": ticket,
            "report": report,
            "choices": {k: metrics(v) for k, v in choices.items()},
        }

    @safe
    def fusion_sample(self, uid, revision, options):
        t = self.fusions[uid]
        with t["lock"]:
            if t.get("preview_id") != revision or not t.get("choices"):
                raise ValueError("预览已替换")
            current = t["cache"]
            inputs = current["manual"]
        if fusion._memory_limit(t["cut"].size, "smart"):
            raise ValueError("内存紧张，请使用完整试算")
        fill = None
        if options.get("surface"):
            if "fill" not in current:
                current["fill"] = fusion.surface_fill(inputs[1], inputs[2])
            fill = current["fill"]
            if fill is None:
                raise ValueError("无法可靠判断墙面，请关闭延展")
        frame, _ = fusion.manual_preview(*inputs, options, fill[0] if fill else None)
        if t["cancel"].is_set() or t.get("preview_id") != revision:
            raise ValueError("预览已替换")
        return {"ok": True, "preview": picture(frame), "variant": "F" if fill else "M"}

    @safe
    def fusion_view(self, uid, key, kind):
        t = self.fusions[uid]
        if kind == "ref":
            out = t["base"].copy()
            out[t["ref"]] = [83, 215, 161]
            out[t["cut"]] = [35, 132, 245]
            if t["excluded"] is not None:
                out[t["excluded"]] = [242, 162, 82]
        elif kind in ("overlay", "edges"):
            candidate = t["choices"][key]["output"]
            out = cv2.addWeighted(t["base"], 0.5, candidate, 0.5, 0)
            if kind == "edges":
                out //= 3
                for channel, frame in ((0, t["base"]), (1, candidate), (2, candidate)):
                    lines = cv2.Canny(cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY), 45, 100)
                    out[..., channel] = np.maximum(out[..., channel], lines)
        elif kind == "recommended":
            best = t["report"]["best"]
            if not best:
                raise ValueError("无可自动推荐的候选")
            out = t["choices"][best]["output"]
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
        t = self.fusions[uid]
        iid = t["iid"]
        with t["lock"]:
            if (
                t["cancel"].is_set()
                or self._revision(iid) != t["revision"]
                or t.get("preview_id") != revision
                or key not in t.get("choices", {})
            ):
                raise ValueError("底图、参数或选区已变化，请重新预览")
            v = t["choices"][key]
            self.fusions.pop(uid)
            t["cancel"].set()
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
            actual_width=v["transition"],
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
