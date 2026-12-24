"""Pieces shared by every broker: errors, rate limiting, the login session and broker details."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..core.timeutil import IST


class BrokerError(Exception):
    def __init__(self, message: str, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


class TokenExpired(BrokerError):
    pass


@dataclass(frozen=True)
class BrokerInfo:
    id: str
    name: str                 # shown in the UI
    developer_url: str        # where the user creates an API app
    session_end: str          # daily login expiry, e.g. "3:30 AM"
    key_pref: str             # Preferences field holding the API key
    secret_name: str          # SecretStore entry holding the API secret
    note: str = ""            # extra line in the setup steps


BROKERS = {
    "upstox": BrokerInfo("upstox", "Upstox", "https://account.upstox.com/developer/apps", "3:30 AM",
                         "api_key", "api_secret"),
    "kite": BrokerInfo("kite", "Zerodha", "https://developers.kite.trade/apps", "6:00 AM",
                       "kite_api_key", "kite_api_secret",
                       "Live quotes need Zerodha's paid Kite Connect plan. The free Personal plan has no market data."),
}


def broker_info(broker_id: str | None) -> BrokerInfo:
    return BROKERS.get(broker_id or "upstox", BROKERS["upstox"])


def next_cutoff(hour: int, minute: int, issued: datetime | None = None) -> datetime:
    """The first ``hour:minute`` IST after ``issued``: when a broker's daily login ends."""
    issued = (issued or datetime.now(IST)).astimezone(IST)
    cutoff = issued.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return cutoff if issued < cutoff else cutoff + timedelta(days=1)


class RateLimiter:
    """Sliding-window limiter kept below a broker's per-second/minute/30-minute caps."""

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


@dataclass
class Session:
    access_token: str
    user_id: str
    user_name: str
    email: str
    expires_at: datetime
    broker: str = "upstox"
    api_key: str = ""         # Kite signs every request with the API key as well as the token

    @property
    def valid(self) -> bool:
        return bool(self.access_token) and datetime.now(IST) < self.expires_at

    def to_dict(self) -> dict:
        return {"access_token": self.access_token, "user_id": self.user_id, "user_name": self.user_name,
                "email": self.email, "expires_at": self.expires_at.isoformat(), "broker": self.broker,
                "api_key": self.api_key}

    @classmethod
    def from_dict(cls, d: dict | None) -> "Session | None":
        if not d or not d.get("access_token"):
            return None
        try:
            return cls(d["access_token"], d.get("user_id", ""), d.get("user_name", ""), d.get("email", ""),
                       datetime.fromisoformat(d["expires_at"]), d.get("broker") or "upstox", d.get("api_key", ""))
        except (KeyError, ValueError):
            return None
