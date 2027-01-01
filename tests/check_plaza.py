"""Apply the separately authorized road and screen-edge corrections to both check_eg PNGs.
Run python -m tests.check_plaza. Never borrow a corrected file as material for another.
"""

import base64
import json
import time
from pathlib import Path
from unittest.mock import Mock

import numpy as np

from app.core import guard
from app.core.bridge import Api
from tests.spill_smoke import pavement, screen_edge
from tests.test_check_eg import DRAFT, FINAL, digest, measure, read_rgb


def process(source, folder, road, edge):
    folder.mkdir(parents=True)
    original_hash = digest(source)
    arr, icc, _ = read_rgb(source)
    api = Api(folder)
    api.provider_factory = Mock(side_effect=AssertionError("unexpected AI call"))
    iid = api.load_image_path(str(source))["image"]["id"]
    for mask, fringe in ((road, False), (edge, True)):
        spec = {"binary": base64.b64encode(guard.mask_bytes(mask)).decode()}
        opts = {
            "mode": "spill",
            "fringe": fringe,
            "strength": 100 if fringe else 94,
            "dim": 75 if fringe else 76,
        }
        tid = api.fusion_start(iid, spec, "", "", opts)["task_id"]
        preview = api.fusion_preview(tid, opts)
        assert preview["ok"], preview.get("error")
        print(
            source.stem,
            preview["report"]["detected"],
            preview["choices"]["S"]["changed"],
            flush=True,
        )
        result = api.fusion_apply(tid, "S", preview["revision"])
        assert result["ok"], result.get("error")
        updated = result["result"]["image"]["id"]
        report = measure(api.raw[iid], api.raw[updated], mask)
        assert report["inside"] > 0 and report["outside"] == 0
        iid = updated
    project = folder / "plaza.lrproj"
    assert api.save_project(iid, project, True)["ok"]
    reopened = Api(folder)
    restored = reopened.open_project(project)
    assert np.array_equal(reopened.raw[restored["result"]["image"]["id"]], api.raw[iid])
    del reopened
    out = folder / "master.png"
    saved = api.export_image_path(iid, str(out))
    assert saved["ok"], saved.get("error")
    after, tag, _ = read_rgb(out)
    result = measure(arr, after, road | edge)
    assert result["outside"] == 0 and (not icc or tag == icc)
    assert original_hash == digest(source)
    api.provider_factory.assert_not_called()
    audit = json.loads(
        (folder / "master.png.audit" / "report.json").read_text(encoding="utf8")
    )
    print(
        source.name,
        result,
        audit["passed"],
        audit["notes"],
        audit["reasons"],
        flush=True,
    )


if __name__ == "__main__":
    work = Path("runtime").resolve() / time.strftime("plaza-%Y%m%d-%H%M%S")
    print(work, flush=True)
    road, edge = pavement(), screen_edge()
    for item, name in ((DRAFT, "draft"), (FINAL, "p3")):
        process(item, work / name, road, edge)
