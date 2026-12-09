# Sam Trader × Hermes 全机系统拓扑总表 (SSOT)

> 本文档由 **Antigravity** 与 **Hermes** 共同作为系统权威真相源（Single Source of Truth）。  
> 运行节点：Raspberry Pi ARM64（8 GiB RAM）｜Tailscale：`https://sam-pi.tail6000d9.ts.net/` (`sam-pi`, `100.116.193.5`)  
> 任何新增容器、端口、定时器或频道映射变更，必须同步更新本文档与 [CHANGELOG.md](./CHANGELOG.md)。

---

## 一、容器与本地服务端口表（7 个 `sam-*` + Hermes + Honcho）

| 组件 | 容器 / 服务 | 监听地址 | 职责说明 |
| :--- | :--- | :--- | :--- |
| V2 网页网关与前端 | `sam-dashboard` | `127.0.0.1:8088` | React/TS/Vite 15 页工作台 + Nginx 统一入口（经 Tailscale Serve 暴露） |
| 看板聚合 API | `sam-dashboard-api` | `dashboard_internal:8000` | Pi 硬件、Docker 状态、Freqtrade 策略聚合 |
| Freqtrade 只读代理 | `sam-freqtrade-read-proxy` | `dashboard_internal:8001` | GET 白名单只读代理，隔离 Freqtrade 凭据 |
| Phase 4 研究 API | `sam-research-api` | `dashboard_internal:8002` | 只读挂载 `/srv/sam-trader-data`，服务 `/api/research/*` |
| Smart Money API | `sam-smartmoney-api` | `dashboard_internal:8003` | 只读挂载 `/run/user/1000/sam-smartmoney`，服务 `/api/smart-money/*`（含美股、Timetable、OKX 只读风控、Smart Money 影子组合） |
| AI 风控、复盘账本与 Hermes 网关桥 | `sam-agent-api` | `dashboard_internal:8005` | ① `/api/agent/*`：DeepSeek V4 Pro/Flash 量化开仓把关；② `/api/hermes/*`：经 UDS 转发至 Hermes（服务端硬隔离 TG）；③ `/api/journal/*`：个人虚拟复盘账本 (`journal.db`)、影子组合读取与 Timetable 事件覆盖 |
| Freqtrade 模拟盘 | `sam-freqtrade` | `127.0.0.1:8080` | `dry_run: true`（`SamDryRunBaselineV1`），由 `/srv/sam-trader/bin/sam-traderctl` 管理 |
| Hermes Gateway | `hermes-gateway.service` (systemd user) | `127.0.0.1:8642` (`APIServerAdapter`) | 多平台助手网关（Discord / Telegram / Web API Server / Cron） |
| Hermes UDS 转发代理 | `sam-hermes-proxy.socket` (systemd user) | `/run/user/1000/sam-hermes/api.sock` | `systemd-socket-proxyd` 将 UDS 转发至 `127.0.0.1:8642`，供 `sam-agent-api` 容器安全调用 |
| Honcho 记忆栈 | `hermes-honcho-*` (5 容器) | `127.0.0.1:18721` | Postgres + Qwen3-Embedding 语义长期记忆（Workspace: `hermes-pi`） |

> **关键运维铁律**：每次重建 `sam-agent-api` 或 `sam-smartmoney-api` 后，**必须执行 `/srv/sam-trader/bin/publish-web.sh`** 重建 `sam-dashboard`，刷新 Nginx 缓存的上游容器 IP（否则会返回 `502`）。

---

## 二、4 层定时任务与后台守护总览（共 36+ 条）

