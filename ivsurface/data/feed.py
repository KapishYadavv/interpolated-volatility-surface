"""Upstox Market Data Feed V3 (websocket, protobuf) with automatic reconnects.

``MarketFeed`` also carries the reconnect and subscription logic for other
brokers' feeds (see ``kite_feed``), which override only the protocol hooks.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Callable

import websocket

from .proto import MarketDataFeedV3_pb2 as pb

log = logging.getLogger(__name__)

BATCH = 100


@dataclass
class Tick:
    ltp: float | None = None
    bid: float | None = None
    ask: float | None = None
    oi: float | None = None
    volume: float | None = None


def decode(message: bytes) -> dict[str, Tick]:
    resp = pb.FeedResponse.FromString(message)
    out: dict[str, Tick] = {}
    for key, feed in resp.feeds.items():
        kind = feed.WhichOneof("FeedUnion")
        t = Tick()
        if kind == "ltpc":
            t.ltp = feed.ltpc.ltp or None
        elif kind == "firstLevelWithGreeks":
            fl = feed.firstLevelWithGreeks
            t.ltp = fl.ltpc.ltp or None
            if fl.HasField("firstDepth"):
                t.bid, t.ask = fl.firstDepth.bidP, fl.firstDepth.askP
            t.oi, t.volume = fl.oi, float(fl.vtt)
        elif kind == "fullFeed":
            ff = feed.fullFeed
            sub = ff.WhichOneof("FullFeedUnion")
            if sub == "marketFF":
                m = ff.marketFF
                t.ltp = m.ltpc.ltp or None
                if m.marketLevel.bidAskQuote:
                    q = m.marketLevel.bidAskQuote[0]
                    t.bid, t.ask = q.bidP, q.askP
                t.oi, t.volume = m.oi, float(m.vtt)
            elif sub == "indexFF":
                t.ltp = ff.indexFF.ltpc.ltp or None
        else:
            continue
        out[key] = t
    return out


def build_request(method: str, keys: list[str], mode: str | None = None) -> bytes:
    data = {"instrumentKeys": keys}
    if mode:
        data["mode"] = mode
    return json.dumps({"guid": uuid.uuid4().hex, "method": method, "data": data}).encode()


class MarketFeed:
    """Keeps one websocket open and the requested keys subscribed (Upstox V3 protocol).

    ``url_provider`` returns a fresh authorised wss:// URL (each is single-use).
    Callbacks run on the feed thread.
    """

    def __init__(self, url_provider: Callable[[], str], on_ticks: Callable[[dict[str, Tick]], None],
                 on_status: Callable[[str, str], None] = lambda state, msg: None):
        self.url_provider = url_provider
        self.on_ticks = on_ticks
        self.on_status = on_status
        self.want: dict[str, str] = {}          # key -> mode
        self.sent: dict[str, str] = {}
        self.ws: websocket.WebSocketApp | None = None
        self.lock = threading.Lock()
        self.stop_flag = threading.Event()
        self.connected = False
        self.thread: threading.Thread | None = None
        self.fatal = False
        self.name = "upstox"

    # ------------------------------------------------------ subscriptions ----

    def set_subscriptions(self, keys_by_mode: dict[str, list[str]]):
        with self.lock:
            self.want = {k: mode for mode, keys in keys_by_mode.items() for k in keys}
        self._sync()

    def _send(self, payload: bytes):
        if self.ws is not None and self.connected:
            self.ws.send(payload, opcode=websocket.ABNF.OPCODE_BINARY)

    # Protocol hooks, overridden by other brokers' feeds.
    def _subscribe(self, keys: list[str], mode: str):
        self._send(build_request("sub", keys, mode))

    def _unsubscribe(self, keys: list[str]):
        self._send(build_request("unsub", keys))

    def decode(self, message: bytes) -> dict[str, Tick]:
        return decode(message)

    def on_text(self, message: str):
        pass

    def _sync(self):
        if not self.connected:
            return
        with self.lock:
            want, sent = dict(self.want), dict(self.sent)
        drop = [k for k in sent if k not in want]
        try:
            for i in range(0, len(drop), BATCH):
                self._unsubscribe(drop[i:i + BATCH])
            by_mode: dict[str, list[str]] = {}
            for k, mode in want.items():
                if sent.get(k) != mode:
                    by_mode.setdefault(mode, []).append(k)
            for mode, keys in by_mode.items():
                for i in range(0, len(keys), BATCH):
                    self._subscribe(keys[i:i + BATCH], mode)
        except websocket.WebSocketException as exc:
            log.warning("subscription send failed: %s", exc)
            return
        with self.lock:
            self.sent = want

    # --------------------------------------------------------- lifecycle ----

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_flag.clear()
        self.thread = threading.Thread(target=self._run, name=f"{self.name}-feed", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_flag.set()
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:  # noqa: BLE001 - closing a dead socket
                pass

    def _run(self):
        backoff = 1.0
        while not self.stop_flag.is_set():
            try:
                url = self.url_provider()
            except Exception as exc:  # noqa: BLE001 - surface any auth/network failure
                self.on_status("error", str(exc))
                if getattr(exc, "status", None) == 401:
                    self.fatal = True
                    return
                self.stop_flag.wait(min(backoff, 30))
                backoff *= 2
                continue
            self.on_status("connecting", "Connecting to live feed...")
            self.ws = websocket.WebSocketApp(url, on_open=self._on_open, on_message=self._on_message,
                                             on_error=self._on_error, on_close=self._on_close)
            started = time.monotonic()
            self.ws.run_forever(ping_interval=20, ping_timeout=10)
            self.connected = False
            with self.lock:
                self.sent = {}
            if self.stop_flag.is_set():
                break
            if time.monotonic() - started > 60:
                backoff = 1.0
            self.on_status("reconnecting", f"Live feed dropped, retrying in {backoff:.0f}s")
            self.stop_flag.wait(min(backoff, 30))
            backoff = min(backoff * 2, 30)
        self.on_status("stopped", "Live feed stopped")

    def _on_open(self, ws):
        self.connected = True
        self.on_status("live", "Live feed connected")
        self._sync()

    def _on_message(self, ws, message):
        if isinstance(message, str):
            self.on_text(message)
            return
        try:
            ticks = self.decode(message)
        except Exception as exc:  # noqa: BLE001 - never kill the socket on one bad frame
            log.warning("could not decode feed message: %s", exc)
            return
        if ticks:
            self.on_ticks(ticks)

    def _on_error(self, ws, error):
        self.on_status("error", f"Live feed error: {error}")

    def _on_close(self, ws, code, msg):
        self.connected = False
