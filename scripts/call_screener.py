#!/usr/bin/env python3
"""SKT Call option momentum screener for NSE F&O stocks (private research, no orders).

A stock is shown only when ALL of these hold at scan time:
  1 Sector   : it belongs to a sector index in the "Leading" quadrant of the weekly
               sector RRG (scripts/sector_rrg.py, Saturday run, vs NIFTY 50).
  2 Breakout : price is above the previous day's high AND the last completed
               5-min candle closed above that high (no one-tick fake breakout).
  3 Volume   : volume so far today >= VOL_MULT x the 20-day average volume up to
               the same time of day.
  4 VWAP     : price is above today's VWAP.
  5 vs Nifty : today's % change minus Nifty 50's % change > 0, the 5-day % change
               minus Nifty's 5-day % change > 0, and the stock/Nifty ratio is above
               its 20-day average.
  6 Call OI  : the ATM or 1-strike OTM Call shows long build-up (OI up AND premium
               up vs yesterday). Put OI rising at ATM (Put writing) adds to the score.
  7 IV       : ATM Call IV Rank over 1 year <= IVR_MAX, and no event priced in
               (near-month IV not more than EVENT_IV_GAP x next-month IV).
  8 Expiry   : at least MIN_DTE days away, else the next month is used.
Then the Call strike with delta closest to 0.5 inside 0.40-0.60 is picked, it must
be liquid (OI >= MIN_OI_LOTS lots, bid-ask spread <= MAX_SPREAD_PCT %), and the
survivors are ranked by a score.

Modes
  live                      : 09:45-14:45 IST, a scan every SCAN_EVERY minutes,
                              new names sent to Telegram (each stock once a day).
  replay DATES [TIMES]      : re-run past days from Dhan history (test). DATES like
                              2026-12-15,2026-12-16 ; TIMES like 10:30,13:00.
Env: DHAN_ACCESS_TOKEN, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
"""
import base64, csv, datetime as dt, json, math, os, subprocess, sys, time
from html import escape

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

# ---------------------------------------------------------------- settings
VOL_MULT = 1.5          # volume vs 20-day average at the same time of day
IVR_MAX = 40.0          # IV Rank must be in the lower 40% of its 1-year range
MIN_IV_DAYS = 60        # IV history samples needed for an IV Rank
EVENT_IV_GAP = 1.10     # near IV > 1.10 x next-month IV -> event priced in, skip
MIN_DTE = 7             # expiry at least 7 days away
DELTA_LO, DELTA_HI = 0.40, 0.60
MAX_SPREAD_PCT = 5.0    # bid-ask spread as % of premium
MIN_OI_LOTS = 200       # open interest of the picked strike, in lots
SCAN_START, SCAN_END, SCAN_EVERY = (9, 45), (14, 45), 15
MAX_SHOW = 6            # names per Telegram message
# option-chain calls go out only in this screener's own slots, see scripts/dhan_slots.py

SIGNALS_CSV = "data/call_screener_signals.csv"
REPLAY_CSV = "data/call_screener_replay.csv"
IV_CSV = "data/stock_iv_daily.csv"
QUAD_JSON = "data/sector_rrg_quadrants.json"
ARCHIVE = "https://nsearchives.nseindia.com/content/indices/"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"
SECTOR_FILES = {
    "Bank": "ind_niftybanklist.csv", "FinServ": "ind_niftyfinancelist.csv",
    "IT": "ind_niftyitlist.csv", "Pharma": "ind_niftypharmalist.csv",
    "Auto": "ind_niftyautolist.csv", "FMCG": "ind_niftyfmcglist.csv",
    "Metal": "ind_niftymetallist.csv", "Realty": "ind_niftyrealtylist.csv",
    "Energy": "ind_niftyenergylist.csv", "Media": "ind_niftymedialist.csv",
    "PSU Bank": "ind_niftypsubanklist.csv", "Pvt Bank": "ind_nifty_privatebanklist.csv",
    "Cons Dur": "ind_niftyconsumerdurableslist.csv", "Oil&Gas": "ind_niftyoilgaslist.csv",
    "Healthcare": "ind_niftyhealthcarelist.csv",
}
NIFTY = dict(sid="13", seg="IDX_I", inst="INDEX")

TOK = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")


def _cid(t):
    try:
        p = t.split(".")[1]; p += "=" * (-len(p) % 4)
        return str(json.loads(base64.urlsafe_b64decode(p)).get("dhanClientId", ""))
    except Exception:
        return ""


CID = os.environ.get("DHAN_CLIENT_ID", "") or _cid(TOK)


def now():
    return dt.datetime.now(IST)


def log(*a):
    print(f"[{now():%H:%M:%S}]", *a, flush=True)


def tg(msg):
    log("TG:", msg.replace("\n", " | ")[:400])
    if not (TG_TOKEN and TG_CHAT):
        return
    for attempt in (1, 2):
        try:
            r = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "-m", "20", "-X", "POST",
                                f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                                "--form-string", f"chat_id={TG_CHAT}",
                                "--form-string", "parse_mode=HTML",
                                "--form-string", "disable_web_page_preview=true",
                                "--form-string", f"text={msg}"], capture_output=True, text=True, timeout=30)
            code = (r.stdout or "").strip()
        except Exception as e:
            code = type(e).__name__
        if code == "200":
            return
        log(f"TG send failed (attempt {attempt}): {code}")
        time.sleep(3)


# ---------------------------------------------------------------- Dhan
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dhan_slots  # noqa: E402


