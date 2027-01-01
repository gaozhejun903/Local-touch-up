"""可选的真实 Photoshop 集成测试：未安装或不可用时自动跳过，本机自动跑通。

测试只使用临时目录和本地生成的假补丁/模拟 Codex，不联网、不覆盖原始文件；
测试结束关闭本次启动的 Photoshop 进程。
"""

import tempfile
import time
import unittest
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from app.core import guard, imaging, photoshop
from app.core.bridge import Api

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "app" / "web" / "assets" / "sample.jpg"
_STATUS = photoshop.status()
AVAILABLE = bool(_STATUS.get("available"))


def _photoshop_pids():
    try:
        import psutil

        return {
            int(p.pid)
            for p in psutil.process_iter(["name"])
            if (p.info.get("name") or "").lower() == "photoshop.exe"
        }
    except Exception:  # noqa: BLE001
        return set()


def _wait_no_new_photoshop(before, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not (_photoshop_pids() - before):
            return True
        time.sleep(0.3)
    return not (_photoshop_pids() - before)


class SmoothProvider:
    """本地模拟 Codex：只返回蒙版内平滑凸起，不联网。"""

    def __init__(self, amplitude=(6, 3, 5)):
        self.amplitude = amplitude
        self.calls = 0

    def edit(self, crop_pil, mask_crop_bool, instruction, description=""):
        self.calls += 1
        arr = np.asarray(crop_pil.convert("RGB"), dtype=np.float64).copy()
        m = np.asarray(mask_crop_bool, dtype=bool)
        if m.any():
            padded = np.pad(m.astype("uint8"), 1, mode="constant")
            dist = cv2.distanceTransform(padded, cv2.DIST_L2, 5)[1:-1, 1:-1]
            span = max(8.0, float(min(m.shape)))
            bump = np.clip(dist / span, 0.0, 1.0)
            for channel, value in enumerate(self.amplitude):
                arr[:, :, channel] = np.clip(
                    arr[:, :, channel] + bump * value, 0, 255
                )
        return Image.fromarray(np.rint(arr).astype(np.uint8), "RGB"), "masked_edit"


class OkReviewer:
    def __init__(self):
        self.calls = 0

    def review(self, images, facts):
        self.calls += 1
        return {
            "requirements_met": True,
            "smooth": True,
            "issue_type": "无",
            "suggestion": "",
            "needs_regenerate": False,
        }


@unittest.skipUnless(AVAILABLE, f"本机未检测到可用的 Photoshop，跳过真实集成测试：{_STATUS.get('detail')}")
class RealPhotoshopIntegrationTests(unittest.TestCase):
    def test_real_photoshop_fuses_fake_patch_and_cleans_up(self):
        width, height = 200, 150
        base = np.full((height, width, 3), 120, dtype=np.uint8)
        base[:, :, 0] = np.linspace(90, 160, width).astype(np.uint8)[None, :]
        base[:, :, 2] = np.linspace(140, 100, height).astype(np.uint8)[:, None]
        mask = np.zeros((height, width), dtype=bool)
        mask[35:105, 60:150] = True
        dist = cv2.distanceTransform(
            np.pad(mask.astype("uint8"), 1, mode="constant"), cv2.DIST_L2, 5
        )[1:-1, 1:-1]
        patch = base.copy()
        bump = np.clip(dist / 24.0, 0.0, 1.0)
        patch[:, :, 0] = np.clip(base[:, :, 0].astype(np.float64) + bump * 18, 0, 255).astype(np.uint8)
        patch[:, :, 1] = np.clip(base[:, :, 1].astype(np.float64) + bump * 9, 0, 255).astype(np.uint8)
        before = _photoshop_pids()
        with tempfile.TemporaryDirectory(prefix="lr_ps_real_") as td:
            root = Path(td)
            source = root / "source.png"
            Image.fromarray(base, "RGB").save(source, "PNG", icc_profile=imaging.srgb_icc_bytes())
            source_sha = guard.file_sha(source)
            started = time.perf_counter()
            reply = photoshop.PhotoshopFuser(timeout=150).fuse(
                base,
                patch,
                mask,
                work_dir=root / "photoshop",
                params={"feather_width": 8, "color_match": False},
                timeout=150,
            )
            elapsed = time.perf_counter() - started
            self.assertTrue(reply["ok"])
            self.assertGreaterEqual(elapsed, 0.0)
            self.assertEqual(reply["photoshop"]["backend"], "win32com")
            self.assertEqual(reply["photoshop"]["format"], "PNG")
            self.assertEqual(reply["photoshop"]["mode"], "RGB")
            self.assertEqual(reply["photoshop"]["bits"], 8)
            self.assertTrue(Path(reply["path"]).is_file())
            with Image.open(reply["path"]) as im:
                self.assertEqual(im.mode, "RGB")
                self.assertEqual(im.size, (width, height))
                self.assertEqual(im.format, "PNG")
            diff = imaging.diff_report(base, reply["fused"], mask)
            self.assertTrue(diff["passed"], diff)
            self.assertEqual(diff["outside_changed_pixels"], 0)
            self.assertGreater(diff["inside_changed_pixels"], 100)
            np.testing.assert_array_equal(reply["fused"][~mask], base[~mask])
            self.assertEqual(guard.file_sha(source), source_sha)
            if reply["photoshop"].get("started_photoshop"):
                self.assertTrue(
                    _wait_no_new_photoshop(before),
                    "真实 Photoshop 集成测试结束后仍有本次启动的 Photoshop 进程",
                )

    @unittest.skipUnless(SAMPLE.is_file(), "缺少本地样图 app/web/assets/sample.jpg")
    def test_unified_flow_with_real_sample_and_simulated_codex(self):
        before = _photoshop_pids()
        source_sha = guard.file_sha(SAMPLE)
        with tempfile.TemporaryDirectory(prefix="lr_unified_real_") as td:
            root = Path(td)
            api = Api(str(root / "runtime"))
            provider = SmoothProvider(amplitude=(5, 2, 4))
            reviewer = OkReviewer()
            api.provider_factory = lambda cfg: provider
            api.reviewer = reviewer
            api.photoshop_fuser = photoshop.PhotoshopFuser(timeout=150)
            loaded = api.load_image_path(str(SAMPLE))
            self.assertTrue(loaded["ok"], loaded.get("error"))
            iid = loaded["image"]["id"]
            # 左下角平缓区域：真实样图 + 本地模拟 Codex（不联网）
            spec = {
                "bbox": [0.025, 0.8246, 0.075, 0.918],
                "strokes": [],
                "feather": 0.012,
            }
            reply = api.unified_replace(
                iid,
                spec,
                "左下角墙面轻微色块",
                "Repair only the masked region and blend smoothly.",
                {"feather_width": 8},
            )
            self.assertTrue(reply["ok"], reply.get("error"))
            result = reply["result"]
            verification = result["verification"]
            self.assertTrue(verification["passed"], verification)
            self.assertFalse(verification["degraded"])
            self.assertEqual(verification["final_round"], 1)
            self.assertEqual(len(verification["rounds"]), 1)
            rnd = verification["rounds"][0]
            self.assertTrue(rnd["local"]["smooth"], rnd["local"])
            self.assertTrue(rnd["ai"]["smooth"])
            self.assertEqual(rnd["photoshop"]["backend"], "win32com")
            self.assertTrue(Path(rnd["patch"]["patch_path"]).is_file())
            self.assertEqual(provider.calls, 1)
            self.assertEqual(reviewer.calls, 1)
            self.assertEqual(result["protection"]["outside_changed_pixels"], 0)
            self.assertEqual(result["protection"]["outside_max_abs_diff"], 0)
            self.assertGreater(result["protection"]["inside_changed_pixels"], 0)
            new_id = result["image"]["id"]
            new_arr = np.asarray(api.images[new_id], dtype=np.uint8)
            write_mask = api.write_masks[new_id]
            np.testing.assert_array_equal(new_arr[~write_mask], api.raw[iid][~write_mask])
            self.assertEqual(guard.file_sha(SAMPLE), source_sha)
            out = root / "master.png"
            exported = api.export_image_path(result["image"]["id"], str(out), "png", 95)
            self.assertTrue(exported["ok"], exported.get("error"))
            self.assertTrue(exported["verification"]["passed"], exported["verification"]["reasons"])
            if rnd["photoshop"].get("started_photoshop"):
                self.assertTrue(
                    _wait_no_new_photoshop(before),
                    "统一流程真实 Photoshop 测试结束后仍有本次启动的 Photoshop 进程",
                )


if __name__ == "__main__":
    unittest.main()
