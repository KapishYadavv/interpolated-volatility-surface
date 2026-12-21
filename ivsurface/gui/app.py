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
from ..data.settings import Preferences, SecretStore, app_dir, delete_app_data  # noqa: E402
from ..resources import resource  # noqa: E402


def _setup_logging():
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(app_dir() / "app.log", encoding="utf-8")])
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def _selftest(app: QApplication) -> int:
    """Headless end-to-end check of a built executable (demo data, throwaway profile)."""
    from PySide6.QtCore import QEventLoop, QTimer

    from ..data.feed import decode
    from ..data.proto import MarketDataFeedV3_pb2 as pb
    from ..data.settings import DISCLAIMER_VERSION
    from .main_window import MainWindow

    log = logging.getLogger("selftest")
    resp = pb.FeedResponse()
    resp.feeds["X"].ltpc.ltp = 1.0
    assert decode(resp.SerializeToString())["X"].ltp == 1.0

    win = MainWindow(Preferences(disclaimer_accepted=DISCLAIMER_VERSION), SecretStore())
    win.show()
    win.use_demo()
    loop = QEventLoop()
    poll = QTimer(interval=100)
    poll.timeout.connect(lambda: win.payload is not None and win.payload.result.grid_iv is not None and loop.quit())
    poll.start()
    QTimer.singleShot(60000, loop.quit)
    loop.exec()
    ok = win.payload is not None and win.payload.result.grid_iv is not None
    if ok:
        win.surface.save_png(str(app_dir() / "selftest.png"))
    log.info("selftest %s", "passed" if ok else "FAILED")
    print("selftest", "passed" if ok else "FAILED", flush=True)
    win.close()
    return 0 if ok else 1


def main(argv=None) -> int:
    argv = argv or sys.argv
    selftest = "--selftest" in argv
    if selftest:
        import tempfile
        os.environ["APPDATA"] = tempfile.mkdtemp(prefix="ivs-selftest-")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _setup_logging()
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"IVSurfaceStudio.{__version__}")
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(argv)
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

    if selftest:
        return _selftest(app)

    from .dialogs import DisclaimerDialog
    from .main_window import MainWindow

    prefs = Preferences.load()
    if not DisclaimerDialog.ensure(prefs):
        return 0
    win = MainWindow(prefs, SecretStore())
    win.show()
    win.start()
    code = app.exec()
    if win.wipe_requested:
        _delete_everything(lock)
    return code


def _delete_everything(lock: QLockFile):
    """Settings > Delete all saved data: remove the app folder after everything has let go of it."""
    folder = app_dir()
    lock.unlock()
    logging.shutdown()
    for h in logging.root.handlers[:]:
        logging.root.removeHandler(h)
    if delete_app_data(folder):
        QMessageBox.information(None, APP_NAME, "All data saved by this app has been deleted.")
    else:
        QMessageBox.warning(None, APP_NAME, "Some files could not be deleted. You can delete this folder "
                                            f"yourself:\n\n{folder}")


if __name__ == "__main__":
    sys.exit(main())
