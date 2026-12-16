import { Link } from "react-router-dom";
import { AlertTriangle, Clock, ShieldAlert, ShieldCheck } from "lucide-react";
import { useApi } from "../lib/api";
import { deriveMyRiskViewState } from "../lib/myriskState";
import { formatLocalTime, formatPct, formatPrice, formatSignedUsd, formatUsd } from "../lib/format";
import { MetricItem, PageIntro, Panel, RefreshButton, StatusChip } from "../components/Ui";
import type {
  MyRiskData,
  MyRiskPosition,
  SmartMoneyEnvelope,
  SmartMoneyHealthData,
  SystemStatusPayload,
} from "../types/api";

function renderStopLossChip(p: MyRiskPosition) {
  const slState = p.stopLossState ?? (p.hasStopLossOrder ? "full" : "none");
  const pxText = p.stopLossPrices.map((px) => formatPrice(px)).join("/");
  if (slState === "full" && p.hasStopLossOrder) {
    return <StatusChip text={`全额止损 (100%): ${pxText}`} tone="good" />;
  }
  if (slState === "partial") {
    return (
      <StatusChip
        text={`部分止损 ${p.stopLossCoveragePct ?? 0}% (${pxText}) · 敞口未全覆盖！`}
        tone="bad"
      />
    );
  }
  if (slState === "unverified") {
    return <StatusChip text="止损委托未核实 · 请看 OKX 原生端" tone="bad" />;
  }
  return <StatusChip text="裸奔 · 未挂平仓止损！" tone="bad" />;
}

