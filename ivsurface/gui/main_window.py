"""Main application window."""

from __future__ import annotations

import csv
from datetime import datetime

import numpy as np
from PySide6.QtCore import QByteArray, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices
from PySide6.QtWidgets import (QComboBox, QCompleter, QFileDialog, QHBoxLayout, QLabel, QMainWindow, QMenu,
                               QMessageBox, QPushButton, QSplitter, QTabWidget, QToolButton, QVBoxLayout, QWidget)

from .. import APP_NAME
from ..core.surface import SurfaceConfig
from ..core.timeutil import now_ist
from ..data.broker import BROKERS, Session, broker_info
from ..data.settings import Preferences, SecretStore
from . import theme
from .charts import X_AXES, SmileChart, Surface3D, TermChart
from .dialogs import AboutDialog, ConnectDialog, FullDisclaimerDialog, SettingsDialog
from .tables import ChainTable, ExpiryTable, ReadingsPanel
from .worker import Payload, Worker

STATE_COLORS = {"live": theme.UP, "polling": theme.WARN, "demo": theme.MUTED, "connecting": theme.ACCENT,
                "error": theme.DOWN, "expired": theme.DOWN, "idle": theme.FAINT}
STATE_TEXT = {"live": "LIVE", "polling": "POLLING", "demo": "DEMO", "connecting": "CONNECTING",
              "error": "ERROR", "expired": "LOGGED OUT", "idle": "NOT CONNECTED"}
SETUP_GUIDE = "https://github.com/KapishYadavv/interpolated-volatility-surface#connecting-your-broker-account"


