"""Column-oriented option chain containers shared by data sources and the surface builder."""

from __future__ import annotations

import copy
import dataclasses
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np


def _nan(n):
    return np.full(n, np.nan)


@dataclass
class ExpiryChain:
    """Quotes for one expiry; every array is aligned with ``strikes`` (ascending)."""

    expiry: datetime
    strikes: np.ndarray
    call_keys: list[str | None] = field(default_factory=list)
    put_keys: list[str | None] = field(default_factory=list)
    call_bid: np.ndarray = None
    call_ask: np.ndarray = None
    call_ltp: np.ndarray = None
    call_oi: np.ndarray = None
    call_volume: np.ndarray = None
    put_bid: np.ndarray = None
    put_ask: np.ndarray = None
    put_ltp: np.ndarray = None
    put_oi: np.ndarray = None
    put_volume: np.ndarray = None
    future_price: float | None = None
    future_key: str | None = None

    def __post_init__(self):
        self.strikes = np.asarray(self.strikes, dtype=float)
        n = self.strikes.size
        for name in ("call_bid", "call_ask", "call_ltp", "call_oi", "call_volume",
                     "put_bid", "put_ask", "put_ltp", "put_oi", "put_volume"):
            val = getattr(self, name)
            setattr(self, name, _nan(n) if val is None else np.asarray(val, dtype=float).copy())
        if not self.call_keys:
            self.call_keys = [None] * n
        if not self.put_keys:
            self.put_keys = [None] * n

    @classmethod
    def empty(cls, expiry: datetime, strikes, call_keys=None, put_keys=None):
        return cls(expiry=expiry, strikes=strikes, call_keys=list(call_keys or []), put_keys=list(put_keys or []))


@dataclass
class ChainSnapshot:
    underlying: str
    underlying_key: str
    spot: float
    timestamp: datetime
    expiries: list[ExpiryChain]
    lot_size: int | None = None

    def copy(self) -> "ChainSnapshot":
        """Copy quote arrays (cheap); instrument key lists are shared, never mutated."""
        exps = []
        for e in self.expiries:
            c = copy.copy(e)
            for name in _ARRAYS:
                setattr(c, name, getattr(e, name).copy())
            exps.append(c)
        return dataclasses.replace(self, expiries=exps)


_ARRAYS = ("strikes", "call_bid", "call_ask", "call_ltp", "call_oi", "call_volume",
           "put_bid", "put_ask", "put_ltp", "put_oi", "put_volume")
