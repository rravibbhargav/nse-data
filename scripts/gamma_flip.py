"""Gamma exposure (GEX) + gamma flip level for one F&O stock from Dhan option chain.

Usage: python3 scripts/gamma_flip.py SYMBOL [SYMBOL ...]
Writes data/gamma_flip/<SYMBOL>.json and prints a summary.
Convention (standard GEX): dealers long calls / short puts ->
call GEX +, put GEX -. GEX per 1% move = gamma * OI * S^2 * 0.01.
Flip = spot level where total GEX (recomputed with Black-Scholes at each
hypothetical spot, using each strike's IV) crosses zero.
"""
import csv, json, math, os, subprocess, sys, time, base64
import datetime as dt

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
TOK = os.environ.get("DHAN_ACCESS_TOKEN", "").strip()


def _cid(t):
    try:
        p = t.split(".")[1]; p += "=" * (-len(p) % 4)
        return str(json.loads(base64.urlsafe_b64decode(p)).get("dhanClientId", ""))
    except Exception:
        return ""


CID = os.environ.get("DHAN_CLIENT_ID", "") or _cid(TOK)


def dhan(path, body):
    for i in range(4):
        r = subprocess.run(["curl", "-s", "-m", "45", "-X", "POST", "https://api.dhan.co/v2" + path,
                            "-H", "Content-Type: application/json", "-H", "Accept: application/json",
                            "-H", f"access-token: {TOK}", "-H", f"client-id: {CID}",
                            "--data-binary", json.dumps(body)], capture_output=True, text=True, timeout=60)
        try:
            d = json.loads(r.stdout)
        except Exception:
            d = None
        if isinstance(d, dict) and d.get("data"):
            return d
        print("retry", path, str(d)[:200], flush=True)
        time.sleep(8 + 6 * i)
    return None


def scrip():
    p = "/tmp/dhan_scrip.csv"
    if not os.path.exists(p):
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
    return eq, lots


def bs_gamma(s, k, t, iv, r=0.065):
    if s <= 0 or k <= 0 or t <= 0 or iv <= 0:
        return 0.0
    sig = iv / 100.0
    d1 = (math.log(s / k) + (r + sig * sig / 2) * t) / (sig * math.sqrt(t))
    return math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi) / (s * sig * math.sqrt(t))


def get_exps(sid):
    ex = dhan("/optionchain/expirylist", {"UnderlyingScrip": int(sid), "UnderlyingSeg": "NSE_FNO"})
    exps = [dt.date.fromisoformat(x) for x in (ex or {}).get("data", [])]
    today = dt.datetime.now(IST).date()
    return [e for e in sorted(exps) if e >= today][:2]


