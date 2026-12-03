import { useEffect, useRef } from "react";
import type { ConsoleTheme } from "../lib/theme";

const CW = 8;
const CH = 16;
const MONO = '"Atkinson Hyperlegible Mono", ui-monospace, SFMono-Regular, Menlo, monospace';
const RAMP = [" ", "·", ":", "-", "=", "+", "*", "#", "%", "@"];
const BRAILLE = [" ", "⠁", "⠃", "⠇", "⡇", "⣇", "⣧", "⣷", "⣿", "⣿"];
const SCRAMBLE = "#%*+=?/\\<>{}[]:;";

// Seeded gradient noise for deterministic, organic flowing streams
const PERM = new Uint8Array(512);
(() => {
  const p = Array.from({ length: 256 }, (_, i) => i);
  let s = 2026;
  const rnd = () => {
    s = (s * 16807) % 2147483647;
    return s / 2147483647;
  };
  for (let i = 255; i > 0; i--) {
    const j = Math.floor(rnd() * (i + 1));
    const t = p[i];
    p[i] = p[j];
    p[j] = t;
  }
  for (let i = 0; i < 512; i++) PERM[i] = p[i & 255];
})();

const GX = [1, -1, 1, -1, 1, -1, 0, 0];
const GY = [1, 1, -1, -1, 0, 0, 1, -1];

function noise2d(x: number, y: number): number {
  const X = Math.floor(x);
  const Y = Math.floor(y);
  const xf = x - X;
  const yf = y - Y;
  const xi = X & 255;
  const yi = Y & 255;
  const u = xf * xf * xf * (xf * (xf * 6 - 15) + 10);
  const v = yf * yf * yf * (yf * (yf * 6 - 15) + 10);
  const aa = PERM[PERM[xi] + yi] & 7;
  const ab = PERM[PERM[xi] + yi + 1] & 7;
  const ba = PERM[PERM[xi + 1] + yi] & 7;
  const bb = PERM[PERM[xi + 1] + yi + 1] & 7;
  const n00 = GX[aa] * xf + GY[aa] * yf;
  const n10 = GX[ba] * (xf - 1) + GY[ba] * yf;
  const n01 = GX[ab] * xf + GY[ab] * (yf - 1);
  const n11 = GX[bb] * (xf - 1) + GY[bb] * (yf - 1);
  const a = n00 + u * (n10 - n00);
  const b = n01 + u * (n11 - n01);
  return a + v * (b - a);
}

interface StreamEvent {
  name: string;
  raw: string;
}

const MARKET_EVENTS: StreamEvent[] = [
  { name: "BTC", raw: "BTC · CRYPTO" },
  { name: "NVDA", raw: "NVDA · NASDAQ" },
  { name: "ETH", raw: "ETH · CRYPTO" },
  { name: "SPY", raw: "SPY · S&P500" },
  { name: "SOL", raw: "SOL · CRYPTO" },
  { name: "QQQ", raw: "QQQ · NASDAQ" },
  { name: "ANT", raw: "ANT · NASDAQ" },
  { name: "SKHY", raw: "SKHY · SEMI" },
  { name: "TSLA", raw: "TSLA · NASDAQ" },
  { name: "MSTR", raw: "MSTR · CRYPTO" },
  { name: "TSM", raw: "TSM · NYSE" },
  { name: "HYPE", raw: "HYPE · ONCHAIN" },
  { name: "AAPL", raw: "AAPL · NASDAQ" },
  { name: "MSFT", raw: "MSFT · NASDAQ" },
  { name: "AVGO", raw: "AVGO · SEMI" },
  { name: "COIN", raw: "COIN · NASDAQ" },
  { name: "XRP", raw: "XRP · CRYPTO" },
  { name: "GLD", raw: "GLD · MACRO" },
];

