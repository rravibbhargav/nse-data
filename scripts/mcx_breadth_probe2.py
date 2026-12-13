#!/usr/bin/env python3
"""Does Dhan's intraday endpoint give continuous (expiryCode) MCX futures data for past months?"""
import json, os, sys, time
from datetime import datetime
sys.path.insert(0, os.path.dirname(__file__))
import mcx_ha_bb_paper as m
out = []
for sid in ("576264", "578249"):
    for body_extra in ({"expiryCode": 0}, {"expiryCode": 1}, {}):
        for frm, to in (("2026-07-01", "2026-07-03"), ("2026-10-01", "2026-10-03")):
            body = {"securityId": sid, "exchangeSegment": "MCX_COMM", "instrument": "FUTCOM", "interval": "5",
                    "oi": False, "fromDate": frm + " 09:00:00", "toDate": to + " 23:59:00", **body_extra}
            d = m.dhan("/charts/intraday", body, retries=1)
            ts = (d or {}).get("timestamp") or []
            out.append(dict(sid=sid, extra=body_extra, win=frm, n=len(ts),
                            first_close=d["close"][0] if ts else None, vol=sum(d.get("volume") or []) if ts else 0,
                            err=m.LAST_ERR if not ts else ""))
            time.sleep(0.5)
    d = m.dhan("/charts/historical", {"securityId": sid, "exchangeSegment": "MCX_COMM", "instrument": "FUTCOM",
                                      "expiryCode": 0, "oi": False, "fromDate": "2026-07-01", "toDate": "2026-07-04"})
    out.append(dict(sid=sid, daily_cont_jul=(d or {}).get("close")))
    d = m.dhan("/charts/historical", {"securityId": sid, "exchangeSegment": "MCX_COMM", "instrument": "FUTCOM",
                                      "oi": False, "fromDate": "2026-07-01", "toDate": "2026-07-04"})
    out.append(dict(sid=sid, daily_own_jul=(d or {}).get("close")))
json.dump(out, open("data/mcx_breadth_probe2.json", "w"), indent=1)
print(json.dumps(out, indent=1))
