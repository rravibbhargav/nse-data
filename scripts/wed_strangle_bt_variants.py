"""VARIANTS (6 lots kept) of the Wednesday hedged strangle backtest.
See scripts/wed_strangle_bt_paper_rules.py for the base rules. Variants: hedge at fixed
distance from the sold strike, MTM stop-loss, exit when Nifty crosses a sold strike.
Usage: python3 scripts/wed_strangle_bt_variants.py OUT_DIR

Base: Backtest of the Wednesday hedged strangle using the SAME rules as the paper engine
(scripts/wed_strangle_paper.py), on Dhan rolling 1-min option data already in data/:
  data/nifty_rolling_1m.csv.gz      CE ATM..ATM+10, PE ATM-10..ATM (to 2 Dec 2026)
  data/nifty_rolling_1m_itm.csv.gz  CE ATM-10..ATM-1, PE ATM+1..ATM+10 (1 Jun 2026 on),
                                    all 42 legs from 2 Dec 2026 (to 11 Dec 2026)
Rules copied from the engine:
- Wednesday 09:20, current-week expiry. ATM = round(spot/50)*50.
  Ref = LTP of CE ATM+50 / PE ATM-50. SELL the CE (strike > ATM) / PE (strike < ATM) whose
  LTP is closest to half the ref. HEDGE bought at the same time: further-OTM strike whose
  LTP is closest to half the sold price.
- Exit when net MTM after the engine's charges >= Rs 6,000 (1% of 6L), checked each minute.
  Else exit on expiry day at 15:20. No stop loss. 6 lots x 65.
Prices: entry = open of the 09:20 candle, MTM = close of each 1-min candle, expiry exit =
open of the 15:20 candle. A strike missing in a minute uses put-call parity with the other
type at the same strike, else its last known price.
Usage: python3 scripts/wed_strangle_bt_paper_rules.py FIRST_WED LAST_WED OUT_CSV
"""
import sys, csv, datetime as dt
from collections import defaultdict
import pandas as pd

CAPITAL = 600000; LOTS = 6; LOT = 65; QTY = LOTS * LOT; TARGET = CAPITAL * 0.01
STT_SELL = 0.001  # engine value; pass STT=0.0015 env to see actual post-Apr-2026 STT
import os
STT_SELL = float(os.environ.get("STT", STT_SELL))
FIRST = dt.date(2026, 6, 10); LAST = dt.date(2026, 12, 9)

def charges(legs, exits):  # same as engine
    tot = 0
    for l, x in zip(legs, exits):
        for side, p in ((l["side"], l["entry"]), ("B" if l["side"] == "S" else "S", x)):
            v = p * QTY; brok = 20; exch = v * 0.0003503; sebi = v * 1e-6
            stt = v * STT_SELL if side == "S" else 0; stamp = v * 0.00003 if side == "B" else 0
            tot += brok + exch + sebi + stt + stamp + 0.18 * (brok + exch + sebi)
    return tot

lo = int(dt.datetime(FIRST.year, FIRST.month, FIRST.day, tzinfo=dt.timezone.utc).timestamp()) - 86400
frames = []
for f in ["data/nifty_rolling_1m.csv.gz", "data/nifty_rolling_1m_itm.csv.gz"]:
    d = pd.read_csv(f); frames.append(d[d.ts >= lo])
df = pd.concat(frames)
df["t"] = pd.to_datetime(df.ts, unit="s") + pd.Timedelta(hours=5, minutes=30)
df["day"] = df.t.dt.date; df["hm"] = df.t.dt.strftime("%H:%M")
df["k"] = df.strike.round().astype(int)
df = df.drop_duplicates(["ts", "type", "k"])
O = {}; C = {}; SPOT = {}
for r in df.itertuples(index=False):
    O[(r.ts, r.type, r.k)] = r.o; C[(r.ts, r.type, r.k)] = r.c; SPOT[r.ts] = r.spot
chain = defaultdict(lambda: defaultdict(set))  # ts -> type -> strikes
for (ts, ty, k) in O: chain[ts][ty].add(k)
byday = defaultdict(list)
for ts, day, hm in df[["ts", "day", "hm"]].drop_duplicates("ts").itertuples(index=False):
    byday[day].append((ts, hm))
for d in byday: byday[d].sort()
days = sorted(byday)

def price(P, ts, ty, k, last):
    if (ts, ty, k) in P: return P[(ts, ty, k)]
    oth = "PE" if ty == "CE" else "CE"
    if (ts, oth, k) in P and (ts, "CE", round(SPOT[ts] / 50) * 50) in P and (ts, "PE", round(SPOT[ts] / 50) * 50) in P:
        a = round(SPOT[ts] / 50) * 50
        F = a + P[(ts, "CE", a)] - P[(ts, "PE", a)]
        v = P[(ts, oth, k)] + ((F - k) if ty == "CE" else (k - F))
        return max(round(v, 2), 0.05)
    return last.get((ty, k))


