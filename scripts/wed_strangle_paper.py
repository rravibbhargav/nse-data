"""SKT Wednesday hedged strangle - PAPER ONLY (no orders placed).

Rules (user, Dec 2026):
- Wednesday 09:20: Nifty current-week expiry (next Tuesday). Reference = LTP of
  first OTM CE (ATM+50) and PE (ATM-50). SELL the CE / PE whose LTP is closest to
  half of that reference.
- Hedge bought at the SAME time (not at 3 PM): for each sold leg, BUY the strike
  HEDGE_GAP (50) points further OTM (CE sold+50, PE sold-50). Changed 20 Dec 2026 on the
  user's ask after the 6-month backtest (scripts/wed_strangle_bt_variants.py). If that
  strike has no price in the chain, the nearest further-OTM strike with a price is used.
  (Old rule: further-OTM strike whose LTP is closest to half of the sold price.)
- Exit everything when net MTM (after est. charges) >= 1% of capital (Rs 6,000 on 6L).
  Otherwise exit on expiry day at 15:20.
- 6 lots x 65.
Runs every weekday from the HA-BB kick, in two jobs (GitHub 6h cap); state is kept in
data/wed_strangle_state.json and committed between jobs.
Usage: python3 scripts/wed_strangle_paper.py part1|part2
"""
import os, sys, json, csv, time, importlib.util
from datetime import datetime, timedelta
os.environ.setdefault("HABB_STATE", "/tmp/habb_unused.json")
spec = importlib.util.spec_from_file_location("hb", "scripts/ha_bb_option_paper.py")
hb = importlib.util.module_from_spec(spec); spec.loader.exec_module(hb)
hb.CHAIN_OWNER = "wed"   # own option-chain slot, so it never collides with HA-BB (see hb.wait_chain_slot)
now, log, tg = hb.now, hb.log, hb.tg

CAPITAL = 600000; LOTS = 6; LOT = 65; QTY = LOTS * LOT
TARGET = CAPITAL * 0.01
HEDGE_GAP = 50
STATE = "data/wed_strangle_state.json"; LOG = "data/wed_strangle_paper_trades.csv"
PART = sys.argv[1] if len(sys.argv) > 1 else "part1"
END_T = (12, 25) if PART == "part1" else (15, 31)
TAG = "🟦 Wed Strangle (paper)"

def hmv(): n = now(); return n.hour * 60 + n.minute
def until(h, m):
    while hmv() < h * 60 + m: time.sleep(10)

def load():
    try: return json.load(open(STATE))
    except Exception: return {"open": None}
def save(s): json.dump(s, open(STATE, "w"), indent=1)

def get_chain(expiry):
    for _ in range(5):
        d = hb.chain("NIFTY", expiry)
        if d and isinstance(d.get("data"), dict) and d["data"].get("oc"):
            return d["data"]
        time.sleep(5)
    return None

def ltp(oc, k, typ):
    key = hb.strike_key(oc["oc"], k)
    if key is None: return None
    try: return float(oc["oc"][key][typ.lower()]["last_price"])
    except Exception: return None

def charges(legs, exits):  # STT 0.15% on sell premium (since 1 Apr 2026)
    tot = 0
    for l, x in zip(legs, exits):
        for side, p in ((l["side"], l["entry"]), ("B" if l["side"] == "S" else "S", x)):
            v = p * QTY; brok = 20; exch = v * 0.0003503; sebi = v * 1e-6
            stt = v * 0.0015 if side == "S" else 0; stamp = v * 0.00003 if side == "B" else 0
            tot += brok + exch + sebi + stt + stamp + 0.18 * (brok + exch + sebi)
    return tot

def pick(oc, typ, target, beyond):
    best = None
    for key, v in oc["oc"].items():
        k = float(key)
        if (typ == "CE" and k <= beyond) or (typ == "PE" and k >= beyond): continue
        try: p = float(v[typ.lower()]["last_price"])
        except Exception: continue
        if p <= 0: continue
        if best is None or abs(p - target) < abs(best[1] - target): best = (int(k), p)
    return best

def hedge(oc, typ, k_sold):
    """Strike HEDGE_GAP points further OTM than the sold strike; if it has no price,
    the nearest further-OTM strike that has one."""
    want = k_sold + HEDGE_GAP if typ == "CE" else k_sold - HEDGE_GAP
    p = ltp(oc, want, typ)
    if p and p > 0: return (int(want), p)
    best = None
    for key, v in oc["oc"].items():
        k = float(key)
        if (typ == "CE" and k <= k_sold) or (typ == "PE" and k >= k_sold): continue
        try: q = float(v[typ.lower()]["last_price"])
        except Exception: continue
        if q <= 0: continue
        if best is None or abs(k - want) < abs(best[0] - want): best = (int(k), q)
    return best

