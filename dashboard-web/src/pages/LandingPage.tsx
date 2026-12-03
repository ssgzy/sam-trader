import { useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, Moon, Search, Sun, Terminal } from "lucide-react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice, formatSignedUsd, formatUsd } from "../lib/format";
import { WireDividerCanvas, WireFieldCanvas } from "../components/WireFieldCanvas";
import { StatusChip } from "../components/Ui";
import type { ConsoleTheme } from "../lib/theme";
import type {
  DryRunPortfolioData,
  EquitiesData,
  IntelEvent,
  ResearchEnvelope,
  ResearchStatusData,
  SmartMoneyEnvelope,
  SmartMoneyOverviewData,
  TimetableData,
} from "../types/api";

type EngineTab = "markets" | "smartmoney" | "timetable" | "research";

export function LandingPage({
  theme,
  onToggleTheme,
  onOpenCommand,
}: {
  theme: ConsoleTheme;
  onToggleTheme: () => void;
  onOpenCommand: () => void;
}) {
  const heroRef = useRef<HTMLElement | null>(null);
  const textRef = useRef<HTMLDivElement | null>(null);
  const legendRef = useRef<HTMLUListElement | null>(null);

  const [selectedEventId, setSelectedEventId] = useState<string | null>(null);
  const [inspectMode, setInspectMode] = useState<"schema" | "payload">("schema");
  const [engineTab, setEngineTab] = useState<EngineTab>("markets");

  const smOverview = useApi<SmartMoneyEnvelope<SmartMoneyOverviewData>>("/api/smart-money/overview", 60000);
  const eqRes = useApi<SmartMoneyEnvelope<EquitiesData>>("/api/smart-money/equities", 60000);
  const ttRes = useApi<SmartMoneyEnvelope<TimetableData>>("/api/smart-money/timetable", 60000);
  const pfRes = useApi<SmartMoneyEnvelope<DryRunPortfolioData>>("/api/smart-money/dryrun-portfolio", 60000);
  const researchRes = useApi<ResearchEnvelope<ResearchStatusData>>("/api/research/status", 60000);

  const streamEvents = useMemo<IntelEvent[]>(() => {
    const all = ttRes.data?.data?.events || [];
    const upcoming = all.filter((e) => e.isScheduled).sort((a, b) => (a.occurredTs || 0) - (b.occurredTs || 0)).slice(0, 3);
    const past = all.filter((e) => !e.isScheduled).sort((a, b) => (b.occurredTs || 0) - (a.occurredTs || 0)).slice(0, 6);
    return [...upcoming, ...past];
  }, [ttRes.data]);

  const activeEvent = useMemo<IntelEvent | null>(() => {
    if (!streamEvents.length) return null;
    if (selectedEventId) {
      const hit = streamEvents.find((e) => e.eventId === selectedEventId);
      if (hit) return hit;
    }
    return streamEvents[0];
  }, [streamEvents, selectedEventId]);

  const eqCount = eqRes.data?.data?.items.length ?? 26;
  const ttCount = ttRes.data?.data?.events.length ?? 0;
  const ttPast = (ttRes.data?.data?.events || []).filter((e) => !e.isScheduled).length;
  const ttFuture = ttCount - ttPast;
  const whaleEquity = smOverview.data?.data?.whaleSummary.totalAccountValueUsd;
  const resSnap = researchRes.data?.data;
  const pfData = pfRes.data?.data;

  const anchorEquities = useMemo(() => {
    const pick = new Set(["SPY", "QQQ", "NVDA", "ANT", "SKHY", "MSTR"]);
    return (eqRes.data?.data?.items || []).filter((i) => pick.has(i.symbol));
  }, [eqRes.data]);

  return (
    <div className="landing-shell">
      {/* Top Bar */}
      <header className="landing-nav">
        <div className="landing-container landing-nav__in">
          <Link className="landing-wordmark" to="/">
            <span className="landing-wordmark__glyph" aria-hidden="true">┊</span>
            <span>Sam Trader</span>
          </Link>

          <button
            type="button"
            className="jump-trigger cut-bevel"
            onClick={onOpenCommand}
            aria-label="全局快搜"
          >
            <Search size={14} />
            <span>搜索标的或模块…</span>
            <span className="jump-trigger__keys">
              <kbd className="kbd-cap">⌘</kbd>
              <kbd className="kbd-cap">K</kbd>
            </span>
          </button>

          <div className="landing-nav__actions">
            <a className="landing-nav__link" href="#console-preview">实时流</a>
            <a className="landing-nav__link" href="#engines">核心引擎</a>
            <button className="theme-toggle" onClick={onToggleTheme} aria-label="切换明暗色彩主题">
              {theme === "dark" ? <Sun size={13} /> : <Moon size={13} />}
              <span>{theme === "dark" ? "PAPER" : "GRAPHITE"}</span>
            </button>
            <Link className="key-btn key-btn--primary" to="/console">
              进入后台 <ArrowRight size={14} />
            </Link>
          </div>
        </div>
      </header>

      <main>
        {/* SECTION 1: Minimal Editorial Hero + Flowing Ticker Wire */}
        <section className="landing-hero" ref={heroRef} aria-labelledby="landing-hero-title">
          <WireFieldCanvas heroRef={heroRef} textRef={textRef} legendRef={legendRef} theme={theme} />

          <div className="landing-container landing-hero__grid">
            <div className="landing-hero__text" ref={textRef}>
              <span className="eyebrow" style={{ letterSpacing: "0.14em" }}>
                CRYPTO × US EQUITIES
              </span>

              <h1 id="landing-hero-title">
                加密与美股，<br />
                一屏洞见。
              </h1>

              <p className="landing-lead">
                链上聪明钱、核心美股与全球宏观时域的统一研究终端。
              </p>

              <div className="landing-hero__cta">
                <Link className="key-btn key-btn--primary key-btn--lg" to="/console">
                  进入后台 <ArrowRight size={15} />
                </Link>
                <Link className="key-btn key-btn--lg" to="/timetable">
                  时域时间轴
                </Link>
              </div>
            </div>
          </div>

          <div className="landing-container landing-legend-row">
            <ul className="landing-legend cut-bevel" ref={legendRef} aria-label="行情流图例">
              <li><code className="mono cool-text">BTC · ETH · SOL</code><span>加密核心</span></li>
              <li><code className="mono" style={{ color: "var(--text)" }}>SPY · NVDA · ANT · SKHY</code><span>美股标的</span></li>
              <li><code className="mono warning-text">┊</code><span>实时聚合</span></li>
            </ul>
          </div>
        </section>

        {/* SECTION 2: Live Stream Showcase */}
        <section className="landing-section" id="console-preview" aria-labelledby="s-stream">
          <div className="landing-container">
            <div className="landing-head">
              <div>
                <span className="eyebrow">LIVE STREAM</span>
                <h2 id="s-stream">多源信号，同频汇聚</h2>
                <p className="landing-sub">宏观日程、美股财报与链上异动实时归档。</p>
              </div>
              <Link className="key-btn" to="/console">
                打开后台 <ArrowRight size={14} />
              </Link>
            </div>

            <div className="showcase-console">
              <div className="showcase-console__bar">
                <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <Terminal size={14} className="warning-text" />
                  <strong style={{ fontSize: 13 }}>Sam Trader</strong>
                  <span className="tag">LIVE</span>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <StatusChip text={`${ttPast} 历史 · ${ttFuture} 日程`} tone="info" />
                </div>
              </div>

              <div className="showcase-console__body">
                <div className="showcase-stream">
                  {streamEvents.map((ev) => {
                    const isSelected = activeEvent?.eventId === ev.eventId;
                    return (
                      <button
                        key={ev.eventId}
                        type="button"
                        className={`showcase-stream__row ${isSelected ? "is-selected" : ""}`}
                        onClick={() => setSelectedEventId(ev.eventId)}
                      >
                        <span className="mono muted-text" style={{ fontSize: 11.5 }}>
                          {ev.occurredAt ? formatLocalTime(ev.occurredAt).slice(5, 16) : "—"}
                        </span>
                        <span className={`mono ${ev.isScheduled ? "warning-text" : "cool-text"}`} style={{ fontSize: 11.5 }}>
                          {ev.symbols.slice(0, 2).join(" · ")}
                        </span>
                        <span className="showcase-stream__title">{ev.title}</span>
                        <span className={`tag ${ev.isScheduled ? "warn" : ev.severity === "critical" ? "bad" : "good"}`}>
                          {ev.isScheduled ? "UPCOMING" : ev.severity.toUpperCase()}
                        </span>
                      </button>
                    );
                  })}
                </div>

                <div className="showcase-inspect">
                  <div className="showcase-inspect__head">
                    <code className="mono" style={{ color: "var(--amber)", fontSize: 12 }}>
                      {activeEvent?.symbols.slice(0, 3).join(" / ") || "SIGNAL"}
                    </code>
                    <div style={{ display: "flex", gap: 4, marginLeft: "auto" }}>
                      <button
                        type="button"
                        className={`showcase-inspect__tab ${inspectMode === "schema" ? "is-on" : ""}`}
                        onClick={() => setInspectMode("schema")}
                      >
                        Signal
                      </button>
                      <button
                        type="button"
                        className={`showcase-inspect__tab ${inspectMode === "payload" ? "is-on" : ""}`}
                        onClick={() => setInspectMode("payload")}
                      >
                        JSON
                      </button>
                    </div>
                  </div>

                  <div className="showcase-inspect__body">
                    {inspectMode === "schema" ? (
                      <pre className="code-block mono">
                        <code>
{`type MarketEvent = {
  id: "${activeEvent?.eventId || "—"}";
  lane: "${activeEvent?.swimlane || "macro"}";
  symbols: [${(activeEvent?.symbols || []).slice(0, 4).map((s) => `"${s}"`).join(", ")}];
  direction: "${activeEvent?.direction || "volatility"}";
  window: "${Math.round((activeEvent?.impactWindow.decayMinutes ?? 240) / 60)}h";
};`}
                        </code>
                      </pre>
                    ) : (
                      <pre className="code-block mono">
                        <code>
                          {JSON.stringify(
                            activeEvent
                              ? {
                                  title: activeEvent.title,
                                  occurredAt: activeEvent.occurredAt,
                                  symbols: activeEvent.symbols,
                                  severity: activeEvent.severity,
                                }
                              : {},
                            null,
                            2
                          )}
                        </code>
                      </pre>
                    )}

                    <div className="showcase-inspect__foot">
                      <span className="mono muted-text" style={{ fontSize: 11 }}>
                        {activeEvent?.occurredAt ? formatLocalTime(activeEvent.occurredAt) : "—"}
                      </span>
                      <div style={{ display: "flex", gap: 8 }}>
                        <Link className="button" style={{ minHeight: 28, padding: "0 10px", fontSize: 11.5 }} to="/timetable">
                          时间轴
                        </Link>
                        <Link className="button primary" style={{ minHeight: 28, padding: "0 10px", fontSize: 11.5 }} to="/console">
                          进入后台 →
                        </Link>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>

        <WireDividerCanvas theme={theme} />

        {/* SECTION 3: Four Core Modules */}
        <section className="landing-section" id="engines" aria-labelledby="s-engines">
          <div className="landing-container">
            <div className="landing-head">
              <div>
                <span className="eyebrow">ARCHITECTURE</span>
                <h2 id="s-engines">四大维度，完整闭环</h2>
              </div>
            </div>

            <div className="key-tray" role="tablist" aria-label="核心引擎">
              {([
                { key: "markets", n: "01", title: "双市场行情", sub: "Crypto × US Equities" },
                { key: "smartmoney", n: "02", title: "链上聪明钱", sub: "Whales & Orderflow" },
                { key: "timetable", n: "03", title: "时域时间轴", sub: "Past & Future Catalysts" },
                { key: "research", n: "04", title: "量化研究", sub: "Snapshot & Paper Lab" },
              ] as const).map((tab) => (
                <button
                  key={tab.key}
                  type="button"
                  role="tab"
                  aria-selected={engineTab === tab.key}
                  className={`key-tray__btn ${engineTab === tab.key ? "is-active" : ""}`}
                  onClick={() => setEngineTab(tab.key)}
                >
                  <span className="key-tray__num mono">{tab.n}</span>
                  <strong>{tab.title}</strong>
                  <small>{tab.sub}</small>
                </button>
              ))}
            </div>

            <div className="engine-panel">
              {engineTab === "markets" && (
                <div className="engine-grid">
                  <div className="engine-copy">
                    <span className="eyebrow">01 · MARKET SCAN</span>
                    <h3>核心美股与加密资产跨市场扫描</h3>
                    <p>覆盖 {eqCount} 只核心美股与主流加密衍生品，实时追踪趋势结构、波动率与跨市场相关性。</p>
                    <Link className="key-btn key-btn--primary" to="/market-scan?tab=us">
                      打开市场扫描 →
                    </Link>
                  </div>
                  <div className="engine-live">
                    <div className="kv-list">
                      {anchorEquities.map((a) => (
                        <div className="kv-row" key={a.symbol}>
                          <div>
                            <strong>{a.symbol}</strong>
                            <span style={{ marginLeft: 8 }}>{a.name}</span>
                          </div>
                          <div className="mono" style={{ display: "flex", gap: 12 }}>
                            <span>{formatPrice(a.price)}</span>
                            <span className={(a.change1dPct ?? 0) >= 0 ? "positive" : "negative"}>{formatPct(a.change1dPct)}</span>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              )}

              {engineTab === "smartmoney" && (
                <div className="engine-grid">
                  <div className="engine-copy">
                    <span className="eyebrow">02 · SMART MONEY</span>
                    <h3>链上巨鲸持仓与逐笔资金流</h3>
                    <p>追踪头部链上地址多空共振、逐笔大单成交与核心带单组合变化。</p>
                    <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                      <Link className="key-btn key-btn--primary" to="/whales">巨鲸监控 →</Link>
                      <Link className="key-btn" to="/tape-pool">逐笔大单</Link>
                    </div>
                  </div>
                  <div className="engine-live">
                    <div className="kv-list">
                      <div className="kv-row">
                        <span>跟踪资金规模</span>
                        <strong className="mono cool-text">{whaleEquity !== undefined ? formatUsd(whaleEquity, true) : "—"}</strong>
                      </div>
                      {(smOverview.data?.data?.whaleSummary.topConsensus || []).slice(0, 4).map((c) => (
                        <div className="kv-row" key={c.coin}>
                          <strong>{c.coin}</strong>
                          <span className="mono">
                            {formatUsd(c.longNotionalUsd, true)} / {formatUsd(c.shortNotionalUsd, true)}
                          </span>
                          <StatusChip
                            text={c.bias === "long" ? "LONG" : c.bias === "short" ? "SHORT" : "MIXED"}
                            tone={c.bias === "long" ? "good" : c.bias === "short" ? "bad" : "warn"}
                          />
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              )}

              {engineTab === "timetable" && (
                <div className="engine-grid">
                  <div className="engine-copy">
                    <span className="eyebrow">03 · TIMETABLE</span>
                    <h3>可自由缩放的历史复盘与日程前瞻</h3>
                    <p>同轴叠加双市场价格曲线与五维事件泳道，无缝回溯历史催化与未来宏观窗口。</p>
                    <Link className="key-btn key-btn--primary" to="/timetable">
                      打开时间轴 →
                    </Link>
                  </div>
                  <div className="engine-live">
                    <div className="kv-list">
                      <div className="kv-row">
                        <span>覆盖跨度</span>
                        <strong className="mono cool-text">
                          {ttRes.data?.data?.bounds
                            ? `${new Date(ttRes.data.data.bounds.minTs * 1000).toISOString().slice(0, 10)} → ${new Date(ttRes.data.data.bounds.maxTs * 1000).toISOString().slice(0, 10)}`
                            : "—"}
                        </strong>
                      </div>
                      <div className="kv-row">
                        <span>归档事件</span>
                        <strong className="mono">{ttPast} 历史 · {ttFuture} 未来</strong>
                      </div>
                      <div className="kv-row">
                        <span>价格粒度</span>
                        <strong className="mono">1H / 1D 自适应切换</strong>
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {engineTab === "research" && (
                <div className="engine-grid">
                  <div className="engine-copy">
                    <span className="eyebrow">04 · RESEARCH &amp; PORTFOLIO</span>
                    <h3>不可变研究快照与模拟组合校准</h3>
                    <p>沉淀标准化日线与因子序列，持续验证六维信号权重与模拟账户表现。</p>
                    <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                      <Link className="key-btn key-btn--primary" to="/research">研究底座 →</Link>
                      <Link className="key-btn" to="/portfolio">模拟组合</Link>
                    </div>
                  </div>
                  <div className="engine-live">
                    <div className="kv-list">
                      <div className="kv-row">
                        <span>归档标的</span>
                        <strong className="mono cool-text">{resSnap?.rowCounts?.instruments ?? "—"} ASSETS</strong>
                      </div>
                      <div className="kv-row">
                        <span>标准化样本</span>
                        <strong className="mono">
                          {resSnap?.rowCounts?.market_bars ?? "—"} BARS · {resSnap?.rowCounts?.market_metrics ?? "—"} METRICS
                        </strong>
                      </div>
                      <div className="kv-row">
                        <span>模拟组合净值</span>
                        <strong className="mono">
                          {pfData?.currentEquity !== undefined ? `${pfData.currentEquity.toFixed(2)} USDT` : "—"} (
                          <span className={(pfData?.realizedPnl ?? 0) >= 0 ? "positive" : "negative"}>
                            {formatSignedUsd(pfData?.realizedPnl)}
                          </span>
                          )
                        </strong>
                      </div>
                    </div>
                  </div>
                </div>
              )}
            </div>
          </div>
        </section>

        {/* SECTION 4: Minimal High-End Closing Band */}
        <section className="console-band" aria-label="进入后台">
          <div className="landing-container">
            <div className="landing-close-bar" style={{ marginTop: 0, padding: "22px 26px" }}>
              <div>
                <span className="eyebrow">SAM TRADER CONSOLE</span>
                <h3 style={{ margin: "4px 0 0", fontSize: 22 }}>准备好查看今日盘面与信号了吗？</h3>
              </div>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                <Link className="key-btn key-btn--lg" to="/overview">工作台总览</Link>
                <Link className="key-btn key-btn--primary key-btn--lg" to="/console">
                  进入后台 <ArrowRight size={15} />
                </Link>
              </div>
            </div>
          </div>
        </section>
      </main>

      <footer className="app-footer">
        <span>┊ SAM TRADER</span>
        <span>CRYPTO × US EQUITIES</span>
        <span>READ-ONLY RESEARCH TERMINAL</span>
      </footer>
    </div>
  );
}
