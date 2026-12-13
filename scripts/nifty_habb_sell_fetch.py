"""Data for the HA-BB Nifty SELL backtest (scripts/nifty_habb_sell_bt.py).
The 1 Sep 2025 rolling file (nifty_rolling_1m.csv.gz) holds only OTM legs (CE ATM..ATM+10,
PE ATM-10..ATM) up to 2 Dec 2026. A strike fixed at 09:07 turns ITM once Nifty moves, so this
fetches the ITM side too (CE ATM-1..-10, PE ATM+1..+10) for START..today, all 42 legs for
2 Dec 2026 onward, and Nifty index 1-min candles (09:15 open = pre-open price).
Env: DHAN_ACCESS_TOKEN, START (default 2026-06-01)
Output: data/nifty_rolling_1m_itm.csv.gz, data/nifty_idx_1m.csv.gz"""
import os, json, base64, time, gzip, csv, subprocess, datetime as dt
from concurrent.futures import ThreadPoolExecutor
TOK = os.environ.get("DHAN_ACCESS_TOKEN", "")
def cid(t):
    try:
        p = t.split(".")[1]; p += "=" * (-len(p) % 4)
        return str(json.loads(base64.urlsafe_b64decode(p)).get("dhanClientId", ""))
    except Exception:
        return ""
CID = os.environ.get("DHAN_CLIENT_ID", "") or cid(TOK)
def post(path, b):
    r = subprocess.run(["curl", "-s", "-m", "60", "-X", "POST", "https://api.dhan.co/v2" + path,
        "-H", "Content-Type: application/json", "-H", "Accept: application/json",
        "-H", f"access-token: {TOK}", "-H", f"client-id: {CID}", "--data-binary", json.dumps(b)],
        capture_output=True, text=True, timeout=90)
    try: return json.loads(r.stdout)
    except Exception: return {"raw": r.stdout[:300]}
START = dt.date.fromisoformat(os.environ.get("START", "2026-06-01"))
ALL_FROM = dt.date(2026, 12, 2)
today = dt.date.today()
os.makedirs("data", exist_ok=True)

# ---- Nifty index 1-min
with gzip.open("data/nifty_idx_1m.csv.gz", "wt", newline="") as f:
    w = csv.writer(f); w.writerow(["ts", "o", "h", "l", "c"])
    a = START; n = 0
    while a <= today:
        b = min(a + dt.timedelta(days=85), today)
        d = post("/charts/intraday", {"securityId": "13", "exchangeSegment": "IDX_I", "instrument": "INDEX",
                 "interval": "1", "oi": False, "fromDate": f"{a} 09:00:00", "toDate": f"{b} 15:31:00"})
        for i, t in enumerate((d or {}).get("timestamp") or []):
            w.writerow([int(t), d["open"][i], d["high"][i], d["low"][i], d["close"][i]]); n += 1
        print("idx", a, b, n, str(d)[:120] if not (d or {}).get("timestamp") else "", flush=True)
        a = b + dt.timedelta(days=1); time.sleep(0.5)

# ---- rolling options
days = []
a = START
while a <= today:
    if a.weekday() < 5: days.append(a)
    a += dt.timedelta(days=1)
def rels(d):
    ce = [f"ATM-{k}" for k in range(1, 11)]; pe = [f"ATM+{k}" for k in range(1, 11)]
    if d >= ALL_FROM:
        ce += ["ATM"] + [f"ATM+{k}" for k in range(1, 11)]; pe += ["ATM"] + [f"ATM-{k}" for k in range(1, 11)]
    return [("CALL", r) for r in ce] + [("PUT", r) for r in pe]
jobs = [(d, o, r) for d in days for o, r in rels(d)]
def ok(x): return isinstance(x, dict) and isinstance(x.get("data"), dict)
def run(job):
    d, opt, rel = job; res = None
    for att in range(5):
        res = post("/charts/rollingoption", {"exchangeSegment": "NSE_FNO", "interval": "1", "securityId": "13",
              "instrument": "OPTIDX", "expiryFlag": "WEEK", "expiryCode": "1", "strike": rel,
              "drvOptionType": opt, "requiredData": ["open", "high", "low", "close", "strike", "spot"],
              "fromDate": d.isoformat(), "toDate": (d + dt.timedelta(days=1)).isoformat()})
        if ok(res): return job, res
        time.sleep(2 + att * 3)
    return job, res
fails = []; n = 0; k = 0
with gzip.open("data/nifty_rolling_1m_itm.csv.gz", "wt", newline="") as f, ThreadPoolExecutor(4) as ex:
    w = csv.writer(f); w.writerow(["ts", "type", "rel", "strike", "spot", "o", "h", "l", "c"])
    for (d, opt, rel), res in ex.map(run, jobs):
        k += 1
        if not ok(res):
            fails.append((d.isoformat(), opt, rel, str(res)[:150])); continue
        s = res["data"].get("ce" if opt == "CALL" else "pe") or {}
        ts = s.get("timestamp") or []
        for i in range(len(ts)):
            w.writerow([ts[i], "CE" if opt == "CALL" else "PE", rel, s["strike"][i], s["spot"][i],
                        s["open"][i], s["high"][i], s["low"][i], s["close"][i]]); n += 1
        if k % 300 == 0: print(k, "/", len(jobs), "rows", n, "fails", len(fails), flush=True)
json.dump({"rows": n, "jobs": len(jobs), "fails": fails[:200], "nfails": len(fails)},
          open("data/nifty_habb_sell_fetch_log.json", "w"), indent=1)
print("done rows", n, "fails", len(fails))
