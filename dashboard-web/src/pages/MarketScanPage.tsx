import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import type { EChartsOption } from "echarts";
import { RefreshCw } from "lucide-react";
import { useApi } from "../lib/api";
import { formatPct, formatPrice, formatUsd, scoreTone } from "../lib/format";
import { EChartBox } from "../components/EChartBox";
import { EmptyState, MetricItem, PageIntro, Panel, ProgressBar, Sparkline, StatusChip } from "../components/Ui";
import type { EquitiesData, EquityItem, OpportunitiesData, SmartMoneyEnvelope } from "../types/api";

type EqSortKey = "change1dPct" | "change5dPct" | "change20dPct" | "rsi14" | "volatility20dPct" | "volumeRatio20d" | "rsVsSpy20dPct" | "corrBtc30d";

export function MarketScanPage() {
  const [searchParams] = useSearchParams();
  const [marketTab, setMarketTab] = useState<"crypto" | "us">(() =>
    searchParams.get("tab") === "us" ? "us" : "crypto"
  );
  const [selectedCoin, setSelectedCoin] = useState<string>(() =>
    searchParams.get("tab") !== "us" && searchParams.get("symbol") ? searchParams.get("symbol")!.toUpperCase() : "BTC"
  );

  const [eqGroup, setEqGroup] = useState<string>("ALL");
  const [eqSort, setEqSort] = useState<{ key: EqSortKey; desc: boolean }>({ key: "change1dPct", desc: true });
  const [selectedEq, setSelectedEq] = useState<string>(() =>
    searchParams.get("tab") === "us" && searchParams.get("symbol") ? searchParams.get("symbol")!.toUpperCase() : "NVDA"
  );

  useEffect(() => {
    const tab = searchParams.get("tab");
    const sym = searchParams.get("symbol")?.toUpperCase();
    if (tab === "us") {
      setMarketTab("us");
      if (sym) setSelectedEq(sym);
    } else if (tab === "crypto") {
      setMarketTab("crypto");
      if (sym) setSelectedCoin(sym);
    }
  }, [searchParams]);

  const opp = useApi<SmartMoneyEnvelope<OpportunitiesData>>("/api/smart-money/opportunities", 60000);
  const eqRes = useApi<SmartMoneyEnvelope<EquitiesData>>("/api/smart-money/equities", 60000);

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

  // US Equities computations
  const eqData = eqRes.data?.data;
  const eqItems = eqData?.items || [];
  const eqFiltered = useMemo(() => {
    const base = eqGroup === "ALL" ? eqItems : eqItems.filter((i) => i.group === eqGroup);
    return [...base].sort((a, b) => {
      const av = a[eqSort.key];
      const bv = b[eqSort.key];
      if (av === null && bv === null) return 0;
      if (av === null) return 1;
      if (bv === null) return -1;
      return eqSort.desc ? bv - av : av - bv;
    });
  }, [eqItems, eqGroup, eqSort]);

  const activeEquity: EquityItem | null = useMemo(
    () => eqItems.find((i) => i.symbol === selectedEq) || eqFiltered[0] || null,
    [eqItems, eqFiltered, selectedEq]
  );
  const activeEqSeries = activeEquity ? eqData?.seriesBySymbol?.[activeEquity.symbol] : null;

  const eqPriceChartOption: EChartsOption = useMemo(() => {
    const bars = activeEqSeries?.bars || [];
    return {
      tooltip: { trigger: "axis" },
      legend: { data: ["收盘价", "SMA20", "SMA50", "成交量(M)"], textStyle: { color: "#8a9993", fontSize: 11 } },
      grid: { left: 54, right: 54, top: 32, bottom: 28 },
      xAxis: { type: "category", data: bars.map((b) => b.date.slice(5)), axisLabel: { color: "#8a9993", fontSize: 10 } },
      yAxis: [
        { type: "value", scale: true, axisLabel: { color: "#8a9993", fontSize: 10 }, splitLine: { lineStyle: { color: "rgba(128,128,128,0.15)" } } },
        { type: "value", axisLabel: { color: "#8a9993", fontSize: 10 }, splitLine: { show: false } },
      ],
      series: [
        { name: "收盘价", type: "line", showSymbol: false, data: bars.map((b) => b.close), lineStyle: { color: "#4fe0a5", width: 2 } },
        { name: "SMA20", type: "line", showSymbol: false, data: bars.map((b) => b.sma20), lineStyle: { color: "#e5b95f", width: 1.4, type: "dashed" } },
        { name: "SMA50", type: "line", showSymbol: false, data: bars.map((b) => b.sma50), lineStyle: { color: "#78a9e8", width: 1.4, type: "dotted" } },
        { name: "成交量(M)", type: "bar", yAxisIndex: 1, data: bars.map((b) => +(b.volume / 1e6).toFixed(2)), itemStyle: { color: "rgba(120,169,232,0.22)" } },
      ],
    };
  }, [activeEqSeries]);

  const eqCompChartOption: EChartsOption = useMemo(() => {
    const comp = activeEqSeries?.comparison;
    const symName = activeEquity?.symbol || "Stock";
    return {
      tooltip: { trigger: "axis" },
      legend: { data: [symName, "SPY", "BTC"], textStyle: { color: "#8a9993", fontSize: 11 } },
      grid: { left: 48, right: 20, top: 32, bottom: 28 },
      xAxis: { type: "category", data: (comp?.dates || []).map((d) => d.slice(5)), axisLabel: { color: "#8a9993", fontSize: 10 } },
      yAxis: {
        type: "value",
        axisLabel: { color: "#8a9993", fontSize: 10, formatter: "{value}%" },
        splitLine: { lineStyle: { color: "rgba(128,128,128,0.15)" } },
      },
      series: [
        { name: symName, type: "line", showSymbol: false, data: comp?.symbolPct || [], lineStyle: { color: "#4fe0a5", width: 2.2 } },
        { name: "SPY", type: "line", showSymbol: false, data: comp?.spyPct || [], lineStyle: { color: "#78a9e8", width: 1.6 } },
        { name: "BTC", type: "line", showSymbol: false, data: comp?.btcPct || [], lineStyle: { color: "#e5b95f", width: 1.6, type: "dashed" } },
      ],
    };
  }, [activeEqSeries, activeEquity]);

  const toggleEqSort = (key: EqSortKey) => {
    setEqSort((prev) => (prev.key === key ? { key, desc: !prev.desc } : { key, desc: true }));
  };
  const sortArrow = (key: EqSortKey) => (eqSort.key === key ? (eqSort.desc ? " ↓" : " ↑") : "");

  const highScoreCount = coins.filter((c) => (c.score?.total ?? 0) >= 70).length;
  const watchCount = coins.filter((c) => (c.score?.total ?? 0) >= 60 && (c.score?.total ?? 0) < 70).length;
  const topCoin = coins[0];

  const eqAdv = eqItems.filter((i) => (i.change1dPct ?? 0) > 0).length;
  const eqDec = eqItems.filter((i) => (i.change1dPct ?? 0) < 0).length;
  const strongestRs = [...eqItems].filter((i) => i.rsVsSpy20dPct !== null).sort((a, b) => (b.rsVsSpy20dPct ?? -999) - (a.rsVsSpy20dPct ?? -999))[0];
  const highestBtcCorr = [...eqItems].filter((i) => i.corrBtc30d !== null).sort((a, b) => (b.corrBtc30d ?? -1) - (a.corrBtc30d ?? -1))[0];

  return (
    <div>
      <PageIntro
        kicker="MARKET & SMART MONEY / MARKET SCAN"
        title="Dual-Market Opportunity Radar · 加密 & 美股自选"
        description="加密 8 币实时接入 Smart Money CoinGlass 衍生品与六维评分；美股 26 核心标的（含 Anthropic ANT 与 SK 海力士 SKHY）提供趋势、RSI14、量比、相对 SPY 强弱与 BTC 30D 相关性分析。"
        actions={
          <>
            <Link
              className="button primary"
              to={`/agent?symbol=${encodeURIComponent(marketTab === "us" ? (activeEquity?.symbol || "NVDA") : (activeCoin?.symbol || "BTC"))}`}
            >
              AI 开仓把关 ({marketTab === "us" ? (activeEquity?.symbol || "NVDA") : (activeCoin?.symbol || "BTC")}) →
            </Link>
            <button className="button" onClick={() => { opp.refresh(); eqRes.refresh(); }}>
              <RefreshCw size={12} /> 刷新双市场
            </button>
          </>
        }
      />

      <div className="tabs">
        <button className={`tab-btn ${marketTab === "crypto" ? "active" : ""}`} onClick={() => setMarketTab("crypto")}>
          区块链 · 8 币衍生品与六维评分（LIVE）
        </button>
        <button className={`tab-btn ${marketTab === "us" ? "active" : ""}`} onClick={() => setMarketTab("us")}>
          美股自选 · {eqItems.length || 26} 核心标的（含 ANT / SKHY · LIVE）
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
        <>
          <section className="metrics-strip">
            <MetricItem label="WATCHLIST BREADTH" value={`${eqAdv} 涨 / ${eqDec} 跌`} note={`共 ${eqItems.length} 标的 · Yahoo 15m/日频`} tone={eqAdv >= eqDec ? "positive" : "negative"} />
            <MetricItem
              label="TOP 20D RS vs SPY"
              value={strongestRs ? `${strongestRs.symbol} ${formatPct(strongestRs.rsVsSpy20dPct)}` : "—"}
              note={strongestRs ? `20D 涨跌 ${formatPct(strongestRs.change20dPct)}` : "—"}
              tone="positive"
            />
            <MetricItem
              label="HIGHEST BTC CORR (30D)"
              value={highestBtcCorr ? `${highestBtcCorr.symbol} (${highestBtcCorr.corrBtc30d?.toFixed(2)})` : "—"}
              note="与 BTC 30 日收益 Pearson 相关性"
              tone="warning-text"
            />
            <MetricItem
              label="UPCOMING EARNINGS"
              value={eqData?.upcomingEarnings.length ?? 0}
              note="未来 14 天自选 + ≥$50B 权重股财报"
            />
          </section>

          <div className="filter-bar section-gap">
            <button className={`button ${eqGroup === "ALL" ? "active" : ""}`} onClick={() => setEqGroup("ALL")}>
              全部 ({eqItems.length})
            </button>
            {(eqData?.groups || []).map((g) => (
              <button
                key={g.id}
                className={`button ${eqGroup === g.id ? "active" : ""}`}
                onClick={() => setEqGroup(g.id)}
              >
                {g.label} ({g.advancing}↑/{g.declining}↓ · {formatPct(g.avg1dPct, 1)})
              </button>
            ))}
          </div>

          <Panel
            kicker="US EQUITIES QUANT SCANNER"
            title="26 标的趋势、相对强弱与跨市场相关性矩阵（点击列头排序 · 点击行看双图拆解）"
            edge="accent"
            flush
            right={<StatusChip text={eqRes.data?.sourceState || "LOADING"} tone={eqRes.data?.sourceState === "live" ? "good" : "warn"} />}
          >
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>标的</th>
                    <th>走势</th>
                    <th className="right">现价 (USD)</th>
                    <th className="right th-sort" onClick={() => toggleEqSort("change1dPct")}>1D{sortArrow("change1dPct")}</th>
                    <th className="right th-sort" onClick={() => toggleEqSort("change5dPct")}>5D{sortArrow("change5dPct")}</th>
                    <th className="right th-sort" onClick={() => toggleEqSort("change20dPct")}>20D{sortArrow("change20dPct")}</th>
                    <th className="right th-sort" onClick={() => toggleEqSort("rsi14")}>RSI14{sortArrow("rsi14")}</th>
                    <th className="right th-sort" onClick={() => toggleEqSort("volatility20dPct")}>20D波动{sortArrow("volatility20dPct")}</th>
                    <th className="right th-sort" onClick={() => toggleEqSort("volumeRatio20d")}>量比{sortArrow("volumeRatio20d")}</th>
                    <th className="right th-sort" onClick={() => toggleEqSort("rsVsSpy20dPct")}>RS(SPY){sortArrow("rsVsSpy20dPct")}</th>
                    <th className="right th-sort" onClick={() => toggleEqSort("corrBtc30d")}>BTC相关{sortArrow("corrBtc30d")}</th>
                    <th>财报</th>
                  </tr>
                </thead>
                <tbody>
                  {eqFiltered.map((row) => (
                    <tr
                      key={row.symbol}
                      className={`clickable ${activeEquity?.symbol === row.symbol ? "selected" : ""}`}
                      onClick={() => setSelectedEq(row.symbol)}
                    >
                      <td>
                        <strong>{row.symbol}</strong>
                        <div className="muted-text" style={{ fontSize: 10.5 }}>{row.name}</div>
                      </td>
                      <td><Sparkline values={row.spark} negative={(row.change20dPct ?? row.change5dPct ?? 0) < 0} /></td>
                      <td className="right mono"><strong>{formatPrice(row.price)}</strong></td>
                      <td className={`right mono ${(row.change1dPct ?? 0) >= 0 ? "positive" : "negative"}`}>{formatPct(row.change1dPct)}</td>
                      <td className={`right mono ${(row.change5dPct ?? 0) >= 0 ? "positive" : "negative"}`}>{formatPct(row.change5dPct)}</td>
                      <td className={`right mono ${(row.change20dPct ?? 0) >= 0 ? "positive" : "negative"}`}>{formatPct(row.change20dPct)}</td>
                      <td className={`right mono ${(row.rsi14 ?? 50) >= 70 ? "negative" : (row.rsi14 ?? 50) <= 30 ? "positive" : ""}`}>
                        {row.rsi14 !== null ? row.rsi14.toFixed(1) : "—"}
                      </td>
                      <td className="right mono">{row.volatility20dPct !== null ? `${row.volatility20dPct.toFixed(1)}%` : "—"}</td>
                      <td className={`right mono ${(row.volumeRatio20d ?? 0) >= 1.5 ? "warning-text" : ""}`}>
                        {row.volumeRatio20d !== null ? `${row.volumeRatio20d.toFixed(2)}x` : "—"}
                      </td>
                      <td className={`right mono ${(row.rsVsSpy20dPct ?? 0) >= 0 ? "positive" : "negative"}`}>{formatPct(row.rsVsSpy20dPct)}</td>
                      <td className={`right mono ${(row.corrBtc30d ?? 0) >= 0.6 ? "warning-text" : ""}`}>
                        {row.corrBtc30d !== null ? row.corrBtc30d.toFixed(2) : "—"}
                      </td>
                      <td>
                        {row.nextEarnings ? (
                          <StatusChip text={`${row.nextEarnings.daysAway}d · ${row.nextEarnings.reportDate.slice(5)}`} tone="warn" />
                        ) : (
                          <span className="muted-text mono">—</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>

          {activeEquity ? (
            <div className="grid-equal section-gap">
              <Panel
                kicker={`DAILY TECHNICALS · ${activeEquity.exchange}`}
                title={`${activeEquity.symbol} · ${activeEquity.name}（60 日线 + SMA20/50 + 量能）`}
                description={`${activeEquity.note} · 已有 ${activeEquity.barCount} 根日线（截至 ${activeEquity.asOfDate}）`}
                edge="accent"
              >
                <EChartBox option={eqPriceChartOption} height={260} />
              </Panel>
              <Panel
                kicker="CROSS-MARKET RELATIVE PERFORMANCE"
                title={`${activeEquity.symbol} vs SPY vs BTC（近 30 交易日归一化 %）`}
                description={`相对 SPY 20D 超额 ${formatPct(activeEquity.rsVsSpy20dPct)} · 与 BTC 30D 相关性 ${activeEquity.corrBtc30d !== null ? activeEquity.corrBtc30d.toFixed(3) : "样本不足（新股）"}`}
                edge="info"
              >
                <EChartBox option={eqCompChartOption} height={260} />
              </Panel>
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}
