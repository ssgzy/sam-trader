"""Phase 5A Smart Money V2 Walk-Forward Calibration & Shadow Portfolio Projection.

Pure-Python (stdlib only), strictly read-only (`PRAGMA query_only = ON`) over `calib.db`.
Never modifies live `score.py` weights or writes to any database.

Design invariants:
1. Strict chronological 70% train / 30% out-of-sample split over `score_log JOIN score_eval`
   ordered by `(ts ASC, coin ASC, dir ASC)` — ZERO lookahead leakage during weight fitting.
2. Additional 24h embargoed OOS diagnostic (`purgedOos`) excluding rows within 24h of the
   train/OOS timestamp boundary whose evaluation horizon overlaps with late training rows.
3. Empirical V2 weights fit solely on training Spearman IC:
   - Negative-IC and sub-threshold noise dimensions are zeroed.
   - Positive-IC dimensions are weighted proportionally with diversification cap and exact sum = 100.
4. Dual-track V2 shadow portfolio uses identical execution rules to V1 shadow portfolio
   (12h per-(coin, dir) cooldown, max 1 open per coin over 24h window, $10,000 base,
   $1,000 notional, 0.12% round-trip fee, [+2.4% / -1.2%] triple-barrier clamp on open trades),
   plus an independent strictly OOS-only summary for honest apples-to-apples comparison.
"""
from __future__ import annotations

import collections
import json
import math
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


DIMENSIONS: tuple[str, ...] = (
    "市场趋势",
    "聪明钱共识",
    "衍生品",
    "关键位置",
    "量能资金流",
    "消息面",
)

V1_WEIGHTS: dict[str, int] = {
    "市场趋势": 26,
    "聪明钱共识": 20,
    "衍生品": 24,
    "关键位置": 8,
    "量能资金流": 12,
    "消息面": 10,
}

BUCKET_SPECS: tuple[tuple[str, str, int, int], ...] = (
    ("lt60", "<60 不建议", 0, 60),
    ("60_69", "60-69 观察", 60, 70),
    ("70_84", "70-84 等触发", 70, 85),
    ("gte85", "≥85 重点研究", 85, 101),
)

DEFAULT_TRAIN_RATIO = 0.70
DEFAULT_CALIBRATION_FEE_PCT = 0.09
DEFAULT_EMBARGO_HOURS = 24
DEFAULT_MIN_IC_THRESHOLD = 0.015
DEFAULT_MAX_DIM_WEIGHT = 55
DEFAULT_MIN_SAMPLES = 30

SHADOW_STARTING_EQUITY_USD = 10000.0
SHADOW_POSITION_NOTIONAL_USD = 1000.0
SHADOW_FEE_PCT = 0.12
SHADOW_SCORE_THRESHOLD = 70.0
SHADOW_COOLDOWN_HOURS = 12
SHADOW_HORIZON_HOURS = 24
SHADOW_TP_PCT = 2.4
SHADOW_SL_PCT = -1.2


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def _normalize_ts(value: Any) -> float | None:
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
    try:
        return _normalize_ts(float(text))
    except ValueError:
        return None


