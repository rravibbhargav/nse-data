#!/usr/bin/env python3
"""Option squeeze research, part 2 (needs DHAN_ACCESS_TOKEN). Research only, no Telegram, no orders.
1. 15-min candles of every F&O stock, Jan 2025 -> 24 Dec 2026  -> eq15m_YYYY.csv.gz
2. 15-min candles of the live LAURUSLABS 29 Dec 2026 2800 CE   -> laurus_2800ce_15m.csv
3. Probe: how far from ATM Dhan's past (rolling) stock-option data goes -> rolling_probe.json
Usage: python3 scripts/sq_fetch_15m.py OUTDIR
"""
import csv, datetime as dt, gzip, json, os, sys, time
sys.path.insert(0, os.path.dirname(__file__))
import call_screener as cs
from call_iv_history import fno_universe

out = sys.argv[1]; os.makedirs(out, exist_ok=True)
if not cs.TOK:
    sys.exit("no DHAN_ACCESS_TOKEN")
uni = fno_universe()
print("F&O stocks", len(uni), flush=True)

# 2 + 3 first (small)
p = "/tmp/dhan_scrip.csv"
sid = None
with open(p, newline="", encoding="utf-8", errors="ignore") as f:
    for r in csv.DictReader(f):
        if (r.get("SEM_EXM_EXCH_ID") == "NSE" and r.get("SEM_INSTRUMENT_NAME") == "OPTSTK"
                and r.get("SEM_TRADING_SYMBOL", "").startswith("LAURUSLABS-")
                and r.get("SEM_OPTION_TYPE") == "CE" and float(r.get("SEM_STRIKE_PRICE") or 0) == 2800
                and r.get("SEM_EXPIRY_DATE", "").startswith("2026-12-29")):
            sid = r["SEM_SMST_SECURITY_ID"]; print("laurus 2800CE sid", sid, r["SEM_TRADING_SYMBOL"])
if sid:
    bars = cs.intraday(sid, "NSE_FNO", "OPTSTK", dt.date(2026, 11, 20), dt.date(2026, 12, 25), interval="15")
    with open(f"{out}/laurus_2800ce_15m.csv", "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(["ts", "o", "h", "l", "c", "v"])
        for b in bars:
            w.writerow([b["t"].strftime("%Y-%m-%d %H:%M"), b["o"], b["h"], b["l"], b["c"], b["v"]])
    print("laurus option bars", len(bars))
probe = {}
for rel in ["ATM+3", "ATM+5", "ATM+8", "ATM+10"]:
    d = cs.dhan("/charts/rollingoption", {"exchangeSegment": "NSE_FNO", "interval": "15",
                "securityId": uni.get("LAURUSLABS", ""), "instrument": "OPTSTK", "expiryFlag": "MONTH",
                "expiryCode": "1", "strike": rel, "drvOptionType": "CALL",
                "requiredData": ["close", "strike", "spot"], "fromDate": "2026-11-02", "toDate": "2026-11-20"}, tries=2)
    ce = ((d or {}).get("data") or {}).get("ce") or {}
    probe[rel] = dict(bars=len(ce.get("close") or []), strikes=sorted(set((ce.get("strike") or [])))[:6],
                      err=None if ce else str(d)[:150])
    time.sleep(0.5)
json.dump(probe, open(f"{out}/rolling_probe.json", "w"), indent=1)
print("probe", probe, flush=True)

# 1. stock 15-min
rows = {2025: [], 2026: []}
start, end = dt.date(2025, 1, 1), dt.date(2026, 12, 24)
for n, (sym, s) in enumerate(uni.items()):
    a = start
    while a <= end:
        b = min(a + dt.timedelta(days=85), end)
        for x in cs.intraday(s, "NSE_EQ", "EQUITY", a, b + dt.timedelta(days=1), interval="15"):
            if x["t"].date() <= end and x["t"].year in rows:
                rows[x["t"].year].append([x["t"].strftime("%Y-%m-%d %H:%M"), sym, x["o"], x["h"], x["l"], x["c"], int(x["v"])])
        a = b + dt.timedelta(days=1)
    if n % 20 == 0:
        print(n, sym, sum(len(v) for v in rows.values()), flush=True)
for y, r in rows.items():
    with gzip.open(f"{out}/eq15m_{y}.csv.gz", "wt", newline="") as fh:
        w = csv.writer(fh); w.writerow(["ts", "sym", "o", "h", "l", "c", "v"]); w.writerows(r)
print("done")
