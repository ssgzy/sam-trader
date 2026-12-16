import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { BookOpen, Calendar, ChevronLeft, ChevronRight, LocateFixed, RotateCcw, Save, SlidersHorizontal, ZoomIn, ZoomOut } from "lucide-react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice, formatRelative, safeHttpUrl } from "../lib/format";
import { MetricItem, PageIntro, Panel, RefreshButton, StatusChip } from "../components/Ui";
import type { EventOverridesData, IntelEvent, JournalEnvelope, SmartMoneyEnvelope, TimetableData, TimetableEventOverride } from "../types/api";

const LANES: Array<{ key: IntelEvent["swimlane"]; label: string; sub: string }> = [
  { key: "macro", label: "宏观 & 期权交割", sub: "FOMC / CPI / NFP / Deribit" },
  { key: "us_equity", label: "美股 / 港股 & SEC", sub: "美股财报 · SEC 8-K/Form4 · HKEX 公告" },
  { key: "whale", label: "链上巨鲸 & 带单", sub: "HL 5巨鲸 / OKX 平仓" },
  { key: "intel", label: "链上与新闻快讯", sub: "Yahoo/RSS 公共新闻 / xmon" },
  { key: "signal", label: "量化机会信号", sub: "六维评分 ≥65" },
];

function symbolCurrency(sym: string | null | undefined): string {
  return sym && sym.toUpperCase().endsWith(".HK") ? "HKD" : "USD";
}

function marketMeta(market: IntelEvent["market"]): { label: string; short: string; tone: "good" | "warn" | "info" | "neutral"; currency: string } {
  if (market === "hk_equity") return { label: "港股 HKEX · HKD", short: "HKEX", tone: "warn", currency: "HKD" };
  if (market === "us_equity") return { label: "美股 US · USD", short: "US", tone: "info", currency: "USD" };
  if (market === "crypto") return { label: "加密 CRYPTO", short: "CRYPTO", tone: "good", currency: "USD" };
  return { label: "宏观 MACRO", short: "MACRO", tone: "neutral", currency: "USD" };
}

function studyCategoryMeta(cat?: string): { pill: string; badge: string; tone: "warn" | "info" | "good" | "neutral" } | null {
  if (cat === "SEC_8K") return { pill: "8-K", badge: "SEC 8-K", tone: "warn" };
  if (cat === "SEC_FORM4") return { pill: "F4", badge: "SEC Form 4", tone: "info" };
  if (cat === "HKEX_EVENT") return { pill: "HKEX", badge: "HKEX 公告", tone: "warn" };
  return null;
}

const HOUR_MS = 3600_000;
const DAY_MS = 24 * HOUR_MS;
const MIN_SPAN_MS = 6 * HOUR_MS;
const MAX_SPAN_MS = 150 * DAY_MS;

type QuickPresetKey = "past24h" | "past7d" | "past30d" | "past90d" | "aroundNow" | "future21d";

const QUICK_PRESETS: Array<{ key: QuickPresetKey; label: string; pastHours: number; futureHours: number }> = [
  { key: "past24h", label: "过去 24H", pastHours: 24, futureHours: 3 },
  { key: "past7d", label: "过去 7D", pastHours: 144, futureHours: 24 },
  { key: "past30d", label: "过去 30D 复盘", pastHours: 720, futureHours: 48 },
  { key: "past90d", label: "过去 90D 宏观", pastHours: 2160, futureHours: 120 },
  { key: "aroundNow", label: "NOW ±7D", pastHours: 168, futureHours: 168 },
  { key: "future21d", label: "未来 21D 日程", pastHours: 24, futureHours: 504 },
];

type OverlayPreset = "BTC+SPY" | "BTC+QQQ" | "BTC+NVDA" | "BTC+ANT" | "BTC+SKHY" | "ETH+MSTR" | "SINGLE";

const OVERLAY_PAIRS: Record<Exclude<OverlayPreset, "SINGLE">, [string, string]> = {
  "BTC+SPY": ["BTC", "SPY"],
  "BTC+QQQ": ["BTC", "QQQ"],
  "BTC+NVDA": ["BTC", "NVDA"],
  "BTC+ANT": ["BTC", "ANT"],
  "BTC+SKHY": ["BTC", "SKHY"],
  "ETH+MSTR": ["ETH", "MSTR"],
};

interface PackedEvent {
  event: IntelEvent;
  leftPct: number;
  widthPct: number;
  anchorOffsetPct: number;
  row: number;
}

function clampViewport(startMs: number, endMs: number, minB: number, maxB: number): [number, number] {
  let span = Math.max(MIN_SPAN_MS, Math.min(MAX_SPAN_MS, endMs - startMs));
  const totalBound = Math.max(MIN_SPAN_MS, maxB - minB);
  if (span > totalBound) span = totalBound;
  let s = startMs;
  let e = s + span;
  if (s < minB) {
    s = minB;
    e = s + span;
  }
  if (e > maxB) {
    e = maxB;
    s = e - span;
  }
  return [Math.max(minB, s), Math.min(maxB, e)];
}

function formatSpanLabel(spanMs: number): string {
  const hours = spanMs / HOUR_MS;
  if (hours < 48) return `${hours.toFixed(1)} 小时`;
  return `${(hours / 24).toFixed(1)} 天`;
}

function packLane(events: IntelEvent[], startMs: number, endMs: number): { items: PackedEvent[]; rows: number; totalVisible: number } {
  const span = Math.max(1, endMs - startMs);
  const sorted = [...events]
    .filter((e) => e.occurredTs)
    .sort((a, b) => (a.occurredTs || 0) - (b.occurredTs || 0));

  const rowEnds: number[] = [];
  const items: PackedEvent[] = [];
  let totalVisible = 0;

  for (const ev of sorted) {
    const tMs = (ev.occurredTs || 0) * 1000;
    const leadMs = (ev.impactWindow?.leadMinutes || 0) * 60000;
    const decayMs = Math.max(45, ev.impactWindow?.decayMinutes || 120) * 60000;
    const evStart = tMs - leadMs;
    const evEnd = tMs + decayMs;
    if (evEnd < startMs || evStart > endMs) continue;
    totalVisible += 1;

    const clampedStart = Math.max(startMs, evStart);
    const clampedEnd = Math.min(endMs, evEnd);
    const leftPct = ((clampedStart - startMs) / span) * 100;
    const widthPct = Math.max(2.6, ((clampedEnd - clampedStart) / span) * 100);
    const rawAnchor = ((tMs - clampedStart) / Math.max(1, clampedEnd - clampedStart)) * 100;
    const anchorOffsetPct = Math.max(0, Math.min(100, rawAnchor));

    let assigned = rowEnds.findIndex((endPct) => leftPct >= endPct + 0.5);
    if (assigned === -1) {
      assigned = rowEnds.length;
      rowEnds.push(leftPct + widthPct);
    } else {
      rowEnds[assigned] = leftPct + widthPct;
    }
    if (assigned < 7) {
      items.push({ event: ev, leftPct, widthPct, anchorOffsetPct, row: assigned });
    }
  }
  return { items, rows: Math.max(1, Math.min(7, rowEnds.length)), totalVisible };
}

function nearestPoint(pts: Array<[number, number]>, targetSec: number, maxDiffSec: number): [number, number] | null {
  if (!pts.length) return null;
  let lo = 0;
  let hi = pts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (pts[mid][0] < targetSec) lo = mid + 1;
    else hi = mid;
  }
  let best = pts[lo];
  let bestDiff = Math.abs(best[0] - targetSec);
  if (lo > 0) {
    const prevDiff = Math.abs(pts[lo - 1][0] - targetSec);
    if (prevDiff < bestDiff) {
      best = pts[lo - 1];
      bestDiff = prevDiff;
    }
  }
  return bestDiff <= maxDiffSec ? best : null;
}

