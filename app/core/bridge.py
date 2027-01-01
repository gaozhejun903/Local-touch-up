"""前端桥接层：暴露给 JS 的 window.pywebview.api 对象。

所有公开方法都返回可 JSON 序列化的 dict，异常一律捕获并返回 {ok: False, error: 中文信息}。
"""

from __future__ import annotations

import math
import io
import json
import base64
import threading
import uuid
from . import guard, film, spill
from .optimizer import Photo
from .workspace import Workspace
from .retouch import Retouch, source_record
import os
import time
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np
from PIL import Image

from . import config as config_mod
from . import imaging
from . import policy
from . import unified as unified_mod
from .providers import ProviderError, get_provider

VERSION = "0.1.0"

_NOTE_BY_MODE = {
    "masked_edit": "已通过 Codex CLI 生成局部补丁",
    "prompt_only_fallback": "该接口不支持蒙版，已退化为纯提示词编辑",
    "local_patch": "已写入本地补丁，未上传照片",
    "demo_local": "本地修补（未调用模型）",
    "recomposite": "已按启用的修复图层重新合成",
    "codex_photoshop": "已完成统一补丁替换（详见核验记录）",
}

_IMAGE_WILDCARDS = "*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.tif;*.tiff"


def _clean_error(exc: Exception) -> str:
    if isinstance(exc, ProviderError):
        return str(exc)
    msg = str(exc).strip() or type(exc).__name__
    return f"操作失败：{msg}"


def _normalize_mask_spec(mask: Any) -> dict:
    """把前端蒙版规范化为只含 bbox/strokes 的纯数据 dict，便于重生成时重新栅格化。"""
    spec = mask if isinstance(mask, dict) else {}
    bbox = imaging.normalize_bbox(spec.get("bbox"))
    strokes_out: list[dict] = []
    strokes = spec.get("strokes") or []
    if isinstance(strokes, list):
        for stroke in strokes:
            if not isinstance(stroke, dict):
                continue
            mode = "erase" if stroke.get("mode") == "erase" else "add"
            try:
                size = float(stroke.get("size", 0.03))
            except (TypeError, ValueError):
                size = 0.03
            if not math.isfinite(size):
                size = 0.03
            points: list[list[float]] = []
            raw_points = stroke.get("points") or []
            if isinstance(raw_points, list):
                for pt in raw_points:
                    if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                        continue
                    try:
                        px, py = float(pt[0]), float(pt[1])
                    except (TypeError, ValueError):
                        continue
                    if not (math.isfinite(px) and math.isfinite(py)):
                        continue
                    points.append([px, py])
            strokes_out.append({"mode": mode, "size": size, "points": points})
    return {"bbox": bbox, "strokes": strokes_out}


def _fmt_extension(fmt: str) -> tuple[str, str]:
    """返回 (PIL 格式名, 扩展名)。"""
    key = str(fmt or "png").strip().lower().lstrip(".")
    if key in ("jpg", "jpeg"):
        return "JPEG", "jpg"
    if key == "png":
        return "PNG", "png"
    if key == "webp":
        return "WEBP", "webp"
    if key == "bmp":
        return "BMP", "bmp"
    if key in ("tif", "tiff"):
        return "TIFF", "tif"
    raise ValueError(f"不支持的导出格式：{fmt}")


