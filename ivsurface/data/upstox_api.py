"""Thin Upstox REST client covering only what the surface needs.

Docs: https://upstox.com/developer/api-documentation/
"""

from __future__ import annotations

import threading
import time
from collections import deque
from datetime import date, datetime, timedelta
from urllib.parse import quote

import numpy as np
import requests

from ..core.chain import ExpiryChain
from ..core.timeutil import IST, expiry_from_date

BASE = "https://api.upstox.com"
AUTH_DIALOG = BASE + "/v2/login/authorization/dialog"
TOKEN_URL = BASE + "/v2/login/authorization/token"
TIMEOUT = 15


class UpstoxError(Exception):
    def __init__(self, message: str, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


class TokenExpired(UpstoxError):
    pass


class RateLimiter:
    """Sliding-window limiter kept below Upstox's per-second/minute/30-minute caps."""

    def __init__(self, limits=((1.0, 20), (60.0, 300), (1800.0, 1500))):
        self.limits = limits
        self.calls: deque[float] = deque()
        self.lock = threading.Lock()

    def wait_time(self, now: float | None = None) -> float:
        now = time.monotonic() if now is None else now
        longest = max(w for w, _ in self.limits)
        while self.calls and now - self.calls[0] > longest:
            self.calls.popleft()
        wait = 0.0
        for window, cap in self.limits:
            recent = [t for t in self.calls if now - t < window]
            if len(recent) >= cap:
                wait = max(wait, window - (now - recent[-cap]))
        return wait

    def acquire(self):
        while True:
            with self.lock:
                w = self.wait_time()
                if w <= 0:
                    self.calls.append(time.monotonic())
                    return
            time.sleep(min(w, 1.0))


def _friendly_error(resp: requests.Response) -> UpstoxError:
    code, msg = None, f"Upstox returned HTTP {resp.status_code}"
    try:
        errs = resp.json().get("errors") or []
        if errs:
            code = errs[0].get("errorCode") or errs[0].get("error_code")
            msg = errs[0].get("message") or msg
    except ValueError:
        pass
    if resp.status_code == 401:
        return TokenExpired("Your Upstox session has expired. Please log in again.", 401, code)
    if resp.status_code == 429:
        return UpstoxError("Upstox rate limit reached. Updates will resume shortly.", 429, code)
    return UpstoxError(msg, resp.status_code, code)


def exchange_code(code: str, api_key: str, api_secret: str, redirect_uri: str) -> dict:
    """Swap an authorization code for an access token (returns Upstox's JSON)."""
    try:
        resp = requests.post(TOKEN_URL, timeout=TIMEOUT, headers={
            "accept": "application/json", "Content-Type": "application/x-www-form-urlencoded",
        }, data={
            "code": code, "client_id": api_key, "client_secret": api_secret,
            "redirect_uri": redirect_uri, "grant_type": "authorization_code",
        })
    except requests.RequestException as exc:
        raise UpstoxError(f"Could not reach Upstox: {exc}") from exc
    if not resp.ok:
        raise _friendly_error(resp)
    data = resp.json()
    if "access_token" not in data:
        data = data.get("data", data)
    if "access_token" not in data:
        raise UpstoxError("Upstox did not return an access token.")
    return data


def token_expiry(issued: datetime | None = None) -> datetime:
    """Upstox access tokens are valid until 03:30 IST the following morning."""
    issued = (issued or datetime.now(IST)).astimezone(IST)
    cutoff = issued.replace(hour=3, minute=30, second=0, microsecond=0)
    return cutoff if issued < cutoff else cutoff + timedelta(days=1)


class UpstoxClient:
    def __init__(self, access_token: str, limiter: RateLimiter | None = None):
        self.token = access_token
        self.limiter = limiter or RateLimiter()
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json", "Authorization": f"Bearer {access_token}"})

    def get(self, path: str, params: dict | None = None) -> dict | list:
        self.limiter.acquire()
        try:
            resp = self.session.get(BASE + path, params=params, timeout=TIMEOUT)
        except requests.RequestException as exc:
            raise UpstoxError(f"Network error talking to Upstox: {exc}") from exc
        if not resp.ok:
            raise _friendly_error(resp)
        body = resp.json()
        if isinstance(body, dict) and body.get("status") == "error":
            raise UpstoxError(str(body.get("errors")))
        return body.get("data") if isinstance(body, dict) and "data" in body else body

    # ------------------------------------------------------------ calls ----

    def profile(self) -> dict:
        return self.get("/v2/user/profile")

    def option_expiries(self, underlying_key: str) -> list[date]:
        rows = self.get("/v2/option/contract", {"instrument_key": underlying_key}) or []
        return sorted({date.fromisoformat(r["expiry"][:10]) for r in rows if r.get("expiry")})

    def option_chain(self, underlying_key: str, expiry: date) -> tuple[float, ExpiryChain]:
        rows = self.get("/v2/option/chain", {"instrument_key": underlying_key, "expiry_date": expiry.isoformat()}) or []
        return parse_option_chain(rows, expiry)

    def ltp(self, keys: list[str]) -> dict[str, float]:
        out = {}
        for i in range(0, len(keys), 450):
            data = self.get("/v3/market-quote/ltp", {"instrument_key": ",".join(keys[i:i + 450])}) or {}
            for v in data.values():
                tok = v.get("instrument_token") or v.get("instrument_key")
                if tok and v.get("last_price") is not None:
                    out[tok] = float(v["last_price"])
        return out

    def daily_closes(self, instrument_key: str, days: int = 400) -> list[tuple[date, float]]:
        to = date.today()
        frm = to - timedelta(days=days)
        path = f"/v3/historical-candle/{quote(instrument_key, safe='')}/days/1/{to.isoformat()}/{frm.isoformat()}"
        data = self.get(path) or {}
        candles = data.get("candles", []) if isinstance(data, dict) else []
        out = [(date.fromisoformat(c[0][:10]), float(c[4])) for c in candles if len(c) > 4]
        return sorted(out)

    def feed_url(self) -> str:
        data = self.get("/v3/feed/market-data-feed/authorize") or {}
        url = data.get("authorized_redirect_uri") or data.get("authorizedRedirectUri")
        if not url:
            raise UpstoxError("Upstox did not return a market data feed address.")
        return url


def parse_option_chain(rows: list[dict], expiry: date) -> tuple[float, ExpiryChain]:
    """Convert /v2/option/chain rows into (spot, ExpiryChain)."""
    rows = sorted((r for r in rows if r.get("strike_price") is not None), key=lambda r: r["strike_price"])
    n = len(rows)
    strikes = np.array([float(r["strike_price"]) for r in rows])
    cols = {f"{side}_{f}": np.full(n, np.nan) for side in ("call", "put") for f in ("bid", "ask", "ltp", "oi", "volume")}
    keys = {"call": [None] * n, "put": [None] * n}
    spot = float("nan")
    for i, r in enumerate(rows):
        if r.get("underlying_spot_price"):
            spot = float(r["underlying_spot_price"])
        for side, field in (("call", "call_options"), ("put", "put_options")):
            leg = r.get(field) or {}
            keys[side][i] = leg.get("instrument_key")
            md = leg.get("market_data") or {}
            for src, dst in (("bid_price", "bid"), ("ask_price", "ask"), ("ltp", "ltp"), ("oi", "oi"), ("volume", "volume")):
                v = md.get(src)
                if v is not None:
                    cols[f"{side}_{dst}"][i] = float(v)
    chain = ExpiryChain(expiry=expiry_from_date(expiry), strikes=strikes,
                        call_keys=keys["call"], put_keys=keys["put"], **cols)
    return spot, chain
