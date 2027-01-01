"""Offline file-return simulation with the P3 fixture and actual Python bridge."""

import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import Mock

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.core import guard, imaging
from app.core.bridge import Api
from tests.test_check_eg import (
    FINAL,
    SOURCE,
    authorized_mask,
    digest,
    measure,
    read_rgb,
)


def comparison(folder):
    html = (ROOT / "docs/check_eg.html").read_text(encoding="utf8")
    html = html.replace("../check_eg/", "../../check_eg/").replace(
        "const results = {};",
        'const results = {"master":"H · Photoshop 文件回贴模拟"};',
    )
    (folder / "compare.html").write_text(html, encoding="utf8")


def main():
    folder = ROOT / "runtime" / time.strftime("olympic-%Y%m%d-%H%M%S")
    folder.mkdir(parents=True)
    print(folder, flush=True)
    os.environ["LOCALRETOUCH_NO_GPU"] = "1"
    api = Api(folder)
    before = digest(SOURCE)
    api.provider_factory = Mock(side_effect=AssertionError("unexpected model call"))
    mask = authorized_mask()
    (folder / "mask.png").write_bytes(guard.mask_bytes(mask))
    errors = []

    def rpc(fn, args):
        if fn.startswith("_") or "film" in fn:
            raise AssertionError(fn)
        if fn == "pick_image":
            return api.load_image_path(str(SOURCE))
        if fn == "export_image":
            reply = api.export_image_path(
                args[0], str(folder / "master.png"), *args[1:]
            )
        else:
            api._choose = lambda *a: str(
                folder / ("mask.png" if fn == "choose_mask" else "fixture.png")
            )
            reply = getattr(api, fn)(*args)
        if not reply["ok"]:
            print(fn, reply.get("error"), flush=True)
        if fn == "prepare_ps" and reply["ok"]:
            # This file simulates the return from an external editor. No Adobe request.
            with Image.open(FINAL) as ref:
                crop = imaging._prepare_rgb_with_color(ref)[0].crop(reply["box"])
                crop.info.clear()
                crop.save(folder / "fixture.png", icc_profile=imaging.srgb_icc_bytes())
        if fn == "fusion_preview" and reply["ok"]:
            (folder / "candidates.json").write_text(
                json.dumps(reply, ensure_ascii=False, indent=2), encoding="utf8"
            )
        return reply

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", args=["--disable-gpu"])
        pg = b.new_page(viewport={"width": 1366, "height": 768})
        pg.on("pageerror", lambda err: errors.append(str(err)))
        pg.set_default_timeout(16000)
        pg.expose_function("rpc", rpc)
        pg.add_init_script(
            "window.pywebview={api:new Proxy({}, {get:(obj,k)=>k==='then'?undefined:(...args)=>window.rpc(k,args)})};"
        )
        pg.goto((ROOT / "app/web/index.html").as_uri())
        pg.wait_for_function("window.__lrBridge==='real'")
        pg.wait_for_selector("#btnPick")
        assert not pg.locator("#openExample, #cover, #stageEmpty img").count()
        assert not api.images

        def snap(n):
            pg.screenshot(path=str(folder / (n + ".png")))

        try:
            snap("home")
            pg.click("#btnPick")
            pg.fill(
                "#descInput",
                "仅去掉右下角弧形灯带蓝白投影，延续暖色墙面，不动建筑与其他灯光。",
            )
            pg.click("#manualMask")
            pg.click("#maskIn")
            pg.wait_for_function(
                "document.querySelector('#maskInfo').textContent.includes('SHA-256')"
            )
            snap("mask-view")
            pg.click("#sendPS")
            pg.wait_for_selector("#revealPS")
            pg.click("#patchIn")
            pg.wait_for_selector("#patchThumb")
            pg.click("#btnGenerate")
            pg.wait_for_selector("#applyVariant:enabled", timeout=40000)
            snap("fusion")
            pg.set_viewport_size({"width":820,"height":540})
            for sel in ("#abort","#applyVariant","#inspectType","#inspectZoom"):
                box=pg.locator(sel).bounding_box()
                assert box and box["x"]+box["width"]<=820 and box["y"]+box["height"]<=540
            snap("compact")
            pg.set_viewport_size({"width":1366,"height":768})
            pg.select_option("#inspectZoom", "1")
            pg.select_option("#inspectType", "heat")
            pg.wait_for_function(
                "document.querySelector('#previewStatus').innerText.includes('热图')"
            )
            snap("heat")
            pg.click('[data-key="H"]')
            pg.wait_for_selector("#applyVariant:enabled")
            pg.select_option("#inspectZoom", "2")
            snap("detail")
            pg.click("#applyVariant")
            pg.wait_for_selector("body[data-state=result]", timeout=30000)
            pg.wait_for_selector(".layer-actions button:text-is('重新融合')")
            snap("result")
            pg.click(".layer-actions button:text-is('重新融合')")
            pg.wait_for_selector("#applyVariant:enabled", timeout=40000)
            pg.click("#abort")
            assert len(api.edits) == 1 and not api.fusions
            pg.click("#btnUndo")
            pg.wait_for_selector("body[data-state=confirm]")
            assert pg.locator("#route").input_value()=="adobe"
            pg.click("#btnRedo")
            pg.wait_for_selector("body[data-state=result]")
            pg.click("#btnExport")
            pg.wait_for_selector("#receipt", timeout=30000)
            assert pg.locator("#receipt").get_attribute("data-failed") == "false"
            assert not errors, errors
        finally:
            if errors:
                print(errors)
            snap("last")
            b.close()
    api.provider_factory.assert_not_called()
    assert digest(SOURCE) == before
    arr, icc, _ = read_rgb(SOURCE)
    out, profile, _ = read_rgb(folder / "master.png")
    report = measure(arr, out, mask)
    assert profile == icc and report["outside"] == 0 and report["inside"] > 0
    comparison(folder)
    print(report, "ICC OK, model calls 0", flush=True)


if __name__ == "__main__":
    main()
