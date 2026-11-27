"""
The Magic Formula itself (Greenblatt, 'The Little Book That Beats the Market').

  Earnings yield    = EBIT / Enterprise Value          -> is it cheap?
  Return on capital = EBIT / (Net Working Capital + Net Fixed Assets) -> is it good?

Rank every company on each ratio (1 = best), add the two ranks,
and buy the companies with the lowest combined score.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .prices import MINOR_UNITS, to_major


def _major_ccy(c: str) -> str:
    return MINOR_UNITS.get(c, (c, 1))[0]


def compute(fund: pd.DataFrame, live: pd.DataFrame | None, fx_usd: dict[str, float],
            min_mcap_usd: float = 50e6, exclude_sectors: set[str] | None = None,
            dedupe_share_classes: bool = True, exclude_one_offs: bool = True) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Returns (ranked, rejected):
      ranked   - eligible stocks with ratios and ranks, best first
      rejected - stocks that failed a filter, with the reason (for transparency)
    """
    df = fund.copy()
    exclude_sectors = exclude_sectors or set()

    # ---- 1. Price: live if we have it, else the snapshot from the fundamentals run
    if live is not None and len(live):
        df = df.merge(live, on="ticker", how="left")
    else:
        df["live_price"], df["price_time"] = np.nan, pd.NaT
    df["price"] = df["live_price"].fillna(df["price_snapshot"])
    df["price_is_live"] = df["live_price"].notna()

    # ---- 2. Currency handling: pence -> pounds, then FX into the reporting currency
    conv = [to_major(p, c) if pd.notna(p) else (np.nan, _major_ccy(c))
            for p, c in zip(df["price"], df["trade_ccy"].fillna(""))]
    df["price_major"] = [p for p, _ in conv]
    df["trade_major"] = [c for _, c in conv]
    df["fin_major"] = df["fin_ccy"].fillna("").map(_major_ccy)

    usd_t = df["trade_major"].map(fx_usd)        # 1 unit of trading ccy in USD
    usd_f = df["fin_major"].map(fx_usd)          # 1 unit of reporting ccy in USD
    mcap_trade = df["shares"] * df["price_major"]
    df["mcap_usd"] = mcap_trade * usd_t
    df["mcap_fin"] = mcap_trade * usd_t / usd_f  # market cap in reporting currency

    # Missing balance sheet lines are treated as zero (e.g. no preferred stock)
    z = lambda c: df[c].fillna(0.0) if c in df else pd.Series(0.0, index=df.index)

    # ---- 3. Enterprise value = market cap + debt + minorities + preferred - cash
    df["ev"] = df["mcap_fin"] + z("total_debt") + z("minority_interest") \
        + z("preferred_equity") - z("cash")

    # ---- 4. Tangible capital employed = NWC + net fixed assets
    # NWC excludes cash and short-term debt (they belong to financing, not operations).
    # Negative NWC is floored at 0, as is common practice for this formula.
    nwc = (z("current_assets") - z("cash")) - (z("current_liabilities") - z("current_debt"))
    df["nwc"] = nwc.clip(lower=0)
    # Net fixed assets = PP&E + investment property (buildings held by property firms)
    df["capital"] = df["nwc"] + z("net_ppe") + z("investment_properties")

    # ---- 5. The two ratios
    df["earnings_yield"] = df["ebit"] / df["ev"]
    df["roc"] = df["ebit"] / df["capital"]

    # ---- 6. Eligibility filters, recording why each stock was dropped
    reason = pd.Series("", index=df.index, dtype=object)

    def flag(mask, why):
        reason[mask & (reason == "")] = why

    flag(df["status"] == "excluded_sector", "Financial / utility (excluded by the book)")
    flag(df["status"] != "ok", "Missing data")
    flag(df["sector"].fillna("") == "", "No sector (fund / trust / unknown)")
    flag(df["sector"].isin(exclude_sectors), "Sector excluded by you")
    flag(df["quote_type"] != "EQUITY", "Not a common stock")
    flag(df["mcap_usd"].isna() | usd_t.isna() | usd_f.isna(), "No price or FX rate")
    flag(df["mcap_usd"] < min_mcap_usd, "Below minimum market cap")
    flag(df["ebit"].isna(), "No EBIT")
    flag(df["ev"] <= 0, "Enterprise value <= 0")
    flag(df["capital"] <= 0, "Capital employed <= 0")

    # One-off guard (not in the book, but protects against bad free data):
    # EBIT that was negative a year earlier, or more than tripled, is likely a one-off.
    if exclude_one_offs and "ebit_annual_prior" in df:
        prior = df["ebit_annual_prior"]
        jump = prior.notna() & ((prior <= 0) | (df["ebit"] > 3 * prior))
        flag(jump, "Likely one-off EBIT (loss or <1/3 of EBIT a year earlier)")
    df["reject_reason"] = reason

    ok = df[reason == ""].copy()
    rejected = df[reason != ""].copy()

    # ---- 7. One line per company (GOOG/GOOGL, MAERSK-A/MAERSK-B): keep most traded class
    if dedupe_share_classes and len(ok):
        ok = (ok.sort_values("avg_volume", ascending=False)
                .drop_duplicates(subset=["name"], keep="first"))

    # ---- 8. Rank: 1 = best on each ratio, sum ranks, lowest total wins
    ok["ey_rank"] = ok["earnings_yield"].rank(ascending=False, method="min")
    ok["roc_rank"] = ok["roc"].rank(ascending=False, method="min")
    ok["combined"] = ok["ey_rank"] + ok["roc_rank"]
    # Ties broken by earnings yield (cheaper first)
    ok = ok.sort_values(["combined", "ey_rank"]).reset_index(drop=True)
    ok.insert(0, "rank", np.arange(1, len(ok) + 1))

    # ---- 9. Data quality flags to help you double-check before buying
    warn = []
    for _, r in ok.iterrows():
        w = []
        if r.get("ebit_basis") == "Annual":
            w.append("EBIT is last annual, not TTM")
        try:
            age = (pd.Timestamp.now() - pd.Timestamp(r["bs_date"])).days
            if age > 270:
                w.append(f"Balance sheet {age}d old")
        except Exception:
            w.append("No balance sheet date")
        if r["earnings_yield"] > 0.4:
            w.append("EY > 40%: check EBIT for one-off gains")
        if r["roc"] > 5:
            w.append("ROC > 500%: tiny asset base, verify")
        if not r["price_is_live"]:
            w.append("Snapshot price")
        warn.append("; ".join(w))
    ok["checks"] = warn
    return ok, rejected
