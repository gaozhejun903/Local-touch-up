"""LocalRetouch 局部修图：pywebview 桌面窗口。

- 开发运行：python run_app.py
- 自检：python run_app.py --selftest out.json（不开窗口，用演示模式跑一遍核心链路）
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

APP_TITLE = "LocalRetouch 局部修图"
APP_VERSION = "0.1.0"

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def web_dir() -> str:
    """返回前端静态资源目录（兼容 PyInstaller 解包目录）。"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        candidate = os.path.join(base, "app", "web")
        if os.path.isdir(candidate):
            return candidate
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


def run_selftest(out_path: str) -> int:
    """不启动窗口，验证核心链路：导入、分析、生成、导出。"""
    started = time.monotonic()
    report: dict = {"ok": False, "version": APP_VERSION, "steps": [], "errors": []}
    try:
        from app.core.bridge import Api

        sample = os.path.join(web_dir(), "assets", "sample.jpg")
        with tempfile.TemporaryDirectory(prefix="lr_selftest_") as tmp:
            from app.core.providers import DemoProvider

            api = Api(config_dir=tmp)
            # 自检不联网：注入离线桩提供方，验证导入、分析、生成、导出整条链路
            api.provider_factory = lambda cfg: DemoProvider()
            boot = api.bootstrap()
            report["steps"].append({"step": "bootstrap", "ok": bool(boot.get("ok"))})
            if not boot.get("ok"):
                report["errors"].append(str(boot.get("error")))

            loaded = api.load_image_path(sample) if os.path.isfile(sample) else {"ok": False, "error": "sample.jpg 不存在"}
            report["steps"].append({"step": "load_image_path", "ok": bool(loaded.get("ok")), "meta": str(loaded.get("error", ""))})
            if not loaded.get("ok"):
                raise RuntimeError(str(loaded.get("error")))

            image = loaded["image"]
            description = "右下角这块颜色溢出了，边缘发绿"
            analyzed = api.analyze_problem(image["id"], description, None)
            report["steps"].append({"step": "analyze_problem", "ok": bool(analyzed.get("ok"))})
            if not analyzed.get("ok"):
                raise RuntimeError(str(analyzed.get("error")))
            analysis = analyzed["analysis"]

            mask_spec = {"bbox": analysis["bbox"], "strokes": [], "feather": 0.012}
            generated = api.generate(image["id"], description, analysis["repair_instruction"], mask_spec, True, False)
            result = generated.get("result") or {}
            protection = result.get("protection") or {}
            protection_ok = (
                protection.get("outside_changed_pixels") == 0
                and protection.get("outside_max_abs_diff") == 0
            )
            report["steps"].append({
                "step": "generate(offline stub)",
                "ok": bool(generated.get("ok")) and protection_ok,
                "mode": result.get("mode_used"),
                "protection": protection,
            })
            if not generated.get("ok"):
                raise RuntimeError(str(generated.get("error")))
            if not protection_ok:
                raise RuntimeError("原图保护门禁未通过：蒙版外出现差异像素")

            out_png = os.path.join(tmp, "selftest_out.png")
            exported = api.export_image_path(result["image"]["id"], out_png, "png", 95)
            verification = exported.get("verification") or {}
            report["steps"].append({
                "step": "export_image_path",
                "ok": bool(exported.get("ok")) and bool(verification.get("passed")),
                "size": os.path.getsize(out_png) if os.path.isfile(out_png) else 0,
                "verification": verification,
            })
            if not exported.get("ok"):
                raise RuntimeError(str(exported.get("error")))
            if not verification.get("passed"):
                raise RuntimeError("导出后逐像素校验未通过：" + "；".join(verification.get("reasons") or []))

            report["film"] = api.film_status()
            report["photoshop"] = api.photoshop_status()
            if sys.platform == "win32":
                # Check bundled COM bindings without launching Photoshop.
                import pythoncom
                import win32com.client
                report["steps"].append({
                    "step": "photoshop_bindings",
                    "ok": callable(win32com.client.Dispatch) and hasattr(pythoncom,"CoInitialize"),
                })
            report["size"] = [result["image"]["width"], result["image"]["height"]]

            # 统一补丁替换：离线模拟 Codex、Photoshop 与 Agent 核验，不联网、不依赖本机 Photoshop
            from app.core import photoshop as ps_mod

            class _SelftestFuser:
                timeout = 30

                def fuse(self, base, patch, mask, work_dir=None, params=None, timeout=None):
                    import numpy as _np
                    from PIL import Image as _Image

                    base_arr = _np.asarray(base, dtype=_np.uint8)
                    patch_arr = _np.asarray(patch, dtype=_np.uint8)
                    m = _np.asarray(mask, dtype=bool)
                    params = dict(params or {})
                    alpha, applied = ps_mod.inward_alpha(m, int(params.get("feather_width", 0)))
                    adjusted = patch_arr
                    if params.get("color_match"):
                        adjusted, _info = ps_mod.color_match_patch(base_arr, patch_arr, m)
                    blended = _np.rint(
                        base_arr.astype(_np.float64) * (1 - alpha[..., None])
                        + adjusted.astype(_np.float64) * alpha[..., None]
                    ).clip(0, 255).astype(_np.uint8)
                    blended[m] = _np.where(alpha[m, None] > 0, blended[m], base_arr[m])
                    folder = Path(work_dir or os.path.join(tmp, "selftest-ps"))
                    folder.mkdir(parents=True, exist_ok=True)
                    out = folder / "fused.png"
                    _Image.fromarray(blended, "RGB").save(out, "PNG")
                    return {
                        "ok": True,
                        "fused": blended,
                        "path": str(out),
                        "photoshop_path": str(out),
                        "params": {**params, "feather_width": applied},
                        "photoshop": {
                            "backend": "selftest_stub",
                            "elapsed_ms": 0,
                            "outside_changed_pixels": 0,
                            "outside_max_abs_diff": 0,
                            "boundary_repaired": False,
                        },
                    }

            class _SelftestReviewer:
                def review(self, images, facts):
                    return {
                        "requirements_met": True,
                        "smooth": True,
                        "issue_type": "无",
                        "suggestion": "",
                        "needs_regenerate": False,
                    }

            unified_api = Api(config_dir=tmp)
            unified_api.provider_factory = lambda cfg: DemoProvider()
            unified_api.photoshop_fuser = _SelftestFuser()
            unified_api.reviewer = _SelftestReviewer()
            unified_loaded = unified_api.load_image_path(sample) if os.path.isfile(sample) else {"ok": False}
            unified_step = {"step": "unified_replace(offline stub)", "ok": False}
            if unified_loaded.get("ok"):
                uid = unified_loaded["image"]["id"]
                udesc = "左下角墙面轻微色块溢出"
                uhint = [0.025, 0.8246, 0.075, 0.918]
                uanalysis = unified_api.analyze_problem(uid, udesc, uhint)
                if uanalysis.get("ok"):
                    uspec = {"bbox": uanalysis["analysis"]["bbox"], "strokes": [], "feather": 0.012}
                    ureply = unified_api.unified_replace(
                        uid, uspec, udesc, uanalysis["analysis"]["repair_instruction"],
                        {"feather_width": 8},
                    )
                    uver = ((ureply.get("result") or {}).get("verification") or {}) if ureply.get("ok") else {}
                    uprot = ((ureply.get("result") or {}).get("protection") or {}) if ureply.get("ok") else {}
                    unified_step.update(
                        ok=bool(ureply.get("ok"))
                        and bool(uver.get("passed"))
                        and uprot.get("outside_changed_pixels") == 0,
                        passed=uver.get("passed"),
                        rounds=len(uver.get("rounds") or []),
                        mode=(ureply.get("result") or {}).get("mode_used"),
                        protection=uprot,
                        error=ureply.get("error"),
                    )
                else:
                    unified_step["error"] = uanalysis.get("error")
            else:
                unified_step["error"] = unified_loaded.get("error")
            report["steps"].append(unified_step)

            report["ok"] = all(s.get("ok") for s in report["steps"])
    except Exception as exc:  # noqa: BLE001
        report["errors"].append(f"{exc}")
        report["trace"] = traceback.format_exc()
    report["elapsed_ms"] = int((time.monotonic()-started) * 1000)

    try:
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return 0 if report["ok"] else 1


