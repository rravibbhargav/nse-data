import sys, json
import numpy as np, pandas as pd
OUT, PF = sys.argv[1], sys.argv[2]
S = pd.read_pickle(f"{OUT}/signals5y.pkl")
S = S[~S.bad_data]
EX = sorted({c[:-4] for c in S.columns if c.endswith("_net")})

def no_overlap(s, k):
    s = s.dropna(subset=[f"{k}_net"]).sort_values("date")
    keep = []
    for sym, g in s.groupby("symbol"):
        busy = None
        for i, d, xd in zip(g.index, g.date, g[f"{k}_xd"]):
            if busy is not None and d <= busy: continue
            keep.append(i); busy = xd
    return s.loc[keep]

def st(s, k):
    x = no_overlap(s, k)
    n = x[f"{k}_net"]
    if len(n) == 0:
        return None
    pnl = (n / 100 * 100000).groupby(x[f"{k}_xd"]).sum().sort_index().cumsum()
    dd = (pnl - pnl.cummax()).min()
    return dict(trades=len(x), avg_net=n.mean(), se=n.std() / np.sqrt(len(n)), win=(n > 0).mean() * 100,
                avg_loss=n[n <= 0].mean(), vs_nifty=(n - x[f"{k}_nifty"]).mean(),
                pf=n[n > 0].sum() / -n[n <= 0].sum() if (n <= 0).any() else np.nan,
                days=x[f"{k}_days"].mean(), total_rs=n.sum() * 1000, max_dd_rs=dd), x

U = {"current list": S[S.in_current], "survivorship-adjusted": S[S.in_proxy]}
SIG = {"RS + delivery": lambda s: s[s.rsdel], "B base (no filter)": lambda s: s}
P = sorted(S.period.unique())
rows, keep = [], {}
for sname, sf in SIG.items():
    for uname, us in U.items():
        for per in P + ["3 saal total"]:
            s = sf(us if per == "3 saal total" else us[us.period == per])
            for k in EX:
                r = st(s, k)
                if r is None: continue
                r, x = r
                rows.append(dict(signal=sname, universe=uname, period=per, exit=k, **r))
                keep[(sname, uname, per, k)] = x
R = pd.DataFrame(rows)
R.to_pickle(f"{OUT}/stats5y.pkl")
# choose exit params on first 3 years, current list, RS+delivery
IS = R[(R.signal == "RS + delivery") & (R.universe == "current list") & (R.period == P[0])]
best2 = IS[IS.exit.str.startswith("E2_")].sort_values("avg_net").iloc[-1].exit
best3 = IS[IS.exit.str.startswith("E3_")].sort_values("avg_net").iloc[-1].exit
print("chosen on first period:", best2, best3)
pd.set_option("display.width", 250); pd.set_option("display.max_rows", 400)
show = R[R.exit.isin(["E0", "E1", best2, best3])].copy()
print(show.round(2).to_string(index=False))
print(IS[["exit", "trades", "avg_net", "win", "max_dd_rs"]].round(2).to_string(index=False))
json.dump({"chosen_E2": best2, "chosen_E3": best3}, open(f"{OUT}/chosen.json", "w"))

# ---- outputs
NAMES = {"E0": "purana: breakout ke neeche close / 10 din", "E1": "20 din hold",
         best2: f"20 din hold + {best2.split('_')[1]}x ATR14 stop",
         best3: f"ATR trailing: stop {best3.split('_')[1]}x ATR14, trail {best3.split('_')[2]}x ATR14 (max 40 din)"}
cols = ["signal", "universe", "period", "exit_name", "exit", "trades", "avg_net", "se", "win", "avg_loss",
        "vs_nifty", "pf", "days", "total_rs", "max_dd_rs"]
R["exit_name"] = R.exit.map(NAMES).fillna(R.exit)
R[cols].round(2).to_csv(f"{PF}/three_year_exits_summary.csv", index=False)
# by year, RS + delivery, chosen exits
yr = []
for uname in U:
    for k in ["E0", "E1", best2, best3]:
        x = keep[("RS + delivery", uname, "3 saal total", k)]
        for y, g in x.groupby(x.date.dt.year):
            n = g[f"{k}_net"]
            yr.append(dict(universe=uname, exit=NAMES[k], year=y, trades=len(g), avg_net=n.mean(),
                           win=(n > 0).mean() * 100, vs_nifty=(n - g[f"{k}_nifty"]).mean()))
Y = pd.DataFrame(yr).round(2)
Y.to_csv(f"{PF}/three_year_by_year.csv", index=False)
print(Y.to_string(index=False))
t = []
for k in ["E0", "E1", best2, best3]:
    x = keep[("RS + delivery", "current list", "3 saal total", k)].copy()
    x = x[["symbol", "date", "period", "entry_date", "entry", "level", "atr", "rs63", "rs126", "deliv_rel",
           f"{k}_xd", f"{k}_net", f"{k}_nifty", f"{k}_days"]]
    x.columns = ["symbol", "signal_date", "period", "entry_date", "entry", "breakout_level", "atr14", "rs63_vs_nifty",
                 "rs126_vs_nifty", "delivery_vs_20d_avg", "exit_date", "net_pct", "nifty_pct", "days_held"]
    x.insert(0, "exit_rule", NAMES[k]); t.append(x)
pd.concat(t).to_csv(f"{PF}/three_year_rs_delivery_trades.csv", index=False, float_format="%.3f")