1. **Sam Trader User Timers（9 个，`systemctl --user list-timers`）**
   - `sam-dashboard-docker-status.timer` (15s)：写入 `dashboard-api/runtime/docker-status.json`
   - `sam-okx-risk-export.timer` (30s)：宿主机只读读取 `~/.hermes/okx.env`，导出 `/run/user/1000/sam-smartmoney/myrisk.json`
   - `sam-hermes-workstreams.timer` (30s)：聚合 4 层工作线与实时租约，导出 `/run/user/1000/sam-smartmoney/hermes_workstreams.json`（严格剔除 TG）
   - `sam-smartmoney-export.timer` (60s)：只读投影全部 SQLite（含 `intel_hot.sqlite`、`event_study.sqlite` 与 `calib.db`）到 `/run/user/1000/sam-smartmoney/*.json`（含 `calibration.json`、`event_study.json`、`shadow_portfolio.json`）
   - `sam-equities-intraday.timer` (15m)：采集 26 美股 + 8 核心加密 1H 曲线入 `market-intel/data/equities.db`
   - `sam-intel-ingestor.timer` (15m)：采集零密钥公共新闻源（Yahoo 标的快讯 + Fed/SEC/Crypto 官方 RSS）及热插拔商业源入 `market-intel/data/intel_hot.sqlite`
   - `sam-event-study.timer` (30m，`*:20,50`)：计算全源事件 `T+1h/4h/24h/7d` 收益与 MFE/MAE 入 `market-intel/data/event_study.sqlite`，并于每日 `08:20` 生成 Phase 4 冷批次 (`sam_event_study_local`)
   - `sam-equities-daily.timer` (08:15 CST，美股收盘后)：拉取 6mo 日线、Nasdaq 财报与宏观/Deribit 日程，并生成 `yahoo_finance_public` 冷批次
   - `sam-research-refresh.timer` (08:30 CST)：Phase 4 不可变 DuckDB/Parquet 冷库刷新与原子切换 `CURRENT.json`（含周末感知鲜度闸门）
2. **Hermes Cron（11 条，见 `~/.hermes/cron/jobs.json`）**
   - 启用 8 条：`每日系统健康检查`、`每周系统维护建议`、`daily-arxiv-radar`、`daily-github-radar`、`daily-finance-radar`、`phd-paper-radar`、`熬鹰直推健康检查`、`tg-watch-daily-digest`
   - 暂停 3 条：`ccf-arxiv-daily-radar`、`熬鹰盯盘-日报`、`熬鹰盯盘-实时`
3. **宿主机 Crontab（16 条周期 + 1 条 `@reboot`，位于 `~/hermes-work/aoying-tracker/`）**
   - `push.py` (`poll`/`hl`/`xrt`/`x`/`digest`/`morning`)、`market.py collect`、`tape_boot.sh` (`tape.py run`)、`pool.py scan`、`hunt.py`、`calibrate.py`、`myrisk.py check`、`btc_watch.py`、`level_watch.py`、`forecast.py review`、`pos15.py`
4. **常驻采集服务**：`tg-watch.service`（公开加密社群管理员信号入库）、`tape.py run`（WebSocket 逐笔大单流）

---

## 三、Discord 频道与成员归属表（非敏感元数据）

| 频道 / 成员 | ID | 说明 |
| :--- | :--- | :--- |
| `#聪明钱追踪`（原 `#熬鹰盯盘`） | `1577154202898010234` | 交易盯盘、巨鲸异动、15m 持仓快报、熬鹰健康检查、TG 群管精选日报 |
| `#paper-research` | `1524315384629432380` | ArXiv / PhD 世界模型每日论文雷达 |
| `#daily-github-radar` | `1577147487418847263` | 每日 GitHub 开源精选 |
| **Josh**（主人） | Discord `1347378676425293856` | OKX 只读风控账户归属 `~/.hermes/okx.env`（UID `1806…0336`） |
| **Olivia**（协作授权人） | Discord `1577567410297249918` | `aoying-tracker/my_positions.json` 中的“本人”指 Olivia，Honcho Peer 严格与 Josh 隔离 |

---

## 四、凭据文件存放位置规范（绝不写入明文，绝不提交 Git）

- `/srv/sam-trader/secrets/news-provider.env`（`0600`，可选）：商业实时新闻热插拔密钥（`BENZINGA_API_KEY` / `POLYGON_API_KEY` / `NEWSAPI_API_KEY`，宿主机独占，零容器挂载）
- `/srv/sam-trader/secrets/agent/deepseek.env`（`0600`）：DeepSeek V4 API Key（热读取）
- `/srv/sam-trader/secrets/agent/hermes.env`（`0600`）：仅含 `HERMES_API_SERVER_KEY`，供 `sam-agent-api` 访问本机 UDS
- `~/.hermes/.env`（`0600`）：Hermes 网关各平台与 `API_SERVER_KEY` 凭据（宿主机独占，不挂进任何容器）
- `~/.hermes/okx.env`（`0600`）：Josh 的 OKX 只读 API 凭据（宿主机独占，仅 `sam-okx-risk-export.timer` 读取）
- `~/.hermes/honcho.json`（`0600`）：Honcho workspace JWT 与 `userPeerAliases` 配置
