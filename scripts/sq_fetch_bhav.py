#!/usr/bin/env python3
"""Option squeeze research: download NSE daily F&O and cash bhavcopies (no Dhan token).

For every trading day in [START, END] it keeps, per F&O stock:
  fo_YYYYMM.csv.gz : stock options of the nearest 2 expiries, strikes from 30% below to
                     35% above the underlying, rows with volume or OI > 0, plus the
                     near-month stock future (typ=FUT).
  eq_YYYYMM.csv.gz : cash-market close, volume, delivery % of F&O stocks.
Research only: never posts anywhere, never touches the live screeners.
Usage: python3 scripts/sq_fetch_bhav.py 2025-01-01 2025-06-30 out
"""
import csv, datetime as dt, gzip, io, os, subprocess, sys, time, zipfile
from collections import defaultdict

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"
A = "https://nsearchives.nseindia.com"


def get(url, binary=False):
    for i in range(4):
        r = subprocess.run(["curl", "-s", "-m", "60", "-A", UA, "-H", "Referer: https://www.nseindia.com/",
                            "-w", "\n__S__%{http_code}", url], capture_output=True, timeout=90)
        out = r.stdout
        if b"\n__S__" in out:
            body, st = out.rsplit(b"\n__S__", 1)
            st = st.strip().decode()
            if st == "200" and body:
                return body if binary else body.decode("utf-8", "replace")
            if st == "404":
                return None
        time.sleep(3 + 3 * i)
    return None


def f(x):
    try:
        return float(x)
    except Exception:
        return 0.0


def main():
    start, end = (dt.date.fromisoformat(s) for s in sys.argv[1:3])
    outdir = sys.argv[3]
    os.makedirs(outdir, exist_ok=True)
    fo_rows, eq_rows = defaultdict(list), defaultdict(list)
    d, ndays, miss = start, 0, []
    while d <= end:
        if d.weekday() < 5:
            ymd = d.strftime("%Y%m%d")
            z = get(f"{A}/content/fo/BhavCopy_NSE_FO_0_0_0_{ymd}_F_0000.csv.zip", binary=True)
            if not z:
                miss.append(d.isoformat())
            else:
                try:
                    zf = zipfile.ZipFile(io.BytesIO(z))
                    text = zf.read(zf.namelist()[0]).decode("utf-8", "replace")
                except Exception as e:
                    print("bad zip", d, e); text = ""
                syms, rows, futs = set(), [], {}
                for r in csv.DictReader(io.StringIO(text)):
                    tp = r.get("FinInstrmTp", "")
                    if tp == "STF":
                        k = r["TckrSymb"]
                        if k not in futs or r["XpryDt"] < futs[k][0]:
                            futs[k] = (r["XpryDt"], r)
                    elif tp == "STO":
                        rows.append(r)
                exps = defaultdict(set)
                for r in rows:
                    exps[r["TckrSymb"]].add(r["XpryDt"])
                key = d.strftime("%Y%m")
                for r in rows:
                    s = r["TckrSymb"]
                    if r["XpryDt"] not in sorted(exps[s])[:2]:
                        continue
                    und, k = f(r["UndrlygPric"]), f(r["StrkPric"])
                    if und <= 0 or not (0.70 * und <= k <= 1.35 * und):
                        continue
                    vol, oi = f(r["TtlTradgVol"]), f(r["OpnIntrst"])
                    if vol <= 0 and oi <= 0:
                        continue
                    syms.add(s)
                    fo_rows[key].append([d.isoformat(), s, r["OptnTp"], r["XpryDt"], r["StrkPric"],
                                         r["OpnPric"], r["HghPric"], r["LwPric"], r["ClsPric"], r["SttlmPric"],
                                         r["UndrlygPric"], r["OpnIntrst"], r["ChngInOpnIntrst"],
                                         r["TtlTradgVol"], r.get("NewBrdLotQty", "")])
                for s, (x, r) in futs.items():
                    fo_rows[key].append([d.isoformat(), s, "FUT", x, "0", r["OpnPric"], r["HghPric"], r["LwPric"],
                                         r["ClsPric"], r["SttlmPric"], r["UndrlygPric"], r["OpnIntrst"],
                                         r["ChngInOpnIntrst"], r["TtlTradgVol"], r.get("NewBrdLotQty", "")])
                t = get(f"{A}/products/content/sec_bhavdata_full_{d.strftime('%d%m%Y')}.csv")
                if t:
                    for r in csv.DictReader(io.StringIO(t)):
                        r = {(a or "").strip(): (b or "").strip() for a, b in r.items()}
                        if r.get("SERIES") == "EQ" and r.get("SYMBOL") in futs:
                            eq_rows[key].append([d.isoformat(), r["SYMBOL"], r["OPEN_PRICE"], r["HIGH_PRICE"],
                                                 r["LOW_PRICE"], r["CLOSE_PRICE"], r["TTL_TRD_QNTY"],
                                                 r["DELIV_PER"]])
                ndays += 1
                print(d, "options rows", len(rows), "kept syms", len(syms), flush=True)
            time.sleep(1.0)
        d += dt.timedelta(days=1)
    for key, rows in fo_rows.items():
        with gzip.open(f"{outdir}/fo_{key}.csv.gz", "wt", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["date", "sym", "typ", "exp", "strike", "o", "h", "l", "c", "settle", "und", "oi", "doi",
                        "vol", "lot"])
            w.writerows(rows)
    for key, rows in eq_rows.items():
        with gzip.open(f"{outdir}/eq_{key}.csv.gz", "wt", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["date", "sym", "o", "h", "l", "c", "qty", "deliv"])
            w.writerows(rows)
    print("days", ndays, "missing (holidays?)", len(miss), miss[:40])


if __name__ == "__main__":
    main()
