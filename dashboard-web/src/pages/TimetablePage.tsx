import { useMemo, useState } from "react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatRelative } from "../lib/format";
import { PageIntro, Panel, PlannedBanner, StatusChip } from "../components/Ui";
import type { IntelEvent, SmartMoneyEnvelope, SmartMoneyOverviewData } from "../types/api";

const LANES: Array<{ key: IntelEvent["swimlane"]; label: string; sub: string; planned?: boolean }> = [
  { key: "macro", label: "宏观日程", sub: "FOMC / CPI · P2", planned: true },
  { key: "us_equity", label: "美股财报", sub: "15-30 自选 · P2", planned: true },
  { key: "whale", label: "链上巨鲸 & 带单", sub: "HL / OKX · LIVE" },
  { key: "intel", label: "链上与新闻快讯", sub: "xmon / TG · LIVE" },
  { key: "signal", label: "量化机会信号", sub: "6维评分 · LIVE" },
];

type WindowHours = 6 | 24 | 72 | 168;

interface PackedEvent {
  event: IntelEvent;
  leftPct: number;
  widthPct: number;
  row: number;
}

function packLane(events: IntelEvent[], startMs: number, endMs: number): { items: PackedEvent[]; rows: number } {
  const span = Math.max(1, endMs - startMs);
  const sorted = [...events]
    .filter((e) => e.occurredTs)
    .sort((a, b) => (a.occurredTs || 0) - (b.occurredTs || 0));

  const rowEnds: number[] = [];
  const items: PackedEvent[] = [];

  for (const ev of sorted) {
    const tMs = (ev.occurredTs || 0) * 1000;
    const leadMs = (ev.impactWindow?.leadMinutes || 0) * 60000;
    const decayMs = Math.max(30, ev.impactWindow?.decayMinutes || 120) * 60000;
    const evStart = tMs - leadMs;
    const evEnd = tMs + decayMs;
    if (evEnd < startMs || evStart > endMs) continue;

    const clampedStart = Math.max(startMs, evStart);
    const clampedEnd = Math.min(endMs, evEnd);
    const leftPct = ((clampedStart - startMs) / span) * 100;
    const widthPct = Math.max(4, ((clampedEnd - clampedStart) / span) * 100);

    let assigned = rowEnds.findIndex((endPct) => leftPct >= endPct + 0.8);
    if (assigned === -1) {
      assigned = rowEnds.length;
      rowEnds.push(leftPct + widthPct);
    } else {
      rowEnds[assigned] = leftPct + widthPct;
    }
    if (assigned < 5) {
      items.push({ event: ev, leftPct, widthPct, row: assigned });
    }
  }
  return { items, rows: Math.max(1, Math.min(5, rowEnds.length)) };
}

