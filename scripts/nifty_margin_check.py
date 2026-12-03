"""Real Dhan margin for Nifty option-selling setups (1 lot), current weekly expiry."""
import os, json, datetime as dt, time
os.environ.setdefault("HABB_STATE", "/tmp/x.json")
import importlib.util
spec = importlib.util.spec_from_file_location("hb", "scripts/ha_bb_option_paper.py"); hb = importlib.util.module_from_spec(spec); spec.loader.exec_module(hb)
exp = hb.nearest_expiry("NIFTY"); print("expiry", exp)
time.sleep(3)
oc = hb.chain("NIFTY", exp)["data"]; spot = oc["last_price"]; oc = oc["oc"]
atm = round(spot / 50) * 50; LOT = 65
print("spot", spot, "atm", atm)
def leg(k, typ, side):
    key = hb.strike_key(oc, k); x = oc[key][typ]
    return dict(exchangeSegment="NSE_FNO", transactionType=side, quantity=LOT, productType="MARGIN",
                securityId=str(x["security_id"]), price=float(x["last_price"]), triggerPrice=0), float(x["last_price"])
def margin(legs, prod="MARGIN"):
    sl = []
    for l in legs:
        d, _ = leg(*l); d["productType"] = prod; sl.append(d)
    r = hb.dhan("/margincalculator/multi", {"dhanClientId": hb.DHAN_CLIENT, "includePosition": "false", "includeOrder": "false", "scripList": sl})
    time.sleep(1.2)
    return r
S, B = "SELL", "BUY"
setups = {
 "1. Sirf 1 ATM CE sell (naked)": [(atm, "ce", S)],
 "2. ATM CE+PE sell (straddle, naked)": [(atm, "ce", S), (atm, "pe", S)],
 "3. ATM±250 strangle sell (naked) - aapka Wed rule jaisa": [(atm+250, "ce", S), (atm-250, "pe", S)],
 "4. #3 + hedge 250 door (ATM±500 buy)": [(atm+250, "ce", S), (atm-250, "pe", S), (atm+500, "ce", B), (atm-500, "pe", B)],
 "5. Strategy A: ATM straddle + hedge ATM±100": [(atm, "ce", S), (atm, "pe", S), (atm+100, "ce", B), (atm-100, "pe", B)],
 "6. ATM straddle + hedge ATM±200": [(atm, "ce", S), (atm, "pe", S), (atm+200, "ce", B), (atm-200, "pe", B)],
 "7. ATM±300 sell + hedge ATM±500": [(atm+300, "ce", S), (atm-300, "pe", S), (atm+500, "ce", B), (atm-500, "pe", B)],
}
out = {"expiry": exp, "spot": spot, "atm": atm, "lot": LOT, "rows": []}
for name, legs in setups.items():
    prem = [(l, leg(*l)[1]) for l in legs]
    r1 = margin(legs, "MARGIN"); r2 = margin(legs, "INTRADAY")
    row = {"setup": name, "legs": [f"{s} {k} {t.upper()} @{p}" for (k, t, s), p in prem], "carry_NRML": r1, "intraday_MIS": r2}
    print(json.dumps(row)); out["rows"].append(row)
json.dump(out, open("data/nifty_margin_check.json", "w"), indent=1)
