#!/usr/bin/env python3
"""Daily ATM Call IV history for every NSE F&O stock (feeds the IV Rank filter of
the Call momentum screener).

Source: Dhan /charts/rollingoption (OPTSTK, nearest monthly expiry, strike ATM, CALL).
For each trading day the last bar's IV (<= 15:25 IST) is stored.
Output: data/stock_iv_daily.csv  (date, symbol, iv, spot, strike)
First run backfills ~1 year; later runs only add the missing days.
Env: DHAN_ACCESS_TOKEN.  Research data only, places no orders.
"""
import base64, csv, datetime as dt, json, os, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
TOK = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()
OUT = "data/stock_iv_daily.csv"
DAYS_BACK = int(os.environ.get("IV_DAYS_BACK", "370"))
FIELDS = ["open", "high", "low", "close", "iv", "strike", "spot"]


def _cid(t):
    try:
        p = t.split(".")[1]; p += "=" * (-len(p) % 4)
        return str(json.loads(base64.urlsafe_b64decode(p)).get("dhanClientId", ""))
    except Exception:
        return ""


CID = os.environ.get("DHAN_CLIENT_ID", "") or _cid(TOK)


def log(*a):
    print(f"[{dt.datetime.now(IST):%H:%M:%S}]", *a, flush=True)


def post(body):
    r = subprocess.run(["curl", "-s", "-m", "60", "-X", "POST",
                        "https://api.dhan.co/v2/charts/rollingoption",
                        "-H", "Content-Type: application/json", "-H", "Accept: application/json",
                        "-H", f"access-token: {TOK}", "-H", f"client-id: {CID}",
                        "--data-binary", json.dumps(body)], capture_output=True, text=True, timeout=90)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {"raw": r.stdout[:200]}


def fno_universe():
    p = "/tmp/dhan_scrip.csv"
    if not os.path.exists(p):
        subprocess.run(["curl", "-s", "-m", "180", "-o", p,
                        "https://images.dhan.co/api-data/api-scrip-master.csv"], timeout=240)
    eq, und = {}, set()
    with open(p, newline="", encoding="utf-8", errors="ignore") as f:
        for r in csv.DictReader(f):
            if r.get("SEM_EXM_EXCH_ID") != "NSE":
                continue
            if r.get("SEM_SEGMENT") == "E" and r.get("SEM_SERIES") == "EQ":
                eq[r["SEM_TRADING_SYMBOL"].strip()] = r["SEM_SMST_SECURITY_ID"]
            elif r.get("SEM_INSTRUMENT_NAME") == "OPTSTK":
                und.add(r.get("SEM_TRADING_SYMBOL", "").split("-")[0].strip())
    return {s: eq[s] for s in sorted(und) if s in eq}


INTERVAL, WINDOW = None, None


def chunk(sid, frm, to, quiet=False):
    b = {"exchangeSegment": "NSE_FNO", "interval": INTERVAL, "securityId": str(sid),
         "instrument": "OPTSTK", "expiryFlag": "MONTH", "expiryCode": "1", "strike": "ATM",
         "drvOptionType": "CALL", "requiredData": FIELDS,
         "fromDate": frm.isoformat(), "toDate": to.isoformat()}
    for attempt in range(4):
        d = post(b)
        if isinstance(d, dict) and isinstance(d.get("data"), dict):
            return d["data"].get("ce") or {}
        if "DH-904" in str(d) or "Rate" in str(d):
            time.sleep(3 + attempt * 4)
            continue
        if quiet or "DH-905" in str(d):
            break
        time.sleep(2)
    if not quiet:
        log("fail", sid, frm, str(d)[:120])
    return None


def daily_last(ce):
    """IST date -> (iv, spot, strike) of the last bar <= 15:25 with a usable IV."""
    out = {}
    ts = ce.get("timestamp") or []
    for i, t in enumerate(ts):
        x = dt.datetime.fromtimestamp(t, IST)
        if (x.hour, x.minute) > (15, 25):
            continue
        iv = (ce.get("iv") or [0] * len(ts))[i]
        if not iv or iv <= 0 or iv > 300:
            continue
        out[x.date()] = (round(float(iv), 3), ce["spot"][i], ce["strike"][i])
    return out


