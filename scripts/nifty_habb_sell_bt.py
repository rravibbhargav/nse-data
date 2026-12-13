#!/usr/bin/env python3
"""Backtest of the SELL side of the HA-BB option paper engine (scripts/ha_bb_option_paper.py)
on Nifty. The engine's own Series / Trade / handle_bar code runs unchanged; only the clock and
Telegram are stubbed. Each day: strike = Nifty 09:15 index open (the pre-open price) rounded to
50, current weekly expiry, CE and PE of that one strike for the whole day, 1-min Dhan
rolling-option candles folded into 3-min bars from 09:15. Bars are fed to handle_bar up to the
15:24 bar (the engine stops polling at 15:30, so the 15:27 bar never completes); a trade still
open is squared off at the 15:29 close. BUY trades are ignored here.
Charges: Rs 20/order, exchange 0.03503%, SEBI 0.0001%, STT 0.15% on sell premium (0.1% before
1 Apr 2026), stamp 0.003% on buy, GST 18% on brokerage+exchange+SEBI.
usage: nifty_habb_sell_bt.py START END   -> data/nifty_habb_sell_bt_trades.csv, _summary.json"""
import csv, gzip, json, os, sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(__file__))
import ha_bb_option_paper as m

IST = timezone(timedelta(hours=5, minutes=30))
CUR = [datetime.now(IST)]
m.now = lambda: CUR[0]
m.tg = lambda *a, **k: None
m.log = lambda *a, **k: None
CLOSED = []
m.log_trade = lambda tr: CLOSED.append(tr)
START = date.fromisoformat(sys.argv[1]); END = date.fromisoformat(sys.argv[2])
t0 = int(datetime(START.year, START.month, START.day, tzinfo=IST).timestamp())
t1 = int(datetime(END.year, END.month, END.day, 23, 59, tzinfo=IST).timestamp())

opt1m = defaultdict(dict)          # (day, type, strike) -> {minute dt: (o,h,l,c)}
for fn in ("data/nifty_rolling_1m.csv.gz", "data/nifty_rolling_1m_itm.csv.gz"):
    if not os.path.exists(fn):
        continue
    with gzip.open(fn, "rt") as f:
        for r in csv.DictReader(f):
            ts = int(r["ts"])
            if ts < t0 or ts > t1:
                continue
            t = datetime.fromtimestamp(ts, IST)
            k = (t.date(), r["type"], int(float(r["strike"])))
            if t not in opt1m[k]:
                opt1m[k][t] = (float(r["o"]), float(r["h"]), float(r["l"]), float(r["c"]))
idx_open = {}
with gzip.open("data/nifty_idx_1m.csv.gz", "rt") as f:
    for r in csv.DictReader(f):
        t = datetime.fromtimestamp(int(r["ts"]), IST)
        if t.hour == 9 and t.minute == 15:
            idx_open[t.date()] = float(r["o"])


