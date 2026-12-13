#!/usr/bin/env python3
"""1-year backtest of the scheduled intraday paper engine's rules (scripts/intraday_breadth_paper.py)
on MCX CRUDEOIL and NATURALGAS near-month futures, 5-min Dhan candles.

Taken as-is from the engine (its own functions are imported and run unchanged):
  counter-colour 5-min candle whose volume is below every earlier candle of the day ->
  stop order at its low (SHORT) / high (LONG), SL = other end; order shifts to a newer
  signal; cancelled when a candle CLOSES past the signal candle's far end; no signal on the
  first 3 candles; T1 = 1:2 -> half out, SL to cost; rest trails the 10 EMA close;
  SL first if SL and T1 fall in one candle; one trade per side per day; Rs 2500 risk.
Cannot apply to a single commodity and so skipped: NIFTY 500 advance/decline direction,
sector pick, F&O stock pick, MIS margin cap.
  variant "both": no direction filter, LONG and SHORT setups both watched every day.
  variant "dir" : one side per day from the 09:20 candle close vs previous day's close.
MCX specifics: day 09:00 -> close (23:30 US summer / 23:55 US winter); square-off 15 min
before close (like 15:15 on NSE); qty in mini-lot steps (CRUDEOILM 10 bbl, NATGASMINI 250
mmBtu), even number of mini lots, at least 2, else skip.
Writes data/mcx_breadth_bt_trades.csv, data/mcx_breadth_bt_summary.json"""
import csv, gzip, json, os, sys, time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(__file__))
import intraday_breadth_paper as E
import mcx_ha_bb_paper as M

IST = timezone(timedelta(hours=5, minutes=30))
E.MAX_POS_VALUE = 1e18
E.tg = lambda *a, **k: None
RISK = E.RISK
MINILOT = {"CRUDEOIL": 10, "NATURALGAS": 250}
RAW = "data/mcx_breadth_5m.csv.gz"
DAYS = int(os.environ.get("BT_DAYS", "183"))
VOL_FRAC = float(os.environ.get("VOL_FRAC", "0.25"))   # skip days the best contract was thin (not yet near-month)


def contracts():
    ids = {}
    if os.path.exists("data/mcx_breadth_ids.json"):
        for sid, x in json.load(open("data/mcx_breadth_ids.json"))["ids"].items():
            ids[sid] = x["sym"]
    for r in json.load(open("data/mcx_breadth_probe.json"))["scrip_rows"]:
        ts = r["SEM_TRADING_SYMBOL"]
        if r["SEM_INSTRUMENT_NAME"] == "FUTCOM" and (ts.startswith("CRUDEOIL-") or ts.startswith("NATURALGAS-")):
            ids[r["SEM_SMST_SECURITY_ID"]] = ts.split("-")[0]
    return ids


