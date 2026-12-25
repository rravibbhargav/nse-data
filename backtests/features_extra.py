import sys, csv
D, OUT, REPO = sys.argv[1:4]
import numpy as np, pandas as pd
M = pd.read_csv(f"{OUT}/signals_with_features.csv", parse_dates=["date"])
MAP = {"Financial Services": "NIFTY FINANCIAL SERVICES", "Healthcare": "NIFTY HEALTHCARE INDEX",
       "Automobile and Auto Components": "NIFTY AUTO", "Fast Moving Consumer Goods": "NIFTY FMCG",
       "Information Technology": "NIFTY IT", "Metals & Mining": "NIFTY METAL",
       "Oil Gas & Consumable Fuels": "NIFTY OIL & GAS", "Power": "NIFTY ENERGY",
       "Consumer Durables": "NIFTY CONSUMER DURABLES", "Realty": "NIFTY REALTY",
       "Media Entertainment & Publication": "NIFTY MEDIA"}
ind = {}
for f in (f"{REPO}/data/nifty_total_market.csv", f"{REPO}/data/nifty500.csv"):
    for r in csv.DictReader(open(f, encoding="utf-8")):
        ind[r["Symbol"].strip()] = r["Industry"].strip()
M["industry"] = M.symbol.map(ind)
M["sector_index"] = M.industry.map(MAP)
# weekly RRG, same maths as scripts/sector_rrg.py (SMA 8 on RS, SMA 4 on RS-Ratio)
I = pd.read_csv(f"{D}/index_closes.csv.gz", parse_dates=["date"]).pivot_table(index="date", columns="index", values="close")
wk = I.groupby(I.index.to_period("W-FRI")).tail(1)
quad = {}
for sec in set(MAP.values()):
    rs = wk[sec] / wk["NIFTY 50"]
    rsr = 100 * rs / rs.rolling(8).mean()
    mom = 100 * rsr / rsr.rolling(4).mean()
    q = np.where(rsr >= 100, np.where(mom >= 100, "Leading", "Weakening"), np.where(mom >= 100, "Improving", "Lagging"))
    quad[sec] = pd.Series(q, index=wk.index).where(mom.notna())
wdates = wk.index
def q_at(sec, d):
    if not isinstance(sec, str):
        return None
    k = wdates.searchsorted(d, side="right") - 1
    return quad[sec].iloc[k] if k >= 0 else None
M["quad"] = [q_at(s, d) for s, d in zip(M.sector_index, M.date)]
# delivery %
dv = pd.read_csv(f"{D}/delivery.csv.gz", parse_dates=["date"]).drop_duplicates(["date", "symbol"])
dv = dv.sort_values(["symbol", "date"])
dv["avg20"] = dv.groupby("symbol").deliv_per.transform(lambda x: x.shift(1).rolling(20, min_periods=15).mean())
M = M.merge(dv[["date", "symbol", "deliv_per", "avg20"]], on=["date", "symbol"], how="left")
M["deliv_rel"] = M.deliv_per / M.avg20
M.to_csv(f"{OUT}/signals_with_features_extra.csv", index=False, float_format="%.4f")
print("sector mapped:", M.sector_index.notna().mean().round(3), M.quad.value_counts(dropna=False).to_dict())
print("delivery found:", M.deliv_per.notna().mean().round(3), M.deliv_rel.describe().round(2).to_dict())
