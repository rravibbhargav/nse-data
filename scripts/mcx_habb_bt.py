#!/usr/bin/env python3
"""Multi-day backtest of the MCX futures HA-BB paper engine (scripts/mcx_ha_bb_paper.py) on
CRUDEOIL and NATURALGAS. The engine's own handle_bar / Trade / Series / news-halt code is
run unchanged on Dhan 1-min futures candles folded into 3-min bars, one day at a time,
from 09:00 IST until its square-off time (5 min before MCX close); a trade still open
then is closed at that bar's close. Near-month = the contract with the biggest volume
that day; days where even that contract was thin are skipped.
Writes data/mcx_habb_bt_trades.csv and data/mcx_habb_bt_summary.json.
usage: mcx_habb_bt.py [fetch] [DAY=YYYY-MM-DD for a single-day check]"""
import csv, gzip, json, os, sys, time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(__file__))
import mcx_ha_bb_paper as m

IST = timezone(timedelta(hours=5, minutes=30))
RAW = "data/mcx_habb_1m.csv.gz"
DAYS = int(os.environ.get("BT_DAYS", "183"))
VOL_FRAC = float(os.environ.get("VOL_FRAC", "0.25"))
CUR = [datetime.now(IST)]
m.now = lambda: CUR[0]
m.tg = lambda *a, **k: None
m.write_log = lambda tr: None


def contracts():
    ids = {}
    if os.path.exists("data/mcx_breadth_ids.json"):
        for sid, x in json.load(open("data/mcx_breadth_ids.json"))["ids"].items():
            ids[sid] = x["sym"]
    live = defaultdict(list)
    for r in json.load(open("data/mcx_breadth_probe.json"))["scrip_rows"]:
        ts = r["SEM_TRADING_SYMBOL"]
        if r["SEM_INSTRUMENT_NAME"] == "FUTCOM" and (ts.startswith("CRUDEOIL-") or ts.startswith("NATURALGAS-")):
            live[ts.split("-")[0]].append((r["SEM_EXPIRY_DATE"], r["SEM_SMST_SECURITY_ID"]))
    for sym, xs in live.items():                 # only the two nearest live contracts trade enough
        for _, sid in sorted(xs)[:2]:
            ids[sid] = sym
    return ids


def fetch():
    end = datetime.now(IST).date()
    start = end - timedelta(days=DAYS + 7)
    rows = []
    for sid, sym in sorted(contracts().items()):
        a = start
        while a <= end:
            b = min(a + timedelta(days=88), end)
            d = m.dhan("/charts/intraday", {"securityId": sid, "exchangeSegment": "MCX_COMM", "instrument": "FUTCOM",
                                            "interval": "1", "oi": False, "fromDate": f"{a} 08:00:00",
                                            "toDate": f"{b} 23:59:00"})
            time.sleep(0.4)
            for i, t in enumerate((d or {}).get("timestamp") or []):
                rows.append((sym, sid, int(t), d["open"][i], d["high"][i], d["low"][i], d["close"][i], d["volume"][i]))
            a = b + timedelta(days=1)
        print("fetched", sym, sid, len(rows), flush=True)
    with gzip.open(RAW, "wt", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sym", "sid", "t", "o", "h", "l", "c", "v"])
        w.writerows(rows)


def load():
    data = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))   # sym -> day -> sid -> 1m bars
    with gzip.open(RAW, "rt") as f:
        for r in csv.DictReader(f):
            t = datetime.fromtimestamp(int(r["t"]), timezone.utc).astimezone(IST)
            data[r["sym"]][t.date()][r["sid"]].append(
                (t, float(r["o"]), float(r["h"]), float(r["l"]), float(r["c"]), float(r["v"])))
    return data


