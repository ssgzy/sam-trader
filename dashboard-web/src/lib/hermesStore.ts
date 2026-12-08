/**
 * Hermes 网页对话与多端会话全局单例状态仓库 (hermesStore.ts)
 *
 * 架构要点：
 * 1. 模块级常驻：切换 Sam Trader 其他页面时不断开 `/v1/runs/{run_id}/events` SSE 流。
 * 2. 服务端 + 客户端双重 TG 隔离：仅支持 `api_server` (Web) / `discord` / `cron` 三个标签页。
 * 3. Web 主链路使用异步 Run (`POST /api/hermes/runs`) + 事件流 (`GET /events`)：
 *    - 运行中再发消息自动走 `POST /steer`（方向引导不打断，符合 USER.md 偏好）；
 *    - 支持高危命令弹窗审批 (`approval.request` -> `POST /approval`) 与中止 (`POST /stop`)；
 *    - Discord / Cron 会话只读，点击「带上下文去 Web 续聊」调用安全 `/continue-in-web`（绝不破坏原频道）。
 */
import { useSyncExternalStore } from "react";

export type HermesSourceTab = "api_server" | "discord" | "cron";

export interface HermesSessionItem {
  id: string;
  source: string;
  user_id?: string | null;
  user_label?: string;
  channel_name?: string;
  chat_id?: string | null;
  is_active_turn?: boolean;
  model?: string | null;
  title?: string | null;
  started_at?: number | null;
  ended_at?: number | null;
  last_active?: number | null;
  message_count?: number;
  tool_call_count?: number;
  preview?: string | null;
}

export interface HermesChatMessage {
  id?: string | number;
  role: string;
  content: string;
  reasoning?: string;
  tool_name?: string | null;
  timestamp?: number | string | null;
  display_kind?: string | null;
}

export interface HermesToolChip {
  id: string;
  name: string;
  preview?: string;
  status: "running" | "done" | "error";
}

export interface HermesApprovalPrompt {
  runId: string;
  requestId?: string;
  command?: string;
  description?: string;
  reason?: string;
}

export interface HermesCarryoverContext {
  sourceSessionId: string;
  sourceLabel: string;
  excerptCount: number;
  instructions: string;
}

export interface HermesStoreState {
  activeTab: HermesSourceTab;
  sessionsByTab: Record<HermesSourceTab, HermesSessionItem[]>;
  loadingSessions: boolean;
  selectedSessionId: string | null;
  selectedSession: HermesSessionItem | null;
  messages: HermesChatMessage[];
  loadingMessages: boolean;
  streaming: boolean;
  activeRunId: string | null;
  activeRunSessionId: string | null;
  activeTools: HermesToolChip[];
  pendingApproval: HermesApprovalPrompt | null;
  carryover: HermesCarryoverContext | null;
  steerNotice: string | null;
  errorMsg: string | null;
}

const LAST_WEB_SESSION_KEY = "sam-hermes-last-web-session";

let state: HermesStoreState = {
  activeTab: "api_server",
  sessionsByTab: { api_server: [], discord: [], cron: [] },
  loadingSessions: false,
  selectedSessionId: null,
  selectedSession: null,
  messages: [],
  loadingMessages: false,
  streaming: false,
  activeRunId: null,
  activeRunSessionId: null,
  activeTools: [],
  pendingApproval: null,
  carryover: null,
  steerNotice: null,
  errorMsg: null,
};

const listeners = new Set<() => void>();
let streamAbort: AbortController | null = null;
let lastSeq = -1;

function emit() {
  listeners.forEach((fn) => fn());
}

function setState(patch: Partial<HermesStoreState>) {
  state = { ...state, ...patch };
  emit();
}

export function setHermesTab(tab: HermesSourceTab) {
  setState({ activeTab: tab, errorMsg: null });
  void loadHermesSessions(tab);
}

export async function loadHermesSessions(tab: HermesSourceTab = state.activeTab): Promise<HermesSessionItem[]> {
  setState({ loadingSessions: true });
  try {
    const resp = await fetch(`/api/hermes/sessions?source=${encodeURIComponent(tab)}&limit=40`);
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `HTTP ${resp.status}`);
    }
    const doc = await resp.json();
    const list: HermesSessionItem[] = Array.isArray(doc.data) ? doc.data : [];
    setState({
      sessionsByTab: { ...state.sessionsByTab, [tab]: list },
      loadingSessions: false,
    });

    // 首次进入 Web 标签页时自动选中上次对话或最新一条
    if (!state.selectedSessionId && tab === "api_server" && list.length > 0) {
      const saved = window.localStorage.getItem(LAST_WEB_SESSION_KEY);
      const found = list.find((s) => s.id === saved) || list[0];
      void selectHermesSession(found);
    }
    return list;
  } catch (err) {
    setState({
      loadingSessions: false,
      errorMsg: err instanceof Error ? err.message : "加载 Hermes 会话列表失败",
    });
    return [];
  }
}

