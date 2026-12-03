import { useMemo, useState } from "react";
import { RefreshCw } from "lucide-react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice, formatRelative, formatSignedUsd, formatUsd } from "../lib/format";
import { EmptyState, MetricItem, PageIntro, Panel, StatusChip } from "../components/Ui";
import type { SmartMoneyEnvelope, WhalesData } from "../types/api";

export function WhaleWatchPage() {
  const [selectedAlias, setSelectedAlias] = useState<string>("鲸A");
  const res = useApi<SmartMoneyEnvelope<WhalesData>>("/api/smart-money/whales", 30000);
  const data = res.data?.data;
  const whales = data?.whales || [];
  const activeWhale = useMemo(
    () => whales.find((w) => w.alias === selectedAlias) || whales[0] || null,
    [whales, selectedAlias]
  );

  const totalAccount = whales.reduce((acc, w) => acc + w.accountValueUsd, 0);
  const totalPositions = whales.reduce((acc, w) => acc + w.positionCount, 0);
  const totalUpnl = whales.reduce((acc, w) => acc + w.totalUnrealizedPnlUsd, 0);

  return (
    <div>
      <PageIntro
        kicker="MARKET & SMART MONEY / WHALE WATCH"
        title="Hyperliquid 链上巨鲸持仓与资金流水"
        description="实时映射 smart-money/wallets.db（5 个重点追踪地址、45 万+ 成交与出入金流水），支持多地址共振观察与分钱包仓位拆解。"
        actions={
          <button className="button" onClick={res.refresh}>
            <RefreshCw size={12} /> 刷新巨鲸快照
          </button>
        }
      />

      <section className="metrics-strip">
        <MetricItem label="TRACKED WHALES" value={whales.length} note="4 活跃追踪 + 1 静默研究样本" />
        <MetricItem label="TOTAL EQUITY" value={formatUsd(totalAccount, true)} note="Hyperliquid 账户总权益" />
        <MetricItem label="ACTIVE POSITIONS" value={totalPositions} note="跨地址持仓总数" />
        <MetricItem
          label="AGGREGATE UPNL"
          value={formatSignedUsd(totalUpnl, true)}
          note="未实现浮动盈亏汇总"
          tone={totalUpnl >= 0 ? "positive" : "negative"}
        />
      </section>

      <Panel
        className="section-gap"
        kicker="MULTI-WHALE CONSENSUS"
        title="活跃巨鲸多空共振矩阵（单仓 ≥ $100K）"
        edge="info"
        flush
      >
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>币种</th>
                <th>偏向</th>
                <th className="right">多头名义额</th>
                <th className="right">空头名义额</th>
                <th className="right">净敞口</th>
                <th>参与巨鲸</th>
              </tr>
            </thead>
            <tbody>
              {(data?.consensus || []).slice(0, 12).map((c) => (
                <tr key={c.coin}>
                  <td><strong>{c.coin}</strong></td>
                  <td>
                    <StatusChip
                      text={c.bias === "long" ? `偏多 (${c.longCount}L/${c.shortCount}S)` : c.bias === "short" ? `偏空 (${c.longCount}L/${c.shortCount}S)` : `分歧 (${c.longCount}L/${c.shortCount}S)`}
                      tone={c.bias === "long" ? "good" : c.bias === "short" ? "bad" : "warn"}
                    />
                  </td>
                  <td className="right mono positive">{formatUsd(c.longNotionalUsd, true)}</td>
                  <td className="right mono negative">{formatUsd(c.shortNotionalUsd, true)}</td>
                  <td className={`right mono ${c.netNotionalUsd >= 0 ? "positive" : "negative"}`}>
                    <strong>{formatSignedUsd(c.netNotionalUsd, true)}</strong>
                  </td>
                  <td>
                    <div className="tag-row">
                      {c.whales.map((w, i) => (
                        <span className={`tag ${w.side === "long" ? "good" : "bad"}`} key={`${w.alias}-${i}`}>
                          {w.alias} {w.side === "long" ? "多" : "空"} {formatUsd(w.notionalUsd, true)}
                        </span>
                      ))}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>

      <div className="section-gap">
        <div className="tabs">
          {whales.map((w) => (
            <button
              key={w.alias}
              className={`tab-btn ${activeWhale?.alias === w.alias ? "active" : ""}`}
              onClick={() => setSelectedAlias(w.alias)}
            >
              {w.alias} · {w.role} ({formatUsd(w.accountValueUsd, true)})
            </button>
          ))}
        </div>

        {activeWhale ? (
          <Panel
            kicker={`WHALE DETAIL · ${activeWhale.shortAddress}`}
            title={`${activeWhale.alias}（${activeWhale.role}）`}
            description={activeWhale.note}
            edge="accent"
            flush
            right={
              <>
                <StatusChip text={`每 ${activeWhale.everyMin}m 抓取`} tone="info" />
                <StatusChip text={activeWhale.updatedAt ? `${formatRelative(activeWhale.updatedAt)}更新` : "无快照"} tone="good" />
              </>
            }
          >
            <div className="metrics-strip" style={{ borderTop: 0 }}>
              <MetricItem label="账户权益" value={formatUsd(activeWhale.accountValueUsd, true)} note={`模式: ${activeWhale.mode}`} />
              <MetricItem label="多头总名义" value={formatUsd(activeWhale.longNotionalUsd, true)} note="Active Longs" tone="positive" />
              <MetricItem label="空头总名义" value={formatUsd(activeWhale.shortNotionalUsd, true)} note="Active Shorts" tone="negative" />
              <MetricItem
                label="总浮盈亏"
                value={formatSignedUsd(activeWhale.totalUnrealizedPnlUsd, true)}
                note={`${activeWhale.positionCount} 个持仓`}
                tone={activeWhale.totalUnrealizedPnlUsd >= 0 ? "positive" : "negative"}
              />
            </div>

            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>币种</th>
                    <th>方向</th>
                    <th className="right">杠杆</th>
                    <th className="right">名义价值</th>
                    <th className="right">开仓均价</th>
                    <th className="right">强平价</th>
                    <th className="right">浮盈亏 (USD)</th>
                    <th className="right">ROE</th>
                  </tr>
                </thead>
                <tbody>
                  {activeWhale.positions.map((pos) => (
                    <tr key={`${pos.coin}-${pos.side}`}>
                      <td><strong>{pos.coin}</strong></td>
                      <td>
                        <StatusChip text={pos.side === "long" ? "LONG 多" : "SHORT 空"} tone={pos.side === "long" ? "good" : "bad"} />
                      </td>
                      <td className="right mono">{pos.leverage ? `${pos.leverage}x` : "—"}</td>
                      <td className="right mono"><strong>{formatUsd(pos.notionalUsd, true)}</strong></td>
                      <td className="right mono">{formatPrice(pos.entryPrice)}</td>
                      <td className="right mono muted-text">{pos.liqPrice ? formatPrice(pos.liqPrice) : "—"}</td>
                      <td className={`right mono ${pos.unrealizedPnlUsd >= 0 ? "positive" : "negative"}`}>
                        {formatSignedUsd(pos.unrealizedPnlUsd, true)}
                      </td>
                      <td className={`right mono ${pos.roePct >= 0 ? "positive" : "negative"}`}>
                        {formatPct(pos.roePct)}
                      </td>
                    </tr>
                  ))}
                  {activeWhale.positions.length === 0 && (
                    <tr>
                      <td colSpan={8}>
                        <EmptyState title="当前无活跃持仓" description="该地址当前处于空仓或归档静默状态。" />
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </Panel>
        ) : null}
      </div>

      <div className="grid-two section-gap">
        <Panel kicker="RECENT FILLS" title="最新链上成交流水（Top 40）" flush>
          <div className="table-scroll" style={{ maxHeight: 420, overflowY: "auto" }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>巨鲸</th>
                  <th>币种 / 动作</th>
                  <th className="right">价格</th>
                  <th className="right">名义额</th>
                  <th className="right">已实现 PnL</th>
                </tr>
              </thead>
              <tbody>
                {(data?.recentFills || []).slice(0, 40).map((f) => (
                  <tr key={f.tid}>
                    <td className="mono" style={{ whiteSpace: "nowrap" }}>{formatLocalTime(f.time)}</td>
                    <td><strong>{f.alias}</strong></td>
                    <td>
                      <strong>{f.coin}</strong> <span className="muted-text">{f.dir}</span>
                    </td>
                    <td className="right mono">{formatPrice(f.price)}</td>
                    <td className="right mono">{formatUsd(f.notionalUsd, true)}</td>
                    <td className={`right mono ${f.realizedPnlUsd > 0 ? "positive" : f.realizedPnlUsd < 0 ? "negative" : "muted-text"}`}>
                      {f.realizedPnlUsd !== 0 ? formatSignedUsd(f.realizedPnlUsd) : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>

        <Panel kicker="LEDGER FLOW" title="近期资金划转与出入金异动" flush>
          <div className="table-scroll" style={{ maxHeight: 420, overflowY: "auto" }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>巨鲸</th>
                  <th>类型</th>
                  <th className="right">金额 (USD)</th>
                </tr>
              </thead>
              <tbody>
                {(data?.recentLedger || []).slice(0, 30).map((l, i) => (
                  <tr key={`${l.hash}-${i}`}>
                    <td className="mono" style={{ whiteSpace: "nowrap" }}>{formatLocalTime(l.time)}</td>
                    <td><strong>{l.alias}</strong></td>
                    <td><span className="tag">{l.kind}</span></td>
                    <td className="right mono"><strong>{formatUsd(l.usd, true)}</strong></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>
      </div>
    </div>
  );
}
