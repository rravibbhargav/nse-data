import gzip, csv, sys, json, datetime as dt
from collections import defaultdict
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
src = sys.argv[1]
CE = defaultdict(dict); PE = defaultdict(dict)   # strike -> {ts: (o,c)}
spot = {}; atm_ce = {}; atm_pe = {}; ref = {}     # ts -> values
with gzip.open(src, "rt") as f:
    for r in csv.DictReader(f):
        ts = int(float(r["ts"])); k = int(round(float(r["strike"]))); o = float(r["o"]); c = float(r["c"])
        d = CE if r["type"] == "CE" else PE
        d[k][ts] = (o, c); spot[ts] = float(r["spot"])
        if r["rel"] == "ATM":
            (atm_ce if r["type"] == "CE" else atm_pe)[ts] = (k, o, c)
        ref.setdefault(ts, {})[(r["type"], r["rel"])] = (k, o, c)
T = sorted(spot)
def t2d(ts): return dt.datetime.fromtimestamp(ts, IST)
days = sorted({t2d(t).date() for t in T})
byday = defaultdict(list)
for t in T: byday[t2d(t).date()].append(t)
fwd = {}
for t in T:
    if t in atm_ce and t in atm_pe and atm_ce[t][0] == atm_pe[t][0]:
        fwd[t] = atm_ce[t][0] + atm_ce[t][2] - atm_pe[t][2]
    else:
        fwd[t] = spot[t]
def px(typ, k, t, use="c"):
    """price at minute t; falls back to parity, then intrinsic"""
    i = 0 if use == "o" else 1
    own, oth = (CE, PE) if typ == "CE" else (PE, CE)
    if t in own[k]: return own[k][t][i]
    F = fwd[t]
    if t in oth[k]:
        p = oth[k][t][i] + (F - k if typ == "CE" else k - F)
        return max(p, 0.05)
    return None
def charges(trades):  # trades: list of (side, price, qty)
    tot = 0
    for side, p, q in trades:
        v = p * q; brok = 20; exch = v * 0.0003503; sebi = v * 1e-6
        stt = v * 0.001 if side == "S" else 0; stamp = v * 0.00003 if side == "B" else 0
        tot += brok + exch + sebi + stt + stamp + 0.18 * (brok + exch + sebi)
    return tot

