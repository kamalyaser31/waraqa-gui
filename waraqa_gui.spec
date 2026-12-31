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

_EXCLUDED_CLI_BIN_PATTERNS = ("opencv_videoio_ffmpeg",)

_EXCLUDED_GUI_BIN_NAMES = {
    "opengl32sw.dll",
    "qt6quick.dll",
    "qt6qml.dll",
    "qt6qmlmodels.dll",
    "qt6qmlmeta.dll",
    "qt6qmlworkerscript.dll",
    "qt6pdf.dll",
    "qt6opengl.dll",
    "qt6network.dll",
    "qt6svg.dll",
    "qt6virtualkeyboard.dll",
    "qdirect2d.dll",
    "qminimal.dll",
    "qoffscreen.dll",
    "qtvirtualkeyboardplugin.dll",
    "qtuiotouchplugin.dll",
    "qsvgicon.dll",
    "qpdf.dll",
    "qsvg.dll",
    "qtiff.dll",
    "qwebp.dll",
    "qtga.dll",
    "qwbmp.dll",
    "qicns.dll",
    "qgif.dll",
    "qjpeg.dll",
}

_KEEP_QT_TRANSLATIONS = {"qt_ar.qm", "qtbase_ar.qm"}


def _filter_entries(entries, drop_names=(), drop_substrings=(), keep_translations=None):
    kept = []
    for entry in entries:
        dest = entry[0].replace("\\", "/").lower()
        name = dest.rsplit("/", 1)[-1]
        if name in drop_names:
            continue
        if any(token in dest for token in drop_substrings):
            continue
        if keep_translations is not None and "pyside6/translations/" in dest:
            if name not in keep_translations:
                continue
        kept.append(entry)
    return kept


a_gui.binaries = _filter_entries(
    a_gui.binaries, drop_names=_EXCLUDED_GUI_BIN_NAMES
)
a_gui.datas = _filter_entries(
    a_gui.datas,
    drop_names=_EXCLUDED_GUI_BIN_NAMES,
    keep_translations=_KEEP_QT_TRANSLATIONS,
)
a_cli.binaries = _filter_entries(
    a_cli.binaries, drop_substrings=_EXCLUDED_CLI_BIN_PATTERNS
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
