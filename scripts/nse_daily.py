#!/usr/bin/env python3
"""
NSE daily data job (standard library only, no extra installs).

Runs on GitHub every weekday evening. Downloads NSE data, does ALL the maths,
and writes ONE small file: data/latest.json
Claude only reads that file and writes the analysis text.

What it computes:
  - market breadth (from bhavcopy)
  - 52-week highs / lows, bulk and block deals, sector index moves
  - price band changes (compared with data/sec_list_snapshot.csv)
  - LC-to-UC screen (stocks that hit lower circuit in the last 7 trading days
    and are at / near upper circuit today)

MODE env var: "schedule" / "workflow_dispatch" = strict (today only, waits for NSE),
              "push" = test run (uses the latest trading day available).
"""
import csv, io, json, os, subprocess, time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_UP

IST = timezone(timedelta(hours=5, minutes=30))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
MODE = os.environ.get("MODE", "schedule")
STRICT = MODE != "push"
OUT_DIR = "data"
ARCHIVE = "https://nsearchives.nseindia.com"


def log(*a):
    print(*a, flush=True)


LAST_HTTP = {"code": ""}


def curl_get(url, referer="https://www.nseindia.com/", retries=5, delay=4):
    for _ in range(retries):
        try:
            r = subprocess.run(
                ["curl", "-s", "-m", "25", "-w", "\n__S__%{http_code}", "-A", UA,
                 "-H", "Referer: " + referer, "-H", "Accept: */*", url],
                capture_output=True, text=True, timeout=40)
            out = r.stdout
            if "\n__S__" in out:
                body, st = out.rsplit("\n__S__", 1)
                LAST_HTTP["code"] = st.strip() + (" html" if body.lstrip().startswith("<") else "")
                if st.strip() == "200" and body.strip() and not body.lstrip().startswith("<"):
                    return body
        except Exception:
            pass
        time.sleep(delay)
    return None


def parse_csv(text):
    return [{(k or "").strip(): (v.strip() if isinstance(v, str) else v) for k, v in r.items()}
            for r in csv.DictReader(io.StringIO(text))]


def get_bhav(d, retries=4):
    t = curl_get(f"{ARCHIVE}/products/content/sec_bhavdata_full_{d.strftime('%d%m%Y')}.csv",
                 retries=retries)
    if not t:
        return None
    rows = parse_csv(t)
    if not rows:
        return None
    # NSE sometimes serves an older file on holidays: DATE1 must match
    if rows[0].get("DATE1", "").lower() != d.strftime("%d-%b-%Y").lower():
        return None
    return rows


def get_bands(d):
    t = curl_get(f"{ARCHIVE}/content/equities/sec_list_{d.strftime('%d%m%Y')}.csv", retries=4)
    if not t:
        return None
    out = {}
    for r in parse_csv(t):
        sym, ser = r.get("Symbol", ""), r.get("Series", "")
        if sym:
            out[(sym, ser)] = r.get("Band", "")
    return out


def prev_weekday(d):
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


# NSE trading holidays (weekdays) jo pakke pata hain. Is list me na ho aur
# bhavcopy na mile to job ab "holiday" NAHI likhta -- "fetch_failed" likhta
# hai, aur agla retry run (workflow ke extra crons) data dobara laata hai.
# 24-12-2026 ki galti: NSE archive ne GitHub runner ko raat bhar data nahi
# diya, aur job ne asli trading day ko trading_day=false (chhutti) likh diya.
NSE_HOLIDAYS = {
    "2026-12-25",   # Christmas
    "2027-01-26",   # Republic Day
}


def target_date():
    now = datetime.now(IST)
    d = now.date()
    if STRICT and now.hour < 12:
        # GitHub ka scheduled run kabhi kai ghante late shuru hota hai (24-12
        # ka 18:15 wala run 00:45 IST pe chala). Subah 12 baje se pehle ka
        # STRICT run pichhli shaam ka hi run hai -- us din ko report karo.
        d = d - timedelta(days=1)
    return d


