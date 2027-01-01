"""PyInstaller runtime hook: make bundled pywin32 DLLs importable in frozen mode.

In onedir builds pywin32's pythoncom/pywintypes loader looks for
pythoncom313.dll / pywintypes313.dll on sys.path, while win32 extension
modules also need the DLL directory on the Windows DLL search path.
This hook runs before the main script in both the GUI process and the
``--ps-worker`` subprocess.
"""

import os
import sys

try:
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(sys.executable)
    candidates = [
        base,
        os.path.join(base, "pywin32_system32"),
        os.path.join(base, "win32"),
        os.path.join(base, "win32", "lib"),
    ]
    sys._localretouch_dll_dirs = []
    for path in candidates:
        if not os.path.isdir(path):
            continue
        if path not in sys.path:
            sys.path.insert(0, path)
        try:
            sys._localretouch_dll_dirs.append(os.add_dll_directory(path))
        except Exception:  # noqa: BLE001
            pass
except Exception:  # noqa: BLE001
    pass
