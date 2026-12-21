"""Deterministic synthetic US-style market for demos and integration tests.

Not market data. Bars sit on real XNYS sessions so the calendar quality check applies.
Planted structures (names say what they are):

- ``BRK<n>``  run-up of ~60 % then a tightening, rising consolidation ending on asof
- ``EP<n>``   months of sideways action, then a >=10 % gap on asof with heavy volume
- ``PAR<n>``  parabolic run: +~120 % over the last 10 sessions, up every day
- ``DROP<n>`` parabolic decline: -~55 % over the last 4 sessions (parabolic long context)
- ``S<nnn>``  random walks with heterogeneous drift (the 'market')
- data faults: ``XSTALE`` (ends early), ``XSHORT`` (40 bars), ``XTHIN`` (illiquid),
  ``XSPLIT`` (split-like jump with unknown split data)
- index ``SYNIDX`` (gentle uptrend)
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from tradingbot.data.quality import trading_sessions
from tradingbot.data.schema import AS_TRADED, NORMALIZED_COLUMNS
from tradingbot.workflow.marketdata import FrameMarketData

INDEX_SYMBOL = "SYNIDX"


def _frame(sym: str, dates, close, rng, rng_pct, volume, split_ratio=1.0) -> pd.DataFrame:
    close = np.asarray(close, float)
    rng_pct = np.broadcast_to(np.asarray(rng_pct, float), close.shape)
    u = rng.uniform(0.3, 1.0, (2, len(close)))
    high = close * (1 + rng_pct * u[0])
    low = close * (1 - rng_pct * u[1])
    prev = np.concatenate([[close[0]], close[:-1]])
    opn = np.clip(prev * (1 + rng.normal(0, 0.003, len(close))), low, high)
    return pd.DataFrame(
        {
            "date": [d.date() for d in dates],
            "ticker": sym,
            "open": opn,
            "high": high,
            "low": low,
            "close": close,
            "volume": np.asarray(volume, float),
            "adj_close": close,
            "adj_factor": 1.0,
            "split_ratio": split_ratio,
            "dividend": 0.0,
            "source": "synthetic",
            "price_basis": AS_TRADED,
        }
    )[NORMALIZED_COLUMNS]


def _walk(rng, n, start, drift, vol) -> np.ndarray:
    return start * np.cumprod(1 + rng.normal(drift, vol, n))


def _breakout(rng, n) -> tuple[np.ndarray, np.ndarray]:
    base = _walk(rng, n - 45, 30.0, 0.0008, 0.012)
    p0 = base[-1]
    run = p0 * np.linspace(1.0, 1.62, 21)[1:] * (1 + rng.normal(0, 0.004, 20))
    peak = p0 * 1.65
    run[-1] = peak
    k = np.arange(25)
    pull = np.concatenate([np.linspace(0.985, 0.93, 5), np.linspace(0.935, 0.975, 20)])
    cons = peak * pull * (1 + rng.normal(0, 0.002, 25))
    close = np.concatenate([base, run, cons])
    rng_pct = np.concatenate([np.full(n - 45, 0.025), np.full(20, 0.035), 0.035 - 0.026 * k / 24])
    return close, rng_pct


def synthetic_market(asof: date, n_stocks: int = 300, n_bars: int = 300, seed: int = 7):
    """Return a FrameMarketData ending on ``asof`` (must be an XNYS session)."""
    sessions = trading_sessions("XNYS", pd.Timestamp(asof) - pd.Timedelta(days=900), asof)
    if len(sessions) == 0 or sessions[-1].date() != asof:
        raise ValueError(f"{asof} is not an XNYS session")
    dates = sessions[-n_bars:]
    rng = np.random.default_rng(seed)
    frames: dict[str, pd.DataFrame] = {}

    def vol(level=1.5e6, n=n_bars):
        return rng.integers(int(level * 0.7), int(level * 1.3), n)

    for i in range(n_stocks):
        drift = rng.normal(0.0004, 0.0012)
        close = _walk(rng, n_bars, rng.uniform(15, 120), drift, rng.uniform(0.012, 0.03))
        frames[f"S{i:03d}"] = _frame(f"S{i:03d}", dates, close, rng, 0.025, vol())

    for i in range(3):
        close, rp = _breakout(rng, n_bars)
        v = vol(2e6)
        v[-25:] = (v[-25:] * np.linspace(1.0, 0.5, 25)).astype(int)  # volume dries up
        frames[f"BRK{i}"] = _frame(f"BRK{i}", dates, close, rng, rp, v)

    for i in range(2):
        close = _walk(rng, n_bars, 40.0, 0.0, 0.008)
        close[-1] = close[-2] * 1.16
        f = _frame(f"EP{i}", dates, close, rng, 0.02, vol())
        f.loc[f.index[-1], "open"] = close[-2] * 1.14
        f.loc[f.index[-1], "low"] = min(close[-2] * 1.12, close[-1] * 0.98)
        f.loc[f.index[-1], "high"] = max(f["high"].iloc[-1], close[-1] * 1.02)
        f.loc[f.index[-1], "volume"] = 9e6
        frames[f"EP{i}"] = f

    for i in range(2):
        close = _walk(rng, n_bars, 20.0, 0.0005, 0.015)
        close[-10:] = close[-11] * np.cumprod(np.full(10, 1.085))
        frames[f"PAR{i}"] = _frame(f"PAR{i}", dates, close, rng, 0.04, vol(3e6))

    close = _walk(rng, n_bars, 50.0, 0.003, 0.02)
    close[-4:] = close[-5] * np.cumprod(np.full(4, 0.82))
    frames["DROP0"] = _frame("DROP0", dates, close, rng, 0.05, vol(3e6))

    idx = _walk(rng, n_bars, 400.0, 0.0007, 0.008)
    frames[INDEX_SYMBOL] = _frame(INDEX_SYMBOL, dates, idx, rng, 0.01, vol(5e7))

    frames["XSTALE"] = _frame(
        "XSTALE", dates[:-5], _walk(rng, n_bars - 5, 30, 0, 0.01), rng, 0.02, vol(n=n_bars - 5)
    )
    frames["XSHORT"] = _frame(
        "XSHORT", dates[-40:], _walk(rng, 40, 30, 0, 0.01), rng, 0.02, vol(n=40)
    )
    frames["XTHIN"] = _frame(
        "XTHIN", dates, _walk(rng, n_bars, 3.0, 0.002, 0.02), rng, 0.03, vol(20_000)
    )
    c = _walk(rng, n_bars, 80.0, 0.001, 0.01)
    c[150:] = c[150:] / 4  # 4:1 split, source has no split data
    v = vol()
    v[150:] = v[150:] * 4
    frames["XSPLIT"] = _frame("XSPLIT", dates, c, rng, 0.02, v, split_ratio=np.nan)
    return FrameMarketData(frames)
