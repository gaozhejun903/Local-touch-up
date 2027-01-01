import unittest
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

from app.core import photoshop, unified


class ShadowBlendTests(unittest.TestCase):
    def test_short_gap_does_not_cast_a_wide_halo(self):
        base = np.zeros((96, 96, 3), np.uint8)
        base[12:84, 12:84] = 110
        base[7:12, 43:54] = 110
        mask = np.zeros(base.shape[:2], bool)
        mask[12:84, 12:84] = True
        patch = np.full_like(base, 240)
        alpha, _ = photoshop.inward_alpha(mask, 23)
        _, weight, _ = photoshop.shadow_blend(base, patch, mask, alpha, 23)
        self.assertEqual(weight[12, 48], 0)
        self.assertEqual(weight[18, 48], 1)
        self.assertFalse(weight[~mask].any())

    def test_intent(self):
        self.assertTrue(unified.wants_light_shadow("右下角黑影", "清理浅色玻璃上的暗斑"))
        self.assertTrue(unified.wants_light_shadow("", "去除白色背景上的阴影，保留座椅接触阴影"))
        self.assertTrue(unified.wants_light_shadow("", "Remove shadows from the white glass"))
        self.assertFalse(unified.wants_light_shadow("白墙", "不要去掉阴影"))
        self.assertFalse(unified.wants_light_shadow("白墙", "修复裂缝，保留原有阴影"))
        self.assertFalse(unified.wants_light_shadow("", "去除蓝布上的阴影"))

    def test_photoshop_reports_only_eligible_regions(self):
        base = np.full((80, 160, 3), 110, np.uint8)
        patch = np.full_like(base, 240)
        patch[:, 80:] = [255, 120, 80]
        mask = np.zeros(base.shape[:2], bool)
        mask[10:70, 10:70] = mask[10:70, 90:150] = True
        with tempfile.TemporaryDirectory() as tmp:
            params = dict(light_shadow=True, feather_width=8, color_match=True)
            files = photoshop._write_work_files(Path(tmp), base, patch, mask, params, photoshop.PROG_ID)
            self.assertEqual(files["effective"]["shadow_regions"], 1)
            with Image.open(files["patch_path"]) as layer:
                rgba = np.asarray(layer)
            self.assertFalse(rgba[~mask, 3].any())
            np.testing.assert_array_equal(rgba[40, 110, :3], patch[40, 110])
            patch[:] = [255, 120, 80]
            files = photoshop._write_work_files(Path(tmp), base, patch, mask, params, photoshop.PROG_ID)
            self.assertEqual(files["effective"]["shadow_regions"], 0)

    def test_glass_meets_frame_without_bleeding(self):
        base = np.full((96, 144, 3), 105, np.uint8)
        base[:, 100:110] = 3
        mask = np.zeros(base.shape[:2], bool)
        mask[10:86, 15:100] = True
        patch = np.full_like(base, 246)
        patch[:, 96:100] = 6
        alpha, _ = photoshop.inward_alpha(mask, 12)
        result, weight, info = photoshop.shadow_blend(base, patch, mask, alpha, 12)
        self.assertTrue(info['applied'])
        self.assertGreater(weight[48, 98], .9)
        self.assertGreater(result[48, 98, 0], 230)
        self.assertEqual(weight[48, 15], 0)
        self.assertLess(weight[48, 20], .25)
        self.assertFalse(weight[~mask].any())
        np.testing.assert_array_equal(result[~mask], patch[~mask])

    def test_colored_patch_is_preserved(self):
        mask = np.ones((64, 64), bool)
        base = np.zeros((*mask.shape, 3), np.uint8)
        patch = np.full_like(base, (255, 170, 120))
        alpha, _ = photoshop.inward_alpha(mask, 8)
        result, weight, info = photoshop.shadow_blend(base, patch, mask, alpha, 8)
        self.assertFalse(info['applied'])
        np.testing.assert_array_equal(result, patch)
        np.testing.assert_array_equal(weight, alpha)

    def test_retry_keeps_shadow_out_of_nearby_matched_edge(self):
        base = np.full((100, 100, 3), 220, np.uint8)
        base[25:75, 25:75] = 75
        mask = np.zeros(base.shape[:2], bool)
        mask[10:90, 10:90] = True
        patch = np.full_like(base, 225)
        alpha, _ = photoshop.inward_alpha(mask, 22)
        result, weight, info = photoshop.shadow_blend(base, patch, mask, alpha, 22, True)
        self.assertTrue(info["applied"])
        self.assertEqual(weight[10, 50], 0)
        self.assertEqual(weight[25, 50], 1)
        self.assertEqual(result[25, 50, 0], 220)
