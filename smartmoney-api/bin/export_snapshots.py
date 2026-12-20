#!/usr/bin/env python3
"""Read-only snapshot exporter for Sam Trader V2 (Smart Money + Dry-Run Portfolio).

Reads smart-money SQLite WAL databases, tg-watch messages, and Freqtrade dry-run
SQLite strictly in read-only mode on the host, then atomically writes compact
JSON snapshots into tmpfs (/run/user/<uid>/sam-smartmoney) for zero microSD wear.

Never touches exchange credentials, Discord tokens, or live order endpoints.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SMARTMONEY_API_ROOT = Path(__file__).resolve().parents[1]
if str(_SMARTMONEY_API_ROOT) not in sys.path:
    sys.path.insert(0, str(_SMARTMONEY_API_ROOT))

from app.calibration_v2 import compute_v2_calibration, project_v2_shadow_portfolio


CORE_COINS = ("BTC", "ETH", "SOL", "HYPE", "ZEC", "DOGE", "SUI", "TRX")
SCORE_WEIGHTS = {
    "市场趋势": {"weight": 26, "ic": 0.037, "note": "上涨/下跌均为正"},
    "聪明钱共识": {"weight": 20, "ic": None, "note": "待线上样本校准"},
    "衍生品": {"weight": 24, "ic": 0.140, "note": "下跌 IC +0.140；震荡 |regime|<=3% 自动折半"},
    "关键位置": {"weight": 8, "ic": -0.064, "note": "三种行情均负，已从 15 降权至 8"},
    "量能资金流": {"weight": 12, "ic": 0.014, "note": "基于 4h CVD 统计"},
    "消息面": {"weight": 10, "ic": None, "note": "待商业新闻源与线上样本校准"},
}
CALIBRATION_BASELINE = {
    "windowDays": 180,
    "coins": ["BTC", "ETH", "SOL"],
    "roundTripFeePct": 0.09,
    "unfilteredWinRatePct": 39.5,
    "unfilteredRawEvPct": -0.002,
    "unfilteredNetEvPct": -0.068,
    "topQuintileNetEvPct": 0.280,
    "bottomQuintileNetEvPct": -0.294,
    "rrGateMin": 1.2,
    "rrGateCapScore": 55,
    "pushThreshold": 70,
}


def now_ts() -> float:
    return time.time()


def normalize_ts(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        if not math.isfinite(num) or num <= 0:
            return None
        return num / 1000.0 if num > 1e11 else num
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return normalize_ts(float(text))
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.timestamp()
    except ValueError:
        return None


def iso_from_ts(ts: float | None) -> str | None:
    if ts is None or not math.isfinite(ts):
        return None
    return datetime.fromtimestamp(ts, tz=UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def safe_float(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def open_ro_db(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    con = sqlite3.connect(str(path), timeout=5.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    con.execute("PRAGMA busy_timeout = 5000")
    return con


def load_json_file(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, target)
    finally:
        try:
            os.unlink(tmp_path)
        except FileNotFoundError:
            pass


def short_addr(addr: str) -> str:
    text = str(addr or "")
    if len(text) <= 14:
        return text
    return f"{text[:6]}…{text[-4:]}"


def has_table_index(con: sqlite3.Connection, table_name: str, col_fragment: str) -> bool:
    """Return True if an explicit index on `table_name` contains `col_fragment` in its DDL."""
    try:
        rows = con.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
            (table_name,),
        ).fetchall()
        needle = col_fragment.lower()
        return any(needle in str(r["sql"]).lower() for r in rows)
    except sqlite3.Error:
        return False


def _infer_whale_category(w: dict[str, Any]) -> str:
    explicit = str(w.get("category") or "").strip().lower()
    if explicit:
        return explicit
    if str(w.get("mode") or "").strip().lower() == "silent":
        return "archive"
    role = str(w.get("role") or w.get("purpose") or "")
    if "做市" in role:
        return "market_maker"
    if "知名" in role or "网红" in role or "KOL" in role.upper():
        return "famous_trader"
    if "聪明钱" in role or "波段" in role:
        return "smart_money"
    return "whale"


def _normalize_binance_positions(raw_positions: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_positions, list):
        return []
    out: list[dict[str, Any]] = []
    for p in raw_positions:
        if not isinstance(p, dict):
            continue
        sym = str(p.get("symbol") or p.get("instId") or "").strip().upper()
        if not sym:
            continue
        amt = safe_float(p.get("positionAmount", p.get("size", 0.0)))
        raw_side = str(p.get("positionSide") or p.get("side") or p.get("posSide") or "").strip().lower()
        if raw_side in ("long", "short"):
            side = raw_side
        elif raw_side == "both":
            side = "long" if amt >= 0 else "short"
        else:
            side = "long" if amt >= 0 else "short"
        entry = safe_float(p.get("entryPrice", p.get("openAvgPx", 0.0)))
        mark = safe_float(p.get("markPrice", p.get("markPx", 0.0)))
        notional = abs(safe_float(p.get("notionalValue", p.get("notional", 0.0))))
        if notional <= 0 and abs(amt) > 0 and (mark > 0 or entry > 0):
            notional = abs(amt * (mark or entry))
        upl = safe_float(p.get("unrealizedProfit", p.get("unrealizedPnl", p.get("upl", 0.0))))
        collateral = safe_float(p.get("collateral", p.get("margin", 0.0)))
        lev = safe_float(p.get("leverage", p.get("lever", 0.0)))
        roe_pct = round((upl / collateral) * 100.0, 2) if collateral > 0 else None
        out.append(
            {
                "symbol": sym,
                "positionSide": side,
                "positionAmount": round(amt, 6),
                "entryPrice": round(entry, 6),
                "markPrice": round(mark, 6),
                "unrealizedProfitUsd": round(upl, 2),
                "leverage": round(lev, 2),
                "notionalUsd": round(notional, 2),
                "collateralUsd": round(collateral, 2),
                "isolated": bool(p.get("isolated", False)),
                "roePct": roe_pct,
            }
        )
    out.sort(key=lambda item: item["notionalUsd"], reverse=True)
    return out[:30]


def spearman_corr(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3 or len(ys) != n or len(set(xs)) < 2 or len(set(ys)) < 2:
        return None

    def rank(arr: list[float]) -> list[float]:
        order = sorted(range(n), key=lambda i: arr[i])
        rk = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and arr[order[j + 1]] == arr[order[i]]:
                j += 1
            avg = (i + j) / 2.0 + 1.0
            for k in range(i, j + 1):
                rk[order[k]] = avg
            i = j + 1
        return rk

    rx = rank(xs)
    ry = rank(ys)
    mx = sum(rx) / n
    my = sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den_x = sum((a - mx) ** 2 for a in rx)
    den_y = sum((b - my) ** 2 for b in ry)
    den = math.sqrt(den_x * den_y)
    if den <= 0:
        return None
    return round(max(-1.0, min(1.0, num / den)), 4)


def export_calibration_analytics(sm_root: Path) -> dict[str, Any]:
    """Compute unlocked online score_eval bucket stats, 6-dim Spearman IC, and cumulative curve."""
    fee = float(CALIBRATION_BASELINE["roundTripFeePct"])
    con = open_ro_db(sm_root / "calib.db")
    dim_order = list(SCORE_WEIGHTS.keys())
    empty_weights = {
        k: {**v, "onlineIc": None, "onlineSampleCount": 0, "onlineNonZeroCount": 0}
        for k, v in SCORE_WEIGHTS.items()
    }
    if con is None:
        v2_cal = compute_v2_calibration(sm_root / "calib.db", fee_pct=fee)
        return {
            "available": False,
            "weights": empty_weights,
            "baseline": CALIBRATION_BASELINE,
            "scoreLogCount": 0,
            "scoreEvalCount": 0,
            "maturedPendingCount": 0,
            "histogram": {"lt60": 0, "60_69": 0, "70_84": 0, "gte85": 0},
            "onlineSummary": None,
            "onlineBuckets": [],
            "byDirection": [],
            "byCoin": [],
            "dimensionOnlineIc": [],
            "cumulativeCurve": [],
            "inversionAlert": v2_cal["inversionAlert"],
            "v2Calibration": v2_cal,
        }

    now_i = int(now_ts())
    histogram = {"lt60": 0, "60_69": 0, "70_84": 0, "gte85": 0}
    try:
        score_log_count = int(con.execute("SELECT COUNT(*) FROM score_log").fetchone()[0])
        score_eval_count = int(con.execute("SELECT COUNT(*) FROM score_eval").fetchone()[0])
        matured_pending = int(
            con.execute(
                "SELECT COUNT(*) FROM score_log WHERE ts <= ? "
                "AND NOT EXISTS (SELECT 1 FROM score_eval e WHERE e.ts=score_log.ts "
                "AND e.coin=score_log.coin AND e.dir=score_log.dir)",
                (now_i - 86400,),
            ).fetchone()[0]
        )
        for row in con.execute("SELECT total FROM score_log"):
            val = safe_float(row["total"])
            if val >= 85:
                histogram["gte85"] += 1
            elif val >= 70:
                histogram["70_84"] += 1
            elif val >= 60:
                histogram["60_69"] += 1
            else:
                histogram["lt60"] += 1

        joined_rows = con.execute(
            """
            SELECT e.ts, e.coin, e.dir, e.total, e.ret, e.label, l.parts
            FROM score_eval e
            LEFT JOIN score_log l ON l.ts = e.ts AND l.coin = e.coin AND l.dir = e.dir
            ORDER BY e.ts ASC
            """
        ).fetchall()
    finally:
        con.close()

    eval_items: list[dict[str, Any]] = []
    for r in joined_rows:
        ts = normalize_ts(r["ts"])
        ret = safe_float(r["ret"])
        total = safe_float(r["total"])
        parts: dict[str, float] = {}
        if r["parts"]:
            try:
                raw_p = json.loads(r["parts"])
                if isinstance(raw_p, dict):
                    parts = {str(k): safe_float(v) for k, v in raw_p.items()}
            except ValueError:
                parts = {}
        eval_items.append(
            {
                "ts": ts,
                "coin": str(r["coin"]).upper(),
                "dir": str(r["dir"]).lower(),
                "total": total,
                "ret": ret,
                "label": str(r["label"] or "open"),
                "parts": parts,
            }
        )

    def summarize_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(rows)
        if n == 0:
            return {
                "count": 0,
                "winCount": 0,
                "lossCount": 0,
                "openCount": 0,
                "winRatePct": None,
                "avgRetPct": None,
                "netEvPct": None,
                "medianRetPct": None,
            }
        rets = [x["ret"] for x in rows]
        wins = sum(1 for x in rows if x["ret"] > 0)
        win_lbl = sum(1 for x in rows if x["label"] == "win")
        loss_lbl = sum(1 for x in rows if x["label"] == "loss")
        open_lbl = n - win_lbl - loss_lbl
        avg_r = sum(rets) / n
        sorted_r = sorted(rets)
        med = sorted_r[n // 2] if n % 2 == 1 else (sorted_r[n // 2 - 1] + sorted_r[n // 2]) / 2.0
        return {
            "count": n,
            "winCount": win_lbl,
            "lossCount": loss_lbl,
            "openCount": open_lbl,
            "winRatePct": round(wins / n * 100.0, 1),
            "avgRetPct": round(avg_r, 3),
            "netEvPct": round(avg_r - fee, 3),
            "medianRetPct": round(med, 3),
        }

    overall = summarize_group(eval_items)
    online_summary = (
        {
            **overall,
            "totalEvaluated": len(eval_items),
            "earliestEvalAt": iso_from_ts(eval_items[0]["ts"]) if eval_items else None,
            "latestEvalAt": iso_from_ts(eval_items[-1]["ts"]) if eval_items else None,
        }
        if eval_items
        else None
    )

    bucket_specs = (
        ("lt60", "<60 不建议", 0, 60),
        ("60_69", "60-69 观察", 60, 70),
        ("70_84", "70-84 等触发", 70, 85),
        ("gte85", "≥85 重点研究", 85, 101),
    )
    online_buckets = []
    for bkey, blabel, lo, hi in bucket_specs:
        seg = [x for x in eval_items if lo <= x["total"] < hi]
        online_buckets.append({"key": bkey, "label": blabel, "minScore": lo, "maxScore": hi - 1, **summarize_group(seg)})

    by_direction = []
    for d in ("long", "short"):
        seg = [x for x in eval_items if x["dir"] == d]
        if seg:
            by_direction.append({"direction": d, **summarize_group(seg)})

    by_coin_map: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for x in eval_items:
        by_coin_map[x["coin"]].append(x)
    by_coin = sorted(
        ({"coin": coin, **summarize_group(rows)} for coin, rows in by_coin_map.items()),
        key=lambda item: item["count"],
        reverse=True,
    )[:16]

    # Per-dimension online Spearman IC across all 6 dimensions
    with_parts = [x for x in eval_items if x["parts"]]
    dim_online_ic: list[dict[str, Any]] = []
    enriched_weights: dict[str, Any] = {}
    for dim in dim_order:
        meta = SCORE_WEIGHTS[dim]
        xs = [safe_float(x["parts"].get(dim), 0.0) for x in with_parts]
        ys = [x["ret"] for x in with_parts]
        nz_rows = [x["ret"] for x, v in zip(with_parts, xs) if v > 0]
        z_rows = [x["ret"] for x, v in zip(with_parts, xs) if v <= 0]
        ic_val = spearman_corr(xs, ys)
        if len(with_parts) < 10:
            st_note = "线上有效样本不足 10 条"
        elif len(nz_rows) == 0:
            st_note = "线上样本该维全为 0（待 Phase 3 消息面入分）"
        elif ic_val is None:
            st_note = "得分方差不足，无法计算秩相关"
        elif ic_val >= 0.03:
            st_note = "线上正相关有效"
        elif ic_val <= -0.03:
            st_note = "线上显著负相关（建议降权/反向审视）"
        else:
            st_note = "线上接近中性（继续攒样本）"

        dim_online_ic.append(
            {
                "dimension": dim,
                "weight": meta["weight"],
                "backtestIc": meta["ic"],
                "onlineIc": ic_val,
                "sampleCount": len(with_parts),
                "nonZeroCount": len(nz_rows),
                "meanScore": round(sum(xs) / len(xs), 2) if xs else 0.0,
                "avgRetWhenActivePct": round(sum(nz_rows) / len(nz_rows), 3) if nz_rows else None,
                "avgRetWhenZeroPct": round(sum(z_rows) / len(z_rows), 3) if z_rows else None,
                "statusNote": st_note,
            }
        )
        enriched_weights[dim] = {
            **meta,
            "onlineIc": ic_val,
            "onlineSampleCount": len(with_parts),
            "onlineNonZeroCount": len(nz_rows),
        }

    # Chronological 6-hour cumulative curve (up to 64 points)
    curve: list[dict[str, Any]] = []
    if eval_items:
        buckets_6h: dict[int, list[dict[str, Any]]] = collections.defaultdict(list)
        for x in eval_items:
            if x["ts"]:
                buckets_6h[int(x["ts"] // (6 * 3600)) * (6 * 3600)].append(x)
        cum_n = 0
        cum_wins = 0
        cum_ret_sum = 0.0
        top70_n = 0
        top70_ret_sum = 0.0
        for bts in sorted(buckets_6h.keys()):
            seg = buckets_6h[bts]
            seg_n = len(seg)
            seg_sum = sum(x["ret"] for x in seg)
            cum_n += seg_n
            cum_wins += sum(1 for x in seg if x["ret"] > 0)
            cum_ret_sum += seg_sum
            seg_top = [x for x in seg if x["total"] >= 70]
            top70_n += len(seg_top)
            top70_ret_sum += sum(x["ret"] for x in seg_top)
            curve.append(
                {
                    "ts": bts,
                    "time": iso_from_ts(float(bts)),
                    "count": seg_n,
                    "cumCount": cum_n,
                    "periodAvgRetPct": round(seg_sum / seg_n, 3),
                    "cumAvgNetEvPct": round((cum_ret_sum / cum_n) - fee, 3),
                    "cumWinRatePct": round(cum_wins / cum_n * 100.0, 1),
                    "top70CumNetEvPct": round((top70_ret_sum / top70_n) - fee, 3) if top70_n > 0 else None,
                }
            )
        curve = curve[-64:]

    v2_cal = compute_v2_calibration(sm_root / "calib.db", fee_pct=fee)

    return {
        "available": score_log_count > 0 or score_eval_count > 0,
        "weights": enriched_weights,
        "baseline": CALIBRATION_BASELINE,
        "scoreLogCount": score_log_count,
        "scoreEvalCount": score_eval_count,
        "maturedPendingCount": matured_pending,
        "histogram": histogram,
        "onlineSummary": online_summary,
        "onlineBuckets": online_buckets,
        "byDirection": by_direction,
        "byCoin": by_coin,
        "dimensionOnlineIc": dim_online_ic,
        "cumulativeCurve": curve,
        "inversionAlert": v2_cal["inversionAlert"],
        "v2Calibration": v2_cal,
    }


def export_event_study(es_db_path: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Read precomputed Phase 3B event_study.sqlite (read-only, zero network)."""
    con = open_ro_db(es_db_path)
    if con is None:
        return (
            {
                "available": False,
                "asOf": None,
                "summary": {
                    "eventsScanned": 0,
                    "outcomesComputed": 0,
                    "calibratedCategories": 0,
                    "totalCategories": 0,
                    "phase4LastEmitDate": None,
                    "phase4LastBatch": None,
                },
                "categories": [],
                "recentOutcomes": [],
            },
            {},
            {},
        )

    categories_out: list[dict[str, Any]] = []
    cat_by_key: dict[str, dict[str, Any]] = {}
    recent_outcomes: list[dict[str, Any]] = []
    outcome_by_id: dict[str, dict[str, Any]] = {}

    try:
        meta = {str(r["k"]): str(r["v"]) for r in con.execute("SELECT k, v FROM meta")}
        cat_rows = con.execute("SELECT * FROM category_stats ORDER BY sample_count DESC, category ASC").fetchall()
        for r in cat_rows:
            cat_key = str(r["category"])
            item = {
                "category": cat_key,
                "label": str(r["label"]),
                "swimlane": str(r["swimlane"]),
                "sampleCount": int(r["sample_count"]),
                "horizons": {
                    "1h": {
                        "n": int(r["n_1h"]),
                        "avgRetPct": r["ret_1h_avg"],
                        "medRetPct": r["ret_1h_med"],
                        "winRatePct": r["win_rate_1h"],
                    },
                    "4h": {
                        "n": int(r["n_4h"]),
                        "avgRetPct": r["ret_4h_avg"],
                        "medRetPct": r["ret_4h_med"],
                        "winRatePct": r["win_rate_4h"],
                    },
                    "24h": {
                        "n": int(r["n_24h"]),
                        "avgRetPct": r["ret_24h_avg"],
                        "medRetPct": r["ret_24h_med"],
                        "winRatePct": r["win_rate_24h"],
                    },
                    "7d": {
                        "n": int(r["n_7d"]),
                        "avgRetPct": r["ret_7d_avg"],
                        "medRetPct": r["ret_7d_med"],
                        "winRatePct": r["win_rate_7d"],
                    },
                },
                "mfe24hAvgPct": r["mfe_24h_avg"],
                "mae24hAvgPct": r["mae_24h_avg"],
                "mfe7dAvgPct": r["mfe_7d_avg"],
                "mae7dAvgPct": r["mae_7d_avg"],
                "volAmpRatio": r["vol_amp_ratio"],
                "medianPeakHours": r["median_peak_hours"],
                "calibratedLeadMinutes": int(r["calibrated_lead_minutes"]),
                "calibratedDecayMinutes": int(r["calibrated_decay_minutes"]),
                "isCalibrated": bool(r["is_calibrated"]),
            }
            categories_out.append(item)
            cat_by_key[cat_key] = item

        label_map = {k: v["label"] for k, v in cat_by_key.items()}
        out_rows = con.execute("SELECT * FROM event_outcomes ORDER BY event_ts DESC").fetchall()
        per_cat_count: dict[str, int] = collections.defaultdict(int)
        recent_seen: set[str] = set()
        for idx_row, r in enumerate(out_rows):
            ev_id = str(r["event_id"])
            cat_key = str(r["category"])
            rec = {
                "eventId": ev_id,
                "category": cat_key,
                "categoryLabel": label_map.get(cat_key, cat_key),
                "swimlane": str(r["swimlane"]),
                "source": str(r["source"]),
                "title": str(r["title"]),
                "symbol": str(r["symbol"]),
                "market": str(r["market"]),
                "eventAt": str(r["event_at"]),
                "eventTs": int(r["event_ts"]),
                "direction": int(r["direction"]),
                "severity": str(r["severity"]),
                "anchorPrice": round(safe_float(r["anchor_price"]), 6),
                "resolution": str(r["resolution"]),
                "ret1hPct": r["ret_1h"],
                "ret4hPct": r["ret_4h"],
                "ret24hPct": r["ret_24h"],
                "ret7dPct": r["ret_7d"],
                "mfe24hPct": r["mfe_24h"],
                "mae24hPct": r["mae_24h"],
                "mfe7dPct": r["mfe_7d"],
                "mae7dPct": r["mae_7d"],
                "volAmpRatio": r["vol_amp_ratio"],
                "peakHours": r["peak_hours"],
            }
            # Include global latest 120 PLUS at least 20 per category so every matrix drill-down has data
            if (idx_row < 120 or per_cat_count[cat_key] < 20) and ev_id not in recent_seen and len(recent_outcomes) < 300:
                recent_outcomes.append(rec)
                recent_seen.add(ev_id)
                per_cat_count[cat_key] += 1
            outcome_by_id[ev_id] = rec
            # Also index by base id (strip trailing :SYM only when suffix is an alphabetic ticker, not a unix ts)
            if ":" in ev_id:
                base_id, suffix = ev_id.rsplit(":", 1)
                if suffix and not suffix.isdigit():
                    outcome_by_id.setdefault(base_id, rec)
    finally:
        con.close()

    return (
        {
            "available": bool(recent_outcomes or any(c["sampleCount"] > 0 for c in categories_out)),
            "asOf": meta.get("as_of_iso"),
            "summary": {
                "eventsScanned": int(meta.get("events_scanned") or 0),
                "outcomesComputed": int(meta.get("outcomes_computed") or 0),
                "calibratedCategories": int(meta.get("calibrated_categories") or 0),
                "totalCategories": sum(1 for c in categories_out if c["sampleCount"] > 0),
                "phase4LastEmitDate": meta.get("phase4_last_emit_date"),
                "phase4LastBatch": meta.get("phase4_last_batch"),
            },
            "categories": categories_out,
            "recentOutcomes": recent_outcomes,
        },
        cat_by_key,
        outcome_by_id,
    )


