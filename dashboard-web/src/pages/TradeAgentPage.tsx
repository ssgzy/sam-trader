/**
 * AI 开仓把关 & 100x 全仓防爆仓裁决台页面 (`/agent` · TradeAgentPage.tsx)
 *
 * 页面结构：
 * - 顶部控制栏：切换「新开仓把关 / 已持仓急救」、选择标的、模型（V4-Pro / Flash）、同步 OKX 实盘只读本金与单笔亏损红线。
 * - 左栏（Python 定量硬风控区）：1 秒内展示一票否决结论、100x 全仓安全滑块 vs 习惯 5% 滑块对比、一键复制入场/止损/止盈表、五维因子红绿灯、历史记录。
 * - 右栏（DeepSeek 首席风控官推演区）：实时折叠/展开 V4 深度思考链 (CoT)、流式 Markdown 报告与多轮自由追问。
 */
import React, { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  AlertTriangle,
  BookOpen,
  Bot,
  Check,
  ChevronDown,
  ChevronRight,
  ClipboardCheck,
  Copy,
  History,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Target,
} from "lucide-react";
import { useApi } from "../lib/api";
import { deriveMyRiskViewState } from "../lib/myriskState";
import { EIGHT_PRETRADE_QUESTIONS } from "../lib/reasoningChainData";
import {
  hydrateLastAgentSessionOnce,
  loadAgentHistorySession,
  sendAgentFollowup,
  startAgentAnalyze,
  updateAgentForm,
  useAgentStore,
} from "../lib/agentStore";
import { formatLocalTime, formatPct, formatPrice, formatSignedUsd, formatUsd } from "../lib/format";
import { PageIntro, Panel, StatusChip } from "../components/Ui";
import type {
  AgentEnvelope,
  AgentHistoryItem,
  AgentStatusData,
  MyRiskData,
  PredictionsData,
  SmartMoneyEnvelope,
} from "../types/api";

const QUICK_SYMBOLS = ["BTC", "ETH", "SOL", "HYPE", "DOGE", "NVDA", "SPY", "ANT", "SKHY"] as const;

function renderInlineFormatted(text: string): React.ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return parts.map((seg, idx) => {
    if (seg.startsWith("**") && seg.endsWith("**") && seg.length > 4) {
      return <strong key={idx}>{seg.slice(2, -2)}</strong>;
    }
    if (seg.startsWith("`") && seg.endsWith("`") && seg.length > 2) {
      return (
        <code key={idx} className="agent-inline-code mono">
          {seg.slice(1, -1)}
        </code>
      );
    }
    return <React.Fragment key={idx}>{seg}</React.Fragment>;
  });
}

/** 轻量级 Markdown 渲染器：把 DeepSeek 输出的标题、加粗、行内代码、列表与引用块渲染成排版清晰的卡片内容 */
function AgentMarkdown({ text }: { text: string }) {
  const lines = text.split("\n");
  return (
    <div className="agent-md">
      {lines.map((raw, idx) => {
        const line = raw.trimEnd();
        if (!line.trim()) return <div key={idx} style={{ height: 6 }} />;
        if (line.startsWith("#### ")) {
          return <h5 key={idx}>{renderInlineFormatted(line.slice(5))}</h5>;
        }
        if (line.startsWith("### ")) {
          return <h4 key={idx}>{renderInlineFormatted(line.slice(4))}</h4>;
        }
        if (line.startsWith("## ")) {
          return <h3 key={idx}>{renderInlineFormatted(line.slice(3))}</h3>;
        }
        if (line.startsWith("> ")) {
          return (
            <blockquote key={idx} className="agent-quote">
              {renderInlineFormatted(line.slice(2))}
            </blockquote>
          );
        }
        if (/^[-*]\s+/.test(line.trimStart())) {
          const indent = line.length - line.trimStart().length;
          return (
            <div key={idx} className="agent-li" style={{ paddingLeft: 14 + indent * 6 }}>
              <span className="agent-li__dot">•</span>
              <span>{renderInlineFormatted(line.trimStart().slice(2))}</span>
            </div>
          );
        }
        if (/^\d+\.\s+/.test(line.trimStart())) {
          const m = line.trimStart().match(/^(\d+\.)\s+(.*)$/);
          if (m) {
            return (
              <div key={idx} className="agent-li">
                <span className="mono warning-text" style={{ fontSize: 11.5 }}>{m[1]}</span>
                <span>{renderInlineFormatted(m[2])}</span>
              </div>
            );
          }
        }
        return <p key={idx}>{renderInlineFormatted(line)}</p>;
      })}
    </div>
  );
}

/** 可一键复制的价格按钮：点击即可把精确入场价 / 硬止损价 / 止盈价复制到剪贴板，方便去交易所填条件单 */
function CopyablePrice({ value, tone = "" }: { value: number; tone?: string }) {
  const [copied, setCopied] = useState(false);
  const formatted = formatPrice(value);
  return (
    <button
      type="button"
      className={`copy-px mono ${tone}`}
      title="点击复制价格"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(String(value));
          setCopied(true);
          setTimeout(() => setCopied(false), 1200);
        } catch {
          setCopied(false);
        }
      }}
    >
      <span>{formatted}</span>
      {copied ? <Check size={11} className="positive" /> : <Copy size={11} className="muted-text" />}
    </button>
  );
}

