# MEXC SMC Scalper

**AI-Assisted Smart Money Concepts Trading Engine for MEXC USDT Perpetual Futures**

An experimental, event-driven Python trading system designed to analyze cryptocurrency markets using Smart Money Concepts (SMC), market microstructure, multi-timeframe analysis, and optional AI-assisted signal validation.

The engine combines real-time market data, technical indicators, liquidity analysis, order-book intelligence, trade-flow confirmation, and strict risk management into a unified trading pipeline.

Paper trading is enabled by default. Live execution is intentionally restricted behind multiple safety controls.

> **Risk Disclaimer:** This software is experimental and does not guarantee profits. Cryptocurrency derivatives and leveraged trading involve substantial financial risk, including the possibility of losing all allocated trading capital. Always validate strategies through backtesting and extended paper trading before considering live execution. This project is not financial advice.

---

## Core Capabilities

| Feature | Description |
|---|---|
| Real-Time Market Data | MEXC REST API and WebSocket integration |
| Smart Money Concepts | BOS, CHoCH, order blocks, FVGs and liquidity sweeps |
| Market Structure | Confirmed swing highs/lows and trend analysis |
| Multi-Timeframe Analysis | Higher-timeframe directional confirmation |
| Market Microstructure | Order-book imbalance, spread and CVD analysis |
| AI Confirmation | Optional AI-based signal validation |
| Risk Management | Position sizing, leverage limits and risk controls |
| Execution Engine | Paper execution and guarded live execution |
| Backtesting | Historical candle replay and walk-forward evaluation |
| Interactive Dashboard | Browser-based monitoring and chart visualization |
| Terminal Dashboard | Optional Rich-powered terminal interface |
| Persistent Storage | SQLite with WAL support |
| News Monitoring | RSS headline aggregation |
| External Charts | Binance market charts and MT5 broker symbols |

## 1. System Architecture

The application follows a modular, single-process architecture with independent components responsible for market data, strategy evaluation, risk management, execution, persistence, and visualization.

```mermaid
flowchart TD
    A[MEXC REST API / WebSocket] --> B[Market Data Engine]

    B --> C[Data Validation]
    C --> D[SMC Strategy Engine]

    D --> E[Market Structure Analysis]
    D --> F[Liquidity & Order Blocks]
    D --> G[Fair Value Gap Analysis]
    D --> H[Microstructure Analysis]

    E --> I[Signal Scoring]
    F --> I
    G --> I
    H --> I

    I --> J{Rule-Based Signal}

    J --> K[Optional AI Validation]
    K --> L[Risk Management Engine]

    L --> M{Execution Mode}

    M --> N[Paper Executor]
    M --> O[Guarded Live Executor]

    N --> P[(SQLite Database)]
    O --> P

    B --> Q[Real-Time Dashboard]
    P --> Q

    R[Historical Market Data] --> S[Backtesting Engine]
    S --> D
```

### Processing Pipeline

1. Connect to MEXC market-data endpoints.
2. Subscribe to candle, trade, and order-book updates.
3. Validate and normalize incoming market data.
4. Build confirmed candle datasets and market indicators.
5. Detect market structure and SMC formations.
6. Evaluate liquidity and microstructure conditions.
7. Calculate the strategy confidence score.
8. Request optional AI confirmation.
9. Validate the proposed trade through the risk manager.
10. Submit the trade to the selected execution engine.
11. Persist decisions, positions, and execution records.
12. Update the monitoring dashboard.

AI confirmation cannot independently generate trades or override risk-management restrictions.

---

## 2. Smart Money Concepts Engine

The SMC engine evaluates market structure, institutional-style price zones, liquidity behavior, and price positioning.

### Market Structure

The engine identifies:

- Higher Highs (HH)
- Higher Lows (HL)
- Lower Highs (LH)
- Lower Lows (LL)
- Break of Structure (BOS)
- Change of Character (CHoCH)
- Confirmed swing highs and lows

A swing becomes valid only after the configured number of candles closes to its right.

Structure breaks require a candle close beyond a confirmed swing level. Wick-only movements do not qualify.

### Order Block Detection

The system identifies the most recent opposite-colored candle preceding a qualifying displacement or structure break.

Order blocks include:

- Bullish order blocks
- Bearish order blocks
- Wick-inclusive price zones
- Fresh zone detection
- Tested zone tracking
- Mitigation tracking
- Expiration management