export async function selectHermesSession(session: HermesSessionItem): Promise<void> {
  if (session.source === "api_server") {
    window.localStorage.setItem(LAST_WEB_SESSION_KEY, session.id);
  }
  const keepLiveMessages = state.streaming && state.activeRunSessionId === session.id;
  setState({
    selectedSessionId: session.id,
    selectedSession: session,
    loadingMessages: !keepLiveMessages,
    errorMsg: null,
    carryover: state.carryover && session.id === state.selectedSessionId ? state.carryover : null,
  });
  if (keepLiveMessages) return;

  try {
    const resp = await fetch(`/api/hermes/sessions/${encodeURIComponent(session.id)}/messages?limit=80&order=latest`);
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `HTTP ${resp.status}`);
    }
    const doc = await resp.json();
    const raw: Array<Record<string, unknown>> = Array.isArray(doc.data) ? doc.data : [];
    const msgs: HermesChatMessage[] = raw
      .filter((m) => {
        const r = String(m.role || "");
        const c = String(m.content || "").trim();
        return (r === "user" || r === "assistant") && Boolean(c);
      })
      .map((m) => ({
        id: m.id as string | number | undefined,
        role: String(m.role || "assistant"),
        content: String(m.content || ""),
        reasoning: String(m.reasoning_content || m.reasoning || ""),
        tool_name: (m.tool_name as string | null) || null,
        timestamp: (m.timestamp as number | string | null) || null,
        display_kind: (m.display_kind as string | null) || null,
      }));
    if (state.selectedSessionId === session.id) {
      setState({ messages: msgs, loadingMessages: false });
    }
  } catch (err) {
    if (state.selectedSessionId === session.id) {
      setState({
        loadingMessages: false,
        errorMsg: err instanceof Error ? err.message : "加载会话消息失败",
      });
    }
  }
}

export async function createNewHermesWebSession(title = ""): Promise<HermesSessionItem | null> {
  setState({ errorMsg: null });
  try {
    const resp = await fetch("/api/hermes/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `HTTP ${resp.status}`);
    }
    const doc = await resp.json();
    const sess: HermesSessionItem = doc.session || doc;
    window.localStorage.setItem(LAST_WEB_SESSION_KEY, sess.id);
    const updated = [sess, ...state.sessionsByTab.api_server.filter((x) => x.id !== sess.id)];
    setState({
      activeTab: "api_server",
      sessionsByTab: { ...state.sessionsByTab, api_server: updated },
      selectedSessionId: sess.id,
      selectedSession: sess,
      messages: [],
      carryover: null,
      steerNotice: null,
    });
    return sess;
  } catch (err) {
    setState({ errorMsg: err instanceof Error ? err.message : "创建 Web 对话失败" });
    return null;
  }
}

export async function deleteHermesWebSession(sessionId: string): Promise<void> {
  try {
    const resp = await fetch(`/api/hermes/sessions/${encodeURIComponent(sessionId)}`, { method: "DELETE" });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `HTTP ${resp.status}`);
    }
    const nextList = state.sessionsByTab.api_server.filter((s) => s.id !== sessionId);
    const cleared = state.selectedSessionId === sessionId;
    setState({
      sessionsByTab: { ...state.sessionsByTab, api_server: nextList },
      ...(cleared ? { selectedSessionId: null, selectedSession: null, messages: [], carryover: null } : {}),
    });
  } catch (err) {
    setState({ errorMsg: err instanceof Error ? err.message : "删除会话失败" });
  }
}

export async function continueHermesSessionInWeb(sourceSessionId: string): Promise<void> {
  setState({ errorMsg: null });
  try {
    const resp = await fetch(`/api/hermes/sessions/${encodeURIComponent(sourceSessionId)}/continue-in-web`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ maxMessages: 12 }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `HTTP ${resp.status}`);
    }
    const doc = await resp.json();
    const newSess: HermesSessionItem = doc.session;
    window.localStorage.setItem(LAST_WEB_SESSION_KEY, newSess.id);
    const updated = [newSess, ...state.sessionsByTab.api_server.filter((x) => x.id !== newSess.id)];
    setState({
      activeTab: "api_server",
      sessionsByTab: { ...state.sessionsByTab, api_server: updated },
      selectedSessionId: newSess.id,
      selectedSession: newSess,
      messages: [],
      carryover: {
        sourceSessionId: doc.sourceSessionId,
        sourceLabel: doc.sourceLabel || doc.sourceType || "Discord",
        excerptCount: Number(doc.excerptCount || 0),
        instructions: String(doc.carryoverInstructions || ""),
      },
      steerNotice: null,
    });
  } catch (err) {
    setState({ errorMsg: err instanceof Error ? err.message : "创建跨端续聊会话失败" });
  }
}

