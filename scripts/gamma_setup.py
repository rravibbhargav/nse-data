"""Gamma Flip Setup screener (PAPER ALERTS ONLY, places no orders).

Daily ~15:20 IST. For the weekly watchlist (stocks within ~1.5% of their gamma
flip level, data/gamma_flip/watchlist.json) it saves a snapshot of the near-expiry
option chain + near-month futures OI, then compares with the snapshot from ~3
trading days earlier to spot a setup being built while the price is still flat:

  common  C1 futures OI up >= 5% while price flat (|chg| <= 2%)
          C2 ATM IV up >= 2 points while price flat
          C3 flip level moved closer to price vs last week
  bullish B1 OTM call OI up >= 10% and their premium holding (>= -5%)
          B2 put writing below: OTM put OI up >= 10% and premium falling (<= -5%)
          B3 call unwinding at the biggest call-OI strike above spot (OI -10%)
  bearish R1 OTM put OI up >= 10% and their premium holding (>= -5%)
          R2 call writing above: OTM call OI up >= 10% and premium falling (<= -5%)
          R3 put unwinding at the biggest put-OI strike below spot (OI -10%)

Alert when one side scores >= 3 with at least one of its own B/R signals.
Snapshots: data/gamma_setup/snap_<date>.json, alerts: data/gamma_setup/signals.csv.
Usage: python3 scripts/gamma_setup.py            (live)
       python3 scripts/gamma_setup.py --no-tg    (no Telegram)
"""
import csv, glob, json, os, subprocess, sys, time
import datetime as dt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gamma_flip as gf  # noqa: E402  (dhan(), scrip(), IST)

IST = gf.IST
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
OUT = "data/gamma_setup"
FLAT, FUT_OI, OI_UP, PREM_HOLD, PREM_FALL, UNWIND, IV_UP = 2.0, 5.0, 10.0, -5.0, -5.0, -10.0, 2.0


def log(*a):
    print(f"[{dt.datetime.now(IST):%H:%M:%S}]", *a, flush=True)


def tg(msg):
    log("TG:", msg.replace("\n", " | ")[:500])
    if not (TG_TOKEN and TG_CHAT) or "--no-tg" in sys.argv:
        return
    for _ in (1, 2):
        r = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "-m", "20", "-X", "POST",
                            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                            "--form-string", f"chat_id={TG_CHAT}", "--form-string", "parse_mode=HTML",
                            "--form-string", f"text={msg}"], capture_output=True, text=True, timeout=30)
        if r.stdout.strip() == "200":
            return
        time.sleep(3)


def futures_ids(syms, today):
    """symbol -> security id of the nearest-expiry FUTSTK (scrip master from gf.scrip())."""
    best = {}
    with open("/tmp/dhan_scrip.csv", newline="", encoding="utf-8", errors="ignore") as f:
        for r in csv.DictReader(f):
            if r.get("SEM_EXM_EXCH_ID") != "NSE" or r.get("SEM_INSTRUMENT_NAME") != "FUTSTK":
                continue
            u = r.get("SEM_TRADING_SYMBOL", "").split("-")[0].strip()
            if u not in syms:
                continue
            try:
                e = dt.date.fromisoformat(r.get("SEM_EXPIRY_DATE", "")[:10])
            except ValueError:
                continue
            if e >= today and (u not in best or e < best[u][0]):
                best[u] = (e, r["SEM_SMST_SECURITY_ID"])
    return {u: v[1] for u, v in best.items()}


def futures_quotes(fids):
    out = {}
    if not fids:
        return out
    d = gf.dhan("/marketfeed/quote", {"NSE_FNO": [int(x) for x in fids.values()]}) or {}
    seg = ((d.get("data") or {}).get("NSE_FNO")) or {}
    back = {str(v): k for k, v in fids.items()}
    for sid, q in seg.items():
        if str(sid) in back:
            out[back[str(sid)]] = {"oi": q.get("oi"), "ltp": q.get("last_price"), "volume": q.get("volume")}
    return out


def snapshot(watch, eq, today):
    syms = [w["symbol"] for w in watch]
    first = next((s for s in syms if s in eq), None)
    exps = gf.get_exps(eq[first]) if first else []
    exp = exps[0] if exps else None
    snap = {"date": today.isoformat(), "time": dt.datetime.now(IST).strftime("%H:%M"),
            "expiry": exp.isoformat() if exp else None, "stocks": {}}
    fq = futures_quotes(futures_ids(set(syms), today))
    for s in syms:
        if s not in eq or not exp:
            continue
        data = None
        for attempt in range(3):
            time.sleep(4.5)
            d = gf.dhan("/optionchain", {"UnderlyingScrip": int(eq[s]), "UnderlyingSeg": "NSE_FNO",
                                         "Expiry": exp.isoformat()})
            data = (d or {}).get("data") or {}
            if data.get("oc"):
                break
        if not (data or {}).get("oc"):
            log("no chain", s)
            continue
        strikes = {}
        for k, v in data["oc"].items():
            row = {}
            for side in ("ce", "pe"):
                o = v.get(side) or {}
                row[side] = {"oi": o.get("oi") or 0, "ltp": o.get("last_price") or 0,
                             "iv": o.get("implied_volatility") or 0, "vol": o.get("volume") or 0}
            strikes[str(float(k))] = row
        snap["stocks"][s] = {"spot": data.get("last_price"), "fut": fq.get(s), "strikes": strikes}
        log("snap", s, data.get("last_price"), len(strikes))
    return snap


