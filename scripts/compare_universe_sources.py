"""U2B-FREE-3C-1: compare local U0 snapshots (Nasdaq Trader, Alpaca assets) with a local
Massive tickers snapshot – aggregated counts only, no network, no keys.

uv run python scripts/compare_universe_sources.py                       # latest complete of each
uv run python scripts/compare_universe_sources.py --massive data/snapshots/massive_tickers/<stamp>

Writes data/research/universe_compare_<stamp>.json (git-ignored) and prints the same JSON:
symbol counts, overlaps and identity uncertainty. Never a ticker, FIGI or CIK. The sources
describe different dates (fetch time vs provider time vs effective date) and the report says
so on every pair; it verifies nothing about point-in-time coverage (pit_verified stays False).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from tradingbot.data.snapshots import MASSIVE_SOURCE, SnapshotStore
from tradingbot.data.universe_compare import (
    CompareError,
    coverage_report,
    load_alpaca_observation,
    load_massive_observation,
    load_nasdaq_observation,
)
from tradingbot.data.universe_massive import SnapshotImportError


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    ap.add_argument("--nasdaq", type=Path, default=None, help="default: latest complete")
    ap.add_argument("--alpaca", type=Path, default=None, help="default: latest complete paper")
    ap.add_argument("--alpaca-host", choices=["paper", "live"], default="paper")
    ap.add_argument("--massive", type=Path, default=None, help="default: latest complete")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)
    store = SnapshotStore(args.data_dir)
    nd = args.nasdaq or store.latest_complete("nasdaq_trader")
    ad = args.alpaca or store.latest_complete(f"alpaca_assets_{args.alpaca_host}")
    md = args.massive or store.latest_complete(MASSIVE_SOURCE)
    if nd is None and ad is None:
        print("no complete U0 snapshot found", file=sys.stderr)
        return 1
    try:
        rep = coverage_report(
            load_nasdaq_observation(nd) if nd else None,
            load_alpaca_observation(ad) if ad else None,
            load_massive_observation(md) if md else None,
        )
    except (CompareError, SnapshotImportError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    text = json.dumps(rep.to_dict(), indent=2, ensure_ascii=False)
    out = args.out or (
        args.data_dir
        / "research"
        / f"universe_compare_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    print(text)
    print(f"[written to {out}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
