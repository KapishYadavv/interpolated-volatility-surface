"""Charts: 3D surface (matplotlib), smile and term structure (pyqtgraph)."""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from matplotlib import cm, colors
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.transforms import IdentityTransform
from mpl_toolkits.mplot3d import proj3d
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QToolTip, QVBoxLayout, QWidget

from ..core.surface import SliceResult, SurfaceResult
from . import theme

pg.setConfigOptions(antialias=True, background=theme.PANEL, foreground=theme.MUTED)

X_AXES = {
    "moneyness": "Moneyness K/F (%)",
    "strike": "Strike",
    "logm": "Log-moneyness ln(K/F)",
}
CMAP = colors.LinearSegmentedColormap.from_list(
    "ivs", ["#24456b", "#2f7a8a", "#6aa57f", "#d2b866", "#d77a4a", "#b8423c"])


def x_values(mode: str, k, strikes):
    if mode == "strike":
        return strikes
    if mode == "logm":
        return k
    return 100.0 * np.exp(k)


def fmt_strike(K: float) -> str:
    return f"{K:,.0f}" if K == int(K) else f"{K:,.2f}"


def option_text(underlying: str, sl: SliceResult, i: int) -> str:
    """Describe one market quote of a slice: the contract, its price and IVs."""
    side = "CE" if sl.is_call[i] else "PE"
    lines = [f"{underlying} {sl.expiry:%d %b %Y} {fmt_strike(sl.strikes[i])} {side}".strip(),
             f"IV {sl.iv[i] * 100:.2f}%"]
    if np.isfinite(sl.iv_bid[i]) and np.isfinite(sl.iv_ask[i]):
        lines[1] += f"   bid/ask IV {sl.iv_bid[i] * 100:.2f} - {sl.iv_ask[i] * 100:.2f}%"
    lines.append(f"Price {sl.price[i]:,.2f}   K/F {100 * np.exp(sl.k[i]):.1f}%")
    if not sl.used[i]:
        lines[-1] += "   (left out of the fit)"
    return "\n".join(lines)


HIT_RADIUS = 8  # pixels


def panel_header(title: str) -> tuple[QWidget, QHBoxLayout]:
    w = QWidget()
    w.setObjectName("Panel")
    h = QHBoxLayout(w)
    h.setContentsMargins(10, 6, 8, 4)
    lbl = QLabel(title.upper())
    lbl.setObjectName("PanelTitle")
    h.addWidget(lbl)
    h.addStretch(1)
    return w, h


