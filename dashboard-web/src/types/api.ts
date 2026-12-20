export interface SafetyEnvelope {
  dryRun: boolean;
  liveTradingEnabled?: boolean;
  liveTrading?: boolean;
  autoExecutionEnabled?: boolean;
  autoExecution?: boolean;
  humanApprovalRequired: boolean;
  orderEndpointsExposed: boolean;
}

export interface SmartMoneyEnvelope<T> {
  schemaVersion: "smartmoney.v1";
  sourceState: "live" | "partial" | "stale" | "unavailable";
  asOf: string | null;
  generatedAt: string;
  stale: boolean;
  freshness: {
    ageSeconds: number;
    maxAgeSeconds: number;
    state: string;
  };
  actionable: false;
  safety: SafetyEnvelope;
  data: T;
}

export interface SystemStatusPayload {
  updatedAt: string;
  source: string;
  node: { name: string; status: string; uptime: string; health: number };
  hardware: Array<{ label: string; value: string; detail: string; level: number }>;
  services: Array<{ name: string; status: string; version: string }>;
  data: Array<{ name: string; updated: string; integrity: number }>;
  docker: {
    version: string;
    status: string;
    containers: Record<string, { state: string; status: string; image: string }>;
  };
  safety: SafetyEnvelope;
}

export interface StrategyStatusPayload {
  updatedAt: string;
  source: string;
  name: string;
  version: string;
  mode: string;
  state: string;
  timeframe: string;
  universe: string[];
  metrics: {
    return: number;
    sharpe: number;
    maxDrawdown: number;
    winRate: number;
    trades: number;
    profitFactor: number;
  };
  signals: Array<{ time: string; pair: string; signal: string; confidence: number | null; reason: string }>;
  openTrades: Array<{ id: number; pair: string; isOpen: boolean; profitPercent: number; openedAt: string }>;
  safety: SafetyEnvelope;
}

export interface MarketOverviewPayload {
  updatedAt: string;
  source: string;
  timeframe: string;
  regime: string;
  assets: Array<{
    symbol: string;
    pair: string;
    price: number;
    change24h: number;
    volatility: number;
    trend: string;
    spark: number[];
  }>;
  sentiment: Array<{ market: string; score: number; label: string; change: string }>;
  scan: Array<{ symbol: string; signal: string; score: number; timeframe: string; state: string }>;
  safety: SafetyEnvelope;
}

export interface ResearchEnvelope<T> {
  schemaVersion: "research.v1";
  sourceState: "live" | "partial" | "unavailable";
  asOf: string | null;
  generatedAt: string;
  stale: boolean;
  freshness: { state: string; ageSeconds: number; maxAgeSeconds: number };
  provenance: Array<{
    source: string;
    dataset: string;
    state: string;
    observedAt: string | null;
    lastSuccessAt: string | null;
    lastEventAt: string | null;
    freshnessSeconds: number | null;
    errorCount: number;
  }>;
  missingSources: string[];
  actionable: false;
  safety: SafetyEnvelope;
  data: T;
}

export interface ResearchStatusData {
  service: string;
  snapshotId: string;
  snapshotCreatedAt: string;
  rowCounts: Record<string, number>;
  coverage: {
    state: string;
    marketMetrics: { state: string; observedMetrics: string[]; missingMetrics: string[] };
    implementedNow: string[];
    notYetImplemented: string[];
  };
}

export interface ResearchInstrument {
  instrumentId: string;
  symbol: string;
  name: string;
  assetClass: string;
  exchange: string;
  currency: string;
  active: boolean;
  source: string;
}

export interface ResearchBar {
  barId: string;
  symbol: string;
  interval: string;
  openTime: string;
  closeTime: string;
  currency: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  source: string;
}

export interface ResearchMetric {
  metricId: string;
  symbol: string;
  metricTime: string;
  metricName: string;
  value: number;
  unit: string;
  source: string;
}

export interface ResearchHistoricalCase {
  caseId: string;
  eventId: string;
  symbol: string;
  eventType: string | null;
  anchorTime: string;
  horizonDays: number;
  outcomeTime: string;
  returnPct: number;
  maxDrawdownPct: number;
  source: string;
}

export interface ResearchFundamentalItem {
  fundamentalId: string;
  symbol: string;
  periodStart: string | null;
  periodEnd: string;
  filedAt: string;
  fiscalYear: number;
  fiscalQuarter: number | null;
  metricName: string;
  value: number;
  unit: string;
  currency: string | null;
  source: string;
}

export interface EventStudyRef {
  category: string;
  categoryLabel: string;
  sampleCount: number;
  ret1hAvgPct: number | null;
  ret4hAvgPct: number | null;
  ret24hAvgPct: number | null;
  ret7dAvgPct: number | null;
  winRate24hPct: number | null;
  mfe24hAvgPct: number | null;
  mae24hAvgPct: number | null;
  volAmpRatio: number | null;
  medianPeakHours: number | null;
  isCalibrated: boolean;
  realized24hPct: number | null;
  realized7dPct: number | null;
}

export interface IntelEvent {
  eventId: string;
  source: string;
  sourceName: string;
  studyCategory?: string;
  swimlane: "macro" | "us_equity" | "whale" | "intel" | "signal";
  market: "crypto" | "us_equity" | "hk_equity" | "macro";
  symbols: string[];
  title: string;
  summary?: string;
  url?: string;
  occurredAt: string | null;
  occurredTs: number | null;
  isScheduled: boolean;
  direction: "bullish" | "bearish" | "neutral" | "volatility";
  severity: "low" | "medium" | "high" | "critical";
  impactWindow: {
    leadMinutes: number;
    decayMinutes: number;
    source: string;
  };
  eventStudyRef?: EventStudyRef;
}

export interface SmartMoneyHealthData {
  overall: "healthy" | "warning" | "error";
  errorCount: number;
  warningCount: number;
  cronCount: number;
  quietActive: boolean;
  quietUntil: string | null;
  totalDbMb: number;
  databases: Array<{ name: string; sizeMb: number; exists: boolean }>;
  checks: Array<{ key: string; label: string; status: "healthy" | "warning" | "error"; detail: string; ageSeconds: number | null }>;
}

