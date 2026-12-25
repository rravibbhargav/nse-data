#!/usr/bin/env python3
"""Option squeeze research, part 3 (needs DHAN_ACCESS_TOKEN). Research only, no Telegram, no orders.
15-min candles of live stock call options (29 Dec 2026 and 25 Jan 2027 expiries) listed in
data/sq_contracts.csv -> opt15m.csv.gz (ts,sym,exp,strike,o,h,l,c,v)
Usage: python3 scripts/sq_fetch_opt15.py OUTDIR
"""
import csv, datetime as dt, gzip, os, sys
sys.path.insert(0, os.path.dirname(__file__))
import call_screener as cs
from call_iv_history import fno_universe

out = sys.argv[1]; os.makedirs(out, exist_ok=True)
if not cs.TOK:
    sys.exit("no DHAN_ACCESS_TOKEN")
fno_universe()  # downloads the scrip master to /tmp/dhan_scrip.csv
want = {}
for r in csv.DictReader(open(os.path.join(os.path.dirname(__file__), "..", "data", "sq_contracts.csv"))):
    want[(r["sym"], r["exp"], float(r["strike"]))] = None
with open("/tmp/dhan_scrip.csv", newline="", encoding="utf-8", errors="ignore") as f:
    for r in csv.DictReader(f):
        if r.get("SEM_EXM_EXCH_ID") != "NSE" or r.get("SEM_INSTRUMENT_NAME") != "OPTSTK" or r.get("SEM_OPTION_TYPE") != "CE":
            continue
        k = (r["SEM_TRADING_SYMBOL"].split("-")[0].strip(), r.get("SEM_EXPIRY_DATE", "")[:10], float(r.get("SEM_STRIKE_PRICE") or 0))
        if k in want:
            want[k] = r["SEM_SMST_SECURITY_ID"]
found = {k: v for k, v in want.items() if v}
print("contracts", len(want), "found in scrip master", len(found), flush=True)
end = dt.date(2026, 12, 24)
n_rows = 0
with gzip.open(f"{out}/opt15m.csv.gz", "wt", newline="") as fh:
    w = csv.writer(fh); w.writerow(["ts", "sym", "exp", "strike", "o", "h", "l", "c", "v"])
    for i, ((sym, exp, k), sid) in enumerate(found.items()):
        frm = max(dt.date.fromisoformat(exp) - dt.timedelta(days=95), end - dt.timedelta(days=88))
        for x in cs.intraday(sid, "NSE_FNO", "OPTSTK", frm, end + dt.timedelta(days=1), interval="15"):
            if x["t"].date() <= end:
                w.writerow([x["t"].strftime("%Y-%m-%d %H:%M"), sym, exp, k, x["o"], x["h"], x["l"], x["c"], int(x["v"])]); n_rows += 1
        if i % 200 == 0:
            print(i, sym, exp, k, "rows so far", n_rows, flush=True)
print("done rows", n_rows)