class Surface3D(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Panel")
        self.mode = "moneyness"
        self.show_points = True
        self.res: SurfaceResult | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head, h = panel_header("Implied volatility surface")
        self.axis_box = QComboBox()
        for key, text in X_AXES.items():
            self.axis_box.addItem(text, key)
        self.axis_box.currentIndexChanged.connect(lambda _: self.set_mode(self.axis_box.currentData()))
        h.addWidget(QLabel("X axis"))
        h.addWidget(self.axis_box)
        self.points_box = QComboBox()
        self.points_box.addItems(["Market points: on", "Market points: off"])
        self.points_box.currentIndexChanged.connect(self._toggle_points)
        h.addWidget(self.points_box)
        lay.addWidget(head)

        self.fig = Figure(facecolor=theme.PANEL)
        self.canvas = FigureCanvasQTAgg(self.fig)
        self.canvas.setStyleSheet(f"background: {theme.PANEL};")
        lay.addWidget(self.canvas, 1)
        self.ax = self.fig.add_subplot(111, projection="3d", computed_zorder=False)
        self.fig.subplots_adjust(left=0, right=0.92, bottom=0.02, top=1)
        self.cax = self.fig.add_axes([0.93, 0.25, 0.012, 0.5])
        self.norm = colors.Normalize(0, 1)
        self.cbar = self.fig.colorbar(cm.ScalarMappable(norm=self.norm, cmap=CMAP), cax=self.cax)
        self._style_cbar()
        self.elev, self.azim = 26, -60
        self.drawn = False
        # Hovered market point: ring drawn in display pixels, details in a tooltip.
        self._pts = None        # (xyz arrays, [(slice, option)] keys) of the plotted points
        self._mouse = None
        self._hit_key = None
        self._hl = Line2D([], [], linestyle="none", marker="o", markersize=8, markeredgewidth=1.6,
                          markeredgecolor=theme.TEXT, transform=IdentityTransform(), zorder=10, visible=False)
        self.fig.add_artist(self._hl)
        self.canvas.mpl_connect("motion_notify_event", self._moved)
        self.canvas.mpl_connect("figure_leave_event", self._left)
        self.placeholder = "Waiting for data"
        self._empty()

    def _style_cbar(self):
        self.cax.tick_params(colors=theme.MUTED, labelsize=7, length=2)
        self.cbar.outline.set_edgecolor(theme.BORDER)
        self.cax.set_title("IV %", color=theme.MUTED, fontsize=7, pad=6)

    def _style_axes(self):
        ax = self.ax
        ax.set_facecolor(theme.PANEL)
        for a in (ax.xaxis, ax.yaxis, ax.zaxis):
            a.set_pane_color((0.11, 0.125, 0.145, 1.0))
            a._axinfo["grid"].update(color=(0.25, 0.27, 0.31, 0.6), linewidth=0.5)
            a.line.set_color(theme.BORDER)
            a.label.set_color(theme.MUTED)
            a.label.set_fontsize(8)
        ax.tick_params(colors=theme.MUTED, labelsize=7, pad=1)

    def _empty(self):
        self._pts = None
        self._set_hit(None, redraw=False)
        self.ax.cla()
        self._style_axes()
        self.ax.set_xticks([]), self.ax.set_yticks([]), self.ax.set_zticks([])
        self.ax.text2D(0.5, 0.5, self.placeholder, transform=self.ax.transAxes, ha="center", color=theme.MUTED)
        self.canvas.draw_idle()

    def set_placeholder(self, text: str):
        self.placeholder = text
        if self.res is None or self.res.grid_iv is None:
            self._empty()

    def set_mode(self, mode: str):
        self.mode = mode
        self.axis_box.blockSignals(True)
        self.axis_box.setCurrentIndex(max(0, self.axis_box.findData(mode)))
        self.axis_box.blockSignals(False)
        if self.res is not None:
            self.update_surface(self.res, force=True)

    def _toggle_points(self, idx):
        self.show_points = idx == 0
        if self.res is not None:
            self.update_surface(self.res, force=True)

    def update_surface(self, res: SurfaceResult, force: bool = False):
        self.res = res
        if not force and not self.isVisible():
            return
        if res.grid_iv is None:
            self.placeholder = res.warnings[-1] if res.warnings else "Not enough data for a surface"
            self._empty()
            return
        ax = self.ax
        if self.drawn:  # keep whatever angle the user rotated to
            self.elev, self.azim = ax.elev, ax.azim
        self.drawn = True
        ax.cla()
        self._style_axes()
        X = x_values(self.mode, res.grid_k, res.grid_strike)
        Y = np.broadcast_to(res.grid_days[:, None], X.shape)
        Z = res.grid_iv * 100
        lo, hi = np.nanpercentile(Z, 1), np.nanpercentile(Z, 99)
        self.norm.vmin, self.norm.vmax = lo, max(hi, lo + 0.5)
        ax.plot_surface(X, Y, Z, cmap=CMAP, norm=self.norm, rstride=1, cstride=1, linewidth=0.15,
                        edgecolor=(0.07, 0.08, 0.09, 0.35), antialiased=True, alpha=0.96, zorder=1)
        self._pts = None
        if self.show_points:
            xyz, keys = [[], [], []], []
            for si, sl in enumerate(res.slices):
                u = sl.used
                px, py, pz = x_values(self.mode, sl.k[u], sl.strikes[u]), np.full(u.sum(), sl.days), sl.iv[u] * 100
                ax.scatter(px, py, pz, s=3, c="#e8ecf0", alpha=0.55, depthshade=False, linewidths=0, zorder=2)
                for lst, v in zip(xyz, (px, py, pz)):
                    lst.append(v)
                keys += [(si, int(oi)) for oi in np.flatnonzero(u)]
            if keys:
                self._pts = ([np.concatenate(v) for v in xyz], keys)
        ax.set_xlabel(X_AXES[self.mode], labelpad=4)
        ax.set_ylabel("Days to expiry", labelpad=4)
        ax.set_zlabel("IV (%)", labelpad=2)
        ax.view_init(elev=self.elev, azim=self.azim)
        self.cbar.update_normal(cm.ScalarMappable(norm=self.norm, cmap=CMAP))
        self._style_cbar()
        self._set_hit(self._pick(), redraw=False)
        self.canvas.draw_idle()

    def _moved(self, ev):
        # No highlight while dragging to rotate.
        self._mouse = (ev.x, ev.y) if ev.inaxes is self.ax and not ev.button else None
        self._set_hit(self._pick())

    def _left(self, _ev):
        self._mouse = None
        self._set_hit(None)

    def _pick(self):
        """Nearest plotted market point to the mouse, as ((slice, option), display xy)."""
        if self._mouse is None or self._pts is None:
            return None
        (xs, ys, zs), keys = self._pts
        x2, y2, _ = proj3d.proj_transform(xs, ys, zs, self.ax.get_proj())
        disp = self.ax.transData.transform(np.column_stack([x2, y2]))
        d = np.hypot(disp[:, 0] - self._mouse[0], disp[:, 1] - self._mouse[1])
        j = int(np.argmin(d))
        if d[j] > HIT_RADIUS * self.canvas.device_pixel_ratio:
            return None
        return keys[j], disp[j]

    def _set_hit(self, hit, redraw=True):
        key = hit[0] if hit else None
        changed = key != self._hit_key
        self._hit_key = key
        if hit is None:
            self._hl.set_visible(False)
            if changed:
                QToolTip.hideText()
        else:
            si, oi = key
            sl = self.res.slices[si]
            self._hl.set_data([hit[1][0]], [hit[1][1]])
            self._hl.set_markerfacecolor(theme.CALL if sl.is_call[oi] else theme.PUT)
            self._hl.set_visible(True)
            text = option_text(self.res.underlying, sl, oi)
            if changed or QToolTip.text() != text:
                QToolTip.showText(QCursor.pos(), text, self.canvas)
        if changed and redraw:
            self.canvas.draw_idle()

    def hovered_text(self) -> str:
        if self._hit_key is None:
            return ""
        si, oi = self._hit_key
        return option_text(self.res.underlying, self.res.slices[si], oi)

    def showEvent(self, ev):
        super().showEvent(ev)
        if self.res is not None:
            self.update_surface(self.res, force=True)

    def save_png(self, path: str):
        shown = self._hl.get_visible()
        self._hl.set_visible(False)
        self.fig.savefig(path, dpi=160, facecolor=theme.PANEL)
        self._hl.set_visible(shown)


class _HoverPlot(pg.PlotWidget):
    """Plot with a crosshair readout in the top-left corner.

    hover_fn(x) gives the readout for a mouse x position. pick_fn(x, y, pixel_size), if set, can instead
    return (x, y, text) for a data point under the mouse, which is then ringed with the text as a tooltip.
    """

    def __init__(self, x_label: str, y_label: str):
        super().__init__()
        self.showGrid(x=True, y=True, alpha=0.12)
        self.setLabel("bottom", x_label)
        self.setLabel("left", y_label)
        for side in ("bottom", "left"):
            ax = self.getAxis(side)
            ax.setPen(pg.mkPen(theme.BORDER))
            ax.setTextPen(pg.mkPen(theme.MUTED))
        self.setMenuEnabled(False)
        self.readout = pg.TextItem(color=theme.TEXT, anchor=(0, 0))
        self.readout.setZValue(10)
        self.addItem(self.readout, ignoreBounds=True)
        self.vline = pg.InfiniteLine(angle=90, pen=pg.mkPen(theme.FAINT, style=Qt.PenStyle.DotLine))
        self.addItem(self.vline, ignoreBounds=True)
        self.vline.hide()
        self.marker = pg.ScatterPlotItem(size=13, brush=None, pen=pg.mkPen(theme.TEXT, width=1.6))
        self.marker.setZValue(9)
        self.addItem(self.marker, ignoreBounds=True)
        self.scene().sigMouseMoved.connect(self._moved)
        self.hover_fn = None
        self.pick_fn = None
        self._last_pos = None
        self._ringed = False

    def _unring(self):
        if self._ringed:
            self._ringed = False
            self.marker.setData([], [])
            QToolTip.hideText()

    def _clear(self):
        self.readout.setText("")
        self.vline.hide()
        self._unring()

    def _moved(self, pos):
        vb = self.getPlotItem().vb
        if not self.sceneBoundingRect().contains(pos) or self.hover_fn is None:
            return
        self._last_pos = pos
        pt = vb.mapSceneToView(pos)
        hit = self.pick_fn(pt.x(), pt.y(), vb.viewPixelSize()) if self.pick_fn else None
        if hit:
            x, y, tip = hit
            self.marker.setData([x], [y])
            self._ringed = True
            self.vline.setPos(x)
            self.vline.show()
            self.readout.setText("")
            if QToolTip.text() != tip:
                QToolTip.showText(QCursor.pos(), tip, self)
            return
        self._unring()
        x, text = pt.x(), self.hover_fn(pt.x())
        if not text:
            self._clear()
            return
        self.vline.setPos(x)
        self.vline.show()
        (x0, _), (_, y1) = vb.viewRange()
        self.readout.setPos(x0, y1)
        self.readout.setText(text)

    def refresh(self):
        """Re-run the hover for a stationary mouse after the data changed."""
        if self._last_pos is not None:
            self._moved(self._last_pos)

    def leaveEvent(self, ev):
        self._last_pos = None
        self._clear()
        super().leaveEvent(ev)


class SmileChart(QWidget):
    expiry_changed = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Panel")
        self.mode = "moneyness"
        self.res: SurfaceResult | None = None
        self.index = 0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head, h = panel_header("Smile")
        self.box = QComboBox()
        self.box.setMinimumWidth(150)
        self.box.currentIndexChanged.connect(self._pick)
        h.addWidget(self.box)
        lay.addWidget(head)
        self.plot = _HoverPlot(X_AXES[self.mode], "IV (%)")
        self.plot.hover_fn = self._hover
        self.plot.pick_fn = self._pick_point
        self._pts = None  # (x, iv %, option index) of every quote with an IV
        lay.addWidget(self.plot, 1)
        legend = self.plot.addLegend(offset=(-10, 8), labelTextColor=theme.MUTED, brush=pg.mkBrush(theme.PANEL))
        legend.setLabelTextSize("8pt")
        self.err = pg.ErrorBarItem(pen=pg.mkPen((140, 147, 158, 90), width=1), beam=0)
        self.plot.addItem(self.err)
        self.puts = pg.ScatterPlotItem(size=5, brush=pg.mkBrush(theme.PUT), pen=None, name="OTM puts (mid)")
        self.calls = pg.ScatterPlotItem(size=5, brush=pg.mkBrush(theme.CALL), pen=None, name="OTM calls (mid)")
        self.excl = pg.ScatterPlotItem(size=5, brush=None, pen=pg.mkPen(theme.FAINT), name="Excluded")
        self.fit = pg.PlotDataItem(pen=pg.mkPen(theme.TEXT, width=1.5), name="Fitted smile")
        for item in (self.puts, self.calls, self.excl, self.fit):
            self.plot.addItem(item)
        self.fwd = pg.InfiniteLine(angle=90, pen=pg.mkPen(theme.ACCENT, width=1, style=Qt.PenStyle.DashLine))
        self.plot.addItem(self.fwd, ignoreBounds=True)

    def set_mode(self, mode):
        self.mode = mode
        self.plot.setLabel("bottom", X_AXES[mode])
        if self.res:
            self.update_smile(self.res)

    def _pick(self, i):
        if i >= 0:
            self.index = i
            self.expiry_changed.emit(i)
            if self.res:
                self._draw()

    def update_smile(self, res: SurfaceResult):
        self.res = res
        labels = [f"{s.expiry:%d %b %Y}  ({s.days:.0f}d)" for s in res.slices]
        current = [self.box.itemText(i) for i in range(self.box.count())]
        if [l.split("  (")[0] for l in labels] != [c.split("  (")[0] for c in current]:
            self.box.blockSignals(True)
            self.box.clear()
            self.box.addItems(labels)
            self.index = min(self.index, max(0, len(labels) - 1))
            self.box.setCurrentIndex(self.index)
            self.box.blockSignals(False)
        else:
            for i, l in enumerate(labels):
                self.box.setItemText(i, l)
        self._draw()

    def current_slice(self) -> SliceResult | None:
        if not self.res or not self.res.slices:
            return None
        return self.res.slices[min(self.index, len(self.res.slices) - 1)]

    def _draw(self):
        sl = self.current_slice()
        if sl is None:
            for it in (self.puts, self.calls, self.excl):
                it.setData([], [])
            self.fit.setData([], [])
            self._pts = None
            self.plot.refresh()
            return
        x = x_values(self.mode, sl.k, sl.strikes)
        iv = sl.iv * 100
        u, fin = sl.used, np.isfinite(sl.iv)
        self.puts.setData(x[u & ~sl.is_call], iv[u & ~sl.is_call])
        self.calls.setData(x[u & sl.is_call], iv[u & sl.is_call])
        ex = fin & ~u
        self.excl.setData(x[ex], iv[ex])
        eb = u & np.isfinite(sl.iv_bid) & np.isfinite(sl.iv_ask)
        self.err.setData(x=x[eb], y=iv[eb], top=(sl.iv_ask[eb] - sl.iv[eb]) * 100,
                         bottom=(sl.iv[eb] - sl.iv_bid[eb]) * 100)
        kk = np.linspace(sl.k_min, sl.k_max, 200)
        kf = sl.forward * np.exp(kk)
        self.fit.setData(x_values(self.mode, kk, kf), sl.model_iv(kk) * 100)
        self.fwd.setPos(x_values(self.mode, 0.0, sl.forward))
        lo, hi = np.nanmin(iv[u]) if u.any() else 0, np.nanmax(iv[u]) if u.any() else 1
        pad = (hi - lo) * 0.15 + 0.5
        xs = x[u] if u.any() else x
        self.plot.setXRange(float(np.nanmin(xs)), float(np.nanmax(xs)), padding=0.03)
        self.plot.setYRange(lo - pad, hi + pad, padding=0)
        idx = np.flatnonzero(fin)
        self._pts = (x[idx], iv[idx], idx)
        self.plot.refresh()

    def _pick_point(self, xv, yv, px):
        sl = self.current_slice()
        if sl is None or self._pts is None or not self._pts[2].size:
            return None
        x, y, idx = self._pts
        d = np.hypot((x - xv) / px[0], (y - yv) / px[1])
        j = int(np.argmin(d))
        if d[j] > HIT_RADIUS:
            return None
        return float(x[j]), float(y[j]), option_text(self.res.underlying, sl, int(idx[j]))

    def _hover(self, xv):
        sl = self.current_slice()
        if sl is None:
            return ""
        if self.mode == "strike":
            k = np.log(xv / sl.forward) if xv > 0 else np.nan
        elif self.mode == "logm":
            k = xv
        else:
            k = np.log(xv / 100.0) if xv > 0 else np.nan
        if not np.isfinite(k) or not (sl.k_min - 0.02 <= k <= sl.k_max + 0.02):
            return ""
        return f"K {sl.forward * np.exp(k):,.0f}   K/F {100 * np.exp(k):.1f}%   IV {sl.model_iv(k) * 100:.2f}%"


class TermChart(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Panel")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head, _ = panel_header("ATM term structure")
        lay.addWidget(head)
        self.plot = _HoverPlot("Days to expiry", "ATM IV (%)")
        self.plot.hover_fn = self._hover
        lay.addWidget(self.plot, 1)
        self.line = pg.PlotDataItem(pen=pg.mkPen(theme.ACCENT, width=1.5), symbol="o", symbolSize=6,
                                    symbolBrush=theme.ACCENT, symbolPen=None)
        self.plot.addItem(self.line)
        self.cm = pg.ScatterPlotItem(size=9, brush=None, pen=pg.mkPen(theme.TEXT, width=1.2), symbol="d")
        self.plot.addItem(self.cm)
        self.res = None

    def update_term(self, res: SurfaceResult, cm30=None):
        self.res = res
        d = np.array([s.days for s in res.slices])
        a = np.array([s.atm_iv for s in res.slices]) * 100
        self.line.setData(d, a)
        if cm30 is not None:
            self.cm.setData([30.0], [cm30.atm_iv * 100])
        else:
            self.cm.setData([], [])
        if d.size:
            pad = max((a.max() - a.min()) * 0.2, 0.5)
            self.plot.setYRange(a.min() - pad, a.max() + pad, padding=0)
            self.plot.setXRange(0, d.max() * 1.05, padding=0)

    def _hover(self, xv):
        if not self.res or not self.res.slices:
            return ""
        d = np.array([s.days for s in self.res.slices])
        i = int(np.argmin(np.abs(d - xv)))
        s = self.res.slices[i]
        return f"{s.expiry:%d %b %Y}   {s.days:.1f}d   ATM IV {s.atm_iv * 100:.2f}%"