def _iso_from_ts(ts: float | None) -> str | None:
    if ts is None or not math.isfinite(ts):
        return None
    return datetime.fromtimestamp(ts, tz=UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def open_ro_calib(db_path: Path) -> sqlite3.Connection | None:
    """Open `calib.db` strictly read-only with `PRAGMA query_only = ON`."""
    if not db_path.is_file():
        return None
    con = sqlite3.connect(str(db_path), timeout=5.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    con.execute("PRAGMA busy_timeout = 5000")
    return con


def spearman_corr(xs: list[float], ys: list[float]) -> float | None:
    """Pure-Python Spearman rank correlation with exact average-rank tie handling."""
    n = len(xs)
    if n < 3 or len(ys) != n or len(set(xs)) < 2 or len(set(ys)) < 2:
        return None

    def _rank(arr: list[float]) -> list[float]:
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

    rx = _rank(xs)
    ry = _rank(ys)
    mx = sum(rx) / n
    my = sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den_x = sum((a - mx) ** 2 for a in rx)
    den_y = sum((b - my) ** 2 for b in ry)
    den = math.sqrt(den_x * den_y)
    if den <= 0:
        return None
    return round(max(-1.0, min(1.0, num / den)), 4)


def _parse_parts(raw_parts: Any) -> dict[str, float]:
    if not raw_parts:
        return {}
    if isinstance(raw_parts, dict):
        return {str(k): _safe_float(v) for k, v in raw_parts.items()}
    try:
        parsed = json.loads(str(raw_parts))
    except ValueError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(k): _safe_float(v) for k, v in parsed.items()}


def fit_v2_weights(
    train_rows: list[dict[str, Any]],
    *,
    min_ic_threshold: float = DEFAULT_MIN_IC_THRESHOLD,
    max_dim_weight: int = DEFAULT_MAX_DIM_WEIGHT,
) -> tuple[dict[str, int], dict[str, float | None], bool]:
    """Fit bounded integer V2 weights (sum = 100) STRICTLY on training rows.

    Returns `(v2_weights, train_ics, fallback_to_v1)`.
    """
    ys = [float(r["ret"]) for r in train_rows]
    train_ics: dict[str, float | None] = {}
    for dim in DIMENSIONS:
        xs = [_safe_float(r["parts"].get(dim), 0.0) for r in train_rows]
        train_ics[dim] = spearman_corr(xs, ys)

    active = {dim: float(ic) for dim, ic in train_ics.items() if ic is not None and ic >= min_ic_threshold}
    if not active:
        active = {dim: float(ic) for dim, ic in train_ics.items() if ic is not None and ic > 0.0}
    if not active:
        return dict(V1_WEIGHTS), train_ics, True

    # Ensure cap is feasible so weights always sum to 100 without assigning weight to non-positive dims.
    effective_cap = float(max(max_dim_weight, math.ceil(100.0 / len(active))))
    alloc: dict[str, float] = {dim: 0.0 for dim in DIMENSIONS}
    pool = dict(active)
    remaining = 100.0

    while pool and remaining > 1e-9:
        total_ic = sum(pool.values())
        if total_ic <= 0:
            break
        capped = [dim for dim, val in pool.items() if alloc[dim] + remaining * (val / total_ic) > effective_cap + 1e-12]
        if not capped:
            for dim, val in pool.items():
                alloc[dim] += remaining * (val / total_ic)
            remaining = 0.0
        else:
            for dim in capped:
                remaining -= max(0.0, effective_cap - alloc[dim])
                alloc[dim] = effective_cap
                del pool[dim]

    floored = {dim: int(math.floor(alloc[dim])) for dim in DIMENSIONS}
    deficit = 100 - sum(floored.values())
    if deficit > 0:
        cap_int = int(math.floor(effective_cap))
        eligible = [dim for dim in DIMENSIONS if dim in active and floored[dim] < cap_int]
        if not eligible:
            eligible = list(active.keys())
        eligible.sort(
            key=lambda dim: (alloc[dim] - floored[dim], train_ics[dim] or 0.0, -DIMENSIONS.index(dim)),
            reverse=True,
        )
        idx = 0
        while deficit > 0 and eligible:
            dim = eligible[idx % len(eligible)]
            if floored[dim] < cap_int or len(eligible) == 1:
                floored[dim] += 1
                deficit -= 1
            idx += 1
            if idx > 1000:
                break

    return floored, train_ics, False


def score_v2_from_parts(parts: dict[str, float], v2_weights: dict[str, int]) -> float:
    """Linearly rescore a row using normalized V1 dimension shares and fitted V2 weights."""
    total = 0.0
    for dim in DIMENSIONS:
        v1_max = float(V1_WEIGHTS[dim])
        raw_val = max(0.0, min(v1_max, _safe_float(parts.get(dim), 0.0)))
        total += (raw_val / v1_max) * float(v2_weights.get(dim, 0))
    return round(max(0.0, min(100.0, total)), 1)


def _summarize_returns(rows: list[dict[str, Any]], fee_pct: float) -> dict[str, Any]:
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
    rets = [float(r["ret"]) for r in rows]
    wins = sum(1 for r in rets if r > 0)
    win_lbl = sum(1 for r in rows if r.get("label") == "win")
    loss_lbl = sum(1 for r in rows if r.get("label") == "loss")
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
        "netEvPct": round(avg_r - fee_pct, 3),
        "medianRetPct": round(med, 3),
    }


def _build_buckets(rows: list[dict[str, Any]], score_key: str, fee_pct: float) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for bkey, blabel, lo, hi in BUCKET_SPECS:
        seg = [r for r in rows if lo <= float(r[score_key]) < hi]
        out.append(
            {
                "key": bkey,
                "label": blabel,
                "minScore": lo,
                "maxScore": hi - 1,
                **_summarize_returns(seg, fee_pct),
            }
        )
    return out


def _empty_v2_calibration(reason: str, total_evaluated: int = 0) -> dict[str, Any]:
    return {
        "available": False,
        "reason": reason,
        "version": "v2.walkforward.1",
        "shadowOnly": True,
        "liveScorePyModified": False,
        "roundTripFeePct": DEFAULT_CALIBRATION_FEE_PCT,
        "split": {
            "method": "chronological_70_30_walk_forward",
            "trainRatio": DEFAULT_TRAIN_RATIO,
            "totalEvaluated": total_evaluated,
            "trainCount": 0,
            "oosCount": 0,
            "embargoHours": DEFAULT_EMBARGO_HOURS,
            "purgedOosCount": 0,
            "cutoffTs": None,
            "cutoffAt": None,
            "trainStartAt": None,
            "trainEndAt": None,
            "oosStartAt": None,
            "oosEndAt": None,
            "zeroLookahead": True,
        },
        "weightFitting": {
            "minIcThreshold": DEFAULT_MIN_IC_THRESHOLD,
            "maxDimensionWeight": DEFAULT_MAX_DIM_WEIGHT,
            "sumWeights": 100,
            "fallbackToV1": True,
            "v1Weights": dict(V1_WEIGHTS),
            "v2Weights": dict(V1_WEIGHTS),
            "dimensions": [],
        },
        "metrics": {
            "v1": {
                "trainIc": None,
                "oosIc": None,
                "purgedOosIc": None,
                "fullIc": None,
                "trainBuckets": [],
                "oosBuckets": [],
                "purgedOosBuckets": [],
                "fullBuckets": [],
            },
            "v2": {
                "trainIc": None,
                "oosIc": None,
                "purgedOosIc": None,
                "fullIc": None,
                "trainBuckets": [],
                "oosBuckets": [],
                "purgedOosBuckets": [],
                "fullBuckets": [],
            },
            "deltas": {
                "trainIcDelta": None,
                "oosIcDelta": None,
                "purgedOosIcDelta": None,
                "fullIcDelta": None,
                "oosGte70NetEvDeltaPct": None,
                "fullGte70NetEvDeltaPct": None,
            },
        },
        "inversionAlert": {
            "active": False,
            "severity": "none",
            "v1Gte70Count": 0,
            "v1Gte70WinRatePct": None,
            "v1Gte70NetEvPct": None,
            "v1Lt60Count": 0,
            "v1Lt60WinRatePct": None,
            "v1Lt60NetEvPct": None,
            "v1SpreadPct": None,
            "v2Gte70Count": 0,
            "v2Gte70WinRatePct": None,
            "v2Gte70NetEvPct": None,
            "v2Lt60Count": 0,
            "v2Lt60WinRatePct": None,
            "v2Lt60NetEvPct": None,
            "v2SpreadPct": None,
            "v2InversionResolved": False,
            "oosV2Gte70NetEvPct": None,
            "oosV2Lt60NetEvPct": None,
            "oosV2SpreadPct": None,
            "negativeIcDimensions": [],
            "message": "已评估样本不足，暂未触发 V2 校准与倒挂告警。",
        },
        "rrGateDiagnostic": None,
        "methodologyNote": "严格按时间戳前 70% 训练、后 30% 样本外 Walk-Forward 拟合 V2 权重，绝不修改线上 score.py。",
    }


