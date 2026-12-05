"""Fetch Dhan rolling-option 1-min data for a few specific days (NIFTY, ATM-3..ATM+3, CE+PE).
Env: DHAN_ACCESS_TOKEN, DAYS="2026-12-03,2026-12-04"
Output: data/nifty_rolling_1m_extra.csv  (same columns as nifty_rolling_1m.csv.gz)"""
import os, json, base64, time, csv, subprocess, datetime as dt
TOK = os.environ.get("DHAN_ACCESS_TOKEN", "")
def cid(t):
    try:
        p = t.split(".")[1]; p += "=" * (-len(p) % 4)
        return str(json.loads(base64.urlsafe_b64decode(p)).get("dhanClientId", ""))
    except Exception:
        return ""
CID = os.environ.get("DHAN_CLIENT_ID", "") or cid(TOK)
def post(b):
    r = subprocess.run(["curl", "-s", "-m", "60", "-X", "POST", "https://api.dhan.co/v2/charts/rollingoption",
        "-H", "Content-Type: application/json", "-H", "Accept: application/json",
        "-H", f"access-token: {TOK}", "-H", f"client-id: {CID}", "--data-binary", json.dumps(b)],
        capture_output=True, text=True, timeout=90)
    try: return json.loads(r.stdout)
    except Exception: return {"raw": r.stdout[:300]}
days = [d for d in os.environ["DAYS"].split(",") if d]
rels = ["ATM"] + [f"ATM+{k}" for k in range(1, 4)] + [f"ATM-{k}" for k in range(1, 4)]
os.makedirs("data", exist_ok=True)
w = csv.writer(open("data/nifty_rolling_1m_extra.csv", "w", newline=""))
w.writerow(["ts", "type", "rel", "strike", "spot", "o", "h", "l", "c"])
n = 0
for d in days:
    d1 = (dt.date.fromisoformat(d) + dt.timedelta(days=1)).isoformat()
    for opt in ("CALL", "PUT"):
        for rel in rels:
            for a in range(4):
                res = post({"exchangeSegment": "NSE_FNO", "interval": "1", "securityId": "13",
                    "instrument": "OPTIDX", "expiryFlag": "WEEK", "expiryCode": "1", "strike": rel,
                    "drvOptionType": opt, "requiredData": ["open", "high", "low", "close", "strike", "spot"],
                    "fromDate": d, "toDate": d1})
                if isinstance(res, dict) and isinstance(res.get("data"), dict): break
                time.sleep(2 + 3 * a)
            else:
                print("FAIL", d, opt, rel, str(res)[:150]); continue
            s = res["data"].get("ce" if opt == "CALL" else "pe") or {}
            ts = s.get("timestamp", [])
            for i in range(len(ts)):
                w.writerow([ts[i], "CE" if opt == "CALL" else "PE", rel, s["strike"][i], s["spot"][i],
                            s["open"][i], s["high"][i], s["low"][i], s["close"][i]]); n += 1
            time.sleep(0.5)
print("rows", n)
