#!/usr/bin/env python3
"""SKT HA + Bollinger option PAPER engine (3-min Heikin Ashi; BUY on Nifty+Sensex, SELL on Nifty only;
Nifty SELL switches to its own 1-min Heikin Ashi series on expiry day).

Strategy (user's rules):
  Pre-market: note Nifty / Sensex spot -> nearest strike (Nifty 50, Sensex 100).
  Watch that strike's CE and PE of the current expiry, 3-min Heikin Ashi chart.
  Bollinger(20, 2). Premium touches the LOWER band, then the first GREEN HA candle
  forms -> buy above that candle's HIGH.
  SL = swing low (HA low of the preceding RED candle) - 1 point.
  2 lots: lot 1 exits at 1:2. Then lot 2 SL -> cost to cost, lot 2 exits at 1:3.
  If SL hits in BOTH the CE and the PE on the same day -> no new BUY trade that day.
  This BUY day-stop never closes or blocks SELL trades.

SELL side (NIFTY only, mirror image): premium touches the UPPER band, then the first
RED HA candle forms -> sell below that candle's LOW. SL = swing high (HA high of the
preceding green candle) + 1 point. Both lots exit together at 1:2 (no 1:3 leg).
If SELL SL hits in BOTH CE and PE -> no new SELL trade that day (own day-stop).
Timeframe changed from 1-min to 3-min on 05 Dec 2026 (1-min gave too many trades;
charges ate the profit).
On EXPIRY DAY (the leg's own weekly expiry = today), the SELL side runs on its own
1-min Heikin Ashi series (changed 18 Dec 2026) while BUY keeps the normal 3-min
series; on every other day SELL still shares the 3-min BUY series exactly as before.

PAPER ONLY. No orders are placed. Dhan option-chain is polled for spot + premiums
and 3-min candles are built from those samples.

Env: DHAN_ACCESS_TOKEN, DHAN_CLIENT_ID, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
"""
import atexit
import csv
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

DHAN_TOKEN = os.environ.get("DHAN_ACCESS_TOKEN", "")


def _client_id_from_token(tok):
    """The Dhan JWT carries dhanClientId in its payload, so no extra secret is needed."""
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

BB_N, BB_K = 20, 2.0
RR1, RR2 = 2.0, 3.0
TF_MIN = 3              # candle timeframe in minutes (was 1)
SELL_SYMS = {"NIFTY"}   # selling allowed only on Nifty
SELL_EXPIRY_TF_MIN = 1  # Nifty SELL side timeframe on expiry day only (BUY stays TF_MIN)
SELL_RR = 2.0           # sell target 1:2
SL_BUFFER = 1.0
TICK = 0.05
POLL_GAP = 0.5          # short pause after a chain call; the real spacing is wait_chain_slot()
LOG_CSV = "data/ha_bb_paper_trades.csv"          # BUY trades
SELL_CSV = "data/ha_bb_selling_trades.csv"       # SELL (Nifty short) trades, own file
SELL_HDR = ["date", "symbol", "strike", "opt", "signal_time", "fill_time",
            "sell_entry", "sl", "risk", "target", "lot1_exit", "lot2_exit",
            "qty", "gross_pnl", "outcome", "cum_pnl"]

SYMBOLS = {
    "NIFTY":  dict(scrip=13, seg="IDX_I", step=50,  lot=65),
    "SENSEX": dict(scrip=51, seg="IDX_I", step=100, lot=20),
}

OPEN_T = (9, 15)
CLOSE_T = (15, 30)
SPOT_T = (9, 7)         # pre-open window is 09:00-09:08; price is settled by ~09:07


def now():
    return datetime.now(IST)


def log(*a):
    print(f"[{now():%H:%M:%S}]", *a, flush=True)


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


def _reset_auth_flag():
    global AUTH_FAIL
    AUTH_FAIL = False


def _mark_auth_fail():
    global AUTH_FAIL
    AUTH_FAIL = True


# ---- option-chain pacing shared by every engine on the same Dhan token
# Dhan allows 1 option-chain request every 3 s. HA-BB (this file) and the Wed
# strangle (which imports this file) run as separate GitHub jobs at the same
# time and cannot see each other's calls, so on 28 and 30 Dec their Nifty chain
# calls collided about once a minute and Dhan answered 805 "Too many requests"
# (287 times on 30 Dec). They now share the wall clock instead: every minute is
# cut into 15 slots of 4 s. The Wed strangle owns slot 7 (:28-:32 of each
# minute); HA-BB uses every slot except 6, 7 and 8, so no two calls from the two
# engines are ever closer than 4 s, and one engine never calls twice in 4 s.
CHAIN_SLOT = 4.0
SLOTS_PER_MIN = 15
CHAIN_SLOTS = {"habb": [i for i in range(SLOTS_PER_MIN) if i not in (6, 7, 8)],
               "wed": [7]}
