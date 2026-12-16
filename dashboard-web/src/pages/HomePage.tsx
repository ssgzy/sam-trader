import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import type { EChartsOption } from "echarts";
import { ArrowRight, Moon, Search, ShieldCheck, Sun } from "lucide-react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice, formatRelative, formatSignedUsd, formatUsd, scoreTone } from "../lib/format";
import { ALL_NAV_ITEMS } from "../navigation";
import { EChartBox } from "../components/EChartBox";
import { ProgressBar, RefreshButton, Sparkline, StatusChip } from "../components/Ui";
import type { ConsoleTheme } from "../lib/theme";
import type {
  DryRunPortfolioData,
  EquitiesData,
  OpportunitiesData,
  ResearchEnvelope,
  ResearchStatusData,
  SmartMoneyEnvelope,
  SmartMoneyHealthData,
  SmartMoneyOverviewData,
  StrategyStatusPayload,
  SystemStatusPayload,
  TimetableData,
} from "../types/api";

const HERO_QUICK_SYMS = ["BTC", "ETH", "SPY", "QQQ", "NVDA", "ANT", "SKHY", "MSTR"] as const;
const TAPE_SYMS = ["BTC", "ETH", "SOL", "SPY", "QQQ", "NVDA", "ANT", "SKHY", "MSTR", "GLD"] as const;
const CRYPTO_SET = new Set(["BTC", "ETH", "SOL", "XRP", "DOGE", "HYPE", "SUI", "AVAX", "LINK", "BNB", "ADA"]);

