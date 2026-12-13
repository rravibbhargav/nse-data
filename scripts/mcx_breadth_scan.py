#!/usr/bin/env python3
"""Find expired MCX CRUDEOIL / NATURALGAS futures security ids (Dhan lists only live ones).
Walks ids DOWN from START to END with Dhan's daily history and keeps ids whose daily closes
match the continuous (expiryCode 0) crude / NG daily series. Saves + pushes progress every
800 ids, stops once both symbols have a contract that expired before STOP_DATE.
usage: mcx_breadth_scan.py START END [STOP_DATE]   Read-only API calls."""
import json, os, subprocess, sys, time
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(__file__))
import mcx_ha_bb_paper as m

a, b = int(sys.argv[1]), int(sys.argv[2])
stop_date = sys.argv[3] if len(sys.argv) > 3 else "2026-06-20"
today = datetime.utcnow().date()
frm, to = str(today - timedelta(days=400)), str(today)


def daily(sid, exp=None):
    body = {"securityId": str(sid), "exchangeSegment": "MCX_COMM", "instrument": "FUTCOM", "oi": False,
            "fromDate": frm, "toDate": to}
    if exp is not None:
        body["expiryCode"] = exp
    r = subprocess.run(["curl", "-s", "-m", "20", "-X", "POST", "https://api.dhan.co/v2/charts/historical",
                        "-H", "Content-Type: application/json", "-H", f"access-token: {m.DHAN_TOKEN}",
                        "-H", f"client-id: {m.DHAN_CLIENT}", "--data-binary", json.dumps(body)],
                       capture_output=True, text=True, timeout=30)
    try:
        d = json.loads(r.stdout)
    except Exception:
        return {}
    if not isinstance(d, dict) or not d.get("timestamp"):
        if "429" in r.stdout or "DH-904" in r.stdout:
            time.sleep(3)
        return {}
    return {datetime.utcfromtimestamp(t + 19800).date().isoformat(): (c, v)
            for t, c, v in zip(d["timestamp"], d["close"], d.get("volume") or [0] * len(d["close"]))}


def save(hits):
    json.dump(hits, open(path, "w"), indent=1)
    subprocess.run("git add data/mcx_breadth_ids.json && git commit -qm 'MCX breadth id scan progress' "
                   "&& git pull -q --rebase -X theirs && git push -q", shell=True)


ref = {"CRUDEOIL": daily(576264, 0), "NATURALGAS": daily(578249, 0)}
path = "data/mcx_breadth_ids.json"
hits = json.load(open(path)) if os.path.exists(path) else {"scanned": [], "ids": {}}
hits["ref_days"] = {k: len(v) for k, v in ref.items()}
print("ref", hits["ref_days"], flush=True)
t0 = time.time()
lo = a
from concurrent.futures import ThreadPoolExecutor
ids = list(range(a, b - 1, -1))
CH = 400
with ThreadPoolExecutor(4) as ex:
    for k in range(0, len(ids), CH):
        if time.time() - t0 > 5.2 * 3600:
            break
        chunk = ids[k:k + CH]
        res = list(ex.map(daily, chunk))
        for sid, s in zip(chunk, res):
            if len(s) < 5:
                continue
            for name, r in ref.items():
                common = [d for d in s if d in r and r[d][0]]
                if len(common) >= 5 and sum(abs(s[d][0] / r[d][0] - 1) < 0.06 for d in common) / len(common) > 0.8:
                    hits["ids"][str(sid)] = dict(sym=name, first=min(s), last=max(s), days=len(s),
                                                 vol=sum(v for _, v in s.values()))
                    print("HIT", sid, hits["ids"][str(sid)], flush=True)
        lo = chunk[-1]
        print("at", lo, round(time.time() - t0), "s", flush=True)
        hits["progress"] = [a, lo]
        if (k // CH) % 2 == 1:
            save(hits)
        done = all(any(x["sym"] == n and x["last"] < stop_date and x["vol"] > 0 for x in hits["ids"].values())
                   for n in ref)
        if done:
            print("both symbols covered back to", stop_date)
            break
hits["scanned"].append([a, lo])
hits["progress"] = [a, lo]
save(hits)
print("done", a, lo)
