#!/usr/bin/env python3
"""SKT Squeeze screener (paper alerts only, places NO orders).

Rule (backtested 25 Nov-24 Dec 2026 on options' own 15-min charts, see research in
option-squeeze-screener): on a stock CALL option's own 15-min chart, Heikin Ashi SuperTrend(10,3)
- line stays flat (moves <=0.2% of price per candle) and GREEN for N candles (N=25 or 40),
- premium at the start of the flat is >=60% of the highest daily close in the 5 days before (no crash),
- premium range inside the flat <= 1.5x (quiet base),
- then the line lifts and the candle closes above the whole base with volume >= 2.5x the base average.
Universe: Nifty 100 stocks only (28 Dec 2026 - pehle saare F&O stocks the, 1614 contracts,
jisse har scan 405 s lagta tha aur Dhan rate-limit (805) se baaki engines bhookhe reh jaate the).
CE, 4-13% OTM, 12-35 days to expiry, premium >=2 and <=1.2% of stock price.
Alerts: "Squeeze 25" / "Squeeze 40" (both if the flat was 40+). Scans every 15 min 09:45-15:15 IST.

Usage: squeeze_screener.py live
       squeeze_screener.py replay YYYY-MM-DD[,YYYY-MM-DD]   (no Telegram, prints what would fire)
Env: DHAN_ACCESS_TOKEN, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
"""
import csv, datetime as dt, os, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from html import escape
sys.path.insert(0, os.path.dirname(__file__))
import call_screener as cs

IST = cs.IST
EPS, NS, MIN_BARS = 0.002, (25, 40), 60
SCAN_START, SCAN_END, SCAN_EVERY = (9, 45), (15, 15), 15
T0 = time.time()
MAX_RUN = 5 * 3600 + 25 * 60     # GitHub stops a job at 6 h, so hand over to a fresh job before that
RESUME = os.environ.get("SQ_RESUME") == "1"
SIGNALS_CSV = "data/squeeze_signals.csv"
NIFTY100_SNAPSHOT = "data/nifty100_list.csv"
COOLDOWN_DAYS = 7
FOOT = "<i>Private research screener (paper). Not a buy/sell recommendation. No orders placed.</i>"
log, tg = cs.log, cs.tg


# ---------------------------------------------------------------- HA SuperTrend(10,3)
def ha_supertrend(o, h, l, c, period=10, mult=3.0):
    n = len(c)
    hac = [(o[i] + h[i] + l[i] + c[i]) / 4 for i in range(n)]
    hao = [0.0] * n; hao[0] = (o[0] + c[0]) / 2
    for i in range(1, n):
        hao[i] = (hao[i - 1] + hac[i - 1]) / 2
    hah = [max(h[i], hao[i], hac[i]) for i in range(n)]
    hal = [min(l[i], hao[i], hac[i]) for i in range(n)]
    tr = [hah[0] - hal[0]] + [max(hah[i] - hal[i], abs(hah[i] - hac[i - 1]), abs(hal[i] - hac[i - 1]))
                              for i in range(1, n)]
    atr = [None] * n
    if n >= period:
        atr[period - 1] = sum(tr[:period]) / period
        for i in range(period, n):
            atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
    up = [None] * n; dn = [None] * n; st = [None] * n; d = [1] * n
    for i in range(n):
        if atr[i] is None:
            continue
        src = (hah[i] + hal[i]) / 2
        up[i], dn[i] = src - mult * atr[i], src + mult * atr[i]
        if i > 0 and atr[i - 1] is not None:
            if hac[i - 1] > up[i - 1]: up[i] = max(up[i], up[i - 1])
            if hac[i - 1] < dn[i - 1]: dn[i] = min(dn[i], dn[i - 1])
            d[i] = d[i - 1]
            if d[i - 1] == -1 and hac[i] > dn[i - 1]: d[i] = 1
            elif d[i - 1] == 1 and hac[i] < up[i - 1]: d[i] = -1
        st[i] = up[i] if d[i] == 1 else dn[i]
    return st, d


