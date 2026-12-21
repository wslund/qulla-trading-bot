"""Resumable bulk daily-bar ingest over a symbol list, on top of data.pipeline.ingest.

Safety: ``plan_fetch`` only computes what would be fetched. ``run_fetch`` performs network
calls through the given provider and must be invoked explicitly (the CLI requires
``--execute``). Real fetches of a broad universe need the user's approval (project rule).

Resume: every finished symbol is appended to ``progress.jsonl`` (one JSON object per line,
flushed per symbol). A rerun with the same (source, start, end) skips symbols already
``ok``; errors are retried. Per-symbol exceptions are recorded, never abort the batch.
Pacing: at least ``min_interval`` seconds between calls (Alpaca's free plan allows 200
requests/minute; 0.35 s keeps a margin).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from tradingbot.data.pipeline import ingest
from tradingbot.data.providers.base import MarketDataProvider
from tradingbot.data.store import ParquetStore

FETCH_VERSION = "1"


@dataclass(frozen=True)
class FetchPlan:
    source: str
    start: date
    end: date
    todo: list[str]
    done: list[str]
    progress_path: Path

    def summary(self) -> dict:
        return {
            "source": self.source,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "to_fetch": len(self.todo),
            "already_done": len(self.done),
            "first": self.todo[:10],
            "progress_file": str(self.progress_path),
        }


def _key(source: str, start: date, end: date) -> str:
    return f"{source}:{start.isoformat()}:{end.isoformat()}"


def read_progress(path: Path) -> dict[str, dict]:
    """Last record per (key, symbol). Torn last lines (crash mid-write) are ignored."""
    out: dict[str, dict] = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        out[f"{r['key']}|{r['symbol']}"] = r
    return out


def plan_fetch(
    symbols: Iterable[str],
    source: str,
    start: date,
    end: date,
    progress_path: Path,
    max_symbols: int | None = None,
) -> FetchPlan:
    prog = read_progress(progress_path)
    k = _key(source, start, end)
    todo, done = [], []
    for s in dict.fromkeys(symbols):  # dedupe, keep order
        if prog.get(f"{k}|{s}", {}).get("status") == "ok":
            done.append(s)
        else:
            todo.append(s)
    if max_symbols is not None:
        todo = todo[:max_symbols]
    return FetchPlan(source, start, end, todo, done, progress_path)


def run_fetch(
    plan: FetchPlan,
    provider: MarketDataProvider,
    store: ParquetStore,
    *,
    min_interval: float = 0.35,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    on_progress: Callable[[dict], None] | None = None,
) -> dict:
    if provider.name != plan.source:
        raise ValueError(f"provider {provider.name!r} does not match plan source {plan.source!r}")
    plan.progress_path.parent.mkdir(parents=True, exist_ok=True)
    k = _key(plan.source, plan.start, plan.end)
    counts = {"ok": 0, "empty": 0, "error": 0}
    last = None
    with plan.progress_path.open("a") as fh:
        for s in plan.todo:
            if last is not None:
                wait = min_interval - (clock() - last)
                if wait > 0:
                    sleep(wait)
            last = clock()
            rec = {
                "key": k,
                "symbol": s,
                "at": datetime.now(UTC).isoformat(),
                "fetch_version": FETCH_VERSION,
            }
            try:
                meta = ingest(provider, store, s, plan.start, plan.end)
                if meta.fetch_rows == 0:
                    rec.update(status="empty", quality=meta.quality_status)
                else:
                    rec.update(
                        status="ok",
                        rows=meta.rows,
                        fetch_rows=meta.fetch_rows,
                        quality=meta.quality_status,
                        actual_end=str(meta.actual_end),
                    )
            except Exception as e:  # noqa: BLE001 - recorded per symbol, batch continues
                rec.update(status="error", error=repr(e)[:300])
            counts[rec["status"]] += 1
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
            fh.flush()
            if on_progress:
                on_progress(rec)
    return counts
