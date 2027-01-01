"""Chrome test for both automatic routes. Photoshop, Adobe and reviewers are offline doubles."""

import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image
from playwright.sync_api import sync_playwright

from app.core import guard
from app.core.bridge import Api
from tests.test_unified import (
    BAD_CONTENT,
    OK,
    FakeFuser,
    FakePatchProvider,
    FakeReviewer,
    make_base,
    smooth_patch,
)

ROOT = Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory() as d, sync_playwright() as pw:
        root = Path(d)
        api = Api(root)
        provider = FakePatchProvider()
        api.provider_factory = lambda cfg: provider
        api.photoshop_fuser = FakeFuser()
        api.reviewer = FakeReviewer([BAD_CONTENT, OK])
        Image.fromarray(make_base()).save(root / "source.png")
        mask = np.zeros((240, 320), bool)
        mask[70:150, 110:190] = True
        (root / "mask.png").write_bytes(guard.mask_bytes(mask))
        api._choose = lambda *a: str(root / "mask.png")
        calls = []
        errors = []

        def rpc(fn, args):
            assert not fn.startswith("_")
            if fn == "pick_image":
                return api.load_image_path(str(root / "source.png"))
            if fn == "photoshop_status":
                return {"ok": True, "available": True, "detail": "offline"}
            return getattr(api, fn)(*args)

        def remote(im, mask, *args):
            calls.append(True)
            return guard.png(smooth_patch(im, mask, (26, 15, 24))), "test"

        browser = pw.chromium.launch(channel="chrome", args=["--disable-gpu"])
        page = browser.new_page(viewport={"width": 820, "height": 540})
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.expose_function("rpc", rpc)
        page.add_init_script(
            "window.pywebview={api:new Proxy({}, {get:(obj,k)=>k==='then'?undefined:(...args)=>window.rpc(k,args)})};"
        )
        page.goto((ROOT / "app/web/index.html").as_uri())
        page.wait_for_function("window.__lrBridge==='real'")
        page.click("#btnPick")
        with patch("app.core.providers.adobe_patch", side_effect=remote):
            for route in ("localPS", "cloud"):
                page.fill("#descInput", "修复墙面色斑")
                page.click("#manualMask")
                page.click("#maskIn")
                page.wait_for_function(
                    "document.querySelector('#maskInfo').textContent.includes('SHA-256')"
                )
                page.select_option("#route", route)
                if route == "cloud":
                    page.check("#autoCloud")
                    api.reviewer = FakeReviewer([BAD_CONTENT, OK])
                assert page.is_hidden("#blendMode")
                page.click("#btnGenerate")
                page.click("#psBack")
                page.wait_for_selector("body[data-state=confirm]")
                assert not calls
                page.click("#btnGenerate")
                if route == "cloud":
                    assert not page.is_checked("#psRetry")
                    page.check("#psRetry")
                page.click("#psSend")
                page.wait_for_selector("body[data-state=result]")
                page.wait_for_selector("#psReview")
                assert "2 轮" in page.inner_text("#psReview summary")
                page.click("#psReview summary")
                assert page.locator("#psRounds p").count() == 2
                page.locator(".layer-actions button:text-is('核验记录')").last.click()
                page.click("dialog[open] button:text-is('关闭')")
                if route == "localPS":
                    assert len(provider.calls) == len(api.photoshop_fuser.calls) == 2
                    page.click("#btnNextFix")
                else:
                    assert len(calls) == 2
                    assert len(api.photoshop_fuser.calls) == 2
        assert not errors, errors
        browser.close()
        print("Local and cloud automatic UI checks passed")


if __name__ == "__main__":
    main()
