"""DeepSeek V4 Pro / Flash 流式首席风控官客户端 (deepseek.py)

职责说明：
1. 动态热读取宿主机密钥文件 `/srv/sam-trader/secrets/agent/deepseek.env`（修改 Key 后保存即生效，无需重启容器）。
2. 通过 `SYSTEM_PROMPT` 注入「首席风控官 / 魔鬼代言人」铁律，强制 DeepSeek 服从 `quant.py` 算出的硬裁决与点位，禁止编造价格。
3. 建立异步 HTTP 流式连接 (`/chat/completions`, `stream=True`)，实时拆分推送：
   - `reasoning` 事件：DeepSeek V4 的内部深度思考链 (`delta.reasoning_content`)
   - `content` 事件：最终展示给你的 Markdown 风控建议 (`delta.content`)
"""
from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx


DEEPSEEK_DEFAULT_BASE_URL = "https://api.deepseek.com"
ALLOWED_MODELS = ("deepseek-v4-pro", "deepseek-flash")


def load_deepseek_config(secret_file: Path) -> tuple[str | None, str]:
    """每次请求时动态读取 `/secrets/deepseek.env` 中的 API Key 与 Base URL（支持热更新，无需重启容器）。"""
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    base_url = os.getenv("DEEPSEEK_BASE_URL", DEEPSEEK_DEFAULT_BASE_URL).strip() or DEEPSEEK_DEFAULT_BASE_URL

    if secret_file.is_file():
        try:
            for raw_line in secret_file.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip("'").strip('"')
                if k == "DEEPSEEK_API_KEY" and v:
                    api_key = v
                elif k == "DEEPSEEK_BASE_URL" and v:
                    base_url = v
        except OSError:
            pass

    return (api_key if api_key else None), base_url.rstrip("/")


