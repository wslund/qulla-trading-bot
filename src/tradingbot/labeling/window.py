"""Point-in-time OHLCV windows for blind labelling and pattern models.

scanner/plot.py is a review tool: it shows bars after T (greyed), the rule verdicts, and
prices split-adjusted with the *whole* series' split list. All three are fine for checking
the scanner and all three contaminate a label or a training example:

- bars after T show the outcome;
- the PASS/FAIL box anchors the labeller on the scanner it is supposed to be compared with;
- absolute split-adjusted prices before T are scaled by splits that happen later, and a
  later split is itself a hint that the stock went up.

``pit_window`` removes all three: only bars strictly before the decision day T, split
adjustment computed on the series cut at T-1 (so later splits do not exist), prices
divided by close[T-1] and volume divided by the window's median volume. What remains is
the shape a trader would have seen before the open of T. ``blind_view`` drops ticker and
dates; ``window_id`` lets labels be joined back without showing identity to the labeller.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from tradingbot.scanner.features import to_computation_basis

WINDOW_VERSION = "1"


class WindowError(ValueError):
    """The window cannot be built point-in-time from this input."""


@dataclass(frozen=True)
class PitWindow:
    window_id: str
    ticker: str
    decision_date: date  # T; no bar on or after T is used
    asof_date: date  # T-1, the last bar in the window
    bars: int
    open: np.ndarray  # all prices divided by close[T-1]
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray  # divided by median volume in the window
    splits_in_window: int
    window_version: str = WINDOW_VERSION

    def blind_view(self) -> pd.DataFrame:
        """Shape only: bar index relative to T (-bars..-1), no ticker, no dates."""
        return pd.DataFrame(
            {
                "bar": np.arange(-self.bars, 0),
                "open": self.open,
                "high": self.high,
                "low": self.low,
                "close": self.close,
                "volume": self.volume,
            }
        )


def make_window_id(ticker: str, decision_date: date, bars: int) -> str:
    raw = f"{ticker}|{decision_date.isoformat()}|{bars}|w{WINDOW_VERSION}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def pit_window(series: pd.DataFrame, decision_date: date, bars: int = 120) -> PitWindow:
    """The ``bars`` bars strictly before ``decision_date``, normalised as described above.

    Raises WindowError when fewer than ``bars`` bars precede T, and FeatureError (from
    features.to_computation_basis) when splits are unknown or the basis is unsupported.
    """
    if bars < 2:
        raise WindowError("bars must be >= 2")
    if series.empty:
        raise WindowError("empty series")
    dates = pd.to_datetime(series["date"])
    if not dates.is_monotonic_increasing or dates.duplicated().any():
        raise WindowError("dates must be sorted and unique")
    t = pd.Timestamp(decision_date)
    before = series[(dates < t).to_numpy()].reset_index(drop=True)
    if len(before) < bars:
        raise WindowError(f"only {len(before)} bars before {decision_date}, need {bars}")
    # Split adjustment on the cut series: splits on T or later are not in it.
    adj, _ = to_computation_basis(before)
    win = adj.iloc[-bars:].reset_index(drop=True)
    ref = float(win["close"].iloc[-1])
    vol = win["volume"].to_numpy(float)
    vol_ref = float(np.median(vol))
    if not ref > 0:
        raise WindowError("close[T-1] must be positive")
    splits = before["split_ratio"].iloc[-bars:] if "split_ratio" in before else pd.Series([])
    ticker = str(series["ticker"].iloc[0])
    return PitWindow(
        window_id=make_window_id(ticker, t.date(), bars),
        ticker=ticker,
        decision_date=t.date(),
        asof_date=pd.Timestamp(before["date"].iloc[-1]).date(),
        bars=bars,
        open=win["open"].to_numpy(float) / ref,
        high=win["high"].to_numpy(float) / ref,
        low=win["low"].to_numpy(float) / ref,
        close=win["close"].to_numpy(float) / ref,
        volume=vol / vol_ref if vol_ref > 0 else np.full(bars, np.nan),
        splits_in_window=int((splits.fillna(1.0) != 1.0).sum()),
    )
