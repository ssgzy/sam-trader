# Sam Trader × Hermes 架构变更流水 (CHANGELOG.md)

> 规范：凡新增/修改容器、端口、定时器、SQLite 表结构或跨端接口，完成后在顶部追加 2~4 行记录，并在 Antigravity 侧调用 `hermes-bridge` MCP 的 `honcho_sync_fact` 同步摘要给 Hermes。

---

### 2026-12-20 — 巨鲸/聪明钱/知名交易员全景扩容、仓库与 Systemd 归档闭环、导出器 18× 性能优化
- **Systemd 模板归档与工作线监控对齐（零新增常驻容器，保持 7 容器 + 10 User Timers）**：将宿主机缺失的 4 份 unit 文件纳入仓库版本控制（`agent-api/systemd/sam-hermes-proxy.{service,socket}`、`smartmoney-api/systemd/sam-hermes-workstreams.{service,timer}`），全量 22 份单元与 `~/.config/systemd/user/` 零差异；修复 `export_hermes_workstreams.py` 补全 `sam-sec-edgar.timer`（含 `upcoming` 检测）、将 `cron_calibrate` 修正为每 4 小时 (`40 */4 * * *`) 描述与 300m 鲜度阈值，并同步 `finance_sam` / `sam-equities-{intraday,daily}.timer` 文案至 26 美股 + 8 港股科技 + SEC EDGAR + Phase 5B live 冷湖。
- **`sam-smartmoney-export` 防超时加固与 18× 提速**：剖析冷缓存 27.2s 超时根因（未建索引的大表全扫），将 `TimeoutStartSec` 由 `25s` 提升至 `50s`（同步宿主机并 `daemon-reload`），在 `export_snapshots.py` 实现索引快路径 + tmpfs 隐藏增量缓存 `.export_cache.json`（覆盖 `tape.db` 累计成交量、`wallets.db` 大额成交增量与 `aoying.db` 尾部快照读取），配合 `aoying-tracker` 侧新建的 `ix_fills_ts` / `ix_snapshots_addr_ts` / `ix_snapshots_kind_ts` 索引，单次全量投影耗时由 `27.2s` 降至 **`1.3s`**；全目录合计 **17 个** tmpfs JSON 快照（15 个 `sam-smartmoney-export` + `myrisk.json` + `hermes_workstreams.json`）。
- **巨鲸、带单员与知名交易员展示升级（联动 `smart-money` 仓库 `a0e8835`）**：`export_snapshots.py` 与前端 `WhaleWatchPage`、`CopyTradersPage`、`IntelPage`、`OverviewPage` 全面支持扩容后的 **20 位 Hyperliquid 巨鲸/知名交易员**（`category`/`tags`/`xHandle`/`lastFillAt`/7日活跃筛选与分类统计）、**9 位币安带单员**（向后兼容 `binanceLead` 并新增 `binanceTraders[]` + 3 位公开持仓表 + 资产占比）+ **10 位 OKX 公开仓带单员**（`recentCloses` 上限 `50→100`）以及 **19 路链上/网红交易员情报源**（`x_posts` 保留 45 条 `viral_trader` 专栏免被高频快讯挤出）；同步更新 `Readme.md`（保留底部个人笔记）、`SHARED_SYSTEM_MAP.md` 与 `DATA_CONTRACTS.md`，执行 `publish-web.sh` 发布线上。

### 2026-12-15 — Phase 5A + 5B 全面上线（V2 影子校准、DeepSeek 实证风控大脑与零密钥全量冷湖转绿 `live`）
- **零新增常驻容器（严守 7 个 `sam-*` 容器）**：全链路保持 `dry_run: true`、`orderEndpointsExposed: false` 与 Telegram `403` 硬隔离不变；新增第 10 个宿主机用户定时器 `sam-sec-edgar.timer`（每日 `08:10` CST）与第 15 个 tmpfs 原子快照 `sec_edgar.json`，宿主机 `calibrate.py --live` Crontab 由 `40 23 * * *` 提频至每 4 小时 `40 */4 * * *`（`calib.db` 累计 4,850 条评估样本）。
- **Phase 5A Smart Money V2 Walk-Forward 影子校准**：新增 `smartmoney-api/app/calibration_v2.py`（纯 Python + `PRAGMA query_only=ON`，`score.py` Discord 推送权重不变），按严格时间顺序 70/30 Walk-Forward + 24h 结算期隔离拟合 V2 权重（`市场趋势 45% / 聪明钱共识 55%`，负 IC/噪声维度清零），OOS Spearman IC 由 `0.0564` 升至 `0.0918`（Purged OOS `0.0161 -> 0.0353`）并修复 V1 `≥70` 倒挂告警；在 `calibration.json` 与 `shadow_portfolio.json` 暴露 `v2Calibration`、`inversionAlert` 与 V1 vs V2 `v2Shadow` 净值曲线（全量 `$10,081.52` vs `$9,960.00`，严格 OOS `$10,022.61` vs `$9,968.40`）。
- **Phase 5A Freqtrade Spot 策略诚实样本外闸门与 `/agent` 实证大脑升级**：新增并审计 `SamDryRunV2.py`（零前视偏差），因其在 2026 下半年单边熊市 OOS 未跑赢 V1，严格遵守诚实防过拟合原则执行 **`KEEP_V1_LIVE`**（维持 `SamDryRunBaselineV1` 模拟运行，脱敏对比报告存档于 `market-intel/data/freqtrade_backtest_compare.json`）；升级 `sam-agent-api` (`quant.py`/`deepseek.py`/`main.py`) 注入 `eventStudyContext`、`calibrationContext`（含倒挂告警与正/负 IC 维度拆解）及只读 `personalJournalContext`（`journal.db?mode=ro` 复盘统计与近 5 条优先教训）。
- **Phase 5B 零密钥全量数据湖闭环（`partial -> live`）**：新增 SEC EDGAR 零密钥采集器 `collect_sec_edgar.py`（`sec_edgar.sqlite` 单写库、`sec_edgar_public` 冷批次、18 家美股运营公司 974 条申报与 613 条严格 PIT XBRL 财务指标，暴露 `GET /api/smart-money/sec-edgar` 与 `GET /api/research/fundamentals`）；扩展 `watchlist.json` 与 `collect_equities.py` 纳入 8 只港股科技（`hkex_tech`：`0700.HK` 等 8 标的、`HKD`/`HKEX`、`hkex_announcements` 与 `hkex_public` 冷批次）；`intel_ingestor.py` 每日幂等归档 `news_public` 冷批次；`event_study.py` 覆盖 `SEC_8K`/`SEC_FORM4`/`HKEX_EVENT`；`research-core`/`research-api` 新增 `fundamentals` 数据集与港美股节假日感知鲜度闸门，`/api/research/status` 正式转绿（`sourceState: "live"`, `missingSources: []`），前端 7 页同步完成 V1/V2 校准、实证风控、SEC 基本面与 HKEX 港币展示升级。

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
