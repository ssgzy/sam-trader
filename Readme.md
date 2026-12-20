# Sam Trader — 个人交易情报与研究平台

> 运行节点：Raspberry Pi（ARM64，8 GiB RAM）｜Tailscale：`https://sam-pi.tail6000d9.ts.net/`  
> 目录：`/srv/sam-trader`（7 个容器与前端） + `/srv/sam-trader-data`（Phase 4/5B 零密钥 `live` 只读研究冷湖）  
> 关联系统：`smart-money`（`/home/sammier/hermes-work/aoying-tracker`，链上巨鲸/聪明钱/知名交易员 + 六维评分 + 币安/OKX 带单员 + 链上情报）与 `Hermes Gateway`（`hermes-gateway.service` + `sam-hermes-proxy.socket`）  
> 全机架构真相源（SSOT）：[AGENTS.md](./AGENTS.md) · [docs/SHARED_SYSTEM_MAP.md](./docs/SHARED_SYSTEM_MAP.md) · [docs/DATA_CONTRACTS.md](./docs/DATA_CONTRACTS.md) · [docs/CHANGELOG.md](./docs/CHANGELOG.md)

---

## 一、前端实时预览与发布（V2 React + TypeScript + Vite）

### 1. 带真实后端 API 的实时热更新预览（推荐，毫秒级 HMR，不影响线上 `8088`）
```bash
export PATH="/home/sammier/.local/bin:$PATH"
cd /srv/sam-trader/dashboard-web
npm run dev
```
* 启动后访问：`http://127.0.0.1:5173`（已自动将 `/api/*`、`/api/research/*`、`/api/smart-money/*`、`/api/agent/*`、`/api/hermes/*`、`/api/journal/*` 反向代理至本机 `127.0.0.1:8088` 真实接口）。
* 远程电脑 SSH 转发：`ssh -L 5173:127.0.0.1:5173 sammier@<树莓派IP>`，然后打开 `http://localhost:5173`。

### 2. 一键构建并发布到线上 `sam-dashboard`（`8088`）
```bash
/srv/sam-trader/bin/publish-web.sh
```
> 每次重建 `sam-agent-api` 或 `sam-smartmoney-api` 后，务必执行 `publish-web.sh` 刷新 Nginx 缓存的上游容器 IP。

### 3. （备用）纯静态 Nginx 容器预览旧版 V1 归档
```bash
docker run --rm -it --name sam-dashboard-dev \
  --user "$(id -u):$(id -g)" \
  --read-only --tmpfs /tmp \
  --network sam-dashboard_edge_loopback \
  --network sam-dashboard_dashboard_internal \
  -p 127.0.0.1:8089:8088 \
  -v /srv/sam-trader/dashboard/legacy-v1:/usr/share/nginx/html:ro \
  sam-dashboard-web:1.0.0
```

---

## 二、核心服务与定时任务（7 容器 + 10 User Timers + UDS 代理）

