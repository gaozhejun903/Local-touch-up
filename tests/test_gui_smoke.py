"""桌面窗口冒烟测试：启动 pywebview，验证 WebView 中加载了前端并与真实 Python 桥连接。

python tests/test_gui_smoke.py
"""
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["LOCALRETOUCH_HOME"] = tempfile.mkdtemp(prefix="lr_gui_smoke_")

if os.getenv("LOCALRETOUCH_NO_GPU")=="1":
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"]="--disable-gpu"

import webview  # noqa: E402

from app.core.bridge import Api  # noqa: E402
from app.main import APP_TITLE, web_dir  # noqa: E402

report = {"ok": False, "bridge": None, "state": None, "title": None, "steps": []}


def run(window):
    try:
        bridge = ""
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                bridge = window.evaluate_js("window.__lrBridge || ''")
            except Exception:  # noqa: BLE001
                bridge = ""
            if bridge:
                break
            time.sleep(0.25)
        report["bridge"] = bridge
        report["title"] = window.title
        report["state"] = window.evaluate_js("document.body.dataset.state")
        report["has_api"] = bool(window.evaluate_js("!!(window.pywebview && window.pywebview.api)"))
        report["steps_count"] = window.evaluate_js("document.querySelectorAll('#stepBar li').length")
        report["mode_text"] = window.evaluate_js("document.querySelector('#modeText').textContent")
        report["version"] = window.evaluate_js("window.__lrVersion || ''")
        # 用真实桥做一次同步确认：JS 调用 bootstrap 应返回真实版本号
        boot = window.evaluate_js("window.pywebview.api.bootstrap().then(r => { window.__lrBoot = r; })")
        time.sleep(1.0)
        report["boot_ok"] = bool(window.evaluate_js("window.__lrBoot && window.__lrBoot.ok"))
        report["ok"] = (
            bridge == "real"
            and report["has_api"]
            and bool(report["version"])
            and report["state"] == "empty"
            and report["steps_count"] == 4
            and report["boot_ok"]
        )
    except Exception as exc:  # noqa: BLE001
        report["error"] = str(exc)
    finally:
        try:
            window.destroy()
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    api = Api()
    index = os.path.join(web_dir(), "index.html")
    window = webview.create_window(
        APP_TITLE,
        url=index,
        js_api=api,
        width=1200,
        height=780,
        min_size=(1120, 720),
        background_color="#F6F8FC",
    )
    webview.start(run, window, gui="edgechromium")
    out = ROOT / "build" / "gui_smoke.json"
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
