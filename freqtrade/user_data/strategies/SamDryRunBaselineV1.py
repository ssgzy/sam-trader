from pandas import DataFrame
import talib.abstract as ta

from freqtrade.strategy import IStrategy


class SamDryRunBaselineV1(IStrategy):
    """
    Engineering baseline for validating the full dry-run pipeline.

    This is not a validated profitable strategy and must not be used with
    real funds. It intentionally uses simple, auditable rules.
    """

    INTERFACE_VERSION = 3

    can_short: bool = False
    timeframe = "4h"
    process_only_new_candles = True
    startup_candle_count: int = 220
    position_adjustment_enable = False

    minimal_roi = {
        "0": 0.08,
        "2880": 0.04,
        "10080": 0.0
    }

    stoploss = -0.08
    trailing_stop = False

    use_exit_signal = True
    exit_profit_only = False
    ignore_roi_if_entry_signal = False

    order_types = {
        "entry": "limit",
        "exit": "limit",
        "stoploss": "market",
        "stoploss_on_exchange": False
    }

    order_time_in_force = {
        "entry": "GTC",
        "exit": "GTC"
    }

    @property
    def protections(self):
        return [
            {
                "method": "CooldownPeriod",
                "stop_duration_candles": 1
            },
            {
                "method": "StoplossGuard",
                "lookback_period_candles": 24,
                "trade_limit": 2,
                "stop_duration_candles": 6,
                "required_profit": 0.0,
                "only_per_pair": False,
                "only_per_side": False
            },
            {
                "method": "MaxDrawdown",
                "calculation_mode": "equity",
                "lookback_period_candles": 84,
                "trade_limit": 6,
                "stop_duration_candles": 12,
                "max_allowed_drawdown": 0.12
            }
        ]

    def populate_indicators(
        self,
        dataframe: DataFrame,
        metadata: dict
    ) -> DataFrame:
        dataframe["ema50"] = ta.EMA(dataframe, timeperiod=50)
        dataframe["ema200"] = ta.EMA(dataframe, timeperiod=200)
        dataframe["rsi"] = ta.RSI(dataframe, timeperiod=14)
        dataframe["atr"] = ta.ATR(dataframe, timeperiod=14)
        dataframe["adx"] = ta.ADX(dataframe, timeperiod=14)
        dataframe["volume_ma20"] = dataframe["volume"].rolling(20).mean()

        return dataframe

    def populate_entry_trend(
        self,
        dataframe: DataFrame,
        metadata: dict
    ) -> DataFrame:
        rsi_crossed_above_45 = (
            (dataframe["rsi"] > 45)
            & (dataframe["rsi"].shift(1) <= 45)
        )

        condition = (
            (dataframe["ema50"] > dataframe["ema200"])
            & (dataframe["close"] > dataframe["ema200"])
            & rsi_crossed_above_45
            & (dataframe["adx"] > 18)
            & (dataframe["volume"] > dataframe["volume_ma20"])
            & (dataframe["volume"] > 0)
        )

        dataframe.loc[
            condition,
            ["enter_long", "enter_tag"]
        ] = (1, "trend_pullback")

        return dataframe

    def populate_exit_trend(
        self,
        dataframe: DataFrame,
        metadata: dict
    ) -> DataFrame:
        close_crossed_below_ema50 = (
            (dataframe["close"] < dataframe["ema50"])
            & (dataframe["close"].shift(1) >= dataframe["ema50"].shift(1))
        )

        condition = (
            close_crossed_below_ema50
            | (dataframe["rsi"] > 75)
        ) & (dataframe["volume"] > 0)

        dataframe.loc[
            condition,
            ["exit_long", "exit_tag"]
        ] = (1, "trend_invalidated")

        return dataframe
