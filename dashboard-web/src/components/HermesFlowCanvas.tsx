/**
 * Hermes 工作线生物神经脉冲 (`bioSpikes` + `createRadialGradient`) 拓扑画布 (HermesFlowCanvas.tsx)
 *
 * 视觉设计（纯 Canvas 2D、零第三方依赖、30fps 节流、离屏自动休眠）：
 * - 缓慢舒缓的生物电脉冲节奏（单次横跨约 8s~24s，彻底告别躁动高速闪烁）
 * - 每条光纤由「柔和生物荧光鞘层 + 清晰轴突主纤」组成，沿曲线缓慢滑行 `bioSpikes`：
 *   1. 贴合贝塞尔弧度的渐变彗尾（tapered comet trail）；
 *   2. 沿法线方向隆起的双相生物动作电位尖峰（depolarization + hyperpolarization `bioSpike` 波形）；
 *   3. 多段色标 `createRadialGradient` 生物荧光晕 + 高亮核芯（暗色模式下叠加 `lighter` 光学发光）。
 * - 中央 `HERMES` 神经中枢带缓慢呼吸的 `createRadialGradient` 场晕与 24 根有机径向 `bioSpikes` 脉冲冠。
 */
import { useEffect, useRef, useState } from "react";

export interface WorkstreamLane {
  id: string;
  title: string;
  subtitle: string;
  accent: string;
  status: "active" | "upcoming" | "healthy" | "silent" | "warning" | "paused";
  totalCount: number;
  enabledCount: number;
  activeCount: number;
  warningCount: number;
  silentCount: number;
  destinations: string[];
  nextTaskName?: string | null;
  nextRunAt?: string | null;
  nextCountdownMin?: number | null;
  latestNote?: string | null;
}

interface RightTarget {
  id: string;
  label: string;
  sub: string;
}

interface BioSpikeSpec {
  phase: number;
  tailSpan: number;
  spikeAmp: number;
  glowRadius: number;
  polarity: number;
}

const RIGHT_TARGETS: RightTarget[] = [
  { id: "smartmoney", label: "#聪明钱追踪", sub: "Discord 交易主频道" },
  { id: "paper", label: "#paper-research", sub: "ArXiv / PhD 雷达" },
  { id: "github", label: "#daily-github-radar", sub: "GitHub 开源精选" },
  { id: "web", label: "Sam Trader Web", sub: "看板 & 独立对话" },
  { id: "private", label: "私密直推 / 运维", sub: "健康检查 & 金融早报" },
];

function laneToRightIndices(lane: WorkstreamLane): number[] {
  const joined = lane.destinations.join(" ");
  const idxs: number[] = [];
  if (joined.includes("聪明钱")) idxs.push(0);
  if (joined.includes("paper")) idxs.push(1);
  if (joined.includes("github")) idxs.push(2);
  if (joined.includes("Web") || joined.includes("网页") || joined.includes("db") || joined.includes("Timetable")) idxs.push(3);
  if (joined.includes("私密") || joined.includes("Discord")) idxs.push(4);
  return idxs.length ? idxs : [3];
}

function cubicPoint(
  t: number,
  x0: number,
  y0: number,
  cx1: number,
  cy1: number,
  cx2: number,
  cy2: number,
  x1: number,
  y1: number
): [number, number] {
  const u = 1 - t;
  const tt = t * t;
  const uu = u * u;
  const uuu = uu * u;
  const ttt = tt * t;
  return [
    uuu * x0 + 3 * uu * t * cx1 + 3 * u * tt * cx2 + ttt * x1,
    uuu * y0 + 3 * uu * t * cy1 + 3 * u * tt * cy2 + ttt * y1,
  ];
}

function cubicNormal(
  t: number,
  x0: number,
  y0: number,
  cx1: number,
  cy1: number,
  cx2: number,
  cy2: number,
  x1: number,
  y1: number
): [number, number] {
  const u = 1 - t;
  const dx = 3 * u * u * (cx1 - x0) + 6 * u * t * (cx2 - cx1) + 3 * t * t * (x1 - cx2);
  const dy = 3 * u * u * (cy1 - y0) + 6 * u * t * (cy2 - cy1) + 3 * t * t * (y1 - cy2);
  const len = Math.hypot(dx, dy) || 1;
  return [-dy / len, dx / len];
}

