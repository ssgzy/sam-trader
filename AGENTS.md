# Sam Trader × Hermes 双 Agent 协作宪章 (`AGENTS.md`)

> 本文件会被 **Antigravity** 与 **Hermes** 在进入 `/srv/sam-trader` 目录时同时自动加载，是跨工具最高优先级规范。

## 1. 先读真相源（SSOT）
在执行排查、部署或架构改动前，先查阅（绝不凭旧记忆猜测）：
- 全机容器、端口、36+ 定时任务与频道映射：[docs/SHARED_SYSTEM_MAP.md](./docs/SHARED_SYSTEM_MAP.md)
- SQLite / DuckDB / tmpfs 读写权与隐私隔离契约：[docs/DATA_CONTRACTS.md](./docs/DATA_CONTRACTS.md)
- 近期架构变更流水：[docs/CHANGELOG.md](./docs/CHANGELOG.md)

## 2. 不可违背的安全与隐私红线
1. **实盘交易物理隔离**：`sam-freqtrade` 永久保持 `dry_run: true`；Web 端零实盘下单接口；`~/.hermes/okx.env` 严禁挂载进任何 Docker 容器。
2. **严禁泄露凭据**：绝不读取打印或向 Git 提交 `/srv/sam-trader/secrets/**`、`~/.hermes/.env`、`~/.hermes/okx.env`、`~/.hermes/honcho.json` 或任何明文密钥。
3. **Telegram 绝对隔离（「TG 只在 TG 沟通」）**：网站 `/hermes` 页面、`/api/hermes/*`、`hermes_workstreams.json` 及 MCP 检索严禁暴露任何 `source == "telegram"` 会话或 TG chat_id。
4. **Discord / Cron 只读原则**：网页端绝不对 `discord`/`cron` 会话调用 Hermes `/fork`（会终结原频道会话），也不往原群代发消息；跨端续聊一律走 `/api/hermes/sessions/{id}/continue-in-web`。
5. **Olivia 隔离**：`honcho.json` 保持 `pinUserPeer: false`，严禁将 Olivia (`1577567410297249918`) 与 Josh (`1347378676425293856`) 的记忆合并。

## 3. 树莓派运维铁律
- **刷新 Nginx 上游 IP**：每次重建 `sam-agent-api` 或 `sam-smartmoney-api` 后，**必须执行 `/srv/sam-trader/bin/publish-web.sh`** 重建 `sam-dashboard`，否则 Nginx 缓存旧容器 IP 会返回 `502`。
- **零写 SD 卡**：高频状态快照一律写 `/run/user/1000/sam-smartmoney/`（tmpfs 原子替换）。
- **内存治理**：Pi 8 GiB RAM（且当前内核无 cgroup memory 限制），严禁无必要新增常驻容器；Node 构建须加 `NODE_OPTIONS="--max-old-space-size=1024"`，开发完毕及时停掉闲置 `vite` 进程。
- **保留个人笔记**：修改 `/srv/sam-trader/Readme.md` 时保留底部「个人笔记：常用 Agent 斜杠指令」段落。

## 4. 变更同步与分工协议
- **主写权**：`/srv/sam-trader/**` 由 **Antigravity 主写**；`~/hermes-work/**` 与 `~/.hermes/**` 由 **Hermes 主写**（跨区默认只读消费）。
- **变更闭环**：完成容器、端口、数据表或接口变更并验证推送至 `git@github.com:ssgzy/sam-trader.git` (`main`) 后：
  1. 在 [docs/CHANGELOG.md](./docs/CHANGELOG.md) 顶部追加 2~4 行变更记录（同步更新 `SHARED_SYSTEM_MAP.md` / `DATA_CONTRACTS.md` 如有变动）；
  2. Antigravity 侧调用 `hermes-bridge` MCP 的 `honcho_sync_fact` 将脱敏后的纯架构变更写入 Honcho，让 Hermes 下次对话自动知晓。