def pct(a, b):
    return (a - b) / b * 100 if b else None


def analyse(s, now, ref, flip_now, flip_prev):
    spot, spot0 = now["spot"], ref["spot"]
    if not (spot and spot0):
        return None
    chg = pct(spot, spot0)
    flat = abs(chg) <= FLAT
    ks = sorted(float(k) for k in now["strikes"] if k in ref["strikes"])
    if len(ks) < 7:
        return None
    atm_i = min(range(len(ks)), key=lambda i: abs(ks[i] - spot))
    up = ks[atm_i + 1:atm_i + 4]
    dn = ks[max(0, atm_i - 3):atm_i]

    def agg(strikes, side):
        oi_n = sum(now["strikes"][str(k)][side]["oi"] for k in strikes)
        oi_r = sum(ref["strikes"][str(k)][side]["oi"] for k in strikes)
        pr = [pct(now["strikes"][str(k)][side]["ltp"], ref["strikes"][str(k)][side]["ltp"])
              for k in strikes if ref["strikes"][str(k)][side]["ltp"]]
        pr = [x for x in pr if x is not None]
        return pct(oi_n, oi_r), (sum(pr) / len(pr) if pr else None)

    call_oi, call_pr = agg(up, "ce")
    put_oi, put_pr = agg(dn, "pe")
    k_atm = str(ks[atm_i])

    def atm_iv(snp):
        r = snp["strikes"][k_atm]
        v = [x for x in (r["ce"]["iv"], r["pe"]["iv"]) if x]
        return sum(v) / len(v) if v else None

    iv_n, iv_r = atm_iv(now), atm_iv(ref)
    above = [k for k in ks if k > spot0]
    below = [k for k in ks if k < spot0]
    wall_c = max(above, key=lambda k: ref["strikes"][str(k)]["ce"]["oi"]) if above else None
    wall_p = max(below, key=lambda k: ref["strikes"][str(k)]["pe"]["oi"]) if below else None
    wc = pct(now["strikes"][str(wall_c)]["ce"]["oi"], ref["strikes"][str(wall_c)]["ce"]["oi"]) if wall_c else None
    wp = pct(now["strikes"][str(wall_p)]["pe"]["oi"], ref["strikes"][str(wall_p)]["pe"]["oi"]) if wall_p else None
    f_n, f_r = (now.get("fut") or {}).get("oi"), (ref.get("fut") or {}).get("oi")
    fut = pct(f_n, f_r) if (f_n and f_r) else None

    common, bull, bear = [], [], []
    if flat and fut is not None and fut >= FUT_OI:
        common.append(f"Futures OI +{fut:.1f}%, price flat")
    if flat and iv_n and iv_r and iv_n - iv_r >= IV_UP:
        common.append(f"ATM IV {iv_r:.1f} se {iv_n:.1f}")
    if flip_now and flip_prev and abs(spot - flip_now) < abs(spot - flip_prev):
        common.append(f"Flip level price ki taraf khiska ({flip_prev:.1f} se {flip_now:.1f})")
    if flat and call_oi is not None and call_oi >= OI_UP and call_pr is not None and call_pr >= PREM_HOLD:
        bull.append(f"OTM call OI +{call_oi:.0f}%, premium tika ({call_pr:+.0f}%)")
    if put_oi is not None and put_oi >= OI_UP and put_pr is not None and put_pr <= PREM_FALL:
        bull.append(f"Neeche put writing: OI +{put_oi:.0f}%, premium {put_pr:+.0f}%")
    if wc is not None and wc <= UNWIND:
        bull.append(f"{wall_c:g} call deewar khul rahi: OI {wc:+.0f}%")
    if flat and put_oi is not None and put_oi >= OI_UP and put_pr is not None and put_pr >= PREM_HOLD:
        bear.append(f"OTM put OI +{put_oi:.0f}%, premium tika ({put_pr:+.0f}%)")
    if call_oi is not None and call_oi >= OI_UP and call_pr is not None and call_pr <= PREM_FALL:
        bear.append(f"Oopar call writing: OI +{call_oi:.0f}%, premium {call_pr:+.0f}%")
    if wp is not None and wp <= UNWIND:
        bear.append(f"{wall_p:g} put support khul raha: OI {wp:+.0f}%")
    res = {"symbol": s, "spot": spot, "chg_pct": round(chg, 2), "atm": ks[atm_i],
           "ce_ltp": now["strikes"][k_atm]["ce"]["ltp"], "pe_ltp": now["strikes"][k_atm]["pe"]["ltp"],
           "common": common, "bull": bull, "bear": bear,
           "bull_score": len(common) + len(bull), "bear_score": len(common) + len(bear)}
    return res


