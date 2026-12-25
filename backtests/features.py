"""Add filter features + pullback-entry trade to every signal (current list and proxy)."""
import sys
D, OUT = sys.argv[1], sys.argv[2]
sys.argv = [sys.argv[0], D, OUT]
sys.path.insert(0, "/home/claude/bt")
import numpy as np, pandas as pd
import swing_signal_bt as B

K_PULL = 3
sig = pd.read_csv(f"{OUT}/survivorship_signals.csv", parse_dates=["date"])
prices = pd.concat([B.load(f"{D}/n500_prices.csv.gz"), B.load(f"{D}/other_eq_prices.csv.gz")])
nifty = B.nifty
nc = nifty.c
n_sma50 = nc.rolling(50).mean()
n_r63, n_r126 = nc / nc.shift(63) - 1, nc / nc.shift(126) - 1
feat = []
need = set(sig.symbol)
for sym, g in prices[prices.symbol.isin(need)].groupby("symbol"):
    g = g.sort_values("date").drop_duplicates("date").set_index("date")
    g = g[g.index.isin(nifty.index)]
    o, h, l, c = g.o.values, g.h.values, g.l.values, g.c.values
    dates = g.index
    pos = {d: i for i, d in enumerate(dates)}
    prev = np.r_[np.nan, c[:-1]]
    tr = np.nanmax(np.c_[h - l, np.abs(h - prev), np.abs(l - prev)], axis=1)
    atr14 = pd.Series(tr).rolling(14).mean().values
    atr_avg50 = pd.Series(atr14).rolling(50).mean().values
    no = nifty.o.reindex(dates).values; ncl = nc.reindex(dates).values
    for _, s in sig[sig.symbol == sym].iterrows():
        t = pos.get(s.date)
        if t is None or t < 16:
            continue
        lvl = s.level
        f = dict(symbol=sym, date=s.date)
        lo15, hi15 = l[t - 15:t].min(), h[t - 15:t].max()
        f["base15_pct"] = (hi15 - lo15) / lo15 * 100
        f["atr_ratio"] = atr14[t - 1] / atr_avg50[t - 1] if atr_avg50[t - 1] > 0 else np.nan
        rng = h[t] - l[t]
        f["close_pos"] = (c[t] - l[t]) / rng if rng > 0 else np.nan
        f["rs63"] = ((c[t] / c[t - 63] - 1) - n_r63.loc[dates[t]]) * 100 if t >= 63 else np.nan
        f["rs126"] = ((c[t] / c[t - 126] - 1) - n_r126.loc[dates[t]]) * 100 if t >= 126 else np.nan
        f["nifty_above_50dma"] = bool(nc.loc[dates[t]] > n_sma50.loc[dates[t]])
        # pullback entry: first of next K sessions whose low touches the breakout level
        e = None
        for k in range(1, K_PULL + 1):
            d = t + k
            if d >= len(g):
                break
            if l[d] <= lvl:
                e = d; px = o[d] if o[d] <= lvl else lvl
                break
        f["pb_filled"] = e is not None
        if e is not None:
            f["pb_entry_date"], f["pb_entry"] = dates[e].date(), px
            for N in (5, 10, 20):
                if t + N < len(g):
                    f[f"pb_gross_{N}d"] = (c[t + N] / px - 1) * 100
                    f[f"pb_net_{N}d"] = B.net(px, c[t + N]) * 100
                    f[f"pb_nifty_{N}d"] = (ncl[t + N] / ncl[e - 1] - 1) * 100   # from prior close (entry is intraday)
            xi = None
            for k in range(0, 10):
                d = e + k
                if d >= len(g):
                    break
                if k == 9:
                    xi, xpx, why = d, c[d], "10 din"; break
                if c[d] < lvl:
                    if d + 1 < len(g):
                        xi, xpx, why = d + 1, o[d + 1], "breakout ke neeche close"
                    break
            if xi is not None:
                f["pb_exit_date"], f["pb_exit"], f["pb_exit_reason"] = dates[xi].date(), xpx, why
                f["pb_days_held"] = xi - e + 1
                f["pb_gross_rule"] = (xpx / px - 1) * 100
                f["pb_net_rule"] = B.net(px, xpx) * 100
                nx = ncl[xi] if why == "10 din" else no[xi]
                f["pb_nifty_rule"] = (nx / ncl[e - 1] - 1) * 100
        feat.append(f)
F = pd.DataFrame(feat)
M = sig.merge(F, on=["symbol", "date"], how="left")
M.to_csv(f"{OUT}/signals_with_features.csv", index=False, float_format="%.4f")
print(len(sig), len(M), M.pb_filled.mean())
print(M[["base15_pct", "atr_ratio", "close_pos", "rs63", "rs126"]].describe().round(2))
