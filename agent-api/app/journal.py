"""Sam Trader V2 Phase 4 — 个人虚拟复盘账本、影子组合读取与 Timetable 事件覆盖路由 (journal.py)

设计红线与架构约束：
1. 100% 本地虚拟记录与复盘（orderEndpointsExposed: false），不持有任何交易所密钥、不触碰任何实盘下单路径。
2. 宿主容器复用现有 `sam-agent-api` (:8005)，不新增常驻 Docker 容器，保护树莓派内存与 Swap。
3. 数据持久化至 `/data/journal.db`（SQLite WAL 模式，与 `agent_history.db` 同目录）：
   - `virtual_trades`: 个人虚拟交易计划与复盘账本（支持美股 + 加密），强制填写硬止损价 (`stopLossPrice`) 与入场逻辑 (`thesis`)，
     自动校验多空止损/止盈方向合法性，实时计算止损距离、最大风险金额 (`maxRiskUsd`) 与预期盈亏比 (`rrRatio`)；
     当 `R:R < 1.2` 时返回明确风险警告 (`rrWarning`)，仍允许记入虚拟账本供事后复盘对比。
   - `event_overrides`: Timetable 事件个人覆盖配置（自定义影响窗口时长 `customImpactMinutes`、自定义影响级别 `customSeverity`、个人备注 `personalNote`）。
4. 实时市价估值：只读读取 `/runtime/opportunities.json`（加密）与 `/runtime/equities.json`（美股 26 核标的），
   对所有 `open` 状态虚拟单动态计算 `markPrice`、`unrealizedPnlUsd`、`unrealizedPnlPct`、`unrealizedR` 与是否击穿预设止损 (`slBreached`)。
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

JOURNAL_SCHEMA_VERSION = "journal.v1"
JOURNAL_SAFETY = MappingProxyType(
    {
        "dryRun": True,
        "liveTradingEnabled": False,
        "autoExecutionEnabled": False,
        "humanApprovalRequired": True,
        "orderEndpointsExposed": False,
    }
)
VIRTUAL_STARTING_EQUITY_USD = 10000.0
MIN_RECOMMENDED_RR = 1.2
SYMBOL_RE = re.compile(r"^[A-Z0-9._^-]{1,20}$")

EXIT_REASONS = (
    "tp_hit",
    "sl_hit",
    "manual_take_profit",
    "manual_cut_loss",
    "thesis_invalidated",
    "time_exit",
    "other",
)


def iso_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def iso_from_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class CreateVirtualTradeReq(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=20)
    market: Literal["crypto", "us_equity"] = "crypto"
    side: Literal["long", "short"] = "long"
    entryPrice: float = Field(..., gt=0)
    stopLossPrice: float = Field(..., gt=0)
    takeProfitPrice: float | None = Field(default=None, gt=0)
    notionalUsd: float = Field(default=1000.0, ge=10.0, le=10_000_000.0)
    leverage: float = Field(default=1.0, ge=1.0, le=125.0)
    thesis: str = Field(..., min_length=4, max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=12)
    linkedEventId: str | None = Field(default=None, max_length=160)
    linkedEventTitle: str | None = Field(default=None, max_length=240)
    agentSessionId: str | None = Field(default=None, max_length=64)


class PatchVirtualTradeReq(BaseModel):
    status: Literal["open", "closed"] | None = None
    stopLossPrice: float | None = Field(default=None, gt=0)
    takeProfitPrice: float | None = Field(default=None, gt=0)
    clearTakeProfit: bool = False
    notionalUsd: float | None = Field(default=None, ge=10.0, le=10_000_000.0)
    leverage: float | None = Field(default=None, ge=1.0, le=125.0)
    thesis: str | None = Field(default=None, min_length=4, max_length=2000)
    tags: list[str] | None = Field(default=None, max_length=12)
    linkedEventId: str | None = Field(default=None, max_length=160)
    linkedEventTitle: str | None = Field(default=None, max_length=240)
    exitPrice: float | None = Field(default=None, gt=0)
    exitReason: Literal[
        "tp_hit",
        "sl_hit",
        "manual_take_profit",
        "manual_cut_loss",
        "thesis_invalidated",
        "time_exit",
        "other",
    ] | None = None
    reviewLesson: str | None = Field(default=None, max_length=2000)


class UpsertEventOverrideReq(BaseModel):
    eventId: str = Field(..., min_length=2, max_length=160)
    customImpactMinutes: int | None = Field(default=None, ge=15, le=43200)
    customSeverity: Literal["low", "medium", "high", "critical"] | None = None
    personalNote: str = Field(default="", max_length=1000)


def _validate_levels_and_compute_risk(
    side: str,
    entry_price: float,
    stop_loss_price: float,
    take_profit_price: float | None,
    notional_usd: float,
) -> tuple[float, float, float | None, str | None]:
    """Validate directional SL/TP discipline and compute stop distance, max risk USD, R:R and warning."""
    if entry_price <= 0:
        raise HTTPException(status_code=400, detail="入场价必须大于 0。")
    if stop_loss_price <= 0:
        raise HTTPException(status_code=400, detail="必须填写有效的硬止损价 (stopLossPrice > 0)。")

    if side == "long":
        if stop_loss_price >= entry_price:
            raise HTTPException(
                status_code=400,
                detail=f"做多 (LONG) 止损价 ({stop_loss_price}) 必须严格低于入场价 ({entry_price})。",
            )
        if take_profit_price is not None and take_profit_price <= entry_price:
            raise HTTPException(
                status_code=400,
                detail=f"做多 (LONG) 止盈价 ({take_profit_price}) 必须严格高于入场价 ({entry_price})。",
            )
    else:
        if stop_loss_price <= entry_price:
            raise HTTPException(
                status_code=400,
                detail=f"做空 (SHORT) 止损价 ({stop_loss_price}) 必须严格高于入场价 ({entry_price})。",
            )
        if take_profit_price is not None and take_profit_price >= entry_price:
            raise HTTPException(
                status_code=400,
                detail=f"做空 (SHORT) 止盈价 ({take_profit_price}) 必须严格低于入场价 ({entry_price})。",
            )

    stop_dist = abs(entry_price - stop_loss_price)
    stop_distance_pct = round((stop_dist / entry_price) * 100.0, 3)
    max_risk_usd = round(notional_usd * (stop_dist / entry_price), 2)

    rr_ratio: float | None = None
    rr_warning: str | None = None
    if take_profit_price is not None:
        reward_dist = abs(take_profit_price - entry_price)
        rr_ratio = round(reward_dist / stop_dist, 2) if stop_dist > 0 else None
        if rr_ratio is not None and rr_ratio < MIN_RECOMMENDED_RR:
            rr_warning = (
                f"当前预期盈亏比 R:R = {rr_ratio:.2f} < {MIN_RECOMMENDED_RR:.1f}（低盈亏比负期望风险区），"
                "已允许记入虚拟账本供事后复盘，实盘切勿低 R:R 出手。"
            )
    else:
        rr_warning = "未填写目标止盈价 (TP)，无法预先校验盈亏比 R:R，建议补充完整出场计划。"

    return stop_distance_pct, max_risk_usd, rr_ratio, rr_warning


def _clean_tags(raw_tags: list[str] | None) -> list[str]:
    if not raw_tags:
        return []
    seen: set[str] = set()
    cleaned: list[str] = []
    for t in raw_tags:
        s = str(t or "").strip()[:32]
        if s and s not in seen:
            seen.add(s)
            cleaned.append(s)
        if len(cleaned) >= 12:
            break
    return cleaned


def _load_live_prices(runtime_dir: Path) -> dict[str, float]:
    """Read-only lookup of live Crypto & US Equity prices from tmpfs snapshots."""
    prices: dict[str, float] = {}
    opp_path = runtime_dir / "opportunities.json"
    if opp_path.is_file() and not opp_path.is_symlink():
        try:
            raw = json.loads(opp_path.read_text(encoding="utf-8"))
            for c in (raw.get("data") or {}).get("coins") or []:
                sym = str(c.get("symbol") or "").strip().upper()
                px = c.get("price")
                if sym and isinstance(px, (int, float)) and px > 0:
                    prices[sym] = float(px)
        except (OSError, ValueError):
            pass

    eq_path = runtime_dir / "equities.json"
    if eq_path.is_file() and not eq_path.is_symlink():
        try:
            raw = json.loads(eq_path.read_text(encoding="utf-8"))
            for item in (raw.get("data") or {}).get("items") or []:
                sym = str(item.get("symbol") or "").strip().upper()
                px = item.get("price")
                if sym and isinstance(px, (int, float)) and px > 0:
                    prices[sym] = float(px)
        except (OSError, ValueError):
            pass

    return prices


class JournalStore:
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
                CREATE TABLE IF NOT EXISTS virtual_trades (
                    id TEXT PRIMARY KEY,
                    created_ts REAL NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_ts REAL NOT NULL,
                    updated_at TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    market TEXT NOT NULL,
                    side TEXT NOT NULL,
                    status TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    stop_loss_price REAL NOT NULL,
                    take_profit_price REAL,
                    notional_usd REAL NOT NULL,
                    leverage REAL NOT NULL DEFAULT 1.0,
                    stop_distance_pct REAL NOT NULL,
                    max_risk_usd REAL NOT NULL,
                    rr_ratio REAL,
                    rr_warning TEXT,
                    thesis TEXT NOT NULL,
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    linked_event_id TEXT,
                    linked_event_title TEXT,
                    agent_session_id TEXT,
                    exit_price REAL,
                    exit_ts REAL,
                    exit_at TEXT,
                    exit_reason TEXT,
                    review_lesson TEXT NOT NULL DEFAULT '',
                    realized_pnl_usd REAL,
                    realized_pnl_pct REAL,
                    realized_r REAL
                );
                CREATE INDEX IF NOT EXISTS idx_virtual_trades_created ON virtual_trades(created_ts DESC);
                CREATE INDEX IF NOT EXISTS idx_virtual_trades_status ON virtual_trades(status, created_ts DESC);

                CREATE TABLE IF NOT EXISTS event_overrides (
                    event_id TEXT PRIMARY KEY,
                    custom_impact_minutes INTEGER,
                    custom_severity TEXT,
                    personal_note TEXT NOT NULL DEFAULT '',
                    updated_ts REAL NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_event_overrides_updated ON event_overrides(updated_ts DESC);
                """
            )
            con.commit()
        finally:
            con.close()

    def _row_to_trade(self, r: sqlite3.Row, live_prices: dict[str, float]) -> dict[str, Any]:
        symbol = str(r["symbol"])
        side = str(r["side"])
        status = str(r["status"])
        entry_px = float(r["entry_price"])
        sl_px = float(r["stop_loss_price"])
        tp_px = float(r["take_profit_price"]) if r["take_profit_price"] is not None else None
        notional = float(r["notional_usd"])
        max_risk = float(r["max_risk_usd"])

        mark_px: float | None = None
        unrealized_pnl_usd: float | None = None
        unrealized_pnl_pct: float | None = None
        unrealized_r: float | None = None
        sl_breached = False
        tp_reached = False

        if status == "open":
            mark_px = live_prices.get(symbol)
            if mark_px is not None and mark_px > 0 and entry_px > 0:
                move_pct = ((mark_px / entry_px) - 1.0) * 100.0 * (1.0 if side == "long" else -1.0)
                unrealized_pnl_pct = round(move_pct, 3)
                unrealized_pnl_usd = round(notional * (move_pct / 100.0), 2)
                unrealized_r = round(unrealized_pnl_usd / max_risk, 2) if max_risk > 0 else None
                if side == "long":
                    sl_breached = mark_px <= sl_px
                    tp_reached = tp_px is not None and mark_px >= tp_px
                else:
                    sl_breached = mark_px >= sl_px
                    tp_reached = tp_px is not None and mark_px <= tp_px

        try:
            tags = json.loads(r["tags_json"] or "[]")
            if not isinstance(tags, list):
                tags = []
        except ValueError:
            tags = []

        return {
            "id": str(r["id"]),
            "createdTs": float(r["created_ts"]),
            "createdAt": str(r["created_at"]),
            "updatedTs": float(r["updated_ts"]),
            "updatedAt": str(r["updated_at"]),
            "symbol": symbol,
            "market": str(r["market"]),
            "side": side,
            "status": status,
            "entryPrice": entry_px,
            "stopLossPrice": sl_px,
            "takeProfitPrice": tp_px,
            "notionalUsd": notional,
            "leverage": float(r["leverage"] or 1.0),
            "stopDistancePct": float(r["stop_distance_pct"]),
            "maxRiskUsd": max_risk,
            "rrRatio": float(r["rr_ratio"]) if r["rr_ratio"] is not None else None,
            "rrWarning": str(r["rr_warning"]) if r["rr_warning"] else None,
            "thesis": str(r["thesis"]),
            "tags": tags,
            "linkedEventId": str(r["linked_event_id"]) if r["linked_event_id"] else None,
            "linkedEventTitle": str(r["linked_event_title"]) if r["linked_event_title"] else None,
            "agentSessionId": str(r["agent_session_id"]) if r["agent_session_id"] else None,
            "markPrice": mark_px,
            "unrealizedPnlUsd": unrealized_pnl_usd,
            "unrealizedPnlPct": unrealized_pnl_pct,
            "unrealizedR": unrealized_r,
            "slBreached": sl_breached,
            "tpReached": tp_reached,
            "exitPrice": float(r["exit_price"]) if r["exit_price"] is not None else None,
            "exitTs": float(r["exit_ts"]) if r["exit_ts"] is not None else None,
            "exitAt": str(r["exit_at"]) if r["exit_at"] else None,
            "exitReason": str(r["exit_reason"]) if r["exit_reason"] else None,
            "reviewLesson": str(r["review_lesson"] or ""),
            "realizedPnlUsd": float(r["realized_pnl_usd"]) if r["realized_pnl_usd"] is not None else None,
            "realizedPnlPct": float(r["realized_pnl_pct"]) if r["realized_pnl_pct"] is not None else None,
            "realizedR": float(r["realized_r"]) if r["realized_r"] is not None else None,
        }

    def create_trade(self, req: CreateVirtualTradeReq, live_prices: dict[str, float]) -> dict[str, Any]:
        sym = req.symbol.strip().upper()
        if not SYMBOL_RE.match(sym):
            raise HTTPException(status_code=400, detail="标的格式无效，仅允许字母、数字及 ._^- 字符。")
        thesis = req.thesis.strip()
        if len(thesis) < 4:
            raise HTTPException(status_code=400, detail="入场逻辑 (thesis) 至少需填写 4 个字，严禁无逻辑凭感觉开单。")

        stop_dist_pct, max_risk_usd, rr_ratio, rr_warning = _validate_levels_and_compute_risk(
            req.side,
            req.entryPrice,
            req.stopLossPrice,
            req.takeProfitPrice,
            req.notionalUsd,
        )

        now = time.time()
        now_iso = iso_from_ts(now)
        trade_id = f"vt_{uuid.uuid4().hex[:12]}"
        tags = _clean_tags(req.tags)

        con = self._connect()
        try:
            con.execute(
                """
                INSERT INTO virtual_trades (
                    id, created_ts, created_at, updated_ts, updated_at,
                    symbol, market, side, status,
                    entry_price, stop_loss_price, take_profit_price,
                    notional_usd, leverage, stop_distance_pct, max_risk_usd,
                    rr_ratio, rr_warning, thesis, tags_json,
                    linked_event_id, linked_event_title, agent_session_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    trade_id,
                    now,
                    now_iso,
                    now,
                    now_iso,
                    sym,
                    req.market,
                    req.side,
                    "open",
                    float(req.entryPrice),
                    float(req.stopLossPrice),
                    float(req.takeProfitPrice) if req.takeProfitPrice is not None else None,
                    float(req.notionalUsd),
                    float(req.leverage),
                    stop_dist_pct,
                    max_risk_usd,
                    rr_ratio,
                    rr_warning,
                    thesis,
                    json.dumps(tags, ensure_ascii=False),
                    req.linkedEventId.strip() if req.linkedEventId else None,
                    req.linkedEventTitle.strip() if req.linkedEventTitle else None,
                    req.agentSessionId.strip() if req.agentSessionId else None,
                ),
            )
            con.commit()
            row = con.execute("SELECT * FROM virtual_trades WHERE id = ?", (trade_id,)).fetchone()
            assert row is not None
            return self._row_to_trade(row, live_prices)
        finally:
            con.close()

    def get_trade(self, trade_id: str, live_prices: dict[str, float]) -> dict[str, Any] | None:
        con = self._connect()
        try:
            row = con.execute("SELECT * FROM virtual_trades WHERE id = ?", (trade_id,)).fetchone()
            return self._row_to_trade(row, live_prices) if row else None
        finally:
            con.close()

    def patch_trade(
        self,
        trade_id: str,
        req: PatchVirtualTradeReq,
        live_prices: dict[str, float],
    ) -> dict[str, Any]:
        con = self._connect()
        try:
            row = con.execute("SELECT * FROM virtual_trades WHERE id = ?", (trade_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"未找到虚拟单 {trade_id}")

            side = str(row["side"])
            entry_px = float(row["entry_price"])
            new_sl = float(req.stopLossPrice) if req.stopLossPrice is not None else float(row["stop_loss_price"])
            if req.clearTakeProfit:
                new_tp = None
            elif req.takeProfitPrice is not None:
                new_tp = float(req.takeProfitPrice)
            else:
                new_tp = float(row["take_profit_price"]) if row["take_profit_price"] is not None else None

            new_notional = float(req.notionalUsd) if req.notionalUsd is not None else float(row["notional_usd"])
            new_leverage = float(req.leverage) if req.leverage is not None else float(row["leverage"] or 1.0)
            new_thesis = req.thesis.strip() if req.thesis is not None else str(row["thesis"])
            if len(new_thesis) < 4:
                raise HTTPException(status_code=400, detail="入场逻辑 (thesis) 至少需填写 4 个字。")

            stop_dist_pct, max_risk_usd, rr_ratio, rr_warning = _validate_levels_and_compute_risk(
                side, entry_px, new_sl, new_tp, new_notional
            )

            new_tags_json = (
                json.dumps(_clean_tags(req.tags), ensure_ascii=False)
                if req.tags is not None
                else str(row["tags_json"] or "[]")
            )
            new_linked_id = (
                req.linkedEventId.strip() if req.linkedEventId else None
            ) if req.linkedEventId is not None else row["linked_event_id"]
            new_linked_title = (
                req.linkedEventTitle.strip() if req.linkedEventTitle else None
            ) if req.linkedEventTitle is not None else row["linked_event_title"]

            new_status = req.status or str(row["status"])
            exit_px = float(row["exit_price"]) if row["exit_price"] is not None else None
            exit_ts = float(row["exit_ts"]) if row["exit_ts"] is not None else None
            exit_at = str(row["exit_at"]) if row["exit_at"] else None
            exit_reason = str(row["exit_reason"]) if row["exit_reason"] else None
            review_lesson = (
                req.reviewLesson.strip()
                if req.reviewLesson is not None
                else str(row["review_lesson"] or "")
            )
            realized_pnl_usd = float(row["realized_pnl_usd"]) if row["realized_pnl_usd"] is not None else None
            realized_pnl_pct = float(row["realized_pnl_pct"]) if row["realized_pnl_pct"] is not None else None
            realized_r = float(row["realized_r"]) if row["realized_r"] is not None else None

            now = time.time()
            now_iso = iso_from_ts(now)

            if new_status == "closed":
                effective_exit = float(req.exitPrice) if req.exitPrice is not None else exit_px
                if effective_exit is None or effective_exit <= 0:
                    raise HTTPException(status_code=400, detail="平仓复盘必须填写有效的平仓价格 (exitPrice > 0)。")
                exit_px = effective_exit
                if exit_ts is None:
                    exit_ts = now
                    exit_at = now_iso
                if req.exitReason is not None:
                    exit_reason = req.exitReason
                elif not exit_reason:
                    exit_reason = "other"

                pnl_pct = ((exit_px / entry_px) - 1.0) * 100.0 * (1.0 if side == "long" else -1.0)
                realized_pnl_pct = round(pnl_pct, 3)
                realized_pnl_usd = round(new_notional * (pnl_pct / 100.0), 2)
                realized_r = round(realized_pnl_usd / max_risk_usd, 2) if max_risk_usd > 0 else None
            elif req.status == "open":
                # Explicitly reopened
                exit_px = None
                exit_ts = None
                exit_at = None
                exit_reason = None
                realized_pnl_usd = None
                realized_pnl_pct = None
                realized_r = None

            con.execute(
                """
                UPDATE virtual_trades
                SET updated_ts = ?, updated_at = ?, status = ?,
                    stop_loss_price = ?, take_profit_price = ?,
                    notional_usd = ?, leverage = ?,
                    stop_distance_pct = ?, max_risk_usd = ?,
                    rr_ratio = ?, rr_warning = ?,
                    thesis = ?, tags_json = ?,
                    linked_event_id = ?, linked_event_title = ?,
                    exit_price = ?, exit_ts = ?, exit_at = ?, exit_reason = ?,
                    review_lesson = ?, realized_pnl_usd = ?, realized_pnl_pct = ?, realized_r = ?
                WHERE id = ?
                """,
                (
                    now,
                    now_iso,
                    new_status,
                    new_sl,
                    new_tp,
                    new_notional,
                    new_leverage,
                    stop_dist_pct,
                    max_risk_usd,
                    rr_ratio,
                    rr_warning,
                    new_thesis,
                    new_tags_json,
                    new_linked_id,
                    new_linked_title,
                    exit_px,
                    exit_ts,
                    exit_at,
                    exit_reason,
                    review_lesson,
                    realized_pnl_usd,
                    realized_pnl_pct,
                    realized_r,
                    trade_id,
                ),
            )
            con.commit()
            updated = con.execute("SELECT * FROM virtual_trades WHERE id = ?", (trade_id,)).fetchone()
            assert updated is not None
            return self._row_to_trade(updated, live_prices)
        finally:
            con.close()

    def delete_trade(self, trade_id: str) -> bool:
        con = self._connect()
        try:
            cur = con.execute("DELETE FROM virtual_trades WHERE id = ?", (trade_id,))
            con.commit()
            return cur.rowcount > 0
        finally:
            con.close()

    def list_trades_with_stats(
        self,
        live_prices: dict[str, float],
        status_filter: str | None = None,
        market_filter: str | None = None,
        symbol_filter: str | None = None,
    ) -> dict[str, Any]:
        con = self._connect()
        try:
            rows = con.execute("SELECT * FROM virtual_trades ORDER BY created_ts DESC").fetchall()
        finally:
            con.close()

        all_items = [self._row_to_trade(r, live_prices) for r in rows]

        # Portfolio aggregate summary across ALL virtual trades (unfiltered so equity stays accurate)
        closed_chrono = sorted(
            [t for t in all_items if t["status"] == "closed"],
            key=lambda x: (x["exitTs"] or x["createdTs"]),
        )
        open_items = [t for t in all_items if t["status"] == "open"]

        realized_pnl = 0.0
        gross_profit = 0.0
        gross_loss = 0.0
        win_cnt = 0
        loss_cnt = 0
        r_vals: list[float] = []
        equity_curve: list[dict[str, Any]] = []

        if all_items:
            earliest_ts = min(t["createdTs"] for t in all_items)
            equity_curve.append(
                {
                    "ts": earliest_ts,
                    "time": iso_from_ts(earliest_ts),
                    "equityUsd": VIRTUAL_STARTING_EQUITY_USD,
                    "cumPnlUsd": 0.0,
                    "cumR": 0.0,
                    "tradeId": None,
                    "label": "账本起点",
                }
            )

        cum_r = 0.0
        for t in closed_chrono:
            pnl = float(t["realizedPnlUsd"] or 0.0)
            realized_pnl += pnl
            if pnl > 0:
                win_cnt += 1
                gross_profit += pnl
            else:
                loss_cnt += 1
                gross_loss += pnl
            if t["realizedR"] is not None:
                rv = float(t["realizedR"])
                r_vals.append(rv)
                cum_r += rv
            equity_curve.append(
                {
                    "ts": t["exitTs"] or t["createdTs"],
                    "time": t["exitAt"] or t["createdAt"],
                    "equityUsd": round(VIRTUAL_STARTING_EQUITY_USD + realized_pnl, 2),
                    "cumPnlUsd": round(realized_pnl, 2),
                    "cumR": round(cum_r, 2),
                    "tradeId": t["id"],
                    "label": f"{t['symbol']} {t['side'].upper()} ({pnl:+.2f})",
                }
            )

        unrealized_pnl = round(sum(float(t["unrealizedPnlUsd"] or 0.0) for t in open_items), 2)
        unrealized_r = round(sum(float(t["unrealizedR"] or 0.0) for t in open_items), 2)
        total_pnl = round(realized_pnl + unrealized_pnl, 2)
        current_equity = round(VIRTUAL_STARTING_EQUITY_USD + total_pnl, 2)

        if all_items and open_items:
            now = time.time()
            equity_curve.append(
                {
                    "ts": now,
                    "time": iso_from_ts(now),
                    "equityUsd": current_equity,
                    "cumPnlUsd": total_pnl,
                    "cumR": round(cum_r + unrealized_r, 2),
                    "tradeId": None,
                    "label": "当前含浮盈亏",
                }
            )

        peak_eq = VIRTUAL_STARTING_EQUITY_USD
        max_dd_usd = 0.0
        max_dd_pct = 0.0
        for pt in equity_curve:
            eq = float(pt["equityUsd"])
            if eq > peak_eq:
                peak_eq = eq
            dd_usd = peak_eq - eq
            if dd_usd > max_dd_usd:
                max_dd_usd = dd_usd
            if peak_eq > 0:
                dd_pct = (dd_usd / peak_eq) * 100.0
                if dd_pct > max_dd_pct:
                    max_dd_pct = dd_pct

        closed_cnt = len(closed_chrono)
        win_rate = round(win_cnt / closed_cnt * 100.0, 1) if closed_cnt > 0 else None
        avg_r = round(sum(r_vals) / len(r_vals), 2) if r_vals else None
        profit_factor = (
            round(gross_profit / abs(gross_loss), 2)
            if gross_loss < 0
            else (99.9 if gross_profit > 0 else None)
        )
        low_rr_cnt = sum(1 for t in all_items if t["rrRatio"] is not None and t["rrRatio"] < MIN_RECOMMENDED_RR)
        sl_breached_cnt = sum(1 for t in open_items if t["slBreached"])

        # Apply optional query filters to returned items list
        filtered = all_items
        if status_filter and status_filter.lower() in ("open", "closed"):
            st_l = status_filter.lower()
            filtered = [t for t in filtered if t["status"] == st_l]
        if market_filter and market_filter.lower() in ("crypto", "us_equity"):
            mk_l = market_filter.lower()
            filtered = [t for t in filtered if t["market"] == mk_l]
        if symbol_filter and symbol_filter.strip():
            sym_u = symbol_filter.strip().upper()
            filtered = [t for t in filtered if t["symbol"] == sym_u]

        return {
            "summary": {
                "startingEquityUsd": VIRTUAL_STARTING_EQUITY_USD,
                "currentEquityUsd": current_equity,
                "realizedPnlUsd": round(realized_pnl, 2),
                "unrealizedPnlUsd": unrealized_pnl,
                "totalPnlUsd": total_pnl,
                "totalReturnPct": round((total_pnl / VIRTUAL_STARTING_EQUITY_USD) * 100.0, 2),
                "totalTrades": len(all_items),
                "openTrades": len(open_items),
                "closedTrades": closed_cnt,
                "winCount": win_cnt,
                "lossCount": loss_cnt,
                "winRatePct": win_rate,
                "totalRealizedR": round(cum_r, 2),
                "avgRealizedR": avg_r,
                "profitFactor": profit_factor,
                "maxDrawdownUsd": round(max_dd_usd, 2),
                "maxDrawdownPct": round(max_dd_pct, 2),
                "lowRrCount": low_rr_cnt,
                "slBreachedOpenCount": sl_breached_cnt,
            },
            "equityCurve": equity_curve,
            "items": filtered,
        }

    # ---- Timetable Event Overrides ----

    def list_event_overrides(self) -> dict[str, Any]:
        con = self._connect()
        try:
            rows = con.execute("SELECT * FROM event_overrides ORDER BY updated_ts DESC").fetchall()
        finally:
            con.close()
        items = [
            {
                "eventId": str(r["event_id"]),
                "customImpactMinutes": int(r["custom_impact_minutes"]) if r["custom_impact_minutes"] is not None else None,
                "customSeverity": str(r["custom_severity"]) if r["custom_severity"] else None,
                "personalNote": str(r["personal_note"] or ""),
                "updatedTs": float(r["updated_ts"]),
                "updatedAt": str(r["updated_at"]),
            }
            for r in rows
        ]
        return {
            "count": len(items),
            "items": items,
            "byEventId": {item["eventId"]: item for item in items},
        }

    def upsert_event_override(self, req: UpsertEventOverrideReq) -> dict[str, Any]:
        event_id = req.eventId.strip()
        note = req.personalNote.strip()
        if req.customImpactMinutes is None and req.customSeverity is None and not note:
            raise HTTPException(
                status_code=400,
                detail="请至少填写自定义影响时长、影响级别或个人备注之一；如需清除请使用恢复默认。",
            )
        now = time.time()
        now_iso = iso_from_ts(now)
        con = self._connect()
        try:
            con.execute(
                """
                INSERT INTO event_overrides (
                    event_id, custom_impact_minutes, custom_severity, personal_note, updated_ts, updated_at
                ) VALUES (?,?,?,?,?,?)
                ON CONFLICT(event_id) DO UPDATE SET
                    custom_impact_minutes = excluded.custom_impact_minutes,
                    custom_severity = excluded.custom_severity,
                    personal_note = excluded.personal_note,
                    updated_ts = excluded.updated_ts,
                    updated_at = excluded.updated_at
                """,
                (event_id, req.customImpactMinutes, req.customSeverity, note, now, now_iso),
            )
            con.commit()
        finally:
            con.close()

        return {
            "eventId": event_id,
            "customImpactMinutes": req.customImpactMinutes,
            "customSeverity": req.customSeverity,
            "personalNote": note,
            "updatedTs": now,
            "updatedAt": now_iso,
        }

    def delete_event_override(self, event_id: str) -> bool:
        con = self._connect()
        try:
            cur = con.execute("DELETE FROM event_overrides WHERE event_id = ?", (event_id.strip(),))
            con.commit()
            return cur.rowcount > 0
        finally:
            con.close()


def _wrap(data: Any, as_of: str | None = None, stale: bool = False) -> dict[str, Any]:
    return {
        "schemaVersion": JOURNAL_SCHEMA_VERSION,
        "asOf": as_of or iso_now(),
        "generatedAt": iso_now(),
        "stale": stale,
        "actionable": False,
        "safety": dict(JOURNAL_SAFETY),
        "data": data,
    }


def create_journal_router(runtime_dir: Path, data_dir: Path) -> APIRouter:
    router = APIRouter(prefix="/api/journal", tags=["journal"])
    store = JournalStore(data_dir / "journal.db")

    @router.get("/shadow-portfolio")
    def get_shadow_portfolio() -> dict[str, Any]:
        snap_path = runtime_dir / "shadow_portfolio.json"
        if not snap_path.is_file() or snap_path.is_symlink():
            return _wrap(
                {
                    "available": False,
                    "assumptions": {},
                    "summary": {
                        "startingEquityUsd": 10000.0,
                        "realizedEquityUsd": 10000.0,
                        "currentEquityUsd": 10000.0,
                        "realizedPnlUsd": 0.0,
                        "unrealizedPnlUsd": 0.0,
                        "totalPnlUsd": 0.0,
                        "totalReturnPct": 0.0,
                        "rawSignalCount": 0,
                        "dedupedSignalCount": 0,
                        "totalTrades": 0,
                        "openTrades": 0,
                        "closedTrades": 0,
                        "winCount": 0,
                        "lossCount": 0,
                        "winRatePct": None,
                        "profitFactor": None,
                        "avgNetRetPct": None,
                        "expectancyUsd": None,
                        "maxDrawdownPct": 0.0,
                    },
                    "equityCurve": [],
                    "byCoin": [],
                    "trades": [],
                },
                stale=True,
            )
        try:
            raw = json.loads(snap_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail="影子组合快照读取失败") from exc
        meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
        gen_ts = meta.get("generatedTs")
        stale = (time.time() - float(gen_ts)) > 300 if isinstance(gen_ts, (int, float)) else True
        return _wrap(raw.get("data") or {}, as_of=meta.get("asOf"), stale=stale)

    @router.get("/trades")
    def list_trades(
        status: str | None = Query(default=None, max_length=16),
        market: str | None = Query(default=None, max_length=16),
        symbol: str | None = Query(default=None, max_length=20),
    ) -> dict[str, Any]:
        live_prices = _load_live_prices(runtime_dir)
        payload = store.list_trades_with_stats(live_prices, status, market, symbol)
        payload["livePriceCount"] = len(live_prices)
        return _wrap(payload)

    @router.post("/trades", status_code=201)
    def create_trade(req: CreateVirtualTradeReq) -> dict[str, Any]:
        live_prices = _load_live_prices(runtime_dir)
        trade = store.create_trade(req, live_prices)
        return _wrap({"trade": trade})

    @router.patch("/trades/{trade_id}")
    def patch_trade(trade_id: str, req: PatchVirtualTradeReq) -> dict[str, Any]:
        live_prices = _load_live_prices(runtime_dir)
        trade = store.patch_trade(trade_id, req, live_prices)
        return _wrap({"trade": trade})

    @router.delete("/trades/{trade_id}")
    def delete_trade(trade_id: str) -> dict[str, Any]:
        deleted = store.delete_trade(trade_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"未找到虚拟单 {trade_id}")
        return _wrap({"deleted": True, "id": trade_id})

    @router.get("/event-overrides")
    def list_event_overrides() -> dict[str, Any]:
        return _wrap(store.list_event_overrides())

    @router.post("/event-overrides")
    def upsert_event_override(req: UpsertEventOverrideReq) -> dict[str, Any]:
        item = store.upsert_event_override(req)
        return _wrap({"override": item})

    @router.delete("/event-overrides/{event_id:path}")
    def delete_event_override(event_id: str) -> dict[str, Any]:
        deleted = store.delete_event_override(event_id)
        return _wrap({"deleted": deleted, "eventId": event_id.strip()})

    return router
