"""One-shot live MTM of the open Wed strangle paper position (read-only, state not changed).
Usage: python3 scripts/wed_strangle_mtm_now.py   (run from workflow wed-strangle-mtm-now.yml)"""
import importlib.util, json
spec = importlib.util.spec_from_file_location("ws", "scripts/wed_strangle_paper.py")
ws = importlib.util.module_from_spec(spec); spec.loader.exec_module(ws)
s = ws.load(); pos = s.get("open")
if not pos:
    print("RESULT no open position")
else:
    oc = ws.get_chain(pos["expiry"])
    net, px = ws.mtm(pos, oc) if oc else (None, None)
    spot = oc.get("last_price") if oc else None
    print("RESULT time", ws.now().strftime("%d-%b %H:%M:%S"), "spot", spot)
    if net is None:
        print("RESULT no price from Dhan")
    else:
        for l, p in zip(pos["legs"], px):
            g = ((l["entry"] - p) if l["side"] == "S" else (p - l["entry"])) * ws.QTY
            print(f"RESULT {l['side']} {l['k']}{l['typ']} {l['entry']} -> {p}  gross {g:,.0f}")
        print(f"RESULT net_after_charges {net:,.0f} target {ws.TARGET:,.0f}")
