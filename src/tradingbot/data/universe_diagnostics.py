"""U2B-FREE-4C: read-only diagnostics of instrument identity across Massive inventories.

Why: the surrogate id ``MSV-<ticker>-<state>-<effective_date>`` is date-dependent on purpose
(no identity from a symbol alone), so one FIGI-less row seen on six dates becomes six
single-observation timelines, all ``surrogate_unlinked`` / ``uncertain`` – and
``_flag_reused_tickers`` reads six such timelines as five unexplained owner changes of the
symbol. The model is right to keep them out; the *report* counted them in the wrong unit.
This module counts in the right units without touching the linking:

- timelines (and quarantined timelines) per identity source × confidence, each counted
  directly, never by subtraction;
- surrogate rows per effective date; *observation groups* (same ticker + state across dates)
  with how many dates each is seen on – a group is **not** a verified instrument and never
  becomes one, whatever its CIK;
- FIGI coverage per date;
- suspected ticker reuse classified by the identity sources of the two timelines in each
  pair, with surrogate → surrogate labelled ``surrogate_succession_unverified`` (neither
  proven reuse nor proven false positive) and FIGI → FIGI split into documented-inactive and
  unexplained;
- quarantine reasons among ``exact`` timelines, and reason co-occurrence (reasons overlap:
  they are never summed into an instrument count).

Nothing here changes ``build_inventory``, ``link_inventories``, ``_flag_reused_tickers``,
``timeline_to_model`` or any saved model, and the report carries no ticker, FIGI, CIK or
instrument id (the write is refused if it would)."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

from tradingbot.data.bar_evidence import BarEvidenceError, assert_no_identifiers
from tradingbot.data.universe_build import ModelPolicy, quarantine_reasons
from tradingbot.data.universe_massive import (
    DERIVED,
    EXACT,
    SRC_CF,
    SRC_SCF,
    SRC_SURROGATE,
    UNCERTAIN,
    MassiveInventory,
)
from tradingbot.data.universe_timeline import InstrumentTimeline, LinkReport, link_inventories

DIAGNOSTICS_VERSION = "1"
SOURCES = (SRC_SCF, SRC_CF, SRC_SURROGATE)
CONFIDENCES = (EXACT, DERIVED, UNCERTAIN)
SURROGATE_SUCCESSION = "surrogate_succession_unverified"
SURROGATE_TO_FIGI = "surrogate_to_figi"
FIGI_TO_SURROGATE = "figi_to_surrogate"
FIGI_TO_FIGI_DOCUMENTED = "figi_to_figi_documented_inactive"
FIGI_TO_FIGI_UNEXPLAINED = "figi_to_figi_unexplained"
REUSE_KINDS = (
    SURROGATE_SUCCESSION,
    SURROGATE_TO_FIGI,
    FIGI_TO_SURROGATE,
    FIGI_TO_FIGI_DOCUMENTED,
    FIGI_TO_FIGI_UNEXPLAINED,
)
GROUP_NOTE = (
    "an observation group is the same ticker and state seen on several dates; it is not a "
    "verified instrument, gets no instrument id and is never linked, whatever its CIK"
)


class DiagnosticsError(ValueError):
    pass


def timeline_source(tl: InstrumentTimeline) -> str:
    """Identity source of a timeline: all its observations share one instrument id."""
    return tl.observations[0].id_source


def _grid() -> dict[str, dict[str, int]]:
    return {s: {c: 0 for c in CONFIDENCES} for s in SOURCES}


@dataclass
class ReusePair:
    """One consecutive pair of active observations of the same ticker on two timelines, as
    ``_flag_reused_tickers`` walks them. Kept in memory only."""

    ticker: str
    kind: str
    source_a: str
    source_b: str
    cik_relation: str  # same | different | missing


def reuse_pairs(timelines: Iterable[InstrumentTimeline]) -> list[ReusePair]:
    """Re-walk the pairs ``_flag_reused_tickers`` judged, without changing any flag, and
    name each by the identity sources on both sides. Same walk, same verification rule."""
    owners: dict[str, list[tuple[date, InstrumentTimeline]]] = defaultdict(list)
    for tl in timelines:
        for o in tl.observations:
            if o.active:
                owners[o.ticker].append((o.effective_date, tl))
    out: list[ReusePair] = []
    for ticker, lst in sorted(owners.items()):
        if len({id(tl) for _, tl in lst}) < 2:
            continue
        ordered = sorted(lst, key=lambda x: (x[0], x[1].instrument_id))
        for (_d1, t1), (d2, t2) in zip(ordered, ordered[1:], strict=False):
            if t1 is t2:
                continue
            sa, sb = timeline_source(t1), timeline_source(t2)
            if sa == SRC_SURROGATE and sb == SRC_SURROGATE:
                kind = SURROGATE_SUCCESSION
            elif sa == SRC_SURROGATE:
                kind = SURROGATE_TO_FIGI
            elif sb == SRC_SURROGATE:
                kind = FIGI_TO_SURROGATE
            else:
                documented = t1.state_on(d2) == "inactive" or any(
                    o.effective_date <= d2 and not o.active and o.ticker == ticker
                    for o in t1.observations
                )
                kind = FIGI_TO_FIGI_DOCUMENTED if documented else FIGI_TO_FIGI_UNEXPLAINED
            ca = {o.cik for o in t1.observations if o.cik}
            cb = {o.cik for o in t2.observations if o.cik}
            if not ca or not cb:
                rel = "missing"
            elif ca == cb:
                rel = "same"
            else:
                rel = "different"
            out.append(ReusePair(ticker, kind, sa, sb, rel))
    return out


@dataclass
class LinkDiagnostics:
    diagnostics_version: str
    effective_dates: list[str]
    revision_policy: str
    policy: dict
    timelines_total: int = 0
    timelines_by_source_confidence: dict = field(default_factory=_grid)
    quarantined_total: int = 0
    quarantined_by_source_confidence: dict = field(default_factory=_grid)
    eligible_total: int = 0  # no quarantine reason under the policy (inactive-only included)
    surrogate_rows_by_date: dict = field(default_factory=dict)
    observation_groups: dict = field(default_factory=dict)
    figi_coverage_by_date: dict = field(default_factory=dict)
    reuse: dict = field(default_factory=dict)
    quarantine_reasons_by_confidence: dict = field(default_factory=dict)
    quarantine_reason_counts: dict = field(default_factory=dict)
    quarantine_single_reason: dict = field(default_factory=dict)
    quarantine_reason_cooccurrence: dict = field(default_factory=dict)
    reasons_overlap: bool = True
    not_computable: list = field(default_factory=list)
    point_in_time: bool = False
    pit_verified: bool = False
    model_changed: bool = False
    linking_changed: bool = False
    notes: str = (
        "read-only; counts per source and confidence are direct, never derived by "
        "subtraction; quarantine reasons overlap and must not be summed; " + GROUP_NOTE
    )

    def to_dict(self) -> dict:
        return asdict(self)


def link_diagnostics(
    timelines: list[InstrumentTimeline],
    link: LinkReport,
    inventories: list[MassiveInventory],
    policy: ModelPolicy | None = None,
) -> LinkDiagnostics:
    pol = policy or ModelPolicy()
    diag = LinkDiagnostics(
        DIAGNOSTICS_VERSION, list(link.effective_dates), link.revision_policy, pol.to_dict()
    )
    # --- timelines and quarantine per source × confidence
    reasons_by_tl: list[tuple[InstrumentTimeline, list[str]]] = []
    for tl in timelines:
        src, conf = timeline_source(tl), tl.link_confidence
        diag.timelines_total += 1
        diag.timelines_by_source_confidence[src][conf] += 1
        rs = quarantine_reasons(tl, pol)
        reasons_by_tl.append((tl, rs))
        if rs:
            diag.quarantined_total += 1
            diag.quarantined_by_source_confidence[src][conf] += 1
        else:
            diag.eligible_total += 1
    # --- quarantine reasons: by confidence, counts, single-reason, co-occurrence
    by_conf: dict[str, Counter] = {c: Counter() for c in CONFIDENCES}
    counts, single, pairs = Counter(), Counter(), Counter()
    for tl, rs in reasons_by_tl:
        if not rs:
            continue
        by_conf[tl.link_confidence].update(rs)
        counts.update(rs)
        if len(rs) == 1:
            single[rs[0]] += 1
        for i, a in enumerate(rs):
            for b in rs[i + 1 :]:
                pairs[f"{a}|{b}"] += 1
    diag.quarantine_reasons_by_confidence = {
        c: dict(sorted(by_conf[c].items())) for c in CONFIDENCES
    }
    diag.quarantine_reason_counts = dict(sorted(counts.items()))
    diag.quarantine_single_reason = dict(sorted(single.items()))
    diag.quarantine_reason_cooccurrence = dict(sorted(pairs.items()))
    # --- surrogate rows per date, observation groups, FIGI coverage (from the inventories)
    rows_by_date: dict[str, Counter] = {}
    cover: dict[str, Counter] = {}
    groups: dict[tuple[str, str], dict] = {}
    for inv in sorted(inventories, key=lambda i: (i.effective_date, i.observed_at)):
        d = inv.effective_date.isoformat()
        if link.observed_at.get(d) != inv.observed_at.isoformat():
            continue  # a revision the link did not use
        cover[d] = Counter()
        rows_by_date[d] = Counter()
        for o in inv.observations:
            cover[d]["rows"] += 1
            if o.share_class_figi:
                cover[d]["share_class_figi"] += 1
            elif o.composite_figi:
                cover[d]["composite_only"] += 1
            else:
                cover[d]["none"] += 1
            if o.id_source == SRC_SURROGATE:
                rows_by_date[d]["active" if o.active else "inactive"] += 1
                g = groups.setdefault(
                    (o.ticker, "active" if o.active else "inactive"),
                    {"dates": set(), "ciks": set()},
                )
                g["dates"].add(d)
                if o.cik:
                    g["ciks"].add(o.cik)
    diag.surrogate_rows_by_date = {
        d: {"active": c.get("active", 0), "inactive": c.get("inactive", 0)}
        for d, c in sorted(rows_by_date.items())
    }
    diag.figi_coverage_by_date = {
        d: {
            "rows": c["rows"],
            "share_class_figi": c.get("share_class_figi", 0),
            "composite_only": c.get("composite_only", 0),
            "none": c.get("none", 0),
            "share_class_figi_share": round(c.get("share_class_figi", 0) / c["rows"], 4)
            if c["rows"]
            else None,
        }
        for d, c in sorted(cover.items())
    }
    seen = Counter(len(g["dates"]) for g in groups.values())
    n_dates = len(link.effective_dates)
    diag.observation_groups = {
        "groups": len(groups),
        "by_state": dict(sorted(Counter(k[1] for k in groups).items())),
        "by_dates_seen": {str(n): seen.get(n, 0) for n in range(1, n_dates + 1)},
        "cik_varies": sum(1 for g in groups.values() if len(g["ciks"]) > 1),
        "cik_missing": sum(1 for g in groups.values() if not g["ciks"]),
        "note": GROUP_NOTE,
    }
    # --- reuse pairs
    prs = reuse_pairs(timelines)
    kinds = Counter(p.kind for p in prs)
    f2f_cik = Counter()
    for p in prs:
        if p.kind in (FIGI_TO_FIGI_DOCUMENTED, FIGI_TO_FIGI_UNEXPLAINED):
            f2f_cik[f"{p.kind}:{p.cik_relation}"] += 1
    tickers_by_kind: dict[str, set] = defaultdict(set)
    for p in prs:
        tickers_by_kind[p.kind].add(p.ticker)
    diag.reuse = {
        "pairs_total": len(prs),
        "pairs_by_kind": {k: kinds.get(k, 0) for k in REUSE_KINDS},
        "tickers_by_kind": {k: len(tickers_by_kind.get(k, ())) for k in REUSE_KINDS},
        "figi_to_figi_by_cik_relation": dict(sorted(f2f_cik.items())),
        "timelines_flagged_unverified": sum(
            1 for tl in timelines if "ticker_reused_unverified" in tl.flags
        ),
        "note": (
            "same walk as _flag_reused_tickers, flags untouched; surrogate_succession_unverified "
            "is neither proven reuse nor a proven false positive"
        ),
    }
    if not inventories:
        diag.not_computable.append("surrogate_rows_by_date, observation_groups, figi_coverage")
    return diag


def run_diagnostics(
    inventories: list[MassiveInventory], policy: ModelPolicy | None = None, *, revision="latest"
) -> tuple[list[InstrumentTimeline], LinkReport, LinkDiagnostics]:
    timelines, link = link_inventories(inventories, revision=revision)
    return timelines, link, link_diagnostics(timelines, link, inventories, policy)


def forbidden_identifiers(inventories: Iterable[MassiveInventory]) -> set[str]:
    out: set[str] = set()
    for inv in inventories:
        for o in inv.observations:
            out |= {o.ticker, o.instrument_id, o.cik or "", o.composite_figi or ""}
            out.add(o.share_class_figi or "")
    out.discard("")
    return out


def write_diagnostics(diag: LinkDiagnostics, path: Path, forbidden: Iterable[str] = ()) -> Path:
    payload = diag.to_dict()
    try:
        assert_no_identifiers(payload, forbidden)
    except BarEvidenceError as e:
        raise DiagnosticsError(str(e)) from e
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path
