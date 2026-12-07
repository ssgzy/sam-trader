/**
 * AI 开仓把关全局单例状态仓库 (agentStore.ts)
 *
 * 为什么单独抽离到这里（脱离 React 组件生命周期）：
 * 1. 当你在 DeepSeek 思考/回答过程中切去「巨鲸」「Timetable」「美股」等其他页面时，
 *    页面组件会卸载，但这里的模块级状态与 SSE 流式读取循环一直在后台继续运行，切回来零丢失。
 * 2. 将最新 `sessionId` 持久化在 `localStorage`，即使按 F5 刷新整个网页，也会自动从后端 SQLite 恢复上次判断与对话；
 *    若刷新时后端仍在生成 (`isStreaming: true`)，会自动每 1.2 秒平滑轮询续接直到完成。
 */
import { useSyncExternalStore } from "react";
import { fetchJson } from "./api";
import type { AgentEnvelope, AgentQuantGate, AgentSessionDetail } from "../types/api";

export interface AgentStoreState {
  mode: "new_trade" | "position_rescue";
  symbol: string;
  side: "long" | "short" | "auto";
  capitalUsd: string;
  contractLeverage: number;
  capAutoSynced: boolean;
  maxRiskPct: number;
  model: "deepseek-v4-pro" | "deepseek-flash";
  posEntryPrice: string;
  posSide: "long" | "short";
  posSliderPct: string;
  question: string;

  sessionId: string | null;
  quant: AgentQuantGate | null;
  messages: Array<{ role: "user" | "assistant"; content: string }>;
  reasoningText: string;
  showReasoning: boolean;
  streaming: boolean;
  errorMsg: string | null;
  completedRevision: number;
}

const LAST_SESSION_KEY = "sam-agent-last-session";

let state: AgentStoreState = {
  mode: "new_trade",
  symbol: "BTC",
  side: "long",
  capitalUsd: typeof window !== "undefined" ? window.localStorage.getItem("sam-agent-cap") || "1000" : "1000",
  contractLeverage: typeof window !== "undefined" ? Number(window.localStorage.getItem("sam-agent-lev") || "100") : 100,
  capAutoSynced: false,
  maxRiskPct: typeof window !== "undefined" ? Number(window.localStorage.getItem("sam-agent-risk") || "2.0") : 2.0,
  model: "deepseek-v4-pro",
  posEntryPrice: "",
  posSide: "long",
  posSliderPct: "5",
  question: "",

  sessionId: null,
  quant: null,
  messages: [],
  reasoningText: "",
  showReasoning: true,
  streaming: false,
  errorMsg: null,
  completedRevision: 0,
};

const listeners = new Set<() => void>();
let activeAbort: AbortController | null = null;
let hydratedOnce = false;
let pollTimer: number | null = null;

function emit() {
  listeners.forEach((fn) => fn());
}

export function updateAgentForm(patch: Partial<AgentStoreState>) {
  state = { ...state, ...patch };
  if (patch.capitalUsd !== undefined && Number(patch.capitalUsd) >= 50) {
    window.localStorage.setItem("sam-agent-cap", patch.capitalUsd);
  }
  if (patch.maxRiskPct !== undefined) {
    window.localStorage.setItem("sam-agent-risk", String(patch.maxRiskPct));
  }
  if (patch.contractLeverage !== undefined) {
    window.localStorage.setItem("sam-agent-lev", String(patch.contractLeverage));
  }
  emit();
}

/**
 * 统一解析后端推来的 SSE 事件流 (`quant` -> `reasoning` -> `content` -> `done`)。
 * 使用 `requestAnimationFrame` 按屏幕刷新率 (60fps) 合并碎片文本块，避免高频流式渲染卡顿。
 */
async function consumeStream(resp: Response, isFollowup: boolean) {
  if (!resp.body) throw new Error("Empty response stream");
  const reader = resp.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let pendingReasoning = "";
  let pendingContent = "";
  let followupReasoningStarted = false;
  let rafId = 0;

  const flush = () => {
    rafId = 0;
    let changed = false;
    let nextReasoning = state.reasoningText;
    let nextMessages = state.messages;

    if (pendingReasoning) {
      nextReasoning = nextReasoning + pendingReasoning;
      pendingReasoning = "";
      changed = true;
    }
    if (pendingContent) {
      const cChunk = pendingContent;
      pendingContent = "";
      if (!nextMessages.length) {
        nextMessages = [{ role: "assistant", content: cChunk }];
      } else {
        const copy = [...nextMessages];
        const last = copy[copy.length - 1];
        if (last.role === "assistant") {
          copy[copy.length - 1] = { ...last, content: last.content + cChunk };
        } else {
          copy.push({ role: "assistant", content: cChunk });
        }
        nextMessages = copy;
      }
      changed = true;
    }
    if (changed) {
      state = { ...state, reasoningText: nextReasoning, messages: nextMessages };
      emit();
    }
  };

  const scheduleFlush = () => {
    if (!rafId) {
      rafId = requestAnimationFrame(flush);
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
          const sid = String(evt.sessionId);
          window.localStorage.setItem(LAST_SESSION_KEY, sid);
          state = {
            ...state,
            sessionId: sid,
            quant: evt.quant as AgentQuantGate,
            reasoningText: "",
            messages: [
              { role: "user", content: String(evt.userMessage || "") },
              { role: "assistant", content: "" },
            ],
          };
          emit();
        } else if (kind === "quant_update") {
          state = {
            ...state,
            quant: evt.quant as AgentQuantGate,
          };
          emit();
        } else if (kind === "reasoning") {
          if (isFollowup && !followupReasoningStarted) {
            followupReasoningStarted = true;
            if (state.reasoningText || pendingReasoning) {
              pendingReasoning += "\n\n--- [追问深度思考] ---\n";
            }
          }
          pendingReasoning += String(evt.delta || "");
          scheduleFlush();
        } else if (kind === "content") {
          pendingContent += String(evt.delta || "");
          scheduleFlush();
        } else if (kind === "error") {
          state = { ...state, errorMsg: String(evt.delta || "请求异常") };
          emit();
        } else if (kind === "done") {
          if (rafId) cancelAnimationFrame(rafId);
          flush();
          state = { ...state, completedRevision: state.completedRevision + 1 };
          emit();
        }
      }
    }
  } finally {
    if (rafId) cancelAnimationFrame(rafId);
    flush();
  }
}

