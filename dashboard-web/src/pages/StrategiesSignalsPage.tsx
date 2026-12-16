import { useState } from "react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice, scoreTone } from "../lib/format";
import { EmptyState, MetricItem, PageIntro, Panel, RefreshButton, StatusChip } from "../components/Ui";
import type { OpportunitiesData, SmartMoneyEnvelope, StrategyStatusPayload } from "../types/api";

export function StrategiesSignalsPage() {
  const [minScore, setMinScore] = useState<number>(60);
  const strat = useApi<StrategyStatusPayload>("/api/strategy/status", 30000);
  const opp = useApi<SmartMoneyEnvelope<OpportunitiesData>>("/api/smart-money/opportunities", 60000);

  const s = strat.data;
  const logs = (opp.data?.data?.recentScoreLog || []).filter((item) => item.total >= minScore);

  return (
    <div>
      <PageIntro
        kicker="STRATEGY & PORTFOLIO / STRATEGIES & SIGNALS"
        title="双轨策略状态与人工审查信号队列"
        description="上轨实时读取 Freqtrade 模拟盘策略（SamDryRunBaselineV1）；下轨展示 Smart Money 机会评分记录（≥60 观察 / ≥70 推送）。所有信号均需人工审核，无自动执行接口。"
        actions={
          <RefreshButton
            onRefresh={() => { strat.refresh(); opp.refresh(); }}
            loading={strat.loading || opp.loading}
            label="刷新双轨信号"
          />
        }
      />

      <section className="metrics-strip">
        <MetricItem label="FREQTRADE STRATEGY" value={s?.name || "—"} note={s ? `${s.timeframe} · ${s.mode} · ${s.state}` : "连接中…"} tone="positive" />
        <MetricItem label="UNIVERSE" value={s ? `${s.universe.length} PAIRS` : "—"} note={s?.universe.join(" / ") || "BTC/USDT, ETH/USDT"} />
        <MetricItem label="OPEN DRY-RUN POS" value={s?.openTrades.length ?? "—"} note={`历史成交 ${s?.metrics.trades ?? 0} 笔`} />
        <MetricItem label="SMART MONEY ALERTS" value={opp.data?.data?.activeHuntAlerts.length ?? 0} note="12h 内已触发 ≥70 分推送" tone="warning-text" />
      </section>

      <div className="grid-equal section-gap">
        <Panel
          kicker="TRACK A · FREQTRADE BASELINE"
          title={s?.name || "SamDryRunBaselineV1"}
          description="4H 现货纯做多工程基线（EMA50/200 + RSI14 + ADX14 + Volume MA20），内置 Cooldown / StoplossGuard / MaxDrawdown 保护。"
          edge="accent"
          right={<StatusChip text={s?.state || "CHECKING"} tone={s ? "good" : "warn"} />}
        >
          <div className="kv-list">
            <div className="kv-row"><span>运行模式</span><strong className="mono warning-text">{s?.mode || "DRY-RUN"} (SPOT ONLY)</strong></div>
            <div className="kv-row"><span>累计收益率</span><strong className="mono">{s ? formatPct(s.metrics.return) : "—"}</strong></div>
            <div className="kv-row"><span>最大回撤</span><strong className="mono">{s ? `${s.metrics.maxDrawdown.toFixed(2)}%` : "—"}</strong></div>
            <div className="kv-row"><span>胜率 / 盈亏比</span><strong className="mono">{s ? `${s.metrics.winRate.toFixed(1)}% / PF ${s.metrics.profitFactor.toFixed(2)}` : "—"}</strong></div>
          </div>
          {s && s.openTrades.length === 0 ? (
            <div style={{ marginTop: 12 }} className="kv-row">
              <span>当前持仓状态</span>
              <StatusChip text="空仓等待信号（静默正常）" tone="info" />
            </div>
          ) : null}
        </Panel>

        <Panel
          kicker="EXECUTION BOUNDARY"
          title="执行边界与人工审批约束"
          edge="warn"
          right={<StatusChip text="NON-ACTIONABLE" tone="warn" />}
        >
          <div className="kv-list">
            <div className="kv-row"><span>实盘交易权限</span><strong className="mono warning-text">DISABLED</strong></div>
            <div className="kv-row"><span>自动跟单 / 自动下单</span><strong className="mono warning-text">OFF</strong></div>
            <div className="kv-row"><span>网页端下单路由</span><strong className="mono warning-text">NONE</strong></div>
            <div className="kv-row"><span>Smart Money 强平闸门</span><strong className="mono">R:R &lt; 1.2 强制压至 ≤55 分不给方向</strong></div>
          </div>
        </Panel>
      </div>

      <Panel
        className="section-gap"
        kicker="TRACK B · SMART MONEY SIGNALS"
        title={`Smart Money 历史评分信号队列（当前筛选 ≥${minScore} 分：${logs.length} 条）`}
        description="来自 calib.db.score_log（仅展示客观评分、Regime 与判断依据，不含一键下单）"
        flush
        right={
          <>
            {[0, 60, 70].map((val) => (
              <button key={val} className={`button ${minScore === val ? "active" : ""}`} onClick={() => setMinScore(val)}>
                {val === 0 ? "全部" : `≥${val} 分`}
              </button>
            ))}
          </>
        }
      >
        <div className="table-scroll" style={{ maxHeight: 440, overflowY: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>时间</th>
                <th>标的</th>
                <th>方向 / 结论</th>
                <th className="right">总分</th>
                <th className="right">价格</th>
                <th className="right">Regime</th>
                <th>判断依据 (WHY)</th>
              </tr>
            </thead>
            <tbody>
              {logs.map((row, idx) => (
                <tr key={`${row.coin}-${row.ts}-${idx}`}>
                  <td className="mono" style={{ whiteSpace: "nowrap" }}>{formatLocalTime(row.time)}</td>
                  <td><strong>{row.coin}</strong></td>
                  <td><StatusChip text={`${row.direction.toUpperCase()} · ${row.verdict}`} tone={scoreTone(row.total)} /></td>
                  <td className="right mono"><strong>{row.total.toFixed(1)}</strong></td>
                  <td className="right mono">{formatPrice(row.price)}</td>
                  <td className="right mono">
                    {row.regimePct !== null ? `${row.regimePct > 0 ? "+" : ""}${row.regimePct}%` : "—"}
                    {row.isRangeRegime ? <span className="tag warn" style={{ marginLeft: 5 }}>震荡</span> : null}
                  </td>
                  <td style={{ fontSize: 11.5, color: "var(--text-soft)" }}>{row.why.join("；") || "—"}</td>
                </tr>
              ))}
              {logs.length === 0 && (
                <tr>
                  <td colSpan={7}>
                    <EmptyState title="当前阈值下无信号记录" description="可切换为「全部」或「≥60 分」查看完整扫描历史。" />
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </Panel>
    </div>
  );
}
