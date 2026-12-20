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


import itertools
today = dt.date.today()
for sid, inst in ((2885, "OPTSTK"), (13, "OPTIDX")):
    for interval, code, rng in itertools.product(("1", "60"), ("1", 1), (1, 25)):
        b = {"exchangeSegment": "NSE_FNO", "interval": interval, "securityId": str(sid), "instrument": inst,
             "expiryFlag": "MONTH", "expiryCode": code, "strike": "ATM", "drvOptionType": "CALL",
             "requiredData": ["close", "iv", "oi", "volume", "strike", "spot"],
             "fromDate": str(today - dt.timedelta(days=rng + 2)), "toDate": str(today - dt.timedelta(days=1))}
        d = dhan("/charts/rollingoption", b)
        ce = ((d or {}).get("data") or {}).get("ce") or {}
        print(sid, inst, interval, repr(code), rng, "n", len(ce.get("timestamp", []) or []),
              "iv", (ce.get("iv") or [])[-2:], "" if ce else str(d)[:160], flush=True)
        time.sleep(1)
b = {"exchangeSegment": "NSE_FNO", "interval": "60", "securityId": "2885", "instrument": "OPTSTK",
     "expiryFlag": "MONTH", "expiryCode": 1, "strike": "ATM", "drvOptionType": "CALL",
     "requiredData": ["close", "iv", "oi", "volume", "strike", "spot"],
     "fromDate": "2025-12-01", "toDate": "2025-12-26"}
for code in (1, "1", 0):
    b["expiryCode"] = code
    d = dhan("/charts/rollingoption", b); ce = ((d or {}).get("data") or {}).get("ce") or {}
    print("yearago", repr(code), "n", len(ce.get("timestamp", []) or []), (ce.get("iv") or [])[:3], "" if ce else str(d)[:160])
