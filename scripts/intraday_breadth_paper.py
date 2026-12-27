#!/usr/bin/env python3
"""
SKT Nifty50 HA-BB Intraday Strategy  --  PAPER / DEMO engine
See STRATEGY_BREADTH.md for the rules. No real orders are placed here.

Redesigned 15-Dec-2026: 1-min timeframe, Nifty 50 universe only, direction
from 9:30 gainers-vs-losers count (gainers>losers -> LONG day, losers>gainers
-> SHORT day, equal -> NO TRADE), entry on a Heikin Ashi + Bollinger Band
(20,2) pattern, SL = swing low/high of the last 2 candles, T1 = 1:2 (half
exit, SL to cost), T2 = 1:3 (remaining exit).

Live mode   : runs 09:15 -> 15:20 IST, polls every 60s.
              CSV har tick pe flush hoti hai, aur SIGTERM / deadline pe
              bhi -- GitHub ka 6-ghante job cap data nahi kha sakta.
Replay mode : REPLAY_DATE=YYYY-MM-DD re-runs that day on 1-min history
              (stocks must then be given via REPLAY_SYMBOLS).

Env:
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   (optional)
  DHAN_ACCESS_TOKEN, DHAN_CLIENT_ID      (live quotes + intraday 1-min OHLCV;
                                          CLIENT_ID marketfeed quote ke liye zaroori)
  RISK_RUPEES   default 2500
  MAX_TRADES    default 3 (Nifty 50 ke top gainers, buy-only)
  MAX_RUNTIME_MIN  default 352 (0 = no deadline). Isse pehle open trades
                   force-close hoke CSV likh di jaati hai.
  REPLAY_DATE, REPLAY_SYMBOLS, REPLAY_DIR
"""
import atexit, csv, json, math, os, signal, subprocess, sys, time
from datetime import datetime, timedelta, timezone, date

IST = timezone(timedelta(hours=5, minutes=30))
OUT_DIR = os.environ.get("OUT_DIR", "data")
RISK = float(os.environ.get("RISK_RUPEES", "2500"))
MAX_TRADES = int(os.environ.get("MAX_TRADES", "3"))
CAPITAL = float(os.environ.get("CAPITAL", "100000"))      # intraday capital
LEVERAGE = float(os.environ.get("LEVERAGE", "5"))          # MIS equity leverage
MAX_POS_VALUE = CAPITAL * LEVERAGE / MAX_TRADES             # per trade cap
MAX_MOVE_PCT = 5.0
# GitHub Actions ek job ko max 6 ghante chalne deta hai aur phir kaat deta
# hai. Us cap se pehle engine khud trades band karke CSV likh de.
MAX_RUNTIME_MIN = float(os.environ.get("MAX_RUNTIME_MIN", "352"))
INTERVAL = "1"                 # 1-min candles
BB_LEN = 20                    # Bollinger period -> ~20 min to form
BB_MULT = 2.0
DIRECTION_CHECK_AT = (9, 30)   # ek hi check, polling/band nahi -- gainers > losers?
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
DHAN_TOKEN = os.environ.get("DHAN_ACCESS_TOKEN", "")
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")


def log(*a):
    print(datetime.now(IST).strftime("%H:%M:%S"), *a, flush=True)


# ------------------------------------------------------- universe + live feed
# NOTE: www.nseindia.com/api/* GitHub runners (Azure/US IP) se block hota hai -
# isliye universe nsearchives.nseindia.com ki CSV se aur live price/pchg Dhan
# marketfeed quote se lete hain (dono Actions se reachable).
ARCHIVE = "https://nsearchives.nseindia.com"
DHAN_CLIENT = os.environ.get("DHAN_CLIENT_ID", "")

def _looks_like_csv(path, header_word="Symbol"):
    """NSE block/rate-limit pe CSV ki jagah HTML 'Access Denied' page aata hai
    (200 bytes se bada). Use asli file maan lena 24-12-2026 ki galti thi."""
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            head = f.read(2048)
    except Exception:
        return False
    if head.lstrip().startswith("<") or "<html" in head.lower():
        return False
    return header_word.lower() in head.lower()


