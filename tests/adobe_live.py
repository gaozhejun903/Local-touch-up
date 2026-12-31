"""Interactive Adobe integration check. Uses the actual desktop JS and Python bridge."""

import argparse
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
from app.core import guard, providers
from app.core.bridge import Api
from tests.test_check_eg import (
    SOURCE,
    authorized_mask,
    digest,
    measure,
    read_rgb,
)


def comparison(folder, previous):
    html = (ROOT / "docs/check_eg.html").read_text(encoding="utf8")
    labels = {
        "master": "Adobe 云端回传 · 离线融合"
        if previous
        else "Adobe 云端直连 · 初次融合"
    }
    if previous:
        direct = previous.resolve().parents[1]
        if direct.parent == folder.parent and (direct / "master.png").is_file():
            labels[f"../{direct.name}/master"] = "同一份 Adobe 回传 · 初次融合"
    model = json.dumps(labels, ensure_ascii=False).replace("<", r"<")
    html = html.replace("../check_eg/", "../../check_eg/").replace(
        "const results = {};",
        f"const results = {model};",
    )
    (folder / "compare.html").write_text(html, encoding="utf8")


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--send-to-adobe", action="store_true", help="上传奥体裁片并消耗 Adobe 额度"
    )
    mode.add_argument("--replay", type=Path, help="离线复用真实 Adobe 回传目录")
    parser.add_argument("--entry", type=int, default=68)
    parser.add_argument("--light", type=float, default=-12)
    args = parser.parse_args()
    previous = args.replay
    if previous:

        def cached(reference, mask, instruction, event, progress):
            info = json.loads((previous / "adobe.json").read_text(encoding="utf8"))
            with Image.open(previous / "reference.png") as original:
                assert (
                    original.size == reference.size
                    and original.tobytes() == reference.tobytes()
                )
            assert guard.mask_bytes(mask) == (previous / "mask.png").read_bytes()
            data = (previous / "adobe-return.png").read_bytes()
            assert guard.sha(data) == info["returned_sha256"]
            return data, "replay-" + str(info.get("request_id") or "unknown")

        providers.adobe_patch = Mock(side_effect=cached)
    folder = (
        ROOT
        / "runtime"
        / time.strftime(("replay" if previous else "direct") + "-%Y%m%d-%H%M%S")
    )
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
        if fn == "export_image":
            reply = api.export_image_path(
                args[0], str(folder / "master.png"), *args[1:]
            )
        else:
            api._choose = lambda *a: str(folder / "mask.png")
            reply = getattr(api, fn)(*args)
        if not reply["ok"] and fn != "mask_details":
            print(fn, reply.get("error"), flush=True)
        if fn == "adobe_run":
            print(fn, reply, flush=True)
        if fn == "fusion_preview":
            print("fusion", reply.get("report", {}).get("warnings"), flush=True)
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
        pg.wait_for_function(
            "document.querySelector('#openExample').innerText.includes('奥体')"
        )

        def snap(n):
            pg.screenshot(path=str(folder / (n + ".png")))

        try:
            snap("home")
            pg.click("#openExample")
            pg.fill(
                "#descInput",
                "去掉下方弧形裙楼墙面整条蓝白投影，包括沿外墙向右上方弯曲变窄的最末端（图宽 82% 至 90%、图高 17% 至 42%）。暖杏色哑光墙板从左端平滑延续到右端最上方转角，不留蓝边白斑。保留弧度、低对比竖缝和原有自然阴影，保持玻璃窗、道路反射、金色灯线等其他区域不变。",
            )
            pg.click("#manualMask")
            pg.click("#maskIn")
            pg.wait_for_function(
                "document.querySelector('#maskInfo').textContent.includes('SHA-256')"
            )
            snap("mask-view")
            pg.select_option("#route", "cloud")
            pg.click("#btnGenerate")
            pg.wait_for_selector("#remoteSend")
            snap("send")
            pg.click("#remoteSend")
            pg.wait_for_function(
                """!document.querySelector(".remote-dialog") ||
                !document.querySelector("#remoteSend").hidden""",
                timeout=720000,
            )
            if pg.locator("#remoteSend").is_visible():
                assert "sRGB" in pg.locator("#remoteSend").inner_text()
                pg.click("#remoteSend")
            pg.wait_for_selector("#applyVariant:enabled", timeout=90000)
            snap("fusion")
            pg.set_viewport_size({"width": 820, "height": 540})
            for sel in (
                "#abort",
                "#retry",
                "#applyVariant",
                "#inspectType",
                "#inspectZoom",
            ):
                box = pg.locator(sel).bounding_box()
                assert (
                    box
                    and box["x"] + box["width"] <= 820
                    and box["y"] + box["height"] <= 540
                )
            snap("compact")
            pg.set_viewport_size({"width": 1366, "height": 768})
            pg.select_option("#inspectZoom", "1")
            pg.select_option("#inspectType", "heat")
            pg.wait_for_function(
                "document.querySelector('#previewStatus').innerText.includes('热图')"
            )
            snap("heat")
            pg.click('[data-key="H"]')
            pg.wait_for_selector("#applyVariant:enabled")
            if previous:
                pg.select_option("#inspectType", "edges")
                pg.wait_for_function(
                    "document.querySelector('#previewStatus').innerText.includes('白色')"
                )
                snap("edges")
                pg.click("#manualBox summary")
                pg.fill("#left_entry", str(args.entry))
                pg.fill("#left_light", str(args.light))
                pg.fill("#left_a", "2")
                pg.fill("#left_b", "-4")
                pg.fill("#right_light", "-4")
                pg.check("#surfaceFill")
                pg.check("#retryGrain")
                assert pg.locator("#applyVariant").is_disabled()
                pg.wait_for_function(
                    "document.querySelector('#previewStatus').innerText.includes('临时预览')"
                )
                snap("manual")
                pg.click("#retry")
                pg.wait_for_selector("#applyVariant:enabled", timeout=90000)
                assert pg.locator("#variants .chosen").get_attribute("data-key") == "F"
                if pg.locator('[data-key="F+"]').count():
                    pg.click('[data-key="F+"]')
                    pg.wait_for_selector("#applyVariant:enabled")
                pg.locator("#evaluation").scroll_into_view_if_needed()
                snap("adjusted")
            pg.select_option("#inspectZoom", "2")
            snap("detail")
            pg.click("#applyVariant")
            pg.wait_for_selector("body[data-state=result]", timeout=30000)
            pg.wait_for_selector(".layer-actions button:text-is('重新融合')")
            snap("result")
            pg.click(".layer-actions button:text-is('重新融合')")
            pg.wait_for_selector("#applyVariant:enabled", timeout=90000)
            pg.click("#abort")
            assert len(api.edits) == 1 and not api.fusions
            pg.click("#btnUndo")
            pg.wait_for_selector("body[data-state=confirm]")
            assert pg.locator("#route").input_value() == "cloud"
            pg.click("#btnRedo")
            pg.wait_for_selector("body[data-state=result]")
            iid = api.latest_by_root[next(iter(api.latest_by_root))]
            assert api.save_project(iid, folder / "direct.lrproj", True)["ok"]
            restored = Api(folder)
            opened = restored.open_project(folder / "direct.lrproj")
            assert opened["ok"], opened.get("error")
            restored_id = opened["result"]["image"]["id"]
            assert (api.raw[iid] == restored.raw[restored_id]).all()
            del restored
            pg.click("#btnExport")
            pg.wait_for_selector("#receipt", timeout=30000)
            assert pg.locator("#receipt").get_attribute("data-failed") == "false"
            assert not errors, errors
        finally:
            if errors:
                print(errors)
            snap("last")
            b.close()
    if previous:
        providers.adobe_patch.assert_called_once()
    api.provider_factory.assert_not_called()
    assert digest(SOURCE) == before
    arr, icc, _ = read_rgb(SOURCE)
    out, profile, _ = read_rgb(folder / "master.png")
    report = measure(arr, out, mask)
    assert profile == icc and report["outside"] == 0 and report["inside"] > 0
    comparison(folder, previous)
    print(report, "ICC OK, no fallback provider", flush=True)


if __name__ == "__main__":
    main()
