import { useMemo, useState } from "react";
import { RefreshCw } from "lucide-react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatRelative } from "../lib/format";
import { EmptyState, MetricItem, PageIntro, Panel, PlannedBanner, StatusChip } from "../components/Ui";
import type { IntelData, SmartMoneyEnvelope } from "../types/api";

export function IntelPage() {
  const [channel, setChannel] = useState<"all" | "xmon" | "tg_watch">("all");
  const [sourceFilter, setSourceFilter] = useState<string>("ALL");
  const [urgentOnly, setUrgentOnly] = useState<boolean>(false);
  const [query, setQuery] = useState<string>("");

  const res = useApi<SmartMoneyEnvelope<IntelData>>("/api/smart-money/intel", 30000);
  const data = res.data?.data;

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (data?.items || []).filter((item) => {
      if (channel !== "all" && item.channel !== channel) return false;
      if (sourceFilter !== "ALL" && item.source !== sourceFilter) return false;
      if (urgentOnly && !item.urgent) return false;
      if (q && !item.text.toLowerCase().includes(q) && !item.symbols.some((s) => s.toLowerCase().includes(q))) {
        return false;
      }
      return true;
    });
  }, [data, channel, sourceFilter, urgentOnly, query]);

  const sourceNames = useMemo(() => ["ALL", ...(data?.sources.map((s) => s.source) || [])], [data]);

  return (
    <div>
      <PageIntro
        kicker="INTELLIGENCE & RESEARCH / NEWS & INTEL"
        title="News & On-Chain Intelligence Feed"
        description="真实接入 smart-money 六大链上情报源（Lookonchain / Ai姨 / 余烬 / Onchain Lens / ZachXBT / Whale Alert）与 tg-watch 群管消息，预留 Phase 3 商业实时快讯适配器插槽。"
        actions={
          <button className="button" onClick={res.refresh}>
            <RefreshCw size={12} /> 刷新情报流
          </button>
        }
      />

      <PlannedBanner
        phase="Phase 3"
        title="可插拔商业实时新闻源（news_public）待接入 API Key"
        description={data?.commercialFeedStatus.note || "将支持 Benzinga / Polygon / NewsAPI 商业实时快讯适配器，并同步流入 Timetable 与 Event Study 引擎。"}
        tags={data?.commercialFeedStatus.supportedAdapters || ["Benzinga", "Polygon", "NewsAPI"]}
      />

      <section className="metrics-strip section-gap">
        <MetricItem label="CAPTURED INTEL" value={data?.summary.totalItems ?? "—"} note="当前窗口汇聚总数" />
        <MetricItem
          label="URGENT ALERTS"
          value={data?.summary.urgentItems ?? 0}
          note="命中黑客/清算/脱锚或交易门控"
          tone={(data?.summary.urgentItems ?? 0) > 0 ? "warning-text" : ""}
        />
        <MetricItem label="ACTIVE SOURCES" value={data?.summary.activeSources ?? 0} note="链上 X 源 + TG Watch" tone="positive" />
        <MetricItem label="LATEST ARRIVAL" value={formatRelative(data?.summary.latestAt)} note={formatLocalTime(data?.summary.latestAt)} />
      </section>

      <div className="grid-two section-gap">
        <Panel kicker="LIVE FEED" title={`实时情报流（匹配 ${filtered.length} 条）`} edge="accent">
          <div className="filter-bar">
            <button className={`button ${channel === "all" ? "active" : ""}`} onClick={() => setChannel("all")}>全部</button>
            <button className={`button ${channel === "xmon" ? "active" : ""}`} onClick={() => setChannel("xmon")}>链上 X 源</button>
            <button className={`button ${channel === "tg_watch" ? "active" : ""}`} onClick={() => setChannel("tg_watch")}>TG 群管</button>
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
              placeholder="搜索关键词或标的（如 BTC / ETH / hack）"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>

          <div className="intel-feed" style={{ maxHeight: 620, overflowY: "auto" }}>
            {filtered.map((item) => (
              <article className={`intel-card ${item.urgent ? "urgent" : ""}`} key={item.id}>
                <div className="intel-card__meta">
                  <div className="tag-row">
                    <StatusChip text={item.source} tone={item.urgent ? "bad" : item.channel === "tg_watch" ? "purple" : "info"} />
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

        <Panel kicker="SOURCE FRESHNESS" title="情报源活跃度与最新抓取" edge="info" flush>
          <div className="table-scroll">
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
                  <tr key={s.source}>
                    <td><strong>{s.source}</strong></td>
                    <td><span className="tag">{s.channel}</span></td>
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
  );
}
