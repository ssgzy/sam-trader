/**
 * Hermes 工作线粒子光纤拓扑画布 (HermesFlowCanvas.tsx)
 *
 * 视觉设计（纯 Canvas 2D、零第三方依赖、30fps 节流、离屏自动休眠）：
 * - 左侧：6 条核心工作线节点（交易盯盘 / 社群情报 / 学术雷达 / 金融与 Sam 管道 / 巡检看门狗 / 实时多端交互）
 * - 中央：Hermes Core 脉冲星环中枢
 * - 右侧：5 个输出投递端点（#聪明钱追踪 / #paper-research / #daily-github-radar / Sam Trader Web / 私密直推）
 * - 光纤与光点粒子动态编码每条工作线状态：
 *   active(高速亮光脉冲) | upcoming(琥珀预热流) | healthy(稳态蓝绿流) | silent(低亮平稳细流) | warning(红光告警) | paused(虚线休眠)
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
    let height = 340;
    let dpr = Math.min(2, window.devicePixelRatio || 1);

    const resize = () => {
      width = Math.max(540, wrap.clientWidth);
      height = width < 760 ? 380 : 340;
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
        bg: isLight ? "#f4f5f7" : "#101318",
        grid: isLight ? "rgba(15, 23, 42, 0.045)" : "rgba(148, 163, 184, 0.055)",
        cardFill: isLight ? "rgba(255, 255, 255, 0.92)" : "rgba(20, 25, 34, 0.88)",
        cardStroke: isLight ? "rgba(15, 23, 42, 0.14)" : "rgba(148, 163, 184, 0.22)",
        text: isLight ? "#0f172a" : "#e5ebf5",
        muted: isLight ? "#526075" : "#8e9db5",
        coreFill: isLight ? "#ffffff" : "#131924",
        colors: {
          active: isLight ? "#0d9f6e" : "#4ee2a1",
          upcoming: isLight ? "#c97a00" : "#f0bc5e",
          healthy: isLight ? "#2563eb" : "#7db3f5",
          silent: isLight ? "#64748b" : "#6b7d99",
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
      if (!reducedMotion && nowMs - lastFrame < 33) return; // 锁定 ~30fps，树莓派/浏览器零开销
      lastFrame = nowMs;

      const tSec = reducedMotion ? 0 : nowMs * 0.001;
      const pal = getPalette();
      const curLanes = lanesRef.current;
      const focusId = hoveredRef.current || selectedRef.current;

      ctx.save();
      ctx.scale(dpr, dpr);

      // 背景与细仪器网格
      ctx.fillStyle = pal.bg;
      ctx.fillRect(0, 0, width, height);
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

      const leftCardW = Math.min(228, Math.max(156, width * 0.25));
      const rightCardW = Math.min(182, Math.max(126, width * 0.19));
      const leftX = 16;
      const rightX = width - rightCardW - 16;
      const cx = width * 0.525;
      const cy = height * 0.5;
      const coreR = Math.min(46, Math.max(36, width * 0.048));

      const leftNodes = curLanes.map((lane, i) => {
        const y = ((i + 0.5) / Math.max(1, curLanes.length)) * (height - 28) + 14;
        return { lane, x: leftX, y, w: leftCardW, h: 42, anchorX: leftX + leftCardW, anchorY: y };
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
        return { rt, x: rightX, y, w: rightCardW, h: 40, anchorX: rightX, anchorY: y };
      });

      const drawFiber = (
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
        ctx.beginPath();
        ctx.moveTo(x0, y0);
        ctx.bezierCurveTo(cx1, cy1, cx2, cy2, x1, y1);
        if (status === "paused") {
          ctx.setLineDash([4, 5]);
        }
        ctx.strokeStyle = color;
        ctx.globalAlpha = dimmed ? 0.13 : status === "active" ? 0.55 : status === "silent" ? 0.24 : 0.34;
        ctx.lineWidth = status === "active" ? 2.4 : status === "warning" ? 2.1 : 1.35;
        ctx.stroke();

        // 流动光点粒子（带柔和光晕）
        if (!reducedMotion && status !== "paused") {
          const speed =
            status === "active"
              ? 0.52
              : status === "warning"
              ? 0.44
              : status === "upcoming"
              ? 0.32
              : status === "silent"
              ? 0.14
              : 0.22;
          const count = status === "active" ? 4 : status === "upcoming" || status === "warning" ? 3 : status === "silent" ? 1 : 2;
          for (let p = 0; p < count; p++) {
            const prog = (tSec * speed + phaseSeed + p / count) % 1;
            const [px, py] = cubicPoint(prog, x0, y0, cx1, cy1, cx2, cy2, x1, y1);
            // 拖尾光晕
            const grad = ctx.createRadialGradient(px, py, 0.5, px, py, status === "active" ? 9 : 6.5);
            grad.addColorStop(0, color);
            grad.addColorStop(1, "rgba(0,0,0,0)");
            ctx.globalAlpha = dimmed ? 0.16 : status === "active" ? 0.92 : status === "silent" ? 0.45 : 0.72;
            ctx.fillStyle = grad;
            ctx.beginPath();
            ctx.arc(px, py, status === "active" ? 8.5 : 6, 0, Math.PI * 2);
            ctx.fill();

            // 粒子亮核
            ctx.globalAlpha = dimmed ? 0.25 : 0.98;
            ctx.fillStyle = pal.isLight ? "#ffffff" : "#f8fafc";
            ctx.beginPath();
            ctx.arc(px, py, status === "active" ? 2.3 : 1.7, 0, Math.PI * 2);
            ctx.fill();
          }
        }
        ctx.restore();
      };

      // 1. 绘制左 -> 中 -> 右的光纤曲线与粒子
      const rightHighlight = new Set<number>();
      leftNodes.forEach((ln, idx) => {
        const col = pal.colors[ln.lane.status] || pal.colors.healthy;
        const isDim = Boolean(focusId && focusId !== ln.lane.id);
        drawFiber(ln.anchorX, ln.anchorY, cx - coreR + 2, cy, col, ln.lane.status, isDim, idx * 0.19);
        const targets = laneToRightIndices(ln.lane);
        targets.forEach((ri, j) => {
          if (!isDim) rightHighlight.add(ri);
          const rn = rightNodes[ri];
          if (rn) {
            drawFiber(cx + coreR - 2, cy, rn.anchorX, rn.anchorY, col, ln.lane.status, isDim, idx * 0.19 + j * 0.11 + 0.35);
          }
        });
      });

      // 2. 绘制中央 Hermes Core 脉冲中枢
      ctx.save();
      const pulse = reducedMotion ? 0.5 : (Math.sin(tSec * 2.6) + 1) * 0.5;
      const haloR = coreR + 10 + pulse * 8;
      const coreColor = activeNow > 0 ? pal.colors.active : pal.colors.healthy;
      const halo = ctx.createRadialGradient(cx, cy, coreR * 0.4, cx, cy, haloR);
      halo.addColorStop(0, coreColor);
      halo.addColorStop(1, "rgba(0,0,0,0)");
      ctx.globalAlpha = pal.isLight ? 0.16 : 0.26;
      ctx.fillStyle = halo;
      ctx.beginPath();
      ctx.arc(cx, cy, haloR, 0, Math.PI * 2);
      ctx.fill();

      // 外旋转虚线轨道
      ctx.globalAlpha = 0.5;
      ctx.strokeStyle = coreColor;
      ctx.lineWidth = 1.25;
      ctx.setLineDash([6, 6]);
      ctx.lineDashOffset = -tSec * 14;
      ctx.beginPath();
      ctx.arc(cx, cy, coreR + 6, 0, Math.PI * 2);
      ctx.stroke();
      ctx.setLineDash([]);

      // 核心圆盘
      ctx.globalAlpha = 1;
      ctx.fillStyle = pal.coreFill;
      ctx.strokeStyle = coreColor;
      ctx.lineWidth = 1.8;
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

      // 3. 绘制左侧 6 条工作线节点卡片
      leftNodes.forEach((n) => {
        const col = pal.colors[n.lane.status] || pal.colors.healthy;
        const isSel = selectedRef.current === n.lane.id;
        const isHov = hoveredRef.current === n.lane.id;
        const isDim = Boolean(focusId && focusId !== n.lane.id);

        ctx.save();
        ctx.globalAlpha = isDim ? 0.45 : 1;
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

        // 标题与任务数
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
        ctx.fillText(`${n.lane.enabledCount}/${n.lane.totalCount} · ${statusTxt}`, rx + 11, ry + 33);

        // 右端连接锚点
        ctx.fillStyle = col;
        ctx.beginPath();
        ctx.arc(n.anchorX, n.anchorY, 3.2, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      });

      // 4. 绘制右侧 5 个投递目标卡片
      rightNodes.forEach((rn, idx) => {
        const lit = !focusId || rightHighlight.has(idx);
        ctx.save();
        ctx.globalAlpha = lit ? 1 : 0.35;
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
        ctx.fillText(rn.rt.sub, rx + 11, ry + 32);

        ctx.fillStyle = pal.colors.healthy;
        ctx.beginPath();
        ctx.arc(rn.anchorX, rn.anchorY, 3, 0, Math.PI * 2);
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
        <span><i style={{ background: "var(--accent)" }} /> 执行中（高速脉冲）</span>
        <span><i style={{ background: "var(--amber)" }} /> 30m 内即将汇报</span>
        <span><i style={{ background: "var(--blue)" }} /> 稳态待命</span>
        <span><i style={{ background: "var(--muted)" }} /> 已巡检正常静默</span>
        <span><i style={{ background: "var(--red)" }} /> 日志超时 / 告警</span>
        <span className="muted-text" style={{ marginLeft: "auto" }}>点击左侧任意工作线可过滤下方明细</span>
      </div>
    </div>
  );
}