CHAIN_OWNER = "habb"     # wed_strangle_paper.py sets this to "wed"
_last_slot = [None]
RATE_HITS = [0]


def wait_chain_slot():
    mine = CHAIN_SLOTS.get(CHAIN_OWNER, CHAIN_SLOTS["habb"])
    while True:
        t = time.time()
        n = int(t // CHAIN_SLOT)
        if n % SLOTS_PER_MIN in mine and n != _last_slot[0] and t - n * CHAIN_SLOT < 0.5:
            _last_slot[0] = n
            return
        time.sleep(max(0.01, (n + 1) * CHAIN_SLOT - t + 0.02))


def _rate_report():
    if RATE_HITS[0]:
        log("Dhan rate-limit (805) replies this run:", RATE_HITS[0])
    else:
        log("Dhan rate-limit (805) replies this run: 0")


atexit.register(_rate_report)


def dhan(path, body, retries=3):
    data = json.dumps(body)
    is_chain = path.startswith("/optionchain")
    for i in range(retries):
        if is_chain:
            wait_chain_slot()
        try:
            r = subprocess.run(
                ["curl", "-s", "-m", "30", "-X", "POST",
                 f"https://api.dhan.co/v2{path}",
                 "-H", "Content-Type: application/json",
                 "-H", "Accept: application/json",
                 "-H", f"access-token: {DHAN_TOKEN}",
                 "-H", f"client-id: {DHAN_CLIENT}",
                 "--data-binary", data],
                capture_output=True, text=True, timeout=45)
            d = json.loads(r.stdout)
            if isinstance(d, dict) and d.get("status") == "failed":
                log("api failed", path, str(d)[:140])
                if "808" in str(d.get("data", "")) or "Authentication Failed" in str(d):
                    _mark_auth_fail()
                if "805" in str(d.get("data", "")) or "Too many" in str(d):
                    RATE_HITS[0] += 1
                    time.sleep(4 * (i + 1))     # back off longer each time, then the next free slot
                else:
                    time.sleep(4)
                continue
            return d
        except Exception as e:
            log("api err", path, type(e).__name__, str(e)[:90])
            time.sleep(4)
    return None


# ------------------------------------------------------------------ candles
class Series:
    """Builds tf_min-minute OHLC from price samples, then HA + Bollinger.

    tf_min defaults to the module's TF_MIN (3-min). The Nifty SELL-only series
    built on expiry day is given tf_min=SELL_EXPIRY_TF_MIN (1-min) instead,
    while the BUY series for the same leg stays on the normal timeframe.
    """

    def __init__(self, name, tf_min=None):
        self.name = name
        self.tf_min = TF_MIN if tf_min is None else tf_min
        self.bars = []          # completed: dict(t,o,h,l,c)
        self.cur = None
        self.cur_min = None

    def sample(self, px, ts):
        m = ts.replace(minute=(ts.minute // self.tf_min) * self.tf_min, second=0, microsecond=0)
        if self.cur_min != m:
            if self.cur:
                self.bars.append(self.cur)
            self.cur_min = m
            self.cur = dict(t=m, o=px, h=px, l=px, c=px)
            return True          # a bar just completed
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
            out.append(dict(t=b["t"], ho=ho, hc=hc,
                            hh=max(b["h"], ho, hc), hl=min(b["l"], ho, hc),
                            o=b["o"], h=b["h"], l=b["l"], c=b["c"],
                            green=hc > ho))
        return out

    def is_live(self, lookback=5):
        """False when the feed is frozen (holiday, or a stalled data source).

        On a non-trading day the option chain keeps returning the same stale
        last_price, which would build zero-range candles: std dev collapses to 0,
        every candle sits on the lower band, and the engine would invent signals
        out of a dead feed. So require real movement before trusting a signal.
        """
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


# ------------------------------------------------------------------ trades
class Trade:
    def __init__(self, sym, strike, opt, entry, sl, lot, side="BUY"):
        self.sym, self.strike, self.opt = sym, strike, opt
        self.entry, self.sl, self.lot = entry, sl, lot
        self.side = side
        if side == "BUY":
            self.risk = round(entry - sl, 2)
            self.t1 = round(entry + RR1 * self.risk, 2)
            self.t2 = round(entry + RR2 * self.risk, 2)
        else:
            self.risk = round(sl - entry, 2)
            self.t1 = max(round(entry - SELL_RR * self.risk, 2), TICK)
            self.t2 = self.t1       # sell: both lots exit at 1:2
        self.lot2_sl = sl
        self.filled = False
        self.lot1_exit = None
        self.lot2_exit = None
        self.signal_time = now().strftime("%H:%M")
        self.fill_time = None
        self.outcome = None

    def head(self):
        return f"<b>{self.side} {self.sym} {self.strike} {self.opt}</b>"

    def alert_signal(self):
        if self.side == "BUY":
            tg(f"\U0001f4e2 SIGNAL (paper)\n{self.head()}\n"
               f"Buy above: {self.entry}\nSL: {self.sl}  (risk {self.risk})\n"
               f"T1 1:2 = {self.t1}\nT2 1:3 = {self.t2}\n"
               f"Qty: 2 x {self.lot} = {2*self.lot}")
        else:
            tg(f"\U0001f4e2 SIGNAL (paper)\n{self.head()}\n"
               f"Sell below: {self.entry}\nSL: {self.sl}  (risk {self.risk})\n"
               f"Target 1:2 = {self.t1}\n"
               f"Qty: 2 x {self.lot} = {2*self.lot}")

    def _pnl_pts(self, px):
        return (px - self.entry) if self.side == "BUY" else (self.entry - px)

    def on_bar(self, bar):
        """Returns True when the trade is finished."""
        if self.side == "SELL":
            return self._on_bar_sell(bar)
        hi, lo, cl = bar["h"], bar["l"], bar["c"]
        if not self.filled:
            if hi >= self.entry:
                self.filled = True
                self.fill_time = bar["t"].strftime("%H:%M")
                tg(f"✅ ENTRY filled (paper)\n{self.head()} @ {self.entry}\n"
                   f"SL {self.sl} | T1 {self.t1} | T2 {self.t2}")
            else:
                return False
        # stop checked before target inside the same candle (conservative)
        if self.lot1_exit is None:
            if lo <= self.sl:
                self.lot1_exit = self.lot2_exit = self.sl
                self.outcome = "SL hit"
                tg(f"❌ SL HIT (paper)\n{self.head()} @ {self.sl}\n"
                   f"Loss: {round((self.sl-self.entry)*self.lot*2,2)}")
                return True
            if hi >= self.t1:
                self.lot1_exit = self.t1
                self.lot2_sl = self.entry
                tg(f"\U0001f3af T1 HIT 1:2 (paper)\n{self.head()} @ {self.t1}\n"
                   f"Lot 1 booked. Lot 2 SL -> cost to cost ({self.entry}). Target {self.t2}")
            return False
        if lo <= self.lot2_sl:
            self.lot2_exit = self.lot2_sl
            self.outcome = "T1 hit, lot2 cost-to-cost"
            tg(f"⚪ Lot 2 exited at cost to cost (paper)\n{self.head()} @ {self.lot2_sl}")
            return True
        if hi >= self.t2:
            self.lot2_exit = self.t2
            self.outcome = "T2 hit"
            tg(f"\U0001f3c6 T2 HIT 1:3 (paper)\n{self.head()} @ {self.t2}\n"
               f"Total: {round((self.lot1_exit-self.entry)*self.lot + (self.t2-self.entry)*self.lot,2)}")
            return True
        return False

    def _on_bar_sell(self, bar):
        hi, lo = bar["h"], bar["l"]
        if not self.filled:
            if lo <= self.entry:
                self.filled = True
                self.fill_time = bar["t"].strftime("%H:%M")
                tg(f"✅ ENTRY filled (paper)\n{self.head()} @ {self.entry}\n"
                   f"SL {self.sl} | Target {self.t1}")
            else:
                return False
        # stop checked before target inside the same candle (conservative)
        if hi >= self.sl:
            self.lot1_exit = self.lot2_exit = self.sl
            self.outcome = "SL hit"
            tg(f"❌ SL HIT (paper)\n{self.head()} @ {self.sl}\n"
               f"Loss: {round((self.entry-self.sl)*self.lot*2,2)}")
            return True
        if lo <= self.t1:
            self.lot1_exit = self.lot2_exit = self.t1
            self.outcome = "Target 1:2 hit"
            tg(f"\U0001f3af TARGET 1:2 HIT (paper)\n{self.head()} @ {self.t1}\n"
               f"Profit: {round((self.entry-self.t1)*self.lot*2,2)}")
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
        return round((self._pnl_pts(self.lot1_exit) + self._pnl_pts(self.lot2_exit)) * self.lot, 2)

    def row(self, day):
        return [day, self.sym, self.strike, self.opt, self.signal_time, self.fill_time or "",
                self.entry, self.sl, self.risk, self.t1, self.t2,
                self.lot1_exit if self.lot1_exit is not None else "",
                self.lot2_exit if self.lot2_exit is not None else "",
                2 * self.lot, self.gross(), self.outcome or "no fill", self.side]


# ------------------------------------------------------------------ engine
def nearest_expiry(sym):
    c = SYMBOLS[sym]
    d = dhan("/optionchain/expirylist", {"UnderlyingScrip": c["scrip"], "UnderlyingSeg": c["seg"]})
    if not d or not d.get("data"):
        return None
    today = now().date().isoformat()
    for e in sorted(d["data"]):
        if e >= today:
            return e
    return None


def chain(sym, expiry):
    c = SYMBOLS[sym]
    return dhan("/optionchain", {"UnderlyingScrip": c["scrip"], "UnderlyingSeg": c["seg"],
                                 "Expiry": expiry})


def strike_key(oc, strike):
    for k in oc:
        try:
            if abs(float(k) - strike) < 0.01:
                return k
        except ValueError:
            continue
    return None


# ------------------------------------------------------------------ handoff
# GitHub Actions kills any single job at a hard 6 hours, whatever
# timeout-minutes says. The engine must be alive at 09:07 for the pre-open
# strike, so one job could never reach 15:30 - on 02 Dec the run was killed at
# 14:26 with a position still open: no SL alert, and because the log was only
# written at the very end, the whole day's 11 trades were lost too.
# So the day is split across two jobs of the same workflow run:
#   capture  09:05 -> ~09:36  pre-open strike + Bollinger warm-up, hands over a
#                             state file (bars, open positions, finished trades)
#   engine   ~09:36 -> 15:30  trades off that state; its own 6h clock ends 15:36
# Every finished trade is appended to the CSV the moment it closes, so a kill
# can never swallow more than the single trade still open.
STATE_JSON = os.environ.get("HABB_STATE", "habb_state.json")
WARM_T = (9, 36)
WARM_CAP_MIN = 110      # late/manual start: give up warming after this long
DAY = None
MODE = "engine"


def hm(t):
    return t[0] * 60 + t[1]


def mins_now():
    return now().hour * 60 + now().minute


def wait_until(t, step=5):
    while mins_now() < hm(t):
        time.sleep(step)


def ser_dump(s):
    return [dict(t=b["t"].isoformat(), o=b["o"], h=b["h"], l=b["l"], c=b["c"]) for b in s.bars]


def ser_load(name, raw, tf_min=None):
    s = Series(name, tf_min=tf_min)
    s.bars = [dict(t=datetime.fromisoformat(b["t"]), o=b["o"], h=b["h"], l=b["l"], c=b["c"])
              for b in raw]
    return s


TRADE_F = ("sym", "strike", "opt", "entry", "sl", "lot", "risk", "t1", "t2", "lot2_sl",
           "filled", "lot1_exit", "lot2_exit", "signal_time", "fill_time", "outcome", "side")


def trade_dump(tr):
    return {k: getattr(tr, k) for k in TRADE_F}


def trade_load(d):
    tr = Trade(d["sym"], d["strike"], d["opt"], d["entry"], d["sl"], d["lot"],
               d.get("side", "BUY"))
    for k in TRADE_F:
        setattr(tr, k, d.get(k, "BUY") if k == "side" else d[k])
    return tr


def state_dump(state, path):
    out = {"day": DAY, "syms": {}}
    for sym, st in state.items():
        if not st.get("strike"):
            continue
        out["syms"][sym] = dict(
            expiry=st["expiry"], strike=st["strike"], key=st["key"], spot=st["spot"],
            stopped=st["stopped"], sl_hits=sorted(st["sl_hits"]), armed=st["armed"],
            s_stopped=st["s_stopped"], s_sl_hits=sorted(st["s_sl_hits"]),
            expiry_day_sell=st.get("expiry_day_sell", False),
            bars={opt: ser_dump(s) for opt, s in st["series"].items()},
            sell_bars={opt: ser_dump(s) for opt, s in st.get("sell_series", {}).items()},
            trades=[trade_dump(t) for t in st["trades"]],
            open={opt: trade_dump(t) for opt, t in st["open"].items()})
    with open(path, "w") as f:
        json.dump(out, f)
    log("state ->", path, {s: len(v["bars"]["CE"]) for s, v in out["syms"].items()}, "CE bars")


def state_load(path):
    with open(path) as f:
        d = json.load(f)
    if d.get("day") != DAY:
        tg(f"⚠️ HA-BB paper: handoff state {d.get('day')} ki hai, aaj {DAY} hai — engine band.")
        sys.exit(1)
    state = {}
    for sym, v in d["syms"].items():
        state[sym] = dict(
            expiry=v["expiry"], strike=v["strike"], key=v["key"], spot=v["spot"],
            expiry_day_sell=v.get("expiry_day_sell", False),
            series={opt: ser_load(f"{sym} {v['strike']} {opt}", raw)
                    for opt, raw in v["bars"].items()},
            trades=[trade_load(t) for t in v["trades"]],
            open={opt: trade_load(t) for opt, t in v["open"].items()},
            sl_hits=set(v["sl_hits"]), stopped=v["stopped"], armed=v["armed"],
            s_sl_hits=set(v.get("s_sl_hits", [])), s_stopped=v.get("s_stopped", False))
        if v.get("sell_bars"):
            state[sym]["sell_series"] = {
                opt: ser_load(f"{sym} {v['strike']} {opt} sell1m", raw, tf_min=SELL_EXPIRY_TF_MIN)
                for opt, raw in v["sell_bars"].items()}
    return state


def log_trade(tr):
    """Append one finished trade right away - never hold the day's log in memory."""
    if MODE == "capture":
        return          # the capture runner's file is thrown away; engine logs these
    write_log([tr.row(DAY)])


# ------------------------------------------------------------------ polling
def poll_once(state, last_px):
    """One sweep over every watched leg. Returns how many candles completed.

    Normally one series per leg drives both BUY and SELL checks. On a Nifty
    expiry day, that leg also gets its own 1-min sell_series: the normal
    series then drives BUY only, and sell_series drives SELL only, so the
    two sides run on independent clocks for the rest of that day.
    """
    done = 0
    for sym, st in state.items():
        if not st.get("strike"):
            continue
        c = chain(sym, st["expiry"])
        time.sleep(POLL_GAP)
        if not c or not c.get("data"):
            continue
        node = c["data"].get("oc", {}).get(st["key"], {})
        ts = now()
        split_sell = bool(st.get("sell_series"))
        for opt in ("CE", "PE"):
            leg = node.get(opt.lower()) or {}
            px = leg.get("last_price")
            if not px:
                continue
            last_px[(sym, opt)] = px
            fpx = float(px)
            ser = st["series"][opt]
            if ser.sample(fpx, ts):
                done += 1
                handle_bar(st, sym, opt, ser, do_sell=not split_sell)
            if split_sell:
                sell_ser = st["sell_series"][opt]
                if sell_ser.sample(fpx, ts):
                    done += 1
                    handle_bar(st, sym, opt, sell_ser, do_buy=False)
    return done


def all_series(state):
    out = []
    for st in state.values():
        out.extend(st.get("series", {}).values())
        out.extend(st.get("sell_series", {}).values())
    return out


# ------------------------------------------------------------------ capture job
def capture():
    # Fetch near 09:07 rather than at job start: on 30 Nov the Dhan token was
    # refreshed after the run had begun and the 08:21 expiry call died with 808.
    wait_until(SPOT_T, 20)

    state = {}
    warned = False
    while True:
        _reset_auth_flag()
        for sym in SYMBOLS:
            if sym in state:
                continue
            exp = nearest_expiry(sym)
            time.sleep(POLL_GAP)
            if not exp:
                log("no expiry for", sym)
                continue
            state[sym] = dict(expiry=exp, strike=None, key=None, spot=None,
                              series={}, trades=[], open={}, sl_hits=set(),
                              stopped=False, armed={},
                              s_sl_hits=set(), s_stopped=False)
            log(sym, "expiry", exp)
        if state:
            break
        if AUTH_FAIL and not warned:
            warned = True
            tg("⚠️ HA-BB paper: Dhan token rejected (808 — token/client id invalid).\n"
               "Update the DHAN_ACCESS_TOKEN secret now — this run keeps retrying until "
               f"{OPEN_T[0]:02d}:{OPEN_T[1]:02d}.")
        if mins_now() >= hm(OPEN_T) - 1:
            break
        time.sleep(30)

    lines = []
    for sym, st in state.items():
        c = chain(sym, st["expiry"])
        time.sleep(POLL_GAP)
        if not c or not c.get("data"):
            log("no chain", sym)
            continue
        spot = c["data"].get("last_price")
        step = SYMBOLS[sym]["step"]
        strike = round(spot / step) * step
        k = strike_key(c["data"].get("oc", {}), strike)
        if not k:
            log("strike not in chain", sym, strike)
            continue
        st.update(spot=spot, strike=int(strike), key=k)
        st["series"] = {"CE": Series(f"{sym} {int(strike)} CE"),
                        "PE": Series(f"{sym} {int(strike)} PE")}
        expiry_today = sym in SELL_SYMS and st["expiry"] == DAY
        st["expiry_day_sell"] = expiry_today
        if expiry_today:
            st["sell_series"] = {"CE": Series(f"{sym} {int(strike)} CE sell1m", tf_min=SELL_EXPIRY_TF_MIN),
                                 "PE": Series(f"{sym} {int(strike)} PE sell1m", tf_min=SELL_EXPIRY_TF_MIN)}
        tag = " (expiry day \u2192 SELL on 1-min)" if expiry_today else ""
        lines.append(f"{sym}: spot {spot} -> <b>{int(strike)}</b> CE &amp; PE (exp {st['expiry']}){tag}")

    if not lines:
        why = (" Dhan token rejected (808) — update the DHAN_ACCESS_TOKEN secret."
               if AUTH_FAIL else " Dhan option-chain data unavailable.")
        tg("⚠️ HA-BB paper: could not build watchlist today." + why)
        sys.exit(1)

    late = ""
    if mins_now() > hm(SPOT_T) + 3:
        late = f"\n⚠️ Late start — spot taken at {now():%H:%M}, not pre-market."
    any_exp_sell = any(st.get("expiry_day_sell") for st in state.values())
    sell_tf_note = (
        f"\n<b>Nifty SELL</b>: aaj expiry day hai -> 1-min HA par chalega "
        f"(ready ~{BB_N*SELL_EXPIRY_TF_MIN} min baad); BUY {TF_MIN}-min par hi rahega"
        if any_exp_sell else "")
    tg("\U0001f514 <b>HA + Bollinger paper test</b>\n" + "\n".join(lines) + late + sell_tf_note +
       f"\n\n{TF_MIN}-min Heikin Ashi, BB({BB_N},{int(BB_K)})  (Bollinger ~{BB_N*TF_MIN} min baad ready)"
       f"\n<b>BUY</b>: lower band touch → first green HA candle → buy above its high"
       f"\nSL = swing low − {int(SL_BUFFER)} | Lot1 1:2, Lot2 1:3 cost-to-cost"
       f"\n<b>SELL (sirf Nifty)</b>: upper band touch → first red HA candle → sell below its low"
       f"\nSL = swing high + {int(SL_BUFFER)} | Target 1:2"
       "\n\n<i>Paper only. No orders placed.</i>")

    wait_until(OPEN_T)

    # sanity check: pre-open spot vs spot just after the open, in case the
    # pre-open figure was a stale previous close.
    time.sleep(45)
    checks = []
    for sym, st in state.items():
        if not st.get("strike"):
            continue
        c = chain(sym, st["expiry"])
        time.sleep(POLL_GAP)
        if c and c.get("data"):
            o = c["data"].get("last_price")
            if o:
                checks.append(f"{sym}: pre-open {st['spot']} → after open {o} "
                              f"(diff {round(o - st['spot'], 2)})")
    if checks:
        tg("\U0001f50e <b>Spot check</b>\n" + "\n".join(checks) +
           "\n<i>Strike pre-open price se hi fix rakha gaya hai.</i>")

    # ---- warm-up: build the Bollinger window, and trade it, until handover.
    # Signals here are real trades; they travel to the engine inside the state.
    log("warm-up sampling")
    started = now()
    last_px = {}
    while True:
        poll_once(state, last_px)
        if mins_now() < hm(WARM_T):
            continue
        ready = [s for s in all_series(state) if len(s.bars) >= BB_N]
        if len(ready) == len(all_series(state)):
            break
        if (now() - started).total_seconds() / 60.0 >= WARM_CAP_MIN:
            log("warm-up cap reached with", len(ready), "ready series")
            break
        if mins_now() >= hm(CLOSE_T):
            tg("⚠️ HA-BB paper: warm-up poora nahi hua, din khatam. Koi trade nahi.")
            sys.exit(1)

    # holiday / frozen-feed guard: a stale chain repeats one last_price, every
    # candle then sits on a zero-width band and the engine invents signals.
    ready = [s for s in all_series(state) if len(s.bars) >= 6]
    if ready and not any(s.is_live() for s in ready):
        tg("⏸️ HA-BB paper: premium feed bilkul nahi hil raha — lagta hai non-trading "
           "day hai. Koi trade nahi liya, engine start nahi hoga.")
        log("feed frozen, no handover")
        sys.exit(1)

    state_dump(state, STATE_JSON)
    log("handover ready")


# ------------------------------------------------------------------ engine job
def engine():
    if not os.path.exists(STATE_JSON):
        tg("⚠️ HA-BB paper: handoff state file nahi mili — engine start nahi hua.")
        sys.exit(1)
    state = state_load(STATE_JSON)

    # trades already finished during warm-up: log them now, in the runner that
    # actually commits the CSV.
    for st in state.values():
        for tr in st["trades"]:
            log_trade(tr)

    log("engine running", {s: st["strike"] for s, st in state.items()})
    last_px = {}
    last_bar = now()
    while mins_now() < hm(CLOSE_T):
        if poll_once(state, last_px):
            last_bar = now()
        elif (now() - last_bar).total_seconds() / 60.0 >= 30:
            tg("⚠️ HA-BB paper: 30 min se Dhan se nayi candle nahi aayi. "
               "Engine band — data feed check karni padegi.")
            log("no candles for 30 min, exiting")
            break
        if st_all_stopped(state):
            log("all symbols stopped for the day")
            break

    # ---- square off and report
    for sym, st in state.items():
        for slot, tr in list(st.get("open", {}).items()):
            px = last_px.get((sym, tr.opt))
            if px and tr.force_close(float(px)):
                tg(f"\U0001f534 EOD square-off (paper)\n{tr.head()} @ {px}")
            st["trades"].append(tr)
            st["open"].pop(slot, None)
            log_trade(tr)
    report(state, DAY)


def main():
    global DAY, MODE
    MODE = sys.argv[1] if len(sys.argv) > 1 else "engine"
    DAY = now().date().isoformat()
    if MODE not in ("capture", "engine"):
        sys.exit(f"usage: {sys.argv[0]} capture|engine")
    if not DHAN_TOKEN:
        tg("⚠️ HA-BB paper engine: DHAN_ACCESS_TOKEN missing, not starting.")
        sys.exit(1)
    log("mode", MODE, "day", DAY)
    capture() if MODE == "capture" else engine()

def st_all_stopped(state):
    """Engine may stop early only when every symbol is fully done: BUY day-stop
    hit, SELL day-stop hit (or selling not allowed), and no trade still open.
    A BUY day-stop must never cut an open SELL trade."""
    live = {s: st for s, st in state.items() if st.get("strike")}
    if not live:
        return False
    for sym, st in live.items():
        if st["open"]:
            return False
        if not st["stopped"]:
            return False
        if sym in SELL_SYMS and not st["s_stopped"]:
            return False
    return True


def _close_trade(st, sym, slot, tr):
    st["trades"].append(tr)
    st["open"].pop(slot, None)
    log_trade(tr)
    if tr.outcome == "SL hit" and tr.side == "BUY":
        st["sl_hits"].add(tr.opt)
        if {"CE", "PE"} <= st["sl_hits"]:
            st["stopped"] = True
            tg(f"\U0001f6d1 <b>{sym} BUY day stop</b>\nBUY CE and PE both hit SL. "
               f"No new BUY trade today. SELL trades chalte rahenge.")
    elif tr.outcome == "SL hit" and tr.side == "SELL":
        st["s_sl_hits"].add(tr.opt)
        if {"CE", "PE"} <= st["s_sl_hits"]:
            st["s_stopped"] = True
            tg(f"\U0001f6d1 <b>{sym} SELL day stop</b>\nSELL CE and PE both hit SL. "
               f"No new SELL trade today.")


def handle_bar(st, sym, opt, ser, do_buy=True, do_sell=True):
    """Called when one of a leg's candles has just completed.

    BUY and SELL are independent: a leg can carry one open BUY (slot = opt)
    and one open SELL (slot = opt + '_S') at the same time. Normally both run
    off the same series (do_buy=do_sell=True, the original behaviour). On a
    Nifty expiry day the two sides run off separate series with separate
    clocks (normal-TF BUY, 1-min SELL), so poll_once calls this once per
    series with only the matching side switched on.
    """
    ha = ser.ha()
    if not ha:
        return
    i = len(ha) - 1
    bar = ha[i]
    bslot, sslot = opt, opt + "_S"

    # manage open trades on this leg
    if do_buy:
        tr = st["open"].get(bslot)
        if tr is not None and tr.on_bar(bar):
            _close_trade(st, sym, bslot, tr)
    if do_sell:
        tr = st["open"].get(sslot)
        if tr is not None and tr.on_bar(bar):
            _close_trade(st, sym, sslot, tr)

    if not ser.is_live():
        return

    # ---- BUY setup (day-stop applies only to buying)
    if do_buy and bslot not in st["open"] and not st["stopped"]:
        lower = ser.lower_band(ha, i)
        if lower is not None:
            armed = st["armed"].get(opt)
            if bar["hl"] <= lower:          # lower band touched -> arm
                st["armed"][opt] = dict(since=i)
                armed = st["armed"][opt]
            if armed and bar["green"]:      # first green HA candle -> entry above its high
                k = i - 1
                while k >= 0 and ha[k]["green"]:
                    k -= 1
                if k >= 0:
                    entry = round(bar["hh"] + TICK, 2)
                    sl = round(ha[k]["hl"] - SL_BUFFER, 2)
                    st["armed"].pop(opt, None)
                    if entry - sl > 0:
                        tr = Trade(sym, st["strike"], opt, entry, sl, SYMBOLS[sym]["lot"], "BUY")
                        st["open"][bslot] = tr
                        tr.alert_signal()

    # ---- SELL setup (Nifty only): upper band + first red HA candle
    if do_sell and sym in SELL_SYMS and sslot not in st["open"] and not st["s_stopped"]:
        upper = ser.upper_band(ha, i)
        if upper is None:
            return
        skey = opt + "_S"
        armed = st["armed"].get(skey)
        if bar["hh"] >= upper:
            st["armed"][skey] = dict(since=i)
            armed = st["armed"][skey]
        if armed and not bar["green"]:
            k = i - 1
            while k >= 0 and not ha[k]["green"]:
                k -= 1
            if k < 0:
                return
            entry = round(bar["hl"] - TICK, 2)
            sl = round(ha[k]["hh"] + SL_BUFFER, 2)
            st["armed"].pop(skey, None)
            if sl - entry > 0 and entry > TICK:
                tr = Trade(sym, st["strike"], opt, entry, sl, SYMBOLS[sym]["lot"], "SELL")
                st["open"][sslot] = tr
                tr.alert_signal()


def _sell_row(r, cum):
    # r = Trade.row(): drop t2 (same as t1 for sells) and side, add running total
    return r[:10] + r[11:16] + [round(cum, 2)]


def write_sell_log(rows):
    """SELL trades go to their own CSV with selling-only columns."""
    os.makedirs("data", exist_ok=True)
    new = not os.path.exists(SELL_CSV)
    cum = 0.0
    if not new:
        with open(SELL_CSV, newline="") as f:
            for d in csv.DictReader(f):
                cum = float(d.get("cum_pnl") or cum)
    out = []
    for r in rows:
        cum += float(r[14] or 0)
        out.append(_sell_row(r, cum))
    with open(SELL_CSV, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(SELL_HDR)
        w.writerows(out)
    log("wrote", len(out), "rows to", SELL_CSV)


def write_log(rows):
    if not rows:
        return
    buys = [r for r in rows if r[-1] != "SELL"]
    sells = [r for r in rows if r[-1] == "SELL"]
    if sells:
        write_sell_log(sells)
    if not buys:
        return
    os.makedirs("data", exist_ok=True)
    new = not os.path.exists(LOG_CSV)
    with open(LOG_CSV, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "symbol", "strike", "opt", "signal_time", "fill_time",
                        "entry", "sl", "risk", "t1", "t2", "lot1_exit", "lot2_exit",
                        "qty", "gross_pnl", "outcome", "side"])
        w.writerows(buys)
    log("wrote", len(buys), "rows to", LOG_CSV)


def report(state, day):
    trades = [t for st in state.values() for t in st["trades"]]
    filled = [t for t in trades if t.filled]
    if not filled:
        tg(f"\U0001f4ca <b>HA-BB paper {day}</b>\nNo entry triggered today.")
        return
    tot = sum(t.gross() for t in filled)
    lines = [f"\U0001f4ca <b>HA-BB paper {day}</b>",
             f"Trades: {len(filled)}   Gross: <b>{tot:,.0f}</b>", ""]
    for t in filled:
        lines.append(f"{t.side} {t.sym} {t.strike} {t.opt} @ {t.entry} → {t.gross():,.0f}  ({t.outcome})")
    lines.append("\n<i>Gross, before charges. Paper only.</i>")
    tg("\n".join(lines))


if __name__ == "__main__":
    main()