function hexToRgba(hex: string, alpha: number): string {
  const clean = hex.replace("#", "");
  const r = parseInt(clean.slice(0, 2), 16);
  const g = parseInt(clean.slice(2, 4), 16);
  const b = parseInt(clean.slice(4, 6), 16);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

/** 根据状态生成确定性的生物脉冲 (bioSpikes) 列表 */
function buildBioSpikes(status: WorkstreamLane["status"], seed: number): BioSpikeSpec[] {
  if (status === "paused") return [];
  const count = status === "active" ? 3 : status === "upcoming" || status === "warning" ? 2 : 1;
  const specs: BioSpikeSpec[] = [];
  for (let i = 0; i < count; i++) {
    specs.push({
      phase: (seed + i / count) % 1,
      tailSpan: status === "active" ? 0.16 : status === "warning" ? 0.14 : 0.12,
      spikeAmp: status === "active" ? 8.5 : status === "warning" ? 9.5 : status === "upcoming" ? 6.5 : status === "silent" ? 3.5 : 5.2,
      glowRadius: status === "active" ? 19 : status === "warning" ? 18 : status === "upcoming" ? 15 : status === "silent" ? 11 : 13,
      polarity: (i + Math.round(seed * 10)) % 2 === 0 ? 1 : -1,
    });
  }
  return specs;
}

export function HermesFlowCanvas({
  lanes,
  totalTasks,
  activeNow,
  selectedLaneId,
  onSelectLane,
}: {
  lanes: WorkstreamLane[];
  totalTasks: number;
  activeNow: number;
  selectedLaneId: string | null;
  onSelectLane: (id: string | null) => void;
}) {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const hoveredRef = useRef<string | null>(null);
  const selectedRef = useRef<string | null>(selectedLaneId);
  const lanesRef = useRef<WorkstreamLane[]>(lanes);
  const hitBoxesRef = useRef<Array<{ id: string; x: number; y: number; w: number; h: number }>>([]);

  hoveredRef.current = hoveredId;
  selectedRef.current = selectedLaneId;
  lanesRef.current = lanes;

  useEffect(() => {
    const wrap = wrapRef.current;
    const canvas = canvasRef.current;
    if (!wrap || !canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const reducedMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches ?? false;
    let visible = true;
    let width = Math.max(640, wrap.clientWidth);
    let height = 352;
    let dpr = Math.min(2, window.devicePixelRatio || 1);

    const resize = () => {
      width = Math.max(540, wrap.clientWidth);
      height = width < 760 ? 390 : 352;
      dpr = Math.min(2, window.devicePixelRatio || 1);
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
    };
    resize();

    const ro = new ResizeObserver(resize);
    ro.observe(wrap);

    const io = new IntersectionObserver(
      (entries) => {
        visible = entries[0]?.isIntersecting ?? true;
      },
      { threshold: 0.05 }
    );
    io.observe(wrap);

    const getPalette = () => {
      const isLight = document.documentElement.getAttribute("data-theme") === "light";
      return {
        isLight,
        bg: isLight ? "#f4f6f9" : "#0d1117",
        grid: isLight ? "rgba(15, 23, 42, 0.04)" : "rgba(148, 163, 184, 0.045)",
        cardFill: isLight ? "rgba(255, 255, 255, 0.92)" : "rgba(17, 22, 31, 0.88)",
        cardStroke: isLight ? "rgba(15, 23, 42, 0.14)" : "rgba(148, 163, 184, 0.2)",
        text: isLight ? "#0f172a" : "#e6edf7",
        muted: isLight ? "#526075" : "#8b9bb4",
        coreFill: isLight ? "#ffffff" : "#0f1520",
        colors: {
          active: isLight ? "#0d9f6e" : "#4ee2a1",
          upcoming: isLight ? "#c97a00" : "#f0bc5e",
          healthy: isLight ? "#2563eb" : "#7db3f5",
          silent: isLight ? "#64748b" : "#6b82a4",
          warning: isLight ? "#dc2626" : "#f87171",
          paused: isLight ? "#94a3b8" : "#475569",
        },
      };
    };

    let rafId = 0;
    let lastFrame = 0;

    const draw = (nowMs: number) => {
      rafId = requestAnimationFrame(draw);
      if (!visible) return;
      if (!reducedMotion && nowMs - lastFrame < 33) return; // 锁定 ~30fps
      lastFrame = nowMs;

      const tSec = reducedMotion ? 0 : nowMs * 0.001;
      const pal = getPalette();
      const curLanes = lanesRef.current;
      const focusId = hoveredRef.current || selectedRef.current;

      ctx.save();
      ctx.scale(dpr, dpr);

      const leftCardW = Math.min(228, Math.max(156, width * 0.25));
      const rightCardW = Math.min(184, Math.max(126, width * 0.19));
      const leftX = 16;
      const rightX = width - rightCardW - 16;
      const cx = width * 0.525;
      const cy = height * 0.5;
      const coreR = Math.min(48, Math.max(38, width * 0.049));
      const coreColor = activeNow > 0 ? pal.colors.active : pal.colors.healthy;

      // 1. 深层背景 + 中央生物荧光径向底光 (createRadialGradient)
      ctx.fillStyle = pal.bg;
      ctx.fillRect(0, 0, width, height);

      const ambientGrad = ctx.createRadialGradient(cx, cy, coreR * 0.3, cx, cy, Math.max(width * 0.42, 260));
      ambientGrad.addColorStop(0, hexToRgba(coreColor, pal.isLight ? 0.11 : 0.15));
      ambientGrad.addColorStop(0.45, hexToRgba(pal.colors.healthy, pal.isLight ? 0.04 : 0.055));
      ambientGrad.addColorStop(1, "rgba(0, 0, 0, 0)");
      ctx.fillStyle = ambientGrad;
      ctx.fillRect(0, 0, width, height);

      // 细腻仪器网格
      ctx.strokeStyle = pal.grid;
      ctx.lineWidth = 1;
      for (let gx = 28; gx < width; gx += 36) {
        ctx.beginPath();
        ctx.moveTo(gx, 0);
        ctx.lineTo(gx, height);
        ctx.stroke();
      }
      for (let gy = 28; gy < height; gy += 36) {
        ctx.beginPath();
        ctx.moveTo(0, gy);
        ctx.lineTo(width, gy);
        ctx.stroke();
      }

      const leftNodes = curLanes.map((lane, i) => {
        const y = ((i + 0.5) / Math.max(1, curLanes.length)) * (height - 28) + 14;
        return { lane, x: leftX, y, w: leftCardW, h: 43, anchorX: leftX + leftCardW, anchorY: y };
      });
      hitBoxesRef.current = leftNodes.map((n) => ({
        id: n.lane.id,
        x: n.x,
        y: n.y - n.h / 2,
        w: n.w,
        h: n.h,
      }));

      const rightNodes = RIGHT_TARGETS.map((rt, i) => {
        const y = ((i + 0.5) / RIGHT_TARGETS.length) * (height - 44) + 22;
        return { rt, x: rightX, y, w: rightCardW, h: 41, anchorX: rightX, anchorY: y };
      });

      /** 绘制单条生物轴突光纤 + 缓慢流动的 `bioSpikes` + `createRadialGradient` 荧光头 */
      const drawBioAxon = (
        x0: number,
        y0: number,
        x1: number,
        y1: number,
        color: string,
        status: WorkstreamLane["status"],
        dimmed: boolean,
        phaseSeed: number
      ) => {
        const dx = Math.abs(x1 - x0) * 0.48;
        // 极其轻微的有机呼吸偏移（让曲线有生命感，绝不晃眼）
        const breathe = reducedMotion ? 0 : Math.sin(tSec * 0.55 + phaseSeed * 6.28) * 2.2;
        const cx1 = x0 + dx;
        const cy1 = y0 + breathe;
        const cx2 = x1 - dx;
        const cy2 = y1 - breathe;

        ctx.save();

        // A. 柔和外荧光鞘层
        if (status !== "paused") {
          ctx.beginPath();
          ctx.moveTo(x0, y0);
          ctx.bezierCurveTo(cx1, cy1, cx2, cy2, x1, y1);
          ctx.strokeStyle = hexToRgba(color, dimmed ? 0.04 : status === "active" ? 0.16 : 0.08);
          ctx.lineWidth = status === "active" ? 5.5 : 3.6;
          ctx.stroke();
        }

        // B. 清晰轴突主纤
        ctx.beginPath();
        ctx.moveTo(x0, y0);
        ctx.bezierCurveTo(cx1, cy1, cx2, cy2, x1, y1);
        if (status === "paused") ctx.setLineDash([4, 6]);
        ctx.strokeStyle = hexToRgba(
          color,
          dimmed ? 0.12 : status === "active" ? 0.48 : status === "warning" ? 0.46 : status === "silent" ? 0.22 : 0.3
        );
        ctx.lineWidth = status === "active" ? 1.7 : 1.15;
        ctx.stroke();
        ctx.setLineDash([]);

        // C. 缓慢游动的 `bioSpikes` 动作电位尖峰 + `createRadialGradient` 生物荧光晕
        if (!reducedMotion && status !== "paused") {
          // 舒缓速度：单程约 8s (active) ~ 24s (silent)
          const speed =
            status === "active"
              ? 0.125
              : status === "warning"
              ? 0.145
              : status === "upcoming"
              ? 0.092
              : status === "silent"
              ? 0.042
              : 0.072;

          const bioSpikes = buildBioSpikes(status, phaseSeed);
          if (!pal.isLight) ctx.globalCompositeOperation = "lighter";

          for (const spike of bioSpikes) {
            const prog = (tSec * speed + spike.phase) % 1;
            const [hx, hy] = cubicPoint(prog, x0, y0, cx1, cy1, cx2, cy2, x1, y1);
            const alphaScale = dimmed ? 0.18 : status === "silent" ? 0.58 : 0.96;

            // 1) 沿光纤弯曲的渐变彗尾
            const tailStart = Math.max(0, prog - spike.tailSpan);
            const [tx0, ty0] = cubicPoint(tailStart, x0, y0, cx1, cy1, cx2, cy2, x1, y1);
            const tailGrad = ctx.createLinearGradient(tx0, ty0, hx, hy);
            tailGrad.addColorStop(0, "rgba(0,0,0,0)");
            tailGrad.addColorStop(0.55, hexToRgba(color, 0.28 * alphaScale));
            tailGrad.addColorStop(1, hexToRgba(color, 0.85 * alphaScale));

            ctx.beginPath();
            const steps = 14;
            for (let s = 0; s <= steps; s++) {
              const tt = tailStart + ((prog - tailStart) * s) / steps;
              const [sx, sy] = cubicPoint(tt, x0, y0, cx1, cy1, cx2, cy2, x1, y1);
              if (s === 0) ctx.moveTo(sx, sy);
              else ctx.lineTo(sx, sy);
            }
            ctx.strokeStyle = tailGrad;
            ctx.lineWidth = status === "active" ? 2.4 : 1.8;
            ctx.lineCap = "round";
            ctx.stroke();

            // 2) 生物动作电位 `bioSpike` 波形（沿曲线法线方向短暂尖峰隆起 + 轻度回落）
            const waveHalf = 0.055;
            const wStart = Math.max(0.01, prog - waveHalf);
            const wEnd = Math.min(0.99, prog + waveHalf * 0.65);
            ctx.beginPath();
            const waveSteps = 18;
            for (let ws = 0; ws <= waveSteps; ws++) {
              const u = wStart + ((wEnd - wStart) * ws) / waveSteps;
              const d = (u - prog) / (waveHalf * 0.42);
              // 双相神经电位脉冲：主峰 exp(-d^2) - 尾后轻微超极化下凹
              const envelope = Math.exp(-d * d) - 0.34 * Math.exp(-Math.pow(d + 1.35, 2));
              const offset = envelope * spike.spikeAmp * spike.polarity;
              const [bx, by] = cubicPoint(u, x0, y0, cx1, cy1, cx2, cy2, x1, y1);
              const [nx, ny] = cubicNormal(u, x0, y0, cx1, cy1, cx2, cy2, x1, y1);
              const px = bx + nx * offset;
              const py = by + ny * offset;
              if (ws === 0) ctx.moveTo(px, py);
              else ctx.lineTo(px, py);
            }
            ctx.strokeStyle = hexToRgba(color, 0.82 * alphaScale);
            ctx.lineWidth = status === "active" ? 1.65 : 1.25;
            ctx.stroke();

            // 3) 多段色标 `createRadialGradient` 生物荧光晕 + 高亮核芯
            const rOuter = spike.glowRadius;
            const rGrad = ctx.createRadialGradient(hx, hy, 0.6, hx, hy, rOuter);
            rGrad.addColorStop(0, pal.isLight ? hexToRgba(color, 0.95 * alphaScale) : `rgba(255, 255, 255, ${0.95 * alphaScale})`);
            rGrad.addColorStop(0.24, hexToRgba(color, 0.72 * alphaScale));
            rGrad.addColorStop(0.58, hexToRgba(color, 0.22 * alphaScale));
            rGrad.addColorStop(1, "rgba(0, 0, 0, 0)");

            ctx.fillStyle = rGrad;
            ctx.beginPath();
            ctx.arc(hx, hy, rOuter, 0, Math.PI * 2);
            ctx.fill();

            // 锐利生物亮核
            ctx.fillStyle = pal.isLight ? "#ffffff" : `rgba(248, 252, 255, ${0.96 * alphaScale})`;
            ctx.beginPath();
            ctx.arc(hx, hy, status === "active" ? 2.4 : 1.8, 0, Math.PI * 2);
            ctx.fill();
          }
        }
        ctx.restore();
      };

      // 2. 绘制左 -> 中 -> 右生物轴突光纤与 bioSpikes
      const rightHighlight = new Set<number>();
      leftNodes.forEach((ln, idx) => {
        const col = pal.colors[ln.lane.status] || pal.colors.healthy;
        const isDim = Boolean(focusId && focusId !== ln.lane.id);
        drawBioAxon(ln.anchorX, ln.anchorY, cx - coreR + 2, cy, col, ln.lane.status, isDim, idx * 0.17);
        const targets = laneToRightIndices(ln.lane);
        targets.forEach((ri, j) => {
          if (!isDim) rightHighlight.add(ri);
          const rn = rightNodes[ri];
          if (rn) {
            drawBioAxon(cx + coreR - 2, cy, rn.anchorX, rn.anchorY, col, ln.lane.status, isDim, idx * 0.17 + j * 0.13 + 0.42);
          }
        });
      });

      // 3. 中央 Hermes Core 生物荧光胞体 + 24 根缓慢呼吸的径向 `bioSpikes` 脉冲冠
      ctx.save();
      const slowPulse = reducedMotion ? 0.5 : (Math.sin(tSec * 1.15) + 1) * 0.5;
      const haloR = coreR + 28 + slowPulse * 10;

      // 多层 `createRadialGradient` 生物荧光场
      const coreHalo = ctx.createRadialGradient(cx, cy, coreR * 0.25, cx, cy, haloR);
      coreHalo.addColorStop(0, hexToRgba(coreColor, pal.isLight ? 0.28 : 0.42));
      coreHalo.addColorStop(0.45, hexToRgba(coreColor, pal.isLight ? 0.12 : 0.2));
      coreHalo.addColorStop(0.78, hexToRgba(pal.colors.healthy, pal.isLight ? 0.04 : 0.07));
      coreHalo.addColorStop(1, "rgba(0, 0, 0, 0)");
      ctx.fillStyle = coreHalo;
      ctx.beginPath();
      ctx.arc(cx, cy, haloR, 0, Math.PI * 2);
      ctx.fill();

      // 24 根径向有机 `bioSpikes` 脉冲尖刺（缓慢旋转 + 呼吸伸缩）
      const spikeCount = 24;
      const rotOffset = reducedMotion ? 0 : tSec * 0.08;
      for (let k = 0; k < spikeCount; k++) {
        const ang = (k / spikeCount) * Math.PI * 2 + rotOffset;
        const harmonic =
          0.5 +
          0.32 * Math.sin(tSec * 1.1 + k * 0.9) +
          0.18 * Math.cos(tSec * 0.65 - k * 1.7);
        const innerR = coreR + 2;
        const outerR = coreR + 6 + harmonic * (activeNow > 0 ? 15 : 10);
        const sx0 = cx + Math.cos(ang) * innerR;
        const sy0 = cy + Math.sin(ang) * innerR;
        const sx1 = cx + Math.cos(ang) * outerR;
        const sy1 = cy + Math.sin(ang) * outerR;

        const spGrad = ctx.createLinearGradient(sx0, sy0, sx1, sy1);
        spGrad.addColorStop(0, hexToRgba(coreColor, 0.72));
        spGrad.addColorStop(1, hexToRgba(coreColor, 0.04));
        ctx.strokeStyle = spGrad;
        ctx.lineWidth = k % 3 === 0 ? 1.7 : 1.05;
        ctx.lineCap = "round";
        ctx.beginPath();
        ctx.moveTo(sx0, sy0);
        ctx.lineTo(sx1, sy1);
        ctx.stroke();

        // 尖端微小荧光节点
        if (k % 3 === 0) {
          const tipGrad = ctx.createRadialGradient(sx1, sy1, 0.3, sx1, sy1, 4.2);
          tipGrad.addColorStop(0, hexToRgba(coreColor, 0.85));
          tipGrad.addColorStop(1, "rgba(0,0,0,0)");
          ctx.fillStyle = tipGrad;
          ctx.beginPath();
          ctx.arc(sx1, sy1, 4.2, 0, Math.PI * 2);
          ctx.fill();
        }
      }

      // 核心胞体圆盘（内部也带柔和径向渐层）
      const somaGrad = ctx.createRadialGradient(cx, cy - coreR * 0.25, 2, cx, cy, coreR);
      somaGrad.addColorStop(0, pal.isLight ? "#ffffff" : "#1c2638");
      somaGrad.addColorStop(1, pal.coreFill);
      ctx.fillStyle = somaGrad;
      ctx.strokeStyle = hexToRgba(coreColor, 0.85);
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.arc(cx, cy, coreR, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();

      ctx.textAlign = "center";
      ctx.fillStyle = coreColor;
      ctx.font = "600 10.5px var(--mono, monospace)";
      ctx.fillText("HERMES", cx, cy - 8);
      ctx.fillStyle = pal.text;
      ctx.font = "600 13px var(--mono, monospace)";
      ctx.fillText(`${totalTasks} LINES`, cx, cy + 8);
      ctx.fillStyle = pal.muted;
      ctx.font = "500 9.5px var(--mono, monospace)";
      ctx.fillText(activeNow > 0 ? `${activeNow} LIVE` : "STANDBY", cx, cy + 22);
      ctx.restore();

      // 4. 左侧 6 条工作线节点卡片 + 突触光晕
      leftNodes.forEach((n) => {
        const col = pal.colors[n.lane.status] || pal.colors.healthy;
        const isSel = selectedRef.current === n.lane.id;
        const isHov = hoveredRef.current === n.lane.id;
        const isDim = Boolean(focusId && focusId !== n.lane.id);

        ctx.save();
        ctx.globalAlpha = isDim ? 0.42 : 1;
        ctx.fillStyle = pal.cardFill;
        ctx.strokeStyle = isSel || isHov ? col : pal.cardStroke;
        ctx.lineWidth = isSel || isHov ? 1.6 : 1;
        const rx = n.x;
        const ry = n.y - n.h / 2;
        ctx.beginPath();
        ctx.roundRect(rx, ry, n.w, n.h, 7);
        ctx.fill();
        ctx.stroke();

        // 左侧状态灯条
        ctx.fillStyle = col;
        ctx.beginPath();
        ctx.roundRect(rx + 1, ry + 6, 3.5, n.h - 12, 2);
        ctx.fill();

        ctx.textAlign = "left";
        ctx.fillStyle = pal.text;
        ctx.font = "500 11.5px var(--sans, sans-serif)";
        const label = n.lane.title.length > 13 ? `${n.lane.title.slice(0, 12)}…` : n.lane.title;
        ctx.fillText(label, rx + 11, ry + 17);

        ctx.fillStyle = pal.muted;
        ctx.font = "400 10px var(--mono, monospace)";
        const statusTxt =
          n.lane.status === "active"
            ? "● 执行中"
            : n.lane.status === "upcoming"
            ? `◔ ${Math.max(0, Math.round(n.lane.nextCountdownMin ?? 0))}m后汇报`
            : n.lane.status === "silent"
            ? "○ 正常静默"
            : n.lane.status === "warning"
            ? "▲ 告警"
            : n.lane.status === "paused"
            ? "⏸ 已暂停"
            : "● 待命";
        ctx.fillText(`${n.lane.enabledCount}/${n.lane.totalCount} · ${statusTxt}`, rx + 11, ry + 34);

        // 右侧突触 `createRadialGradient` 节点光晕
        const synGrad = ctx.createRadialGradient(n.anchorX, n.anchorY, 0.5, n.anchorX, n.anchorY, 9);
        synGrad.addColorStop(0, col);
        synGrad.addColorStop(0.5, hexToRgba(col, 0.35));
        synGrad.addColorStop(1, "rgba(0,0,0,0)");
        ctx.fillStyle = synGrad;
        ctx.beginPath();
        ctx.arc(n.anchorX, n.anchorY, 9, 0, Math.PI * 2);
        ctx.fill();

        ctx.fillStyle = pal.isLight ? col : "#f8fafc";
        ctx.beginPath();
        ctx.arc(n.anchorX, n.anchorY, 2.6, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      });

      // 5. 右侧 5 个投递目标卡片 + 突触接收光晕
      rightNodes.forEach((rn, idx) => {
        const lit = !focusId || rightHighlight.has(idx);
        ctx.save();
        ctx.globalAlpha = lit ? 1 : 0.34;
        ctx.fillStyle = pal.cardFill;
        ctx.strokeStyle = pal.cardStroke;
        ctx.lineWidth = 1;
        const rx = rn.x;
        const ry = rn.y - rn.h / 2;
        ctx.beginPath();
        ctx.roundRect(rx, ry, rn.w, rn.h, 7);
        ctx.fill();
        ctx.stroke();

        ctx.textAlign = "left";
        ctx.fillStyle = pal.text;
        ctx.font = "500 11.5px var(--mono, monospace)";
        ctx.fillText(rn.rt.label, rx + 11, ry + 17);
        ctx.fillStyle = pal.muted;
        ctx.font = "400 10px var(--sans, sans-serif)";
        ctx.fillText(rn.rt.sub, rx + 11, ry + 33);

        const rxGrad = ctx.createRadialGradient(rn.anchorX, rn.anchorY, 0.5, rn.anchorX, rn.anchorY, 8.5);
        rxGrad.addColorStop(0, pal.colors.healthy);
        rxGrad.addColorStop(1, "rgba(0,0,0,0)");
        ctx.fillStyle = rxGrad;
        ctx.beginPath();
        ctx.arc(rn.anchorX, rn.anchorY, 8.5, 0, Math.PI * 2);
        ctx.fill();

        ctx.fillStyle = pal.colors.healthy;
        ctx.beginPath();
        ctx.arc(rn.anchorX, rn.anchorY, 2.4, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      });

      ctx.restore();
    };

    rafId = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(rafId);
      ro.disconnect();
      io.disconnect();
    };
  }, [totalTasks, activeNow]);

  const handlePointerMove = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const hit = hitBoxesRef.current.find((b) => mx >= b.x && mx <= b.x + b.w && my >= b.y && my <= b.y + b.h);
    setHoveredId(hit ? hit.id : null);
  };

  const handleClick = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const hit = hitBoxesRef.current.find((b) => mx >= b.x && mx <= b.x + b.w && my >= b.y && my <= b.y + b.h);
    if (hit) {
      onSelectLane(selectedLaneId === hit.id ? null : hit.id);
    } else {
      onSelectLane(null);
    }
  };

  return (
    <div ref={wrapRef} className="hermes-flow-wrap">
      <canvas
        ref={canvasRef}
        className="hermes-flow-canvas"
        style={{ cursor: hoveredId ? "pointer" : "default" }}
        onMouseMove={handlePointerMove}
        onMouseLeave={() => setHoveredId(null)}
        onClick={handleClick}
      />
      <div className="hermes-flow-legend mono">
        <span><i style={{ background: "var(--accent)" }} /> 执行中（慢速生物脉冲）</span>
        <span><i style={{ background: "var(--amber)" }} /> 30m 内即将汇报</span>
        <span><i style={{ background: "var(--blue)" }} /> 稳态待命</span>
        <span><i style={{ background: "var(--muted)" }} /> 已巡检正常静默</span>
        <span><i style={{ background: "var(--red)" }} /> 日志超时 / 告警</span>
        <span className="muted-text" style={{ marginLeft: "auto" }}>点击左侧任意工作线可过滤下方明细</span>
      </div>
    </div>
  );
}