class Api(Retouch, Workspace, Photo, film.FilmAPI):
    """pywebview JS API 实现。config_dir 为空时按环境变量或 D 盘运行目录解析。"""

    def __init__(self, config_dir: Optional[str] = None) -> None:
        self.config_dir = config_dir
        self.sources = {}
        self.global_masks = {}
        self.limits = {}
        self.jobs = {}
        self.fusions = {}
        self._adobe_jobs = {}
        self._adobe_ready = None
        self.film_counter = 0
        self.film = film
        self.unified_jobs: dict[str, dict] = {}
        self.photoshop_fuser = None
        self.reviewer = None
        self.images: dict[str, Image.Image] = {}
        self.meta: dict[str, dict] = {}
        self.counter = 0
        self.repair_counter = 0
        # 原图保护（docs/ai_local_regeneration_protection.md）：
        # raw：各版本在原图原生色彩空间（原 ICC）下的 8 位 RGB 像素；root_of：版本所属原图；
        # write_masks：从原图到该版本的累计授权修改范围（布尔蒙版）。
        self.raw: dict[str, np.ndarray] = {}
        self.root_of: dict[str, str] = {}
        self.write_masks: dict[str, np.ndarray] = {}
        # 编辑层（docs/edit_layers_spec.md）：按 id 保存补丁层，记录每个 root 最新版本。
        self.edits: dict[str, dict] = {}
        self.edit_counter = 0
        self.latest_by_root: dict[str, str] = {}

    # -- 内部工具 ----------------------------------------------------------

    def _next_id(self) -> str:
        self.counter += 1
        return f"img_{self.counter:03d}"

    def _image_info(self, image_id: str) -> dict:
        img = self.images[image_id]
        meta = self.meta.get(image_id, {})
        name = meta.get("name") or f"{image_id}.png"
        color = meta.get("color") or {}
        return {
            "id": image_id,
            "name": name,
            "width": img.size[0],
            "height": img.size[1],
            "preview": imaging.to_preview_data_url(img),
            "warning": color.get("raw_note") or color.get("note", ""),
            "color_profile": color.get("display_name") or "sRGB",
            "has_icc": bool(color.get("icc")),
            "locked": bool(meta.get("locked", False)),
            "is_original": bool(meta.get("is_original", False)),
            "edit_id": meta.get("edit_id"),
            "root_id": meta.get("root_id") or self.root_of.get(image_id, image_id),
        }

    def _store_image(self, img: Image.Image, name: str, meta: dict) -> str:
        image_id = self._next_id()
        self.images[image_id] = img
        record = dict(meta)
        record["name"] = name
        record.setdefault("parent_id", None)
        record.setdefault("label", "原图")
        record.setdefault("mode_used", None)
        record.setdefault("elapsed_ms", None)
        record.setdefault("note", "")
        if record.get("parent_id") is None:
            record.setdefault("locked", True)
            record.setdefault("is_original", True)
            record.setdefault("edit_ids", [])
            record.setdefault("edit_id", None)
            record.setdefault("root_id", image_id)
            self.root_of.setdefault(image_id, image_id)
            self.latest_by_root.setdefault(image_id, image_id)
        self.meta[image_id] = record
        if record.get("parent_id") is None and "color" not in record:
            buf = guard.png(img)
            with Image.open(io.BytesIO(buf)) as im:
                self.sources[image_id] = dict(data=buf, record=guard.describe(im, buf))
            self._register_origin(image_id, img, np.array(img))
        return image_id

    def _load_config(self) -> dict:
        return config_mod.load_config(self.config_dir)

    def _register_origin(self, image_id: str, img: Image.Image, raw: Any) -> None:
        """登记原图的原生像素副本与初始授权范围（全 False，原图本身不允许任何写入）。"""
        if (
            isinstance(raw, np.ndarray)
            and raw.dtype == np.uint8
            and raw.shape == (img.size[1], img.size[0], 3)
        ):
            raw.flags.writeable = False
            self.raw[image_id] = raw
        self.root_of[image_id] = image_id
        self.write_masks[image_id] = np.zeros((img.size[1], img.size[0]), dtype=bool)
        meta = self.meta.setdefault(image_id, {})
        meta["locked"] = True
        meta["is_original"] = True
        meta["edit_ids"] = []
        meta["edit_id"] = None
        meta["root_id"] = image_id
        self.latest_by_root[image_id] = image_id

    # -- 配置 --------------------------------------------------------------

    def bootstrap(self) -> dict:
        """应用启动信息：版本与安全配置视图。"""
        try:
            cfg = self._load_config()
            return {"ok": True, "version": VERSION, "config": cfg}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def _provider(self, cfg: dict):
        """获取当前配置对应的提供方（测试可注入 provider_factory）。"""
        factory = getattr(self, "provider_factory", None) or get_provider
        return factory(cfg)

    def test_connection(self) -> dict:
        """检查 Codex 登录状态。"""
        try:
            cfg = self._load_config()
            provider = self._provider(cfg)
            result = provider.test()
            return {"ok": bool(result.get("ok")), "detail": str(result.get("detail") or "")}
        except ProviderError as exc:
            return {"ok": False, "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "detail": _clean_error(exc)}

    def app_info(self) -> dict:
        """应用与配置目录信息。"""
        try:
            return {
                "ok": True,
                "version": VERSION,
                "config_dir": str(config_mod.get_config_dir(self.config_dir)),
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    # -- 文件对话框 --------------------------------------------------------

    @staticmethod
    def _first_window() -> tuple[Any, Optional[str]]:
        """返回 (窗口对象, 错误信息)。没有窗口时安全降级。"""
        try:
            import webview  # 延迟导入，单元测试环境无窗口时也能安全处理
        except Exception as exc:  # noqa: BLE001
            return None, f"当前环境不支持文件对话框：{type(exc).__name__}"
        windows = getattr(webview, "windows", None)
        if not windows:
            return None, "当前没有可用窗口，无法打开文件对话框"
        try:
            return windows[0], None
        except Exception:  # noqa: BLE001
            return None, "当前没有可用窗口，无法打开文件对话框"

    @staticmethod
    def _dialog_types(save: bool) -> tuple[Any, Any]:
        """返回 (OPEN 类型, SAVE 类型)，兼容新旧 pywebview 常量。"""
        try:
            from webview import FileDialog
            return FileDialog.OPEN, FileDialog.SAVE
        except Exception:  # noqa: BLE001
            from webview import OPEN_DIALOG, SAVE_DIALOG
            return OPEN_DIALOG, SAVE_DIALOG

    # -- 图片导入 ----------------------------------------------------------

    def pick_image(self) -> dict:
        """打开文件对话框选择图片并载入。"""
        try:
            window, err = self._first_window()
            if window is None:
                return {"ok": False, "error": err or "当前没有可用窗口"}
            open_type, _save_type = self._dialog_types(save=False)
            try:
                result = window.create_file_dialog(
                    open_type,
                    allow_multiple=False,
                    file_types=(f"图片文件 ({_IMAGE_WILDCARDS})", "所有文件 (*.*)"),
                )
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": f"打开文件对话框失败：{type(exc).__name__}"}
            path = self._extract_dialog_path(result)
            if not path:
                return {"ok": False, "canceled": True}
            return self.load_image_path(path)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    @staticmethod
    def _extract_dialog_path(result: Any) -> Optional[str]:
        if result is None:
            return None
        if isinstance(result, str):
            return result.strip() or None
        if isinstance(result, (list, tuple)):
            for item in result:
                if isinstance(item, str) and item.strip():
                    return item
            return None
        return str(result).strip() or None

    def load_image_path(self, path: str) -> dict:
        """从本地路径载入图片作为新原图。"""
        try:
            if not isinstance(path, str) or not path.strip():
                return {"ok": False, "error": "请提供有效的图片路径"}
            p = Path(path)
            if not p.is_file():
                return {"ok": False, "error": "找不到指定的图片文件"}
            data = p.read_bytes()
            return self._load_bytes(data, p.name, str(p.resolve()))
        except Exception as exc:
            return {"ok": False, "error": _clean_error(exc)}

    def _load_bytes(self, data, name, path=None):
        try:
            with Image.open(io.BytesIO(data)) as im:
                record = guard.describe(im, data)
                img, color = imaging._prepare_rgb_with_color(im)
            if record["bits"] != 8 or record["frames"] != 1 or record["alpha"] or record["hdr_or_aux"]:
                color.update(_raw_pixels=None, raw_exact=False,
                             raw_note="位深、透明度、多帧或 HDR 辅助信息无法完整保留，仅支持预览或未验收副本")
            raw = color.pop("_raw_pixels", None)
            image_id = self._store_image(img, Path(name).name, {"parent_id": None, "label": "原图", "color": color})
            self._register_origin(image_id, img, raw)
            # A fresh original invalidates outstanding previews, even at identical dimensions.
            for uid in list(self.fusions):
                self.fusion_cancel(uid)
            for key in list(self._adobe_jobs):
                self.adobe_stop(key)
            self.sources[image_id] = dict(path=path, record=record, data=None if path else data)
            return {"ok": True, "image": self._image_info(image_id)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def import_image_dataurl(self, data_url: str, name: Optional[str] = None) -> dict:
        """从拖拽得到的 data URL 载入图片作为新原图。"""
        try:
            if not isinstance(data_url, str) or not data_url.strip():
                return {"ok": False, "error": "图片数据为空"}
            data = base64.b64decode(data_url.split(",")[-1], validate=True)
            return self._load_bytes(data, name or f"拖入图片_{self.counter + 1}.png")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    # -- 分析与生成 --------------------------------------------------------

    def confirm_limit(self, image_id, hint=None):
        if image_id not in self.images:
            return {"ok":False,"error":"当前照片不存在"}
        self.limits[image_id] = imaging.normalize_bbox(hint) if hint else None
        return {"ok":True}

    def analyze_problem(self, image_id: str, description: str, hint_box: Any = None) -> dict:
        """把图片与问题描述交给提供方，返回 analysis 与实际运行模式。"""
        try:
            if image_id not in self.images:
                return {"ok": False, "error": "找不到指定的图片，请重新选择照片"}
            text = (description or "").strip() if isinstance(description, str) else ""
            if not text:
                return {"ok": False, "error": "请先描述要修改的问题"}
            hint = imaging.normalize_bbox(hint_box) if hint_box is not None else None
            if hint_box is not None and hint is None:
                return {"ok": False, "error": "框选范围格式不正确"}
            cfg = self._load_config()
            provider = self._provider(cfg)
            analysis = provider.analyze(self.images[image_id], text, hint)
            if hint:
                a, b, c, d = analysis["bbox"]
                clip = [max(a,hint[0]), max(b,hint[1]), min(c,hint[2]), min(d,hint[3])]
                if clip[0] >= clip[2] or clip[1] >= clip[3]:
                    raise ValueError("模型选区在授权框外，请重新指定")
                analysis["bbox"] = clip
            self.limits[image_id] = hint
            return {"ok": True, "analysis": analysis}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def _synthesize_patch(
        self,
        base_img: Image.Image,
        mask_arr: np.ndarray,
        description: str,
        instruction: str,
        feather: float,
        color_match: bool = True,
        poisson: bool = False,
    ) -> dict:
        """以 base_img 为上下文裁切、调提供方（含分块）并计算补丁；不修改任何状态。"""
        mask_b = np.asarray(mask_arr, dtype=bool)
        bounds = imaging.mask_bounds_normalized(mask_b)
        if bounds is None:
            raise ValueError("蒙版为空，请先框选或涂抹要修改的区域")
        crop = imaging.make_edit_crop(base_img, mask_b, bounds)
        crop_pil = crop["crop_pil"]
        crop_box = crop["crop_box"]
        mask_crop = crop["mask_crop"]
        if not mask_crop.any():
            raise ValueError("蒙版为空，请先框选或涂抹要修改的区域")
        try:
            feather_v = float(feather)
        except (TypeError, ValueError):
            feather_v = 0.012
        feather_v = max(0.0, min(0.2, feather_v))

        cfg = self._load_config()
        provider = self._provider(cfg)

        crop_side = int(crop["size"][0])
        tiles = imaging.plan_edit_tiles(crop_side, mask_crop)
        edit_tiles = [t for t in tiles if t.get("needs_edit")]
        if not edit_tiles:
            edit_tiles = [tiles[0]]
        single_full = len(tiles) == 1

        tile_info = []
        results: dict[int, Image.Image] = {}
        modes: list[str] = []
        for tile in edit_tiles:
            wx0, wy0, wx1, wy1 = [int(v) for v in tile["window"]]
            tile_pil = crop_pil.crop((wx0, wy0, wx1, wy1))
            tile_mask = mask_crop[wy0:wy1, wx0:wx1]
            try:
                gen_tile, tile_mode = provider.edit(
                    tile_pil, tile_mask, instruction or "", description or ""
                )
            except Exception as exc:  # noqa: BLE001
                if len(edit_tiles) > 1:
                    raise ProviderError(
                        f"分块重绘第 {len(modes) + 1}/{len(edit_tiles)} 块失败：{_clean_error(exc)}"
                    ) from exc
                raise
            tile_info.append(dict(window=[wx0,wy0,wx1,wy1], sent_source=list(tile_pil.size),
                                  returned=list(gen_tile.size),mode=tile_mode))
            if getattr(provider, "thread_id", None):
                tile_info[-1].update(thread_id=provider.thread_id, model=cfg["model"], effort=cfg["effort"])
            results[tile["index"]] = gen_tile
            modes.append(tile_mode)

        if modes and all(m == "demo_local" for m in modes):
            mode_used = "demo_local"
        elif any(m == "masked_edit" for m in modes):
            mode_used = "masked_edit"
        elif any(m == "demo_local" for m in modes):
            mode_used = "demo_local"
        else:
            mode_used = "prompt_only_fallback"

        side_w = crop_box[2] - crop_box[0]
        side_h = crop_box[3] - crop_box[1]
        if single_full:
            gen_img = results[edit_tiles[0]["index"]].convert("RGB")
            gen_fit = gen_img
            if gen_fit.size != (side_w, side_h):
                gen_fit = gen_fit.resize((side_w, side_h), Image.LANCZOS)
        else:
            gen_crop = imaging.compose_generated_crop(crop_pil, mask_crop, tiles, results)
            gen_fit = gen_crop
            if gen_fit.size != (side_w, side_h):
                gen_fit = gen_fit.resize((side_w, side_h), Image.LANCZOS)

        patch = imaging.compute_patch(
            base_img,
            gen_fit,
            crop_box,
            mask_b,
            feather_v,
            color_match=bool(color_match),
            poisson=bool(poisson),
        )
        return {
            "patch": patch,
            "mode_used": mode_used,
            "tiles": len(edit_tiles),
            "crop_side": crop_side,
            "feather": feather_v,
            "crop_box": crop_box,
            "source": source_record(gen_fit,crop_box),
            "transform": {"crop_box": list(crop_box), "tiles":tile_info},
        }

    @staticmethod
    def _patch_hard_mask(patch: dict, size: tuple[int, int]) -> np.ndarray:
        width, height = int(size[0]), int(size[1])
        mask = np.zeros((height, width), dtype=bool)
        try:
            x0, y0, x1, y1 = [int(v) for v in patch["bbox"]]
        except (KeyError, TypeError, ValueError):
            return mask
        x0 = max(0, min(width, x0))
        x1 = max(x0, min(width, x1))
        y0 = max(0, min(height, y0))
        y1 = max(y0, min(height, y1))
        alpha = np.asarray(patch.get("alpha"))
        if alpha.ndim != 2 or alpha.shape != (y1 - y0, x1 - x0):
            return mask
        if x1 > x0 and y1 > y0:
            mask[y0:y1, x0:x1] = alpha > 0.5
        return mask

    def _edit_hard_mask(self, edit: dict, size: tuple[int, int]) -> np.ndarray:
        return self._patch_hard_mask(edit, size)

    def _version_enabled_ids(self, image_id: Optional[str]) -> Optional[set[str]]:
        """某个版本实际应用的 edit id 集合；版本没有 edit_ids 信息时返回 None（沿用全局开关）。"""
        if not image_id:
            return None
        meta = self.meta.get(image_id)
        if not isinstance(meta, dict) or "edit_ids" not in meta:
            return None
        return set(meta.get("edit_ids") or [])

    def _sync_enabled_to_version(self, image_id: str, root_id: str) -> bool:
        """把全局启用开关对齐到指定版本实际应用的图层（撤销回旧版本后再操作时用）。"""
        meta = self.meta.get(image_id)
        if not isinstance(meta, dict) or "edit_ids" not in meta:
            return False
        allowed = set(meta.get("edit_ids") or [])
        for e in self.edits.values():
            if e.get("root_id") == root_id:
                e["enabled"] = e["id"] in allowed
        return True

    def _check_base_version(self, base_image_id: str, root_id: str) -> Optional[str]:
        """校验可选的基准版本参数：通过返回 None，否则返回中文错误。"""
        if base_image_id not in self.images:
            return "找不到指定的图片版本"
        base_root = (
            self.root_of.get(base_image_id)
            or self.meta.get(base_image_id, {}).get("root_id")
            or base_image_id
        )
        if base_root != root_id:
            return "该版本不属于这张原图，无法在其上操作修复图层"
        return None

    def _compute_overlaps(
        self,
        edit_id: str,
        label: str,
        patch: dict,
        others: list[dict],
        size: tuple[int, int],
    ) -> list[dict]:
        new_mask = self._patch_hard_mask(patch, size)
        new_area = int(np.count_nonzero(new_mask))
        if new_area <= 0:
            return []
        overlaps: list[dict] = []
        for other in sorted(others, key=lambda e: int(e.get("order", 0))):
            if other.get("id") == edit_id:
                continue
            other_mask = self._edit_hard_mask(other, size)
            inter = int(np.count_nonzero(new_mask & other_mask))
            if inter <= 0:
                continue
            ratio = inter / float(new_area)
            if ratio >= 0.02:
                overlaps.append({
                    "edit_id": other.get("id"),
                    "label": other.get("label", ""),
                    "ratio": round(float(ratio), 3),
                })
        return overlaps

    def _mark_higher_needs_review(self, edit_id: str, root_id: str, order: int) -> None:
        for other in self.edits.values():
            if other.get("id") == edit_id or other.get("root_id") != root_id:
                continue
            if int(other.get("order", 0)) <= int(order) or not other.get("enabled"):
                continue
            for ov in other.get("overlaps") or []:
                if ov.get("edit_id") == edit_id and float(ov.get("ratio", 0.0)) >= 0.02:
                    other["needs_review"] = True
                    break

    def _layer_mask(self, edit: dict, size: tuple[int, int]) -> np.ndarray:
        spec = edit.get("mask_spec")
        return imaging.rasterize_mask(size, spec if isinstance(spec, dict) else {})

    def _combined_enabled_mask(self, layers: list[dict], size: tuple[int, int]) -> np.ndarray:
        mask = np.zeros((int(size[1]), int(size[0])), dtype=bool)
        for layer in layers:
            mask |= self._layer_mask(layer, size)
        return mask

    def _build_version_raw(
        self,
        result_img: Image.Image,
        root_id: str,
        combined_mask: np.ndarray,
        layers=(),
    ) -> tuple[Optional[np.ndarray], bool, str]:
        root_color = self.meta.get(root_id, {}).get("color") or {}
        root_raw = self.raw.get(root_id)
        new_raw: Optional[np.ndarray] = None
        raw_preserved = False
        raw_note = str(root_color.get("raw_note") or "")
        if root_raw is not None:
            if root_color.get("working_converted") and root_color.get("icc"):
                try:
                    converted = imaging.srgb_to_profile(result_img, root_color["icc"])
                    new_raw = root_raw.copy()
                    if isinstance(combined_mask, np.ndarray) and combined_mask.any():
                        # Leave untouched boundary pixels in the native ICC representation.
                        changed = combined_mask & np.any(np.asarray(result_img) != np.asarray(self.images[root_id]), axis=2)
                        new_raw[changed] = np.asarray(converted, dtype=np.uint8)[changed]
                    raw_preserved = True
                except Exception as exc:  # noqa: BLE001
                    new_raw = None
                    raw_note = f"蒙版内生成像素转回原图 ICC 失败：{type(exc).__name__}"
            else:
                new_raw = np.asarray(result_img, dtype=np.uint8).copy()
                raw_preserved = True
        elif not raw_note:
            raw_note = "源图不是 8 位 RGB，或带 EXIF 方向旋转，未保留原生像素布局"
        if new_raw is not None:
            # 已在原 ICC 中完成处理的外部补丁直接写回，避开 sRGB 往返。
            covered = None
            if not any(e.get("native") is not None for e in layers):
                layers = ()
            for e in reversed(layers):
                if e.get("native") is not None:
                    region = self._layer_mask(e, result_img.size)
                    if covered is not None:
                        region &= ~covered
                    x, y, r, b = e["bbox"]
                    cut = region[y:b, x:r]
                    new_raw[y:b, x:r][cut] = e["native"][cut]
                if covered is None:
                    covered = np.zeros_like(combined_mask)
                if e.get("transform", {}).get("spill"):
                    # Transparent, non-target pixels still belong to the lower native layer.
                    x, y, r, b = e["bbox"]
                    covered[y:b, x:r] |= e["alpha"] > 0
                else:
                    covered |= self._layer_mask(e, result_img.size)
            if not np.array_equal(new_raw[~combined_mask], root_raw[~combined_mask]):
                raise ValueError("原生像素合成越界，已阻止保存")
        return new_raw, raw_preserved, raw_note

    def _store_recomposite(
        self,
        root_id: str,
        parent_id: str,
        label: str,
        note: str,
        mode_used: str,
        edit_id: Optional[str] = None,
    ) -> dict:
        root_img = self.images[root_id]
        size = root_img.size
        enabled = sorted(
            [e for e in self.edits.values() if e.get("root_id") == root_id and e.get("enabled")],
            key=lambda e: int(e.get("order", 0)),
        )
        result_img = imaging.composite_edits(root_img, enabled)
        combined_mask = self._combined_enabled_mask(enabled, size)
        new_raw, raw_preserved, _raw_note = self._build_version_raw(result_img, root_id, combined_mask, enabled)
        parent_meta = self.meta.get(parent_id, {}) or self.meta.get(root_id, {})
        root_meta = self.meta.get(root_id, {})
        parent_name = str(parent_meta.get("name") or f"{root_id}.png")
        stem, ext = os.path.splitext(parent_name)
        new_name = f"{stem}_{str(label).replace(' ', '')}{ext or '.png'}"
        new_id = self._store_image(
            result_img,
            new_name,
            {
                "parent_id": parent_id,
                "label": label,
                "mode_used": mode_used,
                "elapsed_ms": 0,
                "note": note,
                "color": root_meta.get("color") or parent_meta.get("color"),
                "root_id": root_id,
                "edit_ids": [e["id"] for e in enabled],
                "edit_id": edit_id,
                "locked": False,
                "is_original": False,
            },
        )
        self.root_of[new_id] = root_id
        self.latest_by_root[root_id] = new_id
        if raw_preserved and new_raw is not None:
            self.raw[new_id] = new_raw
            self.write_masks[new_id] = combined_mask
        return {
            "image": self._image_info(new_id),
            "parent_id": parent_id,
            "label": label,
            "mode_used": mode_used,
            "elapsed_ms": 0,
            "note": note,
            "edit_id": edit_id,
        }

    def generate(
        self,
        image_id: str,
        description: str,
        instruction: str,
        mask: Any,
        color_match: bool = True,
        poisson: bool = False,
    ) -> dict:
        return self._generate(image_id,description,instruction,mask,color_match,poisson)

    def _generate(self,image_id,description,instruction,mask,color_match,poisson,synth=None):
        """只接受内部验收的候选，外部桥接无法传入合成数组。"""
        try:
            started = time.perf_counter()
            if image_id not in self.images:
                return {"ok": False, "error": "找不到指定的图片，请重新选择照片"}
            if not isinstance(mask, dict):
                return {"ok": False, "error": "蒙版为空，请先框选或涂抹要修改的区域"}
            context_img = self.images[image_id]
            width, height = context_img.size
            mask = dict(mask)
            if self.limits.get(image_id):
                mask["limit"] = self.limits[image_id]
            mask_arr = imaging.rasterize_mask((width, height), mask)
            auth = guard.frozen(mask_arr)
            mask_arr.flags.writeable = False
            local_patch = mask.get("patch")
            if not mask_arr.any():
                return {"ok": False, "error": "蒙版为空，请先框选或涂抹要修改的区域"}

            bounds = imaging.mask_bounds_normalized(mask_arr)
            if bounds is None:
                return {"ok": False, "error": "蒙版为空，请先框选或涂抹要修改的区域"}

            try:
                feather = float(mask.get("feather", 0.012))
            except (TypeError, ValueError):
                feather = 0.012
            feather = max(0.0, min(0.2, feather))

            if synth is None and local_patch:
                synth = self._local_patch(image_id, mask_arr, local_patch, feather, color_match, poisson)
            elif synth is None:
                synth = self._synthesize_patch(context_img, mask_arr, description, instruction,
                                               feather, color_match=bool(color_match), poisson=bool(poisson))
            patch = synth["patch"]
            mode_used = synth["mode_used"]
            tiles_used = int(synth["tiles"])
            crop_side = int(synth["crop_side"])
            feather = float(synth["feather"])

            parent_meta = self.meta.get(image_id, {})
            root_id = self.root_of.get(image_id, image_id)
            root_img = self.images.get(root_id, context_img)
            rw, rh = root_img.size
            allowed_ids = set(parent_meta.get("edit_ids") or [])
            root_layers = [e for e in self.edits.values() if e.get("root_id") == root_id]
            # 以基准版本实际应用的图层为准：撤销回旧版本后再生成时，全局开关可能还停在新状态
            if not self._sync_enabled_to_version(image_id, root_id):
                allowed_ids = {e["id"] for e in root_layers if e.get("enabled")}
                for layer in root_layers:
                    layer["enabled"] = layer["id"] in allowed_ids
            old_enabled = sorted(
                [e for e in root_layers if e.get("enabled")],
                key=lambda e: int(e.get("order", 0)),
            )
            next_order = max([int(e.get("order", 0)) for e in root_layers], default=0) + 1

            provisional = {
                "order": next_order,
                "bbox": [int(v) for v in patch["bbox"]],
                "rgb": patch["rgb"],
                "alpha": patch["alpha"],
            }
            base_img = imaging.composite_edits(root_img, old_enabled)
            new_layers_preview = sorted(old_enabled + [provisional], key=lambda e: int(e.get("order", 0)))
            result_img = imaging.composite_edits(root_img, new_layers_preview)

            # 原图保护门禁（规范第 15、18 条）：新补丁在蒙版外差异必须为 0
            gate = imaging.diff_report(
                np.asarray(base_img, dtype=np.uint8),
                np.asarray(result_img, dtype=np.uint8),
                mask_arr,
            )
            if not gate["passed"]:
                return {
                    "ok": False,
                    "error": (
                        "原图保护校验未通过：蒙版外出现 "
                        f"{gate['outside_changed_pixels']} 个差异像素（各通道最大绝对差 "
                        f"{gate['outside_max_abs_diff']}），已拒绝保存该版本"
                    ),
                }

            if mode_used == unified_mod.UNIFIED_MODE:
                reviewed = synth["verification"]["rounds"][-1]["candidate_sha256"]
                if guard.sha(result_img.tobytes()) != reviewed:
                    return {"ok": False, "error": "待保存图像与 AI 评审候选图不一致，已停止保存"}

            # 分支规则：该版本 edit_ids 之外的旧层已在上面按基准版本对齐为关闭
            self.repair_counter += 1
            n = self.repair_counter
            label = f"修复 {n}"
            if mode_used == unified_mod.UNIFIED_MODE and synth.get("needs_review"):
                label += "（待复核）"
            self.edit_counter += 1
            edit_id = f"edit_{self.edit_counter:03d}"
            overlaps = self._compute_overlaps(edit_id, label, patch, old_enabled, (rw, rh))
            elapsed_ms = int(round((time.perf_counter() - started) * 1000))
            layer = {
                "id": edit_id,
                "order": next_order,
                "root_id": root_id,
                "label": label,
                "enabled": True,
                "needs_review": bool(synth.get("needs_review", False)),
                "image_id": None,
                "bbox": [int(v) for v in patch["bbox"]],
                "rgb": patch["rgb"],
                "alpha": patch["alpha"],
                "mask_spec": {**_normalize_mask_spec(mask), **auth},
                "feather": feather,
                "color_match": bool(color_match and not synth.get("transform",{}).get("direct")),
                "poisson": bool(poisson and not synth.get("transform",{}).get("direct")),
                "description": str(description or ""),
                "instruction": str(instruction or ""),
                "mode_used": mode_used,
                "tiles": tiles_used,
                "crop_side": crop_side,
                "elapsed_ms": elapsed_ms,
                "overlaps": overlaps,
            }

            if synth.get("native") is not None:
                layer["native"] = synth["native"]
            layer["transform"] = synth.get("transform", {})
            layer["source"] = synth.get("source")
            combined_mask = mask_arr.copy()
            for layer_e in old_enabled:
                combined_mask |= self._layer_mask(layer_e, (rw, rh))
            new_raw, raw_preserved, raw_note = self._build_version_raw(result_img, root_id, combined_mask, old_enabled + [layer])
            protection = {
                "policy": policy.POLICY_DOC,
                "policy_version": policy.POLICY_VERSION,
                "outside_changed_pixels": gate["outside_changed_pixels"],
                "outside_max_abs_diff": gate["outside_max_abs_diff"],
                "inside_changed_pixels": gate["inside_changed_pixels"],
                "raw_space_preserved": raw_preserved,
                "raw_note": raw_note,
            }

            note = _NOTE_BY_MODE.get(mode_used, "已完成局部修复")
            if synth.get("note"):
                note = str(synth["note"])
            if layer["transform"].get("fusion"):
                report=layer["transform"]["fusion"]
                note = f"融合 {report['candidate']} · 选区外差异为 0，请放大复核边缘"
                if layer["transform"].get("spill"):
                    correction = "细边去色" if report["options"].get("fringe") else "反光校正"
                    note = f"已完成{correction}，选区外差异为 0。请放大复核亮斑和同色物体。"
                elapsed_ms += report["elapsed_ms"]
            if mode_used != "demo_local" and tiles_used > 1:
                note = f"{note}（原分辨率分 {tiles_used} 块重绘）"
            parent_name = str(parent_meta.get("name") or f"{image_id}.png")
            stem, ext = os.path.splitext(parent_name)
            new_name = f"{stem}_{label.replace(' ', '')}{ext or '.png'}"
            final_layers = sorted(old_enabled + [layer], key=lambda e: int(e.get("order", 0)))
            if raw_preserved and image_id in self.raw and not imaging.diff_report(
                    self.raw[image_id], new_raw, mask_arr)["passed"]:
                raise ValueError("历史图层内容已变化，无法在当前选区内重建，请重新选择基准版本")
            new_id = self._store_image(
                result_img,
                new_name,
                {
                    "parent_id": image_id,
                    "label": label,
                    "mode_used": mode_used,
                    "elapsed_ms": elapsed_ms,
                    "note": note,
                    "tiles": tiles_used,
                    "crop_side": crop_side,
                    "color": parent_meta.get("color") or self.meta.get(root_id, {}).get("color"),
                    "protection": protection,
                    "root_id": root_id,
                    "edit_ids": [e["id"] for e in final_layers],
                    "edit_id": edit_id,
                    "locked": False,
                    "is_original": False,
                    "verification": synth.get("verification"),
                },
            )
            self.root_of[new_id] = root_id
            self.latest_by_root[root_id] = new_id
            layer["image_id"] = new_id
            if synth.get("verification") is not None:
                layer["verification"] = synth["verification"]
            self.edits[edit_id] = layer
            if raw_preserved and new_raw is not None:
                self.raw[new_id] = new_raw
                self.write_masks[new_id] = combined_mask
            result_payload = {
                "image": self._image_info(new_id),
                "parent_id": image_id,
                "label": label,
                "mode_used": mode_used,
                "elapsed_ms": elapsed_ms,
                "note": note,
                "tiles": tiles_used,
                "crop_side": crop_side,
                "protection": protection,
                "edit_id": edit_id,
                "overlaps": overlaps,
            }
            if synth.get("verification") is not None:
                result_payload["verification"] = synth["verification"]
            return {"ok": True, "result": result_payload}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    # -- 统一补丁替换：Codex 补丁 -> Photoshop 融合 -> Agent 核验 -> 二次处理 --

    def photoshop_status(self) -> dict:
        try:
            from . import photoshop

            return photoshop.status()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "available": False, "detail": _clean_error(exc)}

    def unified_start(
        self,
        image_id: str,
        spec: Any,
        description: str,
        instruction: str,
        options: Optional[dict] = None,
    ) -> dict:
        try:
            if image_id not in self.images:
                return {"ok": False, "error": "找不到指定的图片，请重新选择照片"}
            if not isinstance(spec, dict):
                return {"ok": False, "error": "蒙版为空，请先框选或涂抹要修改的区域"}
            job_id = uuid.uuid4().hex[:12]
            try:
                saved_spec = json.loads(json.dumps(spec))
                saved_options = json.loads(json.dumps(options or {}))
            except (TypeError, ValueError):
                return {"ok": False, "error": "无法冻结选区或处理参数，请重新选择"}
            job = {
                "job_id": job_id,
                "image_id": image_id,
                "spec": saved_spec,
                "description": str(description or ""),
                "instruction": str(instruction or ""),
                "options": saved_options,
                "revision": self._revision(image_id),
                "cancel": threading.Event(),
                "lock": threading.Lock(),
                "created": time.time(),
                "status": {
                    "stage": "queued",
                    "message": "已准备，点击开始后生成补丁",
                    "round": 0,
                },
            }
            self.unified_jobs[job_id] = job
            if len(self.unified_jobs) > 8:
                old = sorted(
                    self.unified_jobs.items(), key=lambda kv: kv[1].get("created", 0)
                )
                for old_id, old_job in old[:-8]:
                    if old_id != job_id and not old_job["lock"].locked():
                        self.unified_jobs.pop(old_id, None)
            return {"ok": True, "job_id": job_id, "image_id": image_id}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def unified_status(self, job_id: str) -> dict:
        job = self.unified_jobs.get(job_id)
        if not job:
            return {"ok": False, "error": "任务不存在或已结束"}
        return {"ok": True, "job_id": job_id, **dict(job.get("status") or {})}

    def unified_run(self, job_id: str) -> dict:
        job = self.unified_jobs.get(job_id)
        if not job:
            return {"ok": False, "error": "任务不存在或已结束"}
        if not job["lock"].acquire(False):
            return {"ok": False, "error": "该补丁替换任务正在运行，请稍候"}

        def progress(stage: str, message: str, round_no: int = 0) -> None:
            job["status"] = {
                "stage": stage,
                "message": message,
                "round": int(round_no or 0),
                "updated": time.time(),
            }

        try:
            if job.get("started"):
                return {"ok": False, "error": "该任务已执行，请重新创建修图任务"}
            job["started"] = True
            reply = unified_mod.run_unified_job(self, job, progress)
            if reply.get("ok"):
                verification = (reply.get("result") or {}).get("verification") or {}
                progress("done", verification["note"], verification["final_round"])
            else:
                job["status"] = {
                    "stage": "failed",
                    "message": str(reply.get("error") or "补丁替换失败"),
                    "round": int((job.get("status") or {}).get("round", 0)),
                    "updated": time.time(),
                }
            return reply
        finally:
            job["lock"].release()

    def unified_cancel(self, job_id: str) -> dict:
        job = self.unified_jobs.get(job_id)
        if job:
            job["cancel"].set()
            job["status"] = {
                "stage": "cancelling",
                "message": "正在取消补丁替换…",
                "round": int((job.get("status") or {}).get("round", 0)),
                "updated": time.time(),
            }
        return {"ok": True}

    def unified_replace(
        self,
        image_id: str,
        spec: Any,
        description: str,
        instruction: str,
        options: Optional[dict] = None,
    ) -> dict:
        started = self.unified_start(image_id, spec, description, instruction, options)
        if not started.get("ok"):
            return started
        return self.unified_run(started["job_id"])

    # -- 编辑层管理 --------------------------------------------------------

    def list_edits(self, image_id: str) -> dict:
        try:
            if image_id not in self.images:
                return {"ok": False, "error": "找不到指定的图片版本"}
            root_id = (
                self.root_of.get(image_id)
                or self.meta.get(image_id, {}).get("root_id")
                or image_id
            )
            if root_id not in self.images:
                root_id = image_id
            root_meta = self.meta.get(root_id, {})
            root_img = self.images[root_id]
            # 列表按“这个版本实际应用的图层”显示勾选状态，保证与画面一致（撤销回旧版本后尤其重要）
            effective_ids = self._version_enabled_ids(image_id)
            rows = []
            for e in sorted(
                [e for e in self.edits.values() if e.get("root_id") == root_id],
                key=lambda x: int(x.get("order", 0)),
            ):
                rows.append({
                    "id": e["id"],
                    "order": int(e.get("order", 0)),
                    "label": e.get("label", ""),
                    "enabled": (e["id"] in effective_ids) if effective_ids is not None else bool(e.get("enabled")),
                    "needs_review": bool(e.get("needs_review")),
                    "can_reblend": bool(e.get("source")) and e.get("mode_used") != unified_mod.UNIFIED_MODE,
                    "verification": e.get("verification"),
                    "transform": e.get("transform", {}),
                    "mask_sha256": (e.get("mask_spec") or {}).get("mask_sha256"),
                    "bbox_px": [int(v) for v in e.get("bbox", [])],
                    "overlaps": [dict(ov) for ov in (e.get("overlaps") or [])],
                    "instruction": e.get("instruction", ""),
                    "color_match": e.get("color_match"),
                    "poisson": e.get("poisson"),
                    "feather": e.get("feather", 0.0),
                    "mode_used": e.get("mode_used"),
                })
            original = {
                "id": root_id,
                "name": root_meta.get("name") or f"{root_id}.png",
                "width": root_img.size[0],
                "height": root_img.size[1],
                "locked": bool(root_meta.get("locked", False)),
            }
            return {"ok": True, "root_id": root_id, "original": original, "edits": rows}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def set_edit_enabled(
        self,
        edit_id: str,
        enabled: Any,
        base_image_id: Optional[str] = None,
    ) -> dict:
        try:
            if edit_id not in self.edits:
                return {"ok": False, "error": "找不到这条修复记录"}
            record = self.edits[edit_id]
            root_id = record.get("root_id")
            if not root_id or root_id not in self.images:
                return {"ok": False, "error": "找不到指定的图片版本"}
            if base_image_id:
                bad = self._check_base_version(base_image_id, root_id)
                if bad:
                    return {"ok": False, "error": bad}
                # 以正在显示的版本为起点切换，撤销回旧版本后再点开关也不会丢层
                self._sync_enabled_to_version(base_image_id, root_id)
            flag = bool(enabled)
            record["enabled"] = flag
            if flag:
                record["needs_review"] = False
            else:
                self._mark_higher_needs_review(edit_id, root_id, int(record.get("order", 0)))
            parent_id = base_image_id or self.latest_by_root.get(root_id, root_id)
            result = self._store_recomposite(
                root_id,
                parent_id,
                "重新合成",
                "已按启用的修复图层重新合成",
                "recomposite",
                edit_id=None,
            )
            return {"ok": True, "result": result}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def remove_edit(self, edit_id: str, base_image_id: Optional[str] = None) -> dict:
        try:
            if edit_id not in self.edits:
                return {"ok": False, "error": "找不到这条修复记录"}
            record = self.edits[edit_id]
            root_id = record.get("root_id")
            if not root_id or root_id not in self.images:
                return {"ok": False, "error": "找不到指定的图片版本"}
            if base_image_id:
                bad = self._check_base_version(base_image_id, root_id)
                if bad:
                    return {"ok": False, "error": bad}
                self._sync_enabled_to_version(base_image_id, root_id)
            removed = {"id": edit_id, "label": record.get("label", "")}
            self._mark_higher_needs_review(edit_id, root_id, int(record.get("order", 0)))
            del self.edits[edit_id]
            parent_id = base_image_id or self.latest_by_root.get(root_id, root_id)
            result = self._store_recomposite(
                root_id,
                parent_id,
                "重新合成",
                "已按启用的修复图层重新合成",
                "recomposite",
                edit_id=None,
            )
            result["removed"] = removed
            return {"ok": True, "result": result}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def regenerate_edit(
        self,
        edit_id: str,
        instruction: Optional[str] = None,
        description: Optional[str] = None,
        base_image_id: Optional[str] = None,
    ) -> dict:
        try:
            if edit_id not in self.edits:
                return {"ok": False, "error": "找不到这条修复记录"}
            layer = self.edits[edit_id]
            root_id = layer.get("root_id") or edit_id
            root_img = self.images.get(root_id)
            if root_img is None:
                return {"ok": False, "error": "找不到指定的图片版本"}
            if base_image_id:
                bad = self._check_base_version(base_image_id, root_id)
                if bad:
                    return {"ok": False, "error": bad}
                self._sync_enabled_to_version(base_image_id, root_id)
            if (layer.get("transform") or {}).get("backend")=="cloud":
                raise ValueError("请在补丁来源重新确认云端生成，避免意外发送或计费")
            if layer.get("mode_used")=="local_patch":
                raise ValueError("请重新导入本地补丁")
            size = root_img.size
            mask_spec = layer.get("mask_spec") if isinstance(layer.get("mask_spec"), dict) else {}
            mask_arr = imaging.rasterize_mask(size, mask_spec)
            if not mask_arr.any():
                return {"ok": False, "error": "蒙版为空，请先框选或涂抹要修改的区域"}
            order = int(layer.get("order", 0))
            lower = sorted(
                [
                    e for e in self.edits.values()
                    if e.get("root_id") == root_id
                    and e.get("id") != edit_id
                    and int(e.get("order", 0)) < order
                    and e.get("enabled")
                ],
                key=lambda e: int(e.get("order", 0)),
            )
            context_img = imaging.composite_edits(root_img, lower)
            new_instruction = (
                layer.get("instruction", "") if instruction is None else str(instruction or "")
            )
            new_description = (
                layer.get("description", "") if description is None else str(description or "")
            )
            feather = float(layer.get("feather", 0.012))
            color_match = bool(layer.get("color_match", True))
            poisson = bool(layer.get("poisson", False))

            started = time.perf_counter()
            if layer.get("mode_used") == unified_mod.UNIFIED_MODE:
                if not layer.get("enabled"):
                    return {"ok": False, "error": "请先启用待重生成的图层，以便评审最终画面"}
                higher = sorted(
                    (e for e in self.edits.values() if e.get("root_id") == root_id
                     and e.get("enabled") and int(e.get("order", 0)) > order),
                    key=lambda e: int(e["order"]),
                )
                job = dict(image_id=base_image_id or self.latest_by_root.get(root_id, root_id),
                           spec=guard.frozen(mask_arr), description=new_description,
                           instruction=new_instruction)
                reviewed = unified_mod.run_unified_job(
                    self, job, layer_context=context_img, upper_layers=tuple(higher)
                )
                if not reviewed.get("ok"):
                    return reviewed
                synth = reviewed["synth"]
            else:
                synth = self._synthesize_patch(
                    context_img, mask_arr, new_description, new_instruction, feather,
                    color_match=color_match, poisson=poisson,
                )
            elapsed_ms = int(round((time.perf_counter() - started) * 1000))
            patch = synth["patch"]
            mode_used = synth["mode_used"]
            tiles_used = int(synth["tiles"])
            crop_side = int(synth["crop_side"])

            others_enabled = sorted(
                [
                    e for e in self.edits.values()
                    if e.get("root_id") == root_id and e.get("id") != edit_id and e.get("enabled")
                ],
                key=lambda e: int(e.get("order", 0)),
            )
            overlaps = self._compute_overlaps(
                edit_id, str(layer.get("label", "")), patch, others_enabled, size
            )
            staged = dict(layer)
            staged.pop("native", None)
            staged["transform"] = synth.get("transform", {})
            staged["source"] = synth.get("source")
            staged.update({
                "bbox": [int(v) for v in patch["bbox"]],
                "rgb": patch["rgb"],
                "alpha": patch["alpha"],
                "mode_used": mode_used,
                "tiles": tiles_used,
                "crop_side": crop_side,
                "elapsed_ms": elapsed_ms,
                "description": new_description,
                "instruction": new_instruction,
                "needs_review": bool(synth.get("needs_review")),
                "overlaps": overlaps,
            })
            verification = synth.get("verification")
            if verification:
                staged["verification"] = verification

            enabled_layers: list[dict] = []
            for e in self.edits.values():
                if e.get("root_id") != root_id or not e.get("enabled"):
                    continue
                enabled_layers.append(staged if e.get("id") == edit_id else e)
            enabled_layers.sort(key=lambda e: int(e.get("order", 0)))
            enabled_without = [e for e in enabled_layers if e.get("id") != edit_id]
            base_img = imaging.composite_edits(root_img, enabled_without)
            result_img = imaging.composite_edits(root_img, enabled_layers)
            if verification and guard.sha(result_img.tobytes()) != verification["rounds"][-1]["candidate_sha256"]:
                return {"ok": False, "error": "重生成图像与评审候选图不一致，已停止保存"}
            gate = imaging.diff_report(
                np.asarray(base_img, dtype=np.uint8),
                np.asarray(result_img, dtype=np.uint8),
                mask_arr,
            )
            if not gate["passed"]:
                return {
                    "ok": False,
                    "error": (
                        "原图保护校验未通过：蒙版外出现 "
                        f"{gate['outside_changed_pixels']} 个差异像素（各通道最大绝对差 "
                        f"{gate['outside_max_abs_diff']}），已拒绝保存该版本"
                    ),
                }

            combined_mask = self._combined_enabled_mask(enabled_layers, size)
            new_raw, raw_preserved, raw_note = self._build_version_raw(result_img, root_id, combined_mask, enabled_layers)
            protection = {
                "policy": policy.POLICY_DOC,
                "policy_version": policy.POLICY_VERSION,
                "outside_changed_pixels": gate["outside_changed_pixels"],
                "outside_max_abs_diff": gate["outside_max_abs_diff"],
                "inside_changed_pixels": gate["inside_changed_pixels"],
                "raw_space_preserved": raw_preserved,
                "raw_note": raw_note,
            }

            old_latest = self.latest_by_root.get(root_id, root_id)
            parent_version = base_image_id or old_latest
            parent_meta = self.meta.get(old_latest, {}) or self.meta.get(root_id, {})
            root_meta = self.meta.get(root_id, {})
            label = str(layer.get("label", ""))
            note = synth.get("note") or "已重新生成该区域（以上下层为上下文）"
            if verification:
                label = label.removesuffix("（待复核）")
                if staged["needs_review"]:
                    label += "（待复核）"
                staged["label"] = label
            parent_name = str(parent_meta.get("name") or f"{root_id}.png")
            stem, ext = os.path.splitext(parent_name)
            new_name = f"{stem}_{label.replace(' ', '')}{ext or '.png'}"
            new_id = self._store_image(
                result_img,
                new_name,
                {
                    "parent_id": parent_version,
                    "label": label,
                    "mode_used": mode_used,
                    "elapsed_ms": elapsed_ms,
                    "note": note,
                    "tiles": tiles_used,
                    "crop_side": crop_side,
                    "color": root_meta.get("color") or parent_meta.get("color"),
                    "protection": protection,
                    "root_id": root_id,
                    "edit_ids": [e["id"] for e in enabled_layers],
                    "edit_id": edit_id,
                    "verification": verification,
                    "locked": False,
                    "is_original": False,
                },
            )
            self.root_of[new_id] = root_id
            self.latest_by_root[root_id] = new_id
            staged["image_id"] = new_id
            self.edits[edit_id] = staged
            self._mark_higher_needs_review(edit_id, root_id, order)
            if raw_preserved and new_raw is not None:
                self.raw[new_id] = new_raw
                self.write_masks[new_id] = combined_mask
            return {
                "ok": True,
                "result": {
                    "image": self._image_info(new_id),
                    "parent_id": parent_version,
                    "label": label,
                    "verification": verification,
                    "mode_used": mode_used,
                    "elapsed_ms": elapsed_ms,
                    "note": note,
                    "tiles": tiles_used,
                    "crop_side": crop_side,
                    "protection": protection,
                    "edit_id": edit_id,
                    "overlaps": overlaps,
                },
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def check_edits(self, image_id: str) -> dict:
        """只读自检：接缝色差与纹理噪声比，不生成、不改状态。"""
        try:
            if image_id not in self.images:
                return {"ok": False, "error": "找不到指定的图片版本"}
            root_id = (
                self.root_of.get(image_id)
                or self.meta.get(image_id, {}).get("root_id")
                or image_id
            )
            if root_id not in self.images:
                root_id = image_id
            root_img = self.images[root_id]
            width, height = root_img.size
            all_layers = sorted(
                [e for e in self.edits.values() if e.get("root_id") == root_id],
                key=lambda x: int(x.get("order", 0)),
            )
            # 与 list_edits 一样按这个版本实际应用的图层计算，撤销回旧版本后自检结果也与画面一致
            effective_ids = self._version_enabled_ids(image_id)

            def _is_on(edit: dict) -> bool:
                if effective_ids is None:
                    return bool(edit.get("enabled"))
                return edit["id"] in effective_ids

            enabled_layers = [e for e in all_layers if _is_on(e)]
            final_img = imaging.composite_edits(root_img, enabled_layers)
            final_arr = np.asarray(final_img, dtype=np.uint8)
            final_f = final_arr.astype(np.float64)
            final_gray = cv2.cvtColor(final_arr, cv2.COLOR_RGB2GRAY)
            lap = cv2.Laplacian(final_gray, cv2.CV_64F)
            kernel = np.ones((5, 5), dtype=np.uint8)
            rows: list[dict] = []
            for e in all_layers:
                row = {
                    "edit_id": e["id"],
                    "label": e.get("label", ""),
                    "enabled": _is_on(e),
                    "seam_delta": None,
                    "noise_ratio": None,
                    "flag": "skip",
                }
                if not _is_on(e):
                    rows.append(row)
                    continue
                mask = self._edit_hard_mask(e, (width, height))
                mask_u8 = mask.astype(np.uint8)
                core = cv2.erode(mask_u8, kernel, iterations=1) > 0
                inner = mask & ~core
                outer = (cv2.dilate(mask_u8, kernel, iterations=1) > 0) & ~mask
                below = [
                    x for x in all_layers
                    if _is_on(x) and int(x.get("order", 0)) < int(e.get("order", 0))
                ]
                base_arr = np.asarray(
                    imaging.composite_edits(root_img, below), dtype=np.float64
                )
                if e is enabled_layers[-1] and not e.get("transform", {}).get("spill"):
                    hint = spill.nearby(base_arr, final_arr, mask)
                    if hint:
                        row["nearby_color"] = hint
                seam_raw = None
                if inner.any() and outer.any():
                    seam_raw = float(
                        np.linalg.norm(final_f[inner].mean(axis=0) - base_arr[outer].mean(axis=0))
                    )
                    row["seam_delta"] = round(seam_raw, 2)
                noise_raw = None
                if core.any() and outer.any():
                    denom = float(np.std(lap[outer]))
                    if denom >= 1e-6:
                        noise_raw = float(np.std(lap[core]) / denom)
                        row["noise_ratio"] = round(noise_raw, 2)
                check = False
                if seam_raw is not None and seam_raw > 15.0:
                    check = True
                if noise_raw is not None and not (0.35 <= noise_raw <= 1.8):
                    check = True
                row["flag"] = "check" if check else "ok"
                rows.append(row)
            return {"ok": True, "edits": rows}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def get_image(self, image_id: str) -> dict:
        """返回指定版本的图片信息（含预览 data URL）。"""
        try:
            if image_id not in self.images:
                return {"ok": False, "error": "找不到指定的图片版本"}
            return {"ok": True, "image": self._image_info(image_id)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    # -- 导出 --------------------------------------------------------------

    def export_image(self, image_id: str, fmt: str = "png", quality: int = 95) -> dict:
        """打开保存对话框导出成片。"""
        try:
            if image_id not in self.images:
                return {"ok": False, "error": "找不到指定的图片版本"}
            _pil_fmt, ext = _fmt_extension(fmt)
            window, err = self._first_window()
            if window is None:
                return {"ok": False, "error": err or "当前没有可用窗口"}
            _open_type, save_type = self._dialog_types(save=True)
            default_name = f"LocalRetouch_{image_id}.{ext}"
            try:
                result = window.create_file_dialog(
                    save_type,
                    save_filename=default_name,
                    directory=str(config_mod.get_config_dir(self.config_dir)/"exports"),
                    file_types=(f"图片文件 (*.{ext})", "所有文件 (*.*)"),
                )
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": f"打开保存对话框失败：{type(exc).__name__}"}
            path = self._extract_dialog_path(result)
            if not path:
                return {"ok": False, "canceled": True}
            out_path = self._ensure_extension(path, ext)
            return guard.export(self, image_id, out_path, fmt, quality)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def export_image_path(self, image_id: str, path: str, fmt: str = "png", quality: int = 95) -> dict:
        """按指定路径保存成片（供测试与内部使用），导出后重读文件做逐像素校验。"""
        try:
            if image_id not in self.images:
                return {"ok": False, "error": "找不到指定的图片版本"}
            if not isinstance(path, str) or not path.strip():
                return {"ok": False, "error": "请提供有效的导出路径"}
            return guard.export(self, image_id, path, fmt, quality)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    @staticmethod
    def _ensure_extension(path: str, ext: str) -> str:
        p = Path(path)
        if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
            return str(p)
        return str(p) + "." + ext

    def _save_image(self, image_id: str, path: str, fmt: str, quality: int) -> str:
        pil_fmt, _ext = _fmt_extension(fmt)
        p = Path(path)
        parent = p.parent
        if not parent.exists() or not parent.is_dir():
            raise ValueError(f"导出目录不存在：{parent}")
        img = self.images[image_id]
        try:
            quality_i = int(quality)
        except (TypeError, ValueError):
            quality_i = 95
        quality_i = max(1, min(100, quality_i))
        color = dict(self.meta.get(image_id, {}).get("color") or {})
        raw = self.raw.get(image_id)
        if raw is not None:
            # 母版从原图原生色彩空间的像素副本直接写出（规范第 13–16 条）：
            # 像素已是原 ICC 空间，禁止再转换；嵌入原 ICC 字节与元数据。
            color["working_converted"] = False
            if color.get("icc"):
                color["export_icc"] = color["icc"]
            imaging.save_image_with_color(
                Image.fromarray(raw, "RGB"),
                str(p),
                pil_fmt,
                quality=quality_i if pil_fmt in ("JPEG", "WEBP") else None,
                color=color,
            )
        else:
            # 源图无法保留原生像素（非 8 位 RGB / EXIF 旋转）：按原有 sRGB 工作图导出，
            # 由 _verify_export 如实报告未通过原因。
            imaging.save_image_with_color(
                img,
                str(p),
                pil_fmt,
                quality=quality_i if pil_fmt in ("JPEG", "WEBP") else None,
                color=color or None,
            )
        return str(p)

    def _verify_export(self, image_id: str, path: str, fmt: str) -> dict:
        """导出后重新读取最终文件，与原始照片逐像素比较并校验 ICC（规范第 16–19 条）。"""
        pil_fmt, _ext = _fmt_extension(fmt)
        root_id = self.root_of.get(image_id, image_id)
        root_color = self.meta.get(root_id, {}).get("color") or {}
        root_raw = self.raw.get(root_id)
        write_mask = self.write_masks.get(image_id)
        if image_id == root_id and self.meta[root_id].get("task"):
            root_raw = self.raw[self.meta[root_id]["task"]["parent_id"]]
            write_mask = self.global_masks[root_id]
        report: dict[str, Any] = {
            "policy": policy.POLICY_DOC,
            "policy_version": policy.POLICY_VERSION,
            "format": pil_fmt,
            "lossless_master": pil_fmt in policy.LOSSLESS_FORMATS,
            "passed": False,
            "outside_changed_pixels": None,
            "outside_max_abs_diff": None,
            "inside_changed_pixels": None,
            "icc_identical": None,
            "size_identical": None,
            "reasons": [],
            "notes": [],
        }
        reasons: list[str] = report["reasons"]
        notes: list[str] = report["notes"]
        if not report["lossless_master"]:
            reasons.append(f"{pil_fmt} 为有损编码，不能作为像素级无损母版，仅作分享副本")
        try:
            out_arr, out_icc, _out_size, out_mode = imaging.read_file_pixels(path)
        except Exception as exc:  # noqa: BLE001
            reasons.append(f"重新读取导出文件失败：{exc}")
            return report
        if out_mode != "RGB":
            reasons.append(f"导出文件通道模式为 {out_mode}，不是 8 位 RGB")
        if root_raw is None:
            reasons.append(str(root_color.get("raw_note") or "源图不是 8 位 RGB，未保留原生像素数据"))
            return report
        if not isinstance(write_mask, np.ndarray) or write_mask.shape != root_raw.shape[:2]:
            reasons.append("缺少与该版本对应的授权蒙版，无法逐像素比对")
            return report
        if out_arr.shape != root_raw.shape:
            report["size_identical"] = False
            reasons.append(
                f"导出尺寸 {out_arr.shape[1]}x{out_arr.shape[0]} 与原图 "
                f"{root_raw.shape[1]}x{root_raw.shape[0]} 不一致"
            )
            return report
        report["size_identical"] = True
        diff = imaging.diff_report(root_raw, out_arr, write_mask)
        report["outside_changed_pixels"] = diff["outside_changed_pixels"]
        report["outside_max_abs_diff"] = diff["outside_max_abs_diff"]
        report["inside_changed_pixels"] = diff["inside_changed_pixels"]
        if not diff["passed"]:
            reasons.append(
                f"选区外有 {diff['outside_changed_pixels']} 个像素不同，各通道最大绝对差 "
                f"{diff['outside_max_abs_diff']}（授权蒙版外不设容差、不排除边缘缓冲）"
            )
        orig_icc = root_color.get("icc")
        if orig_icc:
            same_icc = bool(out_icc) and bytes(out_icc) == bytes(orig_icc)
            report["icc_identical"] = same_icc
            if not same_icc:
                reasons.append("导出文件内嵌 ICC 与原图 ICC 字节不一致")
        else:
            notes.append("原图未标记 ICC，导出按 sRGB 嵌入标准 sRGB 配置；原色彩配置本身缺失")
        report["passed"] = len(reasons) == 0
        return report

    def _export_profile(self, image_id: str) -> str:
        color = self.meta.get(image_id, {}).get("color") or {}
        return str(color.get("export_profile") or color.get("display_name") or "sRGB")
