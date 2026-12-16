import { useApi } from "../lib/api";
import { formatLocalTime } from "../lib/format";
import { MetricItem, PageIntro, Panel, ProgressBar, RefreshButton, StatusChip } from "../components/Ui";
import type {
  ResearchEnvelope,
  ResearchStatusData,
  SmartMoneyEnvelope,
  SmartMoneyHealthData,
  SystemStatusPayload,
} from "../types/api";

export function SystemOpsPage() {
  const sys = useApi<SystemStatusPayload>("/api/system/status", 30000);
  const sm = useApi<SmartMoneyEnvelope<SmartMoneyHealthData>>("/api/smart-money/health", 30000);
  const research = useApi<ResearchEnvelope<ResearchStatusData>>("/api/research/status", 60000);

  const s = sys.data;
  const smh = sm.data?.data;
  const containers = Object.entries(s?.docker?.containers || {});

  const refreshAll = () => {
    sys.refresh();
    sm.refresh();
    research.refresh();
  };

  return (
    <div>
      <PageIntro
        kicker="CONTROL & OPS / SYSTEM & OPS"
        title="统一运维驾驶舱 · Pi / Docker / Research / Smart Money"
        description="实时监控 Raspberry Pi 硬件负载、全部 7 个只读与模拟盘 Docker 容器、Phase 4 研究快照鲜度以及 Smart Money 11 项全链路体检。"
        actions={
          <RefreshButton
            onRefresh={refreshAll}
            loading={sys.loading || sm.loading || research.loading}
            label="立即体检"
            syncingLabel="体检中…"
          />
        }
      />

      <section className="metrics-strip">
        <MetricItem
          label="PI NODE"
          value={s ? `${s.node.name} · ${s.node.health}/100` : "—"}
          note={s ? `运行时间 ${s.node.uptime} · ${s.node.status.toUpperCase()}` : "读取中…"}
          tone={s && s.node.health >= 80 ? "positive" : "warning-text"}
        />
        <MetricItem
          label="DOCKER ENGINE"
          value={s?.docker?.version || "—"}
          note={s ? `${containers.length} 核心容器监控中` : "读取中…"}
          tone={s?.docker?.status === "running" ? "positive" : "warning-text"}
        />
        <MetricItem
          label="SMART MONEY HEALTH"
          value={smh ? smh.overall.toUpperCase() : "—"}
          note={smh ? `${smh.errorCount} 错误 / ${smh.warningCount} 警告 · ${smh.totalDbMb} MB SQLite` : "读取中…"}
          tone={smh?.overall === "healthy" ? "positive" : smh?.overall === "error" ? "negative" : "warning-text"}
        />
        <MetricItem
          label="PHASE 4 SNAPSHOT"
          value={research.data ? (research.data.stale ? "STALE" : "FRESH") : "—"}
          note={research.data?.asOf ? `asOf ${research.data.asOf.slice(0, 10)}` : "读取中…"}
          tone={research.data && !research.data.stale ? "positive" : "warning-text"}
        />
      </section>

      <Panel className="section-gap" kicker="RASPBERRY PI HARDWARE" title="宿主机实时资源" edge="accent">
        <div className="grid-equal">
          {(s?.hardware || []).map((hw) => (
            <div key={hw.label} style={{ display: "grid", gap: 6, padding: 12, border: "1px solid var(--line)", background: "var(--bg)" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline" }}>
                <span className="eyebrow">{hw.label}</span>
                <strong className="mono" style={{ fontSize: 16 }}>{hw.value}</strong>
              </div>
              <ProgressBar value={hw.level} tone={hw.level >= 80 ? "red" : hw.level >= 65 ? "amber" : ""} />
              <small className="muted-text">{hw.detail}</small>
            </div>
          ))}
        </div>
      </Panel>

      <div className="grid-two section-gap">
        <Panel
          kicker="SMART MONEY 11-CHECK HEALTH"
          title="链上聪明钱 & 带单员全链路体检"
          description={sm.data ? `内存盘投影生成于 ${formatLocalTime(sm.data.generatedAt)} · 延迟 ${sm.data.freshness.ageSeconds}s` : "读取中…"}
          edge={smh?.overall === "healthy" ? "accent" : "warn"}
          flush
        >
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>体检项</th>
                  <th>状态</th>
                  <th>详情</th>
                </tr>
              </thead>
              <tbody>
                {(smh?.checks || []).map((c) => (
                  <tr key={c.key}>
                    <td><strong>{c.label}</strong></td>
                    <td>
                      <StatusChip
                        text={c.status}
                        tone={c.status === "healthy" ? "good" : c.status === "warning" ? "warn" : "bad"}
                      />
                    </td>
                    <td className="mono" style={{ fontSize: 11.5 }}>{c.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>

        <div style={{ display: "grid", gap: 16, alignContent: "start" }}>
          <Panel kicker="DOCKER CONTAINERS" title="容器运行状态" edge="info" flush>
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>容器名</th>
                    <th>镜像</th>
                    <th className="right">状态</th>
                  </tr>
                </thead>
                <tbody>
                  {containers.map(([name, info]) => (
                    <tr key={name}>
                      <td className="mono"><strong>{name}</strong></td>
                      <td className="mono muted-text" style={{ fontSize: 11 }}>{info.image}</td>
                      <td className="right">
                        <StatusChip text={info.status} tone={/healthy|running/i.test(info.status) ? "good" : "warn"} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>

          <Panel kicker="SQLITE STORAGE" title={`Smart Money 本地数据库（合计 ${smh?.totalDbMb ?? 0} MB）`} flush>
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>数据库</th>
                    <th className="right">大小</th>
                    <th className="right">状态</th>
                  </tr>
                </thead>
                <tbody>
                  {(smh?.databases || []).map((db) => (
                    <tr key={db.name}>
                      <td className="mono"><strong>{db.name}</strong></td>
                      <td className="right mono">{db.sizeMb.toFixed(2)} MB</td>
                      <td className="right"><StatusChip text={db.exists ? "ONLINE" : "MISSING"} tone={db.exists ? "good" : "bad"} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>
        </div>
      </div>
    </div>
  );
}