def archive_file(rel, cache_key, retries=8, base=ARCHIVE, header_word="Symbol"):
    """nsearchives se file /tmp me laao; path return karo ('' = fail).
    GitHub Actions ke runner IP ko NSE kabhi-kabhi thodi der block/rate-limit
    karta hai (intermittent), isliye retries zyada aur backoff badhta hua
    rakha hai -- taaki ek-do second ke blips se pura din ka skip na ho.
    Fix 27-12-2026: sirf asli CSV hi cache/return hoti hai. Pehle block page
    (HTML) bhi '>200 bytes' maan ke cache ho jaata tha aur har retry wahi
    kharab file dobara padhta tha -- network pe dobara jaata hi nahi tha."""
    p = f"/tmp/nsearch_{cache_key}"
    if os.path.exists(p):
        if os.path.getsize(p) > 200 and _looks_like_csv(p, header_word):
            return p
        os.remove(p)
    for i in range(retries):
        r = subprocess.run(["curl", "-s", "-m", "30", "-o", p, "-w", "%{http_code}",
                            "-A", UA, "-H", "Referer: https://www.nseindia.com/",
                            f"{base}{rel}"],
                           capture_output=True, text=True, timeout=45)
        if (os.path.exists(p) and os.path.getsize(p) > 200
                and _looks_like_csv(p, header_word)):
            return p
        log(f"archive try {i + 1} fail ({base}{rel}) http={r.stdout.strip() or '?'}")
        if os.path.exists(p):
            os.remove(p)
        time.sleep(min(3 + i * 2, 15))
    log("archive fail", base + rel)
    return ""


# Nifty 50 list ke liye 2 online source, phir repo me save ki hui copy.
# Har successful download data/nifty50_list.csv ko taaza kar deta hai, aur
# NSE daily job (scripts/nse_daily.py) bhi roz shaam ise refresh karta hai.
NIFTY50_SNAPSHOT = os.path.join(OUT_DIR, "nifty50_list.csv")
INDEX_SOURCES = {
    "NIFTY 50": (
        (ARCHIVE, "/content/indices/ind_nifty50list.csv"),
        ("https://www.niftyindices.com", "/IndexConstituent/ind_nifty50list.csv"),
    ),
}
INDEX_SNAPSHOTS = {"NIFTY 50": NIFTY50_SNAPSHOT}


def _symbols_from_csv(p):
    out = []
    with open(p, newline="", encoding="utf-8", errors="ignore") as f:
        for row in csv.DictReader(f):
            row = {(k or "").strip(): v for k, v in row.items()}
            s = (row.get("Symbol") or row.get("SYMBOL") or "").strip().upper()
            if s:
                out.append(s)
    return out


_MEMBERS = {}


def index_members(name):
    """Index ke constituents (symbols). NSE ki published index CSV se;
    dono online source fail hon to repo ki saved copy se. Din me ek baar
    mil jaye to memory me rakh lete hain (09:30 pe dobara download nahi)."""
    if _MEMBERS.get(name):
        return _MEMBERS[name]
    out = _index_members(name)
    if out:
        _MEMBERS[name] = out
    return out


def _index_members(name):
    snap = INDEX_SNAPSHOTS.get(name)
    for k, (base, rel) in enumerate(INDEX_SOURCES.get(name, ())):
        p = archive_file(rel, f"{k}_{rel.rsplit('/', 1)[-1]}", retries=3, base=base)
        if not p:
            continue
        try:
            out = _symbols_from_csv(p)
        except Exception as e:
            log("index csv parse fail", base + rel, e)
            out = []
        if len(out) >= 45:
            if snap:
                try:
                    os.makedirs(os.path.dirname(snap), exist_ok=True)
                    new = open(p, encoding="utf-8", errors="ignore").read()
                    old = open(snap, encoding="utf-8", errors="ignore").read() \
                        if os.path.exists(snap) else ""
                    if new.strip() != old.strip():
                        open(snap, "w", encoding="utf-8").write(new)
                        log("index snapshot updated", snap)
                except Exception as e:
                    log("index snapshot save fail", e)
            return out
        log("index list too short", base + rel, len(out))
    if snap and os.path.exists(snap):
        try:
            out = _symbols_from_csv(snap)
        except Exception as e:
            log("index snapshot parse fail", e)
            out = []
        if len(out) >= 45:
            log(f"index list online nahi mili -- saved copy use ki ({snap}, {len(out)} symbols)")
            return out
    log("index list missing", name)
    return []