def extract_symbols(text: str) -> list[str]:
    upper = text.upper()
    found: list[str] = []
    for sym in ("BTC", "ETH", "SOL", "HYPE", "ZEC", "DOGE", "SUI", "TRX", "XRP", "BNB", "NVDA", "TSLA", "MSTR", "COIN", "SPY", "QQQ"):
        if re.search(rf"(?<![A-Z0-9])\$?{sym}(?![A-Z0-9])", upper):
            found.append(sym)
    return found[:6]


def export_whales(
    sm_root: Path,
    cfg: dict[str, Any],
    cache: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], float | None]:
    wallets_cfg = cfg.get("hl_wallets", [])
    by_addr: dict[str, dict[str, Any]] = {}
    for w in wallets_cfg:
        addr = str(w.get("addr", "")).lower()
        if addr:
            by_addr[addr] = w

    con = open_ro_db(sm_root / "wallets.db")
    if con is None:
        return {
            "available": False,
            "summary": {
                "totalCount": 0,
                "activeCount": 0,
                "wakeCount": 0,
                "silentCount": 0,
                "recentActive7dCount": 0,
                "categoryCounts": {},
            },
            "whales": [],
            "consensus": [],
            "recentFills": [],
            "recentLedger": [],
        }, [], None

    now = now_ts()
    whales_out: list[dict[str, Any]] = []
    consensus_map: dict[str, dict[str, Any]] = {}
    recent_fills: list[dict[str, Any]] = []
    recent_ledger: list[dict[str, Any]] = []
    timeline_events: list[dict[str, Any]] = []
    latest_snap_ts: float | None = None
    kv_last_fill: dict[str, float] = {}
    kv_checked: dict[str, float] = {}

    try:
        # 1. Read kv timestamps (tiny table, <0.2ms) for lastFillAt & fills cache invalidation
        try:
            for kr in con.execute("SELECT k, v FROM kv WHERE k LIKE 'hl_last_ts:%' OR k LIKE 'hl_checked:%'"):
                k = str(kr["k"])
                ts_val = normalize_ts(kr["v"])
                if not ts_val:
                    continue
                if k.startswith("hl_last_ts:"):
                    kv_last_fill[k.split(":", 1)[1].lower()] = ts_val
                elif k.startswith("hl_checked:"):
                    kv_checked[k.split(":", 1)[1].lower()] = ts_val
        except sqlite3.Error:
            pass

        # 2. Fetch latest snapshot per configured wallet without full-scanning 80MB snapshots table
        snaps_by_addr: dict[str, dict[str, Any]] = {}
        has_snap_idx = has_table_index(con, "snapshots", "(addr")
        if has_snap_idx and by_addr:
            for addr in by_addr:
                row = con.execute(
                    "SELECT addr, ts, payload FROM snapshots WHERE addr = ? ORDER BY ts DESC LIMIT 1",
                    (addr,),
                ).fetchone()
                if row:
                    snaps_by_addr[addr] = {"addr": str(row["addr"]).lower(), "ts": row["ts"], "payload": row["payload"]}
        else:
            # Fast tail scan from rowid B-tree end (~5-15ms) covers all active wallets
            tail_rows = con.execute(
                "SELECT addr, ts, payload FROM snapshots ORDER BY rowid DESC LIMIT 4000"
            ).fetchall()
            for r in tail_rows:
                a = str(r["addr"] or "").lower()
                if a not in snaps_by_addr:
                    snaps_by_addr[a] = {"addr": a, "ts": r["ts"], "payload": r["payload"]}

        missing_addrs = [a for a in by_addr if a not in snaps_by_addr]
        if missing_addrs:
            dormant_cache = cache.setdefault("whales_dormant_snaps", {}) if isinstance(cache, dict) else {}
            still_missing: list[str] = []
            for a in missing_addrs:
                ent = dormant_cache.get(a)
                if isinstance(ent, dict) and (now - safe_float(ent.get("cached_ts"))) < 900:
                    if ent.get("payload") is not None:
                        snaps_by_addr[a] = {"addr": a, "ts": ent.get("ts"), "payload": ent.get("payload")}
                else:
                    still_missing.append(a)
            if still_missing:
                placeholders = ",".join("?" for _ in still_missing)
                fallback_rows = con.execute(
                    f"""
                    SELECT s.addr, s.ts, s.payload
                    FROM snapshots s
                    INNER JOIN (
                        SELECT LOWER(addr) AS laddr, MAX(ts) AS max_ts
                        FROM snapshots
                        WHERE LOWER(addr) IN ({placeholders})
                        GROUP BY LOWER(addr)
                    ) m ON LOWER(s.addr) = m.laddr AND s.ts = m.max_ts
                    """,
                    tuple(still_missing),
                ).fetchall()
                found_fb: dict[str, dict[str, Any]] = {}
                for r in fallback_rows:
                    a = str(r["addr"] or "").lower()
                    found_fb[a] = {"addr": a, "ts": r["ts"], "payload": r["payload"]}
                for a in still_missing:
                    if a in found_fb:
                        snaps_by_addr[a] = found_fb[a]
                        dormant_cache[a] = {"ts": found_fb[a]["ts"], "payload": found_fb[a]["payload"], "cached_ts": now}
                    else:
                        dormant_cache[a] = {"ts": None, "payload": None, "cached_ts": now}

        category_counts: dict[str, int] = collections.Counter()
        active_cnt = 0
        wake_cnt = 0
        silent_cnt = 0
        recent_7d_cnt = 0

        for w in wallets_cfg:
            addr = str(w.get("addr", "")).lower()
            alias = str(w.get("alias") or short_addr(addr))
            row = snaps_by_addr.get(addr)
            ts = normalize_ts(row["ts"]) if row else None
            if ts and (latest_snap_ts is None or ts > latest_snap_ts):
                latest_snap_ts = ts
            payload = {}
            if row and row["payload"]:
                try:
                    payload = json.loads(row["payload"])
                except ValueError:
                    payload = {}

            raw_positions = payload.get("positions") or {}
            positions_list: list[dict[str, Any]] = []
            long_usd = 0.0
            short_usd = 0.0
            total_upnl = 0.0
            mode_str = str(w.get("mode") or "normal").strip().lower()
            is_active_trader = mode_str != "silent"
            category = _infer_whale_category(w)
            tags = [str(t).strip() for t in (w.get("tags") or []) if str(t).strip()]
            x_handle = str(w.get("x_handle") or "").strip().lstrip("@") or None
            source_str = str(w.get("source") or "").strip() or None
            last_fill_ts = kv_last_fill.get(addr)

            if mode_str == "silent":
                silent_cnt += 1
                activity_status = "archived"
            elif mode_str == "wake":
                wake_cnt += 1
                activity_status = "active" if (last_fill_ts and (now - last_fill_ts) <= 7 * 86400) else "dormant"
            else:
                active_cnt += 1
                if last_fill_ts and (now - last_fill_ts) <= 7 * 86400:
                    activity_status = "active"
                elif last_fill_ts and (now - last_fill_ts) <= 30 * 86400:
                    activity_status = "recent"
                elif raw_positions:
                    activity_status = "recent"
                else:
                    activity_status = "dormant"

            if last_fill_ts and (now - last_fill_ts) <= 7 * 86400 and mode_str != "silent":
                recent_7d_cnt += 1
            category_counts[category] += 1

            for coin, pos in raw_positions.items():
                if not isinstance(pos, dict):
                    continue
                szi = safe_float(pos.get("szi"))
                notional = abs(safe_float(pos.get("notional")))
                if notional < 1.0 and abs(szi) == 0:
                    continue
                side = "long" if szi >= 0 else "short"
                upnl = safe_float(pos.get("upnl"))
                total_upnl += upnl
                if side == "long":
                    long_usd += notional
                else:
                    short_usd += notional
                positions_list.append(
                    {
                        "coin": str(coin),
                        "side": side,
                        "size": round(szi, 6),
                        "notionalUsd": round(notional, 2),
                        "entryPrice": round(safe_float(pos.get("entry")), 6),
                        "unrealizedPnlUsd": round(upnl, 2),
                        "leverage": safe_float(pos.get("lev")),
                        "liqPrice": round(safe_float(pos.get("liq")), 6) if pos.get("liq") else None,
                        "roePct": round(safe_float(pos.get("roe")), 2),
                    }
                )
                if is_active_trader and notional >= 100_000:
                    entry = consensus_map.setdefault(
                        str(coin),
                        {
                            "coin": str(coin),
                            "longCount": 0,
                            "shortCount": 0,
                            "longNotionalUsd": 0.0,
                            "shortNotionalUsd": 0.0,
                            "whales": [],
                        },
                    )
                    if side == "long":
                        entry["longCount"] += 1
                        entry["longNotionalUsd"] += notional
                    else:
                        entry["shortCount"] += 1
                        entry["shortNotionalUsd"] += notional
                    entry["whales"].append(
                        {
                            "alias": alias,
                            "side": side,
                            "notionalUsd": round(notional, 2),
                            "role": str(w.get("role") or ""),
                            "category": category,
                        }
                    )

            positions_list.sort(key=lambda item: item["notionalUsd"], reverse=True)
            whales_out.append(
                {
                    "alias": alias,
                    "address": addr,
                    "shortAddress": short_addr(addr),
                    "role": str(w.get("role") or w.get("purpose") or "tracked"),
                    "category": category,
                    "tags": tags,
                    "xHandle": x_handle,
                    "source": source_str,
                    "mode": mode_str,
                    "activityStatus": activity_status,
                    "note": str(w.get("note") or ""),
                    "everyMin": int(w.get("every_min") or 10),
                    "suppressMin": int(w.get("suppress_min") or 30),
                    "minDeltaUsd": safe_float(w.get("min_delta_usd")),
                    "updatedAt": iso_from_ts(ts),
                    "updatedTs": ts,
                    "lastFillAt": iso_from_ts(last_fill_ts),
                    "lastFillTs": last_fill_ts,
                    "checkedAt": iso_from_ts(kv_checked.get(addr)),
                    "accountValueUsd": round(safe_float(payload.get("account_value")), 2),
                    "positionCount": len(positions_list),
                    "longNotionalUsd": round(long_usd, 2),
                    "shortNotionalUsd": round(short_usd, 2),
                    "netNotionalUsd": round(long_usd - short_usd, 2),
                    "totalUnrealizedPnlUsd": round(total_upnl, 2),
                    "positions": positions_list[:40],
                }
            )

        # Keep active & famous traders first, wake next, silent archived last
        mode_order = {"normal": 0, "active": 0, "wake": 1, "silent": 2}
        whales_out.sort(
            key=lambda x: (
                mode_order.get(x["mode"], 0),
                0 if x["activityStatus"] == "active" else 1 if x["activityStatus"] == "recent" else 2,
                -x["accountValueUsd"],
            )
        )

        # 3. Recent fills + significant timeline fills (fast indexed path OR tmpfs-cached unindexed fallback)
        cutoff_120d = now - 120 * 86400
        has_fills_ts_idx = has_table_index(con, "fills", "(ts")
        max_kv_fill_ts = max(kv_last_fill.values(), default=0.0)
        fills_cache = cache.get("whales_fills") if isinstance(cache, dict) else None
        raw_recent_rows: list[dict[str, Any]] = []
        raw_big_rows: list[dict[str, Any]] = []

        if has_fills_ts_idx:
            # Indexed path: recent fills take <1ms; big_fills uses incremental delta via ix_fills_ts (<2ms steady-state)
            max_ts_raw = con.execute("SELECT MAX(ts) FROM fills").fetchone()[0]
            cutoff_db = int(cutoff_120d * 1000) if (max_ts_raw and float(max_ts_raw) > 1e11) else int(cutoff_120d)
            for r in con.execute(
                "SELECT tid, addr, ts, coin, dir, sz, px, pnl, fee FROM fills ORDER BY ts DESC LIMIT 180"
            ).fetchall():
                raw_recent_rows.append(dict(r))

            big_cache = cache.get("whales_big_fills") if isinstance(cache, dict) else None
            can_delta_big = (
                isinstance(big_cache, dict)
                and big_cache.get("max_ts_raw") is not None
                and isinstance(big_cache.get("rows"), list)
                and (now - safe_float(big_cache.get("full_ts"))) < 1800
            )
            if can_delta_big and max_ts_raw is not None:
                prev_max_ts = big_cache["max_ts_raw"]
                raw_big_rows = list(big_cache["rows"])
                if float(max_ts_raw) > float(prev_max_ts):
                    delta_rows = [
                        dict(r)
                        for r in con.execute(
                            """
                            SELECT tid, addr, ts, coin, dir, sz, px, pnl
                            FROM fills
                            WHERE ts > ? AND (ABS(sz * px) >= 150000 OR ABS(pnl) >= 15000)
                            ORDER BY ts DESC LIMIT 200
                            """,
                            (prev_max_ts,),
                        ).fetchall()
                    ]
                    if delta_rows:
                        seen_tids = {int(b["tid"]) for b in raw_big_rows if "tid" in b}
                        fresh = [r for r in delta_rows if int(r["tid"]) not in seen_tids]
                        raw_big_rows = (fresh + raw_big_rows)[:800]
                if isinstance(cache, dict):
                    cache["whales_big_fills"] = {
                        "max_ts_raw": max_ts_raw,
                        "full_ts": safe_float(big_cache.get("full_ts"), now),
                        "rows": raw_big_rows,
                    }
            else:
                for r in con.execute(
                    """
                    SELECT tid, addr, ts, coin, dir, sz, px, pnl
                    FROM fills
                    WHERE ts >= ? AND (ABS(sz * px) >= 150000 OR ABS(pnl) >= 15000)
                    ORDER BY ts DESC LIMIT 800
                    """,
                    (cutoff_db,),
                ).fetchall():
                    raw_big_rows.append(dict(r))
                if isinstance(cache, dict) and max_ts_raw is not None:
                    cache["whales_big_fills"] = {
                        "max_ts_raw": max_ts_raw,
                        "full_ts": now,
                        "rows": raw_big_rows,
                    }
        else:
            # Unindexed 400MB fallback: avoid 2x full-table microSD scans every 60s
            cache_valid_recent = (
                isinstance(fills_cache, dict)
                and fills_cache.get("max_kv_fill_ts") == max_kv_fill_ts
                and (now - safe_float(fills_cache.get("recent_ts"))) < 600
                and isinstance(fills_cache.get("recent_rows"), list)
            )
            cache_valid_big = (
                isinstance(fills_cache, dict)
                and (now - safe_float(fills_cache.get("big_ts"))) < 900
                and isinstance(fills_cache.get("big_rows"), list)
            )
            if cache_valid_recent:
                raw_recent_rows = fills_cache["recent_rows"]
            else:
                for r in con.execute(
                    "SELECT tid, addr, ts, coin, dir, sz, px, pnl, fee FROM fills ORDER BY ts DESC LIMIT 180"
                ).fetchall():
                    raw_recent_rows.append(dict(r))

            if cache_valid_big:
                raw_big_rows = list(fills_cache["big_rows"])
                # Merge any brand-new large fills from raw_recent_rows immediately
                seen_big_tids = {int(b["tid"]) for b in raw_big_rows if "tid" in b}
                new_big = [
                    r
                    for r in raw_recent_rows
                    if int(r["tid"]) not in seen_big_tids
                    and (abs(safe_float(r["sz"]) * safe_float(r["px"])) >= 150000 or abs(safe_float(r["pnl"])) >= 15000)
                ]
                if new_big:
                    raw_big_rows = (new_big + raw_big_rows)[:800]
            else:
                for r in con.execute(
                    """
                    SELECT tid, addr, ts, coin, dir, sz, px, pnl
                    FROM fills
                    WHERE ABS(sz * px) >= 150000 OR ABS(pnl) >= 15000
                    ORDER BY ts DESC LIMIT 800
                    """
                ).fetchall():
                    raw_big_rows.append(dict(r))

            if isinstance(cache, dict):
                cache["whales_fills"] = {
                    "max_kv_fill_ts": max_kv_fill_ts,
                    "recent_ts": safe_float(fills_cache.get("recent_ts"), now) if cache_valid_recent else now,
                    "big_ts": safe_float(fills_cache.get("big_ts"), now) if cache_valid_big else now,
                    "recent_rows": raw_recent_rows,
                    "big_rows": raw_big_rows,
                }

        for r in raw_recent_rows[:160]:
            fts = normalize_ts(r["ts"])
            addr = str(r["addr"] or "").lower()
            w_meta = by_addr.get(addr, {})
            alias = str(w_meta.get("alias") or short_addr(addr))
            sz = safe_float(r["sz"])
            px = safe_float(r["px"])
            notional = abs(sz * px)
            pnl = safe_float(r["pnl"])
            recent_fills.append(
                {
                    "tid": int(r["tid"]),
                    "alias": alias,
                    "address": short_addr(addr),
                    "category": _infer_whale_category(w_meta) if w_meta else "whale",
                    "ts": fts,
                    "time": iso_from_ts(fts),
                    "coin": str(r["coin"]),
                    "dir": str(r["dir"]),
                    "size": round(sz, 6),
                    "price": round(px, 6),
                    "notionalUsd": round(notional, 2),
                    "realizedPnlUsd": round(pnl, 2),
                    "feeUsd": round(safe_float(r.get("fee")), 4),
                }
            )

        fill_buckets: set[tuple[str, str, int]] = set()
        fill_events_added = 0
        for r in raw_big_rows:
            fts = normalize_ts(r["ts"])
            if not fts or fts < cutoff_120d:
                continue
            addr = str(r["addr"] or "").lower()
            alias = str(by_addr.get(addr, {}).get("alias") or short_addr(addr))
            coin_sym = str(r["coin"]).split(":")[-1]
            bucket_key = (alias, coin_sym, int(fts // (6 * 3600)))
            if bucket_key in fill_buckets:
                continue
            fill_buckets.add(bucket_key)
            notional = abs(safe_float(r["sz"]) * safe_float(r["px"]))
            pnl = safe_float(r["pnl"])
            direction_str = str(r["dir"])
            ev_dir = "bullish" if "Long" in direction_str and "Close" not in direction_str else "bearish" if "Short" in direction_str and "Close" not in direction_str else "neutral"
            timeline_events.append(
                {
                    "eventId": f"hl:fill:{r['tid']}",
                    "source": "hl_whale",
                    "sourceName": alias,
                    "swimlane": "whale",
                    "market": "crypto",
                    "symbols": [coin_sym],
                    "title": f"{alias} {direction_str} {r['coin']} (${notional:,.0f})",
                    "summary": f"成交价 {safe_float(r['px']):,.2f} · 已实现 PnL {pnl:+,.0f} USD" if pnl else f"成交价 {safe_float(r['px']):,.2f}",
                    "occurredAt": iso_from_ts(fts),
                    "occurredTs": fts,
                    "isScheduled": False,
                    "direction": ev_dir,
                    "severity": "high" if notional >= 500_000 else "medium",
                    "impactWindow": {"leadMinutes": 0, "decayMinutes": 240, "source": "taxonomy_default"},
                }
            )
            fill_events_added += 1
            if fill_events_added >= 100:
                break

        # Recent ledger
        ledger_rows = con.execute(
            "SELECT hash, addr, ts, kind, usd, token, dest FROM ledger ORDER BY ts DESC LIMIT 160"
        ).fetchall()
        ledger_events_added = 0
        for idx, r in enumerate(ledger_rows):
            lts = normalize_ts(r["ts"])
            addr = str(r["addr"] or "").lower()
            alias = str(by_addr.get(addr, {}).get("alias") or short_addr(addr))
            usd = safe_float(r["usd"])
            if idx < 60:
                recent_ledger.append(
                    {
                        "hash": short_addr(str(r["hash"])),
                        "alias": alias,
                        "ts": lts,
                        "time": iso_from_ts(lts),
                        "kind": str(r["kind"]),
                        "usd": round(usd, 2),
                        "token": str(r["token"] or "USDC"),
                        "dest": short_addr(str(r["dest"] or "")),
                    }
                )
            if lts and lts >= cutoff_120d and usd >= 500_000 and ledger_events_added < 40:
                timeline_events.append(
                    {
                        "eventId": f"hl:ledger:{str(r['hash'])[:16]}",
                        "source": "hl_whale",
                        "sourceName": alias,
                        "swimlane": "whale",
                        "market": "crypto",
                        "symbols": [str(r["token"] or "USDC")],
                        "title": f"{alias} 资金异动：{r['kind']} ${usd:,.0f}",
                        "summary": f"资产 {r['token'] or 'USDC'} · 目标 {short_addr(str(r['dest'] or 'self'))}",
                        "occurredAt": iso_from_ts(lts),
                        "occurredTs": lts,
                        "isScheduled": False,
                        "direction": "volatility",
                        "severity": "high" if usd >= 1_000_000 else "medium",
                        "impactWindow": {"leadMinutes": 0, "decayMinutes": 360, "source": "taxonomy_default"},
                    }
                )
                ledger_events_added += 1
    finally:
        con.close()

    consensus_list = sorted(
        (
            {
                **item,
                "longNotionalUsd": round(item["longNotionalUsd"], 2),
                "shortNotionalUsd": round(item["shortNotionalUsd"], 2),
                "netNotionalUsd": round(item["longNotionalUsd"] - item["shortNotionalUsd"], 2),
                "bias": "long" if item["longNotionalUsd"] > item["shortNotionalUsd"] * 1.15 else "short" if item["shortNotionalUsd"] > item["longNotionalUsd"] * 1.15 else "mixed",
            }
            for item in consensus_map.values()
        ),
        key=lambda x: x["longNotionalUsd"] + x["shortNotionalUsd"],
        reverse=True,
    )[:25]

    return (
        {
            "available": True,
            "summary": {
                "totalCount": len(whales_out),
                "activeCount": active_cnt,
                "wakeCount": wake_cnt,
                "silentCount": silent_cnt,
                "recentActive7dCount": recent_7d_cnt,
                "categoryCounts": dict(category_counts),
            },
            "whales": whales_out,
            "consensus": consensus_list,
            "recentFills": recent_fills,
            "recentLedger": recent_ledger,
        },
        timeline_events,
        latest_snap_ts,
    )


def export_opportunities(sm_root: Path) -> tuple[dict[str, Any], list[dict[str, Any]], float | None]:
    score_cache = load_json_file(sm_root / "score_cache.json", {})
    hunt_state = load_json_file(sm_root / "hunt_state.json", {})

    market_con = open_ro_db(sm_root / "market.db")
    calib_con = open_ro_db(sm_root / "calib.db")

    latest_market: dict[str, dict[str, Any]] = {}
    hourly_series: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    latest_market_ts: float | None = None
    market_row_count = 0

    if market_con is not None:
        try:
            market_row_count = int(market_con.execute("SELECT COUNT(*) FROM hourly").fetchone()[0])
            rows = market_con.execute(
                """
                SELECT ts, symbol, liq_long, liq_short, cvd_buy, cvd_sell, cvd_delta,
                       funding_binance, funding_okx, oi_usd, price
                FROM hourly
                ORDER BY ts DESC
                LIMIT 400
                """
            ).fetchall()
            for r in rows:
                ts = normalize_ts(r["ts"])
                sym = str(r["symbol"]).upper()
                if ts and (latest_market_ts is None or ts > latest_market_ts):
                    latest_market_ts = ts
                rec = {
                    "ts": ts,
                    "time": iso_from_ts(ts),
                    "symbol": sym,
                    "price": round(safe_float(r["price"]), 6),
                    "oiUsd": round(safe_float(r["oi_usd"]), 2),
                    "liqLongUsd": round(safe_float(r["liq_long"]), 2),
                    "liqShortUsd": round(safe_float(r["liq_short"]), 2),
                    "cvdBuyUsd": round(safe_float(r["cvd_buy"]), 2),
                    "cvdSellUsd": round(safe_float(r["cvd_sell"]), 2),
                    "cvdDeltaUsd": round(safe_float(r["cvd_delta"]), 2),
                    "fundingBinance": round(safe_float(r["funding_binance"]) * 100, 5),
                    "fundingOkx": round(safe_float(r["funding_okx"]) * 100, 5),
                }
                if sym not in latest_market:
                    latest_market[sym] = rec
                if len(hourly_series[sym]) < 48:
                    hourly_series[sym].append(rec)
        finally:
            market_con.close()

    for sym in hourly_series:
        hourly_series[sym].reverse()

    score_logs: list[dict[str, Any]] = []
    latest_score_by_coin: dict[str, dict[str, Any]] = {}
    score_log_count = 0
    score_eval_count = 0
    histogram = {"lt60": 0, "60_69": 0, "70_84": 0, "gte85": 0}
    timeline_events: list[dict[str, Any]] = []

    if calib_con is not None:
        try:
            score_log_count = int(calib_con.execute("SELECT COUNT(*) FROM score_log").fetchone()[0])
            score_eval_count = int(calib_con.execute("SELECT COUNT(*) FROM score_eval").fetchone()[0])
            for row in calib_con.execute("SELECT total FROM score_log"):
                val = safe_float(row["total"])
                if val >= 85:
                    histogram["gte85"] += 1
                elif val >= 70:
                    histogram["70_84"] += 1
                elif val >= 60:
                    histogram["60_69"] += 1
                else:
                    histogram["lt60"] += 1

            log_rows = calib_con.execute(
                "SELECT ts, coin, dir, total, parts, price, regime, why FROM score_log ORDER BY ts DESC LIMIT 400"
            ).fetchall()
            score_buckets: set[tuple[str, int]] = set()
            for idx, r in enumerate(log_rows):
                ts = normalize_ts(r["ts"])
                coin = str(r["coin"]).upper()
                try:
                    parts = json.loads(r["parts"]) if r["parts"] else {}
                except ValueError:
                    parts = {}
                total = round(safe_float(r["total"]), 1)
                why_text = str(r["why"] or "")
                why_list = [seg.strip() for seg in why_text.split("；") if seg.strip()]
                verdict = "重点研究" if total >= 85 else "等待触发" if total >= 70 else "继续观察" if total >= 60 else "不建议交易"
                rec = {
                    "ts": ts,
                    "time": iso_from_ts(ts),
                    "coin": coin,
                    "direction": str(r["dir"]),
                    "total": total,
                    "verdict": verdict,
                    "parts": parts,
                    "price": round(safe_float(r["price"]), 6),
                    "regimePct": round(safe_float(r["regime"]), 2) if r["regime"] is not None else None,
                    "isRangeRegime": abs(safe_float(r["regime"], 999.0)) <= 3.0 if r["regime"] is not None else False,
                    "why": why_list,
                }
                if idx < 80:
                    score_logs.append(rec)
                if coin not in latest_score_by_coin:
                    latest_score_by_coin[coin] = rec
                if ts and total >= 65 and len(timeline_events) < 60:
                    sb = (coin, int(ts // (4 * 3600)))
                    if sb not in score_buckets:
                        score_buckets.add(sb)
                        timeline_events.append(
                            {
                                "eventId": f"hunt:score:{coin}:{int(ts)}",
                                "source": "hunt_signal",
                                "sourceName": "Smart Money 评分",
                                "swimlane": "signal",
                                "market": "crypto",
                                "symbols": [coin],
                                "title": f"{coin} {str(r['dir']).upper()} 机会评分 {total:.1f}（{verdict}）",
                                "summary": " · ".join(why_list[:2]) or "六维模型扫描产出",
                                "occurredAt": iso_from_ts(ts),
                                "occurredTs": ts,
                                "isScheduled": False,
                                "direction": "bullish" if str(r["dir"]).lower() == "long" else "bearish",
                                "severity": "critical" if total >= 85 else "high" if total >= 70 else "medium",
                                "impactWindow": {"leadMinutes": 0, "decayMinutes": 240, "source": "taxonomy_default"},
                            }
                        )
        finally:
            calib_con.close()

    # Merge score_cache into latest_score_by_coin if newer
    for key, val in (score_cache.items() if isinstance(score_cache, dict) else []):
        if ":" not in key or not isinstance(val, dict):
            continue
        coin, direction = key.split(":", 1)
        coin = coin.upper()
        ts = normalize_ts(val.get("ts"))
        prev = latest_score_by_coin.get(coin)
        if prev is None or (ts or 0) > (prev.get("ts") or 0):
            latest_score_by_coin[coin] = {
                "ts": ts,
                "time": iso_from_ts(ts),
                "coin": coin,
                "direction": direction,
                "total": round(safe_float(val.get("total")), 1),
                "verdict": str(val.get("verdict") or ""),
                "parts": val.get("parts") or {},
                "price": latest_market.get(coin, {}).get("price"),
                "regimePct": prev.get("regimePct") if prev else None,
                "isRangeRegime": prev.get("isRangeRegime", False) if prev else False,
                "why": val.get("why") or [],
            }

    all_coins = list(CORE_COINS) + sorted(set(latest_market.keys()) | set(latest_score_by_coin.keys()) - set(CORE_COINS))
    coin_cards: list[dict[str, Any]] = []
    for coin in all_coins:
        mkt = latest_market.get(coin)
        sc = latest_score_by_coin.get(coin)
        series = hourly_series.get(coin, [])
        price_spark = [pt["price"] for pt in series if pt["price"] > 0][-24:]
        change_pct = None
        if len(price_spark) >= 2 and price_spark[0] > 0:
            change_pct = round(((price_spark[-1] / price_spark[0]) - 1) * 100, 2)
        hunt_keys = [k for k in hunt_state.keys() if k.upper().startswith(f"{coin}:")] if isinstance(hunt_state, dict) else []
        coin_cards.append(
            {
                "symbol": coin,
                "isCore": coin in CORE_COINS,
                "price": mkt["price"] if mkt else (sc.get("price") if sc else None),
                "changeWindowPct": change_pct,
                "spark": price_spark,
                "derivatives": mkt,
                "score": sc,
                "recentHuntPush": [
                    {"key": k, "pushedAt": iso_from_ts(normalize_ts(hunt_state[k]))}
                    for k in hunt_keys
                ],
            }
        )

    coin_cards.sort(key=lambda item: (item["score"]["total"] if item["score"] else -1, 1 if item["isCore"] else 0), reverse=True)

    return (
        {
            "available": bool(latest_market or latest_score_by_coin),
            "coreCoins": list(CORE_COINS),
            "coins": coin_cards,
            "hourlySeries": {k: v for k, v in hourly_series.items() if k in CORE_COINS},
            "recentScoreLog": score_logs,
            "activeHuntAlerts": [
                {"key": k, "pushedAt": iso_from_ts(normalize_ts(v)), "ts": normalize_ts(v)}
                for k, v in (hunt_state.items() if isinstance(hunt_state, dict) else [])
            ],
            "calibration": {
                "weights": SCORE_WEIGHTS,
                "baseline": CALIBRATION_BASELINE,
                "scoreLogCount": score_log_count,
                "scoreEvalCount": score_eval_count,
                "marketHourlyRows": market_row_count,
                "histogram": histogram,
            },
        },
        timeline_events,
        latest_market_ts,
    )


def export_tape_pool(sm_root: Path, cache: dict[str, Any] | None = None) -> tuple[dict[str, Any], float | None]:
    reported = load_json_file(sm_root / "pool_reported.json", {})
    reported_map = {str(k).lower(): normalize_ts(v) for k, v in reported.items()} if isinstance(reported, dict) else {}

    con = open_ro_db(sm_root / "tape.db")
    if con is None:
        return {"available": False, "stats": {}, "byCoin": [], "whaleFlow": [], "topAddresses": [], "reportedCandidates": []}, None

    now = now_ts()
    latest_trade_ts: float | None = None
    try:
        kv = {str(r["k"]): str(r["v"]) for r in con.execute("SELECT k, v FROM kv")}
        # Fast index-only count + min/max ts (~7ms vs 6000ms full 329MB table scan!)
        trade_count = int(con.execute("SELECT COUNT(*) FROM trades").fetchone()[0])
        min_max_row = con.execute("SELECT (SELECT MIN(ts) FROM trades) AS min_ts, (SELECT MAX(ts) FROM trades) AS max_ts").fetchone()
        min_raw_ts = min_max_row["min_ts"]
        max_raw_ts = min_max_row["max_ts"]
        latest_trade_ts = normalize_ts(max_raw_ts)

        # Incremental exact total_vol using ix_trades_ts + tmpfs cache (recomputed full every 30m or if min_ts shifts)
        tv_cache = cache.get("tape_vol") if isinstance(cache, dict) else None
        total_vol = 0.0
        if max_raw_ts is not None:
            can_use_cache = (
                isinstance(tv_cache, dict)
                and tv_cache.get("min_raw_ts") == min_raw_ts
                and tv_cache.get("base_cutoff_raw") is not None
                and float(tv_cache["base_cutoff_raw"]) <= float(max_raw_ts)
                and (now - safe_float(tv_cache.get("computed_ts"))) < 1800
            )
            if can_use_cache:
                tail_vol = safe_float(
                    con.execute(
                        "SELECT COALESCE(SUM(notional), 0) FROM trades WHERE ts > ?",
                        (tv_cache["base_cutoff_raw"],),
                    ).fetchone()[0]
                )
                total_vol = safe_float(tv_cache.get("base_vol")) + tail_vol
            else:
                # 10s safety lag behind max_ts so out-of-order WS ticks aren't double-counted
                lag = 10_000 if float(max_raw_ts) > 1e11 else 10
                base_cutoff_raw = type(max_raw_ts)(max(0, max_raw_ts - lag))
                vol_row = con.execute(
                    "SELECT COALESCE(SUM(CASE WHEN ts <= ? THEN notional ELSE 0 END), 0) AS base_vol, "
                    "COALESCE(SUM(notional), 0) AS total_vol FROM trades",
                    (base_cutoff_raw,),
                ).fetchone()
                base_vol = safe_float(vol_row["base_vol"])
                total_vol = safe_float(vol_row["total_vol"])
                if isinstance(cache, dict):
                    cache["tape_vol"] = {
                        "min_raw_ts": min_raw_ts,
                        "base_cutoff_raw": base_cutoff_raw,
                        "base_vol": base_vol,
                        "computed_ts": now,
                    }

        flow_count = int(con.execute("SELECT COUNT(*) FROM flow").fetchone()[0])
        seen_count = int(con.execute("SELECT COUNT(*) FROM seen").fetchone()[0])

        cutoff_24h = (now - 86400)
        by_coin_rows = con.execute(
            """
            SELECT coin, COUNT(*) AS trades_24h, COALESCE(SUM(notional), 0) AS volume_24h,
                   MAX(notional) AS max_trade_24h
            FROM trades
            WHERE ts >= ?
            GROUP BY coin
            ORDER BY volume_24h DESC
            """,
            (cutoff_24h,),
        ).fetchall()
        by_coin = [
            {
                "coin": str(r["coin"]),
                "trades24h": int(r["trades_24h"]),
                "volume24hUsd": round(safe_float(r["volume_24h"]), 2),
                "maxTrade24hUsd": round(safe_float(r["max_trade_24h"]), 2),
            }
            for r in by_coin_rows
        ]

        flow_rows = con.execute(
            """
            SELECT id, ts, coin, px, sz, notional, whale, alias, side, cpty
            FROM flow
            ORDER BY id DESC
            LIMIT 100
            """
        ).fetchall()
        whale_flow = [
            {
                "id": int(r["id"]),
                "ts": normalize_ts(r["ts"]),
                "time": iso_from_ts(normalize_ts(r["ts"])),
                "coin": str(r["coin"]),
                "price": round(safe_float(r["px"]), 6),
                "size": round(safe_float(r["sz"]), 6),
                "notionalUsd": round(safe_float(r["notional"]), 2),
                "whaleAlias": str(r["alias"] or short_addr(str(r["whale"]))),
                "side": str(r["side"]),
                "counterparty": str(r["cpty"]),
                "counterpartyShort": short_addr(str(r["cpty"])),
            }
            for r in flow_rows
        ]

        seen_rows = con.execute(
            """
            SELECT addr, notional, n, nbuy, coins, first_ts, last_ts, max_notional
            FROM seen
            ORDER BY notional DESC
            LIMIT 50
            """
        ).fetchall()
        top_addresses = []
        for r in seen_rows:
            addr = str(r["addr"]).lower()
            n_trades = max(1, int(r["n"] or 0))
            first_ts = normalize_ts(r["first_ts"])
            last_ts = normalize_ts(r["last_ts"])
            span_hours = round(max(0.0, (last_ts - first_ts) / 3600.0), 1) if first_ts and last_ts else 0.0
            top_addresses.append(
                {
                    "address": addr,
                    "shortAddress": short_addr(addr),
                    "notionalUsd": round(safe_float(r["notional"]), 2),
                    "tradeCount": int(r["n"] or 0),
                    "buyRatioPct": round((int(r["nbuy"] or 0) / n_trades) * 100.0, 1),
                    "coins": [c for c in str(r["coins"] or "").split(",") if c],
                    "maxNotionalUsd": round(safe_float(r["max_notional"]), 2),
                    "firstSeenAt": iso_from_ts(first_ts),
                    "lastSeenAt": iso_from_ts(last_ts),
                    "activeSpanHours": span_hours,
                    "reported": addr in reported_map,
                    "reportedAt": iso_from_ts(reported_map.get(addr)),
                }
            )
    finally:
        con.close()

    reported_candidates = [
        {"address": addr, "shortAddress": short_addr(addr), "reportedAt": iso_from_ts(ts), "ts": ts}
        for addr, ts in sorted(reported_map.items(), key=lambda x: x[1] or 0, reverse=True)
    ]

    return (
        {
            "available": True,
            "stats": {
                "tradeCount": trade_count,
                "totalVolumeUsd": round(total_vol, 2),
                "flowCount": flow_count,
                "seenAddresses": seen_count,
                "reportedCount": len(reported_candidates),
                "lastTradeAt": iso_from_ts(latest_trade_ts),
                "lastTradeTs": latest_trade_ts,
                "kv": kv,
            },
            "byCoin": by_coin,
            "whaleFlow": whale_flow,
            "topAddresses": top_addresses,
            "reportedCandidates": reported_candidates,
        },
        latest_trade_ts,
    )


def export_traders(
    sm_root: Path,
    cfg: dict[str, Any],
    cache: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], float | None]:
    okx_meta = {str(item.get("code")): item for item in cfg.get("okx_watchlist", []) if isinstance(item, dict) and item.get("code")}
    primary_pid = str(cfg.get("binance_portfolio_id") or "").strip()

    # Build unified Binance watchlist preserving backward compatibility with top-level binance_portfolio_id
    bn_specs: list[dict[str, Any]] = []
    seen_pids: set[str] = set()
    for raw_b in cfg.get("binance_watchlist", []) or []:
        if not isinstance(raw_b, dict):
            continue
        pid = str(raw_b.get("portfolio_id") or raw_b.get("id") or "").strip()
        if not pid or pid in seen_pids:
            continue
        seen_pids.add(pid)
        is_primary = bool(raw_b.get("primary")) or (bool(primary_pid) and pid == primary_pid)
        bn_specs.append(
            {
                "portfolio_id": pid,
                "alias": str(raw_b.get("alias") or raw_b.get("nickname") or (cfg.get("nickname") if is_primary else pid[:8])),
                "note": str(raw_b.get("note") or ""),
                "category": str(raw_b.get("category") or ("famous_trader" if is_primary else "binance_lead")),
                "tags": [str(t).strip() for t in (raw_b.get("tags") or []) if str(t).strip()],
                "url": str(raw_b.get("url") or (cfg.get("binance_url") if is_primary else f"https://www.binance.com/zh-CN/copy-trading/lead-details/{pid}")),
                "mode": str(raw_b.get("mode") or "normal").strip().lower(),
                "is_primary": is_primary,
                "kind": "binance" if is_primary else f"binance:{pid}",
            }
        )
    if primary_pid and primary_pid not in seen_pids:
        bn_specs.insert(
            0,
            {
                "portfolio_id": primary_pid,
                "alias": str(cfg.get("nickname") or "熬鹰资本"),
                "note": "主监控币安带单员",
                "category": "famous_trader",
                "tags": ["主线追踪"],
                "url": str(cfg.get("binance_url") or f"https://www.binance.com/zh-CN/copy-trading/lead-details/{primary_pid}"),
                "mode": "normal",
                "is_primary": True,
                "kind": "binance",
            },
        )
    elif not bn_specs:
        bn_specs.append(
            {
                "portfolio_id": primary_pid or "primary",
                "alias": str(cfg.get("nickname") or "熬鹰资本"),
                "note": "",
                "category": "famous_trader",
                "tags": [],
                "url": str(cfg.get("binance_url") or ""),
                "mode": "normal",
                "is_primary": True,
                "kind": "binance",
            }
        )

    con = open_ro_db(sm_root / "aoying.db")
    if con is None:
        return {
            "available": False,
            "summary": {
                "binanceCount": 0,
                "okxCount": 0,
                "binanceWithPositions": 0,
                "okxWithPositions": 0,
                "totalTrackedTraders": 0,
                "recentClosesCount": 0,
            },
            "binanceLead": None,
            "binanceTraders": [],
            "okxTraders": [],
            "recentCloses": [],
            "posts": [],
        }, [], None

    now = now_ts()
    latest_ts: float | None = None
    binance_lead: dict[str, Any] | None = None
    binance_traders: list[dict[str, Any]] = []
    okx_traders: list[dict[str, Any]] = []
    recent_closes: list[dict[str, Any]] = []
    posts: list[dict[str, Any]] = []
    timeline_events: list[dict[str, Any]] = []

    try:
        # Collect latest snapshot per kind (+ up to 48 history points per binance kind) without N full-table scans
        needed_bn_kinds: set[str] = set()
        for spec in bn_specs:
            needed_bn_kinds.add(spec["kind"])
            if spec["is_primary"] and spec["portfolio_id"]:
                needed_bn_kinds.add(f"binance:{spec['portfolio_id']}")
        needed_okx_kinds = {f"okx:{code}" for code in okx_meta}
        all_needed_kinds = needed_bn_kinds | needed_okx_kinds

        latest_by_kind: dict[str, tuple[Any, str]] = {}
        bn_history_by_kind: dict[str, list[tuple[Any, str]]] = collections.defaultdict(list)
        has_kind_idx = has_table_index(con, "snapshots", "(kind")

        if has_kind_idx:
            for k in needed_bn_kinds:
                rows = con.execute(
                    "SELECT ts, payload FROM snapshots WHERE kind = ? ORDER BY ts DESC LIMIT 48",
                    (k,),
                ).fetchall()
                if rows:
                    latest_by_kind[k] = (rows[0]["ts"], str(rows[0]["payload"]))
                    bn_history_by_kind[k] = [(r["ts"], str(r["payload"])) for r in rows]
            for k in needed_okx_kinds:
                row = con.execute(
                    "SELECT ts, payload FROM snapshots WHERE kind = ? ORDER BY ts DESC LIMIT 1",
                    (k,),
                ).fetchone()
                if row:
                    latest_by_kind[k] = (row["ts"], str(row["payload"]))
        else:
            # Fast single tail read by rowid (~5-15ms) covers all actively polled traders
            tail_rows = con.execute(
                "SELECT ts, kind, payload FROM snapshots ORDER BY rowid DESC LIMIT 4000"
            ).fetchall()
            for r in tail_rows:
                k = str(r["kind"] or "")
                if k not in all_needed_kinds:
                    continue
                if k not in latest_by_kind:
                    latest_by_kind[k] = (r["ts"], str(r["payload"]))
                if k in needed_bn_kinds and len(bn_history_by_kind[k]) < 48:
                    bn_history_by_kind[k].append((r["ts"], str(r["payload"])))

            missing_kinds = [k for k in all_needed_kinds if k not in latest_by_kind]
            if missing_kinds:
                miss_cache = cache.setdefault("traders_missing_kinds", {}) if isinstance(cache, dict) else {}
                to_query = [k for k in missing_kinds if (now - safe_float(miss_cache.get(k))) >= 300]
                if to_query:
                    placeholders = ",".join("?" for _ in to_query)
                    fb_rows = con.execute(
                        f"""
                        SELECT s.kind, s.ts, s.payload
                        FROM snapshots s
                        INNER JOIN (
                            SELECT kind, MAX(ts) AS max_ts
                            FROM snapshots
                            WHERE kind IN ({placeholders})
                            GROUP BY kind
                        ) m ON s.kind = m.kind AND s.ts = m.max_ts
                        """,
                        tuple(to_query),
                    ).fetchall()
                    found_fb = set()
                    for r in fb_rows:
                        k = str(r["kind"])
                        latest_by_kind[k] = (r["ts"], str(r["payload"]))
                        if k in needed_bn_kinds and not bn_history_by_kind[k]:
                            bn_history_by_kind[k].append((r["ts"], str(r["payload"])))
                        found_fb.add(k)
                        miss_cache.pop(k, None)
                    for k in to_query:
                        if k not in found_fb:
                            miss_cache[k] = now

        # Build Binance lead traders list + backward-compatible primary binanceLead
        for spec in bn_specs:
            kind_used = spec["kind"]
            snap = latest_by_kind.get(kind_used)
            if snap is None and spec["is_primary"] and spec["portfolio_id"]:
                alt_kind = f"binance:{spec['portfolio_id']}"
                if alt_kind in latest_by_kind:
                    kind_used = alt_kind
                    snap = latest_by_kind[alt_kind]
            if snap is None:
                continue
            bn_ts = normalize_ts(snap[0])
            if bn_ts and (latest_ts is None or bn_ts > latest_ts):
                latest_ts = bn_ts
            try:
                bn_payload = json.loads(snap[1])
            except ValueError:
                continue
            if not isinstance(bn_payload, dict):
                continue

            spark_rows = bn_history_by_kind.get(kind_used, [])
            aum_spark: list[float] = []
            for _, sp_raw in reversed(spark_rows):
                try:
                    sp = json.loads(sp_raw)
                    val = safe_float(sp.get("aum"), -1)
                    if val > 0:
                        aum_spark.append(round(val, 2))
                except ValueError:
                    continue

            positions = _normalize_binance_positions(bn_payload.get("positions"))
            last_trade_ts = normalize_ts(bn_payload.get("last_trade_time"))
            raw_alloc = bn_payload.get("alloc")
            alloc_clean = (
                {str(k): round(safe_float(v), 2) for k, v in raw_alloc.items() if safe_float(v) > 0}
                if isinstance(raw_alloc, dict)
                else {}
            )
            entry = {
                "portfolioId": str(bn_payload.get("portfolio_id") or spec["portfolio_id"]),
                "alias": spec["alias"],
                "nickname": str(bn_payload.get("nickname") or spec["alias"]),
                "badge": str(bn_payload.get("badge") or ""),
                "note": spec["note"],
                "category": spec["category"],
                "tags": spec["tags"],
                "url": spec["url"],
                "mode": spec["mode"],
                "isPrimary": spec["is_primary"],
                "status": str(bn_payload.get("status") or "ACTIVE"),
                "updatedAt": iso_from_ts(bn_ts),
                "updatedTs": bn_ts,
                "lastTradeAt": iso_from_ts(last_trade_ts),
                "lastTradeTs": last_trade_ts,
                "aumUsd": round(safe_float(bn_payload.get("aum")), 2),
                "copyAumUsd": round(safe_float(bn_payload.get("copy_aum")), 2),
                "marginUsd": round(safe_float(bn_payload.get("margin")), 2),
                "copierPnlTotalUsd": round(safe_float(bn_payload.get("copier_pnl_total")), 2),
                "slotsNow": int(safe_float(bn_payload.get("slots_now"))),
                "slotsMax": int(safe_float(bn_payload.get("slots_max"))),
                "totalCopy": int(safe_float(bn_payload.get("total_copy"))),
                "positionShow": bool(bn_payload.get("position_show")),
                "sharpe": round(safe_float(bn_payload.get("sharpe")), 2),
                "perf7": bn_payload.get("perf7") or {},
                "perf30": bn_payload.get("perf30") or {},
                "alloc": alloc_clean,
                "positionCount": len(positions),
                "positions": positions,
                "aumSpark": aum_spark[-30:],
            }
            binance_traders.append(entry)
            if spec["is_primary"] and binance_lead is None:
                binance_lead = entry

        if binance_lead is None and binance_traders:
            binance_lead = binance_traders[0]

        # Keep primary first, then sort secondary Binance leads by AUM desc
        binance_traders.sort(key=lambda t: (0 if t["isPrimary"] else 1, -t["aumUsd"]))

        # OKX traders
        for code, meta in okx_meta.items():
            kind = f"okx:{code}"
            snap = latest_by_kind.get(kind)
            ts = normalize_ts(snap[0]) if snap else None
            if ts and (latest_ts is None or ts > latest_ts):
                latest_ts = ts
            raw_pos = []
            if snap and snap[1]:
                try:
                    raw_pos = json.loads(snap[1])
                except ValueError:
                    raw_pos = []
            positions = []
            total_margin = 0.0
            total_upl = 0.0
            for p in (raw_pos if isinstance(raw_pos, list) else []):
                if not isinstance(p, dict):
                    continue
                margin = safe_float(p.get("margin"))
                upl = safe_float(p.get("upl"))
                total_margin += margin
                total_upl += upl
                positions.append(
                    {
                        "instId": str(p.get("instId") or "").strip() or "隐藏标的",
                        "posSide": str(p.get("posSide") or "net"),
                        "leverage": safe_float(p.get("lever")),
                        "marginUsd": round(margin, 2),
                        "openAvgPx": round(safe_float(p.get("openAvgPx")), 6),
                        "markPx": round(safe_float(p.get("markPx")), 6),
                        "uplUsd": round(upl, 2),
                        "uplRatioPct": round(safe_float(p.get("uplRatio")) * 100.0, 2),
                        "openTime": iso_from_ts(normalize_ts(p.get("openTime"))),
                    }
                )
            okx_traders.append(
                {
                    "code": code,
                    "alias": str(meta.get("alias") or code[:8]),
                    "note": str(meta.get("note") or ""),
                    "category": str(meta.get("category") or "copy_trader"),
                    "tags": [str(t).strip() for t in (meta.get("tags") or []) if str(t).strip()],
                    "mode": str(meta.get("mode") or "normal").strip().lower(),
                    "url": str(meta.get("url") or f"https://www.okx.com/copy-trading/account/{code}"),
                    "updatedAt": iso_from_ts(ts),
                    "updatedTs": ts,
                    "positionCount": len(positions),
                    "totalMarginUsd": round(total_margin, 2),
                    "totalUplUsd": round(total_upl, 2),
                    "positions": positions[:30],
                }
            )

        okx_traders.sort(key=lambda t: (0 if t["positionCount"] > 0 else 1, -t["totalMarginUsd"], t["alias"]))

        # Recent OKX closes (bumped 50 -> 100 for expanded OKX watchlist)
        close_rows = con.execute(
            "SELECT sub_pos_id, code, inst_id, close_time, pnl, pnl_ratio FROM okx_closes ORDER BY close_time DESC LIMIT 100"
        ).fetchall()
        for r in close_rows:
            cts = normalize_ts(r["close_time"])
            if not cts or cts <= 0:
                continue
            code = str(r["code"])
            alias = str(okx_meta.get(code, {}).get("alias") or code[:8])
            pnl = safe_float(r["pnl"])
            ratio = safe_float(r["pnl_ratio"]) * 100.0
            recent_closes.append(
                {
                    "id": str(r["sub_pos_id"]),
                    "alias": alias,
                    "code": code,
                    "instId": str(r["inst_id"]),
                    "closeTime": iso_from_ts(cts),
                    "ts": cts,
                    "pnlUsd": round(pnl, 2),
                    "pnlRatioPct": round(ratio, 2),
                }
            )
            if abs(pnl) >= 300 and len(timeline_events) < 60:
                sym = str(r["inst_id"]).split("-")[0]
                timeline_events.append(
                    {
                        "eventId": f"copy:close:{r['sub_pos_id']}",
                        "source": "copy_trader",
                        "sourceName": f"OKX {alias}",
                        "swimlane": "whale",
                        "market": "crypto",
                        "symbols": [sym],
                        "title": f"带单员 {alias} 平仓 {r['inst_id']} ({pnl:+,.0f} USD / {ratio:+.1f}%)",
                        "summary": "OKX 跟单平仓记录",
                        "occurredAt": iso_from_ts(cts),
                        "occurredTs": cts,
                        "isScheduled": False,
                        "direction": "bullish" if pnl > 0 else "bearish",
                        "severity": "medium",
                        "impactWindow": {"leadMinutes": 0, "decayMinutes": 120, "source": "taxonomy_default"},
                    }
                )

        # Posts
        post_rows = con.execute("SELECT id, posted_at, text, url, first_seen FROM posts ORDER BY first_seen DESC LIMIT 25").fetchall()
        for r in post_rows:
            pts = normalize_ts(r["posted_at"]) or normalize_ts(r["first_seen"])
            posts.append(
                {
                    "id": str(r["id"]),
                    "postedAt": iso_from_ts(pts),
                    "ts": pts,
                    "text": str(r["text"] or "")[:500],
                    "url": str(r["url"] or ""),
                }
            )
    finally:
        con.close()

    return (
        {
            "available": True,
            "summary": {
                "binanceCount": len(binance_traders),
                "okxCount": len(okx_traders),
                "binanceWithPositions": sum(1 for t in binance_traders if t["positionCount"] > 0),
                "okxWithPositions": sum(1 for t in okx_traders if t["positionCount"] > 0),
                "totalTrackedTraders": len(binance_traders) + len(okx_traders),
                "recentClosesCount": len(recent_closes),
            },
            "binanceLead": binance_lead,
            "binanceTraders": binance_traders,
            "okxTraders": okx_traders,
            "recentCloses": recent_closes,
            "posts": posts,
        },
        timeline_events,
        latest_ts,
    )


def export_intel(
    sm_root: Path,
    tg_db_path: Path,
    cfg: dict[str, Any],
    intel_db_path: Path | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], float | None]:
    urgent_keywords = [str(k).lower() for k in cfg.get("x_render", {}).get("urgent_keywords", [])]
    x_src_meta: dict[str, dict[str, Any]] = {}
    for xs in cfg.get("x_sources", []) or []:
        if not isinstance(xs, dict):
            continue
        meta_entry = {
            "category": str(xs.get("category") or "onchain_intel").strip().lower(),
            "tags": [str(t).strip() for t in (xs.get("tags") or []) if str(t).strip()],
            "note": str(xs.get("note") or ""),
        }
        for key_field in ("name", "handle"):
            kv_s = str(xs.get(key_field) or "").strip().lower().lstrip("@")
            if kv_s:
                x_src_meta[kv_s] = meta_entry

    items: list[dict[str, Any]] = []
    source_stats: dict[str, dict[str, Any]] = {}
    latest_intel_ts: float | None = None
    adapters_out: list[dict[str, Any]] = []

    def register_source(
        name: str,
        channel: str,
        ts: float | None,
        source_category: str | None = None,
        source_tags: list[str] | None = None,
    ) -> None:
        st = source_stats.setdefault(
            name,
            {
                "source": name,
                "channel": channel,
                "category": source_category or channel,
                "tags": list(source_tags or []),
                "count": 0,
                "latestTs": None,
                "latestAt": None,
            },
        )
        st["count"] += 1
        if ts and (st["latestTs"] is None or ts > st["latestTs"]):
            st["latestTs"] = ts
            st["latestAt"] = iso_from_ts(ts)

    # 1. Phase 3A intel_hot.sqlite (zero-key public news + hot-plug commercial adapters)
    if intel_db_path is not None:
        icon = open_ro_db(intel_db_path)
        if icon is not None:
            try:
                for pr in icon.execute("SELECT * FROM provider_status ORDER BY tier DESC, provider ASC"):
                    adapters_out.append(
                        {
                            "provider": str(pr["provider"]),
                            "displayName": str(pr["display_name"]),
                            "tier": str(pr["tier"]),
                            "envKeyName": str(pr["env_key_name"] or ""),
                            "configured": bool(pr["configured"]),
                            "active": bool(pr["active"]),
                            "status": str(pr["status"]),
                            "lastRunAt": iso_from_ts(normalize_ts(pr["last_run_ts"])),
                            "lastSuccessAt": iso_from_ts(normalize_ts(pr["last_success_ts"])),
                            "itemsFetched": int(pr["items_fetched"] or 0),
                            "errorMessage": str(pr["error_message"] or ""),
                        }
                    )
                nrows = icon.execute(
                    "SELECT item_id, provider, provider_tier, source_name, category, market, title, summary, "
                    "url, published_ts, symbols_json, sentiment, severity, urgent, urgent_matches_json "
                    "FROM news_items ORDER BY published_ts DESC LIMIT 120"
                ).fetchall()
                for r in nrows:
                    ts = normalize_ts(r["published_ts"])
                    if ts and (latest_intel_ts is None or ts > latest_intel_ts):
                        latest_intel_ts = ts
                    ch = "commercial_news" if str(r["provider_tier"]) == "commercial" else "public_news"
                    src = str(r["source_name"] or r["provider"])
                    try:
                        syms = [str(s) for s in json.loads(r["symbols_json"] or "[]")]
                    except ValueError:
                        syms = []
                    try:
                        u_matches = [str(m) for m in json.loads(r["urgent_matches_json"] or "[]")]
                    except ValueError:
                        u_matches = []
                    title_txt = str(r["title"] or "").strip()
                    sum_txt = str(r["summary"] or "").strip()
                    body_txt = f"{title_txt} — {sum_txt}" if sum_txt and sum_txt.lower() != title_txt.lower() else title_txt
                    register_source(src, ch, ts)
                    items.append(
                        {
                            "id": f"news:{r['item_id']}",
                            "channel": ch,
                            "provider": str(r["provider"]),
                            "category": str(r["category"]),
                            "market": str(r["market"]),
                            "sentiment": str(r["sentiment"]),
                            "severity": str(r["severity"]),
                            "source": src,
                            "handle": str(r["provider"]),
                            "ts": ts,
                            "time": iso_from_ts(ts),
                            "text": body_txt[:600],
                            "url": str(r["url"] or ""),
                            "urgent": bool(r["urgent"]),
                            "urgentMatches": u_matches[:4],
                            "symbols": syms[:6],
                            "tradeGate": None,
                        }
                    )
            finally:
                icon.close()

    # 2. wallets.db x_posts (on-chain X monitors + famous/viral trader feeds)
    wcon = open_ro_db(sm_root / "wallets.db")
    if wcon is not None:
        try:
            rows = list(wcon.execute("SELECT key, source, handle, ts, text, url FROM x_posts ORDER BY ts DESC LIMIT 200").fetchall())
            seen_x_keys = {str(r["key"]) for r in rows}
            viral_names = [str(xs.get("name") or "") for xs in (cfg.get("x_sources") or []) if isinstance(xs, dict) and str(xs.get("category") or "").lower() == "viral_trader" and xs.get("name")]
            viral_handles = [str(xs.get("handle") or "").lstrip("@") for xs in (cfg.get("x_sources") or []) if isinstance(xs, dict) and str(xs.get("category") or "").lower() == "viral_trader" and xs.get("handle")]
            if viral_names or viral_handles:
                clauses = []
                params: list[Any] = []
                if viral_names:
                    clauses.append(f"source IN ({','.join('?' for _ in viral_names)})")
                    params.extend(viral_names)
                if viral_handles:
                    clauses.append(f"handle IN ({','.join('?' for _ in viral_handles)})")
                    params.extend(viral_handles)
                vrows = wcon.execute(
                    f"SELECT key, source, handle, ts, text, url FROM x_posts WHERE {' OR '.join(clauses)} ORDER BY ts DESC LIMIT 60",
                    tuple(params),
                ).fetchall()
                for vr in vrows:
                    if str(vr["key"]) not in seen_x_keys:
                        seen_x_keys.add(str(vr["key"]))
                        rows.append(vr)
            for r in rows:
                ts = normalize_ts(r["ts"])
                if ts and (latest_intel_ts is None or ts > latest_intel_ts):
                    latest_intel_ts = ts
                text = str(r["text"] or "").strip()
                lower = text.lower()
                matched_kw = [kw for kw in urgent_keywords if kw in lower]
                src = str(r["source"] or r["handle"] or "X")
                handle_str = str(r["handle"] or "")
                xm = x_src_meta.get(src.strip().lower()) or x_src_meta.get(handle_str.strip().lower().lstrip("@")) or {}
                src_cat = str(xm.get("category") or "onchain_intel")
                src_tags = list(xm.get("tags") or [])
                register_source(src, "xmon", ts, src_cat, src_tags)
                items.append(
                    {
                        "id": f"x:{r['key']}",
                        "channel": "xmon",
                        "sourceCategory": src_cat,
                        "sourceTags": src_tags,
                        "source": src,
                        "handle": handle_str,
                        "ts": ts,
                        "time": iso_from_ts(ts),
                        "text": text[:600],
                        "url": str(r["url"] or ""),
                        "urgent": bool(matched_kw),
                        "urgentMatches": matched_kw[:4],
                        "symbols": extract_symbols(text),
                        "tradeGate": None,
                    }
                )
        finally:
            wcon.close()

    # 3. tg-watch public crypto community admin signals
    tg_con = open_ro_db(tg_db_path)
    if tg_con is not None:
        try:
            rows = tg_con.execute(
                "SELECT msg_id, date, sender_label, trade, conf, reason, text FROM msgs ORDER BY msg_id DESC LIMIT 40"
            ).fetchall()
            for r in rows:
                ts = normalize_ts(r["date"])
                text = str(r["text"] or "").strip()
                if not text:
                    continue
                lower = text.lower()
                matched_kw = [kw for kw in urgent_keywords if kw in lower]
                sender = str(r["sender_label"] or "TG Admin")
                register_source("TG Watch", "tg_watch", ts)
                items.append(
                    {
                        "id": f"tg:{r['msg_id']}",
                        "channel": "tg_watch",
                        "source": f"TG · {sender}",
                        "handle": sender,
                        "ts": ts,
                        "time": iso_from_ts(ts),
                        "text": text[:600],
                        "url": "",
                        "urgent": bool(matched_kw) or bool(r["trade"]),
                        "urgentMatches": matched_kw[:4],
                        "symbols": extract_symbols(text),
                        "tradeGate": {
                            "trade": bool(r["trade"]),
                            "confidence": round(safe_float(r["conf"]), 2),
                            "reason": str(r["reason"] or ""),
                        },
                    }
                )
        finally:
            tg_con.close()

    items.sort(key=lambda item: item["ts"] or 0, reverse=True)
    # Guarantee viral_trader essays/posts (up to 45) are never evicted by high-frequency news ticks
    viral_reserved = [i for i in items if i.get("sourceCategory") == "viral_trader"][:45]
    reserved_ids = {i["id"] for i in viral_reserved}
    other_items = [i for i in items if i["id"] not in reserved_ids][: max(0, 300 - len(viral_reserved))]
    items_out = sorted(viral_reserved + other_items, key=lambda item: item["ts"] or 0, reverse=True)
    urgent_count = sum(1 for item in items_out if item["urgent"])

    timeline_events = []
    intel_buckets: set[tuple[str, int]] = set()
    for item in items:
        ts_val = item["ts"]
        if not ts_val:
            continue
        ib = (item["source"], int(ts_val // (4 * 3600)))
        if item["urgent"] or (ib not in intel_buckets and len(timeline_events) < 90):
            intel_buckets.add(ib)
            raw_cat = str(item.get("category") or "")
            sent_val = str(item.get("sentiment") or "")
            ev_dir = (
                "bullish"
                if sent_val == "positive"
                else "bearish"
                if (sent_val == "negative" or item["urgent"])
                else "neutral"
            )
            ev_sev = str(item.get("severity") or ("critical" if item["urgent"] else "low"))
            timeline_events.append(
                {
                    "eventId": f"intel:{item['id']}",
                    "source": item["channel"],
                    "sourceName": item["source"],
                    "studyCategory": (
                        "NEWS_SECURITY"
                        if raw_cat == "SECURITY"
                        else "NEWS_REGULATION"
                        if raw_cat == "REGULATION"
                        else "EARNINGS"
                        if raw_cat == "EARNINGS" and item["channel"] in ("public_news", "commercial_news")
                        else "MACRO_OTHER"
                        if raw_cat == "MACRO" and item["channel"] in ("public_news", "commercial_news")
                        else "NEWS_CRYPTO"
                        if (raw_cat == "CRYPTO_NEWS" or item.get("market") == "crypto") and item["channel"] in ("public_news", "commercial_news")
                        else "NEWS_EQUITY"
                        if item["channel"] in ("public_news", "commercial_news")
                        else "TG_SIGNAL"
                        if item["channel"] == "tg_watch"
                        else "ONCHAIN_ALERT"
                    ),
                    "swimlane": "intel",
                    "market": str(item.get("market") or "crypto"),
                    "symbols": item["symbols"] or ["CRYPTO"],
                    "title": item["text"][:110] + ("…" if len(item["text"]) > 110 else ""),
                    "summary": f"紧急命中: {', '.join(item['urgentMatches'])}" if item["urgentMatches"] else item["source"],
                    "url": item["url"],
                    "occurredAt": item["time"],
                    "occurredTs": ts_val,
                    "isScheduled": False,
                    "direction": ev_dir,
                    "severity": ev_sev,
                    "impactWindow": {"leadMinutes": 0, "decayMinutes": 720 if item["urgent"] else 180, "source": "taxonomy_default"},
                }
            )
            if len(timeline_events) >= 90:
                break

    sources_list = sorted(source_stats.values(), key=lambda x: x["latestTs"] or 0, reverse=True)
    active_public = [a["displayName"] for a in adapters_out if a["tier"] == "public" and a["active"]]
    active_commercial = [a["displayName"] for a in adapters_out if a["tier"] == "commercial" and a["active"]]
    public_active = bool(active_public)
    commercial_connected = bool(active_commercial)
    if commercial_connected:
        feed_note = f"公共新闻源 ({len(active_public)} 路) + 商业实时源 ({', '.join(active_commercial)}) 均在线运行。"
    elif public_active:
        feed_note = "零密钥公共新闻源（Yahoo 标的快讯 + Fed/SEC 官方 RSS + Crypto RSS）已在线采集；Benzinga / Polygon / NewsAPI 商业热插拔接口就绪，配置宿主机 secrets/news-provider.env 即可自动激活。"
    else:
        feed_note = "新闻采集器等待首次运行；当前展示真实 xmon 链上源与 tg-watch 群管情报。"

    return (
        {
            "available": bool(items),
            "commercialFeedStatus": {
                "connected": commercial_connected,
                "publicFeedActive": public_active,
                "phase": "Phase 3 Active",
                "activePublicAdapters": active_public,
                "activeCommercialAdapters": active_commercial,
                "supportedAdapters": ["Benzinga", "Polygon", "NewsAPI"],
                "adapters": adapters_out,
                "secretEnvPath": "/srv/sam-trader/secrets/news-provider.env",
                "note": feed_note,
            },
            "summary": {
                "totalItems": len(items_out),
                "urgentItems": urgent_count,
                "activeSources": len(sources_list),
                "publicNewsItems": sum(1 for i in items_out if i["channel"] in ("public_news", "commercial_news")),
                "viralTraderItems": sum(1 for i in items_out if i.get("sourceCategory") == "viral_trader"),
                "latestAt": iso_from_ts(latest_intel_ts),
            },
            "sources": sources_list,
            "items": items_out,
        },
        timeline_events,
        latest_intel_ts,
    )


def export_dryrun_portfolio(ft_db_path: Path, ft_config_path: Path) -> dict[str, Any]:
    ft_cfg = load_json_file(ft_config_path, {})
    starting_balance = safe_float(ft_cfg.get("dry_run_wallet"), 1000.0)
    stake_currency = str(ft_cfg.get("stake_currency") or "USDT")

    con = open_ro_db(ft_db_path)
    if con is None:
        return {"available": False, "startingBalance": starting_balance, "stakeCurrency": stake_currency, "trades": [], "equityCurve": []}

    try:
        rows = con.execute(
            """
            SELECT id, pair, is_open, amount, stake_amount, open_rate, close_rate,
                   close_profit, close_profit_abs, open_date, close_date,
                   enter_tag, exit_reason, strategy
            FROM trades
            ORDER BY id ASC
            """
        ).fetchall()
    finally:
        con.close()

    equity = starting_balance
    equity_curve = [{"time": "Initial", "equity": round(equity, 2), "pnl": 0.0}]
    trades_out = []
    wins = 0
    closed_count = 0
    open_trades = []
    realized_pnl = 0.0
    peak = starting_balance
    max_dd_pct = 0.0

    for r in rows:
        is_open = bool(r["is_open"])
        pnl_abs = safe_float(r["close_profit_abs"]) if not is_open else 0.0
        pnl_pct = safe_float(r["close_profit"]) * 100.0 if not is_open else 0.0
        item = {
            "id": int(r["id"]),
            "pair": str(r["pair"]),
            "isOpen": is_open,
            "amount": round(safe_float(r["amount"]), 8),
            "stakeAmount": round(safe_float(r["stake_amount"]), 4),
            "openRate": round(safe_float(r["open_rate"]), 4),
            "closeRate": round(safe_float(r["close_rate"]), 4) if r["close_rate"] is not None else None,
            "profitPct": round(pnl_pct, 3),
            "profitAbs": round(pnl_abs, 4),
            "openDate": str(r["open_date"] or ""),
            "closeDate": str(r["close_date"] or "") if r["close_date"] else None,
            "enterTag": str(r["enter_tag"] or ""),
            "exitReason": str(r["exit_reason"] or ""),
            "strategy": str(r["strategy"] or "SamDryRunBaselineV1"),
        }
        trades_out.append(item)
        if is_open:
            open_trades.append(item)
        else:
            closed_count += 1
            if pnl_abs > 0:
                wins += 1
            realized_pnl += pnl_abs
            equity += pnl_abs
            if equity > peak:
                peak = equity
            dd = ((peak - equity) / peak) * 100.0 if peak > 0 else 0.0
            if dd > max_dd_pct:
                max_dd_pct = dd
            equity_curve.append(
                {
                    "time": str(r["close_date"] or "")[:10],
                    "equity": round(equity, 2),
                    "pnl": round(pnl_abs, 4),
                    "pair": str(r["pair"]),
                }
            )

    trades_out.reverse()
    return {
        "available": True,
        "mode": "DRY-RUN",
        "strategy": str(ft_cfg.get("strategy") or "SamDryRunBaselineV1"),
        "exchange": str(ft_cfg.get("exchange", {}).get("name") or "bitget"),
        "stakeCurrency": stake_currency,
        "startingBalance": round(starting_balance, 2),
        "currentEquity": round(equity, 2),
        "realizedPnl": round(realized_pnl, 4),
        "realizedReturnPct": round((realized_pnl / starting_balance) * 100.0, 3) if starting_balance else 0.0,
        "maxDrawdownPct": round(max_dd_pct, 3),
        "closedTrades": closed_count,
        "openTradesCount": len(open_trades),
        "winRatePct": round((wins / closed_count) * 100.0, 1) if closed_count else 0.0,
        "openTrades": open_trades,
        "trades": trades_out,
        "equityCurve": equity_curve,
    }


def _resolve_study_category(event: dict[str, Any]) -> str:
    explicit = event.get("studyCategory")
    if isinstance(explicit, str) and explicit:
        return explicit
    src = str(event.get("source") or "").lower()
    src_name = str(event.get("sourceName") or "").upper()
    ev_id = str(event.get("eventId") or "")
    if src == "sec_edgar_public" or ev_id.startswith("sec:"):
        return "SEC_FORM4" if ("FORM 4" in src_name or " 4" in src_name) else "SEC_8K"
    if src == "hkex_public" or ev_id.startswith("hkex:"):
        return "HKEX_EVENT"
    if src == "hunt_signal" or ev_id.startswith("hunt:score:"):
        return "QUANT_SCORE"
    if ev_id.startswith("hl:ledger:"):
        return "WHALE_LEDGER"
    if src == "hl_whale" or src == "copy_trader" or ev_id.startswith("hl:fill:"):
        return "WHALE_FILL"
    if src == "tg_watch":
        return "TG_SIGNAL"
    if src == "xmon":
        return "ONCHAIN_ALERT"
    if src_name == "CPI":
        return "MACRO_CPI"
    if src_name in ("FOMC", "FOMC_MINUTES"):
        return "MACRO_FOMC"
    if src_name == "NFP":
        return "MACRO_NFP"
    if src_name == "CRYPTO_OPEX":
        return "CRYPTO_OPEX"
    if src_name == "EARNINGS":
        return "EARNINGS"
    if event.get("swimlane") == "macro":
        return "MACRO_OTHER"
    return "ONCHAIN_ALERT"


def export_sec_edgar(sec_db_path: Path) -> tuple[dict[str, Any], list[dict[str, Any]], float | None]:
    """Read hot `sec_edgar.sqlite` (read-only, point-in-time `accepted_ts`/`filed_ts`, zero network)."""
    empty_payload: dict[str, Any] = {
        "available": False,
        "updatedAt": None,
        "summary": {
            "totalFilings": 0,
            "totalFundamentals": 0,
            "syncedSymbols": 0,
            "okSymbols": 0,
            "formCounts": {},
            "latestFilingAt": None,
            "phase4LastEmitDate": None,
            "phase4LastBatch": None,
        },
        "filings": [],
        "fundamentalsBySymbol": {},
        "syncState": [],
    }
    con = open_ro_db(sec_db_path)
    if con is None:
        return empty_payload, [], None

    now_i = int(now_ts())
    min_ev_ts = now_i - 120 * 86400
    latest_sec_ts: float | None = None
    filings_out: list[dict[str, Any]] = []
    fundamentals_by_sym: dict[str, dict[str, Any]] = {}
    sync_state_out: list[dict[str, Any]] = []
    form_counts: dict[str, int] = {}
    timeline_events: list[dict[str, Any]] = []
    meta: dict[str, str] = {}
    total_filings = 0
    total_fundamentals = 0
    latest_filing_at: str | None = None

    try:
        tables = {
            str(r["name"])
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "meta" in tables:
            meta = {str(r["k"]): str(r["v"]) for r in con.execute("SELECT k, v FROM meta")}
            latest_sec_ts = normalize_ts(meta.get("last_sync_ts"))

        sync_map: dict[str, dict[str, Any]] = {}
        if "sec_sync_state" in tables:
            for r in con.execute("SELECT * FROM sec_sync_state ORDER BY symbol ASC"):
                sym = str(r["symbol"]).upper()
                upd_ts = normalize_ts(r["updated_ts"])
                if upd_ts and (latest_sec_ts is None or upd_ts > latest_sec_ts):
                    latest_sec_ts = upd_ts
                st_rec = {
                    "symbol": sym,
                    "cik": str(r["cik"] or ""),
                    "companyName": str(r["company_name"] or ""),
                    "status": str(r["status"] or "unknown"),
                    "filingsCount": int(r["filings_count"] or 0),
                    "fundamentalsCount": int(r["fundamentals_count"] or 0),
                    "latestFilingAt": str(r["latest_filing_at"] or "") or None,
                    "latestPeriodEnd": str(r["latest_period_end"] or "") or None,
                    "errorMessage": str(r["error_message"] or ""),
                    "updatedAt": iso_from_ts(upd_ts),
                }
                sync_state_out.append(st_rec)
                sync_map[sym] = st_rec

        if "sec_filings" in tables:
            total_filings = int(
                con.execute("SELECT COUNT(*) FROM sec_filings WHERE accepted_ts <= ?", (now_i,)).fetchone()[0]
            )
            for r in con.execute(
                "SELECT form, COUNT(*) AS n FROM sec_filings WHERE accepted_ts <= ? GROUP BY form ORDER BY n DESC",
                (now_i,),
            ):
                form_counts[str(r["form"])] = int(r["n"])

            # Balanced recent feed: up to 60 material filings (non-Form 4) + up to 40 Form 4 insider filings
            mat_rows = con.execute(
                """
                SELECT accession_number, symbol, cik, company_name, form, filing_date,
                       acceptance_at, accepted_ts, report_date, items, event_type,
                       importance, title, url
                FROM sec_filings
                WHERE accepted_ts <= ? AND form NOT IN ('4', '4/A')
                ORDER BY accepted_ts DESC
                LIMIT 60
                """,
                (now_i,),
            ).fetchall()
            f4_rows = con.execute(
                """
                SELECT accession_number, symbol, cik, company_name, form, filing_date,
                       acceptance_at, accepted_ts, report_date, items, event_type,
                       importance, title, url
                FROM sec_filings
                WHERE accepted_ts <= ? AND form IN ('4', '4/A')
                ORDER BY accepted_ts DESC
                LIMIT 40
                """,
                (now_i,),
            ).fetchall()

            def _map_filing(r: sqlite3.Row) -> dict[str, Any]:
                acc_ts = int(r["accepted_ts"] or 0)
                acc_at = str(r["acceptance_at"] or "") or iso_from_ts(float(acc_ts))
                return {
                    "accessionNumber": str(r["accession_number"]),
                    "symbol": str(r["symbol"]).upper(),
                    "cik": str(r["cik"] or ""),
                    "companyName": str(r["company_name"] or ""),
                    "form": str(r["form"]),
                    "filingDate": str(r["filing_date"] or ""),
                    "acceptanceAt": acc_at,
                    "acceptedTs": acc_ts,
                    "reportDate": str(r["report_date"] or "") or None,
                    "items": str(r["items"] or ""),
                    "eventType": str(r["event_type"] or "sec_filing"),
                    "importance": str(r["importance"] or "medium"),
                    "title": str(r["title"] or f"{r['symbol']} SEC Form {r['form']}"),
                    "url": str(r["url"] or ""),
                }

            seen_acc: set[str] = set()
            merged: list[dict[str, Any]] = []
            for r in list(mat_rows) + list(f4_rows):
                item = _map_filing(r)
                if item["accessionNumber"] not in seen_acc:
                    seen_acc.add(item["accessionNumber"])
                    merged.append(item)
            merged.sort(key=lambda x: x["acceptedTs"], reverse=True)
            filings_out = merged[:100]
            if filings_out:
                latest_filing_at = filings_out[0]["acceptanceAt"]

            # Timetable events: bucketed 1 per (symbol, category, 12h) matching event_study.py
            sec_buckets: set[tuple[str, str, int]] = set()
            mat_ev_cnt = 0
            f4_ev_cnt = 0
            for item in filings_out:
                acc_ts = item["acceptedTs"]
                if acc_ts < min_ev_ts:
                    continue
                form_u = item["form"].upper()
                is_f4 = form_u in ("4", "4/A")
                if is_f4 and f4_ev_cnt >= 20:
                    continue
                if not is_f4 and mat_ev_cnt >= 40:
                    continue
                cat = "SEC_FORM4" if is_f4 else "SEC_8K"
                bk = (item["symbol"], cat, acc_ts // (12 * 3600))
                if bk in sec_buckets:
                    continue
                sec_buckets.add(bk)
                if is_f4:
                    f4_ev_cnt += 1
                else:
                    mat_ev_cnt += 1
                items_note = f" · Items {item['items']}" if item["items"] else ""
                timeline_events.append(
                    {
                        "eventId": f"sec:{item['accessionNumber']}:{item['symbol']}",
                        "source": "sec_edgar_public",
                        "sourceName": f"SEC {item['form']}",
                        "studyCategory": cat,
                        "swimlane": "us_equity",
                        "market": "us_equity",
                        "symbols": [item["symbol"]],
                        "title": item["title"][:140],
                        "summary": f"{item['companyName']} · Form {item['form']}{items_note} · 披露 {item['filingDate']}",
                        "url": item["url"],
                        "occurredAt": item["acceptanceAt"],
                        "occurredTs": acc_ts,
                        "isScheduled": False,
                        "direction": "neutral",
                        "severity": "high" if item["importance"] == "high" else "medium",
                        "impactWindow": {
                            "leadMinutes": 0,
                            "decayMinutes": 1440 if item["importance"] == "high" else 720,
                            "source": "taxonomy_default",
                        },
                    }
                )

        if "sec_fundamentals" in tables:
            total_fundamentals = int(
                con.execute(
                    "SELECT COUNT(*) FROM sec_fundamentals WHERE COALESCE(filed_ts, 0) <= ?",
                    (now_i,),
                ).fetchone()[0]
            )
            f_rows = con.execute(
                """
                SELECT symbol, cik, metric_name, period_end, period_start, fiscal_year,
                       fiscal_quarter, form, accession_number, filed_date, filed_at,
                       filed_ts, value, unit, currency
                FROM sec_fundamentals
                WHERE COALESCE(filed_ts, 0) <= ?
                ORDER BY symbol ASC, COALESCE(filed_ts, 0) DESC, period_end DESC
                """,
                (now_i,),
            ).fetchall()

            periods_by_sym: dict[str, dict[tuple[str, str], dict[str, Any]]] = collections.defaultdict(dict)
            for r in f_rows:
                sym = str(r["symbol"]).upper()
                metric = str(r["metric_name"])
                val = safe_float(r["value"], float("nan"))
                if not math.isfinite(val):
                    continue
                entry = fundamentals_by_sym.setdefault(
                    sym,
                    {
                        "symbol": sym,
                        "cik": str(r["cik"] or ""),
                        "companyName": sync_map.get(sym, {}).get("companyName", ""),
                        "filingsCount": sync_map.get(sym, {}).get("filingsCount", 0),
                        "fundamentalsCount": sync_map.get(sym, {}).get("fundamentalsCount", 0),
                        "latestFilingAt": sync_map.get(sym, {}).get("latestFilingAt"),
                        "latestPeriodEnd": sync_map.get(sym, {}).get("latestPeriodEnd"),
                        "latest": {},
                        "recentPeriods": [],
                    },
                )
                rec = {
                    "value": round(val, 6) if str(r["unit"] or "") == "ratio" else round(val, 2),
                    "unit": str(r["unit"] or ""),
                    "currency": str(r["currency"]) if r["currency"] else None,
                    "periodEnd": str(r["period_end"]),
                    "periodStart": str(r["period_start"]) if r["period_start"] else None,
                    "fiscalYear": int(r["fiscal_year"]) if r["fiscal_year"] is not None else None,
                    "fiscalQuarter": int(r["fiscal_quarter"]) if r["fiscal_quarter"] is not None else None,
                    "form": str(r["form"] or ""),
                    "filedDate": str(r["filed_date"] or ""),
                    "filedAt": str(r["filed_at"] or "") or iso_from_ts(normalize_ts(r["filed_ts"])),
                    "filedTs": int(r["filed_ts"] or 0),
                    "accessionNumber": str(r["accession_number"] or ""),
                }
                if metric not in entry["latest"]:
                    entry["latest"][metric] = rec

                pkey = (str(r["period_end"]), str(r["form"] or ""))
                pbox = periods_by_sym[sym].setdefault(
                    pkey,
                    {
                        "periodEnd": str(r["period_end"]),
                        "form": str(r["form"] or ""),
                        "fiscalYear": rec["fiscalYear"],
                        "fiscalQuarter": rec["fiscalQuarter"],
                        "filedDate": rec["filedDate"],
                        "filedAt": rec["filedAt"],
                        "filedTs": rec["filedTs"],
                        "metrics": {},
                    },
                )
                if metric not in pbox["metrics"]:
                    pbox["metrics"][metric] = rec["value"]

            for sym, pmap in periods_by_sym.items():
                sorted_periods = sorted(
                    pmap.values(),
                    key=lambda p: (p["periodEnd"], p["filedTs"]),
                    reverse=True,
                )[:4]
                fundamentals_by_sym[sym]["recentPeriods"] = sorted_periods
    finally:
        con.close()

    ok_symbols = sum(1 for s in sync_state_out if s["status"] == "ok")
    payload = {
        "available": bool(filings_out or fundamentals_by_sym),
        "updatedAt": meta.get("last_sync_at") or iso_from_ts(latest_sec_ts),
        "summary": {
            "totalFilings": total_filings,
            "totalFundamentals": total_fundamentals,
            "syncedSymbols": len(sync_state_out),
            "okSymbols": ok_symbols,
            "formCounts": form_counts,
            "latestFilingAt": latest_filing_at,
            "phase4LastEmitDate": meta.get("phase4_last_emit_date"),
            "phase4LastBatch": meta.get("phase4_last_batch"),
        },
        "filings": filings_out,
        "fundamentalsBySymbol": fundamentals_by_sym,
        "syncState": sync_state_out,
    }
    return payload, timeline_events, latest_sec_ts


def export_equities_and_timetable(
    eq_db_path: Path,
    watchlist_path: Path,
    sm_events: list[dict[str, Any]],
    es_cat_stats: dict[str, dict[str, Any]] | None = None,
    es_outcomes_by_id: dict[str, dict[str, Any]] | None = None,
    sec_data: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], float | None]:
    wl = load_json_file(watchlist_path, {})
    groups_cfg = wl.get("groups") or []
    group_labels = {str(g["id"]): str(g["label"]) for g in groups_cfg if isinstance(g, dict)}
    symbols_cfg = wl.get("symbols") or []

    con = open_ro_db(eq_db_path)
    if con is None:
        compact_sec_empty = (
            {
                "available": bool(sec_data.get("available")),
                "updatedAt": sec_data.get("updatedAt"),
                "summary": sec_data.get("summary") or {},
                "recentFilings": list(sec_data.get("filings") or [])[:40],
            }
            if isinstance(sec_data, dict)
            else {"available": False, "updatedAt": None, "summary": {}, "recentFilings": []}
        )
        empty_eq = {
            "available": False,
            "groups": [],
            "items": [],
            "seriesBySymbol": {},
            "upcomingEarnings": [],
            "hkexSummary": {"count": 0, "advancing": 0, "declining": 0, "avg1dPct": None, "announcementsCount": 0, "anchors": []},
            "hkexAnnouncements": [],
            "secEdgar": compact_sec_empty,
        }
        empty_tt = {"available": bool(sm_events), "events": sm_events, "priceOverlay": {}, "upcomingHighlights": []}
        return empty_eq, empty_tt, {"available": False, "anchors": [], "upcomingMacro": []}, None

    now_i = int(now_ts())
    today_iso = datetime.fromtimestamp(now_i, tz=UTC).strftime("%Y-%m-%d")
    latest_eq_ts: float | None = None

    try:
        meta = {str(r["k"]): str(r["v"]) for r in con.execute("SELECT k, v FROM meta")}
        intraday_ts = normalize_ts(meta.get("last_intraday_ts"))
        daily_ts = normalize_ts(meta.get("last_daily_ts"))
        latest_eq_ts = max((t for t in (intraday_ts, daily_ts) if t is not None), default=None)

        quotes = {str(r["symbol"]): dict(r) for r in con.execute("SELECT * FROM latest_quotes")}
        metrics_map = {str(r["symbol"]): dict(r) for r in con.execute("SELECT * FROM equity_metrics")}

        # Earnings mapped by symbol (nearest upcoming >= today)
        earnings_rows = [dict(r) for r in con.execute("SELECT * FROM earnings_calendar ORDER BY report_date ASC")]
        next_earnings_by_sym: dict[str, dict[str, Any]] = {}
        upcoming_earnings: list[dict[str, Any]] = []
        today_dt = datetime.strptime(today_iso, "%Y-%m-%d").date()
        for er in earnings_rows:
            rd = str(er["report_date"])
            days_away = (datetime.strptime(rd, "%Y-%m-%d").date() - today_dt).days
            item_e = {
                "symbol": str(er["symbol"]),
                "reportDate": rd,
                "session": str(er["session"]),
                "companyName": str(er["company_name"]),
                "epsForecast": str(er["eps_forecast"] or ""),
                "marketCapUsd": safe_float(er["market_cap_usd"]) if er["market_cap_usd"] else None,
                "isWatchlist": bool(er["is_watchlist"]),
                "daysAway": days_away,
            }
            if days_away >= 0:
                upcoming_earnings.append(item_e)
                if item_e["symbol"] not in next_earnings_by_sym:
                    next_earnings_by_sym[item_e["symbol"]] = item_e

        # Daily bars for last 90 days (for SMA + 60d chart + 30d normalized comparison)
        raw_bars_by_sym: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for r in con.execute("SELECT symbol, bar_date, open, high, low, close, volume FROM bars_1d ORDER BY symbol, bar_date ASC"):
            raw_bars_by_sym[str(r["symbol"])].append(
                {
                    "date": str(r["bar_date"]),
                    "open": round(safe_float(r["open"]), 4),
                    "high": round(safe_float(r["high"]), 4),
                    "low": round(safe_float(r["low"]), 4),
                    "close": round(safe_float(r["close"]), 4),
                    "volume": round(safe_float(r["volume"]), 0),
                }
            )

        # BTC 1d reference (prefer bars_1d collected from Binance 200d, fallback to bars_1h)
        btc_daily_map: dict[str, float] = {b["date"]: b["close"] for b in raw_bars_by_sym.get("BTC", [])}
        if not btc_daily_map:
            for r in con.execute("SELECT ts, close FROM bars_1h WHERE symbol='BTC' ORDER BY ts ASC"):
                d_str = datetime.fromtimestamp(int(r["ts"]), tz=UTC).strftime("%Y-%m-%d")
                btc_daily_map[d_str] = safe_float(r["close"])
        spy_daily_map = {b["date"]: b["close"] for b in raw_bars_by_sym.get("SPY", [])}

        items_out: list[dict[str, Any]] = []
        series_by_symbol: dict[str, dict[str, Any]] = {}
        group_acc: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)

        for cfg_item in symbols_cfg:
            sym = str(cfg_item["symbol"]).upper()
            q = quotes.get(sym)
            m = metrics_map.get(sym)
            bars = raw_bars_by_sym.get(sym, [])
            if not q and not m:
                continue
            price = safe_float(q["price"]) if q else safe_float(m["price"])
            c1d = q["change_1d_pct"] if (q and q["change_1d_pct"] is not None) else (m["change_1d_pct"] if m else None)
            grp = str(cfg_item.get("group") or (q["sector_group"] if q else "other"))

            # Build 60-day bar series with rolling SMA20 / SMA50
            closes_all = [b["close"] for b in bars]
            enriched_bars = []
            for idx, b in enumerate(bars):
                s20 = round(sum(closes_all[idx - 19 : idx + 1]) / 20.0, 4) if idx >= 19 else None
                s50 = round(sum(closes_all[idx - 49 : idx + 1]) / 50.0, 4) if idx >= 49 else None
                enriched_bars.append({**b, "sma20": s20, "sma50": s50})
            chart_bars = enriched_bars[-60:]

            # 30-bar normalized % comparison vs SPY & BTC
            comp_bars = bars[-30:]
            comp_dates: list[str] = []
            sym_pct: list[float | None] = []
            spy_pct: list[float | None] = []
            btc_pct: list[float | None] = []
            if comp_bars:
                base_sym = comp_bars[0]["close"]
                base_spy = spy_daily_map.get(comp_bars[0]["date"])
                base_btc = next((btc_daily_map[b["date"]] for b in comp_bars if b["date"] in btc_daily_map), None)
                for b in comp_bars:
                    comp_dates.append(b["date"])
                    sym_pct.append(round(((b["close"] / base_sym) - 1.0) * 100.0, 2) if base_sym > 0 else None)
                    sv = spy_daily_map.get(b["date"])
                    spy_pct.append(round(((sv / base_spy) - 1.0) * 100.0, 2) if sv and base_spy and base_spy > 0 else None)
                    bv = btc_daily_map.get(b["date"])
                    btc_pct.append(round(((bv / base_btc) - 1.0) * 100.0, 2) if bv and base_btc and base_btc > 0 else None)

            series_by_symbol[sym] = {
                "bars": chart_bars,
                "comparison": {
                    "dates": comp_dates,
                    "symbolPct": sym_pct,
                    "spyPct": spy_pct,
                    "btcPct": btc_pct,
                },
            }

            exch_str = str(q["exchange"] if q else ("HKEX" if grp == "hkex_tech" else "US"))
            curr_str = str(q["currency"] if q else ("HKD" if grp == "hkex_tech" else "USD"))
            market_str = "hk_equity" if (grp == "hkex_tech" or exch_str.upper() == "HKEX") else "us_equity"
            sec_sym_info = (sec_data.get("fundamentalsBySymbol") or {}).get(sym) if isinstance(sec_data, dict) else None
            compact_sec = (
                {
                    "latest": sec_sym_info.get("latest") or {},
                    "filingsCount": sec_sym_info.get("filingsCount", 0),
                    "fundamentalsCount": sec_sym_info.get("fundamentalsCount", 0),
                    "latestFilingAt": sec_sym_info.get("latestFilingAt"),
                    "latestPeriodEnd": sec_sym_info.get("latestPeriodEnd"),
                }
                if isinstance(sec_sym_info, dict)
                else None
            )

            row_item = {
                "symbol": sym,
                "name": str(cfg_item.get("name") or (q["name"] if q else sym)),
                "group": grp,
                "groupLabel": group_labels.get(grp, grp),
                "market": market_str,
                "note": str(cfg_item.get("note") or ""),
                "exchange": exch_str,
                "currency": curr_str,
                "price": round(price, 4),
                "change1dPct": round(safe_float(c1d), 2) if c1d is not None else None,
                "change5dPct": round(safe_float(m["change_5d_pct"]), 2) if (m and m["change_5d_pct"] is not None) else None,
                "change20dPct": round(safe_float(m["change_20d_pct"]), 2) if (m and m["change_20d_pct"] is not None) else None,
                "rsi14": round(safe_float(m["rsi_14"]), 2) if (m and m["rsi_14"] is not None) else None,
                "sma20": round(safe_float(m["sma_20"]), 4) if (m and m["sma_20"] is not None) else None,
                "sma50": round(safe_float(m["sma_50"]), 4) if (m and m["sma_50"] is not None) else None,
                "volatility20dPct": round(safe_float(m["volatility_20d_pct"]), 2) if (m and m["volatility_20d_pct"] is not None) else None,
                "volumeRatio20d": round(safe_float(m["volume_ratio_20d"]), 2) if (m and m["volume_ratio_20d"] is not None) else None,
                "rsVsSpy20dPct": round(safe_float(m["rs_vs_spy_20d_pct"]), 2) if (m and m["rs_vs_spy_20d_pct"] is not None) else None,
                "corrBtc30d": round(safe_float(m["corr_btc_30d"]), 3) if (m and m["corr_btc_30d"] is not None) else None,
                "barCount": int(m["bar_count"]) if m else len(bars),
                "asOfDate": str(m["as_of_date"]) if m else (bars[-1]["date"] if bars else today_iso),
                "spark": [b["close"] for b in bars[-24:]],
                "nextEarnings": next_earnings_by_sym.get(sym),
                "secFundamentals": compact_sec,
            }
            items_out.append(row_item)
            group_acc[grp].append(row_item)

        groups_out = []
        for g in groups_cfg:
            gid = str(g["id"])
            gitems = group_acc.get(gid, [])
            c1s = [i["change1dPct"] for i in gitems if i["change1dPct"] is not None]
            c20s = [i["change20dPct"] for i in gitems if i["change20dPct"] is not None]
            best = max(gitems, key=lambda x: x["change1dPct"] if x["change1dPct"] is not None else -999, default=None)
            groups_out.append(
                {
                    "id": gid,
                    "label": str(g["label"]),
                    "count": len(gitems),
                    "advancing": sum(1 for v in c1s if v > 0),
                    "declining": sum(1 for v in c1s if v < 0),
                    "avg1dPct": round(sum(c1s) / len(c1s), 2) if c1s else None,
                    "avg20dPct": round(sum(c20s) / len(c20s), 2) if c20s else None,
                    "topSymbol": best["symbol"] if best else None,
                }
            )

        # Calendar events (past 120d through next 45d for historical + future zoomable timetable)
        min_cal = now_i - 120 * 86400
        max_cal = now_i + 45 * 86400
        cal_events: list[dict[str, Any]] = []
        for r in con.execute(
            "SELECT * FROM calendar_events WHERE occurred_ts BETWEEN ? AND ? ORDER BY occurred_ts ASC",
            (min_cal, max_cal),
        ):
            occ_ts = int(r["occurred_ts"])
            try:
                syms = json.loads(r["symbols_json"])
            except ValueError:
                syms = ["SPY"]
            cal_events.append(
                {
                    "eventId": str(r["event_id"]),
                    "source": str(r["source"]),
                    "sourceName": str(r["category"]),
                    "swimlane": str(r["swimlane"]),
                    "market": "macro" if str(r["swimlane"]) == "macro" else "us_equity",
                    "symbols": syms,
                    "title": str(r["title"]),
                    "summary": str(r["summary"] or ""),
                    "occurredAt": str(r["occurred_at"]),
                    "occurredTs": occ_ts,
                    "isScheduled": occ_ts > now_i,
                    "direction": str(r["direction"]),
                    "severity": str(r["severity"]),
                    "impactWindow": {
                        "leadMinutes": int(r["lead_minutes"]),
                        "decayMinutes": int(r["decay_minutes"]),
                        "source": "taxonomy_default",
                    },
                }
            )

        # HKEX announcements (guarded for backward compatibility with older equities.db)
        hkex_announcements: list[dict[str, Any]] = []
        hkex_timeline_events: list[dict[str, Any]] = []
        has_hkex_ann = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hkex_announcements'"
        ).fetchone()
        if has_hkex_ann is not None:
            hk_buckets: set[tuple[str, int]] = set()
            for r in con.execute(
                """
                SELECT announcement_id, symbol, company_name, title, summary, url,
                       published_ts, published_at, event_type, sentiment, importance, source
                FROM hkex_announcements
                WHERE published_ts <= ?
                ORDER BY published_ts DESC
                LIMIT 100
                """,
                (now_i,),
            ):
                pub_ts = int(r["published_ts"] or 0)
                sym_hk = str(r["symbol"]).upper()
                sent_hk = str(r["sentiment"] or "neutral").lower()
                imp_hk = str(r["importance"] or "medium").lower()
                pub_at = str(r["published_at"] or "") or iso_from_ts(float(pub_ts))
                if len(hkex_announcements) < 50:
                    hkex_announcements.append(
                        {
                            "id": str(r["announcement_id"]),
                            "symbol": sym_hk,
                            "companyName": str(r["company_name"] or ""),
                            "title": str(r["title"] or ""),
                            "summary": str(r["summary"] or "")[:360],
                            "url": str(r["url"] or ""),
                            "publishedTs": pub_ts,
                            "publishedAt": pub_at,
                            "eventType": str(r["event_type"] or "hkex_announcement"),
                            "sentiment": sent_hk,
                            "importance": imp_hk,
                            "source": str(r["source"] or "yahoo_hk_rss"),
                        }
                    )
                if pub_ts >= min_cal and len(hkex_timeline_events) < 35:
                    bk = (sym_hk, pub_ts // (6 * 3600))
                    if bk not in hk_buckets:
                        hk_buckets.add(bk)
                        hkex_timeline_events.append(
                            {
                                "eventId": f"hkex:{r['announcement_id']}:{sym_hk}",
                                "source": "hkex_public",
                                "sourceName": "HKEX 公告",
                                "studyCategory": "HKEX_EVENT",
                                "swimlane": "us_equity",
                                "market": "hk_equity",
                                "symbols": [sym_hk],
                                "title": f"[{sym_hk}] {str(r['title'] or '')}"[:140],
                                "summary": f"{str(r['company_name'] or sym_hk)} · {str(r['summary'] or '')[:180]}",
                                "url": str(r["url"] or ""),
                                "occurredAt": pub_at,
                                "occurredTs": pub_ts,
                                "isScheduled": False,
                                "direction": "bullish" if sent_hk == "positive" else "bearish" if sent_hk == "negative" else "neutral",
                                "severity": "high" if imp_hk == "high" else "medium",
                                "impactWindow": {"leadMinutes": 0, "decayMinutes": 720, "source": "taxonomy_default"},
                            }
                        )

        # 1h price overlay series (past 60 days)
        overlay_cutoff = now_i - 60 * 86400
        price_overlay: dict[str, list[list[float]]] = collections.defaultdict(list)
        min_1h_ts: int | None = None
        for r in con.execute(
            "SELECT symbol, ts, close FROM bars_1h WHERE ts >= ? ORDER BY symbol, ts ASC",
            (overlay_cutoff,),
        ):
            ts_v = int(r["ts"])
            if min_1h_ts is None or ts_v < min_1h_ts:
                min_1h_ts = ts_v
            price_overlay[str(r["symbol"])].append([ts_v, round(safe_float(r["close"]), 4)])

        # 1d price overlay series (past 180 days) for multi-month historical pan/zoom & homepage hero chart
        daily_cutoff = now_i - 185 * 86400
        price_overlay_daily: dict[str, list[list[float]]] = {}
        min_1d_ts: int | None = None
        for sym_k, bars_list in raw_bars_by_sym.items():
            pts_d: list[list[float]] = []
            for b in bars_list:
                try:
                    # 21:00 UTC aligns nicely with US close & daily crypto progression
                    dt_d = datetime.strptime(b["date"], "%Y-%m-%d").replace(hour=21, tzinfo=UTC)
                    ts_d = int(dt_d.timestamp())
                except ValueError:
                    continue
                if ts_d >= daily_cutoff:
                    if min_1d_ts is None or ts_d < min_1d_ts:
                        min_1d_ts = ts_d
                    pts_d.append([ts_d, round(safe_float(b["close"]), 4)])
            if pts_d:
                price_overlay_daily[sym_k] = pts_d
    finally:
        con.close()

    # Preserve all calendar events (historical + future) alongside up to 340 smart-money/SEC/HKEX events (total <= 500)
    combined_stream = list(sm_events) + hkex_timeline_events
    capped_sm = sorted(combined_stream, key=lambda e: e.get("occurredTs") or 0, reverse=True)[:340]
    all_tt_events = cal_events + capped_sm
    all_tt_events.sort(key=lambda e: e.get("occurredTs") or 0, reverse=True)
    all_tt_events = all_tt_events[:500]

    # Attach Phase 3B Event Study empirical stats + calibrated impactWindow onto matching Timetable events
    cat_stats_map = es_cat_stats or {}
    outcomes_map = es_outcomes_by_id or {}
    calibrated_events_count = 0
    for ev in all_tt_events:
        cat_key = _resolve_study_category(ev)
        cs = cat_stats_map.get(cat_key)
        if not cs or cs.get("sampleCount", 0) <= 0:
            continue
        ev_id = str(ev.get("eventId") or "")
        matched_oc = outcomes_map.get(ev_id)
        if matched_oc is None and ev_id.startswith("intel:"):
            matched_oc = outcomes_map.get(ev_id[len("intel:") :])
        if matched_oc is None:
            for sym in ev.get("symbols") or []:
                matched_oc = outcomes_map.get(f"{ev_id}:{sym}")
                if matched_oc is not None:
                    break
        h = cs.get("horizons") or {}
        ev["eventStudyRef"] = {
            "category": cat_key,
            "categoryLabel": cs["label"],
            "sampleCount": cs["sampleCount"],
            "ret1hAvgPct": (h.get("1h") or {}).get("avgRetPct"),
            "ret4hAvgPct": (h.get("4h") or {}).get("avgRetPct"),
            "ret24hAvgPct": (h.get("24h") or {}).get("avgRetPct"),
            "ret7dAvgPct": (h.get("7d") or {}).get("avgRetPct"),
            "winRate24hPct": (h.get("24h") or {}).get("winRatePct"),
            "mfe24hAvgPct": cs.get("mfe24hAvgPct"),
            "mae24hAvgPct": cs.get("mae24hAvgPct"),
            "volAmpRatio": cs.get("volAmpRatio"),
            "medianPeakHours": cs.get("medianPeakHours"),
            "isCalibrated": bool(cs.get("isCalibrated")),
            "realized24hPct": matched_oc.get("ret24hPct") if matched_oc else None,
            "realized7dPct": matched_oc.get("ret7dPct") if matched_oc else None,
        }
        if cs.get("isCalibrated"):
            ev["impactWindow"] = {
                "leadMinutes": int(cs["calibratedLeadMinutes"]),
                "decayMinutes": int(cs["calibratedDecayMinutes"]),
                "source": "event_study_calibrated",
            }
            calibrated_events_count += 1

    ev_ts_vals = [int(e["occurredTs"]) for e in all_tt_events if e.get("occurredTs")]
    earliest_ev_ts = min(ev_ts_vals) if ev_ts_vals else now_i - 90 * 86400
    latest_ev_ts = max(ev_ts_vals) if ev_ts_vals else now_i + 30 * 86400
    min_bound_ts = min(t for t in (min_1d_ts, earliest_ev_ts, now_i - 120 * 86400) if t is not None)
    max_bound_ts = max(latest_ev_ts + 2 * 86400, now_i + 35 * 86400)

    upcoming_highlights = [
        {
            "eventId": e["eventId"],
            "title": e["title"],
            "category": e["sourceName"],
            "swimlane": e["swimlane"],
            "severity": e["severity"],
            "occurredAt": e["occurredAt"],
            "hoursAway": round(((e["occurredTs"] or now_i) - now_i) / 3600.0, 1),
            "symbols": e["symbols"],
            "summary": e.get("summary", ""),
        }
        for e in sorted(cal_events, key=lambda x: x["occurredTs"])
        if (e["occurredTs"] or 0) >= now_i - 3600
    ][:12]

    anchor_syms = ("SPY", "QQQ", "NVDA", "ANT", "SKHY", "MSTR")
    hkex_anchor_syms = ("0700.HK", "9988.HK", "3690.HK", "0981.HK")
    items_by_sym = {i["symbol"]: i for i in items_out}
    anchors = [items_by_sym[s] for s in anchor_syms if s in items_by_sym]
    hkex_items = [i for i in items_out if i.get("group") == "hkex_tech" or i.get("market") == "hk_equity"]
    hkex_c1 = [i["change1dPct"] for i in hkex_items if i.get("change1dPct") is not None]
    hkex_summary = {
        "count": len(hkex_items),
        "advancing": sum(1 for v in hkex_c1 if v > 0),
        "declining": sum(1 for v in hkex_c1 if v < 0),
        "avg1dPct": round(sum(hkex_c1) / len(hkex_c1), 2) if hkex_c1 else None,
        "announcementsCount": len(hkex_announcements),
        "anchors": [items_by_sym[s] for s in hkex_anchor_syms if s in items_by_sym],
    }
    compact_sec_edgar = (
        {
            "available": bool(sec_data.get("available")),
            "updatedAt": sec_data.get("updatedAt"),
            "summary": sec_data.get("summary") or {},
            "recentFilings": list(sec_data.get("filings") or [])[:40],
        }
        if isinstance(sec_data, dict)
        else {"available": False, "updatedAt": None, "summary": {}, "recentFilings": []}
    )

    equities_payload = {
        "available": bool(items_out),
        "updatedAt": iso_from_ts(latest_eq_ts),
        "groups": groups_out,
        "items": items_out,
        "seriesBySymbol": series_by_symbol,
        "upcomingEarnings": upcoming_earnings[:20],
        "hkexSummary": hkex_summary,
        "hkexAnnouncements": hkex_announcements,
        "secEdgar": compact_sec_edgar,
    }
    timetable_payload = {
        "available": bool(all_tt_events),
        "nowTs": now_i,
        "nowIso": iso_from_ts(now_i),
        "bounds": {
            "minTs": min_bound_ts,
            "maxTs": max_bound_ts,
            "earliestEventTs": earliest_ev_ts,
            "latestEventTs": latest_ev_ts,
            "hourlyFromTs": min_1h_ts,
            "dailyFromTs": min_1d_ts,
        },
        "events": all_tt_events,
        "priceOverlay": dict(price_overlay),
        "priceOverlayDaily": price_overlay_daily,
        "upcomingHighlights": upcoming_highlights,
        "calibratedEventsCount": calibrated_events_count,
    }
    overview_eq_summary = {
        "available": bool(items_out),
        "count": len(items_out),
        "advancing": sum(1 for i in items_out if (i["change1dPct"] or 0) > 0),
        "declining": sum(1 for i in items_out if (i["change1dPct"] or 0) < 0),
        "anchors": anchors,
        "hkexSummary": hkex_summary,
        "secSummary": compact_sec_edgar["summary"],
        "upcomingMacro": upcoming_highlights[:5],
    }
    return equities_payload, timetable_payload, overview_eq_summary, latest_eq_ts


def export_health(
    sm_root: Path,
    whale_ts: float | None,
    market_ts: float | None,
    tape_ts: float | None,
    traders_ts: float | None,
    intel_ts: float | None,
    equities_ts: float | None = None,
    eq_db_path: Path | None = None,
    intel_db_path: Path | None = None,
    es_db_path: Path | None = None,
    sec_ts: float | None = None,
    sec_db_path: Path | None = None,
) -> dict[str, Any]:
    now = now_ts()
    checks: list[dict[str, Any]] = []

    def add_check(key: str, label: str, ok: bool, detail: str, age_seconds: float | None = None, warn_only: bool = False) -> None:
        status = "healthy" if ok else ("warning" if warn_only else "error")
        checks.append(
            {
                "key": key,
                "label": label,
                "status": status,
                "detail": detail,
                "ageSeconds": round(age_seconds, 1) if age_seconds is not None else None,
            }
        )

    # 1. Crontab check (graceful fallback under systemd NoNewPrivileges sandbox where sgid crontab is blocked)
    cron_count = 0
    push_log = sm_root / "push.log"
    push_age = max(0.0, now - push_log.stat().st_mtime) if push_log.is_file() else None
    try:
        cp = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=5)
        if cp.returncode == 0:
            txt = cp.stdout
            cron_lines = [ln for ln in txt.splitlines() if ln.strip() and not ln.strip().startswith("#")]
            cron_count = len(cron_lines)
            required = ("push.py poll", "push.py hl", "push.py xrt", "push.py digest", "tape_boot.sh", "pool.py scan", "hunt.py")
            missing = [k for k in required if k not in txt]
            add_check("crontab", "Crontab 定时任务", not missing, f"{cron_count} 条生效" if not missing else f"缺少 {', '.join(missing)}")
        else:
            inferred_ok = push_age is not None and push_age <= 600 and whale_ts is not None and (now - whale_ts) <= 600
            add_check(
                "crontab",
                "Crontab 调度活性",
                inferred_ok,
                "沙盒隔离 · 已由 push.log 与快照心跳证实调度活跃" if inferred_ok else "调度心跳超时，请在宿主机执行 crontab -l 核对",
                push_age,
                warn_only=not inferred_ok,
            )
    except Exception as exc:
        add_check("crontab", "Crontab 定时任务", False, f"检查异常: {exc}", warn_only=True)

    # 2. push.log freshness & 2h errors
    if push_log.is_file():
        age_s = push_age if push_age is not None else max(0.0, now - push_log.stat().st_mtime)
        lines = push_log.read_text(encoding="utf-8", errors="replace").splitlines()[-300:]
        err_cnt = sum(1 for ln in lines if "✗" in ln)
        add_check("push_log", "Discord 直推日志 (push.log)", age_s <= 600, f"{int(age_s)}s 前更新 · 近300行失败 {err_cnt} 次", age_s, warn_only=age_s <= 1800)
    else:
        add_check("push_log", "Discord 直推日志 (push.log)", False, "文件不存在")

    # 3-7. DB freshness
    def check_ts(key: str, label: str, ts: float | None, max_s: float, warn_s: float | None = None) -> None:
        if ts is None:
            add_check(key, label, False, "无时间戳")
            return
        age = max(0.0, now - ts)
        ok = age <= max_s
        warn_only = bool(warn_s and age <= warn_s)
        mins = age / 60.0
        detail = f"{int(age)}s 前" if age < 120 else f"{mins:.1f} 分钟前"
        add_check(key, label, ok, detail, age, warn_only=warn_only)

    check_ts("whales_db", "HL 巨鲸快照 (wallets.db)", whale_ts, 600, 1200)
    check_ts("traders_db", "带单员快照 (aoying.db)", traders_ts, 900, 1800)
    check_ts("tape_ws", "WS 逐笔成交流 (tape.db)", tape_ts, 180, 600)
    check_ts("market_db", "CoinGlass 衍生品 (market.db)", market_ts, 4800, 9000)
    check_ts("intel_x", "X 链上情报 (x_posts)", intel_ts, 14400, 28800)
    if eq_db_path is not None:
        check_ts("equities_db", "美股/港股与日历热库 (equities.db)", equities_ts, 7200, 86400)
    if sec_db_path is not None and (sec_db_path.is_file() or sec_ts is not None):
        check_ts("sec_edgar_db", "SEC EDGAR 公告与财报热库 (sec_edgar.sqlite)", sec_ts, 100800, 259200)

    # 8-9. Scheduled logs
    for fname, key, label, max_h in (("hunt.log", "hunt_log", "机会扫描 (hunt.log)", 3.0), ("pool.log", "pool_log", "候选池扫描 (pool.log)", 9.0)):
        p = sm_root / fname
        if p.is_file():
            age_s = max(0.0, now - p.stat().st_mtime)
            add_check(key, label, age_s <= max_h * 3600, f"{age_s / 3600:.1f} 小时前更新", age_s)
        else:
            add_check(key, label, False, "日志未生成", warn_only=True)

    # 10. Quiet window
    quiet = load_json_file(sm_root / "quiet.json", {})
    quiet_until = normalize_ts(quiet.get("until")) if isinstance(quiet, dict) else None
    quiet_active = bool(quiet_until and quiet_until > now)
    add_check("quiet_window", "推送静默窗口", True, f"静默至 {iso_from_ts(quiet_until)}" if quiet_active else "正常推送中")

    # DB sizes
    db_sizes = []
    total_db_bytes = 0
    for name in ("wallets.db", "tape.db", "aoying.db", "market.db", "calib.db", "predictions.db"):
        p = sm_root / name
        sz = p.stat().st_size if p.is_file() else 0
        total_db_bytes += sz
        db_sizes.append({"name": name, "sizeMb": round(sz / 1024 / 1024, 2), "exists": p.is_file()})
    for extra_name, extra_path in (
        ("equities.db", eq_db_path),
        ("sec_edgar.sqlite", sec_db_path),
        ("intel_hot.sqlite", intel_db_path),
        ("event_study.sqlite", es_db_path),
    ):
        if extra_path is not None:
            sz = extra_path.stat().st_size if extra_path.is_file() else 0
            total_db_bytes += sz
            db_sizes.append({"name": extra_name, "sizeMb": round(sz / 1024 / 1024, 2), "exists": extra_path.is_file()})

    error_count = sum(1 for c in checks if c["status"] == "error")
    warn_count = sum(1 for c in checks if c["status"] == "warning")
    overall = "error" if error_count else ("warning" if warn_count else "healthy")

    return {
        "overall": overall,
        "errorCount": error_count,
        "warningCount": warn_count,
        "cronCount": cron_count,
        "quietActive": quiet_active,
        "quietUntil": iso_from_ts(quiet_until) if quiet_active else None,
        "totalDbMb": round(total_db_bytes / 1024 / 1024, 2),
        "databases": db_sizes,
        "checks": checks,
    }


def export_shadow_portfolio(
    sm_root: Path,
    live_price_map: dict[str, float],
    v2_calibration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Track 2: Smart Money >=70 Shadow Portfolio projected from calib.db (read-only).

    Rules mirror hunt.py + calibrate.py triple-barrier semantics:
    - Score threshold: total >= 70
    - Deduplication: 12h per-(coin, dir) cooldown + max 1 concurrent open trade per coin (24h window)
    - Virtual sizing: $10,000 starting equity, fixed $1,000 notional per trade (10% allocation, 1x notional)
    - Triple-barrier evaluation: +2.4% TP / -1.2% SL / 24h timeout, 0.12% round-trip fee
    """
    starting_equity = 10000.0
    position_notional = 1000.0
    fee_pct = 0.12
    score_threshold = 70.0
    cooldown_h = 12
    horizon_h = 24
    tp_pct = 2.4
    sl_pct = -1.2

    assumptions = {
        "scoreThreshold": score_threshold,
        "cooldownHours": cooldown_h,
        "maxConcurrentPerCoin": 1,
        "startingEquityUsd": starting_equity,
        "positionNotionalUsd": position_notional,
        "roundTripFeePct": fee_pct,
        "tpPct": tp_pct,
        "slPct": sl_pct,
        "horizonHours": horizon_h,
        "note": "同 (币种, 方向) 12h 冷却 + 单币同时仅持 1 笔（24h 窗口），每笔固定 $1,000 名义本金与 0.12% 双边手续费；未满 24h 持仓按三屏障 [+2.4% / -1.2%] 限幅估值（同时保留现货偏离提示）。",
    }

    empty_summary = {
        "startingEquityUsd": starting_equity,
        "realizedEquityUsd": starting_equity,
        "currentEquityUsd": starting_equity,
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
    }

    con = open_ro_db(sm_root / "calib.db")
    if con is None:
        v1_empty = {
            "available": False,
            "assumptions": assumptions,
            "summary": empty_summary,
            "equityCurve": [],
            "byCoin": [],
            "trades": [],
        }
        v1_empty["v2Shadow"] = project_v2_shadow_portfolio(
            sm_root / "calib.db",
            live_price_map,
            v2_calibration=v2_calibration,
            v1_shadow=v1_empty,
        )
        return v1_empty

    now = now_ts()
    try:
        has_log = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='score_log'").fetchone()
        if not has_log:
            v1_empty = {
                "available": False,
                "assumptions": assumptions,
                "summary": empty_summary,
                "equityCurve": [],
                "byCoin": [],
                "trades": [],
            }
            v1_empty["v2Shadow"] = project_v2_shadow_portfolio(
                sm_root / "calib.db",
                live_price_map,
                v2_calibration=v2_calibration,
                v1_shadow=v1_empty,
                now_timestamp=now,
            )
            return v1_empty
        has_eval = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='score_eval'").fetchone()
        if has_eval:
            rows = con.execute(
                """
                SELECT l.ts, l.coin, l.dir, l.total, l.price, l.regime, l.why,
                       e.ret, e.label
                FROM score_log l
                LEFT JOIN score_eval e
                  ON e.ts = l.ts AND e.coin = l.coin AND e.dir = l.dir
                WHERE l.total >= ?
                ORDER BY l.ts ASC, l.total DESC, l.coin ASC, l.dir ASC
                """,
                (score_threshold,),
            ).fetchall()
        else:
            rows = con.execute(
                """
                SELECT ts, coin, dir, total, price, regime, why,
                       NULL AS ret, NULL AS label
                FROM score_log
                WHERE total >= ?
                ORDER BY ts ASC, total DESC, coin ASC, dir ASC
                """,
                (score_threshold,),
            ).fetchall()
    finally:
        con.close()

    raw_count = len(rows)
    cooldown_map: dict[tuple[str, str], float] = {}
    coin_busy_until: dict[str, float] = {}
    trades_chrono: list[dict[str, Any]] = []

    for r in rows:
        ts = normalize_ts(r["ts"])
        coin = str(r["coin"] or "").strip().upper()
        side = str(r["dir"] or "").strip().lower()
        entry_px = safe_float(r["price"], 0.0)
        if not ts or not coin or side not in ("long", "short") or entry_px <= 0:
            continue

        pair_key = (coin, side)
        if ts - cooldown_map.get(pair_key, -1e18) < cooldown_h * 3600:
            continue
        if ts < coin_busy_until.get(coin, -1e18):
            continue

        cooldown_map[pair_key] = ts
        coin_busy_until[coin] = ts + horizon_h * 3600

        score_val = round(safe_float(r["total"]), 1)
        tp_price = round(entry_px * (1.0 + tp_pct / 100.0 if side == "long" else 1.0 - tp_pct / 100.0), 6)
        sl_price = round(entry_px * (1.0 + sl_pct / 100.0 if side == "long" else 1.0 - sl_pct / 100.0), 6)
        why_raw = str(r["why"] or "").strip()
        regime_val = round(safe_float(r["regime"]), 1) if r["regime"] is not None else None

        eval_ret = r["ret"]
        eval_label = str(r["label"]).strip().lower() if r["label"] is not None else None
        is_closed = eval_ret is not None and bool(eval_label)

        if is_closed:
            raw_ret_pct = round(safe_float(eval_ret), 3)
            net_ret_pct = round(raw_ret_pct - fee_pct, 3)
            pnl_usd = round(position_notional * (net_ret_pct / 100.0), 2)
            exit_px = round(entry_px * (1.0 + (raw_ret_pct / 100.0) * (1.0 if side == "long" else -1.0)), 6)
            settled_ts = min(now, ts + horizon_h * 3600)
            trades_chrono.append(
                {
                    "tradeId": f"sm-{coin}-{side}-{int(ts)}",
                    "ts": ts,
                    "openedAt": iso_from_ts(ts),
                    "settledTs": settled_ts,
                    "settledAt": iso_from_ts(settled_ts),
                    "coin": coin,
                    "side": side,
                    "score": score_val,
                    "regimePct": regime_val,
                    "status": "closed",
                    "pendingEval": False,
                    "outcomeLabel": eval_label,
                    "entryPrice": round(entry_px, 6),
                    "tpPrice": tp_price,
                    "slPrice": sl_price,
                    "markOrExitPrice": exit_px,
                    "notionalUsd": position_notional,
                    "rawRetPct": raw_ret_pct,
                    "spotRetPct": raw_ret_pct,
                    "barrierState": eval_label,
                    "netRetPct": net_ret_pct,
                    "pnlUsd": pnl_usd,
                    "why": why_raw,
                }
            )
        else:
            mark_px = live_price_map.get(coin)
            pending_eval = (now - ts) >= horizon_h * 3600
            if mark_px and mark_px > 0:
                spot_ret_pct = round(((mark_px / entry_px) - 1.0) * 100.0 * (1.0 if side == "long" else -1.0), 3)
                if spot_ret_pct >= tp_pct:
                    barrier_state = "tp_touched"
                    raw_ret_pct = tp_pct
                elif spot_ret_pct <= sl_pct:
                    barrier_state = "sl_touched"
                    raw_ret_pct = sl_pct
                else:
                    barrier_state = "active"
                    raw_ret_pct = spot_ret_pct
                net_ret_pct = round(raw_ret_pct - fee_pct, 3)
                pnl_usd = round(position_notional * (net_ret_pct / 100.0), 2)
            else:
                spot_ret_pct = None
                barrier_state = "no_mark"
                raw_ret_pct = None
                net_ret_pct = None
                pnl_usd = 0.0
            trades_chrono.append(
                {
                    "tradeId": f"sm-{coin}-{side}-{int(ts)}",
                    "ts": ts,
                    "openedAt": iso_from_ts(ts),
                    "settledTs": None,
                    "settledAt": None,
                    "coin": coin,
                    "side": side,
                    "score": score_val,
                    "regimePct": regime_val,
                    "status": "open",
                    "pendingEval": pending_eval,
                    "outcomeLabel": "pending_eval" if pending_eval else "open",
                    "entryPrice": round(entry_px, 6),
                    "tpPrice": tp_price,
                    "slPrice": sl_price,
                    "markOrExitPrice": round(mark_px, 6) if mark_px else None,
                    "notionalUsd": position_notional,
                    "rawRetPct": raw_ret_pct,
                    "spotRetPct": spot_ret_pct,
                    "barrierState": barrier_state,
                    "netRetPct": net_ret_pct,
                    "pnlUsd": pnl_usd,
                    "why": why_raw,
                }
            )

    # Equity curve and summary statistics
    realized_equity = starting_equity
    realized_pnl = 0.0
    unrealized_pnl = 0.0
    gross_profit = 0.0
    gross_loss = 0.0
    win_cnt = 0
    loss_cnt = 0
    closed_rets: list[float] = []
    equity_curve: list[dict[str, Any]] = []

    if trades_chrono:
        first_ts = trades_chrono[0]["ts"]
        equity_curve.append(
            {
                "ts": first_ts,
                "time": iso_from_ts(first_ts),
                "equityUsd": starting_equity,
                "realizedEquityUsd": starting_equity,
                "tradeId": None,
                "label": "初始虚拟资金",
            }
        )

    closed_trades = [t for t in trades_chrono if t["status"] == "closed"]
    open_trades = [t for t in trades_chrono if t["status"] == "open"]

    for t in closed_trades:
        pnl = float(t["pnlUsd"])
        realized_pnl += pnl
        realized_equity = round(starting_equity + realized_pnl, 2)
        if t["netRetPct"] is not None:
            closed_rets.append(float(t["netRetPct"]))
        if pnl > 0:
            win_cnt += 1
            gross_profit += pnl
        else:
            loss_cnt += 1
            gross_loss += pnl
        equity_curve.append(
            {
                "ts": t["settledTs"] or t["ts"],
                "time": t["settledAt"] or t["openedAt"],
                "equityUsd": realized_equity,
                "realizedEquityUsd": realized_equity,
                "tradeId": t["tradeId"],
                "label": f"{t['coin']} {t['side'].upper()} ({t['pnlUsd']:+.2f})",
            }
        )

    for t in open_trades:
        unrealized_pnl += float(t["pnlUsd"])

    current_equity = round(starting_equity + realized_pnl + unrealized_pnl, 2)
    if trades_chrono:
        equity_curve.append(
            {
                "ts": now,
                "time": iso_from_ts(now),
                "equityUsd": current_equity,
                "realizedEquityUsd": round(realized_equity, 2),
                "tradeId": None,
                "label": "当前含浮盈亏净值" if open_trades else "最新净值",
            }
        )

    peak = starting_equity
    max_dd_pct = 0.0
    for pt in equity_curve:
        eq = float(pt["equityUsd"])
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = (peak - eq) / peak * 100.0
            if dd > max_dd_pct:
                max_dd_pct = dd

    # Per-coin breakdown
    by_coin_map: dict[str, dict[str, Any]] = {}
    for t in trades_chrono:
        c = t["coin"]
        st = by_coin_map.setdefault(
            c,
            {
                "coin": c,
                "totalTrades": 0,
                "closedTrades": 0,
                "openTrades": 0,
                "winCount": 0,
                "lossCount": 0,
                "realizedPnlUsd": 0.0,
                "unrealizedPnlUsd": 0.0,
                "_rets": [],
            },
        )
        st["totalTrades"] += 1
        if t["status"] == "closed":
            st["closedTrades"] += 1
            st["realizedPnlUsd"] += float(t["pnlUsd"])
            if float(t["pnlUsd"]) > 0:
                st["winCount"] += 1
            else:
                st["lossCount"] += 1
            if t["netRetPct"] is not None:
                st["_rets"].append(float(t["netRetPct"]))
        else:
            st["openTrades"] += 1
            st["unrealizedPnlUsd"] += float(t["pnlUsd"])

    by_coin: list[dict[str, Any]] = []
    for st in by_coin_map.values():
        rets = st.pop("_rets")
        c_closed = st["closedTrades"]
        st["realizedPnlUsd"] = round(st["realizedPnlUsd"], 2)
        st["unrealizedPnlUsd"] = round(st["unrealizedPnlUsd"], 2)
        st["winRatePct"] = round(st["winCount"] / c_closed * 100.0, 1) if c_closed > 0 else None
        st["avgNetRetPct"] = round(sum(rets) / len(rets), 3) if rets else None
        by_coin.append(st)
    by_coin.sort(key=lambda x: (-x["totalTrades"], -(x["realizedPnlUsd"] + x["unrealizedPnlUsd"])))

    closed_cnt = len(closed_trades)
    win_rate = round(win_cnt / closed_cnt * 100.0, 1) if closed_cnt > 0 else None
    profit_factor = (
        round(gross_profit / abs(gross_loss), 2)
        if gross_loss < 0
        else (99.9 if gross_profit > 0 else None)
    )
    avg_net_ret = round(sum(closed_rets) / len(closed_rets), 3) if closed_rets else None
    expectancy_usd = round(realized_pnl / closed_cnt, 2) if closed_cnt > 0 else None
    total_pnl = round(realized_pnl + unrealized_pnl, 2)
    total_return_pct = round((current_equity - starting_equity) / starting_equity * 100.0, 2)

    v1_payload = {
        "available": True,
        "assumptions": assumptions,
        "summary": {
            "startingEquityUsd": starting_equity,
            "realizedEquityUsd": round(realized_equity, 2),
            "currentEquityUsd": current_equity,
            "realizedPnlUsd": round(realized_pnl, 2),
            "unrealizedPnlUsd": round(unrealized_pnl, 2),
            "totalPnlUsd": total_pnl,
            "totalReturnPct": total_return_pct,
            "rawSignalCount": raw_count,
            "dedupedSignalCount": len(trades_chrono),
            "totalTrades": len(trades_chrono),
            "openTrades": len(open_trades),
            "closedTrades": closed_cnt,
            "winCount": win_cnt,
            "lossCount": loss_cnt,
            "winRatePct": win_rate,
            "profitFactor": profit_factor,
            "avgNetRetPct": avg_net_ret,
            "expectancyUsd": expectancy_usd,
            "maxDrawdownPct": round(max_dd_pct, 2),
        },
        "equityCurve": equity_curve,
        "byCoin": by_coin,
        "trades": list(reversed(trades_chrono)),
    }
    v1_payload["v2Shadow"] = project_v2_shadow_portfolio(
        sm_root / "calib.db",
        live_price_map,
        v2_calibration=v2_calibration,
        v1_shadow=v1_payload,
        now_timestamp=now,
    )
    return v1_payload


def export_predictions(sm_root: Path, live_prices: dict[str, float]) -> dict[str, Any]:
    now = now_ts()
    md_path = sm_root / "references" / "reasoning-chain.md"
    methodology_md = ""
    md_updated_at: str | None = None
    if md_path.is_file():
        try:
            methodology_md = md_path.read_text(encoding="utf-8")[:40000]
            md_updated_at = iso_from_ts(md_path.stat().st_mtime)
        except OSError:
            methodology_md = ""

    con = open_ro_db(sm_root / "predictions.db")
    canonical_steps = ["②约束/锚点", "③持仓者", "④动机", "⑤时间窗"]
    if con is None:
        return {
            "available": bool(methodology_md),
            "dbAvailable": False,
            "methodologyUpdatedAt": md_updated_at,
            "methodologyMarkdown": methodology_md,
            "summary": {
                "totalCount": 0,
                "activeCount": 0,
                "settledValidCount": 0,
                "calibrationTarget": 30,
                "hitCount": 0,
                "missCount": 0,
                "invalidatedCount": 0,
                "needsDeepReviewCount": 0,
                "hitRatePct": None,
                "avgRealizedEvPct": None,
                "failStepBreakdown": [{"step": s, "count": 0} for s in canonical_steps],
            },
            "items": [],
        }

    items: list[dict[str, Any]] = []
    step_counts: dict[str, int] = {s: 0 for s in canonical_steps}
    hit_cnt = 0
    miss_cnt = 0
    inv_cnt = 0
    active_cnt = 0
    deep_cnt = 0
    valid_realized: list[float] = []

    try:
        has_table = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='predictions'"
        ).fetchone()
        rows = (
            con.execute("SELECT * FROM predictions ORDER BY id DESC LIMIT 200").fetchall()
            if has_table
            else []
        )
        for r in rows:
            rk = set(r.keys())
            pid = int(r["id"])
            ts = normalize_ts(r["ts"])
            coin = str(r["coin"] or "").strip().upper()
            anchor = safe_float(r["anchor"], 0.0)
            exp_dir = str(r["expect_dir"] or "long").strip().lower()
            exp_px = safe_float(r["expect_px"], 0.0)
            w_start = normalize_ts(r["window_start"]) or ts or now
            w_end = normalize_ts(r["window_end"]) or (w_start + 86400.0)
            inv_px_raw = r["invalidate_px"] if "invalidate_px" in rk else None
            inv_px = safe_float(inv_px_raw, 0.0) if inv_px_raw is not None else 0.0
            hit_val = int(r["hit"]) if ("hit" in rk and r["hit"] is not None) else None
            fail_step = str(r["fail_step"]).strip() if ("fail_step" in rk and r["fail_step"]) else None
            needs_deep = bool(r["needs_deep_review"]) if ("needs_deep_review" in rk and r["needs_deep_review"]) else False

            if hit_val == 1:
                status = "hit"
                hit_cnt += 1
            elif hit_val == 0:
                status = "miss"
                miss_cnt += 1
            elif hit_val == -1:
                status = "invalidated"
                inv_cnt += 1
            else:
                active_cnt += 1
                status = "pending_due" if w_end <= now else "active"

            if needs_deep:
                deep_cnt += 1
            if hit_val in (0, 1) and r["realized_pct"] is not None:
                valid_realized.append(safe_float(r["realized_pct"]))
            if hit_val in (0, -1) and fail_step:
                step_counts[fail_step] = step_counts.get(fail_step, 0) + 1

            cur_px = live_prices.get(coin)
            hours_rem = round((w_end - now) / 3600.0, 1)
            elapsed_pct = round(
                min(100.0, max(0.0, (now - w_start) / max(1.0, w_end - w_start) * 100.0)),
                1,
            )
            dist_anchor_pct = round((cur_px - anchor) / anchor * 100.0, 2) if (cur_px and anchor > 0) else None
            dist_expect_pct = round((exp_px - cur_px) / cur_px * 100.0, 2) if (cur_px and exp_px > 0) else None
            dist_inv_pct = round(abs(cur_px - inv_px) / cur_px * 100.0, 2) if (cur_px and inv_px > 0) else None
            live_dir_pct = (
                round(((cur_px / anchor - 1.0) * 100.0) * (1.0 if exp_dir == "long" else -1.0), 2)
                if (cur_px and anchor > 0)
                else None
            )

            out_ts = normalize_ts(r["outcome_time"]) if ("outcome_time" in rk and r["outcome_time"]) else None
            items.append(
                {
                    "id": pid,
                    "ts": ts,
                    "createdAt": iso_from_ts(ts),
                    "coin": coin,
                    "anchor": round(anchor, 6),
                    "anchorSrc": str(r["anchor_src"] or ""),
                    "constraintTxt": str(r["constraint_txt"] or ""),
                    "expectDir": "short" if exp_dir == "short" else "long",
                    "expectPx": round(exp_px, 6),
                    "windowStart": w_start,
                    "windowStartAt": iso_from_ts(w_start),
                    "windowEnd": w_end,
                    "windowEndAt": iso_from_ts(w_end),
                    "windowHours": round((w_end - w_start) / 3600.0, 1),
                    "invalidatePx": round(inv_px, 6) if inv_px > 0 else None,
                    "invalidateCond": str(r["invalidate_cond"] or "") if "invalidate_cond" in rk else "",
                    "expectedReaction": str(r["expected_reaction"] or "") if "expected_reaction" in rk else "",
                    "note": str(r["note"] or "") if "note" in rk else "",
                    "status": status,
                    "hit": hit_val,
                    "currentPrice": cur_px,
                    "hoursRemaining": hours_rem,
                    "elapsedPct": elapsed_pct,
                    "distToAnchorPct": dist_anchor_pct,
                    "distToExpectPct": dist_expect_pct,
                    "distToInvalidatePct": dist_inv_pct,
                    "liveDirectionalPct": live_dir_pct,
                    "outcomePx": round(safe_float(r["outcome_px"]), 6) if r["outcome_px"] is not None else None,
                    "outcomeAt": iso_from_ts(out_ts),
                    "mfePct": round(safe_float(r["mfe_pct"]), 2) if ("mfe_pct" in rk and r["mfe_pct"] is not None) else None,
                    "maePct": round(safe_float(r["mae_pct"]), 2) if ("mae_pct" in rk and r["mae_pct"] is not None) else None,
                    "realizedPct": round(safe_float(r["realized_pct"]), 2) if r["realized_pct"] is not None else None,
                    "failStep": fail_step,
                    "failNote": str(r["fail_note"] or "") if ("fail_note" in rk and r["fail_note"]) else "",
                    "needsDeepReview": needs_deep,
                }
            )
    finally:
        con.close()

    settled_valid = hit_cnt + miss_cnt
    hit_rate = round(hit_cnt / settled_valid * 100.0, 1) if settled_valid > 0 else None
    avg_ev = round(sum(valid_realized) / len(valid_realized), 2) if valid_realized else None
    breakdown = [{"step": s, "count": step_counts.pop(s, 0)} for s in canonical_steps]
    for extra_k, extra_v in sorted(step_counts.items(), key=lambda kv: kv[1], reverse=True):
        breakdown.append({"step": extra_k, "count": extra_v})

    return {
        "available": True,
        "dbAvailable": True,
        "methodologyUpdatedAt": md_updated_at,
        "methodologyMarkdown": methodology_md,
        "summary": {
            "totalCount": len(items),
            "activeCount": active_cnt,
            "settledValidCount": settled_valid,
            "calibrationTarget": 30,
            "hitCount": hit_cnt,
            "missCount": miss_cnt,
            "invalidatedCount": inv_cnt,
            "needsDeepReviewCount": deep_cnt,
            "hitRatePct": hit_rate,
            "avgRealizedEvPct": avg_ev,
            "failStepBreakdown": breakdown,
        },
        "items": items,
    }


def run_export(
    sm_root: Path,
    tg_db: Path,
    ft_db: Path,
    ft_cfg: Path,
    eq_db: Path,
    wl_path: Path,
    out_dir: Path,
    intel_db: Path | None = None,
    es_db: Path | None = None,
    sec_db: Path | None = None,
) -> dict[str, Any]:
    started = now_ts()
    cfg = load_json_file(sm_root / "config.json", {})
    resolved_intel_db = intel_db or (eq_db.parent / "intel_hot.sqlite")
    resolved_es_db = es_db or (eq_db.parent / "event_study.sqlite")
    resolved_sec_db = sec_db or (eq_db.parent / "sec_edgar.sqlite")
    cache_path = out_dir / ".export_cache.json"
    raw_cache = load_json_file(cache_path, {})
    export_cache: dict[str, Any] = raw_cache if isinstance(raw_cache, dict) else {}

    whales_data, whale_events, whale_ts = export_whales(sm_root, cfg, cache=export_cache)
    opp_data, opp_events, market_ts = export_opportunities(sm_root)
    calibration_data = export_calibration_analytics(sm_root)
    # Keep opportunities.calibration enriched with unlocked online analytics for backward compatibility
    opp_data["calibration"] = {
        **opp_data["calibration"],
        "weights": calibration_data["weights"],
        "maturedPendingCount": calibration_data["maturedPendingCount"],
        "onlineSummary": calibration_data["onlineSummary"],
        "onlineBuckets": calibration_data["onlineBuckets"],
        "byDirection": calibration_data["byDirection"],
        "byCoin": calibration_data["byCoin"],
        "dimensionOnlineIc": calibration_data["dimensionOnlineIc"],
        "cumulativeCurve": calibration_data["cumulativeCurve"],
        "inversionAlert": calibration_data.get("inversionAlert"),
        "v2Calibration": calibration_data.get("v2Calibration"),
    }
    tape_data, tape_ts = export_tape_pool(sm_root, cache=export_cache)
    traders_data, trader_events, traders_ts = export_traders(sm_root, cfg, cache=export_cache)
    intel_data, intel_events, intel_ts = export_intel(sm_root, tg_db, cfg, resolved_intel_db)
    event_study_data, es_cat_stats, es_outcomes_by_id = export_event_study(resolved_es_db)
    sec_data, sec_events, sec_ts = export_sec_edgar(resolved_sec_db)
    portfolio_data = export_dryrun_portfolio(ft_db, ft_cfg)

    all_events = whale_events + opp_events + trader_events + intel_events + sec_events
    all_events.sort(key=lambda e: e.get("occurredTs") or 0, reverse=True)

    equities_data, timetable_data, overview_eq_summary, equities_ts = export_equities_and_timetable(
        eq_db, wl_path, all_events, es_cat_stats, es_outcomes_by_id, sec_data=sec_data
    )
    live_price_map: dict[str, float] = {}
    for c in opp_data.get("coins") or []:
        if c.get("symbol") and c.get("price"):
            live_price_map[str(c["symbol"]).upper()] = float(c["price"])
    for eq in equities_data.get("items") or []:
        if eq.get("symbol") and eq.get("price"):
            live_price_map[str(eq["symbol"]).upper()] = float(eq["price"])
    predictions_data = export_predictions(sm_root, live_price_map)
    shadow_portfolio_data = export_shadow_portfolio(
        sm_root, live_price_map, v2_calibration=calibration_data.get("v2Calibration")
    )
    health_data = export_health(
        sm_root,
        whale_ts,
        market_ts,
        tape_ts,
        traders_ts,
        intel_ts,
        equities_ts,
        eq_db,
        resolved_intel_db,
        resolved_es_db,
        sec_ts,
        resolved_sec_db,
    )

    generated_ts = now_ts()
    generated_iso = iso_from_ts(generated_ts)
    latest_data_ts = max(
        (t for t in (whale_ts, market_ts, tape_ts, traders_ts, intel_ts, equities_ts, sec_ts) if t is not None),
        default=generated_ts,
    )

    top_opps = [c for c in opp_data["coins"] if c.get("score")][:4]
    overview_data = {
        "healthSummary": {
            "overall": health_data["overall"],
            "errorCount": health_data["errorCount"],
            "warningCount": health_data["warningCount"],
            "totalDbMb": health_data["totalDbMb"],
            "quietActive": health_data["quietActive"],
        },
        "topOpportunities": top_opps,
        "whaleSummary": {
            "totalWhales": len(whales_data["whales"]),
            "activeWhales": sum(1 for w in whales_data["whales"] if w["mode"] != "silent"),
            "active7dWhales": (whales_data.get("summary") or {}).get("recentActive7dCount", 0),
            "famousWhales": ((whales_data.get("summary") or {}).get("categoryCounts") or {}).get("famous_trader", 0),
            "totalAccountValueUsd": round(sum(w["accountValueUsd"] for w in whales_data["whales"]), 2),
            "topConsensus": whales_data["consensus"][:6],
        },
        "traderSummary": traders_data.get("summary") or {
            "binanceCount": len(traders_data.get("binanceTraders") or []),
            "okxCount": len(traders_data.get("okxTraders") or []),
            "okxWithPositions": sum(1 for t in (traders_data.get("okxTraders") or []) if t.get("positionCount", 0) > 0),
        },
        "intelSummary": intel_data["summary"],
        "dryrunSummary": {
            "currentEquity": portfolio_data.get("currentEquity"),
            "realizedPnl": portfolio_data.get("realizedPnl"),
            "closedTrades": portfolio_data.get("closedTrades"),
            "openTradesCount": portfolio_data.get("openTradesCount"),
        },
        "usEquitySummary": overview_eq_summary,
        "eventStudySummary": event_study_data["summary"],
        "timeline": all_events[:40],
    }

    meta = {
        "generatedAt": generated_iso,
        "generatedTs": generated_ts,
        "asOf": iso_from_ts(latest_data_ts),
        "durationMs": round((generated_ts - started) * 1000, 1),
    }

    files = {
        "health.json": {"meta": meta, "data": health_data},
        "opportunities.json": {"meta": meta, "data": opp_data},
        "calibration.json": {"meta": meta, "data": calibration_data},
        "whales.json": {"meta": meta, "data": whales_data},
        "tape_pool.json": {"meta": meta, "data": tape_data},
        "traders.json": {"meta": meta, "data": traders_data},
        "intel.json": {"meta": meta, "data": intel_data},
        "event_study.json": {"meta": meta, "data": event_study_data},
        "dryrun_portfolio.json": {"meta": meta, "data": portfolio_data},
        "shadow_portfolio.json": {"meta": meta, "data": shadow_portfolio_data},
        "equities.json": {"meta": meta, "data": equities_data},
        "sec_edgar.json": {"meta": meta, "data": sec_data},
        "timetable.json": {"meta": meta, "data": timetable_data},
        "predictions.json": {"meta": meta, "data": predictions_data},
        "overview.json": {"meta": meta, "data": overview_data},
    }

    out_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
    for filename, content in files.items():
        atomic_write_json(out_dir / filename, content)
    try:
        atomic_write_json(cache_path, export_cache)
    except OSError:
        pass

    return {
        "status": "ok",
        "outDir": str(out_dir),
        "files": len(files),
        "durationMs": meta["durationMs"],
        "health": health_data["overall"],
        "equities": len(equities_data["items"]),
        "hkexEquities": (equities_data.get("hkexSummary") or {}).get("count", 0),
        "hkexAnnouncements": len(equities_data.get("hkexAnnouncements") or []),
        "secFilings": (sec_data.get("summary") or {}).get("totalFilings", 0),
        "secFundamentals": (sec_data.get("summary") or {}).get("totalFundamentals", 0),
        "timetableEvents": len(timetable_data["events"]),
        "calibratedEvents": timetable_data.get("calibratedEventsCount", 0),
        "eventStudyOutcomes": event_study_data["summary"]["outcomesComputed"],
        "scoreEvalCount": calibration_data["scoreEvalCount"],
        "v2OosIc": ((calibration_data.get("v2Calibration") or {}).get("metrics") or {}).get("v2", {}).get("oosIc"),
        "v1InversionActive": bool((calibration_data.get("inversionAlert") or {}).get("active")),
        "shadowTrades": shadow_portfolio_data["summary"]["totalTrades"],
        "v2ShadowTrades": ((shadow_portfolio_data.get("v2Shadow") or {}).get("summary") or {}).get("totalTrades", 0),
    }


def main() -> None:
    uid = os.getuid()
    parser = argparse.ArgumentParser(description="Export read-only Smart Money snapshots to tmpfs.")
    parser.add_argument("--smart-money-root", type=Path, default=Path("/home/sammier/hermes-work/aoying-tracker"))
    parser.add_argument("--tg-db", type=Path, default=Path("/home/sammier/hermes-work/tg-watch/messages.sqlite"))
    parser.add_argument("--freqtrade-db", type=Path, default=Path("/srv/sam-trader/freqtrade/user_data/tradesv3.dryrun.sqlite"))
    parser.add_argument("--freqtrade-config", type=Path, default=Path("/srv/sam-trader/freqtrade/user_data/config.json"))
    parser.add_argument("--equities-db", type=Path, default=Path("/srv/sam-trader/market-intel/data/equities.db"))
    parser.add_argument("--intel-db", type=Path, default=Path("/srv/sam-trader/market-intel/data/intel_hot.sqlite"))
    parser.add_argument("--event-study-db", type=Path, default=Path("/srv/sam-trader/market-intel/data/event_study.sqlite"))
    parser.add_argument("--sec-db", type=Path, default=Path("/srv/sam-trader/market-intel/data/sec_edgar.sqlite"))
    parser.add_argument("--watchlist", type=Path, default=Path("/srv/sam-trader/market-intel/watchlist.json"))
    parser.add_argument("--out-dir", type=Path, default=Path(f"/run/user/{uid}/sam-smartmoney"))
    args = parser.parse_args()
    summary = run_export(
        args.smart_money_root,
        args.tg_db,
        args.freqtrade_db,
        args.freqtrade_config,
        args.equities_db,
        args.watchlist,
        args.out_dir,
        args.intel_db,
        args.event_study_db,
        args.sec_db,
    )
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
