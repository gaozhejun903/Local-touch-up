"""Ground-truth, scope and lifecycle tests for diffuse light correction."""

import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
from PIL import Image

from app.core import guard, imaging, spill
from app.core.bridge import Api


def scene(color=(5, 80, 108), tint=(0, 0, 0), seed=0):
    y, x = np.mgrid[-80:80, -120:120]
    rng = np.random.default_rng(seed)
    grain = rng.normal(0, 3, x.shape)
    texture = grain + 4 * np.cos(x * 1.8) + 5 * np.sin(y * 0.8)
    surface = 65 + seed * 9 + texture + x * 0.045
    ground = np.rint(surface[..., None] + np.asarray(tint))
    field = np.maximum(0, 1 - (x / 88) ** 2 - (y / 56) ** 2) ** 2
    image = ground + field[..., None] * np.asarray(color)
    return ground.astype(np.uint8), np.rint(image).astype(np.uint8), field


def correct(arr, mask, excluded=None, **settings):
    candidates, report, ref = spill.compare(arr, mask, settings, excluded, lambda: None)
    return candidates["S"]["output"], report, ref


class SpillTests(unittest.TestCase):
    def test_color_texture_and_light(self):
        for index, (color, tint) in enumerate(
            [
                ((5, 80, 108), (0, 0, 0)),
                ((98, 17, 82), (3, 0, -3)),
                ((10, 98, 33), (-3, 0, 5)),
                ((105, 57, 3), (4, 0, -4)),
                ((100, 8, 9), (0, 0, 0)),
                ((96, 7, 13), (0, 0, 0)),
            ]
        ):
            with self.subTest(color=color):
                truth, arr, field = scene(color, tint, index)
                mask = field > 0
                out, _, _ = correct(arr, mask)
                np.testing.assert_array_equal(arr[~mask], out[~mask])
                core = field > 0.32

                def error(a, core=core, truth=truth):
                    return np.abs(a[core].astype(float) - truth[core]).mean()

                self.assertLess(error(out), error(arr) * 0.49)

                def texture(a, core=core):
                    gray = a.astype(np.float32).mean(axis=2)
                    return (gray - cv2.GaussianBlur(gray, (7, 7), 1.5))[core]

                self.assertGreater(
                    np.corrcoef(texture(truth), texture(out))[0, 1], 0.97
                )
                self.assertLess(out[core].mean(), arr[core].mean() - 5)

    def test_target_exclusions_and_lights(self):
        _, arr, field = scene()
        arr[72:80, 65:80] = [195, 81, 15]
        arr[72:80, 90:105] = [241, 254, 255]
        arr[82:84, 78:135] = [200, 200, 200]
        protected = np.zeros_like(field, bool)
        protected[68:95, 113:124] = True
        mask = (field > 0) & ~protected
        out, _, ref = correct(arr, mask, protected, target="#00baff")
        untouched = ~mask
        untouched[72:80, 65:80] = True
        untouched[72:80, 90:105] = True
        untouched[82:84, 78:135] = True
        self.assertFalse(ref[protected].any())
        np.testing.assert_array_equal(out[untouched], arr[untouched])
        self.assertGreater(np.count_nonzero(np.any(out != arr, axis=2)), 1000)
        idle, _, _ = correct(arr, mask, strength=0, dim=0)
        np.testing.assert_array_equal(idle, arr)
        tint_only, _, _ = correct(arr, mask, dim=0)
        self.assertLess(np.abs(tint_only.mean(2) - arr.mean(2)).max(), 1)

    def test_unsuitable_input(self):
        truth, arr, field = scene()
        for a, mask, opts in [
            (truth, field > 0, {}),
            (arr, field >= 0, {}),
            (arr, field > 0, {"target": "#777777"}),
            (arr, field > 0, {"strength": 101}),
            (arr, field > 0, {"target": "#ff0000"}),
        ]:
            with self.assertRaises(ValueError):
                correct(a, mask, **opts)

    def test_curved_one_pixel_fringes_and_glass(self):
        y, x = np.mgrid[:120, :210]
        distance = y - np.rint(50 + 12 * np.sin(x * 0.042))
        cut = np.abs(distance) <= 5
        hole = (x >= 100) & (x < 114)
        for hue in ((11, 151, 224), (199, 18, 182), (48, 209, 35), (196, 68, 10)):
            with self.subTest(hue=hue):
                frame = np.where(
                    (distance < 0)[..., None], [142, 123, 112], [39, 42, 46]
                ).astype(np.uint8)
                frame[distance == 0] = hue
                frame[distance > 8] = hue
                frame[(x > 130) & (x < 160) & (distance == -3)] = [231, 232, 231]
                mask = cut & ~hole
                corrected, _, ref = correct(
                    frame, mask, hole, fringe=True, strength=100
                )
                stroke = (distance == 0) & mask
                np.testing.assert_array_equal(corrected[~stroke], frame[~stroke])
                self.assertLess(np.ptp(corrected[stroke], axis=1).max(), 24)
                self.assertFalse(ref[hole].any())
                single, _, _ = correct(frame, stroke, hole, fringe=True, strength=100)
                self.assertLess(np.ptp(single[stroke], axis=1).max(), 26)
                np.testing.assert_array_equal(single[~stroke], frame[~stroke])

    def test_fringe_requires_local_evidence_or_explicit_color(self):
        a = np.full((110, 175, 3), [125, 79, 61], np.uint8)
        mask = np.zeros(a.shape[:2], bool)
        mask[:, 45:70] = True
        with self.assertRaises(ValueError):
            correct(a, mask, fringe=True)
        a[20:25, 56] = [45, 134, 147]
        out, _, _ = correct(a, mask, fringe=True, target="#00bfff")
        # The recovered edge should resemble the warm reference, not flat grey.
        self.assertLess(np.abs(out[20:25, 56].astype(int) - [125, 79, 61]).max(), 25)
        self.assertTrue((out[20:25, 56, 0] > out[20:25, 56, 2]).all())
        np.testing.assert_array_equal(out[~mask], a[~mask])

    def test_read_only_advisory(self):
        before = np.full((180, 240, 3), 70, np.uint8)
        mask = np.zeros(before.shape[:2], bool)
        mask[25:100, 40:150] = True
        before[mask] = [170, 63, 149]
        after = before.copy()
        after[mask] = 70
        self.assertIsNone(spill.nearby(before, after, mask))
        for frame in (before, after):
            frame[112:150, 125:172] = [131, 40, 110]
        saved = after.copy()
        self.assertTrue(spill.nearby(before, after, mask))
        np.testing.assert_array_equal(after, saved)
        self.assertIsNone(spill.nearby(before, before, mask))
        after[112:150, 125:172] = [20, 123, 129]
        self.assertIsNone(spill.nearby(before, after, mask))

    def test_preview_lifecycle_and_reblend(self):
        _, arr, field = scene()
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "input.png"
            Image.fromarray(arr).save(path, icc_profile=imaging.srgb_icc_bytes())
            api = Api(Path(d))
            api.provider_factory = Mock(side_effect=AssertionError("model called"))
            iid = api.load_image_path(str(path))["image"]["id"]
            spec = {
                "binary": base64.b64encode(guard.mask_bytes(field > 0)).decode(),
                "protect": {"bbox": [0.45, 0.45, 0.55, 0.55]},
            }
            options = {"mode": "spill"}
            for cancel in (True, False):
                job = api.fusion_start(iid, spec, "", "", options)
                tid = job["task_id"]
                old = api.fusion_preview(tid, options)
                if cancel:
                    self.assertTrue(api.fusion_cancel(tid)["ok"])
                    self.assertFalse(api.fusion_apply(tid, "S", old["revision"])["ok"])
                    continue
                new = api.fusion_preview(tid, {**options, "dim": 50})
                self.assertFalse(api.fusion_apply(tid, "S", old["revision"])["ok"])
                self.assertFalse(api.edits)
                result = api.fusion_apply(tid, "S", new["revision"])["result"]
            edited = result["image"]["id"]
            self.assertNotEqual(api.raw[edited].tobytes(), arr.tobytes())
            allowed = imaging.rasterize_mask((240, 160), spec)
            np.testing.assert_array_equal(api.raw[edited][~allowed], arr[~allowed])
            tid = api.fusion_start(edited, {}, "", "", options, result["edit_id"])[
                "task_id"
            ]
            preview = api.fusion_preview(tid, options)
            updated = api.fusion_apply(tid, "S", preview["revision"])["result"][
                "image"
            ]["id"]
            self.assertFalse(np.array_equal(api.raw[updated], api.raw[edited]))
            np.testing.assert_array_equal(api.raw[updated][~allowed], arr[~allowed])
            api.provider_factory.assert_not_called()
