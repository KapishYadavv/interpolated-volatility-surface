# PyInstaller spec: one-file, windowed Windows executable.
# Build with:  pyinstaller packaging/IVSurfaceStudio.spec --noconfirm   (from the repo root)
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
subprocess.check_call([sys.executable, os.path.join(SPECPATH, "version_info.py"),
                       os.path.join(ROOT, "build", "version_info.txt")])

EXCLUDES = [
    # Only large modules that nothing here imports. pyqtgraph needs QtOpenGL and
    # numpy needs unittest, so keep exclusions conservative.
    "tkinter", "IPython", "jupyter", "pytest",
    "matplotlib.backends.backend_tkagg", "matplotlib.backends.backend_webagg",
    "pyqtgraph.opengl", "pyqtgraph.examples", "pyqtgraph.jupyter",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtQuickWidgets", "PySide6.Qt3DCore",
    "PySide6.QtMultimedia", "PySide6.QtPdf", "PySide6.QtCharts", "PySide6.QtDataVisualization",
    "PyQt5", "PyQt6", "PySide2",
]

a = Analysis(
    [os.path.join(SPECPATH, "launch.py")],
    pathex=[ROOT],
    datas=[
        (os.path.join(ROOT, "disclaimer.md"), "."),
        (os.path.join(ROOT, "LICENSE"), "."),
        (os.path.join(ROOT, "Assets", "icon.ico"), "Assets"),
    ],
    hiddenimports=["ivsurface.data.proto.MarketDataFeedV3_pb2", "google.protobuf.wrappers_pb2"],
    excludes=EXCLUDES,
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name="IVSurfaceStudio",
    console=False,
    upx=False,                      # UPX-packed binaries trigger antivirus false positives
    icon=os.path.join(ROOT, "Assets", "icon.ico"),
    version=os.path.join(ROOT, "build", "version_info.txt"),
)
