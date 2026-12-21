"""Market context and momentum leaders for one decision day.

Market context is reported, not gated, unless the caller names a regime variant (all
variants are hypotheses, scanner/regime.py). Breadth is measured on the accepted universe
at the close of D; its meaning depends on that universe (see universe_grade).

Leaders: cross-sectional 1/3/6-month ranking from scanner/leaders.py ([D] scan for the
1-2 % strongest). The row for D+1 uses closes <= D. When the population is below
``min_universe`` a 'top 2 %' has no meaning; the workflow then lists the top-N by
composite percentile and flags the list ``small_universe``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from tradingbot.scanner.features import to_computation_basis
from tradingbot.scanner.leaders import DEFAULT_WINDOWS, leader_flags, rank_universe
from tradingbot.scanner.regime import VARIANTS, evaluate_variant, regime_features
from tradingbot.workflow.prepare import with_next_session


@dataclass(frozen=True)
class LeaderParams:
    top_pct: float = 0.02  # [D] 1-2 %
    min_universe: int = 200  # ours (leaders.py)
    fallback_top_n: int = 20  # [A] when the universe is too small for percentiles


def market_context(
    index_df: pd.DataFrame | None, frames: Mapping[str, pd.DataFrame], next_session: date
) -> dict:
    ctx: dict = {"index": None, "variants": {}, "breadth": {}}
    if index_df is not None and len(index_df) >= 60:
        reg = regime_features(with_next_session(index_df, next_session)).iloc[-1]
        ctx["index"] = {
            "ticker": str(reg["index_ticker"]),
            "asof_date": str(pd.Timestamp(reg["asof_date"]).date()),
            **{
                k: float(reg[k])
                for k in (
                    "close_vs_sma10",
                    "close_vs_sma20",
                    "close_vs_sma50",
                    "sma10_vs_sma20",
                    "sma10_slope5",
                    "sma20_slope5",
                )
            },
        }
        ctx["variants"] = {v: evaluate_variant(reg, v) for v in VARIANTS}
    above20 = above50 = high20 = up = n = 0
    for df in frames.values():
        if len(df) < 51:
            continue
        c = to_computation_basis(df)[0]["close"].to_numpy(float)
        if len(c) < 51:
            continue
        n += 1
        above20 += c[-1] > c[-20:].mean()
        above50 += c[-1] > c[-50:].mean()
        high20 += c[-1] >= c[-20:].max()
        up += c[-1] > c[-2]
    if n:
        ctx["breadth"] = {
            "n": n,
            "pct_above_sma20": above20 / n,
            "pct_above_sma50": above50 / n,
            "pct_new_20d_high": high20 / n,
            "pct_up_day": up / n,
        }
    ctx["state"] = _state(ctx)
    return ctx


def _state(ctx: dict) -> str:
    """Plain-language label [A]: counts hypothesis variants and breadth, no gating."""
    votes = [v for v in ctx["variants"].values() if v is not None]
    b = ctx["breadth"].get("pct_above_sma50")
    if not votes and b is None:
        return "okänt"
    score = (sum(votes) / len(votes) if votes else 0.5) + ((b - 0.5) if b is not None else 0)
    if score >= 0.75:
        return "stark"
    if score >= 0.4:
        return "neutral"
    return "svag"


def rank_leaders(
    frames: Mapping[str, pd.DataFrame], next_session: date, p: LeaderParams
) -> tuple[pd.DataFrame, bool]:
    """Ranking table for D+1 sorted strongest first, and ``small_universe``."""
    ext = {k: with_next_session(v, next_session) for k, v in frames.items()}
    ranked = rank_universe(ext)
    day = ranked[ranked["date"] == next_session].reset_index(drop=True)
    if day.empty:
        return day, True
    pcts = [f"pct_ret_{w}" for w in DEFAULT_WINDOWS]
    day["composite"] = day[pcts].mean(axis=1, skipna=True)
    day["best_pct"] = day[pcts].max(axis=1, skipna=True)
    flags = leader_flags(day, top_pct=p.top_pct, min_universe=p.min_universe)
    day["is_leader"] = flags
    n = int(day[[f"universe_n_{w}" for w in DEFAULT_WINDOWS]].max(axis=1).max())
    small = n < p.min_universe
    day = day.sort_values(["composite", "ticker"], ascending=[False, True]).reset_index(drop=True)
    day["rank"] = np.arange(1, len(day) + 1)
    if small:
        day["is_leader"] = day["rank"] <= p.fallback_top_n
    day["is_leader"] = day["is_leader"].fillna(False).astype(bool)
    return day, small