Only fresh or tested zones can qualify for strategy evaluation.

### Fair Value Gaps

Three-candle price displacement analysis identifies:

- Bullish Fair Value Gaps
- Bearish Fair Value Gaps
- Minimum ATR-based gap filtering
- Retested gap identification
- Filled and unfilled gap tracking

Only qualifying retested and unfilled gaps can contribute to entry validation.

### Liquidity Analysis

Liquidity detection includes:

- Equal Highs (EQH)
- Equal Lows (EQL)
- Buy-side liquidity
- Sell-side liquidity
- Liquidity pools
- Swing-based liquidity levels
- Liquidity sweep identification

Equal-high and equal-low pools are identified using a configurable tolerance of 0.1 ATR.

A sweep requires price to cross a liquidity level with a wick and close back inside the level.

### Premium and Discount Zones

The engine divides the latest confirmed swing range into:

- Premium zone
- Equilibrium (50%)
- Discount zone

Long setups require discount positioning, while short setups require premium positioning.

### Kill Zones

Configurable UTC trading sessions identify preferred market activity windows.

Session filters contribute to the overall setup score.

---

## 3. Multi-Timeframe Analysis

The strategy supports configurable timeframe analysis.

Available chart timeframes:

- 1 Minute
- 5 Minutes
- 15 Minutes
- 1 Hour
- 4 Hours
- 1 Day

Higher-timeframe market structure acts as a directional filter.

For example:

- Bearish higher-timeframe bias rejects long setups.
- Bullish higher-timeframe bias rejects short setups.
- Conflicting market conditions reduce or invalidate qualifying setups.

All strategy decisions use closed entry candles.

The dashboard may display an evolving candle, but an unfinished candle cannot independently generate a confirmed strategy entry.

---

## 4. Market Microstructure Intelligence

Technical patterns alone are insufficient for entry validation.

The engine additionally evaluates market participation through three primary components.

### Order-Book Imbalance

Analyzes top-level bid and ask quantities to estimate buying and selling pressure.

### Spread Analysis

Measures the difference between the best bid and best ask.

Excessive spreads can invalidate otherwise qualifying setups.

### Cumulative Volume Delta (CVD)

Evaluates signed trade volume over a rolling time window.

Trade volume is classified using the available trade-side information.

Missing order-book or CVD information results in entry rejection.

**Fail-closed principle:** The strategy does not treat unavailable market data as positive confirmation.

---

## 5. Signal Scoring Engine

Each potential setup receives a weighted score between 0 and 100.

The scoring framework evaluates:

| Component | Evaluation |
|---|---|
| Trend Alignment | Directional market agreement |
| Market Structure | BOS and CHoCH confirmation |
| Order Block Quality | Validity and condition of price zones |
| FVG Confluence | Fair Value Gap alignment |
| Liquidity Sweeps | Confirmed liquidity events |
| Price Location | Premium and discount positioning |
| Kill Zone | Trading-session alignment |
| Momentum | Price momentum confirmation |
| Microstructure | Order-book and CVD confirmation |

All configured weights must total exactly 100.

A setup must satisfy the configured minimum score and all mandatory validation conditions before proceeding.

A high score does not represent a probability of profit.

---

## 6. AI-Assisted Confirmation

AI confirmation is optional and disabled by default.

When enabled, the AI component evaluates an already-generated rule-based setup.

Its responsibilities are limited to:

- Reviewing the supplied market context.
- Checking directional consistency.
- Evaluating potential conflicting conditions.
- Confirming or rejecting the proposed setup.

The AI component cannot:

- Generate independent trading signals.
- Change entry prices.
- Modify stop-loss levels.
- Modify take-profit levels.
- Increase leverage.
- Override risk limits.
- Bypass execution safeguards.

The optional Anthropic SDK is imported only when AI confirmation is enabled.

If AI confirmation is unavailable or fails, the system must follow the configured safe rejection behavior.

---

## 7. Risk Management Engine

Risk management is a mandatory component of every trading decision.

No strategy signal can reach the execution engine without passing risk validation.

### Risk Controls

- Maximum leverage restriction.
- Isolated margin configuration.
- Configurable risk per trade.
- Position-size validation.
- Minimum reward-to-risk requirement.
- Exchange minimum-order validation.
- Exchange precision validation.
- Available balance checks.
- Maximum exposure restrictions.
- Stop-loss validation.
- Duplicate execution protection.

### Entry and Exit Planning