export function clearHermesCarryover() {
  setState({ carryover: null });
}

async function subscribeRunEvents(runId: string, sessionId: string) {
  if (streamAbort) streamAbort.abort();
  const ctrl = new AbortController();
  streamAbort = ctrl;
  lastSeq = -1;

  let pendingDelta = "";
  let rafId = 0;

  const flush = () => {
    rafId = 0;
    if (!pendingDelta) return;
    const chunk = pendingDelta;
    pendingDelta = "";
    if (state.selectedSessionId !== sessionId) return;
    const copy = [...state.messages];
    if (!copy.length || copy[copy.length - 1].role !== "assistant") {
      copy.push({ role: "assistant", content: chunk });
    } else {
      const last = copy[copy.length - 1];
      copy[copy.length - 1] = { ...last, content: last.content + chunk };
    }
    setState({ messages: copy });
  };

  const scheduleFlush = () => {
    if (!rafId) rafId = requestAnimationFrame(flush);
  };

  try {
    const resp = await fetch(`/api/hermes/runs/${encodeURIComponent(runId)}/events`, {
      headers: lastSeq >= 0 ? { "Last-Event-ID": String(lastSeq) } : {},
      signal: ctrl.signal,
    });
    if (!resp.ok || !resp.body) {
      throw new Error(`事件流连接失败 (HTTP ${resp.status})`);
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() || "";

      for (const blk of blocks) {
        const lines = blk.split("\n").map((l) => l.trim()).filter(Boolean);
        let dataLine = "";
        for (const ln of lines) {
          if (ln.startsWith("id:")) {
            const parsedId = Number(ln.slice(3).trim());
            if (Number.isFinite(parsedId)) lastSeq = parsedId;
          } else if (ln.startsWith("data:")) {
            dataLine += ln.slice(5).trim();
          }
        }
        if (!dataLine) continue;
        let evt: Record<string, unknown>;
        try {
          evt = JSON.parse(dataLine);
        } catch {
          continue;
        }
        if (typeof evt.seq === "number") lastSeq = evt.seq;
        const kind = String(evt.event || evt.type || "");

        if (kind === "message.delta") {
          pendingDelta += String(evt.delta || "");
          scheduleFlush();
        } else if (kind === "message.interim") {
          const text = String(evt.text || "").trim();
          if (text && !evt.already_streamed) {
            pendingDelta += (pendingDelta ? "\n\n" : "") + text + "\n\n";
            scheduleFlush();
          }
        } else if (kind === "tool.started") {
          const cid = String(evt.tool_call_id || `${evt.tool_name || evt.name}_${Date.now()}`);
          const name = String(evt.tool_name || evt.name || "tool");
          const preview = String(evt.preview || evt.description || "").slice(0, 90);
          setState({
            activeTools: [
              ...state.activeTools.filter((t) => t.id !== cid),
              { id: cid, name, preview, status: "running" as const },
            ].slice(-8),
          });
        } else if (kind === "tool.completed") {
          const cid = String(evt.tool_call_id || "");
          const name = String(evt.tool_name || evt.name || "tool");
          const isErr = Boolean(evt.is_error);
          setState({
            activeTools: state.activeTools.map((t) =>
              (cid && t.id === cid) || (!cid && t.name === name && t.status === "running")
                ? { ...t, status: isErr ? "error" : "done" }
                : t
            ),
          });
        } else if (kind === "approval.request") {
          setState({
            pendingApproval: {
              runId,
              requestId: evt.request_id ? String(evt.request_id) : undefined,
              command: evt.command ? String(evt.command) : evt.preview ? String(evt.preview) : undefined,
              description: evt.description ? String(evt.description) : undefined,
              reason: evt.reason ? String(evt.reason) : undefined,
            },
          });
        } else if (kind === "approval.responded") {
          setState({ pendingApproval: null });
        } else if (kind === "run.steered") {
          setState({ steerNotice: "已收到方向引导 (Steer)，Hermes 正在顺着新指示继续执行" });
        } else if (kind === "run.completed") {
          if (rafId) cancelAnimationFrame(rafId);
          flush();
          const finalOut = String(evt.output || "").trim();
          if (finalOut && state.selectedSessionId === sessionId) {
            const copy = [...state.messages];
            if (copy.length && copy[copy.length - 1].role === "assistant" && !copy[copy.length - 1].content.trim()) {
              copy[copy.length - 1] = { ...copy[copy.length - 1], content: finalOut };
              setState({ messages: copy });
            }
          }
          setState({ streaming: false, activeRunId: null, activeRunSessionId: null, pendingApproval: null });
          void loadHermesSessions("api_server");
        } else if (kind === "run.failed" || kind === "run.cancelled" || kind === "run.interrupted") {
          if (rafId) cancelAnimationFrame(rafId);
          flush();
          const errStr = String(evt.error || (kind === "run.cancelled" ? "任务已中止" : "执行异常"));
          setState({
            streaming: false,
            activeRunId: null,
            activeRunSessionId: null,
            pendingApproval: null,
            errorMsg: kind === "run.cancelled" ? null : errStr,
          });
        }
      }
    }
  } catch (err) {
    if ((err as Error).name !== "AbortError") {
      setState({
        errorMsg: err instanceof Error ? err.message : "Hermes 流式连接中断",
      });
    }
  } finally {
    if (rafId) cancelAnimationFrame(rafId);
    flush();
    if (streamAbort === ctrl) {
      streamAbort = null;
      if (state.streaming) {
        setState({ streaming: false, activeRunId: null, activeRunSessionId: null, pendingApproval: null });
      }
    }
  }
}

