# Sam Trader × Hermes 架构变更流水 (CHANGELOG.md)

> 规范：凡新增/修改容器、端口、定时器、SQLite 表结构或跨端接口，完成后在顶部追加 2~4 行记录，并在 Antigravity 侧调用 `hermes-bridge` MCP 的 `honcho_sync_fact` 同步摘要给 Hermes。

---

### 2026-12-08 — Hermes 网页中枢、粒子光纤工作线大屏 & 双 Agent 双向互通上线
- 启用 `hermes-gateway.service` 进程内 `APIServerAdapter (127.0.0.1:8642)` 与用户级 UDS 代理 `sam-hermes-proxy.socket` (`/run/user/1000/sam-hermes/api.sock`)；收紧 `~/.hermes/config.yaml` 中 5 项高危免审批白名单。
- 扩展 `sam-agent-api` 新增 `/api/hermes/*` 反向代理与 Tailscale Origin 白名单（`sam-pi.tail6000d9.ts.net`），**服务端硬拦截所有 `source == "telegram"` 请求（403）**；Discord/Cron 支持只读查看与安全 `/continue-in-web` 独立续聊（绝不调用破坏原频道的 `/fork`）。
- 新增 `export_hermes_workstreams.py` + 30s `sam-hermes-workstreams.timer`，零写卡聚合 4 层 36+ 任务至 `/run/user/1000/sam-smartmoney/hermes_workstreams.json`；前端新增 `/hermes` 页面（`HermesFlowCanvas.tsx` 6 条粒子光纤大屏 + 24h 汇报时刻表 + Web 异步 `/v1/runs` Steer 对话与审批卡）。
- 建立 `/srv/sam-trader/AGENTS.md` + `docs/` SSOT，更新 Hermes V2 `SKILL.md` / `MEMORY.md` 指针，配置 `honcho.json` `userPeerAliases`（保护 TG 与 Olivia 隔离）并注册 0 MB 闲置 `hermes-bridge` stdio MCP。

### 2026-12-07 — AI 开仓把关 Agent (DeepSeek V4) 与 OKX 实盘只读风控上线
- 新增隔离微服务 `sam-agent-api (:8005)`（`deepseek-v4-pro` / `deepseek-flash`）、`/agent` 页面跨页常驻 `agentStore.ts`、追问自动重采实时 K 线/快照、以及 `sam-okx-risk-export.timer`（90s 新鲜度强制校验 + 方向性止损覆盖核验）。

### 2026-12-04 — Sam Trader V2 14 页工作台、26 美股与可缩放 Timetable 上线
- 新增 `sam-smartmoney-api (:8003)`、tmpfs 零写卡投影、26 美股（含 `ANT`/`SKHY`）热冷双写与 Phase 4 DuckDB 融合，升级 Hallmark Console 双主题与 `/timetable` 缩放时间轴。