def prev_flips():
    files = sorted(glob.glob("data/gamma_flip/history/ALL_*.csv"))
    if len(files) < 2:
        return {}
    with open(files[-2]) as f:
        return {r["symbol"]: float(r["flip"]) for r in csv.DictReader(f) if r.get("flip")}


def main():
    now_t = dt.datetime.now(IST)
    today = now_t.date()
    os.makedirs(OUT, exist_ok=True)
    path = f"{OUT}/snap_{today.isoformat()}.json"
    if os.path.exists(path) and "--force" not in sys.argv:
        log("aaj ka snapshot pehle se hai, skip")
        return
    try:
        w = json.load(open("data/gamma_flip/watchlist.json"))
    except Exception:
        log("watchlist.json nahi mili")
        return
    watch = w.get("stocks") or []
    eq, _ = gf.scrip()
    snap = snapshot(watch, eq, today)
    if not snap["stocks"]:
        log("koi data nahi aaya (market band / token?)")
        return
    json.dump(snap, open(path, "w"))
    older = sorted(p for p in glob.glob(f"{OUT}/snap_*.json") if p != path)
    if not older:
        tg("<b>Gamma Flip Setup (paper)</b>\nPehla snapshot save hua. Compare agle trading dinon se shuru hoga.")
        return
    ref_path = older[-3] if len(older) >= 3 else older[0]
    ref = json.load(open(ref_path))
    flips = {x["symbol"]: x for x in watch}
    pf = prev_flips()
    hits, rows = [], []
    for s, cur in snap["stocks"].items():
        if s not in ref["stocks"]:
            continue
        a = analyse(s, cur, ref["stocks"][s], flips.get(s, {}).get("flip"), pf.get(s))
        if not a:
            continue
        side = None
        if a["bull_score"] >= 3 and a["bull"] and a["bull_score"] >= a["bear_score"]:
            side = "CALL"
        elif a["bear_score"] >= 3 and a["bear"]:
            side = "PUT"
        a["side"] = side
        rows.append(a)
        if side:
            hits.append(a)
    with open(f"{OUT}/signals.csv", "a", newline="") as fh:
        wr = csv.writer(fh)
        if fh.tell() == 0:
            wr.writerow(["date", "ref_date", "symbol", "spot", "chg_pct", "flip", "zone", "setup", "bull_score",
                         "bear_score", "signals", "atm", "ce_ltp", "pe_ltp"])
        for a in rows:
            fl = flips.get(a["symbol"], {}).get("flip")
            zone = "Hara (flip ke neeche)" if fl and a["spot"] < fl else "Laal (flip ke oopar)"
            wr.writerow([today, ref["date"], a["symbol"], a["spot"], a["chg_pct"], fl, zone, a["side"] or "",
                         a["bull_score"], a["bear_score"], " | ".join(a["common"] + a["bull"] + a["bear"]),
                         a["atm"], a["ce_ltp"], a["pe_ltp"]])
    if not hits:
        tg(f"<b>Gamma Flip Setup (paper)</b> {today:%d %b}\n{len(rows)} stocks check kiye (compare {ref['date']} se). "
           "Aaj koi setup nahi bana.")
        return
    lines = [f"<b>Gamma Flip Setup (paper)</b> {today:%d %b}, compare {ref['date']} se"]
    for a in hits:
        fl = flips.get(a["symbol"], {}).get("flip")
        zone = "🟩 flip ke neeche" if fl and a["spot"] < fl else "🟥 flip ke oopar"
        sig = a["common"] + (a["bull"] if a["side"] == "CALL" else a["bear"])
        lines.append(f"\n<b>{a['symbol']}</b> {a['side']} setup | spot {a['spot']} ({a['chg_pct']:+.1f}%) | flip {fl} {zone}\n"
                     f"ATM {a['atm']:g}: CE {a['ce_ltp']} / PE {a['pe_ltp']}\n- " + "\n- ".join(sig))
    lines.append("\nSirf paper/education alert hai, advice nahi. Entry se pehle chart se direction confirm karein.")
    tg("\n".join(lines))


if __name__ == "__main__":
    main()