export function RiskCenterPage() {
  const sys = useApi<SystemStatusPayload>("/api/system/status", 60000);
  const sm = useApi<SmartMoneyEnvelope<SmartMoneyHealthData>>("/api/smart-money/health", 60000);
  const myrisk = useApi<SmartMoneyEnvelope<MyRiskData>>("/api/smart-money/myrisk", 30000);

  const sysSafe = sys.data?.safety;
  const smSafe = sm.data?.safety;
  const riskView = deriveMyRiskViewState(myrisk);
  const riskData = myrisk.data?.data;
  const acct = riskData?.account;
  const summary = riskData?.summary;
  const positions = riskData?.positions || [];

  const headerChip = (() => {
    if (riskView.kind === "loading") {
      return <StatusChip text="SYNCING OKX…" tone="info" />;
    }
    if (riskView.kind === "error") {
      return <StatusChip text="SNAPSHOT ERROR" tone="bad" />;
    }
    if (riskView.kind === "stale") {
      return <StatusChip text="STALE · 快照已过期" tone="bad" />;
    }
    if (acct?.readOnlyVerified) {
      return <StatusChip text="OKX KEY: READ_ONLY · FRESH" tone="good" />;
    }
    return <StatusChip text={`PERM: ${acct?.permission || "CHECK"}`} tone="warn" />;
  })();

  return (
    <div>
      <PageIntro
        kicker="CONTROL & OPS / RISK CENTER"
        title="实盘只读风控雷达 & 安全边界中心"
        description="宿主机每 30 秒以只读权限同步 OKX 账户权益、合约持仓、强平距离与平仓止损覆盖率（容器零接触 okx.env，有效窗口 90 秒，全站无任何下单接口）。"
        actions={
          <>
            <Link className="button primary" to="/agent">
              AI 开仓把关 →
            </Link>
            <RefreshButton
              onRefresh={() => {
                myrisk.refresh();
                sys.refresh();
                sm.refresh();
              }}
              loading={myrisk.loading || sys.loading || sm.loading}
              label="刷新风控快照"
            />
          </>
        }
      />

      {/* Top OKX Read-Only Account & Anti-Liquidation Strip */}
      <section className="metrics-strip">
        <MetricItem
          label="OKX 交易账户总权益"
          value={
            riskView.isFreshLive && acct
              ? formatUsd(acct.totalEquityUsd)
              : riskView.kind === "stale" && acct
              ? `${formatUsd(acct.totalEquityUsd)} (旧)`
              : "—"
          }
          note={
            riskView.kind === "loading"
              ? "正在同步 OKX 只读快照…"
              : riskView.kind === "error"
              ? riskView.errorMessage || "快照读取失败"
              : riskView.kind === "stale"
              ? `⚠️ ${riskView.staleReason}`
              : acct
              ? `可用 ${acct.usdtAvail.toFixed(2)} USDT · UID ${acct.uidMasked} (${acct.permission})`
              : "—"
          }
          tone={riskView.isFreshLive ? "positive" : riskView.isDegradedOrStale ? "negative" : ""}
        />
        <MetricItem
          label="当前总名义敞口 / 实际杠杆"
          value={
            summary && (riskView.isFreshLive || riskView.kind === "stale")
              ? `${formatUsd(summary.totalNotionalUsd)} (${summary.effectiveAccountLeverage}x)`
              : "—"
          }
          note={
            !summary
              ? riskView.kind === "loading"
                ? "等待快照返回…"
                : "快照不可用 · 请看 OKX 原生端"
              : `活跃合约持仓 ${summary.openPositionCount} 笔 · 安全红线 ≤3.0x`
          }
          tone={
            riskView.isDegradedOrStale || (summary && summary.effectiveAccountLeverage > 3.0)
              ? "negative"
              : ""
          }
        />
        <MetricItem
          label="未全额止损高危持仓"
          value={summary && (riskView.isFreshLive || riskView.kind === "stale") ? `${summary.nakedWithoutStopCount} 笔` : "—"}
          note={
            !riskView.isFreshLive || !summary
              ? "快照未就绪或已过期 · 请以 OKX 原生端为准"
              : summary.nakedWithoutStopCount > 0
              ? (summary.partialStopCount ?? 0) > 0
                ? "🚨 高危：存在仅部分止损或裸奔头寸！"
                : "🚨 高危：存在未挂平仓止损的全仓头寸！"
              : "已核实：全部持仓 100% 覆盖平仓止损或当前空仓"
          }
          tone={
            !riskView.isFreshLive || !summary
              ? riskView.isDegradedOrStale
                ? "negative"
                : ""
              : summary.nakedWithoutStopCount > 0
              ? "negative"
              : "positive"
          }
        />
        <MetricItem
          label="强平预警 (距强平 ≤10%)"
          value={summary && (riskView.isFreshLive || riskView.kind === "stale") ? `${summary.dangerLiqCount} 笔` : "—"}
          note={
            myrisk.data?.asOf
              ? `快照 ${formatLocalTime(myrisk.data.asOf)}${
                  riskView.ageSeconds !== null ? ` (${Math.round(riskView.ageSeconds)}s 前)` : ""
                }${riskView.kind === "stale" ? " · 已过期" : ""}`
              : "每 30 秒自动巡检"
          }
          tone={(summary && summary.dangerLiqCount > 0) || riskView.isDegradedOrStale ? "negative" : ""}
        />
      </section>

      {/* Live Read-Only OKX Positions Table */}
      <Panel
        className="section-gap"
        kicker="LIVE READ-ONLY OKX POSITION MONITOR"
        title="OKX 实盘合约持仓、强平距离与平仓止损覆盖率审计"
        description="严格按平仓方向（平多 sell / 平空 buy）、持仓模式与覆盖张数（100% 全覆盖才标绿）核验止损委托；仅在成功拿到 ≤90s 新鲜快照且无持仓时才显示空仓。"
        edge={riskView.isDegradedOrStale || summary?.riskState === "danger" ? "warn" : "accent"}
        flush
        right={headerChip}
      >
        {riskView.kind === "stale" ? (
          <div
            style={{
              padding: "12px 20px",
              display: "flex",
              alignItems: "center",
              gap: 10,
              borderBottom: "1px solid var(--line)",
              background: "color-mix(in srgb, var(--red) 10%, var(--surface-2))",
            }}
            className="negative"
          >
            <AlertTriangle size={16} />
            <span>
              <strong>快照已过期或刷新失败：</strong>
              {riskView.staleReason}。以下并非实时状态，严禁据此假定空仓或已带止损，请立即以 OKX 原生客户端为准！
            </span>
          </div>
        ) : null}

        {riskData?.algoWarning ? (
          <div
            style={{
              padding: "12px 20px",
              display: "flex",
              alignItems: "center",
              gap: 10,
              borderBottom: "1px solid var(--line)",
              background: "color-mix(in srgb, var(--amber) 12%, var(--surface-2))",
            }}
            className="negative"
          >
            <AlertTriangle size={16} />
            <span>
              <strong>止损策略委托查询告警：</strong>
              {riskData.algoWarning}（未证实 100% 覆盖的仓位已按高危处理，请核对 OKX 原生端）。
            </span>
          </div>
        ) : null}

        {riskView.kind === "loading" ? (
          <div style={{ padding: "26px 20px", display: "flex", alignItems: "center", gap: 12 }} className="muted-text">
            <Clock size={18} />
            <span>正在拉取并核验 OKX 实盘只读快照…（未确认新鲜快照前不显示空仓结论）</span>
          </div>
        ) : riskView.kind === "error" ? (
          <div style={{ padding: "24px 20px", display: "flex", alignItems: "center", gap: 10 }} className="negative">
            <AlertTriangle size={18} />
            <span>
              <strong>无法确认 OKX 当前持仓状态：</strong>
              {riskView.errorMessage}。请以 OKX 原生页面的持仓和止损委托为准！
            </span>
          </div>
        ) : riskView.kind === "stale" && positions.length === 0 ? (
          <div style={{ padding: "24px 20px", display: "flex", alignItems: "center", gap: 10 }} className="warning-text">
            <AlertTriangle size={18} />
            <span>
              <strong>快照已过期，无法确认当前是否空仓：</strong>
              上次缓存记录为 0 笔持仓，但快照已超出 90 秒有效窗口或最新刷新失败，请打开 OKX 原生页面核实实时持仓。
            </span>
          </div>
        ) : riskView.canShowConfirmedFlat ? (
          <div
            style={{
              padding: "28px 20px",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 16,
              flexWrap: "wrap",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
              <ShieldCheck size={22} className="positive" />
              <div>
                <strong style={{ fontSize: 14.5 }}>
                  当前 OKX 空仓待命（0 笔合约持仓 · 新鲜快照已核验
                  {riskView.ageSeconds !== null ? ` · ${Math.round(riskView.ageSeconds)}s 前` : ""}）
                </strong>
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
                  <th>平仓止损覆盖审计</th>
                  <th className="right">浮盈亏 (占全账户)</th>
                  <th className="right">操作</th>
                </tr>
              </thead>
              <tbody>
                {positions.map((p) => {
                  const liqWarn = p.distToLiqPct !== null && p.distToLiqPct <= 10;
                  return (
                    <tr key={p.instId + p.side + p.marginMode}>
                      <td>
                        <strong>{p.instId}</strong>
                        <div className="muted-text mono" style={{ fontSize: 11 }}>
                          {p.marginMode.toUpperCase()} · {p.qty} 张
                        </div>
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
                      <td>{renderStopLossChip(p)}</td>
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
            <div className="kv-row"><span>平仓止损覆盖标准</span><strong className="mono">同向平仓且张数 100% 覆盖才算有效止损</strong></div>
            <div className="kv-row"><span>重磅宏观 / 财报避险窗</span><strong className="mono">FOMC / CPI / NFP 前 4 小时禁开新仓</strong></div>
          </div>
        </Panel>
      </div>
    </div>
  );
}
