"""Run real LocalRetouch paths on check_eg without contacting any image service."""

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import base64
import json
import numpy as np

from app.core.bridge import Api
from app.core import guard
from tests.test_check_eg import (
    authorized_mask,
    read_rgb,
    SOURCE,
    FINAL,
    measure,
    digest,
)


def ok(reply):
    if not reply.get("ok"):
        raise RuntimeError(reply.get("error"))
    return reply


def run(mode, folder):
    start = time.monotonic()
    api = Api(config_dir=str(folder))
    iid = ok(api.load_image_path(str(SOURCE)))["image"]["id"]
    mask = authorized_mask()
    binary = base64.b64encode(guard.mask_bytes(mask)).decode()
    if mode == "patch":
        patch = api._register_patch(iid, FINAL)
        spec = dict(binary=binary, patch=dict(token=patch["token"], direct=True))
        result = ok(api.generate(iid, "灯带", "直接写入已羽化补丁", spec, False, False))
    elif mode == "denoise":
        job = ok(
            api.photo_start(
                iid, dict(mode="local", limit=0, protect=dict(binary=binary))
            )
        )
        trial = ok(api.photo_trial(job["task_id"]))
        print(
            "sigma",
            job["sigma"],
            "best",
            trial["best"],
            "tiles",
            len(job["samples"]),
            flush=True,
        )
        result = ok(api.photo_finish(job["task_id"], "B"))
    elif mode == "film":
        if not api.film_status()["available"]:
            return api.film_status()
        result = ok(
            api.apply_film(
                iid, "kodak_portra_400", "kodak_portra_endura", 0.65, 0, False, False
            )
        )
    else:
        raise ValueError(mode)
    oid = result["result"]["image"]["id"]
    reply = ok(api.export_image_path(oid, str(folder / (mode + ".png"))))
    src, icc, _ = read_rgb(SOURCE)
    dst, icc2, _ = read_rgb(Path(reply["path"]))
    if not reply["verification"]["passed"] or icc != icc2:
        raise RuntimeError("导出校验失败")
    if mode == "patch":
        np.testing.assert_array_equal(dst, read_rgb(FINAL)[0])
        project = ok(api.save_project(oid, str(folder / "lamp.lrproj")))
        ok(api.save_psd(oid, str(folder / "lamp.psd")))
        restored = Api()
        reopened = ok(restored.open_project(project["path"]))
        np.testing.assert_array_equal(
            restored.raw[reopened["result"]["image"]["id"]], dst
        )
    allowed = (
        mask if mode == "patch" else ~mask if mode == "denoise" else np.ones_like(mask)
    )
    report = measure(src, dst, allowed)
    if report["outside"] or not report["inside"]:
        raise RuntimeError(str(report))
    report.update(seconds=round(time.monotonic() - start, 2), icc_identical=True)
    return report


if __name__ == "__main__":
    folder = ROOT / "runtime" / time.strftime("check-%Y%m%d-%H%M%S")
    folder.mkdir(parents=True, exist_ok=False)
    print(folder, flush=True)
    before = digest(SOURCE)
    reports = {}
    for mode in sys.argv[1:] or ["patch", "denoise", "film"]:
        reports[mode] = run(mode, folder)
        print(mode, reports[mode], flush=True)
        if digest(SOURCE) != before:
            raise RuntimeError("原片哈希变化")
        (folder / "results.json").write_text(
            json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf8"
        )
    html = (ROOT / "docs/check_eg.html").read_text(encoding="utf8")
    html = html.replace(
        "const results = {};",
        "const results = "
        + json.dumps(
            {
                k: name
                for k, name in [
                    ("patch", "直接补丁"),
                    ("denoise", "降噪与锐化 B"),
                    ("film", "胶片 65%"),
                ]
                if "seconds" in reports.get(k, {})
            },
            ensure_ascii=False,
        )
        + ";",
    )
    html = html.replace("../check_eg/", "../../check_eg/")
    (folder / "compare.html").write_text(html, encoding="utf8")