def check(bars, i):
    """Rule at closed bar i. -> None or dict(levels=[25,40..], flat, rng, volx)."""
    o = [b["o"] for b in bars]; h = [b["h"] for b in bars]; l = [b["l"] for b in bars]
    c = [b["c"] for b in bars]; v = [b["v"] for b in bars]
    st, dr = ha_supertrend(o, h, l, c)
    run = [0] * len(bars)
    for j in range(1, i + 1):
        if st[j - 1] is not None and st[j] is not None and dr[j] == dr[j - 1] \
                and abs(st[j] - st[j - 1]) <= EPS * max(c[j], 1):
            run[j] = run[j - 1] + 1
    if not (run[i] == 0 and run[i - 1] >= NS[0] and st[i] > st[i - 1] and dr[i] == 1):
        return None
    fs = i - 1 - run[i - 1]                       # bar where the flat began
    if fs < 0 or any(dr[j] != 1 for j in range(fs, i)):
        return None
    dayc = {}
    for b in bars[:fs]:
        dayc[b["t"].date()] = b["c"]
    prev = list(dayc.values())[-5:]
    if len(prev) < 2 or c[fs] < 0.6 * max(prev):
        return None
    fc, fv = c[fs:i], v[fs:i]
    rng = max(fc) / max(min(fc), 0.05)
    vavg = max(sum(fv) / len(fv), 1)
    if rng > 1.5 or not (c[i] > max(fc) and v[i] >= 2.5 * vavg):
        return None
    return dict(levels=[n for n in NS if run[i - 1] >= n], flat=run[i - 1], rng=round(rng, 2),
                volx=round(v[i] / vavg, 1), base_lo=min(fc), base_hi=max(fc), st=round(st[i], 2))


