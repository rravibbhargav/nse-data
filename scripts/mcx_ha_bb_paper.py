#!/usr/bin/env python3
"""SKT HA + Bollinger PAPER engine for MCX FUTURES - CRUDEOIL and NATURALGAS.

Switched from options to the futures chart on 11 Dec 2026 (user: the fixed option
strike kept drifting far OTM over the 15-hour MCX day and the premium decayed).
Same HA-BB buy rules, applied to the near-month futures 3-min Heikin Ashi chart:
  LONG  (was CE buy): HA low touches the LOWER band, then the first GREEN HA candle
        -> buy above its HIGH. SL = HA low of the preceding red candle - 1 point.
  SHORT (was PE buy): HA high touches the UPPER band, then the first RED HA candle
        -> sell below its LOW. SL = HA high of the preceding green candle + 1 point.
  2 lots: lot 1 exits at 1:2, then lot 2 SL -> cost to cost, lot 2 exits at 1:3.
  One position per symbol at a time; an opposite signal cancels a not-yet-filled order.
  SL hit on BOTH a long and a short of a symbol -> no new trade in it today.
  Trades from 16:00 IST (changed 16 Dec 2026 from 09:00 - the fresh Dhan token is in place
  by then), square-off 5 min before MCX close (23:55 / 23:30 in US summer). Candles from
  09:00 are still loaded at start so the Bollinger bands are warm at 16:00.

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
DHAN_TOKEN = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()   # secret me space/newline aa jaye to bhi chale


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
LOG_CSV = "data/mcx_fut_paper_trades.csv"
STATUS_JSON = "data/mcx_habb_status.json"
STATE_JSON = os.environ.get("MCX_STATE", "mcx_state.json")
FMT = "fut-v1"

# lot = quantity multiplier of one lot (Crude 100 barrels, Natural Gas 1250 mmBtu)
SYMBOLS = {
    "CRUDEOIL":   dict(lot=100,  unit="bbl"),
    "NATURALGAS": dict(lot=1250, unit="mmBtu"),
}

OPEN_T = (9, 0)
STRIKE_T = (16, 0)   # user 16 Dec 2026: engine 16:00 IST se, jab Dhan ka naya token lag chuka ho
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

    def upper_band(self, ha, i):
        if i + 1 < BB_N:
            return None
        w = [x["hc"] for x in ha[i + 1 - BB_N:i + 1]]
        m = sum(w) / BB_N
        var = sum((x - m) ** 2 for x in w) / BB_N
        return m + BB_K * (var ** 0.5)

    def dump(self):
        return [dict(t=b["t"].isoformat(), o=b["o"], h=b["h"], l=b["l"], c=b["c"]) for b in self.bars]

    @classmethod
    def load(cls, raw):
        s = cls()
        s.bars = [dict(t=datetime.fromisoformat(b["t"]), o=b["o"], h=b["h"], l=b["l"], c=b["c"])
                  for b in raw]
        return s


def history_bars(secid, instrument="FUTCOM"):
    """Today's 1-min candles of one contract from Dhan, folded into completed 3-min bars."""
    if not secid:
        return []
    n = now()
    d = dhan("/charts/intraday", {"securityId": str(secid), "exchangeSegment": SEG,
                                   "instrument": instrument, "interval": "1", "oi": False,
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



# ------------------------------------------------------------------ news halts
# Big scheduled US data that moves crude / natural gas. From HALT_BEFORE min before to
# HALT_AFTER min after each release no NEW entry is taken and any not-yet-filled order is
# cancelled; positions already running keep their SL/targets. Times are US Eastern, turned
# into IST with the US daylight-saving switch. Extra one-off events (CPI, FOMC, OPEC...)
# can be listed in data/mcx_news_extra.csv as: date,HH:MM IST,symbols(CRUDEOIL|NATURALGAS|ALL),name
HALT_BEFORE, HALT_AFTER = 15, 15
WEEKLY_NEWS = [
    # (weekday Mon=0, ET hour, ET minute, symbols, name)
    (2, 10, 30, ("CRUDEOIL",), "EIA crude oil inventory"),
    (3, 10, 30, ("NATURALGAS",), "EIA natural gas storage"),
]
EXTRA_NEWS = "data/mcx_news_extra.csv"


def _et_to_ist(d, h, mi):
    off = 9 * 60 + 30 if us_dst(d) else 10 * 60 + 30      # IST - ET in minutes
    t = h * 60 + mi + off
    return t // 60, t % 60


def news_today(d):
    out = []
    for wd, h, mi, syms, name in WEEKLY_NEWS:
        if d.weekday() == wd:
            out.append((_et_to_ist(d, h, mi), syms, name))
    if d.weekday() == 4 and d.day <= 7 and (d.month, d.day) not in ((1, 1), (7, 3), (7, 4)):
        # US jobs report: usually 1st Friday, 08:30 ET (holiday shifts go in the extra CSV)
        out.append((_et_to_ist(d, 8, 30), tuple(SYMBOLS), "US Non-Farm Payrolls"))
    if os.path.exists(EXTRA_NEWS):
        with open(EXTRA_NEWS, newline="") as f:
            for r in csv.reader(f):
                if len(r) < 4 or r[0].strip() != d.isoformat():
                    continue
                try:
                    hh, mm = (int(x) for x in r[1].strip().split(":"))
                except ValueError:
                    continue
                syms = tuple(SYMBOLS) if r[2].strip().upper() == "ALL" else \
                    tuple(x for x in r[2].upper().replace(" ", "").split("|") if x in SYMBOLS)
                out.append(((hh, mm), syms, r[3].strip()))
    return out


def halt_for(sym):
    """(name, start 'HH:MM', end 'HH:MM') when sym is inside a news halt right now, else None."""
    n = now()
    m_ = n.hour * 60 + n.minute
    for (hh, mm), syms, name in news_today(n.date()):
        if sym not in syms:
            continue
        t = hh * 60 + mm
        if t - HALT_BEFORE <= m_ < t + HALT_AFTER:
            a, b = t - HALT_BEFORE, t + HALT_AFTER
            return name, f"{a // 60:02d}:{a % 60:02d}", f"{b // 60:02d}:{b % 60:02d}", f"{hh:02d}:{mm:02d}"
    return None


def check_halt(st, sym):
    """Keeps st['halt'] in step with the news calendar and sends the Telegram notes."""
    h = halt_for(sym)
    if h and st.get("halt") != h[0]:
        st["halt"] = h[0]
        extra = ""
        tr = st.get("open")
        if tr is not None and not tr.filled:
            tr.outcome = "cancelled (news halt)"
            st["trades"].append(tr)
            write_log(tr)
            st["open"] = None
            extra = f"\nPending order cancel: {tr.side} @ {tr.entry}"
        elif tr is not None:
            extra = f"\nChalu trade ({tr.side} @ {tr.entry}) apne SL/target ke saath chalta rahega."
        tg(f"⏸️ <b>{sym} trading halt</b> — {h[0]} ({h[3]} IST)\n"
           f"{h[1]} se {h[2]} tak naya entry band.{extra}")
    elif not h and st.get("halt"):
        tg(f"▶️ <b>{sym}</b>: {st['halt']} ka halt khatam — trading phir chalu.")
        st["halt"] = None
    return bool(h)


# ------------------------------------------------------------------ trades
class Trade:
    F = ("sym", "fut", "side", "entry", "sl", "lot", "risk", "t1", "t2", "lot2_sl", "filled",
         "lot1_exit", "lot2_exit", "signal_time", "fill_time", "outcome")

    def __init__(self, sym, fut, side, entry, sl, lot):
        self.sym, self.fut, self.side = sym, fut, side
        self.entry, self.sl, self.lot = entry, sl, lot
        sgn = 1 if side == "LONG" else -1
        self.risk = round(abs(entry - sl), 2)
        self.t1 = round(entry + sgn * RR1 * self.risk, 2)
        self.t2 = round(entry + sgn * RR2 * self.risk, 2)
        self.lot2_sl = sl
        self.filled = False
        self.lot1_exit = self.lot2_exit = None
        self.signal_time = now().strftime("%H:%M")
        self.fill_time = None
        self.outcome = None

    def head(self):
        return f"<b>{self.side} {self.sym} FUT ({self.fut})</b>"

    def pts(self, px):
        return (px - self.entry) if self.side == "LONG" else (self.entry - px)

    def alert_signal(self):
        u = SYMBOLS[self.sym]["unit"]
        word = "Buy above" if self.side == "LONG" else "Sell below"
        tg(f"\U0001f4e2 MCX FUT SIGNAL (paper)\n{self.head()}\n"
           f"{word}: {self.entry}\nSL: {self.sl}  (risk {self.risk})\n"
           f"T1 1:2 = {self.t1}\nT2 1:3 = {self.t2}\n"
           f"Qty: 2 lot (2 x {self.lot} {u})")

    def _hit_adverse(self, bar, lvl):
        return bar["l"] <= lvl if self.side == "LONG" else bar["h"] >= lvl

    def _hit_fav(self, bar, lvl):
        return bar["h"] >= lvl if self.side == "LONG" else bar["l"] <= lvl

    def on_bar(self, bar):
        if not self.filled:
            if not self._hit_fav(bar, self.entry):
                return False
            self.filled = True
            self.fill_time = bar["t"].strftime("%H:%M")
            tg(f"✅ MCX FUT ENTRY filled (paper)\n{self.head()} @ {self.entry}\n"
               f"SL {self.sl} | T1 {self.t1} | T2 {self.t2}")
        if self.lot1_exit is None:
            if self._hit_adverse(bar, self.sl):
                self.lot1_exit = self.lot2_exit = self.sl
                self.outcome = "SL hit"
                tg(f"❌ MCX FUT SL HIT (paper)\n{self.head()} @ {self.sl}\nLoss: {self.gross():,.0f}")
                return True
            if self._hit_fav(bar, self.t1):
                self.lot1_exit = self.t1
                self.lot2_sl = self.entry
                tg(f"\U0001f3af MCX FUT T1 HIT 1:2 (paper)\n{self.head()} @ {self.t1}\n"
                   f"Lot 1 booked. Lot 2 SL -> cost to cost ({self.entry}). Target {self.t2}")
            return False
        if self._hit_adverse(bar, self.lot2_sl):
            self.lot2_exit = self.lot2_sl
            self.outcome = "T1 hit, lot2 cost-to-cost"
            tg(f"⚪ MCX FUT lot 2 exited at cost to cost (paper)\n{self.head()} @ {self.lot2_sl}")
            return True
        if self._hit_fav(bar, self.t2):
            self.lot2_exit = self.t2
            self.outcome = "T2 hit"
            tg(f"\U0001f3c6 MCX FUT T2 HIT 1:3 (paper)\n{self.head()} @ {self.t2}\nTotal: {self.gross():,.0f}")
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
        return round((self.pts(self.lot1_exit) + self.pts(l2)) * self.lot, 2)

    def row(self):
        return [DAY, self.sym, self.fut, self.side, self.signal_time, self.fill_time or "",
                self.entry, self.sl, self.risk, self.t1, self.t2,
                "" if self.lot1_exit is None else self.lot1_exit,
                "" if self.lot2_exit is None else self.lot2_exit,
                2 * self.lot, self.gross(), self.outcome or "no fill"]

    def dump(self):
        return {k: getattr(self, k) for k in self.F}

    @classmethod
    def load(cls, d):
        t = cls(d["sym"], d["fut"], d["side"], d["entry"], d["sl"], d["lot"])
        for k in cls.F:
            setattr(t, k, d[k])
        return t


def write_log(tr):
    """Every trade goes to the combined MCX futures log and to its own commodity's file."""
    os.makedirs("data", exist_ok=True)
    for path in (LOG_CSV, f"data/mcx_fut_{tr.sym.lower()}_paper_trades.csv"):
        new = not os.path.exists(path)
        with open(path, "a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["date", "symbol", "contract", "side", "signal_time", "fill_time", "entry",
                            "sl", "risk", "t1", "t2", "lot1_exit", "lot2_exit", "qty", "gross_pnl",
                            "outcome"])
            w.writerow(tr.row())


# ------------------------------------------------------------------ state
def save_state(state):
    out = {"day": DAY, "fmt": FMT, "syms": {}}
    for sym, st in state.items():
        out["syms"][sym] = dict(
            under=st["under"], expiry=st["expiry"], fut=st["fut"], spot=st["spot"],
            sl_hits=sorted(st["sl_hits"]), stopped=st["stopped"], armed=st["armed"],
            done=st["done"], halt=st.get("halt"), bars=st["series"].dump(),
            trades=[t.dump() for t in st["trades"]],
            open=st["open"].dump() if st["open"] else None)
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
    if d.get("fmt") != FMT:
        log("old option-format state found - starting the futures engine fresh")
        return None
    state = {}
    for sym, v in d["syms"].items():
        state[sym] = dict(
            under=v["under"], expiry=v["expiry"], fut=v["fut"], spot=v["spot"],
            sl_hits=set(v["sl_hits"]), stopped=v["stopped"], armed=v["armed"], done=v["done"],
            halt=v.get("halt"),
            series=Series.load(v["bars"]), trades=[Trade.load(t) for t in v["trades"]],
            open=Trade.load(v["open"]) if v.get("open") else None)
    return state


def push_status(info):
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
    inst = load_instruments()
    if not inst:
        tg("⚠️ MCX FUT HA-BB paper: Dhan scrip master nahi mila — aaj ka run shuru nahi hua.")
        push_status(dict(day=DAY, ok=False, why="scrip master"))
        return None
    state, info, lines = {}, dict(day=DAY, at=now().strftime("%H:%M"), mode="futures", syms={}), []
    for sym in SYMBOLS:
        # the option chain of the near series is only used as the live price feed of its
        # underlying futures contract (data.last_price)
        under, exp = pick_series(sym, inst)
        info["syms"][sym] = dict(under=under, futs=inst[sym]["fut"][:3])
        if not under:
            info["syms"][sym]["err"] = LAST_ERR
            continue
        c = chain(dict(under=under, expiry=exp))
        time.sleep(POLL_GAP)
        spot = ((c or {}).get("data") or {}).get("last_price")
        if not spot:
            info["syms"][sym]["err"] = "chain: " + LAST_ERR
            continue
        fexp = next((e for e, i in inst[sym]["fut"] if i == under), "")
        try:
            fut = datetime.strptime(fexp, "%Y-%m-%d").strftime("%d%b").upper()
        except ValueError:
            fut = fexp
        s = Series()
        s.bars = history_bars(under, "FUTCOM")
        lp = ltp_all({sym: dict(under=under)}).get(str(under))
        time.sleep(1.2)
        info["syms"][sym].update(chain_px=spot, ltp=lp,
                                 hist_last=(s.bars[-1]["t"].strftime("%H:%M"), s.bars[-1]["c"]) if s.bars else None)
        spot = lp or spot
        state[sym] = dict(under=under, expiry=exp, fut=fut, spot=spot, series=s, trades=[],
                          open=None, sl_hits=set(), stopped=False, armed={}, done=False)
        info["syms"][sym].update(fut=fut, fut_expiry=fexp, spot=spot, hist_bars=len(s.bars))
        lines.append(f"{sym} FUT ({fut}): {spot}")
        log(sym, "ready", fut, spot, len(s.bars))
    info["ok"] = bool(state)
    push_status(info)
    if not state:
        why = " Dhan token rejected — DHAN_ACCESS_TOKEN update karein." if AUTH_FAIL else \
              f" Futures price nahi mila. {LAST_ERR[:120]}"
        tg("⚠️ MCX FUT HA-BB paper: aaj ka setup nahi ban paya." + why)
        return None
    warm = min(len(st["series"].bars) for st in state.values())
    ready = "Bollinger abhi se ready (aaj ki candles Dhan se li)" if warm >= BB_N else \
        f"Bollinger ~{(BB_N - warm) * TF_MIN} min baad ready"
    sq = squareoff_t()
    tg("\U0001f514 <b>MCX FUTURES HA + Bollinger paper test</b>\n" + "\n".join(lines) +
       f"\n\n{TF_MIN}-min Heikin Ashi, BB({BB_N},{int(BB_K)}) — {ready}"
       "\n<b>LONG</b>: lower band touch → first green HA candle → buy above its high"
       "\n<b>SHORT</b>: upper band touch → first red HA candle → sell below its low"
       f"\nSL swing ± {int(SL_BUFFER)} | Lot1 1:2, Lot2 1:3 cost-to-cost | 2 lot"
       f"\nSquare-off {sq[0]:02d}:{sq[1]:02d}" + news_line() +
       "\n\n<i>Paper only. No orders placed.</i>")
    return state


def news_line():
    ev = news_today(now().date())
    if not ev:
        return "\nAaj koi bada news halt nahi."
    return "\n<b>Aaj ke news halt</b> (±15 min): " + "; ".join(
        f"{n} {h:02d}:{m:02d} ({'/'.join(x[:5] for x in sy)})" for (h, m), sy, n in sorted(ev))


# ------------------------------------------------------------------ engine
def handle_bar(st, sym, ser):
    ha = ser.ha()
    if not ha:
        return
    i = len(ha) - 1
    bar = ha[i]
    tr = st["open"]
    if tr is not None and tr.on_bar(bar):
        st["trades"].append(tr)
        st["open"] = None
        write_log(tr)
        if tr.outcome == "SL hit":
            st["sl_hits"].add(tr.side)
            if {"LONG", "SHORT"} <= st["sl_hits"]:
                st["stopped"] = True
                tg(f"\U0001f6d1 <b>{sym} day stop</b>\nLONG aur SHORT dono me SL hit. Aaj {sym} me naya trade nahi.")
    if not ser.is_live() or st["stopped"] or check_halt(st, sym):
        return
    if st["open"] is not None and st["open"].filled:
        return
    lo, up = ser.lower_band(ha, i), ser.upper_band(ha, i)
    if lo is None:
        return
    if bar["hl"] <= lo:
        st["armed"]["LONG"] = i
    if bar["hh"] >= up:
        st["armed"]["SHORT"] = i
    new = None
    if "LONG" in st["armed"] and bar["green"]:
        k = i - 1
        while k >= 0 and ha[k]["green"]:
            k -= 1
        st["armed"].pop("LONG", None)
        if k >= 0:
            e, s = round(bar["hh"] + TICK, 2), round(ha[k]["hl"] - SL_BUFFER, 2)
            if e - s > 0:
                new = Trade(sym, st["fut"], "LONG", e, s, SYMBOLS[sym]["lot"])
    elif "SHORT" in st["armed"] and not bar["green"]:
        k = i - 1
        while k >= 0 and not ha[k]["green"]:
            k -= 1
        st["armed"].pop("SHORT", None)
        if k >= 0:
            e, s = round(bar["hl"] - TICK, 2), round(ha[k]["hh"] + SL_BUFFER, 2)
            if s - e > 0:
                new = Trade(sym, st["fut"], "SHORT", e, s, SYMBOLS[sym]["lot"])
    if new is None:
        return
    old = st["open"]
    if old is not None:                 # pending, not filled
        if old.side == new.side:
            return
        old.outcome = "cancelled (opposite signal)"
        st["trades"].append(old)
        write_log(old)
        tg(f"\U0001f6ab MCX FUT pending order cancel (paper)\n{old.head()} @ {old.entry} — ulta signal aaya")
    st["open"] = new
    new.alert_signal()


def ltp_all(state):
    """Live LTP of every watched futures contract in one /marketfeed/ltp call.
    (The option chain's underlying last_price turned out to be frozen on 11 Dec.)"""
    ids = [int(st["under"]) for st in state.values() if not st.get("done")]
    if not ids:
        return {}
    d = dhan("/marketfeed/ltp", {SEG: ids}, retries=2)
    seg = ((d or {}).get("data") or {}).get(SEG) or {}
    out = {}
    for k, v in seg.items():
        lp = (v or {}).get("last_price")
        if lp:
            out[str(k)] = float(lp)
    return out


def poll_once(state, last_px):
    done = 0
    prices = ltp_all(state)
    time.sleep(1.2)
    for sym, st in state.items():
        if st["done"]:
            continue
        px = prices.get(str(st["under"]))
        if not px:
            continue
        px = float(px)
        check_halt(st, sym)
        st["spot"] = px
        last_px[sym] = px
        if st["series"].sample(px, now()):
            done += 1
            handle_bar(st, sym, st["series"])
    return done


def finish_day(state, last_px):
    for sym, st in state.items():
        tr = st["open"]
        if tr is not None:
            px = last_px.get(sym) or (st["series"].bars[-1]["c"] if st["series"].bars else None)
            if px is not None and tr.force_close(float(px)):
                tg(f"\U0001f534 MCX FUT EOD square-off (paper)\n{tr.head()} @ {px}")
            st["trades"].append(tr)
            st["open"] = None
            write_log(tr)
    filled = [t for st in state.values() for t in st["trades"] if t.filled]
    if not filled:
        tg(f"\U0001f4ca <b>MCX FUT HA-BB paper {DAY}</b>\nAaj koi entry trigger nahi hui.")
        return
    tot = sum(t.gross() for t in filled)
    lines = [f"\U0001f4ca <b>MCX FUT HA-BB paper {DAY}</b>", f"Trades: {len(filled)}   Gross: <b>{tot:,.0f}</b>", ""]
    for t in filled:
        lines.append(f"{t.side} {t.sym} @ {t.entry} → {t.gross():,.0f}  ({t.outcome})")
    lines.append("\n<i>Gross, before charges. Paper only.</i>")
    tg("\n".join(lines))


def close_out(state, last_px):
    finish_day(state, last_px)
    for st in state.values():
        st["done"] = True
        st["open"] = None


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
    last_px = {}
    if mins_now() < end:
        # rebuild the candles from Dhan's own 1-min futures history at every segment
        # start, so a gap between jobs (or a bad feed) never leaves broken bars behind
        for sym, st in state.items():
            hb = history_bars(st["under"], "FUTCOM")
            if len(hb) >= BB_N:
                st["series"] = Series()
                st["series"].bars = hb
                st["armed"] = {}
        probe = ltp_all(state)
        push_status(dict(day=DAY, at=now().strftime("%H:%M"), mode="futures", resumed=True,
                         ltp=probe, err=LAST_ERR if not probe else "",
                         syms={k: dict(fut=v["fut"], under=v["under"], bars=len(v["series"].bars))
                               for k, v in state.items()}))
        last_bar, auth_warned = now(), False
        while mins_now() < end:
            if poll_once(state, last_px):
                last_bar = now()
            if AUTH_FAIL:
                if not auth_warned:
                    auth_warned = True
                    auth_since = now()
                    tg("⚠️ MCX FUT HA-BB paper: Dhan token reject ho gaya (expire?). "
                       "DHAN_ACCESS_TOKEN secret update karein — engine 5 min me naya segment "
                       "shuru karke naya token le lega.")
                # A running job never sees an updated secret. So instead of waiting for
                # this segment's end time, hand the state to the next job after 5 min:
                # it starts right away and reads the secret fresh.
                if not last_seg and (now() - auth_since).total_seconds() >= 300:
                    log("auth fail 5 min - segment early handoff for fresh token")
                    break
                time.sleep(60)
                last_bar = now()
                continue
            auth_warned = False
            if (now() - last_bar).total_seconds() / 60.0 >= 30:
                tg("⚠️ MCX FUT HA-BB paper: 30 min se nayi candle nahi aayi — feed band lagti hai. Engine aaj ke liye band.")
                last_seg = True
                break
            if all(st["stopped"] and st["open"] is None for st in state.values()):
                log("all symbols stopped")
                last_seg = True
                break
    if last_seg:
        close_out(state, last_px)
    save_state(state)


def main():
    global DAY
    DAY = now().date().isoformat()
    if len(sys.argv) < 3 or sys.argv[1] != "segment":
        sys.exit(f"usage: {sys.argv[0]} segment HHMM")
    if not DHAN_TOKEN:
        tg("⚠️ MCX FUT HA-BB paper: DHAN_ACCESS_TOKEN missing.")
        sys.exit(1)
    segment(sys.argv[2])


if __name__ == "__main__":
    main()
