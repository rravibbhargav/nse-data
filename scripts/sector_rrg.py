#!/usr/bin/env python3
"""SKT weekly sector rotation graph (RRG): sectoral indices vs NIFTY 50.

Data: NSE archives ind_close_all_DDMMYYYY.csv (all indices, one file per day).
Weekly close = last trading day of each week (Friday, or earlier if holiday).
RS = sector / Nifty 50; RS-Ratio = 100*RS/SMA(RS,8); RS-Momentum = 100*RSR/SMA(RSR,4).
Output: PNG + caption to Telegram (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID).
Educational analysis only - not a recommendation.
"""
import csv, datetime as dt, json, os, subprocess, sys, time, uuid
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ARCHIVE = "https://nsearchives.nseindia.com/content/indices/"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"
OUT = "data"
STATE = os.path.join(OUT, "sector_rrg_state.json")
PNG = os.path.join(OUT, "sector_rrg_latest.png")
WEEKS = 30          # weekly closes fetched
SMA_RS, SMA_MOM, TAIL = 8, 4, 6
BENCH = "NIFTY 50"
SECTORS = {          # label -> NSE index name (upper case)
    "Bank": "NIFTY BANK", "FinServ": "NIFTY FINANCIAL SERVICES", "IT": "NIFTY IT",
    "Pharma": "NIFTY PHARMA", "Auto": "NIFTY AUTO", "FMCG": "NIFTY FMCG",
    "Metal": "NIFTY METAL", "Realty": "NIFTY REALTY", "Energy": "NIFTY ENERGY",
    "Media": "NIFTY MEDIA", "PSU Bank": "NIFTY PSU BANK", "Pvt Bank": "NIFTY PRIVATE BANK",
    "Cons Dur": "NIFTY CONSUMER DURABLES", "Oil&Gas": "NIFTY OIL & GAS",
    "Healthcare": "NIFTY HEALTHCARE INDEX",
}


def log(*a):
    print("[rrg]", *a, flush=True)


def fetch_day(d):
    """dict index_name_upper -> close for date d, or None (holiday / not published)."""
    fn = f"ind_close_all_{d:%d%m%Y}.csv"
    p = f"/tmp/{fn}"
    for _ in range(3):
        subprocess.run(["curl", "-s", "-m", "30", "-o", p, "-A", UA,
                        "-H", "Referer: https://www.nseindia.com/", ARCHIVE + fn],
                       capture_output=True, timeout=45)
        if os.path.exists(p) and os.path.getsize(p) > 500:
            try:
                out = {}
                with open(p, newline="", encoding="utf-8", errors="ignore") as f:
                    for r in csv.DictReader(f):
                        name = (r.get("Index Name") or "").strip().upper()
                        val = (r.get("Closing Index Value") or "").replace(",", "").strip()
                        if name and val not in ("", "-"):
                            out[name] = float(val)
                if BENCH in out:
                    return out
            except Exception as e:
                log("parse fail", fn, e)
            os.remove(p)
        time.sleep(1)
    return None


def weekly_closes(end):
    """Last trading day of each of the last WEEKS weeks, oldest first."""
    fri = end - dt.timedelta(days=(end.weekday() - 4) % 7)   # latest Friday <= end
    series = []
    for w in range(WEEKS):
        d0 = fri - dt.timedelta(weeks=w)
        got = None
        for back in range(0, 5):                      # Fri, Thu, Wed, ...
            d = d0 - dt.timedelta(days=back)
            if d > end:
                continue
            got = fetch_day(d)
            if got:
                series.append((d, got))
                break
        if not got:
            log("no data for week of", d0)
    series.sort(key=lambda x: x[0])
    return series


def sma(x, n):
    return np.array([x[i - n + 1:i + 1].mean() for i in range(n - 1, len(x))])


def compute(series):
    bench = np.array([s[1][BENCH] for s in series])
    res = {}
    for label, nse in SECTORS.items():
        if not all(nse in s[1] for s in series):
            log("skip (missing in some weeks):", label)
            continue
        rs = np.array([s[1][nse] for s in series]) / bench
        rsr = 100 * rs[SMA_RS - 1:] / sma(rs, SMA_RS)
        mom = 100 * rsr[SMA_MOM - 1:] / sma(rsr, SMA_MOM)
        rsr = rsr[SMA_MOM - 1:]
        n = min(TAIL, len(mom))
        res[label] = (rsr[-n:], mom[-n:])
    return res


def quadrant(x, y):
    if x >= 100:
        return "Leading" if y >= 100 else "Weakening"
    return "Improving" if y >= 100 else "Lagging"