export interface CoinOpportunity {
  symbol: string;
  isCore: boolean;
  price: number | null;
  changeWindowPct: number | null;
  spark: number[];
  derivatives: {
    ts: number;
    time: string;
    symbol: string;
    price: number;
    oiUsd: number;
    liqLongUsd: number;
    liqShortUsd: number;
    cvdBuyUsd: number;
    cvdSellUsd: number;
    cvdDeltaUsd: number;
    fundingBinance: number;
    fundingOkx: number;
  } | null;
  score: {
    ts: number;
    time: string;
    coin: string;
    direction: string;
    total: number;
    verdict: string;
    parts: Record<string, number>;
    price: number | null;
    regimePct: number | null;
    isRangeRegime: boolean;
    why: string[];
  } | null;
  recentHuntPush: Array<{ key: string; pushedAt: string }>;
}

export interface OnlineGroupStat {
  count: number;
  winCount: number;
  lossCount: number;
  openCount: number;
  winRatePct: number | null;
  avgRetPct: number | null;
  netEvPct: number | null;
  medianRetPct: number | null;
}

export interface OnlineEvalBucket extends OnlineGroupStat {
  key: string;
  label: string;
  minScore: number;
  maxScore: number;
}

export interface OnlineDimIc {
  dimension: string;
  weight: number;
  backtestIc: number | null;
  onlineIc: number | null;
  sampleCount: number;
  nonZeroCount: number;
  meanScore: number;
  avgRetWhenActivePct: number | null;
  avgRetWhenZeroPct: number | null;
  statusNote: string;
}

export interface OnlineCumPoint {
  ts: number;
  time: string | null;
  count: number;
  cumCount: number;
  periodAvgRetPct: number;
  cumAvgNetEvPct: number;
  cumWinRatePct: number;
  top70CumNetEvPct: number | null;
}

export interface ScoreInversionNegativeDim {
  dimension: string;
  trainIc: number | null;
  oosIc: number | null;
  fullIc: number | null;
  v1Weight: number;
  v2Weight: number;
}

export interface ScoreInversionAlert {
  active: boolean;
  severity: string;
  v1Gte70Count: number;
  v1Gte70WinRatePct: number | null;
  v1Gte70NetEvPct: number | null;
  v1Lt60Count: number;
  v1Lt60WinRatePct: number | null;
  v1Lt60NetEvPct: number | null;
  v1SpreadPct: number | null;
  v2Gte70Count: number;
  v2Gte70WinRatePct: number | null;
  v2Gte70NetEvPct: number | null;
  v2Lt60Count: number;
  v2Lt60WinRatePct: number | null;
  v2Lt60NetEvPct: number | null;
  v2SpreadPct: number | null;
  v2InversionResolved: boolean;
  oosV2Gte70NetEvPct: number | null;
  oosV2Lt60NetEvPct: number | null;
  oosV2SpreadPct: number | null;
  negativeIcDimensions: ScoreInversionNegativeDim[];
  message: string;
}

export interface V2CalibrationDimension {
  dimension: string;
  v1Weight: number;
  v2Weight: number;
  weightDelta: number;
  trainIc: number | null;
  oosIc: number | null;
  purgedOosIc: number | null;
  fullIc: number | null;
  action: string;
  reason: string;
}

export interface V2CalibrationMetricSet {
  trainIc: number | null;
  oosIc: number | null;
  purgedOosIc: number | null;
  fullIc: number | null;
  trainBuckets: OnlineEvalBucket[];
  oosBuckets: OnlineEvalBucket[];
  purgedOosBuckets: OnlineEvalBucket[];
  fullBuckets: OnlineEvalBucket[];
}

export interface V2RrGateDiagnostic {
  cappedCount: number;
  cappedWinRatePct: number | null;
  cappedAvgRetPct: number | null;
  cappedNetEvPct: number | null;
  uncappedCount: number;
  uncappedWinRatePct: number | null;
  uncappedAvgRetPct: number | null;
  uncappedNetEvPct: number | null;
  note: string;
}

export interface V2CalibrationData {
  available: boolean;
  version: string;
  shadowOnly: boolean;
  liveScorePyModified: boolean;
  roundTripFeePct: number;
  split: {
    method: string;
    trainRatio: number;
    totalEvaluated: number;
    trainCount: number;
    oosCount: number;
    embargoHours: number;
    purgedOosCount: number;
    cutoffTs: number | null;
    cutoffAt: string | null;
    trainStartAt: string | null;
    trainEndAt: string | null;
    oosStartAt: string | null;
    oosEndAt: string | null;
    sameTimestampSplitFallback: boolean;
    zeroLookahead: boolean;
  } | null;
  weightFitting: {
    minIcThreshold: number;
    maxDimensionWeight: number;
    sumWeights: number;
    fallbackToV1: boolean;
    v1Weights: Record<string, number>;
    v2Weights: Record<string, number>;
    dimensions: V2CalibrationDimension[];
  } | null;
  metrics: {
    v1: V2CalibrationMetricSet;
    v2: V2CalibrationMetricSet;
    deltas: {
      trainIcDelta: number | null;
      oosIcDelta: number | null;
      purgedOosIcDelta: number | null;
      fullIcDelta: number | null;
      oosGte70NetEvDeltaPct: number | null;
      fullGte70NetEvDeltaPct: number | null;
    };
  } | null;
  inversionAlert: ScoreInversionAlert | null;
  rrGateDiagnostic: V2RrGateDiagnostic | null;
  methodologyNote?: string;
}

export interface CalibrationData {
  available: boolean;
  weights: Record<
    string,
    {
      weight: number;
      ic: number | null;
      note: string;
      onlineIc?: number | null;
      onlineSampleCount?: number;
      onlineNonZeroCount?: number;
    }
  >;
  baseline: {
    windowDays: number;
    coins: string[];
    roundTripFeePct: number;
    unfilteredWinRatePct: number;
    unfilteredRawEvPct: number;
    unfilteredNetEvPct: number;
    topQuintileNetEvPct: number;
    bottomQuintileNetEvPct: number;
    rrGateMin: number;
    rrGateCapScore: number;
    pushThreshold: number;
  };
  scoreLogCount: number;
  scoreEvalCount: number;
  maturedPendingCount?: number;
  marketHourlyRows?: number;
  histogram: { lt60: number; "60_69": number; "70_84": number; gte85: number };
  onlineSummary?: (OnlineGroupStat & {
    totalEvaluated: number;
    earliestEvalAt: string | null;
    latestEvalAt: string | null;
  }) | null;
  onlineBuckets?: OnlineEvalBucket[];
  byDirection?: Array<OnlineGroupStat & { direction: "long" | "short" }>;
  byCoin?: Array<OnlineGroupStat & { coin: string }>;
  dimensionOnlineIc?: OnlineDimIc[];
  cumulativeCurve?: OnlineCumPoint[];
  inversionAlert?: ScoreInversionAlert | null;
  v2Calibration?: V2CalibrationData | null;
}

