"""U2B-FREE-3C-2a: inventory local daily price series as evidence about instrument intervals.
Read-only: no network, no keys, no model change. Aggregated counts only.

uv run python scripts/bar_evidence_report.py --universe massive-recon-<...> \\
    --inventory massive-<...> --inventory massive-<...>
uv run python scripts/bar_evidence_report.py --source alpaca --tolerance 5
uv run python scripts/bar_evidence_report.py --classify --universe ... --inventory ... (3C-2b)

Writes data/research/bar_evidence_<source>_<stamp>.json (git-ignored) and prints it. The
report never contains a symbol, instrument id, FIGI, CIK or price row; the write is refused
if it would. Without --universe every series is graded ``unusable`` (identity unverified),
which still inventories coverage and quality. The provider history floor is an unverified
assumption and only ever downgrades a grade. ``--classify`` (3C-2b) adds a ``classification``
section: how the bars nobody owns distribute over documented classes, identity-window
coverage and activity on owned dates – still read-only, no owner is ever assigned.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from tradingbot.data.bar_evidence import (
    BarEvidenceError,
    EvidencePolicy,
    run_classification,
    run_inventory,
    write_report,
)
from tradingbot.data.store import ParquetStore
from tradingbot.data.universe_massive import MassiveInventory
from tradingbot.data.universe_model import UniverseModel


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    ap.add_argument("--source", default="alpaca")
    ap.add_argument("--universe", default=None, help="UniverseModel version under data/universe")
    ap.add_argument(
        "--inventory",
        action="append",
        default=[],
        help="MassiveInventory version under data/universe_obs (repeatable; reuse check)",
    )
    ap.add_argument("--tolerance", type=int, default=5, help="censoring tolerance, sessions")
    ap.add_argument("--min-bars", type=int, default=20)
    ap.add_argument("--calendar", default="XNYS")
    ap.add_argument("--history-floor", type=date.fromisoformat, default=None)
    ap.add_argument("--provider-version", default=None, help="require this provider_version")
    ap.add_argument("--classify", action="store_true", help="add the 3C-2b classification")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    store = ParquetStore(args.data_dir)
    model = UniverseModel.read(args.data_dir, args.universe) if args.universe else None
    invs = [MassiveInventory.read(args.data_dir, v) for v in args.inventory]
    policy = EvidencePolicy(
        tolerance_sessions=args.tolerance,
        min_bars=args.min_bars,
        required_provider_version=args.provider_version,
        calendar=args.calendar,
        history_floor=args.history_floor,
    )
    extra: dict | None = None
    if args.classify:
        evs, rep, _cls, crep = run_classification(
            store, args.source, model=model, inventories=invs, policy=policy
        )
        extra = {"classification": crep.to_dict()}
    else:
        evs, rep = run_inventory(store, args.source, model=model, inventories=invs, policy=policy)
    forbidden: set[str] = {e.symbol for e in evs} | {e.instrument_id or "" for e in evs}
    if model is not None:
        forbidden |= {i.instrument_id for i in model.instruments}
        forbidden |= {i.id_value for i in model.identifiers}
    for inv in invs:
        for o in inv.observations:
            forbidden |= {o.ticker, o.instrument_id, o.cik or "", o.composite_figi or ""}
            forbidden.add(o.share_class_figi or "")
    out = args.out or (
        args.data_dir
        / "research"
        / f"bar_evidence_{args.source}_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    )
    try:
        write_report(rep, out, forbidden, extra)
    except BarEvidenceError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    print(json.dumps({**rep.to_dict(), **(extra or {})}, indent=2, ensure_ascii=False))
    print(f"[written to {out}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