def draw(res, date):
    fig, ax = plt.subplots(figsize=(11, 8.5))
    allx = np.concatenate([v[0] for v in res.values()])
    ally = np.concatenate([v[1] for v in res.values()])
    xl = max(abs(allx - 100).max(), 1) * 1.2
    yl = max(abs(ally - 100).max(), 1) * 1.2
    ax.axhspan(100, 100 + yl, xmin=.5, color="#c8f0c8", alpha=.6)
    ax.axhspan(100 - yl, 100, xmin=.5, color="#fff3c0", alpha=.6)
    ax.axhspan(100 - yl, 100, xmax=.5, color="#f6c8c8", alpha=.6)
    ax.axhspan(100, 100 + yl, xmax=.5, color="#c8dcf6", alpha=.6)
    ax.axhline(100, color="k", lw=.8)
    ax.axvline(100, color="k", lw=.8)
    ax.set_xlim(100 - xl, 100 + xl)
    ax.set_ylim(100 - yl, 100 + yl)
    for t, (x, y, c) in {"LEADING": (.98, .97, "g"), "WEAKENING": (.98, .03, "#b8860b"),
                         "LAGGING": (.02, .03, "r"), "IMPROVING": (.02, .97, "b")}.items():
        ax.text(x, y, t, transform=ax.transAxes, ha="right" if x > .5 else "left",
                va="top" if y > .5 else "bottom", color=c, fontsize=13, fontweight="bold", alpha=.8)
    cmap = plt.get_cmap("tab20")
    for i, (k, (x, y)) in enumerate(res.items()):
        c = cmap(i % 20)
        ax.plot(x, y, "-", color=c, lw=1.5, alpha=.8)
        ax.scatter(x[:-1], y[:-1], s=12, color=c)
        ax.scatter(x[-1], y[-1], s=100, color=c, edgecolor="k", zorder=5)
        ax.annotate(k, (x[-1], y[-1]), xytext=(6, 5), textcoords="offset points",
                    fontsize=10, fontweight="bold", color=c)
    ax.set_xlabel("RS-Ratio (sector vs NIFTY 50)")
    ax.set_ylabel("RS-Momentum")
    ax.set_title(f"SKT Sector Rotation (Weekly) - week ending {date:%d %b %Y}\n"
                 f"tail = last {TAIL} weeks | big dot = latest", fontsize=12)
    fig.text(.5, .01, "Educational analysis only - not a buy/sell recommendation. "
             "SKT Investments, SEBI RA INH000029494", ha="center", fontsize=8)
    plt.tight_layout(rect=(0, .02, 1, 1))
    os.makedirs(OUT, exist_ok=True)
    plt.savefig(PNG, dpi=120)
    plt.close(fig)


def caption(res, date):
    q = {"Leading": [], "Improving": [], "Weakening": [], "Lagging": []}
    for k, (x, y) in res.items():
        q[quadrant(x[-1], y[-1])].append(k)
    lines = [f"<b>Sector Rotation (Weekly) - {date:%d %b %Y}</b>"]
    for name in ("Leading", "Improving", "Weakening", "Lagging"):
        lines.append(f"<b>{name}:</b> {', '.join(q[name]) or '-'}")
    lines.append("")
    lines.append("<i>Educational sector-strength analysis vs NIFTY 50. Not a buy/sell "
                 "recommendation. Past performance is not indicative of future results.</i>")
    lines.append("SKT Investments | SEBI RA INH000029494")
    return "\n".join(lines)


def send_photo(png, cap):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        log("Telegram secrets not set -> skipping send")
        return False
    import urllib.request
    b = uuid.uuid4().hex
    body = b""
    for k, v in (("chat_id", chat), ("caption", cap), ("parse_mode", "HTML")):
        body += (f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n').encode()
    body += (f'--{b}\r\nContent-Disposition: form-data; name="photo"; filename="rrg.png"\r\n'
             f'Content-Type: image/png\r\n\r\n').encode() + open(png, "rb").read() + b"\r\n"
    body += f"--{b}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendPhoto", body,
                                 {"Content-Type": f"multipart/form-data; boundary={b}"})
    try:
        urllib.request.urlopen(req, timeout=60)
        return True
    except Exception as e:
        log("telegram error", e)
        return False


def main():
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date()
    series = weekly_closes(today)
    log("weeks fetched:", len(series))
    if len(series) < SMA_RS + SMA_MOM + 2:
        log("not enough data; abort")
        sys.exit(1)
    date = series[-1][0]
    state = json.load(open(STATE)) if os.path.exists(STATE) else {}
    force = os.environ.get("FORCE", "false").lower() == "true"
    if state.get("sent_week") == date.isoformat() and not force:
        log("already sent for", date)
        return
    res = compute(series)
    draw(res, date)
    for k, (x, y) in res.items():
        log(k, round(x[-1], 1), round(y[-1], 1), quadrant(x[-1], y[-1]))
    if send_photo(PNG, caption(res, date)):
        json.dump({"sent_week": date.isoformat()}, open(STATE, "w"))
        log("sent")
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()