# ---------------------------------------------------------------- universe
def nifty100():
    """Nifty 100 symbols -- NSE archive se, warna repo me saved copy se. set() = dono fail."""
    syms = [s for s in cs.archive_csv("ind_nifty100list.csv") if s != "SYMBOL"]
    if len(syms) >= 90:
        try:
            with open(NIFTY100_SNAPSHOT, "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["Symbol"])
                w.writerows([[x] for x in sorted(set(syms))])
        except Exception as e:
            log("nifty100 snapshot save fail", e)
        return set(syms)
    log("nifty100 online list chhoti/nahi mili", len(syms))
    try:
        with open(NIFTY100_SNAPSHOT, newline="", encoding="utf-8", errors="ignore") as f:
            saved = {(r.get("Symbol") or "").strip().upper() for r in csv.DictReader(f)}
        saved.discard("")
        log("nifty100 saved copy use ki", len(saved))
        return saved
    except Exception as e:
        log("nifty100 saved copy bhi nahi mili", e)
        return set()


def contracts(day):
    """Live CE contracts 4-13% OTM, 12-35 DTE. -> list of dict(sym, sid, exp, strike, lot, spot)."""
    eqmap = cs.scrip()[0]
    lots = cs.scrip()[1]
    univ = nifty100()
    if not univ:
        log("universe empty: Nifty 100 list na online mili na saved copy")
        return []
    rows = []
    with open("/tmp/dhan_scrip.csv", newline="", encoding="utf-8", errors="ignore") as f:
        for r in csv.DictReader(f):
            if r.get("SEM_EXM_EXCH_ID") != "NSE" or r.get("SEM_INSTRUMENT_NAME") != "OPTSTK" \
                    or r.get("SEM_OPTION_TYPE") != "CE":
                continue
            sym = r["SEM_TRADING_SYMBOL"].split("-")[0].strip()
            if sym not in lots or sym not in univ:
                continue
            try:
                exp = dt.date.fromisoformat(r.get("SEM_EXPIRY_DATE", "")[:10])
            except ValueError:
                continue
            if 12 <= (exp - day).days <= 35:
                rows.append(dict(sym=sym, sid=r["SEM_SMST_SECURITY_ID"], exp=exp,
                                 strike=float(r.get("SEM_STRIKE_PRICE") or 0), lot=lots[sym]))
    spots = {}
    log("candidate CE contracts", len(rows))
    for sym in sorted({r["sym"] for r in rows}):
        d = cs.daily(eqmap[sym], "NSE_EQ", "EQUITY", day)
        if d:
            spots[sym] = d[-1]["c"]
    out = []
    for r in rows:
        s = spots.get(r["sym"])
        if s and 0.04 <= r["strike"] / s - 1 <= 0.13:
            out.append({**r, "spot": s})
    log("contracts", len(out), "stocks", len({r['sym'] for r in out}))
    return out


def fetch(k, day):
    b = cs.intraday(k["sid"], "NSE_FNO", "OPTSTK", day - dt.timedelta(days=21), day + dt.timedelta(days=1), "15")
    return [x for x in b if x["t"].date() <= day]


def closed(bars, t):
    return [b for b in bars if b["t"] + dt.timedelta(minutes=15) <= t]


def recent_alerts(day):
    last = {}
    if os.path.exists(SIGNALS_CSV):
        for r in csv.DictReader(open(SIGNALS_CSV)):
            try:
                last[r["stock"]] = max(last.get(r["stock"], dt.date.min), dt.date.fromisoformat(r["date"]))
            except Exception:
                pass
    return {s for s, d in last.items() if (day - d).days < COOLDOWN_DAYS}


def scan(cons, data, t, day):
    """-> best hit per stock (strike nearest 7% OTM) on the last closed bar ending at or before t."""
    hits = {}
    for k in cons:
        bars = closed(data.get(k["sid"]) or [], t)
        if len(bars) < MIN_BARS or bars[-1]["t"].date() != day:
            continue
        i = len(bars) - 1
        px = bars[i]["c"]
        if px < 2 or px > 0.012 * k["spot"]:
            continue
        r = check(bars, i)
        if not r:
            continue
        x = {**k, **r, "px": px, "bar": bars[i]["t"], "otm": k["strike"] / k["spot"] - 1}
        best = hits.get(k["sym"])
        if not best or abs(x["otm"] - 0.07) < abs(best["otm"] - 0.07):
            hits[k["sym"]] = x
    return list(hits.values())


def tag(x):
    return " + ".join(f"Squeeze {n}" for n in sorted(x["levels"], reverse=True))


def fmt(x):
    return (f"<b>🟢 {tag(x)}</b>\n<b>{escape(x['sym'])} {x['strike']:g} CE</b> {x['exp']:%d %b}\n"
            f"Premium ₹{x['px']:.2f} | Stock ₹{x['spot']:,.1f} ({x['otm'] * 100:.1f}% OTM) | Lot {x['lot']}\n"
            f"HA SuperTrend line {x['flat']} candles flat (green), base ₹{x['base_lo']:.2f}-{x['base_hi']:.2f}, "
            f"breakout candle {x['bar'] + dt.timedelta(minutes=15):%H:%M} volume {x['volx']}x\n"
            f"Paper plan: target 2x (₹{x['px'] * 2:.2f}), stop 50% (₹{x['px'] * 0.5:.2f}), max 10 days")


def save(rows):
    new = not os.path.exists(SIGNALS_CSV)
    with open(SIGNALS_CSV, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "time", "rule", "stock", "strike", "expiry", "premium", "stock_price", "otm_pct",
                        "lot", "flat_candles", "base_range_x", "breakout_vol_x"])
        for x in rows:
            w.writerow([x["bar"].date(), f"{x['bar'] + dt.timedelta(minutes=15):%H:%M}", tag(x), x["sym"],
                        x["strike"], x["exp"], x["px"], x["spot"], round(x["otm"] * 100, 1), x["lot"],
                        x["flat"], x["rng"], x["volx"]])


def fetch_all(cons, day):
    t0 = time.time()
    with ThreadPoolExecutor(3) as ex:
        out = dict(zip([k["sid"] for k in cons], ex.map(lambda k: fetch(k, day), cons)))
    log("fetched", len(cons), "contracts in", round(time.time() - t0), "s;", sum(1 for v in out.values() if v), "with bars")
    return out


def at(day, hm):
    return dt.datetime(day.year, day.month, day.day, hm[0], hm[1], tzinfo=IST)


