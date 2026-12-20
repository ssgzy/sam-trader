import { useMemo, useState } from "react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice, formatRelative, formatSignedUsd, formatUsd } from "../lib/format";
import { EmptyState, MetricItem, PageIntro, Panel, RefreshButton, StatusChip } from "../components/Ui";
import type { SmartMoneyEnvelope, WhalesData } from "../types/api";

type CategoryFilter = "all" | "famous_trader" | "smart_money" | "whale" | "market_maker" | "archive";

const CATEGORY_LABEL: Record<string, string> = {
  famous_trader: "知名交易员",
  smart_money: "聪明钱",
  whale: "大户巨鲸",
  market_maker: "做市库存",
  archive: "静默样本",
};

function categoryTone(cat?: string): "purple" | "info" | "good" | "warn" | "neutral" {
  switch (cat) {
    case "famous_trader":
      return "purple";
    case "smart_money":
      return "good";
    case "whale":
      return "info";
    case "market_maker":
      return "warn";
    default:
      return "neutral";
  }
}

function activityTone(st?: string): "good" | "info" | "warn" | "neutral" {
  if (st === "active") return "good";
  if (st === "recent") return "info";
  if (st === "dormant") return "warn";
  return "neutral";
}

function activityLabel(st?: string, mode?: string): string {
  if (mode === "silent" || st === "archived") return "静默归档";
  if (st === "active") return "7日活跃";
  if (st === "recent") return "30日活跃";
  if (mode === "wake") return "休眠唤醒监控";
  return "近期静默";
}

