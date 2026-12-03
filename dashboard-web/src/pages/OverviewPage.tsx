import { Link } from "react-router-dom";
import { RefreshCw } from "lucide-react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice, formatRelative, formatSignedUsd, formatUsd, scoreTone } from "../lib/format";
import { EmptyState, MetricItem, PageIntro, Panel, PlannedBanner, Sparkline, StatusChip } from "../components/Ui";
import type {
  MarketOverviewPayload,
  SmartMoneyEnvelope,
  SmartMoneyOverviewData,
  StrategyStatusPayload,
  SystemStatusPayload,
} from "../types/api";

export function OverviewPage() {
  const sys = useApi<SystemStatusPayload>("/api/system/status", 30000);
  const mkt = useApi<MarketOverviewPayload>("/api/market/overview", 30000);
  const strat = useApi<StrategyStatusPayload>("/api/strategy/status", 30000);
  const sm = useApi<SmartMoneyEnvelope<SmartMoneyOverviewData>>("/api/smart-money/overview", 30000);

  const smData = sm.data?.data;
  const refreshAll = () => {
    sys.refresh();
    mkt.refresh();
    strat.refresh();
    sm.refresh();
  };

  return (
    <div>
      <PageIntro
        kicker="WORKSPACE / OVERVIEW"
        title="Trading Intelligence Overview"
        description="融合树莓派硬件健康、Freqtrade 模拟盘状态、Smart Money 链上巨鲸共振与实时多源情报流。"
        actions={
          <>
            <button className="button" onClick={refreshAll}>
              <RefreshCw size={12} /> 刷新数据
            </button>
            <Link className="button primary" to="/timetable">
              打开 TIMETABLE
            </Link>
            <Link className="button" to="/whales">
              巨鲸持仓
            </Link>
          </>
        }
      />

      <section className="metrics-strip">
        <MetricItem
          label="PI NODE HEALTH"
          value={sys.data ? `${sys.data.node.health}/100` : "—"}
          note={sys.data ? `${sys.data.node.name} · 运行 ${sys.data.node.uptime}` : "读取中…"}
          tone={sys.data && sys.data.node.health >= 80 ? "positive" : "warning-text"}
        />
        <MetricItem
          label="SMART MONEY PIPELINE"
          value={smData ? smData.healthSummary.overall.toUpperCase() : "—"}
          note={smData ? `5 SQLite · ${smData.healthSummary.totalDbMb} MB · ${smData.healthSummary.quietActive ? "静默期" : "正常监控"}` : "读取中…"}
          tone={smData?.healthSummary.overall === "healthy" ? "positive" : "warning-text"}
        />
        <MetricItem
          label="TRACKED WHALES EQUITY"
          value={smData ? formatUsd(smData.whaleSummary.totalAccountValueUsd, true) : "—"}
          note={smData ? `${smData.whaleSummary.activeWhales} 个活跃 Hyperliquid 巨鲸` : "读取中…"}
        />
        <MetricItem
          label="DRY-RUN EQUITY"
          value={smData?.dryrunSummary.currentEquity !== null && smData?.dryrunSummary.currentEquity !== undefined ? `${smData.dryrunSummary.currentEquity.toFixed(2)} USDT` : "—"}
          note={
            smData?.dryrunSummary.closedTrades !== undefined
              ? `已平仓 ${smData.dryrunSummary.closedTrades} 笔 · 已实现 ${formatSignedUsd(smData.dryrunSummary.realizedPnl)}`
              : "Freqtrade 模拟账户"
          }
          tone={(smData?.dryrunSummary.realizedPnl ?? 0) >= 0 ? "positive" : "negative"}
        />
      </section>

      <div className="grid-two section-gap">
        <Panel
          kicker="MARKET & SCORING"
          title="高分机会 Top & 主流加密快照"
          description="来自 Smart Money 六维评分（CoinGlass 衍生品 + 巨鲸共识）与 Freqtrade 4H 公开行情"
          edge="accent"
          flush
          right={
            <>
              <StatusChip text={sm.data?.sourceState || "LOADING"} tone={sm.data?.sourceState === "live" ? "good" : "warn"} />
              <Link className="button" to="/market-scan">市场扫描 →</Link>
            </>
          }
        >
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>标的</th>
                  <th>方向 / 结论</th>
                  <th>走势</th>
                  <th className="right">价格</th>
                  <th className="right">六维评分</th>
                </tr>
              </thead>
              <tbody>
                {(smData?.topOpportunities || []).map((coin) => (
                  <tr key={coin.symbol}>
                    <td>
                      <strong>{coin.symbol}</strong>
                      <div className="muted-text mono" style={{ fontSize: 10 }}>
                        {coin.derivatives ? `OI ${formatUsd(coin.derivatives.oiUsd, true)}` : "—"}
                      </div>
                    </td>
                    <td>
                      <StatusChip
                        text={`${coin.score?.direction?.toUpperCase() || "—"} · ${coin.score?.verdict || "观察"}`}
                        tone={scoreTone(coin.score?.total)}
                      />
                    </td>
                    <td>
                      <Sparkline values={coin.spark} negative={(coin.changeWindowPct ?? 0) < 0} label={`${coin.symbol} trend`} />
                    </td>
                    <td className="right mono">
                      <div>{formatPrice(coin.price)}</div>
                      <small className={(coin.changeWindowPct ?? 0) < 0 ? "negative" : "positive"}>
                        {formatPct(coin.changeWindowPct)}
                      </small>
                    </td>
                    <td className="right mono">
                      <strong style={{ fontSize: 15 }}>{coin.score?.total?.toFixed(1) ?? "—"}</strong>
                    </td>
                  </tr>
                ))}
                {(!smData || smData.topOpportunities.length === 0) && (
                  <tr>
                    <td colSpan={5}>
                      <EmptyState title="暂无评分数据" description="等待 Smart Money 快照加载。" />
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </Panel>

        <Panel
          kicker="WHALE CONSENSUS"
          title="多巨鲸方向共振 & 策略态势"
          description="过滤 ≥$100K 仓位后的活跃巨鲸多空净敞口"
          edge="info"
          right={<Link className="button" to="/whales">详情 →</Link>}
        >
          <div className="kv-list">
            {(smData?.whaleSummary.topConsensus || []).map((item) => (
              <div className="kv-row" key={item.coin}>
                <div>
                  <strong>{item.coin}</strong>
                  <span style={{ marginLeft: 8 }} className="mono">
                    多 {item.longCount} ({formatUsd(item.longNotionalUsd, true)}) / 空 {item.shortCount} ({formatUsd(item.shortNotionalUsd, true)})
                  </span>
                </div>
                <StatusChip
                  text={item.bias === "long" ? "偏多" : item.bias === "short" ? "偏空" : "分歧"}
                  tone={item.bias === "long" ? "good" : item.bias === "short" ? "bad" : "warn"}
                />
              </div>
            ))}
          </div>

          <div style={{ marginTop: 14, paddingTop: 12, borderTop: "1px solid var(--line)" }}>
            <span className="eyebrow">FREQTRADE BASELINE · {strat.data?.mode || "DRY-RUN"}</span>
            <div className="kv-row" style={{ marginTop: 8 }}>
              <div>
                <strong>{strat.data?.name || "SamDryRunBaselineV1"}</strong>
                <span style={{ display: "block" }}>
                  {strat.data ? `${strat.data.timeframe} · ${strat.data.universe.join(" / ")} · 当前持仓 ${strat.data.openTrades.length}` : "连接中…"}
                </span>
              </div>
              <StatusChip text={strat.data?.state || "CHECKING"} tone={strat.data ? "good" : "warn"} />
            </div>
          </div>

          {mkt.data && (
            <div style={{ marginTop: 12 }} className="tag-row">
              {mkt.data.assets.map((a) => (
                <span className="tag" key={a.pair}>
                  FT {a.symbol}: {formatPrice(a.price)} ({formatPct(a.change24h)})
                </span>
              ))}
            </div>
          )}
        </Panel>
      </div>

      <div className="section-gap">
        <PlannedBanner
          phase="Phase 2"
          title="美股核心自选池（15–30 标的）与宏观/财报日历即将接入总览"
          description="将在 Phase 2 补齐 SPY / QQQ / NVDA / TSLA / MSTR / COIN / SOXL 等日频行情与 FOMC / CPI / 财报日程，与加密 8 币并排呈现双市场全景。"
          tags={["SPY / QQQ", "NVDA / TSLA / MSTR / COIN", "FOMC / CPI 日历"]}
        />
      </div>

      <Panel
        className="section-gap"
        kicker="MULTI-SOURCE EVENT STREAM"
        title="实时情报与异动时间线（最新 15 条）"
        description="自动汇聚 Hyperliquid 大额成交/资金异动、Smart Money 高分机会、带单员平仓与链上紧急快讯"
        flush
        right={
          <>
            <StatusChip text={`${smData?.timeline.length || 0} EVENTS`} tone="good" />
            <Link className="button primary" to="/timetable">进入多泳道 TIMETABLE →</Link>
          </>
        }
      >
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>时间</th>
                <th>泳道 / 来源</th>
                <th>标的</th>
                <th>事件摘要</th>
                <th className="right">默认影响窗</th>
              </tr>
            </thead>
            <tbody>
              {(smData?.timeline || []).slice(0, 15).map((ev) => (
                <tr key={ev.eventId}>
                  <td className="mono" style={{ whiteSpace: "nowrap" }}>
                    <div>{formatLocalTime(ev.occurredAt)}</div>
                    <small className="muted-text">{formatRelative(ev.occurredAt)}</small>
                  </td>
                  <td>
                    <StatusChip
                      text={`${ev.swimlane} · ${ev.sourceName}`}
                      tone={ev.direction === "bullish" ? "good" : ev.direction === "bearish" ? "bad" : ev.direction === "volatility" ? "warn" : "info"}
                    />
                  </td>
                  <td className="mono">
                    <div className="tag-row">
                      {ev.symbols.slice(0, 3).map((s) => (
                        <span className="tag" key={s}>{s}</span>
                      ))}
                    </div>
                  </td>
                  <td>
                    <strong style={{ display: "block" }}>{ev.title}</strong>
                    {ev.summary ? <small className="muted-text">{ev.summary}</small> : null}
                  </td>
                  <td className="right mono">{Math.round(ev.impactWindow.decayMinutes / 60)}h</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
    </div>
  );
}
