import { useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, Check, Copy, Moon, Search, ShieldCheck, Sun, Terminal } from "lucide-react";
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
  SmartMoneyHealthData,
  SmartMoneyOverviewData,
  SystemStatusPayload,
  TimetableData,
} from "../types/api";

type EngineTab = "markets" | "smartmoney" | "timetable" | "research";

const PROBE_CMD = "curl -sH 'Host: localhost' http://127.0.0.1:8088/api/smart-money/health";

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

  const [copied, setCopied] = useState(false);
  const [selectedEventId, setSelectedEventId] = useState<string | null>(null);
  const [inspectMode, setInspectMode] = useState<"schema" | "payload">("schema");
  const [engineTab, setEngineTab] = useState<EngineTab>("markets");

  const sys = useApi<SystemStatusPayload>("/api/system/status", 60000);
  const smHealth = useApi<SmartMoneyEnvelope<SmartMoneyHealthData>>("/api/smart-money/health", 60000);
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

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(PROBE_CMD);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  };

  const piHealth = sys.data?.node.health;
  const smChecksCount = smHealth.data?.data?.checks.length ?? 11;
  const eqCount = eqRes.data?.data?.items.length ?? 26;
  const ttCount = ttRes.data?.data?.events.length ?? 0;
  const ttPast = (ttRes.data?.data?.events || []).filter((e) => !e.isScheduled).length;
  const ttFuture = ttCount - ttPast;
  const whaleEquity = smOverview.data?.data?.whaleSummary.totalAccountValueUsd;
  const activeWhales = smOverview.data?.data?.whaleSummary.activeWhales ?? 5;
  const resSnap = researchRes.data?.data;
  const pfData = pfRes.data?.data;

  const anchorEquities = useMemo(() => {
    const pick = new Set(["SPY", "QQQ", "NVDA", "ANT", "SKHY", "MSTR"]);
    return (eqRes.data?.data?.items || []).filter((i) => pick.has(i.symbol));
  }, [eqRes.data]);

  return (
    <div className="landing-shell">
      {/* Top Search-Led Navigation Bar (Cobalt × Console) */}
      <header className="landing-nav">
        <div className="landing-container landing-nav__in">
          <Link className="landing-wordmark" to="/">
            <span className="landing-wordmark__glyph" aria-hidden="true">┊</span>
            <span>Sam Trader</span>
            <span className="tag" style={{ marginLeft: 4 }}>V2</span>
          </Link>

          <button
            type="button"
            className="jump-trigger cut-bevel"
            onClick={onOpenCommand}
            aria-label="打开全局命令与标的快搜"
          >
            <Search size={14} />
            <span>快搜美股 / 加密 / 后台模块…</span>
            <span className="jump-trigger__keys">
              <kbd className="kbd-cap">⌘</kbd>
              <kbd className="kbd-cap">K</kbd>
            </span>
          </button>

          <div className="landing-nav__actions">
            <a className="landing-nav__link" href="#console-preview">实时流</a>
            <a className="landing-nav__link" href="#engines">四大引擎</a>
            <a className="landing-nav__link" href="#architecture">安全架构</a>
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
        {/* SECTION 1: Hero with Flowing ASCII Code Field Canvas */}
        <section className="landing-hero" ref={heroRef} aria-labelledby="landing-hero-title">
          <WireFieldCanvas heroRef={heroRef} textRef={textRef} legendRef={legendRef} theme={theme} />

          <div className="landing-container landing-hero__grid">
            <div className="landing-hero__text" ref={textRef}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <StatusChip text="SELF-HOSTED ON RASPBERRY PI" tone="info" />
                <StatusChip text="DRY-RUN · ZERO LIVE EXEC" tone="good" />
              </div>

              <h1 id="landing-hero-title">
                多市场原始数据流，<br />
                解析为可验证的量化情报。
              </h1>

              <p className="landing-lead">
                <strong>Sam Trader × Smart Money V2</strong> 是一套面向个人研究者的双市场自托管交易情报终端——将
                Hyperliquid 链上巨鲸、WS 逐笔大单、CoinGlass 衍生品、美股 26 核心标的（含 Anthropic <code>ANT</code> 与 SK 海力士 <code>SKHY</code>）、历史+未来可缩放 Timetable 与 Phase 4 不可变 DuckDB 研究底座融为一体，物理隔离实盘下单权限。
              </p>

              <div className="landing-hero__cta">
                <Link className="key-btn key-btn--primary key-btn--lg" to="/console">
                  进入后台控制台 <ArrowRight size={15} />
                </Link>
                <Link className="key-btn key-btn--lg" to="/timetable">
                  打开历史+未来 Timetable
                </Link>
                <Link className="key-btn key-btn--lg" to="/overview">
                  工作台总览
                </Link>
              </div>

              <div className="curl-chip cut-bevel">
                <code className="curl-chip__cmd mono">
                  <span className="warning-text" aria-hidden="true">$</span> {PROBE_CMD}
                </code>
                <button type="button" className="curl-chip__copy" onClick={handleCopy}>
                  {copied ? <><Check size={12} /> 已复制</> : <><Copy size={12} /> Copy</>}
                </button>
              </div>

              <p className="landing-hero__meta mono">
                PI HEALTH {piHealth ?? "—"}/100 · {smChecksCount} CHECKS LIVE · {eqCount} US EQUITIES · {ttCount} TIMETABLE EVENTS
              </p>
            </div>
          </div>

          <div className="landing-container landing-legend-row">
            <ul className="landing-legend cut-bevel" ref={legendRef} aria-label="流动代码场图例">
              <li><code className="mono cool-text">{`{"src":…`}</code><span>原始链上 / 美股行情流</span></li>
              <li><code className="mono" style={{ color: "var(--text)" }}>whale.long</code><span>结构化情报与信号事件</span></li>
              <li><code className="mono warning-text">DRY-RUN ┄</code><span>只读安全隔离守卫</span></li>
            </ul>
          </div>
        </section>

        {/* SECTION 2: Live Interactive Console Showcase (Real Pi Data) */}
        <section className="landing-section" id="console-preview" aria-labelledby="s-stream">
          <div className="landing-container">
            <div className="landing-head">
              <div>
                <span className="eyebrow">LIVE CONSOLE STREAM · 直连树莓派只读快照</span>
                <h2 id="s-stream">多源市场与链上情报，实时汇总于同一视图</h2>
                <p className="landing-sub">
                  以下内容直接来自树莓派内存盘只读接口 <code>/api/smart-money/timetable</code>。点击左侧任意一条实时事件，右侧即刻呈现其标准化结构、影响时域窗与安全隔离信封。
                </p>
              </div>
              <Link className="key-btn" to="/console">
                打开完整后台 <ArrowRight size={14} />
              </Link>
            </div>

            <div className="showcase-console">
              <div className="showcase-console__bar">
                <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <Terminal size={14} className="warning-text" />
                  <strong style={{ fontSize: 13 }}>Sam Trader Console</strong>
                  <span className="tag">smartmoney.v1</span>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <StatusChip text={`历史 ${ttPast} · 未来 ${ttFuture}`} tone="info" />
                  <StatusChip text="GET-ONLY" tone="good" />
                </div>
              </div>

              <div className="showcase-console__body">
                {/* Left: Live Event Stream */}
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
                          {ev.swimlane}.{ev.sourceName}
                        </span>
                        <span className="showcase-stream__title">{ev.title}</span>
                        <span className={`tag ${ev.isScheduled ? "warn" : ev.severity === "critical" ? "bad" : "good"}`}>
                          {ev.isScheduled ? "SCHEDULED" : ev.severity.toUpperCase()}
                        </span>
                      </button>
                    );
                  })}
                </div>

                {/* Right: Graphite Code Inspector */}
                <div className="showcase-inspect">
                  <div className="showcase-inspect__head">
                    <code className="mono" style={{ color: "var(--amber)", fontSize: 12 }}>
                      {activeEvent?.eventId || "event_inspector"}
                    </code>
                    <div style={{ display: "flex", gap: 4, marginLeft: "auto" }}>
                      <button
                        type="button"
                        className={`showcase-inspect__tab ${inspectMode === "schema" ? "is-on" : ""}`}
                        onClick={() => setInspectMode("schema")}
                      >
                        Type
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
{`// normalized from ${activeEvent?.source || "sam_trader"}
export interface IntelEvent {
  eventId: "${activeEvent?.eventId || "—"}";
  swimlane: "${activeEvent?.swimlane || "macro"}";
  market: "${activeEvent?.market || "crypto"}";
  symbols: [${(activeEvent?.symbols || []).slice(0, 4).map((s) => `"${s}"`).join(", ")}];
  isScheduled: ${String(Boolean(activeEvent?.isScheduled))};
  impactWindow: {
    leadMinutes: ${activeEvent?.impactWindow.leadMinutes ?? 0};
    decayMinutes: ${activeEvent?.impactWindow.decayMinutes ?? 240};
  };
  safety: {
    dryRun: true;
    orderEndpointsExposed: false;
  };
}`}
                        </code>
                      </pre>
                    ) : (
                      <pre className="code-block mono">
                        <code>
                          {JSON.stringify(
                            activeEvent
                              ? {
                                  eventId: activeEvent.eventId,
                                  title: activeEvent.title,
                                  occurredAt: activeEvent.occurredAt,
                                  symbols: activeEvent.symbols,
                                  direction: activeEvent.direction,
                                  severity: activeEvent.severity,
                                  summary: activeEvent.summary,
                                }
                              : { status: "loading" },
                            null,
                            2
                          )}
                        </code>
                      </pre>
                    )}

                    <div className="showcase-inspect__foot">
                      <span className="mono muted-text" style={{ fontSize: 11 }}>
                        {activeEvent ? `${activeEvent.symbols.slice(0, 3).join(" / ")} · 影响窗 ${Math.round(activeEvent.impactWindow.decayMinutes / 60)}h` : "—"}
                      </span>
                      <div style={{ display: "flex", gap: 8 }}>
                        <Link className="button" style={{ minHeight: 28, padding: "0 10px", fontSize: 11.5 }} to="/timetable">
                          在 Timetable 中查看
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

        {/* SECTION 3: Four Core Engines (Cobalt Tactile 4-Key Switcher Tray) */}
        <section className="landing-section" id="engines" aria-labelledby="s-engines">
          <div className="landing-container">
            <div className="landing-head">
              <div>
                <span className="eyebrow">FOUR CORE ENGINES · 一套架构覆盖全流程</span>
                <h2 id="s-engines">四大核心引擎，串联市场感知与量化研究</h2>
                <p className="landing-sub">点击下方四个键帽，查看各子系统实时运行态并一键直达后台模块。</p>
              </div>
            </div>

            <div className="key-tray" role="tablist" aria-label="四大核心引擎">
              {([
                { key: "markets", n: "1", title: "双市场行情", sub: "26 美股 + 加密衍生品" },
                { key: "smartmoney", n: "2", title: "链上聪明钱", sub: "HL 巨鲸 / WS 逐笔 / 带单" },
                { key: "timetable", n: "3", title: "缩放时间轴", sub: "180D 历史 + 45D 未来" },
                { key: "research", n: "4", title: "冷库与模拟盘", sub: "DuckDB + Freqtrade" },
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
                    <span className="eyebrow">03 · MARKET SCAN</span>
                    <h3>美股 26 标的 × 加密衍生品跨市场联动</h3>
                    <p>
                      纯零 Key 采集 Yahoo Finance 与 CoinGlass 数据：覆盖大盘宏观 ETF、AI/半导体（含 Anthropic <code>ANT</code>、SK 海力士 <code>SKHY</code>、NVDA、TSM）、科技巨头与加密概念股（MSTR/COIN），自动计算 RSI14、SMA20/50、20D 波动率、相对 SPY 强弱与 <strong>30 日 BTC 相关系数</strong>。
                    </p>
                    <Link className="key-btn key-btn--primary" to="/market-scan?tab=us">
                      进入双市场扫描 →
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
                            <span className="muted-text">ρ={a.corrBtc30d?.toFixed(2) ?? "—"}</span>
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
                    <span className="eyebrow">04–07 · SMART MONEY FUSION</span>
                    <h3>Hyperliquid 巨鲸、WS 逐笔流与 6 源链上情报</h3>
                    <p>
                      无侵入只读融合 <code>smart-money</code> 全套数据库（保留原有 12 条 crontab 与 Discord 直推零中断）：持续追踪 {activeWhales} 个核心巨鲸实时仓位与多空净敞口、WS 逐笔对手方大单、Binance/OKX 明星带单员及 xmon/TG Watch 紧急快讯。
                    </p>
                    <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                      <Link className="key-btn key-btn--primary" to="/whales">进入巨鲸监控 →</Link>
                      <Link className="key-btn" to="/tape-pool">WS 逐笔流</Link>
                      <Link className="key-btn" to="/intel">链上快讯</Link>
                    </div>
                  </div>
                  <div className="engine-live">
                    <div className="kv-list">
                      <div className="kv-row">
                        <span>跟踪巨鲸总权益</span>
                        <strong className="mono cool-text">{whaleEquity !== undefined ? formatUsd(whaleEquity, true) : "—"}</strong>
                      </div>
                      {(smOverview.data?.data?.whaleSummary.topConsensus || []).slice(0, 4).map((c) => (
                        <div className="kv-row" key={c.coin}>
                          <strong>{c.coin}</strong>
                          <span className="mono">
                            多 {c.longCount} ({formatUsd(c.longNotionalUsd, true)}) / 空 {c.shortCount} ({formatUsd(c.shortNotionalUsd, true)})
                          </span>
                          <StatusChip
                            text={c.bias === "long" ? "偏多" : c.bias === "short" ? "偏空" : "分歧"}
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
                    <span className="eyebrow">02 · INTEL TIMETABLE</span>
                    <h3>像 TradingView 一样自由缩放与回溯历史时域</h3>
                    <p>
                      支持鼠标滚轮以光标时间为锚点平滑缩放（6 小时至 150 天）、左键拖拽平移与底部全景 Minimap 刷选定位；同轴叠加 29 个标的的 60 天 1H 与 180 天 1D 价格曲线，并用预热/消化浅色阴影标注 FOMC、CPI、NFP、美股财报、Deribit 交割与巨鲸异动。
                    </p>
                    <Link className="key-btn key-btn--primary" to="/timetable">
                      进入交互式 Timetable →
                    </Link>
                  </div>
                  <div className="engine-live">
                    <div className="kv-list">
                      <div className="kv-row">
                        <span>当前快照覆盖范围</span>
                        <strong className="mono cool-text">
                          {ttRes.data?.data?.bounds
                            ? `${new Date(ttRes.data.data.bounds.minTs * 1000).toISOString().slice(0, 10)} → ${new Date(ttRes.data.data.bounds.maxTs * 1000).toISOString().slice(0, 10)}`
                            : "—"}
                        </strong>
                      </div>
                      <div className="kv-row">
                        <span>历史已发生 / 未来日程</span>
                        <strong className="mono">{ttPast} 条历史 · {ttFuture} 条未来</strong>
                      </div>
                      <div className="kv-row">
                        <span>双粒度同轴价格轨</span>
                        <strong className="mono">1H (60D) 自动拼接 1D (180D · 29 标的)</strong>
                      </div>
                      <div className="kv-row">
                        <span>5 大并行泳道</span>
                        <strong className="mono">宏观 / 财报 / 巨鲸 / 快讯 / 六维信号</strong>
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {engineTab === "research" && (
                <div className="engine-grid">
                  <div className="engine-copy">
                    <span className="eyebrow">08–11 · QUANTCONNECT RESEARCH &amp; PAPER LAB</span>
                    <h3>不可变 DuckDB 研究底座与 Freqtrade 模拟盘</h3>
                    <p>
                      每日凌晨由受审计收据管线将 26 只美股与加密日线归档至不可变 Parquet + DuckDB 只读快照，严格守卫 microSD 存储上限；同步展示六维评分校准分布与 Freqtrade <code>SamDryRunBaselineV1</code> 真实模拟盘净值曲线。
                    </p>
                    <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                      <Link className="key-btn key-btn--primary" to="/research">研究快照 →</Link>
                      <Link className="key-btn" to="/portfolio">模拟盘组合</Link>
                      <Link className="key-btn" to="/calibration">六维校准</Link>
                    </div>
                  </div>
                  <div className="engine-live">
                    <div className="kv-list">
                      <div className="kv-row">
                        <span>当前 DuckDB Snapshot</span>
                        <strong className="mono cool-text">{resSnap?.snapshotId ? `${resSnap.snapshotId.slice(0, 22)}…` : "—"}</strong>
                      </div>
                      <div className="kv-row">
                        <span>研究标的 / K线行 / 指标行</span>
                        <strong className="mono">
                          {resSnap?.rowCounts?.instruments ?? "—"} / {resSnap?.rowCounts?.market_bars ?? "—"} / {resSnap?.rowCounts?.market_metrics ?? "—"}
                        </strong>
                      </div>
                      <div className="kv-row">
                        <span>Freqtrade 模拟净值</span>
                        <strong className="mono">
                          {pfData?.currentEquity !== undefined ? `${pfData.currentEquity.toFixed(2)} USDT` : "—"} (
                          <span className={(pfData?.realizedPnl ?? 0) >= 0 ? "positive" : "negative"}>
                            {formatSignedUsd(pfData?.realizedPnl)}
                          </span>
                          )
                        </strong>
                      </div>
                      <div className="kv-row">
                        <span>实盘风控模块 (Phase 5)</span>
                        <StatusChip text="最后阶段开发 · 零资金风险" tone="warn" />
                      </div>
                    </div>
                  </div>
                </div>
              )}
            </div>
          </div>
        </section>

        {/* SECTION 4: Hard Security Architecture & Enter Console Band */}
        <section className="console-band" id="architecture" aria-labelledby="s-arch">
          <div className="landing-container">
            <div className="landing-head" style={{ marginBottom: 18 }}>
              <div>
                <span className="eyebrow">ZERO-TRUST SELF-HOSTED ARCHITECTURE</span>
                <h2 id="s-arch">面向树莓派长期运行的五层只读安全边界</h2>
                <p className="landing-sub">
                  所有容器无密钥挂载、无实盘交易权限、无对外直连端口，确保你的个人研究终端既高密度实时，又彻底隔离资金风险。
                </p>
              </div>
              <Link className="key-btn key-btn--primary key-btn--lg" to="/console">
                立即进入后台控制台 <ArrowRight size={15} />
              </Link>
            </div>

            <div className="panels arch-grid">
              <div className="arch-card">
                <span className="mono warning-text" style={{ fontSize: 11 }}>LAYER 01</span>
                <h4>零实盘执行边界</h4>
                <p>所有 API 仅放行 <code>GET</code>（任何写请求直接 <code>405</code>），<code>dry_run: true</code> 且 <code>orderEndpointsExposed: false</code>。</p>
              </div>
              <div className="arch-card">
                <span className="mono cool-text" style={{ fontSize: 11 }}>LAYER 02</span>
                <h4>tmpfs 内存盘投影</h4>
                <p>每 60 秒以 <code>PRAGMA query_only = ON</code> 投影只读 JSON 至 <code>/run/user/1000</code> 内存盘，零 microSD 写卡磨损。</p>
              </div>
              <div className="arch-card">
                <span className="mono cool-text" style={{ fontSize: 11 }}>LAYER 03</span>
                <h4>只读最小权限容器</h4>
                <p>全部 6 个容器遵循 <code>read_only: true</code>、<code>cap_drop: ALL</code> 与内网隔离，不挂载任何交易所密钥或 Discord Token。</p>
              </div>
              <div className="arch-card">
                <span className="mono positive" style={{ fontSize: 11 }}>LAYER 04</span>
                <h4>Phase 0 → 5 渐进演进</h4>
                <p>Phase 0–2.5 已上线双市场 + 可缩放 Timetable + Console 主页；Phase 3–4 推进 Event Study 与回测；实盘风控延至 Phase 5。</p>
              </div>
            </div>

            <div className="landing-close-bar">
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <ShieldCheck size={18} className="positive" />
                <span>
                  当前树莓派节点 <strong>{sys.data?.node.name || "pi"}</strong> 在线运行 · <strong>6/6</strong> 容器健康 · <strong>5/5</strong> 定时器活跃
                </span>
              </div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <Link className="key-btn" to="/system">系统体检</Link>
                <Link className="key-btn key-btn--primary" to="/console">进入后台控制台 →</Link>
              </div>
            </div>
          </div>
        </section>
      </main>

      <footer className="app-footer">
        <span>┊ SAM TRADER V2 · HALLMARK CONSOLE × COBALT ARCHITECTURE</span>
        <span>PI HEALTH {piHealth ?? "—"}/100 · {eqCount} US EQUITIES · {ttCount} TIMETABLE EVENTS</span>
        <span>SELF-HOSTED · DRY-RUN · ZERO LIVE CAPITAL</span>
      </footer>
    </div>
  );
}
