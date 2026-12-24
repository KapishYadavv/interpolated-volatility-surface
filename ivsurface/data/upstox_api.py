"""Thin Upstox REST client covering only what the surface needs.

Docs: https://upstox.com/developer/api-documentation/
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from urllib.parse import quote, urlencode

import numpy as np
import requests

from ..core.chain import ExpiryChain
from ..core.timeutil import expiry_from_date
from .broker import BrokerError, RateLimiter, Session, TokenExpired, next_cutoff

BASE = "https://api.upstox.com"
AUTH_DIALOG = BASE + "/v2/login/authorization/dialog"
TOKEN_URL = BASE + "/v2/login/authorization/token"
TIMEOUT = 15
CODE_PARAM = "code"        # query parameter carrying the login result on the redirect


def _friendly_error(resp: requests.Response) -> BrokerError:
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
        return BrokerError("Upstox rate limit reached. Updates will resume shortly.", 429, code)
    return BrokerError(msg, resp.status_code, code)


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
        raise BrokerError(f"Could not reach Upstox: {exc}") from exc
    if not resp.ok:
        raise _friendly_error(resp)
    data = resp.json()
    if "access_token" not in data:
        data = data.get("data", data)
    if "access_token" not in data:
        raise BrokerError("Upstox did not return an access token.")
    return data


def token_expiry(issued: datetime | None = None) -> datetime:
    """Upstox access tokens are valid until 03:30 IST the following morning."""
    return next_cutoff(3, 30, issued)


def login_url(api_key: str, redirect_uri: str, state: str) -> str:
    return AUTH_DIALOG + "?" + urlencode({"response_type": "code", "client_id": api_key,
                                          "redirect_uri": redirect_uri, "state": state})


def create_session(code: str, api_key: str, api_secret: str, redirect_uri: str) -> Session:
    data = exchange_code(code, api_key, api_secret, redirect_uri)
    return Session(access_token=data["access_token"], user_id=data.get("user_id", ""),
                   user_name=data.get("user_name", ""), email=data.get("email", ""),
                   expires_at=token_expiry(), broker="upstox", api_key=api_key)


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
            raise BrokerError(f"Network error talking to Upstox: {exc}") from exc
        if not resp.ok:
            raise _friendly_error(resp)
        body = resp.json()
        if isinstance(body, dict) and body.get("status") == "error":
            raise BrokerError(str(body.get("errors")))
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
            raise BrokerError("Upstox did not return a market data feed address.")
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
