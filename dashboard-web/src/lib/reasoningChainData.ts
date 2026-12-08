export interface ReasoningStepDef {
  step: string;
  title: string;
  question: string;
  source: string;
  abortRule: string;
  example: string;
}

export interface InstitutionalConstraintDef {
  id: string;
  category: "tradfi" | "derivatives" | "tokenomics" | "onchain";
  name: string;
  anchorCalc: string;
  whoLocked: string;
  strongestMotive: string;
  expectedReaction: string;
  verifySource: string;
}

export interface EightQuestionItem {
  code: string;
  critical: boolean;
  label: string;
  prompt: string;
}

export const FIVE_REASONING_STEPS: ReasoningStepDef[] = [
  {
    step: "步 1",
    title: "找锚点（制度性事件成交价）",
    question: "对应哪个制度性事件？精确到哪个交易所、哪个时刻、哪个价格？误差几点算回到锚点？",
    source: "1h/15m K 线收盘、美股 ETF 周五 16:00 ET 收盘价、CME 结算价、Deribit 期权结算价",
    abortRule: "答不上 → 锚点不可测，禁止当作博弈结论下单（只能退回纯趋势/动量）。",
    example: "熬鹰实例：48,764.50（12-05 04:00 HKT 1h 收盘 = 周五美股 ETF 收盘价）。",
  },
  {
    step: "步 2",
    title: "找制度性约束（谁现在动不了）",
    question: "谁在哪个时段被禁止交易？从几点到几点？是交易所/法律/合约硬规则，还是软习惯？",
    source: "ETF 申赎时段规则、CME 交易日历、期权行权日历、项目方 TokenUnlocks 日程、8h 费率结算",
    abortRule: "只是主观整数关口或“亚盘爱砸盘”等软习惯 → 直接判失效。",
    example: "BTC 现货 ETF 持有人只能在 NYSE 美股时段申赎，周末+盘后被锁死无法卖出。",
  },
  {
    step: "步 3",
    title: "找被锁住的持仓者（算具体成本）",
    question: "谁的持仓在锚点附近？成本价多少？当前浮盈/浮亏多少？规模多大？几点解锁？",
    source: "ETF 申赎明细（如 IBIT）、链上 URPD、清算地图、Hyperliquid 巨鲸仓位快照",
    abortRule: "有锚点有约束但找不到明确的套牢/获利方与量级 → 推理链断裂，不下单。",
    example: "周五 48.7k 抄底者回到成本想解套卖；5 万上方套牢盘反弹 20%+ 想减亏卖。",
  },
  {
    step: "步 4",
    title: "找动机 & 检验新钱吸收",
    question: "解锁后最优动作是解套/减亏/获利了结？更重要的是：有没有新钱正在吸收这股卖压？",
    source: "CoinGlass ETF 日度净流向、稳定币 Mint/Burn、现货 24h CVD、资金费率拥挤度",
    abortRule: "若 ETF 净流入 > +100M USD 或现货 CVD 持续强正 → 卖压被新钱吃掉，锚点作废！",
    example: "12-03/04 BTC ETF 连续净流出 -715.6M / -535.7M，新钱在撤，反弹无买盘承接。",
  },
  {
    step: "步 5",
    title: "写死价位、时间窗与失效红线",
    question: "预期在什么价位反应？生效时间窗多长？哪个精确价位一旦击穿证明我错了？",
    source: "盘口深度 book_ratio + 24h 爆仓分布 + forecast.py 落库锁定（写下后不许改）",
    abortRule: "锚点被测试后 24h 内未出现 ≥3% 同向运动 → 判锚点被吸收钝化，作废不恋战。",
    example: "周一实测反弹最高 48,747.2（距锚点仅 -0.036%），随后 24h 跌至 45,503（-6.7%）。",
  },
];

export const FOUR_INVALIDATION_RULES = [
  { code: "失效 1 · 无硬约束", detail: "锚点只是整数关口或前高前低，谁都能随时交易 → 直接失效" },
  { code: "失效 2 · 锚点不可测", detail: "24h 高低反复穿透锚点 ±0.5%，无法确认“首次回到锚点” → 失效" },
  { code: "失效 3 · 新钱吸收卖压", detail: "ETF 日净流入 > +100M 美元、现货 CVD 24h 强正或稳定币显著增发 → 卖压被接走，作废" },
  { code: "失效 4 · 多次测试钝化", detail: "同一锚点被测试第 2、3 次后套牢盘已卖完，再逆势开单极易被打爆" },
];

