# Sam Trader — 个人交易情报与研究平台

> 运行节点：Raspberry Pi（ARM64）｜目录：`/srv/sam-trader`（服务与前端） + `/srv/sam-trader-data`（Phase 4 只读研究数据湖）  
> 关联系统：`smart-money`（`/home/sammier/hermes-work/aoying-tracker`，链上聪明钱 + 衍生品评分 + 带单员追踪 + 链上情报）

---

## 一、前端实时预览与发布（V2 React + TypeScript + Vite）

### 1. 带真实后端 API 的实时热更新预览（推荐，毫秒级 HMR，不影响线上 `8088`）
```bash
export PATH="/home/sammier/.local/bin:$PATH"
cd /srv/sam-trader/dashboard-web
npm run dev
```
* 启动后访问：`http://127.0.0.1:5173`（已自动将 `/api/*`、`/api/research/*`、`/api/smart-money/*` 反向代理至本机 `127.0.0.1:8088` 真实接口）。
* 远程电脑 SSH 转发：`ssh -L 5173:127.0.0.1:5173 sammier@<树莓派IP>`，然后打开 `http://localhost:5173`。

### 2. 一键构建并发布到线上 `sam-dashboard`（`8088`）
```bash
/srv/sam-trader/bin/publish-web.sh
```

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

## 二、核心服务与定时任务

| 组件 | 容器 / 服务 | 端口 / 路径 | 说明 |
| --- | --- | --- | --- |
| Freqtrade 模拟盘 | `sam-freqtrade` | `127.0.0.1:8080` | `dry_run: true`，`SamDryRunBaselineV1`，由 `bin/sam-traderctl` 管理 |
| 看板网关 + V2 前端 | `sam-dashboard` | `127.0.0.1:8088` | Nginx 仅放行 `localhost`/`127.0.0.1`/`pi.local`，经 Cloudflare Tunnel 暴露 |
| 看板聚合 API | `sam-dashboard-api` | 内部 `:8000` | Pi 硬件、Docker 状态、Freqtrade 策略与行情聚合 |
| Freqtrade 只读代理 | `sam-freqtrade-read-proxy` | 内部 `:8001` | 严格 GET 白名单转发，隔离上游凭据 |
| 研究数据 API | `sam-research-api` | 内部 `:8002` | 只读挂载 `/srv/sam-trader-data`，服务 `/api/research/*` |
| Smart Money API | `sam-smartmoney-api` | 内部 `:8003` | 只读挂载 `/run/user/1000/sam-smartmoney`（内存盘），服务 `/api/smart-money/*`（含美股与 Timetable） |
| Docker 状态采集 | `sam-dashboard-docker-status.timer` | 每 15s | 写入 `dashboard-api/runtime/docker-status.json` |
| Smart Money 投影 | `sam-smartmoney-export.timer` | 每 60s | 只读查询全部 SQLite（含 `equities.db`、`intel_hot.sqlite`、`event_study.sqlite`）+ Freqtrade 库，写入 tmpfs 零伤卡 |
| 美股盘中 1h 采集 | `sam-equities-intraday.timer` | 每 15m | 拉取 26 标的美股与 8 核心加密 1h 曲线写入 `market-intel/data/equities.db`（自选编辑：`market-intel/watchlist.json`） |
| 可插拔新闻采集 | `sam-intel-ingestor.timer` | 每 15m | 采集零密钥公共新闻（Yahoo 标的快讯 + Fed/SEC/Crypto RSS）及商业热插拔源写入 `market-intel/data/intel_hot.sqlite` |
| Event Study 引擎 | `sam-event-study.timer` | 每 30m (`*:20,50`) | 回算全源事件多窗口收益与 MFE/MAE 写入 `event_study.sqlite`，并于 `08:20` 生成 Phase 4 冷批次 |
| 美股日线与冷归档 | `sam-equities-daily.timer` | 每日 `08:15` | 美股收盘后拉取 6mo 日线、Nasdaq 财报、宏观/Deribit 日程，并生成 Phase 4 冷批次供 `08:30` 入库 |
| 研究快照刷新 | `sam-research-refresh.timer` | 每日 `08:30` | 采集 → 离线入库（加密 + 美股 + Event Study）→ DuckDB 物化 → 原子切换 `CURRENT.json` |

### 常用排障指令
```bash
/srv/sam-trader/bin/sam-traderctl status
systemctl --user list-timers --all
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
