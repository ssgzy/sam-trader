# Sam Trader × Hermes 架构变更流水 (CHANGELOG.md)

> 规范：凡新增/修改容器、端口、定时器、SQLite 表结构或跨端接口，完成后在顶部追加 2~4 行记录，并在 Antigravity 侧调用 `hermes-bridge` MCP 的 `honcho_sync_fact` 同步摘要给 Hermes。

---

### 2026-12-10 — V2 Phase 4 全面上线（三轨模拟盘、个人虚拟复盘账本与 Timetable 本地事件覆盖）
- **零新增常驻容器**：在现有 `sam-agent-api (:8005)` 中扩展模块化路由 `agent-api/app/journal.py`（持久化至 `/data/journal.db` SQLite WAL），在 `dashboard/nginx.conf` 新增托管路由 `/api/journal/*`（仅 `GET/POST/PATCH/DELETE` + Tailscale Origin 白名单校验，物理隔离实盘下单 `orderEndpointsExposed: false`）。
- **Track 2 Smart Money `≥70` 影子组合**：在 `export_snapshots.py` 新增 `export_shadow_portfolio` 只读投影 `calib.db` 至 `/run/user/1000/sam-smartmoney/shadow_portfolio.json`，严格按 `12h` 同向冷却 + 单币并发上限去重（134 原始信号 → 17 笔独立影子交易），对未满 24h 持仓按三屏障 `[+2.4% / -1.2%]` 限幅盯市并保留现货偏离提示；同时暴露 `GET /api/journal/shadow-portfolio` 与 `GET /api/smart-money/shadow-portfolio`。
- **Track 3 个人虚拟复盘账本与 Timetable 事件覆盖**：支持美股 + 加密虚拟单完整 CRUD（强制填写硬止损价与入场逻辑、方向性 SL/TP 校验、自动计算 `1R` 最大风险与 `R:R` 并对 `<1.2` 明确告警、实时市价盯市、平仓复盘计算实现 `R` 倍数与累计曲线）；`TimetablePage` 接入 `/api/journal/event-overrides` 支持自定义影响窗时长/级别与个人备注；`TradeAgentPage` 新增一键「记入虚拟复盘账本」预填入口；移除全站最后一块 `PlannedBanner`（`PaperPortfolioPage`）。

### 2026-12-09 — Phase 3 全面上线（可插拔新闻采集 + Event Study 热冷双层引擎 + 线上评分校准解锁 + Quick-Win 修复）
- **Quick-Win 修复**：修正 `dashboard-api` `EXPECTED_CONTAINERS` 覆盖全部 7 个 `sam-*` 容器；修复 `SystemOpsPage.tsx` 硬编码 `"0 错误"` 与 `10 项`/`6 容器` 文案；修正 `research-ops/tests/test_bundle.py` 路径使 5/5 测试通过；修复 `collect_equities.py` 使用 `America/New_York` 精确收盘时间与真实 `freshness_seconds`；将 `sam-equities-daily.timer` / `sam-research-refresh.timer` 调整至美股收盘后 `08:15` / `08:30` CST 并在 `research-api` 增加美股周末感知鲜度闸门，消除 STALE 误报。
- **线上评分校准解锁（用户 A2 授权跨区修复 `~/hermes-work/aoying-tracker`）**：修复 `backtest.py:hl_candles` 永久缓存无 TTL 漏洞及 `calibrate.py:live_eval` 鲜度校验，一次性回补 2,085 条滞留样本（`score_eval` 累计 2,576 条，全面解锁 `BTC`/`ETH`/`SOL` 及全 6 维线上 Spearman IC），新增 `GET /api/smart-money/calibration` 并在 `CalibrationPage` 展示线上分档 EV、全六维 IC（含首次实测的「聪明钱共识」与「消息面」）及累计曲线。
- **Phase 3A 可插拔新闻采集（零新增容器）**：新增宿主机采集器 `market-intel/intel_ingestor.py` + `sam-intel-ingestor.timer` (15m) 写入 `intel_hot.sqlite`；立刻激活零密钥公共源（Yahoo 标的快讯 + Fed/SEC/Crypto 官方 RSS），并预留 `Benzinga` / `Polygon` / `NewsAPI` 热插拔接口（宿主机独占 `secrets/news-provider.env`，`0600`）；点亮 `IntelPage` 并移除 `PlannedBanner`。
- **Phase 3B 量化 Event Study 热冷双层引擎（零新增容器）**：扩展 `equities.db` 覆盖全部 8 个核心加密币种 1H/1D K 线；新增 `market-intel/event_study.py` + `sam-event-study.timer` (30m) 严格按 `available_at <= as_of` 回算多窗口收益、MFE/MAE、波动放大倍数与峰值时刻，暴露 `GET /api/smart-money/event-study` 并实证校准 `Timetable` 影响窗；扩展 `research-core` 与 `research-api` 接通 `sam_event_study_local` 冷归档（满足全部 4 项 DuckDB 质量闸门与 `historical_cases` 修订去重）并在 `ResearchPage` 点亮完整研究矩阵。

### 2026-12-08 — Hermes 网页中枢、粒子光纤工作线大屏 & 双 Agent 双向互通上线
- 启用 `hermes-gateway.service` 进程内 `APIServerAdapter (127.0.0.1:8642)` 与用户级 UDS 代理 `sam-hermes-proxy.socket` (`/run/user/1000/sam-hermes/api.sock`)；收紧 `~/.hermes/config.yaml` 中 5 项高危免审批白名单。
- 扩展 `sam-agent-api` 新增 `/api/hermes/*` 反向代理与 Tailscale Origin 白名单（`sam-pi.tail6000d9.ts.net`），**服务端硬拦截所有 `source == "telegram"` 请求（403）**；Discord/Cron 支持只读查看与安全 `/continue-in-web` 独立续聊（绝不调用破坏原频道的 `/fork`）。
- 新增 `export_hermes_workstreams.py` + 30s `sam-hermes-workstreams.timer`，零写卡聚合 4 层 36+ 任务至 `/run/user/1000/sam-smartmoney/hermes_workstreams.json`；前端新增 `/hermes` 页面（`HermesFlowCanvas.tsx` 6 条粒子光纤大屏 + 24h 汇报时刻表 + Web 异步 `/v1/runs` Steer 对话与审批卡）。
- 建立 `/srv/sam-trader/AGENTS.md` + `docs/` SSOT，更新 Hermes V2 `SKILL.md` / `MEMORY.md` 指针，配置 `honcho.json` `userPeerAliases`（保护 TG 与 Olivia 隔离）并注册 0 MB 闲置 `hermes-bridge` stdio MCP。

### 2026-12-07 — AI 开仓把关 Agent (DeepSeek V4) 与 OKX 实盘只读风控上线
- 新增隔离微服务 `sam-agent-api (:8005)`（`deepseek-v4-pro` / `deepseek-flash`）、`/agent` 页面跨页常驻 `agentStore.ts`、追问自动重采实时 K 线/快照、以及 `sam-okx-risk-export.timer`（90s 新鲜度强制校验 + 方向性止损覆盖核验）。

### 2026-12-04 — Sam Trader V2 14 页工作台、26 美股与可缩放 Timetable 上线
- 新增 `sam-smartmoney-api (:8003)`、tmpfs 零写卡投影、26 美股（含 `ANT`/`SKHY`）热冷双写与 Phase 4 DuckDB 融合，升级 Hallmark Console 双主题与 `/timetable` 缩放时间轴。
