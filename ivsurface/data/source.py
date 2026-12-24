"""Market data sources with a common interface for the app's worker thread.

``LiveSource`` holds what both brokers share: a REST snapshot of the option chain
for each selected expiry, then a stream of quotes for the strikes nearest the
money. If the stream is unavailable it keeps the chain fresh by polling REST
within the broker's rate limits. ``UpstoxSource`` uses Upstox's option chain
call and V3 feed; ``KiteSource`` builds chains from Zerodha's instrument list
and quotes and streams from Kite Ticker. ``DemoSource`` needs no account.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timedelta

import numpy as np

from ..core.chain import ChainSnapshot, ExpiryChain
from ..core.timeutil import now_ist
from .broker import BrokerError, TokenExpired
from .demo import DEMO_UNDERLYINGS, DemoMarket, demo_expiries
from .feed import MarketFeed, Tick
from .instruments import INDIA_VIX_KEY, KITE_INDIA_VIX, InstrumentMaster, Underlying
from .kite_api import KiteClient, apply_quote
from .kite_feed import KiteFeed

log = logging.getLogger(__name__)

MAX_STREAM_KEYS = 1500          # comfortably inside both brokers' per-connection limits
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


# ----------------------------------------------------------------- live ----

class LiveSource(Source):
    """What every broker shares. Subclasses fetch chains and pick the feed."""

    kind = "live"
    broker = "Broker"
    vix_key = ""

    def __init__(self, client, master: InstrumentMaster):
        self.client = client
        self.master = master
        self.lock = threading.Lock()
        self.snap: ChainSnapshot | None = None
        self.index: dict[str, tuple[int, int, str]] = {}
        self.und: Underlying | None = None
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

    # ------------------------------------------------------ broker hooks ----

    def _load(self, und: Underlying, expiries: list[datetime]) -> tuple[float, list[ExpiryChain]]:
        """Spot and one quoted chain per expiry."""
        raise NotImplementedError

    def _fetch(self, exp: datetime) -> tuple[float, ExpiryChain]:
        """Fresh spot and chain for one expiry of the open underlying."""
        raise NotImplementedError

    def _spot_key(self) -> str:
        return self.und.key

    def _make_feed(self) -> MarketFeed:
        raise NotImplementedError

    def _subscriptions(self, opts: list[str], spot_key: str) -> dict[str, list[str]]:
        raise NotImplementedError

    # ---------------------------------------------------------- loading ----

    def open(self, und_id: str, expiries: list[datetime]):
        und = self.master.underlyings[und_id]
        spot, chains = self._load(und, expiries)
        chains = [c for c in chains if c.strikes.size]
        if not chains:
            raise BrokerError(f"{self.broker} returned no option quotes for {und.symbol}.")
        with self.lock:
            self.und = und
            self.snap = ChainSnapshot(underlying=und.symbol, underlying_key=self._spot_key(), spot=spot,
                                      timestamp=now_ist(), expiries=chains, lot_size=und.lot_size)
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
            self.feed = self._make_feed()
            self.feed.start()
        with self.lock:
            opts = self._stream_keys()
            spot_key = self.snap.underlying_key
        self.feed.set_subscriptions(self._subscriptions(opts, spot_key))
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
        self.resync_i += 1
        try:
            spot, fresh = self._fetch(exp)
        except TokenExpired:
            self._status = ("expired", f"{self.broker} session expired. Log in again to continue.")
            self.next_resync = float("inf")
            return
        except BrokerError as exc:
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
                vix = self.client.daily_closes(self.vix_key, 380)
                if vix:
                    closes = [c for _, c in vix][-252:]
                    ctx["vix"] = {"last": closes[-1], "closes": closes[:-1], "as_of": vix[-1][0]}
        except BrokerError as exc:
            log.info("history unavailable: %s", exc)
        self._ctx, self._ctx_for = ctx, self.und.key
        return ctx

    def close(self):
        if self.feed:
            self.feed.stop()
            self.feed = None


# --------------------------------------------------------------- upstox ----

class UpstoxSource(LiveSource):
    kind = "upstox"
    broker = "Upstox"
    vix_key = INDIA_VIX_KEY

    def _load(self, und, expiries):
        chains, spot = [], float("nan")
        for exp in expiries:
            s, ch = self.client.option_chain(und.key, exp.date())
            if ch.strikes.size:
                ch.expiry = exp
                chains.append(ch)
                spot = s if np.isfinite(s) else spot
        return spot, chains

    def _fetch(self, exp):
        return self.client.option_chain(self.und.key, exp.date())

    def _make_feed(self):
        return MarketFeed(self.client.feed_url, self._on_ticks, self._on_feed_status)

    def _subscriptions(self, opts, spot_key):
        return {"option_greeks": opts, "ltpc": [spot_key]}


# ----------------------------------------------------------------- kite ----

class KiteSource(LiveSource):
    """Zerodha has no option chain call: chains come from the instrument list, quotes from /quote."""

    kind = "kite"
    broker = "Zerodha"
    vix_key = KITE_INDIA_VIX

    def __init__(self, client: KiteClient, master: InstrumentMaster):
        super().__init__(client, master)
        self.symbols: dict[str, str] = {}      # instrument token -> "NFO:TRADINGSYMBOL"
        self.spot_token: str | None = None

    def _empty_chain(self, und: Underlying, exp: datetime) -> ExpiryChain:
        opts = und.options_for(exp)
        strikes = sorted({c.strike for c in opts})
        pos = {k: i for i, k in enumerate(strikes)}
        ch = ExpiryChain.empty(exp, strikes)
        for c in opts:
            (ch.call_keys if c.option_type == "CE" else ch.put_keys)[pos[c.strike]] = c.instrument_key
            self.symbols[c.instrument_key] = c.symbol
        fut = und.future_for(exp)
        if fut:
            ch.future_key = fut.instrument_key
            self.symbols[fut.instrument_key] = fut.symbol
        return ch

    def _quote_chains(self, und: Underlying, chains: list[ExpiryChain]) -> float:
        """Fill ``chains`` in place from batched quote calls; returns spot."""
        wanted = [und.key]
        for ch in chains:
            wanted += [self.symbols[k] for k in ch.call_keys + ch.put_keys + [ch.future_key] if k]
        quotes = self.client.quotes(wanted)
        for ch in chains:
            for side in ("call", "put"):
                for i, key in enumerate(getattr(ch, f"{side}_keys")):
                    q = quotes.get(self.symbols.get(key))
                    if q:
                        apply_quote(ch, side, i, q)
            fq = quotes.get(self.symbols.get(ch.future_key))
            if fq and fq.get("last_price"):
                ch.future_price = float(fq["last_price"])
        sq = quotes.get(und.key) or {}
        if sq.get("instrument_token"):
            self.spot_token = str(sq["instrument_token"])
        if sq.get("last_price"):
            return float(sq["last_price"])
        # Spot index not listed under the expected symbol: the nearest future is the closest stand-in.
        log.warning("no spot quote for %s, using the nearest future", und.key)
        futs = [ch.future_price for ch in chains if ch.future_price]
        return futs[0] if futs else float("nan")

    def _load(self, und, expiries):
        self.spot_token = None
        chains = [self._empty_chain(und, exp) for exp in expiries]
        return self._quote_chains(und, chains), chains

    def _fetch(self, exp):
        ch = self._empty_chain(self.und, exp)
        return self._quote_chains(self.und, [ch]), ch

    def _spot_key(self) -> str:
        return self.spot_token or self.und.key

    def _make_feed(self):
        return KiteFeed(self.client.ws_url, self._on_ticks, self._on_feed_status)

    def _subscriptions(self, opts, spot_key):
        return {"full": opts + ([spot_key] if spot_key.isdigit() else [])}
