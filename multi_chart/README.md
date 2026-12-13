# Signal Desk · multi-chart crypto dashboard

This is a separate, lightweight dashboard inside the existing `scalper` project. It uses
plain JavaScript and Canvas for charts, `aiohttp` for the local UI/WebSocket server, the
installed `ccxt.pro` Binance adapter for crypto, and Biquote's public indicative Forex feed.
It does not submit orders.

## Run on Windows PowerShell

From the project folder:

```powershell
cd C:\Users\muhammadfaheem\Documents\ChatGPT\crypto\scalper
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m multi_chart.server --port 8766
```

Open [http://127.0.0.1:8766](http://127.0.0.1:8766). Stop the server with `Ctrl+C`.

## Dashboard

- Starts with BTC/USDT 5m, ETH/USDT 15m, and SOL/USDT 1m when those pairs are listed.
- Choose Binance Spot crypto or the Biquote Forex catalogue, search all markets listed by
  those sources, and open up to 24 chart cards. Crypto includes active Binance Spot pairs across
  quote currencies; Forex offers the feed's listed pairs on 1m charts. Larger Forex intervals are
  not enabled for signals because the public feed's rolling history is shorter than the EMA200
  warmup required by the strategy.
  Chart cards label the feed that supplied their data.
- Each chart loads up to 500 completed candles plus the current forming candle. The confirmed
  indicator/decision history uses closed bars. A separate provisional preview intentionally
  includes the forming bar and is rescored once per second; it is excluded from signal history,
  outcomes, stats, and backtests.
- Click a chart or watchlist row for the larger chart, confirmed next-candle decision, reasons, recent
  outcomes, per-chart stats, and backtest.
- Zoom with the mouse wheel or `+` / `−`, drag to pan, and hover a candle to read OHLCV.
  Chart tools include horizontal levels, trend lines, zone boxes, Fibonacci retracements,
  and manual long/short sketches. Enter custom Entry/SL/TP prices in the form; drawings save
  in browser storage by chart and do not place exchange orders.
- The main box below each chart shows the confirmed decision for the next candle, its exact
  symbol/timeframe and Entry/SL/TP. The separate live preview is rescored every second from that
  same chart's forming candle and can flip before close. Confirmed decisions are stored once at
  close; previews are excluded from outcomes, stats, alerts, and backtests.
- A BUY/SELL rule score is a weighted checklist score out of 100, **not** a calibrated
  probability or win-rate forecast. Decisions apply to only the immediately following candle;
  old decisions remain in SQLite history but are marked closed after that window.
- Entries require at least 70/100, aligned local and higher-timeframe EMA trends, and a valid
  plan with at least 1:2 reward/risk. Stops and targets use confirmed OB/sweep and liquidity
  levels. WAIT includes the failed checks.
- Outcomes use TP, SL, or expiry after 12 bars. If one candle touches both stop and target,
  the result is counted as a stop. Win rate is completed TP outcomes divided by completed
  TP/SL/expiry outcomes. Average R is based on realized trade results.
- Backtest reuses the same signal rules, checks fills at the next bar's open, skips gaps that
  make risk/reward less than 1:2, and includes configurable two-sided fees and slippage. Its
  default input is at most 500 recent closed candles, 0.10% fee per side, and 5 bps slippage
  per side. Results are historical simulations, not live profit projections.
- The signal database is `multi_chart.db` in the project root. Selected charts and signal
  outcomes persist across restarts. Browser sound and notification alerts are optional.
- Crypto uses Binance Spot candles; Forex uses Biquote's indicative OHLC feed, not the user's
  broker feed. Forex quotes can differ from the prices on an external broker. The Biquote free
  feed has no service-level guarantee and may be stale when Forex markets are closed; in that
  case the chart is marked stale and the preview returns WAIT. Forex candles are polled about once
  per second through the public REST endpoint and can lag or be unavailable; the 1m Forex selector is the only one
  enabled with the observed history depth needed by EMA200 plus 5m confirmation. Macro links open the publisher's
  CPI/economic calendar and do not affect signal rules.

## Checks

```powershell
python -m pytest -q -p no:cacheprovider tests/test_multi_chart_feed.py tests/test_multi_chart_indicators.py tests/test_multi_chart_signals.py tests/test_multi_chart_storage.py tests/test_multi_chart_backtest.py
node --test multi_chart/tests/*.test.js
```

This dashboard uses public Binance Spot and Biquote Forex feeds. Network restrictions, regional
access rules, provider outages, and rate limits can prevent live startup or interrupt updates.
Crypto reconnects with exponential backoff; Forex polling retries and stale data is marked. Live
signal quality is not established by the unit tests; backtest and paper-trade results do not
remove trading risk. The setup score is rule-based analysis, not an AI guarantee or a promise of
profit.
