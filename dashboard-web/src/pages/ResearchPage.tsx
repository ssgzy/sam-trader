import { useEffect, useMemo, useState } from "react";
import type { EChartsOption } from "echarts";
import { RefreshCw } from "lucide-react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatNumber, formatPct, formatPrice } from "../lib/format";
import { EChartBox } from "../components/EChartBox";
import { MetricItem, PageIntro, Panel, PlannedBanner, StatusChip } from "../components/Ui";
import type {
  ResearchBar,
  ResearchEnvelope,
  ResearchInstrument,
  ResearchMetric,
  ResearchStatusData,
} from "../types/api";

export function ResearchPage() {
  const [assetClass, setAssetClass] = useState<"equity" | "crypto">("equity");
  const [selectedId, setSelectedId] = useState<string>("equity:NVDA");

  const statusRes = useApi<ResearchEnvelope<ResearchStatusData>>("/api/research/status", 120000);
  const instRes = useApi<ResearchEnvelope<{ items: ResearchInstrument[] }>>(
    `/api/research/instruments?assetClass=${assetClass}&active=true&limit=40`,
    120000
  );

  const instruments = instRes.data?.data?.items || [];

  useEffect(() => {
    if (instruments.length > 0 && !instruments.some((i) => i.instrumentId === selectedId)) {
      setSelectedId(instruments[0].instrumentId);
    }
  }, [instruments, selectedId]);

  const encodedId = encodeURIComponent(selectedId);
  const barsRes = useApi<ResearchEnvelope<{ instrumentId: string; items: ResearchBar[] }>>(
    `/api/research/instruments/${encodedId}/bars?interval=1d&limit=30`,
    120000
  );
  const metricsRes = useApi<ResearchEnvelope<{ instrumentId: string; items: ResearchMetric[] }>>(
    `/api/research/instruments/${encodedId}/metrics?limit=16`,
    120000
  );

  const status = statusRes.data;
  const bars = useMemo(
    () => [...(barsRes.data?.data?.items || [])].sort((a, b) => Date.parse(a.openTime) - Date.parse(b.openTime)),
    [barsRes.data]
  );
  const metrics = metricsRes.data?.data?.items || [];
  const findMetric = (name: string) => metrics.find((m) => m.metricName === name)?.value;

  const chartOption: EChartsOption = useMemo(() => ({
    tooltip: { trigger: "axis" },
    grid: { left: 60, right: 20, top: 20, bottom: 28 },
    xAxis: { type: "category", data: bars.map((b) => b.openTime.slice(0, 10)), axisLabel: { color: "#8a9993", fontSize: 10 } },
    yAxis: { type: "value", scale: true, axisLabel: { color: "#8a9993", fontSize: 10 }, splitLine: { lineStyle: { color: "rgba(128,128,128,0.15)" } } },
    series: [
      {
        name: "日收盘价",
        type: "line",
        smooth: true,
        data: bars.map((b) => b.close),
        lineStyle: { color: "#4fe0a5", width: 2 },
        areaStyle: { color: "rgba(79,224,165,0.12)" },
      },
    ],
  }), [bars]);

  const refreshAll = () => {
    statusRes.refresh();
    instRes.refresh();
    barsRes.refresh();
    metricsRes.refresh();
  };

  return (
    <div>
      <PageIntro
        kicker="INTELLIGENCE & RESEARCH / RESEARCH & EVENT STUDY"
        title="Phase 4 不可变研究数据层 & Event Study 引擎"
        description="基于 /srv/sam-trader-data 不可变 Parquet + DuckDB 只读快照（as_of 防未来数据泄漏）；现已通过双写归档接入 26 只美股（含 ANT / SKHY）与 BTC/ETH 日线和指标。"
        actions={
          <button className="button" onClick={refreshAll}>
            <RefreshCw size={12} /> 刷新研究快照
          </button>
        }
      />

      <section className="metrics-strip">
        <MetricItem
          label="SNAPSHOT STATE"
          value={status ? status.sourceState.toUpperCase() : "—"}
          note={status ? (status.stale ? "已超过鲜度阈值" : "鲜度闸门通过（每日 02:17 刷新）") : "读取中…"}
          tone={status && !status.stale ? "positive" : "warning-text"}
        />
        <MetricItem
          label="AS OF (UTC)"
          value={status?.asOf ? status.asOf.slice(0, 10) : "—"}
          note={status?.asOf ? formatLocalTime(status.asOf) : "—"}
        />
        <MetricItem
          label="DUCKDB INSTRUMENTS / BARS"
          value={`${status?.data?.rowCounts?.instruments ?? 0} / ${status?.data?.rowCounts?.market_bars ?? 0}`}
          note={`指标行 ${status?.data?.rowCounts?.market_metrics ?? 0} · 含 26 美股 + 2 加密`}
          tone="positive"
        />
        <MetricItem
          label="EVENT STUDY OUTCOMES"
          value={status?.data?.rowCounts?.historical_outcomes ?? 0}
          note="Phase 3 接通商业新闻与巨鲸事件回算"
          tone="warning-text"
        />
      </section>

      <div className="grid-two section-gap">
        <Panel
          kicker="DUCKDB IMMUTABLE READ MODEL"
          title="已归档不可变市场日线（Crypto + US Equity）"
          edge="accent"
          right={
            <>
              <button
                className={`button ${assetClass === "equity" ? "active" : ""}`}
                onClick={() => { setAssetClass("equity"); setSelectedId("equity:NVDA"); }}
              >
                US Equity (26)
              </button>
              <button
                className={`button ${assetClass === "crypto" ? "active" : ""}`}
                onClick={() => { setAssetClass("crypto"); setSelectedId("crypto:BTC-USDT"); }}
              >
                Crypto (2)
              </button>
              <select className="select-field" value={selectedId} onChange={(e) => setSelectedId(e.target.value)}>
                {instruments.map((item) => (
                  <option key={item.instrumentId} value={item.instrumentId}>
                    {item.symbol} · {item.name}
                  </option>
                ))}
              </select>
            </>
          }
        >
          <div className="grid-three" style={{ marginBottom: 14 }}>
            <div className="kv-row"><span>最新价</span><strong className="mono">{formatPrice(findMetric("last_price") ?? bars.at(-1)?.close)}</strong></div>
            <div className="kv-row"><span>日涨跌</span><strong className="mono">{formatPct(findMetric("price_change_pct_24h"))}</strong></div>
            <div className="kv-row">
              <span>{assetClass === "equity" ? "20D波动 / RSI14" : "24H 成交额"}</span>
              <strong className="mono">
                {assetClass === "equity"
                  ? `${findMetric("volatility_20d") !== undefined ? `${findMetric("volatility_20d")?.toFixed(1)}%` : "—"} / ${findMetric("rsi_14") !== undefined ? findMetric("rsi_14")?.toFixed(1) : "—"}`
                  : formatNumber(findMetric("quote_volume_24h"), 2, true)}
              </strong>
            </div>
          </div>

          <EChartBox option={chartOption} height={220} />

          <div className="table-scroll" style={{ marginTop: 12 }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>UTC 日期</th>
                  <th className="right">Open</th>
                  <th className="right">High</th>
                  <th className="right">Low</th>
                  <th className="right">Close</th>
                  <th className="right">Volume</th>
                </tr>
              </thead>
              <tbody>
                {[...bars].reverse().map((b) => (
                  <tr key={b.barId}>
                    <td className="mono"><strong>{b.openTime.slice(0, 10)}</strong></td>
                    <td className="right mono">{formatNumber(b.open, 2)}</td>
                    <td className="right mono">{formatNumber(b.high, 2)}</td>
                    <td className="right mono">{formatNumber(b.low, 2)}</td>
                    <td className="right mono"><strong>{formatNumber(b.close, 2)}</strong></td>
                    <td className="right mono">{formatNumber(b.volume, 1, true)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>

        <Panel
          kicker="COVERAGE & PROVENANCE"
          title="数据覆盖度与溯源凭证"
          description={status?.data?.snapshotId ? `Snapshot ${status.data.snapshotId.slice(0, 22)}…` : "读取中…"}
          edge="warn"
        >
          <span className="eyebrow">已观测指标（Phase 2 已扩充 volatility_20d / sma_20 / rsi_14）</span>
          <div className="tag-row" style={{ margin: "8px 0 14px" }}>
            {(status?.data?.coverage?.marketMetrics?.observedMetrics || []).map((m) => (
              <span className="tag good" key={m}>{m}</span>
            ))}
          </div>

          <span className="eyebrow">尚未接入的数据源（诚实标示，不伪造）</span>
          <div className="tag-row" style={{ margin: "8px 0 14px" }}>
            {(status?.missingSources || []).map((s) => (
              <span className="tag warn" key={s}>{s}</span>
            ))}
          </div>

          <span className="eyebrow">来源凭证 (PROVENANCE)</span>
          <div className="kv-list" style={{ marginTop: 8 }}>
            {(status?.provenance || []).slice(0, 8).map((p, idx) => (
              <div className="kv-row" key={`${p.source}-${p.dataset}-${idx}`}>
                <div>
                  <strong>{p.dataset}</strong>
                  <span style={{ display: "block" }} className="mono">{p.source}</span>
                </div>
                <StatusChip text={p.state} tone={p.state === "live" ? "good" : "warn"} />
              </div>
            ))}
          </div>
        </Panel>
      </div>

      <div className="section-gap">
        <PlannedBanner
          phase="Phase 3"
          title="Event Study 量化事件研究引擎（反哺 Timetable 与六维评分）"
          description="将自动把商业新闻、宏观事件、巨鲸大单与历史价格序列按 available_at <= as_of 对齐，统计每类事件在 T+1h / 4h / 24h / 7d 的收益均值、胜率、MFE（最大有利偏移）与 MAE（最大不利偏移），并写入 DuckDB historical_outcomes 表。"
          tags={["T+1h / 4h / 24h / 7d", "MFE / MAE 分布", "Timetable 影响时长统计校准", "零未来数据泄漏"]}
        />
      </div>
    </div>
  );
}