The default entry model uses a limit order at a qualifying zone midpoint.

Stop-loss placement is determined using:

- Order-block boundaries.
- Recent liquidity sweep extremes.
- Configurable ATR buffers.

Take-profit levels use the nearest opposing confirmed swing or liquidity level.

Setups that fail the configured reward-to-risk requirement are rejected.

### Execution Protection

Live execution includes:

- Reduce-only stop-loss protection.
- Exchange-side protective orders.
- Client order identifiers for retry handling.
- Emergency position closure attempts.
- Position-state synchronization.

If protective orders cannot be attached after an entry fill, the executor attempts an emergency reduce-only close.

---

## 8. Interactive Trading Dashboard

The application provides a local browser dashboard powered by aiohttp and WebSockets.

Start the application and open:

`http://127.0.0.1:8765`

### Dashboard Pages

**Overview**
- Account balance
- Simulated equity
- Open positions
- Recent trading activity
- Risk-management status
- Market monitoring status

**Charts**
- Real-time candlestick visualization
- Live price updates
- OHLCV information
- Technical indicators
- SMC annotations
- Trade entry and exit levels

**Trade Plan & Scanner**
- Configured market pairs
- Strategy scanning
- Signal validation status
- Entry, stop-loss and target levels
- Rejection reasons
- Setup scoring

**News & Guide**
- RSS market headlines
- Strategy information
- Trading guidance
- System information

### Chart Indicators

The charting system supports:

- EMA 20
- EMA 50
- EMA 200
- Session VWAP
- Bollinger Bands
- Confirmed swing points
- Projected swing trendlines
- BOS and CHoCH markers
- Order blocks
- Fair Value Gaps
- Equal Highs and Equal Lows
- Liquidity sweep markers
- Equilibrium
- Fibonacci retracements
- Accepted entry levels
- Stop-loss levels
- Take-profit levels

### Advanced Chart Interaction

- Full-page chart mode.
- Mouse-wheel candle zoom.
- Double-click zoom reset.
- OHLCV hover information.
- Indicator-value inspection.
- Separate overlay labels and price levels.
- Live candle updates.
- Provisional buyer/seller pressure visualization.

The dashboard refreshes twice per second.

Live candles are updated using MEXC kline and trade events. Confirmed market-structure levels are derived from closed candles.

### Multi-Chart Workspace

The Charts page supports up to 12 configurable charts.

Users can:

- Add trading pairs.
- Remove trading pairs.
- Select chart timeframes.
- Search external market symbols.
- Monitor multiple markets simultaneously.

Additional read-only chart sources include:

- Binance Spot
- Binance USDⓈ-M Futures
- Binance COIN-M Futures
- MT5 broker-provided symbols on Windows

External charts are for visualization only. They do not generate MEXC strategy signals or execute trades.

MT5 symbols are obtained from the currently logged-in desktop terminal. The application cannot read a separate mobile MT5 application.

---

## 9. Backtesting Engine

The backtesting module replays historical closed candles through the strategy pipeline.

Example:

```powershell
python main.py --mode backtest --symbol BTC/USDT:USDT --from 2026-01-01 --to 2026-03-31
```

### Backtesting Features

- Historical OHLCV downloading.
- Local market-data caching.
- Chronological candle replay.
- Strategy evaluation.
- Risk-manager integration.
- Simulated execution.
- Trade-history export.
- Equity-curve export.
- Performance metrics.
- Chronological 70/30 walk-forward split.

### Generated Reports

The application writes data and reports under:

```text
data/
```

Typical outputs include:

- Historical candle datasets.
- Trade execution CSV.
- Equity history CSV.
- Backtesting metrics.

### Important Backtesting Limitation

Historical MEXC OHLCV does not contain historical order-book snapshots or historical trade-flow data.

Without an appropriate historical microstructure provider, the strategy rejects entries requiring unavailable order-book or CVD confirmation.

Consequently, ordinary OHLCV replay cannot establish the complete strategy's historical profitability.

Backtest results must not be interpreted as proof of future performance.

---

## 10. Execution Modes

The application supports three operational modes.

### Paper Trading

Recommended default mode.

```powershell
python main.py --mode paper
```

Features:

- Public MEXC market-data connections.
- Simulated account persistence.
- Simulated positions.
- Strategy monitoring.
- Risk validation.
- Interactive dashboard.
- No live order submission.

Account state is persisted in:

```text
scalper.db
```

### Terminal Dashboard