def enter(s):
    exp = hb.nearest_expiry("NIFTY")
    if not exp or exp == now().date().isoformat():
        tg(f"{TAG}\nAaj Wednesday hai par expiry aaj hi hai/nahi mili — entry skip."); return
    if PART != "dry": until(9, 20)
    oc = get_chain(exp)
    if not oc: tg(f"{TAG}\n⚠️ 9:20 par Dhan option chain nahi mili — aaj entry nahi hui."); return
    spot = float(oc["last_price"]); atm = round(spot / 50) * 50
    rc, rp = ltp(oc, atm + 50, "CE"), ltp(oc, atm - 50, "PE")
    sc = pick(oc, "CE", rc / 2, atm); sp = pick(oc, "PE", rp / 2, atm)
    hc = hedge(oc, "CE", sc[0]); hp = hedge(oc, "PE", sp[0])
    legs = [dict(typ="CE", k=sc[0], side="S", entry=sc[1]), dict(typ="PE", k=sp[0], side="S", entry=sp[1]),
            dict(typ="CE", k=hc[0], side="B", entry=hc[1]), dict(typ="PE", k=hp[0], side="B", entry=hp[1])]
    credit = sc[1] + sp[1] - hc[1] - hp[1]
    maxloss = max(hc[0] - sc[0], sp[0] - hp[0]) - credit
    if PART == "dry":
        tg(f"{TAG} — TEST (market band, kuch save nahi)\nSELL {sc[0]} CE @{sc[1]} | SELL {sp[0]} PE @{sp[1]}\nBUY {hc[0]} CE @{hc[1]} | BUY {hp[0]} PE @{hp[1]}\nCredit {credit:.1f} pt | Max loss ~₹{maxloss*QTY:,.0f} | Target ₹{TARGET:,.0f}")
        pos = dict(legs=legs); net, px = mtm(pos, oc); log("dry mtm", net, px); return
    s["open"] = dict(date=now().date().isoformat(), expiry=exp, spot=spot, ref_ce=rc, ref_pe=rp, legs=legs, last_mtm=0)
    save(s)
    tg(f"{TAG} — ENTRY {now():%d-%b %H:%M}\nNifty {spot:.0f} | Expiry {exp}\nRef OTM: CE {atm+50} @{rc} / PE {atm-50} @{rp}\n"
       f"SELL {sc[0]} CE @{sc[1]} | SELL {sp[0]} PE @{sp[1]}\nBUY {hc[0]} CE @{hc[1]} | BUY {hp[0]} PE @{hp[1]}\n"
       f"{LOTS} lot ({QTY} qty) | Net credit {credit:.1f} pt\nTarget ₹{TARGET:,.0f} | Max loss approx ₹{maxloss*QTY:,.0f}")

def mtm(pos, oc):
    px = []
    for l in pos["legs"]:
        p = ltp(oc, l["k"], l["typ"])
        if p is None: return None, None
        px.append(p)
    g = sum(((l["entry"] - p) if l["side"] == "S" else (p - l["entry"])) * QTY for l, p in zip(pos["legs"], px))
    return g - charges(pos["legs"], px), px

def close(s, oc_px, net, why):
    pos = s["open"]
    new = not os.path.exists(LOG)
    with open(LOG, "a", newline="") as f:
        w = csv.writer(f)
        if new: w.writerow(["entry_date", "expiry", "exit_time", "reason", "legs", "lots", "net_pnl"])
        w.writerow([pos["date"], pos["expiry"], now().strftime("%Y-%m-%d %H:%M"), why,
                    " | ".join(f"{l['side']} {l['k']}{l['typ']} {l['entry']}->{p}" for l, p in zip(pos["legs"], oc_px)), LOTS, round(net)])
    tg(f"{TAG} — EXIT ({why}) {now():%d-%b %H:%M}\n" +
       "\n".join(f"{'SELL' if l['side']=='S' else 'BUY'} {l['k']} {l['typ']}: {l['entry']} → {p}" for l, p in zip(pos["legs"], oc_px)) +
       f"\nNet P&L (charges ke baad): ₹{net:,.0f}")
    s["open"] = None; save(s)

def main():
    s = load(); today = now().date()
    if PART == "part1" and s["open"] is None and today.weekday() == 2:
        enter(s)
    if s["open"] is None:
        log("no open position; done"); return
    until(9, 16)
    pos = s["open"]; last_ok = time.time(); warned = False
    while hmv() < END_T[0] * 60 + END_T[1]:
        oc = get_chain(pos["expiry"])
        if oc:
            net, px = mtm(pos, oc)
            if net is not None:
                last_ok = time.time(); pos["last_mtm"] = round(net); pos["last_px"] = px
                if net >= TARGET:
                    close(s, px, net, "TARGET"); return
                if today.isoformat() == pos["expiry"] and hmv() >= 15 * 60 + 20:
                    close(s, px, net, "EXPIRY"); return
        if time.time() - last_ok > 1800 and not warned:
            tg(f"{TAG}\n⚠️ 30 min se Dhan se bhaav nahi aa raha (token check karein)."); warned = True
        time.sleep(50)   # + the wait for its :28 slot = one MTM check a minute, as before
    save(s)
    if PART == "part2":
        tg(f"{TAG} — din ka MTM {now():%d-%b}\nPosition open (expiry {pos['expiry']}). MTM charges ke baad: ₹{pos['last_mtm']:,}")

if __name__ == "__main__":
    if not hb.DHAN_TOKEN:
        tg(f"{TAG}: DHAN_ACCESS_TOKEN missing."); sys.exit(0)
    if PART == "dry": enter({"open": None})
    else: main()