def tg(msg):
    log("TG:", msg.replace("\n", " | ")[:300])
    if not (TG_TOKEN and TG_CHAT):
        return
    subprocess.run(["curl", "-s", "-o", "/dev/null", "-m", "20", "-X", "POST",
                    f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                    "--form-string", f"chat_id={TG_CHAT}",
                    "--form-string", "parse_mode=HTML",
                    "--form-string", f"text={msg}"],
                   capture_output=True, timeout=30)


QUOTE_BATCH = 500           # chhote batch: ek call fail ho to poora data na jaaye
QUOTE_RETRY_WAITS = (3, 6, 12, 20)   # rate-limit (805 / DH-904) pe ruk kar dobara


def _is_rate_limited(d):
    if not isinstance(d, dict):
        return False
    if d.get("errorCode") == "DH-904" or d.get("errorType") == "Rate_Limit":
        return True
    data = d.get("data")
    return (d.get("status") == "failed" and isinstance(data, dict)
            and ("805" in data or "Too many requests" in str(data)))


def _quote_call(batch):
    """Ek /marketfeed/quote call; rate limit aaye to backoff ke saath retry."""
    body = json.dumps({"NSE_EQ": batch})
    for attempt in range(len(QUOTE_RETRY_WAITS) + 1):
        r = subprocess.run(["curl", "-s", "-m", "30", "-X", "POST",
                            "https://api.dhan.co/v2/marketfeed/quote",
                            "-H", "Content-Type: application/json",
                            "-H", "Accept: application/json",
                            "-H", f"access-token: {DHAN_TOKEN}",
                            "-H", f"client-id: {DHAN_CLIENT}",
                            "--data-binary", body],
                           capture_output=True, text=True, timeout=45)
        try:
            d = json.loads(r.stdout)
        except Exception:
            d = None
            log("quote parse fail", r.stdout[:250])
        if d is not None and not _is_rate_limited(d):
            return d
        if attempt < len(QUOTE_RETRY_WAITS):
            w = QUOTE_RETRY_WAITS[attempt]
            log(f"quote rate-limit/parse fail, {w}s ruk kar retry {attempt + 1}")
            time.sleep(w)
        else:
            log("quote fail after retries", str(d)[:250])
    return d if isinstance(d, dict) else None


def dhan_quote(symbols):
    """symbol -> dict(ltp, prev_close, pchg, vol). Dhan /v2/marketfeed/quote."""
    out = {}
    if not (DHAN_TOKEN and DHAN_CLIENT):
        log("dhan quote skip: " + ("DHAN_CLIENT_ID missing" if DHAN_TOKEN
                                   else "DHAN_ACCESS_TOKEN missing"))
        return out
    sm = scrip_map()
    ids, back = [], {}
    for s in symbols:
        sid = sm.get(s)
        if sid:
            ids.append(int(sid))
            back[str(sid)] = s
    if not ids:
        log("dhan quote: koi security id resolve nahi hui")
        return out
    for i in range(0, len(ids), QUOTE_BATCH):
        d = _quote_call(ids[i:i + QUOTE_BATCH])
        if d is None:
            time.sleep(1.1)
            continue
        seg = (d.get("data") or {}).get("NSE_EQ") or {}
        if not seg:
            log("quote empty", str(d)[:250])
        for sid, q in seg.items():
            sym = back.get(str(sid))
            if not sym:
                continue
            try:
                ltp = float(q.get("last_price") or 0)
                prev = float((q.get("ohlc") or {}).get("close") or 0)
            except Exception:
                continue
            if ltp <= 0 or prev <= 0:
                continue
            out[sym] = dict(ltp=ltp, prev_close=prev, vol=float(q.get("volume") or 0),
                            pchg=round((ltp - prev) / prev * 100, 2))
        time.sleep(1.1)        # Dhan rate limit: 1 req/sec
    return out


