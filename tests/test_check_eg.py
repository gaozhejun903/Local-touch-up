"""杭州灯带离线回归。只读取 check_eg，应用导出写入独立临时目录。"""

import hashlib
import tempfile
import unittest
from pathlib import Path
import base64

import numpy as np
from PIL import Image

from app.core import imaging, guard
from app.core.bridge import Api


FOLDER = Path(__file__).resolve().parents[1] / "check_eg"
BASE = "微信图片_20260714223736_718_112"
SOURCE = FOLDER / (BASE + ".jpg")
DRAFT = FOLDER / (BASE + "_仅灯带修复.png")
FINAL = FOLDER / (BASE + "_原色P3仅修灯带.png")
SIZE = (5314, 3017)


def authorized_mask():
    # modify/局部图片替换与选区外原色保护工作流规范.md §5，整点奇偶规则。
    # 从授权记录重建，不能从输出的差异图推断可写范围。
    points = [
        (344, 655),
        (400, 682),
        (470, 719),
        (530, 749),
        (590, 775),
        (625, 789),
        (663, 794),
        (686, 792),
        (710, 785),
        (790, 750),
        (885, 701),
        (980, 652),
        (1052, 612),
        (1124, 570),
        (1180, 532),
        (1217, 500),
        (1249, 468),
        (1274, 437),
        (1291, 407),
        (1303, 377),
        (1309, 350),
        (1313, 317),
        (1324, 334),
        (1327, 362),
        (1322, 397),
        (1311, 441),
        (1297, 481),
        (1284, 494),
        (1245, 522),
        (1209, 557),
        (1160, 590),
        (1133, 609),
        (1108, 635),
        (1078, 680),
        (1046, 726),
        (1007, 770),
        (952, 814),
        (895, 848),
        (823, 889),
        (759, 919),
        (700, 946),
        (676, 956),
        (653, 953),
        (630, 948),
        (600, 934),
        (555, 904),
        (504, 868),
        (451, 821),
        (402, 772),
        (358, 721),
        (334, 686),
    ]
    vertices = [(x + 3080, y + 2057) for x, y in points]
    mask = np.zeros(SIZE[::-1], dtype=bool)
    xs = np.arange(3414, 4408)
    for y in range(2374, 3015):
        for (xi, yi), (xj, yj) in zip(vertices, vertices[-1:] + vertices[:-1]):
            if (yi > y) != (yj > y):
                mask[y, 3414:4408] ^= xs < (xj - xi) * (y - yi) / (yj - yi) + xi
    mask.flags.writeable = False
    return mask


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_rgb(path):
    with Image.open(path) as image:
        if image.size != SIZE or image.mode != "RGB":
            raise ValueError(f"尺寸或通道不符 {path.name}")
        if image.format == "PNG":
            with path.open("rb") as stream:
                if stream.read(26)[24:26] != bytes([8, 2]):  # IHDR 位深、颜色类型
                    raise ValueError("需要 8 位真彩色 PNG")
        elif image.format != "JPEG" or image.bits != 8:
            raise ValueError("需要 8 位 JPEG")
        return (
            np.asarray(image),
            image.info.get("icc_profile"),
            {
                "exif": bool(image.info.get("exif")),
                "dpi": image.info.get("dpi"),
                "orientation": image.getexif().get(274),
                "xmp": bool(image.info.get("xmp")),
                "exif_color_space_ifd0": image.getexif().get(40961),
                "exif_color_space_subifd": image.getexif().get_ifd(34665).get(40961),
            },
        )


def measure(source, output, mask):
    """按行分块独立复核，不调用应用的 diff_report，不排除边缘。"""
    maximum = np.zeros(3, dtype=np.int16)
    outside = inside = absolute = squared = 0
    for start in range(0, len(mask), 128):
        rows = slice(start, start + 128)
        diff = np.abs(source[rows].astype(np.int16) - output[rows])
        changed = diff.any(axis=2)
        inside += np.count_nonzero(changed & mask[rows])
        outside += np.count_nonzero(changed & ~mask[rows])
        diff[mask[rows]] = 0
        maximum = np.maximum(maximum, diff.max(axis=(0, 1)))
        absolute += int(diff.sum(dtype=np.int64))
        squared += int(np.square(diff, dtype=np.int32).sum(dtype=np.int64))
    count = 3 * (mask.size - int(np.count_nonzero(mask)))
    return dict(
        inside=int(inside),
        outside=int(outside),
        max_rgb=maximum.tolist(),
        mae=absolute / count if count else None,
        mse=squared / count if count else None,
    )


