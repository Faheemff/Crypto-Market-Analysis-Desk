"""SQLite persistence for chart selections, immutable decisions and outcomes."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


class SignalStore:
    """Persist chart configuration and one write-once decision per closed candle."""

    def __init__(self, path: str | Path = Path(__file__).resolve().parent.parent / "multi_chart.db") -> None:
        self.connection = sqlite3.connect(str(path), timeout=10)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self._create_schema()

    def _create_schema(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS chart_config (
                chart_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                sort_order INTEGER NOT NULL,
                UNIQUE(symbol, timeframe)
            );
            CREATE TABLE IF NOT EXISTS signals (
                signal_id TEXT PRIMARY KEY,
                chart_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                candle_ts INTEGER NOT NULL,
                next_candle_at INTEGER,
                side TEXT NOT NULL CHECK(side IN ('BUY','SELL','WAIT')),
                score INTEGER NOT NULL,
                entry REAL,
                stop_loss REAL,
                take_profit REAL,
                rr REAL,
                reasons_json TEXT NOT NULL,
                factor_scores_json TEXT NOT NULL,
                outcome TEXT,
                result_r REAL,
                outcome_at INTEGER,
                candles_elapsed INTEGER NOT NULL DEFAULT 0,
                last_tracked_ts INTEGER,
                created_at INTEGER NOT NULL,
                UNIQUE(chart_id, candle_ts)
            );
            CREATE INDEX IF NOT EXISTS signals_chart_time ON signals(chart_id, candle_ts DESC);
            CREATE INDEX IF NOT EXISTS signals_pending ON signals(chart_id, outcome, side);
            """
        )
        columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(signals)")}
        if "last_tracked_ts" not in columns:
            self.connection.execute("ALTER TABLE signals ADD COLUMN last_tracked_ts INTEGER")
        self.connection.commit()

    def chart_configs(self) -> list[dict[str, Any]]:
        rows = self.connection.execute("SELECT chart_id, symbol, timeframe FROM chart_config ORDER BY sort_order, chart_id").fetchall()
        return [dict(row) for row in rows]

    def save_chart(self, chart_id: str, symbol: str, timeframe: str) -> None:
        order = self.connection.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM chart_config").fetchone()[0]
        self.connection.execute(
            "INSERT INTO chart_config(chart_id, symbol, timeframe, sort_order) VALUES(?,?,?,?) "
            "ON CONFLICT(chart_id) DO UPDATE SET symbol=excluded.symbol, timeframe=excluded.timeframe",
            (chart_id, symbol, timeframe, order),
        )
        self.connection.commit()

    def remove_chart(self, chart_id: str) -> None:
        self.connection.execute("DELETE FROM chart_config WHERE chart_id=?", (chart_id,))
        self.connection.commit()

    def record_signal(self, chart_id: str, decision: dict[str, Any], created_at: int) -> dict[str, Any]:
        """Insert once; a duplicate candle timestamp returns its original decision."""
        candle_ts = decision.get("candle_ts")
        if candle_ts is None:
            raise ValueError("A signal decision must have a closed candle timestamp")
        signal_id = f"{chart_id}:{int(candle_ts)}"
        self.connection.execute(
            """INSERT INTO signals(
                signal_id,chart_id,symbol,timeframe,candle_ts,next_candle_at,side,score,
                entry,stop_loss,take_profit,rr,reasons_json,factor_scores_json,outcome,created_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(chart_id,candle_ts) DO NOTHING""",
            (
                signal_id, chart_id, decision.get("symbol", ""), decision.get("timeframe", ""),
                int(candle_ts), decision.get("next_candle_at"), decision["side"], int(decision["score"]),
                decision.get("entry"), decision.get("stop_loss"), decision.get("take_profit"), decision.get("rr"),
                json.dumps(decision.get("reasons", [])), json.dumps(decision.get("factor_scores", {})),
                "NO_TRADE" if decision["side"] == "WAIT" else None, int(created_at),
            ),
        )
        self.connection.commit()
        row = self.connection.execute("SELECT * FROM signals WHERE chart_id=? AND candle_ts=?", (chart_id, int(candle_ts))).fetchone()
        return self._decode(row)

    def decision_for_candle(self, chart_id: str, candle_ts: int) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM signals WHERE chart_id=? AND candle_ts=?", (chart_id, candle_ts)).fetchone()
        return self._decode(row) if row else None

    def latest_decision(self, chart_id: str) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM signals WHERE chart_id=? ORDER BY candle_ts DESC LIMIT 1", (chart_id,)).fetchone()
        return self._decode(row) if row else None

    def latest_trade_plan(self, chart_id: str) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM signals WHERE chart_id=? AND side IN ('BUY','SELL') ORDER BY candle_ts DESC LIMIT 1", (chart_id,)).fetchone()
        return self._decode(row) if row else None

    def recent_signals(self, chart_id: str, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.connection.execute("SELECT * FROM signals WHERE chart_id=? ORDER BY candle_ts DESC LIMIT ?", (chart_id, min(500, max(1, limit)))).fetchall()
        return [self._decode(row) for row in reversed(rows)]

    def track_closed_candle(self, chart_id: str, candle: Any, expiry_candles: int = 12) -> list[dict[str, Any]]:
        """Set each signal's first TP/SL/expiry outcome; simultaneous hits assume SL first."""
        timestamp = int(_value(candle, "t", "timestamp"))
        opened = float(_value(candle, "o", "open"))
        high = float(_value(candle, "h", "high"))
        low = float(_value(candle, "l", "low"))
        close = float(_value(candle, "c", "close"))
        rows = self.connection.execute(
            "SELECT * FROM signals WHERE chart_id=? AND side IN ('BUY','SELL') AND outcome IS NULL AND candle_ts<? AND (last_tracked_ts IS NULL OR last_tracked_ts<?)",
            (chart_id, timestamp, timestamp),
        ).fetchall()
        changed = []
        for row in rows:
            side, entry, stop, target = row["side"], row["entry"], row["stop_loss"], row["take_profit"]
            if entry is None or stop is None or target is None:
                continue
            elapsed = row["candles_elapsed"] + 1
            hit_stop = low <= stop if side == "BUY" else high >= stop
            hit_target = high >= target if side == "BUY" else low <= target
            outcome, result_r = None, None
            if hit_stop:
                outcome, result_r = "SL", -1.0
            elif hit_target:
                outcome, result_r = "TP", float(row["rr"] or 0)
            elif elapsed >= expiry_candles:
                outcome = "EXPIRED"
                result_r = (close - entry) / abs(entry - stop) if side == "BUY" else (entry - close) / abs(stop - entry)
            if outcome is None:
                self.connection.execute("UPDATE signals SET candles_elapsed=?,last_tracked_ts=? WHERE signal_id=?", (elapsed, timestamp, row["signal_id"]))
            else:
                self.connection.execute(
                    "UPDATE signals SET outcome=?, result_r=?, outcome_at=?, candles_elapsed=?,last_tracked_ts=? WHERE signal_id=? AND outcome IS NULL",
                    (outcome, result_r, timestamp, elapsed, timestamp, row["signal_id"]),
                )
                changed.append({"signal_id": row["signal_id"], "outcome": outcome, "result_r": float(result_r), "outcome_at": timestamp})
        self.connection.commit()
        return changed

    def stats(self, chart_id: str) -> dict[str, Any]:
        row = self.connection.execute(
            """SELECT COUNT(*) AS signal_count,
                      SUM(CASE WHEN outcome IN ('TP','SL','EXPIRED') THEN 1 ELSE 0 END) AS completed,
                      SUM(CASE WHEN outcome='TP' THEN 1 ELSE 0 END) AS wins,
                      AVG(CASE WHEN outcome IN ('TP','SL','EXPIRED') THEN result_r END) AS avg_rr
               FROM signals WHERE chart_id=? AND side IN ('BUY','SELL')""",
            (chart_id,),
        ).fetchone()
        count, completed, wins = int(row["signal_count"] or 0), int(row["completed"] or 0), int(row["wins"] or 0)
        recent = self.connection.execute(
            "SELECT candle_ts,side,score,rr,outcome,result_r FROM signals WHERE chart_id=? AND side IN ('BUY','SELL') ORDER BY candle_ts DESC LIMIT 20",
            (chart_id,),
        ).fetchall()
        return {
            "signal_count": count,
            "completed": completed,
            "wins": wins,
            "win_rate": wins / completed * 100 if completed else None,
            "avg_rr": float(row["avg_rr"]) if row["avg_rr"] is not None else None,
            "last20": [dict(item) for item in reversed(recent)],
        }

    def _decode(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["signal_id"], "symbol": row["symbol"], "timeframe": row["timeframe"],
            "candle_ts": row["candle_ts"], "next_candle_at": row["next_candle_at"],
            "side": row["side"], "score": row["score"], "entry": row["entry"],
            "stop_loss": row["stop_loss"], "take_profit": row["take_profit"], "rr": row["rr"],
            "reasons": json.loads(row["reasons_json"]), "factor_scores": json.loads(row["factor_scores_json"]),
            "outcome": row["outcome"], "result_r": row["result_r"],
            "outcome_at": row["outcome_at"], "candles_elapsed": row["candles_elapsed"],
        }

    def close(self) -> None:
        self.connection.close()


def _value(candle: Any, short: str, long: str) -> Any:
    if isinstance(candle, dict):
        return candle[short] if short in candle else candle[long]
    return getattr(candle, short, getattr(candle, long, None))

