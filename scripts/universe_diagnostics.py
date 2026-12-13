"""U2B-FREE-4C: read-only identity diagnostics over local Massive inventories.

uv run python scripts/universe_diagnostics.py --inventory massive-<v1> --inventory massive-<v2> ...

Links the named inventories exactly as the model build does (same ``link_inventories``, same
quarantine rules under the default policy) and writes only aggregates to
data/research/universe_diagnostics_<stamp>.json: timelines per identity source and
confidence, surrogate rows per date, observation groups, FIGI coverage, suspected ticker
reuse by pair kind, quarantine reasons (overlapping) and their co-occurrence. No network, no
model written or changed, no ticker/FIGI/CIK/instrument id in the output – the write is
refused if the report would contain one. Terminal output is a short summary.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from tradingbot.data.universe_build import ModelPolicy
from tradingbot.data.universe_diagnostics import (
    DiagnosticsError,
    forbidden_identifiers,
    run_diagnostics,
    write_diagnostics,
)
from tradingbot.data.universe_massive import MassiveInventory


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    ap.add_argument(
        "--inventory", action="append", required=True, help="inventory version (repeatable)"
    )
    ap.add_argument("--continuity", default=None, help="ModelPolicy.continuity (default policy)")
    ap.add_argument("--revision", default="latest", choices=["latest", "earliest"])
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    invs = [MassiveInventory.read(args.data_dir, v) for v in args.inventory]
    policy = ModelPolicy(continuity=args.continuity) if args.continuity else ModelPolicy()
    _tls, link, diag = run_diagnostics(invs, policy, revision=args.revision)
    out = args.out or (
        args.data_dir
        / "research"
        / f"universe_diagnostics_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    )
    try:
        write_diagnostics(diag, out, forbidden_identifiers(invs))
    except DiagnosticsError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    summary = {
        "effective_dates": ", ".join(diag.effective_dates),
        "timelines_total": diag.timelines_total,
        "timelines_by_source_confidence": diag.timelines_by_source_confidence,
        "quarantined_total": diag.quarantined_total,
        "quarantined_by_source_confidence": diag.quarantined_by_source_confidence,
        "eligible_total": diag.eligible_total,
        "observation_groups": {k: v for k, v in diag.observation_groups.items() if k != "note"},
        "reuse_pairs_by_kind": diag.reuse.get("pairs_by_kind"),
        "quarantine_reasons_exact": diag.quarantine_reasons_by_confidence.get("exact"),
        "reason_set_exact": diag.reason_set_by_confidence.get("exact"),
        "reason_set_sum_check": diag.reason_set_sum_check,
        "figi_to_figi_unexplained_by_transition": diag.figi_to_figi_breakdown.get(
            "figi_to_figi_unexplained", {}
        ).get("by_transition"),
        "composite_figi_conflict": {
            k: v for k, v in diag.composite_figi_conflict.items() if k != "note"
        },
        "not_computable": diag.not_computable,
        "point_in_time": diag.point_in_time,
        "model_changed": diag.model_changed,
    }
    for key, value in summary.items():  # one line per measure: short by construction
        print(f"{key}: {json.dumps(value, ensure_ascii=False)}")
    print(f"[full aggregate written to {out}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
