"""Named acceptance cases from modify/局部修复智能融合设计与验收规范.md. Offline."""

import io
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np
from PIL import Image

from app.core import adobe, fusion, guard, imaging, placement, policy, providers, seams
from app.core.bridge import Api
from tests.test_check_eg import SOURCE


def canvas():
    base = np.full((400, 400, 3), 145, np.uint8)
    m = np.zeros(base.shape[:2], bool)
    m[50:350, 50:350] = True
    return base, m


class NumericalCases(unittest.TestCase):
    def test_T01_identity(self):
        base, m = canvas()
        variants, report, _ = fusion.compare(
            base, base, m, {"width": 16, "manual": True}
        )
        self.assertIsNone(report["best"])
        for v in variants.values():
            np.testing.assert_array_equal(v["output"], base)
            self.assertTrue(v["review"])
            self.assertIn("目标区没有有效变化", v["reasons"])
        weight = fusion.feather(m, 16)
        self.assertEqual(weight[50, 200], 0)
        self.assertEqual(weight[66, 200], 1)
        self.assertFalse(weight[~m].any())
        self.assertTrue(np.all(np.diff(weight[50:70, 200]) >= 0))

    def test_T02_opposite_color_errors(self):
        glass, m = canvas()
        glass[:] = np.linspace(110, 168, 400).astype("uint8")[:, None, None]
        src = glass.copy()
        src[:, :200] += 16
        src[:, 200:] -= 16
        base = glass.copy()
        base[160:240, 120:280] -= 35
        old = np.asarray(
            imaging.blend_back(
                Image.fromarray(base), Image.fromarray(src), (0, 0, 400, 400), m, 6
            )
        )
        choices, report, _ = fusion.compare(base, src, m, {"width": 6, "align": False})
        current = choices["B"]["output"]

        def error(a, x):
            return float(
                seams.delta_e00(
                    fusion.lab(a)[80:320, x], fusion.lab(glass)[80:320, x]
                ).mean()
            )

        for x in [slice(50, 62), slice(338, 350)]:
            self.assertLess(error(current, x), error(old, x))
        self.assertLessEqual(
            error(current, slice(120, 280)), error(old, slice(120, 280))
        )
        self.assertLessEqual(len(report["retries"]), 2)
        self.assertAlmostEqual(
            float(seams.delta_e00([50, 2.6772, -79.7751], [50, 0, -82.7485])),
            2.0425,
            places=4,
        )

    def test_T03_locks_and_independent_manual_fields(self):
        base, m = canvas()
        lock = np.zeros_like(m)
        lock[:, 198:202] = True
        lock[288:335, 270:315] = True
        base[lock] = 11
        m &= ~lock
        src = np.full_like(base, 158)
        right = []
        for light in (-12, 12):
            choices, _, _ = fusion.compare(
                base,
                src,
                m,
                {
                    "mode": "distance",
                    "manual": True,
                    "left": {"light": light, "width": 10, "entry": 4},
                    "right": {"light": -3, "width": 0},
                },
                excluded=lock,
            )
            out = choices["M"]["output"]
            np.testing.assert_array_equal(out[~m], base[~m])
            right.append(out[:, 202:])
            self.assertEqual(out[125, 50, 0], 145)
            self.assertNotEqual(out[125, 349, 0], 145)
        np.testing.assert_array_equal(*right)

    def test_T04_empty_holes_slivers_border_and_full(self):
        base, m = canvas()
        src = base + 15
        m[60:270, 110:117] = False
        m[0:1, :125] = True
        m[301:312, 373:] = True
        with self.assertRaisesRegex(ValueError, "过细"):
            fusion.feather(m, 4)
        out, r, _ = fusion.compare(base, src, m, {"width": 0})
        for item in out.values():
            np.testing.assert_array_equal(item["output"][~m], base[~m])
            json.dumps(item["costs"], allow_nan=False)
        out, r, _ = fusion.compare(base, src, np.ones_like(m), {"mode": "smart"})
        self.assertIsNone(r["best"])
        self.assertIsNone(out["A"]["score"])
        self.assertTrue(r["warnings"])
        with self.assertRaisesRegex(ValueError, "为空"):
            fusion.compare(base, src, np.zeros_like(m), {})

    def test_T05_registration_and_repeated_panes(self):
        base, m = canvas()
        base[:] = np.random.default_rng(16).integers(
            15, 220, base.shape, dtype=np.uint8
        )
        a = cv2.getRotationMatrix2D((200, 200), 0.25, 1)
        a[0, 2] += 2
        src = cv2.warpAffine(base, a, (400, 400))
        _, _, r = fusion.register(base, src, ~m)
        self.assertTrue(r["applied"], r)
        self.assertLess(r["after"], r["before"] * 0.8)
        y, x = np.indices(m.shape)
        base[:] = np.where((x % 24 < 4) | (y % 24 < 4), 40, 159)[:, :, None]
        src = np.roll(base, 2, axis=1)
        out, _, r = fusion.register(base, src, ~m)
        self.assertFalse(r["applied"], r)
        self.assertIn("重复", r["reason"])
        np.testing.assert_array_equal(out, src)

    def test_T06_grain_highlights_blur_edges(self):
        base, m = canvas()
        rng = np.random.default_rng(7)
        base[:] = rng.normal(145, 3, m.shape).astype("uint8")[:, :, None]
        src = np.full_like(base, 145)
        src[90:143, 90:136] = 250
        src[210:261, 75:250] = 4
        opts = {"grainMatch": True, "sharpMatch": True}
        out, ratio = fusion.texture(base, src, ~m, m.astype(np.float32), opts, (41, 73))
        self.assertTrue(0.8 <= ratio <= 1.25, ratio)
        np.testing.assert_array_equal(out[90:143, 90:136], src[90:143, 90:136])
        np.testing.assert_array_equal(out[210:261, 75:250], src[210:261, 75:250])
        np.testing.assert_array_equal(out[~m], base[~m])
        base[:, ::16] = 98
        blur = cv2.GaussianBlur(base, (0, 0), 1.6)
        sharp = cv2.addWeighted(base, 1.35, blur, -0.35, 0)
        for frame in (sharp, blur):
            adj, _ = fusion.texture(base, frame, ~m, m.astype(np.float32), opts, (0, 0))
            self.assertLessEqual(np.abs(adj[m].astype(float) - frame[m]).max(), 6)
            self.assertFalse(
                any(
                    t["double"]
                    for t in seams._structure(
                        seams._lines(seams._edges(frame), m, ~m), adj
                    )
                    or []
                )
            )
        clean = np.repeat(
            np.tile(np.arange(400) / 5 + 105, (400, 1))[:, :, None], 3, axis=2
        ).astype(np.uint8)
        np.testing.assert_array_equal(
            fusion.texture(clean, clean, ~m, m.astype(float), opts, (0, 0))[0], clean
        )

    def test_T07_tile_order_and_determinism(self):
        n = 1280
        m = np.zeros((n, n), bool)
        m[125:-125, 120:-120] = True
        base = Image.new("RGB", (n, n), (155, 155, 155))
        tiles = imaging.plan_edit_tiles(n, m)
        self.assertEqual(len(tiles), 4)
        results = {
            t["index"]: Image.new("RGB", (256, 256), (130 + 6 * t["index"], 132, 164))
            for t in tiles
        }

        def compose(order):
            return np.asarray(imaging.compose_generated_crop(base, m, order, results))

        ref = compose(tiles)
        np.testing.assert_array_equal(ref, compose(tiles[::-1]))
        np.testing.assert_array_equal(ref, compose(tiles))
        for axis in (0, 1):
            diff = np.abs(np.diff(ref.astype(int), axis=axis))
            self.assertLessEqual(
                np.take(diff, n // 2 - 1, axis=axis)[150:-150].max(), 2
            )
        np.testing.assert_array_equal(ref[~m], np.array(base)[~m])

    def test_T08_short_seam_double_and_natural_lines(self):
        base, m = canvas()
        src = base.copy()
        src[154:169, 50:54] = 198
        out, _r, _ = fusion.compare(base, src, m, {"mode": "distance", "width": 0})
        v = out["A"]
        _, x, y = v["worst"][0]
        self.assertTrue(154 <= y < 169 and x == 50, (x, y))
        self.assertGreater(v["sides"]["left"], 5)
        self.assertGreater(v["costs"]["gradient"], 1)
        self.assertFalse(np.array_equal(v["heat"][y, x], src[y, x]))
        base[:, 197:201] = 10
        double = base.copy()
        double[50:350, 204:206] = 10
        shift = base.copy()
        shift[50:350] = np.roll(shift[50:350], 3, axis=1)
        for image, expected in [(base, "same"), (double, "double"), (shift, "shift")]:
            choices, report, _ = fusion.compare(
                base, image, m, {"mode": "distance", "width": 0, "align": False}
            )
            tracks = choices["A"]["structure"]
            self.assertTrue(tracks)
            self.assertIsNone(report["best"])
            if expected == "same":
                self.assertFalse(any(t["double"] or t["lost"] for t in tracks))
                self.assertEqual(choices["A"]["costs"]["color"], 0)
            elif expected == "double":
                self.assertTrue(any(t["double"] for t in tracks))
            else:
                self.assertTrue(any((t["offset"] or 0) > 1 for t in tracks))


class WorkflowCases(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.base = np.full((120, 160, 3), 115, np.uint8)
        self.m = np.zeros(self.base.shape[:2], bool)
        self.m[24:86, 36:113] = True
        self.api = Api(self.root)
        self.api.provider_factory = Mock(
            side_effect=AssertionError("unexpected provider")
        )
        self.icc = imaging.srgb_icc_bytes()
        self.iid = self.open_source("base.png", self.icc)
        self.spec = self.local(self.iid, self.base + 41, self.m, self.icc)

    def tearDown(self):
        self.api.provider_factory.assert_not_called()

    def save(self, name, pixels, icc):
        path = self.root / name
        Image.fromarray(pixels).save(path, icc_profile=icc)
        return path

    def open_source(self, name, icc):
        path = self.save(name, self.base, icc)
        return self.api.load_image_path(str(path))["image"]["id"]

    def local(self, iid, pixels, mask, icc):
        file = self.save("patch.png", pixels, icc)
        token = self.api._register_patch(iid, file)["token"]
        return dict(
            guard.frozen(mask),
            patch={"token": token, "direct": True, "assume_srgb": not bool(icc)},
        )

    def result(self, reply):
        self.assertTrue(reply["ok"], reply.get("error"))
        return reply["result"]["image"]["id"]

    def start(self, iid=None, eid=None):
        task = self.api.fusion_start(iid or self.iid, self.spec, "", "", {}, eid)
        self.assertTrue(task["ok"], task.get("error"))
        return task["task_id"]

    def preview(self, key, width):
        reply = self.api.fusion_preview(key, {"mode": "distance", "width": width})
        self.assertTrue(reply["ok"], reply.get("error"))
        return reply["revision"]

    def test_T09_stale_reblend_cancel_and_switch(self):
        uid = self.start()
        stale = self.preview(uid, 2)
        fresh = self.preview(uid, 6)
        self.assertNotEqual(stale, fresh)
        self.assertFalse(self.api.fusion_apply(uid, "A", stale)["ok"])
        self.assertFalse(self.api.edits)
        first = self.result(self.api.fusion_apply(uid, "A", fresh))
        frozen = self.api.raw[first].copy()
        eid = next(iter(self.api.edits))
        uid = self.start(first, eid)
        updated = self.result(self.api.fusion_apply(uid, "A", self.preview(uid, 6)))
        np.testing.assert_array_equal(self.api.raw[updated], frozen)
        np.testing.assert_array_equal(self.api.raw[first], frozen)
        # The desktop uses immutable version IDs for undo and redo.
        np.testing.assert_array_equal(self.api.raw[self.iid], self.base)
        uid = self.start()
        ticket = self.preview(uid, 0)
        self.api.fusion_cancel(uid)
        self.assertFalse(self.api.fusion_apply(uid, "A", ticket)["ok"])
        uid = self.start()
        ticket = self.preview(uid, 0)
        self.open_source("second.png", self.icc)
        self.assertFalse(self.api.fusion_apply(uid, "A", ticket)["ok"])
        self.assertFalse(self.api.fusions)

    def test_cached_manual_sample_matches_approved_output(self):
        uid = self.start()
        ticket = self.preview(uid, 4)
        opts = {
            "mode": "distance",
            "manual": True,
            "left": {"entry": 20, "light": -5},
            "right": {"a": 2},
        }
        with patch(
            "app.core.fusion.register",
            side_effect=AssertionError("repeated registration"),
        ):
            sample = self.api.fusion_sample(uid, ticket, opts)
            self.assertTrue(sample["ok"], sample.get("error"))
            self.assertFalse(self.api.edits)
            full = self.api.fusion_preview(uid, opts)
            self.assertTrue(full["report"]["registration_cached"])
            self.assertEqual(
                sample["preview"], self.api.fusion_view(uid, "M", "output")["preview"]
            )
            self.assertFalse(self.api.fusion_sample(uid, ticket, opts)["ok"])
        self.assertFalse(
            self.api.fusion_preview(uid, {**opts, "align": False})["report"][
                "registration_cached"
            ]
        )

    def test_T10_project_legacy_missing_and_corrupt(self):
        current = self.result(self.api.generate(self.iid, "", "", self.spec))
        original = self.root / "project.lrproj"
        self.assertTrue(self.api.save_project(current, original, True)["ok"])
        for tag in ("intact", "without", "legacy", "broken"):
            path = self.root / (tag + ".lrproj")
            if tag == "legacy":
                self.assertTrue(self.api.save_project(current, path, False)["ok"])
            else:
                with (
                    zipfile.ZipFile(original) as src,
                    zipfile.ZipFile(path, "w") as dest,
                ):
                    for name in src.namelist():
                        data = src.read(name)
                        if name.startswith("sources/"):
                            if tag == "without":
                                continue
                            if tag == "broken":
                                data = b"broken"
                        dest.writestr(name, data)
            api = Api(self.root)
            opened = api.open_project(path)
            if tag == "broken":
                self.assertFalse(opened["ok"])
                self.assertIn("校验", opened["error"])
            else:
                iid = self.result(opened)
                np.testing.assert_array_equal(api.raw[iid], self.api.raw[current])
                job = api.fusion_start(iid, {}, "", "", {}, next(iter(api.edits)))
                self.assertEqual(job["ok"], tag == "intact")

    def test_T11_color_spaces_and_receipts(self):
        profiles = {"srgb": self.icc, "untagged": None}
        if SOURCE.is_file():
            with Image.open(SOURCE) as source:
                profiles["p3"] = source.info["icc_profile"]
        for tag, profile in profiles.items():
            name = tag + ".png"
            iid = self.open_source(name, profile)
            before = guard.file_sha(self.root / name)
            current = self.result(
                self.api.generate(
                    iid, "", "", self.local(iid, self.base + 36, self.m, profile)
                )
            )
            for fmt in ("png", "tiff", "jpeg", "webp"):
                dest = self.root / (tag + "-output." + fmt)
                reply = self.api.export_image_path(current, str(dest), fmt)
                self.assertTrue(reply["ok"], reply.get("error"))
                receipt = reply["verification"]
                master = fmt in ("png", "tiff")
                self.assertEqual(receipt["lossless_master"], master)
                self.assertEqual(receipt["passed"], master, receipt["reasons"])
                if master:
                    self.assertEqual(receipt["outside_changed_pixels"], 0)
                    self.assertEqual(receipt["outside_max_rgb"], [0, 0, 0])
                    with Image.open(reply["path"]) as image:
                        np.testing.assert_array_equal(
                            np.array(image), self.api.raw[current]
                        )
                        if profile:
                            self.assertEqual(image.info["icc_profile"], profile)
                        else:
                            self.assertIsNone(receipt["icc_identical"])
                            self.assertTrue(
                                any("未标记" in s for s in receipt["notes"])
                            )
                else:
                    self.assertTrue(receipt["reasons"])
            self.assertEqual(before, guard.file_sha(self.root / name))

    def test_T12_native_overlap_and_authorization(self):
        first = self.result(self.api.generate(self.iid, "", "", self.spec))
        expected = self.base.copy()
        expected[self.m] += 41
        np.testing.assert_array_equal(self.api.raw[first], expected)
        m = np.zeros_like(self.m)
        m[60:115, 90:143] = True
        top = self.local(first, self.base - 36, m, self.icc)
        second = self.result(self.api.generate(first, "", "", top))
        np.testing.assert_array_equal(self.api.raw[second][m], (self.base - 36)[m])
        np.testing.assert_array_equal(self.api.write_masks[second], m | self.m)
        hidden = self.result(
            self.api.set_edit_enabled(list(self.api.edits)[-1], False, second)
        )
        np.testing.assert_array_equal(self.api.write_masks[hidden], self.m)
        np.testing.assert_array_equal(self.api.raw[hidden], expected)

    def test_T13_offline_memory_failure_cancel(self):
        with patch(
            "app.core.providers.adobe_patch", side_effect=adobe.AdobeError("离线")
        ):
            job = self.api.adobe_prepare(self.iid, self.spec, "repair")
            self.assertFalse(self.api.adobe_run(job["job_id"])["ok"])
            self.assertFalse(self.api.edits)
        uid = self.start()
        with patch("psutil.virtual_memory", return_value=Mock(available=1)):
            result = self.api.fusion_preview(uid, {})
            self.assertFalse(result["ok"])
            self.assertIn("内存", result["error"])
        self.assertFalse(self.api.edits)
        self.preview(uid, 3)
        self.api.fusion_cancel(uid)
        self.assertFalse(self.api.edits)
        np.testing.assert_array_equal(self.api.raw[self.iid], self.base)
        self.assertFalse(self.api._adobe_jobs)

    def test_cancel_during_cloud_call_and_untagged_consent(self):
        def receive(image, mask, instruction, event, progress):
            self.api.adobe_stop(job["job_id"])
            return guard.png(Image.fromarray(self.base + 25)), "id"

        with patch("app.core.providers.adobe_patch", side_effect=receive):
            job = self.api.adobe_prepare(self.iid, self.spec, "repair")
            self.assertFalse(self.api.adobe_run(job["job_id"])["ok"])
            self.assertFalse(list(self.root.rglob("adobe-return.png")))
        with patch(
            "app.core.providers.adobe_patch",
            return_value=(guard.png(Image.fromarray(self.base + 25)), "id"),
        ):
            job = self.api.adobe_prepare(self.iid, self.spec, "repair")
            reply = self.api.adobe_run(job["job_id"])
            self.assertTrue(reply["ok"], reply.get("error"))
            spec = dict(self.spec, patch={"token": reply["token"], "photoshop": True})
            again = self.api.adobe_prepare(self.iid, self.spec, "repair")
            self.assertEqual(again["previous"]["token"], reply["token"])
            self.api.adobe_stop(again["job_id"])
            changed = self.api.adobe_prepare(self.iid, self.spec, "different")
            self.assertIsNone(changed["previous"])
            self.api.adobe_stop(changed["job_id"])
            self.assertFalse(self.api.fusion_start(self.iid, spec, "", "", {})["ok"])
            spec["patch"]["assume_srgb"] = True
            self.assertTrue(self.api.fusion_start(self.iid, spec, "", "", {})["ok"])
            self.assertFalse(self.api.edits)


class ConnectorCases(unittest.TestCase):
    def test_grid_exact_small_cloud_clipped_and_unrelated(self):
        base, m = canvas()
        raw = np.random.default_rng(28).integers(5, 245, base.shape, dtype=np.uint8)
        img = Image.fromarray(raw)
        self.assertIs(placement.place(img, img, m)[0], img)
        for y in (0, 1, 2):
            short = img.crop((0, y, 400, y + 398))
            result, info = placement.place(img, short, m)
            self.assertEqual(info["offset"], [0, y])
            np.testing.assert_array_equal(np.array(result), raw)
        with self.assertRaises(ValueError):
            placement.place(img, short, np.ones_like(m))
        with self.assertRaises(ValueError):
            placement.place(img, img.resize((600, 601)), m)
        with self.assertRaises(ValueError):
            placement.place(img, img.resize((600, 660)), m, cloud=True)
        with self.assertRaises(ValueError):
            placement.place(img, Image.new("RGB", (600, 600)), m, cloud=True)
        uniform = Image.fromarray(base)
        _, info = placement.place(uniform, uniform.resize((600, 598)), m, cloud=True)
        self.assertTrue(info["scaled"])

    def test_upload_bounds_init_prompt_and_metadata(self):
        base, m = canvas()
        rgb = Image.fromarray(base)
        rgb.info["exif"] = b"private"
        with (
            patch("app.core.adobe.Connector") as conn,
            patch("app.core.providers.cli_path", return_value="codex"),
        ):
            client = conn.return_value.__enter__.return_value
            client.edit.return_value = (b"result", "id")
            self.assertEqual(providers.adobe_patch(rgb, m, "repair"), (b"result", "id"))
            data, prompt = client.edit.call_args.args
            self.assertIn(policy.EDIT_PROMPT_CONSTRAINTS_EN, prompt)
            self.assertIn("(50, 50, 350, 350)", prompt)
            with Image.open(io.BytesIO(data)) as image:
                self.assertNotIn("exif", image.info)
                self.assertEqual(image.info["icc_profile"], imaging.srgb_icc_bytes())
                np.testing.assert_array_equal(np.asarray(image), base)

    def test_transfer_poll_no_regeneration(self):
        client = adobe.Connector("codex")
        client.tools = set()
        url = "https://example.adobe.com/image"
        doc = {"repo:blocksize": 3, "_links": {adobe.BLOCK: [{"href": url}] * 2}}
        client.call = Mock(
            side_effect=[
                {"transfer_document": doc, "filename": "name"},
                {"assets": [{"presignedAssetUrl": url}]},
                {
                    "results": [
                        {"status": "working", "taskId": "running", "pollInterval": 1}
                    ]
                },
                {"results": [{"success": True, "outputUrl": url, "requestId": "id"}]},
            ]
        )
        with patch(
            "app.core.adobe.transfer", side_effect=[None, None, b"output"]
        ) as transfer:
            self.assertEqual(client.edit(b"abcde", "test"), (b"output", "id"))
            self.assertEqual(
                [call.args for call in transfer.call_args_list],
                [(url, b"abc"), (url, b"de"), (url,)],
            )
        self.assertEqual(
            [call.args[0] for call in client.call.call_args_list],
            [
                "asset_initialize_file_upload",
                "asset_finalize_file_upload",
                "image_instruct_edit",
                "image_get_task_status",
            ],
        )
        client.cancel.set()
        with self.assertRaises(adobe.AdobeError):
            client.check()
        with self.assertRaises(adobe.AdobeError):
            adobe.checked_url("http://example.adobe.com")
        with self.assertRaises(adobe.AdobeError):
            adobe.checked_url("https://example.invalid/")

    def test_single_surface_extension_and_locked_holes(self):
        base, m = canvas()
        src = base.copy()
        src[m] = [186, 119, 81]
        src[270:350, 50:350] = [30, 60, 97]
        src[75:270, 120:122] = [161, 101, 62]
        variants, report, _ = fusion.compare(
            base,
            src,
            m,
            {"manual": True, "surface": True, "mode": "distance", "width": 0},
        )
        self.assertGreater(report["surface_pixels"], 0)
        self.assertIsNone(report["best"])
        out = variants["F"]["output"]
        self.assertTrue(variants["F"]["review"])
        np.testing.assert_array_equal(out[~m], base[~m])
        self.assertGreater(int(out[310, 86, 0]), 165)
        self.assertLess(int(out[310, 120, 0]), int(out[310, 119, 0]))
        m[145:170, 250:270] = False
        self.assertIsNone(fusion.surface_fill(src, m))
        self.assertIsNone(fusion.surface_fill(base, canvas()[1]))

    def test_superseded_preview_in_flight(self):
        # A late result must not overwrite the newer options stored on the task.
        with tempfile.TemporaryDirectory() as tmp:
            api = Api(tmp)
            base, mask = canvas()
            path = Path(tmp) / "src.png"
            Image.fromarray(base).save(path)
            iid = api.load_image_path(str(path))["image"]["id"]
            Image.fromarray(base + 20).save(Path(tmp) / "patch.png")
            token = api._register_patch(iid, Path(tmp) / "patch.png")["token"]
            spec = dict(guard.frozen(mask), patch={"token": token, "assume_srgb": True})
            uid = api.fusion_start(iid, spec, "", "", {})["task_id"]
            waiting, release = threading.Event(), threading.Event()
            compare = fusion.compare

            def pause(*args):
                if args[3]["width"] == 2:
                    waiting.set()
                    release.wait(timeout=8)
                return compare(*args)

            old = []
            with patch("app.core.fusion.compare", side_effect=pause):
                thread = threading.Thread(
                    target=lambda: old.append(
                        api.fusion_preview(uid, {"mode": "distance", "width": 2})
                    )
                )
                thread.start()
                self.assertTrue(waiting.wait(5))
                latest = api.fusion_preview(uid, {"mode": "distance", "width": 7})
                release.set()
                thread.join(10)
            self.assertTrue(latest["ok"])
            self.assertFalse(old[0]["ok"])
            self.assertEqual(api.fusions[uid]["report"]["width"], 7)
            self.assertTrue(api.fusion_apply(uid, "A", latest["revision"])["ok"])
