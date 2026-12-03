import { useMemo, useState } from "react";
import type { EChartsOption } from "echarts";
import { RefreshCw } from "lucide-react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatNumber, formatPrice, formatRelative, formatUsd } from "../lib/format";
import { EChartBox } from "../components/EChartBox";
import { MetricItem, PageIntro, Panel, StatusChip } from "../components/Ui";
import type { SmartMoneyEnvelope, TapePoolData } from "../types/api";

export function TapePoolPage() {
  const [coinFilter, setCoinFilter] = useState<string>("ALL");
  const res = useApi<SmartMoneyEnvelope<TapePoolData>>("/api/smart-money/tape", 30000);
  const data = res.data?.data;

  const coins = useMemo(() => ["ALL", ...(data?.byCoin.map((c) => c.coin) || [])], [data]);
  const filteredFlow = useMemo(
    () => (coinFilter === "ALL" ? data?.whaleFlow || [] : (data?.whaleFlow || []).filter((f) => f.coin === coinFilter)),
    [data, coinFilter]
  );

  const volChartOption: EChartsOption = useMemo(() => {
    const items = data?.byCoin || [];
    return {
      tooltip: { trigger: "axis" },
      grid: { left: 56, right: 20, top: 18, bottom: 28 },
      xAxis: { type: "category", data: items.map((i) => i.coin), axisLabel: { color: "#8a9993", fontSize: 11 } },
      yAxis: {
        type: "value",
        name: "百万 USD",
        nameTextStyle: { color: "#8a9993", fontSize: 10 },
        axisLabel: { color: "#8a9993", fontSize: 10 },
        splitLine: { lineStyle: { color: "rgba(128,128,128,0.15)" } },
      },
      series: [
        {
          type: "bar",
          data: items.map((i) => +(i.volume24hUsd / 1e6).toFixed(2)),
          itemStyle: { color: "#4fe0a5", borderRadius: [2, 2, 0, 0] },
          barMaxWidth: 38,
        },
      ],
    };
  }, [data]);

  return (
    <div>
      <PageIntro
        kicker="MARKET & SMART MONEY / TAPE & POOL"
        title="WS 逐笔成交流、对手方图谱与候选地址池"
        description="基于 Hyperliquid 8 币常驻 WebSocket 采集（≥$20K 大单与鲸鱼全量对手方），由行为反推候选聪明钱而非刷量排行榜。"
        actions={
          <button className="button" onClick={res.refresh}>
            <RefreshCw size={12} /> 刷新成交流
          </button>
        }
      />

      <section className="metrics-strip">
        <MetricItem
          label="TAPE TRADES (7D)"
          value={formatNumber(data?.stats.tradeCount, 0, true)}
          note={`最后成交 ${formatRelative(data?.stats.lastTradeAt)}`}
          tone="positive"
        />
        <MetricItem
          label="CAPTURED VOLUME"
          value={formatUsd(data?.stats.totalVolumeUsd, true)}
          note="≥$20K 大单与鲸鱼对手方总额"
        />
        <MetricItem
          label="SEEN ADDRESSES"
          value={formatNumber(data?.stats.seenAddresses, 0)}
          note={`鲸鱼对手方流水 ${formatNumber(data?.stats.flowCount, 0)} 笔`}
        />
        <MetricItem
          label="REPORTED CANDIDATES"
          value={data?.stats.reportedCount ?? 0}
          note="通过八条硬门槛的候选鲸鱼（14天去重）"
          tone="positive"
        />
      </section>

      <div className="grid-two section-gap">
        <Panel kicker="24H BIG-TRADE VOLUME" title="8 币近 24 小时大单成交额分布" edge="accent">
          <EChartBox option={volChartOption} height={240} />
        </Panel>

        <Panel kicker="CANDIDATE POOL" title="已通过八条硬门槛的候选地址" edge="info" flush>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>候选地址</th>
                  <th className="right">入池时间</th>
                </tr>
              </thead>
              <tbody>
                {(data?.reportedCandidates || []).map((c) => (
                  <tr key={c.address}>
                    <td className="mono">
                      <strong>{c.shortAddress}</strong>
                      <div className="muted-text" style={{ fontSize: 10 }}>{c.address}</div>
                    </td>
                    <td className="right mono">
                      <div>{formatLocalTime(c.reportedAt)}</div>
                      <small className="muted-text">{formatRelative(c.reportedAt)}</small>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>
      </div>

      <Panel
        className="section-gap"
        kicker="WHALE COUNTERPARTY FLOW"
        title="巨鲸最新对手方逐笔成交"
        flush
        right={
          <select className="select-field" value={coinFilter} onChange={(e) => setCoinFilter(e.target.value)}>
            {coins.map((c) => (
              <option key={c} value={c}>{c === "ALL" ? "全部币种" : c}</option>
            ))}
          </select>
        }
      >
        <div className="table-scroll" style={{ maxHeight: 360, overflowY: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>时间</th>
                <th>巨鲸</th>
                <th>币种</th>
                <th>方向</th>
                <th className="right">价格</th>
                <th className="right">名义额</th>
                <th>对手方地址</th>
              </tr>
            </thead>
            <tbody>
              {filteredFlow.slice(0, 60).map((f) => (
                <tr key={f.id}>
                  <td className="mono">{formatLocalTime(f.time)}</td>
                  <td><strong>{f.whaleAlias}</strong></td>
                  <td className="mono"><strong>{f.coin}</strong></td>
                  <td>
                    <StatusChip text={f.side} tone={f.side === "多" ? "good" : "bad"} />
                  </td>
                  <td className="right mono">{formatPrice(f.price)}</td>
                  <td className="right mono">{formatUsd(f.notionalUsd)}</td>
                  <td className="mono muted-text">{f.counterpartyShort}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>

      <Panel className="section-gap" kicker="ACTIVE ADDRESS LEADERBOARD" title="地址池名义成交额 Top 30（含买单占比与活跃跨度）" flush>
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>地址</th>
                <th className="right">累计名义额</th>
                <th className="right">笔数</th>
                <th className="right">买入占比</th>
                <th className="right">单笔最大</th>
                <th className="right">活跃跨度</th>
                <th>币种</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              {(data?.topAddresses || []).slice(0, 30).map((a) => (
                <tr key={a.address}>
                  <td className="mono"><strong>{a.shortAddress}</strong></td>
                  <td className="right mono"><strong>{formatUsd(a.notionalUsd, true)}</strong></td>
                  <td className="right mono">{formatNumber(a.tradeCount, 0)}</td>
                  <td className="right mono">{a.buyRatioPct.toFixed(1)}%</td>
                  <td className="right mono">{formatUsd(a.maxNotionalUsd, true)}</td>
                  <td className="right mono">{a.activeSpanHours.toFixed(1)}h</td>
                  <td>
                    <div className="tag-row">
                      {a.coins.slice(0, 4).map((c) => <span className="tag" key={c}>{c}</span>)}
                    </div>
                  </td>
                  <td>{a.reported ? <StatusChip text="已入候选" tone="good" /> : <span className="muted-text mono">观察中</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
    </div>
  );
}
