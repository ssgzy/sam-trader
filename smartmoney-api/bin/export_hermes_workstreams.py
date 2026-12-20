#!/usr/bin/env python3
"""导出 Hermes 4 层工作线与实时运行态快照至内存盘 tmpfs (零写 SD 卡，严格只读 + TG 隔离)。

输出路径：`/run/user/1000/sam-smartmoney/hermes_workstreams.json`（原子替换）。
聚合 4 层调度与实时态：
1. Hermes Cron (`~/.hermes/cron/jobs.json` + `executions.db`)
2. 宿主机 Crontab (`crontab -l` + `~/hermes-work/aoying-tracker/*.log` mtime 新鲜度)
3. Sam Trader systemd user timers (`systemctl --user list-timers`)
4. 实时活跃租约与常驻采集器 (`~/.hermes/state.db` 的 `session_turn_leases` / `async_delegations` + `tg-watch` / `tape.py`)

安全红线：
- 严格遵循「网站不展示 TG 信息」策略：绝不导出任何 `source == 'telegram'` 会话、TG chat_id 或私聊内容。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

TZ_SHANGHAI = timezone(timedelta(hours=8))
HERMES_DIR = Path("/home/sammier/.hermes")
AOYING_DIR = Path("/home/sammier/hermes-work/aoying-tracker")
OUT_DIR = Path(os.getenv("SAM_RUNTIME_DIR", f"/run/user/{os.getuid()}/sam-smartmoney"))
OUT_FILE = OUT_DIR / "hermes_workstreams.json"

# 已知宿主机 crontab 脚本中文说明、归属工作线、预期最大静默间隔(分钟)与目标
CRONTAB_CATALOG: list[dict[str, Any]] = [
    {
        "match": "push.py poll",
        "id": "cron_aoying_poll",
        "name": "聪明钱轮询直推 (poll)",
        "workstream": "trading_push",
        "log": "push.log",
        "max_age_min": 15,
        "target": "#聪明钱追踪",
        "desc": "每 3 分钟轮询带单员与聪明钱异动直推",
    },
    {
        "match": "push.py hl",
        "id": "cron_aoying_hl",
        "name": "Hyperliquid 巨鲸监控 (hl)",
        "workstream": "trading_push",
        "log": "push.log",
        "max_age_min": 15,
        "target": "#聪明钱追踪",
        "desc": "每 3 分钟跟踪 HL 巨鲸开平仓与加减仓",
    },
    {
        "match": "push.py xrt",
        "id": "cron_aoying_xrt",
        "name": "链上实时快讯 (xrt)",
        "workstream": "trading_push",
        "log": "push.log",
        "max_age_min": 15,
        "target": "#聪明钱追踪",
        "desc": "每 3 分钟扫描紧急链上/社媒快讯",
    },
    {
        "match": "push.py x",
        "id": "cron_aoying_x30",
        "name": "30 分钟链上情报汇总",
        "workstream": "trading_push",
        "log": "push.log",
        "max_age_min": 45,
        "target": "#聪明钱追踪",
        "desc": "每小时 :07 / :37 汇总半小时链上情报",
    },
    {
        "match": "push.py digest",
        "id": "cron_aoying_digest",
        "name": "晚间聪明钱复盘日报",
        "workstream": "trading_push",
        "log": "push.log",
        "max_age_min": 1500,
        "target": "#聪明钱追踪",
        "desc": "每日 21:00 汇总全天聪明钱动向",
    },
    {
        "match": "push.py morning",
        "id": "cron_aoying_morning",
        "name": "早间聪明钱晨报",
        "workstream": "trading_push",
        "log": "push.log",
        "max_age_min": 1500,
        "target": "#聪明钱追踪",
        "desc": "每日 07:02 汇总隔夜聪明钱与持仓变化",
    },
    {
        "match": "market.py collect",
        "id": "cron_market_collect",
        "name": "衍生品与资金费率采集",
        "workstream": "trading_push",
        "log": "market.log",
        "max_age_min": 75,
        "target": "market.db / 网页端",
        "desc": "每小时 :05 采集 CoinGlass OI、费率、CVD",
    },
    {
        "match": "tape_boot.sh",
        "id": "cron_tape_watchdog",
        "name": "WS 逐笔大单看门狗 (tape)",
        "workstream": "trading_push",
        "log": "tape.log",
        "max_age_min": 15,
        "target": "tape.db / 网页端",
        "desc": "每分钟守护常驻 WebSocket 大单流采集器",
    },
    {
        "match": "pool.py scan",
        "id": "cron_pool_scan",
        "name": "候选聪明钱地址挖掘 (pool)",
        "workstream": "trading_push",
        "log": "pool.log",
        "max_age_min": 400,
        "target": "#聪明钱追踪",
        "desc": "每 6 小时从大单流反推新候选聪明钱地址",
    },
    {
        "match": "hunt.py",
        "id": "cron_hunt_scan",
        "name": "六维高分机会扫描 (hunt)",
        "workstream": "trading_push",
        "log": "hunt.log",
        "max_age_min": 75,
        "target": "#聪明钱追踪",
        "desc": "每小时 :09 给核心币种打分，≥70 分推送交易卡",
    },
    {
        "match": "calibrate.py",
        "id": "cron_calibrate",
        "name": "六维评分胜率校准",
        "workstream": "trading_push",
        "log": "calib.log",
        "max_age_min": 300,
        "target": "网页校准台",
        "desc": "每 4 小时 (:40) 回看 24h 前评分真实表现",
    },
    {
        "match": "myrisk.py check",
        "id": "cron_myrisk_check",
        "name": "持仓越线风控巡检 (myrisk)",
        "workstream": "trading_push",
        "log": "myrisk.log",
        "max_age_min": 10,
        "target": "#聪明钱追踪",
        "desc": "每分钟检查持仓越线告警（不受静默时段限制）",
    },
    {
        "match": "btc_watch.py check",
        "id": "cron_btc_watch",
        "name": "BTC 短线结构触发监控",
        "workstream": "trading_push",
        "log": "btc_watch.log",
        "max_age_min": 15,
        "target": "#聪明钱追踪",
        "desc": "每 5 分钟监控 BTC 回踩区/突破/结构破位",
    },
    {
        "match": "level_watch.py check",
        "id": "cron_level_watch",
        "name": "关键价位触发监控 (level)",
        "workstream": "trading_push",
        "log": "level_watch.log",
        "max_age_min": 15,
        "target": "#聪明钱追踪",
        "desc": "每 5 分钟检查自定义价位预警线",
    },
    {
        "match": "forecast.py review",
        "id": "cron_forecast_review",
        "name": "预测推理链对答案复盘",
        "workstream": "trading_push",
        "log": "forecast.log",
        "max_age_min": 1500,
        "target": "predictions.db / 网页端",
        "desc": "每日 08:00 核对熬鹰预测台账胜率",
    },
    {
        "match": "pos15.py",
        "id": "cron_pos15",
        "name": "15 分钟持仓快报 (pos15)",
        "workstream": "trading_push",
        "log": "pos15.log",
        "max_age_min": 25,
        "target": "#聪明钱追踪",
        "desc": "每 15 分钟（对齐 15m K 线开盘）播报持仓状态",
    },
]

SAM_TIMER_META: dict[str, tuple[str, str]] = {
    "sam-dashboard-docker-status.timer": ("Docker 容器状态采集 (15s)", "Sam Trader Web"),
    "sam-okx-risk-export.timer": ("OKX 实盘只读风控采集 (30s)", "Sam Trader Web"),
    "sam-smartmoney-export.timer": ("Smart Money 内存盘融合投影 (60s)", "Sam Trader Web"),
    "sam-equities-intraday.timer": ("26 美股 + 8 港股科技 + 8 加密 1H 采集 (15m)", "equities.db / 网页端"),
    "sam-sec-edgar.timer": ("SEC EDGAR 美股财报与申报采集 (08:10)", "sec_edgar.sqlite / DuckDB"),
    "sam-equities-daily.timer": ("26 美股 + 8 港股科技日线、财报与宏观日历 (08:15)", "equities.db / DuckDB / Timetable"),
    "sam-intel-ingestor.timer": ("公共与商业热插拔新闻采集 (15m)", "intel_hot.sqlite / 网页端"),
    "sam-event-study.timer": ("Event Study 量化事件回算 (30m)", "event_study.sqlite / DuckDB"),
    "sam-research-refresh.timer": ("Phase 4/5B DuckDB 研究冷库物化 (08:30)", "DuckDB live 冷湖 / 网页端"),
    "sam-hermes-workstreams.timer": ("Hermes 工作线全景快照 (30s)", "Sam Trader Web"),
}


def iso_shanghai(ts: float | None) -> str | None:
    if not ts or ts <= 0:
        return None
    return datetime.fromtimestamp(ts, tz=TZ_SHANGHAI).isoformat(timespec="seconds")


def parse_iso_ts(raw: Any) -> float | None:
    if isinstance(raw, (int, float)) and raw > 0:
        return float(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
            return dt.timestamp()
        except ValueError:
            return None
    return None


def _expand_cron_field(field: str, lo: int, hi: int) -> set[int]:
    vals: set[int] = set()
    for part in field.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            step = max(1, int(step_s))
        if part == "*":
            start, end = lo, hi
        elif "-" in part:
            a, b = part.split("-", 1)
            start, end = int(a), int(b)
        else:
            v = int(part)
            vals.add(v)
            continue
        for x in range(max(lo, start), min(hi, end) + 1, step):
            vals.add(x)
    return vals or set(range(lo, hi + 1))


def next_cron_ts(expr: str, now_ts: float) -> float | None:
    """轻量纯标准库 5 段 cron 下一次触发时间计算器（上海时区，最多向前看 7 天）。"""
    parts = expr.strip().split()
    if len(parts) != 5:
        return None
    try:
        mins = _expand_cron_field(parts[0], 0, 59)
        hours = _expand_cron_field(parts[1], 0, 23)
        doms = _expand_cron_field(parts[2], 1, 31)
        months = _expand_cron_field(parts[3], 1, 12)
        # cron dow: 0/7=Sun, 1=Mon..6=Sat -> Python weekday(): Mon=0..Sun=6
        raw_dows = _expand_cron_field(parts[4], 0, 7)
        py_dows = {(d - 1) % 7 for d in raw_dows}
    except Exception:
        return None

    dt = datetime.fromtimestamp(now_ts, tz=TZ_SHANGHAI).replace(second=0, microsecond=0) + timedelta(minutes=1)
    # 最多扫描 7*24*60 步，快速跳过不匹配的月/日/时
    limit = dt + timedelta(days=8)
    while dt < limit:
        if dt.month not in months:
            dt = (dt.replace(day=1, hour=0, minute=0) + timedelta(days=32)).replace(day=1)
            continue
        if dt.day not in doms or dt.weekday() not in py_dows:
            dt = (dt + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if dt.hour not in hours:
            dt = (dt + timedelta(hours=1)).replace(minute=0)
            continue
        if dt.minute in mins:
            return dt.timestamp()
        dt += timedelta(minutes=1)
    return None


def load_discord_channel_names() -> dict[str, str]:
    """读取最新 Discord 频道名称表（优先 `type == 'channel'`，避免旧频道名覆盖新名）。"""
    mapping: dict[str, str] = {}
    p = HERMES_DIR / "channel_directory.json"
    if not p.is_file():
        return mapping
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        entries = ((doc.get("platforms") or {}).get("discord")) or []
        # 先填 group 兜底，再用官方 channel 名覆盖
        for etype in ("group", "channel"):
            for e in entries:
                if not isinstance(e, dict) or e.get("type") != etype:
                    continue
                cid = str(e.get("id") or "").split(":")[0].strip()
                name = str(e.get("name") or "").strip()
                if cid and name:
                    mapping[cid] = name if name.startswith("#") else f"#{name}"
    except Exception:
        pass
    return mapping


def resolve_deliver_target(raw_deliver: Any, discord_map: dict[str, str]) -> str:
    """解析任务投递目标，严格剔除一切 Telegram 聊天 ID 与私密标识。"""
    s = str(raw_deliver or "").strip()
    if not s:
        return "私密直推"
    targets: list[str] = []
    for tok in [t.strip() for t in s.split(",") if t.strip()]:
        low = tok.lower()
        if low.startswith("discord:"):
            cid = tok.split(":", 1)[1].strip()
            targets.append(discord_map.get(cid, f"#discord-{cid[-4:]}"))
        elif low.startswith("telegram") or low == "origin":
            # 严禁暴露 TG ID 或标识；纯私密通知仅显示「私密直推」
            continue
        else:
            targets.append(tok)
    if targets:
        # 去重保持顺序
        return " + ".join(dict.fromkeys(targets))
    return "私密直推"


def classify_hermes_cron_lane(name: str, deliver_label: str) -> str:
    low = name.lower()
    if any(k in low for k in ("arxiv", "phd", "github", "ccf", "paper")):
        return "research_radar"
    if "tg-watch" in low:
        return "intel_watch"
    if "finance" in low:
        return "finance_sam"
    if any(k in low for k in ("健康检查", "维护", "巡检", "health")):
        return "ops_health"
    if "熬鹰" in low:
        return "trading_push"
    if "paper" in deliver_label or "github" in deliver_label:
        return "research_radar"
    return "ops_health"


def check_systemd_unit_active(unit: str) -> bool:
    try:
        r = subprocess.run(
            ["systemctl", "--user", "is-active", unit],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        return r.stdout.strip() == "active"
    except Exception:
        return False


def check_process_running(pattern: str) -> bool:
    try:
        r = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True, timeout=3, check=False)
        return r.returncode == 0 and bool(r.stdout.strip())
    except Exception:
        return False


def collect_hermes_cron(now_ts: float, discord_map: dict[str, str]) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    jobs_p = HERMES_DIR / "cron" / "jobs.json"
    if not jobs_p.is_file():
        return tasks

    # 读取最近一次执行记录（含 suppressed / delivered / error）
    latest_exec: dict[str, dict[str, Any]] = {}
    exec_p = HERMES_DIR / "cron" / "executions.db"
    if exec_p.is_file():
        try:
            con = sqlite3.connect(f"file:{exec_p}?mode=ro", uri=True, timeout=2.0)
            con.row_factory = sqlite3.Row
            rows = con.execute(
                """
                SELECT e.job_id, e.status, e.started_at, e.finished_at, e.delivery_outcome, e.error
                FROM executions e
                INNER JOIN (
                    SELECT job_id, MAX(started_at) AS max_s FROM executions GROUP BY job_id
                ) m ON e.job_id = m.job_id AND e.started_at = m.max_s
                """
            ).fetchall()
            for r in rows:
                latest_exec[str(r["job_id"])] = dict(r)
            con.close()
        except Exception:
            pass

    try:
        jdoc = json.loads(jobs_p.read_text(encoding="utf-8"))
        jlist = jdoc.get("jobs") if isinstance(jdoc, dict) else jdoc
    except Exception:
        return tasks

    for j in jlist or []:
        jid = str(j.get("id") or "")
        name = str(j.get("name") or jid)
        enabled = bool(j.get("enabled"))
        state = str(j.get("state") or ("scheduled" if enabled else "paused"))
        sched = str(j.get("schedule_display") or j.get("schedule") or "")
        target = resolve_deliver_target(j.get("deliver"), discord_map)
        lane = classify_hermes_cron_lane(name, target)
        ex = latest_exec.get(jid) or {}

        next_ts = parse_iso_ts(j.get("next_run_at"))
        if enabled and not next_ts and sched:
            next_ts = next_cron_ts(sched, now_ts)
        last_ts = parse_iso_ts(ex.get("finished_at") or ex.get("started_at") or j.get("last_run_at"))
        delivery_outcome = str(ex.get("delivery_outcome") or "")
        exec_status = str(ex.get("status") or j.get("last_status") or "")
        err_text = str(ex.get("error") or j.get("last_error") or "").strip()

        next_min = round((next_ts - now_ts) / 60.0, 1) if next_ts else None
        last_age_min = round(max(0.0, (now_ts - last_ts) / 60.0), 1) if last_ts else None

        if not enabled or state == "paused":
            st = "paused"
            note = "已暂停（可在下方一键恢复）"
        elif exec_status in ("running", "claimed", "started") or j.get("live_execution"):
            st = "active"
            note = "正在后台执行中…"
        elif err_text or exec_status == "failed":
            st = "warning"
            note = f"上次执行异常：{err_text[:80] or exec_status}"
        elif delivery_outcome == "suppressed":
            st = "silent"
            note = "最近一次巡检正常，按规则静默未刷屏"
        elif next_min is not None and 0 <= next_min <= 30:
            st = "upcoming"
            note = f"即将于 {int(round(next_min))} 分钟后触发汇报"
        else:
            st = "healthy"
            note = "正常待命（上次已投递）" if delivery_outcome == "delivered" else "正常排程待命中"

        tasks.append(
            {
                "id": f"hcron_{jid}",
                "jobId": jid,
                "workstreamId": lane,
                "sourceLayer": "hermes_cron",
                "name": name,
                "schedule": sched,
                "status": st,
                "deliveryOutcome": delivery_outcome or None,
                "enabled": enabled,
                "controllable": True,
                "nextRunAt": iso_shanghai(next_ts),
                "nextRunTs": next_ts,
                "nextCountdownMin": next_min,
                "lastRunAt": iso_shanghai(last_ts),
                "lastAgeMin": last_age_min,
                "targetLabel": target,
                "note": note,
            }
        )
    return tasks


def collect_host_crontab(now_ts: float) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    try:
        r = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=4, check=False)
        lines = r.stdout.splitlines() if r.returncode == 0 else []
    except Exception:
        lines = []

    seen_ids: set[str] = set()
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("@reboot"):
            continue
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        expr = " ".join(parts[:5])
        cmd = parts[5]

        meta = next((m for m in CRONTAB_CATALOG if m["match"] in cmd), None)
        if not meta:
            continue
        if meta["id"] in seen_ids:
            continue
        seen_ids.add(meta["id"])

        log_path = AOYING_DIR / meta["log"]
        last_ts = log_path.stat().st_mtime if log_path.is_file() else None
        last_age_min = round(max(0.0, (now_ts - last_ts) / 60.0), 1) if last_ts else None
        nxt_ts = next_cron_ts(expr, now_ts)
        nxt_min = round((nxt_ts - now_ts) / 60.0, 1) if nxt_ts else None

        if meta["id"] == "cron_tape_watchdog":
            ws_up = check_process_running("tape.py run")
            st = "active" if ws_up else "warning"
            note = "WS 逐笔大单流常驻运行中" if ws_up else "未检测到 tape.py 进程，等待看门狗拉起"
        elif last_age_min is None:
            st = "silent"
            note = f"{meta['desc']}（尚未产生日志）"
        elif last_age_min > meta["max_age_min"]:
            st = "warning"
            note = f"日志已 {int(last_age_min)} 分钟未刷新（阈值 {meta['max_age_min']}m）"
        elif nxt_min is not None and 0 <= nxt_min <= 15 and meta["max_age_min"] >= 60:
            st = "upcoming"
            note = f"{meta['desc']} · 约 {int(round(nxt_min))}m 后执行"
        else:
            st = "healthy"
            note = f"{meta['desc']} · 日志 {int(last_age_min)}m 前更新"

        tasks.append(
            {
                "id": meta["id"],
                "jobId": None,
                "workstreamId": meta["workstream"],
                "sourceLayer": "host_crontab",
                "name": meta["name"],
                "schedule": expr,
                "status": st,
                "deliveryOutcome": None,
                "enabled": True,
                "controllable": False,
                "nextRunAt": iso_shanghai(nxt_ts),
                "nextRunTs": nxt_ts,
                "nextCountdownMin": nxt_min,
                "lastRunAt": iso_shanghai(last_ts),
                "lastAgeMin": last_age_min,
                "targetLabel": meta["target"],
                "note": note,
            }
        )
    return tasks


def collect_sam_timers(now_ts: float) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    try:
        r = subprocess.run(
            ["systemctl", "--user", "list-timers", "--all", "--output=json"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        rows = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else []
    except Exception:
        rows = []

    for row in rows:
        unit = str(row.get("unit") or "")
        if not unit.startswith("sam-") or not unit.endswith(".timer"):
            continue
        title, target = SAM_TIMER_META.get(unit, (unit, "Sam Trader Web"))
        # systemctl JSON timestamps are microseconds since epoch
        next_us = row.get("next")
        last_us = row.get("last")
        next_ts = float(next_us) / 1e6 if isinstance(next_us, (int, float)) and next_us > 0 else None
        last_ts = float(last_us) / 1e6 if isinstance(last_us, (int, float)) and last_us > 0 else None
        next_min = round((next_ts - now_ts) / 60.0, 1) if next_ts else None
        last_age_min = round(max(0.0, (now_ts - last_ts) / 60.0), 1) if last_ts else None
        st = "upcoming" if (next_min is not None and 0 <= next_min <= 30 and unit in ("sam-sec-edgar.timer", "sam-equities-daily.timer", "sam-research-refresh.timer")) else "healthy"
        tasks.append(
            {
                "id": f"timer_{unit}",
                "jobId": None,
                "workstreamId": "finance_sam",
                "sourceLayer": "sam_timer",
                "name": title,
                "schedule": "systemd timer",
                "status": st,
                "deliveryOutcome": None,
                "enabled": True,
                "controllable": False,
                "nextRunAt": iso_shanghai(next_ts),
                "nextRunTs": next_ts,
                "nextCountdownMin": next_min,
                "lastRunAt": iso_shanghai(last_ts),
                "lastAgeMin": last_age_min,
                "targetLabel": target,
                "note": f"由 {unit} 自动调度运行",
            }
        )
    return tasks


def collect_live_state_and_channels(
    now_ts: float,
    discord_map: dict[str, str],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    """读取 state.db 的实时租约 (`session_turn_leases`) 与非 TG 频道映射。"""
    live_tasks: list[dict[str, Any]] = []
    session_channels: dict[str, dict[str, Any]] = {}
    meta_flags = {
        "gatewayActive": check_systemd_unit_active("hermes-gateway.service"),
        "tgWatchActive": check_systemd_unit_active("tg-watch.service"),
        "tapeWsActive": check_process_running("tape.py run"),
    }

    if meta_flags["tgWatchActive"]:
        live_tasks.append(
            {
                "id": "svc_tg_watch",
                "jobId": None,
                "workstreamId": "intel_watch",
                "sourceLayer": "live_service",
                "name": "TG 公开群管信号监听守护 (tg-watch)",
                "schedule": "常驻监听",
                "status": "active",
                "deliveryOutcome": None,
                "enabled": True,
                "controllable": False,
                "nextRunAt": None,
                "nextRunTs": None,
                "nextCountdownMin": None,
                "lastRunAt": iso_shanghai(now_ts),
                "lastAgeMin": 0.0,
                "targetLabel": "#聪明钱追踪 / 网页情报",
                "note": "常驻捕获公开加密社群管理员信号并入库",
            }
        )

    st_p = HERMES_DIR / "state.db"
    active_lease_ids: set[str] = set()
    if st_p.is_file():
        try:
            con = sqlite3.connect(f"file:{st_p}?mode=ro", uri=True, timeout=2.0)
            con.row_factory = sqlite3.Row

            # 1. 活跃中的 Turn 租约
            leases = con.execute(
                "SELECT conversation_id, holder, acquired_at, expires_at FROM session_turn_leases WHERE expires_at > ?",
                (now_ts,),
            ).fetchall()
            for lr in leases:
                active_lease_ids.add(str(lr["conversation_id"]))

            # 2. 非 Telegram 的最近 150 个会话 -> 频道映射 + 活跃工作任务（严格排除 telegram!）
            rows = con.execute(
                """
                SELECT id, source, user_id, title, chat_id, display_name, started_at, last_activity_at, last_activity_description
                FROM sessions
                WHERE source IN ('api_server', 'discord', 'cron')
                ORDER BY COALESCE(last_activity_at, started_at) DESC
                LIMIT 150
                """
            ).fetchall()
            for r in rows:
                sid = str(r["id"])
                src = str(r["source"])
                cid = str(r["chat_id"] or "").split(":")[0].strip()
                if src == "discord":
                    ch_name = discord_map.get(cid) or str(r["display_name"] or "#discord")
                    # 统一将历史旧名「#熬鹰盯盘」归一为最新名「#聪明钱追踪」
                    if "熬鹰盯盘" in ch_name:
                        ch_name = "#聪明钱追踪"
                elif src == "api_server":
                    ch_name = "Web 独立对话"
                else:
                    ch_name = "Cron 自动汇报"

                is_active = sid in active_lease_ids
                session_channels[sid] = {
                    "channelName": ch_name,
                    "chatId": cid or None,
                    "source": src,
                    "isActiveTurn": is_active,
                }
                if is_active:
                    live_tasks.append(
                        {
                            "id": f"live_{sid}",
                            "jobId": None,
                            "workstreamId": "live_interactive",
                            "sourceLayer": "live_service",
                            "name": f"正在处理：{str(r['title'] or sid)[:32]}",
                            "schedule": "实时对话",
                            "status": "active",
                            "deliveryOutcome": None,
                            "enabled": True,
                            "controllable": False,
                            "nextRunAt": None,
                            "nextRunTs": None,
                            "nextCountdownMin": None,
                            "lastRunAt": iso_shanghai(now_ts),
                            "lastAgeMin": 0.0,
                            "targetLabel": ch_name,
                            "note": str(r["last_activity_description"] or "Hermes 正在思考并调用工具"),
                        }
                    )

            # 3. 运行中的异步子代理委派（排除来源为 telegram 的任务）
            delegs = con.execute(
                """
                SELECT delegation_id, origin_session, state, dispatched_at, updated_at
                FROM async_delegations
                WHERE state IN ('queued', 'running', 'dispatched')
                  AND LOWER(origin_session) NOT LIKE '%telegram%'
                ORDER BY dispatched_at DESC
                LIMIT 10
                """
            ).fetchall()
            for dr in delegs:
                live_tasks.append(
                    {
                        "id": f"deleg_{dr['delegation_id']}",
                        "jobId": None,
                        "workstreamId": "live_interactive",
                        "sourceLayer": "live_service",
                        "name": f"后台子代理 ({str(dr['delegation_id'])[:10]})",
                        "schedule": "异步委派",
                        "status": "active",
                        "deliveryOutcome": None,
                        "enabled": True,
                        "controllable": False,
                        "nextRunAt": None,
                        "nextRunTs": None,
                        "nextCountdownMin": None,
                        "lastRunAt": iso_shanghai(float(dr["updated_at"] or now_ts)),
                        "lastAgeMin": 0.0,
                        "targetLabel": "Web / Discord",
                        "note": f"状态：{dr['state']}",
                    }
                )
            con.close()
        except Exception:
            pass

    # 若当前没有活跃 Turn，放一条常驻网关待命项保证第 6 条交互线可见
    if not any(t["workstreamId"] == "live_interactive" for t in live_tasks):
        live_tasks.append(
            {
                "id": "live_gateway_standby",
                "jobId": None,
                "workstreamId": "live_interactive",
                "sourceLayer": "live_service",
                "name": "Hermes Gateway 多端对话中枢",
                "schedule": "实时监听",
                "status": "healthy" if meta_flags["gatewayActive"] else "warning",
                "deliveryOutcome": None,
                "enabled": True,
                "controllable": False,
                "nextRunAt": None,
                "nextRunTs": None,
                "nextCountdownMin": None,
                "lastRunAt": iso_shanghai(now_ts),
                "lastAgeMin": 0.0,
                "targetLabel": "Web / Discord",
                "note": "在线待命（可随时在右侧直接发起 Web 对话）" if meta_flags["gatewayActive"] else "hermes-gateway.service 未活跃",
            }
        )

    return live_tasks, session_channels, meta_flags


def build_workstreams_payload() -> dict[str, Any]:
    now_ts = time.time()
    discord_map = load_discord_channel_names()

    all_tasks: list[dict[str, Any]] = []
    all_tasks.extend(collect_hermes_cron(now_ts, discord_map))
    all_tasks.extend(collect_host_crontab(now_ts))
    all_tasks.extend(collect_sam_timers(now_ts))
    live_tasks, session_channels, meta_flags = collect_live_state_and_channels(now_ts, discord_map)
    all_tasks.extend(live_tasks)

    lane_defs = [
        ("trading_push", "交易盯盘与风控直推线", "聪明钱 / 巨鲸 / 持仓 15m / 越线风控 (Crontab)", "accent-blue"),
        ("intel_watch", "社群与链上情报监听线", "tg-watch 公开群管信号守护 + 晚间精选汇总", "accent-cyan"),
        ("research_radar", "学术论文与 GitHub 雷达线", "ArXiv / PhD 世界模型 / GitHub 每日早晚报", "accent-purple"),
        ("finance_sam", "金融早报与 Sam Trader 管道", "金融早报 + 26 美股 / 8 港股科技 + SEC EDGAR + Phase 5B live 冷湖", "accent-amber"),
        ("ops_health", "树莓派巡检与静默看门狗线", "每日健康检查 / 每周维护 / 熬鹰链路 15m 巡检", "accent-green"),
        ("live_interactive", "多端实时对话与子代理工作线", "Web 对话 / Discord 协作 / 异步 Subagent", "accent-rose"),
    ]

    status_rank = {"warning": 5, "active": 4, "upcoming": 3, "healthy": 2, "silent": 1, "paused": 0}
    workstreams: list[dict[str, Any]] = []
    for lane_id, title, subtitle, accent in lane_defs:
        lane_tasks = [t for t in all_tasks if t["workstreamId"] == lane_id]
        enabled_tasks = [t for t in lane_tasks if t["enabled"]]
        if not lane_tasks:
            lane_status = "paused"
        else:
            # 按严重度/活跃度聚合状态（但若全部已启用的都是 silent，则明确显示 silent）
            if enabled_tasks and all(t["status"] == "silent" for t in enabled_tasks):
                lane_status = "silent"
            else:
                lane_status = max((t["status"] for t in (enabled_tasks or lane_tasks)), key=lambda s: status_rank.get(s, 0))

        upcoming_candidates = [t for t in enabled_tasks if isinstance(t.get("nextRunTs"), (int, float))]
        next_task = min(upcoming_candidates, key=lambda t: float(t["nextRunTs"])) if upcoming_candidates else None
        dests = list(dict.fromkeys(t["targetLabel"] for t in lane_tasks if t.get("targetLabel")))[:3]
        active_cnt = sum(1 for t in lane_tasks if t["status"] == "active")
        warn_cnt = sum(1 for t in lane_tasks if t["status"] == "warning")
        silent_cnt = sum(1 for t in lane_tasks if t["status"] == "silent")

        latest_note = (
            next((t["note"] for t in lane_tasks if t["status"] == "warning"), None)
            or next((t["note"] for t in lane_tasks if t["status"] == "active"), None)
            or (f"下一次：{next_task['name']} ({int(round(next_task['nextCountdownMin']))}m 后)" if next_task and next_task.get("nextCountdownMin") is not None else None)
            or (lane_tasks[0]["note"] if lane_tasks else "暂无任务")
        )

        workstreams.append(
            {
                "id": lane_id,
                "title": title,
                "subtitle": subtitle,
                "accent": accent,
                "status": lane_status,
                "totalCount": len(lane_tasks),
                "enabledCount": len(enabled_tasks),
                "activeCount": active_cnt,
                "warningCount": warn_cnt,
                "silentCount": silent_cnt,
                "destinations": dests,
                "nextTaskName": next_task["name"] if next_task else None,
                "nextRunAt": next_task["nextRunAt"] if next_task else None,
                "nextCountdownMin": next_task["nextCountdownMin"] if next_task else None,
                "latestNote": latest_note,
            }
        )

    # 今日/未来 24h 汇报时刻表（按触发倒计时排序，去掉纯 1~5 分钟高频心跳以避免淹没可读汇报）
    high_freq_ids = {"cron_tape_watchdog", "cron_myrisk_check", "cron_aoying_poll", "cron_aoying_hl", "cron_aoying_xrt", "cron_btc_watch", "cron_level_watch", "timer_sam-dashboard-docker-status.timer", "timer_sam-okx-risk-export.timer", "timer_sam-smartmoney-export.timer", "timer_sam-hermes-workstreams.timer"}
    schedule_items = [
        t
        for t in all_tasks
        if t["enabled"]
        and isinstance(t.get("nextRunTs"), (int, float))
        and t["id"] not in high_freq_ids
        and 0 <= float(t["nextCountdownMin"] or 9999) <= 24 * 60
    ]
    schedule_items.sort(key=lambda t: float(t["nextRunTs"]))

    summary = {
        "totalTasks": len(all_tasks),
        "enabledTasks": sum(1 for t in all_tasks if t["enabled"]),
        "activeNow": sum(1 for t in all_tasks if t["status"] == "active"),
        "upcoming30m": sum(1 for t in all_tasks if t["status"] == "upcoming"),
        "silentNormal": sum(1 for t in all_tasks if t["status"] == "silent"),
        "warningOrError": sum(1 for t in all_tasks if t["status"] == "warning"),
        "pausedCount": sum(1 for t in all_tasks if t["status"] == "paused"),
        **meta_flags,
    }

    return {
        "schemaVersion": "hermes.workstreams.v1",
        "meta": {
            "generatedTs": now_ts,
            "generatedAt": iso_shanghai(now_ts),
            "telegramIsolated": True,
        },
        "data": {
            "summary": summary,
            "workstreams": workstreams,
            "tasks": all_tasks,
            "todaySchedule": schedule_items[:20],
            "sessionChannels": session_channels,
        },
    }


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    payload = build_workstreams_payload()
    tmp = OUT_DIR / f".hermes_workstreams.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, OUT_FILE)


if __name__ == "__main__":
    main()
