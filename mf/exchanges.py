"""
Free universe sources straight from stock exchange websites (no API key needed).

  Nasdaq stock screener  -> every NASDAQ / NYSE / NYSE American listing, with
                            market cap, sector and country of incorporation.
  Euronext equities list -> every stock on Euronext Paris, Amsterdam, Brussels,
                            Lisbon, Dublin, Milan and Oslo, with ISIN and market.

These widen the universe beyond index members (the book screens ALL stocks above
a minimum size, not only index constituents). Both are pre-filtered here using
the exchange's own data, so we don't waste Yahoo calls on banks or micro caps.
"""

from __future__ import annotations

from io import StringIO

import pandas as pd
import requests

# Browser-like headers: both sites reject obvious scripts without them
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}

NASDAQ_URL = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=20000&download=true"
EURONEXT_URL = "https://live.euronext.com/en/pd_es/data/stocks/download?mics=dm_all_stock"

# Nasdaq's sector names for what Greenblatt excludes (financials, utilities)
NASDAQ_SKIP = {"Finance", "Utilities", ""}

# Regulated Euronext markets -> (Yahoo suffix, country).
# Growth / Access / EuroTLX / Global Equity Market are left out (tiny or foreign listings).
EURONEXT_MARKETS = {
    "Euronext Paris": (".PA", "France"),
    "Euronext Amsterdam": (".AS", "Netherlands"),
    "Euronext Brussels": (".BR", "Belgium"),
    "Euronext Lisbon": (".LS", "Portugal"),
    "Euronext Dublin": (".IR", "Ireland"),
    "Euronext Milan": (".MI", "Italy"),
    "Oslo Børs": (".OL", "Norway"),
}


def nasdaq_us_listed(min_mcap_usd: float = 1e9) -> pd.DataFrame:
    """
    All US-incorporated common stocks above `min_mcap_usd`, excluding financials,
    utilities and foreign companies (ADRs), as the book suggests.
    """
    r = requests.get(NASDAQ_URL, headers=HEADERS, timeout=60)
    r.raise_for_status()
    df = pd.DataFrame(r.json()["data"]["rows"])
    df["marketCap"] = pd.to_numeric(df["marketCap"], errors="coerce")

    name = df["name"].str.lower()
    keep = (
        (df["country"] == "United States")
        & ~df["sector"].fillna("").isin(NASDAQ_SKIP)
        & (df["marketCap"] >= min_mcap_usd)
        # Drop warrants, units, rights, preferreds and notes that sit in the list
        & ~name.str.contains(r"warrant|\bunits?\b|\bright|preferred|depositary|notes due")
        & ~df["symbol"].str.contains(r"\^|/", regex=True)
    )
    out = df[keep].copy()
    # Yahoo uses '-' for share classes: BRK/B or BRK.B -> BRK-B
    out["ticker"] = out["symbol"].str.strip().str.replace(r"[./]", "-", regex=True)
    out["index"] = "US listed (Nasdaq screener)"
    out["region"], out["country"] = "US", "United States"
    return out[["ticker", "index", "region", "country"]]


def euronext_listed() -> pd.DataFrame:
    """All stocks on Euronext's regulated markets, mapped to Yahoo tickers."""
    r = requests.get(EURONEXT_URL, headers=HEADERS, timeout=60)
    r.raise_for_status()
    # File is ';' separated with 3 banner lines after the header row
    df = pd.read_csv(StringIO(r.content.decode("utf-8-sig")), sep=";", skiprows=[1, 2, 3])
    # Dual listings look like 'Euronext Brussels, Paris': use the first (home) market
    df["home"] = df["Market"].astype(str).str.split(",").str[0].str.strip()
    df = df[df["home"].isin(EURONEXT_MARKETS)].drop_duplicates(subset=["ISIN"])

    rows = []
    for _, r_ in df.iterrows():
        sym = str(r_["Symbol"]).strip().upper().replace(".", "-").replace(" ", "-")
        if not sym or sym == "NAN":
            continue
        sfx, country = EURONEXT_MARKETS[r_["home"]]
        rows.append({"ticker": f"{sym}{sfx}", "index": "Euronext listed",
                     "region": "Europe", "country": country})
    return pd.DataFrame(rows)


def nasdaq_last_prices() -> pd.DataFrame:
    """
    Last sale price for every US-listed stock in ONE request (Nasdaq screener).
    Much faster than asking Yahoo for ~1,500 tickers. Prices are near real-time
    during US market hours and the closing price otherwise.
    """
    r = requests.get(NASDAQ_URL, headers=HEADERS, timeout=60)
    r.raise_for_status()
    df = pd.DataFrame(r.json()["data"]["rows"])
    df["live_price"] = pd.to_numeric(df["lastsale"].str.replace(r"[$,]", "", regex=True),
                                     errors="coerce")
    df["ticker"] = df["symbol"].str.strip().str.replace(r"[./]", "-", regex=True)
    df["price_time"] = pd.Timestamp.now(tz="UTC")
    df["price_source"] = "Nasdaq"
    return df.dropna(subset=["live_price"])[["ticker", "live_price", "price_time", "price_source"]]