def fold3(one):
    bars = {}
    for t, o, h, l, c, v in sorted(one):
        if t.hour < 9:
            continue
        b = t.replace(minute=(t.minute // m.TF_MIN) * m.TF_MIN, second=0, microsecond=0)
        if b not in bars:
            bars[b] = dict(t=b, o=o, h=h, l=l, c=c)
        else:
            x = bars[b]
            x["h"], x["l"], x["c"] = max(x["h"], h), min(x["l"], l), c
    return [bars[k] for k in sorted(bars)]


def charges(tr):
    lot = tr.lot
    sgn_long = tr.side == "LONG"
    entry_val = 2 * lot * tr.entry
    exit_val = lot * (tr.lot1_exit + tr.lot2_exit)
    buys, sells = (entry_val, exit_val) if sgn_long else (exit_val, entry_val)
    orders = 1 + (1 if tr.outcome and tr.outcome.startswith("SL hit") else 2)
    turn = buys + sells
    brok = 20.0 * orders
    exch, sebi = turn * 0.000021, turn * 0.000001
    return round(brok + exch + sebi + sells * 0.0001 + buys * 0.00002 + 0.18 * (brok + exch + sebi), 2)


def run_day(sym, day, bars, fut):
    m.DAY = day.isoformat()
    CUR[0] = datetime(day.year, day.month, day.day, 9, 0, tzinfo=IST)
    sq = m.hm(m.squareoff_t())
    st = dict(under="", fut=fut, series=m.Series(), trades=[], open=None, sl_hits=set(),
              stopped=False, armed={}, done=False)
    last = None
    for b in bars:
        end = b["t"] + timedelta(minutes=m.TF_MIN)
        if end.hour * 60 + end.minute > sq:
            break
        CUR[0] = end
        st["series"].bars.append(b)
        m.handle_bar(st, sym, st["series"])
        last = b
    if st["open"] is not None:
        tr = st["open"]
        if tr.force_close(last["c"]):
            pass
        else:
            tr.outcome = "no fill (square-off)"
        st["trades"].append(tr)
    out = []
    for t in st["trades"]:
        if not t.filled or t.lot1_exit is None:
            continue
        ch = charges(t)
        out.append(dict(date=day.isoformat(), sym=sym, contract=fut, side=t.side, signal=t.signal_time,
                        fill=t.fill_time, entry=t.entry, sl=t.sl, t1=t.t1, t2=t.t2, lot1_exit=t.lot1_exit,
                        lot2_exit=t.lot2_exit, qty=2 * t.lot, outcome=t.outcome, gross=t.gross(),
                        charges=ch, net=round(t.gross() - ch, 2)))
    return out, st["stopped"]


def stats(tr):
    if not tr:
        return dict(trades=0)
    net = [t["net"] for t in tr]
    cum = peak = dd = 0.0
    for x in net:
        cum += x
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
    month = defaultdict(float)
    for t in tr:
        month[t["date"][:7]] += t["net"]
    wins = sum(1 for x in net if x > 0)
    oc = defaultdict(int)
    for t in tr:
        oc[t["outcome"].strip()] += 1
    return dict(trades=len(tr), wins=wins, win_pct=round(100 * wins / len(tr), 1),
                gross=round(sum(t["gross"] for t in tr)), charges=round(sum(t["charges"] for t in tr)),
                net=round(sum(net)), max_dd=round(dd),
                best_month=[max(month, key=month.get), round(max(month.values()))],
                worst_month=[min(month, key=month.get), round(min(month.values()))],
                months={k: round(v) for k, v in sorted(month.items())}, outcomes=dict(oc))


def main(only_day=None):
    data = load()
    allt, cover = [], {}
    names = {sid: sym for sid, sym in contracts().items()}
    for sym, days in data.items():
        vol = {d: {sid: sum(x[5] for x in bs) for sid, bs in v.items()} for d, v in days.items()}
        top = sorted(max(v.values()) for d, v in vol.items() if d.weekday() < 5)
        floor = top[len(top) * 3 // 4] * VOL_FRAC if top else 0
        used, skipped = [], 0
        for day in sorted(days):
            if only_day and day.isoformat() != only_day:
                continue
            if day.weekday() >= 5 or day < datetime.now(IST).date() - timedelta(days=DAYS):
                continue
            sid = max(vol[day], key=vol[day].get)
            if not only_day and vol[day][sid] < floor:
                skipped += 1
                continue
            bars = fold3(days[day][sid])
            if len(bars) < 30:
                continue
            tr, stopped = run_day(sym, day, bars, sid)
            allt += tr
            used.append(day.isoformat())
        cover[sym] = dict(days=len(used), thin_days_skipped=skipped, first=used[0] if used else None,
                          last=used[-1] if used else None)
    allt.sort(key=lambda t: (t["date"], t["fill"] or t["signal"]))
    res = {"coverage": cover, "ALL": stats(allt)}
    for sym in data:
        res[sym] = stats([t for t in allt if t["sym"] == sym])
    tag = f"_{only_day}" if only_day else ""
    with open(f"data/mcx_habb_bt_trades{tag}.csv", "w", newline="") as f:
        cols = ["date", "sym", "contract", "side", "signal", "fill", "entry", "sl", "t1", "t2", "lot1_exit",
                "lot2_exit", "qty", "outcome", "gross", "charges", "net"]
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(allt)
    json.dump(res, open(f"data/mcx_habb_bt_summary{tag}.json", "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str)[:4000])


if __name__ == "__main__":
    args = sys.argv[1:]
    if "fetch" in args or not os.path.exists(RAW):
        fetch()
    day = next((a.split("=", 1)[1] for a in args if a.startswith("DAY=")), None)
    if day:
        main(day)
    main()
