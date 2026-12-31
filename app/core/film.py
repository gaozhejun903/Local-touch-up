"""Pinned offline SpektraLab host protocol 1. Requests are serialized off the WebView thread."""

import atexit
import collections
import json
import os
import queue
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import numpy as np
from PIL import Image

from . import imaging, config
from .workspace import safe

DEFAULT_FILM = "kodak_portra_400"
DEFAULT_PRINT = "kodak_portra_endura"
TIMEOUTS = dict(hello=15, open=30, close=5, shutdown=3, cancel=3)
MESSAGES = dict(
    engine_missing="未安装胶片引擎，请先运行 scripts/fetch_film_engine.py",
    engine_unavailable="胶片引擎不可用",
    spawn_failed="胶片引擎启动失败",
    host_exited="胶片宿主已退出",
    timeout="胶片渲染超时，请重试",
    decode_failed="胶片引擎无法读取该图片",
    not_found="胶片引擎无法读取该图片",
    bad_request="当前胶片引擎不支持该设置",
    unsupported="当前胶片引擎不支持该设置",
    engine_error="胶片引擎渲染失败，请重试或重启软件",
    cancelled="已取消胶片渲染",
    protocol_error="胶片宿主返回格式异常",
)


class FilmEngineError(Exception):
    def __init__(self, code, detail=""):
        self.code = code
        self.message = MESSAGES.get(code, "胶片处理失败") + (
            "：" + str(detail) if detail else ""
        )
        super().__init__(self.message)


def host_dir():
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    root = Path(
        os.getenv("LOCALRETOUCH_SPEKTRA_DIR") or base / "vendor" / "spektralab"
    ).resolve()
    if not (root / "spektralab-host.exe").is_file() or not (root / "engine").is_dir():
        raise FilmEngineError("engine_missing")
    return root


def load_catalog():
    records = json.loads((host_dir() / "StockCatalog.json").read_text(encoding="utf8"))[
        "stocks"
    ]
    return dict(
        films=[s for s in records if s["stage"] == "filming"],
        papers=[s for s in records if s["stage"] == "printing"],
        defaults=dict(film=DEFAULT_FILM, print=DEFAULT_PRINT),
    )


def lengths(a, b):
    if not 1 <= a <= 16 * 1024**2 or not 0 <= b <= 512 * 1024**2:
        raise FilmEngineError("protocol_error", "帧长度超限")


def frame(header, payload=b""):
    body = json.dumps(header, ensure_ascii=False, allow_nan=False).encode()
    lengths(len(body), len(payload))
    return struct.pack("<II", len(body), len(payload)) + body + payload


def read_frame(stream):
    def read(n):
        buf = stream.read(n)
        if len(buf) != n:
            raise EOFError
        return buf

    a, b = struct.unpack("<II", read(8))
    lengths(a, b)
    obj = json.loads(read(a))
    if not isinstance(obj, dict):
        raise FilmEngineError("protocol_error")
    return obj, read(b)


