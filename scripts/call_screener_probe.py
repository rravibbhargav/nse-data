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

print("== scrip master")
p = "/tmp/scrip.csv"
print(curl("https://images.dhan.co/api-data/api-scrip-master.csv", p))
with open(p, newline="", encoding="utf-8", errors="ignore") as f:
    rd = csv.DictReader(f); print(rd.fieldnames)
    und = set(); shown = 0; eq = {}
    for r in rd:
        if r.get("SEM_INSTRUMENT_NAME") == "OPTSTK":
            if shown < 2: print(r); shown += 1
            und.add(r.get("SEM_TRADING_SYMBOL", "").split("-")[0])
        if r.get("SEM_EXM_EXCH_ID") == "NSE" and r.get("SEM_SEGMENT") == "E" and r.get("SEM_SERIES") == "EQ":
            eq[r["SEM_TRADING_SYMBOL"]] = r["SEM_SMST_SECURITY_ID"]
    print("OPTSTK underlyings", len(und), sorted(und)[:15])
    print("RELIANCE id", eq.get("RELIANCE"), "HDFCBANK", eq.get("HDFCBANK"))

print("== NSE archive files")
names = ["ind_niftybanklist.csv", "ind_niftyfinancelist.csv", "ind_niftyitlist.csv", "ind_niftypharmalist.csv",
         "ind_niftyautolist.csv", "ind_niftyfmcglist.csv", "ind_niftymetallist.csv", "ind_niftyrealtylist.csv",
         "ind_niftyenergylist.csv", "ind_niftymedialist.csv", "ind_niftypsubanklist.csv",
         "ind_nifty_privatebanklist.csv", "ind_niftyprivatebanklist.csv", "ind_niftyconsumerdurableslist.csv",
         "ind_niftyoilgaslist.csv", "ind_niftyhealthcarelist.csv", "ind_niftyhealthcareindexlist.csv"]
for n in names:
    code = curl("https://nsearchives.nseindia.com/content/indices/" + n, "/tmp/x.csv", ["Referer: https://www.nseindia.com/"])
    rows = sum(1 for _ in open("/tmp/x.csv", errors="ignore")) if os.path.exists("/tmp/x.csv") else 0
    print(n, code, rows); time.sleep(0.5)
code = curl("https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_18122026.csv", "/tmp/b.csv", ["Referer: https://www.nseindia.com/"])
print("bhav", code); print(open("/tmp/b.csv", errors="ignore").read(400))

print("== quote")
sid = int(eq.get("RELIANCE", 2885))
d = dhan("/marketfeed/quote", {"NSE_EQ": [sid], "IDX_I": [13]})
print(json.dumps(d)[:1500])

print("== expiry list / option chain")
for seg in ("NSE_FNO", "NSE_EQ", "IDX_I"):
    d = dhan("/optionchain/expirylist", {"UnderlyingScrip": sid, "UnderlyingSeg": seg})
    print(seg, str(d)[:300]); time.sleep(3.5)
    if isinstance(d, dict) and d.get("data"):
        exp = d["data"][0]
        oc = dhan("/optionchain", {"UnderlyingScrip": sid, "UnderlyingSeg": seg, "Expiry": exp})
        data = (oc or {}).get("data") or {}
        print("last_price", data.get("last_price"), "nstrikes", len(data.get("oc") or {}))
        oc_ = data.get("oc") or {}
        ks = sorted(oc_, key=lambda k: abs(float(k) - float(data.get("last_price") or 0)))[:1]
        for k in ks: print(k, json.dumps(oc_[k])[:1500])
        break

print("== rolling option (stock)")
today = dt.date.today()
for flag in ("MONTH",):
    b = {"exchangeSegment": "NSE_FNO", "interval": "60", "securityId": str(sid), "instrument": "OPTSTK",
         "expiryFlag": flag, "expiryCode": 1, "strike": "ATM", "drvOptionType": "CALL",
         "requiredData": ["close", "iv", "oi", "volume", "strike", "spot"],
         "fromDate": str(today - dt.timedelta(days=28)), "toDate": str(today)}
    d = dhan("/charts/rollingoption", b)
    ce = ((d or {}).get("data") or {}).get("ce") or {}
    print(flag, "keys", list(ce.keys()), "n", len(ce.get("timestamp", [])), str(d)[:300] if not ce else "")
    if ce:
        print("iv tail", ce.get("iv", [])[-5:], "oi tail", ce.get("oi", [])[-3:])
    b["fromDate"] = "2025-12-01"; b["toDate"] = "2025-12-29"
    d = dhan("/charts/rollingoption", b)
    ce = ((d or {}).get("data") or {}).get("ce") or {}
    print("year-ago n", len(ce.get("timestamp", [])), "iv sample", ce.get("iv", [])[:3])

print("== intraday 5m, 30 days")
d = dhan("/charts/intraday", {"securityId": str(sid), "exchangeSegment": "NSE_EQ", "instrument": "EQUITY",
                               "interval": "5", "fromDate": str(today - dt.timedelta(days=40)), "toDate": str(today)})
ts = d.get("timestamp", []) if isinstance(d, dict) else []
print("bars", len(ts), "days", len({dt.datetime.utcfromtimestamp(t).date() for t in ts}), str(d)[:200] if not ts else "")
d = dhan("/charts/historical", {"securityId": str(sid), "exchangeSegment": "NSE_EQ", "instrument": "EQUITY",
                                 "expiryCode": 0, "fromDate": str(today - dt.timedelta(days=60)), "toDate": str(today)})
print("daily keys", list(d.keys())[:8] if isinstance(d, dict) else d, "n", len((d or {}).get("timestamp", [])))
d = dhan("/charts/historical", {"securityId": "13", "exchangeSegment": "IDX_I", "instrument": "INDEX",
                                 "expiryCode": 0, "fromDate": str(today - dt.timedelta(days=60)), "toDate": str(today)})
print("nifty daily n", len((d or {}).get("timestamp", [])), str(d)[:200])

print("== results calendar")
code = curl("https://api.bseindia.com/BseIndiaAPI/api/Corpforthresults/w", "/tmp/r.json",
            ["Referer: https://www.bseindia.com/", "Origin: https://www.bseindia.com", "Accept: application/json"])
print("bse", code, open("/tmp/r.json", errors="ignore").read(500) if os.path.exists("/tmp/r.json") else "")
code = curl("https://www.nseindia.com/api/event-calendar", "/tmp/e.json", ["Referer: https://www.nseindia.com/"])
print("nse", code, open("/tmp/e.json", errors="ignore").read(300) if os.path.exists("/tmp/e.json") else "")