export function HomePage({
  theme,
  onToggleTheme,
  onOpenCommand,
}: {
  theme: ConsoleTheme;
  onToggleTheme: () => void;
  onOpenCommand: () => void;
}) {
  const [heroSym, setHeroSym] = useState<string>("BTC");
  const [heroTf, setHeroTf] = useState<"1H" | "1D">("1D");
  const [railTab, setRailTab] = useState<"us" | "crypto" | "whales">("us");

  const sys = useApi<SystemStatusPayload>("/api/system/status", 30000);
  const sm = useApi<SmartMoneyEnvelope<SmartMoneyOverviewData>>("/api/smart-money/overview", 30000);
  const smHealth = useApi<SmartMoneyEnvelope<SmartMoneyHealthData>>("/api/smart-money/health", 30000);
  const eqRes = useApi<SmartMoneyEnvelope<EquitiesData>>("/api/smart-money/equities", 60000);
  const oppRes = useApi<SmartMoneyEnvelope<OpportunitiesData>>("/api/smart-money/opportunities", 60000);
  const ttRes = useApi<SmartMoneyEnvelope<TimetableData>>("/api/smart-money/timetable", 60000);
  const pfRes = useApi<SmartMoneyEnvelope<DryRunPortfolioData>>("/api/smart-money/dryrun-portfolio", 60000);
  const researchRes = useApi<ResearchEnvelope<ResearchStatusData>>("/api/research/status", 60000);
  const stratRes = useApi<StrategyStatusPayload>("/api/strategy/status", 60000);

  const smData = sm.data?.data;
  const eqData = eqRes.data?.data;
  const oppData = oppRes.data?.data;
  const ttData = ttRes.data?.data;
  const pfData = pfRes.data?.data;
  const resData = researchRes.data?.data;

  const eqBySym = useMemo(() => {
    const map = new Map<string, EquitiesData["items"][number]>();
    (eqData?.items || []).forEach((item) => map.set(item.symbol, item));
    return map;
  }, [eqData]);

  const coinBySym = useMemo(() => {
    const map = new Map<string, OpportunitiesData["coins"][number]>();
    (oppData?.coins || []).forEach((item) => map.set(item.symbol, item));
    return map;
  }, [oppData]);

  const tickerItems = useMemo(() => {
    return TAPE_SYMS.map((sym) => {
      const isCrypto = CRYPTO_SET.has(sym);
      if (isCrypto) {
        const c = coinBySym.get(sym);
        const daily = ttData?.priceOverlayDaily?.[sym] || [];
        const fallbackPx = daily.length ? daily[daily.length - 1][1] : null;
        const fallbackChg =
          daily.length >= 2 && daily[daily.length - 2][1] > 0
            ? ((daily[daily.length - 1][1] / daily[daily.length - 2][1]) - 1) * 100
            : null;
        return {
          sym,
          market: "crypto" as const,
          currency: "USD",
          price: c?.price ?? fallbackPx,
          changePct: c?.changeWindowPct ?? fallbackChg,
        };
      }
      const eq = eqBySym.get(sym);
      return {
        sym,
        market: "us" as const,
        currency: eq?.currency || "USD",
        price: eq?.price ?? null,
        changePct: eq?.change1dPct ?? null,
      };
    });
  }, [coinBySym, eqBySym, ttData]);

  const heroMeta = useMemo(() => {
    const isCrypto = CRYPTO_SET.has(heroSym);
    if (isCrypto) {
      const c = coinBySym.get(heroSym);
      const daily = ttData?.priceOverlayDaily?.[heroSym] || [];
      const hourly = ttData?.priceOverlay?.[heroSym] || [];
      const lastPx = c?.price ?? (hourly.length ? hourly[hourly.length - 1][1] : daily.length ? daily[daily.length - 1][1] : null);
      const chg =
        c?.changeWindowPct ??
        (daily.length >= 2 && daily[daily.length - 2][1] > 0
          ? ((daily[daily.length - 1][1] / daily[daily.length - 2][1]) - 1) * 100
          : null);
      return {
        sym: heroSym,
        name: `${heroSym} / USDT · Crypto`,
        market: "crypto" as const,
        currency: "USD",
        price: lastPx,
        changePct: chg,
        subMetricLabel: c?.score ? `六维评分 ${c.score.total.toFixed(1)} (${c.score.verdict})` : "Binance / CoinGlass",
        exchange: "CRYPTO · BINANCE",
        asOf: ttData?.nowIso || sm.data?.asOf || null,
        scanLink: `/market-scan?tab=crypto&symbol=${encodeURIComponent(heroSym)}`,
        ttLink: `/timetable?symbol=${encodeURIComponent(heroSym)}`,
      };
    }
    const eq = eqBySym.get(heroSym);
    return {
      sym: heroSym,
      name: eq ? `${eq.symbol} · ${eq.name}` : heroSym,
      market: "us" as const,
      currency: eq?.currency || "USD",
      price: eq?.price ?? null,
      changePct: eq?.change1dPct ?? null,
      subMetricLabel: eq
        ? `${eq.groupLabel} · RSI14 ${eq.rsi14?.toFixed(1) ?? "—"} · BTC相关 ${eq.corrBtc30d?.toFixed(2) ?? "—"}`
        : "US Equities",
      exchange: eq ? `${eq.exchange} · ${eq.currency}` : "US · USD",
      asOf: eq?.asOfDate || eqData?.updatedAt || null,
      scanLink: `/market-scan?tab=us&symbol=${encodeURIComponent(heroSym)}`,
      ttLink: `/timetable?symbol=${encodeURIComponent(heroSym)}`,
    };
  }, [heroSym, coinBySym, eqBySym, ttData, eqData, sm.data]);

  const chartAxisColor = theme === "dark" ? "#9aa1ad" : "#5a6475";
  const chartSplitColor = theme === "dark" ? "rgba(255,255,255,0.08)" : "rgba(20,30,50,0.09)";
  const chartLinePrimary = theme === "dark" ? "#84b6f4" : "#2563eb";
  const chartLineSma20 = theme === "dark" ? "#e5b857" : "#b46a16";
  const chartLineSma50 = theme === "dark" ? "#6ed69f" : "#15803d";

  const heroChartOption: EChartsOption = useMemo(() => {
    const hourly = ttData?.priceOverlay?.[heroSym] || [];
    const dailyOverlay = ttData?.priceOverlayDaily?.[heroSym] || [];
    const eqSeries = eqData?.seriesBySymbol?.[heroSym]?.bars || [];

    const useHourly = heroTf === "1H" && hourly.length >= 6;
    if (useHourly) {
      const sliced = hourly.slice(-240);
      const labels = sliced.map(([ts]) => {
        const d = new Date(ts * 1000);
        return `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:00`;
      });
      const values = sliced.map(([, px]) => px);
      return {
        animation: false,
        tooltip: { trigger: "axis" },
        grid: { left: 56, right: 16, top: 18, bottom: 26 },
        xAxis: { type: "category", data: labels, axisLabel: { color: chartAxisColor, fontSize: 10, fontFamily: "Atkinson Hyperlegible Mono, monospace" }, axisLine: { lineStyle: { color: chartSplitColor } } },
        yAxis: { type: "value", scale: true, axisLabel: { color: chartAxisColor, fontSize: 10, fontFamily: "Atkinson Hyperlegible Mono, monospace" }, splitLine: { lineStyle: { color: chartSplitColor } } },
        series: [
          {
            name: `${heroSym} (1H)`,
            type: "line",
            showSymbol: false,
            data: values,
            lineStyle: { color: chartLinePrimary, width: 2 },
            areaStyle: { color: theme === "dark" ? "rgba(132, 182, 244, 0.10)" : "rgba(37, 99, 235, 0.08)" },
          },
        ],
      };
    }

    if (eqSeries.length > 0) {
      return {
        animation: false,
        tooltip: { trigger: "axis" },
        legend: { data: ["收盘价", "SMA20", "SMA50"], top: 0, right: 8, textStyle: { color: chartAxisColor, fontSize: 11 } },
        grid: { left: 56, right: 16, top: 28, bottom: 26 },
        xAxis: { type: "category", data: eqSeries.map((b) => b.date.slice(5)), axisLabel: { color: chartAxisColor, fontSize: 10, fontFamily: "Atkinson Hyperlegible Mono, monospace" }, axisLine: { lineStyle: { color: chartSplitColor } } },
        yAxis: { type: "value", scale: true, axisLabel: { color: chartAxisColor, fontSize: 10, fontFamily: "Atkinson Hyperlegible Mono, monospace" }, splitLine: { lineStyle: { color: chartSplitColor } } },
        series: [
          {
            name: "收盘价",
            type: "line",
            showSymbol: false,
            data: eqSeries.map((b) => b.close),
            lineStyle: { color: chartLinePrimary, width: 2 },
            areaStyle: { color: theme === "dark" ? "rgba(132, 182, 244, 0.10)" : "rgba(37, 99, 235, 0.08)" },
          },
          { name: "SMA20", type: "line", showSymbol: false, data: eqSeries.map((b) => b.sma20), lineStyle: { color: chartLineSma20, width: 1.3, type: "dashed" } },
          { name: "SMA50", type: "line", showSymbol: false, data: eqSeries.map((b) => b.sma50), lineStyle: { color: chartLineSma50, width: 1.3, type: "dotted" } },
        ],
      };
    }

    const slicedD = dailyOverlay.slice(-90);
    const labels = slicedD.map(([ts]) => new Date(ts * 1000).toISOString().slice(5, 10));
    const vals = slicedD.map(([, px]) => px);
    const sma20 = vals.map((_, i) => (i >= 19 ? +(vals.slice(i - 19, i + 1).reduce((a, b) => a + b, 0) / 20).toFixed(2) : null));
    return {
      animation: false,
      tooltip: { trigger: "axis" },
      legend: { data: [`${heroSym} 1D`, "SMA20"], top: 0, right: 8, textStyle: { color: chartAxisColor, fontSize: 11 } },
      grid: { left: 56, right: 16, top: 28, bottom: 26 },
      xAxis: { type: "category", data: labels, axisLabel: { color: chartAxisColor, fontSize: 10, fontFamily: "Atkinson Hyperlegible Mono, monospace" }, axisLine: { lineStyle: { color: chartSplitColor } } },
      yAxis: { type: "value", scale: true, axisLabel: { color: chartAxisColor, fontSize: 10, fontFamily: "Atkinson Hyperlegible Mono, monospace" }, splitLine: { lineStyle: { color: chartSplitColor } } },
      series: [
        {
          name: `${heroSym} 1D`,
          type: "line",
          showSymbol: false,
          data: vals,
          lineStyle: { color: chartLinePrimary, width: 2 },
          areaStyle: { color: theme === "dark" ? "rgba(132, 182, 244, 0.10)" : "rgba(37, 99, 235, 0.08)" },
        },
        { name: "SMA20", type: "line", showSymbol: false, data: sma20, lineStyle: { color: chartLineSma20, width: 1.3, type: "dashed" } },
      ],
    };
  }, [ttData, eqData, heroSym, heroTf, chartAxisColor, chartSplitColor, chartLinePrimary, chartLineSma20, chartLineSma50, theme]);

  const auditTrailEntries = useMemo(() => {
    const upcoming = (ttData?.upcomingHighlights || []).slice(0, 3).map((u) => ({
      id: `up:${u.eventId}`,
      isFuture: true,
      isUrgent: u.severity === "critical",
      timeLabel: u.hoursAway <= 0 ? "NOW" : u.hoursAway < 48 ? `T-${u.hoursAway.toFixed(0)}h` : `T-${(u.hoursAway / 24).toFixed(1)}d`,
      source: u.category,
      title: u.title,
      symbols: u.symbols.slice(0, 3),
    }));
    const past = (smData?.timeline || []).slice(0, 5).map((ev) => ({
      id: `ev:${ev.eventId}`,
      isFuture: false,
      isUrgent: ev.severity === "critical",
      timeLabel: formatRelative(ev.occurredAt),
      source: ev.sourceName,
      title: ev.title,
      symbols: ev.symbols.slice(0, 3),
    }));
    return [...upcoming, ...past];
  }, [ttData, smData]);

  const piOnline = Boolean(sys.data && sys.data.node.status === "online");
  const smHealthy = smHealth.data?.data?.overall === "healthy" && !smHealth.data.stale;
  const beaconTone = piOnline && smHealthy ? "" : piOnline || smHealthy ? "warn" : "error";

  const refreshAll = () => {
    sys.refresh();
    sm.refresh();
    smHealth.refresh();
    eqRes.refresh();
    oppRes.refresh();
    ttRes.refresh();
    pfRes.refresh();
    researchRes.refresh();
    stratRes.refresh();
  };

  const workspaceModules = useMemo(() => ALL_NAV_ITEMS.filter((n) => n.id !== "home" && n.id !== "console"), []);
  const btcCorrLeaders = useMemo(() => {
    return [...(eqData?.items || [])]
      .filter((i) => i.corrBtc30d !== null)
      .sort((a, b) => Math.abs(b.corrBtc30d || 0) - Math.abs(a.corrBtc30d || 0))
      .slice(0, 4);
  }, [eqData]);

  return (
    <div className="home-shell">
      {/* Top Hallmark Console 3-Part Bar + Cobalt Search Jump Field */}
      <header className="home-header">
        <div className="home-wrap">
          <div className="console-bar">
            <div className="console-bar__part">
              <Link className="brand" to="/">
                <span className="brand-mark">S</span>
                <span>
                  <strong>Sam Trader</strong>
                  <small>CONSOLE DECK · /console</small>
                </span>
              </Link>
              <Link className="button" style={{ minHeight: 28, padding: "0 9px", fontSize: 11.5 }} to="/">
                ← 项目主页
              </Link>
            </div>

            <div className="console-bar__part console-bar__center">
              <button
                type="button"
                className="jump-trigger cut-bevel"
                onClick={onOpenCommand}
                aria-label="打开全局命令与标的快搜"
              >
                <Search size={14} />
                <span>快搜模块或标的（ANT / SKHY / BTC / TT）…</span>
                <span className="jump-trigger__keys">
                  <kbd className="kbd-cap">⌘</kbd>
                  <kbd className="kbd-cap">K</kbd>
                </span>
              </button>
            </div>

            <div className="console-bar__part console-bar__right">
              <div className="sync-indicator" style={{ borderRight: 0, paddingRight: 4 }}>
                <span className={`status-beacon ${beaconTone}`} />
                <div>
                  <strong>
                    {piOnline ? `PI ${sys.data?.node.health}/100` : "PI CHECK"} · {smHealthy ? "SM LIVE" : "SM CHECK"}
                  </strong>
                  <small>{sm.data?.asOf ? `AS OF ${formatLocalTime(sm.data.asOf).slice(5)}` : "CONNECTING…"}</small>
                </div>
              </div>
              <RefreshButton
                className="theme-toggle"
                onRefresh={refreshAll}
                loading={sys.loading || sm.loading || smHealth.loading || eqRes.loading || oppRes.loading || ttRes.loading}
                iconSize={13}
                title="刷新全部实时数据"
              />
              <button className="theme-toggle" onClick={onToggleTheme} aria-label="切换明暗色彩方案">
                {theme === "dark" ? <Sun size={13} /> : <Moon size={13} />}
                <span>{theme === "dark" ? "PAPER" : "GRAPHITE"}</span>
              </button>
              <Link className="button primary" to="/overview">
                进入工作台 <ArrowRight size={13} />
              </Link>
            </div>
          </div>

          {/* Bloomberg Live Dual-Market Ticker Strip */}
          <nav className="ticker-tape" aria-label="双市场核心行情条">
            {tickerItems.map((t) => (
              <button
                key={t.sym}
                type="button"
                className={`ticker-item ${heroSym === t.sym ? "active" : ""}`}
                onClick={() => setHeroSym(t.sym)}
              >
                <span className="ticker-item__sym">{t.sym}</span>
                <span className="ticker-item__px">{formatPrice(t.price, t.currency)}</span>
                <span className={`ticker-item__chg ${(t.changePct ?? 0) >= 0 ? "positive" : "negative"}`}>
                  {formatPct(t.changePct)}
                </span>
              </button>
            ))}
          </nav>
        </div>
      </header>

      {/* Main Content */}
      <main className="home-main">
        {/* Section 1: Hero Stage — TradingView Interactive Chart + Coinbase Advanced Watchlist Rail */}
        <section className="home-wrap" aria-label="双市场交互主舞台与自选观察列表">
          <div className="panels home-stage">
            {/* Left: Lead Reading + TradingView-style Multi-Asset Chart */}
            <div className="stage-chart-pane">
              <div className="stage-head">
                <div>
                  <span className="eyebrow">
                    {heroMeta.exchange} · {heroMeta.subMetricLabel}
                  </span>
                  <h1 style={{ margin: "4px 0 0", fontSize: 20 }}>{heroMeta.name}</h1>
                  <div className="stage-reading-meta">
                    <span className="reading-lg">{formatPrice(heroMeta.price, heroMeta.currency)}</span>
                    <span
                      className={`mono ${(heroMeta.changePct ?? 0) >= 0 ? "positive" : "negative"}`}
                      style={{ fontSize: 16, fontWeight: 500 }}
                    >
                      {formatPct(heroMeta.changePct)}
                    </span>
                    <span className="mono muted-text" style={{ fontSize: 11.5 }}>
                      {heroMeta.asOf ? `观测 ${String(heroMeta.asOf).slice(0, 16).replace("T", " ")}` : ""}
                    </span>
                  </div>
                </div>

                <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 8 }}>
                  <div className="stage-symbol-pills">
                    {HERO_QUICK_SYMS.map((s) => (
                      <button
                        key={s}
                        type="button"
                        className={`button ${heroSym === s ? "amber-active" : ""}`}
                        style={{ minHeight: 28, padding: "0 9px", fontSize: 11.5 }}
                        onClick={() => setHeroSym(s)}
                      >
                        {s}
                      </button>
                    ))}
                  </div>
                  <div style={{ display: "flex", gap: 6 }}>
                    <button
                      type="button"
                      className={`button ${heroTf === "1H" ? "active" : ""}`}
                      style={{ minHeight: 28, padding: "0 10px", fontSize: 11 }}
                      onClick={() => setHeroTf("1H")}
                    >
                      1H 曲线
                    </button>
                    <button
                      type="button"
                      className={`button ${heroTf === "1D" ? "active" : ""}`}
                      style={{ minHeight: 28, padding: "0 10px", fontSize: 11 }}
                      onClick={() => setHeroTf("1D")}
                    >
                      1D + SMA
                    </button>
                  </div>
                </div>
              </div>

              <div className="stage-chart-box">
                <EChartBox option={heroChartOption} height={272} />
              </div>

              <div className="stage-foot">
                <div className="tag-row">
                  <span className="tag">美股 26 标的</span>
                  <span className="tag">HL 5 巨鲸 + WS 逐笔</span>
                  <span className="tag">6M 历史 + 45D 未来时域</span>
                </div>
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  <Link className="button" to={heroMeta.scanLink}>
                    深度扫描 {heroSym} →
                  </Link>
                  <Link className="button primary" to={heroMeta.ttLink}>
                    在 Timetable 复盘事件 →
                  </Link>
                </div>
              </div>
            </div>

            {/* Right: Coinbase Advanced Watchlist / Smart Money / Whale Consensus Rail */}
            <div className="stage-rail">
              <div className="stage-rail__tabs" role="tablist">
                <button
                  type="button"
                  role="tab"
                  aria-selected={railTab === "us"}
                  className={`stage-rail__tab ${railTab === "us" ? "active" : ""}`}
                  onClick={() => setRailTab("us")}
                >
                  美股自选 ({eqData?.items.length ?? 26})
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={railTab === "crypto"}
                  className={`stage-rail__tab ${railTab === "crypto" ? "active" : ""}`}
                  onClick={() => setRailTab("crypto")}
                >
                  加密六维 ({oppData?.coins.length ?? 0})
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={railTab === "whales"}
                  className={`stage-rail__tab ${railTab === "whales" ? "active" : ""}`}
                  onClick={() => setRailTab("whales")}
                >
                  巨鲸共振 ({smData?.whaleSummary.topConsensus.length ?? 0})
                </button>
              </div>

              <div className="stage-rail__list">
                {railTab === "us" &&
                  (eqData?.items || []).map((eq) => (
                    <button
                      key={eq.symbol}
                      type="button"
                      className={`rail-row ${heroSym === eq.symbol ? "active" : ""}`}
                      onClick={() => setHeroSym(eq.symbol)}
                    >
                      <div style={{ minWidth: 0 }}>
                        <strong style={{ fontSize: 13 }}>{eq.symbol}</strong>
                        <span className="rail-row__name">{eq.name}</span>
                      </div>
                      <div className="right mono">
                        <div>{formatPrice(eq.price, eq.currency)}</div>
                        <small className={(eq.change1dPct ?? 0) >= 0 ? "positive" : "negative"}>
                          {formatPct(eq.change1dPct)}
                        </small>
                      </div>
                      <div className="right mono" style={{ minWidth: 56 }}>
                        <span className="tag" title="30日与BTC相关系数">
                          ρ {eq.corrBtc30d !== null ? eq.corrBtc30d.toFixed(2) : "—"}
                        </span>
                      </div>
                    </button>
                  ))}

                {railTab === "crypto" &&
                  (oppData?.coins || []).slice(0, 20).map((c) => (
                    <button
                      key={c.symbol}
                      type="button"
                      className={`rail-row ${heroSym === c.symbol ? "active" : ""}`}
                      onClick={() => setHeroSym(c.symbol)}
                    >
                      <div style={{ minWidth: 0 }}>
                        <strong style={{ fontSize: 13 }}>{c.symbol}</strong>
                        <span className="rail-row__name">
                          {c.score ? `${c.score.direction.toUpperCase()} · ${c.score.verdict}` : "衍生品监控"}
                        </span>
                      </div>
                      <div className="right mono">
                        <div>{formatPrice(c.price)}</div>
                        <small className={(c.changeWindowPct ?? 0) >= 0 ? "positive" : "negative"}>
                          {formatPct(c.changeWindowPct)}
                        </small>
                      </div>
                      <div className="right">
                        <StatusChip
                          text={c.score ? `${c.score.total.toFixed(0)}分` : "—"}
                          tone={scoreTone(c.score?.total)}
                        />
                      </div>
                    </button>
                  ))}

                {railTab === "whales" &&
                  (smData?.whaleSummary.topConsensus || []).map((w) => (
                    <button
                      key={w.coin}
                      type="button"
                      className={`rail-row ${heroSym === w.coin ? "active" : ""}`}
                      onClick={() => setHeroSym(w.coin)}
                    >
                      <div style={{ minWidth: 0 }}>
                        <strong style={{ fontSize: 13 }}>{w.coin}</strong>
                        <span className="rail-row__name mono">
                          多 {w.longCount} ({formatUsd(w.longNotionalUsd, true)}) / 空 {w.shortCount} ({formatUsd(w.shortNotionalUsd, true)})
                        </span>
                      </div>
                      <div className="right mono">
                        <span className={w.netNotionalUsd >= 0 ? "positive" : "negative"}>
                          {formatSignedUsd(w.netNotionalUsd, true)}
                        </span>
                      </div>
                      <div className="right">
                        <StatusChip
                          text={w.bias === "long" ? "偏多" : w.bias === "short" ? "偏空" : "分歧"}
                          tone={w.bias === "long" ? "good" : w.bias === "short" ? "bad" : "warn"}
                        />
                      </div>
                    </button>
                  ))}
              </div>
            </div>
          </div>
        </section>

        {/* Section 2: Middle 3-Col Hairline Bento (Audit Trail + US Sector Breadth + Whale & Tape Snapshot) */}
        <section className="home-wrap" aria-label="实时情报审计流、美股广度与巨鲸态势">
          <div className="panels home-bento">
            {/* Col 1: Hallmark Console Audit Trail */}
            <div className="bento-cell">
              <div className="bento-cell__head">
                <div>
                  <span className="eyebrow">CONSOLE AUDIT TRAIL · 过去与未来催化</span>
                  <h3>实时情报与宏观日程流</h3>
                </div>
                <Link className="button" style={{ minHeight: 28, padding: "0 9px", fontSize: 11.5 }} to="/timetable">
                  时间轴 →
                </Link>
              </div>

              <ol className="audit-trail">
                {auditTrailEntries.map((entry) => (
                  <li
                    key={entry.id}
                    className={`audit-trail__item ${entry.isFuture ? "is-future" : ""} ${entry.isUrgent ? "is-urgent" : ""}`}
                  >
                    <div className="audit-trail__meta">
                      <span className={`mono ${entry.isFuture ? "warning-text" : "cool-text"}`}>{entry.timeLabel}</span>
                      <span className="muted-text">· {entry.source}</span>
                      {entry.symbols.map((s) => (
                        <span className="tag" key={s} style={{ padding: "0 5px", fontSize: 10 }}>
                          {s}
                        </span>
                      ))}
                    </div>
                    <div className="audit-trail__title">{entry.title}</div>
                  </li>
                ))}
              </ol>
            </div>

            {/* Col 2: US Equities 4-Sector Breadth & BTC Correlation */}
            <div className="bento-cell">
              <div className="bento-cell__head">
                <div>
                  <span className="eyebrow">US EQUITIES · 26 CORE TICKERS</span>
                  <h3>美股板块广度 &amp; BTC 相关性</h3>
                </div>
                <Link className="button" style={{ minHeight: 28, padding: "0 9px", fontSize: 11.5 }} to="/market-scan?tab=us">
                  美股扫描 →
                </Link>
              </div>

              <div className="kv-list">
                {(eqData?.groups || []).map((g) => {
                  const advPct = g.count ? (g.advancing / g.count) * 100 : 0;
                  return (
                    <div key={g.id} style={{ display: "grid", gap: 5, padding: "8px 10px", border: "1px solid var(--line)", borderRadius: 6, background: "var(--surface-3)" }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                        <strong style={{ fontSize: 12.5 }}>{g.label}</strong>
                        <span className={`mono ${(g.avg1dPct ?? 0) >= 0 ? "positive" : "negative"}`} style={{ fontSize: 12 }}>
                          {formatPct(g.avg1dPct)}
                        </span>
                      </div>
                      <ProgressBar value={advPct} tone={advPct >= 50 ? "" : "red"} />
                      <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11 }} className="muted-text mono">
                        <span>{g.advancing}↑ / {g.declining}↓ ({g.count})</span>
                        <span>领涨 {g.topSymbol || "—"}</span>
                      </div>
                    </div>
                  );
                })}
              </div>

              <div style={{ paddingTop: 8, borderTop: "1px solid var(--line)" }}>
                <span className="eyebrow">30D 与 BTC 高相关美股</span>
                <div className="tag-row" style={{ marginTop: 6 }}>
                  {btcCorrLeaders.map((item) => (
                    <button
                      key={item.symbol}
                      type="button"
                      className="tag"
                      style={{ cursor: "pointer" }}
                      onClick={() => setHeroSym(item.symbol)}
                    >
                      {item.symbol} ρ={item.corrBtc30d?.toFixed(2)}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {/* Col 3: Smart Money Whales & Signal Summary */}
            <div className="bento-cell">
              <div className="bento-cell__head">
                <div>
                  <span className="eyebrow">SMART MONEY · HYPERLIQUID &amp; COINGLASS</span>
                  <h3>链上巨鲸与高分机会</h3>
                </div>
                <Link className="button" style={{ minHeight: 28, padding: "0 9px", fontSize: 11.5 }} to="/whales">
                  巨鲸监控 →
                </Link>
              </div>

              <div className="kv-list">
                <div className="kv-row">
                  <span>跟踪巨鲸总权益</span>
                  <strong className="mono cool-text" style={{ fontSize: 14 }}>
                    {smData ? formatUsd(smData.whaleSummary.totalAccountValueUsd, true) : "—"}
                  </strong>
                </div>
                <div className="kv-row">
                  <span>活跃 Hyperliquid 巨鲸</span>
                  <strong className="mono">{smData ? `${smData.whaleSummary.activeWhales} 钱包` : "—"}</strong>
                </div>
                <div className="kv-row">
                  <span>近 24H 紧急链上情报</span>
                  <strong className="mono warning-text">{smData ? `${smData.intelSummary.urgentItems} 条命中` : "—"}</strong>
                </div>
              </div>

              <div style={{ paddingTop: 8, borderTop: "1px solid var(--line)" }}>
                <span className="eyebrow">TOP 六维评分机会</span>
                <div className="kv-list" style={{ marginTop: 6 }}>
                  {(smData?.topOpportunities || []).slice(0, 3).map((coin) => (
                    <div className="kv-row" key={coin.symbol} style={{ cursor: "pointer" }} onClick={() => setHeroSym(coin.symbol)}>
                      <div>
                        <strong>{coin.symbol}</strong>
                        <span style={{ marginLeft: 8 }} className="mono">
                          {formatPrice(coin.price)}
                        </span>
                      </div>
                      <StatusChip
                        text={`${coin.score?.direction?.toUpperCase() || "—"} ${coin.score?.total?.toFixed(1) ?? "—"}`}
                        tone={scoreTone(coin.score?.total)}
                      />
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* Section 3: QuantConnect-Inspired Recessed Console Band (Research + Strategy/Paper + Ops + 13-Module Index) */}
        <section className="console-band" aria-label="研究数据引擎、模拟盘控制台与全站模块目录">
          <div className="home-wrap">
            <div style={{ display: "flex", alignItems: "flex-end", justifyContent: "space-between", gap: 12, marginBottom: 14, flexWrap: "wrap" }}>
              <div>
                <span className="eyebrow">QUANTCONNECT RESEARCH &amp; EXECUTION ENGINE</span>
                <h2 style={{ margin: "3px 0 0", fontSize: 20 }}>研究底座、模拟盘表现与全站模块索引</h2>
              </div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <Link className="button" to="/research">研究快照 →</Link>
                <Link className="button" to="/portfolio">模拟盘明细 →</Link>
                <Link className="button" to="/system">系统体检 →</Link>
              </div>
            </div>

            <div className="panels qc-strip">
              {/* Research Data Layer */}
              <div className="qc-cell">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span className="eyebrow">PHASE 4 DUCKDB SNAPSHOT</span>
                  <StatusChip
                    text={researchRes.data?.stale === false ? "FRESH" : researchRes.data ? "STALE" : "CHECK"}
                    tone={researchRes.data?.stale === false ? "good" : "warn"}
                  />
                </div>
                <strong className="mono cool-text" style={{ fontSize: 14 }}>
                  {resData?.snapshotId || "Loading snapshot…"}
                </strong>
                <div className="kv-list">
                  <div className="kv-row">
                    <span>归档标的数 (US + Crypto)</span>
                    <strong className="mono">{resData?.rowCounts?.instruments ?? "—"}</strong>
                  </div>
                  <div className="kv-row">
                    <span>日线 K 线 / 指标行</span>
                    <strong className="mono">
                      {resData?.rowCounts?.market_bars ?? "—"} / {resData?.rowCounts?.market_metrics ?? "—"}
                    </strong>
                  </div>
                </div>
              </div>

              {/* Strategy & Paper Portfolio */}
              <div className="qc-cell">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span className="eyebrow">FREQTRADE DRY-RUN · {stratRes.data?.name || "BASELINE"}</span>
                  <StatusChip text={stratRes.data?.mode || "DRY-RUN"} tone="info" />
                </div>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
                  <div>
                    <strong className="mono" style={{ fontSize: 20 }}>
                      {pfData?.currentEquity !== undefined ? `${pfData.currentEquity.toFixed(2)} USDT` : "—"}
                    </strong>
                    <div className={`mono ${(pfData?.realizedPnl ?? 0) >= 0 ? "positive" : "negative"}`} style={{ fontSize: 12 }}>
                      已实现 {formatSignedUsd(pfData?.realizedPnl)} · 胜率 {pfData?.winRatePct ?? 0}%
                    </div>
                  </div>
                  <Sparkline
                    values={(pfData?.equityCurve || []).map((p) => p.equity)}
                    negative={(pfData?.realizedPnl ?? 0) < 0}
                    label="Dry-run equity curve"
                  />
                </div>
                <div className="kv-row">
                  <span>六维评分校准样本</span>
                  <strong className="mono">{oppData?.calibration.scoreLogCount ?? "—"} 条</strong>
                </div>
              </div>

              {/* Infra & Safety Lock */}
              <div className="qc-cell">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span className="eyebrow">RASPBERRY PI · HARD SAFETY BOUNDARY</span>
                  <StatusChip text="ZERO LIVE EXEC" tone="good" />
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <ShieldCheck size={16} className="positive" />
                  <strong style={{ fontSize: 13.5 }}>
                    {sys.data ? `${sys.data.node.name} · 健康度 ${sys.data.node.health}/100` : "节点检查中…"}
                  </strong>
                </div>
                <div className="kv-list">
                  <div className="kv-row">
                    <span>Smart Money 体检 / 热库</span>
                    <strong className="mono">
                      {smHealth.data?.data ? `${smHealth.data.data.checks.length} 项 · ${smHealth.data.data.totalDbMb} MB` : "—"}
                    </strong>
                  </div>
                  <div className="kv-row">
                    <span>隔离约束</span>
                    <strong className="mono positive">dry_run=true · GET ONLY</strong>
                  </div>
                </div>
              </div>
            </div>

            {/* Full 13-Module Workspace Index */}
            <div className="panels module-matrix">
              {workspaceModules.map((mod) => (
                <Link key={mod.id} to={mod.path} className="module-card">
                  <div className="module-card__top">
                    <span className="mono warning-text" style={{ fontSize: 11 }}>
                      {mod.code} · {mod.shortcut}
                    </span>
                    {mod.badge ? (
                      <span className={`nav-badge ${mod.badge.tone}`}>{mod.badge.text}</span>
                    ) : null}
                  </div>
                  <div className="module-card__title">{mod.label}</div>
                  <div className="module-card__desc">{mod.description}</div>
                </Link>
              ))}
            </div>
          </div>
        </section>
      </main>

      <footer className="app-footer">
        <span>SAM TRADER V2 · HALLMARK CONSOLE ARCHITECTURE</span>
        <span>
          PI: {piOnline ? `HEALTH ${sys.data?.node.health}/100` : "CHECKING"} · RESEARCH:{" "}
          {resData ? `${resData.rowCounts.instruments} INSTRUMENTS` : "CHECKING"}
        </span>
        <span>DRY-RUN · ZERO LIVE CAPITAL · READ-ONLY WEB</span>
      </footer>
    </div>
  );
}
