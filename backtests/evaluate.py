import sys, json, csv
D, OUT, PF = sys.argv[1], sys.argv[2], sys.argv[3]
EXTRA = len(sys.argv) > 4
sys.argv = [sys.argv[0], D, OUT]
sys.path.insert(0, "/home/claude/bt")
import numpy as np, pandas as pd
import swing_signal_bt as B

M = pd.read_csv(f"{OUT}/signals_with_features{'_extra' if EXTRA else ''}.csv")
for c in ("date", "exit_date", "pb_exit_date"):
    M[c] = pd.to_datetime(M[c]).dt.date
for c in ("capped", "bad_data", "in_proxy", "in_current", "nifty_above_50dma", "pb_filled"):
    M[c] = M[c].astype(str).str.lower().eq("true")

def pb_view(s):
    s = s[s.pb_filled].copy()
    for k in ("5d", "10d", "20d", "rule"):
        for p in ("gross", "net", "nifty"):
            s[f"{p}_{k}"] = s[f"pb_{p}_{k}"]
    s["exit_date"], s["days_held"], s["exit_reason"] = s.pb_exit_date, s.pb_days_held, s.pb_exit_reason
    return s

F = {
    "B (base, no filter)": lambda s: s,
    "1 Pullback entry (3 din me level tak aaye)": pb_view,
    "2a Tight base: 15 din range <= 12%": lambda s: s[s.base15_pct <= 12],
    "2b ATR contraction: ATR14 <= 0.85x 50-din avg": lambda s: s[s.atr_ratio <= 0.85],
    "3 Close top 25% of day range": lambda s: s[s.close_pos >= 0.75],
    "4a RS: 3 aur 6 mahine Nifty se upar": lambda s: s[(s.rs63 > 0) & (s.rs126 > 0)],
    "5a Market: Nifty 50 DMA ke upar": lambda s: s[s.nifty_above_50dma],
}
if EXTRA:
    F["4x Sector mapped (base for 4b/4c)"] = lambda s: s[s.quad.notna()]
    F["4b Sector RRG Leading"] = lambda s: s[s.quad == "Leading"]
    F["4c Sector RRG Leading + Improving"] = lambda s: s[s.quad.isin(["Leading", "Improving"])]
    F["5b Delivery % >= apna 20-din avg"] = lambda s: s[s.deliv_rel >= 1.0]
    F["5c Delivery % >= 50%"] = lambda s: s[s.deliv_per >= 50]
COMBOS = json.loads(open(f"{OUT}/combos.json").read()) if EXTRA else {}

def apply(spec, s):
    for k in spec:
        s = F[k](s)
    return s

rows = []
def row(name, uni, s):
    r, x = B.stats(s)
    e = r["exit_rule"]
    rows.append([name, uni, e["trades"], round(e["avg_net"], 2), round(e["win_rate"], 1), round(e["avg_loss"], 2),
                 round(e["avg_vs_nifty"], 2), round(e["profit_factor"] or np.nan, 2),
                 round(r["5d"]["avg_net"], 2), round(r["10d"]["avg_net"], 2), round(r["20d"]["avg_net"], 2),
                 r["20d"]["trades"], round(r["20d"]["avg_vs_nifty"], 2)])
    return x

unis = {"current list": M[M.in_current], "survivorship-adjusted": M[M.in_proxy]}
for name, fn in F.items():
    for u, s in unis.items():
        row(name, u, fn(s))
for name, spec in COMBOS.items():
    for u, s in unis.items():
        x = row(name, u, apply(spec, s))
        if u == "current list":
            x.to_csv(f"{PF}/combo_{name.split()[0]}_trades.csv", index=False, float_format="%.3f")
hdr = ["filter", "universe", "exit_trades", "exit_avg_net_pct", "exit_win_rate_pct", "exit_avg_loss_pct",
       "exit_vs_nifty_pct", "exit_profit_factor", "net_5d_pct", "net_10d_pct", "net_20d_pct", "trades_20d", "vs_nifty_20d_pct"]
with open(f"{PF}/filter_tests.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(hdr); w.writerows(rows)
pd.set_option("display.width", 250); pd.set_option("display.max_columns", 20)
print(pd.DataFrame(rows, columns=hdr).to_string(index=False))
