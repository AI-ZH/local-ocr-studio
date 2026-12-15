# -*- mode: python ; coding: utf-8 -*-
"""Local OCR Studio 单文件打包配置（PyInstaller >= 6）。

在项目根目录执行：
    pyinstaller packaging/ocrstudio.spec --noconfirm
产物：dist/ocrstudio.exe（Windows）、dist/ocrstudio（macOS/Linux）。

关键点：
1. ONNX 模型在 rapidocr 包内，必须作为数据文件打进去，否则运行时找不到模型；
2. 前端页面在 ocrstudio/web 下，单文件模式下从 sys._MEIPASS 读取；
3. 只保留 OCR 用得到的模块，排除 tkinter/matplotlib 等大体积无关依赖。
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821  SPECPATH 由 PyInstaller 注入

datas = [
    (str(ROOT / "ocrstudio" / "web"), "ocrstudio/web"),
]
datas += collect_data_files("rapidocr", includes=["models/*", "*.yaml", "*.txt"])

hiddenimports = [
    "onnxruntime",
    "rapidocr",
    "pypdfium2",
    "reportlab.pdfbase._cidfontdata",
    "reportlab.pdfbase.cidfonts",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
]
hiddenimports += [m for m in collect_submodules("rapidocr") if "test" not in m]

excludes = [
    "tkinter", "matplotlib", "pandas", "scipy", "PyQt5", "PySide2", "PySide6",
    "IPython", "jupyter", "notebook", "pytest", "setuptools", "pip",
]

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="ocrstudio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    icon=None,
)