function mergePriceSeries(
  hourly: Array<[number, number]>,
  daily: Array<[number, number]>,
  startSec: number,
  endSec: number,
  spanMs: number
): { pts: Array<[number, number]>; resolution: "1H" | "1D" | "1D+1H" } {
  const preferDaily = spanMs > 32 * DAY_MS;
  if (preferDaily && daily.length) {
    return {
      pts: daily.filter(([ts]) => ts >= startSec - 2 * DAY_MS / 1000 && ts <= endSec + DAY_MS / 1000),
      resolution: "1D",
    };
  }
  const hSliced = hourly.filter(([ts]) => ts >= startSec - 7200 && ts <= endSec + 7200);
  if (!hSliced.length) {
    const dSliced = daily.filter(([ts]) => ts >= startSec - 2 * DAY_MS / 1000 && ts <= endSec + DAY_MS / 1000);
    return { pts: dSliced, resolution: "1D" };
  }
  const firstHourlyTs = hSliced[0][0];
  if (startSec < firstHourlyTs - 12 * 3600 && daily.length) {
    const olderDaily = daily.filter(([ts]) => ts >= startSec - 2 * DAY_MS / 1000 && ts < firstHourlyTs);
    if (olderDaily.length) {
      return { pts: [...olderDaily, ...hSliced], resolution: "1D+1H" };
    }
  }
  return { pts: hSliced, resolution: "1H" };
}