class MainWindow(QMainWindow):
    req_demo = Signal()
    req_broker = Signal(object)       # Session
    req_expiries = Signal(str)
    req_open = Signal(str, list)
    req_config = Signal(object)
    req_interval = Signal(int)
    req_pause = Signal(bool)
    req_shutdown = Signal()

    def __init__(self, prefs: Preferences, secrets: SecretStore):
        super().__init__()
        self.prefs, self.secrets = prefs, secrets
        self.kind = None
        self.session: Session | None = None
        self.acct_name: str | None = None   # None unless a broker account is connected
        self.wipe_requested = False
        self.payload: Payload | None = None
        self.current_und: str | None = None
        self.expiry_actions: list[QAction] = []
        self.setWindowTitle(APP_NAME)
        self.resize(1440, 900)
        if prefs.window_geometry:
            self.restoreGeometry(QByteArray.fromBase64(prefs.window_geometry.encode()))

        self._build_menu()
        self._build_body()
        self._build_status()
        self._start_worker()
        self.open_timer = QTimer(self, singleShot=True, interval=700)
        self.open_timer.timeout.connect(self._open_selected)

    # ------------------------------------------------------------ layout ----

    def _build_menu(self):
        mb = self.menuBar()
        f = mb.addMenu("&File")
        self.act_grid = f.addAction("Export surface grid (CSV)...", self.export_grid)
        self.act_points = f.addAction("Export market points (CSV)...", self.export_points)
        self.act_png = f.addAction("Save surface image (PNG)...", self.export_png)
        f.addSeparator()
        f.addAction("Settings...", self.open_settings)
        f.addSeparator()
        f.addAction("Exit", self.close)
        a = mb.addMenu("&Account")
        a.addAction("Connect broker account...", lambda: self.prompt_login())
        a.addAction("Use demo data", self.use_demo)
        a.addSeparator()
        a.addAction("Log out", self.logout)
        v = mb.addMenu("&View")
        grp = QActionGroup(self)
        for key, text in X_AXES.items():
            act = v.addAction(text)
            act.setCheckable(True)
            act.setChecked(key == self.prefs.x_axis)
            act.triggered.connect(lambda _=False, k=key: self.set_x_axis(k))
            grp.addAction(act)
        v.addSeparator()
        self.act_hide_name = v.addAction("Hide account name")
        self.act_hide_name.setCheckable(True)
        self.act_hide_name.setChecked(self.prefs.hide_account_name)
        self.act_hide_name.setToolTip("Show only the broker, e.g. \"Zerodha connected\", for screenshots and "
                                      "screen sharing.")
        self.act_hide_name.toggled.connect(self.set_hide_account)
        h = mb.addMenu("&Help")
        h.addAction("Broker setup guide", lambda: QDesktopServices.openUrl(QUrl(SETUP_GUIDE)))
        h.addAction("Full disclaimer", lambda: FullDisclaimerDialog(self).exec())
        h.addAction(f"About {APP_NAME}", lambda: AboutDialog(self).exec())

    def _build_body(self):
        root = QWidget()
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        bar = QWidget()
        bar.setObjectName("TopBar")
        h = QHBoxLayout(bar)
        h.setContentsMargins(10, 6, 10, 6)
        h.setSpacing(8)
        h.addWidget(QLabel("Underlying"))
        self.und_box = QComboBox()
        self.und_box.setEditable(True)
        self.und_box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.und_box.setMinimumWidth(300)
        self.und_box.lineEdit().setPlaceholderText("Type to search, e.g. NIFTY or RELIANCE")
        comp = self.und_box.completer()
        comp.setFilterMode(Qt.MatchFlag.MatchContains)
        comp.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.und_box.activated.connect(self._und_activated)
        h.addWidget(self.und_box)
        self.exp_btn = QToolButton()
        self.exp_btn.setText("Expiries")
        self.exp_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.exp_menu = QMenu(self)
        self.exp_btn.setMenu(self.exp_menu)
        h.addWidget(self.exp_btn)
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setCheckable(True)
        self.pause_btn.setToolTip("Freeze the display. Data keeps arriving in the background.")
        self.pause_btn.toggled.connect(self._pause)
        h.addWidget(self.pause_btn)
        h.addStretch(1)
        self.spot_lbl = QLabel("")
        self.spot_lbl.setFont(theme.mono_font(10))
        self.spot_lbl.setStyleSheet("background: transparent; font-weight: 600;")
        h.addWidget(self.spot_lbl)
        h.addSpacing(16)
        self.acct_lbl = QLabel("Not connected")
        self.acct_lbl.setObjectName("Muted")
        h.addWidget(self.acct_lbl)
        self.connect_btn = QPushButton("Connect account")
        self.connect_btn.setObjectName("Primary")
        self.connect_btn.clicked.connect(lambda: self.prompt_login())
        h.addWidget(self.connect_btn)
        outer.addWidget(bar)

        self.banner = QLabel("")
        self.banner.setObjectName("Banner")
        self.banner.setWordWrap(True)
        self.banner.hide()
        outer.addWidget(self.banner)

        self.surface = Surface3D()
        self.surface.set_mode(self.prefs.x_axis)
        self.smile = SmileChart()
        self.smile.set_mode(self.prefs.x_axis)
        self.smile.expiry_changed.connect(lambda _: self._refresh_chain())
        self.term = TermChart()
        self.readings = ReadingsPanel()
        self.surface.axis_box.currentIndexChanged.connect(
            lambda _: self.set_x_axis(self.surface.axis_box.currentData(), from_surface=True))

        right = QSplitter(Qt.Orientation.Vertical)
        right.addWidget(self.readings)
        right.addWidget(self.smile)
        right.addWidget(self.term)
        right.setSizes([330, 330, 200])
        top = QSplitter(Qt.Orientation.Horizontal)
        top.addWidget(self.surface)
        top.addWidget(right)
        top.setSizes([860, 560])

        self.tabs = QTabWidget()
        self.exp_table = ExpiryTable()
        self.chain = ChainTable()
        self.tabs.addTab(self.exp_table, "Expiries")
        self.tabs.addTab(self.chain, "Option chain")
        self.tabs.currentChanged.connect(lambda _: self._refresh_chain())

        main = QSplitter(Qt.Orientation.Vertical)
        main.addWidget(top)
        main.addWidget(self.tabs)
        main.setSizes([600, 250])
        outer.addWidget(main, 1)
        self.setCentralWidget(root)

    def _build_status(self):
        sb = self.statusBar()
        sb.setSizeGripEnabled(False)
        self.state_lbl = QLabel()
        self.state_lbl.setFont(theme.mono_font(8))
        self.msg_lbl = QLabel("")
        self.time_lbl = QLabel("")
        self.time_lbl.setFont(theme.mono_font(8))
        sb.addWidget(self.state_lbl)
        sb.addWidget(self.msg_lbl, 1)
        sb.addPermanentWidget(self.time_lbl)
        self.set_state("idle", "Connect your Upstox or Zerodha account, or try the demo data.")

    def _start_worker(self):
        self.thread_ = QThread(self)
        self.worker = Worker()
        self.worker.moveToThread(self.thread_)
        self.thread_.started.connect(self.worker.start)
        self.req_demo.connect(self.worker.init_demo)
        self.req_broker.connect(self.worker.init_broker)
        self.req_expiries.connect(self.worker.list_expiries)
        self.req_open.connect(self.worker.open)
        self.req_config.connect(self.worker.set_config)
        self.req_interval.connect(self.worker.set_interval)
        self.req_pause.connect(self.worker.set_paused)
        self.req_shutdown.connect(self.worker.shutdown)
        self.worker.ready.connect(self._on_ready)
        self.worker.expiries.connect(self._on_expiries)
        self.worker.updated.connect(self._on_update)
        self.worker.status.connect(self.set_state)
        self.worker.failed.connect(self._on_failed)
        self.worker.expired.connect(self._on_expired)
        self.worker.profile.connect(self._set_account)
        self.thread_.start()
        self._push_config()

    def _push_config(self):
        p = self.prefs
        self.req_config.emit(SurfaceConfig(rate=p.rate, price_source=p.price_source, wing_sd=p.wing_sd))
        self.req_interval.emit(p.refresh_ms)

    # ------------------------------------------------------------- state ----

    def set_state(self, state: str, msg: str):
        col = STATE_COLORS.get(state, theme.MUTED)
        self.state_lbl.setText(f"<span style='color:{col}'>●</span> {STATE_TEXT.get(state, state.upper())}")
        self.msg_lbl.setText(msg)

    def show_banner(self, text: str, error: bool = False):
        if not text:
            self.banner.hide()
            return
        self.banner.setObjectName("ErrorBanner" if error else "Banner")
        self.banner.style().unpolish(self.banner)
        self.banner.style().polish(self.banner)
        self.banner.setText(text)
        self.banner.show()

    # ------------------------------------------------------------- login ----

    def start(self):
        sess = Session.from_dict(self.secrets.get("session"))
        if sess and sess.valid:
            self.connect_session(sess)
        else:
            # API details saved: go straight to the broker's login page (logins end every morning).
            QTimer.singleShot(150, lambda: self.prompt_login(quick=True, auto=True))

    def prompt_login(self, message: str = "", quick: bool = False, auto: bool = False):
        dlg = ConnectDialog(self.prefs, self.secrets, self, message, quick=quick, auto=auto)
        if dlg.exec() != ConnectDialog.DialogCode.Accepted:
            if self.kind is None:
                self.set_state("idle", "Not connected. Use Account > Connect, or Account > Use demo data.")
            return
        if dlg.use_demo:
            self.use_demo()
        elif dlg.session:
            self.connect_session(dlg.session)
            # The browser had focus during the login; bring the app back (Windows may only flash the taskbar).
            self.raise_()
            self.activateWindow()

    def _broker_name(self) -> str:
        return broker_info(self.session.broker if self.session else self.prefs.broker).name

    def _set_account(self, name: str):
        self.acct_name = name
        broker = self._broker_name()
        self.acct_lbl.setText(f"{broker}: {name}" if name and not self.prefs.hide_account_name
                              else f"{broker} connected")

    def set_hide_account(self, hide: bool):
        self.prefs.hide_account_name = hide
        self.prefs.save()
        if self.acct_name is not None:
            self._set_account(self.acct_name)

    def connect_session(self, sess: Session):
        self.session = sess
        self._set_account(sess.user_name)
        self.connect_btn.setText("Switch account")
        self.connect_btn.setObjectName("")
        self.connect_btn.style().unpolish(self.connect_btn)
        self.connect_btn.style().polish(self.connect_btn)
        self.show_banner("")
        self.set_state("connecting", f"Connecting to {self._broker_name()}...")
        self.req_broker.emit(sess)

    def use_demo(self):
        self.acct_name = None
        self.acct_lbl.setText("Demo data")
        self.set_state("connecting", "Starting demo market...")
        self.req_demo.emit()

    def logout(self):
        self.secrets.set(session=None)
        self.session = None
        self.acct_name = None
        self.acct_lbl.setText("Not connected")
        self.connect_btn.setText("Connect account")
        self.prompt_login()

    def _on_failed(self, msg: str):
        self.set_state("error", msg)
        self.show_banner(msg, error=True)

    def _on_expired(self):
        self.secrets.set(session=None)
        info = broker_info(self.session.broker if self.session else self.prefs.broker)
        self.set_state("expired", f"{info.name} session ended.")
        self.prompt_login(f"Your {info.name} session has ended. {info.name} sessions expire every day at "
                          f"{info.session_end}. Log in again to continue.", quick=True)

    # -------------------------------------------------------- selection ----

    def _on_ready(self, kind: str, unds: list):
        self.kind = kind
        self.payload = None
        self.und_box.blockSignals(True)
        self.und_box.clear()
        for uid, label in unds:
            self.und_box.addItem(label, uid)
        want = self.prefs.last_underlying if kind in BROKERS else None
        idx = self.und_box.findData(want) if want else 0
        self.und_box.setCurrentIndex(max(0, idx))
        self.und_box.blockSignals(False)
        if kind == "demo":
            self.show_banner("Demo mode: prices are synthetic and do not reflect the market. "
                             "Connect your Upstox or Zerodha account for real data.")
        else:
            self.show_banner("")
        self._und_activated(self.und_box.currentIndex())

    def _und_activated(self, idx: int):
        uid = self.und_box.itemData(idx)
        if uid is None:
            return
        self.current_und = uid
        if self.kind in BROKERS:
            self.prefs.last_underlying = uid
        self.surface.set_placeholder(f"Loading {uid}...")
        self.req_expiries.emit(uid)

    def _on_expiries(self, uid: str, exps: list):
        if uid != self.current_und:
            return
        self.exp_menu.clear()
        self.expiry_actions = []
        months = {}
        for e in exps:
            months.setdefault((e.year, e.month), []).append(e)
        monthly = {max(v) for v in months.values()}
        for i, e in enumerate(exps[:24]):
            tag = "monthly" if e in monthly else "weekly"
            act = self.exp_menu.addAction(f"{e:%d %b %Y}    {tag}")
            act.setCheckable(True)
            act.setChecked(i < self.prefs.max_expiries)
            act.setData(e)
            act.toggled.connect(lambda _: self.open_timer.start())
            self.expiry_actions.append(act)
        self.exp_menu.addSeparator()
        self.exp_menu.addAction("Select nearest " + str(self.prefs.max_expiries), self._select_default)
        self._open_selected()

    def _select_default(self):
        for i, a in enumerate(self.expiry_actions):
            a.blockSignals(True)
            a.setChecked(i < self.prefs.max_expiries)
            a.blockSignals(False)
        self._open_selected()

    def _open_selected(self):
        exps = [a.data() for a in self.expiry_actions if a.isChecked()]
        self.exp_btn.setText(f"Expiries: {len(exps)} selected")
        if not exps or self.current_und is None:
            return
        self.req_open.emit(self.current_und, exps)

    def _pause(self, on: bool):
        self.pause_btn.setText("Resume" if on else "Pause")
        self.req_pause.emit(on)

    def set_x_axis(self, key: str, from_surface: bool = False):
        self.prefs.x_axis = key
        if not from_surface:
            self.surface.set_mode(key)
        self.smile.set_mode(key)

    # ------------------------------------------------------------ update ----

    def _on_update(self, p: Payload):
        if p.snapshot.underlying != self.current_und:
            return
        self.payload = p
        res = p.result
        self.surface.update_surface(res)
        self.smile.update_smile(res)
        self.term.update_term(res, p.cm30)
        self.readings.set_readings(p.readings)
        self.exp_table.update_rows(res)
        self._refresh_chain()

        self.spot_lbl.setText(f"{p.snapshot.underlying}  {p.snapshot.spot:,.2f}" if np.isfinite(p.snapshot.spot) else "")
        self.set_state(p.state, p.message)
        ts = p.snapshot.timestamp.astimezone(now_ist().tzinfo)
        self.time_lbl.setText(f"Data {ts:%H:%M:%S} IST   ·   calc {p.compute_ms:.0f} ms")
        if self.kind in BROKERS:
            if p.two_sided_share < 0.2:
                self.show_banner("Most options have no live bid/ask right now (market closed or illiquid contract). "
                                 "Values use last traded prices and may be stale.")
            elif res.warnings and not res.slices:
                self.show_banner(res.warnings[-1])
            else:
                self.show_banner("")

    def _refresh_chain(self):
        p = self.payload
        if p is None or self.tabs.currentWidget() is not self.chain:
            return
        sl = self.smile.current_slice()
        chain = next((e for e in p.snapshot.expiries if sl is not None and e.expiry == sl.expiry), None)
        self.chain.update_chain(chain, sl, p.config.price_source, p.config.max_rel_spread)

    # ------------------------------------------------------------ export ----

    def _save_path(self, what: str, ext: str) -> str | None:
        if self.payload is None:
            QMessageBox.information(self, APP_NAME, "Nothing to export yet.")
            return None
        name = f"{self.payload.snapshot.underlying}_{what}_{datetime.now():%Y%m%d_%H%M}.{ext}".replace(" ", "_")
        path, _ = QFileDialog.getSaveFileName(self, "Save", name, f"{ext.upper()} files (*.{ext})")
        return path or None

    def export_grid(self):
        path = self._save_path("surface", "csv")
        if not path:
            return
        res = self.payload.result
        if res.grid_iv is None:
            QMessageBox.information(self, APP_NAME, "A surface needs at least two expiries with data.")
            return
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["days_to_expiry", "strike", "moneyness_pct", "log_moneyness", "iv_pct"])
            for r, d in enumerate(res.grid_days):
                for c in range(res.grid_k.shape[1]):
                    w.writerow([f"{d:.3f}", f"{res.grid_strike[r, c]:.2f}", f"{100 * np.exp(res.grid_k[r, c]):.3f}",
                                f"{res.grid_k[r, c]:.5f}", f"{100 * res.grid_iv[r, c]:.4f}"])

    def export_points(self):
        path = self._save_path("points", "csv")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["expiry", "days", "forward", "strike", "type", "price", "iv_mid_pct", "iv_bid_pct",
                        "iv_ask_pct", "used_in_fit"])
            for s in self.payload.result.slices:
                for i, K in enumerate(s.strikes):
                    if not np.isfinite(s.iv[i]):
                        continue
                    w.writerow([f"{s.expiry:%Y-%m-%d}", f"{s.days:.3f}", f"{s.forward:.2f}", f"{K:g}",
                                "CE" if s.is_call[i] else "PE", f"{s.price[i]:.2f}", f"{100 * s.iv[i]:.4f}",
                                "" if not np.isfinite(s.iv_bid[i]) else f"{100 * s.iv_bid[i]:.4f}",
                                "" if not np.isfinite(s.iv_ask[i]) else f"{100 * s.iv_ask[i]:.4f}", int(s.used[i])])

    def export_png(self):
        path = self._save_path("surface", "png")
        if path:
            self.surface.save_png(path)

    # ---------------------------------------------------------- settings ----

    def open_settings(self):
        dlg = SettingsDialog(self.prefs, self.secrets, self)
        if not dlg.exec():
            return
        if dlg.delete_all:
            # The folder is removed in app.main() once the worker, log and lock have let go of it.
            self.wipe_requested = True
            self.close()
            return
        self._push_config()

    def closeEvent(self, ev):
        if not self.wipe_requested:
            self.prefs.window_geometry = bytes(self.saveGeometry().toBase64()).decode()
            self.prefs.save()
        self.req_shutdown.emit()
        self.thread_.quit()
        self.thread_.wait(3000)
        super().closeEvent(ev)
