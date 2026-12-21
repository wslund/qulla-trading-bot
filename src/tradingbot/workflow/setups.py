"""Setup detectors for one decision day: Breakout (existing scanner), Episodic Pivot,
Parabolic Short and Parabolic Long.

Convention: the workflow runs after the close of day D and plans for the next session
D+1. Every detector here reads bars <= D only. Tags (docs/QULLAMAGGIE_METHOD.md):
[D] documented, [T] interpretation, [A] approximation, [H] hypothesis.

Status of each setup is explicit (``SETUP_STATUS``). Where the documented method needs
data we do not have (intraday opening range, pre-market volume, news/catalyst, market
cap, short availability on ISK) the detector still runs on daily bars, and every hit
carries flags that say what is missing. A detected EP or parabolic is a *review item*,
never an order.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from tradingbot.scanner.features import compute_features, to_computation_basis
from tradingbot.scanner.levels import LevelsError, compute_levels
from tradingbot.scanner.rules import Thresholds, apply_rules
from tradingbot.workflow.prepare import with_next_session

BREAKOUT = "breakout"
EP = "episodic_pivot"
PARABOLIC_SHORT = "parabolic_short"
PARABOLIC_LONG = "parabolic_long"

SETUP_STATUS: dict[str, tuple[str, str]] = {
    BREAKOUT: (
        "partial",
        "Daglig regelscanner (spec v0.2.1) + nivåer. Dokumenterad entry är ORH intradag; "
        "här används dagligt stoppköp över breakoutnivån [A].",
    ),
    EP: (
        "partial",
        "Gap >=10 % [D] och dagsvolym >=3x snitt [A] på dag D. Saknas: pre-market/5-10 min-"
        "volym (minutdata), katalysator/nyheter, fundamenta. Dokumenterad ORH-entry på "
        "gapdagen har passerat; planen är en uppföljningsentry [A].",
    ),
    PARABOLIC_SHORT: (
        "signal_only",
        "Uppgång >=50 % på <=20 sessioner och >=3 raka uppdagar [D, storbolagsnivå]. "
        "Saknas: börsvärde (småbolag kräver 300 %+), intradag (ORL/VWAP), blankning på "
        "ISK ej verifierad (Q-012). Aldrig körbar.",
    ),
    PARABOLIC_LONG: (
        "signal_only",
        "Fall >=50 % på <=5 sessioner [D]. Entry ORH/första gröna 5-min kräver intradag. "
        "Aldrig körbar i denna version.",
    ),
}


@dataclass(frozen=True)
class SetupParams:
    thresholds: Thresholds = field(default_factory=Thresholds)
    near_miss_max_failed: int = 1  # breakout rows failing <= this many rules -> watch
    ep_min_gap: float = 0.10  # [D]
    ep_min_rel_volume: float = 3.0  # [A] daily proxy for "huge volume early"
    ep_volume_window: int = 50  # [T]
    ep_neglect_max_ret_126: float = 0.25  # [A] "has not rallied" proxy (preference flag)
    ep_recent_window: int = 63  # [A] "avoid a new EP shortly after an earlier EP"
    par_short_min_run: float = 0.50  # [D] lower bound for large caps
    par_short_max_bars: int = 20  # [T] "days to weeks"
    par_short_min_up_days: int = 3  # [D]
    par_long_min_drop: float = 0.50  # [D]
    par_long_max_bars: int = 5  # [T] "a few days"


@dataclass
class Setup:
    ticker: str
    setup: str
    side: str  # long / short
    decision_date: date  # D+1
    asof_date: date  # D
    entry_ref: float  # reference trigger, as-traded units of D
    stop_ref: float  # reference stop before ADR cap
    adr20: float
    executable: bool
    flags: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    targets: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k not in ("metrics", "targets")}
        d["flags"] = ",".join(self.flags)
        d.update({f"m_{k}": v for k, v in self.metrics.items()})
        d.update({f"t_{k}": v for k, v in self.targets.items()})
        return d


def _adr20(df: pd.DataFrame) -> float:
    tail = df.iloc[-20:]
    return float((tail["high"] / tail["low"] - 1).mean())


def _adjusted(df: pd.DataFrame) -> pd.DataFrame:
    adj, _ = to_computation_basis(df)
    return adj


# ---------------------------------------------------------------- breakout (existing)
# The last feature row reads at most prior_move_window (63) bars back for the peak, plus
# SMA20 (19 more) for closes-below-SMA20 inside the window, and SMA50 + 10-bar slope (60).
# 130 bars cover that with margin; test_workflow checks equality with the full history.
FEATURE_TAIL = 130


def breakout_row(df: pd.DataFrame, next_session: date, th: Thresholds) -> pd.Series:
    """Feature + rule row for D+1 from the existing scanner (bars <= D)."""
    tail = df.iloc[-FEATURE_TAIL:].reset_index(drop=True)
    feats = compute_features(with_next_session(tail, next_session))
    return apply_rules(feats.iloc[[-1]].reset_index(drop=True), th).iloc[0]


def detect_breakout(
    df: pd.DataFrame, asof: date, next_session: date, p: SetupParams
) -> tuple[Setup | None, pd.Series]:
    row = breakout_row(df, next_session, p.thresholds)
    if not bool(row["is_candidate"]):
        return None, row
    try:
        lv = compute_levels(with_next_session(df, next_session), row)
    except LevelsError as e:
        row = row.copy()
        row["levels_error"] = str(e)
        return None, row
    s = Setup(
        ticker=str(row["ticker"]),
        setup=BREAKOUT,
        side="long",
        decision_date=next_session,
        asof_date=asof,
        entry_ref=lv.breakout_level_at,
        stop_ref=lv.low_prev_at,
        adr20=float(row["adr20"]),
        executable=True,
        flags=["entry_daily_stop_not_orh"],
        metrics={
            "prior_move": float(row["prior_move_pct"]),
            "consol_days": int(row["consol_days"]),
            "tightness": float(row["consol_tightness"]),
            "depth": float(row["consol_depth"]),
            "pct_below_high": float(row["consol_pct_below_high"]),
            "closes_below_sma20": int(row["consol_closes_below_sma20"]),
            "higher_lows": bool(row["consol_higher_lows"]),
            "candidate_id": row["candidate_id"],
        },
    )
    return s, row


# ---------------------------------------------------------------- episodic pivot
def detect_ep(df: pd.DataFrame, asof: date, next_session: date, p: SetupParams) -> Setup | None:
    """EP on day D measured on daily bars. Ratios use split-adjusted prices."""
    n = len(df)
    if n < p.ep_volume_window + 2:
        return None
    adj = _adjusted(df)
    o, c = adj["open"].to_numpy(float), adj["close"].to_numpy(float)
    v = adj["volume"].to_numpy(float)
    gap = o[-1] / c[-2] - 1
    avg_vol = float(np.mean(v[-1 - p.ep_volume_window : -1]))
    rel_vol = v[-1] / avg_vol if avg_vol > 0 else np.nan
    if not (gap >= p.ep_min_gap and rel_vol >= p.ep_min_rel_volume):
        return None
    flags = ["catalyst_unverified", "early_volume_unverified", "gap_day_orh_passed"]
    ret_126 = c[-2] / c[max(0, n - 2 - 126)] - 1
    if ret_126 <= p.ep_neglect_max_ret_126:
        flags.append("neglected_prior")  # preference [D], measured [A]
    else:
        flags.append("already_rallied")
    # earlier gap >= min_gap with relative volume within the recent window, excluding D
    lo = max(p.ep_volume_window + 1, n - 1 - p.ep_recent_window)
    for i in range(lo, n - 1):
        g = o[i] / c[i - 1] - 1
        av = np.mean(v[i - p.ep_volume_window : i])
        if g >= p.ep_min_gap and av > 0 and v[i] / av >= p.ep_min_rel_volume:
            flags.append("second_ep_recent")
            break
    raw = df.iloc[-1]
    return Setup(
        ticker=str(raw["ticker"]),
        setup=EP,
        side="long",
        decision_date=next_session,
        asof_date=asof,
        entry_ref=float(raw["high"]),  # follow-up: buy over the gap-day high [A]
        stop_ref=float(raw["low"]),  # gap-day low [D for gap day]
        adr20=_adr20(df.iloc[:-1]),  # ADR before the gap day
        executable=True,
        flags=flags,
        metrics={
            "gap": float(gap),
            "rel_volume": float(rel_vol),
            "ret_126_before": float(ret_126),
            "close_vs_open": float(c[-1] / o[-1] - 1),
        },
    )


# ---------------------------------------------------------------- parabolic
def _consecutive_up(c: np.ndarray) -> int:
    k = 0
    for i in range(len(c) - 1, 0, -1):
        if c[i] > c[i - 1]:
            k += 1
        else:
            break
    return k


def detect_parabolic_short(
    df: pd.DataFrame, asof: date, next_session: date, p: SetupParams
) -> Setup | None:
    adj = _adjusted(df)
    c = adj["close"].to_numpy(float)
    if len(c) < max(p.par_short_max_bars, 20) + 1:
        return None
    window = c[-1 - p.par_short_max_bars :]
    run = c[-1] / window.min() - 1
    up = _consecutive_up(c)
    if not (run >= p.par_short_min_run and up >= p.par_short_min_up_days):
        return None
    raw = df.iloc[-1]
    # targets: 10/20-day SMA at D [D], as-traded units of D (adj == raw at the last bar)
    sma10, sma20 = float(np.mean(c[-10:])), float(np.mean(c[-20:]))
    return Setup(
        ticker=str(raw["ticker"]),
        setup=PARABOLIC_SHORT,
        side="short",
        decision_date=next_session,
        asof_date=asof,
        entry_ref=float(raw["low"]),  # reference only: documented entry is ORL of D+1
        stop_ref=float(raw["high"]),  # reference only: documented stop is HOD of D+1
        adr20=_adr20(df),
        executable=False,
        flags=[
            "short_on_isk_unverified_q012",
            "intraday_required_orl_vwap",
            "cap_class_unknown_smallcap_needs_300pct",
        ],
        metrics={"run": float(run), "up_days": int(up)},
        targets={"sma10": sma10, "sma20": sma20},
    )


def detect_parabolic_long(
    df: pd.DataFrame, asof: date, next_session: date, p: SetupParams
) -> Setup | None:
    adj = _adjusted(df)
    c = adj["close"].to_numpy(float)
    if len(c) < p.par_long_max_bars + 1:
        return None
    drop = c[-1] / c[-1 - p.par_long_max_bars :].max() - 1
    if drop > -p.par_long_min_drop:
        return None
    raw = df.iloc[-1]
    return Setup(
        ticker=str(raw["ticker"]),
        setup=PARABOLIC_LONG,
        side="long",
        decision_date=next_session,
        asof_date=asof,
        entry_ref=float(raw["high"]),  # reference only: documented entry is ORH of D+1
        stop_ref=float(raw["low"]),  # reference only: documented stop is LOD of D+1
        adr20=_adr20(df),
        executable=False,
        flags=["intraday_required_orh"],
        metrics={"drop": float(drop)},
    )
