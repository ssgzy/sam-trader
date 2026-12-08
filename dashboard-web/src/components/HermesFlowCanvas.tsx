/**
 * Hermes 工作线极简流光脉冲拓扑画布 (HermesFlowCanvas.tsx)
 *
 * 视觉风格（克制、精密、适配明暗双主题、30fps 节流、离屏自动休眠）：
 * - 极细精密贝塞尔轨道 + 缓慢舒缓滑行的修长渐变光丝（单程 9s~24s）
 * - 光丝前端配精致 `createRadialGradient` 柔光星核（无臃肿鼓包、无杂乱触角）
 * - 中央 `HERMES` 精密双环中枢：柔和径向底光 + 脉冲涟漪环 + 内部极细神经微波形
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

function hexToRgba(hex: string, alpha: number): string {
  const clean = hex.replace("#", "");
  const r = parseInt(clean.slice(0, 2), 16);
  const g = parseInt(clean.slice(2, 4), 16);
  const b = parseInt(clean.slice(4, 6), 16);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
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
    let height = 348;
    let dpr = Math.min(2, window.devicePixelRatio || 1);

    const resize = () => {
      width = Math.max(540, wrap.clientWidth);
      height = width < 760 ? 386 : 348;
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
        bg: isLight ? "#f6f7f9" : "#0e1218",
        grid: isLight ? "rgba(15, 23, 42, 0.036)" : "rgba(148, 163, 184, 0.045)",
        cardFill: isLight ? "rgba(255, 255, 255, 0.96)" : "rgba(18, 23, 32, 0.92)",
        cardStroke: isLight ? "rgba(15, 23, 42, 0.12)" : "rgba(148, 163, 184, 0.18)",
        text: isLight ? "#0f172a" : "#e6edf7",
        muted: isLight ? "#5b677a" : "#8b9bb4",
        coreFill: isLight ? "#ffffff" : "#121824",
        colors: {
          active: isLight ? "#0f9d6e" : "#4ee2a1",
          upcoming: isLight ? "#d97706" : "#f0bc5e",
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
      if (!reducedMotion && nowMs - lastFrame < 33) return;
      lastFrame = nowMs;

      const tSec = reducedMotion ? 0 : nowMs * 0.001;
      const pal = getPalette();
      const curLanes = lanesRef.current;
      const focusId = hoveredRef.current || selectedRef.current;

      ctx.save();
      ctx.scale(dpr, dpr);

      // 加宽左右卡片宽度，彻底防止中文标题与 #daily-github-radar 截断
      const leftCardW = Math.min(226, Math.max(166, width * 0.23));
      const rightCardW = Math.min(204, Math.max(156, width * 0.21));
      const leftX = 16;
      const rightX = width - rightCardW - 16;
      const midSpanStart = leftX + leftCardW;
      const midSpanEnd = rightX;
      const cx = (midSpanStart + midSpanEnd) * 0.5;
      const cy = height * 0.5;
      const coreR = Math.min(46, Math.max(38, width * 0.044));
      const coreColor = activeNow > 0 ? pal.colors.active : pal.colors.healthy;

      // 1. 干净背景 + 极其克制的径向环境柔光
      ctx.fillStyle = pal.bg;
      ctx.fillRect(0, 0, width, height);

      const bgGlow = ctx.createRadialGradient(cx, cy, coreR * 0.4, cx, cy, Math.max(width * 0.36, 220));
      bgGlow.addColorStop(0, hexToRgba(coreColor, pal.isLight ? 0.08 : 0.13));
      bgGlow.addColorStop(0.55, hexToRgba(pal.colors.healthy, pal.isLight ? 0.025 : 0.04));
      bgGlow.addColorStop(1, "rgba(0, 0, 0, 0)");
      ctx.fillStyle = bgGlow;
      ctx.fillRect(0, 0, width, height);

      // 细腻建筑坐标网格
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

      /** 绘制极简精密轨道 + 缓慢滑行的修长流光脉冲 + 精致 createRadialGradient 微光核 */
      const drawStream = (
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
        const cx1 = x0 + dx;
        const cy1 = y0;
        const cx2 = x1 - dx;
        const cy2 = y1;

        ctx.save();
        // 极细基线轨道
        ctx.beginPath();
        ctx.moveTo(x0, y0);
        ctx.bezierCurveTo(cx1, cy1, cx2, cy2, x1, y1);
        if (status === "paused") ctx.setLineDash([4, 6]);
        ctx.strokeStyle = hexToRgba(
          color,
          dimmed ? 0.08 : status === "active" ? (pal.isLight ? 0.28 : 0.34) : status === "silent" ? 0.16 : 0.22
        );
        ctx.lineWidth = status === "active" ? 1.35 : 1.0;
        ctx.stroke();
        ctx.setLineDash([]);

        if (!reducedMotion && status !== "paused") {
          // 慢速舒缓流动：单程约 9s (active) ~ 24s (silent)
          const speed =
            status === "active"
              ? 0.11
              : status === "warning"
              ? 0.125
              : status === "upcoming"
              ? 0.082
              : status === "silent"
              ? 0.042
              : 0.065;
          const count = status === "active" ? 2 : 1;
          const tailLen = status === "active" ? 0.22 : status === "upcoming" || status === "warning" ? 0.18 : 0.14;

          if (!pal.isLight) ctx.globalCompositeOperation = "lighter";

          for (let p = 0; p < count; p++) {
            const prog = (tSec * speed + phaseSeed + p / count) % 1;
            const [hx, hy] = cubicPoint(prog, x0, y0, cx1, cy1, cx2, cy2, x1, y1);
            // 靠近两端平滑淡入淡出，避免生硬跳变
            const edgeFade = Math.min(1, prog / 0.08, (1 - prog) / 0.08);
            const alpha = (dimmed ? 0.14 : status === "silent" ? 0.55 : 0.92) * edgeFade;
            if (alpha <= 0.01) continue;

            // 1) 修长平滑渐变流光丝（贴紧曲线，无鼓包）
            const t0 = Math.max(0, prog - tailLen);
            const [tx0, ty0] = cubicPoint(t0, x0, y0, cx1, cy1, cx2, cy2, x1, y1);
            const streakGrad = ctx.createLinearGradient(tx0, ty0, hx, hy);
            streakGrad.addColorStop(0, "rgba(0,0,0,0)");
            streakGrad.addColorStop(0.55, hexToRgba(color, 0.36 * alpha));
            streakGrad.addColorStop(1, hexToRgba(color, 0.95 * alpha));

            ctx.beginPath();
            const segs = 16;
            for (let s = 0; s <= segs; s++) {
              const u = t0 + ((prog - t0) * s) / segs;
              const [sx, sy] = cubicPoint(u, x0, y0, cx1, cy1, cx2, cy2, x1, y1);
              if (s === 0) ctx.moveTo(sx, sy);
              else ctx.lineTo(sx, sy);
            }
            ctx.strokeStyle = streakGrad;
            ctx.lineWidth = status === "active" ? 2.4 : 1.8;
            ctx.lineCap = "round";
            ctx.stroke();

            // 2) 精致小巧的 `createRadialGradient` 光学星核（拒绝大片浑浊绿斑）
            const glowR = pal.isLight ? (status === "active" ? 8.5 : 6.5) : status === "active" ? 12.5 : 9.5;
            const headGrad = ctx.createRadialGradient(hx, hy, 0.4, hx, hy, glowR);
            headGrad.addColorStop(0, pal.isLight ? hexToRgba(color, 0.85 * alpha) : `rgba(255,255,255,${0.95 * alpha})`);
            headGrad.addColorStop(0.35, hexToRgba(color, (pal.isLight ? 0.38 : 0.58) * alpha));
            headGrad.addColorStop(1, "rgba(0,0,0,0)");

            ctx.fillStyle = headGrad;
            ctx.beginPath();
            ctx.arc(hx, hy, glowR, 0, Math.PI * 2);
            ctx.fill();

            ctx.fillStyle = pal.isLight ? color : "#ffffff";
            ctx.globalAlpha = alpha;
            ctx.beginPath();
            ctx.arc(hx, hy, status === "active" ? 2.1 : 1.6, 0, Math.PI * 2);
            ctx.fill();
            ctx.globalAlpha = 1;
          }
        }
        ctx.restore();
      };

      // 2. 绘制左 -> 中 -> 右轨道与慢速流光
      const rightHighlight = new Set<number>();
      leftNodes.forEach((ln, idx) => {
        const col = pal.colors[ln.lane.status] || pal.colors.healthy;
        const isDim = Boolean(focusId && focusId !== ln.lane.id);
        drawStream(ln.anchorX, ln.anchorY, cx - coreR, cy, col, ln.lane.status, isDim, idx * 0.17);
        const targets = laneToRightIndices(ln.lane);
        targets.forEach((ri, j) => {
          if (!isDim) rightHighlight.add(ri);
          const rn = rightNodes[ri];
          if (rn) {
            drawStream(cx + coreR, cy, rn.anchorX, rn.anchorY, col, ln.lane.status, isDim, idx * 0.17 + j * 0.15 + 0.45);
          }
        });
      });

      // 3. 中央 Hermes 精密双环中枢（彻底移除外刺，改用干净涟漪环 + 内部微神经波形）
      ctx.save();
      // 缓慢向外扩散的一圈柔和信号涟漪（每 4.5 秒一圈）
      if (!reducedMotion && activeNow > 0) {
        const rippleProg = (tSec * 0.22) % 1;
        const rippleR = coreR + 2 + rippleProg * 26;
        ctx.strokeStyle = hexToRgba(coreColor, (1 - rippleProg) * (pal.isLight ? 0.35 : 0.42));
        ctx.lineWidth = 1.1;
        ctx.beginPath();
        ctx.arc(cx, cy, rippleR, 0, Math.PI * 2);
        ctx.stroke();
      }

      // 柔和径向底晕 (createRadialGradient)
      const coreAura = ctx.createRadialGradient(cx, cy, coreR * 0.5, cx, cy, coreR + 22);
      coreAura.addColorStop(0, hexToRgba(coreColor, pal.isLight ? 0.14 : 0.26));
      coreAura.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = coreAura;
      ctx.beginPath();
      ctx.arc(cx, cy, coreR + 22, 0, Math.PI * 2);
      ctx.fill();

      // 精致外刻度细环
      ctx.strokeStyle = hexToRgba(coreColor, pal.isLight ? 0.26 : 0.36);
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(cx, cy, coreR + 6, 0, Math.PI * 2);
      ctx.stroke();

      // 核心圆盘（带细腻玻璃径向渐层）
      const discGrad = ctx.createRadialGradient(cx, cy - coreR * 0.35, 3, cx, cy, coreR);
      discGrad.addColorStop(0, pal.isLight ? "#ffffff" : "#1b2435");
      discGrad.addColorStop(1, pal.coreFill);
      ctx.fillStyle = discGrad;
      ctx.strokeStyle = hexToRgba(coreColor, 0.78);
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.arc(cx, cy, coreR, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();

      // 核心底部极细水平微神经波形（克制保留生命感）
      ctx.save();
      ctx.beginPath();
      ctx.arc(cx, cy, coreR - 2, 0, Math.PI * 2);
      ctx.clip();
      ctx.beginPath();
      const waveY = cy + coreR * 0.42;
      const waveW = coreR * 1.45;
      for (let i = 0; i <= 32; i++) {
        const u = i / 32;
        const wx = cx - waveW / 2 + u * waveW;
        const phase = (u - ((tSec * 0.28) % 1) + 1) % 1;
        const spike = Math.exp(-Math.pow((phase - 0.5) / 0.06, 2)) * 5.5 - Math.exp(-Math.pow((phase - 0.56) / 0.05, 2)) * 2.2;
        const wy = waveY - spike;
        if (i === 0) ctx.moveTo(wx, wy);
        else ctx.lineTo(wx, wy);
      }
      ctx.strokeStyle = hexToRgba(coreColor, pal.isLight ? 0.35 : 0.45);
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.restore();

      ctx.textAlign = "center";
      ctx.fillStyle = coreColor;
      ctx.font = "600 10px var(--mono, monospace)";
      ctx.fillText("HERMES", cx, cy - 11);
      ctx.fillStyle = pal.text;
      ctx.font = "600 13px var(--mono, monospace)";
      ctx.fillText(`${totalTasks} LINES`, cx, cy + 5);
      ctx.fillStyle = pal.muted;
      ctx.font = "500 9.5px var(--mono, monospace)";
      ctx.fillText(activeNow > 0 ? `${activeNow} LIVE` : "STANDBY", cx, cy + 19);
      ctx.restore();

      // 4. 左侧 6 条工作线卡片
      leftNodes.forEach((n) => {
        const col = pal.colors[n.lane.status] || pal.colors.healthy;
        const isSel = selectedRef.current === n.lane.id;
        const isHov = hoveredRef.current === n.lane.id;
        const isDim = Boolean(focusId && focusId !== n.lane.id);

        ctx.save();
        ctx.globalAlpha = isDim ? 0.42 : 1;
        ctx.fillStyle = pal.cardFill;
        ctx.strokeStyle = isSel || isHov ? col : pal.cardStroke;
        ctx.lineWidth = isSel || isHov ? 1.5 : 1;
        const rx = n.x;
        const ry = n.y - n.h / 2;
        ctx.beginPath();
        ctx.roundRect(rx, ry, n.w, n.h, 7);
        ctx.fill();
        ctx.stroke();

        ctx.fillStyle = col;
        ctx.beginPath();
        ctx.roundRect(rx + 1, ry + 7, 3, n.h - 14, 2);
        ctx.fill();

        ctx.textAlign = "left";
        ctx.fillStyle = pal.text;
        ctx.font = "500 11.5px var(--sans, sans-serif)";
        const maxTitleChars = n.w < 190 ? 11 : 14;
        const label = n.lane.title.length > maxTitleChars ? `${n.lane.title.slice(0, maxTitleChars - 1)}…` : n.lane.title;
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

        // 干净小巧连接锚点
        ctx.fillStyle = col;
        ctx.beginPath();
        ctx.arc(n.anchorX, n.anchorY, 2.6, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      });

      // 5. 右侧 5 个投递目标卡片（完整显示全部文字不裁切）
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
        ctx.font = "500 11px var(--mono, monospace)";
        ctx.fillText(rn.rt.label, rx + 11, ry + 17, rn.w - 18);
        ctx.fillStyle = pal.muted;
        ctx.font = "400 10px var(--sans, sans-serif)";
        ctx.fillText(rn.rt.sub, rx + 11, ry + 33, rn.w - 18);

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
        <span><i style={{ background: "var(--accent)" }} /> 执行中（慢速流光）</span>
        <span><i style={{ background: "var(--amber)" }} /> 30m 内即将汇报</span>
        <span><i style={{ background: "var(--blue)" }} /> 稳态待命</span>
        <span><i style={{ background: "var(--muted)" }} /> 已巡检正常静默</span>
        <span><i style={{ background: "var(--red)" }} /> 日志超时 / 告警</span>
        <span className="muted-text" style={{ marginLeft: "auto" }}>点击左侧任意工作线可过滤下方明细</span>
      </div>
    </div>
  );
}