export interface OpportunitiesData {
  available: boolean;
  coreCoins: string[];
  coins: CoinOpportunity[];
  hourlySeries: Record<string, Array<{
    ts: number;
    time: string;
    price: number;
    oiUsd: number;
    cvdDeltaUsd: number;
    liqLongUsd: number;
    liqShortUsd: number;
    fundingBinance: number;
  }>>;
  recentScoreLog: Array<{
    ts: number;
    time: string;
    coin: string;
    direction: string;
    total: number;
    verdict: string;
    parts: Record<string, number>;
    price: number;
    regimePct: number | null;
    isRangeRegime: boolean;
    why: string[];
  }>;
  activeHuntAlerts: Array<{ key: string; pushedAt: string; ts: number }>;
  calibration: CalibrationData;
}

export interface WhalesData {
  available: boolean;
  summary?: {
    totalCount: number;
    activeCount: number;
    wakeCount: number;
    silentCount: number;
    recentActive7dCount: number;
    categoryCounts: Record<string, number>;
  };
  whales: Array<{
    alias: string;
    address: string;
    shortAddress: string;
    role: string;
    category?: string;
    tags?: string[];
    xHandle?: string | null;
    source?: string | null;
    mode: string;
    activityStatus?: "active" | "recent" | "dormant" | "archived";
    note: string;
    everyMin: number;
    suppressMin: number;
    minDeltaUsd: number;
    updatedAt: string | null;
    updatedTs: number | null;
    lastFillAt?: string | null;
    lastFillTs?: number | null;
    checkedAt?: string | null;
    accountValueUsd: number;
    positionCount: number;
    longNotionalUsd: number;
    shortNotionalUsd: number;
    netNotionalUsd: number;
    totalUnrealizedPnlUsd: number;
    positions: Array<{
      coin: string;
      side: "long" | "short";
      size: number;
      notionalUsd: number;
      entryPrice: number;
      unrealizedPnlUsd: number;
      leverage: number;
      liqPrice: number | null;
      roePct: number;
    }>;
  }>;
  consensus: Array<{
    coin: string;
    longCount: number;
    shortCount: number;
    longNotionalUsd: number;
    shortNotionalUsd: number;
    netNotionalUsd: number;
    bias: "long" | "short" | "mixed";
    whales: Array<{ alias: string; side: string; notionalUsd: number; role: string; category?: string }>;
  }>;
  recentFills: Array<{
    tid: number;
    alias: string;
    address: string;
    category?: string;
    ts: number;
    time: string;
    coin: string;
    dir: string;
    size: number;
    price: number;
    notionalUsd: number;
    realizedPnlUsd: number;
    feeUsd: number;
  }>;
  recentLedger: Array<{
    hash: string;
    alias: string;
    ts: number;
    time: string;
    kind: string;
    usd: number;
    token: string;
    dest: string;
  }>;
}

export interface TapePoolData {
  available: boolean;
  stats: {
    tradeCount: number;
    totalVolumeUsd: number;
    flowCount: number;
    seenAddresses: number;
    reportedCount: number;
    lastTradeAt: string | null;
    lastTradeTs: number | null;
    kv: Record<string, string>;
  };
  byCoin: Array<{ coin: string; trades24h: number; volume24hUsd: number; maxTrade24hUsd: number }>;
  whaleFlow: Array<{
    id: number;
    ts: number;
    time: string;
    coin: string;
    price: number;
    size: number;
    notionalUsd: number;
    whaleAlias: string;
    side: string;
    counterparty: string;
    counterpartyShort: string;
  }>;
  topAddresses: Array<{
    address: string;
    shortAddress: string;
    notionalUsd: number;
    tradeCount: number;
    buyRatioPct: number;
    coins: string[];
    maxNotionalUsd: number;
    firstSeenAt: string | null;
    lastSeenAt: string | null;
    activeSpanHours: number;
    reported: boolean;
    reportedAt: string | null;
  }>;
  reportedCandidates: Array<{ address: string; shortAddress: string; reportedAt: string | null; ts: number | null }>;
}

export interface BinancePositionItem {
  symbol: string;
  positionSide: "long" | "short";
  positionAmount: number;
  entryPrice: number;
  markPrice: number;
  unrealizedProfitUsd: number;
  leverage: number;
  notionalUsd: number;
  collateralUsd: number;
  isolated: boolean;
  roePct: number | null;
}

export interface BinanceTraderItem {
  portfolioId?: string;
  alias?: string;
  nickname: string;
  badge: string;
  note?: string;
  category?: string;
  tags?: string[];
  url?: string;
  mode?: string;
  isPrimary?: boolean;
  status?: string;
  updatedAt: string | null;
  updatedTs?: number | null;
  lastTradeAt?: string | null;
  lastTradeTs?: number | null;
  aumUsd: number;
  copyAumUsd: number;
  marginUsd: number;
  copierPnlTotalUsd: number;
  slotsNow: number;
  slotsMax: number;
  totalCopy: number;
  positionShow: boolean;
  sharpe: number;
  perf7: { roi?: number; pnl?: number; mdd?: number; winRate?: number; totalOrder?: number };
  perf30: { roi?: number; pnl?: number; mdd?: number; winRate?: number; totalOrder?: number };
  alloc?: Record<string, number>;
  positionCount?: number;
  positions?: BinancePositionItem[];
  aumSpark: number[];
}

