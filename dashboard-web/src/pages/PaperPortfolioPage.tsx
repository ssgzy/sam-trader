import { useMemo } from "react";
import type { EChartsOption } from "echarts";
import { RefreshCw } from "lucide-react";
import { useApi } from "../lib/api";
import { formatPct, formatPrice, formatSignedUsd } from "../lib/format";
import { EChartBox } from "../components/EChartBox";
import { MetricItem, PageIntro, Panel, PlannedBanner, StatusChip } from "../components/Ui";
import type { DryRunPortfolioData, SmartMoneyEnvelope } from "../types/api";

export function PaperPortfolioPage() {
  const res = useApi<SmartMoneyEnvelope<DryRunPortfolioData>>("/api/smart-money/dryrun-portfolio", 60000);
  const p = res.data?.data;

  const equityOption: EChartsOption = useMemo(() => {
    const pts = p?.equityCurve || [];
    return {
      tooltip: { trigger: "axis" },
      grid: { left: 60, right: 20, top: 20, bottom: 28 },
      xAxis: { type: "category", data: pts.map((pt) => pt.time), axisLabel: { color: "#8a9993", fontSize: 10 } },
      yAxis: { type: "value", scale: true, axisLabel: { color: "#8a9993", fontSize: 10 }, splitLine: { lineStyle: { color: "rgba(128,128,128,0.15)" } } },
      series: [
        {
          name: "模拟净值 (USDT)",
          type: "line",
          smooth: false,
          data: pts.map((pt) => pt.equity),
          lineStyle: { color: "#e5b95f", width: 2 },
          areaStyle: { color: "rgba(229,185,95,0.14)" },
        },
      ],
    };
  }, [p]);

  return (
    <div>
      <PageIntro
        kicker="STRATEGY & PORTFOLIO / PAPER PORTFOLIO"
        title="三轨模拟盘与交易复盘账本"
        description="轨道 1 已直连 Freqtrade 真实模拟盘数据库（tradesv3.dryrun.sqlite），彻底替换原假 10,000 Mock；轨道 2（Smart Money 影子组合）与轨道 3（美股+加密人工虚拟下单复盘本）将在 Phase 4 上线。"
        actions={
          <button className="button" onClick={res.refresh}>
            <RefreshCw size={12} /> 刷新模拟盘
          </button>
        }
      />

      <section className="metrics-strip">
        <MetricItem
          label="DRY-RUN EQUITY"
          value={p ? `${p.currentEquity.toFixed(2)} ${p.stakeCurrency}` : "—"}
          note={p ? `初始模拟本金 ${p.startingBalance.toFixed(2)} ${p.stakeCurrency}` : "读取中…"}
        />
        <MetricItem
          label="REALIZED P&L"
          value={p ? formatSignedUsd(p.realizedPnl) : "—"}
          note={p ? `累计收益率 ${formatPct(p.realizedReturnPct, 3)}` : "—"}
          tone={(p?.realizedPnl ?? 0) >= 0 ? "positive" : "negative"}
        />
        <MetricItem
          label="CLOSED / OPEN TRADES"
          value={p ? `${p.closedTrades} / ${p.openTradesCount}` : "—"}
          note={p ? `策略 ${p.strategy} · ${p.exchange}` : "—"}
        />
        <MetricItem
          label="MAX DRAWDOWN / WIN RATE"
          value={p ? `${p.maxDrawdownPct.toFixed(2)}% / ${p.winRatePct.toFixed(0)}%` : "—"}
          note="真实模拟盘统计（无修饰）"
          tone="warning-text"
        />
      </section>

      <div className="grid-two section-gap">
        <Panel
          kicker="TRACK 1 · FREQTRADE DRY-RUN"
          title="模拟账户权益曲线"
          description="根据 tradesv3.dryrun.sqlite 真实已平仓盈亏逐笔计算"
          edge="accent"
          right={<StatusChip text="SQLITE LIVE" tone="good" />}
        >
          <EChartBox option={equityOption} height={240} />
        </Panel>

        <Panel kicker="TRACK 2 & 3 · PHASE 4" title="纸面交易计划与复盘账本（待开发）" edge="warn">
          <PlannedBanner
            phase="Phase 4"
            title="独立 sam-journal-api 虚拟下单与复盘账本"
            description="支持你在网页端为美股与加密记录纯本地虚拟交易计划（强制填写止损价与入场逻辑，自动计算 R:R 盈亏比），并自动按市价追踪模拟净值与 Smart Money ≥70 分影子组合对比。与真实交易所完全物理隔离。"
            tags={["美股 + 加密虚拟单", "强制止损与 R:R 检查", "关联 IntelEvent 复盘", "Smart Money ≥70 影子净值"]}
          />
        </Panel>
      </div>

      <Panel className="section-gap" kicker="DRY-RUN TRADE LEDGER" title={`Freqtrade 真实模拟成交历史（${p?.trades.length ?? 0} 笔）`} flush>
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th>#</th>
                <th>交易对</th>
                <th>开仓时间 (UTC)</th>
                <th>平仓时间 (UTC)</th>
                <th className="right">投入</th>
                <th className="right">开仓价</th>
                <th className="right">平仓价</th>
                <th className="right">盈亏 (USDT)</th>
                <th className="right">盈亏率</th>
                <th>进出场标签</th>
              </tr>
            </thead>
            <tbody>
              {(p?.trades || []).map((t) => (
                <tr key={t.id}>
                  <td className="mono">{t.id}</td>
                  <td><strong>{t.pair}</strong></td>
                  <td className="mono">{t.openDate.slice(0, 16)}</td>
                  <td className="mono">{t.closeDate ? t.closeDate.slice(0, 16) : "OPEN"}</td>
                  <td className="right mono">${t.stakeAmount.toFixed(2)}</td>
                  <td className="right mono">{formatPrice(t.openRate)}</td>
                  <td className="right mono">{t.closeRate ? formatPrice(t.closeRate) : "—"}</td>
                  <td className={`right mono ${t.profitAbs >= 0 ? "positive" : "negative"}`}>{formatSignedUsd(t.profitAbs)}</td>
                  <td className={`right mono ${t.profitPct >= 0 ? "positive" : "negative"}`}>{formatPct(t.profitPct)}</td>
                  <td>
                    <span className="tag">{t.enterTag}</span>{" "}
                    <span className="tag warn">{t.exitReason}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
    </div>
  );
}
