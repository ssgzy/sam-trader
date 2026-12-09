import React, { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import type { EChartsOption } from "echarts";
import {
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  Link2,
  Plus,
  RefreshCw,
  ShieldCheck,
  Trash2,
  TrendingUp,
} from "lucide-react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice, formatSignedUsd, formatUsd } from "../lib/format";
import { EChartBox } from "../components/EChartBox";
import { MetricItem, PageIntro, Panel, StatusChip } from "../components/Ui";
import type {
  DryRunPortfolioData,
  EquitiesData,
  JournalEnvelope,
  OpportunitiesData,
  ShadowPortfolioData,
  SmartMoneyEnvelope,
  VirtualTradeItem,
  VirtualTradesData,
} from "../types/api";

type PortfolioTab = "freqtrade" | "shadow" | "journal";

const CRYPTO_PILLS = ["BTC", "ETH", "SOL", "HYPE", "DOGE", "XRP", "SUI", "ZEC"] as const;
const EQUITY_PILLS = ["NVDA", "SPY", "QQQ", "MSTR", "TSLA", "AAPL", "ANT", "SKHY"] as const;

const EXIT_REASON_LABELS: Record<string, string> = {
  tp_hit: "触发止盈 (TP)",
  sl_hit: "触发硬止损 (SL)",
  manual_take_profit: "手动止盈",
  manual_cut_loss: "手动认赔砍仓",
  thesis_invalidated: "入场逻辑失效离场",
  time_exit: "超时离场",
  other: "其他原因",
};

function barrierBadge(status: string, barrierState?: string, outcomeLabel?: string): { text: string; tone: "good" | "bad" | "warn" | "info" } {
  if (status === "closed") {
    if (outcomeLabel === "win") return { text: "WIN +2.4%", tone: "good" };
    if (outcomeLabel === "loss") return { text: "LOSS -1.2%", tone: "bad" };
    return { text: (outcomeLabel || "CLOSED").toUpperCase(), tone: "info" };
  }
  if (barrierState === "tp_touched") return { text: "触及止盈·待结算", tone: "good" };
  if (barrierState === "sl_touched") return { text: "触及止损·待结算", tone: "bad" };
  if (outcomeLabel === "pending_eval") return { text: "待 24h 校准", tone: "warn" };
  return { text: "持仓中 (24h内)", tone: "info" };
}

export function PaperPortfolioPage() {
  const [searchParams, setSearchParams] = useSearchParams();

  const hasPrefillParams = Boolean(
    searchParams.get("symbol") ||
      searchParams.get("entry") ||
      searchParams.get("sl") ||
      searchParams.get("eventId")
  );
  const initialTab = ((): PortfolioTab => {
    const t = searchParams.get("tab");
    if (t === "freqtrade" || t === "shadow" || t === "journal") return t;
    if (hasPrefillParams) return "journal";
    return "shadow";
  })();

  const [activeTab, setActiveTab] = useState<PortfolioTab>(initialTab);

  // Live API feeds for all 3 tracks + live price reference
  const dryRes = useApi<SmartMoneyEnvelope<DryRunPortfolioData>>("/api/smart-money/dryrun-portfolio", 60000);
  const shadowRes = useApi<JournalEnvelope<ShadowPortfolioData>>("/api/journal/shadow-portfolio", 60000);
  const journalRes = useApi<JournalEnvelope<VirtualTradesData>>("/api/journal/trades", 30000);
  const oppRes = useApi<SmartMoneyEnvelope<OpportunitiesData>>("/api/smart-money/opportunities", 60000);
  const eqRes = useApi<SmartMoneyEnvelope<EquitiesData>>("/api/smart-money/equities", 120000);

  const dry = dryRes.data?.data;
  const shadow = shadowRes.data?.data;
  const journal = journalRes.data?.data;

  // Map symbol -> live price for 1-click price fill in Track 3 form
  const livePrices = useMemo(() => {
    const map: Record<string, { price: number; market: "crypto" | "us_equity" }> = {};
    for (const c of oppRes.data?.data?.coins || []) {
      if (c.symbol && c.price) map[c.symbol.toUpperCase()] = { price: c.price, market: "crypto" };
    }
    for (const eq of eqRes.data?.data?.items || []) {
      if (eq.symbol && eq.price) map[eq.symbol.toUpperCase()] = { price: eq.price, market: "us_equity" };
    }
    return map;
  }, [oppRes.data, eqRes.data]);

  // Track 3 New Virtual Trade Form state
  const [market, setMarket] = useState<"crypto" | "us_equity">("crypto");
  const [symbol, setSymbol] = useState<string>("BTC");
  const [side, setSide] = useState<"long" | "short">("long");
  const [entryPrice, setEntryPrice] = useState<string>("");
  const [stopLossPrice, setStopLossPrice] = useState<string>("");
  const [takeProfitPrice, setTakeProfitPrice] = useState<string>("");
  const [notionalUsd, setNotionalUsd] = useState<string>("1000");
  const [leverage, setLeverage] = useState<string>("1");
  const [thesis, setThesis] = useState<string>("");
  const [tagsInput, setTagsInput] = useState<string>("");
  const [linkedEventId, setLinkedEventId] = useState<string>("");
  const [linkedEventTitle, setLinkedEventTitle] = useState<string>("");
  const [agentSessionId, setAgentSessionId] = useState<string>("");
  const [prefillBanner, setPrefillBanner] = useState<string | null>(null);

  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [formNotice, setFormNotice] = useState<string | null>(null);

  // Close-trade review modal/inline state
  const [closingTradeId, setClosingTradeId] = useState<string | null>(null);
  const [closeExitPrice, setCloseExitPrice] = useState<string>("");
  const [closeExitReason, setCloseExitReason] = useState<string>("manual_take_profit");
  const [closeLesson, setCloseLesson] = useState<string>("");
  const [actionBusyId, setActionBusyId] = useState<string | null>(null);

  // Honor URL query parameters from /agent ("记入虚拟复盘账本") or /timetable ("关联事件记入虚拟账本")
  useEffect(() => {
    const qTab = searchParams.get("tab");
    if (qTab === "freqtrade" || qTab === "shadow" || qTab === "journal") {
      setActiveTab(qTab);
    }
    const qSym = searchParams.get("symbol");
    const qMarket = searchParams.get("market");
    const qSide = searchParams.get("side");
    const qEntry = searchParams.get("entry");
    const qSl = searchParams.get("sl");
    const qTp = searchParams.get("tp");
    const qSession = searchParams.get("sessionId");
    const qEvId = searchParams.get("eventId");
    const qEvTitle = searchParams.get("eventTitle");
    const qThesis = searchParams.get("thesis");

    if (qSym || qEntry || qSl || qEvId || qSession) {
      setActiveTab("journal");
      if (qSym) {
        const symU = qSym.trim().toUpperCase();
        setSymbol(symU);
        if (qMarket === "us_equity" || qMarket === "crypto") {
          setMarket(qMarket);
        } else if ((EQUITY_PILLS as readonly string[]).includes(symU)) {
          setMarket("us_equity");
        }
      } else if (qMarket === "us_equity" || qMarket === "crypto") {
        setMarket(qMarket);
      }
      if (qSide === "long" || qSide === "short") setSide(qSide);
      if (qEntry) setEntryPrice(qEntry);
      if (qSl) setStopLossPrice(qSl);
      if (qTp) setTakeProfitPrice(qTp);
      if (qSession) setAgentSessionId(qSession);
      if (qEvId) setLinkedEventId(qEvId);
      if (qEvTitle) setLinkedEventTitle(qEvTitle);
      if (qThesis) setThesis(qThesis);

      const parts: string[] = [];
      if (qSession) parts.push(`AI 开仓把关会话 #${qSession.slice(0, 8)}`);
      if (qEvTitle || qEvId) parts.push(`Timetable 事件「${qEvTitle || qEvId}」`);
      setPrefillBanner(
        parts.length
          ? `已从 ${parts.join(" + ")} 自动带入参数，请核对硬止损价并写下你的入场逻辑。`
          : "已自动带入虚拟单参数，请核对硬止损与入场逻辑。"
      );
    }
  }, [searchParams]);

  const switchTab = (tab: PortfolioTab) => {
    setActiveTab(tab);
    const next = new URLSearchParams(searchParams);
    next.set("tab", tab);
    setSearchParams(next, { replace: true });
  };

  const refreshAll = () => {
    dryRes.refresh();
    shadowRes.refresh();
    journalRes.refresh();
  };

  // Real-time pre-trade discipline & R:R calculation
  const preview = useMemo(() => {
    const e = Number(entryPrice);
    const sl = Number(stopLossPrice);
    const tp = takeProfitPrice.trim() ? Number(takeProfitPrice) : null;
    const notl = Number(notionalUsd);
    if (!Number.isFinite(e) || e <= 0 || !Number.isFinite(sl) || sl <= 0 || !Number.isFinite(notl) || notl <= 0) {
      return null;
    }
    const dirOk = side === "long" ? sl < e : sl > e;
    const tpOk = tp === null ? true : Number.isFinite(tp) && tp > 0 && (side === "long" ? tp > e : tp < e);
    if (!dirOk) {
      return {
        valid: false as const,
        error: side === "long" ? "做多止损价必须严格低于入场价" : "做空止损价必须严格高于入场价",
      };
    }
    if (!tpOk) {
      return {
        valid: false as const,
        error: side === "long" ? "做多止盈价必须严格高于入场价" : "做空止盈价必须严格低于入场价",
      };
    }
    const stopDist = Math.abs(e - sl);
    const stopDistPct = (stopDist / e) * 100;
    const maxRiskUsd = notl * (stopDist / e);
    const rr = tp !== null ? Math.abs(tp - e) / stopDist : null;
    return {
      valid: true as const,
      stopDistPct,
      maxRiskUsd,
      rr,
      lowRr: rr !== null && rr < 1.2,
    };
  }, [entryPrice, stopLossPrice, takeProfitPrice, notionalUsd, side]);

  const handleCreateTrade = async (ev: React.FormEvent) => {
    ev.preventDefault();
    setFormError(null);
    setFormNotice(null);

    const eNum = Number(entryPrice);
    const slNum = Number(stopLossPrice);
    const tpNum = takeProfitPrice.trim() ? Number(takeProfitPrice) : null;
    const notlNum = Number(notionalUsd);
    const levNum = Number(leverage) || 1;

    if (!symbol.trim()) {
      setFormError("请填写交易标的（如 BTC 或 NVDA）。");
      return;
    }
    if (!Number.isFinite(eNum) || eNum <= 0) {
      setFormError("请填写有效的入场价。");
      return;
    }
    if (!Number.isFinite(slNum) || slNum <= 0) {
      setFormError("硬止损价为必填纪律项，严禁无止损开单。");
      return;
    }
    if (thesis.trim().length < 4) {
      setFormError("入场逻辑至少填写 4 个字，写清为什么在此处出手。");
      return;
    }

    setSubmitting(true);
    try {
      const resp = await fetch("/api/journal/trades", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({
          symbol: symbol.trim().toUpperCase(),
          market,
          side,
          entryPrice: eNum,
          stopLossPrice: slNum,
          takeProfitPrice: tpNum,
          notionalUsd: notlNum,
          leverage: levNum,
          thesis: thesis.trim(),
          tags: tagsInput
            .split(/[,，\s]+/)
            .map((t) => t.trim())
            .filter(Boolean),
          linkedEventId: linkedEventId.trim() || null,
          linkedEventTitle: linkedEventTitle.trim() || null,
          agentSessionId: agentSessionId.trim() || null,
        }),
      });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setFormError(body?.detail || body?.error?.message || `提交失败 (HTTP ${resp.status})`);
        return;
      }
      const created: VirtualTradeItem | undefined = body?.data?.trade;
      setFormNotice(
        created?.rrWarning
          ? `已记入虚拟账本（${created.symbol} ${created.side.toUpperCase()}）· 提醒：${created.rrWarning}`
          : `已成功记入虚拟复盘账本：${created?.symbol || symbol} ${side.toUpperCase()} @ ${formatPrice(eNum)}`
      );
      setStopLossPrice("");
      setTakeProfitPrice("");
      setThesis("");
      setTagsInput("");
      setLinkedEventId("");
      setLinkedEventTitle("");
      setAgentSessionId("");
      setPrefillBanner(null);
      journalRes.refresh();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "网络请求失败");
    } finally {
      setSubmitting(false);
    }
  };

  const openCloseDrawer = (t: VirtualTradeItem) => {
    setClosingTradeId(t.id);
    setCloseExitPrice(String(t.markPrice ?? t.entryPrice));
    setCloseExitReason(t.slBreached ? "sl_hit" : t.tpReached ? "tp_hit" : "manual_take_profit");
    setCloseLesson(t.reviewLesson || "");
  };

  const handleConfirmClose = async (tradeId: string) => {
    const px = Number(closeExitPrice);
    if (!Number.isFinite(px) || px <= 0) {
      setFormError("平仓价格必须大于 0。");
      return;
    }
    setActionBusyId(tradeId);
    setFormError(null);
    try {
      const resp = await fetch(`/api/journal/trades/${encodeURIComponent(tradeId)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({
          status: "closed",
          exitPrice: px,
          exitReason: closeExitReason,
          reviewLesson: closeLesson.trim(),
        }),
      });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setFormError(body?.detail || `平仓复盘失败 (HTTP ${resp.status})`);
        return;
      }
      setClosingTradeId(null);
      setCloseLesson("");
      setFormNotice("已完成虚拟单平仓结算与复盘存档。");
      journalRes.refresh();
    } finally {
      setActionBusyId(null);
    }
  };

  const handleDeleteTrade = async (t: VirtualTradeItem) => {
    if (!window.confirm(`确认删除这条虚拟单记录（${t.symbol} ${t.side.toUpperCase()} @ ${t.entryPrice}）？此操作不可撤销。`)) {
      return;
    }
    setActionBusyId(t.id);
    try {
      const resp = await fetch(`/api/journal/trades/${encodeURIComponent(t.id)}`, {
        method: "DELETE",
        headers: { Accept: "application/json" },
      });
      if (resp.ok) {
        if (closingTradeId === t.id) setClosingTradeId(null);
        journalRes.refresh();
      }
    } finally {
      setActionBusyId(null);
    }
  };

  // ---- ECharts Options ----
  const freqtradeEquityOption: EChartsOption = useMemo(() => {
    const pts = dry?.equityCurve || [];
    return {
      tooltip: { trigger: "axis" },
      grid: { left: 60, right: 20, top: 20, bottom: 28 },
      xAxis: { type: "category", data: pts.map((pt) => pt.time), axisLabel: { color: "#8a9993", fontSize: 10 } },
      yAxis: {
        type: "value",
        scale: true,
        axisLabel: { color: "#8a9993", fontSize: 10 },
        splitLine: { lineStyle: { color: "rgba(128,128,128,0.15)" } },
      },
      series: [
        {
          name: "Freqtrade 模拟净值 (USDT)",
          type: "line",
          smooth: false,
          data: pts.map((pt) => pt.equity),
          lineStyle: { color: "#e5b95f", width: 2 },
          areaStyle: { color: "rgba(229,185,95,0.14)" },
        },
      ],
    };
  }, [dry]);

  const shadowEquityOption: EChartsOption = useMemo(() => {
    const pts = shadow?.equityCurve || [];
    return {
      tooltip: { trigger: "axis" },
      legend: { top: 0, textStyle: { color: "#9aa8a2", fontSize: 11 } },
      grid: { left: 62, right: 20, top: 32, bottom: 28 },
      xAxis: {
        type: "category",
        data: pts.map((pt) => (pt.time ? formatLocalTime(pt.time) : pt.label)),
        axisLabel: { color: "#8a9993", fontSize: 10 },
      },
      yAxis: {
        type: "value",
        scale: true,
        axisLabel: { color: "#8a9993", fontSize: 10, formatter: (v: number) => `$${v.toFixed(0)}` },
        splitLine: { lineStyle: { color: "rgba(128,128,128,0.15)" } },
      },
      series: [
        {
          name: "总影子净值 (含未结算)",
          type: "line",
          smooth: false,
          data: pts.map((pt) => pt.equityUsd),
          lineStyle: { color: "#4dd4ac", width: 2.2 },
          areaStyle: { color: "rgba(77,212,172,0.12)" },
        },
        {
          name: "已实现净值",
          type: "line",
          smooth: false,
          data: pts.map((pt) => pt.realizedEquityUsd),
          lineStyle: { color: "#79b8ff", width: 1.5, type: "dashed" },
        },
      ],
    };
  }, [shadow]);

  const journalEquityOption: EChartsOption = useMemo(() => {
    const pts = journal?.equityCurve || [];
    return {
      tooltip: { trigger: "axis" },
      legend: { top: 0, textStyle: { color: "#9aa8a2", fontSize: 11 } },
      grid: { left: 60, right: 48, top: 32, bottom: 28 },
      xAxis: {
        type: "category",
        data: pts.map((pt) => (pt.time ? formatLocalTime(pt.time) : pt.label)),
        axisLabel: { color: "#8a9993", fontSize: 10 },
      },
      yAxis: [
        {
          type: "value",
          scale: true,
          name: "累计盈亏 ($)",
          nameTextStyle: { color: "#8a9993", fontSize: 10 },
          axisLabel: { color: "#8a9993", fontSize: 10, formatter: (v: number) => `$${v}` },
          splitLine: { lineStyle: { color: "rgba(128,128,128,0.15)" } },
        },
        {
          type: "value",
          scale: true,
          name: "累计 R",
          nameTextStyle: { color: "#8a9993", fontSize: 10 },
          axisLabel: { color: "#8a9993", fontSize: 10, formatter: (v: number) => `${v}R` },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: "累计虚拟盈亏 ($)",
          type: "line",
          yAxisIndex: 0,
          data: pts.map((pt) => pt.cumPnlUsd),
          lineStyle: { color: "#e5b95f", width: 2.2 },
          areaStyle: { color: "rgba(229,185,95,0.12)" },
        },
        {
          name: "累计 R 倍数",
          type: "line",
          yAxisIndex: 1,
          data: pts.map((pt) => pt.cumR),
          lineStyle: { color: "#4dd4ac", width: 1.8, type: "dashed" },
        },
      ],
    };
  }, [journal]);

  const openJournalTrades = useMemo(
    () => (journal?.items || []).filter((t) => t.status === "open"),
    [journal]
  );
  const closedJournalTrades = useMemo(
    () => (journal?.items || []).filter((t) => t.status === "closed"),
    [journal]
  );

  const symLivePx = livePrices[symbol.trim().toUpperCase()]?.price ?? null;

  return (
    <div>
      <PageIntro
        kicker="STRATEGY & PORTFOLIO / THREE-TRACK PAPER PORTFOLIO"
        title="三轨模拟盘与个人虚拟复盘账本"
        description="轨道 1 直连 Freqtrade 自动化模拟盘；轨道 2 独立跟踪 Smart Money ≥70 评分去重后的三屏障影子组合；轨道 3 为你提供美股 + 加密个人虚拟交易与复盘账本（强制止损 + 入场逻辑 + R 倍数核算），全程 100% 本地物理隔离。"
        actions={
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button className="button primary" onClick={() => switchTab("journal")}>
              <Plus size={13} /> 记一笔虚拟单
            </button>
            <button className="button" onClick={refreshAll}>
              <RefreshCw size={12} /> 刷新三轨数据
            </button>
          </div>
        }
      />

      {/* Top 3-Track Live Comparison Strip */}
      <section className="metrics-strip">
        <MetricItem
          label="TRACK 1 · FREQTRADE 模拟盘"
          value={dry ? `${dry.currentEquity.toFixed(2)} ${dry.stakeCurrency}` : "—"}
          note={
            dry
              ? `已实现 ${formatSignedUsd(dry.realizedPnl)} (${formatPct(dry.realizedReturnPct, 2)}) · ${dry.closedTrades} 平 / ${dry.openTradesCount} 持`
              : "读取中…"
          }
          tone={(dry?.realizedPnl ?? 0) >= 0 ? "positive" : "negative"}
        />
        <MetricItem
          label="TRACK 2 · SMART MONEY ≥70 影子组合"
          value={shadow ? formatUsd(shadow.summary.currentEquityUsd) : "—"}
          note={
            shadow
              ? `已实现 ${formatSignedUsd(shadow.summary.realizedPnlUsd)} · 胜率 ${shadow.summary.winRatePct?.toFixed(1) ?? "—"}% · PF ${shadow.summary.profitFactor ?? "—"} · ${shadow.summary.dedupedSignalCount}/${shadow.summary.rawSignalCount} 去重`
              : "读取中…"
          }
          tone={(shadow?.summary.totalPnlUsd ?? 0) >= 0 ? "positive" : "warning-text"}
        />
        <MetricItem
          label="TRACK 3 · 个人虚拟复盘账本"
          value={journal ? formatSignedUsd(journal.summary.totalPnlUsd) : "—"}
          note={
            journal
              ? `累计 ${journal.summary.totalRealizedR >= 0 ? "+" : ""}${journal.summary.totalRealizedR.toFixed(2)}R · 持仓 ${journal.summary.openTrades} / 已复盘 ${journal.summary.closedTrades}${journal.summary.winRatePct !== null ? ` · 胜率 ${journal.summary.winRatePct.toFixed(0)}%` : ""}`
              : "读取中…"
          }
          tone={(journal?.summary.totalPnlUsd ?? 0) >= 0 ? "positive" : "negative"}
        />
        <MetricItem
          label="风控纪律与物理隔离"
          value={
            journal && journal.summary.slBreachedOpenCount > 0
              ? `${journal.summary.slBreachedOpenCount} 笔触破止损`
              : "100% 虚拟隔离"
          }
          note={
            journal && journal.summary.slBreachedOpenCount > 0
              ? "轨道 3 存在市价击穿预设 SL 的持仓，请尽快复盘平仓"
              : "orderEndpointsExposed=false · 零交易所私钥"
          }
          tone={journal && journal.summary.slBreachedOpenCount > 0 ? "negative" : "positive"}
        />
      </section>

      {/* Track Switcher Tabs */}
      <div className="filter-bar section-gap">
        <span className="eyebrow">模拟盘轨道</span>
        <button
          className={`button ${activeTab === "freqtrade" ? "amber-active" : ""}`}
          onClick={() => switchTab("freqtrade")}
        >
          轨道 1 · Freqtrade 模拟盘 ({dry?.closedTrades ?? 0})
        </button>
        <button
          className={`button ${activeTab === "shadow" ? "amber-active" : ""}`}
          onClick={() => switchTab("shadow")}
        >
          轨道 2 · Smart Money ≥70 影子组合 ({shadow?.summary.totalTrades ?? 0})
        </button>
        <button
          className={`button ${activeTab === "journal" ? "amber-active" : ""}`}
          onClick={() => switchTab("journal")}
        >
          <BookOpen size={13} /> 轨道 3 · 个人虚拟复盘账本 ({journal?.summary.totalTrades ?? 0})
        </button>
      </div>

      {/* ================================================================
          TRACK 1: FREQTRADE DRY-RUN PORTFOLIO
          ================================================================ */}
      {activeTab === "freqtrade" ? (
        <>
          <div className="grid-two section-gap">
            <Panel
              kicker="TRACK 1 · FREQTRADE DRY-RUN"
              title="Freqtrade 模拟账户权益曲线"
              description="根据 tradesv3.dryrun.sqlite 真实已平仓盈亏逐笔计算"
              edge="accent"
              right={<StatusChip text="SQLITE LIVE" tone="good" />}
            >
              <EChartBox option={freqtradeEquityOption} height={240} />
            </Panel>

            <Panel
              kicker="TRACK 1 · EXECUTION METRICS"
              title="策略运行状态与统计摘要"
              edge="info"
              right={<StatusChip text={dry?.strategy || "Freqtrade"} tone="info" />}
            >
              <div className="kv-list">
                <div className="kv-row"><span>初始模拟本金</span><strong className="mono">{dry ? `${dry.startingBalance.toFixed(2)} ${dry.stakeCurrency}` : "—"}</strong></div>
                <div className="kv-row"><span>当前模拟净值</span><strong className="mono">{dry ? `${dry.currentEquity.toFixed(2)} ${dry.stakeCurrency}` : "—"}</strong></div>
                <div className="kv-row">
                  <span>已实现盈亏 / 收益率</span>
                  <strong className={`mono ${(dry?.realizedPnl ?? 0) >= 0 ? "positive" : "negative"}`}>
                    {dry ? `${formatSignedUsd(dry.realizedPnl)} (${formatPct(dry.realizedReturnPct, 3)})` : "—"}
                  </strong>
                </div>
                <div className="kv-row"><span>已平仓 / 持仓中</span><strong className="mono">{dry ? `${dry.closedTrades} / ${dry.openTradesCount}` : "—"}</strong></div>
                <div className="kv-row"><span>胜率 / 最大回撤</span><strong className="mono">{dry ? `${dry.winRatePct.toFixed(1)}% / ${dry.maxDrawdownPct.toFixed(2)}%` : "—"}</strong></div>
                <div className="kv-row"><span>模拟交易所</span><strong className="mono">{dry?.exchange || "—"}</strong></div>
              </div>
            </Panel>
          </div>

          <Panel className="section-gap" kicker="DRY-RUN TRADE LEDGER" title={`Freqtrade 真实模拟成交历史（${dry?.trades.length ?? 0} 笔）`} flush>
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>#</th>
                    <th>交易对</th>
                    <th>开仓时间 (UTC)</th>
                    <th>平仓时间 (UTC)</th>
                    <th className="right">投入</th>
                    <th className="right">开仓价</th>
                    <th className="right">平仓价</th>
                    <th className="right">盈亏 (USDT)</th>
                    <th className="right">盈亏率</th>
                    <th>进出场标签</th>
                  </tr>
                </thead>
                <tbody>
                  {(dry?.trades || []).map((t) => (
                    <tr key={t.id}>
                      <td className="mono">{t.id}</td>
                      <td><strong>{t.pair}</strong></td>
                      <td className="mono">{t.openDate.slice(0, 16)}</td>
                      <td className="mono">{t.closeDate ? t.closeDate.slice(0, 16) : "OPEN"}</td>
                      <td className="right mono">${t.stakeAmount.toFixed(2)}</td>
                      <td className="right mono">{formatPrice(t.openRate)}</td>
                      <td className="right mono">{t.closeRate ? formatPrice(t.closeRate) : "—"}</td>
                      <td className={`right mono ${t.profitAbs >= 0 ? "positive" : "negative"}`}>{formatSignedUsd(t.profitAbs)}</td>
                      <td className={`right mono ${t.profitPct >= 0 ? "positive" : "negative"}`}>{formatPct(t.profitPct)}</td>
                      <td>
                        <span className="tag">{t.enterTag}</span>{" "}
                        <span className="tag warn">{t.exitReason}</span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>
        </>
      ) : null}

      {/* ================================================================
          TRACK 2: SMART MONEY >=70 SHADOW PORTFOLIO
          ================================================================ */}
      {activeTab === "shadow" ? (
        <>
          <div className="grid-two section-gap">
            <Panel
              kicker="TRACK 2 · SMART MONEY ≥70 SHADOW PORTFOLIO"
              title="Smart Money 影子组合权益曲线"
              description="从 calib.db 实时只读投影：12h 同向冷却 + 单币并发上限去重，含 0.12% 双边费率"
              edge="accent"
              right={
                <StatusChip
                  text={shadow?.available ? `${shadow.summary.dedupedSignalCount} 笔去重 / ${shadow.summary.rawSignalCount} 原始` : "UNAVAILABLE"}
                  tone={shadow?.available ? "good" : "warn"}
                />
              }
            >
              {shadow && shadow.equityCurve.length > 0 ? (
                <EChartBox option={shadowEquityOption} height={250} />
              ) : (
                <div className="muted-text" style={{ padding: 28, textAlign: "center" }}>暂无 ≥70 分影子交易记录</div>
              )}
            </Panel>

            <Panel
              kicker="TRANSPARENT ACCOUNTING RULES"
              title="影子组合核算假设与核心指标"
              edge="info"
              right={<StatusChip text="TRIPLE BARRIER 2:1" tone="info" />}
            >
              <div className="kv-list">
                <div className="kv-row">
                  <span>初始资金 / 单笔名义本金</span>
                  <strong className="mono">
                    {formatUsd(shadow?.assumptions.startingEquityUsd ?? 10000)} / {formatUsd(shadow?.assumptions.positionNotionalUsd ?? 1000)}
                  </strong>
                </div>
                <div className="kv-row">
                  <span>已实现盈亏 / 未结算浮盈亏</span>
                  <strong className="mono">
                    <span className={(shadow?.summary.realizedPnlUsd ?? 0) >= 0 ? "positive" : "negative"}>
                      {formatSignedUsd(shadow?.summary.realizedPnlUsd)}
                    </span>
                    {" / "}
                    <span className={(shadow?.summary.unrealizedPnlUsd ?? 0) >= 0 ? "positive" : "negative"}>
                      {formatSignedUsd(shadow?.summary.unrealizedPnlUsd)}
                    </span>
                  </strong>
                </div>
                <div className="kv-row">
                  <span>胜率 / 盈亏比因子 (Profit Factor)</span>
                  <strong className="mono">
                    {shadow?.summary.winRatePct !== null && shadow?.summary.winRatePct !== undefined ? `${shadow.summary.winRatePct.toFixed(1)}%` : "—"}
                    {" · "}
                    PF {shadow?.summary.profitFactor ?? "—"}
                  </strong>
                </div>
                <div className="kv-row">
                  <span>单笔净期望 / 最大回撤</span>
                  <strong className="mono">
                    <span className={(shadow?.summary.expectancyUsd ?? 0) >= 0 ? "positive" : "negative"}>
                      {shadow?.summary.expectancyUsd !== null && shadow?.summary.expectancyUsd !== undefined
                        ? `${formatSignedUsd(shadow.summary.expectancyUsd)} (${formatPct(shadow.summary.avgNetRetPct, 2)})`
                        : "—"}
                    </span>
                    {" · "}
                    DD {shadow?.summary.maxDrawdownPct.toFixed(2) ?? "0.00"}%
                  </strong>
                </div>
                <div className="kv-row">
                  <span>三屏障止盈 / 止损 / 到期</span>
                  <strong className="mono">
                    +{shadow?.assumptions.tpPct ?? 2.4}% / {shadow?.assumptions.slPct ?? -1.2}% / {shadow?.assumptions.horizonHours ?? 24}h (费率 {shadow?.assumptions.roundTripFeePct ?? 0.12}%)
                  </strong>
                </div>
                <div className="kv-row">
                  <span>去重冷却规则</span>
                  <strong className="mono">
                    ≥{shadow?.assumptions.scoreThreshold ?? 70} 分 · {shadow?.assumptions.cooldownHours ?? 12}h 冷却 · 单币最多 {shadow?.assumptions.maxConcurrentPerCoin ?? 1} 笔
                  </strong>
                </div>
              </div>
              {shadow?.assumptions.note ? (
                <p className="muted-text" style={{ margin: "10px 0 0", fontSize: 11.5, lineHeight: 1.55 }}>
                  {shadow.assumptions.note}
                </p>
              ) : null}
            </Panel>
          </div>

          {/* Per-Coin Shadow Performance */}
          <Panel className="section-gap" kicker="SHADOW BY COIN" title="分币种影子绩效拆解" flush>
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>币种</th>
                    <th className="right">去重笔数</th>
                    <th className="right">已结算 / 持仓中</th>
                    <th className="right">胜 / 负</th>
                    <th className="right">胜率</th>
                    <th className="right">平均净收益</th>
                    <th className="right">已实现盈亏</th>
                    <th className="right">未结算估值</th>
                  </tr>
                </thead>
                <tbody>
                  {(shadow?.byCoin || []).map((c) => (
                    <tr key={c.coin}>
                      <td><strong>{c.coin}</strong></td>
                      <td className="right mono">{c.totalTrades}</td>
                      <td className="right mono">{c.closedTrades} / {c.openTrades}</td>
                      <td className="right mono">{c.winCount} / {c.lossCount}</td>
                      <td className="right mono">{c.winRatePct !== null ? `${c.winRatePct.toFixed(1)}%` : "—"}</td>
                      <td className={`right mono ${(c.avgNetRetPct ?? 0) >= 0 ? "positive" : "negative"}`}>
                        {formatPct(c.avgNetRetPct, 2)}
                      </td>
                      <td className={`right mono ${c.realizedPnlUsd >= 0 ? "positive" : "negative"}`}>
                        {formatSignedUsd(c.realizedPnlUsd)}
                      </td>
                      <td className={`right mono ${c.unrealizedPnlUsd >= 0 ? "positive" : "negative"}`}>
                        {c.openTrades > 0 ? formatSignedUsd(c.unrealizedPnlUsd) : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>

          {/* Deduplicated Shadow Trade Log */}
          <Panel
            className="section-gap"
            kicker="DEDUPLICATED SHADOW LEDGER"
            title={`Smart Money ≥70 影子成交明细（${shadow?.trades.length ?? 0} 笔）`}
            description="已过滤同币同向 12h 重复刷屏信号，防止按小时重复计入虚增胜率"
            flush
          >
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>信号时间 (本地)</th>
                    <th>标的 / 方向</th>
                    <th className="right">评分</th>
                    <th className="right">入场价</th>
                    <th className="right">TP / SL 屏障</th>
                    <th className="right">现价 / 结算价</th>
                    <th className="right">净收益 / 盈亏</th>
                    <th>状态</th>
                    <th>核心依据 & 操作</th>
                  </tr>
                </thead>
                <tbody>
                  {(shadow?.trades || []).map((t) => {
                    const badge = barrierBadge(t.status, t.barrierState, t.outcomeLabel);
                    return (
                      <tr key={t.tradeId}>
                        <td className="mono" style={{ whiteSpace: "nowrap" }}>{formatLocalTime(t.openedAt)}</td>
                        <td style={{ whiteSpace: "nowrap" }}>
                          <strong>{t.coin}</strong>{" "}
                          <span className={`tag ${t.side === "long" ? "" : "warn"}`}>{t.side.toUpperCase()}</span>
                        </td>
                        <td className="right mono warning-text"><strong>{t.score.toFixed(1)}</strong></td>
                        <td className="right mono">{formatPrice(t.entryPrice)}</td>
                        <td className="right mono" style={{ fontSize: 11, whiteSpace: "nowrap" }}>
                          <span className="positive">{formatPrice(t.tpPrice)}</span> / <span className="negative">{formatPrice(t.slPrice)}</span>
                        </td>
                        <td className="right mono">
                          {t.markOrExitPrice ? formatPrice(t.markOrExitPrice) : "—"}
                          {t.status === "open" && t.spotRetPct !== null && t.spotRetPct !== undefined && t.barrierState !== "active" ? (
                            <div className="muted-text" style={{ fontSize: 10 }}>现货 {formatPct(t.spotRetPct, 2)}</div>
                          ) : null}
                        </td>
                        <td className={`right mono ${t.pnlUsd >= 0 ? "positive" : "negative"}`} style={{ whiteSpace: "nowrap" }}>
                          <strong>{formatSignedUsd(t.pnlUsd)}</strong>
                          <div style={{ fontSize: 10.5 }}>{formatPct(t.netRetPct, 2)}</div>
                        </td>
                        <td><StatusChip text={badge.text} tone={badge.tone} /></td>
                        <td style={{ maxWidth: 280 }}>
                          <div className="muted-text" style={{ fontSize: 11.5 }}>{t.why || "—"}</div>
                          <div style={{ marginTop: 4, display: "flex", gap: 6 }}>
                            <Link
                              className="button"
                              style={{ minHeight: 22, padding: "0 7px", fontSize: 10.5 }}
                              to={`/agent?symbol=${encodeURIComponent(t.coin)}&side=${t.side}`}
                            >
                              去 AI 把关 →
                            </Link>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </Panel>
        </>
      ) : null}

      {/* ================================================================
          TRACK 3: PERSONAL VIRTUAL TRADE REVIEW JOURNAL
          ================================================================ */}
      {activeTab === "journal" ? (
        <>
          {prefillBanner ? (
            <div
              className="section-gap"
              style={{
                padding: "10px 14px",
                borderRadius: 8,
                border: "1px solid color-mix(in srgb, var(--blue) 45%, var(--line))",
                background: "color-mix(in srgb, var(--blue) 10%, var(--surface-2))",
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 12,
                fontSize: 12.5,
              }}
            >
              <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                <Link2 size={14} className="cool-text" />
                {prefillBanner}
              </span>
              <button className="button" style={{ minHeight: 24, padding: "0 8px", fontSize: 11 }} onClick={() => setPrefillBanner(null)}>
                知道了
              </button>
            </div>
          ) : null}

          {formError ? (
            <div className="agent-error section-gap">
              <AlertTriangle size={14} /> <span>{formError}</span>
            </div>
          ) : null}

          {formNotice ? (
            <div
              className="section-gap"
              style={{
                padding: "10px 14px",
                borderRadius: 8,
                border: "1px solid color-mix(in srgb, var(--accent) 45%, var(--line))",
                background: "color-mix(in srgb, var(--accent) 10%, var(--surface-2))",
                display: "flex",
                alignItems: "center",
                gap: 8,
                fontSize: 12.5,
              }}
            >
              <CheckCircle2 size={15} className="positive" />
              <span>{formNotice}</span>
            </div>
          ) : null}

          <div className="grid-two section-gap">
            {/* Left: Create Virtual Trade Plan Form */}
            <Panel
              kicker="TRACK 3 · PRE-TRADE DISCIPLINE LOG"
              title="新建虚拟交易计划（强制止损 + 入场逻辑）"
              description="仅存于本地 SQLite 复盘账本，绝不向任何交易所发送下单指令"
              edge="accent"
              right={<StatusChip text="DRY-RUN JOURNAL" tone="good" />}
            >
              <form onSubmit={handleCreateTrade} style={{ display: "flex", flexDirection: "column", gap: 11 }}>
                {/* Market & Direction */}
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                  <div style={{ display: "flex", gap: 4 }}>
                    <button
                      type="button"
                      className={`button ${market === "crypto" ? "active" : ""}`}
                      onClick={() => {
                        setMarket("crypto");
                        if ((EQUITY_PILLS as readonly string[]).includes(symbol)) setSymbol("BTC");
                      }}
                    >
                      加密 Crypto
                    </button>
                    <button
                      type="button"
                      className={`button ${market === "us_equity" ? "active" : ""}`}
                      onClick={() => {
                        setMarket("us_equity");
                        if ((CRYPTO_PILLS as readonly string[]).includes(symbol)) setSymbol("NVDA");
                      }}
                    >
                      美股 US Equity
                    </button>
                  </div>
                  <div style={{ display: "flex", gap: 4, marginLeft: "auto" }}>
                    <button
                      type="button"
                      className={`button ${side === "long" ? "amber-active" : ""}`}
                      onClick={() => setSide("long")}
                    >
                      做多 LONG
                    </button>
                    <button
                      type="button"
                      className={`button ${side === "short" ? "amber-active" : ""}`}
                      onClick={() => setSide("short")}
                    >
                      做空 SHORT
                    </button>
                  </div>
                </div>

                {/* Symbol Input + Quick Pills */}
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                  <input
                    className="input-field mono"
                    style={{ width: 96, minWidth: 84, fontWeight: 500 }}
                    value={symbol}
                    onChange={(e) => setSymbol(e.target.value.toUpperCase())}
                    placeholder="BTC"
                    required
                  />
                  {(market === "crypto" ? CRYPTO_PILLS : EQUITY_PILLS).map((s) => (
                    <button
                      key={s}
                      type="button"
                      className={`button ${symbol === s ? "active" : ""}`}
                      style={{ minHeight: 26, padding: "0 8px", fontSize: 11 }}
                      onClick={() => setSymbol(s)}
                    >
                      {s}
                    </button>
                  ))}
                  {symLivePx ? (
                    <button
                      type="button"
                      className="button"
                      style={{ minHeight: 26, padding: "0 8px", fontSize: 11, marginLeft: "auto" }}
                      onClick={() => setEntryPrice(String(symLivePx))}
                      title="填入实时快照价格"
                    >
                      填入现价 {formatPrice(symLivePx)}
                    </button>
                  ) : null}
                </div>

                {/* Entry / Mandatory SL / Optional TP */}
                <div className="grid-equal" style={{ gap: 8 }}>
                  <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                    <span className="eyebrow">入场价 Entry ($) *</span>
                    <input
                      type="number"
                      step="any"
                      className="input-field mono"
                      value={entryPrice}
                      onChange={(e) => setEntryPrice(e.target.value)}
                      placeholder={symLivePx ? String(symLivePx) : "必填"}
                      required
                    />
                  </label>
                  <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                    <span className="eyebrow negative">必填硬止损 SL ($) *</span>
                    <input
                      type="number"
                      step="any"
                      className="input-field mono"
                      value={stopLossPrice}
                      onChange={(e) => setStopLossPrice(e.target.value)}
                      placeholder={side === "long" ? "须低于入场价" : "须高于入场价"}
                      required
                    />
                  </label>
                  <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                    <span className="eyebrow positive">目标止盈 TP ($)</span>
                    <input
                      type="number"
                      step="any"
                      className="input-field mono"
                      value={takeProfitPrice}
                      onChange={(e) => setTakeProfitPrice(e.target.value)}
                      placeholder="选填（用于算 R:R）"
                    />
                  </label>
                </div>

                {/* Notional / Leverage / Tags */}
                <div className="grid-equal" style={{ gap: 8 }}>
                  <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                    <span className="eyebrow">虚拟名义仓位 ($)</span>
                    <input
                      type="number"
                      step="50"
                      className="input-field mono"
                      value={notionalUsd}
                      onChange={(e) => setNotionalUsd(e.target.value)}
                    />
                  </label>
                  <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                    <span className="eyebrow">参考杠杆倍数</span>
                    <input
                      type="number"
                      step="1"
                      min="1"
                      max="125"
                      className="input-field mono"
                      value={leverage}
                      onChange={(e) => setLeverage(e.target.value)}
                    />
                  </label>
                  <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                    <span className="eyebrow">标签（逗号分隔）</span>
                    <input
                      className="input-field"
                      value={tagsInput}
                      onChange={(e) => setTagsInput(e.target.value)}
                      placeholder="如：财报前, 突破回踩"
                    />
                  </label>
                </div>

                {/* Mandatory Thesis */}
                <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                  <span className="eyebrow">必填入场逻辑与失效条件 (Thesis ≥ 4 字) *</span>
                  <textarea
                    className="input-field"
                    rows={3}
                    style={{ height: "auto", padding: "8px 10px", resize: "vertical" }}
                    value={thesis}
                    onChange={(e) => setThesis(e.target.value)}
                    placeholder="写清楚：为什么在这里进场？什么价格/结构破位说明逻辑失效必须无条件止损？"
                    required
                  />
                </label>

                {/* Linked Context Pills */}
                {(linkedEventId || agentSessionId) ? (
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center", fontSize: 11.5 }}>
                    {agentSessionId ? <span className="tag">关联 AI 把关 #{agentSessionId.slice(0, 8)}</span> : null}
                    {linkedEventId ? (
                      <span className="tag warn">
                        关联事件：{linkedEventTitle || linkedEventId}
                      </span>
                    ) : null}
                    <button
                      type="button"
                      className="button"
                      style={{ minHeight: 22, padding: "0 7px", fontSize: 10.5 }}
                      onClick={() => {
                        setLinkedEventId("");
                        setLinkedEventTitle("");
                        setAgentSessionId("");
                      }}
                    >
                      清除关联
                    </button>
                  </div>
                ) : null}

                {/* Live Pre-Trade Risk & R:R Preview */}
                {preview ? (
                  preview.valid ? (
                    <div
                      style={{
                        padding: "9px 12px",
                        borderRadius: 6,
                        border: `1px solid ${preview.lowRr ? "var(--amber)" : "var(--line)"}`,
                        background: preview.lowRr
                          ? "color-mix(in srgb, var(--amber) 12%, var(--surface-2))"
                          : "var(--surface-2)",
                        fontSize: 12,
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
                        <span>
                          止损幅度 <strong className="mono">{preview.stopDistPct.toFixed(2)}%</strong> · 触发止损最大亏{" "}
                          <strong className="mono negative">-${preview.maxRiskUsd.toFixed(2)} (1R)</strong>
                        </span>
                        <span className="mono">
                          预期盈亏比 R:R：
                          <strong className={preview.rr === null ? "muted-text" : preview.lowRr ? "warning-text" : "positive"}>
                            {preview.rr !== null ? `${preview.rr.toFixed(2)} : 1` : "未设 TP"}
                          </strong>
                        </span>
                      </div>
                      {preview.lowRr ? (
                        <div className="warning-text" style={{ marginTop: 5, fontSize: 11.5 }}>
                          ⚠️ 当前 R:R &lt; 1.20（低盈亏比负期望区）— 仍允许记入虚拟账本供事后对照，实盘切勿低 R:R 出手。
                        </div>
                      ) : null}
                    </div>
                  ) : (
                    <div className="agent-error" style={{ margin: 0 }}>
                      <AlertTriangle size={14} /> <span>{preview.error}</span>
                    </div>
                  )
                ) : null}

                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                  <span className="muted-text" style={{ fontSize: 11, display: "inline-flex", alignItems: "center", gap: 4 }}>
                    <ShieldCheck size={13} className="positive" /> 本地虚拟账本，不连接交易所下单接口
                  </span>
                  <button
                    type="submit"
                    className="button primary"
                    disabled={submitting || (preview !== null && !preview.valid)}
                  >
                    <Plus size={13} /> {submitting ? "正在记账…" : "记入虚拟复盘账本"}
                  </button>
                </div>
              </form>
            </Panel>

            {/* Right: Cumulative Virtual PnL & R Curve + Summary */}
            <Panel
              kicker="TRACK 3 · PERSONAL PERFORMANCE & R-MULTIPLE"
              title="个人虚拟净值与累计 R 曲线"
              description="按单笔最大预设风险 (1R) 标准化评估纪律执行质量，消除仓位大小噪音"
              edge="info"
              right={
                <StatusChip
                  text={journal ? `LIVE MARKS: ${journal.livePriceCount}` : "LOADING"}
                  tone="info"
                />
              }
            >
              {journal && journal.equityCurve.length > 1 ? (
                <EChartBox option={journalEquityOption} height={240} />
              ) : (
                <div style={{ padding: "36px 16px", textAlign: "center" }} className="muted-text">
                  <TrendingUp size={24} style={{ opacity: 0.45, marginBottom: 8 }} />
                  <div>记录并平仓复盘你的第一笔虚拟单后，此处将绘制累计虚拟盈亏 ($) 与累计 R 倍数双轴曲线。</div>
                </div>
              )}

              <div className="kv-list" style={{ marginTop: 12 }}>
                <div className="kv-row">
                  <span>已实现盈亏 / 当前浮盈亏</span>
                  <strong className="mono">
                    <span className={(journal?.summary.realizedPnlUsd ?? 0) >= 0 ? "positive" : "negative"}>
                      {formatSignedUsd(journal?.summary.realizedPnlUsd)}
                    </span>
                    {" / "}
                    <span className={(journal?.summary.unrealizedPnlUsd ?? 0) >= 0 ? "positive" : "negative"}>
                      {formatSignedUsd(journal?.summary.unrealizedPnlUsd)}
                    </span>
                  </strong>
                </div>
                <div className="kv-row">
                  <span>累计已实现 R / 笔均 R</span>
                  <strong className="mono">
                    {journal ? `${journal.summary.totalRealizedR >= 0 ? "+" : ""}${journal.summary.totalRealizedR.toFixed(2)}R` : "—"}
                    {" · "}
                    {journal?.summary.avgRealizedR !== null && journal?.summary.avgRealizedR !== undefined
                      ? `${journal.summary.avgRealizedR >= 0 ? "+" : ""}${journal.summary.avgRealizedR.toFixed(2)}R`
                      : "—"}
                  </strong>
                </div>
                <div className="kv-row">
                  <span>Profit Factor / 最大回撤 / 低 R:R 告警单</span>
                  <strong className="mono">
                    PF {journal?.summary.profitFactor ?? "—"} · DD ${journal?.summary.maxDrawdownUsd.toFixed(2) ?? "0.00"} · 低R:R {journal?.summary.lowRrCount ?? 0} 笔
                  </strong>
                </div>
              </div>
            </Panel>
          </div>

          {/* Open Virtual Trades (Live Mark-to-Market + Inline Close Review) */}
          <Panel
            className="section-gap"
            kicker="OPEN VIRTUAL POSITIONS · 实时市价盯市"
            title={`持仓中虚拟单（${openJournalTrades.length} 笔）`}
            description="市价自动同步自 opportunities.json（加密）与 equities.json（美股 26 核标的），击穿预设 SL 时自动标红提醒"
            flush
          >
            {openJournalTrades.length === 0 ? (
              <div style={{ padding: 24, textAlign: "center" }} className="muted-text">
                当前暂无持仓中的虚拟单，可在上方新建计划或从「AI 开仓把关」一键带入。
              </div>
            ) : (
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>时间</th>
                      <th>标的 / 方向</th>
                      <th className="right">入场 / 现价</th>
                      <th className="right">硬止损 SL / 止盈 TP</th>
                      <th className="right">1R 风险 / R:R</th>
                      <th className="right">实时浮盈亏 / R</th>
                      <th>入场逻辑与关联</th>
                      <th className="right">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {openJournalTrades.map((t) => (
                      <React.Fragment key={t.id}>
                        <tr>
                          <td className="mono" style={{ whiteSpace: "nowrap" }}>{formatLocalTime(t.createdAt)}</td>
                          <td style={{ whiteSpace: "nowrap" }}>
                            <strong>{t.symbol}</strong>{" "}
                            <span className={`tag ${t.side === "long" ? "" : "warn"}`}>{t.side.toUpperCase()}</span>
                            <div className="muted-text" style={{ fontSize: 10 }}>{t.market === "us_equity" ? "US EQUITY" : "CRYPTO"} · ${t.notionalUsd}</div>
                          </td>
                          <td className="right mono" style={{ whiteSpace: "nowrap" }}>
                            <div>{formatPrice(t.entryPrice)}</div>
                            <div className="muted-text" style={{ fontSize: 11 }}>现 {t.markPrice ? formatPrice(t.markPrice) : "无实时报价"}</div>
                          </td>
                          <td className="right mono" style={{ whiteSpace: "nowrap", fontSize: 11.5 }}>
                            <div className="negative">SL {formatPrice(t.stopLossPrice)} ({t.stopDistancePct.toFixed(2)}%)</div>
                            <div className="positive">TP {t.takeProfitPrice ? formatPrice(t.takeProfitPrice) : "未设"}</div>
                          </td>
                          <td className="right mono" style={{ whiteSpace: "nowrap" }}>
                            <div className="negative">-${t.maxRiskUsd.toFixed(2)}</div>
                            <div className={t.rrRatio !== null && t.rrRatio < 1.2 ? "warning-text" : "muted-text"} style={{ fontSize: 11 }}>
                              R:R {t.rrRatio !== null ? t.rrRatio.toFixed(2) : "—"}
                            </div>
                          </td>
                          <td className={`right mono ${(t.unrealizedPnlUsd ?? 0) >= 0 ? "positive" : "negative"}`} style={{ whiteSpace: "nowrap" }}>
                            <strong>{t.unrealizedPnlUsd !== null ? formatSignedUsd(t.unrealizedPnlUsd) : "—"}</strong>
                            <div style={{ fontSize: 11 }}>
                              {t.unrealizedPnlPct !== null ? formatPct(t.unrealizedPnlPct, 2) : "—"}
                              {t.unrealizedR !== null ? ` (${t.unrealizedR >= 0 ? "+" : ""}${t.unrealizedR.toFixed(2)}R)` : ""}
                            </div>
                            {t.slBreached ? <StatusChip text="已击穿止损!" tone="bad" /> : null}
                            {!t.slBreached && t.tpReached ? <StatusChip text="已触及止盈" tone="good" /> : null}
                          </td>
                          <td style={{ maxWidth: 280 }}>
                            <div style={{ fontSize: 12 }}>{t.thesis}</div>
                            {t.rrWarning ? <div className="warning-text" style={{ fontSize: 10.5, marginTop: 2 }}>⚠️ {t.rrWarning}</div> : null}
                            <div className="tag-row" style={{ marginTop: 4 }}>
                              {t.tags.map((tg) => <span className="tag" key={tg}>{tg}</span>)}
                              {t.linkedEventTitle || t.linkedEventId ? (
                                <span className="tag warn">事件: {t.linkedEventTitle || t.linkedEventId}</span>
                              ) : null}
                              {t.agentSessionId ? (
                                <span className="tag">AI#{t.agentSessionId.slice(0, 8)}</span>
                              ) : null}
                            </div>
                          </td>
                          <td className="right" style={{ whiteSpace: "nowrap" }}>
                            <div style={{ display: "flex", gap: 6, justifyContent: "flex-end" }}>
                              <button
                                className="button primary"
                                style={{ minHeight: 26, padding: "0 9px", fontSize: 11 }}
                                onClick={() => openCloseDrawer(t)}
                              >
                                平仓复盘
                              </button>
                              <button
                                className="button"
                                style={{ minHeight: 26, padding: "0 7px" }}
                                title="删除记录"
                                disabled={actionBusyId === t.id}
                                onClick={() => void handleDeleteTrade(t)}
                              >
                                <Trash2 size={12} />
                              </button>
                            </div>
                          </td>
                        </tr>
                        {closingTradeId === t.id ? (
                          <tr>
                            <td colSpan={8} style={{ background: "var(--surface-2)", padding: "12px 16px" }}>
                              <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "flex-end" }}>
                                <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                                  <span className="eyebrow">平仓价 Exit ($) *</span>
                                  <input
                                    type="number"
                                    step="any"
                                    className="input-field mono"
                                    style={{ width: 130 }}
                                    value={closeExitPrice}
                                    onChange={(e) => setCloseExitPrice(e.target.value)}
                                  />
                                </label>
                                <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                                  <span className="eyebrow">离场原因</span>
                                  <select
                                    className="select-field"
                                    value={closeExitReason}
                                    onChange={(e) => setCloseExitReason(e.target.value)}
                                  >
                                    {Object.entries(EXIT_REASON_LABELS).map(([k, lbl]) => (
                                      <option key={k} value={k}>{lbl}</option>
                                    ))}
                                  </select>
                                </label>
                                <label style={{ display: "flex", flexDirection: "column", gap: 4, flex: 1, minWidth: 220 }}>
                                  <span className="eyebrow">事后复盘教训（为什么赚/亏？下次如何改进？）</span>
                                  <input
                                    className="input-field"
                                    value={closeLesson}
                                    onChange={(e) => setCloseLesson(e.target.value)}
                                    placeholder="例如：严格按计划止损，避免死撑；或追高导致盈亏比偏低"
                                  />
                                </label>
                                <button
                                  className="button primary"
                                  disabled={actionBusyId === t.id}
                                  onClick={() => void handleConfirmClose(t.id)}
                                >
                                  确认平仓存档
                                </button>
                                <button className="button" onClick={() => setClosingTradeId(null)}>取消</button>
                              </div>
                            </td>
                          </tr>
                        ) : null}
                      </React.Fragment>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>

          {/* Closed Virtual Trades Review Ledger */}
          <Panel
            className="section-gap"
            kicker="CLOSED REVIEW LEDGER · 历史复盘档案"
            title={`已平仓复盘记录（${closedJournalTrades.length} 笔）`}
            flush
          >
            {closedJournalTrades.length === 0 ? (
              <div style={{ padding: 24, textAlign: "center" }} className="muted-text">
                暂无已平仓的复盘记录，完成平仓结算后将自动归档到此台账。
              </div>
            ) : (
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>平仓时间</th>
                      <th>标的 / 方向</th>
                      <th className="right">入场 → 平仓</th>
                      <th className="right">实现盈亏 ($)</th>
                      <th className="right">实现 R 倍数</th>
                      <th>离场标签</th>
                      <th>入场逻辑 & 复盘教训</th>
                      <th className="right">删除</th>
                    </tr>
                  </thead>
                  <tbody>
                    {closedJournalTrades.map((t) => (
                      <tr key={t.id}>
                        <td className="mono" style={{ whiteSpace: "nowrap" }}>{formatLocalTime(t.exitAt || t.updatedAt)}</td>
                        <td style={{ whiteSpace: "nowrap" }}>
                          <strong>{t.symbol}</strong>{" "}
                          <span className={`tag ${t.side === "long" ? "" : "warn"}`}>{t.side.toUpperCase()}</span>
                        </td>
                        <td className="right mono" style={{ whiteSpace: "nowrap" }}>
                          {formatPrice(t.entryPrice)} → {formatPrice(t.exitPrice)}
                        </td>
                        <td className={`right mono ${(t.realizedPnlUsd ?? 0) >= 0 ? "positive" : "negative"}`} style={{ whiteSpace: "nowrap" }}>
                          <strong>{formatSignedUsd(t.realizedPnlUsd)}</strong>
                          <div style={{ fontSize: 10.5 }}>{formatPct(t.realizedPnlPct, 2)}</div>
                        </td>
                        <td className={`right mono ${(t.realizedR ?? 0) >= 0 ? "positive" : "negative"}`}>
                          <strong>{t.realizedR !== null ? `${t.realizedR >= 0 ? "+" : ""}${t.realizedR.toFixed(2)}R` : "—"}</strong>
                        </td>
                        <td><span className="tag">{EXIT_REASON_LABELS[t.exitReason || "other"] || t.exitReason || "已平仓"}</span></td>
                        <td style={{ maxWidth: 320 }}>
                          <div style={{ fontSize: 11.5 }}><strong>逻辑：</strong>{t.thesis}</div>
                          {t.reviewLesson ? (
                            <div className="cool-text" style={{ fontSize: 11.5, marginTop: 3 }}><strong>复盘：</strong>{t.reviewLesson}</div>
                          ) : null}
                        </td>
                        <td className="right">
                          <button
                            className="button"
                            style={{ minHeight: 24, padding: "0 7px" }}
                            disabled={actionBusyId === t.id}
                            onClick={() => void handleDeleteTrade(t)}
                          >
                            <Trash2 size={12} />
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>
        </>
      ) : null}
    </div>
  );
}