def run(hdist=None, sl=None, breach=None, label="", cap=None):
    """hdist: hedge strike = sold strike +/- hdist (None = engine rule, half price).
    sl: exit all when net MTM <= -sl. breach: exit all when Nifty spot goes beyond
    (sold CE strike + breach) or (sold PE strike - breach)."""
    rows = []
    for d in days:
        if d.weekday() != 2 or d < FIRST or d > LAST: continue
        week = [x for x in days if d <= x < d + dt.timedelta(days=7)]
        exp = week[-1]; partial = exp.weekday() not in (0, 1)
        t920 = next((ts for ts, hm in byday[d] if hm == "09:20"), None)
        spot = SPOT[t920]; atm = round(spot / 50) * 50
        def ltp(ty, k): return O.get((t920, ty, k))
        rc, rp = ltp("CE", atm + 50), ltp("PE", atm - 50)
        def pick(ty, target, beyond):
            best = None
            for k in sorted(chain[t920][ty]):
                if (ty == "CE" and k <= beyond) or (ty == "PE" and k >= beyond): continue
                p = ltp(ty, k)
                if p is None or p <= 0: continue
                if best is None or abs(p - target) < abs(best[1] - target): best = (k, p)
            return best
        sc = pick("CE", rc / 2, atm); sp = pick("PE", rp / 2, atm)
        if hdist:
            hc = (sc[0] + hdist, ltp("CE", sc[0] + hdist)); hp = (sp[0] - hdist, ltp("PE", sp[0] - hdist))
            assert hc[1] and hp[1], (d, hc, hp)
        else:
            hc = pick("CE", sc[1] / 2, sc[0]); hp = pick("PE", sp[1] / 2, sp[0])
        legs = [dict(typ="CE", k=sc[0], side="S", entry=sc[1]), dict(typ="PE", k=sp[0], side="S", entry=sp[1]),
                dict(typ="CE", k=hc[0], side="B", entry=hc[1]), dict(typ="PE", k=hp[0], side="B", entry=hp[1])]
        credit = sc[1] + sp[1] - hc[1] - hp[1]
        maxloss = (max(hc[0] - sc[0], sp[0] - hp[0]) - credit) * QTY
        if cap and maxloss + charges(legs, [l["entry"] for l in legs]) > cap:
            print("  skip week (max loss too big)", d, round(maxloss)); continue
        last = {(l["typ"], l["k"]): l["entry"] for l in legs}
        exit = None; worst = 0
        for day in week:
            for ts, hm in byday[day]:
                if day == d and ts <= t920: continue
                if hm < "09:15" or hm > "15:29": continue
                if day == exp and hm >= "15:20":
                    px = [price(O, ts, l["typ"], l["k"], last) for l in legs]
                    g = sum(((l["entry"] - p) if l["side"] == "S" else (p - l["entry"])) * QTY for l, p in zip(legs, px))
                    exit = (ts, "EXPIRY", px, g - charges(legs, px)); break
                px = [price(C, ts, l["typ"], l["k"], last) for l in legs]
                for l, p in zip(legs, px): last[(l["typ"], l["k"])] = p
                g = sum(((l["entry"] - p) if l["side"] == "S" else (p - l["entry"])) * QTY for l, p in zip(legs, px))
                net = g - charges(legs, px); worst = min(worst, net)
                if net >= TARGET: exit = (ts, "TARGET", px, net); break
                if sl and net <= -sl: exit = (ts, "STOP", px, net); break
                if breach is not None and (SPOT[ts] >= sc[0] + breach or SPOT[ts] <= sp[0] - breach):
                    exit = (ts, "BREACH", px, net); break
            if exit: break
        if not exit and partial: continue
        if not exit:
            ts = byday[exp][-1][0]; px = [last[(l["typ"], l["k"])] for l in legs]
            g = sum(((l["entry"] - p) if l["side"] == "S" else (p - l["entry"])) * QTY for l, p in zip(legs, px))
            exit = (ts, "EXPIRY", px, g - charges(legs, px))
        ts, why, px, net = exit
        et = pd.to_datetime(ts, unit="s") + pd.Timedelta(hours=5, minutes=30)
        rows.append(dict(variant=label, entry_wed=d.isoformat(), expiry=exp.isoformat(), nifty_920=round(spot, 1),
            sell_ce=f"{sc[0]}@{sc[1]}", sell_pe=f"{sp[0]}@{sp[1]}", buy_ce=f"{hc[0]}@{hc[1]}", buy_pe=f"{hp[0]}@{hp[1]}",
            credit_pts=round(credit, 2), max_loss_rs=round(maxloss), exit_time=et.strftime("%Y-%m-%d %H:%M"), reason=why,
            exit_px=" | ".join(str(round(p, 2)) for p in px), worst_mtm_rs=round(worst), net_pnl_rs=round(net)))
    return rows

def summary(rows):
    nets = [r["net_pnl_rs"] for r in rows]; cum = peak = dd = 0
    for x in nets: cum += x; peak = max(peak, cum); dd = min(dd, cum - peak)
    return dict(variant=rows[0]["variant"], weeks=len(rows), net=sum(nets), wins=sum(x > 0 for x in nets),
        win_pct=round(100 * sum(x > 0 for x in nets) / len(rows)), targets=sum(r["reason"] == "TARGET" for r in rows),
        worst=min(nets), over10k=sum(x < -10000 for x in nets), maxdd=round(dd),
        wk_pct=round(100 * sum(nets) / len(rows) / CAPITAL, 2), max_struct_loss=max(r["max_loss_rs"] for r in rows))

if __name__ == "__main__":
    OUTD = sys.argv[1]; allrows = []; sums = []
    grid = []
    for h in (None, 50, 100, 150):
        for s in (None, 10000, 8000, 6000):
            for b in (None, 0, 50):
                grid.append((h, s, b, None))
    for h in (50, 100):
        for s in (None, 8000, 6000):
            grid.append((h, s, None, 10000))
    for h, s, b, c in grid:
        lab = f"hedge={'engine' if h is None else h}|stop={s or '-'}|breach={'-' if b is None else b}|skip_if_maxloss>{c or '-'}"
        r = run(h, s, b, lab, c)
        if not r: print("no weeks traded", lab); continue
        allrows += r; sm = summary(r); sums.append(sm); print(sm, flush=True)
    pd.DataFrame(sums).to_csv(f"{OUTD}/variants_summary.csv", index=False)
    pd.DataFrame(allrows).to_csv(f"{OUTD}/variants_weeks.csv", index=False)
