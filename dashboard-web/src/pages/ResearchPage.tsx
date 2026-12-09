import { useEffect, useMemo, useState } from "react";
import type { EChartsOption } from "echarts";
import { RefreshCw } from "lucide-react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatNumber, formatPct, formatPrice } from "../lib/format";
import { EChartBox } from "../components/EChartBox";
import { MetricItem, PageIntro, Panel, StatusChip } from "../components/Ui";
import type {
  EventStudyData,
  ResearchBar,
  ResearchEnvelope,
  ResearchHistoricalCase,
  ResearchInstrument,
  ResearchMetric,
  ResearchStatusData,
  SmartMoneyEnvelope,
} from "../types/api";

export function ResearchPage() {
  const [assetClass, setAssetClass] = useState<"equity" | "crypto">("equity");
  const [selectedId, setSelectedId] = useState<string>("equity:NVDA");
  const [selectedCategory, setSelectedCategory] = useState<string>("ALL");

  const statusRes = useApi<ResearchEnvelope<ResearchStatusData>>("/api/research/status", 120000);
  const instRes = useApi<ResearchEnvelope<{ items: ResearchInstrument[] }>>(
    `/api/research/instruments?assetClass=${assetClass}&active=true&limit=60`,
    120000
  );
  const esRes = useApi<SmartMoneyEnvelope<EventStudyData>>("/api/smart-money/event-study?limit=300", 60000);
  const casesRes = useApi<ResearchEnvelope<{ items: ResearchHistoricalCase[]; page: { total: number } }>>(
    "/api/research/historical-cases?limit=40",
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
  const es = esRes.data?.data;
  const historicalCases = casesRes.data?.data?.items || [];
  const historicalTotal = casesRes.data?.data?.page?.total ?? status?.data?.rowCounts?.historical_outcomes ?? 0;

  const activeCategories = useMemo(
    () => (es?.categories || []).filter((c) => c.sampleCount > 0),
    [es]
  );

  const filteredOutcomes = useMemo(() => {
    const list = es?.recentOutcomes || [];
    if (selectedCategory === "ALL") return list;
    return list.filter((o) => o.category === selectedCategory);
  }, [es, selectedCategory]);

  const bars = useMemo(
    () => [...(barsRes.data?.data?.items || [])].sort((a, b) => Date.parse(a.openTime) - Date.parse(b.openTime)),
    [barsRes.data]
  );
  const metrics = metricsRes.data?.data?.items || [];
  const findMetric = (name: string) => metrics.find((m) => m.metricName === name)?.value;

  const chartOption: EChartsOption = useMemo(
    () => ({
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
    }),
    [bars]
  );

  const mfeMaeChartOption: EChartsOption = useMemo(() => {
    const cats = activeCategories.filter((c) => c.horizons["24h"].n > 0).slice(0, 12);
    return {
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
      legend: { top: 0, textStyle: { color: "#8a9993", fontSize: 11 } },
      grid: { left: 52, right: 18, top: 34, bottom: 52 },
      xAxis: {
        type: "category",
        data: cats.map((c) => c.label),
        axisLabel: { color: "#8a9993", fontSize: 10, rotate: 22 },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: "#8a9993", fontSize: 10, formatter: "{value}%" },
        splitLine: { lineStyle: { color: "rgba(128,128,128,0.15)" } },
      },
      series: [
        {
          name: "24h MFE 均值",
          type: "bar",
          data: cats.map((c) => c.mfe24hAvgPct ?? 0),
          itemStyle: { color: "#4fe0a5" },
          barMaxWidth: 18,
        },
        {
          name: "24h 净收益均值",
          type: "bar",
          data: cats.map((c) => c.horizons["24h"].avgRetPct ?? 0),
          itemStyle: { color: "#78a9e8" },
          barMaxWidth: 18,
        },
        {
          name: "24h MAE 均值",
          type: "bar",
          data: cats.map((c) => c.mae24hAvgPct ?? 0),
          itemStyle: { color: "#e06c75" },
          barMaxWidth: 18,
        },
      ],
    };
  }, [activeCategories]);

  const refreshAll = () => {
    statusRes.refresh();
    instRes.refresh();
    barsRes.refresh();
    metricsRes.refresh();
    esRes.refresh();
    casesRes.refresh();
  };

  return (
    <div>
      <PageIntro
        kicker="INTELLIGENCE & RESEARCH / RESEARCH & EVENT STUDY"
        title="Quantitative Event Study & Phase 4 不可变研究数据层"
        description="热冷双层研究架构：宿主机 Event Study 引擎按 available_at <= as_of 严格回算全源事件的 T+1h/4h/24h/7d 收益、MFE/MAE 与波动放大率，并同步归档至 /srv/sam-trader-data 不可变 DuckDB/Parquet 冷库。"
        actions={
          <button className="button" onClick={refreshAll}>
            <RefreshCw size={12} /> 刷新研究快照
          </button>
        }
      />

      <section className="metrics-strip">
        <MetricItem
          label="SNAPSHOT STATE"
          value={status ? (status.stale ? "STALE" : "FRESH") : "—"}
          note={status ? (status.stale ? "已超过鲜度阈值" : "鲜度闸门通过（每日 08:30 刷新 · 周末感知）") : "读取中…"}
          tone={status && !status.stale ? "positive" : "warning-text"}
        />
        <MetricItem
          label="EVENT STUDY (HOT)"
          value={es ? `${es.summary.outcomesComputed} 样本` : "—"}
          note={es ? `${es.summary.calibratedCategories} / ${es.summary.totalCategories} 类别已实证校准 Timetable 窗口` : "读取中…"}
          tone={es && es.summary.outcomesComputed > 0 ? "positive" : "warning-text"}
        />
        <MetricItem
          label="DUCKDB HISTORICAL OUTCOMES"
          value={`${historicalTotal} / ${status?.data?.rowCounts?.news_events ?? 0}`}
          note="冷库归档 historical_outcomes / news_events"
          tone={historicalTotal > 0 ? "positive" : "warning-text"}
        />
        <MetricItem
          label="DUCKDB INSTRUMENTS / BARS"
          value={`${status?.data?.rowCounts?.instruments ?? 0} / ${status?.data?.rowCounts?.market_bars ?? 0}`}
          note={`指标行 ${status?.data?.rowCounts?.market_metrics ?? 0} · 美股 + 核心加密`}
          tone="positive"
        />
      </section>

      {/* Event Study Category Matrix */}
      <Panel
        className="section-gap"
        kicker="QUANTITATIVE EVENT STUDY MATRIX · available_at <= as_of 零未来泄漏"
        title={`全源事件分类冲击统计矩阵（${activeCategories.length} 类 · ${es?.summary.outcomesComputed ?? 0} 成熟样本）`}
        description="点击任意分类可筛选下方个体事件明细；样本量 ≥5 且具备有效峰值时刻的类别已自动反哺 Timetable 实证影响时长。"
        edge="accent"
        flush
      >
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>事件分类</th>
                <th>泳道</th>
                <th className="right">样本 n</th>
                <th className="right">T+1h</th>
                <th className="right">T+4h</th>
                <th className="right">T+24h</th>
                <th className="right">T+7d</th>
                <th className="right">24h 胜率</th>
                <th className="right">24h MFE / MAE</th>
                <th className="right">波动放大</th>
                <th className="right">峰值时刻 / 校准窗口</th>
              </tr>
            </thead>
            <tbody>
              {activeCategories.map((c) => (
                <tr
                  key={c.category}
                  className={`clickable ${selectedCategory === c.category ? "selected" : ""}`}
                  onClick={() => setSelectedCategory((prev) => (prev === c.category ? "ALL" : c.category))}
                >
                  <td>
                    <strong>{c.label}</strong>
                    <div className="mono muted-text" style={{ fontSize: 10.5 }}>{c.category}</div>
                  </td>
                  <td><span className="tag">{c.swimlane}</span></td>
                  <td className="right mono"><strong>{c.sampleCount}</strong></td>
                  <td className={`right mono ${(c.horizons["1h"].avgRetPct ?? 0) >= 0 ? "positive" : "negative"}`}>
                    {c.horizons["1h"].avgRetPct !== null ? formatPct(c.horizons["1h"].avgRetPct, 2) : "—"}
                  </td>
                  <td className={`right mono ${(c.horizons["4h"].avgRetPct ?? 0) >= 0 ? "positive" : "negative"}`}>
                    {c.horizons["4h"].avgRetPct !== null ? formatPct(c.horizons["4h"].avgRetPct, 2) : "—"}
                  </td>
                  <td className={`right mono ${(c.horizons["24h"].avgRetPct ?? 0) >= 0 ? "positive" : "negative"}`}>
                    <strong>{c.horizons["24h"].avgRetPct !== null ? formatPct(c.horizons["24h"].avgRetPct, 2) : "—"}</strong>
                  </td>
                  <td className={`right mono ${(c.horizons["7d"].avgRetPct ?? 0) >= 0 ? "positive" : "negative"}`}>
                    {c.horizons["7d"].avgRetPct !== null ? formatPct(c.horizons["7d"].avgRetPct, 2) : "—"}
                  </td>
                  <td className="right mono">
                    {c.horizons["24h"].winRatePct !== null ? `${c.horizons["24h"].winRatePct.toFixed(1)}%` : "—"}
                  </td>
                  <td className="right mono">
                    <span className="positive">{c.mfe24hAvgPct !== null ? `+${c.mfe24hAvgPct.toFixed(2)}%` : "—"}</span>
                    {" / "}
                    <span className="negative">{c.mae24hAvgPct !== null ? `${c.mae24hAvgPct.toFixed(2)}%` : "—"}</span>
                  </td>
                  <td className="right mono">
                    {c.volAmpRatio !== null ? `${c.volAmpRatio.toFixed(2)}x` : "—"}
                  </td>
                  <td className="right mono">
                    <div>{c.medianPeakHours !== null ? `${c.medianPeakHours.toFixed(1)}h` : "—"}</div>
                    <StatusChip
                      text={c.isCalibrated ? `实证 ${Math.round(c.calibratedDecayMinutes / 60)}h` : "默认先验"}
                      tone={c.isCalibrated ? "good" : "warn"}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>

      {/* MFE / MAE Distribution Chart + Recent Event Outcomes */}
      <div className="grid-two section-gap">
        <Panel
          kicker="MFE / MAE DISTRIBUTION"
          title="24H 最大有利偏移 (MFE) vs 最大不利偏移 (MAE)"
          description="对比各事件类别的对称波动幅度与方向性净收益，用于止盈止损带宽设置。"
          edge="info"
        >
          <EChartBox option={mfeMaeChartOption} height={290} />
        </Panel>

        <Panel
          kicker="DUCKDB HISTORICAL OUTCOMES · COLD ARCHIVE"
          title={`DuckDB 不可变历史事件结果（${historicalCases.length} / ${historicalTotal} 条）`}
          description="来自 /api/research/historical-cases（sam_event_study_local 审计批次，as_of 修订去重）"
          edge="accent"
          flush
        >
          <div className="table-scroll" style={{ maxHeight: 320, overflowY: "auto" }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>锚点时间</th>
                  <th>标的 / 类型</th>
                  <th className="right">窗口</th>
                  <th className="right">收益 %</th>
                  <th className="right">最大回撤 %</th>
                </tr>
              </thead>
              <tbody>
                {historicalCases.map((hc) => (
                  <tr key={hc.caseId}>
                    <td className="mono" style={{ whiteSpace: "nowrap", fontSize: 11 }}>{formatLocalTime(hc.anchorTime).slice(5, 16)}</td>
                    <td>
                      <strong>{hc.symbol}</strong>{" "}
                      <span className="tag">{hc.eventType || "event"}</span>
                    </td>
                    <td className="right mono">T+{hc.horizonDays}d</td>
                    <td className={`right mono ${hc.returnPct >= 0 ? "positive" : "negative"}`}>
                      <strong>{formatPct(hc.returnPct, 2)}</strong>
                    </td>
                    <td className="right mono negative">{formatPct(hc.maxDrawdownPct, 2)}</td>
                  </tr>
                ))}
                {historicalCases.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="muted-text" style={{ textAlign: "center", padding: 18 }}>
                      冷库尚未物化 historical_outcomes 批次。
                    </td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          </div>
        </Panel>
      </div>

      {/* Hot Recent Individual Event Outcomes */}
      <Panel
        className="section-gap"
        kicker="EVENT STUDY OBSERVATIONS (HOT SQLITE)"
        title={`成熟个体事件回算明细（${selectedCategory === "ALL" ? "全部分类" : selectedCategory} · ${filteredOutcomes.length} 条）`}
        right={
          selectedCategory !== "ALL" ? (
            <button className="button" onClick={() => setSelectedCategory("ALL")}>显示全部分类</button>
          ) : undefined
        }
        flush
      >
        <div className="table-scroll" style={{ maxHeight: 360, overflowY: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>发生时间</th>
                <th>标的 / 分类</th>
                <th>事件标题</th>
                <th className="right">T+1h</th>
                <th className="right">T+4h</th>
                <th className="right">T+24h</th>
                <th className="right">24h MFE/MAE</th>
              </tr>
            </thead>
            <tbody>
              {filteredOutcomes.slice(0, 60).map((o) => (
                <tr key={o.eventId}>
                  <td className="mono" style={{ whiteSpace: "nowrap", fontSize: 11 }}>{formatLocalTime(o.eventAt).slice(5, 16)}</td>
                  <td>
                    <strong>{o.symbol}</strong>{" "}
                    <span className="tag">{o.categoryLabel}</span>
                  </td>
                  <td style={{ fontSize: 12 }}>{o.title}</td>
                  <td className={`right mono ${(o.ret1hPct ?? 0) >= 0 ? "positive" : "negative"}`}>
                    {o.ret1hPct !== null ? formatPct(o.ret1hPct, 2) : "—"}
                  </td>
                  <td className={`right mono ${(o.ret4hPct ?? 0) >= 0 ? "positive" : "negative"}`}>
                    {o.ret4hPct !== null ? formatPct(o.ret4hPct, 2) : "—"}
                  </td>
                  <td className={`right mono ${(o.ret24hPct ?? 0) >= 0 ? "positive" : "negative"}`}>
                    <strong>{o.ret24hPct !== null ? formatPct(o.ret24hPct, 2) : "—"}</strong>
                  </td>
                  <td className="right mono">
                    <span className="positive">{o.mfe24hPct !== null ? `+${o.mfe24hPct.toFixed(1)}%` : "—"}</span>
                    {" / "}
                    <span className="negative">{o.mae24hPct !== null ? `${o.mae24hPct.toFixed(1)}%` : "—"}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>

      {/* Immutable DuckDB Market Bars & Provenance */}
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
                US Equity
              </button>
              <button
                className={`button ${assetClass === "crypto" ? "active" : ""}`}
                onClick={() => { setAssetClass("crypto"); setSelectedId("crypto:BTC-USDT"); }}
              >
                Crypto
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
                {bars.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="muted-text" style={{ textAlign: "center", padding: 18 }}>
                      该标的当前在 DuckDB 冷库仅归档事件研究记录，日线 OHLCV 覆盖 BTC/USDT、ETH/USDT 与 26 支美股。
                    </td>
                  </tr>
                ) : null}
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
          <span className="eyebrow">已观测指标（含美股技术面与加密日线）</span>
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
            {(status?.provenance || []).slice(0, 12).map((p, idx) => (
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
    </div>
  );
}
