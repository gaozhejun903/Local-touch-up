"""前端桥接层：暴露给 JS 的 window.pywebview.api 对象。

所有公开方法都返回可 JSON 序列化的 dict，异常一律捕获并返回 {ok: False, error: 中文信息}。
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Optional

from PIL import Image

from . import config as config_mod
from . import imaging
from .providers import ProviderError, RelayProvider, get_provider

VERSION = "0.1.0"

_NOTE_BY_MODE = {
    "masked_edit": "已调用中转站图像编辑接口",
    "prompt_only_fallback": "该接口不支持蒙版，已退化为纯提示词编辑",
    "demo_local": "本地修补（未调用模型）",
}

_IMAGE_WILDCARDS = "*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.tif;*.tiff"


def _clean_error(exc: Exception) -> str:
    if isinstance(exc, ProviderError):
        return str(exc)
    msg = str(exc).strip() or type(exc).__name__
    return f"操作失败：{msg}"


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


class Api:
    """pywebview JS API 实现。config_dir 为空时按环境变量 / APPDATA 解析。"""

    def __init__(self, config_dir: Optional[str] = None) -> None:
        self.config_dir = config_dir
        self.images: dict[str, Image.Image] = {}
        self.meta: dict[str, dict] = {}
        self.counter = 0
        self.repair_counter = 0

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
            "color_profile": color.get("display_name") or "sRGB",
            "has_icc": bool(color.get("icc")),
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
        self.meta[image_id] = record
        return image_id

    def _load_config(self) -> dict:
        return config_mod.load_config(self.config_dir)

    # -- 配置 --------------------------------------------------------------

    def bootstrap(self) -> dict:
        """应用启动信息：版本与安全配置视图。"""
        try:
            cfg = self._load_config()
            return {"ok": True, "version": VERSION, "config": config_mod.safe_config(cfg)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def save_config(self, patch: dict) -> dict:
        """保存配置补丁，返回安全配置视图。"""
        try:
            if not isinstance(patch, dict):
                return {"ok": False, "error": "配置参数格式不正确"}
            safe = config_mod.save_config(patch, self.config_dir)
            return {"ok": True, "config": safe}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def _provider(self, cfg: dict):
        """获取当前配置对应的提供方（测试可注入 provider_factory）。"""
        factory = getattr(self, "provider_factory", None) or get_provider
        return factory(cfg)

    def test_connection(self) -> dict:
        """测试中转站连接。"""
        try:
            cfg = self._load_config()
            provider = self._provider(cfg)
            result = provider.test()
            return {"ok": bool(result.get("ok")), "detail": str(result.get("detail") or "")}
        except ProviderError as exc:
            return {"ok": False, "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "detail": _clean_error(exc)}

    def list_models(self, base_url: Optional[str] = None, api_key: Optional[str] = None) -> dict:
        """用设置表单里的地址与 Key（留空则用已保存配置）向中转站拉取可用模型列表。"""
        try:
            cfg = self._load_config()
            url = str(base_url).strip().rstrip("/") if isinstance(base_url, str) and base_url.strip() else str(cfg.get("base_url") or "")
            key = str(api_key).strip() if isinstance(api_key, str) and api_key.strip() else str(cfg.get("api_key") or "")
            if not url:
                return {"ok": False, "error": "请先填写中转站地址"}
            if not key:
                return {"ok": False, "error": "请先填写 API Key"}
            provider = RelayProvider(base_url=url, api_key=key, chat_model="", image_model="")
            models = provider.list_models()
            return {"ok": True, "models": models}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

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
            img, color = imaging.load_image_with_color(path)
            image_id = self._store_image(img, os.path.basename(path), {"parent_id": None, "label": "原图", "color": color})
            return {"ok": True, "image": self._image_info(image_id)}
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
            img, color = imaging.load_image_with_color(str(p))
            image_id = self._store_image(img, p.name, {"parent_id": None, "label": "原图", "color": color})
            return {"ok": True, "image": self._image_info(image_id)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def import_image_dataurl(self, data_url: str, name: Optional[str] = None) -> dict:
        """从拖拽得到的 data URL 载入图片作为新原图。"""
        try:
            if not isinstance(data_url, str) or not data_url.strip():
                return {"ok": False, "error": "图片数据为空"}
            img, color = imaging.image_from_data_url_with_color(data_url)
            display_name = (str(name).strip() if name else "") or f"拖入图片_{self.counter + 1}.png"
            image_id = self._store_image(img, display_name, {"parent_id": None, "label": "原图", "color": color})
            return {"ok": True, "image": self._image_info(image_id)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    # -- 分析与生成 --------------------------------------------------------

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
            return {"ok": True, "analysis": analysis}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def generate(
        self,
        image_id: str,
        description: str,
        instruction: str,
        mask: Any,
        color_match: bool = True,
        poisson: bool = False,
    ) -> dict:
        """按蒙版局部重绘并回贴到原图，存为新版本。"""
        try:
            started = time.perf_counter()
            if image_id not in self.images:
                return {"ok": False, "error": "找不到指定的图片，请重新选择照片"}
            if not isinstance(mask, dict):
                return {"ok": False, "error": "蒙版为空，请先框选或涂抹要修改的区域"}
            orig_img = self.images[image_id]
            width, height = orig_img.size
            mask_arr = imaging.rasterize_mask((width, height), mask)
            if not mask_arr.any():
                return {"ok": False, "error": "蒙版为空，请先框选或涂抹要修改的区域"}

            # 裁剪框以实际蒙版外接框为准（蒙版完全由 bbox 生成时与 bbox 一致）
            bounds = imaging.mask_bounds_normalized(mask_arr)
            if bounds is None:
                return {"ok": False, "error": "蒙版为空，请先框选或涂抹要修改的区域"}
            crop = imaging.make_edit_crop(orig_img, mask_arr, bounds)
            crop_pil = crop["crop_pil"]
            crop_box = crop["crop_box"]
            mask_crop = crop["mask_crop"]
            if not mask_crop.any():
                return {"ok": False, "error": "蒙版为空，请先框选或涂抹要修改的区域"}

            try:
                feather = float(mask.get("feather", 0.012))
            except (TypeError, ValueError):
                feather = 0.012
            feather = max(0.0, min(0.2, feather))

            cfg = self._load_config()
            provider = self._provider(cfg)
            gen_img, mode_used = provider.edit(crop_pil, mask_crop, instruction or "", description or "")

            # 稳妥起见把返回图缩放到裁剪块尺寸后再融合
            side_w = crop_box[2] - crop_box[0]
            side_h = crop_box[3] - crop_box[1]
            gen_fit = gen_img.convert("RGB")
            if gen_fit.size != (side_w, side_h):
                gen_fit = gen_fit.resize((side_w, side_h), Image.LANCZOS)

            result_img = imaging.blend_back(
                orig_img,
                gen_fit,
                crop_box,
                mask_arr,
                feather,
                color_match=bool(color_match),
                poisson=bool(poisson),
            )
            elapsed_ms = int(round((time.perf_counter() - started) * 1000))
            self.repair_counter += 1
            n = self.repair_counter
            label = f"修复 {n}"
            note = _NOTE_BY_MODE.get(mode_used, "已完成局部修复")
            parent_meta = self.meta.get(image_id, {})
            parent_name = str(parent_meta.get("name") or f"{image_id}.png")
            stem, ext = os.path.splitext(parent_name)
            new_name = f"{stem}_{label.replace(' ', '')}{ext or '.png'}"
            new_id = self._store_image(
                result_img,
                new_name,
                {
                    "parent_id": image_id,
                    "label": label,
                    "mode_used": mode_used,
                    "elapsed_ms": elapsed_ms,
                    "note": note,
                    # 子版本沿用原图的色彩配置，导出时按同一配置输出
                    "color": parent_meta.get("color"),
                },
            )
            return {
                "ok": True,
                "result": {
                    "image": self._image_info(new_id),
                    "parent_id": image_id,
                    "label": label,
                    "mode_used": mode_used,
                    "elapsed_ms": elapsed_ms,
                    "note": note,
                },
            }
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
                    file_types=(f"图片文件 (*.{ext})", "所有文件 (*.*)"),
                )
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": f"打开保存对话框失败：{type(exc).__name__}"}
            path = self._extract_dialog_path(result)
            if not path:
                return {"ok": False, "canceled": True}
            out_path = self._ensure_extension(path, ext)
            saved = self._save_image(image_id, out_path, fmt, quality)
            return {"ok": True, "path": saved, "color_profile": self._export_profile(image_id)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _clean_error(exc)}

    def export_image_path(self, image_id: str, path: str, fmt: str = "png", quality: int = 95) -> dict:
        """按指定路径保存成片（供测试与内部使用）。"""
        try:
            if image_id not in self.images:
                return {"ok": False, "error": "找不到指定的图片版本"}
            if not isinstance(path, str) or not path.strip():
                return {"ok": False, "error": "请提供有效的导出路径"}
            saved = self._save_image(image_id, path, fmt, quality)
            return {"ok": True, "path": saved, "color_profile": self._export_profile(image_id)}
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
        color = self.meta.get(image_id, {}).get("color")
        imaging.save_image_with_color(
            img,
            str(p),
            pil_fmt,
            quality=quality_i if pil_fmt in ("JPEG", "WEBP") else None,
            color=color,
        )
        return str(p)

    def _export_profile(self, image_id: str) -> str:
        color = self.meta.get(image_id, {}).get("color") or {}
        return str(color.get("export_profile") or color.get("display_name") or "sRGB")
