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
        id: "home",
        path: "/",
        code: "00",
        shortcut: "HM",
        label: "Project Home",
        description: "项目介绍主页：流动 ASCII 代码场、实景情报流预览与四大引擎概览",
        badge: { text: "HOME", tone: "live" },
      },
      {
        id: "console",
        path: "/console",
        code: "C0",
        shortcut: "DK",
        label: "Command Deck",
        description: "全屏后台主控台：双市场行情带、TradingView 主图、自选轨与模块目录",
        badge: { text: "DECK", tone: "live" },
      },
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
        description: "xmon 链上 6 源快讯、紧急告警关键词与 TG Watch 群管情报流",
        badge: { text: "LIVE", tone: "live" },
      },
      {
        id: "research",
        path: "/research",
        code: "08",
        shortcut: "RS",
        label: "Research & Study",
        description: "Phase 4 不可变 DuckDB/Parquet 研究快照（26 美股 + 2 加密）与来源溯源",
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
        label: "Calibration",
        description: "Smart Money 六维权重结构、历史评分分布与 IC 校准基线",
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
        description: "个人实盘仓位与强平距离监控（Phase 5 最后开发，当前零实盘权限）",
        badge: { text: "P5", tone: "planned" },
      },
      {
        id: "system",
        path: "/system",
        code: "13",
        shortcut: "SY",
        label: "System & Ops",
        description: "树莓派硬件负载、6 容器状态、11 项 Smart Money 体检与零写卡监控",
        badge: { text: "LIVE", tone: "live" },
      },
    ],
  },
];

export const ALL_NAV_ITEMS: Array<NavItem & { group: string }> = NAV_GROUPS.flatMap((g) =>
  g.items.map((item) => ({ ...item, group: g.label }))
);
