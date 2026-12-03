import React, { useMemo, useState } from "react";
import { RefreshCw } from "lucide-react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice, formatRelative } from "../lib/format";
import { MetricItem, PageIntro, Panel, StatusChip } from "../components/Ui";
import type { IntelEvent, SmartMoneyEnvelope, TimetableData } from "../types/api";

const LANES: Array<{ key: IntelEvent["swimlane"]; label: string; sub: string }> = [
  { key: "macro", label: "宏观 & 期权交割", sub: "FOMC / CPI / NFP / Deribit" },
  { key: "us_equity", label: "美股财报日程", sub: "自选26 + ≥$50B 权重" },
  { key: "whale", label: "链上巨鲸 & 带单", sub: "HL 5巨鲸 / OKX 平仓" },
  { key: "intel", label: "链上与新闻快讯", sub: "xmon 6源 / TG Watch" },
  { key: "signal", label: "量化机会信号", sub: "六维评分 ≥65" },
];

type RangePreset = "24h" | "3d" | "7d" | "14d" | "future14d";

const RANGE_SPECS: Record<RangePreset, { label: string; pastHours: number; futureHours: number }> = {
  "24h": { label: "24H", pastHours: 20, futureHours: 4 },
  "3d": { label: "3D", pastHours: 48, futureHours: 24 },
  "7d": { label: "7D", pastHours: 120, futureHours: 48 },
  "14d": { label: "14D 全景", pastHours: 168, futureHours: 168 },
  future14d: { label: "未来 14 天日程", pastHours: 6, futureHours: 336 },
};

type OverlayPreset = "BTC+SPY" | "BTC+QQQ" | "BTC+NVDA" | "BTC+ANT" | "ETH+MSTR" | "SINGLE";

const OVERLAY_PAIRS: Record<Exclude<OverlayPreset, "SINGLE">, [string, string]> = {
  "BTC+SPY": ["BTC", "SPY"],
  "BTC+QQQ": ["BTC", "QQQ"],
  "BTC+NVDA": ["BTC", "NVDA"],
  "BTC+ANT": ["BTC", "ANT"],
  "ETH+MSTR": ["ETH", "MSTR"],
};

interface PackedEvent {
  event: IntelEvent;
  leftPct: number;
  widthPct: number;
  anchorOffsetPct: number;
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
    const decayMs = Math.max(45, ev.impactWindow?.decayMinutes || 120) * 60000;
    const evStart = tMs - leadMs;
    const evEnd = tMs + decayMs;
    if (evEnd < startMs || evStart > endMs) continue;

    const clampedStart = Math.max(startMs, evStart);
    const clampedEnd = Math.min(endMs, evEnd);
    const leftPct = ((clampedStart - startMs) / span) * 100;
    const widthPct = Math.max(3.6, ((clampedEnd - clampedStart) / span) * 100);
    const rawAnchor = ((tMs - clampedStart) / Math.max(1, clampedEnd - clampedStart)) * 100;
    const anchorOffsetPct = Math.max(0, Math.min(100, rawAnchor));

    let assigned = rowEnds.findIndex((endPct) => leftPct >= endPct + 0.6);
    if (assigned === -1) {
      assigned = rowEnds.length;
      rowEnds.push(leftPct + widthPct);
    } else {
      rowEnds[assigned] = leftPct + widthPct;
    }
    if (assigned < 6) {
      items.push({ event: ev, leftPct, widthPct, anchorOffsetPct, row: assigned });
    }
  }
  return { items, rows: Math.max(1, Math.min(6, rowEnds.length)) };
}

function nearestPoint(pts: Array<[number, number]>, targetSec: number): [number, number] | null {
  if (!pts.length) return null;
  let best = pts[0];
  let bestDiff = Math.abs(pts[0][0] - targetSec);
  for (let i = 1; i < pts.length; i++) {
    const d = Math.abs(pts[i][0] - targetSec);
    if (d < bestDiff) {
      bestDiff = d;
      best = pts[i];
    }
  }
  return bestDiff <= 4 * 86400 ? best : null;
}

