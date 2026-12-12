# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build definition for OrangeCircuit."""

import os
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(SPECPATH).resolve().parent
library_source = ROOT / "通用设备库.ocdb"
library_snapshot = ROOT / "build" / "release_assets" / "通用设备库-发行版.ocdb"
library_snapshot.parent.mkdir(parents=True, exist_ok=True)
with TemporaryDirectory(dir=library_snapshot.parent) as snapshot_dir:
    snapshot_path = Path(snapshot_dir) / library_snapshot.name
    source = sqlite3.connect(library_source.as_uri() + "?mode=ro", uri=True, timeout=30)
    snapshot = sqlite3.connect(snapshot_path)
    try:
        source.backup(snapshot)
        with snapshot:
            snapshot.execute("DROP TABLE IF EXISTS project_device_sync")
            snapshot.execute("DROP TABLE IF EXISTS device_sync_conflicts")
            snapshot.execute(
                "DELETE FROM settings WHERE key IN ('library/installation_key', 'library/release_signature')")
    finally:
        snapshot.close()
        source.close()
    os.replace(snapshot_path, library_snapshot)

ASSETS = [
    (str(ROOT / "app" / "assets"), "app/assets"),
    (str(library_snapshot), "."),
    (str(ROOT / "设备库网页" / "logo.png"), "设备库网页"),
]
ICON = ROOT / "build" / "release_assets" / "OrangeCircuit.ico"

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=ASSETS,
    hiddenimports=[
        "app.i18n_en_data",
        "app.i18n_en_dialogs",
        "app.i18n_en_windows",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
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
    name="OrangeCircuit",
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
    icon=str(ICON) if ICON.exists() else None,
)