export interface TradersData {
  available: boolean;
  summary?: {
    binanceCount: number;
    okxCount: number;
    binanceWithPositions: number;
    okxWithPositions: number;
    totalTrackedTraders: number;
    recentClosesCount: number;
  };
  binanceLead: BinanceTraderItem | null;
  binanceTraders?: BinanceTraderItem[];
  okxTraders: Array<{
    code: string;
    alias: string;
    note: string;
    category?: string;
    tags?: string[];
    mode?: string;
    url?: string;
    updatedAt: string | null;
    positionCount: number;
    totalMarginUsd: number;
    totalUplUsd: number;
    positions: Array<{
      instId: string;
      posSide: string;
      leverage: number;
      marginUsd: number;
      openAvgPx: number;
      markPx: number;
      uplUsd: number;
      uplRatioPct: number;
      openTime: string | null;
    }>;
  }>;
  recentCloses: Array<{
    id: string;
    alias: string;
    code: string;
    instId: string;
    closeTime: string | null;
    pnlUsd: number;
    pnlRatioPct: number;
  }>;
  posts: Array<{ id: string; postedAt: string | null; text: string; url: string }>;
}

export interface NewsProviderAdapterStatus {
  provider: string;
  displayName: string;
  tier: "public" | "commercial";
  envKeyName: string;
  configured: boolean;
  active: boolean;
  status: "active" | "awaiting_key" | "degraded" | "error";
  lastRunAt: string | null;
  lastSuccessAt: string | null;
  itemsFetched: number;
  errorMessage: string;
}

export interface IntelData {
  available: boolean;
  commercialFeedStatus: {
    connected: boolean;
    publicFeedActive?: boolean;
    phase: string;
    activePublicAdapters?: string[];
    activeCommercialAdapters?: string[];
    supportedAdapters: string[];
    adapters?: NewsProviderAdapterStatus[];
    secretEnvPath?: string;
    note: string;
  };
  summary: {
    totalItems: number;
    urgentItems: number;
    activeSources: number;
    publicNewsItems?: number;
    viralTraderItems?: number;
    latestAt: string | null;
  };
  sources: Array<{
    source: string;
    channel: string;
    category?: string;
    tags?: string[];
    count: number;
    latestTs: number | null;
    latestAt: string | null;
  }>;
  items: Array<{
    id: string;
    channel: string;
    sourceCategory?: string;
    sourceTags?: string[];
    provider?: string;
    category?: string;
    market?: string;
    sentiment?: string;
    severity?: string;
    source: string;
    handle: string;
    ts: number | null;
    time: string | null;
    text: string;
    url: string;
    urgent: boolean;
    urgentMatches: string[];
    symbols: string[];
    tradeGate: { trade: boolean; confidence: number; reason: string } | null;
  }>;
}

export interface EventStudyHorizonStat {
  n: number;
  avgRetPct: number | null;
  medRetPct: number | null;
  winRatePct: number | null;
}

export interface EventStudyCategoryStat {
  category: string;
  label: string;
  swimlane: string;
  sampleCount: number;
  horizons: {
    "1h": EventStudyHorizonStat;
    "4h": EventStudyHorizonStat;
    "24h": EventStudyHorizonStat;
    "7d": EventStudyHorizonStat;
  };
  mfe24hAvgPct: number | null;
  mae24hAvgPct: number | null;
  mfe7dAvgPct: number | null;
  mae7dAvgPct: number | null;
  volAmpRatio: number | null;
  medianPeakHours: number | null;
  calibratedLeadMinutes: number;
  calibratedDecayMinutes: number;
  isCalibrated: boolean;
}

export interface EventStudyOutcomeItem {
  eventId: string;
  category: string;
  categoryLabel: string;
  swimlane: string;
  source: string;
  title: string;
  symbol: string;
  market: string;
  eventAt: string;
  eventTs: number;
  direction: number;
  severity: string;
  anchorPrice: number;
  resolution: string;
  ret1hPct: number | null;
  ret4hPct: number | null;
  ret24hPct: number | null;
  ret7dPct: number | null;
  mfe24hPct: number | null;
  mae24hPct: number | null;
  mfe7dPct: number | null;
  mae7dPct: number | null;
  volAmpRatio: number | null;
  peakHours: number | null;
}

export interface EventStudyData {
  available: boolean;
  asOf: string | null;
  summary: {
    eventsScanned: number;
    outcomesComputed: number;
    calibratedCategories: number;
    totalCategories: number;
    phase4LastEmitDate?: string | null;
    phase4LastBatch?: string | null;
  };
  categories: EventStudyCategoryStat[];
  recentOutcomes: EventStudyOutcomeItem[];
}

export interface DryRunPortfolioData {
  available: boolean;
  mode: string;
  strategy: string;
  exchange: string;
  stakeCurrency: string;
  startingBalance: number;
  currentEquity: number;
  realizedPnl: number;
  realizedReturnPct: number;
  maxDrawdownPct: number;
  closedTrades: number;
  openTradesCount: number;
  winRatePct: number;
  openTrades: Array<{
    id: number;
    pair: string;
    amount: number;
    stakeAmount: number;
    openRate: number;
    openDate: string;
    enterTag: string;
  }>;
  trades: Array<{
    id: number;
    pair: string;
    isOpen: boolean;
    amount: number;
    stakeAmount: number;
    openRate: number;
    closeRate: number | null;
    profitPct: number;
    profitAbs: number;
    openDate: string;
    closeDate: string | null;
    enterTag: string;
    exitReason: string;
    strategy: string;
  }>;
  equityCurve: Array<{ time: string; equity: number; pnl: number; pair?: string }>;
}

export interface EquityEarningsRef {
  symbol: string;
  reportDate: string;
  session: string;
  companyName: string;
  epsForecast: string;
  marketCapUsd: number | null;
  isWatchlist: boolean;
  daysAway: number;
}

export interface SecFundamentalMetricPoint {
  value: number;
  unit: string;
  currency: string | null;
  periodEnd: string;
  periodStart: string | null;
  fiscalYear: number;
  fiscalQuarter: number | null;
  form: string;
  filedDate: string;
  filedAt: string;
  filedTs: number;
  accessionNumber: string;
}

export interface SecFundamentalPeriod {
  periodEnd: string;
  form: string;
  fiscalYear: number;
  fiscalQuarter: number | null;
  filedDate: string;
  filedAt: string;
  filedTs: number;
  metrics: Record<string, number>;
}

export interface SecSymbolFundamentals {
  symbol?: string;
  cik?: string;
  companyName?: string;
  filingsCount: number;
  fundamentalsCount: number;
  latestFilingAt: string | null;
  latestPeriodEnd: string | null;
  latest: Record<string, SecFundamentalMetricPoint>;
  recentPeriods?: SecFundamentalPeriod[];
}

