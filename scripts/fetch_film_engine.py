"""Fetch a pinned SpektraLab portable build. Never install its desktop or node runtime."""

import argparse
import datetime
import hashlib
import json
import os
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

RELEASE_TAG = "spektralab-windows-v2.5.0-beta.1"
SOURCE_COMMIT = "acef77a18e2d8d6f1e94e03155877715fdb234bb"
REPO = "https://github.com/JamesQiu2005/SpektraLab"
ZIP_URL = f"{REPO}/releases/download/{RELEASE_TAG}/SpektraLab-2.5.0-beta.1-windows-x64-portable.zip"
SOURCE_ZIP_URL = ZIP_URL.replace("portable.zip", "source.zip")
ZIP_SHA256 = "429913f0499711c3d04bc4e3d39f59ab7c1a2c73192b3866bc8338bb79a07ef5"
HOST_SHA256 = "0a9c326438b4ac7aefaced2a3b5df7306266df978b5451a8e4f8e23e251ad285"
ZIP_SIZE = 66120167
DEST = Path(__file__).resolve().parents[1] / "vendor" / "spektralab"
HOST = "spektralab-host.exe"


def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check(folder=DEST):
    try:
        stamp = json.loads((folder / ".stamp.json").read_text(encoding="utf8"))
        files = stamp["files"]
        return (
            stamp["tag"] == RELEASE_TAG
            and stamp["sha256"] == ZIP_SHA256
            and files[HOST] == HOST_SHA256
            and "StockCatalog.json" in files
            and any(k.startswith("engine/") for k in files)
            and any(k.startswith("licenses/") for k in files)
            and all(digest(folder / k) == v for k, v in files.items())
        )
    except (ValueError, KeyError, OSError):
        return False


def allowed(name):
    parts = PurePosixPath(name).parts[1:]
    if not parts or ".." in parts or any("\\" in s or ":" in s for s in parts):
        return None
    key = "/".join(parts)
    if key == HOST or key == "agents/StockCatalog.json":
        return parts[-1]
    if key.startswith(("host/engine/", "host/licenses/")):
        return key[5:]
    if key.startswith("licenses/project/"):
        return key
    return None


def install(archive):
    if archive.stat().st_size != ZIP_SIZE or digest(archive) != ZIP_SHA256:
        raise ValueError("引擎压缩包校验失败")
    DEST.parent.mkdir(exist_ok=True)
    with (
        tempfile.TemporaryDirectory(dir=DEST.parent) as td,
        zipfile.ZipFile(archive) as z,
    ):
        stage = Path(td)
        for entry in z.infolist():
            rel = allowed(entry.filename)
            if rel and not entry.is_dir():
                dest = stage / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                with z.open(entry) as src, dest.open("xb") as f:
                    shutil.copyfileobj(src, f)
        (stage / "SOURCE.txt").write_text(
            f"{REPO}\n{RELEASE_TAG}\n{SOURCE_COMMIT}\n{SOURCE_ZIP_URL}\nGPL-3.0-or-later; see licenses/\n",
            encoding="utf8",
        )
        files = {
            p.relative_to(stage).as_posix(): digest(p)
            for p in stage.rglob("*")
            if p.is_file()
        }
        stamp = dict(
            tag=RELEASE_TAG,
            commit=SOURCE_COMMIT,
            sha256=ZIP_SHA256,
            files=files,
            timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        )
        (stage / ".stamp.json").write_text(json.dumps(stamp, indent=2), encoding="utf8")
        if not check(stage):
            raise ValueError("引擎文件不全或宿主哈希不符")
        for name in [*files, ".stamp.json"]:
            target = DEST / name
            if not target.resolve().is_relative_to(DEST.resolve()):
                raise ValueError("无效引擎文件路径")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(stage / name, target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    if args.check or not args.force and check():
        sys_ok = check()
        print("SpektraLab", "OK" if sys_ok else "缺失或校验失败")
        raise SystemExit(0 if sys_ok else 1)
    with tempfile.TemporaryDirectory() as td:
        archive = args.archive or Path(td) / "engine.zip"
        if not args.archive:
            with (
                urllib.request.urlopen(ZIP_URL, timeout=120) as src,
                archive.open("wb") as f,
            ):
                shutil.copyfileobj(src, f)
        install(archive)
    print(RELEASE_TAG, "OK")
