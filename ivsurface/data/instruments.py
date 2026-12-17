"""Upstox instrument master: every NSE/BSE F&O underlying and its option contracts.

The public files are refreshed by Upstox each morning; we cache a compact F&O
subset once per day in the app folder.
"""

from __future__ import annotations

import gzip
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import requests

from ..core.timeutil import IST, expiry_from_epoch_ms
from .settings import app_dir

SOURCES = {
    "NSE": "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz",
    "BSE": "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz",
}
FO_SEGMENTS = {"NSE_FO", "BSE_FO"}
# Shown first, in this order; everything else is sorted alphabetically.
PRIORITY = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX", "SENSEX50"]
INDIA_VIX_KEY = "NSE_INDEX|India VIX"


@dataclass(frozen=True)
class Contract:
    instrument_key: str
    expiry: datetime
    strike: float
    option_type: str      # CE | PE | FUT


@dataclass
class Underlying:
    symbol: str
    name: str
    key: str              # e.g. "NSE_INDEX|Nifty 50" or "NSE_EQ|INE002A01018"
    kind: str             # INDEX | EQUITY
    exchange: str
    lot_size: int
    contracts: list[Contract]

    @property
    def label(self) -> str:
        kind = "Index" if self.kind == "INDEX" else "Stock"
        return f"{self.symbol}  ·  {self.name.title() if self.name != self.symbol else kind}  ({self.exchange})"

    def expiries(self, today: datetime | None = None) -> list[datetime]:
        today = today or datetime.now(IST)
        return sorted({c.expiry for c in self.contracts if c.option_type in ("CE", "PE") and c.expiry > today})

    def options_for(self, expiry: datetime) -> list[Contract]:
        return [c for c in self.contracts if c.expiry == expiry and c.option_type in ("CE", "PE")]

    def future_for(self, expiry: datetime) -> Contract | None:
        futs = sorted((c for c in self.contracts if c.option_type == "FUT"), key=lambda c: c.expiry)
        same = [c for c in futs if c.expiry == expiry]
        return same[0] if same else None


def parse_master(rows: list[dict]) -> dict[str, Underlying]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r.get("segment") in FO_SEGMENTS and r.get("instrument_type") in ("CE", "PE", "FUT") and r.get("underlying_key"):
            groups[r["underlying_key"]].append(r)
    out: dict[str, Underlying] = {}
    for key, items in groups.items():
        opts = [r for r in items if r["instrument_type"] in ("CE", "PE")]
        if not opts:
            continue
        first = opts[0]
        sym = first.get("underlying_symbol") or first.get("asset_symbol") or first.get("name")
        contracts = [Contract(r["instrument_key"], expiry_from_epoch_ms(r["expiry"]),
                              float(r.get("strike_price") or 0.0), r["instrument_type"]) for r in items if r.get("expiry")]
        out[sym] = Underlying(symbol=sym, name=first.get("name", sym), key=key,
                              kind=first.get("underlying_type", "EQUITY"), exchange=first.get("exchange", ""),
                              lot_size=int(first.get("lot_size") or 1), contracts=contracts)
    return out


def sort_underlyings(unds: dict[str, Underlying]) -> list[Underlying]:
    pri = [unds[s] for s in PRIORITY if s in unds]
    idx = sorted((u for s, u in unds.items() if u.kind == "INDEX" and s not in PRIORITY), key=lambda u: u.symbol)
    stk = sorted((u for s, u in unds.items() if u.kind != "INDEX" and s not in PRIORITY), key=lambda u: u.symbol)
    return pri + idx + stk


class InstrumentMaster:
    def __init__(self, cache_dir: Path | None = None):
        self.cache = (cache_dir or app_dir()) / "fo_instruments.json"
        self.underlyings: dict[str, Underlying] = {}

    def _fresh_cache(self) -> list[dict] | None:
        if not self.cache.exists():
            return None
        try:
            blob = json.loads(self.cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if blob.get("date") != date.today().isoformat():
            return None
        return blob.get("rows")

    def load(self, progress=None, force: bool = False) -> list[Underlying]:
        rows = None if force else self._fresh_cache()
        if rows is None:
            rows = []
            try:
                for i, (exch, url) in enumerate(SOURCES.items()):
                    if progress:
                        progress(f"Downloading {exch} contract list...")
                    resp = requests.get(url, timeout=60)
                    resp.raise_for_status()
                    data = json.loads(gzip.decompress(resp.content))
                    rows += [r for r in data if r.get("segment") in FO_SEGMENTS]
            except (requests.RequestException, OSError, ValueError):
                # Offline: fall back to whatever we cached last, however old.
                if self.cache.exists():
                    rows = json.loads(self.cache.read_text(encoding="utf-8")).get("rows", [])
                else:
                    raise
            else:
                keep = ("segment", "name", "exchange", "expiry", "instrument_type", "underlying_symbol", "asset_symbol",
                        "instrument_key", "lot_size", "underlying_key", "underlying_type", "strike_price")
                rows = [{k: r.get(k) for k in keep} for r in rows]
                self.cache.write_text(json.dumps({"date": date.today().isoformat(), "rows": rows}), encoding="utf-8")
        self.underlyings = parse_master(rows)
        return sort_underlyings(self.underlyings)