def dhan(path, body, tries=4):
    d = None
    for i in range(tries):
        if path.startswith("/optionchain"):
            dhan_slots.wait("call")
        r = subprocess.run(["curl", "-s", "-m", "45", "-X", "POST", "https://api.dhan.co/v2" + path,
                            "-H", "Content-Type: application/json", "-H", "Accept: application/json",
                            "-H", f"access-token: {TOK}", "-H", f"client-id: {CID}",
                            "--data-binary", json.dumps(body)],
                           capture_output=True, text=True, timeout=60)
        try:
            d = json.loads(r.stdout)
        except Exception:
            d = None
        txt = str(d)[:300]
        if d is not None and not ("DH-904" in txt or "Rate_Limit" in txt or "Too many" in txt
                                  or (isinstance(d, dict) and d.get("status") == "failed")):
            return d
        if "DH-905" in txt:
            break
        time.sleep(2 + i * 3)
    log("dhan fail", path, str(body)[:90], str(d)[:160])
    return None


def bars_from(d):
    if not isinstance(d, dict) or "timestamp" not in d:
        return []
    out = []
    for i, t in enumerate(d["timestamp"]):
        out.append(dict(t=dt.datetime.fromtimestamp(t, IST), o=float(d["open"][i]), h=float(d["high"][i]),
                        l=float(d["low"][i]), c=float(d["close"][i]),
                        v=float((d.get("volume") or [0] * len(d["timestamp"]))[i] or 0)))
    return out


def daily(sid, seg, inst, before):
    """Daily bars strictly before date `before` (about 40 sessions)."""
    d = dhan("/charts/historical", {"securityId": str(sid), "exchangeSegment": seg, "instrument": inst,
                                     "expiryCode": 0, "fromDate": str(before - dt.timedelta(days=70)),
                                     "toDate": str(before)})
    time.sleep(0.25)
    return [b for b in bars_from(d) if b["t"].date() < before]


def intraday(sid, seg, inst, frm, to, interval="5"):
    d = dhan("/charts/intraday", {"securityId": str(sid), "exchangeSegment": seg, "instrument": inst,
                                   "interval": interval, "fromDate": str(frm), "toDate": str(to)})
    time.sleep(0.25)
    return bars_from(d)


_ROLL = {}


def rolling(sid, day, rel, opt, code, fields=("open", "high", "low", "close", "iv", "oi", "volume", "strike", "spot")):
    """Dhan past option data, 1-min, for one day. rel like ATM / ATM+1 / ATM-2."""
    key = (sid, day, rel, opt, code)
    if key in _ROLL:
        return _ROLL[key]
    d = dhan("/charts/rollingoption", {
        "exchangeSegment": "NSE_FNO", "interval": "1", "securityId": str(sid), "instrument": "OPTSTK",
        "expiryFlag": "MONTH", "expiryCode": str(code), "strike": rel, "drvOptionType": opt,
        "requiredData": list(fields), "fromDate": str(day), "toDate": str(day + dt.timedelta(days=1))})
    time.sleep(0.2)
    s = ((d or {}).get("data") or {}).get("ce" if opt == "CALL" else "pe") or {}
    out = []
    for i, t in enumerate(s.get("timestamp") or []):
        x = dt.datetime.fromtimestamp(t, IST)
        if x.date() != day:
            continue
        g = lambda k: (s.get(k) or [None] * (i + 1))[i]
        out.append(dict(t=x, c=g("close"), h=g("high"), l=g("low"), iv=g("iv"), oi=g("oi"), strike=g("strike"),
                            spot=g("spot")))
    _ROLL[key] = out
    return out


# ---------------------------------------------------------------- universe
_SCRIP = None


def scrip():
    """-> (equity security ids, F&O underlyings with lot size)."""
    global _SCRIP
    if _SCRIP:
        return _SCRIP
    p = "/tmp/dhan_scrip.csv"
    if not os.path.exists(p) or os.path.getsize(p) < 1000:
        subprocess.run(["curl", "-s", "-m", "180", "-o", p,
                        "https://images.dhan.co/api-data/api-scrip-master.csv"], timeout=240)
    eq, lots = {}, {}
    with open(p, newline="", encoding="utf-8", errors="ignore") as f:
        for r in csv.DictReader(f):
            if r.get("SEM_EXM_EXCH_ID") != "NSE":
                continue
            if r.get("SEM_SEGMENT") == "E" and r.get("SEM_SERIES") == "EQ":
                eq[r["SEM_TRADING_SYMBOL"].strip()] = r["SEM_SMST_SECURITY_ID"]
            elif r.get("SEM_INSTRUMENT_NAME") == "OPTSTK":
                u = r.get("SEM_TRADING_SYMBOL", "").split("-")[0].strip()
                try:
                    lots[u] = int(float(r.get("SEM_LOT_UNITS") or 0))
                except Exception:
                    pass
    _SCRIP = (eq, {u: l for u, l in lots.items() if u in eq})
    return _SCRIP


def archive_csv(fn):
    p = f"/tmp/nse_{fn}"
    for i in range(6):
        if os.path.exists(p) and os.path.getsize(p) > 200:
            break
        subprocess.run(["curl", "-s", "-m", "30", "-o", p, "-A", UA, "-H", "Referer: https://www.nseindia.com/",
                        ARCHIVE + fn], capture_output=True, timeout=45)
        time.sleep(1 + i)
    out = []
    try:
        with open(p, newline="", encoding="utf-8", errors="ignore") as f:
            for r in csv.DictReader(f):
                s = (r.get("Symbol") or r.get("SYMBOL") or "").strip().upper()
                if s:
                    out.append(s)
    except Exception as e:
        log("sector list fail", fn, e)
    return out


def leading_sectors(asof):
    """Leading sectors that apply to the week of `asof` (from last Friday's weekly RRG)."""
    last_fri = asof - dt.timedelta(days=(asof.weekday() - 4) % 7 or 7)
    try:
        j = json.load(open(QUAD_JSON))
        wk = dt.date.fromisoformat(j["week"])
        if last_fri - dt.timedelta(days=4) <= wk <= last_fri:
            return sorted(k for k, q in j["quadrants"].items() if q == "Leading"), wk
    except Exception:
        pass
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import sector_rrg as R
    series = R.weekly_closes(asof - dt.timedelta(days=1))
    res = R.compute(series)
    lead = sorted(k for k, (x, y) in res.items() if R.quadrant(x[-1], y[-1]) == "Leading")
    return lead, series[-1][0]


