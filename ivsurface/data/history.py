"""Daily history of constant-maturity metrics, recorded locally while the app runs.

Neither broker publishes historical implied volatility, so percentiles and
averages are computed from what this PC has recorded (one row per underlying
per day, overwritten through the session so the last reading of the day wins).
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

from .settings import app_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS daily (
    underlying TEXT NOT NULL,
    day TEXT NOT NULL,
    atm30 REAL, rr30 REAL, bf30 REAL,
    spot REAL,
    PRIMARY KEY (underlying, day)
)"""


class HistoryStore:
    def __init__(self, path: Path | None = None):
        self.path = path or app_dir() / "history.sqlite"
        self.lock = threading.Lock()
        with self._conn() as c:
            c.execute(SCHEMA)

    @contextmanager
    def _conn(self):
        # sqlite3's own context manager only commits; close too so the file is never held open.
        c = sqlite3.connect(self.path, timeout=5)
        try:
            with c:
                yield c
        finally:
            c.close()

    def record(self, underlying: str, day: date, atm30: float, rr30: float | None, bf30: float | None, spot: float):
        def clean(x):
            return None if x is None or x != x else float(x)
        with self.lock, self._conn() as c:
            c.execute("INSERT OR REPLACE INTO daily VALUES (?,?,?,?,?,?)",
                      (underlying, day.isoformat(), clean(atm30), clean(rr30), clean(bf30), clean(spot)))

    def load(self, underlying: str, days: int = 366, before: date | None = None) -> list[dict]:
        """Rows strictly before ``before`` (default today) so today is compared with the past."""
        before = before or date.today()
        start = before - timedelta(days=days)
        with self.lock, self._conn() as c:
            rows = c.execute("SELECT day, atm30, rr30, bf30, spot FROM daily WHERE underlying=? AND day>=? AND day<? "
                             "ORDER BY day", (underlying, start.isoformat(), before.isoformat())).fetchall()
        return [{"date": date.fromisoformat(d), "atm30": a, "rr30": r, "bf30": b, "spot": s} for d, a, r, b, s in rows]
