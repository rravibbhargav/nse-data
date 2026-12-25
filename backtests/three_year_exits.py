"""5-year check of the RS + delivery breakout signal with different exits.
Signal (B base): +2% day, vol >= 2.5x prior-20d avg, close > prior 10-day high,
 + stock 63d and 126d return above Nifty 50, + delivery % >= its own prior-20d avg.
Entry next-day open. Costs: Dhan delivery charges + 0.1% slippage each side."""
import sys, json, itertools
import numpy as np, pandas as pd
D, OUT = sys.argv[1], sys.argv[2]
SLIP, POS, GST = 0.001, 100000, 0.18
EXCH, SEBI, STT, STAMP = 0.0000307, 0.000001, 0.001, 0.00015
BUY = STT + STAMP + (EXCH + SEBI) * (1 + GST)
SELL = STT + (EXCH + SEBI) * (1 + GST) + 12.5 * (1 + GST) / POS
def net(b, s):
    return (s * (1 - SLIP) * (1 - SELL)) / (b * (1 + SLIP) * (1 + BUY)) - 1

def rd(p, **kw):
    return pd.read_csv(p, parse_dates=["date"], **kw)
nif = pd.concat([rd(f"{D}/old_nifty50.csv"), rd(f"{D}/nifty50.csv")]).drop_duplicates("date", keep="last")
nif = nif[nif.c > 0].set_index("date").sort_index()
NI = nif.index
import os
old = pd.concat([rd(f) for f in (f"{D}/old_prices.csv.gz", f"{D}/old_prices2.csv.gz") if os.path.exists(f)]).drop_duplicates(["symbol", "date"])
new = pd.concat([rd(f"{D}/n500_prices.csv.gz"), rd(f"{D}/other_eq_prices.csv.gz")])
P = pd.concat([old[old.date < new.date.min()], new])
P = P[(P.c > 0) & (P.o > 0) & P.date.isin(NI)].drop_duplicates(["symbol", "date"], keep="last")
cur = set(pd.read_csv(f"{D}/nifty500_current.csv").symbol)
dv = pd.concat([rd(f"{D}/old_delivery.csv.gz"), rd(f"{D}/delivery.csv.gz")]).drop_duplicates(["date", "symbol"], keep="last")
dv = dv.sort_values(["symbol", "date"])
dv["avg20"] = dv.groupby("symbol").deliv_per.transform(lambda x: x.shift(1).rolling(20, min_periods=15).mean())
dv = dv.set_index(["symbol", "date"])
LAST = NI.max()
W0 = LAST - pd.DateOffset(years=3)
SPLIT = LAST - pd.DateOffset(years=1)
print("window", W0.date(), SPLIT.date(), LAST.date(), "symbols", P.symbol.nunique(),
      "delivery days", dv.index.get_level_values(1).nunique(), flush=True)

# point-in-time proxy universe: top 500 by 120-session avg turnover, every half year
P["turn"] = P.c * P.v
piv = P.pivot_table(index="date", columns="symbol", values="turn").sort_index()
cuts = sorted({pd.Timestamp(f"{y}-{m}") for y in range(2021, 2027) for m in ("06-30", "12-31")})
cuts = [k for k in cuts if W0 - pd.DateOffset(months=7) <= k <= LAST]
uni = {}
for k in cuts:
    w = piv.loc[:k].tail(120)
    ok = w.count() >= 60
    uni[k] = set(w.mean()[ok].sort_values(ascending=False).head(500).index)
def in_proxy(sym, d):
    ks = [k for k in cuts if k <= d]
    return sym in uni[ks[-1] if ks else cuts[0]]
del piv

n_r63, n_r126 = nif.c / nif.c.shift(63) - 1, nif.c / nif.c.shift(126) - 1
GRID_STOP = [1.5, 2.0, 3.0]        # initial stop = entry - k x ATR14
GRID_TRAIL = [2.0, 3.0, 4.0]       # trail = highest close since entry - k x ATR14
MAXH_TRAIL = 40

