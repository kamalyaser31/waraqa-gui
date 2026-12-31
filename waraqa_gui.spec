# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller multipackage spec bundling Waraqa GUI and Waraqa CLI (--onedir)."""

from PyInstaller.utils.hooks import collect_all

pdfium_datas, pdfium_binaries, pdfium_hiddenimports = collect_all("pypdfium2")
pdfium_raw_datas, pdfium_raw_binaries, pdfium_raw_hiddenimports = collect_all(
    "pypdfium2_raw"
)

a_gui = Analysis(
    ["app.py"],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "unittest",
        "pydoc",
        "sqlite3",
        "waraqa",
        "numpy",
        "cv2",
        "onnxruntime",
        "PIL",
        "pikepdf",
        "pypdfium2",
        "huggingface_hub",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtPdf",
        "PySide6.QtOpenGL",
        "PySide6.QtTest",
        "PySide6.QtSpatialAudio",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtMultimedia",
        "PySide6.QtMultimediaWidgets",
        "PySide6.QtCharts",
        "PySide6.QtDataVisualization",
        "PySide6.Qt3DCore",
        "PySide6.Qt3DRender",
        "PySide6.QtDesigner",
        "PySide6.QtSql",
        "PySide6.QtNetwork",
    ],
    noarchive=False,
    optimize=0,
)
pyz_gui = PYZ(a_gui.pure)

exe_gui = EXE(
    pyz_gui,
    a_gui.scripts,
    [],
    exclude_binaries=True,
    name="WaraqaGUI",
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
)

a_cli = Analysis(
    ["waraqa_cli_entry.py"],
    pathex=[],
    binaries=pdfium_binaries + pdfium_raw_binaries,
    datas=pdfium_datas + pdfium_raw_datas,
    hiddenimports=pdfium_hiddenimports + pdfium_raw_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "unittest",
        "pydoc",
        "sqlite3",
        "PySide6",
        "shiboken6",
        "torch",
        "torchvision",
        "transformers",
        "scipy",
        "matplotlib",
        "pytest",
    ],
    noarchive=False,
    optimize=0,
)
pyz_cli = PYZ(a_cli.pure)

exe_cli = EXE(
    pyz_cli,
    a_cli.scripts,
    [],
    exclude_binaries=True,
    name="waraqa",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe_gui,
    a_gui.binaries,
    a_gui.datas,
    exe_cli,
    a_cli.binaries,
    a_cli.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="WaraqaGUI",
)