def already_done(d):
    """Isi din ka sahi data pehle hi likha ja chuka hai? (retry runs ke liye)"""
    try:
        j = json.load(open(os.path.join(OUT_DIR, "latest.json")))
    except Exception:
        return False
    return (j.get("date_iso") == d.strftime("%Y-%m-%d") and j.get("mode") != "push"
            and (j.get("trading_day") is True and (j.get("week52") or {}).get("ok") is True
                 or j.get("trading_day") is False and j.get("holiday_reason") == "listed"))


def find_today():
    """Returns (date, rows, status). status: ok / weekend / holiday /
    holiday_inferred / fetch_failed."""
    now = datetime.now(IST)
    d = target_date()
    if STRICT:
        if d.weekday() >= 5:
            return d, None, "weekend"
        if d.strftime("%Y-%m-%d") in NSE_HOLIDAYS:
            return d, None, "holiday"
        deadline = time.time() + 25 * 60
        while True:
            rows = get_bhav(d, retries=2)
            if rows:
                return d, rows, "ok"
            if time.time() > deadline:
                break
            log("bhavcopy not available yet (http %s), waiting 60s ..." % LAST_HTTP["code"])
            time.sleep(60)
        # Archive tak pahunch hai bhi ya nahi? Pichhle trading day ki file
        # aa jaye to archive chal raha hai. Raat 23:00 ke baad bhi aaj ki file
        # na ho to woh asli chhutti hai (bhavcopy shaam ko hi aa jaati hai).
        prev = get_bhav(prev_weekday(d), retries=2)
        late = datetime.now(IST).date() > d or datetime.now(IST).hour >= 23
        if prev and late:
            return d, None, "holiday_inferred"
        log("bhavcopy fetch failed for", d, "(archive reachable: %s, last http %s)"
            % (bool(prev), LAST_HTTP["code"]))
        return d, None, "fetch_failed"
    for _ in range(10):
        if d.weekday() < 5:
            rows = get_bhav(d, retries=2)
            if rows:
                return d, rows, "ok"
        d -= timedelta(days=1)
    return d, None, "fetch_failed"


NIFTY50_SNAPSHOT = os.path.join(OUT_DIR, "nifty50_list.csv")


def refresh_nifty50_snapshot():
    """Intraday breadth paper engine ke liye Nifty 50 list ki saved copy taaza
    rakho (agar subah NSE list na de to engine is copy se chalta hai)."""
    for url in (f"{ARCHIVE}/content/indices/ind_nifty50list.csv",
                "https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv"):
        t = curl_get(url, retries=2)
        if not t:
            continue
        try:
            syms = [(r.get("Symbol") or "").strip() for r in parse_csv(t)]
        except Exception:
            syms = []
        if len([x for x in syms if x]) < 45:
            continue
        old = open(NIFTY50_SNAPSHOT).read() if os.path.exists(NIFTY50_SNAPSHOT) else ""
        if t.strip() != old.strip():
            open(NIFTY50_SNAPSHOT, "w").write(t if t.endswith("\n") else t + "\n")
            log("nifty50 snapshot updated")
        return True
    log("nifty50 snapshot refresh failed (old copy kept)")
    return False


# ---------- helpers for numbers ----------
def D(x):
    return Decimal(str(x).replace(",", "").strip())


def tick_for(p):
    if p < 250: return Decimal("0.01")
    if p < 1000: return Decimal("0.05")
    if p < 5000: return Decimal("0.10")
    if p < 10000: return Decimal("0.50")
    if p < 20000: return Decimal("1.00")
    return Decimal("5.00")


def uc_price(prev, band):
    raw = prev * (1 + band / 100)
    t = tick_for(raw)
    uc = (raw / t).to_integral_value(rounding=ROUND_DOWN) * t
    if uc <= prev:
        uc = prev + t
    return uc, t


def lc_price(prev, band):
    raw = prev * (1 - band / 100)
    t = tick_for(raw)
    lc = (raw / t).to_integral_value(rounding=ROUND_UP) * t
    if lc >= prev:
        lc = prev - t
    return lc, t