export function TimetablePage() {
  const [searchParams] = useSearchParams();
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
  const [tableTab, setTableTab] = useState<"viewport" | "upcoming">("viewport");
  const [isDragging, setIsDragging] = useState(false);

  const res = useApi<SmartMoneyEnvelope<TimetableData>>("/api/smart-money/timetable", 60000);
  const overridesRes = useApi<JournalEnvelope<EventOverridesData>>("/api/journal/event-overrides", 60000);
  const data = res.data?.data;
  const rawEvents = data?.events || [];
  const overridesById: Record<string, TimetableEventOverride> = overridesRes.data?.data?.byEventId || {};

  // Merge user-saved local overrides onto Timetable events (decay window, severity, personal note)
  const events = useMemo(() => {
    if (!Object.keys(overridesById).length) return rawEvents;
    return rawEvents.map((ev) => {
      const ov = overridesById[ev.eventId];
      if (!ov) return ev;
      return {
        ...ev,
        severity: ov.customSeverity || ev.severity,
        impactWindow: ov.customImpactMinutes
          ? { ...ev.impactWindow, decayMinutes: ov.customImpactMinutes, source: "user_override" }
          : ev.impactWindow,
      };
    });
  }, [rawEvents, overridesById]);

  const effectiveSelected = useMemo(() => {
    if (!selected) return null;
    return events.find((e) => e.eventId === selected.eventId) || selected;
  }, [events, selected]);

  // Event override editor form state
  const [ovImpactMinutes, setOvImpactMinutes] = useState<string>("");
  const [ovSeverity, setOvSeverity] = useState<string>("");
  const [ovNote, setOvNote] = useState<string>("");
  const [ovBusy, setOvBusy] = useState<boolean>(false);
  const [ovFeedback, setOvFeedback] = useState<{ tone: "good" | "bad"; text: string } | null>(null);

  useEffect(() => {
    setOvFeedback(null);
    if (!selected) return;
    const ov = overridesById[selected.eventId];
    setOvImpactMinutes(ov?.customImpactMinutes ? String(ov.customImpactMinutes) : "");
    setOvSeverity(ov?.customSeverity || "");
    setOvNote(ov?.personalNote || "");
  }, [selected?.eventId, overridesRes.data]);

  const handleSaveOverride = async (ev: React.FormEvent) => {
    ev.preventDefault();
    if (!effectiveSelected) return;
    setOvBusy(true);
    setOvFeedback(null);
    const parsedMin = ovImpactMinutes.trim() ? Number(ovImpactMinutes) : null;
    if (parsedMin !== null && (!Number.isFinite(parsedMin) || parsedMin < 15 || parsedMin > 43200)) {
      setOvBusy(false);
      setOvFeedback({ tone: "bad", text: "自定义影响时长须在 15 ~ 43200 分钟之间。" });
      return;
    }
    try {
      const resp = await fetch("/api/journal/event-overrides", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({
          eventId: effectiveSelected.eventId,
          customImpactMinutes: parsedMin !== null ? Math.round(parsedMin) : null,
          customSeverity: ovSeverity || null,
          personalNote: ovNote.trim(),
        }),
      });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setOvFeedback({ tone: "bad", text: body?.detail || `保存失败 (HTTP ${resp.status})` });
        return;
      }
      setOvFeedback({ tone: "good", text: "已保存本地覆盖，上方时间轴影响区间已同步更新。" });
      overridesRes.refresh();
    } catch (err) {
      setOvFeedback({ tone: "bad", text: err instanceof Error ? err.message : "保存请求失败" });
    } finally {
      setOvBusy(false);
    }
  };

  const handleResetOverride = async () => {
    if (!effectiveSelected) return;
    setOvBusy(true);
    setOvFeedback(null);
    try {
      const resp = await fetch(`/api/journal/event-overrides/${encodeURIComponent(effectiveSelected.eventId)}`, {
        method: "DELETE",
        headers: { Accept: "application/json" },
      });
      if (resp.ok) {
        setOvImpactMinutes("");
        setOvSeverity("");
        setOvNote("");
        setOvFeedback({ tone: "good", text: "已清除个人覆盖，恢复默认窗口与级别。" });
        overridesRes.refresh();
      }
    } finally {
      setOvBusy(false);
    }
  };

  const priceOverlay = data?.priceOverlay || {};
  const priceOverlayDaily = data?.priceOverlayDaily || {};

  const nowMs = data?.nowTs ? data.nowTs * 1000 : Date.now();
  const boundMinMs = data?.bounds?.minTs ? data.bounds.minTs * 1000 : nowMs - 150 * DAY_MS;
  const boundMaxMs = data?.bounds?.maxTs ? data.bounds.maxTs * 1000 : nowMs + 45 * DAY_MS;

  const [viewport, setViewport] = useState<[number, number] | null>(null);
  const [activePreset, setActivePreset] = useState<QuickPresetKey | "custom">("past7d");
  const [jumpDate, setJumpDate] = useState<string>("");

  // Initialize default viewport (past 5d + future 2d) once live nowMs arrives
  useEffect(() => {
    if (viewport === null && data?.nowTs) {
      const init = clampViewport(nowMs - 5 * DAY_MS, nowMs + 2 * DAY_MS, boundMinMs, boundMaxMs);
      setViewport(init);
    }
  }, [data?.nowTs, viewport, nowMs, boundMinMs, boundMaxMs]);

  // Honor ?symbol= query param from Homepage / Command Palette
  useEffect(() => {
    const qSym = searchParams.get("symbol")?.toUpperCase();
    if (!qSym) return;
    if (qSym === "SPY") setOverlayMode("BTC+SPY");
    else if (qSym === "QQQ") setOverlayMode("BTC+QQQ");
    else if (qSym === "NVDA") setOverlayMode("BTC+NVDA");
    else if (qSym === "ANT") setOverlayMode("BTC+ANT");
    else if (qSym === "SKHY") setOverlayMode("BTC+SKHY");
    else if (qSym === "MSTR") setOverlayMode("ETH+MSTR");
    else {
      setOverlayMode("SINGLE");
      setSingleSymbol(qSym);
    }
  }, [searchParams]);

  const [viewStartMs, viewEndMs] = viewport || [nowMs - 5 * DAY_MS, nowMs + 2 * DAY_MS];
  const spanMs = Math.max(MIN_SPAN_MS, viewEndMs - viewStartMs);
  const nowPct = ((nowMs - viewStartMs) / spanMs) * 100;

  const availableOverlaySyms = useMemo(() => {
    const set = new Set<string>([...Object.keys(priceOverlay), ...Object.keys(priceOverlayDaily)]);
    return Array.from(set).sort();
  }, [priceOverlay, priceOverlayDaily]);

  const symbols = useMemo(() => {
    const s = new Set<string>();
    events.forEach((e) => e.symbols.forEach((sym) => s.add(sym)));
    return ["ALL", ...Array.from(s).sort().slice(0, 64)];
  }, [events]);

  const filteredEvents = useMemo(() => {
    return events.filter((e) => {
      if (!enabledLanes[e.swimlane]) return false;
      if (symbolFilter !== "ALL" && !e.symbols.includes(symbolFilter)) return false;
      if (severityFilter === "high" && !["high", "critical"].includes(e.severity)) return false;
      return true;
    });
  }, [events, enabledLanes, symbolFilter, severityFilter]);

  const viewportEvents = useMemo(() => {
    return filteredEvents
      .filter((e) => {
        if (!e.occurredTs) return false;
        const tMs = e.occurredTs * 1000;
        const s = tMs - (e.impactWindow?.leadMinutes || 0) * 60000;
        const end = tMs + Math.max(45, e.impactWindow?.decayMinutes || 120) * 60000;
        return end >= viewStartMs && s <= viewEndMs;
      })
      .sort((a, b) => (b.occurredTs || 0) - (a.occurredTs || 0));
  }, [filteredEvents, viewStartMs, viewEndMs]);

  const applyPreset = useCallback(
    (key: QuickPresetKey) => {
      const p = QUICK_PRESETS.find((x) => x.key === key);
      if (!p) return;
      setViewport(clampViewport(nowMs - p.pastHours * HOUR_MS, nowMs + p.futureHours * HOUR_MS, boundMinMs, boundMaxMs));
      setActivePreset(key);
    },
    [nowMs, boundMinMs, boundMaxMs]
  );

  const panByFraction = useCallback(
    (fraction: number) => {
      setViewport((prev) => {
        const [s, e] = prev || [nowMs - 5 * DAY_MS, nowMs + 2 * DAY_MS];
        const delta = (e - s) * fraction;
        return clampViewport(s + delta, e + delta, boundMinMs, boundMaxMs);
      });
      setActivePreset("custom");
    },
    [nowMs, boundMinMs, boundMaxMs]
  );

  const zoomAtRatio = useCallback(
    (factor: number, ratio = 0.5) => {
      setViewport((prev) => {
        const [s, e] = prev || [nowMs - 5 * DAY_MS, nowMs + 2 * DAY_MS];
        const curSpan = e - s;
        const nextSpan = Math.max(MIN_SPAN_MS, Math.min(MAX_SPAN_MS, curSpan * factor));
        const anchor = s + curSpan * Math.max(0, Math.min(1, ratio));
        const nextStart = anchor - nextSpan * Math.max(0, Math.min(1, ratio));
        return clampViewport(nextStart, nextStart + nextSpan, boundMinMs, boundMaxMs);
      });
      setActivePreset("custom");
    },
    [nowMs, boundMinMs, boundMaxMs]
  );

  const recenterOnTs = useCallback(
    (targetMs: number, desiredSpanMs?: number) => {
      setViewport((prev) => {
        const curSpan = desiredSpanMs || (prev ? prev[1] - prev[0] : 7 * DAY_MS);
        return clampViewport(targetMs - curSpan * 0.5, targetMs + curSpan * 0.5, boundMinMs, boundMaxMs);
      });
      setActivePreset("custom");
    },
    [boundMinMs, boundMaxMs]
  );

  const jumpToNow = useCallback(() => {
    setViewport((prev) => {
      const curSpan = prev ? prev[1] - prev[0] : 7 * DAY_MS;
      return clampViewport(nowMs - curSpan * 0.72, nowMs + curSpan * 0.28, boundMinMs, boundMaxMs);
    });
    setActivePreset("custom");
  }, [nowMs, boundMinMs, boundMaxMs]);

  // Drag-to-pan state
  const dragRef = useRef<{
    startX: number;
    origStart: number;
    origEnd: number;
    width: number;
    moved: boolean;
  } | null>(null);
  const suppressClickRef = useRef(false);

  const startTrackDrag = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    dragRef.current = {
      startX: e.clientX,
      origStart: viewStartMs,
      origEnd: viewEndMs,
      width: rect.width,
      moved: false,
    };
    setIsDragging(true);
  };

  useEffect(() => {
    const onPointerMove = (e: PointerEvent) => {
      const d = dragRef.current;
      if (!d) return;
      const dx = e.clientX - d.startX;
      if (Math.abs(dx) >= 4) {
        d.moved = true;
        suppressClickRef.current = true;
      }
      if (!d.moved) return;
      const curSpan = d.origEnd - d.origStart;
      const deltaMs = -(dx / d.width) * curSpan;
      setViewport(clampViewport(d.origStart + deltaMs, d.origEnd + deltaMs, boundMinMs, boundMaxMs));
      setActivePreset("custom");
    };
    const onPointerUp = () => {
      if (!dragRef.current) return;
      dragRef.current = null;
      setIsDragging(false);
      setTimeout(() => {
        suppressClickRef.current = false;
      }, 40);
    };
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", onPointerUp);
    return () => {
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", onPointerUp);
    };
  }, [boundMinMs, boundMaxMs]);

  // Native non-passive wheel listener on the timeline body for TradingView-style zoom & horizontal pan
  const wheelZoneRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const el = wheelZoneRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      // Only intercept when pointer is inside the right-side track column (past the 152px lane head)
      const rect = el.getBoundingClientRect();
      const headWidth = window.innerWidth <= 860 ? 102 : 152;
      const trackLeft = rect.left + headWidth;
      const trackWidth = Math.max(1, rect.width - headWidth);
      if (e.clientX < trackLeft) return;

      e.preventDefault();
      const ratio = Math.max(0, Math.min(1, (e.clientX - trackLeft) / trackWidth));
      if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
        const rawDelta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
        panByFraction((rawDelta / trackWidth) * 0.9);
      } else {
        const factor = e.deltaY > 0 ? 1.18 : 0.84;
        zoomAtRatio(factor, ratio);
      }
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [panByFraction, zoomAtRatio]);

  // Overview Minimap brush drag/resize
  const minimapTrackRef = useRef<HTMLDivElement | null>(null);
  const brushDragRef = useRef<{
    mode: "move" | "left" | "right";
    startX: number;
    origStart: number;
    origEnd: number;
    width: number;
  } | null>(null);

  useEffect(() => {
    const onMove = (e: PointerEvent) => {
      const b = brushDragRef.current;
      if (!b) return;
      const totalB = Math.max(1, boundMaxMs - boundMinMs);
      const dMs = ((e.clientX - b.startX) / b.width) * totalB;
      if (b.mode === "move") {
        setViewport(clampViewport(b.origStart + dMs, b.origEnd + dMs, boundMinMs, boundMaxMs));
      } else if (b.mode === "left") {
        const nextStart = Math.min(b.origEnd - MIN_SPAN_MS, Math.max(boundMinMs, b.origStart + dMs));
        setViewport(clampViewport(nextStart, b.origEnd, boundMinMs, boundMaxMs));
      } else {
        const nextEnd = Math.max(b.origStart + MIN_SPAN_MS, Math.min(boundMaxMs, b.origEnd + dMs));
        setViewport(clampViewport(b.origStart, nextEnd, boundMinMs, boundMaxMs));
      }
      setActivePreset("custom");
    };
    const onUp = () => {
      brushDragRef.current = null;
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
  }, [boundMinMs, boundMaxMs]);

  const startBrushDrag = (mode: "move" | "left" | "right", e: React.PointerEvent) => {
    e.stopPropagation();
    const rect = minimapTrackRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0) return;
    brushDragRef.current = {
      mode,
      startX: e.clientX,
      origStart: viewStartMs,
      origEnd: viewEndMs,
      width: rect.width,
    };
  };

  const handleMinimapClick = (e: React.MouseEvent<HTMLDivElement>) => {
    if (brushDragRef.current) return;
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    const targetMs = boundMinMs + (boundMaxMs - boundMinMs) * ratio;
    recenterOnTs(targetMs);
  };

  // Adaptive multi-scale ticks
  const ticks = useMemo(() => {
    const count = 8;
    return Array.from({ length: count }, (_, idx) => {
      const pct = (idx / count) * 100;
      const ms = viewStartMs + (spanMs * idx) / count;
      const d = new Date(ms);
      let label: string;
      if (spanMs <= 36 * HOUR_MS) {
        label = `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:00`;
      } else if (spanMs <= 14 * DAY_MS) {
        label = `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}h`;
      } else {
        label = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
      }
      return { pct, label };
    });
  }, [viewStartMs, spanMs]);

  // Synchronized Dual-Resolution (1H / 1D) Price Overlay SVG Geometry
  const overlayCalc = useMemo(() => {
    const startSec = viewStartMs / 1000;
    const endSec = viewEndMs / 1000;
    const isSingle = overlayMode === "SINGLE";
    const symA = isSingle ? singleSymbol : OVERLAY_PAIRS[overlayMode][0];
    const symB = isSingle ? null : OVERLAY_PAIRS[overlayMode][1];

    const resA = mergePriceSeries(priceOverlay[symA] || [], priceOverlayDaily[symA] || [], startSec, endSec, spanMs);
    const resB = symB
      ? mergePriceSeries(priceOverlay[symB] || [], priceOverlayDaily[symB] || [], startSec, endSec, spanMs)
      : { pts: [] as Array<[number, number]>, resolution: "1H" as const };

    const rawA = resA.pts;
    const rawB = resB.pts;
    const baseA = rawA.find(([ts]) => ts >= startSec)?.[1] ?? rawA[0]?.[1] ?? null;
    const baseB = rawB.find(([ts]) => ts >= startSec)?.[1] ?? rawB[0]?.[1] ?? null;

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
      return {
        symA,
        symB,
        isSingle,
        resolution: resA.resolution,
        rawA,
        rawB,
        baseA,
        baseB,
        pathA: "",
        pathB: "",
        minV: 0,
        maxV: 0,
        zeroY: 85 as number | null,
      };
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
    const H = 170;
    const toX = (ts: number) => ((ts * 1000 - viewStartMs) / spanMs) * W;
    const toY = (val: number) => H - 14 - ((val - minV) / (maxV - minV)) * (H - 28);

    const pathA = mappedA.map((p, i) => `${i === 0 ? "M" : "L"}${toX(p.ts).toFixed(1)},${toY(p.val).toFixed(1)}`).join(" ");
    const pathB = mappedB.map((p, i) => `${i === 0 ? "M" : "L"}${toX(p.ts).toFixed(1)},${toY(p.val).toFixed(1)}`).join(" ");
    const zeroY = !isSingle && minV < 0 && maxV > 0 ? toY(0) : null;

    return { symA, symB, isSingle, resolution: resA.resolution, rawA, rawB, baseA, baseB, pathA, pathB, minV, maxV, zeroY };
  }, [priceOverlay, priceOverlayDaily, overlayMode, singleSymbol, viewStartMs, viewEndMs, spanMs]);

  const hoverInfo = useMemo(() => {
    if (hoverPct === null) return null;
    const targetMs = viewStartMs + (spanMs * hoverPct) / 100;
    const targetSec = targetMs / 1000;
    const maxDiff = overlayCalc.resolution === "1H" ? 3 * 86400 : 5 * 86400;
    const ptA = nearestPoint(overlayCalc.rawA, targetSec, maxDiff);
    const ptB = nearestPoint(overlayCalc.rawB, targetSec, maxDiff);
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
  }, [hoverPct, viewStartMs, spanMs, nowMs, overlayCalc]);

  const selectedBand = useMemo(() => {
    if (!effectiveSelected?.occurredTs) return null;
    const tMs = effectiveSelected.occurredTs * 1000;
    const s = Math.max(viewStartMs, tMs - (effectiveSelected.impactWindow?.leadMinutes || 0) * 60000);
    const e = Math.min(viewEndMs, tMs + Math.max(45, effectiveSelected.impactWindow?.decayMinutes || 120) * 60000);
    if (e < viewStartMs || s > viewEndMs) return null;
    return {
      leftPct: ((s - viewStartMs) / spanMs) * 100,
      widthPct: Math.max(1.2, ((e - s) / spanMs) * 100),
    };
  }, [effectiveSelected, viewStartMs, viewEndMs, spanMs]);

  const handleTrackMouseMove = (event: React.MouseEvent<HTMLDivElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const pct = Math.max(0, Math.min(100, ((event.clientX - rect.left) / rect.width) * 100));
    setHoverPct(pct);
  };

  const toggleLane = (key: string) => {
    setEnabledLanes((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  // Minimap geometry
  const totalBoundMs = Math.max(1, boundMaxMs - boundMinMs);
  const brushLeftPct = Math.max(0, Math.min(100, ((viewStartMs - boundMinMs) / totalBoundMs) * 100));
  const brushWidthPct = Math.max(1.5, Math.min(100 - brushLeftPct, (spanMs / totalBoundMs) * 100));
  const minimapNowPct = Math.max(0, Math.min(100, ((nowMs - boundMinMs) / totalBoundMs) * 100));

  const upcoming = data?.upcomingHighlights || [];
  const pastCount = useMemo(() => events.filter((e) => !e.isScheduled).length, [events]);
  const futureCount = events.length - pastCount;

  return (
    <div>
      <PageIntro
        kicker="WORKSPACE / INTEL TIMETABLE"
        title="Intel Timetable · 可缩放滚动历史与未来全源时域"
        description="在价格轨或泳道内直接滚轮即可按光标锚点缩放（6H–150D），按住左键拖拽或使用底部全景缩略条自由回溯过去 6 个月行情/事件与未来 45 天宏观财报日程。"
        actions={
          <RefreshButton
            onRefresh={() => { res.refresh(); overridesRes.refresh(); }}
            loading={res.loading || overridesRes.loading}
            label="刷新快照"
          />
        }
      />

      <section className="metrics-strip">
        <MetricItem
          label="全源历史 + 未来事件"
          value={events.length}
          note={`历史 ${pastCount} · 未来 ${futureCount} · 实证校准 ${data?.calibratedEventsCount ?? 0} 条`}
        />
        <MetricItem
          label="当前视窗内可见"
          value={viewportEvents.length}
          note={`跨度 ${formatSpanLabel(spanMs)} · 自动 ${overlayCalc.resolution} 价格轨`}
          tone="positive"
        />
        <MetricItem
          label="近期一级催化"
          value={upcoming[0] ? (upcoming[0].hoursAway >= 0 ? `T-${upcoming[0].hoursAway.toFixed(0)}h` : "NOW") : "—"}
          note={upcoming[0]?.title || "暂无近期日程"}
          tone="warning-text"
        />
        <MetricItem
          label="同轴价格叠加库"
          value={`${availableOverlaySyms.length} ASSETS`}
          note="60D 1H 高频 + 180D 1D 跨月全历史"
        />
      </section>

      {/* Quick Presets & Overlay Controls */}
      <div className="filter-bar section-gap">
        <span className="eyebrow">快捷视窗</span>
        {QUICK_PRESETS.map((p) => (
          <button
            key={p.key}
            className={`button ${activePreset === p.key ? "amber-active" : ""}`}
            onClick={() => applyPreset(p.key)}
          >
            {p.label}
          </button>
        ))}

        <span className="eyebrow" style={{ marginLeft: 8 }}>价格叠加</span>
        {(["BTC+SPY", "BTC+QQQ", "BTC+NVDA", "BTC+ANT", "BTC+SKHY", "ETH+MSTR", "SINGLE"] as OverlayPreset[]).map((mode) => (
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

      {/* Swimlane & Symbol Filters */}
      <div className="filter-bar">
        <span className="eyebrow">泳道开关</span>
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
          className={`button ${severityFilter === "high" ? "amber-active" : ""}`}
          onClick={() => setSeverityFilter((v) => (v === "all" ? "high" : "all"))}
        >
          {severityFilter === "high" ? "仅高影响 / 一级 ✓" : "全部影响级别"}
        </button>
      </div>

      {/* Main Interactive Zoomable & Scrollable Timeline Container */}
      <div className="tt-container" onMouseLeave={() => setHoverPct(null)}>
        {/* Pan / Zoom / Date Jump Toolbar */}
        <div className="tt-toolbar">
          <div className="tt-toolbar__group">
            <button className="button" style={{ minHeight: 30, padding: "0 10px" }} onClick={() => panByFraction(-0.45)} title="向过去平移">
              <ChevronLeft size={13} /> 往过去
            </button>
            <button className="button primary" style={{ minHeight: 30, padding: "0 11px" }} onClick={jumpToNow} title="回到当前时间 NOW">
              <LocateFixed size={13} /> 回到 NOW
            </button>
            <button className="button" style={{ minHeight: 30, padding: "0 10px" }} onClick={() => panByFraction(0.45)} title="向未来平移">
              往未来 <ChevronRight size={13} />
            </button>
            <button className="button" style={{ minHeight: 30, padding: "0 9px" }} onClick={() => zoomAtRatio(0.65, 0.5)} title="放大时间轴">
              <ZoomIn size={13} /> 放大
            </button>
            <button className="button" style={{ minHeight: 30, padding: "0 9px" }} onClick={() => zoomAtRatio(1.5, 0.5)} title="缩小时间轴">
              <ZoomOut size={13} /> 缩小
            </button>
          </div>

          <div className="tt-toolbar__group">
            <Calendar size={13} className="muted-text" />
            <input
              type="date"
              className="input-field"
              style={{ height: 30, minWidth: 138, padding: "0 8px", fontSize: 12 }}
              value={jumpDate}
              min={new Date(boundMinMs).toISOString().slice(0, 10)}
              max={new Date(boundMaxMs).toISOString().slice(0, 10)}
              onChange={(e) => {
                setJumpDate(e.target.value);
                if (e.target.value) {
                  const target = Date.parse(`${e.target.value}T12:00:00Z`);
                  if (!Number.isNaN(target)) recenterOnTs(target);
                }
              }}
              aria-label="跳转到指定历史或未来日期"
            />
            <span className="mono muted-text" style={{ fontSize: 11 }}>
              {formatLocalTime(new Date(viewStartMs).toISOString()).slice(0, 16)} → {formatLocalTime(new Date(viewEndMs).toISOString()).slice(0, 16)} ({formatSpanLabel(spanMs)})
            </span>
          </div>
        </div>

        {/* Live Crosshair HUD */}
        <div className="tt-hud">
          <div>
            <span style={{ color: "var(--accent)", fontWeight: 500 }}>● {overlayCalc.symA}</span>
            {overlayCalc.symB ? <span style={{ color: "var(--blue)", fontWeight: 500, marginLeft: 14 }}>● {overlayCalc.symB}</span> : null}
            <span className="tag" style={{ marginLeft: 12 }}>
              {overlayCalc.resolution} · {overlayCalc.isSingle ? `绝对价 ${symbolCurrency(overlayCalc.symA)}` : "窗口起点归一化 %"}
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
                        {overlayCalc.symA}: {formatPrice(hoverInfo.ptA[1], symbolCurrency(overlayCalc.symA))} ({formatPct(hoverInfo.pctA)})
                      </span>
                    ) : null}
                    {overlayCalc.symB && hoverInfo.ptB ? (
                      <span style={{ color: "var(--blue)", marginLeft: 12 }}>
                        {overlayCalc.symB}: {formatPrice(hoverInfo.ptB[1], symbolCurrency(overlayCalc.symB))} ({formatPct(hoverInfo.pctB)})
                      </span>
                    ) : null}
                  </>
                )}
              </span>
            ) : (
              <span className="muted-text">滚轮 = 光标锚点缩放 · 左键拖拽 / Shift+滚轮 = 平移过去与未来 · 点击事件高亮影响窗</span>
            )}
          </div>
        </div>

        {/* Wheel & Drag Interactive Zone (Time Axis + Price Track + 5 Swimlanes) */}
        <div ref={wheelZoneRef}>
          {/* Time Axis */}
          <div className="tt-axis">
            <div className="tt-axis__label">
              <span>时间轴</span>
              <span className="mono warning-text" style={{ fontSize: 10 }}>NOW</span>
            </div>
            <div
              className={`tt-axis__ticks ${isDragging ? "dragging" : ""}`}
              onPointerDown={startTrackDrag}
              onMouseMove={handleTrackMouseMove}
            >
              {ticks.map((t) => (
                <div className="tt-tick" key={t.pct} style={{ left: `${t.pct}%` }}>{t.label}</div>
              ))}
              {nowPct >= 0 && nowPct <= 100 ? (
                <>
                  <div className="tt-now-line" style={{ left: `${nowPct}%` }} title="NOW" />
                  <div className="tt-now-pill" style={{ left: `${nowPct}%` }}>NOW</div>
                </>
              ) : null}
              {hoverPct !== null ? <div className="tt-crosshair" style={{ left: `${hoverPct}%` }} /> : null}
            </div>
          </div>

          {/* Synchronized Price Overlay Track */}
          <div className="tt-price-row">
            <div className="tt-lane__head">
              <strong>{overlayCalc.symB ? `${overlayCalc.symA} vs ${overlayCalc.symB}` : overlayCalc.symA}</strong>
              <small>{overlayCalc.resolution} · {overlayCalc.isSingle ? "绝对价" : "归一化 %"}</small>
              <small className="mono">
                {overlayCalc.pathA
                  ? `${overlayCalc.isSingle ? formatPrice(overlayCalc.maxV, symbolCurrency(overlayCalc.symA)) : formatPct(overlayCalc.maxV, 1)} / ${overlayCalc.isSingle ? formatPrice(overlayCalc.minV, symbolCurrency(overlayCalc.symA)) : formatPct(overlayCalc.minV, 1)}`
                  : "该视窗无行情点"}
              </small>
            </div>
            <div
              className={`tt-price-track ${isDragging ? "dragging" : ""}`}
              onPointerDown={startTrackDrag}
              onMouseMove={handleTrackMouseMove}
            >
              {nowPct < 100 ? (
                <div
                  className="tt-future-shade"
                  style={{ left: `${Math.max(0, nowPct)}%`, width: `${Math.min(100, 100 - Math.max(0, nowPct))}%` }}
                />
              ) : null}
              {selectedBand ? (
                <div className="tt-selected-band" style={{ left: `${selectedBand.leftPct}%`, width: `${selectedBand.widthPct}%` }} />
              ) : null}
              <svg viewBox="0 0 1000 170" preserveAspectRatio="none" style={{ width: "100%", height: "100%", display: "block", position: "relative", zIndex: 3, pointerEvents: "none" }}>
                {overlayCalc.zeroY !== null ? (
                  <line x1={0} y1={overlayCalc.zeroY} x2={1000} y2={overlayCalc.zeroY} stroke="rgba(140,155,165,0.35)" strokeDasharray="4 4" strokeWidth={1} />
                ) : null}
                {overlayCalc.pathB ? (
                  <path d={overlayCalc.pathB} fill="none" stroke="var(--blue)" strokeWidth={1.9} vectorEffect="non-scaling-stroke" />
                ) : null}
                {overlayCalc.pathA ? (
                  <path d={overlayCalc.pathA} fill="none" stroke="var(--accent)" strokeWidth={2.2} vectorEffect="non-scaling-stroke" />
                ) : null}
              </svg>
              {nowPct >= 0 && nowPct <= 100 ? <div className="tt-now-line" style={{ left: `${nowPct}%` }} /> : null}
              {hoverPct !== null ? <div className="tt-crosshair" style={{ left: `${hoverPct}%` }} /> : null}
            </div>
          </div>

          {/* 5 Swimlanes */}
          {LANES.filter((l) => enabledLanes[l.key]).map((lane) => {
            const laneEvents = filteredEvents.filter((e) => e.swimlane === lane.key);
            const packed = packLane(laneEvents, viewStartMs, viewEndMs);
            const trackHeight = Math.max(66, packed.rows * 29 + 16);
            return (
              <div className="tt-lane" key={lane.key}>
                <div className="tt-lane__head">
                  <strong>{lane.label}</strong>
                  <small>{lane.sub}</small>
                  <small className="cool-text">{packed.totalVisible} 条可见</small>
                </div>
                <div
                  className={`tt-lane__track ${isDragging ? "dragging" : ""}`}
                  style={{ height: trackHeight }}
                  onPointerDown={startTrackDrag}
                  onMouseMove={handleTrackMouseMove}
                >
                  {nowPct < 100 ? (
                    <div
                      className="tt-future-shade"
                      style={{ left: `${Math.max(0, nowPct)}%`, width: `${Math.min(100, 100 - Math.max(0, nowPct))}%` }}
                    />
                  ) : null}
                  {selectedBand ? (
                    <div className="tt-selected-band" style={{ left: `${selectedBand.leftPct}%`, width: `${selectedBand.widthPct}%` }} />
                  ) : null}
                  {nowPct >= 0 && nowPct <= 100 ? <div className="tt-now-line" style={{ left: `${nowPct}%` }} /> : null}
                  {hoverPct !== null ? <div className="tt-crosshair" style={{ left: `${hoverPct}%` }} /> : null}
                  {packed.items.length === 0 ? (
                    <div style={{ padding: "18px 16px", fontSize: 11.5 }} className="muted-text mono">
                      当前视窗暂无 {lane.label} 事件 — 可向左拖拽查看历史或滚轮缩小跨度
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
                        title={`${event.title} · ${formatLocalTime(event.occurredAt)} · 预热 ${event.impactWindow.leadMinutes}m / 影响 ${Math.round(event.impactWindow.decayMinutes / 60)}h (${event.impactWindow.source === "user_override" ? "个人自定义覆盖" : event.impactWindow.source === "event_study_calibrated" ? "Event Study 实证校准" : "分类先验"})${overridesById[event.eventId]?.personalNote ? ` · 备注: ${overridesById[event.eventId].personalNote}` : ""}${event.eventStudyRef?.ret24hAvgPct !== null && event.eventStudyRef?.ret24hAvgPct !== undefined ? ` · 同类24h均值 ${formatPct(event.eventStudyRef.ret24hAvgPct, 2)}` : ""}`}
                        onClick={(ev) => {
                          ev.stopPropagation();
                          if (suppressClickRef.current) return;
                          setSelected(event);
                        }}
                      >
                        <span
                          className="tt-event__anchor"
                          style={anchorOffsetPct > 5 ? { marginLeft: `${Math.min(45, anchorOffsetPct)}%` } : undefined}
                        />
                        {overridesById[event.eventId] ? (
                          <span
                            style={{
                              display: "inline-block",
                              width: 6,
                              height: 6,
                              borderRadius: "50%",
                              background: "var(--amber)",
                              marginRight: 4,
                              flexShrink: 0,
                            }}
                            title="已应用个人自定义影响窗 / 标注"
                          />
                        ) : event.impactWindow.source === "event_study_calibrated" ? (
                          <span
                            style={{
                              display: "inline-block",
                              width: 5,
                              height: 5,
                              borderRadius: "50%",
                              background: "var(--accent)",
                              marginRight: 4,
                              flexShrink: 0,
                            }}
                            title="Event Study 实证校准窗口"
                          />
                        ) : null}
                        {(() => {
                          const cat = studyCategoryMeta(event.studyCategory);
                          const isHk = event.market === "hk_equity";
                          const pillText = cat?.pill || (isHk ? "HKEX" : null);
                          return pillText ? (
                            <span
                              className="mono"
                              style={{
                                fontSize: 9.5,
                                fontWeight: 600,
                                padding: "0 4px",
                                marginRight: 4,
                                borderRadius: 3,
                                background: isHk || event.studyCategory === "SEC_8K"
                                  ? "color-mix(in srgb, var(--amber) 24%, transparent)"
                                  : "color-mix(in srgb, var(--blue) 22%, transparent)",
                                color: isHk || event.studyCategory === "SEC_8K" ? "var(--amber)" : "var(--blue)",
                                flexShrink: 0,
                              }}
                            >
                              {pillText}
                            </span>
                          ) : null;
                        })()}
                        <span className="tt-event__text">{event.title}</span>
                      </div>
                    ))
                  )}
                </div>
              </div>
            );
          })}
        </div>

        {/* Bottom Overview Minimap Scrubber (Full Historical + Future Range) */}
        <div className="tt-minimap">
          <div className="tt-minimap__head">
            <strong>全景缩略导航</strong>
            <small>拖拽刷选框定位任意历史/未来</small>
          </div>
          <div ref={minimapTrackRef} className="tt-minimap__track" onClick={handleMinimapClick}>
            {/* Future region tint on minimap */}
            <div
              className="tt-future-shade"
              style={{ left: `${minimapNowPct}%`, width: `${100 - minimapNowPct}%` }}
            />
            {/* Event density ticks */}
            {filteredEvents.map((ev) => {
              if (!ev.occurredTs) return null;
              const pct = ((ev.occurredTs * 1000 - boundMinMs) / totalBoundMs) * 100;
              if (pct < 0 || pct > 100) return null;
              const color =
                ev.direction === "bullish"
                  ? "var(--accent)"
                  : ev.direction === "bearish"
                  ? "var(--red)"
                  : ev.direction === "volatility"
                  ? "var(--amber)"
                  : "var(--blue)";
              const h = ev.severity === "critical" ? 26 : ev.severity === "high" ? 20 : 12;
              return (
                <span
                  key={ev.eventId}
                  className="tt-minimap__tick"
                  style={{ left: `${pct}%`, height: h, background: color }}
                />
              );
            })}
            {/* NOW marker */}
            <div className="tt-now-line" style={{ left: `${minimapNowPct}%` }} />
            {/* Interactive Viewport Brush */}
            <div
              className="tt-minimap__brush"
              style={{ left: `${brushLeftPct}%`, width: `${brushWidthPct}%` }}
              onPointerDown={(e) => startBrushDrag("move", e)}
              onClick={(e) => e.stopPropagation()}
            >
              <div className="tt-minimap__handle left" onPointerDown={(e) => startBrushDrag("left", e)} />
              <div className="tt-minimap__handle right" onPointerDown={(e) => startBrushDrag("right", e)} />
            </div>
            <div className="tt-minimap__labels">
              <span>{new Date(boundMinMs).toISOString().slice(0, 10)}</span>
              <span>NOW ({new Date(nowMs).toISOString().slice(0, 10)})</span>
              <span>{new Date(boundMaxMs).toISOString().slice(0, 10)}</span>
            </div>
          </div>
        </div>
      </div>

      {/* Selected Event Inspector */}
      {effectiveSelected ? (
        <Panel
          className="section-gap"
          kicker="EVENT INSPECTOR · 已在上方价格图高亮影响时域"
          title={effectiveSelected.title}
          edge="info"
          right={
            <>
              <StatusChip text={effectiveSelected.isScheduled ? "未来日程" : "历史已发生"} tone={effectiveSelected.isScheduled ? "warn" : "good"} />
              <StatusChip
                text={
                  overridesById[effectiveSelected.eventId]
                    ? "个人覆盖已生效"
                    : effectiveSelected.impactWindow.source === "event_study_calibrated"
                    ? "Event Study 实证校准"
                    : "分类先验窗口"
                }
                tone={
                  overridesById[effectiveSelected.eventId]
                    ? "info"
                    : effectiveSelected.impactWindow.source === "event_study_calibrated"
                    ? "good"
                    : "warn"
                }
              />
              <StatusChip text={`${effectiveSelected.swimlane} · ${effectiveSelected.sourceName}`} tone="info" />
              {(() => {
                const mk = marketMeta(effectiveSelected.market);
                const cat = studyCategoryMeta(effectiveSelected.studyCategory);
                const isEqMarket = effectiveSelected.market === "us_equity" || effectiveSelected.market === "hk_equity";
                const journalMarket = isEqMarket ? "us_equity" : "crypto";
                const journalSym = effectiveSelected.symbols[0] || (effectiveSelected.market === "hk_equity" ? "0700.HK" : isEqMarket ? "NVDA" : "BTC");
                const tagList: string[] = [];
                if (effectiveSelected.market === "hk_equity") tagList.push("HKEX");
                if (effectiveSelected.studyCategory) tagList.push(effectiveSelected.studyCategory);
                const tagsParam = tagList.length ? `&tags=${encodeURIComponent(tagList.join(","))}` : "";
                return (
                  <>
                    <StatusChip text={mk.label} tone={mk.tone} />
                    {cat ? <StatusChip text={cat.badge} tone={cat.tone} /> : null}
                    <Link
                      className="button primary"
                      to={`/portfolio?tab=journal&symbol=${encodeURIComponent(journalSym)}&market=${encodeURIComponent(journalMarket)}&eventId=${encodeURIComponent(effectiveSelected.eventId)}&eventTitle=${encodeURIComponent(effectiveSelected.title.slice(0, 80))}${tagsParam}`}
                    >
                      <BookOpen size={12} /> 关联事件记入虚拟账本
                    </Link>
                  </>
                );
              })()}
              <button
                className="button"
                onClick={() => {
                  if (effectiveSelected.occurredTs) recenterOnTs(effectiveSelected.occurredTs * 1000, Math.min(spanMs, 10 * DAY_MS));
                }}
              >
                居中定位
              </button>
              <button className="button" onClick={() => setSelected(null)}>关闭高亮</button>
            </>
          }
        >
          <div className="grid-equal">
            <div className="kv-list">
              <div className="kv-row"><span>发生 / 预定时间</span><strong className="mono">{formatLocalTime(effectiveSelected.occurredAt)} ({effectiveSelected.isScheduled ? "即将到来" : formatRelative(effectiveSelected.occurredAt)})</strong></div>
              <div className="kv-row"><span>关联标的</span><strong className="mono">{effectiveSelected.symbols.join(", ")}</strong></div>
              <div className="kv-row">
                <span>市场 / 计价 / 分类</span>
                <strong className="mono">
                  {marketMeta(effectiveSelected.market).label}
                  {effectiveSelected.studyCategory ? ` · ${effectiveSelected.studyCategory}` : ""}
                </strong>
              </div>
              <div className="kv-row"><span>方向 / 影响级别</span><strong className="mono">{effectiveSelected.direction.toUpperCase()} / {effectiveSelected.severity.toUpperCase()}</strong></div>
              <div className="kv-row">
                <span>影响时域阴影</span>
                <strong className="mono">
                  提前预热 {effectiveSelected.impactWindow.leadMinutes}m + 持续消化 {effectiveSelected.impactWindow.decayMinutes}m ({effectiveSelected.impactWindow.source})
                </strong>
              </div>
              {effectiveSelected.summary ? (
                <div className="kv-row"><span>事件摘要</span><span style={{ color: "var(--text-soft)", textAlign: "right" }}>{effectiveSelected.summary}</span></div>
              ) : null}
              {(() => {
                const href = safeHttpUrl(effectiveSelected.url);
                return href ? (
                  <div style={{ marginTop: 6 }}>
                    <a className="button" href={href} target="_blank" rel="noopener noreferrer">查看原文 ↗</a>
                  </div>
                ) : null;
              })()}
            </div>
            <div>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <span className="eyebrow">Event Study 同类历史冲击统计</span>
                {effectiveSelected.eventStudyRef ? (
                  <StatusChip
                    text={`${effectiveSelected.eventStudyRef.categoryLabel} · n=${effectiveSelected.eventStudyRef.sampleCount}`}
                    tone={effectiveSelected.eventStudyRef.isCalibrated ? "good" : "warn"}
                  />
                ) : null}
              </div>
              {effectiveSelected.eventStudyRef ? (
                <div className="kv-list" style={{ marginTop: 8 }}>
                  <div className="kv-row">
                    <span>多窗口均值收益 (1h / 4h / 24h / 7d)</span>
                    <strong className="mono">
                      {[
                        effectiveSelected.eventStudyRef.ret1hAvgPct,
                        effectiveSelected.eventStudyRef.ret4hAvgPct,
                        effectiveSelected.eventStudyRef.ret24hAvgPct,
                        effectiveSelected.eventStudyRef.ret7dAvgPct,
                      ]
                        .map((v) => (v !== null && v !== undefined ? formatPct(v, 2) : "—"))
                        .join(" / ")}
                    </strong>
                  </div>
                  <div className="kv-row">
                    <span>24h 方向胜率 / 波动放大倍数</span>
                    <strong className="mono">
                      {effectiveSelected.eventStudyRef.winRate24hPct !== null ? `${effectiveSelected.eventStudyRef.winRate24hPct.toFixed(1)}%` : "—"}
                      {" · "}
                      {effectiveSelected.eventStudyRef.volAmpRatio !== null ? `${effectiveSelected.eventStudyRef.volAmpRatio.toFixed(2)}x` : "—"}
                    </strong>
                  </div>
                  <div className="kv-row">
                    <span>24h 平均 MFE / MAE</span>
                    <strong className="mono">
                      <span className="positive">
                        {effectiveSelected.eventStudyRef.mfe24hAvgPct !== null ? `+${effectiveSelected.eventStudyRef.mfe24hAvgPct.toFixed(2)}%` : "—"}
                      </span>
                      {" / "}
                      <span className="negative">
                        {effectiveSelected.eventStudyRef.mae24hAvgPct !== null ? `${effectiveSelected.eventStudyRef.mae24hAvgPct.toFixed(2)}%` : "—"}
                      </span>
                    </strong>
                  </div>
                  <div className="kv-row">
                    <span>冲击峰值中位时刻 (medianPeakHours)</span>
                    <strong className="mono">
                      {effectiveSelected.eventStudyRef.medianPeakHours !== null ? `T+${effectiveSelected.eventStudyRef.medianPeakHours.toFixed(1)}h` : "—"}
                    </strong>
                  </div>
                  {(effectiveSelected.eventStudyRef.realized24hPct !== null || effectiveSelected.eventStudyRef.realized7dPct !== null) ? (
                    <div className="kv-row">
                      <span>本事件实际已实现收益 (24h / 7d)</span>
                      <strong className="mono">
                        <span className={(effectiveSelected.eventStudyRef.realized24hPct ?? 0) >= 0 ? "positive" : "negative"}>
                          {effectiveSelected.eventStudyRef.realized24hPct !== null ? formatPct(effectiveSelected.eventStudyRef.realized24hPct, 2) : "—"}
                        </span>
                        {" / "}
                        <span className={(effectiveSelected.eventStudyRef.realized7dPct ?? 0) >= 0 ? "positive" : "negative"}>
                          {effectiveSelected.eventStudyRef.realized7dPct !== null ? formatPct(effectiveSelected.eventStudyRef.realized7dPct, 2) : "—"}
                        </span>
                      </strong>
                    </div>
                  ) : null}
                </div>
              ) : (
                <p className="muted-text" style={{ marginTop: 10, fontSize: 12 }}>
                  该事件类别尚无足够成熟样本，当前沿用分类先验影响窗口。
                </p>
              )}
            </div>
          </div>

          {/* Phase 4 Personal Event Override & Review Note Editor */}
          <form
            onSubmit={handleSaveOverride}
            style={{
              marginTop: 14,
              paddingTop: 12,
              borderTop: "1px solid var(--line)",
              display: "flex",
              flexDirection: "column",
              gap: 10,
            }}
          >
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
              <span className="eyebrow" style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                <SlidersHorizontal size={12} className="warning-text" />
                个人影响窗覆盖与复盘标注（存入本地 journal.db）
              </span>
              {overridesById[effectiveSelected.eventId]?.updatedAt ? (
                <span className="mono muted-text" style={{ fontSize: 11 }}>
                  上次修改 {formatLocalTime(overridesById[effectiveSelected.eventId].updatedAt)}
                </span>
              ) : null}
            </div>
            <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "flex-end" }}>
              <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span className="eyebrow">自定义持续消化时长 (分钟)</span>
                <div style={{ display: "flex", gap: 5, alignItems: "center", flexWrap: "wrap" }}>
                  <input
                    type="number"
                    min={15}
                    max={43200}
                    className="input-field mono"
                    style={{ width: 110, minWidth: 96 }}
                    value={ovImpactMinutes}
                    onChange={(e) => setOvImpactMinutes(e.target.value)}
                    placeholder={`默认 ${effectiveSelected.impactWindow.decayMinutes}`}
                  />
                  {[
                    { m: 120, lbl: "2h" },
                    { m: 360, lbl: "6h" },
                    { m: 720, lbl: "12h" },
                    { m: 1440, lbl: "24h" },
                    { m: 4320, lbl: "3d" },
                  ].map((p) => (
                    <button
                      key={p.m}
                      type="button"
                      className={`button ${ovImpactMinutes === String(p.m) ? "active" : ""}`}
                      style={{ minHeight: 28, padding: "0 8px", fontSize: 11 }}
                      onClick={() => setOvImpactMinutes(String(p.m))}
                    >
                      {p.lbl}
                    </button>
                  ))}
                </div>
              </label>

              <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span className="eyebrow">自定义影响级别</span>
                <select
                  className="select-field"
                  value={ovSeverity}
                  onChange={(e) => setOvSeverity(e.target.value)}
                >
                  <option value="">沿用默认 ({effectiveSelected.severity})</option>
                  <option value="low">LOW · 低影响</option>
                  <option value="medium">MEDIUM · 中等</option>
                  <option value="high">HIGH · 高影响</option>
                  <option value="critical">CRITICAL · 一级催化</option>
                </select>
              </label>

              <label style={{ display: "flex", flexDirection: "column", gap: 4, flex: 1, minWidth: 220 }}>
                <span className="eyebrow">个人复盘备注</span>
                <input
                  className="input-field"
                  value={ovNote}
                  onChange={(e) => setOvNote(e.target.value)}
                  placeholder="例如：本次 CPI 前 2h 减仓避险，重点观察公布后 4h 反抽"
                />
              </label>

              <div style={{ display: "flex", gap: 6 }}>
                <button type="submit" className="button primary" disabled={ovBusy}>
                  <Save size={12} /> {ovBusy ? "保存中…" : "保存覆盖"}
                </button>
                {overridesById[effectiveSelected.eventId] ? (
                  <button type="button" className="button" disabled={ovBusy} onClick={() => void handleResetOverride()}>
                    <RotateCcw size={12} /> 恢复默认
                  </button>
                ) : null}
              </div>
            </div>
            {ovFeedback ? (
              <div className={ovFeedback.tone === "good" ? "positive" : "negative"} style={{ fontSize: 12 }}>
                {ovFeedback.text}
              </div>
            ) : null}
          </form>
        </Panel>
      ) : null}

      {/* Bottom 2-Tab Event Table: Current Viewport Events (Past + Future) & Upcoming Catalysts */}
      <Panel
        className="section-gap"
        kicker="SYNCHRONIZED EVENT LEDGER"
        title={tableTab === "viewport" ? `当前视窗内事件明细（${viewportEvents.length} 条 · 含历史与未来）` : "未来关键宏观、期权交割与财报倒计时"}
        description="点击任意记录可直接在上方时间轴居中定位并高亮其影响区间"
        flush
        right={
          <div style={{ display: "flex", gap: 6 }}>
            <button
              className={`button ${tableTab === "viewport" ? "active" : ""}`}
              onClick={() => setTableTab("viewport")}
            >
              视窗内事件 ({viewportEvents.length})
            </button>
            <button
              className={`button ${tableTab === "upcoming" ? "amber-active" : ""}`}
              onClick={() => setTableTab("upcoming")}
            >
              未来日程倒计时 ({upcoming.length})
            </button>
          </div>
        }
      >
        <div className="table-scroll">
          {tableTab === "viewport" ? (
            <table className="data-table">
              <thead>
                <tr>
                  <th>时间 (本地)</th>
                  <th>状态</th>
                  <th>泳道 / 来源</th>
                  <th>事件标题</th>
                  <th>关联标的</th>
                  <th className="right">级别</th>
                </tr>
              </thead>
              <tbody>
                {viewportEvents.slice(0, 60).map((ev) => (
                  <tr
                    key={ev.eventId}
                    className={`clickable ${selected?.eventId === ev.eventId ? "selected" : ""}`}
                    onClick={() => {
                      setSelected(ev);
                      if (ev.occurredTs) recenterOnTs(ev.occurredTs * 1000);
                    }}
                  >
                    <td className="mono" style={{ whiteSpace: "nowrap" }}>
                      <div>{formatLocalTime(ev.occurredAt)}</div>
                      <small className="muted-text">{ev.isScheduled ? "未来日程" : formatRelative(ev.occurredAt)}</small>
                    </td>
                    <td>
                      <StatusChip text={ev.isScheduled ? "未来" : "历史"} tone={ev.isScheduled ? "warn" : "info"} />
                    </td>
                    <td>
                      <div className="tag-row">
                        <span className="tag">{ev.swimlane} · {ev.sourceName}</span>
                        {ev.market === "hk_equity" ? <span className="tag warn">HKEX · HKD</span> : null}
                        {(() => {
                          const cat = studyCategoryMeta(ev.studyCategory);
                          return cat ? (
                            <span className={`tag ${cat.tone === "warn" ? "warn" : ""}`}>{cat.badge}</span>
                          ) : null;
                        })()}
                      </div>
                    </td>
                    <td>
                      <strong>{ev.title}</strong>
                      {ev.summary ? <div className="muted-text" style={{ fontSize: 11.5 }}>{ev.summary}</div> : null}
                    </td>
                    <td>
                      <div className="tag-row">{ev.symbols.slice(0, 4).map((s) => <span className="tag" key={s}>{s}</span>)}</div>
                    </td>
                    <td className="right">
                      <StatusChip
                        text={ev.severity}
                        tone={ev.severity === "critical" ? "bad" : ev.severity === "high" ? "warn" : "info"}
                      />
                    </td>
                  </tr>
                ))}
                {viewportEvents.length === 0 ? (
                  <tr>
                    <td colSpan={6} style={{ textAlign: "center", padding: 24 }} className="muted-text">
                      当前视窗内无匹配事件，请使用「往过去」/「缩小」或拖拽底部全景缩略条切换时间区间。
                    </td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          ) : (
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
                          if (matched.occurredTs) {
                            recenterOnTs(matched.occurredTs * 1000, Math.max(4 * DAY_MS, Math.min(spanMs, 14 * DAY_MS)));
                          }
                        }
                      }}
                    >
                      <td className="mono" style={{ whiteSpace: "nowrap" }}>{formatLocalTime(u.occurredAt)}</td>
                      <td className="mono warning-text"><strong>{countdown}</strong></td>
                      <td><span className="tag">{u.category}</span></td>
                      <td>
                        <strong>{u.title}</strong>
                        {u.summary ? <div className="muted-text" style={{ fontSize: 11.5 }}>{u.summary}</div> : null}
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
          )}
        </div>
      </Panel>
    </div>
  );
}
