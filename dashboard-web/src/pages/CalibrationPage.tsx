import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import type { EChartsOption } from "echarts";
import {
  AlertTriangle,
  BookOpen,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  RefreshCw,
  Sliders,
  Target,
  XCircle,
} from "lucide-react";
import { useApi } from "../lib/api";
import { formatLocalTime, formatPct, formatPrice } from "../lib/format";
import {
  FIVE_REASONING_STEPS,
  FOUR_INVALIDATION_RULES,
  TWELVE_CONSTRAINTS,
} from "../lib/reasoningChainData";
import { EChartBox } from "../components/EChartBox";
import { MetricItem, PageIntro, Panel, ProgressBar, StatusChip } from "../components/Ui";
import type {
  CalibrationData,
  OpportunitiesData,
  PredictionItem,
  PredictionsData,
  SmartMoneyEnvelope,
} from "../types/api";

type CalibTab = "forecast" | "handbook" | "scoring";

const CLI_TEMPLATE = `python3 /home/sammier/hermes-work/aoying-tracker/forecast.py add \\
  --coin BTC --anchor 48764.5 --src "ETF周五收盘" \\
  --constraint "现货ETF周末不交易，持有人只能在美股时段申赎" \\
  --dir short --expect 47000 --hours 48 \\
  --invalidate 48764.5 --invalidate-cond "1h收盘站上48764.5" \\
  --reaction "回到锚点=解套盘抛压"`;

function renderPredictionStatus(item: PredictionItem) {
  if (item.status === "hit") {
    return <StatusChip text="命中 (HIT)" tone="good" />;
  }
  if (item.status === "miss") {
    return <StatusChip text={`未命中 · ${item.failStep || "待归因"}`} tone="warn" />;
  }
  if (item.status === "invalidated") {
    return <StatusChip text={`已失效 · ${item.failStep || "②约束/锚点"}`} tone="bad" />;
  }
  if (item.status === "pending_due") {
    return <StatusChip text="已到期 · 待 08:00 结算" tone="info" />;
  }
  return (
    <StatusChip
      text={`生效中 · 剩 ${Math.max(0, item.hoursRemaining).toFixed(1)}h`}
      tone="info"
    />
  );
}

