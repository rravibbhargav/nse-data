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


QCOL = {"Leading": "#1e8e3e", "Improving": "#1a5fd0", "Weakening": "#d98a00", "Lagging": "#d93025"}
QBG = {"Leading": "#e3f5e6", "Improving": "#e3edfb", "Weakening": "#fdf1d6", "Lagging": "#fbe4e2"}
QSUB = {"Leading": "Strong and getting stronger", "Improving": "Weak but picking up",
        "Weakening": "Strong but losing steam", "Lagging": "Weak and getting weaker"}
SHOW = 2            # points drawn per sector (this week + last week -> one clean arrow)


def draw(res, date):
    from matplotlib.patches import FancyBboxPatch
    try:
        from adjustText import adjust_text
    except Exception:
        adjust_text = None
    fig = plt.figure(figsize=(10, 13.2), facecolor="white")
    gs = fig.add_gridspec(2, 1, height_ratios=[8.2, 4.2], hspace=0.14,
                          left=.07, right=.97, top=.90, bottom=.045)
    ax = fig.add_subplot(gs[0])
    pts = {k: (x[-SHOW:], y[-SHOW:]) for k, (x, y) in res.items()}
    allx = np.concatenate([v[0] for v in pts.values()])
    ally = np.concatenate([v[1] for v in pts.values()])
    xl = max(abs(allx - 100).max(), 1.5) * 1.3
    yl = max(abs(ally - 100).max(), 1.5) * 1.55
    X0, X1, Y0, Y1 = 100 - xl, 100 + xl, 100 - yl, 100 + yl
    ax.set_xlim(X0, X1)
    ax.set_ylim(Y0, Y1)
    ax.fill_between([100, X1], 100, Y1, color=QBG["Leading"], zorder=0)
    ax.fill_between([X0, 100], 100, Y1, color=QBG["Improving"], zorder=0)
    ax.fill_between([100, X1], Y0, 100, color=QBG["Weakening"], zorder=0)
    ax.fill_between([X0, 100], Y0, 100, color=QBG["Lagging"], zorder=0)
    ax.axhline(100, color="#555", lw=1)
    ax.axvline(100, color="#555", lw=1)
    for name, (fx, fy, ha, va) in {"Leading": (.98, .985, "right", "top"),
                                   "Improving": (.02, .985, "left", "top"),
                                   "Weakening": (.98, .015, "right", "bottom"),
                                   "Lagging": (.02, .015, "left", "bottom")}.items():
        ax.text(fx, fy, name.upper(), transform=ax.transAxes, ha=ha, va=va,
                color=QCOL[name], fontsize=17, fontweight="bold", alpha=.9)
        ax.text(fx, fy + (-.04 if va == "top" else .04), QSUB[name], transform=ax.transAxes,
                ha=ha, va=va, color=QCOL[name], fontsize=10, alpha=.85)
    texts = []
    for k, (x, y) in pts.items():
        col = QCOL[quadrant(x[-1], y[-1])]
        ax.scatter(x[:-1], y[:-1], s=28, color=col, alpha=.35, zorder=3)
        ax.annotate("", xy=(x[-1], y[-1]), xytext=(x[-2], y[-2]), zorder=3,
                    arrowprops=dict(arrowstyle="-|>", color=col, lw=1.8, alpha=.85,
                                    shrinkA=0, shrinkB=5, mutation_scale=14))
        ax.scatter(x[-1], y[-1], s=150, color=col, edgecolor="white", linewidth=1.8, zorder=5)
        t = ax.text(x[-1], y[-1], k, fontsize=12, fontweight="bold", color="#222", zorder=6,
                    bbox=dict(boxstyle="round,pad=0.18", fc="white", ec=col, lw=1, alpha=.92))
        texts.append(t)
    if adjust_text:
        adjust_text(texts, ax=ax, x=allx[-len(pts):] if False else [p[0][-1] for p in pts.values()],
                    y=[p[1][-1] for p in pts.values()],
                    arrowprops=dict(arrowstyle="-", color="#777", lw=.7),
                    expand=(1.3, 1.5), force_text=(0.5, 0.8), force_static=(0.3, 0.5))
    else:
        for t in texts:
            t.set_position((t.get_position()[0] + xl * .02, t.get_position()[1] + yl * .025))
    ax.set_xlabel("RS-Ratio  (right = stronger than NIFTY 50, left = weaker)", fontsize=11)
    ax.set_ylabel("RS-Momentum  (up = gaining speed, down = losing speed)", fontsize=11)
    ax.tick_params(labelsize=10)
    ax.grid(True, color="white", lw=.8, alpha=.7, zorder=1)
    for sp in ax.spines.values():
        sp.set_color("#999")
    fig.text(.5, .955, "SKT Sector Rotation  |  Weekly", ha="center", fontsize=21, fontweight="bold")
    fig.text(.5, .925, f"Week ending {date:%d %b %Y}   |   big dot = this week, arrow = move since last week", ha="center", fontsize=11, color="#444")
    # bottom panel: sector list per quadrant
    bx = fig.add_subplot(gs[1])
    bx.set_xlim(0, 2)
    bx.set_ylim(0, 2)
    bx.axis("off")
    groups = {q: [] for q in QCOL}
    for k, (x, y) in res.items():
        q = quadrant(x[-1], y[-1])
        prev = quadrant(x[-2], y[-2]) if len(x) > 1 else q
        groups[q].append((x[-1], k, prev))
    cells = {"Leading": (1, 1), "Improving": (0, 1), "Weakening": (1, 0), "Lagging": (0, 0)}
    for q, (cx, cy) in cells.items():
        x0, y0, w, h = cx + .02, cy + .03, .96, .94
        bx.add_patch(FancyBboxPatch((x0, y0), w, h, boxstyle="round,pad=0,rounding_size=.04",
                                    fc=QBG[q], ec=QCOL[q], lw=1.6))
        bx.text(x0 + .04, y0 + h - .06, q.upper(), color=QCOL[q], fontsize=14,
                fontweight="bold", va="top")
        items = sorted(groups[q], reverse=True)
        if not items:
            bx.text(x0 + .04, y0 + h - .30, "none", fontsize=12, color="#666", va="top")
        for i, (rx, k, prev) in enumerate(items[:6]):
            moved = f"   (from {prev})" if prev != q else ""
            bx.text(x0 + .04, y0 + h - .27 - i * .125, k, fontsize=12.5, fontweight="bold",
                    color="#222", va="top")
            if moved:
                bx.text(x0 + .40, y0 + h - .275 - i * .125, moved.strip(), fontsize=9.5,
                        color=QCOL[q], va="top", style="italic")
    fig.text(.5, .015, "Educational analysis only - not a buy/sell recommendation. Past performance is "
             "not indicative of future results.\nSKT Investments  |  SEBI RA INH000029494",
             ha="center", fontsize=9, color="#444")
    os.makedirs(OUT, exist_ok=True)
    plt.savefig(PNG, dpi=110, facecolor="white")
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
    # Quadrants for this week, read by the Call momentum screener (call_screener.py)
    try:
        json.dump({"week": date.isoformat(),
                   "quadrants": {k: quadrant(x[-1], y[-1]) for k, (x, y) in res.items()}},
                  open(os.path.join(OUT, "sector_rrg_quadrants.json"), "w"), indent=1)
    except Exception as e:
        log("quadrant save fail", e)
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
