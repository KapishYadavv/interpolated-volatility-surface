"""Zerodha Kite Ticker (websocket, binary packets) on top of MarketFeed's reconnect logic.

Docs: https://kite.trade/docs/connect/v3/websocket/
"""

from __future__ import annotations

import json
import logging
import struct

from .feed import MarketFeed, Tick

log = logging.getLogger(__name__)

SEG_CDS, SEG_BCD, SEG_INDICES = 3, 6, 9     # instrument_token & 0xFF


def _divisor(token: int) -> float:
    seg = token & 0xFF
    return 1e7 if seg == SEG_CDS else 1e4 if seg == SEG_BCD else 100.0


def parse_packet(pkt: bytes) -> tuple[str, Tick] | None:
    if len(pkt) < 8:
        return None
    token, ltp = struct.unpack_from(">II", pkt, 0)
    div = _divisor(token)
    t = Tick(ltp=ltp / div or None)
    if (token & 0xFF) != SEG_INDICES and len(pkt) >= 44:
        t.volume = float(struct.unpack_from(">I", pkt, 16)[0])
        if len(pkt) >= 184:
            t.oi = float(struct.unpack_from(">I", pkt, 48)[0])
            # Ten 12-byte depth entries from byte 64: five bids, then five offers. Price is the second field.
            t.bid = struct.unpack_from(">I", pkt, 64 + 4)[0] / div
            t.ask = struct.unpack_from(">I", pkt, 64 + 5 * 12 + 4)[0] / div
    return str(token), t


def parse_ticks(message: bytes) -> dict[str, Tick]:
    """Split one binary frame into ticks keyed by instrument token. A 1-byte frame is a heartbeat."""
    out: dict[str, Tick] = {}
    if len(message) < 4:
        return out
    (count,) = struct.unpack_from(">H", message, 0)
    pos = 2
    for _ in range(count):
        if pos + 2 > len(message):
            break
        (size,) = struct.unpack_from(">H", message, pos)
        pos += 2
        parsed = parse_packet(message[pos:pos + size])
        pos += size
        if parsed:
            out[parsed[0]] = parsed[1]
    return out


class KiteFeed(MarketFeed):
    """Same interface as MarketFeed; keys are instrument tokens as strings, mode is ltp/quote/full."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "kite"

    def _send_json(self, payload: dict):
        if self.ws is not None and self.connected:
            self.ws.send(json.dumps(payload))

    def _subscribe(self, keys: list[str], mode: str):
        tokens = [int(k) for k in keys]
        self._send_json({"a": "subscribe", "v": tokens})
        self._send_json({"a": "mode", "v": [mode, tokens]})

    def _unsubscribe(self, keys: list[str]):
        self._send_json({"a": "unsubscribe", "v": [int(k) for k in keys]})

    def decode(self, message: bytes) -> dict[str, Tick]:
        return parse_ticks(message)

    def on_text(self, message: str):
        try:
            msg = json.loads(message)
        except ValueError:
            return
        if msg.get("type") == "error":
            log.warning("Kite ticker: %s", msg.get("data"))
            self.on_status("error", f"Live feed: {msg.get('data')}")
