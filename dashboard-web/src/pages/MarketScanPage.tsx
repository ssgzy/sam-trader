import { useMemo, useState } from "react";
import type { EChartsOption } from "echarts";
import { RefreshCw } from "lucide-react";
import { useApi } from "../lib/api";
import { formatPct, formatPrice, formatUsd, scoreTone } from "../lib/format";
import { EChartBox } from "../components/EChartBox";
import { EmptyState, MetricItem, PageIntro, Panel, PlannedBanner, ProgressBar, Sparkline, StatusChip } from "../components/Ui";
import type { OpportunitiesData, SmartMoneyEnvelope } from "../types/api";

const US_WATCHLIST_PREVIEW = [
  { symbol: "SPY", group: "指数 ETF", note: "标普 500 大盘锚点" },
  { symbol: "QQQ", group: "指数 ETF", note: "纳指 100 科技风险偏好" },
  { symbol: "NVDA", group: "AI 芯片", note: "AI 算力龙头" },
  { symbol: "TSLA", group: "科技成长", note: "高 Beta 情绪锚点" },
  { symbol: "MSTR", group: "加密代理", note: "BTC 杠杆国库概念" },
  { symbol: "COIN", group: "加密代理", note: "合规交易所风向标" },
  { symbol: "SOXL", group: "半导体杠杆", note: "半导体波动率放大器" },
  { symbol: "TLT / GLD", group: "宏观利率/避险", note: "美债与黄金流动性参考" },
];

