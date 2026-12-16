/**
 * Hermes 中枢与多端工作流控制台 (`/hermes` · HermesHubPage.tsx)
 *
 * 三大核心能力：
 * 1. 顶部粒子光纤工作线大屏 (`HermesFlowCanvas`)：直观呈现 4 层 36+ 任务汇聚成的 6 条发光光纤工作线与实时流向。
 * 2. 今日汇报时刻表 & 任务明细控台：一眼看清接下来几点谁汇报到哪、哪条是正常静默，并对 Hermes Cron 一键暂停/恢复/立即跑。
 * 3. 底部跨端对话中枢：
 *    - `Web 对话`：异步 Run 流（抗切页/抗刷新），运行中再发消息自动 Steer 方向引导，支持高危命令弹窗审批；
 *    - `Discord (只读)` / `Cron 汇报`：全量查看历史记录，明确区分 Josh / Olivia，一键安全「带上下文去 Web 续聊」（绝不破坏原频道）；
 *    - `Telegram`：服务端与前端双重硬隔离，网站零展示，仅限 TG 原生端沟通。
 */
import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  Bot,
  Clock,
  Lock,
  MessageSquare,
  Pause,
  Play,
  Plus,
  Send,
  ShieldAlert,
  Square,
  Trash2,
  Wrench,
  Zap,
} from "lucide-react";
import { useApi } from "../lib/api";
import { PageIntro, Panel, RefreshButton, StatusChip } from "../components/Ui";
import { HermesFlowCanvas, type WorkstreamLane } from "../components/HermesFlowCanvas";
import {
  clearHermesCarryover,
  continueHermesSessionInWeb,
  createNewHermesWebSession,
  deleteHermesWebSession,
  loadHermesSessions,
  resolveHermesApproval,
  selectHermesSession,
  sendHermesMessage,
  setHermesTab,
  stopHermesRun,
  useHermesStore,
  type HermesSourceTab,
} from "../lib/hermesStore";

interface WorkstreamTask {
  id: string;
  jobId: string | null;
  workstreamId: string;
  sourceLayer: "hermes_cron" | "host_crontab" | "sam_timer" | "live_service";
  name: string;
  schedule: string;
  status: "active" | "upcoming" | "healthy" | "silent" | "warning" | "paused";
  deliveryOutcome: string | null;
  enabled: boolean;
  controllable: boolean;
  nextRunAt: string | null;
  nextCountdownMin: number | null;
  lastRunAt: string | null;
  lastAgeMin: number | null;
  targetLabel: string;
  note: string;
}

interface WorkstreamsResp {
  available: boolean;
  stale: boolean;
  ageSec: number | null;
  generatedAt?: string | null;
  data: {
    summary: {
      totalTasks: number;
      enabledTasks: number;
      activeNow: number;
      upcoming30m: number;
      silentNormal: number;
      warningOrError: number;
      pausedCount: number;
      gatewayActive: boolean;
      tgWatchActive: boolean;
      tapeWsActive: boolean;
    };
    workstreams: WorkstreamLane[];
    tasks: WorkstreamTask[];
    todaySchedule: WorkstreamTask[];
  } | null;
}

interface HermesHealthResp {
  ok: boolean;
  gatewayVersion: string | null;
  error: string | null;
  telegramIsolated: boolean;
  workstreamsAgeSec: number | null;
}

