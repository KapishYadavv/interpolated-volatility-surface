"""Market data sources with a common interface for the app's worker thread.

``UpstoxSource`` takes a REST snapshot of the option chain for each selected
expiry, then streams quotes for the strikes nearest the money over the V3
websocket. If the stream is unavailable it keeps the chain fresh by polling the
REST option chain within Upstox's rate limits. ``DemoSource`` needs no account.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timedelta

import numpy as np

from ..core.chain import ChainSnapshot, ExpiryChain
from ..core.timeutil import now_ist
from .demo import DEMO_UNDERLYINGS, DemoMarket, demo_expiries
from .feed import MarketFeed, Tick
from .instruments import INDIA_VIX_KEY, InstrumentMaster
from .upstox_api import TokenExpired, UpstoxClient, UpstoxError

log = logging.getLogger(__name__)

MAX_STREAM_KEYS = 1500          # comfortably inside Upstox's per-connection limits
RESYNC_STREAMING_S = 20.0       # REST refresh of one expiry while the stream is healthy
RESYNC_POLLING_S = 1.5          # REST refresh of one expiry when there is no stream
STALE_STREAM_S = 15.0


class Source:
    kind = "base"

    def underlyings(self) -> list[tuple[str, str]]:
        """(id, label) pairs for the picker."""
        raise NotImplementedError

    def expiries(self, und_id: str) -> list[datetime]:
        raise NotImplementedError

    def open(self, und_id: str, expiries: list[datetime]):
        raise NotImplementedError

    def poll(self):
        pass

    def snapshot(self) -> ChainSnapshot | None:
        raise NotImplementedError

    def context(self) -> dict:
        return {}

    def status(self) -> tuple[str, str]:
        return "idle", ""

    def close(self):
        pass


# ----------------------------------------------------------------- demo ----

class DemoSource(Source):
    kind = "demo"

    def __init__(self):
        self.market: DemoMarket | None = None
        self.snap: ChainSnapshot | None = None
        self.n_exp = 6

    def underlyings(self):
        return [(n, f"{n}  ·  Synthetic data") for n in DEMO_UNDERLYINGS]

    def expiries(self, und_id):
        return demo_expiries(now_ist(), 8)

    def open(self, und_id, expiries):
        self.market = DemoMarket(und_id)
        self.wanted = set(expiries)
        self.poll()

    def poll(self):
        if self.market is None:
            return
        snap = self.market.tick()
        snap.expiries = [e for e in snap.expiries if e.expiry in self.wanted] or snap.expiries
        self.snap = snap

    def snapshot(self):
        return self.snap.copy() if self.snap else None

    def context(self):
        rng = np.random.default_rng(3)
        today = date.today()
        days = [today - timedelta(days=i) for i in range(365, 0, -1)]
        base = DEMO_UNDERLYINGS[self.market.name]["atm"] if self.market else 0.13
        atm = base * np.exp(0.25 * np.sin(np.arange(365) / 40.0) + 0.05 * rng.standard_normal(365))
        hist = [{"date": d, "atm30": float(a), "rr30": float(-0.025 + 0.004 * rng.standard_normal()), "bf30": 0.004}
                for d, a in zip(days, atm)]
        spot = DEMO_UNDERLYINGS[self.market.name]["spot"] if self.market else 24500
        closes = list(zip(days, spot * np.exp(np.cumsum(0.008 * rng.standard_normal(365)))))
        return {"history": hist, "closes": closes,
                "vix": {"last": 13.6, "closes": list(11 + 4 * rng.random(250))}}

    def status(self):
        return "demo", "Demo mode: synthetic prices, not market data"


# --------------------------------------------------------------- upstox ----

class UpstoxSource(Source):
    kind = "upstox"

    def __init__(self, client: UpstoxClient, master: InstrumentMaster):
        self.client = client
        self.master = master
        self.lock = threading.Lock()
        self.snap: ChainSnapshot | None = None
        self.index: dict[str, tuple[int, int, str]] = {}
        self.und = None
        self.feed: MarketFeed | None = None
        self.last_tick = 0.0
        self.next_resync = 0.0
        self.resync_i = 0
        self._status = ("connecting", "Loading option chain...")
        self._ctx: dict = {}
        self._ctx_for = None

    def underlyings(self):
        from .instruments import sort_underlyings
        return [(u.symbol, u.label) for u in sort_underlyings(self.master.underlyings)]

    def expiries(self, und_id):
        u = self.master.underlyings.get(und_id)
        return u.expiries() if u else []

    # ---------------------------------------------------------- loading ----

    def open(self, und_id: str, expiries: list[datetime]):
        und = self.master.underlyings[und_id]
        chains, spot = [], float("nan")
        for exp in expiries:
            s, ch = self.client.option_chain(und.key, exp.date())
            if ch.strikes.size:
                ch.expiry = exp
                chains.append(ch)
                spot = s if np.isfinite(s) else spot
        if not chains:
            raise UpstoxError(f"Upstox returned no option quotes for {und.symbol}.")
        snap = ChainSnapshot(underlying=und.symbol, underlying_key=und.key, spot=spot,
                             timestamp=now_ist(), expiries=chains, lot_size=und.lot_size)
        with self.lock:
            self.und = und
            self.snap = snap
            self._reindex()
        self.next_resync = time.monotonic() + RESYNC_STREAMING_S
        self._start_stream()

    def _reindex(self):
        self.index = {}
        for ei, ch in enumerate(self.snap.expiries):
            for si, (ck, pk) in enumerate(zip(ch.call_keys, ch.put_keys)):
                if ck:
                    self.index[ck] = (ei, si, "call")
                if pk:
                    self.index[pk] = (ei, si, "put")

    def _stream_keys(self) -> list[str]:
        """Both legs of the strikes nearest the money, spread evenly over expiries."""
        snap = self.snap
        per_exp = max(10, (MAX_STREAM_KEYS - 2) // max(1, len(snap.expiries)) // 2)
        keys = []
        for ch in snap.expiries:
            near = np.argsort(np.abs(ch.strikes - snap.spot))[:per_exp] if np.isfinite(snap.spot) else range(per_exp)
            for si in near:
                keys += [k for k in (ch.call_keys[si], ch.put_keys[si]) if k]
        return keys[:MAX_STREAM_KEYS]

    def _start_stream(self):
        if self.feed is None:
            self.feed = MarketFeed(self.client.feed_url, self._on_ticks, self._on_feed_status)
            self.feed.start()
        with self.lock:
            opts = self._stream_keys()
            und_key = self.und.key
        self.feed.set_subscriptions({"option_greeks": opts, "ltpc": [und_key]})
        self.subscribed_spot = self.snap.spot

    # ---------------------------------------------------------- updates ----

    def _on_ticks(self, ticks: dict[str, Tick]):
        with self.lock:
            snap = self.snap
            if snap is None:
                return
            for key, t in ticks.items():
                if key == snap.underlying_key:
                    if t.ltp:
                        snap.spot = t.ltp
                    continue
                loc = self.index.get(key)
                if loc is None:
                    continue
                ei, si, side = loc
                ch = snap.expiries[ei]
                if t.bid is not None:
                    getattr(ch, f"{side}_bid")[si] = t.bid
                    getattr(ch, f"{side}_ask")[si] = t.ask
                if t.ltp:
                    getattr(ch, f"{side}_ltp")[si] = t.ltp
                if t.oi:
                    getattr(ch, f"{side}_oi")[si] = t.oi
                if t.volume:
                    getattr(ch, f"{side}_volume")[si] = t.volume
            snap.timestamp = now_ist()
            self.last_tick = time.monotonic()

    def _on_feed_status(self, state, msg):
        if state == "live":
            self._status = ("live", "Live: streaming quotes")
        elif state in ("error", "reconnecting", "connecting"):
            self._status = ("polling", f"Polling option chain ({msg})")

    def streaming(self) -> bool:
        return bool(self.feed and self.feed.connected and time.monotonic() - self.last_tick < STALE_STREAM_S)

    def poll(self):
        """Called about once a second by the worker: REST resync and re-centring."""
        if self.snap is None:
            return
        now = time.monotonic()
        if now < self.next_resync:
            return
        live = self.streaming()
        if self.feed and self.feed.connected and not live:
            self._status = ("live", "Live feed connected, waiting for trades (market may be closed)")
        elif not live:
            self._status = ("polling", "Polling option chain every few seconds")
        self.next_resync = now + (RESYNC_STREAMING_S if live else RESYNC_POLLING_S)
        with self.lock:
            n = len(self.snap.expiries)
            ei = self.resync_i % n
            exp = self.snap.expiries[ei].expiry
            key = self.und.key
        self.resync_i += 1
        try:
            spot, fresh = self.client.option_chain(key, exp.date())
        except TokenExpired:
            self._status = ("expired", "Upstox session expired. Log in again to continue.")
            self.next_resync = float("inf")
            return
        except UpstoxError as exc:
            self._status = ("polling", str(exc))
            return
        if not fresh.strikes.size:
            return
        fresh.expiry = exp
        with self.lock:
            self.snap.expiries[ei] = fresh
            if np.isfinite(spot) and not live:
                self.snap.spot = spot
            self.snap.timestamp = now_ist()
            self._reindex()
            moved = abs(self.snap.spot / self.subscribed_spot - 1) > 0.01 if self.subscribed_spot else True
        if moved and self.feed:
            self._start_stream()

    def snapshot(self):
        with self.lock:
            return self.snap.copy() if self.snap else None

    def status(self):
        return self._status

    def context(self) -> dict:
        """Daily closes for realised vol and India VIX (fetched once per underlying)."""
        if self.und is None or self._ctx_for == self.und.key:
            return self._ctx
        ctx = {}
        try:
            ctx["closes"] = self.client.daily_closes(self.und.key, 60)
            if self.und.kind == "INDEX" and self.und.exchange == "NSE":
                vix = self.client.daily_closes(INDIA_VIX_KEY, 380)
                if vix:
                    closes = [c for _, c in vix][-252:]
                    ctx["vix"] = {"last": closes[-1], "closes": closes[:-1], "as_of": vix[-1][0]}
        except UpstoxError as exc:
            log.info("history unavailable: %s", exc)
        self._ctx, self._ctx_for = ctx, self.und.key
        return ctx

    def close(self):
        if self.feed:
            self.feed.stop()
            self.feed = None