export function TimetablePage() {
  const [rangePreset, setRangePreset] = useState<RangePreset>("7d");
  const [overlayMode, setOverlayMode] = useState<OverlayPreset>("BTC+SPY");
  const [singleSymbol, setSingleSymbol] = useState<string>("BTC");
  const [symbolFilter, setSymbolFilter] = useState<string>("ALL");
  const [severityFilter, setSeverityFilter] = useState<"all" | "high">("all");
  const [enabledLanes, setEnabledLanes] = useState<Record<string, boolean>>({
    macro: true,
    us_equity: true,
    whale: true,
    intel: true,
    signal: true,
  });
  const [selected, setSelected] = useState<IntelEvent | null>(null);
  const [hoverPct, setHoverPct] = useState<number | null>(null);

  const res = useApi<SmartMoneyEnvelope<TimetableData>>("/api/smart-money/timetable", 60000);
  const data = res.data?.data;
  const events = data?.events || [];
  const priceOverlay = data?.priceOverlay || {};
  const availableOverlaySyms = useMemo(() => Object.keys(priceOverlay).sort(), [priceOverlay]);

  const spec = RANGE_SPECS[rangePreset];
  const nowMs = (data?.nowTs ? data.nowTs * 1000 : Date.now());
  const startMs = nowMs - spec.pastHours * 3600000;
  const endMs = nowMs + spec.futureHours * 3600000;
  const spanMs = Math.max(1, endMs - startMs);
  const nowPct = Math.max(0, Math.min(100, ((nowMs - startMs) / spanMs) * 100));

  const symbols = useMemo(() => {
    const s = new Set<string>();
    events.forEach((e) => e.symbols.forEach((sym) => s.add(sym)));
    return ["ALL", ...Array.from(s).sort().slice(0, 24)];
  }, [events]);

  const filteredEvents = useMemo(() => {
    return events.filter((e) => {
      if (!enabledLanes[e.swimlane]) return false;
      if (symbolFilter !== "ALL" && !e.symbols.includes(symbolFilter)) return false;
      if (severityFilter === "high" && !["high", "critical"].includes(e.severity)) return false;
      return true;
    });
  }, [events, enabledLanes, symbolFilter, severityFilter]);

  const ticks = useMemo(() => {
    const count = 7;
    return Array.from({ length: count }, (_, idx) => {
      const pct = (idx / count) * 100;
      const ms = startMs + (spanMs * idx) / count;
      const d = new Date(ms);
      const label =
        spec.pastHours + spec.futureHours <= 36
          ? d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false })
          : d.toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", hour12: false });
      return { pct, label };
    });
  }, [startMs, spanMs, spec]);

  // Build synchronized price overlay SVG geometry
  const overlayCalc = useMemo(() => {
    const startSec = startMs / 1000;
    const endSec = endMs / 1000;
    const isSingle = overlayMode === "SINGLE";
    const symA = isSingle ? singleSymbol : OVERLAY_PAIRS[overlayMode][0];
    const symB = isSingle ? null : OVERLAY_PAIRS[overlayMode][1];

    const sliceSeries = (sym: string | null) => {
      if (!sym) return [];
      const raw = priceOverlay[sym] || [];
      return raw.filter(([ts]) => ts >= startSec && ts <= endSec);
    };

    const rawA = sliceSeries(symA);
    const rawB = sliceSeries(symB);
    const baseA = rawA.length ? rawA[0][1] : null;
    const baseB = rawB.length ? rawB[0][1] : null;

    const mappedA = rawA.map(([ts, px]) => ({
      ts,
      px,
      val: isSingle ? px : baseA ? ((px / baseA) - 1) * 100 : 0,
    }));
    const mappedB = rawB.map(([ts, px]) => ({
      ts,
      px,
      val: baseB ? ((px / baseB) - 1) * 100 : 0,
    }));

    const allVals = [...mappedA.map((p) => p.val), ...mappedB.map((p) => p.val)];
    if (!allVals.length) {
      return { symA, symB, isSingle, rawA, rawB, baseA, baseB, pathA: "", pathB: "", minV: 0, maxV: 0, zeroY: 78 };
    }
    let minV = Math.min(...allVals);
    let maxV = Math.max(...allVals);
    if (Math.abs(maxV - minV) < 1e-6) {
      minV -= 1;
      maxV += 1;
    }
    const padV = (maxV - minV) * 0.12;
    minV -= padV;
    maxV += padV;
    const W = 1000;
    const H = 156;
    const toX = (ts: number) => ((ts * 1000 - startMs) / spanMs) * W;
    const toY = (val: number) => H - 14 - ((val - minV) / (maxV - minV)) * (H - 28);

    const pathA = mappedA.map((p, i) => `${i === 0 ? "M" : "L"}${toX(p.ts).toFixed(1)},${toY(p.val).toFixed(1)}`).join(" ");
    const pathB = mappedB.map((p, i) => `${i === 0 ? "M" : "L"}${toX(p.ts).toFixed(1)},${toY(p.val).toFixed(1)}`).join(" ");
    const zeroY = !isSingle && minV < 0 && maxV > 0 ? toY(0) : null;

    return { symA, symB, isSingle, rawA, rawB, baseA, baseB, pathA, pathB, minV, maxV, zeroY };
  }, [priceOverlay, overlayMode, singleSymbol, startMs, endMs, spanMs]);

  const hoverInfo = useMemo(() => {
    if (hoverPct === null) return null;
    const targetMs = startMs + (spanMs * hoverPct) / 100;
    const targetSec = targetMs / 1000;
    const ptA = nearestPoint(overlayCalc.rawA, targetSec);
    const ptB = nearestPoint(overlayCalc.rawB, targetSec);
    const pctA = ptA && overlayCalc.baseA ? ((ptA[1] / overlayCalc.baseA) - 1) * 100 : null;
    const pctB = ptB && overlayCalc.baseB ? ((ptB[1] / overlayCalc.baseB) - 1) * 100 : null;
    return {
      iso: new Date(targetMs).toISOString(),
      isFuture: targetMs > nowMs,
      ptA,
      ptB,
      pctA,
      pctB,
    };
  }, [hoverPct, startMs, spanMs, nowMs, overlayCalc]);

  const selectedBand = useMemo(() => {
    if (!selected?.occurredTs) return null;
    const tMs = selected.occurredTs * 1000;
    const s = Math.max(startMs, tMs - (selected.impactWindow?.leadMinutes || 0) * 60000);
    const e = Math.min(endMs, tMs + Math.max(45, selected.impactWindow?.decayMinutes || 120) * 60000);
    if (e < startMs || s > endMs) return null;
    return {
      leftPct: ((s - startMs) / spanMs) * 100,
      widthPct: Math.max(1.5, ((e - s) / spanMs) * 100),
    };
  }, [selected, startMs, endMs, spanMs]);

  const handleTrackMouseMove = (event: React.MouseEvent<HTMLDivElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const pct = Math.max(0, Math.min(100, ((event.clientX - rect.left) / rect.width) * 100));
    setHoverPct(pct);
  };

  const toggleLane = (key: string) => {
    setEnabledLanes((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const upcoming = data?.upcomingHighlights || [];

  return (
    <div>
      <PageIntro
        kicker="WORKSPACE / INTEL TIMETABLE"
        title="Intel Timetable · 双标的同轴价格与多泳道影响时域"
        description="顶部同步叠加双标的 1H 相对涨跌幅（或单标的绝对价），下方 5 条泳道以彩色预热/衰减浅阴影呈现过去事件与未来宏观/财报/期权交割日程。悬停可触发贯穿全图的垂直联动准星。"
        actions={
          <button className="button" onClick={res.refresh}>
            <RefreshCw size={12} /> 刷新时间轴
          </button>
        }
      />

      <section className="metrics-strip">
        <MetricItem label="TIMETABLE EVENTS" value={events.length} note="过去 10 天 + 未来 21 天全源事件" />
        <MetricItem
          label="NEXT CRITICAL / HIGH"
          value={upcoming[0] ? `${upcoming[0].hoursAway >= 0 ? `T-${upcoming[0].hoursAway.toFixed(0)}h` : "NOW"}` : "—"}
          note={upcoming[0]?.title || "暂无近期日程"}
          tone="warning-text"
        />
        <MetricItem
          label="PRICE OVERLAYS"
          value={`${availableOverlaySyms.length} ASSETS`}
          note="BTC / ETH / SPY / QQQ / NVDA / ANT / SKHY / MSTR"
          tone="positive"
        />
        <MetricItem
          label="VISIBLE IN VIEW"
          value={filteredEvents.length}
          note={`当前窗口 ${spec.label}`}
        />
      </section>

      <div className="filter-bar section-gap">
        <span className="eyebrow">时域</span>
        {(Object.keys(RANGE_SPECS) as RangePreset[]).map((key) => (
          <button
            key={key}
            className={`button ${rangePreset === key ? "active" : ""}`}
            onClick={() => setRangePreset(key)}
          >
            {RANGE_SPECS[key].label}
          </button>
        ))}

        <span className="eyebrow" style={{ marginLeft: 10 }}>价格叠加</span>
        {(["BTC+SPY", "BTC+QQQ", "BTC+NVDA", "BTC+ANT", "ETH+MSTR", "SINGLE"] as OverlayPreset[]).map((mode) => (
          <button
            key={mode}
            className={`button ${overlayMode === mode ? "active" : ""}`}
            onClick={() => setOverlayMode(mode)}
          >
            {mode === "SINGLE" ? "单标的绝对价" : mode}
          </button>
        ))}
        {overlayMode === "SINGLE" ? (
          <select className="select-field" value={singleSymbol} onChange={(e) => setSingleSymbol(e.target.value)}>
            {(availableOverlaySyms.length ? availableOverlaySyms : ["BTC", "SPY", "NVDA", "ANT", "SKHY"]).map((s) => (
              <option key={s} value={s}>{s}</option>
            ))}
          </select>
        ) : null}
      </div>

      <div className="filter-bar">
        <span className="eyebrow">泳道</span>
        {LANES.map((lane) => (
          <button
            key={lane.key}
            className={`button ${enabledLanes[lane.key] ? "active" : ""}`}
            onClick={() => toggleLane(lane.key)}
          >
            {lane.label}
          </button>
        ))}

        <select className="select-field" value={symbolFilter} onChange={(e) => setSymbolFilter(e.target.value)} style={{ marginLeft: "auto" }}>
          {symbols.map((s) => (
            <option key={s} value={s}>{s === "ALL" ? "全部标的" : s}</option>
          ))}
        </select>

        <button
          className={`button ${severityFilter === "high" ? "active" : ""}`}
          onClick={() => setSeverityFilter((v) => (v === "all" ? "high" : "all"))}
        >
          {severityFilter === "high" ? "仅高影响/一级 ✓" : "全部影响级别"}
        </button>
      </div>

      <div className="tt-container" onMouseLeave={() => setHoverPct(null)}>
        {/* Live Crosshair HUD */}
        <div className="tt-hud">
          <div>
            <span style={{ color: "var(--accent)", fontWeight: 600 }}>● {overlayCalc.symA}</span>
            {overlayCalc.symB ? <span style={{ color: "var(--blue)", fontWeight: 600, marginLeft: 14 }}>● {overlayCalc.symB}</span> : null}
            <span className="muted-text" style={{ marginLeft: 14 }}>
              {overlayCalc.isSingle ? "绝对价格 (USD)" : "窗口起点归一化涨跌幅 (%)"}
            </span>
          </div>
          <div>
            {hoverInfo ? (
              <span>
                <strong>{formatLocalTime(hoverInfo.iso)}</strong>
                {hoverInfo.isFuture ? (
                  <span className="warning-text" style={{ marginLeft: 10 }}>[未来日程区间]</span>
                ) : (
                  <>
                    {hoverInfo.ptA ? (
                      <span style={{ color: "var(--accent)", marginLeft: 12 }}>
                        {overlayCalc.symA}: {formatPrice(hoverInfo.ptA[1])} ({formatPct(hoverInfo.pctA)})
                      </span>
                    ) : null}
                    {overlayCalc.symB && hoverInfo.ptB ? (
                      <span style={{ color: "var(--blue)", marginLeft: 12 }}>
                        {overlayCalc.symB}: {formatPrice(hoverInfo.ptB[1])} ({formatPct(hoverInfo.pctB)})
                      </span>
                    ) : null}
                  </>
                )}
              </span>
            ) : (
              <span className="muted-text">悬停价格轨或泳道启用垂直联动准星 · 点击事件高亮影响区间</span>
            )}
          </div>
        </div>

        {/* Time Axis */}
        <div className="tt-axis">
          <div className="tt-axis__label">时域 / NOW</div>
          <div className="tt-axis__ticks" onMouseMove={handleTrackMouseMove}>
            {ticks.map((t) => (
              <div className="tt-tick" key={t.pct} style={{ left: `${t.pct}%` }}>{t.label}</div>
            ))}
            <div className="tt-now-line" style={{ left: `${nowPct}%` }} title="NOW" />
            {hoverPct !== null ? <div className="tt-crosshair" style={{ left: `${hoverPct}%` }} /> : null}
          </div>
        </div>

        {/* Synchronized Price Overlay Track */}
        <div className="tt-price-row">
          <div className="tt-lane__head">
            <strong>{overlayCalc.symB ? `${overlayCalc.symA} vs ${overlayCalc.symB}` : overlayCalc.symA}</strong>
            <small>{overlayCalc.isSingle ? "1H 绝对价" : "1H 归一化 %"}</small>
            <small className="mono">
              {overlayCalc.pathA
                ? `${overlayCalc.isSingle ? formatPrice(overlayCalc.maxV) : formatPct(overlayCalc.maxV, 1)} / ${overlayCalc.isSingle ? formatPrice(overlayCalc.minV) : formatPct(overlayCalc.minV, 1)}`
                : "未来区间无行情"}
            </small>
          </div>
          <div className="tt-price-track" onMouseMove={handleTrackMouseMove}>
            {nowPct < 100 ? (
              <div className="tt-future-shade" style={{ left: `${nowPct}%`, width: `${100 - nowPct}%` }} />
            ) : null}
            {selectedBand ? (
              <div className="tt-selected-band" style={{ left: `${selectedBand.leftPct}%`, width: `${selectedBand.widthPct}%` }} />
            ) : null}
            <svg viewBox="0 0 1000 156" preserveAspectRatio="none" style={{ width: "100%", height: "100%", display: "block", position: "relative", zIndex: 3 }}>
              {overlayCalc.zeroY !== null ? (
                <line x1={0} y1={overlayCalc.zeroY} x2={1000} y2={overlayCalc.zeroY} stroke="rgba(140,155,150,0.35)" strokeDasharray="4 4" strokeWidth={1} />
              ) : null}
              {overlayCalc.pathB ? (
                <path d={overlayCalc.pathB} fill="none" stroke="#78a9e8" strokeWidth={2} vectorEffect="non-scaling-stroke" />
              ) : null}
              {overlayCalc.pathA ? (
                <path d={overlayCalc.pathA} fill="none" stroke="#4fe0a5" strokeWidth={2.2} vectorEffect="non-scaling-stroke" />
              ) : null}
            </svg>
            <div className="tt-now-line" style={{ left: `${nowPct}%` }} />
            {hoverPct !== null ? <div className="tt-crosshair" style={{ left: `${hoverPct}%` }} /> : null}
          </div>
        </div>

        {/* 5 Swimlanes */}
        {LANES.filter((l) => enabledLanes[l.key]).map((lane) => {
          const laneEvents = filteredEvents.filter((e) => e.swimlane === lane.key);
          const packed = packLane(laneEvents, startMs, endMs);
          const trackHeight = Math.max(66, packed.rows * 30 + 18);
          return (
            <div className="tt-lane" key={lane.key}>
              <div className="tt-lane__head">
                <strong>{lane.label}</strong>
                <small>{lane.sub}</small>
                <small>{packed.items.length} 条可见</small>
              </div>
              <div className="tt-lane__track" style={{ height: trackHeight }} onMouseMove={handleTrackMouseMove}>
                {nowPct < 100 ? (
                  <div className="tt-future-shade" style={{ left: `${nowPct}%`, width: `${100 - nowPct}%` }} />
                ) : null}
                {selectedBand ? (
                  <div className="tt-selected-band" style={{ left: `${selectedBand.leftPct}%`, width: `${selectedBand.widthPct}%` }} />
                ) : null}
                <div className="tt-now-line" style={{ left: `${nowPct}%` }} />
                {hoverPct !== null ? <div className="tt-crosshair" style={{ left: `${hoverPct}%` }} /> : null}
                {packed.items.length === 0 ? (
                  <div style={{ padding: "18px 16px", fontSize: 11.5 }} className="muted-text mono">
                    当前 {spec.label} 窗口内暂无匹配事件
                  </div>
                ) : (
                  packed.items.map(({ event, leftPct, widthPct, anchorOffsetPct, row }) => (
                    <div
                      key={event.eventId}
                      className={`tt-event ${event.direction} ${selected?.eventId === event.eventId ? "selected" : ""} ${event.isScheduled ? "scheduled" : ""}`}
                      style={{
                        left: `${leftPct}%`,
                        width: `${widthPct}%`,
                        top: `${8 + row * 28}px`,
                      }}
                      title={`${event.title} · 预热 ${event.impactWindow.leadMinutes}m / 影响 ${Math.round(event.impactWindow.decayMinutes / 60)}h`}
                      onClick={() => setSelected(event)}
                    >
                      <span
                        className="tt-event__anchor"
                        style={anchorOffsetPct > 5 ? { marginLeft: `${Math.min(45, anchorOffsetPct)}%` } : undefined}
                      />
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
          kicker="EVENT INSPECTOR · 已在上方价格图高亮影响时域"
          title={selected.title}
          edge="accent"
          right={
            <>
              <StatusChip text={selected.isScheduled ? "未来日程" : "已发生事件"} tone={selected.isScheduled ? "warn" : "good"} />
              <StatusChip text={`${selected.swimlane} · ${selected.sourceName}`} tone="info" />
              <button className="button" onClick={() => setSelected(null)}>关闭高亮</button>
            </>
          }
        >
          <div className="grid-equal">
            <div className="kv-list">
              <div className="kv-row"><span>发生 / 预定时间</span><strong className="mono">{formatLocalTime(selected.occurredAt)} ({selected.isScheduled ? "即将到来" : formatRelative(selected.occurredAt)})</strong></div>
              <div className="kv-row"><span>关联标的</span><strong className="mono">{selected.symbols.join(", ")}</strong></div>
              <div className="kv-row"><span>方向 / 影响级别</span><strong className="mono">{selected.direction.toUpperCase()} / {selected.severity.toUpperCase()}</strong></div>
              <div className="kv-row"><span>影响时域阴影</span><strong className="mono">提前预热 {selected.impactWindow.leadMinutes}m + 持续消化 {selected.impactWindow.decayMinutes}m ({selected.impactWindow.source})</strong></div>
            </div>
            <div>
              <span className="eyebrow">事件说明与 Phase 3 Event Study 挂钩位</span>
              <p style={{ marginTop: 8, lineHeight: 1.6, color: "var(--text-soft)" }}>{selected.summary || "无额外摘要。"}</p>
              {selected.url ? (
                <a className="button" href={selected.url} target="_blank" rel="noreferrer">查看原文 ↗</a>
              ) : null}
              <p className="muted-text" style={{ marginTop: 10, fontSize: 11.5 }}>
                Phase 3 接入 Event Study 后，此处将自动展示同类事件在 T+1h/4h/24h/7d 的历史收益分布并用真实波动衰减替代默认阴影长度。
              </p>
            </div>
          </div>
        </Panel>
      ) : null}

      <Panel
        className="section-gap"
        kicker="UPCOMING CATALYSTS"
        title="未来关键宏观、期权交割与财报倒计时"
        description="点击任意日程可直接在上方 Timetable 中高亮定位其预热与影响窗口"
        flush
      >
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>时间 (本地)</th>
                <th>倒计时</th>
                <th>类型</th>
                <th>事件标题</th>
                <th>关联标的</th>
                <th className="right">影响级别</th>
              </tr>
            </thead>
            <tbody>
              {upcoming.map((u) => {
                const matched = events.find((e) => e.eventId === u.eventId);
                const countdown =
                  u.hoursAway <= 0
                    ? "进行中"
                    : u.hoursAway < 48
                    ? `${u.hoursAway.toFixed(1)}h 后`
                    : `${(u.hoursAway / 24).toFixed(1)} 天后`;
                return (
                  <tr
                    key={u.eventId}
                    className="clickable"
                    onClick={() => {
                      if (matched) {
                        setSelected(matched);
                        if (u.hoursAway > 48) setRangePreset("14d");
                      }
                    }}
                  >
                    <td className="mono" style={{ whiteSpace: "nowrap" }}>{formatLocalTime(u.occurredAt)}</td>
                    <td className="mono warning-text"><strong>{countdown}</strong></td>
                    <td><span className="tag">{u.category}</span></td>
                    <td>
                      <strong>{u.title}</strong>
                      {u.summary ? <div className="muted-text" style={{ fontSize: 11 }}>{u.summary}</div> : null}
                    </td>
                    <td>
                      <div className="tag-row">{u.symbols.slice(0, 4).map((s) => <span className="tag" key={s}>{s}</span>)}</div>
                    </td>
                    <td className="right">
                      <StatusChip text={u.severity} tone={u.severity === "critical" ? "bad" : u.severity === "high" ? "warn" : "info"} />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Panel>
    </div>
  );
}
