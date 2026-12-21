"""Per-series data preparation and quality gating for one decision day.

The workflow runs after the close of ``asof`` (day D) and plans for the next XNYS session
(D+1). Every series is cut at D (bars after D are dropped and counted, so a replay of an
old day cannot see the future), quality-checked, and either accepted or rejected with one
explicit reason. Nothing is filled in.

Split policy for as-traded series whose source has no split data (Alpaca raw):
- ``require``      reject (``splits_unknown``) - the safe default of features.py;
- ``infer_clean``  accept with split_ratio = 1.0 only if no split-like jump exists in the
                   kept history; otherwise reject (``split_like_jump_unknown_splits``).
                   Accepted rows are flagged ``splits_assumed_none``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from tradingbot.data.quality import FAIL, _is_split_like, check_quality

SPLIT_POLICIES = ("require", "infer_clean")


@dataclass(frozen=True)
class PrepareParams:
    min_bars: int = 64  # prior-move window (63) + 1
    keep_bars: int = 300  # history kept for features/ranking (126-day returns need 127)
    min_price: float | None = 2.0  # [T] not documented; liquidity floor
    min_dollar_volume: float | None = 2_000_000.0  # [T] "too thin" = low $ volume (S-k)
    split_policy: str = "require"
    jump_tolerance: float = 0.4


@dataclass
class SeriesStatus:
    symbol: str
    accepted: bool
    reason: str = ""  # first rejection reason, empty when accepted
    bars: int = 0
    last_date: date | None = None
    quality: str = ""  # OK / WARN / FAIL from data.quality
    flags: list[str] = field(default_factory=list)
    dropped_after_asof: int = 0
    close: float | None = None
    dollar_volume_20d: float | None = None


def _split_like_jumps(df: pd.DataFrame, tol: float) -> int:
    c = df["close"].to_numpy(float)
    v = df["volume"].to_numpy(float)
    if len(c) < 2:
        return 0
    r = c[1:] / c[:-1]
    vr = v[1:] / np.where(v[:-1] == 0, np.nan, v[:-1])
    big = (r > 1 + tol) | (r < 1 - tol)
    return int(sum(_is_split_like(r[i], vr[i]) for i in np.flatnonzero(big)))


def prepare_series(
    symbol: str, df: pd.DataFrame | None, asof: date, p: PrepareParams
) -> tuple[SeriesStatus, pd.DataFrame | None]:
    """(status, frame cut at asof and ready for features) - frame is None when rejected."""
    if p.split_policy not in SPLIT_POLICIES:
        raise ValueError(f"split_policy must be one of {SPLIT_POLICIES}")
    st = SeriesStatus(symbol, False)
    if df is None or df.empty:
        st.reason = "no_data"
        return st, None
    df = df.sort_values("date").reset_index(drop=True)
    dates = pd.to_datetime(df["date"]).dt.date
    st.dropped_after_asof = int((dates > asof).sum())
    df = df[(dates <= asof).to_numpy()].reset_index(drop=True)
    if df.empty:
        st.reason = "no_data_before_asof"
        return st, None
    df = df.iloc[-p.keep_bars :].reset_index(drop=True)
    st.bars = len(df)
    st.last_date = pd.Timestamp(df["date"].iloc[-1]).date()
    st.close = float(df["close"].iloc[-1])
    dv = df["close"].to_numpy(float)[-20:] * df["volume"].to_numpy(float)[-20:]
    st.dollar_volume_20d = float(np.median(dv))
    if st.last_date != asof:
        st.reason = "stale_no_bar_on_asof"
        return st, None
    rep = check_quality(df, jump_tolerance=p.jump_tolerance)
    st.quality = rep.status
    if rep.status == FAIL:
        st.reason = "quality_fail"
        st.flags = [i for i in rep.issues if i.startswith(FAIL)][:3]
        return st, None
    if len(df) < p.min_bars:
        st.reason = "insufficient_history"
        return st, None
    if str(df["price_basis"].iloc[0]) == "as_traded" and df["split_ratio"].isna().any():
        if p.split_policy == "require":
            st.reason = "splits_unknown"
            return st, None
        if _split_like_jumps(df, p.jump_tolerance):
            st.reason = "split_like_jump_unknown_splits"
            return st, None
        df = df.copy()
        df["split_ratio"] = df["split_ratio"].fillna(1.0)
        df["dividend"] = df["dividend"].fillna(0.0)
        st.flags.append("splits_assumed_none")
    if p.min_price is not None and st.close < p.min_price:
        st.reason = "below_min_price"
        return st, None
    if p.min_dollar_volume is not None and st.dollar_volume_20d < p.min_dollar_volume:
        st.reason = "illiquid"
        return st, None
    if rep.status != "OK":
        st.flags.append(f"quality_{rep.status.lower()}")
    st.accepted = True
    return st, df


def with_next_session(df: pd.DataFrame, next_session: date) -> pd.DataFrame:
    """Append a placeholder bar dated ``next_session`` so that the feature/rank/regime row
    for the decision day exists. Every module computes the row for T from bars <= T-1
    (proven by their tests), so the placeholder's values are never read; split_ratio 1.0
    means 'no split known for T' and is reported as an assumption."""
    ph = df.iloc[[-1]].copy()
    ph["date"] = next_session
    ph["split_ratio"] = 1.0
    ph["dividend"] = 0.0
    return pd.concat([df, ph], ignore_index=True)
