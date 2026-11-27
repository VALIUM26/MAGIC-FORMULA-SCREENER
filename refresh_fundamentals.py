"""
Refresh the fundamentals database: data/universe.csv and data/fundamentals.csv.

Run locally:        python refresh_fundamentals.py
Run on a schedule:  .github/workflows/refresh.yml does this daily for free.

It is incremental: only tickers that are new or older than --max-age-days are
re-downloaded, so daily runs are short and gentle on Yahoo's free endpoint.
"""

from __future__ import annotations

import argparse
import os

import pandas as pd

from mf.fundamentals import fetch_many
from mf.universe import build_universe

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
UNIVERSE_CSV = os.path.join(DATA, "universe.csv")
FUND_CSV = os.path.join(DATA, "fundamentals.csv")
CUSTOM_CSV = os.path.join(DATA, "custom_tickers.csv")


def _read(path: str) -> pd.DataFrame | None:
    return pd.read_csv(path) if os.path.exists(path) else None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--max-age-days", type=float, default=7,
                    help="re-download a ticker if its data is older than this")
    ap.add_argument("--time-budget-min", type=float, default=45,
                    help="stop after this many minutes (rest is done next run)")
    ap.add_argument("--workers", type=int, default=4, help="parallel downloads")
    ap.add_argument("--no-exchange-lists", action="store_true",
                    help="index members only (skip Nasdaq / Euronext full listings)")
    ap.add_argument("--us-listed-min-cap", type=float, default=1e9,
                    help="min market cap (USD) for the extra Nasdaq-screener US stocks")
    ap.add_argument("--limit", type=int, default=0, help="only N tickers (testing)")
    args = ap.parse_args()
    os.makedirs(DATA, exist_ok=True)

    # 1. Universe: scrape index members; fall back to previous file per index
    universe = build_universe(previous=_read(UNIVERSE_CSV), custom=_read(CUSTOM_CSV),
                              exchange_sources=not args.no_exchange_lists,
                              us_listed_min_mcap=args.us_listed_min_cap)
    universe.to_csv(UNIVERSE_CSV, index=False)
    print(f"[refresh] universe: {len(universe)} tickers")

    # 2. Decide which tickers need downloading (new, stale, or previously errored)
    old = _read(FUND_CSV)
    todo = universe["ticker"].tolist()
    if old is not None and len(old):
        age = (pd.Timestamp.now(tz="UTC") - pd.to_datetime(old["fetched_at"], utc=True,
                                                            errors="coerce")).dt.days
        fresh = set(old.loc[(age <= args.max_age_days)
                            & ~old["status"].astype(str).str.startswith("error"), "ticker"])
        # Oldest first, so every run makes progress on the stalest data
        stale_order = old.assign(age=age).sort_values("age", ascending=False)["ticker"]
        rank = {t: i for i, t in enumerate(stale_order)}
        todo = sorted([t for t in todo if t not in fresh], key=lambda t: rank.get(t, -1))
    if args.limit:
        todo = todo[:args.limit]
    print(f"[refresh] downloading {len(todo)} tickers")

    def progress(done, total):
        if done % 50 == 0 or done == total:
            print(f"[refresh] {done}/{total}")

    new = fetch_many(todo, workers=args.workers,
                     time_budget_s=args.time_budget_min * 60, progress=progress)

    # 3. Merge: new rows replace old ones; keep old good data if the new fetch errored
    if old is not None and len(old) and len(new):
        failed = new["status"].astype(str).str.startswith("error")
        keep_old = old[old["ticker"].isin(new.loc[failed, "ticker"])]
        new = new[~failed | ~new["ticker"].isin(keep_old["ticker"])]
        merged = pd.concat([old[~old["ticker"].isin(new["ticker"])], new], ignore_index=True)
    else:
        merged = new if len(new) else old

    # Attach index/region/country and drop tickers no longer in any index
    merged = merged.drop(columns=[c for c in ("index", "region", "country") if c in merged])
    merged = universe.merge(merged, on="ticker", how="inner")
    merged.to_csv(FUND_CSV, index=False)
    print(f"[refresh] saved {len(merged)} rows -> {FUND_CSV}")
    print(merged["status"].astype(str).str.slice(0, 20).value_counts().to_string())


if __name__ == "__main__":
    main()
