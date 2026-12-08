import { useEffect, useState } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { Layout } from "./components/Layout";
import { CommandPalette } from "./components/CommandPalette";
import { useConsoleTheme } from "./lib/theme";
import { LandingPage } from "./pages/LandingPage";
import { HomePage } from "./pages/HomePage";
import { OverviewPage } from "./pages/OverviewPage";
import { TimetablePage } from "./pages/TimetablePage";
import { TradeAgentPage } from "./pages/TradeAgentPage";
import { HermesHubPage } from "./pages/HermesHubPage";
import { MarketScanPage } from "./pages/MarketScanPage";
import { WhaleWatchPage } from "./pages/WhaleWatchPage";
import { TapePoolPage } from "./pages/TapePoolPage";
import { CopyTradersPage } from "./pages/CopyTradersPage";
import { IntelPage } from "./pages/IntelPage";
import { ResearchPage } from "./pages/ResearchPage";
import { StrategiesSignalsPage } from "./pages/StrategiesSignalsPage";
import { CalibrationPage } from "./pages/CalibrationPage";
import { PaperPortfolioPage } from "./pages/PaperPortfolioPage";
import { RiskCenterPage } from "./pages/RiskCenterPage";
import { SystemOpsPage } from "./pages/SystemOpsPage";

function AppRoutes() {
  const [theme, toggleTheme] = useConsoleTheme();
  const [cmdOpen, setCmdOpen] = useState(false);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setCmdOpen((v) => !v);
      } else if (
        e.key === "/" &&
        !cmdOpen &&
        !(e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement || e.target instanceof HTMLSelectElement)
      ) {
        e.preventDefault();
        setCmdOpen(true);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [cmdOpen]);

  const wrapWorkspace = (node: React.ReactNode) => (
    <Layout theme={theme} onToggleTheme={toggleTheme} onOpenCommand={() => setCmdOpen(true)}>
      {node}
    </Layout>
  );

  return (
    <>
      <Routes>
        <Route
          path="/"
          element={
            <LandingPage
              theme={theme}
              onToggleTheme={toggleTheme}
              onOpenCommand={() => setCmdOpen(true)}
            />
          }
        />
        <Route
          path="/console"
          element={
            <HomePage
              theme={theme}
              onToggleTheme={toggleTheme}
              onOpenCommand={() => setCmdOpen(true)}
            />
          }
        />
        <Route path="/overview" element={wrapWorkspace(<OverviewPage />)} />
        <Route path="/timetable" element={wrapWorkspace(<TimetablePage />)} />
        <Route path="/agent" element={wrapWorkspace(<TradeAgentPage />)} />
        <Route path="/hermes" element={wrapWorkspace(<HermesHubPage />)} />
        <Route path="/market-scan" element={wrapWorkspace(<MarketScanPage />)} />
        <Route path="/whales" element={wrapWorkspace(<WhaleWatchPage />)} />
        <Route path="/tape-pool" element={wrapWorkspace(<TapePoolPage />)} />
        <Route path="/copy-traders" element={wrapWorkspace(<CopyTradersPage />)} />
        <Route path="/intel" element={wrapWorkspace(<IntelPage />)} />
        <Route path="/research" element={wrapWorkspace(<ResearchPage />)} />
        <Route path="/strategies" element={wrapWorkspace(<StrategiesSignalsPage />)} />
        <Route path="/calibration" element={wrapWorkspace(<CalibrationPage />)} />
        <Route path="/portfolio" element={wrapWorkspace(<PaperPortfolioPage />)} />
        <Route path="/risk" element={wrapWorkspace(<RiskCenterPage />)} />
        <Route path="/system" element={wrapWorkspace(<SystemOpsPage />)} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
      <CommandPalette open={cmdOpen} onClose={() => setCmdOpen(false)} />
    </>
  );
}

export function App() {
  return (
    <BrowserRouter>
      <AppRoutes />
    </BrowserRouter>
  );
}
