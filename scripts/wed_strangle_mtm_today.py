"""Read-only: today's MTM of the open Wed strangle paper position, from Dhan 1-min candles.
Prints MTM every 15 min and the best minute. State is not changed."""
import importlib.util, time
from datetime import datetime
spec = importlib.util.spec_from_file_location("ws", "scripts/wed_strangle_paper.py")
ws = importlib.util.module_from_spec(spec); spec.loader.exec_module(ws)
hb = ws.hb
pos = ws.load().get("open")
oc = ws.get_chain(pos["expiry"])
bars = []
for l in pos["legs"]:
    key = hb.strike_key(oc["oc"], l["k"])
    sid = oc["oc"][key][l["typ"].lower()]["security_id"]
    d = hb.dhan("/charts/intraday", {"securityId": str(sid), "exchangeSegment": "NSE_FNO", "instrument": "OPTIDX",
                "interval": "1", "fromDate": f"{ws.now().date()} 09:15:00", "toDate": f"{ws.now().date()} 15:31:00"})
    m = {int(t): c for t, c in zip(d["timestamp"], d["close"])}
    print("RESULT leg", l["side"], l["k"], l["typ"], "sid", sid, "bars", len(m)); bars.append(m); time.sleep(0.5)
common = sorted(set.intersection(*[set(b) for b in bars]))
best = None
def ist(t): return datetime.utcfromtimestamp(t + 19800).strftime("%H:%M")
for t in common:
    px = [b[t] for b in bars]
    g = sum(((l["entry"] - p) if l["side"] == "S" else (p - l["entry"])) * ws.QTY for l, p in zip(pos["legs"], px))
    net = g - ws.charges(pos["legs"], px)
    if best is None or net > best[1]: best = (t, net, px)
    if ist(t).endswith((":00", ":15", ":30", ":45")) or t == common[-1]:
        print(f"RESULT {ist(t)} net {net:,.0f}  px {px}")
print(f"RESULT BEST {ist(best[0])} net {best[1]:,.0f} px {best[2]}  target {ws.TARGET:,.0f}")
