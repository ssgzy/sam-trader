export interface NavItem {
  id: string;
  path: string;
  code: string;
  shortcut: string;
  label: string;
  description: string;
  badge?: { text: string; tone: "live" | "planned" };
}

export interface NavGroup {
  label: string;
  items: NavItem[];
}

export const NAV_GROUPS: NavGroup[] = [
  {
    label: "WORKSPACE",
    items: [
      {
        id: "overview",
        path: "/overview",
        code: "01",
        shortcut: "OV",
        label: "Overview",
        description: "树莓派节点、Smart Money 六维机会与美股锚点综合总览",
        badge: { text: "LIVE", tone: "live" },
      },
      {
        id: "timetable",
        path: "/timetable",
        code: "02",
        shortcut: "TT",
        label: "Intel Timetable",
        description: "可缩放滚动历史/未来多泳道时域与双标的同轴价格叠加",
        badge: { text: "LIVE", tone: "live" },
      },
      {
        id: "agent",
        path: "/agent",
        code: "AG",
        shortcut: "AG",
        label: "AI 开仓把关",
        description: "DeepSeek 多维因子风控裁决、买卖点测算与 100x 全仓防爆仓把关",
        badge: { text: "AI", tone: "live" },
      },
      {
        id: "hermes",
        path: "/hermes",
        code: "HM",
        shortcut: "HM",
        label: "Hermes 中枢",
        description: "Hermes 6 条粒子工作线大屏、今日汇报时刻表、Web 对话与 Discord/Cron 只读查看",
        badge: { text: "LIVE", tone: "live" },
      },
    ],
  },
  {
    label: "MARKET & SMART MONEY",
    items: [
      {
        id: "market-scan",
        path: "/market-scan",
        code: "03",
        shortcut: "MS",
        label: "Market Scan",
        description: "加密衍生品六维扫描 + 美股 26 标的（含 ANT/SKHY）技术面与 BTC 相关性",
        badge: { text: "LIVE", tone: "live" },
      },
      {
        id: "whales",
        path: "/whales",
        code: "04",
        shortcut: "WW",
        label: "Whale Watch",
        description: "Hyperliquid 5 大跟踪巨鲸仓位、多空共振、逐笔成交与资金划转",
        badge: { text: "LIVE", tone: "live" },
      },
      {
        id: "tape-pool",
        path: "/tape-pool",
        code: "05",
        shortcut: "TP",
        label: "Tape & Pool",
        description: "WS 实时逐笔大单流、对手方画像与候选聪明钱地址池",
        badge: { text: "LIVE", tone: "live" },
      },
      {
        id: "copy-traders",
        path: "/copy-traders",
        code: "06",
        shortcut: "CT",
        label: "Copy Traders",
        description: "Binance 领航带单员与 OKX 关注带单员持仓及历史平仓复盘",
        badge: { text: "LIVE", tone: "live" },
      },
    ],
  },
  {
    label: "INTELLIGENCE & RESEARCH",
    items: [
      {
        id: "intel",
        path: "/intel",
        code: "07",
        shortcut: "IN",
        label: "News & Intel",
        description: "Yahoo 标的快讯、Fed/SEC/Crypto 官方 RSS、xmon 链上源与商业新闻热插拔接口",
        badge: { text: "LIVE", tone: "live" },
      },
      {
        id: "research",
        path: "/research",
        code: "08",
        shortcut: "RS",
        label: "Research & Study",
        description: "Event Study 量化事件研究引擎、MFE/MAE 分布与 Phase 4 不可变 DuckDB 冷库",
        badge: { text: "LIVE", tone: "live" },
      },
    ],
  },
  {
    label: "STRATEGY & PORTFOLIO",
    items: [
      {
        id: "strategies",
        path: "/strategies",
        code: "09",
        shortcut: "ST",
        label: "Strategies & Signals",
        description: "Freqtrade Dry-Run 基线策略状态、实时信号流与参数治理",
        badge: { text: "LIVE", tone: "live" },
      },
      {
        id: "calibration",
        path: "/calibration",
        code: "10",
        shortcut: "CA",
        label: "Calibration & Forecast",
        description: "熬鹰 5 步推理链预测对答案台账 (predictions.db)、12 约束手册与六维评分 IC 校准",
        badge: { text: "LIVE", tone: "live" },
      },
      {
        id: "portfolio",
        path: "/portfolio",
        code: "11",
        shortcut: "PP",
        label: "Paper Portfolio",
        description: "Freqtrade 模拟盘账户净值曲线、胜率、回撤与全部平仓明细",
        badge: { text: "LIVE", tone: "live" },
      },
    ],
  },
  {
    label: "CONTROL & OPS",
    items: [
      {
        id: "risk",
        path: "/risk",
        code: "12",
        shortcut: "RK",
        label: "Risk Center",
        description: "OKX 实盘只读账户与仓位雷达、强平距离预警、未挂止损裸奔检测与系统安全边界",
        badge: { text: "LIVE", tone: "live" },
      },
      {
        id: "system",
        path: "/system",
        code: "13",
        shortcut: "SY",
        label: "System & Ops",
        description: "树莓派硬件负载、7 容器状态、11 项 Smart Money 体检与零写卡监控",
        badge: { text: "LIVE", tone: "live" },
      },
    ],
  },
];

export const ALL_NAV_ITEMS: Array<NavItem & { group: string }> = NAV_GROUPS.flatMap((g) =>
  g.items.map((item) => ({ ...item, group: g.label }))
);
