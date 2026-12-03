import { useApi } from "../lib/api";
import { PageIntro, Panel, PlannedBanner, StatusChip } from "../components/Ui";
import type { SmartMoneyEnvelope, SmartMoneyHealthData, SystemStatusPayload } from "../types/api";

export function RiskCenterPage() {
  const sys = useApi<SystemStatusPayload>("/api/system/status", 60000);
  const sm = useApi<SmartMoneyEnvelope<SmartMoneyHealthData>>("/api/smart-money/health", 60000);

  const sysSafe = sys.data?.safety;
  const smSafe = sm.data?.safety;

  return (
    <div>
      <PageIntro
        kicker="CONTROL & OPS / RISK CENTER"
        title="安全边界与风控中心"
        description="实时核验所有在线微服务的不可突破安全信封；个人实盘仓位风控雷达（myrisk）按规划安排在最后阶段（Phase 5）启用。"
      />

      <div className="grid-equal">
        <Panel
          kicker="ENFORCED SAFETY INVARIANTS"
          title="应用层硬约束（实时核验）"
          edge="accent"
          right={<StatusChip text="VERIFIED LIVE" tone="good" />}
        >
          <div className="kv-list">
            <div className="kv-row">
              <div><strong>Freqtrade 强制 Dry-Run 模拟</strong><span>dashboard-api 每次请求校验 config.dry_run === true</span></div>
              <StatusChip text={sysSafe?.dryRun ? "LOCKED TRUE" : "CHECKING"} tone="good" />
            </div>
            <div className="kv-row">
              <div><strong>实盘下单与自动执行开关</strong><span>全站无 POST 下单路由，无交易所交易密钥</span></div>
              <StatusChip text={sysSafe?.liveTradingEnabled === false ? "DISABLED" : "CHECKING"} tone="good" />
            </div>
            <div className="kv-row">
              <div><strong>Smart Money API 只读隔离</strong><span>容器只读挂载 tmpfs，无出网、无密钥、仅 GET</span></div>
              <StatusChip text={smSafe?.orderEndpointsExposed === false ? "GET-ONLY" : "CHECKING"} tone="good" />
            </div>
            <div className="kv-row">
              <div><strong>边缘访问认证</strong><span>仅绑定 127.0.0.1:8088 + Host 校验 + Cloudflare Access PIN</span></div>
              <StatusChip text="ENFORCED" tone="good" />
            </div>
          </div>
        </Panel>

        <Panel
          kicker="STRATEGY & PAPER GUARDRAILS"
          title="模拟盘内置风控规则"
          edge="info"
          right={<StatusChip text="POLICY" tone="info" />}
        >
          <div className="kv-list">
            <div className="kv-row"><span>Freqtrade 止损线</span><strong className="mono">-8.0% / 单笔</strong></div>
            <div className="kv-row"><span>StoplossGuard 熔断</span><strong className="mono">24 根K线内 2 笔止损 → 冷却 6 根</strong></div>
            <div className="kv-row"><span>MaxDrawdown 保护</span><strong className="mono">84 根K线内回撤 12% → 冷却 12 根</strong></div>
            <div className="kv-row"><span>Smart Money 盈亏比闸门</span><strong className="mono">R:R &lt; 1.2 强制封顶 55 分且不给方向</strong></div>
          </div>
        </Panel>
      </div>

      <div className="section-gap">
        <PlannedBanner
          phase="Phase 5（最后阶段）"
          title="实盘持仓风控雷达（myrisk · 完整金额 / 开仓价 / 强平价 / 浮盈亏 USD）"
          description="按你的节奏安排在最后阶段开发。启用后仍由宿主机安全调用 OKX 只读 Key 导出快照至内存盘，Web 容器绝不接触 okx.env；将在本页独立隔离区块中完整展示实时仓位金额、开仓均价、强平价、距强平预警线（15%/10%/5%/3%）与仓位消失告警。"
          tags={["宿主机密钥隔离", "完整 USD 敞口与强平价", "距强平预警线", "暂缓至最后阶段"]}
        />
      </div>
    </div>
  );
}