export function TimetablePage() {
  const [windowHours, setWindowHours] = useState<WindowHours>(24);
  const [selected, setSelected] = useState<IntelEvent | null>(null);
  const [symbolFilter, setSymbolFilter] = useState<string>("ALL");

  const sm = useApi<SmartMoneyEnvelope<SmartMoneyOverviewData>>("/api/smart-money/overview", 30000);
  const events = sm.data?.data?.timeline || [];

  const symbols = useMemo(() => {
    const s = new Set<string>();
    events.forEach((e) => e.symbols.forEach((sym) => s.add(sym)));
    return ["ALL", ...Array.from(s).slice(0, 12)];
  }, [events]);

  const filteredEvents = useMemo(
    () => (symbolFilter === "ALL" ? events : events.filter((e) => e.symbols.includes(symbolFilter))),
    [events, symbolFilter]
  );

  const nowMs = Date.now();
  // Show past windowHours + 15% future buffer (for scheduled macro/earnings in Phase 2)
  const futureMs = windowHours * 3600000 * 0.15;
  const startMs = nowMs - windowHours * 3600000;
  const endMs = nowMs + futureMs;
  const nowPct = ((nowMs - startMs) / (endMs - startMs)) * 100;

  const ticks = useMemo(() => {
    const count = 6;
    return Array.from({ length: count }, (_, idx) => {
      const pct = (idx / count) * 100;
      const ms = startMs + ((endMs - startMs) * idx) / count;
      const d = new Date(ms);
      const label =
        windowHours <= 24
          ? d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false })
          : d.toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", hour12: false });
      return { pct, label };
    });
  }, [startMs, endMs, windowHours]);

  return (
    <div>
      <PageIntro
        kicker="WORKSPACE / INTEL TIMETABLE"
        title="Intel Timetable · 多泳道影响时域视图"
        description="用横向时间轴与彩色向右衰减浅阴影直观呈现每类事件的发生时刻与持续影响时长。当前已接入 Phase 1 真实链上巨鲸、快讯与评分事件，Phase 2 将叠加 BTC/SPY 价格曲线与美股财报/FOMC 未来日程。"
      />

      <PlannedBanner
        phase="Phase 2 完整版增强"
        title="当前为实时数据原型（链上巨鲸 / 快讯 / 评分已接通）"
        description="Phase 2 将新增：① 顶部联动 BTC / SPY 价格参考曲线；② 宏观日历（FOMC/CPI/非农）与美股 15–30 标的财报未来日程（带提前预热阴影）；③ Phase 3 Event Study 自动校准阴影衰减时长。"
        tags={["BTC/SPY 价格叠加", "FOMC / CPI / 财报日程", "Event Study 自动时长校准"]}
      />

      <div className="filter-bar section-gap">
        <span className="eyebrow">时域缩放</span>
        {([6, 24, 72, 168] as WindowHours[]).map((h) => (
          <button
            key={h}
            className={`button ${windowHours === h ? "active" : ""}`}
            onClick={() => setWindowHours(h)}
          >
            {h < 24 ? `${h}H` : `${h / 24}D`}
          </button>
        ))}

        <span className="eyebrow" style={{ marginLeft: 12 }}>标的筛选</span>
        <select className="select-field" value={symbolFilter} onChange={(e) => setSymbolFilter(e.target.value)}>
          {symbols.map((s) => (
            <option key={s} value={s}>{s === "ALL" ? "全部标的" : s}</option>
          ))}
        </select>

        <div className="tag-row" style={{ marginLeft: "auto" }}>
          <span className="tag good">绿 · 利多/增持</span>
          <span className="tag bad">红 · 利空/紧急</span>
          <span className="tag warn">琥珀 · 波动/资金异动</span>
          <span className="tag">蓝 · 中性情报</span>
        </div>
      </div>

      <div className="tt-container">
        <div className="tt-axis">
          <div className="tt-axis__label">SWIMLANE / 时域</div>
          <div className="tt-axis__ticks">
            {ticks.map((t) => (
              <div className="tt-tick" key={t.pct} style={{ left: `${t.pct}%` }}>
                {t.label}
              </div>
            ))}
            <div className="tt-now-line" style={{ left: `${nowPct}%` }} title="当前时间 NOW" />
          </div>
        </div>

        {LANES.map((lane) => {
          const laneEvents = filteredEvents.filter((e) => e.swimlane === lane.key);
          const packed = packLane(laneEvents, startMs, endMs);
          const trackHeight = Math.max(66, packed.rows * 30 + 18);
          return (
            <div className="tt-lane" key={lane.key}>
              <div className="tt-lane__head">
                <strong>{lane.label}</strong>
                <small>{lane.sub}</small>
              </div>
              <div className="tt-lane__track" style={{ height: trackHeight }}>
                <div className="tt-now-line" style={{ left: `${nowPct}%` }} />
                {lane.planned ? (
                  <div style={{ padding: "18px 16px", fontSize: 11.5 }} className="muted-text mono">
                    [Phase 2 待接入] 将渲染未来/历史{lane.label}预热与消化阴影带
                  </div>
                ) : packed.items.length === 0 ? (
                  <div style={{ padding: "18px 16px", fontSize: 11.5 }} className="muted-text mono">
                    当前 {windowHours}h 窗口内暂无事件
                  </div>
                ) : (
                  packed.items.map(({ event, leftPct, widthPct, row }) => (
                    <div
                      key={event.eventId}
                      className={`tt-event ${event.direction}`}
                      style={{
                        left: `${leftPct}%`,
                        width: `${widthPct}%`,
                        top: `${8 + row * 28}px`,
                      }}
                      title={`${event.title} · 影响窗 ${Math.round(event.impactWindow.decayMinutes / 60)}h`}
                      onClick={() => setSelected(event)}
                    >
                      <span className="tt-event__anchor" />
                      <span className="tt-event__text">{event.title}</span>
                    </div>
                  ))
                )}
              </div>
            </div>
          );
        })}
      </div>

      {selected ? (
        <Panel
          className="section-gap"
          kicker="EVENT INSPECTOR"
          title={selected.title}
          edge="accent"
          right={
            <>
              <StatusChip text={`${selected.swimlane} · ${selected.sourceName}`} tone="info" />
              <button className="button" onClick={() => setSelected(null)}>关闭</button>
            </>
          }
        >
          <div className="grid-equal">
            <div className="kv-list">
              <div className="kv-row"><span>发生时间</span><strong className="mono">{formatLocalTime(selected.occurredAt)} ({formatRelative(selected.occurredAt)})</strong></div>
              <div className="kv-row"><span>关联标的</span><strong className="mono">{selected.symbols.join(", ")}</strong></div>
              <div className="kv-row"><span>方向 / 级别</span><strong className="mono">{selected.direction.toUpperCase()} / {selected.severity.toUpperCase()}</strong></div>
              <div className="kv-row"><span>影响时域阴影</span><strong className="mono">前 {selected.impactWindow.leadMinutes}m + 后 {selected.impactWindow.decayMinutes}m ({selected.impactWindow.source})</strong></div>
            </div>
            <div>
              <span className="eyebrow">摘要与 Event Study 锚点</span>
              <p style={{ marginTop: 8, lineHeight: 1.6, color: "var(--text-soft)" }}>{selected.summary || "无额外摘要。"}</p>
              {selected.url ? (
                <a className="button" href={selected.url} target="_blank" rel="noreferrer">查看原链接 ↗</a>
              ) : null}
              <p className="muted-text" style={{ marginTop: 12, fontSize: 11.5 }}>
                Phase 3 接入 Event Study 后，此处将自动展示历史同类事件在 T+1h / 4h / 24h / 7d 的统计收益分布与胜率。
              </p>
            </div>
          </div>
        </Panel>
      ) : null}
    </div>
  );
}
