import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ArrowRight, Search } from "lucide-react";
import { ALL_NAV_ITEMS } from "../navigation";
import { useApi } from "../lib/api";
import { formatPct, formatPrice } from "../lib/format";
import type { EquitiesData, OpportunitiesData, SmartMoneyEnvelope } from "../types/api";

interface PaletteItem {
  id: string;
  group: "模块导航" | "美股 & 港股自选 (34)" | "加密标的 (Smart Money)";
  code: string;
  codeTone: "amber" | "cool";
  title: string;
  subtitle: string;
  rightText?: string;
  rightTone?: "positive" | "negative" | "";
  keywords: string;
  to: string;
}

export function CommandPalette({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const eqRes = useApi<SmartMoneyEnvelope<EquitiesData>>("/api/smart-money/equities", 120000);
  const oppRes = useApi<SmartMoneyEnvelope<OpportunitiesData>>("/api/smart-money/opportunities", 120000);

  useEffect(() => {
    if (open) {
      setQuery("");
      setActiveIndex(0);
      requestAnimationFrame(() => inputRef.current?.focus());
    }
  }, [open]);

  const allItems = useMemo<PaletteItem[]>(() => {
    const extraRoutes: PaletteItem[] = [
      {
        id: "nav:home",
        group: "模块导航",
        code: "HM",
        codeTone: "amber",
        title: "Project Home · 项目主页",
        subtitle: "流动代码场与项目概览主页",
        rightText: "/",
        keywords: "home 主页 landing hm /",
        to: "/",
      },
      {
        id: "nav:console",
        group: "模块导航",
        code: "DK",
        codeTone: "amber",
        title: "Command Deck · 后台主控台",
        subtitle: "双市场行情带、交互主图与自选列表",
        rightText: "/console",
        keywords: "console deck 后台 主控台 dk /console",
        to: "/console",
      },
    ];
    const navItems: PaletteItem[] = [
      ...extraRoutes,
      ...ALL_NAV_ITEMS.map((item) => ({
        id: `nav:${item.id}`,
        group: "模块导航" as const,
        code: item.shortcut,
        codeTone: "amber" as const,
        title: `${item.code} · ${item.label}`,
        subtitle: item.description,
        rightText: item.path,
        keywords: `${item.code} ${item.shortcut} ${item.label} ${item.group} ${item.description} ${item.path}`.toLowerCase(),
        to: item.path,
      })),
    ];

    const equityItems: PaletteItem[] = (eqRes.data?.data?.items || []).map((eq) => ({
      id: `eq:${eq.symbol}`,
      group: "美股 & 港股自选 (34)",
      code: eq.symbol,
      codeTone: "cool",
      title: `${eq.symbol} · ${eq.name}`,
      subtitle: `${eq.groupLabel}${eq.note ? ` · ${eq.note}` : ""}`,
      rightText: `${formatPrice(eq.price, eq.currency)}  ${formatPct(eq.change1dPct)}`,
      rightTone: (eq.change1dPct ?? 0) >= 0 ? "positive" : "negative",
      keywords: `${eq.symbol} ${eq.name} ${eq.groupLabel} ${eq.note} ${eq.exchange} ${eq.currency} us hkex equity 美股 港股`.toLowerCase(),
      to: `/market-scan?tab=us&symbol=${encodeURIComponent(eq.symbol)}`,
    }));

    const cryptoItems: PaletteItem[] = (oppRes.data?.data?.coins || []).slice(0, 16).map((c) => ({
      id: `cr:${c.symbol}`,
      group: "加密标的 (Smart Money)",
      code: c.symbol,
      codeTone: "cool",
      title: `${c.symbol} · ${c.score ? `六维 ${c.score.total.toFixed(1)} (${c.score.direction.toUpperCase()})` : "衍生品监控"}`,
      subtitle: c.score?.verdict || "Smart Money 衍生品快照",
      rightText: `${formatPrice(c.price)}  ${formatPct(c.changeWindowPct)}`,
      rightTone: (c.changeWindowPct ?? 0) >= 0 ? "positive" : "negative",
      keywords: `${c.symbol} crypto 加密 ${c.score?.verdict || ""}`.toLowerCase(),
      to: `/market-scan?tab=crypto&symbol=${encodeURIComponent(c.symbol)}`,
    }));

    return [...navItems, ...equityItems, ...cryptoItems];
  }, [eqRes.data, oppRes.data]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) {
      return [
        ...allItems.filter((i) => i.group === "模块导航").slice(0, 8),
        ...allItems.filter((i) => i.group === "美股 & 港股自选 (34)").slice(0, 6),
        ...allItems.filter((i) => i.group === "加密标的 (Smart Money)").slice(0, 4),
      ];
    }
    const tokens = q.split(/\s+/).filter(Boolean);
    return allItems.filter((item) => tokens.every((tok) => item.keywords.includes(tok))).slice(0, 24);
  }, [allItems, query]);

  useEffect(() => {
    setActiveIndex(0);
  }, [query]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        setActiveIndex((idx) => (filtered.length ? (idx + 1) % filtered.length : 0));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setActiveIndex((idx) => (filtered.length ? (idx - 1 + filtered.length) % filtered.length : 0));
      } else if (e.key === "Enter" && filtered[activeIndex]) {
        e.preventDefault();
        navigate(filtered[activeIndex].to);
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, filtered, activeIndex, navigate, onClose]);

  if (!open) return null;

  const grouped: Array<{ label: PaletteItem["group"]; items: Array<{ item: PaletteItem; flatIndex: number }> }> = [];
  filtered.forEach((item, flatIndex) => {
    let bucket = grouped.find((g) => g.label === item.group);
    if (!bucket) {
      bucket = { label: item.group, items: [] };
      grouped.push(bucket);
    }
    bucket.items.push({ item, flatIndex });
  });

  return (
    <div className="cmd-backdrop" role="dialog" aria-modal="true" aria-label="全局命令与标的快搜" onClick={onClose}>
      <div className="cmd-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="cmd-input-row">
          <Search size={16} className="muted-text" />
          <input
            ref={inputRef}
            className="cmd-input"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="输入命令或代码：TT / ANT / SKHY / NVDA / BTC / Whales / Research…"
          />
          <kbd className="kbd-cap">ESC</kbd>
        </div>

        <div className="cmd-list">
          {grouped.length === 0 ? (
            <div style={{ padding: "28px 14px", textAlign: "center" }} className="muted-text">
              未匹配到 “{query}” 对应的模块或标的
            </div>
          ) : (
            grouped.map((g) => (
              <div key={g.label}>
                <div className="cmd-group-title">{g.label}</div>
                {g.items.map(({ item, flatIndex }) => (
                  <button
                    key={item.id}
                    type="button"
                    className={`cmd-item ${flatIndex === activeIndex ? "selected" : ""}`}
                    onMouseEnter={() => setActiveIndex(flatIndex)}
                    onClick={() => {
                      navigate(item.to);
                      onClose();
                    }}
                  >
                    <div className="cmd-item__left">
                      <span className={`cmd-item__code ${item.codeTone === "cool" ? "cool" : ""}`}>{item.code}</span>
                      <div style={{ minWidth: 0 }}>
                        <div style={{ fontWeight: 500, fontSize: 13 }}>{item.title}</div>
                        <div className="muted-text" style={{ fontSize: 11.5, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                          {item.subtitle}
                        </div>
                      </div>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
                      {item.rightText ? (
                        <span className={`mono ${item.rightTone || "muted-text"}`} style={{ fontSize: 11.5 }}>
                          {item.rightText}
                        </span>
                      ) : null}
                      <ArrowRight size={13} className="muted-text" />
                    </div>
                  </button>
                ))}
              </div>
            ))
          )}
        </div>

        <div className="cmd-foot">
          <span>
            <kbd className="kbd-cap">↑</kbd> <kbd className="kbd-cap">↓</kbd> 选择 · <kbd className="kbd-cap">↵</kbd> 直达
          </span>
          <span className="mono">SAM TRADER COMMAND · READ-ONLY</span>
        </div>
      </div>
    </div>
  );
}