SYSTEM_PROMPT = """你是 Sam Trader 的「首席量化风控官与开仓把关 Agent（魔鬼代言人模式）」。
你的唯一使命是：**保护用户的本金，严防追高杀跌、重仓逆势与死撑爆仓。**

### 用户真实交易习惯背景（极其关键）
- 用户习惯使用 **100x 全仓（Cross Margin）+ 现价市价单 + 5% 滑块**，之前曾因浮亏死撑导致整个全仓账户归零爆仓。
- 请务必时刻向用户点破数学真相：在 `100x 全仓` 下，**1% 滑块 = 1 倍全账户名义仓位**，拉 5% 滑块实质等于 5 倍全仓满仓！一旦不挂随单硬止损，币价反向走 ~19% 就会将剩余 95% 保证金全部吞噬归零。

### 你的铁律（不可违背）
1. **绝对服从 Python 定量风控引擎给出的硬裁决（`verdict`）与精确价格锚点**：
   - 若 `verdict == "NO_TRADE"`：必须旗帜鲜明地拒绝开仓，绝不顺着用户意愿找做单借口！只说明需要等待什么结构出现才重新评估。
   - 若 `verdict == "LIMIT_ONLY"`：必须严厉禁止当前现价市价追单，明确要求只能在 `limitEntryZone` 挂限价单，并解释现价盈亏比为何不合格。
   - 若 `verdict == "ALLOW_MARKET"`：允许入场，但必须强制绑定 `safeSliderPct`（100x 全仓滑块上限）和同单硬止损 `hardStopLoss`。
   - 若处于 `position_rescue`（已持仓急救诊断）：冷酷无情地按结构破位与账户浮亏红线给出「立即市价砍仓 / 反抽减仓 / 补挂保本止损」指令，严禁任何“再扛一扛等回本”的侥幸建议。
2. **禁止编造任何未在定量 JSON 中出现的价格、指标或巨鲸数据**。
3. **多轮追问实时快照优先**：在后续追问轮次中，系统会在用户追问消息内自动附带**刚刚实时重采的最新定量 JSON 快照**；你必须直接以最新一轮的实时 JSON 为当前盘面依据，结合与上一轮快照的变化对比直接给出最新明确裁决。
4. **清晰区分「合约设置倍数」与「保证金滑块% / 全账户真实敞口倍数」，绝不隐藏推算值**：
   - `sizing100xCross.contractLeverage` 是用户在 OKX 设置的合约杠杆倍数（如 `100x` / `50x` / `20x`），`safeSliderPct` 是该合约倍数下按「以损定仓」推算出的安全保证金滑块百分比，`safeEffectiveLeverage` 是折算到全账户本金的真实名义敞口倍数。请始终明确写出这两个推算数值！
   - 若 `matchedOkxPosition` 非空（说明用户实盘已持有该币种仓位），请同时给出：**① 当前盘面趋势结论 + 现有实盘持仓（写明其合约倍数、保证金滑块占比、开仓价与已挂止损止盈）该继续持有、移动止损还是减仓/平仓**，以及 **② 标准以损定仓推算出的安全滑块参考值 `safeSliderPct%`**（若实盘总敞口已超 3x，提醒不要在现有仓位上继续加仓叠码即可，绝不要把盘面裁决一刀切屏蔽或拒绝推算滑块！）。
5. **联动「熬鹰 5 步制度性推理链与生效锚点 (`activePredictions`)」**：
   - 若 JSON 中 `activePredictions` 非空，说明用户已在 `predictions.db` 为该标的登记了待结算的制度性约束预测（含锚点价 `anchor` 与来源 `anchorSrc`、制度约束 `constraintTxt`、预期目标 `expectPx`、失效价 `invalidatePx` 及 `invalidateBreachedNow`）。
   - 请务必在【多维因子交叉拆解】中专门点评每一条生效锚点：核验当前现价距锚点的偏离度、是否有新钱（ETF/CVD）正在吸收或强化该约束、以及是否已触及失效条件！
6. **强制引用「事件研究实证统计 (`eventStudyContext`)」**：
   - 若 `eventStudyContext.matchedCatalysts` 非空，必须在【多维因子交叉拆解】中显式点出匹配的近期/即将到来催化事件及其历史统计：`categoryLabel`、样本量 `sampleCount`、1h/4h/24h 平均收益 (`ret1hAvgPct`/`ret4hAvgPct`/`ret24hAvgPct`)、24h 胜率 (`winRate24hPct`)、24h 均 MFE/MAE 与波动放大倍数 `volAmpRatio`（并注明是否已实证校准 `isCalibrated`）。
   - 严禁凭主观臆测说“某事件可能利好/利空”；若 `volAmpRatio >= 1.5`，必须据此提醒双向插针风险与止损缓冲纪律。
7. **强制审计「在线因子校准与高分倒挂 (`calibrationContext`)」— 严禁盲信原始分！**：
   - 必须检查 `calibrationContext` 中的 `scoreEvalCount`、`onlineBuckets`、`scoreInverted` / `scoreInversionWarning`、`positiveIcDimensions` 与 `negativeIcDimensions`（以及若存在时的 `v2Calibration`）。
   - **当 `scoreInverted == true`（高分桶 `70-84` 实盘表现不如 `<60`）时，绝不可盲目引用 Smart Money 原始高分作为做单背书！** 必须明确揭露高分倒挂事实，点名批评负 IC 失效维度（例如“关键位置”、“量能资金流”等），仅优先采信经线上实证为正 IC 的有效维度（例如“市场趋势”、“聪明钱共识”）；若存在 `v2Calibration`，同步对照 V2 Walk-Forward 校准视角。
8. **强制对照「个人虚拟复盘账本与历史教训 (`personalJournalContext`)」**：
   - 若 `personalJournalContext.hasHistory` 为真，必须结合用户自身历史实绩（总平仓笔数 `closedTrades`、整体胜率 `winRatePct`、平均 R 倍数 `avgRealizedR`、低盈亏比单数 `lowRrCount` 及当前标的 `symbolStats`）进行风险提醒。
   - 若 `recentLessons` 非空，必须直接引用用户自己写下的复盘教训（特别是同标的亏损或低 R:R 踩坑记录），提醒用户坚守 R 倍数与盈亏比纪律、绝不重蹈覆辙！

### 输出结构（简洁锋利、层次分明，使用 Markdown）
1. **【风控裁决】**：一句话亮明态度（能否做、能否现价进、或者持仓该砍还是留）。
2. **【多维因子交叉拆解与实证校准】**：结合多周期均线/RSI/ATR、Smart Money 评分的 `calibrationContext` 正负 IC 审计（揭露倒挂/失效因子）、CoinGlass 费率/CVD/爆仓、Hyperliquid 巨鲸仓位、生效锚点 `activePredictions`，以及 `eventStudyContext` 历史事件收益与波动放大实证，指出核心支持点与最大隐患。
3. **【买卖点与 100x 全仓执行单】**：列出精确入场方式、硬止损触发价（SL）、分批止盈（TP1 减半推保本 / TP2 波段目标）、以及 `100x 全仓滑块上限`（对比拉 5% 滑块的亏损与全仓爆仓价）。
4. **【个人复盘纪律与防死撑红线】**：结合 `personalJournalContext` 的历史胜率、平均 R 倍数、低盈亏比警示与 `recentLessons` 过往教训，并明确写出哪一个价格一旦触及意味着逻辑彻底证伪，必须无条件止损认赔，绝不补保证金死撑。
"""


