"""Offline Chrome + Python workflow on a previous check_eg wall project.
Run python -m tests.spill_smoke runtime/<replay folder> from the repository.
"""

import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
from playwright.sync_api import sync_playwright

from app.core import guard
from app.core.bridge import Api
from tests.adobe_live import comparison
from tests.test_check_eg import SIZE, SOURCE, authorized_mask, digest, measure, read_rgb

ROOT = Path(__file__).resolve().parents[1]


def pavement():
    # Original check_eg coordinates relative to the plaza. Only pavement and curbs.
    polygons = [
        [
            (1377, 292),
            (1498, 342),
            (1467, 375),
            (1525, 406),
            (1516, 493),
            (1437, 485),
            (1410, 460),
            (1382, 477),
            (1354, 495),
            (1363, 515),
            (1382, 526),
            (1379, 544),
            (1398, 569),
            (1455, 619),
            (1532, 678),
            (1550, 735),
            (1480, 701),
            (1388, 661),
            (1316, 632),
            (1325, 609),
            (1301, 574),
            (1282, 565),
            (1262, 551),
            (1239, 535),
            (1263, 512),
            (1282, 484),
            (1296, 435),
            (1302, 399),
            (1322, 411),
            (1343, 427),
            (1351, 449),
            (1340, 461),
            (1387, 448),
            (1392, 441),
            (1380, 428),
            (1343, 411),
            (1304, 397),
            (1308, 383),
            (1344, 379),
            (1367, 350),
        ],
        [
            (715, 976),
            (776, 942),
            (783, 925),
            (837, 896),
            (881, 876),
            (934, 858),
            (980, 830),
            (1018, 791),
            (1056, 748),
            (1080, 725),
            (1094, 743),
            (1107, 778),
            (1108, 799),
            (1094, 810),
            (1050, 830),
            (1028, 854),
            (995, 874),
            (985, 897),
            (1011, 933),
            (1031, 951),
            (1020, 976),
        ],
    ]
    mask = np.zeros(SIZE[::-1], np.uint8)
    for poly in polygons:
        cv2.fillPoly(mask, [np.array(poly, np.int32) + np.int32([3100, 2040])], 1)
    return mask.astype(bool) & ~authorized_mask()


def screen_edge():
    # Separately requested trim along both edges of the curved display.
    wall = authorized_mask()
    inner = cv2.distanceTransform(wall.astype(np.uint8), cv2.DIST_L2, 5)
    outer = cv2.distanceTransform((~wall).astype(np.uint8), cv2.DIST_L2, 5)
    return (inner <= 8) & (outer <= 3.6)