interface Packet {
  lane: number;
  ev: StreamEvent;
  label: string;
  raw: string;
  len: number;
  ls: number;
  x: number;
  speed: number;
  cross: Float32Array;
  guarded: boolean;
  state: "run" | "stutter" | "wait" | "deliver";
  since: number;
  stopAt: number;
  checked: number;
  alpha: number;
}

function buildAtlas(glyphs: string[], tints: string[], dpr: number): HTMLCanvasElement {
  const c = document.createElement("canvas");
  c.width = glyphs.length * CW * dpr;
  c.height = tints.length * CH * dpr;
  const ctx = c.getContext("2d");
  if (!ctx) return c;
  ctx.scale(dpr, dpr);
  ctx.font = `400 13px ${MONO}`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  tints.forEach((tint, r) => {
    ctx.fillStyle = tint;
    glyphs.forEach((g, i) => {
      ctx.fillText(g, i * CW + CW / 2, r * CH + CH / 2 + 1);
    });
  });
  return c;
}

export function WireFieldCanvas({
  heroRef,
  textRef,
  legendRef,
  theme,
}: {
  heroRef: React.RefObject<HTMLElement | null>;
  textRef: React.RefObject<HTMLDivElement | null>;
  legendRef: React.RefObject<HTMLUListElement | null>;
  theme: ConsoleTheme;
}) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const hero = heroRef.current;
    const cv = canvasRef.current;
    if (!hero || !cv) return;
    const ctx = cv.getContext("2d");
    if (!ctx) return;

    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)");

    // Palette tuned to Hallmark Console (graphite) and Cobalt (paper)
    const C =
      theme === "dark"
        ? {
            paper: "#121417",
            ink: "#edf1f7",
            ink2: "#b6c0cf",
            accent: "#7db3f5", // cool instrument blue
            deep: "#e5b857", // amber operator flash at gate
            warn: "#e5b857",
            ok: "#6bd69d",
            g1: "#242932",
            g2: "#303846",
            g3: "#404d63",
            g4: "#586d8f",
          }
        : {
            paper: "#f7f9fc",
            ink: "#151d2e",
            ink2: "#3a465c",
            accent: "#2457d6",
            deep: "#1a3fa6",
            warn: "#b46a16",
            ok: "#15803d",
            g1: "#d5e0f5",
            g2: "#b7c9ec",
            g3: "#8ea9e2",
            g4: "#5c82d8",
          };

    const GLYPHS = [...RAMP.slice(1), ...BRAILLE.slice(1, 9), "┊", "┼", "┬", "┴"];
    const TINTS = [C.g1, C.g2, C.g3, C.g4, C.accent, C.deep];
    const gi = (g: string) => GLYPHS.indexOf(g);
    const RAMP_I = RAMP.map((g) => (g === " " ? -1 : gi(g)));
    const BR_I = BRAILLE.map((g) => (g === " " ? -1 : gi(g)));
    const GATE_I = gi("┊");
    const CROSS_I = gi("┼");
    const CAP_T = gi("┬");
    const CAP_B = gi("┴");
    const TINT_OF = [0, 0, 0, 1, 1, 2, 3, 4, 4, 5];

    let W = 0;
    let H = 0;
    let cols = 0;
    let rows = 0;
    let dpr = 1;
    let sheet: HTMLCanvasElement | null = null;
    let wide = true;
    let CALM = new Float32Array(0);
    let QUIET = new Float32Array(0);
    let YC = new Float32Array(0);
    let SG = new Float32Array(0);
    let AM = new Float32Array(0);
    let gate = 0;
    let nb = 0;
    let yLeft: number[] = [];
    let yGate: number[] = [];
    let laneRow: number[] = [];
    let gTop = 0;
    let gBot = 0;
    const pointer = { x: -1e4, y: -1e4, tx: -1e4, ty: -1e4, k: 0, tk: 0 };
    let packets: Packet[] = [];
    let spawned = 0;
    let last = 0;
    let clock = 37;
    let running = false;
    let visible = true;
    let raf = 0;
    const laneNext: number[] = [];
    const flash: number[] = [];

    function makePacket(
      lane: number,
      ev: StreamEvent,
      x: number,
      opts?: { guarded?: boolean; state?: Packet["state"]; w?: number }
    ): Packet {
      const label = ` ${ev.name} `;
      const raw = ev.raw;
      const len = Math.max(raw.length, label.length + 4);
      const paddedRaw = raw.padEnd(len, " ");
      const ls = Math.max(1, Math.floor((len - label.length) / 2));
      const cross = new Float32Array(len).fill(NaN);
      for (let i = 0; i < len; i++) {
        if (Math.floor(x) + i >= gate) cross[i] = -10;
      }
      spawned += 1;
      return {
        lane,
        ev,
        label,
        raw: paddedRaw,
        len,
        ls,
        x,
        speed: 8.5 + ((spawned * 3) % 5),
        cross,
        guarded: Boolean(opts?.guarded),
        state: opts?.state || "run",
        since: clock - (opts?.w || 0) * 2.4,
        stopAt: 0,
        checked: opts?.state === "wait" ? 1 : 0,
        alpha: 1,
      };
    }

    function seed() {
      packets = [];
      spawned = 0;
      const span = Math.max(10, cols - gate);
      const plan = [
        { lane: 0, ev: 0, x: cols * 0.14 },
        { lane: 0, ev: 5, x: gate + span * 0.38 },
        { lane: 1, ev: 1, x: gate + span * 0.1 },
        { lane: 1, ev: 8, x: cols * 0.28 },
        { lane: 2, ev: 2, x: gate - 14 },
        { lane: 2, ev: 6, x: gate + span * 0.56 },
        { lane: 3, ev: 3, x: cols * 0.2 },
        { lane: 3, ev: 7, x: gate + span * 0.26, guarded: true, state: "wait" as const, w: 0.35 },
        { lane: 4, ev: 4, x: gate - 26 },
        { lane: 4, ev: 9, x: gate + span * 0.46 },
        { lane: 5, ev: 10, x: cols * 0.1 },
        { lane: 5, ev: 11, x: gate + span * 0.2 },
      ];
      plan.forEach((p) => {
        if (p.lane < nb) {
          packets.push(makePacket(p.lane, MARKET_EVENTS[p.ev % MARKET_EVENTS.length], p.x, p));
        }
      });
      for (let i = 0; i < nb; i++) laneNext[i] = clock + 1.0 + i * 1.1;
    }

    function layout() {
      if (!hero || !cv || !ctx) return;
      const r = hero.getBoundingClientRect();
      W = Math.max(320, Math.round(r.width));
      H = Math.max(460, Math.round(r.height));
      wide = W >= 920;
      dpr = Math.min(2, window.devicePixelRatio || 1);
      cv.width = W * dpr;
      cv.height = H * dpr;
      cv.style.width = `${W}px`;
      cv.style.height = `${H}px`;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      cols = Math.ceil(W / CW);
      rows = Math.ceil(H / CH);
      sheet = buildAtlas(GLYPHS, TINTS, dpr);

      // Keep hero typography and controls on calm paper for sharp readability
      const boxes: Array<{ l: number; rt: number; tp: number; b: number }> = [];
      let textBottom = 0;
      const textEl = textRef.current;
      if (textEl) {
        Array.from(textEl.children).forEach((child) => {
          const rc = child.getBoundingClientRect();
          if (!rc.width) return;
          boxes.push({
            l: rc.left - r.left - 24,
            rt: rc.right - r.left + 32,
            tp: rc.top - r.top - 14,
            b: rc.bottom - r.top + 14,
          });
          textBottom = Math.max(textBottom, rc.bottom - r.top);
        });
      }
      const legEl = legendRef.current;
      const lg = legEl && legEl.offsetParent ? legEl.getBoundingClientRect() : null;
      if (lg) {
        boxes.push({
          l: lg.left - r.left - 14,
          rt: lg.right - r.left + 14,
          tp: lg.top - r.top - 12,
          b: lg.bottom - r.top + 12,
        });
      }

      CALM = new Float32Array(cols * rows);
      QUIET = new Float32Array(cols * rows);
      for (let y = 0; y < rows; y++) {
        for (let x = 0; x < cols; x++) {
          const px = x * CW + CW / 2;
          const py = y * CH + CH / 2;
          let m = 0;
          let q = 0;
          for (const bx of boxes) {
            const d = Math.hypot(Math.max(bx.l - px, 0, px - bx.rt), Math.max(bx.tp - py, 0, py - bx.b));
            const k = d <= 0 ? 1 : Math.max(0, 1 - d / 66);
            if (k > m) m = k;
            const kq = d <= 0 ? 1 : Math.max(0, 1 - d / 22);
            if (kq > q) q = kq;
          }
          CALM[y * cols + x] = m * m * (3 - 2 * m);
          QUIET[y * cols + x] = q;
        }
      }

      gate = Math.round((wide ? Math.max(W * 0.54, lg ? lg.left - r.left : W * 0.56) : W * 0.34) / CW);
      nb = wide ? (H > 640 ? 6 : 5) : 4;
      const top = wide ? H * 0.1 : Math.min(H * 0.62, textBottom + 24);
      const bottom = wide ? H * 0.88 : H - 24;
      const spacing = (wide ? (H >= 700 ? 5 : 4) : 3) * CH;
      const mid = wide ? H * 0.47 : (top + bottom) / 2;
      yLeft = [];
      yGate = [];
      laneRow = [];
      for (let i = 0; i < nb; i++) {
        yLeft.push(top + ((bottom - top) * (i + 0.5)) / nb);
        const row = Math.round((mid + (i - (nb - 1) / 2) * spacing) / CH - 0.5);
        laneRow.push(row);
        yGate.push(row * CH + CH / 2);
      }
      gTop = Math.max(2, laneRow[0] - 2);
      gBot = Math.min(rows - 3, laneRow[nb - 1] + 2);
      YC = new Float32Array(nb * cols);
      SG = new Float32Array(nb * cols);
      AM = new Float32Array(nb * cols);
      seed();
    }

    function computeBands(t: number) {
      const k = pointer.k;
      const mx = pointer.x;
      const my = pointer.y;
      const R = 190;
      for (let i = 0; i < nb; i++) {
        for (let c = 0; c < cols; c++) {
          const px = c * CW + CW / 2;
          const j = i * cols + c;
          let yc: number;
          let sg: number;
          let am: number;
          if (c < gate) {
            let s = Math.max(0, Math.min(1, (px - gate * CW * 0.28) / Math.max(1, gate * CW * 0.64)));
            s = s * s * (3 - 2 * s);
            const wave = noise2d((px - t * 26) / 250, i * 3.7 + 0.5) * 110 * (1 - s);
            yc = yLeft[i] + (yGate[i] - yLeft[i]) * s + wave;
            sg = (1 - s) * (24 + 18 * (0.5 + noise2d((px - t * 38) / 180, i * 5.1 + 9))) + s * 9;
            am = Math.min(1, 0.5 + 0.72 * (0.5 + noise2d((px - t * 44) / 150, i * 7.3 + 3)));
            am = am * (1 - s * 0.25) + s * 0.25;
          } else {
            yc = yGate[i];
            sg = 7;
            am = 0.44 + 0.14 * Math.sin((px - t * 68) / 44 + i);
          }
          if (k > 0.01) {
            const dx = px - mx;
            const dy = yc - my;
            const d = Math.hypot(dx, dy);
            if (d < R) {
              const f = (1 - d / R) ** 2 * k;
              yc += (dy >= 0 ? 1 : -1) * f * 44;
              am = Math.min(1, am * (1 + f * 0.7));
            }
          }
          YC[j] = yc;
          SG[j] = sg;
          AM[j] = am;
        }
      }
    }

    const rowAt = (i: number, c: number) =>
      Math.max(1, Math.min(rows - 2, Math.round(YC[i * cols + Math.max(0, Math.min(cols - 1, c))] / CH - 0.5)));

    function spawn(now: number) {
      for (let i = 0; i < nb; i++) {
        if (now < (laneNext[i] || 0)) continue;
        if (packets.some((p) => p.lane === i && p.x < 10)) {
          laneNext[i] = now + 0.6;
          continue;
        }
        const guarded = !packets.some((p) => p.guarded && p.state !== "deliver" && p.x < cols) && spawned % 6 === 2;
        const ev = MARKET_EVENTS[(spawned * 3 + i) % MARKET_EVENTS.length];
        packets.push(makePacket(i, ev, -ev.raw.length - 6, { guarded }));
        laneNext[i] = now + 2.4 + ((spawned * 1.5 + i * 0.8) % 2.8);
      }
    }

    function step(dt: number, now: number) {
      for (const p of packets) {
        if (p.state === "run") {
          p.x += p.speed * dt;
          if (p.guarded && !p.checked && p.x + p.ls >= gate + (cols - gate) * 0.34) {
            p.state = "stutter";
            p.since = now;
            p.stopAt = p.x;
          }
          const tail = p.ls + p.label.length + (p.checked ? 5 : 0) + 2;
          if (p.x + tail >= cols - 2 && !Number.isNaN(p.cross[p.ls])) {
            p.state = "deliver";
            p.since = now;
            p.x = cols - 2 - tail;
          }
        } else if (p.state === "stutter") {
          const e = now - p.since;
          p.x = p.stopAt + (Math.floor(e * 9) % 2 ? -0.5 : 0.4) * (e < 0.65 ? 1 : 0);
          if (e > 0.7) {
            p.state = "wait";
            p.since = now;
            p.x = p.stopAt;
          }
        } else if (p.state === "wait") {
          if (now - p.since > 2.4) {
            p.state = "run";
            p.checked = 1;
            p.speed += 3;
          }
        } else if (p.state === "deliver") {
          p.alpha = Math.max(0, 1 - (now - p.since - 0.85) / 0.6);
        }
        for (let i = 0; i < p.len; i++) {
          if (Number.isNaN(p.cross[i]) && Math.floor(p.x) + i >= gate) {
            p.cross[i] = now;
            flash[p.lane] = now;
          }
        }
      }
      packets = packets.filter((p) => p.alpha > 0);
      spawn(now);
    }

    function caption(s: string, col: number, row: number, align: "center" | "right") {
      if (!ctx || row < 1 || row >= rows - 1) return;
      const len = s.length;
      const start = align === "center" ? col - Math.floor(len / 2) : col - len + 1;
      ctx.globalAlpha = 1;
      ctx.fillStyle = C.paper;
      ctx.fillRect((start - 1) * CW, row * CH, (len + 2) * CW, CH);
      ctx.fillStyle = C.ink2;
      ctx.textAlign = "left";
      for (let i = 0; i < len; i++) {
        ctx.fillText(s[i], (start + i) * CW + 0.5, row * CH + CH / 2 + 1);
      }
    }

    function cellText(ch: string, col: number, row: number, color: string, alpha: number) {
      if (!ctx || col < 0 || col >= cols || row < 0 || row >= rows || alpha <= 0.01) return;
      ctx.globalAlpha = Math.min(1, alpha * 2.5);
      ctx.fillStyle = C.paper;
      ctx.fillRect(col * CW, row * CH, CW, CH);
      ctx.globalAlpha = alpha;
      if (ch !== " ") {
        ctx.fillStyle = color;
        ctx.fillText(ch, col * CW + 0.5, row * CH + CH / 2 + 1);
      }
    }

    function drawPacket(p: Packet, now: number) {
      if (!ctx) return;
      const x0 = Math.floor(p.x);
      const lane = p.lane;
      const head = Math.max(0, Math.min(cols - 1, x0 + p.len - 1));
      const row = p.state === "run" && !Number.isNaN(p.cross[p.len - 1]) ? laneRow[lane] : rowAt(lane, head);
      const enter = Math.max(0, Math.min(1, (x0 + p.len) / (p.len + 4))) ** 2;
      let cm = 0;
      for (let c = Math.max(0, x0 - 2); c < Math.min(cols, x0 + p.len + 2); c++) {
        cm = Math.max(cm, QUIET[row * cols + c] || 0);
      }
      const runA = (1 - cm * 0.92) * enter * p.alpha;
      const fade = (c: number) => (c >= 0 && c < cols ? runA : 0);
      ctx.textAlign = "left";
      const rearCrossed = !Number.isNaN(p.cross[0]);
      const first = x0 + (rearCrossed ? p.ls : 0);
      for (let j = 1; j <= 9; j++) {
        const c = first - j;
        if (c < 0) continue;
        const typedTrail = c >= gate;
        const ch = typedTrail ? (j < 6 ? "─" : "╌") : j < 3 ? "=" : j < 6 ? "-" : "·";
        cellText(ch, c, row, typedTrail ? C.accent : C.g4, (1 - j / 10) * fade(c));
      }
      const pausing = p.state === "stutter" || p.state === "wait";
      for (let i = 0; i < p.len; i++) {
        const c = x0 + i;
        if (c < 0 || c >= cols) continue;
        let ch: string;
        let color: string;
        let wt = 500;
        if (Number.isNaN(p.cross[i])) {
          ch = p.raw[i];
          color = C.accent;
          wt = 400;
        } else if (i < p.ls || i >= p.ls + p.label.length) {
          continue;
        } else if (now - p.cross[i] < 0.28) {
          ch = SCRAMBLE[(Math.floor(now * 30) + i * 3) % SCRAMBLE.length];
          color = C.deep;
        } else {
          ch = p.label[i - p.ls];
          color = pausing ? C.warn : p.checked && p.state !== "deliver" ? C.ok : C.ink;
        }
        ctx.font = `${wt} 13px ${MONO}`;
        cellText(ch, c, row, color, fade(c));
      }
      ctx.font = `500 13px ${MONO}`;
      const end = x0 + p.ls + p.label.length;
      if (p.state === "stutter") {
        " ···".split("").forEach((ch, i) => cellText(ch, end + i, row, C.warn, 1));
      } else if (p.state === "wait") {
        const G = 12;
        const w = Math.round(G * Math.max(0, 1 - (now - p.since) / 2.4));
        ctx.globalAlpha = 1;
        ctx.fillStyle = C.paper;
        ctx.fillRect(end * CW, (row - 1) * CH, (w + 7) * CW, CH * 3);
        " SYNC".split("").forEach((ch, i) => cellText(ch, end + i, row, C.warn, 1));
        for (let i = 0; i < w; i++) cellText("┄", end + 6 + i, row, C.warn, 0.55);
        cellText("┤", end + 6 + w, row, C.warn, 0.9);
      } else if (p.state === "deliver") {
        " ✓".split("").forEach((ch, i) => cellText(ch, end + i, row, C.ok, p.alpha));
      } else if (p.checked) {
        " ·".split("").forEach((ch, i) => cellText(ch, end + i, row, C.ok, 1));
      }
      ctx.globalAlpha = 1;
    }

    function draw(now: number) {
      if (!ctx || !sheet) return;
      ctx.clearRect(0, 0, W, H);
      computeBands(now);
      const k = pointer.k;
      const mx = pointer.x;
      const my = pointer.y;

      for (let y = 1; y < rows - 1; y++) {
        const py = y * CH;
        const cy = py + CH / 2;
        for (let x = 1; x < cols - 1; x++) {
          const ci = y * cols + x;
          const calm = CALM[ci];
          if (x === gate) {
            if (y >= gTop && y <= gBot) {
              const lane = laneRow.indexOf(y);
              const g = y === gTop ? CAP_T : y === gBot ? CAP_B : lane >= 0 ? CROSS_I : GATE_I;
              const isFlashing = lane >= 0 && now - (flash[lane] || -9) < 0.5;
              ctx.globalAlpha = 1;
              ctx.drawImage(sheet, g * CW * dpr, (isFlashing ? 5 : 4) * CH * dpr, CW * dpr, CH * dpr, x * CW, py, CW, CH);
            }
            continue;
          }
          let v = 0;
          for (let i = 0; i < nb; i++) {
            const j = i * cols + x;
            const d = cy - YC[j];
            const sg = SG[j];
            if (d > 3 * sg || d < -3 * sg) continue;
            const b = AM[j] * Math.exp(-(d * d) / (2 * sg * sg));
            if (b > v) v = b;
          }
          v *= 1 - calm * 0.94;
          if (v < 0.09) continue;
          const lv = Math.min(9, 1 + Math.floor(((v - 0.09) / 0.91) * 9));
          let tint = TINT_OF[lv];
          if (k > 0.01) {
            const dx = x * CW - mx;
            const dy = py - my;
            if (dx * dx + dy * dy < 16000 * k) tint = Math.min(5, tint + 1);
          }
          const g = x > gate ? BR_I[lv] : RAMP_I[lv];
          if (g < 0) continue;
          ctx.globalAlpha = (1 - calm * 0.72) * (x < 8 ? (x + 1) / 9 : 1);
          ctx.drawImage(sheet, g * CW * dpr, tint * CH * dpr, CW * dpr, CH * dpr, x * CW, py, CW, CH);
        }
      }
      ctx.globalAlpha = 1;
      ctx.font = `500 13px ${MONO}`;
      ctx.textBaseline = "middle";
      if (wide) {
        caption("CRYPTO × US", gate, gTop - 1, "center");
        caption("LIVE STREAM →", cols - 3, gTop - 1, "right");
      } else {
        caption("MARKETS", gate, gTop - 1, "center");
      }
      for (const p of packets) drawPacket(p, now);
    }

    function frame(ms: number) {
      raf = 0;
      if (!running) return;
      const now = ms / 1000;
      const dt = Math.min(0.1, now - (last || now));
      if (dt >= 1 / 30 || !last) {
        last = now;
        clock += dt;
        pointer.k += (pointer.tk - pointer.k) * 0.12;
        pointer.x += (pointer.tx - pointer.x) * 0.18;
        pointer.y += (pointer.ty - pointer.y) * 0.18;
        step(dt, clock);
        draw(clock);
      }
      raf = requestAnimationFrame(frame);
    }

    function start() {
      if (running || reduce.matches || !visible) return;
      running = true;
      last = 0;
      raf = requestAnimationFrame(frame);
    }
    function stop() {
      running = false;
      if (raf) cancelAnimationFrame(raf);
      raf = 0;
    }
    function drawStill() {
      stop();
      clock = 37;
      seed();
      packets.forEach((p) => {
        for (let i = 0; i < p.len; i++) if (!Number.isNaN(p.cross[i])) p.cross[i] = -10;
      });
      draw(clock);
    }

    const onPointerMove = (e: PointerEvent) => {
      const r = cv.getBoundingClientRect();
      pointer.tx = e.clientX - r.left;
      pointer.ty = e.clientY - r.top;
      pointer.tk = 1;
      if (pointer.x < -1000) {
        pointer.x = pointer.tx;
        pointer.y = pointer.ty;
      }
    };
    const onPointerLeave = () => {
      pointer.tk = 0;
    };

    hero.addEventListener("pointermove", onPointerMove, { passive: true });
    hero.addEventListener("pointerleave", onPointerLeave);

    const io = new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      if (visible) start();
      else stop();
    });
    io.observe(hero);

    let rz = 0;
    const ro = new ResizeObserver(() => {
      cancelAnimationFrame(rz);
      rz = requestAnimationFrame(() => {
        layout();
        if (reduce.matches || !running) drawStill();
      });
    });
    ro.observe(hero);

    layout();
    if (reduce.matches) drawStill();
    else {
      draw(clock);
      start();
    }

    return () => {
      stop();
      cancelAnimationFrame(rz);
      hero.removeEventListener("pointermove", onPointerMove);
      hero.removeEventListener("pointerleave", onPointerLeave);
      io.disconnect();
      ro.disconnect();
    };
  }, [heroRef, textRef, legendRef, theme]);

  return <canvas ref={canvasRef} className="landing-field" aria-hidden="true" />;
}

