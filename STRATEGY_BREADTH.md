# SKT Nifty50 HA-BB Intraday Strategy  (paper / demo phase)

Nothing here is a recommendation. Research + personal-trading system only.

Redesigned 15-Dec-2026 (replaces the old sector/ADR version below the line).

## 1. Direction (9:30, ek hi check — koi polling/band nahi)
- Nifty 50 ke sab stocks ka % change dekho (Dhan live quotes se).
- Gainers count > Losers count -> LONG (buy-only) day.
- Warna aaj NO TRADE.

## 2. Stock selection (9:30 waqt)
- Nifty 50 ke stocks me se pChange > 0 aur <= +5.0% waale.
- Sabse zyada badhe hue (top gainers) upar.
- Top 2-3 stocks tak (max 3 open trades, sab LONG).

## 3. Entry (1-min timeframe, Heikin Ashi + Bollinger Band 20,2 HA close par)
- Candle A: HA candle RED (close < open) jiska HA low ya HA close lower
  Bollinger Band ko cross kar jaye (pichli candle band ke bahar nahi thi).
- Candle B (agli candle): HA candle GREEN (close > open) jiska HA low aur HA
  open lower band ko touch na kare.
- A aur B dono ban jaayein to entry confirm — B ke CLOSE (real price) par buy.
- Agar B is condition par fit nahi baithi, A invalid ho jaata hai; wahi candle
  khud nayi A ban sakti hai agar uski apni red+cross-below condition poori ho.
- Bollinger Band 20-period ka hone se pehli ~20 candles (1-min = ~20 minute)
  tak band form nahi hota, is waqt koi signal nahi aata.

## 4. SL, Targets
- SL = swing low = candle A aur candle B, in dono ke real LOW me se jo kam ho.
- Risk = Entry - SL.
- Target 1 = Entry + 2 x Risk (1:2) -> aadha qty exit, SL cost-to-cost
  (entry price) pe shift.
- Target 2 = Entry + 3 x Risk (1:3) -> baaki qty exit.
- SL hit (pehle target se pehle) -> poora exit.
- SL hit (target 1 ke baad, ab cost pe) -> breakeven exit.
- 15:15 IST -> jo bacha hai sab market pe exit.

## 5. Quantity
- Risk per trade = Rs 2500 (fixed)
- Qty = floor(2500 / risk per share), minimum 2 (half exit ke liye even number)
- Agar qty < 2 aaye -> trade skip (SL bahut bada hai)
- Product: MIS (intraday cash equity)

## 6. Demo phase (abhi)
- Koi real order NAHI. Sab paper.
- Rozana Telegram pe: 9:30 ka direction + chune hue stocks (ya NO TRADE),
  phir har entry / target1 / target2 / SL / exit ka alert.
- Din ke end me PnL summary + data/paper_trades.csv me log.

## Data source
| Cheez | Source |
|---|---|
| Nifty 50 constituents | `nsearchives.nseindia.com/content/indices/ind_nifty50list.csv` |
| Live LTP / prev close / % change | Dhan `POST /v2/marketfeed/quote` |
| 1-min OHLCV | Dhan `POST /v2/charts/intraday` (interval "1") |

Dhan marketfeed quote ke liye `DHAN_ACCESS_TOKEN` **aur** `DHAN_CLIENT_ID`
dono secrets chahiye. Client id na ho to run skip hota hai aur Telegram pe
wajah aa jaati hai.

---

## History (pre 15-Dec-2026 version, ab use nahi ho raha)

Pehle ye strategy 9:20-10:00 NIFTY 500 ADR band (ADR<0.80 SHORT, >1.25 LONG),
us waqt ke top/worst sector, aur us sector ke F&O stocks par thi — 5-min
counter-colour low-volume candle entry, SL = signal candle ka opposite end,
10 EMA trailing exit ke saath. Pura detail git history me hai.
