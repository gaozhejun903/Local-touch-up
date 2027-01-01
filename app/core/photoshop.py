"""调用本机 Adobe Photoshop 自动完成局部补丁融合。

流程：在运行目录写入基准图、局部补丁（RGBA，透明区严格限制在蒙版外）和参数，
由独立工作进程通过 win32com 调用 Photoshop 打开文档、复制补丁图层、合并并导出 PNG。
导出结果回到本模块校验 8 位 RGB、尺寸、ICC 与蒙版外零差异门禁；不合格会重算或拒绝。
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Optional, Sequence

import cv2
import numpy as np
from PIL import Image

from . import config, fusion, imaging

PROG_ID = "Photoshop.Application"
_SRGB_CACHE: Optional[bytes] = None


class PhotoshopError(Exception):
    """Photoshop 自动融合失败，message 为中文可读信息。"""

    code = "photoshop"

    def __init__(self, message: str, code: Optional[str] = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


def _srgb() -> bytes:
    global _SRGB_CACHE
    if _SRGB_CACHE is None:
        _SRGB_CACHE = imaging.srgb_icc_bytes()
    return _SRGB_CACHE


def _registry_prog_id_info() -> dict:
    """只读注册表，确认 ProgID 与 LocalServer32 是否存在，不启动 Photoshop。"""
    info = {"prog_id": PROG_ID, "clsid": None, "path": None, "exists": False}
    try:
        import winreg
    except ImportError:
        return info
    prog_ids = [PROG_ID]
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "") as root:
            for index in range(512):
                try:
                    name = winreg.EnumKey(root, index)
                except OSError:
                    break
                if name.startswith(PROG_ID + ".") and name not in prog_ids:
                    prog_ids.append(name)
    except OSError:
        pass
    for prog_id in prog_ids:
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog_id + r"\CLSID") as key:
                clsid = str(winreg.QueryValueEx(key, "")[0]).strip()
        except OSError:
            continue
        if not clsid:
            continue
        info["prog_id"] = prog_id
        info["clsid"] = clsid
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY, 0):
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CLASSES_ROOT,
                    f"CLSID\\{clsid}\\LocalServer32",
                    0,
                    winreg.KEY_READ | view,
                ) as key:
                    raw = str(winreg.QueryValueEx(key, "")[0]).strip()
                    break
            except OSError:
                raw = ""
        if raw:
            path = raw
            if path.startswith('"'):
                path = path[1:].split('"', 1)[0]
            else:
                lower = path.lower()
                end = lower.find(".exe")
                if end >= 0:
                    path = path[: end + 4]
            path = path.strip()
            info["path"] = path
            info["exists"] = bool(path and Path(path).is_file())
            if info["exists"]:
                break
    return info


def status() -> dict:
    """返回 Photoshop 自动化是否可用与中文说明（不会启动 Photoshop）。"""
    info = _registry_prog_id_info()
    has_win32com = importlib.util.find_spec("win32com") is not None
    if not has_win32com:
        detail = "未检测到 pywin32，无法调用本机 Photoshop 自动融合，请在当前 Python 环境执行 pip install pywin32"
        return {
            "ok": True,
            "available": False,
            "detail": detail,
            "prog_id": info.get("prog_id") or PROG_ID,
            "photoshop_path": info.get("path"),
            "pywin32": False,
        }
    if not info["exists"]:
        detail = "未找到本机 Adobe Photoshop，请确认已安装 Photoshop 2023 并注册 COM 接口 Photoshop.Application"
        return {
            "ok": True,
            "available": False,
            "detail": detail,
            "prog_id": info.get("prog_id") or PROG_ID,
            "photoshop_path": info.get("path"),
            "pywin32": True,
        }
    return {
        "ok": True,
        "available": True,
        "detail": f"已检测到本机 Photoshop：{Path(info['path']).name}",
        "prog_id": info.get("prog_id") or PROG_ID,
        "photoshop_path": info.get("path"),
        "pywin32": True,
    }


def _rgb_array(value: Any, label: str) -> np.ndarray:
    if isinstance(value, Image.Image):
        arr = np.asarray(value.convert("RGB"), dtype=np.uint8)
    else:
        arr = np.asarray(value)
        if arr.ndim == 2:
            arr = np.stack([arr] * 3, axis=-1)
        if arr.dtype != np.uint8:
            raise PhotoshopError(f"{label}必须是 8 位 RGB 图像")
    if arr.ndim != 3 or arr.shape[2] != 3:
        raise PhotoshopError(f"{label}必须是 8 位 RGB 图像")
    return np.ascontiguousarray(arr, dtype=np.uint8)


def inward_alpha(mask: np.ndarray, width: int) -> tuple[np.ndarray, int]:
    """只向蒙版内部过渡的灰度 alpha（0..1）；过细选区自动退回硬蒙版并如实记录。"""
    m = np.asarray(mask, dtype=bool)
    try:
        w = int(width)
    except (TypeError, ValueError):
        w = 0
    w = max(0, min(128, w))
    if w <= 0:
        return m.astype(np.float32), 0
    try:
        return fusion.feather(m, w).astype(np.float32), w
    except ValueError:
        return m.astype(np.float32), 0


def color_match_patch(base_arr: np.ndarray, patch_arr: np.ndarray, mask: np.ndarray) -> tuple[np.ndarray, dict]:
    """在 sRGB 工作空间按 Lab 明度/色度均值把补丁内部向周边环境靠拢。"""
    m = np.asarray(mask, dtype=bool)
    if not m.any():
        return patch_arr, {"applied": False}
    h, w = m.shape
    try:
        box = fusion.context(m, 96)
    except Exception:  # noqa: BLE001
        box = (0, 0, w, h)
    x0, y0, x1, y1 = box
    base_crop = base_arr[y0:y1, x0:x1]
    patch_crop = patch_arr[y0:y1, x0:x1]
    mask_crop = m[y0:y1, x0:x1]
    lab_base = fusion.lab(base_crop)
    lab_patch = fusion.lab(patch_crop)
    kernel = np.ones((15, 15), np.uint8)
    ring = (cv2.dilate(mask_crop.astype(np.uint8), kernel) > 0) & ~mask_crop
    if not ring.any():
        ring = ~mask_crop
    if not ring.any():
        ring = mask_crop
    core = mask_crop
    target = np.median(lab_base[ring], axis=0)
    current = np.median(lab_patch[core], axis=0)
    delta = np.clip(target - current, [-15, -6, -6], [15, 6, 6])
    if not np.any(np.abs(delta) > 0.05):
        return patch_arr, {"applied": False, "delta_lab": [round(float(v), 3) for v in delta]}
    adjusted_lab = lab_patch.copy()
    adjusted_lab[core] = lab_patch[core] + delta
    rgb = cv2.cvtColor(adjusted_lab, cv2.COLOR_LAB2RGB)
    out = patch_arr.copy()
    region = out[y0:y1, x0:x1]
    values = np.rint(rgb.clip(0, 1) * 255).astype(np.uint8)
    region[core] = values[core]
    out[y0:y1, x0:x1] = region
    return out, {
        "applied": True,
        "delta_lab": [round(float(v), 3) for v in delta],
    }


def shadow_blend(base, patch, mask, alpha, width, color_match=False):
    adjusted = patch.copy()
    weights = alpha.copy()
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    processed = 0
    for label in range(1, count):
        x, y, w, h, area = stats[label]
        if area < 192 or min(w, h) < 8:
            continue
        roi = np.s_[max(0, y-8):y+h+8, max(0, x-8):x+w+8]
        region = labels[roi] == label
        src = patch[roi].astype(np.float32)
        gray = fusion.gray(base[roi])
        light = fusion.gray(src)
        median = np.median(light[region])
        clean = region & (light >= median - 24) & (np.ptp(src, axis=2) < 32)
        lift = light[region] - gray[region]
        if median < 175 or clean.sum() < area * .55 or np.percentile(lift, 90) < 24:
            continue
        sigma = min(10, max(3, min(w, h) / 8))
        support = cv2.GaussianBlur(clean.astype(np.float32), (0, 0), sigma)
        field = cv2.GaussianBlur(src * clean[..., None], (0, 0), sigma)
        field /= np.maximum(support[..., None], .001)
        field[support < .03] = np.median(src[clean], axis=0)
        detail = np.clip(src - field, -4, 4) * clean[..., None]
        if color_match:
            ring = cv2.dilate(region.astype(np.uint8), np.ones((15, 15), np.uint8)).astype(bool)
            samples = ring & ~mask[roi] & (np.abs(gray - median) < 16) & (np.ptp(base[roi], axis=2) < 24)
            if samples.sum() >= 64:
                offset = np.median(base[roi][samples], axis=0) - np.median(src[clean], axis=0)
                field += np.clip(offset, -6, 6)
        adjusted[roi][region] = np.rint(field + detail)[region].clip(0, 255).astype(np.uint8)
        if width:
            binary = region.astype(np.uint8)
            inner = region & (cv2.erode(binary, np.ones((3, 3), np.uint8)) == 0)
            kernel = np.ones((11, 11), np.uint8)
            low = cv2.erode(gray, kernel)
            high = cv2.dilate(gray, kernel)
            structure = (low < 25) | (high - low > 52)
            soft = inner & ~structure
            _, segments, sizes, _ = cv2.connectedComponentsWithStats(soft.astype(np.uint8))
            short = soft & (sizes[segments, cv2.CC_STAT_AREA] < 8)
            soft &= ~short
            distance = cv2.distanceTransform((~soft).astype(np.uint8), cv2.DIST_L2, 5)
            span = min(3 * width, max(12, .7 * max(w, h)))
            if soft.any() and np.percentile(np.abs(light[soft] - gray[soft]), 90) < 45:
                span = min(span, 14)
            t = np.clip(distance / span, 0, 1)
            if short.any():
                near = cv2.distanceTransform((~short).astype(np.uint8), cv2.DIST_L2, 5)
                t = np.minimum(t, near / min(span, 5))
            edge = cv2.GaussianBlur(binary.astype(np.float32), (9, 9), 1.5)
            strength = np.clip((edge - .42) / .46, 0, 1) * t * t * (3 - 2 * t)
            weights[roi][region] = strength[region]
        processed += 1
    return adjusted, weights, {"applied": bool(processed), "regions": processed}


def _write_work_files(
    work: Path,
    base_arr: np.ndarray,
    patch_arr: np.ndarray,
    mask: np.ndarray,
    params: dict,
    prog_id: str,
) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    base_path = work / "base.png"
    patch_path = work / "patch.png"
    mask_path = work / "mask.png"
    out_path = work / "photoshop-fused.png"
    for path in (out_path, work / "worker_result.json"):
        if path.exists():
            path.unlink()
    # 工作文件按未标记 sRGB 数值保存，避免 Photoshop 色彩设置自动转换像素；
    # 最终版本仍由现有保护流程保留原图 ICC。
    Image.fromarray(base_arr, "RGB").save(base_path, "PNG")
    alpha, applied_width = inward_alpha(mask, int(params.get("feather_width", 0)))
    patch = patch_arr
    color_info = {"applied": False}
    shadow_regions = 0
    if params.get("light_shadow"):
        patch, alpha, color_info = shadow_blend(
            base_arr, patch, mask, alpha, applied_width, params.get("color_match", False)
        )
        shadow_regions = color_info["regions"]
    if params.get("color_match") and not color_info["applied"]:
        patch, color_info = color_match_patch(base_arr, patch, mask)
    rgba = np.dstack(
        [
            patch.astype(np.uint8),
            np.rint(alpha * 255).astype(np.uint8),
        ]
    )
    Image.fromarray(rgba, "RGBA").save(patch_path, "PNG")
    Image.fromarray((np.asarray(mask, dtype=np.uint8) * 255), "L").save(mask_path, "PNG")
    effective = {
        "feather_width": int(applied_width),
        "feather_width_requested": int(params.get("feather_width", 0) or 0),
        "color_match": bool(params.get("color_match", False)),
        "color_match_info": color_info,
        "light_shadow": bool(params.get("light_shadow")),
        "shadow_regions": shadow_regions,
        "blend_mode": str(params.get("blend_mode") or "normal"),
        "working_space": "sRGB",
    }
    script = f"""#target photoshop