class CheckNightScene(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mask = authorized_mask()
        cls.source, cls.icc, meta = read_rgb(SOURCE)
        cls.final, _, _ = read_rgb(FINAL)
        cls.hashes = {p: digest(p) for p in (SOURCE, DRAFT, FINAL)}
        print("source", meta, "mask_pixels", int(cls.mask.sum()))

    @classmethod
    def tearDownClass(cls):
        for path, before in cls.hashes.items():
            if digest(path) != before:
                raise AssertionError(f"样图被改动 {path.name}")

    def test_files(self):
        self.assertEqual(
            self.hashes[SOURCE],
            "045a0840f10d6a3f9011345279ad531b7684a580f5c07076d78456bc47894c77",
        )
        self.assertEqual(
            self.hashes[FINAL],
            "055dace85d61666245e6a6053039e3687b1bdf81c9f112a6184aa0a1042d8fe8",
        )
        self.assertEqual(self.mask.sum(), 114079)
        self.assertTrue(self.icc)
        for path in (DRAFT, FINAL):
            output, icc, meta = read_rgb(path)
            stats = measure(self.source, output, self.mask)
            print(
                "draft" if path == DRAFT else "final",
                stats,
                "icc_identical",
                self.icc == icc,
                meta,
            )
            self.assertEqual(stats["inside"], 114078)
            self.assertEqual(self.icc == icc, path == FINAL)
            self.assertEqual(stats["outside"], 0 if path == FINAL else 4724010)
            np.testing.assert_array_equal(output[self.mask], self.final[self.mask])

    def test_backend_replay(self):
        # 提供已对齐的 P3 成品作为已知候选，隔离在线生成质量和选区绘制。
        # 实测应用的裁切、羽化、图层合成、原生像素写回与 PNG 导出。
        candidate, _ = imaging.load_image_with_color(str(FINAL))
        bounds = imaging.mask_bounds_normalized(self.mask)
        box = imaging.square_crop_box(bounds, *SIZE)
        expected = self.mask[box[1] : box[3], box[0] : box[2]]
        self.assertEqual(expected.sum(), self.mask.sum())
        rect = imaging.rasterize_mask(SIZE, {"bbox": bounds})
        print("bbox_only_extra_pixels", np.count_nonzero(rect & ~self.mask))

        class Replay:
            def edit(self, crop, tile_mask, instruction, description):
                np.testing.assert_array_equal(tile_mask, expected)
                return candidate.crop(box), "demo_local"

        with tempfile.TemporaryDirectory(prefix="lr_check_eg_") as folder:
            api = Api(config_dir=folder)
            api.provider_factory = lambda cfg: Replay()
            loaded = api.load_image_path(str(SOURCE))
            self.assertTrue(loaded["ok"], loaded.get("error"))
            root = loaded["image"]["id"]

            def verify(image_id, name, mask):
                target = Path(folder) / (name + ".png")
                reply = api.export_image_path(image_id, str(target), "png")
                self.assertTrue(reply["ok"], reply.get("error"))
                self.assertTrue(reply["verification"]["passed"], reply["verification"])
                output, icc, meta = read_rgb(target)
                self.assertEqual(icc, self.icc)
                stats = measure(self.source, output, mask)
                print(name, stats, meta)
                self.assertEqual(stats["outside"], 0)
                self.assertEqual(
                    stats["inside"], reply["verification"]["inside_changed_pixels"]
                )
                return output

            empty = np.zeros_like(self.mask)
            verify(root, "no_edit", empty)
            for feather in (0.012, 0.002):
                with self.subTest(feather=feather):
                    binary = base64.b64encode(guard.mask_bytes(self.mask)).decode()
                    spec = {"binary": binary, "feather": feather}
                    gen = api.generate(
                        root, "灯带回放", "恢复暖色墙面", spec, True, False
                    )
                    self.assertTrue(gen["ok"], gen.get("error"))
                    result = gen["result"]
                    image_id = result["image"]["id"]
                    np.testing.assert_array_equal(api.write_masks[image_id], self.mask)
                    out = verify(image_id, f"feather_{feather}", self.mask)
                    error = np.abs(
                        out[self.mask].astype(np.int16) - self.final[self.mask]
                    )
                    checks = api.check_edits(image_id)
                    self.assertTrue(checks["ok"], checks.get("error"))
                    layer = next(
                        e for e in checks["edits"] if e["edit_id"] == result["edit_id"]
                    )
                    print(
                        "inside_vs_reference_mae",
                        round(float(error.mean()), 4),
                        "layer_check",
                        layer["seam_delta"],
                        layer["noise_ratio"],
                        layer["flag"],
                    )
                    self.assertTrue(np.any(out[self.mask] != self.source[self.mask]))
                    off = api.set_edit_enabled(result["edit_id"], False, image_id)
                    self.assertTrue(off["ok"], off.get("error"))
                    np.testing.assert_array_equal(
                        api.raw[off["result"]["image"]["id"]], self.source
                    )
