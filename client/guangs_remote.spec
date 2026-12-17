# -*- mode: python ; coding: utf-8 -*-
# guang's 远程 Windows 客户端 PyInstaller 打包配置（需在 Windows 上运行）
from PyInstaller.utils.hooks import collect_submodules

hidden = [
    "PySide6.QtMultimedia",
    "PySide6.QtNetwork",
    "av",
    "numpy",
    "cryptography",
] + collect_submodules("cryptography")

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=[("../assets", "assets")],
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.Qt3DCore", "PySide6.QtQml", "PySide6.QtQuick"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="GuangsRemote",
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
    icon="../assets/icon.ico",
)
