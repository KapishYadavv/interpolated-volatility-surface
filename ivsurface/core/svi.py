"""Raw SVI smile parameterisation (Gatheral 2004) and a robust calibrator.

Total implied variance as a function of log-moneyness k = ln(K/F):

    w(k) = a + b * (rho * (k - m) + sqrt((k - m)^2 + sigma^2))
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.optimize import least_squares


@dataclass(frozen=True)
class SVIParams:
    a: float
    b: float
    rho: float
    m: float
    sigma: float

    def total_variance(self, k):
        k = np.asarray(k, dtype=float)
        x = k - self.m
        return self.a + self.b * (self.rho * x + np.sqrt(x * x + self.sigma * self.sigma))

    def implied_vol(self, k, T):
        w = np.maximum(self.total_variance(k), 1e-12)
        return np.sqrt(w / T)

    def as_array(self):
        return np.array([self.a, self.b, self.rho, self.m, self.sigma])


def _residuals(x, k, iv, weights, T):
    a, b, rho, m, sig = x
    xm = k - m
    w = a + b * (rho * xm + np.sqrt(xm * xm + sig * sig))
    model = np.sqrt(np.maximum(w, 1e-12) / T)
    res = (model - iv) * weights
    # Soft constraints: positive minimum variance and Roger Lee's wing bound.
    min_var = a + b * sig * np.sqrt(max(1.0 - rho * rho, 0.0))
    pen_min = 10.0 * max(0.0, -min_var)
    pen_lee = 10.0 * max(0.0, b * (1.0 + abs(rho)) - 4.0)
    return np.append(res, [pen_min, pen_lee])


def fit_svi(k, iv, T, weights=None, init: SVIParams | None = None) -> tuple[SVIParams | None, float]:
    """Fit SVI to market IVs. Returns (params, weighted RMSE in vol points).

    ``k`` is log-moneyness, ``iv`` the market implied vols (decimal), ``T`` the
    year fraction. ``init`` (e.g. the previous tick's fit) warm-starts the solver.
    """
    k = np.asarray(k, dtype=float)
    iv = np.asarray(iv, dtype=float)
    mask = np.isfinite(k) & np.isfinite(iv) & (iv > 0)
    if weights is None:
        weights = np.ones_like(k)
    weights = np.asarray(weights, dtype=float)
    k, iv, weights = k[mask], iv[mask], weights[mask]
    if k.size < 5:
        return None, float("nan")
    weights = weights / weights.mean()

    w_mkt = iv * iv * T
    kspan = max(k.max() - k.min(), 1e-3)
    lb = [-w_mkt.max(), 1e-6, -0.999, k.min() - kspan, 1e-4]
    ub = [w_mkt.max() * 2.0, 4.0, 0.999, k.max() + kspan, 2.0 * kspan + 1.0]

    starts = []
    if init is not None:
        starts.append(np.clip(init.as_array(), lb, ub))
    atm = float(np.interp(0.0, np.sort(k), w_mkt[np.argsort(k)]))
    for rho0 in (-0.5, 0.0):
        for sig0 in (0.1 * kspan, 0.3 * kspan):
            starts.append(np.clip([atm * 0.8, 0.1, rho0, 0.0, max(sig0, 1e-3)], lb, ub))

    best, best_cost = None, np.inf
    for x0 in starts:
        try:
            sol = least_squares(_residuals, x0, bounds=(lb, ub), args=(k, iv, weights, T),
                                method="trf", x_scale="jac", max_nfev=400)
        except (ValueError, np.linalg.LinAlgError):
            continue
        if sol.cost < best_cost:
            best, best_cost = sol.x, sol.cost
        # A warm start that already fits well is good enough.
        if init is not None and best is not None and np.sqrt(2 * best_cost / k.size) < 0.002:
            break
    if best is None:
        return None, float("nan")
    params = SVIParams(*map(float, best))
    resid = params.implied_vol(k, T) - iv
    rmse = float(np.sqrt(np.mean(resid * resid)))
    return params, rmse