def main() -> int:
    argv = sys.argv[1:]
    if "--ps-worker" in argv:
        idx = argv.index("--ps-worker")
        if idx + 1 >= len(argv):
            return 2
        from app.core.ps_worker import run as run_ps_worker

        return run_ps_worker(argv[idx + 1])
    from app.core.config import get_config_dir
    root = get_config_dir()
    try:
        for folder in ("tmp","models","exports"):
            (root/folder).mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=root/"tmp"):
            pass
        tempfile.tempdir = os.environ["TMP"] = os.environ["TEMP"] = str(root/"tmp")
    except OSError as exc:
        if os.name=="nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, f"运行目录不可写：{root}，{exc}", APP_TITLE, 16)
        return 1

    if "--check-adobe" in argv:
        from app.core.bridge import Api
        idx = argv.index("--check-adobe")
        if idx + 1 >= len(argv):
            return 2
        try:
            # Connection discovery only. No document upload, no generation.
            with open(argv[idx + 1], "x", encoding="utf-8") as stream:
                report = Api().adobe_status()
                json.dump(report, stream, ensure_ascii=False, indent=2)
            return 0 if report["ok"] else 1
        except OSError:
            return 2

    if "--selftest" in argv:
        idx = argv.index("--selftest")
        out = argv[idx + 1] if idx + 1 < len(argv) and not argv[idx + 1].startswith("-") else os.path.join(tempfile.gettempdir(), "localretouch_selftest.json")
        return run_selftest(out)

    if os.getenv("LOCALRETOUCH_NO_GPU")=="1":
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
            os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS","")+" --disable-gpu"
        ).strip()
    import webview

    from app.core.bridge import Api

    index = os.path.join(web_dir(), "index.html")
    if not os.path.isfile(index):
        raise FileNotFoundError(f"前端页面缺失: {index}")

    api = Api()
    debug = "--debug" in argv

    webview.create_window(
        APP_TITLE,
        url=index,
        js_api=api,
        width=1440,
        height=920,
        min_size=(820, 540),
        maximized=True,
        background_color="#F6F8FC",
    )
    try:
        webview.start(gui="edgechromium", debug=debug)
    except Exception:  # 未装 WebView2 时退回 pywebview 自动选择
        webview.start(debug=debug)
    return 0


if __name__ == "__main__":
    sys.exit(main())