function renderInline(text: string): React.ReactNode[] {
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

function SimpleMarkdown({ text }: { text: string }) {
  const lines = text.split("\n");
  return (
    <div className="agent-md">
      {lines.map((raw, idx) => {
        const line = raw.trimEnd();
        if (!line.trim()) return <div key={idx} style={{ height: 5 }} />;
        if (line.startsWith("### ")) return <h4 key={idx}>{renderInline(line.slice(4))}</h4>;
        if (line.startsWith("## ")) return <h3 key={idx}>{renderInline(line.slice(3))}</h3>;
        if (line.startsWith("> ")) {
          return (
            <blockquote key={idx} className="agent-quote">
              {renderInline(line.slice(2))}
            </blockquote>
          );
        }
        if (/^[-*]\s+/.test(line.trimStart())) {
          return (
            <div key={idx} className="agent-li">
              <span className="agent-li__dot">•</span>
              <span>{renderInline(line.trimStart().slice(2))}</span>
            </div>
          );
        }
        return <p key={idx}>{renderInline(line)}</p>;
      })}
    </div>
  );
}

function formatShortTime(ts: number | string | null | undefined): string {
  if (!ts) return "—";
  const d = typeof ts === "number" ? new Date(ts > 1e12 ? ts : ts * 1000) : new Date(ts);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

function formatCountdown(mins: number | null | undefined): string {
  if (mins === null || mins === undefined) return "—";
  if (mins < 1) return "<1m";
  if (mins < 60) return `${Math.round(mins)}m`;
  const h = Math.floor(mins / 60);
  const m = Math.round(mins % 60);
  return m > 0 ? `${h}h ${m}m` : `${h}h`;
}

function statusTone(st: WorkstreamTask["status"]): "good" | "warn" | "bad" | "info" | "neutral" {
  if (st === "active" || st === "healthy") return "good";
  if (st === "upcoming") return "warn";
  if (st === "warning") return "bad";
  if (st === "silent") return "info";
  return "neutral";
}

function statusLabel(st: WorkstreamTask["status"]): string {
  switch (st) {
    case "active":
      return "执行中";
    case "upcoming":
      return "即将汇报";
    case "healthy":
      return "正常待命";
    case "silent":
      return "正常静默";
    case "warning":
      return "告警";
    case "paused":
      return "已暂停";
  }
}

export function HermesHubPage() {
  const wsRes = useApi<WorkstreamsResp>("/api/hermes/workstreams", 15000);
  const healthRes = useApi<HermesHealthResp>("/api/hermes/health", 25000);
  const store = useHermesStore();

  const [selectedLaneId, setSelectedLaneId] = useState<string | null>(null);
  const [boardTab, setBoardTab] = useState<"schedule" | "tasks">("schedule");
  const [inputVal, setInputVal] = useState("");
  const [jobBusyId, setJobBusyId] = useState<string | null>(null);
  const [jobFeedback, setJobFeedback] = useState<string | null>(null);

  const chatBodyRef = useRef<HTMLDivElement | null>(null);
  const chatPinnedRef = useRef<boolean>(true);

  useEffect(() => {
    void loadHermesSessions(store.activeTab);
  }, []);

  useEffect(() => {
    const el = chatBodyRef.current;
    if (el && chatPinnedRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [store.messages, store.activeTools, store.pendingApproval]);

  const wsData = wsRes.data?.data;
  const lanes = wsData?.workstreams || [];
  const summary = wsData?.summary;

  const filteredTasks = useMemo(() => {
    const base = wsData?.tasks || [];
    if (!selectedLaneId) return base;
    return base.filter((t) => t.workstreamId === selectedLaneId);
  }, [wsData?.tasks, selectedLaneId]);

  const filteredSchedule = useMemo(() => {
    const base = wsData?.todaySchedule || [];
    if (!selectedLaneId) return base;
    return base.filter((t) => t.workstreamId === selectedLaneId);
  }, [wsData?.todaySchedule, selectedLaneId]);

  const selectedLaneTitle = useMemo(
    () => lanes.find((l) => l.id === selectedLaneId)?.title || null,
    [lanes, selectedLaneId]
  );

  const handleJobAction = async (jobId: string, action: "pause" | "resume" | "run", name: string) => {
    setJobBusyId(jobId);
    setJobFeedback(null);
    try {
      const r = await fetch(`/api/hermes/jobs/${encodeURIComponent(jobId)}/${action}`, { method: "POST" });
      if (!r.ok) {
        const err = await r.json().catch(() => ({}));
        throw new Error(err.detail || `HTTP ${r.status}`);
      }
      const actCn = action === "pause" ? "已暂停" : action === "resume" ? "已恢复" : "已触发立即执行";
      setJobFeedback(`「${name}」${actCn}`);
      setTimeout(() => wsRes.refresh(), 900);
    } catch (err) {
      setJobFeedback(`操作失败：${err instanceof Error ? err.message : "未知错误"}`);
    } finally {
      setJobBusyId(null);
    }
  };

  const handleSend = async (e: React.FormEvent) => {
    e.preventDefault();
    const txt = inputVal.trim();
    if (!txt) return;
    setInputVal("");
    chatPinnedRef.current = true;
    await sendHermesMessage(txt);
  };

  const sessions = store.sessionsByTab[store.activeTab] || [];
  const isReadOnlyTab = store.activeTab !== "api_server";
  const isRunningSelected = store.streaming && store.activeRunSessionId === store.selectedSessionId;

  return (
    <div>
      <PageIntro
        kicker="WORKSPACE / HERMES WORKSTREAMS & LIVE CONSOLE"
        title="Hermes 多工作线中枢 & 跨端对话台"
        description="实时可视化 Hermes 全部 4 层调度与 6 条并行工作线流向，理清今日汇报节奏与静默巡检态；支持在网页内直接与 Hermes 对话（Steer 不打断 + 高危审批），并只读查看 Discord / Cron 历史后一键带上下文拉到 Web 独立续聊。"
        actions={
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <StatusChip
              text={healthRes.data?.ok ? `HERMES GATEWAY v${healthRes.data.gatewayVersion || "LIVE"}` : "HERMES 连接中…"}
              tone={healthRes.data?.ok ? "good" : "warn"}
            />
            <StatusChip text="TG 通道已隔离 · 网站零展示" tone="info" />
          </div>
        }
      />

      {/* 顶部指标条 */}
      <div className="metrics-strip">
        <div className="metric-card">
          <span className="eyebrow">纳管总工作任务</span>
          <strong className="mono">{summary ? summary.totalTasks : "—"}</strong>
          <small className="muted-text">
            {summary ? `${summary.enabledTasks} 启用 · ${summary.pausedCount} 暂停` : "正在同步 4 层调度"}
          </small>
        </div>
        <div className="metric-card">
          <span className="eyebrow">实时运行 / 常驻守护</span>
          <strong className="mono positive">{summary ? summary.activeNow : "—"}</strong>
          <small className="muted-text">
            {summary ? `WS大单 ${summary.tapeWsActive ? "ON" : "OFF"} · 群管监听 ${summary.tgWatchActive ? "ON" : "OFF"}` : "—"}
          </small>
        </div>
        <div className="metric-card">
          <span className="eyebrow">30m 内即将汇报 / 正常静默</span>
          <strong className="mono warning-text">
            {summary ? `${summary.upcoming30m} / ${summary.silentNormal}` : "—"}
          </strong>
          <small className="muted-text">正常静默代表已巡检无异常未刷屏</small>
        </div>
        <div className="metric-card">
          <span className="eyebrow">链路超时 / 异常告警</span>
          <strong className={`mono ${summary && summary.warningOrError > 0 ? "negative" : "positive"}`}>
            {summary ? summary.warningOrError : "—"}
          </strong>
          <small className="muted-text">
            {wsRes.data?.ageSec !== null && wsRes.data?.ageSec !== undefined
              ? `内存盘快照 ${wsRes.data.ageSec}s 前刷新`
              : "每 30s 零写卡更新"}
          </small>
        </div>
      </div>

      {/* 1. 粒子光纤工作线大屏 */}
      <Panel
        className="section-gap"
        kicker="NEURAL FIBER TOPOLOGY · 6 条并行工作线实时流向"
        title="Hermes 工作线粒子光纤全景"
        right={
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
            {selectedLaneTitle ? (
              <button type="button" className="button amber-active" style={{ minHeight: 28, fontSize: 11.5 }} onClick={() => setSelectedLaneId(null)}>
                已筛选：{selectedLaneTitle} ×
              </button>
            ) : null}
            <RefreshButton
              style={{ minHeight: 28, fontSize: 11.5 }}
              onRefresh={() => { wsRes.refresh(); healthRes.refresh(); }}
              loading={wsRes.loading || healthRes.loading}
              label="刷新快照"
            />
          </div>
        }
        flush
      >
        <HermesFlowCanvas
          lanes={lanes}
          totalTasks={summary?.totalTasks || 0}
          activeNow={summary?.activeNow || 0}
          selectedLaneId={selectedLaneId}
          onSelectLane={setSelectedLaneId}
        />

        {/* 下方切换：今日汇报时刻表 vs 全部任务联控明细 */}
        <div className="hermes-board-bar">
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <button
              type="button"
              className={`button ${boardTab === "schedule" ? "amber-active" : ""}`}
              style={{ minHeight: 30, fontSize: 12 }}
              onClick={() => setBoardTab("schedule")}
            >
              <Clock size={12} /> 今日 / 未来 24h 汇报时刻表 ({filteredSchedule.length})
            </button>
            <button
              type="button"
              className={`button ${boardTab === "tasks" ? "amber-active" : ""}`}
              style={{ minHeight: 30, fontSize: 12 }}
              onClick={() => setBoardTab("tasks")}
            >
              <Zap size={12} /> 全部纳管任务与 Cron 启停 ({filteredTasks.length})
            </button>
          </div>
          {jobFeedback ? <span className="mono positive" style={{ fontSize: 12 }}>{jobFeedback}</span> : null}
        </div>

        <div className="hermes-table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>任务名称</th>
                <th>来源层级</th>
                <th>状态</th>
                <th>投递去向</th>
                <th>下次触发 / 倒计时</th>
                <th>最近运行 / 说明</th>
                <th className="right">控制</th>
              </tr>
            </thead>
            <tbody>
              {(boardTab === "schedule" ? filteredSchedule : filteredTasks).map((t) => (
                <tr key={t.id}>
                  <td>
                    <strong>{t.name}</strong>
                    <div className="mono muted-text" style={{ fontSize: 11 }}>{t.schedule}</div>
                  </td>
                  <td>
                    <span className="tag">
                      {t.sourceLayer === "hermes_cron"
                        ? "HERMES CRON"
                        : t.sourceLayer === "host_crontab"
                        ? "CRONTAB"
                        : t.sourceLayer === "sam_timer"
                        ? "SAM TIMER"
                        : "LIVE"}
                    </span>
                  </td>
                  <td>
                    <StatusChip text={statusLabel(t.status)} tone={statusTone(t.status)} />
                  </td>
                  <td className="mono" style={{ fontSize: 12 }}>{t.targetLabel}</td>
                  <td className="mono" style={{ fontSize: 12 }}>
                    {t.nextRunAt ? (
                      <>
                        {t.nextRunAt.slice(5, 16)}{" "}
                        <span className="warning-text">({formatCountdown(t.nextCountdownMin)})</span>
                      </>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td style={{ fontSize: 12, maxWidth: 300 }}>
                    <span className="muted-text">{t.note}</span>
                  </td>
                  <td className="right">
                    {t.controllable && t.jobId ? (
                      <div style={{ display: "inline-flex", gap: 4 }}>
                        <button
                          type="button"
                          className="button"
                          style={{ minHeight: 26, padding: "0 8px", fontSize: 11 }}
                          disabled={jobBusyId === t.jobId}
                          title={t.enabled ? "暂停此 Hermes Cron" : "恢复此 Hermes Cron"}
                          onClick={() => void handleJobAction(t.jobId!, t.enabled ? "pause" : "resume", t.name)}
                        >
                          {t.enabled ? <Pause size={11} /> : <Play size={11} />}
                          {t.enabled ? "暂停" : "恢复"}
                        </button>
                        <button
                          type="button"
                          className="button"
                          style={{ minHeight: 26, padding: "0 8px", fontSize: 11 }}
                          disabled={jobBusyId === t.jobId}
                          title="立即执行一次"
                          onClick={() => void handleJobAction(t.jobId!, "run", t.name)}
                        >
                          <Zap size={11} /> 立即跑
                        </button>
                      </div>
                    ) : (
                      <span className="muted-text mono" style={{ fontSize: 11 }}>只读监控</span>
                    )}
                  </td>
                </tr>
              ))}
              {(boardTab === "schedule" ? filteredSchedule : filteredTasks).length === 0 ? (
                <tr>
                  <td colSpan={7} className="muted-text" style={{ textAlign: "center", padding: 20 }}>
                    当前筛选条件下无记录。
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>
      </Panel>

      {/* 2. 下半区：多端会话列表 (Web / Discord 只读 / Cron) + 实时对话与检视主窗 */}
      <div className="hermes-chat-grid section-gap">
        {/* 左侧：分端会话导航栏 */}
        <div className="hermes-sessions-card">
          <div className="hermes-tabs">
            {(
              [
                ["api_server", "Web 对话"],
                ["discord", "Discord 只读"],
                ["cron", "Cron 汇报"],
              ] as Array<[HermesSourceTab, string]>
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                className={`hermes-tab ${store.activeTab === key ? "active" : ""}`}
                onClick={() => setHermesTab(key)}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="hermes-sessions-toolbar">
            {store.activeTab === "api_server" ? (
              <button
                type="button"
                className="button primary"
                style={{ width: "100%", justifyContent: "center", minHeight: 32 }}
                onClick={() => void createNewHermesWebSession("")}
              >
                <Plus size={13} /> 新建 Web 独立对话
              </button>
            ) : (
              <div className="hermes-ro-hint">
                <Lock size={12} />
                <span>
                  {store.activeTab === "discord"
                    ? "Discord 频道严格只读；不向原群代发消息"
                    : "自动任务汇报归档；可带上下文拉到 Web 追问"}
                </span>
              </div>
            )}
          </div>

          <div className="hermes-sessions-list">
            {store.loadingSessions && sessions.length === 0 ? (
              <div style={{ padding: 18 }} className="muted-text">正在加载会话…</div>
            ) : sessions.length === 0 ? (
              <div style={{ padding: 18 }} className="muted-text">
                {store.activeTab === "api_server"
                  ? "还没有网页端对话，点击上方按钮或直接在右侧输入开聊。"
                  : "暂无会话记录。"}
              </div>
            ) : (
              sessions.map((s) => (
                <div
                  key={s.id}
                  className={`hermes-session-item ${store.selectedSessionId === s.id ? "active" : ""}`}
                  onClick={() => void selectHermesSession(s)}
                >
                  <div className="hermes-session-item__top">
                    <strong className="hermes-session-title">{s.title || s.id.slice(0, 22)}</strong>
                    {s.source === "api_server" ? (
                      <button
                        type="button"
                        className="hermes-del-btn"
                        title="删除该网页会话"
                        onClick={(e) => {
                          e.stopPropagation();
                          void deleteHermesWebSession(s.id);
                        }}
                      >
                        <Trash2 size={12} />
                      </button>
                    ) : null}
                  </div>
                  <div className="hermes-session-item__meta mono">
                    {s.channel_name ? <span className="tag">{s.channel_name}</span> : null}
                    {s.user_label && s.source === "discord" ? (
                      <span className={`tag ${s.user_label === "Olivia" ? "warning-text" : ""}`}>
                        {s.user_label}
                      </span>
                    ) : null}
                    <span>{s.message_count ?? 0} 条</span>
                    <span style={{ marginLeft: "auto" }}>{formatShortTime(s.last_active || s.started_at)}</span>
                  </div>
                </div>
              ))
            )}
          </div>

          <div className="hermes-tg-lock mono">
            <Lock size={11} />
            <span>Telegram 私聊通道已由后端硬隔离（403），仅限 TG 端沟通</span>
          </div>
        </div>

        {/* 右侧：主对话 / 只读检视面板 */}
        <div className="agent-chat-card hermes-main-chat">
          <div className="agent-chat__head">
            <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
              <Bot size={16} className="cool-text" />
              <strong style={{ whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                {store.selectedSession
                  ? store.selectedSession.title || store.selectedSession.id
                  : "与本机 Hermes 直接对话"}
              </strong>
              {store.selectedSession?.channel_name ? (
                <span className="tag">{store.selectedSession.channel_name}</span>
              ) : null}
              {store.selectedSession?.source === "discord" && store.selectedSession.user_label ? (
                <span className="tag">{store.selectedSession.user_label}</span>
              ) : null}
            </div>
            <div style={{ display: "flex", gap: 6, alignItems: "center", flexShrink: 0 }}>
              {store.selectedSession && store.selectedSession.source !== "api_server" ? (
                <button
                  type="button"
                  className="button primary"
                  style={{ minHeight: 30, fontSize: 12 }}
                  onClick={() => void continueHermesSessionInWeb(store.selectedSession!.id)}
                >
                  <ArrowUpRight size={13} /> 带上下文去 Web 续聊
                </button>
              ) : null}
              {isRunningSelected ? (
                <button
                  type="button"
                  className="button"
                  style={{ minHeight: 30, fontSize: 12, borderColor: "var(--red)", color: "var(--red)" }}
                  onClick={() => void stopHermesRun()}
                >
                  <Square size={11} /> 停止任务
                </button>
              ) : null}
            </div>
          </div>

          {store.errorMsg ? (
            <div className="agent-error" style={{ margin: "10px 14px 0" }}>
              <AlertTriangle size={14} /> <span>{store.errorMsg}</span>
            </div>
          ) : null}

          {store.carryover ? (
            <div className="hermes-carryover">
              <div>
                <strong>已从 {store.carryover.sourceLabel} 带入最近 {store.carryover.excerptCount} 条上下文（安全独立副本）</strong>
                <div className="muted-text" style={{ fontSize: 11.5 }}>
                  直接输入你的新问题即可接续讨论，绝不会向原频道发送任何消息或中断原会话。
                </div>
              </div>
              <button type="button" className="button" style={{ minHeight: 26, fontSize: 11 }} onClick={clearHermesCarryover}>
                清除上下文
              </button>
            </div>
          ) : null}

          {store.pendingApproval ? (
            <div className="hermes-approval">
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <ShieldAlert size={16} className="negative" />
                <strong>Hermes 请求高危命令人工审批</strong>
              </div>
              {store.pendingApproval.command ? (
                <code className="mono hermes-approval__cmd">{store.pendingApproval.command}</code>
              ) : null}
              {store.pendingApproval.description || store.pendingApproval.reason ? (
                <div className="muted-text" style={{ fontSize: 12 }}>
                  {store.pendingApproval.description || store.pendingApproval.reason}
                </div>
              ) : null}
              <div style={{ display: "flex", gap: 8, marginTop: 4 }}>
                <button type="button" className="button primary" style={{ minHeight: 28, fontSize: 12 }} onClick={() => void resolveHermesApproval("once")}>
                  仅本次放行
                </button>
                <button type="button" className="button" style={{ minHeight: 28, fontSize: 12 }} onClick={() => void resolveHermesApproval("session")}>
                  本会话放行
                </button>
                <button
                  type="button"
                  className="button"
                  style={{ minHeight: 28, fontSize: 12, borderColor: "var(--red)", color: "var(--red)" }}
                  onClick={() => void resolveHermesApproval("deny")}
                >
                  拒绝执行
                </button>
              </div>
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
            {store.loadingMessages ? (
              <div className="agent-empty-chat muted-text">正在读取历史消息…</div>
            ) : store.messages.length === 0 ? (
              <div className="agent-empty-chat">
                <MessageSquare size={22} className="muted-text" style={{ marginBottom: 8 }} />
                <p style={{ margin: 0 }}>
                  {isReadOnlyTab
                    ? "从左侧选择任意 Discord 或 Cron 记录即可只读浏览，点击右上角可无损拉进 Web 续聊。"
                    : "在下方直接向本机 Hermes 提问、布置任务或排查树莓派状态。"}
                </p>
                <p className="muted-text" style={{ margin: "8px 0 0", fontSize: 12 }}>
                  运行期间再发消息会自动触发 Steer 方向引导（不打断当前任务），且切换网页不会中断后台生成。
                </p>
              </div>
            ) : (
              store.messages.map((m, idx) => (
                <div key={m.id ?? idx} className={`agent-msg ${m.role === "user" ? "user" : "assistant"}`}>
                  <div className="agent-msg__role">
                    {m.role === "user"
                      ? store.selectedSession?.source === "discord" && store.selectedSession.user_label
                        ? `${store.selectedSession.user_label} (Discord)`
                        : "你"
                      : "Hermes Agent"}
                  </div>
                  {m.role === "assistant" ? (
                    m.content ? (
                      <SimpleMarkdown text={m.content} />
                    ) : (
                      <span className="muted-text mono">Hermes 正在思考并调取本机工具…</span>
                    )
                  ) : (
                    <div style={{ whiteSpace: "pre-wrap" }}>{m.content}</div>
                  )}
                </div>
              ))
            )}

            {isRunningSelected && store.activeTools.length > 0 ? (
              <div className="hermes-tool-bar">
                {store.activeTools.map((t) => (
                  <span key={t.id} className={`hermes-tool-chip mono ${t.status}`}>
                    <Wrench size={11} />
                    <span>{t.name}</span>
                    {t.preview ? <small>{t.preview.slice(0, 36)}</small> : null}
                  </span>
                ))}
              </div>
            ) : null}

            {store.steerNotice ? (
              <div className="mono positive" style={{ fontSize: 11.5 }}>{store.steerNotice}</div>
            ) : null}
          </div>

          {store.selectedSession && store.selectedSession.source !== "api_server" ? (
            <div className="agent-chat__foot" style={{ justifyContent: "space-between" }}>
              <span className="muted-text" style={{ fontSize: 12 }}>
                <Lock size={12} style={{ verticalAlign: "-2px", marginRight: 5 }} />
                当前为只读视图（不会往原 Discord/Cron 频道发消息）
              </span>
              <button
                type="button"
                className="button primary"
                onClick={() => void continueHermesSessionInWeb(store.selectedSession!.id)}
              >
                <ArrowUpRight size={13} /> 带上下文去 Web 续聊
              </button>
            </div>
          ) : (
            <form className="agent-chat__foot" onSubmit={handleSend}>
              <input
                className="input-field"
                style={{ flex: 1 }}
                value={inputVal}
                onChange={(e) => setInputVal(e.target.value)}
                placeholder={
                  isRunningSelected
                    ? "Hermes 正在运行… 直接输入即可发送 Steer 方向引导（不打断）"
                    : "给 Hermes 发消息（如：帮我汇总今天有哪些任务汇报、查一下某个监控钱包…）"
                }
              />
              <button type="submit" className="button primary" disabled={!inputVal.trim()}>
                <Send size={13} /> {isRunningSelected ? "引导 (Steer)" : "发送"}
              </button>
            </form>
          )}
        </div>
      </div>
    </div>
  );
}
