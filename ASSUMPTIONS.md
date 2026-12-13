# Assumptions and verification record

Decisions here are intentionally conservative. Exchange and model credentials are kept in
environment variables or `.env`; they are not written to config, the database, or logs.

## Behavior choices

| Area | Decision | Reason | Alternative |
|---|---|---|---|
| Candle timestamps | Store CCXT candle-open times as integer UTC milliseconds; a candle is usable only after its timeframe duration has elapsed. | Prevents forming-candle look-ahead. | Store close timestamps instead, which complicates CCXT pagination and deduplication. |
| Structure swings | Confirm a swing only after `swing_lookback` later candles exist; equal prices are not strict swing highs/lows. | Avoids repainting and ambiguous plateaus. | Use non-strict comparisons or a centered pivot. |
| Order-block zone | Use the full high-low wick range of the opposite-colour candle; only the latest relevant block is offered to later logic. | This is the prompt's wick-inclusive default and preserves invalidation wicks. | Use candle body only. |
| OB/FVG state | A touch makes a zone tested; a close through the full zone mitigates it; age beyond the configured maximum expires it. | Turns prose states into deterministic candle-close transitions. | Use intrabar partial mitigation or a different expiration clock. |
| SMC target | Choose the nearest opposing confirmed swing or equal-liquidity level that lies beyond entry; reject if none supports the configured RR. | Does not invent a target level. | Fixed-R multiple or external target. |
| Indicator readiness | Require every entry-timeframe value used by momentum/ATR to be finite; return `indicators_not_ready` during warm-up. | Avoids trading on NaN values. | Substitute neutral values for missing indicators. |
| Market-data freshness | Any successful candle, book, or trade update refreshes the symbol timestamp; no update past `stale_after_sec` is a hard rejection. | A disconnected or quiet feed must fail closed. | Track each stream separately and require all streams to be fresh. |
| Historical microstructure | Do not synthesize order-book/CVD data from OHLCV. The engine rejects entries when those live inputs are absent. | Synthetic flow would make results misleading. | Add archived order-book/trade data through a provider. |
| Paper market fills | Use ask for long entry and bid for short entry, with configured adverse slippage. Limits fill only after positive-volume trades move through the limit; a touch alone is insufficient. | Conservative and deterministic. | Mid-price fills or touch fills. |
| Paper candle exits | If a candle reaches both SL and TP, assume SL first. Funding is a simplified configured rate every eight hours. | Conservative fill ordering and explicit simplification. | Tick replay and exchange-specific funding history. |
| Risk amount | Include entry/stop fee and slippage estimates in position sizing, then enforce leverage and exchange limits after precision rounding. | Keeps effective planned loss near the configured risk amount. | Size only by stop distance. |
| Cooldown | After a loss-streak cooldown expires, reset the streak counter before allowing another order. | Makes cooldown a fresh evaluation window. | Keep the old streak until a winning trade. |
| Daily clock | Roll risk state at UTC midnight and use UTC kill-zone windows. | Matches the prompt's UTC rule. | Exchange-local day/session boundaries. |
| Exchange margin | Default to isolated; configure leverage and margin mode for long and short positions at startup. | Explicitly avoids inheriting account state. | Leave account settings unchanged. |
| Live protection | Attach the reduce-only stop first, then target. If stop attachment fails, attempt a reduce-only emergency market close. Reconciliation treats the exchange as source of truth and closes untracked exposure. | A bot-managed unprotected position is unacceptable. | Keep the position and retry protection (higher exposure risk). |
| Shutdown | Close bot-managed positions and only then cancel their protective triggers; if a close fails, keep protection orders active. | Retains exchange protection while a close is unresolved. | Cancel protection before attempting close. |
| Retry identifiers | Derive deterministic MEXC child IDs from a parent client ID and role, then search open normal/trigger orders before retrying. | Avoids duplicate order submissions on a transient request failure. | Random IDs on every retry. |
| Backtest higher timeframes | Resample only closed entry candles and include a trend/HTF bucket only after its close time. | Prevents partial higher-timeframe bars from leaking future data. | Use preloaded higher-timeframe series with an external alignment step. |
| Backtest fees | Use configured maker/taker bps and slippage; funding uses the paper simplified model. | Reuses the paper executor for replay. | Fetch historical fee and funding schedules. |
| Walk-forward | Use a chronological 70% train / 30% test split, with independent state, and report a warning when test return trails train by at least 25 percentage points. | Simple fixed baseline without tuning on the test range. | Rolling/anchored cross-validation. |
| Storage writes | Run SQLite work in `asyncio.to_thread`, because SQLite/SQLAlchemy are synchronous. | Avoids blocking the event loop. | Use a separate DB process or async database driver. |
| Dashboard symbols | The browser page receives all configured symbols and lets the user select one; the optional terminal dashboard coalesces to the latest symbol state. | Keeps browser switching available while preventing terminal display backlogs. | Render every configured market at once in both views. |
| Browser dashboard | Use a bundled vanilla-JavaScript page served by aiohttp on `127.0.0.1`; stream state over a WebSocket. | Keeps the process single-loop and avoids adding an unapproved UI framework; binding is local-only. | Rich terminal only or an externally hosted web service. |
| Browser charts | Draw up to 160 closed candles for each configured timeframe (default 1m/15m/1h) with EMA and volume overlays in Canvas. | Uses the same feed buffers the strategy sees; no external chart widget or extra dependency. | Load third-party charting packages. |
| News | Show publisher headlines and links from configured RSS/Atom feeds, refresh every five minutes, and never use headlines to approve trades. Keep the latest good cache if a source fails. | Avoids requiring a paid news API key and makes news informational only. | Add an authenticated news provider or sentiment model. |