def compute_v2_calibration(
    calib_db_path: Path,
    *,
    train_ratio: float = DEFAULT_TRAIN_RATIO,
    fee_pct: float = DEFAULT_CALIBRATION_FEE_PCT,
    embargo_hours: int = DEFAULT_EMBARGO_HOURS,
    min_ic_threshold: float = DEFAULT_MIN_IC_THRESHOLD,
    max_dim_weight: int = DEFAULT_MAX_DIM_WEIGHT,
    min_samples: int = DEFAULT_MIN_SAMPLES,
) -> dict[str, Any]:
    """Run chronological 70/30 Walk-Forward V2 calibration over `score_log JOIN score_eval`."""
    con = open_ro_calib(calib_db_path)
    if con is None:
        return _empty_v2_calibration("calib_db_unavailable")

    try:
        tables = {
            str(r["name"])
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "score_log" not in tables or "score_eval" not in tables:
            return _empty_v2_calibration("missing_required_tables")

        raw_rows = con.execute(
            """
            SELECT l.ts, l.coin, l.dir, l.total, l.parts, l.price, l.regime, l.why,
                   e.ret, e.label
            FROM score_log l
            INNER JOIN score_eval e
              ON l.ts = e.ts AND l.coin = e.coin AND l.dir = e.dir
            ORDER BY l.ts ASC, l.coin ASC, l.dir ASC
            """
        ).fetchall()
    finally:
        con.close()

    rows: list[dict[str, Any]] = []
    for r in raw_rows:
        ts = _normalize_ts(r["ts"])
        parts = _parse_parts(r["parts"])
        if ts is None or not parts:
            continue
        rows.append(
            {
                "ts": ts,
                "coin": str(r["coin"] or "").strip().upper(),
                "dir": str(r["dir"] or "").strip().lower(),
                "v1Score": round(_safe_float(r["total"]), 1),
                "parts": parts,
                "price": _safe_float(r["price"]),
                "regime": _safe_float(r["regime"]) if r["regime"] is not None else None,
                "why": str(r["why"] or ""),
                "ret": _safe_float(r["ret"]),
                "label": str(r["label"] or "open").strip().lower(),
            }
        )

    n = len(rows)
    if n < min_samples:
        return _empty_v2_calibration("insufficient_samples", total_evaluated=n)

    # Strict chronological split: all training rows have ts <= cutoff_ts, OOS rows have ts > cutoff_ts.
    clamped_ratio = min(0.90, max(0.50, float(train_ratio)))
    split_idx = max(1, min(n - 1, int(n * clamped_ratio)))
    cutoff_ts = float(rows[split_idx - 1]["ts"])
    train_rows = [r for r in rows if r["ts"] <= cutoff_ts]
    oos_rows = [r for r in rows if r["ts"] > cutoff_ts]
    same_ts_fallback = False
    if not oos_rows or not train_rows:
        train_rows = rows[:split_idx]
        oos_rows = rows[split_idx:]
        cutoff_ts = float(train_rows[-1]["ts"])
        same_ts_fallback = True

    embargo_sec = max(0, int(embargo_hours)) * 3600
    purged_oos_rows = [r for r in oos_rows if r["ts"] >= cutoff_ts + embargo_sec]

    # Fit V2 weights STRICTLY on train_rows (ZERO lookahead leakage).
    v2_weights, train_ics, fallback_to_v1 = fit_v2_weights(
        train_rows,
        min_ic_threshold=min_ic_threshold,
        max_dim_weight=max_dim_weight,
    )

    # Rescore every row using the frozen training-fitted weights.
    for r in rows:
        r["v2Score"] = score_v2_from_parts(r["parts"], v2_weights)

    # Per-dimension diagnostics across train / OOS / purged OOS / full.
    dim_rows: list[dict[str, Any]] = []
    negative_ic_dims: list[dict[str, Any]] = []
    for dim in DIMENSIONS:
        v1_w = int(V1_WEIGHTS[dim])
        v2_w = int(v2_weights[dim])
        t_ic = train_ics[dim]
        o_ic = spearman_corr([_safe_float(r["parts"].get(dim), 0.0) for r in oos_rows], [r["ret"] for r in oos_rows])
        po_ic = (
            spearman_corr(
                [_safe_float(r["parts"].get(dim), 0.0) for r in purged_oos_rows],
                [r["ret"] for r in purged_oos_rows],
            )
            if purged_oos_rows
            else None
        )
        f_ic = spearman_corr([_safe_float(r["parts"].get(dim), 0.0) for r in rows], [r["ret"] for r in rows])

        if fallback_to_v1:
            action = "keep_fallback"
            reason = "训练集无显著正 IC 维度，暂回退 V1 权重"
        elif v2_w == 0 and (t_ic is not None and t_ic <= 0):
            action = "zero_negative_ic"
            reason = f"训练集负相关 (IC {t_ic:+.4f})，V2 清零去噪"
        elif v2_w == 0:
            action = "zero_below_threshold"
            reason = (
                f"训练集 IC ({t_ic:+.4f}) 低于显著阈值 {min_ic_threshold:.3f}，V2 清零"
                if t_ic is not None
                else "训练集方差不足，V2 清零"
            )
        elif v2_w > v1_w:
            action = "upweight"
            reason = f"训练集正相关有效 (IC {t_ic:+.4f})，按正 IC 比例加权（上限 {max_dim_weight}）"
        elif v2_w < v1_w:
            action = "downweight"
            reason = f"训练集正相关偏弱 (IC {t_ic:+.4f})，V2 下调权重"
        else:
            action = "keep"
            reason = f"训练集正相关 (IC {t_ic:+.4f})，权重保持不变"

        item = {
            "dimension": dim,
            "v1Weight": v1_w,
            "v2Weight": v2_w,
            "weightDelta": v2_w - v1_w,
            "trainIc": t_ic,
            "oosIc": o_ic,
            "purgedOosIc": po_ic,
            "fullIc": f_ic,
            "action": action,
            "reason": reason,
        }
        dim_rows.append(item)
        if (f_ic is not None and f_ic <= -0.02) or (t_ic is not None and t_ic <= -0.02):
            negative_ic_dims.append(
                {
                    "dimension": dim,
                    "trainIc": t_ic,
                    "oosIc": o_ic,
                    "fullIc": f_ic,
                    "v1Weight": v1_w,
                    "v2Weight": v2_w,
                }
            )

    def _split_metrics(score_key: str) -> dict[str, Any]:
        return {
            "trainIc": spearman_corr([r[score_key] for r in train_rows], [r["ret"] for r in train_rows]),
            "oosIc": spearman_corr([r[score_key] for r in oos_rows], [r["ret"] for r in oos_rows]),
            "purgedOosIc": (
                spearman_corr([r[score_key] for r in purged_oos_rows], [r["ret"] for r in purged_oos_rows])
                if purged_oos_rows
                else None
            ),
            "fullIc": spearman_corr([r[score_key] for r in rows], [r["ret"] for r in rows]),
            "trainBuckets": _build_buckets(train_rows, score_key, fee_pct),
            "oosBuckets": _build_buckets(oos_rows, score_key, fee_pct),
            "purgedOosBuckets": _build_buckets(purged_oos_rows, score_key, fee_pct),
            "fullBuckets": _build_buckets(rows, score_key, fee_pct),
        }

    v1_m = _split_metrics("v1Score")
    v2_m = _split_metrics("v2Score")

    def _sub(a: float | None, b: float | None, digits: int = 4) -> float | None:
        if a is None or b is None:
            return None
        return round(a - b, digits)

    # Inversion alert: V1 >=70 net EV < V1 <60 net EV
    v1_gte70_stat = _summarize_returns([r for r in rows if r["v1Score"] >= 70.0], fee_pct)
    v1_lt60_stat = _summarize_returns([r for r in rows if r["v1Score"] < 60.0], fee_pct)
    v2_gte70_stat = _summarize_returns([r for r in rows if r["v2Score"] >= 70.0], fee_pct)
    v2_lt60_stat = _summarize_returns([r for r in rows if r["v2Score"] < 60.0], fee_pct)

    oos_v1_gte70_stat = _summarize_returns([r for r in oos_rows if r["v1Score"] >= 70.0], fee_pct)
    oos_v2_gte70_stat = _summarize_returns([r for r in oos_rows if r["v2Score"] >= 70.0], fee_pct)
    oos_v2_lt60_stat = _summarize_returns([r for r in oos_rows if r["v2Score"] < 60.0], fee_pct)

    v1_spread = _sub(v1_gte70_stat["netEvPct"], v1_lt60_stat["netEvPct"], 3)
    v2_spread = _sub(v2_gte70_stat["netEvPct"], v2_lt60_stat["netEvPct"], 3)
    oos_v2_spread = _sub(oos_v2_gte70_stat["netEvPct"], oos_v2_lt60_stat["netEvPct"], 3)

    inversion_active = (
        v1_gte70_stat["netEvPct"] is not None
        and v1_lt60_stat["netEvPct"] is not None
        and v1_gte70_stat["netEvPct"] < v1_lt60_stat["netEvPct"]
    )
    if inversion_active and v1_spread is not None and v1_spread <= -0.20:
        inv_severity = "critical"
    elif inversion_active:
        inv_severity = "warning"
    else:
        inv_severity = "none"

    v2_resolved = bool(
        v2_spread is not None
        and v2_spread > 0.0
        and (oos_v2_spread is None or oos_v2_spread > 0.0)
    )

    neg_names = "、".join(d["dimension"] for d in negative_ic_dims) or "负向因子"
    if inversion_active:
        inv_msg = (
            f"V1 评分倒挂告警：≥70 档净期望 {v1_gte70_stat['netEvPct']:+.3f}%（胜率 {v1_gte70_stat['winRatePct']}%，n={v1_gte70_stat['count']}）"
            f"低于 <60 档 {v1_lt60_stat['netEvPct']:+.3f}%（胜率 {v1_lt60_stat['winRatePct']}%，n={v1_lt60_stat['count']}），"
            f"主因「{neg_names}」负相关拖累；"
        )
        if oos_v2_spread is not None:
            inv_msg += f"V2 影子校准在样本外将 ≥70 vs <60 净期望差修复至 {oos_v2_spread:+.3f}%。"
        elif v2_spread is not None:
            inv_msg += f"V2 影子校准将 ≥70 vs <60 净期望差修复至 {v2_spread:+.3f}%。"
    else:
        inv_msg = "V1 高分段（≥70）未低于低分段（<60），当前未触发评分倒挂告警。"

    inversion_alert = {
        "active": inversion_active,
        "severity": inv_severity,
        "v1Gte70Count": v1_gte70_stat["count"],
        "v1Gte70WinRatePct": v1_gte70_stat["winRatePct"],
        "v1Gte70NetEvPct": v1_gte70_stat["netEvPct"],
        "v1Lt60Count": v1_lt60_stat["count"],
        "v1Lt60WinRatePct": v1_lt60_stat["winRatePct"],
        "v1Lt60NetEvPct": v1_lt60_stat["netEvPct"],
        "v1SpreadPct": v1_spread,
        "v2Gte70Count": v2_gte70_stat["count"],
        "v2Gte70WinRatePct": v2_gte70_stat["winRatePct"],
        "v2Gte70NetEvPct": v2_gte70_stat["netEvPct"],
        "v2Lt60Count": v2_lt60_stat["count"],
        "v2Lt60WinRatePct": v2_lt60_stat["winRatePct"],
        "v2Lt60NetEvPct": v2_lt60_stat["netEvPct"],
        "v2SpreadPct": v2_spread,
        "v2InversionResolved": v2_resolved,
        "oosV2Gte70NetEvPct": oos_v2_gte70_stat["netEvPct"],
        "oosV2Lt60NetEvPct": oos_v2_lt60_stat["netEvPct"],
        "oosV2SpreadPct": oos_v2_spread,
        "negativeIcDimensions": negative_ic_dims,
        "message": inv_msg,
    }

    # Diagnostic on V1 RR-gate (<1.2 capped to 55)
    rr_capped = [r for r in rows if "盈亏比仅" in r["why"]]
    rr_uncapped = [r for r in rows if "盈亏比仅" not in r["why"]]
    rr_cap_stat = _summarize_returns(rr_capped, fee_pct)
    rr_uncap_stat = _summarize_returns(rr_uncapped, fee_pct)
    rr_diagnostic = {
        "cappedCount": rr_cap_stat["count"],
        "cappedWinRatePct": rr_cap_stat["winRatePct"],
        "cappedAvgRetPct": rr_cap_stat["avgRetPct"],
        "cappedNetEvPct": rr_cap_stat["netEvPct"],
        "uncappedCount": rr_uncap_stat["count"],
        "uncappedWinRatePct": rr_uncap_stat["winRatePct"],
        "uncappedAvgRetPct": rr_uncap_stat["avgRetPct"],
        "uncappedNetEvPct": rr_uncap_stat["netEvPct"],
        "note": "V1 的 RR<1.2 截断会将靠近 24h 极值的顺势突破压入 <60 档；V2 影子重算保留原始线性分项以消除此扭曲。",
    }

    return {
        "available": True,
        "version": "v2.walkforward.1",
        "shadowOnly": True,
        "liveScorePyModified": False,
        "roundTripFeePct": fee_pct,
        "split": {
            "method": "chronological_70_30_walk_forward",
            "trainRatio": clamped_ratio,
            "totalEvaluated": n,
            "trainCount": len(train_rows),
            "oosCount": len(oos_rows),
            "embargoHours": embargo_hours,
            "purgedOosCount": len(purged_oos_rows),
            "cutoffTs": int(cutoff_ts),
            "cutoffAt": _iso_from_ts(cutoff_ts),
            "trainStartAt": _iso_from_ts(train_rows[0]["ts"]),
            "trainEndAt": _iso_from_ts(train_rows[-1]["ts"]),
            "oosStartAt": _iso_from_ts(oos_rows[0]["ts"]),
            "oosEndAt": _iso_from_ts(oos_rows[-1]["ts"]),
            "sameTimestampSplitFallback": same_ts_fallback,
            "zeroLookahead": True,
        },
        "weightFitting": {
            "minIcThreshold": min_ic_threshold,
            "maxDimensionWeight": max_dim_weight,
            "sumWeights": sum(v2_weights.values()),
            "fallbackToV1": fallback_to_v1,
            "v1Weights": dict(V1_WEIGHTS),
            "v2Weights": dict(v2_weights),
            "dimensions": dim_rows,
        },
        "metrics": {
            "v1": v1_m,
            "v2": v2_m,
            "deltas": {
                "trainIcDelta": _sub(v2_m["trainIc"], v1_m["trainIc"], 4),
                "oosIcDelta": _sub(v2_m["oosIc"], v1_m["oosIc"], 4),
                "purgedOosIcDelta": _sub(v2_m["purgedOosIc"], v1_m["purgedOosIc"], 4),
                "fullIcDelta": _sub(v2_m["fullIc"], v1_m["fullIc"], 4),
                "oosGte70NetEvDeltaPct": _sub(oos_v2_gte70_stat["netEvPct"], oos_v1_gte70_stat["netEvPct"], 3),
                "fullGte70NetEvDeltaPct": _sub(v2_gte70_stat["netEvPct"], v1_gte70_stat["netEvPct"], 3),
            },
        },
        "inversionAlert": inversion_alert,
        "rrGateDiagnostic": rr_diagnostic,
        "methodologyNote": (
            "严格按时间顺序前 70% 训练、后 30% 样本外 Walk-Forward 拟合 V2 权重"
            "（并附 24h 三屏障结算期隔离校验），零前视泄漏；线上 score.py Discord 推送权重保持不变，V2 仅用于双轨影子对比。"
        ),
    }


def _simulate_shadow_rows(
    candidates: list[dict[str, Any]],
    live_price_map: dict[str, float],
    *,
    now: float,
    trade_id_prefix: str,
    cutoff_ts: float | None = None,
) -> dict[str, Any]:
    """Run deterministic deduplicated shadow portfolio simulation over pre-filtered `>=70` candidates."""
    starting_equity = SHADOW_STARTING_EQUITY_USD
    position_notional = SHADOW_POSITION_NOTIONAL_USD
    fee_pct = SHADOW_FEE_PCT
    cooldown_h = SHADOW_COOLDOWN_HOURS
    horizon_h = SHADOW_HORIZON_HOURS
    tp_pct = SHADOW_TP_PCT
    sl_pct = SHADOW_SL_PCT

    ordered = sorted(
        candidates,
        key=lambda item: (float(item["ts"]), -float(item["score"]), str(item["coin"]), str(item["side"])),
    )

    cooldown_map: dict[tuple[str, str], float] = {}
    coin_busy_until: dict[str, float] = {}
    trades_chrono: list[dict[str, Any]] = []

    for c in ordered:
        ts = float(c["ts"])
        coin = str(c["coin"])
        side = str(c["side"])
        entry_px = float(c["entryPrice"])
        if entry_px <= 0 or side not in ("long", "short"):
            continue

        pair_key = (coin, side)
        if ts - cooldown_map.get(pair_key, -1e18) < cooldown_h * 3600:
            continue
        if ts < coin_busy_until.get(coin, -1e18):
            continue

        cooldown_map[pair_key] = ts
        coin_busy_until[coin] = ts + horizon_h * 3600

        score_val = round(float(c["score"]), 1)
        v1_score_val = round(float(c["v1Score"]), 1) if c.get("v1Score") is not None else score_val
        tp_price = round(entry_px * (1.0 + tp_pct / 100.0 if side == "long" else 1.0 - tp_pct / 100.0), 6)
        sl_price = round(entry_px * (1.0 + sl_pct / 100.0 if side == "long" else 1.0 - sl_pct / 100.0), 6)
        split_label = (
            "out_of_sample"
            if (cutoff_ts is not None and ts > cutoff_ts)
            else ("in_sample" if cutoff_ts is not None else "all")
        )

        eval_ret = c.get("evalRet")
        eval_label = c.get("evalLabel")
        is_closed = eval_ret is not None and bool(eval_label)

        if is_closed:
            raw_ret_pct = round(float(eval_ret), 3)
            net_ret_pct = round(raw_ret_pct - fee_pct, 3)
            pnl_usd = round(position_notional * (net_ret_pct / 100.0), 2)
            exit_px = round(entry_px * (1.0 + (raw_ret_pct / 100.0) * (1.0 if side == "long" else -1.0)), 6)
            settled_ts = min(now, ts + horizon_h * 3600)
            trades_chrono.append(
                {
                    "tradeId": f"{trade_id_prefix}-{coin}-{side}-{int(ts)}",
                    "ts": ts,
                    "openedAt": _iso_from_ts(ts),
                    "settledTs": settled_ts,
                    "settledAt": _iso_from_ts(settled_ts),
                    "coin": coin,
                    "side": side,
                    "score": score_val,
                    "v1Score": v1_score_val,
                    "split": split_label,
                    "regimePct": c.get("regimePct"),
                    "status": "closed",
                    "pendingEval": False,
                    "outcomeLabel": str(eval_label),
                    "entryPrice": round(entry_px, 6),
                    "tpPrice": tp_price,
                    "slPrice": sl_price,
                    "markOrExitPrice": exit_px,
                    "notionalUsd": position_notional,
                    "rawRetPct": raw_ret_pct,
                    "spotRetPct": raw_ret_pct,
                    "barrierState": str(eval_label),
                    "netRetPct": net_ret_pct,
                    "pnlUsd": pnl_usd,
                    "why": str(c.get("why") or ""),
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
                    "tradeId": f"{trade_id_prefix}-{coin}-{side}-{int(ts)}",
                    "ts": ts,
                    "openedAt": _iso_from_ts(ts),
                    "settledTs": None,
                    "settledAt": None,
                    "coin": coin,
                    "side": side,
                    "score": score_val,
                    "v1Score": v1_score_val,
                    "split": split_label,
                    "regimePct": c.get("regimePct"),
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
                    "why": str(c.get("why") or ""),
                }
            )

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
        first_ts = float(trades_chrono[0]["ts"])
        equity_curve.append(
            {
                "ts": first_ts,
                "time": _iso_from_ts(first_ts),
                "equityUsd": starting_equity,
                "realizedEquityUsd": starting_equity,
                "tradeId": None,
                "split": trades_chrono[0]["split"],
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
                "split": t["split"],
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
                "time": _iso_from_ts(now),
                "equityUsd": current_equity,
                "realizedEquityUsd": round(realized_equity, 2),
                "tradeId": None,
                "split": "out_of_sample" if (cutoff_ts is not None and now > cutoff_ts) else "all",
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

    return {
        "summary": {
            "startingEquityUsd": starting_equity,
            "realizedEquityUsd": round(realized_equity, 2),
            "currentEquityUsd": current_equity,
            "realizedPnlUsd": round(realized_pnl, 2),
            "unrealizedPnlUsd": round(unrealized_pnl, 2),
            "totalPnlUsd": total_pnl,
            "totalReturnPct": total_return_pct,
            "rawSignalCount": len(ordered),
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


def _empty_v2_shadow(reason: str) -> dict[str, Any]:
    return {
        "available": False,
        "reason": reason,
        "shadowOnly": True,
        "weights": dict(V1_WEIGHTS),
        "splitCutoffTs": None,
        "splitCutoffAt": None,
        "assumptions": {
            "scoreThreshold": SHADOW_SCORE_THRESHOLD,
            "cooldownHours": SHADOW_COOLDOWN_HOURS,
            "maxConcurrentPerCoin": 1,
            "startingEquityUsd": SHADOW_STARTING_EQUITY_USD,
            "positionNotionalUsd": SHADOW_POSITION_NOTIONAL_USD,
            "roundTripFeePct": SHADOW_FEE_PCT,
            "tpPct": SHADOW_TP_PCT,
            "slPct": SHADOW_SL_PCT,
            "horizonHours": SHADOW_HORIZON_HOURS,
            "note": "V2 双轨影子组合暂不可用。",
        },
        "summary": None,
        "oosSummary": None,
        "equityCurve": [],
        "oosEquityCurve": [],
        "byCoin": [],
        "trades": [],
        "comparison": None,
    }


def project_v2_shadow_portfolio(
    calib_db_path: Path,
    live_price_map: dict[str, float],
    *,
    v2_calibration: dict[str, Any] | None = None,
    v1_shadow: dict[str, Any] | None = None,
    now_timestamp: float | None = None,
) -> dict[str, Any]:
    """Project deduplicated V2 shadow portfolio alongside V1 for direct curve & KPI overlay."""
    cal = v2_calibration if v2_calibration is not None else compute_v2_calibration(calib_db_path)
    if not cal.get("available"):
        return _empty_v2_shadow(str(cal.get("reason") or "v2_calibration_unavailable"))

    v2_weights = dict(cal["weightFitting"]["v2Weights"])
    cutoff_ts_raw = cal["split"].get("cutoffTs")
    cutoff_ts = float(cutoff_ts_raw) if cutoff_ts_raw is not None else None
    now = float(now_timestamp) if now_timestamp is not None else time.time()

    con = open_ro_calib(calib_db_path)
    if con is None:
        return _empty_v2_shadow("calib_db_unavailable")

    try:
        tables = {
            str(r["name"])
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "score_log" not in tables:
            return _empty_v2_shadow("missing_score_log")
        if "score_eval" in tables:
            rows = con.execute(
                """
                SELECT l.ts, l.coin, l.dir, l.total, l.parts, l.price, l.regime, l.why,
                       e.ret, e.label
                FROM score_log l
                LEFT JOIN score_eval e
                  ON e.ts = l.ts AND e.coin = l.coin AND e.dir = l.dir
                ORDER BY l.ts ASC, l.total DESC, l.coin ASC, l.dir ASC
                """
            ).fetchall()
        else:
            rows = con.execute(
                """
                SELECT ts, coin, dir, total, parts, price, regime, why,
                       NULL AS ret, NULL AS label
                FROM score_log
                ORDER BY ts ASC, total DESC, coin ASC, dir ASC
                """
            ).fetchall()
    finally:
        con.close()

    v2_candidates: list[dict[str, Any]] = []
    v1_oos_candidates: list[dict[str, Any]] = []
    v2_oos_candidates: list[dict[str, Any]] = []

    for r in rows:
        ts = _normalize_ts(r["ts"])
        coin = str(r["coin"] or "").strip().upper()
        side = str(r["dir"] or "").strip().lower()
        entry_px = _safe_float(r["price"], 0.0)
        if not ts or not coin or side not in ("long", "short") or entry_px <= 0:
            continue
        parts = _parse_parts(r["parts"])
        if not parts:
            continue
        v1_sc = round(_safe_float(r["total"]), 1)
        v2_sc = score_v2_from_parts(parts, v2_weights)
        eval_ret = _safe_float(r["ret"]) if r["ret"] is not None else None
        eval_label = str(r["label"]).strip().lower() if r["label"] is not None else None
        regime_val = round(_safe_float(r["regime"]), 1) if r["regime"] is not None else None
        why_raw = str(r["why"] or "").strip()

        base = {
            "ts": ts,
            "coin": coin,
            "side": side,
            "entryPrice": entry_px,
            "v1Score": v1_sc,
            "regimePct": regime_val,
            "why": why_raw,
            "evalRet": eval_ret,
            "evalLabel": eval_label,
        }
        if v2_sc >= SHADOW_SCORE_THRESHOLD:
            rec_v2 = {**base, "score": v2_sc}
            v2_candidates.append(rec_v2)
            if cutoff_ts is not None and ts > cutoff_ts:
                v2_oos_candidates.append(rec_v2)
        if cutoff_ts is not None and ts > cutoff_ts and v1_sc >= SHADOW_SCORE_THRESHOLD:
            v1_oos_candidates.append({**base, "score": v1_sc})

    full_sim = _simulate_shadow_rows(
        v2_candidates,
        live_price_map,
        now=now,
        trade_id_prefix="smv2",
        cutoff_ts=cutoff_ts,
    )
    oos_sim = _simulate_shadow_rows(
        v2_oos_candidates,
        live_price_map,
        now=now,
        trade_id_prefix="smv2-oos",
        cutoff_ts=cutoff_ts,
    )
    v1_oos_sim = _simulate_shadow_rows(
        v1_oos_candidates,
        live_price_map,
        now=now,
        trade_id_prefix="smv1-oos",
        cutoff_ts=cutoff_ts,
    )

    v1_sum = (v1_shadow or {}).get("summary") if isinstance(v1_shadow, dict) else None
    v2_sum = full_sim["summary"]
    v2_oos_sum = oos_sim["summary"]
    v1_oos_sum = v1_oos_sim["summary"]

    def _diff(a: float | None, b: float | None, digits: int = 2) -> float | None:
        if a is None or b is None:
            return None
        return round(float(a) - float(b), digits)

    comparison = {
        "v1CurrentEquityUsd": v1_sum.get("currentEquityUsd") if isinstance(v1_sum, dict) else None,
        "v2CurrentEquityUsd": v2_sum["currentEquityUsd"],
        "equityDeltaUsd": _diff(v2_sum["currentEquityUsd"], v1_sum.get("currentEquityUsd") if isinstance(v1_sum, dict) else None, 2),
        "v1TotalReturnPct": v1_sum.get("totalReturnPct") if isinstance(v1_sum, dict) else None,
        "v2TotalReturnPct": v2_sum["totalReturnPct"],
        "returnDeltaPct": _diff(v2_sum["totalReturnPct"], v1_sum.get("totalReturnPct") if isinstance(v1_sum, dict) else None, 2),
        "v1WinRatePct": v1_sum.get("winRatePct") if isinstance(v1_sum, dict) else None,
        "v2WinRatePct": v2_sum["winRatePct"],
        "winRateDeltaPct": _diff(v2_sum["winRatePct"], v1_sum.get("winRatePct") if isinstance(v1_sum, dict) else None, 1),
        "v1ProfitFactor": v1_sum.get("profitFactor") if isinstance(v1_sum, dict) else None,
        "v2ProfitFactor": v2_sum["profitFactor"],
        "v1MaxDrawdownPct": v1_sum.get("maxDrawdownPct") if isinstance(v1_sum, dict) else None,
        "v2MaxDrawdownPct": v2_sum["maxDrawdownPct"],
        "v1TotalTrades": v1_sum.get("totalTrades") if isinstance(v1_sum, dict) else None,
        "v2TotalTrades": v2_sum["totalTrades"],
        "oosV1CurrentEquityUsd": v1_oos_sum["currentEquityUsd"],
        "oosV2CurrentEquityUsd": v2_oos_sum["currentEquityUsd"],
        "oosEquityDeltaUsd": _diff(v2_oos_sum["currentEquityUsd"], v1_oos_sum["currentEquityUsd"], 2),
        "oosV1ReturnPct": v1_oos_sum["totalReturnPct"],
        "oosV2ReturnPct": v2_oos_sum["totalReturnPct"],
        "oosReturnDeltaPct": _diff(v2_oos_sum["totalReturnPct"], v1_oos_sum["totalReturnPct"], 2),
        "oosV1ClosedTrades": v1_oos_sum["closedTrades"],
        "oosV2ClosedTrades": v2_oos_sum["closedTrades"],
        "oosV1WinRatePct": v1_oos_sum["winRatePct"],
        "oosV2WinRatePct": v2_oos_sum["winRatePct"],
        "oosV1ProfitFactor": v1_oos_sum["profitFactor"],
        "oosV2ProfitFactor": v2_oos_sum["profitFactor"],
        "note": "全样本曲线含前 70% 训练集段落；严格无前视泄漏对比请同步核对 oosSummary（后 30% 样本外独立模拟）。",
    }

    assumptions = {
        "scoreThreshold": SHADOW_SCORE_THRESHOLD,
        "cooldownHours": SHADOW_COOLDOWN_HOURS,
        "maxConcurrentPerCoin": 1,
        "startingEquityUsd": SHADOW_STARTING_EQUITY_USD,
        "positionNotionalUsd": SHADOW_POSITION_NOTIONAL_USD,
        "roundTripFeePct": SHADOW_FEE_PCT,
        "tpPct": SHADOW_TP_PCT,
        "slPct": SHADOW_SL_PCT,
        "horizonHours": SHADOW_HORIZON_HOURS,
        "weightsSource": "walk_forward_70_30_train_fit",
        "weights": v2_weights,
        "note": (
            "与 V1 影子组合采用完全一致的执行口径（12h 同向冷却、单币最多同时 1 笔、$10,000 本金、$1,000 名义、0.12% 双边费率、"
            "未满 24h 按 [+2.4% / -1.2%] 三屏障限幅估值），仅替换为 Walk-Forward 训练段拟合的 V2 权重。"
        ),
    }

    return {
        "available": True,
        "shadowOnly": True,
        "weights": v2_weights,
        "splitCutoffTs": int(cutoff_ts) if cutoff_ts is not None else None,
        "splitCutoffAt": _iso_from_ts(cutoff_ts),
        "assumptions": assumptions,
        "summary": v2_sum,
        "oosSummary": v2_oos_sum,
        "equityCurve": full_sim["equityCurve"],
        "oosEquityCurve": oos_sim["equityCurve"],
        "byCoin": full_sim["byCoin"],
        "trades": full_sim["trades"],
        "comparison": comparison,
    }
