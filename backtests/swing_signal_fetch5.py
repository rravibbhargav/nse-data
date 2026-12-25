#!/usr/bin/env python3
"""Older history (2021-01 to 2024-09) for the one-off swing signal backtest,
so the RS + delivery signal can be checked over 5 years.
Branch 'swing-signal-backtest' only; not used by the live SKT Swing Scanner.
Output (new files, the 2024-09+ files stay as they are):
  backtests/data/old_prices.csv.gz    daily OHLCV, all EQ/BE symbols (yfinance)
  backtests/data/old_nifty50.csv      Nifty 50
  backtests/data/old_delivery.csv.gz  delivery % per symbol per day (NSE sec_bhavdata_full)
"""
import csv, io, os, sys, time
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import pandas as pd
import yfinance as yf
from swing_scanner import curl_get

OUT = os.path.join("backtests", "data")
START, END = "2021-01-01", "2024-09-05"


def log(*a):
    print(*a, flush=True)


def symbols():
    s = set(pd.read_csv(os.path.join(OUT, "nifty500_current.csv"))["symbol"])
    t = curl_get("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv")
    if t:
        for r in csv.DictReader(io.StringIO(t)):
            r = {k.strip(): (v or "").strip() for k, v in r.items()}
            if r.get("SERIES") in ("EQ", "BE"):
                s.add(r["SYMBOL"])
    return sorted(s)


def prices(syms):
    rows = []
    for i in range(0, len(syms), 100):
        part = [x + ".NS" for x in syms[i:i + 100]]
        df = None
        for _ in range(3):
            try:
                df = yf.download(part, start=START, end=END, interval="1d", group_by="ticker",
                                 auto_adjust=False, threads=True, progress=False)
                break
            except Exception as e:
                log("err", e); time.sleep(10)
        if df is None or df.empty:
            continue
        for t in part:
            try:
                sub = df[t] if isinstance(df.columns, pd.MultiIndex) else df
            except KeyError:
                continue
            sub = sub.dropna(subset=["Close"])
            if sub.empty:
                continue
            s = sub[["Open", "High", "Low", "Close", "Volume"]].copy()
            s.columns = ["o", "h", "l", "c", "v"]
            s["symbol"] = t[:-3]
            s.index = pd.to_datetime(s.index).tz_localize(None).normalize()
            s.index.name = "date"
            rows.append(s.reset_index())
        log(f"prices {min(i + 100, len(syms))}/{len(syms)}")
    out = pd.concat(rows)
    out.to_csv(os.path.join(OUT, "old_prices.csv.gz"), index=False, float_format="%.4f")
    log("prices:", out.symbol.nunique(), "symbols", len(out), "rows")


def nifty():
    d = yf.download("^NSEI", start=START, end=END, interval="1d", auto_adjust=False, progress=False)
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    d = d[["Open", "High", "Low", "Close"]]
    d.columns = ["o", "h", "l", "c"]
    d.index = pd.to_datetime(d.index).tz_localize(None).normalize()
    d.index.name = "date"
    d.to_csv(os.path.join(OUT, "old_nifty50.csv"), float_format="%.2f")
    log("nifty", len(d))


def deliv_day(d):
    t = curl_get(f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv",
                 retries=2, delay=1)
    if not t:
        return []
    out = []
    for r in csv.DictReader(io.StringIO(t)):
        r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
        if r.get("SERIES") not in ("EQ", "BE"):
            continue
        try:
            out.append((d, r["SYMBOL"], float(r["DELIV_PER"])))
        except (KeyError, ValueError):
            pass
    return out


def delivery():
    days = list(pd.bdate_range(START, "2024-08-31").date)
    rows = []
    with ThreadPoolExecutor(4) as ex:
        for i, res in enumerate(ex.map(deliv_day, days)):
            rows += res
            if i % 100 == 0:
                log("delivery", i, len(days), len(rows))
    df = pd.DataFrame(rows, columns=["date", "symbol", "deliv_per"])
    df.to_csv(os.path.join(OUT, "old_delivery.csv.gz"), index=False)
    log("delivery days:", df.date.nunique(), "rows:", len(df))


if __name__ == "__main__":
    nifty()
    prices(symbols())
    delivery()
