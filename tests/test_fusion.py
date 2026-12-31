"""CPU regression cases for the fusion workflow, no provider or network needed."""

import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np
from PIL import Image

from app.core import fusion, guard, imaging, policy
from app.core.bridge import Api


class FusionTests(unittest.TestCase):
    def setUp(self):
        self.base = np.full((161, 257, 3), 148, np.uint8)
        self.mask = np.zeros(self.base.shape[:2], bool)
        self.mask[35:125, 43:215] = True
        self.src = self.base.copy()
        self.src[self.mask] = 196

    def test_inward_boundary_and_holes(self):
        m = self.mask.copy()
        m[77:80, 121:124] = False
        w = fusion.feather(m, 8)
        self.assertEqual((w[35, 80], w[76, 122], w[43, 80]), (0, 0, 1))
        self.assertTrue((np.diff(w[35:50, 80]) >= 0).all())
        self.assertFalse(w[~m].any())
        narrow = m.copy()
        narrow[3:4, 7:40] = True
        with self.assertRaises(ValueError):
            fusion.feather(narrow, 3)
        np.testing.assert_array_equal(fusion.feather(narrow, 0), narrow)

    def test_identity_and_no_reference(self):
        choices, r, _ = fusion.compare(self.base, self.base, self.mask, {})
        self.assertIsNone(r["best"])
        for v in choices.values():
            self.assertFalse(v["changed"])
        choices, r, _ = fusion.compare(self.base, self.src, np.ones_like(self.mask), {})
        self.assertIsNone(r["best"])
        self.assertTrue(r["warnings"])
        self.assertIsNone(choices["A"]["score"])
        with self.assertRaises(ValueError):
            fusion.compare(self.base, self.src, ~np.ones_like(self.mask), {})

    def test_split_glass(self):
        h, _w = self.mask.shape
        glass = self.base.copy()
        glass[:, :128] = np.linspace(125, 155, h).astype("uint8")[:, None, None]
        glass[:, 128:] = np.linspace(170, 190, h).astype("uint8")[:, None, None]
        glass[:, 127:130] = 20
        lock = np.zeros_like(self.mask)
        lock[:, 127:130] = True
        mask = self.mask & ~lock
        base = glass.copy()
        base[60:99, 90:160][~lock[60:99, 90:160]] -= 35
        outputs = []
        for offset in (12, 20):
            src = glass.copy()
            src[:, :127] += offset
            src[:, 130:] -= 12
            choices, report, _ = fusion.compare(
                base, src, mask, {"align": False, "width": 6}, excluded=lock
            )
            self.assertGreaterEqual(len(report["regions"]), 2)
            for item in choices.values():
                np.testing.assert_array_equal(item["output"][~mask], base[~mask])
            out = choices["B"]["output"]
            self.assertLess(np.abs(out[mask].astype(float) - glass[mask]).mean(), 1)
            outputs.append(out)
        np.testing.assert_array_equal(outputs[0][:, 130:], outputs[1][:, 130:])

    def test_registration_holdout_and_missing_detail(self):
        rng = np.random.default_rng(17)
        base = rng.integers(30, 200, (360, 400, 3), np.uint8)
        affine = cv2.getRotationMatrix2D((200, 180), 0.2, 1.005)
        affine[0, 2] += 2
        src = cv2.warpAffine(base, affine, (400, 360))
        ref = np.ones((360, 400), bool)
        ref[119:267, 110:308] = False
        _, _, reg = fusion.register(base, src, ref)
        self.assertTrue(reg["applied"], reg)
        self.assertLess(reg["after"], 1)
        _, _, reg = fusion.register(self.src, self.base, ~self.mask)
        self.assertFalse(reg["applied"])

    def test_boundary_diagnostic(self):
        variants, r, _ = fusion.compare(self.base, self.src, self.mask, {})
        np.testing.assert_array_equal(variants["H"]["output"], self.src)
        self.assertTrue(r["edge_risk"])
        self.assertIsNone(r["best"])
        self.assertGreater(variants["A"]["edge_residual"], 0)
        self.assertTrue(variants["C"]["worst"])

    def test_texture_is_repeatable(self):
        noisy = (
            np.random.default_rng(28)
            .normal(148, 3, self.base.shape[:2])
            .astype(np.uint8)
        )
        base = np.repeat(noisy[:, :, None], 3, axis=2)
        args = (
            base,
            self.base,
            ~self.mask,
            self.mask.astype(np.float32),
            {"grainMatch": True},
            (16, 32),
        )
        a, ratio = fusion.texture(*args)
        self.assertTrue(0.8 <= ratio <= 1.25, ratio)
        np.testing.assert_array_equal(a, fusion.texture(*args)[0])
        np.testing.assert_array_equal(a[~self.mask], base[~self.mask])

    def test_cancel_stale_apply_and_project(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            api = Api(root)
            api.provider_factory = Mock(side_effect=AssertionError("model call"))

            def save(name, rgb):
                Image.fromarray(rgb).save(
                    root / name, icc_profile=imaging.srgb_icc_bytes()
                )
                return root / name

            iid = api.load_image_path(str(save("base.png", self.base)))["image"]["id"]
            spec = {"binary": base64.b64encode(guard.mask_bytes(self.mask)).decode()}
            ps = api.prepare_ps(iid, spec, "repair")
            self.assertIn(
                policy.EDIT_PROMPT_CONSTRAINTS_EN,
                (Path(ps["path"]) / "instruction.txt").read_text(encoding="utf8"),
            )
            token = api._register_patch(iid, save("patch.png", self.src))["token"]
            spec.update(patch={"token": token, "photoshop": True})
            wrong = {**spec, "protect": {"bbox": [0.4, 0.4, 0.5, 0.5]}}
            self.assertFalse(api.fusion_start(iid, wrong, "", "", {})["ok"])
            for stage in ("cancel", "stale", "apply"):
                task = api.fusion_start(iid, spec, "", "", {})
                tid = task["task_id"]
                self.assertTrue(
                    api.fusion_preview(tid, {"width": 0, "mode": "distance"})["ok"]
                )
                self.assertFalse(api.edits)
                if stage == "cancel":
                    api.fusion_cancel(tid)
                if stage == "stale":
                    api.confirm_limit(iid, [0, 0, 0.8, 0.8])
                reply = api.fusion_apply(tid, "A", task["revision"])
                self.assertEqual(reply["ok"], stage == "apply", reply.get("error"))
                api.confirm_limit(iid, None)
            current = reply["result"]["image"]["id"]
            for keep in (False, True):
                path = root / f"project{keep}.lrproj"
                self.assertTrue(api.save_project(current, path, keep)["ok"])
                restored = Api(root)
                restored.provider_factory = api.provider_factory
                restored_id = restored.open_project(path)["result"]["image"]["id"]
                np.testing.assert_array_equal(restored.raw[restored_id], self.src)
                eid = next(iter(restored.edits))
                job = restored.fusion_start(restored_id, {}, "", "", {}, eid)
                self.assertEqual(job["ok"], keep)
                if keep:
                    self.assertTrue(
                        restored.fusion_preview(
                            job["task_id"], {"width": 9, "mode": "distance"}
                        )["ok"]
                    )
                    updated = restored.fusion_apply(
                        job["task_id"], "A", job["revision"]
                    )
                    self.assertTrue(updated["ok"], updated.get("error"))
                    new = updated["result"]["image"]["id"]
                    np.testing.assert_array_equal(restored.raw[restored_id], self.src)
                    np.testing.assert_array_equal(
                        restored.raw[new][~self.mask], self.base[~self.mask]
                    )
            api.provider_factory.assert_not_called()

    @patch.dict("os.environ", LOCALRETOUCH_NO_GPU="1")
    def test_no_gpu(self):
        with patch("app.core.film.get_host") as host:
            self.assertFalse(Api().film_status()["available"])
            host.assert_not_called()