| 组件 | 容器 / 服务 | 端口 / 周期 | 说明 |
| --- | --- | --- | --- |
| Freqtrade 模拟盘 | `sam-freqtrade` | `127.0.0.1:8080` | 永久 `dry_run: true`，`SamDryRunBaselineV1`，由 `bin/sam-traderctl` 管理 |
| 看板网关 + V2 前端 | `sam-dashboard` | `127.0.0.1:8088` | 15 页工作台 + Nginx 统一入口，经 **Tailscale Serve** (`https://sam-pi.tail6000d9.ts.net/`) 安全暴露 |
| 看板聚合 API | `sam-dashboard-api` | 内部 `:8000` | Pi 硬件、Docker 7 容器状态、Freqtrade 策略与行情聚合 |
| Freqtrade 只读代理 | `sam-freqtrade-read-proxy` | 内部 `:8001` | 严格 GET 白名单转发，隔离上游凭据 |
| 研究数据 API | `sam-research-api` | 内部 `:8002` | 只读挂载 `/srv/sam-trader-data`，服务 `/api/research/*`（含 `/fundamentals`，全零密钥 `sourceState: "live"`） |
| Smart Money API | `sam-smartmoney-api` | 内部 `:8003` | 只读挂载 `/run/user/1000/sam-smartmoney`（tmpfs 共 17 个 JSON 快照），服务 `/api/smart-money/*`（含美股+8 港股科技、SEC EDGAR、V1/V2 影子校准与影子组合） |
| AI 风控、账本与 Hermes 桥 | `sam-agent-api` | 内部 `:8005` | DeepSeek V4 开仓把关 (`/api/agent/*`)、个人虚拟复盘账本 (`/api/journal/*`)、Hermes 网页中枢代理 (`/api/hermes/*`，服务端 `403` 硬隔离 TG) |
| Hermes UDS 代理 | `sam-hermes-proxy.socket` | `%t/sam-hermes/api.sock` | `systemd-socket-proxyd` 转发至本机 `127.0.0.1:8642` (`hermes-gateway.service`) |
| Docker 状态采集 | `sam-dashboard-docker-status.timer` | 每 15s | 写入 `dashboard-api/runtime/docker-status.json` |
| OKX 只读风控采集 | `sam-okx-risk-export.timer` | 每 30s | 宿主机只读 `~/.hermes/okx.env`（绝不挂进容器），输出 `myrisk.json` |
| Hermes 工作线快照 | `sam-hermes-workstreams.timer` | 每 30s | 聚合 4 层工作线与实时租约至 `hermes_workstreams.json`（严格剔除 TG） |
| Smart Money 投影 | `sam-smartmoney-export.timer` | 每 60s | 只读投影全部 SQLite（含 `wallets/tape/aoying/calib`、`equities.db`、`sec_edgar.sqlite`、`intel_hot.sqlite`、`event_study.sqlite`）+ Freqtrade 库至 tmpfs 15 个快照（零写 SD 卡，`TimeoutStartSec=50s`） |
| 美港股盘中 1H 采集 | `sam-equities-intraday.timer` | 每 15m | 拉取 26 美股 + 8 港股科技 (`HKEX/HKD` + Yahoo HK 公告) + 8 核心加密 1H 曲线入 `market-intel/data/equities.db` |
| 可插拔新闻采集 | `sam-intel-ingestor.timer` | 每 15m | 采集零密钥公共新闻（Yahoo 快讯 + Fed/SEC/Crypto RSS + 港股别名）及商业热插拔源入 `intel_hot.sqlite`，每日输出 `news_public` 冷批次 |
| Event Study 引擎 | `sam-event-study.timer` | 每 30m (`*:20,50`) | 回算全源事件（含 `SEC_8K`/`SEC_FORM4`/`HKEX_EVENT`）多窗口收益与 MFE/MAE 入 `event_study.sqlite`，`08:20` 生成冷批次 |
| SEC EDGAR 申报与财报 | `sam-sec-edgar.timer` | 每日 `08:10` | 零密钥采集美股运营公司 `8-K`/`Form 4`/`10-Q`/`10-K`/`20-F`/`6-K` 及 PIT XBRL 基本面入 `sec_edgar.sqlite` 与 `sec_edgar_public` 冷批次 |
| 美港股日线与冷归档 | `sam-equities-daily.timer` | 每日 `08:15` | 收盘后拉取 26 美股 + 8 港股科技 6mo 日线、Nasdaq 财报与宏观/Deribit 日程，生成 `yahoo_finance_public` / `hkex_public` 冷批次 |
| 研究快照刷新 | `sam-research-refresh.timer` | 每日 `08:30` | 采集 → 离线入库（加密 + 美股 + 港股 + SEC EDGAR + 新闻 + Event Study）→ DuckDB 物化 → 原子切换 `CURRENT.json` |

### 常用排障指令
```bash
/srv/sam-trader/bin/sam-traderctl status
systemctl --user list-timers --all
systemctl --user start sam-smartmoney-export.service
systemctl --user start sam-research-refresh.service
/srv/sam-trader/research-ops/verify-pi.sh
```

---

## 个人笔记：常用 Agent 斜杠指令

# 1. /btw — 插入临时问题

相当于在主任务旁边开一个只读的临时对话分支，不会把这次问答加入主对话历史，也不会打断正在进行的工作。

# 5. /grill-me — 让 Agent 深度采访你
用法：
     /plan /grill-me 帮我设计完整的 ASV 动态避障对比实验。

# 6. /boost — 集中攻克一个困难问题

# 7. /swarm — 多个 Agent 并行协作

    /swarm 分配四个 Agent：
    Agent A：审查 A* 实现。
    Agent B：审查 Basic Theta* 实现。
    Agent C：审查 RRT* 实现。
    Agent D：独立核验前三者的报告。

    检查碰撞检测、路径长度计算、地图坐标转换
    和实验公平性。所有 Agent 只读，不修改源代码。
    
# 8. /teamwork — 完整项目团队

    /teamwork 建立一套基于 MATLAB/Simulink 的
    ASV 路径规划算法对比实验平台。

    阶段一：实验环境与参数冻结。
    阶段二：全局路径规划模块。
    阶段三：局部动态避障模块。
    阶段四：批量仿真与指标计算。
    阶段五：独立复核与科研报告。

    每个阶段设置审核标准，未经批准不修改冻结环境。

# 9. /run-workflow — 程序化工作流水线
    /run-workflow 对已冻结的 ASV 实验矩阵进行批量测试。

    Phase 1：检查实验配置和源文件哈希。
    Phase 2：根据 MATLAB 许可和硬件资源，
            分批执行实验，最大并发数为 2。
    Phase 3：独立读取每组实验的原始 MAT 文件。
    Phase 4：统一计算评价指标。
    Phase 5：核验结果，输出 CSV 和实验报告。

    各实验使用独立输出目录。
    不得修改冻结配置，不得丢弃失败实验。