# ------------------------------------------------------------- 1. direction
def direction_and_picks():
    """9:30 ek hi check: Nifty 50 me gainers vs losers ki count.
    gainers > losers -> LONG day (top gainers pe buy)
    losers > gainers -> SHORT day (top losers pe sell)
    barabar (same) -> aaj NO TRADE."""
    universe = index_members("NIFTY 50")
    if not universe:
        log("universe empty: NIFTY 50 list na online mili na saved copy")
        return None
    q = dhan_quote(universe)
    if not q:
        return None
    uq = [(s, q[s]) for s in universe if s in q]
    adv = sum(1 for _, x in uq if x["pchg"] > 0)
    dec = sum(1 for _, x in uq if x["pchg"] < 0)
    log(f"9:30 Nifty50 gainers {adv} / losers {dec} | quotes {len(q)}/{len(universe)}")
    if adv == dec:
        return dict(side="NONE", advances=adv, declines=dec, quotes=q)
    if adv > dec:
        side = "LONG"
        cands = [dict(symbol=s, pchg=x["pchg"], ltp=x["ltp"])
                 for s, x in uq if 0 < x["pchg"] <= MAX_MOVE_PCT]
        cands.sort(key=lambda m: m["pchg"], reverse=True)
    else:
        side = "SHORT"
        cands = [dict(symbol=s, pchg=x["pchg"], ltp=x["ltp"])
                 for s, x in uq if -MAX_MOVE_PCT <= x["pchg"] < 0]
        cands.sort(key=lambda m: m["pchg"])
    picks = cands[:MAX_TRADES]
    return dict(side=side, advances=adv, declines=dec, quotes=q, picks=picks)


# ------------------------------------------------------------- 2. candles
_SCRIP = {}


def scrip_map():
    global _SCRIP
    if _SCRIP:
        return _SCRIP
    p = "/tmp/dhan_scrip.csv"
    if not os.path.exists(p):
        subprocess.run(["curl", "-s", "-m", "120", "-o", p,
                        "https://images.dhan.co/api-data/api-scrip-master.csv"],
                       capture_output=True, timeout=180)
    try:
        with open(p, newline="", encoding="utf-8", errors="ignore") as f:
            for row in csv.DictReader(f):
                if (row.get("SEM_EXM_EXCH_ID") == "NSE"
                        and row.get("SEM_SEGMENT") == "E"
                        and row.get("SEM_SERIES") in ("EQ", "BE")):
                    _SCRIP[row.get("SEM_TRADING_SYMBOL", "").strip()] = row.get("SEM_SMST_SECURITY_ID")
    except Exception as e:
        log("scrip map error", e)
    return _SCRIP


def dhan_intraday(symbol, interval=INTERVAL, days_back=2):
    sid = scrip_map().get(symbol)
    if not (sid and DHAN_TOKEN):
        return []
    today = datetime.now(IST).date()
    body = json.dumps({
        "securityId": str(sid), "exchangeSegment": "NSE_EQ", "instrument": "EQUITY",
        "interval": interval,
        "fromDate": str(today - timedelta(days=days_back)), "toDate": str(today),
    })
    r = subprocess.run(["curl", "-s", "-m", "30", "-X", "POST",
                        "https://api.dhan.co/v2/charts/intraday",
                        "-H", "Content-Type: application/json",
                        "-H", "Accept: application/json",
                        "-H", f"access-token: {DHAN_TOKEN}",
                        "--data-binary", body],
                       capture_output=True, text=True, timeout=45)
    try:
        d = json.loads(r.stdout)
    except Exception:
        log("dhan parse fail", symbol, r.stdout[:200])
        return []
    if "open" not in d:
        log("dhan err", symbol, str(d)[:200])
        return []
    out = []
    for i in range(len(d["open"])):
        ts = datetime.fromtimestamp(d["timestamp"][i], tz=timezone.utc).astimezone(IST)
        out.append(dict(t=ts, o=float(d["open"][i]), h=float(d["high"][i]),
                        l=float(d["low"][i]), c=float(d["close"][i]),
                        v=float(d["volume"][i])))
    return out


