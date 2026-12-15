from datetime import datetime
import math
from pandas import DataFrame
import talib.abstract as ta

from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy, stoploss_from_open


class SamDryRunV2(IStrategy):
    """
    Spot long-only 4h trend-following strategy (V2) for BTC/USDT and ETH/USDT.

    Designed for dry-run validation and offline comparison against SamDryRunBaselineV1.
    Addresses V1's weaknesses with clean, auditable rules:
    1. Multi-condition macro & directional trend confirmation:
       Requires sustained bull regime (EMA50 > EMA200 * 1.005, rising EMA200 slope
       over 30 candles = 5 days, rising EMA50 slope over 6 candles = 24h, aligned
       EMA20 > EMA50, ADX > 20, and +DI > -DI) so the spot long-only bot avoids
       post-top rollovers and ADX-spiking selloffs.
    2. Pullback / momentum resumption entry without chasing overextended RSI:
       Enters when price recently tested EMA20 support and closes bullishly above
       EMA20 with moderate RSI (46-66) and bounded ATR distance from EMA50.
    3. Tight volatility-adaptive ATR risk control & profit protection:
       Replaces V1's blind -8% stop and noisy single-candle EMA50 exit with
       ATR-scaled custom_stoploss (2.2%-4.2% initial stop, hard cap -4.5%),
       fee-clearing breakeven lock (+3.0% -> +0.5%), ATR trailing stop (+5.5%+),
       structural breakdown exits, and Freqtrade protections.
    """

    INTERFACE_VERSION = 3

    can_short: bool = False
    timeframe = "4h"
    process_only_new_candles = True
    # 400 x 4h candles (~67d) keeps EMA200 recursive drift low while well under Bitget's 999 cap
    startup_candle_count: int = 400
    position_adjustment_enable = False

    # Balanced multi-day ROI targets so trend winners clear 0.40% round-trip spot fees
    minimal_roi = {
        "0": 0.14,
        "4320": 0.08,   # 3 days -> 8%
        "10080": 0.04,  # 7 days -> 4%
    }

    # Hard catastrophic stop cap (tighter ATR stop enforced in custom_stoploss)
    stoploss = -0.045
    use_custom_stoploss = True
    trailing_stop = False

    use_exit_signal = True
    exit_profit_only = False
    ignore_roi_if_entry_signal = False

    order_types = {
        "entry": "limit",
        "exit": "limit",
        "stoploss": "market",
        "stoploss_on_exchange": False,
    }

    order_time_in_force = {
        "entry": "GTC",
        "exit": "GTC",
    }

    # Dynamic ATR stoploss & trailing profit protection parameters
    atr_stop_mult: float = 2.0
    atr_stop_min: float = 0.022
    atr_stop_max: float = 0.042

    breakeven_trigger: float = 0.030
    breakeven_offset: float = 0.005  # clears 0.40% worst-case round-trip spot fee

    trail_trigger: float = 0.055
    atr_trail_mult: float = 1.8
    atr_trail_min: float = 0.022
    atr_trail_max: float = 0.038

    @property
    def protections(self):
        return [
            {
                "method": "CooldownPeriod",
                "stop_duration_candles": 2,
            },
            {
                "method": "StoplossGuard",
                "lookback_period_candles": 24,
                "trade_limit": 2,
                "stop_duration_candles": 6,
                "required_profit": 0.0,
                "only_per_pair": False,
                "only_per_side": False,
            },
            {
                "method": "MaxDrawdown",
                "calculation_mode": "equity",
                "lookback_period_candles": 84,
                "trade_limit": 6,
                "stop_duration_candles": 12,
                "max_allowed_drawdown": 0.08,
            },
        ]

    def populate_indicators(
        self,
        dataframe: DataFrame,
        metadata: dict,
    ) -> DataFrame:
        dataframe["ema20"] = ta.EMA(dataframe, timeperiod=20)
        dataframe["ema50"] = ta.EMA(dataframe, timeperiod=50)
        dataframe["ema200"] = ta.EMA(dataframe, timeperiod=200)
        dataframe["rsi"] = ta.RSI(dataframe, timeperiod=14)
        dataframe["atr"] = ta.ATR(dataframe, timeperiod=14)
        dataframe["atr_pct"] = dataframe["atr"] / dataframe["close"]
        dataframe["adx"] = ta.ADX(dataframe, timeperiod=14)
        dataframe["plus_di"] = ta.PLUS_DI(dataframe, timeperiod=14)
        dataframe["minus_di"] = ta.MINUS_DI(dataframe, timeperiod=14)
        dataframe["volume_ma20"] = dataframe["volume"].rolling(20).mean()
        dataframe["recent_low_3"] = dataframe["low"].rolling(3).min()

        return dataframe

    def populate_entry_trend(
        self,
        dataframe: DataFrame,
        metadata: dict,
    ) -> DataFrame:
        # 1) Multi-condition macro & directional uptrend confirmation
        trend_ok = (
            (dataframe["ema50"] > dataframe["ema200"] * 1.005)
            & (dataframe["ema200"] > dataframe["ema200"].shift(30))
            & (dataframe["ema50"] > dataframe["ema50"].shift(6))
            & (dataframe["ema20"] > dataframe["ema50"])
            & (dataframe["close"] > dataframe["ema50"])
            & (dataframe["adx"] > 20)
            & (dataframe["plus_di"] > dataframe["minus_di"])
        )

        # 2) Pullback to dynamic EMA20 support followed by bullish reclaim
        pullback_zone = (
            (dataframe["recent_low_3"] <= dataframe["ema20"] * 1.010)
            & (dataframe["close"] > dataframe["ema20"])
            & (dataframe["close"] > dataframe["open"])
            & (dataframe["close"] > dataframe["close"].shift(1))
        )

        # 3) Momentum healthy without chasing overextended RSI or stretched ATR
        not_overextended = (
            (dataframe["rsi"] >= 46)
            & (dataframe["rsi"] <= 66)
            & ((dataframe["close"] - dataframe["ema50"]) <= (dataframe["atr"] * 2.5))
        )

        liquidity_ok = (
            (dataframe["volume"] > dataframe["volume_ma20"] * 0.70)
            & (dataframe["volume"] > 0)
        )

        condition = trend_ok & pullback_zone & not_overextended & liquidity_ok

        dataframe.loc[
            condition,
            ["enter_long", "enter_tag"],
        ] = (1, "v2_macro_pullback")

        return dataframe

    def populate_exit_trend(
        self,
        dataframe: DataFrame,
        metadata: dict,
    ) -> DataFrame:
        # Exit on confirmed trend breakdown (below both EMA20 & EMA50 with bearish DI)
        structural_break = (
            (dataframe["close"] < dataframe["ema50"])
            & (dataframe["close"] < dataframe["ema20"])
            & (dataframe["minus_di"] > dataframe["plus_di"])
        )

        macro_break = (
            (dataframe["ema50"] < dataframe["ema200"])
            & (dataframe["close"] < dataframe["ema50"])
        )

        condition = (structural_break | macro_break) & (dataframe["volume"] > 0)

        dataframe.loc[
            condition,
            ["exit_long", "exit_tag"],
        ] = (1, "v2_trend_breakdown")

        return dataframe

    def custom_stoploss(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        after_fill: bool,
        **kwargs,
    ) -> float | None:
        dataframe, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if dataframe is None or dataframe.empty:
            return None

        last_candle = dataframe.iloc[-1]
        raw_atr_pct = last_candle.get("atr_pct", 0.0)
        try:
            atr_pct = float(raw_atr_pct)
        except (TypeError, ValueError):
            atr_pct = 0.015
        if not math.isfinite(atr_pct) or atr_pct <= 0.0:
            atr_pct = 0.015

        # 1) Dynamic ATR trailing stop once trade enters strong profit
        if current_profit >= self.trail_trigger:
            trail_dist = min(
                max(atr_pct * self.atr_trail_mult, self.atr_trail_min),
                self.atr_trail_max,
            )
            be_stop = stoploss_from_open(self.breakeven_offset, current_profit)
            return min(trail_dist, be_stop) if be_stop > 0 else trail_dist

        # 2) Profit protection: lock breakeven + fee cushion after +3.0%
        if current_profit >= self.breakeven_trigger:
            be_stop = stoploss_from_open(self.breakeven_offset, current_profit)
            return max(be_stop, 0.001)

        # 3) Initial ATR-based dynamic stop anchored to trade open price (floor/cap)
        init_dist = min(
            max(atr_pct * self.atr_stop_mult, self.atr_stop_min),
            self.atr_stop_max,
        )
        init_stop = stoploss_from_open(-init_dist, current_profit)
        return max(init_stop, 0.001)