export const TWELVE_CONSTRAINTS: InstitutionalConstraintDef[] = [
  {
    id: "3.1",
    category: "tradfi",
    name: "美国现货 ETF 收盘与申赎",
    anchorCalc: "周五 16:00 ET 收盘时刻 BTC 1h/15m K 收盘价",
    whoLocked: "ETF 份额持有人（周末及美股盘后无法申赎）",
    strongestMotive: "周五抄底解套盘 + 高位套牢反弹减亏盘",
    expectedReaction: "反弹回周五收盘价 ±0.05% 区域触发解套抛压",
    verifySource: "CoinGlass ETF flow-history（关注 IBIT 单日流向）",
  },
  {
    id: "3.2",
    category: "tradfi",
    name: "CME 期货开盘与交割缺口",
    anchorCalc: "CME 周五 16:00 ET 结算价 vs 周一现货开盘跳空缺口",
    whoLocked: "传统对冲基金 / CTA 在 CME 休市期无法调仓",
    strongestMotive: "周一开盘缺口回补盘（注：随现货 ETF 主导已有所钝化）",
    expectedReaction: "回补缺口上下沿",
    verifySource: "CME OI 与 CFTC COT 持仓报告",
  },
  {
    id: "3.3",
    category: "derivatives",
    name: "永续合约 8h 资金费率结算",
    anchorCalc: "00:00 / 08:00 / 16:00 UTC 结算时刻标记价格",
    whoLocked: "高杠杆永续持仓在结算秒点必须支付/收取高额资金费",
    strongestMotive: "极端费率下拥挤方在结算前 15m 提前平仓规避付费",
    expectedReaction: "结算前向极端费率相反方向回归",
    verifySource: "market.db 实时 funding_binance / funding_okx",
  },
  {
    id: "3.4",
    category: "derivatives",
    name: "期权到期（周/月/季 Max Pain）",
    anchorCalc: "各行权价 OI 加权使期权买方总赔付最小的 Max Pain 价",
    whoLocked: "期权做市商 / Dealer 的 Delta 对冲头寸",
    strongestMotive: "Dealer 到期前被动低买高卖，倾向将价格钉向大 OI Max Pain",
    expectedReaction: "临近交割（08:00 UTC）向 Max Pain ±1% 靠拢（除非被更近现货抛压压制）",
    verifySource: "Deribit get_book_summary_by_currency + OI 分布",
  },
  {
    id: "3.5",
    category: "tokenomics",
    name: "代币大额解锁 / TGE",
    anchorCalc: "TokenUnlocks 解锁精确时间戳 + 解锁占流通盘比例",
    whoLocked: "VC / 私募 / 团队锁仓份额在解锁区块前无法出售",
    strongestMotive: "低成本早期筹码解锁套现或提前套保对冲",
    expectedReaction: "解锁前 7 天抢跑预跌，解锁后 1~3 天链上转入 CEX 二次抛压",
    verifySource: "TokenUnlocks + 链上大额充值 CEX 监控",
  },
  {
    id: "3.6",
    category: "tokenomics",
    name: "大所现货/合约上架与下架",
    anchorCalc: "上架公告发布时刻价格 + 正式开盘时刻",
    whoLocked: "公告后至充值开放前，场外筹码只能在 DEX 交易形成价差",
    strongestMotive: "DEX 抢筹低价盘在 CEX 开放交易瞬间充值砸盘兑现",
    expectedReaction: "上架冲高回落向 DEX 原价+合理溢价收敛",
    verifySource: "DEX 价格 vs CEX 首日 15m K 线与充提流水",
  },
  {
    id: "3.7",
    category: "onchain",
    name: "稳定币大额铸造与赎回",
    anchorCalc: "Tether / Circle 国库链上 Mint / Burn 时间与规模",
    whoLocked: "法币银行电汇与审计结算时段限制即时换汇",
    strongestMotive: "持续 Mint = 场外新钱入场承接；Burn = 资金抽离",
    expectedReaction: "作为「失效 3：新钱是否吸收卖压」的核心过滤器",
    verifySource: "Whale Alert 链上铸币监控 + 稳定币总市值变化",
  },
  {
    id: "3.8",
    category: "tradfi",
    name: "周末流动性真空",
    anchorCalc: "周五美股收盘价 + 周六凌晨至周一早盘薄盘极值",
    whoLocked: "TradFi / ETF / CME 银行通道全部休市",
    strongestMotive: "薄盘期少量资金制造假突破/插针，周一主力回归修复",
    expectedReaction: "周末无量走出的极端高低点在周一倾向被反向修复",
    verifySource: "周末成交额 & 盘口深度 book_ratio vs 工作日均值",
  },
  {
    id: "3.9",
    category: "tradfi",
    name: "亚欧美三大交易时段切换",
    anchorCalc: "UTC 00:00（亚盘）/ 08:00（欧盘）/ 13:30（美股开盘）",
    whoLocked: "各时区机构风控与交易员仅在本地工作时段集中执行指令",
    strongestMotive: "美盘（ETF + CME 主力定价权）开盘后 30~60 分钟定真方向",
    expectedReaction: "亚盘薄盘假方向常在美盘开盘后被纠偏",
    verifySource: "分时段成交量与主动买卖 CVD (taker_delta)",
  },
  {
    id: "3.10",
    category: "tradfi",
    name: "Coinbase 现货溢价指数",
    anchorCalc: "Coinbase BTC/USD 相对 Binance BTC/USDT 百分比价差",
    whoLocked: "美国合规机构资金只能走 Coinbase Prime 等美元通道",
    strongestMotive: "正溢价 = 美国机构主动扫货；负溢价 = 美国资金撤退抛售",
    expectedReaction: "作为 ETF 盘中机构买卖方向的实时领先代理指标",
    verifySource: "Coinbase BTC-USD vs Binance BTCUSDT 实时价差",
  },
  {
    id: "3.11",
    category: "onchain",
    name: "矿工关机价与电费抛压",
    anchorCalc: "全网平均算力挖矿成本价 & 哈希价格 (USD/PH/day)",
    whoLocked: "矿企需定期卖币支付刚性电费与运维支出",
    strongestMotive: "跌近关机价时被迫清库或关机出清，出清后形成中期硬底",
    expectedReaction: "主流矿机关机价附近构成周期级强支撑",
    verifySource: "矿工钱包链上流出 + 全网算力难度变化",
  },
  {
    id: "3.12",
    category: "onchain",
    name: "巨鲸链上大额充提 CEX",
    anchorCalc: "大额代币转入 CEX 热钱包确认时刻的价格",
    whoLocked: "链上跨链/确认期内筹码在途，入账后才具备砸盘流动性",
    strongestMotive: "大额转入 CEX = 明确卖出/做市准备；提走至冷钱包 = 囤币惜售",
    expectedReaction: "大额充值入账后数小时内易出现主动卖盘冲击",
    verifySource: "xmon (Lookonchain / Ai姨 / Whale Alert) + HL 资金账本",
  },
];

