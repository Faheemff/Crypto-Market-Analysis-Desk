"""YAML configuration validation and isolated environment secret loading."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExchangeConfig(StrictModel):
    name: Literal["mexc"] = "mexc"
    market_type: Literal["swap"] = "swap"
    symbols: list[str] = Field(min_length=1)
    leverage_cap: int = Field(default=5, ge=1)
    margin_mode: Literal["isolated", "cross"] = "isolated"

    @model_validator(mode="after")
    def unified_swap_symbols(self) -> "ExchangeConfig":
        if any(":" not in symbol or "/" not in symbol for symbol in self.symbols):
            raise ValueError("symbols must be unified swap symbols, e.g. BTC/USDT:USDT")
        return self


class Timeframes(StrictModel):
    entry: str = "1m"
    trend: str = "15m"
    htf: str = "1h"
    charts: list[str] = Field(default_factory=list)


class ModeDefaults(StrictModel):
    mode: Literal["paper"] = "paper"
    live_confirmed: bool = False


class Weights(StrictModel):
    htf_alignment: int = Field(ge=0)
    structure_break: int = Field(ge=0)
    zone_quality: int = Field(ge=0)
    fvg_confluence: int = Field(ge=0)
    sweep_present: int = Field(ge=0)
    premium_discount: int = Field(ge=0)
    killzone: int = Field(ge=0)
    momentum: int = Field(ge=0)
    microstructure: int = Field(ge=0)

    @model_validator(mode="after")
    def totals_one_hundred(self) -> "Weights":
        if sum(self.model_dump().values()) != 100:
            raise ValueError("SMC score weights must sum to 100")
        return self


class SMCConfig(StrictModel):
    swing_lookback: int = Field(default=5, ge=1)
    min_rr: float = Field(default=2.0, gt=0)
    score_threshold: int = Field(default=70, ge=0, le=100)
    weights: Weights
    killzones_utc: list[str] = Field(default_factory=lambda: ["07:00-10:00", "12:00-15:00"])
    killzones_enabled: bool = True
    ob_max_age_candles: int = Field(default=100, ge=1)
    fvg_min_size_atr: float = Field(default=0.2, ge=0)
    displacement_atr: float = Field(default=1.5, gt=0)
    entry_type: Literal["limit", "market"] = "limit"


class IndicatorsConfig(StrictModel):
    rsi: int = Field(default=14, ge=1)
    ema_fast: int = Field(default=20, ge=1)
    ema_slow: int = Field(default=50, ge=1)
    ema_trend: int = Field(default=200, ge=1)
    atr: int = Field(default=14, ge=1)
    bb: tuple[int, float] = (20, 2.0)
    macd: tuple[int, int, int] = (12, 26, 9)
    stoch: tuple[int, int, int] = (14, 3, 3)


class MicrostructureConfig(StrictModel):
    ob_depth_levels: int = Field(default=10, ge=1)
    obi_threshold: float = Field(default=0.15, ge=0, le=1)
    max_spread_bps: float = Field(default=3.0, gt=0)
    cvd_window_sec: int = Field(default=60, ge=1)


class RiskConfig(StrictModel):
    risk_per_trade_pct: float = Field(default=1.0, gt=0, le=100)
    daily_loss_limit_pct: float = Field(default=3.0, gt=0, le=100)
    max_consecutive_losses: int = Field(default=5, ge=1)
    cooldown_minutes: int = Field(default=30, ge=1)
    max_open_positions: int = Field(default=2, ge=1)
    max_trades_per_day: int = Field(default=30, ge=1)
    max_fee_slippage_to_target_ratio: float = Field(default=0.25, ge=0)
    min_rr: float = Field(default=2.0, gt=0)


class FeesConfig(StrictModel):
    taker_bps: float = Field(default=6.0, ge=0)
    maker_bps: float = Field(default=2.0, ge=0)
    slippage_bps: float = Field(default=2.0, ge=0)


class AIConfig(StrictModel):
    enabled: bool = False
    model: str = ""
    min_confidence: int = Field(default=65, ge=0, le=100)
    timeout_sec: float = Field(default=5.0, gt=0)
    max_calls_per_minute: int = Field(default=6, ge=1)

    @model_validator(mode="after")
    def model_required_when_enabled(self) -> "AIConfig":
        if self.enabled and not self.model.strip():
            raise ValueError("ai.model must be set when ai.enabled is true")
        return self


class PaperConfig(StrictModel):
    starting_balance_usdt: float = Field(default=1000, gt=0)
    funding_bps_per_8h: float = 0.0


class ExecutionConfig(StrictModel):
    entry_fill_timeout_sec: float = Field(default=10.0, gt=0)
    retry_attempts: int = Field(default=5, ge=1, le=10)


class DashboardConfig(StrictModel):
    web_port: int = Field(default=8765, ge=1024, le=65535)
    news_refresh_sec: int = Field(default=300, ge=30, le=3600)
    news_feeds: list[str] = Field(default_factory=lambda: [
        "https://www.coindesk.com/arc/outboundfeeds/rss/",
        "https://cointelegraph.com/rss",
    ])


class AppConfig(StrictModel):
    exchange: ExchangeConfig
    timeframes: Timeframes = Timeframes()
    mode_defaults: ModeDefaults = ModeDefaults()
    smc: SMCConfig
    indicators: IndicatorsConfig = IndicatorsConfig()
    microstructure: MicrostructureConfig = MicrostructureConfig()
    risk: RiskConfig = RiskConfig()
    fees: FeesConfig = FeesConfig()
    ai: AIConfig = AIConfig()
    paper: PaperConfig = PaperConfig()
    execution: ExecutionConfig = ExecutionConfig()
    dashboard: DashboardConfig = DashboardConfig()
    candle_window: int = Field(default=500, ge=250, le=5000)
    stale_after_sec: int = Field(default=15, ge=1)
    reconcile_minutes: int = Field(default=5, ge=1)
    database_url: str = "sqlite:///scalper.db"


class Secrets(BaseModel):
    """Exchange and model credentials loaded only from process environment/.env."""

    mexc_api_key: str | None = None
    mexc_api_secret: str | None = None
    anthropic_api_key: str | None = None


def load_config(path: str | Path) -> AppConfig:
    """Load and validate the YAML configuration, raising a clear validation error."""
    config_path = Path(path)
    try:
        with config_path.open("r", encoding="utf-8") as handle:
            raw = yaml.safe_load(handle)
    except OSError as exc:
        raise ValueError(f"cannot read config file {config_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("config YAML must contain a mapping at the top level")
    try:
        return AppConfig.model_validate(raw)
    except Exception as exc:
        raise ValueError(f"invalid config in {config_path}: {exc}") from exc


def load_secrets(env_path: str | Path | None = None) -> Secrets:
    """Load credentials from environment variables and an optional .env file."""
    if env_path is not None:
        load_dotenv(Path(env_path), override=False)
    return Secrets(
        mexc_api_key=os.getenv("MEXC_API_KEY") or None,
        mexc_api_secret=os.getenv("MEXC_API_SECRET") or None,
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY") or None,
    )