def band_value(s):
    try:
        b = D(s)
        return b if b > 0 else None
    except Exception:
        return None


# ---------- breadth ----------
def compute_breadth(eq_rows):
    changes, turnover = [], 0.0
    for r in eq_rows:
        try:
            prev, close = float(r["PREV_CLOSE"]), float(r["CLOSE_PRICE"])
            if prev != 0:
                changes.append((close - prev) / prev * 100.0)
        except Exception:
            pass
        try:
            turnover += float(r.get("TURNOVER_LACS", 0) or 0)
        except Exception:
            pass
    total = len(eq_rows)
    adv = sum(1 for c in changes if c > 0)
    dec = sum(1 for c in changes if c < 0)
    unch = sum(1 for c in changes if c == 0)
    avg = sum(changes) / len(changes) if changes else 0.0
    return {
        "total": total, "adv": adv, "dec": dec, "unch": unch,
        "avg_move": round(avg, 2),
        "pct_red": round(dec / total * 100.0, 1) if total else 0.0,
        "ad_ratio": round(adv / dec, 2) if dec else None,
        "turnover_lakh_cr": round(turnover / 1e7, 2),
    }


# ---------- 52-week highs / lows (NSE archive files) ----------
# NOTE (28-11-2026): this used to read the live-analysis APIs
#   /api/live-analysis-data-52weekhighstock  and  ...-52weeklowstock
# Those stopped returning usable data from 13-11-2026 onwards: curl_get kept
# coming back empty, so highs_count/lows_count were silently logged as 0/0
# every single day and the morning analysis had nothing to report. The archive
# files below are published reliably, so they are now the source of truth.
def fetch_52wk(d, rows, prev_date=None):
    """New 52-week highs / lows made ON day d, from NSE archive files.

    CM_52_wk_High_low_<DDMMYYYY>.csv published *for* day d carries the 52-week
    high/low levels valid through the PREVIOUS trading day (its own
    "Effective for" line names d, and no row inside it is dated d). So a stock
    whose HIGH on d reaches that level has made a new 52-week high on d, and a
    stock whose LOW on d reaches the low level has made a new 52-week low.

    The same file's 52_Week_High_Date / 52_Week_Low_DT columns also give the
    previous trading day's counts on exactly this method, returned as
    "prev_day" so a day-on-day comparison is possible even with no prior log.

    Levels are corporate-action adjusted while bhavcopy prices are not, so a
    stock that went ex-bonus/split inside the last year can be off by one; that
    is a handful of names a year, not a systematic bias.
    """
    out = {"ok": False, "source": "archive", "highs_count": 0, "lows_count": 0,
           "top_highs": [], "top_lows": [], "effective_for": None, "prev_day": None}
    t = curl_get(f"{ARCHIVE}/content/CM_52_wk_High_low_{d.strftime('%d%m%Y')}.csv", retries=4)
    if not t:
        log("52wk: level file not available for", d)
        return out

    def num(x):
        try:
            v = Decimal(str(x).replace(",", "").strip())
            return float(v) if v > 0 else None
        except Exception:
            return None

    levels, hi_dates, lo_dates = {}, {}, {}
    for r in csv.reader(io.StringIO(t)):
        if len(r) < 6:
            if len(r) == 1 and r[0].strip().lower().startswith("effective for"):
                out["effective_for"] = r[0].split("for", 1)[1].strip()
            continue
        sym, ser = r[0].strip(), r[1].strip()
        if not sym or sym.upper() == "SYMBOL":
            continue
        hi, lo = num(r[2]), num(r[4])
        if hi is None and lo is None:
            continue
        levels[(sym, ser)] = (hi, lo)
        hi_dates[(sym, ser)], lo_dates[(sym, ser)] = r[3].strip().upper(), r[5].strip().upper()

    if not levels:
        log("52wk: level file parsed to 0 rows for", d)
        return out

    highs, lows = [], []
    for r in rows:
        key = (r.get("SYMBOL", ""), r.get("SERIES", ""))
        if key not in levels:
            continue
        hi, lo = levels[key]
        try:
            high, low = float(D(r["HIGH_PRICE"])), float(D(r["LOW_PRICE"]))
            prev, close = float(D(r["PREV_CLOSE"])), float(D(r["CLOSE_PRICE"]))
        except Exception:
            continue
        pch = round((close - prev) / prev * 100.0, 2) if prev else 0.0
        item = {"symbol": key[0], "pChange": pch}
        if hi is not None and high >= hi:
            highs.append(item)
        if lo is not None and low <= lo:
            lows.append(item)

    def top(lst, sign):
        return sorted(lst, key=lambda x: -sign * x["pChange"])[:5]

    out.update({"ok": True, "highs_count": len(highs), "lows_count": len(lows),
                "top_highs": top(highs, 1), "top_lows": top(lows, -1)})

    if prev_date is not None:
        pd_key = prev_date.strftime("%d-%b-%Y").upper()
        out["prev_day"] = {
            "date_iso": prev_date.strftime("%Y-%m-%d"),
            "highs_count": sum(1 for v in hi_dates.values() if v == pd_key),
            "lows_count": sum(1 for v in lo_dates.values() if v == pd_key),
        }
    return out


