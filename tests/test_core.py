from datetime import date, timedelta

import numpy as np
import pytest

from ivsurface.core.black import black_price, implied_vol
from ivsurface.core.readings import build_readings, constant_maturity, percentile_of
from ivsurface.core.surface import SurfaceConfig, build_surface
from ivsurface.core.svi import SVIParams, fit_svi
from ivsurface.core.timeutil import IST, expiry_from_epoch_ms, year_fraction
from ivsurface.data.demo import make_chain, true_params

NOW = expiry_from_epoch_ms(1797964199000) - timedelta(days=3, hours=4)  # a Friday 11:30 IST


def test_black_put_call_parity():
    F, K, T, s, df = 100.0, np.array([80, 100, 120.0]), 0.5, 0.25, 0.97
    c = black_price(F, K, T, s, df, True)
    p = black_price(F, K, T, s, df, False)
    np.testing.assert_allclose(c - p, df * (F - K), atol=1e-10)


@pytest.mark.parametrize("is_call", [True, False])
def test_implied_vol_roundtrip(is_call):
    rng = np.random.default_rng(1)
    F = 24000.0
    K = F * np.exp(rng.uniform(-0.3, 0.3, 500))
    T = rng.uniform(1 / 365, 1.0, 500)
    sig = rng.uniform(0.05, 1.2, 500)
    px = black_price(F, K, T, sig, 0.99, is_call)
    iv = implied_vol(px, F, K, T, 0.99, is_call)
    # Prices with no time value carry no vol information; skip those.
    tv = px / 0.99 - np.where(is_call, np.maximum(F - K, 0), np.maximum(K - F, 0))
    ok = tv > 1e-6 * F
    np.testing.assert_allclose(iv[ok], sig[ok], rtol=1e-4)


def test_implied_vol_rejects_arbitrage():
    iv = implied_vol(np.array([0.5, 150.0]), 100.0, np.array([90.0, 90.0]), 0.25, 1.0, True)
    assert np.isnan(iv).all()  # below intrinsic, above forward


def test_svi_recovers_smile():
    T = 0.1
    truth = SVIParams(a=0.001, b=0.03, rho=-0.5, m=0.01, sigma=0.08)
    k = np.linspace(-0.25, 0.2, 40)
    params, rmse = fit_svi(k, truth.implied_vol(k, T), T)
    assert rmse < 1e-4
    np.testing.assert_allclose(params.implied_vol(k, T), truth.implied_vol(k, T), atol=5e-4)


def test_year_fraction_and_expiry_snap():
    exp = expiry_from_epoch_ms(1797964199000)
    assert exp.tzinfo == IST and (exp.hour, exp.minute) == (15, 30)
    assert year_fraction(exp, exp) == 0.0
    assert year_fraction(exp - timedelta(days=365), exp) == pytest.approx(1.0)


def test_surface_recovers_demo_market():
    snap = make_chain("DEMO NIFTY", now=NOW)
    res = build_surface(snap, SurfaceConfig(rate=0.065), now=NOW)
    assert len(res.slices) == len(snap.expiries)
    assert res.grid_iv.shape == res.grid_k.shape
    assert np.isfinite(res.grid_iv).all()
    for sl, ch in zip(res.slices, snap.expiries):
        assert sl.forward == pytest.approx(ch.future_price, rel=2e-4)
        truth = true_params(sl.T, 0.13, -0.55)
        k = sl.k[sl.used]
        err = np.abs(sl.model_iv(k) - truth.implied_vol(k, sl.T))
        assert np.median(err) < 0.004, sl.expiry
        assert sl.rr25 < 0  # equity-index put skew


def test_surface_handles_missing_quotes():
    snap = make_chain("DEMO RELIANCE", now=NOW)
    ch = snap.expiries[0]
    ch.call_bid[:] = 0
    ch.call_ask[:] = 0
    ch.call_ltp[:] = np.nan
    res = build_surface(snap, now=NOW)
    # first expiry loses all OTM calls but still has puts; nothing crashes
    assert res.slices and np.isfinite(res.grid_iv).all()


def test_readings_are_descriptive():
    snap = make_chain("DEMO NIFTY", now=NOW)
    res = build_surface(snap, now=NOW)
    cm = constant_maturity(res, 30)
    assert cm is not None and 0.05 < cm.atm_iv < 0.4
    hist = [{"date": date(2026, 1, 1) + timedelta(days=i), "atm30": 0.10 + 0.001 * i, "rr30": -0.01} for i in range(40)]
    readings = build_readings(res, cm, hist, vix={"last": 14.0, "closes": list(np.linspace(10, 20, 250))})
    labels = {r.label for r in readings}
    assert {"30-day ATM IV", "IV percentile", "Term structure", "India VIX"} <= labels
    text = " ".join(f"{r.value} {r.detail}" for r in readings).lower()
    for banned in ("sell", "buy", "short", "long ", "overpriced", "underpriced", "premium"):
        assert banned not in text


def test_percentile():
    assert percentile_of(5, range(10)) == 50.0
    assert np.isnan(percentile_of(1.0, []))
