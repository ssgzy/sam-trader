# 跨系统数据与读写权契约 (DATA_CONTRACTS.md)

> 核心铁律：**单写多读（Single-Writer / Multi-Reader）**。树莓派 SQLite 绝不允许两个系统同时直写同一 `.db` 文件；跨端消费一律走 `?mode=ro`、内存盘 tmpfs 原子 JSON 或本地 HTTP API。

---

## 一、数据库与状态文件所有权矩阵

| 数据资产路径 | 唯一写入方 | 允许的只读消费方 | 备注 / 约束 |
| :--- | :--- | :--- | :--- |
| `~/hermes-work/aoying-tracker/{aoying,wallets,tape,market,calib,predictions}.db` | 宿主机 Crontab / `aoying-tracker` 脚本 | `sam-smartmoney-export.timer`、`sam-event-study.timer` (`?mode=ro`) | 绝不从容器写入；`calib.db` 线上回看已修复 TTL 缓存 |
| `~/hermes-work/tg-watch/messages.sqlite` | `tg-watch.service` | `sam-smartmoney-export.timer`、`sam-event-study.timer` (`?mode=ro`) | 仅采集公开加密社群管理员信号，非个人私聊 |
| `/srv/sam-trader/market-intel/data/equities.db` | `sam-equities-{intraday,daily}.timer` | `sam-smartmoney-export.timer`、`sam-event-study.timer`、Hermes（只读或 `/api/smart-money/equities`） | 26 美股 + 8 核心加密 1H/日线与宏观财报日历 |
| `/srv/sam-trader/market-intel/data/intel_hot.sqlite` | `sam-intel-ingestor.timer` (15m) | `sam-smartmoney-export.timer`、`sam-event-study.timer` (`?mode=ro`) | 零密钥公共新闻（Yahoo/Fed/SEC/Crypto RSS）+ 商业热插拔归档（90 天滚动） |
| `/srv/sam-trader/market-intel/data/event_study.sqlite` | `sam-event-study.timer` (30m) | `sam-smartmoney-export.timer` (`?mode=ro`) | 预计算全源事件 `T+1h/4h/24h/7d` 统计、MFE/MAE 与实证影响窗 |
| `/srv/sam-trader/market-intel/data/agent_history.db` | `sam-agent-api` | Hermes（可调 `GET http://127.0.0.1:8088/api/agent/history` 或 `?mode=ro`） | 网页端 AI 开仓把关历史与 1.2s 断点存档 |
| `/srv/sam-trader/market-intel/data/journal.db` | `sam-agent-api` (`/api/journal/*`) | Hermes（可调 `GET http://127.0.0.1:8088/api/journal/trades` 或 `?mode=ro`） | 个人虚拟交易复盘账本（`virtual_trades`，强制止损与 R:R 检查）与 Timetable 个人覆盖（`event_overrides`），100% 虚拟隔离零实盘接口 |
| `/srv/sam-trader/freqtrade/user_data/tradesv3.dryrun.sqlite` | `sam-freqtrade` (`dry_run: true`) | `sam-smartmoney-export.timer`、Hermes (`?mode=ro`) | 严禁切换 `dry_run: false` |
| `/run/user/1000/sam-smartmoney/*.json` | `sam-{smartmoney,okx-risk,hermes-workstreams}-export.timer` | `sam-smartmoney-api`、`sam-agent-api`、Hermes、MCP Bridge | 内存盘 tmpfs，原子 `os.replace`，零写 SD 卡（含 `calibration.json`、`event_study.json`、`shadow_portfolio.json`） |
| `/srv/sam-trader-data/` (`facts/`, `snapshots/`, `CURRENT.json`) | `sam-research-refresh.timer` (`08:30`) | `sam-research-api`、Hermes（只读） | Phase 4 不可变冷数据湖（Binance + Yahoo 美股 + `sam_event_study_local` 事件研究） |
| `~/.hermes/state.db` + `cron/executions.db` | `hermes-gateway.service` | `export_hermes_workstreams.py` (`?mode=ro`)、MCP Bridge (`?mode=ro`) | 网页端与 MCP 严格过滤 `source != 'telegram'` |
| `hermes-honcho-database-1` (Honcho Postgres) | `hermes-gateway` + MCP `honcho_sync_fact`（受控写入） | `hermes-gateway` 预取 + Antigravity MCP `honcho_search` | 严守 Peer 隐私隔离（见第二节） |

---

## 二、隐私隔离与安全边界契约（硬性不可违背）

1. **Telegram 绝对隔离原则（「TG 只在 TG 沟通」）**
   - `/api/hermes/sessions` 及子路由在服务端硬拦截 `source == "telegram"`（返回 `403`）；
   - `export_hermes_workstreams.py` 绝不导出任何 `telegram` 会话、TG chat_id 或私聊内容；
   - Antigravity MCP `hermes_search_sessions` 严格排除 `source == "telegram"`；
   - `honcho.json` 绝不将 TG Peer (`7608547726`) 并入共享 Discord Peer。
2. **Olivia 身份严格隔离**
   - `honcho.json` 保持 `pinUserPeer: false`，仅通过 `userPeerAliases` 将 `api`、`uid:1000` 归并到 Josh 的主力 Peer `1347378676425293856`，绝不合并 Olivia (`1577567410297249918`)。
   - 网站 Discord 只读视图明确用徽章区分 `Josh` 与 `Olivia`。
3. **Discord / Cron 网页只读与安全续聊**
   - 严禁对 `discord` / `cron` 会话调用会终结原频道上下文的 Hermes `/fork` 接口；
   - 网站跨端续聊必须走 `POST /api/hermes/sessions/{id}/continue-in-web`，只读截取上下文并创建独立 `api_server` 会话，绝不向原 Discord 频道代发消息。
4. **目录主写权划分**
   - `/srv/sam-trader/**`：由 **Antigravity 主写**（Hermes 默认只读查询及调用 `sam-traderctl` 白名单）；
   - `~/hermes-work/**` 与 `~/.hermes/**`：由 **Hermes 主写**（Antigravity 默认只读消费；架构同步修改需有用户明确授权并记录 `CHANGELOG.md`）。
