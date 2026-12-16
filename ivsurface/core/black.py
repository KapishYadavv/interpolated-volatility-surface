"""Vectorised Black-76 pricing and implied volatility.

Options on NSE/BSE are European, so we price them off the forward ``F`` with a
discount factor ``df`` (Black-76). Working off the forward implied by put-call
parity means dividends, carry and index/futures basis are handled implicitly.
"""

from __future__ import annotations

import numpy as np
from scipy.special import ndtr

SQRT_2PI = np.sqrt(2.0 * np.pi)
IV_LOW = 1e-4
IV_HIGH = 5.0


def _npdf(x):
    return np.exp(-0.5 * x * x) / SQRT_2PI


def _d1_d2(F, K, T, sigma):
    sig_t = sigma * np.sqrt(T)
    d1 = (np.log(F / K) + 0.5 * sig_t * sig_t) / sig_t
    return d1, d1 - sig_t


def black_price(F, K, T, sigma, df=1.0, is_call=True):
    """Discounted Black-76 price. All arguments broadcast."""
    F, K, T, sigma, df = np.broadcast_arrays(*(np.asarray(a, dtype=float) for a in (F, K, T, sigma, df)))
    is_call = np.broadcast_to(np.asarray(is_call, dtype=bool), F.shape)
    with np.errstate(divide="ignore", invalid="ignore"):
        d1, d2 = _d1_d2(F, K, T, sigma)
        call = F * ndtr(d1) - K * ndtr(d2)
        put = K * ndtr(-d2) - F * ndtr(-d1)
    return df * np.where(is_call, call, put)


def black_vega(F, K, T, sigma, df=1.0):
    """dPrice/dSigma (per 1.00 of vol, discounted)."""
    with np.errstate(divide="ignore", invalid="ignore"):
        d1, _ = _d1_d2(np.asarray(F, float), np.asarray(K, float), np.asarray(T, float), np.asarray(sigma, float))
        return np.asarray(df, float) * F * _npdf(d1) * np.sqrt(T)


def black_delta(F, K, T, sigma, is_call=True):
    """Forward (undiscounted) delta."""
    with np.errstate(divide="ignore", invalid="ignore"):
        d1, _ = _d1_d2(np.asarray(F, float), np.asarray(K, float), np.asarray(T, float), np.asarray(sigma, float))
    nd1 = ndtr(d1)
    return np.where(is_call, nd1, nd1 - 1.0)


def implied_vol(price, F, K, T, df=1.0, is_call=True, tol=1e-7, max_iter=60):
    """Vectorised implied volatility (safeguarded Newton inside a bisection bracket).

    Returns NaN where the price violates no-arbitrage bounds (below intrinsic or
    above the forward/strike) or the inputs are invalid.
    """
    price, F, K, T, df = np.broadcast_arrays(*(np.asarray(a, dtype=float) for a in (price, F, K, T, df)))
    is_call = np.broadcast_to(np.asarray(is_call, dtype=bool), price.shape)
    shape = price.shape
    p = (price / df).ravel()
    F, K, T, c = F.ravel(), K.ravel(), T.ravel(), is_call.ravel()

    out = np.full(p.shape, np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        intrinsic = np.where(c, np.maximum(F - K, 0.0), np.maximum(K - F, 0.0))
        upper = np.where(c, F, K)
        ok = (
            np.isfinite(p) & np.isfinite(F) & np.isfinite(K) & np.isfinite(T)
            & (F > 0) & (K > 0) & (T > 0) & (p > intrinsic + 1e-12 * F) & (p < upper)
        )
    if not ok.any():
        return out.reshape(shape)

    p, F, K, T, c = p[ok], F[ok], K[ok], T[ok], c[ok]
    lo = np.full(p.shape, IV_LOW)
    hi = np.full(p.shape, IV_HIGH)
    # Manaster-Koehler style starting point, clipped to a sane range.
    sig = np.clip(np.sqrt(2.0 * np.abs(np.log(F / K)) / T), 0.05, 1.5)
    sig = np.where(sig < 0.06, 0.3, sig)

    active = np.ones(p.shape, dtype=bool)
    for _ in range(max_iter):
        idx = np.nonzero(active)[0]
        if idx.size == 0:
            break
        s, f, k, t, cc = sig[idx], F[idx], K[idx], T[idx], c[idx]
        diff = black_price(f, k, t, s, 1.0, cc) - p[idx]
        vega = black_vega(f, k, t, s, 1.0)
        # Converged when the implied Newton step is below tol in vol terms.
        conv = (np.abs(diff) < tol * vega) | (np.abs(diff) < 1e-13 * f)
        # Price is increasing in sigma, so the sign of diff tightens the bracket.
        hi[idx] = np.where(diff > 0, s, hi[idx])
        lo[idx] = np.where(diff <= 0, s, lo[idx])
        with np.errstate(divide="ignore", invalid="ignore"):
            newton = s - diff / vega
        bad = ~np.isfinite(newton) | (newton <= lo[idx]) | (newton >= hi[idx])
        nxt = np.where(bad, 0.5 * (lo[idx] + hi[idx]), newton)
        sig[idx] = np.where(conv, s, nxt)
        active[idx[conv]] = False
        # Bracket collapsed: accept the midpoint.
        collapsed = (hi[idx] - lo[idx]) < 1e-10
        active[idx[collapsed]] = False

    out[np.nonzero(ok)[0]] = sig
    return out.reshape(shape)