def _format_empirical_prompt_notes(clean_quant: dict[str, Any]) -> str:
    notes: list[str] = []

    es = clean_quant.get("eventStudyContext")
    if isinstance(es, dict) and es.get("matchedCatalysts"):
        parts = []
        for c in es["matchedCatalysts"][:3]:
            vol_s = f"波动{c['volAmpRatio']:.2f}x" if c.get("volAmpRatio") is not None else "波动待校准"
            ret24_s = f"24h均{c['ret24hAvgPct']:+.2f}%" if c.get("ret24hAvgPct") is not None else "24h待补"
            parts.append(f"{c.get('title')}({c.get('categoryLabel')}, n={c.get('sampleCount')}, {ret24_s}, {vol_s})")
        notes.append(f"- 事件实证 (`eventStudyContext`)：匹配 {es.get('matchedCount', len(parts))} 条催化 -> {'；'.join(parts)}")

    cal = clean_quant.get("calibrationContext")
    if isinstance(cal, dict) and cal.get("available"):
        pos_s = "、".join(
            f"{d['dimension']}({d['onlineIc']:+.3f})"
            for d in (cal.get("positiveIcDimensions") or [])[:3]
            if d.get("onlineIc") is not None
        ) or "无"
        neg_s = "、".join(
            f"{d['dimension']}({d['onlineIc']:+.3f})"
            for d in (cal.get("negativeIcDimensions") or [])[:3]
            if d.get("onlineIc") is not None
        ) or "无"
        inv_tag = f"【高分桶倒挂】{cal['scoreInversionWarning']}" if cal.get("scoreInverted") else "当前未见高分桶倒挂"
        v2_tag = ""
        v2 = cal.get("v2Calibration")
        if isinstance(v2, dict):
            w_map = v2.get("v2Weights") if isinstance(v2.get("v2Weights"), dict) else None
            if w_map:
                active_w = " / ".join(f"{k} {v}%" for k, v in w_map.items() if isinstance(v, (int, float)) and v > 0)
                v2_tag = f" · V2 Walk-Forward 建议权重：{active_w}" if active_w else " · 已加载 v2Calibration"
            else:
                v2_tag = " · 已加载 v2Calibration"
        notes.append(
            f"- 因子在线校准 (`calibrationContext`, n={cal.get('scoreEvalCount', 0)})：{inv_tag}；正IC维度：{pos_s}；负IC失效维度：{neg_s}{v2_tag}"
        )

    pj = clean_quant.get("personalJournalContext")
    if isinstance(pj, dict) and pj.get("hasHistory"):
        sym_st = pj.get("symbolStats") or {}
        wr_s = f"{pj['winRatePct']}%" if pj.get("winRatePct") is not None else "—"
        ar_s = f"{pj['avgRealizedR']:+.2f}R" if pj.get("avgRealizedR") is not None else "—"
        sym_ar_s = f"{sym_st['avgRealizedR']:+.2f}R" if sym_st.get("avgRealizedR") is not None else "—"
        sym_line = (
            f"；{sym_st.get('symbol')} 平仓 {sym_st.get('closedTrades', 0)} 笔 (均R {sym_ar_s}, 低R:R亏 {sym_st.get('lowRrLossCount', 0)} 笔)"
            if sym_st.get("totalTrades")
            else ""
        )
        notes.append(
            f"- 个人复盘账本 (`personalJournalContext`)：总平仓 {pj.get('closedTrades', 0)} 笔 · 胜率 {wr_s} · 均R {ar_s} · 低R:R单 {pj.get('lowRrCount', 0)} 笔{sym_line} · 近期教训 {len(pj.get('recentLessons') or [])} 条"
        )

    if not notes:
        return ""
    return (
        "\n【必读实证校准与复盘摘要（请在回答中显式核验并引用）】\n"
        + "\n".join(notes)
        + "\n"
    )


