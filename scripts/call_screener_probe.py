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




base = ["open", "high", "low", "close", "iv", "strike", "spot"]
for iv, frm, to in (("1","2026-12-08","2026-12-13"), ("5","2026-12-08","2026-12-13"), ("60","2026-12-08","2026-12-13"),
                    ("60","2026-11-18","2026-12-18"), ("15","2026-12-15","2026-12-16"), ("60","2026-12-15","2026-12-16"),
                    ("1","2026-12-15","2026-12-20"), ("1","2026-11-20","2026-12-19"), ("1","2026-12-01","2026-12-10")):
    b = {"exchangeSegment": "NSE_FNO", "interval": iv, "securityId": "2885", "instrument": "OPTSTK",
         "expiryFlag": "MONTH", "expiryCode": "1", "strike": "ATM", "drvOptionType": "CALL",
         "requiredData": base, "fromDate": frm, "toDate": to}
    d = dhan("/charts/rollingoption", b)
    ce = ((d or {}).get("data") or {}).get("ce") or {}
    ts = ce.get("timestamp") or []
    print("RO", iv, frm, to, "n", len(ts), "days", len({dt.datetime.utcfromtimestamp(t).date() for t in ts}), "" if ce else str(d)[:120], flush=True)
    time.sleep(1)
