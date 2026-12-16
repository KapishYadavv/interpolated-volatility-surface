"""Time handling. Indian F&O contracts expire at 15:30 IST."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), "IST")
EXPIRY_TIME = time(15, 30)
SECONDS_PER_YEAR = 365.0 * 24 * 3600
MIN_T_SECONDS = 15 * 60  # avoid blow-ups in the last minutes before expiry


def now_ist() -> datetime:
    return datetime.now(IST)


def expiry_from_date(d: date | str) -> datetime:
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return datetime.combine(d, EXPIRY_TIME, tzinfo=IST)


def expiry_from_epoch_ms(ms: int | float) -> datetime:
    # Instrument master stores 15:29:59 IST; snap to the official close.
    dt = datetime.fromtimestamp(ms / 1000.0, tz=IST)
    return expiry_from_date(dt.date())


def year_fraction(now: datetime, expiry: datetime) -> float:
    """ACT/365 year fraction including intraday time; floored near expiry."""
    secs = (expiry - now).total_seconds()
    if secs <= 0:
        return 0.0
    return max(secs, MIN_T_SECONDS) / SECONDS_PER_YEAR
