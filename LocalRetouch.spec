# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_dynamic_libs, collect_submodules

from pathlib import Path

import json
root = Path(SPECPATH)
vendor = root / 'vendor' / 'spektralab'
files = json.loads((vendor / '.stamp.json').read_text(encoding='utf8'))['files']
datas = [(str(root/'app'/'web'), 'app/web'), (str(root/'LICENSE'),'.'),(str(root/'NOTICE'),'.')]
datas += [(str(vendor/name), str(Path('vendor/spektralab') / Path(name).parent)) for name in files]
datas += collect_data_files('rfc3987_syntax')
binaries = []
hiddenimports = ['webview.platforms.edgechromium', 'app.core.ps_worker', 'psutil']
pathex = [str(root)]
tmp_ret = collect_all('webview')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('clr_loader')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('pythonnet')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]

# pywin32 / Photoshop COM automation: win32com, pythoncom, pywintypes and native DLL/PYD modules.
import win32com as _win32com
_sp = Path(_win32com.__file__).resolve().parent.parent
_w32 = _sp / 'win32'
for _p in (str(_sp), str(_w32), str(_w32 / 'lib')):
    if _p not in pathex:
        pathex.append(_p)
hiddenimports += collect_submodules('win32com')
hiddenimports += [
    'pythoncom', 'pywintypes', 'win32api', 'win32con', 'win32event',
    'win32process', 'win32file', 'win32gui', '_win32sysloader',
]
binaries += collect_dynamic_libs('pywin32_system32')


a = Analysis(
    [str(root/'run_app.py')],
    pathex=pathex,
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(root/'pywin32_runtime_hook.py')],
    excludes=['PyQt5', 'PyQt6', 'PySide6', 'PySide2', 'tkinter', 'tornado', 'bcrypt', 'cryptography'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='LocalRetouch',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[str(root/'app'/'assets'/'icon.ico')],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='LocalRetouch',
)
