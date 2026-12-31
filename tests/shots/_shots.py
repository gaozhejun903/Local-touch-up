"""前端界面截图核验：python tests/shots/_shots.py"""
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "app" / "web" / "index.html"
OUT = Path(__file__).resolve().parent
URL = INDEX.as_uri()

SHOTS = [
    ("empty", "?preview=1&state=empty", (1440, 900)),
    ("describe", "?preview=1&state=describe", (1440, 900)),
    ("confirm", "?preview=1&state=confirm", (1440, 900)),
    ("result", "?preview=1&state=result", (1440, 900)),
    ("settings", "?preview=1&state=confirm&settings=1", (1440, 900)),
    ("confirm_1120", "?preview=1&state=confirm", (1120, 720)),
    ("result_1120", "?preview=1&state=result", (1120, 720)),
    ("confirm_zoom", "?preview=1&state=confirm&zoom=200", (1440, 900)),
    ("result_peek", "?preview=1&state=result&peek=1", (1440, 900)),
]


def main() -> int:
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for name, query, (w, h) in SHOTS:
            page = browser.new_page(viewport={"width": w, "height": h})
            page.on("console", lambda m, n=name: errors.append((n, "console:" + m.type, m.text)) if m.type == "error" else None)
            page.on("pageerror", lambda e, n=name: errors.append((n, "pageerror", str(e))))
            page.goto(URL + query)
            page.wait_for_timeout(1300)
            out = OUT / f"front_{name}.png"
            page.screenshot(path=str(out))
            # 溢出检查
            metrics = page.evaluate("""() => ({
                sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth,
                sh: document.documentElement.scrollHeight, ch: document.documentElement.clientHeight,
                state: document.body.dataset.state
            })""")
            print(f"{name}: {w}x{h} state={metrics['state']} scroll={metrics['sw']}x{metrics['sh']} -> {out.name}")
            if metrics["sw"] > metrics["cw"] + 1 or metrics["sh"] > metrics["ch"] + 1:
                errors.append((name, "overflow", str(metrics)))
            page.close()
        browser.close()

    for item in errors:
        print("ERR", item)
    print("errors:", len(errors))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