```powershell
python main.py --mode paper --dashboard terminal
```

Uses the Rich terminal interface instead of the browser dashboard.

### Plain Logging

```powershell
python main.py --mode paper --no-dashboard
```

Runs without a dashboard.

### Live Trading

Live execution is deliberately restricted.

All of the following requirements must be satisfied:

1. Explicitly start the application using `--mode live`.
2. Set `mode_defaults.live_confirmed: true` in `config.yaml`.
3. Configure `MEXC_API_KEY` and `MEXC_API_SECRET`.
4. Use an interactive terminal.
5. Enter exactly:

```text
I UNDERSTAND THE RISK
```

Live mode also requires valid exchange permissions, supported contracts, and sufficient account resources.

**Security requirements:**

- Never enable withdrawal permissions.
- Enable MEXC IP whitelisting.
- Keep API credentials outside source code.
- Never commit `.env` files.
- Use the smallest practical permitted exposure.
- Monitor exchange-side protective orders.
- Keep the emergency shutdown procedure available.

Live execution is not covered by development smoke tests.

---

## 11. Installation

### Requirements

- Python 3.11 or newer.
- Windows, Linux or macOS.
- Internet connection.
- MEXC API access for live execution.
- Optional Anthropic API credentials for AI confirmation.

### Step 1: Clone the Repository

```powershell
git clone <YOUR_REPOSITORY_URL>
cd MEXC-SMC-Scalper
```

### Step 2: Install Dependencies

```powershell
python -m pip install -r requirements.txt
```

### Step 3: Configure Environment Variables

Copy the example environment file:

```powershell
Copy-Item .env.example .env
```

Add only the credentials required for your selected operating mode.

Never share API secrets or upload them to GitHub.

### Step 4: Configure Trading Settings

Open:

```text
config.yaml
```

Configure:

- Trading symbols.
- Entry timeframes.
- Higher timeframes.
- Trading fees.
- Leverage limits.
- Risk parameters.
- Strategy scoring weights.
- AI confirmation settings.
- Execution mode.

The default configuration uses:

- Paper trading.
- Five MEXC USDT perpetual symbols.
- Isolated margin.
- Maximum leverage cap of 5x.
- Disabled AI confirmation.

Exchange fees and contract specifications must be independently verified. Configured fee assumptions are not automatically synchronized with MEXC.

---

## 12. Configuration

The primary configuration file is:

```text
config.yaml
```

It controls the application's trading behavior.

| Configuration Area | Responsibility |
|---|---|
| Exchange | Exchange connection and symbols |
| Timeframes | Entry and higher-timeframe selection |
| Strategy | SMC detection and validation |
| Indicators | Technical indicator settings |
| Microstructure | Order-book and CVD filters |
| Scoring | Weighted signal evaluation |
| Risk | Position sizing and exposure limits |
| Execution | Paper/live execution behavior |
| AI | Optional AI confirmation |
| Dashboard | Local dashboard configuration |
| News | RSS headline sources |

The scanner initially monitors five configured MEXC perpetual pairs:

- BTC
- ETH
- SOL
- XRP
- DOGE

Additional supported symbols can be configured under `exchange.symbols`.

---

## 13. Database and Persistence

The application uses SQLite with Write-Ahead Logging (WAL).

Primary database:

```text
scalper.db
```

Persistent data supports:

- Simulated account state.
- Trading positions.
- Execution records.
- Strategy decisions.
- Risk-management information.

Paper account state survives application restarts.

The database should be backed up before performing maintenance or changing its schema.

---

## 14. News Monitoring

RSS headline monitoring provides supplementary market information.

Features:

- Configurable RSS sources.
- Automatic headline refresh.
- Headline aggregation.
- Dashboard news display.
- Source-outage isolation.

The default refresh interval is one minute.

News is informational only. Headlines cannot create, approve, or modify trading signals.

Market monitoring continues if an RSS source becomes unavailable.

---

## 15. Testing and Validation

Run the test suite:

```powershell
python -m pytest -q
```

The automated tests use:

- Deterministic synthetic candles.
- Mocked exchange requests.
- Simulated execution.
- Strategy validation.
- Risk-manager checks.

Tests do not submit real exchange orders.

### Validation Recommendations

Before considering live execution:

