#!/usr/bin/env python3
"""Replay one MCX day (today, 09:00 -> now) of the futures HA-BB rules on Dhan's 1-min
futures history, to see what the paper engine would have done. Writes data/mcx_fut_backtest_<day>.json"""
import json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
import mcx_ha_bb_paper as m

m.DAY = m.now().date().isoformat()
m.tg = lambda msg: None
m.write_log = lambda tr: None
FUTS = {"CRUDEOIL": ("576264", "18DEC"), "NATURALGAS": ("578249", "28DEC")}
out = {"day": m.DAY, "until": m.now().strftime("%H:%M"), "syms": {}}
for sym, (sid, fut) in FUTS.items():
    bars = m.history_bars(sid, "FUTCOM")
    st = dict(under=sid, fut=fut, series=m.Series(), trades=[], open=None, sl_hits=set(),
              stopped=False, armed={}, done=False)
    for b in bars:
        st["series"].bars.append(b)
        m.now_override = b["t"]
        m.handle_bar(st, sym, st["series"])
        if st["open"] is not None and st["open"].signal_time and not hasattr(st["open"], "_t"):
            st["open"]._t = (b["t"] + m.timedelta(minutes=m.TF_MIN)).strftime("%H:%M")
    if st["open"] is not None:
        tr = st["open"]
        if tr.force_close(bars[-1]["c"]):
            tr.outcome = (tr.outcome or "").replace(" EOD close", "") + " still open (marked at last price)"
        st["trades"].append(tr)
    rows = []
    for t in st["trades"]:
        rows.append(dict(side=t.side, signal=getattr(t, "_t", ""), fill=t.fill_time, entry=t.entry,
                         sl=t.sl, t1=t.t1, t2=t.t2, exit1=t.lot1_exit, exit2=t.lot2_exit,
                         pnl=t.gross(), outcome=t.outcome or "no fill", filled=t.filled))
    out["syms"][sym] = dict(bars=len(bars), first=bars[0]["t"].strftime("%H:%M") if bars else None,
                            trades=rows, gross=round(sum(r["pnl"] for r in rows), 2),
                            stopped=st["stopped"])
os.makedirs("data", exist_ok=True)
json.dump(out, open(f"data/mcx_fut_backtest_{m.DAY}.json", "w"), indent=1, default=str)
print(json.dumps(out, indent=1, default=str))
