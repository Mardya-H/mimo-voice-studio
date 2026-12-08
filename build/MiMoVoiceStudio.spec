# -*- mode: python ; coding: utf-8 -*-
import os
import sys
from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

SPEC_DIR = os.path.abspath(SPECPATH)
ROOT_DIR = os.path.abspath(os.path.join(SPEC_DIR, ".."))

datas = [(os.path.join(ROOT_DIR, "web"), "web")]
binaries = []
hiddenimports = [
    "scipy._lib.messagestream",
    "scipy.signal",
    "pyloudnorm",
    "opuslib",
    "opuslib.api",
    "opuslib.api.encoder",
    "opuslib.api.decoder",
    "opuslib.api.info",
    "opuslib.api.ctl",
    "httpx",
    "httpcore",
    "h11",
    "anyio",
    "certifi",
    "clr",
]

# Locate libopus DLL cleanly from current Python prefix
opus_candidates = [
    os.path.join(sys.prefix, "Library", "bin", "opus.dll"),
    os.path.join(os.path.dirname(sys.executable), "Library", "bin", "opus.dll"),
]
for cand in opus_candidates:
    if os.path.isfile(cand):
        binaries.append((cand, "."))
        break

for pkg in ("webview", "pythonnet", "clr_loader", "soundfile", "_soundfile_data"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

datas += collect_data_files("certifi")
binaries += collect_dynamic_libs("soxr")
hiddenimports += collect_submodules("soxr")

excludes = [
    "librosa",
    "numba",
    "llvmlite",
    "sklearn",
    "scikit-learn",
    "matplotlib",
    "tkinter",
    "_tkinter",
    "PIL",
    "pandas",
    "openai",
    "pydantic",
    "pydantic_core",
    "sounddevice",
    "tqdm",
    "IPython",
    "notebook",
    "pytest",
    "joblib",
    "pooch",
    "audioread",
    "lazy_loader",
    "msgpack",
]

a = Analysis(
    [os.path.join(ROOT_DIR, "app.py")],
    pathex=[ROOT_DIR],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="MiMoVoiceStudio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(SPEC_DIR, "app.ico"),
)
