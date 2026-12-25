#!/usr/bin/env python3
"""Swing signal backtest: +2% day, vol >= 2.5x prior-20d avg, close > prior 10-day high.
Version A skips if 5-day return beats Nifty 50 by > 5 pts; version B has no cap.
Entry next-day open. Exit-rule: first close below breakout level -> sell next open,
else sell at close of 10th session after signal. Costs: Dhan delivery charges + slippage."""
import sys, json
import numpy as np, pandas as pd

D = sys.argv[1]           # data dir
OUT = sys.argv[2]         # output dir
SLIP = 0.001              # 0.10% each side
POS = 100000              # Rs per trade, for the flat DP charge
GST = 0.18
EXCH, SEBI, STT, STAMP = 0.0000307, 0.000001, 0.001, 0.00015
BUY_COST = STT + STAMP + (EXCH + SEBI) * (1 + GST)
SELL_COST = STT + (EXCH + SEBI) * (1 + GST) + 12.5 * (1 + GST) / POS
MOVE, VOLX, HI_N, CAP = 0.02, 2.5, 10, 0.05


def net(buy_px, sell_px):
    b = buy_px * (1 + SLIP) * (1 + BUY_COST)
    s = sell_px * (1 - SLIP) * (1 - SELL_COST)
    return s / b - 1


def load(path):
    df = pd.read_csv(path, parse_dates=["date"])
    df = df[(df.c > 0) & (df.o > 0)]
    return df


nifty = pd.read_csv(f"{D}/nifty50.csv", parse_dates=["date"]).set_index("date").sort_index()
nifty = nifty[nifty.c > 0]
n500 = set(pd.read_csv(f"{D}/nifty500_current.csv").symbol)
last_date = nifty.index.max()
W_START = last_date - pd.DateOffset(years=2)
n_ret5 = nifty.c / nifty.c.shift(5) - 1


def signals_for(g):
    g = g.sort_values("date").drop_duplicates("date").set_index("date")
    g = g[g.index.isin(nifty.index)]           # align to index trading days
    if len(g) < 40:
        return []
    o, h, l, c, v = g.o.values, g.h.values, g.l.values, g.c.values, g.v.values
    prev = np.r_[np.nan, c[:-1]]
    vol20 = pd.Series(v).shift(1).rolling(20).mean().values
    hi10 = pd.Series(h).shift(1).rolling(HI_N).max().values
    ret5 = c / np.r_[[np.nan] * 5, c[:-5]] - 1
    dret = c / prev - 1
    turn20 = pd.Series(c * v).rolling(20).mean().values / 1e7
    dates = g.index
    nr5 = n_ret5.reindex(dates).values
    no = nifty.o.reindex(dates).values
    nc = nifty.c.reindex(dates).values
    out = []
    for t in range(25, len(g)):
        if dates[t] < W_START:
            continue
        if not (v[t] > 0 and vol20[t] > 0):
            continue
        if not (dret[t] >= MOVE and v[t] >= VOLX * vol20[t] and c[t] > hi10[t]):
            continue
        r = dict(date=dates[t].date(), close=c[t], move_pct=dret[t] * 100,
                 vol_x=v[t] / vol20[t], level=hi10[t], ret5_pct=ret5[t] * 100,
                 nifty_ret5_pct=nr5[t] * 100, excess5_pct=(ret5[t] - nr5[t]) * 100,
                 turnover20_cr=turn20[t])
        r["capped"] = bool(np.isfinite(r["excess5_pct"]) and r["excess5_pct"] > CAP * 100)
        if t + 1 >= len(g):
            out.append(r); continue
        e = t + 1
        # data sanity: any |daily move| > 40% in the next 21 sessions -> flag
        seg = dret[e:min(t + 21, len(g))]
        r["bad_data"] = bool(np.nanmax(np.abs(seg)) > 0.4) if len(seg) else False
        r["entry_date"], r["entry"] = dates[e].date(), o[e]
        for N in (5, 10, 20):
            if t + N < len(g):
                r[f"gross_{N}d"] = (c[t + N] / o[e] - 1) * 100
                r[f"net_{N}d"] = net(o[e], c[t + N]) * 100
                r[f"nifty_{N}d"] = (nc[t + N] / no[e] - 1) * 100
        # exit rule
        xi, xpx, why = None, None, None
        for k in range(1, 11):
            d = t + k
            if d >= len(g):
                break
            if k == 10:
                xi, xpx, why = d, c[d], "10 din"
                break
            if c[d] < hi10[t]:
                if d + 1 < len(g):
                    xi, xpx, why = d + 1, o[d + 1], "breakout ke neeche close"
                break
        if xi is not None:
            r["exit_date"], r["exit"], r["exit_reason"] = dates[xi].date(), xpx, why
            r["days_held"] = xi - e + 1
            r["gross_rule"] = (xpx / o[e] - 1) * 100
            r["net_rule"] = net(o[e], xpx) * 100
            nx = nc[xi] if why == "10 din" else no[xi]
            r["nifty_rule"] = (nx / no[e] - 1) * 100
        out.append(r)
    return out