HEDGE0=False
def run(capital, lots=1, verbose=False):
    res = []
    for i, d in enumerate(days):
        if d.weekday() != 2: continue
        # expiry = last trading day before next Wednesday
        nxt = [x for x in days if d < x < d + dt.timedelta(days=7)]
        week = [d] + nxt
        exp = week[-1]
        if exp.weekday() not in (0, 1): continue  # incomplete week (latest)
        if exp >= dt.date.today(): continue
        lot = 75 if exp < dt.date(2026, 1, 1) else 65
        q = lot * lots
        tday = byday[d]
        t920 = next((t for t in tday if t2d(t).strftime("%H:%M") == "09:20"), None)
        t1500 = next((t for t in tday if t2d(t).strftime("%H:%M") == "15:00"), None)
        if not t920 or not t1500: continue
        R = ref[t920]
        rc = R.get(("CE", "ATM+1")); rp = R.get(("PE", "ATM-1"))
        if not rc or not rp: continue
        def pick(typ, target, t, beyond=None):
            best = None
            for (ty, rel), (k, o, c) in ref[t].items():
                if ty != typ: continue
                if beyond is not None and ((typ == "CE" and k <= beyond) or (typ == "PE" and k >= beyond)): continue
                if typ == "CE" and k < atm_ce.get(t, (0,))[0]: continue
                if typ == "PE" and k > atm_pe.get(t, (9e9,))[0]: continue
                p = o if t == t920 else c
                if best is None or abs(p - target) < abs(best[1] - target): best = (k, p)
            return best
        sc = pick("CE", rc[1] / 2, t920); sp = pick("PE", rp[1] / 2, t920)
        legs = [["CE", sc[0], -1, sc[1]], ["PE", sp[0], -1, sp[1]]]
        trades = [("S", sc[1], q), ("S", sp[1], q)]
        if HEDGE0:
            hc = pick("CE", sc[1] / 2, t920, beyond=sc[0]); hp = pick("PE", sp[1] / 2, t920, beyond=sp[0])
            if hc: legs.append(["CE", hc[0], 1, hc[1]]); trades.append(("B", hc[1], q))
            if hp: legs.append(["PE", hp[0], 1, hp[1]]); trades.append(("B", hp[1], q))
        target = capital * lots * 0.01
        exit_t = None; exit_reason = None; hedged = HEDGE0
        last = {}
        for day in week:
            for t in byday[day]:
                if day == d and t < t920: continue
                if day == d and t == t1500 and not hedged:
                    hc = pick("CE", sc[1] / 2, t, beyond=sc[0]); hp = pick("PE", sp[1] / 2, t, beyond=sp[0])
                    if hc: legs.append(["CE", hc[0], 1, hc[1]]); trades.append(("B", hc[1], q))
                    if hp: legs.append(["PE", hp[0], 1, hp[1]]); trades.append(("B", hp[1], q))
                    hedged = True
                    continue
                mtm = 0
                for typ, k, sgn, e in legs:
                    p = px(typ, k, t)
                    if p is None:
                        F = fwd[t]; intr = max(F - k, 0) if typ == "CE" else max(k - F, 0)
                        p = intr
                    last[(typ, k)] = p
                    mtm += sgn * (p - e) * q
                if mtm - charges(trades) >= target:
                    exit_t = t; exit_reason = "TARGET"; break
            if exit_t: break
        if not exit_t:
            exit_t = byday[exp][-1]; exit_reason = "EXPIRY"
            # at expiry use intrinsic from spot for strikes without data
        pnl = 0; ex = []
        for typ, k, sgn, e in legs:
            p = px(typ, k, exit_t)
            if p is None:
                S = spot[exit_t]
                p = max(S - k, 0) if typ == "CE" else max(k - S, 0)
                F = fwd[exit_t]; p = max(F - k, 0) if typ == "CE" else max(k - F, 0)
            pnl += sgn * (p - e) * q
            ex.append(("B" if sgn < 0 else "S", p, q))
        allt = trades + ex
        net = pnl - charges(allt)
        res.append(dict(wed=str(d), expiry=str(exp), lot=lot, spot920=round(spot[t920], 1),
            ref_ce=f"{rc[0]}@{rc[1]:.1f}", ref_pe=f"{rp[0]}@{rp[1]:.1f}",
            sell_ce=f"{sc[0]}@{sc[1]:.1f}", sell_pe=f"{sp[0]}@{sp[1]:.1f}",
            hedge=" / ".join(f"{l[0]} {l[1]}@{l[3]:.1f}" for l in legs[2:]) or "-",
            exit=t2d(exit_t).strftime("%a %d-%b %H:%M"), reason=exit_reason,
            spot_exit=round(spot[exit_t], 1), gross=round(pnl), charges=round(charges(allt)), net=round(net)))
    return res
if __name__ == "__main__":
    cap = float(sys.argv[2]) if len(sys.argv) > 2 else 200000
    r = run(cap)
    json.dump(r, open(f"/home/claude/bt/res_{int(cap)}.json", "w"), indent=1)
    for x in r: print(x["wed"], x["sell_ce"], x["sell_pe"], x["hedge"], x["exit"], x["reason"], x["net"])
    n = len(r); w = sum(1 for x in r if x["net"] > 0); tg = sum(1 for x in r if x["reason"] == "TARGET")
    print("weeks", n, "wins", w, "target hits", tg, "total", sum(x["net"] for x in r), "worst", min(x["net"] for x in r))