/** 发起新一轮「风控把关」或「已持仓急救诊断」 */
export async function startAgentAnalyze(): Promise<void> {
  if (state.mode === "position_rescue" && (!state.posEntryPrice || Number(state.posEntryPrice) <= 0)) {
    state = { ...state, errorMsg: "已持仓急救模式下，请填入你当前的开仓均价。" };
    emit();
    return;
  }

  if (activeAbort) {
    activeAbort.abort();
  }
  if (pollTimer) {
    window.clearTimeout(pollTimer);
    pollTimer = null;
  }

  const ctrl = new AbortController();
  activeAbort = ctrl;
  state = { ...state, streaming: true, errorMsg: null };
  emit();

  try {
    const resp = await fetch("/api/agent/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: ctrl.signal,
      body: JSON.stringify({
        symbol: state.symbol.trim().toUpperCase(),
        side: state.side,
        mode: state.mode,
        capitalUsd: Math.max(50, Number(state.capitalUsd) || 1000),
        contractLeverage: Math.max(1, Math.min(125, Number(state.contractLeverage) || 100)),
        maxRiskPct: state.maxRiskPct,
        habitSliderPct: 5.0,
        positionEntryPrice: state.mode === "position_rescue" ? Number(state.posEntryPrice) : null,
        positionSide: state.posSide,
        positionSliderPct: Math.max(0.2, Number(state.posSliderPct) || 5.0),
        question: state.question,
        model: state.model,
      }),
    });
    if (!resp.ok) {
      const errDoc = await resp.json().catch(() => ({}));
      throw new Error(errDoc.detail || `HTTP ${resp.status}`);
    }
    await consumeStream(resp, false);
  } catch (err) {
    if ((err as Error).name !== "AbortError") {
      state = { ...state, errorMsg: err instanceof Error ? err.message : "分析请求失败" };
    }
  } finally {
    if (activeAbort === ctrl) {
      activeAbort = null;
      state = { ...state, streaming: false };
      emit();
    }
  }
}

/** 在当前会话的定量因子快照基础上继续发送多轮追问 */
export async function sendAgentFollowup(rawMsg: string): Promise<void> {
  const msg = rawMsg.trim();
  if (!msg || !state.sessionId || state.streaming) return;

  const ctrl = new AbortController();
  activeAbort = ctrl;
  state = {
    ...state,
    streaming: true,
    errorMsg: null,
    messages: [...state.messages, { role: "user", content: msg }, { role: "assistant", content: "" }],
  };
  emit();

  try {
    const resp = await fetch("/api/agent/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: ctrl.signal,
      body: JSON.stringify({
        sessionId: state.sessionId,
        message: msg,
        model: state.model,
      }),
    });
    if (!resp.ok) {
      const errDoc = await resp.json().catch(() => ({}));
      throw new Error(errDoc.detail || `HTTP ${resp.status}`);
    }
    await consumeStream(resp, true);
  } catch (err) {
    if ((err as Error).name !== "AbortError") {
      state = { ...state, errorMsg: err instanceof Error ? err.message : "追问失败" };
    }
  } finally {
    if (activeAbort === ctrl) {
      activeAbort = null;
      state = { ...state, streaming: false };
      emit();
    }
  }
}

export async function loadAgentHistorySession(
  id: string,
  opts?: { syncForm?: boolean }
): Promise<void> {
  const syncForm = opts?.syncForm ?? true;
  if (activeAbort) {
    activeAbort.abort();
    activeAbort = null;
  }
  if (pollTimer) {
    window.clearTimeout(pollTimer);
    pollTimer = null;
  }
  try {
    const wasStreaming = state.streaming;
    const doc = await fetchJson<AgentEnvelope<AgentSessionDetail & { isStreaming?: boolean }>>(`/api/agent/history/${id}`);
    const d = doc.data;
    window.localStorage.setItem(LAST_SESSION_KEY, d.sessionId);
    const nowStreaming = Boolean(d.isStreaming);
    state = {
      ...state,
      sessionId: d.sessionId,
      quant: d.quant,
      messages: d.messages,
      reasoningText: d.reasoningText || "",
      ...(syncForm ? { symbol: d.quant.symbol, mode: d.quant.mode } : {}),
      streaming: nowStreaming,
      errorMsg: null,
      completedRevision: wasStreaming && !nowStreaming ? state.completedRevision + 1 : state.completedRevision,
    };
    emit();

    // If browser reloaded mid-generation while backend producer is still streaming, poll smoothly until done
    if (nowStreaming) {
      pollTimer = window.setTimeout(() => {
        void loadAgentHistorySession(id, { syncForm: false });
      }, 1200);
    }
  } catch {
    // Ignore stale/deleted session id
  }
}

export function hydrateLastAgentSessionOnce(opts?: { syncForm?: boolean }): void {
  if (hydratedOnce || state.sessionId || state.streaming) return;
  hydratedOnce = true;
  const savedId = window.localStorage.getItem(LAST_SESSION_KEY);
  if (savedId) {
    void loadAgentHistorySession(savedId, opts);
  }
}

export function useAgentStore(): AgentStoreState {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => state
  );
}