export async function sendHermesMessage(rawInput: string): Promise<void> {
  const text = rawInput.trim();
  if (!text) return;

  // 若当前会话正在运行任务 -> 自动走 Steer 方向引导（不打断，符合 USER.md 偏好）
  if (state.streaming && state.activeRunId && state.activeRunSessionId === state.selectedSessionId) {
    setState({
      errorMsg: null,
      messages: [...state.messages, { role: "user", content: `[方向引导 Steer] ${text}` }],
    });
    try {
      const r = await fetch(`/api/hermes/runs/${encodeURIComponent(state.activeRunId)}/steer`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ input: text }),
      });
      if (!r.ok) {
        const err = await r.json().catch(() => ({}));
        throw new Error(err.detail || `Steer HTTP ${r.status}`);
      }
      setState({ steerNotice: "已送达方向引导 (Steer)，Hermes 正在顺势调整执行" });
    } catch (err) {
      setState({ errorMsg: err instanceof Error ? err.message : "发送方向引导失败" });
    }
    return;
  }

  // 确保落在一个独立的 Web (api_server) 会话中
  let targetSess = state.selectedSession;
  if (!targetSess || targetSess.source !== "api_server") {
    targetSess = await createNewHermesWebSession(text.slice(0, 36));
    if (!targetSess) return;
  }

  const carryoverInstructions = state.carryover?.instructions || undefined;
  setState({
    activeTab: "api_server",
    streaming: true,
    activeRunSessionId: targetSess.id,
    activeTools: [],
    pendingApproval: null,
    steerNotice: null,
    errorMsg: null,
    carryover: null,
    messages: [...state.messages, { role: "user", content: text }, { role: "assistant", content: "" }],
  });

  try {
    const resp = await fetch("/api/hermes/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: targetSess.id,
        input: text,
        instructions: carryoverInstructions,
      }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `启动 Hermes Run 失败 (HTTP ${resp.status})`);
    }
    const doc = await resp.json();
    const runId = String(doc.run_id || doc.id || "");
    if (!runId) throw new Error("未收到有效 run_id");
    setState({ activeRunId: runId });
    await subscribeRunEvents(runId, targetSess.id);
  } catch (err) {
    setState({
      streaming: false,
      activeRunId: null,
      activeRunSessionId: null,
      errorMsg: err instanceof Error ? err.message : "发送消息失败",
    });
  }
}

export async function resolveHermesApproval(choice: "once" | "session" | "deny"): Promise<void> {
  const ap = state.pendingApproval;
  if (!ap) return;
  try {
    const resp = await fetch(`/api/hermes/runs/${encodeURIComponent(ap.runId)}/approval`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ choice, request_id: ap.requestId }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `审批失败 (HTTP ${resp.status})`);
    }
    setState({ pendingApproval: null });
  } catch (err) {
    setState({ errorMsg: err instanceof Error ? err.message : "提交审批失败" });
  }
}

export async function stopHermesRun(): Promise<void> {
  const rid = state.activeRunId;
  if (!rid) return;
  try {
    await fetch(`/api/hermes/runs/${encodeURIComponent(rid)}/stop`, { method: "POST" });
  } catch {
    // ignore
  }
}

export function useHermesStore(): HermesStoreState {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => state
  );
}