export function WireDividerCanvas({ theme }: { theme: ConsoleTheme }) {
  const ref = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const cv = ref.current;
    if (!cv) return;
    const ctx = cv.getContext("2d");
    if (!ctx) return;

    const colors =
      theme === "dark"
        ? ["#242932", "#384356", "#586d8f", "#7db3f5", "#e5b857"]
        : ["#d5e0f5", "#a9c0ea", "#6c91dc", "#2457d6", "#1a3fa6"];

    let W = 0;
    let cols = 0;
    let dpr = 1;
    let raf = 0;
    let visible = true;
    let last = 0;
    let t = 0;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)");

    function resize() {
      if (!cv || !ctx) return;
      W = Math.max(300, cv.parentElement?.clientWidth || window.innerWidth);
      dpr = Math.min(2, window.devicePixelRatio || 1);
      cv.width = W * dpr;
      cv.height = CH * dpr;
      cv.style.width = `${W}px`;
      cv.style.height = `${CH}px`;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.font = `400 13px ${MONO}`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      cols = Math.ceil(W / CW);
    }

    function drawFrame(nowSec: number) {
      if (!ctx) return;
      ctx.clearRect(0, 0, W, CH);
      const mid = Math.floor(cols * 0.54);
      for (let x = 0; x < cols; x++) {
        if (x === mid) {
          ctx.fillStyle = colors[4];
          ctx.fillText("┼", x * CW + CW / 2, CH / 2 + 1);
          continue;
        }
        const wave = 0.5 + 0.5 * Math.sin((x - nowSec * 14) / 6.5) * Math.cos((x + nowSec * 5) / 17);
        const lv = Math.max(1, Math.min(8, Math.floor(wave * 9)));
        const ch = x > mid ? BRAILLE[lv] : RAMP[lv];
        ctx.fillStyle = colors[Math.min(3, Math.floor((lv / 9) * 4))];
        ctx.fillText(ch, x * CW + CW / 2, CH / 2 + 1);
      }
    }

    function loop(ms: number) {
      if (!visible) return;
      const s = ms / 1000;
      const dt = Math.min(0.1, s - (last || s));
      if (dt >= 1 / 24 || !last) {
        last = s;
        t += dt;
        drawFrame(t);
      }
      raf = requestAnimationFrame(loop);
    }

    resize();
    drawFrame(12);

    const io = new IntersectionObserver(([e]) => {
      visible = e.isIntersecting;
      if (visible && !reduce.matches) {
        last = 0;
        raf = requestAnimationFrame(loop);
      } else {
        cancelAnimationFrame(raf);
      }
    });
    io.observe(cv);

    const ro = new ResizeObserver(() => {
      resize();
      drawFrame(t);
    });
    if (cv.parentElement) ro.observe(cv.parentElement);

    return () => {
      cancelAnimationFrame(raf);
      io.disconnect();
      ro.disconnect();
    };
  }, [theme]);

  return (
    <div className="wire-divider" aria-hidden="true">
      <canvas ref={ref} style={{ display: "block" }} />
    </div>
  );
}
