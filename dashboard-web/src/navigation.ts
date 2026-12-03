export interface NavItem {
  id: string;
  path: string;
  code: string;
  label: string;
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
      { id: "overview", path: "/overview", code: "01", label: "Overview", badge: { text: "LIVE", tone: "live" } },
      { id: "timetable", path: "/timetable", code: "02", label: "Intel Timetable", badge: { text: "P2", tone: "planned" } },
    ],
  },
  {
    label: "MARKET & SMART MONEY",
    items: [
      { id: "market-scan", path: "/market-scan", code: "03", label: "Market Scan", badge: { text: "LIVE", tone: "live" } },
      { id: "whales", path: "/whales", code: "04", label: "Whale Watch", badge: { text: "LIVE", tone: "live" } },
      { id: "tape-pool", path: "/tape-pool", code: "05", label: "Tape & Pool", badge: { text: "LIVE", tone: "live" } },
      { id: "copy-traders", path: "/copy-traders", code: "06", label: "Copy Traders", badge: { text: "LIVE", tone: "live" } },
    ],
  },
  {
    label: "INTELLIGENCE & RESEARCH",
    items: [
      { id: "intel", path: "/intel", code: "07", label: "News & Intel", badge: { text: "LIVE", tone: "live" } },
      { id: "research", path: "/research", code: "08", label: "Research & Study", badge: { text: "LIVE", tone: "live" } },
    ],
  },
  {
    label: "STRATEGY & PORTFOLIO",
    items: [
      { id: "strategies", path: "/strategies", code: "09", label: "Strategies & Signals", badge: { text: "LIVE", tone: "live" } },
      { id: "calibration", path: "/calibration", code: "10", label: "Calibration", badge: { text: "LIVE", tone: "live" } },
      { id: "portfolio", path: "/portfolio", code: "11", label: "Paper Portfolio", badge: { text: "LIVE", tone: "live" } },
    ],
  },
  {
    label: "CONTROL & OPS",
    items: [
      { id: "risk", path: "/risk", code: "12", label: "Risk Center", badge: { text: "P5", tone: "planned" } },
      { id: "system", path: "/system", code: "13", label: "System & Ops", badge: { text: "LIVE", tone: "live" } },
    ],
  },
];

export const ALL_NAV_ITEMS: Array<NavItem & { group: string }> = NAV_GROUPS.flatMap((g) =>
  g.items.map((item) => ({ ...item, group: g.label }))
);
