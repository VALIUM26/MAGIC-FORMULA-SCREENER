"""
Live (15-min delayed) prices and FX rates from Yahoo Finance, free via yfinance.

Prices are fetched in one batched call per chunk of tickers, which is far faster
and lighter on Yahoo than calling each ticker individually.
"""

from __future__ import annotations

import pandas as pd
import yfinance as yf

# Yahoo quotes London stocks in pence (GBp / GBX). Convert to pounds (GBP).
MINOR_UNITS = {"GBp": ("GBP", 100.0), "GBX": ("GBP", 100.0), "ZAc": ("ZAR", 100.0),
               "ILA": ("ILS", 100.0)}


def to_major(price: float, ccy: str) -> tuple[float, str]:
    """Convert a price quoted in minor units (pence) to major units (pounds)."""
    if ccy in MINOR_UNITS:
        major, factor = MINOR_UNITS[ccy]
        return price / factor, major
    return price, ccy


def _last_valid(close: pd.DataFrame) -> pd.DataFrame:
    """Last non-empty close per ticker, with the timestamp of that bar."""
    rows = []
    for tk in close.columns:
        s = close[tk].dropna()
        if len(s):
            rows.append({"ticker": tk, "live_price": float(s.iloc[-1]), "price_time": s.index[-1]})
    return pd.DataFrame(rows)


def get_live_prices(tickers: list[str], chunk: int = 200) -> pd.DataFrame:
    """
    Latest price for each ticker from hourly bars (15-min delayed in market hours).
    Hourly, not daily: Yahoo's latest DAILY bar is sometimes left empty for a day,
    which silently returns a stale close. Intraday bars don't have that gap.
    """
    frames = []
    for i in range(0, len(tickers), chunk):
        batch = tickers[i:i + chunk]
        try:
            data = yf.download(batch, period="5d", interval="1h", auto_adjust=False,
                               progress=False, threads=True, group_by="column")
        except Exception:
            continue  # one failed chunk shouldn't break the app
        if data is None or data.empty:
            continue
        close = data["Close"]
        if isinstance(close, pd.Series):  # single ticker returns a Series
            close = close.to_frame(batch[0])
        frames.append(_last_valid(close))
    if not frames:
        return pd.DataFrame(columns=["ticker", "live_price", "price_time"])
    return pd.concat(frames, ignore_index=True)


def get_fx_to_usd(currencies: set[str]) -> dict[str, float]:
    """
    USD value of one unit of each currency, e.g. {'EUR': 1.08, 'GBP': 1.27}.
    Uses Yahoo FX pairs like 'EURUSD=X'. Minor units are mapped to majors first.
    """
    majors = {MINOR_UNITS.get(c, (c, 1))[0] for c in currencies if c}
    rates = {"USD": 1.0}
    pairs = {f"{c}USD=X": c for c in majors if c != "USD"}
    if pairs:
        px = get_live_prices(list(pairs))
        for _, r in px.iterrows():
            rates[pairs[r["ticker"]]] = r["live_price"]
    return rates
