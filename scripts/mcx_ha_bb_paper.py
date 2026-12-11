#!/usr/bin/env python3
"""SKT HA + Bollinger option PAPER engine for MCX - CRUDEOIL and NATURALGAS, BUY only.

Same rules as the Nifty/Sensex BUY side (scripts/ha_bb_option_paper.py):
  3-min Heikin Ashi on the ATM CE and PE premium, Bollinger(20, 2) on HA close.
  Premium touches the LOWER band, then the first GREEN HA candle -> buy above its HIGH.
  SL = HA low of the preceding red candle - 1 point.
  2 lots: lot 1 exits at 1:2, then lot 2 SL -> cost to cost, lot 2 exits at 1:3.
  SL hit in BOTH CE and PE of a symbol -> no new trade in that symbol today.

MCX specifics (user, 11 Dec 2026):
  - runs from 09:00 IST; ATM strike fixed from the underlying futures price at ~09:01
    (MCX has no NSE-style pre-open), kept for the whole day
  - current (nearest) option expiry; an option series expiring TODAY is skipped
  - square-off a few minutes before MCX close (23:55 IST in US winter, 23:30 in US summer)

GitHub kills a job at 6 hours and the Dhan token (24h, refreshed each evening) is read
only when a job starts, so the day runs as a chain of short jobs that hand a state file
to each other: `segment HHMM` runs until HHMM IST, then saves state.

PAPER ONLY. No orders are placed.
Env: DHAN_ACCESS_TOKEN, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
"""
import csv
import json
import os
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
DHAN_TOKEN = os.environ.get("DHAN_ACCESS_TOKEN", "")


def _client_id_from_token(tok):
    try:
        import base64
        p = tok.split(".")[1]
        p += "=" * (-len(p) % 4)
        return str(json.loads(base64.urlsafe_b64decode(p)).get("dhanClientId", ""))
    except Exception:
        return ""


DHAN_CLIENT = os.environ.get("DHAN_CLIENT_ID", "") or _client_id_from_token(DHAN_TOKEN)
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")

SEG = "MCX_COMM"
BB_N, BB_K = 20, 2.0
RR1, RR2 = 2.0, 3.0
TF_MIN = 3
SL_BUFFER = 1.0
TICK = 0.05
POLL_GAP = 3.6
LOG_CSV = "data/mcx_ha_bb_paper_trades.csv"
STATUS_JSON = "data/mcx_habb_status.json"
STATE_JSON = os.environ.get("MCX_STATE", "mcx_state.json")

# lot = quantity multiplier of one lot (Crude 100 barrels, Natural Gas 1250 mmBtu)
SYMBOLS = {
    "CRUDEOIL":   dict(lot=100,  unit="bbl"),
    "NATURALGAS": dict(lot=1250, unit="mmBtu"),
}

OPEN_T = (9, 0)
STRIKE_T = (9, 1)
SCRIP_URLS = ["https://images.dhan.co/api-data/api-scrip-master.csv",
              "https://api.dhan.co/v2/instrument/MCX_COMM"]

DAY = None


def now():
    return datetime.now(IST)


def log(*a):
    print(f"[{now():%H:%M:%S}]", *a, flush=True)


def hm(t):
    return t[0] * 60 + t[1]


def mins_now():
    n = now()
    return n.hour * 60 + n.minute


def us_dst(d):
    m8 = date(d.year, 3, 8)
    start = m8 + timedelta(days=(6 - m8.weekday()) % 7)        # 2nd Sunday of March
    n1 = date(d.year, 11, 1)
    end = n1 + timedelta(days=(6 - n1.weekday()) % 7)          # 1st Sunday of November
    return start <= d < end


def close_t():
    return (23, 30) if us_dst(now().date()) else (23, 55)