def fold3(one):
    bars = {}
    for t in sorted(one):
        if t.hour * 60 + t.minute < 9 * 60 + 15:
            continue
        o, h, l, c = one[t]
        b = t.replace(minute=(t.minute // m.TF_MIN) * m.TF_MIN)
        if b not in bars:
            bars[b] = dict(t=b, o=o, h=h, l=l, c=c)
        else:
            x = bars[b]; x["h"], x["l"], x["c"] = max(x["h"], h), min(x["l"], l), c
    return [bars[k] for k in sorted(bars)]


def charges(tr):
    q = tr.lot
    sell_v = 2 * q * tr.entry
    buy_v = q * (tr.lot1_exit + tr.lot2_exit)
    stt_rate = 0.0015 if date.fromisoformat(m.DAY) >= date(2026, 4, 1) else 0.001
    tot = 0.0
    for v, side in ((sell_v, "S"), (buy_v, "B")):
        brok, exch, sebi = 20.0, v * 0.0003503, v * 1e-6
        tot += brok + exch + sebi + (v * stt_rate if side == "S" else v * 0.00003) + 0.18 * (brok + exch + sebi)
    return round(tot, 2)


rows, skipped = [], []
day = START
while day <= END:
    if day.weekday() >= 5 or day not in idx_open:
        day += timedelta(days=1); continue
    spot = idx_open[day]
    strike = int(round(spot / 50) * 50)
    ser = {}
    for opt in ("CE", "PE"):
        one = opt1m.get((day, opt, strike), {})
        ser[opt] = fold3(one)
    if len(ser["CE"]) < 60 or len(ser["PE"]) < 60:
        skipped.append((day.isoformat(), strike, len(ser["CE"]), len(ser["PE"])))
        day += timedelta(days=1); continue
    m.DAY = day.isoformat()
    st = dict(expiry="", strike=strike, key=str(strike), spot=spot,
              series={o: m.Series(f"NIFTY {strike} {o}") for o in ("CE", "PE")},
              trades=[], open={}, sl_hits=set(), stopped=False, armed={},
              s_sl_hits=set(), s_stopped=False)
    CLOSED.clear()
    allt = sorted(set(b["t"] for o in ser for b in ser[o]))
    by = {o: {b["t"]: b for b in ser[o]} for o in ser}
    for t in allt:
        end = t + timedelta(minutes=m.TF_MIN)
        if end.hour * 60 + end.minute > 15 * 60 + 27:
            break
        CUR[0] = end
        for o in ("CE", "PE"):
            b = by[o].get(t)
            if b:
                st["series"][o].bars.append(dict(b))
                m.handle_bar(st, "NIFTY", o, st["series"][o])
    for slot, tr in list(st["open"].items()):
        last = None
        for mt, v in sorted(opt1m[(day, tr.opt, strike)].items()):
            if mt.hour * 60 + mt.minute <= 15 * 60 + 29:
                last = v[3]
        if last is not None:
            tr.force_close(last)
        CLOSED.append(tr)
    for tr in CLOSED:
        if tr.side != "SELL":
            continue
        g = tr.gross() if tr.filled else 0.0
        ch = charges(tr) if tr.filled else 0.0
        rows.append(dict(date=day.isoformat(), weekday=day.strftime("%a"), strike=strike, opt=tr.opt,
                         signal_time=tr.signal_time, fill_time=tr.fill_time or "", sell_entry=tr.entry,
                         sl=tr.sl, risk=tr.risk, target=tr.t1,
                         exit=tr.lot1_exit if tr.lot1_exit is not None else "",
                         qty=2 * tr.lot, outcome=(tr.outcome or "no fill").strip(),
                         gross_pnl=round(g, 2), charges=ch, net_pnl=round(g - ch, 2)))
    day += timedelta(days=1)

rows.sort(key=lambda r: (r["date"], r["fill_time"] or r["signal_time"]))
cum = peak = dd = 0.0
for r in rows:
    cum += r["net_pnl"]; r["cum_net"] = round(cum, 2)
    peak = max(peak, cum); dd = min(dd, cum - peak)
fl = [r for r in rows if r["fill_time"]]
mon = defaultdict(lambda: dict(trades=0, wins=0, gross=0.0, charges=0.0, net=0.0))
for r in fl:
    x = mon[r["date"][:7]]
    x["trades"] += 1; x["wins"] += r["net_pnl"] > 0
    x["gross"] += r["gross_pnl"]; x["charges"] += r["charges"]; x["net"] += r["net_pnl"]
summ = dict(start=START.isoformat(), end=END.isoformat(),
            days=len({r["date"] for r in rows} | set()), trades=len(fl),
            no_fill=len(rows) - len(fl), wins=sum(r["net_pnl"] > 0 for r in fl),
            gross=round(sum(r["gross_pnl"] for r in fl)), charges=round(sum(r["charges"] for r in fl)),
            net=round(cum), max_dd=round(dd),
            by_outcome={k: sum(1 for r in fl if r["outcome"] == k) for k in {r["outcome"] for r in fl}},
            by_opt={o: round(sum(r["net_pnl"] for r in fl if r["opt"] == o)) for o in ("CE", "PE")},
            tuesday_net=round(sum(r["net_pnl"] for r in fl if r["weekday"] == "Tue")),
            monthly={k: {a: round(b) for a, b in v.items()} for k, v in sorted(mon.items())},
            skipped_days=skipped)
os.makedirs("data", exist_ok=True)
with open("data/nifty_habb_sell_bt_trades.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["date"])
    w.writeheader(); w.writerows(rows)
json.dump(summ, open("data/nifty_habb_sell_bt_summary.json", "w"), indent=1)
print(json.dumps(summ, indent=1))