export interface SecFilingItem {
  accessionNumber: string;
  symbol: string;
  cik: string;
  companyName: string;
  form: string;
  filingDate: string;
  acceptanceAt: string | null;
  acceptedTs: number | null;
  reportDate: string | null;
  items: string;
  eventType: string;
  importance: string;
  title: string;
  url: string;
}

export interface SecEdgarSummary {
  totalFilings: number;
  totalFundamentals: number;
  syncedSymbols: number;
  okSymbols: number;
  formCounts: Record<string, number>;
  latestFilingAt: string | null;
  phase4LastEmitDate?: string | null;
  phase4LastBatch?: string | null;
}

export interface SecSyncStateItem {
  symbol: string;
  cik: string;
  companyName: string;
  status: string;
  filingsCount: number;
  fundamentalsCount: number;
  latestFilingAt: string | null;
  latestPeriodEnd: string | null;
  errorMessage: string;
  updatedAt: string | null;
}

export interface SecEdgarData {
  available: boolean;
  updatedAt: string | null;
  summary: SecEdgarSummary;
  filings: SecFilingItem[];
  fundamentalsBySymbol: Record<string, SecSymbolFundamentals>;
  syncState?: SecSyncStateItem[];
}

export interface HkexAnnouncement {
  id: string;
  symbol: string;
  companyName: string;
  title: string;
  summary: string;
  url: string;
  publishedTs: number | null;
  publishedAt: string | null;
  eventType: string;
  sentiment: string;
  importance: string;
  source: string;
}

export interface HkexSummary {
  count: number;
  advancing: number;
  declining: number;
  avg1dPct: number | null;
  announcementsCount?: number;
  anchors?: EquityItem[];
}

export interface EquityItem {
  symbol: string;
  name: string;
  group: string;
  groupLabel: string;
  market?: "us_equity" | "hk_equity";
  note: string;
  exchange: string;
  currency: string;
  price: number;
  change1dPct: number | null;
  change5dPct: number | null;
  change20dPct: number | null;
  rsi14: number | null;
  sma20: number | null;
  sma50: number | null;
  volatility20dPct: number | null;
  volumeRatio20d: number | null;
  rsVsSpy20dPct: number | null;
  corrBtc30d: number | null;
  barCount: number;
  asOfDate: string;
  spark: number[];
  nextEarnings: EquityEarningsRef | null;
  secFundamentals?: SecSymbolFundamentals | null;
}

export interface EquityGroup {
  id: string;
  label: string;
  count: number;
  advancing: number;
  declining: number;
  avg1dPct: number | null;
  avg20dPct: number | null;
  topSymbol: string | null;
}

export interface EquitySeries {
  bars: Array<{
    date: string;
    open: number;
    high: number;
    low: number;
    close: number;
    volume: number;
    sma20: number | null;
    sma50: number | null;
  }>;
  comparison: {
    dates: string[];
    symbolPct: Array<number | null>;
    spyPct: Array<number | null>;
    btcPct: Array<number | null>;
  };
}

export interface EquitiesData {
  available: boolean;
  updatedAt: string | null;
  groups: EquityGroup[];
  items: EquityItem[];
  seriesBySymbol: Record<string, EquitySeries>;
  upcomingEarnings: EquityEarningsRef[];
  hkexSummary?: HkexSummary | null;
  hkexAnnouncements?: HkexAnnouncement[];
  secEdgar?: {
    available: boolean;
    updatedAt: string | null;
    summary: SecEdgarSummary;
    recentFilings: SecFilingItem[];
  } | null;
}

export interface UpcomingHighlight {
  eventId: string;
  title: string;
  category: string;
  swimlane: string;
  severity: string;
  occurredAt: string;
  hoursAway: number;
  symbols: string[];
  summary: string;
}

export interface TimetableBounds {
  minTs: number;
  maxTs: number;
  earliestEventTs: number;
  latestEventTs: number;
  hourlyFromTs: number | null;
  dailyFromTs: number | null;
}

export interface TimetableData {
  available: boolean;
  nowTs: number;
  nowIso: string;
  bounds?: TimetableBounds;
  events: IntelEvent[];
  priceOverlay: Record<string, Array<[number, number]>>;
  priceOverlayDaily?: Record<string, Array<[number, number]>>;
  upcomingHighlights: UpcomingHighlight[];
  calibratedEventsCount?: number;
}

export interface SmartMoneyOverviewData {
  healthSummary: {
    overall: "healthy" | "warning" | "error";
    errorCount: number;
    warningCount: number;
    totalDbMb: number;
    quietActive: boolean;
  };
  topOpportunities: CoinOpportunity[];
  whaleSummary: {
    totalWhales?: number;
    activeWhales: number;
    active7dWhales?: number;
    famousWhales?: number;
    totalAccountValueUsd: number;
    topConsensus: WhalesData["consensus"];
  };
  traderSummary?: {
    binanceCount: number;
    okxCount: number;
    binanceWithPositions?: number;
    okxWithPositions: number;
    totalTrackedTraders?: number;
    recentClosesCount?: number;
  };
  intelSummary: IntelData["summary"];
  dryrunSummary: {
    currentEquity: number | null;
    realizedPnl: number | null;
    closedTrades: number | null;
    openTradesCount: number | null;
  };
  usEquitySummary?: {
    available: boolean;
    count: number;
    advancing: number;
    declining: number;
    anchors: EquityItem[];
    upcomingMacro: UpcomingHighlight[];
    hkexSummary?: HkexSummary | null;
    secSummary?: SecEdgarSummary | null;
  };
  timeline: IntelEvent[];
}

export interface AgentEnvelope<T> {
  schemaVersion: "agent.v1";
  generatedAt: string;
  actionable: false;
  safety: SafetyEnvelope;
  data: T;
}

export interface AgentStatusData {
  deepseekConfigured: boolean;
  deepseekBaseUrl: string;
  supportedModels: Array<"deepseek-v4-pro" | "deepseek-flash">;
  defaultModel: "deepseek-v4-pro" | "deepseek-flash";
  historyCount: number;
}

