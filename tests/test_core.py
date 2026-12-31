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
from app.core import policy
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


def make_gradient_png_bytes(side: int, seed: int = 0) -> bytes:
    """生成带明显梯度的正方形 PNG 字节（指定任意边长）。"""
    xs = np.linspace(0, 1, side, dtype=np.float64)[None, :]
    ys = np.linspace(0, 1, side, dtype=np.float64)[:, None]
    arr = np.empty((side, side, 3), dtype=np.uint8)
    arr[..., 0] = np.clip(30 + 180 * xs + 20 * (seed % 3), 0, 255)
    arr[..., 1] = np.clip(200 - 140 * ys + 30 * (seed % 2), 0, 255)
    arr[..., 2] = np.clip(80 + 100 * (1 - xs) + 60 * ys, 0, 255)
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

    def setUp(self) -> None:
        providers_mod._reset_edit_size_cache()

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
        # 返回图尺寸就是模型实际返回的尺寸（64x64），不做额外缩放
        self.assertEqual(out.size, (64, 64))
        self.assertEqual(out.mode, "RGB")
        method, url, kw = provider.session.calls[0]
        self.assertEqual(url, "https://relay.example.com/v1/images/edits")
        self.assertIn("mask", kw["files"])
        self.assertIn("image", kw["files"])
        # 80px 裁剪期望请求边长 = clamp(align(80,64)=64, 512, 2048) = 512，不再写死 1024
        req_side = providers_mod._edit_request_side(80)
        self.assertEqual(req_side, 512)
        self.assertEqual(kw["data"]["size"], f"{req_side}x{req_side}")
        self.assertNotEqual(kw["data"]["size"], "1024x1024")
        self.assertEqual(kw["data"]["n"], "1")
        self.assertEqual(kw["data"]["model"], "gpt-image-1")
        self.assertIn("masked region", kw["data"]["prompt"])
        # 上传图、蒙版与 size 三者尺寸一致
        img_im = Image.open(io.BytesIO(kw["files"]["image"][1]))
        mask_im = Image.open(io.BytesIO(kw["files"]["mask"][1]))
        self.assertEqual(img_im.size, (req_side, req_side))
        self.assertEqual(mask_im.size, (req_side, req_side))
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
            FakeResponse(400, {"error": {"message": "prompt rejected by safety system"}}),
        ])
        with self.assertRaises(ProviderError) as ctx:
            provider.edit(make_synthetic_image(80, 80), np.ones((80, 80), dtype=bool), "instr", "desc")
        # 既非蒙版也非尺寸：不降级、不重试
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


# ---------------------------------------------------------------------------
# providers: 自适应请求尺寸与降级缓存
# ---------------------------------------------------------------------------

class AdaptiveEditSizeTests(unittest.TestCase):

    def setUp(self) -> None:
        providers_mod._reset_edit_size_cache()

    def _provider(self) -> RelayProvider:
        return RelayProvider("https://relay.example.com/v1/", "sk-test-key", "gpt-4o", "gpt-image-1")

    def _ok_png_response(self, side: int = 128) -> FakeResponse:
        png = make_gradient_png_bytes(side)
        return FakeResponse(200, {"data": [{"b64_json": base64.b64encode(png).decode("ascii")}]})

    @staticmethod
    def _mask(side: int) -> np.ndarray:
        mask = np.zeros((side, side), dtype=bool)
        mask[side // 4: side * 3 // 4, side // 4: side * 3 // 4] = True
        return mask

    def test_edit_request_side_rule(self):
        self.assertEqual(providers_mod._edit_request_side(80), 512)
        self.assertEqual(providers_mod._edit_request_side(300), 512)
        self.assertEqual(providers_mod._edit_request_side(600), 576)
        self.assertEqual(providers_mod._edit_request_side(1024), 1024)
        self.assertEqual(providers_mod._edit_request_side(1500), 1472)
        self.assertEqual(providers_mod._edit_request_side(3000), 2048)

    def test_edit_size_follows_crop_side_300_and_1500(self):
        for side, expected in ((300, 512), (1500, 1472)):
            providers_mod._reset_edit_size_cache()
            provider = self._provider()
            provider.session = FakeSession([self._ok_png_response(128)])
            crop = make_synthetic_image(side, side)
            out, mode_used = provider.edit(crop, self._mask(side), "instr", "desc")
            self.assertEqual(mode_used, "masked_edit")
            self.assertEqual(out.size, (128, 128))
            kw = provider.session.calls[0][2]
            self.assertEqual(kw["data"]["size"], f"{expected}x{expected}")
            self.assertNotEqual(kw["data"]["size"], "1024x1024")
            img_im = Image.open(io.BytesIO(kw["files"]["image"][1]))
            mask_im = Image.open(io.BytesIO(kw["files"]["mask"][1]))
            self.assertEqual(img_im.size, (expected, expected))
            self.assertEqual(mask_im.size, (expected, expected))

    def test_edit_400_size_degrades_to_auto_and_caches(self):
        provider = self._provider()
        provider.session = FakeSession([
            FakeResponse(400, {"error": {"message": "invalid size value"}}),
            self._ok_png_response(96),
        ])
        crop = make_synthetic_image(600, 600)
        out, mode_used = provider.edit(crop, self._mask(600), "instr", "desc")
        self.assertEqual(mode_used, "masked_edit")
        self.assertEqual(out.size, (96, 96))
        calls = provider.session.calls
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][2]["data"]["size"], "576x576")
        self.assertEqual(calls[1][2]["data"]["size"], "auto")
        # auto 仍按裁剪边长上传，蒙版保持存在
        self.assertIn("mask", calls[1][2]["files"])
        img_im = Image.open(io.BytesIO(calls[1][2]["files"]["image"][1]))
        self.assertEqual(img_im.size, (576, 576))

        # 第二次同 (base_url, model)：直接用缓存的 auto，不再浪费被拒的 native 请求
        provider.session = FakeSession([self._ok_png_response(64)])
        out2, mode2 = provider.edit(crop, self._mask(600), "instr", "desc")
        self.assertEqual(mode2, "masked_edit")
        self.assertEqual(out2.size, (64, 64))
        self.assertEqual(len(provider.session.calls), 1)
        self.assertEqual(provider.session.calls[0][2]["data"]["size"], "auto")

    def test_edit_400_size_degrades_auto_then_1024(self):
        provider = self._provider()
        provider.session = FakeSession([
            FakeResponse(400, {"error": {"message": "invalid size value"}}),
            FakeResponse(400, {"error": {"message": "unsupported resolution"}}),
            self._ok_png_response(72),
        ])
        crop = make_synthetic_image(1500, 1500)
        out, mode_used = provider.edit(crop, self._mask(1500), "instr", "desc")
        self.assertEqual(mode_used, "masked_edit")
        self.assertEqual(out.size, (72, 72))
        calls = provider.session.calls
        self.assertEqual([c[2]["data"]["size"] for c in calls],
                         ["1472x1472", "auto", "1024x1024"])
        img_im = Image.open(io.BytesIO(calls[2][2]["files"]["image"][1]))
        mask_im = Image.open(io.BytesIO(calls[2][2]["files"]["mask"][1]))
        self.assertEqual(img_im.size, (1024, 1024))
        self.assertEqual(mask_im.size, (1024, 1024))
        # 缓存 1024 档
        provider.session = FakeSession([self._ok_png_response(64)])
        provider.edit(crop, self._mask(1500), "instr", "desc")
        self.assertEqual(len(provider.session.calls), 1)
        self.assertEqual(provider.session.calls[0][2]["data"]["size"], "1024x1024")

    def test_edit_returns_model_output_size_unchanged(self):
        for out_side in (256, 900):
            providers_mod._reset_edit_size_cache()
            provider = self._provider()
            provider.session = FakeSession([self._ok_png_response(out_side)])
            crop = make_synthetic_image(80, 80)
            out, _mode = provider.edit(crop, self._mask(80), "instr", "desc")
            self.assertEqual(out.size, (out_side, out_side))
            self.assertEqual(out.mode, "RGB")

    def test_edit_size_rejection_keeps_mask_not_prompt_fallback(self):
        provider = self._provider()
        provider.session = FakeSession([
            FakeResponse(400, {"error": {"message": "unsupported image size"}}),
            self._ok_png_response(64),
        ])
        crop = make_synthetic_image(600, 600)
        _out, mode_used = provider.edit(crop, self._mask(600), "instr", "desc")
        self.assertEqual(mode_used, "masked_edit")
        calls = provider.session.calls
        self.assertEqual(len(calls), 2)
        self.assertIn("mask", calls[1][2]["files"])
        self.assertEqual(calls[1][2]["data"]["size"], "auto")

    def test_edit_mask_rejection_after_size_degrade(self):
        provider = self._provider()
        provider.session = FakeSession([
            FakeResponse(400, {"error": {"message": "invalid size value"}}),
            FakeResponse(400, {"error": {"message": "mask is not supported by this model"}}),
            self._ok_png_response(64),
        ])
        crop = make_synthetic_image(600, 600)
        _out, mode_used = provider.edit(crop, self._mask(600), "instr", "desc")
        self.assertEqual(mode_used, "prompt_only_fallback")
        calls = provider.session.calls
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][2]["data"]["size"], "576x576")
        self.assertEqual(calls[1][2]["data"]["size"], "auto")
        self.assertNotIn("mask", calls[2][2]["files"])
        self.assertEqual(calls[2][2]["data"]["size"], "auto")

    def test_edit_mask_400_then_size_400_continues_without_mask(self):
        provider = self._provider()
        provider.session = FakeSession([
            FakeResponse(400, {"error": {"message": "mask is not supported by this model"}}),
            FakeResponse(400, {"error": {"message": "invalid size value"}}),
            self._ok_png_response(64),
        ])
        crop = make_synthetic_image(600, 600)
        _out, mode_used = provider.edit(crop, self._mask(600), "instr", "desc")
        self.assertEqual(mode_used, "prompt_only_fallback")
        calls = provider.session.calls
        self.assertEqual(len(calls), 3)
        # 第 1 次带 mask + native；第 2 次立即无 mask + 同档 native；第 3 次无 mask + auto
        self.assertIn("mask", calls[0][2]["files"])
        self.assertEqual(calls[0][2]["data"]["size"], "576x576")
        self.assertNotIn("mask", calls[1][2]["files"])
        self.assertEqual(calls[1][2]["data"]["size"], "576x576")
        self.assertNotIn("mask", calls[2][2]["files"])
        self.assertEqual(calls[2][2]["data"]["size"], "auto")

        # 缓存后第二次调用：直接走无蒙版 + auto，仅 1 次请求
        provider.session = FakeSession([self._ok_png_response(48)])
        out2, mode2 = provider.edit(crop, self._mask(600), "instr", "desc")
        self.assertEqual(mode2, "prompt_only_fallback")
        self.assertEqual(out2.size, (48, 48))
        self.assertEqual(len(provider.session.calls), 1)
        only = provider.session.calls[0][2]
        self.assertNotIn("mask", only["files"])
        self.assertEqual(only["data"]["size"], "auto")

    def test_reset_edit_size_cache_renegotiates(self):
        provider = self._provider()
        provider.session = FakeSession([
            FakeResponse(400, {"error": {"message": "invalid size value"}}),
            self._ok_png_response(64),
        ])
        crop = make_synthetic_image(600, 600)
        provider.edit(crop, self._mask(600), "instr", "desc")
        providers_mod._reset_edit_size_cache()
        provider.session = FakeSession([
            FakeResponse(400, {"error": {"message": "invalid size value"}}),
            self._ok_png_response(64),
        ])
        provider.edit(crop, self._mask(600), "instr", "desc")
        calls = provider.session.calls
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][2]["data"]["size"], "576x576")
        self.assertEqual(calls[1][2]["data"]["size"], "auto")