def universe(asof):
    lead, wk = leading_sectors(asof)
    eq, lots = scrip()
    uni = {}
    for sec in lead:
        for s in archive_csv(SECTOR_FILES[sec]):
            if s in lots:
                uni.setdefault(s, []).append(sec)
    return lead, wk, uni


# ---------------------------------------------------------------- IV history
_IV = None


def iv_rank(sym, iv_now, before):
    global _IV
    if _IV is None:
        _IV = {}
        if os.path.exists(IV_CSV):
            with open(IV_CSV, newline="") as f:
                for r in csv.DictReader(f):
                    try:
                        _IV.setdefault(r["symbol"], []).append((dt.date.fromisoformat(r["date"]), float(r["iv"])))
                    except Exception:
                        pass
    lo = before - dt.timedelta(days=365)
    vals = [v for d, v in _IV.get(sym, []) if lo <= d < before and v > 0]
    if len(vals) < MIN_IV_DAYS or iv_now is None:
        return None, len(vals)
    mn, mx = min(vals), max(vals)
    if mx - mn < 1e-6:
        return None, len(vals)
    return max(0.0, min(100.0, (iv_now - mn) / (mx - mn) * 100)), len(vals)


def hv20(closes):
    r = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - 20, len(closes)) if i > 0]
    if len(r) < 10:
        return None
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(252) * 100


