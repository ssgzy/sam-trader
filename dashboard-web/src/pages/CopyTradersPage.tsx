import { RefreshCw } from "lucide-react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice, formatRelative, formatSignedUsd, formatUsd } from "../lib/format";
import { EmptyState, MetricItem, PageIntro, Panel, Sparkline, StatusChip } from "../components/Ui";
import type { SmartMoneyEnvelope, TradersData } from "../types/api";

export function CopyTradersPage() {
  const res = useApi<SmartMoneyEnvelope<TradersData>>("/api/smart-money/traders", 30000);
  const data = res.data?.data;
  const bn = data?.binanceLead;
  const okx = data?.okxTraders || [];

  return (
    <div>
      <PageIntro
        kicker="MARKET & SMART MONEY / COPY TRADERS"
        title="带单员监控 · 币安熬鹰 & OKX 三家"
        description="来自 smart-money/aoying.db（每 3 分钟公开接口轮询），覆盖带单规模、跟单总盈亏、OKX 实时持仓与历史平仓战绩。"
        actions={
          <button className="button" onClick={res.refresh}>
            <RefreshCw size={12} /> 刷新带单员
          </button>
        }
      />

      {bn ? (
        <Panel
          kicker="BINANCE LEAD TRADER"
          title={`${bn.nickname} · ${bn.badge || "LEAD"}`}
          description={`更新于 ${formatRelative(bn.updatedAt)} · 仓位公开: ${bn.positionShow ? "是" : "否（隐藏持仓，监控指标与推文）"}`}
          edge="accent"
          right={<Sparkline values={bn.aumSpark} label="AUM trend" />}
        >
          <section className="metrics-strip" style={{ borderTop: 0 }}>
            <MetricItem label="AUM / 跟单规模" value={formatUsd(bn.aumUsd, true)} note={`跟单资金 ${formatUsd(bn.copyAumUsd, true)} · 名额 ${bn.slotsNow}/${bn.slotsMax}`} />
            <MetricItem label="跟单者累计盈亏" value={formatSignedUsd(bn.copierPnlTotalUsd, true)} note={`Sharpe ${bn.sharpe}`} tone={bn.copierPnlTotalUsd >= 0 ? "positive" : "negative"} />
            <MetricItem
              label="近 7 日表现"
              value={formatPct(bn.perf7?.roi)}
              note={`MDD ${bn.perf7?.mdd?.toFixed(1) ?? "—"}% · 胜率 ${bn.perf7?.winRate?.toFixed(1) ?? "—"}%`}
              tone={(bn.perf7?.roi ?? 0) >= 0 ? "positive" : "negative"}
            />
            <MetricItem
              label="近 30 日表现"
              value={formatPct(bn.perf30?.roi)}
              note={`PnL ${formatSignedUsd(bn.perf30?.pnl, true)}`}
              tone={(bn.perf30?.roi ?? 0) >= 0 ? "positive" : "negative"}
            />
          </section>
        </Panel>
      ) : null}

      <div className="grid-three section-gap">
        {okx.map((trader) => (
          <Panel
            key={trader.code}
            kicker={`OKX LEAD · ${trader.code.slice(0, 8)}`}
            title={trader.alias}
            description={trader.note}
            edge={trader.totalUplUsd >= 0 ? "accent" : "warn"}
            flush
            right={<StatusChip text={`${trader.positionCount} 仓`} tone="info" />}
          >
            <div style={{ padding: "12px 16px", display: "flex", justifyContent: "space-between", borderBottom: "1px solid var(--line)" }}>
              <span className="muted-text mono">保证金 {formatUsd(trader.totalMarginUsd, true)}</span>
              <strong className={`mono ${trader.totalUplUsd >= 0 ? "positive" : "negative"}`}>
                浮盈亏 {formatSignedUsd(trader.totalUplUsd)}
              </strong>
            </div>
            <div className="table-scroll" style={{ maxHeight: 280, overflowY: "auto" }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>合约</th>
                    <th>方向/杠杆</th>
                    <th className="right">浮盈亏</th>
                  </tr>
                </thead>
                <tbody>
                  {trader.positions.map((p, idx) => (
                    <tr key={`${p.instId}-${idx}`}>
                      <td>
                        <strong className="mono">{p.instId.replace("-USDT-SWAP", "")}</strong>
                        <div className="muted-text mono" style={{ fontSize: 10 }}>
                          均 {formatPrice(p.openAvgPx)} / 现 {formatPrice(p.markPx)}
                        </div>
                      </td>
                      <td className="mono">
                        <StatusChip text={`${p.posSide} ${p.leverage}x`} tone={p.posSide === "long" ? "good" : p.posSide === "short" ? "bad" : "neutral"} />
                      </td>
                      <td className={`right mono ${p.uplUsd >= 0 ? "positive" : "negative"}`}>
                        <div>{formatSignedUsd(p.uplUsd)}</div>
                        <small>{formatPct(p.uplRatioPct)}</small>
                      </td>
                    </tr>
                  ))}
                  {trader.positions.length === 0 && (
                    <tr>
                      <td colSpan={3}>
                        <EmptyState title="当前空仓" description={`更新于 ${formatRelative(trader.updatedAt)}`} />
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </Panel>
        ))}
      </div>

      <div className="grid-two section-gap">
        <Panel kicker="OKX CLOSED TRADES" title="近期带单员平仓战绩" flush>
          <div className="table-scroll" style={{ maxHeight: 380, overflowY: "auto" }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>平仓时间</th>
                  <th>带单员</th>
                  <th>合约</th>
                  <th className="right">已实现盈亏</th>
                  <th className="right">收益率</th>
                </tr>
              </thead>
              <tbody>
                {(data?.recentCloses || []).slice(0, 30).map((c) => (
                  <tr key={c.id}>
                    <td className="mono">{formatLocalTime(c.closeTime)}</td>
                    <td><strong>{c.alias}</strong></td>
                    <td className="mono">{c.instId}</td>
                    <td className={`right mono ${c.pnlUsd >= 0 ? "positive" : "negative"}`}>{formatSignedUsd(c.pnlUsd)}</td>
                    <td className={`right mono ${c.pnlRatioPct >= 0 ? "positive" : "negative"}`}>{formatPct(c.pnlRatioPct)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>

        <Panel kicker="TRADER POSTS" title="熬鹰近期动态" flush>
          <div style={{ padding: 14, maxHeight: 380, overflowY: "auto" }} className="intel-feed">
            {(data?.posts || []).slice(0, 10).map((p) => (
              <article className="intel-card" key={p.id}>
                <div className="intel-card__meta">
                  <span className="mono muted-text">{formatLocalTime(p.postedAt)}</span>
                  {p.url ? <a className="button" href={p.url} target="_blank" rel="noreferrer">原文 ↗</a> : null}
                </div>
                <p className="intel-card__body">{p.text}</p>
              </article>
            ))}
          </div>
        </Panel>
      </div>
    </div>
  );
}
