#!/usr/bin/env python3
"""Extra data for the one-off swing signal backtest (branch only, not the live scanner):
  * daily closes of NSE indices (ind_close_all) -> sector RRG, point in time
  * daily delivery % for every EQ stock (sec_bhavdata_full)
Output: backtests/data/index_closes.csv.gz, backtests/data/delivery.csv.gz"""
import csv, io, os, sys, time, datetime as dt
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
from swing_scanner import curl_get
import pandas as pd

OUT = os.path.join("backtests", "data")
A = "https://nsearchives.nseindia.com"
days = [d for d in pd.bdate_range("2024-09-01", dt.date.today()).date]


def idx_day(d):
    t = curl_get(f"{A}/content/indices/ind_close_all_{d:%d%m%Y}.csv", retries=2, delay=1)
    if not t:
        return []
    out = []
    for r in csv.DictReader(io.StringIO(t)):
        n = (r.get("Index Name") or "").strip().upper()
        v = (r.get("Closing Index Value") or "").replace(",", "").strip()
        try:
            out.append((d, n, float(v)))
        except ValueError:
            pass
    return out


def deliv_day(d):
    t = curl_get(f"{A}/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv", retries=2, delay=1)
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


def grab(fn, name, cols):
    rows = []
    with ThreadPoolExecutor(4) as ex:
        for i, res in enumerate(ex.map(fn, days)):
            rows += res
            if i % 50 == 0:
                print(name, i, len(days), len(rows), flush=True)
    df = pd.DataFrame(rows, columns=cols)
    df.to_csv(os.path.join(OUT, f"{name}.csv.gz"), index=False)
    print(name, "days with data:", df.date.nunique(), "rows:", len(df), flush=True)


grab(idx_day, "index_closes", ["date", "index", "close"])
grab(deliv_day, "delivery", ["date", "symbol", "deliv_per"])