class FilmHost:
    def __init__(self, command=None):
        self.command = command
        self.lock = threading.RLock()
        self.writer = threading.Lock()
        self.proc = None
        self.info = {}
        self.seq = 0
        self.events = collections.deque(maxlen=32)
        self.logs = collections.deque(maxlen=40)
        self.active = None
        self.session = self.source = None
        self.render_lock = threading.RLock()

    @property
    def available(self):
        return bool(
            self.info.get("backend", {}).get("available")
            and self.proc
            and self.proc.poll() is None
        )

    @property
    def device_name(self):
        return self.info.get("backend", {}).get("device_name", "")

    @property
    def host_version(self):
        return self.info.get("host_version", "")

    @property
    def unavailable_reason(self):
        return self.info.get("backend", {}).get("error", "")

    def _read(self, proc, replies):
        try:
            while True:
                msg, data = read_frame(proc.stdout)
                if "id" in msg:
                    replies.put((msg, data))
                elif "event" in msg:
                    self.events.append(msg)
        except Exception as exc:
            replies.put(exc)

    def _log(self, proc):
        for line in proc.stderr:
            self.logs.append(line.decode("utf8", "replace").strip()[-500:])

    def _write(self, method, params, payload=b""):
        with self.writer:
            self.seq += 1
            self.proc.stdin.write(
                frame(dict(id=self.seq, method=method, params=params), payload)
            )
            self.proc.stdin.flush()
            return self.seq

    def cancel(self):
        if self.proc and self.active:
            try:
                self._write("cancel", self.active)
            except (OSError, AttributeError):
                pass

    def _call(self, method, params, timeout, payload=b""):
        num = self._write(method, params, payload)
        deadline = time.monotonic() + timeout
        while True:
            try:
                item = self.replies.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                self.cancel()
                self._kill()
                raise FilmEngineError("timeout")
            if isinstance(item, Exception):
                if isinstance(item, FilmEngineError):
                    self._kill()
                    raise item
                raise EOFError
            msg, data = item
            if msg["id"] != num:
                continue
            if not msg.get("ok"):
                err = msg.get("error", {})
                raise FilmEngineError(
                    err.get("code", "engine_error"), err.get("message", "")
                )
            return msg["result"], data

    def start(self):
        with self.lock:
            if self.info and self.proc and self.proc.poll() is None:
                return self.info
            self._kill()
            cmd = self.command
            if not cmd:
                folder = host_dir()
                cmd = [
                    str(folder / "spektralab-host.exe"),
                    "--resources",
                    str(folder / "engine"),
                    "--log-level",
                    "error",
                ]
            try:
                proc = self.proc = subprocess.Popen(
                    cmd,
                    cwd=Path(cmd[0]).parent,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self.replies = queue.Queue()
                for fn, args in (
                    (self._read, (proc, self.replies)),
                    (self._log, (proc,)),
                ):
                    threading.Thread(target=fn, args=args, daemon=True).start()
                self.info, _ = self._call("hello", {}, 15)
                if self.info.get("protocol") != 1:
                    raise FilmEngineError("protocol_error", "需要 protocol 1")
                return self.info
            except (OSError, EOFError) as exc:
                self._kill()
                raise FilmEngineError("spawn_failed", exc) from exc
            except Exception:
                self._kill()
                raise

    def request(self, method, params, timeout=None, payload=b""):
        with self.lock:
            for attempt in range(2):
                self.start()
                try:
                    return self._call(
                        method, params, timeout or TIMEOUTS.get(method, 30), payload
                    )
                except (EOFError, OSError):
                    self._kill()
                    if attempt or "session" in params:
                        raise FilmEngineError("host_exited")

    def _kill(self):
        p, self.proc = self.proc, None
        self.info = {}
        self.session = self.source = None
        if p:
            if p.poll() is None:
                p.kill()
            p.wait(timeout=3)
            for stream in (p.stdin, p.stdout, p.stderr):
                stream.close()

    def close_session(self):
        if self.session is not None:
            try:
                if self.proc and self.proc.poll() is None:
                    self.request("close", dict(session=self.session), 5)
            except Exception:
                self._kill()
            self.session = self.source = None

    def shutdown(self):
        with self.lock:
            try:
                self.close_session()
                if self.proc and self.proc.poll() is None:
                    self._call("shutdown", {}, 3)
            except Exception:
                pass
            finally:
                self._kill()

    close = shutdown


_HOST = FilmHost()
atexit.register(_HOST.shutdown)


def get_host():
    return _HOST


def film_status():
    result = dict(
        available=False,
        reason="",
        device="",
        host_version="",
        protocol=None,
        films=0,
        papers=0,
        methods=[],
    )
    if os.getenv("LOCALRETOUCH_NO_GPU") == "1":
        return dict(result, reason="当前会话已关闭本机 GPU，胶片模拟暂停。")
    try:
        cat = load_catalog()
        h = get_host()
        info = h.start()
        result.update(
            available=h.available,
            reason="" if h.available else "胶片引擎不可用：" + h.unavailable_reason,
            device=h.device_name,
            host_version=h.host_version,
            protocol=info["protocol"],
            films=len(cat["films"]),
            papers=len(cat["papers"]),
            methods=info.get("methods", []),
        )
    except Exception as exc:
        result["reason"] = str(exc)
    return result


def render_film(
    image,
    *,
    film_stock,
    print_stock,
    strength=1.0,
    exposure_ev=0.0,
    grain=True,
    halation=True,
    tier="full",
    timeout=180.0,
    keep_session=False,
):
    if os.getenv("LOCALRETOUCH_NO_GPU") == "1":
        raise FilmEngineError("engine_unavailable", "已关闭本机 GPU")
    cat = load_catalog()
    films = {s["id"]: s for s in cat["films"]}
    if film_stock not in films:
        raise ValueError("未知的胶片：" + str(film_stock))
    print_stock = print_stock or films[film_stock].get("targetPrint") or DEFAULT_PRINT
    if print_stock not in {s["id"] for s in cat["papers"]}:
        raise ValueError("未知的相纸：" + str(print_stock))
    if (
        tier not in ("preview", "full")
        or not np.isfinite([float(strength), float(exposure_ev)]).all()
    ):
        raise ValueError("胶片参数不正确")
    strength = min(1.0, max(0.0, float(strength)))
    delta = dict(
        film_stock=film_stock,
        print_stock=print_stock,
        exposure_compensation_ev=max(-2.0, min(2.0, float(exposure_ev))),
        auto_exposure=False,
        grain_active=bool(grain),
        halation_active=bool(halation),
    )
    host = get_host()
    start = time.monotonic()
    with host.render_lock:
        for attempt in range(2):
            host.start()
            if not host.available:
                raise FilmEngineError("engine_unavailable", host.unavailable_reason)
            ok = False
            try:
                if host.source is not image or host.session is None:
                    host.close_session()
                    folder = config.get_config_dir() / "film_tmp"
                    folder.mkdir(exist_ok=True, parents=True)
                    with tempfile.TemporaryDirectory(dir=folder) as td:
                        path = Path(td).resolve() / "input.png"
                        image.save(path, "PNG", icc_profile=imaging.srgb_icc_bytes())
                        opened, _ = host.request("open", dict(path=str(path)))
                        host.session, host.source = opened["session"], image
                host.request("set_params", dict(session=host.session, delta=delta))
                host.active = dict(
                    session=host.session, progress_id=uuid.uuid4().int & 0x7FFFFFFF
                )
                arguments = dict(
                    **host.active, tier=tier, format="rgba8", display="srgb"
                )
                reply, buf = host.request(
                    "render", arguments, min(timeout, 60 if tier == "preview" else 180)
                )
                im = reply["image"]
                w, h, stride = im["width"], im["height"], im["row_bytes"]
                if (
                    im["format"] != "rgba8"
                    or min(w, h) < 1
                    or stride < w * 4
                    or len(buf) < stride * h
                    or tier == "full"
                    and (w, h) != image.size
                ):
                    raise FilmEngineError("protocol_error", "输出尺寸、格式或行宽不符")
                rgb = (
                    np.frombuffer(buf, np.uint8, count=stride * h)
                    .reshape(h, stride)[:, : 4 * w]
                    .reshape(h, w, 4)[:, :, :3]
                )
                if strength < 0.999:
                    src = (
                        image
                        if image.size == (w, h)
                        else image.resize((w, h), Image.Resampling.LANCZOS)
                    )
                    rgb = (
                        np.rint(
                            rgb.astype(np.float32) * strength
                            + np.asarray(src, np.float32) * (1 - strength)
                        )
                        .clip(0, 255)
                        .astype(np.uint8)
                    )
                ok = True
                return Image.fromarray(rgb.copy()), dict(
                    width=w,
                    height=h,
                    elapsed_ms=round(1000 * (time.monotonic() - start)),
                    timings_ms=reply.get("timings_ms", {}),
                    stock=film_stock,
                    stock_name=films[film_stock].get("name", film_stock),
                    print=print_stock,
                    print_name=next(
                        s.get("name", print_stock)
                        for s in cat["papers"]
                        if s["id"] == print_stock
                    ),
                    exposure_ev=delta["exposure_compensation_ev"],
                    grain=bool(grain),
                    halation=bool(halation),
                    params=delta,
                    strength=strength,
                )
            except FilmEngineError as exc:
                if exc.code != "host_exited" or attempt or host.session is not None:
                    raise
            finally:
                host.active = None
                if not keep_session or not ok:
                    host.close_session()


class FilmAPI:
    @safe
    def film_status(self):
        return dict(ok=True, **self.film.film_status())

    @safe
    def list_film_stocks(self):
        status = self.film.film_status()
        if not status["available"]:
            return dict(
                ok=True,
                available=False,
                films=[],
                papers=[],
                defaults={},
                reason=status["reason"],
            )
        cat = self.film.load_catalog()
        return dict(
            ok=True,
            available=True,
            **{
                **cat,
                "films": [
                    dict(
                        f,
                        short_name=f.get("shortName", f.get("name")),
                        target_print=f.get("targetPrint"),
                    )
                    for f in cat["films"]
                ],
            },
        )

    @safe
    def cancel_film(self):
        host = self.film.get_host()
        host.cancel()
        with host.render_lock:
            host.close_session()
        return dict(ok=True)

    @safe
    def preview_film(self, image_id, settings):
        if image_id not in self.images:
            raise ValueError("找不到指定的图片，请重新选择照片")
        out, meta = self.film.render_film(
            self.images[image_id], tier="preview", keep_session=True, **settings
        )
        return dict(ok=True, preview=imaging.to_preview_data_url(out), meta=meta)

    @safe
    def apply_film(
        self,
        image_id,
        film_stock,
        print_stock="",
        strength=1.0,
        exposure_ev=0.0,
        grain=True,
        halation=True,
    ):
        if image_id not in self.images:
            raise ValueError("找不到指定的图片，请重新选择照片")
        if float(strength) <= 0:
            raise ValueError("强度不能为 0，请至少保留少许胶片效果")
        if image_id not in self.raw:
            raise ValueError("此源图不支持原生 RGB 全图处理")
        status = self.film.film_status()
        if not status["available"]:
            return dict(ok=False, code="film_unavailable", error=status["reason"])
        out, meta = self.film.render_film(
            self.images[image_id],
            film_stock=film_stock,
            print_stock=print_stock,
            strength=strength,
            exposure_ev=exposure_ev,
            grain=grain,
            halation=halation,
            tier="full",
        )
        self.film_counter += 1
        result = self._global_version(
            image_id, out, f"胶片 {self.film_counter}", dict(type="film_engine", **meta)
        )
        result["result"]["film"] = meta
        self.meta[result["result"]["image"]["id"]]["film"] = meta
        return result
