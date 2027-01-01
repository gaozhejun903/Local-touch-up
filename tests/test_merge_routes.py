"""Exercise independent cloud and desktop routes, including re-open and cost controls."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from app.core import guard, imaging
from app.core.adobe import AdobeError
from app.core.bridge import Api
from tests.test_unified import BAD_CONTENT, OK, FakeReviewer, make_base, smooth_patch


class Routes(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.api = Api(self.root)
        self.api.provider_factory = Mock(
            side_effect=AssertionError("unexpected generation")
        )
        self.api.reviewer = FakeReviewer([BAD_CONTENT, OK])
        self.base = make_base()
        Image.fromarray(self.base).save(
            self.root / "base.png", icc_profile=imaging.srgb_icc_bytes()
        )
        self.iid = self.api.load_image_path(str(self.root / "base.png"))["image"]["id"]
        self.spec = {
            "bbox": [0.28, 0.22, 0.8, 0.84],
            "protect": {"bbox": [0.41, 0.42, 0.48, 0.5]},
        }
        self.options = {"backend": "cloud", "allow_cloud": True, "assume_srgb": True}
        self.calls = []
        mocked = patch("app.core.providers.adobe_patch", side_effect=self.cloud)
        self.adobe = mocked.start()
        self.addCleanup(mocked.stop)

    def cloud(self, rgb, mask, prompt, *args):
        self.calls.append(prompt)
        return guard.png(smooth_patch(rgb, mask, (22, 12, 25))), "response"

    def replace(self, **options):
        return self.api.unified_replace(
            self.iid, self.spec, "小块色斑", "保留纹理", {**self.options, **options}
        )

    def test_no_fallback_or_implicit_approval(self):
        with patch(
            "app.core.photoshop.status",
            return_value={"available": False, "detail": "未找到 Photoshop"},
        ):
            self.assertFalse(self.replace(backend="local")["ok"])
            self.assertFalse(self.replace(backend="unknown")["ok"])
            self.assertFalse(self.replace(allow_cloud=False)["ok"])
        self.adobe.assert_not_called()
        self.api.provider_factory.assert_not_called()
        self.assertFalse(self.api.edits)

    def test_single_generation_and_verified_project(self):
        reply = self.replace()
        self.assertTrue(reply["ok"], reply.get("error"))
        self.assertEqual(len(self.calls), 1)
        v = reply["result"]["verification"]
        self.assertEqual(v["backend"], "cloud")
        self.assertFalse(v["passed"])
        self.assertEqual(v["rounds"][0]["retry_mode"], "manual")
        current = reply["result"]["image"]["id"]
        cut = imaging.rasterize_mask((320, 240), self.spec)
        np.testing.assert_array_equal(self.api.raw[current][~cut], self.base[~cut])
        saved = self.root / "project.lrproj"
        self.assertTrue(self.api.save_project(current, saved, True)["ok"])
        restored = Api(self.root)
        loaded = restored.open_project(saved)
        self.assertTrue(loaded["ok"], loaded.get("error"))
        iid = loaded["result"]["image"]["id"]
        layer = restored.list_edits(iid)["edits"][0]
        self.assertTrue(layer["needs_review"])
        self.assertEqual(layer["verification"], v)
        self.assertFalse(restored.regenerate_edit(layer["id"], None, None, iid)["ok"])
        self.assertEqual(len(self.calls), 1)

    def test_retry_requires_new_adobe_material(self):
        reply = self.replace(allow_retry=True)
        self.assertTrue(reply["ok"], reply.get("error"))
        self.assertEqual(len(self.calls), 2)
        self.assertIn("二次处理补充要求", self.calls[1])
        rounds = reply["result"]["verification"]["rounds"]
        self.assertEqual(len(rounds), 2)
        self.assertFalse(rounds[1]["patch"]["reused"])
        self.assertEqual(rounds[1]["photoshop"]["backend"], "adobe_cloud")

    def test_cloud_retry_failure_preserves_flagged_first_candidate(self):
        def broken(*args):
            if self.calls:
                raise AdobeError("本次回传失败")
            return self.cloud(*args)

        self.adobe.side_effect = broken
        reply = self.replace(allow_retry=True)
        self.assertTrue(reply["ok"], reply.get("error"))
        v = reply["result"]["verification"]
        self.assertEqual(v["retry_error"], "本次回传失败")
        self.assertFalse(v["passed"])
        self.assertEqual(len(v["rounds"]), 1)
        self.assertEqual(self.adobe.call_count, 2)
        self.assertEqual(len(self.api.reviewer.calls), 1)

    def test_untagged_or_cancelled_never_commits(self):
        self.assertFalse(self.replace(assume_srgb=False)["ok"])
        job = self.api.unified_start(self.iid, self.spec, "", "保留纹理", self.options)

        def cancel(*args):
            self.api.unified_cancel(job["job_id"])
            raise AdobeError("取消")

        self.adobe.side_effect = cancel
        self.assertEqual(self.api.unified_run(job["job_id"])["code"], "cancelled")
        self.assertFalse(self.api.edits)
