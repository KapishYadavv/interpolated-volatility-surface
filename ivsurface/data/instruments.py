"""Instrument masters: every NSE/BSE F&O underlying and its option contracts.

Upstox publishes public files and Zerodha serves a CSV per exchange; both are
refreshed each morning. We cache a compact F&O subset once per day in the app folder.
"""

from __future__ import annotations

import gzip
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import requests

from ..core.timeutil import IST, expiry_from_date, expiry_from_epoch_ms
from .broker import BrokerError, TokenExpired
from .settings import app_dir

SOURCES = {
    "NSE": "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz",
    "BSE": "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz",
}
FO_SEGMENTS = {"NSE_FO", "BSE_FO"}
# Shown first, in this order; everything else is sorted alphabetically.
PRIORITY = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX", "BANKEX", "SENSEX50"]
INDIA_VIX_KEY = "NSE_INDEX|India VIX"
KITE_INDIA_VIX = "NSE:INDIA VIX"
# Kite names index options after the F&O symbol; the spot index has its own trading symbol.
KITE_INDEX_SPOT = {
    "NIFTY": "NSE:NIFTY 50", "BANKNIFTY": "NSE:NIFTY BANK", "FINNIFTY": "NSE:NIFTY FIN SERVICE",
    "MIDCPNIFTY": "NSE:NIFTY MID SELECT", "NIFTYNXT50": "NSE:NIFTY NEXT 50", "NIFTYFPI": "NSE:NIFTY FPI 150",
    "SENSEX": "BSE:SENSEX", "BANKEX": "BSE:BANKEX", "SENSEX50": "BSE:SNSX50", "FOCIT": "BSE:BSE FOCUSED IT",
}


@dataclass(frozen=True)
class Contract:
    instrument_key: str
    expiry: datetime
    strike: float
    option_type: str      # CE | PE | FUT
    symbol: str = ""      # Kite only: "NFO:NIFTY26DEC24000CE", used to request quotes


@dataclass
class Underlying:
    symbol: str
    name: str
    key: str              # spot instrument: "NSE_INDEX|Nifty 50" (Upstox) or "NSE:NIFTY 50" (Kite)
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


def parse_kite_master(rows: list[dict]) -> dict[str, Underlying]:
    """Group rows of Kite's NFO/BFO instrument CSV by underlying name."""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        if r.get("exchange") in ("NFO", "BFO") and r.get("instrument_type") in ("CE", "PE", "FUT") and r.get("name"):
            groups[(r["exchange"], r["name"])].append(r)
    out: dict[str, Underlying] = {}
    for (exch, name), items in sorted(groups.items()):
        opts = [r for r in items if r["instrument_type"] in ("CE", "PE")]
        if not opts or name in out:    # a name listed on both exchanges keeps its NSE options
            continue
        cash = "NSE" if exch == "NFO" else "BSE"
        contracts = [Contract(str(r["instrument_token"]), expiry_from_date(r["expiry"]), float(r.get("strike") or 0.0),
                              r["instrument_type"], f"{exch}:{r['tradingsymbol']}") for r in items if r.get("expiry")]
        out[name] = Underlying(symbol=name, name=name, key=KITE_INDEX_SPOT.get(name, f"{cash}:{name}"),
                               kind="INDEX" if name in KITE_INDEX_SPOT else "EQUITY", exchange=cash,
                               lot_size=int(float(opts[0].get("lot_size") or 1)), contracts=contracts)
    return out


class InstrumentMaster:
    """Upstox's public instrument files."""

    cache_name = "fo_instruments.json"
    broker = "Upstox"

    def __init__(self, cache_dir: Path | None = None):
        self.cache = (cache_dir or app_dir()) / self.cache_name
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

    def _download(self, progress=None) -> list[dict]:
        rows = []
        for exch, url in SOURCES.items():
            if progress:
                progress(f"Downloading {exch} contract list...")
            resp = requests.get(url, timeout=60)
            resp.raise_for_status()
            data = json.loads(gzip.decompress(resp.content))
            rows += [r for r in data if r.get("segment") in FO_SEGMENTS]
        keep = ("segment", "name", "exchange", "expiry", "instrument_type", "underlying_symbol", "asset_symbol",
                "instrument_key", "lot_size", "underlying_key", "underlying_type", "strike_price")
        return [{k: r.get(k) for k in keep} for r in rows]

    def _parse(self, rows: list[dict]) -> dict[str, Underlying]:
        return parse_master(rows)

    def load(self, progress=None, force: bool = False) -> list[Underlying]:
        rows = None if force else self._fresh_cache()
        if rows is None:
            try:
                rows = self._download(progress)
            except TokenExpired:
                raise
            except (requests.RequestException, OSError, ValueError, BrokerError):
                # Offline: fall back to whatever we cached last, however old.
                if not self.cache.exists():
                    raise
                rows = json.loads(self.cache.read_text(encoding="utf-8")).get("rows", [])
            else:
                self.cache.write_text(json.dumps({"date": date.today().isoformat(), "rows": rows}), encoding="utf-8")
        self.underlyings = self._parse(rows)
        return sort_underlyings(self.underlyings)


class KiteInstrumentMaster(InstrumentMaster):
    """Zerodha's NFO and BFO instrument CSVs (need a logged-in Kite client)."""

    cache_name = "kite_fo_instruments.json"
    broker = "Zerodha"

    def __init__(self, client, cache_dir: Path | None = None):
        super().__init__(cache_dir)
        self.client = client

    def _download(self, progress=None) -> list[dict]:
        keep = ("instrument_token", "tradingsymbol", "name", "expiry", "strike", "lot_size", "instrument_type",
                "exchange")
        rows = []
        for exch in ("NFO", "BFO"):
            if progress:
                progress(f"Downloading {exch} contract list...")
            rows += [{k: r.get(k) for k in keep} for r in self.client.instruments(exch)
                     if r.get("instrument_type") in ("CE", "PE", "FUT")]
        return rows

    def _parse(self, rows: list[dict]) -> dict[str, Underlying]:
        return parse_kite_master(rows)
