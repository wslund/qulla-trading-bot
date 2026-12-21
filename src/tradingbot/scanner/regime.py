"""Market-environment features from an index series, research feature only.

What is documented (QULLAMAGGIE_METHOD.md §A): breakouts work in bullish markets, he takes
fewer or no trades in weak ones, he uses the 10/20-day SMAs as the guide on leading
momentum stocks, and individual/group action "trumps all". No mechanical on/off rule for
an index is stated in the first-hand pages read. The variants below are therefore all
hypotheses ([H]); none is applied by rules.py, the signal chain or the portfolio engine.

Point-in-time convention as in features.py: the row dated T uses bars up to and including
T-1; levels are ratios, so a split on T or later cannot change a value for T.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from tradingbot.scanner.features import to_computation_basis

REGIME_VERSION = "1"

REGIME_COLUMNS = [
    "date",
    "asof_date",
    "index_ticker",
    "close_vs_sma10",
    "close_vs_sma20",
    "close_vs_sma50",
    "sma10_vs_sma20",  # SMA10 / SMA20 - 1
    "sma10_slope5",  # SMA10[T-1] / SMA10[T-6] - 1
    "sma20_slope5",
    "regime_version",
]

# Named hypotheses. Each maps a regime row to True/False (None when inputs are missing).
# Tags: [H] spec §9 = already registered in STRATEGY_SPEC §9; [H-2nd] = attributed to him
# only by second-hand sources (not found first-hand); [H] = ours.
VARIANTS: dict[str, str] = {
    "close_above_sma20": "[H] spec §9: close[T-1] > SMA20",
    "sma10_above_sma20": "[H-2nd] SMA10 > SMA20 (second-hand attribution only)",
    "sma10_above_sma20_rising": "[H] SMA10 > SMA20 and both rising over 5 bars",
}


def regime_features(df: pd.DataFrame) -> pd.DataFrame:
    """One row per bar date T (from the second bar) for an index or ETF series."""
    if len(df) < 2:
        return pd.DataFrame(columns=REGIME_COLUMNS)
    if not df["date"].is_monotonic_increasing or df["date"].duplicated().any():
        raise ValueError("dates must be sorted and unique")
    adj, _ = to_computation_basis(df)
    close = pd.Series(adj["close"].to_numpy(float))
    sma = {w: close.rolling(w).mean() for w in (10, 20, 50)}

    def lag(x: pd.Series) -> np.ndarray:
        return x.to_numpy()[:-1]  # value at T-1 for the row dated T

    out = pd.DataFrame(
        {
            "date": df["date"].iloc[1:].to_numpy(),
            "asof_date": df["date"].iloc[:-1].to_numpy(),
            "index_ticker": str(df["ticker"].iloc[0]),
            "close_vs_sma10": lag(close / sma[10] - 1),
            "close_vs_sma20": lag(close / sma[20] - 1),
            "close_vs_sma50": lag(close / sma[50] - 1),
            "sma10_vs_sma20": lag(sma[10] / sma[20] - 1),
            "sma10_slope5": lag(sma[10] / sma[10].shift(5) - 1),
            "sma20_slope5": lag(sma[20] / sma[20].shift(5) - 1),
            "regime_version": REGIME_VERSION,
        }
    )
    return out[REGIME_COLUMNS]


def evaluate_variant(row: pd.Series | dict, variant: str) -> bool | None:
    """True = environment allows new longs under ``variant``; None = inputs missing."""
    if variant not in VARIANTS:
        raise ValueError(f"unknown regime variant {variant!r}")

    def val(name: str) -> float:
        v = row[name]
        return np.nan if v is None or pd.isna(v) else float(v)

    if variant == "close_above_sma20":
        x = val("close_vs_sma20")
        return None if np.isnan(x) else x > 0
    x = val("sma10_vs_sma20")
    if variant == "sma10_above_sma20":
        return None if np.isnan(x) else x > 0
    s10, s20 = val("sma10_slope5"), val("sma20_slope5")
    if np.isnan(x) or np.isnan(s10) or np.isnan(s20):
        return None
    return x > 0 and s10 > 0 and s20 > 0
