#!/usr/bin/env python3
"""One-off research fetch for the RRG 'Improving sector' backtest (Dec 2026).
Runs only on the rrg-improving-backtest branch. No Telegram, no orders, does not
touch the live sector_rrg.py / sector-rrg.yml.

Downloads NSE ind_close_all_DDMMYYYY.csv for every weekday from START to END and keeps
open/close/PE/PB for Nifty 50 + the 15 sectoral indices used by sector_rrg.py.
Also downloads current constituent lists of those indices (for stock mapping).
Output: backtests/rrg/data/index_daily.csv.gz, constituents.csv, fetch_log.json
"""
import csv, datetime as dt, gzip, io, json, os, subprocess, time
from concurrent.futures import ThreadPoolExecutor

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"
ARC = "https://nsearchives.nseindia.com/content/indices/"
OUT = "backtests/rrg/data"
START, END = dt.date(2019, 1, 1), dt.date(2026, 12, 26)
KEEP = {"NIFTY 50", "NIFTY BANK", "NIFTY FINANCIAL SERVICES", "NIFTY IT", "NIFTY PHARMA",
        "NIFTY AUTO", "NIFTY FMCG", "NIFTY METAL", "NIFTY REALTY", "NIFTY ENERGY", "NIFTY MEDIA",
        "NIFTY PSU BANK", "NIFTY PRIVATE BANK", "NIFTY CONSUMER DURABLES", "NIFTY OIL & GAS",
        "NIFTY HEALTHCARE INDEX", "NIFTY 500"}
LISTS = {  # index -> candidate list file names
    "NIFTY BANK": ["ind_niftybanklist.csv"],
    "NIFTY FINANCIAL SERVICES": ["ind_niftyfinancelist.csv", "ind_niftyfinancialserviceslist.csv"],
    "NIFTY IT": ["ind_niftyitlist.csv"],
    "NIFTY PHARMA": ["ind_niftypharmalist.csv"],
    "NIFTY AUTO": ["ind_niftyautolist.csv"],
    "NIFTY FMCG": ["ind_niftyfmcglist.csv"],
    "NIFTY METAL": ["ind_niftymetallist.csv"],
    "NIFTY REALTY": ["ind_niftyrealtylist.csv"],
    "NIFTY ENERGY": ["ind_niftyenergylist.csv"],
    "NIFTY MEDIA": ["ind_niftymedialist.csv"],
    "NIFTY PSU BANK": ["ind_niftypsubanklist.csv"],
    "NIFTY PRIVATE BANK": ["ind_nifty_privatebanklist.csv", "ind_niftyprivatebanklist.csv"],
    "NIFTY CONSUMER DURABLES": ["ind_niftyconsumerdurableslist.csv"],
    "NIFTY OIL & GAS": ["ind_niftyoilgaslist.csv", "ind_niftyoil&gaslist.csv"],
    "NIFTY HEALTHCARE INDEX": ["ind_niftyhealthcarelist.csv", "ind_niftyhealthcareindexlist.csv"],
    "NIFTY 500": ["ind_nifty500list.csv"],
}


def get(url):
    for i in range(4):
        r = subprocess.run(["curl", "-s", "-m", "40", "-A", UA, "-H", "Referer: https://www.nseindia.com/",
                            "-w", "\n__S__%{http_code}", url], capture_output=True, timeout=60)
        out = r.stdout
        if b"\n__S__" in out:
            body, st = out.rsplit(b"\n__S__", 1)
            st = st.strip().decode()
            if st == "200" and len(body) > 200:
                return body.decode("utf-8", "replace")
            if st == "404":
                return None
        time.sleep(2 + 3 * i)
    return "ERR"


def num(x):
    x = (x or "").replace(",", "").strip()
    try:
        return float(x)
    except Exception:
        return ""


def day(d):
    t = get(f"{ARC}ind_close_all_{d:%d%m%Y}.csv")
    if t is None or t == "ERR":
        return d, t, []
    rows = []
    for r in csv.DictReader(io.StringIO(t)):
        r = {(k or "").strip(): v for k, v in r.items()}
        n = (r.get("Index Name") or "").strip().upper()
        if n in KEEP:
            rows.append([d.isoformat(), n, num(r.get("Open Index Value")), num(r.get("Closing Index Value")),
                         num(r.get("P/E")), num(r.get("P/B"))])
    return d, "ok", rows


def main():
    os.makedirs(OUT, exist_ok=True)
    days = []
    d = START
    while d <= END:
        if d.weekday() < 5:
            days.append(d)
        d += dt.timedelta(days=1)
    allrows, logd = [], {"ok": 0, "missing": 0, "err": []}
    with ThreadPoolExecutor(8) as ex:
        for i, (d, st, rows) in enumerate(ex.map(day, days)):
            if st == "ok" and rows:
                logd["ok"] += 1
                allrows += rows
            elif st == "ERR":
                logd["err"].append(d.isoformat())
            else:
                logd["missing"] += 1
            if i % 200 == 0:
                print(i, d, st, flush=True)
    # retry errors once, slowly
    for ds in list(logd["err"]):
        d, st, rows = day(dt.date.fromisoformat(ds))
        if st == "ok" and rows:
            logd["err"].remove(ds); logd["ok"] += 1; allrows += rows
    allrows.sort()
    with gzip.open(f"{OUT}/index_daily.csv.gz", "wt", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "index", "open", "close", "pe", "pb"])
        w.writerows(allrows)
    cons = []
    for idx, names in LISTS.items():
        got = False
        for nm in names:
            t = get(ARC + nm)
            if t and t != "ERR" and "Symbol" in t.splitlines()[0]:
                for r in csv.DictReader(io.StringIO(t)):
                    r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
                    cons.append([idx, r.get("Symbol"), r.get("Industry", "")])
                got = True
                break
        logd.setdefault("lists", {})[idx] = got
    with open(f"{OUT}/constituents.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["index", "symbol", "industry"])
        w.writerows(cons)
    json.dump(logd, open(f"{OUT}/fetch_log.json", "w"), indent=1)
    print(json.dumps({k: (v if k != "err" else len(v)) for k, v in logd.items()}))


if __name__ == "__main__":
    main()
