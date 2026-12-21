"""First-launch notice, Upstox connection, settings and about dialogs."""

from __future__ import annotations

import os
import threading

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout,
                               QLabel, QLayout, QLineEdit, QMessageBox, QPushButton, QSpinBox, QTextBrowser, QVBoxLayout,
                               QWidget)

from .. import APP_NAME, __version__
from ..resources import read_text
from ..data.settings import DEFAULT_REDIRECT, DISCLAIMER_VERSION, Preferences, SecretStore, app_dir
from ..data.upstox_api import UpstoxError
from ..data.upstox_auth import LoginFlow, Session, validate_redirect

DEVELOPER_APPS_URL = "https://account.upstox.com/developer/apps"
LF, CRLF = chr(10), chr(13) + chr(10)

DISCLAIMER = (
    "This tool is for analytics and education only. It is not investment advice, and the author is not "
    "SEBI registered.\n\n"
    "Market data and calculated values may be delayed or inaccurate.\n\n"
    "Your API keys stay on this computer and are never sent anywhere except to Upstox to log you in.\n\n"
    "You are responsible for your own trading decisions."
)


def _title(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet("font-size: 12pt; font-weight: 600; background: transparent;")
    return lbl


def _muted(text: str, wrap=True) -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("Muted")
    lbl.setWordWrap(wrap)
    return lbl


class FullDisclaimerDialog(QDialog):
    """Shows the repository's disclaimer.md."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Full disclaimer")
        self.resize(640, 560)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 12)
        text = QTextBrowser()
        text.setOpenExternalLinks(True)
        md = read_text("disclaimer.md", DISCLAIMER)
        # Bold the "Heading:" that starts each paragraph.
        paras = []
        for para in md.replace(CRLF, LF).split(LF * 2):
            head, sep, rest = para.partition(":")
            short_head = sep and len(head) < 60 and LF not in head
            paras.append(f"**{head.strip()}:**{rest}" if short_head else para)
        text.setMarkdown((LF * 2).join(paras))
        text.setStyleSheet("QTextBrowser { padding: 8px; }")
        lay.addWidget(text)
        row = QHBoxLayout()
        row.addStretch(1)
        ok = QPushButton("Close")
        ok.clicked.connect(self.accept)
        row.addWidget(ok)
        lay.addLayout(row)


class DisclaimerDialog(QDialog):
    """Shown on first launch (and whenever the wording changes). Must be accepted."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME}: before you start")
        self.setModal(True)
        self.setMinimumWidth(480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(14)
        lay.addWidget(_title("Before you start"))
        body = QLabel(DISCLAIMER)
        body.setWordWrap(True)
        body.setStyleSheet("background: transparent; line-height: 140%;")
        lay.addWidget(body)
        row = QHBoxLayout()
        full = QPushButton("Read full disclaimer")
        full.clicked.connect(lambda: FullDisclaimerDialog(self).exec())
        row.addWidget(full)
        row.addStretch(1)
        ok = QPushButton("I understand")
        ok.setObjectName("Primary")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        row.addWidget(ok)
        lay.addLayout(row)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

    @staticmethod
    def ensure(prefs: Preferences, parent=None) -> bool:
        if prefs.disclaimer_accepted >= DISCLAIMER_VERSION:
            return True
        if DisclaimerDialog(parent).exec() != QDialog.DialogCode.Accepted:
            return False
        prefs.disclaimer_accepted = DISCLAIMER_VERSION
        prefs.save()
        return True


class _LoginRunner(QObject):
    finished = Signal(object, object)   # flow, Session or Exception

    def run(self, flow: LoginFlow):
        def target():
            try:
                self.finished.emit(flow, flow.wait())
            except Exception as exc:  # noqa: BLE001 - shown to the user
                self.finished.emit(flow, exc)
        threading.Thread(target=target, daemon=True).start()


def has_saved_login(prefs: Preferences, secrets: SecretStore) -> bool:
    return bool(prefs.api_key and secrets.get("api_secret"))


class ConnectDialog(QDialog):
    """Collects API key/secret and runs the browser login. Result: session or demo.

    ``quick`` (when the API details are already saved) shows only the login step;
    ``auto`` also opens the Upstox login page straight away.
    """

    def __init__(self, prefs: Preferences, secrets: SecretStore, parent=None, message: str = "",
                 quick: bool = False, auto: bool = False):
        super().__init__(parent)
        self.prefs, self.secrets = prefs, secrets
        self.session: Session | None = None
        self.use_demo = False
        self.flow: LoginFlow | None = None
        self.quick = quick and has_saved_login(prefs, secrets)
        self.setWindowTitle("Log in to Upstox" if self.quick else "Connect Upstox account")
        self.setMinimumWidth(540)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(12)
        lay.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)   # grow with wrapped status text
        lay.addWidget(_title("Log in to Upstox" if self.quick else "Connect your Upstox account"))
        if message:
            warn = QLabel(message)
            warn.setObjectName("Banner")
            warn.setWordWrap(True)
            lay.addWidget(warn)
        if self.quick:
            last = secrets.get("last_user", "")
            who = f" Account: {last}." if last and not prefs.hide_account_name else ""
            lay.addWidget(_muted("Your API details are saved. Upstox logins end every day at 3:30 AM, so Upstox "
                                 "asks you to log in once each morning." + who))

        self.details = QWidget()
        dl = QVBoxLayout(self.details)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(12)
        dl.addWidget(_muted("You need an Upstox API app (no coding involved). This is a one-time setup and takes about two minutes."))

        steps = QGroupBox("One-time setup")
        sl = QVBoxLayout(steps)
        sl.setSpacing(8)
        r1 = QHBoxLayout()
        r1.addWidget(QLabel("1.  Open the Upstox developer page and create a new app."))
        r1.addStretch(1)
        open_btn = QPushButton("Open page")
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(DEVELOPER_APPS_URL)))
        r1.addWidget(open_btn)
        sl.addLayout(r1)
        sl.addWidget(QLabel("2.  When asked for a Redirect URL, enter exactly:"))
        r2 = QHBoxLayout()
        r2.setContentsMargins(22, 0, 0, 0)
        self.redirect = QLineEdit(prefs.redirect_uri or DEFAULT_REDIRECT)
        self.redirect.setToolTip("Must match the Redirect URL saved in your Upstox app. Change only if port 5055 is busy.")
        r2.addWidget(self.redirect, 1)
        copy_btn = QPushButton("Copy")
        copy_btn.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.redirect.text().strip()))
        r2.addWidget(copy_btn)
        sl.addLayout(r2)
        sl.addWidget(QLabel("3.  Copy the app's API Key and API Secret into the boxes below."))
        dl.addWidget(steps)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.api_key = QLineEdit(prefs.api_key)
        self.api_key.setPlaceholderText("API Key")
        self.api_secret = QLineEdit(secrets.get("api_secret", ""))
        self.api_secret.setPlaceholderText("API Secret")
        self.api_secret.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("API Key", self.api_key)
        sec_row = QHBoxLayout()
        sec_row.addWidget(self.api_secret, 1)
        show = QCheckBox("Show")
        show.toggled.connect(lambda on: self.api_secret.setEchoMode(
            QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        sec_row.addWidget(show)
        form.addRow("API Secret", sec_row)
        self.remember = QCheckBox("Remember on this computer (stored encrypted for your Windows user)")
        self.remember.setChecked(True)
        form.addRow("", self.remember)
        dl.addLayout(form)
        lay.addWidget(self.details)
        self.details.setVisible(not self.quick)

        self.status = _muted("")
        lay.addWidget(self.status)

        buttons = QHBoxLayout()
        demo = QPushButton("Try with demo data")
        demo.setToolTip("Explore the app with synthetic prices. No account needed.")
        demo.clicked.connect(self._demo)
        buttons.addWidget(demo)
        if self.quick:
            self.details_btn = QPushButton("Change API details")
            self.details_btn.clicked.connect(self._show_details)
            buttons.addWidget(self.details_btn)
        buttons.addStretch(1)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self._cancel)
        buttons.addWidget(self.cancel_btn)
        self.login_btn = QPushButton("Log in with Upstox")
        self.login_btn.setObjectName("Primary")
        self.login_btn.setDefault(True)
        self.login_btn.clicked.connect(self._login)
        buttons.addWidget(self.login_btn)
        lay.addLayout(buttons)

        self.runner = _LoginRunner()
        self.runner.finished.connect(self._done)
        if self.quick and auto:
            QTimer.singleShot(0, self._login)

    def _show_details(self):
        self.details.show()
        self.details_btn.hide()
        self.adjustSize()

    def _set_busy(self, busy: bool, text: str = ""):
        for w in (self.api_key, self.api_secret, self.redirect):
            w.setEnabled(not busy)
        self.login_btn.setText("Open login page again" if busy else "Log in with Upstox")
        self.status.setText(text)

    def _login(self):
        if self.flow:   # already waiting: the browser tab was probably closed
            self.flow.open_page()
            return
        key, secret, uri = self.api_key.text().strip(), self.api_secret.text().strip(), self.redirect.text().strip()
        if not key or not secret:
            self.status.setText("Enter both the API Key and the API Secret.")
            return
        try:
            validate_redirect(uri)
            self.flow = LoginFlow(key, secret, uri)
            self.flow.start()
        except UpstoxError as exc:
            self.status.setText(str(exc))
            return
        self._set_busy(True, "Your browser has opened the Upstox login page. Finish logging in there; "
                             "this window will continue automatically. Closed the tab by mistake? "
                             "Click Open login page again.")
        self.runner.run(self.flow)

    def _done(self, flow, result):
        if flow is not self.flow:   # a cancelled attempt finishing late
            return
        self.flow = None
        if isinstance(result, Session):
            self.prefs.api_key = self.api_key.text().strip()
            self.prefs.redirect_uri = self.redirect.text().strip()
            self.prefs.save()
            if self.remember.isChecked():
                self.secrets.set(api_secret=self.api_secret.text().strip(), session=result.to_dict(),
                                 last_user=result.user_name or None)
            else:
                self.secrets.set(api_secret=None, session=None, last_user=None)
            self.session = result
            self.accept()
            return
        self._set_busy(False, f"Login failed: {result}")

    def _demo(self):
        self.use_demo = True
        self.accept()

    def _cancel(self):
        if self.flow:
            self.flow.cancel()
            self.flow = None
            self._set_busy(False, "Login cancelled.")
            return
        self.reject()

    def done(self, r):
        # Covers Esc and the title-bar close too, so the local login server never lingers.
        if self.flow:
            self.flow.cancel()
            self.flow = None
        super().done(r)


class SettingsDialog(QDialog):
    def __init__(self, prefs: Preferences, secrets: SecretStore, parent=None):
        super().__init__(parent)
        self.prefs, self.secrets = prefs, secrets
        self.delete_all = False
        self.setWindowTitle("Settings")
        self.setMinimumWidth(460)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)

        calc = QGroupBox("Calculation")
        f = QFormLayout(calc)
        self.rate = QDoubleSpinBox(decimals=2, minimum=0.0, maximum=20.0, singleStep=0.25, suffix=" %")
        self.rate.setValue(prefs.rate * 100)
        self.rate.setToolTip("Used only for discounting. Forwards are taken from put-call parity.")
        f.addRow("Risk-free rate", self.rate)
        self.price = QComboBox()
        for val, text in (("auto", "Bid/ask mid, last price when no quote"), ("mid", "Bid/ask mid only"),
                          ("ltp", "Last traded price")):
            self.price.addItem(text, val)
        self.price.setCurrentIndex(max(0, self.price.findData(prefs.price_source)))
        f.addRow("Option price", self.price)
        self.wing = QDoubleSpinBox(decimals=1, minimum=1.5, maximum=8.0, singleStep=0.5, suffix=" std. dev.")
        self.wing.setValue(prefs.wing_sd)
        self.wing.setToolTip("Strikes further than this from the forward are left out of the fit.")
        f.addRow("Wing cut-off", self.wing)
        lay.addWidget(calc)

        disp = QGroupBox("Display")
        g = QFormLayout(disp)
        self.maxexp = QSpinBox(minimum=2, maximum=12)
        self.maxexp.setValue(prefs.max_expiries)
        g.addRow("Expiries selected by default", self.maxexp)
        self.refresh = QSpinBox(minimum=500, maximum=10000, singleStep=250, suffix=" ms")
        self.refresh.setValue(prefs.refresh_ms)
        g.addRow("Recalculate every", self.refresh)
        lay.addWidget(disp)

        acct = QGroupBox("Account and data")
        av = QVBoxLayout(acct)
        h = QHBoxLayout()
        forget = QPushButton("Forget saved login")
        forget.setToolTip("Removes the saved API key, API secret and Upstox login. Settings and history stay.")
        forget.clicked.connect(self._forget)
        h.addWidget(forget)
        wipe = QPushButton("Delete all saved data...")
        wipe.setToolTip("Removes everything this app has saved on this computer, then closes the app.")
        wipe.clicked.connect(self._delete_all)
        h.addWidget(wipe)
        h.addStretch(1)
        av.addLayout(h)
        h2 = QHBoxLayout()
        folder = QPushButton("Open data folder")
        folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(app_dir()))))
        h2.addWidget(folder)
        h2.addStretch(1)
        av.addLayout(h2)
        lay.addWidget(acct)

        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("Save")
        ok.setObjectName("Primary")
        ok.clicked.connect(self._save)
        row.addWidget(cancel)
        row.addWidget(ok)
        lay.addLayout(row)

    def _forget(self):
        self.secrets.clear()
        self.prefs.api_key = ""
        self.prefs.save()
        QMessageBox.information(self, "Settings", "Saved login removed. You will be asked to log in next time.")

    def _delete_all(self):
        text = ("This removes everything IV Surface Studio has saved on this computer:\n\n"
                "•  API key, API secret and Upstox login\n"
                "•  Settings and window layout\n"
                "•  The IV history recorded on this computer (used for percentiles and averages; "
                "it cannot be downloaded again)\n"
                "•  The cached instrument list and the log file\n\n"
                "The app closes afterwards. Files you exported (CSV, PNG) are not touched.")
        answer = QMessageBox.warning(self, "Delete all saved data", text,
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                     QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Yes:
            self.delete_all = True
            self.accept()

    def _save(self):
        p = self.prefs
        p.rate = self.rate.value() / 100
        p.price_source = self.price.currentData()
        p.wing_sd = self.wing.value()
        p.max_expiries = self.maxexp.value()
        p.refresh_ms = self.refresh.value()
        p.save()
        self.accept()


class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"About {APP_NAME}")
        self.setMinimumWidth(460)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.addWidget(_title(f"{APP_NAME} {__version__}"))
        lay.addWidget(_muted(
            "Implied volatility surfaces for NSE and BSE F&O. Quotes come from your own Upstox account "
            "through the Upstox API. This project is independent and not affiliated with Upstox."))
        lay.addWidget(_muted(
            "Method: Black-76 implied volatility on out-of-the-money options, forwards from put-call parity, "
            "an SVI smile per expiry, and linear interpolation in total variance between expiries. "
            "IV percentiles use history recorded on this computer unless stated otherwise."))
        lay.addWidget(_muted(DISCLAIMER))
        link = QLabel('<a href="https://github.com/KapishYadavv/interpolated-volatility-surface" '
                      'style="color:#4f8cc9">Source code on GitHub</a> (MIT License)')
        link.setOpenExternalLinks(True)
        link.setStyleSheet("background: transparent;")
        lay.addWidget(link)
        row = QHBoxLayout()
        full = QPushButton("Full disclaimer")
        full.clicked.connect(lambda: FullDisclaimerDialog(self).exec())
        row.addWidget(full)
        row.addStretch(1)
        ok = QPushButton("Close")
        ok.clicked.connect(self.accept)
        row.addWidget(ok)
        lay.addLayout(row)


def open_path(path):
    os.startfile(path)  # noqa: S606 - Windows only, opens exported files
