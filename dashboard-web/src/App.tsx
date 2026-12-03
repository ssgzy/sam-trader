import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { Layout } from "./components/Layout";
import { OverviewPage } from "./pages/OverviewPage";
import { TimetablePage } from "./pages/TimetablePage";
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

export function App() {
  return (
    <BrowserRouter>
      <Layout>
        <Routes>
          <Route path="/" element={<Navigate to="/overview" replace />} />
          <Route path="/overview" element={<OverviewPage />} />
          <Route path="/timetable" element={<TimetablePage />} />
          <Route path="/market-scan" element={<MarketScanPage />} />
          <Route path="/whales" element={<WhaleWatchPage />} />
          <Route path="/tape-pool" element={<TapePoolPage />} />
          <Route path="/copy-traders" element={<CopyTradersPage />} />
          <Route path="/intel" element={<IntelPage />} />
          <Route path="/research" element={<ResearchPage />} />
          <Route path="/strategies" element={<StrategiesSignalsPage />} />
          <Route path="/calibration" element={<CalibrationPage />} />
          <Route path="/portfolio" element={<PaperPortfolioPage />} />
          <Route path="/risk" element={<RiskCenterPage />} />
          <Route path="/system" element={<SystemOpsPage />} />
          <Route path="*" element={<Navigate to="/overview" replace />} />
        </Routes>
      </Layout>
    </BrowserRouter>
  );
}
