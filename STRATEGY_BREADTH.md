# SKT Intraday Breadth-Sector Strategy  (paper / demo phase)

Nothing here is a recommendation. Research + personal-trading system only.

## 1. Direction (9:20 se har 5 min check, 10:00 tak)
- NIFTY 500 ka advance/decline har 5 min pe dekho: 9:20, 9:25, 9:30 ... 10:00
- ADR = advances / declines
- ADR < 0.80  -> SHORT day, direction confirm
- ADR > 1.25  -> LONG day, direction confirm
- 0.80 se 1.25 ke beech -> reading "real" nahi, agle 5 min pe phir check
- 10:00 tak band ke bahar na nikle -> aaj NO TRADE
- Jis waqt confirm hui, usi waqt sector aur stock chune jaate hain. Us waqt se
  pehle band hui candles sirf volume history me ginti hain, unpe order nahi banta.


## 2. Sector (direction confirm hone ke waqt)
- Saare NSE sectoral indices ka % change (equal-weighted: index ke
  constituents ke % change ka average).
- LONG day  -> sabse top performer sector
- SHORT day -> sabse jyada gira hua sector

## 3. Stock selection (direction confirm hone ke waqt)
Us sector ke constituents me se:
- sirf F&O (SECURITIES IN F&O list) stocks
- LONG day : pChange > 0 aur pChange <= +5.0%
- SHORT day: pChange < 0 aur pChange >= -5.0%
- Ranking: direction ke saath sabse strong (LONG me sabse jyada badha hua <=5%,
  SHORT me sabse jyada gira hua >=-5%)
- Top 3 stocks tak (max 3 open trades, sab ek hi direction me)

## 4. Entry (5-min timeframe, 9:30 ke baad)
- 9:15, 9:20, 9:25 ke 3 candles me trade NAHI, par unka volume note hota hai.
- Har complete 5-min candle ka volume track hota hai.
- SHORT entry signal: ek GREEN candle (close > open) bane jiska volume
  aaj ke sabhi pehle 5-min candles ke volume me se sabse kam volume se BHI KAM ho.
- LONG entry signal: ek RED candle (close < open) same volume condition ke saath.
- Order: SHORT -> signal candle ke LOW pe sell stop, SL = signal candle ka HIGH
         LONG  -> signal candle ke HIGH pe buy stop, SL = signal candle ka LOW
- Order ki koi time limit nahi. Wo tab tak live rehta hai jab tak koi candle
  signal candle ke ulte sire ke paar CLOSE na kar de:
  - SHORT: koi candle signal candle ke HIGH ke upar close kare -> setup invalid, cancel
  - LONG : koi candle signal candle ke LOW ke neeche close kare -> setup invalid, cancel
  (sirf high/low ko touch karna cancel nahi hai; CLOSE paar hona zaroori hai)
- Beech me koi candle khud naya valid setup ban jaye (SHORT me green + volume aaj ke
  sabhi pehle candles ke minimum se bhi kam) -> purana order cancel, order us naye
  candle pe SHIFT (naya entry/SL/qty)
- Min-volume har candle ke saath update hota rehta hai, isliye har naye signal ka
  volume pehle wale signal candle se bhi kam hona chahiye.
- Ek stock me ek hi trade per day.

## 5. Quantity
- Risk per trade = Rs 2500 (fixed)
- Risk per share = |SL - Entry|
- Qty = floor(2500 / risk per share), minimum 2 (half exit ke liye even number)
- Agar qty < 2 aaye -> trade skip (SL bahut bada hai)
- Product: MIS (intraday cash equity)

## 6. Exit
1. Target 1 = 1:2 (Entry +/- 2 x risk) -> aadha qty exit, aur SL ko cost-to-cost
   (entry price) pe shift.
2. Baaki qty ka trail: jab 5-min candle 10 EMA ke
   - SHORT me OOPAR close kare -> full exit
   - LONG me NEECHE close kare -> full exit
   (10 EMA 5-min close pe, pichle din ka data seed karke)
3. SL hit -> exit (pehle target ke baad SL = cost, i.e. breakeven).
4. 15:15 IST -> jo bacha hai sab market pe exit.

## 7. Demo phase (abhi)
- Koi real order NAHI. Sab paper.
- Rozana Telegram pe: 9:25 ka direction + sector + chune hue stocks,
  phir har entry / target1 / SL / exit ka alert.
- Din ke end me PnL summary + data/paper_trades.csv me log.
- Charges assumption (cash MIS, delivery nahi): brokerage Rs 20/order ya 0.03%
  (jo kam ho) + STT 0.025% sell side + exchange 0.00297% + GST 18% + stamp 0.003% buy.
- 20-30 trading din ke baad stats dekhenge: win%, avg R, max DD. Tab decide
  karenge ki real paisa lagana hai ya rule tweak karna hai.

## Data source (Nov 2026)
`www.nseindia.com/api/*` GitHub Actions runners (Azure/US IP) se block hai,
isliye engine wahan se kuch nahi leta:

| Cheez | Source |
|---|---|
| Index constituents (NIFTY 500 + 14 sector) | `nsearchives.nseindia.com/content/indices/*.csv` |
| F&O underlyings | `nsearchives.nseindia.com/content/fo/fo_mktlots.csv`, fallback `data/fno_symbols.txt` |
| Live LTP / prev close / % change | Dhan `POST /v2/marketfeed/quote` |
| 5-min OHLCV | Dhan `POST /v2/charts/intraday` |

Dhan marketfeed quote ke liye `DHAN_ACCESS_TOKEN` **aur** `DHAN_CLIENT_ID`
dono secrets chahiye. Client id na ho to run skip hota hai aur Telegram pe
wajah aa jaati hai.