# ---------------------------------------------------------------------------
# imaging: 分块规划、拼接
# ---------------------------------------------------------------------------

class TilePlanTests(unittest.TestCase):

    @staticmethod
    def _sparse_mask(side: int) -> np.ndarray:
        mask = np.zeros((side, side), dtype=bool)
        mask[side // 5: side // 5 + max(4, side // 10), side // 4: side // 4 + max(4, side // 10)] = True
        mask[side * 3 // 5: side * 3 // 5 + max(4, side // 12), side * 3 // 5: side * 3 // 5 + max(4, side // 12)] = True
        return mask

    def test_plan_single_tile_small_sizes(self):
        for side in (80, 320, 1024):
            mask = self._sparse_mask(side)
            tiles = imaging.plan_edit_tiles(side, mask)
            self.assertEqual(len(tiles), 1)
            tile = tiles[0]
            self.assertEqual(tile["core"], (0, 0, side, side))
            self.assertEqual(tile["window"], (0, 0, side, side))
            self.assertTrue(tile["needs_edit"])
            empty = imaging.plan_edit_tiles(side, np.zeros((side, side), dtype=bool))
            self.assertEqual(len(empty), 1)
            self.assertFalse(empty[0]["needs_edit"])

    def test_plan_invariants_large_sizes(self):
        for side in (1280, 2000, 3000, 4000):
            mask = self._sparse_mask(side)
            tiles = imaging.plan_edit_tiles(side, mask)
            self.assertGreaterEqual(len(tiles), 2)
            self.assertLessEqual(len(tiles), 4)
            total_area = 0
            for tile in tiles:
                x0, y0, x1, y1 = tile["core"]
                wx0, wy0, wx1, wy1 = tile["window"]
                self.assertTrue(0 <= x0 < x1 <= side and 0 <= y0 < y1 <= side)
                self.assertTrue(0 <= wx0 < wx1 <= side and 0 <= wy0 < wy1 <= side)
                self.assertEqual(wx1 - wx0, wy1 - wy0)
                self.assertGreaterEqual(wx1 - wx0, max(x1 - x0, y1 - y0))
                self.assertTrue(wx0 <= x0 and wx1 >= x1 and wy0 <= y0 and wy1 >= y1)
                expected = bool(mask[y0:y1, x0:x1].any())
                self.assertEqual(tile["needs_edit"], expected)
                total_area += (x1 - x0) * (y1 - y0)
            self.assertEqual(total_area, side * side)
            # 两两不交
            cores = [t["core"] for t in tiles]
            for i in range(len(cores)):
                for j in range(i + 1, len(cores)):
                    ax0, ay0, ax1, ay1 = cores[i]
                    bx0, by0, bx1, by1 = cores[j]
                    overlap_w = min(ax1, bx1) - max(ax0, bx0)
                    overlap_h = min(ay1, by1) - max(ay0, by0)
                    self.assertTrue(overlap_w <= 0 or overlap_h <= 0)

    def test_plan_small_mask_edits_few_tiles(self):
        side = 2000
        mask = np.zeros((side, side), dtype=bool)
        mask[1500:1540, 200:260] = True
        tiles = imaging.plan_edit_tiles(side, mask)
        self.assertEqual(len(tiles), 4)
        need = [t for t in tiles if t["needs_edit"]]
        self.assertEqual(len(need), 1)
        # 蒙版只落在左下（row=1,col=0）那一块
        self.assertEqual((need[0]["row"], need[0]["col"]), (1, 0))

    def test_plan_overlap_and_max_tiles(self):
        side = 2000
        mask = np.ones((side, side), dtype=bool)
        tiles = imaging.plan_edit_tiles(side, mask)
        for tile in tiles:
            x0, y0, x1, y1 = tile["core"]
            wx0, wy0, wx1, wy1 = tile["window"]
            core_side = x1 - x0
            # overlap 约为 cell 的 10%~15%
            self.assertGreaterEqual(tile["overlap"], int(core_side * 0.10))
            self.assertLessEqual(tile["overlap"], int(core_side * 0.15))
            self.assertEqual((wx1 - wx0, wy1 - wy0), (core_side + 2 * tile["overlap"],) * 2)

        for max_tiles in (1, 2):
            limited = imaging.plan_edit_tiles(side, mask, max_tiles=max_tiles)
            self.assertLessEqual(len(limited), max_tiles)
        with self.assertRaises(ValueError):
            imaging.plan_edit_tiles(0, mask)
        with self.assertRaises(ValueError):
            imaging.plan_edit_tiles(side, np.ones((10, 10), dtype=bool))


class ComposeCropTests(unittest.TestCase):

    def _crop(self, side: int = 1280) -> Image.Image:
        xs = np.linspace(0, 1, side, dtype=np.float64)[None, :]
        ys = np.linspace(0, 1, side, dtype=np.float64)[:, None]
        arr = np.empty((side, side, 3), dtype=np.float64)
        arr[..., 0] = 60 + 120 * xs + 20 * ys
        arr[..., 1] = 80 + 90 * ys + 15 * xs
        arr[..., 2] = 100 + 70 * (1 - xs) + 30 * ys
        return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")

    @staticmethod
    def _colored_tile(side: int, seed: int, base: tuple[int, int, int]) -> Image.Image:
        xs = np.linspace(0, 1, side, dtype=np.float64)[None, :]
        ys = np.linspace(0, 1, side, dtype=np.float64)[:, None]
        rng = np.random.default_rng(seed)
        arr = np.empty((side, side, 3), dtype=np.float64)
        arr[..., 0] = base[0] + 70 * xs + 30 * ys
        arr[..., 1] = base[1] + 60 * (1 - xs) + 40 * ys
        arr[..., 2] = base[2] + 50 * xs * ys + 30 * (1 - ys)
        arr = np.clip(arr + rng.normal(0, 4, size=arr.shape), 0, 255).astype(np.uint8)
        return Image.fromarray(arr, mode="RGB")

    def test_compose_preserves_unedited_pixels(self):
        side = 1280
        crop = self._crop(side)
        mask = np.zeros((side, side), dtype=bool)
        mask[200:260, 200:260] = True
        tiles = imaging.plan_edit_tiles(side, mask)
        gen_img = Image.open(io.BytesIO(make_gradient_png_bytes(500))).convert("RGB")
        out = imaging.compose_generated_crop(crop, mask, tiles, {0: gen_img})
        self.assertEqual(out.size, (side, side))
        self.assertEqual(out.mode, "RGB")
        orig_arr = np.asarray(crop)
        out_arr = np.asarray(out)
        x0, y0, x1, y1 = tiles[0]["core"]
        outside = np.ones((side, side), dtype=bool)
        outside[y0:y1, x0:x1] = False
        # 未生成块的像素与原 crop 逐位相等
        self.assertTrue(np.array_equal(out_arr[outside], orig_arr[outside]))
        # 生成块 core 内发生明显变化（非全同）
        self.assertTrue(np.any(out_arr[y0:y1, x0:x1] != orig_arr[y0:y1, x0:x1]))

    def test_compose_masked_core_pixels_come_from_generated(self):
        side = 1280
        crop = self._crop(side)
        mask = np.zeros((side, side), dtype=bool)
        mask[260:300, 240:300] = True
        tiles = imaging.plan_edit_tiles(side, mask)
        tile0 = tiles[0]
        wx0, wy0, wx1, wy1 = tile0["window"]
        result_img = self._colored_tile(400, 3, (40, 180, 90))
        out = imaging.compose_generated_crop(crop, mask, tiles, {0: result_img})

        # 手动复算 tile0 局部对齐后的值，蒙版像素应取全权重生成结果
        orig = np.asarray(crop, dtype=np.float64)
        gen = np.asarray(result_img.resize((wx1 - wx0, wy1 - wy0), Image.LANCZOS), dtype=np.float64)
        adjusted = imaging.harmonize_colors(gen, orig[wy0:wy1, wx0:wx1], mask[wy0:wy1, wx0:wx1])
        out_arr = np.asarray(out)
        ys, xs = np.where(mask)
        for y, x in list(zip(ys, xs))[::37]:
            expected = np.clip(np.rint(adjusted[y - wy0, x - wx0]), 0, 255).astype(np.int32)
            self.assertTrue(np.array_equal(out_arr[y, x].astype(np.int32), expected))
        masked_out = out_arr[mask]
        masked_orig = np.asarray(crop)[mask]
        self.assertFalse(np.array_equal(masked_out, masked_orig))

    def test_compose_seams_smooth_and_no_holes(self):
        side = 1280
        crop = self._crop(side)
        mask = np.zeros((side, side), dtype=bool)
        tiles = imaging.plan_edit_tiles(side, mask)
        bases = [(200, 60, 60), (50, 190, 70), (50, 70, 200), (190, 180, 40)]
        results = {
            t["index"]: self._colored_tile(256, t["index"], bases[t["index"] % 4])
            for t in tiles
        }
        out = imaging.compose_generated_crop(crop, mask, tiles, results)
        out_arr = np.asarray(out, dtype=np.int32)
        self.assertEqual(out.size, (side, side))
        # 无纯黑空洞
        self.assertEqual(int((out_arr.sum(axis=2) == 0).sum()), 0)
        self.assertGreater(float(out_arr.mean()), 20.0)
        # 相邻像素差平滑（不存在硬拼缝）
        dy = np.abs(np.diff(out_arr, axis=0)).max()
        dx = np.abs(np.diff(out_arr, axis=1)).max()
        self.assertLessEqual(int(max(dy, dx)), 30)

    def test_compose_symmetric_seam_across_mask_boundary(self):
        side = 1280
        mask = np.zeros((side, side), dtype=bool)
        mask[520:760, 520:760] = True
        tiles = imaging.plan_edit_tiles(side, mask)
        self.assertEqual(len(tiles), 4)
        base_crop = self._crop(side)
        marker = np.array([0, 255, 255], dtype=np.uint8)
        marked = np.asarray(base_crop).copy()
        marked[mask] = marker
        crop = Image.fromarray(marked, mode="RGB")
        bases = [(230, 40, 40), (40, 230, 40), (40, 40, 230), (230, 220, 40)]
        results = {
            t["index"]: self._colored_tile(300, 5 + t["index"], bases[t["index"] % 4])
            for t in tiles
        }
        out = imaging.compose_generated_crop(crop, mask, tiles, results)
        out_arr = np.asarray(out)

        # (a) 公共边两侧相邻像素差小：中心蒙版内竖/横缝平滑，全边也无突变硬缝
        as_int = out_arr.astype(np.int32)
        seam_x = np.abs(as_int[520:760, 640] - as_int[520:760, 639]).max()
        seam_y = np.abs(as_int[640, 520:760] - as_int[639, 520:760]).max()
        self.assertLessEqual(int(max(seam_x, seam_y)), 12)
        full_seam_x = np.abs(as_int[:, 640] - as_int[:, 639]).max()
        full_seam_y = np.abs(as_int[640, :] - as_int[639, :]).max()
        self.assertLessEqual(int(max(full_seam_x, full_seam_y)), 25)

        # (b) 边界带内属于蒙版的像素无原图泄漏（不是标记色，全部来自生成结果混合）
        feather_w = max(1, max(t["overlap"] for t in tiles) // 2)
        band = np.zeros((side, side), dtype=bool)
        for t in tiles:
            x0, y0, x1, y1 = t["core"]
            band[y0:y0 + feather_w, x0:x1] = True
            band[y1 - feather_w:y1, x0:x1] = True
            band[y0:y1, x0:x0 + feather_w] = True
            band[y0:y1, x1 - feather_w:x1] = True
        band_mask = mask & band
        self.assertTrue(band_mask.any())
        leaked = np.all(out_arr[band_mask] == marker, axis=-1)
        self.assertFalse(bool(leaked.any()))
        # 公共边 0.5/0.5 对齐：以中心竖缝上下两块的手工混合值核对（各自生成场各占 0.5）
        t0, t1 = tiles[0], tiles[1]
        orig_arr = marked.astype(np.float64)
        adj_by_index = {}
        for t in (t0, t1):
            wx0, wy0, wx1, wy1 = t["window"]
            g = np.asarray(
                results[t["index"]].resize((wx1 - wx0, wy1 - wy0), Image.LANCZOS),
                dtype=np.float64,
            )
            adj_by_index[t["index"]] = imaging.harmonize_colors(
                g, orig_arr[wy0:wy1, wx0:wx1], mask[wy0:wy1, wx0:wx1]
            )
        y_pick = 560  # 蒙版内、靠近中心竖缝但避开四块交角
        x0w, y0w, _, _ = t0["window"]
        x1w, y1w, _, _ = t1["window"]
        v0 = adj_by_index[0][y_pick - y0w, 639 - x0w]
        v1 = adj_by_index[1][y_pick - y1w, 639 - x1w]
        expect = np.clip(np.rint(0.5 * v0 + 0.5 * v1), 0, 255).astype(np.int32)
        self.assertTrue(np.array_equal(out_arr[y_pick, 639].astype(np.int32), expect))
        # 相邻像素（tile1 左边界）同样 0.5/0.5 对称
        v0b = adj_by_index[0][y_pick - y0w, 640 - x0w]
        v1b = adj_by_index[1][y_pick - y1w, 640 - x1w]
        expect_b = np.clip(np.rint(0.5 * v0b + 0.5 * v1b), 0, 255).astype(np.int32)
        self.assertTrue(np.array_equal(out_arr[y_pick, 640].astype(np.int32), expect_b))

        # 与处理顺序无关
        out_rev = imaging.compose_generated_crop(crop, mask, list(reversed(tiles)), results)
        self.assertTrue(np.array_equal(out_arr, np.asarray(out_rev)))

    def test_compose_unpaired_core_mask_boundary_keeps_generated(self):
        side = 1280
        mask = np.zeros((side, side), dtype=bool)
        mask[520:760, 520:760] = True
        tiles = imaging.plan_edit_tiles(side, mask)
        marker = np.array([0, 255, 255], dtype=np.uint8)
        marked = np.asarray(self._crop(side)).copy()
        marked[mask] = marker
        crop = Image.fromarray(marked, mode="RGB")
        result0 = self._colored_tile(300, 9, (230, 40, 40))

        # 只生成左上块：其右/下 core 边界带内的蒙版像素仍必须取本块生成值
        out = imaging.compose_generated_crop(crop, mask, tiles, {0: result0})
        out_arr = np.asarray(out)
        tile0 = tiles[0]
        wx0, wy0, wx1, wy1 = tile0["window"]
        orig_arr = marked.astype(np.float64)
        gen = np.asarray(
            result0.resize((wx1 - wx0, wy1 - wy0), Image.LANCZOS), dtype=np.float64
        )
        adjusted = imaging.harmonize_colors(gen, orig_arr[wy0:wy1, wx0:wx1], mask[wy0:wy1, wx0:wx1])
        # (600, 639) 位于 tile0 core 右边界（d=0）且属于蒙版
        expected = np.clip(np.rint(adjusted[600 - wy0, 639 - wx0]), 0, 255).astype(np.int32)
        self.assertTrue(np.array_equal(out_arr[600, 639].astype(np.int32), expected))
        self.assertFalse(np.array_equal(out_arr[600, 639], marker))
        # (639, 600) 位于 tile0 core 下边界（d=0）且属于蒙版
        expected2 = np.clip(np.rint(adjusted[639 - wy0, 600 - wx0]), 0, 255).astype(np.int32)
        self.assertTrue(np.array_equal(out_arr[639, 600].astype(np.int32), expected2))
        # 未生成的邻块区域保持原像素
        self.assertTrue(np.array_equal(
            out_arr[tile0["core"][3]:, :], np.asarray(crop)[tile0["core"][3]:, :]
        ))

    def test_compose_seq_results_repeatable(self):
        side = 1280
        crop = self._crop(side)
        mask = np.zeros((side, side), dtype=bool)
        mask[60:120, 60:120] = True
        mask[900:960, 900:960] = True
        tiles = imaging.plan_edit_tiles(side, mask)
        img0 = self._colored_tile(160, 1, (80, 120, 200))
        img2 = self._colored_tile(160, 2, (200, 100, 80))
        a = np.asarray(imaging.compose_generated_crop(crop, mask, tiles, [img0, None, img2, None]))
        b = np.asarray(imaging.compose_generated_crop(crop, mask, tiles, {0: img0, 2: img2}))
        c = np.asarray(imaging.compose_generated_crop(crop, mask, tiles, {0: img0, 2: img2}))
        self.assertTrue(np.array_equal(a, b))
        self.assertTrue(np.array_equal(b, c))


# ---------------------------------------------------------------------------
# bridge: 多块编排端到端
# ---------------------------------------------------------------------------

class ScriptedEditProvider:
    """离线假提供方：记录调用并返回带梯度的同尺寸生成图。"""

    def __init__(self, mode: str = "masked_edit", fail_on_call: int = -1):
        self.mode = mode
        self.fail_on_call = fail_on_call
        self.calls = []

    def edit(self, crop_pil, mask_crop_bool, instruction, description=""):
        self.calls.append((tuple(crop_pil.size), tuple(np.asarray(mask_crop_bool).shape),
                           bool(np.asarray(mask_crop_bool).any())))
        if self.fail_on_call >= 0 and len(self.calls) - 1 == self.fail_on_call:
            raise ProviderError("模拟生成失败")
        return self._gen(crop_pil), self.mode

    @staticmethod
    def _gen(crop_pil: Image.Image) -> Image.Image:
        w, h = crop_pil.size
        xs = np.linspace(0, 1, w, dtype=np.float64)[None, :]
        ys = np.linspace(0, 1, h, dtype=np.float64)[:, None]
        arr = np.empty((h, w, 3), dtype=np.float64)
        arr[..., 0] = 60 + 150 * xs + 30 * ys
        arr[..., 1] = 200 - 120 * ys + 40 * xs
        arr[..., 2] = 30 + 100 * (1 - xs) + 80 * ys
        return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")


class BridgeTilesTests(TempHomeCase):

    def setUp(self) -> None:
        super().setUp()
        self.api = Api()
        self.provider = ScriptedEditProvider()
        self.api.provider_factory = lambda cfg: self.provider

    def test_generate_multi_tile_preserves_outside_pixels(self):
        orig = make_synthetic_image(1600, 1600)
        orig_arr = np.asarray(orig)
        orig_id = self.api._store_image(orig, "big.png", {"parent_id": None, "label": "原图"})
        spec = {"bbox": [0.1, 0.1, 0.9, 0.9], "strokes": [], "feather": 0.012}
        mask = imaging.rasterize_mask(orig.size, spec)
        res = self.api.generate(orig_id, "大图修复", "instr", spec)
        self.assertTrue(res["ok"], res.get("error"))
        result = res["result"]
        self.assertEqual(result["mode_used"], "masked_edit")
        self.assertEqual(result["tiles"], 4)
        self.assertEqual(result["crop_side"], 1280)
        self.assertIn("4 块", result["note"])
        self.assertEqual(len(self.provider.calls), 4)
        for call in self.provider.calls:
            self.assertTrue(call[2])
        new_id = result["image"]["id"]
        self.assertEqual(self.api.meta[new_id]["tiles"], 4)
        new_arr = np.asarray(self.api.images[new_id])
        # 蒙版外逐位相等、蒙版内确实变化
        self.assertTrue(np.array_equal(new_arr[~mask], orig_arr[~mask]))
        self.assertFalse(np.array_equal(new_arr[mask], orig_arr[mask]))

    def test_generate_single_tile_calls_once_and_old_note(self):
        orig = make_synthetic_image(320, 240)
        orig_id = self.api._store_image(orig, "small.png", {"parent_id": None, "label": "原图"})
        spec = {"bbox": [0.4, 0.4, 0.7, 0.7], "strokes": [], "feather": 0.012}
        res = self.api.generate(orig_id, "小幅修复", "instr", spec)
        self.assertTrue(res["ok"], res.get("error"))
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual(res["result"]["tiles"], 1)
        self.assertEqual(res["result"]["note"], "已调用中转站图像编辑接口")
        self.assertNotIn("块", res["result"]["note"])

    def test_generate_only_needed_tile_calls_once(self):
        orig = make_synthetic_image(320, 240)
        orig_id = self.api._store_image(orig, "small.png", {"parent_id": None, "label": "原图"})
        spec = {"bbox": [0.4, 0.4, 0.7, 0.7], "strokes": [], "feather": 0.012}

        def fake_plan(side, mask_crop, max_side=1024, max_tiles=4):
            x1 = side // 2
            y1 = side // 2
            return [
                {"index": 0, "row": 0, "col": 0, "core": (0, 0, x1, y1),
                 "window": (0, 0, side, side), "overlap": 8, "needs_edit": True},
                {"index": 1, "row": 0, "col": 1, "core": (x1, 0, side, y1),
                 "window": (0, 0, side, side), "overlap": 8, "needs_edit": False},
                {"index": 2, "row": 1, "col": 0, "core": (0, y1, x1, side),
                 "window": (0, 0, side, side), "overlap": 8, "needs_edit": False},
                {"index": 3, "row": 1, "col": 1, "core": (x1, y1, side, side),
                 "window": (0, 0, side, side), "overlap": 8, "needs_edit": False},
            ]

        with mock.patch.object(imaging, "plan_edit_tiles", side_effect=fake_plan):
            res = self.api.generate(orig_id, "小蒙版", "instr", spec)
        self.assertTrue(res["ok"], res.get("error"))
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual(res["result"]["tiles"], 1)

    def test_generate_tile_failure_returns_chinese_error_without_partial(self):
        orig = make_synthetic_image(1600, 1600)
        orig_id = self.api._store_image(orig, "big.png", {"parent_id": None, "label": "原图"})
        self.provider = ScriptedEditProvider(fail_on_call=1)
        spec = {"bbox": [0.1, 0.1, 0.9, 0.9], "strokes": [], "feather": 0.012}
        res = self.api.generate(orig_id, "大图修复", "instr", spec)
        self.assertFalse(res["ok"])
        self.assertIn("分块重绘", res["error"])
        self.assertIn("模拟生成失败", res["error"])
        self.assertEqual(len(self.api.images), 1)
        self.assertEqual(self.api.repair_counter, 0)


# ---------------------------------------------------------------------------
# 原图保护规范（docs/ai_local_regeneration_protection.md）
# ---------------------------------------------------------------------------

P3_ICM_PATH = r"C:\Windows\System32\spool\drivers\color\TPLCD_1659_DisplayP3.icm"


class ProtectionPolicyTests(TempHomeCase):
    """每次 AI 调用带约束、蒙版外零差异门禁、导出重读逐像素校验。"""

    def setUp(self) -> None:
        super().setUp()
        self.api = Api()
        self.api.provider_factory = lambda cfg: DemoProvider()
        self.orig = make_synthetic_image()
        self.mask_spec = {"bbox": [0.4, 0.4, 0.7, 0.7], "strokes": [], "feather": 0.012}

    def _load(self, img=None, name="orig.png", save_kwargs=None):
        path = os.path.join(self.tmp, name)
        (img or self.orig).save(path, "PNG", **(save_kwargs or {}))
        res = self.api.load_image_path(path)
        self.assertTrue(res["ok"], res.get("error"))
        return res["image"]["id"], path

    def test_policy_has_20_rules_and_constraint_helpers_idempotent(self):
        self.assertEqual(len(policy.RULES), 20)
        self.assertIn("选区外差异像素数量必须为 0", policy.rule(18))
        once = policy.with_edit_constraints("do it")
        self.assertIn(policy.EDIT_PROMPT_CONSTRAINTS_EN, once)
        self.assertEqual(policy.with_edit_constraints(once), once)
        analyse = policy.with_analyze_constraints("sys")
        self.assertIn(policy.ANALYZE_PROMPT_CONSTRAINTS_ZH, analyse)
        self.assertEqual(policy.with_analyze_constraints(analyse), analyse)

    def test_every_analyze_request_carries_policy_constraints(self):
        providers_mod._reset_edit_size_cache()
        provider = RelayProvider("https://relay.example.com/v1/", "sk-test-key", "gpt-4o", "gpt-image-1")
        content = json.dumps({
            "issue_type": "色块溢出", "region_text": "右下角", "bbox": [0.4, 0.4, 0.7, 0.7],
            "interpretation": "右下角颜色溢出", "repair_instruction": "Fix the masked region only.",
        }, ensure_ascii=False)
        provider.session = FakeSession([chat_json_response(content)])
        provider.analyze(self.orig, "右下角颜色溢出")
        system_msg = provider.session.calls[0][2]["json"]["messages"][0]["content"]
        self.assertIn(policy.ANALYZE_PROMPT_CONSTRAINTS_ZH, system_msg)

    def test_every_edit_request_carries_policy_constraints(self):
        providers_mod._reset_edit_size_cache()
        provider = RelayProvider("https://relay.example.com/v1/", "sk-test-key", "gpt-4o", "gpt-image-1")
        png = make_edit_png_bytes(64)
        ok_resp = FakeResponse(200, {"data": [{"b64_json": base64.b64encode(png).decode("ascii")}]})
        crop = make_synthetic_image(80, 80)
        mask = np.zeros((80, 80), dtype=bool)
        mask[20:60, 20:60] = True

        # 带蒙版的常规路径
        provider.session = FakeSession([ok_resp])
        provider.edit(crop, mask, "Repair the masked region only.", "desc")
        prompt = provider.session.calls[0][2]["data"]["prompt"]
        self.assertIn(policy.EDIT_PROMPT_CONSTRAINTS_EN, prompt)

        # 中转站不支持蒙版时的纯提示词退化路径也必须带约束
        providers_mod._reset_edit_size_cache()
        reject_mask = FakeResponse(400, {"error": {"message": "mask is not supported for this model"}})
        provider.session = FakeSession([reject_mask, ok_resp])
        _out, mode_used = provider.edit(crop, mask, "Repair the masked region only.", "desc")
        self.assertEqual(mode_used, "prompt_only_fallback")
        self.assertEqual(len(provider.session.calls), 2)
        self.assertIn(policy.EDIT_PROMPT_CONSTRAINTS_EN, provider.session.calls[1][2]["data"]["prompt"])

    def test_diff_report_zero_tolerance(self):
        a = np.zeros((10, 10, 3), dtype=np.uint8)
        b = a.copy()
        mask = np.zeros((10, 10), dtype=bool)
        mask[2:5, 2:5] = True
        b[mask] = (10, 20, 30)
        ok = imaging.diff_report(a, b, mask)
        self.assertTrue(ok["passed"])
        self.assertEqual(ok["outside_changed_pixels"], 0)
        self.assertEqual(ok["outside_max_abs_diff"], 0)
        self.assertEqual(ok["inside_changed_pixels"], 9)
        # 蒙版外哪怕 1 个像素、1 个色阶也不通过
        b[0, 0, 1] = 1
        bad = imaging.diff_report(a, b, mask)
        self.assertFalse(bad["passed"])
        self.assertEqual(bad["outside_changed_pixels"], 1)
        self.assertEqual(bad["outside_max_abs_diff"], 1)

    def test_generate_protection_gate_and_report(self):
        oid, _ = self._load()
        res = self.api.generate(oid, "d", "i", self.mask_spec)
        self.assertTrue(res["ok"], res.get("error"))
        prot = res["result"]["protection"]
        self.assertEqual(prot["outside_changed_pixels"], 0)
        self.assertEqual(prot["outside_max_abs_diff"], 0)
        self.assertGreater(prot["inside_changed_pixels"], 0)
        self.assertTrue(prot["raw_space_preserved"])
        self.assertEqual(prot["policy"], policy.POLICY_DOC)
        self.assertEqual(self.api.meta[res["result"]["image"]["id"]]["protection"], prot)

    def test_export_png_verification_passes_and_jpeg_flagged(self):
        oid, _ = self._load(save_kwargs={"icc_profile": imaging.srgb_icc_bytes()})
        rid = self.api.generate(oid, "d", "i", self.mask_spec)["result"]["image"]["id"]

        png_path = os.path.join(self.tmp, "master.png")
        r = self.api.export_image_path(rid, png_path, "png")
        self.assertTrue(r["ok"], r.get("error"))
        v = r["verification"]
        self.assertTrue(v["passed"], v)
        self.assertTrue(v["lossless_master"])
        self.assertEqual(v["outside_changed_pixels"], 0)
        self.assertEqual(v["outside_max_abs_diff"], 0)
        self.assertGreater(v["inside_changed_pixels"], 0)
        self.assertTrue(v["icc_identical"])
        self.assertEqual(v["reasons"], [])

        jpg_path = os.path.join(self.tmp, "share.jpg")
        r2 = self.api.export_image_path(rid, jpg_path, "jpeg", 90)
        self.assertTrue(r2["ok"], r2.get("error"))
        v2 = r2["verification"]
        self.assertFalse(v2["passed"])
        self.assertFalse(v2["lossless_master"])
        self.assertTrue(v2["reasons"])

    @unittest.skipUnless(os.path.isfile(P3_ICM_PATH), "本机没有 Display P3 色彩配置文件")
    def test_wide_gamut_source_keeps_original_icc_space_and_pixel_identity(self):
        with open(P3_ICM_PATH, "rb") as fh:
            p3_icc = fh.read()
        orig_arr = np.asarray(self.orig).copy()
        oid, _ = self._load(save_kwargs={"icc_profile": p3_icc}, name="p3.png")
        self.assertEqual(self.api.meta[oid]["color"]["display_name"], "Display P3")
        self.assertTrue(self.api.meta[oid]["color"]["working_converted"])
        # 原生像素副本是原 P3 空间数值，不是 sRGB 工作图
        self.assertTrue(np.array_equal(self.api.raw[oid], orig_arr))

        res = self.api.generate(oid, "d", "i", self.mask_spec)
        self.assertTrue(res["ok"], res.get("error"))
        self.assertTrue(res["result"]["protection"]["raw_space_preserved"])
        rid = res["result"]["image"]["id"]
        mask = imaging.rasterize_mask(self.orig.size, self.mask_spec)
        raw_out = self.api.raw[rid]
        self.assertTrue(np.array_equal(raw_out[~mask], orig_arr[~mask]))
        self.assertFalse(np.array_equal(raw_out[mask], orig_arr[mask]))

        out_path = os.path.join(self.tmp, "p3_master.png")
        r = self.api.export_image_path(rid, out_path, "png")
        self.assertTrue(r["ok"], r.get("error"))
        v = r["verification"]
        self.assertTrue(v["passed"], v)
        self.assertEqual(v["outside_changed_pixels"], 0)
        self.assertEqual(v["outside_max_abs_diff"], 0)
        self.assertTrue(v["icc_identical"])
        with Image.open(out_path) as im:
            self.assertEqual(im.info.get("icc_profile"), p3_icc)
            self.assertTrue(np.array_equal(np.asarray(im)[~mask], orig_arr[~mask]))

    def test_exif_rotated_source_is_reported_not_preserved(self):
        exif = Image.Exif()
        exif[0x0112] = 6
        exif[0xA001] = 1
        path = os.path.join(self.tmp, "rot.jpg")
        self.orig.save(path, "JPEG", quality=95, exif=exif, icc_profile=imaging.srgb_icc_bytes())
        loaded = self.api.load_image_path(path)
        self.assertTrue(loaded["ok"], loaded.get("error"))
        oid = loaded["image"]["id"]
        self.assertNotIn(oid, self.api.raw)
        res = self.api.generate(oid, "d", "i", self.mask_spec)
        self.assertTrue(res["ok"], res.get("error"))
        self.assertFalse(res["result"]["protection"]["raw_space_preserved"])
        rid = res["result"]["image"]["id"]
        out_path = os.path.join(self.tmp, "rot_out.png")
        r = self.api.export_image_path(rid, out_path, "png")
        self.assertTrue(r["ok"], r.get("error"))
        v = r["verification"]
        self.assertFalse(v["passed"])
        self.assertTrue(any("EXIF" in reason for reason in v["reasons"]))

    def test_chained_versions_accumulate_write_mask(self):
        oid, _ = self._load()
        first = self.api.generate(oid, "d", "i", self.mask_spec)["result"]["image"]["id"]
        second_spec = {"bbox": [0.1, 0.1, 0.3, 0.3], "strokes": [], "feather": 0.012}
        second = self.api.generate(first, "d", "i", second_spec)["result"]["image"]["id"]
        m1 = imaging.rasterize_mask(self.orig.size, self.mask_spec)
        m2 = imaging.rasterize_mask(self.orig.size, second_spec)
        self.assertTrue(np.array_equal(self.api.write_masks[second], m1 | m2))
        self.assertEqual(self.api.root_of[second], oid)
        out_path = os.path.join(self.tmp, "chain.png")
        r = self.api.export_image_path(second, out_path, "png")
        self.assertTrue(r["ok"], r.get("error"))
        self.assertTrue(r["verification"]["passed"], r["verification"])


# ---------------------------------------------------------------------------
# 编辑层（docs/edit_layers_spec.md）
# ---------------------------------------------------------------------------

class CompositeEditsTests(unittest.TestCase):

    def test_composite_no_edits_bitwise_equal(self):
        orig = make_synthetic_image()
        out = imaging.composite_edits(orig, [])
        self.assertEqual(out.mode, "RGB")
        self.assertEqual(out.size, orig.size)
        self.assertTrue(np.array_equal(np.asarray(out), np.asarray(orig)))

    def test_compute_patch_matches_blend_back(self):
        orig = make_synthetic_image()
        mask = imaging.rasterize_mask(orig.size, {"bbox": [0.35, 0.4, 0.7, 0.75], "strokes": []})
        crop = imaging.make_edit_crop(orig, mask, [0.35, 0.4, 0.7, 0.75])
        side = crop["size"][0]
        rng = np.random.default_rng(5)
        gen = Image.fromarray(rng.integers(0, 256, size=(side, side, 3), dtype=np.uint8), "RGB")
        x0, y0, x1, y1 = crop["crop_box"]
        for color_match in (False, True):
            for poisson in (False, True):
                patch = imaging.compute_patch(
                    orig, gen, crop["crop_box"], mask, 0.02,
                    color_match=color_match, poisson=poisson,
                )
                self.assertEqual(tuple(patch["bbox"]), (x0, y0, x1, y1))
                self.assertEqual(patch["rgb"].dtype, np.float32)
                self.assertEqual(patch["alpha"].dtype, np.float32)
                self.assertEqual(patch["rgb"].shape, (y1 - y0, x1 - x0, 3))
                self.assertEqual(patch["alpha"].shape, (y1 - y0, x1 - x0))
                blend = imaging.blend_back(
                    orig, gen, crop["crop_box"], mask, 0.02,
                    color_match=color_match, poisson=poisson,
                )
                comp = imaging.composite_edits(orig, [patch])
                diff = np.abs(
                    np.asarray(blend, dtype=np.int16) - np.asarray(comp, dtype=np.int16)
                ).max()
                self.assertLessEqual(int(diff), 1)
                self.assertTrue(np.array_equal(
                    np.asarray(comp)[~mask], np.asarray(orig)[~mask]
                ))


class ColorEditProvider:
    """离线可编程提供方：返回纯色生成图并记录每次调用的裁剪块。"""

    def __init__(self, color=(200, 40, 40), mode: str = "masked_edit", fail_on_call: int = -1):
        self.color = tuple(color)
        self.mode = mode
        self.fail_on_call = fail_on_call
        self.calls: list[dict] = []

    def edit(self, crop_pil, mask_crop_bool, instruction, description=""):
        idx = len(self.calls)
        self.calls.append({
            "size": crop_pil.size,
            "crop": crop_pil.copy(),
            "instruction": instruction,
            "description": description,
            "mask_any": bool(np.asarray(mask_crop_bool).any()),
        })
        if self.fail_on_call >= 0 and idx == self.fail_on_call:
            raise ProviderError("模拟生成失败")
        return Image.new("RGB", crop_pil.size, self.color), self.mode


class EditLayersBridgeTests(TempHomeCase):

    def setUp(self) -> None:
        super().setUp()
        self.api = Api()
        self.provider = ColorEditProvider()
        self.api.provider_factory = lambda cfg: self.provider
        self.orig = make_synthetic_image()
        path = os.path.join(self.tmp, "orig.png")
        self.orig.save(path, "PNG")
        loaded = self.api.load_image_path(path)
        self.assertTrue(loaded["ok"], loaded.get("error"))
        self.orig_id = loaded["image"]["id"]

    def _gen(self, spec, image_id=None, color=None, instruction="instr", description="desc", **kw):
        if color is not None:
            self.provider.color = tuple(color)
        return self.api.generate(
            image_id or self.orig_id, description, instruction, spec, **kw
        )

    def test_original_marked_locked_and_image_info_fields(self):
        info = self.api.get_image(self.orig_id)["image"]
        self.assertTrue(info["locked"])
        self.assertTrue(info["is_original"])
        self.assertIsNone(info["edit_id"])
        self.assertEqual(info["root_id"], self.orig_id)
        meta = self.api.meta[self.orig_id]
        self.assertEqual(meta["edit_ids"], [])
        self.assertEqual(meta["root_id"], self.orig_id)
        self.assertEqual(self.api.root_of[self.orig_id], self.orig_id)
        self.assertEqual(self.api.latest_by_root[self.orig_id], self.orig_id)

        imported = self.api.import_image_dataurl(to_data_url(make_synthetic_image(64, 48)), "d.png")
        self.assertTrue(imported["ok"], imported.get("error"))
        iid = imported["image"]["id"]
        self.assertTrue(imported["image"]["locked"])
        self.assertTrue(imported["image"]["is_original"])
        self.assertEqual(self.api.meta[iid]["edit_ids"], [])
        self.assertEqual(self.api.root_of[iid], iid)
        self.assertEqual(self.api.latest_by_root[iid], iid)

    def test_two_generates_record_layers_and_list_edits(self):
        spec1 = {"bbox": [0.05, 0.05, 0.3, 0.35], "strokes": [], "feather": 0.012}
        spec2 = {"bbox": [0.6, 0.6, 0.85, 0.85], "strokes": [], "feather": 0.02}
        r1 = self._gen(spec1, color=(220, 40, 40), instruction="i1", description="d1")
        self.assertTrue(r1["ok"], r1.get("error"))
        self.assertEqual(r1["result"]["edit_id"], "edit_001")
        self.assertEqual(r1["result"]["overlaps"], [])
        v1 = r1["result"]["image"]["id"]
        r2 = self._gen(spec2, image_id=v1, color=(40, 220, 40), instruction="i2", description="d2")
        self.assertTrue(r2["ok"], r2.get("error"))
        self.assertEqual(r2["result"]["edit_id"], "edit_002")
        self.assertEqual(r2["result"]["overlaps"], [])
        v2 = r2["result"]["image"]["id"]

        listed = self.api.list_edits(v2)
        self.assertTrue(listed["ok"], listed.get("error"))
        self.assertEqual(listed["root_id"], self.orig_id)
        self.assertEqual(listed["original"]["id"], self.orig_id)
        self.assertTrue(listed["original"]["locked"])
        self.assertEqual(listed["original"]["width"], 320)
        self.assertEqual(listed["original"]["height"], 240)
        self.assertEqual([e["order"] for e in listed["edits"]], [1, 2])
        self.assertEqual([e["label"] for e in listed["edits"]], ["修复 1", "修复 2"])
        self.assertTrue(all(e["enabled"] for e in listed["edits"]))
        self.assertTrue(all(e["needs_review"] is False for e in listed["edits"]))
        self.assertEqual(listed["edits"][0]["instruction"], "i1")
        self.assertEqual(listed["edits"][1]["feather"], 0.02)
        self.assertEqual(listed["edits"][0]["mode_used"], "masked_edit")
        for e in listed["edits"]:
            self.assertEqual(len(e["bbox_px"]), 4)
            self.assertTrue(all(isinstance(v, int) for v in e["bbox_px"]))

        self.assertEqual(self.api.meta[v1]["edit_ids"], ["edit_001"])
        self.assertEqual(self.api.meta[v1]["edit_id"], "edit_001")
        self.assertEqual(self.api.meta[v1]["root_id"], self.orig_id)
        self.assertEqual(self.api.meta[v2]["edit_ids"], ["edit_001", "edit_002"])
        self.assertEqual(self.api.meta[v2]["edit_id"], "edit_002")
        self.assertEqual(self.api.latest_by_root[self.orig_id], v2)
        # 同一 root 下任意版本都能列出全部图层
        listed_v1 = self.api.list_edits(v1)
        self.assertTrue(listed_v1["ok"])
        self.assertEqual(len(listed_v1["edits"]), 2)
        unknown = self.api.list_edits("img_999")
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["error"], "找不到指定的图片版本")

    def test_set_edit_enabled_recomposite_isolates_layers(self):
        spec1 = {"bbox": [0.05, 0.05, 0.3, 0.35], "strokes": [], "feather": 0.012}
        spec2 = {"bbox": [0.65, 0.6, 0.85, 0.85], "strokes": [], "feather": 0.012}
        v1 = self._gen(spec1, color=(220, 40, 40))["result"]["image"]["id"]
        r2 = self._gen(spec2, image_id=v1, color=(40, 40, 220))
        v2 = r2["result"]["image"]["id"]

        root_arr = np.asarray(self.orig)
        v1_arr = np.asarray(self.api.images[v1])
        v2_arr = np.asarray(self.api.images[v2])
        mask1 = imaging.rasterize_mask(self.orig.size, spec1)
        mask2 = imaging.rasterize_mask(self.orig.size, spec2)

        res = self.api.set_edit_enabled("edit_002", False)
        self.assertTrue(res["ok"], res.get("error"))
        rr = res["result"]
        self.assertEqual(rr["label"], "重新合成")
        self.assertEqual(rr["mode_used"], "recomposite")
        self.assertEqual(rr["elapsed_ms"], 0)
        self.assertEqual(rr["note"], "已按启用的修复图层重新合成")
        self.assertIsNone(rr["edit_id"])
        self.assertEqual(rr["parent_id"], v2)
        v3 = rr["image"]["id"]
        self.assertEqual(rr["image"]["root_id"], self.orig_id)
        self.assertIsNone(rr["image"]["edit_id"])
        self.assertEqual(self.api.meta[v3]["edit_ids"], ["edit_001"])
        self.assertEqual(self.api.latest_by_root[self.orig_id], v3)
        v3_arr = np.asarray(self.api.images[v3])
        self.assertTrue(np.array_equal(v3_arr[mask1], v1_arr[mask1]))
        self.assertTrue(np.array_equal(v3_arr[mask2], root_arr[mask2]))
        self.assertTrue(np.array_equal(v3_arr[~(mask1 | mask2)], root_arr[~(mask1 | mask2)]))
        listed = self.api.list_edits(v3)
        self.assertFalse(listed["edits"][1]["enabled"])

        res2 = self.api.set_edit_enabled("edit_002", True)
        self.assertTrue(res2["ok"], res2.get("error"))
        v4 = res2["result"]["image"]["id"]
        v4_arr = np.asarray(self.api.images[v4])
        self.assertLessEqual(
            int(np.abs(v4_arr.astype(np.int16) - v2_arr.astype(np.int16)).max()), 1
        )
        self.assertEqual(self.api.meta[v4]["edit_ids"], ["edit_001", "edit_002"])
        self.assertEqual(self.api.latest_by_root[self.orig_id], v4)
        bad = self.api.set_edit_enabled("edit_999", True)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"], "找不到这条修复记录")

    def test_generate_overlap_ratio_and_needs_review_on_remove(self):
        spec1 = {"bbox": [0.25, 0.25, 0.55, 0.55], "strokes": [], "feather": 0.012}
        spec2 = {"bbox": [0.35, 0.35, 0.65, 0.65], "strokes": [], "feather": 0.012}
        v1 = self._gen(spec1, color=(220, 40, 40))["result"]["image"]["id"]
        r2 = self._gen(spec2, image_id=v1, color=(40, 220, 40))
        self.assertTrue(r2["ok"], r2.get("error"))
        overlaps = r2["result"]["overlaps"]
        self.assertEqual(len(overlaps), 1)
        ov = overlaps[0]
        self.assertEqual(ov["edit_id"], "edit_001")
        self.assertEqual(ov["label"], "修复 1")
        self.assertGreater(ov["ratio"], 0.2)
        self.assertLessEqual(ov["ratio"], 1.0)
        e1 = self.api.edits["edit_001"]
        e2 = self.api.edits["edit_002"]
        m1 = self.api._edit_hard_mask(e1, self.orig.size)
        m2 = self.api._edit_hard_mask(e2, self.orig.size)
        expected = round(float(np.count_nonzero(m1 & m2)) / float(np.count_nonzero(m2)), 3)
        self.assertAlmostEqual(ov["ratio"], expected, places=3)
        listed = self.api.list_edits(r2["result"]["image"]["id"])
        self.assertEqual(listed["edits"][1]["overlaps"][0]["edit_id"], "edit_001")

        rem = self.api.remove_edit("edit_001")
        self.assertTrue(rem["ok"], rem.get("error"))
        rr = rem["result"]
        self.assertEqual(rr["label"], "重新合成")
        self.assertEqual(rr["mode_used"], "recomposite")
        self.assertEqual(rr["note"], "已按启用的修复图层重新合成")
        self.assertEqual(rr["removed"], {"id": "edit_001", "label": "修复 1"})
        self.assertIsNone(rr["edit_id"])
        self.assertNotIn("edit_001", self.api.edits)
        listed2 = self.api.list_edits(rr["image"]["id"])
        self.assertEqual(len(listed2["edits"]), 1)
        self.assertEqual(listed2["edits"][0]["id"], "edit_002")
        self.assertTrue(listed2["edits"][0]["needs_review"])
        bad = self.api.remove_edit("edit_001")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"], "找不到这条修复记录")

    def test_generate_from_old_version_disables_later_layers(self):
        spec1 = {"bbox": [0.05, 0.05, 0.3, 0.35], "strokes": [], "feather": 0.012}
        spec2 = {"bbox": [0.65, 0.6, 0.85, 0.85], "strokes": [], "feather": 0.012}
        spec3 = {"bbox": [0.4, 0.05, 0.55, 0.2], "strokes": [], "feather": 0.012}
        v1 = self._gen(spec1, color=(220, 40, 40))["result"]["image"]["id"]
        self._gen(spec2, image_id=v1, color=(40, 40, 220))
        r3 = self._gen(spec3, image_id=v1, color=(200, 200, 40))
        self.assertTrue(r3["ok"], r3.get("error"))
        self.assertEqual(r3["result"]["edit_id"], "edit_003")
        self.assertEqual(r3["result"]["parent_id"], v1)
        v3 = r3["result"]["image"]["id"]
        listed = self.api.list_edits(v3)
        by_id = {e["id"]: e for e in listed["edits"]}
        self.assertTrue(by_id["edit_001"]["enabled"])
        self.assertFalse(by_id["edit_002"]["enabled"])
        self.assertTrue(by_id["edit_003"]["enabled"])
        self.assertEqual(self.api.meta[v3]["edit_ids"], ["edit_001", "edit_003"])
        self.assertEqual(self.api.meta[v3]["edit_id"], "edit_003")
        mask2 = imaging.rasterize_mask(self.orig.size, spec2)
        root_arr = np.asarray(self.orig)
        v3_arr = np.asarray(self.api.images[v3])
        self.assertTrue(np.array_equal(v3_arr[mask2], root_arr[mask2]))

    def test_regenerate_edit_replaces_patch_with_lower_context(self):
        spec1 = {"bbox": [0.25, 0.25, 0.55, 0.55], "strokes": [], "feather": 0.012}
        spec2 = {"bbox": [0.35, 0.35, 0.65, 0.65], "strokes": [], "feather": 0.012}
        v1 = self._gen(
            spec1, color=(220, 40, 40), instruction="i1", description="d1", color_match=False
        )["result"]["image"]["id"]
        r2 = self._gen(
            spec2, image_id=v1, color=(40, 220, 40), instruction="i2", description="d2",
            color_match=False,
        )
        self.assertTrue(r2["ok"], r2.get("error"))
        old_layer = dict(self.api.edits["edit_002"])
        old_rgb = old_layer["rgb"].copy()
        old_alpha = old_layer["alpha"].copy()

        self.provider.color = (40, 40, 220)
        self.provider.calls.clear()
        res = self.api.regenerate_edit("edit_002", instruction="new-instr", description="new-desc")
        self.assertTrue(res["ok"], res.get("error"))
        self.assertEqual(len(self.provider.calls), 1)
        call = self.provider.calls[0]
        self.assertEqual(call["instruction"], "new-instr")
        self.assertEqual(call["description"], "new-desc")

        lower_layer = self.api.edits["edit_001"]
        expected_context = imaging.composite_edits(self.api.images[self.orig_id], [lower_layer])
        mask2 = imaging.rasterize_mask(self.orig.size, old_layer["mask_spec"])
        bounds = imaging.mask_bounds_normalized(mask2)
        expected_crop = imaging.make_edit_crop(expected_context, mask2, bounds)["crop_pil"]
        self.assertTrue(np.array_equal(np.asarray(call["crop"]), np.asarray(expected_crop)))

        new_layer = self.api.edits["edit_002"]
        self.assertEqual(new_layer["label"], "修复 2")
        self.assertFalse(new_layer["needs_review"])
        self.assertEqual(new_layer["instruction"], "new-instr")
        self.assertEqual(new_layer["description"], "new-desc")
        self.assertEqual(new_layer["feather"], 0.012)
        self.assertEqual(tuple(new_layer["bbox"]), tuple(old_layer["bbox"]))
        self.assertEqual(new_layer["mask_spec"], old_layer["mask_spec"])
        self.assertFalse(np.array_equal(new_layer["rgb"], old_rgb))
        self.assertTrue(np.array_equal(new_layer["alpha"], old_alpha))
        self.assertEqual(new_layer["mode_used"], "masked_edit")
        rr = res["result"]
        self.assertEqual(rr["label"], "修复 2")
        self.assertEqual(rr["note"], "已重新生成该区域（以上下层为上下文）")
        self.assertEqual(rr["edit_id"], "edit_002")
        self.assertEqual(rr["mode_used"], "masked_edit")
        new_v = rr["image"]["id"]
        self.assertEqual(new_layer["image_id"], new_v)
        self.assertEqual(self.api.meta[new_v]["edit_id"], "edit_002")
        self.assertEqual(self.api.meta[new_v]["edit_ids"], ["edit_001", "edit_002"])
        self.assertEqual(self.api.latest_by_root[self.orig_id], new_v)
        self.assertTrue(new_layer["overlaps"])
        self.assertEqual(new_layer["overlaps"][0]["edit_id"], "edit_001")

    def test_regenerate_failure_is_atomic(self):
        spec1 = {"bbox": [0.25, 0.25, 0.55, 0.55], "strokes": [], "feather": 0.012}
        spec2 = {"bbox": [0.35, 0.35, 0.65, 0.65], "strokes": [], "feather": 0.012}
        v1 = self._gen(spec1, color=(220, 40, 40))["result"]["image"]["id"]
        r2 = self._gen(spec2, image_id=v1, color=(40, 220, 40))
        self.assertTrue(r2["ok"])
        layer = self.api.edits["edit_002"]
        rgb_before = layer["rgb"].copy()
        fields_before = {
            k: layer[k]
            for k in ("image_id", "instruction", "description", "needs_review", "enabled", "mode_used")
        }
        overlaps_before = [dict(o) for o in layer["overlaps"]]
        snapshot = (
            self.api.edit_counter,
            self.api.repair_counter,
            len(self.api.images),
            self.api.latest_by_root[self.orig_id],
        )
        self.provider.fail_on_call = len(self.provider.calls)
        res = self.api.regenerate_edit("edit_002", instruction="bad")
        self.assertFalse(res["ok"])
        self.assertIn("模拟生成失败", res["error"])
        self.assertEqual(
            (
                self.api.edit_counter,
                self.api.repair_counter,
                len(self.api.images),
                self.api.latest_by_root[self.orig_id],
            ),
            snapshot,
        )
        after = self.api.edits["edit_002"]
        self.assertEqual({k: after[k] for k in fields_before}, fields_before)
        self.assertTrue(np.array_equal(after["rgb"], rgb_before))
        self.assertEqual(after["overlaps"], overlaps_before)
        self.assertEqual(after["image_id"], fields_before["image_id"])

    def test_regenerate_lower_marks_higher_overlapping_needs_review(self):
        spec1 = {"bbox": [0.25, 0.25, 0.55, 0.55], "strokes": [], "feather": 0.012}
        spec2 = {"bbox": [0.35, 0.35, 0.65, 0.65], "strokes": [], "feather": 0.012}
        v1 = self._gen(spec1, color=(220, 40, 40))["result"]["image"]["id"]
        r2 = self._gen(spec2, image_id=v1, color=(40, 220, 40))
        self.assertTrue(r2["ok"])
        self.assertFalse(self.api.edits["edit_002"]["needs_review"])
        self.provider.color = (10, 200, 200)
        res = self.api.regenerate_edit("edit_001", instruction="regen")
        self.assertTrue(res["ok"], res.get("error"))
        self.assertFalse(self.api.edits["edit_001"]["needs_review"])
        self.assertTrue(self.api.edits["edit_002"]["needs_review"])
        listed = self.api.list_edits(res["result"]["image"]["id"])
        self.assertFalse(listed["edits"][0]["needs_review"])
        self.assertTrue(listed["edits"][1]["needs_review"])

    def test_regenerate_disabled_layer_keeps_state_and_composite(self):
        spec1 = {"bbox": [0.05, 0.05, 0.3, 0.35], "strokes": [], "feather": 0.012}
        spec2 = {"bbox": [0.65, 0.6, 0.85, 0.85], "strokes": [], "feather": 0.012}
        v1 = self._gen(spec1, color=(220, 40, 40))["result"]["image"]["id"]
        self._gen(spec2, image_id=v1, color=(40, 40, 220))
        disabled = self.api.set_edit_enabled("edit_002", False)
        self.assertTrue(disabled["ok"], disabled.get("error"))
        self.provider.color = (10, 200, 10)
        res = self.api.regenerate_edit("edit_002")
        self.assertTrue(res["ok"], res.get("error"))
        self.assertFalse(self.api.edits["edit_002"]["enabled"])
        new_v = res["result"]["image"]["id"]
        self.assertEqual(self.api.meta[new_v]["edit_ids"], ["edit_001"])
        expected = imaging.composite_edits(self.api.images[self.orig_id], [self.api.edits["edit_001"]])
        self.assertTrue(np.array_equal(np.asarray(self.api.images[new_v]), np.asarray(expected)))
        self.assertEqual(self.api.edits["edit_002"]["image_id"], new_v)

    def test_check_edits_flags_and_readonly(self):
        flat = Image.new("RGB", (200, 200), (120, 120, 120))
        path = os.path.join(self.tmp, "flat.png")
        flat.save(path, "PNG")
        api = Api()
        provider = ColorEditProvider(color=(220, 30, 30))
        api.provider_factory = lambda cfg: provider
        loaded = api.load_image_path(path)
        self.assertTrue(loaded["ok"], loaded.get("error"))
        oid = loaded["image"]["id"]
        spec1 = {"bbox": [0.1, 0.1, 0.35, 0.35], "strokes": [], "feather": 0.012}
        spec2 = {"bbox": [0.6, 0.6, 0.85, 0.85], "strokes": [], "feather": 0.012}
        spec3 = {"bbox": [0.1, 0.65, 0.35, 0.9], "strokes": [], "feather": 0.012}
        r1 = api.generate(oid, "d", "i", spec1, color_match=False)
        self.assertTrue(r1["ok"], r1.get("error"))
        provider.color = (120, 120, 120)
        r2 = api.generate(r1["result"]["image"]["id"], "d", "i", spec2, color_match=False)
        self.assertTrue(r2["ok"], r2.get("error"))
        r3 = api.generate(r2["result"]["image"]["id"], "d", "i", spec3, color_match=False)
        self.assertTrue(r3["ok"], r3.get("error"))
        r4 = api.set_edit_enabled("edit_003", False)
        self.assertTrue(r4["ok"], r4.get("error"))
        vid = r4["result"]["image"]["id"]

        def state():
            return (
                len(api.images), len(api.edits), api.edit_counter, api.repair_counter,
                api.latest_by_root[oid], api.edits["edit_001"]["enabled"],
                api.edits["edit_003"]["enabled"],
            )

        before = state()
        qa = api.check_edits(vid)
        self.assertTrue(qa["ok"], qa.get("error"))
        self.assertEqual([row["edit_id"] for row in qa["edits"]], ["edit_001", "edit_002", "edit_003"])
        by_id = {row["edit_id"]: row for row in qa["edits"]}
        self.assertEqual(by_id["edit_001"]["flag"], "check")
        self.assertIsInstance(by_id["edit_001"]["seam_delta"], float)
        self.assertGreater(by_id["edit_001"]["seam_delta"], 15.0)
        self.assertEqual(by_id["edit_002"]["flag"], "ok")
        self.assertLessEqual(by_id["edit_002"]["seam_delta"], 15.0)
        self.assertEqual(by_id["edit_003"]["flag"], "skip")
        self.assertIsNone(by_id["edit_003"]["seam_delta"])
        self.assertIsNone(by_id["edit_003"]["noise_ratio"])
        self.assertEqual(state(), before)
        unknown = api.check_edits("img_999")
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["error"], "找不到指定的图片版本")

    def test_undo_to_old_version_then_toggle_matches_displayed_version(self):
        """模拟前端撤销：后端不收到“撤销”调用，界面回显旧版本后图层列表/自检/开关都应基于该版本。"""
        spec1 = {"bbox": [0.05, 0.05, 0.30, 0.35], "strokes": [], "feather": 0.012}
        spec2 = {"bbox": [0.65, 0.60, 0.85, 0.85], "strokes": [], "feather": 0.012}
        v1 = self._gen(spec1, color=(220, 40, 40))["result"]["image"]["id"]
        r2 = self._gen(spec2, image_id=v1, color=(40, 40, 220))
        v2 = r2["result"]["image"]["id"]

        # 用户取消勾选“修复 2” -> 新版本 v3（只剩 edit_001）
        r3 = self.api.set_edit_enabled("edit_002", False)
        self.assertTrue(r3["ok"], r3.get("error"))
        v3 = r3["result"]["image"]["id"]
        self.assertFalse(self.api.edits["edit_002"]["enabled"])

        # 前端 Ctrl+Z 回到 v2：后端状态不变，只是界面重新显示 v2
        listed_v2 = self.api.list_edits(v2)
        self.assertEqual([e["enabled"] for e in listed_v2["edits"]], [True, True])
        self.assertEqual([e["enabled"] for e in self.api.list_edits(v3)["edits"]], [True, False])
        qa_v2 = {row["edit_id"]: row for row in self.api.check_edits(v2)["edits"]}
        self.assertTrue(qa_v2["edit_002"]["enabled"])
        self.assertNotEqual(qa_v2["edit_002"]["flag"], "skip")
        qa_v3 = {row["edit_id"]: row for row in self.api.check_edits(v3)["edits"]}
        self.assertEqual(qa_v3["edit_002"]["flag"], "skip")

        # 在显示 v2 的状态下点掉“修复 1”：应以 v2 的启用集合为起点，结果 = 原图 + 修复 2
        r4 = self.api.set_edit_enabled("edit_001", False, base_image_id=v2)
        self.assertTrue(r4["ok"], r4.get("error"))
        v4 = r4["result"]["image"]["id"]
        self.assertEqual(r4["result"]["parent_id"], v2)
        self.assertEqual(self.api.meta[v4]["edit_ids"], ["edit_002"])
        self.assertTrue(self.api.edits["edit_002"]["enabled"])
        self.assertFalse(self.api.edits["edit_001"]["enabled"])
        expected = imaging.composite_edits(self.orig, [self.api.edits["edit_002"]])
        self.assertTrue(np.array_equal(np.asarray(self.api.images[v4]), np.asarray(expected)))
        listed_v4 = self.api.list_edits(v4)
        self.assertEqual([e["enabled"] for e in listed_v4["edits"]], [False, True])

        # 再次模拟撤销到 v2 后直接“继续修下一处”生成：应保留 v2 的两层并追加新层
        r5 = self._gen(
            {"bbox": [0.40, 0.10, 0.55, 0.25], "strokes": [], "feather": 0.012},
            image_id=v2, color=(40, 180, 40),
        )
        self.assertTrue(r5["ok"], r5.get("error"))
        v5 = r5["result"]["image"]["id"]
        self.assertEqual(self.api.meta[v5]["edit_ids"], ["edit_001", "edit_002", "edit_003"])
        self.assertTrue(all(e["enabled"] for e in self.api.list_edits(v5)["edits"]))

        # 撤销到 v2 后删除 edit_002：结果 = 原图 + 修复 1
        r6 = self.api.remove_edit("edit_002", base_image_id=v2)
        self.assertTrue(r6["ok"], r6.get("error"))
        v6 = r6["result"]["image"]["id"]
        self.assertEqual(self.api.meta[v6]["edit_ids"], ["edit_001"])

        # 基准版本不属于同一张原图 / 不存在 -> 明确中文错误且不改状态
        other = self.api.import_image_dataurl(to_data_url(make_synthetic_image(64, 48)), "other.png")
        self.assertTrue(other["ok"])
        bad_root = self.api.set_edit_enabled("edit_001", False, base_image_id=other["image"]["id"])
        self.assertFalse(bad_root["ok"])
        self.assertIn("不属于这张原图", bad_root["error"])
        bad_missing = self.api.set_edit_enabled("edit_001", False, base_image_id="img_999")
        self.assertFalse(bad_missing["ok"])
        self.assertEqual(bad_missing["error"], "找不到指定的图片版本")


if __name__ == "__main__":
    unittest.main()
