import { useMemo } from "react";
import type { EChartsOption } from "echarts";
import { useApi } from "../lib/api";
import { formatPct } from "../lib/format";
import { EChartBox } from "../components/EChartBox";
import { MetricItem, PageIntro, Panel, PlannedBanner, ProgressBar } from "../components/Ui";
import type { OpportunitiesData, SmartMoneyEnvelope } from "../types/api";

export function CalibrationPage() {
  const opp = useApi<SmartMoneyEnvelope<OpportunitiesData>>("/api/smart-money/opportunities", 60000);
  const calib = opp.data?.data?.calibration;

  const histOption: EChartsOption = useMemo(() => {
    const h = calib?.histogram || { lt60: 0, "60_69": 0, "70_84": 0, gte85: 0 };
    return {
      tooltip: { trigger: "axis" },
      grid: { left: 44, right: 16, top: 20, bottom: 28 },
      xAxis: { type: "category", data: ["<60 不建议", "60-69 观察", "70-84 等触发", "≥85 重点研究"], axisLabel: { color: "#8a9993", fontSize: 11 } },
      yAxis: { type: "value", axisLabel: { color: "#8a9993", fontSize: 10 }, splitLine: { lineStyle: { color: "rgba(128,128,128,0.15)" } } },
      series: [
        {
          type: "bar",
          barMaxWidth: 46,
          data: [
            { value: h.lt60, itemStyle: { color: "#6f7d78" } },
            { value: h["60_69"], itemStyle: { color: "#e5b95f" } },
            { value: h["70_84"], itemStyle: { color: "#4fe0a5" } },
            { value: h.gte85, itemStyle: { color: "#78a9e8" } },
          ],
        },
      ],
    };
  }, [calib]);

  return (
    <div>
      <PageIntro
        kicker="STRATEGY & PORTFOLIO / CALIBRATION & BACKTEST"
        title="评分校准实验室与回测基线"
        description="基于 180 天三屏障回测（BTC/ETH/SOL）确立校准基线：任何新因子或权重调整必须证明跑赢 -0.068% 扣费期望基线。"
      />

      <section className="metrics-strip">
        <MetricItem
          label="UNFILTERED BASELINE"
          value={calib ? formatPct(calib.baseline.unfilteredNetEvPct, 3) : "—"}
          note={calib ? `胜率 ${calib.baseline.unfilteredWinRatePct}% · 扣往返费 ${calib.baseline.roundTripFeePct}%` : "读取中…"}
          tone="negative"
        />
        <MetricItem
          label="OUT-OF-SAMPLE TOP 20%"
          value={calib ? formatPct(calib.baseline.topQuintileNetEvPct, 3) : "—"}
          note="样本外最高分位扣费期望"
          tone="positive"
        />
        <MetricItem
          label="OUT-OF-SAMPLE BOTTOM 20%"
          value={calib ? formatPct(calib.baseline.bottomQuintileNetEvPct, 3) : "—"}
          note="样本外最低分位扣费期望"
          tone="negative"
        />
        <MetricItem
          label="ONLINE SCORE LOG / EVAL"
          value={calib ? `${calib.scoreLogCount} / ${calib.scoreEvalCount}` : "—"}
          note="score_eval = 0（P0 待 Phase 3 闭环修复）"
          tone={calib && calib.scoreEvalCount > 0 ? "positive" : "warning-text"}
        />
      </section>

      <div className="grid-two section-gap">
        <Panel kicker="SIX-DIMENSION WEIGHTS" title="六维评分权重与 IC 校准依据（总分 100）" edge="accent" flush>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>维度</th>
                  <th className="right">权重</th>
                  <th style={{ width: 120 }}>占比</th>
                  <th className="right">历史 IC</th>
                  <th>校准说明</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(calib?.weights || {}).map(([dim, meta]) => (
                  <tr key={dim}>
                    <td><strong>{dim}</strong></td>
                    <td className="right mono"><strong>{meta.weight}</strong></td>
                    <td><ProgressBar value={meta.weight * 3} tone={meta.ic === null ? "amber" : meta.ic < 0 ? "red" : ""} /></td>
                    <td className={`right mono ${meta.ic === null ? "muted-text" : meta.ic >= 0 ? "positive" : "negative"}`}>
                      {meta.ic === null ? "未校准" : `${meta.ic > 0 ? "+" : ""}${meta.ic.toFixed(3)}`}
                    </td>
                    <td style={{ fontSize: 11.5, color: "var(--text-soft)" }}>{meta.note}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>

        <Panel kicker="SCORE DISTRIBUTION" title="线上评分样本分布（calib.db.score_log）" edge="info">
          <EChartBox option={histOption} height={240} />
          <div className="kv-row" style={{ marginTop: 12 }}>
            <span>强制闸门规则</span>
            <strong className="mono">R:R &lt; {calib?.baseline.rrGateMin ?? 1.2} → 压至 ≤{calib?.baseline.rrGateCapScore ?? 55} 分</strong>
          </div>
        </Panel>
      </div>

      <div className="section-gap">
        <PlannedBanner
          phase="Phase 3"
          title="修复 score_eval = 0 线上校准闭环 & 接入 Event Study 因子检验"
          description="Phase 3 将排查 calibrate.py --live 回看 SQL，把 24h 前的评分样本自动配对真实涨跌幅写入 score_eval，并与 Event Study 结合检验「消息面（10 分）」与「聪明钱共识（20 分）」的样本外真实 IC。"
          tags={["score_eval 自动回看", "消息面 IC 验证", "Freqtrade 回测摘要接入"]}
        />
      </div>
    </div>
  );
}
