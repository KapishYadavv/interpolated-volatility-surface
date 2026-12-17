"""Readings panel, per-expiry metrics and the option chain table."""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QGridLayout, QHeaderView, QLabel, QScrollArea, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ..core.black import implied_vol
from ..core.chain import ExpiryChain
from ..core.readings import Reading
from ..core.surface import SliceResult, SurfaceResult, _choose_price
from . import theme
from .charts import panel_header

RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
CENTER = Qt.AlignmentFlag.AlignCenter


def _fmt(x, spec="{:,.2f}", empty="–"):
    return empty if x is None or not np.isfinite(x) else spec.format(x)


class _ReadingRow(QWidget):
    def __init__(self, mono):
        super().__init__()
        self.setObjectName("Panel")
        self.setStyleSheet(f"QWidget#Panel {{ border-bottom: 1px solid {theme.BORDER}; }}")
        g = QGridLayout(self)
        g.setContentsMargins(10, 5, 10, 5)
        g.setVerticalSpacing(1)
        self.label, self.value, self.detail = QLabel(), QLabel(), QLabel()
        self.label.setStyleSheet("background: transparent;")
        self.value.setFont(mono)
        self.value.setStyleSheet("background: transparent; font-weight: 600;")
        self.value.setAlignment(RIGHT)
        self.detail.setObjectName("Muted")
        self.detail.setStyleSheet("font-size: 8pt;")
        self.detail.setWordWrap(True)
        g.addWidget(self.label, 0, 0)
        g.addWidget(self.value, 0, 1)
        g.addWidget(self.detail, 1, 0, 1, 2)
        g.setColumnStretch(0, 1)


class ReadingsPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Panel")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head, _ = panel_header("Readings")
        lay.addWidget(head)
        body = QWidget()
        body.setObjectName("Panel")
        self.list = QVBoxLayout(body)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(0)
        self.list.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)
        self.rows: list[_ReadingRow] = []
        self.mono = theme.mono_font(9)

    def set_readings(self, readings: list[Reading]):
        while len(self.rows) < len(readings):
            row = _ReadingRow(self.mono)
            self.list.insertWidget(len(self.rows), row)
            self.rows.append(row)
        for i, row in enumerate(self.rows):
            if i < len(readings):
                rd = readings[i]
                row.label.setText(rd.label)
                row.value.setText(rd.value)
                row.detail.setText(rd.detail)
                row.detail.setVisible(bool(rd.detail))
                row.show()
            else:
                row.hide()


class _Table(QTableWidget):
    def __init__(self, headers: list[str]):
        super().__init__(0, len(headers))
        self.setHorizontalHeaderLabels(headers)
        self.verticalHeader().hide()
        self.setAlternatingRowColors(True)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setShowGrid(False)
        self.setFont(theme.mono_font(9))
        self.verticalHeader().setDefaultSectionSize(22)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.horizontalHeader().setDefaultAlignment(CENTER)

    def cell(self, r, c, text, align=RIGHT, color=None, bg=None):
        it = self.item(r, c)
        if it is None:
            it = QTableWidgetItem()
            self.setItem(r, c, it)
        it.setText(text)
        it.setTextAlignment(align)
        it.setForeground(QBrush(QColor(color or theme.TEXT)))
        it.setBackground(QBrush(QColor(bg)) if bg else QBrush())


