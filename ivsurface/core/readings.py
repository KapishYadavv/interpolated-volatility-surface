"""Constant-maturity metrics and plain-language readings of the surface.

Readings describe the current state of volatility and how it compares with
history. They deliberately never suggest a trade.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .surface import SurfaceResult


@dataclass(frozen=True)
class CMMetrics:
    """Metrics interpolated to a fixed number of calendar days."""

    days: float
    atm_iv: float
    rr25: float
    bf25: float


@dataclass(frozen=True)
class Reading:
    label: str
    value: str
    detail: str = ""


def constant_maturity(res: SurfaceResult, days: float = 30.0) -> CMMetrics | None:
    """ATM IV (via total variance) and 25-delta RR/BF interpolated to ``days``.

    Returns None if the listed expiries do not bracket ``days`` closely enough
    (we extrapolate flat at most to the nearest expiry within 50% of ``days``).
    """
    sl = [s for s in res.slices if np.isfinite(s.atm_iv)]
    if not sl:
        return None
    d = np.array([s.days for s in sl])
    if days < d[0] * 0.5 or days > d[-1] * 1.5:
        return None
    T = days / 365.0
    w = np.array([s.atm_iv ** 2 * s.T for s in sl])
    if len(sl) == 1:
        atm = sl[0].atm_iv
    else:
        atm = float(np.sqrt(max(np.interp(T, d / 365.0, w), 1e-12) / T)) if d[0] <= days <= d[-1] \
            else (sl[0].atm_iv if days < d[0] else sl[-1].atm_iv)

    def _interp(attr):
        pts = [(s.days, getattr(s, attr)) for s in sl if np.isfinite(getattr(s, attr))]
        if not pts:
            return float("nan")
        x, y = zip(*pts)
        return float(np.interp(days, x, y))

    return CMMetrics(days=days, atm_iv=atm, rr25=_interp("rr25"), bf25=_interp("bf25"))


def percentile_of(value: float, history) -> float:
    """Share of historical observations strictly below ``value``, in percent."""
    h = np.asarray([x for x in history if x is not None and np.isfinite(x)], dtype=float)
    if h.size == 0 or not np.isfinite(value):
        return float("nan")
    return float(100.0 * (h < value).mean())


def _pct(x):
    return f"{x * 100:.1f}%"


def _pts(x):
    return f"{x * 100:+.2f} vol pts"


def _window_text(n_sessions: int, span_days: float) -> str:
    if span_days >= 360:
        return "1 year"
    return f"{n_sessions} sessions recorded"


def realised_vol(closes, window: int = 20) -> float:
    """Annualised close-to-close volatility over the last ``window`` sessions."""
    c = np.asarray([x for x in closes][-(window + 1):], dtype=float)
    if c.size < window + 1 or np.any(c <= 0):
        return float("nan")
    r = np.diff(np.log(c))
    return float(np.std(r, ddof=1) * np.sqrt(252.0))


def build_readings(res: SurfaceResult, cm30: CMMetrics | None, history: list[dict] | None = None,
                   vix: dict | None = None, closes: list[float] | None = None) -> list[Reading]:
    """Assemble readings. ``history`` rows hold daily 'atm30', 'rr30' and 'date'
    (a datetime.date) from previous sessions; ``vix`` holds 'last' and 'closes';
    ``closes`` are the underlying's daily closes, oldest first."""
    out: list[Reading] = []
    history = history or []
    sl = res.slices

    if cm30 is not None:
        out.append(Reading("30-day ATM IV", _pct(cm30.atm_iv), "Interpolated between listed expiries."))
        atm_hist = [h["atm30"] for h in history if h.get("atm30") is not None]
        if len(atm_hist) >= 5:
            dates = [h["date"] for h in history if h.get("atm30") is not None]
            span = (max(dates) - min(dates)).days
            win = _window_text(len(atm_hist), span)
            pct = percentile_of(cm30.atm_iv, atm_hist)
            lo, hi = min(atm_hist), max(atm_hist)
            rank = 100.0 * (cm30.atm_iv - lo) / (hi - lo) if hi > lo else float("nan")
            out.append(Reading("IV percentile", f"{pct:.0f} ({win})",
                               f"Share of recorded days with a lower 30-day ATM IV. Range {_pct(lo)} to {_pct(hi)}."))
            if np.isfinite(rank):
                out.append(Reading("IV rank", f"{rank:.0f} ({win})", "Position of today's value within the recorded low-high range."))
        else:
            out.append(Reading("IV percentile", "Building history",
                               f"{len(atm_hist)} of 5 sessions needed. A reading is saved each day the app runs."))

        if np.isfinite(cm30.rr25):
            rr_hist = [h["rr30"] for h in history[-30:] if h.get("rr30") is not None]
            skew_side = "Put" if cm30.rr25 < 0 else "Call"
            if len(rr_hist) >= 5:
                avg = float(np.mean(rr_hist))
                steeper = abs(cm30.rr25) > abs(avg)
                word = "steeper" if steeper else "flatter"
                out.append(Reading(f"{skew_side} skew", f"25Δ RR {_pts(cm30.rr25)}",
                                   f"{word.capitalize()} than its {len(rr_hist)}-session average ({_pts(avg)})."))
            else:
                out.append(Reading(f"{skew_side} skew", f"25Δ RR {_pts(cm30.rr25)}",
                                   "Negative means out-of-the-money puts carry higher IV than calls."))

        rv = realised_vol(closes or [])
        if np.isfinite(rv):
            rel = "above" if cm30.atm_iv > rv else "below"
            out.append(Reading("Realised volatility (20 sessions)", _pct(rv),
                               f"30-day ATM IV is {rel} recent realised volatility "
                               f"by {abs(cm30.atm_iv - rv) * 100:.1f} vol pts."))

    if len(sl) >= 2:
        near, far = sl[0], sl[-1]
        rel = "above" if near.atm_iv > far.atm_iv else "below"
        shape = "inverted" if near.atm_iv > far.atm_iv else "upward sloping"
        out.append(Reading("Term structure", shape.capitalize(),
                           f"Near-month IV ({_pct(near.atm_iv)}, {near.expiry:%d %b}) {rel} "
                           f"far-month ({_pct(far.atm_iv)}, {far.expiry:%d %b})."))

    if vix and vix.get("last"):
        vix_closes = vix.get("closes") or []
        if len(vix_closes) >= 20:
            pct = percentile_of(vix["last"], vix_closes)
            win = "1 year" if len(vix_closes) >= 240 else f"last {len(vix_closes)} sessions"
            out.append(Reading("India VIX", f"{vix['last']:.2f}", f"Percentile {pct:.0f} ({win})."))
        else:
            out.append(Reading("India VIX", f"{vix['last']:.2f}"))
    return out
