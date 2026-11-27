"""
Google Finance as a second, independent free price source.

Google has no public API, so we read the quote page (google.com/finance/quote/SYM:EXCH)
and pull the price out of the data embedded in it. Used for two things:
  1. Fallback price when Yahoo returns nothing for a ticker.
  2. Cross-check of your final picks: a large gap between Yahoo and Google
     flags a bad quote, a wrong share class or a stale price.

Page parsing can break if Google changes its layout; every call fails safely to None.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/124 Safari/537.36"}

# Yahoo suffix -> Google exchange code
SUFFIX_TO_GOOGLE = {
    ".L": "LON", ".DE": "ETR", ".PA": "EPA", ".AS": "AMS", ".MC": "BME", ".MI": "BIT",
    ".SW": "SWX", ".ST": "STO", ".CO": "CPH", ".HE": "HEL", ".BR": "EBR", ".LS": "ELI",
    ".IR": "ISE", ".VI": "VIE",
}
# Yahoo US exchange codes -> Google exchange code
US_EXCH_TO_GOOGLE = {
    "NMS": "NASDAQ", "NGM": "NASDAQ", "NCM": "NASDAQ", "NYQ": "NYSE",
    "ASE": "NYSEAMERICAN", "PCX": "NYSEARCA", "BTS": "BATS",
}


def google_symbol(yahoo_ticker: str, yahoo_exchange: str = "") -> str | None:
    """Translate a Yahoo ticker to Google format, e.g. 'BT-A.L' -> 'BT.A:LON'."""
    if "." in yahoo_ticker:
        base, sfx = yahoo_ticker.rsplit(".", 1)
        code = SUFFIX_TO_GOOGLE.get("." + sfx)
        if not code:
            return None
        # London uses '.' for share classes; Nordic exchanges keep '-'
        if code == "LON":
            base = base.replace("-", ".")
        return f"{base}:{code}"
    code = US_EXCH_TO_GOOGLE.get(yahoo_exchange)
    return f"{yahoo_ticker.replace('-', '.')}:{code}" if code else None


def google_price(gsym: str) -> tuple[float, str] | None:
    """Return (price, currency) from Google Finance, or None if unavailable."""
    try:
        sym, exch = gsym.split(":")
        html = requests.get(f"https://www.google.com/finance/quote/{gsym}",
                            headers=HEADERS, timeout=15).text
        # Embedded record looks like: ["SHEL","LON"],"Shell PLC",0,"GBX",[3582.5, ...
        m = re.search(r'\["%s","%s"\],"[^"]*",\d+,"([A-Za-z]{3})",\[([-0-9.eE+]+),'
                      % (re.escape(sym), re.escape(exch)), html)
        if not m:
            return None
        ccy = "GBp" if m.group(1) == "GBX" else m.group(1)   # match Yahoo's pence code
        return float(m.group(2)), ccy
    except Exception:
        return None


def google_prices(pairs: list[tuple[str, str]], workers: int = 8) -> dict[str, tuple[float, str]]:
    """
    Fetch many prices. `pairs` = [(yahoo_ticker, yahoo_exchange), ...].
    Returns {yahoo_ticker: (price, currency)} for the ones that worked.
    """
    jobs = {tk: google_symbol(tk, ex) for tk, ex in pairs}
    jobs = {tk: g for tk, g in jobs.items() if g}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = dict(zip(jobs, pool.map(google_price, jobs.values())))
    return {tk: v for tk, v in results.items() if v}
