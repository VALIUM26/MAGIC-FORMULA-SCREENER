"""
Builds the stock universe (US + Europe) from free Wikipedia index constituent tables
and converts each ticker into the format Yahoo Finance expects.

Why Wikipedia: it is free, needs no API key, and keeps index member lists current.
If a page changes layout and parsing fails, that index is skipped with a warning
and the previous universe file (if any) is reused for that index.
"""

from __future__ import annotations

import re
from io import StringIO

import pandas as pd
import requests

# Wikipedia rejects requests without a User-Agent header
HEADERS = {"User-Agent": "Mozilla/5.0 (magic-formula-screener; educational use)"}
WIKI = "https://en.wikipedia.org/wiki/"

# Index name -> (Wikipedia page, region, country, Yahoo suffix for bare tickers)
# Suffix is only added when the scraped ticker has no exchange suffix yet.
INDICES: dict[str, tuple[str, str, str, str]] = {
    # United States (S&P 1500 = large + mid + small caps)
    "S&P 500": ("List_of_S%26P_500_companies", "US", "United States", ""),
    "S&P 400": ("List_of_S%26P_400_companies", "US", "United States", ""),
    "S&P 600": ("List_of_S%26P_600_companies", "US", "United States", ""),
    # Europe
    "FTSE 100": ("FTSE_100_Index", "Europe", "United Kingdom", ".L"),
    "FTSE 250": ("FTSE_250_Index", "Europe", "United Kingdom", ".L"),
    "DAX": ("DAX", "Europe", "Germany", ".DE"),
    "MDAX": ("MDAX", "Europe", "Germany", ".DE"),
    "CAC 40": ("CAC_40", "Europe", "France", ".PA"),
    "AEX": ("AEX_index", "Europe", "Netherlands", ".AS"),
    "AMX": ("AMX_index", "Europe", "Netherlands", ".AS"),
    "IBEX 35": ("IBEX_35", "Europe", "Spain", ".MC"),
    "FTSE MIB": ("FTSE_MIB", "Europe", "Italy", ".MI"),
    "SMI": ("Swiss_Market_Index", "Europe", "Switzerland", ".SW"),
    "OMX Stockholm 30": ("OMX_Stockholm_30", "Europe", "Sweden", ".ST"),
    "OMX Copenhagen 25": ("OMX_Copenhagen_25", "Europe", "Denmark", ".CO"),
    "OMX Helsinki 25": ("OMX_Helsinki_25", "Europe", "Finland", ".HE"),
    "OBX": ("OBX_Index", "Europe", "Norway", ".OL"),
    "BEL 20": ("BEL_20", "Europe", "Belgium", ".BR"),
    "PSI": ("PSI-20", "Europe", "Portugal", ".LS"),
    "EURO STOXX 50": ("EURO_STOXX_50", "Europe", "Eurozone", ""),
}

# Yahoo exchange suffixes we recognise as "already formatted"
KNOWN_SUFFIXES = {
    ".L", ".DE", ".F", ".PA", ".AS", ".MC", ".MI", ".SW", ".ST", ".CO",
    ".HE", ".OL", ".BR", ".LS", ".IR", ".VI", ".WA", ".LU",
}

# Country inferred from the Yahoo suffix (used for EURO STOXX 50 / DAX cross-listings)
SUFFIX_COUNTRY = {
    ".L": "United Kingdom", ".DE": "Germany", ".F": "Germany", ".PA": "France",
    ".AS": "Netherlands", ".MC": "Spain", ".MI": "Italy", ".SW": "Switzerland",
    ".ST": "Sweden", ".CO": "Denmark", ".HE": "Finland", ".OL": "Norway",
    ".BR": "Belgium", ".LS": "Portugal", ".IR": "Ireland", ".VI": "Austria",
    ".WA": "Poland", ".LU": "Luxembourg",
}

# Known Wikipedia ticker quirks -> correct Yahoo symbol (add more if you find them)
# Example: OVERRIDES = {"OLD.L": "NEW.L"}
OVERRIDES: dict[str, str] = {}

TICKER_COL = re.compile(r"ticker|symbol|epic", re.I)


def _find_ticker_table(html: str) -> pd.Series | None:
    """Return the ticker column of the first constituent-like table on the page."""
    for table in pd.read_html(StringIO(html)):
        # Skip "changes" tables with MultiIndex headers (Added/Removed)
        if isinstance(table.columns, pd.MultiIndex) or len(table) < 15:
            continue
        for col in table.columns:
            if TICKER_COL.search(str(col)):
                return table[col].astype(str)
    return None


