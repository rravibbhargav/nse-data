#!/usr/bin/env python3
"""
Data fetch for the one-off swing SIGNAL backtest (Dec 2026).
Not used by the live SKT Swing Scanner; runs only on the
'swing-signal-backtest' branch. Downloads ~2.3 years of daily OHLCV
(yfinance, split-adjusted, not dividend-adjusted) for:
  * the current Nifty 500 list
  * every NSE EQ-series stock (for a survivorship-bias check)
  * Nifty 50 index
Output: backtests/data/*.csv.gz
"""
import csv, io, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import pandas as pd
import yfinance as yf
from swing_scanner import curl_get   # read-only reuse of the helper

OUT = os.path.join("backtests", "data")
START = "2024-09-01"
os.makedirs(OUT, exist_ok=True)


def log(*a):
    print(*a, flush=True)


def n500_list():
    t = curl_get("https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv")
    if not (t and "Symbol" in t.splitlines()[0]):
        t = open("data/nifty500.csv", encoding="utf-8").read()
        log("Nifty 500: using repo cache")
    return [r["Symbol"].strip() for r in csv.DictReader(io.StringIO(t)) if r.get("Symbol")]


def eq_list():
    t = curl_get("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv")
    if not t:
        log("EQUITY_L download failed")
        return []
    rows = list(csv.DictReader(io.StringIO(t)))
    out = []
    for r in rows:
        r = {k.strip(): (v or "").strip() for k, v in r.items()}
        if r.get("SERIES") in ("EQ", "BE"):
            out.append(r["SYMBOL"])
    return out


def fetch(symbols, name):
    rows = []
    for i in range(0, len(symbols), 100):
        part = [s + ".NS" for s in symbols[i:i + 100]]
        df = None
        for _ in range(3):
            try:
                df = yf.download(part, start=START, interval="1d", group_by="ticker",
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
        log(f"{name}: {min(i + 100, len(symbols))}/{len(symbols)}")
    out = pd.concat(rows) if rows else pd.DataFrame()
    out.to_csv(os.path.join(OUT, f"{name}.csv.gz"), index=False, float_format="%.4f")
    log(f"{name}: {out['symbol'].nunique() if len(out) else 0} symbols, {len(out)} rows")


def main():
    n5 = n500_list()
    log("Nifty 500 symbols:", len(n5))
    pd.Series(n5, name="symbol").to_csv(os.path.join(OUT, "nifty500_current.csv"), index=False)
    fetch(n5, "n500_prices")
    eq = [s for s in eq_list() if s not in set(n5)]
    log("other EQ/BE symbols:", len(eq))
    fetch(eq, "other_eq_prices")
    for sym, nm in (("^NSEI", "nifty50"), ("^CRSLDX", "nifty500_index")):
        try:
            d = yf.download(sym, start=START, interval="1d", auto_adjust=False, progress=False)
            if isinstance(d.columns, pd.MultiIndex):
                d.columns = d.columns.get_level_values(0)
            d = d[["Open", "High", "Low", "Close"]]
            d.columns = ["o", "h", "l", "c"]
            d.index = pd.to_datetime(d.index).tz_localize(None).normalize()
            d.index.name = "date"
            d.to_csv(os.path.join(OUT, f"{nm}.csv"), float_format="%.2f")
            log(nm, len(d))
        except Exception as e:
            log(nm, "failed", e)


if __name__ == "__main__":
    main()
