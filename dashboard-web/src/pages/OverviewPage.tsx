import { Link } from "react-router-dom";
import { useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice, formatRelative, formatSignedUsd, formatUsd, scoreTone } from "../lib/format";
import { EmptyState, MetricItem, PageIntro, Panel, RefreshButton, Sparkline, StatusChip } from "../components/Ui";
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
  const eqSummary = smData?.usEquitySummary;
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
        description="融合树莓派健康、加密 Smart Money 巨鲸与知名带单员、26 美股 + 8 港股科技 + SEC EDGAR、宏观/财报倒计时与 Freqtrade 模拟盘状态。"
        actions={
          <>
            <RefreshButton
              onRefresh={refreshAll}
              loading={sys.loading || mkt.loading || strat.loading || sm.loading}
              label="刷新数据"
            />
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
          label="SMART MONEY + EQUITIES"
          value={smData ? smData.healthSummary.overall.toUpperCase() : "—"}
          note={smData ? `10 SQLite · ${smData.healthSummary.totalDbMb} MB · 美港股 ${eqSummary?.advancing ?? 0}↑/${eqSummary?.declining ?? 0}↓` : "读取中…"}
          tone={smData?.healthSummary.overall === "healthy" ? "positive" : "warning-text"}
        />
        <MetricItem
          label="TRACKED WHALES EQUITY"
          value={smData ? formatUsd(smData.whaleSummary.totalAccountValueUsd, true) : "—"}
          note={
            smData
              ? `${smData.whaleSummary.activeWhales}/${smData.whaleSummary.totalWhales ?? smData.whaleSummary.activeWhales} 活跃巨鲸 · 7日成交 ${smData.whaleSummary.active7dWhales ?? "—"}`
              : "读取中…"
          }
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
          kicker="CRYPTO · SMART MONEY TOP SCORES"
          title="加密高分机会 Top & 衍生品快照"
          description="来自 Smart Money 六维评分（CoinGlass 衍生品 + 巨鲸共识）与 Freqtrade 4H 公开行情"
          edge="accent"
          flush
          right={
            <>
              <StatusChip text={sm.data?.sourceState || "LOADING"} tone={sm.data?.sourceState === "live" ? "good" : "warn"} />
              <Link className="button" to="/market-scan">双市场扫描 →</Link>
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

      {/* LIVE Dual-Market US Equity Anchors & Upcoming Macro/Earnings */}
      <div className="grid-two section-gap">
        <Panel
          kicker="US EQUITIES · CORE ANCHORS"
          title="美股核心锚点（SPY / QQQ / NVDA / ANT / SKHY / MSTR）"
          description={`自选池 ${eqSummary?.count ?? 26} 标的 · 今日广度 ${eqSummary?.advancing ?? 0} 涨 / ${eqSummary?.declining ?? 0} 跌`}
          edge="purple"
          flush
          right={<Link className="button" to="/market-scan">全部 26 标的 →</Link>}
        >
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>代码</th>
                  <th>走势</th>
                  <th className="right">现价</th>
                  <th className="right">1D</th>
                  <th className="right">5D</th>
                  <th className="right">BTC 30D 相关</th>
                </tr>
              </thead>
              <tbody>
                {(eqSummary?.anchors || []).map((a) => (
                  <tr key={a.symbol}>
                    <td>
                      <strong>{a.symbol}</strong>
                      <div className="muted-text" style={{ fontSize: 10 }}>{a.name}</div>
                    </td>
                    <td><Sparkline values={a.spark} negative={(a.change5dPct ?? 0) < 0} /></td>
                    <td className="right mono"><strong>{formatPrice(a.price)}</strong></td>
                    <td className={`right mono ${(a.change1dPct ?? 0) >= 0 ? "positive" : "negative"}`}>{formatPct(a.change1dPct)}</td>
                    <td className={`right mono ${(a.change5dPct ?? 0) >= 0 ? "positive" : "negative"}`}>{formatPct(a.change5dPct)}</td>
                    <td className={`right mono ${(a.corrBtc30d ?? 0) >= 0.6 ? "warning-text" : ""}`}>
                      {a.corrBtc30d !== null ? a.corrBtc30d.toFixed(2) : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>

        <Panel
          kicker="UPCOMING MACRO & CATALYSTS"
          title="近期宏观、期权交割与财报倒计时"
          edge="warn"
          right={<Link className="button primary" to="/timetable">Timetable 全景 →</Link>}
        >
          <div className="kv-list">
            {(eqSummary?.upcomingMacro || []).map((u) => (
              <div className="kv-row" key={u.eventId}>
                <div>
                  <strong>{u.title}</strong>
                  <span style={{ display: "block" }} className="mono">
                    {formatLocalTime(u.occurredAt)} · {u.symbols.slice(0, 4).join(", ")}
                  </span>
                </div>
                <StatusChip
                  text={u.hoursAway <= 0 ? "NOW" : u.hoursAway < 48 ? `${u.hoursAway.toFixed(0)}h` : `${(u.hoursAway / 24).toFixed(1)}d`}
                  tone={u.severity === "critical" ? "bad" : "warn"}
                />
              </div>
            ))}
          </div>
        </Panel>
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
