"""Market-environment features: point-in-time and hypothesis variants."""

import numpy as np
import pandas as pd
import pytest

from tradingbot.scanner.regime import REGIME_COLUMNS, VARIANTS, evaluate_variant, regime_features

from .test_features import apply_split, make_series


def test_columns_and_dates() -> None:
    df = make_series()
    f = regime_features(df)
    assert list(f.columns) == REGIME_COLUMNS
    assert list(f["date"]) == list(df["date"].iloc[1:])
    c = pd.Series(df["close"].to_numpy())
    sma20 = c.rolling(20).mean()
    assert f["close_vs_sma20"].iloc[59] == pytest.approx(c[59] / sma20[59] - 1)


def test_ignores_bars_at_t_and_later_and_later_splits() -> None:
    df = make_series()
    base = regime_features(df)
    mut = df.copy()
    mut.loc[80:, ["open", "high", "low", "close"]] *= 0.5
    pd.testing.assert_frame_equal(regime_features(mut).iloc[:80], base.iloc[:80])
    pd.testing.assert_frame_equal(regime_features(apply_split(df, 80, 2.0)), base)


def test_variants() -> None:
    row = {
        "close_vs_sma20": 0.01,
        "sma10_vs_sma20": 0.02,
        "sma10_slope5": 0.01,
        "sma20_slope5": -0.001,
    }
    assert evaluate_variant(row, "close_above_sma20") is True
    assert evaluate_variant(row, "sma10_above_sma20") is True
    assert evaluate_variant(row, "sma10_above_sma20_rising") is False
    row["sma20_slope5"] = np.nan
    assert evaluate_variant(row, "sma10_above_sma20_rising") is None
    with pytest.raises(ValueError):
        evaluate_variant(row, "nope")
    assert all(tag.startswith("[H") for tag in VARIANTS.values())