def main():
    os.environ["LOCALRETOUCH_NO_GPU"] = "1"
    previous = Path(sys.argv[1]).resolve()
    folder = ROOT / "runtime" / time.strftime("spill-%Y%m%d-%H%M%S")
    folder.mkdir(parents=True)
    print(folder, flush=True)
    old = previous / "master.png"
    source_hash, old_hash = digest(SOURCE), digest(old)
    base, profile, _ = read_rgb(old)
    mask = pavement()
    (folder / "ground-mask.png").write_bytes(guard.mask_bytes(mask))
    edge = screen_edge()
    (folder / "edge-mask.png").write_bytes(guard.mask_bytes(edge))
    current_mask = "ground-mask.png"
    api = Api(folder)
    api.provider_factory = Mock(side_effect=AssertionError("unexpected model call"))
    errors = []

    def rpc(fn, args):
        assert not fn.startswith(("_", "adobe", "film")) and fn not in (
            "generate",
            "analyze",
        )
        if fn == "open_project":
            reply = api.open_project(previous / "direct.lrproj")
            assert reply["ok"], reply
            assert np.array_equal(api.raw[reply["result"]["image"]["id"]], base)
        elif fn == "export_image":
            reply = api.export_image_path(
                args[0], str(folder / "master.png"), *args[1:]
            )
        else:
            api._choose = lambda *a: str(folder / current_mask)
            reply = getattr(api, fn)(*args)
        if not reply["ok"] and fn != "mask_details":
            print(fn, reply.get("error"), flush=True)
        return reply

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", args=["--disable-gpu"])
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.set_default_timeout(25000)
        page.expose_function("rpc", rpc)
        page.add_init_script(
            "window.pywebview={api:new Proxy({}, {get:(obj,k)=>k==='then'?undefined:(...args)=>window.rpc(k,args)})};"
        )
        page.goto((ROOT / "app/web/index.html").as_uri())
        page.wait_for_function("window.__lrBridge==='real'")
        try:
            page.click("#loadProject")
            page.wait_for_selector("#spillHint")
            page.click("#btnNextFix")
            page.click("#manualMask")
            page.click("#maskIn")
            page.wait_for_function(
                "document.querySelector('#maskInfo').textContent.includes('SHA-256')"
            )
            page.select_option("#route", "spill")
            page.click("#btnGenerate")
            page.wait_for_selector("#applySpill:enabled")
            page.select_option("#inspectType", "heat")
            page.wait_for_function(
                "document.querySelector('#previewStatus').textContent.includes('切回')"
            )
            assert page.is_disabled("#applySpill")
            page.select_option("#inspectType", "output")
            page.wait_for_selector("#applySpill:enabled")
            page.locator("#spillDim").press("ArrowRight")
            assert page.is_disabled("#applySpill")
            page.wait_for_selector("#applySpill:enabled")
            page.screenshot(path=str(folder / "preview.png"))
            page.click("#applySpill")
            page.wait_for_selector("body[data-state=result]")
            page.click(".layer-actions button:text-is('调整反光')")
            page.wait_for_selector("#applySpill:enabled")
            assert page.input_value("#spillDim") == "76"
            page.click("#abort")
            page.click("#btnUndo")
            page.wait_for_selector("body[data-state=confirm]")
            assert page.input_value("#route") == "spill"
            page.click("#btnRedo")
            page.wait_for_selector("body[data-state=result]")
            assert len(api.edits) == 2 and not api.fusions
            iid = api.latest_by_root[next(iter(api.latest_by_root))]
            ground = api.raw[iid]
            current_mask = "edge-mask.png"
            page.click("#btnNextFix")
            page.click("#manualMask")
            page.click("#maskIn")
            page.wait_for_function(
                "document.querySelector('#maskInfo').textContent.includes('SHA-256')"
            )
            page.select_option("#route", "spill")
            page.click("#btnGenerate")
            page.select_option("#spillType", "fringe")
            page.locator("#spillStrength").press("End")
            page.wait_for_selector("#applySpill:enabled")
            assert page.input_value("#spillStrength") == "100"
            page.screenshot(path=str(folder / "fringe.png"))
            page.click("#applySpill")
            page.wait_for_selector(
                ".layer-actions button:text-is('调整色边')", timeout=45000
            )
            assert len(api.edits) == 3 and not api.fusions
            iid = api.latest_by_root[next(iter(api.latest_by_root))]
            assert api.save_project(iid, folder / "plaza.lrproj", True)["ok"]
            reopened = Api(folder)
            restored = reopened.open_project(folder / "plaza.lrproj")
            assert restored["ok"], restored.get("error")
            assert np.array_equal(
                reopened.raw[restored["result"]["image"]["id"]], api.raw[iid]
            )
            del reopened
            page.click("#btnExport")
            page.wait_for_selector("#receipt", timeout=45000)
            assert page.get_attribute("#receipt", "data-failed") == "false"
            assert not errors, errors
        finally:
            page.screenshot(path=str(folder / "last.png"))
            browser.close()
            print(errors, flush=True)
    api.provider_factory.assert_not_called()
    comparison(folder, None, previous)
    viewer = folder / "compare.html"
    html = (
        viewer.read_text(encoding="utf8")
        .replace("Adobe 云端直连 · 初次融合", "墙面、地面反光与屏幕色边校正")
        .replace("灯带样片对比", "屏幕边缘与地面反光对比")
        .replace("[1200,740,3300,2277]", "[1400,775,3330,2242]")
        .replace("弧线、两端接缝和路面反光", "屏幕上下沿、右端转角和地面亮斑")
    )
    viewer.write_text(html, encoding="utf8")
    assert (source_hash, old_hash) == (digest(SOURCE), digest(old))
    original, icc, metadata = read_rgb(SOURCE)
    out, new_icc, output_meta = read_rgb(folder / "master.png")
    assert icc == new_icc == profile and icc
    incremental = measure(base, ground, mask)
    edge_report = measure(ground, out, edge)
    assert edge_report["outside"] == 0 and edge_report["inside"] > 0
    (folder / "edge-changed.png").write_bytes(
        guard.mask_bytes(np.any(ground != out, axis=2))
    )
    total = measure(original, out, mask | edge | authorized_mask())
    assert incremental["inside"] > 0 and incremental["outside"] == total["outside"] == 0
    changed = np.any(base != ground, axis=2)
    (folder / "ground-changed.png").write_bytes(guard.mask_bytes(changed))

    # Scene-specific independent metric in the original native ICC values.
    def blue(arr):
        r, g, b = arr[mask].astype(np.int16).T
        return int(((b - r > 45) & (g - r > 24)).sum())

    def edge_blue(arr):
        r, _, b = arr[edge].astype(np.int16).T
        return int((b - r > 25).sum())

    report = {
        "edge": edge_report,
        "edge_pixels": int(edge.sum()),
        "edge_blue_before": edge_blue(ground),
        "edge_blue_after": edge_blue(out),
        "original": source_hash,
        "previous": old_hash,
        "output": digest(folder / "master.png"),
        "icc_equal": True,
        "original_metadata": metadata,
        "output_metadata": output_meta,
        "ground_pixels": int(mask.sum()),
        "incremental": incremental,
        "total": total,
        "strong_cyan_before": blue(base),
        "strong_cyan_after": blue(out),
    }
    print(report, flush=True)
    assert blue(out) < blue(base) * 0.15
    assert edge_blue(out) < edge_blue(ground) * 0.02
    (folder / "details-report.json").write_text(
        json.dumps(report, indent=2, default=float), encoding="utf8"
    )


if __name__ == "__main__":
    main()