export const EIGHT_PRETRADE_QUESTIONS: EightQuestionItem[] = [
  {
    code: "Q1 · 事件",
    critical: false,
    label: "正在发生什么「制度性事件」？",
    prompt: "ETF 收盘缺口 / 期权到期 Max Pain / 极端费率结算 / 代币解锁 / 大额充提？",
  },
  {
    code: "Q2 · 锚点",
    critical: true,
    label: "该事件的精确「锚点价格」是多少？能独立复算吗？",
    prompt: "必须精确到某根 K 线或结算价，严禁把整数关口或主观画线当锚点！",
  },
  {
    code: "Q3 · 约束",
    critical: true,
    label: "谁被这个制度规则「锁住」动不了？几点解锁？",
    prompt: "必须能写成“X 时段内 Y 无法交易”的硬规则；答不出就不是锚点。",
  },
  {
    code: "Q4 · 持仓",
    critical: true,
    label: "被锁者的成本价、规模、当前浮盈亏是多少？",
    prompt: "要有具体数据（如 IBIT 流出额、巨鲸开仓均价、期权 OI 张数），不能只说“有套牢盘”。",
  },
  {
    code: "Q5 · 动机",
    critical: false,
    label: "解锁后他的最优动作是卖/买/不动？量级多大？",
    prompt: "回本解套卖、反弹减亏卖，还是 Dealer 对冲买入？",
  },
  {
    code: "Q6 · 价窗",
    critical: false,
    label: "预期反应价位、目标位、时间窗多长？",
    prompt: "必须写死 window_end（如 24h / 48h），超时未走出 ≥3% 同向反应即作废。",
  },
  {
    code: "Q7 · 失效",
    critical: false,
    label: "哪个精确价格/条件证明我彻底错了？",
    prompt: "下单瞬间必须同单设好硬止损触发价，触及无条件认赔，绝不死撑补仓。",
  },
  {
    code: "Q8 · 新钱",
    critical: false,
    label: "现在有没有「新钱」正在吸收这股卖压/买压？",
    prompt: "核查 ETF 净流向、稳定币增发与现货 24h CVD——若新钱强力反向吸收，锚点作废！",
  },
];
