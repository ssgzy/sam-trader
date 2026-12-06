import React, { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  AlertTriangle,
  Bot,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  History,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { fetchJson, useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice, formatSignedUsd, formatUsd } from "../lib/format";
import { PageIntro, Panel, StatusChip } from "../components/Ui";
import type {
  AgentEnvelope,
  AgentHistoryItem,
  AgentQuantGate,
  AgentSessionDetail,
  AgentStatusData,
  MyRiskData,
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
  const [mode, setMode] = useState<"new_trade" | "position_rescue">(() =>
    searchParams.get("mode") === "position_rescue" ? "position_rescue" : "new_trade"
  );
  const [symbol, setSymbol] = useState<string>(() => (searchParams.get("symbol") || "BTC").toUpperCase());
  const [side, setSide] = useState<"long" | "short" | "auto">(() => {
    const s = searchParams.get("side");
    return s === "long" || s === "short" ? s : "long";
  });
  const [capitalUsd, setCapitalUsd] = useState<string>(() => window.localStorage.getItem("sam-agent-cap") || "1000");
  const [capAutoSynced, setCapAutoSynced] = useState<boolean>(false);
  const [maxRiskPct, setMaxRiskPct] = useState<number>(() => Number(window.localStorage.getItem("sam-agent-risk") || "2.0"));
  const [model, setModel] = useState<"deepseek-v4-pro" | "deepseek-flash">("deepseek-v4-pro");

  // Position rescue inputs
  const [posEntryPrice, setPosEntryPrice] = useState<string>(() => searchParams.get("entry") || "");
  const [posSide, setPosSide] = useState<"long" | "short">(() =>
    searchParams.get("posSide") === "short" ? "short" : "long"
  );
  const [posSliderPct, setPosSliderPct] = useState<string>(() => searchParams.get("slider") || "5");

  const [question, setQuestion] = useState<string>("");
  const [followupInput, setFollowupInput] = useState<string>("");

  // Active Session State
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [quant, setQuant] = useState<AgentQuantGate | null>(null);
  const [messages, setMessages] = useState<Array<{ role: "user" | "assistant"; content: string }>>([]);
  const [reasoningText, setReasoningText] = useState<string>("");
  const [showReasoning, setShowReasoning] = useState<boolean>(true);
  const [streaming, setStreaming] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const statusRes = useApi<AgentEnvelope<AgentStatusData>>("/api/agent/status", 30000);
  const historyRes = useApi<AgentEnvelope<{ items: AgentHistoryItem[] }>>("/api/agent/history", 60000);
  const myriskRes = useApi<SmartMoneyEnvelope<MyRiskData>>("/api/smart-money/myrisk", 30000);
  const okxData = myriskRes.data?.data;

  const abortRef = useRef<AbortController | null>(null);
  const chatBodyRef = useRef<HTMLDivElement | null>(null);
  const reasoningPreRef = useRef<HTMLPreElement | null>(null);
  const chatPinnedRef = useRef<boolean>(true);
  const reasoningPinnedRef = useRef<boolean>(true);

  useEffect(() => {
    const qSym = searchParams.get("symbol");
    const qMode = searchParams.get("mode");
    const qEntry = searchParams.get("entry");
    const qSlider = searchParams.get("slider");
    const qPosSide = searchParams.get("posSide");
    if (qSym) setSymbol(qSym.toUpperCase());
    if (qMode === "position_rescue") setMode("position_rescue");
    if (qEntry) setPosEntryPrice(qEntry);
    if (qSlider) setPosSliderPct(qSlider);
    if (qPosSide === "long" || qPosSide === "short") setPosSide(qPosSide);
  }, [searchParams]);

  // Auto-sync live OKX total equity on load so sizing reflects real balance
  useEffect(() => {
    const eq = okxData?.account?.totalEquityUsd;
    if (!capAutoSynced && eq && eq >= 50) {
      setCapitalUsd(String(Math.round(eq * 100) / 100));
      setCapAutoSynced(true);
    }
  }, [okxData, capAutoSynced]);

  useEffect(() => {
    if (Number(capitalUsd) >= 50) window.localStorage.setItem("sam-agent-cap", capitalUsd);
  }, [capitalUsd]);

  useEffect(() => {
    window.localStorage.setItem("sam-agent-risk", String(maxRiskPct));
  }, [maxRiskPct]);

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

  const consumeSseStream = async (resp: Response, isFollowup: boolean) => {
    if (!resp.body) throw new Error("Empty response stream");
    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    let pendingReasoning = "";
    let pendingContent = "";
    let rafId = 0;

    const flushPending = () => {
      rafId = 0;
      if (pendingReasoning) {
        const rChunk = pendingReasoning;
        pendingReasoning = "";
        setReasoningText((prev) => prev + rChunk);
      }
      if (pendingContent) {
        const cChunk = pendingContent;
        pendingContent = "";
        setMessages((prev) => {
          if (!prev.length) return [{ role: "assistant", content: cChunk }];
          const copy = [...prev];
          const last = copy[copy.length - 1];
          if (last.role === "assistant") {
            copy[copy.length - 1] = { ...last, content: last.content + cChunk };
          } else {
            copy.push({ role: "assistant", content: cChunk });
          }
          return copy;
        });
      }
    };

    const scheduleFlush = () => {
      if (!rafId) {
        rafId = requestAnimationFrame(flushPending);
      }
    };

    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split("\n\n");
        buffer = parts.pop() || "";

        for (const block of parts) {
          const line = block.trim();
          if (!line.startsWith("data:")) continue;
          const jsonStr = line.slice(5).trim();
          if (!jsonStr) continue;
          let evt: Record<string, unknown>;
          try {
            evt = JSON.parse(jsonStr);
          } catch {
            continue;
          }
          const kind = evt.type;
          if (kind === "quant") {
            chatPinnedRef.current = true;
            reasoningPinnedRef.current = true;
            setSessionId(String(evt.sessionId));
            setQuant(evt.quant as AgentQuantGate);
            setReasoningText("");
            setMessages([
              { role: "user", content: String(evt.userMessage || "") },
              { role: "assistant", content: "" },
            ]);
          } else if (kind === "reasoning") {
            if (!isFollowup) {
              pendingReasoning += String(evt.delta || "");
              scheduleFlush();
            }
          } else if (kind === "content") {
            pendingContent += String(evt.delta || "");
            scheduleFlush();
          } else if (kind === "error") {
            setErrorMsg(String(evt.delta || "请求异常"));
          } else if (kind === "done") {
            if (rafId) cancelAnimationFrame(rafId);
            flushPending();
            historyRes.refresh();
            statusRes.refresh();
          }
        }
      }
    } finally {
      if (rafId) cancelAnimationFrame(rafId);
      flushPending();
    }
  };

  const handleAnalyze = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (streaming) {
      abortRef.current?.abort();
    }
    setErrorMsg(null);

    if (mode === "position_rescue" && (!posEntryPrice || Number(posEntryPrice) <= 0)) {
      setErrorMsg("已持仓急救模式下，请填入你当前的开仓均价。");
      return;
    }

    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setStreaming(true);

    try {
      const resp = await fetch("/api/agent/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: ctrl.signal,
        body: JSON.stringify({
          symbol: symbol.trim().toUpperCase(),
          side,
          mode,
          capitalUsd: Math.max(50, Number(capitalUsd) || 1000),
          maxRiskPct,
          habitSliderPct: 5.0,
          positionEntryPrice: mode === "position_rescue" ? Number(posEntryPrice) : null,
          positionSide: posSide,
          positionSliderPct: Math.max(0.2, Number(posSliderPct) || 5.0),
          question,
          model,
        }),
      });
      if (!resp.ok) {
        const errDoc = await resp.json().catch(() => ({}));
        throw new Error(errDoc.detail || `HTTP ${resp.status}`);
      }
      await consumeSseStream(resp, false);
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        setErrorMsg(err instanceof Error ? err.message : "分析请求失败");
      }
    } finally {
      setStreaming(false);
    }
  };

  const handleSendFollowup = async (e: React.FormEvent) => {
    e.preventDefault();
    const msg = followupInput.trim();
    if (!msg || !sessionId || streaming) return;

    setFollowupInput("");
    setErrorMsg(null);
    chatPinnedRef.current = true;
    setMessages((prev) => [...prev, { role: "user", content: msg }, { role: "assistant", content: "" }]);

    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setStreaming(true);

    try {
      const resp = await fetch("/api/agent/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: ctrl.signal,
        body: JSON.stringify({
          sessionId,
          message: msg,
          model,
        }),
      });
      if (!resp.ok) {
        const errDoc = await resp.json().catch(() => ({}));
        throw new Error(errDoc.detail || `HTTP ${resp.status}`);
      }
      await consumeSseStream(resp, true);
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        setErrorMsg(err instanceof Error ? err.message : "追问失败");
      }
    } finally {
      setStreaming(false);
    }
  };

  const loadHistorySession = async (id: string) => {
    try {
      setErrorMsg(null);
      const doc = await fetchJson<AgentEnvelope<AgentSessionDetail>>(`/api/agent/history/${id}`);
      const d = doc.data;
      setSessionId(d.sessionId);
      setQuant(d.quant);
      setMessages(d.messages);
      setReasoningText(d.reasoningText || "");
      setSymbol(d.quant.symbol);
      setMode(d.quant.mode);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "加载历史记录失败");
    }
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
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {okxData?.available && okxData.account ? (
              <StatusChip
                text={`OKX 实盘只读: $${okxData.account.totalEquityUsd.toFixed(2)} (${okxData.positions.length} 持仓)`}
                tone="info"
              />
            ) : null}
            <StatusChip
              text={deepseekConnected ? "DEEPSEEK V4 CONNECTED" : "PYTHON 定量引擎在线 · 待填 DEEPSEEK KEY"}
              tone={deepseekConnected ? "good" : "warn"}
            />
          </div>
        }
      />

      {/* Top Control Form */}
      <Panel className="agent-form-panel">
        <form onSubmit={handleAnalyze} className="agent-form">
          {mode === "position_rescue" && okxData?.available ? (
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", padding: "6px 10px", border: "1px solid var(--line)", borderRadius: 6, background: "var(--surface-3)" }}>
              <span className="eyebrow">OKX 实时持仓一键带入：</span>
              {okxData.positions.length === 0 ? (
                <span className="mono positive" style={{ fontSize: 12 }}>当前 OKX 空仓（0 笔合约持仓）</span>
              ) : (
                okxData.positions.map((p) => (
                  <button
                    key={p.instId + p.side}
                    type="button"
                    className="button"
                    style={{ minHeight: 26, padding: "0 9px", fontSize: 11.5 }}
                    onClick={() => {
                      setSymbol(p.symbol);
                      setPosSide(p.side);
                      setPosEntryPrice(String(p.entryPrice));
                      setPosSliderPct(String(p.equivSlider100xPct));
                    }}
                  >
                    {p.symbol} {p.side.toUpperCase()} · 开仓 ${p.entryPrice} · 等效滑块 {p.equivSlider100xPct}%
                  </button>
                ))
              )}
            </div>
          ) : null}

          <div className="agent-form__row">
            {/* Mode Switch */}
            <div className="agent-field">
              <span className="eyebrow">审查模式</span>
              <div style={{ display: "flex", gap: 6 }}>
                <button
                  type="button"
                  className={`button ${mode === "new_trade" ? "amber-active" : ""}`}
                  onClick={() => setMode("new_trade")}
                >
                  <ShieldCheck size={13} /> 新开仓把关
                </button>
                <button
                  type="button"
                  className={`button ${mode === "position_rescue" ? "amber-active" : ""}`}
                  onClick={() => setMode("position_rescue")}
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
                  onChange={(e) => setSymbol(e.target.value.toUpperCase())}
                  placeholder="如 BTC"
                />
                {QUICK_SYMBOLS.map((s) => (
                  <button
                    key={s}
                    type="button"
                    className={`button ${symbol === s ? "active" : ""}`}
                    style={{ minHeight: 30, padding: "0 9px", fontSize: 11.5 }}
                    onClick={() => setSymbol(s)}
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
                onChange={(e) => setModel(e.target.value as "deepseek-v4-pro" | "deepseek-flash")}
              >
                <option value="deepseek-v4-pro">DeepSeek-V4-Pro（旗舰深度把关 · 默认）</option>
                <option value="deepseek-flash">DeepSeek-V4.1-Flash（极速响应）</option>
              </select>
            </div>
          </div>

          {mode === "position_rescue" && okxData?.available ? (
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", padding: "6px 10px", border: "1px solid var(--line)", borderRadius: 6, background: "var(--surface-3)" }}>
              <span className="eyebrow">OKX 实时持仓一键带入：</span>
              {okxData.positions.length === 0 ? (
                <span className="mono positive" style={{ fontSize: 12 }}>当前 OKX 空仓（0 笔合约持仓）</span>
              ) : (
                okxData.positions.map((p) => (
                  <button
                    key={p.instId + p.side}
                    type="button"
                    className="button"
                    style={{ minHeight: 26, padding: "0 9px", fontSize: 11.5 }}
                    onClick={() => {
                      setSymbol(p.symbol);
                      setPosSide(p.side);
                      setPosEntryPrice(String(p.entryPrice));
                      setPosSliderPct(String(p.equivSlider100xPct));
                    }}
                  >
                    {p.symbol} {p.side.toUpperCase()} · 开仓 ${p.entryPrice} · 等效滑块 {p.equivSlider100xPct}%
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
                    onClick={() => setSide("long")}
                  >
                    我想做多 LONG
                  </button>
                  <button
                    type="button"
                    className={`button ${side === "short" ? "active" : ""}`}
                    onClick={() => setSide("short")}
                  >
                    我想做空 SHORT
                  </button>
                  <button
                    type="button"
                    className={`button ${side === "auto" ? "active" : ""}`}
                    onClick={() => setSide("auto")}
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
                      onClick={() => setPosSide("long")}
                    >
                      持有多单 LONG
                    </button>
                    <button
                      type="button"
                      className={`button ${posSide === "short" ? "active" : ""}`}
                      onClick={() => setPosSide("short")}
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
                    onChange={(e) => setPosEntryPrice(e.target.value)}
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
                    onChange={(e) => setPosSliderPct(e.target.value)}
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
                    onClick={() => setCapitalUsd(String(okxData.account!.totalEquityUsd))}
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
                onChange={(e) => setCapitalUsd(e.target.value)}
              />
            </div>

            <div className="agent-field">
              <span className="eyebrow">单笔最大亏损红线</span>
              <select
                className="select-field mono"
                value={maxRiskPct}
                onChange={(e) => setMaxRiskPct(Number(e.target.value))}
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
                  onChange={(e) => setQuestion(e.target.value)}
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
                      {quant.symbol} · {quant.evaluatedSide === "long" ? "做多 LONG 审查" : "做空 SHORT 审查"} · {quant.dataSource.toUpperCase()}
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
              </div>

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

              {/* 3. 100x Cross-Margin Anti-Liquidation Slider Comparison */}
              <Panel
                kicker="100x CROSS-MARGIN GUARD · 穿透「5% 滑块」错觉"
                title="100x 全仓安全滑块上限 vs 习惯 5% 滑块对比"
                edge="info"
              >
                <div className="sizing-compare">
                  <div className="sizing-box safe">
                    <span className="eyebrow">本单允许滑块上限（以损定仓）</span>
                    <strong className="mono positive" style={{ fontSize: 26 }}>
                      {quant.sizing100xCross.safeSliderPct > 0 ? `≤ ${quant.sizing100xCross.safeSliderPct}%` : "0% (禁开)"}
                    </strong>
                    <div className="mono muted-text" style={{ fontSize: 11.5 }}>
                      名义仓位 {formatUsd(quant.sizing100xCross.safeNotionalUsd)}（{quant.sizing100xCross.safeEffectiveLeverage}x 本金）
                    </div>
                    <div className="mono" style={{ fontSize: 12, marginTop: 4 }}>
                      打止损仅亏全账户：<strong className="positive">-{quant.sizing100xCross.safeStopAccountLossPct}% (-${quant.sizing100xCross.safeStopAccountLossUsd})</strong>
                    </div>
                  </div>

                  <div className="sizing-box danger">
                    <span className="eyebrow">若按以往习惯拉 {quant.sizing100xCross.habitSliderPct}% 滑块</span>
                    <strong className="mono negative" style={{ fontSize: 20 }}>
                      打止损立亏 -{quant.sizing100xCross.habitStopAccountLossPct}% (-${quant.sizing100xCross.habitStopAccountLossUsd})
                    </strong>
                    <div className="mono muted-text" style={{ fontSize: 11.5 }}>
                      名义仓位高达 {formatUsd(quant.sizing100xCross.habitNotionalUsd)}（5 倍全仓满仓）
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
                    onClick={() => loadHistorySession(item.sessionId)}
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
                    onClick={() => setShowReasoning((v) => !v)}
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
                placeholder={sessionId ? "基于本次因子快照继续追问（如：破了哪个点必须无条件止损？）…" : "请先点击上方「开始风控把关」生成当前标的快照…"}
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
