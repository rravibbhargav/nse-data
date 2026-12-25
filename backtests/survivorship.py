import sys, json
sys.argv = [sys.argv[0], sys.argv[1], sys.argv[2]]
sys.path.insert(0, "/home/claude/bt")
import pandas as pd, numpy as np
import swing_signal_bt as B
D, OUT = sys.argv[1], sys.argv[2]
p500 = B.load(f"{D}/n500_prices.csv.gz")
oth = B.load(f"{D}/other_eq_prices.csv.gz")
allp = pd.concat([p500, oth])
allp["turn"] = allp.c * allp.v
cur = B.n500
# semi-annual proxy universe: top 500 by 120-session avg turnover
cuts = [pd.Timestamp(x) for x in ("2024-12-23", "2025-06-30", "2025-12-31", "2026-06-30")]
piv = allp.pivot_table(index="date", columns="symbol", values="turn").sort_index()
uni = {}
for k in cuts:
    w = piv.loc[:k].tail(120)
    ok = w.count() >= 60
    top = w.mean()[ok].sort_values(ascending=False).head(500).index
    uni[k] = set(top)
first = p500.groupby("symbol").date.min()
ipo_like = sorted(first[first > B.W_START + pd.Timedelta(days=10)].index)
info = {"proxy_overlap_with_current_list_pct": {str(k.date()): len(uni[k] & cur) / 5 for k in cuts},
        "current_n500_listed_after_window_start": len(ipo_like),
        "current_n500_not_in_proxy_at_window_start": len(cur - uni[cuts[0]]),
        "proxy_at_start_not_in_current_list": len(uni[cuts[0]] - cur)}
# signals on everything, then tag
sig_o = B.run(oth, "other_eq")
sig_c = pd.read_csv(f"{OUT}/all_signals.csv", parse_dates=["date", "entry_date", "exit_date"])
sig_o = sig_o.copy()
for c_ in ("date", "entry_date", "exit_date"):
    sig_o[c_] = pd.to_datetime(sig_o[c_])
S = pd.concat([sig_c, sig_o], ignore_index=True)
def period(d):
    ks = [k for k in cuts if k <= d]
    return ks[-1] if ks else cuts[0]
S["in_proxy"] = [s in uni[period(d)] for s, d in zip(S.symbol, S.date)]
S["in_current"] = S.symbol.isin(cur)
for c_ in ("date", "exit_date"):
    S[c_] = S[c_].dt.date
groups = {"current list (backtest)": S[S.in_current],
          "point-in-time proxy": S[S.in_proxy],
          "proxy but NOT in today's list": S[S.in_proxy & ~S.in_current],
          "today's list but NOT in proxy then": S[S.in_current & ~S.in_proxy]}
res = {}
for name, g in groups.items():
    res[name] = {}
    for v, sub in (("A", g[~g.capped.astype(bool)]), ("B", g)):
        r, _ = B.stats(sub)
        res[name][v] = {k: {m: round(float(r[k][m]), 2) for m in ("trades", "avg_net", "win_rate", "avg_vs_nifty")}
                        for k in ("10d", "20d", "exit_rule")}
info["groups"] = res
S[S.in_proxy | S.in_current].to_csv(f"{OUT}/survivorship_signals.csv", index=False, float_format="%.3f")
json.dump(info, open(f"{OUT}/survivorship_summary.json", "w"), indent=1)
print(json.dumps(info, indent=1))
