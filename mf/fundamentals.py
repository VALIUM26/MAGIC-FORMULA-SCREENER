"""
Downloads the fundamentals the Magic Formula needs from Yahoo Finance (free, via yfinance).

For each ticker we store raw inputs only (EBIT, balance sheet items, share count).
Ratios are NOT stored: they are recomputed in mf/formula.py with live prices,
so the earnings yield always reflects the current share price.
"""

from __future__ import annotations

import random
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import yfinance as yf

# Greenblatt excludes these: their balance sheets don't fit the formula.
# We skip downloading statements for them to save time and API calls.
SKIP_SECTORS = {"Financial Services", "Utilities"}


def _row(df: pd.DataFrame, names: list[str], col) -> float:
    """Return the first available line item (by priority) for one period column."""
    for n in names:
        if n in df.index:
            v = df.at[n, col]
            if pd.notna(v):
                return float(v)
    return np.nan


def _ttm_ebit(t: yf.Ticker) -> tuple[float, str, str]:
    """
    EBIT for the trailing twelve months when 4 genuine quarters exist,
    otherwise the latest annual figure. Returns (value, basis, period_end).
    Operating Income is preferred: it is closest to Greenblatt's 'operating earnings'.
    """
    names = ["Operating Income", "EBIT", "Total Operating Income As Reported"]

    q = t.quarterly_income_stmt
    if q is not None and not q.empty:
        cols = sorted(q.columns, reverse=True)[:4]
        vals = [_row(q, names, c) for c in cols]
        # Real quarterly reporters have 4 quarter-ends spanning ~9 months.
        # Semi-annual reporters (common in Europe) fail this check.
        if len(cols) == 4 and all(pd.notna(vals)) and (cols[0] - cols[3]).days <= 300:
            return float(sum(vals)), "TTM", cols[0].strftime("%Y-%m-%d")

    a = t.income_stmt
    if a is not None and not a.empty:
        for c in sorted(a.columns, reverse=True):
            v = _row(a, names, c)
            if pd.notna(v):
                return v, "Annual", c.strftime("%Y-%m-%d")
    return np.nan, "", ""


def _annual_history(t: yf.Ticker) -> dict:
    """
    Last two annual EBIT figures. Used to spot one-off profits (licensing deals,
    asset sales): a company that lost money last year, or whose EBIT more than
    tripled, is probably not showing its normal earning power.
    """
    names = ["Operating Income", "EBIT", "Total Operating Income As Reported"]
    a = t.income_stmt
    vals = []
    if a is not None and not a.empty:
        for c in sorted(a.columns, reverse=True):
            v = _row(a, names, c)
            if pd.notna(v):
                vals.append(v)
    return {"ebit_annual_latest": vals[0] if vals else np.nan,
            "ebit_annual_prior": vals[1] if len(vals) > 1 else np.nan}


def _balance_sheet(t: yf.Ticker) -> dict:
    """Latest balance sheet items (quarterly if available, else annual)."""
    for bs in (t.quarterly_balance_sheet, t.balance_sheet):
        if bs is None or bs.empty:
            continue
        for c in sorted(bs.columns, reverse=True):
            ca = _row(bs, ["Current Assets"], c)
            ppe = _row(bs, ["Net PPE"], c)
            if pd.isna(ca) and pd.isna(ppe):
                continue  # empty column, try older one
            return {
                "bs_date": c.strftime("%Y-%m-%d"),
                "current_assets": ca,
                "current_liabilities": _row(bs, ["Current Liabilities"], c),
                "cash": _row(bs, ["Cash Cash Equivalents And Short Term Investments",
                                  "Cash And Cash Equivalents"], c),
                "current_debt": _row(bs, ["Current Debt And Capital Lease Obligation",
                                          "Current Debt"], c),
                "total_debt": _row(bs, ["Total Debt"], c),
                "minority_interest": _row(bs, ["Minority Interest"], c),
                "preferred_equity": _row(bs, ["Preferred Stock", "Preferred Stock Equity"], c),
                "net_ppe": ppe,
                # Property companies hold buildings here instead of in PP&E
                "investment_properties": _row(bs, ["Investment Properties"], c),
            }
    return {}


def fetch_one(ticker: str, retries: int = 4) -> dict:
    """Fetch one ticker with retries and exponential backoff (Yahoo rate limits)."""
    last_err = ""
    for attempt in range(retries):
        try:
            t = yf.Ticker(ticker)
            info = t.info or {}
            if not info.get("quoteType"):
                return {"ticker": ticker, "status": "not_found"}

            price = info.get("currentPrice") or info.get("regularMarketPrice")
            ccy = info.get("currency") or ""
            price_major = price / 100 if (price and ccy in ("GBp", "GBX")) else price
            mcap = info.get("marketCap")

            # Implied total shares = market cap / price. This captures all share
            # classes (e.g. GOOG + GOOGL) better than 'sharesOutstanding' alone.
            if mcap and price_major:
                shares = mcap / price_major
            else:
                shares = info.get("sharesOutstanding") or info.get("impliedSharesOutstanding")

            rec = {
                "ticker": ticker,
                "status": "ok",
                "name": info.get("longName") or info.get("shortName") or ticker,
                "sector": info.get("sector") or "",
                "industry": info.get("industry") or "",
                "exchange": info.get("exchange") or "",
                "quote_type": info.get("quoteType"),
                "trade_ccy": ccy,
                "fin_ccy": info.get("financialCurrency") or ccy,
                "shares": shares,
                "price_snapshot": price,
                "avg_volume": info.get("averageVolume"),
                "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }

            # Financials/utilities: keep the row (so we know it was checked) but skip statements
            if rec["sector"] in SKIP_SECTORS:
                rec["status"] = "excluded_sector"
                return rec

            ebit, basis, period = _ttm_ebit(t)
            rec.update({"ebit": ebit, "ebit_basis": basis, "ebit_period": period})
            rec.update(_annual_history(t))
            rec.update(_balance_sheet(t))
            if pd.isna(ebit):
                rec["status"] = "no_ebit"
            return rec

        except Exception as exc:
            last_err = str(exc)[:200]
            if "Too Many Requests" in last_err or "Rate" in type(exc).__name__:
                # Yahoo rate limit: back off hard (20s, 40s, 60s) so the IP cools down
                time.sleep(20 * (attempt + 1) + random.random() * 5)
            else:
                # Other errors: short backoff with jitter (2s, 4s, 8s)
                time.sleep(2 ** (attempt + 1) + random.random())
    return {"ticker": ticker, "status": f"error: {last_err}"}


def fetch_many(tickers: list[str], workers: int = 4, time_budget_s: float | None = None,
               progress=None) -> pd.DataFrame:
    """
    Fetch many tickers in parallel. Stops submitting new work once the time budget
    is used up (keeps GitHub Actions runs short). `progress(done, total)` is optional.
    """
    start, out = time.time(), []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {}
        for tk in tickers:
            futures[pool.submit(fetch_one, tk)] = tk
        for i, fut in enumerate(as_completed(futures), 1):
            out.append(fut.result())
            if progress:
                progress(i, len(futures))
            if time_budget_s and time.time() - start > time_budget_s:
                # Cancel queued work; already-running fetches finish normally
                for f in futures:
                    f.cancel()
                break
    return pd.DataFrame(out)
