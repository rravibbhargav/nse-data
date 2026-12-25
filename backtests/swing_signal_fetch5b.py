#!/usr/bin/env python3
"""Second pass of the 2021-2024 price fetch: the symbols Yahoo rate-limited in
the first pass, fetched slowly. Branch 'swing-signal-backtest' only; not used by
the live SKT Swing Scanner. Output: backtests/data/old_prices2.csv.gz"""
import os, time
import pandas as pd
import yfinance as yf

OUT = os.path.join("backtests", "data")
START, END = "2021-01-01", "2024-09-05"
have = set(pd.read_csv(os.path.join(OUT, "old_prices.csv.gz"), usecols=["symbol"]).symbol)
cur = list(pd.read_csv(os.path.join(OUT, "nifty500_current.csv")).symbol)
dsy = pd.read_csv(os.path.join(OUT, "old_delivery.csv.gz"), usecols=["symbol"]).symbol.value_counts()
# current list first, then the most-traded others (by days present in 2021-24 delivery data)
want = [s for s in cur if s not in have] + [s for s in dsy.index if s not in have and s not in set(cur) and dsy[s] >= 120]
print("to fetch:", len(want), flush=True)


def grab(part):
    df = yf.download([x + ".NS" for x in part], start=START, end=END, interval="1d",
                     group_by="ticker", auto_adjust=False, threads=False, progress=False)
    rows, got = [], set()
    if df is None or df.empty:
        return rows, got
    for s in part:
        try:
            sub = df[s + ".NS"] if isinstance(df.columns, pd.MultiIndex) else df
        except KeyError:
            continue
        sub = sub.dropna(subset=["Close"])
        if sub.empty:
            continue
        x = sub[["Open", "High", "Low", "Close", "Volume"]].copy()
        x.columns = ["o", "h", "l", "c", "v"]
        x["symbol"] = s
        x.index = pd.to_datetime(x.index).tz_localize(None).normalize()
        x.index.name = "date"
        rows.append(x.reset_index()); got.add(s)
    return rows, got


rows, todo = [], list(want)
for rnd in range(4):
    miss = []
    for i in range(0, len(todo), 40):
        part = todo[i:i + 40]
        r, got = grab(part)
        rows += r
        miss += [s for s in part if s not in got]
        print(f"round {rnd} {min(i + 40, len(todo))}/{len(todo)} got {len(got)}", flush=True)
        time.sleep(25)
    if not miss:
        break
    todo = miss
    print("missing after round", rnd, len(miss), flush=True)
    time.sleep(120)
out = pd.concat(rows)
out.to_csv(os.path.join(OUT, "old_prices2.csv.gz"), index=False, float_format="%.4f")
print("fetched", out.symbol.nunique(), "symbols", len(out), "rows; still missing", len(todo), flush=True)