def heikin_ashi(bars):
    """Real candles -> Heikin Ashi (o,h,l,c), index-aligned with bars."""
    ha = []
    for i, b in enumerate(bars):
        ho = (b["o"] + b["c"]) / 2 if i == 0 else (ha[-1]["o"] + ha[-1]["c"]) / 2
        hc = (b["o"] + b["h"] + b["l"] + b["c"]) / 4
        hh = max(b["h"], ho, hc)
        hl = min(b["l"], ho, hc)
        ha.append(dict(t=b["t"], o=ho, h=hh, l=hl, c=hc))
    return ha


def bollinger(ha, n=BB_LEN, mult=BB_MULT):
    """HA close par (lower, mid, upper); i < n-1 -> (None, None, None)."""
    out = []
    closes = [x["c"] for x in ha]
    for i in range(len(ha)):
        if i + 1 < n:
            out.append((None, None, None))
            continue
        window = closes[i + 1 - n:i + 1]
        m = sum(window) / n
        var = sum((x - m) ** 2 for x in window) / n
        sd = var ** 0.5
        out.append((m - mult * sd, m, m + mult * sd))
    return out


# ------------------------------------------------------------- 3. trade state
class Trade:
    def __init__(self, symbol, side):
        self.symbol, self.side = symbol, side      # "LONG" ya "SHORT"
        self.state = "WATCH"      # WATCH -> OPEN -> CLOSED
        self.pending_a = None      # index of candle A
        self.entry = self.sl = self.t1 = self.t2 = None
        self.qty = self.qty_open = 0
        self.t1_done = False
        self.exits = []            # (reason, price, qty)
        self.pnl = 0.0

    def rupee(self, px_out, qty):
        d = (px_out - self.entry) if self.side == "LONG" else (self.entry - px_out)
        return d * qty