var oldDialogs = null;
var oldUnits = null;
var baseDoc = null;
var patchDoc = null;
try {{
  oldDialogs = app.displayDialogs;
  oldUnits = app.preferences.rulerUnits;
  app.displayDialogs = DialogModes.NO;
  app.preferences.rulerUnits = Units.PIXELS;
  baseDoc = app.open(File({json.dumps(base_path.as_posix())}));
  patchDoc = app.open(File({json.dumps(patch_path.as_posix())}));
  patchDoc.activeLayer.duplicate(baseDoc, ElementPlacement.PLACEATBEGINNING);
  patchDoc.close(SaveOptions.DONOTSAVECHANGES);
  patchDoc = null;
  app.activeDocument = baseDoc;
  baseDoc.activeLayer = baseDoc.layers[0];
  baseDoc.flatten();
  var outFile = File({json.dumps(out_path.as_posix())});
  if (outFile.exists) outFile.remove();
  var png = new PNGSaveOptions();
  png.compression = 6;
  png.interlaced = false;
  baseDoc.saveAs(outFile, png, true, Extension.LOWERCASE);
  baseDoc.close(SaveOptions.DONOTSAVECHANGES);
  baseDoc = null;
  "ok";
}} catch (e) {{
  try {{ if (baseDoc) baseDoc.close(SaveOptions.DONOTSAVECHANGES); }} catch (_) {{}}
  try {{ if (patchDoc) patchDoc.close(SaveOptions.DONOTSAVECHANGES); }} catch (_) {{}}
  throw e;
}} finally {{
  try {{ if (oldDialogs !== null) app.displayDialogs = oldDialogs; }} catch (_) {{}}
  try {{ if (oldUnits !== null) app.preferences.rulerUnits = oldUnits; }} catch (_) {{}}
}}
"""
    (work / "fuse.jsx").write_text(script, encoding="utf-8")
    (work / "params.json").write_text(
        json.dumps(
            {
                "prog_id": prog_id,
                "base": str(base_path),
                "patch": str(patch_path),
                "mask": str(mask_path),
                "out": str(out_path),
                "params": effective,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return {"effective": effective, "base_path": base_path, "patch_path": patch_path, "out_path": out_path}


def _photoshop_pids() -> Optional[set[int]]:
    """返回当前 Photoshop 进程 PID 集合；psutil 不可用或枚举失败时返回 None（未知）。"""
    try:
        import psutil

        return {
            int(proc.pid)
            for proc in psutil.process_iter(["name"])
            if (proc.info.get("name") or "").lower() == "photoshop.exe"
        }
    except Exception:  # noqa: BLE001
        return None


def _terminate_photoshop(before: Optional[set[int]]) -> None:
    if before is None:
        return
    try:
        import psutil

        for proc in psutil.process_iter(["name"]):
            name = (proc.info.get("name") or "").lower()
            if name == "photoshop.exe" and int(proc.pid) not in before:
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
    except Exception:  # noqa: BLE001
        pass


def _worker_command(work: Path) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--ps-worker", str(work)]
    worker = Path(__file__).with_name("ps_worker.py")
    return [sys.executable, str(worker), str(work)]


def _run_worker(work: Path, timeout: float, prog_id: str) -> dict:
    params_path = work / "params.json"
    if params_path.exists():
        data = json.loads(params_path.read_text(encoding="utf-8"))
        data["prog_id"] = prog_id
        params_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    before = _photoshop_pids()
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            _worker_command(work),
            capture_output=True,
            timeout=float(timeout),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=env,
        )
    except subprocess.TimeoutExpired:
        if before is not None and not before:
            _terminate_photoshop(before)
        raise PhotoshopError(
            f"Photoshop 自动融合超时（{int(timeout)} 秒），已终止本次任务；请检查 Photoshop 是否被弹窗或登录窗口阻塞后重试",
            "timeout",
        ) from None
    except OSError as exc:
        raise PhotoshopError(f"无法启动 Photoshop 自动融合工作进程：{exc}") from exc
    elapsed = int((time.perf_counter() - started) * 1000)
    result_file = work / "worker_result.json"
    worker = {}
    if result_file.exists():
        try:
            worker = json.loads(result_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            worker = {}
    if proc.returncode != 0 or not worker.get("ok"):
        error = str(worker.get("error") or "").strip()
        if not error:
            stderr = proc.stderr.decode("utf-8", "replace").strip()
            error = stderr[-400:] if stderr else f"工作进程退出码 {proc.returncode}"
        if before is not None and not before:
            _terminate_photoshop(before)
        raise PhotoshopError(f"Photoshop 自动融合失败：{error}")
    return {
        "backend": "win32com",
        "prog_id": prog_id,
        "version": worker.get("version") or "",
        "started_photoshop": bool(worker.get("started_photoshop")),
        "process_check": worker.get("process_check") or ("known" if before is not None else "unknown"),
        "elapsed_ms": int(worker.get("elapsed_ms") or elapsed),
        "worker_elapsed_ms": elapsed,
    }


def enforce_boundary(base_arr: np.ndarray, out_arr: np.ndarray, mask: np.ndarray) -> tuple[np.ndarray, dict]:
    """只接受蒙版内像素；蒙版外先校验，必要时按基准图像素重合成并复验。"""
    base = np.asarray(base_arr, dtype=np.uint8)
    out = np.asarray(out_arr, dtype=np.uint8)
    m = np.asarray(mask, dtype=bool)
    if base.shape != out.shape or m.shape != base.shape[:2]:
        raise PhotoshopError("Photoshop 导出尺寸或通道与基准图不一致")
    report = imaging.diff_report(base, out, m)
    info = {
        "outside_changed_pixels": report["outside_changed_pixels"],
        "outside_max_abs_diff": report["outside_max_abs_diff"],
        "outside_pixels": report["outside_pixels"],
        "boundary_repaired": False,
    }
    if report["passed"]:
        return out.copy(), info
    changed = report["outside_changed_pixels"] or 0
    outside = report["outside_pixels"] or 1
    ratio = changed / float(outside)
    if (report["outside_max_abs_diff"] or 0) > 8 or ratio > 0.25:
        raise PhotoshopError(
            "Photoshop 导出结果在蒙版外出现异常像素（"
            f"{changed} 个像素不同，最大通道差 {report['outside_max_abs_diff']}），"
            "疑似全图修改或色彩空间转换，已拒绝该结果"
        )
    fused = base.copy()
    fused[m] = out[m]
    verify = imaging.diff_report(base, fused, m)
    if not verify["passed"]:
        raise PhotoshopError("Photoshop 结果按原像素重合成后仍未通过蒙版外零差异校验，已拒绝该结果")
    info.update(boundary_repaired=True)
    return fused, info


def _validate_output(path: Path, size: tuple[int, int]) -> tuple[np.ndarray, dict]:
    if not path.is_file():
        raise PhotoshopError("Photoshop 未导出融合结果文件，请检查 Photoshop 是否可以正常打开和保存 PNG")
    try:
        with Image.open(path) as im:
            im.load()
            fmt = im.format
            mode = im.mode
            out_size = im.size
            icc = im.info.get("icc_profile")
            if fmt != "PNG":
                raise PhotoshopError(f"Photoshop 导出格式为 {fmt}，需要 8 位 RGB PNG")
            if mode != "RGB":
                raise PhotoshopError(f"Photoshop 导出为 {mode} 模式，需要 8 位 RGB（不接受 16 位或透明通道）")
            if out_size != tuple(size):
                raise PhotoshopError(
                    f"Photoshop 导出尺寸 {out_size[0]}×{out_size[1]} 与基准图 {size[0]}×{size[1]} 不一致"
                )
            if icc and bytes(icc) != _srgb():
                raise PhotoshopError("Photoshop 导出文件嵌入的 ICC 与 sRGB 工作空间不一致，已拒绝该结果")
            arr = np.array(im, dtype=np.uint8, copy=True)
    except PhotoshopError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PhotoshopError(f"读取 Photoshop 导出结果失败：{exc}") from exc
    return arr, {
        "format": fmt,
        "mode": mode,
        "bits": 8,
        "size": [int(size[0]), int(size[1])],
        "icc_embedded": bool(icc),
        "icc_ok": True,
    }


class PhotoshopFuser:
    """本机 Photoshop 融合执行器；可注入 executor 供离线单元测试。"""

    def __init__(self, timeout: float = 150.0, runtime_dir: Optional[Path] = None, executor=None) -> None:
        self.timeout = float(timeout)
        self.runtime_dir = Path(runtime_dir) if runtime_dir else None
        self.executor = executor

    def status(self) -> dict:
        return status()

    def fuse(
        self,
        base: Any,
        patch: Any,
        mask: Any,
        work_dir: Optional[Path] = None,
        params: Optional[dict] = None,
        timeout: Optional[float] = None,
    ) -> dict:
        started = time.perf_counter()
        base_arr = _rgb_array(base, "基准图")
        patch_arr = _rgb_array(patch, "补丁")
        m = np.asarray(mask, dtype=bool)
        if m.shape != base_arr.shape[:2] or patch_arr.shape != base_arr.shape:
            raise PhotoshopError("蒙版或补丁尺寸与基准图不一致")
        if not m.any():
            raise PhotoshopError("蒙版为空，无法进行 Photoshop 融合")
        params = dict(params or {})
        timeout_s = float(timeout if timeout is not None else self.timeout)
        if work_dir is None:
            root = self.runtime_dir or (config.get_config_dir() / "unified")
            work_dir = root / "photoshop" / uuid.uuid4().hex[:12]
        work = Path(work_dir)
        if self.executor is None:
            state = status()
            if not state.get("available"):
                raise PhotoshopError(state.get("detail") or "未找到本机 Adobe Photoshop")
            prog_id = str(state.get("prog_id") or PROG_ID)
        else:
            prog_id = PROG_ID
        files = _write_work_files(work, base_arr, patch_arr, m, params, prog_id)
        if self.executor is not None:
            self.executor(work, timeout_s)
            worker_info = {
                "backend": "injected",
                "prog_id": prog_id,
                "version": "",
                "started_photoshop": False,
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
            }
        else:
            worker_info = _run_worker(work, timeout_s, prog_id)
        out_arr, output_info = _validate_output(files["out_path"], (base_arr.shape[1], base_arr.shape[0]))
        fused, boundary_info = enforce_boundary(base_arr, out_arr, m)
        fused_path = work / "fused.png"
        Image.fromarray(fused, "RGB").save(fused_path, "PNG")
        elapsed = int((time.perf_counter() - started) * 1000)
        return {
            "ok": True,
            "fused": fused,
            "path": str(fused_path),
            "photoshop_path": str(files["out_path"]),
            "params": files["effective"],
            "photoshop": {
                **worker_info,
                "elapsed_ms": elapsed,
                **output_info,
                **boundary_info,
                "work_dir": str(work),
            },
        }

