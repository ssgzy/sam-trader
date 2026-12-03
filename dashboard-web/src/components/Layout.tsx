import React, { useEffect, useState } from "react";
import { NavLink, useLocation } from "react-router-dom";
import { Menu, Moon, RefreshCw, Sun, X } from "lucide-react";
import { ALL_NAV_ITEMS, NAV_GROUPS } from "../navigation";
import { useApi } from "../lib/api";
import type { SmartMoneyEnvelope, SmartMoneyHealthData, SystemStatusPayload } from "../types/api";

export function Layout({ children }: { children: React.ReactNode }) {
  const location = useLocation();
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [theme, setTheme] = useState<"light" | "dark">(() => {
    const saved = window.localStorage.getItem("sam-theme");
    return saved === "dark" ? "dark" : "light";
  });

  const sys = useApi<SystemStatusPayload>("/api/system/status", 30000);
  const smHealth = useApi<SmartMoneyEnvelope<SmartMoneyHealthData>>("/api/smart-money/health", 30000);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    window.localStorage.setItem("sam-theme", theme);
    const meta = document.querySelector("meta[name='theme-color']");
    meta?.setAttribute("content", theme === "dark" ? "#080b0c" : "#f7f8f4");
  }, [theme]);

  useEffect(() => {
    setSidebarOpen(false);
    window.scrollTo({ top: 0, behavior: "instant" });
  }, [location.pathname]);

  const currentNav =
    ALL_NAV_ITEMS.find((item) => location.pathname === item.path) || ALL_NAV_ITEMS[0];

  const piOnline = Boolean(sys.data && sys.data.node.status === "online");
  const smHealthy = smHealth.data?.data?.overall === "healthy" && !smHealth.data.stale;
  const beaconTone = piOnline && smHealthy ? "" : piOnline || smHealthy ? "warn" : "error";

  const refreshAll = () => {
    sys.refresh();
    smHealth.refresh();
  };

  return (
    <div className="app-shell">
      <aside className={`sidebar ${sidebarOpen ? "open" : ""}`}>
        <div className="brand-row">
          <NavLink className="brand" to="/overview">
            <span className="brand-mark">S</span>
            <span>
              <strong>Sam Trader</strong>
              <small>INTELLIGENCE V2</small>
            </span>
          </NavLink>
          <button
            className="icon-button sidebar-close"
            onClick={() => setSidebarOpen(false)}
            aria-label="关闭导航"
          >
            <X size={18} />
          </button>
        </div>

        <nav className="sidebar-nav" aria-label="主导航">
          {NAV_GROUPS.map((group) => (
            <section className="nav-group" key={group.label}>
              <div className="nav-group__label">
                <span>{group.label}</span>
              </div>
              <div>
                {group.items.map((item) => (
                  <NavLink
                    key={item.id}
                    to={item.path}
                    className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}
                  >
                    <span className="nav-icon">{item.code}</span>
                    <span>{item.label}</span>
                    {item.badge ? (
                      <span className={`nav-badge ${item.badge.tone}`}>{item.badge.text}</span>
                    ) : null}
                  </NavLink>
                ))}
              </div>
            </section>
          ))}
        </nav>

        <div className="safety-lock">
          <div className="safety-lock__head">
            <span className="status-beacon" />
            <strong>DRY-RUN & READ-ONLY</strong>
          </div>
          <p>真实下单、交易所密钥与资金权限已物理隔离；网页端仅做情报研究与模拟复盘。</p>
          <span>HUMAN APPROVAL REQUIRED</span>
        </div>
      </aside>

      <div className="workspace">
        <header className="topbar">
          <div className="topbar__left">
            <button
              className="icon-button menu-button"
              onClick={() => setSidebarOpen(true)}
              aria-label="打开导航"
            >
              <Menu size={18} />
            </button>
            <div>
              <span className="breadcrumb">
                SAM TRADER / {currentNav.group} / {currentNav.label}
              </span>
              <h1>{currentNav.label}</h1>
            </div>
          </div>

          <div className="topbar__right">
            <div className="sync-indicator">
              <span className={`status-beacon ${beaconTone}`} />
              <div>
                <strong>
                  {piOnline ? `${sys.data?.node.name.toUpperCase()} ONLINE` : "PI CHECKING"} ·{" "}
                  {smHealthy ? "SM LIVE" : smHealth.data ? smHealth.data.sourceState.toUpperCase() : "SM CHECK"}
                </strong>
                <small>
                  {sys.updatedAt
                    ? `SYNC ${new Date(sys.updatedAt).toLocaleTimeString("zh-CN", { hour12: false })}`
                    : "CONNECTING…"}
                </small>
              </div>
            </div>
            <button className="theme-toggle" onClick={refreshAll} title="刷新全局状态">
              <RefreshCw size={13} />
              <span>SYNC</span>
            </button>
            <button
              className="theme-toggle"
              onClick={() => setTheme((prev) => (prev === "dark" ? "light" : "dark"))}
              aria-label="切换明暗主题"
            >
              {theme === "dark" ? <Sun size={13} /> : <Moon size={13} />}
              <span>{theme === "dark" ? "LIGHT" : "DARK"}</span>
            </button>
          </div>
        </header>

        <div className="mode-banner">
          <span>READ-ONLY / DRY-RUN</span>
          <p>
            Sam Trader × Smart Money V2 融合工作台：树莓派实时只读数据已接通，无实盘下单接口。
          </p>
          <span>PHASE 1 LIVE</span>
        </div>

        <main className="main-content">{children}</main>

        <footer className="app-footer">
          <span>Sam Trader V2 · Intelligence OS</span>
          <span>
            PI: {piOnline ? `HEALTH ${sys.data?.node.health}/100` : "CHECKING"} · SMART MONEY:{" "}
            {smHealth.data?.data ? `${smHealth.data.data.checks.length} CHECKS (${smHealth.data.data.overall.toUpperCase()})` : "CHECKING"}
          </span>
          <span>REACT + VITE · ZERO LIVE CAPITAL</span>
        </footer>
      </div>

      <div
        className={`mobile-scrim ${sidebarOpen ? "show" : ""}`}
        onClick={() => setSidebarOpen(false)}
      />
    </div>
  );
}
