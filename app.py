"""
Magic Formula Screener - US & European stocks
Based on Joel Greenblatt, 'The Little Book That Beats the Market'.

Data (all free, no API keys):
  - Fundamentals: Yahoo Finance via yfinance, refreshed daily by refresh_fundamentals.py
  - Live prices + FX: Yahoo Finance (15-min delayed), re-pulled every 15 minutes
  - Fallback / cross-check prices: Google Finance quote pages
  - Universe: Wikipedia index lists + Nasdaq and Euronext exchange listings

Run locally:  streamlit run app.py
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

import altair as alt
import pandas as pd
import streamlit as st

from mf.exchanges import nasdaq_last_prices
from mf.formula import compute
from mf.google_finance import google_prices
from mf.prices import get_fx_to_usd, get_live_prices

HERE = os.path.dirname(os.path.abspath(__file__))
FUND_CSV = os.path.join(HERE, "data", "fundamentals.csv")
PRICE_TTL = 15 * 60          # seconds between live price pulls
GOOGLE_FALLBACK_MAX = 150    # cap on Google lookups per refresh (be polite)

st.set_page_config(page_title="Magic Formula Screener", page_icon="📈", layout="wide")


# ---------------------------------------------------------------- data loaders
@st.cache_data(show_spinner=False)
def load_fundamentals(mtime: float) -> pd.DataFrame:
    """Cached on file modification time, so a new daily file is picked up automatically."""
    return pd.read_csv(FUND_CSV)


@st.cache_data(ttl=PRICE_TTL, show_spinner=False)
def live_prices(us: tuple[str, ...], other: tuple[str, ...]) -> pd.DataFrame:
    """
    Live prices, cached for 15 minutes:
      US stocks -> Nasdaq exchange feed (one request for all of them)
      Europe    -> Yahoo Finance, batched
    Anything Nasdaq doesn't return falls back to Yahoo.
    """
    frames = []
    try:
        nq = nasdaq_last_prices()
        nq = nq[nq["ticker"].isin(us)]
        frames.append(nq)
        other = tuple(other) + tuple(t for t in us if t not in set(nq["ticker"]))
    except Exception:
        other = tuple(other) + tuple(us)   # Nasdaq down: Yahoo does everything
    if other:
        yh = get_live_prices(list(other))
        yh["price_source"] = "Yahoo"
        frames.append(yh)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
        columns=["ticker", "live_price", "price_time", "price_source"])


@st.cache_data(ttl=PRICE_TTL, show_spinner=False)
def fx_rates(ccys: tuple[str, ...]) -> dict[str, float]:
    return get_fx_to_usd(set(ccys))


@st.cache_data(ttl=PRICE_TTL, show_spinner=False)
def google_lookup(pairs: tuple[tuple[str, str], ...]) -> dict[str, tuple[float, str]]:
    return google_prices(list(pairs))


# ---------------------------------------------------------------- first-run build
if not os.path.exists(FUND_CSV):
    st.title("📈 Magic Formula Screener")
    st.warning("No fundamentals file yet. On GitHub the daily workflow creates it. "
               "You can also build it here (takes 10-25 minutes for the full universe).")
    quick = st.checkbox("Quick build: S&P 500 + EURO STOXX 50 only (~3 minutes)", value=True)
    if st.button("Build data now"):
        from mf.fundamentals import fetch_many
        from mf.universe import build_universe

        log = st.empty()
        uni = build_universe(["S&P 500", "EURO STOXX 50"] if quick else None,
                             exchange_sources=not quick, log=lambda m: log.write(m))
        bar = st.progress(0.0, text="Downloading fundamentals...")
        fund = fetch_many(uni["ticker"].tolist(),
                          progress=lambda d, t: bar.progress(d / t, text=f"{d}/{t} tickers"))
        os.makedirs(os.path.dirname(FUND_CSV), exist_ok=True)
        uni.merge(fund, on="ticker").to_csv(FUND_CSV, index=False)
        st.success("Done. Reloading...")
        st.rerun()
    st.stop()

fund = load_fundamentals(os.path.getmtime(FUND_CSV))

# ---------------------------------------------------------------- sidebar controls
st.sidebar.header("Screen settings")

regions = st.sidebar.multiselect("Region", ["US", "Europe"], default=["US", "Europe"])
all_sources = sorted({s for v in fund["index"].dropna() for s in v.split(" | ")})
sources = st.sidebar.multiselect("Universe sources (indices / exchanges)", all_sources,
                                 default=all_sources)
countries = sorted(fund.loc[fund["region"].isin(regions), "country"].dropna().unique())
pick_countries = st.sidebar.multiselect("Countries", countries, default=countries)

min_cap = st.sidebar.number_input("Minimum market cap (USD millions)", 0, 500_000, 50, step=50,
                                  help="The book uses $50m as the floor; many readers use $1bn+ "
                                       "for liquidity.")
sectors = sorted(s for s in fund["sector"].dropna().unique()
                 if s not in ("Financial Services", "Utilities"))
extra_excl = st.sidebar.multiselect(
    "Also exclude sectors", sectors, default=[x for x in ["Real Estate"] if x in sectors],
    help="Financials and utilities are always excluded, as in the book. "
         "Real Estate is excluded by default: property firms' EBIT often includes "
         "revaluation gains. Some investors also drop Energy (cyclical EBIT).")
one_offs = st.sidebar.toggle(
    "Exclude likely one-off profits", value=True,
    help="Drops companies whose EBIT was a loss a year earlier or has more than tripled "
         "(e.g. a biotech with a one-time licensing payment). Not in the book; a guard "
         "against free-data artefacts.")
top_n = st.sidebar.slider("Number of picks", 10, 100, 30, step=5,
                          help="The book: buy 20-30 stocks, 2-3 at a time, hold each ~1 year.")

st.sidebar.header("Data")
use_live = st.sidebar.toggle("Live prices (Nasdaq for US, Yahoo for Europe)", value=True)
use_google = st.sidebar.toggle("Google Finance fallback + cross-check", value=True)
if st.sidebar.button("🔄 Refresh prices now"):
    live_prices.clear(); fx_rates.clear(); google_lookup.clear()

# ---------------------------------------------------------------- filter universe
f = fund[fund["region"].isin(regions) & fund["country"].isin(pick_countries)]
f = f[f["index"].fillna("").apply(lambda v: any(s in v.split(" | ") for s in sources))]

# Only fetch live prices for stocks that could actually qualify
candidates = f[f["status"] == "ok"]
live = None
with st.spinner("Pulling live prices and FX rates..."):
    if use_live and len(candidates):
        is_us = candidates["region"] == "US"
        live = live_prices(tuple(sorted(candidates.loc[is_us, "ticker"])),
                           tuple(sorted(candidates.loc[~is_us, "ticker"])))
        # Google Finance fills gaps where Yahoo returned nothing
        missing = candidates[~candidates["ticker"].isin(live["ticker"])]
        if use_google and len(missing):
            pairs = tuple(zip(missing["ticker"], missing["exchange"].fillna("")))[:GOOGLE_FALLBACK_MAX]
            g = google_lookup(pairs)
            if g:
                gdf = pd.DataFrame([{"ticker": t, "live_price": p, "price_source": "Google",
                                     "price_time": pd.Timestamp.now(tz="UTC")}
                                    for t, (p, _) in g.items()])
                live = pd.concat([live, gdf], ignore_index=True)
    fx = fx_rates(tuple(sorted(set(f["trade_ccy"].dropna()) | set(f["fin_ccy"].dropna()))))

ranked, rejected = compute(f, live, fx, min_mcap_usd=min_cap * 1e6,
                           exclude_sectors=set(extra_excl), exclude_one_offs=one_offs)
ranked["price_source"] = ranked.get("price_source", pd.Series(index=ranked.index)).fillna("Snapshot")
picks = ranked.head(top_n).copy()

# Cross-check the final picks against Google Finance (independent second source)
if use_google and len(picks):
    g = google_lookup(tuple(zip(picks["ticker"], picks["exchange"].fillna(""))))
    picks["google_price"] = picks["ticker"].map(lambda t: g.get(t, (None,))[0])
    picks["price_gap"] = (picks["price"] / picks["google_price"] - 1).abs()
    bad = picks["price_gap"] > 0.03
    picks.loc[bad, "checks"] = (picks.loc[bad, "checks"] + "; Yahoo vs Google price gap >3%") \
        .str.strip("; ")

# ---------------------------------------------------------------- header
st.title("📈 Magic Formula Screener")
st.caption("Greenblatt's *Little Book That Beats the Market*: rank stocks on earnings yield "
           "(cheap) and return on capital (good), buy the best combined scores.")

pt = (pd.to_datetime(live["price_time"], utc=True, errors="coerce").max()
      if live is not None and len(live) else None)
fetched = pd.to_datetime(fund["fetched_at"], utc=True, errors="coerce").max()
c1, c2, c3, c4 = st.columns(4)
c1.metric("Stocks in universe", f"{len(f):,}")
c2.metric("Eligible after filters", f"{len(ranked):,}")
c3.metric("Latest price (UTC)", pt.strftime("%d %b %H:%M") if pt is not None and pd.notna(pt)
          else "Snapshot")
c4.metric("Fundamentals updated", fetched.strftime("%d %b %Y") if pd.notna(fetched) else "-")

# ---------------------------------------------------------------- picks table
st.subheader(f"Top {top_n} Magic Formula picks")
show = picks.assign(mcap_bn=picks["mcap_usd"] / 1e9)
cols = ["rank", "ticker", "name", "country", "sector", "mcap_bn", "earnings_yield", "roc",
        "ey_rank", "roc_rank", "combined", "price", "trade_ccy", "price_source"]
if "google_price" in show:
    cols += ["google_price"]
cols += ["ebit_basis", "checks"]
st.dataframe(
    show[cols], hide_index=True, width="stretch", height=min(38 * (top_n + 1), 900),
    column_config={
        "rank": st.column_config.NumberColumn("#", width="small"),
        "mcap_bn": st.column_config.NumberColumn("Mkt cap ($bn)", format="%.1f"),
        "earnings_yield": st.column_config.NumberColumn("Earnings yield", format="percent"),
        "roc": st.column_config.NumberColumn("Return on capital", format="percent"),
        "ey_rank": st.column_config.NumberColumn("EY rank", format="%d"),
        "roc_rank": st.column_config.NumberColumn("ROC rank", format="%d"),
        "combined": st.column_config.NumberColumn("Score", format="%d",
                                                  help="EY rank + ROC rank. Lower is better."),
        "price": st.column_config.NumberColumn("Price", format="%.2f"),
        "trade_ccy": "Ccy",
        "price_source": "Source",
        "google_price": st.column_config.NumberColumn("Google price", format="%.2f"),
        "ebit_basis": "EBIT",
        "checks": st.column_config.TextColumn("Check before buying", width="large"),
    },
)

d1, d2 = st.columns(2)
d1.download_button("⬇️ Download picks (CSV)", picks.to_csv(index=False), "magic_formula_picks.csv")
d2.download_button("⬇️ Download full ranking (CSV)", ranked.to_csv(index=False),
                   "magic_formula_full_ranking.csv")

# ---------------------------------------------------------------- chart
st.subheader("Cheap vs good: where the picks sit")
plot = ranked.copy()
plot["group"] = ["Top picks" if r <= top_n else "Rest of universe" for r in plot["rank"]]
# Clip extreme ratios so a handful of outliers don't squash the chart
plot["EY"] = plot["earnings_yield"].clip(plot["earnings_yield"].quantile(.02),
                                         plot["earnings_yield"].quantile(.98))
plot["ROC"] = plot["roc"].clip(plot["roc"].quantile(.02), plot["roc"].quantile(.98))
chart = (
    alt.Chart(plot)
    .mark_circle(size=70, stroke="white", strokeWidth=1)   # >=8px markers, surface ring
    .encode(
        x=alt.X("EY:Q", title="Earnings yield (EBIT / EV)",
                axis=alt.Axis(format="%", grid=False, tickCount=8)),
        y=alt.Y("ROC:Q", title="Return on capital",
                axis=alt.Axis(format="%", gridOpacity=0.3, tickCount=6)),
        color=alt.Color("group:N", title=None,
                        scale=alt.Scale(domain=["Top picks", "Rest of universe"],
                                        range=["#257de0", "#c4c4c4"]),
                        legend=alt.Legend(orient="top")),
        order=alt.Order("group:N", sort="ascending"),       # picks drawn on top
        tooltip=[alt.Tooltip("ticker:N"), alt.Tooltip("name:N"), alt.Tooltip("rank:Q", title="Rank"),
                 alt.Tooltip("earnings_yield:Q", title="Earnings yield", format=".1%"),
                 alt.Tooltip("roc:Q", title="Return on capital", format=".1%")],
    )
    .properties(height=420)
    .interactive()
)
st.altair_chart(chart, width="stretch")
st.caption("Each dot is one eligible stock; top right is cheap and good. Extreme values are "
           "capped at the 2nd/98th percentile so the chart stays readable. Hover for details.")

# ---------------------------------------------------------------- drill-down
with st.expander("🔍 How a stock's numbers were calculated"):
    pick = st.selectbox("Stock", ranked["ticker"] + " - " + ranked["name"])
    if pick:
        r = ranked[ranked["ticker"] == pick.split(" - ")[0]].iloc[0]
        fc = r["fin_ccy"]
        m = lambda v: f"{v / 1e6:,.0f}m {fc}" if pd.notna(v) else "n/a"
        st.markdown(f"""
