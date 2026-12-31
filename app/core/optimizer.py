"""单张照片的候选、请求预算和本地质量门槛。"""

import json
from contextlib import closing
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np
from PIL import Image
from jsonschema import validate

from . import denoise, guard, imaging, sampling
from .config import get_config_dir
from .workspace import safe


def obj(**fields):
    return dict(
        type="object",
        properties=fields,
        required=list(fields),
        additionalProperties=False,
    )


def schema(ids, candidates=None):
    text = dict(type="string", maxLength=400)
    tile = dict(enum=ids)
    unit = dict(type="number", minimum=0, maximum=1)
    if candidates:
        cid = dict(enum=candidates)
        changes = {
            k: dict(type="number", minimum=a - b, maximum=b - a)
            for k, (a, b) in denoise.RANGES.items()
        }
        return obj(
            decision=dict(enum=["accept", "refine", "keep_original"]),
            best_id=cid,
            base_id=cid,
            issues=dict(
                type="array", items=obj(tile_id=tile, candidate_id=cid, issue=text)
            ),
            delta=dict(type="object", properties=changes, additionalProperties=False),
            reason=text,
        )
    controls = {
        k: dict(type="number", minimum=a, maximum=b)
        for k, (a, b) in denoise.RANGES.items()
        if k not in ("restore", "sharpen_weight")
    }
    return obj(
        schema_version=dict(const="1.0"),
        scene=text,
        decision=dict(enum=["test", "keep_original"]),
        confidence=unit,
        evidence=dict(type="array", items=obj(tile_id=tile, finding=text)),
        params=obj(**controls),
        uncertainty=dict(type="array", items=text),
        regions=dict(
            type="array",
            items=obj(**{"class": text, "restore": unit, "sharpen_weight": unit}),
        ),
    )