def run(df, label):
    rows = []
    for sym, g in df.groupby("symbol"):
        for r in signals_for(g):
            r["symbol"] = sym
            rows.append(r)
    s = pd.DataFrame(rows)
    s["universe"] = label
    return s


def no_overlap(s):
    """For exit-rule stats: one open trade per stock at a time."""
    keep = []
    for sym, g in s.sort_values("date").groupby("symbol"):
        busy = None
        for i, r in g.iterrows():
            if busy is not None and r["date"] <= busy:
                continue
            if pd.isna(r.get("exit_date")):
                continue
            keep.append(i); busy = r["exit_date"]
    return s.loc[keep]


def stats(s):
    s = s[~s.get("bad_data", False).fillna(False).astype(bool)]
    res = {}
    for N in (5, 10, 20):
        x = s.dropna(subset=[f"net_{N}d"])
        n = x[f"net_{N}d"]
        res[f"{N}d"] = dict(trades=len(x), avg_gross=x[f"gross_{N}d"].mean(), avg_net=n.mean(),
                            median_net=n.median(), win_rate=(n > 0).mean() * 100,
                            avg_win=n[n > 0].mean(), avg_loss=n[n <= 0].mean(),
                            avg_nifty=x[f"nifty_{N}d"].mean(),
                            avg_vs_nifty=(n - x[f"nifty_{N}d"]).mean(),
                            beat_nifty_pct=(n > x[f"nifty_{N}d"]).mean() * 100)
    x = no_overlap(s)
    n = x["net_rule"]
    res["exit_rule"] = dict(trades=len(x), avg_gross=x["gross_rule"].mean(), avg_net=n.mean(),
                            median_net=n.median(), win_rate=(n > 0).mean() * 100,
                            avg_win=n[n > 0].mean(), avg_loss=n[n <= 0].mean(),
                            avg_nifty=x["nifty_rule"].mean(),
                            avg_vs_nifty=(n - x["nifty_rule"]).mean(),
                            beat_nifty_pct=(n > x["nifty_rule"]).mean() * 100,
                            avg_days=x["days_held"].mean(),
                            pct_level_exit=(x["exit_reason"] != "10 din").mean() * 100,
                            total_net_rs_at_1L=float((n / 100 * POS).sum()),
                            profit_factor=float(n[n > 0].sum() / -n[n <= 0].sum()) if (n <= 0).any() else None)
    return res, x


def versions(s):
    return {"A (cap)": s[~s.capped], "B (no cap)": s}


if __name__ == "__main__":
    import os
    os.makedirs(OUT, exist_ok=True)
    p500 = load(f"{D}/n500_prices.csv.gz")
    sig = run(p500, "current_n500")
    summary = {"window": [str(W_START.date()), str(last_date.date())],
               "costs": dict(buy_pct=BUY_COST * 100, sell_pct=SELL_COST * 100,
                             slippage_each_side_pct=SLIP * 100,
                             round_trip_pct=((1 + SLIP) * (1 + BUY_COST) / ((1 - SLIP) * (1 - SELL_COST)) - 1) * 100),
               "signals_total": len(sig), "capped_signals": int(sig.capped.sum()),
               "bad_data_flagged": int(sig.get("bad_data", pd.Series(dtype=bool)).fillna(False).sum())}
    trades_out = []
    for name, sub in versions(sig).items():
        r, x = stats(sub)
        summary[name] = r
        # by year
        summary[name]["by_year_exit_rule"] = {
            str(y): dict(trades=len(g), avg_net=g.net_rule.mean(), win_rate=(g.net_rule > 0).mean() * 100)
            for y, g in x.groupby(pd.to_datetime(x.date).dt.year)}
        t = x.copy(); t["version"] = name; trades_out.append(t)
    sig.to_csv(f"{OUT}/all_signals.csv", index=False, float_format="%.3f")
    pd.concat(trades_out).to_csv(f"{OUT}/exit_rule_trades.csv", index=False, float_format="%.3f")
    json.dump(summary, open(f"{OUT}/summary_current_n500.json", "w"), indent=1, default=float)
    print(json.dumps(summary, indent=1, default=lambda v: round(float(v), 2)))