1. Verify market-data integrity.
2. Validate candle synchronization.
3. Test WebSocket reconnect behavior.
4. Verify strategy calculations.
5. Test missing-data rejection.
6. Validate position sizing.
7. Test exchange precision and minimums.
8. Verify stop-loss protection.
9. Test application restart behavior.
10. Monitor paper execution over an extended period.

Public MEXC connectivity tests and historical replay require network access to `api.mexc.com`.

See `ASSUMPTIONS.md` for environment-specific limitations.

---

## 16. Operational Safety

The application includes controlled shutdown mechanisms.

Stop execution using:

```text
Ctrl + C
```

Alternatively, create a file named:

```text
STOP
```

in the working directory.

During shutdown, the application closes paper positions using the latest available mark.

For live execution, bot-managed positions are closed through the configured execution process. Exchange-side protective stops remain active until the relevant market close fills.

The dashboard server binds to localhost.

---

## 17. Project Structure

The exact implementation should remain aligned with the repository, but the logical architecture is organized around these responsibilities:

```text
MEXC-SMC-Scalper/
│
├── main.py
├── config.yaml
├── requirements.txt
├── .env.example
├── .gitignore
│
├── ASSUMPTIONS.md
│
├── data/
│
├── tests/
│
├── scalper.db
│
└── README.md
```

The primary logical components are:

| Component | Responsibility |
|---|---|
| DataFeed | Market data ingestion |
| SMC Engine | Structure and setup detection |
| Indicators | Technical indicator calculations |
| Microstructure | Order-book and trade-flow analysis |
| AI Confirmation | Optional signal validation |
| RiskManager | Trade sizing and restrictions |
| PaperExecutor | Simulated order execution |
| LiveExecutor | Guarded exchange execution |
| Backtest Engine | Historical strategy replay |
| Database | Persistent application state |
| Dashboard | Real-time monitoring |
| News Monitor | RSS headline collection |

---

## 18. Development Roadmap

Potential future improvements:

### Phase 1 — Strategy Reliability
- Improved market-data validation.
- More comprehensive SMC tests.
- Historical microstructure support.
- Improved backtesting realism.
- Execution-cost modeling.

### Phase 2 — Intelligence
- Better AI signal explanations.
- Market-regime classification.
- Advanced multi-timeframe confluence.
- Strategy diagnostics.
- Signal-quality analytics.

### Phase 3 — Execution Infrastructure
- Improved exchange-state reconciliation.
- More robust reconnect handling.
- Execution failure recovery.
- Advanced order lifecycle management.
- Persistent operational monitoring.

### Phase 4 — Analytics
- Advanced equity analytics.
- Drawdown reporting.
- Strategy comparison.
- Market-condition analysis.
- Automated performance reports.

### Phase 5 — Scalability
- Modular exchange adapters.
- Independent strategy interfaces.
- Additional market-data providers.
- Improved dashboard architecture.
- More comprehensive observability.

These are proposed development directions, not claims of currently implemented functionality.

---

## 19. Recommended Operating Procedure

The recommended progression is:

**Stage 1: Validation**

Run the automated tests and verify all core calculations.

**Stage 2: Historical Evaluation**

Backtest available historical market data and inspect rejected setups, execution assumptions, and performance metrics.

**Stage 3: Paper Trading**

Operate continuously for at least two weeks while monitoring:

- Market-data quality.
- Signal consistency.
- Simulated execution.
- Trading costs.
- Risk restrictions.
- Application stability.
- Restart recovery.

**Stage 4: Controlled Live Evaluation**

Only consider live execution after extensive validation, using the smallest permitted position and strict operational controls.

No validation stage eliminates financial risk.

---

## 20. Disclaimer

MEXC SMC Scalper is an experimental software project intended for research, development, strategy testing, and educational purposes.

It is not an investment advisory service, financial product, or guaranteed trading system.

Smart Money Concepts, technical indicators, AI confirmation, historical backtesting, and market microstructure analysis cannot reliably predict future market movements.

The developers make no guarantees regarding profitability, accuracy, availability, execution quality, or suitability for any particular trading account.

Users are responsible for:

- Understanding leveraged derivatives.
- Validating exchange configurations.
- Protecting API credentials.
- Evaluating trading risks.
- Complying with applicable laws and exchange policies.
- Monitoring their own trading activity.

**Use paper trading first. Never risk capital you cannot afford to lose.**

---

## License

Specify the project's license in the repository before distributing or accepting contributions.

---

**Built with Python, MEXC Market Data, Smart Money Concepts, SQLite, WebSockets, and Optional AI Integration.**