## Installed API inspection

The implementation environment used Python 3.13.6 and the installed packages below. These
are verification notes for the installed version, not a promise about future releases.

- **ccxt 4.5.97 / ccxt.pro:** inspected `ccxt.pro.mexc` methods and `has` flags for
  `watch_ohlcv`, `watch_order_book`, `watch_trades`, `fetch_ohlcv`, `load_markets`,
  `create_order`, `fetch_order`, `fetch_open_orders`, `fetch_positions`, `fetch_balance`,
  `cancel_order`, `set_margin_mode`, and `set_leverage`.
- `mexc` uses `defaultType="swap"` for the configured unified symbols. Its installed precision
  mode was `TICK_SIZE`; amount/price precision are nevertheless taken from loaded market data
  and CCXT formatting helpers.
- Inspected installed `create_order` / `create_swap_order`: trigger orders use `triggerPrice`
  and `triggerDirection` (`ascending` or `descending`); `reduceOnly`, `externalOid`,
  `positionId`, and isolated-margin `leverage` are accepted in swap order params. The stop is
  submitted as a reduce-only trigger market order. Trigger listing/cancellation use
  `fetch_open_orders(..., params={"trigger": True})` and
  `cancel_order(id, symbol, {"trigger": True})`.
- Inspected MEXC's generated `order/external/{symbol}/{external_oid}` route and CCXT method
  `contractPrivateGetOrderExternalSymbolExternalOid`. Before a regular-order retry, the
  executor checks open orders and then queries this endpoint by deterministic `externalOid`,
  so a market order that filled before a timeout is not submitted a second time. Trigger
  retries search the trigger-order list by the same client ID. MEXC documents response code
  2040 as “Order does not exist”; only that response is treated as an absent retry target
  ([endpoint](https://www.mexc.co/api-docs/futures/account-and-trading-endpoints/get-order-by-external-id),
  [error codes](https://www.mexc.io/api-docs/futures/error-code)).
- Inspected installed `set_margin_mode` and `set_leverage`: the MEXC-specific parameters used
  are `leverage` plus `direction` for margin mode, and `openType` plus `positionType` for
  leverage setup.
- **Anthropic 2.20.0:** inspected `AsyncAnthropic(api_key=...)` and async
  `messages.create(model=..., max_tokens=..., system=..., messages=...)`. Import is lazy and
  the model is read from YAML. Client close is guarded by `getattr` in case the SDK shape
  changes.
- **pandas 3.1.1:** used `DataFrame.resample(..., origin="epoch", label="left", closed="left")`
  for deterministic higher-timeframe aggregation. No chained assignment is used.
- **Rich:** inspected `Live`, `Table`, and `Console` constructors used by the terminal display.
- **aiohttp:** inspected `Application`, `AppRunner`, `TCPSite`, `WebSocketResponse`, and
  local `TestServer` / `TestClient` APIs used by the loopback dashboard. The server binds to
  `127.0.0.1` and serves its HTML from the project; no external JavaScript assets are loaded.

## Validation limits in this environment

- `api.mexc.com` DNS resolution failed even for a public, unauthenticated one-minute OHLCV
  request. As a result, a live-data smoke, actual 3-month download/backtest, 10-minute
  network-backed paper session, and real disconnect/reconnect exercise could not be completed.
- The backtest pipeline and no-lookahead behavior were tested with deterministic synthetic
  candle fixtures. It does not claim a measured result on real MEXC market history.
- Live order behavior was only checked using local mocks and precision/dry-check validation;
  no real account calls or orders were sent.
- The 10-minute paper requirement remains a manual/network-dependent acceptance check. The
  automated tests exercise paper execution, persistence, and stop/target behavior, but not a
  10-minute public websocket run.
- RSS headlines are a convenience view, not a complete newswire. Each publisher controls its
  own feed cadence and availability; no headline sentiment is computed or used by the engine.
- Fees, slippage, funding, and historical microstructure availability need validation against
  the user's MEXC product/account and the chosen dataset before interpreting any backtest.