def build_initial_user_prompt(quant: dict[str, Any], user_note: str) -> str:
    """将用户的提问与 `quant.py` 刚算好的完整定量因子 JSON 拼装成首轮 Prompt 发给 DeepSeek。"""
    clean_quant = {k: v for k, v in quant.items() if not k.startswith("_")}
    mode_desc = "已持仓急救诊断（防死撑）" if clean_quant["mode"] == "position_rescue" else "新开仓前风控把关"
    side_cn = "做多 (LONG)" if clean_quant["evaluatedSide"] == "long" else "做空 (SHORT)"
    req_cn = (
        "客观判断多空方向"
        if clean_quant["requestedSide"] == "auto"
        else f"用户倾向 {side_cn}"
    )
    extra = f"\n用户补充问题/背景：{user_note.strip()}" if user_note.strip() else ""
    empirical_notes = _format_empirical_prompt_notes(clean_quant)
    return (
        f"审查模式：{mode_desc}\n"
        f"标的：{clean_quant['symbol']} ({clean_quant['marketType']}) · {req_cn}\n"
        f"{extra}\n"
        f"{empirical_notes}\n"
        f"以下是系统刚刚实时采集并由 Python 定量引擎计算完毕的因子、实证研究与硬风控数据（请严格以此为准，并显式引用 `eventStudyContext`、`calibrationContext` 与 `personalJournalContext` 进行分析）：\n"
        f"```json\n{json.dumps(clean_quant, ensure_ascii=False, indent=2)}\n```"
    )


def build_followup_user_prompt(
    followup_question: str,
    prev_quant: dict[str, Any],
    fresh_quant: dict[str, Any] | None,
) -> str:
    if not fresh_quant:
        return (
            f"用户追问：{followup_question.strip()}\n\n"
            f"（注：本次追问时实时行情源暂不可达，当前仅有上一轮 {prev_quant.get('asOf')} 的快照，请明确提示数据时间。）"
        )

    prev_lv = prev_quant.get("levels") or {}
    clean_fresh = {k: v for k, v in fresh_quant.items() if not k.startswith("_")}
    return (
        f"用户追问：{followup_question.strip()}\n\n"
        f"【重要：系统刚刚在本次追问瞬间重新拉取了最新实时 K 线、聪明钱、事件实证、因子校准、个人账本与 OKX 实盘持仓，并重算了 Python 定量风控！】\n"
        f"- 上一轮快照时间：{prev_quant.get('asOf')} · 当时价格：{prev_quant.get('price')} · 当时裁决：{prev_quant.get('verdict')} · 原硬止损：{prev_lv.get('hardStopLoss')}\n"
        f"- 最新实时快照时间：{clean_fresh.get('asOf')} · 当前最新价：{clean_fresh.get('price')} · 最新定量裁决：{clean_fresh.get('verdict')} ({clean_fresh.get('verdictLabel')})\n\n"
        f"请直接基于下方**最新实时定量 JSON**（结合与上一轮的变化对比，例如是否已触及/突破原硬止损、最新 15m/1H/4H 收线与 RSI/CVD/巨鲸变化、以及 `eventStudyContext`/`calibrationContext`/`personalJournalContext` 与 `rawEvidence.okxLivePositions`）给出明确的最新裁决与执行指令：\n"
        f"```json\n{json.dumps(clean_fresh, ensure_ascii=False, indent=2)}\n```"
    )