export function CalibrationPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const rawTab = searchParams.get("tab");
  const activeTab: CalibTab =
    rawTab === "handbook" || rawTab === "scoring" ? rawTab : "forecast";

  const [settledFilter, setSettledFilter] = useState<"all" | "hit" | "miss" | "invalidated">("all");
  const [constraintCat, setConstraintCat] = useState<"all" | "tradfi" | "derivatives" | "tokenomics" | "onchain">("all");
  const [v2BucketSplit, setV2BucketSplit] = useState<"oos" | "purgedOos" | "full">("oos");
  const [showRawMd, setShowRawMd] = useState(false);
  const [copiedCli, setCopiedCli] = useState(false);

  const opp = useApi<SmartMoneyEnvelope<OpportunitiesData>>("/api/smart-money/opportunities", 60000);
  const calApi = useApi<SmartMoneyEnvelope<CalibrationData>>("/api/smart-money/calibration", 60000);
  const pred = useApi<SmartMoneyEnvelope<PredictionsData>>("/api/smart-money/predictions", 30000);

  const calib = calApi.data?.data ?? opp.data?.data?.calibration;
  const predData = pred.data?.data;
  const predSummary = predData?.summary;
  const allItems = predData?.items || [];

  const openItems = useMemo(
    () => allItems.filter((i) => i.status === "active" || i.status === "pending_due"),
    [allItems]
  );
  const settledItems = useMemo(() => {
    const base = allItems.filter((i) => i.status === "hit" || i.status === "miss" || i.status === "invalidated");
    if (settledFilter === "all") return base;
    return base.filter((i) => i.status === settledFilter);
  }, [allItems, settledFilter]);

  const nearestHours = useMemo(() => {
    const hrs = openItems.map((i) => i.hoursRemaining).filter((h) => Number.isFinite(h) && h > 0);
    return hrs.length ? Math.min(...hrs) : null;
  }, [openItems]);

  const failChartOption: EChartsOption = useMemo(() => {
    const rows = predSummary?.failStepBreakdown || [
      { step: "②约束/锚点", count: 0 },
      { step: "③持仓者", count: 0 },
      { step: "④动机", count: 0 },
      { step: "⑤时间窗", count: 0 },
    ];
    return {
      tooltip: { trigger: "axis" },
      grid: { left: 92, right: 20, top: 14, bottom: 24 },
      xAxis: {
        type: "value",
        minInterval: 1,
        axisLabel: { color: "#8a9993", fontSize: 10 },
        splitLine: { lineStyle: { color: "rgba(128,128,128,0.15)" } },
      },
      yAxis: {
        type: "category",
        inverse: true,
        data: rows.map((r) => r.step),
        axisLabel: { color: "#9aa5b1", fontSize: 11.5 },
      },
      series: [
        {
          type: "bar",
          barMaxWidth: 22,
          data: rows.map((r) => ({
            value: r.count,
            itemStyle: {
              color:
                r.step.includes("②")
                  ? "#e06c75"
                  : r.step.includes("④")
                  ? "#e5b95f"
                  : r.step.includes("③")
                  ? "#78a9e8"
                  : "#6f7d78",
            },
          })),
        },
      ],
    };
  }, [predSummary]);

  const histOption: EChartsOption = useMemo(() => {
    const h = calib?.histogram || { lt60: 0, "60_69": 0, "70_84": 0, gte85: 0 };
    return {
      tooltip: { trigger: "axis" },
      grid: { left: 44, right: 16, top: 20, bottom: 28 },
      xAxis: {
        type: "category",
        data: ["<60 不建议", "60-69 观察", "70-84 等触发", "≥85 重点研究"],
        axisLabel: { color: "#8a9993", fontSize: 11 },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: "#8a9993", fontSize: 10 },
        splitLine: { lineStyle: { color: "rgba(128,128,128,0.15)" } },
      },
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

  const cumCurveOption: EChartsOption = useMemo(() => {
    const pts = calib?.cumulativeCurve || [];
    return {
      tooltip: { trigger: "axis" },
      legend: { top: 0, textStyle: { color: "#8a9993", fontSize: 11 } },
      grid: { left: 52, right: 50, top: 34, bottom: 28 },
      xAxis: {
        type: "category",
        data: pts.map((p) => (p.time ? formatLocalTime(p.time).slice(5, 16) : "")),
        axisLabel: { color: "#8a9993", fontSize: 10 },
      },
      yAxis: [
        {
          type: "value",
          name: "累计净 EV %",
          nameTextStyle: { color: "#8a9993", fontSize: 10 },
          axisLabel: { color: "#8a9993", fontSize: 10, formatter: "{value}%" },
          splitLine: { lineStyle: { color: "rgba(128,128,128,0.15)" } },
        },
        {
          type: "value",
          name: "累计样本",
          nameTextStyle: { color: "#8a9993", fontSize: 10 },
          axisLabel: { color: "#8a9993", fontSize: 10 },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: "全样本累计净 EV",
          type: "line",
          smooth: true,
          showSymbol: false,
          data: pts.map((p) => p.cumAvgNetEvPct),
          lineStyle: { color: "#4fe0a5", width: 2 },
        },
        {
          name: "≥70分累计净 EV",
          type: "line",
          smooth: true,
          showSymbol: false,
          data: pts.map((p) => p.top70CumNetEvPct),
          lineStyle: { color: "#e5b95f", width: 2, type: "dashed" },
        },
        {
          name: "累计回看数",
          type: "bar",
          yAxisIndex: 1,
          barMaxWidth: 10,
          data: pts.map((p) => p.cumCount),
          itemStyle: { color: "rgba(120,169,232,0.22)" },
        },
      ],
    };
  }, [calib]);

  const filteredConstraints = useMemo(() => {
    if (constraintCat === "all") return TWELVE_CONSTRAINTS;
    return TWELVE_CONSTRAINTS.filter((c) => c.category === constraintCat);
  }, [constraintCat]);

  const switchTab = (next: CalibTab) => {
    setSearchParams({ tab: next }, { replace: true });
  };

  return (
    <div>
      <PageIntro
        kicker="STRATEGY & PORTFOLIO / REASONING CHAIN, FORECAST AUDIT & CALIBRATION"
        title="熬鹰制度推理链 · 预测对答案台账与评分校准实验室"
        description="将「锚点 → 制度约束 → 被锁持仓者 → 动机量化 → 价窗与失效」变成事前锁死、到期自动结算（每天 08:00）与按环节归因的可证伪闭环，并与六维评分校准基线统一治理。"
        actions={
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <Link className="button primary" to="/agent">
              去 AI 开仓把关 →
            </Link>
            <button
              type="button"
              className="button"
              onClick={() => {
                pred.refresh();
                opp.refresh();
                calApi.refresh();
              }}
            >
              <RefreshCw size={12} /> 刷新台账
            </button>
          </div>
        }
      />

      {/* Three-Tab Switcher */}
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 16 }}>
        <button
          type="button"
          className={`button ${activeTab === "forecast" ? "amber-active" : ""}`}
          onClick={() => switchTab("forecast")}
        >
          <Target size={13} /> 预测对答案台账 (predictions.db · {predSummary?.totalCount ?? 0})
        </button>
        <button
          type="button"
          className={`button ${activeTab === "handbook" ? "amber-active" : ""}`}
          onClick={() => switchTab("handbook")}
        >
          <BookOpen size={13} /> 熬鹰 5 步推理链与 12 约束手册
        </button>
        <button
          type="button"
          className={`button ${activeTab === "scoring" ? "amber-active" : ""}`}
          onClick={() => switchTab("scoring")}
        >
          <Sliders size={13} /> 六维评分校准实验室 (eval {calib?.scoreEvalCount ?? 0} / {calib?.scoreLogCount ?? 0})
          {calib?.inversionAlert?.active ? (
            <span className="tag bad" style={{ marginLeft: 4 }}>V1 倒挂告警</span>
          ) : null}
        </button>
      </div>

      {/* ================= TAB 1: PREDICTIONS.DB FORECAST AUDIT LEDGER ================= */}
      {activeTab === "forecast" ? (
        <>
          <section className="metrics-strip">
            <MetricItem
              label="生效待对答案预测"
              value={predSummary ? `${predSummary.activeCount} 条` : "—"}
              note={
                nearestHours !== null
                  ? `最近一笔 ${nearestHours.toFixed(1)}h 后到期 · 每日 08:00 自动结算`
                  : "由 forecast.py add 事前锁死登记"
              }
              tone="positive"
            />
            <MetricItem
              label="30 样本正式校准进度"
              value={
                predSummary
                  ? `${predSummary.settledValidCount} / ${predSummary.calibrationTarget}`
                  : "—"
              }
              note={
                predSummary
                  ? `满 30 条前勿盲信小样本 · 已失效剔除 ${predSummary.invalidatedCount} 条`
                  : "读取中…"
              }
            />
            <MetricItem
              label="有效命中率 / 平均同向 EV"
              value={
                predSummary && predSummary.hitRatePct !== null
                  ? `${predSummary.hitRatePct}% (${formatPct(predSummary.avgRealizedEvPct ?? 0)})`
                  : "待首波到期"
              }
              note="命中标准：触及预期价 或 窗口内同向反应 ≥ 3.0%"
              tone={
                predSummary && predSummary.hitRatePct !== null
                  ? predSummary.hitRatePct >= 55
                    ? "positive"
                    : "warning-text"
                  : ""
              }
            />
            <MetricItem
              label="待 V4-Pro 深度复盘 (未命中)"
              value={predSummary ? `${predSummary.needsDeepReviewCount} 条` : "—"}
              note="Discord 回「复盘 预测」或运行 forecast.py fails"
              tone={predSummary && predSummary.needsDeepReviewCount > 0 ? "warning-text" : ""}
            />
          </section>

          {/* Active / Pending Institutional Anchors */}
          <Panel
            className="section-gap"
            kicker="ACTIVE INSTITUTIONAL ANCHORS · 事前写死禁止篡改"
            title={`当前生效中的推理链预测 (${openItems.length})`}
            description="每条预测在下单前写死 6 大要素（锚点、制度约束、预期价、时间窗、失效红线、预期反应）；同时已自动联动至「AI 开仓把关」供 DeepSeek 实时核验。"
            edge="accent"
          >
            {openItems.length === 0 ? (
              <div className="muted-text" style={{ padding: "8px 0" }}>
                当前暂无待结算预测。可在终端或通过 Discord 使用 <code className="mono">forecast.py add</code> 登记新锚点。
              </div>
            ) : (
              <div className="grid-equal">
                {openItems.map((item) => {
                  const invBreached =
                    item.currentPrice !== null &&
                    item.invalidatePx !== null &&
                    (item.expectDir === "long"
                      ? item.currentPrice <= item.invalidatePx
                      : item.currentPrice >= item.invalidatePx);

                  return (
                    <div
                      key={item.id}
                      style={{
                        padding: 16,
                        borderRadius: 8,
                        border: `1px solid ${invBreached ? "var(--red)" : "var(--line)"}`,
                        background: "var(--surface-2)",
                        display: "flex",
                        flexDirection: "column",
                        gap: 10,
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                          <span className="mono muted-text">#{item.id}</span>
                          <strong style={{ fontSize: 15 }}>{item.coin}</strong>
                          <StatusChip
                            text={item.expectDir === "long" ? "看多 LONG" : "看空 SHORT"}
                            tone={item.expectDir === "long" ? "good" : "bad"}
                          />
                        </div>
                        {renderPredictionStatus(item)}
                      </div>

                      <ProgressBar value={item.elapsedPct} tone={invBreached ? "red" : "amber"} />
                      <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11 }} className="mono muted-text">
                        <span>起 {formatLocalTime(item.windowStartAt).slice(5, 16)}</span>
                        <span>时间窗进度 {item.elapsedPct}% ({item.windowHours}h)</span>
                        <span>止 {formatLocalTime(item.windowEndAt).slice(5, 16)}</span>
                      </div>

                      <div className="kv-list" style={{ marginTop: 2 }}>
                        <div className="kv-row">
                          <span>① 制度锚点价 / 来源</span>
                          <strong className="mono">
                            {formatPrice(item.anchor)} <small className="muted-text">({item.anchorSrc || "—"})</small>
                          </strong>
                        </div>
                        <div className="kv-row">
                          <span>② 制度性约束规则</span>
                          <strong style={{ fontSize: 12, textAlign: "right" }}>{item.constraintTxt || "—"}</strong>
                        </div>
                        <div className="kv-row">
                          <span>③ 预期目标 / 预期反应</span>
                          <strong className="mono positive">
                            {formatPrice(item.expectPx)}{" "}
                            <small className="muted-text">({item.expectedReaction || "同向 ≥3%"})</small>
                          </strong>
                        </div>
                        <div className="kv-row">
                          <span>④ 失效红线 (Invalidate)</span>
                          <strong className="mono negative">
                            {item.invalidatePx ? formatPrice(item.invalidatePx) : "—"}{" "}
                            {item.invalidateCond ? <small>({item.invalidateCond})</small> : null}
                          </strong>
                        </div>
                        <div className="kv-row">
                          <span>当前实时现价对标</span>
                          <strong className="mono">
                            {item.currentPrice ? formatPrice(item.currentPrice) : "—"}
                            {item.distToAnchorPct !== null ? (
                              <span className="muted-text" style={{ marginLeft: 6, fontSize: 11.5 }}>
                                (距锚点 {formatPct(item.distToAnchorPct)})
                              </span>
                            ) : null}
                          </strong>
                        </div>
                      </div>

                      {invBreached ? (
                        <div className="negative" style={{ fontSize: 12, display: "flex", alignItems: "center", gap: 6 }}>
                          <AlertTriangle size={13} /> 当前现价已越过失效价 {formatPrice(item.invalidatePx!)}（待回看脚本正式归档）
                        </div>
                      ) : null}

                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginTop: "auto", paddingTop: 6, borderTop: "1px solid var(--line)" }}>
                        <span className="muted-text" style={{ fontSize: 11.5 }}>
                          {item.note ? `备注：${item.note}` : "已接入 AI 把关因子池"}
                        </span>
                        <Link
                          className="button"
                          style={{ minHeight: 26, padding: "0 9px", fontSize: 11.5 }}
                          to={`/agent?symbol=${encodeURIComponent(item.coin)}&side=${item.expectDir}`}
                        >
                          带入 AI 把关 →
                        </Link>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </Panel>

          {/* Failure Step Attribution + CLI Quick Copy */}
          <div className="grid-two section-gap">
            <Panel
              kicker="FAILURE ATTRIBUTION · 定位哪一步推理最易出错"
              title="失败环节归因统计（②约束/锚点 · ③持仓者 · ④动机 · ⑤时间窗）"
              edge="info"
            >
              <EChartBox option={failChartOption} height={195} />
              <div className="kv-list" style={{ marginTop: 10, fontSize: 12 }}>
                <div className="kv-row">
                  <span><strong className="negative">② 约束/锚点</strong>（hit = -1）</span>
                  <span className="muted-text">窗口内先击穿失效价 → 约束其实是软的或被新钱吸收</span>
                </div>
                <div className="kv-row">
                  <span><strong className="cool-text">③ 持仓者</strong>（有利 1%~3%）</span>
                  <span className="muted-text">方向对了但幅度不够 → 成本区估算偏差或被锁量级不足</span>
                </div>
                <div className="kv-row">
                  <span><strong className="warning-text">④ 动机</strong>（不利 ≤ -1.5%）</span>
                  <span className="muted-text">方向走反 → 预期卖家/买家未出现或新钱反向扫货</span>
                </div>
                <div className="kv-row">
                  <span><strong>⑤ 时间窗</strong>（波动 &lt; 1%）</span>
                  <span className="muted-text">价格几乎没动 → 逻辑未证伪但时间窗口设短了</span>
                </div>
              </div>
            </Panel>

            <Panel
              kicker="FORECAST CLI & CRON PROTOCOL"
              title="登记命令模板与每日 08:00 自动回看规则"
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                <span className="eyebrow">下单前登记命令（forecast.py add）</span>
                <button
                  type="button"
                  className="button"
                  style={{ minHeight: 26, padding: "0 9px", fontSize: 11 }}
                  onClick={async () => {
                    try {
                      await navigator.clipboard.writeText(CLI_TEMPLATE);
                      setCopiedCli(true);
                      setTimeout(() => setCopiedCli(false), 1400);
                    } catch {
                      setCopiedCli(false);
                    }
                  }}
                >
                  {copiedCli ? <Check size={12} className="positive" /> : <Copy size={12} />}
                  {copiedCli ? "已复制命令" : "复制模板"}
                </button>
              </div>
              <pre
                className="mono"
                style={{
                  margin: 0,
                  padding: "10px 12px",
                  borderRadius: 6,
                  background: "var(--surface-3)",
                  border: "1px solid var(--line)",
                  fontSize: 11.5,
                  lineHeight: 1.55,
                  overflowX: "auto",
                }}
              >
                {CLI_TEMPLATE}
              </pre>
              <div className="kv-list" style={{ marginTop: 12, fontSize: 12 }}>
                <div className="kv-row">
                  <span>定时回看结算</span>
                  <code className="mono">0 8 * * * forecast.py review</code>
                </div>
                <div className="kv-row">
                  <span>导出失败证据链给 V4-Pro</span>
                  <code className="mono">forecast.py fails / Discord「复盘 预测」</code>
                </div>
                <div className="kv-row">
                  <span>数据落库路径</span>
                  <code className="mono">aoying-tracker/predictions.db (只读同步)</code>
                </div>
              </div>
            </Panel>
          </div>

          {/* Historical Settled Audit Table */}
          <Panel
            className="section-gap"
            kicker="SETTLED PREDICTIONS LOG · 历史对答案归档"
            title={`已结算预测明细 (${settledItems.length})`}
            flush
            right={
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {(
                  [
                    ["all", "全部"],
                    ["hit", "命中"],
                    ["miss", "未命中"],
                    ["invalidated", "已失效"],
                  ] as const
                ).map(([k, lbl]) => (
                  <button
                    key={k}
                    type="button"
                    className={`button ${settledFilter === k ? "active" : ""}`}
                    style={{ minHeight: 26, padding: "0 8px", fontSize: 11 }}
                    onClick={() => setSettledFilter(k)}
                  >
                    {lbl}
                  </button>
                ))}
              </div>
            }
          >
            {settledItems.length === 0 ? (
              <div style={{ padding: 22 }} className="muted-text">
                <Clock size={14} style={{ verticalAlign: "middle", marginRight: 6 }} />
                暂无已结算记录——当前种下的 #1（12-10 10:35 到期）与 #2（12-11 10:35 到期）将在到期后每日 08:00 自动出卡并归档至此。
              </div>
            ) : (
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th># / 标的</th>
                      <th>锚点 &amp; 制度约束</th>
                      <th className="right">预期价 / 失效价</th>
                      <th className="right">结算价 / 同向收益</th>
                      <th className="right">有利 MFE / 不利 MAE</th>
                      <th>裁决 &amp; 失败环节归因</th>
                    </tr>
                  </thead>
                  <tbody>
                    {settledItems.map((item) => (
                      <tr key={item.id}>
                        <td>
                          <strong>#{item.id} {item.coin}</strong>
                          <div>
                            <StatusChip
                              text={item.expectDir.toUpperCase()}
                              tone={item.expectDir === "long" ? "good" : "bad"}
                            />
                          </div>
                        </td>
                        <td>
                          <div className="mono">
                            锚点 <strong>{formatPrice(item.anchor)}</strong>{" "}
                            <small className="muted-text">({item.anchorSrc})</small>
                          </div>
                          <div className="muted-text" style={{ fontSize: 11.5 }}>{item.constraintTxt}</div>
                        </td>
                        <td className="right mono">
                          <div className="positive">目标 {formatPrice(item.expectPx)}</div>
                          <small className="negative">
                            失效 {item.invalidatePx ? formatPrice(item.invalidatePx) : "—"}
                          </small>
                        </td>
                        <td className="right mono">
                          <div>{item.outcomePx ? formatPrice(item.outcomePx) : "—"}</div>
                          <small className={(item.realizedPct ?? 0) >= 0 ? "positive" : "negative"}>
                            {item.realizedPct !== null ? formatPct(item.realizedPct) : "—"}
                          </small>
                        </td>
                        <td className="right mono">
                          <span className="positive">{item.mfePct !== null ? `+${item.mfePct}%` : "—"}</span>
                          {" / "}
                          <span className="negative">{item.maePct !== null ? `${item.maePct}%` : "—"}</span>
                        </td>
                        <td>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            {item.status === "hit" ? (
                              <CheckCircle2 size={14} className="positive" />
                            ) : (
                              <XCircle size={14} className="negative" />
                            )}
                            {renderPredictionStatus(item)}
                          </div>
                          {item.failNote ? (
                            <div className="muted-text" style={{ fontSize: 11.5, marginTop: 3 }}>
                              {item.failNote}
                            </div>
                          ) : null}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>
        </>
      ) : null}

      {/* ================= TAB 2: 5-STEP REASONING CHAIN & 12 CONSTRAINTS HANDBOOK ================= */}
      {activeTab === "handbook" ? (
        <>
          <Panel
            kicker="AOYING 5-STEP FORMALIZATION · 制度性约束驱动博弈方法论"
            title="五步推理链：每一步必须带可复算数字，答不上立刻停手"
            description="根治「没有锚点、没有约束、没有失效条件就逆着机构流开仓」。只有同时满足 ①有硬约束、②成本可测、③边际卖家明确，博弈结论才成立。"
            edge="accent"
          >
            <div className="kv-list">
              {FIVE_REASONING_STEPS.map((s) => (
                <div
                  key={s.step}
                  style={{
                    padding: "12px 14px",
                    borderRadius: 6,
                    border: "1px solid var(--line)",
                    background: "var(--surface-2)",
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                    <strong>
                      <span className="mono warning-text" style={{ marginRight: 8 }}>{s.step}</span>
                      {s.title}
                    </strong>
                    <span className="mono muted-text" style={{ fontSize: 11.5 }}>数据源：{s.source}</span>
                  </div>
                  <div style={{ fontSize: 12.5, marginTop: 6 }}>
                    <strong>必答：</strong>{s.question}
                  </div>
                  <div className="negative" style={{ fontSize: 12, marginTop: 4 }}>
                    <strong>熔断准则：</strong>{s.abortRule}
                  </div>
                  <div className="muted-text" style={{ fontSize: 12, marginTop: 3 }}>
                    {s.example}
                  </div>
                </div>
              ))}
            </div>

            <div className="grid-equal" style={{ marginTop: 14 }}>
              {FOUR_INVALIDATION_RULES.map((r) => (
                <div
                  key={r.code}
                  style={{
                    padding: "10px 12px",
                    borderRadius: 6,
                    border: "1px solid var(--line)",
                    background: "var(--surface-3)",
                    fontSize: 12,
                  }}
                >
                  <strong className="negative">{r.code}</strong>
                  <div className="muted-text" style={{ marginTop: 4 }}>{r.detail}</div>
                </div>
              ))}
            </div>
          </Panel>

          {/* 12 Institutional Constraints Dictionary */}
          <Panel
            className="section-gap"
            kicker="12 INSTITUTIONAL CONSTRAINTS CATALOG"
            title="12 项制度性约束速查字典（锚点怎么算 / 谁被锁住 / 验证数据源）"
            flush
            right={
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {(
                  [
                    ["all", "全部 (12)"],
                    ["tradfi", "ETF / CME / 时区"],
                    ["derivatives", "期权 / 资金费率"],
                    ["tokenomics", "解锁 / 上下架"],
                    ["onchain", "稳定币 / 矿工 / 充提"],
                  ] as const
                ).map(([k, lbl]) => (
                  <button
                    key={k}
                    type="button"
                    className={`button ${constraintCat === k ? "active" : ""}`}
                    style={{ minHeight: 26, padding: "0 8px", fontSize: 11 }}
                    onClick={() => setConstraintCat(k)}
                  >
                    {lbl}
                  </button>
                ))}
              </div>
            }
          >
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>编号 / 制度约束</th>
                    <th>锚点复算方法</th>
                    <th>谁被锁住 &amp; 最强动机</th>
                    <th>预期价格反应</th>
                    <th>验证数据源</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredConstraints.map((c) => (
                    <tr key={c.id}>
                      <td>
                        <span className="mono muted-text">{c.id}</span>{" "}
                        <strong>{c.name}</strong>
                      </td>
                      <td style={{ fontSize: 12 }}>{c.anchorCalc}</td>
                      <td style={{ fontSize: 12 }}>
                        <div><strong>被锁：</strong>{c.whoLocked}</div>
                        <div className="muted-text"><strong>动机：</strong>{c.strongestMotive}</div>
                      </td>
                      <td style={{ fontSize: 12 }}>{c.expectedReaction}</td>
                      <td className="mono muted-text" style={{ fontSize: 11.5 }}>{c.verifySource}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>

          {/* Live Synced Raw Markdown from references/reasoning-chain.md */}
          <Panel
            className="section-gap"
            kicker="LIVE SYNCED SOURCE DOCUMENT"
            title="宿主机 reasoning-chain.md 原文全文（每 60 秒自动只读同步）"
            right={
              <button
                type="button"
                className="button"
                onClick={() => setShowRawMd((v) => !v)}
              >
                {showRawMd ? "收起原文" : "展开完整 Markdown 原文"}
              </button>
            }
          >
            <div className="muted-text" style={{ fontSize: 12 }}>
              文件路径：<code className="mono">/home/sammier/hermes-work/aoying-tracker/references/reasoning-chain.md</code>
              {predData?.methodologyUpdatedAt ? ` · 最近修改 ${formatLocalTime(predData.methodologyUpdatedAt)}` : ""}
            </div>
            {showRawMd && predData?.methodologyMarkdown ? (
              <pre
                className="mono"
                style={{
                  marginTop: 12,
                  padding: 14,
                  maxHeight: 540,
                  overflowY: "auto",
                  whiteSpace: "pre-wrap",
                  borderRadius: 6,
                  border: "1px solid var(--line)",
                  background: "var(--surface-2)",
                  fontSize: 12,
                  lineHeight: 1.6,
                }}
              >
                {predData.methodologyMarkdown}
              </pre>
            ) : null}
          </Panel>
        </>
      ) : null}

      {/* ================= TAB 3: SIX-DIMENSION SCORING CALIBRATION (CALIB.DB) ================= */}
      {activeTab === "scoring" ? (
        <>
          {/* Empirical V1 Score Inversion Alert Banner */}
          {calib?.inversionAlert?.active ? (
            <div
              className="section-gap"
              style={{
                padding: "14px 16px",
                borderRadius: 8,
                border: "1px solid color-mix(in srgb, var(--red) 52%, var(--line))",
                background: "color-mix(in srgb, var(--red) 9%, var(--surface-2))",
                display: "flex",
                flexDirection: "column",
                gap: 10,
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <AlertTriangle size={16} className="negative" />
                  <strong className="negative" style={{ fontSize: 13.5 }}>
                    实证高分倒挂警报 · V1 ≥70 高分档显著跑输 &lt;60 低分档
                  </strong>
                  <StatusChip
                    text={`SEVERITY: ${(calib.inversionAlert.severity || "high").toUpperCase()}`}
                    tone="bad"
                  />
                  {calib.inversionAlert.v2InversionResolved ? (
                    <StatusChip
                      text={`V2 影子重算已消除倒挂 · OOS 价差 ${formatPct(calib.inversionAlert.oosV2SpreadPct, 3)}`}
                      tone="good"
                    />
                  ) : null}
                </div>
                <span className="mono muted-text" style={{ fontSize: 11.5 }}>
                  V1 价差 (≥70 vs &lt;60):{" "}
                  <strong className="negative">{formatPct(calib.inversionAlert.v1SpreadPct, 3)}</strong>
                </span>
              </div>

              <div style={{ fontSize: 12.5, lineHeight: 1.6, color: "var(--text-soft)" }}>
                {calib.inversionAlert.message}
              </div>

              <div className="grid-equal" style={{ gap: 10 }}>
                <div
                  style={{
                    padding: "8px 12px",
                    borderRadius: 6,
                    border: "1px solid var(--line)",
                    background: "var(--surface)",
                    fontSize: 12,
                  }}
                >
                  <span className="eyebrow">V1 线上高分 vs 低分实测（倒挂原因）</span>
                  <div className="mono" style={{ marginTop: 4 }}>
                    <span className="negative">
                      V1 ≥70 (n={calib.inversionAlert.v1Gte70Count}): WR{" "}
                      {calib.inversionAlert.v1Gte70WinRatePct !== null
                        ? `${calib.inversionAlert.v1Gte70WinRatePct.toFixed(1)}%`
                        : "—"}{" "}
                      · Net EV {formatPct(calib.inversionAlert.v1Gte70NetEvPct, 3)}
                    </span>
                    <span className="muted-text"> vs </span>
                    <span>
                      &lt;60 (n={calib.inversionAlert.v1Lt60Count}): WR{" "}
                      {calib.inversionAlert.v1Lt60WinRatePct !== null
                        ? `${calib.inversionAlert.v1Lt60WinRatePct.toFixed(1)}%`
                        : "—"}{" "}
                      · Net EV {formatPct(calib.inversionAlert.v1Lt60NetEvPct, 3)}
                    </span>
                  </div>
                </div>

                <div
                  style={{
                    padding: "8px 12px",
                    borderRadius: 6,
                    border: "1px solid var(--line)",
                    background: "var(--surface)",
                    fontSize: 12,
                  }}
                >
                  <span className="eyebrow">V2 影子校准修复效果（严格仅影子模拟）</span>
                  <div className="mono" style={{ marginTop: 4 }}>
                    <span className="positive">
                      V2 ≥70 (n={calib.inversionAlert.v2Gte70Count}): WR{" "}
                      {calib.inversionAlert.v2Gte70WinRatePct !== null
                        ? `${calib.inversionAlert.v2Gte70WinRatePct.toFixed(1)}%`
                        : "—"}{" "}
                      · Net EV {formatPct(calib.inversionAlert.v2Gte70NetEvPct, 3)}
                    </span>
                    <span className="muted-text">
                      {" "}
                      · 全样本价差{" "}
                      <strong className="positive">{formatPct(calib.inversionAlert.v2SpreadPct, 3)}</strong>
                      {" "}
                      / OOS 价差{" "}
                      <strong className="positive">{formatPct(calib.inversionAlert.oosV2SpreadPct, 3)}</strong>
                    </span>
                  </div>
                </div>
              </div>

              {(calib.inversionAlert.negativeIcDimensions || []).length > 0 ? (
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                  <span className="eyebrow" style={{ marginRight: 4 }}>负 IC 拖累维度（V2 已降权/清零）：</span>
                  {calib.inversionAlert.negativeIcDimensions.map((d) => (
                    <span key={d.dimension} className="tag bad mono">
                      {d.dimension} · Train {d.trainIc !== null ? d.trainIc.toFixed(4) : "—"} / OOS{" "}
                      {d.oosIc !== null ? d.oosIc.toFixed(4) : "—"} (权重 {d.v1Weight}→{d.v2Weight})
                    </span>
                  ))}
                </div>
              ) : null}
            </div>
          ) : null}

          <section className="metrics-strip">
            <MetricItem
              label="ONLINE SCORE EVAL / LOG"
              value={calib ? `${calib.scoreEvalCount} / ${calib.scoreLogCount}` : "—"}
              note={
                calib
                  ? `已成熟待回看 ${calib.maturedPendingCount ?? 0} 条 · 24h 三屏障 (TP 2.4% / SL 1.2%)`
                  : "读取中…"
              }
              tone={calib && calib.scoreEvalCount > 0 ? "positive" : "warning-text"}
            />
            <MetricItem
              label="ONLINE OVERALL WIN RATE / NET EV"
              value={
                calib?.onlineSummary && calib.onlineSummary.winRatePct !== null
                  ? `${calib.onlineSummary.winRatePct.toFixed(1)}% · ${formatPct(calib.onlineSummary.netEvPct ?? 0, 3)}`
                  : "—"
              }
              note={
                calib?.onlineSummary
                  ? `毛期望 ${formatPct(calib.onlineSummary.avgRetPct ?? 0, 3)}（扣往返费 ${calib.baseline.roundTripFeePct}%）· ${calib.onlineSummary.winCount}W/${calib.onlineSummary.lossCount}L`
                  : "等待线上回看样本"
              }
              tone={calib?.onlineSummary && (calib.onlineSummary.netEvPct ?? 0) >= 0 ? "positive" : "warning-text"}
            />
            <MetricItem
              label="聪明钱共识 线上 IC（首次校准）"
              value={(() => {
                const smDim = calib?.dimensionOnlineIc?.find((d) => d.dimension === "聪明钱共识");
                if (!smDim || smDim.onlineIc === null) return "—";
                return `${smDim.onlineIc > 0 ? "+" : ""}${smDim.onlineIc.toFixed(4)}`;
              })()}
              note={(() => {
                const smDim = calib?.dimensionOnlineIc?.find((d) => d.dimension === "聪明钱共识");
                if (!smDim) return "读取中…";
                return `非零样本 ${smDim.nonZeroCount} · 触发均值 ${smDim.avgRetWhenActivePct !== null ? formatPct(smDim.avgRetWhenActivePct, 3) : "—"}`;
              })()}
              tone={(() => {
                const smDim = calib?.dimensionOnlineIc?.find((d) => d.dimension === "聪明钱共识");
                return smDim && (smDim.onlineIc ?? 0) > 0 ? "positive" : "warning-text";
              })()}
            />
            <MetricItem
              label="BACKTEST TOP 20% / BOTTOM 20%"
              value={
                calib
                  ? `${formatPct(calib.baseline.topQuintileNetEvPct, 3)} / ${formatPct(calib.baseline.bottomQuintileNetEvPct, 3)}`
                  : "—"
              }
              note="180天样本外基线对比（BTC/ETH/SOL）"
            />
          </section>

          {/* Phase 5A: V1 vs V2 Walk-Forward Calibration Lab (Shadow-Only) */}
          {calib?.v2Calibration?.available &&
          calib.v2Calibration.metrics &&
          calib.v2Calibration.split &&
          calib.v2Calibration.weightFitting
            ? (() => {
                const v2 = calib.v2Calibration;
                const split = v2.split!;
                const wf = v2.weightFitting!;
                const metrics = v2.metrics!;
                const mV1 = metrics.v1;
                const mV2 = metrics.v2;
                const deltas = metrics.deltas;
                const v1Buckets =
                  v2BucketSplit === "oos"
                    ? mV1.oosBuckets
                    : v2BucketSplit === "purgedOos"
                    ? mV1.purgedOosBuckets
                    : mV1.fullBuckets;
                const v2Buckets =
                  v2BucketSplit === "oos"
                    ? mV2.oosBuckets
                    : v2BucketSplit === "purgedOos"
                    ? mV2.purgedOosBuckets
                    : mV2.fullBuckets;
                const fmtIc = (val: number | null | undefined) =>
                  val === null || val === undefined ? "—" : `${val > 0 ? "+" : ""}${val.toFixed(4)}`;

                return (
                  <Panel
                    className="section-gap"
                    kicker={`PHASE 5A · V1 vs V2 WALK-FORWARD CALIBRATION (${v2.version})`}
                    title="V1 vs V2 严格前推样本外校准实验室（仅影子模拟 · 不改实盘推送）"
                    description={
                      v2.methodologyNote ||
                      "按时间严格 70/30 切分训练集与样本外集（零未来信息泄漏），仅使用训练集正 Spearman IC 拟合 V2 影子权重并在 30% OOS 与 +24h Embargo Purged OOS 上检验单调性。"
                    }
                    edge="accent"
                    right={
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        <StatusChip
                          text="SHADOW ONLY · score.py / Discord 推送未动"
                          tone="info"
                        />
                        <StatusChip
                          text={
                            split.zeroLookahead
                              ? `ZERO LOOKAHEAD · 70/30 (+${split.embargoHours}h Embargo)`
                              : "WALK-FORWARD"
                          }
                          tone="good"
                        />
                      </div>
                    }
                  >
                    {/* Split summary bar */}
                    <div
                      className="mono"
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        flexWrap: "wrap",
                        gap: 10,
                        padding: "8px 12px",
                        marginBottom: 14,
                        borderRadius: 6,
                        border: "1px solid var(--line)",
                        background: "var(--surface-2)",
                        fontSize: 11.5,
                      }}
                    >
                      <span>
                        总样本 <strong>{split.totalEvaluated}</strong> = Train (70%){" "}
                        <strong>{split.trainCount}</strong> + OOS (30%){" "}
                        <strong>{split.oosCount}</strong> · Purged OOS (+{split.embargoHours}h){" "}
                        <strong>{split.purgedOosCount}</strong>
                      </span>
                      <span className="muted-text">
                        分界时刻 Cutoff: {split.cutoffAt ? formatLocalTime(split.cutoffAt) : "—"} · 扣往返费{" "}
                        {v2.roundTripFeePct}%
                      </span>
                    </div>

                    {/* 1. Train / OOS / Purged OOS Spearman IC Comparison */}
                    <div className="grid-equal" style={{ gap: 10, marginBottom: 16 }}>
                      {[
                        {
                          label: `Train 70% IC (n=${split.trainCount})`,
                          v1Val: mV1.trainIc,
                          v2Val: mV2.trainIc,
                          delta: deltas.trainIcDelta,
                        },
                        {
                          label: `OOS 30% IC (n=${split.oosCount})`,
                          v1Val: mV1.oosIc,
                          v2Val: mV2.oosIc,
                          delta: deltas.oosIcDelta,
                        },
                        {
                          label: `Purged OOS +${split.embargoHours}h IC (n=${split.purgedOosCount})`,
                          v1Val: mV1.purgedOosIc,
                          v2Val: mV2.purgedOosIc,
                          delta: deltas.purgedOosIcDelta,
                        },
                        {
                          label: `Full 全样本 IC (n=${split.totalEvaluated})`,
                          v1Val: mV1.fullIc,
                          v2Val: mV2.fullIc,
                          delta: deltas.fullIcDelta,
                        },
                      ].map((card) => (
                        <div
                          key={card.label}
                          style={{
                            padding: "10px 12px",
                            borderRadius: 6,
                            border: "1px solid var(--line)",
                            background: "var(--surface-2)",
                          }}
                        >
                          <span className="eyebrow">{card.label}</span>
                          <div
                            className="mono"
                            style={{
                              display: "flex",
                              alignItems: "baseline",
                              justifyContent: "space-between",
                              gap: 8,
                              marginTop: 6,
                            }}
                          >
                            <span className="muted-text" style={{ fontSize: 12 }}>
                              V1 {fmtIc(card.v1Val)}
                            </span>
                            <strong
                              className={(card.v2Val ?? 0) >= 0 ? "positive" : "negative"}
                              style={{ fontSize: 16 }}
                            >
                              V2 {fmtIc(card.v2Val)}
                            </strong>
                          </div>
                          <div
                            className={`mono ${(card.delta ?? 0) >= 0 ? "positive" : "negative"}`}
                            style={{ fontSize: 11, marginTop: 3 }}
                          >
                            Δ {fmtIc(card.delta)}
                          </div>
                        </div>
                      ))}
                    </div>

                    {/* 2. V1 vs V2 Dimension Weights & Action/Reason Table */}
                    <div style={{ marginBottom: 16 }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8, flexWrap: "wrap", gap: 8 }}>
                        <span className="eyebrow">
                          V1 vs V2 六维权重对照（仅用 Train IC ≥ {wf.minIcThreshold} 拟合 · 单维上限{" "}
                          {wf.maxDimensionWeight} · 总和 {wf.sumWeights}）
                        </span>
                        {wf.fallbackToV1 ? (
                          <StatusChip text="已回退 V1 权重" tone="warn" />
                        ) : null}
                      </div>
                      <div className="table-scroll" style={{ border: "1px solid var(--line)", borderRadius: 6 }}>
                        <table className="data-table">
                          <thead>
                            <tr>
                              <th>维度</th>
                              <th className="right">V1 权重</th>
                              <th className="right">V2 影子权重</th>
                              <th className="right">权重变化 (Δ)</th>
                              <th className="right">Train IC</th>
                              <th className="right">OOS IC</th>
                              <th className="right">Purged OOS IC</th>
                              <th>校准动作与理由</th>
                            </tr>
                          </thead>
                          <tbody>
                            {wf.dimensions.map((d) => (
                              <tr key={d.dimension}>
                                <td><strong>{d.dimension}</strong></td>
                                <td className="right mono">{d.v1Weight}</td>
                                <td className="right mono">
                                  <strong className={d.v2Weight > 0 ? "positive" : "muted-text"}>{d.v2Weight}</strong>
                                </td>
                                <td
                                  className={`right mono ${
                                    d.weightDelta > 0 ? "positive" : d.weightDelta < 0 ? "negative" : "muted-text"
                                  }`}
                                >
                                  {d.weightDelta > 0 ? `+${d.weightDelta}` : d.weightDelta}
                                </td>
                                <td className={`right mono ${(d.trainIc ?? 0) >= 0 ? "positive" : "negative"}`}>
                                  {fmtIc(d.trainIc)}
                                </td>
                                <td className={`right mono ${(d.oosIc ?? 0) >= 0 ? "positive" : "negative"}`}>
                                  {fmtIc(d.oosIc)}
                                </td>
                                <td className={`right mono ${(d.purgedOosIc ?? 0) >= 0 ? "positive" : "negative"}`}>
                                  {fmtIc(d.purgedOosIc)}
                                </td>
                                <td style={{ fontSize: 11.5 }}>
                                  <StatusChip
                                    text={
                                      d.action === "upweight"
                                        ? "加权 UPWEIGHT"
                                        : d.action === "zero_out" || d.v2Weight === 0
                                        ? "清零 ZERO-OUT"
                                        : d.action.toUpperCase()
                                    }
                                    tone={d.v2Weight > d.v1Weight ? "good" : d.v2Weight === 0 ? "bad" : "info"}
                                  />{" "}
                                  <span className="muted-text">{d.reason}</span>
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>

                    {/* 3. OOS Bucket Win-Rate & Net EV Comparison (V1 vs V2) */}
                    <div style={{ marginBottom: 14 }}>
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          marginBottom: 8,
                          flexWrap: "wrap",
                          gap: 8,
                        }}
                      >
                        <span className="eyebrow">
                          分档胜率与扣费净 EV 对照（检验 V2 是否消除高分倒挂）
                        </span>
                        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                          {(
                            [
                              ["oos", `严格 OOS 30% (${split.oosCount})`],
                              ["purgedOos", `Purged OOS +${split.embargoHours}h (${split.purgedOosCount})`],
                              ["full", `全样本 (${split.totalEvaluated})`],
                            ] as const
                          ).map(([k, lbl]) => (
                            <button
                              key={k}
                              type="button"
                              className={`button ${v2BucketSplit === k ? "amber-active" : ""}`}
                              style={{ minHeight: 24, padding: "0 8px", fontSize: 11 }}
                              onClick={() => setV2BucketSplit(k)}
                            >
                              {lbl}
                            </button>
                          ))}
                        </div>
                      </div>
                      <div className="table-scroll" style={{ border: "1px solid var(--line)", borderRadius: 6 }}>
                        <table className="data-table">
                          <thead>
                            <tr>
                              <th>评分分档</th>
                              <th className="right">V1 样本 n</th>
                              <th className="right">V1 胜率</th>
                              <th className="right">V1 净 EV</th>
                              <th className="right">V2 样本 n</th>
                              <th className="right">V2 胜率</th>
                              <th className="right">V2 净 EV</th>
                              <th className="right">净 EV 提升 (V2−V1)</th>
                            </tr>
                          </thead>
                          <tbody>
                            {v2Buckets.map((b2) => {
                              const b1 = v1Buckets.find((x) => x.key === b2.key);
                              const evDiff =
                                b2.netEvPct !== null && b1 && b1.netEvPct !== null
                                  ? b2.netEvPct - b1.netEvPct
                                  : null;
                              return (
                                <tr key={b2.key}>
                                  <td><strong>{b2.label}</strong></td>
                                  <td className="right mono">{b1?.count ?? 0}</td>
                                  <td className="right mono">
                                    {b1?.winRatePct !== null && b1?.winRatePct !== undefined
                                      ? `${b1.winRatePct.toFixed(1)}%`
                                      : "—"}
                                  </td>
                                  <td className={`right mono ${(b1?.netEvPct ?? 0) >= 0 ? "positive" : "negative"}`}>
                                    {b1?.netEvPct !== null && b1?.netEvPct !== undefined
                                      ? formatPct(b1.netEvPct, 3)
                                      : "—"}
                                  </td>
                                  <td className="right mono"><strong>{b2.count}</strong></td>
                                  <td className="right mono">
                                    <strong>{b2.winRatePct !== null ? `${b2.winRatePct.toFixed(1)}%` : "—"}</strong>
                                  </td>
                                  <td className={`right mono ${(b2.netEvPct ?? 0) >= 0 ? "positive" : "negative"}`}>
                                    <strong>{b2.netEvPct !== null ? formatPct(b2.netEvPct, 3) : "—"}</strong>
                                  </td>
                                  <td
                                    className={`right mono ${
                                      evDiff === null ? "muted-text" : evDiff >= 0 ? "positive" : "negative"
                                    }`}
                                  >
                                    {evDiff !== null ? formatPct(evDiff, 3) : "—"}
                                  </td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    </div>

                    {/* 4. RR Gate Diagnostic Note */}
                    {v2.rrGateDiagnostic ? (
                      <div
                        style={{
                          padding: "10px 12px",
                          borderRadius: 6,
                          border: "1px solid color-mix(in srgb, var(--amber) 40%, var(--line))",
                          background: "color-mix(in srgb, var(--amber) 8%, var(--surface-2))",
                          fontSize: 12,
                          lineHeight: 1.55,
                        }}
                      >
                        <div style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 8, marginBottom: 4 }}>
                          <strong className="warning-text">V1 R:R 闸门扭曲诊断 (rrGateDiagnostic)</strong>
                          <span className="mono" style={{ fontSize: 11.5 }}>
                            被压分样本 (n={v2.rrGateDiagnostic.cappedCount}):{" "}
                            <strong className="positive">
                              WR {v2.rrGateDiagnostic.cappedWinRatePct?.toFixed(1) ?? "—"}% · Net EV{" "}
                              {formatPct(v2.rrGateDiagnostic.cappedNetEvPct, 3)}
                            </strong>
                            {" vs "}
                            未压分 (n={v2.rrGateDiagnostic.uncappedCount}):{" "}
                            <span className="negative">
                              WR {v2.rrGateDiagnostic.uncappedWinRatePct?.toFixed(1) ?? "—"}% · Net EV{" "}
                              {formatPct(v2.rrGateDiagnostic.uncappedNetEvPct, 3)}
                            </span>
                          </span>
                        </div>
                        <div style={{ color: "var(--text-soft)" }}>{v2.rrGateDiagnostic.note}</div>
                      </div>
                    ) : null}
                  </Panel>
                );
              })()
            : null}

          {/* 6-Dimension Online vs Backtest Spearman IC */}
          <Panel
            className="section-gap"
            kicker="SIX-DIMENSION ONLINE SPEARMAN IC · 全六维（含聪明钱共识 & 消息面）实时校准"
            title="六维评分权重与线上实测 Spearman IC 对比（总分 100）"
            description="结合 score_log.parts 与 score_eval.ret 实时计算各维度秩相关性；首次覆盖历史无法回测的「聪明钱共识」与「消息面」。"
            edge="accent"
            flush
          >
            <div className="table-scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>维度</th>
                    <th className="right">权重</th>
                    <th style={{ width: 100 }}>占比</th>
                    <th className="right">历史回测 IC</th>
                    <th className="right">线上实测 IC</th>
                    <th className="right">非零样本 / 均分</th>
                    <th className="right">触发收益 / 零分收益</th>
                    <th>线上诊断结论</th>
                  </tr>
                </thead>
                <tbody>
                  {(calib?.dimensionOnlineIc || []).map((d) => (
                    <tr key={d.dimension}>
                      <td><strong>{d.dimension}</strong></td>
                      <td className="right mono"><strong>{d.weight}</strong></td>
                      <td>
                        <ProgressBar
                          value={d.weight * 3}
                          tone={d.onlineIc === null ? "amber" : d.onlineIc < -0.02 ? "red" : ""}
                        />
                      </td>
                      <td className={`right mono ${d.backtestIc === null ? "muted-text" : d.backtestIc >= 0 ? "positive" : "negative"}`}>
                        {d.backtestIc === null ? "历史不可测" : `${d.backtestIc > 0 ? "+" : ""}${d.backtestIc.toFixed(3)}`}
                      </td>
                      <td className={`right mono ${d.onlineIc === null ? "muted-text" : d.onlineIc >= 0 ? "positive" : "negative"}`}>
                        <strong>{d.onlineIc === null ? "—": `${d.onlineIc > 0 ? "+" : ""}${d.onlineIc.toFixed(4)}`}</strong>
                      </td>
                      <td className="right mono">
                        {d.nonZeroCount} / {d.meanScore.toFixed(1)}
                      </td>
                      <td className="right mono">
                        <span>{d.avgRetWhenActivePct !== null ? formatPct(d.avgRetWhenActivePct, 3) : "—"}</span>
                        {" / "}
                        <span className="muted-text">{d.avgRetWhenZeroPct !== null ? formatPct(d.avgRetWhenZeroPct, 3) : "—"}</span>
                      </td>
                      <td style={{ fontSize: 11.5, color: "var(--text-soft)" }}>{d.statusNote}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>

          {/* Online Buckets + Cumulative Curve */}
          <div className="grid-two section-gap">
            <Panel
              kicker="ONLINE SCORE BUCKETS · score_eval 分档实证"
              title="线上分档胜率与期望收益（扣 0.09% 往返费）"
              edge="info"
              flush
            >
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>分数分档</th>
                      <th className="right">样本 n</th>
                      <th className="right">胜 / 负 / 期满</th>
                      <th className="right">胜率</th>
                      <th className="right">毛期望</th>
                      <th className="right">扣费净 EV</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(calib?.onlineBuckets || []).map((b) => (
                      <tr key={b.key}>
                        <td><strong>{b.label}</strong></td>
                        <td className="right mono"><strong>{b.count}</strong></td>
                        <td className="right mono">{b.winCount} / {b.lossCount} / {b.openCount}</td>
                        <td className="right mono">{b.winRatePct !== null ? `${b.winRatePct.toFixed(1)}%` : "—"}</td>
                        <td className={`right mono ${(b.avgRetPct ?? 0) >= 0 ? "positive" : "negative"}`}>
                          {b.avgRetPct !== null ? formatPct(b.avgRetPct, 3) : "—"}
                        </td>
                        <td className={`right mono ${(b.netEvPct ?? 0) >= 0 ? "positive" : "negative"}`}>
                          <strong>{b.netEvPct !== null ? formatPct(b.netEvPct, 3) : "—"}</strong>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div style={{ padding: "12px 14px", borderTop: "1px solid var(--line)" }}>
                <div className="kv-row">
                  <span>强制闸门规则</span>
                  <strong className="mono">R:R &lt; {calib?.baseline.rrGateMin ?? 1.2} → 压至 ≤{calib?.baseline.rrGateCapScore ?? 55} 分</strong>
                </div>
                {(calib?.byDirection || []).length > 0 ? (
                  <div className="kv-row" style={{ marginTop: 6 }}>
                    <span>多空分拆（线上实测）</span>
                    <strong className="mono">
                      {(calib?.byDirection || [])
                        .map((d) => `${d.direction.toUpperCase()} n=${d.count} (${d.winRatePct?.toFixed(1)}% · ${formatPct(d.netEvPct ?? 0, 3)})`)
                        .join(" ｜ ")}
                    </strong>
                  </div>
                ) : null}
              </div>
            </Panel>

            <Panel
              kicker="CUMULATIVE ONLINE EV CURVE"
              title="线上累计净 EV 走势（全样本 vs ≥70分高分信号）"
              description="按 6H 滚动汇总，观察样本积累后高分分档是否跑赢全样本基线。"
              edge="accent"
            >
              <EChartBox option={cumCurveOption} height={270} />
            </Panel>
          </div>

          {/* Per-Coin Unlocked Breakdown + Score Log Histogram */}
          <div className="grid-two section-gap">
            <Panel
              kicker="BY-COIN ONLINE BREAKDOWN · BTC / ETH / SOL 全解锁"
              title="分币种线上回看表现（score_eval）"
              flush
            >
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>币种</th>
                      <th className="right">回看样本</th>
                      <th className="right">胜 / 负</th>
                      <th className="right">胜率</th>
                      <th className="right">毛期望</th>
                      <th className="right">扣费净 EV</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(calib?.byCoin || []).map((c) => (
                      <tr key={c.coin}>
                        <td><strong>{c.coin}</strong></td>
                        <td className="right mono"><strong>{c.count}</strong></td>
                        <td className="right mono">{c.winCount} / {c.lossCount}</td>
                        <td className="right mono">{c.winRatePct !== null ? `${c.winRatePct.toFixed(1)}%` : "—"}</td>
                        <td className={`right mono ${(c.avgRetPct ?? 0) >= 0 ? "positive" : "negative"}`}>
                          {c.avgRetPct !== null ? formatPct(c.avgRetPct, 3) : "—"}
                        </td>
                        <td className={`right mono ${(c.netEvPct ?? 0) >= 0 ? "positive" : "negative"}`}>
                          <strong>{c.netEvPct !== null ? formatPct(c.netEvPct, 3) : "—"}</strong>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Panel>

            <Panel kicker="SCORE DISTRIBUTION" title="线上评分样本分布（calib.db.score_log）" edge="info">
              <EChartBox option={histOption} height={240} />
            </Panel>
          </div>
        </>
      ) : null}
    </div>
  );
}