def live():
    day = cs.now().date()
    if day.weekday() >= 5:
        log("weekend"); return
    if cs.now() > at(day, SCAN_END):
        log("too late for today"); return
    if not cs.TOK or not cs.daily("2885", "NSE_EQ", "EQUITY", day):   # RELIANCE daily bars = token check
        tg(f"<b>Squeeze screener</b> | {day:%d %b}\nDhan token kaam nahi kar raha, aaj scan nahi hoga. "
           f"Naya token GitHub secret mein daaliye.")
        return
    cons = contracts(day)
    if not cons:
        tg(f"<b>Squeeze screener</b> | {day:%d %b}\nAaj koi contract nahi mila (data problem), scan band."); return
    skip = recent_alerts(day)
    t = at(day, SCAN_START)
    while cs.now() > t + dt.timedelta(minutes=SCAN_EVERY):
        t += dt.timedelta(minutes=SCAN_EVERY)
    started, total, scans = False, [], 0
    while t <= at(day, SCAN_END):
        wait = (t + dt.timedelta(seconds=20) - cs.now()).total_seconds()
        if time.time() - T0 + max(wait, 0) + 600 > MAX_RUN:
            log("handing over to a fresh job")
            r = subprocess.run(["gh", "workflow", "run", "squeeze-screener.yml", "-f", "resume=1"],
                               capture_output=True, text=True)
            log("handover", r.returncode, r.stderr[:200])
            if r.returncode != 0:
                tg(f"<b>Squeeze screener</b> | {day:%d %b}\nAfternoon scans start nahi ho paaye (job handover fail).")
            return
        while cs.now() < t + dt.timedelta(seconds=20):
            time.sleep(10)
        scans += 1
        t0 = time.time()
        data = fetch_all(cons, day)
        today = sum(1 for b in data.values() if b and b[-1]["t"].date() == day)
        if not today:
            if t >= at(day, (10, 15)):
                tg(f"<b>Squeeze screener</b> | {day:%d %b}\nAaj market data nahi mila (chhutti ya feed band), scan band.")
                return
            t += dt.timedelta(minutes=SCAN_EVERY); continue
        if not started:
            started = True
            if not RESUME:
                tg(f"<b>Squeeze screener</b> | {day:%d %b}\n{len(cons)} call contracts "
                   f"({len({k['sym'] for k in cons})} stocks) scan mein. Har {SCAN_EVERY} min, 9:45 se 3:15 tak. "
                   f"Har alert par likha hoga Squeeze 25 ya Squeeze 40.\n{FOOT}")
        hits = [x for x in scan(cons, data, cs.now(), day) if x["sym"] not in skip]
        log("scan", f"{t:%H:%M}", "fetch", round(time.time() - t0), "s", [(x["sym"], x["levels"]) for x in hits])
        if hits:
            save(hits)
            for x in hits:
                tg(f"{fmt(x)}\n{FOOT}")
            skip.update(x["sym"] for x in hits)
            total += hits
        t += dt.timedelta(minutes=SCAN_EVERY)
    names = ", ".join(f"{r['stock']} ({r['rule']})" for r in csv.DictReader(open(SIGNALS_CSV))
                      if r["date"] == str(day)) if os.path.exists(SIGNALS_CSV) else ""
    names = names or "koi nahi"
    tg(f"<b>Squeeze screener</b> | {day:%d %b} band\n{scans} scan hue. Aaj ke alert: {escape(names)}\n{FOOT}")


def replay(dates):
    """Test on past days with today's live contracts. No Telegram."""
    for ds in dates.split(","):
        day = dt.date.fromisoformat(ds.strip())
        cons = contracts(day)
        data = fetch_all(cons, day)
        t = at(day, SCAN_START)
        sent = set()
        while t <= at(day, (15, 30)):          # replay also shows 15:00-15:30 hits
            for x in scan(cons, data, t, day):
                if x["sym"] in sent:
                    continue
                sent.add(x["sym"])
                print("REPLAY", day, f"{t:%H:%M}", tag(x), x["sym"], x["strike"], x["exp"], x["px"],
                      x["flat"], x["rng"], x["volx"], flush=True)
            t += dt.timedelta(minutes=SCAN_EVERY)
        print("REPLAY DONE", day, "alerts", len(sent), flush=True)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "replay":
        replay(sys.argv[2])
    else:
        live()
