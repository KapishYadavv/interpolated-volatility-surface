import csv
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

pytest.importorskip("PySide6")
from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _wait_for(pred, timeout_ms=20000):
    loop = QEventLoop()
    poll = QTimer(interval=50)
    poll.timeout.connect(lambda: pred() and loop.quit())
    QTimer.singleShot(timeout_ms, loop.quit)
    poll.start()
    loop.exec()
    poll.stop()
    return pred()


def test_demo_end_to_end(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from ivsurface.data.settings import Preferences, SecretStore
    from ivsurface.gui import theme
    from ivsurface.gui.main_window import MainWindow

    theme.apply(qapp)
    prefs = Preferences(disclaimer_accepted=1)
    win = MainWindow(prefs, SecretStore(tmp_path / "s.bin"))
    win.show()
    try:
        win.use_demo()
        assert _wait_for(lambda: win.payload is not None and win.payload.result.grid_iv is not None)
        p = win.payload
        assert len(p.result.slices) == prefs.max_expiries
        assert win.exp_table.rowCount() == len(p.result.slices)
        labels = [r.label.text() for r in win.readings.rows if r.isVisible()]
        assert "30-day ATM IV" in labels and "Term structure" in labels
        assert win.banner.isVisible() and "Demo" in win.banner.text()

        # Hovering a market point identifies that exact option, on the smile and on the 3D surface.
        import numpy as np
        from mpl_toolkits.mplot3d import proj3d
        from ivsurface.gui.charts import option_text

        sm = win.smile
        x, y, idx = sm._pts
        hit = sm._pick_point(x[3], y[3], sm.plot.getPlotItem().vb.viewPixelSize())
        assert hit[2] == option_text(p.result.underlying, sm.current_slice(), int(idx[3]))
        assert sm._pick_point(x[3], y[3] + 50, sm.plot.getPlotItem().vb.viewPixelSize()) is None

        surf = win.surface
        (xs, ys, zs), keys = surf._pts
        x2, y2, _ = proj3d.proj_transform(xs, ys, zs, surf.ax.get_proj())
        disp = surf.ax.transData.transform(np.column_stack([x2, y2]))
        surf._mouse = tuple(disp[5])
        surf._set_hit(surf._pick())
        assert surf._hl.get_visible() and np.allclose(disp[keys.index(surf._hit_key)], disp[5])
        si, oi = surf._hit_key
        assert surf.hovered_text().startswith(f"{p.result.underlying} {p.result.slices[si].expiry:%d %b %Y}")
        surf._set_hit(None)
        assert not surf._hl.get_visible() and surf.hovered_text() == ""

        win.tabs.setCurrentWidget(win.chain)
        assert win.chain.table.rowCount() > 20

        win._save_path = lambda what, ext: str(tmp_path / f"{what}.{ext}")
        win.export_grid()
        win.export_points()
        rows = list(csv.reader(open(tmp_path / "surface.csv", encoding="utf-8")))
        assert rows[0][0] == "days_to_expiry" and len(rows) > 100
        pts = list(csv.reader(open(tmp_path / "points.csv", encoding="utf-8")))
        assert pts[0][4] == "type" and {r[4] for r in pts[1:]} == {"CE", "PE"}
    finally:
        win.close()


def test_quick_login_opens_browser_straight_away(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from ivsurface.data import upstox_auth
    from ivsurface.data.settings import Preferences, SecretStore
    from ivsurface.gui.dialogs import ConnectDialog

    opened = []
    monkeypatch.setattr(upstox_auth.webbrowser, "open", opened.append)
    prefs = Preferences(disclaimer_accepted=1, api_key="KEY", redirect_uri="http://127.0.0.1:5079/callback")
    secrets = SecretStore(tmp_path / "s.bin")
    secrets.set(api_secret="SECRET", last_user="Test User")

    dlg = ConnectDialog(prefs, secrets, quick=True, auto=True)
    dlg.show()
    try:
        assert dlg.quick and not dlg.details.isVisible()
        assert _wait_for(lambda: len(opened) == 1, 3000) and "client_id=KEY" in opened[0]
        assert dlg.login_btn.text() == "Open login page again"
        dlg.login_btn.click()   # tab closed by mistake: same attempt, page opened again
        assert len(opened) == 2 and opened[1] == opened[0]
        dlg.details_btn.click()
        assert dlg.details.isVisible()
    finally:
        dlg.reject()
    assert dlg.flow is None

    prefs.hide_account_name = True
    assert ConnectDialog(prefs, secrets, quick=True).quick
    # Without a saved secret the full setup is shown even when quick is asked for.
    assert not ConnectDialog(prefs, SecretStore(tmp_path / "empty.bin"), quick=True).quick


def test_hide_account_name(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from ivsurface.data.settings import Preferences, SecretStore
    from ivsurface.gui.main_window import MainWindow

    win = MainWindow(Preferences(disclaimer_accepted=1), SecretStore(tmp_path / "s.bin"))
    try:
        win._set_account("Test User")
        assert win.acct_lbl.text() == "Upstox: Test User"
        win.act_hide_name.setChecked(True)
        assert win.acct_lbl.text() == "Upstox connected" and win.prefs.hide_account_name
        assert Preferences.load().hide_account_name
        win.act_hide_name.setChecked(False)
        assert win.acct_lbl.text() == "Upstox: Test User"
        win.use_demo()
        win.act_hide_name.setChecked(True)
        assert win.acct_lbl.text() == "Demo data"
    finally:
        win.close()
