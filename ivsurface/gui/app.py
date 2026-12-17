"""Application entry point."""

from __future__ import annotations

import logging
import os
import sys

os.environ.setdefault("QT_API", "pyside6")

from PySide6.QtCore import QLockFile, Qt  # noqa: E402
from PySide6.QtGui import QIcon  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from .. import APP_NAME, __version__  # noqa: E402
from ..data.settings import Preferences, SecretStore, app_dir  # noqa: E402
from ..resources import resource  # noqa: E402


def _setup_logging():
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(app_dir() / "app.log", encoding="utf-8")])
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def main(argv=None) -> int:
    _setup_logging()
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"IVSurfaceStudio.{__version__}")
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(argv or sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    icon = resource("Assets/icon.ico")
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))

    from . import theme
    theme.apply(app)

    lock = QLockFile(str(app_dir() / "app.lock"))
    if not lock.tryLock(200):
        QMessageBox.information(None, APP_NAME, f"{APP_NAME} is already running.")
        return 0

    from .dialogs import DisclaimerDialog
    from .main_window import MainWindow

    prefs = Preferences.load()
    if not DisclaimerDialog.ensure(prefs):
        return 0
    win = MainWindow(prefs, SecretStore())
    win.show()
    win.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