export interface EventStudyAgentCatalyst {
  eventId: string;
  title: string;
  swimlane: string;
  severity: string;
  timing: "upcoming" | "recent";
  hoursAway: number;
  occurredAt: string | null;
  matchScope: "symbol" | "macro" | "macro_btc" | "macro_spy";
  category: string;
  categoryLabel: string;
  sampleCount: number;
  ret1hAvgPct: number | null;
  ret4hAvgPct: number | null;
  ret24hAvgPct: number | null;
  winRate24hPct: number | null;
  mfe24hAvgPct: number | null;
  mae24hAvgPct: number | null;
  volAmpRatio: number | null;
  isCalibrated: boolean;
}

export interface EventStudyAgentContext {
  available: boolean;
  asOf: string | null;
  eventsScanned: number;
  outcomesComputed: number;
  calibratedCategories: number;
  matchedCount: number;
  maxVolAmpRatio: number | null;
  matchedCatalysts: EventStudyAgentCatalyst[];
}

export interface CalibrationAgentDimIc {
  dimension: string;
  weight: number;
  backtestIc: number | null;
  onlineIc: number | null;
  sampleCount: number;
  nonZeroCount: number;
  statusNote: string;
}

export interface CalibrationAgentV2Summary {
  available: boolean;
  version?: string | null;
  shadowOnly?: boolean;
  split?: {
    method?: string | null;
    totalEvaluated?: number | null;
    trainCount?: number | null;
    oosCount?: number | null;
    purgedOosCount?: number | null;
    zeroLookahead?: boolean | null;
  } | null;
  v2Weights?: Record<string, number> | null;
  metricsSummary?: {
    v1TrainIc: number | null;
    v1OosIc: number | null;
    v1PurgedOosIc: number | null;
    v2TrainIc: number | null;
    v2OosIc: number | null;
    v2PurgedOosIc: number | null;
    deltas?: Record<string, number | null> | null;
  } | null;
  inversionAlert?: {
    active: boolean;
    severity?: string | null;
    v1SpreadPct: number | null;
    v2SpreadPct: number | null;
    oosV2SpreadPct: number | null;
    v2Gte70WinRatePct: number | null;
    v2Gte70NetEvPct: number | null;
    v2InversionResolved: boolean;
    message?: string | null;
  } | null;
  rrGateDiagnostic?: {
    cappedCount?: number | null;
    cappedWinRatePct: number | null;
    cappedNetEvPct: number | null;
    uncappedWinRatePct: number | null;
    uncappedNetEvPct: number | null;
    note?: string | null;
  } | null;
}

export interface CalibrationAgentContext {
  available: boolean;
  scoreEvalCount: number;
  scoreLogCount: number;
  onlineSummary: {
    count: number;
    winRatePct: number | null;
    avgRetPct: number | null;
    netEvPct: number | null;
    earliestEvalAt: string | null;
    latestEvalAt: string | null;
  } | null;
  onlineBuckets: Array<{
    key: string;
    label: string;
    count: number;
    winRatePct: number | null;
    avgRetPct: number | null;
    netEvPct: number | null;
    medianRetPct: number | null;
  }>;
  dimensionOnlineIc: CalibrationAgentDimIc[];
  positiveIcDimensions: CalibrationAgentDimIc[];
  negativeIcDimensions: CalibrationAgentDimIc[];
  symbolOnlineStats: {
    coin: string;
    count: number;
    winRatePct: number | null;
    avgRetPct: number | null;
    netEvPct: number | null;
  } | null;
  scoreInverted: boolean;
  scoreInversionWarning: string | null;
  hasV2Calibration: boolean;
  v2Calibration: CalibrationAgentV2Summary | null;
}

export interface PersonalJournalSymbolStats {
  symbol: string;
  totalTrades: number;
  openTrades: number;
  closedTrades: number;
  winCount: number;
  lossCount: number;
  winRatePct: number | null;
  avgRealizedR: number | null;
  totalRealizedR: number;
  realizedPnlUsd: number;
  lowRrCount: number;
  lowRrLossCount: number;
}

export interface PersonalJournalLesson {
  tradeId: string;
  symbol: string;
  side: string;
  status: string;
  exitReason: string | null;
  rrRatio: number | null;
  realizedR: number | null;
  realizedPnlUsd: number | null;
  exitAt: string;
  lesson: string;
}

export interface PersonalJournalAgentContext {
  available: boolean;
  hasHistory: boolean;
  totalTrades: number;
  openTrades: number;
  closedTrades: number;
  winCount: number;
  lossCount: number;
  winRatePct: number | null;
  avgRealizedR: number | null;
  totalRealizedR: number;
  realizedPnlUsd: number;
  lowRrCount: number;
  lowRrLossCount: number;
  symbolStats: PersonalJournalSymbolStats;
  recentLessons: PersonalJournalLesson[];
}

export interface AgentQuantGate {
  asOf: string;
  symbol: string;
  marketType: "crypto" | "us_equity";
  dataSource: string;
  mode: "new_trade" | "position_rescue";
  requestedSide: "long" | "short" | "auto";
  evaluatedSide: "long" | "short";
  price: number;
  change24hPct: number | null;
  alignmentScore: number;
  verdict: string;
  verdictLabel: string;
  verdictTone: "good" | "warn" | "bad";
  canMarketEnter: boolean;
  vetoReasons: string[];
  accountWarnings?: string[];
  matchedOkxPosition?: MyRiskPosition | null;
  activePredictions?: Array<{
    id: number;
    coin: string;
    expectDir: "long" | "short";
    anchor: number;
    anchorSrc: string;
    constraintTxt: string;
    expectPx: number | null;
    invalidatePx: number | null;
    invalidateCond: string;
    expectedReaction: string;
    windowEndAt: string | null;
    hoursRemaining: number | null;
    distToAnchorPct: number | null;
    invalidateBreachedNow: boolean;
    note: string;
  }>;
  eventStudyContext?: EventStudyAgentContext | null;
  calibrationContext?: CalibrationAgentContext | null;
  personalJournalContext?: PersonalJournalAgentContext | null;
  levels: {
    currentPrice: number;
    recommendedEntry: number;
    limitEntryZone: [number, number];
    hardStopLoss: number;
    stopDistancePct: number;
    tp1: number;
    tp2: number;
    rrAtMarket: number;
    rrAtLimit: number;
    activeRr: number;
    s1: number;
    s2: number;
    r1: number;
    r2: number;
  };
  sizing100xCross: {
    contractLeverage?: number;
    tradeAllowed?: boolean;
    capitalUsd: number;
    maxRiskBudgetPct: number;
    safeSliderPct: number;
    safeMarginUsd?: number;
    safeEffectiveLeverage: number;
    safeNotionalUsd: number;
    safeStopAccountLossPct: number;
    safeStopAccountLossUsd: number;
    safeCrossLiqPrice: number;
    habitSliderPct: number;
    habitEffectiveLeverage?: number;
    habitNotionalUsd: number;
    habitStopAccountLossPct: number;
    habitStopAccountLossUsd: number;
    habitCrossLiqPrice: number;
  };
  positionRescue: {
    side: "long" | "short";
    entryPrice: number;
    slider100xPct: number;
    effectiveLeverage: number;
    priceMovePct: number;
    accountPnlPct: number;
    accountPnlUsd: number;
    crossLiqPrice: number;
    distanceToLiqPct: number;
  } | null;
  technicals: {
    atr1h: number;
    atr1hPct: number;
    atr4h: number;
    ema20_1h: number;
    sma50_1h: number;
    ema20_4h: number;
    sma20_1d: number;
    sma50_1d: number;
    rsi15m: number | null;
    rsi1h: number | null;
    rsi4h: number | null;
    rsi1d: number | null;
    techBias: "bullish" | "bearish" | "mixed";
  };
  factors: Array<{
    key: string;
    label: string;
    status: "green" | "amber" | "red";
    detail: string;
  }>;
}