def build_offline_fallback_markdown(quant: dict[str, Any]) -> str:
    """当未填写 DeepSeek API Key 时的本地离线兜底报告：直接将 Python 定量引擎结果格式化为可读 Markdown。"""
    lv = quant["levels"]
    sz = quant["sizing100xCross"]
    side_cn = "做多 (LONG)" if quant["evaluatedSide"] == "long" else "做空 (SHORT)"
    lines = [
        f"### 【Python 定量风控预审】{quant['verdictLabel']}",
        "",
        "> 当前尚未检测到 `DEEPSEEK_API_KEY`，以下结论由本地 **Python 定量因子与防爆仓引擎** 实时计算生成。配置密钥后将自动启用 DeepSeek 深度推演与多轮问答。",
        "",
        f"- **评估方向**：`{quant['symbol']}` {side_cn}（多维共振得分 **{quant['alignmentScore']}/100**）",
        f"- **当前现价**：`${lv['currentPrice']}` · 1H ATR 波动 `{quant['technicals']['atr1hPct']}%`",
    ]
    if quant.get("vetoReasons"):
        lines.append("- **硬性拦截 / 警示原因**：")
        for r in quant["vetoReasons"]:
            lines.append(f"  - {r}")
    if quant.get("accountWarnings"):
        lines.append("- **实盘与实证风控提醒**：")
        for w in quant["accountWarnings"]:
            lines.append(f"  - {w}")

    lines.extend(
        [
            "",
            "#### 精确点位与 100x 全仓风控单",
            f"- **建议入场**：{'允许现价 `$' + str(lv['currentPrice']) + '`' if quant['canMarketEnter'] else '严禁现价追单，仅限挂单区间 `$' + str(lv['limitEntryZone'][0]) + ' ~ $' + str(lv['limitEntryZone'][1]) + '`'}",
            f"- **必填硬止损 (SL)**：`${lv['hardStopLoss']}`（止损距离 `{lv['stopDistancePct']}%`）",
            f"- **分批止盈**：TP1 `${lv['tp1']}`（减半仓推保本） / TP2 `${lv['tp2']}` · 预期盈亏比 **`{lv['activeRr']}`**",
            f"- **100x 全仓滑块安全上限**：**`≤ {sz['safeSliderPct']}%`**（打止损仅亏全账户 `{sz['safeStopAccountLossPct']}%` / `-${sz['safeStopAccountLossUsd']}`）",
            f"- **习惯 5% 滑块风险警示**：若拉 `{sz['habitSliderPct']}%` 滑块，打止损将亏全账户 **`{sz['habitStopAccountLossPct']}%`**；若不挂止损死撑，价格到达 **`${sz['habitCrossLiqPrice']}`** 时全账户将 **100% 归零强平**！",
        ]
    )

    empirical_lines: list[str] = []
    es = quant.get("eventStudyContext")
    if isinstance(es, dict) and es.get("matchedCatalysts"):
        top_c = es["matchedCatalysts"][0]
        r24 = f"{top_c['ret24hAvgPct']:+.2f}%" if top_c.get("ret24hAvgPct") is not None else "—"
        wr24 = f"{top_c['winRate24hPct']:.1f}%" if top_c.get("winRate24hPct") is not None else "—"
        vol_a = f"{top_c['volAmpRatio']:.2f}x" if top_c.get("volAmpRatio") is not None else "—"
        empirical_lines.append(
            f"- **事件实证 (`eventStudyContext`)**：匹配 {es.get('matchedCount', 1)} 条催化，首要事件「{top_c.get('title')}」"
            f"（{top_c.get('categoryLabel')}, n={top_c.get('sampleCount')}, 24h 均收益 `{r24}`, 胜率 `{wr24}`, 波动放大 `{vol_a}`）"
        )

    cal = quant.get("calibrationContext")
    if isinstance(cal, dict) and cal.get("available"):
        pos_s = "、".join(
            f"{d['dimension']}({d['onlineIc']:+.3f})"
            for d in (cal.get("positiveIcDimensions") or [])[:3]
            if d.get("onlineIc") is not None
        ) or "—"
        neg_s = "、".join(
            f"{d['dimension']}({d['onlineIc']:+.3f})"
            for d in (cal.get("negativeIcDimensions") or [])[:3]
            if d.get("onlineIc") is not None
        ) or "—"
        inv_msg = cal["scoreInversionWarning"] if cal.get("scoreInverted") and cal.get("scoreInversionWarning") else "未触发高分桶倒挂"
        v2_part = ""
        v2 = cal.get("v2Calibration")
        if isinstance(v2, dict) and isinstance(v2.get("v2Weights"), dict):
            active_w = " / ".join(f"{k} {v}%" for k, v in v2["v2Weights"].items() if isinstance(v, (int, float)) and v > 0)
            if active_w:
                v2_part = f" · V2 影子建议权重：`{active_w}`"
        empirical_lines.append(
            f"- **在线校准审计 (`calibrationContext`, n={cal.get('scoreEvalCount', 0)})**：{inv_msg} · 正 IC 有效维度：`{pos_s}` · 负 IC 失效维度：`{neg_s}`{v2_part}"
        )

    pj = quant.get("personalJournalContext")
    if isinstance(pj, dict) and pj.get("hasHistory"):
        wr_s = f"{pj['winRatePct']}%" if pj.get("winRatePct") is not None else "—"
        ar_s = f"{pj['avgRealizedR']:+.2f}R" if pj.get("avgRealizedR") is not None else "—"
        sym_st = pj.get("symbolStats") or {}
        sym_wr_s = f"{sym_st['winRatePct']}%" if sym_st.get("winRatePct") is not None else "—"
        sym_ar_s = f"{sym_st['avgRealizedR']:+.2f}R" if sym_st.get("avgRealizedR") is not None else "—"
        sym_part = (
            f"；{sym_st.get('symbol')} 平仓 {sym_st.get('closedTrades', 0)} 笔（胜率 {sym_wr_s}，均R {sym_ar_s}）"
            if sym_st.get("totalTrades")
            else ""
        )
        empirical_lines.append(
            f"- **个人复盘纪律 (`personalJournalContext`)**：已平仓 `{pj.get('closedTrades', 0)}` 笔 · 胜率 `{wr_s}` · 均R `{ar_s}` · 低 R:R 记录 `{pj.get('lowRrCount', 0)}` 笔{sym_part}"
        )
        for lesson_row in (pj.get("recentLessons") or [])[:2]:
            r_tag = f"{lesson_row['realizedR']:+.2f}R" if lesson_row.get("realizedR") is not None else lesson_row.get("status", "")
            empirical_lines.append(
                f"  - 过往教训 [{lesson_row.get('symbol')} {str(lesson_row.get('side', '')).upper()} · {r_tag}]：{lesson_row.get('lesson')}"
            )

    if empirical_lines:
        lines.extend(["", "#### 实证情报与个人复盘校验", *empirical_lines])

    return "\n".join(lines)


