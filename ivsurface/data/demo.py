"""Synthetic NSE-like market used for demo mode and the test-suite.

Quotes are generated from a known SVI surface with realistic tick sizes and
bid/ask widths, so the full pipeline can be exercised without an account.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np

from ..core.black import black_price
from ..core.chain import ChainSnapshot, ExpiryChain
from ..core.svi import SVIParams
from ..core.timeutil import expiry_from_date, now_ist, year_fraction

DEMO_UNDERLYINGS = {
    "DEMO NIFTY": dict(spot=24500.0, step=50.0, atm=0.13, skew=-0.55, lot=75),
    "DEMO BANKNIFTY": dict(spot=52000.0, step=100.0, atm=0.16, skew=-0.45, lot=30),
    "DEMO RELIANCE": dict(spot=1450.0, step=10.0, atm=0.24, skew=-0.3, lot=500),
}


def true_params(T: float, atm: float, skew: float) -> SVIParams:
    """A smooth, arbitrage-reasonable SVI term structure."""
    vol = atm * (1.0 + 0.25 * np.exp(-T * 12.0))      # mildly inverted at the front
    w0 = vol * vol * T
    sig = 0.04 + 0.12 * np.sqrt(T)
    b = 0.5 * vol * np.sqrt(T)                        # wing slope grows with sqrt(T)
    a = w0 - b * sig * np.sqrt(1 - skew ** 2)
    return SVIParams(a=a, b=b, rho=skew, m=0.01 * np.sqrt(T), sigma=sig)


def _round_tick(x, tick=0.05):
    return np.round(x / tick) * tick


def demo_expiries(now: datetime, n: int = 6) -> list[datetime]:
    """Next weekly Tuesdays, then monthly last-Tuesdays (NSE style)."""
    out, d = [], now.date()
    while len(out) < 4:
        d += timedelta(days=1)
        if d.weekday() == 1:
            exp = expiry_from_date(d)
            if exp > now:
                out.append(exp)
    m = now.date().replace(day=1)
    while len(out) < n:
        m = (m.replace(day=28) + timedelta(days=4)).replace(day=1)
        last = (m.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        while last.weekday() != 1:
            last -= timedelta(days=1)
        exp = expiry_from_date(last)
        if exp > out[-1]:
            out.append(exp)
    return out


def make_chain(name: str = "DEMO NIFTY", spot: float | None = None, now: datetime | None = None,
               rate: float = 0.065, n_expiries: int = 6, rng: np.random.Generator | None = None,
               noise: float = 0.0) -> ChainSnapshot:
    spec = DEMO_UNDERLYINGS[name]
    now = now or now_ist()
    spot = spot or spec["spot"]
    rng = rng or np.random.default_rng(0)
    carry = rate - 0.012                       # small dividend yield
    expiries = []
    for exp in demo_expiries(now, n_expiries):
        T = year_fraction(now, exp)
        F = spot * np.exp(carry * T)
        df = np.exp(-rate * T)
        p = true_params(T, spec["atm"], spec["skew"])
        width = 4.0 * spec["atm"] * np.sqrt(T) + 0.03
        step = spec["step"] * (1 if T < 0.1 else 2)
        strikes = np.arange(np.floor(F * np.exp(-width) / step) * step, F * np.exp(width), step)
        k = np.log(strikes / F)
        vol = p.implied_vol(k, T) * (1.0 + noise * rng.standard_normal(k.size))
        call = black_price(F, strikes, T, vol, df, True)
        put = black_price(F, strikes, T, vol, df, False)

        def quote(px):
            half = np.maximum(0.05, px * 0.01 + 0.05 * rng.random(px.size))
            bid = _round_tick(np.maximum(px - half, 0.0))
            ask = _round_tick(px + half)
            bid = np.where(bid < 0.05, 0.0, bid)        # deep wings: no bid
            ltp = _round_tick(px * (1 + 0.01 * rng.standard_normal(px.size)))
            return bid, ask, np.maximum(ltp, 0.05)

        cb, ca, cl = quote(call)
        pb, pa, pl = quote(put)
        oi = np.exp(-0.5 * (k / (spec["atm"] * np.sqrt(T) + 0.01)) ** 2) * 1e6
        expiries.append(ExpiryChain(expiry=exp, strikes=strikes,
                                    call_bid=cb, call_ask=ca, call_ltp=cl, call_oi=oi, call_volume=oi * 0.3,
                                    put_bid=pb, put_ask=pa, put_ltp=pl, put_oi=oi, put_volume=oi * 0.3,
                                    future_price=float(_round_tick(F))))
    return ChainSnapshot(underlying=name, underlying_key=f"DEMO|{name}", spot=spot, timestamp=now,
                         expiries=expiries, lot_size=spec["lot"])


class DemoMarket:
    """A random-walking demo market that produces a fresh snapshot per tick."""

    def __init__(self, name: str = "DEMO NIFTY", seed: int = 7):
        self.name = name
        self.rng = np.random.default_rng(seed)
        self.spot = DEMO_UNDERLYINGS[name]["spot"]

    def tick(self) -> ChainSnapshot:
        self.spot *= float(np.exp(0.0004 * self.rng.standard_normal()))
        return make_chain(self.name, spot=round(self.spot, 2), rng=self.rng, noise=0.004)
