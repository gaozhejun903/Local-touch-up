"""Projection removal on a surface with real relief and conflicting generated details."""

import unittest
from unittest.mock import patch

import numpy as np

from app.core import fusion, seams


class SurfaceTests(unittest.TestCase):
    def setUp(self):
        y, x = np.indices((180, 384))
        # Material visible on both ends, hard rim and a projected cool centre.
        self.mask = (x >= 37) & (x < 347) & (y >= 45) & (y < 144)
        wall = (y >= 45) & (y < 144)
        self.core = self.mask & (x > 80) & (x < 300) & (y > 58) & (y < 128)
        self.clean = np.empty((180, 384, 3), dtype=np.uint8)
        self.clean[:] = [44, 61, 71]
        self.clean[wall] = [179, 128, 107]
        self.ribs = 1.2 * np.sin(2 * np.pi * x / 6)
        self.clean[wall] = np.rint(self.clean[wall] + self.ribs[wall, None])
        self.base = self.clean.copy()
        cast = self.mask & (x >= 60) & (x < 318)
        self.base[cast] = np.rint([57, 173, 204] + self.ribs[cast, None])
        self.source = np.full_like(self.clean, [203, 143, 96])
        self.source[:, 155:203] = [145, 85, 47]
        self.source[:, 126:128] = [80, 65, 58]
        self.opts = {"align": False, "width": 6}

    def test_restore_ribs_remove_false_joint_and_reduce_colour_error(self):
        variants, report, _ = fusion.compare(
            self.base, self.source, self.mask, self.opts
        )
        self.assertEqual(set(report["material_reference"]), {"left", "right"})
        natural = variants["N"]
        self.assertTrue(natural["review"])
        self.assertNotEqual(report["best"], "N")
        out = natural["output"]
        np.testing.assert_array_equal(out[~self.mask], self.base[~self.mask])
        truth = fusion.lab(self.clean)[self.core]

        def error(img):
            return seams.delta_e00(truth, fusion.lab(img)[self.core]).mean()

        self.assertLess(error(out), error(self.source) * 0.65)
        self.assertLess(np.abs(out[89, 126].astype(float) - out[89, 124]).max(), 12)
        self.assertGreater(
            np.corrcoef(out[90, 80:140, 1], self.ribs[90, 80:140])[0, 1], 0.7
        )
        self.assertLess(out[90, 80:300, 1].std(), 6)
        np.testing.assert_array_equal(out[90, 40:55], self.base[90, 40:55])

    def test_clipping_edge_does_not_borrow_colored_reflection(self):
        self.base[40:45, 85:300] = [10, 122, 215]
        variants, _, _ = fusion.compare(self.base, self.source, self.mask, self.opts)
        output = variants["N"]["output"]
        rim = output[45:48, 100:270].astype(float)
        self.assertLess((rim[..., 2] - rim[..., 0]).max(), 15)
        np.testing.assert_array_equal(output[~self.mask], self.base[~self.mask])

    def test_grain_cannot_restore_blue_at_the_rim(self):
        # Reproduce a texture pass that restores original data wherever its
        # own weight is zero. The completed material still owns the inner rim.
        def fake_grain(base, img, ref, weight, opts, origin):
            result = img.copy()
            result[weight == 0] = base[weight == 0]
            result[weight > 0.9] = result[weight > 0.9] + 1
            return result, 1

        with patch("app.core.fusion.texture", side_effect=fake_grain):
            variants, _, _ = fusion.compare(
                self.base, self.source, self.mask, {**self.opts, "grainMatch": True}
            )
        clean = variants["N"]["output"]
        grain = variants["N+"]["output"]
        self.assertTrue(np.any(clean[45, 80:300] != self.base[45, 80:300]))
        np.testing.assert_array_equal(grain[45, 80:300], clean[45, 80:300])
        np.testing.assert_array_equal(grain[~self.mask], self.base[~self.mask])
        self.assertFalse(np.array_equal(clean, grain))

    def test_decline_missing_reference_holes_and_mismatched_material(self):
        for case in ("locked", "hole", "same", "unrelated", "off"):
            m = self.mask.copy()
            base = self.base.copy()
            opts = self.opts.copy()
            exclude = None
            if case == "locked":
                exclude = ~m
            if case == "hole":
                m[80:95, 270:280] = False
            if case == "same":
                base = self.source
            if case == "unrelated":
                base[:] = [57, 173, 204]
            if case == "off":
                opts["tint"] = False
            with self.subTest(case=case):
                choices, report, _ = fusion.compare(
                    base, self.source, m, opts, excluded=exclude
                )
                self.assertNotIn("N", choices)
                self.assertFalse(report["material_reference"])

    def test_protected_pixels_cannot_colour_the_new_surface(self):
        lock = np.zeros_like(self.mask)
        lock[25:45, 160:210] = True
        results = []
        for pixel in ([255, 0, 0], [0, 255, 255]):
            base = self.base.copy()
            base[lock] = pixel
            variants, _, _ = fusion.compare(
                base, self.source, self.mask, self.opts, excluded=lock
            )
            out = variants["N"]["output"]
            np.testing.assert_array_equal(out[lock], base[lock])
            results.append(out[self.mask])
        np.testing.assert_array_equal(*results)

    def test_saved_material_respects_switches_and_does_not_mutate_source(self):
        cache = {}
        src = self.source.copy()
        first, _, _ = fusion.compare(
            self.base, self.source, self.mask, self.opts, cache=cache
        )
        second, _, _ = fusion.compare(
            self.base,
            self.source,
            self.mask,
            {**self.opts, "grainMatch": True},
            cache=cache,
        )
        self.assertIn("N", first)
        np.testing.assert_array_equal(src, self.source)
        np.testing.assert_array_equal(first["N"]["output"], second["N"]["output"])
        if "N+" in second:
            keep = (first["N"]["output"] == self.base).all(axis=2)
            np.testing.assert_array_equal(second["N+"]["output"][keep], self.base[keep])