export interface AgentHistoryItem {
  sessionId: string;
  createdAt: string;
  symbol: string;
  marketType: string;
  mode: string;
  evaluatedSide: string;
  verdict: string;
  verdictLabel: string;
  verdictTone: "good" | "warn" | "bad";
  price: number;
  recommendedEntry: number;
  hardStopLoss: number;
  tp1: number;
  tp2: number;
  safeSliderPct: number;
  alignmentScore: number;
  model: string;
}

export interface AgentSessionDetail {
  sessionId: string;
  createdAt: string;
  model: "deepseek-v4-pro" | "deepseek-flash";
  quant: AgentQuantGate;
  messages: Array<{ role: "user" | "assistant"; content: string }>;
  reasoningText: string;
}

export interface MyRiskPosition {
  instId: string;
  symbol: string;
  side: "long" | "short";
  marginMode: string;
  leverage: number;
  qty: number;
  notionalUsd: number;
  marginUsd: number;
  equivSlider100xPct: number;
  entryPrice: number;
  markPrice: number;
  liqPrice: number | null;
  distToLiqPct: number | null;
  unrealizedPnlUsd: number;
  accountPnlPct: number;
  hasStopLossOrder: boolean;
  stopLossState?: "full" | "partial" | "none" | "unverified";
  stopLossCoveredQty?: number;
  stopLossCoveragePct?: number;
  stopLossPrices: number[];
  takeProfitPrices: number[];
}

export interface MyRiskData {
  available: boolean;
  configured: boolean;
  error: string | null;
  algoWarning?: string | null;
  account: {
    uidMasked: string;
    permission: string;
    readOnlyVerified: boolean;
    posMode: string;
    totalEquityUsd: number;
    usdtAvail: number;
    fundingUsdt: number;
    unrealizedPnlUsd: number;
    marginRatioPct: number | null;
    assets: Array<{
      ccy: string;
      equity: number;
      equityUsd: number;
      availBal: number;
      frozenBal: number;
    }>;
  } | null;
  summary: {
    openPositionCount: number;
    totalNotionalUsd: number;
    effectiveAccountLeverage: number;
    nakedWithoutStopCount: number;
    partialStopCount?: number;
    dangerLiqCount: number;
    algoOrdersVerified?: boolean;
    riskState: "danger" | "caution" | "flat_safe";
  } | null;
  positions: MyRiskPosition[];
}

export interface PredictionItem {
  id: number;
  ts: number | null;
  createdAt: string | null;
  coin: string;
  anchor: number;
  anchorSrc: string;
  constraintTxt: string;
  expectDir: "long" | "short";
  expectPx: number;
  windowStart: number;
  windowStartAt: string | null;
  windowEnd: number;
  windowEndAt: string | null;
  windowHours: number;
  invalidatePx: number | null;
  invalidateCond: string;
  expectedReaction: string;
  note: string;
  status: "active" | "pending_due" | "hit" | "miss" | "invalidated";
  hit: number | null;
  currentPrice: number | null;
  hoursRemaining: number;
  elapsedPct: number;
  distToAnchorPct: number | null;
  distToExpectPct: number | null;
  distToInvalidatePct: number | null;
  liveDirectionalPct: number | null;
  outcomePx: number | null;
  outcomeAt: string | null;
  mfePct: number | null;
  maePct: number | null;
  realizedPct: number | null;
  failStep: string | null;
  failNote: string;
  needsDeepReview: boolean;
}

export interface PredictionsData {
  available: boolean;
  dbAvailable: boolean;
  methodologyUpdatedAt: string | null;
  methodologyMarkdown: string;
  summary: {
    totalCount: number;
    activeCount: number;
    settledValidCount: number;
    calibrationTarget: number;
    hitCount: number;
    missCount: number;
    invalidatedCount: number;
    needsDeepReviewCount: number;
    hitRatePct: number | null;
    avgRealizedEvPct: number | null;
    failStepBreakdown: Array<{ step: string; count: number }>;
  };
  items: PredictionItem[];
}

export interface JournalEnvelope<T> {
  schemaVersion: "journal.v1";
  asOf: string | null;
  generatedAt: string;
  stale: boolean;
  actionable: false;
  safety: SafetyEnvelope;
  data: T;
}

export interface ShadowTradeItem {
  tradeId: string;
  ts: number;
  openedAt: string | null;
  settledTs: number | null;
  settledAt: string | null;
  coin: string;
  side: "long" | "short";
  score: number;
  regimePct: number | null;
  status: "open" | "closed";
  pendingEval: boolean;
  outcomeLabel: string;
  barrierState?: string;
  entryPrice: number;
  tpPrice: number;
  slPrice: number;
  markOrExitPrice: number | null;
  notionalUsd: number;
  rawRetPct: number | null;
  spotRetPct?: number | null;
  netRetPct: number | null;
  pnlUsd: number;
  why: string;
}

