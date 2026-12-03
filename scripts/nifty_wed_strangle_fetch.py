"""Fetch Dhan expired-options 1-min data (rolling, nearest weekly expiry) for
NIFTY CE ATM..ATM+10 and PE ATM-10..ATM, 1 Sep 2025 -> today.
Output: data/nifty_rolling_1m.csv.gz  (ts, type, rel, strike, spot, o, h, l, c)
Env: DHAN_ACCESS_TOKEN"""
import os, json, base64, time, gzip, csv, subprocess, datetime as dt

TOK = os.environ.get("DHAN_ACCESS_TOKEN", "")
def cid(t):
    try:
        p = t.split(".")[1]; p += "=" * (-len(p) % 4)
        return str(json.loads(base64.urlsafe_b64decode(p)).get("dhanClientId", ""))
    except Exception:
        return ""
CID = os.environ.get("DHAN_CLIENT_ID", "") or cid(TOK)

def post(body):
    r = subprocess.run(["curl", "-s", "-m", "60", "-X", "POST",
        "https://api.dhan.co/v2/charts/rollingoption",
        "-H", "Content-Type: application/json", "-H", "Accept: application/json",
        "-H", f"access-token: {TOK}", "-H", f"client-id: {CID}",
        "--data-binary", json.dumps(body)], capture_output=True, text=True, timeout=90)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {"raw": r.stdout[:300]}

def body(opt, rel, f, t, variant=0):
    b = {"exchangeSegment": "NSE_FNO", "interval": "1", "securityId": "13",
         "instrument": "OPTIDX", "expiryFlag": "WEEK", "expiryCode": "1",
         "strike": rel, "drvOptionType": opt,
         "requiredData": ["open", "high", "low", "close", "strike", "spot"],
         "fromDate": f, "toDate": t}
    return b

def ok(d):
    return isinstance(d, dict) and isinstance(d.get("data"), dict) and (d["data"].get("ce") or d["data"].get("pe"))

# --- probe which body format Dhan accepts
VAR = None
for v in range(1):
    d = post(body("CALL", "ATM", "2025-09-03", "2025-09-04", v))
    print("probe variant", v, "->", str(d)[:300], flush=True)
    if ok(d):
        VAR = v; break
if VAR is None:
    raise SystemExit("rollingoption rejected all variants")

# one call = one day; all weekdays 1 Sep 2025 -> today
from concurrent.futures import ThreadPoolExecutor
days = []
a = dt.date(2025, 9, 1)
while a <= dt.date.today():
    if a.weekday() < 5: days.append(a)
    a += dt.timedelta(days=1)
rels = {"CALL": ["ATM"] + [f"ATM+{k}" for k in range(1, 11)],
        "PUT": ["ATM"] + [f"ATM-{k}" for k in range(1, 11)]}
jobs = [(d, o, r) for d in days for o, rl in rels.items() for r in rl]
def run(job):
    d, opt, rel = job
    res = None
    for attempt in range(4):
        res = post(body(opt, rel, d.isoformat(), (d + dt.timedelta(days=1)).isoformat(), VAR))
        if ok(res): return job, res
        if isinstance(res, dict) and isinstance(res.get("data"), dict): return job, res  # empty (holiday)
        time.sleep(2 + attempt * 3)
    return job, res
os.makedirs("data", exist_ok=True)
out = gzip.open("data/nifty_rolling_1m.csv.gz", "wt", newline="")
w = csv.writer(out); w.writerow(["ts", "type", "rel", "strike", "spot", "o", "h", "l", "c"])
n = 0; fails = []; k = 0
with ThreadPoolExecutor(4) as ex:
    for (d, opt, rel), res in ex.map(run, jobs):
        k += 1
        if not ok(res):
            if not (isinstance(res, dict) and isinstance(res.get("data"), dict)):
                fails.append((d.isoformat(), opt, rel, str(res)[:150]))
            continue
        s = res["data"]["ce"] if opt == "CALL" else res["data"]["pe"]
        ts = s.get("timestamp", [])
        for i in range(len(ts)):
            w.writerow([ts[i], "CE" if opt == "CALL" else "PE", rel, s["strike"][i], s["spot"][i],
                        s["open"][i], s["high"][i], s["low"][i], s["close"][i]]); n += 1
        if k % 500 == 0: print(k, "/", len(jobs), "rows", n, "fails", len(fails), flush=True)
out.close()
json.dump({"rows": n, "fails": fails, "variant": VAR}, open("data/nifty_rolling_fetch_log.json", "w"), indent=1)
print("done rows", n, "fails", len(fails))
