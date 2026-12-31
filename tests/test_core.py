"""后端核心单元测试：config / imaging / providers / bridge。

隔离说明：所有用例通过环境变量 LOCALRETOUCH_HOME 指向临时目录，不触碰真实配置目录。
RelayProvider 的联网逻辑通过注入 FakeSession 单测，不发起任何真实网络请求。
"""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np
from PIL import Image

from app.core import config as config_mod
from app.core import imaging
from app.core import providers as providers_mod
from app.core.bridge import Api
from app.core.providers import DemoProvider, ProviderError, RelayProvider, get_provider


# ---------------------------------------------------------------------------
# 测试辅助
# ---------------------------------------------------------------------------

def make_synthetic_image(width: int = 320, height: int = 240, seed: int = 7) -> Image.Image:
    """生成一张 320x240 的合成测试图（渐变 + 噪声 + 彩色色块）。"""
    rng = np.random.default_rng(seed)
    xs = np.linspace(0, 1, width, dtype=np.float64)[None, :]
    ys = np.linspace(0, 1, height, dtype=np.float64)[:, None]
    r = 40 + 120 * xs + 30 * ys
    g = 60 + 80 * ys + 20 * xs
    b = 90 + 60 * (1 - xs) + 40 * ys
    arr = np.stack([r, g, b], axis=-1)
    arr = arr + rng.normal(0, 12, size=arr.shape)
    # 中间一块明显的溢出颜色
    arr[height // 2 - 20:height // 2 + 20, width // 2 - 25:width // 2 + 25] = [220, 40, 190]
    arr = np.clip(arr, 0, 255).astype(np.uint8)
    return Image.fromarray(arr, mode="RGB")


def to_data_url(img: Image.Image, fmt: str = "PNG") -> str:
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return f"data:image/{fmt.lower()};base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class FakeResponse:
    """模拟 requests.Response 的最小对象。"""

    def __init__(self, status_code: int = 200, json_data=None, text: str = "", content: bytes = b""):
        self.status_code = status_code
        self._json = json_data
        self.text = text if text else (json.dumps(json_data, ensure_ascii=False) if json_data is not None else "")
        self.content = content

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


class FakeSession:
    """按顺序返回预设响应的假 session，并记录每次调用。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[tuple[str, str, dict]] = []
        self.trust_env = False

    def _next(self, method: str, url: str, kw: dict):
        self.calls.append((method, url, kw))
        if not self.responses:
            raise AssertionError("FakeSession 没有更多预设响应")
        return self.responses.pop(0)

    def post(self, url, **kw):
        return self._next("POST", url, kw)

    def get(self, url, **kw):
        return self._next("GET", url, kw)


def chat_json_response(content: str) -> FakeResponse:
    return FakeResponse(200, {"choices": [{"message": {"content": content}}]})


def make_edit_png_bytes(size: int = 64) -> bytes:
    arr = np.zeros((size, size, 3), dtype=np.uint8)
    arr[..., 0] = 180
    arr[..., 1] = 90
    arr[..., 2] = 60
    buf = io.BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


class TempHomeCase(unittest.TestCase):
    """把 LOCALRETOUCH_HOME 指向临时目录的测试基类。"""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="localretouch_test_")
        self._old_home = os.environ.get("LOCALRETOUCH_HOME")
        os.environ["LOCALRETOUCH_HOME"] = self.tmp

    def tearDown(self) -> None:
        if self._old_home is None:
            os.environ.pop("LOCALRETOUCH_HOME", None)
        else:
            os.environ["LOCALRETOUCH_HOME"] = self._old_home
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------

class ConfigTests(TempHomeCase):

    def test_config_dir_uses_env(self):
        self.assertEqual(str(config_mod.get_config_dir()), self.tmp)

    def test_roundtrip_and_safe_view(self):
        safe = config_mod.save_config({
            "base_url": "https://relay.example.com/v1/",
            "api_key": "sk-secret-123",
            "chat_model": "gpt-4o-mini",
            "image_model": "gpt-image-1",
            "mode": "live",
        })
        self.assertIn("has_key", safe)
        self.assertTrue(safe["has_key"])
        self.assertEqual(safe["base_url"], "https://relay.example.com/v1")
        self.assertNotIn("api_key", safe)
        self.assertEqual(set(safe.keys()), {"base_url", "chat_model", "image_model", "has_key", "key_source", "env_key"})
        self.assertEqual(safe["key_source"], "config")

        full = config_mod.load_config()
        self.assertEqual(full["api_key"], "sk-secret-123")
        self.assertEqual(full["chat_model"], "gpt-4o-mini")

        # 落盘文件可读且为 UTF-8 JSON
        path = config_mod.config_path()
        self.assertTrue(os.path.isfile(path))
        with open(path, "r", encoding="utf-8") as fh:
            disk = json.load(fh)
        self.assertEqual(disk["api_key"], "sk-secret-123")

    def test_empty_key_keeps_existing(self):
        config_mod.save_config({"api_key": "sk-keep-me"})
        config_mod.save_config({"api_key": ""})
        self.assertEqual(config_mod.load_config()["api_key"], "sk-keep-me")
        config_mod.save_config({"api_key": None, "chat_model": "gpt-4o"})
        self.assertEqual(config_mod.load_config()["api_key"], "sk-keep-me")

    def test_defaults_and_corrupt_file(self):
        cfg = config_mod.load_config()
        self.assertEqual(cfg["base_url"], "https://api.openai.com/v1")
        self.assertNotIn("mode", cfg)
        self.assertEqual(cfg["api_key"], "")
        with open(config_mod.config_path(), "w", encoding="utf-8") as fh:
            fh.write("{坏掉的 json")
        cfg2 = config_mod.load_config()
        self.assertEqual(cfg2["chat_model"], "gpt-4o")

    def test_safe_config_never_contains_key(self):
        cfg = {"base_url": "https://x/v1", "api_key": "sk-abc", "chat_model": "m",
               "image_model": "i", "mode": "live"}
        safe = config_mod.safe_config(cfg)
        self.assertNotIn("api_key", safe)
        self.assertNotIn("sk-abc", json.dumps(safe, ensure_ascii=False))

    def test_env_key_overrides_file_and_never_persisted(self):
        config_mod.save_config({"api_key": "sk-from-file", "chat_model": "gpt-4o"})
        with mock.patch.dict(os.environ, {"LOCALRETOUCH_API_KEY": "sk-from-env"}, clear=False):
            cfg = config_mod.load_config()
            self.assertEqual(cfg["api_key"], "sk-from-env")
            safe = config_mod.safe_config(cfg)
            self.assertTrue(safe["has_key"])
            self.assertEqual(safe["key_source"], "env")
            self.assertEqual(safe["env_key"], "LOCALRETOUCH_API_KEY")
            self.assertNotIn("sk-from-env", json.dumps(safe, ensure_ascii=False))

            # 环境变量提供 Key 时：忽略补丁里的 api_key，也不把环境变量 Key 写入磁盘
            saved = config_mod.save_config({"api_key": "sk-other", "image_model": "gpt-image-1-mini"})
            self.assertEqual(saved["key_source"], "env")
            self.assertEqual(saved["image_model"], "gpt-image-1-mini")
            with open(config_mod.config_path(), "r", encoding="utf-8") as fh:
                disk = json.load(fh)
            self.assertEqual(disk["api_key"], "sk-from-file")
            self.assertNotIn("sk-from-env", json.dumps(disk, ensure_ascii=False))

    def test_env_key_fallback_and_other_env_overrides(self):
        with mock.patch.dict(os.environ, {
            "OPENAI_API_KEY": "sk-openai-env",
            "LOCALRETOUCH_BASE_URL": "https://relay.example.com/v1/",
            "LOCALRETOUCH_CHAT_MODEL": "gpt-4.1",
            "LOCALRETOUCH_IMAGE_MODEL": "gpt-image-1",
        }, clear=False):
            os.environ.pop("LOCALRETOUCH_API_KEY", None)
            cfg = config_mod.load_config()
        self.assertEqual(cfg["api_key"], "sk-openai-env")
        self.assertEqual(cfg["base_url"], "https://relay.example.com/v1")
        self.assertEqual(cfg["chat_model"], "gpt-4.1")
        self.assertEqual(cfg["image_model"], "gpt-image-1")
        self.assertEqual(cfg["_env_key"], "OPENAI_API_KEY")

    def test_no_key_anywhere(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LOCALRETOUCH_API_KEY", None)
            os.environ.pop("OPENAI_API_KEY", None)
            safe = config_mod.safe_config(config_mod.load_config())
        self.assertFalse(safe["has_key"])
        self.assertEqual(safe["key_source"], "none")
        self.assertEqual(safe["env_key"], "")

# ---------------------------------------------------------------------------
# imaging
# ---------------------------------------------------------------------------

class ImagingTests(unittest.TestCase):

    def test_rasterize_bbox(self):
        mask = imaging.rasterize_mask((100, 80), {"bbox": [0.1, 0.25, 0.5, 0.75], "strokes": []})
        self.assertEqual(mask.shape, (80, 100))
        self.assertEqual(mask.dtype, np.bool_)
        self.assertTrue(mask[30, 20])
        self.assertFalse(mask[5, 5])
        self.assertFalse(mask[70, 90])
        # bbox 覆盖范围约 40% 宽 50% 高
        self.assertTrue(abs(int(mask.sum()) - (40 * 40)) <= 200)

    def test_rasterize_add_then_erase(self):
        spec = {
            "bbox": [0.1, 0.1, 0.3, 0.3],
            "strokes": [
                {"mode": "add", "size": 0.2, "points": [[0.2, 0.6], [0.8, 0.6]]},
                {"mode": "erase", "size": 0.35, "points": [[0.5, 0.6]]},
            ],
        }
        mask = imaging.rasterize_mask((100, 100), spec)
        # bbox 区被填充
        self.assertTrue(mask[15, 15])
        # add 线段两端仍为 True
        self.assertTrue(mask[60, 22])
        self.assertTrue(mask[60, 78])
        # erase 中心被清掉
        self.assertFalse(mask[60, 50])
        self.assertFalse(mask[60, 50])
        # 线段之外干净
        self.assertFalse(mask[95, 95])

    def test_rasterize_erase_can_clear_bbox(self):
        spec = {
            "bbox": [0.0, 0.0, 1.0, 1.0],
            "strokes": [{"mode": "erase", "size": 0.6, "points": [[0.5, 0.5]]}],
        }
        mask = imaging.rasterize_mask((100, 100), spec)
        self.assertFalse(mask[50, 50])
        self.assertTrue(mask[2, 2])

    def test_expand_bbox_clamps(self):
        out = imaging.expand_bbox([0.0, 0.0, 0.2, 0.2])
        self.assertEqual(out[0], 0.0)
        self.assertEqual(out[1], 0.0)
        self.assertGreater(out[2], 0.2)
        self.assertGreater(out[3], 0.2)
        for v in out:
            self.assertGreaterEqual(v, 0.0)
            self.assertLessEqual(v, 1.0)
        # 大框按 max(宽高)*margin_ratio 扩展
        out2 = imaging.expand_bbox([0.3, 0.3, 0.7, 0.5], margin_ratio=0.2, min_margin_ratio=0.04)
        self.assertAlmostEqual(out2[0], 0.22, places=6)
        self.assertAlmostEqual(out2[2], 0.78, places=6)
        # 极小框时至少按 min_margin_ratio 扩展
        out3 = imaging.expand_bbox([0.5, 0.5, 0.5, 0.5], margin_ratio=0.18, min_margin_ratio=0.04)
        self.assertAlmostEqual(out3[2] - out3[0], 0.08, places=6)

    def test_square_crop_box(self):
        box = imaging.square_crop_box([0.4, 0.4, 0.7, 0.7], 320, 240)
        x0, y0, x1, y1 = box
        self.assertEqual(x1 - x0, y1 - y0)
        self.assertGreaterEqual(x1 - x0, 64)
        self.assertGreaterEqual(x0, 0)
        self.assertGreaterEqual(y0, 0)
        self.assertLessEqual(x1, 320)
        self.assertLessEqual(y1, 240)
        # 贴边时向内补齐仍为正方形
        box2 = imaging.square_crop_box([0.0, 0.0, 0.02, 0.02], 320, 240)
        a, b, c, d = box2
        self.assertEqual(c - a, d - b)
        self.assertGreaterEqual(c - a, 64)
        self.assertGreaterEqual(a, 0)
        self.assertGreaterEqual(b, 0)
        self.assertLessEqual(c, 320)
        self.assertLessEqual(d, 240)
        # 超小框也至少 64
        box3 = imaging.square_crop_box([0.5, 0.5, 0.51, 0.51], 320, 240)
        self.assertEqual(box3[2] - box3[0], box3[3] - box3[1])
        self.assertGreaterEqual(box3[2] - box3[0], 64)

    def test_make_edit_crop(self):
        img = make_synthetic_image()
        mask = imaging.rasterize_mask(img.size, {"bbox": [0.4, 0.4, 0.7, 0.7], "strokes": []})
        crop = imaging.make_edit_crop(img, mask, [0.4, 0.4, 0.7, 0.7])
        x0, y0, x1, y1 = crop["crop_box"]
        self.assertEqual(crop["crop_pil"].size, (x1 - x0, y1 - y0))
        self.assertEqual(crop["size"], (x1 - x0, y1 - y0))
        self.assertEqual(crop["mask_crop"].shape, (y1 - y0, x1 - x0))
        self.assertTrue(crop["mask_crop"].any())
        np.testing.assert_array_equal(crop["mask_crop"], mask[y0:y1, x0:x1])

    def test_mask_to_openai_png(self):
        mask = np.zeros((32, 32), dtype=bool)
        mask[8:24, 8:24] = True
        raw = imaging.mask_to_openai_png(mask, out_size=128)
        im = Image.open(io.BytesIO(raw))
        self.assertEqual(im.mode, "RGBA")
        self.assertEqual(im.size, (128, 128))
        arr = np.asarray(im)
        # 编辑区：alpha=0，RGB=(0,0,0)
        center = arr[64, 64]
        self.assertEqual(int(center[3]), 0)
        self.assertEqual(tuple(int(v) for v in center[:3]), (0, 0, 0))
        # 非编辑区：alpha=255，RGB=(255,255,255)
        corner = arr[2, 2]
        self.assertEqual(int(corner[3]), 255)
        self.assertEqual(tuple(int(v) for v in corner[:3]), (255, 255, 255))
        # 边界处 NEAREST 边缘锐利：8/32*128 = 32
        self.assertEqual(int(arr[40, 64, 3]), 0)
        self.assertEqual(int(arr[24, 64, 3]), 255)

    def test_harmonize_colors_matches_ring_statistics(self):
        rng = np.random.default_rng(3)
        orig = rng.normal(120, 15, size=(64, 64, 3)).clip(0, 255)
        gen = rng.normal(180, 30, size=(64, 64, 3)).clip(0, 255)
        mask = np.zeros((64, 64), dtype=bool)
        mask[20:44, 20:44] = True
        adjusted = imaging.harmonize_colors(gen, orig, mask)
        self.assertEqual(adjusted.shape, (64, 64, 3))
        self.assertEqual(adjusted.dtype.kind, "f")
        ring = imaging._ring_mask(mask, 0.03)
        np.testing.assert_allclose(adjusted[ring].mean(axis=0), orig[ring].mean(axis=0), atol=1e-6)
        np.testing.assert_allclose(adjusted[ring].std(axis=0), orig[ring].std(axis=0), atol=1e-6)
        self.assertGreaterEqual(float(adjusted.min()), 0.0)
        self.assertLessEqual(float(adjusted.max()), 255.0)

    def test_blend_back_keeps_outside_pixels_bitwise(self):
        orig = make_synthetic_image()
        orig_arr = np.asarray(orig)
        mask = imaging.rasterize_mask(orig.size, {"bbox": [0.4, 0.4, 0.7, 0.7], "strokes": []})
        crop = imaging.make_edit_crop(orig, mask, [0.4, 0.4, 0.7, 0.7])
        side = crop["crop_pil"].size[0]
        gen = Image.new("RGB", (side, side), (20, 230, 30))
        for color_match in (False, True):
            out = imaging.blend_back(orig, gen, crop["crop_box"], mask, 0.02, color_match=color_match, poisson=False)
            out_arr = np.asarray(out)
            outside = ~mask
            self.assertTrue(np.array_equal(out_arr[outside], orig_arr[outside]))
            self.assertFalse(np.array_equal(out_arr[mask], orig_arr[mask]))

    def test_blend_back_poisson_keeps_outside_pixels(self):
        orig = make_synthetic_image()
        orig_arr = np.asarray(orig)
        mask = imaging.rasterize_mask(orig.size, {"bbox": [0.4, 0.4, 0.7, 0.7], "strokes": []})
        crop = imaging.make_edit_crop(orig, mask, [0.4, 0.4, 0.7, 0.7])
        side = crop["crop_pil"].size[0]
        gen = Image.new("RGB", (side, side), (20, 230, 30))
        out = imaging.blend_back(orig, gen, crop["crop_box"], mask, 0.012, color_match=True, poisson=True)
        out_arr = np.asarray(out)
        self.assertEqual(out.size, orig.size)
        self.assertTrue(np.array_equal(out_arr[~mask], orig_arr[~mask]))

    def test_demo_inpaint_crop(self):
        orig = make_synthetic_image()
        mask = imaging.rasterize_mask(orig.size, {"bbox": [0.4, 0.4, 0.7, 0.7], "strokes": []})
        crop = imaging.make_edit_crop(orig, mask, [0.4, 0.4, 0.7, 0.7])
        repaired = imaging.demo_inpaint_crop(crop["crop_pil"], crop["mask_crop"])
        self.assertEqual(repaired.size, crop["crop_pil"].size)
        self.assertEqual(repaired.mode, "RGB")
        before = np.asarray(crop["crop_pil"])
        after = np.asarray(repaired)
        self.assertFalse(np.array_equal(before[crop["mask_crop"]], after[crop["mask_crop"]]))

    def test_load_rgb_and_data_url_and_preview(self):
        img = make_synthetic_image(640, 480)
        url = to_data_url(img)
        loaded = imaging.from_data_url(url)
        self.assertEqual(loaded.mode, "RGB")
        self.assertEqual(loaded.size, (640, 480))
        preview = imaging.to_preview_data_url(img, max_side=320, quality=80)
        self.assertTrue(preview.startswith("data:image/jpeg;base64,"))
        small = imaging.from_data_url(preview)
        self.assertLessEqual(max(small.size), 320)
        path = os.path.join(tempfile.mkdtemp(prefix="localretouch_img_"), "a.png")
        try:
            img.save(path)
            again = imaging.load_rgb(path)
            self.assertEqual(again.size, (640, 480))
            self.assertEqual(again.mode, "RGB")
        finally:
            shutil.rmtree(os.path.dirname(path), ignore_errors=True)


# ---------------------------------------------------------------------------
# providers: Demo
# ---------------------------------------------------------------------------

class DemoProviderTests(unittest.TestCase):

    def test_analyze_uses_hint_box(self):
        provider = DemoProvider()
        img = make_synthetic_image()
        analysis = provider.analyze(img, "右下角颜色溢出", hint_box=[0.1, 0.2, 0.3, 0.4])
        self.assertEqual(set(analysis.keys()), {"issue_type", "region_text", "bbox", "interpretation", "repair_instruction"})
        self.assertEqual(analysis["bbox"], [0.1, 0.2, 0.3, 0.4])
        self.assertEqual(analysis["issue_type"], "色块溢出")
        self.assertTrue(analysis["interpretation"])
        self.assertIn("masked region", analysis["repair_instruction"])

    def test_analyze_keyword_fallback(self):
        provider = DemoProvider()
        img = make_synthetic_image()
        a = provider.analyze(img, "右下角这块颜色溢出了")
        self.assertGreater(a["bbox"][0], 0.5)
        self.assertGreater(a["bbox"][1], 0.5)
        left = provider.analyze(img, "左侧边缘发绿")
        self.assertLess(left["bbox"][0], 0.3)
        default = provider.analyze(img, "这里怪怪的")
        self.assertEqual(default["bbox"], [0.55, 0.52, 0.86, 0.82])
        for a in (a, left, default):
            self.assertEqual(set(a.keys()), {"issue_type", "region_text", "bbox", "interpretation", "repair_instruction"})

    def test_edit_returns_demo_local(self):
        provider = DemoProvider()
        crop = make_synthetic_image(96, 96)
        mask = np.zeros((96, 96), dtype=bool)
        mask[30:60, 30:60] = True
        out, mode_used = provider.edit(crop, mask, "instr", "desc")
        self.assertEqual(mode_used, "demo_local")
        self.assertEqual(out.size, (96, 96))
        self.assertEqual(out.mode, "RGB")

    def test_get_provider_requires_key(self):
        with self.assertRaises(ProviderError) as ctx:
            get_provider({"api_key": "", "base_url": "https://a/v1"})
        self.assertIn("未配置中转站", str(ctx.exception))
        with self.assertRaises(ProviderError):
            get_provider({"api_key": "sk-x", "base_url": ""})
        relay = get_provider({"api_key": "sk-x", "base_url": "https://a/v1/",
                              "chat_model": "c", "image_model": "i"})
        self.assertIsInstance(relay, RelayProvider)
        self.assertEqual(relay.base_url, "https://a/v1")
        self.assertFalse(relay.session.trust_env)


# ---------------------------------------------------------------------------
# providers: Relay（注入 FakeSession，不联网）
# ---------------------------------------------------------------------------

class RelayProviderTests(unittest.TestCase):

    def _provider(self) -> RelayProvider:
        return RelayProvider("https://relay.example.com/v1/", "sk-test-key", "gpt-4o", "gpt-image-1")

    def test_extract_json_tolerates_fences_and_noise(self):
        self.assertEqual(providers_mod._extract_json('{"a": 1}'), {"a": 1})
        self.assertEqual(providers_mod._extract_json('```json\n{"a": 2}\n```'), {"a": 2})
        self.assertEqual(providers_mod._extract_json('好的，结果如下：\n```JSON\n{"a": 3}\n```\n完毕'), {"a": 3})
        self.assertEqual(providers_mod._extract_json('前缀 {"a": 4} 后缀'), {"a": 4})
        self.assertIsNone(providers_mod._extract_json("完全不是 JSON"))
        self.assertIsNone(providers_mod._extract_json(""))
        self.assertIsNone(providers_mod._extract_json(None))

    def test_analyze_parses_fenced_json_and_clamps_bbox(self):
        provider = self._provider()
        analysis_obj = {
            "issue_type": "色块溢出",
            "region_text": "右下角",
            "bbox": [1.4, -0.2, 0.6, 0.9],
            "interpretation": "右下角颜色溢出",
            "repair_instruction": "Repair the masked region only.",
        }
        content = "```json\n" + json.dumps(analysis_obj, ensure_ascii=False) + "\n```"
        provider.session = FakeSession([chat_json_response(content)])
        img = make_synthetic_image()
        analysis = provider.analyze(img, "右下角颜色溢出", hint_box=[0.0, 0.0, 0.5, 0.5])
        self.assertEqual(set(analysis.keys()), {"issue_type", "region_text", "bbox", "interpretation", "repair_instruction"})
        # clamp 到 0..1 且自动交换 x 顺序
        self.assertEqual(analysis["bbox"], [0.6, 0.0, 1.0, 0.9])
        self.assertEqual(analysis["issue_type"], "色块溢出")
        # 请求体检查
        method, url, kw = provider.session.calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://relay.example.com/v1/chat/completions")
        self.assertEqual(kw["json"]["model"], "gpt-4o")
        self.assertEqual(kw["json"]["response_format"], {"type": "json_object"})
        system_msg = kw["json"]["messages"][0]
        self.assertEqual(system_msg["role"], "system")
        user_content = kw["json"]["messages"][1]["content"]
        self.assertTrue(any(part.get("type") == "image_url" for part in user_content))
        self.assertIn("sk-test-key", kw["headers"]["Authorization"])
        # 有 hint_box 时提示模型以该框为主
        user_text = user_content[0]["text"]
        self.assertIn("0.5000", user_text)

    def test_analyze_retries_without_response_format_on_400(self):
        provider = self._provider()
        good = json.dumps({
            "issue_type": "色块溢出", "region_text": "中间", "bbox": [0.3, 0.3, 0.6, 0.6],
            "interpretation": "中间偏色", "repair_instruction": "Fix masked area only.",
        }, ensure_ascii=False)
        provider.session = FakeSession([
            FakeResponse(400, {"error": {"message": "response_format is not supported"}}),
            chat_json_response(good),
        ])
        analysis = provider.analyze(make_synthetic_image(), "中间有问题")
        self.assertEqual(analysis["bbox"], [0.3, 0.3, 0.6, 0.6])
        self.assertEqual(len(provider.session.calls), 2)
        self.assertIn("response_format", provider.session.calls[0][2]["json"])
        self.assertNotIn("response_format", provider.session.calls[1][2]["json"])

    def test_analyze_retries_once_on_bad_json_then_fails(self):
        provider = self._provider()
        provider.session = FakeSession([
            chat_json_response("我不知道"),
            chat_json_response("还是不知道"),
        ])
        with self.assertRaises(ProviderError) as ctx:
            provider.analyze(make_synthetic_image(), "描述")
        self.assertIn("JSON", str(ctx.exception))
        self.assertEqual(len(provider.session.calls), 2)

    def test_analyze_retry_succeeds_after_bad_json(self):
        provider = self._provider()
        good = json.dumps({
            "issue_type": "色块溢出", "region_text": "左上", "bbox": [0.1, 0.1, 0.4, 0.4],
            "interpretation": "左上偏色", "repair_instruction": "Fix only the masked region.",
        }, ensure_ascii=False)
        provider.session = FakeSession([chat_json_response("not json at all"), chat_json_response(good)])
        analysis = provider.analyze(make_synthetic_image(), "左上有问题")
        self.assertEqual(analysis["issue_type"], "色块溢出")
        self.assertEqual(len(provider.session.calls), 2)

    def test_analyze_invalid_bbox_retries_then_raises(self):
        provider = self._provider()
        bad = json.dumps({"issue_type": "x", "region_text": "y", "bbox": "oops",
                          "interpretation": "z", "repair_instruction": "w"})
        provider.session = FakeSession([chat_json_response(bad), chat_json_response(bad)])
        with self.assertRaises(ProviderError):
            provider.analyze(make_synthetic_image(), "描述")
        self.assertEqual(len(provider.session.calls), 2)

    def test_analyze_http_error_is_chinese_and_hides_key(self):
        provider = self._provider()
        provider.session = FakeSession([
            FakeResponse(401, {"error": {"message": "Incorrect API key provided: sk-test-key"}}),
        ])
        with self.assertRaises(ProviderError) as ctx:
            provider.analyze(make_synthetic_image(), "描述")
        msg = str(ctx.exception)
        self.assertIn("401", msg)
        self.assertNotIn("sk-test-key", msg)
        self.assertIn("API Key", msg)

    def test_edit_success_with_b64(self):
        provider = self._provider()
        png = make_edit_png_bytes(64)
        provider.session = FakeSession([
            FakeResponse(200, {"data": [{"b64_json": base64.b64encode(png).decode("ascii")}]}),
        ])
        crop = make_synthetic_image(80, 80)
        mask = np.zeros((80, 80), dtype=bool)
        mask[20:60, 20:60] = True
        out, mode_used = provider.edit(crop, mask, "Repair the masked region only.", "desc")
        self.assertEqual(mode_used, "masked_edit")
        self.assertEqual(out.size, (64, 64))
        self.assertEqual(out.mode, "RGB")
        method, url, kw = provider.session.calls[0]
        self.assertEqual(url, "https://relay.example.com/v1/images/edits")
        self.assertIn("mask", kw["files"])
        self.assertIn("image", kw["files"])
        self.assertEqual(kw["data"]["size"], "1024x1024")
        self.assertEqual(kw["data"]["n"], "1")
        self.assertEqual(kw["data"]["model"], "gpt-image-1")
        self.assertIn("masked region", kw["data"]["prompt"])
        # 上传图与蒙版均为 1024x1024
        img_im = Image.open(io.BytesIO(kw["files"]["image"][1]))
        mask_im = Image.open(io.BytesIO(kw["files"]["mask"][1]))
        self.assertEqual(img_im.size, (1024, 1024))
        self.assertEqual(mask_im.size, (1024, 1024))
        self.assertEqual(mask_im.mode, "RGBA")

    def test_edit_downloads_url(self):
        provider = self._provider()
        png = make_edit_png_bytes(48)
        provider.session = FakeSession([
            FakeResponse(200, {"data": [{"url": "https://cdn.example.com/out.png"}]}),
            FakeResponse(200, content=png, text=""),
        ])
        crop = make_synthetic_image(80, 80)
        mask = np.zeros((80, 80), dtype=bool)
        mask[20:60, 20:60] = True
        out, mode_used = provider.edit(crop, mask, "instr", "desc")
        self.assertEqual(mode_used, "masked_edit")
        self.assertEqual(out.size, (48, 48))
        self.assertEqual(provider.session.calls[1][0], "GET")
        self.assertEqual(provider.session.calls[1][1], "https://cdn.example.com/out.png")

    def test_edit_mask_unsupported_falls_back_to_prompt_only(self):
        provider = self._provider()
        png = make_edit_png_bytes(32)
        provider.session = FakeSession([
            FakeResponse(400, {"error": {"message": "mask is not supported by this model"}}),
            FakeResponse(200, {"data": [{"b64_json": base64.b64encode(png).decode("ascii")}]}),
        ])
        crop = make_synthetic_image(80, 80)
        mask = np.zeros((80, 80), dtype=bool)
        mask[20:60, 20:60] = True
        out, mode_used = provider.edit(crop, mask, "instr", "desc")
        self.assertEqual(mode_used, "prompt_only_fallback")
        self.assertEqual(out.size, (32, 32))
        self.assertEqual(len(provider.session.calls), 2)
        second_files = provider.session.calls[1][2]["files"]
        self.assertNotIn("mask", second_files)
        self.assertIn("image", second_files)

    def test_edit_non_mask_400_does_not_fallback(self):
        provider = self._provider()
        provider.session = FakeSession([
            FakeResponse(400, {"error": {"message": "invalid size value"}}),
        ])
        with self.assertRaises(ProviderError) as ctx:
            provider.edit(make_synthetic_image(80, 80), np.ones((80, 80), dtype=bool), "instr", "desc")
        self.assertEqual(len(provider.session.calls), 1)
        self.assertIn("400", str(ctx.exception))

    def test_edit_missing_key_raises(self):
        provider = RelayProvider("https://relay.example.com/v1", "", "gpt-4o", "gpt-image-1")
        with self.assertRaises(ProviderError) as ctx:
            provider.edit(make_synthetic_image(80, 80), np.ones((80, 80), dtype=bool), "i", "d")
        self.assertIn("API Key", str(ctx.exception))

    def test_test_connection(self):
        provider = self._provider()
        provider.session = FakeSession([FakeResponse(200, {"data": [{"id": "gpt-4o"}]})])
        result = provider.test()
        self.assertEqual(result, {"ok": True, "detail": "连接成功"})
        self.assertEqual(provider.session.calls[0][0], "GET")
        self.assertEqual(provider.session.calls[0][1], "https://relay.example.com/v1/models")

        provider.session = FakeSession([FakeResponse(401, {"error": {"message": "bad key sk-test-key"}})])
        failed = provider.test()
        self.assertFalse(failed["ok"])
        self.assertNotIn("sk-test-key", failed["detail"])

    def test_list_models(self):
        provider = self._provider()
        provider.session = FakeSession([FakeResponse(200, {"data": [{"id": "gpt-4o"}, {"id": "gpt-image-1"}, {"id": "gpt-4o"}]})])
        models = provider.list_models()
        self.assertEqual(models, ["gpt-4o", "gpt-image-1"])
        self.assertEqual(provider.session.calls[0][1], "https://relay.example.com/v1/models")

        provider.session = FakeSession([FakeResponse(200, {"models": ["a", {"name": "b"}]})])
        self.assertEqual(provider.list_models(), ["a", "b"])

        provider.session = FakeSession([FakeResponse(200, {"data": []})])
        with self.assertRaises(ProviderError) as ctx:
            provider.list_models()
        self.assertIn("为空", str(ctx.exception))

        provider.session = FakeSession([FakeResponse(401, {"error": {"message": "bad key sk-test-key"}})])
        with self.assertRaises(ProviderError) as ctx2:
            provider.list_models()
        self.assertNotIn("sk-test-key", str(ctx2.exception))


# ---------------------------------------------------------------------------
# bridge: Api
# ---------------------------------------------------------------------------

class BridgeTests(TempHomeCase):

    def setUp(self) -> None:
        super().setUp()
        self.api = Api()
        # 测试不联网：注入离线桩提供方（产品流程走真实中转站接口）
        self.api.provider_factory = lambda cfg: DemoProvider()
        self.orig = make_synthetic_image()
        self.orig_id = self.api._store_image(self.orig, "sample.png", {"parent_id": None, "label": "原图"})
        self.mask_spec = {"bbox": [0.4, 0.4, 0.7, 0.7], "strokes": [], "feather": 0.012}

    def test_bootstrap_and_app_info(self):
        info = self.api.bootstrap()
        self.assertTrue(info["ok"])
        self.assertEqual(info["version"], "0.1.0")
        self.assertNotIn("api_key", info["config"])
        self.assertEqual(set(info["config"].keys()), {"base_url", "chat_model", "image_model", "has_key", "key_source", "env_key"})
        app_info = self.api.app_info()
        self.assertTrue(app_info["ok"])
        self.assertEqual(app_info["version"], "0.1.0")
        self.assertEqual(app_info["config_dir"], self.tmp)

    def test_save_config_bridge(self):
        res = self.api.save_config({"api_key": "sk-bridge", "base_url": "https://relay.test/v1/"})
        self.assertTrue(res["ok"])
        self.assertTrue(res["config"]["has_key"])
        self.assertNotIn("api_key", res["config"])
        self.assertEqual(res["config"]["base_url"], "https://relay.test/v1")
        # 空 key 保持原值
        res2 = self.api.save_config({"api_key": ""})
        self.assertTrue(res2["ok"])
        self.assertEqual(config_mod.load_config()["api_key"], "sk-bridge")
        self.assertNotIn("mode", res2["config"])
        bad = self.api.save_config("not-a-dict")
        self.assertFalse(bad["ok"])
        self.assertIn("error", bad)

    def test_test_connection_without_key(self):
        self.api.provider_factory = None  # 未注入桩，按真实配置（无 key）走
        result = self.api.test_connection()
        self.assertFalse(result["ok"])
        self.assertIn("未配置中转站", result["detail"])

    def test_list_models_bridge(self):
        # 未填 Key 时给出明确提示
        none = self.api.list_models("", "")
        self.assertFalse(none["ok"])
        self.assertIn("API Key", none["error"])
        # 表单里带地址与 Key：用请求级桩替换 RelayProvider，不联网
        with mock.patch("app.core.bridge.RelayProvider") as relay_cls:
            relay_cls.return_value.list_models.return_value = ["gpt-4o", "gpt-image-1"]
            res = self.api.list_models("https://relay.test/v1/", "sk-form")
        self.assertTrue(res["ok"])
        self.assertEqual(res["models"], ["gpt-4o", "gpt-image-1"])
        kwargs = relay_cls.call_args.kwargs
        self.assertEqual(kwargs["base_url"], "https://relay.test/v1")
        self.assertEqual(kwargs["api_key"], "sk-form")

    def test_load_image_path_and_dataurl(self):
        img_path = os.path.join(self.tmp, "input.jpg")
        self.orig.save(img_path, format="JPEG", quality=92)
        loaded = self.api.load_image_path(img_path)
        self.assertTrue(loaded["ok"])
        self.assertEqual(loaded["image"]["name"], "input.jpg")
        self.assertEqual(loaded["image"]["width"], 320)
        self.assertEqual(loaded["image"]["height"], 240)
        self.assertTrue(loaded["image"]["preview"].startswith("data:image/jpeg;base64,"))

        imported = self.api.import_image_dataurl(to_data_url(self.orig), "拖入.png")
        self.assertTrue(imported["ok"])
        self.assertEqual(imported["image"]["name"], "拖入.png")
        self.assertNotEqual(imported["image"]["id"], loaded["image"]["id"])

        missing = self.api.load_image_path(os.path.join(self.tmp, "nope.png"))
        self.assertFalse(missing["ok"])
        self.assertTrue(missing["error"])
        bad_url = self.api.import_image_dataurl("data:image/png;base64,!!!not-base64!!!", "x.png")
        self.assertFalse(bad_url["ok"])

    def test_analyze_problem(self):
        empty = self.api.analyze_problem(self.orig_id, "   ")
        self.assertFalse(empty["ok"])
        self.assertEqual(empty["error"], "请先描述要修改的问题")

        res = self.api.analyze_problem(self.orig_id, "右下角颜色溢出", hint_box=[0.2, 0.3, 0.5, 0.6])
        self.assertTrue(res["ok"])
        self.assertNotIn("mode", res)
        self.assertEqual(res["analysis"]["bbox"], [0.2, 0.3, 0.5, 0.6])
        self.assertEqual(set(res["analysis"].keys()),
                         {"issue_type", "region_text", "bbox", "interpretation", "repair_instruction"})

        res2 = self.api.analyze_problem(self.orig_id, "右下角颜色溢出")
        self.assertTrue(res2["ok"])

        missing = self.api.analyze_problem("img_999", "右下角颜色溢出")
        self.assertFalse(missing["ok"])

    def test_generate_demo_end_to_end(self):
        orig_arr = np.asarray(self.orig)
        mask = imaging.rasterize_mask(self.orig.size, self.mask_spec)

        res = self.api.generate(self.orig_id, "右下角颜色溢出", "Repair masked region only.", self.mask_spec)
        self.assertTrue(res["ok"], res.get("error"))
        result = res["result"]
        for key in ("image", "parent_id", "label", "mode_used", "elapsed_ms", "note"):
            self.assertIn(key, result)
        self.assertEqual(result["parent_id"], self.orig_id)
        self.assertEqual(result["label"], "修复 1")
        self.assertEqual(result["mode_used"], "demo_local")
        self.assertEqual(result["note"], "本地修补（未调用模型）")
        self.assertIsInstance(result["elapsed_ms"], int)
        self.assertGreaterEqual(result["elapsed_ms"], 0)

        new_id = result["image"]["id"]
        self.assertTrue(new_id.startswith("img_"))
        self.assertNotEqual(new_id, self.orig_id)
        self.assertEqual(result["image"]["width"], 320)
        self.assertEqual(result["image"]["height"], 240)
        self.assertTrue(result["image"]["preview"].startswith("data:image/jpeg;base64,"))

        new_arr = np.asarray(self.api.images[new_id])
        self.assertEqual(new_arr.shape, orig_arr.shape)
        # 蒙版外逐位相等
        self.assertTrue(np.array_equal(new_arr[~mask], orig_arr[~mask]))
        # 蒙版内确实发生变化
        self.assertFalse(np.array_equal(new_arr[mask], orig_arr[mask]))
        changed = int(np.any(new_arr[mask] != orig_arr[mask], axis=-1).sum())
        self.assertGreater(changed, 100)

        # meta 与历史结构
        meta = self.api.meta[new_id]
        self.assertEqual(meta["parent_id"], self.orig_id)
        self.assertEqual(meta["label"], "修复 1")
        self.assertEqual(meta["mode_used"], "demo_local")
        self.assertIn("elapsed_ms", meta)
        self.assertIn("note", meta)
        self.assertEqual(self.api.meta[self.orig_id]["parent_id"], None)
        self.assertEqual(self.api.meta[self.orig_id]["label"], "原图")

        # get_image 与再次生成（继续修下一处）的编号递增
        got = self.api.get_image(new_id)
        self.assertTrue(got["ok"])
        self.assertEqual(got["image"]["id"], new_id)

        res2 = self.api.generate(new_id, "右下角颜色溢出", "instr", self.mask_spec)
        self.assertTrue(res2["ok"], res2.get("error"))
        self.assertEqual(res2["result"]["label"], "修复 2")
        self.assertEqual(res2["result"]["parent_id"], new_id)
        self.assertEqual(res2["result"]["image"]["id"], "img_003")

    def test_generate_with_stroke_only_mask_and_feather(self):
        self.api.save_config({"mode": "demo"})
        orig_arr = np.asarray(self.orig)
        spec = {
            "strokes": [{"mode": "add", "size": 0.25, "points": [[0.3, 0.3], [0.6, 0.5]]}],
            "feather": 0.03,
        }
        res = self.api.generate(self.orig_id, "涂抹处", "instr", spec, color_match=True, poisson=False)
        self.assertTrue(res["ok"], res.get("error"))
        mask = imaging.rasterize_mask(self.orig.size, spec)
        new_arr = np.asarray(self.api.images[res["result"]["image"]["id"]])
        self.assertTrue(np.array_equal(new_arr[~mask], orig_arr[~mask]))
        self.assertFalse(np.array_equal(new_arr[mask], orig_arr[mask]))

    def test_generate_poisson(self):
        self.api.save_config({"mode": "demo"})
        res = self.api.generate(self.orig_id, "右下角颜色溢出", "instr", self.mask_spec, color_match=True, poisson=True)
        self.assertTrue(res["ok"], res.get("error"))

    def test_generate_empty_mask_and_bad_input(self):
        self.api.save_config({"mode": "demo"})
        empty = self.api.generate(self.orig_id, "d", "i", {"bbox": None, "strokes": []})
        self.assertFalse(empty["ok"])
        self.assertEqual(empty["error"], "蒙版为空，请先框选或涂抹要修改的区域")

        erased = self.api.generate(self.orig_id, "d", "i", {
            "bbox": [0.1, 0.1, 0.4, 0.4],
            "strokes": [{"mode": "erase", "size": 1.5, "points": [[0.25, 0.25]]}],
        })
        self.assertFalse(erased["ok"])
        self.assertEqual(erased["error"], "蒙版为空，请先框选或涂抹要修改的区域")

        bad_mask = self.api.generate(self.orig_id, "d", "i", None)
        self.assertFalse(bad_mask["ok"])
        self.assertEqual(bad_mask["error"], "蒙版为空，请先框选或涂抹要修改的区域")

        bad_id = self.api.generate("img_999", "d", "i", self.mask_spec)
        self.assertFalse(bad_id["ok"])
        self.assertTrue(bad_id["error"])

    def test_export_png_and_jpeg(self):
        res = self.api.generate(self.orig_id, "d", "i", self.mask_spec)
        self.assertTrue(res["ok"])
        new_id = res["result"]["image"]["id"]

        png_path = os.path.join(self.tmp, "out.png")
        r1 = self.api.export_image_path(new_id, png_path, fmt="png")
        self.assertTrue(r1["ok"], r1.get("error"))
        self.assertEqual(r1["path"], png_path)
        with Image.open(png_path) as im:
            self.assertEqual(im.format, "PNG")
            self.assertEqual(im.size, (320, 240))
            self.assertEqual(im.mode, "RGB")

        jpg_path = os.path.join(self.tmp, "out.jpg")
        r2 = self.api.export_image_path(new_id, jpg_path, fmt="jpeg", quality=80)
        self.assertTrue(r2["ok"], r2.get("error"))
        with Image.open(jpg_path) as im:
            self.assertEqual(im.format, "JPEG")
            self.assertEqual(im.size, (320, 240))
            im.load()
            self.assertTrue(np.asarray(im).std() > 1.0)

        # 目录不存在时报错
        r3 = self.api.export_image_path(new_id, os.path.join(self.tmp, "missing_dir", "a.png"), fmt="png")
        self.assertFalse(r3["ok"])
        self.assertIn("error", r3)
        # 图片 id 不存在
        r4 = self.api.export_image_path("img_999", os.path.join(self.tmp, "x.png"))
        self.assertFalse(r4["ok"])

    def test_pick_and_export_dialog_safe_degrade_without_window(self):
        import webview
        with mock.patch.object(webview, "windows", []):
            pick = self.api.pick_image()
            self.assertFalse(pick["ok"])
            self.assertTrue(pick.get("error"))
            export = self.api.export_image(self.orig_id, "png", 95)
            self.assertFalse(export["ok"])
            self.assertTrue(export.get("error"))

    def test_unknown_image_errors(self):
        self.assertFalse(self.api.get_image("img_404")["ok"])
        self.assertTrue(self.api.get_image("img_404")["error"])

    def test_analyze_without_key_returns_clear_error(self):
        # 不再有演示模式：没配 Key 时给出明确中文提示
        self.api.provider_factory = None
        res = self.api.analyze_problem(self.orig_id, "右下角颜色溢出")
        self.assertFalse(res["ok"])
        self.assertIn("未配置中转站", res["error"])

    def test_color_profile_roundtrip_through_bridge(self):
        p = os.path.join(self.tmp, "tagged.jpg")
        exif = Image.Exif()
        exif[0xA001] = 1
        make_synthetic_image(160, 120).save(p, "JPEG", quality=95, icc_profile=imaging.srgb_icc_bytes(), exif=exif)

        loaded = self.api.load_image_path(p)
        self.assertTrue(loaded["ok"])
        self.assertEqual(loaded["image"]["color_profile"], "sRGB")
        self.assertTrue(loaded["image"]["has_icc"])

        gen = self.api.generate(loaded["image"]["id"], "d", "i", self.mask_spec)
        self.assertTrue(gen["ok"], gen.get("error"))
        rid = gen["result"]["image"]["id"]
        self.assertEqual(gen["result"]["image"]["color_profile"], "sRGB")

        out = os.path.join(self.tmp, "out_tagged.jpg")
        exported = self.api.export_image_path(rid, out, "jpeg", 92)
        self.assertTrue(exported["ok"], exported.get("error"))
        self.assertEqual(exported["color_profile"], "sRGB")
        with Image.open(out) as im:
            self.assertEqual(im.info.get("icc_profile"), imaging.srgb_icc_bytes())
            self.assertEqual(im.getexif().get(0x0112, 1), 1)


class ColorProfileTests(unittest.TestCase):
    """色彩管理：读取原图配置 -> sRGB 工作 -> 按原配置导出。"""

    def _make(self, arr=None):
        if arr is None:
            arr = np.zeros((60, 80, 3), dtype=np.uint8)
            arr[..., 0], arr[..., 1], arr[..., 2] = 190, 110, 70
        return Image.fromarray(arr, "RGB")

    def test_short_profile_names(self):
        self.assertEqual(imaging._short_profile_name("sRGB IEC61966-2.1"), "sRGB")
        self.assertEqual(imaging._short_profile_name("Display P3"), "Display P3")
        self.assertEqual(imaging._short_profile_name("Adobe RGB (1998)"), "Adobe RGB")
        self.assertTrue(imaging._is_srgb_description("sRGB IEC61966-2.1"))
        self.assertFalse(imaging._is_srgb_description("Display P3"))

    def test_load_reads_icc_exif_dpi(self):
        tmp = tempfile.mkdtemp(prefix="lr_color_")
        self.addCleanup(shutil.rmtree, tmp, True)
        p = os.path.join(tmp, "icc.jpg")
        exif = Image.Exif()
        exif[0xA001] = 1
        self._make().save(p, "JPEG", quality=95, icc_profile=imaging.srgb_icc_bytes(), exif=exif, dpi=(300, 300))

        _img, color = imaging.load_image_with_color(p)
        self.assertTrue(color["has_icc"])
        self.assertEqual(color["display_name"], "sRGB")
        self.assertFalse(color["working_converted"])
        self.assertEqual(color["exif_color_space"], 1)
        self.assertEqual(color["icc"], imaging.srgb_icc_bytes())
        self.assertEqual(color["dpi"], (300.0, 300.0))

    def test_untagged_image_exports_with_srgb_icc(self):
        tmp = tempfile.mkdtemp(prefix="lr_color_")
        self.addCleanup(shutil.rmtree, tmp, True)
        p = os.path.join(tmp, "plain.jpg")
        self._make().save(p, "JPEG", quality=95)
        img, color = imaging.load_image_with_color(p)
        self.assertFalse(color["has_icc"])
        self.assertIn("未标记", color["display_name"])

        out = os.path.join(tmp, "out.png")
        imaging.save_image_with_color(img, out, "PNG", None, color)
        with Image.open(out) as im:
            self.assertEqual(im.info.get("icc_profile"), imaging.srgb_icc_bytes())

    def test_export_keeps_icc_resets_orientation_and_colorspace(self):
        tmp = tempfile.mkdtemp(prefix="lr_color_")
        self.addCleanup(shutil.rmtree, tmp, True)
        p = os.path.join(tmp, "rot.jpg")
        exif = Image.Exif()
        exif[0xA001] = 1
        exif[0x0112] = 6  # 旋转 90 度，读入时应转正
        self._make().save(p, "JPEG", quality=95, icc_profile=imaging.srgb_icc_bytes(), exif=exif)

        img, color = imaging.load_image_with_color(p)
        self.assertEqual(img.size, (60, 80))  # 已按 EXIF 方向转正
        out = os.path.join(tmp, "out.jpg")
        imaging.save_image_with_color(img, out, "JPEG", quality=92, color=color)
        with Image.open(out) as im:
            self.assertEqual(im.size, (60, 80))
            self.assertEqual(im.info.get("icc_profile"), imaging.srgb_icc_bytes())
            out_exif = im.getexif()
            self.assertEqual(out_exif.get(0x0112), 1)
            self.assertEqual(out_exif.get(0xA001), 1)

    def test_working_conversion_path_back_to_original_profile(self):
        """若工作图是从其他配置转到 sRGB，导出时转回原配置并嵌入原 ICC。

        这里用 sRGB 配置模拟“带配置的彩图”，验证 profileToProfile 双程不报错且像素接近。
        """
        arr = np.zeros((32, 32, 3), dtype=np.uint8)
        arr[..., 0], arr[..., 1], arr[..., 2] = 120, 160, 200
        src = Image.fromarray(arr, "RGB")
        color = {
            "icc": imaging.srgb_icc_bytes(),
            "has_icc": True,
            "display_name": "Display P3",
            "export_icc": imaging.srgb_icc_bytes(),
            "export_profile": "Display P3",
            "working_converted": True,
            "dpi": None,
            "exif": None,
        }
        tmp = tempfile.mkdtemp(prefix="lr_color_")
        self.addCleanup(shutil.rmtree, tmp, True)
        out = os.path.join(tmp, "conv.png")
        imaging.save_image_with_color(src, out, "PNG", None, color)
        with Image.open(out) as im:
            self.assertEqual(im.info.get("icc_profile"), imaging.srgb_icc_bytes())
            diff = np.abs(np.asarray(im.convert("RGB"), dtype=int) - arr.astype(int)).max()
            self.assertLessEqual(diff, 2)


if __name__ == "__main__":
    unittest.main()