def pick_interval(sid):
    """Dhan accepts only short date ranges on this endpoint (from D to D+1 returns
    2 days), so find the widest window that works on known past trading days."""
    global INTERVAL, WINDOW
    probe = dt.date(2026, 12, 15)          # a Tuesday with data
    for iv in ("60", "25", "15"):
        for win in (4, 2, 1):
            INTERVAL, WINDOW = iv, win
            ce = chunk(sid, probe, probe + dt.timedelta(days=win), quiet=True)
            if ce and ce.get("timestamp"):
                log("interval", iv, "window", win, "bars", len(ce["timestamp"]))
                return True
    return False


def save(rows):
    rows.sort(key=lambda r: (r["symbol"], r["date"]))
    os.makedirs("data", exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "symbol", "iv", "spot", "strike"])
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, OUT)


def main():
    if not TOK:
        sys.exit("DHAN_ACCESS_TOKEN missing")
    uni = fno_universe()
    log("F&O stocks", len(uni))
    have = {}
    rows = []
    if os.path.exists(OUT):
        with open(OUT, newline="") as f:
            for r in csv.DictReader(f):
                rows.append(r)
                d = dt.date.fromisoformat(r["date"])
                have[r["symbol"]] = max(have.get(r["symbol"], d), d)
    if not pick_interval(uni.get("RELIANCE", "2885")):
        INTERVAL_TEST = post({"exchangeSegment": "NSE_FNO", "interval": "60", "securityId": uni.get("RELIANCE", "2885"),
                              "instrument": "OPTSTK", "expiryFlag": "MONTH", "expiryCode": "1", "strike": "ATM",
                              "drvOptionType": "CALL", "requiredData": FIELDS,
                              "fromDate": "2026-12-15", "toDate": "2026-12-16"})
        if "DH-901" in str(INTERVAL_TEST) or "Invalid_Authentication" in str(INTERVAL_TEST):
            log("Dhan token expired (DH-901); skipped. The next run adds the missing days.")
            return
        sys.exit("rollingoption: no interval accepted")
    now_ = dt.datetime.now(IST)
    # before the close, stop at yesterday so a half-day IV is never stored for today
    today = now_.date() if (now_.hour, now_.minute) >= (15, 30) else now_.date() - dt.timedelta(days=1)
    start_default = today - dt.timedelta(days=DAYS_BACK)
    jobs = []
    # Backfill samples every BACKFILL_STEP days (enough for a 1-year min/max range);
    # recent gaps are filled day by day.
    step_bf = max(WINDOW + 1, int(os.environ.get("BACKFILL_STEP", "4")))
    for sym, sid in uni.items():
        a = have.get(sym, start_default - dt.timedelta(days=1)) + dt.timedelta(days=1)
        while a <= today:
            if a.weekday() >= 5:
                a += dt.timedelta(days=1)
                continue
            b = a + dt.timedelta(days=WINDOW)
            jobs.append((sym, sid, a, b))
            a = a + dt.timedelta(days=(step_bf if (today - a).days > 12 else WINDOW + 1))
    log("calls", len(jobs))

    def run(j):
        sym, sid, a, b = j
        ce = chunk(sid, a, b)
        time.sleep(0.25)
        return sym, ce

    new = 0
    seen = {(r["date"], r["symbol"]) for r in rows}
    with ThreadPoolExecutor(4) as ex:
        for k, (sym, ce) in enumerate(ex.map(run, jobs), 1):
            if ce:
                for d, (iv, spot, strike) in daily_last(ce).items():
                    key = (d.isoformat(), sym)
                    if key in seen:
                        continue
                    seen.add(key)
                    rows.append(dict(date=d.isoformat(), symbol=sym, iv=iv, spot=spot, strike=strike))
                    new += 1
            if k % 200 == 0:
                log(k, "/", len(jobs), "new rows", new)
            if k % 1500 == 0:
                save(rows)          # a killed job still keeps what it fetched
    save(rows)
    log("done, new rows", new, "total", len(rows), "symbols", len({r["symbol"] for r in rows}))


if __name__ == "__main__":
    main()