class Job:
    def __init__(self, image_id, image, locked, options, cfg):
        self.id, self.image_id = uuid.uuid4().hex, image_id
        self.image, self.locked = image, locked
        self.opts = options
        self.cancel = threading.Event()
        self.mutex = threading.Lock()
        self.used = 0
        self.limit = min(3, max(0, int(options.get("limit", 0))))
        self.server = cfg["base_url"]
        self.model = cfg["chat_model"]
        self.progress = "正在取样"
        self.samples = sampling.choose(image, locked, options.get("points", []))
        self.preview = sampling.material(image, locked, self.samples)
        self.sent = [s for s in self.samples if s["kind"] != "留出"]
        sig = [
            s["stats"]["luma_sigma"] for s in self.sent if s["stats"]["luma_sigma"] > 0
        ]
        self.sigma = float(np.median(sig)) if sig else 0.0
        self.cache, self.outputs, self.choices = {}, {}, {}
        self.reason = "本地参数"
        self.mode = options.get("mode", "local")
        self.backend = options.get("backend", "responses")
        self.best = "O"
        self.scores = {}
        self.advice = []
        self.locked_keys = set(options.get("locked_keys", []))
        self.manual = denoise.params(options.get("params", {}))
        self.semantic = None
        self.reviewed = False
        self.comparison = []
        self.finished = False

    def check(self):
        if self.cancel.is_set():
            raise ValueError("已取消摄影任务")

    def online(self, api, approved, review=False):
        self.check()
        cfg = api._load_config()
        if not approved or self.limit <= self.used or self.opts.get("mode") != "smart":
            return None
        if (cfg["base_url"], cfg["chat_model"]) != (self.server, self.model):
            raise ValueError("服务或模型已变化，请重新取样并确认")
        if self.opts.get("fee_cap") is not None:
            self.reason = "无法核算硬性费用上限，已保留本地模式"
            return None
        imgs = []
        facts = dict(
            samples=[{k: v for k, v in s.items() if k != "png"} for s in self.sent],
            unit="0–255",
            preference=self.opts.get("preference", "自然保真"),
            locked_keys=list(self.locked_keys),
            scale="原图 1:1 sRGB 工作副本",
        )
        if review:
            for key in self.comparison:
                tiles = self.outputs[key]
                for s, tile in zip(self.sent, tiles):
                    imgs.append((key + " " + s["id"], tile["png"]))
            facts["measured"] = {
                k: [t["stats"] for t in v[: len(self.sent)]]
                for k, v in self.outputs.items() if k in self.comparison
            }
        else:
            imgs = [("整体预览", self.preview)] + [
                (s["id"], s["png"]) for s in self.sent
            ]
        if len(imgs) > int(self.opts.get("max_images", 20)):
            self.reason = "超出图片数量预算，已切换本地处理"
            return None
        contract = schema(
            [s["id"] for s in self.sent], self.comparison if review else None
        )
        for _ in range(2):
            self.check()
            if self.used >= self.limit:
                break
            self.used += 1
            self.progress = "在线复核" if review else "在线分析"
            try:
                reply = api._provider(cfg).photo_advice(
                    self.progress, imgs, facts, contract, self.backend
                )
                self.check()
                validate(reply, contract)
                json.dumps(reply, allow_nan=False)
                if not review:
                    denoise.params(reply["params"])
                elif reply["decision"] == "refine":
                    self.adjusted(reply)
                self.advice.append(reply)
                return reply
            except Exception:
                self.check()
                self.reason = "建议无效或连接失败，已回退到本地候选"
        return None

    def adjusted(self, reply):
        base = self.choices.get(reply["base_id"])
        if not base:
            raise ValueError("原图不支持增量调参")
        return denoise.params(
            {
                k: v + (0 if k in self.locked_keys else reply["delta"].get(k, 0))
                for k, v in base.items()
            }
        )

    def trial(self, key, p):
        self.check()
        if p is not None:
            p = denoise.params({**p, **{k: self.manual[k] for k in self.locked_keys}})
        if p in self.choices.values():
            return
        tiles, penalty = [], 0.0
        for i, s in enumerate(self.samples):
            self.check()
            self.progress = f"试算 {key} · {s['id']}"
            x, y, r, b = s["box"]
            if p is None:
                tiles.append(dict(png=s["png"], stats=s["stats"], flag=False))
                continue
            l, t = max(0, (x - 64) // 4 * 4), max(0, (y - 64) // 4 * 4)
            box = (l, t, min(self.image.width, r + 64), min(self.image.height, b + 64))
            a = np.asarray(self.image.crop(box))
            sem = (
                None if self.semantic is None else self.semantic[t : b + 64, l : r + 64]
            )
            result = denoise.process(
                a, self.sigma, p, self.check, self.cache.setdefault(i, {}), sem
            )
            cut = np.rint(result[y - t : b - t, x - l : r - l].clip(0, 255)).astype(
                np.uint8
            )
            st = sampling.stats(cut)
            orig = s["stats"]
            ratio = (st["gradient"] + 0.1) / (orig["gradient"] + 0.1)
            texture = (st["high_frequency"] + 0.1) / (orig["high_frequency"] + 0.1)
            flag = (
                not 0.8 <= ratio <= 1.25
                or not 0.52 <= texture <= 1.55
                or (
                    orig["highlights"] > 10
                    and st["highlights"] < orig["highlights"] * 0.9
                )
            )
            penalty += (100 if flag else 0) + abs(1 - ratio) + abs(1 - texture) * 0.25
            tiles.append(dict(png=guard.url(Image.fromarray(cut)), stats=st, flag=flag))
        self.outputs[key], self.choices[key], self.scores[key] = tiles, p, penalty

    def run(self, api, approved):
        if self.outputs:
            return self.summary()
        reply = self.online(api, approved)
        p = self.manual.copy()
        if reply and reply["confidence"] >= 0.6 and reply["decision"] == "test":
            p.update(reply["params"])
            if reply["regions"]:
                for key in ("restore", "sharpen_weight"):
                    p[key] = float(np.median([v[key] for v in reply["regions"]]))
        self.trial("O", None)
        if self.opts.get("mode") == "manual":
            self.trial("M", p)
        else:
            light = {
                **p,
                "restore": max(0.72, p["restore"]),
                "fine_gain": 0,
                "coarse_gain": 0,
            }
            self.trial("A", light)
            self.trial(
                "B",
                {**light, "fine_gain": p["fine_gain"], "coarse_gain": p["coarse_gain"]},
            )
            self.trial(
                "C",
                {**light, "sigma_multiplier": min(1.5, p["sigma_multiplier"] * 1.35)},
            )
        if self.mode == "manual":
            self.best = "M"
        elif (
            (reply and reply["decision"] == "keep_original")
            or not self.sigma
            or len(self.samples) < 2
        ):
            self.reason = "保留原图，建议或取样置信度不足"
        else:
            self.best = next(
                (k for k in self.outputs if k != "O" and self.scores[k] < 100), "O"
            )
            if self.best == "O":
                self.reason = "候选未通过本地细节复检"
        self.comparison = list(self.outputs)
        return self.summary()

    def review(self, api, approved):
        if not self.outputs or self.reviewed or not approved:
            raise ValueError("需先试算并确认本轮上传材料")
        reply = self.online(api, approved, True)
        if reply:
            key = reply["best_id"]
            if reply["decision"] == "keep_original":
                self.best = "O"
            elif self.scores[key] < 100:
                self.best = key
            self.reason = reply["reason"]
            if (
                reply["decision"] == "refine"
                and reply["issues"]
                and "D" not in self.outputs
            ):
                previous = self.best
                self.trial("D", self.adjusted(reply))
                if "D" in self.outputs:
                    self.comparison = list(dict.fromkeys(["O", previous, "D"]))
                if "D" in self.outputs and self.scores["D"] < self.scores[self.best]:
                    self.best = "D"
                else:
                    self.reason += " · 新参数未改善，回退"
                self.reviewed = "D" not in self.outputs
            else:
                self.reviewed = True
        return self.summary()

    def summary(self):
        self.progress = "等待选择"
        return dict(
            ok=True,
            task_id=self.id,
            best=self.best,
            choices=self.choices,
            tiles=self.outputs,
            reason=self.reason,
            used=self.used,
            limit=self.limit,
            advice=self.advice,
            comparison=self.comparison,
            review=self.used < self.limit
            and not self.reviewed
            and self.opts.get("mode") == "smart"
            and self.opts.get("fee_cap") is None
            and len(self.outputs) > 1
            and self.used > 0
            and bool(self.advice)
            and self.advice[0]["decision"] != "keep_original",
        )


class Photo:
    @safe
    def photo_start(self, image_id, options):
        if image_id not in self.raw or self.meta[image_id]["color"].get("note"):
            raise ValueError("摄影模式仅支持可读取色彩配置、方向正常的 8 位 RGB 原片")
        image = self.images[image_id]
        locked = imaging.rasterize_mask(image.size, options.get("protect", {}))
        j = Job(image_id, image, locked, options, self._load_config())
        if options.get("semantic"):
            model = get_config_dir(self.config_dir) / "models" / "segformer.onnx"
            if not model.is_file():
                raise ValueError("未安装可选的 models/segformer.onnx，请关闭语义保护")
            j.semantic = sampling.semantic_weights(image, model)
        capture = self.sources[self.root_of[image_id]]["record"].get("capture", {})
        self.jobs[j.id] = j
        return dict(
            ok=True,
            task_id=j.id,
            capture=capture,
            samples=j.samples,
            sigma=j.sigma,
            preview=j.preview,
            server=urlsplit(j.server).hostname,
            model=j.model,
            limit=j.limit,
        )

    @safe
    def photo_trial(self, task_id, approved=False):
        j = self.jobs[task_id]
        with j.mutex:
            return j.run(self, approved)

    @safe
    def photo_review(self, task_id, approved=False):
        j = self.jobs[task_id]
        with j.mutex:
            return j.review(self, approved)

    @safe
    def photo_status(self, task_id):
        j = self.jobs[task_id]
        return dict(ok=True, progress=j.progress, used=j.used, limit=j.limit)

    @safe
    def photo_cancel(self, task_id):
        j = self.jobs.pop(task_id, None)
        if j:
            j.cancel.set()
        return dict(ok=True)

    def _prefs(self):
        root = get_config_dir(self.config_dir)
        root.mkdir(exist_ok=True, parents=True)
        db = sqlite3.connect(root / "preferences.sqlite")
        db.execute("CREATE TABLE IF NOT EXISTS prefs (scene TEXT, params TEXT)")
        return db

    @safe
    def photo_preferences(self, clear=False):
        with closing(self._prefs()) as db, db:
            if clear:
                db.execute("DELETE FROM prefs")
            rows = db.execute(
                "SELECT scene,params FROM prefs ORDER BY rowid DESC LIMIT 20"
            )
            return dict(
                ok=True, items=[dict(scene=k, params=json.loads(v)) for k, v in rows]
            )

    @safe
    def batch_choose(self, task_id, key):
        j = self.jobs[task_id]
        j.check()
        if not j.choices.get(key) or j.locked.any() or j.semantic is not None:
            raise ValueError("批量处理请先选择无单图蒙版、无语义分割的本地候选")
        window, error = self._first_window()
        if not window:
            raise ValueError(error)
        paths = window.create_file_dialog(
            self._dialog_types(False)[0],
            allow_multiple=True,
            file_types=("照片 (*.png;*.jpg;*.jpeg;*.tif;*.tiff)",),
        )
        if not paths:
            raise ValueError("已取消")
        j.batch = (key, list(paths))
        return dict(
            ok=True,
            count=len(paths),
            folder=str(get_config_dir(self.config_dir) / "exports"),
        )

    @safe
    def batch_apply(self, task_id):
        j = self.jobs[task_id]
        with j.mutex:
            key, paths = j.batch
            del j.batch
            outdir = (
                get_config_dir(self.config_dir)
                / "exports"
                / ("batch-" + uuid.uuid4().hex[:12])
            )
            outdir.mkdir(parents=True)
            reports = []
            for idx, filename in enumerate(paths, 1):
                j.check()
                j.progress = f"批量 {idx}/{len(paths)}"
                api = type(self)(self.config_dir)
                name = Path(filename).stem
                try:
                    loaded = api.load_image_path(str(filename))
                    if not loaded["ok"]:
                        raise ValueError(loaded["error"])
                    iid = loaded["image"]["id"]
                    if iid not in api.raw or api.meta[iid]["color"]["note"]:
                        raise ValueError("不支持此照片的精度、方向或 ICC")
                    src = api.images[iid]
                    lock = np.zeros(src.size[::-1], bool)
                    opts = dict(mode="manual", params=j.choices[key], limit=0)
                    sub = Job(
                        iid, src, lock, opts, {**self._load_config(), "api_key": ""}
                    )
                    result, stats = denoise.render(
                        src, sub.sigma, sub.manual, lock, j.check, lambda i, n: None
                    )
                    if stats["max_seam"] > 6:
                        raise ValueError("分块交界处出现明显亮度跳变")
                    rec = dict(
                        type="denoise",
                        algorithm="bm3d-dct-v1",
                        params=sub.manual,
                        stats=stats,
                        used=0,
                        sigma=sub.sigma,
                        reason="手动选择的批量参数",
                    )
                    output = api._global_version(iid, result, "摄影增强", rec, ~lock)
                    j.check()
                    dest = outdir / f"{idx:03d}_{name}.png"
                    reply = api.export_image_path(
                        output["result"]["image"]["id"], str(dest), "png"
                    )
                    if not reply["ok"]:
                        raise ValueError(reply["error"])
                    reports.append(dict(name=name, ok=True))
                except Exception as exc:
                    reports.append(dict(name=name, ok=False, error=str(exc)))
                (outdir / "batch.json").write_text(
                    json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf8"
                )
                j.check()
            return dict(
                ok=True,
                folder=str(outdir),
                count=len(paths),
                done=sum(r["ok"] for r in reports),
            )

    @safe
    def photo_finish(self, task_id, key, remember=False):
        j = self.jobs[task_id]
        with j.mutex:
            j.check()
            if key not in j.choices or j.finished:
                raise ValueError("候选不存在或任务已结束")
            if key == "O":
                self.photo_cancel(task_id)
                return dict(ok=True, keep_original=True)
            start = time.monotonic()

            def progress(i, n):
                j.progress = f"全图处理 {i}/{n}"

            j.cache.clear()
            out, stats = denoise.render(
                j.image,
                j.sigma,
                j.choices[key],
                j.locked,
                j.check,
                progress,
                semantic=j.semantic,
            )
            if stats["max_seam"] > 6:
                raise ValueError("分块交界处出现明显亮度跳变，请减弱处理强度")
            j.check()
            if not np.array_equal(
                np.asarray(j.image)[j.locked], np.asarray(out)[j.locked]
            ):
                raise ValueError("锁定区验证失败")
            rec = dict(
                type="denoise",
                algorithm="bm3d-dct-v1",
                stats=stats,
                sigma=j.sigma,
                locked_keys=list(j.locked_keys),
                selected_by_user=True,
                semantic=j.semantic is not None,
                quality_flags={
                    k: [s["id"] for s, t in zip(j.samples, v) if t["flag"]]
                    for k, v in j.outputs.items()
                },
                params=j.choices[key],
                selected=key,
                candidates=j.choices,
                model=j.model if j.used else None,
                used=j.used,
                reason=j.reason,
                override=key != j.best,
                samples=[{k: v for k, v in s.items() if k != "png"} for s in j.samples],
                elapsed_ms=round((time.monotonic() - start) * 1000),
            )
            j.check()
            result = self._global_version(j.image_id, out, "摄影增强", rec, ~j.locked)
            if remember:
                with closing(self._prefs()) as db, db:
                    db.execute(
                        "INSERT INTO prefs VALUES (?,?)",
                        (j.advice[0]["scene"] if j.advice else j.opts.get("scene", "自选"), json.dumps(j.choices[key])),
                    )
            j.finished = True
            self.jobs.pop(task_id, None)
            return result
