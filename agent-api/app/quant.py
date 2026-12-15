"""Sam Trader 量化因子聚合与 100x 全仓防爆仓硬风控引擎 (quant.py)

整体执行流水线（每次点击「开始风控把关」时在 1 秒内完成，随后才把结果交给 DeepSeek 解读）：
1. 读取本地只读快照（Smart Money 六维评分、CoinGlass 衍生品、Hyperliquid 巨鲸、大单流、快讯、Timetable 日历、OKX 实盘只读风控）。
2. 实时拉取目标标的 15m / 1H / 4H / 1D 四个周期的 K 线（币圈：Binance -> Hyperliquid；美股：Yahoo Finance）。
3. 计算核心技术指标：ATR(14) 真实波动幅度、RSI(14) 强弱指标、EMA20/SMA50 均线、以及 S1/S2 支撑位与 R1/R2 阻力位。
4. 五维因子交叉打分（基础分 50 分，范围 0~100 分），生成五盏红/黄/绿信号灯。
5. 推导精确挂单区间、结构证伪硬止损价 (SL)、分批止盈价 (TP1/TP2) 与预期盈亏比 (R:R)。
6. 执行「硬风控一票否决」：检查裸奔未挂止损、总杠杆超限、4h 内重磅雷区、逆势低分、追高过热，输出 NO_TRADE / LIMIT_ONLY / ALLOW_MARKET。
7. 按「以损定仓」反推 100x 全仓模式下允许拉动的最大安全滑块百分比，并与习惯拉 5% 滑块的爆仓风险做直观对比。
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


BINANCE_ORIGIN = "https://data-api.binance.vision"
BINANCE_FAPI_ORIGIN = "https://fapi.binance.com"
HYPERLIQUID_INFO_URL = "https://api.hyperliquid.xyz/info"
YAHOO_ORIGIN = "https://query1.finance.yahoo.com"
USER_AGENT = "Mozilla/5.0 (X11; Linux aarch64) SamTraderRiskAgent/1.0"

# 交易摩擦与维持保证金常量（如需微调滑块测算严格度，可修改此处）
ROUND_TRIP_FEE_PCT = 0.12  # 开平仓双边吃单手续费 (~0.05% x 2) + 止损触发滑点缓冲 = 0.12%
CROSS_MAINT_MARGIN_PCT = 0.50  # OKX 100x 主流合约第一档维持保证金率约 0.50%
JOURNAL_MIN_RECOMMENDED_RR = 1.2  # 与 journal.py 保持一致的低盈亏比告警线


def _normalize_event_study_category_entry(cat_entry: dict[str, Any]) -> dict[str, Any] | None:
    cat_key = str(cat_entry.get("category") or "").upper().strip()
    if not cat_key:
        return None
    horizons = cat_entry.get("horizons") if isinstance(cat_entry.get("horizons"), dict) else {}
    h1 = horizons.get("1h") if isinstance(horizons.get("1h"), dict) else {}
    h4 = horizons.get("4h") if isinstance(horizons.get("4h"), dict) else {}
    h24 = horizons.get("24h") if isinstance(horizons.get("24h"), dict) else {}
    return {
        "category": cat_key,
        "categoryLabel": str(cat_entry.get("label") or cat_entry.get("categoryLabel") or cat_key),
        "sampleCount": int(cat_entry.get("sampleCount") or 0),
        "ret1hAvgPct": safe_float(h1.get("avgRetPct") if h1 else cat_entry.get("ret1hAvgPct")),
        "ret4hAvgPct": safe_float(h4.get("avgRetPct") if h4 else cat_entry.get("ret4hAvgPct")),
        "ret24hAvgPct": safe_float(h24.get("avgRetPct") if h24 else cat_entry.get("ret24hAvgPct")),
        "winRate24hPct": safe_float(h24.get("winRatePct") if h24 else cat_entry.get("winRate24hPct")),
        "mfe24hAvgPct": safe_float(cat_entry.get("mfe24hAvgPct")),
        "mae24hAvgPct": safe_float(cat_entry.get("mae24hAvgPct")),
        "volAmpRatio": safe_float(cat_entry.get("volAmpRatio")),
        "isCalibrated": bool(cat_entry.get("isCalibrated", False)),
    }


def _resolve_event_study_category(
    ev: dict[str, Any],
    full_ev: dict[str, Any] | None,
    cat_stats_by_key: dict[str, dict[str, Any]],
    market_type: str,
) -> str:
    for src in (full_ev, ev):
        if isinstance(src, dict):
            ref = src.get("eventStudyRef")
            if isinstance(ref, dict) and ref.get("category"):
                return str(ref["category"]).upper().strip()

    raw_cat = str(ev.get("category") or ev.get("sourceName") or "").upper().strip()
    if raw_cat in cat_stats_by_key:
        return raw_cat
    alias_map = {
        "CPI": "MACRO_CPI",
        "FOMC": "MACRO_FOMC",
        "FOMC_MINUTES": "MACRO_FOMC",
        "NFP": "MACRO_NFP",
        "CRYPTO_OPEX": "CRYPTO_OPEX",
        "EARNINGS": "EARNINGS",
        "PCE": "MACRO_OTHER",
        "GDP": "MACRO_OTHER",
        "PPI": "MACRO_OTHER",
        "OPEX": "MACRO_OTHER",
        "QUAD_WITCH": "MACRO_OTHER",
        "MACRO": "MACRO_OTHER",
        "MACRO_OTHER": "MACRO_OTHER",
        "SECURITY": "NEWS_SECURITY",
        "REGULATION": "NEWS_REGULATION",
        "CRYPTO_NEWS": "NEWS_CRYPTO",
        "EQUITY_NEWS": "NEWS_EQUITY",
    }
    if raw_cat in alias_map:
        return alias_map[raw_cat]

    hay = f"{ev.get('eventId', '')} {ev.get('title', '')}".upper()
    if "FOMC" in hay or "议息" in hay:
        return "MACRO_FOMC"
    if "CPI" in hay:
        return "MACRO_CPI"
    if "NFP" in hay or "非农" in hay:
        return "MACRO_NFP"
    if "DERIBIT" in hay or "CRYPTO_OPEX" in hay or "期权交割" in hay:
        return "CRYPTO_OPEX"
    if "EARNINGS" in hay or "财报" in hay:
        return "EARNINGS"

    swim = str(ev.get("swimlane") or "").lower().strip()
    if swim == "macro":
        return "MACRO_OTHER"
    if swim == "us_equity":
        return "EARNINGS"
    if swim == "whale":
        return "WHALE_FILL"
    if swim == "signal":
        return "QUANT_SCORE"
    if swim == "intel":
        ev_id = str(ev.get("eventId") or "").lower()
        if ev_id.startswith("intel:x:"):
            return "ONCHAIN_ALERT"
        return "NEWS_CRYPTO" if market_type == "crypto" else "NEWS_EQUITY"
    return ""


def build_event_study_context(
    tt_snap: dict[str, Any],
    es_snap: dict[str, Any],
    sym: str,
    market_type: str,
) -> dict[str, Any]:
    """将 Timetable 近期/即将到来的标的或宏观催化事件与 event_study.json 历史实证收益/波动统计匹配。"""
    cat_stats_by_key: dict[str, dict[str, Any]] = {}
    for entry in es_snap.get("categories") or []:
        if isinstance(entry, dict):
            norm = _normalize_event_study_category_entry(entry)
            if norm:
                cat_stats_by_key[norm["category"]] = norm

    summary = es_snap.get("summary") if isinstance(es_snap.get("summary"), dict) else {}
    events_by_id: dict[str, dict[str, Any]] = {}
    for ev in tt_snap.get("events") or []:
        if isinstance(ev, dict) and ev.get("eventId"):
            events_by_id[str(ev["eventId"])] = ev

    ref_now_ts = safe_float(tt_snap.get("nowTs")) or time.time()
    candidates: list[tuple[dict[str, Any], float, dict[str, Any] | None]] = []
    seen_ids: set[str] = set()

    for hl in tt_snap.get("upcomingHighlights") or []:
        if not isinstance(hl, dict):
            continue
        ev_id = str(hl.get("eventId") or f"hl:{hl.get('title', '')}")
        hours_away = safe_float(hl.get("hoursAway"))
        if hours_away is None or not (-24.0 <= hours_away <= 168.0):
            continue
        seen_ids.add(ev_id)
        candidates.append((hl, hours_away, events_by_id.get(ev_id)))

    for ev in tt_snap.get("events") or []:
        if not isinstance(ev, dict):
            continue
        ev_id = str(ev.get("eventId") or "")
        if not ev_id or ev_id in seen_ids:
            continue
        occ_ts = safe_float(ev.get("occurredTs"))
        if occ_ts is None:
            continue
        hours_away = round((occ_ts - ref_now_ts) / 3600.0, 1)
        if not (-24.0 <= hours_away <= 168.0):
            continue
        seen_ids.add(ev_id)
        candidates.append((ev, hours_away, ev))

    sev_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    matched: list[dict[str, Any]] = []

    for ev, hours_away, full_ev in candidates:
        syms_u = [str(s).upper() for s in (ev.get("symbols") or [])]
        swim = str(ev.get("swimlane") or (full_ev.get("swimlane") if full_ev else "") or "").lower()
        sev = str(ev.get("severity") or (full_ev.get("severity") if full_ev else "") or "medium").lower()
        cat_key = _resolve_event_study_category(ev, full_ev, cat_stats_by_key, market_type)

        match_scope: str | None = None
        if sym in syms_u:
            match_scope = "symbol"
        elif cat_key == "CRYPTO_OPEX":
            if market_type == "crypto":
                match_scope = "macro_btc"
        elif swim == "macro" or cat_key.startswith("MACRO_"):
            match_scope = "macro"
        elif swim in ("intel", "whale", "signal"):
            if market_type == "crypto" and "BTC" in syms_u and sev in ("high", "critical"):
                match_scope = "macro_btc"
            elif market_type == "us_equity" and any(x in syms_u for x in ("SPY", "QQQ")) and sev in ("high", "critical"):
                match_scope = "macro_spy"

        if match_scope is None:
            continue

        stats = cat_stats_by_key.get(cat_key) if cat_key else None
        if stats is None:
            raw_ref = (full_ev.get("eventStudyRef") if isinstance(full_ev, dict) else None) or ev.get("eventStudyRef")
            if isinstance(raw_ref, dict):
                stats = _normalize_event_study_category_entry(raw_ref)
        if stats is None:
            continue

        timing = "upcoming" if hours_away >= 0.0 else "recent"
        matched.append(
            {
                "eventId": str(ev.get("eventId") or ""),
                "title": str(ev.get("title") or ""),
                "swimlane": swim or "macro",
                "severity": sev,
                "timing": timing,
                "hoursAway": round(hours_away, 1),
                "occurredAt": ev.get("occurredAt") or (full_ev.get("occurredAt") if full_ev else None),
                "matchScope": match_scope,
                "category": stats["category"],
                "categoryLabel": stats["categoryLabel"],
                "sampleCount": stats["sampleCount"],
                "ret1hAvgPct": stats["ret1hAvgPct"],
                "ret4hAvgPct": stats["ret4hAvgPct"],
                "ret24hAvgPct": stats["ret24hAvgPct"],
                "winRate24hPct": stats["winRate24hPct"],
                "mfe24hAvgPct": stats["mfe24hAvgPct"],
                "mae24hAvgPct": stats["mae24hAvgPct"],
                "volAmpRatio": stats["volAmpRatio"],
                "isCalibrated": stats["isCalibrated"],
            }
        )

    matched.sort(
        key=lambda item: (
            0 if item["timing"] == "upcoming" else 1,
            0 if item["matchScope"] == "symbol" else 1,
            sev_rank.get(item["severity"], 4),
            abs(float(item["hoursAway"])),
        )
    )
    top_matched = matched[:6]
    vol_amps = [float(m["volAmpRatio"]) for m in top_matched if m.get("volAmpRatio") is not None]

    return {
        "available": bool(es_snap) or bool(top_matched),
        "asOf": es_snap.get("asOf") if isinstance(es_snap, dict) else None,
        "eventsScanned": int(summary.get("eventsScanned") or 0),
        "outcomesComputed": int(summary.get("outcomesComputed") or 0),
        "calibratedCategories": int(summary.get("calibratedCategories") or 0),
        "matchedCount": len(top_matched),
        "maxVolAmpRatio": round(max(vol_amps), 3) if vol_amps else None,
        "matchedCatalysts": top_matched,
    }


def _sanitize_v2_calibration(raw_v2: Any) -> dict[str, Any] | None:
    """将 alpha-calib 写入的可选 v2Calibration 压缩为高信噪比摘要，避免 18KB 冗余分桶表撑爆 LLM 上下文。"""
    if not isinstance(raw_v2, dict) or not raw_v2:
        return None
    if raw_v2.get("available") is False:
        return None

    # 若符合 alpha-calib V2 Walk-Forward 完整结构，提取核心摘要字段（~1.5KB）
    if any(k in raw_v2 for k in ("weightFitting", "metrics", "inversionAlert", "split")):
        split = raw_v2.get("split") if isinstance(raw_v2.get("split"), dict) else {}
        wf = raw_v2.get("weightFitting") if isinstance(raw_v2.get("weightFitting"), dict) else {}
        metrics = raw_v2.get("metrics") if isinstance(raw_v2.get("metrics"), dict) else {}
        m_v1 = metrics.get("v1") if isinstance(metrics.get("v1"), dict) else {}
        m_v2 = metrics.get("v2") if isinstance(metrics.get("v2"), dict) else {}
        deltas = metrics.get("deltas") if isinstance(metrics.get("deltas"), dict) else {}
        inv = raw_v2.get("inversionAlert") if isinstance(raw_v2.get("inversionAlert"), dict) else None
        rr_diag = raw_v2.get("rrGateDiagnostic") if isinstance(raw_v2.get("rrGateDiagnostic"), dict) else None
        return {
            "available": bool(raw_v2.get("available", True)),
            "version": raw_v2.get("version"),
            "shadowOnly": bool(raw_v2.get("shadowOnly", True)),
            "split": {
                "method": split.get("method"),
                "totalEvaluated": split.get("totalEvaluated"),
                "trainCount": split.get("trainCount"),
                "oosCount": split.get("oosCount"),
                "purgedOosCount": split.get("purgedOosCount"),
                "zeroLookahead": split.get("zeroLookahead"),
            }
            if split
            else None,
            "v2Weights": wf.get("v2Weights") if isinstance(wf.get("v2Weights"), dict) else None,
            "metricsSummary": {
                "v1TrainIc": safe_float(m_v1.get("trainIc")),
                "v1OosIc": safe_float(m_v1.get("oosIc")),
                "v1PurgedOosIc": safe_float(m_v1.get("purgedOosIc")),
                "v2TrainIc": safe_float(m_v2.get("trainIc")),
                "v2OosIc": safe_float(m_v2.get("oosIc")),
                "v2PurgedOosIc": safe_float(m_v2.get("purgedOosIc")),
                "deltas": deltas or None,
            }
            if (m_v1 or m_v2 or deltas)
            else None,
            "inversionAlert": {
                "active": bool(inv.get("active", False)),
                "severity": inv.get("severity"),
                "v1SpreadPct": safe_float(inv.get("v1SpreadPct")),
                "v2SpreadPct": safe_float(inv.get("v2SpreadPct")),
                "oosV2SpreadPct": safe_float(inv.get("oosV2SpreadPct")),
                "v2Gte70WinRatePct": safe_float(inv.get("v2Gte70WinRatePct")),
                "v2Gte70NetEvPct": safe_float(inv.get("v2Gte70NetEvPct")),
                "v2InversionResolved": bool(inv.get("v2InversionResolved", False)),
                "message": inv.get("message"),
            }
            if inv
            else None,
            "rrGateDiagnostic": {
                "cappedCount": rr_diag.get("cappedCount"),
                "cappedWinRatePct": safe_float(rr_diag.get("cappedWinRatePct")),
                "cappedNetEvPct": safe_float(rr_diag.get("cappedNetEvPct")),
                "uncappedWinRatePct": safe_float(rr_diag.get("uncappedWinRatePct")),
                "uncappedNetEvPct": safe_float(rr_diag.get("uncappedNetEvPct")),
                "note": rr_diag.get("note"),
            }
            if rr_diag
            else None,
        }

    # 兼容精简结构（如单元测试或自定义结构）
    out: dict[str, Any] = {}
    for k, v in raw_v2.items():
        if isinstance(v, list) and len(v) > 40:
            continue
        out[k] = v
    return out


def build_calibration_context(cal_snap: dict[str, Any], sym: str) -> dict[str, Any]:
    """读取 calibration.json 线上评估实证统计，检测高分桶倒挂并拆分正/负 IC 因子维度。"""
    if not isinstance(cal_snap, dict) or not cal_snap:
        return {
            "available": False,
            "scoreEvalCount": 0,
            "scoreLogCount": 0,
            "onlineSummary": None,
            "onlineBuckets": [],
            "dimensionOnlineIc": [],
            "positiveIcDimensions": [],
            "negativeIcDimensions": [],
            "symbolOnlineStats": None,
            "scoreInverted": False,
            "scoreInversionWarning": None,
            "hasV2Calibration": False,
            "v2Calibration": None,
        }

    score_eval_count = int(cal_snap.get("scoreEvalCount") or 0)
    score_log_count = int(cal_snap.get("scoreLogCount") or 0)

    raw_summary = cal_snap.get("onlineSummary") if isinstance(cal_snap.get("onlineSummary"), dict) else None
    online_summary = (
        {
            "count": int(raw_summary.get("count") or 0),
            "winRatePct": safe_float(raw_summary.get("winRatePct")),
            "avgRetPct": safe_float(raw_summary.get("avgRetPct")),
            "netEvPct": safe_float(raw_summary.get("netEvPct")),
            "earliestEvalAt": raw_summary.get("earliestEvalAt"),
            "latestEvalAt": raw_summary.get("latestEvalAt"),
        }
        if raw_summary
        else None
    )

    online_buckets: list[dict[str, Any]] = []
    bucket_by_key: dict[str, dict[str, Any]] = {}
    for b in cal_snap.get("onlineBuckets") or []:
        if not isinstance(b, dict):
            continue
        key = str(b.get("key") or "").strip()
        item = {
            "key": key,
            "label": str(b.get("label") or key),
            "count": int(b.get("count") or 0),
            "winRatePct": safe_float(b.get("winRatePct")),
            "avgRetPct": safe_float(b.get("avgRetPct")),
            "netEvPct": safe_float(b.get("netEvPct")),
            "medianRetPct": safe_float(b.get("medianRetPct")),
        }
        online_buckets.append(item)
        if key:
            bucket_by_key[key] = item

    dim_ic_list: list[dict[str, Any]] = []
    for d in cal_snap.get("dimensionOnlineIc") or []:
        if not isinstance(d, dict):
            continue
        dim_ic_list.append(
            {
                "dimension": str(d.get("dimension") or ""),
                "weight": safe_float(d.get("weight")),
                "backtestIc": safe_float(d.get("backtestIc")),
                "onlineIc": safe_float(d.get("onlineIc")),
                "sampleCount": int(d.get("sampleCount") or 0),
                "nonZeroCount": int(d.get("nonZeroCount") or 0),
                "statusNote": str(d.get("statusNote") or ""),
            }
        )

    positive_ic_dims = sorted(
        [d for d in dim_ic_list if d["onlineIc"] is not None and d["onlineIc"] >= 0.01],
        key=lambda x: float(x["onlineIc"]),
        reverse=True,
    )
    negative_ic_dims = sorted(
        [d for d in dim_ic_list if d["onlineIc"] is not None and d["onlineIc"] <= -0.01],
        key=lambda x: float(x["onlineIc"]),
    )

    sym_stats = None
    for c in cal_snap.get("byCoin") or []:
        if isinstance(c, dict) and str(c.get("coin") or "").upper() == sym:
            sym_stats = {
                "coin": sym,
                "count": int(c.get("count") or 0),
                "winRatePct": safe_float(c.get("winRatePct")),
                "avgRetPct": safe_float(c.get("avgRetPct")),
                "netEvPct": safe_float(c.get("netEvPct")),
            }
            break

    lt60 = bucket_by_key.get("lt60")
    b70_84 = bucket_by_key.get("70_84")
    score_inverted = False
    score_inversion_warning: str | None = None
    if lt60 and b70_84 and lt60["count"] > 0 and b70_84["count"] > 0:
        lt60_win, b70_win = lt60["winRatePct"], b70_84["winRatePct"]
        lt60_ev = lt60["netEvPct"] if lt60["netEvPct"] is not None else lt60["avgRetPct"]
        b70_ev = b70_84["netEvPct"] if b70_84["netEvPct"] is not None else b70_84["avgRetPct"]
        win_under = b70_win is not None and lt60_win is not None and b70_win < lt60_win
        ev_under = b70_ev is not None and lt60_ev is not None and b70_ev < lt60_ev
        if win_under or ev_under:
            score_inverted = True
            b70_win_s = f"{b70_win:.1f}%" if b70_win is not None else "—"
            lt60_win_s = f"{lt60_win:.1f}%" if lt60_win is not None else "—"
            b70_ev_s = f"{b70_ev:+.3f}%" if b70_ev is not None else "—"
            lt60_ev_s = f"{lt60_ev:+.3f}%" if lt60_ev is not None else "—"
            score_inversion_warning = (
                f"Smart Money V1 高分桶倒挂：70-84 分段 (n={b70_84['count']}) 胜率 {b70_win_s} / 净期望 {b70_ev_s} "
                f"低于 <60 分段 (n={lt60['count']}) 胜率 {lt60_win_s} / 净期望 {lt60_ev_s}，切勿盲信原始高分！"
            )

    v2_calib = _sanitize_v2_calibration(cal_snap.get("v2Calibration"))

    return {
        "available": True,
        "scoreEvalCount": score_eval_count,
        "scoreLogCount": score_log_count,
        "onlineSummary": online_summary,
        "onlineBuckets": online_buckets,
        "dimensionOnlineIc": dim_ic_list,
        "positiveIcDimensions": positive_ic_dims,
        "negativeIcDimensions": negative_ic_dims,
        "symbolOnlineStats": sym_stats,
        "scoreInverted": score_inverted,
        "scoreInversionWarning": score_inversion_warning,
        "hasV2Calibration": v2_calib is not None,
        "v2Calibration": v2_calib,
    }


def _aggregate_journal_rows(rows: list[sqlite3.Row]) -> dict[str, Any]:
    total = len(rows)
    open_cnt = 0
    closed_cnt = 0
    win_cnt = 0
    loss_cnt = 0
    r_vals: list[float] = []
    realized_pnl_sum = 0.0
    low_rr_cnt = 0
    low_rr_loss_cnt = 0

    for r in rows:
        status = str(r["status"] or "").lower()
        rr_val = safe_float(r["rr_ratio"])
        is_low_rr = rr_val is not None and rr_val < JOURNAL_MIN_RECOMMENDED_RR
        if is_low_rr:
            low_rr_cnt += 1
        if status == "open":
            open_cnt += 1
        elif status == "closed":
            closed_cnt += 1
            pnl = safe_float(r["realized_pnl_usd"], 0.0) or 0.0
            realized_pnl_sum += pnl
            if pnl > 0:
                win_cnt += 1
            else:
                loss_cnt += 1
                if is_low_rr:
                    low_rr_loss_cnt += 1
            rv = safe_float(r["realized_r"])
            if rv is not None:
                r_vals.append(rv)

    return {
        "totalTrades": total,
        "openTrades": open_cnt,
        "closedTrades": closed_cnt,
        "winCount": win_cnt,
        "lossCount": loss_cnt,
        "winRatePct": round(win_cnt / closed_cnt * 100.0, 1) if closed_cnt > 0 else None,
        "avgRealizedR": round(sum(r_vals) / len(r_vals), 2) if r_vals else None,
        "totalRealizedR": round(sum(r_vals), 2) if r_vals else 0.0,
        "realizedPnlUsd": round(realized_pnl_sum, 2),
        "lowRrCount": low_rr_cnt,
        "lowRrLossCount": low_rr_loss_cnt,
    }


def build_personal_journal_context(data_dir: Path | None, sym: str) -> dict[str, Any]:
    """以严格只读模式 (?mode=ro + PRAGMA query_only=ON) 汇总个人虚拟账本统计与近期复盘教训。"""
    empty_sym_stats = {
        "symbol": sym,
        "totalTrades": 0,
        "openTrades": 0,
        "closedTrades": 0,
        "winCount": 0,
        "lossCount": 0,
        "winRatePct": None,
        "avgRealizedR": None,
        "totalRealizedR": 0.0,
        "realizedPnlUsd": 0.0,
        "lowRrCount": 0,
        "lowRrLossCount": 0,
    }
    unavailable = {
        "available": False,
        "hasHistory": False,
        "totalTrades": 0,
        "openTrades": 0,
        "closedTrades": 0,
        "winCount": 0,
        "lossCount": 0,
        "winRatePct": None,
        "avgRealizedR": None,
        "totalRealizedR": 0.0,
        "realizedPnlUsd": 0.0,
        "lowRrCount": 0,
        "lowRrLossCount": 0,
        "symbolStats": empty_sym_stats,
        "recentLessons": [],
    }
    if data_dir is None:
        return unavailable
    db_path = data_dir / "journal.db"
    if not db_path.is_file() or db_path.is_symlink():
        return unavailable

    con: sqlite3.Connection | None = None
    try:
        uri = f"file:{urllib.parse.quote(db_path.resolve().as_posix(), safe='/:')}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=3.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA query_only = ON")
        rows = con.execute(
            """
            SELECT id, created_ts, created_at, updated_ts, symbol, market, side, status,
                   rr_ratio, rr_warning, exit_ts, exit_at, exit_reason, review_lesson,
                   realized_pnl_usd, realized_r
            FROM virtual_trades
            ORDER BY created_ts DESC
            """
        ).fetchall()
    except sqlite3.Error:
        return unavailable
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass

    overall = _aggregate_journal_rows(rows)
    sym_rows = [r for r in rows if str(r["symbol"] or "").strip().upper() == sym]
    sym_stats = {"symbol": sym, **_aggregate_journal_rows(sym_rows)}

    lesson_candidates: list[tuple[tuple[int, float], dict[str, Any]]] = []
    for r in rows:
        lesson = str(r["review_lesson"] or "").strip()
        if not lesson:
            continue
        r_sym = str(r["symbol"] or "").strip().upper()
        same_sym = r_sym == sym
        pnl = safe_float(r["realized_pnl_usd"])
        r_mult = safe_float(r["realized_r"])
        is_loss = (str(r["status"] or "").lower() == "closed") and (
            (pnl is not None and pnl <= 0.0) or (r_mult is not None and r_mult < 0.0)
        )
        priority = 0 if (same_sym and is_loss) else 1 if same_sym else 2 if is_loss else 3
        recency = safe_float(r["exit_ts"]) or safe_float(r["updated_ts"]) or safe_float(r["created_ts"]) or 0.0
        lesson_candidates.append(
            (
                (priority, -recency),
                {
                    "tradeId": str(r["id"]),
                    "symbol": r_sym,
                    "side": str(r["side"] or ""),
                    "status": str(r["status"] or ""),
                    "exitReason": str(r["exit_reason"]) if r["exit_reason"] else None,
                    "rrRatio": safe_float(r["rr_ratio"]),
                    "realizedR": r_mult,
                    "realizedPnlUsd": pnl,
                    "exitAt": str(r["exit_at"]) if r["exit_at"] else str(r["created_at"] or ""),
                    "lesson": lesson[:240],
                },
            )
        )

    lesson_candidates.sort(key=lambda pair: pair[0])
    recent_lessons = [item for _, item in lesson_candidates[:5]]

    return {
        "available": True,
        "hasHistory": overall["totalTrades"] > 0,
        **overall,
        "symbolStats": sym_stats,
        "recentLessons": recent_lessons,
    }


def safe_float(val: Any, default: float | None = None) -> float | None:
    try:
        num = float(val)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def iso_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def http_get_json(url: str, timeout: float = 6.5) -> Any:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read(2 * 1024 * 1024).decode("utf-8"))


def http_post_json(url: str, payload: dict[str, Any], timeout: float = 6.5) -> Any:
    raw = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=raw,
        method="POST",
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/json", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read(2 * 1024 * 1024).decode("utf-8"))


def read_snapshot(runtime_dir: Path, filename: str, max_age_sec: float | None = None) -> dict[str, Any]:
    """从宿主机内存盘 (/run/user/1000/sam-smartmoney) 安全读取各模块的实时 JSON 快照。

    参数 max_age_sec：用于对时效性要求极高的实盘风控快照（如 myrisk.json 限制 90 秒内新鲜有效），
    一旦快照过期或采集失败则自动丢弃，避免用过期的旧空仓状态误判风险。
    """
    path = runtime_dir / filename
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or not isinstance(doc.get("data"), dict):
            return {}
        if max_age_sec is not None:
            meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
            gen_ts = meta.get("generatedTs")
            if not isinstance(gen_ts, (int, float)) or (time.time() - float(gen_ts)) > max_age_sec:
                return {}
        data = doc["data"]
        if data.get("available") is False:
            return {}
        return data
    except (OSError, ValueError):
        return {}


def normalize_symbol(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", raw.upper().strip())
    for suffix in ("USDTPERP", "USDT", "BUSD", "PERP", "USD"):
        if cleaned.endswith(suffix) and len(cleaned) > len(suffix) + 1:
            cleaned = cleaned[: -len(suffix)]
            break
    return cleaned[:12] or "BTC"


def fetch_binance_klines(symbol: str, interval: str, limit: int = 120) -> list[dict[str, float]]:
    pair = f"{symbol}USDT"
    for origin, path in (
        (BINANCE_ORIGIN, f"/api/v3/klines?symbol={pair}&interval={interval}&limit={limit}"),
        (BINANCE_FAPI_ORIGIN, f"/fapi/v1/klines?symbol={pair}&interval={interval}&limit={limit}"),
    ):
        try:
            rows = http_get_json(f"{origin}{path}", timeout=5.5)
            if not isinstance(rows, list) or len(rows) < 10:
                continue
            out: list[dict[str, float]] = []
            for k in rows:
                if not isinstance(k, list) or len(k) < 6:
                    continue
                o, h, l, c, v = (
                    safe_float(k[1]),
                    safe_float(k[2]),
                    safe_float(k[3]),
                    safe_float(k[4]),
                    safe_float(k[5], 0.0),
                )
                if None in (o, h, l, c) or (c or 0) <= 0:
                    continue
                out.append(
                    {
                        "ts": int(k[0]) // 1000,
                        "open": float(o),  # type: ignore[arg-type]
                        "high": float(h),  # type: ignore[arg-type]
                        "low": float(l),  # type: ignore[arg-type]
                        "close": float(c),  # type: ignore[arg-type]
                        "volume": float(v or 0.0),
                    }
                )
            if len(out) >= 10:
                return out
        except Exception:
            continue
    return []


def fetch_hyperliquid_klines(symbol: str, interval: str, lookback_hours: int) -> list[dict[str, float]]:
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - lookback_hours * 3600 * 1000
    try:
        rows = http_post_json(
            HYPERLIQUID_INFO_URL,
            {"type": "candleSnapshot", "req": {"coin": symbol, "interval": interval, "startTime": start_ms, "endTime": now_ms}},
            timeout=6.0,
        )
        if not isinstance(rows, list):
            return []
        out: list[dict[str, float]] = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            o, h, l, c, v = (
                safe_float(r.get("o")),
                safe_float(r.get("h")),
                safe_float(r.get("l")),
                safe_float(r.get("c")),
                safe_float(r.get("v"), 0.0),
            )
            t = r.get("t")
            if None in (o, h, l, c) or t is None or (c or 0) <= 0:
                continue
            out.append(
                {
                    "ts": int(t) // 1000,
                    "open": float(o),  # type: ignore[arg-type]
                    "high": float(h),  # type: ignore[arg-type]
                    "low": float(l),  # type: ignore[arg-type]
                    "close": float(c),  # type: ignore[arg-type]
                    "volume": float(v or 0.0),
                }
            )
        return out
    except Exception:
        return []


def fetch_yahoo_klines(symbol: str, rng: str, interval: str) -> list[dict[str, float]]:
    url = f"{YAHOO_ORIGIN}/v8/finance/chart/{symbol}?range={rng}&interval={interval}"
    try:
        doc = http_get_json(url, timeout=6.5)
        results = (doc.get("chart") or {}).get("result") or []
        if not results:
            return []
        res = results[0]
        timestamps = res.get("timestamp") or []
        quotes = ((res.get("indicators") or {}).get("quote") or [{}])[0]
        opens = quotes.get("open") or []
        highs = quotes.get("high") or []
        lows = quotes.get("low") or []
        closes = quotes.get("close") or []
        vols = quotes.get("volume") or []
        out: list[dict[str, float]] = []
        for idx, ts in enumerate(timestamps):
            if ts is None:
                continue
            o = safe_float(opens[idx] if idx < len(opens) else None)
            h = safe_float(highs[idx] if idx < len(highs) else None)
            l = safe_float(lows[idx] if idx < len(lows) else None)
            c = safe_float(closes[idx] if idx < len(closes) else None)
            v = safe_float(vols[idx] if idx < len(vols) else None, 0.0)
            if None in (o, h, l, c) or (c or 0) <= 0:
                continue
            out.append(
                {
                    "ts": int(ts),
                    "open": float(o),  # type: ignore[arg-type]
                    "high": float(max(h, o, c)),  # type: ignore[arg-type]
                    "low": float(min(l, o, c)),  # type: ignore[arg-type]
                    "close": float(c),  # type: ignore[arg-type]
                    "volume": float(v or 0.0),
                }
            )
        return out
    except Exception:
        return []


def calc_sma(values: list[float], period: int) -> float | None:
    """简单移动平均线 (SMA)：取最近 period 根 K 线收盘价的算术均值，用于判断中大级别多空分水岭。"""
    if len(values) < period or period <= 0:
        return None
    return sum(values[-period:]) / float(period)


def calc_ema(values: list[float], period: int) -> float | None:
    """指数移动平均线 (EMA)：对近期价格赋予更高权重 (k = 2/(N+1))，对短中线趋势拐点更敏感。"""
    if len(values) < period or period <= 0:
        return None
    k = 2.0 / (period + 1.0)
    ema = sum(values[:period]) / float(period)
    for val in values[period:]:
        ema = val * k + ema * (1.0 - k)
    return ema


def calc_rsi(closes: list[float], period: int = 14) -> float | None:
    """相对强弱指标 RSI(14)（Wilder 平滑算法）：
    衡量短线涨跌速度，0~100。通常 >=72 视为短线超买（忌追多），<=28 视为短线超卖（忌追空）。
    """
    if len(closes) < period + 1:
        return None
    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(0.0, d))
        losses.append(max(0.0, -d))
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
    if avg_l == 0:
        return 100.0
    rs = avg_g / avg_l
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def calc_atr(bars: list[dict[str, float]], period: int = 14) -> float | None:
    """平均真实波幅 ATR(14)（Wilder 平滑算法）：
    衡量每根 K 线平均上下波动多少美元。止损位必须留出一定倍数的 ATR 缓冲，否则极易被正常上下插针扫损。
    """
    if len(bars) < period + 1:
        return None
    trs: list[float] = []
    for i in range(1, len(bars)):
        h = bars[i]["high"]
        l = bars[i]["low"]
        pc = bars[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


def find_swing_levels(
    bars_1h: list[dict[str, float]],
    bars_4h: list[dict[str, float]],
    price: float,
    atr_1h: float,
) -> dict[str, float]:
    """自动识别现价下方的关键结构支撑位 (S1 / S2) 与上方的关键结构阻力位 (R1 / R2)。

    原理：
    1. 在近 72 根 1H K 线中寻找「左右各 2 根都比它高/低」的波段拐点（分形高低点）。
    2. 在近 60 根 4H K 线中寻找大级别波段拐点。
    3. 按 0.85 倍 1H ATR 对挨得太近的拐点做聚类去重，确保第一道防线 S1/R1 与第二道防线 S2/R2 拉开真实结构层次。
    """
    pivots_low: list[float] = []
    pivots_high: list[float] = []

    recent_1h = bars_1h[-72:] if len(bars_1h) >= 10 else bars_1h
    for i in range(2, len(recent_1h) - 2):
        lo = recent_1h[i]["low"]
        hi = recent_1h[i]["high"]
        if lo <= recent_1h[i - 1]["low"] and lo <= recent_1h[i - 2]["low"] and lo <= recent_1h[i + 1]["low"] and lo <= recent_1h[i + 2]["low"]:
            pivots_low.append(lo)
        if hi >= recent_1h[i - 1]["high"] and hi >= recent_1h[i - 2]["high"] and hi >= recent_1h[i + 1]["high"] and hi >= recent_1h[i + 2]["high"]:
            pivots_high.append(hi)

    recent_4h = bars_4h[-60:] if len(bars_4h) >= 8 else bars_4h
    for i in range(1, len(recent_4h) - 1):
        lo = recent_4h[i]["low"]
        hi = recent_4h[i]["high"]
        if lo <= recent_4h[i - 1]["low"] and lo <= recent_4h[i + 1]["low"]:
            pivots_low.append(lo)
        if hi >= recent_4h[i - 1]["high"] and hi >= recent_4h[i + 1]["high"]:
            pivots_high.append(hi)

    min_gap = max(atr_1h * 0.45, price * 0.004)
    supports = sorted([p for p in pivots_low if p <= price - min_gap * 0.5], reverse=True)
    resistances = sorted([p for p in pivots_high if p >= price + min_gap * 0.5])

    # Cluster nearby levels so S2/R2 are distinct structural zones
    dedup_sup: list[float] = []
    for s in supports:
        if not dedup_sup or abs(dedup_sup[-1] - s) >= atr_1h * 0.85:
            dedup_sup.append(s)
    dedup_res: list[float] = []
    for r in resistances:
        if not dedup_res or abs(r - dedup_res[-1]) >= atr_1h * 0.85:
            dedup_res.append(r)

    s1 = dedup_sup[0] if len(dedup_sup) >= 1 else price - atr_1h * 1.6
    s2 = dedup_sup[1] if len(dedup_sup) >= 2 else min(s1 - atr_1h * 1.8, (min(b["low"] for b in recent_1h) if recent_1h else price * 0.95))
    r1 = dedup_res[0] if len(dedup_res) >= 1 else price + atr_1h * 1.6
    r2 = dedup_res[1] if len(dedup_res) >= 2 else max(r1 + atr_1h * 1.8, (max(b["high"] for b in recent_1h) if recent_1h else price * 1.05))

    return {
        "s1": round_px(s1),
        "s2": round_px(s2),
        "r1": round_px(r1),
        "r2": round_px(r2),
    }


def round_px(val: float | None) -> float:
    if val is None or not math.isfinite(val):
        return 0.0
    av = abs(val)
    if av >= 1000:
        return round(val, 2)
    if av >= 10:
        return round(val, 3)
    if av >= 1:
        return round(val, 4)
    return round(val, 6)


def compute_cross_100x_liq_price(
    entry_price: float,
    side: str,
    slider_pct: float,
    contract_leverage: float = 100.0,
) -> float:
    """测算 OKX「全仓 (Cross Margin)」下整个账户 100% 归零的大致强平价。

    核心数学关系（穿透「只开了 5%」的视觉错觉）：
    - 在 `contract_leverage` 倍全仓下，拉动 `slider_pct%` 保证金滑块，
      开出的名义仓位 = `总本金 × (slider_pct / 100) × contract_leverage`。
      例如 100x 全仓下：**1% 滑块 = 1 倍全账户真实敞口；5% 滑块 = 5 倍全账户满仓杠杆！**
      50x 全仓下：**2% 滑块 = 1 倍全账户真实敞口；5% 滑块 = 2.5 倍全账户真实敞口。**
    - 全仓模式下，账户内剩余闲置 USDT 会全部参与扛单，直到总权益跌破维持保证金 (~0.5%) 强平。
    """
    eff_lev = max(0.1, float(slider_pct) * (max(1.0, float(contract_leverage)) / 100.0))
    wipeout_move_frac = max(0.004, (1.0 / eff_lev) - (CROSS_MAINT_MARGIN_PCT / 100.0) - 0.001)
    if side == "long":
        return round_px(max(0.0, entry_price * (1.0 - wipeout_move_frac)))
    return round_px(entry_price * (1.0 + wipeout_move_frac))


def build_quant_context_and_gate(
    runtime_dir: Path,
    symbol_raw: str,
    requested_side: str = "auto",  # "long" | "short" | "auto"
    mode: str = "new_trade",  # "new_trade" | "position_rescue"
    capital_usd: float = 1000.0,
    max_risk_pct: float = 2.0,
    habit_slider_pct: float = 5.0,
    position_entry_price: float | None = None,
    position_side: str = "long",
    position_slider_pct: float = 5.0,
    contract_leverage: float = 100.0,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    sym = normalize_symbol(symbol_raw)
    max_risk_pct = max(0.5, min(3.5, float(max_risk_pct)))
    capital_usd = max(50.0, float(capital_usd))
    habit_slider_pct = max(0.5, min(50.0, float(habit_slider_pct)))

    # Load live read-only snapshots from tmpfs
    eq_snap = read_snapshot(runtime_dir, "equities.json")
    opp_snap = read_snapshot(runtime_dir, "opportunities.json")
    whales_snap = read_snapshot(runtime_dir, "whales.json")
    tape_snap = read_snapshot(runtime_dir, "tape_pool.json")
    traders_snap = read_snapshot(runtime_dir, "traders.json")
    intel_snap = read_snapshot(runtime_dir, "intel.json")
    tt_snap = read_snapshot(runtime_dir, "timetable.json")
    predictions_snap = read_snapshot(runtime_dir, "predictions.json")
    event_study_snap = read_snapshot(runtime_dir, "event_study.json")
    calibration_snap = read_snapshot(runtime_dir, "calibration.json")
    myrisk_snap = read_snapshot(runtime_dir, "myrisk.json", max_age_sec=90.0)

    eq_items = {str(i.get("symbol", "")).upper(): i for i in (eq_snap.get("items") or [])}
    is_us_equity = sym in eq_items

    bars_15m: list[dict[str, float]] = []
    bars_1h: list[dict[str, float]] = []
    bars_4h: list[dict[str, float]] = []
    bars_1d: list[dict[str, float]] = []
    market_type = "us_equity" if is_us_equity else "crypto"
    data_source = "yahoo_finance" if is_us_equity else "binance"

    if is_us_equity:
        bars_15m = fetch_yahoo_klines(sym, "5d", "15m")
        bars_1h = fetch_yahoo_klines(sym, "60d", "1h")
        bars_1d = fetch_yahoo_klines(sym, "6mo", "1d")
        # Synthesize 4h from 1h if available
        for idx in range(0, len(bars_1h), 4):
            chunk = bars_1h[idx : idx + 4]
            if chunk:
                bars_4h.append(
                    {
                        "ts": chunk[0]["ts"],
                        "open": chunk[0]["open"],
                        "high": max(c["high"] for c in chunk),
                        "low": min(c["low"] for c in chunk),
                        "close": chunk[-1]["close"],
                        "volume": sum(c["volume"] for c in chunk),
                    }
                )
    else:
        bars_15m = fetch_binance_klines(sym, "15m", 96)
        bars_1h = fetch_binance_klines(sym, "1h", 140)
        bars_4h = fetch_binance_klines(sym, "4h", 90)
        bars_1d = fetch_binance_klines(sym, "1d", 90)
        if not bars_1h:
            bars_15m = fetch_hyperliquid_klines(sym, "15m", 36)
            bars_1h = fetch_hyperliquid_klines(sym, "1h", 160)
            bars_4h = fetch_hyperliquid_klines(sym, "4h", 360)
            bars_1d = fetch_hyperliquid_klines(sym, "1d", 24 * 60)
            if bars_1h:
                data_source = "hyperliquid"
        if not bars_1h:
            # Try Yahoo as final fallback if user typed an unknown US stock ticker (e.g. PLTR, BABA)
            yh_1h = fetch_yahoo_klines(sym, "60d", "1h")
            yh_1d = fetch_yahoo_klines(sym, "6mo", "1d")
            if yh_1h or yh_1d:
                market_type = "us_equity"
                data_source = "yahoo_finance"
                bars_15m = fetch_yahoo_klines(sym, "5d", "15m")
                bars_1h = yh_1h
                bars_1d = yh_1d

    # Fallback price from snapshots if live klines failed
    opp_coins = {str(c.get("symbol", "")).upper(): c for c in (opp_snap.get("coins") or [])}
    coin_card = opp_coins.get(sym)
    eq_card = eq_items.get(sym)

    price = (
        bars_15m[-1]["close"]
        if bars_15m
        else bars_1h[-1]["close"]
        if bars_1h
        else bars_1d[-1]["close"]
        if bars_1d
        else safe_float(coin_card.get("price") if coin_card else None)
        or safe_float(eq_card.get("price") if eq_card else None)
    )
    if not price or price <= 0:
        raise ValueError(f"无法获取标的 {sym} 的实时行情，请确认代码是否正确（如 BTC、ETH、SOL、HYPE、NVDA、ANT）。")

    closes_15m = [b["close"] for b in bars_15m]
    closes_1h = [b["close"] for b in bars_1h]
    closes_4h = [b["close"] for b in bars_4h]
    closes_1d = [b["close"] for b in bars_1d]

    atr_1h = calc_atr(bars_1h, 14) or (price * 0.015)
    atr_4h = calc_atr(bars_4h, 14) or (atr_1h * 2.0)
    atr_1h_pct = round((atr_1h / price) * 100.0, 2)

    ema20_1h = calc_ema(closes_1h, 20) or price
    sma50_1h = calc_sma(closes_1h, 50) or ema20_1h
    ema20_4h = calc_ema(closes_4h, 20) or price
    sma20_1d = calc_sma(closes_1d, 20) or (safe_float(eq_card.get("sma20")) if eq_card else price)
    sma50_1d = calc_sma(closes_1d, 50) or (safe_float(eq_card.get("sma50")) if eq_card else price)

    rsi_15m = calc_rsi(closes_15m, 14)
    rsi_1h = calc_rsi(closes_1h, 14)
    rsi_4h = calc_rsi(closes_4h, 14)
    rsi_1d = calc_rsi(closes_1d, 14) or (safe_float(eq_card.get("rsi14")) if eq_card else None)

    chg_24h = (
        round(((price / closes_1h[-25]) - 1.0) * 100.0, 2)
        if len(closes_1h) >= 25 and closes_1h[-25] > 0
        else round(((price / closes_1d[-2]) - 1.0) * 100.0, 2)
        if len(closes_1d) >= 2 and closes_1d[-2] > 0
        else safe_float(eq_card.get("change1dPct") if eq_card else None)
    )

    swings = find_swing_levels(bars_1h, bars_4h, price, atr_1h)

    # =========================================================================
    # 第一部分：汇总五大维度的底层原始信号（趋势、六维量化分、衍生品、链上巨鲸、宏观雷区）
    # =========================================================================
    # 1. 多周期均线共振统计（4 项投票：>=3 票看涨判为 bullish，>=3 票看跌判为 bearish，否则为震荡 mixed）
    bull_pts = 0
    bear_pts = 0
    if price > ema20_1h:       # 短线：现价站上 1H EMA20
        bull_pts += 1
    else:
        bear_pts += 1
    if ema20_1h > sma50_1h:    # 中短线：1H 均线呈多头排列
        bull_pts += 1
    else:
        bear_pts += 1
    if price > ema20_4h:       # 波段：现价站上 4H EMA20
        bull_pts += 1
    else:
        bear_pts += 1
    if sma20_1d and price > sma20_1d:  # 日线大方向：现价站上日线 20 日均线
        bull_pts += 1
    else:
        bear_pts += 1

    tech_bias = "bullish" if bull_pts >= 3 else "bearish" if bear_pts >= 3 else "mixed"

    # 2. Smart Money 六维综合评分（来自 opportunities.json）与 CoinGlass 衍生品指标
    sm_score = coin_card.get("score") if coin_card else None
    deriv = coin_card.get("derivatives") if coin_card else None

    # 3. Hyperliquid 链上 5 大巨鲸净敞口 + WS 实时大单流 + OKX 带单员持仓
    whale_consensus = next(
        (c for c in (whales_snap.get("consensus") or []) if str(c.get("coin", "")).upper() == sym),
        None,
    )
    whale_positions_for_sym: list[dict[str, Any]] = []
    for w in whales_snap.get("whales") or []:
        for p in w.get("positions") or []:
            p_coin = str(p.get("coin", "")).split(":")[-1].upper()
            if p_coin == sym:
                whale_positions_for_sym.append(
                    {
                        "alias": w.get("alias"),
                        "side": p.get("side"),
                        "notionalUsd": p.get("notionalUsd"),
                        "entryPx": p.get("entryPx"),
                        "leverage": p.get("leverage"),
                    }
                )
    tape_coin = next((t for t in (tape_snap.get("byCoin") or []) if str(t.get("coin", "")).upper() == sym), None)
    recent_tape_flows = [
        f for f in (tape_snap.get("whaleFlow") or []) if str(f.get("coin", "")).upper() == sym
    ][:8]
    trader_positions: list[dict[str, Any]] = []
    for tr in traders_snap.get("okxTraders") or []:
        for pos in tr.get("positions") or []:
            if str(pos.get("instId", "")).upper().startswith(f"{sym}-"):
                trader_positions.append(
                    {
                        "trader": tr.get("alias"),
                        "side": pos.get("side"),
                        "marginUsd": pos.get("marginUsd"),
                        "uplUsd": pos.get("uplUsd"),
                        "avgPx": pos.get("avgPx"),
                    }
                )

    # 4. 近 36h 相关快讯与未来 72h 宏观/财报事件日历（重点排查未来 4h 内是否有重磅雷区 imminent_landmine）
    now_ts = time.time()
    recent_intel = [
        it
        for it in (intel_snap.get("items") or [])
        if (sym in [str(s).upper() for s in (it.get("symbols") or [])] or it.get("urgent"))
        and (now_ts - (safe_float(it.get("ts"), 0.0) or 0.0)) <= 36 * 3600
    ][:6]
    urgent_recent = [it for it in recent_intel if it.get("urgent") and (now_ts - (safe_float(it.get("ts"), 0.0) or 0.0)) <= 12 * 3600]

    upcoming_catalysts: list[dict[str, Any]] = []
    for hl in tt_snap.get("upcomingHighlights") or []:
        syms_hl = [str(s).upper() for s in (hl.get("symbols") or [])]
        hours_away = safe_float(hl.get("hoursAway"), 999.0) or 999.0
        relevant = (
            hl.get("swimlane") == "macro"
            or sym in syms_hl
            or (market_type == "crypto" and any(x in syms_hl for x in ("BTC", "ETH")))
            or (market_type == "us_equity" and any(x in syms_hl for x in ("SPY", "QQQ")))
        )
        if relevant and -2.0 <= hours_away <= 72.0:
            upcoming_catalysts.append(hl)

    imminent_landmine = next(
        (
            c
            for c in upcoming_catalysts
            if c.get("severity") in ("critical", "high") and 0.0 <= (safe_float(c.get("hoursAway"), 999.0) or 999.0) <= 4.0
        ),
        None,
    )

    # 若用户在界面选了「客观判断方向 (auto)」，由多周期趋势 + Smart Money 评分 + 巨鲸倾向自动投票选出占优方向
    eval_side = requested_side.lower().strip()
    if eval_side not in ("long", "short"):
        net_dir_score = (bull_pts - bear_pts) * 12.0
        if sm_score and sm_score.get("total"):
            s_val = float(sm_score["total"]) - 50.0
            net_dir_score += s_val if str(sm_score.get("direction")).lower() == "long" else -s_val
        if whale_consensus:
            if whale_consensus.get("bias") == "long":
                net_dir_score += 15.0
            elif whale_consensus.get("bias") == "short":
                net_dir_score -= 15.0
        eval_side = "long" if net_dir_score >= 0 else "short"

    # =========================================================================
    # 第二部分：针对待评估方向 (eval_side) 计算「五维因子红绿灯」与「多维共振分 (0~100)」
    # 初始基准分为 50 分（中性）；顺向共振加分，逆向冲突扣分。最终低于 42 分将触发硬性禁开拦截。
    # =========================================================================
    factors: list[dict[str, str]] = []
    alignment_points = 50  # 0..100 多维共振综合得分（起始 50 分）

    # 【维度 1】多周期趋势与短线 RSI 是否过热（顺势 +18 分；顺势但 15m 超买/超卖降为 +8 分；逆大势扣 -20 分）
    if (eval_side == "long" and tech_bias == "bullish") or (eval_side == "short" and tech_bias == "bearish"):
        overext = (eval_side == "long" and (rsi_15m or 50) >= 74) or (eval_side == "short" and (rsi_15m or 50) <= 26)
        if overext:
            factors.append(
                {
                    "key": "trend",
                    "label": "多周期趋势与动量",
                    "status": "amber",
                    "detail": f"大级别顺势 ({tech_bias.upper()})，但 15m RSI={rsi_15m} 短线过热，忌现价追单",
                }
            )
            alignment_points += 8
        else:
            factors.append(
                {
                    "key": "trend",
                    "label": "多周期趋势与动量",
                    "status": "green",
                    "detail": f"1H/4H/1D 多周期方向一致 ({tech_bias.upper()}) · 1H RSI={rsi_1h if rsi_1h is not None else '—'} · 1H ATR={atr_1h_pct}%",
                }
            )
            alignment_points += 18
    elif tech_bias == "mixed":
        factors.append(
            {
                "key": "trend",
                "label": "多周期趋势与动量",
                "status": "amber",
                "detail": f"多周期均线交织震荡 · 1H RSI={rsi_1h if rsi_1h is not None else '—'} · 1H ATR={atr_1h_pct}%",
            }
        )
    else:
        factors.append(
            {
                "key": "trend",
                "label": "多周期趋势与动量",
                "status": "red",
                "detail": f"逆大级别趋势（当前技术面 {tech_bias.upper()}，你试图做{'多' if eval_side == 'long' else '空'}）",
            }
        )
        alignment_points -= 20

    # 【维度 2】Smart Money 六维量化评分（币圈同向 >=68 分加 +16，反向 >=65 分扣 -18；美股看 20D 相对大盘 SPY 强弱）
    if market_type == "crypto":
        if sm_score and sm_score.get("total") is not None:
            sc_total = float(sm_score["total"])
            sc_dir = str(sm_score.get("direction", "")).lower()
            same_dir = sc_dir == eval_side
            if same_dir and sc_total >= 68:
                factors.append(
                    {
                        "key": "quant_score",
                        "label": "Smart Money 六维评分",
                        "status": "green",
                        "detail": f"同向 {sc_dir.upper()} · 总分 {sc_total:.1f} ({sm_score.get('verdict')})",
                    }
                )
                alignment_points += 16
            elif not same_dir and sc_total >= 65:
                factors.append(
                    {
                        "key": "quant_score",
                        "label": "Smart Money 六维评分",
                        "status": "red",
                        "detail": f"与六维高分方向相反（模型倾向 {sc_dir.upper()} {sc_total:.1f} 分）",
                    }
                )
                alignment_points -= 18
            else:
                factors.append(
                    {
                        "key": "quant_score",
                        "label": "Smart Money 六维评分",
                        "status": "amber",
                        "detail": f"评分中性 {sc_total:.1f} ({sc_dir.upper()} · {sm_score.get('verdict')})",
                    }
                )
        else:
            factors.append(
                {
                    "key": "quant_score",
                    "label": "Smart Money 六维评分",
                    "status": "amber",
                    "detail": f"{sym} 不在 8 大核心衍生品池，仅依据多周期 K 线与全市场情绪评估",
                }
            )
    else:
        rs_spy = safe_float(eq_card.get("rsVsSpy20dPct")) if eq_card else None
        corr_btc = safe_float(eq_card.get("corrBtc30d")) if eq_card else None
        if rs_spy is not None:
            good_rs = (eval_side == "long" and rs_spy >= 1.5) or (eval_side == "short" and rs_spy <= -1.5)
            bad_rs = (eval_side == "long" and rs_spy <= -3.0) or (eval_side == "short" and rs_spy >= 3.0)
            factors.append(
                {
                    "key": "quant_score",
                    "label": "美股相对强弱 & BTC 联动",
                    "status": "green" if good_rs else "red" if bad_rs else "amber",
                    "detail": f"20D 相对 SPY 强弱 {rs_spy:+.2f}% · 30D BTC 相关性 {corr_btc if corr_btc is not None else '—'}",
                }
            )
            alignment_points += 12 if good_rs else (-12 if bad_rs else 0)

    # 【维度 3】衍生品资金费率拥挤度与 CVD 主动买卖净差（费率极端拥挤防逼空/多杀多扣 -10；CVD 主动资金同向加 +10）
    if deriv:
        fb = safe_float(deriv.get("fundingBinance"), 0.0) or 0.0
        cvd_d = safe_float(deriv.get("cvdDelta"), 0.0) or 0.0
        oi_u = safe_float(deriv.get("oiUsd"), 0.0) or 0.0
        crowded_against = (eval_side == "long" and fb > 0.03) or (eval_side == "short" and fb < -0.025)
        cvd_aligned = (eval_side == "long" and cvd_d > 0) or (eval_side == "short" and cvd_d < 0)
        if crowded_against:
            factors.append(
                {
                    "key": "derivatives",
                    "label": "衍生品费率 / CVD / OI",
                    "status": "red",
                    "detail": f"资金费率拥挤 ({fb:+.4f}%) · CVD净差 {cvd_d:+,.0f} · OI ${oi_u/1e8:.2f}亿",
                }
            )
            alignment_points -= 10
        elif cvd_aligned:
            factors.append(
                {
                    "key": "derivatives",
                    "label": "衍生品费率 / CVD / OI",
                    "status": "green",
                    "detail": f"主动资金同向 (CVD {cvd_d:+,.0f}) · 费率健康 ({fb:+.4f}%) · OI ${oi_u/1e8:.2f}亿",
                }
            )
            alignment_points += 10
        else:
            factors.append(
                {
                    "key": "derivatives",
                    "label": "衍生品费率 / CVD / OI",
                    "status": "amber",
                    "detail": f"主动买卖分歧 (CVD {cvd_d:+,.0f}) · 费率 {fb:+.4f}% · OI ${oi_u/1e8:.2f}亿",
                }
            )
    else:
        vol20 = safe_float(eq_card.get("volatility20dPct")) if eq_card else None
        vr = safe_float(eq_card.get("volumeRatio20d")) if eq_card else None
        factors.append(
            {
                "key": "derivatives",
                "label": "波动率与量能结构",
                "status": "amber",
                "detail": f"1H ATR 波动 {atr_1h_pct}%" + (f" · 20D年化波动 {vol20}% · 量比 {vr}x" if vol20 else ""),
            }
        )

    # 【维度 4】Hyperliquid 链上巨鲸净多空共识（与巨鲸主仓同向加 +14 分，与巨鲸主仓对着干扣 -15 分）
    if whale_consensus:
        wb = str(whale_consensus.get("bias"))
        l_usd = safe_float(whale_consensus.get("longNotionalUsd"), 0.0) or 0.0
        s_usd = safe_float(whale_consensus.get("shortNotionalUsd"), 0.0) or 0.0
        if wb == eval_side:
            factors.append(
                {
                    "key": "whales",
                    "label": "链上巨鲸 & 带单员",
                    "status": "green",
                    "detail": f"HL 巨鲸同向偏{'多' if wb == 'long' else '空'}（多 ${l_usd/1e6:.2f}M / 空 ${s_usd/1e6:.2f}M）",
                }
            )
            alignment_points += 14
        elif wb in ("long", "short") and wb != eval_side:
            factors.append(
                {
                    "key": "whales",
                    "label": "链上巨鲸 & 带单员",
                    "status": "red",
                    "detail": f"逆巨鲸主仓位（巨鲸当前偏{'多' if wb == 'long' else '空'}：多 ${l_usd/1e6:.2f}M / 空 ${s_usd/1e6:.2f}M）",
                }
            )
            alignment_points -= 15
        else:
            factors.append(
                {
                    "key": "whales",
                    "label": "链上巨鲸 & 带单员",
                    "status": "amber",
                    "detail": f"巨鲸多空分歧（多 ${l_usd/1e6:.2f}M / 空 ${s_usd/1e6:.2f}M）",
                }
            )
    else:
        factors.append(
            {
                "key": "whales",
                "label": "链上巨鲸 & 聪明钱",
                "status": "amber",
                "detail": "当前 5 大跟踪巨鲸在该标的上无显著 ≥$100K 集中敞口",
            }
        )

    # 【维度 5】未来 4 小时重磅宏观/财报雷区与突发紧急快讯（4h 内高危事件直接扣 -30 分并触发禁开红线）
    if imminent_landmine:
        factors.append(
            {
                "key": "catalyst",
                "label": "宏观 / 财报 / 快讯雷区",
                "status": "red",
                "detail": f"高危雷区：{imminent_landmine.get('title')} 仅剩 {imminent_landmine.get('hoursAway')}h，双向插针风险极高",
            }
        )
        alignment_points -= 30
    elif urgent_recent:
        factors.append(
            {
                "key": "catalyst",
                "label": "宏观 / 财报 / 快讯雷区",
                "status": "amber",
                "detail": f"近 12h 有 {len(urgent_recent)} 条紧急链上快讯，注意突发波动放大",
            }
        )
        alignment_points -= 8
    elif upcoming_catalysts:
        nxt = upcoming_catalysts[0]
        factors.append(
            {
                "key": "catalyst",
                "label": "宏观 / 财报 / 快讯雷区",
                "status": "green",
                "detail": f"未来 4h 无重磅雷区（下一事件：{nxt.get('title')} 约 {nxt.get('hoursAway')}h 后）",
            }
        )
        alignment_points += 5
    else:
        factors.append(
            {
                "key": "catalyst",
                "label": "宏观 / 财报 / 快讯雷区",
                "status": "green",
                "detail": "近期无重磅宏观或突发黑天鹅雷区",
            }
        )
        alignment_points += 5

    alignment_score = max(0, min(100, int(round(alignment_points))))

    # =========================================================================
    # 第三部分：基于支撑/阻力与 ATR 推导精确挂单区间、硬止损 (SL)、分批止盈 (TP1/TP2) 与盈亏比 (R:R)
    # =========================================================================
    s1, s2, r1, r2 = swings["s1"], swings["s2"], swings["r1"], swings["r2"]

    if eval_side == "long":
        # 做多理想回踩接单区：贴近下方第一支撑 S1 或 1H EMA20 附近，避免半山腰追高
        pullback_anchor = max(s1, min(price - 0.25 * atr_1h, ema20_1h))
        entry_zone_low = round_px(min(pullback_anchor, s1 + 0.2 * atr_1h))
        entry_zone_high = round_px(max(pullback_anchor, s1 + 0.35 * atr_1h))
        limit_entry = round_px((entry_zone_low + entry_zone_high) / 2.0)
        # 做多结构证伪硬止损：设在支撑 S1 下方留出 0.4*ATR 缓冲，且距入场价至少留足 max(0.65%, 0.85*ATR) 防插针扫损
        raw_sl = min(s1 - 0.4 * atr_1h, limit_entry - 0.95 * atr_1h)
        min_sl_gap = max(0.0065 * price, 0.85 * atr_1h)
        sl_for_market = round_px(min(raw_sl, price - min_sl_gap))
        sl_for_limit = round_px(min(raw_sl, limit_entry - min_sl_gap * 0.85))
        # 分批止盈目标：TP1 看第一阻力 R1（建议平半仓并将止损推到开仓保本价），TP2 看第二阻力 R2
        tp1 = round_px(max(r1, price + 1.4 * atr_1h))
        tp2 = round_px(max(r2, tp1 + 1.5 * atr_1h))

        # 综合盈亏比 R:R 计算：按「TP1 平 50% 仓位 + TP2 平剩余 50% 仓位」的加权潜在收益 ÷ 止损风险距离

        risk_mkt = max(1e-9, price - sl_for_market)
        reward1_mkt = max(0.0, tp1 - price)
        reward2_mkt = max(0.0, tp2 - price)
        rr_market = round((0.5 * reward1_mkt + 0.5 * reward2_mkt) / risk_mkt, 2)

        risk_lim = max(1e-9, limit_entry - sl_for_limit)
        reward1_lim = max(0.0, tp1 - limit_entry)
        reward2_lim = max(0.0, tp2 - limit_entry)
        rr_limit = round((0.5 * reward1_lim + 0.5 * reward2_lim) / risk_lim, 2)
    else:
        pullback_anchor = min(r1, max(price + 0.25 * atr_1h, ema20_1h))
        entry_zone_low = round_px(min(pullback_anchor, r1 - 0.35 * atr_1h))
        entry_zone_high = round_px(max(pullback_anchor, r1 - 0.2 * atr_1h))
        limit_entry = round_px((entry_zone_low + entry_zone_high) / 2.0)
        raw_sl = max(r1 + 0.4 * atr_1h, limit_entry + 0.95 * atr_1h)
        min_sl_gap = max(0.0065 * price, 0.85 * atr_1h)
        sl_for_market = round_px(max(raw_sl, price + min_sl_gap))
        sl_for_limit = round_px(max(raw_sl, limit_entry + min_sl_gap * 0.85))
        tp1 = round_px(min(s1, price - 1.4 * atr_1h))
        tp2 = round_px(min(s2, tp1 - 1.5 * atr_1h))

        risk_mkt = max(1e-9, sl_for_market - price)
        reward1_mkt = max(0.0, price - tp1)
        reward2_mkt = max(0.0, price - tp2)
        rr_market = round((0.5 * reward1_mkt + 0.5 * reward2_mkt) / risk_mkt, 2)

        risk_lim = max(1e-9, sl_for_limit - limit_entry)
        reward1_lim = max(0.0, limit_entry - tp1)
        reward2_lim = max(0.0, limit_entry - tp2)
        rr_limit = round((0.5 * reward1_lim + 0.5 * reward2_lim) / risk_lim, 2)

    # =========================================================================
    # 第四部分：硬风控一票否决（仅针对标的本身的盘面、盈亏比与宏观雷区，不因已有持仓而屏蔽盘面推算！）
    #   - NO_TRADE     ：盘面触碰硬红线（4h雷区 / 严重逆势 / 盈亏比过低），严禁开新仓
    #   - LIMIT_ONLY   ：大方向可做，但当前短线过热或现价盈亏比不足，严禁现价追单，仅限挂单等待
    #   - ALLOW_MARKET ：趋势、盈亏比与外部雷区全部通过，允许按安全滑块上限入场并同步挂硬止损
    # =========================================================================
    veto_reasons: list[str] = []
    account_warnings: list[str] = []
    okx_summary = myrisk_snap.get("summary") if isinstance(myrisk_snap, dict) else None
    okx_positions_all = (myrisk_snap.get("positions") or []) if isinstance(myrisk_snap, dict) else []
    matched_okx_pos = next(
        (p for p in okx_positions_all if str(p.get("symbol", "")).upper() == sym),
        None,
    )
    cur_eff_lev = (
        safe_float(okx_summary.get("effectiveAccountLeverage"), 0.0) or 0.0
        if isinstance(okx_summary, dict)
        else 0.0
    )
    naked_cnt = int(okx_summary.get("nakedWithoutStopCount") or 0) if isinstance(okx_summary, dict) else 0

    if matched_okx_pos:
        mp_lev = safe_float(matched_okx_pos.get("leverage"), contract_leverage) or contract_leverage
        mp_mgn = safe_float(matched_okx_pos.get("marginUsd"), 0.0) or 0.0
        mp_eq = safe_float((myrisk_snap.get("account") or {}).get("totalEquityUsd"), capital_usd) or capital_usd
        mp_slider_pct = round((mp_mgn / max(1.0, mp_eq)) * 100.0, 2) if mp_mgn > 0 else (safe_float(matched_okx_pos.get("equivSlider100xPct"), 0.0) or 0.0)
        sl_txt = (
            f"已全额挂止损 {'/'.join(str(x) for x in (matched_okx_pos.get('stopLossPrices') or []))}"
            if matched_okx_pos.get("hasStopLossOrder")
            else f"⚠️ 止损未全覆盖 ({matched_okx_pos.get('stopLossState', 'none')})"
        )
        account_warnings.append(
            f"OKX 实盘当前已持有 {sym} {'多单 LONG' if matched_okx_pos.get('side') == 'long' else '空单 SHORT'}："
            f"合约设置 {mp_lev:g}x {str(matched_okx_pos.get('marginMode', 'cross')).upper()} · "
            f"保证金 ${mp_mgn:.2f}（约 {mp_slider_pct}% 保证金滑块，名义仓位 ${matched_okx_pos.get('notionalUsd')} = {matched_okx_pos.get('equivSlider100xPct')}x 全账户本金）· "
            f"开仓均价 ${matched_okx_pos.get('entryPrice')} · {sl_txt}"
        )
    if naked_cnt > 0:
        account_warnings.append(f"⚠️ 你的 OKX 实盘当前有 {naked_cnt} 笔持仓未全额挂平仓止损，请优先补齐止损。")
    if cur_eff_lev >= 3.0:
        account_warnings.append(
            f"⚠️ 你的 OKX 实盘总名义敞口已达本金的 {cur_eff_lev}x（建议安全上限 ≤3.0x）：可正常参考下方盘面结论管理现有持仓，但严禁继续加仓叠码。"
        )

    # 注入三大实证情报块（事件研究、在线因子校准、个人虚拟复盘账本），并将关键实证告警并入 accountWarnings（不破坏原有 verdict / sizing100xCross 契约）
    event_study_ctx = build_event_study_context(tt_snap, event_study_snap, sym, market_type)
    calibration_ctx = build_calibration_context(calibration_snap, sym)
    personal_journal_ctx = build_personal_journal_context(data_dir, sym)

    if market_type == "crypto" and calibration_ctx.get("scoreInverted") and calibration_ctx.get("scoreInversionWarning"):
        neg_dims = calibration_ctx.get("negativeIcDimensions") or []
        neg_str = "、".join(f"{d['dimension']}(IC {d['onlineIc']:+.3f})" for d in neg_dims[:3] if d.get("onlineIc") is not None)
        sm_tot = safe_float(sm_score.get("total")) if isinstance(sm_score, dict) else None
        suffix = f"（负 IC 维度：{neg_str}）" if neg_str else ""
        if sm_tot is not None and sm_tot >= 65.0:
            account_warnings.append(
                f"⚠️ 实证校准警示：{calibration_ctx['scoreInversionWarning']} 当前 {sym} 原始分 {sm_tot:.1f}{suffix}，请以正 IC 因子为准。"
            )
        else:
            account_warnings.append(f"⚠️ 实证校准警示：{calibration_ctx['scoreInversionWarning']}{suffix}")

    high_vol_upcoming = next(
        (
            c
            for c in (event_study_ctx.get("matchedCatalysts") or [])
            if c.get("timing") == "upcoming"
            and c.get("isCalibrated")
            and c.get("hoursAway") is not None
            and 0.0 <= float(c["hoursAway"]) <= 24.0
            and c.get("volAmpRatio") is not None
            and float(c["volAmpRatio"]) >= 1.5
        ),
        None,
    )
    if high_vol_upcoming:
        mfe_s = f"{high_vol_upcoming['mfe24hAvgPct']:+.2f}%" if high_vol_upcoming.get("mfe24hAvgPct") is not None else "—"
        mae_s = f"{high_vol_upcoming['mae24hAvgPct']:+.2f}%" if high_vol_upcoming.get("mae24hAvgPct") is not None else "—"
        account_warnings.append(
            f"⚠️ 事件实证波动警示：未来 {high_vol_upcoming['hoursAway']}h 内「{high_vol_upcoming['title']}」"
            f"({high_vol_upcoming['categoryLabel']}, n={high_vol_upcoming['sampleCount']}) 历史波动放大 {high_vol_upcoming['volAmpRatio']:.2f}x"
            f"（24h 均 MFE {mfe_s} / MAE {mae_s}），务必防插针扫损。"
        )

    j_sym = personal_journal_ctx.get("symbolStats") or {}
    if int(j_sym.get("lowRrLossCount") or 0) >= 2:
        wr_s = f"{j_sym['winRatePct']}%" if j_sym.get("winRatePct") is not None else "—"
        ar_s = f"{j_sym['avgRealizedR']:+.2f}R" if j_sym.get("avgRealizedR") is not None else "—"
        account_warnings.append(
            f"⚠️ 个人复盘红线警示：你在 {sym} 已有 {j_sym['lowRrLossCount']} 笔低盈亏比 (R:R<1.2) 亏损记录"
            f"（{sym} 历史胜率 {wr_s} · 均R {ar_s}），严禁重蹈低 R:R 出手覆辙！"
        )
    elif int(j_sym.get("closedTrades") or 0) >= 3 and j_sym.get("avgRealizedR") is not None and float(j_sym["avgRealizedR"]) < 0.0:
        wr_s = f"{j_sym['winRatePct']}%" if j_sym.get("winRatePct") is not None else "—"
        account_warnings.append(
            f"⚠️ 个人复盘警示：你在 {sym} 近 {j_sym['closedTrades']} 笔已平仓复盘胜率 {wr_s}、平均 {j_sym['avgRealizedR']:+.2f}R，请对照个人历史教训控制仓位。"
        )
    elif int(personal_journal_ctx.get("lowRrLossCount") or 0) >= 2:
        account_warnings.append(
            f"⚠️ 个人账本纪律警示：虚拟账本累计 {personal_journal_ctx['lowRrCount']} 笔低盈亏比单（其中 {personal_journal_ctx['lowRrLossCount']} 笔已亏损平仓），务必严守 R:R ≥ 2.0 红线。"
        )

    if imminent_landmine:
        veto_reasons.append(f"距离高危事件「{imminent_landmine.get('title')}」仅 {imminent_landmine.get('hoursAway')} 小时（<4h 禁开新仓红线）")
    if alignment_score < 42:
        veto_reasons.append(f"多维因子共振得分仅 {alignment_score}/100，当前试图逆趋势/逆聪明钱强行做{'多' if eval_side == 'long' else '空'}")
    if rr_market < 1.8 and rr_limit < 2.0:
        veto_reasons.append(f"上方/下方空间受阻，现价盈亏比 ({rr_market}) 与挂单盈亏比 ({rr_limit}) 均低于 2.0 红线")

    # 防追单检测：虽然大方向没触发禁开，但如果 15m RSI 过热、价格远离 1H EMA20 超过 1.1*ATR、或现价盈亏比 < 2.0，则禁止市价追单
    chase_blocked = (
        (eval_side == "long" and ((rsi_15m or 50) >= 72 or price > ema20_1h + 1.1 * atr_1h))
        or (eval_side == "short" and ((rsi_15m or 50) <= 28 or price < ema20_1h - 1.1 * atr_1h))
        or rr_market < 2.0
    )

    if mode == "new_trade":
        if veto_reasons:
            verdict = "NO_TRADE"
            verdict_label = "硬性拦截 · 禁止开仓 (NO-TRADE)"
            verdict_tone = "bad"
            active_entry = limit_entry
            active_sl = sl_for_limit
            active_rr = rr_limit
            can_market_enter = False
        elif chase_blocked:
            verdict = "LIMIT_ONLY"
            verdict_label = f"严禁现价追{'多' if eval_side == 'long' else '空'} · 仅限回踩挂单"
            verdict_tone = "warn"
            active_entry = limit_entry
            active_sl = sl_for_limit
            active_rr = rr_limit
            can_market_enter = False
        else:
            verdict = "ALLOW_MARKET"
            verdict_label = f"允许入场做{'多' if eval_side == 'long' else '空'}（必须同步挂硬止损）"
            verdict_tone = "good"
            active_entry = round_px(price)
            active_sl = sl_for_market
            active_rr = rr_market
            can_market_enter = True
    else:
        # 已持仓急救模式 ("position_rescue" — 专治浮亏死撑扛单)：
        # 只要关键结构位 S1/R1 已被击穿、账户浮亏超过单笔红线 1.5 倍、或距全仓强平价 <= 6%，立即下达砍仓止损指令！
        p_side = position_side.lower().strip() if position_side.lower().strip() in ("long", "short") else eval_side
        eval_side = p_side
        p_entry = float(position_entry_price) if position_entry_price and position_entry_price > 0 else price
        p_slider = max(0.2, float(position_slider_pct))
        c_lev_rescue = 1.0 if market_type == "us_equity" else max(1.0, min(125.0, float(contract_leverage)))
        p_eff_lev = round(p_slider * (c_lev_rescue / 100.0), 2)
        price_move_pct = ((price - p_entry) / p_entry) * 100.0 * (1.0 if p_side == "long" else -1.0)
        account_pnl_pct = round(price_move_pct * p_eff_lev, 2)
        account_pnl_usd = round(capital_usd * (account_pnl_pct / 100.0), 2)
        liq_px = compute_cross_100x_liq_price(p_entry, p_side, p_slider, c_lev_rescue)
        dist_to_liq_pct = round(abs(price - liq_px) / price * 100.0, 2)

        structure_broken = (p_side == "long" and price < s1 - 0.15 * atr_1h) or (p_side == "short" and price > r1 + 0.15 * atr_1h)
        over_loss_redline = account_pnl_pct <= -(max_risk_pct * 1.5)

        active_entry = round_px(p_entry)
        active_sl = round_px(s1 - 0.3 * atr_1h) if p_side == "long" else round_px(r1 + 0.3 * atr_1h)
        active_rr = rr_market
        can_market_enter = False

        if structure_broken or over_loss_redline or dist_to_liq_pct <= 6.0:
            verdict = "RESCUE_CUT_NOW"
            verdict_label = "立即市价止损 / 大幅砍仓（严禁死撑补仓！）"
            verdict_tone = "bad"
            if structure_broken:
                veto_reasons.append(f"关键结构位 {'支撑 S1 ' + str(s1) if p_side == 'long' else '阻力 R1 ' + str(r1)} 已被跌破/突破，死撑逻辑已失效")
            if over_loss_redline:
                veto_reasons.append(f"当前浮亏已伤及全账户 {account_pnl_pct:+.2f}% (${account_pnl_usd:+.2f})，超过单笔红线，严禁继续扛单")
            if dist_to_liq_pct <= 6.0:
                veto_reasons.append(f"距离全账户归零强平价 ${liq_px} 仅剩 {dist_to_liq_pct}%，处于极度高危爆仓边缘！")
        elif account_pnl_pct < 0 or p_eff_lev > 3.0:
            verdict = "RESCUE_REDUCE"
            verdict_label = "趁反抽减仓降险 + 立刻补挂硬止损"
            verdict_tone = "warn"
            veto_reasons.append(f"当前 {c_lev_rescue:g}x 全仓拉了 {p_slider}% 滑块（实质 {p_eff_lev:.2f}x 全账户杠杆），建议压回 ≤3.0x 安全敞口并守住硬止损 ${active_sl}")
        else:
            verdict = "RESCUE_HOLD_WITH_SL"
            verdict_label = "浮盈/结构完好 · 立刻上移保本止损持有"
            verdict_tone = "good"

    # =========================================================================
    # 第五部分：全仓「以损定仓」安全滑块测算 vs 习惯 5% 滑块风险对比
    # 关键改进：即使盘面 verdict == NO_TRADE 或实盘已有持仓，也照常推算理论安全滑块与真实杠杆，绝不归零隐藏！
    # =========================================================================
    # 若实盘正持有该标的且用户未手动改过杠杆，自动对齐实盘合约倍数（如 100x / 50x）
    effective_contract_lev = (
        1.0
        if market_type == "us_equity"
        else max(
            1.0,
            min(
                125.0,
                float(matched_okx_pos.get("leverage") or contract_leverage)
                if (matched_okx_pos and float(contract_leverage) == 100.0)
                else float(contract_leverage),
            ),
        )
    )
    stop_dist_pct = round(abs(active_entry - active_sl) / max(1e-9, active_entry) * 100.0, 2)
    effective_loss_per_1x_pct = stop_dist_pct + ROUND_TRIP_FEE_PCT
    raw_safe_eff_lev = max_risk_pct / max(0.25, effective_loss_per_1x_pct)
    hard_cap_eff_lev = 1.0 if market_type == "us_equity" else 3.0
    safe_eff_lev = round(max(0.1, min(hard_cap_eff_lev, raw_safe_eff_lev)), 2)
    safe_slider_pct = round(min(100.0, safe_eff_lev * (100.0 / effective_contract_lev)), 2)

    safe_notional_usd = round(capital_usd * safe_eff_lev, 2)
    safe_margin_usd = round(safe_notional_usd / effective_contract_lev, 2)
    safe_stop_loss_account_pct = round(safe_eff_lev * effective_loss_per_1x_pct, 2)
    safe_stop_loss_usd = round(capital_usd * (safe_stop_loss_account_pct / 100.0), 2)
    safe_liq_price = compute_cross_100x_liq_price(active_entry, eval_side, safe_slider_pct, effective_contract_lev)

    # 对照组：假如仍按以前习惯直接拉 habit_slider_pct% (5%) 滑块，在该合约倍数下的真实敞口、止损亏损与全仓归零强平价
    habit_eff_lev = round(habit_slider_pct * (effective_contract_lev / 100.0), 2)
    habit_notional_usd = round(capital_usd * habit_eff_lev, 2)
    habit_stop_loss_account_pct = round(habit_eff_lev * effective_loss_per_1x_pct, 2)
    habit_stop_loss_usd = round(capital_usd * (habit_stop_loss_account_pct / 100.0), 2)
    habit_liq_price = compute_cross_100x_liq_price(active_entry, eval_side, habit_slider_pct, effective_contract_lev)

    position_rescue_info = None
    if mode == "position_rescue":
        p_entry_val = float(position_entry_price) if position_entry_price and position_entry_price > 0 else price
        p_eff = round(position_slider_pct * (effective_contract_lev / 100.0), 2)
        p_move = ((price - p_entry_val) / p_entry_val) * 100.0 * (1.0 if eval_side == "long" else -1.0)
        acct_pnl_pct = round(p_move * p_eff, 2)
        liq_now = compute_cross_100x_liq_price(p_entry_val, eval_side, position_slider_pct, effective_contract_lev)
        position_rescue_info = {
            "side": eval_side,
            "contractLeverage": effective_contract_lev,
            "entryPrice": round_px(p_entry_val),
            "slider100xPct": position_slider_pct,
            "effectiveLeverage": p_eff,
            "priceMovePct": round(p_move, 2),
            "accountPnlPct": acct_pnl_pct,
            "accountPnlUsd": round(capital_usd * (acct_pnl_pct / 100.0), 2),
            "crossLiqPrice": liq_now,
            "distanceToLiqPct": round(abs(price - liq_now) / price * 100.0, 2),
        }

    active_predictions: list[dict[str, Any]] = []
    for pr in (predictions_snap.get("items") or []):
        if str(pr.get("coin", "")).upper() != sym or pr.get("status") not in ("active", "pending_due"):
            continue
        p_anc = safe_float(pr.get("anchor"), 0.0) or 0.0
        p_inv = safe_float(pr.get("invalidatePx"), 0.0) or 0.0
        p_dir = str(pr.get("expectDir") or "long").lower()
        inv_breached = bool(p_inv > 0 and ((price <= p_inv) if p_dir == "long" else (price >= p_inv)))
        active_predictions.append(
            {
                "id": pr.get("id"),
                "coin": sym,
                "expectDir": p_dir,
                "anchor": p_anc,
                "anchorSrc": pr.get("anchorSrc") or "",
                "constraintTxt": pr.get("constraintTxt") or "",
                "expectPx": pr.get("expectPx"),
                "invalidatePx": p_inv if p_inv > 0 else None,
                "invalidateCond": pr.get("invalidateCond") or "",
                "expectedReaction": pr.get("expectedReaction") or "",
                "windowEndAt": pr.get("windowEndAt"),
                "hoursRemaining": pr.get("hoursRemaining"),
                "distToAnchorPct": round((price - p_anc) / p_anc * 100.0, 2) if p_anc > 0 else None,
                "invalidateBreachedNow": inv_breached,
                "note": pr.get("note") or "",
            }
        )

    return {
        "asOf": iso_now(),
        "symbol": sym,
        "marketType": market_type,
        "dataSource": data_source,
        "mode": mode,
        "requestedSide": requested_side,
        "evaluatedSide": eval_side,
        "price": round_px(price),
        "change24hPct": chg_24h,
        "alignmentScore": alignment_score,
        "verdict": verdict,
        "verdictLabel": verdict_label,
        "verdictTone": verdict_tone,
        "canMarketEnter": can_market_enter,
        "vetoReasons": veto_reasons,
        "accountWarnings": account_warnings,
        "matchedOkxPosition": matched_okx_pos,
        "activePredictions": active_predictions,
        "eventStudyContext": event_study_ctx,
        "calibrationContext": calibration_ctx,
        "personalJournalContext": personal_journal_ctx,
        "levels": {
            "currentPrice": round_px(price),
            "recommendedEntry": active_entry,
            "limitEntryZone": [entry_zone_low, entry_zone_high],
            "hardStopLoss": active_sl,
            "stopDistancePct": stop_dist_pct,
            "tp1": tp1,
            "tp2": tp2,
            "rrAtMarket": rr_market,
            "rrAtLimit": rr_limit,
            "activeRr": active_rr,
            "s1": s1,
            "s2": s2,
            "r1": r1,
            "r2": r2,
        },
        "sizing100xCross": {
            "contractLeverage": effective_contract_lev,
            "tradeAllowed": verdict != "NO_TRADE",
            "capitalUsd": capital_usd,
            "maxRiskBudgetPct": max_risk_pct,
            "safeSliderPct": safe_slider_pct,
            "safeMarginUsd": safe_margin_usd,
            "safeEffectiveLeverage": safe_eff_lev,
            "safeNotionalUsd": safe_notional_usd,
            "safeStopAccountLossPct": safe_stop_loss_account_pct,
            "safeStopAccountLossUsd": safe_stop_loss_usd,
            "safeCrossLiqPrice": safe_liq_price,
            "habitSliderPct": habit_slider_pct,
            "habitEffectiveLeverage": habit_eff_lev,
            "habitNotionalUsd": habit_notional_usd,
            "habitStopAccountLossPct": habit_stop_loss_account_pct,
            "habitStopAccountLossUsd": habit_stop_loss_usd,
            "habitCrossLiqPrice": habit_liq_price,
        },
        "positionRescue": position_rescue_info,
        "technicals": {
            "atr1h": round_px(atr_1h),
            "atr1hPct": atr_1h_pct,
            "atr4h": round_px(atr_4h),
            "ema20_1h": round_px(ema20_1h),
            "sma50_1h": round_px(sma50_1h),
            "ema20_4h": round_px(ema20_4h),
            "sma20_1d": round_px(sma20_1d),
            "sma50_1d": round_px(sma50_1d),
            "rsi15m": rsi_15m,
            "rsi1h": rsi_1h,
            "rsi4h": rsi_4h,
            "rsi1d": rsi_1d,
            "techBias": tech_bias,
        },
        "factors": factors,
        "rawEvidence": {
            "smartMoneyScore": sm_score,
            "derivatives": deriv,
            "whaleConsensus": whale_consensus,
            "whalePositions": whale_positions_for_sym[:5],
            "tapeStats": tape_coin,
            "recentWhaleFlows": recent_tape_flows[:5],
            "copyTraders": trader_positions[:5],
            "recentIntel": [
                {"source": i.get("source"), "time": i.get("time"), "urgent": i.get("urgent"), "text": str(i.get("text", ""))[:140]}
                for i in recent_intel[:4]
            ],
            "upcomingCatalysts": upcoming_catalysts[:4],
            "okxLiveAccount": myrisk_snap.get("account") if isinstance(myrisk_snap, dict) else None,
            "okxLivePositions": (myrisk_snap.get("positions") or [])[:6] if isinstance(myrisk_snap, dict) else [],
            "activeInstitutionalPredictions": active_predictions,
        },
    }
