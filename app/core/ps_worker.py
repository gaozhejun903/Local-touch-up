"""独立 Photoshop 自动化工作进程，由 photoshop.py 以子进程方式启动。

单独运行在子进程中，避免 Photoshop COM 调用阻塞或卡住 WebView 线程；
只关闭本进程打开的文档，并在本次调用前 Photoshop 未运行时退出该实例。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path


def _photoshop_pids():
    """返回当前 Photoshop PID 集合；psutil 不可用或枚举失败时返回 None（未知）。"""
    try:
        import psutil

        return {
            int(proc.pid)
            for proc in psutil.process_iter(["name"])
            if (proc.info.get("name") or "").lower() == "photoshop.exe"
        }
    except Exception:  # noqa: BLE001
        return None


def _clear_new_photoshop(before: set[int], wait: float = 6.0) -> None:
    """关闭本次启动的 Photoshop；等待它自行退出，超时只结束本次新增的进程。"""
    deadline = time.time() + wait
    while time.time() < deadline:
        current = _photoshop_pids()
        if current is None:
            return
        if not (current - before):
            return
        time.sleep(0.25)
    try:
        import psutil

        for proc in psutil.process_iter(["name"]):
            if (proc.info.get("name") or "").lower() != "photoshop.exe":
                continue
            if int(proc.pid) in before:
                continue
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass


def run(work_dir: str) -> int:
    work = Path(work_dir)
    result = {
        "ok": False,
        "error": "",
        "version": "",
        "started_photoshop": False,
        "process_check": "unknown",
        "elapsed_ms": 0,
    }
    started = time.perf_counter()
    before = _photoshop_pids()
    known = before is not None
    result["process_check"] = "known" if known else "unknown"
    result["started_photoshop"] = bool(known and not before)
    app = None
    pythoncom = None
    try:
        params = json.loads((work / "params.json").read_text(encoding="utf-8"))
        script = (work / "fuse.jsx").read_text(encoding="utf-8")
        import win32com.client
        import pythoncom as _pythoncom

        pythoncom = _pythoncom
        pythoncom.CoInitialize()
        prog_id = str(params.get("prog_id") or "Photoshop.Application")
        app = win32com.client.Dispatch(prog_id)
        try:
            result["version"] = str(app.Version)
        except Exception:  # noqa: BLE001
            result["version"] = ""
        app.DoJavaScript(script)
        result["ok"] = True
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc).strip() or type(exc).__name__
    finally:
        # 进程枚举不可用时跳过清理，避免误关用户已有的 Photoshop。
        if app is not None and known and not before:
            try:
                app.Quit()
            except Exception:  # noqa: BLE001
                pass
            _clear_new_photoshop(before)
        if pythoncom is not None:
            try:
                pythoncom.CoUninitialize()
            except Exception:  # noqa: BLE001
                pass
        result["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
        try:
            (work / "worker_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            pass
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(2)
    sys.exit(run(sys.argv[1]))
