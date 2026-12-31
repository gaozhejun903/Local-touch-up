"""Offline tests for the new controls, numerical invariants and file publication."""

import base64
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from app.core import guard, denoise, sampling, imaging
from app.core.bridge import Api


class Features(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.src = self.root / "src.png"
        self.a = np.random.default_rng(12).integers(
            65, 135, (95, 123, 3), dtype=np.uint8
        )
        Image.fromarray(self.a).save(self.src, icc_profile=imaging.srgb_icc_bytes())
        self.api = Api(t.name)
        self.i = self.api.load_image_path(str(self.src))["image"]["id"]
        self.api.provider_factory = Mock(
            side_effect=AssertionError("Unexpected network")
        )

    def test_protection(self):
        spec = dict(
            polygon=[[0, 0], [90, 0], [90, 95], [0, 95]],
            limit=[0, 0.1, 0.65, 0.7],
            protect=dict(bbox=[0.1, 0.1, 0.6, 0.6]),
        )
        mask = imaging.rasterize_mask((123, 95), spec)
        self.assertFalse(mask[:, 80:].any())
        self.assertFalse(mask[10:56, 13:73].any())
        self.assertTrue(mask.any())
        frozen = guard.frozen(mask)
        np.testing.assert_array_equal(imaging.rasterize_mask((123, 95), frozen), mask)
        frozen["mask_sha256"] = "bad"
        with self.assertRaises(ValueError):
            imaging.rasterize_mask((123, 95), frozen)

    def test_direct_patch_and_projects(self):
        patch_file = self.root / "patch.png"
        src = self.a.copy()
        src[:] = [95, 41, 65]
        Image.fromarray(src).save(patch_file, icc_profile=imaging.srgb_icc_bytes())
        chosen = self.api._register_patch(self.i, patch_file)
        m = dict(
            bbox=[0.3, 0.2, 0.7, 0.9],
            patch={"token": chosen["token"]},
            protect=dict(bbox=[0.42, 0.32, 0.55, 0.44]),
        )
        reply = self.api.generate(self.i, "", "", m)
        self.assertTrue(reply["ok"], reply)
        iid = reply["result"]["image"]["id"]
        expected = self.a.copy()
        mask = imaging.rasterize_mask((123, 95), m)
        expected[mask] = src[mask]
        np.testing.assert_array_equal(expected, self.api.raw[iid])
        psd = self.root / "a.psd"
        self.assertTrue(self.api.save_psd(iid, psd)["ok"])
        with Image.open(psd) as im:
            self.assertEqual(im.n_frames, 2)
            np.testing.assert_array_equal(np.asarray(im), expected)
        proj = self.root / "a.lrproj"
        self.assertTrue(self.api.save_project(iid, proj)["ok"])
        other = Api(str(self.root))
        restored = other.open_project(proj)["result"]["image"]["id"]
        np.testing.assert_array_equal(other.raw[restored], expected)
        self.api.provider_factory.assert_not_called()

    def test_no_overwrite_and_gate(self):
        old = guard.file_sha(self.src)
        self.assertFalse(self.api.export_image_path(self.i, str(self.src))["ok"])
        self.assertEqual(old, guard.file_sha(self.src))
        target = self.root / "result.png"
        with patch.object(
            self.api,
            "_save_image",
            side_effect=lambda i, p, f, q: Image.new("RGB", (123, 95)).save(p),
        ):
            self.assertFalse(self.api.export_image_path(self.i, str(target))["ok"])
        self.assertFalse(target.exists())
        r = self.api.export_image_path(self.i, str(target))
        self.assertTrue(r["ok"], r)
        report = json.loads(
            (Path(r["audit"]) / "report.json").read_text(encoding="utf8")
        )
        self.assertEqual(len(report["checklist"]), 30)
        self.assertEqual(report["outside_max_rgb"], [0, 0, 0])
        self.assertEqual(
            guard.file_sha(Path(r["audit"]) / "mask.png"), report["mask_sha256"]
        )
        self.assertEqual(guard.file_sha(target), report["output"]["sha256"])
        mutated = self.root / "mutated.png"
        Image.new("RGB", (123, 95)).save(self.src)
        self.assertFalse(self.api.export_image_path(self.i, str(mutated))["ok"])
        self.assertFalse(mutated.exists())

    def test_16bit(self):
        p = self.root / "16.png"
        Image.fromarray(np.full((12, 12), 50000, np.uint16)).save(p)
        image = self.api.load_image_path(str(p))["image"]
        self.assertNotIn(image["id"], self.api.raw)
        self.assertFalse(self.api.photo_start(image["id"], {})["ok"])
        self.assertTrue(image["warning"])

    def test_smoothed_noise_and_locked_pixels(self):
        y = np.random.default_rng(45).normal(90, 7, (103, 95)).astype(np.float32)
        self.assertLess(denoise.bm3d(y, 7, lambda: None).std(), y.std())
        for w, h in ((123, 95), (7, 9), (1, 1), (43, 92), (98, 17)):
            im = self.api.images[self.i].resize((w, h))
            lock = np.zeros((h, w), bool)
            lock[:, 1::2] = True
            out, stats = denoise.render(
                im, 3, {}, lock, lambda: None, lambda a, b: None, side=48
            )
            self.assertGreater(stats["min_weight"], 0)
            np.testing.assert_array_equal(np.asarray(out)[lock], np.asarray(im)[lock])
            out, _ = denoise.render(
                im,
                3,
                dict(sigma_multiplier=0, chroma_strength=0, sharpen_weight=0),
                lock,
                lambda: None,
                lambda a, b: None,
            )
            self.assertEqual(out.tobytes(), im.tobytes())

    def test_sampling_privacy(self):
        img = Image.new("RGB", (1536, 1100), (240, 150, 60))
        lock = np.zeros((1100, 1536), bool)
        lock[:100, :100] = True
        samples = sampling.choose(img, lock)
        for s in samples:
            x, y, r, b = s["box"]
            self.assertFalse(lock[y:b, x:r].any())
            with Image.open(io.BytesIO(base64.b64decode(s["png"].split(",")[1]))) as im:
                self.assertEqual(im.tobytes(), img.crop(s["box"]).tobytes())
        preview = sampling.material(img, lock, samples)
        with Image.open(io.BytesIO(base64.b64decode(preview.split(",")[1]))) as im:
            self.assertEqual(im.getpixel((45, 45)), (0, 0, 0))

    def test_local_job_and_cancel(self):
        job = self.api.photo_start(self.i, dict(mode="manual", limit=0))
        tid = job["task_id"]
        trial = self.api.photo_trial(tid, True)
        self.assertIn("M", trial["choices"])
        result = self.api.photo_finish(tid, "M", True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(self.api.photo_preferences()["items"]), 1)
        self.assertFalse(self.api.photo_preferences(True)["items"])
        self.api.provider_factory.assert_not_called()
        tid = self.api.photo_start(self.i, dict(mode="smart", limit=0))["task_id"]
        self.api.photo_cancel(tid)
        self.assertFalse(self.api.photo_trial(tid, True)["ok"])
        self.api.provider_factory.assert_not_called()

    def test_batch(self):
        tid = self.api.photo_start(self.i, dict(mode="manual"))["task_id"]
        self.api.photo_trial(tid)
        self.api.jobs[tid].batch = ("M", [self.src, self.root / "missing.jpg"])
        r = self.api.batch_apply(tid)
        self.assertEqual((r["count"], r["done"]), (2, 1))
        self.api.provider_factory.assert_not_called()

    def test_smart_invalid_and_budget(self):
        fake = Mock()
        self.api.provider_factory = lambda cfg: fake
        fake.photo_advice.side_effect = [
            {"params": {"fine_gain": float("nan")}},
            TimeoutError(),
        ]
        job = self.api.photo_start(self.i, dict(mode="smart", limit=2))
        trial = self.api.photo_trial(job["task_id"], True)
        self.assertTrue(trial["ok"], trial)
        self.assertEqual(trial["used"], 2)
        self.assertEqual(fake.photo_advice.call_count, 2)
        fake.edit.assert_not_called()
        for opt in [
            dict(limit=0),
            dict(limit=2, fee_cap=1),
            dict(limit=3, max_images=0),
        ]:
            tid = self.api.photo_start(self.i, dict(mode="smart", **opt))["task_id"]
            self.assertEqual(self.api.photo_trial(tid, True)["used"], 0)
        self.assertEqual(fake.photo_advice.call_count, 2)

    def test_smart_review(self):
        fake = Mock()
        self.api.provider_factory = lambda cfg: fake
        initial = {
            k: v
            for k, v in denoise.DEFAULTS.items()
            if k not in ("restore", "sharpen_weight")
        }
        fake.photo_advice.side_effect = [
            dict(
                schema_version="1.0",
                scene="night",
                decision="test",
                confidence=0.85,
                evidence=[],
                uncertainty=[],
                params=initial,
                regions=[],
            ),
            dict(
                decision="refine",
                best_id="A",
                base_id="B",
                issues=[dict(tile_id="T01", candidate_id="B", issue="halo")],
                delta=dict(fine_gain=-0.12),
                reason="halo",
            ),
            dict(
                decision="keep_original",
                best_id="O",
                base_id="A",
                issues=[],
                delta={},
                reason="保持原片",
            ),
        ]
        tid = self.api.photo_start(
            self.i, dict(mode="smart", limit=3, locked_keys=["chroma_strength"])
        )["task_id"]
        self.assertEqual(self.api.photo_trial(tid, True)["used"], 1)
        r = self.api.photo_review(tid, True)
        self.assertIn("D", r["choices"])
        self.assertIn("D", r["comparison"])
        self.assertNotIn("C", r["comparison"])
        self.assertEqual(self.api.photo_review(tid, True)["best"], "O")
        self.assertTrue(self.api.photo_finish(tid, "O")["keep_original"])
        self.assertEqual(fake.photo_advice.call_count, 3)
        sent = fake.photo_advice.call_args.args[1]
        self.assertEqual({k.split()[0] for k, _ in sent}, set(r["comparison"]))
        fake.edit.assert_not_called()