export interface ShadowSummaryStats {
  startingEquityUsd: number;
  realizedEquityUsd: number;
  currentEquityUsd: number;
  realizedPnlUsd: number;
  unrealizedPnlUsd: number;
  totalPnlUsd: number;
  totalReturnPct: number;
  rawSignalCount: number;
  dedupedSignalCount: number;
  totalTrades: number;
  openTrades: number;
  closedTrades: number;
  winCount: number;
  lossCount: number;
  winRatePct: number | null;
  profitFactor: number | null;
  avgNetRetPct: number | null;
  expectancyUsd: number | null;
  maxDrawdownPct: number;
}

export interface V2ShadowCurvePoint {
  ts: number;
  time: string | null;
  equityUsd: number;
  realizedEquityUsd: number;
  tradeId: string | null;
  split?: "in_sample" | "out_of_sample" | string;
  label: string;
}

export interface V2ShadowTradeItem extends ShadowTradeItem {
  v1Score?: number | null;
  split?: "in_sample" | "out_of_sample" | string;
}

export interface V2ShadowComparison {
  v1CurrentEquityUsd: number | null;
  v2CurrentEquityUsd: number | null;
  equityDeltaUsd: number | null;
  v1TotalReturnPct: number | null;
  v2TotalReturnPct: number | null;
  returnDeltaPct: number | null;
  v1WinRatePct: number | null;
  v2WinRatePct: number | null;
  winRateDeltaPct: number | null;
  v1ProfitFactor: number | null;
  v2ProfitFactor: number | null;
  v1MaxDrawdownPct: number | null;
  v2MaxDrawdownPct: number | null;
  v1TotalTrades: number | null;
  v2TotalTrades: number | null;
  oosV1CurrentEquityUsd: number | null;
  oosV2CurrentEquityUsd: number | null;
  oosEquityDeltaUsd: number | null;
  oosV1ReturnPct: number | null;
  oosV2ReturnPct: number | null;
  oosReturnDeltaPct: number | null;
  oosV1ClosedTrades: number | null;
  oosV2ClosedTrades: number | null;
  oosV1WinRatePct: number | null;
  oosV2WinRatePct: number | null;
  oosV1ProfitFactor: number | null;
  oosV2ProfitFactor: number | null;
  note?: string;
}

export interface V2ShadowData {
  available: boolean;
  shadowOnly: boolean;
  weights?: Record<string, number>;
  splitCutoffTs: number | null;
  splitCutoffAt: string | null;
  assumptions: ShadowPortfolioData["assumptions"];
  summary: ShadowSummaryStats | null;
  oosSummary: ShadowSummaryStats | null;
  equityCurve: V2ShadowCurvePoint[];
  oosEquityCurve: V2ShadowCurvePoint[];
  byCoin: ShadowPortfolioData["byCoin"];
  trades: V2ShadowTradeItem[];
  comparison: V2ShadowComparison | null;
}

export interface ShadowPortfolioData {
  available: boolean;
  assumptions: {
    scoreThreshold?: number;
    cooldownHours?: number;
    maxConcurrentPerCoin?: number;
    startingEquityUsd?: number;
    positionNotionalUsd?: number;
    roundTripFeePct?: number;
    tpPct?: number;
    slPct?: number;
    horizonHours?: number;
    note?: string;
  };
  summary: ShadowSummaryStats;
  equityCurve: Array<{
    ts: number;
    time: string | null;
    equityUsd: number;
    realizedEquityUsd: number;
    tradeId: string | null;
    label: string;
  }>;
  byCoin: Array<{
    coin: string;
    totalTrades: number;
    closedTrades: number;
    openTrades: number;
    winCount: number;
    lossCount: number;
    realizedPnlUsd: number;
    unrealizedPnlUsd: number;
    winRatePct: number | null;
    avgNetRetPct: number | null;
  }>;
  trades: ShadowTradeItem[];
  v2Shadow?: V2ShadowData | null;
}

export interface VirtualTradeItem {
  id: string;
  createdTs: number;
  createdAt: string;
  updatedTs: number;
  updatedAt: string;
  symbol: string;
  market: "crypto" | "us_equity";
  side: "long" | "short";
  status: "open" | "closed";
  entryPrice: number;
  stopLossPrice: number;
  takeProfitPrice: number | null;
  notionalUsd: number;
  leverage: number;
  stopDistancePct: number;
  maxRiskUsd: number;
  rrRatio: number | null;
  rrWarning: string | null;
  thesis: string;
  tags: string[];
  linkedEventId: string | null;
  linkedEventTitle: string | null;
  agentSessionId: string | null;
  markPrice: number | null;
  unrealizedPnlUsd: number | null;
  unrealizedPnlPct: number | null;
  unrealizedR: number | null;
  slBreached: boolean;
  tpReached: boolean;
  exitPrice: number | null;
  exitTs: number | null;
  exitAt: string | null;
  exitReason: string | null;
  reviewLesson: string;
  realizedPnlUsd: number | null;
  realizedPnlPct: number | null;
  realizedR: number | null;
}

export interface VirtualTradesData {
  livePriceCount: number;
  summary: {
    startingEquityUsd: number;
    currentEquityUsd: number;
    realizedPnlUsd: number;
    unrealizedPnlUsd: number;
    totalPnlUsd: number;
    totalReturnPct: number;
    totalTrades: number;
    openTrades: number;
    closedTrades: number;
    winCount: number;
    lossCount: number;
    winRatePct: number | null;
    totalRealizedR: number;
    avgRealizedR: number | null;
    profitFactor: number | null;
    maxDrawdownUsd: number;
    maxDrawdownPct: number;
    lowRrCount: number;
    slBreachedOpenCount: number;
  };
  equityCurve: Array<{
    ts: number;
    time: string | null;
    equityUsd: number;
    cumPnlUsd: number;
    cumR: number;
    tradeId: string | null;
    label: string;
  }>;
  items: VirtualTradeItem[];
}

export interface TimetableEventOverride {
  eventId: string;
  customImpactMinutes: number | null;
  customSeverity: "low" | "medium" | "high" | "critical" | null;
  personalNote: string;
  updatedTs: number;
  updatedAt: string;
}

export interface EventOverridesData {
  count: number;
  items: TimetableEventOverride[];
  byEventId: Record<string, TimetableEventOverride>;
}
