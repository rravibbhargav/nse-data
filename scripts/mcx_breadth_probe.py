#!/usr/bin/env python3
"""Probe what 5-min MCX Crude/NG futures history Dhan gives (for the 1-year breadth backtest).
Writes data/mcx_breadth_probe.json. Read-only API calls."""
import csv, json, os, sys, time
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(__file__))
import mcx_ha_bb_paper as m

out = {"run": datetime.utcnow().isoformat(), "tests": []}
# token check
d = m.dhan("/marketfeed/ltp", {"MCX_COMM": [576264]})
out["token_ok"] = bool(d) and not m.AUTH_FAIL
out["last_err"] = m.LAST_ERR

# scrip master rows for crude / NG (all instrument types incl. index)
path = "/tmp/mcx_scrip.csv"
os.system(f"curl -s -L -m 180 -o {path} https://images.dhan.co/api-data/api-scrip-master.csv")
rows = list(csv.DictReader(open(path, newline="", encoding="utf-8", errors="replace")))
hit = []
for r in rows:
    if r.get("SEM_EXM_EXCH_ID") != "MCX":
        continue
    ts = (r.get("SEM_TRADING_SYMBOL") or "").upper()
    if any(k in ts for k in ("CRUDE", "NATURALGAS", "NATGAS")) and r.get("SEM_INSTRUMENT_NAME") != "OPTFUT":
        hit.append({k: r.get(k) for k in ("SEM_SMST_SECURITY_ID", "SEM_INSTRUMENT_NAME", "SEM_TRADING_SYMBOL", "SEM_EXPIRY_DATE", "SEM_LOT_UNITS")})
out["scrip_rows"] = hit
idx = [r for r in rows if r.get("SEM_EXM_EXCH_ID") == "MCX" and (r.get("SEM_INSTRUMENT_NAME") or "").upper().startswith("INDEX")]
out["mcx_index_rows"] = [{k: r.get(k) for k in ("SEM_SMST_SECURITY_ID", "SEM_INSTRUMENT_NAME", "SEM_TRADING_SYMBOL")} for r in idx][:60]

def intraday(sid, ins, frm, to):
    d = m.dhan("/charts/intraday", {"securityId": str(sid), "exchangeSegment": "MCX_COMM", "instrument": ins,
                                    "interval": "5", "oi": False, "fromDate": frm + " 09:00:00", "toDate": to + " 23:59:00"})
    time.sleep(1.2)
    ts = (d or {}).get("timestamp") or []
    vol = (d or {}).get("volume") or []
    return dict(n=len(ts), first=str(datetime.utcfromtimestamp(ts[0])) if ts else None,
                last=str(datetime.utcfromtimestamp(ts[-1])) if ts else None, volsum=sum(vol) if vol else 0, err=m.LAST_ERR if not ts else "")

today = datetime.utcnow().date()
wins = [(today - timedelta(days=89 * (i + 1)), today - timedelta(days=89 * i)) for i in range(5)]
for r in hit:
    if r["SEM_INSTRUMENT_NAME"] != "FUTCOM":
        continue
    for a, b in wins[:3]:
        out["tests"].append(dict(sym=r["SEM_TRADING_SYMBOL"], sid=r["SEM_SMST_SECURITY_ID"], win=f"{a}..{b}",
                                 **intraday(r["SEM_SMST_SECURITY_ID"], "FUTCOM", str(a), str(b))))
for r in out["mcx_index_rows"]:
    if any(k in (r["SEM_TRADING_SYMBOL"] or "").upper() for k in ("CRUDE", "NATGAS", "ENRG", "COMDEX")):
        a, b = wins[3]
        out["tests"].append(dict(sym=r["SEM_TRADING_SYMBOL"], sid=r["SEM_SMST_SECURITY_ID"], win=f"{a}..{b}",
                                 **intraday(r["SEM_SMST_SECURITY_ID"], "INDEX", str(a), str(b))))
# daily continuous via expiryCode
for sid in ("576264", "578249"):
    d = m.dhan("/charts/historical", {"securityId": sid, "exchangeSegment": "MCX_COMM", "instrument": "FUTCOM",
                                      "expiryCode": 0, "oi": False, "fromDate": str(today - timedelta(days=370)), "toDate": str(today)})
    ts = (d or {}).get("timestamp") or []
    out["tests"].append(dict(sym="daily expiryCode0", sid=sid, n=len(ts), first=str(datetime.utcfromtimestamp(ts[0])) if ts else None, err=m.LAST_ERR if not ts else ""))
os.makedirs("data", exist_ok=True)
json.dump(out, open("data/mcx_breadth_probe.json", "w"), indent=1)
print(json.dumps(out, indent=1)[:6000])
