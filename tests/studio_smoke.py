"""Playwright smoke with real Python methods, no network or native file dialog."""

import os
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.core.bridge import Api


def main():
    with tempfile.TemporaryDirectory() as td, sync_playwright() as pw:
        os.environ["LOCALRETOUCH_HOME"] = td
        api = Api(td)
        browser = pw.chromium.launch(
            channel=os.environ.get("LR_BROWSER", "chrome"), args=["--disable-gpu"]
        )
        page = browser.new_page(viewport={"width": 1440, "height": 920})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        requests = []
        page.on("request", lambda r: requests.append(r.url))
        page.on("dialog", lambda d: d.accept())
        page.set_default_timeout(30000)

        def rpc(name, args):
            if name == "pick_image":
                return api.load_image_path(str(ROOT / "app/web/assets/sample.jpg"))
            if name.startswith("_"):
                raise ValueError(name)
            return getattr(api, name)(*args)

        page.expose_function("rpc", rpc)
        page.add_init_script(
            """window.pywebview={api:new Proxy({}, {get:(obj,k)=>k==='then'?undefined:(...args)=>window.rpc(k,args)})};"""
        )
        page.goto((ROOT / "app/web/index.html").as_uri())
        page.wait_for_function("window.__lrBridge==='real'")

        def click(selector):
            page.locator(selector).click()

        def snap(name):
            if os.getenv("LR_SHOTS"):
                page.screenshot(path=str(ROOT / "build" / (name + ".png")))

        for width, height in ((820, 540), (1366, 768), (1920, 1080)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_selector("#btnPick")
            assert not page.locator("#openExample,#cover,#stageEmpty img").count()
            assert page.locator("#inspector").is_hidden()
            for selector in ("#btnPick", "#photoPick", "#loadProject", ".import-note"):
                box = page.locator(selector).bounding_box()
                assert (
                    box
                    and 0 <= box["x"] <= width - box["width"]
                    and 0 <= box["y"] <= height - box["height"]
                )
            snap(f"home-{width}")
        assert not api.images
        assert all(
            "sample.jpg" not in url and "check_eg" not in url for url in requests
        )
        page.set_viewport_size({"width": 1440, "height": 920})
        snap("empty")
        click("#photoPick")
        page.wait_for_selector("#sceneImg")
        click("#closeWork")
        page.reload()
        page.wait_for_function("window.__lrBridge==='real'")
        click("#btnPick")
        click("#manualMask")
        click("#polygon")
        for x, y in [(90, 90), (240, 80), (200, 178)]:
            page.locator("#imageHolder").click(position={"x": x, "y": y})
        page.wait_for_function(
            "document.getElementById('maskInfo').textContent.includes('SHA-256')"
        )
        snap("mask")
        click("#btnRedescribe")
        click(".photo-tool:visible")
        snap("photo")
        click("#sample")
        click("#trial")
        page.wait_for_selector("#candidates button", timeout=90000)
        snap("trial")
        click("#candidates button:text-is('B')")
        click("#finish")
        page.wait_for_selector("body[data-state=result]", timeout=60000)
        snap("result")
        click(".film-tool:visible")
        page.wait_for_function(
            "!document.querySelector('#filmControls').disabled || document.querySelector('#filmControls').hidden"
        )
        snap("film")
        if api.film_status()["available"]:
            click("#filmPreview")
            page.wait_for_function(
                "document.getElementById('workNote').textContent.includes('预览完成')",
                timeout=90000,
            )
            click("#filmApply")
            page.wait_for_selector("#workbench", state="hidden", timeout=180000)
            assert "胶片" in page.locator("#resultMode").inner_text()
        else:
            click("#closeWork")
        for state in ["film_ready", "film_unavailable"]:
            page.goto(
                (ROOT / "app/web/index.html").as_uri() + "?preview=1&state=" + state
            )
            page.wait_for_selector("#workbench[open]")
            assert page.evaluate("document.documentElement.scrollWidth===innerWidth")
            snap(state)
        assert not errors, errors
        browser.close()
        print("studio ok")


if __name__ == "__main__":
    main()
