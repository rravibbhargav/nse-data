#!/usr/bin/env python3
"""Find expired MCX CRUDEOIL / NATURALGAS futures security ids (Dhan only lists live ones).
Scans an id range with Dhan's daily history and keeps ids whose daily closes match the
continuous (expiryCode 0) crude / NG daily series on the same dates. Read-only API calls.
usage: mcx_breadth_scan.py START END   -> appends hits to data/mcx_breadth_ids.json"""
import json, os, sys, time
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(__file__))
import mcx_ha_bb_paper as m

a, b = int(sys.argv[1]), int(sys.argv[2])
today = datetime.utcnow().date()
frm, to = str(today - timedelta(days=400)), str(today)

def daily(sid, exp=None):
    body = {"securityId": str(sid), "exchangeSegment": "MCX_COMM", "instrument": "FUTCOM", "oi": False,
            "fromDate": frm, "toDate": to}
    if exp is not None:
        body["expiryCode"] = exp
    d = m.dhan("/charts/historical", body, retries=1)
    if not d or not d.get("timestamp"):
        return {}
    return {datetime.utcfromtimestamp(t + 19800).date().isoformat(): (c, v) for t, c, v in zip(d["timestamp"], d["close"], d.get("volume") or [0] * len(d["close"]))}

ref = {"CRUDEOIL": daily(576264, 0), "NATURALGAS": daily(578249, 0)}
time.sleep(0.3)
path = "data/mcx_breadth_ids.json"
hits = json.load(open(path)) if os.path.exists(path) else {"scanned": [], "ids": {}}
t0 = time.time()
for sid in range(a, b + 1):
    if time.time() - t0 > 5.3 * 3600:
        break
    s = daily(sid)
    time.sleep(0.21)
    if len(s) < 5:
        continue
    for name, r in ref.items():
        common = [d for d in s if d in r and r[d][0]]
        if len(common) < 5:
            continue
        close = sum(abs(s[d][0] / r[d][0] - 1) < 0.06 for d in common) / len(common)
        if close > 0.8:
            hits["ids"][str(sid)] = dict(sym=name, first=min(s), last=max(s), days=len(s),
                                         vol=sum(v for _, v in s.values()))
            print("HIT", sid, hits["ids"][str(sid)], flush=True)
    last = sid
hits["scanned"].append([a, last if 'last' in dir() else a])
hits["ref_days"] = {k: len(v) for k, v in ref.items()}
json.dump(hits, open(path, "w"), indent=1)
print("done", a, b)
