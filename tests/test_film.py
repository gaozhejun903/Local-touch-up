import io
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image
from app.core import film, imaging
from app.core.bridge import Api

ROOT = Path(__file__).resolve().parents[1]
FAKE = ROOT / "tests/fakes/fake_host.py"
SAMPLE = ROOT / "app/web/assets/sample.jpg"


class HostTests(unittest.TestCase):
    def test_protocol(self):
        for payload in (b"", b"\0\1"):
            h = dict(id=3, msg="胶片")
            self.assertEqual(
                film.read_frame(io.BytesIO(film.frame(h, payload))), (h, payload)
            )
        for sizes in ((2**25, 0), (1, 2**30)):
            with self.assertRaises(film.FilmEngineError):
                film.read_frame(io.BytesIO(struct.pack("<II", *sizes)))

    def test_catalog(self):
        try:
            catalog = film.load_catalog()
        except film.FilmEngineError:
            self.skipTest("引擎未安装")
        self.assertEqual((len(catalog["films"]), len(catalog["papers"])), (121, 9))
        item = next(f for f in catalog["films"] if f["id"] == film.DEFAULT_FILM)
        self.assertEqual(item["targetPrint"], film.DEFAULT_PRINT)

    def test_fake(self):
        catalog = dict(films=[dict(id="f", targetPrint="p")], papers=[dict(id="p")])
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, LOCALRETOUCH_HOME=td),
            patch.object(film, "load_catalog", return_value=catalog),
        ):
            source = Image.new("RGB", (3, 2), (10, 20, 40))
            for mode in (
                "ok",
                "crash",
                "delay",
                "bad_request",
                "unavailable",
                "decode_failed",
            ):
                with self.subTest(mode=mode):
                    host = film.FilmHost(
                        [sys.executable, str(FAKE), mode, str(Path(td) / "marker")]
                    )

                    def render(s):
                        return film.render_film(
                            source,
                            film_stock="f",
                            print_stock="",
                            strength=s,
                            timeout=0.15,
                        )

                    # Only the Python fake can run in this block. Exercise its
                    # protocol even when the surrounding session disables Vulkan.
                    with (
                        patch.object(film, "get_host", return_value=host),
                        patch.dict(os.environ, LOCALRETOUCH_NO_GPU="0"),
                    ):
                        try:
                            if mode in ("ok", "crash"):
                                for strength, values in [
                                    (1, [30, 80, 200]),
                                    (0.5, [20, 50, 120]),
                                ]:
                                    out, _ = render(strength)
                                    self.assertTrue((np.asarray(out) == values).all())
                                if mode == "ok":
                                    self.bridge_checks(source, td)
                            else:
                                with self.assertRaises(film.FilmEngineError) as caught:
                                    render(1)
                                self.assertEqual(
                                    caught.exception.code,
                                    {
                                        "delay": "timeout",
                                        "unavailable": "engine_unavailable",
                                    }.get(mode, mode),
                                )
                                if mode == "delay":
                                    self.assertIsNone(host.proc)
                                if mode == "unavailable":
                                    status = Api().film_status()
                                    self.assertTrue(status["ok"])
                                    self.assertFalse(status["available"])
                                    self.assertEqual(
                                        Api().list_film_stocks()["films"], []
                                    )
                        finally:
                            host.shutdown()
                        self.assertEqual(
                            list((Path(td) / "film_tmp").glob("**/*.png")), []
                        )

    def bridge_checks(self, source, td):
        api = Api(td)
        src = Path(td) / "图 片.png"
        icc = imaging.srgb_icc_bytes()
        source.save(src, icc_profile=icc)
        parent = api.load_image_path(str(src))["image"]["id"]
        before = api.images[parent].tobytes()
        self.assertTrue(api.list_film_stocks()["ok"])
        self.assertFalse(api.apply_film("bad", "f")["ok"])
        self.assertFalse(api.apply_film(parent, "bad")["ok"])
        self.assertFalse(api.apply_film(parent, "f", strength=0)["ok"])
        r = api.apply_film(parent, "f")["result"]
        self.assertEqual(
            (r["label"], r["parent_id"], r["mode_used"]),
            ("胶片 1", parent, "film_engine"),
        )
        self.assertEqual(api.images[parent].tobytes(), before)
        export = api.export_image_path(r["image"]["id"], str(Path(td) / "film.png"))
        self.assertTrue(export["verification"]["icc_identical"])
        self.assertTrue(export["verification"]["passed"])

    @unittest.skipUnless(os.getenv("LOCALRETOUCH_REAL_FILM") == "1", "真机测试未启用")
    def test_gpu(self):
        info = film.film_status()
        if not info["available"]:
            self.skipTest(info["reason"])
        image = Image.open(SAMPLE).convert("RGB")
        previous = None
        try:
            for tier in ("preview", "full", "full"):
                out, meta = film.render_film(
                    image,
                    film_stock=film.DEFAULT_FILM,
                    print_stock=film.DEFAULT_PRINT,
                    grain=False,
                    halation=False,
                    tier=tier,
                    keep_session=True,
                )
                print(tier, out.size, meta["elapsed_ms"])
                self.assertGreater(meta["elapsed_ms"], 0)
                if tier == "full":
                    self.assertEqual(out.size, image.size)
                    if previous:
                        self.assertTrue(out.tobytes() == previous, "两次 full 渲染的像素不一致")
                    previous = out.tobytes()
        finally:
            film.get_host().shutdown()
