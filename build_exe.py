"""打包 LocalRetouch 为 Windows 桌面 exe（PyInstaller onedir）。

用法：
    python build_exe.py            # 完整打包
    python build_exe.py --dry      # 只打印命令
产物：
    dist/LocalRetouch/LocalRetouch.exe
"""
from __future__ import annotations

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(ROOT, "app", "web")
ICON_PATH = os.path.join(ROOT, "app", "assets", "icon.ico")


def make_icon() -> None:
    """生成应用图标：深色底 + 琥珀色光圈环。"""
    from PIL import Image, ImageDraw

    os.makedirs(os.path.dirname(ICON_PATH), exist_ok=True)
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((8, 8, size - 8, size - 8), radius=56, fill=(14, 15, 18, 255))
    # 光圈外环
    d.ellipse((52, 52, size - 52, size - 52), outline=(242, 164, 92, 255), width=14)
    # 光圈叶片：中心六边形
    import math

    r = 50
    pts = []
    for i in range(6):
        a = math.radians(60 * i - 90)
        pts.append((size / 2 + r * math.cos(a), size / 2 + r * math.sin(a)))
    d.polygon(pts, outline=(242, 164, 92, 255))
    for i in range(6):
        a = math.radians(60 * i - 90)
        x0, y0 = size / 2 + 24 * math.cos(a), size / 2 + 24 * math.sin(a)
        x1, y1 = size / 2 + 88 * math.cos(a + math.radians(30)), size / 2 + 88 * math.sin(a + math.radians(30))
        d.line((x0, y0, x1, y1), fill=(242, 164, 92, 200), width=7)
    d.ellipse((size / 2 - 30, size / 2 - 30, size / 2 + 30, size / 2 + 30), fill=(14, 15, 18, 255), outline=(201, 206, 214, 255), width=5)
    img.save(ICON_PATH, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"[icon] {ICON_PATH} ({os.path.getsize(ICON_PATH)} bytes)")


def build(dry: bool = False) -> int:
    if not os.path.isfile(os.path.join(WEB_DIR, "index.html")):
        print("[build] 缺少 app/web/index.html，先完成前端页面")
        return 2
    make_icon()

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onedir",
        "--name",
        "LocalRetouch",
        "--paths",
        ROOT,
        "--add-data",
        f"{WEB_DIR};app/web",
        "--collect-all",
        "webview",
        "--collect-all",
        "clr_loader",
        "--collect-all",
        "pythonnet",
        "--hidden-import",
        "webview.platforms.edgechromium",
        "--exclude-module",
        "PyQt5",
        "--exclude-module",
        "PyQt6",
        "--exclude-module",
        "PySide6",
        "--exclude-module",
        "PySide2",
        "--exclude-module",
        "tkinter",
        "--exclude-module",
        "tornado",
        "--exclude-module",
        "bcrypt",
        "--exclude-module",
        "cryptography",
        "--icon",
        ICON_PATH,
        os.path.join(ROOT, "run_app.py"),
    ]
    print("[build] " + " ".join(cmd))
    if dry:
        return 0
    return subprocess.call(cmd, cwd=ROOT)


if __name__ == "__main__":
    sys.exit(build(dry="--dry" in sys.argv))