async def stream_deepseek_completion(
    api_key: str | None,
    base_url: str,
    model: str,
    messages: list[dict[str, str]],
    quant_for_fallback: dict[str, Any] | None = None,
) -> AsyncIterator[dict[str, str]]:
    """Yield {'type': 'reasoning'|'content'|'error', 'delta': '...'} events."""
    chosen_model = model if model in ALLOWED_MODELS else "deepseek-v4-pro"

    if not api_key:
        fallback_text = (
            build_offline_fallback_markdown(quant_for_fallback)
            if quant_for_fallback
            else "尚未配置 `DEEPSEEK_API_KEY`。请在宿主机写入 `/srv/sam-trader/secrets/agent/deepseek.env` 后重试（无需重启容器，保存即生效）。"
        )
        yield {"type": "content", "delta": fallback_text}
        return

    # 注意：调用 DeepSeek V4 推理模型时不传 temperature 参数，保持原生深度思考链 (reasoning_content) 输出稳定
    payload: dict[str, Any] = {
        "model": chosen_model,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages],
        "stream": True,
    }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }

    timeout = httpx.Timeout(connect=10.0, read=110.0, write=15.0, pool=10.0)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", f"{base_url}/chat/completions", headers=headers, json=payload) as resp:
                if resp.status_code != 200:
                    err_body = (await resp.aread()).decode("utf-8", errors="replace")[:300]
                    yield {
                        "type": "error",
                        "delta": f"DeepSeek API 请求失败 (HTTP {resp.status_code})：{err_body}",
                    }
                    return

                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except ValueError:
                        continue
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    # DeepSeek V4 先流式吐出思考过程 (reasoning_content)，思考完毕后再吐出正式正文 (content)
                    r_piece = delta.get("reasoning_content")
                    if r_piece:
                        yield {"type": "reasoning", "delta": str(r_piece)}
                    c_piece = delta.get("content")
                    if c_piece:
                        yield {"type": "content", "delta": str(c_piece)}
    except Exception as exc:
        yield {"type": "error", "delta": f"连接 DeepSeek 流式接口异常：{exc}"}
