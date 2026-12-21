"""Market-data adapters for the daily workflow.

An adapter answers two questions: which symbols exist in this source, and what are the
normalized daily bars of one symbol (schema in data/schema.py). The workflow never fetches
anything itself; fetching is a separate, explicit step (workflow/fetch.py).

``universe_grade`` says what kind of list the symbols are. ``current_listing`` (today's
listing files) and ``synthetic``/``local_store`` are never a verified historical universe;
the report repeats that grade on every run.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import pandas as pd

from tradingbot.data.store import ParquetStore

GRADE_SYNTHETIC = "synthetic"
GRADE_LOCAL_STORE = "local_store_unverified"
GRADE_CURRENT_LISTING = "current_listing_not_pit"


class MarketData(Protocol):
    source: str
    universe_grade: str

    def symbols(self) -> list[str]: ...

    def bars(self, symbol: str) -> pd.DataFrame: ...


@dataclass
class FrameMarketData:
    """In-memory adapter (synthetic data, tests)."""

    frames: dict[str, pd.DataFrame]
    source: str = "synthetic"
    universe_grade: str = GRADE_SYNTHETIC

    def symbols(self) -> list[str]:
        return sorted(self.frames)

    def bars(self, symbol: str) -> pd.DataFrame:
        return self.frames[symbol].copy()


class StoreMarketData:
    """Reads ``data/processed/daily/<source>/<SYMBOL>.parquet`` through ParquetStore.

    ``symbols`` restricts the list (e.g. to an instrument register); symbols without a
    stored series are reported by the workflow as ``no_data``, not silently dropped.
    """

    def __init__(
        self,
        data_dir: Path,
        source: str,
        symbols: Iterable[str] | None = None,
        universe_grade: str = GRADE_LOCAL_STORE,
    ) -> None:
        self.store = ParquetStore(Path(data_dir))
        self.source = source
        self.universe_grade = universe_grade
        self._symbols = sorted(set(symbols)) if symbols is not None else None

    def symbols(self) -> list[str]:
        if self._symbols is not None:
            return list(self._symbols)
        return sorted(self.store.list_tickers(self.source))

    def bars(self, symbol: str) -> pd.DataFrame:
        return self.store.read_processed(self.source, symbol)