def arm(tr, bars, a_idx, b_idx):
    entry = bars[b_idx]["c"]          # B ke close par buy/sell
    if tr.side == "LONG":
        sl = min(bars[a_idx]["l"], bars[b_idx]["l"])   # swing low: pichle 2 candle
        risk = entry - sl
    else:
        sl = max(bars[a_idx]["h"], bars[b_idx]["h"])   # swing high: pichle 2 candle
        risk = sl - entry
    if risk <= 0:
        return None
    qty = int(RISK // risk)
    cap_qty = int(MAX_POS_VALUE // max(entry, 1))
    capped = qty > cap_qty
    qty = min(qty, cap_qty)
    if qty < 2:
        return f"{tr.symbol}: signal mila par SL {risk:.2f} bada hai, qty {qty} -> skip"
    qty = qty - (qty % 2)
    tr.entry, tr.sl = entry, sl
    tr.t1 = entry + 2 * risk if tr.side == "LONG" else entry - 2 * risk
    tr.t2 = entry + 3 * risk if tr.side == "LONG" else entry - 3 * risk
    tr.qty = tr.qty_open = qty
    tr.state = "OPEN"
    note = " (margin cap)" if capped else ""
    return (f"✅ <b>{tr.symbol}</b> {tr.side} ENTRY {entry:.2f} x{qty}{note}\n"
            f"SL {sl:.2f} | T1 {tr.t1:.2f} (1:2) | T2 {tr.t2:.2f} (1:3) "
            f"(risk Rs {qty * risk:.0f})")


def step(tr, bars, ha, bb, i):
    """Ek naya complete 1-min candle (index i) process karo."""
    msgs = []
    lb, mid, ub = bb[i]
    if tr.state == "OPEN":
        c = bars[i]
        if tr.side == "LONG":
            sl_hit, t1_hit, t2_hit = c["l"] <= tr.sl, c["h"] >= tr.t1, c["h"] >= tr.t2
        else:
            sl_hit, t1_hit, t2_hit = c["h"] >= tr.sl, c["l"] <= tr.t1, c["l"] <= tr.t2
        if sl_hit:
            q = tr.qty_open
            tr.pnl += tr.rupee(tr.sl, q)
            tr.exits.append(("SL" if not tr.t1_done else "COST", tr.sl, q))
            tr.qty_open = 0
            tr.state = "CLOSED"
            msgs.append(f"\U0001f6d1 <b>{tr.symbol}</b> {'SL' if not tr.t1_done else 'cost-to-cost'} "
                        f"{tr.sl:.2f} x{q} | trade PnL Rs {tr.pnl:.0f}")
            return msgs
        if t1_hit and not tr.t1_done:
            q = tr.qty // 2
            tr.pnl += tr.rupee(tr.t1, q)
            tr.exits.append(("T1", tr.t1, q))
            tr.qty_open -= q
            tr.t1_done = True
            tr.sl = tr.entry
            msgs.append(f"\U0001f3af <b>{tr.symbol}</b> T1 {tr.t1:.2f} x{q} hit | "
                        f"aadha nikla, SL cost pe {tr.entry:.2f} | booked Rs {tr.pnl:.0f}")
        if t2_hit and tr.t1_done and tr.qty_open > 0:
            q = tr.qty_open
            tr.pnl += tr.rupee(tr.t2, q)
            tr.exits.append(("T2", tr.t2, q))
            tr.qty_open = 0
            tr.state = "CLOSED"
            msgs.append(f"\U0001f3c1 <b>{tr.symbol}</b> T2 {tr.t2:.2f} x{q} hit | "
                        f"trade PnL Rs {tr.pnl:.0f}")
        return msgs

    if tr.state != "WATCH" or lb is None:
        return msgs
    is_red = ha[i]["c"] < ha[i]["o"]
    is_green = ha[i]["c"] > ha[i]["o"]

    if tr.side == "LONG":
        crossed = ha[i]["l"] < lb or ha[i]["c"] < lb            # A: red crosses below lower band
        a_ok = is_red and crossed
        plb = bb[i - 1][0] if i > 0 else None
        prev_crossed = plb is not None and (ha[i - 1]["l"] < plb or ha[i - 1]["c"] < plb)
        b_ok = is_green                                          # B: green, doesn't touch lower band
        touches = ha[i]["l"] <= lb or ha[i]["o"] <= lb
    else:
        crossed = ha[i]["c"] > ub or ha[i]["h"] > ub             # A: green crosses above upper band
        a_ok = is_green and crossed
        pub = bb[i - 1][2] if i > 0 else None
        prev_crossed = pub is not None and (ha[i - 1]["c"] > pub or ha[i - 1]["h"] > pub)
        b_ok = is_red                                             # B: red, doesn't touch upper band
        touches = ha[i]["h"] >= ub or ha[i]["o"] >= ub

    if tr.pending_a is not None:
        a_idx = tr.pending_a
        if b_ok and not touches:
            m = arm(tr, bars, a_idx, i)
            tr.pending_a = None
            if m:
                msgs.append(m)
            return msgs
        tr.pending_a = None   # B condition fail -> A invalid; is candle khud A ho sakta hai (neeche check)

    if a_ok and not prev_crossed:
        tr.pending_a = i
    return msgs


def force_close(tr, px, reason="1515"):
    if tr.state == "OPEN" and tr.qty_open > 0:
        q = tr.qty_open
        tr.pnl += tr.rupee(px, q)
        tr.exits.append((reason, px, q))
        tr.qty_open = 0
    tr.state = "CLOSED"


# ------------------------------------------------------------- 4. engine
def run_day(trades, bar_feed, today, on_tick=None, deadline=None):
    """bar_feed(symbol) -> list of completed 1-min candles for today + history.
    Return: "1515" | "cutoff" | "done" -- loop kyun ruka."""
    seen = {t.symbol: 0 for t in trades}
    while True:
        now = datetime.now(IST)
        for tr in trades:
            if tr.state == "CLOSED":
                continue
            bars = bar_feed(tr.symbol)
            tod_idx = [j for j, b in enumerate(bars) if b["t"].date() == today]
            if not tod_idx:
                continue
            ha = heikin_ashi(bars)
            bb = bollinger(ha)
            while seen[tr.symbol] < len(tod_idx):
                gi = tod_idx[seen[tr.symbol]]
                c = bars[gi]
                if c["t"] + timedelta(minutes=1) > now:
                    break               # candle abhi chal raha hai
                seen[tr.symbol] += 1
                for m in step(tr, bars, ha, bb, gi):
                    tg(m)
        if on_tick:
            on_tick()
        if now.hour > 15 or (now.hour == 15 and now.minute >= 15):
            return "1515"
        if all(t.state == "CLOSED" for t in trades):
            return "done"
        if deadline and datetime.now(IST) >= deadline:
            log("runtime deadline", deadline.strftime("%H:%M"), "-> safe exit")
            return "cutoff"
        time.sleep(60)


def summary(trades, tag):
    tot = sum(t.pnl for t in trades)
    lines = [f"\U0001f4ca <b>Paper summary {tag}</b>"]
    for t in trades:
        if t.entry and t.exits:
            lines.append(f"{t.symbol} {t.side} e{t.entry:.2f} -> "
                         + ", ".join(f"{r}@{p:.2f}x{q}" for r, p, q in t.exits)
                         + f" = Rs {t.pnl:.0f}")
        else:
            lines.append(f"{t.symbol} {t.side}: koi entry nahi")
    lines.append(f"<b>Total: Rs {tot:.0f}</b> (paper, charges ke pehle)")
    return "\n".join(lines)


CSV_HEAD = ["date", "side", "symbol", "entry", "sl", "t1", "t2",
            "qty", "exits", "pnl"]


def log_csv(trades, day):
    """Aaj ki rows CSV me likho -- idempotent (same date ki purani rows replace)."""
    os.makedirs(OUT_DIR, exist_ok=True)
    p = os.path.join(OUT_DIR, "paper_trades.csv")
    keep = []
    if os.path.exists(p):
        with open(p, newline="") as f:
            rows = list(csv.reader(f))
        keep = [r for r in rows[1:] if r and r[0] != str(day)]
    fresh = [[day, t.side, t.symbol,
              f"{t.entry:.2f}" if t.entry else "",
              f"{t.sl:.2f}" if t.sl else "",
              f"{t.t1:.2f}" if t.t1 else "",
              f"{t.t2:.2f}" if t.t2 else "", t.qty,
              "; ".join(f"{r}@{p_:.2f}x{q}" for r, p_, q in t.exits),
              round(t.pnl, 2)] for t in trades]
    tmp = p + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEAD)
        w.writerows(keep)
        w.writerows(fresh)
    os.replace(tmp, p)


def install_flush(fn):
    """CSV flush ko atexit + SIGTERM/SIGINT pe baandh do, taaki job cancel ya
    6-ghante cap pe bhi aaj ka data disk pe aa jaaye (step `Save paper log`
    always() hai, wo commit kar deta hai)."""
    done = {"n": 0}

    def flush(*_a):
        try:
            fn()
        except Exception as e:                     # flush kabhi crash na kare
            log("csv flush fail", e)
        done["n"] += 1

    atexit.register(flush)
    for sg in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sg, lambda *_a: (flush(), sys.exit(143)))
        except (ValueError, OSError):
            pass
    return flush