def run(sym, eq, lots, exps=None):
    sid = eq.get(sym)
    if not sid:
        return {"symbol": sym, "error": "symbol not found"}
    if not exps:
        exps = get_exps(sid)
    legs, spot, per_exp = [], None, []
    for e in exps:
        time.sleep(4.5)
        d = dhan("/optionchain", {"UnderlyingScrip": int(sid), "UnderlyingSeg": "NSE_FNO", "Expiry": e.isoformat()})
        data = (d or {}).get("data") or {}
        spot = spot or data.get("last_price")
        t = max((dt.datetime.combine(e, dt.time(15, 30), IST) - dt.datetime.now(IST)).total_seconds(), 3600) / (365 * 86400)
        n = 0
        for k, v in (data.get("oc") or {}).items():
            k = float(k)
            for side, sign in (("ce", 1), ("pe", -1)):
                o = v.get(side) or {}
                oi = o.get("oi") or 0
                iv = o.get("implied_volatility") or 0
                if oi <= 0:
                    continue
                legs.append(dict(exp=e.isoformat(), k=k, side=side, sign=sign, oi=oi, iv=iv, t=t,
                                 gamma=(o.get("greeks") or {}).get("gamma") or 0, ltp=o.get("last_price")))
                n += 1
        per_exp.append({"expiry": e.isoformat(), "legs": n})
    if not legs or not spot:
        return {"symbol": sym, "error": "no chain data", "expiries": per_exp}

    # fill missing IV with median IV of legs that have one
    ivs = sorted(l["iv"] for l in legs if l["iv"] > 0)
    med = ivs[len(ivs) // 2] if ivs else 25.0
    for l in legs:
        if l["iv"] <= 0:
            l["iv"] = med

    def total_gex(s):
        return sum(l["sign"] * bs_gamma(s, l["k"], l["t"], l["iv"]) * l["oi"] * s * s * 0.01 for l in legs)

    # per-strike GEX at current spot (Dhan's own gamma where present)
    strikes = {}
    for l in legs:
        g = l["gamma"] or bs_gamma(spot, l["k"], l["t"], l["iv"])
        strikes.setdefault(l["k"], {"call_oi": 0, "put_oi": 0, "gex": 0.0})
        strikes[l["k"]]["call_oi" if l["side"] == "ce" else "put_oi"] += l["oi"]
        strikes[l["k"]]["gex"] += l["sign"] * g * l["oi"] * spot * spot * 0.01

    grid, lo, hi = [], spot * 0.85, spot * 1.15
    steps = 300
    for i in range(steps + 1):
        s = lo + (hi - lo) * i / steps
        grid.append((s, total_gex(s)))
    flips = []
    for (s1, g1), (s2, g2) in zip(grid, grid[1:]):
        if g1 == 0 or (g1 < 0) != (g2 < 0):
            flips.append(round(s1 + (s2 - s1) * (-g1) / (g2 - g1) if g2 != g1 else s1, 2))
    now_g = total_gex(spot)
    near = min(flips, key=lambda x: abs(x - spot)) if flips else None
    top = sorted(strikes.items(), key=lambda kv: abs(kv[1]["gex"]), reverse=True)[:8]
    e0 = exps[0].isoformat() if exps else None
    near_legs = [l for l in legs if l["exp"] == e0]
    atm = None
    if near_legs:
        ks = sorted({l["k"] for l in near_legs})
        atm_k = min(ks, key=lambda k: abs(k - spot))
        atm = {"expiry": e0, "strike": atm_k}
        for l in near_legs:
            if l["k"] == atm_k:
                atm[l["side"]] = {"ltp": l["ltp"], "oi": l["oi"], "iv": round(l["iv"], 2)}
    res = {
        "atm": atm,
        "symbol": sym, "asof": dt.datetime.now(IST).strftime("%Y-%m-%d %H:%M IST"),
        "spot": spot, "lot": lots.get(sym), "expiries": per_exp,
        "total_gex_now_cr": round(now_g / 1e7, 3),
        "regime": "POSITIVE gamma" if now_g > 0 else "NEGATIVE gamma",
        "flip_levels": flips, "nearest_flip": near,
        "top_strikes": [{"strike": k, "gex_cr": round(v["gex"] / 1e7, 3), "call_oi": v["call_oi"], "put_oi": v["put_oi"]}
                        for k, v in top],
        "max_call_oi_strike": max(strikes.items(), key=lambda kv: kv[1]["call_oi"])[0],
        "max_put_oi_strike": max(strikes.items(), key=lambda kv: kv[1]["put_oi"])[0],
        "strike_270": strikes.get(270.0),
        "curve": [(round(s, 2), round(g / 1e7, 3)) for s, g in grid[::10]],
    }
    return res


def main():
    syms = [s.upper() for s in sys.argv[1:]] or ["POWERGRID"]
    eq, lots = scrip()
    os.makedirs("data/gamma_flip", exist_ok=True)
    if syms and syms[0] == "ALL":
        uni = sorted(syms[1:]) or sorted(u for u in lots if u in eq)
        exps = get_exps(eq[uni[0]]) if uni else []
        print("universe", len(uni), "expiries", exps, flush=True)
        def row_of(s, r):
            f = r.get("nearest_flip")
            sp = r.get("spot")
            a = r.get("atm") or {}
            return {"symbol": s, "spot": sp, "flip": f,
                    "dist_pct": round((sp - f) / f * 100, 2) if (f and sp) else None,
                    "side": ("ABOVE" if sp > f else "BELOW") if (f and sp) else ("NO FLIP" if sp else "ERROR"),
                    "regime": r.get("regime"), "gex_cr": r.get("total_gex_now_cr"),
                    "top_strike": (r.get("top_strikes") or [{}])[0].get("strike"),
                    "max_call_oi": r.get("max_call_oi_strike"), "max_put_oi": r.get("max_put_oi_strike"),
                    "atm_expiry": a.get("expiry"), "atm_strike": a.get("strike"),
                    "ce_ltp": (a.get("ce") or {}).get("ltp"), "ce_oi": (a.get("ce") or {}).get("oi"),
                    "ce_iv": (a.get("ce") or {}).get("iv"), "pe_ltp": (a.get("pe") or {}).get("ltp"),
                    "pe_oi": (a.get("pe") or {}).get("oi"), "pe_iv": (a.get("pe") or {}).get("iv"),
                    "lot": r.get("lot"), "error": r.get("error")}

        def one(s):
            try:
                return row_of(s, run(s, eq, lots, exps))
            except Exception as e:
                return row_of(s, {"error": type(e).__name__})

        rows = {}
        for i, s in enumerate(uni):
            rows[s] = one(s)
            print(i + 1, len(uni), rows[s], flush=True)
        # retry pass: rate-limit failures or missing near-expiry option data
        for s in [k for k, v in rows.items() if v["side"] == "ERROR" or not v["atm_strike"]]:
            time.sleep(10)
            r2 = one(s)
            if r2["side"] != "ERROR":
                rows[s] = r2
            print("retry", rows[s], flush=True)
        rows = list(rows.values())
        name = "RETRY" if syms[1:] else "ALL"
        keys = list(rows[0].keys()) if rows else []
        day = dt.datetime.now(IST).date().isoformat()
        paths = ["data/gamma_flip/" + name + "_summary.csv"]
        if name == "ALL":
            os.makedirs("data/gamma_flip/history", exist_ok=True)
            paths.append(f"data/gamma_flip/history/ALL_{day}.csv")
        for pth in paths:
            with open(pth, "w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=keys); w.writeheader(); w.writerows(rows)
        if name == "ALL":
            near = float(os.environ.get("GF_NEAR_PCT", "1.5"))
            watch = [r for r in rows if r["dist_pct"] is not None and abs(r["dist_pct"]) <= near]
            watch.sort(key=lambda r: r["dist_pct"])
            with open("data/gamma_flip/watchlist.json", "w") as fh:
                json.dump({"asof": day, "near_pct": near, "stocks": watch}, fh, indent=1)
            print("watchlist", [w["symbol"] for w in watch], flush=True)
        return
    for s in syms:
        r = run(s, eq, lots)
        with open(f"data/gamma_flip/{s}.json", "w") as f:
            json.dump(r, f, indent=1)
        print(json.dumps({k: v for k, v in r.items() if k != "curve"}, indent=1), flush=True)


if __name__ == "__main__":
    main()
