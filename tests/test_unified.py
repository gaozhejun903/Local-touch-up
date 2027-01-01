"""统一补丁替换流程测试：假 Codex、假 Photoshop 与假 Agent 核验，离线可重复。"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

from app.core import guard, imaging, photoshop, unified
from app.core.bridge import Api
from app.core.providers import ProviderError


def smooth_patch(crop_pil, mask_crop, amplitude=(12, 6, 10)):
    arr = np.asarray(crop_pil.convert("RGB"), dtype=np.float64).copy()
    m = np.asarray(mask_crop, dtype=bool)
    if m.any():
        padded = np.pad(m.astype("uint8"), 1, mode="constant")
        dist = cv2.distanceTransform(padded, cv2.DIST_L2, 5)[1:-1, 1:-1]
        span = max(8.0, float(min(m.shape)))
        bump = np.clip(dist / span, 0.0, 1.0)
        for channel, value in enumerate(amplitude):
            arr[:, :, channel] = np.clip(arr[:, :, channel] + bump * value, 0, 255)
    return Image.fromarray(np.rint(arr).astype(np.uint8), "RGB")


def make_base(width=320, height=240):
    arr = np.full((height, width, 3), 128, dtype=np.uint8)
    xs = np.linspace(-12, 12, width)[None, :]
    ys = np.linspace(-8, 8, height)[:, None]
    arr[:, :, 0] = np.clip(128 + xs + ys * 0.5, 0, 255).astype(np.uint8)
    arr[:, :, 1] = np.clip(128 + ys, 0, 255).astype(np.uint8)
    arr[:, :, 2] = np.clip(128 + xs * 0.4, 0, 255).astype(np.uint8)
    return arr


class FakePatchProvider:
    def __init__(self, fail_calls=(), amplitudes=None):
        self.calls = []
        self.fail_calls = set(fail_calls)
        self.amplitudes = list(amplitudes or [(12, 6, 10), (14, 7, 12)])

    def edit(self, crop_pil, mask_crop_bool, instruction, description=""):
        index = len(self.calls)
        self.calls.append(
            {
                "size": tuple(crop_pil.size),
                "mask_any": bool(np.asarray(mask_crop_bool).any()),
                "instruction": instruction,
                "description": description,
            }
        )
        if index in self.fail_calls:
            raise ProviderError("Codex CLI 响应超时，请检查网络或稍后重试")
        amplitude = self.amplitudes[min(index, len(self.amplitudes) - 1)]
        return smooth_patch(crop_pil, mask_crop_bool, amplitude), "masked_edit"


class FakeFuser:
    timeout = 30

    def __init__(self, bad_rounds=(), fail_on_round=None, leak_outside=False):
        self.calls = []
        self.bad_rounds = set(bad_rounds)
        self.fail_on_round = fail_on_round
        self.leak_outside = leak_outside

    def fuse(self, base, patch, mask, work_dir=None, params=None, timeout=None):
        base_arr = np.asarray(base, dtype=np.uint8)
        patch_arr = np.asarray(patch, dtype=np.uint8)
        m = np.asarray(mask, dtype=bool)
        params = dict(params or {})
        call_no = len(self.calls) + 1
        self.calls.append(
            {
                "round": call_no,
                "params": params,
                "work_dir": str(work_dir),
                "patch_sha": guard.sha(guard.png(Image.fromarray(patch_arr))),
            }
        )
        if self.fail_on_round == call_no:
            raise photoshop.PhotoshopError(
                "未找到本机 Adobe Photoshop，请确认已安装 Photoshop 2023 并注册 COM 接口 Photoshop.Application"
            )
        alpha, applied = photoshop.inward_alpha(m, int(params.get("feather_width", 0) or 0))
        adjusted = patch_arr
        if params.get("color_match"):
            adjusted, _ = photoshop.color_match_patch(base_arr, patch_arr, m)
        blended = np.rint(
            base_arr.astype(np.float64) * (1 - alpha[..., None])
            + adjusted.astype(np.float64) * alpha[..., None]
        ).clip(0, 255).astype(np.uint8)
        if call_no in self.bad_rounds:
            blended[m] = np.array([230, 40, 40], dtype=np.uint8)
        if self.leak_outside:
            blended[0, 0] = np.array([255, 0, 0], dtype=np.uint8)
        folder = Path(work_dir or ".")
        folder.mkdir(parents=True, exist_ok=True)
        out = folder / "photoshop-fused.png"
        fused_path = folder / "fused.png"
        Image.fromarray(blended, "RGB").save(out, "PNG")
        Image.fromarray(blended, "RGB").save(fused_path, "PNG")
        return {
            "ok": True,
            "fused": blended,
            "path": str(fused_path),
            "photoshop_path": str(out),
            "params": {**params, "feather_width": applied},
            "photoshop": {
                "backend": "fake",
                "prog_id": "Photoshop.Application",
                "version": "fake",
                "elapsed_ms": 1,
                "outside_changed_pixels": 0,
                "outside_max_abs_diff": 0,
                "boundary_repaired": False,
                "work_dir": str(folder),
            },
        }


class FakeReviewer:
    def __init__(self, results=None):
        self.results = list(results or [])
        self.calls = []

    def review(self, images, facts):
        self.calls.append({"images": len(images), "facts": facts})
        index = len(self.calls) - 1
        item = self.results[min(index, len(self.results) - 1)] if self.results else {}
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(images, facts)
        return dict(item)


OK = {"requirements_met": True, "smooth": True, "issue_type": "无", "suggestion": "", "needs_regenerate": False}
BAD_FUSION = {
    "requirements_met": True,
    "smooth": False,
    "issue_type": "边缘过渡生硬、颜色不连贯",
    "suggestion": "增大向内羽化并启用颜色匹配",
    "needs_regenerate": False,
}
BAD_CONTENT = {
    "requirements_met": True,
    "smooth": False,
    "issue_type": "补丁内容纹理断裂、结构错位",
    "suggestion": "重新生成补丁内容，延续周边纹理",
    "needs_regenerate": True,
}


class UnifiedFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="lr_unified_")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.base = make_base()
        self.base_path = self.root / "source.png"
        Image.fromarray(self.base, "RGB").save(self.base_path, "PNG", icc_profile=imaging.srgb_icc_bytes())
        self.source_sha = guard.file_sha(self.base_path)
        self.api = Api(str(self.root / "runtime"))
        self.provider = FakePatchProvider()
        self.api.provider_factory = lambda cfg: self.provider
        self.fuser = FakeFuser()
        self.api.photoshop_fuser = self.fuser
        self.reviewer = FakeReviewer([OK])
        self.api.reviewer = self.reviewer
        loaded = self.api.load_image_path(str(self.base_path))
        self.assertTrue(loaded["ok"], loaded.get("error"))
        self.iid = loaded["image"]["id"]
        self.mask = np.zeros(self.base.shape[:2], dtype=bool)
        self.mask[70:150, 110:190] = True
        self.spec = {
            "bbox": [110 / 320, 70 / 240, 190 / 320, 150 / 240],
            "strokes": [],
            "feather": 0.012,
        }
        self.options = {"feather_width": 10}

    def replace(self, options=None):
        return self.api.unified_replace(
            self.iid,
            dict(self.spec),
            "修复右下角色块",
            "Repair only the masked region.",
            self.options if options is None else options,
        )

    def test_normal_pass_records_verification_and_protection(self):
        reply = self.replace()
        self.assertTrue(reply["ok"], reply.get("error"))
        result = reply["result"]
        self.assertEqual(result["mode_used"], "codex_photoshop")
        self.assertEqual(result["image"]["width"], 320)
        verification = result["verification"]
        self.assertTrue(verification["passed"])
        self.assertFalse(verification["needs_manual_review"])
        self.assertFalse(verification["degraded"])
        self.assertEqual(verification["method"], "local+codex_vision")
        self.assertEqual(verification["final_round"], 1)
        self.assertEqual(len(verification["rounds"]), 1)
        rnd = verification["rounds"][0]
        self.assertTrue(rnd["passed"])
        self.assertTrue(rnd["local"]["smooth"])
        self.assertTrue(rnd["ai"]["smooth"])
        self.assertEqual(rnd["ai"]["method"], "codex_vision")
        self.assertEqual(rnd["photoshop"]["params"]["feather_width"], 10)
        self.assertTrue(Path(rnd["patch"]["patch_path"]).is_file())
        self.assertIn("round1-codex-patch.png", rnd["patch"]["patch_path"])
        self.assertTrue(Path(rnd["review_images"]["fused"]).is_file())
        self.assertTrue(Path(rnd["review_images"]["base"]).is_file())
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual(len(self.fuser.calls), 1)
        self.assertEqual(len(self.reviewer.calls), 1)
        # 原图保护门禁：蒙版外零差异、原文件未改、原图层仍保留
        prot = result["protection"]
        self.assertEqual(prot["outside_changed_pixels"], 0)
        self.assertEqual(prot["outside_max_abs_diff"], 0)
        self.assertGreater(prot["inside_changed_pixels"], 0)
        self.assertEqual(guard.file_sha(self.base_path), self.source_sha)
        new_id = result["image"]["id"]
        new_arr = np.asarray(self.api.images[new_id], dtype=np.uint8)
        np.testing.assert_array_equal(new_arr[~self.mask], self.base[~self.mask])
        self.assertFalse(np.array_equal(new_arr[self.mask], self.base[self.mask]))
        layer = self.api.edits[result["edit_id"]]
        self.assertFalse(layer["needs_review"])
        # 导出逐像素验收仍通过
        out = self.root / "out.png"
        exported = self.api.export_image_path(new_id, str(out), "png", 95)
        self.assertTrue(exported["ok"], exported.get("error"))
        self.assertTrue(exported["verification"]["passed"], exported["verification"]["reasons"])
        self.assertEqual(exported["verification"]["outside_changed_pixels"], 0)

    def test_light_shadow_reaches_both_photoshop_rounds(self):
        self.api.reviewer = FakeReviewer([BAD_FUSION, OK])
        reply = self.api.unified_replace(self.iid, self.spec, "黑色阴影", "清理浅色背景上的暗块", {})
        self.assertTrue(reply["ok"], reply.get("error"))
        self.assertEqual([call["params"]["light_shadow"] for call in self.fuser.calls], [True, True])

    def test_seam_retry_generates_new_patch_before_fusion(self):
        self.reviewer = FakeReviewer([BAD_FUSION, OK])
        self.api.reviewer = self.reviewer
        reply = self.replace()
        self.assertTrue(reply["ok"], reply.get("error"))
        verification = reply["result"]["verification"]
        self.assertTrue(verification["passed"])
        self.assertEqual(verification["final_round"], 2)
        self.assertEqual(len(verification["rounds"]), 2)
        first, second = verification["rounds"]
        self.assertFalse(first["passed"])
        self.assertEqual(first["retry_mode"], "regenerate_patch")
        self.assertTrue(second["passed"])
        self.assertEqual(len(self.provider.calls), 2)
        self.assertIn(BAD_FUSION["issue_type"], self.provider.calls[1]["instruction"])
        self.assertEqual(len(self.fuser.calls), 2)
        self.assertNotEqual(self.fuser.calls[0]["patch_sha"], self.fuser.calls[1]["patch_sha"])
        self.assertTrue(first["photoshop"]["params"]["color_match"] is False)
        self.assertFalse(second["photoshop"]["params"]["color_match"])
        self.assertGreater(
            second["photoshop"]["params"]["feather_width"],
            first["photoshop"]["params"]["feather_width"],
        )
        self.assertFalse(second["patch"]["reused"])
        self.assertIsNone(second["patch"]["reused_from_round"])
        self.assertIn("round2-codex-patch.png", second["patch"]["patch_path"])
        self.assertTrue(verification["rounds"][1]["local"]["smooth"])
        self.assertTrue(Path(verification["rounds"][1]["photoshop"]["output"]).is_file())
        self.assertIn("第 2 轮", reply["result"]["note"])
        prot = reply["result"]["protection"]
        self.assertEqual(prot["outside_changed_pixels"], 0)

    def test_content_issue_regenerates_patch_once_then_passes(self):
        self.reviewer = FakeReviewer([BAD_CONTENT, OK])
        self.api.reviewer = self.reviewer
        reply = self.replace({"feather_width": 10, "color_match": True})
        self.assertTrue(reply["ok"], reply.get("error"))
        verification = reply["result"]["verification"]
        self.assertTrue(verification["passed"])
        self.assertEqual(verification["final_round"], 2)
        first, second = verification["rounds"]
        self.assertFalse(first["passed"])
        self.assertEqual(first["retry_mode"], "regenerate_patch")
        self.assertEqual(len(self.provider.calls), 2)
        self.assertIn("二次处理补充要求", self.provider.calls[1]["instruction"])
        self.assertIn("重新生成补丁内容", self.provider.calls[1]["instruction"])
        self.assertFalse(second["patch"]["reused"])
        self.assertIn("round2-codex-patch.png", second["patch"]["patch_path"])
        self.assertNotEqual(first["patch"]["patch_sha256"], second["patch"]["patch_sha256"])
        self.assertEqual(len(self.fuser.calls), 2)
        self.assertTrue(second["photoshop"]["params"]["color_match"])

    def test_local_metric_failure_triggers_second_pass_even_if_agent_says_ok(self):
        self.fuser = FakeFuser(bad_rounds={1})
        self.api.photoshop_fuser = self.fuser
        self.reviewer = FakeReviewer([OK, OK])
        self.api.reviewer = self.reviewer
        reply = self.replace()
        self.assertTrue(reply["ok"], reply.get("error"))
        verification = reply["result"]["verification"]
        self.assertTrue(verification["passed"])
        self.assertEqual(verification["final_round"], 2)
        first, second = verification["rounds"]
        self.assertTrue(first["ai"]["smooth"])
        self.assertFalse(first["local"]["smooth"])
        self.assertFalse(first["passed"])
        self.assertTrue(second["passed"])
        self.assertEqual(len(self.provider.calls), 2)
        self.assertIn(first["local"]["reasons"][0], self.provider.calls[1]["instruction"])

    def test_regeneration_failure_does_not_fuse_old_patch_again(self):
        self.provider.fail_calls.add(1)
        self.api.reviewer = FakeReviewer([BAD_FUSION, OK])
        reply = self.replace()
        self.assertFalse(reply["ok"])
        self.assertEqual(len(self.provider.calls), 2)
        self.assertEqual(len(self.fuser.calls), 1)
        self.assertEqual(len(self.api.reviewer.calls), 1)
        self.assertFalse(self.api.edits)

    def test_second_pass_still_unsmooth_returns_completed_needs_manual_review(self):
        self.fuser = FakeFuser(bad_rounds={1, 2})
        self.api.photoshop_fuser = self.fuser
        reply = self.replace()
        self.assertTrue(reply["ok"], reply.get("error"))
        verification = reply["result"]["verification"]
        self.assertFalse(verification["passed"])
        self.assertTrue(verification["needs_manual_review"])
        self.assertEqual(verification["final_round"], 2)
        self.assertEqual(len(verification["rounds"]), 2)
        self.assertTrue(verification["reasons"])
        self.assertIn("未通过自动核验/需要人工检查", reply["result"]["note"])
        layer = self.api.edits[reply["result"]["edit_id"]]
        self.assertTrue(layer["needs_review"])
        self.assertEqual(reply["result"]["protection"]["outside_changed_pixels"], 0)
        # 仍然交付第二轮输出且原图未被覆盖
        self.assertEqual(guard.file_sha(self.base_path), self.source_sha)

    def test_smooth_but_goal_missed_triggers_regeneration(self):
        miss = dict(OK, requirements_met=False, issue_type="阴影仍在", suggestion="去除右下角残影")
        reviewer = self.api.reviewer = FakeReviewer([miss, OK])
        instruction = "保留窗框" * 100
        reply = self.api.unified_replace(self.iid, self.spec, "去除阴影", instruction)
        self.assertTrue(reply["ok"], reply.get("error"))
        self.assertEqual(len(reviewer.calls), 2)
        self.assertEqual(reviewer.calls[0]["images"], 4)
        self.assertEqual(reviewer.calls[0]["facts"]["instruction"], instruction)
        self.assertIn("去除右下角残影", reviewer.calls[1]["facts"]["previous_feedback"])
        self.assertIn("去除右下角残影", self.provider.calls[1]["instruction"])
        v = reply["result"]["verification"]
        self.assertTrue(v["passed"])
        self.assertFalse(v["rounds"][0]["passed"])
        self.assertTrue(Path(v["rounds"][0]["review_images"]["mask"]).exists())
        self.assertTrue(Path(v["rounds"][0]["review_images"]["overview"]).exists())
        self.assertEqual(guard.sha(self.api.images[reply["result"]["image"]["id"]].tobytes()),
                         v["rounds"][-1]["candidate_sha256"])

    def test_regenerate_existing_layer_reviews_visible_result(self):
        first = self.replace()["result"]
        upper = self.api.unified_replace(
            first["image"]["id"], {"bbox": [.05, .1, .25, .4]}, "另一处", "修复", self.options
        )["result"]
        reviewer = self.api.reviewer = FakeReviewer([BAD_FUSION, OK])
        reply = self.api.regenerate_edit(first["edit_id"], base_image_id=upper["image"]["id"])
        self.assertTrue(reply["ok"], reply.get("error"))
        result = reply["result"]
        self.assertEqual(result["edit_id"], first["edit_id"])
        self.assertEqual(len(reviewer.calls), 2)
        self.assertEqual(len(self.api.edits), 2)
        self.assertEqual(guard.sha(self.api.images[result["image"]["id"]].tobytes()),
                         result["verification"]["rounds"][-1]["candidate_sha256"])

    def test_unreviewed_composite_cannot_be_saved(self):
        original = imaging.composite_edits
        def mismatch(root, edits):
            result = original(root, edits)
            if edits:
                result.putpixel((130, 90), (3, 5, 7))
            return result
        with patch.object(imaging, "composite_edits", side_effect=mismatch):
            reply = self.replace()
        self.assertFalse(reply["ok"])
        self.assertIn("评审候选图不一致", reply["error"])
        self.assertFalse(self.api.edits)

    def test_two_rejections_only_create_a_flagged_candidate(self):
        reviewer = self.api.reviewer = FakeReviewer([BAD_CONTENT, BAD_CONTENT, OK])
        job = self.api.unified_start(self.iid, self.spec, "描述", "修复")
        reply = self.api.unified_run(job["job_id"])
        self.assertTrue(reply["ok"], reply.get("error"))
        v = reply["result"]["verification"]
        self.assertFalse(v["passed"])
        self.assertTrue(v["needs_manual_review"])
        self.assertEqual(v["final_round"], 2)
        self.assertIn("待复核", reply["result"]["label"])
        self.assertFalse(self.api.unified_run(job["job_id"])["ok"])
        self.assertEqual(len(reviewer.calls), 2)
        self.assertEqual(len(self.provider.calls), 2)
        self.assertEqual(len(self.api.edits), 1)

    def test_two_unavailable_reviews_never_pass_locally(self):
        reviewer = self.api.reviewer = FakeReviewer([ProviderError("Codex CLI 响应超时")])
        reply = self.replace()
        self.assertTrue(reply["ok"], reply.get("error"))
        v = reply["result"]["verification"]
        self.assertFalse(v["passed"])
        self.assertTrue(v["degraded"])
        self.assertEqual(v["method"], "local_only_degraded")
        self.assertTrue(v["needs_manual_review"])
        self.assertEqual(len(reviewer.calls), 2)
        self.assertEqual(len(self.fuser.calls), 1)
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual(v["rounds"][0]["retry_mode"], "review_only")
        self.assertIn("超时", v["note"])

    def test_timeout_then_valid_review_reuses_identical_candidate(self):
        self.api.reviewer = FakeReviewer([ProviderError("超时"), OK])
        v = self.replace()["result"]["verification"]
        self.assertTrue(v["passed"])
        self.assertTrue(v["degraded"])
        self.assertEqual(v["method"], "local+codex_vision")
        self.assertEqual(v["rounds"][0]["candidate_sha256"], v["rounds"][1]["candidate_sha256"])
        self.assertEqual(len(self.fuser.calls), 1)

    def test_unavailable_and_bad_local_output_retry_fusion(self):
        self.api.photoshop_fuser = FakeFuser(bad_rounds={1})
        self.api.reviewer = FakeReviewer([ProviderError("超时"), OK])
        v = self.replace()["result"]["verification"]
        self.assertTrue(v["passed"])
        self.assertEqual(v["rounds"][0]["retry_mode"], "regenerate_patch")
        self.assertEqual(len(self.provider.calls), 2)
        self.assertEqual(len(self.api.photoshop_fuser.calls), 2)

    def test_cancel_after_review_does_not_retry_or_commit(self):
        job = self.api.unified_start(self.iid, self.spec, "描述", "修复")
        def cancel(images, facts):
            self.api.unified_cancel(job["job_id"])
            return BAD_CONTENT
        self.api.reviewer = FakeReviewer([cancel])
        self.assertEqual(self.api.unified_run(job["job_id"])["code"], "cancelled")
        self.assertEqual(len(self.api.reviewer.calls), 1)
        self.assertFalse(self.api.edits)

    def test_invalid_agent_json_is_not_silently_passed(self):
        self.fuser = FakeFuser(bad_rounds={1, 2})
        self.api.photoshop_fuser = self.fuser
        self.reviewer = FakeReviewer([{"smooth": "yes", "issue_type": "x"}])
        self.api.reviewer = self.reviewer
        reply = self.replace()
        self.assertTrue(reply["ok"], reply.get("error"))
        verification = reply["result"]["verification"]
        self.assertFalse(verification["passed"])
        self.assertTrue(verification["degraded"])
        self.assertTrue(verification["needs_manual_review"])
        for rnd in verification["rounds"]:
            self.assertFalse(rnd["ai"]["available"])
            self.assertIn("smooth", rnd["ai"]["error"])

    def test_photoshop_failure_returns_chinese_error_without_version(self):
        self.fuser = FakeFuser(fail_on_round=1)
        self.api.photoshop_fuser = self.fuser
        reply = self.replace()
        self.assertFalse(reply["ok"])
        self.assertIn("Photoshop", reply["error"])
        self.assertIn("未找到", reply["error"])
        self.assertEqual(self.api.repair_counter, 0)
        self.assertFalse(self.api.edits)
        self.assertEqual(len(self.api.images), 1)
        self.assertEqual(guard.file_sha(self.base_path), self.source_sha)

    def test_codex_failure_returns_chinese_error_without_photoshop_call(self):
        self.provider = FakePatchProvider(fail_calls={0})
        self.api.provider_factory = lambda cfg: self.provider
        reply = self.replace()
        self.assertFalse(reply["ok"])
        self.assertIn("Codex", reply["error"])
        self.assertIn("超时", reply["error"])
        self.assertEqual(len(self.fuser.calls), 0)
        self.assertEqual(self.api.repair_counter, 0)
        self.assertFalse(self.api.edits)

    def test_boundary_gate_rejects_leaked_photoshop_output(self):
        self.fuser = FakeFuser(leak_outside=True)
        self.api.photoshop_fuser = self.fuser
        reply = self.replace()
        self.assertFalse(reply["ok"])
        self.assertIn("原图保护门禁", reply["error"])
        self.assertEqual(self.api.repair_counter, 0)
        self.assertFalse(self.api.edits)

    def test_job_status_and_stale_revision(self):
        started = self.api.unified_start(
            self.iid, dict(self.spec), "desc", "instr", self.options
        )
        self.assertTrue(started["ok"], started.get("error"))
        job_id = started["job_id"]
        status = self.api.unified_status(job_id)
        self.assertTrue(status["ok"])
        self.assertEqual(status["stage"], "queued")
        # 选区或限制变化后拒绝保存
        self.api.confirm_limit(self.iid, [0.0, 0.0, 0.5, 0.5])
        reply = self.api.unified_run(job_id)
        self.assertFalse(reply["ok"])
        self.assertIn("已变化", reply["error"])
        self.assertFalse(self.api.edits)
        status = self.api.unified_status(job_id)
        self.assertEqual(status["stage"], "failed")

    def test_cancel_before_run_does_not_call_models(self):
        started = self.api.unified_start(
            self.iid, dict(self.spec), "desc", "instr", self.options
        )
        job_id = started["job_id"]
        self.api.unified_cancel(job_id)
        reply = self.api.unified_run(job_id)
        self.assertFalse(reply["ok"])
        self.assertIn("取消", reply["error"])
        self.assertEqual(len(self.provider.calls), 0)
        self.assertEqual(len(self.fuser.calls), 0)
        self.assertFalse(self.api.edits)


class ReviewParsingTests(unittest.TestCase):
    def test_normalize_review_strict_fields(self):
        data = unified.normalize_review(
            {"requirements_met": True, "smooth": False, "issue_type": "边缘色差", "suggestion": "扩大羽化", "needs_regenerate": False}
        )
        self.assertFalse(data["smooth"])
        self.assertEqual(data["issue_type"], "边缘色差")
        for bad in (
            {},
            dict(OK, requirements_met="yes"),
            dict(OK, needs_regenerate=None),
            {k:v for k,v in OK.items() if k!="requirements_met"},
            {"smooth": "true", "issue_type": "x", "suggestion": ""},
            {"smooth": True, "issue_type": "", "suggestion": ""},
            {"smooth": True, "issue_type": "无", "suggestion": 1},
            {"smooth": True, "issue_type": "无", "suggestion": "", "needs_regenerate": "no"},
        ):
            with self.assertRaises(unified.ReviewParseError):
                unified.normalize_review(bad)

    def test_review_prompt_injects_protection_constraints(self):
        from app.core import policy

        prompt = unified.build_review_prompt({"round": 1})
        self.assertIn(policy.ANALYZE_PROMPT_CONSTRAINTS_ZH, prompt)
        self.assertIn("smooth", prompt)
        self.assertIn("needs_regenerate", prompt)


class PhotoshopModuleTests(unittest.TestCase):
    def setUp(self):
        self.w, self.h = 120, 90
        self.base = np.full((self.h, self.w, 3), 120, dtype=np.uint8)
        self.base[:, :, 0] = np.linspace(90, 150, self.w).astype(np.uint8)[None, :]
        self.patch = self.base.copy()
        self.patch[:, :, 1] = 180
        self.mask = np.zeros((self.h, self.w), dtype=bool)
        self.mask[25:65, 35:85] = True

    def _executor(self, transform):
        def exec_fn(work, timeout):
            base_path = work / "base.png"
            out_path = work / "photoshop-fused.png"
            arr = np.asarray(Image.open(base_path).convert("RGB"), dtype=np.uint8).copy()
            arr = transform(arr)
            Image.fromarray(arr, "RGB").save(out_path, "PNG")
            (work / "worker_result.json").write_text(
                json.dumps({"ok": True, "version": "fake", "elapsed_ms": 1}), encoding="utf-8"
            )

        return exec_fn

    def test_fake_executor_fuses_and_enforces_zero_outside_diff(self):
        def transform(arr):
            arr[self.mask] = self.patch[self.mask]
            arr[0, 0] = arr[0, 0] + 1  # 1 个像素的轻微越界
            return arr

        with tempfile.TemporaryDirectory() as td:
            fuser = photoshop.PhotoshopFuser(executor=self._executor(transform))
            reply = fuser.fuse(
                self.base,
                self.patch,
                self.mask,
                work_dir=Path(td) / "work",
                params={"feather_width": 0, "color_match": False},
            )
            self.assertTrue(reply["ok"])
            self.assertTrue(reply["photoshop"]["boundary_repaired"])
            self.assertEqual(reply["photoshop"]["outside_changed_pixels"], 1)
            diff = imaging.diff_report(self.base, reply["fused"], self.mask)
            self.assertTrue(diff["passed"])
            self.assertEqual(diff["outside_changed_pixels"], 0)
            self.assertGreater(diff["inside_changed_pixels"], 0)
            self.assertTrue((Path(td) / "work" / "fused.png").is_file())
            self.assertTrue((Path(td) / "work" / "params.json").is_file())

    def test_large_outside_change_is_rejected(self):
        def transform(arr):
            arr[self.mask] = self.patch[self.mask]
            arr[~self.mask] = np.clip(arr[~self.mask].astype(int) + 40, 0, 255).astype(np.uint8)
            return arr

        with tempfile.TemporaryDirectory() as td:
            fuser = photoshop.PhotoshopFuser(executor=self._executor(transform))
            with self.assertRaises(photoshop.PhotoshopError) as ctx:
                fuser.fuse(
                    self.base,
                    self.patch,
                    self.mask,
                    work_dir=Path(td) / "work",
                    params={"feather_width": 0, "color_match": False},
                )
            self.assertIn("已拒绝", str(ctx.exception))

    def test_invalid_photoshop_export_format_size_and_icc_rejected(self):
        def as_rgba(arr):
            arr[self.mask] = self.patch[self.mask]
            return np.dstack([arr, np.full(arr.shape[:2], 255, np.uint8)])

        with tempfile.TemporaryDirectory() as td:
            fuser = photoshop.PhotoshopFuser(
                executor=lambda work, timeout: Image.fromarray(as_rgba(self.base), "RGBA").save(
                    work / "photoshop-fused.png", "PNG"
                )
            )
            with self.assertRaises(photoshop.PhotoshopError) as ctx:
                fuser.fuse(
                    self.base,
                    self.patch,
                    self.mask,
                    work_dir=Path(td) / "rgba",
                    params={"feather_width": 0},
                )
            self.assertIn("RGB", str(ctx.exception))

        with tempfile.TemporaryDirectory() as td:
            fuser = photoshop.PhotoshopFuser(
                executor=lambda work, timeout: Image.fromarray(self.base[:40], "RGB").save(
                    work / "photoshop-fused.png", "PNG"
                )
            )
            with self.assertRaises(photoshop.PhotoshopError) as ctx:
                fuser.fuse(
                    self.base,
                    self.patch,
                    self.mask,
                    work_dir=Path(td) / "size",
                    params={"feather_width": 0},
                )
            self.assertIn("尺寸", str(ctx.exception))

        with tempfile.TemporaryDirectory() as td:
            fuser = photoshop.PhotoshopFuser(
                executor=lambda work, timeout: Image.fromarray(self.base, "RGB").save(
                    work / "photoshop-fused.png",
                    "PNG",
                    icc_profile=imaging.srgb_icc_bytes() + b"x",
                )
            )
            with self.assertRaises(photoshop.PhotoshopError) as ctx:
                fuser.fuse(
                    self.base,
                    self.patch,
                    self.mask,
                    work_dir=Path(td) / "icc",
                    params={"feather_width": 0},
                )
            self.assertIn("ICC", str(ctx.exception))

    def test_inward_alpha_never_leaks_outside_mask(self):
        alpha, applied = photoshop.inward_alpha(self.mask, 8)
        self.assertEqual(applied, 8)
        self.assertFalse(alpha[~self.mask].any())
        self.assertEqual(float(alpha[self.mask].max()), 1.0)
        # 过细选区自动退回硬蒙版并如实记录为 0
        thin = self.mask.copy()
        thin[3:4, 7:40] = True
        alpha2, applied2 = photoshop.inward_alpha(thin, 8)
        self.assertEqual(applied2, 0)
        self.assertFalse(alpha2[~thin].any())

    def test_status_reports_actionable_chinese_detail(self):
        state = photoshop.status()
        self.assertTrue(state["ok"])
        self.assertIn("available", state)
        self.assertIn("detail", state)

    def test_jsx_restores_display_dialogs_and_ruler_units(self):
        with tempfile.TemporaryDirectory() as td:
            fuser = photoshop.PhotoshopFuser(
                executor=self._executor(lambda arr: arr)
            )
            fuser.fuse(
                self.base,
                self.patch,
                self.mask,
                work_dir=Path(td) / "work",
                params={"feather_width": 0},
            )
            script = (Path(td) / "work" / "fuse.jsx").read_text(encoding="utf-8")
            self.assertIn("oldDialogs = app.displayDialogs", script)
            self.assertIn("app.displayDialogs = DialogModes.NO", script)
            self.assertIn("app.displayDialogs = oldDialogs", script)
            self.assertIn("app.preferences.rulerUnits = oldUnits", script)

    def test_psutil_unavailable_returns_unknown_and_skips_cleanup(self):
        import subprocess
        import sys

        with patch.dict(sys.modules, {"psutil": None}):
            self.assertIsNone(photoshop._photoshop_pids())
        import types

        called = []
        fake_psutil = types.SimpleNamespace(
            process_iter=lambda *args, **kwargs: called.append((args, kwargs))
        )
        with patch.dict(sys.modules, {"psutil": fake_psutil}):
            photoshop._terminate_photoshop(None)
        self.assertFalse(called)
        with tempfile.TemporaryDirectory() as td:
            with (
                patch(
                    "app.core.photoshop.status",
                    return_value={
                        "ok": True,
                        "available": True,
                        "detail": "已检测到本机 Photoshop",
                        "prog_id": "Photoshop.Application",
                    },
                ),
                patch("app.core.photoshop._photoshop_pids", return_value=None),
                patch(
                    "app.core.photoshop.subprocess.run",
                    side_effect=subprocess.TimeoutExpired("photoshop", 1),
                ),
                patch("app.core.photoshop._terminate_photoshop") as cleanup,
            ):
                with self.assertRaises(photoshop.PhotoshopError) as ctx:
                    photoshop.PhotoshopFuser(timeout=1).fuse(
                        self.base,
                        self.patch,
                        self.mask,
                        work_dir=Path(td) / "timeout-unknown",
                        params={"feather_width": 0},
                    )
                cleanup.assert_not_called()
            self.assertIn("超时", str(ctx.exception))
            self.assertEqual(getattr(ctx.exception, "code", None), "timeout")

    def test_unavailable_photoshop_returns_actionable_chinese_error(self):
        with tempfile.TemporaryDirectory() as td:
            with patch(
                "app.core.photoshop.status",
                return_value={
                    "ok": True,
                    "available": False,
                    "detail": "未找到本机 Adobe Photoshop，请确认已安装 Photoshop 2023 并注册 COM 接口 Photoshop.Application",
                },
            ):
                with self.assertRaises(photoshop.PhotoshopError) as ctx:
                    photoshop.PhotoshopFuser().fuse(
                        self.base,
                        self.patch,
                        self.mask,
                        work_dir=Path(td) / "missing",
                        params={"feather_width": 0},
                    )
            self.assertIn("Photoshop", str(ctx.exception))
            self.assertIn("未找到", str(ctx.exception))

    def test_photoshop_timeout_reports_chinese_error_and_cleans_up(self):
        import subprocess

        with tempfile.TemporaryDirectory() as td:
            with (
                patch(
                    "app.core.photoshop.status",
                    return_value={
                        "ok": True,
                        "available": True,
                        "detail": "已检测到本机 Photoshop",
                        "prog_id": "Photoshop.Application",
                    },
                ),
                patch("app.core.photoshop._photoshop_pids", return_value=set()),
                patch(
                    "app.core.photoshop.subprocess.run",
                    side_effect=subprocess.TimeoutExpired("photoshop", 1),
                ),
                patch("app.core.photoshop._terminate_photoshop") as cleanup,
            ):
                with self.assertRaises(photoshop.PhotoshopError) as ctx:
                    photoshop.PhotoshopFuser(timeout=1).fuse(
                        self.base,
                        self.patch,
                        self.mask,
                        work_dir=Path(td) / "timeout",
                        params={"feather_width": 0},
                    )
                cleanup.assert_called_once_with(set())
            self.assertIn("超时", str(ctx.exception))
            self.assertEqual(getattr(ctx.exception, "code", None), "timeout")


if __name__ == "__main__":
    unittest.main()
