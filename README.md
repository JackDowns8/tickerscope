# TickerScope

Type a stock or ETF and get a transparent 0–100 score built from price history, risk, fundamentals and the macro backdrop, with the reasons behind it.

**Live site:** `https://<your-username>.github.io/tickerscope/`

## What it does

The site has four tabs: **Score** (one ticker), **Compare** (two side by side, linkable as `#VOO-vs-QQQ`), **Market** (the macro backdrop plus today's highest and lowest scores) and **How it works** (method, backtest and disclaimer). A "Scoring for" bar at the top sets the visitor's horizon and goal for every tab.


- Scores the S&P 500 plus about 50 popular ETFs (and anything in `extra_tickers.txt`) every weekday after the close.
- Five components, each ranked against all covered tickers:
  - Trend & momentum (25%)
  - Long-term returns (20%)
  - Risk (20%)
  - Fundamentals (20%): sector-relative valuation, quality and growth for stocks; cost and size for ETFs
  - Macro fit (15%)
- A macro regime is built from seven indicators: the yield curve, the 10-year yield trend, the Fed funds rate, CPI inflation, the unemployment rate (Sahm rule), the VIX and the S&P 500's trend. Each holding's beta and rate sensitivity decide whether that regime helps or hurts it.
- **Personalized.** Visitors choose a time horizon (under 1 year, 1–5 years, 5+ years) and a goal (growth, balanced, income, preserve capital). The page reweights the components, adds a dividend-yield ranking for income, re-ranks every ticker, and writes plain-English fit notes such as volatility for short horizons, dividend yield for income, and drawdowns for capital preservation.
- **Compare mode.** Visitors can put two tickers side by side, for example `#VOO-vs-QQQ`. The page shows scores for their settings, the three differences that matter most for their weights, a metric-by-metric table with the better value marked, and growth of $10,000 over 5 years.
- **Score history.** Every daily run appends that day's component scores to the ticker's file, building a live track record. The last 24 months of the price-based parts (trend, returns and risk) are also rebuilt from price history, so the chart is useful from day one.
- **Backtest.** Every month for about 10 years, all tickers were split into fifths by the price-based part of the score. The page reports how each fifth performed over the following 12 months, including how often the top fifth beat the bottom fifth and how often each fifth beat SPY.

## How it's built

| Piece | Tech |
| --- | --- |
| Data pipeline | Python, pandas, yfinance (prices and fundamentals), FRED CSV endpoint (macro) |
| Automation | A GitHub Actions cron job rebuilds the JSON and commits it |
| Site | A static HTML/JS page on GitHub Pages with no framework and hand-drawn SVG charts |

Output files live in `docs/data/`:

- `index.json`: every ticker with its score
- `macro.json`: the macro indicators and regime
- `backtest.json`: the backtest results
- `t/<TICKER>.json`: full detail for one ticker

## Set up

1. Create a public GitHub repo named `tickerscope` and push these files.
2. Go to **Settings → Pages**. Under Source, choose *Deploy from a branch*, then select `main` and the `/docs` folder.
3. Go to **Settings → Actions → General → Workflow permissions** and choose *Read and write*.
4. Open **Actions → Update data → Run workflow**. The first run takes about 10–15 minutes because it fetches fundamentals for every ticker. Daily runs are faster, since fundamentals refresh weekly.
5. Visit the Pages URL.

## Run locally

```bash
pip install -r requirements.txt
python scripts/build_data.py                 # real data
python scripts/build_data.py --demo --out /tmp/demo   # synthetic, offline test
cd docs && python -m http.server 8000        # open http://localhost:8000
```

## Limitations

- The backtest uses today's index members, so it carries survivorship bias, and it tests only the price-based inputs.
- Yahoo Finance data is unofficial and sometimes missing or late.
- Fundamentals are a current snapshot, not point-in-time.

**Not investment advice.** This project summarizes historical data with a fixed formula.
