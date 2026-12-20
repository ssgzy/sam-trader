import { useMemo, useState } from "react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice, formatRelative, formatSignedUsd, formatUsd } from "../lib/format";
import { EmptyState, MetricItem, PageIntro, Panel, RefreshButton, Sparkline, StatusChip } from "../components/Ui";
import type { BinanceTraderItem, SmartMoneyEnvelope, TradersData } from "../types/api";

function traderCategoryLabel(cat?: string): string {
  if (cat === "famous_trader") return "知名交易员";
  if (cat === "binance_lead") return "币安带单";
  if (cat === "okx_lead" || cat === "copy_trader") return "OKX 带单";
  if (cat === "smart_money") return "聪明钱";
  return cat || "带单员";
}

export function CopyTradersPage() {
  const [okxOnlyOpen, setOkxOnlyOpen] = useState<boolean>(false);
  const [bnOnlyVisible, setBnOnlyVisible] = useState<boolean>(false);
  const res = useApi<SmartMoneyEnvelope<TradersData>>("/api/smart-money/traders", 30000);
  const data = res.data?.data;

  const binanceTraders: BinanceTraderItem[] = useMemo(() => {
    if (data?.binanceTraders && data.binanceTraders.length > 0) return data.binanceTraders;
    return data?.binanceLead ? [data.binanceLead] : [];
  }, [data]);
  const filteredBinance = useMemo(
    () => (bnOnlyVisible ? binanceTraders.filter((b) => b.positionShow || (b.positions?.length ?? 0) > 0) : binanceTraders),
    [binanceTraders, bnOnlyVisible]
  );

  const okx = data?.okxTraders || [];
  const filteredOkx = useMemo(
    () => (okxOnlyOpen ? okx.filter((t) => t.positionCount > 0) : okx),
    [okx, okxOnlyOpen]
  );

  const totalBnAum = binanceTraders.reduce((acc, b) => acc + b.aumUsd, 0);
  const okxWithPos = okx.filter((t) => t.positionCount > 0).length;
  const bnWithPos = binanceTraders.filter((t) => (t.positionCount ?? t.positions?.length ?? 0) > 0).length;
  const totalOpenPos =
    okx.reduce((acc, t) => acc + t.positionCount, 0) +
    binanceTraders.reduce((acc, t) => acc + (t.positionCount ?? t.positions?.length ?? 0), 0);

  return (
    <div>
      <PageIntro
        kicker="MARKET & SMART MONEY / COPY TRADERS"
        title={`带单员监控 · 币安 ${binanceTraders.length} 位 & OKX ${okx.length} 位`}
        description="来自 smart-money/aoying.db（公开接口自动轮询与节流），覆盖币安头部/知名带单员 AUM、胜率、公开持仓与 OKX 活跃带单员实时仓位与历史平仓战绩。"
        actions={
          <RefreshButton onRefresh={res.refresh} loading={res.loading} label="刷新带单员" />
        }
      />

      <section className="metrics-strip">
        <MetricItem
          label="BINANCE LEADS"
          value={binanceTraders.length}
          note={`合计 AUM ${formatUsd(totalBnAum, true)} · ${bnWithPos} 位公开持仓`}
        />
        <MetricItem
          label="OKX LEADS"
          value={okx.length}
          note={`${okxWithPos} 位当前持仓中 · ${okx.length - okxWithPos} 位空仓`}
        />
        <MetricItem
          label="LIVE POSITIONS"
          value={totalOpenPos}
          note="跨平台可观测持仓总数"
        />
        <MetricItem
          label="RECENT OKX CLOSES"
          value={(data?.recentCloses || []).length}
          note="近期平仓战绩入库记录"
        />
      </section>

      {binanceTraders.length > 0 ? (
        <div className="section-gap">
          <div className="filter-bar" style={{ marginBottom: 12 }}>
            <span className="eyebrow">BINANCE LEAD TRADERS ({filteredBinance.length} / {binanceTraders.length})</span>
            <button className={`button ${!bnOnlyVisible ? "active" : ""}`} onClick={() => setBnOnlyVisible(false)}>
              全部币安 ({binanceTraders.length})
            </button>
            <button className={`button ${bnOnlyVisible ? "active" : ""}`} onClick={() => setBnOnlyVisible(true)}>
              仅公开持仓 ({bnWithPos})
            </button>
          </div>
          <div style={{ display: "grid", gap: 16 }}>
          {filteredBinance.map((bn, idx) => {
            const allocEntries = Object.entries(bn.alloc || {}).sort((a, b) => b[1] - a[1]).slice(0, 6);
            const positions = bn.positions || [];
            return (
              <Panel
                key={bn.portfolioId || bn.nickname || idx}
                kicker={`BINANCE LEAD${bn.isPrimary ? " · PRIMARY" : ""}${bn.portfolioId ? ` · ${bn.portfolioId}` : ""}`}
                title={`${bn.alias && bn.alias !== bn.nickname ? `${bn.alias}（${bn.nickname}）` : bn.nickname}${bn.badge ? ` · ${bn.badge}` : ""}`}
                description={`${bn.note ? `${bn.note} · ` : ""}更新于 ${formatRelative(bn.updatedAt)}${bn.lastTradeAt ? ` · 最近成交 ${formatRelative(bn.lastTradeAt)}` : ""} · 仓位公开: ${bn.positionShow ? "是" : "否（隐藏持仓，监控指标与持仓占比）"}`}
                edge={bn.isPrimary ? "accent" : "info"}
                right={
                  <div className="tag-row" style={{ alignItems: "center" }}>
                    <StatusChip
                      text={traderCategoryLabel(bn.category)}
                      tone={bn.category === "famous_trader" ? "purple" : "info"}
                    />
                    {bn.tags?.slice(0, 3).map((t) => (
                      <span className="tag" key={t}>{t}</span>
                    ))}
                    {bn.aumSpark && bn.aumSpark.length >= 2 ? (
                      <Sparkline values={bn.aumSpark} label="AUM trend" />
                    ) : null}
                    {bn.url ? (
                      <a className="button" href={bn.url} target="_blank" rel="noreferrer">币安主页 ↗</a>
                    ) : null}
                  </div>
                }
              >
                <section className="metrics-strip" style={{ borderTop: 0 }}>
                  <MetricItem
                    label="AUM / 跟单规模"
                    value={formatUsd(bn.aumUsd, true)}
                    note={`跟单资金 ${formatUsd(bn.copyAumUsd, true)} · 名额 ${bn.slotsNow}/${bn.slotsMax}`}
                  />
                  <MetricItem
                    label="跟单者累计盈亏"
                    value={formatSignedUsd(bn.copierPnlTotalUsd, true)}
                    note={`Sharpe ${bn.sharpe}`}
                    tone={bn.copierPnlTotalUsd >= 0 ? "positive" : "negative"}
                  />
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

                {allocEntries.length > 0 ? (
                  <div className="tag-row" style={{ padding: "8px 16px", borderTop: "1px solid var(--line)" }}>
                    <span className="muted-text" style={{ fontSize: 11 }}>资产分布：</span>
                    {allocEntries.map(([sym, pct]) => (
                      <span className="tag" key={sym}>{sym} {pct.toFixed(1)}%</span>
                    ))}
                  </div>
                ) : null}

                {positions.length > 0 ? (
                  <div className="table-scroll" style={{ borderTop: "1px solid var(--line)", maxHeight: 280, overflowY: "auto" }}>
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>合约</th>
                          <th>方向 / 杠杆</th>
                          <th className="right">名义价值</th>
                          <th className="right">开仓均价 / 标记价</th>
                          <th className="right">浮盈亏 (USD)</th>
                        </tr>
                      </thead>
                      <tbody>
                        {positions.map((pos, pIdx) => (
                          <tr key={`${pos.symbol}-${pIdx}`}>
                            <td><strong className="mono">{pos.symbol}</strong></td>
                            <td>
                              <StatusChip
                                text={`${pos.positionSide.toUpperCase()} ${pos.leverage ? `${pos.leverage}x` : ""}`}
                                tone={pos.positionSide === "long" ? "good" : "bad"}
                              />
                            </td>
                            <td className="right mono">{formatUsd(pos.notionalUsd, true)}</td>
                            <td className="right mono">
                              {formatPrice(pos.entryPrice)} / {formatPrice(pos.markPrice)}
                            </td>
                            <td className={`right mono ${pos.unrealizedProfitUsd >= 0 ? "positive" : "negative"}`}>
                              {formatSignedUsd(pos.unrealizedProfitUsd)}
                              {pos.roePct !== null ? <small style={{ marginLeft: 6 }}>({formatPct(pos.roePct)})</small> : null}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : null}
              </Panel>
            );
          })}
          </div>
        </div>
      ) : null}

      <div className="section-gap">
        <div className="filter-bar" style={{ marginBottom: 12 }}>
          <span className="eyebrow">OKX LEAD TRADERS ({filteredOkx.length} / {okx.length})</span>
          <button className={`button ${!okxOnlyOpen ? "active" : ""}`} onClick={() => setOkxOnlyOpen(false)}>
            全部 OKX ({okx.length})
          </button>
          <button className={`button ${okxOnlyOpen ? "active" : ""}`} onClick={() => setOkxOnlyOpen(true)}>
            仅持仓中 ({okxWithPos})
          </button>
        </div>

        <div className="grid-three">
          {filteredOkx.map((trader) => (
            <Panel
              key={trader.code}
              kicker={`OKX LEAD · ${trader.code.slice(0, 8)}`}
              title={trader.alias}
              description={trader.note}
              edge={trader.positionCount > 0 ? (trader.totalUplUsd >= 0 ? "accent" : "warn") : "info"}
              flush
              right={
                <div className="tag-row">
                  <StatusChip text={`${trader.positionCount} 仓`} tone={trader.positionCount > 0 ? "info" : "neutral"} />
                  {trader.url ? (
                    <a className="button" href={trader.url} target="_blank" rel="noreferrer">↗</a>
                  ) : null}
                </div>
              }
            >
              {trader.tags && trader.tags.length > 0 ? (
                <div className="tag-row" style={{ padding: "8px 16px", borderBottom: "1px solid var(--line)" }}>
                  {trader.tags.slice(0, 4).map((t) => (
                    <span className="tag" key={t}>{t}</span>
                  ))}
                </div>
              ) : null}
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
      </div>

      <div className="grid-two section-gap">
        <Panel kicker="OKX CLOSED TRADES" title="近期带单员平仓战绩（Top 60）" flush>
          <div className="table-scroll" style={{ maxHeight: 420, overflowY: "auto" }}>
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
                {(data?.recentCloses || []).slice(0, 60).map((c) => (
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
          <div style={{ padding: 14, maxHeight: 420, overflowY: "auto" }} className="intel-feed">
            {(data?.posts || []).slice(0, 12).map((p) => (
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