rows = []
for sym, g in P.groupby("symbol"):
    g = g.sort_values("date").set_index("date")
    if len(g) < 150:
        continue
    o, h, l, c, v = (g[x].values for x in "ohlcv")
    dates = g.index
    prev = np.r_[np.nan, c[:-1]]
    vol20 = pd.Series(v).shift(1).rolling(20).mean().values
    hi10 = pd.Series(h).shift(1).rolling(10).max().values
    tr = np.nanmax(np.c_[h - l, np.abs(h - prev), np.abs(l - prev)], axis=1)
    atr = pd.Series(tr).rolling(14).mean().values
    no, nc = nif.o.reindex(dates).values, nif.c.reindex(dates).values
    dret = c / prev - 1
    for t in range(130, len(g) - 1):
        if dates[t] < W0:
            continue
        if not (v[t] > 0 and vol20[t] > 0 and dret[t] >= 0.02 and v[t] >= 2.5 * vol20[t] and c[t] > hi10[t]):
            continue
        r = dict(symbol=sym, date=dates[t], level=hi10[t], atr=atr[t])
        r["rs63"] = ((c[t] / c[t - 63] - 1) - n_r63.loc[dates[t]]) * 100
        r["rs126"] = ((c[t] / c[t - 126] - 1) - n_r126.loc[dates[t]]) * 100
        try:
            dd = dv.loc[(sym, dates[t])]
            r["deliv_rel"] = dd.deliv_per / dd.avg20 if dd.avg20 > 0 else np.nan
        except KeyError:
            r["deliv_rel"] = np.nan
        e = t + 1
        seg = dret[e:min(t + 41, len(g))]
        r["bad_data"] = bool(np.nanmax(np.abs(seg)) > 0.4) if len(seg) else False
        ent = o[e]
        r["entry_date"], r["entry"] = dates[e], ent
        X = {}
        # E0 old rule: close below level (t+1..t+9) -> next open, else close t+10
        for k in range(1, 11):
            d = t + k
            if d >= len(g): break
            if k == 10: X["E0"] = (d, c[d], "close"); break
            if c[d] < hi10[t]:
                if d + 1 < len(g): X["E0"] = (d + 1, o[d + 1], "open")
                break
        # E1 20-day hold
        if t + 20 < len(g):
            X["E1"] = (t + 20, c[t + 20], "close")
        # E2 20-day hold with fixed ATR stop
        for ks in GRID_STOP:
            st = ent - ks * atr[t]
            for d in range(e, t + 21):
                if d >= len(g): break
                if l[d] <= st:
                    X[f"E2_{ks}"] = (d, min(o[d], st), "close"); break
                if d == t + 20:
                    X[f"E2_{ks}"] = (d, c[d], "close")
        # E3 ATR trailing on closes (exit next open), initial ATR stop intraday, max 40 sessions
        for ks, kt in itertools.product(GRID_STOP, GRID_TRAIL):
            st, hc = ent - ks * atr[t], ent
            for d in range(e, t + 1 + MAXH_TRAIL):
                if d >= len(g): break
                if l[d] <= st:
                    X[f"E3_{ks}_{kt}"] = (d, min(o[d], st), "close"); break
                hc = max(hc, c[d])
                if c[d] < hc - kt * atr[t]:
                    if d + 1 < len(g): X[f"E3_{ks}_{kt}"] = (d + 1, o[d + 1], "open")
                    break
                if d == t + MAXH_TRAIL:
                    X[f"E3_{ks}_{kt}"] = (d, c[d], "close")
        for k, (xi, px, when) in X.items():
            r[f"{k}_xd"] = dates[xi]
            r[f"{k}_net"] = net(ent, px) * 100
            r[f"{k}_nifty"] = ((nc[xi] if when == "close" else no[xi]) / no[e] - 1) * 100
            r[f"{k}_days"] = xi - e + 1
        rows.append(r)
S = pd.DataFrame(rows)
S["in_current"] = S.symbol.isin(cur)
S["in_proxy"] = [in_proxy(s, d) for s, d in zip(S.symbol, S.date)]
S["period"] = np.where(S.date < SPLIT, "1: Dec 2023-Dec 2025 (pehle 2 saal, chunne ke liye)", "2: Dec 2025-Dec 2026 (aakhri 1 saal, jaanch)")
S["rsdel"] = (S.rs63 > 0) & (S.rs126 > 0) & (S.deliv_rel >= 1)
S.to_pickle(f"{OUT}/signals5y.pkl")
print("signals", len(S), "rs+del", S.rsdel.sum(), "deliv found", S.deliv_rel.notna().mean().round(3), flush=True)
