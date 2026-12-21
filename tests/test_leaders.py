"""Cross-sectional momentum ranking: point-in-time, splits, ranks, population guard."""

import numpy as np
import pandas as pd
import pytest

from tradingbot.scanner.features import FeatureError
from tradingbot.scanner.leaders import leader_flags, momentum_returns, rank_universe

from .test_features import apply_split, make_series


def test_returns_hand_checked_and_dated_t() -> None:
    df = make_series()
    r = momentum_returns(df, windows=(5,))
    assert len(r) == len(df) - 1
    assert list(r["date"]) == list(df["date"].iloc[1:])
    assert list(r["asof_date"]) == list(df["date"].iloc[:-1])
    c = df["close"].to_numpy()
    # row dated df.date[10] uses T-1 = index 9 and 9-5 = index 4
    assert r["ret_5"].iloc[9] == pytest.approx(c[9] / c[4] - 1)
    assert r["ret_5"].iloc[:4].isna().all()


def test_returns_ignore_bars_at_t_and_later() -> None:
    df = make_series()
    base = momentum_returns(df)
    k = 90  # mutate bar index k (= T for the row with index k-1) and everything after
    mut = df.copy()
    mut.loc[k:, ["open", "high", "low", "close"]] *= 3.0
    mut.loc[k:, "volume"] *= 0.1
    got = momentum_returns(mut)
    pd.testing.assert_frame_equal(got.iloc[:k], base.iloc[:k])
    assert not np.allclose(got["ret_21"].iloc[k:], base["ret_21"].iloc[k:])


def test_split_on_t_or_later_changes_nothing_and_inside_window_is_corrected() -> None:
    df = make_series()
    base = momentum_returns(df)
    later = momentum_returns(apply_split(df, 100, 4.0))
    pd.testing.assert_frame_equal(later.iloc[:100], base.iloc[:100])
    # a split inside the window is corrected by split adjustment: identical returns
    pd.testing.assert_frame_equal(later, base)


def test_unknown_splits_refused() -> None:
    df = make_series()
    df["split_ratio"] = np.nan
    with pytest.raises(FeatureError):
        momentum_returns(df)


def _three() -> dict[str, pd.DataFrame]:
    out = {}
    for tk, drift in (("AAA", 0.0), ("BBB", 0.01), ("CCC", 0.02)):
        df = make_series(ticker=tk)
        df["close"] = 100 * (1 + drift) ** np.arange(120)
        df["high"], df["low"], df["open"] = df["close"] * 1.01, df["close"] * 0.99, df["close"]
        out[tk] = df
    return out


def test_rank_orders_by_return_and_reports_population() -> None:
    r = rank_universe(_three(), windows=(5,))
    day = r[r["date"] == r["date"].iloc[-1]].set_index("ticker")
    assert day.loc["CCC", "pct_ret_5"] == pytest.approx(1.0)
    assert day.loc["BBB", "pct_ret_5"] == pytest.approx(2 / 3)
    assert day.loc["AAA", "pct_ret_5"] == pytest.approx(1 / 3)
    assert (day["universe_n_5"] == 3).all()


def test_members_restrict_population() -> None:
    r = rank_universe(_three(), windows=(5,), members=lambda d: {"AAA", "BBB"})
    assert set(r["ticker"]) == {"AAA", "BBB"}
    last = r[r["date"] == r["date"].iloc[-1]].set_index("ticker")
    assert last.loc["BBB", "pct_ret_5"] == pytest.approx(1.0)
    assert (last["universe_n_5"] == 2).all()


def test_leader_flags_need_population_and_top_percentile() -> None:
    r = rank_universe(_three(), windows=(5,))
    small = leader_flags(r, top_pct=0.30, min_universe=200, windows=(5,))
    assert small.isna().all()  # 3 series are never a leader scan
    ok = leader_flags(r, top_pct=0.30, min_universe=3, windows=(5,))
    last = r["date"] == r["date"].iloc[-1]
    flags = dict(zip(r.loc[last, "ticker"], ok[last], strict=True))
    assert flags == {"AAA": False, "BBB": False, "CCC": True}
    with pytest.raises(ValueError):
        leader_flags(r, top_pct=0.0)