| Item | Value |
|---|---|
| Price ({r['price_source']}) | {r['price']:,.2f} {r['trade_ccy']} |
| Market cap (in reporting ccy) | {m(r['mcap_fin'])} |
| + Total debt | {m(r['total_debt'])} |
| + Minority interest | {m(r['minority_interest'])} |
| − Cash & short-term investments | {m(r['cash'])} |
| **= Enterprise value** | **{m(r['ev'])}** |
| EBIT ({r['ebit_basis']}, period to {r['ebit_period']}) | {m(r['ebit'])} |
| **Earnings yield = EBIT / EV** | **{r['earnings_yield']:.1%}** |
| Net working capital (ex cash & ST debt, floored at 0) | {m(r['nwc'])} |
| + Net PP&E | {m(r['net_ppe'])} |
| **= Capital employed** | **{m(r['capital'])}** |
| **Return on capital = EBIT / capital** | **{r['roc']:.1%}** |
| Balance sheet date | {r['bs_date']} |
""")

with st.expander("🚫 Why stocks were excluded"):
    st.dataframe(rejected["reject_reason"].value_counts().rename("stocks"), width="stretch")

with st.expander("📖 How to use this (the book's method)"):
    st.markdown("""
1. Screen with a minimum market cap you are comfortable trading.
2. Buy 5-7 of the top-ranked stocks now, then 5-7 more every 2-3 months until you
   hold 20-30 positions.
3. Sell each position after about one year (in taxable US accounts: losers just
   before 12 months, winners just after).
4. Repeat, every year, for at least 3-5 years. The strategy can underperform for years at a time.
5. Before buying, read the **Check before buying** column: annual-only EBIT, old
   balance sheets, one-off gains and odd share classes are where free data is weakest.
""")

st.caption(f"Data: Yahoo Finance, Google Finance, Nasdaq, Euronext, Wikipedia. Free sources, "
           f"delayed and unaudited. Not investment advice. Page built "
           f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC.")
