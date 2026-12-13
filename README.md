# MEXC SMC Scalper

An experimental, single-process Python bot for MEXC USDT perpetuals. It streams closed
candles, order-book snapshots, and trades; evaluates a rule-based Smart Money Concepts
(SMC) setup; applies an optional AI confirmation; then runs every entry through a strict
risk manager. Paper execution is the default. Live order submission is guarded and should
only be considered after extended paper operation.

There is no profit guarantee. Leveraged crypto futures can lose all of the capital in an
account. This software is experimental, may contain defects, and is not financial advice.

## Install

Python 3.11 or newer is required. From this directory, install the allowed dependencies:

```powershell
python -m pip install -r requirements.txt
```

The optional Anthropic SDK is imported only when AI confirmation is enabled. Copy
`.env.example` to `.env` and fill in only the keys needed for the selected mode. Keep
withdrawal permission disabled on exchange keys and enable MEXC IP whitelisting. `.env` is
ignored by Git.

Edit `config.yaml` to select symbols, timeframes, fees, leverage cap, risk limits, and
optional AI settings. The default is `paper`, five MEXC USDT perpetual symbols, isolated margin,
and a five-times leverage cap. Check current MEXC fees and contract specifications before
using the results; configured fee assumptions are not fetched automatically.

## Run

Paper mode connects to public MEXC market data, persists its simulated account to
`scalper.db`, and starts a local browser dashboard:

```powershell
python main.py --mode paper
```

Open the `http://127.0.0.1:8765` URL printed in the terminal. Pages include Overview,
Charts, Trade plan & scan, and News & guide. The dashboard uses a white background, dark text,
and red/green candles and volume. Configured pairs appear as quick buttons above the pages.
Charts append the in-progress live candle and move its OHLC, price line, high/low labels, and
provisional buyer/seller pressure as MEXC kline/trade updates arrive; the panel refreshes twice
per second. Confirmed levels are derived from closed candles. Strategy decisions still wait for
the configured entry candle to close. Charts cover configured 1m, 5m, 15m, 1h, 4h, and 1d
timeframes, with toggles for EMA 20/50/200, session VWAP, Bollinger bands, confirmed swings,
projected swing trendlines, BOS/CHoCH labels, order blocks, fair-value gaps, equal-high/low
liquidity, sweep markers, equilibrium, Fibonacci retracements, and accepted entry/stop/target
levels. The selected chart uses the page width; use **Full page chart** (or Esc to exit), scroll
over a chart to zoom candles, and double-click to reset its zoom. Hover shows OHLCV and indicator
values. Overlay names and prices are placed in a separate strip beside the candles. The Charts
page starts with the configured pairs and lets you add/remove pair and timeframe combinations,
up to 12 charts; each chart title shows its pair and timeframe. The scanner checks the five configured MEXC
USDT perpetuals (BTC, ETH, SOL, XRP, DOGE); add supported pairs to `exchange.symbols` to monitor
more with the MEXC strategy. For chart browsing, the Charts page also has searchable catalogs for
all currently tradable Binance Spot, USDⓈ-M Futures, and COIN-M Futures symbols. Add up to 12
read-only external charts; candle history loads only for selected charts and only those charts
open a live stream. These extra charts do not produce the MEXC strategy signal or place trades.
On Windows, `pip install -r requirements.txt`, open and sign in to your broker's MT5 desktop
terminal, then choose **MT5 broker symbols** and refresh the list. This shows the symbols that
broker provides to that logged-in terminal; it does not mean every broker lists every Forex pair.
The app cannot read a separate phone app. The data feed and dashboard update continuously; strategy decisions are
evaluated after closed entry candles, so a signal cannot be promised before the next candle starts.
AI confirmation is disabled by default and,
when enabled, can only confirm or reject a rule signal. Entry/SL/TP and the gross target-distance
estimate are not a profit guarantee and that estimate excludes fees/slippage. The dashboard also
shows open positions, risk state, and RSS headlines. The server binds to localhost. RSS headlines
refresh every minute by default; source outages do not stop market monitoring and headlines
never create or change a trade.

Use `--dashboard terminal` for the Rich terminal view, or `--no-dashboard` for plain logs.
Stop with Ctrl+C or create a `STOP` file in the working directory; shutdown closes paper
positions using the latest available mark.

Backtest mode downloads and caches closed candles, writes trades/equity CSVs, prints
metrics, and runs a chronological 70/30 walk-forward split:

