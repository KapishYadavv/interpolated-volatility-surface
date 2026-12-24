"""Thin Zerodha Kite Connect v3 REST client covering only what the surface needs.

Docs: https://kite.trade/docs/connect/v3/

Kite has no option chain endpoint: the chain is built from the instrument list
and filled with full quotes (500 instruments per call, one call per second).
"""

from __future__ import annotations

import csv
import hashlib
import io
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

import requests

from .broker import BrokerError, RateLimiter, Session, TokenExpired, next_cutoff

BASE = "https://api.kite.trade"
LOGIN_URL = "https://kite.zerodha.com/connect/login"
WS_URL = "wss://ws.kite.trade"
TIMEOUT = 15
CODE_PARAM = "request_token"
QUOTE_BATCH = 500
FO_EXCHANGES = ("NFO", "BFO")

PERMISSION_HELP = ("Zerodha refused market data for this app. Live quotes need the paid Kite Connect plan; "
                   "the free Personal plan does not include them. You can change the plan on the Kite "
                   "developer page.")


def _friendly_error(resp: requests.Response) -> BrokerError:
    etype, msg = None, f"Zerodha returned HTTP {resp.status_code}"
    try:
        body = resp.json()
        etype = body.get("error_type")
        msg = body.get("message") or msg
    except ValueError:
        pass
    if etype == "TokenException":
        return TokenExpired("Your Zerodha session has expired. Please log in again.", resp.status_code, etype)
    if etype == "PermissionException":
        return BrokerError(PERMISSION_HELP, resp.status_code, etype)
    if resp.status_code == 429:
        return BrokerError("Zerodha rate limit reached. Updates will resume shortly.", 429, etype)
    return BrokerError(msg, resp.status_code, etype)


def checksum(api_key: str, request_token: str, api_secret: str) -> str:
    return hashlib.sha256((api_key + request_token + api_secret).encode()).hexdigest()


def token_expiry(issued: datetime | None = None) -> datetime:
    """Kite access tokens are valid until 06:00 IST the following morning."""
    return next_cutoff(6, 0, issued)


def login_url(api_key: str, redirect_uri: str, state: str) -> str:
    # The redirect URL is fixed in the Kite app; redirect_params comes back on it.
    return LOGIN_URL + "?" + urlencode({"v": 3, "api_key": api_key, "redirect_params": urlencode({"state": state})})


def create_session(request_token: str, api_key: str, api_secret: str, redirect_uri: str) -> Session:
    try:
        resp = requests.post(BASE + "/session/token", timeout=TIMEOUT, headers={"X-Kite-Version": "3"}, data={
            "api_key": api_key, "request_token": request_token,
            "checksum": checksum(api_key, request_token, api_secret)})
    except requests.RequestException as exc:
        raise BrokerError(f"Could not reach Zerodha: {exc}") from exc
    if not resp.ok:
        err = _friendly_error(resp)
        if isinstance(err, TokenExpired):   # a bad secret or a reused token, not an old session
            err = BrokerError(f"Zerodha did not accept the login: {resp.json().get('message', '')} "
                              "Check the API Secret and try again.", resp.status_code, err.code)
        raise err
    data = resp.json().get("data") or {}
    if not data.get("access_token"):
        raise BrokerError("Zerodha did not return an access token.")
    return Session(access_token=data["access_token"], user_id=data.get("user_id", ""),
                   user_name=data.get("user_name", ""), email=data.get("email", ""),
                   expires_at=token_expiry(), broker="kite", api_key=api_key)


class KiteClient:
    def __init__(self, api_key: str, access_token: str):
        self.api_key = api_key
        self.token = access_token
        # Kite allows 1 quote call and 3 historical calls per second, 10 per second for everything else.
        self.limiters = {"quote": RateLimiter(((1.05, 1),)), "historical": RateLimiter(((1.0, 3),)),
                         "other": RateLimiter(((1.0, 10),))}
        self.tokens: dict[str, int] = {}     # "NSE:NIFTY 50" -> instrument_token
        self.session = requests.Session()
        self.session.headers.update({"X-Kite-Version": "3", "Authorization": f"token {api_key}:{access_token}"})

    def _request(self, path: str, params=None, kind: str = "other", timeout: float = TIMEOUT) -> requests.Response:
        self.limiters[kind].acquire()
        try:
            resp = self.session.get(BASE + path, params=params, timeout=timeout)
        except requests.RequestException as exc:
            raise BrokerError(f"Network error talking to Zerodha: {exc}") from exc
        if not resp.ok:
            raise _friendly_error(resp)
        return resp

    def get(self, path: str, params=None, kind: str = "other"):
        body = self._request(path, params, kind).json()
        if body.get("status") == "error":
            raise BrokerError(body.get("message") or "Zerodha returned an error.")
        return body.get("data")

    # ------------------------------------------------------------ calls ----

    def profile(self) -> dict:
        return self.get("/user/profile")

    def instruments(self, exchange: str) -> list[dict]:
        """The day's contract list for one exchange (CSV, served gzipped)."""
        resp = self._request(f"/instruments/{exchange}", timeout=60)
        return list(csv.DictReader(io.StringIO(resp.text)))

    def quotes(self, symbols: list[str]) -> dict[str, dict]:
        """Full quotes keyed by "EXCHANGE:TRADINGSYMBOL". Unknown symbols are simply absent."""
        out: dict[str, dict] = {}
        for i in range(0, len(symbols), QUOTE_BATCH):
            data = self.get("/quote", [("i", s) for s in symbols[i:i + QUOTE_BATCH]], kind="quote") or {}
            out.update(data)
        for sym, q in out.items():
            if q.get("instrument_token"):
                self.tokens[sym] = int(q["instrument_token"])
        return out

    def token_for(self, symbol: str) -> int | None:
        if symbol not in self.tokens:
            data = self.get("/quote/ltp", [("i", symbol)], kind="quote") or {}
            if data.get(symbol, {}).get("instrument_token"):
                self.tokens[symbol] = int(data[symbol]["instrument_token"])
        return self.tokens.get(symbol)

    def daily_closes(self, symbol: str, days: int = 400) -> list[tuple[date, float]]:
        token = self.token_for(symbol)
        if token is None:
            return []
        to = date.today()
        frm = to - timedelta(days=days)
        data = self.get(f"/instruments/historical/{token}/day",
                        {"from": f"{frm} 00:00:00", "to": f"{to} 23:59:59"}, kind="historical") or {}
        out = [(date.fromisoformat(c[0][:10]), float(c[4])) for c in data.get("candles", []) if len(c) > 4]
        return sorted(out)

    def ws_url(self) -> str:
        return WS_URL + "?" + urlencode({"api_key": self.api_key, "access_token": self.token})


def apply_quote(chain, side: str, i: int, q: dict):
    """Write one full quote into row ``i`` of an ExpiryChain leg."""
    depth = q.get("depth") or {}
    buy, sell = depth.get("buy") or [], depth.get("sell") or []
    if buy or sell:
        getattr(chain, f"{side}_bid")[i] = float(buy[0]["price"]) if buy else 0.0
        getattr(chain, f"{side}_ask")[i] = float(sell[0]["price"]) if sell else 0.0
    for src, dst in (("last_price", "ltp"), ("oi", "oi"), ("volume", "volume")):
        v = q.get(src)
        if v is not None:
            getattr(chain, f"{side}_{dst}")[i] = float(v)