export function TradeAgentPage() {
  const [searchParams] = useSearchParams();
  const store = useAgentStore();
  const {
    mode,
    symbol,
    side,
    capitalUsd,
    contractLeverage,
    capAutoSynced,
    maxRiskPct,
    model,
    posEntryPrice,
    posSide,
    posSliderPct,
    question,
    sessionId,
    quant,
    messages,
    reasoningText,
    showReasoning,
    streaming,
    errorMsg,
    completedRevision,
  } = store;

  const [followupInput, setFollowupInput] = useState<string>("");
  const [showEightDrawer, setShowEightDrawer] = useState<boolean>(false);
  const [checkedQs, setCheckedQs] = useState<Record<string, boolean>>({});

  const statusRes = useApi<AgentEnvelope<AgentStatusData>>("/api/agent/status", 30000);
  const historyRes = useApi<AgentEnvelope<{ items: AgentHistoryItem[] }>>("/api/agent/history", 60000);
  const myriskRes = useApi<SmartMoneyEnvelope<MyRiskData>>("/api/smart-money/myrisk", 30000);
  const predRes = useApi<SmartMoneyEnvelope<PredictionsData>>("/api/smart-money/predictions?status=open", 30000);
  const okxView = deriveMyRiskViewState(myriskRes);
  const okxData = myriskRes.data?.data;
  const symbolOpenPredictions = (predRes.data?.data?.items || []).filter(
    (p) => p.coin === symbol.trim().toUpperCase()
  );

  // 内部滚动容器引用：用于让思考链和对话仅在各自小框内自动贴底滚动，绝不劫持外层整个网页的上下滑动
  const chatBodyRef = useRef<HTMLDivElement | null>(null);
  const reasoningPreRef = useRef<HTMLPreElement | null>(null);
  const chatPinnedRef = useRef<boolean>(true);
  const reasoningPinnedRef = useRef<boolean>(true);
  const prevRevRef = useRef<number>(completedRevision);

  // 支持从其他页面（如「12 · 风控中心」持仓一键急救按钮）通过 URL 参数带入标的、开仓均价与滑块；同时在首次进入时恢复上次会话
  useEffect(() => {
    const qSym = searchParams.get("symbol");
    const qMode = searchParams.get("mode");
    const qSide = searchParams.get("side");
    const qEntry = searchParams.get("entry");
    const qSlider = searchParams.get("slider");
    const qPosSide = searchParams.get("posSide");
    const hasExplicitParams = Boolean(qSym || qMode || qSide || qEntry || qSlider || qPosSide);

    const patch: Parameters<typeof updateAgentForm>[0] = {};
    if (qSym) patch.symbol = qSym.toUpperCase();
    if (qMode === "position_rescue" || qMode === "new_trade") patch.mode = qMode;
    if (qSide === "long" || qSide === "short" || qSide === "auto") patch.side = qSide;
    if (qEntry) patch.posEntryPrice = qEntry;
    if (qSlider) patch.posSliderPct = qSlider;
    if (qPosSide === "long" || qPosSide === "short") patch.posSide = qPosSide;
    if (Object.keys(patch).length > 0) {
      updateAgentForm(patch);
    }

    hydrateLastAgentSessionOnce({ syncForm: !hasExplicitParams });
  }, [searchParams]);

  // Refresh history & status whenever an in-flight background stream finishes
  useEffect(() => {
    if (completedRevision !== prevRevRef.current) {
      prevRevRef.current = completedRevision;
      historyRes.refresh();
      statusRes.refresh();
    }
  }, [completedRevision]);

  // Auto-sync live OKX total equity & matched symbol leverage on load ONLY when snapshot is verified fresh
  useEffect(() => {
    const eq = okxData?.account?.totalEquityUsd;
    if (!capAutoSynced && okxView.isFreshLive && eq && eq >= 50) {
      const matched = (okxData?.positions || []).find((p) => p.symbol === symbol);
      updateAgentForm({
        capitalUsd: String(Math.round(eq * 100) / 100),
        ...(matched && matched.leverage >= 1 ? { contractLeverage: Math.round(matched.leverage) } : {}),
        capAutoSynced: true,
      });
    }
  }, [okxData, okxView.isFreshLive, capAutoSynced, symbol]);

  // Scroll ONLY the inner reasoning <pre> (never window!) when user hasn't scrolled up inside it
  useEffect(() => {
    const el = reasoningPreRef.current;
    if (el && reasoningPinnedRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [reasoningText]);

  // Scroll ONLY the inner chat body (never window!) when user hasn't scrolled up inside it
  useEffect(() => {
    const el = chatBodyRef.current;
    if (el && chatPinnedRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [messages]);

  const handleAnalyze = async (e?: React.FormEvent) => {
    e?.preventDefault();
    chatPinnedRef.current = true;
    reasoningPinnedRef.current = true;
    await startAgentAnalyze();
  };

  const handleSendFollowup = async (e: React.FormEvent) => {
    e.preventDefault();
    const msg = followupInput.trim();
    if (!msg || !sessionId || streaming) return;
    setFollowupInput("");
    chatPinnedRef.current = true;
    reasoningPinnedRef.current = true;
    await sendAgentFollowup(msg);
  };

  const deepseekConnected = Boolean(statusRes.data?.data?.deepseekConfigured);
  const historyList = historyRes.data?.data?.items || [];

  return (
    <div>
      <PageIntro
        kicker="WORKSPACE / AI TRADE GATE & ANTI-LIQUIDATION AGENT"
        title="AI 开仓把关 & 100x 全仓防爆仓裁决台"
        description="先由 Python 实时拉取多周期 K 线与全站链上/衍生品/宏观快照完成硬风控一票否决和 100x 全仓安全滑块测算，再由 DeepSeek V4 Pro / Flash 进行魔鬼代言人式交叉推演，杜绝半山腰追单与浮亏死撑。"
        actions={
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <button
              type="button"
              className={`button ${showEightDrawer ? "amber-active" : ""}`}
              onClick={() => setShowEightDrawer((v) => !v)}
            >
              <ClipboardCheck size={13} /> 下单前 8 问速查卡
            </button>
            {okxView.isFreshLive && okxData?.account ? (
              <StatusChip
                text={`OKX 实盘只读: $${okxData.account.totalEquityUsd.toFixed(2)} (${okxData.positions.length} 持仓)`}
                tone="info"
              />
            ) : okxView.kind === "stale" ? (
              <StatusChip text="OKX 快照已过期 · 请看原生端" tone="bad" />
            ) : okxView.kind === "error" && okxData?.configured !== false ? (
              <StatusChip text="OKX 快照异常" tone="bad" />
            ) : null}
            <StatusChip
              text={deepseekConnected ? "DEEPSEEK V4 CONNECTED" : "PYTHON 定量引擎在线 · 待填 DEEPSEEK KEY"}
              tone={deepseekConnected ? "good" : "warn"}
            />
          </div>
        }
      />

      {/* Collapsible 8-Question Institutional Reasoning Drawer */}
      {showEightDrawer ? (
        <Panel
          className="section-gap"
          kicker="AOYING REASONING CHAIN · 下单前 30 秒必过自检"
          title="熬鹰 5 步制度推理链 · 8 问速查卡（答不出 Q2/Q3/Q4 严禁按锚点博弈下单）"
          edge="warn"
          right={
            <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
              <button
                type="button"
                className="button"
                style={{ minHeight: 26, padding: "0 9px", fontSize: 11 }}
                onClick={() => setCheckedQs({})}
              >
                重置勾选
              </button>
              <Link
                className="button"
                style={{ minHeight: 26, padding: "0 9px", fontSize: 11 }}
                to="/calibration?tab=handbook"
              >
                打开完整 12 约束手册 →
              </Link>
            </div>
          }
        >
          <div className="grid-equal">
            {EIGHT_PRETRADE_QUESTIONS.map((q) => {
              const checked = Boolean(checkedQs[q.code]);
              return (
                <label
                  key={q.code}
                  style={{
                    display: "flex",
                    alignItems: "flex-start",
                    gap: 10,
                    padding: "10px 12px",
                    borderRadius: 6,
                    border: `1px solid ${checked ? "var(--green)" : q.critical ? "color-mix(in srgb, var(--amber) 45%, var(--line))" : "var(--line)"}`,
                    background: "var(--surface-2)",
                    cursor: "pointer",
                  }}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => setCheckedQs((prev) => ({ ...prev, [q.code]: !prev[q.code] }))}
                    style={{ marginTop: 3 }}
                  />
                  <div style={{ fontSize: 12 }}>
                    <div>
                      <span className={`mono ${q.critical ? "warning-text" : "muted-text"}`} style={{ marginRight: 6 }}>
                        {q.code}
                      </span>
                      <strong>{q.label}</strong>
                      {q.critical ? (
                        <span className="mono negative" style={{ marginLeft: 6, fontSize: 10.5 }}>[必答红线]</span>
                      ) : null}
                    </div>
                    <div className="muted-text" style={{ marginTop: 3, fontSize: 11.5 }}>{q.prompt}</div>
                  </div>
                </label>
              );
            })}
          </div>
        </Panel>
      ) : null}

      {/* Active Institutional Anchors Strip for Selected Symbol (from predictions.db) */}
      {symbolOpenPredictions.length > 0 ? (
        <div
          style={{
            marginBottom: 14,
            padding: "10px 14px",
            borderRadius: 8,
            border: "1px solid var(--line)",
            background: "var(--surface-2)",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
            flexWrap: "wrap",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", fontSize: 12 }}>
            <span className="eyebrow" style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
              <Target size={13} className="warning-text" />
              {symbol} 生效制度锚点（将自动注入 DeepSeek 推演）：
            </span>
            {symbolOpenPredictions.map((p) => (
              <span
                key={p.id}
                className="mono"
                style={{
                  padding: "3px 8px",
                  borderRadius: 5,
                  border: "1px solid var(--line)",
                  background: "var(--surface-3)",
                }}
              >
                #{p.id} <strong className={p.expectDir === "long" ? "positive" : "negative"}>{p.expectDir.toUpperCase()}</strong>{" "}
                锚点 {formatPrice(p.anchor)} ({p.anchorSrc}) → 目标 {formatPrice(p.expectPx)}
                {p.invalidatePx ? ` · 失效 ${formatPrice(p.invalidatePx)}` : ""} · 剩 {Math.max(0, p.hoursRemaining).toFixed(1)}h
              </span>
            ))}
          </div>
          <Link className="button" style={{ minHeight: 26, padding: "0 9px", fontSize: 11 }} to="/calibration?tab=forecast">
            查看对答案台账 →
          </Link>
        </div>
      ) : null}

      {/* Top Control Form */}
      <Panel className="agent-form-panel">
        <form onSubmit={handleAnalyze} className="agent-form">
          <div className="agent-form__row">
            {/* Mode Switch */}
            <div className="agent-field">
              <span className="eyebrow">审查模式</span>
              <div style={{ display: "flex", gap: 6 }}>
                <button
                  type="button"
                  className={`button ${mode === "new_trade" ? "amber-active" : ""}`}
                  onClick={() => updateAgentForm({ mode: "new_trade" })}
                >
                  <ShieldCheck size={13} /> 新开仓把关
                </button>
                <button
                  type="button"
                  className={`button ${mode === "position_rescue" ? "amber-active" : ""}`}
                  onClick={() => updateAgentForm({ mode: "position_rescue" })}
                >
                  <ShieldAlert size={13} /> 已持仓急救（防死撑）
                </button>
              </div>
            </div>

            {/* Symbol Input & Quick Pills */}
            <div className="agent-field" style={{ flex: 1, minWidth: 260 }}>
              <span className="eyebrow">交易标的（支持任意加密币种或 26 美股）</span>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                <input
                  className="input-field mono"
                  style={{ width: 112, minWidth: 96, fontWeight: 500 }}
                  value={symbol}
                  onChange={(e) => updateAgentForm({ symbol: e.target.value.toUpperCase() })}
                  placeholder="如 BTC"
                />
                {QUICK_SYMBOLS.map((s) => (
                  <button
                    key={s}
                    type="button"
                    className={`button ${symbol === s ? "active" : ""}`}
                    style={{ minHeight: 30, padding: "0 9px", fontSize: 11.5 }}
                    onClick={() => updateAgentForm({ symbol: s })}
                  >
                    {s}
                  </button>
                ))}
              </div>
            </div>

            {/* Model Switch */}
            <div className="agent-field">
              <span className="eyebrow">推理模型（最新 V4 双档）</span>
              <select
                className="select-field"
                value={model}
                onChange={(e) => updateAgentForm({ model: e.target.value as "deepseek-v4-pro" | "deepseek-flash" })}
              >
                <option value="deepseek-v4-pro">DeepSeek-V4-Pro（旗舰深度把关 · 默认）</option>
                <option value="deepseek-flash">DeepSeek-V4.1-Flash（极速响应）</option>
              </select>
            </div>
          </div>

          {mode === "position_rescue" ? (
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", padding: "6px 10px", border: "1px solid var(--line)", borderRadius: 6, background: "var(--surface-3)" }}>
              <span className="eyebrow">OKX 实时持仓一键带入：</span>
              {okxView.kind === "loading" ? (
                <span className="muted-text" style={{ fontSize: 12 }}>正在同步 OKX 只读持仓快照…</span>
              ) : okxView.kind === "error" ? (
                <span className="negative" style={{ fontSize: 12 }}>
                  快照异常（{okxView.errorMessage}），请对照 OKX 原生客户端手动填入开仓价与滑块
                </span>
              ) : okxView.kind === "stale" ? (
                <span className="warning-text" style={{ fontSize: 12 }}>
                  ⚠️ 快照已过期（{okxView.staleReason}），不自动判定空仓，请以 OKX 原生客户端为准
                </span>
              ) : okxView.canShowConfirmedFlat ? (
                <span className="mono positive" style={{ fontSize: 12 }}>
                  当前 OKX 空仓（0 笔合约持仓 · 新鲜快照已核验）
                </span>
              ) : (
                (okxData?.positions || []).map((p) => (
                  <button
                    key={p.instId + p.side + p.marginMode}
                    type="button"
                    className="button"
                    style={{ minHeight: 26, padding: "0 9px", fontSize: 11.5 }}
                    onClick={() =>
                      updateAgentForm({
                        symbol: p.symbol,
                        posSide: p.side,
                        contractLeverage: Math.round(p.leverage || 100),
                        posEntryPrice: String(p.entryPrice),
                        posSliderPct: String(
                          Math.round(((p.marginUsd / Math.max(1, okxData?.account?.totalEquityUsd || Number(capitalUsd) || 1000)) * 100) * 100) / 100 ||
                            p.equivSlider100xPct
                        ),
                      })
                    }
                  >
                    {p.symbol} {p.side.toUpperCase()} · {p.leverage}x · 开仓 ${p.entryPrice} · 全仓敞口 {p.equivSlider100xPct}x
                  </button>
                ))
              )}
            </div>
          ) : null}

          <div className="agent-form__row">
            {mode === "new_trade" ? (
              <div className="agent-field">
                <span className="eyebrow">意向方向</span>
                <div style={{ display: "flex", gap: 6 }}>
                  <button
                    type="button"
                    className={`button ${side === "long" ? "active" : ""}`}
                    onClick={() => updateAgentForm({ side: "long" })}
                  >
                    我想做多 LONG
                  </button>
                  <button
                    type="button"
                    className={`button ${side === "short" ? "active" : ""}`}
                    onClick={() => updateAgentForm({ side: "short" })}
                  >
                    我想做空 SHORT
                  </button>
                  <button
                    type="button"
                    className={`button ${side === "auto" ? "active" : ""}`}
                    onClick={() => updateAgentForm({ side: "auto" })}
                  >
                    客观判断方向
                  </button>
                </div>
              </div>
            ) : (
              <>
                <div className="agent-field">
                  <span className="eyebrow">当前被套 / 持仓方向</span>
                  <div style={{ display: "flex", gap: 6 }}>
                    <button
                      type="button"
                      className={`button ${posSide === "long" ? "active" : ""}`}
                      onClick={() => updateAgentForm({ posSide: "long" })}
                    >
                      持有多单 LONG
                    </button>
                    <button
                      type="button"
                      className={`button ${posSide === "short" ? "active" : ""}`}
                      onClick={() => updateAgentForm({ posSide: "short" })}
                    >
                      持有空单 SHORT
                    </button>
                  </div>
                </div>
                <div className="agent-field">
                  <span className="eyebrow">你的开仓均价 ($)</span>
                  <input
                    type="number"
                    step="any"
                    className="input-field mono"
                    style={{ width: 140, minWidth: 120 }}
                    value={posEntryPrice}
                    onChange={(e) => updateAgentForm({ posEntryPrice: e.target.value })}
                    placeholder="必填开仓价"
                  />
                </div>
                <div className="agent-field">
                  <span className="eyebrow">已拉 100x 全仓滑块 (%)</span>
                  <input
                    type="number"
                    step="0.5"
                    className="input-field mono"
                    style={{ width: 120, minWidth: 100 }}
                    value={posSliderPct}
                    onChange={(e) => updateAgentForm({ posSliderPct: e.target.value })}
                  />
                </div>
              </>
            )}

            <div className="agent-field">
              <span className="eyebrow">
                全仓总资金 (USDT)
                {okxData?.account?.totalEquityUsd ? (
                  <button
                    type="button"
                    style={{ marginLeft: 6, border: 0, background: "none", color: "var(--blue)", cursor: "pointer", padding: 0, fontSize: 10.5 }}
                    onClick={() => updateAgentForm({ capitalUsd: String(okxData.account!.totalEquityUsd) })}
                    title="同步你的 OKX 实时账户权益"
                  >
                    [同步OKX]
                  </button>
                ) : null}
              </span>
              <input
                type="number"
                step="10"
                className="input-field mono"
                style={{ width: 126, minWidth: 110 }}
                value={capitalUsd}
                onChange={(e) => updateAgentForm({ capitalUsd: e.target.value })}
              />
            </div>

            <div className="agent-field">
              <span className="eyebrow">合约杠杆倍数</span>
              <select
                className="select-field mono"
                value={contractLeverage}
                onChange={(e) => updateAgentForm({ contractLeverage: Number(e.target.value) })}
              >
                <option value={10}>10x 全仓</option>
                <option value={20}>20x 全仓</option>
                <option value={50}>50x 全仓</option>
                <option value={75}>75x 全仓</option>
                <option value={100}>100x 全仓（默认）</option>
                <option value={125}>125x 全仓</option>
              </select>
            </div>

            <div className="agent-field">
              <span className="eyebrow">单笔最大亏损红线</span>
              <select
                className="select-field mono"
                value={maxRiskPct}
                onChange={(e) => updateAgentForm({ maxRiskPct: Number(e.target.value) })}
              >
                <option value={1.5}>全账户 1.5%（极稳）</option>
                <option value={2.0}>全账户 2.0%（标准推荐）</option>
                <option value={3.0}>全账户 3.0%（上限）</option>
              </select>
            </div>

            <div className="agent-field" style={{ flex: 1, minWidth: 220 }}>
              <span className="eyebrow">补充你的想法 / 疑问（选填）</span>
              <div style={{ display: "flex", gap: 8 }}>
                <input
                  className="input-field"
                  style={{ flex: 1, minWidth: 140 }}
                  value={question}
                  onChange={(e) => updateAgentForm({ question: e.target.value })}
                  placeholder={
                    mode === "position_rescue"
                      ? "例如：已经扛了 4 小时了，等反弹再砍还是现在直接砍？"
                      : "例如：我看 15m 好像在筑底，现在能现价直接进吗？"
                  }
                />
                <button type="submit" className="button primary" disabled={streaming}>
                  <Sparkles size={13} />
                  {streaming ? "正在审查推演…" : mode === "position_rescue" ? "立即急救诊断" : "开始风控把关"}
                </button>
              </div>
            </div>
          </div>
        </form>
        {errorMsg ? (
          <div className="agent-error">
            <AlertTriangle size={14} /> <span>{errorMsg}</span>
          </div>
        ) : null}
      </Panel>

      {/* Split-Screen Main Area: Left Quantitative Gate Card | Right DeepSeek Streaming Chat */}
      <div className="agent-split section-gap">
        {/* LEFT COLUMN: Quantitative Verdict, 100x Cross Anti-Liquidation Box, Exact Price Levels & Factors */}
        <div className="agent-left">
          {quant ? (
            <>
              {/* 1. Giant Verdict Banner */}
              <div className={`verdict-card ${quant.verdictTone}`}>
                <div className="verdict-card__head">
                  <div>
                    <span className="eyebrow">
                      {quant.symbol} · {quant.evaluatedSide === "long" ? "做多 LONG 审查" : "做空 SHORT 审查"} · {quant.dataSource.toUpperCase()} · 快照 {formatLocalTime(quant.asOf).slice(11, 19)}
                    </span>
                    <h3>{quant.verdictLabel}</h3>
                  </div>
                  <div className="right">
                    <span className="eyebrow">多维共振分</span>
                    <div className="mono" style={{ fontSize: 24, fontWeight: 500 }}>
                      {quant.alignmentScore}<small style={{ fontSize: 12 }}>/100</small>
                    </div>
                  </div>
                </div>

                {quant.vetoReasons.length > 0 ? (
                  <ul className="verdict-reasons">
                    {quant.vetoReasons.map((r, i) => (
                      <li key={i}>{r}</li>
                    ))}
                  </ul>
                ) : (
                  <p style={{ margin: "8px 0 0", fontSize: 12.5, color: "var(--text-soft)" }}>
                    多周期趋势、盈亏比（{quant.levels.activeRr}）与外部雷区检查通过，但开仓瞬间必须同步勾选交易所硬止损触发价。
                  </p>
                )}

                {quant.accountWarnings && quant.accountWarnings.length > 0 ? (
                  <div
                    style={{
                      marginTop: 10,
                      padding: "8px 10px",
                      borderRadius: 6,
                      border: "1px solid var(--line)",
                      background: "var(--surface-2)",
                      fontSize: 12,
                      lineHeight: 1.55,
                    }}
                  >
                    {quant.accountWarnings.map((w, idx) => (
                      <div key={idx}>{w}</div>
                    ))}
                  </div>
                ) : null}
              </div>

              {/* 1.5 Live OKX Position Card (whenever user currently holds this symbol on OKX) */}
              {quant.matchedOkxPosition ? (
                <Panel
                  kicker="OKX LIVE POSITION · 你的实盘当前持仓与杠杆透视"
                  title={`${quant.matchedOkxPosition.instId} · ${quant.matchedOkxPosition.side.toUpperCase()} · 合约设置 ${quant.matchedOkxPosition.leverage}x (${quant.matchedOkxPosition.marginMode.toUpperCase()})`}
                  edge="info"
                >
                  <div className="grid-equal">
                    <div className="kv-row">
                      <span>占用保证金 / 折合本金敞口</span>
                      <strong className="mono">
                        ${quant.matchedOkxPosition.marginUsd.toFixed(2)}（名义 {formatUsd(quant.matchedOkxPosition.notionalUsd)} = {quant.matchedOkxPosition.equivSlider100xPct}x 本金）
                      </strong>
                    </div>
                    <div className="kv-row">
                      <span>开仓均价 / 实时浮盈亏</span>
                      <strong className={`mono ${quant.matchedOkxPosition.unrealizedPnlUsd >= 0 ? "positive" : "negative"}`}>
                        {formatPrice(quant.matchedOkxPosition.entryPrice)} · {formatSignedUsd(quant.matchedOkxPosition.unrealizedPnlUsd)} ({formatPct(quant.matchedOkxPosition.accountPnlPct)})
                      </strong>
                    </div>
                    <div className="kv-row">
                      <span>实盘已挂止损 / 止盈</span>
                      <strong className={`mono ${quant.matchedOkxPosition.hasStopLossOrder ? "positive" : "negative"}`}>
                        SL {quant.matchedOkxPosition.stopLossPrices.map((p) => formatPrice(p)).join("/") || "未挂"} · TP {quant.matchedOkxPosition.takeProfitPrices.map((p) => formatPrice(p)).join("/") || "未挂"}
                      </strong>
                    </div>
                    <div className="kv-row">
                      <span>全仓强平价 / 强平距离</span>
                      <strong className="mono warning-text">
                        {quant.matchedOkxPosition.liqPrice ? `${formatPrice(quant.matchedOkxPosition.liqPrice)} (距 ${quant.matchedOkxPosition.distToLiqPct}%)` : "—"}
                      </strong>
                    </div>
                  </div>
                </Panel>
              ) : null}

              {/* 2. Position Rescue Live Status (if in rescue mode) */}
              {quant.positionRescue ? (
                <Panel
                  kicker="POSITION RESCUE · 当前持仓全仓风险透视"
                  title={`已开 ${quant.positionRescue.slider100xPct}% 滑块（实质 ${quant.positionRescue.effectiveLeverage}x 全账户杠杆）`}
                  edge="warn"
                >
                  <div className="grid-equal">
                    <div className="kv-row">
                      <span>全账户真实浮盈亏</span>
                      <strong className={`mono ${quant.positionRescue.accountPnlPct >= 0 ? "positive" : "negative"}`}>
                        {formatPct(quant.positionRescue.accountPnlPct)} ({formatSignedUsd(quant.positionRescue.accountPnlUsd)})
                      </strong>
                    </div>
                    <div className="kv-row">
                      <span>全账户 100% 归零强平价</span>
                      <strong className="mono negative">
                        {formatPrice(quant.positionRescue.crossLiqPrice)} (仅距 {quant.positionRescue.distanceToLiqPct}%)
                      </strong>
                    </div>
                  </div>
                </Panel>
              ) : null}

              {/* 3. Cross-Margin Anti-Liquidation Slider Comparison */}
              <Panel
                kicker={`${quant.sizing100xCross.contractLeverage ?? 100}x CROSS-MARGIN GUARD · 穿透滑块与真实敞口换算`}
                title={`${quant.sizing100xCross.contractLeverage ?? 100}x 全仓以损定仓安全滑块推算 vs 习惯 ${quant.sizing100xCross.habitSliderPct}% 滑块对比`}
                edge="info"
              >
                <div className="sizing-compare">
                  <div className="sizing-box safe">
                    <span className="eyebrow">
                      {quant.sizing100xCross.contractLeverage ?? 100}x 下以损定仓建议滑块
                      {quant.verdict === "NO_TRADE" ? "（理论推算值 · 当前盘面禁开）" : ""}
                    </span>
                    <strong className="mono positive" style={{ fontSize: 26 }}>
                      ≤ {quant.sizing100xCross.safeSliderPct}%
                    </strong>
                    <div className="mono muted-text" style={{ fontSize: 11.5 }}>
                      {quant.sizing100xCross.safeMarginUsd ? `约需保证金 $${quant.sizing100xCross.safeMarginUsd} · ` : ""}
                      名义仓位 {formatUsd(quant.sizing100xCross.safeNotionalUsd)}（{quant.sizing100xCross.safeEffectiveLeverage}x 本金）
                    </div>
                    <div className="mono" style={{ fontSize: 12, marginTop: 4 }}>
                      打止损仅亏全账户：<strong className="positive">-{quant.sizing100xCross.safeStopAccountLossPct}% (-${quant.sizing100xCross.safeStopAccountLossUsd})</strong>
                    </div>
                  </div>

                  <div className="sizing-box danger">
                    <span className="eyebrow">
                      若在 {quant.sizing100xCross.contractLeverage ?? 100}x 下拉 {quant.sizing100xCross.habitSliderPct}% 滑块
                    </span>
                    <strong className="mono negative" style={{ fontSize: 20 }}>
                      打止损立亏 -{quant.sizing100xCross.habitStopAccountLossPct}% (-${quant.sizing100xCross.habitStopAccountLossUsd})
                    </strong>
                    <div className="mono muted-text" style={{ fontSize: 11.5 }}>
                      名义仓位高达 {formatUsd(quant.sizing100xCross.habitNotionalUsd)}（{quant.sizing100xCross.habitEffectiveLeverage ?? 5} 倍本金敞口）
                    </div>
                    <div className="mono negative" style={{ fontSize: 12, marginTop: 4 }}>
                      死撑不设止损 → <strong>{formatPrice(quant.sizing100xCross.habitCrossLiqPrice)} 全账户 100% 归零！</strong>
                    </div>
                  </div>
                </div>
              </Panel>

              {/* 4. Exact Entry / Stop-Loss / Take-Profit Execution Table */}
              <Panel
                kicker="QUANTITATIVE EXECUTION LEVELS · 点击价格一键复制"
                title="精确入场位、必填硬止损与分批止盈表"
                flush
                right={
                  <Link
                    className="button primary"
                    style={{ minHeight: 28, padding: "0 10px", fontSize: 11.5 }}
                    to={`/portfolio?tab=journal&symbol=${encodeURIComponent(quant.symbol)}&side=${encodeURIComponent(quant.evaluatedSide)}&market=${encodeURIComponent(quant.marketType === "us_equity" ? "us_equity" : "crypto")}&entry=${encodeURIComponent(String(quant.levels.recommendedEntry))}&sl=${encodeURIComponent(String(quant.levels.hardStopLoss))}&tp=${encodeURIComponent(String(quant.levels.tp1))}${sessionId ? `&sessionId=${encodeURIComponent(sessionId)}` : ""}`}
                  >
                    <BookOpen size={12} /> 记入虚拟复盘账本
                  </Link>
                }
              >
                <table className="data-table">
                  <tbody>
                    <tr>
                      <td>当前实时现价</td>
                      <td className="right">
                        <CopyablePrice value={quant.levels.currentPrice} />
                        {quant.change24hPct !== null ? (
                          <span className={`mono ${quant.change24hPct >= 0 ? "positive" : "negative"}`} style={{ marginLeft: 8, fontSize: 11.5 }}>
                            ({formatPct(quant.change24hPct)})
                          </span>
                        ) : null}
                      </td>
                    </tr>
                    <tr>
                      <td>
                        <strong>建议入场执行方式</strong>
                        <div className="muted-text" style={{ fontSize: 11 }}>
                          {quant.canMarketEnter ? "满足盈亏比，允许现价或轻度回踩进" : "严禁现价追单！仅允许在挂单区间等待"}
                        </div>
                      </td>
                      <td className="right">
                        {quant.canMarketEnter ? (
                          <CopyablePrice value={quant.levels.currentPrice} tone="positive" />
                        ) : (
                          <span className="mono warning-text">
                            {formatPrice(quant.levels.limitEntryZone[0])} ~ {formatPrice(quant.levels.limitEntryZone[1])}
                          </span>
                        )}
                      </td>
                    </tr>
                    <tr>
                      <td>
                        <strong className="negative">必填同单硬止损 (SL)</strong>
                        <div className="muted-text" style={{ fontSize: 11 }}>
                          止损幅度 {quant.levels.stopDistancePct}% · 破位无条件认赔禁补仓
                        </div>
                      </td>
                      <td className="right">
                        <CopyablePrice value={quant.levels.hardStopLoss} tone="negative" />
                      </td>
                    </tr>
                    <tr>
                      <td>
                        <strong className="positive">第一止盈 TP1（减半仓 + 止损推保本）</strong>
                      </td>
                      <td className="right">
                        <CopyablePrice value={quant.levels.tp1} tone="positive" />
                      </td>
                    </tr>
                    <tr>
                      <td>
                        <strong className="positive">第二止盈 TP2（波段目标位）</strong>
                      </td>
                      <td className="right">
                        <CopyablePrice value={quant.levels.tp2} tone="positive" />
                      </td>
                    </tr>
                    <tr>
                      <td>预期盈亏比 (R:R)</td>
                      <td className="right mono">
                        <strong>现价 {quant.levels.rrAtMarket}</strong> · 挂单 <strong className="cool-text">{quant.levels.rrAtLimit}</strong>
                      </td>
                    </tr>
                    <tr>
                      <td>关键支撑 S1 / S2 · 阻力 R1 / R2</td>
                      <td className="right mono" style={{ fontSize: 11.5 }}>
                        S: {formatPrice(quant.levels.s1)} / {formatPrice(quant.levels.s2)} · R: {formatPrice(quant.levels.r1)} / {formatPrice(quant.levels.r2)}
                      </td>
                    </tr>
                  </tbody>
                </table>
              </Panel>

              {/* 5. 5-Dimension Factor Traffic Lights */}
              <Panel kicker="MULTI-FACTOR MATRIX" title="五维因子交叉验证红绿灯">
                <div className="kv-list">
                  {quant.factors.map((f) => (
                    <div className="factor-row" key={f.key}>
                      <div className="factor-row__top">
                        <strong>{f.label}</strong>
                        <StatusChip
                          text={f.status === "green" ? "支持同向" : f.status === "red" ? "高危冲突" : "中性观察"}
                          tone={f.status === "green" ? "good" : f.status === "red" ? "bad" : "warn"}
                        />
                      </div>
                      <div className="muted-text" style={{ fontSize: 12 }}>{f.detail}</div>
                    </div>
                  ))}
                </div>
              </Panel>

              {/* 6. Phase 5A Empirical Risk Injection Context (Calibration + Event Study + Personal Journal) */}
              {(quant.calibrationContext || quant.eventStudyContext || quant.personalJournalContext) ? (
                <Panel
                  kicker="PHASE 5A EMPIRICAL RISK INJECTION · 已自动注入 DEEPSEEK 推演"
                  title="Phase 5A 实证风控注入上下文"
                  edge={quant.calibrationContext?.scoreInverted ? "warn" : "info"}
                  right={
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                      {quant.calibrationContext?.scoreInverted ? (
                        <StatusChip text="V1 评分倒挂告警" tone="bad" />
                      ) : null}
                      {quant.eventStudyContext && quant.eventStudyContext.matchedCount > 0 ? (
                        <StatusChip
                          text={`催化匹配 ${quant.eventStudyContext.matchedCount} 条`}
                          tone={(quant.eventStudyContext.maxVolAmpRatio ?? 0) >= 1.5 ? "warn" : "info"}
                        />
                      ) : null}
                    </div>
                  }
                >
                  <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                    {/* 6.1 Calibration Context */}
                    {quant.calibrationContext ? (() => {
                      const cal = quant.calibrationContext;
                      const v2 = cal.v2Calibration;
                      return (
                        <div
                          style={{
                            padding: "10px 12px",
                            borderRadius: 6,
                            border: `1px solid ${cal.scoreInverted ? "color-mix(in srgb, var(--red) 45%, var(--line))" : "var(--line)"}`,
                            background: "var(--surface-2)",
                            display: "flex",
                            flexDirection: "column",
                            gap: 7,
                          }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                            <strong style={{ fontSize: 12.5 }}>① 评分校准实证 (Calibration)</strong>
                            <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                              <span className="mono muted-text" style={{ fontSize: 11 }}>
                                eval {cal.scoreEvalCount} / log {cal.scoreLogCount}
                              </span>
                              <StatusChip
                                text={cal.scoreInverted ? "SCORE INVERTED" : cal.available ? "CALIBRATED" : "N/A"}
                                tone={cal.scoreInverted ? "bad" : cal.available ? "good" : "neutral"}
                              />
                            </div>
                          </div>

                          {cal.scoreInversionWarning ? (
                            <div className="negative" style={{ fontSize: 11.5, lineHeight: 1.5 }}>
                              <AlertTriangle size={12} style={{ verticalAlign: "middle", marginRight: 5 }} />
                              {cal.scoreInversionWarning}
                            </div>
                          ) : null}

                          {cal.positiveIcDimensions.length > 0 || cal.negativeIcDimensions.length > 0 ? (
                            <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
                              {cal.positiveIcDimensions.length > 0 ? (
                                <div className="tag-row" style={{ alignItems: "center" }}>
                                  <span className="eyebrow" style={{ marginRight: 2 }}>正 IC 有效:</span>
                                  {cal.positiveIcDimensions.map((d) => (
                                    <span key={d.dimension} className="tag good mono" style={{ fontSize: 10.5 }}>
                                      {d.dimension} {d.onlineIc !== null ? `+${d.onlineIc.toFixed(3)}` : ""}
                                    </span>
                                  ))}
                                </div>
                              ) : null}
                              {cal.negativeIcDimensions.length > 0 ? (
                                <div className="tag-row" style={{ alignItems: "center" }}>
                                  <span className="eyebrow" style={{ marginRight: 2 }}>负 IC 噪音:</span>
                                  {cal.negativeIcDimensions.map((d) => (
                                    <span key={d.dimension} className="tag bad mono" style={{ fontSize: 10.5 }}>
                                      {d.dimension} {d.onlineIc !== null ? d.onlineIc.toFixed(3) : ""}
                                    </span>
                                  ))}
                                </div>
                              ) : null}
                            </div>
                          ) : null}

                          {cal.symbolOnlineStats ? (
                            <div className="mono muted-text" style={{ fontSize: 11 }}>
                              {cal.symbolOnlineStats.coin} 线上回看 (n={cal.symbolOnlineStats.count}): WR{" "}
                              {cal.symbolOnlineStats.winRatePct !== null ? `${cal.symbolOnlineStats.winRatePct.toFixed(1)}%` : "—"} · Net EV{" "}
                              <span className={(cal.symbolOnlineStats.netEvPct ?? 0) >= 0 ? "positive" : "negative"}>
                                {formatPct(cal.symbolOnlineStats.netEvPct, 3)}
                              </span>
                            </div>
                          ) : null}

                          {cal.hasV2Calibration && v2 ? (
                            <div
                              className="mono"
                              style={{
                                padding: "6px 8px",
                                borderRadius: 5,
                                border: "1px solid var(--line)",
                                background: "var(--surface-3)",
                                fontSize: 11,
                                lineHeight: 1.5,
                              }}
                            >
                              <div style={{ display: "flex", justifyContent: "space-between", gap: 6, flexWrap: "wrap" }}>
                                <span className="cool-text">
                                  V2 影子校准 ({v2.version || "v2"} · Shadow-Only)
                                </span>
                                {v2.inversionAlert?.v2InversionResolved ? (
                                  <span className="positive">
                                    倒挂已修复 (OOS 价差 {formatPct(v2.inversionAlert.oosV2SpreadPct, 3)})
                                  </span>
                                ) : null}
                              </div>
                              {v2.v2Weights ? (
                                <div className="muted-text">
                                  有效权重:{" "}
                                  {Object.entries(v2.v2Weights)
                                    .filter(([, w]) => w > 0)
                                    .map(([k, w]) => `${k}=${w}`)
                                    .join(" · ")}
                                  {v2.metricsSummary?.v2OosIc !== null && v2.metricsSummary?.v2OosIc !== undefined
                                    ? ` · OOS IC ${v2.metricsSummary.v1OosIc?.toFixed(3) ?? "—"}→+${v2.metricsSummary.v2OosIc.toFixed(3)}`
                                    : ""}
                                  {v2.metricsSummary?.v2PurgedOosIc !== null && v2.metricsSummary?.v2PurgedOosIc !== undefined
                                    ? ` · Purged +${v2.metricsSummary.v2PurgedOosIc.toFixed(3)}`
                                    : ""}
                                </div>
                              ) : null}
                            </div>
                          ) : null}
                        </div>
                      );
                    })() : null}

                    {/* 6.2 Event Study Context */}
                    {quant.eventStudyContext ? (() => {
                      const es = quant.eventStudyContext;
                      return (
                        <div
                          style={{
                            padding: "10px 12px",
                            borderRadius: 6,
                            border: "1px solid var(--line)",
                            background: "var(--surface-2)",
                            display: "flex",
                            flexDirection: "column",
                            gap: 7,
                          }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                            <strong style={{ fontSize: 12.5 }}>② 事件研究催化匹配 (Event Study)</strong>
                            <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                              {es.maxVolAmpRatio !== null ? (
                                <span
                                  className={`mono ${es.maxVolAmpRatio >= 1.5 ? "warning-text" : "muted-text"}`}
                                  style={{ fontSize: 11 }}
                                >
                                  最大波动放大 {es.maxVolAmpRatio.toFixed(2)}x
                                </span>
                              ) : null}
                              <span className="mono muted-text" style={{ fontSize: 11 }}>
                                匹配 {es.matchedCount} / 扫描 {es.eventsScanned}
                              </span>
                            </div>
                          </div>

                          {es.matchedCatalysts.length > 0 ? (
                            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                              {es.matchedCatalysts.slice(0, 4).map((c) => (
                                <div
                                  key={c.eventId}
                                  style={{
                                    padding: "6px 8px",
                                    borderRadius: 5,
                                    border: "1px solid var(--line)",
                                    background: "var(--surface-3)",
                                    fontSize: 11.5,
                                  }}
                                >
                                  <div style={{ display: "flex", justifyContent: "space-between", gap: 6, flexWrap: "wrap" }}>
                                    <span style={{ fontWeight: 500 }}>
                                      <span
                                        className={`tag ${c.timing === "upcoming" ? "warn" : ""}`}
                                        style={{ marginRight: 5, fontSize: 10 }}
                                      >
                                        {c.timing === "upcoming"
                                          ? `T-${Math.abs(c.hoursAway).toFixed(0)}h`
                                          : `T+${Math.abs(c.hoursAway).toFixed(0)}h`}
                                      </span>
                                      {c.title}
                                    </span>
                                    <span className="tag mono" style={{ fontSize: 10 }}>
                                      {c.categoryLabel} (n={c.sampleCount})
                                    </span>
                                  </div>
                                  <div className="mono muted-text" style={{ fontSize: 11, marginTop: 4, display: "flex", gap: 10, flexWrap: "wrap" }}>
                                    <span>
                                      24h均值:{" "}
                                      <strong className={(c.ret24hAvgPct ?? 0) >= 0 ? "positive" : "negative"}>
                                        {c.ret24hAvgPct !== null ? formatPct(c.ret24hAvgPct, 2) : "—"}
                                      </strong>
                                    </span>
                                    <span>
                                      MFE/MAE:{" "}
                                      <span className="positive">{c.mfe24hAvgPct !== null ? `+${c.mfe24hAvgPct.toFixed(1)}%` : "—"}</span>
                                      /
                                      <span className="negative">{c.mae24hAvgPct !== null ? `${c.mae24hAvgPct.toFixed(1)}%` : "—"}</span>
                                    </span>
                                    <span>
                                      波动:{" "}
                                      <strong className={(c.volAmpRatio ?? 0) >= 1.5 ? "warning-text" : ""}>
                                        {c.volAmpRatio !== null ? `${c.volAmpRatio.toFixed(2)}x` : "—"}
                                      </strong>
                                    </span>
                                    <span>范围: {c.matchScope}</span>
                                  </div>
                                </div>
                              ))}
                            </div>
                          ) : (
                            <div className="muted-text" style={{ fontSize: 11.5 }}>
                              当前窗口内无匹配的标的/宏观催化事件（已校准 {es.calibratedCategories} 类事件模型）。
                            </div>
                          )}
                        </div>
                      );
                    })() : null}

                    {/* 6.3 Personal Journal Context */}
                    {quant.personalJournalContext ? (() => {
                      const pj = quant.personalJournalContext;
                      return (
                        <div
                          style={{
                            padding: "10px 12px",
                            borderRadius: 6,
                            border: "1px solid var(--line)",
                            background: "var(--surface-2)",
                            display: "flex",
                            flexDirection: "column",
                            gap: 6,
                          }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                            <strong style={{ fontSize: 12.5 }}>③ 个人复盘账本记忆 (Personal Journal)</strong>
                            <Link
                              to="/portfolio?tab=journal"
                              className="mono cool-text"
                              style={{ fontSize: 11 }}
                            >
                              打开虚拟账本 →
                            </Link>
                          </div>

                          {pj.hasHistory ? (
                            <>
                              <div className="mono" style={{ fontSize: 11.5, display: "flex", gap: 12, flexWrap: "wrap" }}>
                                <span>
                                  已平仓 <strong>{pj.closedTrades}</strong> 笔 (持仓 {pj.openTrades})
                                </span>
                                <span>
                                  胜率{" "}
                                  <strong>{pj.winRatePct !== null ? `${pj.winRatePct.toFixed(1)}%` : "—"}</strong>
                                </span>
                                <span>
                                  均 R{" "}
                                  <strong className={(pj.avgRealizedR ?? 0) >= 0 ? "positive" : "negative"}>
                                    {pj.avgRealizedR !== null ? `${pj.avgRealizedR >= 0 ? "+" : ""}${pj.avgRealizedR.toFixed(2)}R` : "—"}
                                  </strong>
                                </span>
                                <span>
                                  累计{" "}
                                  <strong className={pj.realizedPnlUsd >= 0 ? "positive" : "negative"}>
                                    {formatSignedUsd(pj.realizedPnlUsd)} ({pj.totalRealizedR >= 0 ? "+" : ""}{pj.totalRealizedR.toFixed(2)}R)
                                  </strong>
                                </span>
                              </div>

                              {pj.symbolStats && pj.symbolStats.totalTrades > 0 ? (
                                <div className="mono muted-text" style={{ fontSize: 11 }}>
                                  本标的 {pj.symbolStats.symbol}: {pj.symbolStats.closedTrades} 平 / {pj.symbolStats.openTrades} 持 · 胜率{" "}
                                  {pj.symbolStats.winRatePct !== null ? `${pj.symbolStats.winRatePct.toFixed(1)}%` : "—"} · 均 R{" "}
                                  {pj.symbolStats.avgRealizedR !== null ? `${pj.symbolStats.avgRealizedR >= 0 ? "+" : ""}${pj.symbolStats.avgRealizedR.toFixed(2)}R` : "—"}
                                </div>
                              ) : null}

                              {pj.lowRrLossCount > 0 || pj.lowRrCount > 0 ? (
                                <div className="warning-text" style={{ fontSize: 11.5 }}>
                                  <AlertTriangle size={12} style={{ verticalAlign: "middle", marginRight: 5 }} />
                                  低盈亏比纪律提醒：历史共登记 {pj.lowRrCount} 笔低 R:R (&lt;1.2) 交易
                                  {pj.lowRrLossCount > 0 ? `，其中 ${pj.lowRrLossCount} 笔最终亏损，请严守高 R:R 入场！` : "，实盘务必保持 R:R ≥ 1.2。"}
                                </div>
                              ) : null}

                              {pj.recentLessons.length > 0 ? (
                                <div style={{ display: "flex", flexDirection: "column", gap: 4, marginTop: 2 }}>
                                  <span className="eyebrow">近期复盘教训提醒 (review_lesson)</span>
                                  {pj.recentLessons.slice(0, 3).map((ls) => (
                                    <div
                                      key={ls.tradeId}
                                      style={{
                                        padding: "5px 8px",
                                        borderRadius: 5,
                                        border: "1px solid var(--line)",
                                        background: "var(--surface-3)",
                                        fontSize: 11.5,
                                      }}
                                    >
                                      <span className="mono muted-text" style={{ marginRight: 6 }}>
                                        [{ls.symbol} {ls.side.toUpperCase()}
                                        {ls.realizedR !== null ? ` ${ls.realizedR >= 0 ? "+" : ""}${ls.realizedR.toFixed(2)}R` : ""}]
                                      </span>
                                      <span>{ls.lesson}</span>
                                    </div>
                                  ))}
                                </div>
                              ) : null}
                            </>
                          ) : (
                            <div className="muted-text" style={{ fontSize: 11.5 }}>
                              个人虚拟复盘账本暂无历史平仓记录（0 笔）— 记入并复盘首笔虚拟单后，你的胜率、均 R 与复盘教训将自动注入 DeepSeek 风控上下文。
                            </div>
                          )}
                        </div>
                      );
                    })() : null}
                  </div>
                </Panel>
              ) : null}
            </>
          ) : (
            <Panel kicker="READY FOR AUDIT" title="选择标的与方向后点击「开始风控把关」">
              <p className="muted-text" style={{ margin: 0, lineHeight: 1.65 }}>
                系统将即时拉取该标的 <strong>15m / 1H / 4H / 1D 实时 K 线</strong>，结合 <strong>Smart Money 六维评分、CoinGlass 费率与清算、Hyperliquid 5 大巨鲸仓位、WS 逐笔流与未来宏观/财报雷区</strong>，在 1 秒内输出硬风控裁决、100x 全仓安全滑块上限与精确入场/止损/止盈价。
              </p>
            </Panel>
          )}

          {/* Recent History List */}
          <Panel
            kicker="LOCAL AUDIT LOG"
            title={`最近风控把关记录 (${historyList.length})`}
            flush
          >
            {historyList.length === 0 ? (
              <div style={{ padding: 18 }} className="muted-text">暂无历史记录，发起第一次把关后将自动归档。</div>
            ) : (
              <div className="agent-history-list">
                {historyList.slice(0, 10).map((item) => (
                  <button
                    key={item.sessionId}
                    type="button"
                    className={`agent-history-item ${sessionId === item.sessionId ? "active" : ""}`}
                    onClick={() => void loadAgentHistorySession(item.sessionId)}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <History size={12} className="muted-text" />
                      <strong>{item.symbol}</strong>
                      <span className="tag">{item.evaluatedSide.toUpperCase()}</span>
                      <StatusChip text={item.verdict} tone={item.verdictTone} />
                    </div>
                    <div className="mono muted-text" style={{ fontSize: 11 }}>
                      滑块≤{item.safeSliderPct}% · SL {formatPrice(item.hardStopLoss)} · {formatLocalTime(item.createdAt).slice(5, 16)}
                    </div>
                  </button>
                ))}
              </div>
            )}
          </Panel>
        </div>

        {/* RIGHT COLUMN: DeepSeek Chief Risk Officer Streaming Reasoning & Multi-Turn Chat */}
        <div className="agent-right">
          <div className="agent-chat-card">
            <div className="agent-chat__head">
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <Bot size={16} className="warning-text" />
                <strong>DeepSeek 首席风控官推演与问答</strong>
              </div>
              <span className="tag">{model}</span>
            </div>

            {!deepseekConnected ? (
              <div className="agent-key-banner">
                <strong>待配置 DeepSeek API Key（保存即生效，无需重启容器）：</strong>
                <code className="mono">
                  printf &apos;DEEPSEEK_API_KEY=sk-你的密钥\n&apos; &gt; /srv/sam-trader/secrets/agent/deepseek.env &amp;&amp; chmod 600 /srv/sam-trader/secrets/agent/deepseek.env
                </code>
              </div>
            ) : null}

            <div
              ref={chatBodyRef}
              className="agent-chat__body"
              onScroll={(e) => {
                const el = e.currentTarget;
                chatPinnedRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 64;
              }}
            >
              {reasoningText ? (
                <div className="agent-reasoning">
                  <button
                    type="button"
                    className="agent-reasoning__toggle"
                    onClick={() => updateAgentForm({ showReasoning: !showReasoning })}
                  >
                    {showReasoning ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                    <span>DeepSeek V4 深度思考链（Chain of Thought）</span>
                  </button>
                  {showReasoning ? (
                    <pre
                      ref={reasoningPreRef}
                      className="agent-reasoning__text"
                      onScroll={(e) => {
                        const el = e.currentTarget;
                        reasoningPinnedRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
                      }}
                    >
                      {reasoningText}
                    </pre>
                  ) : null}
                </div>
              ) : null}

              {messages.length === 0 ? (
                <div className="agent-empty-chat">
                  <p style={{ margin: 0 }}>
                    在上方选择你想操作的币种/美股与方向，点击 <strong>「开始风控把关」</strong>。
                  </p>
                  <p className="muted-text" style={{ margin: "8px 0 0", fontSize: 12 }}>
                    出结果后，你可在此窗口继续自由追问（如：「如果半夜插针到支撑位还能挂单接吗？」或「我现在被套单要不要砍一半？」）。
                  </p>
                </div>
              ) : (
                messages.map((m, idx) => (
                  <div key={idx} className={`agent-msg ${m.role}`}>
                    <div className="agent-msg__role">
                      {m.role === "user" ? "你的提问" : "首席风控官 (DeepSeek)"}
                    </div>
                    {m.role === "assistant" ? (
                      m.content ? (
                        <AgentMarkdown text={m.content} />
                      ) : (
                        <span className="muted-text mono">正在结合全量因子深度思考中…</span>
                      )
                    ) : (
                      <div style={{ whiteSpace: "pre-wrap" }}>{m.content}</div>
                    )}
                  </div>
                ))
              )}
            </div>

            <form className="agent-chat__foot" onSubmit={handleSendFollowup}>
              <input
                className="input-field"
                style={{ flex: 1 }}
                disabled={!sessionId || streaming}
                value={followupInput}
                onChange={(e) => setFollowupInput(e.target.value)}
                placeholder={
                  sessionId
                    ? "随时追问（如：过了1小时现在怎么样？每次追问会自动重拉最新 K 线与实盘快照）…"
                    : "请先点击上方「开始风控把关」生成当前标的快照…"
                }
              />
              <button type="submit" className="button primary" disabled={!sessionId || streaming || !followupInput.trim()}>
                <Send size={13} /> 发送追问
              </button>
            </form>
          </div>
        </div>
      </div>
    </div>
  );
}
