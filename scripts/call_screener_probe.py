#!/usr/bin/env python3
"""One-off probe for the Call momentum screener: checks data formats only.
Prints market data shapes, never secrets."""
import csv, json, os, subprocess, time, base64, datetime as dt

TOK = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()
def _cid(t):
    try:
        p = t.split(".")[1]; p += "=" * (-len(p) % 4)
        return str(json.loads(base64.urlsafe_b64decode(p)).get("dhanClientId", ""))
    except Exception:
        return ""
CID = _cid(TOK)
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"

def curl(url, out, hdr=()):
    a = ["curl", "-s", "-m", "60", "-o", out, "-w", "%{http_code}", "-A", UA]
    for h in hdr: a += ["-H", h]
    r = subprocess.run(a + [url], capture_output=True, text=True, timeout=90)
    return r.stdout

def dhan(path, body):
    r = subprocess.run(["curl", "-s", "-m", "60", "-X", "POST", "https://api.dhan.co/v2" + path,
        "-H", "Content-Type: application/json", "-H", "Accept: application/json",
        "-H", f"access-token: {TOK}", "-H", f"client-id: {CID}",
        "--data-binary", json.dumps(body)], capture_output=True, text=True, timeout=90)
    try: return json.loads(r.stdout)
    except Exception: return {"raw": r.stdout[:300]}



base = ["open", "high", "low", "close", "strike", "spot"]
cases = [("13","OPTIDX","WEEK","1",base), ("13","OPTIDX","WEEK","1",base+["iv"]), ("13","OPTIDX","WEEK","1",base+["oi"]),
         ("13","OPTIDX","WEEK","1",base+["volume"]), ("13","OPTIDX","MONTH","1",base), ("2885","OPTSTK","MONTH","1",base),
         ("2885","OPTSTK","MONTH","1",base+["iv","oi","volume"]), ("2885","OPTSTK","MONTH","0",base)]
for frm, to in (("2026-12-15","2026-12-16"), ("2025-12-01","2025-12-02")):
    for sid, inst, flag, code, rd in cases:
        b = {"exchangeSegment": "NSE_FNO", "interval": "1", "securityId": sid, "instrument": inst,
             "expiryFlag": flag, "expiryCode": code, "strike": "ATM", "drvOptionType": "CALL",
             "requiredData": rd, "fromDate": frm, "toDate": to}
        d = dhan("/charts/rollingoption", b)
        ce = ((d or {}).get("data") or {}).get("ce") or {}
        print("RO", frm, sid, inst, flag, code, rd[6:], "n", len(ce.get("timestamp", []) or []),
              {k: (v[-1:] if isinstance(v, list) else v) for k, v in ce.items() if k != "timestamp"} if ce else str(d)[:140], flush=True)
        time.sleep(1)
