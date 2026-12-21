"""Characterisation tests: pin two structural properties of the v0.2.1 scanner.

They document current behaviour (GAP_ANALYSIS.md §3, G-S1/G-S2). They are not claims that
the behaviour is right; changing it requires a new spec/feature version, and these tests
then change on purpose.
"""

import numpy as np
import pandas as pd
import pytest

from tradingbot.data.schema import AS_TRADED, NORMALIZED_COLUMNS
from tradingbot.scanner.features import compute_features
from tradingbot.scanner.levels import compute_levels


def _frame(close: np.ndarray, high: np.ndarray | None = None) -> pd.DataFrame:
    n = len(close)
    dates = pd.bdate_range("2023-01-02", periods=n)
    high = close * 1.01 if high is None else high
    return pd.DataFrame(
        {
            "date": [d.date() for d in dates],
            "ticker": "SYN",
            "open": close,
            "high": high,
            "low": close * 0.99,
            "close": close,
            "volume": 1e6,
            "adj_close": close,
            "adj_factor": 1.0,
            "split_ratio": 1.0,
            "dividend": 0.0,
            "source": "test",
            "price_basis": AS_TRADED,
        }
    )[NORMALIZED_COLUMNS]


def test_prior_move_shrinks_as_the_consolidation_ages() -> None:
    """G-S1: the 63-bar prior-move window is anchored at T-1, so every consolidation day
    removes one bar of run-up from it. The same 40 % move (100 -> 140 over 30 bars) reads
    as ~40 % after 15 consolidation days and below the 30 % threshold after 40."""
    close = np.concatenate([np.full(40, 100.0), np.linspace(100.0, 140.0, 30), np.full(60, 139.0)])
    f = compute_features(_frame(close)).set_index("asof_date")
    dates = _frame(close)["date"]
    peak = dates.iloc[69]
    early = f.loc[dates.iloc[69 + 15]]
    late = f.loc[dates.iloc[69 + 40]]
    assert early["prior_move_peak_date"] == peak and late["prior_move_peak_date"] == peak
    assert early["consol_days"] == 15 and late["consol_days"] == 40
    assert early["prior_move_pct"] == pytest.approx(0.40)
    assert late["prior_move_pct"] < 0.30  # same base, now fails min_prior_move = 0.30


def test_breakout_level_excludes_the_peak_bar() -> None:
    """G-S2: the peak is the highest *close*; the breakout level is the highest high in
    (peak, T-1] and so ignores the peak bar's own high, which can be the top of the base."""
    close = np.concatenate([np.linspace(60.0, 100.0, 80), np.full(21, 97.0)])
    high = close * 1.01
    high[79] = 106.0  # peak bar: highest close and a long upper wick
    df = _frame(close, high)
    f = compute_features(df)
    row = f[f["asof_date"] == df["date"].iloc[99]].iloc[0]
    assert row["prior_move_peak_date"] == df["date"].iloc[79]
    lv = compute_levels(df, row)
    assert lv.breakout_level_at == pytest.approx(97.0 * 1.01)
    assert lv.breakout_level_at < high[79]
