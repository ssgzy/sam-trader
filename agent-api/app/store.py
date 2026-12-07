"""SQLite WAL store for AI Trade Gate Agent decision & conversation history."""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def iso_from_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class AgentHistoryStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=10.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("PRAGMA synchronous = NORMAL")
        return con

    def _init_db(self) -> None:
        con = self._connect()
        try:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS agent_sessions (
                    session_id TEXT PRIMARY KEY,
                    created_ts REAL NOT NULL,
                    created_at TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    market_type TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    evaluated_side TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    verdict_label TEXT NOT NULL,
                    verdict_tone TEXT NOT NULL,
                    price REAL NOT NULL,
                    recommended_entry REAL NOT NULL,
                    hard_stop_loss REAL NOT NULL,
                    tp1 REAL NOT NULL,
                    tp2 REAL NOT NULL,
                    safe_slider_pct REAL NOT NULL,
                    alignment_score INTEGER NOT NULL,
                    model TEXT NOT NULL,
                    quant_json TEXT NOT NULL,
                    messages_json TEXT NOT NULL,
                    reasoning_text TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_agent_sessions_ts ON agent_sessions(created_ts DESC);
                """
            )
            con.commit()
        finally:
            con.close()

    def create_session(
        self,
        session_id: str,
        quant: dict[str, Any],
        model: str,
        initial_messages: list[dict[str, str]],
    ) -> None:
        now = time.time()
        levels = quant["levels"]
        sizing = quant["sizing100xCross"]
        con = self._connect()
        try:
            con.execute(
                """
                INSERT OR REPLACE INTO agent_sessions (
                    session_id, created_ts, created_at, symbol, market_type, mode,
                    evaluated_side, verdict, verdict_label, verdict_tone, price,
                    recommended_entry, hard_stop_loss, tp1, tp2, safe_slider_pct,
                    alignment_score, model, quant_json, messages_json, reasoning_text
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    session_id,
                    now,
                    iso_from_ts(now),
                    quant["symbol"],
                    quant["marketType"],
                    quant["mode"],
                    quant["evaluatedSide"],
                    quant["verdict"],
                    quant["verdictLabel"],
                    quant["verdictTone"],
                    float(quant["price"]),
                    float(levels["recommendedEntry"]),
                    float(levels["hardStopLoss"]),
                    float(levels["tp1"]),
                    float(levels["tp2"]),
                    float(sizing["safeSliderPct"]),
                    int(quant["alignmentScore"]),
                    model,
                    json.dumps(quant, ensure_ascii=False),
                    json.dumps(initial_messages, ensure_ascii=False),
                    "",
                ),
            )
            # Keep DB compact: retain latest 200 sessions
            con.execute(
                """
                DELETE FROM agent_sessions
                WHERE session_id NOT IN (
                    SELECT session_id FROM agent_sessions ORDER BY created_ts DESC LIMIT 200
                )
                """
            )
            con.commit()
        finally:
            con.close()

    def update_session_turn(
        self,
        session_id: str,
        messages: list[dict[str, str]],
        reasoning_text: str | None = None,
        quant: dict[str, Any] | None = None,
    ) -> None:
        con = self._connect()
        try:
            if quant is not None:
                levels = quant["levels"]
                sizing = quant["sizing100xCross"]
                if reasoning_text is not None:
                    con.execute(
                        """
                        UPDATE agent_sessions
                        SET evaluated_side = ?, verdict = ?, verdict_label = ?, verdict_tone = ?,
                            price = ?, recommended_entry = ?, hard_stop_loss = ?, tp1 = ?, tp2 = ?,
                            safe_slider_pct = ?, alignment_score = ?, quant_json = ?,
                            messages_json = ?, reasoning_text = ?
                        WHERE session_id = ?
                        """,
                        (
                            quant["evaluatedSide"],
                            quant["verdict"],
                            quant["verdictLabel"],
                            quant["verdictTone"],
                            float(quant["price"]),
                            float(levels["recommendedEntry"]),
                            float(levels["hardStopLoss"]),
                            float(levels["tp1"]),
                            float(levels["tp2"]),
                            float(sizing["safeSliderPct"]),
                            int(quant["alignmentScore"]),
                            json.dumps(quant, ensure_ascii=False),
                            json.dumps(messages, ensure_ascii=False),
                            reasoning_text,
                            session_id,
                        ),
                    )
                else:
                    con.execute(
                        """
                        UPDATE agent_sessions
                        SET evaluated_side = ?, verdict = ?, verdict_label = ?, verdict_tone = ?,
                            price = ?, recommended_entry = ?, hard_stop_loss = ?, tp1 = ?, tp2 = ?,
                            safe_slider_pct = ?, alignment_score = ?, quant_json = ?,
                            messages_json = ?
                        WHERE session_id = ?
                        """,
                        (
                            quant["evaluatedSide"],
                            quant["verdict"],
                            quant["verdictLabel"],
                            quant["verdictTone"],
                            float(quant["price"]),
                            float(levels["recommendedEntry"]),
                            float(levels["hardStopLoss"]),
                            float(levels["tp1"]),
                            float(levels["tp2"]),
                            float(sizing["safeSliderPct"]),
                            int(quant["alignmentScore"]),
                            json.dumps(quant, ensure_ascii=False),
                            json.dumps(messages, ensure_ascii=False),
                            session_id,
                        ),
                    )
            elif reasoning_text is not None:
                con.execute(
                    "UPDATE agent_sessions SET messages_json = ?, reasoning_text = ? WHERE session_id = ?",
                    (json.dumps(messages, ensure_ascii=False), reasoning_text, session_id),
                )
            else:
                con.execute(
                    "UPDATE agent_sessions SET messages_json = ? WHERE session_id = ?",
                    (json.dumps(messages, ensure_ascii=False), session_id),
                )
            con.commit()
        finally:
            con.close()

    def list_sessions(self, limit: int = 25) -> list[dict[str, Any]]:
        con = self._connect()
        try:
            rows = con.execute(
                """
                SELECT session_id, created_at, symbol, market_type, mode, evaluated_side,
                       verdict, verdict_label, verdict_tone, price, recommended_entry,
                       hard_stop_loss, tp1, tp2, safe_slider_pct, alignment_score, model
                FROM agent_sessions
                ORDER BY created_ts DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [
                {
                    "sessionId": str(r["session_id"]),
                    "createdAt": str(r["created_at"]),
                    "symbol": str(r["symbol"]),
                    "marketType": str(r["market_type"]),
                    "mode": str(r["mode"]),
                    "evaluatedSide": str(r["evaluated_side"]),
                    "verdict": str(r["verdict"]),
                    "verdictLabel": str(r["verdict_label"]),
                    "verdictTone": str(r["verdict_tone"]),
                    "price": float(r["price"]),
                    "recommendedEntry": float(r["recommended_entry"]),
                    "hardStopLoss": float(r["hard_stop_loss"]),
                    "tp1": float(r["tp1"]),
                    "tp2": float(r["tp2"]),
                    "safeSliderPct": float(r["safe_slider_pct"]),
                    "alignmentScore": int(r["alignment_score"]),
                    "model": str(r["model"]),
                }
                for r in rows
            ]
        finally:
            con.close()

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        con = self._connect()
        try:
            r = con.execute(
                "SELECT * FROM agent_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if not r:
                return None
            return {
                "sessionId": str(r["session_id"]),
                "createdAt": str(r["created_at"]),
                "model": str(r["model"]),
                "quant": json.loads(r["quant_json"]),
                "messages": json.loads(r["messages_json"]),
                "reasoningText": str(r["reasoning_text"] or ""),
            }
        finally:
            con.close()

    def count(self) -> int:
        con = self._connect()
        try:
            return int(con.execute("SELECT COUNT(*) FROM agent_sessions").fetchone()[0])
        finally:
            con.close()
