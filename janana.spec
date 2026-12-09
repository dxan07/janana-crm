# -*- mode: python ; coding: utf-8 -*-
# Сборка: pyinstaller janana.spec  →  dist/JanAnaCRM/JanAnaCRM.exe
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

hiddenimports = (
    collect_submodules("django")
    + collect_submodules("clinic")
    + collect_submodules("config")
    + collect_submodules("waitress")
    + ["openpyxl"]
)
datas = (
    collect_data_files("django", include_py_files=True)  # миграции и шаблоны Django
    + [
        ("clinic/templates", "clinic/templates"),
        ("clinic/static", "clinic/static"),
        ("clinic/seed", "clinic/seed"),
        ("clinic/migrations", "clinic/migrations"),
    ]
)
if sys.platform == "win32":
    hiddenimports += collect_submodules("webview")
    datas += collect_data_files("webview")

a = Analysis(
    ["app.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["django.contrib.gis", "matplotlib", "numpy", "pandas", "PyQt5", "PyQt6", "PySide6"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="JanAnaCRM",
    console=False,
    icon="clinic/static/clinic/icon.ico",
)
coll = COLLECT(exe, a.binaries, a.datas, name="JanAnaCRM")
