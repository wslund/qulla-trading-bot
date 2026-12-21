"""Blind point-in-time windows and the label schema."""

from datetime import UTC, date, datetime

import numpy as np
import pandas as pd
import pytest

from tradingbot.labeling.labels import (
    LabelError,
    SetupLabel,
    labels_frame,
    training_exclusions,
)
from tradingbot.labeling.window import WindowError, make_window_id, pit_window

from .test_features import apply_split, make_series


def _t(df: pd.DataFrame, i: int) -> date:
    return df["date"].iloc[i]


def test_window_uses_only_bars_before_t_and_is_normalised() -> None:
    df = make_series()
    w = pit_window(df, _t(df, 100), bars=60)
    assert w.asof_date == _t(df, 99)
    assert w.close[-1] == pytest.approx(1.0)
    c = df["close"].to_numpy()
    np.testing.assert_allclose(w.close, c[40:100] / c[99])
    assert np.median(w.volume) == pytest.approx(1.0)
    assert w.window_id == make_window_id("SYN", _t(df, 100), 60)


def test_window_ignores_bars_at_t_and_later() -> None:
    df = make_series()
    base = pit_window(df, _t(df, 100), bars=60)
    mut = df.copy()
    mut.loc[100:, ["open", "high", "low", "close"]] *= 5.0
    mut.loc[100:, "volume"] *= 9.0
    got = pit_window(mut, _t(df, 100), bars=60)
    for col in ("open", "high", "low", "close", "volume"):
        np.testing.assert_array_equal(getattr(got, col), getattr(base, col))


def test_later_split_invisible_and_split_inside_window_corrected() -> None:
    df = make_series()
    base = pit_window(df, _t(df, 100), bars=60)
    later = pit_window(apply_split(df, 100, 10.0), _t(df, 100), bars=60)
    np.testing.assert_allclose(later.close, base.close)
    inside = pit_window(apply_split(df, 80, 2.0), _t(df, 100), bars=60)
    np.testing.assert_allclose(inside.close, base.close)
    np.testing.assert_allclose(inside.volume, base.volume)
    assert inside.splits_in_window == 1 and later.splits_in_window == 0


def test_blind_view_hides_identity() -> None:
    df = make_series()
    view = pit_window(df, _t(df, 100), bars=30).blind_view()
    assert list(view.columns) == ["bar", "open", "high", "low", "close", "volume"]
    assert view["bar"].iloc[0] == -30 and view["bar"].iloc[-1] == -1


def test_window_refuses_short_history_and_unknown_splits() -> None:
    df = make_series()
    with pytest.raises(WindowError):
        pit_window(df, _t(df, 10), bars=60)
    bad = df.copy()
    bad["split_ratio"] = np.nan
    with pytest.raises(ValueError):
        pit_window(bad, _t(df, 100), bars=60)


def _label(**kw) -> SetupLabel:
    base = dict(
        window_id="abc",
        labeler="L1",
        setup_type="breakout",
        quality=4,
        maturity="ready",
        labeled_at=datetime(2026, 12, 21, tzinfo=UTC),
        saw_future_bars=False,
        saw_scanner_result=False,
    )
    base.update(kw)
    return SetupLabel(**base)


def test_label_validation() -> None:
    assert training_exclusions(_label()) == []
    for bad in (
        dict(setup_type="cup"),
        dict(maturity="late"),
        dict(quality=6),
        dict(quality=None),
        dict(setup_type="none", quality=3),
        dict(labeled_at=datetime(2026, 12, 21)),
        dict(window_id=""),
    ):
        with pytest.raises(LabelError):
            _label(**bad)


def test_contaminated_labels_are_flagged_and_no_outcome_columns() -> None:
    lab = _label(saw_future_bars=True, saw_scanner_result=True)
    assert training_exclusions(lab) == ["label_saw_future_bars", "label_anchored_on_scanner"]
    frame = labels_frame([lab, _label(setup_type="unsure", quality=None)])
    assert frame["training_exclusions"].iloc[1] == "label_unsure"
    forbidden = {"r_multiple", "pnl", "outcome", "return", "exit_reason"}
    assert not forbidden & set(frame.columns)
