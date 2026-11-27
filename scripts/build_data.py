#!/usr/bin/env python3
"""Build the JSON files behind the TickerScope site.

Pulls daily prices (Yahoo Finance via yfinance), macro series (FRED, no API key
needed) and basic fundamentals, then scores every ticker 0-100 and writes:

  docs/data/index.json        every covered ticker with its score (for search)
  docs/data/macro.json        macro indicators and the overall regime
  docs/data/backtest.json     how the price-based part of the score did historically
  docs/data/t/<TICKER>.json   full detail for one ticker

Usage:
  python scripts/build_data.py                  # real data (needs internet)
  python scripts/build_data.py --refresh-fundamentals
  python scripts/build_data.py --demo --out /tmp/demo   # synthetic data, offline test
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import math
import re
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
UA = {"User-Agent": "Mozilla/5.0 (TickerScope data builder; github.com)"}
INDEX_PAGES = [  # stock universe: S&P 1500 plus the Nasdaq-100
    ("S&P 500", "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"),
    ("S&P 400", "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies"),
    ("S&P 600", "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies"),
    ("Nasdaq-100", "https://en.wikipedia.org/wiki/Nasdaq-100"),
]

WEIGHTS = {"trend": 0.25, "returns": 0.20, "risk": 0.20, "fundamentals": 0.20, "macro": 0.15}
COMPONENT_NAMES = {
    "trend": "Trend & momentum",
    "returns": "Long-term returns",
    "risk": "Risk",
    "fundamentals": "Fundamentals",
    "macro": "Macro fit",
}

ETFS = {
    "SPY": "SPDR S&P 500 ETF Trust", "VOO": "Vanguard S&P 500 ETF", "IVV": "iShares Core S&P 500 ETF",
    "VTI": "Vanguard Total Stock Market ETF", "QQQ": "Invesco QQQ Trust", "QQQM": "Invesco Nasdaq 100 ETF",
    "DIA": "SPDR Dow Jones Industrial Average ETF", "IWM": "iShares Russell 2000 ETF",
    "VUG": "Vanguard Growth ETF", "VTV": "Vanguard Value ETF", "SCHD": "Schwab US Dividend Equity ETF",
    "VIG": "Vanguard Dividend Appreciation ETF", "VYM": "Vanguard High Dividend Yield ETF",
    "RSP": "Invesco S&P 500 Equal Weight ETF", "MTUM": "iShares MSCI USA Momentum Factor ETF",
    "QUAL": "iShares MSCI USA Quality Factor ETF", "USMV": "iShares MSCI USA Min Vol Factor ETF",
    "AVUV": "Avantis US Small Cap Value ETF", "VB": "Vanguard Small-Cap ETF", "VO": "Vanguard Mid-Cap ETF",
    "VXUS": "Vanguard Total International Stock ETF", "VEA": "Vanguard FTSE Developed Markets ETF",
    "VWO": "Vanguard FTSE Emerging Markets ETF", "EFA": "iShares MSCI EAFE ETF",
    "EEM": "iShares MSCI Emerging Markets ETF", "XLK": "Technology Select Sector SPDR",
    "XLF": "Financial Select Sector SPDR", "XLV": "Health Care Select Sector SPDR",
    "XLE": "Energy Select Sector SPDR", "XLY": "Consumer Discretionary Select Sector SPDR",
    "XLP": "Consumer Staples Select Sector SPDR", "XLI": "Industrial Select Sector SPDR",
    "XLU": "Utilities Select Sector SPDR", "XLB": "Materials Select Sector SPDR",
    "XLRE": "Real Estate Select Sector SPDR", "XLC": "Communication Services Select Sector SPDR",
    "SMH": "VanEck Semiconductor ETF", "SOXX": "iShares Semiconductor ETF", "ARKK": "ARK Innovation ETF",
    "VNQ": "Vanguard Real Estate ETF", "SCHH": "Schwab US REIT ETF", "BND": "Vanguard Total Bond Market ETF",
    "AGG": "iShares Core US Aggregate Bond ETF", "TLT": "iShares 20+ Year Treasury Bond ETF",
    "IEF": "iShares 7-10 Year Treasury Bond ETF", "SHY": "iShares 1-3 Year Treasury Bond ETF",
    "TIP": "iShares TIPS Bond ETF", "LQD": "iShares iBoxx Investment Grade Corporate Bond ETF",
    "HYG": "iShares iBoxx High Yield Corporate Bond ETF", "GLD": "SPDR Gold Shares",
    "SLV": "iShares Silver Trust", "DBC": "Invesco DB Commodity Index Tracking Fund",
}

ETF_GROUP = {}
for _g, _ts in {
    "US total & large-cap stock ETFs": "SPY VOO IVV VTI DIA RSP",
    "US growth & tech-heavy ETFs": "QQQ QQQM VUG XLK SMH SOXX ARKK MTUM",
    "US value & dividend ETFs": "VTV SCHD VIG VYM",
    "US quality & low-volatility ETFs": "QUAL USMV",
    "US small & mid-cap ETFs": "IWM AVUV VB VO",
    "International stock ETFs": "VXUS VEA VWO EFA EEM",
    "Sector ETFs": "XLF XLV XLE XLY XLP XLI XLU XLB XLC",
    "Real estate ETFs": "XLRE VNQ SCHH",
    "Bond ETFs": "BND AGG TLT IEF SHY TIP LQD HYG",
    "Commodity ETFs": "GLD SLV DBC",
}.items():
    for _t in _ts.split():
        ETF_GROUP[_t] = _g

FALLBACK_STOCKS = {
    "AAPL": ("Apple", "Information Technology"), "MSFT": ("Microsoft", "Information Technology"),
    "NVDA": ("Nvidia", "Information Technology"), "AMZN": ("Amazon", "Consumer Discretionary"),
    "GOOGL": ("Alphabet", "Communication Services"), "META": ("Meta Platforms", "Communication Services"),
    "TSLA": ("Tesla", "Consumer Discretionary"), "BRK-B": ("Berkshire Hathaway", "Financials"),
    "JPM": ("JPMorgan Chase", "Financials"), "V": ("Visa", "Financials"), "UNH": ("UnitedHealth", "Health Care"),
    "JNJ": ("Johnson & Johnson", "Health Care"), "LLY": ("Eli Lilly", "Health Care"),
    "XOM": ("Exxon Mobil", "Energy"), "PG": ("Procter & Gamble", "Consumer Staples"),
    "KO": ("Coca-Cola", "Consumer Staples"), "PEP": ("PepsiCo", "Consumer Staples"),
    "COST": ("Costco", "Consumer Staples"), "WMT": ("Walmart", "Consumer Staples"),
    "HD": ("Home Depot", "Consumer Discretionary"), "CAT": ("Caterpillar", "Industrials"),
    "NEE": ("NextEra Energy", "Utilities"), "PLD": ("Prologis", "Real Estate"), "LIN": ("Linde", "Materials"),
}

FUND_VERSION = 2  # bump to force a full re-fetch of fundamentals when new fields are added
FRED_SERIES = ["DGS10", "DGS2", "T10Y2Y", "FEDFUNDS", "CPIAUCSL", "UNRATE"]

FKEYS = ["quoteType", "longName", "shortName", "sector", "category", "forwardPE", "trailingPE",
         "priceToBook", "profitMargins", "returnOnEquity", "revenueGrowth", "earningsGrowth",
         "debtToEquity", "marketCap", "netExpenseRatio", "annualReportExpenseRatio", "totalAssets",
         "trailingAnnualDividendYield", "yield", "dividendYield"]


# ---------------------------------------------------------------- helpers

def clip(x, lo=-1.0, hi=1.0):
    return float(max(lo, min(hi, x)))


def ok(x):
    return x is not None and isinstance(x, (int, float, np.floating)) and math.isfinite(float(x))


def clean(o):
    """Make a structure JSON-safe: NaN/inf -> None, numpy -> python."""
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return float(o) if math.isfinite(float(o)) else None
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    return o


def write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(clean(obj), separators=(",", ":"), allow_nan=False))


def month_end(df):
    try:
        return df.resample("ME").last()
    except ValueError:  # pandas < 2.2
        return df.resample("M").last()


def pct(x, d=1):
    return f"{x * 100:+.{d}f}%" if ok(x) else "n/a"


# ---------------------------------------------------------------- data sources

def wiki_constituents(url):
    """Pull the largest ticker table from a Wikipedia index page: {ticker: (name, sector)}."""
    import requests
    html = requests.get(url, headers=UA, timeout=30).text
    best = {}
    for table in pd.read_html(io.StringIO(html)):
        cols = {}
        for c in table.columns:
            label = (c[-1] if isinstance(c, tuple) else c)
            cols[str(label).strip().lower()] = c
        sym = next((cols[k] for k in cols if k in ("symbol", "ticker", "ticker symbol")), None)
        if sym is None or len(table) < 80:
            continue
        nm = next((cols[k] for k in cols if k in ("security", "company", "company name", "name")), None)
        sec = next((cols[k] for k in cols if k in ("gics sector", "sector", "gics economic sector")), None)
        found = {}
        for _, r in table.iterrows():
            t = str(r[sym]).strip().upper().replace(".", "-")
            if re.fullmatch(r"[A-Z][A-Z0-9\-]{0,6}", t):
                found[t] = (str(r[nm]) if nm is not None else t, str(r[sec]) if sec is not None else None)
        if len(found) > len(best):
            best = found
    return best


def get_universe(extra_file: Path):
    stocks = {}
    for label, url in INDEX_PAGES:
        try:
            got = wiki_constituents(url)
            for t, (n, sec) in got.items():
                if t not in stocks or (not stocks[t][1] and sec):
                    stocks[t] = (n, sec)
            print(f"{label}: {len(got)} companies")
        except Exception as e:  # noqa: BLE001
            print(f"{label} list unavailable: {e}")
    if len(stocks) < 400:
        print("Index lists unavailable, using fallback list")
        stocks.update(FALLBACK_STOCKS)
    extras = []
    if extra_file.exists():
        for line in extra_file.read_text().splitlines():
            t = line.split("#")[0].strip().upper()
            if t and t not in stocks and t not in ETFS:
                extras.append(t)
    return stocks, extras


def get_prices(tickers):
    import yfinance as yf
    frames = []
    for i in range(0, len(tickers), 100):
        chunk = tickers[i:i + 100]
        df = yf.download(chunk, period="15y", interval="1d", auto_adjust=True,
                         progress=False, threads=True, group_by="column")
        if df is None or df.empty:
            continue
        if isinstance(df.columns, pd.MultiIndex):
            close = df["Close"]
        else:
            close = df[["Close"]].rename(columns={"Close": chunk[0]})
        frames.append(close)
        time.sleep(1)
    px = pd.concat(frames, axis=1)
    px = px.loc[:, ~px.columns.duplicated()].sort_index()
    px.index = pd.to_datetime(px.index)
    if px.index.tz is not None:
        px.index = px.index.tz_localize(None)
    return px.dropna(axis=1, how="all")


def fred(series_id):
    import requests
    r = requests.get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}", headers=UA, timeout=30)
    r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text))
    s = pd.to_numeric(df.iloc[:, 1], errors="coerce")
    s.index = pd.to_datetime(df.iloc[:, 0])
    return s.dropna()


def get_fundamentals(tickers, cache_path: Path, refresh: bool, max_age_days=6):
    cache = {}
    if cache_path.exists():
        cache = json.loads(cache_path.read_text())
    data = cache.get("data", {})
    updated = cache.get("updated")
    stale = (not updated) or (dt.date.today() - dt.date.fromisoformat(updated)).days > max_age_days
    missing = [t for t in tickers if t not in data or data[t].get("_v", 1) < FUND_VERSION]
    todo = tickers if (refresh or stale) else missing
    if not todo:
        return data
    import yfinance as yf
    print(f"Fetching fundamentals for {len(todo)} tickers (slow, about 0.5s each)")
    for i, t in enumerate(todo):
        for attempt in range(3):
            try:
                info = yf.Ticker(t).info or {}
                data[t] = {k: info[k] for k in FKEYS if info.get(k) is not None}
                data[t]["_v"] = FUND_VERSION
                if info.get("quoteType") == "EQUITY":
                    rv = eps_revision(yf.Ticker(t))
                    if rv is not None:
                        data[t]["epsRev"] = rv
                break
            except Exception as e:  # noqa: BLE001
                if "Too Many Requests" in str(e) or "Rate" in type(e).__name__:
                    time.sleep(30 * (attempt + 1))  # Yahoo rate limit: back off and retry
                    continue
                print(f"  {t}: fundamentals failed ({e})")
                break
        if i % 50 == 49:
            print(f"  {i + 1}/{len(todo)}")
        time.sleep(0.4)
    write_json(cache_path, {"updated": dt.date.today().isoformat(), "data": data})
    return data


def eps_revision(tk):
    """How much analysts changed their EPS estimates for this year and next over the last 90 days (-1..1)."""
    try:
        tr = tk.eps_trend
        if tr is None or tr.empty:
            return None
        vals = []
        for per in ("0y", "+1y"):
            if per in tr.index:
                cur, old = tr.loc[per].get("current"), tr.loc[per].get("90daysAgo")
                if ok(cur) and ok(old) and abs(old) > 0.05:
                    vals.append((cur - old) / abs(old))
        return float(np.clip(np.mean(vals), -1, 1)) if vals else None
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- synthetic data for offline tests

def demo_data(seed=7):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=252 * 15)
    stocks = dict(FALLBACK_STOCKS)
    etfs = {k: ETFS[k] for k in ["SPY", "QQQ", "VTI", "SCHD", "VXUS", "XLE", "XLU", "TLT", "GLD", "VNQ", "AVUV", "ARKK"]}
    market = rng.normal(0.0004, 0.011, len(idx))
    px = {}
    for t in list(stocks) + list(etfs) + ["^VIX"]:
        beta = 0.0 if t in ("TLT", "GLD") else rng.uniform(0.5, 1.6)
        drift = rng.normal(0.0002, 0.0003)
        idio = rng.normal(0, rng.uniform(0.004, 0.02), len(idx))
        r = drift + beta * market + idio
        if t == "SPY":
            r = market
        px[t] = 100 * np.exp(np.cumsum(r))
    px = pd.DataFrame(px, index=idx)
    px["^VIX"] = 15 + 8 * np.abs(np.sin(np.arange(len(idx)) / 300)) + rng.normal(0, 1, len(idx))
    m = pd.date_range(end=pd.Timestamp.today(), periods=240, freq="MS")
    d = pd.bdate_range(end=pd.Timestamp.today(), periods=252 * 15)
    fr = {
        "DGS10": pd.Series(3 + np.cumsum(rng.normal(0, 0.03, len(d))), index=d).clip(0.5, 6),
        "DGS2": pd.Series(3 + np.cumsum(rng.normal(0, 0.03, len(d))), index=d).clip(0.1, 6),
        "FEDFUNDS": pd.Series(np.linspace(0.1, 4.3, len(m)), index=m),
        "CPIAUCSL": pd.Series(230 * np.exp(np.cumsum(rng.normal(0.0025, 0.002, len(m)))), index=m),
        "UNRATE": pd.Series(4 + np.cumsum(rng.normal(0, 0.05, len(m))), index=m).clip(3, 9),
    }
    fr["T10Y2Y"] = fr["DGS10"] - fr["DGS2"]
    fund = {}
    for t, (n, sec) in stocks.items():
        fund[t] = {"quoteType": "EQUITY", "longName": n, "sector": sec,
                   "forwardPE": float(rng.uniform(8, 45)), "priceToBook": float(rng.uniform(1, 20)),
                   "profitMargins": float(rng.uniform(0.02, 0.4)), "returnOnEquity": float(rng.uniform(0.02, 0.6)),
                   "revenueGrowth": float(rng.normal(0.08, 0.08)), "earningsGrowth": float(rng.normal(0.1, 0.15)),
                   "debtToEquity": float(rng.uniform(0, 250)), "marketCap": float(rng.uniform(5e10, 3e12)),
                   "trailingAnnualDividendYield": float(rng.choice([0, 0.005, 0.015, 0.03, 0.045])),
                   "epsRev": float(rng.normal(0.01, 0.06))}
    for t, n in etfs.items():
        fund[t] = {"quoteType": "ETF", "longName": n, "netExpenseRatio": float(rng.choice([0.03, 0.05, 0.09, 0.2, 0.75])),
                   "totalAssets": float(rng.uniform(1e9, 5e11)),
                   "yield": float(rng.choice([0.004, 0.012, 0.018, 0.035, 0.04]))}
    return stocks, etfs, [], px, fr, fund


# ---------------------------------------------------------------- macro

def macro_regime(fr, vix: pd.Series | None, spy: pd.Series):
    """Each indicator gets a signal from -1 (headwind) to +1 (supportive)."""
    inds = []

    def add(key, name, value, unit, signal, text, series):
        s = month_end(series.dropna()).iloc[-60:]
        inds.append({"key": key, "name": name, "value": value, "unit": unit, "signal": clip(signal),
                     "text": text, "asOf": series.dropna().index[-1].date().isoformat(),
                     "spark": [round(float(v), 3) for v in s.values]})

    if "T10Y2Y" in fr and len(fr["T10Y2Y"]):
        v = float(fr["T10Y2Y"].iloc[-1])
        add("curve", "Yield curve (10y minus 2y)", v, "pts", v / 1.0,
            "Inverted: historically an early recession warning." if v < 0 else
            "Positively sloped: consistent with expansion.", fr["T10Y2Y"])
    if "DGS10" in fr and len(fr["DGS10"]) > 130:
        s = fr["DGS10"]
        v, ch = float(s.iloc[-1]), float(s.iloc[-1] - s.iloc[-127])
        add("rates", "10-year Treasury yield", v, "%", -ch / 1.0,
            f"{'Up' if ch > 0 else 'Down'} {abs(ch):.2f} pts in 6 months; "
            + ("rising yields pressure valuations." if ch > 0 else "falling yields support valuations."), s)
    if "FEDFUNDS" in fr and len(fr["FEDFUNDS"]) > 7:
        s = fr["FEDFUNDS"]
        v, ch = float(s.iloc[-1]), float(s.iloc[-1] - s.iloc[-7])
        add("fed", "Fed funds rate", v, "%", -ch / 1.0,
            "The Fed has been cutting." if ch < -0.1 else "The Fed has been hiking." if ch > 0.1 else "Policy rate roughly unchanged.", s)
    if "CPIAUCSL" in fr and len(fr["CPIAUCSL"]) > 19:
        s = fr["CPIAUCSL"]
        yoy = (s / s.shift(12) - 1) * 100
        v, ch = float(yoy.iloc[-1]), float(yoy.iloc[-1] - yoy.iloc[-7])
        sig = 0.5 * clip((3 - v) / 2) + 0.5 * clip(-ch / 1.0)
        add("cpi", "Inflation (CPI, year over year)", v, "%", sig,
            f"{'Cooling' if ch < 0 else 'Heating up'} versus 6 months ago"
            + ("; still above the Fed's 2% goal." if v > 2.5 else "; near the Fed's 2% goal."), yoy.dropna())
    if "UNRATE" in fr and len(fr["UNRATE"]) > 16:
        s = fr["UNRATE"]
        a3 = s.rolling(3).mean()
        sahm = float(a3.iloc[-1] - a3.iloc[-13:-1].min())
        add("jobs", "Unemployment rate", float(s.iloc[-1]), "%", (0.3 - sahm) / 0.3,
            "Sahm rule triggered: unemployment rising fast enough to signal recession." if sahm >= 0.5 else
            "Rising, worth watching." if sahm >= 0.25 else "Stable labor market.", s)
    if vix is not None and len(vix.dropna()):
        v = float(vix.dropna().iloc[-1])
        add("vix", "VIX (expected volatility)", v, "", (20 - v) / 10,
            "Elevated fear in options markets." if v > 25 else "Calm markets." if v < 16 else "Normal range.", vix)
    d200 = spy.rolling(200).mean()
    a = float(spy.iloc[-1] / d200.iloc[-1] - 1)
    add("trend", "S&P 500 vs. 200-day average", a * 100, "%", a / 0.05,
        "Broad market in an uptrend." if a > 0 else "Broad market below its long-term trend.", (spy / d200 - 1) * 100)

    r = float(np.mean([i["signal"] for i in inds])) if inds else 0.0
    label = "Supportive" if r > 0.25 else "Headwind" if r < -0.25 else "Mixed"
    rate_trend = 0.0
    if "DGS10" in fr and len(fr["DGS10"]) > 130:
        rate_trend = clip(float(fr["DGS10"].iloc[-1] - fr["DGS10"].iloc[-127]) / 1.0)
    return {"regime": r, "label": label, "rateTrend": rate_trend, "indicators": inds}


# ---------------------------------------------------------------- per-ticker metrics

def ticker_metrics(p: pd.Series, spy_w: pd.Series, y10_w: pd.Series | None, rf: float):
    p = p.dropna()
    if len(p) < 260:
        return None
    last = float(p.iloc[-1])

    def ret(n):
        return float(last / p.iloc[-1 - n] - 1) if len(p) > n else None

    def cagr(years):
        n = int(252 * years)
        return float((last / p.iloc[-1 - n]) ** (1 / years) - 1) if len(p) > n else None

    d50, d200 = p.rolling(50).mean(), p.rolling(200).mean()
    r = p.pct_change().dropna()
    vol = float(r.iloc[-756:].std() * math.sqrt(252))
    c3 = cagr(3) if cagr(3) is not None else cagr(1)
    p5 = p.iloc[-1260:]
    w = p.resample("W-FRI").last().pct_change().dropna().iloc[-156:]
    beta = None
    j = pd.concat([w, spy_w], axis=1, join="inner").dropna()
    if len(j) > 52 and j.iloc[:, 1].var() > 0:
        beta = float(np.cov(j.iloc[:, 0], j.iloc[:, 1])[0, 1] / j.iloc[:, 1].var())
    ratecorr = None
    if y10_w is not None:
        k = pd.concat([w, y10_w], axis=1, join="inner").dropna()
        if len(k) > 52:
            ratecorr = float(k.iloc[:, 0].corr(k.iloc[:, 1]))
    m = month_end(p)
    r12 = (m / m.shift(12) - 1).dropna().iloc[-120:]
    return {
        "price": last, "date": p.index[-1].date().isoformat(),
        "r1m": ret(21), "r3m": ret(63), "r6m": ret(126), "r1y": ret(252),
        "cagr3": cagr(3), "cagr5": cagr(5), "cagr10": cagr(10),
        "above200": float(last / d200.iloc[-1] - 1), "golden": bool(d50.iloc[-1] > d200.iloc[-1]),
        "mom": float(p.iloc[-22] / p.iloc[-253] - 1) if len(p) > 253 else None,
        "vol": vol, "sharpe": (c3 - rf) / vol if (c3 is not None and vol > 0) else None,
        "maxdd": float((p5 / p5.cummax() - 1).min()),
        "fromHigh": float(last / p.iloc[-252:].max() - 1),
        "beta": beta, "rateCorr": ratecorr,
        "pos12": float((r12 > 0).mean()) if len(r12) >= 12 else None,
        "worst12": float(r12.min()) if len(r12) else None,
        "years": round(len(p) / 252, 1),
    }


def chart_series(p: pd.Series):
    p = p.dropna()
    d200 = p.rolling(200).mean()
    w = pd.DataFrame({"p": p, "d": d200}).resample("W-FRI").last().iloc[-260:]
    return {"d": [i.date().isoformat() for i in w.index],
            "p": [round(float(v), 2) for v in w["p"]],
            "m": [round(float(v), 2) if ok(v) else None for v in w["d"]]}


# ---------------------------------------------------------------- scoring

def rank(values: dict, higher=True):
    s = pd.Series({k: float(v) for k, v in values.items() if ok(v)}, dtype=float)
    if s.empty:
        return {}
    r = (s if higher else -s).rank(pct=True) * 100
    return r.to_dict()


def wmean(pairs):
    pairs = [(v, w) for v, w in pairs if ok(v)]
    if not pairs:
        return None
    return float(sum(v * w for v, w in pairs) / sum(w for _, w in pairs))


DRIVER_TEXT = {
    "mom": lambda v: f"12-month momentum of {pct(v, 0)} (excluding the last month)",
    "above200": lambda v: f"{abs(v) * 100:.0f}% {'above' if v >= 0 else 'below'} its 200-day average",
    "golden": lambda v: "50-day average above the 200-day (uptrend)" if v else "50-day average below the 200-day (downtrend)",
    "cagr": lambda v: f"{v * 100:.1f}% a year over the long run",
    "sharpe": lambda v: f"Sharpe ratio of {v:.2f} over 3 years",
    "pos12": lambda v: f"Positive in {v * 100:.0f}% of rolling 12-month periods",
    "vol": lambda v: f"Annual volatility of {v * 100:.0f}%",
    "maxdd": lambda v: f"Worst drop of {v * 100:.0f}% over 5 years",
    "worst12": lambda v: f"Worst 12-month return of {v * 100:.0f}%",
    "forwardPE": lambda v: f"Forward P/E of {v:.1f} versus sector peers",
    "priceToBook": lambda v: f"Price-to-book of {v:.1f} versus sector peers",
    "profitMargins": lambda v: f"Profit margin of {v * 100:.0f}%",
    "returnOnEquity": lambda v: f"Return on equity of {v * 100:.0f}%",
    "revenueGrowth": lambda v: f"Revenue growth of {pct(v, 0)}",
    "earningsGrowth": lambda v: f"Earnings growth of {pct(v, 0)}",
    "debtToEquity": lambda v: f"Debt-to-equity of {v / 100:.1f}x",
    "epsRev": lambda v: f"Analysts {'raised' if v >= 0 else 'cut'} earnings estimates {abs(v) * 100:.0f}% over 90 days",
    "expense": lambda v: f"Expense ratio of {v * 100:.2f}%",
    "aum": lambda v: f"${v / 1e9:,.0f}B in assets",
}


def expense_ratio(f):
    v = f.get("netExpenseRatio", f.get("annualReportExpenseRatio"))
    if not ok(v):
        return None
    return float(v) / 100 if v > 0.02 else float(v)  # yfinance reports some as percent, some as fraction


def dividend_yield(f):
    """Trailing yield as a fraction. Missing means no dividend."""
    for k in ("trailingAnnualDividendYield", "yield"):
        v = f.get(k)
        if ok(v):
            return float(v)
    v = f.get("dividendYield")
    if ok(v):
        return float(v) / 100 if v > 0.25 else float(v)  # newer yfinance reports this one in percent
    return 0.0 if f else None


PRICE_SPEC = {
    "trend": [("mom", .4), ("above200", .35), ("golden", .25)],
    "returns": [("cagr", .4), ("sharpe", .35), ("pos12", .25)],
    "risk": [("vol", .4), ("maxdd", .35), ("worst12", .25)],
}


def price_ranks(M: dict):
    ids = list(M)
    g = lambda key: {t: M[t].get(key) for t in ids}  # noqa: E731
    return {
        "mom": rank(g("mom")), "above200": rank(g("above200")),
        "cagr": rank({t: M[t]["cagr5"] if ok(M[t]["cagr5"]) else M[t]["cagr3"] for t in ids}),
        "sharpe": rank(g("sharpe")), "pos12": rank(g("pos12")),
        "vol": rank(g("vol"), higher=False), "maxdd": rank(g("maxdd")), "worst12": rank(g("worst12")),
        "golden": {t: 100.0 if M[t]["golden"] else 0.0 for t in ids},
    }


def price_components(M: dict):
    R = price_ranks(M)
    return {t: {c: wmean([(R[k].get(t), w) for k, w in spec]) for c, spec in PRICE_SPEC.items()} for t in M}


def price_history(px: pd.DataFrame, rf: float, months=24):
    """Rebuild the price-based parts of the score (trend, returns, risk) at each past month end.
    Fundamentals and macro are left out: there is no point-in-time history for them."""
    ends = month_end(px.iloc[:, :1]).index[-months - 1:-1]
    empty = pd.Series(dtype=float)
    out = {t: [] for t in px.columns}
    for e in ends:
        sub = px.loc[:e]
        Ms = {}
        for t in px.columns:
            mt = ticker_metrics(sub[t], empty, None, rf)
            if mt:
                Ms[t] = mt
        for t, c in price_components(Ms).items():
            out[t].append([sub.index[-1].date().isoformat(), {k: round(v, 1) for k, v in c.items() if ok(v)}])
    return out


def score_all(M: dict, F: dict, kind: dict, sector: dict, macro: dict):
    ids = list(M)
    g = lambda key: {t: M[t].get(key) for t in ids}  # noqa: E731
    R = price_ranks(M)
    # fundamentals: stocks ranked within their sector, ETFs on cost and size
    stocks = [t for t in ids if kind[t] == "Stock"]
    etfs = [t for t in ids if kind[t] == "ETF"]
    FR = {k: {} for k in ["forwardPE", "priceToBook", "profitMargins", "returnOnEquity",
                          "revenueGrowth", "earningsGrowth", "debtToEquity", "epsRev", "expense", "aum"]}
    by_sector = {}
    for t in stocks:
        by_sector.setdefault(sector.get(t) or "Other", []).append(t)
    for sec, members in by_sector.items():
        pool = members if len(members) >= 8 else stocks
        for key, higher in [("forwardPE", False), ("priceToBook", False), ("profitMargins", True),
                            ("returnOnEquity", True), ("revenueGrowth", True), ("earningsGrowth", True),
                            ("debtToEquity", False), ("epsRev", True)]:
            vals = {}
            for t in pool:
                v = F.get(t, {}).get(key)
                if key in ("forwardPE", "priceToBook") and ok(v) and v <= 0:
                    v = None  # negative earnings/book: no valuation rank
                vals[t] = v
            rr = rank(vals, higher)
            for t in members:
                if t in rr:
                    FR[key][t] = rr[t]
    FR["expense"] = rank({t: expense_ratio(F.get(t, {})) for t in etfs}, higher=False)
    FR["aum"] = rank({t: F.get(t, {}).get("totalAssets") for t in etfs})

    income_rank = rank({t: dividend_yield(F.get(t, {})) for t in ids})
    out = {}
    r_m, rate_trend = macro["regime"], macro["rateTrend"]
    for t in ids:
        m = M[t]
        sub = {
            "trend": [("mom", R["mom"].get(t), .4, m["mom"]), ("above200", R["above200"].get(t), .35, m["above200"]),
                      ("golden", R["golden"].get(t), .25, m["golden"])],
            "returns": [("cagr", R["cagr"].get(t), .4, m["cagr5"] if ok(m["cagr5"]) else m["cagr3"]),
                        ("sharpe", R["sharpe"].get(t), .35, m["sharpe"]), ("pos12", R["pos12"].get(t), .25, m["pos12"])],
            "risk": [("vol", R["vol"].get(t), .4, m["vol"]), ("maxdd", R["maxdd"].get(t), .35, m["maxdd"]),
                     ("worst12", R["worst12"].get(t), .25, m["worst12"])],
        }
        f = F.get(t, {})
        if kind[t] == "Stock":
            sub["fundamentals"] = [(k, FR[k].get(t), w, f.get(k)) for k, w in
                                   [("forwardPE", .2), ("priceToBook", .1), ("profitMargins", .1), ("returnOnEquity", .15),
                                    ("revenueGrowth", .1), ("earningsGrowth", .1), ("debtToEquity", .1), ("epsRev", .15)]]
        else:
            sub["fundamentals"] = [("expense", FR["expense"].get(t), .7, expense_ratio(f)),
                                   ("aum", FR["aum"].get(t), .3, f.get("totalAssets"))]
        comps = {k: wmean([(s, w) for _, s, w, _ in v]) for k, v in sub.items()}
        b = clip(m["beta"] if ok(m["beta"]) else 1.0, 0, 2.5)
        c = m["rateCorr"] if ok(m["rateCorr"]) else 0.0
        comps["macro"] = clip(50 + 20 * r_m + 30 * r_m * (b - 1) + 40 * rate_trend * c, 0, 100)
        total = wmean([(comps[k], WEIGHTS[k]) for k in WEIGHTS])
        comps["income"] = income_rank.get(t)  # not in the default score; used by the Income goal on the site
        drivers = []
        for comp, items in sub.items():
            for key, s, _, raw in items:
                if not ok(s) or raw is None or key not in DRIVER_TEXT:
                    continue
                if s >= 70 or s <= 30:
                    drivers.append({"text": DRIVER_TEXT[key](raw), "good": s >= 70, "strength": abs(s - 50), "comp": comp})
        macro_txt = (f"Macro backdrop is {macro['label'].lower()}, and with a beta of {b:.2f} it "
                     + ("tends to move more than the market" if b > 1.15 else "tends to move less than the market" if b < 0.85 else "moves roughly with the market"))
        if comps["macro"] >= 60 or comps["macro"] <= 40:
            drivers.append({"text": macro_txt, "good": comps["macro"] >= 60, "strength": abs(comps["macro"] - 50), "comp": "macro"})
        drivers.sort(key=lambda d: -d["strength"])
        out[t] = {"score": total, "components": comps,
                  "sub": {k: [{"key": key, "score": s, "value": raw} for key, s, _, raw in v] for k, v in sub.items()},
                  "drivers": [d for d in drivers if d["good"]][:5] + [d for d in drivers if not d["good"]][:5]}
    return out


def rating(s):
    if not ok(s):
        return "Not rated"
    s = round(s)  # match the whole number shown on the site
    return "Favorable" if s >= 65 else "Unfavorable" if s < 45 else "Neutral"


# ---------------------------------------------------------------- backtest of the price-based score

def backtest(px: pd.DataFrame, spy="SPY"):
    d200 = px.rolling(200, min_periods=200).mean()
    m, dm = month_end(px), month_end(d200)
    above = m / dm - 1
    mom = m.shift(1) / m.shift(12) - 1
    vol = m.pct_change().rolling(36, min_periods=30).std()
    r36 = m / m.shift(36) - 1
    fwd = m.shift(-12) / m - 1
    rows = []
    for t in m.index:
        f = pd.DataFrame({"a": above.loc[t], "m": mom.loc[t], "v": -vol.loc[t], "r": r36.loc[t], "f": fwd.loc[t]}).dropna()
        if len(f) < 25:
            continue
        sc = f[["a", "m", "v", "r"]].rank(pct=True).mean(axis=1)
        q = pd.qcut(sc.rank(method="first"), 5, labels=False) + 1
        sf = fwd.loc[t].get(spy, np.nan)
        for k in range(1, 6):
            gq = f["f"][q == k]
            rows.append((t, k, gq.mean(), (gq > sf).mean() if ok(sf) else np.nan, gq.median()))
    if not rows:
        return None
    df = pd.DataFrame(rows, columns=["t", "q", "ret", "beat", "med"])
    s = df.groupby("q").agg(avg=("ret", "mean"), med=("med", "mean"), beat=("beat", "mean"))
    spread = df.pivot(index="t", columns="q", values="ret")
    hit = float((spread[5] > spread[1]).mean())
    return {"start": df["t"].min().date().isoformat(), "end": df["t"].max().date().isoformat(),
            "months": int(df["t"].nunique()), "tickers": int(px.shape[1]),
            "quintiles": [{"q": int(q), "avg": float(r.avg), "median": float(r.med), "beatSpy": float(r.beat)} for q, r in s.iterrows()],
            "topBeatsBottom": hit}


# ---------------------------------------------------------------- live track record

def track_record(path: Path, M: dict, S: dict, px: pd.DataFrame, spy="SPY"):
    """Save each month's ratings once, then measure how each rating group has done since."""
    tr = json.loads(path.read_text()) if path.exists() else {"snapshots": []}
    snaps = tr["snapshots"]
    date = max(M[t]["date"] for t in M)
    if not snaps or snaps[-1]["date"][:7] != date[:7]:
        snaps.append({"date": date, "s": {t: round(S[t]["score"], 1) for t in M if ok(S[t]["score"])}})
        write_json(path, tr)
    last = px.index[-1]
    rows = []
    for sn in snaps:
        d0 = pd.Timestamp(sn["date"])
        row = {"date": sn["date"], "count": len(sn["s"])}
        for key, months in (("since", None), ("1m", 1), ("3m", 3), ("6m", 6)):
            d1 = last if months is None else d0 + pd.DateOffset(months=months)
            if d1 > last or d1 <= d0:
                continue
            p0, p1 = px.loc[:d0].iloc[-1], px.loc[:d1].iloc[-1]
            ret = p1 / p0 - 1
            s_ret = ret.get(spy)
            g = {"SPY": float(s_ret) if ok(s_ret) else None}
            for lab in ("Favorable", "Neutral", "Unfavorable"):
                ts = [t for t, sc in sn["s"].items() if rating(sc) == lab and t in ret.index and ok(ret[t])]
                g[lab] = {"avg": float(ret[ts].mean()) if ts else None, "n": len(ts),
                          "beat": float((ret[ts] > s_ret).mean()) if ts and ok(s_ret) else None}
            row[key] = g
        rows.append(row)
    done = [r for r in rows if "1m" in r and ok(r["1m"]["Favorable"]["avg"]) and ok(r["1m"]["Unfavorable"]["avg"])]
    wins = sum(r["1m"]["Favorable"]["avg"] > r["1m"]["Unfavorable"]["avg"] for r in done)
    return {"started": snaps[0]["date"], "snapshots": rows[::-1], "months": len(done), "wins": wins}


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "docs" / "data"))
    ap.add_argument("--demo", action="store_true", help="synthetic data, no internet")
    ap.add_argument("--refresh-fundamentals", action="store_true")
    ap.add_argument("--no-fundamentals", action="store_true")
    ap.add_argument("--history", default=str(ROOT / "data_cache" / "live_history.json"),
                    help="where daily scores are kept between runs (committed to the repo)")
    ap.add_argument("--track", default=str(ROOT / "data_cache" / "track_record.json"),
                    help="monthly rating snapshots for the live track record (committed to the repo)")
    a = ap.parse_args()
    out = Path(a.out)

    if a.demo:
        stocks, etfs, extras, px, fr, fund = demo_data()
        vix = px.pop("^VIX")
    else:
        stocks, extras = get_universe(ROOT / "extra_tickers.txt")
        etfs = dict(ETFS)
        tickers = list(dict.fromkeys(list(etfs) + list(stocks) + extras))
        print(f"Downloading prices for {len(tickers)} tickers")
        px = get_prices(tickers + ["^VIX"])
        vix = px.pop("^VIX") if "^VIX" in px else None
        fr = {}
        for sid in FRED_SERIES:
            try:
                fr[sid] = fred(sid)
            except Exception as e:  # noqa: BLE001
                print(f"FRED {sid} failed: {e}")
        fund = {} if a.no_fundamentals else get_fundamentals(
            list(px.columns), ROOT / "data_cache" / "fundamentals.json", a.refresh_fundamentals)

    if "SPY" not in px:
        raise SystemExit("SPY prices are required as the benchmark")
    spy = px["SPY"].dropna()
    macro = macro_regime(fr, vix, spy)
    rf = float(fr["FEDFUNDS"].iloc[-1]) / 100 if "FEDFUNDS" in fr and len(fr["FEDFUNDS"]) else 0.0
    spy_w = spy.resample("W-FRI").last().pct_change().dropna()
    y10_w = fr["DGS10"].resample("W-FRI").last().diff().dropna() if "DGS10" in fr else None

    kind, name, sector, M, charts = {}, {}, {}, {}, {}
    for t in px.columns:
        f = fund.get(t, {})
        is_etf = t in etfs or f.get("quoteType") in ("ETF", "MUTUALFUND")
        kind[t] = "ETF" if is_etf else "Stock"
        name[t] = etfs.get(t) or (stocks.get(t, (None,))[0]) or f.get("longName") or f.get("shortName") or t
        sector[t] = (ETF_GROUP.get(t) or "Other ETFs") if is_etf else (
            (stocks[t][1] if t in stocks and stocks[t][1] not in (None, "nan") else None) or f.get("sector") or "Other")
        mt = ticker_metrics(px[t], spy_w, y10_w, rf)
        if mt:
            M[t], charts[t] = mt, chart_series(px[t])
    print(f"Scored universe: {len(M)} tickers")

    S = score_all(M, fund, kind, sector, macro)
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    tdir = out / "t"
    tdir.mkdir(parents=True, exist_ok=True)
    for old in tdir.glob("*.json"):
        if old.stem not in M:
            old.unlink()
    print("Rebuilding 24 months of price-based score history")
    PH = price_history(px[[t for t in M]], rf)
    ranked = sorted(M, key=lambda t: -(S[t]["score"] or 0))
    hist_path = Path(a.history)
    LH = json.loads(hist_path.read_text()) if hist_path.exists() else {}
    if not LH:  # first run after upgrading: carry over history saved inside the old ticker files
        for old in tdir.glob("*.json"):
            try:
                LH[old.stem] = json.loads(old.read_text()).get("hist", {}).get("live", [])
            except (ValueError, AttributeError):
                pass
    for i, t in enumerate(ranked):
        f = fund.get(t, {})
        m = M[t]
        keys = {"a200": round(m["above200"], 4), "g": m["golden"], "vol": round(m["vol"], 4),
                "fpe": round(f["forwardPE"], 1) if kind[t] == "Stock" and ok(f.get("forwardPE")) else None,
                "rg": macro["label"]}
        entry = [m["date"], {k: round(v, 1) for k, v in S[t]["components"].items() if ok(v)}, keys]
        live = [x for x in LH.get(t, []) if x and x[0] != entry[0]] + [entry]
        live = sorted(live, key=lambda x: x[0])[-400:]
        LH[t] = live
        write_json(tdir / f"{t}.json", {
            "t": t, "name": name[t], "type": kind[t], "sector": sector[t], "updated": now,
            "score": S[t]["score"], "rating": rating(S[t]["score"]), "rank": i + 1, "of": len(ranked),
            "components": S[t]["components"], "weights": WEIGHTS, "sub": S[t]["sub"], "drivers": S[t]["drivers"],
            "metrics": M[t], "chart": charts[t], "hist": {"price": PH.get(t, []), "live": live},
            "fundamentals": {k: f.get(k) for k in ["forwardPE", "trailingPE", "priceToBook", "profitMargins",
                                                   "returnOnEquity", "revenueGrowth", "earningsGrowth", "epsRev",
                                                   "debtToEquity", "marketCap", "totalAssets"]}
                            | {"expenseRatio": expense_ratio(f), "dividendYield": dividend_yield(f)},
        })
    write_json(out / "index.json", {"updated": now, "count": len(ranked), "names": COMPONENT_NAMES, "tickers": [
        {"t": t, "n": name[t], "k": kind[t], "s": sector[t], "score": round(S[t]["score"], 1) if ok(S[t]["score"]) else None,
         "r": rating(S[t]["score"]), "r1y": M[t]["r1y"],
         "c": {k: round(v, 1) for k, v in S[t]["components"].items() if ok(v)},
         "v": round(M[t]["vol"], 4), "b": round(M[t]["beta"], 3) if ok(M[t]["beta"]) else None,
         "dd": round(M[t]["maxdd"], 4), "y": dividend_yield(fund.get(t, {})),
         "e": expense_ratio(fund.get(t, {})) if kind[t] == "ETF" else None} for t in ranked]})
    write_json(hist_path, {t: LH[t] for t in LH if t in M})
    write_json(out / "macro.json", {"updated": now, **macro})
    write_json(out / "track.json", {"updated": now, **track_record(Path(a.track), M, S, px)})
    bt = backtest(px[[t for t in M]])
    if bt:
        write_json(out / "backtest.json", {"updated": now, **bt})
    print(f"Wrote {len(ranked)} ticker files to {out}")


if __name__ == "__main__":
    main()
