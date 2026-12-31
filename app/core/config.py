from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

PROJECT = Path(r"D:\HDU\photo_app\photo-data")
MODEL = "gpt-6.2-sol"
EFFORT = "high"


def _env(name: str) -> str:
    value = os.environ.get(name)
    return value.strip() if isinstance(value, str) and value.strip() else ""


def get_config_dir(config_dir: Optional[str | os.PathLike] = None) -> Path:
    """返回配置目录（不保证目录已存在）。"""
    if config_dir:
        return Path(config_dir)
    env_home = _env("LOCALRETOUCH_HOME")
    if env_home:
        return Path(env_home)
    if os.name == "nt":
        import sys
        if getattr(sys, "frozen", False):
            base = Path(sys.executable).resolve().parent
            if base.parent.name == "dist" and (base.parent.parent / "run_app.py").is_file():
                base = base.parent.parent
            else:
                base = Path("D:/LocalRetouch")
        else:
            base = Path(__file__).resolve().parents[2]
        return (base if base.drive.upper()=="D:" else Path("D:/LocalRetouch")) / "runtime"
    return Path.home() / ".localretouch"


def load_config(config_dir=None):
    return dict(project=str(PROJECT), model=MODEL, effort=EFFORT)
