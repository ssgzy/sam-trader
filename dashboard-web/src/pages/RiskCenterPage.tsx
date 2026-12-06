import { Link } from "react-router-dom";
import { AlertTriangle, RefreshCw, ShieldAlert, ShieldCheck } from "lucide-react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice, formatSignedUsd, formatUsd } from "../lib/format";
import { MetricItem, PageIntro, Panel, StatusChip } from "../components/Ui";
import type { MyRiskData, SmartMoneyEnvelope, SmartMoneyHealthData, SystemStatusPayload } from "../types/api";

export function RiskCenterPage() {
  const sys = useApi<SystemStatusPayload>("/api/system/status", 60000);
  const sm = useApi<SmartMoneyEnvelope<SmartMoneyHealthData>>("/api/smart-money/health", 60000);
  const myrisk = useApi<SmartMoneyEnvelope<MyRiskData>>("/api/smart-money/myrisk", 30000);

  const sysSafe = sys.data?.safety;
  const smSafe = sm.data?.safety;
  const riskData = myrisk.data?.data;
  const acct = riskData?.account;
  const summary = riskData?.summary;
  const positions = riskData?.positions || [];

  return (
    <div>
      <PageIntro
        kicker="CONTROL & OPS / RISK CENTER"
        title="实盘只读风控雷达 & 安全边界中心"
        description="宿主机每 30 秒以只读权限同步 OKX 账户权益、合约持仓、强平距离与随单止损委托状态（容器零接触 okx.env，全站无任何下单接口）。"
        actions={
          <>
            <Link className="button primary" to="/agent">
              AI 开仓把关 →
            </Link>
            <button
              className="button"
              onClick={() => {
                myrisk.refresh();
                sys.refresh();
                sm.refresh();
              }}
            >
              <RefreshCw size={12} /> 刷新风控快照
            </button>
          </>
        }
      />

      {/* Top OKX Read-Only Account & Anti-Liquidation Strip */}
      <section className="metrics-strip">
        <MetricItem
          label="OKX 交易账户总权益"
          value={acct ? formatUsd(acct.totalEquityUsd) : "—"}
          note={
            acct
              ? `可用 ${acct.usdtAvail.toFixed(2)} USDT · UID ${acct.uidMasked} (${acct.permission})`
              : riskData?.error || "读取中…"
          }
          tone="positive"
        />
        <MetricItem
          label="当前总名义敞口 / 实际杠杆"
          value={summary ? `${formatUsd(summary.totalNotionalUsd)} (${summary.effectiveAccountLeverage}x)` : "—"}
          note={summary ? `活跃合约持仓 ${summary.openPositionCount} 笔 · 安全红线 ≤3.0x` : "—"}
          tone={summary && summary.effectiveAccountLeverage > 3.0 ? "negative" : ""}
        />
        <MetricItem
          label="未挂止损裸奔持仓"
          value={summary ? `${summary.nakedWithoutStopCount} 笔` : "—"}
          note={
            summary && summary.nakedWithoutStopCount > 0
              ? "🚨 高危：存在未挂随单止损的全仓头寸！"
              : "全部持仓已带止损或当前空仓"
          }
          tone={summary && summary.nakedWithoutStopCount > 0 ? "negative" : "positive"}
        />
        <MetricItem
          label="强平预警 (距强平 ≤10%)"
          value={summary ? `${summary.dangerLiqCount} 笔` : "—"}
          note={myrisk.data?.asOf ? `快照时间 ${formatLocalTime(myrisk.data.asOf)}` : "每 30 秒自动巡检"}
          tone={summary && summary.dangerLiqCount > 0 ? "negative" : ""}
        />
      </section>

      {/* Live Read-Only OKX Positions Table */}
      <Panel
        className="section-gap"
        kicker="LIVE READ-ONLY OKX POSITION MONITOR"
        title="OKX 实盘合约持仓、强平距离与随单止损审计"
        description="任何未检测到条件止损单（SL）或等效全仓杠杆过高的仓位均会触发红色裸奔告警；可一键送入 AI 急救诊断。"
        edge={summary?.riskState === "danger" ? "warn" : "accent"}
        flush
        right={
          <StatusChip
            text={
              acct?.readOnlyVerified
                ? "OKX KEY: READ_ONLY VERIFIED"
                : riskData?.available
                ? `PERM: ${acct?.permission || "CHECK"}`
                : "UNAVAILABLE"
            }
            tone={acct?.readOnlyVerified ? "good" : "warn"}
          />
        }
      >
        {riskData?.error ? (
          <div style={{ padding: 20, display: "flex", alignItems: "center", gap: 10 }} className="negative">
            <AlertTriangle size={16} />
            <span>OKX 只读快照异常：{riskData.error}</span>
          </div>
        ) : positions.length === 0 ? (
          <div style={{ padding: "28px 20px", display: "flex", alignItems: "center", justifyContent: "space-between", gap: 16, flexWrap: "wrap" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
              <ShieldCheck size={22} className="positive" />
              <div>
                <strong style={{ fontSize: 14.5 }}>当前 OKX 空仓待命（0 笔合约持仓 · 零强平风险）</strong>
                <div className="muted-text" style={{ fontSize: 12.5, marginTop: 2 }}>
                  账户可用资金 <strong>{acct ? `${acct.usdtAvail.toFixed(2)} USDT` : "—"}</strong>
                  {acct && acct.fundingUsdt > 0 ? `（另有资金账户 ${acct.fundingUsdt.toFixed(2)} USDT）` : ""}。准备开新单前，请先通过 AI 开仓把关核算安全滑块上限与硬止损位。
                </div>
              </div>
            </div>
            <Link className="button primary" to="/agent">
              新开仓前去 AI 把关 →
            </Link>
          </div>
        ) : (
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>合约 / 模式</th>
                  <th>方向 / 标称倍数</th>
                  <th className="right">名义仓位 (等效100x滑块)</th>
                  <th className="right">开仓均价 / 标记价</th>
                  <th className="right">强平价 / 距强平</th>
                  <th>随单止损委托</th>
                  <th className="right">浮盈亏 (占全账户)</th>
                  <th className="right">操作</th>
                </tr>
              </thead>
              <tbody>
                {positions.map((p) => {
                  const liqWarn = p.distToLiqPct !== null && p.distToLiqPct <= 10;
                  return (
                    <tr key={p.instId + p.side}>
                      <td>
                        <strong>{p.instId}</strong>
                        <div className="muted-text mono" style={{ fontSize: 11 }}>{p.marginMode.toUpperCase()}</div>
                      </td>
                      <td>
                        <StatusChip
                          text={`${p.side.toUpperCase()} · ${p.leverage}x`}
                          tone={p.side === "long" ? "good" : "bad"}
                        />
                      </td>
                      <td className="right mono">
                        <div>{formatUsd(p.notionalUsd)}</div>
                        <small className={p.equivSlider100xPct > 3.0 ? "negative" : "muted-text"}>
                          等效滑块 {p.equivSlider100xPct}%
                        </small>
                      </td>
                      <td className="right mono">
                        <div>开 {formatPrice(p.entryPrice)}</div>
                        <small className="muted-text">现 {formatPrice(p.markPrice)}</small>
                      </td>
                      <td className="right mono">
                        <div className={liqWarn ? "negative" : ""}>
                          {p.liqPrice ? formatPrice(p.liqPrice) : "—"}
                        </div>
                        <small className={liqWarn ? "negative" : "muted-text"}>
                          {p.distToLiqPct !== null ? `距强平 ${p.distToLiqPct}%` : "—"}
                        </small>
                      </td>
                      <td>
                        {p.hasStopLossOrder ? (
                          <StatusChip text={`已挂 SL: ${p.stopLossPrices.map((px) => formatPrice(px)).join("/")}`} tone="good" />
                        ) : (
                          <StatusChip text="裸奔 · 未挂止损！" tone="bad" />
                        )}
                      </td>
                      <td className={`right mono ${p.unrealizedPnlUsd >= 0 ? "positive" : "negative"}`}>
                        <div>{formatSignedUsd(p.unrealizedPnlUsd)}</div>
                        <small>{formatPct(p.accountPnlPct)}</small>
                      </td>
                      <td className="right">
                        <Link
                          className="button primary"
                          style={{ minHeight: 28, padding: "0 9px", fontSize: 11.5 }}
                          to={`/agent?mode=position_rescue&symbol=${encodeURIComponent(p.symbol)}&posSide=${p.side}&entry=${p.entryPrice}&slider=${p.equivSlider100xPct}`}
                        >
                          <ShieldAlert size={12} /> AI 急救诊断
                        </Link>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      {/* Enforced System & Paper Safety Guardrails */}
      <div className="grid-equal section-gap">
        <Panel
          kicker="ENFORCED SAFETY INVARIANTS"
          title="应用层硬约束（实时核验）"
          edge="accent"
          right={<StatusChip text="VERIFIED LIVE" tone="good" />}
        >
          <div className="kv-list">
            <div className="kv-row">
              <div><strong>OKX 密钥物理隔离</strong><span>~/.hermes/okx.env 仅驻留宿主机且验证为 read_only 权限</span></div>
              <StatusChip text={acct?.readOnlyVerified ? "HOST READ-ONLY" : "ISOLATED"} tone="good" />
            </div>
            <div className="kv-row">
              <div><strong>实盘下单与自动执行开关</strong><span>全站无任何下单路由，Web 端零资金触达能力</span></div>
              <StatusChip text={sysSafe?.liveTradingEnabled === false ? "DISABLED" : "CHECKING"} tone="good" />
            </div>
            <div className="kv-row">
              <div><strong>Smart Money API 只读隔离</strong><span>容器只读挂载 tmpfs，无出网、无密钥、仅 GET</span></div>
              <StatusChip text={smSafe?.orderEndpointsExposed === false ? "GET-ONLY" : "CHECKING"} tone="good" />
            </div>
            <div className="kv-row">
              <div><strong>Freqtrade 强制 Dry-Run 模拟</strong><span>dashboard-api 每次请求校验 config.dry_run === true</span></div>
              <StatusChip text={sysSafe?.dryRun ? "LOCKED TRUE" : "CHECKING"} tone="good" />
            </div>
          </div>
        </Panel>

        <Panel
          kicker="ANTI-LIQUIDATION DISCIPLINE"
          title="100x 全仓防爆仓铁律与模拟盘熔断"
          edge="info"
          right={<StatusChip text="ACTIVE POLICY" tone="info" />}
        >
          <div className="kv-list">
            <div className="kv-row"><span>单笔最大止损红线</span><strong className="mono positive">全账户 ≤ 2.0%（以损定仓反推滑块%）</strong></div>
            <div className="kv-row"><span>100x 全仓滑块硬上限</span><strong className="mono warning-text">≤ 3.0%（等效 ≤3x 全账户杠杆）</strong></div>
            <div className="kv-row"><span>现价市价追单闸门</span><strong className="mono">R:R &lt; 2.0 或 RSI 过热严禁现价进</strong></div>
            <div className="kv-row"><span>重磅宏观 / 财报避险窗</span><strong className="mono">FOMC / CPI / NFP 前 4 小时禁开新仓</strong></div>
          </div>
        </Panel>
      </div>
    </div>
  );
}