def fetch():
    end = datetime.now(IST).date()
    start = end - timedelta(days=DAYS + 10)
    rows = []
    for sid, sym in sorted(contracts().items()):
        a = start
        while a <= end:
            b = min(a + timedelta(days=88), end)
            d = M.dhan("/charts/intraday", {"securityId": sid, "exchangeSegment": "MCX_COMM", "instrument": "FUTCOM",
                                            "interval": "5", "oi": False, "fromDate": f"{a} 08:00:00", "toDate": f"{b} 23:59:00"})
            time.sleep(0.3)
            for i, t in enumerate((d or {}).get("timestamp") or []):
                rows.append((sym, sid, int(t), d["open"][i], d["high"][i], d["low"][i], d["close"][i], d["volume"][i]))
            a = b + timedelta(days=1)
        print("fetched", sym, sid, len(rows), flush=True)
    with gzip.open(RAW, "wt", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sym", "sid", "t", "o", "h", "l", "c", "v"])
        w.writerows(rows)


def load():
    data = defaultdict(lambda: defaultdict(list))      # sym -> sid -> bars
    with gzip.open(RAW, "rt") as f:
        for r in csv.DictReader(f):
            t = datetime.fromtimestamp(int(r["t"]), timezone.utc).astimezone(IST)
            data[r["sym"]][r["sid"]].append(dict(t=t, o=float(r["o"]), h=float(r["h"]), l=float(r["l"]),
                                                 c=float(r["c"]), v=float(r["v"])))
    for sym in data:
        for sid in data[sym]:
            data[sym][sid].sort(key=lambda b: b["t"])
    return data


def charges(tr, sym):
    buys = sells = 0.0
    orders = 1 + len(tr.exits)
    for r, px, q in tr.exits:
        if tr.side == "LONG":
            sells += px * q
        else:
            buys += px * q
    if tr.side == "LONG":
        buys += tr.entry * tr.qty
    else:
        sells += tr.entry * tr.qty
    turn = buys + sells
    brok = 20.0 * orders
    exch = turn * 0.000021
    sebi = turn * 0.000001
    ctt = sells * 0.0001
    stamp = buys * 0.00002
    gst = 0.18 * (brok + exch + sebi)
    return round(brok + exch + sebi + ctt + stamp + gst, 2)


def sqoff_bar_start(d):
    close = (23, 30) if M.us_dst(d) else (23, 55)
    mins = close[0] * 60 + close[1] - 20       # bar that ends 15 min before close
    return mins


def run_day(sym, day, tod, hist, sides):
    closes = [b["c"] for b in hist]
    e = E.ema(closes)
    off = len(hist) - len(tod)
    sq = sqoff_bar_start(day)
    out = []
    for side in sides:
        tr = E.Trade(sym, side)
        last = None
        for i, c in enumerate(tod):
            mins = c["t"].hour * 60 + c["t"].minute
            if mins > sq:
                break
            last = c
            ev = e[off + i]
            E.step(tr, c, ev)
            if tr.state in ("WATCH", "PENDING"):
                prev = [x["v"] for x in tod[:i]]
                msg = E.resolve_pending(tr, c, min(prev) if prev else None, i >= 3)
                if tr.state == "PENDING" and tr.sig is c:          # just armed: lot rounding
                    units = int(RISK // abs(tr.sl - tr.entry))
                    lots = units // MINILOT[sym]
                    lots -= lots % 2
                    if lots < 2:
                        tr.state = "WATCH"
                        tr.entry = tr.sl = tr.t1 = None
                        tr.qty = tr.qty_open = 0
                    else:
                        tr.qty = tr.qty_open = lots * MINILOT[sym]
            if tr.state == "CLOSED":
                break
        if tr.state == "OPEN" and last is not None:
            E.force_close(tr, last["c"], "SQOFF")
        if tr.exits:
            risk = abs(tr.entry - (tr.sig["l"] if side == "LONG" else tr.sig["h"]))
            ch = charges(tr, sym)
            out.append(dict(date=str(day), sym=sym, side=side, signal=tr.sig["t"].strftime("%H:%M"),
                            entry=round(tr.entry, 2), sl=round(tr.sig["l"] if side == "LONG" else tr.sig["h"], 2),
                            t1=round(tr.t1, 2), qty=tr.qty,
                            exits=" ".join(f"{r}@{p:.2f}x{q}" for r, p, q in tr.exits),
                            gross=round(tr.pnl, 2), charges=ch, net=round(tr.pnl - ch, 2),
                            R=round(tr.pnl / (risk * tr.qty), 2) if risk else 0))
    return out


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
    return dict(trades=len(tr), wins=wins, win_pct=round(100 * wins / len(tr), 1),
                gross=round(sum(t["gross"] for t in tr)), charges=round(sum(t["charges"] for t in tr)),
                net=round(sum(net)), avg_R=round(sum(t["R"] for t in tr) / len(tr), 2),
                max_dd=round(dd), best_month=max(month.items(), key=lambda k: k[1]),
                worst_month=min(month.items(), key=lambda k: k[1]),
                months={k: round(v) for k, v in sorted(month.items())})


def backtest():
    data = load()
    allt = {"both": [], "dir": []}
    cover = {}
    for sym, by_sid in data.items():
        days = defaultdict(dict)                    # day -> sid -> volume
        for sid, bars in by_sid.items():
            for b in bars:
                days[b["t"].date()][sid] = days[b["t"].date()].get(sid, 0) + b["v"]
        used = []
        top = sorted(max(v.values()) for d, v in days.items() if d.weekday() < 5)
        floor = top[len(top) * 3 // 4] * VOL_FRAC if top else 0      # 75th pct day volume x frac
        skipped = 0
        for day in sorted(days):
            if day.weekday() >= 5 or day < datetime.now(IST).date() - timedelta(days=DAYS):
                continue
            sid = max(days[day], key=days[day].get)
            if days[day][sid] < floor:
                skipped += 1
                continue
            bars = by_sid[sid]
            hist = [b for b in bars if b["t"].date() <= day and b["t"].date() >= day - timedelta(days=6)]
            tod = [b for b in hist if b["t"].date() == day and b["t"].hour >= 9]
            if len(tod) < 20:
                continue
            used.append((str(day), sid))
            allt["both"] += run_day(sym, day, tod, hist, ["LONG", "SHORT"])
            pc = [b for b in bars if b["t"].date() < day]
            b920 = [b for b in tod if b["t"].hour == 9 and b["t"].minute == 20]
            if pc and b920:
                side = "LONG" if b920[0]["c"] > pc[-1]["c"] else "SHORT"
                allt["dir"] += run_day(sym, day, tod, hist, [side])
        cover[sym] = dict(days=len(used), thin_days_skipped=skipped, first=used[0][0] if used else None, last=used[-1][0] if used else None,
                          contracts=sorted({s for _, s in used}))
    res = {"coverage": cover}
    for v, tr in allt.items():
        res[v] = {"ALL": stats(tr)}
        for sym in data:
            res[v][sym] = stats([t for t in tr if t["sym"] == sym])
    with open("data/mcx_breadth_bt_trades.csv", "w", newline="") as f:
        cols = ["variant", "date", "sym", "side", "signal", "entry", "sl", "t1", "qty", "exits", "gross", "charges", "net", "R"]
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for v, tr in allt.items():
            for t in tr:
                w.writerow(dict(variant=v, **t))
    json.dump(res, open("data/mcx_breadth_bt_summary.json", "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str)[:5000])


if __name__ == "__main__":
    if "fetch" in sys.argv[1:] or not os.path.exists(RAW):
        fetch()
    backtest()
