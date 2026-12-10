"""End-of-day price guard shared by the daily scan and the portfolio / shortlist jobs.

Why it exists: Yahoo Finance returns a LIVE bar for today while the Indian market is open, and for some stocks the final
bar of the day is posted late (the scan then carries yesterday's close forward). A paper trade or a shortlist price must
only ever use the official day-end close, so:

* the daily scan drops today's bar when it runs before the cutoff (drop_unfinished_session) and records the stocks whose
  final bar is missing (stale_last_bar) in data/meta.json under "stale_prices";
* every job that trades or records prices (momentum portfolio, model portfolio, weekly / monthly shortlist) checks the
  scan with scan_is_end_of_day() and ignores stale-price stocks (stale_symbols()).

Set ALLOW_INTRADAY_SCAN=1 to override the time check (testing only).
"""
import os
from datetime import datetime, time, timedelta, timezone

import pandas as pd

IST = timezone(timedelta(hours=5, minutes=30))
CLOSE_CUTOFF = time(16, 30)          # NSE closes 15:30 IST; an hour later the day-end bar is final


def _truthy(name):
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def scan_is_end_of_day(info, cutoff=CLOSE_CUTOFF):
    """(ok, reason). True when the saved scan was written after the market closed on its own date (or on a later day)."""
    if _truthy("ALLOW_INTRADAY_SCAN"):
        return True, "intraday check overridden by ALLOW_INTRADAY_SCAN"
    as_of = str((info or {}).get("as_of", ""))[:10]
    generated = (info or {}).get("generated_at")
    if not as_of or not generated:
        return True, "scan has no timestamp to check"
    try:
        stamp = datetime.fromisoformat(str(generated))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=IST)
        stamp = stamp.astimezone(IST)
        as_of_day = datetime.strptime(as_of, "%Y-%m-%d").date()
    except ValueError:
        return True, "scan timestamp could not be read"
    if stamp.date() > as_of_day:
        return True, f"scan for {as_of} was written on {stamp:%Y-%m-%d}"
    if stamp.date() == as_of_day and stamp.time() >= cutoff:
        return True, f"scan for {as_of} was written at {stamp:%H:%M} IST, after the close"
    return False, (f"the saved scan for {as_of} was written at {stamp:%H:%M} IST, before the {cutoff:%H:%M} IST end-of-day "
                   "cutoff, so its prices may be live (not day-end closes)")


def stale_symbols(info):
    """Symbols whose final bar was missing when the scan ran (their scan close is a carried-forward price)."""
    return set(str(s) for s in ((info or {}).get("stale_prices") or []))


def drop_unfinished_session(md, now=None, cutoff=CLOSE_CUTOFF):
    """Remove today's (still live) bar from downloaded market data when run before the cutoff.

    `md` is the dict of DataFrames {"Close","High","Low","Volume"}. Returns (md, dropped_date or None).
    """
    now = now or datetime.now(IST)
    close = md["Close"]
    if len(close) == 0:
        return md, None
    last_bar = pd.Timestamp(close.index[-1]).tz_localize(None).normalize() if getattr(close.index[-1], "tzinfo", None) else pd.Timestamp(close.index[-1]).normalize()
    today = pd.Timestamp(now.astimezone(IST).date())
    if last_bar == today and now.astimezone(IST).time() < cutoff:
        cleaned = {}
        for key, frame in md.items():
            index = frame.index.tz_localize(None) if getattr(frame.index, "tz", None) is not None else frame.index
            cleaned[key] = frame[index.normalize() < today]
        return cleaned, today.date()
    return md, None


def stale_last_bar(md):
    """Tickers with no real bar on the final date (Volume is not forward-filled, so a missing bar shows as NaN)."""
    volume = md.get("Volume")
    if volume is None or len(volume) == 0:
        return []
    last = volume.iloc[-1]
    return [ticker for ticker in volume.columns if pd.isna(last[ticker])]


def ticker_to_symbol(ticker):
    text = str(ticker)
    return text[:-3] if text.upper().endswith(".NS") else text