class ExpiryTable(_Table):
    HEAD = ["Expiry", "Days", "Forward", "ATM IV", "25Δ RR", "25Δ BF", "Quotes used", "Fit error"]

    def __init__(self):
        super().__init__(self.HEAD)
        self.setToolTip("25Δ RR: 25-delta call IV minus 25-delta put IV.\n"
                        "25Δ BF: average of the two minus ATM IV.\nFit error: RMS gap between fitted smile and quotes.")

    def update_rows(self, res: SurfaceResult):
        self.setRowCount(len(res.slices))
        for r, s in enumerate(res.slices):
            self.cell(r, 0, f"{s.expiry:%d %b %Y}", Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.cell(r, 1, f"{s.days:.1f}")
            self.cell(r, 2, _fmt(s.forward))
            self.cell(r, 3, _fmt(s.atm_iv * 100, "{:.2f}%"))
            self.cell(r, 4, _fmt(s.rr25 * 100, "{:+.2f}"), color=theme.PUT if s.rr25 < 0 else theme.CALL)
            self.cell(r, 5, _fmt(s.bf25 * 100, "{:+.2f}"))
            self.cell(r, 6, str(s.n_points))
            self.cell(r, 7, _fmt(s.rmse * 100, "{:.2f} pts"),
                      color=theme.WARN if np.isfinite(s.rmse) and s.rmse > 0.01 else None)


class ChainTable(QWidget):
    HEAD = ["OI", "Bid", "Ask", "LTP", "IV", "Strike", "IV", "LTP", "Bid", "Ask", "OI"]

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.caption = QLabel("")
        self.caption.setObjectName("Muted")
        self.caption.setContentsMargins(10, 4, 10, 4)
        lay.addWidget(self.caption)
        self.table = _Table(self.HEAD)
        self.table.setAlternatingRowColors(False)
        lay.addWidget(self.table, 1)
        self._centered_for = None

    def update_chain(self, chain: ExpiryChain | None, sl: SliceResult | None, price_source: str, max_spread: float):
        t = self.table
        if chain is None or sl is None:
            t.setRowCount(0)
            self.caption.setText("")
            return
        self.caption.setText(f"CALLS   ·   {sl.expiry:%d %b %Y}   ·   forward {sl.forward:,.2f}   ·   PUTS"
                             "      (IV from the bid/ask mid of each option; ITM rows shaded)")
        c_px = _choose_price(chain.call_bid, chain.call_ask, chain.call_ltp, price_source, max_spread)
        p_px = _choose_price(chain.put_bid, chain.put_ask, chain.put_ltp, price_source, max_spread)
        K = chain.strikes
        c_iv = implied_vol(c_px, sl.forward, K, sl.T, sl.df, True) * 100
        p_iv = implied_vol(p_px, sl.forward, K, sl.T, sl.df, False) * 100
        t.setRowCount(K.size)
        itm = "#1f2833"
        atm_row = int(np.argmin(np.abs(K - sl.forward))) if K.size else 0
        for r in range(K.size):
            cbg = itm if K[r] < sl.forward else None
            pbg = itm if K[r] > sl.forward else None
            vals = [
                (_fmt(chain.call_oi[r], "{:,.0f}"), cbg, None), (_fmt(chain.call_bid[r]), cbg, None),
                (_fmt(chain.call_ask[r]), cbg, None), (_fmt(chain.call_ltp[r]), cbg, None),
                (_fmt(c_iv[r], "{:.2f}"), cbg, theme.CALL),
                (f"{K[r]:,.0f}" if K[r] == int(K[r]) else f"{K[r]:,.2f}", "#232a33" if r == atm_row else theme.PANEL_ALT, None),
                (_fmt(p_iv[r], "{:.2f}"), pbg, theme.PUT), (_fmt(chain.put_ltp[r]), pbg, None),
                (_fmt(chain.put_bid[r]), pbg, None), (_fmt(chain.put_ask[r]), pbg, None),
                (_fmt(chain.put_oi[r], "{:,.0f}"), pbg, None),
            ]
            for c, (text, bg, col) in enumerate(vals):
                t.cell(r, c, text, CENTER if c == 5 else RIGHT, col, bg)
        key = (chain.expiry, K.size)
        if self._centered_for != key:
            self._centered_for = key
            # Defer until the table has laid out, otherwise the scroll is lost on first show.
            QTimer.singleShot(0, lambda: t.scrollToItem(t.item(atm_row, 5), QAbstractItemView.ScrollHint.PositionAtCenter))