export function WhaleWatchPage() {
  const [selectedAlias, setSelectedAlias] = useState<string>("");
  const [categoryFilter, setCategoryFilter] = useState<CategoryFilter>("all");
  const [activeOnly, setActiveOnly] = useState<boolean>(false);
  const [hideSilent, setHideSilent] = useState<boolean>(false);

  const res = useApi<SmartMoneyEnvelope<WhalesData>>("/api/smart-money/whales", 30000);
  const data = res.data?.data;
  const whales = data?.whales || [];
  const summary = data?.summary;

  const filteredWhales = useMemo(() => {
    return whales.filter((w) => {
      if (hideSilent && w.mode === "silent") return false;
      if (activeOnly && w.activityStatus !== "active") return false;
      if (categoryFilter !== "all" && (w.category || "whale") !== categoryFilter) return false;
      return true;
    });
  }, [whales, categoryFilter, activeOnly, hideSilent]);

  const activeWhale = useMemo(
    () =>
      filteredWhales.find((w) => w.alias === selectedAlias) ||
      filteredWhales[0] ||
      whales[0] ||
      null,
    [filteredWhales, whales, selectedAlias]
  );

  const totalAccount = whales.reduce((acc, w) => acc + w.accountValueUsd, 0);
  const totalPositions = whales.reduce((acc, w) => acc + w.positionCount, 0);
  const totalUpnl = whales.reduce((acc, w) => acc + w.totalUnrealizedPnlUsd, 0);

  const activeCount = summary?.activeCount ?? whales.filter((w) => w.mode !== "silent" && w.mode !== "wake").length;
  const wakeCount = summary?.wakeCount ?? whales.filter((w) => w.mode === "wake").length;
  const silentCount = summary?.silentCount ?? whales.filter((w) => w.mode === "silent").length;
  const recent7dCount = summary?.recentActive7dCount ?? whales.filter((w) => w.activityStatus === "active").length;
  const catCounts = summary?.categoryCounts || {};

  return (
    <div>
      <PageIntro
        kicker="MARKET & SMART MONEY / WHALE WATCH"
        title="Hyperliquid 链上巨鲸、聪明钱与知名交易员持仓"
        description={`实时映射 smart-money/wallets.db（共 ${whales.length} 个追踪地址，${recent7dCount} 个近 7 日活跃成交），覆盖头部榜聪明钱、链上大户、做市库存与实名知名交易员，支持多地址共振与分钱包仓位拆解。`}
        actions={
          <RefreshButton onRefresh={res.refresh} loading={res.loading} label="刷新巨鲸快照" />
        }
      />

      <section className="metrics-strip">
        <MetricItem
          label="TRACKED WHALES"
          value={whales.length}
          note={`${activeCount} 活跃监控 · ${wakeCount} 唤醒 · ${silentCount} 静默`}
        />
        <MetricItem
          label="7D ACTIVE / EQUITY"
          value={`${recent7dCount} 活跃 · ${formatUsd(totalAccount, true)}`}
          note="近 7 日有链上成交 · 总权益"
        />
        <MetricItem label="ACTIVE POSITIONS" value={totalPositions} note="跨地址实时持仓总数" />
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
              {(data?.consensus || []).slice(0, 18).map((c) => (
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
        <Panel
          kicker="WHALE & FAMOUS TRADER ROSTER"
          title={`追踪地址矩阵（匹配 ${filteredWhales.length} / ${whales.length}）`}
          description="点击任意地址查看下方完整仓位、开仓均价、强平价与活跃度详情"
          edge="info"
        >
          <div className="filter-bar" style={{ marginBottom: 12 }}>
            <button className={`button ${categoryFilter === "all" ? "active" : ""}`} onClick={() => setCategoryFilter("all")}>
              全部 ({whales.length})
            </button>
            {(["famous_trader", "smart_money", "whale", "market_maker", "archive"] as const).map((cat) => {
              const cnt = catCounts[cat] ?? whales.filter((w) => (w.category || "whale") === cat).length;
              if (cnt === 0) return null;
              return (
                <button
                  key={cat}
                  className={`button ${categoryFilter === cat ? "active" : ""}`}
                  onClick={() => setCategoryFilter(cat)}
                >
                  {CATEGORY_LABEL[cat]} ({cnt})
                </button>
              );
            })}
            <button className={`button ${activeOnly ? "active" : ""}`} onClick={() => setActiveOnly((v) => !v)}>
              仅 7 日活跃 ({recent7dCount})
            </button>
            <button className={`button ${hideSilent ? "active" : ""}`} onClick={() => setHideSilent((v) => !v)}>
              {hideSilent ? "已隐藏静默" : "隐藏静默样本"}
            </button>
          </div>

          <div className="tabs" style={{ flexWrap: "wrap", gap: 8 }}>
            {filteredWhales.map((w) => (
              <button
                key={w.alias}
                className={`tab-btn ${activeWhale?.alias === w.alias ? "active" : ""}`}
                onClick={() => setSelectedAlias(w.alias)}
                style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
              >
                <span>{w.alias}</span>
                <span className="muted-text" style={{ fontSize: 11 }}>
                  {CATEGORY_LABEL[w.category || "whale"] || w.role}
                </span>
                <span className="mono" style={{ fontSize: 11 }}>
                  {formatUsd(w.accountValueUsd, true)}
                </span>
                {w.activityStatus === "active" ? (
                  <span className="tag good" style={{ padding: "1px 5px", fontSize: 10 }}>7D</span>
                ) : w.mode === "wake" ? (
                  <span className="tag" style={{ padding: "1px 5px", fontSize: 10 }}>WAKE</span>
                ) : w.mode === "silent" ? (
                  <span className="tag" style={{ padding: "1px 5px", fontSize: 10 }}>SILENT</span>
                ) : null}
              </button>
            ))}
          </div>
        </Panel>

        {activeWhale ? (
          <Panel
            className="section-gap"
            kicker={`WHALE DETAIL · ${activeWhale.shortAddress}${activeWhale.source ? ` · ${activeWhale.source}` : ""}`}
            title={`${activeWhale.alias}（${activeWhale.role}）`}
            description={activeWhale.note}
            edge="accent"
            flush
            right={
              <div className="tag-row">
                <StatusChip
                  text={CATEGORY_LABEL[activeWhale.category || "whale"] || activeWhale.category || "巨鲸"}
                  tone={categoryTone(activeWhale.category)}
                />
                <StatusChip
                  text={activityLabel(activeWhale.activityStatus, activeWhale.mode)}
                  tone={activityTone(activeWhale.activityStatus)}
                />
                <StatusChip text={`每 ${activeWhale.everyMin}m`} tone="info" />
                <StatusChip
                  text={activeWhale.lastFillAt ? `末次成交 ${formatRelative(activeWhale.lastFillAt)}` : "暂无成交记录"}
                  tone={activeWhale.activityStatus === "active" ? "good" : "neutral"}
                />
                {activeWhale.xHandle ? (
                  <a
                    className="button"
                    href={`https://x.com/${activeWhale.xHandle}`}
                    target="_blank"
                    rel="noreferrer"
                  >
                    @{activeWhale.xHandle} ↗
                  </a>
                ) : null}
              </div>
            }
          >
            {activeWhale.tags && activeWhale.tags.length > 0 ? (
              <div className="tag-row" style={{ padding: "8px 16px", borderBottom: "1px solid var(--line)" }}>
                {activeWhale.tags.map((t) => (
                  <span className="tag" key={t}>{t}</span>
                ))}
                <span className="muted-text mono" style={{ marginLeft: "auto", fontSize: 11 }}>
                  快照更新：{activeWhale.updatedAt ? formatRelative(activeWhale.updatedAt) : "无快照"}
                </span>
              </div>
            ) : null}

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
                        <EmptyState title="当前无活跃持仓" description="该地址当前处于空仓、等待入场或静默归档状态。" />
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
        <Panel kicker="RECENT FILLS" title="最新链上成交流水（Top 80）" flush>
          <div className="table-scroll" style={{ maxHeight: 440, overflowY: "auto" }}>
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
                {(data?.recentFills || []).slice(0, 80).map((f) => (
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
          <div className="table-scroll" style={{ maxHeight: 440, overflowY: "auto" }}>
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
                {(data?.recentLedger || []).slice(0, 40).map((l, i) => (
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
