# Magic Formula Screener (US + Europe)

A stock screener based on Joel Greenblatt's *The Little Book That Beats the Market*.
It ranks about 3,500 US and European stocks on the two ratios from the book and updates
with live market data. It runs entirely on free services.

## The formula

| Ratio | Formula | Question it answers |
|---|---|---|
| Earnings yield | EBIT / Enterprise value | Is it cheap? |
| Return on capital | EBIT / (Net working capital + Net fixed assets) | Is it a good business? |

Each stock gets a rank on both ratios (1 = best). The two ranks are added together,
and the lowest combined score ranks first. Financials and utilities are always excluded, as in the
book. Real Estate is excluded by default (you can switch it back on).

One addition to the book: a **one-off guard** (on by default, switchable). It drops companies
whose EBIT was a loss a year earlier or has more than tripled, e.g. a biotech booking a
one-time licensing payment. Without it, these artefacts of free data crowd the top of the list.

Implementation details:
- EBIT = operating income, trailing 12 months when 4 quarters exist, else last annual
- EV = market cap (live price) + total debt + minority interest + preferred - cash
- NWC = (current assets - cash) - (current liabilities - short-term debt), floored at 0
- Net fixed assets = net PP&E + investment property
- All currencies converted with live FX (handles pence-quoted UK stocks and companies
  that report in a different currency, e.g. Shell reports in USD but trades in GBp)
- Duplicate share classes (GOOG/GOOGL) collapsed to the most traded line

## Data sources (all free, no API keys)

| Data | Source | Refresh |
|---|---|---|
| US index members | Wikipedia: S&P 500, 400, 600 | Daily |
| All US listed stocks > $1bn | Nasdaq stock screener (nasdaq.com) | Daily |
| European index members | Wikipedia: FTSE 100/250, DAX, MDAX, CAC 40, AEX, AMX, IBEX 35, FTSE MIB, SMI, OMX 30/25/25, OBX, BEL 20, PSI, EURO STOXX 50 | Daily |
| All Euronext stocks | Euronext equities list (live.euronext.com) | Daily |
| Fundamentals | Yahoo Finance via `yfinance` | Each stock every 7 days |
| US live prices | Nasdaq (one request for all stocks) | Every 15 min |
| European live prices, FX | Yahoo Finance hourly bars (15-min delay) | Every 15 min |
| Fallback and cross-check prices | Google Finance quote pages | Every 15 min |

## How it fits together

```
GitHub Actions (daily, free)                Streamlit Community Cloud (free)
refresh_fundamentals.py                     app.py
  |- scrape universe (Wikipedia,              |- load data/fundamentals.csv
  |  Nasdaq, Euronext)                        |- live prices: Nasdaq + Yahoo,
  |- download fundamentals (Yahoo)            |  Google fallback (cached 15 min)
  '- commit data/*.csv to the repo  ----->    '- rank, filter, display, export
```

Fundamentals change quarterly, so they are refreshed in the background. Prices change
by the minute, so the app pulls them live and recomputes earnings yield on every refresh.

## Files

```
app.py                    Streamlit web app
refresh_fundamentals.py   Builds data/universe.csv and data/fundamentals.csv
mf/universe.py            Index constituents from Wikipedia -> Yahoo tickers
mf/exchanges.py           Nasdaq + Euronext listings, Nasdaq live prices
mf/fundamentals.py        EBIT and balance sheet items from Yahoo
mf/prices.py              Live prices and FX from Yahoo
mf/google_finance.py      Google Finance fallback / cross-check prices
mf/formula.py             The Magic Formula: ratios, filters, ranking, data checks
data/custom_tickers.csv   Add any extra Yahoo tickers here
.github/workflows/refresh.yml   Daily scheduled refresh
```

## Deploy (free, about 10 minutes)

You need a free GitHub account. Nothing else costs money.

1. **Create a GitHub repo.** On github.com: New repository, name it e.g.
   `magic-formula-screener`, set it to Public (unlimited free Actions minutes;
   private works too with 2,000 free minutes/month). Upload all files from this folder,
   including the hidden `.github` and `.streamlit` folders. Or from a terminal:
   ```bash
   cd magic-formula-screener
   git init && git add . && git commit -m "Initial commit"
   git branch -M main
   git remote add origin https://github.com/YOUR_USER/magic-formula-screener.git
   git push -u origin main
   ```
2. **Allow the workflow to commit.** Repo > Settings > Actions > General >
   Workflow permissions > select "Read and write permissions" > Save.
3. **Run the first refresh.** Repo > Actions > "Refresh fundamentals" > Run workflow.
   The included data is already fresh, so this step only proves the workflow works.
   After this, it runs on its own every day at 04:17 UTC (Mon-Sat).
4. **Deploy the app.** Go to share.streamlit.io, sign in with GitHub, click
   "Create app", pick your repo, branch `main`, main file `app.py`, then Deploy.
   You get a public URL like `https://your-app.streamlit.app`.
   Each daily data commit redeploys the app automatically.

Optional: in the Streamlit app settings you can restrict viewers to your email.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python refresh_fundamentals.py          # optional: refresh data (10-40 min)
streamlit run app.py                    # opens http://localhost:8501
```

Useful refresh options:
```bash
python refresh_fundamentals.py --limit 50                 # quick test
python refresh_fundamentals.py --max-age-days 0           # re-download everything
python refresh_fundamentals.py --us-listed-min-cap 3e8    # include more US small caps
python refresh_fundamentals.py --no-exchange-lists        # index members only
```

## Customise

- **Add stocks:** put Yahoo tickers in `data/custom_tickers.csv`
  (e.g. `KNEBV.HE,Europe,Finland`). They appear under the source "Custom".
- **Fix a bad ticker mapping:** add it to `OVERRIDES` in `mf/universe.py`.
- **Add an index:** add a line to `INDICES` in `mf/universe.py` (Wikipedia page name,
  region, country, Yahoo suffix).

## Limitations and how to handle them

- **Yahoo rate limits.** Yahoo throttles heavy use. The refresh backs off and retries,
  and any ticker that fails is picked up on the next daily run. A fresh build from zero
  can take 2-3 daily runs to fill every ticker.
- **Free data is unaudited.** Read the "Check before buying" column. It flags annual-only
  EBIT (common for European semi-annual reporters), stale balance sheets, possible
  one-off gains (earnings yield > 40%), tiny asset bases (ROC > 500%) and Yahoo vs Google
  price gaps over 3%. Check the top picks against the company's own report before buying.
- **Scrapers can break.** Wikipedia, Nasdaq, Euronext and Google can change their pages.
  Every source fails safely: the previous universe file is reused and the app falls back
  to the other price sources.
- Not investment advice.
