import { useMemo, useState } from "react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatRelative } from "../lib/format";
import { EmptyState, MetricItem, PageIntro, Panel, RefreshButton, StatusChip } from "../components/Ui";
import type { IntelData, SmartMoneyEnvelope } from "../types/api";

type ChannelFilter = "all" | "public_news" | "commercial_news" | "xmon" | "viral_trader" | "tg_watch";

export function IntelPage() {
  const [channel, setChannel] = useState<ChannelFilter>("all");
  const [sourceFilter, setSourceFilter] = useState<string>("ALL");
  const [urgentOnly, setUrgentOnly] = useState<boolean>(false);
  const [query, setQuery] = useState<string>("");

  const res = useApi<SmartMoneyEnvelope<IntelData>>("/api/smart-money/intel?limit=300", 30000);
  const data = res.data?.data;

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (data?.items || []).filter((item) => {
      if (channel === "viral_trader") {
        if (item.sourceCategory !== "viral_trader") return false;
      } else if (channel !== "all" && item.channel !== channel) {
        return false;
      }
      if (sourceFilter !== "ALL" && item.source !== sourceFilter) return false;
      if (urgentOnly && !item.urgent) return false;
      if (q && !item.text.toLowerCase().includes(q) && !item.symbols.some((s) => s.toLowerCase().includes(q))) {
        return false;
      }
      return true;
    });
  }, [data, channel, sourceFilter, urgentOnly, query]);

  const sourceNames = useMemo(() => ["ALL", ...(data?.sources.map((s) => s.source) || [])], [data]);
  const adapters = data?.commercialFeedStatus.adapters || [];
  const activePublicCount = adapters.filter((a) => a.tier === "public" && a.active).length;
  const activeCommercialCount = adapters.filter((a) => a.tier === "commercial" && a.active).length;

  return (
    <div>
      <PageIntro
        kicker="INTELLIGENCE & RESEARCH / NEWS & INTEL"
        title="News & On-Chain Intelligence Feed"
        description="零密钥公共新闻源（Yahoo Finance 标的快讯 + Fed/SEC 官方 RSS + Crypto RSS）与链上 xmon 情报实时融合，预留 Benzinga / Polygon / NewsAPI 宿主机热插拔适配器。"
        actions={
          <RefreshButton onRefresh={res.refresh} loading={res.loading} label="刷新情报流" />
        }
      />

      <section className="metrics-strip">
        <MetricItem
          label="CAPTURED INTEL"
          value={data?.summary.totalItems ?? "—"}
          note={`公共新闻 ${data?.summary.publicNewsItems ?? 0} 条 · 全渠道汇聚`}
        />
        <MetricItem
          label="URGENT ALERTS"
          value={data?.summary.urgentItems ?? 0}
          note="命中黑客/清算/宏观/监管或交易门控"
          tone={(data?.summary.urgentItems ?? 0) > 0 ? "warning-text" : ""}
        />
        <MetricItem
          label="PUBLIC / COMMERCIAL ADAPTERS"
          value={`${activePublicCount} 公共 · ${activeCommercialCount} 商业`}
          note={activeCommercialCount > 0 ? "商业实时源已激活" : "商业源待配置 news-provider.env"}
          tone={activePublicCount > 0 ? "positive" : "warning-text"}
        />
        <MetricItem
          label="LATEST ARRIVAL"
          value={formatRelative(data?.summary.latestAt)}
          note={formatLocalTime(data?.summary.latestAt)}
        />
      </section>

      <div className="grid-two section-gap">
        <Panel kicker="LIVE MULTI-SOURCE FEED" title={`实时情报流（匹配 ${filtered.length} 条）`} edge="accent">
          <div className="filter-bar">
            <button className={`button ${channel === "all" ? "active" : ""}`} onClick={() => setChannel("all")}>全部</button>
            <button className={`button ${channel === "public_news" ? "active" : ""}`} onClick={() => setChannel("public_news")}>
              公共新闻 ({data?.summary.publicNewsItems ?? 0})
            </button>
            {activeCommercialCount > 0 ? (
              <button className={`button ${channel === "commercial_news" ? "active" : ""}`} onClick={() => setChannel("commercial_news")}>
                商业快讯
              </button>
            ) : null}
            <button className={`button ${channel === "xmon" ? "active" : ""}`} onClick={() => setChannel("xmon")}>链上 X 源</button>
            <button className={`button ${channel === "viral_trader" ? "active" : ""}`} onClick={() => setChannel("viral_trader")}>
              知名交易员 ({data?.summary.viralTraderItems ?? 0})
            </button>
            <button className={`button ${channel === "tg_watch" ? "active" : ""}`} onClick={() => setChannel("tg_watch")}>公开社群</button>
            <button className={`button ${urgentOnly ? "active" : ""}`} onClick={() => setUrgentOnly((v) => !v)}>
              仅紧急 ({data?.summary.urgentItems ?? 0})
            </button>
            <select className="select-field" value={sourceFilter} onChange={(e) => setSourceFilter(e.target.value)}>
              {sourceNames.map((s) => (
                <option key={s} value={s}>{s === "ALL" ? "全部来源" : s}</option>
              ))}
            </select>
            <input
              className="input-field"
              placeholder="搜索关键词或标的（如 BTC / NVDA / FOMC / hack）"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>

          <div className="intel-feed" style={{ maxHeight: 660, overflowY: "auto" }}>
            {filtered.map((item) => (
              <article className={`intel-card ${item.urgent ? "urgent" : ""}`} key={item.id}>
                <div className="intel-card__meta">
                  <div className="tag-row">
                    <StatusChip
                      text={item.source}
                      tone={
                        item.urgent
                          ? "bad"
                          : item.channel === "public_news" || item.channel === "commercial_news"
                          ? "good"
                          : item.channel === "tg_watch"
                          ? "purple"
                          : "info"
                      }
                    />
                    {item.sourceCategory === "viral_trader" ? <StatusChip text="知名交易员" tone="purple" /> : null}
                    {item.sourceTags?.slice(0, 2).map((t) => <span className="tag" key={t}>{t}</span>)}
                    {item.category ? <span className="tag">{item.category}</span> : null}
                    {item.sentiment && item.sentiment !== "neutral" ? (
                      <StatusChip text={item.sentiment.toUpperCase()} tone={item.sentiment === "positive" ? "good" : "bad"} />
                    ) : null}
                    {item.urgent ? <StatusChip text="URGENT" tone="bad" /> : null}
                    {item.symbols.map((sym) => <span className="tag" key={sym}>{sym}</span>)}
                  </div>
                  <div className="tag-row">
                    <span className="mono muted-text">{formatLocalTime(item.time)} ({formatRelative(item.time)})</span>
                    {item.url ? <a className="button" href={item.url} target="_blank" rel="noreferrer">原文 ↗</a> : null}
                  </div>
                </div>
                <p className="intel-card__body">{item.text}</p>
                {item.urgentMatches.length > 0 ? (
                  <div className="tag-row">
                    {item.urgentMatches.map((m) => <span className="tag bad" key={m}>命中: {m}</span>)}
                  </div>
                ) : null}
              </article>
            ))}
            {filtered.length === 0 && (
              <EmptyState title="没有匹配的情报" description="尝试清空筛选条件或关键词。" />
            )}
          </div>
        </Panel>

        <div style={{ display: "grid", gap: 16, alignContent: "start" }}>
          <Panel
            kicker="NEWS PROVIDER ADAPTERS · 零密钥 + 热插拔"
            title="公共与商业新闻源适配器状态"
            description={data?.commercialFeedStatus.note || "每 15 分钟由宿主机 sam-intel-ingestor.timer 采集入 intel_hot.sqlite"}
            edge={activePublicCount > 0 ? "accent" : "warn"}
            flush
          >
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>适配器</th>
                    <th>层级</th>
                    <th className="right">本轮抓取</th>
                    <th className="right">状态</th>
                  </tr>
                </thead>
                <tbody>
                  {adapters.map((a) => (
                    <tr key={a.provider}>
                      <td>
                        <strong>{a.displayName}</strong>
                        <div className="mono muted-text" style={{ fontSize: 11 }}>
                          {a.envKeyName ? `Key: ${a.envKeyName}` : "零密钥公开源"}
                        </div>
                      </td>
                      <td>
                        <span className="tag">{a.tier === "public" ? "PUBLIC" : "COMMERCIAL"}</span>
                      </td>
                      <td className="right mono">{a.itemsFetched}</td>
                      <td className="right">
                        <StatusChip
                          text={
                            a.status === "active"
                              ? "LIVE"
                              : a.status === "awaiting_key"
                              ? "待接 Key"
                              : a.status.toUpperCase()
                          }
                          tone={a.status === "active" ? "good" : a.status === "awaiting_key" ? "warn" : "bad"}
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div style={{ padding: "10px 14px", borderTop: "1px solid var(--line)", fontSize: 11.5 }} className="muted-text">
              商业热插拔路径（宿主机独占 `0600`，零容器挂载）：<code className="mono">{data?.commercialFeedStatus.secretEnvPath || "/srv/sam-trader/secrets/news-provider.env"}</code>
            </div>
          </Panel>

          <Panel kicker="SOURCE FRESHNESS" title="情报源活跃度与最新抓取" edge="info" flush>
            <div className="table-scroll" style={{ maxHeight: 360, overflowY: "auto" }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>情报源</th>
                    <th>渠道</th>
                    <th className="right">条数</th>
                    <th className="right">最新动态</th>
                  </tr>
                </thead>
                <tbody>
                  {(data?.sources || []).map((s) => (
                    <tr key={`${s.channel}-${s.source}`}>
                      <td><strong>{s.source}</strong></td>
                      <td>
                        <span className="tag">
                          {s.category === "viral_trader" ? "知名交易员" : s.channel}
                        </span>
                      </td>
                      <td className="right mono">{s.count}</td>
                      <td className="right mono">{formatRelative(s.latestAt)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>
        </div>
      </div>
    </div>
  );
}