export function MarketScanPage() {
  const [marketTab, setMarketTab] = useState<"crypto" | "us">("crypto");
  const [selectedCoin, setSelectedCoin] = useState<string>("BTC");

  const opp = useApi<SmartMoneyEnvelope<OpportunitiesData>>("/api/smart-money/opportunities", 60000);
  const data = opp.data?.data;
  const coins = data?.coins || [];

  const activeCoin = useMemo(
    () => coins.find((c) => c.symbol === selectedCoin) || coins[0] || null,
    [coins, selectedCoin]
  );

  const series = activeCoin ? data?.hourlySeries?.[activeCoin.symbol] || [] : [];

  const priceOiOption: EChartsOption = useMemo(() => {
    const times = series.map((s) => s.time.slice(5, 16).replace("T", " "));
    return {
      tooltip: { trigger: "axis" },
      legend: { data: ["价格 (USD)", "OI (亿 USD)"], textStyle: { color: "#8a9993", fontSize: 11 } },
      grid: { left: 54, right: 54, top: 32, bottom: 28 },
      xAxis: { type: "category", data: times, axisLabel: { color: "#8a9993", fontSize: 10 } },
      yAxis: [
        { type: "value", scale: true, axisLabel: { color: "#8a9993", fontSize: 10 }, splitLine: { lineStyle: { color: "rgba(128,128,128,0.15)" } } },
        { type: "value", scale: true, axisLabel: { color: "#8a9993", fontSize: 10 }, splitLine: { show: false } },
      ],
      series: [
        { name: "价格 (USD)", type: "line", smooth: true, showSymbol: false, data: series.map((s) => s.price), lineStyle: { color: "#4fe0a5", width: 2 } },
        { name: "OI (亿 USD)", type: "bar", yAxisIndex: 1, data: series.map((s) => +(s.oiUsd / 1e8).toFixed(2)), itemStyle: { color: "rgba(120,169,232,0.35)" } },
      ],
    };
  }, [series]);

  const highScoreCount = coins.filter((c) => (c.score?.total ?? 0) >= 70).length;
  const watchCount = coins.filter((c) => (c.score?.total ?? 0) >= 60 && (c.score?.total ?? 0) < 70).length;
  const topCoin = coins[0];

  return (
    <div>
      <PageIntro
        kicker="MARKET & SMART MONEY / MARKET SCAN"
        title="Dual-Market Opportunity Radar"
        description="加密 8 币接入 Smart Money 实时 CoinGlass 衍生品与六维校准评分；美股 15–30 核心自选池将在 Phase 2 同步接入。"
        actions={
          <button className="button" onClick={opp.refresh}>
            <RefreshCw size={12} /> 刷新扫描
          </button>
        }
      />

      <div className="tabs">
        <button className={`tab-btn ${marketTab === "crypto" ? "active" : ""}`} onClick={() => setMarketTab("crypto")}>
          区块链 · 8 币衍生品与六维评分（LIVE）
        </button>
        <button className={`tab-btn ${marketTab === "us" ? "active" : ""}`} onClick={() => setMarketTab("us")}>
          美股自选 · 15–30 核心标的（Phase 2 待开发）
        </button>
      </div>

      {marketTab === "crypto" ? (
        <>
          <section className="metrics-strip">
            <MetricItem label="SCANNED CRYPTO" value={coins.length || "—"} note="核心 8 币 + 扩展扫描币种" />
            <MetricItem
              label="TOP SCORE"
              value={topCoin?.score ? `${topCoin.score.total.toFixed(1)} / 100` : "—"}
              note={topCoin ? `${topCoin.symbol} ${topCoin.score?.direction?.toUpperCase() || ""} · ${topCoin.score?.verdict || ""}` : "等待数据"}
              tone={topCoin?.score && topCoin.score.total >= 70 ? "positive" : "warning-text"}
            />
            <MetricItem label="TRIGGERED (≥70)" value={highScoreCount} note={`继续观察 (60-69): ${watchCount} 个`} tone={highScoreCount > 0 ? "positive" : ""} />
            <MetricItem label="COINGLASS HOURLY" value={data?.calibration.marketHourlyRows ?? "—"} note={`评分样本累计 ${data?.calibration.scoreLogCount ?? 0} 条`} />
          </section>

          <div className="grid-two section-gap">
            <Panel
              kicker="OPPORTUNITY MATRIX"
              title="加密衍生品与六维评分榜（点击行看拆解）"
              edge="accent"
              flush
              right={<StatusChip text={opp.data?.sourceState || "LOADING"} tone={opp.data?.sourceState === "live" ? "good" : "warn"} />}
            >
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>币种</th>
                      <th>走势</th>
                      <th className="right">价格</th>
                      <th className="right">OI</th>
                      <th className="right">1H CVD</th>
                      <th className="right">资金费率(BN)</th>
                      <th>方向 / 结论</th>
                      <th className="right">总分</th>
                    </tr>
                  </thead>
                  <tbody>
                    {coins.map((c) => {
                      const d = c.derivatives;
                      const s = c.score;
                      return (
                        <tr
                          key={c.symbol}
                          className={`clickable ${activeCoin?.symbol === c.symbol ? "selected" : ""}`}
                          onClick={() => setSelectedCoin(c.symbol)}
                        >
                          <td>
                            <strong>{c.symbol}</strong>
                            {c.isCore ? <span className="tag" style={{ marginLeft: 6 }}>CORE</span> : null}
                          </td>
                          <td><Sparkline values={c.spark} negative={(c.changeWindowPct ?? 0) < 0} /></td>
                          <td className="right mono">
                            <div>{formatPrice(c.price)}</div>
                            <small className={(c.changeWindowPct ?? 0) < 0 ? "negative" : "positive"}>{formatPct(c.changeWindowPct)}</small>
                          </td>
                          <td className="right mono">{d ? formatUsd(d.oiUsd, true) : "—"}</td>
                          <td className={`right mono ${d && d.cvdDeltaUsd < 0 ? "negative" : "positive"}`}>
                            {d ? formatUsd(d.cvdDeltaUsd, true) : "—"}
                          </td>
                          <td className="right mono">{d ? `${d.fundingBinance.toFixed(4)}%` : "—"}</td>
                          <td>
                            {s ? (
                              <StatusChip text={`${s.direction.toUpperCase()} · ${s.verdict}`} tone={scoreTone(s.total)} />
                            ) : (
                              <span className="muted-text">—</span>
                            )}
                          </td>
                          <td className="right mono">
                            <strong style={{ fontSize: 15 }}>{s ? s.total.toFixed(1) : "—"}</strong>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </Panel>

            <Panel
              kicker="6-DIM SCORE BREAKDOWN"
              title={activeCoin ? `${activeCoin.symbol} · 评分维度与衍生品拆解` : "选择标的"}
              description={activeCoin?.score ? `方向 ${activeCoin.score.direction.toUpperCase()} · Regime ${activeCoin.score.regimePct ?? "—"}%${activeCoin.score.isRangeRegime ? "（震荡折半触发）" : ""}` : "暂无评分明细"}
              edge="info"
              right={activeCoin?.score ? <StatusChip text={`${activeCoin.score.total.toFixed(1)} 分`} tone={scoreTone(activeCoin.score.total)} /> : null}
            >
              {activeCoin?.score ? (
                <>
                  <div className="kv-list">
                    {Object.entries(data?.calibration.weights || {}).map(([dim, meta]) => {
                      const val = activeCoin.score?.parts?.[dim] ?? 0;
                      const pctVal = meta.weight > 0 ? (val / meta.weight) * 100 : 0;
                      return (
                        <div key={dim} style={{ display: "grid", gap: 5 }}>
                          <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12 }}>
                            <span><strong>{dim}</strong> <small className="muted-text">({meta.note})</small></span>
                            <span className="mono">{val} / {meta.weight}</span>
                          </div>
                          <ProgressBar value={pctVal} tone={pctVal >= 70 ? "" : pctVal >= 40 ? "blue" : "amber"} />
                        </div>
                      );
                    })}
                  </div>

                  <div style={{ marginTop: 14, paddingTop: 12, borderTop: "1px solid var(--line)" }}>
                    <span className="eyebrow">评分依据 (WHY)</span>
                    <ul style={{ margin: "8px 0 0", paddingLeft: 18, color: "var(--text-soft)", lineHeight: 1.65 }}>
                      {(activeCoin.score.why || []).length > 0 ? (
                        activeCoin.score.why.map((w, idx) => <li key={idx}>{w}</li>)
                      ) : (
                        <li>暂无文字依据</li>
                      )}
                    </ul>
                  </div>

                  {activeCoin.derivatives ? (
                    <div className="tag-row" style={{ marginTop: 12 }}>
                      <span className="tag bad">1H 多单爆仓 {formatUsd(activeCoin.derivatives.liqLongUsd, true)}</span>
                      <span className="tag good">1H 空单爆仓 {formatUsd(activeCoin.derivatives.liqShortUsd, true)}</span>
                      <span className="tag">OKX 费率 {activeCoin.derivatives.fundingOkx.toFixed(4)}%</span>
                    </div>
                  ) : null}
                </>
              ) : (
                <EmptyState title="该币种暂无近期评分记录" description="请点击左侧带有六维评分的币种查看拆解。" />
              )}
            </Panel>
          </div>

          {series.length > 1 ? (
            <Panel
              className="section-gap"
              kicker="HOURLY DERIVATIVES SERIES"
              title={`${activeCoin?.symbol} · 小时级价格与未平仓合约 (OI) 曲线`}
              description="来自 smart-money/market.db（CoinGlass 每小时 05 分落库）"
            >
              <EChartBox option={priceOiOption} height={260} />
            </Panel>
          ) : null}
        </>
      ) : (
        <div style={{ display: "grid", gap: 16 }}>
          <PlannedBanner
            phase="Phase 2"
            title="美股核心自选池（15–30 标的）日线 + 财报/宏观扫描模块"
            description="将在 Phase 2 扩展 Phase 4 DuckDB 采集器，按日频拉取核心美股与 ETF 的 OHLCV、20 日波动率、量能异动及下一次财报倒计时，并联动至 Intel Timetable 的美股泳道与 SPY 价格参考线。"
            tags={["日线 OHLCV", "财报倒计时", "与 BTC 相关性", "严守 2 GiB microSD 预算"]}
          />
          <Panel kicker="PLANNED WATCHLIST" title="默认拟纳入的初期美股/宏观锚点样例" flush>
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>代码</th>
                    <th>分类</th>
                    <th>研究用途</th>
                    <th className="right">接入阶段</th>
                  </tr>
                </thead>
                <tbody>
                  {US_WATCHLIST_PREVIEW.map((row) => (
                    <tr key={row.symbol}>
                      <td className="mono"><strong>{row.symbol}</strong></td>
                      <td><span className="tag">{row.group}</span></td>
                      <td className="muted-text">{row.note}</td>
                      <td className="right"><StatusChip text="Phase 2" tone="warn" /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>
        </div>
      )}
    </div>
  );
}