def main():
    replay = os.environ.get("REPLAY_DATE")
    if replay:
        return replay_mode(replay)

    started = datetime.now(IST)
    today = started.date()
    # 09:30 se pehle hi Nifty 50 list le lo (online ya saved copy), taaki
    # direction check time pe ho aur NSE ka blip us minute ko na bigaade.
    log("Nifty 50 list pehle se:", len(index_members("NIFTY 50")), "symbols")
    while True:
        now = datetime.now(IST)
        if (now.hour, now.minute) >= DIRECTION_CHECK_AT:
            break
        time.sleep(20)

    b = direction_and_picks()
    # NSE archive / Dhan quote intermittent fail hone par itne retries 09:30
    # se 09:50 ke window-guard tak aaram se fit ho jaate hain (worst case
    # ~12-13 min), isliye 2 ki jagah 6 extra try -- ek-do min ke blip se
    # pura din ka paper run skip na ho.
    for k in range(6):
        if b:
            break
        log(f"direction check fail, 30s baad retry {k + 1}")
        time.sleep(30)
        b = direction_and_picks()
    if not b:
        why = ("Dhan ka DHAN_CLIENT_ID secret set nahi hai"
               if (DHAN_TOKEN and not DHAN_CLIENT) else
               "Dhan quote / NSE index list nahi mili")
        tg(f"⚠️ Direction data nahi mila ({why}), aaj paper run skip.")
        return
    if b["side"] == "NONE":
        tg(f"⚖️ 9:30 Nifty50: gainers {b['advances']} / losers {b['declines']} "
           f"-> barabar, aaj NO TRADE.")
        return

    picks = b["picks"]
    side = b["side"]
    head = (f"\U0001f514 <b>{today} paper plan</b>\n"
            f"9:30 Nifty50: gainers {b['advances']} / losers {b['declines']} -> <b>{side}</b>\n"
            f"Stocks: " + (", ".join(f"{p['symbol']} {p['pchg']:+.2f}%" for p in picks)
                           or "koi eligible nahi"))
    tg(head)
    if not picks:
        return

    cache = {}

    def feed(sym):
        now = time.time()
        c = cache.get(sym)
        if c and now - c[0] < 50:
            return c[1]
        bars = dhan_intraday(sym)
        cache[sym] = (now, bars)
        return bars

    trades = [Trade(p["symbol"], side) for p in picks]
    flush = install_flush(lambda: log_csv(trades, today))
    deadline = (started + timedelta(minutes=MAX_RUNTIME_MIN)
                if MAX_RUNTIME_MIN > 0 else None)
    why = run_day(trades, feed, today, on_tick=flush, deadline=deadline)
    tag = "cutoff" if why == "cutoff" else "1515"
    for tr in trades:
        if tr.state == "OPEN":
            bars = feed(tr.symbol)
            force_close(tr, bars[-1]["c"] if bars else tr.entry, reason=tag)
            when = ("runtime cutoff" if tag == "cutoff" else "15:15")
            tg(f"⏰ <b>{tr.symbol}</b> {when} force exit | trade PnL Rs {tr.pnl:.0f}")
    if why == "cutoff":
        tg("⚠️ Job ka 6-ghante cap aa gaya, open trades cutoff pe band kar diye. "
           "CSV likhi hui hai.")
    tg(summary(trades, str(today)))
    log_csv(trades, today)


def replay_mode(day_str):
    """Ek purane din pe rules chalaake dekho (code verify karne ke liye)."""
    day = date.fromisoformat(day_str)
    side = os.environ.get("REPLAY_SIDE", "LONG")
    syms = [s.strip() for s in os.environ.get("REPLAY_SYMBOLS", "").split(",") if s.strip()]
    trades = []
    for sym in syms:
        bars = dhan_intraday(sym, days_back=(date.today() - day).days + 2)
        tod_idx = [j for j, b in enumerate(bars) if b["t"].date() == day]
        if not tod_idx:
            log("no bars", sym)
            continue
        ha = heikin_ashi(bars)
        bb = bollinger(ha)
        tr = Trade(sym, side)
        for gi in tod_idx:
            c = bars[gi]
            for m in step(tr, bars, ha, bb, gi):
                log(m.replace("<b>", "").replace("</b>", ""))
            if c["t"].hour == 15 and c["t"].minute >= 10:
                force_close(tr, c["c"])
        if bars:
            force_close(tr, bars[tod_idx[-1]]["c"])
        trades.append(tr)
    print(summary(trades, day_str).replace("<b>", "").replace("</b>", ""))


if __name__ == "__main__":
    main()