def _to_yahoo(raw: str, suffix: str, region: str) -> str | None:
    """Normalise a scraped ticker into Yahoo format, e.g. 'BT.A' -> 'BT-A.L'."""
    if not isinstance(raw, str):      # pandas 3 keeps NaN as NaN after astype(str)
        return None
    t = raw.replace("\xa0", " ").strip()
    if ":" in t:                      # 'OSE: EQNR' or 'Euronext Brussels: ABI'
        t = t.split(":")[-1].strip()
    t = re.sub(r"\[.*?\]", "", t).strip()   # drop footnote markers like [1]
    if not t or t.lower() in {"nan", "no longer listed"}:
        return None

    # Already has a Yahoo exchange suffix (e.g. 'ADS.DE', 'ASSA-B.ST')
    for sfx in KNOWN_SUFFIXES:
        if t.upper().endswith(sfx):
            return OVERRIDES.get(t.upper(), t.upper())

    if region == "US":
        # Yahoo uses '-' for share classes: BRK.B -> BRK-B
        return t.upper().replace(".", "-")

    # European bare ticker: trailing dots off, classes with '-', then add suffix
    t = t.rstrip(".").replace(".", "-").replace(" ", "-").upper()
    yt = f"{t}{suffix}" if suffix else None
    return OVERRIDES.get(yt, yt) if yt else None


def fetch_index(name: str) -> pd.DataFrame:
    """Scrape one index and return columns: ticker, index, region, country."""
    page, region, country, suffix = INDICES[name]
    html = requests.get(WIKI + page, headers=HEADERS, timeout=30).text
    col = _find_ticker_table(html)
    if col is None:
        raise ValueError(f"No ticker table found for {name}")

    rows = []
    for raw in col:
        yt = _to_yahoo(raw, suffix, region)
        if not yt:
            continue
        # Use the listing exchange to set the country where possible
        sfx = "." + yt.split(".")[-1] if "." in yt else ""
        rows.append({
            "ticker": yt,
            "index": name,
            "region": region,
            "country": SUFFIX_COUNTRY.get(sfx, country),
        })
    return pd.DataFrame(rows)


def build_universe(indices: list[str] | None = None,
                   previous: pd.DataFrame | None = None,
                   custom: pd.DataFrame | None = None,
                   exchange_sources: bool = True,
                   us_listed_min_mcap: float = 1e9,
                   log=print) -> pd.DataFrame:
    """
    Scrape all requested indices and merge them into one table.
    A ticker in several indices keeps all index names joined by ' | '.
    If scraping an index fails, rows from the previous universe are reused.
    `custom` lets you add any Yahoo tickers (columns: ticker, region, country).
    `exchange_sources` adds full listings from the Nasdaq and Euronext websites
    (see mf/exchanges.py), so the screen is not limited to index members.
    """
    indices = indices or list(INDICES)
    frames = []
    for name in indices:
        try:
            df = fetch_index(name)
            log(f"[universe] {name}: {len(df)} tickers")
            frames.append(df)
        except Exception as exc:  # network or layout change
            log(f"[universe] WARNING {name} failed ({exc}); reusing previous list")
            if previous is not None and "index" in previous:
                old = previous[previous["index"].str.contains(re.escape(name), na=False)].copy()
                old["index"] = name
                frames.append(old[["ticker", "index", "region", "country"]])

    if exchange_sources:
        from .exchanges import euronext_listed, nasdaq_us_listed
        for label, fn in [("US listed (Nasdaq screener)", lambda: nasdaq_us_listed(us_listed_min_mcap)),
                          ("Euronext listed", euronext_listed)]:
            try:
                df = fn()
                log(f"[universe] {label}: {len(df)} tickers")
                frames.append(df)
            except Exception as exc:
                log(f"[universe] WARNING {label} failed ({exc}); reusing previous list")
                if previous is not None and "index" in previous:
                    old = previous[previous["index"].str.contains(re.escape(label), na=False)].copy()
                    old["index"] = label
                    frames.append(old[["ticker", "index", "region", "country"]])

    if custom is not None and len(custom):
        frames.append(custom.assign(index="Custom"))   # user-added tickers
    allrows = pd.concat(frames, ignore_index=True)
    merged = (allrows.groupby("ticker", as_index=False)
              .agg({"index": lambda s: " | ".join(sorted(set(s))),
                    "region": "first", "country": "first"}))
    return merged.sort_values("ticker").reset_index(drop=True)