# ---------------------------------------------------------------- stock filters
def prep_stock(sym, sid, day, n_hist):
    """Daily history + 20-day intraday volume profile, computed once per day."""
    hist = daily(sid, "NSE_EQ", "EQUITY", day)
    if len(hist) < 21:
        return None
    bars = intraday(sid, "NSE_EQ", "EQUITY", day - dt.timedelta(days=40), day + dt.timedelta(days=1))
    past = {}
    today = []
    for b in bars:
        if b["t"].date() < day:
            past.setdefault(b["t"].date(), []).append(b)
        elif b["t"].date() == day:
            today.append(b)
    days = sorted(past)[-20:]
    prof = {}          # minutes after 09:15 at bar END -> avg cumulative volume
    for d in days:
        cum = 0
        for b in sorted(past[d], key=lambda x: x["t"]):
            cum += b["v"]
            m = (b["t"].hour * 60 + b["t"].minute) - 555 + 5
            prof.setdefault(m, []).append(cum)
    prof = {m: sum(v) / len(v) for m, v in prof.items() if len(v) >= max(5, len(days) // 2)}
    closes = [b["c"] for b in hist]
    nh = {b["t"].date(): b["c"] for b in n_hist}
    ratios = [b["c"] / nh[b["t"].date()] for b in hist[-20:] if b["t"].date() in nh]
    return dict(sym=sym, sid=sid, pdh=hist[-1]["h"], pclose=hist[-1]["c"], c5=closes[-5],
                ratio_sma=sum(ratios) / len(ratios) if ratios else None,
                hv=hv20(closes), prof=prof, today=today, ndays=len(days))


def state_at(st, today_bars, t_end):
    """Price facts from today's 5-min bars that are complete at time t_end."""
    done = [b for b in today_bars if b["t"] + dt.timedelta(minutes=5) <= t_end]
    if not done:
        return None
    pv = sum((b["h"] + b["l"] + b["c"]) / 3 * b["v"] for b in done)
    vol = sum(b["v"] for b in done)
    last = done[-1]
    m = (last["t"].hour * 60 + last["t"].minute) - 555 + 5
    avg = st["prof"].get(m)
    return dict(ltp=last["c"], last_close=last["c"], vwap=pv / vol if vol else None, vol=vol,
                volr=(vol / avg) if avg else None, bar_t=last["t"])


def stock_checks(st, px, nifty):
    """px: ltp, last_close, vwap, volr. nifty: ltp, pclose, c5. -> (ok, info, reason)."""
    ltp = px["ltp"]
    chg = (ltp / st["pclose"] - 1) * 100
    nchg = (nifty["ltp"] / nifty["pclose"] - 1) * 100
    r5 = (ltp / st["c5"] - 1) * 100 - (nifty["ltp"] / nifty["c5"] - 1) * 100
    ratio_ok = st["ratio_sma"] is not None and ltp / nifty["ltp"] > st["ratio_sma"]
    info = dict(ltp=round(ltp, 2), chg=round(chg, 2), nchg=round(nchg, 2), rs_today=round(chg - nchg, 2),
                rs5=round(r5, 2), pdh=st["pdh"], vwap=round(px["vwap"], 2) if px.get("vwap") else None,
                volr=round(px["volr"], 2) if px.get("volr") else None)
    if ltp <= st["pdh"]:
        return False, info, "below prev high"
    if px.get("last_close") is not None and px["last_close"] <= st["pdh"]:
        return False, info, "5-min close not above prev high"
    if not px.get("vwap") or ltp <= px["vwap"]:
        return False, info, "below VWAP"
    if chg - nchg <= 0:
        return False, info, "weaker than Nifty today"
    if r5 <= 0:
        return False, info, "weaker than Nifty 5-day"
    if not ratio_ok:
        return False, info, "ratio below 20-day avg"
    if px.get("volr") is None or px["volr"] < VOL_MULT:
        return False, info, "volume low"
    return True, info, ""


# ---------------------------------------------------------------- option filters (live)
_exp_cache = {}


def expiries(sid):
    # expiry dates don't change during the day: ask Dhan once per stock per run,
    # which halves this screener's option-chain calls
    if sid in _exp_cache:
        return _exp_cache[sid]
    d = dhan("/optionchain/expirylist", {"UnderlyingScrip": int(sid), "UnderlyingSeg": "NSE_FNO"})
    out = [dt.date.fromisoformat(x) for x in ((d or {}).get("data") or [])]
    if out:
        _exp_cache[sid] = out
    return out


def chain(sid, exp):
    d = dhan("/optionchain", {"UnderlyingScrip": int(sid), "UnderlyingSeg": "NSE_FNO", "Expiry": exp.isoformat()})
    data = (d or {}).get("data") or {}
    oc = {float(k): v for k, v in (data.get("oc") or {}).items()}
    return data.get("last_price"), oc


def pct(a, b):
    return (a / b - 1) * 100 if a and b else None


def option_checks_live(sym, sid, lot, day):
    exps = [e for e in expiries(sid) if e >= day]
    use = [e for e in exps if (e - day).days >= MIN_DTE]
    if not use:
        return False, {}, "no expiry 7+ days away"
    exp = use[0]
    spot, oc = chain(sid, exp)
    if not oc or not spot:
        return False, {}, "option chain empty"
    ks = sorted(oc)
    atm = min(ks, key=lambda k: abs(k - spot))
    otm1 = next((k for k in ks if k > atm), None)
    info = dict(expiry=exp.isoformat(), dte=(exp - day).days)
    build = None
    for k in (atm, otm1):
        ce = (oc.get(k) or {}).get("ce") or {}
        oi, poi = ce.get("oi") or 0, ce.get("previous_oi") or 0
        lp, pc = ce.get("last_price") or 0, ce.get("previous_close_price") or 0
        if oi > poi > 0 and lp > pc > 0:
            build = dict(k=k, oi_chg=round(pct(oi, poi), 1), prem_chg=round(pct(lp, pc), 1))
            break
    pe = (oc.get(atm) or {}).get("pe") or {}
    info["pe_writing"] = bool((pe.get("oi") or 0) > (pe.get("previous_oi") or 0) > 0)
    info["pe_oi_chg"] = round(pct(pe.get("oi"), pe.get("previous_oi")) or 0, 1)
    if not build:
        return False, info, "no Call long build-up"
    info.update(build_strike=build["k"], ce_oi_chg=build["oi_chg"], ce_prem_chg=build["prem_chg"])
    iv_now = ((oc.get(atm) or {}).get("ce") or {}).get("implied_volatility")
    info["iv"] = round(iv_now, 1) if iv_now else None
    # event check: IV of the chosen expiry vs the expiry after it (a result or other
    # event before expiry lifts the nearer IV above the later one)
    nxt = [e for e in exps if e > exp]
    if nxt and iv_now:
        _, oc2 = chain(sid, nxt[0])
        if oc2:
            k2 = min(oc2, key=lambda k: abs(k - spot))
            iv2 = ((oc2.get(k2) or {}).get("ce") or {}).get("implied_volatility")
            if iv2:
                info["iv_term"] = round(iv_now / iv2, 2)
    # delta 0.4-0.6 strike
    cands = []
    for k in ks:
        ce = (oc[k] or {}).get("ce") or {}
        dl = ((ce.get("greeks") or {}).get("delta"))
        if dl is not None and DELTA_LO <= dl <= DELTA_HI:
            cands.append((abs(dl - 0.5), k, dl))
    k_pick, delta = (min(cands)[1], min(cands)[2]) if cands else (atm, None)
    ce = (oc[k_pick] or {}).get("ce") or {}
    bid, ask = ce.get("top_bid_price") or 0, ce.get("top_ask_price") or 0
    spread = (ask - bid) / ((ask + bid) / 2) * 100 if bid > 0 and ask > 0 else None
    info.update(strike=k_pick, delta=round(delta, 2) if delta is not None else None,
                prem=ce.get("last_price"), oi_lots=int((ce.get("oi") or 0) / lot) if lot else None,
                spread=round(spread, 2) if spread is not None else None)
    return True, info, ""


# ---------------------------------------------------------------- option filters (replay)
def last_tuesday(y, m):
    d = dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)
    return d - dt.timedelta(days=(d.weekday() - 1) % 7)


def month_expiries(day):
    out = []
    y, m = day.year, day.month
    while len(out) < 3:
        e = last_tuesday(y, m)
        if e >= day:
            out.append(e)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def bs_delta(s, k, t_years, iv_pct, r=0.065):
    try:
        v = iv_pct / 100
        d1 = (math.log(s / k) + (r + v * v / 2) * t_years) / (v * math.sqrt(t_years))
        return 0.5 * (1 + math.erf(d1 / math.sqrt(2)))
    except Exception:
        return None


def at_or_before(rows, t):
    rows = [r for r in rows if r["t"] <= t and r.get("c")]
    return rows[-1] if rows else None


def option_checks_replay(sym, sid, lot, day, prev_day, t):
    exps = month_expiries(day)
    code = 1 if (exps[0] - day).days >= MIN_DTE else 2
    exp = exps[code - 1]
    info = dict(expiry=exp.isoformat(), dte=(exp - day).days)
    rels = ["ATM-2", "ATM-1", "ATM", "ATM+1", "ATM+2", "ATM+3"]
    ce_today = {r: rolling(sid, day, r, "CALL", code) for r in rels}
    atm_row = at_or_before(ce_today["ATM"], t)
    if not atm_row:
        return False, info, "no option data", None
    atm, spot = atm_row["strike"], atm_row["spot"]
    # same strikes on the previous trading day (last minute)
    ce_prev = {r: rolling(sid, prev_day, r, "CALL", code) for r in rels}
    pe_today = rolling(sid, day, "ATM", "PUT", code)
    pe_prev = {r: rolling(sid, prev_day, r, "PUT", code) for r in ("ATM-1", "ATM", "ATM+1")}

    def prev_last(table, k):
        for rows in table.values():
            rr = [x for x in rows if x["strike"] == k and x.get("c")]
            if rr:
                return rr[-1]
        return None

    def now_row(table, k):
        for rows in table.values():
            rr = [x for x in rows if x["strike"] == k and x["t"] <= t and x.get("c")]
            if rr:
                return rr[-1]
        return None

    ks = sorted({x["strike"] for rows in ce_today.values() for x in rows if x.get("strike")})
    otm1 = next((k for k in ks if k > atm), None)
    build = None
    for k in (atm, otm1):
        a, b = now_row(ce_today, k), prev_last(ce_prev, k)
        if a and b and (a.get("oi") or 0) > (b.get("oi") or 0) > 0 and a["c"] > b["c"] > 0:
            build = dict(k=k, oi_chg=round(pct(a["oi"], b["oi"]), 1), prem_chg=round(pct(a["c"], b["c"]), 1))
            break
    pa = at_or_before(pe_today, t)
    pb = prev_last(pe_prev, pa["strike"]) if pa else None
    info["pe_writing"] = bool(pa and pb and (pa.get("oi") or 0) > (pb.get("oi") or 0) > 0)
    info["pe_oi_chg"] = round(pct(pa.get("oi"), pb.get("oi")) or 0, 1) if pa and pb else 0
    info["iv"] = round(atm_row["iv"], 1) if atm_row.get("iv") else None
    if not build:
        return False, info, "no Call long build-up", None
    info.update(build_strike=build["k"], ce_oi_chg=build["oi_chg"], ce_prem_chg=build["prem_chg"])
    a2 = at_or_before(rolling(sid, day, "ATM", "CALL", code + 1), t)
    if a2 and a2.get("iv") and atm_row.get("iv"):
        info["iv_term"] = round(atm_row["iv"] / a2["iv"], 2)
    # delta pick from Black-Scholes on the ATM IV
    tt = max((exp - day).days, 1) / 365
    cands = []
    for k in ks:
        dl = bs_delta(spot, k, tt, info["iv"]) if info["iv"] else None
        if dl is not None and DELTA_LO <= dl <= DELTA_HI:
            cands.append((abs(dl - 0.5), k, dl))
    k_pick, delta = (min(cands)[1], min(cands)[2]) if cands else (atm, None)
    row = now_row(ce_today, k_pick)
    info.update(strike=k_pick, delta=round(delta, 2) if delta else None, prem=row["c"] if row else None,
                oi_lots=int((row.get("oi") or 0) / lot) if row and lot else None, spread=None)
    # outcome for the test: same strike premium at 15:20
    late = [x for rows in ce_today.values() for x in rows if x["strike"] == k_pick and x.get("c")
            and x["t"] <= t.replace(hour=15, minute=20)]
    late.sort(key=lambda x: x["t"])
    day_hi = max((x["c"] for x in late if x["t"] > t), default=None)
    outcome = dict(prem_1520=late[-1]["c"] if late else None, prem_high_after=day_hi, lot=lot)
    outcome.update(simulate(row["c"] if row else None, [x for x in late if x["t"] > t]))
    return True, info, "", outcome


TGT_PCT = float(os.environ.get("TGT_PCT", "25"))     # test exit: premium +25%
SL_PCT = float(os.environ.get("SL_PCT", "20"))       # test exit: premium -20%


def simulate(entry, bars):
    """Exit at +TGT_PCT% / -SL_PCT% on the Call premium (1-min high/low), else at the 15:20 close.
    If one bar touches both, the stop is taken first (conservative)."""
    if not entry or not bars:
        return dict(exit=None, exit_why="no data", exit_time=None, ret=None)
    seen, path = set(), []
    for x in sorted(bars, key=lambda x: x["t"]):
        if x["t"] not in seen:
            seen.add(x["t"]); path.append(x)
    tp, sl = entry * (1 + TGT_PCT / 100), entry * (1 - SL_PCT / 100)
    for x in path:
        lo, hi = x.get("l") or x["c"], x.get("h") or x["c"]
        if lo <= sl:
            return dict(exit=round(sl, 2), exit_why="stop", exit_time=f"{x['t']:%H:%M}", ret=-SL_PCT)
        if hi >= tp:
            return dict(exit=round(tp, 2), exit_why="target", exit_time=f"{x['t']:%H:%M}", ret=TGT_PCT)
    last = path[-1]
    return dict(exit=last["c"], exit_why="15:20", exit_time=f"{last['t']:%H:%M}",
                ret=round((last["c"] / entry - 1) * 100, 2))


# ---------------------------------------------------------------- final filters + score
def final_checks(sym, info, st):
    ivr, n = iv_rank(sym, info.get("iv"), info["_day"])
    info["ivr"] = round(ivr) if ivr is not None else None
    info["iv_days"] = n
    if ivr is None:
        hv = st.get("hv")
        info["hv20"] = round(hv, 1) if hv else None
        if not (info.get("iv") and hv and info["iv"] <= 1.3 * hv):
            return False, "IV not cheap (no 1-year history, IV > 1.3 x HV20)"
    elif ivr > IVR_MAX:
        return False, f"IV Rank {ivr:.0f} high"
    if info.get("iv_term") and info["iv_term"] > EVENT_IV_GAP:
        return False, "event priced in (near IV > next IV)"
    if info.get("oi_lots") is not None and info["oi_lots"] < MIN_OI_LOTS:
        return False, "Call OI low"
    if info.get("spread") is not None and info["spread"] > MAX_SPREAD_PCT:
        return False, "bid-ask spread wide"
    return True, ""


def score(x):
    s = 2 * min(max(x["rs_today"], 0), 3) + min(x.get("volr") or 0, 4)
    s += min(max(x.get("ce_oi_chg") or 0, 0) / 10, 3) + min(max(x.get("ce_prem_chg") or 0, 0) / 20, 2)
    s += (100 - (x["ivr"] if x.get("ivr") is not None else 60)) / 25
    s += 1 if x.get("pe_writing") else 0
    s -= min(x.get("spread") or 0, 5) / 2
    return round(s, 2)


def fmt(rank, x):
    def n(v, d=1):
        return "-" if v is None else f"{v:,.{d}f}"
    exp = dt.date.fromisoformat(x["expiry"]).strftime("%d %b")
    iv = f"IV {n(x.get('iv'))}" + (f" (IVR {x['ivr']})" if x.get("ivr") is not None else " (IVR n/a)")
    line1 = (f"{rank}. <b>{escape(x['sym'])}</b> ({escape(', '.join(x['sectors']))}) "
             f"₹{n(x['ltp'], 2)} {x['chg']:+.2f}% (Nifty {x['nchg']:+.2f}%)")
    line2 = (f"   CE {n(x['strike'], 0)} ({exp}) ₹{n(x.get('prem'), 2)} | Δ {n(x.get('delta'), 2)} | {iv}")
    line3 = (f"   Call OI {x['ce_oi_chg']:+.0f}%, premium {x['ce_prem_chg']:+.0f}% | "
             f"Put OI {x.get('pe_oi_chg', 0):+.0f}% | Vol {n(x.get('volr'))}x | "
             f"5d vs Nifty {x['rs5']:+.1f}%" + (f" | spread {x['spread']:.1f}%" if x.get("spread") is not None else ""))
    return "\n".join([line1, line2, line3])


FOOT = "<i>Private research screener. Not a buy/sell recommendation.</i>"
CSV_COLS = ["date", "time", "sym", "sectors", "ltp", "chg", "nchg", "rs_today", "rs5", "pdh", "vwap", "volr",
            "expiry", "dte", "strike", "delta", "prem", "iv", "ivr", "iv_days", "iv_term", "ce_oi_chg",
            "ce_prem_chg", "pe_oi_chg", "pe_writing", "oi_lots", "spread", "score",
            "prem_1520", "prem_high_after", "stock_1520"]


def append_csv(path, rows):
    new = not os.path.exists(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLS, extrasaction="ignore")
        if new:
            w.writeheader()
        for r in rows:
            w.writerow({k: (", ".join(v) if isinstance(v, list) else v) for k, v in r.items()})


# ---------------------------------------------------------------- scan core
def evaluate(uni, prep, nifty_px, day, t, live, prev_day=None, today_bars=None):
    """Run every filter. Returns (passed list, funnel counts)."""
    eq, lots = scrip()
    funnel = {"universe": len(uni), "price/RS/VWAP/volume": 0, "Call build-up": 0, "IV + liquidity": 0}
    if not nifty_px:
        return [], funnel
    stage = []
    for sym, secs in uni.items():
        st = prep.get(sym)
        if not st:
            continue
        bars = today_bars.get(sym) if today_bars is not None else None
        if bars is None:
            continue
        px = state_at(st, bars, t)
        if not px:
            continue
        ok, info, why = stock_checks(st, px, nifty_px)
        if ok:
            info.update(sym=sym, sectors=secs)
            stage.append((sym, st, info))
    funnel["price/RS/VWAP/volume"] = len(stage)
    out = []
    for sym, st, info in stage:
        sid = eq[sym]
        if live:
            ok, oinfo, why = option_checks_live(sym, sid, lots.get(sym), day)
            outcome = None
        else:
            ok, oinfo, why, outcome = option_checks_replay(sym, sid, lots.get(sym), day, prev_day, t)
        info.update(oinfo)
        if not ok:
            log(sym, "out:", why)
            continue
        funnel["Call build-up"] += 1
        info["_day"] = day
        ok, why = final_checks(sym, info, st)
        if not ok:
            log(sym, "out:", why)
            continue
        funnel["IV + liquidity"] += 1
        info["score"] = score(info)
        if outcome:
            info.update(outcome)
        out.append(info)
    out.sort(key=lambda x: -x["score"])
    return out, funnel


def nifty_state(n_hist, bars, t):
    done = [b for b in bars if b["t"] + dt.timedelta(minutes=5) <= t]
    if not done or len(n_hist) < 6:
        return None
    return dict(ltp=done[-1]["c"], pclose=n_hist[-1]["c"], c5=n_hist[-5]["c"])


def prepare(day, uni):
    eq, _ = scrip()
    n_hist = daily(NIFTY["sid"], NIFTY["seg"], NIFTY["inst"], day)
    prep = {}
    for sym in uni:
        st = prep_stock(sym, eq[sym], day, n_hist)
        if st:
            prep[sym] = st
    log("prepared", len(prep), "of", len(uni))
    return n_hist, prep


# ---------------------------------------------------------------- live
def at(day, hm):
    return dt.datetime(day.year, day.month, day.day, hm[0], hm[1], tzinfo=IST)


def live():
    day = now().date()
    if day.weekday() >= 5:
        log("weekend"); return
    if now() > at(day, SCAN_END):
        log("too late for today"); return
    lead, wk, uni = universe(day)
    log("leading", lead, "week", wk, "universe", len(uni))
    if not uni:
        tg(f"<b>Call momentum screener</b> | {day:%d %b}\nIs hafte koi sector Leading quadrant mein nahi hai "
           f"(RRG week {wk:%d %b}), isliye aaj koi stock scan nahi hoga.\n{FOOT}")
        return
    n_hist, prep = prepare(day, uni)
    eq, _ = scrip()
    sent, total, scans = set(), [], 0
    t = at(day, SCAN_START)
    while now() > t + dt.timedelta(minutes=SCAN_EVERY):
        t += dt.timedelta(minutes=SCAN_EVERY)
    started = False
    while t <= at(day, SCAN_END):
        while now() < t + dt.timedelta(seconds=20):
            time.sleep(10)
        scans += 1
        nb = intraday(NIFTY["sid"], NIFTY["seg"], NIFTY["inst"], day, day + dt.timedelta(days=1))
        nifty_px = nifty_state(n_hist, [b for b in nb if b["t"].date() == day], now())
        if not nifty_px:
            if t >= at(day, (10, 15)):
                log("no Nifty bars today - holiday?")
                tg(f"<b>Call momentum screener</b> | {day:%d %b}\nAaj market data nahi mila "
                   f"(chhutti ya data feed band), scan band.")
                return
            t += dt.timedelta(minutes=SCAN_EVERY)
            continue
        if not started:
            started = True
            tg(f"<b>Call momentum screener</b> | {day:%d %b}\nLeading sectors (RRG week {wk:%d %b}): "
               f"{escape(', '.join(lead))}\nF&amp;O stocks in scan: {len(prep)}. Har {SCAN_EVERY} min scan, "
               f"{SCAN_START[0]}:{SCAN_START[1]:02d} se {SCAN_END[0]}:{SCAN_END[1]:02d} tak. "
               f"Sirf naye naam bheje jayenge.\n{FOOT}")
        # today's bars for the stocks that are above prev-day high in the latest quote
        bars = {}
        ids = [int(eq[s]) for s in prep]
        q = dhan("/marketfeed/quote", {"NSE_EQ": ids}) or {}
        qd = ((q.get("data") or {}).get("NSE_EQ") or {})
        back = {str(eq[s]): s for s in prep}
        for sid_, v in qd.items():
            s = back.get(str(sid_))
            if s and (v.get("last_price") or 0) > prep[s]["pdh"]:
                bars[s] = [b for b in intraday(eq[s], "NSE_EQ", "EQUITY", day, day + dt.timedelta(days=1))
                           if b["t"].date() == day]
        if not qd:          # quote failed: fall back to bars for everyone
            for s in prep:
                bars[s] = [b for b in intraday(eq[s], "NSE_EQ", "EQUITY", day, day + dt.timedelta(days=1))
                           if b["t"].date() == day]
        res, funnel = evaluate(uni, prep, nifty_px, day, now(), True, today_bars=bars)
        log("scan", f"{t:%H:%M}", funnel, [x["sym"] for x in res])
        new = [x for x in res if x["sym"] not in sent]
        for x in new:
            x.update(date=day.isoformat(), time=f"{now():%H:%M}")
        if new:
            append_csv(SIGNALS_CSV, new)
            body = "\n\n".join(fmt(i + 1, x) for i, x in enumerate(new[:MAX_SHOW]))
            tg(f"<b>📈 Call momentum screener</b> | {day:%d %b} {now():%H:%M}\n"
               f"Nifty {nifty_px['ltp']:,.1f} ({(nifty_px['ltp'] / nifty_px['pclose'] - 1) * 100:+.2f}%) | "
               f"Leading: {escape(', '.join(lead))}\n\n{body}\n\n{FOOT}")
            sent.update(x["sym"] for x in new)
            total += new
        t += dt.timedelta(minutes=SCAN_EVERY)
    names = ", ".join(x["sym"] for x in total) or "koi nahi"
    tg(f"<b>Call momentum screener</b> | {day:%d %b} band\n{scans} scan hue. Aaj ke naam: {escape(names)}\n{FOOT}")


# ---------------------------------------------------------------- replay (test)
def replay(dates, times):
    eq, _ = scrip()
    rows = []
    for day in dates:
        lead, wk, uni = universe(day)
        log("== replay", day, "leading", lead, "week", wk, "universe", len(uni))
        if not uni:
            continue
        n_hist, prep = prepare(day, uni)
        prev_day = n_hist[-1]["t"].date() if n_hist else None
        nb = [b for b in intraday(NIFTY["sid"], NIFTY["seg"], NIFTY["inst"], day, day + dt.timedelta(days=1))
              if b["t"].date() == day]
        if not nb:
            log("no Nifty bars (holiday?)", day)
            continue
        bars = {s: st["today"] for s, st in prep.items()}
        for hm in times:
            t = at(day, hm)
            nifty_px = nifty_state(n_hist, nb, t)
            res, funnel = evaluate(uni, prep, nifty_px, day, t, False, prev_day=prev_day, today_bars=bars)
            log("replay", day, f"{hm[0]}:{hm[1]:02d}", funnel, [(x["sym"], x["score"]) for x in res])
            for x in res:
                b1520 = [b for b in bars[x["sym"]] if b["t"] <= at(day, (15, 15))]
                x.update(date=day.isoformat(), time=f"{hm[0]}:{hm[1]:02d}",
                         stock_1520=b1520[-1]["c"] if b1520 else None)
            rows.append(dict(day=day.isoformat(), time=f"{hm[0]}:{hm[1]:02d}", lead=lead, funnel=funnel,
                             picks=[{k: v for k, v in x.items() if k != "_day"} for x in res]))
            append_csv(REPLAY_CSV, res)
    json.dump(rows, open("data/call_screener_replay.json", "w"), indent=1, default=str)
    lines = []
    for r in rows:
        f = r["funnel"]
        p = ", ".join(f"{x['sym']} CE{x['strike']:.0f} {x.get('prem')}→{x.get('prem_1520')}" for x in r["picks"]) or "-"
        lines.append(f"{r['day']} {r['time']} | uni {f['universe']} → price {f['price/RS/VWAP/volume']} "
                     f"→ OI {f['Call build-up']} → final {f['IV + liquidity']} | {p}")
    print("\n".join(["REPLAY SUMMARY"] + lines), flush=True)


def daterange(spec):
    out = []
    for part in spec.split(","):
        part = part.strip()
        if ".." in part:
            a, b = (dt.date.fromisoformat(x) for x in part.split(".."))
            while a <= b:
                if a.weekday() < 5:
                    out.append(a)
                a += dt.timedelta(days=1)
        elif part:
            out.append(dt.date.fromisoformat(part))
    return out


def backtest(dates, step=15):
    """Live-like test: scans every `step` min 09:45-14:45, each stock taken once a day at its first
    signal, exit by simulate(). Put writing is recorded, not required, so both variants come from one run."""
    eq, _ = scrip()
    tag = f"{dates[0]:%m%d}_{dates[-1]:%m%d}"
    out_path = f"data/call_screener_bt_{tag}.json"
    trades, days = [], []
    for day in dates:
        try:
            lead, wk, uni = universe(day)
            if not uni:
                days.append(dict(day=day.isoformat(), lead=lead, trades=0)); continue
            n_hist, prep = prepare(day, uni)
            prev_day = n_hist[-1]["t"].date() if n_hist else None
            nb = [b for b in intraday(NIFTY["sid"], NIFTY["seg"], NIFTY["inst"], day, day + dt.timedelta(days=1))
                  if b["t"].date() == day]
            if not nb:
                log("no Nifty bars (holiday?)", day); continue
            bars = {s: st["today"] for s, st in prep.items()}
            taken, t = set(), at(day, SCAN_START)
            while t <= at(day, SCAN_END):
                nifty_px = nifty_state(n_hist, nb, t)
                try:
                    res, funnel = evaluate(uni, prep, nifty_px, day, t, False, prev_day=prev_day, today_bars=bars)
                except Exception as e:
                    log("bt scan failed", day, f"{t:%H:%M}", repr(e)[:200])
                    res = []
                for x in res:
                    if x["sym"] in taken:
                        continue
                    taken.add(x["sym"])
                    x.update(date=day.isoformat(), time=f"{t:%H:%M}", lead=lead)
                    trades.append({k: v for k, v in x.items() if k != "_day"})
                t += dt.timedelta(minutes=step)
            days.append(dict(day=day.isoformat(), lead=lead, trades=len(taken)))
            log("bt", day, "lead", lead, "trades", sorted(taken))
        except Exception as e:
            log("bt day failed", day, repr(e)[:200])
            days.append(dict(day=day.isoformat(), error=repr(e)[:200]))
        json.dump(dict(days=days, trades=trades, tgt=TGT_PCT, sl=SL_PCT), open(out_path, "w"), indent=1, default=str)
    def summ(ts, name):
        r = [x["ret"] for x in ts if x.get("ret") is not None]
        if not r:
            return f"{name}: 0 trades"
        w = sum(1 for v in r if v > 0)
        return (f"{name}: {len(r)} trades, win {w} ({w / len(r) * 100:.0f}%), avg {sum(r) / len(r):+.1f}%, "
                f"total {sum(r):+.0f}%, worst {min(r):+.1f}%")
    print("BACKTEST SUMMARY", out_path, flush=True)
    print(summ(trades, "all"), flush=True)
    print(summ([x for x in trades if x.get("pe_writing")], "with Put writing"), flush=True)
    print(summ([x for x in trades if not x.get("pe_writing")], "without Put writing"), flush=True)



def paths():
    """For every trade in data/call_screener_bt_*.json, save the picked Call strike's 1-min path
    (after entry, to 15:20) to data/call_screener_paths.json, so exits can be tested offline."""
    import glob
    eq, _ = scrip()
    seen, trades = set(), []
    for f in sorted(glob.glob("data/call_screener_bt_*.json")):
        for x in json.load(open(f)).get("trades", []):
            k = (x["date"], x["sym"])
            if k not in seen:
                seen.add(k); trades.append(x)
    rels = ["ATM-2", "ATM-1", "ATM", "ATM+1", "ATM+2", "ATM+3", "ATM+4", "ATM-3"]
    out = []
    for i, x in enumerate(trades):
        day = dt.date.fromisoformat(x["date"])
        hh, mm = map(int, x["time"].split(":"))
        t = dt.datetime(day.year, day.month, day.day, hh, mm, tzinfo=IST)
        exps = month_expiries(day)
        code = next((j + 1 for j, e in enumerate(exps) if e.isoformat() == x["expiry"]), None)
        path = []
        if code and x["sym"] in eq:
            for r in rels:
                try:
                    rows = rolling(eq[x["sym"]], day, r, "CALL", code)
                except Exception as e:
                    log(x["sym"], r, "err", e); rows = []
                path += [b for b in rows if b["strike"] == x["strike"] and b.get("c")
                         and t < b["t"] <= t.replace(hour=15, minute=20)]
        dedup = {}
        for b in path:
            dedup.setdefault(b["t"], b)
        pts = [[f"{b['t']:%H:%M}", b.get("h") or b["c"], b.get("l") or b["c"], b["c"]]
               for _, b in sorted(dedup.items())]
        out.append(dict(date=x["date"], time=x["time"], sym=x["sym"], strike=x["strike"],
                        expiry=x["expiry"], lot=x.get("lot"), entry=x["prem"], pe_writing=x.get("pe_writing"),
                        sectors=x.get("sectors"), path=pts))
        print(i + 1, len(trades), x["date"], x["sym"], x["strike"], "bars", len(pts), flush=True)
    json.dump(out, open("data/call_screener_paths.json", "w"))
    print("PATHS DONE", len(out), "empty", sum(1 for o in out if not o["path"]))


def main():
    if not TOK:
        sys.exit("DHAN_ACCESS_TOKEN missing")
    mode = sys.argv[1] if len(sys.argv) > 1 else "live"
    if mode == "paths":
        return paths()
    if mode == "replay":
        dates = [dt.date.fromisoformat(x.strip()) for x in sys.argv[2].split(",") if x.strip()]
        times = [tuple(int(p) for p in x.strip().split(":")) for x in
                 (sys.argv[3] if len(sys.argv) > 3 else "10:30,13:00").split(",") if x.strip()]
        replay(dates, times)
    elif mode == "backtest":
        backtest(daterange(sys.argv[2]), int(sys.argv[3]) if len(sys.argv) > 3 else 15)
    else:
        live()


if __name__ == "__main__":
    main()
