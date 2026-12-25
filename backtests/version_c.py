import sys, json, csv
D, OUT, PF = sys.argv[1], sys.argv[2], sys.argv[3]
sys.argv = [sys.argv[0], D, OUT]
sys.path.insert(0, "/home/claude/bt")
import pandas as pd
import swing_signal_bt as B
def ld(p):
    s = pd.read_csv(p)
    for c in ("date", "exit_date"):
        s[c] = pd.to_datetime(s[c]).dt.date
    s["capped"] = s.capped.astype(str).str.lower().eq("true")
    s["bad_data"] = s["bad_data"].astype(str).str.lower().eq("true")
    return s
cur = ld(f"{OUT}/all_signals.csv")
sv = ld(f"{OUT}/survivorship_signals.csv")
sv["in_proxy"] = sv.in_proxy.astype(str).str.lower().eq("true")
res = {}
rows = []
for name, s in (("current list", cur), ("point-in-time proxy", sv[sv.in_proxy])):
    for v, sub in (("A (skip)", s[~s.capped]), ("B (all)", s), ("C (only beat Nifty by 5%+)", s[s.capped])):
        r, x = B.stats(sub)
        res[f"{name} | {v}"] = r
        for k in ("5d", "10d", "20d", "exit_rule"):
            d = r[k]
            rows.append([name, v, k, d["trades"], round(d["avg_gross"], 2), round(d["avg_net"], 2),
                         round(d["win_rate"], 1), round(d["avg_loss"], 2), round(d["avg_vs_nifty"], 2),
                         round(d.get("profit_factor") or float("nan"), 2) if k == "exit_rule" else ""])
        if name == "current list" and v.startswith("C"):
            x.to_csv(f"{PF}/version_C_exit_rule_trades.csv", index=False, float_format="%.3f")
            res["C by year"] = {str(y): dict(n=len(g), avg=round(g.net_rule.mean(), 2), win=round((g.net_rule > 0).mean() * 100, 1))
                                for y, g in x.groupby(pd.to_datetime(x.date).dt.year)}
with open(f"{PF}/summary_A_B_C.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["universe", "version", "holding", "trades", "avg_gross_pct", "avg_net_pct", "win_rate_pct",
                "avg_loss_pct", "avg_net_vs_nifty_pct", "profit_factor"])
    w.writerows(rows)
for r in rows: print(r)
print(res["C by year"])
