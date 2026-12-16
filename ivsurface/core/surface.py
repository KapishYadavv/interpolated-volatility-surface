"""Turn raw option chains into fitted smiles and an interpolated IV surface.

Pipeline per expiry:
  1. pick a price per option (two-sided mid, falling back to LTP when allowed)
  2. infer the forward from put-call parity on near-the-money strikes
  3. compute Black-76 IVs on out-of-the-money options (puts below F, calls above)
  4. drop junk quotes and far wings, then fit an SVI smile weighted by bid/ask width
Across expiries the surface is interpolated linearly in total variance at fixed
log-moneyness, which is the standard way to avoid calendar artefacts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

from .black import black_delta, implied_vol
from .chain import ChainSnapshot, ExpiryChain
from .svi import SVIParams, fit_svi
from .timeutil import year_fraction

PRICE_SOURCES = ("auto", "mid", "ltp")


@dataclass
class SurfaceConfig:
    rate: float = 0.065               # continuously compounded risk-free rate
    price_source: str = "auto"        # auto: mid where two-sided else LTP | mid | ltp
    max_rel_spread: float = 0.6       # reject quotes with (ask-bid)/mid above this
    min_price: float = 0.1            # ignore options cheaper than this (rupees)
    wing_sd: float = 3.5              # keep |k| <= wing_sd * atm_vol * sqrt(T)
    model: str = "svi"                # svi | linear
    grid_t: int = 30
    grid_k: int = 45
    min_points: int = 5


@dataclass
class SliceResult:
    expiry: datetime
    T: float
    forward: float
    df: float
    strikes: np.ndarray               # all strikes in the chain
    k: np.ndarray                     # log(K/F)
    is_call: np.ndarray               # OTM side used per strike
    price: np.ndarray
    iv: np.ndarray                    # mid IV (NaN where unusable)
    iv_bid: np.ndarray
    iv_ask: np.ndarray
    used: np.ndarray                  # mask of points that went into the fit
    params: SVIParams | None = None
    rmse: float = float("nan")
    k_min: float = float("nan")
    k_max: float = float("nan")
    atm_iv: float = float("nan")
    rr25: float = float("nan")
    bf25: float = float("nan")

    @property
    def days(self) -> float:
        return self.T * 365.0

    @property
    def n_points(self) -> int:
        return int(self.used.sum())

    def total_variance(self, k):
        k = np.asarray(k, dtype=float)
        if self.params is not None:
            return np.maximum(self.params.total_variance(k), 1e-12)
        kk, vv = self.k[self.used], self.iv[self.used]
        order = np.argsort(kk)
        iv = np.interp(k, kk[order], vv[order])
        return iv * iv * self.T

    def model_iv(self, k):
        return np.sqrt(self.total_variance(k) / self.T)


@dataclass
class SurfaceResult:
    underlying: str
    spot: float
    timestamp: datetime
    slices: list[SliceResult]
    grid_T: np.ndarray | None = None          # (n_t,)
    grid_k: np.ndarray | None = None          # (n_t, n_k) log-moneyness
    grid_strike: np.ndarray | None = None     # (n_t, n_k)
    grid_iv: np.ndarray | None = None         # (n_t, n_k)
    warnings: list[str] = field(default_factory=list)

    @property
    def grid_days(self):
        return None if self.grid_T is None else self.grid_T * 365.0

    def forward_at(self, T):
        ts = np.array([s.T for s in self.slices])
        fs = np.array([s.forward for s in self.slices])
        return np.interp(T, ts, fs)


def _choose_price(bid, ask, ltp, source, max_rel_spread):
    with np.errstate(invalid="ignore", divide="ignore"):
        two_sided = (bid > 0) & (ask > 0) & (ask >= bid)
        mid = np.where(two_sided, 0.5 * (bid + ask), np.nan)
        rel = (ask - bid) / mid
        mid = np.where(two_sided & (rel <= max_rel_spread), mid, np.nan)
    ltp = np.where(ltp > 0, ltp, np.nan)
    if source == "mid":
        return mid
    if source == "ltp":
        return ltp
    # auto: use LTP only where no two-sided quote exists at all (e.g. after hours)
    return np.where(np.isfinite(mid), mid, np.where(two_sided, np.nan, ltp))


def estimate_forward(chain: ExpiryChain, spot: float, T: float, df: float, call_px, put_px, n_near=6) -> float:
    strikes = chain.strikes
    ok = np.isfinite(call_px) & np.isfinite(put_px)
    guess = chain.future_price if chain.future_price and chain.future_price > 0 else spot / df
    if ok.sum() >= 1:
        ks = strikes[ok]
        f_i = ks + (call_px[ok] - put_px[ok]) / df
        near = np.argsort(np.abs(ks - guess))[:n_near]
        est = float(np.median(f_i[near]))
        # Parity on garbage quotes can be wild; trust it only near the guess.
        if abs(est / guess - 1.0) < 0.1:
            return est
    return float(guess)


def _delta_metrics(sl: SliceResult):
    """25-delta risk reversal and butterfly from the fitted smile."""
    k = np.linspace(-4.5, 4.5, 3001) * max(sl.atm_iv, 0.05) * np.sqrt(sl.T)
    vol = sl.model_iv(k)
    K = sl.forward * np.exp(k)
    d_call = black_delta(sl.forward, K, sl.T, vol, True)      # falls from 1 to 0 as k rises
    d_put = black_delta(sl.forward, K, sl.T, vol, False)      # falls from 0 to -1 as k rises
    if not (np.all(np.isfinite(d_call)) and d_call[0] > 0.25 > d_call[-1] and d_put[0] > -0.25 > d_put[-1]):
        return float("nan"), float("nan")
    k25c = np.interp(-0.25, -d_call, k)
    k25p = np.interp(-0.25, d_put[::-1], k[::-1])
    c25, p25 = float(sl.model_iv(k25c)), float(sl.model_iv(k25p))
    return c25 - p25, 0.5 * (c25 + p25) - sl.atm_iv


def build_slice(chain: ExpiryChain, spot: float, now: datetime, cfg: SurfaceConfig,
                prev: SVIParams | None = None) -> SliceResult | None:
    T = year_fraction(now, chain.expiry)
    if T <= 0 or chain.strikes.size == 0:
        return None
    df = float(np.exp(-cfg.rate * T))
    call_px = _choose_price(chain.call_bid, chain.call_ask, chain.call_ltp, cfg.price_source, cfg.max_rel_spread)
    put_px = _choose_price(chain.put_bid, chain.put_ask, chain.put_ltp, cfg.price_source, cfg.max_rel_spread)
    F = estimate_forward(chain, spot, T, df, call_px, put_px)

    K = chain.strikes
    is_call = K >= F
    price = np.where(is_call, call_px, put_px)
    bid = np.where(is_call, chain.call_bid, chain.put_bid)
    ask = np.where(is_call, chain.call_ask, chain.put_ask)
    price = np.where(price >= cfg.min_price, price, np.nan)

    iv = implied_vol(price, F, K, T, df, is_call)
    with np.errstate(invalid="ignore"):
        iv_bid = implied_vol(np.where(bid > 0, bid, np.nan), F, K, T, df, is_call)
        iv_ask = implied_vol(np.where(ask > 0, ask, np.nan), F, K, T, df, is_call)
    k = np.log(K / F)

    used = np.isfinite(iv)
    if used.sum() >= 3:
        near = np.argsort(np.where(used, np.abs(k), np.inf))[:4]
        atm_guess = float(np.nanmedian(iv[near]))
        used &= np.abs(k) <= cfg.wing_sd * atm_guess * np.sqrt(T)
        # Drop isolated spikes: points far from a robust local median of their neighbours.
        idx = np.nonzero(used)[0]
        if idx.size >= 7:
            vals = iv[idx]
            pad = np.pad(vals, 2, mode="edge")
            local = np.median(np.lib.stride_tricks.sliding_window_view(pad, 5), axis=1)
            spike = np.abs(vals - local) > np.maximum(0.25 * local, 0.03)
            used[idx[spike]] = False

    sl = SliceResult(expiry=chain.expiry, T=T, forward=F, df=df, strikes=K, k=k, is_call=is_call,
                     price=price, iv=iv, iv_bid=iv_bid, iv_ask=iv_ask, used=used)
    if sl.n_points < max(cfg.min_points, 3):
        return sl

    sl.k_min, sl.k_max = float(k[used].min()), float(k[used].max())
    if cfg.model == "svi":
        width = np.where(np.isfinite(iv_ask - iv_bid), np.abs(iv_ask - iv_bid), 0.05)
        weights = 1.0 / np.clip(width[used], 0.005, 0.2)
        params, rmse = fit_svi(k[used], iv[used], T, weights, init=prev)
        sl.params, sl.rmse = params, rmse
    if sl.params is None:
        sl.rmse = 0.0
    sl.atm_iv = float(sl.model_iv(0.0))
    sl.rr25, sl.bf25 = _delta_metrics(sl)
    return sl


def build_surface(snapshot: ChainSnapshot, cfg: SurfaceConfig | None = None, now: datetime | None = None,
                  prev: SurfaceResult | None = None) -> SurfaceResult:
    cfg = cfg or SurfaceConfig()
    now = now or snapshot.timestamp
    prev_params = {}
    if prev is not None:
        prev_params = {s.expiry: s.params for s in prev.slices if s.params is not None}

    result = SurfaceResult(underlying=snapshot.underlying, spot=snapshot.spot, timestamp=now, slices=[])
    if not (snapshot.spot and snapshot.spot > 0):
        result.warnings.append("No underlying price yet.")
        return result
    for chain in sorted(snapshot.expiries, key=lambda c: c.expiry):
        sl = build_slice(chain, snapshot.spot, now, cfg, prev_params.get(chain.expiry))
        if sl is None:
            continue
        if sl.n_points < cfg.min_points or not np.isfinite(sl.atm_iv):
            result.warnings.append(f"{chain.expiry:%d-%b-%Y}: only {sl.n_points} usable quotes, skipped.")
            continue
        result.slices.append(sl)

    if len(result.slices) >= 2:
        _grid(result, cfg)
    elif result.slices:
        result.warnings.append("Need at least two expiries with data for a 3D surface.")
    return result


def _grid(res: SurfaceResult, cfg: SurfaceConfig):
    sl = res.slices
    ts = np.array([s.T for s in sl])
    kmins = np.array([s.k_min for s in sl])
    kmaxs = np.array([s.k_max for s in sl])
    # Rows include every listed expiry so smiles show up exactly in the surface.
    grid_T = np.union1d(np.linspace(ts[0], ts[-1], cfg.grid_t), ts)
    u = np.linspace(0.0, 1.0, cfg.grid_k)

    lo = np.interp(grid_T, ts, kmins)[:, None]
    hi = np.interp(grid_T, ts, kmaxs)[:, None]
    gk = lo + (hi - lo) * u[None, :]

    # Total variance of every slice evaluated on every row's k-grid, then
    # linear interpolation in T between the bracketing expiries.
    gw = np.empty_like(gk)
    j = np.clip(np.searchsorted(ts, grid_T, side="right") - 1, 0, len(ts) - 2)
    for r, T in enumerate(grid_T):
        a, b = sl[j[r]], sl[j[r] + 1]
        wa, wb = a.total_variance(gk[r]), b.total_variance(gk[r])
        x = (T - a.T) / (b.T - a.T)
        gw[r] = (1 - x) * wa + x * wb
    res.grid_T = grid_T
    res.grid_k = gk
    res.grid_iv = np.sqrt(np.maximum(gw, 1e-12) / grid_T[:, None])
    res.grid_strike = res.forward_at(grid_T)[:, None] * np.exp(gk)