def squareoff_t():
    c = hm(close_t()) - 5
    return (c // 60, c % 60)


def tg(msg):
    log("TG:", msg.replace("\n", " | ")[:300])
    if not (TG_TOKEN and TG_CHAT):
        return
    try:
        subprocess.run(["curl", "-s", "-o", "/dev/null", "-m", "20", "-X", "POST",
                        f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                        "--form-string", f"chat_id={TG_CHAT}",
                        "--form-string", "parse_mode=HTML",
                        "--form-string", f"text={msg}"],
                       capture_output=True, timeout=30)
    except Exception as e:
        log("tg fail", e)


AUTH_FAIL = False
LAST_ERR = ""


def dhan(path, body, retries=3):
    global AUTH_FAIL, LAST_ERR
    data = json.dumps(body)
    for _ in range(retries):
        try:
            r = subprocess.run(
                ["curl", "-s", "-m", "30", "-X", "POST", f"https://api.dhan.co/v2{path}",
                 "-H", "Content-Type: application/json", "-H", "Accept: application/json",
                 "-H", f"access-token: {DHAN_TOKEN}", "-H", f"client-id: {DHAN_CLIENT}",
                 "--data-binary", data],
                capture_output=True, text=True, timeout=45)
            d = json.loads(r.stdout)
            if isinstance(d, dict) and (d.get("status") == "failed" or d.get("errorCode")):
                LAST_ERR = str(d)[:200]
                log("api failed", path, LAST_ERR)
                if "808" in LAST_ERR or "Authentication" in LAST_ERR or "DH-901" in LAST_ERR:
                    AUTH_FAIL = True
                    return None
                time.sleep(4)
                continue
            AUTH_FAIL = False
            return d
        except Exception as e:
            LAST_ERR = f"{type(e).__name__} {str(e)[:120]}"
            log("api err", path, LAST_ERR)
            time.sleep(4)
    return None


# ------------------------------------------------------------------ instruments
def load_instruments():
    """Futures and options of CRUDEOIL / NATURALGAS from Dhan's scrip master."""
    path = "/tmp/mcx_scrip.csv"
    rows = None
    for url in SCRIP_URLS:
        cmd = ["curl", "-s", "-L", "-m", "180", "-o", path, url]
        if "api.dhan.co" in url:
            cmd[1:1] = ["-H", f"access-token: {DHAN_TOKEN}"]
        subprocess.run(cmd, capture_output=True, timeout=200)
        try:
            with open(path, newline="", encoding="utf-8", errors="replace") as f:
                rows = list(csv.DictReader(f))
            if rows and len(rows) > 100:
                log("scrip master", url, len(rows), "rows")
                break
        except Exception as e:
            log("scrip master read fail", url, e)
        rows = None
    if not rows:
        return None

    hdr = rows[0].keys()

    def col(*names):
        for n in names:
            if n in hdr:
                return n
        return None

    c_id = col("SEM_SMST_SECURITY_ID", "SECURITY_ID")
    c_ins = col("SEM_INSTRUMENT_NAME", "INSTRUMENT")
    c_sym = col("SEM_TRADING_SYMBOL", "SYMBOL_NAME", "DISPLAY_NAME")
    c_und = col("UNDERLYING_SYMBOL")
    c_exp = col("SEM_EXPIRY_DATE", "SM_EXPIRY_DATE")
    c_stk = col("SEM_STRIKE_PRICE", "STRIKE_PRICE")
    c_typ = col("SEM_OPTION_TYPE", "OPTION_TYPE")
    c_exch = col("SEM_EXM_EXCH_ID", "EXCH_ID")

    out = {s: dict(fut=[], opt={}) for s in SYMBOLS}
    for r in rows:
        if c_exch and r.get(c_exch, "MCX") != "MCX":
            continue
        ins = (r.get(c_ins) or "").strip()
        if ins not in ("FUTCOM", "OPTFUT"):
            continue
        name = None
        und = (r.get(c_und) or "").strip() if c_und else ""
        ts = (r.get(c_sym) or "").strip().upper()
        for s in SYMBOLS:
            if und == s or (not und and ts.startswith(s + "-")):
                name = s
        if not name:
            continue
        exp = (r.get(c_exp) or "")[:10]
        sid = (r.get(c_id) or "").strip()
        if not exp or not sid:
            continue
        if ins == "FUTCOM":
            out[name]["fut"].append((exp, sid))
        else:
            try:
                stk = round(float(r.get(c_stk) or 0), 2)
            except ValueError:
                continue
            typ = (r.get(c_typ) or "").strip().upper()
            out[name]["opt"][f"{exp}|{stk}|{typ}"] = sid
    for s in out:
        out[s]["fut"].sort()
        log(s, "futures", out[s]["fut"][:3], "options", len(out[s]["opt"]))
    return out


def pick_series(sym, inst):
    """(underlying futures secid, option expiry) of the nearest option series not expiring today."""
    today = now().date().isoformat()
    futs = [f for f in inst[sym]["fut"] if f[0] >= today]
    for fexp, fid in futs[:3]:
        d = dhan("/optionchain/expirylist", {"UnderlyingScrip": int(fid), "UnderlyingSeg": SEG})
        time.sleep(POLL_GAP)
        exps = sorted(e for e in (d or {}).get("data", []) or [] if e > today)
        if exps:
            return fid, exps[0]
    # fallback: option expiries straight from the scrip master
    oexp = sorted({k.split("|")[0] for k in inst[sym]["opt"] if k.split("|")[0] > today})
    if oexp:
        e = oexp[0]
        under = [f for f in futs if f[0] >= e]
        if under:
            return under[0][1], e
    return None, None


def chain(st):
    return dhan("/optionchain", {"UnderlyingScrip": int(st["under"]), "UnderlyingSeg": SEG,
                                 "Expiry": st["expiry"]})


# ------------------------------------------------------------------ candles
class Series:
    def __init__(self):
        self.bars = []
        self.cur = None
        self.cur_min = None

    def sample(self, px, ts):
        m = ts.replace(minute=(ts.minute // TF_MIN) * TF_MIN, second=0, microsecond=0)
        if self.cur_min != m:
            done = self.cur is not None
            if self.cur:
                self.bars.append(self.cur)
            self.cur_min = m
            self.cur = dict(t=m, o=px, h=px, l=px, c=px)
            return done
        c = self.cur
        c["h"] = max(c["h"], px)
        c["l"] = min(c["l"], px)
        c["c"] = px
        return False

    def ha(self):
        out = []
        for i, b in enumerate(self.bars):
            hc = (b["o"] + b["h"] + b["l"] + b["c"]) / 4.0
            ho = (b["o"] + b["c"]) / 2.0 if i == 0 else (out[-1]["ho"] + out[-1]["hc"]) / 2.0
            out.append(dict(t=b["t"], ho=ho, hc=hc, hh=max(b["h"], ho, hc), hl=min(b["l"], ho, hc),
                            o=b["o"], h=b["h"], l=b["l"], c=b["c"], green=hc > ho))
        return out

    def is_live(self, lookback=5):
        tail = self.bars[-lookback:]
        if len(tail) < lookback:
            return False
        if any(b["h"] != b["l"] for b in tail):
            return True
        return len({b["c"] for b in tail}) > 1

    def lower_band(self, ha, i):
        if i + 1 < BB_N:
            return None
        w = [x["hc"] for x in ha[i + 1 - BB_N:i + 1]]
        m = sum(w) / BB_N
        var = sum((x - m) ** 2 for x in w) / BB_N
        return m - BB_K * (var ** 0.5)

    def dump(self):
        return [dict(t=b["t"].isoformat(), o=b["o"], h=b["h"], l=b["l"], c=b["c"]) for b in self.bars]

    @classmethod
    def load(cls, raw):
        s = cls()
        s.bars = [dict(t=datetime.fromisoformat(b["t"]), o=b["o"], h=b["h"], l=b["l"], c=b["c"])
                  for b in raw]
        return s


def history_bars(secid):
    """Today's 1-min candles of one option from Dhan, folded into completed 3-min bars."""
    if not secid:
        return []
    n = now()
    d = dhan("/charts/intraday", {"securityId": str(secid), "exchangeSegment": SEG,
                                   "instrument": "OPTFUT", "interval": "1", "oi": False,
                                   "fromDate": f"{DAY} 09:00:00",
                                   "toDate": n.strftime("%Y-%m-%d %H:%M:%S")})
    time.sleep(POLL_GAP)
    if not d or not d.get("timestamp"):
        return []
    ts = d["timestamp"]
    shift = 0
    if datetime.fromtimestamp(ts[-1], IST) > n + timedelta(minutes=30):
        shift = -19800          # epoch already in IST
    cur_bucket = n.replace(minute=(n.minute // TF_MIN) * TF_MIN, second=0, microsecond=0)
    bars = {}
    for i, t in enumerate(ts):
        dt = datetime.fromtimestamp(t + shift, IST)
        if dt.date() != n.date():
            continue
        b = dt.replace(minute=(dt.minute // TF_MIN) * TF_MIN, second=0, microsecond=0)
        if b >= cur_bucket:
            continue
        o, h, l, c = d["open"][i], d["high"][i], d["low"][i], d["close"][i]
        if b not in bars:
            bars[b] = dict(t=b, o=o, h=h, l=l, c=c)
        else:
            x = bars[b]
            x["h"] = max(x["h"], h)
            x["l"] = min(x["l"], l)
            x["c"] = c
    return [bars[k] for k in sorted(bars)]


# ------------------------------------------------------------------ trades
class Trade:
    F = ("sym", "strike", "opt", "entry", "sl", "lot", "risk", "t1", "t2", "lot2_sl", "filled",
         "lot1_exit", "lot2_exit", "signal_time", "fill_time", "outcome")

    def __init__(self, sym, strike, opt, entry, sl, lot):
        self.sym, self.strike, self.opt = sym, strike, opt
        self.entry, self.sl, self.lot = entry, sl, lot
        self.risk = round(entry - sl, 2)
        self.t1 = round(entry + RR1 * self.risk, 2)
        self.t2 = round(entry + RR2 * self.risk, 2)
        self.lot2_sl = sl
        self.filled = False
        self.lot1_exit = self.lot2_exit = None
        self.signal_time = now().strftime("%H:%M")
        self.fill_time = None
        self.outcome = None

    def head(self):
        return f"<b>BUY {self.sym} {self.strike} {self.opt}</b>"

    def alert_signal(self):
        u = SYMBOLS[self.sym]["unit"]
        tg(f"\U0001f4e2 MCX SIGNAL (paper)\n{self.head()}\n"
           f"Buy above: {self.entry}\nSL: {self.sl}  (risk {self.risk})\n"
           f"T1 1:2 = {self.t1}\nT2 1:3 = {self.t2}\n"
           f"Qty: 2 lot (2 x {self.lot} {u})")

    def on_bar(self, bar):
        hi, lo = bar["h"], bar["l"]
        if not self.filled:
            if hi < self.entry:
                return False
            self.filled = True
            self.fill_time = bar["t"].strftime("%H:%M")
            tg(f"✅ MCX ENTRY filled (paper)\n{self.head()} @ {self.entry}\n"
               f"SL {self.sl} | T1 {self.t1} | T2 {self.t2}")
        if self.lot1_exit is None:
            if lo <= self.sl:
                self.lot1_exit = self.lot2_exit = self.sl
                self.outcome = "SL hit"
                tg(f"❌ MCX SL HIT (paper)\n{self.head()} @ {self.sl}\n"
                   f"Loss: {round((self.sl - self.entry) * self.lot * 2, 2)}")
                return True
            if hi >= self.t1:
                self.lot1_exit = self.t1
                self.lot2_sl = self.entry
                tg(f"\U0001f3af MCX T1 HIT 1:2 (paper)\n{self.head()} @ {self.t1}\n"
                   f"Lot 1 booked. Lot 2 SL -> cost to cost ({self.entry}). Target {self.t2}")
            return False
        if lo <= self.lot2_sl:
            self.lot2_exit = self.lot2_sl
            self.outcome = "T1 hit, lot2 cost-to-cost"
            tg(f"⚪ MCX lot 2 exited at cost to cost (paper)\n{self.head()} @ {self.lot2_sl}")
            return True
        if hi >= self.t2:
            self.lot2_exit = self.t2
            self.outcome = "T2 hit"
            tg(f"\U0001f3c6 MCX T2 HIT 1:3 (paper)\n{self.head()} @ {self.t2}\n"
               f"Total: {self.gross():,.0f}")
            return True
        return False

    def force_close(self, px):
        if not self.filled:
            return False
        if self.lot1_exit is None:
            self.lot1_exit = self.lot2_exit = px
        elif self.lot2_exit is None:
            self.lot2_exit = px
        self.outcome = (self.outcome or "") + " EOD close"
        return True

    def gross(self):
        if self.lot1_exit is None:
            return 0.0
        l2 = self.lot2_exit if self.lot2_exit is not None else self.lot1_exit
        return round((self.lot1_exit - self.entry + l2 - self.entry) * self.lot, 2)

    def row(self):
        return [DAY, self.sym, self.strike, self.opt, self.signal_time, self.fill_time or "",
                self.entry, self.sl, self.risk, self.t1, self.t2,
                "" if self.lot1_exit is None else self.lot1_exit,
                "" if self.lot2_exit is None else self.lot2_exit,
                2 * self.lot, self.gross(), self.outcome or "no fill", "BUY"]

    def dump(self):
        return {k: getattr(self, k) for k in self.F}

    @classmethod
    def load(cls, d):
        t = cls(d["sym"], d["strike"], d["opt"], d["entry"], d["sl"], d["lot"])
        for k in cls.F:
            setattr(t, k, d[k])
        return t


def write_log(tr):
    """Every trade goes to the combined MCX log and to its own commodity's file
    (data/mcx_crudeoil_paper_trades.csv, data/mcx_naturalgas_paper_trades.csv)."""
    os.makedirs("data", exist_ok=True)
    for path in (LOG_CSV, f"data/mcx_{tr.sym.lower()}_paper_trades.csv"):
        new = not os.path.exists(path)
        with open(path, "a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["date", "symbol", "strike", "opt", "signal_time", "fill_time", "entry", "sl",
                            "risk", "t1", "t2", "lot1_exit", "lot2_exit", "qty", "gross_pnl", "outcome",
                            "side"])
            w.writerow(tr.row())


# ------------------------------------------------------------------ state
def save_state(state):
    out = {"day": DAY, "syms": {}}
    for sym, st in state.items():
        out["syms"][sym] = dict(
            under=st["under"], expiry=st["expiry"], strike=st["strike"], key=st["key"],
            spot=st["spot"], secid=st["secid"], sl_hits=sorted(st["sl_hits"]),
            stopped=st["stopped"], armed=st["armed"], done=st["done"],
            bars={o: s.dump() for o, s in st["series"].items()},
            trades=[t.dump() for t in st["trades"]],
            open={o: t.dump() for o, t in st["open"].items()})
    with open(STATE_JSON, "w") as f:
        json.dump(out, f)
    log("state saved")


def load_state():
    if not os.path.exists(STATE_JSON):
        return None
    with open(STATE_JSON) as f:
        d = json.load(f)
    if d.get("day") != DAY:
        return None
    state = {}
    for sym, v in d["syms"].items():
        state[sym] = dict(
            under=v["under"], expiry=v["expiry"], strike=v["strike"], key=v["key"], spot=v["spot"],
            secid=v["secid"], sl_hits=set(v["sl_hits"]), stopped=v["stopped"], armed=v["armed"],
            done=v.get("done", False),
            series={o: Series.load(raw) for o, raw in v["bars"].items()},
            trades=[Trade.load(t) for t in v["trades"]],
            open={o: Trade.load(t) for o, t in v["open"].items()})
    return state


def push_status(info):
    """Commit a small status file right away so the setup can be checked without logs."""
    try:
        os.makedirs("data", exist_ok=True)
        with open(STATUS_JSON, "w") as f:
            json.dump(info, f, indent=1, default=str)
        for c in (["git", "config", "user.name", "nse-bot"],
                  ["git", "config", "user.email", "nse-bot@users.noreply.github.com"],
                  ["git", "add", STATUS_JSON],
                  ["git", "commit", "-m", f"MCX HA-BB status {DAY}"],
                  ["git", "pull", "--rebase", "-X", "theirs"],
                  ["git", "push"]):
            subprocess.run(c, capture_output=True, timeout=60)
    except Exception as e:
        log("status push fail", e)


# ------------------------------------------------------------------ init
def init_day():
    if mins_now() < hm(STRIKE_T):
        log("waiting for", STRIKE_T)
        while mins_now() < hm(STRIKE_T):
            time.sleep(15)
    late = mins_now() > hm(STRIKE_T) + 5
    inst = load_instruments()
    if not inst:
        tg("⚠️ MCX HA-BB paper: Dhan scrip master nahi mila — aaj ka run shuru nahi hua.")
        push_status(dict(day=DAY, ok=False, why="scrip master"))
        return None
    state, info, lines = {}, dict(day=DAY, at=now().strftime("%H:%M"), syms={}), []
    for sym in SYMBOLS:
        under, exp = pick_series(sym, inst)
        info["syms"][sym] = dict(under=under, expiry=exp, futs=inst[sym]["fut"][:3])
        if not under:
            info["syms"][sym]["err"] = LAST_ERR
            continue
        c = chain(dict(under=under, expiry=exp))
        time.sleep(POLL_GAP)
        oc = ((c or {}).get("data") or {}).get("oc") or {}
        spot = ((c or {}).get("data") or {}).get("last_price")
        if not oc or not spot:
            info["syms"][sym]["err"] = "chain: " + LAST_ERR
            continue
        keys = []
        for k in oc:
            try:
                keys.append((abs(float(k) - spot), float(k), k))
            except ValueError:
                pass
        _, strike, key = min(keys)
        strike = int(strike) if float(strike).is_integer() else strike
        secid, series = {}, {}
        for opt in ("CE", "PE"):
            leg = oc[key].get(opt.lower()) or {}
            sid = leg.get("security_id") or inst[sym]["opt"].get(f"{exp}|{round(float(strike), 2)}|{opt}")
            secid[opt] = sid
            s = Series()
            s.bars = history_bars(sid)
            series[opt] = s
        state[sym] = dict(under=under, expiry=exp, strike=strike, key=key, spot=spot, secid=secid,
                          series=series, trades=[], open={}, sl_hits=set(), stopped=False,
                          armed={}, done=False)
        hist = {o: len(s.bars) for o, s in series.items()}
        info["syms"][sym].update(strike=strike, spot=spot, secid=secid, hist_bars=hist)
        lines.append(f"{sym}: fut {spot} -> <b>{strike}</b> CE &amp; PE (exp {exp})")
        log(sym, "ready", strike, exp, hist)
    info["ok"] = bool(state)
    push_status(info)
    if not state:
        why = " Dhan token rejected — DHAN_ACCESS_TOKEN update karein." if AUTH_FAIL else \
              f" Option chain nahi mila. {LAST_ERR[:120]}"
        tg("⚠️ MCX HA-BB paper: aaj ki watchlist nahi ban payi." + why)
        return None
    warm = min(len(s.bars) for st in state.values() for s in st["series"].values())
    ready = "Bollinger abhi se ready (aaj ki candles Dhan se li)" if warm >= BB_N else \
        f"Bollinger ~{(BB_N - warm) * TF_MIN} min baad ready"
    lt = f"\n⚠️ Late start — strike {now():%H:%M} ke price se fix hua, 09:01 se nahi." if late else ""
    sq = squareoff_t()
    tg("\U0001f514 <b>MCX HA + Bollinger paper test (BUY)</b>\n" + "\n".join(lines) + lt +
       f"\n\n{TF_MIN}-min Heikin Ashi, BB({BB_N},{int(BB_K)}) — {ready}"
       "\nLower band touch → first green HA candle → buy above its high"
       f"\nSL = swing low − {int(SL_BUFFER)} | Lot1 1:2, Lot2 1:3 cost-to-cost | 2 lot"
       f"\nSquare-off {sq[0]:02d}:{sq[1]:02d}"
       "\n\n<i>Paper only. No orders placed.</i>")
    return state


# ------------------------------------------------------------------ engine
def handle_bar(st, sym, opt, ser):
    ha = ser.ha()
    if not ha:
        return
    i = len(ha) - 1
    bar = ha[i]
    tr = st["open"].get(opt)
    if tr is not None and tr.on_bar(bar):
        st["trades"].append(tr)
        st["open"].pop(opt, None)
        write_log(tr)
        if tr.outcome == "SL hit":
            st["sl_hits"].add(opt)
            if {"CE", "PE"} <= st["sl_hits"]:
                st["stopped"] = True
                tg(f"\U0001f6d1 <b>{sym} day stop</b>\nCE aur PE dono me SL hit. Aaj {sym} me naya trade nahi.")
    if not ser.is_live() or opt in st["open"] or st["stopped"]:
        return
    lower = ser.lower_band(ha, i)
    if lower is None:
        return
    if bar["hl"] <= lower:
        st["armed"][opt] = i
    if opt in st["armed"] and bar["green"]:
        k = i - 1
        while k >= 0 and ha[k]["green"]:
            k -= 1
        if k < 0:
            return
        entry = round(bar["hh"] + TICK, 2)
        sl = round(ha[k]["hl"] - SL_BUFFER, 2)
        st["armed"].pop(opt, None)
        if entry - sl > 0 and sl > 0:
            t = Trade(sym, st["strike"], opt, entry, sl, SYMBOLS[sym]["lot"])
            st["open"][opt] = t
            t.alert_signal()


def maybe_shift_atm(st, sym, spot, oc):
    """Keep watching the ATM strike all day (MCX runs ~15 hours, so the 09:01 strike
    drifts far OTM/ITM). When no trade of this symbol is open and the futures price
    has moved at least one full strike away, switch both legs to the new ATM and
    rebuild its 3-min candles from Dhan's 1-min history so Bollinger is ready at once."""
    st["spot"] = spot
    if st["open"]:
        return
    strikes = sorted({float(k) for k in oc if k.replace(".", "", 1).isdigit()})
    if len(strikes) < 3:
        return
    step = min(b - a for a, b in zip(strikes, strikes[1:]) if b > a)
    cur = float(st["strike"])
    if abs(spot - cur) < step:
        return
    new = min(strikes, key=lambda k: abs(k - spot))
    if new == cur:
        return
    key = next(k for k in oc if k.replace(".", "", 1).isdigit() and float(k) == new)
    secid, series = {}, {}
    for opt in ("CE", "PE"):
        sid = (oc[key].get(opt.lower()) or {}).get("security_id")
        secid[opt] = sid
        s = Series()
        s.bars = history_bars(sid)
        series[opt] = s
    old = st["strike"]
    st.update(strike=int(new) if new.is_integer() else new, key=key, secid=secid,
              series=series, armed={})
    warm = min(len(x.bars) for x in series.values())
    tg(f"\U0001f504 <b>{sym} ATM shift</b>: {old} → <b>{st['strike']}</b> (fut {spot})\n"
       f"Ab naye strike ke CE &amp; PE dekhe ja rahe hain. "
       + ("Bollinger ready." if warm >= BB_N else f"Bollinger ~{(BB_N - warm) * TF_MIN} min baad ready."))
    log(sym, "ATM shift", old, "->", st["strike"], "bars", warm)


def poll_once(state, last_px):
    done = 0
    for sym, st in state.items():
        if st["done"]:
            continue
        c = chain(st)
        time.sleep(POLL_GAP)
        data = (c or {}).get("data") or {}
        oc = data.get("oc") or {}
        if data.get("last_price") and oc:
            maybe_shift_atm(st, sym, float(data["last_price"]), oc)
        node = oc.get(st["key"]) or {}
        ts = now()
        for opt in ("CE", "PE"):
            px = (node.get(opt.lower()) or {}).get("last_price")
            if not px:
                continue
            last_px[(sym, opt)] = float(px)
            ser = st["series"][opt]
            if ser.sample(float(px), ts):
                done += 1
                handle_bar(st, sym, opt, ser)
    return done


def finish_day(state, last_px):
    for sym, st in state.items():
        for opt, tr in list(st["open"].items()):
            px = last_px.get((sym, opt))
            if px is None and st["series"][opt].bars:
                px = st["series"][opt].bars[-1]["c"]
            if px is not None and tr.force_close(float(px)):
                tg(f"\U0001f534 MCX EOD square-off (paper)\n{tr.head()} @ {px}")
            st["trades"].append(tr)
            st["open"].pop(opt, None)
            write_log(tr)
    filled = [t for st in state.values() for t in st["trades"] if t.filled]
    if not filled:
        tg(f"\U0001f4ca <b>MCX HA-BB paper {DAY}</b>\nAaj koi entry trigger nahi hui.")
        return
    tot = sum(t.gross() for t in filled)
    lines = [f"\U0001f4ca <b>MCX HA-BB paper {DAY}</b>", f"Trades: {len(filled)}   Gross: <b>{tot:,.0f}</b>", ""]
    for t in filled:
        lines.append(f"{t.sym} {t.strike} {t.opt} @ {t.entry} → {t.gross():,.0f}  ({t.outcome})")
    lines.append("\n<i>Gross, before charges. Paper only.</i>")
    tg("\n".join(lines))


def segment(end_hhmm):
    end = min(hm((int(end_hhmm[:2]), int(end_hhmm[2:]))), hm(squareoff_t()))
    last_seg = end == hm(squareoff_t())
    state = load_state()
    if state is None:
        if mins_now() >= end:
            log("window over and no state - nothing to do")
            return
        state = init_day()
        if state is None:
            return
    if all(st["done"] for st in state.values()):
        log("day already finished")
        save_state(state)
        return
    if mins_now() < end:
        last_px, last_bar, auth_warned = {}, now(), False
        while mins_now() < end:
            if poll_once(state, last_px):
                last_bar = now()
            if AUTH_FAIL:
                if not auth_warned:
                    auth_warned = True
                    tg("⚠️ MCX HA-BB paper: Dhan token reject ho gaya (expire?). "
                       "DHAN_ACCESS_TOKEN secret update karein — engine agle segment pe naya token le lega.")
                time.sleep(60)
                last_bar = now()
                continue
            if (now() - last_bar).total_seconds() / 60.0 >= 30:
                tg("⚠️ MCX HA-BB paper: 30 min se nayi candle nahi aayi — feed band lagti hai. Engine aaj ke liye band.")
                last_seg = True
                break
            if all(st["stopped"] and not st["open"] for st in state.values()):
                log("all symbols stopped")
                last_seg = True
                break
        if last_seg:
            finish_day(state, last_px)
            for st in state.values():
                st["done"] = True
                st["open"] = {}
    elif last_seg and not all(st["done"] for st in state.values()):
        finish_day(state, {})
        for st in state.values():
            st["done"] = True
            st["open"] = {}
    save_state(state)


def main():
    global DAY
    DAY = now().date().isoformat()
    if len(sys.argv) < 3 or sys.argv[1] != "segment":
        sys.exit(f"usage: {sys.argv[0]} segment HHMM")
    if not DHAN_TOKEN:
        tg("⚠️ MCX HA-BB paper: DHAN_ACCESS_TOKEN missing.")
        sys.exit(1)
    segment(sys.argv[2])


if __name__ == "__main__":
    main()