```powershell
python main.py --mode backtest --symbol BTC/USDT:USDT --from 2026-01-01 --to 2026-03-31
```

Dates are inclusive UTC calendar dates. Data and reports are written under `data/`, which is
ignored by Git. MEXC historical OHLCV does not include historical order books or trade flow;
without a supplied microstructure provider the SMC engine rejects entries for unavailable
order-book/CVD confirmation. Such a replay is useful for checking the pipeline and rejection
reasons, but it is not a complete strategy performance estimate.

Live mode is deliberately difficult to enable. It requires all of the following:

1. Run `--mode live` explicitly.
2. Set `mode_defaults.live_confirmed: true` in `config.yaml`.
3. Set `MEXC_API_KEY` and `MEXC_API_SECRET` in `.env` or the process environment.
4. Use an interactive terminal and type exactly `I UNDERSTAND THE RISK`.

The live executor caps leverage, sets configured margin mode, checks exchange precision and
minimums, uses client IDs for retries, and attaches a reduce-only stop before its target.
If protection cannot be attached after an entry fill, it attempts an emergency reduce-only
close. A STOP or shutdown closes bot-managed positions while their exchange stops remain
active until the market close fills. Live execution is not part of development smoke tests.

## Architecture

```mermaid
flowchart LR
  MEXC[MEXC REST and WebSocket] --> Feed[DataFeed: closed candles, book, trades]
  Feed --> SMC[SMC Engine and indicators]
  SMC --> AI[Optional AI confirmation]
  AI --> Risk[RiskManager: sizing and hard limits]
  Risk --> Executor[PaperExecutor or guarded LiveExecutor]
  Executor --> DB[(SQLite WAL)]
  SMC --> DB
  Risk --> DB
  Feed --> Browser[Local aiohttp and WebSocket dashboard]
  News[RSS headlines] --> Browser
  Feed --> Dashboard[Optional Rich terminal dashboard]
  Backtest[Historical OHLCV] --> SMC
  Backtest --> Risk
  Backtest --> Executor
```

## SMC rules in this implementation

- **Swings and structure:** a swing is confirmed only after the configured number of candles
  closes to its right. HH/HL implies bullish structure; LH/LL implies bearish structure.
  Breaks require a close beyond the confirmed swing, so wicks alone do not produce BOS/CHoCH.
- **Order blocks:** the most recent opposite-colour candle before a displacement/BOS is a
  wick-inclusive zone. Its state progresses through fresh, tested, mitigated, and expired;
  only fresh or tested zones can qualify.
- **Fair value gaps:** bullish and bearish gaps use the three-candle high/low rule. Gaps below
  the configured ATR fraction are ignored and only a retested, unfilled gap can qualify.
- **Liquidity:** confirmed swing points within 0.1 ATR can form equal-high/low pools. A sweep
  crosses a pool with a wick and closes back inside it.
- **Premium/discount:** the last confirmed swing range is split at equilibrium (50%). Longs
  require discount and shorts require premium. Kill zones use UTC windows from configuration.
- **Higher timeframes and scoring:** bearish higher-timeframe bias rejects longs and bullish
  bias rejects shorts. A weighted 0–100 score combines alignment, structure, zone quality,
  gap confluence, sweeps, location, kill zone, momentum, and microstructure. All configured
  weights must total 100.
- **Entry and protection:** the default is a limit at a qualifying zone midpoint. Stops sit
  beyond the zone or recent sweep extreme with an ATR buffer; targets use the nearest opposing
  confirmed swing/liquidity. Signals below the configured reward/risk minimum are rejected.
- **Microstructure:** top-level book imbalance, spread, and signed trade volume over a rolling
  time window are checked. Missing book or CVD values fail closed and prevent an entry.

## Checks

Run the suite from this directory:

```powershell
python -m pytest -q
```

The tests use deterministic synthetic candles and mocked exchange calls. They do not place
orders. The real public MEXC data smoke and three-month replay require network access to
`api.mexc.com`; see `ASSUMPTIONS.md` for environment-specific limitations.

## Recommended path

Run a backtest with reliable market data, then paper trade for at least two weeks while
checking the feed, fills, costs, and restart behavior. Consider live mode only after those
checks, with the smallest allowed position, withdrawal-disabled/IP-whitelisted keys, and the
`STOP` kill switch ready. No stage removes the risk of loss.
#   C r y p t o - M a r k e t - A n a l y s i s - D e s k  
 