# ---------- bulk / block deals (NSE archive files) ----------
# NOTE (28-11-2026): this used to read
#   /api/historicalOR/bulk-block-short-deals
# which began returning nothing (ok:false, count:0) from 13-11-2026, so the
# analysis reported "deal data not available" every day. The rolling archive
# CSVs below carry the same disclosures and are published reliably.
#
# Most rows on any given day are prop/arbitrage crosses: the SAME client both
# buys and sells the same stock that day, which is noise, not a position. Those
# rows are flagged cross=True and kept out of "items", so the morning analysis
# only ever sees genuinely one-sided disclosures.
def fetch_deals(d, kind):
    fname = "bulk.csv" if kind == "bulk" else "block.csv"
    t = curl_get(f"{ARCHIVE}/content/equities/{fname}", retries=4)
    if not t:
        return {"ok": False, "source": "archive", "count": 0, "cross_count": 0, "items": []}
    want = d.strftime("%d-%b-%Y").upper()
    rows = []
    for r in parse_csv(t):
        if (r.get("Date", "") or "").upper() != want:
            continue
        try:
            qty = float(D(r.get("Quantity Traded", 0)))
            px = float(D(r.get("Trade Price / Wght. Avg. Price", 0)))
        except Exception:
            continue
        rows.append({"symbol": r.get("Symbol", ""), "value_cr": round(qty * px / 1e7, 2),
                     "client": (r.get("Client Name") or "")[:60],
                     "side": (r.get("Buy/Sell") or "").upper(),
                     "qty": int(qty), "price": px})

    # a client that is on BOTH sides of the same stock that day is an intraday
    # cross, not a position being taken
    sides = {}
    for r in rows:
        sides.setdefault((r["symbol"], r["client"]), set()).add(r["side"])
    for r in rows:
        r["cross"] = len(sides[(r["symbol"], r["client"])]) > 1

    one_sided = [r for r in rows if not r["cross"]]
    one_sided.sort(key=lambda r: -r["value_cr"])
    return {"ok": True, "source": "archive", "count": len(rows),
            "cross_count": sum(1 for r in rows if r["cross"]),
            "items": one_sided[:12]}


def fetch_indices():
    t = curl_get("https://www.nseindia.com/api/allIndices",
                 "https://www.nseindia.com/market-data/live-market-indices")
    try:
        data = json.loads(t).get("data", []) if t else []
    except Exception:
        return {}
    out = {}
    for r in data:
        name = (r.get("index") or r.get("indexName") or "").strip()
        try:
            out[name] = {"pChange": round(float(r.get("percentChange")), 2),
                         "last": float(r.get("last"))}
        except Exception:
            continue
    return out


