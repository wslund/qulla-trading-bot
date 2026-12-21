"""Persistent watchlist (JSON).

An entry qualifies on a day for one or more reasons: a detected setup, a breakout near
miss (one rule short), or momentum leadership. Entries that have not qualified for
``expire_sessions`` XNYS sessions are removed and listed as removed in that day's run.
Updates move forward in time only: an update for a day on or before the file's last
update is refused, so a replay never rewrites a newer watchlist.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from tradingbot.data.quality import trading_sessions

WATCHLIST_VERSION = "1"


class WatchlistError(RuntimeError):
    pass


@dataclass(frozen=True)
class WatchParams:
    expire_sessions: int = 10  # [A]


def load(path: Path | None) -> dict:
    if path is None or not path.exists():
        return {"version": WATCHLIST_VERSION, "updated": None, "entries": {}}
    return json.loads(path.read_text())


def _sessions_between(a: date, b: date) -> int:
    """Sessions after a, up to and including b."""
    if b <= a:
        return 0
    return len(trading_sessions("XNYS", a, b)) - 1


def update(
    state: dict, asof: date, qualified: dict[str, list[str]], p: WatchParams
) -> tuple[dict, dict]:
    """Return (new_state, changes). ``qualified`` maps ticker -> reasons for ``asof``."""
    prev = state.get("updated")
    if prev is not None and date.fromisoformat(prev) >= asof:
        raise WatchlistError(f"watchlist already updated for {prev}; refusing {asof}")
    entries = {k: dict(v) for k, v in state.get("entries", {}).items()}
    added, kept, removed = [], [], []
    for tk, reasons in sorted(qualified.items()):
        e = entries.get(tk)
        if e is None:
            e = {"first_added": asof.isoformat(), "times_qualified": 0}
            added.append(tk)
        e["last_qualified"] = asof.isoformat()
        e["reasons"] = sorted(set(reasons))
        e["times_qualified"] = int(e.get("times_qualified", 0)) + 1
        entries[tk] = e
    for tk in sorted(entries):
        if tk in qualified:
            continue
        idle = _sessions_between(date.fromisoformat(entries[tk]["last_qualified"]), asof)
        if idle > p.expire_sessions:
            removed.append(tk)
            del entries[tk]
        else:
            entries[tk]["idle_sessions"] = idle
            kept.append(tk)
    for tk in qualified:
        entries[tk]["idle_sessions"] = 0
    new = {"version": WATCHLIST_VERSION, "updated": asof.isoformat(), "entries": entries}
    return new, {"added": added, "kept_idle": kept, "removed": removed}


def save(state: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    tmp.replace(path)
