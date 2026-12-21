"""Cross-sectional momentum ranking ("leader selection"), research feature only.

Qullamaggie documents that he scans for the 1-2 % of stocks that are up the most over
1, 3 and 6 months (QULLAMAGGIE_METHOD.md §B, source S). The rule scanner (rules.py) looks
at one ticker at a time and has no such step. This module adds the measurement, not a
rule: nothing here is read by rules.py, the signal chain or the portfolio engine.

Point-in-time convention (spec §11.2): the row dated T uses closes up to and including
T-1. Returns are ratios of split-adjusted closes, so a split on T or later rescales both
closes equally and cannot change a value for T. Splits *between* the two closes are
corrected by the split adjustment. As in features.py, an as_traded frame without known
split_ratio is refused (FeatureError).

A percentile is only as meaningful as the universe it is computed in. Every ranked row
therefore carries ``universe_n`` (how many series had a value that day), and
``leader_flags`` returns NA when ``universe_n`` is below ``min_universe``. Ranking a pilot
list of surviving tickers is a function test, never a leader scan.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import date

import numpy as np
import pandas as pd

from tradingbot.scanner.features import to_computation_basis

LEADERS_VERSION = "1"
DEFAULT_WINDOWS: tuple[int, ...] = (21, 63, 126)  # ~1, 3 and 6 months of sessions


def momentum_returns(df: pd.DataFrame, windows: Iterable[int] = DEFAULT_WINDOWS) -> pd.DataFrame:
    """One row per bar date T (from the second bar): ``ret_<w>`` = close[T-1]/close[T-1-w] - 1.

    Output columns: date, asof_date, ticker, ret_<w> for each window. NaN where the
    history is shorter than the window.
    """
    windows = tuple(int(w) for w in windows)
    if any(w <= 0 for w in windows):
        raise ValueError("windows must be positive")
    cols = ["date", "asof_date", "ticker", *(f"ret_{w}" for w in windows)]
    if len(df) < 2:
        return pd.DataFrame(columns=cols)
    if not df["date"].is_monotonic_increasing or df["date"].duplicated().any():
        raise ValueError("dates must be sorted and unique")
    adj, _ = to_computation_basis(df)
    close = pd.Series(adj["close"].to_numpy(float))
    out = pd.DataFrame(
        {
            "date": df["date"].iloc[1:].to_numpy(),
            "asof_date": df["date"].iloc[:-1].to_numpy(),
            "ticker": str(df["ticker"].iloc[0]),
        }
    )
    for w in windows:
        ret = (close / close.shift(w) - 1).to_numpy()
        out[f"ret_{w}"] = ret[:-1]  # row for T uses bar index of T-1
    return out[cols]


def rank_universe(
    frames: Mapping[str, pd.DataFrame],
    windows: Iterable[int] = DEFAULT_WINDOWS,
    members: Callable[[date], set[str] | None] | None = None,
) -> pd.DataFrame:
    """Percentile rank of each window's return among the series that have a value on T.

    ``frames`` maps ticker -> normalized daily frame. ``members(T)`` may restrict the
    ranking population per decision day (e.g. a point-in-time universe evaluated at T-1);
    ``None`` from the callable, or no callable, means every series with a value.
    ``pct_ret_<w>`` lies in (0, 1]; 1.0 is the strongest. Ties share the average rank.
    ``universe_n_<w>`` is the population size used for that window on that day.
    """
    windows = tuple(int(w) for w in windows)
    parts = [momentum_returns(df, windows) for df in frames.values() if len(df) >= 2]
    cols = ["date", "asof_date", "ticker"]
    for w in windows:
        cols += [f"ret_{w}", f"pct_ret_{w}", f"universe_n_{w}"]
    if not parts:
        return pd.DataFrame(columns=cols)
    long = pd.concat(parts, ignore_index=True)
    if members is not None:
        keep = []
        for d, tk in zip(long["date"], long["ticker"], strict=True):
            m = members(d)
            keep.append(True if m is None else tk in m)
        long = long[np.asarray(keep, dtype=bool)].reset_index(drop=True)
    for w in windows:
        col = f"ret_{w}"
        grp = long.groupby("date")[col]
        long[f"pct_ret_{w}"] = grp.rank(method="average", pct=True)
        long[f"universe_n_{w}"] = grp.transform("count").astype(int)
    long = long.sort_values(["date", "ticker"], kind="mergesort").reset_index(drop=True)
    return long[cols]


def leader_flags(
    ranked: pd.DataFrame,
    top_pct: float = 0.02,
    min_universe: int = 200,
    windows: Iterable[int] = DEFAULT_WINDOWS,
) -> pd.Series:
    """True when any window's percentile is within the top ``top_pct``; NA when no window
    has a value or every window with a value has ``universe_n < min_universe``.

    ``top_pct = 0.02`` and the 1/3/6-month windows mirror the documented scan; the
    population size behind a 'top 2 %' is not documented and ``min_universe`` is ours.
    """
    if not 0 < top_pct <= 1:
        raise ValueError("top_pct must be in (0, 1]")
    windows = tuple(int(w) for w in windows)
    result = []
    for _, row in ranked.iterrows():
        usable = [
            row[f"pct_ret_{w}"]
            for w in windows
            if pd.notna(row[f"pct_ret_{w}"]) and row[f"universe_n_{w}"] >= min_universe
        ]
        result.append(pd.NA if not usable else any(p > 1 - top_pct for p in usable))
    return pd.Series(pd.array(result, dtype="boolean"), index=ranked.index, name="is_leader")