def price_band_changes(update_snapshot):
    t = curl_get(f"{ARCHIVE}/content/equities/sec_list.csv")
    if not t:
        return {"ok": False, "count": 0, "first_run": False, "changed": []}
    snap = os.path.join(OUT_DIR, "sec_list_snapshot.csv")
    today = {r.get("Symbol", ""): r.get("Band", "") for r in parse_csv(t) if r.get("Symbol")}
    first_run = not os.path.exists(snap)
    changed = []
    if not first_run:
        with open(snap) as f:
            prev = {r.get("Symbol", ""): r.get("Band", "") for r in parse_csv(f.read())}
        changed = [{"symbol": s, "old": prev[s], "new": b}
                   for s, b in today.items() if s in prev and prev[s] != b]
    if update_snapshot:
        with open(snap, "w") as f:
            f.write(t)
    return {"ok": True, "count": len(today) if first_run else len(changed),
            "first_run": first_run, "changed": changed}


# ---------- LC-to-UC screen ----------
def lc_uc_screen(days):
    """days[0] = today, days[1..] = earlier trading days (newest first)."""
    bands = {}
    for i in range(1, len(days)):
        bands[i] = get_bands(days[i][0])
        time.sleep(1)

    def bands_for(i):
        for j in range(i + 1, len(days)):
            if bands.get(j):
                return bands[j]
        return {}

    eq = []
    for _, rows in days:
        eq.append({r["SYMBOL"]: r for r in rows if r.get("SERIES") == "EQ"})

    window_idx = list(range(1, min(8, len(days))))      # 7 trading days before today
    if not window_idx:
        return {"window": "", "matches": []}
    w_old, w_new = days[window_idx[-1]][0], days[window_idx[0]][0]
    window = f"{w_old.strftime('%d %b')}–{w_new.strftime('%d %b')}"
    today_date = days[0][0]
    band_today = bands_for(0)
    matches = []

    for sym, r in eq[0].items():
        try:
            close, high = D(r["CLOSE_PRICE"]), D(r["HIGH_PRICE"])
            qty = int(float(r["TTL_TRD_QNTY"]))
            prev = D(r["PREV_CLOSE"])
        except Exception:
            continue
        if close < 100 or qty < 100000:
            continue
        band = band_value(band_today.get((sym, "EQ"), ""))
        if band is None:
            continue
        uc, t = uc_price(prev, band)
        if high > uc + 2 * t:
            continue
        lc_days = []
        for k in reversed(window_idx):                    # oldest -> newest
            rk = eq[k].get(sym)
            bk = band_value(bands_for(k).get((sym, "EQ"), "")) if rk else None
            if not rk or bk is None:
                continue
            try:
                pk, low, clk = D(rk["PREV_CLOSE"]), D(rk["LOW_PRICE"]), D(rk["CLOSE_PRICE"])
            except Exception:
                continue
            lc, tk = lc_price(pk, bk)
            if low <= lc and not (low < lc - 2 * tk):
                label = days[k][0].strftime("%d %b") + (" (lock)" if clk == lc else "")
                lc_days.append(label)
        if not lc_days:
            continue
        near = (uc - close) / uc <= Decimal("0.02")
        if not (high >= uc or near):
            continue
        cat = "a" if close == uc else ("b" if high >= uc else "c")

        def num(key):
            try: return float(D(r[key]))
            except Exception: return None

        dp = num("DELIV_PER")
        matches.append({
            "date": today_date.strftime("%Y-%m-%d"), "cat": cat, "symbol": sym,
            "band": float(band), "prev_close": float(prev), "open": num("OPEN_PRICE"),
            "high": float(high), "low": num("LOW_PRICE"), "close": float(close),
            "uc": float(uc), "dist_pct": round(float((uc - close) / uc * 100), 2),
            "deliv_pct": dp, "qty": qty, "turnover_lacs": num("TURNOVER_LACS"),
            "lc_days": ", ".join(lc_days), "lc_count": len(lc_days), "window": window,
        })
    matches.sort(key=lambda m: (m["cat"], m["dist_pct"]))
    return {"window": window, "matches": matches}


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    now = datetime.now(IST)
    refresh_nifty50_snapshot()
    if STRICT and target_date() == now.date() and (now.hour, now.minute) < (17, 30):
        # Bahut late chala retry run (12:00-17:30 IST): aaj ki bhavcopy abhi
        # aati hi nahi, aur kal ka sahi data overwrite nahi karna.
        log("too early for today's bhavcopy - leaving latest.json as it is")
        return
    if STRICT and already_done(target_date()):
        log("latest.json already has good data for", target_date(), "- nothing to do")
        return
    d, rows, status = find_today()
    out_path = os.path.join(OUT_DIR, "latest.json")
    if not rows:
        res = {"date_iso": d.strftime("%Y-%m-%d"), "date_disp": d.strftime("%d-%m-%Y"),
               "generated_at": now.isoformat(), "mode": MODE, "status": status}
        if status in ("weekend", "holiday", "holiday_inferred"):
            res["trading_day"] = False
            res["holiday_reason"] = {"holiday": "listed", "weekend": "weekend"}.get(
                status, "inferred: archive reachable, no bhavcopy by 23:00 IST")
            log("No trading data for", d, "-", status)
        else:
            try:
                old = json.load(open(out_path))
            except Exception:
                old = {}
            if old.get("date_iso") == res["date_iso"] and old.get("trading_day") is True:
                log("FETCH FAILED for", d, "- keeping the earlier good file for this date")
                return
            # Data nahi aaya -- yeh chhutti NAHI hai. trading_day=null rakho
            # taaki report job ise holiday na samjhe; agla retry run bharega.
            res["trading_day"] = None
            res["fetch_failed"] = True
            res["note"] = ("NSE archive se bhavcopy nahi mili (block/delay). "
                           "Yeh holiday nahi hai; workflow ka agla retry run data bharega.")
            log("FETCH FAILED for", d, "- written as fetch_failed (not a holiday)")
        json.dump(res, open(out_path, "w"), indent=1)
        return
    log("Trading day:", d)

    # earlier trading days (need today + 8 earlier)
    days = [(d, rows)]
    cur, tries = d, 0
    while len(days) < 9 and tries < 25:
        cur = prev_weekday(cur)
        tries += 1
        r = get_bhav(cur, retries=3)
        if r:
            days.append((cur, r))
        time.sleep(1)
    log("Loaded", len(days), "trading days")

    eq_today = [r for r in rows if r.get("SERIES") == "EQ"]
    date_disp = d.strftime("%d-%m-%Y")
    prev_date = days[1][0] if len(days) > 1 else None
    res = {
        "date_iso": d.strftime("%Y-%m-%d"), "date_disp": date_disp,
        "trading_day": True, "status": "ok", "generated_at": now.isoformat(), "mode": MODE,
        "breadth": compute_breadth(eq_today),
        "week52": fetch_52wk(d, rows, prev_date),
        "bulk_deals": fetch_deals(d, "bulk"),
        "block_deals": fetch_deals(d, "block"),
        "price_band": price_band_changes(update_snapshot=STRICT),
        "sector_moves": fetch_indices(),
        "lcuc": lc_uc_screen(days),
    }
    json.dump(res, open(out_path, "w"), indent=1)
    log("Done. breadth:", res["breadth"]["total"], "EQ stocks;",
        "LC-UC matches:", len(res["lcuc"]["matches"]),
        "; 52wk highs/lows:", res["week52"]["highs_count"], res["week52"]["lows_count"],
        "(ok=%s)" % res["week52"]["ok"],
        "; bulk:", res["bulk_deals"]["count"], "rows /",
        len(res["bulk_deals"]["items"]), "one-sided",
        "; block:", res["block_deals"]["count"], "rows /",
        len(res["block_deals"]["items"]), "one-sided")


if __name__ == "__main__":
    main()
